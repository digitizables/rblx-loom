<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/rblxloom-logo.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/rblxloom-logo-light.svg">
    <img alt="RblxLoom" src="assets/rblxloom-logo-light.svg" height="64">
  </picture>
</p>
<p align="center">
  <img alt="Pre-Edit Dependency Gate" src="assets/tag-dependency-gate.svg" height="28">
  <img alt="0-LLM HTN Replay" src="assets/tag-htn-replay.svg" height="28">
  <img alt="Checkpoint Rollback" src="assets/tag-checkpoint-rollback.svg" height="28">
  <img alt="World-to-HUD Audits" src="assets/tag-world-hud.svg" height="28">
</p>

---

**RblxLoom** is a dependency-wired, HTN-compiled, rollback-guarded engineering and verification engine for Roblox Studio. It runs standalone offline from the CLI/Python and integrates optionally with [RblxMCP](https://github.com/digitizables/rblx-mcp-server) (`rblx-mcp-server`) via `RobloxStudio.connect()` or the `rblx_mcp_server.plugins` entry point.

See [docs/RFC-0001-architecture.md](docs/RFC-0001-architecture.md) for the full design and the empirical 2025–2026 research behind each layer.

## Why RblxLoom?

- **Pre-edit dependency coverage (`rblx_loom.wiring`):** Indexes `.luau` trees and live Studio scripts (`require()`, `RemoteEvent`/`RemoteFunction` traffic, `CollectionService` tags, `Attribute` keys), flags orphan tag/attribute/remote contracts, and enforces `PreEditGate` dependency checks before mutations.
- **Loop-1 Autonomous Explorer & Regression Compilation (`rblx_loom.explorer`, `rblx_loom.observer`, `rblx_loom.compiler`):** Loop 1 runs either a built-in zero-LLM `StructuralSweeper` across every reachable `ProximityPrompt`, `ClickDetector`, and clickable `GuiButton` or a black-box `OpenAICompatibleExplorerPolicy` (never server script source); Loop 2 compiles successful traces into deterministic `playtest(steps=...)` HTNs and can append automated respawn lifecycle (`with_respawn_lifecycle`) and Server→Client replication (`build_replication_probe`) checks.
- **World-to-HUD Occlusion & Multi-Resolution UI Audits (`rblx_loom.observer`):** Projects on-screen 3D prompts/`BillboardGui`s via `WorldToViewportPoint` to detect HUD occlusion (`world_hud_occlusion`), plus checks button overlaps and viewport clipping across `desktop_1080p`, `laptop_720p`, and `mobile_landscape`.
- **Selective invalidation & protected rollback (`rblx_loom.checkpoints`, `rblx_loom.snapshots`):** Content-hashes `.luau` files and `apply_instances`-compatible Studio subtrees, computes semantic `+added/-removed/~modified` diffs, selectively marks downstream DAG checkpoints stale, and automatically restores both files and live Studio instances if any protected passing checkpoint regresses during a repair trial.
- **Keyframe bug triage & HTML reports (`rblx_loom.keyframes`, `rblx_loom.evidence`):** Extracts FFmpeg scene-change/I-frame keyframes from `video_capture` failures, ranks candidate frames via an OpenAI-compatible VLM endpoint (or deterministic byte-delta fallback) with category reliability notes (`arXiv:2508.04895v1`), and renders standalone HTML dashboards.
- **Bounded rule-parameter sweeps (`rblx_loom.balancer`):** Runs stratified + surrogate-guided sweeps with adaptive replicate allocation and held-out seed verification over isolated JSON or Edit-VM Luau rule specs (`arXiv:2602.06232v2` scope—explicitly bounded away from real-time 3D physics).

## Requirements

- **Python 3.11+** (zero required third-party dependencies for offline CLI/library use).
- **Optional — Live Studio:** [RblxMCP](https://github.com/digitizables/rblx-mcp-server) (`rblx-mcp-server`) with Roblox Studio open, a place loaded, and **Assistant → … → Manage MCP Servers → Enable Studio as MCP server** turned on.
- **Optional — Video triage:** `ffmpeg` on `PATH` for extracting keyframes, plus `OPENAI_API_KEY` (and optional `OPENAI_BASE_URL`) for VLM frame ranking.

## Setup

```powershell
git clone https://github.com/digitizables/rblx-loom.git
cd rblx-loom
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # macOS/Linux: source .venv/bin/activate
python -m pip install -e ".[dev]"

# Optional live Studio + RblxMCP plugin integration:
python -m pip install -e ..\rblx-mcp-server -e ..\rblx-mcp-server\plugins\host
```

## CLI

### Offline commands (no Studio needed)

| Command | Purpose |
| --- | --- |
| `rblx-loom scan --project DIR` | Scan `.luau` files for `require`, tags, attributes, remotes, and contract mismatches |
| `rblx-loom context --project DIR --target SCRIPT` | Print the pre-edit dependency bundle for a target script |
| `rblx-loom gate --project DIR --target SCRIPT --observed A B` | Exit `0` only if all required dependencies of `SCRIPT` were observed |
| `rblx-loom compile --trace TRACE.json --out OUT.htn.json` | Compile a Loop-1 discovery trace into deterministic `playtest(steps=...)` JSON |
| `rblx-loom add-respawn --htn IN.htn.json --out OUT.htn.json` | Wrap a compiled HTN with respawn recovery and non-duplicated `ScreenGui` probes |
| `rblx-loom ui-audit --obs OBS.json` | Check world-to-HUD occlusion and multi-resolution UI layout (omit `--obs` for live Studio) |
| `rblx-loom diff --before A.json --after B.json` | Compute semantic `+added / -removed / ~modified` diff between two subtree snapshots |
| `rblx-loom status --state .rblx-loom/state.json` | Inspect checkpoint DAG status, ready checks, and repair trials |
| `rblx-loom invalidate --state .rblx-loom/state.json --project DIR` | Selectively mark affected checkpoints and downstream dependents `stale` |
| `rblx-loom report --state .rblx-loom/state.json --out .rblx-loom/report.html` | Render a self-contained HTML verification dashboard |
| `rblx-loom triage --video CLIP.mp4 --bug "..." [--category ui_hud]` | Extract keyframes and rank candidate failure frames (`--vlm-url`, `--vlm-model`) |
| `rblx-loom balance --spec SPEC.json [--budget 12] [--out BEST.json]` | Run a bounded rule-parameter sweep with held-out seed verification |

### Live Studio commands (via `rblx-mcp-server`)

| Command | Purpose |
| --- | --- |
| `rblx-loom snapshot --root Workspace.Shop --out snap.json` | Capture an `apply_instances`-compatible snapshot of a live Studio subtree |
| `rblx-loom discover --mode sweep\|llm [--with-respawn] --out OUT.htn.json` | Run built-in Loop-1 interactable/UI sweep or LLM explorer in Play mode and compile an HTN |
| `rblx-loom run --state .rblx-loom/state.json [--project DIR] [--report-out report.html]` | Execute ready or `--checkpoint ID` compiled HTNs against open Studio |

## Use it from Python

```python
from pathlib import Path
from rblx_loom.checkpoints import CheckpointStore
from rblx_loom.studio_bridge import connect_studio, run_trial_on_studio, scan_live_project

project = Path("my-rojo-game")
store = CheckpointStore(project / ".rblx-loom" / "state.json")

with connect_studio() as agent:
    graph = scan_live_project(agent, project)
    print("Contract mismatches:", graph.find_contract_mismatches())

    # Snapshot files + Workspace.Shop, apply a candidate fix, verify target + protected
    # checkpoints on fresh Studio execution, and automatically roll back on any regression.
    outcome = run_trial_on_studio(
        agent,
        store,
        "shop_buy",
        hypothesis="Fix debounce on ShopServer",
        project_dir=project,
        tracked_files=["src/ShopServer.luau"],
        studio_roots=["Workspace.Shop"],
        apply_candidate_fn=lambda: ...,
    )
    print("Committed:", outcome["committed"], "Rolled back:", outcome["rolled_back"])
```

## Use it as an RblxMCP plugin

When `rblx-loom` is installed alongside `rblx-mcp-server` and `roblox_studio_plugin_host`, `rblx-mcp-server mcp --tools core,plugins` automatically discovers and exposes 12 `plugin_loom_*` tools:

- **Read-only (`mutates_place=False`):** `plugin_loom_scan`, `plugin_loom_context`, `plugin_loom_gate`, `plugin_loom_diff_snapshots`, `plugin_loom_compile_trace`, `plugin_loom_trial_status`, `plugin_loom_triage_video`, `plugin_loom_balance_sweep`, `plugin_loom_ui_audit`, `plugin_loom_add_respawn`
- **Playtest execution (`mutates_place=True`, confirmation-gated):** `plugin_loom_verify`, `plugin_loom_discover`

## Tests & checks

```powershell
python -m unittest discover -s tests -v
ruff check src tests
mypy src
```

## Layout

```
assets/               RblxLoom brand logo SVGs (dark & light mode README)
docs/                 RFC-0001 architecture and empirical research foundations
src/rblx_loom/         wiring, observer, compiler, checkpoints, snapshots, keyframes, balancer, bridge, plugin, CLI
tests/                offline unit tests and mocked Studio/VLM integration suite
.github/workflows/    CI on Ubuntu, Windows, and macOS (Python 3.11–3.13)
```

## License

[MIT](LICENSE). Not affiliated with, endorsed by, or sponsored by Roblox Corporation. Roblox, Roblox Studio, and Luau are trademarks of their owners.
