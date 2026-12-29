from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rblx_loom import __version__
from rblx_loom.__main__ import main
from rblx_loom.balancer import (
    SCOPE_NOTICE,
    BalanceParam,
    BalanceSweeper,
    build_offline_spec_evaluator,
)
from rblx_loom.checkpoints import Checkpoint, CheckpointStore
from rblx_loom.compiler import DiscoveryTrace, compile_trace_to_htn
from rblx_loom.evidence import render_html_report
from rblx_loom.keyframes import (
    FrameScore,
    OpenAICompatibleVLMRanker,
    rank_bug_keyframes,
)
from rblx_loom.plugin import PLUGIN
from rblx_loom.studio_bridge import run_luau_balance_sweep, verify_checkpoint


class TriageAndBalanceTests(unittest.TestCase):
    def test_keyframe_ranking_fallback_and_category_reliability_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f1 = root / "keyframe_001.png"
            f2 = root / "keyframe_002.png"
            f3 = root / "keyframe_003.png"
            f1.write_bytes(b"a" * 100)
            f2.write_bytes(b"b" * 100)
            f3.write_bytes(b"c" * 900)  # largest visual delta

            res_vfx = rank_bug_keyframes([f1, f2, f3], "Particles missing", category="animation_vfx")
            self.assertEqual(res_vfx.top_frame, str(f3))
            self.assertIn("0.51", res_vfx.reliability_note)

            res_light = rank_bug_keyframes([f1, f2, f3], "Shadow clipped", category="lighting_shadow")
            self.assertIn("0.94", res_light.reliability_note)

    def test_openai_compatible_vlm_ranker_parses_multimodal_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f1 = root / "k1.png"
            f2 = root / "k2.png"
            f1.write_bytes(b"\x89PNG\r\n\x1a\n1")
            f2.write_bytes(b"\x89PNG\r\n\x1a\n2")

            fake_resp = json.dumps({
                "choices": [{
                    "message": {
                        "content": json.dumps({
                            "scores": [
                                {"index": 0, "score": 0.25, "rationale": "Normal HUD"},
                                {"index": 1, "score": 0.96, "rationale": "Button overlaps text"},
                            ]
                        })
                    }
                }]
            })
            ranker = OpenAICompatibleVLMRanker(api_key="test-key", model="gpt-4o-mini")
            with (
                patch("rblx_loom.keyframes.shutil.which", return_value="curl"),
                patch(
                    "rblx_loom.keyframes.subprocess.run",
                    return_value=SimpleNamespace(returncode=0, stdout=fake_resp, stderr=""),
                ) as run_mock,
            ):
                scored = ranker([f1, f2], "HUD overlap", "ui_hud")

            self.assertTrue(run_mock.called)
            self.assertEqual(scored[0].frame_path, str(f2))
            self.assertEqual(scored[0].score, 0.96)
            self.assertEqual(scored[0].method, "vlm:gpt-4o-mini")

    def test_verify_checkpoint_surfaces_top_bug_frame_into_html_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            htn = compile_trace_to_htn(
                DiscoveryTrace.from_dict({
                    "objective": "Buy potion",
                    "completed": True,
                    "steps": [{"action": "wait", "seconds": 0.1}],
                })
            )
            htn.save(root / "checks" / "buy.htn.json")
            video_file = root / "fail.mp4"
            video_file.write_bytes(b"fake-mp4")
            kf_path = root / ".rblx-loom" / "keyframes" / "buy" / "keyframe_002.png"
            kf_path.parent.mkdir(parents=True, exist_ok=True)
            kf_path.write_bytes(b"png")

            store = CheckpointStore(root / ".rblx-loom" / "state.json")
            store.register(Checkpoint("buy", "Buy potion", htn_path="checks/buy.htn.json"))

            agent = SimpleNamespace(
                playtest=SimpleNamespace(
                    run=lambda **_kw: SimpleNamespace(
                        passed=False,
                        failures=["Shop UI overlap"],
                        screenshots=[],
                        probes=[],
                        console=SimpleNamespace(errors=["UI error"]),
                        video={"video_path": str(video_file)},
                        notes=[],
                    )
                ),
                capture=SimpleNamespace(screenshot=lambda **_kw: []),
            )

            with patch("rblx_loom.keyframes.extract_bug_keyframes", return_value=[kf_path]):
                updated, ev = verify_checkpoint(
                    agent,
                    store,
                    store.checkpoints["buy"],
                    project_dir=root,
                    bug_category="ui_hud",
                    frame_ranker=lambda frames, _bug, _cat: [
                        FrameScore(str(frames[0]), 0.91, "Shop overlaps", method="mock_vlm")
                    ],
                )
            self.assertEqual(updated.status, "failing")
            self.assertEqual(ev.top_bug_frame, str(kf_path))
            html_out = render_html_report(
                title="RblxLoom",
                checkpoints=[cp.to_dict() for cp in store.checkpoints.values()],
                evidence=[ev],
            )
            self.assertIn("keyframe_002.png", html_out)
            self.assertIn("0.83", html_out)

    def test_balance_sweeper_adaptive_replicates_and_luau_bridge(self) -> None:
        params = [
            BalanceParam("Damage", low=5, high=50, kind="int"),
            BalanceParam("CostScale", low=1.0, high=3.0, step=0.25),
        ]
        spec = {
            "name": "combat_pacing",
            "params": [
                {"name": "Damage", "low": 5, "high": 50, "kind": "int"},
                {"name": "CostScale", "low": 1.0, "high": 3.0, "step": 0.25},
            ],
            "constants": {"EnemyHP": 100.0},
            "targets": {"ttk": 4.0, "cost_ratio": 1.5},
            "formulas": {
                "ttk": "EnemyHP / max(1.0, Damage)",
                "cost_ratio": "CostScale",
            },
            "noise_std": 0.02,
        }
        evaluator = build_offline_spec_evaluator(spec)
        report = BalanceSweeper(params, name="combat_pacing", seed=7).run(
            evaluator,
            budget=16,
            initial_replicates=1,
            top_k_adaptive=3,
            extra_replicates=3,
            heldout_seeds=4,
        )
        self.assertGreater(report.best_score, -0.15)
        self.assertGreater(report.heldout_score, -0.15)
        self.assertEqual(report.scope_notice, SCOPE_NOTICE)
        self.assertTrue(any(c.replicates == 4 for c in report.candidates))
        payload = report.to_dict()
        self.assertEqual(payload["schema"], "rblx-loom.balance/1")
        self.assertIn("Damage =", payload["luau_overrides"])

        # Mocked Luau Edit VM sweep
        def fake_run_json(code: str, **_kw: object) -> dict[str, float]:
            # Extract JSON passed to JSONDecode
            marker = "local PARAMS = HttpService:JSONDecode("
            line = next(ln for ln in code.splitlines() if ln.startswith(marker))
            inner = json.loads(line[len(marker) : -1])
            p = json.loads(inner)
            dmg = float(p["Damage"])
            err = (100.0 / max(1.0, dmg)) - 4.0
            return {"score": -(err * err), "ttk": 100.0 / max(1.0, dmg)}

        agent = SimpleNamespace(luau=SimpleNamespace(run_json=fake_run_json))
        luau_report = run_luau_balance_sweep(
            agent,
            [BalanceParam("Damage", low=10, high=40, kind="int")],
            "function simulate(p, seed) return { score = 0 } end",
            budget=8,
            replicates=1,
            heldout_seeds=2,
        )
        self.assertAlmostEqual(float(luau_report.best_params["Damage"]), 25, delta=3)

        # CLI & Plugin coverage
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec_path = root / "spec.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            out_path = root / "best.json"
            self.assertEqual(
                main(["balance", "--spec", str(spec_path), "--budget", "8", "--out", str(out_path)]),
                0,
            )
            self.assertTrue(out_path.is_file())

            vid = root / "missing.mp4"
            self.assertEqual(
                main(["triage", "--video", str(vid), "--bug", "Door stuck", "--out-dir", str(root / "kf")]),
                0,
            )

            try:
                manifest = PLUGIN.manifest()
            except ImportError:
                return
            self.assertEqual(manifest.version, __version__)
            bal_res = PLUGIN.invoke("balance_sweep", {"spec_file": str(spec_path), "budget": 6}, context=None)
            self.assertEqual(bal_res["schema"], "rblx-loom.balance/1")
            tri_res = PLUGIN.invoke(
                "triage_video",
                {"video_file": str(vid), "bug": "Door stuck", "out_dir": str(root / "kf")},
                context=None,
            )
            self.assertEqual(tri_res["extracted_frames"], [])


if __name__ == "__main__":
    unittest.main()
