"""Black-box runtime observer & Loop-1 discovery session (Buddy, arXiv:2611.31570v1).

Observes only what a player can perceive in Play mode (local character state,
visible PlayerGui elements, UI layout warnings, and nearby interactables such as
ProximityPrompts and ClickDetectors) without reading ServerScriptService source.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from rbx_loom.compiler import CompiledHTN, DiscoveryTrace, TraceStep, compile_trace_to_htn

_SAFE_ROOT_RE = re.compile(r"^[A-Za-z0-9_. ]+$")


@dataclass
class RuntimeObservation:
    character_position: list[float] | None
    health: float | None
    max_health: float | None
    leaderstats: dict[str, Any] = field(default_factory=dict)
    player_attributes: dict[str, Any] = field(default_factory=dict)
    visible_gui: list[dict[str, Any]] = field(default_factory=list)
    nearby_interactables: list[dict[str, Any]] = field(default_factory=list)
    ui_warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RuntimeObservation:
        visible_gui = [item for item in (payload.get("visible_gui") or []) if isinstance(item, dict)]
        ui_warnings = detect_ui_warnings(visible_gui)
        for extra in payload.get("ui_warnings") or []:
            if str(extra) not in ui_warnings:
                ui_warnings.append(str(extra))
        return cls(
            character_position=payload.get("character_position"),
            health=payload.get("health"),
            max_health=payload.get("max_health"),
            leaderstats=dict(payload.get("leaderstats") or {}),
            player_attributes=dict(payload.get("player_attributes") or {}),
            visible_gui=visible_gui,
            nearby_interactables=[
                item for item in (payload.get("nearby_interactables") or []) if isinstance(item, dict)
            ],
            ui_warnings=ui_warnings,
            raw=dict(payload),
        )


def detect_ui_warnings(visible_gui: list[dict[str, Any]]) -> list[str]:
    """Flag off-screen, zero-size, or overlapping clickable UI elements (CEGame-Bench)."""
    warnings: list[str] = []
    buttons: list[dict[str, Any]] = []
    for item in visible_gui:
        path = str(item.get("path") or item.get("name") or "<gui>")
        if item.get("zero_size"):
            warnings.append(f"zero_size: {path}")
        if item.get("off_screen"):
            warnings.append(f"off_screen: {path}")
        if item.get("clickable") and not item.get("zero_size"):
            buttons.append(item)

    # Check pairwise overlap among visible clickable buttons (excluding ancestor/descendant pairs).
    for i, a in enumerate(buttons):
        ap_a = a.get("abs_position")
        as_a = a.get("abs_size")
        path_a = str(a.get("path") or "")
        if not (isinstance(ap_a, list) and len(ap_a) == 2 and isinstance(as_a, list) and len(as_a) == 2):
            continue
        ax1, ay1 = float(ap_a[0]), float(ap_a[1])
        ax2, ay2 = ax1 + float(as_a[0]), ay1 + float(as_a[1])
        for b in buttons[i + 1 :]:
            path_b = str(b.get("path") or "")
            if path_a and path_b and (path_b.startswith(path_a + ".") or path_a.startswith(path_b + ".")):
                continue
            ap_b = b.get("abs_position")
            as_b = b.get("abs_size")
            if not (isinstance(ap_b, list) and len(ap_b) == 2 and isinstance(as_b, list) and len(as_b) == 2):
                continue
            bx1, by1 = float(ap_b[0]), float(ap_b[1])
            bx2, by2 = bx1 + float(as_b[0]), by1 + float(as_b[1])
            if ax1 < bx2 and ax2 > bx1 and ay1 < by2 and ay2 > by1:
                warnings.append(f"button_overlap: {path_a} overlaps {path_b}")
    return warnings


def observe_runtime_luau(*, radius: float = 80.0, max_items: int = 30) -> str:
    """Return non-yielding Client Luau for black-box player observation."""
    if radius <= 0:
        raise ValueError("radius must be positive")
    if max_items < 1 or max_items > 100:
        raise ValueError("max_items must be between 1 and 100")
    return f"""
local HttpService = game:GetService("HttpService")
local Players = game:GetService("Players")
local player = Players.LocalPlayer
if player == nil then
    return HttpService:JSONEncode({{
        ok = false,
        error = "LocalPlayer unavailable (not in Client datamodel)",
    }})
end
local function round3(n)
    return math.floor(n * 1000 + 0.5) / 1000
end
local char = player.Character
local root = char and (char:FindFirstChild("HumanoidRootPart") or char.PrimaryPart)
local hum = char and char:FindFirstChildOfClass("Humanoid")
local charPos = nil
if root and root:IsA("BasePart") then
    local p = root.Position
    charPos = {{ round3(p.X), round3(p.Y), round3(p.Z) }}
end
local leaderstats = {{}}
local ls = player:FindFirstChild("leaderstats")
if ls then
    for _, v in ipairs(ls:GetChildren()) do
        if v:IsA("ValueBase") then
            leaderstats[v.Name] = v.Value
        end
    end
end
local visibleGui = {{}}
local pg = player:FindFirstChildOfClass("PlayerGui")
if pg then
    for _, sg in ipairs(pg:GetChildren()) do
        if sg:IsA("ScreenGui") and sg.Enabled then
            local vp = sg.AbsoluteSize
            for _, desc in ipairs(sg:GetDescendants()) do
                if desc:IsA("GuiObject") and desc.Visible and #visibleGui < {int(max_items)} then
                    local ap = desc.AbsolutePosition
                    local as = desc.AbsoluteSize
                    local clickable = desc:IsA("GuiButton")
                    local entry = {{
                        path = desc:GetFullName(),
                        name = desc.Name,
                        className = desc.ClassName,
                        clickable = clickable,
                        abs_position = {{ round3(ap.X), round3(ap.Y) }},
                        abs_size = {{ round3(as.X), round3(as.Y) }},
                        zero_size = (as.X <= 0 or as.Y <= 0),
                    }}
                    if vp.X > 0 and vp.Y > 0 then
                        entry.off_screen = (
                            ap.X + as.X <= 0 or ap.Y + as.Y <= 0 or ap.X >= vp.X or ap.Y >= vp.Y
                        )
                    end
                    if desc:IsA("TextLabel") or desc:IsA("TextButton") or desc:IsA("TextBox") then
                        entry.text = string.sub(desc.Text, 1, 120)
                    end
                    local hasText = entry.text and entry.text ~= ""
                    if clickable or hasText or entry.zero_size or entry.off_screen then
                        table.insert(visibleGui, entry)
                    end
                end
            end
        end
    end
end
local interactables = {{}}
local maxDist = {float(radius)}
for _, desc in ipairs(workspace:GetDescendants()) do
    local kind = nil
    local pos = nil
    local extra = {{}}
    if desc:IsA("ProximityPrompt") and desc.Enabled then
        kind = "ProximityPrompt"
        local p = desc.Parent
        if p and p:IsA("BasePart") then
            pos = p.Position
        elseif p and p:IsA("Attachment") then
            pos = p.WorldPosition
        end
        extra.action_text = desc.ActionText
        extra.object_text = desc.ObjectText
        extra.hold_duration = desc.HoldDuration
    elseif desc:IsA("ClickDetector") then
        kind = "ClickDetector"
        local p = desc.Parent
        if p and p:IsA("BasePart") then pos = p.Position end
        extra.max_distance = desc.MaxActivationDistance
    elseif desc:IsA("SpawnLocation") then
        kind = "SpawnLocation"
        pos = desc.Position
    end
    if kind and pos then
        local dist = root and (pos - root.Position).Magnitude or 0
        if dist <= maxDist then
            extra.kind = kind
            extra.path = desc:GetFullName()
            extra.distance = round3(dist)
            extra.position = {{ round3(pos.X), round3(pos.Y), round3(pos.Z) }}
            table.insert(interactables, extra)
        end
    end
end
table.sort(interactables, function(a, b) return a.distance < b.distance end)
while #interactables > {int(max_items)} do
    table.remove(interactables)
end
return HttpService:JSONEncode({{
    ok = true,
    character_position = charPos,
    health = hum and round3(hum.Health) or nil,
    max_health = hum and round3(hum.MaxHealth) or nil,
    leaderstats = leaderstats,
    player_attributes = player:GetAttributes(),
    visible_gui = visibleGui,
    nearby_interactables = interactables,
}})
""".strip()


PolicyFn = Callable[[RuntimeObservation, int], dict[str, Any] | None]


class DiscoverySession:
    """Drive Loop-1 black-box exploration in Play mode and compile successful traces to HTN."""

    def __init__(self, agent: Any, *, objective: str, dependencies: list[str] | None = None) -> None:
        self.agent = agent
        self.objective = objective
        self.dependencies = list(dependencies or [])
        self.observations: list[RuntimeObservation] = []
        self.steps: list[TraceStep] = []
        self.screenshots: list[str] = []

    def observe(self, *, radius: float = 80.0, max_items: int = 30) -> RuntimeObservation:
        raw = self.agent.luau.run_json(
            observe_runtime_luau(radius=radius, max_items=max_items),
            datamodel="Client",
            allow_unyielding=True,
        )
        if not isinstance(raw, dict) or raw.get("ok") is False:
            detail = raw.get("error") if isinstance(raw, dict) else raw
            raise RuntimeError(f"Runtime observation failed: {detail}")
        obs = RuntimeObservation.from_dict(raw)
        self.observations.append(obs)
        return obs

    def run_loop(
        self,
        policy: PolicyFn,
        *,
        max_steps: int = 20,
        capture_milestones: bool = True,
    ) -> tuple[DiscoveryTrace, CompiledHTN | None]:
        """Start Play if needed, step policy against observations, stop Play, and compile on completion."""
        state = self.agent.playtest.state()
        started_here = not state.playing
        if started_here:
            self.agent.playtest.start()

        completed = False
        try:
            for idx in range(max_steps):
                obs = self.observe()
                decision = policy(obs, idx)
                if decision is None:
                    completed = True
                    break
                if decision.get("done") is True:
                    completed = bool(decision.get("completed", True))
                    break
                action = str(decision.get("action") or "")
                milestone = str(decision["milestone"]) if decision.get("milestone") else None
                params = {
                    k: v
                    for k, v in decision.items()
                    if k not in {"action", "milestone", "done", "completed"} and v is not None
                }
                ok = True
                try:
                    self._execute_action(action, params)
                    if capture_milestones and milestone:
                        self.screenshots.extend(self.agent.capture.screenshot())
                except Exception:  # noqa: BLE001 — Loop 1 records failed steps for Loop 2 pruning
                    ok = False
                self.steps.append(TraceStep(action=action, params=params, succeeded=ok, milestone=milestone))
        finally:
            if started_here:
                self.agent.playtest.stop()

        trace = DiscoveryTrace(
            objective=self.objective,
            steps=list(self.steps),
            completed=completed,
            dependencies=list(self.dependencies),
        )
        compiled = compile_trace_to_htn(trace) if completed else None
        return trace, compiled

    def _execute_action(self, action: str, params: dict[str, Any]) -> None:
        if action == "wait":
            self.agent.playtest.sleep(float(params.get("seconds", 0.5)))
        elif action == "walk_to":
            pos = params.get("position")
            self.agent.input.walk_to(
                instance_path=params.get("instance_path"),
                position=tuple(pos) if pos is not None else None,
                speed=float(params.get("speed", 2.0)),
            )
        elif action == "press":
            self.agent.input.press(
                str(params["key"]),
                times=int(params.get("times", 1)),
                target=params.get("instance_path"),
            )
        elif action == "type_text":
            self.agent.input.type_text(str(params["text"]), target=params.get("instance_path"))
        elif action == "click":
            self.agent.input.click(
                instance_path=params.get("instance_path"),
                x=params.get("x"),
                y=params.get("y"),
                button=str(params.get("button", "left")),
            )
        elif action == "screenshot":
            self.screenshots.extend(self.agent.capture.screenshot())
        elif action == "probe":
            val = self.agent.luau.query(str(params["expression"]), datamodel=str(params["datamodel"]))
            if "equals" in params and val != params["equals"]:
                raise AssertionError(f"Probe {params.get('id')} expected {params['equals']!r}, got {val!r}")
        elif action == "luau":
            self.agent.luau.run(
                str(params["code"]),
                datamodel=str(params.get("datamodel", "Server")),
                allow_unyielding=bool(params.get("allow_unyielding", False)),
            )
        else:
            raise ValueError(f"Unsupported Loop-1 action: {action!r}")


def save_trace(trace: DiscoveryTrace, path: Any) -> None:
    payload = {
        "objective": trace.objective,
        "completed": trace.completed,
        "dependencies": list(trace.dependencies),
        "steps": [
            {
                "action": s.action,
                **s.params,
                "succeeded": s.succeeded,
                **({"milestone": s.milestone} if s.milestone else {}),
            }
            for s in trace.steps
        ],
    }
    from pathlib import Path

    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
