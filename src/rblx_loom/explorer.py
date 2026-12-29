"""Built-in Loop-1 exploration policies & structural interactable sweeps (Buddy, arXiv:2611.31570v1).

Two black-box discovery engines over ``DiscoverySession`` (never reading script source):
1. ``StructuralSweeper``: zero-LLM exhaustive sweep over reachable ProximityPrompts,
   ClickDetectors, and clickable GuiButtons, collecting UI/viewport warnings and errors.
2. ``OpenAICompatibleExplorerPolicy``: goal-directed LLM driver taking only runtime
   observations (+ optional latest viewport PNG) and returning playtest actions.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rblx_loom.compiler import CompiledHTN, DiscoveryTrace, with_respawn_lifecycle
from rblx_loom.observer import DiscoverySession, RuntimeObservation


@dataclass
class SweepDiscoveryReport:
    objective: str
    visited_interactables: list[str] = field(default_factory=list)
    clicked_buttons: list[str] = field(default_factory=list)
    ui_warnings: list[str] = field(default_factory=list)
    viewport_warnings: dict[str, list[str]] = field(default_factory=dict)
    console_errors: list[str] = field(default_factory=list)
    trace: DiscoveryTrace | None = None
    compiled_htn: CompiledHTN | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": "rblx-loom.discover/1",
            "objective": self.objective,
            "visited_interactables": list(self.visited_interactables),
            "clicked_buttons": list(self.clicked_buttons),
            "ui_warnings": list(self.ui_warnings),
            "viewport_warnings": dict(self.viewport_warnings),
            "console_errors": list(self.console_errors),
            "completed": bool(self.trace and self.trace.completed),
            "compiled_steps": len(self.compiled_htn.playtest_steps) if self.compiled_htn else 0,
        }


class StructuralSweeper:
    """Zero-LLM exhaustive sweep across nearby ProximityPrompts, ClickDetectors, and GuiButtons."""

    def __init__(
        self,
        *,
        max_steps: int = 16,
        walk_speed: float = 4.0,
        wait_after_action: float = 0.25,
    ) -> None:
        self.max_steps = max_steps
        self.walk_speed = walk_speed
        self.wait_after_action = wait_after_action

    def run(
        self,
        agent: Any,
        *,
        objective: str = "Exhaustive structural interactable and UI sweep",
        include_respawn: bool = False,
        respawn_wait: float = 6.0,
    ) -> SweepDiscoveryReport:
        session = DiscoverySession(agent, objective=objective)
        visited_world: set[str] = set()
        clicked_ui: set[str] = set()
        ui_warnings: list[str] = []
        vp_warnings: dict[str, list[str]] = {}
        pending_press_after_walk: dict[str, str] = {}

        def _collect_warnings(obs: RuntimeObservation) -> None:
            for w in obs.ui_warnings:
                if w not in ui_warnings:
                    ui_warnings.append(w)
            for vp, items in obs.viewport_warnings.items():
                bucket = vp_warnings.setdefault(vp, [])
                for w in items:
                    if w not in bucket:
                        bucket.append(w)

        def _policy(obs: RuntimeObservation, _idx: int) -> dict[str, Any]:
            _collect_warnings(obs)

            # Complete triggered interaction right after walking to a prompt/clicker.
            if pending_press_after_walk:
                kind = pending_press_after_walk.pop("kind")
                target_path = pending_press_after_walk.pop("target")
                if kind == "ProximityPrompt":
                    return {"action": "press", "key": "E", "milestone": f"prompt:{target_path}"}
                return {"action": "click", "instance_path": target_path, "milestone": f"click:{target_path}"}

            # Visit next unvisited ProximityPrompt or ClickDetector.
            for item in obs.nearby_interactables:
                kind = str(item.get("kind") or "")
                path = str(item.get("path") or "")
                if kind not in {"ProximityPrompt", "ClickDetector"} or not path or path in visited_world:
                    continue
                visited_world.add(path)
                target_part = path.rsplit(".", 1)[0] if "." in path else path
                pending_press_after_walk["kind"] = kind
                pending_press_after_walk["target"] = target_path_for_action(kind, path, target_part)
                return {
                    "action": "walk_to",
                    "instance_path": target_part,
                    "speed": self.walk_speed,
                }

            # Click next unclicked visible GuiButton.
            for gui in obs.visible_gui:
                path = str(gui.get("path") or "")
                if not gui.get("clickable") or gui.get("zero_size") or not path or path in clicked_ui:
                    continue
                clicked_ui.add(path)
                return {"action": "click", "instance_path": path, "milestone": f"ui:{path}"}

            return {"done": True, "completed": True}

        trace, htn = session.run_loop(_policy, max_steps=self.max_steps)
        if htn is not None and include_respawn:
            htn = with_respawn_lifecycle(htn, wait_seconds=respawn_wait)

        console_errors: list[str] = []
        try:
            delta = agent.console.read()
            console_errors = list(delta.errors)
        except Exception:  # noqa: BLE001 — optional console check if supported
            pass

        return SweepDiscoveryReport(
            objective=objective,
            visited_interactables=sorted(visited_world),
            clicked_buttons=sorted(clicked_ui),
            ui_warnings=ui_warnings,
            viewport_warnings=vp_warnings,
            console_errors=console_errors,
            trace=trace,
            compiled_htn=htn,
        )


def target_path_for_action(kind: str, full_path: str, parent_part: str) -> str:
    return full_path if kind == "ProximityPrompt" else parent_part


class OpenAICompatibleExplorerPolicy:
    """Goal-directed Loop-1 black-box LLM policy over RuntimeObservation (no script source access)."""

    def __init__(
        self,
        objective: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str = "gpt-4o-mini",
        timeout_s: int = 60,
        screenshot_fn: Callable[[], list[str]] | None = None,
    ) -> None:
        self.objective = objective
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        self.api_key = api_key if api_key is not None else os.environ.get("OPENAI_API_KEY", "")
        self.model = model
        self.timeout_s = timeout_s
        self.screenshot_fn = screenshot_fn
        self.history: list[dict[str, Any]] = []

    def __call__(self, obs: RuntimeObservation, step_index: int) -> dict[str, Any]:
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY is not set for autonomous LLM exploration.")
        curl_bin = shutil.which("curl")
        if curl_bin is None:
            raise RuntimeError("curl executable not found on PATH for LLM explorer request.")

        obs_summary = {
            "step": step_index,
            "character_position": obs.character_position,
            "health": obs.health,
            "leaderstats": obs.leaderstats,
            "player_attributes": obs.player_attributes,
            "visible_gui": obs.visible_gui[:15],
            "nearby_interactables": obs.nearby_interactables[:15],
            "ui_warnings": obs.ui_warnings,
            "recent_actions": self.history[-5:],
        }
        prompt = (
            "You are playtesting a Roblox game with black-box player observations only.\n"
            f"Objective: {self.objective}\n"
            f"Observation JSON:\n{json.dumps(obs_summary, indent=2)}\n\n"
            "Reply ONLY with one JSON object choosing the next action:\n"
            '- {"action": "walk_to", "instance_path": "Workspace.Part", "speed": 4}\n'
            '- {"action": "press", "key": "E", "milestone": "optional"}\n'
            '- {"action": "click", "instance_path": "PlayerGui.ScreenGui.Button"}\n'
            '- {"action": "wait", "seconds": 1.0}\n'
            '- {"action": "probe", "id": "goal", "expression": "...", '
            '"datamodel": "Client|Server", "equals": true}\n'
            '- {"done": true, "completed": true} when the objective is verified complete.\n'
        )
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        if self.screenshot_fn is not None:
            shots = self.screenshot_fn()
            if shots:
                shot_path = Path(shots[-1])
                if shot_path.is_file():
                    b64 = base64.b64encode(shot_path.read_bytes()).decode("ascii")
                    content.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}"},
                    })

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
            raise RuntimeError(f"LLM explorer request failed ({proc.returncode}): {proc.stderr.strip()}")
        resp = json.loads(proc.stdout)
        raw_text = str(resp["choices"][0]["message"]["content"])
        decision = _extract_json_dict(raw_text)
        if not decision:
            return {"done": True, "completed": False}
        self.history.append(decision)
        return decision


def discover_objective(
    agent: Any,
    *,
    objective: str,
    mode: str = "sweep",
    max_steps: int = 16,
    include_respawn: bool = False,
    respawn_wait: float = 6.0,
    policy: Callable[[RuntimeObservation, int], dict[str, Any] | None] | None = None,
    vlm_url: str | None = None,
    vlm_model: str = "gpt-4o-mini",
) -> SweepDiscoveryReport:
    """High-level Loop-1 discovery entry point supporting ``sweep`` and ``llm`` modes."""
    if mode == "sweep":
        return StructuralSweeper(max_steps=max_steps).run(
            agent,
            objective=objective,
            include_respawn=include_respawn,
            respawn_wait=respawn_wait,
        )
    if mode != "llm":
        raise ValueError(f"Unsupported discovery mode {mode!r}; expected 'sweep' or 'llm'.")

    active_policy = policy or OpenAICompatibleExplorerPolicy(
        objective,
        base_url=vlm_url,
        model=vlm_model,
        screenshot_fn=lambda: agent.capture.screenshot(),
    )
    session = DiscoverySession(agent, objective=objective)
    trace, htn = session.run_loop(active_policy, max_steps=max_steps)
    if htn is not None and include_respawn:
        htn = with_respawn_lifecycle(htn, wait_seconds=respawn_wait)

    ui_warnings: list[str] = []
    vp_warnings: dict[str, list[str]] = {}
    for obs in session.observations:
        for w in obs.ui_warnings:
            if w not in ui_warnings:
                ui_warnings.append(w)
        for vp, items in obs.viewport_warnings.items():
            bucket = vp_warnings.setdefault(vp, [])
            for w in items:
                if w not in bucket:
                    bucket.append(w)

    console_errors: list[str] = []
    with contextlib.suppress(Exception):
        console_errors = list(agent.console.read().errors)

    return SweepDiscoveryReport(
        objective=objective,
        ui_warnings=ui_warnings,
        viewport_warnings=vp_warnings,
        console_errors=console_errors,
        trace=trace,
        compiled_htn=htn,
    )


def _extract_json_dict(text: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", text.strip(), re.DOTALL)
    if not m:
        return {}
    try:
        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}
