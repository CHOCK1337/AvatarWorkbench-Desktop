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
reply(1, {"protocolVersion": 1})
new = receive()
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
choices=[{"kind":"allow_always","optionId":"forever"},{"kind":"reject_once","optionId":"no"},
         {"kind":"allow_once","optionId":"ok"}]
def ask(num,call):
    send(id=num,method="session/request_permission",params={"toolCall":call,"options":choices,"sessionId":"s"})
    response = receive()
    assert response["id"] == num
    return response["result"]["outcome"]
call = {"toolCallId":"one","kind":"read","name":"view_file","rawInput":{"AbsolutePath":str(Path("asset.zip").resolve())}}
assert ask(51,call)["optionId"] == "ok"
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
        self.addCleanup(job.shutdown)
        self.until(lambda: 52 in job.pending)
        self.assertEqual(job.allowed, 1)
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
            d.auto.setChecked(False)
            self.assertTrue(d.managed.isHidden())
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
