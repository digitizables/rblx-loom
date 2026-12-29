from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rblx_loom import __version__
from rblx_loom.__main__ import main
from rblx_loom.compiler import (
    DiscoveryTrace,
    build_replication_probe,
    compile_trace_to_htn,
    with_respawn_lifecycle,
)
from rblx_loom.explorer import OpenAICompatibleExplorerPolicy, discover_objective
from rblx_loom.observer import RuntimeObservation, audit_ui_resolutions, detect_ui_warnings
from rblx_loom.plugin import PLUGIN


class V04ExplorerAndUiTests(unittest.TestCase):
    def test_world_to_hud_occlusion_and_multiresolution_audit(self) -> None:
        visible_gui = [
            {
                "path": "PlayerGui.HUD.RootWrapper",
                "clickable": False,
                "bg_transparency": 1.0,
                "abs_position": [0, 0],
                "abs_size": [1920, 1080],
                "zero_size": False,
                "off_screen": False,
            },
            {
                "path": "PlayerGui.HUD.ShopBtn",
                "clickable": True,
                "top_level_in_screen": True,
                "bg_transparency": 0.0,
                "abs_position": [200, 150],
                "abs_size": [160, 60],
                "udim_pos": [0.0, 720, 0.0, 150],
                "udim_size": [0.0, 200, 0.0, 60],
                "anchor_point": [0.0, 0.0],
                "zero_size": False,
                "off_screen": False,
            },
            {
                "path": "PlayerGui.HUD.LeftBtn",
                "clickable": True,
                "top_level_in_screen": True,
                "bg_transparency": 0.0,
                "abs_position": [20, 150],
                "abs_size": [120, 60],
                "udim_pos": [0.5, 0, 0.0, 150],
                "udim_size": [0.0, 160, 0.0, 60],
                "anchor_point": [0.0, 0.0],
                "zero_size": False,
                "off_screen": False,
            },
        ]
        interactables = [
            {
                "kind": "BillboardGui",
                "path": "Workspace.Sign.Board",
                "on_screen": True,
                "screen_pos": [250, 180],  # inside ShopBtn (not flagged as wrapper!)
            }
        ]
        warnings = detect_ui_warnings(visible_gui, interactables=interactables)
        self.assertEqual(
            warnings,
            ["world_hud_occlusion: Workspace.Sign.Board occluded by PlayerGui.HUD.ShopBtn"],
        )

        # At 1280x720: LeftBtn is at x=640..800 overlapping ShopBtn at x=720..920;
        # at 844x390: ShopBtn (720..920) clips off the 844px right edge!
        vp = audit_ui_resolutions(visible_gui)
        self.assertIn("laptop_720p", vp)
        self.assertTrue(any("viewport_overlap[laptop_720p]" in w for w in vp["laptop_720p"]))
        self.assertIn("mobile_landscape", vp)
        self.assertTrue(any("viewport_clip[mobile_landscape]" in w for w in vp["mobile_landscape"]))

    def test_respawn_lifecycle_and_replication_probes(self) -> None:
        base = compile_trace_to_htn(
            DiscoveryTrace.from_dict({
                "objective": "Buy gear",
                "completed": True,
                "steps": [{"action": "press", "key": "E", "milestone": "bought"}],
            })
        )
        wrapped = with_respawn_lifecycle(base, wait_seconds=5.5)
        self.assertIn("(+ respawn lifecycle)", wrapped.objective)
        self.assertEqual([t["name"] for t in wrapped.tasks], ["bought", "respawn_lifecycle"])
        probe_ids = [s.get("id") for s in wrapped.playtest_steps if s.get("action") == "probe"]
        self.assertEqual(probe_ids, ["respawn_alive", "no_duplicate_screengui"])

        rep_steps = build_replication_probe(
            probe_id="coins_sync",
            server_luau="game.Players:GetPlayers()[1]:SetAttribute('Coins', 99)",
            client_expression="game.Players.LocalPlayer:GetAttribute('Coins')",
            expected=99,
            wait_seconds=0.5,
        )
        self.assertEqual([s["action"] for s in rep_steps], ["luau", "wait", "probe"])
        self.assertEqual(rep_steps[2]["equals"], 99)

    def test_structural_sweeper_visits_world_and_ui_and_compiles_htn(self) -> None:
        playing = {"flag": False}
        actions: list[tuple] = []

        def start() -> None:
            playing["flag"] = True

        def stop() -> None:
            playing["flag"] = False

        agent = SimpleNamespace(
            playtest=SimpleNamespace(
                state=lambda: SimpleNamespace(playing=playing["flag"]),
                start=start,
                stop=stop,
                sleep=lambda s: actions.append(("wait", s)),
            ),
            luau=SimpleNamespace(
                run_json=lambda *_a, **_kw: {
                    "ok": True,
                    "character_position": [0, 3, 0],
                    "health": 100,
                    "max_health": 100,
                    "visible_gui": [
                        {
                            "path": "PlayerGui.HUD.MenuBtn",
                            "clickable": True,
                            "abs_position": [10, 10],
                            "abs_size": [100, 40],
                            "zero_size": False,
                            "off_screen": False,
                        }
                    ],
                    "nearby_interactables": [
                        {"kind": "ProximityPrompt", "path": "Workspace.Door.Prompt", "distance": 5.0},
                        {"kind": "ClickDetector", "path": "Workspace.Lever.Click", "distance": 12.0},
                    ],
                },
                query=lambda *_a, **_kw: True,
                run=lambda *_a, **_kw: None,
            ),
            input=SimpleNamespace(
                walk_to=lambda **kw: actions.append(("walk_to", kw.get("instance_path"))) or "ok",
                press=lambda key, **kw: actions.append(("press", key)) or "ok",
                click=lambda **kw: actions.append(("click", kw.get("instance_path"))) or "ok",
                type_text=lambda *_a, **_kw: "ok",
            ),
            capture=SimpleNamespace(screenshot=lambda **_kw: ["shot.png"]),
            console=SimpleNamespace(read=lambda: SimpleNamespace(errors=[])),
        )

        report = discover_objective(
            agent,
            objective="Sweep all triggers",
            mode="sweep",
            max_steps=12,
            include_respawn=True,
        )
        self.assertFalse(playing["flag"])
        self.assertEqual(
            report.visited_interactables,
            ["Workspace.Door.Prompt", "Workspace.Lever.Click"],
        )
        self.assertEqual(report.clicked_buttons, ["PlayerGui.HUD.MenuBtn"])
        assert report.compiled_htn is not None
        self.assertEqual(report.compiled_htn.tasks[-1]["name"], "respawn_lifecycle")
        self.assertEqual(report.to_dict()["schema"], "rblx-loom.discover/1")

    def test_llm_explorer_policy_cli_and_plugin(self) -> None:
        responses = iter([
            json.dumps({
                "choices": [
                    {"message": {"content": '{"action": "walk_to", "instance_path": "Workspace.Goal"}'}}
                ]
            }),
            json.dumps({"choices": [{"message": {"content": '{"done": true, "completed": true}'}}]}),
        ])
        policy = OpenAICompatibleExplorerPolicy("Reach Goal", api_key="test-key")
        obs = RuntimeObservation.from_dict({"character_position": [0, 3, 0], "nearby_interactables": []})
        with (
            patch("rblx_loom.explorer.shutil.which", return_value="curl"),
            patch(
                "rblx_loom.explorer.subprocess.run",
                side_effect=lambda *_a, **_kw: SimpleNamespace(
                    returncode=0, stdout=next(responses), stderr=""
                ),
            ),
        ):
            d1 = policy(obs, 0)
            d2 = policy(obs, 1)
        self.assertEqual(d1["action"], "walk_to")
        self.assertTrue(d2["done"] and d2["completed"])

        # CLI & plugin smoke tests
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            obs_file = root / "obs.json"
            obs_file.write_text(
                json.dumps({
                    "visible_gui": [
                        {
                            "path": "PlayerGui.HUD.Tiny",
                            "clickable": True,
                            "abs_position": [10, 10],
                            "abs_size": [80, 30],
                            "zero_size": False,
                            "off_screen": False,
                        }
                    ],
                    "nearby_interactables": [],
                }),
                encoding="utf-8",
            )
            self.assertEqual(main(["ui-audit", "--obs", str(obs_file)]), 0)

            htn = compile_trace_to_htn(
                DiscoveryTrace.from_dict({
                    "objective": "Jump",
                    "completed": True,
                    "steps": [{"action": "press", "key": "Space"}],
                })
            )
            htn_in = root / "in.htn.json"
            htn_out = root / "out.htn.json"
            htn.save(htn_in)
            self.assertEqual(main(["add-respawn", "--htn", str(htn_in), "--out", str(htn_out)]), 0)
            self.assertTrue(htn_out.is_file())

            try:
                manifest = PLUGIN.manifest()
            except ImportError:
                return
            self.assertEqual(manifest.version, __version__)
            audit_res = PLUGIN.invoke("ui_audit", {"obs_file": str(obs_file)}, context=None)
            self.assertEqual(audit_res["ui_warnings"], [])
            resp_res = PLUGIN.invoke("add_respawn", {"htn_file": str(htn_in)}, context=None)
            self.assertIn("(+ respawn lifecycle)", resp_res["objective"])
            with self.assertRaises(PermissionError):
                PLUGIN.invoke(
                    "discover",
                    {"objective": "Test"},
                    context=SimpleNamespace(confirmed=False),
                )


if __name__ == "__main__":
    unittest.main()
