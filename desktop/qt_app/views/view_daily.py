"""Native BOOTH Daily gallery. Only the visible products request preview images."""
from collections import OrderedDict
from time import monotonic
from PySide6.QtCore import Qt, QTimer, QSize, QPoint, QRect, QEasingCurve, QVariantAnimation
from PySide6.QtGui import QPixmap, QPainter, QPainterPath, QColor, QIcon
from PySide6.QtWidgets import (
    QWidget, QLabel, QPushButton, QHBoxLayout, QVBoxLayout, QFrame, QComboBox,
    QLineEdit, QGridLayout, QScrollArea, QSizePolicy, QCheckBox, QButtonGroup,
)
from shiboken6 import isValid
from qt_app.icons import get_icon
from qt_app.workers import run_async
from qt_app.widgets.print_art import Masthead, Stripes, Paper, PaperCard, sticker, INK, RED
from services import daily_service as daily


STYLE = """
QWidget#Daily {color:#302126;}
QPushButton {border:0; border-radius:8px; background:transparent; color:#302126; font-size:13px; padding:5px 10px;}
QPushButton:hover {background:#ffe1d6;}
QPushButton:focus {border:1px solid #c82b43;}
QPushButton:disabled {color:#aa9290;}
QFrame#Issues {background:#fffaf6; border-left:2px solid #302126; border-right:2px solid #302126;}
QFrame#Issues QPushButton:checked {background:#302126; color:white; font-weight:600;}
QFrame#Issues QComboBox {padding:4px 25px 4px 10px; border:1px solid #e3c7bf; background:#fff7f3; font-size:13px;}
QFrame#Categories {background:#302126;}
QFrame#Categories QPushButton {font-weight:600; color:#382126; background:#fffaf6; border-radius:16px; padding:6px 15px;}
QFrame#Categories QPushButton:hover {background:#ffdfd3;}
QFrame#Categories QPushButton:checked {background:#ff7869; color:#251621; border:1px solid #ffb59a;}
QFrame#Categories QLineEdit {color:#302126; font-size:13px; border:none; background:white; padding:6px 12px; border-radius:16px;}
QFrame#Categories QCheckBox {color:white;}
QFrame#Categories QCheckBox::indicator:checked {background:#e64556; border:1px solid #ff8e81;}
QPushButton#Pick {border:1.5px solid #302126; background:#ffdfd2; font-weight:600; padding:4px 11px; border-radius:14px;}
QPushButton#Pick:hover {background:#ffc4af;}
QPushButton#Pick:checked {background:#bd2b40; color:white; border-color:#bd2b40;}
QPushButton#Thumb {background:#f6eee9; padding:1px; border-radius:6px; border:2px solid transparent;}
QPushButton#Thumb:hover {border:2px solid #ff9f8b;}
QPushButton#Thumb:checked {border:2px solid #e3394b;}
QPushButton#Reload {background:#fffaf6; border:2px solid #302126; border-radius:16px; font-weight:600;}
QPushButton#Reload:hover {background:#fff0eb;}
QScrollBar:vertical {background:#fff4ee; width:9px;}
QScrollBar::handle:vertical {background:#d89e90; min-height:28px; border-radius:4px;}
"""


def text_label(text, css=""):
    label = QLabel()
    label.setTextFormat(Qt.PlainText)
    label.setText(text)
    if css:
        label.setStyleSheet(css)
    return label


def action(text, hint, slot):
    button = QPushButton(text)
    button.setAccessibleName(hint)
    button.setToolTip(hint)
    button.setCursor(Qt.PointingHandCursor)
    button.clicked.connect(slot)
    return button


class Photo(QPushButton):
    def __init__(self, title, badge):
        super().__init__()
        self.badge = badge
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("在 BOOTH 打开 " + title)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.pic = QPixmap()
        self.msg = "加载图片…"
        self.zoom = QVariantAnimation(self)
        self.zoom.setStartValue(1.)
        self.zoom.setEndValue(1.04)
        self.zoom.setDuration(210)
        self.zoom.setEasingCurve(QEasingCurve.OutCubic)
        self.zoom.valueChanged.connect(lambda _: self.update())

    def enterEvent(self, event):
        from qt_app.studio import motion
        if motion():
            self.zoom.setDirection(QVariantAnimation.Forward)
            self.zoom.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.zoom.setDirection(QVariantAnimation.Backward)
        self.zoom.start()
        super().leaveEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        clip = QPainterPath()
        clip.addRoundedRect(self.rect().toRectF().adjusted(0, 0, 0, 14), 10, 10)
        p.setClipPath(clip)
        p.fillRect(self.rect(), QColor("#fff6f0"))
        if self.pic.isNull():
            p.setPen(QColor("#85665e"))
            p.drawText(self.rect(), Qt.AlignCenter, self.msg)
        else:
            size = self.size() * float(self.zoom.currentValue() or 1)
            fit = self.pic.size().scaled(size, Qt.KeepAspectRatio)
            p.drawPixmap((self.width()-fit.width())//2, (self.height()-fit.height())//2,
                         fit.width(), fit.height(), self.pic)
        if self.badge:
            sticker(p, self.badge, "#de354b" if self.badge == "FREE" else "#38212a", 10, 14)
        if self.hasFocus():
            p.setPen(QColor(RED))
            p.drawRect(self.rect().adjusted(1, 1, -2, -2))
        p.end()


class ProductName(QLabel):
    """Wrap CJK titles to exactly two lines, keeping the complete title in the tooltip."""

    def __init__(self, title):
        super().__init__()
        self.title = " ".join(title.split())
        self.setTextFormat(Qt.PlainText)
        self.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setAccessibleName(self.title)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        fm = self.fontMetrics()
        width = self.contentsRect().width()
        first = fm.elidedText(self.title, Qt.ElideRight, width)
        if first == self.title:
            self.setText(first)
        else:
            # Measure the actual prefix to avoid splitting Unicode surrogate pairs.
            end = 0
            while end < len(self.title) and fm.horizontalAdvance(self.title[:end+1]) <= width:
                end += 1
            if end and self.title[end:end+1] in ("】", "）", "」", "、", "。", ")", "]"):
                end -= 1
            self.setText(self.title[:end] + "\n" + fm.elidedText(self.title[end:].lstrip(), Qt.ElideRight, width))


class ProductCard(PaperCard):
    def __init__(self, item, view):
        super().__init__()
        self.item = item
        self.urls = item.get("images") or [item.get("image", "")]
        self.pics = {}
        self.thumbs = []
        self.preview_index = 0
        self.retry = view.schedule
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        body = QVBoxLayout(self)
        body.setContentsMargins(3, 3, 7, 7)
        body.setSpacing(0)
        self.title = item["zh"] if view.translate.isChecked() and item["zh"] else item["name"]
        group = item["group"]
        cloud = view.report.get("provider") == "workbench"
        badge = {"free": "¥0" if cloud else "FREE", "hot": item.get("rank", ""),
                 "partial": "待核对" if cloud else "部分免费"}[group]
        self.photo = Photo(self.title, badge)
        self.photo.setToolTip(item["name"] + "\n" + item["shop"] + "  ·  在 BOOTH 打开")
        self.photo.clicked.connect(lambda: view.state.open_external_url(item["url"]))
        body.addWidget(self.photo)

        strip = QHBoxLayout()
        strip.setContentsMargins(9, 6, 9, 6)
        strip.setSpacing(6)
        self.choices = QButtonGroup(self)
        for i in range(len(self.urls)):
            thumb = action(str(i+1), f"查看第 {i+1} 张图", lambda _, index=i: self.show_image(index))
            thumb.setObjectName("Thumb")
            thumb.setFixedSize(38, 38)
            thumb.setIconSize(QSize(32, 32))
            thumb.setCheckable(True)
            self.choices.addButton(thumb)
            strip.addWidget(thumb)
            self.thumbs.append(thumb)
        self.thumbs[0].setChecked(True)
        strip.addStretch()
        strip.addWidget(text_label(item.get("published", ""), "color:#836861;font-size:11px;"))
        body.addLayout(strip)
        rule = QFrame()
        rule.setFixedHeight(2)
        rule.setStyleSheet("background:#302126;")
        body.addWidget(rule)

        info = QVBoxLayout()
        info.setContentsMargins(11, 9, 11, 10)
        info.setSpacing(5)
        badges = QHBoxLayout()
        badges.setSpacing(5)
        zh = view.translate.isChecked()
        category = (item.get("category_zh") if zh else "") or item["category"]
        tags = [(tag["zh"] if zh and tag["zh"] else tag["name"]) for tag in item.get("tags", [])]
        for index, caption in enumerate([category, *tags[:2]]):
            if not caption:
                continue
            style = ("background:#c82b43;color:white;" if not index else
                     "color:#533e3b;border:1px dashed #ac9189;")
            label = text_label(caption, style + "padding:1px 5px;border-radius:5px;font-size:11px;")
            label.setToolTip(caption)
            label.setText(label.fontMetrics().elidedText(caption, Qt.ElideRight, 82 if not index else 54))
            label.setFixedHeight(20)
            badges.addWidget(label)
        badges.addStretch()
        info.addLayout(badges)
        name = ProductName(self.title)
        name.setStyleSheet("color:#302126;font-size:14px;font-weight:600;")
        name.setFixedHeight(41)
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        name.setToolTip(self.title + "\n" + item["name"] + "\n" + item["shop"])
        info.addWidget(name)
        bottom = QHBoxLayout()
        bottom.setSpacing(3)
        money = QVBoxLayout()
        money.setSpacing(0)
        variant = item.get("variant", "")
        price = item.get("cny") or item["price"] or ("免费" if group == "free" else "查看价格")
        details = item["price"].split(" · ")[0]
        if cloud and group == "partial":
            details = "请核对免费范围"
        elif "部分免费" in variant or group == "partial":
            details += " · 有免费变体"
        elif variant:
            details += " · " + ("含赞助款" if "赞助" in variant else variant)
        else:
            details += " · " + item["shop"]
        for caption, css in [(price, "font-size:16px;font-weight:700;color:#c52940;"),
                             (details, "font-size:11px;color:#705955;")]:
            label = text_label(caption, css)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            label.setToolTip("\n".join([item["shop"], item["price"], variant, "人民币估值来自日报，以商品页为准"]))
            money.addWidget(label)
        bottom.addLayout(money, 1)
        self.pick = action("+ 选用", "作为商品参考加入改模需求", lambda: view.state.toggle_staged_booth_ref(item))
        self.pick.setObjectName("Pick")
        self.pick.setCheckable(True)
        self.pick.setFixedSize(74, 31)
        bottom.addWidget(self.pick)
        info.addLayout(bottom)
        body.addLayout(info)

    def show_image(self, index):
        if index in self.pics and self.pics[index].isNull() and self.urls[index]:
            del self.pics[index]
            self.retry()
        self.display(index)

    def display(self, index):
        self.preview_index = index
        self.photo.pic = self.pics.get(index, QPixmap())
        self.photo.msg = "点击打开商品" if index in self.pics else "加载图片…"
        self.photo.update()

    def received(self, index, pic):
        self.pics[index] = pic
        if not pic.isNull():
            thumb = self.thumbs[index]
            thumb.setToolTip(f"查看第 {index+1} 张图")
            thumb.setIcon(QIcon(pic))
            thumb.setText("")
        if index == self.preview_index:
            self.display(index)
        if pic.isNull():
            self.thumbs[index].setText("↻")
            self.thumbs[index].setToolTip("重新加载这张商品图")

    def set_picked(self, selected):
        self.selected = selected
        self.pick.setText("✓ 已选" if selected else "+ 选用")
        self.pick.setChecked(selected)
        self.update()


class DailyView(QWidget):
    PAGE_SIZE = 12

    def __init__(self, state, parent=None):
        super().__init__(parent)
        self.state = state
        self.report = {}
        self.photos = OrderedDict()
        self.cards = []
        self.buttons = {}
        self.inflight = set()
        self.page = self.request = 0
        self.current = "free"
        self.loaded = False
        self.setObjectName("Daily")
        self.setStyleSheet(STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.mast = mast = Masthead()
        head = QHBoxLayout(mast)
        head.setContentsMargins(20, 0, 20, 0)
        head.addStretch()
        issue = QVBoxLayout()
        issue.setSpacing(0)
        issue.setAlignment(Qt.AlignVCenter)
        self.status = text_label("读取日报中", "color:#302126;font-size:17px;font-weight:700;")
        self.status.setAlignment(Qt.AlignRight)
        issue.addWidget(self.status)
        issue.addWidget(text_label("每日 10:00 更新", "font-size:12px;color:#563632;"), 0, Qt.AlignRight)
        head.addLayout(issue)
        head.addSpacing(10)
        self.refresh = action(" 刷新", "重新读取本期日报", lambda: self.reload(True))
        self.refresh.setIcon(get_icon("refresh", INK, 16))
        self.refresh.setObjectName("Reload")
        self.refresh.setFixedSize(86, 34)
        head.addWidget(self.refresh)
        outer.addWidget(mast)

        dates = QFrame()
        dates.setObjectName("Issues")
        dates.setFixedHeight(46)
        dates_row = QHBoxLayout(dates)
        dates_row.setContentsMargins(16, 5, 16, 5)
        dates_row.setSpacing(6)
        dates_row.addWidget(text_label("往期日报", "font-size:13px;font-weight:600;"))
        self.short_dates = []
        for i in range(7):
            b = action("", "日期", lambda _, n=i: self.choose_day(n))
            b.setCheckable(True)
            b.setFixedHeight(28)
            b.setVisible(False)
            dates_row.addWidget(b)
            self.short_dates.append(b)
        dates_row.addStretch()
        self.dates = QComboBox()
        self.dates.setFixedWidth(151)
        self.dates.setAccessibleName("全部往期")
        self.dates.addItem("最新一期", "")
        self.dates.activated.connect(self.choose_day)
        dates_row.addWidget(self.dates)
        outer.addWidget(dates)

        bar = QFrame()
        bar.setFixedHeight(55)
        bar.setObjectName("Categories")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(9)
        self.tabs = {}
        for key, caption in daily.GROUPS.items():
            btn = action(caption, caption, lambda _, k=key: self.select(k))
            btn.setCheckable(True)
            btn.setFixedHeight(32)
            layout.addWidget(btn)
            self.tabs[key] = btn
        layout.addStretch()
        self.translate = QCheckBox("译为中文")
        self.translate.setToolTip("显示日报提供的中文商品名和标签，缺少翻译时显示原文")
        self.translate.setChecked(True)
        self.translate.toggled.connect(lambda: self.render(keep_position=True))
        layout.addWidget(self.translate)
        layout.addSpacing(7)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setFixedHeight(32)
        self.search.setPlaceholderText("搜索商品、店铺或标签")
        self.search.setMinimumWidth(165)
        self.search.setMaximumWidth(292)
        self.search.textChanged.connect(lambda: self.select(self.current))
        layout.addWidget(self.search, 2)
        outer.addWidget(bar)
        outer.addWidget(Stripes())
        self.area = QScrollArea()
        self.area.setFrameShape(QFrame.NoFrame)
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.area.verticalScrollBar().valueChanged.connect(self.schedule)
        outer.addWidget(self.area, 1)
        footer = QHBoxLayout()
        self.credit = action("致谢  ·  Loliice / booth-daily  ↗", "查看项目源仓库",
                             lambda: state.open_external_url(daily.SOURCE))
        self.original = action("备用站  ↗", "打开 Loliice 的原站", lambda: state.open_external_url(daily.SITE))
        self.cloud_site = action("衣装日报  ↗", "打开工作台云端日报", lambda: state.open_external_url(daily.CLOUD_HOME))
        footer.addWidget(self.cloud_site)
        footer.addWidget(self.credit)
        footer.addWidget(self.original)
        footer.addStretch()
        self.prev = action("上一页", "上一页", lambda: self.move_page(-1))
        self.next = action("下一页", "下一页", lambda: self.move_page(1))
        self.number = QLabel()
        for widget in (self.prev, self.number, self.next):
            footer.addWidget(widget)
        outer.addSpacing(6)
        outer.addLayout(footer)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.load_visible)
        self.next_check = 0
        self.day_timer = QTimer(self)
        self.day_timer.setInterval(60_000)
        self.day_timer.timeout.connect(self.check_day)
        self.day_timer.start()
        state.staging_changed.connect(self.sync_buttons)
        self.select("free")

    def on_activated(self):
        if not self.loaded:
            self.loaded = True
            self.reload()
        else:
            self.check_day()
        self.schedule()

    def check_day(self):
        if (self.isVisible() and not self.dates.currentData() and self.refresh.isEnabled()
                and self.report.get("day", "") < daily.expected_day() and monotonic() >= self.next_check):
            self.reload(True)

    def archive(self, dates):
        current = self.dates.currentData()
        self.dates.clear()
        self.dates.addItem("最新一期", "")
        for day in dates:
            self.dates.addItem(day, day)
        if current and current not in dates:
            self.dates.addItem(current, current)
        self.dates.setItemText(0, f"最新 · 共 {self.dates.count()} 期")
        self.dates.setCurrentIndex(max(0, self.dates.findData(current)))
        self.sync_dates()

    def sync_dates(self):
        for i, btn in enumerate(self.short_dates):
            btn.setVisible(i < self.dates.count())
            day = self.dates.itemData(i)
            btn.setText(day[5:].replace("-", "/") if day else "最新")
            btn.setAccessibleName(day or "最新一期")
            btn.setToolTip(day or "最新一期")
            btn.setChecked(i == self.dates.currentIndex())

    def choose_day(self, index):
        self.dates.setCurrentIndex(index)
        self.sync_dates()
        self.reload()

    def reload(self, refresh=False):
        self.next_check = 0
        self.request += 1
        req = self.request
        self.status.setText("正在更新…")
        self.refresh.setEnabled(False)
        self.report = {}
        self.sync_dates()
        self.render()
        if refresh or self.dates.count() == 1:
            run_async(daily.load_archive, on_success=lambda days: self.archive(days)
                      if req == self.request else None, owner=self)

        def ok(report):
            if req != self.request:
                return
            self.report = report
            if report["day"] < daily.expected_day():
                self.next_check = monotonic() + 900
            cloud = report.get("provider") == "workbench"
            prefix = "离线 · " if report.get("offline") else ("云端 · " if cloud else "Loliice · ")
            self.status.setText(prefix + report["day"])
            self.status.setToolTip(report.get("offline") or ("工作台独立采集 BOOTH 公开列表" if cloud else "备用来源 Loliice / booth-daily"))
            self.translate.setVisible(not cloud)
            self.select(self.current)

        def fail(err):
            if req == self.request:
                self.next_check = monotonic() + 900
                self.status.setText("加载失败")
                self.status.setToolTip(str(err))
                self.loaded = False
                self.render()

        run_async(daily.load_daily, self.dates.currentData(), refresh, on_success=ok, on_error=fail,
                  on_finally=lambda: self.refresh.setEnabled(True) if req == self.request else None, owner=self)

    def select(self, key):
        self.current, self.page = key, 0
        self.render()

    def move_page(self, delta):
        self.page += delta
        self.render()

    def sync_buttons(self, *_):
        for card in self.cards:
            card.set_picked(self.state.is_booth_ref_staged(card.item["id"]))

    def render(self, keep_position=False):
        offset = self.area.verticalScrollBar().value() if keep_position else 0
        self.buttons.clear()
        self.cards.clear()
        query = self.search.text().strip().casefold()
        rows = [i for i in self.report.get("items", []) if not query or daily.matches(i, query)]
        for key, button in self.tabs.items():
            button.setChecked(self.current == key)
            count = sum(i["group"] == key for i in rows)
            caption = ({"free": "零元上新", "hot": "人气商品", "partial": "部分免费线索"}
                       if self.report.get("provider") == "workbench" else daily.GROUPS)
            button.setText(f"{caption[key]}   {count}")
        rows = [i for i in rows if i["group"] == self.current]
        pages = max(1, (len(rows)+self.PAGE_SIZE-1)//self.PAGE_SIZE)
        self.page = max(0, min(self.page, pages-1))
        self.number.setText(f"  {self.page+1} / {pages}  ")
        self.prev.setEnabled(self.page > 0)
        self.next.setEnabled(self.page + 1 < pages)
        content = Paper()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(11)
        if not rows:
            message = ("没有匹配的商品，试试其他关键词或分类" if self.report else
                       "检查网络后点击刷新" if not self.loaded else "正在读取日报…")
            note = text_label(message)
            note.setAlignment(Qt.AlignCenter)
            layout.addWidget(note, 1)
        else:
            section = QHBoxLayout()
            heading, hint = ({
                "free": ("标价零元的新品", "按 BOOTH 新品顺序 · 领取范围请看商品页"),
                "hot": ("人气商品", "按 BOOTH 人气顺序 · 含往期作品"),
                "partial": ("部分免费线索", "标题提及免费 · 可能仅限配件或样品，请核对商品页"),
            } if self.report.get("provider") == "workbench" else {
                "free": ("近两天的免费新品", "按累计收藏排序"),
                "hot": ("近两天的热门商品", "按累计收藏排名  ·  非官方日榜"),
                "partial": ("含免费变体的商品", "请在商品页核对免费内容"),
            })[self.current]
            section.addWidget(text_label(heading, "color:#302126;font-size:17px;font-weight:700;"))
            section.addStretch()
            section.addWidget(text_label(hint, "color:#77514d;font-size:12px;"))
            layout.addLayout(section)
        self.grid = QGridLayout()
        self.grid.setSpacing(14)
        layout.addLayout(self.grid)
        layout.addStretch()
        start = self.page*self.PAGE_SIZE
        for item in rows[start:start+self.PAGE_SIZE]:
            card = ProductCard(item, self)
            self.cards.append(card)
            self.buttons[item["id"]] = card.pick
        self.reflow()
        self.area.setWidget(content)
        self.area.verticalScrollBar().setValue(offset)
        self.sync_buttons()
        self.schedule()

    def reflow(self):
        width = self.area.viewport().width() - 28
        cols = min(6, max(2, (width + 14)//263))
        for i in range(self.grid.columnCount()):
            self.grid.setColumnStretch(i, 0)
        for i in range(cols):
            self.grid.setColumnStretch(i, 1)
        size = max(145, (width - (cols-1)*14)//cols - 10)
        if self.grid.count() and self.current_columns == cols:
            for card in self.cards:
                card.photo.setFixedHeight(size)
            return
        self.current_columns = cols
        for i, card in enumerate(self.cards):
            card.photo.setFixedHeight(size)
            self.grid.addWidget(card, i//cols, i%cols)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.mast.setFixedHeight(68 if self.height() < 790 else 102)
        self.reflow()
        self.schedule()

    def schedule(self, *_):
        if hasattr(self, "timer"):
            self.timer.start(60)

    def load_visible(self):
        if not self.isVisible():
            return
        viewport = self.area.viewport()
        window = QRect(QPoint(0, 0), viewport.size()).adjusted(0, 0, 0, 36)
        visible = [c for c in self.cards if window.intersects(QRect(c.mapTo(viewport, QPoint()), c.size()))]
        # Covers precede alternate angles. Scrolling drops requests not yet started.
        for index in range(3):
            for card in visible:
                if index >= len(card.urls) or index in card.pics:
                    continue
                url = card.urls[index]
                if url in self.photos:
                    card.received(index, self.photos[url])
                elif not url:
                    card.received(index, QPixmap())
                elif url not in self.inflight and len(self.inflight) < 6:
                    self.inflight.add(url)
                    run_async(daily.thumbnail, url,
                              on_success=lambda data, key=url: self.deliver(key, data),
                              on_error=lambda _, key=url: self.deliver(key, b""), owner=self)

    def deliver(self, url, data):
        self.inflight.discard(url)
        pic = QPixmap()
        if data and pic.loadFromData(data):
            if len(self.photos) >= 72:
                self.photos.popitem(last=False)
            if max(pic.width(), pic.height()) > 600:
                pic = pic.scaled(600, 600, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.photos[url] = pic
        for card in self.cards:
            if url in card.urls and isValid(card):
                card.received(card.urls.index(url), pic)
        self.schedule()
