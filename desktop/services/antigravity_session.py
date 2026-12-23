"""Local routing and narrow, one-shot ACP permissions for a single frozen request."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time

from . import quick_start, mochi
from .paths import (atomic_write_json, get_storage_root, is_unity_running, read_json_safe,
                    resolve_binding, resolve_workbench_space, utc_now_iso)


OPEN_STATUSES = {"waiting_antigravity", "seen", "accepted", "processing_feedback", "waiting_user"}


def is_continue(message):
    return message.strip().rstrip("。！!.").lower() in {"继续", "继续改模", "继续上次", "恢复上次", "resume"}


def matches_route(text, project, fid):
    return (f"确认工程 {project}，通过 feedback_read 读取 ID {fid} " in text)


def continuation_note(row):
    return (row.get("host") == "antigravity" and is_continue(row.get("message", ""))
            and not row.get("selected_resources") and not row.get("image")
            and not row.get("selected_product_references"))


def resumable(row):
    return (row.get("host") == "antigravity" and row.get("status") in OPEN_STATUSES
            and not row.get("stale_relative_to_current") and not continuation_note(row))


def continuation_targets(rows):
    # A newer text-only addendum is not a replacement for the outfit task.
    eligible = [row for row in rows if resumable(row)]
    tasks = [row for row in eligible if row.get("selected_resources") or row.get("image")
             or row.get("candidate") or row.get("has_session") or row.get("status") != "waiting_antigravity"]
    return tasks or eligible


def identity(row):
    # Progress, lease owner and reply change during a turn. Frozen inputs must not.
    fields = ("id", "host", "project_path", "task_path", "task_id", "task_revision", "candidate",
              "target", "message", "fit_mode", "selected_resources", "selected_product_references",
              "selected_source_references", "assembly", "image", "rect", "pixel_rect", "created_at")
    data = json.dumps({k: row.get(k) for k in fields}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(data.encode("utf8")).hexdigest()


def checkpoint_path(space, fid):
    if not re.fullmatch(r"[0-9a-f]{32}", fid):
        raise ValueError("无效的任务编号")
    return space / "managed" / (fid + ".json")


def checkpoint(space, row, session, phase):
    atomic_write_json(checkpoint_path(space, row["id"]), {
        "format": "awb-acp-v1", "id": row["id"], "session": session, "identity": identity(row),
        "phase": phase, "updated_at": utc_now_iso()})


def previous_session(space, row):
    path = checkpoint_path(space, row["id"])
    if not path.exists():
        return ""
    saved = read_json_safe(path, {})
    if (not isinstance(saved, dict) or saved.get("format") != "awb-acp-v1"
            or saved.get("id") != row["id"] or saved.get("identity") != identity(row)
            or not isinstance(saved.get("session"), str) or not saved["session"]):
        raise ValueError("原会话与当前需求不匹配，已停止恢复。请核对素材和任务。")
    return saved["session"]


def release_ended(space, fid, owner):
    """Release only a stopped client's matching, acknowledged request. Never take over another task."""
    from .workbench_service import operation_lock
    if not owner or not re.fullmatch("antigravity-[a-f0-9]{32}", owner):
        return False
    with operation_lock(space):
        row = read_json_safe(space/"feedback"/(fid + ".json"), {})
        lease = read_json_safe(space/"consumer.json", {})
        if (row.get("consumer_session") != owner or lease.get("session") != owner
                or not lease.get("active") or row.get("id") != fid):
            return False
        stamp = utc_now_iso()
        lease.update(active=False, busy=False, updated_at=stamp, expires_at=stamp)
        atomic_write_json(space/"consumer.json", lease)
        return True


def mark_busy(space, row, owner):
    """Reflect a busy acknowledgement before feedback_ack, only for this request."""
    from .workbench_service import operation_lock, _lease_info
    if not isinstance(owner,str) or not re.fullmatch("antigravity-[a-f0-9]{32}",owner):
        return False
    with operation_lock(space):
        lease = _lease_info(space)
        path = space/"feedback"/(row["id"]+".json")
        current = read_json_safe(path,{})
        if (lease["user_editing"] or lease["consumer_session"] != owner or not lease["consumer_busy"]
                or current.get("status") not in OPEN_STATUSES or identity(current) != identity(row)
                or current.get("consumer_session") not in (None,"",owner)):
            return False
        current.update(execution_started=True,consumer_session=owner,status="processing_feedback",updated_at=utc_now_iso())
        atomic_write_json(path,current)
        return True


def verify(project, entry):
    if not resumable(entry):
        raise ValueError("请在收件箱选择尚未完成的原任务。")
    row = quick_start.verify_request(project, "antigravity", entry, resume=True)
    current = read_json_safe(resolve_binding(str(project)), {})
    if row.get("task_id") and row["task_id"] != (current.get("task_id") or current.get("id")):
        raise ValueError("工程已切换任务，请切回原任务再继续。")
    if row.get("task_revision") is not None and row["task_revision"] != current.get("revision"):
        raise ValueError("任务版本已有更新，请核对当前候选。")
    if entry.get("request_identity") and entry["request_identity"] != identity(row):
        raise ValueError("需求已更新，请刷新后重试。")
    return row


def server_specs(project, root):
    """Only launch the two bundled runtimes. Never execute a project-supplied command."""
    project, root = Path(project).resolve(), Path(root).resolve()
    config = project / ".avatar-workbench-antigravity/connection.json"
    conn = read_json_safe(config, {})
    workspace = read_json_safe(project / ".agents/mcp_config.json", {})
    if (conn.get("format") != "avatar-workbench-antigravity-connection-v1"
            or config.resolve() != config
            or Path(conn.get("project", "")) != project
            or Path(conn.get("package_root", "")) != root
            or Path(conn.get("storage_root", "")).resolve() != get_storage_root().resolve()):
        raise ValueError("工程接入位置不匹配，请用当前安装目录重新接入 Antigravity。")
    specs = []
    for name, exe, args in [
        ("awb_workbench", root / "runtime/python/python.exe",
         ["-B", str(root / "adapter/workbench_mcp.py"), "--config", str(config)]),
        ("awb_unity", root / "runtime/node/node.exe", [str(root / "runtime/unity-mcp/build/index.js")]),
    ]:
        row = workspace.get("mcpServers", {}).get(name) or {}
        if (row != conn.get("mcp_servers", {}).get(name) or not exe.is_file()
                or row.get("command") != str(exe) or row.get("args") != args):
            raise ValueError(f"{name} 注册与工作台不一致，请在工程管理中修复接入。")
        specs.append({"name": name, "command": str(exe), "args": args, "env": []})
    return specs


def prepare(editions, project, entry, cancelled=None):
    executable, direct = quick_start.client("antigravity")
    if not direct or not executable:
        raise ValueError("托管需要 agy CLI，请改用复制交接。")
    verify(project, entry)
    servers = server_specs(project, editions["antigravity"]["path"])
    if cancelled is not None and not is_unity_running(project) and not cancelled.is_set():
        quick_start.launch_unity(project)
    deadline = time.monotonic() + 480
    dual = ((entry.get("assembly") or {}).get("fitting") or {}).get("team")
    interrupted = 0
    while cancelled is None or not cancelled.is_set():
        if dual:
            from .unity_dialogs import defer_update
            try:
                link = mochi.binding(Path(project).resolve())
            except ValueError:
                link = None
            if link and defer_update(project, link):
                time.sleep(1)
        try:
            ready = quick_start.ready(editions, "antigravity", project)
        except ValueError as exc:
            if (not dual or interrupted >= 3 or not any(s in str(exc).lower()
                    for s in ("fetch failed", "econnreset", "econnrefused", "timed out"))):
                raise
            interrupted += 1
            ready = False
        if ready:
            verify(project, entry)
            return executable, servers
        if cancelled is None or time.monotonic() >= deadline:
            raise ValueError("Unity 尚未就绪，请检查编译和连接后点继续。")
        cancelled.wait(5)
    raise ValueError("已停止等待 Unity")


def prompt(project, fid, continuing=False, plan=None):
    tools = "awb_workbench、awb_unity 和 awb_mochi" if plan and plan["outfits"] else "awb_workbench 和 awb_unity"
    return quick_start.route_prompt(project, fid) + (
        f" 本次为工作台托管的本地单次任务。只使用 {tools} 对应的工具。"
        "先 workbench_status 和 list_unity_instances 再核对绑定。缺少服务时立即报告，"
        "不要查找其他工程、安装插件或改动系统配置。用文件工具直接读工作台指向的技能，不用终端扫描目录。"
        "重读原需求，首次读取才标记 seen。操作前 connect、busy，结束后 disconnect。只改副本，不上传、不进游戏。"
        "常规细节自行决定，不等输入。无法执行的操作不重复申请，不使用替代命令绕过拒绝。"
        "能独立完成的部分继续，缺少必要选择或权限时用 feedback_ack 写 waiting_user 和具体原因，"
        "交还操作权并结束本轮。收到人工接管时停止。"
    ) + ((" 本次从中断位置继续。重新获取当前进程的 consumer_session，不沿用旧租约或授权。"
          "按原 ID 重读需求、回执和素材清单，先检查 Unity 当前场景、已导入文件和候选，"
          "保留手工修正，只做未完成步骤，禁止重复导入、重复创建或覆盖原有对象。"
          "如之前已有进度，不要把状态重置为 seen。") if continuing else "") + mochi.instruction(plan)


def routine_read(call, project, files):
    """Only structured single-file reads, never infer a permission from the display text."""
    if call.get("kind") != "read" or call.get("name") not in ("view_file", "read_file"):
        return False
    raw = call.get("rawInput")
    if not isinstance(raw, dict):
        return False
    keys = set(raw) & {"AbsolutePath", "Path", "path", "file_path"}
    if len(keys) != 1 or set(raw) - keys - {"StartLine", "EndLine", "offset", "limit", "ImageOptions"}:
        return False
    name = raw[keys.pop()]
    if isinstance(name, str) and re.match(r"^/[A-Za-z]:/", name):
        name = name[1:]
    if not isinstance(name, str) or not Path(name).is_absolute():
        return False
    file = Path(name)
    if "ImageOptions" in raw:
        opts = raw["ImageOptions"]
        if (file not in files or file.suffix.lower() not in {".jpg",".jpeg",".png",".webp"}
                or not isinstance(opts, dict) or set(opts) != {"MediaResolution"}
                or opts["MediaResolution"] not in ("low", "medium", "high")):
            return False
    if file.drive.startswith("\\\\") or ":" in name[len(file.drive):] or ".." in file.parts:
        return False
    plugin = project / ".agents/plugins/vrchat-avatar-workbench"
    documented = file.is_relative_to(plugin) and file.suffix.lower() in {".md", ".txt"}
    if not documented and file not in files:
        return False
    try:
        return file.resolve(strict=True) == file and file.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


def routine_query(call, project, fid, plan=None):
    """Match exact tool identifiers and input shapes, not an agent's description."""
    name, args = call.get("name"), call.get("rawInput")
    if not isinstance(name, str) or not isinstance(args, dict):
        return False
    if name == "call_mcp_tool":
        if set(args) != {"ServerName", "ToolName", "Arguments"}:
            return False
        server = re.fullmatch(r"(awb_workbench|awb_unity|awb_mochi)(?:_[a-f0-9]{8})?", str(args["ServerName"]))
        if not server or not isinstance(args["Arguments"], dict):
            return False
        name, args = f"mcp__{server[1]}__{args['ToolName']}", args["Arguments"]
    direct = re.fullmatch(r"mcp_(awb_(?:workbench|mochi|unity))_([a-z_]+)", name)
    if direct:
        name = f"mcp__{direct[1]}__{direct[2]}"
    if "toolSummary" in args:
        if not isinstance(args["toolSummary"], str):
            return False
        args = {k:v for k,v in args.items() if k != "toolSummary"}
    if plan and plan["fid"] == fid and Path(plan["link"]["project"]) == project:
        if _fit_action(name, args, plan):
            return True
    for server, tool, expected in (
        ("awb_workbench", "workbench_status", {}),
        ("awb_workbench", "context_select", {"project": str(project)}),
        ("awb_workbench", "task_read", {}),
        ("awb_workbench", "feedback_read", {"id": fid}),
        ("awb_unity", "list_unity_instances", {}),
    ):
        if name in (f"mcp__{server}__{tool}", f"mcp_{server}_{tool}"):
            return args == expected or (tool == "list_unity_instances" and set(args) == {"comment"}
                                        and isinstance(args["comment"], str))
    return False


def _fit_action(name, args, plan):
    """Only the bound bridge accepts the active consumer id and owns the lease checks."""
    session = args.get("session")
    client = isinstance(session, str) and re.fullmatch("antigravity-[0-9a-f]{32}", session)
    if name == "mcp__awb_workbench__feedback_read":
        return (set(args) == {"id", "include_addressed"} and args["id"] == plan["fid"]
                and type(args["include_addressed"]) is bool)
    if name == "mcp__awb_workbench__consumer_lease":
        seconds = args.get("seconds", 300)
        return bool(client and not set(args) - {"action", "seconds", "session"}
                    and args.get("action") in ("connect", "busy", "idle", "disconnect")
                    and type(seconds) is int and 10 <= seconds <= 3600)
    if name == "mcp__awb_workbench__feedback_ack":
        return bool(client and not set(args) - {"id", "status", "session", "note", "observations"}
                    and args.get("id") == plan["fid"] and isinstance(args.get("note"), str)
                    and args.get("status") in ("seen", "accepted", "processing_feedback", "waiting_user", "addressed"))
    if name == "mcp__awb_mochi__list_outfits":
        return bool(plan["outfits"]) and not args
    if name in ("mcp__awb_mochi__convert_outfit", "mcp__awb_mochi__conversion_status", "mcp__awb_mochi__try_on"):
        return bool(client and set(args) == {"index", "session"} and type(args["index"]) is int
                    and 0 <= args["index"] < len(plan["outfits"]))
    if args.get("instance") != plan["link"]["instance"] or not isinstance(args.get("comment", ""), str):
        return False
    if name in ("mcp__awb_unity__get_editor_state", "mcp__awb_unity__select_unity_instance"):
        return not set(args) - {"instance", "comment"}
    if name == "mcp__awb_unity__get_logs":
        types = args.get("types", [])
        return (not set(args) - {"instance", "comment", "count", "types"}
                and isinstance(types, list) and len(types) <= 5
                and all(t in ("Log", "Warning", "Error", "Exception", "Assert") for t in types)
                and type(args.get("count")) is int and 1 <= args["count"] <= 100)

    if name == "mcp__awb_unity__take_screenshot":
        return (not set(args) - {"instance", "camera", "width", "height", "format", "comment"}
                and args.get("camera") == "scene" and args.get("format", "png") in ("png", "jpg")
                and all(type(args.get(k, 1)) is int and 0 < args.get(k, 1) <= 2048 for k in ("width", "height")))
    return False


def failed_result(update):
    if update.get("status") == "failed":
        return True
    payloads = [update.get("rawOutput")]
    for item in update.get("content") or []:
        try:
            payloads.append(json.loads(item["content"]["text"]))
        except (ValueError, KeyError, TypeError):
            continue
    return any(isinstance(r, dict) and (r.get("isError") is True or r.get("executionSuccess") is False
               or bool(r.get("errorDetails")) or bool(r.get("errors"))) for r in payloads)


def option(options, kind):
    ids = [o.get("optionId") for o in options if o.get("kind") == kind]
    if len(ids) == 1 and isinstance(ids[0], str) and ids[0] and sum(
            o.get("optionId") == ids[0] for o in options) == 1:
        return ids[0]
    return None


def permission_detail(call):
    # No HTML rendering, no persistence or clipboard copy of permission payloads.
    return json.dumps(call, ensure_ascii=False, indent=2)
