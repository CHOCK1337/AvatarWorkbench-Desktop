"""Start a local assembly using the same installers, lease and feedback as the studio."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

from . import ops_service as ops, project_template, workbench_service as wb
from .paths import (EDITION_LABELS, find_bundled_python, is_unity_project, is_unity_running,
                    normalize_path_key, read_json_safe, read_unity_version, resolve_binding,
                    resolve_workbench_space, get_storage_root)


def selected_files(resources):
    result = []
    seen = set()
    for item in resources:
        file = Path(item["path"])
        if not file.is_absolute() or not file.is_file():
            raise ValueError(f"请移除或重新选择找不到的素材 {file.name}")
        key = normalize_path_key(str(file.resolve()))
        if key in seen:
            continue
        seen.add(key)
        stat = file.stat()
        entry = dict(item, size_bytes=stat.st_size, mtime_ns=stat.st_mtime_ns)
        if file.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(file) as archive:
                    options = [n for n in archive.namelist() if n.lower().endswith(".unitypackage")]
                entry.update(package_candidates=options[:32], package_count=len(options))
            except zipfile.BadZipFile as exc:
                raise ValueError(f"无法读取压缩包 {file.name}，请检查文件。") from exc
        result.append(entry)
    if sum(r.get("category") == "素体" for r in result) > 1:
        raise ValueError("一次改模只选一个目标素体。请移除多余的素体后重试。")
    return result


def check_available(project):
    lease = wb._lease_info(resolve_workbench_space(str(project)))
    if lease["user_editing"]:
        raise ValueError("你正在操作这个工程。请先在改模工作台点「交回 AI」。")
    if lease["consumer_active"]:
        raise ValueError("已有 AI 持有操作权。若原会话已中断，请点「我来操作」，等待写入结束后点「交回 AI」再继续。")


def _error(report):
    issues = report.get("stages", {}).get("routing", {}).get("issues")
    if issues:
        return "请保存并关闭 Unity 后重新接入，核对任务绑定。" + " / ".join(issues)
    return (report.get("error") or report.get("raw_output") or "请在工程管理中查看诊断。")[:500]


def connect(editions, host, project, dsh_profile="desktop"):
    project = Path(project).resolve()
    if not is_unity_project(project) or not (project / "Packages/manifest.json").is_file():
        raise ValueError("请选择包含 Assets、Packages 和 ProjectSettings 的 Unity 工程。")
    manifest = read_json_safe(project / "Packages/manifest.json", {})
    if (not (project / "Packages/com.vrchat.avatars/package.json").is_file()
            and "com.vrchat.avatars" not in manifest.get("dependencies", {})):
        raise ValueError("工程尚未安装 VRChat Avatars SDK，请先在 VCC 恢复依赖。")
    check_available(project)
    info = editions[host]
    install = ops._inspect_edition_install(project, host, info)
    if not is_unity_running(project):
        for apply in (False, True):
            report = ops.run_setup(editions, host, str(project), apply=apply, dsh_profile=dsh_profile)
            if report["exit_code"] or not report["summary"]:
                raise ValueError("接入失败，已保留工程。\n" + _error(report))
        install = ops._inspect_edition_install(project, host, info)
    if not install["installed"]:
        raise ValueError("首次接入需要保存并关闭这个 Unity 工程，再点重试。")
    config = read_json_safe(Path(install["config_path"]), {})
    if (Path(config.get("project", "")).resolve() != project or
            Path(config.get("storage_root", "")).resolve() != get_storage_root().resolve() or
            (host == "dsh" and config.get("profile") != dsh_profile)):
        raise ValueError("当前连接与目标工程或配置不一致，请保存并关闭该工程后重试。")
    doctor = ops.run_doctor(editions, host, project_path=str(project), no_unity=True)
    if (doctor["report_status"] != "MCP_PROTOCOL_PASSED_UNITY_NOT_CHECKED" or
            doctor["exit_code"] or Path(doctor.get("project") or "").resolve() != project):
        raise ValueError("MCP 预检失败，请核对工程管理中的接入状态。\n" + _error(doctor))
    return config


def launch_unity(project):
    if is_unity_running(project):
        return
    editor = project_template.editor_for(project)
    if not editor:
        raise ValueError(f"未找到 Unity {read_unity_version(project)}。请从 Unity Hub 打开本工程后重试。")
    env = os.environ.copy()
    if env.get("ProgramData"):
        env.setdefault("ALLUSERSPROFILE", env["ProgramData"])
    env.setdefault("HOME", str(Path.home()))
    subprocess.Popen([str(editor), "-projectPath", str(project)], cwd=project, env=env)


def ready(editions, host, project):
    check_available(project)
    report = ops.run_doctor(editions, host, project_path=str(project), no_unity=False)
    if Path(report.get("project") or "").resolve() != Path(project).resolve():
        raise ValueError("诊断返回的工程不匹配，已停止启动客户端。")
    stages = report["stages"]
    live = stages.get("workbench_loaded", {})
    if live.get("project") and Path(live["project"]).resolve() != Path(project).resolve():
        raise ValueError("Unity 当前实例与所选工程不一致。")
    if live.get("playing"):
        raise ValueError("请结束 Unity 播放模式后重试。")
    if report["report_status"] in ("MCP_AND_UNITY_READY_SESSION_NOT_TESTED", "CONNECTION_READY"):
        return (report["exit_code"] == 0 and stages.get("unity_project", {}).get("status") == "PASS"
                and live.get("status") == "PASS" and bool(live.get("project")))
    if report["report_status"] == "NEEDS_ATTENTION":
        failed = [k for k, s in stages.items() if s.get("status") == "FAIL"]
        if not failed:
            return False
        raise ValueError("检查未通过，请在工程管理复查 " + "、".join(failed))
    error = report.get("error") or ""
    if (stages.get("unity_project", {}).get("status") == "PASS" and
            ("timed out" in error.lower() or error == "UNITY_READ_ONLY_PROBE_FAILED")):
        return False  # Unity can register the bridge before the first asset import finishes.
    raise ValueError("Unity 诊断失败，可在编译结束后重试。\n" + _error(report))


def optimization_plan(editions, host, enabled):
    info = editions[host]
    root = Path(info["path"])
    script = root / "skills/assemble-vrchat-avatar/scripts/optimization.py"
    request = {"operation": "assemble", "delivery": "local",
               "optimization": {"mode": "auto" if enabled else "off", "textures": "preserve"}}
    with tempfile.TemporaryDirectory(prefix="awb-plan-") as folder:
        path = Path(folder) / "request.json"
        path.write_text(json.dumps(request), encoding="utf-8")
        rc, out, err = ops._run_subprocess(
            [find_bundled_python({host: info}), "-B", str(script), "plan", "--input", str(path)], root, timeout=12)
    if rc:
        raise ValueError("优化计划生成失败。\n" + (err or out)[:300])
    return json.loads(out)


def save_request(editions, project, host, allowlist, files, refs, note, optimize, fitting=None):
    check_available(project)
    plan = optimization_plan(editions, host, optimize)
    check_available(project)
    target = next((r for r in files if r.get("category") == "素体"), None)
    instructions = [
        "以所选素体为目标。" if target else "使用工程内当前明确选中的角色，目标不唯一时交还给我选择。",
        "先核对所选文件和依赖，在副本上装配。压缩包只取匹配的版本，商品链接只作参考。",
        "优先原生适配，其次使用匹配的 MochiFitter Profile，否则用网格和权重适配。"
        "检查袖口、鞋头、形态键和动骨，验证换装菜单两轮及姿势恢复。",
        "装配完成后按 assembly.optimization 执行一次保守优化，保留原贴图、表情、菜单与动骨，复查并报告实测结果。"
        if optimize else "本次不做额外性能优化。",
        "只做本地交付，不进游戏、不上传。需要我操作时回写 waiting_user 并交还控制权。",
    ]
    assembly = {"target_id": target["id"] if target else None, "optimization": plan,
                "delivery": "local", "client_test": False, "upload": False}
    if fitting:
        assembly["fitting"] = fitting
        if fitting.get("studio"):
            instructions[3] = "桌面端将负责试穿回执中衣装的装配、菜单、局部修正、预算检查和本地验收。不要重复建立衣柜，勿改写试穿源。"
        instructions.extend([
            "先读 assembly.fitting.steps 与 packages。按 selected_resources 的实际版本逐件处理，"
            "已替换的原版只作记录，勿重复导入。先核对工程已装内容、配置方向、GUID、材质依赖和目标副本。"
            "不得从外部下载或任意执行脚本，缺少可验证路线时在副本上评估网格与权重适配。",
            "逐件核对官方输出和工作副本，完成一步即回写阶段和产物。单件失败保留旧成果，记录原因并继续其他项，"
            "不得为同一错误循环请求。最后按原单逐项报告完成、待复核、未处理，试穿不算装配完成。"
        ])
    if fitting and fitting.get("team"):
        instructions = [note.strip() or "用所选素材制作可切换的本地衣柜，交付候选与验收结果。"]
    elif note.strip():
        instructions.insert(0, note.strip())
    return wb.create_feedback(str(project), allowlist, message="\n".join(instructions), host=host,
                              selected_resources=files, selected_product_references=refs,
                              assembly=assembly)


def client(host, profile="desktop"):
    """Use installed interactive clients without changing their approval or account settings."""
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    programs = local / "Programs"
    if host == "codex":
        bins = sorted((local / "OpenAI/Codex/bin").glob("*/codex.exe"),
                      key=lambda p: p.stat().st_mtime, reverse=True)
        candidates = [shutil.which("codex.exe"), *bins]
    elif host == "antigravity":
        candidates = [shutil.which("agy.exe"), local / "agy/bin/agy.exe", local / "antigravity/bin/agy.exe"]
    elif profile == "headless":
        js = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "npm/node_modules/@deepseek-ai/dsh/lib/bin.js"
        node = shutil.which("node.exe")
        if node and js.is_file():
            return [node, str(js), "--profile", "headless"], True
        return [], False
    else:
        candidates = []
    for exe in candidates:
        if exe and Path(exe).is_file():
            return [str(exe)], True
    fallback = {"antigravity": ["Antigravity IDE/Antigravity IDE.exe", "antigravity/Antigravity.exe"],
                "dsh": ["DeepSeek Harness/DeepSeek Harness.exe"]}.get(host, [])
    return next(([str(programs / name)] for name in fallback if (programs / name).is_file()), []), False


def verify_request(project, host, entry, *, resume=False):
    """Recheck the original envelope, including after connecting a slow client."""
    check_available(project)
    fid = entry["id"]
    if not re.fullmatch(r"[0-9a-f]{32}", fid):
        raise ValueError("无法识别需求编号。")
    file = resolve_workbench_space(str(project)) / "feedback" / (fid + ".json")
    saved = read_json_safe(file, {})
    if (saved.get("id") != fid or saved.get("host") != host
            or (saved.get("execution_started") and not resume)
            or saved.get("status") != entry["status"] or saved.get("stale_relative_to_current")
            or Path(saved.get("project_path") or "").resolve() != Path(project).resolve()
            or saved.get("message") != entry["message"]
            or Path(saved.get("task_path") or "") != resolve_binding(str(project))
            or saved.get("selected_resources") != entry["selected_resources"]
            or ("assembly" in entry and saved.get("assembly") != entry["assembly"])
            or saved.get("selected_product_references", []) != entry.get("selected_product_references", [])
            or saved.get("candidate") != entry.get("candidate") or saved.get("target") != entry.get("target")):
        raise ValueError("需求已变更或已被接收，请在改模工作台核对，避免重复发送。")
    for row in saved["selected_resources"]:
        meta = Path(row["path"]).stat()
        if (meta.st_size, meta.st_mtime_ns) != (row.get("size_bytes"), row.get("mtime_ns")):
            raise ValueError("选中的源素材已改变，请核对后重新发起。")
    return saved


def route_prompt(project, fid):
    return (f"请使用当前工程的 Avatar Workbench 工作流。用 context_select 确认工程 {project}，"
            f"通过 feedback_read 读取 ID {fid} 的需求及 assembly 和 selected_resources。"
            "确认 Unity 实例与工程一致后按需求开始改模。遵守接管锁，在工作台回写进度和结果。")


def prepare_local_fit(project, host, entry, cancelled):
    """Stage verified local packages before handing off to an interactive client."""
    from . import mochi
    def guard():
        if cancelled():
            raise ValueError("已停止准备，保留已保存的需求")
        verify_request(project, host, entry)
    guard()
    plan = mochi.prepare(project, entry, guard)
    guard()
    return plan


def dispatch(project, host, profile, request):
    """Open one session only after checking the frozen request still belongs to this project."""
    saved = verify_request(project, host, request["entry"])
    cmd, direct = client(host, profile)
    if not cmd:
        return "没有检测到客户端，请在所选客户端手动打开本工程并粘贴需求。"
    # Only pass routing information on the command line. The MCP returns the frozen message.
    prompt = route_prompt(project, saved["id"])
    if direct:
        if host == "codex":
            cmd += ["-C", str(project), prompt]
        elif host == "antigravity":
            cmd += ["--prompt-interactive", prompt]
        else:
            cmd.append(prompt)
    elif host == "antigravity" and Path(cmd[0]).name.lower() == "antigravity ide.exe":
        cmd.append(str(project))
    subprocess.Popen(cmd, cwd=project, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if direct else 0)
    label = EDITION_LABELS[host]
    if direct:
        return f"已启动 {label} 会话，等待客户端确认。请在新窗口处理登录或授权。"
    return f"已打开 {label}，请在这个工程的新会话粘贴并发送已复制的需求。"
