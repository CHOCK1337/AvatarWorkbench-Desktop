"""Plan a batch before creating a project. No Unity writes or agent calls."""
from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
import re
import zipfile

from . import catalog_service, mochi, mochi_library
from .catalog_groups import group_items
from .paths import normalize_path_key


def _families(resources):
    """Only offer siblings from a single numbered BOOTH product, never a title search."""
    lib = catalog_service._load_library()
    unique = {}
    for row in lib["items"]:
        unique.setdefault(row["id"], row)
    wanted = {r["id"]: normalize_path_key(r["path"]) for r in resources}
    result = {}
    for family in group_items(list(unique.values())):
        files = family.get("variants", [])[:family.get("primary_count", 0)]
        for f in files:
            if wanted.get(f["id"]) != normalize_path_key(f["path"]):
                continue
            product = _product(f)
            if product:
                result[f["id"]] = [v for v in files if v["id"] != f["id"] and _product(v) == product]
    return result


def _product(row):
    for folder in reversed(Path(row["path"]).parts[:-1]):
        ids = re.findall(r"(?<!\d)([1-9]\d{5,7})(?!\d)", folder)
        if ids:
            return ids[0] if len(ids) == 1 and not re.fullmatch("20[0-9]{6}", ids[0]) else None


def _supported(file):
    path = Path(file["path"])
    if not path.is_file():
        return False
    if path.suffix.lower() == ".unitypackage":
        return True
    if path.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(path) as z:
                return sum(n.lower().endswith(".unitypackage") and "mochifitter" not in Path(n).name.lower()
                           for n in z.namelist()) == 1
        except (OSError, zipfile.BadZipFile):
            return False
    return False


def _has_embedded_target(target):
    path = Path(target["path"])
    if path.suffix.lower() != ".zip":
        return False
    try:
        with zipfile.ZipFile(path) as archive:
            return sum("mochifitter" in Path(n).name.lower() and n.lower().endswith(".unitypackage")
                       for n in archive.namelist()) == 1
    except (OSError, zipfile.BadZipFile):
        return False


def build(project, resources, substitute=True):
    """Resolve concrete files and pin only needed providers into the original request."""
    target = next((r for r in resources if r["category"] == "素体"), None)
    if not target or len(target.get("bases", [])) != 1:
        return resources, {"steps": [], "notes": ["未指定唯一目标素体，保留所选版本，由 AI 核对工程角色。"]}
    dest = target["bases"][0]
    data = mochi_library.entries()
    folder = Path(project)/mochi.EDITOR if project else None
    lookup = defaultdict(list)
    notes = []
    for rec in data:
        state = mochi_library.availability(rec)
        if state != "可用":
            notes.append(rec["name"] + " · " + state)
            continue
        if rec["kind"] == "converter":
            lookup["converter"].append(rec)
        for key in rec["configs"]:
            lookup[key].append(rec)

    @lru_cache(None)
    def provider(key):
        installed = folder and (folder / (Path(mochi.DLL).name if key == "converter" else key))
        if folder and (installed.exists() if key == "converter" else mochi.config_files(folder, key)):
            good = (mochi.digest(installed) in mochi.RELEASES.values() if key == "converter"
                    else mochi.check_config(folder, key))
            if good:
                return "project"
            notes.append("工程已有其他版本或不完整配置，保留原件 · " + installed.name)
            return None
        converters = lookup["converter"]
        if len(converters) == 1 and key in converters[0]["configs"] and provider("converter") == converters[0]:
            return converters[0]
        choices = [x for x in lookup[key] if key == "converter" or x["kind"] == "profile"]
        if len(choices) > 1:
            notes.append("多份不同配置，需在库中保留一份 · " + key)
        return choices[0] if len(choices) == 1 else None

    @lru_cache(None)
    def available(key):
        result = provider(key)
        if result is not None:
            return result
        if (key != "converter" and key == mochi.config(dest, False) and not lookup[key]
                and not (folder and mochi.config_files(folder, key)) and _has_embedded_target(target)):
            notes.append("目标 ZIP 内含转换包，需在导入时复核实际方向")
            return "embedded"
        return None

    def route(base):
        if base.casefold() == dest.casefold():
            return "原生"
        try:
            keys = ["converter", mochi.config(dest, False), mochi.config(base, True)]
        except ValueError:
            return None
        return "官方" if all(available(k) for k in keys) else None

    pending, direct, options = [], {}, {}
    ids = {v["id"] for v in resources}
    for row in resources:
        if row.get("category") not in ("衣服", "配饰", "头发") or not row.get("bases"):
            continue
        choices = [(route(b), b) for b in row["bases"] if route(b)]
        if choices:
            native = [b for t, b in choices if t == "原生"]
            direct[row["id"]] = native or [b for t, b in choices]
        else:
            pending.append(row)
    families = _families(pending) if pending and substitute else {}
    coverage = Counter()
    for row in pending:
        candidates = defaultdict(list)
        for alt in families.get(row["id"], []):
            if (alt["id"] in ids or alt["category"] != row["category"]
                    or len(alt["bases"]) != 1 or not route(alt["bases"][0]) or not _supported(alt)):
                continue
            candidates[alt["bases"][0]].append(alt)
        options[row["id"]] = candidates
        coverage.update(candidates.keys())

    pinned, steps, final, used = {}, [], [], set()
    for original in resources:
        row = original
        key = row["id"]
        bases = direct.get(key, [])
        reason = ""
        if key in options and options[key]:
            candidates = options[key]
            # Prefer an exact native variant, otherwise the source serving the most missing items.
            best = max((route(b) == "原生", coverage[b]) for b in candidates)
            winners = [v for b, versions in candidates.items()
                       if (route(b) == "原生", coverage[b]) == best for v in versions]
            if len(winners) == 1 and winners[0]["id"] not in used:
                alt = winners[0]
                row = {k: alt[k] for k in ("id", "name", "path", "kind", "category", "bases")}
                row.update(source_type="desktop_scan", state="staged", requested_variant={
                    k: original[k] for k in ("id", "name", "path", "bases")})
                bases = row["bases"]
            else:
                reason = "同款有多个候选或与本单重复，保留原选"
        used.add(row["id"])
        final.append(row)
        if row is target:
            continue
        base = " / ".join(bases)
        if bases:
            mode = route(bases[0])
            if mode == "官方":
                for k in ["converter", mochi.config(dest, False)] + [mochi.config(b, True) for b in bases]:
                    src = available(k)
                    if isinstance(src, dict):
                        pinned[src["sha256"]] = src
            reason = ("本体专用版本" if mode == "原生" else f"{base} → {dest} · 待核对 Prefab 与依赖")
        elif key in options:
            mode = "待核对"
            if not reason:
                if not available("converter"):
                    missing = "65r 转换器"
                elif not available(mochi.config(dest, False)):
                    missing = dest + " 目标 Profile"
                else:
                    missing = " / ".join(row["bases"]) + " 来源 Profile"
                reason = "缺少" + missing + "，保留原版并尝试网格适配"
        else:
            mode, reason = "保留", "由 AI 核对用途与依赖"
        steps.append(dict(item=row["id"], original=original["name"], selected=row["name"],
                          source=base, mode=mode, reason=reason, switched=row is not original))
    return final, dict(target=dest, steps=steps, packages=list(pinned.values()), notes=notes,
                       dedicated=bool(data), substitute=substitute)
