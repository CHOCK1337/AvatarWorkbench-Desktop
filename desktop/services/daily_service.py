"""Read BOOTH Daily's public HTML as data. Never execute remote scripts or ship their pages."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
import re
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from .paths import atomic_write_json, get_desktop_data_root, read_json_safe

SOURCE = "https://github.com/Loliice/booth-daily"
BASE = "https://raw.githubusercontent.com/Loliice/booth-daily/main/"
SITE = "https://loliice.github.io/booth-daily/"
CLOUD_HOME = "https://avatar-workbench-daily.balmy-moose-1031.chatgpt.site/"
CLOUD = CLOUD_HOME + "feed/"
CDN = "https://booth.pximg.net/"
GROUPS = {"free": "免费商品", "hot": "热门收藏", "partial": "部分免费"}
DATE = r"20\d{2}-\d\d-\d\d"


class _Direct(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch(url: str, cap=5_000_000) -> bytes:
    if not (url.startswith((CLOUD, BASE, SITE, CDN))):
        raise ValueError("不受支持的日报来源")
    with build_opener(_Direct).open(Request(url, headers={
            "User-Agent": "AvatarWorkbench/1.0 (BOOTH Daily reader)"}), timeout=12) as stream:
        data = stream.read(cap + 1)
    if len(data) > cap:
        raise ValueError("日报文件超出大小限制")
    return data


def small_image(url):
    """Request the same thumbnail size as the cover, never all the originals."""
    if not url.startswith(CDN):
        return ""
    if url.startswith(CDN + "c/"):
        return url
    return CDN + "c/300x300_a2_g5/" + url[len(CDN):]


class Reader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.group = self.field = self.day = ""
        self.row = None
        self.items = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "title":
            self.field = "day"
        if tag == "section":
            self.group = a.get("id", "")
        if tag == "a" and "card" in classes and self.group in GROUPS:
            url = a.get("href") or ""
            match = re.fullmatch(r"https://(?:[\w-]+\.)?booth\.pm/(?:[a-z]{2}/)?items/(\d+)/?", url)
            if match:
                shop = urlsplit(a.get("data-shop") or url).hostname or ""
                self.row = dict(id=match[1], name="", zh="", price="", cny="", category="",
                                category_zh="", tags=[], images=[], image="", rank="", published="",
                                variant="", shop=shop.removesuffix(".booth.pm"), url=url, group=self.group)
                self.name_hint = self.cover = ""
        if self.row is None:
            return
        if "hero-img" in classes:
            for key in ("data-fb", "data-src", "src"):
                image = a.get(key) or ""
                if image.startswith(CDN):
                    self.row["image"] = image
                    self.row["images"].append(image)
                    self.cover = a.get("data-src") or image
                    break
        elif "thumb" in classes:
            original = a.get("data-src") or ""
            image = small_image(original)
            images = self.row["images"]
            if image and len(images) < 3 and image not in images and original != self.cover:
                images.append(image)
        elif "name" in classes:
            # Some mixed-price cards use title for variant details, not the product name.
            self.field = "name"
            self.name_hint = a.get("title") or ""
            self.row["zh"] = a.get("data-zh") or ""
        elif "cat" in classes:
            self.field = "category"
            self.row["category_zh"] = a.get("data-zh") or ""
        elif "tag" in classes:
            self.field = "tag"
            self.row["tags"].append({"name": "", "zh": a.get("data-zh") or ""})
        else:
            for key, field in (("rank", "rank"), ("day", "published"), ("ok", "variant"),
                               ("warn", "variant"), ("jpy", "price"), ("cny", "cny")):
                if key in classes:
                    self.field = field
                    break

    def handle_data(self, data):
        if self.field == "day":
            m = re.search(DATE, data)
            if m:
                self.day = m[0]
        elif self.field and self.row is not None:
            if self.field == "tag":
                self.row["tags"][-1]["name"] += data.strip()
            else:
                self.row[self.field] += data.strip()

    def handle_endtag(self, tag):
        if tag == "a" and self.row is not None:
            self.row["name"] = self.row["name"] or self.name_hint
            if not self.row["image"] and self.row["images"]:
                self.row["image"] = self.row["images"][0]
            if self.row["name"]:
                self.items.append(self.row)
            self.row = None
        if tag == "section":
            self.group = ""
        if tag in ("title", "a", "span", "div"):
            self.field = ""


def matches(item: dict, query: str) -> bool:
    fields = [item.get(k, "") for k in ("name", "zh", "id", "category", "category_zh", "shop", "variant")]
    for tag in item.get("tags", []):
        fields.extend((tag["name"], tag["zh"]))
    return query.casefold() in " ".join(fields).casefold()


def parse_daily(data: bytes) -> dict:
    reader = Reader()
    reader.feed(data.decode("utf-8-sig"))
    reader.close()
    if not reader.items or not reader.day:
        raise ValueError("无法识别日报内容，请查看来源页面")
    return dict(day=reader.day, items=reader.items, schema=2)


def expected_day():
    # Publication switches at 10:00 Asia/Shanghai, including on PCs in other time zones.
    return (datetime.now(timezone.utc) - timedelta(hours=2)).date().isoformat()


def _read_issue(day, old):
    filename = (day or "index") + ".html"
    wanted = day or expected_day()
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    best, failure = None, None
    for origin in (CLOUD, SITE, BASE):
        try:
            report = parse_daily(fetch(origin + filename))
            if (day and report["day"] != day) or report["day"] > today:
                raise ValueError("日报日期与选择不符")
            date.fromisoformat(report["day"])
            report["provider"] = "workbench" if origin == CLOUD else "loliice"
            if report["day"] >= wanted:
                best = report
                break
            if not best or report["day"] > best["day"]:
                best = report
        except (OSError, ValueError) as e:
            failure = e
    if not best:
        raise failure or ValueError("没有可用的日报")
    if not day and best["day"] < old.get("day", "") <= today:
        raise ValueError("可用来源早于本机已保存的日报，保留原有期次")
    return best


def load_daily(day="", refresh=False):
    if day and date.fromisoformat(day).isoformat() != day:
        raise ValueError("日期格式错误")
    root = get_desktop_data_root() / "booth-daily"
    path = root / ((day or "latest") + ".json")
    old = read_json_safe(path, {})
    now = time.time()
    if not refresh and old.get("schema") == 2 and (day or (
            old.get("provider") and old["day"] >= expected_day() and now - old["fetched"] < 1200)):
        return dict(old, cached=True)
    try:
        report = _read_issue(day, old)
    except (OSError, ValueError) as e:
        if old:
            return dict(old, cached=True, offline=str(e))
        raise
    report.update(fetched=now)
    atomic_write_json(path, report)
    for stale in sorted(root.glob("20??-??-??.json"), key=lambda x: x.stat().st_mtime, reverse=True)[5:]:
        stale.unlink(missing_ok=True)
    return report


def load_archive():
    root = get_desktop_data_root() / "booth-daily"
    path = root / "dates.json"
    days = set()
    for origin in (CLOUD, BASE):
        try:
            data = fetch(origin + "archive.html").decode("utf-8-sig")
            days.update(re.findall(r'href="(' + DATE + r')\.html"', data))
        except (OSError, ValueError):
            continue
    if not days:
        return read_json_safe(path, [])
    result = sorted(days, reverse=True)
    atomic_write_json(path, result)
    return result


def thumbnail(url: str) -> bytes:
    if not url.startswith("https://booth.pximg.net/"):
        raise ValueError("无可用的 BOOTH 缩略图")
    try:
        return fetch(url, 2_000_000)
    except OSError:
        # The image CDN sometimes closes an initial connection while switching issues.
        return fetch(url, 2_000_000)
