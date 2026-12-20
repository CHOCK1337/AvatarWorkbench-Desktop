"""Studio landing page and native Qt transitions."""
import math
from pathlib import Path
import sys
from PySide6.QtCore import (QPointF, QRectF, QSize, Qt, QEasingCurve, QVariantAnimation, QSettings)
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPainterPath, QPixmap
from PySide6.QtWidgets import (QWidget, QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QButtonGroup, QPushButton, QGraphicsOpacityEffect, QSizePolicy)
from PySide6.QtGui import QLinearGradient
from qt_app.widgets.print_art import INK, star, sticker
from qt_app.theme import COLORS
from qt_app.icons import get_icon


def motion():
    return QSettings("AvatarWorkbench", "Studio").value("motion", True, type=bool)


def transition(stack, page):
    previous = getattr(stack, "_overlay", None)
    if previous is not None:
        previous.hide()
        previous.deleteLater()
        stack._overlay = None
    if stack.currentWidget() == page or not stack.isVisible() or not motion():
        stack.setCurrentWidget(page)
        return
    image = stack.currentWidget().grab()
    stack.setCurrentWidget(page)
    veil = QLabel(stack)
    stack._overlay = veil
    veil.setPixmap(image)
    veil.setGeometry(stack.rect())
    veil.setAttribute(Qt.WA_TransparentForMouseEvents)
    opacity = QGraphicsOpacityEffect(veil)
    veil.setGraphicsEffect(opacity)
    anim = QVariantAnimation(veil)
    anim.setDuration(205)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    anim.setStartValue(1.)
    anim.setEndValue(0.)

    def draw(t):
        opacity.setOpacity(t)
        veil.move(int((t-1)*16), 0)

    def release():
        if stack._overlay == veil:
            stack._overlay = None
        veil.deleteLater()

    anim.valueChanged.connect(draw)
    anim.finished.connect(release)
    draw(1.)
    veil.show()
    anim.start()


class Pattern(QFrame):
    """Local Unity portraits. Switching examples never changes a project or outfit."""
    PORTRAITS = (
        ("黑银骑士服", "studio-avatar.png"),
        ("连帽衫", "salt-hoodie.png"),
        ("花蕾裙", "salt-blossom.png"),
    )

    def __init__(self, state, choose):
        super().__init__()
        self.setMinimumHeight(194)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        source = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
        self.portraits = []
        self.looks = QButtonGroup(self)
        for index, (name, file) in enumerate(self.PORTRAITS):
            image = QPixmap(str(source / "assets" / file))
            self.portraits.append(image)
            button = QPushButton(self)
            button.setAccessibleName(f"首页展示 Salt · {name}")
            button.setToolTip(f"预览 Salt · {name}（仅切换首页图片）")
            button.setCursor(Qt.PointingHandCursor)
            button.setCheckable(True)
            button.setStyleSheet("""
                QPushButton {background:#fff8ef;border:2px solid #302126;border-radius:12px;padding:0;}
                QPushButton:hover {background:#fff2b4;}
                QPushButton:checked {background:#ffae98;border:3px solid #302126;}
                QPushButton:focus {border-color:#b61c39;}
            """)
            side = int(image.height() * .66)
            closeup = image.copy((image.width()-side)//2, 0, side, side)
            button.setIcon(QIcon(closeup.scaledToWidth(144, Qt.SmoothTransformation)))
            self.looks.addButton(button, index)
        self.looks.idClicked.connect(self.show_portrait)
        self.looks.button(0).setChecked(True)
        self.photo = self.portraits[0]
        self.scaled = QPixmap()
        self.phase = .28
        self.anim = QVariantAnimation(self)
        self.anim.setStartValue(0.)
        self.anim.setEndValue(1.)
        self.anim.setDuration(12500)
        self.anim.setLoopCount(-1)
        self.anim.valueChanged.connect(self.advance)
        self.state = state
        self.choose = choose
        self.box = QVBoxLayout(self)
        self.box.setSpacing(9)
        self.box.addStretch()
        self.kicker = QLabel()
        self.kicker.setStyleSheet("background:#302126;color:#fffaf3;font-size:12px;font-weight:700;padding:4px 12px;border-radius:5px;")
        self.box.addWidget(self.kicker, 0, Qt.AlignLeft)
        self.head = QLabel("选择 Unity 工程")
        self.head.setStyleSheet("color:#302126;font-size:44px;font-weight:700;")
        self.box.addWidget(self.head)
        self.detail = QLabel()
        self.detail.setStyleSheet("font-size:15px;color:#563d3c;")
        self.box.addWidget(self.detail)
        self.box.addSpacing(4)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.launch = QPushButton()
        self.launch.setProperty("variant", "primary")
        self.launch.setFixedHeight(44)
        self.launch.setMinimumWidth(150)
        self.launch.setStyleSheet("""
            QPushButton {font-size:15px;padding:0 20px;font-weight:700;border-radius:21px;
                         background:#ff7569;color:#302126;border:2px solid #302126;border-bottom-width:4px;}
            QPushButton:hover {background:#ff9481;}
            QPushButton:pressed {background:#ff685f;border-bottom-width:2px;}
        """)
        self.launch.setCursor(Qt.PointingHandCursor)
        self.launch.clicked.connect(self.start)
        row.addWidget(self.launch)
        second = QPushButton("工程管理")
        second.setFixedHeight(44)
        second.setStyleSheet("""QPushButton{font-size:14px;font-weight:600;background:#fffaf1;color:#302126;padding:0 20px;border:2px solid #302126;border-radius:21px;border-bottom-width:4px;}
            QPushButton:hover{background:#fff0a7;}""")
        second.clicked.connect(lambda:state.navigate_requested.emit("projects"))
        second.setCursor(Qt.PointingHandCursor)
        row.addWidget(second)
        row.addStretch()
        self.box.addLayout(row)
        self.box.addStretch()
        self.sync()
        state.projects_changed.connect(self.sync)

    def show_portrait(self, index):
        self.photo = self.portraits[index]
        self.scaled = QPixmap()
        self.update()

    def sync(self, *_):
        proj = self.state.active_project_dict()
        if proj:
            self.kicker.setText("当前工程   /   PROJECT")
            name = proj["name"]
            self.head.setTextFormat(Qt.PlainText)
            self.head.setText(self.head.fontMetrics().elidedText(name,Qt.ElideMiddle, max(320,int(self.width()*.4))))
            self.head.setToolTip(proj["project_path"])
            self.detail.setText("继续上次的工程，查看截图和改模反馈。")
            self.launch.setText("  继续改模")
            self.launch.setIcon(get_icon("workbench", INK, 18))
        else:
            self.kicker.setText("VRCHAT   /   AVATAR STUDIO")
            self.head.setToolTip("")
            self.head.setText("开始改模")
            self.detail.setText("选择本地工程，给角色换装、调整细节。")
            self.launch.setText("  选择 Unity 工程")
            self.launch.setIcon(get_icon("folder", INK, 18))

    def start(self):
        if self.state.active_project:
            self.state.navigate_requested.emit("workbench")
        else:
            self.choose()

    def resizeEvent(self, event):
        short = self.height() < 275
        side = min(66, (self.height()-50)//3)
        for index, button in enumerate(self.looks.buttons()):
            button.setFixedSize(side, side)
            button.setIconSize(QSize(side-8, side-8))
            button.move(self.width()-side-24, (self.height()-side)//2+(index-1)*(side+10))
        self.box.setContentsMargins(54 if self.width()>1100 else 32, 10, 10, 10)
        self.box.setSpacing(5 if short else 10)
        self.head.setStyleSheet(f"font-size:{32 if short else 46}px;font-weight:700;")
        self.sync()
        super().resizeEvent(event)

    def showEvent(self, event):
        if motion():
            self.anim.start()

    def hideEvent(self, event):
        self.anim.stop()

    def advance(self, t):
        self.phase = t
        if self.isVisible():
            self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        w,h = self.width(),self.height()
        frame = QPainterPath()
        frame.addRoundedRect(QRectF(1.5, 1.5, w-7, h-7), 18, 18)
        p.fillPath(frame.translated(4, 4), QColor(INK))
        p.setClipPath(frame)
        tint = QLinearGradient(0, 0, w, h)
        tint.setColorAt(0, QColor("#fff7db"))
        tint.setColorAt(.41, QColor("#ffe6d6"))
        tint.setColorAt(.78, QColor("#ffd0cc"))
        tint.setColorAt(1, QColor("#e9dafa"))
        p.fillPath(frame, tint)
        t = self.phase*math.tau
        x, y = w*.696, h*.5
        radius = min(.223*w, .62*h)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(252, 105, 99, 65))
        for a in range(0, w, 11):
            if w*.12 < a < w*.45:
                continue
            r = 1.6 if a > w*.45 else 1.6 * (1-a/(w*.12))
            for b in range(0, h, 11):
                p.drawEllipse(QPointF(a, b), r, r)
        p.save()
        p.translate(x, y)
        p.rotate(-14 + math.sin(t)*2)
        p.setPen(QPen(QColor(INK), 2.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        star(p, 0, 0, radius*1.13, 18, "#fff6c7")
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ffbd96"))
        p.drawEllipse(QPointF(0, 0), radius*.85, radius*.85)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#fffdf5"), 4))
        p.drawEllipse(QPointF(0, 0), radius*1.58, radius*.59)
        p.setPen(QPen(QColor(INK), 1.5))
        p.drawEllipse(QPointF(0, 0), radius*1.58+6, radius*.59+7)
        p.restore()
        if not self.photo.isNull():
            width = int(min(w*.72, h*1.47))
            dpr = self.devicePixelRatioF()
            if self.scaled.width()!=int(width*dpr):
                self.scaled=self.photo.scaledToWidth(int(width*dpr), Qt.SmoothTransformation)
                self.scaled.setDevicePixelRatio(dpr)
            top = max(h*.012, h-self.scaled.height()/dpr)
            p.drawPixmap(QPointF(x-width*.5, top), self.scaled)
            if w > 1030 and h > 290:
                title = self.PORTRAITS[self.looks.checkedId()][0]
                sticker(p, f"SALT   /   {title}", INK, w*.473, h-55, -4)
        p.setPen(QPen(QColor(INK), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        for i, (a,b,r,fill) in enumerate([
                (.433,.22,16,"#fff8d2"), (.46,.3,7,"#fffef6"), (.882,.19,19,"#fffdf4"),
                (.896,.30,8,"#fff8ae"), (.50,.68,13,"#fffdf4"), (.48,.74,6,"#ffc967")]):
            star(p, w*a, h*b+4*math.sin(t+i), r, 4, fill)
        p.setClipping(False)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(INK), 2.5))
        p.drawPath(frame)
        p.end()


class Shortcut(QPushButton):
    """Entire tile is one keyboard-accessible action."""
    def __init__(self,state,tab,icon,title,desc):
        super().__init__()
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(title)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumHeight(96)
        self.setMaximumHeight(172)
        self.setStyleSheet("""
            QPushButton {background:#fffefa;border:2px solid #302126;border-right-width:4px;
                         border-bottom-width:4px;border-radius:15px;}
            QPushButton:hover {background:#fff3db;}
            QPushButton:pressed {background:#ffe4d6;border-width:2px;}
        """)
        box = QHBoxLayout(self)
        box.setContentsMargins(18, 12, 20, 12)
        box.setSpacing(14)
        glyph = QLabel()
        glyph.setPixmap(get_icon(icon, INK, 26).pixmap(26, 26))
        glyph.setAlignment(Qt.AlignCenter)
        glyph.setFixedSize(50, 50)
        tint = {"library":"#ffe890", "daily":"#ffab9e", "authoring":"#ded2ff"}[tab]
        glyph.setStyleSheet(f"background:{tint};border:2px solid #302126;border-radius:14px;")
        box.addWidget(glyph)
        copy = QVBoxLayout()
        copy.setSpacing(6)
        copy.addStretch()
        cap = QLabel(title)
        cap.setStyleSheet("font-size:18px;font-weight:700;")
        label = QLabel(desc)
        label.setWordWrap(True)
        label.setProperty("role","muted")
        copy.addWidget(cap)
        copy.addWidget(label)
        copy.addStretch()
        box.addLayout(copy, 1)
        arrow = QLabel()
        arrow.setPixmap(get_icon("arrow", INK, 20).pixmap(20, 20))
        box.addWidget(arrow)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.clicked.connect(lambda:state.navigate_requested.emit(tab))


def welcome(state, choose):
    page = QWidget()
    outer = QVBoxLayout(page)
    outer.setContentsMargins(0,0,0,0)
    outer.setSpacing(0)
    outer.addWidget(Pattern(state,choose), 7)
    outer.addSpacing(14)
    head=QLabel("常用工具")
    head.setStyleSheet("font-size:19px;font-weight:700;padding-left:2px;")
    outer.addWidget(head)
    outer.addSpacing(12)
    grid=QHBoxLayout()
    grid.setSpacing(16)
    for tab,icon,title,desc in [
            ("library","cube","素材库","浏览本地衣装与 3D 网格"),
            ("daily","daily","BOOTH 日报","查看免费和热门新品"),
            ("authoring","sliders","作者复核","对照适配结果，检查穿模")]:
        grid.addWidget(Shortcut(state,tab,icon,title,desc),1)
    outer.addLayout(grid,2)
    outer.addSpacing(12)
    adapters=QFrame()
    adapters.setStyleSheet("QFrame#Adapters {background:#fffaf3;border:2px solid #302126; border-radius:14px;}")
    adapters.setObjectName('Adapters')
    row=QHBoxLayout(adapters)
    row.setContentsMargins(20,8,16,8)
    row.setSpacing(14)
    tag=QLabel("已安装")
    tag.setProperty('role','muted')
    row.addWidget(tag)
    for name in ('codex','antigravity','dsh'):
        info=state.editions.get(name)
        if not info:
            continue
        glyph=QLabel()
        glyph.setPixmap(get_icon(name,INK,18).pixmap(18,18))
        row.addSpacing(6)
        row.addWidget(glyph)
        detail=QLabel(info["label"])
        detail.setStyleSheet("font-size:14px;font-weight:600;")
        row.addWidget(detail)
        version=QLabel(info["version"])
        version.setProperty('role','faint')
        row.addWidget(version)
    row.addStretch()
    manage=QPushButton("连接诊断")
    manage.setCursor(Qt.PointingHandCursor)
    manage.setProperty("variant","ghost")
    manage.setStyleSheet("color:#a72138;font-weight:700;")
    manage.clicked.connect(lambda:state.navigate_requested.emit("projects"))
    row.addWidget(manage)
    outer.addWidget(adapters)
    return page
