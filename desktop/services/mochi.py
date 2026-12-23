"""Resolve local Unity packages for this selection only, before the managed turn."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import tempfile
import time
import zipfile

from . import catalog_service
from .mochi_bridge import cs, editor, request, record
from .paths import atomic_write_json, get_editor_dir, resolve_workbench_space

SYSTEM = "Assets/OutfitRetargetingSystem"
EDITOR = SYSTEM + "/Editor"
# Executable packages require a verified release. A matching filename alone never authorizes code.
RELEASES = {
    "87f468fcffb460e23f6436c23599e2698fedebab9b132cca66e1836f45c8e395":
    "0241fc39bf954356d1c753b525a72aa0f2b4e8dfea31e1fac737a5350bbbffc0"
}
DLL = EDITOR + "/OutfitRetargetingSystem.dll"
DATA = {".json", ".npz"}
OUTFIT = {".png", ".jpg", ".jpeg", ".mat", ".prefab", ".fbx", ".asset", ".anim",
          ".controller", ".shader", ".psd", ".wav", ".mp3", ".txt", ".tga", ".mask"}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def binding(project):
    folder = Path(os.environ.get("UNITYMCP_REGISTRY_DIR") or Path(os.environ["LOCALAPPDATA"])/"UnityMCP/instances")
    matches = []
    for path in folder.glob("*.json"):
        try:
            rec = json.loads(path.read_bytes())
            if Path(rec["projectPath"]).resolve() != project:
                continue
            info = request(rec["port"])
            if (info.get("server") == "UnityMCP" and info["instanceId"] == rec["instanceId"]
                    and info["pid"] == rec["pid"] and Path(info["projectPath"]).resolve() == project):
                matches.append(dict(instance=info["instanceId"], project=str(project),
                                    port=rec["port"], pid=rec["pid"]))
        except (OSError, KeyError, ValueError, TypeError):
            continue  # stale Unity registrations can outlive an Editor
    if len(matches) != 1:
        raise ValueError("没有唯一在线的 Unity 实例")
    return matches[0]


def manifest(file, kind):
    """Only read tar metadata and paths. Never extract paths supplied by an archive."""
    paths = {}
    files = set()
    with tarfile.open(file, "r|gz") as archive:
        for item in archive:
            if item.isdir() and re.fullmatch("[a-fA-F0-9]{32}", item.name):
                continue
            match = re.fullmatch(r"([a-fA-F0-9]{32})/(pathname|asset|asset.meta|preview.png)", item.name)
            if not item.isfile() or not match:
                raise ValueError(f"不支持的 Unity 包结构 {item.name[:90]}")
            guid, part = match.groups()
            if part == "asset":
                files.add(guid)
            if part != "pathname":
                continue
            name = archive.extractfile(item).read(2049).decode("utf-8").rstrip("\x00\r\n")
            path = PurePosixPath(name)
            if (guid in paths or len(name) > 2048 or name != path.as_posix()
                    or not name.startswith("Assets/") or ".." in path.parts
                    or any(s.endswith((" ", ".")) for s in path.parts)
                    or re.search(r'[\\:\x00-\x1f]', name)):
                raise ValueError("素材路径越界或重复")
            paths[guid] = name
    if not files or files - paths.keys() or len({p.casefold() for p in paths.values()}) != len(paths):
        raise ValueError("素材路径缺失或冲突")
    entries = {paths[key]: key for key in files}
    for guid, name in paths.items():
        path = PurePosixPath(name)
        if kind == "profile":
            if name not in (SYSTEM, EDITOR) and not name.startswith(EDITOR + "/"):
                raise ValueError("Profile 包含其他目录")
            if guid in files and path.suffix.lower() not in DATA:
                raise ValueError("Profile 含有非数据文件")
        elif kind == "garment":
            if ("editor" in [p.lower() for p in path.parts] or name.startswith(SYSTEM + "/")
                    or (guid in files and path.suffix.lower() not in OUTFIT)):
                raise ValueError("衣装包含代码或额外依赖，请人工核对")
    return entries


def packages(path, temp, profile=False):
    if path.suffix.lower() == ".unitypackage":
        return [path]
    if path.suffix.lower() != ".zip":
        return []
    with zipfile.ZipFile(path) as z:
        items = [e for e in z.infolist() if e.filename.lower().endswith(".unitypackage")
                 and ("mochifitter" in Path(e.filename).name.lower()) == profile]
        if len(items) != 1 or items[0].file_size > 2 * 1024**3:
            return []
        dest = temp / (hashlib.sha256(str(path).encode()).hexdigest()[:16] + ".unitypackage")
        with z.open(items[0]) as src, dest.open("xb") as f:
            shutil.copyfileobj(src, f, 1024**2)
        return [dest]


def routes(row):
    items = row.get("selected_resources", [])
    target = next((v for v in items if v["id"] == (row.get("assembly") or {}).get("target_id")), None)
    if not target or len(target.get("bases", [])) != 1:
        return None, []
    name = target["bases"][0].casefold()
    others = [v for v in items if v["id"] != target["id"] and v.get("bases")
              and v.get("category") in ("衣服", "头发", "配饰")
              and name not in {b.casefold() for b in v["bases"]}]
    return target, others


def config(base, reverse):
    base = base.casefold()
    if not re.fullmatch(r"[\w-]+", base):
        raise ValueError("无法唯一识别本体名称")
    return f"config_{base}2template.json" if reverse else f"config_template2{base}.json"


def config_files(folder, name):
    # Newer vendor profiles live in Editor/<body>/, while shared template data stays in Editor/.
    if not re.fullmatch(r"config_[\w-]+\.json", name):
        return []
    return [p for p in [folder/name, *folder.glob("*/" + name)] if p.is_file()]


def config_refs(folder, name):
    matches = config_files(folder, name)
    if len(matches) != 1 or not matches[0].resolve().is_relative_to(folder.resolve()):
        return None
    path = matches[0]
    try:
        data = json.loads(path.read_bytes())
    except (ValueError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    refs = {}
    for key in ("poseDataPath", "fieldDataPath", "baseAvatarDataPath", "clothingAvatarDataPath"):
        ref = data.get(key)
        if not isinstance(ref, str) or Path(ref).name != ref or ":" in ref:
            return None
        options = {p.resolve() for p in (path.parent/ref, folder/ref) if p.is_file()}
        if len(options) != 1:
            return None
        resolved = options.pop()
        if not resolved.is_relative_to(folder.resolve()):
            return None
        refs[key] = resolved
    try:
        source, target = [json.loads(refs[k].read_bytes())["name"].casefold()
                          for k in ("clothingAvatarDataPath", "baseAvatarDataPath")]
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        return None
    if not source or not target or source == target or name.casefold() != f"config_{source}2{target}.json":
        return None
    return refs


def check_config(folder, name):
    return config_refs(folder, name) is not None


def wait_ready(link, guard, test=lambda: True, limit=220, require_clean=False):
    end = time.monotonic() + limit
    reason = "等待 Unity 导入和编译"
    while time.monotonic() < end:
        guard()
        if test():
            time.sleep(0.4)
            try:
                result = editor(link, """return new {dirty=Enumerable.Range(0,SceneManager.sceneCount)
                    .Any(i=>SceneManager.GetSceneAt(i).isDirty),scene=SceneManager.GetActiveScene().path,
                    converter=AppDomain.CurrentDomain.GetAssemblies().Any(a=>a.GetType("OutfitRetargetingSystem")!=null)};""")
                if not result.get("awbBusy"):
                    if require_clean and result["dirty"]:
                        raise ValueError("请先保存当前 Unity 场景，保留手工修改")
                    return result
            except OSError as e:
                reason = str(e)
                try:
                    current = binding(Path(link["project"]))
                except ValueError:
                    continue
                if (current["pid"], current["instance"]) != (link["pid"], link["instance"]):
                    raise ValueError("等待期间 Unity 进程发生变化")
                link.update(current)
        time.sleep(2)
    raise ValueError("等待 Unity 超时 " + reason)


def import_once(link, file, entries, guard, log, label):
    project = Path(link["project"])
    def present():
        return all((project/p).is_file() and (project/(p + ".meta")).is_file() for p in entries)
    def verify():
        for path, guid in entries.items():
            if not re.search("^guid: " + re.escape(guid) + "$", (project/(path+".meta")).read_text("utf-8-sig"), re.M):
                raise ValueError("已有不同素材，保留原件 " + path)
    if present():
        verify()
        log.append("已存在 " + label)
        return
    if any((project/p).exists() or (project/(p+".meta")).exists() for p in entries):
        raise ValueError("部分文件已存在，保留原件，请核对 " + label)
    if any(not (project/p).resolve().is_relative_to((project/"Assets").resolve()) for p in entries):
        raise ValueError("导入目录指向工程外")
    wait_ready(link, guard, require_clean=True)
    guard()
    code = """var ids=new string[]{""" + ",".join(map(cs, entries.values())) + """};
    var conflict=ids.Select(AssetDatabase.GUIDToAssetPath).FirstOrDefault(p=>!string.IsNullOrEmpty(p));
    if(conflict!=null) return new {conflict};
    AssetDatabase.ImportPackage(""" + cs(str(file)) + """,false);return new {started=true};"""
    try:
        result = editor(link, code)
    except (ConnectionResetError, ConnectionAbortedError, TimeoutError):
        result = {"started": True}  # domain reload: observe disk only, never repeat the write
    if not result.get("started"):
        raise ValueError("已有 GUID 冲突或编辑器忙 " + str(result))
    wait_ready(link, guard, present)
    verify()
    log.append("已导入 " + label)


def indexed(items, target):
    # An unpacked sibling is common even if the catalog only contains the zip.
    src = Path(target["path"])
    found = {Path(i["path"]) for i in items if "mochifitter" in Path(i["path"]).name.casefold()
             and str(i["path"]).lower().endswith(".unitypackage")}
    if src.with_suffix("").is_dir():
        found.update(src.with_suffix("").glob("*MochiFitter*.unitypackage"))
    return sorted(f for f in found if f.is_file())


def pick_profiles(files, needed, log, *, registered=()):
    providers = {}
    for file in files:
        if file not in registered and not re.search("profile|_mochifitter|mochifitter_", file.stem, re.I):
            continue
        try:
            entries = manifest(file, "profile")
        except (ValueError, tarfile.TarError, OSError) as exc:
            log.append(file.name + " 跳过 " + str(exc)[:90])
            continue
        for path in entries:
            key = Path(path).name.lower()
            if key in needed:
                providers.setdefault(key, []).append((file, entries))
    chosen = {}
    for name, candidates in providers.items():
        if len(candidates) > 1 and len({digest(f) for f, _ in candidates}) != 1:
            log.append("有多份不同 Profile，请确认 " + name)
            continue
        file, entries = candidates[0]
        chosen[file] = entries
    return chosen


def match_base(prefab, bases):
    if len(bases) == 1:
        return bases[0]
    for part in reversed(PurePosixPath(prefab).parts):
        words = re.split(r"[\W_]+", part.casefold())
        hits = [b for b in bases if b.casefold() in words]
        if hits:
            return hits[0] if len(hits) == 1 else None
    return None


def plan_outfits(items, folder, target, log):
    ready = []
    for item in items:
        valid = [base for base in item["bases"] if check_config(folder, config(base, True))]
        if valid:
            ready.append((item, valid))
        else:
            log.append(item["name"] + " 缺来源 Profile " + "/".join(item["bases"]) + " → " + target)
    return ready


def prepare(project, row, guard, progress=lambda _: None):
    plan = _prepare(project, row, guard, progress)
    if plan:
        guard()
        record(resolve_workbench_space(str(project)), plan)
    return plan


def _prepare(project, row, guard, progress):
    from . import fit_plan, mochi_library
    target, clothes = routes(row)
    if not clothes:
        return None
    project = Path(project).resolve()
    link = binding(project)
    target_name = target["bases"][0]
    folder = project/EDITOR
    log = []
    plan = dict(link=link, fid=row["id"], target=target_name, outfits=[], log=log)
    guard()
    fitting = (row.get("assembly") or {}).get("fitting")
    plan["studio"] = bool(fitting and fitting.get("studio"))
    if fitting is None and mochi_library.entries():
        # A resumed legacy task keeps its selected files, including the original variant.
        _, fitting = fit_plan.build(project, row["selected_resources"], substitute=False)
    fitting = fitting or {}
    log.extend(fitting.get("notes", []))
    registered = {}
    if fitting.get("dedicated"):
        if not any(s["mode"] == "官方" for s in fitting["steps"]):
            log.extend(s["reason"] for s in fitting["steps"] if s["mode"] == "待核对")
            return plan
        progress("核对 MochiFitter 库和本单已选配置")
        registered = {Path(r["path"]): r for r in mochi_library.verify(fitting["packages"])}
        files = [p for p, r in registered.items() if r["kind"] == "profile"]
        guard()
    else:
        files = indexed(catalog_service._load_library()["items"] + row["selected_resources"], target)
    with tempfile.TemporaryDirectory(prefix="awb-fit-") as tmp:
        temp = Path(tmp)
        if not (project/DLL).exists():
            progress("核对本地 MochiFitter 版本")
            if fitting.get("dedicated"):
                provider = next((p for p, r in registered.items() if r["kind"] == "converter"), None)
            else:
                provider = next((f for f in files if re.fullmatch(r"mochifitter[\d.r_-]+", f.stem, re.I)
                                 and digest(f) in RELEASES), None)
            if not provider:
                log.append("缺少已核验的转换器，请在素材库 → MochiFitter 导入 65r")
                return plan
            progress("导入 MochiFitter，等待 Unity 重新编译")
            entries = manifest(provider, "converter")
            if DLL not in entries or digest(provider) not in RELEASES:
                raise ValueError("转换器内容已变化")
            import_once(link, provider, entries, guard, log, registered.get(provider, {}).get("name", provider.name))
        if digest(project/DLL) not in RELEASES.values():
            log.append("保留工程中其他版本的转换器，请核对版本")
            return plan
        if not wait_ready(link, guard)["converter"]:
            raise ValueError("MochiFitter 尚未加载，请检查 Unity 编译")
        progress("按衣装来源与目标素体匹配两段 Profile")
        forward = config(target_name, False)
        wanted = {forward} | {config(b, True) for item in clothes for b in item["bases"]}
        missing = {n for n in wanted if not config_files(folder, n)}
        if missing:
            src = Path(target["path"])
            if forward in missing and src.suffix.lower() == ".zip" and not any(
                    forward in record["configs"] for record in registered.values()):
                for file in packages(src, temp, True):
                    named = temp/("MochiFitter_"+file.name)
                    file.rename(named)
                    files.insert(0, named)
            profiles = pick_profiles(files, missing, log, registered=registered)
            for file, entries in profiles.items():
                try:
                    label = registered.get(file, {}).get("name", file.name)
                    import_once(link, file, entries, guard, log,
                                label if file.parent != temp else "内嵌 " + forward)
                except ValueError as exc:
                    guard()
                    log.append(str(exc))
        if not check_config(folder, forward):
            log.append("目标 Profile 不完整 " + forward)
            return plan
        for item, bases in plan_outfits(clothes, folder, target_name, log):
            guard()
            progress("核对匹配衣装 " + item["name"])
            try:
                files = packages(Path(item["path"]), temp)
                if len(files) != 1:
                    log.append("包内版本不唯一 " + item["name"])
                    continue
                entries = manifest(files[0], "garment")
                prefabs = sorted(p for p in entries if p.lower().endswith(".prefab"))
                if not prefabs:
                    log.append("缺衣装 Prefab " + item["name"])
                    continue
                import_once(link, files[0], entries, guard, log, item["name"])
            except (ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
                guard()
                log.append(item["name"] + " " + str(exc)[:160])
                continue
            before = len(plan["outfits"])
            for prefab in prefabs:
                source = match_base(prefab, item["bases"])
                if source not in bases:
                    continue
                data = config_refs(folder, forward)
                if not data:
                    raise ValueError("目标配置已变化")
                plan["outfits"].append(dict(prefab=prefab, source=source, guid=entries[prefab],
                    target_data=data["baseAvatarDataPath"].relative_to(folder.resolve()).as_posix(),
                    reverse=config(source, True), forward=forward, item=item["id"]))
            if len(plan["outfits"]) == before:
                log.append(item["name"] + " 无法唯一确定 Prefab 来源，保留待核对")
        guard()
        atomic_write_json(get_editor_dir(project)/("mochi-" + row["id"] + ".json"), plan)
        return plan


def server(plan, python, space):
    path = get_editor_dir(plan["link"]["project"])/("mochi-" + plan["fid"] + ".json")
    raw = path.read_bytes()
    if json.loads(raw) != plan:
        raise ValueError("MochiFitter 任务清单已改变")
    return {"name": "awb_mochi", "command": python, "args": [
        "-I", "-S", str(Path(__file__).with_name("mochi_bridge.py")), str(path),
        hashlib.sha256(raw).hexdigest(), str(space)], "env": []}


def instruction(plan):
    if not plan:
        return ""
    summary = "。".join(dict.fromkeys(plan["log"]))[:1150]
    if not plan["outfits"]:
        return " 工作台自动准备结果（没有可用的官方路线）：" + summary
    return (
        " 本轮用户已授权由工作台准备本地 MochiFitter。旧回执里的缺件结论已过期。"
        "工作台已检查 Unity 实例 " + plan["link"]["instance"] + "，目标 " + plan["target"] +
        "，准备记录：" + summary + "。"
        "本轮另外开放专用 awb_mochi 工具，必须调用 list_outfits，按 item 归组，每个编号对应原单已确认的实际文件。"
        "按 assembly.fitting 处理同款替换，不能再加载已替换版本。先核对本体和工作副本，已存在则复用。"
        "拿到本轮 consumer_session 并 connect、busy 后，对每款有匹配路线的衣装选一个版本，"
        "优先不带 Gimmick 的基础款和名称明确的主 Prefab，不重复转换不同配色。"
        "用 awb_mochi 的 convert_outfit(index,session) 串行启动官方转换，"
        "用 conversion_status(index,session) 等到 running=false，每次会等约20秒，"
        "没有 output 不算成功。有 output 时调用 try_on(index,session) 另存试穿副本，然后开始下一款。"
        "当前 try_on 已按实际顶点权重核对骨骼。对旧回执中仅报 Missing bones 且尚未生成试穿副本的旧转换，"
        "请在本次调用新版 try_on 重新核验一次，保留原来的转换结果。无需重新启动转换或自行编写代码。"
        "先用 conversion_status 核对已启动的工作。Completed! 且有 output 则直接 try_on，无需重复执行。缺少其他插件、源本体或其他衣装 Profile 都不影响先完成这几条已配对路线。"
        "不要重新导入工作台已准备的文件。仅在原副本之外生成新候选。"
        "本轮优先使用上述免交互工具和 workbench_status、context_select、"
        "feedback_read、task_read、consumer_lease、feedback_ack、list_unity_instances、"
        "get_editor_state、take_screenshot。禁止对源文件做破坏性修改。未开放的操作需要用户确认，不要把未做的工作报为完成。"
        + ("桌面端接手装配。逐款完成 try_on，单件失败只记录该件并继续。所有可处理款都试穿成功且没有待用户确认项时，"
           "用 feedback_ack 回写 addressed，注明仅完成试穿和后续待验收项，disconnect 后结束本轮。"
           "有缺件或需确认时逐项说明，waiting_user 并断开，不得宣称已完成装配。"
           if plan.get("studio") else
           "试穿成功后继续执行本单可用的装配、菜单和优化步骤，不要在第一件结束本单。"
           "单件失败只记录该件，继续其他件。若仍有未完成的装配，逐款写明已转换路径和未做的检查，waiting_user 后 disconnect。"))
