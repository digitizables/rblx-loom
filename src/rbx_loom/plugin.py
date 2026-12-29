"""Optional rbx-mcp-server plugin entry point (rbx_mcp_server.plugins)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rbx_loom.checkpoints import CheckpointStore
from rbx_loom.compiler import DiscoveryTrace, compile_trace_to_htn
from rbx_loom.wiring import scan_luau_dir


class LoomPlugin:
    def manifest(self) -> Any:
        from roblox_studio_plugin_host.contract import CommandSpec, ParameterSpec, PluginManifest

        return PluginManifest(
            id="loom",
            name="RbxLoom",
            version="0.1.0",
            summary="Dependency-wired pre-edit context, HTN trace compilation, and checkpoint status.",
            capabilities=("loom.wiring", "loom.compile", "loom.checkpoints"),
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
            ),
        )

    def invoke(self, command: str, params: dict[str, Any], *, context: Any) -> dict[str, Any]:
        if command == "scan":
            project = Path(str(params["project_dir"]))
            graph = scan_luau_dir(project)
            return graph.to_dict()
        if command == "context":
            project = Path(str(params["project_dir"]))
            target = str(params["target"])
            graph = scan_luau_dir(project)
            return graph.dependency_bundle(target)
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
        raise ValueError(f"Unknown loom plugin command: {command!r}")


PLUGIN = LoomPlugin()
