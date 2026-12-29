"""Black-box runtime observer & Loop-1 discovery session (Buddy, arXiv:2611.31570v1).

Observes only what a player can perceive in Play mode (local character state,
visible PlayerGui elements, world-to-HUD occlusion, multi-resolution UI checks,
and nearby interactables) without reading ServerScriptService source.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rblx_loom.compiler import CompiledHTN, DiscoveryTrace, TraceStep, compile_trace_to_htn

DEFAULT_VIEWPORTS: tuple[tuple[str, int, int], ...] = (
    ("desktop_1080p", 1920, 1080),
    ("laptop_720p", 1280, 720),
    ("mobile_landscape", 844, 390),
)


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
    viewport_size: list[float] | None = None
    viewport_warnings: dict[str, list[str]] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RuntimeObservation:
        visible_gui = [item for item in (payload.get("visible_gui") or []) if isinstance(item, dict)]
        interactables = [
            item for item in (payload.get("nearby_interactables") or []) if isinstance(item, dict)
        ]
        ui_warnings = detect_ui_warnings(visible_gui, interactables=interactables)
        for extra in payload.get("ui_warnings") or []:
            if str(extra) not in ui_warnings:
                ui_warnings.append(str(extra))
        vp_warnings = audit_ui_resolutions(visible_gui)
        return cls(
            character_position=payload.get("character_position"),
            health=payload.get("health"),
            max_health=payload.get("max_health"),
            leaderstats=dict(payload.get("leaderstats") or {}),
            player_attributes=dict(payload.get("player_attributes") or {}),
            visible_gui=visible_gui,
            nearby_interactables=interactables,
            ui_warnings=ui_warnings,
            viewport_size=payload.get("viewport_size"),
            viewport_warnings=vp_warnings,
            raw=dict(payload),
        )


def detect_ui_warnings(
    visible_gui: list[dict[str, Any]],
    *,
    interactables: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Flag off-screen, zero-size, overlapping buttons, and world-to-HUD occlusions."""
    warnings: list[str] = []
    buttons: list[dict[str, Any]] = []
    occluders: list[dict[str, Any]] = []
    for item in visible_gui:
        path = str(item.get("path") or item.get("name") or "<gui>")
        if item.get("zero_size"):
            warnings.append(f"zero_size: {path}")
        if item.get("off_screen"):
            warnings.append(f"off_screen: {path}")
        if item.get("clickable") and not item.get("zero_size"):
            buttons.append(item)
            occluders.append(item)
        elif not item.get("zero_size") and float(item.get("bg_transparency", 1.0)) < 0.9:
            occluders.append(item)

    # Pairwise overlap among visible clickable buttons (excluding ancestor/descendant pairs).
    for i, a in enumerate(buttons):
        rect_a = _item_rect(a)
        path_a = str(a.get("path") or "")
        if rect_a is None:
            continue
        ax1, ay1, ax2, ay2 = rect_a
        for b in buttons[i + 1 :]:
            path_b = str(b.get("path") or "")
            if _is_ancestor_or_descendant(path_a, path_b):
                continue
            rect_b = _item_rect(b)
            if rect_b is None:
                continue
            bx1, by1, bx2, by2 = rect_b
            if ax1 < bx2 and ax2 > bx1 and ay1 < by2 and ay2 > by1:
                warnings.append(f"button_overlap: {path_a} overlaps {path_b}")

    # World-to-HUD occlusion (CEGame-Bench Relay Foundry pattern): on-screen world prompts/signs
    # covered by clickable or semi-opaque HUD panels.
    for world_item in interactables or []:
        if not world_item.get("on_screen"):
            continue
        sp = world_item.get("screen_pos")
        if not (isinstance(sp, list) and len(sp) == 2):
            continue
        sx, sy = float(sp[0]), float(sp[1])
        world_path = str(world_item.get("path") or world_item.get("kind") or "<world>")
        for gui in occluders:
            rect = _item_rect(gui)
            if rect is None:
                continue
            gx1, gy1, gx2, gy2 = rect
            if gx1 <= sx <= gx2 and gy1 <= sy <= gy2:
                gui_path = str(gui.get("path") or gui.get("name") or "<gui>")
                warnings.append(f"world_hud_occlusion: {world_path} occluded by {gui_path}")
    return warnings


def audit_ui_resolutions(
    visible_gui: list[dict[str, Any]],
    *,
    viewports: tuple[tuple[str, int, int], ...] = DEFAULT_VIEWPORTS,
) -> dict[str, list[str]]:
    """Project UDim2 / screen rects across target viewports and flag clipping or button overlaps."""
    report: dict[str, list[str]] = {}
    for label, vp_w, vp_h in viewports:
        issues: list[str] = []
        projected_buttons: list[tuple[str, tuple[float, float, float, float]]] = []
        for item in visible_gui:
            path = str(item.get("path") or item.get("name") or "<gui>")
            rect = _project_rect_for_viewport(item, vp_w, vp_h)
            if rect is None:
                continue
            x1, y1, x2, y2 = rect
            if x1 < 0 or y1 < 0 or x2 > vp_w or y2 > vp_h:
                issues.append(f"viewport_clip[{label}]: {path}")
            if item.get("clickable") and not item.get("zero_size"):
                projected_buttons.append((path, rect))
        for i, (path_a, (ax1, ay1, ax2, ay2)) in enumerate(projected_buttons):
            for path_b, (bx1, by1, bx2, by2) in projected_buttons[i + 1 :]:
                if _is_ancestor_or_descendant(path_a, path_b):
                    continue
                if ax1 < bx2 and ax2 > bx1 and ay1 < by2 and ay2 > by1:
                    issues.append(f"viewport_overlap[{label}]: {path_a} overlaps {path_b}")
        if issues:
            report[label] = issues
    return report


def _item_rect(item: dict[str, Any]) -> tuple[float, float, float, float] | None:
    ap = item.get("abs_position")
    as_ = item.get("abs_size")
    if not (isinstance(ap, list) and len(ap) == 2 and isinstance(as_, list) and len(as_) == 2):
        return None
    x1, y1 = float(ap[0]), float(ap[1])
    return (x1, y1, x1 + float(as_[0]), y1 + float(as_[1]))


def _project_rect_for_viewport(
    item: dict[str, Any], vp_w: int, vp_h: int
) -> tuple[float, float, float, float] | None:
    upos = item.get("udim_pos")
    usize = item.get("udim_size")
    # Only project top-level ScreenGui children (or elements with explicit scale/offset) reliably via UDim2;
    # otherwise fall back to current AbsolutePosition/AbsoluteSize against the target viewport.
    if (
        item.get("top_level_in_screen")
        and isinstance(upos, list)
        and len(upos) == 4
        and isinstance(usize, list)
        and len(usize) == 4
    ):
        x = float(upos[0]) * vp_w + float(upos[1])
        y = float(upos[2]) * vp_h + float(upos[3])
        w = float(usize[0]) * vp_w + float(usize[1])
        h = float(usize[2]) * vp_h + float(usize[3])
        anchor = item.get("anchor_point")
        if isinstance(anchor, list) and len(anchor) == 2:
            x -= float(anchor[0]) * w
            y -= float(anchor[1]) * h
        return (x, y, x + w, y + h)
    return _item_rect(item)


def _is_ancestor_or_descendant(path_a: str, path_b: str) -> bool:
    return bool(path_a and path_b and (path_b.startswith(path_a + ".") or path_a.startswith(path_b + ".")))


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
local cam = workspace.CurrentCamera
local vpSize = nil
if cam then
    local vs = cam.ViewportSize
    vpSize = {{ round3(vs.X), round3(vs.Y) }}
end
local visibleGui = {{}}
local pg = player:FindFirstChildOfClass("PlayerGui")
if pg then
    for _, sg in ipairs(pg:GetChildren()) do
        if sg:IsA("ScreenGui") and sg.Enabled and sg.Name ~= "ProximityPrompts" then
            local vp = sg.AbsoluteSize
            for _, desc in ipairs(sg:GetDescendants()) do
                if desc:IsA("GuiObject") and desc.Visible and #visibleGui < {int(max_items)} then
                    local ap = desc.AbsolutePosition
                    local as = desc.AbsoluteSize
                    local clickable = desc:IsA("GuiButton")
                    local up = desc.Position
                    local us = desc.Size
                    local anc = desc.AnchorPoint
                    local entry = {{
                        path = desc:GetFullName(),
                        name = desc.Name,
                        className = desc.ClassName,
                        clickable = clickable,
                        top_level_in_screen = (desc.Parent == sg),
                        bg_transparency = round3(desc.BackgroundTransparency),
                        abs_position = {{ round3(ap.X), round3(ap.Y) }},
                        abs_size = {{ round3(as.X), round3(as.Y) }},
                        udim_pos = {{
                            round3(up.X.Scale), math.round(up.X.Offset),
                            round3(up.Y.Scale), math.round(up.Y.Offset),
                        }},
                        udim_size = {{
                            round3(us.X.Scale), math.round(us.X.Offset),
                            round3(us.Y.Scale), math.round(us.Y.Offset),
                        }},
                        anchor_point = {{ round3(anc.X), round3(anc.Y) }},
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
                    local opaque = desc.BackgroundTransparency < 0.9
                    if clickable or hasText or opaque or entry.zero_size or entry.off_screen then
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
    elseif desc:IsA("BillboardGui") and desc.Enabled then
        kind = "BillboardGui"
        local ad = desc.Adornee or desc.Parent
        if ad and ad:IsA("BasePart") then
            pos = ad.Position
        elseif ad and ad:IsA("Attachment") then
            pos = ad.WorldPosition
        end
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
            if cam then
                local sp, onScr = cam:WorldToViewportPoint(pos)
                extra.screen_pos = {{ round3(sp.X), round3(sp.Y) }}
                extra.on_screen = onScr
            end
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
    viewport_size = vpSize,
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
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
