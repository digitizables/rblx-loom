"""Command line interface for RblxLoom (rblx-loom)."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

from rblx_loom import __version__
from rblx_loom.balancer import (
    BalanceParam,
    BalanceSweeper,
    build_offline_spec_evaluator,
    load_balance_spec,
)
from rblx_loom.checkpoints import CheckpointStore
from rblx_loom.compiler import DiscoveryTrace, compile_trace_to_htn, with_respawn_lifecycle
from rblx_loom.evidence import render_html_report
from rblx_loom.keyframes import OpenAICompatibleVLMRanker, triage_video
from rblx_loom.observer import RuntimeObservation
from rblx_loom.snapshots import diff_subtrees, load_snapshot, save_snapshot
from rblx_loom.wiring import PreEditGate, scan_luau_dir


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        with contextlib.suppress(AttributeError, OSError):
            sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        prog="rblx-loom",
        description="RblxLoom: dependency-wired, HTN-compiled, rollback-guarded engine for Roblox Studio.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Scan a Luau project for wiring and contract mismatches.")
    p_scan.add_argument("--project", default=".", help="Project directory to scan.")

    p_ctx = sub.add_parser("context", help="Print pre-edit dependency bundle for a target script.")
    p_ctx.add_argument("--project", default=".", help="Project directory to scan.")
    p_ctx.add_argument("--target", required=True, help="Target script path or name.")

    p_gate = sub.add_parser("gate", help="Check pre-edit dependency coverage for a target script.")
    p_gate.add_argument("--project", default=".", help="Project directory to scan.")
    p_gate.add_argument("--target", required=True, help="Target script path or name.")
    p_gate.add_argument("--observed", nargs="*", default=[], help="Script paths already observed.")

    p_comp = sub.add_parser("compile", help="Compile a Loop-1 discovery trace JSON into a deterministic HTN.")
    p_comp.add_argument("--trace", required=True, help="Input trace JSON file.")
    p_comp.add_argument("--out", help="Output compiled HTN JSON path.")

    p_diff = sub.add_parser(
        "diff", help="Compute semantic diff between two Studio subtree snapshot JSON files."
    )
    p_diff.add_argument("--before", required=True, help="Baseline snapshot JSON.")
    p_diff.add_argument("--after", required=True, help="Updated snapshot JSON.")

    p_snap = sub.add_parser("snapshot", help="Capture a live Studio subtree snapshot via rblx-mcp-server.")
    p_snap.add_argument("--root", default="Workspace", help="Studio subtree root (e.g. Workspace.Shop).")
    p_snap.add_argument("--out", required=True, help="Output snapshot JSON path.")
    p_snap.add_argument("--studio-name", help="Optional Studio window name filter.")

    p_run = sub.add_parser("run", help="Run ready or target compiled HTN checkpoints against live Studio.")
    p_run.add_argument("--state", default=".rblx-loom/state.json", help="Checkpoint state file.")
    p_run.add_argument("--project", help="Optional project directory.")
    p_run.add_argument("--checkpoint", help="Optional single checkpoint ID to run.")
    p_run.add_argument("--report-out", help="Optional HTML report output path.")
    p_run.add_argument("--studio-name", help="Optional Studio window name filter.")

    p_stat = sub.add_parser("status", help="Show checkpoint DAG status and ready checks.")
    p_stat.add_argument("--state", default=".rblx-loom/state.json", help="Checkpoint state file.")

    p_inv = sub.add_parser("invalidate", help="Selectively invalidate stale checkpoints from project hashes.")
    p_inv.add_argument("--state", default=".rblx-loom/state.json", help="Checkpoint state file.")
    p_inv.add_argument("--project", default=".", help="Project directory.")

    p_rep = sub.add_parser(
        "report", help="Render an HTML report from checkpoint state and optional project scan."
    )
    p_rep.add_argument("--state", default=".rblx-loom/state.json", help="Checkpoint state file.")
    p_rep.add_argument("--project", help="Optional project directory to include wiring mismatches.")
    p_rep.add_argument("--out", default=".rblx-loom/report.html", help="Output HTML path.")
    p_rep.add_argument("--title", default="RblxLoom Verification Report")

    p_tri = sub.add_parser("triage", help="Extract keyframes from a QA video and rank candidate bug frames.")
    p_tri.add_argument("--video", required=True, help="Gameplay video path.")
    p_tri.add_argument("--bug", required=True, help="Failure or bug description.")
    p_tri.add_argument("--out-dir", default=".rblx-loom/triage", help="Keyframe output directory.")
    p_tri.add_argument(
        "--category",
        default="general",
        choices=["lighting_shadow", "physics_collision", "ui_hud", "animation_vfx", "general"],
    )
    p_tri.add_argument("--vlm-url", help="Optional OpenAI-compatible VLM base URL.")
    p_tri.add_argument(
        "--vlm-model", default="gpt-4o-mini", help="VLM model name when OPENAI_API_KEY is set."
    )

    p_bal = sub.add_parser("balance", help="Run a bounded RuleSmith-style parameter balance sweep.")
    p_bal.add_argument("--spec", required=True, help="Path to JSON balance spec.")
    p_bal.add_argument("--budget", type=int, default=12, help="Candidate evaluation budget.")
    p_bal.add_argument("--replicates", type=int, default=2, help="Initial replicates per candidate.")
    p_bal.add_argument("--heldout-seeds", type=int, default=4, help="Held-out verification seeds.")
    p_bal.add_argument("--out", help="Optional output JSON report path.")
    p_bal.add_argument("--studio-name", help="Optional Studio window filter when spec uses sim_luau.")

    p_ui = sub.add_parser(
        "ui-audit",
        help="Check world-to-HUD occlusion and multi-resolution UI layout.",
    )
    p_ui.add_argument(
        "--obs", help="Path to RuntimeObservation JSON (if omitted, observes live Studio Play)."
    )
    p_ui.add_argument("--studio-name", help="Optional Studio window filter for live mode.")

    p_resp = sub.add_parser(
        "add-respawn", help="Wrap a compiled HTN JSON with respawn lifecycle & UI duplication checks."
    )
    p_resp.add_argument("--htn", required=True, help="Input compiled HTN JSON.")
    p_resp.add_argument("--out", help="Output HTN JSON path.")
    p_resp.add_argument("--wait", type=float, default=6.0, help="Seconds to wait for respawn (default 6.0).")

    p_disc = sub.add_parser(
        "discover", help="Run built-in Loop-1 sweep or LLM exploration against live Studio Play mode."
    )
    p_disc.add_argument("--objective", default="Exhaustive structural interactable and UI sweep")
    p_disc.add_argument("--mode", default="sweep", choices=["sweep", "llm"])
    p_disc.add_argument("--max-steps", type=int, default=16)
    p_disc.add_argument("--with-respawn", action="store_true", help="Append respawn lifecycle checks.")
    p_disc.add_argument("--out", help="Optional output HTN JSON path.")
    p_disc.add_argument("--vlm-url", help="Optional OpenAI-compatible URL for llm mode.")
    p_disc.add_argument("--vlm-model", default="gpt-4o-mini")
    p_disc.add_argument("--studio-name", help="Optional Studio window filter.")

    args = parser.parse_args(argv)

    if args.command == "scan":
        graph = scan_luau_dir(Path(args.project))
        print(json.dumps(graph.to_dict(), indent=2))
        return 0

    if args.command == "context":
        graph = scan_luau_dir(Path(args.project))
        print(json.dumps(graph.dependency_bundle(args.target), indent=2))
        return 0

    if args.command == "gate":
        graph = scan_luau_dir(Path(args.project))
        gate = PreEditGate(graph)
        gate.record_observed(args.observed)
        res = gate.check(args.target)
        print(json.dumps(res, indent=2))
        return 0 if res["ready"] else 1

    if args.command == "compile":
        payload = json.loads(Path(args.trace).read_text(encoding="utf-8"))
        htn = compile_trace_to_htn(DiscoveryTrace.from_dict(payload))
        if args.out:
            htn.save(Path(args.out))
        print(json.dumps(htn.to_dict(), indent=2))
        return 0

    if args.command == "diff":
        before = load_snapshot(Path(args.before))
        after = load_snapshot(Path(args.after))
        print(json.dumps(diff_subtrees(before, after), indent=2))
        return 0

    if args.command == "snapshot":
        from rblx_loom.studio_bridge import capture_subtree_snapshot, connect_studio

        with connect_studio(name_contains=args.studio_name) as agent:
            snap = capture_subtree_snapshot(agent, args.root)
        out_path = Path(args.out)
        save_snapshot(snap, out_path)
        summary = {"root": snap.get("root"), "count": len(snap.get("specs") or []), "out": str(out_path)}
        print(json.dumps(summary, indent=2))
        return 0

    if args.command == "run":
        from rblx_loom.studio_bridge import connect_studio, verify_checkpoint

        store = CheckpointStore(Path(args.state))
        project_root = Path(args.project) if args.project else None
        targets = [store.checkpoints[args.checkpoint]] if args.checkpoint else store.ready_checkpoints()
        evidence_list = []
        verified_summary: list[dict[str, str]] = []
        with connect_studio(name_contains=args.studio_name) as agent:
            for cp in targets:
                if not cp.htn_path:
                    continue
                updated, ev = verify_checkpoint(agent, store, cp, project_dir=project_root)
                evidence_list.append(ev)
                verified_summary.append({"id": updated.id, "status": updated.status, "note": ev.note})
        store.save()
        if args.report_out:
            mismatches = scan_luau_dir(project_root).find_contract_mismatches() if project_root else []
            html_text = render_html_report(
                title="RblxLoom Verification Report",
                checkpoints=[cp.to_dict() for cp in store.checkpoints.values()],
                mismatches=mismatches,
                trials=[t.to_dict() for t in store.trials],
                evidence=evidence_list,
            )
            r_path = Path(args.report_out)
            r_path.parent.mkdir(parents=True, exist_ok=True)
            r_path.write_text(html_text, encoding="utf-8")
        print(json.dumps({"verified": verified_summary}, indent=2))
        return 0 if all(item["status"] == "passing" for item in verified_summary) else 1

    if args.command == "status":
        store = CheckpointStore(Path(args.state))
        out = {
            "checkpoints": [cp.to_dict() for cp in store.checkpoints.values()],
            "ready": [cp.id for cp in store.ready_checkpoints()],
            "trials": [t.to_dict() for t in store.trials],
        }
        print(json.dumps(out, indent=2))
        return 0

    if args.command == "invalidate":
        store = CheckpointStore(Path(args.state))
        stale = store.invalidate_stale(project_dir=Path(args.project))
        store.save()
        print(json.dumps({"invalidated": stale}, indent=2))
        return 0

    if args.command == "report":
        store = CheckpointStore(Path(args.state))
        mismatches = scan_luau_dir(Path(args.project)).find_contract_mismatches() if args.project else []
        html_text = render_html_report(
            title=args.title,
            checkpoints=[cp.to_dict() for cp in store.checkpoints.values()],
            mismatches=mismatches,
            trials=[t.to_dict() for t in store.trials],
        )
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(html_text, encoding="utf-8")
        print(json.dumps({"report": str(out_path)}, indent=2))
        return 0

    if args.command == "triage":
        ranker = (
            OpenAICompatibleVLMRanker(base_url=args.vlm_url, model=args.vlm_model)
            if (args.vlm_url or os.environ.get("OPENAI_API_KEY"))
            else None
        )
        triage = triage_video(
            Path(args.video),
            args.bug,
            Path(args.out_dir),
            category=args.category,
            ranker=ranker,
        )
        print(json.dumps(triage.to_dict(), indent=2))
        return 0

    if args.command == "balance":
        spec = load_balance_spec(Path(args.spec))
        b_params = [BalanceParam.from_dict(row) for row in (spec.get("params") or [])]
        if spec.get("sim_luau"):
            from rblx_loom.studio_bridge import connect_studio, run_luau_balance_sweep

            with connect_studio(name_contains=args.studio_name) as agent:
                sweep = run_luau_balance_sweep(
                    agent,
                    b_params,
                    str(spec["sim_luau"]),
                    name=str(spec.get("name") or "luau_rule_balance"),
                    budget=args.budget,
                    replicates=args.replicates,
                    heldout_seeds=args.heldout_seeds,
                )
        else:
            evaluator = build_offline_spec_evaluator(spec)
            sweep = BalanceSweeper(b_params, name=str(spec.get("name") or "rule_balance")).run(
                evaluator,
                budget=args.budget,
                initial_replicates=args.replicates,
                heldout_seeds=args.heldout_seeds,
            )
        payload = sweep.to_dict()
        if args.out:
            out_file = Path(args.out)
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(json.dumps(payload, indent=2))
        return 0

    if args.command == "ui-audit":
        if args.obs:
            raw_obs = json.loads(Path(args.obs).read_text(encoding="utf-8"))
            obs = RuntimeObservation.from_dict(raw_obs)
        else:
            from rblx_loom.observer import DiscoverySession
            from rblx_loom.studio_bridge import connect_studio

            with connect_studio(name_contains=args.studio_name) as agent:
                state = agent.playtest.state()
                started = not state.playing
                if started:
                    agent.playtest.start()
                try:
                    obs = DiscoverySession(agent, objective="UI audit").observe()
                finally:
                    if started:
                        agent.playtest.stop()
        out_ui = {
            "ui_warnings": list(obs.ui_warnings),
            "viewport_warnings": dict(obs.viewport_warnings),
            "visible_gui_count": len(obs.visible_gui),
            "interactables_count": len(obs.nearby_interactables),
        }
        print(json.dumps(out_ui, indent=2))
        return 0 if (not obs.ui_warnings and not obs.viewport_warnings) else 1

    if args.command == "add-respawn":
        from rblx_loom.studio_bridge import load_htn

        wrapped = with_respawn_lifecycle(load_htn(Path(args.htn)), wait_seconds=args.wait)
        if args.out:
            wrapped.save(Path(args.out))
        print(json.dumps(wrapped.to_dict(), indent=2))
        return 0

    if args.command == "discover":
        from rblx_loom.explorer import discover_objective
        from rblx_loom.studio_bridge import connect_studio

        with connect_studio(name_contains=args.studio_name) as agent:
            disc = discover_objective(
                agent,
                objective=args.objective,
                mode=args.mode,
                max_steps=args.max_steps,
                include_respawn=bool(args.with_respawn),
                vlm_url=args.vlm_url,
                vlm_model=args.vlm_model,
            )
        if args.out and disc.compiled_htn is not None:
            disc.compiled_htn.save(Path(args.out))
        print(json.dumps(disc.to_dict(), indent=2))
        return 0 if (disc.trace and disc.trace.completed) else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
