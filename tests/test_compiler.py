from __future__ import annotations

import unittest

from rblx_loom.compiler import DiscoveryTrace, compile_trace_to_htn


class CompilerTests(unittest.TestCase):
    def test_compile_prunes_failed_steps_and_coalesces_waits(self) -> None:
        trace = DiscoveryTrace.from_dict({
            "objective": "Open shop and buy sword",
            "dependencies": ["src/ShopServer.luau"],
            "completed": True,
            "steps": [
                {"action": "walk_to", "instance_path": "Workspace.WrongDoor", "succeeded": False},
                {
                    "action": "walk_to",
                    "instance_path": "Workspace.ShopTrigger",
                    "succeeded": True,
                    "milestone": "reached_shop",
                },
                {"action": "wait", "seconds": 0.4},
                {"action": "wait", "seconds": 0.6},
                {"action": "press", "key": "E"},
                {
                    "action": "probe",
                    "id": "shop_open",
                    "expression": "true",
                    "datamodel": "Client",
                    "equals": True,
                },
            ],
        })
        htn = compile_trace_to_htn(trace)
        self.assertEqual(htn.schema, "rblx-loom.htn/1")
        self.assertEqual(len(htn.playtest_steps), 4)
        self.assertEqual(htn.playtest_steps[0]["instance_path"], "Workspace.ShopTrigger")
        self.assertEqual(htn.playtest_steps[1], {"action": "wait", "seconds": 1.0})
        self.assertEqual(len(htn.tasks), 2)
        self.assertEqual(htn.tasks[0]["name"], "reached_shop")

    def test_incomplete_trace_is_rejected(self) -> None:
        trace = DiscoveryTrace(objective="Broken quest", completed=False)
        with self.assertRaises(ValueError):
            compile_trace_to_htn(trace)


if __name__ == "__main__":
    unittest.main()
