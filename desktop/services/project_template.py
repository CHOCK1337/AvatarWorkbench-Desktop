"""Create a fresh Avatar project from the local Creator Companion template and cache."""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import uuid
import zipfile

from .paths import atomic_write_json, is_unity_project, read_json_safe, read_unity_version


def companion():
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "VRChatCreatorCompanion"


def editor_for(project):
    version = read_unity_version(Path(project))
    if not version or not re.fullmatch(r"\d+\.\d+\.\d+[abfp]\d+", version):
        return None
    hub = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "UnityHub"
    entries = read_json_safe(hub / "editors-v2.json", {}) or {}
    for row in entries.get("data", []):
        if row.get("version") == version:
            for file in row.get("location", []):
                path = Path(file)
                if path.is_absolute() and path.name.lower() == "unity.exe" and path.is_file():
                    return path
    default = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Unity/Hub/Editor"
    for root in (read_json_safe(hub / "secondaryInstallPath.json"), default):
        if root:
            path = Path(root) / version / "Editor/Unity.exe"
            if path.is_absolute() and path.is_file():
                return path
    return None


def _version(text):
    if re.fullmatch(r"\d+\.\d+\.\d+", text):
        return tuple(map(int, text.split(".")))
    return ()


def _compatible(version, spec):
    # VCC's Avatar template pins a major/minor line. Unknown ranges are not guessed.
    if spec in ("*", "x", "X"):
        return True
    if re.fullmatch(r"~?\d+\.\d+\.[xX*]", spec):
        return version[:2] == tuple(map(int, spec.lstrip("~").split(".")[:2]))
    if spec.startswith("~") and _version(spec[1:]):
        return version[:2] == _version(spec[1:])[:2] and version >= _version(spec[1:])
    if spec.startswith(">="):
        match = re.fullmatch(r">=\s*(\d+\.\d+\.\d+)(?:\s+<\s*(\d+\.\d+\.\d+)(?:-a)?)?", spec)
        return bool(match and version >= _version(match[1]) and
                    (not match[2] or version < _version(match[2])))
    return version == _version(spec)


def _packages(root, name, unity):
    found = []
    for path in (root / "Repos" / name).glob("*.zip"):
        try:
            with zipfile.ZipFile(path) as z:
                meta = json.loads(z.read("package.json").decode("utf-8-sig"))
        except (KeyError, ValueError, OSError, zipfile.BadZipFile):
            continue
        ver = _version(meta.get("version", ""))
        if not ver or meta.get("name") != name:
            continue
        required = meta.get("unity")
        if required and tuple(map(int, required.split("."))) > unity:
            continue
        found.append((ver, meta, path))
    return sorted(found, key=lambda item: item[0], reverse=True)


def template_plan(extras=True):
    root = companion()
    template = root / "VRCTemplates/Avatar"
    if not is_unity_project(template) or not (template / "Packages/manifest.json").is_file():
        raise ValueError("没有找到 VCC 的 Avatar 模板。请先在 Creator Companion 创建 Avatar 工程，或选择已有工程。")
    version = read_unity_version(template)
    unity = tuple(map(int, version.split(".")[:2]))
    dependencies = read_json_safe(template / "Packages/vpm-manifest.json", {}).get("dependencies", {})
    avatars, base = "com.vrchat.avatars", "com.vrchat.base"
    if avatars not in dependencies or set(dependencies) - {avatars, base, "com.vrchat.core.vpm-resolver"}:
        raise ValueError("此模板含额外依赖，请先在 Creator Companion 创建工程，再选用已有工程。")
    chosen = {}

    def add(name, spec="*"):
        for ver, meta, path in _packages(root, name, unity):
            if not _compatible(ver, spec):
                continue
            requirements = meta.get("vpmDependencies", {})
            if all(dep in chosen and _compatible(_version(chosen[dep][0]["version"]), constraint)
                   for dep, constraint in requirements.items()):
                chosen[name] = (meta, path)
                return True
        return False

    for ver, meta, path in _packages(root, avatars, unity):
        if not _compatible(ver, dependencies[avatars]["version"]):
            continue
        base_version = meta.get("vpmDependencies", {}).get(base, meta["version"])
        if (set(meta.get("vpmDependencies", {})) <= {base}
                and _compatible(_version(base_version), dependencies.get(base, {}).get("version", "*"))
                and add(base, base_version)):
            chosen[avatars] = (meta, path)
            break
    if avatars not in chosen:
        raise ValueError("缺少与 Avatar 模板匹配的 SDK 缓存。请用 VCC 创建一次 Avatar 工程并完成依赖下载。")
    resolver = "com.vrchat.core.vpm-resolver"
    if not add(resolver, dependencies.get(resolver, {}).get("version", "*")) and resolver in dependencies:
        raise ValueError("请在 Creator Companion 中恢复 VPM Resolver。")
    if extras:
        for name in ("jp.lilxyzw.liltoon", "nadena.dev.ndmf", "nadena.dev.modular-avatar"):
            add(name)
    return template, chosen


def destination(parent, name):
    base = Path(parent).expanduser()
    if not base.is_absolute() or not base.is_dir():
        raise ValueError("请选择已有的工程存放目录。")
    if (not name or name != name.strip(" .") or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
            or re.match(r"(?i)^(?:con|nul|prn|aux|com\d|lpt\d)(?:\.|$)", name)):
        raise ValueError("请填写有效的工程名，不能含路径或 Windows 保留名称。")
    base = base.resolve()
    if any(is_unity_project(p) for p in (base, *base.parents)):
        raise ValueError("请把新工程放在其他 Unity 工程之外。")
    output = base / name
    if os.path.lexists(output):
        raise FileExistsError("已有同名目录。可直接选用已有工程，或更换新工程名。")
    return output


def create_project(parent, name, extras=True):
    output = destination(parent, name)
    template, chosen = template_plan(extras)
    # Materialize in a private directory on the same volume. Never merge into an existing folder.
    with tempfile.TemporaryDirectory(prefix=".awb-create-", dir=output.parent) as tmp:
        stage = Path(tmp) / "Avatar"
        for directory in ("Assets", "Packages", "ProjectSettings"):
            shutil.copytree(template / directory, stage / directory)
        settings = stage / "ProjectSettings/ProjectSettings.asset"
        text = settings.read_text(encoding="utf-8-sig")
        text = re.sub(r"(?m)^  productGUID:.*$", "  productGUID: " + uuid.uuid4().hex, text)
        text = re.sub(r"(?m)^  productName:.*$", lambda _: "  productName: " + json.dumps(name, ensure_ascii=False), text)
        settings.write_text(text, encoding="utf-8")
        packages = stage / "Packages"
        locked = {}
        for package, (meta, archive) in chosen.items():
            folder = packages / package
            folder.mkdir()
            with zipfile.ZipFile(archive) as z:
                for member in z.infolist():
                    path = PurePosixPath(member.filename.replace("\\", "/"))
                    if path.is_absolute() or ".." in path.parts or ":" in str(path):
                        raise ValueError(f"依赖包中含非法路径，已中止创建 {package}")
                z.extractall(folder)
            locked[package] = {"version": meta["version"], "dependencies": meta.get("vpmDependencies", {})}
        atomic_write_json(packages / "vpm-manifest.json", {
            "dependencies": {key: {"version": value["version"]} for key, value in locked.items()},
            "locked": locked,
        })
        manifest = read_json_safe(packages / "manifest.json")
        deps = manifest["dependencies"]
        for key, version in chosen["com.vrchat.base"][0].get("dependencies", {}).items():
            if key == "com.unity.nuget.newtonsoft-json" or (key in deps and _version(deps[key]) < _version(version)):
                deps[key] = version
        atomic_write_json(packages / "manifest.json", manifest)
        if os.path.lexists(output):
            raise FileExistsError("工程目录已被占用，请更换名称。")
        stage.rename(output)
    return output
