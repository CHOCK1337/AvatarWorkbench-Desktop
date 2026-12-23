"""Native PySide6 View 2 (v2 Studio): 素材库与 3D 预览 (LibraryView)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QCheckBox,
    QFileDialog,
    QSizePolicy,
    QSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services import catalog_service, catalog_covers, mesh_preview
from ..icons import get_icon
from ..state import AppState
from ..theme import COLORS
from ..widgets.library_cards import Gallery
from ..widgets.viewer3d import MeshViewer3DWidget
from ..workers import run_async

_PAGE = 48


def _combo():
    combo = QComboBox()
    combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    combo.setMinimumContentsLength(5)
    combo.setMaxVisibleItems(14)
    return combo


def _fmt_size(bytes_val: int | None) -> str:
    b = int(bytes_val or 0)
    if b <= 0:
        return "—"
    if b < 1024:
        return f"{b} B"
    if b < 1024 * 1024:
        return f"{b / 1024:.1f} KB"
    return f"{b / (1024 * 1024):.2f} MB"


def _clear_layout(lay) -> None:
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            w.deleteLater()


class LibraryView(QWidget):
    """Elevated gallery asset browser with 3-point studio 3D preview & package inspector."""

    scan_progress = Signal(int)

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._data: dict = {}
        self._category = "全部"
        self._base = ""
        self._query = ""
        self._selected_item: dict | None = None
        self._inspect_data: dict | None = None
        self._pkg_preview_paths: list[str] = []
        self._pkg_preview_idx = 0
        self._img_zoom = 1.0
        self._current_img_path = ""
        self._load_seq = 0
        self._inspect_seq = 0
        self._offset = 0
        self._migrating: set[str] = set()
        self._scanning = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(130)
        self._search_timer.timeout.connect(self._apply_search)
        self.scan_progress.connect(lambda n: self._scan.setText(f"已扫 {n:,}"))

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setChildrenCollapsible(False)
        root.addWidget(self._splitter, 1)

        self._splitter.addWidget(self._build_sidebar())
        self._splitter.addWidget(self._build_center_grid())
        self._preview = self._build_preview_panel()
        self._splitter.addWidget(self._preview)
        self._splitter.setStretchFactor(0, 0)
        self._splitter.setStretchFactor(1, 2)
        self._splitter.setStretchFactor(2, 0)
        self._splitter.setSizes([192, 700, 380])
        self._preview.hide()

        self.state.staging_changed.connect(lambda _r, _b: self._on_staging_changed())
        self.state.active_project_changed.connect(lambda _p: self.refresh())

    def _build_sidebar(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("panel", "true")
        panel.setMinimumWidth(164)
        panel.setMaximumWidth(220)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(6)

        hdr = QHBoxLayout()
        lbl = QLabel("分类筛选")
        lbl.setStyleSheet(f"color: {COLORS['muted']}; font-weight: 700; font-size: 12px;")
        hdr.addWidget(lbl)
        hdr.addStretch(1)
        btn_reset = QPushButton("重置")
        btn_reset.setProperty("variant", "ghost")
        btn_reset.setProperty("compact", "true")
        btn_reset.setFixedHeight(23)
        btn_reset.clicked.connect(self._reset_filters)
        hdr.addWidget(btn_reset)
        lay.addLayout(hdr)

        self._sidebar_scroll = QScrollArea()
        self._sidebar_scroll.setWidgetResizable(True)
        self._sidebar_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        host = QWidget()
        body = QVBoxLayout(host)
        body.setContentsMargins(0, 0, 3, 2)
        body.setSpacing(2)
        self._sidebar_scroll.setWidget(host)
        lay.addWidget(self._sidebar_scroll, 1)
        self._cats = {}
        for cat in catalog_service.ALL_CATEGORIES:
            btn = QPushButton(cat)
            btn.setCheckable(True)
            btn.setFixedHeight(27)
            btn.setStyleSheet(
                f"QPushButton {{ text-align:left; border:0; padding:3px 9px; border-radius:8px; background:transparent; }}"
                f"QPushButton:hover {{background:{COLORS['raised']};}}"
                f"QPushButton:checked {{background:{COLORS['accent_bg']}; color:{COLORS['accent_text']}; font-weight:700;}}")
            btn.clicked.connect(lambda _c, c=cat: self._select_category(c))
            self._cats[cat] = btn
            body.addWidget(btn)
        for title, attr in (("适配素体", "_base_combo"), ("索引目录", "_dirs")):
            lbl = QLabel(title)
            lbl.setStyleSheet(f"color: {COLORS['muted']}; font-weight: 700; font-size: 12px; padding-top: 5px;")
            body.addWidget(lbl)
            if attr == "_dirs":
                self._dir_title = lbl
            combo = _combo()
            setattr(self, attr, combo)
            body.addWidget(combo)
        self._base_combo.setEditable(True)
        self._base_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self._base_combo.completer().setFilterMode(Qt.MatchFlag.MatchContains)
        self._base_combo.completer().setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._base_combo.lineEdit().setClearButtonEnabled(True)
        self._base_combo.setToolTip("可直接输入素体名，或从列表选择")
        self._base_combo.lineEdit().setPlaceholderText("输入或选择素体")
        self._base_combo.activated.connect(self._choose_base)
        self._base_combo.lineEdit().textEdited.connect(self._base_edited)
        self._base_combo.lineEdit().returnPressed.connect(self._base_entered)
        self._dirs.currentIndexChanged.connect(self._directory_changed)
        row = QHBoxLayout()
        self._rescan = QPushButton("重新扫描")
        self._remove = QPushButton("移除")
        for b in (self._rescan, self._remove):
            b.setProperty("compact", "true")
            b.setEnabled(False)
            row.addWidget(b)
        self._remove.setToolTip("只移除目录索引，保留原文件")
        self._rescan.clicked.connect(lambda: self._start_scan(self._dirs.currentData()["path"]))
        self._remove.clicked.connect(lambda: self._remove_dir(self._dirs.currentData()["id"]))
        body.addLayout(row)
        body.addStretch(1)
        return panel

    def _build_center_grid(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("panel", "true")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 11, 12, 10)
        lay.setSpacing(9)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(get_icon("library", COLORS["accent"], 16).pixmap(16, 16))
        hdr.addWidget(ic)
        title = QLabel("素材库")
        title.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {COLORS['text']};")
        hdr.addWidget(title, 0)
        self._total_pill = QLabel("0 项")
        self._total_pill.setProperty("pill", "accent")
        hdr.addWidget(self._total_pill, 0)
        hdr.addStretch(1)

        self._start_edit = QPushButton("开始改模")
        self._start_edit.setProperty("variant", "primary")
        self._start_edit.clicked.connect(lambda: self.state.start_requested.emit(False))
        self.state.staging_changed.connect(self._sync_start)
        self._sync_start(self.state.staged_resources, self.state.staged_booth_refs)
        hdr.addWidget(self._start_edit)
        self._mochi = QPushButton("MochiFitter")
        self._mochi.setToolTip("管理转换器和来源、目标 Profile")
        self._mochi.clicked.connect(lambda: self.state.navigate_requested.emit("mochifitter"))
        hdr.addWidget(self._mochi)
        self._scan = QPushButton("扫描目录")
        self._scan.setIcon(get_icon("folder", COLORS["muted"], 13))
        self._scan.clicked.connect(self._scan_folder)
        hdr.addWidget(self._scan)
        lay.addLayout(hdr)
        controls = QHBoxLayout()
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("搜索款名、素体、文件格式…")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.returnPressed.connect(self._apply_search)
        self._search_edit.textChanged.connect(lambda: self._search_timer.start())
        controls.addWidget(self._search_edit, 1)
        self._by_file = QCheckBox("逐文件")
        self._by_file.setToolTip("默认按款合并，勾选后展示所有文件")
        self._by_file.toggled.connect(lambda: self.refresh())
        controls.addWidget(self._by_file)
        lay.addLayout(controls)
        self._empty = QLabel("扫描目录，查找本地素材")
        self._empty.setWordWrap(True)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setStyleSheet(f"color:{COLORS['muted']};")
        lay.addWidget(self._empty, 1)
        self._grid = Gallery(self.state)
        self._grid.picked.connect(self._pick_row)
        self._grid.action.connect(self._card_action)
        self._grid.hide()
        lay.addWidget(self._grid, 1)
        footer = QHBoxLayout()
        self._prev = QPushButton("上一页")
        self._next = QPushButton("下一页")
        self._page = QSpinBox()
        self._page.setRange(1, 1)
        self._page.setKeyboardTracking(False)
        self._page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._page.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self._page.setFixedWidth(64)
        self._page.valueChanged.connect(lambda n: self.refresh((n-1)*_PAGE))
        self._pages = QLabel("/ 1")
        for b in (self._prev, self._next):
            b.setProperty("compact", "true")
        self._prev.clicked.connect(self._page.stepDown)
        self._next.clicked.connect(self._page.stepUp)
        footer.addWidget(self._prev)
        footer.addStretch()
        footer.addWidget(self._page)
        footer.addWidget(self._pages)
        footer.addStretch()
        footer.addWidget(self._next)
        lay.addLayout(footer)
        return panel

    def _sync_start(self, files, refs):
        count = len(files) + len(refs)
        self._start_edit.setText(f"开始改模 · {count}" if count else "新建工程")

    def _build_preview_panel(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("panel", "true")
        panel.setMinimumWidth(340)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 11, 12, 10)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        self._prev_icon = QLabel()
        self._prev_icon.setPixmap(get_icon("cube", COLORS["cool"], 15).pixmap(15, 15))
        hdr.addWidget(self._prev_icon)
        self._prev_title = QLabel("预览区")
        self._prev_title.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {COLORS['text']};")
        self._prev_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._prev_title.setTextFormat(Qt.TextFormat.PlainText)
        hdr.addWidget(self._prev_title, 1)
        self._btn_stage = QPushButton("加入改模需求")
        self._btn_stage.setProperty("compact", "true")
        self._btn_stage.setEnabled(False)
        self._btn_stage.clicked.connect(self._toggle_selected_stage)
        hdr.addWidget(self._btn_stage, 0)
        self._close_preview = QPushButton("收起")
        self._close_preview.setProperty("compact", "true")
        self._close_preview.setToolTip("收起预览，展开素材库 (Esc)")
        self._close_preview.clicked.connect(self._collapse_preview)
        hdr.addWidget(self._close_preview)
        lay.addLayout(hdr)

        self._choice = QWidget()
        ch = QVBoxLayout(self._choice)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.setSpacing(5)
        self._choice_hint = QLabel()
        self._choice_hint.setStyleSheet(f"color:{COLORS['muted']};font-size:12px;")
        self._choice_hint.setWordWrap(True)
        ch.addWidget(self._choice_hint)
        self._variants = _combo()
        self._variants.activated.connect(self._variant_changed)
        choice_row = QHBoxLayout()
        choice_row.addWidget(self._variants, 1)
        self._show_extras = QCheckBox("附带文件")
        self._show_extras.setToolTip("切换到同款的配套材质、贴图和参考图")
        self._show_extras.clicked.connect(self._list_variants)
        choice_row.addWidget(self._show_extras)
        ch.addLayout(choice_row)
        lay.addWidget(self._choice)
        self._choice.hide()
        self._stack = QStackedWidget()
        lay.addWidget(self._stack, 1)

        # Page 0: Illustrated Empty
        p_empty = QFrame()
        p_empty.setObjectName("PreviewEmpty")
        p_empty.setStyleSheet(
            f"QFrame#PreviewEmpty {{ background: #fff7f0; border: 0 solid {COLORS['edge']}; border-radius: 10px; }}"
        )
        pe = QVBoxLayout(p_empty)
        pe.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pe.setSpacing(8)
        em = QLabel()
        em.setPixmap(get_icon("cube", COLORS["accent"], 48).pixmap(48, 48))
        em.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pe.addWidget(em)
        pt = QLabel("选择素材查看预览")
        pt.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {COLORS['text']}; border: none; background: transparent;")
        pt.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pd = QLabel("同款的不同适配收在一张卡片里。\n选择具体文件后，再加入改模需求。")
        pd.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pd.setWordWrap(True)
        pd.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px; border: none; background: transparent;")
        pe.addWidget(pt)
        pe.addWidget(pd)
        self._stack.addWidget(p_empty)

        # Page 1: Studio 3D Mesh Viewer
        p_mesh = QWidget()
        ml = QVBoxLayout(p_mesh)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(7)
        ctrl = QHBoxLayout()
        ctrl.setSpacing(4)
        self._mode_btns: dict[str, QPushButton] = {}
        for mid, label in (("shaded", "着色"), ("wireframe", "线框"), ("normal", "法线")):
            b = QPushButton(label)
            b.setCheckable(True)
            b.setChecked(mid == "shaded")
            b.setFixedHeight(26)
            b.setProperty("compact", "true")
            b.clicked.connect(lambda _c, m=mid: self._set_mesh_mode(m))
            self._mode_btns[mid] = b
            ctrl.addWidget(b)
        ctrl.addStretch(1)
        for pid, label in (("front", "正面"), ("side", "侧面"), ("back", "背面"), ("reset", "重置")):
            b = QPushButton(label)
            b.setFixedHeight(26)
            b.setProperty("compact", "true")
            b.clicked.connect(lambda _c, p=pid: self.viewer3d.set_preset(p))
            ctrl.addWidget(b)
        ml.addLayout(ctrl)
        self.viewer3d = MeshViewer3DWidget()
        ml.addWidget(self.viewer3d, 1)
        self._mesh_extra = QLabel("三点布光工作室渲染 · 左键旋转 · 右键平移 · 滚轮缩放")
        self._mesh_extra.setWordWrap(True)
        self._mesh_extra.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px;")
        ml.addWidget(self._mesh_extra)
        self._stack.addWidget(p_mesh)

        # Page 2: Image Zoom Viewer
        p_img = QWidget()
        il = QVBoxLayout(p_img)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(6)
        ictrl = QHBoxLayout()
        b_out = QPushButton("−")
        b_out.setProperty("compact", "true")
        b_out.setFixedHeight(26)
        b_out.clicked.connect(lambda: self._zoom_image(0.8))
        self._img_pct = QLabel("100%")
        self._img_pct.setStyleSheet(f"color: {COLORS['muted']}; font-family: Consolas;")
        b_in = QPushButton("+")
        b_in.setProperty("compact", "true")
        b_in.setFixedHeight(26)
        b_in.clicked.connect(lambda: self._zoom_image(1.25))
        b_fit = QPushButton("适配")
        b_fit.setProperty("compact", "true")
        b_fit.setFixedHeight(26)
        b_fit.clicked.connect(lambda: self._zoom_image(0.0))
        b_annot = QPushButton("送去圈选反馈")
        b_annot.setIcon(get_icon("rect", COLORS["on_fill"], 12))
        b_annot.setProperty("variant", "primary")
        b_annot.setProperty("compact", "true")
        b_annot.setFixedHeight(26)
        b_annot.clicked.connect(self._send_to_annotator)
        for w in (b_out, self._img_pct, b_in, b_fit):
            ictrl.addWidget(w)
        ictrl.addStretch(1)
        ictrl.addWidget(b_annot)
        il.addLayout(ictrl)
        img_scroll = QScrollArea()
        img_scroll.setWidgetResizable(True)
        img_scroll.setStyleSheet("background: #0d1015; border: 1px solid #2d3545; border-radius: 8px;")
        self._img_lbl = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_scroll.setWidget(self._img_lbl)
        il.addWidget(img_scroll, 1)
        self._stack.addWidget(p_img)

        # Page 3: .unitypackage Inspector
        p_pkg = QWidget()
        pl = QVBoxLayout(p_pkg)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(7)
        pkg_nav = QHBoxLayout()
        self._pkg_idx_lbl = QLabel("")
        self._pkg_idx_lbl.setStyleSheet(f"color: {COLORS['muted']}; font-size: 12px;")
        self._pkg_prev_btn = QPushButton("上一张")
        self._pkg_prev_btn.setProperty("compact", "true")
        self._pkg_prev_btn.setFixedHeight(24)
        self._pkg_prev_btn.clicked.connect(lambda: self._step_pkg_preview(-1))
        self._pkg_next_btn = QPushButton("下一张")
        self._pkg_next_btn.setProperty("compact", "true")
        self._pkg_next_btn.setFixedHeight(24)
        self._pkg_next_btn.clicked.connect(lambda: self._step_pkg_preview(1))
        pkg_nav.addWidget(self._pkg_idx_lbl)
        pkg_nav.addStretch(1)
        pkg_nav.addWidget(self._pkg_prev_btn)
        pkg_nav.addWidget(self._pkg_next_btn)
        pl.addLayout(pkg_nav)

        self._pkg_cover = QLabel("未包含 preview.png 封面")
        self._pkg_cover.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._pkg_cover.setMinimumHeight(196)
        self._pkg_cover.setStyleSheet(
            f"background: #0d1015; border: 1px solid {COLORS['line']}; border-radius: 9px; color: {COLORS['faint']};"
        )
        pl.addWidget(self._pkg_cover)

        self._pkg_chips_host = QWidget()
        self._pkg_chips_lay = QGridLayout(self._pkg_chips_host)
        self._pkg_chips_lay.setContentsMargins(0, 0, 0, 0)
        self._pkg_chips_lay.setSpacing(5)
        pl.addWidget(self._pkg_chips_host)

        self._pkg_tree = QListWidget()
        self._pkg_tree.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        pl.addWidget(self._pkg_tree, 1)
        self._stack.addWidget(p_pkg)

        # Page 4: .prefab Inspector
        p_pf = QWidget()
        pfl = QVBoxLayout(p_pf)
        pfl.setContentsMargins(0, 0, 0, 0)
        pfl.setSpacing(6)
        self._pf_summary = QLabel("")
        self._pf_summary.setWordWrap(True)
        self._pf_summary.setStyleSheet(f"color: {COLORS['text']}; font-weight: 700;")
        pfl.addWidget(self._pf_summary)
        self._pf_table = QTableWidget(0, 2)
        self._pf_table.setHorizontalHeaderLabels(["组件类型", "数量"])
        self._pf_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._pf_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._pf_table.verticalHeader().setVisible(False)
        pfl.addWidget(self._pf_table, 1)
        self._pf_refs = QLabel("")
        self._pf_refs.setWordWrap(True)
        self._pf_refs.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px;")
        pfl.addWidget(self._pf_refs)
        self._stack.addWidget(p_pf)

        self._info = QLabel()
        self._info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._info.setWordWrap(True)
        self._info.setTextFormat(Qt.TextFormat.PlainText)
        self._info.setStyleSheet(f"color:{COLORS['muted']};padding:12px;")
        self._stack.addWidget(self._info)

        # Footer
        self._meta_lbl = QLabel("")
        self._meta_lbl.setWordWrap(True)
        self._meta_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self._meta_lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._meta_lbl.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px;")
        lay.addWidget(self._meta_lbl)
        foot = QHBoxLayout()
        self._btn_reveal = QPushButton("定位文件")
        self._btn_reveal.setIcon(get_icon("external", COLORS["muted"], 12))
        self._btn_reveal.setProperty("compact", "true")
        self._btn_reveal.setEnabled(False)
        self._btn_reveal.clicked.connect(self._reveal_selected)
        foot.addWidget(self._btn_reveal)
        foot.addStretch(1)
        self._cover_btn = QPushButton("指定封面")
        self._cover_btn.setProperty("compact", "true")
        self._cover_btn.setToolTip("为这张卡片选择本机图片，不修改原素材")
        self._cover_btn.clicked.connect(self._pick_cover)
        foot.addWidget(self._cover_btn)
        self._cover_reset = QPushButton("恢复自动")
        self._cover_reset.setProperty("compact", "true")
        self._cover_reset.clicked.connect(lambda: self._change_cover(None))
        foot.addWidget(self._cover_reset)
        lay.addLayout(foot)
        return panel

    def _render_catalog(self, data: dict) -> None:
        self._data = data or {}
        counts = self._data.get("category_counts") or {}
        total = int(self._data.get("total") or 0)
        self._total_pill.setText(f"{total:,} " + ("个文件" if self._by_file.isChecked() else "项"))
        self._total_pill.setToolTip(f"共索引 {data.get('file_count', 0):,} 个文件，默认合并同款适配")
        for cat, btn in self._cats.items():
            n = counts.get(cat, 0)
            btn.setVisible(bool(n) or cat in ("全部", "素体", self._category))
            btn.setChecked(cat == self._category)
            btn.setText(f"{cat}   {n:,}")

        bases = data.get("bases", [])
        combo = self._base_combo
        if bases != [combo.itemText(i) for i in range(1, combo.count())] or not combo.count():
            combo.clear()
            combo.addItem("全部素体", "")
            for base in bases:
                combo.addItem(base, base)
        combo.setCurrentIndex(max(0, combo.findData(self._base)))
        current = self._dirs.currentData() or {}
        self._dirs.blockSignals(True)
        self._dirs.clear()
        dirs = data.get("directories", [])
        for d in dirs:
            self._dirs.addItem(d["name"], d)
            if current.get("id") == d["id"]:
                self._dirs.setCurrentIndex(self._dirs.count()-1)
        self._dirs.setPlaceholderText("未扫描目录")
        if dirs and self._dirs.currentIndex() < 0:
            self._dirs.setCurrentIndex(0)
        self._dirs.blockSignals(False)
        self._directory_changed()

        items = data.get("items", [])
        self._offset = data["offset"]
        pages = max(1, (total + _PAGE - 1) // _PAGE)
        self._page.blockSignals(True)
        self._page.setMaximum(pages)
        self._page.setValue(1 + self._offset // _PAGE)
        self._page.blockSignals(False)
        self._pages.setText(f"/ {pages}")
        self._prev.setEnabled(self._page.value() > 1)
        self._next.setEnabled(self._page.value() < pages)
        self._empty.setVisible(not items)
        self._grid.setVisible(bool(items))
        self._empty.setText("没有符合条件的素材，试试重置筛选。" if dirs else "扫描目录，查找本地素材")
        self._clear_preview()
        # Tiny meshes can display immediately. Searching a large library must
        # not launch a decompression or mesh parse for every keystroke.
        idx = next((i for i, it in enumerate(items) if it["preview_kind"] == "mesh"
                    and it["size_bytes"] < 256*1024), -1) if total <= 5 else -1
        self._grid.populate(items, idx)
        if idx >= 0:
            self._pick_row(idx)
        if not self._scanning:
            legacy = next((d for d in dirs if d.get("needs_rescan") and d["id"] not in self._migrating), None)
            if legacy:
                self._migrating.add(legacy["id"])
                self._start_scan(legacy["path"], migration=True)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._preview.isVisible():
            self._collapse_preview()
            event.accept()
            return
        super().keyPressEvent(event)

    def _collapse_preview(self):
        current = self._grid.currentItem()
        self._grid.setCurrentRow(-1)
        self._clear_preview()
        if current:
            self._grid.scrollToItem(current)
        self._grid.setFocus()

    def _pick_cover(self):
        path, _ = QFileDialog.getOpenFileName(self, "为当前素材指定封面", "",
                                              "本地图片 (*.png *.jpg *.jpeg *.webp *.bmp *.gif)")
        if path:
            self._change_cover(path)

    def _change_cover(self, path):
        idx = self._grid.currentRow()
        if idx < 0:
            return
        try:
            self._grid.set_custom(idx, path)
        except (OSError, ValueError) as exc:
            self.state.notify(f"保存封面失败：{exc}", "error")
            return
        self._cover_reset.setVisible(bool(path))
        self.state.notify("已指定本地封面" if path else "已恢复自动封面", "ok")

    def _clear_preview(self):
        self._preview.hide()
        self._inspect_seq += 1
        self._selected_item = None
        self._choice.hide()
        self._prev_title.setText("预览区")
        self._btn_stage.setEnabled(False)
        self._btn_stage.setText("加入改模需求")
        self._btn_reveal.setEnabled(False)
        self._stack.setCurrentIndex(0)
        self._meta_lbl.clear()

    def _pick_row(self, idx):
        if idx < 0:
            return
        item = self._data["items"][idx]
        if self._preview.isHidden():
            self._preview.show()
            self._grid.scrollToItem(self._grid.item(idx))
        elif self._selected_item and any(v["id"] == self._selected_item["id"]
                                         for v in item.get("variants", [item])):
            return
        self._cover_reset.setVisible(catalog_covers.cover_id(item) in self._grid.custom)
        variants = item.get("variants", [])
        self._choice.setVisible(bool(variants))
        self._variants.clear()
        if variants:
            self._show_extras.setVisible(item["primary_count"] < len(variants))
            self._show_extras.setChecked(False)
            self._list_variants(False)
        else:
            self._select_item(item)

    def _list_variants(self, extras):
        item = self._data["items"][self._grid.currentRow()]
        variants = item["variants"]
        main = item["primary_count"]
        count = len(item["bases"])
        hint = f"适配 {count} 个素体  ·  " if count > 1 else ""
        ids = range(main, len(variants)) if extras else range(main)
        self._choice_hint.setText(f"{hint}{len(ids)} 个{'附带' if extras else ''}文件，加入需求时仅使用所选文件")
        self._variants.clear()
        for i in ids:
            variant = variants[i]
            label = " / ".join(variant["bases"]) if variant["kind"] != "image" else "图片"
            self._variants.addItem((label + "  ·  " if label else "") + variant["name"], i)
            idx = self._variants.count() - 1
            self._variants.setItemData(idx, variant["path"], Qt.ItemDataRole.ToolTipRole)
            if variant["id"] == item["id"]:
                self._variants.setCurrentIndex(idx)
        self._variant_changed(self._variants.currentIndex())

    def _variant_changed(self, idx):
        row = self._data["items"][self._grid.currentRow()]
        self._select_item(row["variants"][self._variants.itemData(idx)])
        self._prev_title.setText(row["display_name"])
        self._variants.setToolTip(self._selected_item["path"])

    def _card_action(self, idx):
        if self._grid.currentRow() != idx:
            self._grid.setCurrentRow(idx)
        if self._data["items"][idx].get("variants"):
            self._variants.showPopup()
        else:
            self._toggle_selected_stage()

    def _select_item(self, item: dict) -> None:
        self._selected_item = item
        self._prev_title.setText(item["name"])
        self._prev_title.setToolTip(item["path"])
        self._btn_stage.setEnabled(True)
        self._btn_reveal.setEnabled(True)
        self._sync_stage_button()
        self._info.setText("正在读取所选文件…")
        self._stack.setCurrentWidget(self._info)

        self._inspect_seq += 1
        seq = self._inspect_seq
        path = str(item.get("path") or "")
        kind = str(item.get("preview_kind") or "")
        ic_name = "cube" if kind == "mesh" else ("package" if kind == "unitypackage" else ("image" if kind == "image" else "folder"))
        ic_col = COLORS["cool"] if kind == "mesh" else COLORS["accent"]
        self._prev_icon.setPixmap(get_icon(ic_name, ic_col, 15).pixmap(15, 15))
        self._meta_lbl.setText(f"{item.get('category', '未分类')} · {item.get('ext', '')} · {_fmt_size(item.get('size_bytes'))}\n{path}")

        if kind == "mesh":
            self._stack.setCurrentIndex(1)
            self.viewer3d.clear()
            self._mesh_extra.setText("正在解析 3D 网格几何…")
            run_async(
                mesh_preview.parse_mesh_file,
                Path(path),
                60000,
                on_success=lambda md: self._apply_mesh_data(seq, md),
                on_error=lambda e: self._mesh_extra.setText(f"3D 解析失败：{e}") if seq == self._inspect_seq else None,
                owner=self,
            )
            return

        run_async(
            catalog_service.inspect_asset,
            path,
            self.state.allowlist,
            bulk=True,
            on_success=lambda ins: self._apply_inspect_data(seq, item, ins),
            on_error=lambda e: self._info.setText(f"读取失败，可在资源管理器查看原文件。\n{e}") if seq == self._inspect_seq else None,
            owner=self,
        )

    def _apply_mesh_data(self, seq: int, md: dict) -> None:
        if seq != self._inspect_seq:
            return
        self.viewer3d.set_mesh(md)
        st = md.get("stats") or {}
        parts = []
        src = int(st.get("source_triangles") or 0)
        cur = int(st.get("triangles") or 0)
        if src > cur:
            parts.append(f"原始三角面 {src:,}，已降面预览 {cur:,}")
        mats = st.get("materials") or []
        if mats:
            parts.append("材质: " + ", ".join(str(m) for m in mats[:6]))
        parts.append("三点工作室布光")
        self._mesh_extra.setText(" · ".join(parts))

    def _apply_inspect_data(self, seq: int, item: dict, ins: dict) -> None:
        if seq != self._inspect_seq:
            return
        self._inspect_data = ins
        sha = str(ins.get("sha256") or "")
        self._meta_lbl.setText(
            f"{item.get('category', '未分类')} · {ins.get('ext', '')} · {_fmt_size(ins.get('size_bytes'))}"
            + (f" · SHA-256: {sha[:20]}…" if sha else "")
            + f"\n{ins.get('path', '')}"
        )

        pkind = ins.get("preview_kind")
        if pkind == "image" and isinstance(ins.get("image"), dict):
            img_info = ins["image"]
            img_path = str(img_info.get("path") or ins.get("path") or "")
            self._current_img_path = img_path
            self._img_zoom = 1.0
            self._render_zoom_image()
            self._stack.setCurrentIndex(2)
        elif pkind in ("unitypackage", "archive"):
            up = ins[pkind]
            self._pkg_preview_paths = [str(p) for p in (up.get("preview_paths") or []) if Path(str(p)).is_file()]
            self._pkg_preview_idx = 0
            self._render_pkg_preview()
            self._pkg_cover.setVisible(bool(self._pkg_preview_paths))
            self._pkg_prev_btn.setVisible(len(self._pkg_preview_paths) > 1)
            self._pkg_next_btn.setVisible(len(self._pkg_preview_paths) > 1)
            if pkind == "archive":
                self._pkg_idx_lbl.setText("ZIP 文件目录 · 未解压")
            _clear_layout(self._pkg_chips_lay)
            bd = up.get("breakdown") or {}
            chips = [("共", f"{up.get('asset_count', up.get('entry_count', 0))} 项")]
            for k, v in bd.items():
                if v:
                    chips.append((k, str(v)))
            for idx, (k, v) in enumerate(chips):
                lbl = QLabel(f"{k}: {v}")
                lbl.setProperty("pill", "accent" if idx == 0 else "muted")
                self._pkg_chips_lay.addWidget(lbl, idx // 3, idx % 3)
            self._pkg_tree.clear()
            for sp in (up.get("sample_paths") or []):
                QListWidgetItem(str(sp), self._pkg_tree)
            self._stack.setCurrentIndex(3)
        elif pkind == "prefab" and isinstance(ins.get("prefab"), dict):
            pf = ins["prefab"]
            self._pf_summary.setText(f"{pf.get('name', '')}  ·  {pf.get('game_objects', 0)} 个 GameObject")
            comps = pf.get("components") or []
            self._pf_table.setRowCount(len(comps))
            for r, c in enumerate(comps):
                self._pf_table.setItem(r, 0, QTableWidgetItem(str(c.get("type", ""))))
                self._pf_table.setItem(r, 1, QTableWidgetItem(str(c.get("count", 0))))
            refs = []
            if pf.get("mesh_refs"):
                refs.append("网格引用: " + ", ".join(str(x) for x in pf["mesh_refs"][:6]))
            if pf.get("material_refs"):
                refs.append("材质引用: " + ", ".join(str(x) for x in pf["material_refs"][:6]))
            self._pf_refs.setText("\n".join(refs))
            self._stack.setCurrentIndex(4)
        else:
            self._info.setText("此格式可加入改模需求，暂不支持内容预览。")
            self._stack.setCurrentWidget(self._info)

    def _render_pkg_preview(self) -> None:
        if not self._pkg_preview_paths:
            self._pkg_idx_lbl.setText("未包含内置 preview.png 封面")
            self._pkg_prev_btn.setEnabled(False)
            self._pkg_next_btn.setEnabled(False)
            self._pkg_cover.setPixmap(QPixmap())
            self._pkg_cover.setText("未包含 preview.png 封面")
            return
        idx = self._pkg_preview_idx % len(self._pkg_preview_paths)
        self._pkg_idx_lbl.setText(f"内置预览图 ({idx + 1}/{len(self._pkg_preview_paths)})")
        multi = len(self._pkg_preview_paths) > 1
        self._pkg_prev_btn.setEnabled(multi)
        self._pkg_next_btn.setEnabled(multi)
        pm = QPixmap(self._pkg_preview_paths[idx])
        if not pm.isNull():
            self._pkg_cover.setPixmap(pm.scaled(360, 210, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            self._pkg_cover.setText("预览图解码失败")

    def _step_pkg_preview(self, delta: int) -> None:
        if self._pkg_preview_paths:
            self._pkg_preview_idx = (self._pkg_preview_idx + delta) % len(self._pkg_preview_paths)
            self._render_pkg_preview()

    def _zoom_image(self, factor: float) -> None:
        self._img_zoom = 1.0 if factor == 0.0 else max(0.25, min(4.0, self._img_zoom * factor))
        self._render_zoom_image()

    def _render_zoom_image(self) -> None:
        self._img_pct.setText(f"{int(round(self._img_zoom * 100))}%")
        pm = QPixmap(self._current_img_path)
        if pm.isNull():
            self._img_lbl.setText("无法加载图片")
            return
        tw = max(40, int(round(pm.width() * self._img_zoom * 0.6))) if self._img_zoom != 1.0 else min(380, pm.width())
        th = max(40, int(round(pm.height() * self._img_zoom * 0.6))) if self._img_zoom != 1.0 else min(320, pm.height())
        self._img_lbl.setPixmap(pm.scaled(tw, th, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def _send_to_annotator(self) -> None:
        if self._current_img_path:
            self.state.annotate_image_requested.emit(self._current_img_path)
            self.state.navigate_requested.emit("workbench")

    def _set_mesh_mode(self, mode: str) -> None:
        self.viewer3d.set_render_mode(mode)
        for mid, btn in self._mode_btns.items():
            btn.setChecked(mid == mode)

    def _toggle_selected_stage(self) -> None:
        if self._selected_item:
            self.state.toggle_staged_resource(self._selected_item)

    def _sync_stage_button(self) -> None:
        if not self._selected_item:
            return
        picked = self.state.is_resource_staged(str(self._selected_item.get("id") or ""))
        self._btn_stage.setText("已加入需求" if picked else "加入改模需求")
        self._btn_stage.setProperty("variant", "primary" if picked else "")
        self._btn_stage.style().unpolish(self._btn_stage)
        self._btn_stage.style().polish(self._btn_stage)

    def _on_staging_changed(self) -> None:
        self._sync_stage_button()
        self._grid.viewport().update()

    def _reveal_selected(self) -> None:
        if self._selected_item and self._selected_item.get("path"):
            self.state.open_local_path(str(self._selected_item["path"]), reveal=True)

    def _select_category(self, cat: str) -> None:
        self._category = cat
        self.refresh()

    def _choose_base(self, idx):
        base = self._base_combo.itemData(idx) or ""
        if base != self._base:
            self._base = base
            self.refresh()

    def _base_edited(self, text):
        if not text and self._base:
            self._choose_base(0)

    def _base_entered(self):
        text = self._base_combo.currentText().strip().casefold()
        idx = next((i for i in range(self._base_combo.count()) if self._base_combo.itemText(i).casefold() == text), -1)
        if idx >= 0:
            self._choose_base(idx)

    def _reset_filters(self) -> None:
        self._category = "全部"
        self._base = ""
        self._query = ""
        self._search_edit.clear()
        self._search_timer.stop()
        self.refresh()

    def _apply_search(self) -> None:
        self._search_timer.stop()
        self._query = self._search_edit.text().strip()
        self.refresh()

    def _directory_changed(self):
        directory = self._dirs.currentData() or {}
        self._dir_title.setText(f"索引目录 · {directory['count']:,} 个文件" if directory else "索引目录")
        self._dirs.setToolTip(directory.get("path", ""))
        for b in (self._rescan, self._remove):
            b.setEnabled(not self._scanning and directory.get("origin") == "desktop")

    def _scan_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择本地素材目录（仅读取，不修改原文件）")
        if folder:
            self._start_scan(folder)

    def _start_scan(self, folder, migration=False):
        if self._scanning:
            return
        self._scanning = True
        self._scan.setText("扫描中…")
        self._scan.setEnabled(False)
        self._directory_changed()

        def done(result):
            self._grid.cache.clear()
            skipped = result["directory"]["skipped"]
            msg = f"已索引 {result['added_items']:,} 个文件，默认按款展示"
            self.state.notify(msg + (f"，跳过 {skipped} 个不可读项目" if skipped else ""), "ok")
            if migration:
                self.refresh()
            else:
                self._reset_filters()

        def finish():
            self._scanning = False
            self._scan.setEnabled(True)
            self._scan.setText("扫描目录")
            self._directory_changed()

        run_async(catalog_service.scan_directory, folder, self.state.allowlist, progress=self.scan_progress.emit,
                  on_success=done, on_error=lambda e: self.state.notify(f"扫描失败：{e}", "error"),
                  on_finally=finish, owner=self, bulk=True)

    def _remove_dir(self, dir_id: str) -> None:
        run_async(
            catalog_service.remove_directory,
            dir_id,
            bulk=True,
            on_success=lambda _r: (self.state.notify("已移除目录索引，原文件保留", "ok"), self._reset_filters()),
            on_error=lambda e: self.state.notify(str(e), "error"),
            owner=self,
        )

    def on_activated(self) -> None:
        self.refresh()

    def refresh(self, offset=0) -> None:
        self._load_seq += 1
        seq = self._load_seq
        run_async(
            catalog_service.query_catalog,
            self.state.active_project,
            self.state.allowlist,
            query=self._query,
            category="" if self._category == "全部" else self._category,
            base=self._base,
            offset=offset,
            limit=_PAGE,
            grouped=not self._by_file.isChecked(),
            bulk=True,
            on_success=lambda data: self._render_catalog(data) if seq == self._load_seq else None,
            on_error=lambda e: self.state.notify(f"加载素材库失败：{e}", "error"),
            owner=self,
        )
