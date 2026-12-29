# RFC-0001: RblxLoom — Dependency-Wired, HTN-Compiled, Rollback-Guarded Engineering for Roblox Studio

- **Status:** Draft v0.1 (Initial Scaffold)
- **Author:** Paul Beck
- **Package / CLI:** `rblx-loom`
- **Companion driver:** [RblxMCP](../../rblx-mcp-server) (`rblx-mcp-server`)

## 1. Motivation & Empirical Grounding

General coding harnesses (Claude Code, Codex, Hermes) handle file edits and Git well, but Roblox Studio projects span **two tightly coupled state planes**: `.luau` source scripts and a live 3D/UI `DataModel` (`.rbxl` instances, attributes, `CollectionService` tags, `RemoteEvent` wiring, and physics/replication). Recent 2025–2026 empirical benchmarks isolate four specific failure mechanisms:

1. **Task-specific pre-edit dependency coverage predicts success.** In Roblox's *OpenGameEval* benchmark (84 Studio tasks, 13 frontier models), observing the specific scripts and instances a task depends on *before* the first mutation raises pass probability by **+13.4 pp** on scene tasks and **+9.8 pp** on script tasks, whereas generic exploration volume shows no reliable gain on script-only work[1].
2. **Buildable is not playable.** In *CEGame-Bench* across five engines including Roblox Studio, agents score **8.9–9.7/10** on build/load integration yet reach the game's ending in only **16%** of runs; strong runs still break on round restarts and screen layout overlaps (e.g., HUD/system buttons overlapping world elements in Roblox's *Relay Foundry*)[2]. *Game Completion Boost* (GCB) raises scores by **+14.1 to +24.3** points using requirement-directed checkpoints, action-linked state–view evidence, selective invalidation, and rollback-aware self-refinement with protected controls[2].
3. **Two-loop discovery-to-HTN compilation scales playtesting.** *Buddy* demonstrates that an off-the-shelf LLM without walkthroughs or training can solve multi-step 3D objectives using runtime observations, then compile successful traces into deterministic scripted Hierarchical Task Networks (HTNs) for low-cost regression execution[11].
4. **Keyframe selection pinpoints visual QA failures.** *Automated Bug Frame Retrieval* reduces gameplay video to a median **1.90%** of frames via FFmpeg while preserving **98.79%** of bug moments and reaching **0.89** top-1 accuracy with VLM ranking (`0.94` Lighting/Shadow, `0.86` Physics/Collision, `0.83` UI/HUD, `0.51` Animation/VFX)[12].

### Explicit Research Boundaries (Non-Goals in v0.1)

- **No personality-roleplay playtesters:** *MIMIC-Py* is a tool-porting paper whose algorithmic evaluation is deferred to prior work[10]; v0.1 uses objective-driven black-box play (like *Buddy*[11]) rather than persona roleplay prompts.
- **No unconstrained real-time 3D auto-balancing:** *RuleSmith* validated LLM self-play + Bayesian optimization only on a fast, turn-based 12-parameter grid game (*CivMini*) and explicitly notes larger rule spaces and partial observability remain open[13]. Any parameter tuning built later must target isolated deterministic `ModuleScript` rule loops rather than full 3D Studio physics.

## 2. System Architecture

RblxLoom (`rblx-loom`) is structured into four decoupled layers that run standalone offline and integrate optionally with `rblx-mcp-server` via `RobloxStudio.connect()` or the `rblx_mcp_server.plugins` entry point:

```
  Rojo / .luau tree ──┐
                      ├──► [1. Wiring Indexer] ──► Dependency Bundle & Contract Mismatches
  Live Studio (opt.) ─┘           │
                                  ▼
  Black-box Discovery ──► [2. HTN Compiler] ──► Deterministic playtest(steps=...) Artifact
                                  │
                                  ▼
  Edit / Repair Trial ──► [3. Checkpoint DAG] ──► Selective Invalidation & Protected Rollback
                                  │
                                  ▼
  Video / State-View  ──► [4. Evidence & HTML] ─► Keyframe Bug Pinpointing & Local Report
```

### 2.1 Wiring & Pre-Edit Dependency Indexer (`rblx_loom.wiring`)

- Parses `.luau` files (and optionally live Studio scripts/tags via `scene_query`) to extract:
  - `require(...)` imports
  - `CollectionService` tags (`AddTag`, `HasTag`, `RemoveTag`, `GetTagged`, `GetInstanceAddedSignal`, `GetInstanceRemovedSignal`)
  - Attribute reads/writes (`GetAttribute`, `SetAttribute`, `GetAttributeChangedSignal`)
  - Remote traffic (`FireServer`, `FireClient`, `FireAllClients`, `InvokeServer`, `OnServerEvent`, `OnClientEvent`, `OnServerInvoke`)
- Outputs a **dependency bundle** for any target script or subsystem so an agent inspects every touched dependency before its first edit[1], plus static **contract mismatch warnings** (e.g., a tag read in code that is never added in code or present in the place).

### 2.2 Two-Loop Discovery → HTN Trace Compiler (`rblx_loom.compiler`)

- **Loop 1 (Discovery, external/agent-driven):** An agent explores using runtime observations only (player coordinates, visible UI buttons/text, nearby `ProximityPrompt`/`ClickDetector` targets, console delta—no script source cheats) to complete an objective[11].
- **Loop 2 (Compilation, `rblx_loom.compiler`):** Normalizes the raw action trace—coalescing consecutive waits, pruning no-op/failed steps, preserving milestone assertions and state probes—and emits a deterministic `CompiledHTN` whose `playtest_steps` map directly to `rblx-mcp-server`'s `playtest(steps=...)` schema. Re-running the compiled HTN costs zero LLM calls.

### 2.3 Checkpoint DAG, Selective Invalidation & Protected-Control Rollback (`rblx_loom.checkpoints`)

Directly implements *CEGame-Bench*'s GCB verification lifecycle[2]:

1. **Dependency-bound fingerprints:** Each `Checkpoint` records a `deps_fingerprint` computed from SHA-256 hashes of its mapped `.luau` files and/or Studio instance snapshots plus its upstream checkpoint IDs.
2. **Selective invalidation:** On any change, `CheckpointStore.invalidate_stale()` checks hashes and walks downstream DAG edges, marking only directly affected checkpoints and their transitive dependents as `stale` while preserving unaffected passes (and requiring a full-journey final pass before acceptance)[2].
3. **Protected-control repair trials:** `begin_trial()` snapshots both tracked files and Studio subtree specs, pins all currently passing checkpoints as **protected controls**, and `commit_or_rollback()` retains the candidate *only* when both the target checkpoint and every protected control pass on fresh execution; otherwise it restores the pre-trial snapshot and archives the rejected candidate[2].

### 2.4 State–View Evidence, Bug-Frame Retrieval & HTML Report (`rblx_loom.evidence`)

- Pairs each checkpoint result with synchronized **state–view evidence** (before/after viewport captures, Server/Client probe outputs, UI overlap/off-screen flags, and console errors)[2].
- When a `video_capture` recording accompanies a failed check, `extract_keyframes()` invokes `ffmpeg` (when installed on `PATH`) to sample candidate frames around failure timestamps for VLM/human triage—noting lower recall/precision expectations on Animation & VFX bugs (`F1 = 0.51` in [12]).
- Renders a self-contained HTML dashboard (`render_html_report()`) summarizing checkpoint states, wiring mismatches, trial rollbacks, and state–view cards.

## 3. Optional `rblx-mcp-server` Integration

- **Library bridge (`rblx_loom.studio_bridge`):** Imports `RobloxStudio` lazily so offline commands (`scan`, `context`, `compile`, `status`, `invalidate`, `report`) work with zero runtime dependencies, while `capture_subtree_snapshot()` / `restore_subtree_snapshot()` / `run_checkpoint()` drive Studio through `scene_query`, `apply_instances`, `destroy`, and `playtest(steps=...)`.
- **MCP Plugin (`rblx_loom.plugin`):** Registered via `[project.entry-points."rblx_mcp_server.plugins"]` so `rblx-mcp-server mcp --tools core,plugins` exposes `plugin_loom_scan`, `plugin_loom_context`, `plugin_loom_compile_trace`, and `plugin_loom_trial_status` without bloating `rblx-mcp-server`'s core schema set.

## 4. Phased Milestones

- **v0.1:** Offline & Studio-ready `wiring`, `compiler`, `checkpoints`, `evidence`, `studio_bridge`, `plugin`, CLI, and unit tests.
- **v0.2:** Loop-1 black-box runtime observer (`rblx_loom.observer` + UI overlap checks), live Studio subtree snapshots/semantic diffs/rollback (`rblx_loom.snapshots` + `studio_bridge`), `PreEditGate`, live Studio script scanning (`scan_live_project`), and `verify_checkpoint` / `run_trial_on_studio` orchestration.
- **v0.3:** FFmpeg scene-change/I-frame extraction + pluggable OpenAI-compatible VLM bug-frame ranker (`rblx_loom.keyframes` with `arXiv:2508.04895v1` category reliability caveats), and bounded deterministic rule-parameter sweeps (`rblx_loom.balancer` + `run_luau_balance_sweep`, strictly scoped per [13]).
- **v0.4 (current):** Built-in Loop-1 `StructuralSweeper` and `OpenAICompatibleExplorerPolicy` (`rblx_loom.explorer`), automated respawn lifecycle & Server→Client replication checks (`with_respawn_lifecycle`, `build_replication_probe`), and world-to-HUD occlusion + multi-resolution viewport UI audits (`audit_ui_resolutions`).

## Sources

[1] https://arxiv.org/abs/2610.02563v1 — OpenGameEval: Benchmarking Agentic Programming and Exploration in a Stateful Game Engine
[2] https://arxiv.org/abs/2610.26098v2 — From Code to Playable Systems: CEGame-Bench for Long-Horizon Game Creation Agents
[10] https://arxiv.org/abs/2604.07752v1 — MIMIC-Py: An Extensible Tool for Personality-Driven Automated Game Testing with Large Language Models
[11] https://arxiv.org/abs/2611.31570v1 — Off-the-Shelf Autonomous Agents for Game Playtesting (Buddy)
[12] https://arxiv.org/abs/2508.04895v1 — Automated Bug Frame Retrieval from Gameplay Videos Using Vision-Language Models
[13] https://arxiv.org/abs/2602.06232v2 — RuleSmith: Multi-Agent LLMs for Automated Game Balancing
