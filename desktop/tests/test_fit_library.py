"""Regression for shared converters, per-file routing, batch substitution and takeover."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import catalog_service as catalog, fit_plan, mochi, mochi_bridge, mochi_library as lib
from services import paths, quick_start, workbench_service as workbench
from test_mochi import package


class LocalFitTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, AW_DESKTOP_DATA_ROOT=str(self.root/"data"),
                         AW_STORAGE_ROOT=str(self.root/"control"))
        env.start()
        self.addCleanup(env.stop)
        self.proj = self.root/"project"
        for sub in ("Assets", "ProjectSettings", "Packages"):
            (self.proj/sub).mkdir(parents=True)
        self.target = dict(id="repi", name="Repi.unitypackage", bases=["Repi"], category="素体",
                           path=str(self.root/"Repi.unitypackage"))
        Path(self.target["path"]).touch()
        self.profile = package(self.root/"Repi_MochiFitter.unitypackage",
                               mochi.EDITOR+"/config_template2repi.json")
        self.allow = paths.MediaAllowlist()

    def install(self):
        engine = package(self.root/"renamed.unitypackage", mochi.DLL,
                         mochi.EDITOR+"/config_shinano2template.json",
                         mochi.EDITOR+"/config_kikyo2template.json")
        fake = patch.dict(mochi.RELEASES, {mochi.digest(engine): "a"*64})
        fake.start()
        self.addCleanup(fake.stop)
        lib.add_files([engine, self.profile])

    def outfits(self, second=False):
        folder = self.root/"clothes"
        for pid, label, bases in [("8127867", "Straight_Flush", ("Airi", "Kikyo", "Shinano")),
                                   ("7111234", "Racer", ("Airi", "Shinano"))]:
            sub = folder/pid
            sub.mkdir(parents=True)
            for base in bases:
                package(sub/(label+"_"+base+".unitypackage"), f"Assets/{base}/{label}.prefab")
        catalog.scan_directory(str(folder), self.allow)
        raw = catalog.query_catalog(None, self.allow, grouped=False)["items"]
        return [self.target] + [r for r in raw if r["bases"] == ["Airi"]
                                and (second or r["name"].startswith("Straight"))]

    def test_store_copy_dedup_and_removal(self):
        self.assertIn("已导入", lib.add_files([self.profile])[0])
        self.assertIn("已收录", lib.add_files([self.profile])[0])
        row, = lib.entries()
        self.assertEqual(lib.directions(row), ([], ["Repi"]))
        self.assertNotEqual(Path(row["path"]), self.profile)
        self.profile.unlink()
        lib.verify([row])
        lib.remove(row["sha256"])
        self.assertTrue(Path(row["path"]).exists())
        with self.assertRaises(ValueError):
            lib.verify([row])

    def test_link_move_change_and_digest(self):
        lib.add_files([self.profile], copy=False)
        r, = lib.entries()
        before = self.profile.read_bytes()
        self.profile.write_bytes(b"x"*len(before))
        os.utime(self.profile, ns=(r["mtime_ns"], r["mtime_ns"]))
        with self.assertRaisesRegex(ValueError, "变化"):
            lib.verify([r])
        self.profile.unlink()
        self.assertEqual(lib.availability(r), "文件缺失")

    def test_zip_only_matching_data_and_unknown_code(self):
        z = self.root/"Repi.zip"
        bad = package(self.root/"fake.unitypackage", mochi.DLL)
        with zipfile.ZipFile(z, "w") as out:
            out.writestr("Body.unitypackage", b"not a profile")
            out.write(self.profile, "../../Repi_MochiFitter.unitypackage")
            out.write(bad, "other/MochiFitter99.unitypackage")
        result = lib.add_files([z], copy=False)
        self.assertEqual(len(result), 2)
        self.assertTrue(any("跳过" in s for s in result))
        row, = lib.entries()
        self.assertTrue(Path(row["path"]).is_relative_to(lib.folder()))
        self.assertTrue(row["stored"])

    def test_catalog_link_stays_local(self):
        catalog.scan_directory(str(self.root), self.allow)
        self.assertIn("已关联", lib.link_catalog()[0])
        self.assertEqual(Path(lib.entries()[0]["path"]), self.profile)

    def test_nested_salt_with_shared_template_and_ambiguous_config(self):
        file = package(self.root/"MochiFitter_Salt.unitypackage",
                       mochi.EDITOR+"/salt/config_template2salt.json")
        lib.add_files([file], False)
        self.assertEqual(lib.directions(lib.entries()[0]), ([], ["Salt"]))
        folder = self.proj/mochi.EDITOR
        nested = folder/"salt"
        nested.mkdir(parents=True)
        name = "config_template2salt.json"
        (nested/name).write_text(json.dumps(dict(artifact=1, poseDataPath="pose.json",
             fieldDataPath="mesh.npz", baseAvatarDataPath="body.json", clothingAvatarDataPath="shared.json")))
        (nested/"pose.json").touch()
        (nested/"mesh.npz").touch()
        (nested/"body.json").write_text('{"name":"Salt"}')
        (folder/"shared.json").write_text('{"name":"Template"}')
        self.assertTrue(mochi.check_config(folder, name))
        (folder/name).write_bytes((nested/name).read_bytes())
        self.assertFalse(mochi.check_config(folder, name))

    def test_same_display_name_elsewhere_is_not_a_sibling(self):
        self.install()
        selected = self.outfits()
        foreign = self.root/"clothes"/"6871234"
        foreign.mkdir()
        package(foreign/"Straight_Flush_Shinano.unitypackage", "Assets/Outfit.prefab")
        for base in ("Kikyo", "Shinano"):
            (self.root/"clothes"/"8127867"/f"Straight_Flush_{base}.unitypackage").unlink()
        catalog.scan_directory(str(self.root/"clothes"), self.allow)
        self.assertEqual(fit_plan.build(None, selected)[0], selected)

    def test_preparation_uses_registered_converter_and_profile_after_copy(self):
        self.install()
        source = self.outfits(True)
        files, plan = fit_plan.build(self.proj, source)
        row = dict(id="1"*32, assembly=dict(target_id="repi", fitting=plan), selected_resources=files)
        imported = []
        def importing(link, file, entries, guard, log, label):
            guard()
            if mochi.DLL in entries:
                kind = "converter"
                (self.proj/mochi.DLL).parent.mkdir(parents=True)
                (self.proj/mochi.DLL).touch()
            else:
                kind = "profile" if any(p.startswith(mochi.EDITOR) for p in entries) else "outfit"
            imported.append(kind)
        actual_digest = mochi.digest
        def get_digest(file):
            return "a"*64 if file == self.proj/mochi.DLL else actual_digest(file)
        with patch.object(mochi, "binding", return_value={"project":str(self.proj)}), \
                patch.object(mochi, "digest", side_effect=get_digest), \
                patch.object(mochi, "wait_ready", return_value={"converter":True}), \
                patch.object(mochi, "config_refs", return_value={"baseAvatarDataPath": self.proj/mochi.EDITOR/"r.json"}), \
                patch.object(mochi, "import_once", side_effect=importing), \
                patch.object(catalog, "_load_library") as read:
            prepared = mochi.prepare(self.proj, row, lambda: None)
        self.assertEqual(imported, ["converter","profile","outfit","outfit"])
        self.assertEqual(len(prepared["outfits"]), 2)
        read.assert_not_called()

    def test_group_and_concrete_agree_and_tie_preserves_choice(self):
        self.install()
        selected = self.outfits()
        self.assertEqual(selected[1]["category"], "衣服")
        self.assertEqual(selected[1]["bases"], ["Airi"])
        files, plan = fit_plan.build(None, selected)
        self.assertEqual(files, selected)
        self.assertIn("多个候选", plan["steps"][0]["reason"])

    def test_batch_finds_common_version_and_preserves_originals(self):
        self.install()
        original = self.outfits(True)
        files, plan = fit_plan.build(None, original)
        self.assertEqual([f["bases"] for f in files[1:]], [["Shinano"], ["Shinano"]])
        self.assertEqual(len(plan["packages"]), 2)
        self.assertTrue(all(r["switched"] for r in plan["steps"]))
        self.assertTrue(all(f["bases"] == ["Airi"] for f in original[1:]))
        self.assertEqual(fit_plan.build(None, original, False)[0], original)
        lib.verify(plan["packages"])

    def test_embedded_target_without_a_separate_registration(self):
        self.install()
        lib.remove(mochi.digest(self.profile))
        z = self.root/"Repi.zip"
        with zipfile.ZipFile(z, "w") as out:
            out.write(self.profile, self.profile.name)
        items = self.outfits(True)
        items[0] = dict(self.target, path=str(z))
        _, plan = fit_plan.build(None, items)
        self.assertEqual([r["kind"] for r in plan["packages"]], ["converter"])
        self.assertIn("ZIP", plan["notes"][0])

    def test_new_task_receipts_and_takeover_for_all_clients(self):
        self.install()
        files, plan = fit_plan.build(self.proj, self.outfits(True))
        editions = paths.discover_editions(Path(__file__).resolve().parents[2])[0]
        for host in ("codex", "dsh", "antigravity"):
            entry = quick_start.save_request(editions, self.proj, host, self.allow,
                        quick_start.selected_files(files), [], "保留发型", True, plan)["entry"]
            self.assertEqual(quick_start.verify_request(self.proj, host, entry)["assembly"]["fitting"], plan)
            space = paths.resolve_workbench_space(self.proj)
            snapshot = dict(fid=entry["id"], log=[], outfits=[dict(item=files[1]["id"], prefab="a")])
            mochi_bridge.record(space, snapshot)
            mochi_bridge.record(space, snapshot, 0, dict(preview="verified.prefab", badMaterials=1))
            mochi_bridge.record(space, snapshot, 0, dict(output="converted.prefab"))
            history = workbench.get_workbench_state(str(self.proj), self.allow)["feedback"]
            item = next(r for r in history if r["id"] == entry["id"])
            self.assertIn("材质待复核", item["fit_receipt"]["items"][files[1]["id"]]["phase"])
            workbench.set_lease(str(self.proj), "takeover")
            with patch.object(mochi, "prepare") as prepare:
                with self.assertRaises(ValueError):
                    quick_start.prepare_local_fit(self.proj, host, entry, lambda: False)
                prepare.assert_not_called()
            workbench.set_lease(str(self.proj), "return_ai")

    def test_no_catalog_search_with_pinned_packages_and_changed_link(self):
        self.install()
        files, plan = fit_plan.build(self.proj, self.outfits(True))
        row = dict(id="d"*32, assembly=dict(target_id="repi", fitting=plan), selected_resources=files)
        Path(plan["packages"][0]["path"]).write_bytes(b"changed")
        with patch.object(mochi, "binding", return_value={}), patch.object(catalog, "_load_library") as read, \
                patch.object(mochi, "import_once") as send:
            with self.assertRaisesRegex(ValueError, "变化"):
                mochi.prepare(self.proj, row, lambda: None)
            read.assert_not_called()
            send.assert_not_called()
