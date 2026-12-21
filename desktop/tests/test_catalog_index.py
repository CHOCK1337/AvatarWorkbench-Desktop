"""Regressions for real-world multi-avatar downloads and large local indexes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import catalog_service as catalog
from services.paths import MediaAllowlist


class CatalogIndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "collection"
        self.root.mkdir()
        env = patch.dict(os.environ, AW_DESKTOP_DATA_ROOT=str(Path(tmp.name) / "data"))
        env.start()
        self.addCleanup(env.stop)
        self.allow = MediaAllowlist()

    def file(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def scan(self):
        return catalog.scan_directory(str(self.root), self.allow)

    def find(self, **filters):
        return catalog.query_catalog(None, self.allow, **filters)

    def test_large_index_last_page_and_warm_search(self):
        for i in range(2004):
            self.file(f"texture_{i:04}.png")
        with zipfile.ZipFile(self.file("zz/Repi_1.02.zip"), "w") as archive:
            archive.writestr("Repi_1.02/Repi_1.02.unitypackage", "")
            archive.writestr("Repi_1.02/FBX/Repi.fbx", "")
        result = self.scan()
        self.assertEqual(result["added_items"], 2005)
        self.assertFalse(result["directory"]["truncated"])
        self.assertIn("Repi_1.02.zip", [r["name"] for r in self.find(grouped=False, offset=2000)["items"]])
        self.assertEqual(self.find(category="素体")["total"], 1)
        with patch.object(catalog, "_load_library", side_effect=AssertionError("reread index")), \
             patch.object(Path, "is_file", side_effect=AssertionError("queried thumbnail on disk")):
            self.assertEqual(self.find(query="repi")["items"][0]["name"], "Repi_1.02.zip")
        self.file("zz/Salt.vrm")
        self.scan()
        self.assertEqual(self.find(category="素体")["total"], 2)
        catalog.remove_directory(result["directory"]["id"])
        self.assertEqual(self.find()["total"], 0)
        self.assertTrue((self.root / "zz/Salt.vrm").exists())

    def test_legacy_large_document_survives_rescan_of_different_directory(self):
        path = catalog._library_path()
        path.parent.mkdir()
        legacy = {"id": "old", "path": str(self.root.parent / "old"), "name": "old", "count": 2000}
        path.write_text(json.dumps({"directories": [legacy], "items": []}) + " " * (8*1024**2), encoding="utf8")
        self.file("A.fbx")
        self.scan()
        dirs = self.find()["directories"]
        self.assertEqual([d["needs_rescan"] for d in dirs], [True, False])

    def test_avatars_mochifitter_and_unknown_zip(self):
        for file in ["模型4件/Chiffon_v1.00.unitypackage", "kaguya/kaguya.unitypackage",
                     "MochiFitter_Salt.zip", "Salt_Eye_Hair_ColorPack.zip", "outfit_for_Repi.zip",
                     "衣服/7066554 Outfit/Moe/Moe.unitypackage", "corrupt.zip"]:
            self.file(file)
        archive = self.file("Juniper_v1.02.zip")
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Model/Juniper.unitypackage", "")
            z.writestr("Model/FBX/Juniper.fbx", "")
        self.scan()
        bases = self.find(category="素体")
        self.assertEqual({n for row in bases["items"] for n in row["bases"]}, {"Juniper", "Chiffon", "Kaguya"})
        self.assertEqual(self.find(category="插件", base="Salt")["total"], 1)
        self.assertEqual(self.find(category="材质", base="Salt")["total"], 1)
        self.assertEqual(self.find(category="衣服", base="Moe")["total"], 1)
        self.assertEqual(catalog.inspect_asset(str(archive), self.allow)["archive"]["asset_count"], 2)
        self.assertFalse((self.root / "Model").exists())

    def test_one_product_many_bases_and_unrelated_products(self):
        for file in ["Shinano合集/衣服/7042776Glitch/Shinano_Glitch_v.1.00.unitypackage",
                     "Milfy合集/衣服/7042776Glitch/Airi_Glitch_v.1.01.unitypackage",
                     "Milfy合集/衣服/7042776Glitch/Glitch.jpg",
                     "8853669/Kirameki_Milfy_Eku.zip",
                     "8853669/Kirameki_Milfy_Eku/Kirameki_Milfy&Eku.unitypackage",
                     "8853669/Kirameki_Manuka.zip", "8853669/KnitNoise_Shinano.zip",
                     "8853669/材质/_METERIAL_Kirameki.zip",
                     "8888888/Kirameki_Moe.zip"]:
            self.file(file)
        self.scan()
        row, = self.find(query="glitch")["items"]
        self.assertEqual(row["bases"], ["Airi", "Shinano"])
        self.assertEqual(row["primary_count"], 2)
        self.assertTrue(row["thumbnail_path"].endswith("Glitch.jpg"))
        self.assertEqual(self.find(base="Milfy", query="Glitch")["total"], 0)
        self.assertEqual(self.find(query="kirameki")["total"], 2)
        row, = self.find(query="Kirameki", base="eku")["items"]
        self.assertEqual(row["name"], "Kirameki_Milfy&Eku.unitypackage")
        self.assertEqual(row["bases"], ["Eku", "Manuka", "Milfy"])
        self.assertEqual(row["primary_count"], 3)
        self.assertEqual(len(row["variants"]), 4)
        self.assertEqual(self.find(query="Kirameki Shinano")["total"], 0)
        self.assertEqual(self.find(query="KnitNoise")["total"], 1)
        self.assertEqual(self.find(grouped=False)["total"], 9)

    def test_base_only_file_names_and_separate_folders(self):
        for file in ["7042944 Bunny/Airi.unitypackage", "7042944 Bunny/Chiffon_Lime.unitypackage",
                     "7042944 Bunny/Salt.unitypackage", "7042944 Bunny/Bunny.jpg",
                     "Moe/Coat.unitypackage", "Manuka/Coat.unitypackage"]:
            self.file(file)
        self.scan()
        self.assertEqual(self.find(category="素体")["total"], 0)
        row, = self.find(query="Bunny")["items"]
        self.assertEqual(row["bases"], ["Airi", "Chiffon", "Lime", "Salt"])
        self.assertEqual(row["kind"], "unitypackage")
        self.assertEqual(self.find(query="Bunny", base="Lime")["items"][0]["name"], "Chiffon_Lime.unitypackage")
        self.assertEqual(self.find(query="Coat")["total"], 1)
        self.assertIn("Manuka", self.find(query="coat manuka")["items"][0]["path"])
