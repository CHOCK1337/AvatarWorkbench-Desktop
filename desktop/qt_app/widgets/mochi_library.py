"""Reusable local converter and Profile manager."""
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
                               QHeaderView, QLabel, QPlainTextEdit, QPushButton, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from services import mochi_library as library
from ..icons import get_icon
from ..theme import COLORS
from ..workers import run_async


class MochiLibraryDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Avatar Workbench · MochiFitter 库")
        self.resize(838, 578)
        self.setMinimumSize(620, 414)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.panel = MochiLibraryPanel(self, embedded=True)
        layout.addWidget(self.panel)
        close = QPushButton("完成")
        close.clicked.connect(self.accept)
        self.panel.bottom.addWidget(close)

    def done(self, result):
        if not self.panel.busy:
            super().done(result)


class MochiLibraryPanel(QFrame):
    """The navigation page and quick-start dialog use the same package list."""
    def __init__(self, parent=None, *, embedded=False):
        super().__init__(parent)
        if not embedded:
            self.setProperty("panel", "true")
        self.setAcceptDrops(True)
        self.busy = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        top = QHBoxLayout()
        title = QLabel("MochiFitter")
        title.setProperty("role", "title")
        top.addWidget(title)
        self.count = QLabel()
        self.count.setProperty("pill", "accent")
        top.addWidget(self.count)
        top.addStretch()
        layout.addLayout(top)
        drop = QFrame()
        drop.setObjectName("MochiDrop")
        drop.setStyleSheet("QFrame#MochiDrop {background:#fff7ef; border:1px dashed #cf7766; border-radius:12px;}")
        actions = QHBoxLayout(drop)
        actions.setContentsMargins(14, 10, 14, 10)
        if not embedded:
            icon = QLabel()
            icon.setPixmap(get_icon("upload", COLORS["accent"], 29).pixmap(29, 29))
            actions.addWidget(icon)
        info = QVBoxLayout()
        info.setSpacing(3)
        hint = QLabel("拖入转换器或本体 Profile")
        hint.setProperty("role", "heading")
        info.addWidget(hint)
        help_text = QLabel("支持 .unitypackage 和 ZIP，所有工程共用")
        help_text.setProperty("role", "muted")
        help_text.setWordWrap(True)
        info.addWidget(help_text)
        actions.addLayout(info, 1)
        self.link = QPushButton("关联已扫描的包")
        self.link.setToolTip("从素材库索引一次性关联本机 MochiFitter 包，不复制大文件")
        self.link.clicked.connect(lambda: self._run("正在核对素材库中已有的转换包…", library.link_catalog))
        actions.addWidget(self.link)
        self.add = QPushButton("＋  导入本地包")
        self.add.setProperty("variant", "primary")
        self.add.clicked.connect(self._choose)
        actions.addWidget(self.add)
        layout.addWidget(drop)
        self.copy = QCheckBox("复制到专用目录，移动原文件后仍可使用")
        self.copy.setToolTip("取消勾选后仅关联原文件。ZIP 始终只提取匹配的包。")
        self.copy.setChecked(True)
        layout.addWidget(self.copy)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["本地包", "可作为来源", "可作为目标", "状态"])
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setStyleSheet("QTableWidget {alternate-background-color: #fff9f4;} QTableWidget::item {padding: 4px 8px;}")
        self.table.setWordWrap(True)
        head = self.table.horizontalHeader()
        head.setDefaultAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        head.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in [(1, 160), (2, 160), (3, 110)]:
            self.table.setColumnWidth(col, width)
        head.sectionResized.connect(lambda *_: self.table.resizeRowsToContents())
        self.table.itemSelectionChanged.connect(self._selection)
        layout.addWidget(self.table, 1)
        self.empty = QLabel("还没有添加适配包\n先导入 MochiFitter 65r，再添加衣装来源和目标本体的 Profile。")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setProperty("role", "muted")
        self.empty.setWordWrap(True)
        layout.addWidget(self.empty, 1)
        self.status = QPlainTextEdit()
        self.status.setReadOnly(True)
        self.status.setFixedHeight(64)
        self.status.setPlainText("「来源」是衣装原本适配的本体，「目标」是要穿上它的本体。\n"
                                 "这里只管理本地包。开始改模时，工作台会核对方向并按需导入 Unity。")
        layout.addWidget(self.status)
        self.bottom = bottom = QHBoxLayout()
        self.remove = QPushButton("移出清单")
        self.remove.setToolTip("只移除关联，保留磁盘文件和已有工程")
        self.remove.clicked.connect(self._remove)
        bottom.addWidget(self.remove)
        reveal = QPushButton("打开专用目录")
        reveal.clicked.connect(self._reveal)
        bottom.addWidget(reveal)
        bottom.addStretch()
        layout.addLayout(bottom)
        if embedded:
            self.refresh()

    def on_activated(self):
        if not self.busy:
            self.refresh()

    def _selection(self):
        self.remove.setEnabled(not self.busy and self.table.currentRow() >= 0)

    def refresh(self):
        self.table.setRowCount(0)
        try:
            self.records = sorted(library.entries(), key=lambda r: (r["kind"], r["name"]))
        except (OSError, ValueError) as exc:
            self.status.setPlainText(str(exc))
            self.records = []
        self.count.setText(f"{len(self.records)} 个包")
        self.table.setVisible(bool(self.records))
        self.empty.setVisible(not self.records)
        self.table.setRowCount(len(self.records))
        for i, r in enumerate(self.records):
            sources, targets = library.directions(r)
            state = library.availability(r)
            label = "转换器 · 65r" if r["kind"] == "converter" else "Profile"
            fields = (label + "\n" + r["name"], " / ".join(sources) or "—", " / ".join(targets) or "—",
                      ("已保存" if r["stored"] else "已关联") if state == "可用" else state)
            for j, text in enumerate(fields):
                item = QTableWidgetItem(text)
                item.setToolTip(r["path"] + "\n" + r["sha256"])
                if j == 3:
                    item.setForeground(QColor(COLORS["ok" if state == "可用" else "error"]))
                self.table.setItem(i, j, item)
        self.table.resizeRowsToContents()
        self._selection()

    def _choose(self):
        files, _ = QFileDialog.getOpenFileNames(self, "选择转换器、Profile 或本体 ZIP", "",
                                                "MochiFitter (*.unitypackage *.zip)")
        self.add_files(files)

    def dragEnterEvent(self, event):
        if not self.busy and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.add_files([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()

    def add_files(self, paths):
        if not paths or self.busy:
            return
        self._run(f"正在核对 {len(paths)} 个文件的版本与配置方向，大包需要一点时间…",
                  library.add_files, paths, self.copy.isChecked())

    def _run(self, message, fn, *args):
        self.busy = True
        self.add.setEnabled(False)
        self.link.setEnabled(False)
        self.copy.setEnabled(False)
        self._selection()
        self.status.setPlainText(message)
        run_async(fn, *args, owner=self,
                  on_success=lambda msgs: self.status.setPlainText("\n".join(msgs)),
                  on_error=lambda e: self.status.setPlainText(str(e)), on_finally=self._done)

    def _done(self):
        self.busy = False
        self.add.setEnabled(True)
        self.link.setEnabled(True)
        self.copy.setEnabled(True)
        self.refresh()

    def _remove(self):
        index = self.table.currentRow()
        if index >= 0 and not self.busy:
            try:
                library.remove(self.records[index]["sha256"])
                self.status.setPlainText("已移出清单，保留磁盘文件和已导入的工程。")
                self.refresh()
            except (OSError, ValueError) as exc:
                self.status.setPlainText(str(exc))

    def _reveal(self):
        try:
            path = library.folder() / "packages"
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except OSError as exc:
            self.status.setPlainText(str(exc))


class FitPreviewDialog(QDialog):
    def __init__(self, plan, parent=None):
        super().__init__(parent)
        self.setWindowTitle("本单适配方案")
        self.resize(860, 552)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        steps = plan["steps"]
        changes = sum(step["switched"] for step in steps)
        header = QHBoxLayout()
        title = QLabel("目标  " + plan.get("target", "待确认"))
        title.setTextFormat(Qt.PlainText)
        title.setProperty("role", "title")
        header.addWidget(title)
        summary = QLabel(f"同款换版 {changes} 件")
        summary.setProperty("pill", "accent")
        header.addWidget(summary)
        header.addStretch()
        header.addWidget(QLabel("只读预检 · 尚未导入 Unity"))
        layout.addLayout(header)
        table = QTableWidget(len(steps), 4)
        table.setHorizontalHeaderLabels(["所选素材", "本次采用", "处理方式", "适配方向或原因"])
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.setStyleSheet("QTableWidget {alternate-background-color: #fff9f4;}")
        table.verticalHeader().hide()
        head = table.horizontalHeader()
        for index in (0, 1, 3):
            head.setSectionResizeMode(index, QHeaderView.Stretch)
        table.setColumnWidth(2, 106)
        def short(name):
            return name.rsplit(".", 1)[0] if "." in name else name
        for i, step in enumerate(steps):
            mode = step["mode"]
            route = f"{step['source']} → {plan['target']}" if mode == "官方" else step["reason"]
            values = [short(step["original"]), short(step["selected"]) if step["switched"] else "沿用原选",
                      "MochiFitter" if mode == "官方" else mode, route]
            for j, txt in enumerate(values):
                item = QTableWidgetItem(txt)
                item.setToolTip(step["original"] + "\n" + step["selected"] + "\n" + step["reason"])
                if j == 1 and step["switched"]:
                    item.setForeground(QColor(COLORS["accent_text"]))
                if j == 2:
                    item.setForeground(QColor(COLORS[{"官方":"cool", "原生":"ok", "待核对":"warn"}.get(mode,"muted")]))
                table.setItem(i, j, item)
        head.sectionResized.connect(lambda *_: table.resizeRowsToContents())
        layout.addWidget(table, 1)
        packages = [r["name"] for r in plan.get("packages", [])]
        notes = list(plan["notes"])
        if packages:
            notes.insert(0, "本次从库中加载  " + "、".join(packages))
        if notes:
            text = QPlainTextEdit()
            text.setReadOnly(True)
            text.setPlainText("\n".join(notes))
            text.setFixedHeight(66)
            layout.addWidget(text)
        bottom = QHBoxLayout()
        bottom.addWidget(QLabel("配置匹配后仍需核对 Prefab 与依赖。关闭「允许同款换版本」可保留全部原选。"))
        bottom.addStretch()
        back = QPushButton("返回")
        back.setProperty("variant", "primary")
        back.clicked.connect(self.accept)
        bottom.addWidget(back)
        layout.addLayout(bottom)
