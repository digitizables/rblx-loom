<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/rbxloom-logo.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/rbxloom-logo-light.svg">
    <img alt="RbxLoom" src="assets/rbxloom-logo-light.svg" height="64">
  </picture>
</p>

---

**RbxLoom** is a dependency-wired, HTN-compiled, rollback-guarded engineering and verification engine for Roblox Studio—usable standalone from the CLI/Python and optionally connected to [RbxMCP](https://github.com/digitizables/rbx-mcp-server) (`rbx-mcp-server`) via `RobloxStudio.connect()` or the `rbx_mcp_server.plugins` entry point.

See [docs/RFC-0001-architecture.md](docs/RFC-0001-architecture.md) for the full design and empirical research foundations.

## Core capabilities (v0.1)

- **Wiring & Pre-Edit Dependency Indexer (`rbx_loom.wiring`):** Scans `.luau` trees (and live Studio scripts/tags when connected) for `require()`, `RemoteEvent`/`RemoteFunction` traffic, `CollectionService` tags, and `Attribute` keys, builds per-target dependency bundles, and flags tag/attribute mismatches before playtesting.
- **Two-Loop Discovery → HTN Compiler (`rbx_loom.compiler`):** Compiles unscripted runtime discovery traces into deterministic, zero-LLM `playtest(steps=...)` Hierarchical Task Network (HTN) sequences for repeatable regression runs.
- **Checkpoint DAG, Selective Invalidation & Protected-Control Rollback (`rbx_loom.checkpoints`):** Content-hashes scripts and instance snapshots, selectively invalidates only affected checkpoints and transitive dependents on edit, and rolls back candidate repair trials if any protected check regresses.
- **State–View Evidence & HTML Reports (`rbx_loom.evidence`):** Binds before/after screenshots, Server/Client state probes, and UI overlap checks, extracts failure keyframes via optional `ffmpeg` from `video_capture` recordings, and renders a self-contained HTML report.

## Setup

```powershell
cd rbx-loom
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
# Optional Studio integration:
python -m pip install -e ..\rbx-mcp-server -e ..\rbx-mcp-server\plugins\host
```

## CLI

```powershell
rbx-loom scan --project path\to\rojo-project
rbx-loom context --project path\to\rojo-project --target game.ServerScriptService.ShopServer
rbx-loom compile --trace trace.json --out checks\shop.htn.json
rbx-loom status --state .rbx-loom\state.json
rbx-loom invalidate --state .rbx-loom\state.json --project path\to\rojo-project
rbx-loom report --state .rbx-loom\state.json --out .rbx-loom\report.html
```

## Tests

```powershell
python -m unittest discover -s tests -v
ruff check src tests
mypy src
```
