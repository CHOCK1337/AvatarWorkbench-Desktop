"""Exercise local project creation and the actual feedback format, without calling an AI."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "desktop"))
from services import paths, project_template as tpl, quick_start as start, workbench_service as wb


class StartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        env = patch.dict(os.environ, AW_STORAGE_ROOT=str(self.tmp / "control"),
                         AW_DESKTOP_DATA_ROOT=str(self.tmp / "desktop"))
        env.start()
        self.addCleanup(env.stop)
        self.editions = paths.discover_editions(ROOT)[0]
        self.vcc = self.tmp / "vcc"
        fake = patch.object(tpl, "companion", return_value=self.vcc)
        fake.start()
        self.addCleanup(fake.stop)
        self.template = self.vcc / "VRCTemplates/Avatar"
        for d in ("Assets", "ProjectSettings", "Packages"):
            (self.template / d).mkdir(parents=True)
        (self.template / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.22f1")
        (self.template / "ProjectSettings/ProjectSettings.asset").write_text("  productGUID: old\n  productName: old\n")
        paths.atomic_write_json(self.template / "Packages/manifest.json", {"dependencies": {}})
        paths.atomic_write_json(self.template / "Packages/vpm-manifest.json", {
            "dependencies": {k: {"version": "~3.10.x"} for k in ("com.vrchat.base", "com.vrchat.avatars")}})
        self.base = self.pkg("com.vrchat.base", "3.10.4")
        self.pkg("com.vrchat.avatars", "3.10.4", {"com.vrchat.base": "3.10.4"})
        self.pkg("com.vrchat.avatars", "3.10.5", {"com.vrchat.base": "3.10.5"})
        self.project = tpl.create_project(self.tmp, "模板 A")
        self.file = self.tmp / "素体 & 辅件.zip"
        with zipfile.ZipFile(self.file, "w") as z:
            z.writestr("PC/Body.unitypackage", b"test")
        self.item = dict(path=str(self.file), name=self.file.name, category="素体", id="avatar1")

    def pkg(self, name, version, deps=None):
        path = self.vcc / "Repos" / name / f"{version}.zip"
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("package.json", json.dumps(dict(name=name, version=version, vpmDependencies=deps or {})))
        return path

    def test_template_matching_pair_new_identity_and_no_overwrite(self):
        locked = paths.read_json_safe(self.project / "Packages/vpm-manifest.json")["locked"]
        self.assertEqual({v["version"] for v in locked.values()}, {"3.10.4"})
        self.assertIn("模板 A", (self.project / "ProjectSettings/ProjectSettings.asset").read_text(encoding="utf8"))
        self.assertIn("GUID: old", (self.template / "ProjectSettings/ProjectSettings.asset").read_text())
        with self.assertRaises(FileExistsError):
            tpl.create_project(self.tmp, "模板 A")
        for parent, name in [(self.tmp, ".."), (self.tmp, "../evil"), (self.tmp, "CON"),
                             (self.project / "Assets", "nested")]:
            with self.assertRaises(ValueError):
                tpl.destination(parent, name)

    def test_no_cache_and_bad_package_leave_no_partial_project(self):
        with zipfile.ZipFile(self.base, "a") as z:
            z.writestr("../outside", "not allowed")
        with self.assertRaises(ValueError):
            tpl.create_project(self.tmp, "bad")
        self.base.unlink()
        with self.assertRaises(ValueError):
            tpl.create_project(self.tmp, "bad")
        self.assertFalse((self.tmp / "bad").exists())
        self.assertFalse(list(self.tmp.glob(".awb-create-*")))

    def test_selection_and_offline_plan(self):
        files = start.selected_files([self.item, self.item])
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["package_candidates"], ["PC/Body.unitypackage"])
        other = self.tmp / "second.unitypackage"
        other.touch()
        with self.assertRaises(ValueError):
            start.selected_files([self.item, dict(self.item, path=str(other))])
        other.unlink()
        with self.assertRaises(ValueError):
            start.selected_files([dict(self.item, path=str(other))])
        plan = start.optimization_plan(self.editions, "codex", False)
        self.assertFalse(plan["enabled"])

    def request(self, host):
        return start.save_request(self.editions, self.project, host, paths.MediaAllowlist(),
                                  start.selected_files([self.item]), [], "不要改发型", True)

    def test_routes_frozen_files_without_running_commands_from_request(self):
        for host in ("codex", "antigravity", "dsh"):
            result = self.request(host)
            saved = paths.read_json_safe(paths.resolve_workbench_space(self.project) / "feedback" /
                                         (result["entry"]["id"] + ".json"))
            self.assertEqual(saved["host"], host)
            self.assertEqual(saved["assembly"]["target_id"], self.item["id"])
            self.assertFalse(saved["assembly"]["optimization"]["executed"])
            self.assertFalse(saved["assembly"]["upload"])
            self.assertFalse(saved["execution_started"])
            with patch.object(start, "client", return_value=([host+".exe"], True)), \
                    patch.object(start.subprocess, "Popen") as launch:
                start.dispatch(self.project, host, "headless", result)
                cmd = launch.call_args.args[0]
                self.assertNotIn("不要改发型", str(cmd))
                self.assertIn(saved["id"], cmd[-1])
                self.assertEqual(launch.call_args.kwargs["cwd"], self.project)
                self.assertNotIn("shell", launch.call_args.kwargs)

    def test_takeover_changed_file_and_changed_binding_block_dispatch(self):
        r = self.request("codex")
        with patch.object(start.subprocess, "Popen") as launch:
            wb.set_lease(str(self.project), "takeover")
            with self.assertRaises(ValueError):
                start.dispatch(self.project, "codex", "desktop", r)
            wb.set_lease(str(self.project), "return_ai")
            self.file.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                start.dispatch(self.project, "codex", "desktop", r)
            paths.atomic_write_json(paths.get_editor_dir(self.project) / "window.json", {"task_path": "other.json"})
            with self.assertRaises(ValueError):
                start.dispatch(self.project, "codex", "desktop", r)
            launch.assert_not_called()

    def test_unity_preflight_cannot_pass_a_different_or_loading_editor(self):
        report = dict(project=str(self.project), exit_code=0, report_status="CONNECTION_READY", stages={
            "unity_project": {"status": "PASS"}, "workbench_loaded": {"status": "PASS", "project": str(self.project)}})
        with patch.object(start.ops, "run_doctor", return_value=report):
            self.assertTrue(start.ready(self.editions, "dsh", self.project))
            report["stages"]["workbench_loaded"]["project"] = str(self.tmp)
            with self.assertRaises(ValueError):
                start.ready(self.editions, "dsh", self.project)
            del report["stages"]["workbench_loaded"]
            report.update(report_status="FAILED", error="MCP request timed out")
            self.assertFalse(start.ready(self.editions, "dsh", self.project))
