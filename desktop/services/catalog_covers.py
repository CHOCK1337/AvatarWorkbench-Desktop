"""Resolve actual local product pictures without changing the staged asset or reading images during search."""
from __future__ import annotations

from collections import defaultdict
import io
from pathlib import Path
import re
import tarfile
import unicodedata
import zipfile
import zlib

from .catalog_groups import _title
from .paths import get_desktop_data_root, read_json_safe, atomic_write_json, ALLOWED_IMAGE_EXTS

_ID = re.compile(r"(?<!\d)([1-9]\d{5,7})(?!\d)")
_HASH = re.compile(r"(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})(?:_base_resized)?", re.I)
_SKIP = re.compile(
    r"(?i)闲鱼|教程|解说|説明|導入|安装|设置|说明|手順|贴图|纹理|設定|利用規約|"
    r"(?<![a-z])(?:tex(?:ture|png)?s?|tx|uv\d*|matcap|mat(?:erials?)?|guide|howto|tutorial|"
    r"normal|alpha|mask|roughness|metallic|albedo|readme|manual|psd|instructions?|setup|settings?|screenshot)(?![a-z])"
)
_COMMON = {"preview", "cover", "thumb", "thumbnail", "main", "商品图", "封面", "サムネイル"}
_GENERIC = _COMMON | {"衣服", "衣装", "服装", "素材", "模型", "原模", "配饰", "头发", "道具",
                      "fullset", "fullpack", "unitypackage", "fbx", "prefab", "assets", "outfits"}


def _key(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def _number(text):
    if _HASH.fullmatch(text):
        return None
    match = _ID.search(text)
    return match[1] if match and not re.fullmatch("20[0-9]{6}", match[1]) else None


def _meaningful(text):
    return len(text) >= 3 and text not in _GENERIC and not text.isdigit()


def _image_titles(stem):
    yield _key(stem)
    stem = _ID.sub("", stem)
    stem = re.sub(r"(?i)^\s*(?:\[VRChat\]|【VRChat】)|[\s_-]+full[\s_-]*(?:set|pack)[\s_-]*$", "", stem).strip(" _-")
    yield _key(stem)
    # Product previews in a flat archive often have a display name in brackets
    # followed by a language, full-pack or supported-avatar label.
    for label in re.findall(r"[【『\[(]([^】』\])]+)[】』\])]", stem):
        yield _key(label)
    short = re.split(r"\s*[(【\[]", re.sub(r"^(?:【PB】|\[PB\])", "", stem, flags=re.I))[0]
    if short:
        yield _key(short)


class CoverIndex:
    """Use bounded keyed lookups: never scan all sibling pictures for each package."""

    def __init__(self, files):
        self.titles = defaultdict(list)
        self.products = defaultdict(list)
        self.local = defaultdict(list)
        self.numbered = defaultdict(list)
        self.packages = defaultdict(int)
        for f in files:
            if f.get("origin_source") != "desktop_scan":
                continue
            rel = Path(f["note"] or f["name"])
            if f["kind"] != "image":
                self.packages[f["source_id"], rel.parent] += 1
                continue
            if _SKIP.search(str(rel)):
                continue
            root, path = f["source_id"], f["path"]
            parent = (root, rel.parent)
            number = _number(rel.stem)
            if number:
                self.products[root, number].append(path)
                if rel.stem == number:
                    self.numbered[parent].append(path)
            if _HASH.fullmatch(rel.stem) or rel.stem.casefold() in _COMMON:
                self.local[parent].append(path)
            else:
                for title in set(_image_titles(rel.stem)):
                    if _meaningful(title):
                        self.titles[parent, title].append(path)

    def candidates(self, row):
        source = row["source_id"]
        stem = Path(row["name"]).stem
        title = _key(row.get("display_name") or _title(stem) or stem)
        paths = {}

        def add(options, score):
            for path in options:
                paths[path] = max(score, paths.get(path, 0))

        checked = set()
        for part in row.get("variants", [row])[:row.get("primary_count", 1)]:
            rel = Path(part["note"] or part["name"])
            folder = rel.parent
            add(self.titles.get(((source, folder), _key(rel.stem)), ()), 100)
            if folder in checked:
                continue
            checked.add(folder)
            # A sibling "Product.png" is often next to the "Product/" directory.
            for depth, parent in enumerate((folder, *folder.parents)):
                key = (source, parent)
                name = _key(parent.name)
                if _meaningful(title):
                    add(self.titles.get((key, title), ()), 96-depth)
                if parent.name and _meaningful(name) and "合集" not in name and not re.search(r"\d+件$", name):
                    add(self.titles.get(((source, parent.parent), name), ()), 89-depth)
                    add(self.titles.get((key, name), ()), 88-depth)
                number = _number(parent.name)
                if number:
                    add(self.products.get((source, number), ()), 99)
                if (depth == 0 and self.packages[key] == 1) or number or (_meaningful(title) and title in name):
                    # Unnamed pictures are only useful within a specific product.
                    local = self.local.get(key, ())
                    if len(local) == 1:
                        add(local, 70-depth)
                if len(self.numbered.get(key, ())) == 1 and (
                        (_meaningful(title) and title in name) or "fullset" in name or "fullpack" in name):
                    add(self.numbered[key], 82-depth)
                if not parent.name:
                    break
        # Keep embedded previews for tiny packages and avoid reviving a flat
        # directory's arbitrary first GUID as a cover.
        for f in row.get("variants", [row]):
            path = f.get("thumbnail_path")
            if (path and f["kind"] != "image" and "unitypackage_previews" in path
                    and Path(path).is_relative_to(get_desktop_data_root() / "cache" / "unitypackage_previews")):
                add([path], 25)
        return sorted(paths, key=lambda p: -paths[p])[:5]


def resolve_covers(rows, files):
    index = CoverIndex(files)
    for row in rows:
        if row.get("origin_source") != "desktop_scan" or row["kind"] == "image":
            continue
        options = index.candidates(row)
        row["cover_choices"] = tuple(options)
        row["thumbnail_path"] = options[0] if options else None


def cover_id(row):
    # The chosen adaptation can change when filtering. Remember the product.
    return (row.get("variants") or [row])[0]["id"]


def custom_covers():
    value = read_json_safe(get_desktop_data_root() / "library-covers.json", {})
    return {k: v for k, v in value.items() if isinstance(v, str)} if isinstance(value, dict) else {}


def set_custom_cover(row, path):
    covers = custom_covers()
    key = cover_id(row)
    if path:
        image = Path(path)
        if not image.is_file() or image.suffix.lower() not in ALLOWED_IMAGE_EXTS:
            raise ValueError("请选择本地图片文件")
        covers[key] = str(image.resolve())
    else:
        covers.pop(key, None)
    atomic_write_json(get_desktop_data_root() / "library-covers.json", covers)


def package_preview(path: str) -> bytes | None:
    """Read a named ZIP cover or a prefab's own preview, never extract arbitrary entries."""
    try:
        if path.lower().endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                for info in archive.infolist():
                    member = Path(info.filename)
                    if (member.stem.casefold() in _COMMON and member.suffix.lower() in ALLOWED_IMAGE_EXTS
                            and 0 < info.file_size <= 3_000_000 and not _SKIP.search(info.filename)):
                        return archive.read(info)
            return None
        if not path.lower().endswith(".unitypackage"):
            return None
        # Limit both disk traffic and decompressed bytes for an untrusted archive.
        with open(path, "rb") as stream:
            data = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(stream.read(3_000_000), 6_000_000)
        prefabs, previews = set(), {}
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as package:
            for i, member in enumerate(package):
                if i >= 1200 or member.offset_data + member.size > len(data):
                    break
                if not member.isfile():
                    continue
                guid, _, leaf = member.name.strip("./").partition("/")
                if leaf == "pathname" and member.size < 4096:
                    if package.extractfile(member).read().strip().lower().endswith(b".prefab"):
                        prefabs.add(guid)
                elif leaf == "preview.png" and 0 < member.size <= 400_000:
                    previews[guid] = member
                if guid in prefabs and guid in previews:
                    return package.extractfile(previews[guid]).read()
    except (OSError, EOFError, zlib.error, tarfile.TarError, zipfile.BadZipFile, RuntimeError, ValueError):
        return None
    return None
