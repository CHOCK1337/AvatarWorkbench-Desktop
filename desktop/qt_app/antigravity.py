"""Manage exactly one Antigravity ACP turn for one local workbench request."""
from __future__ import annotations

import json
from pathlib import Path
import time

from PySide6.QtCore import QCoreApplication, QLockFile, QObject, QProcess, QTimer, Signal

from services import antigravity_session as policy, quick_start, workbench_service as wb
from services.paths import get_editor_dir, read_json_safe, resolve_workbench_space
from .workers import run_async


class ManagedRun(QObject):
    changed = Signal()
    PERMISSION_SECONDS = 90

    def __init__(self, state, project, entry):
        super().__init__(state)
        self.state, self.project, self.entry = state, Path(project).resolve(), entry
        self.space = resolve_workbench_space(str(self.project))
        self.files = {Path(f["path"]) for f in entry["selected_resources"]}
        self.fid = entry["id"]
        self.running = True
        self.status = "检查 Unity 与工作台连接"
        self.session = self.mode = self.answer = ""
        self.log = []
        self.pending = {}
        self.skipped = self.allowed = 0
        self.buffer = bytearray()
        self.proc = QProcess(self)
        self.proc.setWorkingDirectory(str(self.project))
        self.proc.started.connect(self._initialize)
        self.proc.readyReadStandardOutput.connect(self._drain)
        self.proc.setStandardErrorFile(QProcess.nullDevice())
        self.proc.finished.connect(self._exited)
        self.proc.errorOccurred.connect(self._error)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._tick)
        self.lock = QLockFile(str(get_editor_dir(self.project) / "antigravity-acp.lock"))
        self.lock.setStaleLockTime(0)
        self.started = self.last = time.monotonic()
        self.sent = False
        self.expected = 1

    def begin(self):
        get_editor_dir(self.project).mkdir(parents=True, exist_ok=True)
        if not self.lock.tryLock(0):
            raise ValueError("这个工程已有托管任务，请先查看原任务。")
        QCoreApplication.instance().aboutToQuit.connect(self.shutdown)
        self.timer.start()
        run_async(policy.prepare, self.state.editions, self.project, self.entry,
                  on_success=self._launch, on_error=lambda exc: self.stop(str(exc)), owner=self)

    def _launch(self, result):
        if not self.running:
            return
        cmd, self.servers = result
        self._status("连接 Antigravity")
        self.proc.start(cmd[0], [*cmd[1:], "acp", "--stdio"])

    def _status(self, text):
        self.status = text
        self.log = (self.log + [time.strftime("%H:%M:%S  ") + text])[-60:]
        self.changed.emit()

    def _write(self, **fields):
        data = json.dumps(dict(jsonrpc="2.0", **fields), ensure_ascii=False, allow_nan=False)
        if self.proc.write((data + "\n").encode("utf-8")) < 0 and self.running:
            self.stop("无法写入 Antigravity，请检查 CLI")

    def _initialize(self):
        if self.running:
            self._write(id=1, method="initialize", params={
                "protocolVersion": 1, "clientCapabilities": {},
                "clientInfo": {"name": "avatar-workbench", "version": self.state.app_version}})

    def _drain(self):
        self.buffer.extend(self.proc.readAllStandardOutput().data())
        while self.running and b"\n" in self.buffer:
            line, _, self.buffer = self.buffer.partition(b"\n")
            if not line.strip():
                continue
            try:
                self._receive(json.loads(line))
            except (ValueError, TypeError, AttributeError, KeyError, OSError) as exc:
                self.stop(f"托管中断 · {str(exc)[:150]}")
        if len(self.buffer) > 16 * 1024 * 1024:
            self.stop("客户端响应过长，请改用交互窗口")

    def _receive(self, data):
        method, num = data.get("method"), data.get("id")
        params = data.get("params") or {}
        if method:
            if method == "session/request_permission" and num is not None:
                self._permission(num, params)
            elif num is not None:
                self._write(id=num, error={"code": -32601, "message": "Unsupported client operation"})
            elif method == "session/update" and self.session and params.get("sessionId") == self.session:
                update = params["update"]
                kind = update.get("sessionUpdate")
                if kind == "agent_message_chunk":
                    self.answer = (self.answer + update.get("content", {}).get("text", ""))[-12000:]
                elif kind == "tool_call":
                    self._status("正在执行 · " + str(update.get("name") or update.get("kind") or "工具")[:50])
                if kind in ("agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update"):
                    self.last = time.monotonic()
            return
        if num != self.expected:
            return
        if "error" in data:
            code = data["error"].get("code")
            self.stop("请先登录 Antigravity，再重试" if code == -32000 else
                      f"Antigravity 返回错误 {code}，请检查登录和 CLI 版本")
            return
        result = data["result"]
        self.last = time.monotonic()
        if num == 1:
            if result.get("protocolVersion") != 1:
                raise ValueError("请更新支持 ACP v1 的 agy CLI")
            self.expected = 2
            self._write(id=2, method="session/new",
                        params={"cwd": str(self.project), "mcpServers": self.servers})
        elif num == 2:
            self.session = result["sessionId"]
            if not self.session:
                raise ValueError("Antigravity 会话无效")
            modes = result.get("modes") or {}
            available = [m["id"] for m in modes.get("availableModes", [])]
            self.mode = next((m for m in ("auto", "accept-edits", "default") if m in available), "")
            if self.mode and modes.get("currentModeId") != self.mode:
                self.expected = 3
                self._write(id=3, method="session/set_mode", params={"sessionId": self.session, "modeId": self.mode})
            else:
                self._send()
        elif num == 3:
            self._send()
        elif num == 4:
            self.expected = None
            row = read_json_safe(self.space / "feedback" / (self.fid + ".json"), {})
            status = row.get("status")
            if result.get("stopReason") != "end_turn":
                self.stop("本轮中断，请查看记录")
            elif status == "addressed":
                self.stop("AI 已回复，请核对效果")
            elif status == "waiting_user":
                self.stop("需要你处理，请查看收件箱")
            else:
                self.stop("本轮已结束，未收到完成回执，请查看记录")

    def _send(self):
        quick_start.verify_request(self.project, "antigravity", self.entry)
        if self.space != resolve_workbench_space(str(self.project)):
            raise ValueError("任务绑定已改变")
        self.sent = True
        self.expected = 4
        self._status("已发送，等待读取 · " + (self.mode or "客户端默认模式"))
        self._write(id=4, method="session/prompt", params={"sessionId": self.session,
                    "prompt": [{"type": "text", "text": policy.prompt(self.project, self.fid)}]})

    def _permission(self, num, params):
        if (not self.sent or params.get("sessionId") != self.session or num in self.pending
                or self._blocked()):
            self._write(id=num, result={"outcome": {"outcome": "cancelled"}})
            self.stop("授权上下文已失效")
            return
        call, options = params["toolCall"], params["options"]
        self.pending[num] = (call, options, time.monotonic() + self.PERMISSION_SECONDS)
        if (policy.option(options, "allow_once") and
                (policy.routine_read(call, self.project, self.files)
                 or policy.routine_query(call, self.project, self.fid))):
            self.decide(num, True)
        else:
            self._status("等待单次授权，超时自动跳过")
            self.state.notify(f"{self.project.name} 有一项操作需要确认，请查看改模工作台", "warn")

    def decide(self, num, allow):
        if not self.running or num not in self.pending:
            return
        if self._blocked():
            self.stop("已停止 · 人工接管或绑定变化")
            return
        call, choices, deadline = self.pending.pop(num)
        allow = allow and time.monotonic() < deadline
        oid = policy.option(choices, "allow_once" if allow else "reject_once")
        if not oid:
            self._write(id=num, result={"outcome": {"outcome": "cancelled"}})
            self.stop("没有安全的单次选项，已停止托管")
            return
        self._write(id=num, result={"outcome": {"outcome": "selected", "optionId": oid}})
        self.allowed += int(allow)
        self.skipped += int(not allow)
        self.last = time.monotonic()
        action = str(call.get("name") or call.get("kind") or "未知操作")[:44]
        self._status(("已单次允许 · " if allow else "已跳过 · ") + action)
        if self.skipped >= 3:
            self.stop("已有 3 项未获授权，停止重试，请查看记录")

    def _blocked(self):
        return (self.space != resolve_workbench_space(str(self.project))
                or (self.space / "user-editing.json").is_file())

    def _tick(self):
        now = time.monotonic()
        if self._blocked():
            self.stop("已停止 · 人工接管或绑定变化")
        elif not self.sent and now - self.started > 120:
            self.stop("连接超时，请检查登录或服务状态")
        elif now - self.last > 600 or now - self.started > 7200:
            self.stop("托管超时，请核对收件箱与 Unity")
        else:
            for num, (_, _, deadline) in list(self.pending.items()):
                if now >= deadline:
                    self.decide(num, False)
            self.changed.emit()

    def _error(self, _error):
        if self.running:
            self.stop("Antigravity 进程异常，请核对 agy CLI 和登录状态")

    def _exited(self, *_):
        if self.running:
            self._drain()
            self.stop("Antigravity 提前退出，未确认执行结果")
        self.lock.unlock()

    def stop(self, reason="已停止托管"):
        if not self.running:
            return
        self.running = False
        self.timer.stop()
        if self.proc.state() == QProcess.Running:
            for num in self.pending:
                self._write(id=num, result={"outcome": {"outcome": "cancelled"}})
            if self.session and self.sent and self.expected == 4:
                self._write(method="session/cancel", params={"sessionId": self.session})
            self.proc.closeWriteChannel()
            QTimer.singleShot(4000, self.proc, self.proc.kill)
        elif self.proc.state() == QProcess.Starting:
            self.proc.kill()
        else:
            self.lock.unlock()
        self.pending.clear()
        self._status(reason)
        self.state.notify(f"{self.project.name} · {reason[:72]}", "info")

    def shutdown(self):
        self.stop("工作台正在关闭，停止托管")
        if self.proc.state() != QProcess.NotRunning and not self.proc.waitForFinished(1200):
            self.proc.kill()
            self.proc.waitForFinished(800)
