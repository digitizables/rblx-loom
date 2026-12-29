"""Optional runtime bridge to rblx-mcp-server (RobloxStudio.connect)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rblx_loom.balancer import BalanceParam, BalanceSweeper, SweepReport
from rblx_loom.checkpoints import Checkpoint, CheckpointStore
from rblx_loom.compiler import CompiledHTN
from rblx_loom.evidence import StateViewEvidence
from rblx_loom.keyframes import RankerFn, triage_video
from rblx_loom.snapshots import (
    capture_subtree_luau,
    diff_subtrees,
    restore_specs_from_snapshot,
    snapshot_hash,
)
from rblx_loom.wiring import WiringGraph, analyze_source, scan_luau_dir


def connect_studio(*, name_contains: str | None = None, wait_seconds: float = 8.0) -> Any:
    """Connect to an open Roblox Studio window via rblx-mcp-server, waiting briefly for IPC attach."""
    try:
        from rblx_mcp_server import RobloxStudio
        from rblx_mcp_server.errors import NoStudioError
    except ImportError as exc:
        raise RuntimeError(
            "rblx-mcp-server is not installed. Install it (`pip install -e ../rblx-mcp-server`) "
            "to run live Studio operations."
        ) from exc

    agent = RobloxStudio.connect(name_contains=name_contains, auto_select=False)
    if agent.session.studio_id is not None:
        return agent
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        try:
            agent.select(name_contains=name_contains)
            return agent
        except NoStudioError:
            if time.monotonic() >= deadline:
                agent.close()
                raise
            time.sleep(0.4)
        except Exception:
            agent.close()
            raise


def studio_wiring_symbols(agent: Any) -> tuple[set[str], set[str]]:
    """Collect live CollectionService tags and attribute keys from Workspace/StarterGui/ReplicatedStorage."""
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


def scan_live_project(agent: Any, project_dir: Path | None = None) -> WiringGraph:
    """Build a WiringGraph from local Rojo files (if given) or live Studio scripts + live tags/attributes."""
    tags, attrs = studio_wiring_symbols(agent)
    if project_dir is not None:
        return scan_luau_dir(project_dir, studio_tags=tags, studio_attributes=attrs)

    scripts = {}
    for container in ("ServerScriptService", "ReplicatedStorage", "StarterPlayer", "StarterGui", "Workspace"):
        try:
            res = agent.datamodel.query_scene(
                container,
                class_name="LuaSourceContainer",
                include_spatial=False,
                limit=200,
            )
        except Exception:  # noqa: BLE001
            continue
        for item in res.get("items") or []:
            spath = str(item.get("path") or "")
            if not spath:
                continue
            full_path = spath if spath.startswith("game.") else f"game.{spath}"
            try:
                doc = agent.scripts.read(full_path)
            except Exception:  # noqa: BLE001
                continue
            scripts[full_path] = analyze_source(full_path, doc.source)
    return WiringGraph(scripts=scripts, studio_tags=tags, studio_attributes=attrs)


def capture_subtree_snapshot(agent: Any, root: str, *, max_instances: int = 300) -> dict[str, Any]:
    """Capture an apply_instances-compatible snapshot of ``root`` in Edit mode."""
    payload = agent.luau.run_json(
        capture_subtree_luau(root, max_instances=max_instances),
        datamodel="Edit",
        allow_unyielding=True,
    )
    if not isinstance(payload, dict) or payload.get("ok") is False:
        detail = payload.get("error") if isinstance(payload, dict) else payload
        raise RuntimeError(f"Failed to capture Studio snapshot for {root}: {detail}")
    return payload


def diff_studio_subtree(agent: Any, root: str, before_snapshot: dict[str, Any]) -> dict[str, Any]:
    """Capture live ``root`` and return its semantic diff against ``before_snapshot``."""
    after_snapshot = capture_subtree_snapshot(agent, root)
    return diff_subtrees(before_snapshot, after_snapshot)


def restore_subtree_snapshot(agent: Any, before_snapshot: dict[str, Any]) -> dict[str, Any]:
    """Revert a Studio subtree back to ``before_snapshot`` under an undo waypoint."""
    root = str(before_snapshot.get("root") or "")
    if not root:
        raise ValueError("before_snapshot missing 'root'")
    agent.playtest.stop()
    after_snapshot = capture_subtree_snapshot(agent, root)
    delta = diff_subtrees(before_snapshot, after_snapshot)

    # Destroy newly added paths deepest-first so child removals don't error after parent removal.
    destroyed: list[str] = []
    for added_path in sorted(delta["added"], key=lambda p: p.count("."), reverse=True):
        if "." in added_path:
            agent.datamodel.destroy(added_path, datamodel="Edit", undo_name="RblxLoom Rollback")
            destroyed.append(added_path)

    specs = restore_specs_from_snapshot(before_snapshot)
    applied = agent.datamodel.apply(specs, datamodel="Edit", undo_name="RblxLoom Rollback") if specs else []
    return {"root": root, "destroyed": destroyed, "applied_count": len(applied), "diff_before_restore": delta}


def studio_subtree_hashes(agent: Any, studio_paths: list[str]) -> dict[str, str]:
    """Compute deterministic hashes for Studio subtrees."""
    hashes: dict[str, str] = {}
    for spath in studio_paths:
        snap = capture_subtree_snapshot(agent, spath)
        hashes[spath] = snapshot_hash(snap)
    return hashes


def run_compiled_htn(agent: Any, htn: CompiledHTN, *, seconds: float = 1.0) -> dict[str, Any]:
    """Execute a compiled HTN deterministically using rblx-mcp-server's playtest(steps=...)."""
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
        "probes": list(report.probes),
        "errors": list(report.console.errors),
        "video": report.video,
        "notes": list(report.notes),
    }


def verify_checkpoint(
    agent: Any,
    store: CheckpointStore,
    checkpoint: Checkpoint,
    *,
    project_dir: Path | None = None,
    studio_hashes: dict[str, str] | None = None,
    seconds: float = 1.0,
    frame_ranker: RankerFn | None = None,
    bug_category: str = "general",
) -> tuple[Checkpoint, StateViewEvidence]:
    """Execute a checkpoint's compiled HTN against Studio, record StateViewEvidence, and update DAG."""
    if not checkpoint.htn_path:
        raise ValueError(f"Checkpoint {checkpoint.id!r} has no htn_path to execute.")
    htn_file = (project_dir / checkpoint.htn_path) if project_dir is not None else Path(checkpoint.htn_path)
    htn = load_htn(htn_file)

    before_shots: list[str] = []
    if checkpoint.studio_paths:
        try:
            before_shots = agent.capture.screenshot(focus_path=checkpoint.studio_paths[0])
        except Exception:  # noqa: BLE001 — fallback when path is a non-spatial container
            before_shots = []

    res = run_compiled_htn(agent, htn, seconds=seconds)
    passed = bool(res["passed"])
    err = "; ".join(res["failures"]) if not passed else None

    hashes = studio_hashes
    if hashes is None and checkpoint.studio_paths:
        hashes = studio_subtree_hashes(agent, checkpoint.studio_paths)
    updated = store.mark_result(
        checkpoint.id,
        passed=passed,
        project_dir=project_dir,
        studio_hashes=hashes,
        error=err,
    )

    keyframes: list[str] = []
    top_bug_frame: str | None = None
    frame_note = ""
    video = res.get("video")
    if not passed and isinstance(video, dict) and video.get("video_path"):
        kf_dir = store.state_path.parent / "keyframes" / checkpoint.id
        triage = triage_video(
            Path(str(video["video_path"])),
            err or checkpoint.description,
            kf_dir,
            category=bug_category,
            ranker=frame_ranker,
        )
        keyframes = triage.extracted_frames
        top_bug_frame = triage.top_frame
        frame_note = triage.reliability_note

    shots = list(res.get("screenshots") or [])
    ev = StateViewEvidence(
        checkpoint_id=checkpoint.id,
        passed=passed,
        before_image=before_shots[0] if before_shots else None,
        after_image=shots[-1] if shots else None,
        keyframe_images=keyframes,
        top_bug_frame=top_bug_frame,
        frame_ranking_note=frame_note,
        probes=list(res.get("probes") or []),
        console_errors=list(res.get("errors") or []),
        note=err or f"Passed {len(htn.playtest_steps)} HTN steps.",
    )
    return updated, ev


def run_trial_on_studio(
    agent: Any,
    store: CheckpointStore,
    target_checkpoint: str,
    *,
    hypothesis: str,
    project_dir: Path,
    tracked_files: list[str],
    studio_roots: list[str],
    apply_candidate_fn: Callable[[], None],
) -> dict[str, Any]:
    """Execute a full CEGame-Bench rollback-aware repair trial across files and live Studio subtrees."""
    studio_snaps = {root: capture_subtree_snapshot(agent, root) for root in studio_roots}
    trial = store.begin_trial(
        target_checkpoint,
        hypothesis=hypothesis,
        project_dir=project_dir,
        tracked_files=tracked_files,
        studio_snapshot=studio_snaps,
    )

    apply_candidate_fn()

    required = [target_checkpoint, *trial.protected_checkpoints]
    results: dict[str, bool] = {}
    evidence_list: list[StateViewEvidence] = []
    for cp_id in required:
        cp = store.checkpoints.get(cp_id)
        if cp is None or not cp.htn_path:
            results[cp_id] = False
            continue
        updated, ev = verify_checkpoint(agent, store, cp, project_dir=project_dir)
        results[cp_id] = updated.status == "passing"
        evidence_list.append(ev)

    def _restore_studio(saved: dict[str, Any]) -> None:
        for snap in saved.values():
            if isinstance(snap, dict) and snap.get("root"):
                restore_subtree_snapshot(agent, snap)

    outcome = store.commit_or_rollback(
        trial.trial_id,
        results=results,
        project_dir=project_dir,
        studio_restore_fn=_restore_studio,
    )
    store.save()
    return {**outcome, "evidence_count": len(evidence_list)}


def run_luau_balance_sweep(
    agent: Any,
    params: list[BalanceParam],
    sim_luau: str,
    *,
    name: str = "luau_rule_balance",
    budget: int = 12,
    replicates: int = 2,
    heldout_seeds: int = 4,
) -> SweepReport:
    """Run a bounded RuleSmith-style parameter sweep against a deterministic Luau simulator in Edit VM.

    ``sim_luau`` must define a function ``simulate(params, seed)`` returning a table containing
    numeric ``score`` (and optional extra numeric metrics).
    """

    def _eval(candidate: dict[str, float | int], seed: int) -> dict[str, float]:
        code = (
            "local HttpService = game:GetService('HttpService')\n"
            f"local PARAMS = HttpService:JSONDecode({json.dumps(json.dumps(candidate))})\n"
            f"local SEED = {int(seed)}\n"
            f"{sim_luau}\n"
            "local res = simulate(PARAMS, SEED)\n"
            "return HttpService:JSONEncode(res)\n"
        )
        raw = agent.luau.run_json(code, datamodel="Edit", allow_unyielding=True)
        if not isinstance(raw, dict) or "score" not in raw:
            raise RuntimeError(f"Luau balance evaluator did not return a score table: {raw!r}")
        return {str(k): float(v) for k, v in raw.items() if isinstance(v, (int, float))}

    sweeper = BalanceSweeper(params, name=name)
    return sweeper.run(
        _eval,
        budget=budget,
        initial_replicates=replicates,
        heldout_seeds=heldout_seeds,
    )


def load_htn(path: Path) -> CompiledHTN:
    data = json.loads(path.read_text(encoding="utf-8"))
    return CompiledHTN(
        schema=str(data.get("schema") or "rblx-loom.htn/1"),
        objective=str(data.get("objective") or ""),
        dependencies=[str(d) for d in (data.get("dependencies") or [])],
        tasks=list(data.get("tasks") or []),
        playtest_steps=list(data.get("playtest_steps") or []),
    )
