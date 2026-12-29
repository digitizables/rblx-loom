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

## Core capabilities (v0.2)

- **Wiring & Pre-Edit Dependency Gate (`rbx_loom.wiring`):** Scans `.luau` trees (and live Studio `LuaSourceContainer`s/tags/attributes via `scan_live_project`) for `require()`, `RemoteEvent`/`RemoteFunction` traffic, `CollectionService` tags, and `Attribute` keys, enforces `PreEditGate` dependency coverage before mutations, and flags tag/attribute mismatches before playtesting.
- **Loop-1 Black-Box Runtime Observer & Loop-2 HTN Compiler (`rbx_loom.observer`, `rbx_loom.compiler`):** Observes only player-visible runtime state (`PlayerGui`, nearby `ProximityPrompt`s/`ClickDetector`s, `leaderstats`, and UI overlap/off-screen warnings—never server script source) and compiles successful discovery traces into deterministic, zero-LLM `playtest(steps=...)` HTNs.
- **Live Studio Subtree Snapshot, Semantic Diff & Rollback (`rbx_loom.snapshots`, `rbx_loom.checkpoints`):** Captures `apply_instances`-compatible Studio subtree snapshots, computes semantic `+added/-removed/~modified` diffs, selectively invalidates affected checkpoints and transitive dependents, and rolls back both `.luau` files and live Studio subtrees if any protected check regresses.
- **State–View Evidence & HTML Reports (`rbx_loom.evidence`, `rbx_loom.studio_bridge`):** Binds before/after screenshots, Server/Client state probes, and UI overlap warnings, extracts failure keyframes via optional `ffmpeg`, and renders a self-contained HTML report.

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
rbx-loom gate --project path\to\rojo-project --target ShopServer --observed ShopServer.luau ShopConfig.luau
rbx-loom compile --trace trace.json --out checks\shop.htn.json
rbx-loom snapshot --root Workspace.Shop --out .rbx-loom\shop-before.json
rbx-loom diff --before .rbx-loom\shop-before.json --after .rbx-loom\shop-after.json
rbx-loom run --state .rbx-loom\state.json --project path\to\rojo-project --report-out .rbx-loom\report.html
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
