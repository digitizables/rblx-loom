"""Keyframe extraction & VLM bug-frame retrieval (arXiv:2508.04895v1).

Extracts candidate keyframes from QA gameplay videos via FFmpeg (scene-change +
I-frame selection with uniform FPS fallback) and ranks them against a bug
description using either a multimodal VLM endpoint or a transparent byte/delta
fallback, carrying explicit category reliability caveats from the paper.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Empirical category F1 scores reported in arXiv:2508.04895v1
CATEGORY_RELIABILITY: dict[str, dict[str, Any]] = {
    "lighting_shadow": {
        "paper_f1": 0.94,
        "reliability": "high",
        "note": "Strong visual contrast; automated frame retrieval achieved F1=0.94 in benchmark QA.",
    },
    "physics_collision": {
        "paper_f1": 0.86,
        "reliability": "high",
        "note": "Spatial/collision anomalies rank reliably (F1=0.86 in benchmark QA).",
    },
    "ui_hud": {
        "paper_f1": 0.83,
        "reliability": "high",
        "note": "UI/HUD defects rank reliably (F1=0.83 in benchmark QA).",
    },
    "animation_vfx": {
        "paper_f1": 0.51,
        "reliability": "low",
        "note": (
            "Low automated retrieval reliability for Animation/VFX bugs (F1=0.51 in arXiv:2508.04895v1); "
            "inspect surrounding frames manually."
        ),
    },
    "general": {
        "paper_f1": 0.79,
        "reliability": "moderate",
        "note": "Overall benchmark F1=0.79 (0.89 top-1 accuracy across 4 categories).",
    },
}


@dataclass
class FrameScore:
    frame_path: str
    score: float
    rationale: str
    method: str = "fallback_delta"


@dataclass
class TriageResult:
    video_path: str
    bug_description: str
    category: str
    reliability_note: str
    extracted_frames: list[str] = field(default_factory=list)
    ranked_frames: list[FrameScore] = field(default_factory=list)
    top_frame: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "video_path": self.video_path,
            "bug_description": self.bug_description,
            "category": self.category,
            "reliability_note": self.reliability_note,
            "extracted_frames": list(self.extracted_frames),
            "ranked_frames": [
                {
                    "frame_path": f.frame_path,
                    "score": f.score,
                    "rationale": f.rationale,
                    "method": f.method,
                }
                for f in self.ranked_frames
            ],
            "top_frame": self.top_frame,
        }


RankerFn = Callable[[list[Path], str, str], list[FrameScore]]


def extract_bug_keyframes(
    video_path: Path,
    output_dir: Path,
    *,
    fps: float = 1.0,
    scene_threshold: float = 0.15,
    max_frames: int = 12,
) -> list[Path]:
    """Extract keyframes using FFmpeg scene-change/I-frames, falling back to uniform FPS."""
    if not video_path.is_file():
        return []
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return []
    output_dir.mkdir(parents=True, exist_ok=True)
    for old in output_dir.glob("keyframe_*.png"):
        old.unlink()

    pattern = str(output_dir / "keyframe_%03d.png")
    scene_expr = f"select='gt(scene,{scene_threshold})+eq(pict_type,I)',setpts=N/FRAME_RATE/TB"
    cmd_scene = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path),
        "-vf",
        scene_expr,
        "-vsync",
        "vfr",
        "-frames:v",
        str(max_frames),
        pattern,
    ]
    subprocess.run(cmd_scene, capture_output=True, text=True, check=False, timeout=60)
    frames = sorted(output_dir.glob("keyframe_*.png"))
    if frames:
        return frames

    cmd_fps = [
        ffmpeg,
        "-y",
        "-i",
        str(video_path),
        "-vf",
        f"fps={fps}",
        "-frames:v",
        str(max_frames),
        pattern,
    ]
    completed = subprocess.run(cmd_fps, capture_output=True, text=True, check=False, timeout=60)
    if completed.returncode != 0:
        return []
    return sorted(output_dir.glob("keyframe_*.png"))


class FileDeltaFallbackRanker:
    """Deterministic no-API fallback ranking frames by adjacent byte-size change (visual novelty proxy)."""

    def __call__(self, frames: list[Path], bug_description: str, category: str) -> list[FrameScore]:
        if not frames:
            return []
        sizes = [p.stat().st_size if p.is_file() else 0 for p in frames]
        max_delta = 1
        deltas: list[int] = []
        for idx, sz in enumerate(sizes):
            prev_sz = sizes[idx - 1] if idx > 0 else sz
            d = abs(sz - prev_sz)
            deltas.append(d)
            if d > max_delta:
                max_delta = d

        scored: list[FrameScore] = []
        for idx, (frame, delta) in enumerate(zip(frames, deltas, strict=True)):
            # Prefer frames with highest transition delta, slightly favoring later frames (failure moment).
            recency = 0.15 * ((idx + 1) / len(frames))
            norm_delta = 0.85 * (delta / max_delta) if max_delta > 0 else 0.0
            score = round(min(1.0, norm_delta + recency), 4)
            scored.append(
                FrameScore(
                    frame_path=str(frame),
                    score=score,
                    rationale=f"Fallback visual-entropy delta={delta} bytes (no VLM configured).",
                    method="fallback_delta",
                )
            )
        scored.sort(key=lambda item: item.score, reverse=True)
        return scored


class OpenAICompatibleVLMRanker:
    """Rank candidate keyframes using any OpenAI-compatible multimodal chat-completions endpoint via curl."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str = "gpt-4o-mini",
        timeout_s: int = 60,
    ) -> None:
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")
        self.model = model
        self.timeout_s = timeout_s

    def __call__(self, frames: list[Path], bug_description: str, category: str) -> list[FrameScore]:
        if not frames:
            return []
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY is not set for VLM bug-frame ranking.")
        curl_bin = shutil.which("curl")
        if curl_bin is None:
            raise RuntimeError("curl executable not found on PATH for VLM HTTP request.")

        content: list[dict[str, Any]] = [
            {
                "type": "text",
                "text": (
                    "You are triaging QA gameplay keyframes for a Roblox Studio bug.\n"
                    f"Category: {category}\n"
                    f"Failure/Bug description: {bug_description}\n"
                    "Score each frame from 0.0 to 1.0 for how clearly it shows the failure. "
                    "Respond ONLY with JSON: "
                    '{"scores": [{"index": 0, "score": 0.9, "rationale": "..."}]}.'
                ),
            }
        ]
        for idx, path in enumerate(frames):
            b64 = base64.b64encode(path.read_bytes()).decode("ascii")
            content.append({"type": "text", "text": f"Frame index {idx} ({path.name}):"})
            content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}})

        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [{"role": "user", "content": content}],
        }
        proc = subprocess.run(
            [
                curl_bin,
                "-fsSL",
                "-X",
                "POST",
                f"{self.base_url}/chat/completions",
                "-H",
                "Content-Type: application/json",
                "-H",
                f"Authorization: Bearer {self.api_key}",
                "--data-binary",
                "@-",
            ],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=self.timeout_s,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"VLM request failed ({proc.returncode}): {proc.stderr.strip()}")
        resp = json.loads(proc.stdout)
        text = str(resp["choices"][0]["message"]["content"])
        parsed = _extract_json_object(text)
        by_idx = {
            int(row["index"]): row
            for row in (parsed.get("scores") or [])
            if isinstance(row, dict) and "index" in row
        }

        out: list[FrameScore] = []
        for idx, path in enumerate(frames):
            row = by_idx.get(idx, {})
            raw_score = float(row.get("score", 0.0))
            out.append(
                FrameScore(
                    frame_path=str(path),
                    score=max(0.0, min(1.0, round(raw_score, 4))),
                    rationale=str(row.get("rationale") or "Scored by VLM."),
                    method=f"vlm:{self.model}",
                )
            )
        out.sort(key=lambda item: item.score, reverse=True)
        return out


def rank_bug_keyframes(
    frames: list[Path],
    bug_description: str,
    *,
    category: str = "general",
    ranker: RankerFn | None = None,
) -> TriageResult:
    """Rank extracted keyframes against ``bug_description`` with category reliability metadata."""
    norm_cat = category if category in CATEGORY_RELIABILITY else "general"
    rel_info = CATEGORY_RELIABILITY[norm_cat]
    active_ranker: RankerFn = ranker if ranker is not None else FileDeltaFallbackRanker()
    ranked = active_ranker(frames, bug_description, norm_cat)
    return TriageResult(
        video_path="",
        bug_description=bug_description,
        category=norm_cat,
        reliability_note=str(rel_info["note"]),
        extracted_frames=[str(p) for p in frames],
        ranked_frames=ranked,
        top_frame=ranked[0].frame_path if ranked else None,
    )


def triage_video(
    video_path: Path,
    bug_description: str,
    output_dir: Path,
    *,
    category: str = "general",
    ranker: RankerFn | None = None,
    fps: float = 1.0,
    max_frames: int = 12,
) -> TriageResult:
    """Extract keyframes from ``video_path`` and rank them against ``bug_description``."""
    frames = extract_bug_keyframes(video_path, output_dir, fps=fps, max_frames=max_frames)
    result = rank_bug_keyframes(frames, bug_description, category=category, ranker=ranker)
    result.video_path = str(video_path)
    return result


def _extract_json_object(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    m = re.search(r"\{.*\}", cleaned, re.DOTALL)
    if not m:
        return {}
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}
