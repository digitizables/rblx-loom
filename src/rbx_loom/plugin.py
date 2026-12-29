"""Optional rbx-mcp-server plugin entry point (rbx_mcp_server.plugins)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rbx_loom import __version__
from rbx_loom.balancer import (
    BalanceParam,
    BalanceSweeper,
    build_offline_spec_evaluator,
    load_balance_spec,
)
from rbx_loom.checkpoints import CheckpointStore
from rbx_loom.compiler import DiscoveryTrace, compile_trace_to_htn
from rbx_loom.keyframes import OpenAICompatibleVLMRanker, triage_video
from rbx_loom.snapshots import diff_subtrees, load_snapshot
from rbx_loom.wiring import PreEditGate, scan_luau_dir


class LoomPlugin:
    def manifest(self) -> Any:
        from roblox_studio_plugin_host.contract import CommandSpec, ParameterSpec, PluginManifest

        return PluginManifest(
            id="loom",
            name="RbxLoom",
            version=__version__,
            summary=(
                "Dependency-wired pre-edit context/gates, HTN trace compilation, "
                "subtree diffs, and checkpoint verification."
            ),
            capabilities=(
                "loom.wiring",
                "loom.gate",
                "loom.compile",
                "loom.checkpoints",
                "loom.snapshots",
                "loom.triage",
                "loom.balance",
            ),
            commands=(
                CommandSpec(
                    name="scan",
                    summary="Scan a Luau project directory for wiring and contract mismatches.",
                    mutates_place=False,
                    parameters=(
                        ParameterSpec("project_dir", "string", "Path to Rojo/Luau project.", required=True),
                    ),
                ),
                CommandSpec(
                    name="context",
                    summary="Return the pre-edit dependency bundle for a target script.",
                    mutates_place=False,
                    parameters=(
                        ParameterSpec("project_dir", "string", "Path to Rojo/Luau project.", required=True),
                        ParameterSpec("target", "string", "Target script path or name.", required=True),
                    ),
                ),
                CommandSpec(
                    name="gate",
                    summary="Check whether all dependencies of a target script have been observed.",
                    mutates_place=False,
                    parameters=(
                        ParameterSpec("project_dir", "string", "Path to Rojo/Luau project.", required=True),
                        ParameterSpec("target", "string", "Target script path or name.", required=True),
                        ParameterSpec(
                            "observed_csv",
                            "string",
                            "Comma-separated list of script paths already read.",
                            required=False,
                        ),
                    ),
                ),
                CommandSpec(
                    name="diff_snapshots",
                    summary="Compute semantic diff between two Studio subtree snapshot JSON files.",
                    mutates_place=False,
                    parameters=(
                        ParameterSpec("before_file", "string", "Baseline snapshot JSON path.", required=True),
                        ParameterSpec("after_file", "string", "Updated snapshot JSON path.", required=True),
                    ),
                ),
                CommandSpec(
                    name="compile_trace",
                    summary="Compile a discovery trace JSON file into a deterministic HTN.",
                    mutates_place=False,
                    parameters=(
                        ParameterSpec(
                            "trace_file", "string", "Input discovery trace JSON path.", required=True
                        ),
                        ParameterSpec(
                            "out_file", "string", "Optional output HTN JSON path.", required=False
                        ),
                    ),
                ),
                CommandSpec(
                    name="trial_status",
                    summary="Inspect checkpoint DAG and rollback trial status.",
                    mutates_place=False,
                    parameters=(
                        ParameterSpec("state_file", "string", "Path to .rbx-loom/state.json.", required=True),
                    ),
                ),
                CommandSpec(
                    name="verify",
                    summary="Run ready or target compiled HTN checkpoints against open Studio.",
                    mutates_place=True,
                    parameters=(
                        ParameterSpec("state_file", "string", "Path to .rbx-loom/state.json.", required=True),
                        ParameterSpec("project_dir", "string", "Optional project root.", required=False),
                        ParameterSpec(
                            "checkpoint_id", "string", "Optional single checkpoint ID.", required=False
                        ),
                    ),
                ),
                CommandSpec(
                    name="triage_video",
                    summary="Extract keyframes and rank candidate bug frames for a QA video.",
                    mutates_place=False,
                    parameters=(
                        ParameterSpec("video_file", "string", "Path to gameplay MP4 clip.", required=True),
                        ParameterSpec(
                            "bug", "string", "Failure/bug description to rank against.", required=True
                        ),
                        ParameterSpec(
                            "out_dir", "string", "Directory for extracted keyframes.", required=True
                        ),
                        ParameterSpec(
                            "category",
                            "string",
                            "lighting_shadow | physics_collision | ui_hud | animation_vfx | general",
                            required=False,
                        ),
                    ),
                ),
                CommandSpec(
                    name="balance_sweep",
                    summary="Run a bounded RuleSmith-style parameter sweep on an isolated balance spec.",
                    mutates_place=False,
                    parameters=(
                        ParameterSpec("spec_file", "string", "Path to JSON balance spec.", required=True),
                        ParameterSpec(
                            "budget", "integer", "Candidate evaluation budget (default 12).", required=False
                        ),
                    ),
                ),
            ),
        )

    def invoke(self, command: str, params: dict[str, Any], *, context: Any) -> dict[str, Any]:
        if command == "scan":
            project = Path(str(params["project_dir"]))
            return scan_luau_dir(project).to_dict()
        if command == "context":
            project = Path(str(params["project_dir"]))
            target = str(params["target"])
            return scan_luau_dir(project).dependency_bundle(target)
        if command == "gate":
            project = Path(str(params["project_dir"]))
            target = str(params["target"])
            raw_obs = str(params.get("observed_csv") or "")
            observed = [item.strip() for item in raw_obs.split(",") if item.strip()]
            gate = PreEditGate(scan_luau_dir(project))
            gate.record_observed(observed)
            return gate.check(target)
        if command == "diff_snapshots":
            before = load_snapshot(Path(str(params["before_file"])))
            after = load_snapshot(Path(str(params["after_file"])))
            return diff_subtrees(before, after)
        if command == "compile_trace":
            trace_path = Path(str(params["trace_file"]))
            payload = json.loads(trace_path.read_text(encoding="utf-8"))
            htn = compile_trace_to_htn(DiscoveryTrace.from_dict(payload))
            out = params.get("out_file")
            if out:
                htn.save(Path(str(out)))
            return htn.to_dict()
        if command == "trial_status":
            store = CheckpointStore(Path(str(params["state_file"])))
            return {
                "checkpoints": [cp.to_dict() for cp in store.checkpoints.values()],
                "ready": [cp.id for cp in store.ready_checkpoints()],
                "trials": [t.to_dict() for t in store.trials],
            }
        if command == "verify":
            if context is not None and not getattr(context, "confirmed", False):
                raise PermissionError("verify requires caller confirmation (confirm=true).")
            from rbx_loom.studio_bridge import connect_studio, verify_checkpoint

            store = CheckpointStore(Path(str(params["state_file"])))
            proj_dir: Path | None = (
                Path(str(params["project_dir"])) if params.get("project_dir") else None
            )
            cp_id = params.get("checkpoint_id")
            targets = [store.checkpoints[str(cp_id)]] if cp_id else store.ready_checkpoints()
            results = []
            with connect_studio() as agent:
                for cp in targets:
                    if not cp.htn_path:
                        continue
                    updated, ev = verify_checkpoint(agent, store, cp, project_dir=proj_dir)
                    results.append({"id": updated.id, "status": updated.status, "note": ev.note})
            store.save()
            return {"verified": results}
        if command == "triage_video":
            import os

            ranker = (
                OpenAICompatibleVLMRanker() if os.environ.get("OPENAI_API_KEY") else None
            )
            triage = triage_video(
                Path(str(params["video_file"])),
                str(params["bug"]),
                Path(str(params["out_dir"])),
                category=str(params.get("category") or "general"),
                ranker=ranker,
            )
            return triage.to_dict()
        if command == "balance_sweep":
            spec = load_balance_spec(Path(str(params["spec_file"])))
            b_params = [BalanceParam.from_dict(row) for row in (spec.get("params") or [])]
            budget = int(params.get("budget") or 12)
            if spec.get("sim_luau"):
                from rbx_loom.studio_bridge import connect_studio, run_luau_balance_sweep

                with connect_studio() as agent:
                    report = run_luau_balance_sweep(
                        agent,
                        b_params,
                        str(spec["sim_luau"]),
                        name=str(spec.get("name") or "luau_rule_balance"),
                        budget=budget,
                    )
            else:
                evaluator = build_offline_spec_evaluator(spec)
                report = BalanceSweeper(
                    b_params, name=str(spec.get("name") or "rule_balance")
                ).run(evaluator, budget=budget)
            return report.to_dict()
        raise ValueError(f"Unknown loom plugin command: {command!r}")


PLUGIN = LoomPlugin()
