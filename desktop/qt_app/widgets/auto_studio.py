"""Local, resumable assembly on explicitly selected project prefabs."""
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget)

from services import studio
from ..workers import run_async


def show_studio(parent, project, entry=None, autostart=False):
    if not project:
        parent.state.notify("请先选择 Unity 工程", "warn")
        return
    window = parent.window()
    dialog = window.findChild(AutoStudio, "AutoStudio")
    if dialog and dialog.running:
        dialog.raise_()
        parent.state.notify("已有装配任务运行，当前任务可从收件箱启动", "warn")
        return
    if dialog:
        dialog.close()
    dialog = AutoStudio(project, entry, window, autostart)
    dialog.show()


class AutoStudio(QDialog):
    progress = Signal(str)

    def __init__(self, project, entry=None, parent=None, autostart=False):
        super().__init__(parent)
        self.setObjectName("AutoStudio")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.project = Path(project).resolve()
        self.running = False
        self.stop = Event()
        self.receipt = None
        self.setWindowTitle("自动装配  /  "+self.project.name)
        self.resize(810, 635)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 18, 22, 18)
        outer.setSpacing(10)
        title = QLabel("自动装配与验收")
        title.setStyleSheet("font-size:21px;font-weight:bold")
        outer.addWidget(title)
        outer.addWidget(QLabel("选用当前工程的原生衣装或已转换的 Prefab。另存一套可回切的衣柜，不上传。"))
        self.form = QWidget()
        lay = QVBoxLayout(self.form)
        lay.setContentsMargins(0,0,0,0)
        outer.addWidget(self.form, 2)
        row = QHBoxLayout()
        self.source = QLineEdit()
        self.source.setReadOnly(True)
        self.source.setPlaceholderText("选择带 Avatar Descriptor 的本体副本")
        choose = QPushButton("选择本体")
        choose.clicked.connect(self._source)
        row.addWidget(self.source, 1)
        row.addWidget(choose)
        lay.addLayout(row)
        self.files = QTableWidget(0,2)
        self.files.setHorizontalHeaderLabels(["换装名称 · 双击修改", "衣装 Prefab"])
        self.files.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.files.verticalHeader().setVisible(False)
        self.files.setColumnWidth(0,206)
        self.files.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.files.setTextElideMode(Qt.ElideMiddle)
        self.files.setAlternatingRowColors(True)
        self.files.setMinimumHeight(110)
        lay.addWidget(self.files,1)
        row = QHBoxLayout()
        add = QPushButton("＋ 添加衣装")
        add.clicked.connect(self._add)
        remove = QPushButton("移除选中")
        remove.clicked.connect(self._remove)
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch()
        self.repair = QCheckBox("三姿势局部修正")
        self.optimize = QCheckBox("AAO 与贴图优化")
        self.sdk = QCheckBox("SDK 本地构建")
        for box in (self.repair,self.optimize,self.sdk):
            box.setChecked(True)
            row.addWidget(box)
        lay.addLayout(row)
        row = QHBoxLayout()
        self.budget, self.triangles = QSpinBox(), QSpinBox()
        self.budget.setRange(0,4096)
        self.budget.setSuffix(" MiB")
        self.budget.setValue(320)
        self.triangles.setRange(0,10_000_000)
        self.triangles.setSingleStep(10000)
        for label, field in (("纹理预算", self.budget), ("三角面提醒", self.triangles)):
            row.addWidget(QLabel(label))
            field.setMinimumWidth(116)
            field.setSpecialValueText("不限")
            row.addWidget(field)
        row.addStretch()
        row.addWidget(QLabel("保留原拓扑，超预算标记复核"))
        lay.addLayout(row)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-weight:bold")
        outer.addWidget(self.status)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(150)
        self.log.setMinimumHeight(102)
        outer.addWidget(self.log,1)
        self.progress.connect(self._progress)
        row = QHBoxLayout()
        self.report = QPushButton("上次报告与截图")
        self.report.clicked.connect(self._report)
        self.pause = QPushButton("暂停")
        self.pause.clicked.connect(self._pause)
        self.resume = QPushButton("继续上次任务")
        self.resume.setToolTip("读取上次保存的配置和已完成阶段，忽略表格中未开始的新选择")
        self.resume.clicked.connect(self._resume)
        self.start = QPushButton("开始新装配")
        self.start.setProperty("variant","primary")
        self.start.clicked.connect(self._start)
        row.addWidget(self.report)
        row.addStretch()
        for b in (self.pause,self.resume,self.start):
            row.addWidget(b)
        outer.addLayout(row)
        self.status.setText("等待选择本体与衣装")
        self.log.setPlaceholderText("打开该工程并等待 Unity 编译完成。处理时可以暂停，已完成的步骤会保留。")
        previous = studio.last(self.project)
        self._idle()
        if entry:
            try:
                options = entry["assembly"]["fitting"].get("studio", {})
                self.receipt = studio.from_receipt(self.project,entry,options)
            except (OSError,KeyError,ValueError,TypeError) as exc:
                self._error(exc)
                return
            self._populate(self.receipt)
            self.status.setText("已载入试穿回执，启动时将重新核对本体和衣装依赖")
            if self.receipt.get("pending"):
                self.log.setPlainText("未装配 · "+"、".join(self.receipt["pending"]))
            if autostart:
                if previous.get("job") == self.receipt:
                    self._result(previous)
                else:
                    QTimer.singleShot(0, self, self._start)
        elif previous:
            self._populate(previous["job"])
            self._result(previous)

    def _populate(self, job):
        self.source.setText(job["source"])
        self.files.setRowCount(0)
        for item in job["outfits"]:
            self._row(item["file"],item["name"])
        self.budget.setValue(job["budget"])
        self.triangles.setValue(job["triangles"])
        for name in ("optimize","sdk","repair"):
            getattr(self,name).setChecked(job[name])

    def _source(self):
        file, _ = QFileDialog.getOpenFileName(self,"选择本体副本",str(self.project/"Assets"),"Prefab (*.prefab)")
        if file:
            try:
                self.source.setText(studio.prefab(self.project,file))
                self.receipt = None
            except ValueError as exc:
                self._error(exc)

    def _row(self,file,name):
        n = self.files.rowCount()
        self.files.insertRow(n)
        self.files.setItem(n,0,QTableWidgetItem(name))
        item = QTableWidgetItem(Path(file).name)
        item.setData(Qt.UserRole,file)
        item.setToolTip(file)
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
        self.files.setItem(n,1,item)

    def _add(self):
        files, _ = QFileDialog.getOpenFileNames(self,"选择同一本体的衣装",str(self.project/"Assets"),"Prefab (*.prefab)")
        for file in files:
            try:
                self._row(studio.prefab(self.project,file),Path(file).stem)
                self.receipt = None
            except ValueError as exc:
                self._error(exc)

    def _remove(self):
        for item in sorted(self.files.selectionModel().selectedRows(),key=lambda x:x.row(), reverse=True):
            self.files.removeRow(item.row())
            self.receipt = None

    def _start(self):
        if self.running:
            return
        items = [dict(name=self.files.item(i,0).text(),file=self.files.item(i,1).data(Qt.UserRole))
                 for i in range(self.files.rowCount())]
        try:
            job = studio.request(self.project,self.source.text(),items, budget=self.budget.value(),
                triangles=self.triangles.value(),optimize=self.optimize.isChecked(),
                repair=self.repair.isChecked(),sdk=self.sdk.isChecked())
        except (ValueError,OSError) as exc:
            self._error(exc)
            return
        if self.receipt:
            job.update({k:self.receipt[k] for k in ("expected","origin","pending")})
        self._run(job,False)

    def _resume(self):
        old = studio.last(self.project)
        if old and not self.running:
            job = old["job"]
            self.receipt = job if "origin" in job else None
            self._populate(job)
            self._run(job,True)

    def _run(self,job,resume):
        self.running = True
        self.stop.clear()
        self.log.clear()
        self._progress("核对本体、衣装和操作权")
        for w in (self.form,self.start,self.resume,self.report):
            w.setEnabled(False)
        self.pause.setEnabled(True)
        run_async(studio.run,self.project,job,resume=resume,cancelled=self.stop.is_set,
                  progress=self.progress.emit,on_success=self._result,on_error=self._error,
                  on_finally=self._idle,owner=self)

    def _progress(self,message):
        self.status.setText(message)
        self.log.appendPlainText(message)

    def _pause(self):
        self.stop.set()
        self.pause.setEnabled(False)
        self.status.setText("已请求暂停，等待当前 Unity 操作结束。已启动的 SDK 构建仍会独立返回结果。")

    def _error(self,exc):
        self.status.setText("需要处理 · "+str(exc)[:130])
        self.log.appendPlainText(str(exc))

    def _result(self,state):
        label = {"paused":"上次已暂停","review":"候选已生成 · 待复核","complete":"本地流程完成",
                 "running":"已有进度，继续前将核对候选"}.get(state["status"],"待确认")
        self.status.setText(label)
        self.log.setPlainText(studio.summary(state)+"\n"+state.get("candidate",""))

    def _idle(self):
        self.running = False
        previous = studio.last(self.project)
        self.form.setEnabled(True)
        self.start.setEnabled(True)
        self.pause.setEnabled(False)
        self.resume.setEnabled(previous.get("status") in ("running","paused"))
        self.report.setEnabled(bool(previous) and (Path(previous["report"])/"summary.html").is_file())

    def _report(self):
        previous = studio.last(self.project)
        if previous:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(previous["report"])/"summary.html")))

    def reject(self):
        if self.running:
            self._pause()
        else:
            super().reject()

    def closeEvent(self,event):
        if self.running:
            self._pause()
            event.ignore()
        else:
            super().closeEvent(event)
