"""Single entry point for preparing a project or starting from staged library files."""
from __future__ import annotations

from pathlib import Path
import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
                               QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from services import project_template as template, quick_start as start
from services.paths import EDITION_LABELS, is_unity_project, normalize_path_key
from ..workers import run_async


def _label(text, role="muted"):
    lbl = QLabel(text)
    lbl.setTextFormat(Qt.PlainText)
    lbl.setProperty("role", role)
    lbl.setWordWrap(True)
    return lbl


class QuickStartDialog(QDialog):
    def __init__(self, state, create=False, parent=None):
        super().__init__(parent)
        self.state = state
        self.setWindowTitle("Avatar Workbench · 开始改模")
        self.setMinimumWidth(520)
        self.request = None
        self._stopped = False
        self._waiting = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._probe)
        self.resources = list(state.staged_resources)
        self.refs = list(state.staged_booth_refs)
        self.has_task = bool(self.resources or self.refs)
        self.resize(626, 590 if self.has_task else 470)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 15, 18, 15)
        root.setSpacing(10)
        root.addWidget(_label("用所选素材开始改模" if self.has_task else "准备改模工程", "title"))
        self.form = QFrame()
        self.form.setProperty("panel", "true")
        root.addWidget(self.form, 1)
        form = QVBoxLayout(self.form)
        form.setSpacing(9)
        form.setContentsMargins(15, 13, 15, 14)

        def line(layout, title, *widgets):
            row = QHBoxLayout()
            tag = _label(title)
            tag.setFixedWidth(68)
            row.addWidget(tag)
            for i, w in enumerate(widgets):
                row.addWidget(w, int(i == 0))
            layout.addLayout(row)

        self.projects = QComboBox()
        self.projects.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.projects.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.projects.addItem("＋  新建 VRChat Avatar 工程", "")
        for p in state.projects:
            if p["is_unity_project"]:
                self._add_project(Path(p["project_path"]))
        if not create and self.has_task and state.active_project:
            self.projects.setCurrentIndex(max(0, self.projects.findData(state.active_project)))
        open_existing = QPushButton("选择已有…")
        open_existing.clicked.connect(self._browse_project)
        line(form, "目标工程", self.projects, open_existing)
        self.new_fields = QWidget()
        fields = QVBoxLayout(self.new_fields)
        fields.setContentsMargins(0, 0, 0, 0)
        self.name = QLineEdit("Avatar-" + time.strftime("%Y%m%d-%H%M%S"))
        self.folder = QLineEdit(str(Path.home() / "Documents" if (Path.home() / "Documents").is_dir() else Path.home()))
        browse = QPushButton("更换目录")
        browse.clicked.connect(self._browse_parent)
        line(fields, "工程名", self.name)
        line(fields, "存放位置", self.folder, browse)
        self.extras = QCheckBox("从本地 VCC 缓存添加可用的 lilToon、NDMF 和 Modular Avatar")
        self.extras.setChecked(True)
        fields.addWidget(self.extras)
        form.addWidget(self.new_fields)

        self.hosts = QComboBox()
        for host in state.editions:
            self.hosts.addItem(EDITION_LABELS[host], host)
        self.hosts.setCurrentIndex(max(0, self.hosts.findData(state.active_host())))
        self.headless = QCheckBox("使用已配置的 headless")
        self.managed = QCheckBox("无人值守")
        self.managed.setChecked(True)
        self.managed.setToolTip("用本机 agy 托管本次任务。保留工作台窗口，可最小化。取消勾选使用交互终端。")
        line(form, "AI 客户端", self.hosts, self.headless, self.managed)
        self.hint = _label("")
        form.addWidget(self.hint)
        if self.has_task:
            self.files = QListWidget()
            self.files.setMinimumHeight(55)
            self.files.setMaximumHeight(112)
            self.files.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.files.setTextElideMode(Qt.ElideMiddle)
            for r in self.resources + self.refs:
                kind = "仅参考" if r.get("reference_only") else r.get("category", "素材")
                item = QListWidgetItem(f"{kind}    {r['name']}")
                item.setToolTip(r.get("path") or r.get("url", ""))
                self.files.addItem(item)
            form.addWidget(self.files, 1)
            self.note = QPlainTextEdit()
            self.note.setPlaceholderText("补充要求（可选），例如保留原发型、衣服分别做菜单开关")
            self.note.setFixedHeight(60)
            form.addWidget(self.note)
            self.optimize = QCheckBox("装配后让 AI 自动优化并复查，保留原贴图、表情和菜单")
            self.optimize.setChecked(True)
            form.addWidget(self.optimize)
        else:
            form.addWidget(_label("创建后会接入所选客户端。进入素材库，加入一个素体和要穿的衣装，再点「开始改模」。"))
            form.addStretch()
        self.open_unity = QCheckBox("自动打开 Unity 并检查连接")
        self.open_unity.setChecked(self.has_task)
        form.addWidget(self.open_unity)
        self.auto = QCheckBox("连接通过后启动客户端")
        self.auto.setChecked(self.has_task)
        self.auto.setVisible(self.has_task)
        form.addWidget(self.auto)

        self.status = _label("")
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.status.setMinimumHeight(36)
        root.addWidget(self.status)
        buttons = QHBoxLayout()
        self.cancel = QPushButton("取消")
        self.cancel.clicked.connect(self.reject)
        buttons.addWidget(self.cancel)
        buttons.addStretch()
        self.manual = QPushButton("仅保存并复制需求")
        self.manual.clicked.connect(self._manual)
        self.manual.hide()
        buttons.addWidget(self.manual)
        self.go = QPushButton()
        self.go.setProperty("variant", "primary")
        self.go.setMinimumWidth(136)
        self.go.setDefault(True)
        self.go.clicked.connect(self._begin)
        buttons.addWidget(self.go)
        root.addLayout(buttons)
        self.projects.currentIndexChanged.connect(self._project_changed)
        self.hosts.currentIndexChanged.connect(self._sync)
        self.headless.toggled.connect(self._sync)
        self.managed.toggled.connect(self._sync)
        self.open_unity.toggled.connect(self._sync)
        self.auto.toggled.connect(self._sync)
        self._project_changed()

    def _add_project(self, path):
        self.projects.addItem(f"{path.name}    ·    {path.parent}", str(path))
        self.projects.setItemData(self.projects.count()-1, str(path), Qt.ToolTipRole)

    def _browse_project(self):
        folder = QFileDialog.getExistingDirectory(self, "选择已有 Unity 工程")
        if folder:
            path = Path(folder).resolve()
            if not is_unity_project(path):
                self.status.setText("请选择包含 Assets 和 ProjectSettings 的工程根目录。")
                return
            if self.projects.findData(str(path)) < 0:
                self._add_project(path)
            self.projects.setCurrentIndex(self.projects.findData(str(path)))

    def _browse_parent(self):
        folder = QFileDialog.getExistingDirectory(self, "新工程存放位置", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def _project_changed(self):
        project = self.projects.currentData()
        self.new_fields.setVisible(not project)
        if project:
            for item in self.state.projects:
                if normalize_path_key(item["project_path"]) == normalize_path_key(project):
                    idx = self.hosts.findData(item.get("active_host"))
                    if idx >= 0:
                        self.hosts.setCurrentIndex(idx)
        self._sync()

    def _sync(self):
        host = self.hosts.currentData()
        self.headless.setVisible(host == "dsh" and self.has_task)
        self.auto.setEnabled(self.open_unity.isChecked())
        profile = self._profile()
        cmd, direct = start.client(host, profile)
        label = EDITION_LABELS.get(host, "客户端")
        auto = self.auto.isEnabled() and self.auto.isChecked()
        self.managed.setVisible(host == "antigravity" and direct and auto and self.has_task)
        if host == "dsh":
            hint = f"将接入 DSH 的 {profile} 配置并保留备份。请先关闭 DSH。"
        elif not self.managed.isHidden() and self.managed.isChecked():
            hint = "允许工程内编辑，优先使用沙箱自动模式。按需读取插件说明与所选素材。其他授权 90 秒未处理就跳过。"
        else:
            hint = "接入工程内的工作台和 MCP，保留客户端的账号、模型与权限。"
        if self.has_task:
            if not cmd:
                hint += " 未找到客户端，可复制需求手动发送。"
            self.auto.setText(f"就绪后启动 {label} 并发送本次需求" if direct else
                              f"就绪后打开 {label} 并复制需求，由我粘贴发送" if cmd else "就绪后复制需求")
        self.hint.setText(hint)
        self.status.setText("仅在本地工程制作，不上传。AI 使用所选客户端的模型与额度。" if self.has_task
                            else "使用本机 VCC 的 Avatar 模板和 SDK。不会复制旧工程或覆盖同名目录。")
        self.go.setText(("启动并发送" if direct else "开始改模") if auto else
                        "接入并保存需求" if self.has_task else "接入工程" if self.projects.currentData() else "创建并接入")
        self.go.setEnabled(bool(host) and self.form.isEnabled())
        self.cancel.setText("返回选材" if self.has_task else "取消")

    def _profile(self):
        return "headless" if self.hosts.currentData() == "dsh" and self.headless.isChecked() else "desktop"

    def _job(self, message, fn, done):
        self.status.setText(message)
        run_async(fn, owner=self, on_success=lambda value: None if self._stopped else done(value),
                  on_error=lambda exc: None if self._stopped else self._failed(exc))

    def _begin(self):
        if not self.form.isEnabled():
            return
        self.host = self.hosts.currentData()
        self.profile = self._profile()
        self.launch = self.open_unity.isChecked()
        self.send = self.launch and self.auto.isChecked()
        self.supervise = self.send and not self.managed.isHidden() and self.managed.isChecked()
        self.opt = self.has_task and self.optimize.isChecked()
        self.description = self.note.toPlainText() if self.has_task else ""
        current = self.projects.currentData()
        folder, name, extras = self.folder.text(), self.name.text(), self.extras.isChecked()
        self.form.setEnabled(False)
        self.go.setEnabled(False)
        self.manual.hide()
        self.cancel.setText("停止后续步骤")
        def prepare():
            files = start.selected_files(self.resources)
            if not current and self.has_task and not any(r.get("category") == "素体" for r in files):
                raise ValueError("新工程还没有角色。请在素材库加入一个素体，或选择已有角色的工程。")
            project = Path(current) if current else template.create_project(folder, name, extras)
            return project, files
        self._job("正在检查所选素材和工程…" if current else "正在检查素材并从 VCC 模板创建工程…", prepare, self._prepared)

    def _prepared(self, result):
        self.project, self.frozen = result
        path = str(self.project)
        if self.projects.findData(path) < 0:
            self._add_project(self.project)
        self.projects.setCurrentIndex(self.projects.findData(path))
        self.hosts.setCurrentIndex(self.hosts.findData(self.host))
        try:
            self.state.register_project(path)
        except (OSError, ValueError) as exc:
            self._failed(exc)
            return
        self._job(f"正在接入 {EDITION_LABELS[self.host]}，检查工作台和 Unity MCP…",
                  lambda: start.connect(self.state.editions, self.host, self.project, self.profile), self._connected)

    def _connected(self, _config):
        try:
            self.state.set_project_host(str(self.project), self.host)
        except OSError as exc:
            self._failed(exc)
            return
        if not self.launch:
            self._save()
            return
        self._job("MCP 预检通过，正在打开 Unity…", lambda: start.launch_unity(self.project), self._wait)

    def _wait(self, _result):
        self._waiting = True
        self.cancel.setText("停止等待")
        self.manual.setVisible(self.has_task)
        self.deadline = time.monotonic() + 480
        self._probe()

    def _probe(self):
        if not self._waiting:
            return
        if time.monotonic() >= self.deadline:
            self._failed(ValueError("Unity 尚未就绪。工程和素材已保留，编译结束后可重试。"))
            return
        self.status.setText("正在等待 Unity 编译并确认工程，可以停止等待或手动处理…")
        run_async(start.ready, self.state.editions, self.host, self.project, owner=self,
                  on_success=self._probed, on_error=lambda exc: self._failed(exc) if self._waiting else None)

    def _probed(self, ready):
        if not self._waiting:
            return
        if ready:
            self._save()
        else:
            self._timer.start(5000)

    def _manual(self):
        self.send = False
        self._save()

    def _save(self):
        self._waiting = False
        self._timer.stop()
        self.manual.hide()
        if not self.has_task:
            self.accept()
            self.state.navigate_requested.emit("library")
            self.state.notify("工程已接入，请加入素体和衣装。", "ok")
            return
        self.cancel.setText("停止后续步骤")
        self._job("正在保存选定的素材版本和装配计划…",
                  lambda: start.save_request(self.state.editions, self.project, self.host, self.state.allowlist,
                                             self.frozen, self.refs, self.description, self.opt), self._saved)

    def _saved(self, request):
        self.request = request
        self.state.clear_staging()
        try:
            if self.send and self.supervise:
                self.state.start_managed(self.project, request["entry"])
                status = "已开始托管，可最小化工作台。关闭工作台将停止本次运行。"
            else:
                QApplication.clipboard().setText(request["handoff_text"])
                status = (start.dispatch(self.project, self.host, self.profile, request) if self.send
                          else "已保存并复制需求，请在选定客户端的工程会话粘贴发送。")
        except (OSError, ValueError) as exc:
            status = f"需求已保存，客户端未启动。{exc}"
        self.accept()
        self.state.navigate_requested.emit("workbench")
        self.state.notify(status, "info")

    def _failed(self, exc):
        self._waiting = False
        self._timer.stop()
        self.form.setEnabled(True)
        self.manual.hide()
        self.status.setText(str(exc)[:210])
        self.status.setToolTip(str(exc))
        self.go.setEnabled(True)
        self.cancel.setText("返回")

    def reject(self):
        self._stopped = True
        self._waiting = False
        self._timer.stop()
        super().reject()
