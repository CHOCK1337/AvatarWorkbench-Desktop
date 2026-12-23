"""Local VRChat asset catalog scanner and read-only inspector (.unitypackage/.prefab/image/mesh)."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
import threading
import zipfile
import os
from pathlib import Path
import re
import struct
import tarfile
from urllib.parse import quote

from .catalog_groups import classify, infer_bases, group_items
from .catalog_covers import resolve_covers
from .paths import (
    ALLOWED_IMAGE_EXTS,
    MediaAllowlist,
    atomic_write_json,
    get_desktop_data_root,
    get_editor_dir,
    normalize_path_key,
    read_json_safe,
    utc_now_iso,
)

# Exact order matching WorkbenchCategories.cs
CATEGORY_ORDER = [
    "素体", "衣服", "头发", "配饰", "道具", "材质",
    "面捕", "插件", "动作", "音效", "字体", "其他", "未分类",
]
ALL_CATEGORIES = ["全部", *CATEGORY_ORDER]

SCAN_EXTS = {
    ".unitypackage": ("unitypackage", "unitypackage"),
    ".zip": ("archive", "archive"),
    ".7z": ("archive", "info"),
    ".rar": ("archive", "info"),
    ".vrm": ("avatar", "info"),
    ".anim": ("animation", "info"),
    ".obj": ("mesh", "mesh"),
    ".fbx": ("mesh", "mesh"),
    ".prefab": ("prefab", "prefab"),
    ".mat": ("material", "info"),
    ".unity": ("other", "info"),
    **{ext: ("image", "image") for ext in ALLOWED_IMAGE_EXTS},
}

_CATEGORY_ALIASES = {
    "": "未分类", "未分类": "未分类", "unknown": "未分类",
    "avatar": "素体", "base": "素体", "avatar base": "素体", "3dキャラクター": "素体", "3d character": "素体", "素体": "素体",
    "clothes": "衣服", "clothing": "衣服", "outfit": "衣服", "衣装": "衣服", "服装": "衣服", "3d衣装": "衣服", "3d clothing": "衣服", "衣服": "衣服",
    "hair": "头发", "hair style": "头发", "发型": "头发", "髪型": "头发", "頭髪": "头发", "头发": "头发",
    "accessory": "配饰", "accessories": "配饰", "饰品": "配饰", "装饰": "配饰", "3d装飾品": "配饰", "3d accessory": "配饰", "配饰": "配饰",
    "prop": "道具", "props": "道具", "gimmick": "道具", "3d小道具": "道具", "3d prop": "道具", "道具": "道具",
    "material": "材质", "texture": "材质", "makeup": "材质", "skin": "材质", "妆容": "材质", "皮肤": "材质",
    "贴图": "材质", "纹理": "材质", "3dテクスチャ": "材质", "3d texture": "材质", "材质": "材质",
    "face tracking": "面捕", "facetracking": "面捕", "面捕": "面捕",
    "plugin": "插件", "tool": "插件", "tools": "插件", "工具": "插件", "插件": "插件",
    "animation": "动作", "pose": "动作", "姿势": "动作", "表情": "动作", "动作": "动作",
    "audio": "音效", "sound": "音效", "音声": "音效", "音效": "音效",
    "font": "字体", "字体": "字体",
    "other": "其他", "others": "其他", "その他": "其他", "其他": "其他",
}

_INFER_RULES = [
    ("面捕", re.compile(r"面捕|face[ _-]?tracking", re.I)),
    ("头发", re.compile(r"头发|发型|髪型|ヘア|(?<![a-z])hair(?![a-z])", re.I)),
    ("衣服", re.compile(r"衣服|衣装|服装|水着|衣裙|ワンピース|(?<![a-z])(?:dress|outfit|clothes|swimsuit|stockings|clothing|skirt|coat|jacket|shirt|uniform)(?![a-z])", re.I)),
    ("材质", re.compile(r"妆容|贴图|纹理|メイク|(?<![a-z])(?:makeup|texture|matcap|shader)(?![a-z])", re.I)),
    ("配饰", re.compile(r"配饰|饰品|アクセサリー|(?<![a-z])(?:accessor(?:y|ies)|hat|glasses|ribbon|earring|choker)(?![a-z])", re.I)),
    ("道具", re.compile(r"道具|ギミック|(?<![a-z])(?:prop|gimmick)(?![a-z])", re.I)),
    ("插件", re.compile(r"插件|(?<![a-z])plugin(?![a-z])", re.I)),
    ("动作", re.compile(r"动作|姿势|(?<![a-z])(?:animation|pose|emote)(?![a-z])", re.I)),
    ("音效", re.compile(r"音效|効果音|(?<![a-z])sfx(?![a-z])", re.I)),
    ("素体", re.compile(r"素体|本体|オリジナル\s*3dモデル|(?<![a-z])avatar[ _-]?base(?![a-z])", re.I)),
]

_INDEX_VERSION = 2
_WRITE_LOCK = threading.Lock()
_COMPANION_COVER_NAMES = ("preview.png", "cover.png", "thumb.png", "thumbnail.png", "preview.jpg", "cover.jpg")
_SKIP_SCAN_DIRS = {".git", "Library", "Temp", "Obj", "Logs", "__pycache__", "node_modules", "AvatarAssemblerImportStaging", "AvatarAssemblerJobs"}


def normalize_category(raw: str | None) -> str:
    val = str(raw or "").strip()
    mapped = _CATEGORY_ALIASES.get(val.lower())
    if mapped:
        return mapped
    return val[:48] if val else "未分类"


def infer_category(name: str, kind: str, declared: str | None = None) -> str:
    if declared and str(declared).strip():
        return normalize_category(declared)
    if kind == "animation":
        return "动作"
    if kind == "plugin":
        return "插件"
    for cat, regex in _INFER_RULES:
        if regex.search(name or ""):
            return cat
    return "未分类"


def _media_url(path: Path) -> str:
    return "/api/media?path=" + quote(str(path), safe="")


def _library_path() -> Path:
    return get_desktop_data_root() / "library.json"


def _load_library() -> dict:
    # This app owns library.json. Large legitimate libraries exceed the 8 MiB
    # limit used for external documents. Never silently overwrite a failed read.
    try:
        with _library_path().open("r", encoding="utf-8-sig") as stream:
            doc = json.load(stream)
    except FileNotFoundError:
        return {"format": "avatar-workbench-desktop-library-v1", "directories": [], "items": []}
    if not (isinstance(doc, dict) and isinstance(doc.get("directories"), list) and isinstance(doc.get("items"), list)):
        raise ValueError("素材索引格式无效，原索引已保留")
    return doc


def _save_library(doc: dict) -> None:
    atomic_write_json(_library_path(), doc)
    _index.cache_clear()


def _walk(folder: Path, recursive: bool, errors: list[str]):
    try:
        with os.scandir(folder) as entries:
            files = sorted(entries, key=lambda entry: entry.name)
    except OSError as exc:
        errors.append(str(exc))
        return
    subdirs = []
    assets = []
    for entry in files:
        try:
            if entry.is_dir(follow_symlinks=False):
                if recursive and entry.name not in _SKIP_SCAN_DIRS and not (hasattr(entry, "is_junction") and entry.is_junction()):
                    subdirs.append(Path(entry.path))
            elif os.path.splitext(entry.name)[1].lower() in SCAN_EXTS and entry.is_file(follow_symlinks=False):
                assets.append(entry)
        except OSError as exc:
            errors.append(str(exc))
    yield folder, assets
    for child in subdirs:
        yield from _walk(child, True, errors)


def _item_id(path_str: str) -> str:
    return hashlib.sha256(normalize_path_key(path_str).encode("utf-8")).hexdigest()[:16]


def scan_directory(directory_path: str, allowlist: MediaAllowlist, *, recursive: bool = True,
                   max_items: int | None = None, progress=None) -> dict:
    root = Path(directory_path).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"目录不存在: {root}")
    allowlist.add_root(root)
    dir_id = _item_id(str(root))
    scanned_items = []
    errors = []
    truncated = False
    model_folder = bool(re.fullmatch(r"模型(?:\d+件)?|素体|本体|avatars?", root.name, re.I))
    for folder, entries in _walk(root, recursive, errors):
        images = {e.name.casefold(): e.path for e in entries if os.path.splitext(e.name)[1].lower() in ALLOWED_IMAGE_EXTS}
        cover = next((images[n] for n in _COMPANION_COVER_NAMES if n in images), None)
        if not cover:
            cover = next((p for n, p in images.items() if re.fullmatch(r"[a-f0-9-]{32,36}\.(png|jpe?g)", n)), None)
        for entry in entries:
            if max_items is not None and len(scanned_items) >= max_items:
                truncated = True
                break
            fp = Path(entry.path)
            ext = fp.suffix.lower()
            kind, preview_kind = SCAN_EXTS[ext]
            try:
                st = entry.stat(follow_symlinks=False)
                mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
            except (OSError, ValueError, OverflowError) as exc:
                errors.append(str(exc))
                continue
            thumb = entry.path if kind == "image" else None
            if images and not thumb:
                stem = fp.stem.casefold()
                thumb = next((images[stem + x] for x in (".png", ".jpg", ".jpeg", ".webp") if stem + x in images), cover)
            # Keep tiny package previews cheap. Large packages are opened on demand.
            if not thumb and ext == ".unitypackage" and st.st_size <= 256 * 1024:
                thumb = _extract_first_unitypackage_preview(fp, st.st_size, st.st_mtime, allowlist)
            relative = fp.relative_to(root)
            rel_hint = str(relative)
            category = infer_category(rel_hint, kind)
            if category == "未分类" and not model_folder:
                category = infer_category(root.name, kind)
            category, bases = classify(fp, relative, category, model_folder=model_folder)
            scanned_items.append({
                "id": _item_id(entry.path), "name": entry.name, "path": entry.path,
                "kind": kind, "ext": ext, "category": category, "bases": bases,
                "size_bytes": st.st_size, "mtime": mtime, "thumbnail_path": str(thumb) if thumb else None,
                "preview_kind": preview_kind, "source_id": dir_id, "source_name": root.name or str(root),
                "origin_source": "desktop_scan", "note": rel_hint if rel_hint != entry.name else "",
            })
            if progress and len(scanned_items) % 250 == 0:
                progress(len(scanned_items))
        if truncated:
            break
    if errors and not scanned_items:
        raise OSError(errors[0])
    dir_rec = {"id": dir_id, "path": str(root), "name": root.name or str(root),
               "count": len(scanned_items), "origin": "desktop", "index_version": _INDEX_VERSION,
               "scanned_at": utc_now_iso(), "truncated": truncated, "skipped": len(errors)}
    with _WRITE_LOCK:
        lib = _load_library()
        lib["directories"] = [d for d in lib["directories"] if d.get("id") != dir_id] + [dir_rec]
        lib["items"] = [it for it in lib["items"] if it.get("source_id") != dir_id]
        lib["items"].extend(scanned_items)
        _save_library(lib)
    return {"directory": dir_rec, "added_items": len(scanned_items), "total_items": len(lib["items"])}


def remove_directory(directory_id: str) -> dict:
    with _WRITE_LOCK:
        return _remove_directory(directory_id)


def _remove_directory(directory_id: str) -> dict:
    lib = _load_library()
    before = len(lib["directories"])
    lib["directories"] = [d for d in lib["directories"] if d.get("id") != directory_id]
    if len(lib["directories"]) == before:
        raise FileNotFoundError(f"未找到目录 ID: {directory_id}")
    lib["items"] = [it for it in lib["items"] if it.get("source_id") != directory_id]
    _save_library(lib)
    return {"removed": True, "directory_id": directory_id, "total_items": len(lib["items"])}


def _load_sources_json_items(project_path: str | None, allowlist: MediaAllowlist) -> tuple[list[dict], list[dict]]:
    if not project_path:
        return [], []
    ed_dir = get_editor_dir(project_path)
    src_doc = read_json_safe(ed_dir / "sources.json", None)
    if not isinstance(src_doc, dict):
        return [], []

    dirs_out: list[dict] = []
    items_out: list[dict] = []
    for entry in (src_doc.get("directories") or []):
        if not isinstance(entry, dict):
            continue
        dpath = str(entry.get("path") or "").strip()
        if not dpath:
            continue
        did = str(entry.get("id") or _item_id(dpath))
        dname = str(entry.get("name") or Path(dpath).name or dpath)
        dirs_out.append({
            "id": did,
            "path": dpath,
            "name": dname,
            "count": 0,
            "origin": "sources_json",
        })
        if Path(dpath).is_dir():
            allowlist.add_root(dpath)

    for ref in (src_doc.get("references") or []):
        if not isinstance(ref, dict):
            continue
        rpath = str(ref.get("path") or "").strip()
        rname = str(ref.get("name") or (Path(rpath).name if rpath else "引用素材"))
        ext = Path(rpath).suffix.lower() if rpath else ""
        spec = SCAN_EXTS.get(ext, ("other", "info"))
        kind, preview_kind = str(ref.get("kind") or spec[0]), spec[1]
        thumb = str(ref.get("thumbnail") or "").strip() or None
        if thumb and Path(thumb).is_file():
            allowlist.add_root(Path(thumb).parent)
        else:
            thumb = None
        if rpath and Path(rpath).is_file():
            allowlist.add_root(Path(rpath).parent)
        items_out.append({
            "id": str(ref.get("id") or _item_id(rpath or rname)),
            "name": rname,
            "path": rpath,
            "kind": kind,
            "ext": ext,
            "category": infer_category(rname, kind, ref.get("category")),
            "bases": list(ref.get("bases") or []) if isinstance(ref.get("bases"), list) else infer_bases(rname),
            "size_bytes": Path(rpath).stat().st_size if rpath and Path(rpath).is_file() else 0,
            "mtime": "",
            "thumbnail_path": thumb,
            "preview_kind": preview_kind,
            "source_id": str(ref.get("source_id") or "sources_json"),
            "source_name": "工程引用 (sources.json)",
            "origin_source": str(ref.get("origin_source") or "sources_json"),
            "note": str(ref.get("note") or ""),
        })
    return dirs_out, items_out


def _stamp(path: Path):
    try:
        st = path.stat()
        return (path, st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return (path, None, None)


def _search_text(row: dict) -> str:
    # A collection named after four bases is not evidence that every item fits
    # all four. Keep explicit per-file matches and searchable product directories.
    path = row["path"]
    if "合集" in path:
        path = "/".join(p for p in Path(path).parts if "合集" not in p)
    return " ".join([row["name"], path, row["category"], row.get("display_name", ""),
                     row.get("note", "") if row["origin_source"] != "desktop_scan" else "", *row["bases"]]).casefold()


@lru_cache(maxsize=2)
def _index(library_stamp, sources_stamp, project_path, allowlist, grouped):
    lib = _load_library()
    dirs = [dict(d, needs_rescan=d.get("index_version") != _INDEX_VERSION) for d in lib["directories"]]
    for d in dirs:
        allowlist.add_root(d.get("path"))
    allowlist.add_root(get_desktop_data_root() / "cache" / "unitypackage_previews")
    src_dirs, src_items = _load_sources_json_items(project_path, allowlist)
    existing = {d["id"] for d in dirs}
    dirs.extend(d for d in src_dirs if d["id"] not in existing)
    unique = {}
    for row in lib["items"] + src_items:
        unique.setdefault(row["id"], row)
    rows = group_items(list(unique.values()))
    if not grouped:
        # The same concrete variant must keep its category when toggling 逐文件.
        members = {v["id"]: v for family in rows for v in family.get("variants", [family])}
        rows = [members[key] for key in unique]
    resolve_covers(rows, unique.values())
    counts = dict.fromkeys(ALL_CATEGORIES, 0)
    counts["全部"] = len(rows)
    bases = set()
    search = []
    for row in rows:
        cat = row["category"]
        counts[cat] = counts.get(cat, 0) + 1
        bases.update(row["bases"])
        text = _search_text(row)
        if "variants" in row:
            text += " " + " ".join(_search_text(v) for v in row["variants"] if v["id"] != row["id"])
        search.append((row, text))
    return dirs, counts, sorted(bases), search, len(unique)


def query_catalog(project_path: str | None, allowlist: MediaAllowlist, *, query: str = "", category: str = "",
                  base: str = "", source_id: str = "", offset: int = 0, limit: int = 60, grouped: bool = True) -> dict:
    src = _stamp(get_editor_dir(project_path) / "sources.json") if project_path else None
    dirs, counts, bases, search, file_count = _index(_stamp(_library_path()), src, project_path, allowlist, grouped)
    tokens = query.casefold().split()
    cat = category.strip()
    base = base.strip().casefold()
    canonical = next((b for b in bases if b.casefold() == base), base)
    offset = max(0, int(offset))
    limit = max(1, min(200, int(limit)))
    matches = []
    for row, text in search:
        if cat and cat != "全部" and row["category"] != cat:
            continue
        if source_id and row["source_id"] != source_id:
            continue
        if canonical and canonical not in row["bases"]:
            continue
        if tokens and not all(t in text for t in tokens):
            continue
        matches.append(row)
    if offset >= len(matches):
        offset = max(0, (len(matches) - 1) // limit) * limit
    page = []
    for row in matches[offset:offset+limit]:
        current = row.copy()
        if "variants" in row:
            options = [v for v in row["variants"][:row["primary_count"]] if not canonical or canonical in v["bases"]]
            if tokens:
                def score(v):
                    title = (v["name"] + " " + " ".join(v["bases"])).casefold()
                    return (sum(t in title for t in tokens), v["kind"] != "image")
                best = max(options, key=score)
            else:
                best = options[0]
            current.update(best)
            for field in ("bases", "category", "thumbnail_path"):
                current[field] = row[field]
        thumb = current.get("thumbnail_path")
        current["thumbnail_url"] = _media_url(Path(thumb)) if thumb else None
        page.append(current)
    return {"total": len(matches), "file_count": file_count, "offset": offset, "limit": limit,
            "categories": ALL_CATEGORIES, "category_counts": counts.copy(), "bases": list(bases),
            "directories": list(dirs), "items": page}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_image_dims(data: bytes) -> tuple[int, int]:
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    if data.startswith(b"\xff\xd8"):
        pos = 2
        while pos + 4 <= len(data):
            if data[pos] != 0xFF:
                break
            while pos < len(data) and data[pos] == 0xFF:
                pos += 1
            if pos >= len(data):
                break
            marker = data[pos]
            pos += 1
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if pos + 2 > len(data):
                break
            size = struct.unpack(">H", data[pos:pos + 2])[0]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3) and size >= 8:
                h, w = struct.unpack(">HH", data[pos + 3:pos + 7])
                return w, h
            if marker == 0xDA:
                break
            pos += size
    if data.startswith((b"GIF87a", b"GIF89a")) and len(data) >= 10:
        return struct.unpack("<HH", data[6:10])
    if data.startswith(b"BM") and len(data) >= 26:
        w, h = struct.unpack("<ii", data[18:26])
        return abs(w), abs(h)
    return 0, 0


def _classify_asset_ext(rel_path: str) -> str:
    ext = Path(rel_path).suffix.lower()
    if ext == ".prefab":
        return "Prefabs"
    if ext in (".fbx", ".obj", ".mesh", ".asset"):
        return "Meshes" if ext in (".fbx", ".obj", ".mesh") else "Other"
    if ext == ".mat":
        return "Materials"
    if ext in (".png", ".jpg", ".jpeg", ".tga", ".psd", ".tif", ".tiff", ".webp", ".exr"):
        return "Textures"
    if ext in (".anim", ".controller", ".overridecontroller"):
        return "Animations"
    if ext in (".cs", ".dll", ".asmdef"):
        return "Scripts"
    if ext in (".shader", ".hlsl", ".cginc", ".shadergraph"):
        return "Shaders"
    return "Other"


def _extract_first_unitypackage_preview(path: Path, size_bytes: int, mtime: float, allowlist: MediaAllowlist) -> Path | None:
    """Eagerly extract the first valid PNG preview inside a .unitypackage for library cards."""
    try:
        key = _sha256_file(path)[:16] if size_bytes <= 64 * 1024 * 1024 else hashlib.sha256(
            f"{path}|{size_bytes}|{int(mtime)}".encode("utf-8")
        ).hexdigest()[:16]
        cache_dir = get_desktop_data_root() / "cache" / "unitypackage_previews" / key
        if cache_dir.is_dir():
            existing = next(iter(sorted(cache_dir.glob("*.png"))), None)
            if existing is not None and existing.is_file():
                allowlist.add_root(cache_dir)
                return existing
        with tarfile.open(path, "r:*") as tf:
            for member in tf:
                if member.offset_data > 4 * 1024 * 1024:
                    break
                if member.size > 4 * 1024 * 1024:
                    break
                if not member.isfile() or member.size <= 0:
                    continue
                parts = member.name.strip("./").split("/")
                if len(parts) < 2 or parts[-1] != "preview.png":
                    continue
                fobj = tf.extractfile(member)
                if not fobj:
                    continue
                data = fobj.read()
                if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                    continue
                cache_dir.mkdir(parents=True, exist_ok=True)
                guid = re.sub(r"[^A-Za-z0-9_-]", "", parts[0])[:24] or "preview"
                out_file = cache_dir / f"{guid}.png"
                out_file.write_bytes(data)
                allowlist.add_root(cache_dir)
                return out_file
    except (tarfile.TarError, OSError, EOFError, ValueError):
        return None
    return None


def _inspect_unitypackage(path: Path, sha256: str, allowlist: MediaAllowlist) -> dict:
    breakdown = {k: 0 for k in ("Prefabs", "Meshes", "Materials", "Textures", "Animations", "Scripts", "Shaders", "Other")}
    asset_paths: list[str] = []
    preview_paths: list[str] = []
    entry_count = 0

    cache_dir = get_desktop_data_root() / "cache" / "unitypackage_previews" / sha256[:16]
    cache_dir.mkdir(parents=True, exist_ok=True)
    allowlist.add_root(cache_dir)

    with tarfile.open(path, "r:*") as tf:
        for member in tf:
            entry_count += 1
            parts = member.name.strip("./").split("/")
            if len(parts) < 2 or not member.isfile():
                continue
            guid, leaf = parts[0], parts[-1]
            if leaf == "pathname":
                fobj = tf.extractfile(member)
                if fobj:
                    raw_line = fobj.read(4096).decode("utf-8", errors="replace").splitlines()
                    if raw_line:
                        ap = raw_line[0].strip()
                        asset_paths.append(ap)
                        bucket = _classify_asset_ext(ap)
                        breakdown[bucket] += 1
            elif leaf == "preview.png" and len(preview_paths) < 4 and member.size <= 4 * 1024 * 1024:
                fobj = tf.extractfile(member)
                if fobj:
                    out_file = cache_dir / f"{re.sub(r'[^A-Za-z0-9_-]', '', guid)[:24] or len(preview_paths)}.png"
                    if not out_file.is_file():
                        data = fobj.read()
                        if data.startswith(b"\x89PNG\r\n\x1a\n"):
                            out_file.write_bytes(data)
                    if out_file.is_file():
                        preview_paths.append(str(out_file))

    return {
        "entry_count": entry_count,
        "asset_count": len(asset_paths),
        "preview_paths": preview_paths,
        "preview_urls": [_media_url(Path(p)) for p in preview_paths],
        "breakdown": breakdown,
        "sample_paths": sorted(asset_paths)[:60],
    }


def _inspect_prefab(path: Path) -> dict:
    max_read = 2 * 1024 * 1024
    size = path.stat().st_size
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        text = fh.read(max_read)
    comp_counts: dict[str, int] = {}
    mesh_refs: list[str] = []
    mat_refs: list[str] = []
    game_objects = 0
    for line in text.splitlines():
        s = line.strip()
        if s.endswith(":") and not s.startswith("-") and s[:-1].isidentifier():
            tag = s[:-1]
            if tag == "GameObject":
                game_objects += 1
            elif tag not in ("PrefabInstance", "Transform", "RectTransform", "OcclusionCullingSettings"):
                if tag.endswith(("Renderer", "Collider", "Constraint", "Behaviour", "Animator", "Source", "Component")):
                    comp_counts[tag] = comp_counts.get(tag, 0) + 1
        elif s.startswith("m_Mesh:"):
            if s not in mesh_refs and len(mesh_refs) < 20:
                mesh_refs.append(s[:120])
        elif s.startswith("m_Materials:"):
            if s not in mat_refs and len(mat_refs) < 20:
                mat_refs.append(s[:120])
        elif s.startswith("m_Script:"):
            if "MonoBehaviour" in text:
                comp_counts["MonoBehaviour"] = comp_counts.get("MonoBehaviour", 0) + 1
    components = [{"type": k, "count": v} for k, v in sorted(comp_counts.items(), key=lambda kv: -kv[1])][:20]
    return {
        "name": path.stem,
        "game_objects": game_objects,
        "components": components,
        "mesh_refs": mesh_refs,
        "material_refs": mat_refs,
        "truncated": size > max_read,
    }


def inspect_asset(path_str: str, allowlist: MediaAllowlist) -> dict:
    p = Path(path_str)
    if not p.is_file():
        raise FileNotFoundError(f"素材文件不存在: {p}")
    ext = p.suffix.lower()
    st = p.stat()
    sha = _sha256_file(p) if ext != ".zip" and st.st_size <= 64 * 1024 * 1024 else ""
    spec = SCAN_EXTS.get(ext, ("other", "info"))
    _, preview_kind = spec
    result: dict = {
        "path": str(p),
        "name": p.name,
        "ext": ext,
        "size_bytes": st.st_size,
        "sha256": sha,
        "preview_kind": preview_kind,
    }
    if preview_kind == "image":
        allowlist.add_root(p.parent)
        w, h = _read_image_dims(p.read_bytes()) if st.st_size <= 24 * 1024 * 1024 else (0, 0)
        result["image"] = {"width": w, "height": h, "url": _media_url(p), "path": str(p)}
    elif ext == ".zip":
        with zipfile.ZipFile(p) as z:
            paths = [n for n in z.namelist() if not n.endswith("/")]
        paths.sort(key=lambda n: Path(n).suffix.lower() not in (".unitypackage", ".fbx", ".vrm"))
        result["archive"] = {"asset_count": len(paths), "sample_paths": paths[:60]}
    elif ext == ".unitypackage":
        result["unitypackage"] = _inspect_unitypackage(p, sha or hashlib.sha256(str(p).encode()).hexdigest(), allowlist)
    elif ext == ".prefab":
        result["prefab"] = _inspect_prefab(p)
    elif ext in (".obj", ".fbx"):
        result["mesh"] = {"format": ext.lstrip("."), "truncated": st.st_size > 20 * 1024 * 1024}
    return result
