"""Shared vector art for the studio shell, landing page and daily reader."""
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (QColor, QFont, QLinearGradient, QPainter, QPainterPath,
                           QPen, QPolygonF)
from PySide6.QtWidgets import QFrame, QWidget

INK = "#302126"
RED = "#c82b43"
BLUSH = "#fff4ee"


def font(size, family="Microsoft YaHei UI"):
    face = QFont(family)
    face.setPixelSize(size)
    face.setWeight(QFont.Bold)
    return face


def star(p, x, y, size, points, fill):
    poly = QPolygonF()
    for i in range(points * 2):
        a = i * math.pi / points
        r = size * (1 if i % 2 == 0 else .32 if points == 4 else .8)
        poly.append(QPointF(x + r * math.cos(a), y + r * math.sin(a)))
    p.setBrush(QColor(fill))
    p.drawPolygon(poly)


def sticker(p, text, color, x, y, angle=-5):
    p.save()
    p.translate(x, y)
    p.rotate(angle)
    p.setFont(font(12))
    box = QRectF(0, 0, p.fontMetrics().horizontalAdvance(text) + 19, 24)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(INK))
    p.drawRoundedRect(box.translated(2, 2), 6, 6)
    p.setPen(QPen(QColor(INK), 1.6))
    p.setBrush(QColor(color))
    p.drawRoundedRect(box, 6, 6)
    p.setPen(QColor("white"))
    p.drawText(box, Qt.AlignCenter, text)
    p.restore()


def headline(p, text, face, x, baseline, fill="#fff9ee", weight=5):
    path = QPainterPath()
    path.addText(x, baseline, face, text)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(QColor(INK), weight, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    p.drawPath(path.translated(2, 2))
    p.drawPath(path)
    p.fillPath(path, QColor(fill))


def sunset(width, height):
    color = QLinearGradient(0, 0, width, height)
    color.setColorAt(0, QColor("#ff646b"))
    color.setColorAt(.68, QColor("#ff9c7b"))
    color.setColorAt(1, QColor("#ffccb0"))
    return color


class StudioBar(QFrame):
    """Keep the brand on the left, reserving the right for live project controls."""
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), sunset(w, h))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 68))
        for x in range(0, w, 10):
            if x < 165 or w*.29 < x < w*.46 or x > w - 185:
                for y in range(0, h, 10):
                    p.drawEllipse(QPointF(x, y), 1.4, 1.4)
        p.end()


class Wordmark(QWidget):
    def __init__(self):
        super().__init__()
        self.setAccessibleName("Avatar Workbench")
        self.setMinimumWidth(230)
        self.setMaximumWidth(396)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        scale = min(self.width()/363, self.height()/76)
        p.translate(0, (self.height()-76*scale)/2)
        p.scale(scale, scale)
        p.setPen(QPen(QColor(INK), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        star(p, 36, 41, 32, 12, INK)
        star(p, 34, 38, 32, 12, "#fff4bd")
        p.save()
        p.translate(34, 38)
        p.rotate(-9)
        p.setPen(QPen(QColor(INK), 7, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.drawPolyline(QPolygonF([QPointF(-13, 11), QPointF(0,-12), QPointF(13,11)]))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#d82847"))
        p.drawEllipse(QPointF(0, 9), 4.2, 4.2)
        p.restore()
        p.translate(79, 3)
        p.rotate(-1.2)
        headline(p, "Avatar Workbench", font(29, "Segoe UI"), 0, 48, weight=5)
        p.setPen(QPen(QColor(INK), 1.8))
        star(p, 265, 22, 10, 4, "#fff8bf")
        star(p, 276, 41, 5, 4, "#fff9ee")
        p.end()


class Masthead(QFrame):
    """Compact, drawn issue header. Leave the right edge for date and reload controls."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(102)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        outline = QPainterPath()
        outline.addRoundedRect(QRectF(1, 1, w-2, h+22), 15, 15)
        p.setClipPath(outline)
        p.fillPath(outline, sunset(w, h))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 64))
        for x in range(0, w, 10):
            for y in range(0, h, 10):
                if x < 140 or x > w - 210 or (w*.42 < x < w*.66):
                    p.drawEllipse(QPointF(x, y), 1.35, 1.35)
        p.save()
        if h < 90:
            p.scale(.68, .68)
        p.save()
        p.translate(62, 50)
        p.rotate(-9)
        p.setPen(QPen(QColor(INK), 2.2))
        star(p, 3, 3, 44, 12, INK)
        star(p, 0, 0, 44, 12, "#fff9e5")
        # Wire hanger
        p.setPen(QPen(QColor(INK), 3.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        hook = QPainterPath(QPointF(-6, -13))
        hook.cubicTo(-6, -24, 11, -21, 6, -12)
        hook.cubicTo(5, -9, 0, -9, 0, -5)
        hook.lineTo(21, 8)
        hook.quadTo(26, 13, 19, 13)
        hook.lineTo(-19, 13)
        hook.quadTo(-26, 13, -21, 8)
        hook.lineTo(0, -5)
        p.drawPath(hook)
        p.restore()
        p.save()
        p.translate(121, 16)
        p.rotate(-1.5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(INK))
        p.drawRoundedRect(QRectF(1, 1, 158, 21), 4, 4)
        p.setFont(font(12, "Segoe UI"))
        p.setPen(QColor("white"))
        p.drawText(QRectF(1, 1, 158, 21), Qt.AlignCenter, "BOOTH   /   DAILY PICKS")
        headline(p, "VRChat 免费与热门好物", font(32), 0, 64)
        p.restore()
        p.restore()
        p.setPen(QPen(QColor(INK), 1.7))
        for x, y, r in [(488, 28, 14), (514, 51, 8), (w-293, 65, 13), (w-275, 43, 6)]:
            if x < w-255 and (x < 530 or x > 555):
                star(p, x, y * h/102, r, 4, "#fffbea")
        p.setClipping(False)
        p.setPen(QPen(QColor(INK), 2))
        p.setBrush(Qt.NoBrush)
        p.drawPath(outline)
        p.drawLine(0, h-1, w, h-1)
        p.end()


class Stripes(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(6)

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#ffb18c"))
        p.setPen(QPen(QColor("#fb545e"), 8))
        for x in range(-10, self.width()+15, 19):
            p.drawLine(x, 9, x+11, -2)
        p.end()


class Paper(QWidget):
    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(event.rect(), QColor(BLUSH))
        p.setPen(QPen(QColor("#f3dcd3"), 2, Qt.SolidLine, Qt.RoundCap))
        rect = event.rect()
        for y in range(rect.y()//13*13, rect.bottom()+2, 13):
            p.drawPoints([QPointF(x, y) for x in range(rect.x()//13*13, rect.right()+2, 13)])
        p.end()


class PaperCard(QWidget):
    selected = False

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(1.5, 1.5, self.width()-7, self.height()-7)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(INK))
        p.drawRoundedRect(rect.translated(4, 4), 13, 13)
        p.setBrush(QColor("white"))
        p.setPen(QPen(QColor(RED if self.selected else INK), 2.5))
        p.drawRoundedRect(rect, 13, 13)
        p.end()
