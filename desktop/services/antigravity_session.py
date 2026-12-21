"""Local routing and narrow, one-shot ACP permissions for a single frozen request."""
from __future__ import annotations

import json
from pathlib import Path

from . import quick_start
from .paths import get_storage_root, read_json_safe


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


def prepare(editions, project, entry):
    if entry.get("status") != "waiting_antigravity":
        raise ValueError("只可启动尚未接收的 Antigravity 需求。")
    executable, direct = quick_start.client("antigravity")
    if not direct or not executable:
        raise ValueError("托管需要 agy CLI，请改用复制交接。")
    quick_start.verify_request(project, "antigravity", entry)
    servers = server_specs(project, editions["antigravity"]["path"])
    if not quick_start.ready(editions, "antigravity", project):
        raise ValueError("请先打开该工程，等 Unity 编译完成后重试。")
    return executable, servers


def prompt(project, fid):
    return quick_start.route_prompt(project, fid) + (
        " 本次为工作台托管的本地单次任务。只使用 awb_workbench 和 awb_unity 对应的工具。"
        "先 workbench_status 和 list_unity_instances 再核对绑定。缺少服务时立即报告，"
        "不要查找其他工程、安装插件或改动系统配置。用文件工具直接读工作台指向的技能，不用终端扫描目录。"
        "先读需求再 seen。操作前 connect、busy，结束后 disconnect。只改副本，不上传、不进游戏。"
        "常规细节自行决定，不等输入。无法执行的操作不重复申请，不使用替代命令绕过拒绝。"
        "能独立完成的部分继续，缺少必要选择或权限时用 feedback_ack 写 waiting_user 和具体原因，"
        "交还操作权并结束本轮。收到人工接管时停止。"
    )


def routine_read(call, project, files):
    """Only structured single-file reads, never infer a permission from the display text."""
    if call.get("kind") != "read" or call.get("name") not in ("view_file", "read_file"):
        return False
    raw = call.get("rawInput")
    if not isinstance(raw, dict):
        return False
    keys = set(raw) & {"AbsolutePath", "path", "file_path"}
    if len(keys) != 1 or set(raw) - keys - {"StartLine", "EndLine", "offset", "limit"}:
        return False
    name = raw[keys.pop()]
    if not isinstance(name, str) or not Path(name).is_absolute():
        return False
    file = Path(name)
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


def routine_query(call, project, fid):
    """Match exact tool identifiers and input shapes, not an agent's description."""
    name, args = call.get("name"), call.get("rawInput")
    if not isinstance(name, str) or not isinstance(args, dict):
        return False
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


def option(options, kind):
    ids = [o.get("optionId") for o in options if o.get("kind") == kind]
    if len(ids) == 1 and isinstance(ids[0], str) and ids[0] and sum(
            o.get("optionId") == ids[0] for o in options) == 1:
        return ids[0]
    return None


def permission_detail(call):
    # No HTML rendering, no persistence or clipboard copy of permission payloads.
    return json.dumps(call, ensure_ascii=False, indent=2)
