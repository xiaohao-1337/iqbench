"""Draw a single calibration series and submit a mouse stroke on release."""

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from .theme import ACCENT, BORDER, MUTED


def drag_value(raw, low, high, digits):
    # Match both the field type and the six significant digits of RKAIQ readback.
    value = int(round(raw)) if digits == 0 else round(float(f"{raw:.6g}"), digits)
    return min(high, max(low, value))


class CalibrationCurve(QWidget):
    selected = Signal(int)
    preview = Signal(int, object)
    committed = Signal(object)  # Row offsets are integer keys, not QVariantMap strings.

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(172)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("标定曲线，拖动节点后松开应用，Esc 取消")
        self.series = None
        self.values = []
        self.reference = []
        self.xlabels = []
        self.axis = ""
        self.column = ("", 0, 1, 0)
        self.editable = False
        self.selected_index = 0
        self.limits = (0, 1)
        self.stroke = None

    def set_series(self, series, axis, xlabels, column, values, reference, selected, editable, full_scale):
        if self.stroke is not None and (self.series != series or self.values != values or not editable):
            self.cancel()
        self.series, self.axis, self.xlabels, self.column = series, axis, xlabels, column
        self.values, self.reference = values, reference
        self.selected_index = selected if self.stroke is None else self.last_index
        self.editable = editable
        if self.stroke is None:
            _, low, high, digits = column
            visible = [v for v in (*values, *reference) if v is not None]
            if full_scale or not visible:
                self.limits = (low, high)
            else:
                bottom, top = min(visible), max(visible)
                margin = max((top-bottom)*.15, max(abs(bottom), abs(top))*.025,
                             1 if digits == 0 else min(.25, (high-low)*.025))
                self.limits = (max(low, bottom-margin), min(high, top+margin))
        self.update()

    def plot_rect(self):
        return QRectF(self.rect()).adjusted(65, 22, -36, -36)

    def index_window(self):
        return 0, max(1, len(self.values)-1)

    def value_window(self):
        return self.limits

    def point(self, index, value):
        rect = self.plot_rect()
        left, right = self.index_window()
        low, high = self.value_window()
        return QPointF(rect.left() + rect.width()*(index-left)/(right-left),
                       rect.bottom() - rect.height()*(value-low)/(high-low))

    def paintEvent(self, _):
        if not self.values:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.plot_rect()
        align = Qt.AlignmentFlag
        low, high = self.limits
        painter.fillRect(rect, QColor("white"))
        for y in (low, (low+high)/2, high):
            py = self.point(0, y).y()
            painter.setPen(QColor(BORDER))
            painter.drawLine(QPointF(rect.left(), py), QPointF(rect.right(), py))
            painter.setPen(QColor(MUTED))
            painter.drawText(QRectF(0, py-9, rect.left()-6, 18), align.AlignRight | align.AlignVCenter, f"{y:.5g}")
        count = len(self.values)
        ticks = max(2, min(count, int(rect.width()/82)))
        for i in sorted({round(t*(count-1)/(ticks-1)) for t in range(ticks)}):
            x = self.point(i, low).x()
            painter.drawText(QRectF(x-40, rect.bottom()+2, 80, 17), align.AlignCenter, str(self.xlabels[i]))
        painter.drawText(QRectF(rect.left(), rect.bottom()+18, rect.width(), 18), align.AlignCenter,
                         self.axis + "（节点等距）")
        painter.drawText(QRectF(rect.left(), 0, rect.width(), 19), align.AlignLeft, self.column[0])
        drawn = self.values if self.stroke is None else self.draft
        for values, color, style in ((self.reference, MUTED, Qt.PenStyle.DashLine),
                                     (drawn, ACCENT, Qt.PenStyle.SolidLine)):
            painter.setPen(QPen(QColor(color), 1.7, style))
            previous = None
            for i, value in enumerate(values):
                current = None if value is None else self.point(i, value)
                if current is not None and previous is not None:
                    painter.drawLine(previous, current)
                previous = current
        for i, value in enumerate(drawn):
            if value is not None:
                active = i == self.selected_index
                painter.setBrush(QColor(ACCENT if active else "white"))
                radius = 5 if active else 3.5
                painter.drawEllipse(self.point(i, value), radius, radius)

    def hit_index(self, pos):
        hits = [((self.point(i, v)-pos).manhattanLength(), i)
                for i, v in enumerate(self.values) if v is not None]
        hit = min(hits, default=(float("inf"), None))
        return hit[1] if hit[0] <= 16 else None

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self.editable:
            return
        index = self.hit_index(event.position())
        if index is None:
            return
        self.selected.emit(index)
        self.stroke = event.position()
        self.anchor = self.last_index = index
        self.first_valid = next((i+1 for i in range(index-1, -1, -1) if self.values[i] is None), 0)
        self.last_valid = next((i-1 for i in range(index+1, len(self.values)) if self.values[i] is None),
                               len(self.values)-1)
        self.last_pos = event.position()
        self.draft = self.values.copy()
        self.setCursor(Qt.CursorShape.CrossCursor)

    def mouseMoveEvent(self, event):
        if self.stroke is not None:
            self.draw_to(event.position())

    def draw_to(self, pos):
        if pos == self.last_pos:
            return
        rect = self.plot_rect()
        left, right = self.index_window()
        delta = round((pos.x()-self.stroke.x())*(right-left)/rect.width())
        index = min(self.last_valid, math.floor(right), max(self.first_valid, math.ceil(left), self.anchor+delta))
        low, high = self.value_window()
        value = self.values[self.anchor] + (self.stroke.y()-pos.y())*(high-low)/rect.height()
        value = min(high, max(low, value))
        previous = self.last_index
        start = self.draft[previous]
        for i in range(min(index, previous), max(index, previous)+1):
            fraction = (i-previous)/(index-previous) if index != previous else 1
            if i != previous or index == previous:
                self.draft[i] = drag_value(start+(value-start)*fraction, *self.column[1:])
        self.last_index, self.last_pos = index, pos
        self.selected_index = index
        self.preview.emit(index, self.draft[index])
        self.update()

    def mouseReleaseEvent(self, event):
        if self.stroke is None or event.button() != Qt.MouseButton.LeftButton:
            return
        self.draw_to(event.position())
        changes = {i: v for i, v in enumerate(self.draft) if v != self.values[i]}
        index = self.last_index
        self.cancel()
        self.selected.emit(index)
        if changes:
            self.committed.emit(changes)

    def cancel(self):
        self.stroke = None
        self.unsetCursor()
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.stroke is not None:
            self.cancel()
            self.selected.emit(self.anchor)
        else:
            super().keyPressEvent(event)

    def hideEvent(self, event):
        self.cancel()
        super().hideEvent(event)
