"""Virtual gallery. Only visible cards are painted and only small images reach the GUI."""
from __future__ import annotations

from collections import OrderedDict, deque

from PySide6.QtCore import QRect, QSize, Qt, Signal, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QImageReader, QPixmap
from PySide6.QtWidgets import QAbstractItemView, QListView, QListWidget, QListWidgetItem, QStyledItemDelegate, QStyle

from ..icons import get_icon
from ..theme import COLORS
from ..workers import run_async


def _thumbnail(path):
    reader = QImageReader(path)
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 50_000_000:
        return None
    reader.setScaledSize(size.scaled(432, 212, Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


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
        cover = gallery.cache.get(key)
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

    def __init__(self, state):
        super().__init__()
        self.state = state
        self.rows = []
        self.keys = {}
        self.cache = OrderedDict()
        self.pending = deque()
        self.running = 0
        self.setViewMode(QListView.ViewMode.IconMode)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.setMovement(QListView.Movement.Static)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setUniformItemSizes(True)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setGridSize(QSize(180, 176))
        self.setItemDelegate(_Cards(self))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = self.viewport().width()
        self.setGridSize(QSize(max(1, width // max(1, width // 164)), 176))

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        pos = event.position().toPoint()
        idx = self.indexAt(pos)
        if idx.isValid() and event.button() == Qt.MouseButton.LeftButton and _Cards.action_rect(self.visualRect(idx)).contains(pos):
            self.action.emit(idx.row())

    def populate(self, rows, selected):
        self.blockSignals(True)
        self.clear()
        self.rows = rows
        self.keys.clear()
        self.pending.clear()
        for i, row in enumerate(rows):
            item = QListWidgetItem()
            item.setToolTip(row["name"] + "\n" + " / ".join(row["bases"]))
            self.addItem(item)
            if row.get("thumbnail_path"):
                key = (row["thumbnail_path"], row.get("mtime"))
                self.keys[i] = key
                if key in self.cache:
                    self.cache.move_to_end(key)
                elif key not in self.pending:
                    self.pending.append(key)
        self.setCurrentRow(selected)
        self.scrollToTop()
        self.blockSignals(False)
        QTimer.singleShot(0, self, self._pump)

    def _pump(self):
        while self.pending and self.running < 2:
            key = self.pending.popleft()
            self.running += 1
            run_async(_thumbnail, key[0], on_success=lambda img, k=key: self._loaded(k, img),
                      on_finally=self._finished, owner=self)

    def _loaded(self, key, img):
        if img is not None and not img.isNull():
            self.cache[key] = QPixmap.fromImage(img)
            if len(self.cache) > 120:
                self.cache.popitem(last=False)
            self.viewport().update()

    def _finished(self):
        self.running -= 1
        self._pump()
