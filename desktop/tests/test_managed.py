"""ACP transport and permission tests. The subprocess below never calls a model."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "desktop"))

from PySide6.QtCore import QEventLoop, QTimer, QProcess
from PySide6.QtWidgets import QApplication, QPushButton
from shiboken6 import isValid
from qt_app.state import AppState
from qt_app.views.view_workbench import WorkbenchView
from qt_app.widgets.quick_start import QuickStartDialog
from services import antigravity_session as policy, workbench_service as wb, paths


PEER = r"""
import sys, json
from pathlib import Path
def receive():
    msg = json.loads(sys.stdin.buffer.readline())
    assert msg["jsonrpc"] == "2.0"
    return msg
def send(**fields):
    print(json.dumps(dict(jsonrpc="2.0", **fields)), flush=True)
def reply(num, result):
    send(id=num, result=result)
assert sys.argv[1:] == ["acp","--stdio"]
assert receive()["method"] == "initialize"
reply(1, {"protocolVersion": 1, "agentCapabilities":{"loadSession":True}})
new = receive()
if Path("prior").exists():
    assert new["method"] == "session/load" and new["params"]["sessionId"] == "s"
    if Path("boot-failure").exists() and not Path("retried").exists():
        Path("retried").touch()
        send(id=2,error={"code":-32603,"message":"failed to bind local listener"})
        sys.exit(0)
    send(method="session/update",params={"sessionId":"s","update":{"sessionUpdate":"user_message_chunk",
         "content":{"type":"text","text":Path("prior").read_text(encoding="utf8")}}})
    send(method="session/update",params={"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk",
         "content":{"type":"text","text":"stale response"}}})
else:
    assert new["method"] == "session/new"
assert Path(new["params"]["cwd"]) == Path.cwd()
assert [s["name"] for s in new["params"]["mcpServers"]] == ["awb_workbench", "awb_unity"]
mode = Path("mode").read_text()
reply(2, {"sessionId": "s", "modes": {"currentModeId":"default","availableModes":[{"id":mode}]}})
if mode != "default":
    assert receive()["params"] == {"sessionId":"s","modeId":mode}
    reply(3, {})
turn = receive()
assert turn["method"] == "session/prompt" and "private note" not in str(turn)
if Path("prior").exists():
    assert "中断位置" in turn["params"]["prompt"][0]["text"]
Path("prior").write_text(turn["params"]["prompt"][0]["text"], encoding="utf8")
choices=[{"kind":"allow_always","optionId":"forever"},{"kind":"reject_once","optionId":"no"},
         {"kind":"allow_once","optionId":"ok"}]
def ask(num,call):
    send(id=num,method="session/request_permission",params={"toolCall":call,"options":choices,"sessionId":"s"})
    response = receive()
    assert response["id"] == num
    return response["result"]["outcome"]
call = {"toolCallId":"one","kind":"read","name":"view_file","rawInput":{"AbsolutePath":str(Path("asset.zip").resolve())}}
assert ask(51,call)["optionId"] == "ok"
if new["method"] == "session/load":
    for n, server, tool in [(53,"awb_workbench_e6b5aa7b","workbench_status"),
                            (54,"awb_unity_bcb14ed3","list_unity_instances")]:
        send(method="session/update",params={"sessionId":"s","update":{"sessionUpdate":"tool_call",
             "toolCallId":str(n),"name":"call_mcp_tool","kind":"execute","rawInput":{
             "ServerName":server,"ToolName":tool,"Arguments":{}}}})
        assert ask(n,{"toolCallId":str(n)})["optionId"] == "ok"
decision = ask(52,{"toolCallId":"two","kind":"execute","title":"Read: asset.zip","rawInput":{"command":"echo test"}})
Path("decision.json").write_text(json.dumps(decision))
if decision["outcome"] == "cancelled":
    assert receive()["method"] == "session/cancel"
    sys.exit(0)
send(method="session/update",params={"sessionId":"s","update":{"sessionUpdate":"agent_message_chunk",
     "content":{"type":"text","text":"需要选择"}}})
reply(4,{"stopReason":"end_turn"})
"""


class ManagedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.p = self.root / "工程 A"
        (self.p / "Assets").mkdir(parents=True)
        (self.p / "ProjectSettings").mkdir()
        (self.p / "ProjectSettings/ProjectVersion.txt").touch()
        self.asset = self.p / "asset.zip"
        self.asset.write_bytes(b"test")
        env = patch.dict(os.environ, AW_STORAGE_ROOT=str(self.root / "store"),
                         AW_DESKTOP_DATA_ROOT=str(self.root / "data"))
        env.start()
        self.addCleanup(env.stop)
        self.state = AppState(ROOT, default_project=str(self.p))
        self.file = {"path": str(self.asset), "name": "body", "id": "x", "category": "素体",
                     "size_bytes": 4, "mtime_ns": self.asset.stat().st_mtime_ns}
        self.entry = wb.create_feedback(str(self.p), self.state.allowlist, message="private note",
                                        selected_resources=[self.file], host="antigravity")["entry"]

    def until(self, test):
        for _ in range(200):
            if test():
                return
            loop = QEventLoop()
            QTimer.singleShot(20, loop.quit)
            loop.exec()
        job = self.state.managed(self.p)
        self.fail(str(job.log if job else None))

    def launch(self, mode="accept-edits"):
        (self.p / "mode").write_text(mode)
        exe = self.root / "peer.py"
        exe.write_text(PEER, encoding="utf-8")
        fake = ([sys.executable, str(exe)], [{"name":"awb_workbench"}, {"name":"awb_unity"}])
        with patch.object(policy, "prepare", return_value=fake):
            self.state.start_managed(self.p, self.entry)
        job = self.state.managed(self.p)
        self.addCleanup(lambda: job.shutdown() if isValid(job) else None)
        self.until(lambda: 52 in job.pending)
        self.assertEqual(job.allowed, 3 if job.resume_id else 1)
        self.assertEqual(job.mode, mode)
        return job

    def test_unattended_timeout_is_skip_not_accept_or_success(self):
        job = self.launch()
        with self.assertRaises(ValueError):
            self.state.start_managed(self.p, self.entry)
        call, options, _ = job.pending[52]
        job.pending[52] = (call, options, time.monotonic()-1)
        job._tick()
        self.until(lambda: job.proc.state() == QProcess.NotRunning)
        self.assertEqual(json.loads((self.p / "decision.json").read_text())["optionId"], "no")
        self.assertEqual(job.skipped, 1)
        self.assertEqual(job.answer, "需要选择")
        self.assertIn("未收到完成回执", job.status)

    def test_reopen_after_interrupt_restores_same_task_and_rechecks_lease(self):
        job = self.launch()
        job.stop()
        self.until(lambda: job.proc.state() == QProcess.NotRunning)
        path = job.space / "feedback" / (job.fid+".json")
        saved = paths.read_json_safe(path)
        saved.update(status="processing_feedback", execution_started=True, reply="保留已导入的衣装")
        paths.atomic_write_json(path, saved)
        self.state = AppState(ROOT, default_project=str(self.p))
        self.entry = wb.get_workbench_state(str(self.p), self.state.allowlist)["feedback"][0]
        self.assertTrue(self.entry["has_session"])
        with self.assertRaises(ValueError):
            policy.quick_start.verify_request(self.p, "antigravity", self.entry)
        wb.set_lease(str(self.p), "takeover")
        with self.assertRaisesRegex(ValueError, "交回 AI"):
            self.state.start_managed(self.p, self.entry)
        wb.set_lease(str(self.p), "return_ai")
        (self.p/"boot-failure").touch()
        resumed = self.launch()
        self.assertEqual(resumed.resume_id, "s")
        self.assertTrue(resumed.retried_load)
        self.assertNotIn("stale response", resumed.answer)
        self.assertEqual(saved, paths.read_json_safe(path))
        self.assertEqual(len(list(path.parent.glob("*.json"))), 1)

    def test_wrong_history_blocks_without_new_session_or_prompt(self):
        job = self.launch()
        job.stop()
        self.until(lambda: job.proc.state() == QProcess.NotRunning)
        (self.p/"prior").write_text("different project and feedback")
        fake = ([sys.executable, str(self.root/"peer.py")], [{"name":"awb_workbench"}, {"name":"awb_unity"}])
        with patch.object(policy, "prepare", return_value=fake):
            self.state.start_managed(self.p, self.entry)
        restored = self.state.managed(self.p)
        self.addCleanup(restored.shutdown)
        self.until(lambda: not restored.running)
        self.assertIn("未匹配", restored.status)
        self.assertFalse(restored.sent)

    def test_legacy_continue_uses_original_request_not_a_new_empty_row(self):
        for text in ("后补说明", "继续"):
            wb.create_feedback(str(self.p), self.state.allowlist, message=text, host="antigravity")
        view = WorkbenchView(self.state)
        self.addCleanup(view.close)
        view._data = wb.get_workbench_state(str(self.p), self.state.allowlist)
        view._host_combo.setCurrentIndex(view._host_combo.findData("antigravity"))
        view._msg_edit.setPlainText("继续")
        with patch.object(view, "_start_run", return_value=True) as start:
            view._send_feedback()
        self.assertEqual(start.call_args.args[0]["id"], self.entry["id"])
        self.assertEqual(len(wb.get_workbench_state(str(self.p), self.state.allowlist)["feedback"]), 3)
        self.assertFalse(policy.resumable(dict(self.entry, status="addressed")))
        self.assertFalse(policy.resumable(dict(self.entry, stale_relative_to_current=True)))
        self.assertTrue(policy.resumable(dict(self.entry, status="waiting_user")))
        another = dict(self.entry, id="a"*32)
        self.assertEqual(len(policy.continuation_targets([self.entry,another])), 2)

    def test_resume_refuses_changed_snapshot_or_source(self):
        job = self.launch()
        job.stop()
        self.until(lambda: job.proc.state() == QProcess.NotRunning)
        raw = paths.read_json_safe(job.space/"feedback"/(job.fid+".json"))
        with self.assertRaisesRegex(ValueError, "不匹配"):
            policy.previous_session(job.space, dict(raw, assembly={"changed":True}))
        self.asset.write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError, "素材已改变"):
            self.state.start_managed(self.p, self.entry)

    def test_1_6_1_structured_mcp_replay_and_path(self):
        def query(server, method, **args):
            return policy.routine_query({"name":"call_mcp_tool","kind":"execute","rawInput":{
                "Arguments":args,"ServerName":server,"ToolName":method}}, self.p, "source")
        self.assertTrue(query("awb_workbench_e6b5aa7b","workbench_status"))
        self.assertTrue(query("awb_unity_bcb14ed3","list_unity_instances",comment="read"))
        self.assertFalse(query("awb_workbench_e6b5aa7b","feedback_read",id="other"))
        self.assertFalse(query("awb_workbench_e6b5aa7b","feedback_ack",id="source"))
        self.assertFalse(query("awb_unity_bcb14ed3","execute_editor_command"))
        self.assertFalse(query("awb_unity_spoof","list_unity_instances"))
        self.assertTrue(policy.routine_read({"kind":"read","name":"read_file","rawInput":{
            "Path":("/" if os.name=="nt" else "") + self.asset.as_posix()}},self.p,{self.asset}))

    def test_cancel_during_editor_start_never_dispatches(self):
        import threading
        stopped = threading.Event()
        def compiling(*args):
            stopped.set()
            return False
        with patch.object(policy, "server_specs", return_value=[]), \
             patch.object(policy.quick_start, "client", return_value=(["agy.exe"],True)), \
             patch.object(policy.quick_start, "launch_unity") as launch, \
             patch.object(policy.quick_start, "ready", side_effect=compiling):
            with self.assertRaisesRegex(ValueError, "停止等待"):
                policy.prepare(self.state.editions,self.p,self.entry,stopped)
            launch.assert_called_once_with(self.p)

    def test_takeover_cancels_pending_and_never_allows_stale_click(self):
        job = self.launch("auto")
        wb.set_lease(str(self.p), "takeover")
        job.decide(52, True)
        self.until(lambda: job.proc.state() == QProcess.NotRunning)
        self.assertEqual(json.loads((self.p / "decision.json").read_text()), {"outcome":"cancelled"})
        self.assertTrue(wb._lease_info(job.space)["user_editing"])

    def test_view_once_and_record(self):
        view = WorkbenchView(self.state)
        self.addCleanup(view.close)
        view.show()
        job = self.launch("default")
        self.assertTrue(view._monitor.isVisible())
        self.assertEqual(view._run_detail.text(), "审阅")
        def approve():
            buttons = self.app.activeModalWidget().findChildren(QPushButton)
            next(b for b in buttons if b.text() == "仅允许这一次").click()
        QTimer.singleShot(60, approve)
        view._run_detail.click()
        self.until(lambda: job.proc.state() == QProcess.NotRunning)
        self.assertEqual(json.loads((self.p / "decision.json").read_text())["optionId"], "ok")
        self.assertFalse(view._stop_run.isVisible())

    def test_only_eligible_clients_have_a_monitor_option(self):
        self.state.toggle_staged_resource(self.file)
        with patch.object(policy.quick_start, "client", return_value=(["agy.exe"], True)):
            d = QuickStartDialog(self.state)
            self.addCleanup(d.close)
            d.hosts.setCurrentIndex(d.hosts.findData("antigravity"))
            self.assertFalse(d.managed.isHidden())
            d.auto_fit.setChecked(True)
            d.studio.setChecked(True)
            self.assertFalse(d.team.isHidden())
            d.team.setChecked(True)
            d.studio.setChecked(False)
            self.assertTrue(d.team.isHidden())
            d.studio.setChecked(True)
            d.auto.setChecked(False)
            self.assertTrue(d.managed.isHidden())
            self.assertTrue(d.team.isHidden())
            d.auto.setChecked(True)
            d.hosts.setCurrentIndex(d.hosts.findData("codex"))
            self.assertTrue(d.managed.isHidden())

    def test_read_scope_and_no_persistent_or_duplicate_choice(self):
        guide = self.p / ".agents/plugins/vrchat-avatar-workbench/README.md"
        guide.parent.mkdir(parents=True)
        guide.touch()
        def safe(file, **extra):
            return policy.routine_read(dict(name="read_file", kind="read",
                rawInput={"path":str(file), **extra}), self.p, {self.asset})
        self.assertTrue(safe(guide))
        self.assertTrue(safe(self.asset))
        self.assertFalse(safe(guide, command="do something else"))
        self.assertFalse(safe(self.p / "ProjectSettings/ProjectVersion.txt"))
        self.assertFalse(safe(guide.parent / "../vrchat-avatar-workbench/README.md"))
        self.assertFalse(policy.routine_read({"title":"view_file","kind":"read"}, self.p, {self.asset}))
        choices = [{"kind":"allow_always","optionId":"same"}]
        self.assertIsNone(policy.option(choices, "allow_once"))
        choices.append({"kind":"allow_once","optionId":"same"})
        self.assertIsNone(policy.option(choices, "allow_once"))

    def test_bad_registration_does_not_run_a_custom_command(self):
        cfg = self.p / ".avatar-workbench-antigravity/connection.json"
        py = self.root / "runtime/python/python.exe"
        py.parent.mkdir(parents=True)
        py.touch()
        rows = {"awb_workbench":{"command":str(py), "args":["-c","custom"]}}
        paths.atomic_write_json(cfg, dict(format="avatar-workbench-antigravity-connection-v1",
            project=str(self.p), package_root=str(self.root), storage_root=str(paths.get_storage_root()),
            mcp_servers=rows))
        paths.atomic_write_json(self.p / ".agents/mcp_config.json", {"mcpServers":rows})
        with self.assertRaisesRegex(ValueError, "awb_workbench"):
            policy.server_specs(self.p, self.root)

    def test_query_scope_is_exact_and_no_editor_commands(self):
        def query(name, **args):
            return policy.routine_query({"name":name, "rawInput":args}, self.p, "the-id")
        self.assertTrue(query("mcp__awb_workbench__feedback_read", id="the-id"))
        self.assertFalse(query("mcp__awb_workbench__feedback_read", id="unrelated"))
        self.assertTrue(query("mcp_awb_workbench_context_select", project=str(self.p)))
        self.assertFalse(query("mcp_awb_workbench_context_select", project=str(self.p), binding="other"))
        self.assertTrue(query("mcp_awb_unity_list_unity_instances", comment="read"))
        self.assertFalse(query("mcp_awb_unity_execute_editor_command", code="anything"))
        self.assertFalse(query("mcp_fake_workbench_status"))
