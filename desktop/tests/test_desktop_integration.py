"""Cross-edition contracts for the Windows desktop. No installed hosts, network or account required."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services import paths, daily_service as daily, ops_service as ops
from services import updater_service as update, workbench_service as wb


class Integration(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.project = self.root / "测试工程"
        (self.project / "Assets").mkdir(parents=True)
        (self.project / "ProjectSettings").mkdir()
        (self.project / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.22f1")
        env = patch.dict(os.environ, AW_STORAGE_ROOT=str(self.root / "unity"),
                         AW_DESKTOP_DATA_ROOT=str(self.root / "desktop"))
        env.start()
        self.addCleanup(env.stop)

    def test_active_task_feedback_image_and_routes(self):
        project = str(self.project)
        editor = paths.get_editor_dir(project)
        self.assertEqual(paths.resolve_binding(project), editor / "selection.json")
        paths.atomic_write_json(editor / "window.json", {"task_path": "Jobs/A.json"})
        binding = self.project / "Jobs/A.json"
        paths.atomic_write_json(binding, {"revision": 3, "task_id": "a"})
        space = self.root / "unity" / hashlib.sha256(str(binding).encode()).hexdigest()[:20]
        allow = paths.MediaAllowlist()
        pixels = b"\x89PNG\r\n\x1a\nreceipt"
        img = wb.import_screenshot(project, allow, image_bytes=pixels)["screenshot"]["path"]
        for key in paths.ALLOWED_EDITION_IDS:
            r = wb.create_feedback(project, allow, message="袖口", host=key, screenshot=img)
            row = paths.read_json_safe(space / "feedback" / (r["entry"]["id"]+".json"))
            self.assertEqual(row["model_route"]["type"], key)
            self.assertEqual(row["task_path"], str(binding))
            self.assertEqual(row["image"]["sha256"], hashlib.sha256(pixels).hexdigest())
            self.assertIn(str(binding), r["handoff_text"])
        paths.atomic_write_json(editor / "window.json", {"task_path": "Jobs/B.json"})
        self.assertEqual(wb.get_workbench_state(project, allow)["feedback"], [])

    def test_takeover_waits_for_busy_writer_and_preserves_user_lock(self):
        project = str(self.project)
        space = paths.resolve_workbench_space(project)
        now = datetime.now(timezone.utc)
        paths.atomic_write_json(space / "consumer.json", dict(active=True, busy=True, session="test",
                                expires_at=(now+timedelta(minutes=5)).isoformat()))
        lease = wb.set_lease(project, "takeover")["lease"]
        self.assertTrue(lease["consumer_busy"] and lease["user_editing"])
        self.assertLessEqual(datetime.fromisoformat(lease["expires_at"]), now+timedelta(seconds=62))
        self.assertEqual(wb.set_lease(project, "force_release")["lease"]["owner"], "user")
        self.assertEqual(wb.set_lease(project, "return_ai")["lease"]["owner"], "none")

    def test_dsh_local_pointer_must_match(self):
        info = {"path": self.root / "DSH"}
        paths.atomic_write_json(info["path"] / "local/connection.json", {"project": str(self.project)})
        self.assertTrue(ops._inspect_edition_install(self.project, "dsh", info)["installed"])
        self.assertFalse(ops._inspect_edition_install(self.root, "dsh", info)["installed"])

    def test_daily_groups_history_and_offline_fallback(self):
        html = b'<title>2026-12-20</title><section id="partial"><a class="card paid is-folded" href="https://shop.booth.pm/items/33"><img class="hero-img" data-src="https://other.invalid/x"><div class="name" title="Coat &amp; Hat" data-zh="CH"></div><span class="jpy">150 JPY</span></a><a class="card" href="https://notbooth.pm/items/3"><div class="name">bad</div></a></section>'
        with patch.object(daily, "fetch", return_value=html):
            report = daily.load_daily()
            self.assertEqual(len(report["items"]), 1)
            row = report["items"][0]
            self.assertEqual((row["name"],row["zh"],row["price"],row["image"],row["group"]),
                             ("Coat & Hat","CH","150 JPY","","partial"))
            with self.assertRaises(ValueError):
                daily.load_daily("2026-12-19")
        with patch.object(daily, "fetch", side_effect=OSError("offline")):
            self.assertEqual(daily.load_daily(refresh=True)["offline"], "offline")
        self.assertTrue(paths.is_allowed_external_url(daily.SOURCE))
        self.assertFalse(paths.is_allowed_external_url(daily.SOURCE+"-other"))

    def test_daily_gallery_variants_and_tags(self):
        html = """<title>2026-12-20</title><section id="hot">
        <a class="card" href="https://shop.booth.pm/items/51" data-shop="https://shop.booth.pm/">
        <img class="hero-img" data-src="https://booth.pximg.net/one.jpg"
             data-fb="https://booth.pximg.net/c/300x300_a2_g5/one.jpg">
        <span class="thumb" data-src="https://booth.pximg.net/one.jpg"></span>
        <span class="thumb" data-src="https://booth.pximg.net/two.jpg"></span>
        <span class="thumb" data-src="https://booth.pximg.net.invalid/three.jpg"></span>
        <span class="badge rank">#7</span><span class="badge cat" data-zh="服装">衣装</span>
        <span class="badge tag" data-zh="星星">星</span><span class="badge day">12-19 发布</span>
        <span class="badge warn">部分免费</span><div class="name" title="变体详情">Coat</div>
        <span class="cny">约 4 元</span><span class="jpy">100 JPY</span></a></section>"""
        row = daily.parse_daily(html.encode())["items"][0]
        self.assertEqual(row["images"], ["https://booth.pximg.net/c/300x300_a2_g5/" + x
                                       for x in ("one.jpg", "two.jpg")])
        self.assertEqual((row["name"], row["category"], row["variant"]), ("Coat", "衣装", "部分免费"))
        self.assertEqual((row["rank"], row["cny"], row["published"]), ("#7", "约 4 元", "12-19 发布"))
        for token in ("衣装", "服装", "星星", "COAT", "51"):
            self.assertTrue(daily.matches(row, token))
        self.assertTrue(paths.is_allowed_external_url(daily.SITE))
        self.assertFalse(paths.is_allowed_external_url(daily.SITE + "elsewhere"))
        with patch.object(daily, "fetch", side_effect=[OSError("transient"), b"ok"]):
            self.assertEqual(daily.thumbnail(row["image"]), b"ok")

    def test_cloud_primary_and_older_snapshot_do_not_replace_newer(self):
        current = daily.expected_day()
        prior = (datetime.fromisoformat(current) - timedelta(days=1)).date().isoformat()
        def issue(day):
            return (f'<title>{day}</title><section id="free"><a class="card" href="https://booth.pm/ja/items/10">'
                    '<div class="name">Coat</div></a></section>').encode()
        with patch.object(daily, "fetch", return_value=issue(current)) as get:
            self.assertEqual(daily.load_daily()["provider"], "workbench")
            self.assertTrue(daily.load_daily()["cached"])
            get.assert_called_once_with(daily.CLOUD + "index.html")
        with patch.object(daily, "fetch", side_effect=[issue(prior), issue(current)]) as get:
            self.assertEqual(daily.load_daily(refresh=True)["provider"], "loliice")
            self.assertEqual(get.call_args.args[0], daily.SITE + "index.html")
        with patch.object(daily, "fetch", return_value=issue(prior)):
            held = daily.load_daily(refresh=True)
            self.assertEqual(held["day"], current)
            self.assertTrue(held["offline"])
        self.assertTrue(paths.is_allowed_external_url(daily.CLOUD_HOME))
        self.assertFalse(paths.is_allowed_external_url(daily.CLOUD_HOME + "any"))

    def test_cloud_failure_uses_original_source_and_history(self):
        day = daily.expected_day()
        source = (f'<title>{day}</title><section id="hot"><a class="card" href="https://booth.pm/ja/items/12">'
                  '<div class="name">Cap</div></a></section>').encode()
        with patch.object(daily, "fetch", side_effect=[OSError("503"), source]):
            self.assertEqual(daily.load_daily()["provider"], "loliice")
        with patch.object(daily, "fetch", side_effect=[b"not a report", OSError("timeout"), source]):
            self.assertEqual(daily.load_daily(day)["provider"], "loliice")
        with patch.object(daily, "fetch", side_effect=[b'<a href="2026-12-20.html">', b'<a href="2026-12-19.html">']):
            self.assertEqual(daily.load_archive(), ["2026-12-20", "2026-12-19"])

    def test_feed_filters_plugins_draft_preview_and_validates_tag(self):
        doc = [{"tag_name":"codex-v9.9.9"}, {"tag_name":"desktop-v2026.12.24", "draft":True},
               {"tag_name":"desktop-v2026.12.23","prerelease":True},
               {"tag_name":"desktop-v2026.12.20","assets":[{"name":"update-manifest.json","browser_download_url":"https://github.com"+update.ALLOWED_WEB_PREFIX+"/releases/download/desktop-v2026.12.20/update-manifest.json"}]}]
        manifest = dict(format=update.MANIFEST_FORMAT,version="2026.12.20",channel="stable",
                        installer=dict(file="AvatarWorkbench_Setup_20261220_Win64.exe",
                                       url="AvatarWorkbench_Setup_20261220_Win64.exe",sha256="a"*64))
        with patch.object(update,"_read_bytes_checked",side_effect=[json.dumps(x).encode() for x in (doc,manifest)]):
            self.assertTrue(update.check_for_updates("2026.12.15")["has_update"])
        manifest["version"] = "2027.01.01"
        with patch.object(update,"_read_bytes_checked",side_effect=[json.dumps(x).encode() for x in (doc,manifest)]):
            with self.assertRaises(update.UpdateVerificationError):
                update.check_for_updates("2026.12.15")

    def test_rate_limit_fallback_and_repo_boundaries(self):
        with patch.object(update,"_read_bytes_checked",side_effect=[
                update.UpdateError("HTTP_ERROR","403"), b'<feed xmlns="urn:test"></feed>']):
            self.assertTrue(update.check_for_updates("2026.12.15")["channel_empty"])
        with self.assertRaises(update.UpdateError):
            update.validate_update_url("https://github.com"+update.ALLOWED_WEB_PREFIX+"-other/releases/download/test.exe")
