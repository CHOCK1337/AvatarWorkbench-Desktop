"""Local product families. Always keep a concrete file for preview and staging."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
import re
import zipfile

BASE_NAMES = """
Manuka Shinano Lime Kikyo Selestia Rindo Karin Chiffon Mafuyu Moe Rurune Milltina
Kipfel Chocolat Maya Salt Repi Eku Kaguya Milfy Plum Mizuki Airi Shinra Sio Lasyusha
Kumaly Lumina Mao Mayo Misaki Ramune SiuSiu Riru Marubody Kuraena Mamehinata
Lilimoca DeltaFlair Ririka Yugi Miyo Rusk Grus Lapwing Minase Komano Shizuku
Kokoa Tio Nova Moka Yuliruru Kuuta Muku Yoll Koyuki Anon Hakka Chise
""".split()
_ALIASES = {b.casefold(): b for b in BASE_NAMES}
_ALIASES.update({"桔梗": "Kikyo", "マヌカ": "Manuka", "戚风": "Chiffon", "シフォン": "Chiffon",
                 "信浓": "Shinano", "しなの": "Shinano", "萌ちゃん": "Moe", "ライム": "Lime",
                 "セレスティア": "Selestia", "ミルフィ": "Milfy", "薄荷": "Hakka"})
_BASE = re.compile(r"(?<![a-z])(?:" + "|".join(map(re.escape, _ALIASES)) + r")(?![a-z])", re.I)
_VERSION = re.compile(r"(?i)(?:[\s_.-]*(?:ver(?:sion)?|v)[._ -]*\d+(?:[._-]\d+)*|[\s_-]+\d+\.\d+(?:\.\d+)*)(?:\s*\(修订版\))?$")
_MODEL_DIR = re.compile(r"^(?:模型(?:\d+件)?|素体|本体|原模|avatars?|avatar[ _-]?base|3dキャラクター|角色模型)$", re.I)
_PRODUCT = re.compile(r"(?<!\d)([1-9]\d{5,7})(?!\d)")
_SUPPORT = re.compile(r"(?i)(?<![a-z])(?:m[ae]terials?(?:pack)?|textures?|psd|resources?)(?![a-z])|材质包|先导入")
_SEP = re.compile(r"[\W_]+")
_PACK = {".zip", ".7z", ".rar", ".unitypackage"}
_FORMAT_ORDER = {".unitypackage": 0, ".prefab": 1, ".vrm": 2, ".zip": 3, ".7z": 4, ".rar": 5, ".fbx": 6}


def infer_bases(text: str) -> list[str]:
    return list(dict.fromkeys(_ALIASES[m[0].casefold()] for m in _BASE.finditer(text)))


def _title(text: str) -> str:
    text = _VERSION.sub("", text)
    text = _BASE.sub(" ", text)
    text = re.sub(r"(?i)(?<![a-z])for(?![a-z])|対応|适配|専用|ちゃん用", " ", text)
    return re.sub(r"[\s_,&+]+", " ", text).strip(" .-()[]【】@")


def _key(text: str) -> str:
    return _SEP.sub("", text).casefold()


def _zip_model(path: Path) -> str:
    """Only read the central directory. An outfit for X is not avatar X."""
    try:
        with zipfile.ZipFile(path) as z:
            names = [Path(n) for n in z.namelist() if n.lower().endswith((".fbx", ".unitypackage"))]
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
        return ""
    slug = _key(_VERSION.sub("", path.stem))
    kinds = {p.suffix.lower() for p in names if _key(_VERSION.sub("", p.stem)) == slug}
    if slug and kinds == {".unitypackage", ".fbx"}:
        return _VERSION.sub("", path.stem)
    return ""


def classify(path: Path, relative: Path, category: str, *, model_folder: bool = False) -> tuple[str, list[str]]:
    ext = path.suffix.lower()
    stem = path.stem
    bases = infer_bases(stem)
    dirs = relative.parts[:-1]
    if not bases and not _SUPPORT.search(stem):
        for part in reversed(dirs):
            if "合集" in part or "fullset" in part.casefold():
                break
            bases = infer_bases(part)
            if bases:
                break
    if ext == ".vrm":
        return "素体", bases
    if ext not in _PACK | {".fbx", ".prefab", ".obj"}:
        return ("材质" if ext == ".mat" else "未分类" if category == "素体" else category), bases
    if re.search(r"(?i)mochifitter|[._ -]profile\b", stem):
        return "插件", bases
    if _SUPPORT.search(stem) or re.search(r"(?i)colorpack|makeup|肌テクスチャ", stem):
        return "材质", bases
    if category not in ("未分类", "素体"):
        return category, bases
    pure = not _key(_title(stem)) and len(bases) == 1
    model_dir = model_folder or any(_MODEL_DIR.fullmatch(p) for p in dirs)
    # A package named just "Moe" under a numbered outfit is an adaptation.
    if pure and any(re.search(r"(?i)full[ _-]?set|stockings|多适配|対応衣装", p) for p in dirs):
        return "衣服", bases
    if pure and (model_dir or (not dirs and not _PRODUCT.search(path.parent.name)) or
                 bases[0] in infer_bases(path.parent.name) or
                 (path.parent.name.casefold() in {"fbx", "body"} and
                  any(bases[0] in infer_bases(d) for d in dirs if "合集" not in d))):
        return "素体", bases
    if ext == ".zip" and (not bases or pure):
        title = _zip_model(path)
        if title:
            return "素体", bases or [title]
    if model_dir and (ext in _PACK or ext == ".prefab" or not re.search("(?i)kisekae|kaihen|cloth|hair", stem)):
        return "素体", bases or [_VERSION.sub("", stem)]
    if category == "素体" and (len(bases) > 1 or re.search(r"(?i)対応|适配|for[_ -]", stem)):
        return "未分类", bases
    return category, bases


def _scope(folders: tuple[str, ...], root: str, title: str) -> tuple[str, str]:
    """Prefer a BOOTH number, else peel only version/adaptation subdirectories."""
    for part in reversed(folders):
        found = _PRODUCT.search(part)
        if found and not re.fullmatch(r"20\d{6}", found[1]):
            return "booth/" + found[1], part
    end = len(folders)
    while end > 0:
        parent = folders[end - 1]
        clean = _key(_title(parent))
        if clean and (end == 1 or clean != _key(title)) and not _SUPPORT.fullmatch(parent) and parent.casefold() != "fbx":
            break
        end -= 1
    return "/".join(folders[:end]).casefold(), folders[end - 1] if end else root


def _rank(row: dict) -> tuple:
    return (not bool(row["bases"]), _FORMAT_ORDER.get(row["ext"], 10), row["name"].casefold())


def group_items(items: list[dict]) -> list[dict]:
    """Merge matching labels inside a product, never by character name alone."""
    groups = defaultdict(list)
    titles = {}
    extra = []
    by_scope = defaultdict(set)
    folders = defaultdict(set)
    for row in items:
        if row.get("origin_source") != "desktop_scan":
            groups[row["id"]].append(row)
            continue
        rel = Path(row["note"] or row["name"])
        title = _title(rel.stem)
        scope, parent = _scope(rel.parts[:-1], row["source_name"], title)
        bucket = (row["source_id"], scope)
        if row["category"] == "素体":
            label = " ".join(row["bases"]) or _VERSION.sub("", rel.stem)
            family = (row["source_id"], "base", _key(label))
            titles[family] = label
        elif (row["kind"] in {"image", "material"} or _SUPPORT.search(rel.stem)
              or (row["ext"] == ".fbx" and re.search(r"(?i)kisekae|kaihen", rel.stem))):
            extra.append((row, bucket, _key(_SUPPORT.sub("", title)) or _key(rel.stem), rel, parent))
            continue
        elif row["ext"] in _PACK | {".fbx", ".obj", ".prefab"} and (row["bases"] or scope.startswith("booth/")):
            label = title or _PRODUCT.sub("", parent).strip(" -_") or parent
            family = (*bucket, "item", _key(label))
            titles.setdefault(family, label)
        else:
            family = row["id"]
        groups[family].append(row)
        if isinstance(family, tuple):
            by_scope[bucket].add(family)
            if rel.parts[:-1]:
                folders[(row["source_id"], rel.parts[:-1])].add(family)
    # A cover or shared material is attached only if the product is unambiguous.
    attachments = defaultdict(list)
    for row, bucket, stem, rel, parent in extra:
        candidates = by_scope.get(bucket, set())
        same = [k for k in candidates if k[-1] == stem]
        family = None
        if len(same) == 1:
            family = same[0]
        elif len(candidates) == 1 and bucket[1].startswith("booth/") and (
                row["kind"] in {"image", "mesh"} or not _key(_SUPPORT.sub("", _title(rel.stem)))):
            family = next(iter(candidates))
        if family is None:
            for n in range(len(rel.parts) - 1, 0, -1):
                parts = rel.parts[:n]
                local = folders.get((row["source_id"], parts))
                if local:
                    if len(local) == 1 and (n > 1 or "合集" not in parts[-1]):
                        family = next(iter(local))
                    break
                if _SUPPORT.search(parts[-1]):
                    title = _key(_SUPPORT.sub("", _title(parts[-1])))
                    match = (row["source_id"], "/".join(parts[:-1]).casefold(), "item", title)
                    if title and match in groups:
                        family = match
                        break
        if family is None:
            # Keep separate texture folders browsable as albums instead of
            # presenting every UV mask as a separate outfit.
            album = next((i for i, part in enumerate(rel.parts[:-1])
                          if re.fullmatch(r"(?i)textures?|tex(?:png)?|tx|png|uv|贴图|纹理", part)), None)
            number = re.match(r"^(\d{6,8})[ _-]image[ _-]\d+$", rel.stem, re.I)
            if row["kind"] == "image" and bucket[1].startswith("booth/"):
                family = (*bucket, "pictures")
                titles[family] = parent + " · 图集"
                groups[family].append(row)
            elif row["kind"] == "image" and (album is not None or number):
                path = Path(*rel.parts[:album+1]) if album is not None else rel.parent
                name = number[1] if number else (path.parent.name or row["source_name"])
                family = (row["source_id"], "images", str(path), number[1] if number else "")
                titles[family] = name + (" · 图集" if number else " · 贴图")
                groups[family].append(dict(row, category="材质" if album is not None else row["category"]))
            elif row["kind"] == "image" and row["category"] == "材质" and len(rel.parts) >= 3:
                family = (row["source_id"], "textures", str(rel.parent))
                titles[family] = rel.parent.name + " · 贴图"
                groups[family].append(row)
            else:
                groups[row["id"]].append(row)
        else:
            attachments[family].append(row)

    result = []
    for key, files in groups.items():
        if len(files) == 1 and not attachments.get(key):
            result.append(files[0])
            continue
        primary = sorted(files, key=_rank)
        main = primary[0]
        bases = sorted({b for f in primary for b in f["bases"]})
        cat = main["category"]
        if cat == "未分类" and len(bases) >= 2 and any(f["ext"] in _PACK for f in primary):
            cat = "衣服"
        variants = [dict(f, category=cat) if f["category"] == "未分类" else f for f in primary]
        variants.extend(attachments.get(key, []))
        covers = [f["thumbnail_path"] for f in variants if f["thumbnail_path"] and
                  not re.search(r"(?i)闲鱼|[\\/](?:textures?|uv|tx|tex|贴图)[\\/]|_(?:body|face|hair|uv)\b", f["thumbnail_path"])]
        cover = next((p for p in covers if _key(Path(p).stem) == key[-1]), None)
        if not cover:
            cover = next((p for p in covers if Path(p).stem.isdigit() and len(Path(p).stem) >= 6), None)
        if not cover:
            cover = covers[0] if covers else (main["thumbnail_path"] if main["kind"] == "image" else None)
        result.append(dict(main, display_name=titles[key], category=cat,
                           bases=bases, variants=variants, primary_count=len(primary), thumbnail_path=cover))
    result.sort(key=lambda it: (it["kind"] == "image", it["ext"] not in _PACK | {".vrm"},
                                -len(it["bases"]), str(it.get("display_name", it["name"])).casefold()))
    return result
