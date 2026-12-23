"""Manage exactly one Antigravity ACP turn for one local workbench request."""
from __future__ import annotations

import json
from pathlib import Path
import threading
import time

from PySide6.QtCore import QCoreApplication, QLockFile, QObject, QProcess, QTimer, Signal

from services import antigravity_session as policy, mochi, team
from services.paths import get_editor_dir, read_json_safe, resolve_workbench_space
from .workers import run_async


class ManagedRun(QObject):
    changed = Signal()
    PERMISSION_SECONDS = 90

    progress = Signal(str)

    def __init__(self, state, project, entry, *, fresh=False, auto_fit=False):
        super().__init__(state)
        self.state, self.project, self.entry = state, Path(project).resolve(), entry
        self.space = resolve_workbench_space(str(self.project))
        self.files = {Path(f["path"]) for f in entry["selected_resources"]}
        self.fid = entry["id"]
        self.running = True
        self.status = "打开或连接 Unity，等待编译"
        self.cancelled = threading.Event()
        self.fresh = fresh
        self.dual = team.enabled(entry)
        self.auto_fit = auto_fit or self.dual
        self.plan = None
        self.studio_ready = False
        self.lease_owner = None
        self.converting = False
        self.tool_errors = 0
        self.empty_retried = False
        self.progress.connect(self._status)
        self.resume_id = ""
        self.replay = ""
        self.calls = {}
        self.connected_at = None
        self.retried_load = self.restart_pending = False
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
        self.original = policy.verify(self.project, self.entry)
        self.dual = team.enabled(self.original)
        self.auto_fit = self.auto_fit or self.dual
        if not self.fresh and not self.dual:
            self.resume_id = policy.previous_session(self.space, self.original)
            if self.entry.get("has_session") and not self.resume_id:
                raise ValueError("原会话记录已丢失，请刷新并明确选择新会话。")
        get_editor_dir(self.project).mkdir(parents=True, exist_ok=True)
        if not self.lock.tryLock(0):
            raise ValueError("这个工程已有托管任务，请先查看原任务。")
        QCoreApplication.instance().aboutToQuit.connect(self.shutdown)
        self.timer.start()
        run_async(self._prepare, policy.prepare,
                  on_success=self._launch, on_error=lambda exc: self.stop(str(exc)), owner=self)

    def _prepare(self, connect):
        command, servers = connect(self.state.editions, self.project, self.entry, self.cancelled)
        plan = None
        if self.auto_fit:
            def guard():
                if self.cancelled.is_set() or self._blocked():
                    raise ValueError("已停止准备，操作权或绑定变化")
                if policy.identity(policy.verify(self.project, self.entry)) != policy.identity(self.original):
                    raise ValueError("原需求已变化，已停止准备")
            plan = mochi.prepare(self.project, self.original, guard, self.progress.emit)
            if plan and plan["outfits"]:
                servers.append(mochi.server(plan, servers[0]["command"], self.space))
            if plan:
                for note in plan["log"]:
                    self.progress.emit(note)
        return command, servers, plan

    def _launch(self, result):
        if not self.running:
            return
        if self._blocked():
            self.stop("已停止 · 人工接管或绑定变化")
            return
        self.command, self.servers, self.plan = result
        if self.dual:
            run_async(team.run, self.project, self.original, self.plan, self.command,
                      cancelled=self.cancelled.is_set, progress=self.progress.emit,
                      on_success=self._team_complete, on_error=lambda e: self.stop("托管暂停 · "+str(e)[:240]),
                      owner=self)
            return
        self.connected_at = time.monotonic()
        self._status("恢复原会话" if self.resume_id else "连接 Antigravity")
        self.proc.start(self.command[0], [*self.command[1:], "acp", "--stdio"])

    def _team_complete(self, result):
        self.answer = str(Path(result["report"])/"summary.html")
        self.stop("本地装配结束 · "+("待复核" if result["status"]=="review" else "已完成")+" · "+self.answer)

    def _status(self, text):
        self.last = time.monotonic()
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
            elif (method == "session/update" and self.expected == 2 and self.resume_id
                  and params.get("sessionId") == self.resume_id):
                # History is evidence of the routing instruction, never a live tool request.
                update = params["update"]
                if update.get("sessionUpdate") == "user_message_chunk":
                    self.replay = (self.replay + update.get("content", {}).get("text", ""))[:8192]
            elif method == "session/update" and self.sent and params.get("sessionId") == self.session:
                update = params["update"]
                kind = update.get("sessionUpdate")
                if kind == "agent_message_chunk":
                    self.answer = (self.answer + update.get("content", {}).get("text", ""))[-12000:]
                elif kind in ("tool_call", "tool_call_update") and update.get("toolCallId"):
                    cid = update["toolCallId"]
                    if update.get("status") in ("completed", "failed"):
                        call = self.calls.pop(cid, {})
                        raw = call.get("rawInput") or {}
                        if policy.failed_result(update):
                            self.tool_errors += 1
                            self._status("工具内部执行失败 · "+str(call.get("name","Unity"))[:48])
                        elif self.plan and isinstance(raw, dict) and update.get("status") == "completed":
                            action = call.get("name","")
                            for prefix in ("mcp__awb_workbench__", "mcp_awb_workbench_", "mcp__awb_mochi__", "mcp_awb_mochi_"):
                                if action.startswith(prefix):
                                    raw = dict(ToolName=action[len(prefix):], Arguments=raw)
                                    break
                            self._track_result(raw, update)
                    else:
                        info = self.calls.setdefault(cid, {})
                        info.update({k: update[k] for k in ("name", "kind", "rawInput") if update.get(k) is not None})
                    if kind == "tool_call":
                        self._status("正在执行 · " + str(update.get("name") or update.get("kind") or "工具")[:50])
                if kind in ("agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update"):
                    self.last = time.monotonic()
            return
        if num != self.expected:
            return
        if "error" in data:
            code = data["error"].get("code")
            if num == 2 and self.resume_id:
                # agy 1.6.1 can fail to bind its local listener during cold start.
                # Only retry a read-only load, never a new conversation or a prompt.
                if code == -32603 and not self.retried_load and not self.sent:
                    self.retried_load = self.restart_pending = True
                    self._status("原会话连接中断，正在重试一次")
                    self.proc.closeWriteChannel()
                    return
                self.stop(f"原会话加载失败 ({code})，请重试或明确选择新会话")
                return
            self.stop("请先登录 Antigravity，再重试" if code == -32000 else
                      f"Antigravity 返回错误 {code}，请检查登录和 CLI 版本")
            return
        result = data["result"]
        self.last = time.monotonic()
        if num == 1:
            if result.get("protocolVersion") != 1:
                raise ValueError("请更新支持 ACP v1 的 agy CLI")
            self.expected = 2
            args = {"cwd": str(self.project), "mcpServers": self.servers}
            if self.resume_id:
                if not result.get("agentCapabilities", {}).get("loadSession"):
                    raise ValueError("当前 CLI 不支持恢复原会话，请更新或选择新会话")
                args["sessionId"] = self.resume_id
            self._write(id=2, method="session/load" if self.resume_id else "session/new", params=args)
        elif num == 2:
            self.session = result.get("sessionId", self.resume_id)
            if self.resume_id:
                if (self.session != self.resume_id or
                        not policy.matches_route(self.replay, self.project, self.fid)):
                    raise ValueError("原会话未匹配本工程和需求，未发送")
                self.replay = ""
                self._status("原会话和需求已核对")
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
                self.studio_ready = bool(self.plan and self.plan.get("studio") and not self.pending
                                         and not self.tool_errors
                                         and policy.identity(row) == policy.identity(self.original))
                self.stop("工具曾返回内部错误，暂停自动装配，请核对结果" if self.tool_errors else "AI 已回复，请核对效果")
            elif status == "waiting_user":
                self.stop("需要你处理，请查看收件箱")
            elif (not self.empty_retried and not self.answer.strip() and not self.pending
                  and not self.calls and not self.converting and not self.lease_owner and not self._blocked()
                  and status == "waiting_antigravity" and not row.get("execution_started")
                  and not self.allowed and not self.skipped and not self.tool_errors):
                self.empty_retried = True
                self._status("本轮空返回且未接单，正在恢复同一会话")
                self._send()
            else:
                self.stop("本轮已结束，未收到完成回执，请查看记录")

    def _track_result(self, raw, update):
        tool = raw.get("ToolName")
        args = raw.get("Arguments", {})
        if not isinstance(args, dict):
            return
        if tool == "consumer_lease" and args.get("action") in ("busy","connect"):
            self.lease_owner = args.get("session")
            if args["action"]=="busy" and policy.mark_busy(self.space,self.original,self.lease_owner):
                self._status("已接单 · 正在处理原需求")
        if tool == "feedback_ack" and args.get("id") == self.fid:
            self.lease_owner = args.get("session")
        if tool in ("convert_outfit", "conversion_status"):
            for item in update.get("content") or []:
                try:
                    result = json.loads(item["content"]["text"])
                except (ValueError, TypeError, KeyError):
                    continue
                if isinstance(result, dict) and type(result.get("running")) is bool:
                    self.converting = result["running"]
                    if result.get("output"):
                        self._status("已转换 · " + Path(result["output"]).name)
                    elif self.converting:
                        self._status("正在转换 · " + str(result.get("status") or "MochiFitter")[:80])
        if tool == "try_on":
            for item in update.get("content") or []:
                try:
                    result = json.loads(item["content"]["text"])
                except (ValueError, TypeError, KeyError):
                    continue
                if isinstance(result, dict) and result.get("preview"):
                    self._status("已另存试穿副本 · " + Path(result["preview"]).name)

    def _send(self):
        current = policy.verify(self.project, self.entry)
        if policy.identity(self.original) != policy.identity(current):
            raise ValueError("连接期间需求发生变化")
        if self.space != resolve_workbench_space(str(self.project)):
            raise ValueError("任务绑定已改变")
        policy.checkpoint(self.space, current, self.session, "submitted")
        self.sent = True
        self.expected = 4
        self._status(("已请求继续 · " if self.resume_id else "已发送，等待读取 · ") + (self.mode or "客户端默认模式"))
        self._write(id=4, method="session/prompt", params={"sessionId": self.session,
                    "prompt": [{"type": "text", "text": policy.prompt(self.project, self.fid,
                                 bool(self.resume_id or self.fresh or self.entry["status"] != "waiting_antigravity"),
                                 self.plan)}]})

    def _permission(self, num, params):
        if (not self.sent or params.get("sessionId") != self.session or num in self.pending
                or self._blocked()):
            self._write(id=num, result={"outcome": {"outcome": "cancelled"}})
            self.stop("授权上下文已失效")
            return
        call, options = params["toolCall"], params["options"]
        earlier = self.calls.get(call.get("toolCallId"), {})
        consistent = all(k not in call or call[k] == value for k, value in earlier.items())
        if consistent:
            call = {**earlier, **call}
        self.pending[num] = (call, options, time.monotonic() + self.PERMISSION_SECONDS)
        if (consistent and policy.option(options, "allow_once") and
                (policy.routine_read(call, self.project, self.files)
                 or policy.routine_query(call, self.project, self.fid, self.plan))):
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
        elif not self.sent and self.connected_at and now - self.connected_at > 120:
            self.stop("连接超时，请检查登录或服务状态")
        elif now - self.last > (1080 if self.dual else 600) or now - self.started > 7200:
            self.stop("托管超时，请核对收件箱与 Unity")
        else:
            for num, (_, _, deadline) in list(self.pending.items()):
                if now >= deadline:
                    self.decide(num, False)
            self.changed.emit()

    def _error(self, _error):
        if self.running and not self.restart_pending:
            self.stop("Antigravity 进程异常，请核对 agy CLI 和登录状态")

    def _exited(self, *_):
        if self.running:
            self._drain()
            if self.running and self.restart_pending:
                self.restart_pending = False
                self.expected = 1
                self.replay = ""
                self.buffer.clear()
                QTimer.singleShot(1500, self, lambda: self._launch((self.command, self.servers, self.plan)))
                return
            self.stop("Antigravity 提前退出，未确认执行结果")
        if self.plan and self.lease_owner and not self.converting and not self._blocked():
            try:
                policy.release_ended(self.space, self.fid, self.lease_owner)
            except (OSError, ValueError) as exc:
                self.state.notify("释放操作权失败 " + str(exc), "warn")
                self.studio_ready = False
        self.lock.unlock()
        if self.studio_ready and not self.converting and not self._blocked():
            self.studio_ready = False
            row = read_json_safe(self.space / "feedback" / (self.fid + ".json"), {})
            if row.get("status") == "addressed" and policy.identity(row) == policy.identity(self.original):
                self.state.studio_requested.emit(str(self.project), self.original)

    def stop(self, reason="已停止托管"):
        if not self.running:
            return
        self.running = False
        self.cancelled.set()
        self.timer.stop()
        if self.sent:
            try:
                policy.checkpoint(self.space, self.original, self.session,
                                  "ended" if self.expected is None else "interrupted")
            except OSError:
                reason += " · 无法更新停止状态"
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
