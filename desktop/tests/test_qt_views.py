"""Offscreen Qt6 unit tests for native PySide6 widgets and the desktop studio views."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

REPO_ROOT = Path(__file__).resolve().parents[2]
DESKTOP_ROOT = REPO_ROOT / "desktop"
if str(DESKTOP_ROOT) not in sys.path:
    sys.path.insert(0, str(DESKTOP_ROOT))

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame  # noqa: E402

from qt_app.state import AppState  # noqa: E402
from qt_app.theme import build_stylesheet  # noqa: E402
from qt_app.views import (  # noqa: E402
    AuthoringView,
    BoothView,
    LibraryView,
    ProjectsView,
    WorkbenchView,
)
from qt_app.widgets import (  # noqa: E402
    ImageCompareWidget,
    MeshViewer3DWidget,
    ScreenshotAnnotatorWidget,
)
from qt_app.widgets.update_dialog import UpdateDialog  # noqa: E402


def _pump(ms: int = 250) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _make_png(path: Path, width: int, height: int, color: QColor) -> None:
    img = QImage(width, height, QImage.Format.Format_ARGB32)
    img.fill(color)
    assert img.save(str(path), "PNG")


def _make_obj(path: Path) -> None:
    path.write_text(
        "v -1 0 -1\nv 1 0 -1\nv 1 0 1\nv -1 0 1\nv 0 2 0\n"
        "f 1 2 5\nf 2 3 5\nf 3 4 5\nf 4 1 5\nf 1 3 2\nf 1 4 3\n",
        encoding="utf-8",
    )


def _make_unitypackage(path: Path, png_path: Path) -> None:
    with tarfile.open(path, "w:gz") as tf:
        gid = "abcdef0123456789abcdef0123456789"
        asset_bytes = b"Assets/TestOutfit/Coat.prefab"
        import io
        ti = tarfile.TarInfo(f"{gid}/pathname")
        ti.size = len(asset_bytes)
        tf.addfile(ti, io.BytesIO(asset_bytes))
        tf.add(png_path, arcname=f"{gid}/preview.png")


class QtViewsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(build_stylesheet())

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self._old_storage = os.environ.get("AW_STORAGE_ROOT")
        self._old_desktop = os.environ.get("AW_DESKTOP_DATA_ROOT")
        os.environ["AW_STORAGE_ROOT"] = str(self.tmp / "storage")
        os.environ["AW_DESKTOP_DATA_ROOT"] = str(self.tmp / "desktop")

        # Build isolated Unity fixture
        self.proj = self.tmp / "unity_proj"
        (self.proj / "Assets" / "AvatarWorkbenchAuthor" / "GarmentFits" / "coat").mkdir(parents=True)
        (self.proj / "ProjectSettings").mkdir(parents=True)
        (self.proj / "ProjectSettings" / "ProjectVersion.txt").write_text("m_EditorVersion: 2022.3.22f1\n", encoding="utf-8")

        self.before_png = self.proj / "Assets" / "AvatarWorkbenchAuthor" / "GarmentFits" / "coat" / "before_view.png"
        self.after_png = self.proj / "Assets" / "AvatarWorkbenchAuthor" / "GarmentFits" / "coat" / "after_view.png"
        _make_png(self.before_png, 320, 240, QColor("#384a62"))
        _make_png(self.after_png, 320, 240, QColor("#5d7f6e"))
        (self.proj / "Assets" / "AvatarWorkbenchAuthor" / "GarmentFits" / "coat" / "FitReport.json").write_text(
            json.dumps({
                "status": "ok",
                "sourceBody": "Manuka",
                "targetBody": "Shinano",
                "garment": "WinterCoat",
                "parts": [{"path": "Coat/Body", "sourceMesh": "BodyMesh", "before": 12, "after": 0, "needsReview": False}],
            }),
            encoding="utf-8",
        )

        # Asset library fixture
        self.assets = self.tmp / "assets"
        self.assets.mkdir()
        self.obj_path = self.assets / "dress_preview.obj"
        _make_obj(self.obj_path)
        self.pkg_png = self.tmp / "pkg_cover.png"
        _make_png(self.pkg_png, 128, 128, QColor("#ec946f"))
        self.pkg_path = self.assets / "manuka_outfit.unitypackage"
        _make_unitypackage(self.pkg_path, self.pkg_png)

        self.state = AppState(app_root=REPO_ROOT, default_project=str(self.proj))

    def tearDown(self) -> None:
        if self._old_storage is None:
            os.environ.pop("AW_STORAGE_ROOT", None)
        else:
            os.environ["AW_STORAGE_ROOT"] = self._old_storage
        if self._old_desktop is None:
            os.environ.pop("AW_DESKTOP_DATA_ROOT", None)
        else:
            os.environ["AW_DESKTOP_DATA_ROOT"] = self._old_desktop
        self._tmp.cleanup()

    def test_mochifitter_has_its_own_page_and_shares_packages_with_quick_start(self):
        from qt_app.main_window import MainWindow
        from qt_app.widgets.mochi_library import MochiLibraryDialog
        from services import mochi, mochi_library
        from test_mochi import package

        w = MainWindow(self.state, initial_tab="mochifitter", auto_check_updates=False)
        self.addCleanup(w.close)
        w.resize(980, 620)
        w.show()
        _pump(100)
        page = w._views["mochifitter"]
        button = w._nav_buttons["mochifitter"]
        self.assertIs(w.stack.currentWidget(), page)
        self.assertEqual(button.text().strip(), "MochiFitter")
        self.assertTrue(button.isChecked() and button.isVisible())
        self.assertTrue(page.empty.isVisible() and page.add.isVisible())
        self.assertTrue(page.acceptDrops())
        profile = package(self.tmp/"Repi_MochiFitter.unitypackage",
                          mochi.EDITOR+"/config_template2repi.json")
        page.add_files([str(profile)])
        deadline = time.monotonic() + 5
        while page.busy and time.monotonic() < deadline:
            _pump(25)
        self.assertFalse(page.busy)
        self.assertEqual(page.table.rowCount(), 1, page.status.toPlainText())
        self.assertEqual(page.table.item(0, 2).text(), "Repi")
        self.assertFalse(page.empty.isVisible())
        w._nav_buttons["library"].click()
        w._views["library"]._mochi.click()
        self.assertIs(w.stack.currentWidget(), page)
        dialog = MochiLibraryDialog(w)
        self.assertEqual(dialog.panel.table.rowCount(), 1)
        dialog.panel.table.selectRow(0)
        dialog.panel.remove.click()
        dialog.close()
        w._nav_buttons["home"].click()
        button.click()
        self.assertEqual(page.table.rowCount(), 0)
        self.assertEqual(mochi_library.entries(), [])
        self.assertTrue(profile.is_file())
        _pump(200)

    def test_studio_project_navigation_and_maintenance(self) -> None:
        from qt_app.main_window import MainWindow
        from qt_app.studio import Pattern
        w = MainWindow(self.state, icon_path=None, auto_check_updates=False)
        self.addCleanup(w.close)
        w.resize(1280, 720)
        w.show()
        _pump(100)
        self.assertIs(w.stack.currentWidget(), w._views["home"])
        landing = w.findChild(Pattern)
        self.assertFalse(landing.photo.isNull())
        self.assertEqual(landing.head.text(), self.proj.name)
        self.assertLess(w.unity_pill.height(), 40)
        w.resize(980, 620)
        _pump(80)
        self.assertEqual(w._nav_buttons["projects"].accessibleName(), "工程管理")
        self.assertEqual(w._nav_buttons["projects"].text().strip(), "工程管理")
        for button in w._nav_buttons.values():
            self.assertTrue(button.isVisible())
            self.assertGreaterEqual(button.width(), button.sizeHint().width())
            self.assertTrue(w._nav.rect().contains(button.geometry()))
        landing.launch.click()
        self.assertEqual(w.stack.accessibleName(), "改模工作台")
        _pump(80)
        self.assertTrue(all(b.width() == 22 for b in w._views["workbench"]._color_buttons.values()))
        stage = w._views["workbench"]
        for i in range(8):
            self.state.toggle_staged_booth_ref({"id": str(i), "name": "衣装" * 40 + str(i), "url": f"https://booth.pm/ja/items/{i}"})
        _pump(80)
        self.assertEqual(stage._attached_lay.count(), 9)
        self.assertGreater(stage._attached_scroll.horizontalScrollBar().maximum(), 0)
        self.assertTrue(stage._filmstrip.isHidden())
        canvas_height = stage.annotator.height()
        stage._show_strip.click()
        _pump(70)
        self.assertTrue(stage._filmstrip.isVisible())
        self.assertLess(stage.annotator.height(), canvas_height)
        self.assertLess(stage.annotator.geometry().bottom(), stage._filmstrip.y())
        w.resize(1280, 720)
        _pump(80)
        self.assertEqual(w._nav_buttons["projects"].text().strip(), "工程管理")
        self.assertIs(w.stack.currentWidget(), w._views["workbench"])
        w._nav_buttons["projects"].click()
        project = w._views["projects"]
        self.assertFalse(project.advanced.isVisible())
        self.assertTrue(project._op_buttons["setup_prev"].isVisible())
        project.more_options.click()
        self.assertTrue(project._op_buttons["verify"].isVisible())
        project._ed_combo.setCurrentIndex(project._ed_combo.findData("dsh"))
        self.assertTrue(project._dsh_row.isVisible())
        self.assertFalse(project._op_buttons["rb_apply"].isVisible())
        project.more_options.click()
        self.assertFalse(project._dsh_row.isVisible())

    def test_gallery_switch_images_issues_and_staging(self):
        from qt_app.views.view_daily import DailyView
        from PySide6.QtGui import QPixmap
        view = DailyView(self.state)
        self.addCleanup(view.close)
        row = dict(id="1", name="Coat", zh="上衣", group="free", category="衣装",
                   shop="test", price="0 JPY", image="one", images=["one", "two"],
                   url="https://test.booth.pm/items/1", tags=[dict(name="星", zh="星星")])
        view.report = dict(day="2026-12-20", items=[dict(row, id=str(i+1)) for i in range(13)])
        view.archive(["2026-12-19", "2026-12-18"])
        self.assertEqual(view.dates.count(), 3)
        for url, color in (("one", "red"), ("two", "blue")):
            pix = QPixmap(30, 30)
            pix.fill(QColor(color))
            view.photos[url] = pix
        view.resize(1150, 800)
        view.show()
        view.select("free")
        _pump(180)
        self.assertEqual(view.current_columns, 4)
        self.assertEqual(len(view.cards), 12)
        first = view.cards[0]
        first.thumbs[1].click()
        self.assertEqual(first.photo.pic.toImage().pixelColor(10, 10), QColor("blue"))
        first.pick.click()
        self.assertEqual(self.state.staged_booth_refs[0]["name"], "Coat")
        view.next.click()
        self.assertEqual(len(view.cards), 1)
        view.prev.click()
        self.assertTrue(view.cards[0].pick.isChecked())
        view.translate.click()
        self.assertEqual(view.cards[0].title, "Coat")
        view.search.setText("星星")
        view.resize(860, 600)
        _pump(130)
        self.assertEqual(view.current_columns, 3)
        self.assertTrue(view.cards[0].pick.isChecked())
        view.search.setText("no_such_item")
        self.assertFalse(view.buttons)

    def test_salt_portraits_are_local_and_do_not_change_the_project(self) -> None:
        from qt_app.studio import Pattern
        landing = Pattern(self.state, self.fail)
        self.addCleanup(landing.close)
        project = self.state.active_project
        keys = set()
        for size in ((936, 194), (1352, 470)):
            landing.resize(*size)
            landing.show()
            _pump(50)
            for index, (_, filename) in enumerate(Pattern.PORTRAITS):
                button = landing.looks.button(index)
                self.assertTrue(landing.rect().contains(button.geometry()))
                button.click()
                landing.grab()
                self.assertFalse(landing.scaled.isNull())
                self.assertTrue(landing.photo.hasAlphaChannel())
                self.assertEqual(landing.photo.toImage(), QImage(str(DESKTOP_ROOT / "assets" / filename))
                                 .convertToFormat(landing.photo.toImage().format()))
                keys.add(landing.photo.cacheKey())
        self.assertEqual(len(keys), 3)
        self.assertEqual(self.state.active_project, project)
        self.assertFalse(self.state.staged_resources or self.state.staged_booth_refs)

    def test_library_send_imports_exactly_one_draft(self) -> None:
        from qt_app.main_window import MainWindow
        from services import workbench_service as wb
        from PySide6.QtWidgets import QPushButton

        w = MainWindow(self.state, initial_tab="library", auto_check_updates=False)
        self.addCleanup(w.close)
        w.show()
        _pump(200)
        lib = w._views["library"]
        lib._current_img_path = str(self.pkg_png)
        button = next(b for b in lib.findChildren(QPushButton) if b.text() == "送去圈选反馈")
        button.click()
        _pump(480)
        stage = w._views["workbench"]
        self.assertIs(w.stack.currentWidget(), stage)
        drafts = list((wb.resolve_workbench_space(str(self.proj)) / "drafts").glob("*.png"))
        self.assertEqual(len(drafts), 1)
        self.assertEqual(Path(stage.annotator.image_path()).read_bytes(), self.pkg_png.read_bytes())

    def test_annotator_draw_and_export_png(self) -> None:
        w = ScreenshotAnnotatorWidget()
        w.resize(640, 480)
        self.assertTrue(w.set_image(str(self.before_png)))
        w.add_normalized_shape("rect", 0.1, 0.2, 0.3, 0.4, "#f3a481")
        norm, pix = w.get_primary_rects()
        self.assertIsNotNone(norm)
        self.assertIsNotNone(pix)
        assert norm is not None and pix is not None
        self.assertAlmostEqual(norm["x"], 0.1, places=3)
        self.assertEqual(pix["w"], 96)
        png = w.export_annotated_png_bytes()
        self.assertIsNotNone(png)
        assert png is not None
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        w.undo()
        self.assertEqual(w.annotation_count(), 0)
        w.redo()
        self.assertEqual(w.annotation_count(), 1)

    def test_viewer3d_renders_non_blank_image(self) -> None:
        from services import mesh_preview
        w = MeshViewer3DWidget()
        w.resize(480, 360)
        md = mesh_preview.parse_mesh_file(self.obj_path, 60000)
        w.set_mesh(md)
        for mode in ("shaded", "wireframe", "normal"):
            w.set_render_mode(mode)
            img = w.render_to_image(320, 240)
            self.assertFalse(img.isNull())
            bg = QColor("#111419").rgb()
            non_bg = sum(1 for y in range(0, 240, 4) for x in range(0, 320, 4) if img.pixel(x, y) != bg)
            self.assertGreater(non_bg, 50, f"3D viewer rendered blank in mode={mode}")

    def test_compare_slider_paints_both_modes(self) -> None:
        w = ImageCompareWidget()
        w.resize(480, 300)
        w.set_images(str(self.before_png), str(self.after_png), "before_view.png", "after_view.png")
        for mode in ("curtain", "side_by_side"):
            w.set_mode(mode)
            w.set_split_ratio(0.42)
            pm = w.grab()
            self.assertFalse(pm.isNull())

    def test_all_five_views_instantiate_and_refresh(self) -> None:
        wb = WorkbenchView(self.state)
        lib = LibraryView(self.state)
        booth = BoothView(self.state)
        auth = AuthoringView(self.state)
        projs = ProjectsView(self.state)

        for v in (wb, lib, booth, auth, projs):
            v.resize(1200, 780)
            v.on_activated()
        _pump(450)
        QCoreApplication.processEvents()

        # Verify authoring table populated FitReport row incl. crossing delta column
        self.assertEqual(auth._parts_table.columnCount(), 9)
        self.assertEqual(auth._parts_table.rowCount(), 1)
        self.assertEqual(auth._parts_table.item(0, 4).text(), "12 → 0")
        self.assertEqual(auth._kpi_vals["counts"].text(), "1 / 0")
        # Verify projects list contains our isolated Unity fixture
        self.assertTrue(any(p["project_path"] == str(self.proj) for p in self.state.projects))
        # Ensure workbench fits mode label mapping never exposes raw id
        self.assertEqual(wb._fit_combo.itemText(0), "按本次需求")
        # Ensure Booth showcase presets are populated before searching
        self.assertGreaterEqual(len(booth.findChildren(QFrame, "PresetCard")), 5)

        # Scan local fixture folder into Library and confirm eager .unitypackage thumbnail + 3D mesh load
        from services import catalog_service
        catalog_service.scan_directory(str(self.assets), self.state.allowlist, recursive=True)
        lib.refresh()
        _pump(450)
        QCoreApplication.processEvents()
        items = lib._data.get("items") or []
        self.assertEqual(len(items), 2)
        pkg_item = next(i for i in items if i["ext"] == ".unitypackage")
        self.assertTrue(pkg_item.get("thumbnail_path"), "Expected eager .unitypackage thumbnail")
        self.assertTrue(Path(pkg_item["thumbnail_path"]).is_file())
        self.assertIsNotNone(lib.viewer3d._mesh)

    def test_library_avatar_grid_stops_reflowing_after_category_switch(self) -> None:
        from PySide6.QtTest import QSignalSpy
        from qt_app.widgets.library_cards import Gallery

        grid = Gallery(self.state)
        self.addCleanup(grid.close)
        grid.resize(998, 427)  # At six columns two rows fit, three require scrolling.
        grid.show()
        rows = [dict(id=str(i), name=f"Asset{i}", bases=[], category="衣服",
                     ext=".fbx", preview_kind="mesh") for i in range(48)]
        grid.populate(rows, -1)
        _pump(100)
        bar = grid.verticalScrollBar()
        self.assertTrue(bar.isVisible())
        cell = grid.gridSize()
        grid.populate([dict(row, category="素体") for row in rows[:12]], -1)
        _pump(100)
        changes = QSignalSpy(bar.rangeChanged)
        _pump(150)
        self.assertEqual(changes.count(), 0)
        self.assertFalse(bar.isVisible())
        self.assertEqual(grid.gridSize(), cell)
        self.assertTrue(grid.viewport().rect().contains(grid.visualItemRect(grid.item(11))))
        grid.resize(880, 427)
        _pump(100)
        self.assertTrue(bar.isVisible())
        grid.scrollToBottom()
        self.assertTrue(grid.viewport().rect().contains(grid.visualItemRect(grid.item(11))))

    def test_library_gallery_reflow_manual_cover_and_restore(self) -> None:
        from unittest.mock import patch
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QFileDialog
        from services import catalog_service, catalog_covers
        for i in range(55):
            (self.assets / f"sample_{i:03}.mat").touch()
        catalog_service.scan_directory(str(self.assets), self.state.allowlist)
        view = LibraryView(self.state)
        self.addCleanup(view.close)
        view.resize(1312, 674)
        view.show()
        view.on_activated()
        _pump(300)
        grid = view._grid
        self.assertTrue(view._preview.isHidden())
        self.assertEqual(grid.visualItemRect(grid.item(5)).y(), grid.visualItemRect(grid.item(0)).y())
        pos = grid.visualItemRect(grid.item(4)).center()
        QTest.mouseClick(grid.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pos)
        _pump(120)
        self.assertTrue(view._preview.isVisible())
        self.assertEqual(grid.currentRow(), 4)
        asset = grid.rows[4]
        self.assertEqual(view._selected_item["path"], asset["path"])
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(self.pkg_png), "PNG")):
            view._cover_btn.click()
        _pump(180)
        self.assertEqual(grid.cache[grid.keys[4]][1], str(self.pkg_png))
        other = LibraryView(self.state)
        self.addCleanup(other.close)
        self.assertEqual(other._grid.custom[catalog_covers.cover_id(asset)], str(self.pkg_png))
        view._cover_reset.click()
        self.assertFalse(catalog_covers.custom_covers())
        QTest.keyClick(grid, Qt.Key.Key_Escape)
        _pump(100)
        self.assertTrue(view._preview.isHidden())
        self.assertTrue(self.pkg_png.is_file())

    def test_start_from_library_stop_wait_and_single_delivery(self):
        from unittest.mock import patch
        from qt_app.main_window import MainWindow
        from services import quick_start as start
        w = MainWindow(self.state, initial_tab="library", auto_check_updates=False)
        self.addCleanup(w.close)
        w.show()
        _pump(120)
        self.state.toggle_staged_resource(dict(id="body", category="素体", name=self.pkg_path.name,
                                               path=str(self.pkg_path)))
        lib = w._views["library"]
        def until(test):
            for _ in range(100):
                if test():
                    return
                _pump(20)
            self.fail("Quick start did not reach the expected stage")
        with patch.object(start, "connect", return_value={}), patch.object(start, "launch_unity"), \
                patch.object(start, "ready", return_value=False) as ready, \
                patch.object(start, "dispatch", return_value="test") as send:
            lib._start_edit.click()
            dialog = w._start_dialog
            self.assertEqual(dialog.projects.currentData(), str(self.proj))
            dialog.go.click()
            until(lambda: dialog._timer.isActive())
            dialog.cancel.click()
            _pump(60)
            self.assertEqual(len(self.state.staged_resources), 1)
            send.assert_not_called()
            ready.return_value = True
            lib._start_edit.click()
            dialog = w._start_dialog
            dialog.go.click()
            dialog.go.click()
            until(lambda: w._start_dialog is None)
            send.assert_called_once()
            self.assertFalse(self.state.staged_resources)
            self.assertEqual(send.call_args.args[-1]["entry"]["selected_resources"][0]["id"], "body")
        w._views["projects"]._new_project.click()
        self.assertFalse(w._start_dialog.projects.currentData())
        w._start_dialog.reject()
        _pump(100)

    def test_first_scan_selects_directory_and_enables_rescan(self) -> None:
        from unittest.mock import patch
        from PySide6.QtWidgets import QFileDialog
        view = LibraryView(self.state)
        self.addCleanup(view.close)
        view.on_activated()
        _pump(180)
        self.assertFalse(view._rescan.isEnabled())
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.assets)):
            view._scan.click()
        for _ in range(60):
            _pump(25)
            if view._rescan.isEnabled():
                break
        self.assertTrue(view._rescan.isEnabled())
        self.assertEqual(view._dirs.currentData()["path"], str(self.assets.resolve()))
        self.assertTrue(view._remove.isEnabled())
        view._remove.click()
        _pump(200)
        self.assertEqual(view._dirs.count(), 0)
        self.assertTrue(self.obj_path.is_file())

    def test_library_migrate_filter_and_stage_exact_adaptation(self) -> None:
        from services import catalog_service as catalog
        folder = self.assets / "衣服" / "7042776Glitch"
        folder.mkdir(parents=True)
        for base in ("Eku", "Shinano"):
            _make_unitypackage(folder / f"Glitch_{base}.unitypackage", self.pkg_png)
        _make_png(folder / "Glitch.jpg", 64, 64, QColor("#556677"))
        for i in range(50):
            (self.assets / f"sample_{i}.mat").touch()
        catalog.scan_directory(str(self.assets), self.state.allowlist, max_items=1)
        doc = catalog._load_library()
        del doc["directories"][0]["index_version"]
        catalog._save_library(doc)
        view = LibraryView(self.state)
        self.addCleanup(view.close)
        view.resize(1110, 605)
        view.show()
        view.refresh()
        for _ in range(80):
            _pump(25)
            if view._data.get("file_count", 0) > 50 and not view._scanning:
                break
        self.assertEqual(view._data["file_count"], 55)
        self.assertEqual(view._sidebar_scroll.verticalScrollBar().maximum(), 0)
        self.assertTrue(view._next.isEnabled())
        view._next.click()
        _pump(200)
        self.assertEqual(view._offset, 48)
        view._search_edit.setText("Glitch")
        _pump(350)
        self.assertEqual(view._grid.count(), 1)
        self.assertEqual(view._offset, 0)
        view._choose_base(view._base_combo.findData("Shinano"))
        _pump(150)
        view._grid.setCurrentRow(0)
        _pump(200)
        self.assertEqual(view._variants.count(), 2)
        view._btn_stage.click()
        self.assertEqual(self.state.staged_resources[-1]["path"], str(folder / "Glitch_Shinano.unitypackage"))
        view._show_extras.click()
        _pump(100)
        self.assertEqual(view._selected_item["name"], "Glitch.jpg")
        view._search_edit.setText("no results here")
        _pump(350)
        self.assertFalse(view._btn_stage.isEnabled())
        self.assertIsNone(view._selected_item)

    def test_update_dialog_states(self) -> None:
        dlg = UpdateDialog(self.state, auto_check=False)
        dlg.apply_check_result({
            "has_update": True,
            "current_version": "2026.12.14",
            "latest_version": "2026.12.20",
            "notes_md": "- 全新工作室 UI\n- 强制 SHA-256 自动更新",
            "installer": {
                "file": "AvatarWorkbench_Setup_20261220_Win64.exe",
                "url": "file:///tmp/setup.exe",
                "sha256": "a" * 64,
                "bytes": 62000000,
                "target": "unified",
            },
        })
        self.assertIn("2026.12.20", dlg._headline.text())
        self.assertTrue(dlg._btn_primary.isEnabled())
        self.assertEqual(dlg._btn_primary.text(), "下载并校验更新")

        # Missing SHA-256 must fail closed (button disabled)
        dlg.apply_check_result({
            "has_update": True,
            "current_version": "2026.12.14",
            "latest_version": "2026.12.21",
            "notes_md": "",
            "installer": {"file": "x.exe", "url": "file:///x.exe", "sha256": "", "bytes": 100},
        })
        self.assertFalse(dlg._btn_primary.isEnabled())
        self.assertIn("禁止安装", dlg._sha_pill.text())

        # Up-to-date state
        dlg.apply_check_result({
            "has_update": False,
            "current_version": "2026.12.15",
            "latest_version": "2026.12.15",
            "notes_md": "",
            "installer": {},
        })
        self.assertIn("最新", dlg._headline.text())
        dlg.close()


if __name__ == "__main__":
    unittest.main()
