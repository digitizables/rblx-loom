"""Command line interface for rbx-loom."""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from pathlib import Path

from rbx_loom import __version__
from rbx_loom.checkpoints import CheckpointStore
from rbx_loom.compiler import DiscoveryTrace, compile_trace_to_htn
from rbx_loom.evidence import render_html_report
from rbx_loom.wiring import scan_luau_dir


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        with contextlib.suppress(AttributeError, OSError):
            sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        prog="rbx-loom",
        description="Dependency-wired, HTN-compiled, rollback-guarded engineering engine for Roblox Studio.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Scan a Luau project for wiring and contract mismatches.")
    p_scan.add_argument("--project", default=".", help="Project directory to scan.")

    p_ctx = sub.add_parser("context", help="Print pre-edit dependency bundle for a target script.")
    p_ctx.add_argument("--project", default=".", help="Project directory to scan.")
    p_ctx.add_argument("--target", required=True, help="Target script path or name.")

    p_comp = sub.add_parser("compile", help="Compile a Loop-1 discovery trace JSON into a deterministic HTN.")
    p_comp.add_argument("--trace", required=True, help="Input trace JSON file.")
    p_comp.add_argument("--out", help="Output compiled HTN JSON path.")

    p_stat = sub.add_parser("status", help="Show checkpoint DAG status and ready checks.")
    p_stat.add_argument("--state", default=".rbx-loom/state.json", help="Checkpoint state file.")

    p_inv = sub.add_parser("invalidate", help="Selectively invalidate stale checkpoints from project hashes.")
    p_inv.add_argument("--state", default=".rbx-loom/state.json", help="Checkpoint state file.")
    p_inv.add_argument("--project", default=".", help="Project directory.")

    p_rep = sub.add_parser(
        "report", help="Render an HTML report from checkpoint state and optional project scan."
    )
    p_rep.add_argument("--state", default=".rbx-loom/state.json", help="Checkpoint state file.")
    p_rep.add_argument("--project", help="Optional project directory to include wiring mismatches.")
    p_rep.add_argument("--out", default=".rbx-loom/report.html", help="Output HTML path.")
    p_rep.add_argument("--title", default="rbx-loom Verification Report")

    args = parser.parse_args(argv)

    if args.command == "scan":
        graph = scan_luau_dir(Path(args.project))
        print(json.dumps(graph.to_dict(), indent=2))
        return 0

    if args.command == "context":
        graph = scan_luau_dir(Path(args.project))
        print(json.dumps(graph.dependency_bundle(args.target), indent=2))
        return 0

    if args.command == "compile":
        payload = json.loads(Path(args.trace).read_text(encoding="utf-8"))
        htn = compile_trace_to_htn(DiscoveryTrace.from_dict(payload))
        if args.out:
            htn.save(Path(args.out))
        print(json.dumps(htn.to_dict(), indent=2))
        return 0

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

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
