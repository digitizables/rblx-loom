"""Optional runtime bridge to rbx-mcp-server (RobloxStudio.connect)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from rbx_loom.compiler import CompiledHTN


def connect_studio(*, name_contains: str | None = None) -> Any:
    """Connect to an open Roblox Studio window via rbx-mcp-server."""
    try:
        from rbx_mcp_server import RobloxStudio
    except ImportError as exc:
        raise RuntimeError(
            "rbx-mcp-server is not installed. Install it (`pip install -e ../rbx-mcp-server`) "
            "to run live Studio operations."
        ) from exc
    return RobloxStudio.connect(name_contains=name_contains)


def studio_wiring_symbols(agent: Any) -> tuple[set[str], set[str]]:
    """Collect live CollectionService tags and attribute keys from Workspace & StarterGui."""
    tags: set[str] = set()
    attrs: set[str] = set()
    for root in ("Workspace", "StarterGui", "ReplicatedStorage"):
        try:
            res = agent.datamodel.query_scene(root, include_spatial=False, limit=200)
        except Exception:  # noqa: BLE001 — optional live enrichment
            continue
        for item in res.get("items") or []:
            tags.update(str(t) for t in (item.get("tags") or []))
            raw_attrs = item.get("attributes")
            if isinstance(raw_attrs, dict):
                attrs.update(str(k) for k in raw_attrs)
    return tags, attrs


def studio_subtree_hashes(agent: Any, studio_paths: list[str]) -> dict[str, str]:
    """Compute deterministic hashes for Studio subtrees using scene_query."""
    hashes: dict[str, str] = {}
    for spath in studio_paths:
        res = agent.datamodel.query_scene(spath, include_spatial=True, limit=200)
        raw = json.dumps(res.get("items") or [], sort_keys=True).encode("utf-8")
        hashes[spath] = hashlib.sha256(raw).hexdigest()[:16]
    return hashes


def run_compiled_htn(agent: Any, htn: CompiledHTN, *, seconds: float = 1.0) -> dict[str, Any]:
    """Execute a compiled HTN deterministically using rbx-mcp-server's playtest(steps=...)."""
    report = agent.playtest.run(
        seconds=seconds,
        steps=htn.playtest_steps,
        screenshot=True,
        forbid_errors=True,
    )
    return {
        "objective": htn.objective,
        "passed": report.passed,
        "failures": list(report.failures),
        "screenshots": list(report.screenshots),
        "notes": list(report.notes),
    }


def load_htn(path: Path) -> CompiledHTN:
    data = json.loads(path.read_text(encoding="utf-8"))
    return CompiledHTN(
        schema=str(data.get("schema") or "rbx-loom.htn/1"),
        objective=str(data.get("objective") or ""),
        dependencies=[str(d) for d in (data.get("dependencies") or [])],
        tasks=list(data.get("tasks") or []),
        playtest_steps=list(data.get("playtest_steps") or []),
    )
