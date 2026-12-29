from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rblx_loom.wiring import analyze_source, scan_luau_dir


class WiringTests(unittest.TestCase):
    def test_analyze_source_extracts_requires_tags_attributes_and_remotes(self) -> None:
        src = """
        -- CollectionService:HasTag(part, "IgnoredCommentTag")
        local ShopConfig = require(ReplicatedStorage.Shared.ShopConfig)
        local cs = game:GetService("CollectionService")
        part:AddTag("ShopDoor")
        if cs:HasTag(part, "Locked") then
            part:SetAttribute("Price", 50)
            local p = part:GetAttribute("Discount")
            BuyRemote:FireServer(p)
        end
        """
        w = analyze_source("ClientShop.luau", src)
        self.assertEqual(w.requires, ["ReplicatedStorage.Shared.ShopConfig"])
        self.assertEqual(w.tags_added, ["ShopDoor"])
        self.assertEqual(w.tags_read, ["Locked"])
        self.assertEqual(w.attributes_written, ["Price"])
        self.assertEqual(w.attributes_read, ["Discount"])
        self.assertEqual(w.remotes_fired, ["BuyRemote"])

    def test_scan_dir_finds_dependency_bundles_and_mismatches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "ShopServer.luau").write_text(
                """
                local ShopConfig = require(ReplicatedStorage.ShopConfig)
                BuyRemote.OnServerEvent:Connect(function(plr)
                    local cost = plr:GetAttribute("Coins")
                    local tagOk = part:HasTag("KillbrickTypo")
                end)
                """,
                encoding="utf-8",
            )
            (root / "src" / "ShopClient.luau").write_text(
                """
                BuyRemote:FireServer()
                player:SetAttribute("Coins", 100)
                """,
                encoding="utf-8",
            )
            (root / "src" / "ShopConfig.luau").write_text("return { Price = 10 }\n", encoding="utf-8")

            graph = scan_luau_dir(root)
            bundle = graph.dependency_bundle("ShopServer")
            self.assertTrue(bundle["found"])
            self.assertIn("src/ShopClient.luau", bundle["related_scripts"])
            self.assertIn("src/ShopConfig.luau", bundle["related_scripts"])

            mismatches = graph.find_contract_mismatches()
            self.assertEqual(len(mismatches), 1)
            self.assertEqual(mismatches[0]["kind"], "orphan_tag_read")
            self.assertEqual(mismatches[0]["symbol"], "KillbrickTypo")

            # Live Studio tag resolves the mismatch.
            graph_with_studio = scan_luau_dir(root, studio_tags={"KillbrickTypo"})
            self.assertEqual(graph_with_studio.find_contract_mismatches(), [])


if __name__ == "__main__":
    unittest.main()
