"""Side-by-side camera frames with a shared detail crop and temporal noise view."""

import base64
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QIODevice, QPoint, QRect, QSaveFile, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QVBoxLayout, QWidget

from .widgets import button, label


@dataclass
class Shot:
    photo: QImage
    noise: QImage
    luma_noise: QImage
    source: list
    stamp: str
    means: list
    chroma_rms: float
    luma_rms: float

    @classmethod
    def read(cls, data):
        png = base64.b64decode(data["image"], validate=True)
        photo = QImage.fromData(png, "PNG")
        noise = QImage.fromData(base64.b64decode(data["noise"], validate=True), "PGM")
        luma_noise = QImage.fromData(base64.b64decode(data["luma_noise"], validate=True), "PGM")
        w, h = data["source"][1:3]
        if (photo.isNull() or noise.isNull() or (photo.width(), photo.height()) != (w, h)
                or luma_noise.size() != noise.size() or (noise.width(), noise.height()) != ((w+7)//8, (h+7)//8)):
            raise ValueError("实拍帧不完整，请重新拍摄。")
        stamp = datetime.fromtimestamp(data["time"]).strftime("%H:%M:%S")
        return cls(photo, noise, luma_noise, data["source"], stamp, data["means"], data["chroma_rms"], data["luma_rms"]), png


def save_png(path, png):
    file = QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(png) != len(png) or not file.commit():
        raise OSError("基准帧保存失败 · " + file.errorString())


class FrameView(QWidget):
    picked = Signal(float, float)

    def __init__(self, caption):
        super().__init__()
        self.setAccessibleName(caption)
        self.setFixedHeight(122)
        self.setMinimumWidth(90)
        self.shot = None
        self.mode = 0
        self.center = (0.5, 0.5)

    def regions(self, image):
        src = image.rect()
        if self.mode == 1:
            ratio = self.devicePixelRatioF()
            src.setSize(src.size().boundedTo(QSize(round(self.width()*ratio), round(self.height()*ratio))))
            x = round(image.width()*self.center[0]-src.width()/2)
            y = round(image.height()*self.center[1]-src.height()/2)
            src.moveTo(min(max(0,x),image.width()-src.width()), min(max(0,y),image.height()-src.height()))
        if self.mode == 1:
            size = QSize(max(1, round(src.width()/ratio)), max(1, round(src.height()/ratio)))
        else:
            size = src.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        dest = QRect(QPoint(), size)
        dest.moveCenter(self.rect().center())
        return src, dest

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#172b3c"))
        if self.shot is None:
            painter.setPen(QColor("#d3dfea"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "等待实拍")
            return
        image = (self.shot.photo, self.shot.photo, self.shot.noise, self.shot.luma_noise)[self.mode]
        src, dest = self.regions(image)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self.mode == 0)
        painter.drawImage(dest, image, src)

    def mousePressEvent(self, event):
        if self.shot is None or self.mode >= 2 or event.button() != Qt.MouseButton.LeftButton:
            return
        image = self.shot.photo
        src, dest = self.regions(image)
        p = event.position()
        if dest.contains(p.toPoint()):
            self.picked.emit((src.x()+(p.x()-dest.x())*src.width()/dest.width())/image.width(),
                             (src.y()+(p.y()-dest.y())*src.height()/dest.height())/image.height())


class Comparison(QFrame):
    reference_requested = Signal()
    retake_requested = Signal()
    jump_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        box = QVBoxLayout(self)
        box.setContentsMargins(10,6,10,6)
        box.setSpacing(4)
        tools = QHBoxLayout()
        self.save = button("保存基准帧", self.reference_requested.emit, "primary")
        self.retake = button("重新拍摄", self.retake_requested.emit)
        self.mode = QComboBox()
        self.mode.setAccessibleName("对比显示方式")
        self.mode.addItems(["全图", "原大细节", "色噪分布", "亮噪分布"])
        self.jump = QComboBox()
        self.jump.setAccessibleName("选择要调节的项目")
        self.jump.activated.connect(self.jump_to)
        for item in (self.save, self.retake, self.mode, self.jump):
            tools.addWidget(item)
        tools.addStretch()
        box.addLayout(tools)
        photos = QHBoxLayout()
        self.captions = []
        self.views = []
        for title in ("基准帧", "当前帧"):
            col = QVBoxLayout()
            caption = label(title,"eyebrow")
            view = FrameView(title)
            view.picked.connect(self.focus_point)
            col.addWidget(caption)
            col.addWidget(view)
            photos.addLayout(col, 1)
            self.captions.append(caption)
            self.views.append(view)
        box.addLayout(photos)
        self.note = label("", "muted", wrap=True)
        box.addWidget(self.note)
        self.mode.currentIndexChanged.connect(self.set_mode)
        self.reset()

    def reset(self, issue=""):
        self.issue = issue
        self.path = None
        self.topic = ""
        for view, title, caption in zip(self.views, ("基准帧", "当前帧"), self.captions):
            view.shot = None
            view.center = (.5,.5)
            view.update()
            caption.setText(title)
            caption.setToolTip("")
        self.mode.setCurrentIndex(0)
        self.note.setText(issue or "固定机位和光照，点「保存基准帧」。调参回读后会自动拍摄当前帧。")
        self.actions(False)

    def actions(self, editable):
        self.save.setEnabled(editable and not self.issue)
        self.retake.setEnabled(self.save.isEnabled() and self.path is not None)
        self.mode.setEnabled(self.path is not None)

    def jump_to(self, index):
        topic = self.jump.itemData(index)
        if topic:
            self.topic = topic
            self.mode.setCurrentIndex({"cnr": 2, "ynr": 3, "bayer3d": 3}.get(topic, 0))
            self.set_mode(self.mode.currentIndex())
            self.jump_requested.emit(topic)
            self.jump.setCurrentIndex(0)

    def focus_point(self, x, y):
        for view in self.views:
            view.center = (x, y)
        self.mode.setCurrentIndex(1)
        self.set_mode(1)

    def set_mode(self, mode):
        for view in self.views:
            view.mode = mode
            view.update()
        if not self.path:
            return
        before, after = (view.shot for view in self.views)
        if mode >= 2:
            title, attr = ("色度", "chroma_rms") if mode == 2 else ("亮度", "luma_rms")
            message = (f"{title}波动 {getattr(before, attr):.2f} → {getattr(after, attr):.2f}。"
                       "同一位置比较连续 6 帧，越暗越稳定。移动物体也会变亮。")
        elif mode == 1:
            message = "两侧显示同一位置的原大像素。查看平坦区的颗粒或边缘的白边，切到全图可重新选点。"
        elif self.topic == "wb_mode":
            message = (f"平均 Cb/Cr 从 {before.means[1]:.1f}/{before.means[2]:.1f} 到 "
                       f"{after.means[1]:.1f}/{after.means[2]:.1f}。选择手动通道增益，对照灰卡调整 R 或 B。")
        elif self.topic == "gamma_curve":
            message = f"平均亮度 {before.means[0]:.1f} → {after.means[0]:.1f}（8 位）。固定曝光后对照阴影和亮部。"
        else:
            message = "点击文字、边缘或平坦区，两侧同步查看原大像素。"
        self.note.setText(message)

    def show_shot(self, shot, path=None):
        if path is None and shot.source != self.views[0].shot.source:
            raise ValueError("副路格式已经改变，请重新保存同尺寸的基准帧。")
        if path is not None:
            self.path = path
            self.captions[0].setText(f"基准帧 · {shot.stamp}")
            self.captions[0].setToolTip(str(path))
            self.views[0].shot = shot
        self.views[1].shot = shot
        self.captions[1].setText(f"当前帧 · {shot.stamp}" if path is None else "当前帧 · 与基准相同")
        self.set_mode(self.mode.currentIndex())
