"""Persistent local MochiFitter sources. Adding files never touches Unity."""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import tempfile
import threading
import zipfile

from . import mochi
from .paths import atomic_write_json, get_desktop_data_root

_LOCK = threading.Lock()
_LIMIT = 2 * 1024**3
_CONFIG = re.compile(r"config_(?:template2([\w-]+)|([\w-]+)2template)\.json", re.I)


def folder():
    return get_desktop_data_root() / "MochiFitter"


def entries():
    try:
        data = json.loads((folder() / "packages.json").read_bytes())
    except FileNotFoundError:
        return []
    if not isinstance(data, list) or not all(isinstance(r, dict) and
            re.fullmatch("[0-9a-f]{64}", r.get("sha256", "")) and r.get("path")
            and r.get("name") and r.get("kind") in {"converter", "profile"}
            and isinstance(r.get("configs"), list) for r in data):
        raise ValueError("MochiFitter 清单损坏，已保留原文件")
    return data


def availability(row):
    try:
        stat = Path(row["path"]).stat()
    except OSError:
        return "文件缺失"
    if (stat.st_size, stat.st_mtime_ns) != (row["size"], row["mtime_ns"]):
        return "文件已变更"
    return "可用"


def directions(row):
    sources, targets = [], []
    for key in row["configs"]:
        match = _CONFIG.fullmatch(key)
        if match:
            if match[1]:
                targets.append(match[1].capitalize())
            else:
                sources.append(match[2].capitalize())
    return sorted(sources), sorted(targets)


def _inspect(file, sha):
    if sha in mochi.RELEASES:
        kind = "converter"
        paths = mochi.manifest(file, kind)
        if mochi.DLL not in paths:
            raise ValueError("转换器缺少 DLL")
    else:
        kind = "profile"
        try:
            paths = mochi.manifest(file, kind)
        except ValueError as exc:
            raise ValueError("仅接受已核验的转换器或纯数据 Profile，" + str(exc)) from exc
    configs = sorted(p.name.casefold() for p in map(PurePosixPath, paths)
                     if mochi.EDITOR in (str(p.parent), str(p.parent.parent)) and _CONFIG.fullmatch(p.name))
    if len(configs) != len(set(configs)):
        raise ValueError("包内有多份同方向配置，请核对版本")
    if not configs:
        raise ValueError("没有找到来源或目标配置")
    return kind, configs


def _add(file, name, copy):
    sha = mochi.digest(file)
    old = next((r for r in entries() if r["sha256"] == sha), None)
    if old and availability(old) == "可用" and (old["stored"] or not copy):
        return "已收录"
    kind, configs = _inspect(file, sha)
    root = folder()
    path = file.resolve()
    if copy:
        dest = root / "packages" / (sha + ".unitypackage")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                stage = Path(tmp) / "package"
                shutil.copyfile(file, stage)
                if mochi.digest(stage) != sha:
                    raise ValueError("导入时文件发生变化")
                os.replace(stage, dest)
        elif mochi.digest(dest) != sha:
            raise ValueError("专用目录中的同名文件已变化，请先移走异常文件再重试")
        path = dest.resolve()
    stat = path.stat()
    row = dict(sha256=sha, name=name, kind=kind, configs=configs, path=str(path),
               stored=copy, size=stat.st_size, mtime_ns=stat.st_mtime_ns)
    with _LOCK:
        rows = [r for r in entries() if r["sha256"] != sha]
        atomic_write_json(root / "packages.json", rows + [row])
    return "已导入" if copy else "已关联"


def remove(sha):
    """Forget a registration, never delete a source from the user's disk."""
    with _LOCK:
        rows = entries()
        atomic_write_json(folder() / "packages.json", [r for r in rows if r["sha256"] != sha])


def add_files(paths, copy=True):
    messages = []
    errors = (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, EOFError, RuntimeError)
    for file in dict.fromkeys(Path(p) for p in paths):
        try:
            if file.suffix.lower() == ".unitypackage":
                messages.append(f"{_add(file, file.name, copy)} · {file.name}")
                continue
            if file.suffix.lower() != ".zip":
                raise ValueError("仅支持 .unitypackage 和 .zip")
            with zipfile.ZipFile(file) as archive, tempfile.TemporaryDirectory() as tmp:
                packs = [p for p in archive.infolist() if p.filename.lower().endswith(".unitypackage")]
                choices = [p for p in packs if re.search("mochifitter|profile", Path(p.filename).name, re.I)]
                if not choices and len(packs) == 1:
                    choices = packs
                if not choices or sum(p.file_size for p in choices) > _LIMIT:
                    raise ValueError("未找到明确的转换包，或解压总量超过 2 GiB，请单独选择包")
                for part in choices:
                    name = Path(part.filename).name
                    try:
                        staged = Path(tmp) / "input.unitypackage"
                        with archive.open(part) as src, staged.open("wb") as dst:
                            shutil.copyfileobj(src, dst, 1024**2)
                        messages.append(f"{_add(staged, name, True)} · {name}")
                    except errors as exc:
                        messages.append(f"跳过 {name} · {exc}")
        except errors as exc:
            messages.append(f"跳过 {file.name} · {exc}")
    return messages


def link_catalog():
    """One explicit migration from the existing index, without crawling drives or copying packages."""
    from .catalog_service import _load_library
    packages = set()
    for item in _load_library()["items"]:
        path = Path(item["path"])
        if path.suffix.lower() == ".unitypackage" and "mochifitter" in path.name.lower():
            packages.add(path)
        if item.get("category") == "素体" and path.suffix.lower() == ".zip":
            packages.update(path.with_suffix("").glob("*MochiFitter*.unitypackage"))
    if not packages:
        return ["素材索引里没有找到转换包，请直接选择本地包或本体 ZIP。"]
    return add_files(sorted(packages), copy=False)


def verify(records):
    """Never silently substitute a different provider on resume."""
    available = {r["sha256"]: r for r in entries()}
    for row in records:
        if (available.get(row["sha256"]) != row or availability(row) != "可用"
                or mochi.digest(Path(row["path"])) != row["sha256"]):
            raise ValueError("已选转换包已移除或变化，请在 MochiFitter 库重新导入并核对本单 " + row["name"])
        if row["kind"] == "converter" and row["sha256"] not in mochi.RELEASES:
            raise ValueError("所选转换器版本未经核验")
    return records
