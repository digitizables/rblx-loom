from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rblx_loom.checkpoints import Checkpoint, CheckpointStore


class CheckpointTests(unittest.TestCase):
    def test_selective_invalidation_propagates_to_dependents_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "a.luau").write_text("return 1\n", encoding="utf-8")
            (project / "b.luau").write_text("return 2\n", encoding="utf-8")
            (project / "c.luau").write_text("return 3\n", encoding="utf-8")

            store = CheckpointStore(project / ".rblx-loom" / "state.json")
            store.register(Checkpoint("boot", "Boot", files=["a.luau"]))
            store.register(Checkpoint("shop", "Shop", depends_on=["boot"], files=["b.luau"]))
            store.register(Checkpoint("obby", "Obby", files=["c.luau"]))

            for cp_id in ("boot", "shop", "obby"):
                store.mark_result(cp_id, passed=True, project_dir=project)

            # Mutate a.luau -> invalidates boot and downstream shop, leaves obby passing.
            (project / "a.luau").write_text("return 99\n", encoding="utf-8")
            invalidated = store.invalidate_stale(project_dir=project)
            self.assertEqual(set(invalidated), {"boot", "shop"})
            self.assertEqual(store.checkpoints["boot"].status, "stale")
            self.assertEqual(store.checkpoints["shop"].status, "stale")
            self.assertEqual(store.checkpoints["obby"].status, "passing")
            self.assertEqual([cp.id for cp in store.ready_checkpoints()], ["boot"])

    def test_trial_rolls_back_files_and_studio_when_protected_check_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            script = project / "Shop.luau"
            script.write_text("return 10\n", encoding="utf-8")

            store = CheckpointStore(project / ".rblx-loom" / "state.json")
            store.register(Checkpoint("shop_open", "Shop opens", files=["Shop.luau"]))
            store.register(Checkpoint("round_reset", "Round resets", files=["Shop.luau"]))
            store.mark_result("shop_open", passed=True, project_dir=project)
            store.mark_result("round_reset", passed=False, project_dir=project, error="stuck")

            restored_studio: list[dict] = []
            trial = store.begin_trial(
                "round_reset",
                hypothesis="Reset timer",
                project_dir=project,
                tracked_files=["Shop.luau"],
                studio_snapshot={"Workspace.Door": {"Anchored": True}},
            )
            script.write_text("return 999 -- broke shop\n", encoding="utf-8")

            outcome = store.commit_or_rollback(
                trial.trial_id,
                results={"round_reset": True, "shop_open": False},
                project_dir=project,
                studio_restore_fn=restored_studio.append,
            )
            self.assertTrue(outcome["rolled_back"])
            self.assertEqual(outcome["failed"], ["shop_open"])
            self.assertEqual(script.read_text(encoding="utf-8"), "return 10\n")
            self.assertEqual(restored_studio, [{"Workspace.Door": {"Anchored": True}}])

            # Now succeed on both target and protected control -> commits cleanly.
            trial2 = store.begin_trial(
                "round_reset",
                hypothesis="Clean fix",
                project_dir=project,
                tracked_files=["Shop.luau"],
            )
            script.write_text("return 20\n", encoding="utf-8")
            outcome2 = store.commit_or_rollback(
                trial2.trial_id,
                results={"round_reset": True, "shop_open": True},
                project_dir=project,
            )
            self.assertTrue(outcome2["committed"])
            self.assertEqual(script.read_text(encoding="utf-8"), "return 20\n")


if __name__ == "__main__":
    unittest.main()
