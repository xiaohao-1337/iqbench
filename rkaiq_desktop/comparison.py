"""Side-by-side camera frames with a shared detail crop and temporal noise view."""

import base64
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from PySide6.QtCore import QIODevice, QPoint, QRect, QSaveFile, QSize, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QComboBox, QFrame, QHBoxLayout, QVBoxLayout, QWidget

from .widgets import button, label


def camera_image(data):
    _, width, height, pixel, matrix, span = data["source"]
    stride = data["stride"]
    if not (0 < width <= stride <= 8192 and height > 0 and width*height <= 4096*2160
            and stride*height <= 8192*2160 and not (width%2 or height%2 or stride%2)
            and pixel in ("NV12", "NV21") and span in ("full", "limited")):
        raise ValueError("无效的实拍帧格式")
    raw = base64.b64decode(data["pixels"], validate=True)
    if len(raw) != stride*height*3//2:
        raise ValueError("实拍帧长度与行跨度不符")
    rows = np.frombuffer(raw, dtype=np.uint8).reshape(-1, stride)[:, :width]
    kr, kb = {"bt601": (.299, .114), "bt709": (.2126, .0722), "bt2020": (.2627, .0593)}[matrix]
    rgb = np.empty((height, width, 3), dtype=np.uint8)
    # Convert in strips to bound working memory even on a 4K frame.
    for top in range(0, height, 128):
        bottom = min(top+128, height)
        y = rows[top:bottom].astype(np.float32)
        uv = rows[height+top//2:height+bottom//2].astype(np.float32) - 128
        if span == "limited":
            y = (y-16) * (255/219)
            uv *= 255/224
        cb, cr = (uv[:, offset::2].repeat(2, axis=0).repeat(2, axis=1)
                  for offset in ((0, 1) if pixel == "NV12" else (1, 0)))
        red = 2*(1-kr)*cr
        blue = 2*(1-kb)*cb
        for channel, delta in enumerate((red, -(kr*red+kb*blue)/(1-kr-kb), blue)):
            rgb[top:bottom, :, channel] = np.clip(np.rint(y + delta), 0, 255)
    return QImage(rgb.data, width, height, 3*width, QImage.Format.Format_RGB888).copy()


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
        photo = camera_image(data)
        noise = QImage.fromData(base64.b64decode(data["noise"], validate=True), "PGM")
        luma_noise = QImage.fromData(base64.b64decode(data["luma_noise"], validate=True), "PGM")
        w, h = data["source"][1:3]
        if (photo.isNull() or noise.isNull() or (photo.width(), photo.height()) != (w, h)
                or luma_noise.size() != noise.size() or (noise.width(), noise.height()) != ((w+7)//8, (h+7)//8)):
            raise ValueError("实拍帧不完整，请重新拍摄。")
        stamp = datetime.fromtimestamp(data["time"]).strftime("%H:%M:%S")
        return cls(photo, noise, luma_noise, data["source"], stamp, data["means"], data["chroma_rms"], data["luma_rms"])


def save_png(path, image):
    file = QSaveFile(str(path))
    if not file.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(file, "PNG") or not file.commit():
        raise OSError("基准帧保存失败 · " + file.errorString())


def sample_rect(image, center):
    x, y = (round((size-1)*v) for size, v in zip((image.width(), image.height()), center))
    return QRect(x-10, y-10, 21, 21).intersected(image.rect())


def neutral_sample(photo, center):
    patch = photo.copy(sample_rect(photo, center)).convertToFormat(QImage.Format.Format_RGB888)
    rows = np.frombuffer(patch.constBits(), dtype=np.uint8).reshape(patch.height(), patch.bytesPerLine())
    pixels = rows[:, :patch.width()*3].reshape(-1, 3)
    mean = pixels.mean(axis=0)
    return mean, bool((pixels.max(axis=1) >= 250).mean() >= .05 or mean.max() < 25)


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
        self.mark = False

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
        image = self.shot.photo if self.mode < 2 else (self.shot.noise if self.mode == 2 else self.shot.luma_noise)
        src, dest = self.regions(image)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, self.mode == 0)
        painter.drawImage(dest, image, src)
        if self.mark and self.mode in (0, 1):
            region = sample_rect(image, self.center)
            x = dest.x() + (region.x()-src.x())*dest.width()/src.width()
            y = dest.y() + (region.y()-src.y())*dest.height()/src.height()
            painter.setPen(QColor("#fbcd38"))
            painter.drawRect(QRect(round(x), round(y), max(3,round(region.width()*dest.width()/src.width())),
                                   max(3,round(region.height()*dest.height()/src.height()))))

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
            view.mark = False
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
            view.mark = True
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
        elif self.topic == "wb_mode" and self.views[0].mark:
            center = self.views[0].center
            old, bad_before = neutral_sample(before.photo, center)
            new, bad_after = neutral_sample(after.photo, center)
            def channels(values):
                return "/".join(str(round(v)) for v in values)
            message = f"选区平均 RGB {channels(old)} → {channels(new)}。"
            message += ("选区有高光截断或太暗，请改选均匀受光的中性区域。" if bad_before or bad_after else
                        "对照同一中性物体，观察三个通道是否更接近。")
        elif mode == 1:
            message = "两侧显示同一位置的原大像素。查看平坦区的颗粒或边缘的白边，切到全图可重新选点。"
        elif self.topic == "wb_mode":
            message = "点选两张图中同一张灰卡或无反光白纸，查看该处 RGB 和曝光提示。"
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
            for view in self.views:
                view.mark = False
                view.center = (.5, .5)
            self.captions[0].setText(f"基准帧 · {shot.stamp}")
            self.captions[0].setToolTip(str(path))
            self.views[0].shot = shot
        self.views[1].shot = shot
        self.captions[1].setText(f"当前帧 · {shot.stamp}" if path is None else "当前帧 · 与基准相同")
        self.set_mode(self.mode.currentIndex())
