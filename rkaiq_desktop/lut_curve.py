"""Edit three LUT outputs in a shared, cursor-anchored viewport."""

import math

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QHBoxLayout, QRadioButton, QSpinBox, QVBoxLayout, QWidget,
)

from .calibration_curve import CalibrationCurve
from .theme import BORDER, MUTED
from .widgets import button, label


CHANNELS = (("R", "#bd303d"), ("G", "#11784a"), ("B", "#275fd1"))


def geometry(values, column, start=0, stop=None):
    """Cache points in index/normalized-output coordinates, including gaps."""
    _, low, high, _ = column
    path, points = QPainterPath(), QPolygonF()
    connected = False
    for index in range(start, len(values) if stop is None else stop):
        value = values[index]
        if value is None:
            connected = False
            continue
        pt = QPointF(index, (value-low)/(high-low))
        points.append(pt)
        if connected:
            path.lineTo(pt)
        else:
            path.moveTo(pt)
        connected = True
    return path, points


class LutCurve(CalibrationCurve):
    picked = Signal(int, int)
    zoom_changed = Signal(float)

    def __init__(self):
        super().__init__()
        self.setAccessibleName("3D LUT 全部采样点，RGB 三通道曲线")
        self.channels = []
        self.columns = []
        self.paths = []
        self.active = 0
        self.show_reference = False
        self.zoom = 1.
        self.origin = QPointF()

    def set_view(self, zoom, x, y):
        edge = 1 - 1/zoom
        self.origin = QPointF(min(edge, max(0., x)), min(edge, max(0., y)))
        self.zoom = zoom
        self.zoom_changed.emit(zoom)
        self.update()

    def fit(self):
        if self.stroke is not None:
            self.cancel()
            self.selected.emit(self.anchor)
        self.set_view(1., 0., 0.)

    def reveal(self, index, col):
        if self.zoom == 1 or not self.channels:
            return
        x = index/(len(self.values)-1)
        value = self.channels[col][index]
        _, low, high, _ = self.columns[col]
        y = None if value is None else (value-low)/(high-low)
        span = 1/self.zoom
        left, bottom = self.origin.x(), self.origin.y()
        if not left <= x <= left+span:
            left = x-span/2
        if y is not None and not bottom <= y <= bottom+span:
            bottom = y-span/2
        self.set_view(self.zoom, left, bottom)

    def wheelEvent(self, event):
        rect, pos = self.plot_rect(), event.position()
        if not self.values or not rect.contains(pos):
            event.ignore()
            return
        event.accept()
        steps = event.angleDelta().y()/120 or event.pixelDelta().y()/80
        if self.stroke is not None or not steps:
            return
        limit = max(1., (len(self.values)-1)/4)
        zoom = max(1., min(limit, self.zoom * 1.5**max(-20, min(20, steps))))
        delta = 1/self.zoom - 1/zoom
        self.set_view(zoom, self.origin.x() + delta*(pos.x()-rect.left())/rect.width(),
                      self.origin.y() + delta*(rect.bottom()-pos.y())/rect.height())

    def index_window(self):
        last = max(1, len(self.values)-1)
        return self.origin.x()*last, min(last, (self.origin.x()+1/self.zoom)*last)

    def value_window(self):
        low, high = self.limits
        bottom = low+self.origin.y()*(high-low)
        return bottom, bottom+(high-low)/self.zoom

    def set_table(self, sheet, columns, channels, reference, row, col, editable):
        if self.series is None or self.series[0] != sheet or len(self.values) != len(channels[col]):
            self.set_view(1., 0., 0.)
        if columns != self.columns or channels != self.channels:
            self.paths = [geometry(values, column) for values, column in zip(channels, columns)]
        if self.series != (sheet, col) or self.reference != reference or self.columns != columns:
            self.baseline = geometry(reference, columns[col])
        self.columns, self.channels, self.active = columns, channels, col
        self.set_series((sheet, col), "采样索引", range(len(channels[col])), columns[col],
                        channels[col], reference, row, editable, True)

    def plot_rect(self):
        return QRectF(self.rect()).adjusted(58, 19, -18, -37)

    def channel_point(self, index, value, col):
        _, low, high, _ = self.columns[col]
        lo, hi = self.limits
        return self.point(index, lo+(value-low)*(hi-lo)/(high-low))

    def hit_index(self, pos):
        # Start from an explicitly selected handle even when two indices share a pixel.
        rect = self.plot_rect()
        if not rect.adjusted(-1, -1, 1, 1).contains(pos):
            return None
        i = self.selected_index
        left, right = self.index_window()
        if (left <= i <= right and self.values[i] is not None and
                rect.contains(self.point(i, self.values[i])) and (self.point(i, self.values[i])-pos).manhattanLength() <= 5):
            return i
        spacing = rect.width()/(right-left)
        center = left+(pos.x()-rect.left())/spacing
        radius = 9
        indices = range(max(math.ceil(left), math.ceil(center-radius/spacing)-1),
                        min(math.floor(right)+1, math.floor(center+radius/spacing)+2))
        hits = []
        for col, values in enumerate(self.channels):
            prev = None
            for i in indices:
                if values[i] is None:
                    prev = None
                    continue
                pt = self.channel_point(i, values[i], col)
                distance = (pt-pos).manhattanLength()
                if distance <= radius and rect.contains(pt):
                    hits.append((distance, col, i))
                if prev is not None:
                    edge = pt-prev
                    t = max(0., min(1., QPointF.dotProduct(pos-prev, edge)/QPointF.dotProduct(edge, edge)))
                    distance = (prev+t*edge-pos).manhattanLength()
                    endpoint = pt if t >= .5 else prev
                    if distance <= 4 and rect.contains(endpoint):
                        hits.append((distance, col, i if t >= .5 else i-1))
                prev = pt
        if hits:
            # Within one screen pixel two strokes are visually indistinguishable.
            nearest = min(hits)[0]
            _, col, index = min((h for h in hits if h[0] <= nearest+.75),
                                key=lambda h: (h[1] != self.active, h[0], abs(h[2]-center)))
            if col != self.active:
                self.picked.emit(index, col)
            return index
        return None

    def paintEvent(self, _):
        if not self.values:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.plot_rect()
        align = Qt.AlignmentFlag
        count = len(self.values)
        painter.fillRect(rect, QColor("white"))
        for tick in range(5):
            fraction = tick/4
            pct = 100*(self.origin.y()+fraction/self.zoom)
            y = rect.bottom()-rect.height()*fraction
            painter.setPen(QColor(BORDER))
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            painter.setPen(QColor(MUTED))
            painter.drawText(QRectF(0, y-9, rect.left()-4, 18), align.AlignRight | align.AlignVCenter, f"{pct:.4g}%")
        left, right = self.index_window()
        first, last = math.ceil(left), math.floor(right)
        ticks = max(2, min(9, int(rect.width()/72), last-first+1))
        for t in range(ticks):
            i = first + round(t*(last-first)/(ticks-1))
            x = self.point(i, self.limits[0]).x()
            painter.drawText(QRectF(x-18, rect.bottom()+1, 36, 17), align.AlignCenter, str(i))
        painter.drawText(QRectF(rect.left(), 0, rect.width(), 18), align.AlignLeft, "通道输出 / 满量程")
        painter.drawText(QRectF(rect.left(), rect.bottom()+18, rect.width(), 18), align.AlignCenter, "LUT 存储索引")

        i = self.selected_index
        x = self.point(i, self.limits[0]).x()
        painter.save()
        painter.setClipRect(rect.adjusted(-1, -1, 1, 1))
        painter.setPen(QPen(QColor(MUTED), 1, Qt.PenStyle.DotLine))
        painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
        painter.save()
        painter.translate(rect.left(), rect.bottom())
        painter.scale(rect.width()/(right-left), -rect.height()*self.zoom)
        painter.translate(-left, -self.origin.y())
        start, stop = max(0, first-1), min(count, last+2)
        order = [c for c in range(len(CHANNELS)) if c != self.active] + [self.active]
        for col in order:
            path, points = self.paths[col]
            drawing = self.stroke is not None and col == self.active
            if drawing or self.zoom > 1:
                path, points = geometry(self.draft if drawing else self.channels[col], self.columns[col], start, stop)
            pen = QPen(QColor(CHANNELS[col][1]), 1.45 if col == self.active else 1)
            pen.setCosmetic(True)
            painter.setPen(pen)
            painter.drawPath(path)
            spread = rect.width()/(right-left) >= 8
            pen.setWidthF(5 if spread else (2 if col == self.active else 1.5))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawPoints(points)
        if self.show_reference:
            pen = QPen(QColor(MUTED), 1, Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            painter.setPen(pen)
            path = self.baseline[0] if self.zoom == 1 else geometry(self.reference, self.column, start, stop)[0]
            painter.drawPath(path)
        painter.restore()
        value = (self.draft if self.stroke is not None else self.values)[i]
        if value is not None:
            painter.setPen(QPen(QColor(CHANNELS[self.active][1]), 2))
            painter.setBrush(QColor("white"))
            painter.drawEllipse(self.point(i, value), 4.5, 4.5)
        painter.restore()


class LutEditor(QWidget):
    selected = Signal(int, int)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        tools = QHBoxLayout()
        tools.addWidget(label("编辑通道"))
        self.buttons = QButtonGroup(self)
        for col, (name, color) in enumerate(CHANNELS):
            radio = QRadioButton(name)
            radio.setAccessibleName(f"编辑 {name} 通道")
            radio.setStyleSheet(f"QRadioButton {{ color: {color}; font-weight: bold; }}")
            self.buttons.addButton(radio, col)
            tools.addWidget(radio)
        tools.addSpacing(8)
        tools.addWidget(label("索引"))
        self.index = QSpinBox()
        self.index.setAccessibleName("定位 LUT 采样索引")
        self.index.setKeyboardTracking(False)
        tools.addWidget(self.index)
        tools.addStretch()
        self.reference = QCheckBox("所选通道 IQ 基线")
        tools.addWidget(self.reference)
        layout.addLayout(tools)
        self.plot = LutCurve()
        layout.addWidget(self.plot, 1)
        self.fit_button = button("回到全图", self.plot.fit)
        self.fit_button.setEnabled(False)
        self.fit_button.setToolTip("显示全部采样点及 RGB 完整量程")
        tools.addWidget(self.fit_button)
        self.readout = label("")
        readings = QHBoxLayout()
        readings.addWidget(self.readout)
        readings.addStretch()
        self.view_info = label("", "muted")
        readings.addWidget(self.view_info)
        layout.addLayout(readings)
        self.plot.zoom_changed.connect(self.show_view)
        self.buttons.idClicked.connect(lambda col: self.locate(self.index.value(), col))
        self.index.valueChanged.connect(lambda i: self.locate(i, self.plot.active))
        self.reference.toggled.connect(self.toggle_reference)
        self.plot.picked.connect(self.selected)
        self.plot.selected.connect(lambda i: self.selected.emit(i, self.plot.active))
        self.plot.preview.connect(self.show_values)

    def locate(self, index, col):
        self.plot.reveal(index, col)
        self.selected.emit(index, col)

    def set_table(self, sheet, columns, channels, reference, row, col, editable):
        if self.plot.stroke is not None and self.plot.anchor != row:
            self.plot.cancel()
        with QSignalBlocker(self.index):
            self.index.setRange(0, len(channels[col])-1)
            self.index.setValue(row)
        self.buttons.button(col).setChecked(True)
        self.plot.set_table(sheet, columns, channels, reference, row, col, editable)
        self.show_view(self.plot.zoom)
        if self.plot.stroke is None:
            self.show_values(row)

    def show_view(self, zoom):
        self.fit_button.setEnabled(zoom > 1)
        left, right = self.plot.index_window()
        text = f"全图 · {len(self.plot.values)} 点" if zoom == 1 else f"{zoom:.3g}× · 索引 {math.ceil(left)}–{math.floor(right)}"
        self.view_info.setText(text)

    def show_values(self, index, draft=None):
        values = [v[index] for v in self.plot.channels]
        if draft is not None:
            values[self.plot.active] = draft
        readings = "     ".join(f"{name}  {value if value is not None else '—'}"
                                for (name, _), value in zip(CHANNELS, values))
        self.readout.setText(f"索引 {index}     {readings}")

    def toggle_reference(self, checked):
        self.plot.show_reference = checked
        self.plot.update()
