from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rblx_loom.__main__ import main
from rblx_loom.checkpoints import Checkpoint, CheckpointStore
from rblx_loom.evidence import StateViewEvidence, render_html_report
from rblx_loom.plugin import PLUGIN


class EvidenceCliPluginTests(unittest.TestCase):
    def test_html_report_and_cli_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Main.luau").write_text("part:HasTag('MissingTag')\n", encoding="utf-8")
            trace_file = root / "trace.json"
            trace_file.write_text(
                json.dumps({
                    "objective": "Jump once",
                    "completed": True,
                    "steps": [{"action": "press", "key": "Space"}],
                }),
                encoding="utf-8",
            )
            state_file = root / ".rblx-loom" / "state.json"
            store = CheckpointStore(state_file)
            store.register(Checkpoint("boot", "Boot check", files=["Main.luau"]))
            store.mark_result("boot", passed=True, project_dir=root)
            store.save()

            self.assertEqual(main(["scan", "--project", str(root)]), 0)
            self.assertEqual(main(["context", "--project", str(root), "--target", "Main"]), 0)
            out_htn = root / "out.htn.json"
            self.assertEqual(main(["compile", "--trace", str(trace_file), "--out", str(out_htn)]), 0)
            self.assertTrue(out_htn.is_file())
            self.assertEqual(main(["status", "--state", str(state_file)]), 0)

            (root / "Main.luau").write_text("part:HasTag('MissingTag')\n-- edit\n", encoding="utf-8")
            self.assertEqual(main(["invalidate", "--state", str(state_file), "--project", str(root)]), 0)

            report_path = root / "report.html"
            rc = main(
                ["report", "--state", str(state_file), "--project", str(root), "--out", str(report_path)]
            )
            self.assertEqual(rc, 0)
            html_body = report_path.read_text(encoding="utf-8")
            self.assertIn("MissingTag", html_body)
            self.assertIn("stale", html_body)

            ev_html = render_html_report(
                title="Test",
                checkpoints=[],
                evidence=[StateViewEvidence("boot", passed=True, note="ok")],
            )
            self.assertIn("State–View Evidence", ev_html)

    def test_plugin_manifest_and_invoke(self) -> None:
        try:
            manifest = PLUGIN.manifest()
        except ImportError:
            self.skipTest("roblox_studio_plugin_host not installed in test env")
        self.assertEqual(manifest.id, "loom")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "S.luau").write_text("return 1\n", encoding="utf-8")
            out = PLUGIN.invoke("scan", {"project_dir": str(root)}, context=None)
            self.assertIn("S.luau", out["scripts"])


if __name__ == "__main__":
    unittest.main()
