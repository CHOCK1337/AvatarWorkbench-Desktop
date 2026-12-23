"""Native PySide6 View 1 (v2 Studio): 改模工作台 (WorkbenchView)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import time

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from services import antigravity_session as policy, quick_start, workbench_service, team, studio
from ..icons import get_emblem_pixmap, get_icon
from ..state import AppState
from ..theme import COLORS
from ..widgets.annotator import ANNOTATION_COLORS, ScreenshotAnnotatorWidget
from ..widgets.auto_studio import show_studio
from ..workers import run_async

STATUS_META = {
    "received": ("已保存，等待读取", "warn"),
    "waiting_dsh": ("已保存，等 DSH 读取", "accent"),
    "waiting_antigravity": ("已保存，等 Antigravity 读取", "accent"),
    "binding_pending": ("等待绑定确认", "warn"),
    "accepted": ("已接收", "ok"),
    "seen": ("AI 已读", "ok"),
    "processing_feedback": ("正在修改", "accent"),
    "waiting_user": ("等你手动操作", "warn"),
    "addressed": ("已回复 · 请你确认效果", "ok"),
    "unknown": ("未记录", "muted"),
}

FIT_MODE_LABELS = {m["id"]: m["label"] for m in workbench_service.FIT_MODES}
KIND_LABELS = {"preview": "预览证据", "draft": "草稿标注", "feedback": "反馈附图"}


def _repolish(widget: QWidget) -> None:
    st = widget.style()
    st.unpolish(widget)
    st.polish(widget)


def _fmt_time(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%m-%d %H:%M")
    except ValueError:
        return str(iso)


def _make_pill(text: str, kind: str = "muted") -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("pill", kind)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return lbl


class _TextDialog(QDialog):
    def __init__(self, title: str, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(700, 460)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)
        edit = QPlainTextEdit()
        edit.setReadOnly(True)
        edit.setPlainText(text)
        edit.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        lay.addWidget(edit, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn_copy = QPushButton("复制全部")
        btn_copy.setIcon(get_icon("copy", COLORS["on_fill"], 14))
        btn_copy.setProperty("variant", "primary")
        btn_copy.clicked.connect(lambda: QApplication.clipboard().setText(text))
        btn_close = QPushButton("关闭")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_copy)
        row.addWidget(btn_close)
        lay.addLayout(row)


class _ImageDialog(QDialog):
    def __init__(self, title: str, img_path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(920, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 14, 14, 14)
        lbl = QLabel()
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet("background: #0d1015; border: 1px solid #2d3545; border-radius: 8px;")
        pm = QPixmap(img_path)
        if not pm.isNull():
            lbl.setPixmap(pm.scaled(876, 568, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        else:
            lbl.setText("无法加载图片：" + img_path)
        lay.addWidget(lbl, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton("关闭")
        btn.clicked.connect(self.accept)
        row.addWidget(btn)
        lay.addLayout(row)


class AnnotationTools(QFrame):
    """Keep the toolbar usable as the canvas splitter moves."""

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().width() < 625
        for button in self.findChildren(QPushButton):
            title = button.accessibleName()
            if title and not button.icon().isNull():
                button.setText("" if compact else title)


class WorkbenchView(QWidget):
    """Studio-grade avatar modification workbench with annotator, lease & timeline inbox."""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state = state
        self._data: dict = {}
        self._selected_shot: dict | None = None
        self._pending_shot_path: str | None = None
        self._expanded_ids: set[str] = set()
        self._tool_buttons: dict[str, QPushButton] = {}
        self._color_buttons: dict[str, QPushButton] = {}
        self._busy = False
        self._load_seq = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._empty_panel = QFrame()
        self._empty_panel.setProperty("panel","true")
        empty = QVBoxLayout(self._empty_panel)
        empty.setSpacing(16)
        empty.addStretch()
        symbol = QLabel()
        symbol.setPixmap(get_icon("image",COLORS["accent"],52).pixmap(52,52))
        empty.addWidget(symbol,0,Qt.AlignCenter)
        title = QLabel("选择一个工程来改模")
        title.setProperty("role","title")
        empty.addWidget(title,0,Qt.AlignCenter)
        desc = QLabel("选好工程后，可导入截图、圈选衣装部位和提交需求。")
        desc.setProperty("role","muted")
        empty.addWidget(desc,0,Qt.AlignCenter)
        button = QPushButton("  选择 Unity 工程")
        button.setIcon(get_icon("folder",COLORS["on_fill"],18))
        button.setProperty("variant","primary")
        button.setFixedSize(176,44)
        button.clicked.connect(self._pick_project)
        empty.addWidget(button,0,Qt.AlignCenter)
        empty.addStretch()
        root.addWidget(self._empty_panel)

        # Main workspace splitter
        self._splitter = QSplitter(Qt.Orientation.Horizontal)
        self._splitter.setChildrenCollapsible(False)
        root.addWidget(self._splitter, 1)

        left_wrap = QWidget()
        left_lay = QVBoxLayout(left_wrap)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(10)
        left_lay.addWidget(self._build_stage_panel(), 1)
        left_lay.addWidget(self._build_composer_panel(), 0)
        self._splitter.addWidget(left_wrap)

        right_wrap = QWidget()
        right_wrap.setMinimumWidth(312)
        right_wrap.setMaximumWidth(450)
        right_lay = QVBoxLayout(right_wrap)
        right_lay.setContentsMargins(0, 0, 0, 0)
        right_lay.setSpacing(10)
        right_lay.addWidget(self._build_lease_panel(), 0)
        self._fc_card = self._build_finish_check_panel()
        self._fc_card.hide()
        right_lay.addWidget(self._fc_card, 0)
        right_lay.addWidget(self._build_inbox_panel(), 1)
        self._splitter.addWidget(right_wrap)
        self._splitter.setStretchFactor(0, 3)
        self._splitter.setStretchFactor(1, 1)
        self._splitter.setSizes([860, 352])

        self.state.active_project_changed.connect(lambda _p: self.refresh())
        self.state.active_project_changed.connect(lambda _p: self._update_monitor())
        self.state.managed_changed.connect(self._update_monitor)
        self.state.staging_changed.connect(lambda _r, _b: self._rebuild_attached_chips())
        self.state.annotate_image_requested.connect(self.load_image_for_annotation)

        self._update_empty_visibility()
        self._polling = False
        self._inbox_timer = QTimer(self)
        self._inbox_timer.setInterval(3500)
        self._inbox_timer.timeout.connect(self._poll_inbox)
        self._inbox_timer.start()

    def _poll_inbox(self):
        proj = self.state.active_project
        if not self.isVisible() or not proj or self._busy or self._polling:
            return
        self._polling = True
        seq = self._load_seq
        def received(data):
            if seq == self._load_seq and self.state.active_project == proj and data != self._data:
                self._render_state(data)
        run_async(workbench_service.get_workbench_state, proj, self.state.allowlist,
                  on_success=received, on_error=lambda exc: self.state.notify(str(exc), "error"),
                  on_finally=lambda: setattr(self, "_polling", False), owner=self)

    def _build_stage_panel(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("panel", "true")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 11, 12, 10)
        lay.setSpacing(8)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(get_icon("workbench", COLORS["accent"], 16).pixmap(16, 16))
        hdr.addWidget(icon_lbl)
        title = QLabel("截图标注")
        title.setStyleSheet(f"font-size: 16px; font-weight: 600; color: {COLORS['text']};")
        hdr.addWidget(title)
        self._shot_name_pill = _make_pill("未选择", "muted")
        self._shot_name_pill.setMaximumWidth(190)
        self._shot_name_pill.setMinimumWidth(45)
        hdr.addWidget(self._shot_name_pill)
        hdr.addStretch(1)
        self._show_strip = QPushButton("缩略图")
        self._show_strip.setToolTip("展开或收起截图列表")
        self._show_strip.setProperty("chip", "true")
        self._show_strip.setCheckable(True)
        hdr.addWidget(self._show_strip)
        btn_import = QPushButton("导入截图")
        btn_import.setIcon(get_icon("upload", COLORS["accent_text"], 14))
        btn_import.clicked.connect(self._import_screenshot_dialog)
        btn_open = QPushButton("工程目录")
        btn_open.setIcon(get_icon("folder", COLORS["muted"], 14))
        btn_open.clicked.connect(self._open_project_dir)
        hdr.addWidget(btn_import)
        hdr.addWidget(btn_open)
        lay.addLayout(hdr)

        # Iconed studio annotator toolbar
        tb_frame = AnnotationTools()
        tb_frame.setObjectName("AnnotToolbar")
        tb_frame.setStyleSheet(
            f"QFrame#AnnotToolbar {{ background: {COLORS['control']}; border: 1px solid {COLORS['edge']}; border-radius: 7px; }}"
        )
        tb = QHBoxLayout(tb_frame)
        tb.setContentsMargins(8, 5, 8, 5)
        tb.setSpacing(5)
        for tid, label, iname in (("rect", "方框", "rect"), ("circle", "圆圈", "circle"), ("pan", "平移", "pan")):
            b = QPushButton(label)
            b.setIcon(get_icon(iname, COLORS["text"], 13))
            b.setAccessibleName(b.text())
            b.setToolTip(b.text())
            b.setIconSize(QSize(13, 13))
            b.setCheckable(True)
            b.setChecked(tid == "rect")
            b.setFixedHeight(27)
            b.setProperty("compact", "true")
            b.clicked.connect(lambda _chk, t=tid: self._select_tool(t))
            self._tool_buttons[tid] = b
            tb.addWidget(b)

        sep1 = QFrame()
        sep1.setFrameShape(QFrame.Shape.VLine)
        sep1.setStyleSheet(f"color: {COLORS['line']};")
        tb.addWidget(sep1)

        for col in ANNOTATION_COLORS:
            cb = QPushButton()
            cb.setFixedSize(22, 22)
            cb.setToolTip(f"标注颜色 {col}")
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.clicked.connect(lambda _chk, c=col: self._select_color(c))
            self._color_buttons[col] = cb
            tb.addWidget(cb)
        self._style_color_buttons(ANNOTATION_COLORS[0])

        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.VLine)
        sep2.setStyleSheet(f"color: {COLORS['line']};")
        tb.addWidget(sep2)

        for text, iname, slot in (
            ("撤销", "undo", self._undo),
            ("重做", "redo", self._redo),
            ("清空", "trash", self._clear_ann),
        ):
            b = QPushButton(text)
            b.setIcon(get_icon(iname, COLORS["muted"], 13))
            b.setAccessibleName(b.text())
            b.setToolTip(b.text())
            b.setIconSize(QSize(13, 13))
            b.setFixedHeight(27)
            b.setProperty("compact", "true")
            b.clicked.connect(slot)
            tb.addWidget(b)

        tb.addStretch(1)
        for text, slot in (("−", self._zoom_out), ("适配", self._fit_view), ("+", self._zoom_in)):
            b = QPushButton(text)
            b.setFixedHeight(27)
            b.setProperty("compact", "true")
            b.clicked.connect(slot)
            tb.addWidget(b)
        lay.addWidget(tb_frame)

        # Native QPainter annotator
        self.annotator = ScreenshotAnnotatorWidget()
        # Let short windows fit the canvas above the filmstrip without overlap.
        self.annotator.setMinimumHeight(92)
        self.annotator.annotations_changed.connect(self._on_annotations_changed)
        self.annotator.image_dropped.connect(self._import_dropped_image)
        lay.addWidget(self.annotator, 1)

        # Filmstrip
        self._filmstrip = strip_scroll = QScrollArea()
        strip_scroll.setWidgetResizable(True)
        strip_scroll.setFixedHeight(68)
        strip_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        strip_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        strip_scroll.setFrameShape(QFrame.Shape.NoFrame)
        strip_host = QWidget()
        self._strip_lay = QHBoxLayout(strip_host)
        self._strip_lay.setContentsMargins(2, 4, 2, 4)
        self._strip_lay.setSpacing(7)
        self._strip_lay.addStretch(1)
        strip_scroll.setWidget(strip_host)
        lay.addWidget(strip_scroll)
        self._show_strip.toggled.connect(strip_scroll.setVisible)
        self._show_strip.setChecked(True)
        self._small_stage = False
        return panel

    def resizeEvent(self, event):
        super().resizeEvent(event)
        small = event.size().height() < 580
        if small != self._small_stage:
            self._small_stage = small
            self._show_strip.setChecked(not small)

    def _build_composer_panel(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("panel", "true")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(7)

        meta = QHBoxLayout()
        meta.setSpacing(8)
        title = QLabel("改模需求")
        title.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {COLORS['text']};")
        meta.addWidget(title)

        meta.addWidget(QLabel("适配方式"))
        self._fit_combo = QComboBox()
        for m in workbench_service.FIT_MODES:
            self._fit_combo.addItem(m["label"], m["id"])
        meta.addWidget(self._fit_combo)

        meta.addWidget(QLabel("客户端"))
        self._host_combo = QComboBox()
        for key, name in [("codex", "Codex"), ("dsh", "DSH"), ("antigravity", "Antigravity")]:
            if not self.state.editions or key in self.state.editions:
                self._host_combo.addItem(name, key)
        self._host_combo.activated.connect(self._choose_host)
        meta.addWidget(self._host_combo)

        meta.addStretch(1)
        self._ann_count_lbl = QLabel("")
        self._ann_count_lbl.setStyleSheet(f"color: {COLORS['accent_text']}; font-size: 12px; font-weight: 600;")
        meta.addWidget(self._ann_count_lbl)
        lay.addLayout(meta)

        self._attached_host = QWidget()
        self._attached_lay = QHBoxLayout(self._attached_host)
        self._attached_lay.setContentsMargins(0, 0, 0, 0)
        self._attached_lay.setSpacing(5)
        self._attached_scroll = QScrollArea()
        self._attached_scroll.setFrameShape(QFrame.NoFrame)
        self._attached_scroll.setWidgetResizable(True)
        self._attached_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._attached_scroll.setWidget(self._attached_host)
        lay.addWidget(self._attached_scroll)
        self._rebuild_attached_chips()

        row = QHBoxLayout()
        row.setSpacing(10)
        self._msg_edit = QPlainTextEdit()
        self._msg_edit.setPlaceholderText("描述需要调整的部位，例如抬手时右袖穿模…")
        self._msg_edit.setMinimumHeight(64)
        self._msg_edit.setMaximumHeight(96)
        row.addWidget(self._msg_edit, 1)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(6)
        self._btn_send = QPushButton("保存并复制需求")
        self._btn_send.setIcon(get_icon("sparkles", COLORS["on_fill"], 14))
        self._btn_send.setProperty("variant", "primary")
        self._btn_send.setMinimumWidth(144)
        self._btn_send.setMinimumHeight(38)
        self._btn_send.clicked.connect(self._send_feedback)
        self._btn_copy = QPushButton("复制交接文本")
        self._btn_copy.setIcon(get_icon("copy", COLORS["muted"], 13))
        self._btn_copy.setMinimumWidth(144)
        self._btn_copy.clicked.connect(self._copy_latest_handoff)
        btn_col.addWidget(self._btn_send, 1)
        btn_col.addWidget(self._btn_copy, 0)
        row.addLayout(btn_col)
        lay.addLayout(row)
        return panel

    def _build_lease_panel(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("panel", "true")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(12)

        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(get_icon("shield", COLORS["accent"], 14).pixmap(14, 14))
        top.addWidget(ic)
        title = QLabel("Unity 操作权")
        title.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {COLORS['text']}; border: none; background: transparent;")
        top.addWidget(title)
        top.addStretch(1)
        studio_button = QPushButton("自动装配")
        studio_button.setToolTip("选择本体与衣装、生成菜单、修穿模、查看验收或继续断点")
        studio_button.clicked.connect(lambda: show_studio(self, self.state.active_project))
        top.addWidget(studio_button)
        self._lease_pill = _make_pill("空闲 · 等待任务", "muted")
        top.addWidget(self._lease_pill)
        lay.addLayout(top)

        self._lease_detail = QLabel("无活跃 AI 写入会话")
        self._lease_detail.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px; border: none; background: transparent;")
        self._lease_detail.setWordWrap(True)
        lay.addWidget(self._lease_detail)

        self._monitor = QWidget()
        row = QHBoxLayout(self._monitor)
        row.setContentsMargins(0, 0, 0, 0)
        self._run_status = QLabel()
        self._run_status.setTextFormat(Qt.PlainText)
        self._run_status.setWordWrap(True)
        self._run_status.setMinimumWidth(1)
        self._run_detail = QPushButton("记录")
        self._run_detail.setProperty("compact", "true")
        self._run_detail.clicked.connect(self._show_run)
        self._stop_run = QPushButton("停止")
        self._stop_run.setProperty("compact", "true")
        self._stop_run.clicked.connect(self._cancel_run)
        row.addWidget(self._run_status, 1)
        row.addWidget(self._run_detail)
        row.addWidget(self._stop_run)
        lay.addWidget(self._monitor)
        self._update_monitor()

        btns = QHBoxLayout()
        btns.setSpacing(6)
        b_take = QPushButton("我来操作")
        b_take.setIcon(get_icon("lock", COLORS["accent_text"], 12))
        b_take.setProperty("compact", "true")
        b_take.clicked.connect(lambda: self._set_lease("takeover", "已申请接管，等待当前写入结束"))
        b_ret = QPushButton("交回 AI")
        b_ret.setIcon(get_icon("unlock", COLORS["ok"], 12))
        b_ret.setProperty("compact", "true")
        b_ret.clicked.connect(lambda: self._set_lease("return_ai", "已交回 AI 操作"))
        b_force = QPushButton("立即接管")
        b_force.setProperty("variant", "danger")
        b_force.setProperty("compact", "true")
        b_force.clicked.connect(self._confirm_force_release)
        btns.addWidget(b_take)
        btns.addWidget(b_ret)
        btns.addWidget(b_force)
        lay.addLayout(btns)
        return panel

    def _update_monitor(self):
        job = self.state.managed()
        if hasattr(self, "_resume"):
            self._resume.setEnabled(not job or not job.running)
        self._monitor.setVisible(bool(job))
        if not job:
            return
        seconds = int(time.monotonic() - job.started)
        tag = f"托管中 {seconds//60:02}:{seconds%60:02}" if job.running else "托管结束"
        if job.pending:
            left = max(0, int(next(iter(job.pending.values()))[2] - time.monotonic()))
            text = f"等待授权 · {left} 秒后跳过"
        else:
            text = job.status[:25]
        self._run_status.setText(f"{tag} · {job.fid[:7]}\n{text}")
        self._run_status.setToolTip(job.status)
        self._run_detail.setText("审阅" if job.pending else "记录")
        self._stop_run.setVisible(job.running)

    def _cancel_run(self):
        job = self.state.managed()
        if job:
            job.stop()

    def _show_run(self):
        job = self.state.managed()
        if not job:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Antigravity · {job.project.name} · {job.fid[:7]}")
        dialog.resize(650, 470)
        layout = QVBoxLayout(dialog)
        label = QLabel()
        label.setTextFormat(Qt.PlainText)
        layout.addWidget(label)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        layout.addWidget(view)
        row = QHBoxLayout()
        layout.addLayout(row)
        row.addStretch(1)
        decline, allow, close = QPushButton("跳过本次"), QPushButton("仅允许这一次"), QPushButton("关闭")
        for button in (decline, allow, close):
            button.setAutoDefault(False)
            row.addWidget(button)
        close.clicked.connect(dialog.accept)
        close.setDefault(True)
        # Pin the review to one request, even if more arrive while the dialog is open.
        num = next(iter(job.pending), None)
        def render():
            pending = job.pending.get(num)
            for button in (decline, allow):
                button.setVisible(bool(pending))
            if pending:
                call, options, deadline = pending
                allow.setEnabled(bool(policy.option(options, "allow_once")))
                label.setText(f"核对具体操作后再授权 · {max(0, int(deadline - time.monotonic()))} 秒后跳过")
                details = policy.permission_detail(call)
            else:
                label.setText(f"本次允许 {job.allowed} 项 · 跳过 {job.skipped} 项 · 运行详情仅在本轮显示，原会话可从收件箱恢复")
                details = "\n".join(job.log) + "\n\n" + job.answer
            if details != view.toPlainText():
                view.setPlainText(details)
        def respond(ok):
            job.decide(num, ok)
            dialog.accept()
        allow.clicked.connect(lambda: respond(True))
        decline.clicked.connect(lambda: respond(False))
        render()
        job.changed.connect(render)
        try:
            dialog.exec()
        finally:
            job.changed.disconnect(render)
            dialog.deleteLater()

    @staticmethod
    def _task_label(row):
        files = row.get("selected_resources") or []
        body = next((f.get("name") for f in files if f.get("category") == "素体"), None)
        label = Path(body).stem if body else row["message"].strip().split("\n")[0]
        return label[:18] + (f" · {len(files)} 份素材" if files else "")

    def _pick_task(self):
        choices = policy.continuation_targets(self._data.get("feedback", []))
        if not choices:
            self.state.notify("当前工程没有可继续的任务，请核对收件箱。", "warn")
            return None
        if len(choices) == 1:
            return choices[0]
        labels = [f"{self._task_label(r)} · {_fmt_time(r['created_at'])} · {r['id'][:7]}" for r in choices]
        label, ok = QInputDialog.getItem(self, "继续改模", "选择要恢复的原任务", labels, 0, False)
        return choices[labels.index(label)] if ok else None

    def _continue_task(self):
        target = self._pick_task()
        if target:
            return self._start_run(target)

    def _start_run(self, entry):
        project = self.state.active_project
        if not project:
            return
        if self.state.managed(project) and self.state.managed(project).running:
            self._show_run()
            return
        box = QMessageBox(self)
        box.setWindowTitle("继续改模")
        box.setTextFormat(Qt.PlainText)
        box.setText(f"{self._task_label(entry)} · {entry['id'][:7]}\n{Path(project).name}")
        restoring = entry.get("has_session")
        dual = team.enabled(entry)
        message = ("将加载原会话并核对进度。" if restoring else "尚无可恢复的会话，将用原需求启动新会话。")
        box.setInformativeText(message + "如 Unity 已关闭，会自动打开该工程。\n"
            "请确保旧窗口已停止。发送后将使用 Antigravity 额度并允许工程内编辑，其他授权 90 秒后跳过。")
        if dual:
            box.setInformativeText("Neon 指挥 Helium XHigh。将核对原工单、素材和已有产物，未完成的模型请求会使用 Antigravity 额度。仅在本地工作副本执行，不上传。")
        go = box.addButton(("从断点继续" if dual else "恢复原会话") if restoring else "启动并发送", QMessageBox.AcceptRole)
        fit = QCheckBox("自动匹配并导入本地 MochiFitter、Profile 和匹配衣装")
        if not dual and policy.mochi.routes(entry)[1]:
            fit.setChecked(bool((entry.get("assembly") or {}).get("fitting")))
            box.setCheckBox(fit)
            box.setDetailedText("仅在本工程使用已核验的本地转换器。允许 AI 选择本单衣装执行官方转换、查询状态、截取场景及回写进度。保留原件，不自动升级。")
        fresh = box.addButton("改用新会话", QMessageBox.ActionRole) if restoring and not dual else None
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is not go and (not fresh or box.clickedButton() is not fresh):
            return
        try:
            self.state.start_managed(project, entry, fresh=box.clickedButton() is fresh, auto_fit=fit.isChecked())
            return True
        except (ValueError, OSError) as exc:
            self.state.notify(str(exc), "warn")

    def _build_finish_check_panel(self) -> QFrame:
        card = QFrame()
        card.setObjectName("FinishCheckCard")
        card.setStyleSheet(
            f"QFrame#FinishCheckCard {{ background: {COLORS['panel']}; border: 1px solid {COLORS['edge']}; "
            f"border-top: 2px solid {COLORS['ok']}; border-radius: 9px; }}"
        )
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(4)
        top = QHBoxLayout()
        ic = QLabel()
        ic.setPixmap(get_icon("check", COLORS["ok"], 14).pixmap(14, 14))
        top.addWidget(ic)
        t = QLabel("Finish Check 验收摘要")
        t.setStyleSheet(f"font-weight: 700; font-size: 12px; color: {COLORS['text']}; border: none; background: transparent;")
        top.addWidget(t)
        top.addStretch(1)
        self._fc_pill = _make_pill("—", "muted")
        top.addWidget(self._fc_pill)
        lay.addLayout(top)
        self._fc_meta = QLabel("")
        self._fc_meta.setWordWrap(True)
        self._fc_meta.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px; border: none; background: transparent;")
        lay.addWidget(self._fc_meta)
        return card

    def _build_inbox_panel(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("panel", "true")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(7)

        hdr = QHBoxLayout()
        title = QLabel("反馈收件箱")
        title.setStyleSheet(f"font-size: 13px; font-weight: 700; color: {COLORS['text']};")
        hdr.addWidget(title)
        self._fb_count_pill = _make_pill("0", "muted")
        hdr.addWidget(self._fb_count_pill)
        hdr.addStretch(1)
        self._btn_export = QPushButton("导出 ZIP")
        self._btn_export.setIcon(get_icon("download", COLORS["muted"], 12))
        self._btn_export.setProperty("compact", "true")
        self._btn_export.setEnabled(False)
        self._btn_export.clicked.connect(self._export_zip)
        hdr.addWidget(self._btn_export)
        lay.addLayout(hdr)
        self._resume = QPushButton()
        self._resume.setProperty("variant", "primary")
        self._resume.setMinimumHeight(34)
        self._resume.clicked.connect(self._continue_task)
        self._resume.hide()
        lay.addWidget(self._resume)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._inbox_host = QWidget()
        self._inbox_lay = QVBoxLayout(self._inbox_host)
        self._inbox_lay.setContentsMargins(0, 0, 4, 0)
        self._inbox_lay.setSpacing(8)
        self._inbox_lay.addStretch(1)
        scroll.setWidget(self._inbox_host)
        lay.addWidget(scroll, 1)
        return panel

    # --- Tool helpers ---
    def _set_shot_title(self, shot):
        name = str(shot.get("name") or "截图")
        self._shot_name_pill.setToolTip(name)
        self._shot_name_pill.setText(self._shot_name_pill.fontMetrics().elidedText(name, Qt.ElideMiddle, 160))

    def _select_tool(self, tool: str) -> None:
        self.annotator.set_tool(tool)
        for tid, btn in self._tool_buttons.items():
            btn.setChecked(tid == tool)

    def _select_color(self, color: str) -> None:
        self.annotator.set_color(color)
        self._style_color_buttons(color)

    def _style_color_buttons(self, active: str) -> None:
        for col, btn in self._color_buttons.items():
            if col == active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {col}; border: 2px solid #f2f5f9; border-radius: 11px; "
                    f"padding: 0px; margin: 0px; min-width: 0px; min-height: 0px; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {col}; border: 2px solid {COLORS['control']}; border-radius: 11px; "
                    f"padding: 0px; margin: 0px; min-width: 0px; min-height: 0px; }}"
                    f"QPushButton:hover {{ border: 2px solid #a8b3c5; }}"
                )

    def _undo(self) -> None:
        self.annotator.undo()

    def _redo(self) -> None:
        self.annotator.redo()

    def _clear_ann(self) -> None:
        self.annotator.clear_annotations()

    def _zoom_in(self) -> None:
        self.annotator.zoom_in()

    def _zoom_out(self) -> None:
        self.annotator.zoom_out()

    def _fit_view(self) -> None:
        self.annotator.fit_view()

    def _on_annotations_changed(self, _norm, _pix) -> None:
        cnt = self.annotator.annotation_count()
        self._ann_count_lbl.setText(f"已标注 {cnt} 处缺陷区域" if cnt > 0 else "")

    def _update_empty_visibility(self) -> None:
        has_proj = bool(self.state.active_project)
        self._empty_panel.setVisible(not has_proj)
        self._splitter.setVisible(has_proj)

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _rebuild_attached_chips(self) -> None:
        self._clear_layout(self._attached_lay)
        res = self.state.staged_resources
        refs = self.state.staged_booth_refs
        self._attached_scroll.setFixedHeight(38 if res or refs else 18)
        if not res and not refs:
            hint = QLabel("可从素材库、BOOTH 日报或搜衣页添加参考")
            hint.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px;")
            self._attached_lay.addWidget(hint)
            self._attached_lay.addStretch(1)
            return

        for items, prefix, toggle, bg in (
            (res, "素材", self.state.toggle_staged_resource, COLORS["raised"]),
            (refs, "BOOTH", self.state.toggle_staged_booth_ref, COLORS["accent_bg"]),
        ):
            for item in items:
                chip = QFrame()
                chip.setObjectName("AttachedChip")
                chip.setStyleSheet(f"QFrame#AttachedChip {{background:{bg};border:1px solid {COLORS['line']};border-radius:10px;}}")
                cl = QHBoxLayout(chip)
                cl.setContentsMargins(8, 2, 5, 2)
                cl.setSpacing(5)
                name = f"{prefix} · {item.get('name', '')}"
                label = QLabel()
                label.setTextFormat(Qt.PlainText)
                label.setText(label.fontMetrics().elidedText(name, Qt.ElideRight, 280))
                label.setToolTip(name)
                cl.addWidget(label)
                rm = QPushButton("×")
                rm.setAccessibleName("移除 " + name)
                rm.setFixedSize(18, 18)
                rm.setStyleSheet("border:none;background:transparent;padding:0;min-height:0;")
                rm.clicked.connect(lambda _, value=item, action=toggle: action(value))
                cl.addWidget(rm)
                self._attached_lay.addWidget(chip)
        self._attached_lay.addStretch(1)

    def _render_state(self, data: dict) -> None:
        self._data = data or {}
        lease = self._data.get("lease") or {}
        owner = lease.get("owner")
        if owner == "user" or lease.get("user_editing"):
            self._lease_pill.setText("等待写入结束" if lease.get("consumer_busy") else "你正在操作")
            self._lease_pill.setProperty("pill", "accent")
        elif owner == "ai" or lease.get("consumer_active"):
            if lease.get("consumer_busy"):
                self._lease_pill.setText("AI 写入中")
                self._lease_pill.setProperty("pill", "warn")
            else:
                self._lease_pill.setText("AI 已持有租约")
                self._lease_pill.setProperty("pill", "ok")
        else:
            self._lease_pill.setText("空闲 · 等待任务")
            self._lease_pill.setProperty("pill", "muted")
        _repolish(self._lease_pill)

        sess = lease.get("consumer_session")
        exp = _fmt_time(lease.get("expires_at"))
        detail = f"会话: {str(sess)[:16]}" if sess else "无活跃 AI 写入会话"
        if exp and lease.get("consumer_active"):
            detail += f" · 过期 {exp}"
        self._lease_detail.setText(detail)

        fc = self._data.get("finish_check")
        if isinstance(fc, dict):
            self._fc_card.show()
            passed = bool(fc.get("passed"))
            accent_c = COLORS["ok"] if passed else COLORS["error"]
            self._fc_card.setStyleSheet(
                f"QFrame#FinishCheckCard {{ background: {COLORS['panel']}; border: 1px solid {COLORS['edge']}; "
                f"border-top: 2px solid {accent_c}; border-radius: 9px; }}"
            )
            self._fc_pill.setText("已通过" if passed else "有待处理")
            self._fc_pill.setProperty("pill", "ok" if passed else "error")
            _repolish(self._fc_pill)
            errs = len(fc.get("errors") or [])
            warns = len(fc.get("warnings") or [])
            cand = fc.get("candidate_prefab") or "未记录"
            self._fc_meta.setText(f"候选: {cand}\n错误 {errs} · 警告 {warns} · {_fmt_time(fc.get('checked_at'))}")
        else:
            self._fc_card.hide()

        shots = self._data.get("screenshots") or []
        if self._pending_shot_path:
            match = next((s for s in shots if s.get("path") == self._pending_shot_path), None)
            self._selected_shot = match or (shots[0] if shots else None)
            self._pending_shot_path = None
        elif self._selected_shot is None or not any(s.get("id") == self._selected_shot.get("id") for s in shots):
            self._selected_shot = shots[0] if shots else None

        self._rebuild_filmstrip(shots)
        if self._selected_shot:
            self._set_shot_title(self._selected_shot)
            if self.annotator.image_path() != self._selected_shot.get("path"):
                self.annotator.set_image(self._selected_shot.get("path"))
        else:
            self._shot_name_pill.setText("未选择")
            self.annotator.set_image(None)

        fb = self._data.get("feedback") or []
        if fb and not self._expanded_ids:
            self._expanded_ids.add(str(fb[0].get("id") or ""))
        self._fb_count_pill.setText(str(len(fb)))
        self._fb_count_pill.setProperty("pill", "accent" if fb else "muted")
        _repolish(self._fb_count_pill)
        self._btn_export.setEnabled(bool(fb))
        self._rebuild_inbox(fb)

    def _rebuild_filmstrip(self, shots: list[dict]) -> None:
        self._clear_layout(self._strip_lay)
        if not shots:
            lbl = QLabel("暂无截图记录，点击「导入截图」或直接将图片拖入上方画布。")
            lbl.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px;")
            self._strip_lay.addWidget(lbl)
            self._strip_lay.addStretch(1)
            return

        sel_id = self._selected_shot.get("id") if self._selected_shot else None
        for shot in shots:
            btn = QPushButton()
            btn.setFixedSize(86, 50)
            btn.setToolTip(f"{shot.get('name', '')} ({KIND_LABELS.get(shot.get('kind', ''), shot.get('kind', ''))})")
            active = shot.get("id") == sel_id
            border = f"2px solid {COLORS['accent']}" if active else f"1px solid {COLORS['line']}"
            btn.setStyleSheet(
                f"QPushButton {{ background: #0d1015; border: {border}; border-radius: 7px; padding: 2px; }}"
                f"QPushButton:hover {{ border-color: {COLORS['accent']}; }}"
            )
            pm = QPixmap(str(shot.get("path") or ""))
            if not pm.isNull():
                scaled = pm.scaled(78, 42, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                btn.setIcon(scaled)
                btn.setIconSize(scaled.size())
            else:
                btn.setText(KIND_LABELS.get(shot.get("kind", ""), "截图"))
            btn.clicked.connect(lambda _c, s=shot: self._select_shot(s))
            self._strip_lay.addWidget(btn)
        self._strip_lay.addStretch(1)

    def _select_shot(self, shot: dict) -> None:
        self._selected_shot = shot
        self._set_shot_title(shot)
        self.annotator.set_image(shot.get("path"))
        self._rebuild_filmstrip(self._data.get("screenshots") or [])

    def _rebuild_inbox(self, items: list[dict]) -> None:
        self._clear_layout(self._inbox_lay)
        choices = policy.continuation_targets(items)
        self._resume.setVisible(bool(choices) and "antigravity" in self.state.editions)
        if choices:
            self._resume.setText(f"继续 {self._task_label(choices[0])}" if len(choices) == 1
                                 else f"选择要继续的任务（{len(choices)}）")
            self._update_monitor()
        if not items:
            lbl = QLabel("收件箱为空\n在左侧圈选问题并填写修改说明后发送。")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setWordWrap(True)
            lbl.setStyleSheet(f"color: {COLORS['faint']}; padding: 28px 10px;")
            self._inbox_lay.addWidget(lbl)
            self._inbox_lay.addStretch(1)
            return

        for f in sorted(items, key=lambda r: not (r.get("has_session") and policy.resumable(r))):
            fid = str(f.get("id") or "")
            st_lbl, st_kind = STATUS_META.get(str(f.get("status") or ""), (str(f.get("status") or "未记录"), "muted"))
            if f.get("status") == "waiting_antigravity":
                if policy.continuation_note(f):
                    st_lbl, st_kind = "历史指令 · 请用顶部继续", "muted"
                elif f.get("has_session"):
                    st_lbl, st_kind = "已关联原会话", "accent"
            stripe = COLORS["ok"] if st_kind == "ok" else (COLORS["warn"] if st_kind == "warn" else (COLORS["accent"] if st_kind == "accent" else COLORS["line_strong"]))

            card = QFrame()
            card.setObjectName("FeedbackCard")
            card.setStyleSheet(
                f"QFrame#FeedbackCard {{ background: {COLORS['raised']}; border: 1px solid {COLORS['line']}; "
                f"border-left: 3px solid {stripe}; border-radius: 8px; }}"
            )
            cl = QVBoxLayout(card)
            cl.setContentsMargins(11, 9, 11, 9)
            cl.setSpacing(6)

            top = QHBoxLayout()
            top.addWidget(_make_pill(st_lbl, st_kind))
            top.addStretch(1)
            ts = QLabel(_fmt_time(f.get("created_at")))
            ts.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px; border: none; background: transparent;")
            top.addWidget(ts)
            cl.addLayout(top)

            expanded = fid in self._expanded_ids
            text = str(f.get("message") or "(无文字描述)")
            fitting = (f.get("assembly") or {}).get("fitting")
            short = (f.get("host") == "antigravity" or bool(fitting)) and (len(text) > 72 or "\n" in text)
            msg = QLabel(text.splitlines()[0][:65] + "…" if short and not expanded else text)
            msg.setTextFormat(Qt.PlainText)
            msg.setWordWrap(True)
            msg.setStyleSheet(f"color: {COLORS['text']}; font-size: 13px; border: none; background: transparent;")
            cl.addWidget(msg)
            if policy.continuation_note(f) and f.get("status") == "waiting_antigravity":
                self._inbox_lay.addWidget(card)
                continue

            if f.get("stale_relative_to_current"):
                cl.addWidget(_make_pill("相对当前候选已过期", "warn"))

            img_path = f.get("image")
            if img_path and Path(str(img_path)).is_file():
                thumb_btn = QPushButton()
                pm = QPixmap(str(img_path))
                if not pm.isNull():
                    scaled = pm.scaled(280, 108, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                    thumb_btn.setIcon(scaled)
                    thumb_btn.setIconSize(scaled.size())
                    thumb_btn.setFixedHeight(min(116, scaled.height() + 8))
                    thumb_btn.setStyleSheet(
                        f"QPushButton {{ background: #0d1015; border: 1px solid {COLORS['line']}; border-radius: 6px; padding: 3px; }}"
                        f"QPushButton:hover {{ border-color: {COLORS['accent']}; }}"
                    )
                    thumb_btn.clicked.connect(lambda _c, p=str(img_path): _ImageDialog("反馈附图预览", p, self).exec())
                    cl.addWidget(thumb_btn)

            meta_parts: list[str] = []
            assets = f.get("selected_resources") or []
            if f.get("host") == "antigravity":
                body = next((r.get("name") for r in assets if r.get("category") == "素体"), "")
                meta_parts.append(f"{Path(body).stem[:20]} · {len(assets)} 份素材" if body else
                                  f"{len(assets)} 份素材" if assets else "补充需求")
                meta_parts.append(fid[:7])
            elif f.get("host"):
                meta_parts.append(f"宿主: {f['host']}")
            if f.get("fit_mode") and (f.get("host") != "antigravity" or expanded):
                raw_fm = str(f["fit_mode"])
                meta_parts.append(f"适配: {FIT_MODE_LABELS.get(raw_fm, raw_fm)}")
            pr = f.get("pixel_rect")
            if isinstance(pr, dict):
                w = pr.get("w", pr.get("width", 0))
                h = pr.get("h", pr.get("height", 0))
                meta_parts.append(f"框: {pr.get('x', 0)},{pr.get('y', 0)} {w}×{h}")
            if meta_parts:
                ml = QLabel(" · ".join(meta_parts))
                ml.setTextFormat(Qt.PlainText)
                ml.setWordWrap(True)
                ml.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px; border: none; background: transparent;")
                cl.addWidget(ml)

            if fitting:
                receipt = f.get("fit_receipt") or {}
                steps = fitting.get("steps", [])
                lines = [f"适配方案 · {fitting.get('target', '待确认')}    同款换版 {sum(bool(s.get('switched')) for s in steps)} 件"]
                if expanded:
                    for step in steps:
                        title = step["original"]
                        if step["switched"]:
                            title += " → " + step["selected"]
                        item = step["item"]
                        result = receipt.get("items", {}).get(item, {})
                        state = result.get("phase") or ("已导入 · 待转换" if item in receipt.get("prepared", [])
                                                       else step["reason"])
                        lines.append(f"【{step['mode']}】{title}\n{state}")
                    lines.extend(fitting.get("notes", []))
                    lines.extend(receipt.get("notes", []))
                detail = QLabel("\n".join(lines))
                detail.setTextFormat(Qt.PlainText)
                detail.setWordWrap(True)
                detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
                cl.addWidget(detail)
                if expanded and team.enabled(f):
                    latest = studio.last(self.state.active_project)
                    if latest.get("job", {}).get("origin") == fid:
                        report = Path(latest["report"])/"summary.html"
                        if report.is_file():
                            preview = QPushButton("查看候选与验收图")
                            preview.clicked.connect(lambda _=False, file=report: QDesktopServices.openUrl(QUrl.fromLocalFile(str(file))))
                            cl.addWidget(preview)
                elif expanded and any(v.get("preview") for v in receipt.get("items", {}).values()):
                    assemble = QPushButton("用试穿结果装配")
                    assemble.clicked.connect(lambda checked=False, row=f, project=self.state.active_project:
                                             show_studio(self, project, row))
                    cl.addWidget(assemble)
            if expanded and f.get("reply"):
                rl = QLabel(str(f["reply"]))
                rl.setTextFormat(Qt.PlainText)
                rl.setWordWrap(True)
                rl.setStyleSheet(
                    f"background: {COLORS['control']}; border-left: 2px solid {COLORS['ok']}; "
                    f"padding: 7px 9px; border-radius: 5px; color: {COLORS['text']}; font-size: 12px;"
                )
                cl.addWidget(rl)
            if expanded and f.get("notice"):
                nl = QLabel(str(f["notice"]))
                nl.setTextFormat(Qt.PlainText)
                nl.setWordWrap(True)
                nl.setStyleSheet(f"color: {COLORS['faint']}; font-size: 12px; border: none; background: transparent;")
                cl.addWidget(nl)

            act = QHBoxLayout()
            act.addStretch(1)
            if policy.resumable(f) and "antigravity" in self.state.editions:
                manage = QPushButton(("从断点继续" if team.enabled(f) else "恢复会话") if f.get("has_session") else "托管运行")
                manage.setProperty("compact", "true")
                manage.clicked.connect(lambda _c, entry=f: self._start_run(entry))
                act.addWidget(manage)
            if short or fitting or f.get("reply") or f.get("notice"):
                btn_tog = QPushButton("收起详情" if expanded else "展开详情" if short else "展开回复")
                btn_tog.setProperty("variant", "ghost")
                btn_tog.setProperty("compact", "true")
                btn_tog.setFixedHeight(25)
                btn_tog.clicked.connect(lambda _c, i=fid: self._toggle_expand(i))
                act.addWidget(btn_tog)
            btn_copy = QPushButton("复制交接")
            btn_copy.setIcon(get_icon("copy", COLORS["muted"], 11))
            btn_copy.setProperty("compact", "true")
            btn_copy.setFixedHeight(25)
            btn_copy.clicked.connect(lambda _c, i=fid: self._copy_handoff(i))
            act.addWidget(btn_copy)
            cl.addLayout(act)

            self._inbox_lay.addWidget(card)
        self._inbox_lay.addStretch(1)

    def _toggle_expand(self, fid: str) -> None:
        if fid in self._expanded_ids:
            self._expanded_ids.discard(fid)
        else:
            self._expanded_ids.add(fid)
        self._rebuild_inbox(self._data.get("feedback") or [])

    # --- Actions ---
    def _choose_host(self, index):
        if self.state.active_project:
            self.state.set_project_host(self.state.active_project, self._host_combo.itemData(index))

    def _pick_project(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择 Unity 工程根目录（包含 Assets/ 与 ProjectSettings/）")
        if not folder:
            return
        try:
            self.state.register_project(folder)
            self.state.set_active_project(folder)
            self.state.navigate_requested.emit("projects")
        except Exception as exc:
            self.state.notify(str(exc), "error")

    def _import_screenshot_dialog(self) -> None:
        if not self.state.active_project:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择截图文件", "", "图片 (*.png *.jpg *.jpeg *.webp)")
        if path:
            self._import_source_path(path)

    def _import_dropped_image(self, path: str) -> None:
        if self.state.active_project:
            self._import_source_path(path)

    def _import_source_path(self, path: str) -> None:
        proj = self.state.active_project
        if not proj:
            self.state.notify("请先选择 Unity 工程", "warn")
            return
        run_async(
            workbench_service.import_screenshot,
            proj,
            self.state.allowlist,
            source_path=path,
            on_success=lambda res: self._on_imported(res),
            on_error=lambda e: self.state.notify(f"导入截图失败：{e}", "error"),
            owner=self,
        )

    def _on_imported(self, res: dict) -> None:
        shot = res.get("screenshot") or {}
        if shot.get("path"):
            self._pending_shot_path = shot["path"]
        self.state.notify(f"已导入截图：{shot.get('name', '')}", "ok")
        self.refresh()

    def load_image_for_annotation(self, path: str) -> None:
        if not path:
            return
        if not self.state.active_project:
            self.state.notify("请先接入一个 Unity 工程后再送去圈选反馈", "warn")
            return
        self._import_source_path(path)

    def _open_project_dir(self) -> None:
        if self.state.active_project:
            self.state.open_local_path(self.state.active_project)

    def _set_lease(self, action: str, ok_msg: str) -> None:
        proj = self.state.active_project
        if not proj:
            return
        if action in ("takeover", "force_release"):
            self._cancel_run()
        run_async(
            workbench_service.set_lease,
            proj,
            action,
            on_success=lambda _r: (self.state.notify(ok_msg, "ok"), self.refresh()),
            on_error=lambda e: self.state.notify(str(e), "error"),
            owner=self,
        )

    def _confirm_force_release(self) -> None:
        reply = QMessageBox.question(
            self,
            "立即接管操作权",
            "请先确认客户端已停止写入 Unity 工程。立即接管会解除占用，未停止的操作可能覆盖手动编辑。确认已经停止？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._set_lease("force_release", "已强制接管并释放租约")

    def _send_feedback(self) -> None:
        proj = self.state.active_project
        if not proj or self._busy:
            return
        msg = self._msg_edit.toPlainText().strip()
        if not msg and not self.state.staged_resources and not self.state.staged_booth_refs:
            self.state.notify("请填写修改需求，或至少附带一个素材/Booth 引用", "warn")
            return

        host = str(self._host_combo.currentData() or "codex")
        fit_mode = str(self._fit_combo.currentData() or "from_request")
        norm_rect, pix_rect = self.annotator.get_primary_rects()
        if (host == "antigravity" and policy.is_continue(msg) and not norm_rect
                and not self.state.staged_resources and not self.state.staged_booth_refs):
            if self._continue_task():
                self._msg_edit.clear()
            return
        shot_path = self._selected_shot.get("path") if self._selected_shot else None
        png_bytes = self.annotator.export_annotated_png_bytes() if (norm_rect and self.annotator.has_image()) else None
        staged_res = list(self.state.staged_resources)
        staged_refs = list(self.state.staged_booth_refs)

        self._busy = True
        self._btn_send.setEnabled(False)

        shot_name = (self._selected_shot or {}).get("name", "draft.png")

        def _do_submit():
            final_shot = shot_path
            if png_bytes:
                frozen = workbench_service.import_screenshot(
                    proj,
                    self.state.allowlist,
                    image_bytes=png_bytes,
                    title=f"annotated-{shot_name}",
                )
                final_shot = (frozen.get("screenshot") or {}).get("path") or shot_path
            return workbench_service.create_feedback(
                proj,
                self.state.allowlist,
                message=msg or "请参考附带的素材/商品引用进行调整。",
                host=host,
                fit_mode=fit_mode,
                screenshot=final_shot,
                rect=norm_rect,
                pixel_rect=pix_rect,
                selected_resources=quick_start.selected_files(staged_res) if host == "antigravity" else staged_res,
                selected_product_references=staged_refs,
            )

        def _on_ok(res: dict) -> None:
            self._msg_edit.clear()
            self.state.clear_staging()
            self.state.notify("反馈已保存并生成交接记录", "ok")
            handoff = res.get("handoff_text")
            if handoff:
                QApplication.clipboard().setText(handoff)
                _TextDialog("需求已复制 · 请粘贴到所选客户端继续", handoff, self).exec()
            self.refresh()

        def _on_done() -> None:
            self._busy = False
            self._btn_send.setEnabled(True)

        run_async(
            _do_submit,
            on_success=_on_ok,
            on_error=lambda e: self.state.notify(f"发送反馈失败：{e}", "error"),
            on_finally=_on_done,
            owner=self,
        )

    def _copy_latest_handoff(self) -> None:
        fb = self._data.get("feedback") or []
        if not fb:
            self.state.notify("暂无可交接的反馈记录", "warn")
            return
        if self._host_combo.currentData() == "antigravity" and policy.continuation_targets(fb):
            task = self._pick_task()
            if task:
                self._copy_handoff(task["id"])
            return
        self._copy_handoff(str(fb[0].get("id") or ""))

    def _copy_handoff(self, fid: str) -> None:
        proj = self.state.active_project
        if not proj or not fid:
            return
        host = str(self._host_combo.currentData() or "codex")
        run_async(
            workbench_service.get_handoff,
            proj,
            fid,
            host,
            on_success=lambda res: (
                QApplication.clipboard().setText(str(res.get("handoff_text") or "")),
                self.state.notify("已复制交接文本到剪贴板", "ok"),
            ),
            on_error=lambda e: self.state.notify(str(e), "error"),
            owner=self,
        )

    def _export_zip(self) -> None:
        proj = self.state.active_project
        if not proj:
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "导出反馈 ZIP",
            "AvatarWorkbench_Feedback.zip",
            "ZIP 压缩包 (*.zip)",
        )
        if not out_path:
            return
        run_async(
            workbench_service.export_feedback_zip,
            proj,
            out_path,
            on_success=lambda res: self.state.notify(f"已导出 {res.get('count', 0)} 条反馈", "ok"),
            on_error=lambda e: self.state.notify(f"导出失败：{e}", "error"),
            owner=self,
        )

    def on_activated(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        self._load_seq += 1
        self._update_empty_visibility()
        proj = self.state.active_project
        if not proj:
            self._data = {}
            return
        host = self.state.active_host()
        idx = self._host_combo.findData(host)
        if idx >= 0:
            self._host_combo.setCurrentIndex(idx)
        seq = self._load_seq
        run_async(
            workbench_service.get_workbench_state,
            proj,
            self.state.allowlist,
            on_success=lambda data: self._render_state(data) if seq == self._load_seq else None,
            on_error=lambda e: self.state.notify(f"读取工作台状态失败：{e}", "error"),
            owner=self,
        )
