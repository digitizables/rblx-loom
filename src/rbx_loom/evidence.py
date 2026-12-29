"""State-view evidence, FFmpeg keyframe extraction, and HTML dashboard rendering."""

from __future__ import annotations

import html
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class StateViewEvidence:
    checkpoint_id: str
    passed: bool
    before_image: str | None = None
    after_image: str | None = None
    keyframe_images: list[str] = field(default_factory=list)
    probes: list[dict[str, Any]] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    ui_warnings: list[str] = field(default_factory=list)
    note: str = ""


def extract_keyframes(
    video_path: Path,
    output_dir: Path,
    *,
    fps: float = 1.0,
    max_frames: int = 8,
) -> list[Path]:
    """Extract representative keyframes from a video_capture clip using FFmpeg if installed."""
    if not video_path.is_file():
        return []
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return []
    output_dir.mkdir(parents=True, exist_ok=True)
    pattern = str(output_dir / "keyframe_%03d.png")
    cmd = [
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
    completed = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)
    if completed.returncode != 0:
        return []
    return sorted(output_dir.glob("keyframe_*.png"))


def render_html_report(
    *,
    title: str,
    checkpoints: list[dict[str, Any]],
    mismatches: list[dict[str, str]] | None = None,
    trials: list[dict[str, Any]] | None = None,
    evidence: list[StateViewEvidence] | None = None,
) -> str:
    """Render a self-contained HTML summary of checkpoint states, wiring issues, and evidence."""
    mismatches = mismatches or []
    trials = trials or []
    evidence = evidence or []

    counts = {"passing": 0, "failing": 0, "stale": 0, "unverified": 0}
    for cp in checkpoints:
        st = str(cp.get("status") or "unverified")
        counts[st] = counts.get(st, 0) + 1

    cp_rows = "\n".join(
        f"<tr><td><code>{html.escape(str(cp.get('id', '')))}</code></td>"
        f"<td><span class='badge {html.escape(str(cp.get('status', 'unverified')))}'>"
        f"{html.escape(str(cp.get('status', 'unverified')))}</span></td>"
        f"<td>{html.escape(str(cp.get('description', '')))}</td>"
        f"<td><code>{html.escape(', '.join(cp.get('depends_on') or []))}</code></td>"
        f"<td>{html.escape(str(cp.get('last_error') or ''))}</td></tr>"
        for cp in checkpoints
    )

    mismatch_rows = (
        "\n".join(
            f"<li><strong>{html.escape(m.get('kind', ''))}</strong> "
            f"(<code>{html.escape(m.get('script', ''))}</code>): {html.escape(m.get('detail', ''))}</li>"
            for m in mismatches
        )
        or "<li>None detected.</li>"
    )

    trial_rows = (
        "\n".join(
            f"<tr><td><code>{html.escape(str(t.get('trial_id', '')))}</code></td>"
            f"<td><code>{html.escape(str(t.get('target_checkpoint', '')))}</code></td>"
            f"<td>{html.escape(str(t.get('status', '')))}</td>"
            f"<td>{html.escape(str(t.get('outcome_note', '')))}</td></tr>"
            for t in trials
        )
        or "<tr><td colspan='4'>No repair trials recorded.</td></tr>"
    )

    ev_cards = "\n".join(
        f"<div class='card'><h3>{html.escape(ev.checkpoint_id)} — "
        f"{'PASS' if ev.passed else 'FAIL'}</h3>"
        f"<p>{html.escape(ev.note)}</p>"
        f"<p>Errors: {len(ev.console_errors)} | UI warnings: {len(ev.ui_warnings)}</p></div>"
        for ev in evidence
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{html.escape(title)}</title>
<style>
  body {{
    font-family: system-ui, sans-serif;
    margin: 2rem auto;
    max-width: 980px;
    color: #1f2937;
    line-height: 1.5;
  }}
  h1, h2 {{ margin-top: 1.6rem; }}
  .stats {{ display: flex; gap: 1rem; margin: 1rem 0; }}
  .stat {{ padding: 0.75rem 1rem; border: 1px solid #e5e7eb; border-radius: 8px; background: #f9fafb; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 0.5rem; }}
  th, td {{
    text-align: left;
    padding: 0.55rem 0.75rem;
    border-bottom: 1px solid #e5e7eb;
    font-size: 0.92rem;
  }}
  .badge {{ padding: 0.15rem 0.5rem; border-radius: 999px; font-weight: 600; font-size: 0.8rem; }}
  .passing {{ background: #dcfce7; color: #166534; }}
  .failing {{ background: #fee2e2; color: #991b1b; }}
  .stale {{ background: #fef9c3; color: #854d0e; }}
  .unverified {{ background: #e5e7eb; color: #374151; }}
  .card {{ border: 1px solid #e5e7eb; border-radius: 8px; padding: 0.75rem 1rem; margin-top: 0.75rem; }}
</style>
</head>
<body>
  <h1>{html.escape(title)}</h1>
  <div class="stats">
    <div class="stat">Passing: <strong>{counts['passing']}</strong></div>
    <div class="stat">Stale: <strong>{counts['stale']}</strong></div>
    <div class="stat">Failing: <strong>{counts['failing']}</strong></div>
    <div class="stat">Unverified: <strong>{counts['unverified']}</strong></div>
  </div>
  <h2>Checkpoint Graph</h2>
  <table>
    <thead>
      <tr><th>ID</th><th>Status</th><th>Description</th><th>Depends On</th><th>Last Error</th></tr>
    </thead>
    <tbody>{cp_rows or "<tr><td colspan='5'>No checkpoints registered.</td></tr>"}</tbody>
  </table>
  <h2>Wiring Contract Mismatches</h2>
  <ul>{mismatch_rows}</ul>
  <h2>Repair Trials &amp; Rollbacks</h2>
  <table>
    <thead><tr><th>Trial</th><th>Target</th><th>Status</th><th>Outcome</th></tr></thead>
    <tbody>{trial_rows}</tbody>
  </table>
  {"<h2>State–View Evidence</h2>" + ev_cards if ev_cards else ""}
</body>
</html>
"""
