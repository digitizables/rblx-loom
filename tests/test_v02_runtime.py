from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from rblx_loom import __version__
from rblx_loom.__main__ import main
from rblx_loom.checkpoints import Checkpoint, CheckpointStore
from rblx_loom.compiler import DiscoveryTrace, compile_trace_to_htn
from rblx_loom.observer import DiscoverySession, detect_ui_warnings, observe_runtime_luau
from rblx_loom.plugin import PLUGIN
from rblx_loom.snapshots import (
    capture_subtree_luau,
    diff_subtrees,
    restore_specs_from_snapshot,
    save_snapshot,
)
from rblx_loom.studio_bridge import (
    restore_subtree_snapshot,
    run_trial_on_studio,
    scan_live_project,
    verify_checkpoint,
)
from rblx_loom.wiring import PreEditGate, scan_luau_dir


class ObserverAndBridgeTests(unittest.TestCase):
    def test_detect_ui_warnings_flags_zero_offscreen_and_button_overlap(self) -> None:
        warnings = detect_ui_warnings([
            {
                "path": "PlayerGui.HUD.BuyBtn",
                "clickable": True,
                "abs_position": [10, 10],
                "abs_size": [100, 40],
                "zero_size": False,
                "off_screen": False,
            },
            {
                "path": "PlayerGui.HUD.SellBtn",
                "clickable": True,
                "abs_position": [50, 20],
                "abs_size": [100, 40],
                "zero_size": False,
                "off_screen": False,
            },
            {
                "path": "PlayerGui.HUD.Ghost",
                "clickable": True,
                "abs_position": [-200, 0],
                "abs_size": [0, 20],
                "zero_size": True,
                "off_screen": True,
            },
        ])
        self.assertIn("zero_size: PlayerGui.HUD.Ghost", warnings)
        self.assertIn("off_screen: PlayerGui.HUD.Ghost", warnings)
        self.assertIn("button_overlap: PlayerGui.HUD.BuyBtn overlaps PlayerGui.HUD.SellBtn", warnings)

    def test_discovery_session_loop1_to_htn_compilation(self) -> None:
        code = observe_runtime_luau(radius=50, max_items=20)
        self.assertIn("ProximityPrompt", code)
        calls: list[tuple] = []
        playing = {"flag": False}

        def start() -> None:
            playing["flag"] = True
            calls.append(("start",))

        def stop() -> None:
            playing["flag"] = False
            calls.append(("stop",))

        def walk_to(**kw: object) -> str:
            calls.append(("walk_to", kw))
            if kw.get("instance_path") == "Workspace.Bad":
                raise RuntimeError("blocked")
            return "ok"

        agent = SimpleNamespace(
            playtest=SimpleNamespace(
                state=lambda: SimpleNamespace(playing=playing["flag"]),
                start=start,
                stop=stop,
                sleep=lambda s: calls.append(("sleep", s)),
            ),
            luau=SimpleNamespace(
                run_json=lambda *_a, **_kw: {
                    "ok": True,
                    "character_position": [0, 3, 0],
                    "health": 100,
                    "max_health": 100,
                    "leaderstats": {"Coins": 10},
                    "visible_gui": [],
                    "nearby_interactables": [{"kind": "ProximityPrompt", "path": "Workspace.Shop.Prompt"}],
                },
                query=lambda *_a, **_kw: True,
            ),
            input=SimpleNamespace(
                walk_to=walk_to,
                press=lambda key, **kw: calls.append(("press", key, kw)) or "ok",
                click=lambda **kw: calls.append(("click", kw)) or "ok",
                type_text=lambda text, **kw: "ok",
            ),
            capture=SimpleNamespace(screenshot=lambda **kw: ["shot1.png"]),
        )

        actions = iter([
            {"action": "walk_to", "instance_path": "Workspace.Bad"},
            {"action": "walk_to", "instance_path": "Workspace.Shop.Prompt", "milestone": "at_shop"},
            {"action": "press", "key": "E"},
            {"done": True, "completed": True},
        ])
        session = DiscoverySession(agent, objective="Trigger shop", dependencies=["src/Shop.luau"])
        trace, htn = session.run_loop(lambda _obs, _idx: next(actions))
        self.assertFalse(playing["flag"])
        self.assertTrue(trace.completed)
        assert htn is not None
        self.assertEqual(len(htn.playtest_steps), 2)
        self.assertEqual(htn.playtest_steps[0]["instance_path"], "Workspace.Shop.Prompt")
        self.assertEqual(session.screenshots, ["shot1.png"])

    def test_snapshot_diff_restore_and_live_trial_rollback(self) -> None:
        luau = capture_subtree_luau("Workspace.Shop")
        self.assertIn("HttpService:JSONEncode", luau)
        self.assertIn('scale = "rgb"', luau)
        before = {
            "root": "Workspace.Shop",
            "specs": [
                {
                    "path": "Workspace.Shop",
                    "parent": "Workspace",
                    "name": "Shop",
                    "class_name": "Model",
                    "properties": {},
                    "attributes": {"Open": True},
                    "tags": ["ShopTag"],
                },
                {
                    "path": "Workspace.Shop.Counter",
                    "parent": "Workspace.Shop",
                    "name": "Counter",
                    "class_name": "Part",
                    "properties": {"Size": {"type": "Vector3", "x": 4, "y": 2, "z": 2}},
                    "attributes": {},
                    "tags": [],
                },
            ],
        }
        after = {
            "root": "Workspace.Shop",
            "specs": [
                {
                    "path": "Workspace.Shop",
                    "parent": "Workspace",
                    "name": "Shop",
                    "class_name": "Model",
                    "properties": {},
                    "attributes": {"Open": False},
                    "tags": ["ShopTag"],
                },
                {
                    "path": "Workspace.Shop.ExtraFolder",
                    "parent": "Workspace.Shop",
                    "name": "ExtraFolder",
                    "class_name": "Folder",
                    "properties": {},
                    "attributes": {},
                    "tags": [],
                },
                {
                    "path": "Workspace.Shop.ExtraFolder.Junk",
                    "parent": "Workspace.Shop.ExtraFolder",
                    "name": "Junk",
                    "class_name": "Part",
                    "properties": {},
                    "attributes": {},
                    "tags": [],
                },
            ],
        }
        diff = diff_subtrees(before, after)
        self.assertEqual(diff["added"], ["Workspace.Shop.ExtraFolder", "Workspace.Shop.ExtraFolder.Junk"])
        self.assertEqual(diff["removed"], ["Workspace.Shop.Counter"])
        self.assertEqual(diff["modified"][0]["path"], "Workspace.Shop")
        self.assertEqual(len(restore_specs_from_snapshot(before)), 2)

        destroyed: list[str] = []
        applied: list[list[dict]] = []
        live_snap = {"current": after}

        agent = SimpleNamespace(
            playtest=SimpleNamespace(
                stop=lambda: None,
                run=lambda **kw: SimpleNamespace(
                    passed=(script_file.read_text(encoding="utf-8") == "good\n"),
                    failures=[] if script_file.read_text(encoding="utf-8") == "good\n" else ["boom"],
                    screenshots=["after.png"],
                    probes=[],
                    console=SimpleNamespace(errors=[]),
                    video=None,
                    notes=[],
                ),
            ),
            luau=SimpleNamespace(run_json=lambda *_a, **_kw: live_snap["current"]),
            datamodel=SimpleNamespace(
                destroy=lambda path, **_kw: destroyed.append(path),
                apply=lambda specs, **_kw: applied.append(specs) or [s["name"] for s in specs],
                query_scene=lambda *_a, **_kw: {"items": []},
            ),
            capture=SimpleNamespace(screenshot=lambda **_kw: ["before.png"]),
            scripts=SimpleNamespace(read=lambda _p: SimpleNamespace(source="")),
        )

        # restore_subtree_snapshot destroys deepest added child first, then applies specs
        restore_res = restore_subtree_snapshot(agent, before)
        self.assertEqual(
            destroyed,
            ["Workspace.Shop.ExtraFolder.Junk", "Workspace.Shop.ExtraFolder"],
        )
        self.assertEqual(restore_res["applied_count"], 2)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_file = root / "Shop.luau"
            script_file.write_text("good\n", encoding="utf-8")
            htn = compile_trace_to_htn(
                DiscoveryTrace.from_dict({
                    "objective": "Verify shop",
                    "completed": True,
                    "steps": [{"action": "wait", "seconds": 0.2}],
                })
            )
            htn_path = root / "checks" / "shop.htn.json"
            htn.save(htn_path)

            store = CheckpointStore(root / ".rblx-loom" / "state.json")
            store.register(
                Checkpoint(
                    "shop_ok",
                    "Shop works",
                    files=["Shop.luau"],
                    studio_paths=["Workspace.Shop"],
                    htn_path="checks/shop.htn.json",
                )
            )
            store.register(
                Checkpoint(
                    "target_fix",
                    "Fix target",
                    files=["Shop.luau"],
                    studio_paths=["Workspace.Shop"],
                    htn_path="checks/shop.htn.json",
                )
            )
            updated, ev = verify_checkpoint(agent, store, store.checkpoints["shop_ok"], project_dir=root)
            self.assertEqual(updated.status, "passing")
            self.assertEqual(ev.before_image, "before.png")

            def _bad_candidate() -> None:
                script_file.write_text("bad\n", encoding="utf-8")
                live_snap["current"] = after

            outcome = run_trial_on_studio(
                agent,
                store,
                "target_fix",
                hypothesis="Bad refactor",
                project_dir=root,
                tracked_files=["Shop.luau"],
                studio_roots=["Workspace.Shop"],
                apply_candidate_fn=_bad_candidate,
            )
            self.assertTrue(outcome["rolled_back"])
            self.assertEqual(script_file.read_text(encoding="utf-8"), "good\n")

    def test_pre_edit_gate_cli_and_live_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "A.luau").write_text("local B = require(script.Parent.B)\n", encoding="utf-8")
            (root / "B.luau").write_text("return 1\n", encoding="utf-8")

            graph = scan_luau_dir(root)
            gate = PreEditGate(graph)
            check1 = gate.check("A")
            self.assertFalse(check1["ready"])
            self.assertEqual(set(check1["missing"]), {"A.luau", "B.luau"})

            gate.record_observed(["A.luau", "B.luau"])
            check2 = gate.check("A")
            self.assertTrue(check2["ready"])

            self.assertEqual(main(["gate", "--project", str(root), "--target", "A"]), 1)
            self.assertEqual(
                main(["gate", "--project", str(root), "--target", "A", "--observed", "A.luau", "B.luau"]),
                0,
            )

            b_snap = root / "b.json"
            a_snap = root / "a.json"
            save_snapshot({"root": "Workspace", "specs": []}, b_snap)
            save_snapshot({"root": "Workspace", "specs": []}, a_snap)
            self.assertEqual(main(["diff", "--before", str(b_snap), "--after", str(a_snap)]), 0)

            # Live scan without local Rojo directory reads Studio LuaSourceContainers
            live_agent = SimpleNamespace(
                datamodel=SimpleNamespace(
                    query_scene=lambda container, **kw: {
                        "items": (
                            [{"path": "ServerScriptService.Main", "tags": [], "attributes": {}}]
                            if container == "ServerScriptService"
                            and kw.get("class_name") == "LuaSourceContainer"
                            else [{"path": "Workspace.P", "tags": ["LiveTag"], "attributes": {"Speed": 5}}]
                            if container == "Workspace" and kw.get("class_name") is None
                            else []
                        )
                    }
                ),
                scripts=SimpleNamespace(read=lambda _p: SimpleNamespace(source="part:HasTag('LiveTag')\n")),
            )
            live_graph = scan_live_project(live_agent)
            self.assertIn("game.ServerScriptService.Main", live_graph.scripts)
            self.assertEqual(live_graph.find_contract_mismatches(), [])

            try:
                manifest = PLUGIN.manifest()
            except ImportError:
                return
            self.assertEqual(manifest.version, __version__)
            gate_out = PLUGIN.invoke(
                "gate",
                {"project_dir": str(root), "target": "A", "observed_csv": "A.luau,B.luau"},
                context=None,
            )
            self.assertTrue(gate_out["ready"])
            with self.assertRaises(PermissionError):
                PLUGIN.invoke(
                    "verify",
                    {"state_file": str(root / "missing.json")},
                    context=SimpleNamespace(confirmed=False),
                )


if __name__ == "__main__":
    unittest.main()
