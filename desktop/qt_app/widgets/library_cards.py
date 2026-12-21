"""Virtual gallery. Only visible cards are painted and only small images reach the GUI."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QBuffer, QIODevice, QRect, QSize, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QImageReader, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QListView, QListWidget, QListWidgetItem, QStyledItemDelegate, QStyle

from services import catalog_covers
from ..icons import get_icon
from ..theme import COLORS
from ..workers import run_async


def _read_scaled(path):
    reader = QImageReader(path)
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 50_000_000:
        return None
    reader.setScaledSize(size.scaled(432, 212, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


def _thumbnail(key):
    choices, package, _mtime = key
    for path in choices:
        img = _read_scaled(path)
        if img is not None and not img.isNull():
            return img, path
    if package:
        data = catalog_covers.package_preview(package)
        if data:
            buf = QBuffer()
            buf.setData(data)
            buf.open(QIODevice.OpenModeFlag.ReadOnly)
            img = _read_scaled(buf)
            if img is not None and not img.isNull():
                return img, "包内预览"
    return None, ""


class _Cards(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return self.parent().gridSize()

    @staticmethod
    def action_rect(rect):
        return QRect(rect.right() - 69, rect.bottom() - 36, 59, 24)

    def paint(self, painter, option, index):
        gallery = self.parent()
        row = gallery.rows[index.row()]
        rect = option.rect.adjusted(4, 4, -4, -4)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        staged = any(gallery.state.is_resource_staged(v["id"]) for v in row.get("variants", [row]))
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setPen(QColor(COLORS["fill" if selected or hover else "edge"]))
        painter.setBrush(QColor(COLORS["raised" if selected else "panel"]))
        painter.drawRoundedRect(rect, 11, 11)
        hero = rect.adjusted(6, 6, -6, -62)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["cool_bg" if row["category"] == "素体" else "control"]))
        painter.drawRoundedRect(hero, 7, 7)
        key = gallery.keys.get(index.row())
        cover, source = gallery.cache.get(key, (None, ""))
        if cover:
            size = cover.size().scaled(hero.size(), Qt.AspectRatioMode.KeepAspectRatio)
            target = QRect(0, 0, size.width(), size.height())
            target.moveCenter(hero.center())
            painter.setRenderHint(painter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(target, cover)
        else:
            icon = {"mesh": "cube", "image": "image", "unitypackage": "package", "archive": "package"}.get(row["preview_kind"], "folder")
            painter.drawPixmap(hero.center().x() - 16, hero.center().y() - 16, get_icon(icon, COLORS["cool"], 32).pixmap(32, 32))
        font = painter.font()
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        label = row["category"]
        badge = QRect(hero.x()+4, hero.y()+4, QFontMetrics(font).horizontalAdvance(label)+14, 21)
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(badge, 6, 6)
        painter.setPen(QColor(COLORS["cool" if row["category"] == "素体" else "accent_text"]))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)
        if source == "包内预览":
            chip = QRect(hero.right()-57, hero.bottom()-22, 54, 19)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["cool_bg"]))
            painter.drawRoundedRect(chip, 4, 4)
            painter.setPen(QColor(COLORS["cool"]))
            painter.drawText(chip, Qt.AlignmentFlag.AlignCenter, source)
        font.setPixelSize(13)
        painter.setFont(font)
        painter.setPen(QColor(COLORS["text"]))
        title = row.get("display_name") or row["name"]
        name = QRect(rect.x()+9, hero.bottom()+3, rect.width()-16, 24)
        alignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        painter.drawText(name, alignment, QFontMetrics(font).elidedText(title, Qt.TextElideMode.ElideMiddle, name.width()))
        font.setPixelSize(11)
        font.setBold(False)
        painter.setFont(font)
        btn = self.action_rect(option.rect)
        detail = QRect(name.x(), btn.y(), btn.x()-name.x()-3, btn.height())
        bases = row["bases"]
        if len(bases) > 1:
            info = f"适配 {len(bases)} 个素体"
        elif len(row.get("variants", [])) > 1:
            info = f'{len(row["variants"])} 个文件'
        else:
            info = row["ext"].lstrip(".").upper()
        painter.setPen(QColor(COLORS["muted"]))
        painter.drawText(detail, alignment, QFontMetrics(font).elidedText(info, Qt.TextElideMode.ElideRight, detail.width()))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["ok_bg" if staged else "accent_bg"]))
        painter.drawRoundedRect(btn, 6, 6)
        painter.setPen(QColor(COLORS["ok" if staged else "accent_text"]))
        action = "已加入" if staged else ("选文件" if row.get("variants") else "+ 需求")
        painter.drawText(btn, Qt.AlignmentFlag.AlignCenter, action)
        painter.restore()


class Gallery(QListWidget):
    action = Signal(int)
    picked = Signal(int)

    def __init__(self, state):
        super().__init__()
        self.state = state
        self.rows = []
        self.keys = {}
        self.cache = OrderedDict()
        self.running = set()
        self.custom = catalog_covers.custom_covers()
        self._pressed = -1
        self._schedule = QTimer(self)
        self._schedule.setSingleShot(True)
        self._schedule.timeout.connect(self._pump)
        self.verticalScrollBar().valueChanged.connect(lambda: self._schedule.start(35))
        self.currentRowChanged.connect(self._current_changed)
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setUniformItemSizes(True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setGridSize(QSize(180, 176))
        self.setItemDelegate(_Cards(self))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # QListView may lay out icons at the narrower, scrollable width even
        # while the bar is hidden. Keep the same columns in both states.
        width = self.maximumViewportSize().width() - self.verticalScrollBar().sizeHint().width()
        size = QSize(max(1, (width - 2) // max(1, width // 158)), 172)
        if size != self.gridSize():
            self.setGridSize(size)
        self._schedule.start(0)

    def _current_changed(self, idx):
        if self._pressed < 0:
            self.picked.emit(idx)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event):
        self._pressed = self.indexAt(event.position().toPoint()).row()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        # Opening the inspector changes the column count. Hit-test first so a
        # button cannot end up selecting the neighbouring card after reflow.
        pos = event.position().toPoint()
        idx = self.indexAt(pos)
        row = idx.row()
        action = idx.isValid() and _Cards.action_rect(self.visualRect(idx)).contains(pos)
        super().mouseReleaseEvent(event)
        pressed, self._pressed = self._pressed, -1
        if row >= 0 and row == pressed and event.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(row)
            if action:
                self.action.emit(row)

    def populate(self, rows, selected):
        self.blockSignals(True)
        self._pressed = -1
        self.clear()
        self.rows = rows
        self.keys.clear()
        for i, row in enumerate(rows):
            item = QListWidgetItem()
            item.setToolTip(row["name"] + "\n" + " / ".join(row["bases"]))
            self.addItem(item)
            self._set_key(i)
        self.setCurrentRow(selected)
        self.scrollToTop()
        self.blockSignals(False)
        self._schedule.start(0)

    def _set_key(self, idx):
        row = self.rows[idx]
        manual = self.custom.get(catalog_covers.cover_id(row))
        choices = row.get("cover_choices", ())
        if not choices and row.get("thumbnail_path"):
            choices = (row["thumbnail_path"],)
        if manual:
            choices = (manual, *choices)
        package = row["path"] if row["ext"] in (".unitypackage", ".zip") else ""
        self.keys[idx] = (choices, package, row.get("mtime"))

    def set_custom(self, idx, path):
        if path:
            reader = QImageReader(path)
            size = reader.size()
            if not reader.canRead() or not size.isValid() or size.width() * size.height() > 50_000_000:
                raise ValueError("图片无效或超过 5000 万像素")
        catalog_covers.set_custom_cover(self.rows[idx], path)
        self.custom = catalog_covers.custom_covers()
        self._set_key(idx)
        self.cache.pop(self.keys[idx], None)
        self.viewport().update()
        self._schedule.start(0)

    def _pump(self):
        if not self.isVisible() or len(self.running) >= 2:
            return
        area = self.viewport().rect()
        for i, key in self.keys.items():
            if not self.visualItemRect(self.item(i)).intersects(area):
                continue
            if key in self.cache:
                self.cache.move_to_end(key)
                continue
            if key in self.running or not (key[0] or key[1]):
                continue
            self.running.add(key)
            run_async(_thumbnail, key, on_success=lambda result, k=key: self._loaded(k, result),
                      on_error=lambda _e, k=key: self._loaded(k, (None, "")),
                      on_finally=lambda k=key: self._finished(k), owner=self, bulk=bool(key[1] and not key[0]))
            if len(self.running) >= 2:
                break

    def showEvent(self, event):
        super().showEvent(event)
        self._schedule.start(0)

    def _loaded(self, key, result):
        image, source = result
        self.cache[key] = (QPixmap.fromImage(image) if image is not None else None, source)
        if len(self.cache) > 120:
            self.cache.popitem(last=False)
        self.viewport().update()

    def _finished(self, key):
        self.running.discard(key)
        self._schedule.start(0)
