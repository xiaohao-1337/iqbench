"""An offline, modeless reference window. Its controls only select teaching frames."""

from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from .guide_topics import TOPICS, title
from .widgets import Combo, box, button, label


ASSET_DIR = Path(__file__).resolve().parent / "assets" / "guide"
FRAME = QSize(320, 180)


class Plate(QWidget):
    def __init__(self):
        super().__init__()
        self.frame = QPixmap()
        self.setMinimumHeight(50)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def sizeHint(self):
        return FRAME

    def heightForWidth(self, width):
        return round(width * FRAME.height() / FRAME.width())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.black)
        if self.frame.isNull():
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "示例图片未加载")
            return
        scaled = FRAME.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.drawPixmap((self.width()-scaled.width())//2, (self.height()-scaled.height())//2,
                           scaled.width(), scaled.height(), self.frame)


class GuideWindow(QWidget):
    def __init__(self, owner, settings: QSettings):
        super().__init__(owner, Qt.WindowType.Window)
        self.setWindowTitle("IQBench · 参数与效果示例")
        self.settings = settings
        self.key = None
        self.atlas = QPixmap()
        self.frames = 1
        self.index = 0
        self.timer = QTimer(self)
        self.timer.setInterval(125)
        self.timer.timeout.connect(self.advance)
        self.resize(760, 610)
        self.setMinimumSize(410, 310)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        top = QHBoxLayout()
        self.topics = Combo()
        self.topics.setAccessibleName("选择帮助主题")
        for key in TOPICS:
            self.topics.addItem(title(key), key)
        self.topics.activated.connect(lambda i: self.select(self.topics.itemData(i)))
        top.addWidget(self.topics, 1)
        self.pin = QCheckBox("固定本项")
        self.pin.setToolTip("固定后，仅主动选择示例才会切换主题")
        top.addWidget(self.pin)
        self.on_top = QCheckBox("窗口置顶")
        self.on_top.toggled.connect(self.set_on_top)
        top.addWidget(self.on_top)
        outer.addLayout(top)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        page, body = box(self, margins=(12, 10, 12, 12))
        scroll.setWidget(page)
        self.intro = label("", "section", wrap=True)
        body.addWidget(self.intro)
        self.live = label("", "muted", wrap=True)
        self.live.setAccessibleName("设备会话")
        body.addWidget(self.live)
        self.figure_heading = label("离线原理示意 · 实机效果请看采集窗口", "eyebrow", wrap=True)
        body.addWidget(self.figure_heading)

        comparison = QHBoxLayout()
        self.plates = []
        self.baseline = label("")
        self.variant = Combo()
        self.variant.setAccessibleName("右图示例状态")
        self.variant.currentIndexChanged.connect(self.draw_frames)
        for header in (self.baseline, self.variant):
            column = QVBoxLayout()
            column.setSpacing(3)
            column.addWidget(header)
            plate = Plate()
            self.plates.append(plate)
            column.addWidget(plate)
            comparison.addLayout(column, 1)
        body.addLayout(comparison)
        self.player = QWidget()
        controls = QHBoxLayout(self.player)
        controls.setContentsMargins(0, 0, 0, 0)
        self.play = button("暂停", self.toggle_play)
        controls.addWidget(self.play)
        controls.addWidget(button("从头重播", self.replay))
        self.frame_number = label("", "muted")
        controls.addWidget(self.frame_number)
        controls.addStretch()
        body.addWidget(self.player)
        self.paragraphs = []
        self.headings = []
        for heading in ("先看哪里", "可能的代价", "实机怎么试"):
            heading_label = label(heading, "eyebrow")
            self.headings.append(heading_label)
            body.addWidget(heading_label)
            paragraph = label("", wrap=True)
            body.addWidget(paragraph)
            self.paragraphs.append(paragraph)
        body.addStretch()
        geometry = settings.value("guide/geometry")
        if geometry:
            self.restoreGeometry(geometry)
        QGuiApplication.instance().screenRemoved.connect(self.screen_removed)
        self.get_context = owner.guide_context

    def set_on_top(self, checked):
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.show()

    def screen_removed(self, _screen):
        QTimer.singleShot(0, self.ensure_visible)

    def ensure_visible(self):
        # Keep an accessible part of the title bar on a connected screen.
        frame = self.frameGeometry()
        for screen in QGuiApplication.screens():
            area = screen.availableGeometry()
            overlap = area.intersected(frame)
            if overlap.width() >= 100 and area.top() <= frame.top() < area.bottom()-24:
                return
        area = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(min(self.width(), area.width()), min(self.height(), area.height()-32))
        self.move(area.topLeft())

    def open_topic(self, key):
        self.select(key)
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.ensure_visible()
        self.raise_()
        self.activateWindow()

    def follow(self, key):
        if self.isVisible() and not self.pin.isChecked():
            self.select(key)

    def select(self, key):
        if self.key == key:
            self.refresh_context()
            return
        self.timer.stop()
        self.key = key
        self.topics.setCurrentIndex(self.topics.findData(key))
        topic = TOPICS[key]
        self.intro.setText(topic.hint)
        self.refresh_context()
        has_figure = bool(topic.states)
        for widget in (self.figure_heading, self.baseline, self.variant, *self.plates, *self.headings, *self.paragraphs):
            widget.setVisible(has_figure)
        if not has_figure:
            self.atlas = QPixmap()
            self.frames = 1
            self.index = 0
            self.player.hide()
            return
        self.atlas = QPixmap(str(ASSET_DIR / f"{topic.asset or key}.png"))
        self.frames = max(1, self.atlas.height() // FRAME.height())
        self.index = 0
        self.baseline.setText("对照 · " + topic.states[0])
        self.variant.clear()
        self.variant.addItems(topic.states)
        self.variant.setCurrentIndex(len(topic.states)-1)
        for paragraph, copy in zip(self.paragraphs, (topic.look, topic.cost, topic.trial)):
            paragraph.setText(copy)
        self.player.setVisible(self.frames > 1)
        self.draw_frames()
        if self.isVisible() and self.frames > 1:
            self.replay()

    def refresh_context(self):
        if self.key:
            copy = self.get_context(self.key)
            if self.live.text() != copy:
                self.live.setText(copy)

    def draw_frames(self):
        for plate, column in zip(self.plates, (0, max(0, self.variant.currentIndex()))):
            plate.frame = self.atlas.copy(column*FRAME.width(), self.index*FRAME.height(),
                                          FRAME.width(), FRAME.height()) if not self.atlas.isNull() else QPixmap()
            plate.update()
        self.frame_number.setText(f"同步帧 {self.index+1} / {self.frames}")

    def advance(self):
        self.index = (self.index + 1) % self.frames
        self.draw_frames()

    def replay(self):
        self.index = 0
        self.draw_frames()
        self.timer.start()
        self.play.setText("暂停")

    def toggle_play(self):
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("继续播放")
        else:
            self.timer.start()
            self.play.setText("暂停")

    def showEvent(self, event):
        super().showEvent(event)
        if self.frames > 1:
            self.replay()

    def hideEvent(self, event):
        self.timer.stop()
        self.settings.setValue("guide/geometry", self.saveGeometry())
        super().hideEvent(event)
