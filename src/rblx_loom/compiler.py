"""Two-loop discovery trace to deterministic HTN / playtest(steps=...) compiler.

Follows Buddy (arXiv:2611.31570v1): Loop 1 runs an unscripted objective-driven
agent with runtime observations only; Loop 2 compiles successful traces into
deterministic scripted task networks so regression checks cost zero LLM calls.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_VALID_ACTIONS = frozenset({"wait", "luau", "walk_to", "press", "type_text", "click", "screenshot", "probe"})


@dataclass
class TraceStep:
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    succeeded: bool = True
    milestone: str | None = None


@dataclass
class DiscoveryTrace:
    objective: str
    steps: list[TraceStep] = field(default_factory=list)
    completed: bool = True
    dependencies: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> DiscoveryTrace:
        raw_steps = payload.get("steps") or []
        parsed: list[TraceStep] = []
        for item in raw_steps:
            if not isinstance(item, dict):
                raise ValueError("Each trace step must be an object.")
            action = str(item.get("action") or "")
            if action not in _VALID_ACTIONS:
                raise ValueError(f"Unsupported trace action {action!r}.")
            params = {
                k: v
                for k, v in item.items()
                if k not in {"action", "succeeded", "milestone"} and v is not None
            }
            parsed.append(
                TraceStep(
                    action=action,
                    params=params,
                    succeeded=bool(item.get("succeeded", True)),
                    milestone=str(item["milestone"]) if item.get("milestone") else None,
                )
            )
        return cls(
            objective=str(payload.get("objective") or ""),
            steps=parsed,
            completed=bool(payload.get("completed", True)),
            dependencies=[str(d) for d in (payload.get("dependencies") or [])],
        )


@dataclass
class CompiledHTN:
    schema: str
    objective: str
    dependencies: list[str]
    tasks: list[dict[str, Any]]
    playtest_steps: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "objective": self.objective,
            "dependencies": list(self.dependencies),
            "tasks": list(self.tasks),
            "playtest_steps": list(self.playtest_steps),
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), indent=2), encoding="utf-8")


def compile_trace_to_htn(trace: DiscoveryTrace) -> CompiledHTN:
    """Prune failed actions, coalesce consecutive waits, and build deterministic HTN + playtest steps."""
    if not trace.completed:
        raise ValueError("Cannot compile an incomplete discovery trace into a regression HTN.")

    cleaned: list[TraceStep] = []
    for step in trace.steps:
        if not step.succeeded:
            continue
        if step.action == "wait":
            secs = float(step.params.get("seconds", 0))
            if secs <= 0:
                continue
            if (
                cleaned
                and cleaned[-1].action == "wait"
                and cleaned[-1].milestone is None
                and step.milestone is None
            ):
                prev_secs = float(cleaned[-1].params.get("seconds", 0))
                cleaned[-1].params["seconds"] = min(60.0, round(prev_secs + secs, 3))
                continue
        cleaned.append(
            TraceStep(
                action=step.action,
                params=dict(step.params),
                succeeded=True,
                milestone=step.milestone,
            )
        )

    # Group into hierarchical subtasks split by milestone markers (or a single root task).
    tasks: list[dict[str, Any]] = []
    current_steps: list[dict[str, Any]] = []
    current_name = "execute_objective"
    playtest_steps: list[dict[str, Any]] = []

    for step in cleaned:
        playtest_step = {"action": step.action, **step.params}
        playtest_steps.append(playtest_step)
        current_steps.append(playtest_step)
        if step.milestone:
            tasks.append({"name": step.milestone, "steps": list(current_steps)})
            current_steps.clear()
            current_name = f"after_{step.milestone}"

    if current_steps:
        tasks.append({"name": current_name, "steps": list(current_steps)})

    return CompiledHTN(
        schema="rblx-loom.htn/1",
        objective=trace.objective,
        dependencies=list(trace.dependencies),
        tasks=tasks,
        playtest_steps=playtest_steps,
    )


def with_respawn_lifecycle(
    htn: CompiledHTN,
    *,
    wait_seconds: float = 6.0,
    check_gui_non_duplicated: bool = True,
) -> CompiledHTN:
    """Append a respawn lifecycle task to verify character recovery and non-duplicated UI."""
    if wait_seconds <= 0:
        raise ValueError("wait_seconds must be positive")

    kill_code = (
        'local p = game:GetService("Players"):GetPlayers()[1] '
        "if p and p.Character then "
        'local h = p.Character:FindFirstChildOfClass("Humanoid") '
        "if h then h.Health = 0 end "
        "end"
    )
    alive_expr = (
        "(function() "
        'local p = game:GetService("Players").LocalPlayer '
        "local h = p and p.Character and p.Character:FindFirstChildOfClass('Humanoid') "
        "return h ~= nil and h.Health > 0 "
        "end)()"
    )
    respawn_steps: list[dict[str, Any]] = [
        {"action": "luau", "code": kill_code, "datamodel": "Server", "allow_unyielding": True},
        {"action": "wait", "seconds": round(float(wait_seconds), 3)},
        {
            "action": "probe",
            "id": "respawn_alive",
            "expression": alive_expr,
            "datamodel": "Client",
            "equals": True,
        },
    ]
    if check_gui_non_duplicated:
        no_dup_expr = (
            "(function() "
            'local pg = game:GetService("Players").LocalPlayer:FindFirstChildOfClass("PlayerGui") '
            "if not pg then return true end "
            "local seen = {} "
            "for _, g in ipairs(pg:GetChildren()) do "
            "if seen[g.Name] then return false end "
            "seen[g.Name] = true "
            "end "
            "return true "
            "end)()"
        )
        respawn_steps.append({
            "action": "probe",
            "id": "no_duplicate_screengui",
            "expression": no_dup_expr,
            "datamodel": "Client",
            "equals": True,
        })

    return CompiledHTN(
        schema=htn.schema,
        objective=f"{htn.objective} (+ respawn lifecycle)",
        dependencies=list(htn.dependencies),
        tasks=[*htn.tasks, {"name": "respawn_lifecycle", "steps": respawn_steps}],
        playtest_steps=[*htn.playtest_steps, *respawn_steps],
    )


def build_replication_probe(
    *,
    probe_id: str,
    client_expression: str,
    expected: Any,
    server_luau: str | None = None,
    wait_seconds: float = 0.5,
) -> list[dict[str, Any]]:
    """Build deterministic Server->Client replication verification steps."""
    steps: list[dict[str, Any]] = []
    if server_luau:
        steps.append({
            "action": "luau",
            "code": server_luau,
            "datamodel": "Server",
            "allow_unyielding": True,
        })
    if wait_seconds > 0:
        steps.append({"action": "wait", "seconds": round(float(wait_seconds), 3)})
    steps.append({
        "action": "probe",
        "id": probe_id,
        "expression": client_expression,
        "datamodel": "Client",
        "equals": expected,
    })
    return steps
