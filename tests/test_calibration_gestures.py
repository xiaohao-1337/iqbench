"""Exercise mouse gestures through the workbench queue and device readback."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionSlider

from board.rkaiq_calibration import Calibration
from rkaiq_desktop.app import Window


def example():
    dark = {"ISO": [50, 100, 200, 400, 800], **{c+"_Channel": [256.25]*5 for c in ("R", "Gr", "Gb", "B")}}
    point = dict(lumapoint=list(range(16)), lumapoint2=list(range(0, 32, 2)),
                 sigma=[32]*16, lo_sigma=[20]*16, hi_sigma=[25]*16)
    noise = dict(SNR_Mode="LSNR", Sensor_Mode="lcg", Calib_ISO=[dict(point, iso=s) for s in (50, 100)])
    matrix = dict(name="D65", illumination="D65", ccMatrix=[1,0,0,0,1,0,0,0,1], ccOffsets=[0]*3)
    lut = {"name": "Normal", "Table": {f"look_up_table_{ch}": [v]*729
                                       for ch, v in zip("rgb", (120, 2048, 800))}}
    return Calibration({"ablc_calib": {"BlcTuningPara": {"BLC_Data": dark}},
                        "bayertnr_v2": {"CalibPara": {"Setting": [noise]}},
                        "ccm_calib": {"TuningPara": {"matrixAll": [matrix]}},
                        "lut3d_calib": {"ALut3D": {"lutAll": [lut]}}})


class GestureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        settings = QSettings(str(Path(tmp.name)/"settings.ini"), QSettings.Format.IniFormat)
        with patch("rkaiq_desktop.workbench.QSettings", return_value=settings):
            self.window = Window()
        self.addCleanup(self.close_window)
        self.transport = self.window.session = Mock()
        self.window.host = "fixture"
        cal = example()
        self.window.open_selection(dict(iq_file="fixture", state=cal.defaults, defaults=cal.defaults.copy(),
                                        calibration=cal.metadata()))
        wb = self.window.workbench
        wb.show_calibration("blc")
        self.editor = wb.calibration
        self.editor.views.setCurrentIndex(1)
        self.plot = self.editor.curve
        self.window.show()
        self.app.processEvents()

    def close_window(self):
        self.window.session = None
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def stroke(self, first, last):
        start = self.plot.point(first, self.plot.values[first]).toPoint()
        height = self.plot.plot_rect().height()
        end = self.plot.point(last, self.plot.values[last]).toPoint() - QPoint(0, round(height*.44))
        QTest.mousePress(self.plot, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(self.plot, start-QPoint(0, round(height*.32)))
        QTest.mouseMove(self.plot, end)
        self.assertFalse(self.window.pending)
        self.transport.submit.assert_not_called()
        return end

    def test_stroke_is_one_batch_in_selected_iso_slice_and_column(self):
        ed = self.editor
        ed.selector.setCurrentIndex(1)
        ed.channel.setCurrentIndex(2)
        ed.slice.setCurrentIndex(1)
        self.assertEqual(self.plot.xlabels, list(range(0, 32, 2)))
        end = self.stroke(1, 4)
        QTest.mouseRelease(self.plot, Qt.MouseButton.LeftButton, pos=end)
        changes = self.window.pending.copy()
        self.assertEqual(set(changes), {ed.key(i, 2) for i in range(17, 21)})
        self.assertTrue(all(type(v) is int for v in changes.values()))
        self.window.dispatch()
        self.transport.submit.assert_called_once_with("set", {"set": changes}, None)
        self.window.receive("set", {"state": changes})
        ed.views.setCurrentIndex(0)
        self.assertEqual(ed.grid.item(20, 2).text(), str(changes[ed.key(20, 2)]))

    def test_escape_switch_and_lost_readback_cancel_a_stroke(self):
        end = self.stroke(1, 3)
        QTest.keyClick(self.plot, Qt.Key.Key_Escape)
        QTest.mouseRelease(self.plot, Qt.MouseButton.LeftButton, pos=end)
        self.assertFalse(self.window.pending)
        end = self.stroke(1, 3)
        self.editor.channel.setCurrentIndex(2)
        QTest.mouseRelease(self.plot, Qt.MouseButton.LeftButton, pos=end)
        self.assertFalse(self.window.pending)
        end = self.stroke(1, 3)
        self.window.state.pop(self.editor.key(2, 2))
        self.window.render()
        QTest.mouseRelease(self.plot, Qt.MouseButton.LeftButton, pos=end)
        self.assertFalse(self.window.pending)
        self.assertIsNone(self.plot.values[2])
        self.assertTrue(self.plot.editable)
        end = self.stroke(3, 1)
        QTest.mouseRelease(self.plot, Qt.MouseButton.LeftButton, pos=end)
        self.assertEqual(set(self.window.pending), {self.editor.key(3, 2)})

    def test_slider_defers_write_and_ccm_keeps_precise_input(self):
        ed = self.editor
        ed.selector.setCurrentIndex(2)
        self.assertFalse(ed.views.isTabEnabled(1))
        self.app.processEvents()
        self.assertTrue(ed.slider.isEnabled())
        option = QStyleOptionSlider()
        ed.slider.initStyleOption(option)
        rect = ed.slider.style().subControlRect(QStyle.ComplexControl.CC_Slider, option,
                                                QStyle.SubControl.SC_SliderHandle, ed.slider)
        start = rect.center()
        end = start+QPoint(12, 0)
        QTest.mousePress(ed.slider, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(ed.slider, end)
        self.assertNotEqual(ed.value.value(), 1)
        self.assertFalse(self.window.pending)
        QTest.mouseRelease(ed.slider, Qt.MouseButton.LeftButton, pos=end)
        self.assertEqual(self.window.pending, {ed.key(0, 0): ed.value.value()})
        ed.value.setValue(-0.03125)
        ed.apply.click()
        self.assertEqual(self.window.pending, {ed.key(0, 0): -0.03125})

    def open_lut(self):
        ed = self.editor
        self.window.workbench.show_calibration("lut3d")
        self.app.processEvents()
        self.assertEqual(ed.views.currentIndex(), 1)
        self.assertFalse(ed.slice.isVisible())
        self.assertFalse(ed.channel.isVisible())
        self.assertEqual(ed.curves["groups"][0]["axes"][0], list(range(729)))
        self.assertEqual([g[1].size() for g in ed.lut.plot.paths], [729]*3)
        return ed.lut, ed.lut.plot

    def test_lut_whole_green_line_drag_is_one_native_range_batch(self):
        lut, plot = self.open_lut()
        self.assertEqual(plot.active, 0)
        start = plot.channel_point(0, 2048, 1).toPoint()
        end = plot.channel_point(728, 4095, 1).toPoint() - QPoint(0, 2)
        QTest.mousePress(plot, Qt.MouseButton.LeftButton, pos=start)
        self.assertEqual(plot.active, 1)
        self.assertTrue(lut.buttons.button(1).isChecked())
        QTest.mouseMove(plot, start-QPoint(0, 3))
        QTest.mouseMove(plot, end)
        self.assertFalse(self.window.pending)
        self.transport.submit.assert_not_called()
        QTest.mouseRelease(plot, Qt.MouseButton.LeftButton, pos=end)
        changes = self.window.pending.copy()
        self.assertEqual(set(changes), {self.editor.key(i, 1) for i in range(729)})
        self.assertGreater(changes[self.editor.key(728, 1)], 3900)
        self.assertTrue(all(type(v) is int and 2048 < v <= 4095 for v in changes.values()))
        self.assertEqual(lut.index.value(), 728)
        self.window.dispatch()
        self.transport.submit.assert_called_once_with("set", {"set": changes}, None)
        self.window.receive("set", {"state": changes})
        self.editor.views.setCurrentIndex(0)
        self.assertEqual([self.editor.grid.item(728, c).text() for c in range(3)],
                         ["120", str(changes[self.editor.key(728, 1)]), "800"])

    def test_lut_exact_index_on_overlapping_lines_and_cancel(self):
        ed = self.editor
        lut, plot = self.open_lut()
        for i in range(729):
            self.window.state[ed.key(i, 2)] = 120
        self.window.render()
        lut.buttons.button(2).click()
        lut.index.setValue(563)
        self.assertEqual((ed.grid.currentRow(), ed.grid.currentColumn()), (563, 2))
        start = plot.point(563, 120).toPoint()
        end = start-QPoint(0, 5)
        QTest.mousePress(plot, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(plot, end)
        QTest.keyClick(plot, Qt.Key.Key_Escape)
        QTest.mouseRelease(plot, Qt.MouseButton.LeftButton, pos=end)
        self.assertFalse(self.window.pending)
        QTest.mousePress(plot, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseRelease(plot, Qt.MouseButton.LeftButton, pos=end)
        self.assertEqual(set(self.window.pending), {ed.key(563, 2)})
        self.assertIn("索引 563", lut.readout.text())
        ed.views.setCurrentIndex(0)
        ed.grid.setCurrentCell(728, 0)
        ed.views.setCurrentIndex(1)
        self.assertEqual((lut.index.value(), plot.active), (728, 0))
        self.assertEqual([len(s) for s in plot.channels], [729]*3)

    def test_lut_gap_and_lost_readback(self):
        ed = self.editor
        lut, plot = self.open_lut()
        self.window.state.pop(ed.key(9, 0))
        self.window.render()
        lut.index.setValue(8)
        start = plot.point(8, 120).toPoint()
        end = plot.point(30, 200).toPoint()
        QTest.mousePress(plot, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(plot, end)
        self.assertEqual(plot.last_index, 8)
        self.window.state.pop(ed.key(8, 0))
        self.window.render()
        QTest.mouseRelease(plot, Qt.MouseButton.LeftButton, pos=end)
        self.assertFalse(self.window.pending)
        self.assertIn("R  —", lut.readout.text())

    def wheel(self, plot, pos, delta):
        event = QWheelEvent(pos, plot.mapToGlobal(pos), QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        self.app.sendEvent(plot, event)
        self.assertTrue(event.isAccepted())

    def test_lut_wheel_keeps_cursor_anchor_drag_indices_and_readback(self):
        lut, plot = self.open_lut()
        self.assertFalse(lut.fit_button.isEnabled())
        anchor = plot.channel_point(211, 2048, 1)
        self.wheel(plot, anchor, 720)
        self.assertLess((plot.channel_point(211, 2048, 1)-anchor).manhattanLength(), 1e-8)
        self.assertGreater(plot.zoom, 10)
        self.assertTrue(lut.fit_button.isEnabled())
        self.assertIsNone(plot.hit_index(QPointF(-1, -1)))
        end = plot.channel_point(214, 2048, 1).toPoint()-QPoint(0, 6)
        QTest.mousePress(plot, Qt.MouseButton.LeftButton, pos=anchor.toPoint())
        QTest.mouseMove(plot, anchor.toPoint()-QPoint(0, 3))
        zoom = plot.zoom
        self.wheel(plot, anchor, 120)
        self.assertEqual(plot.zoom, zoom)
        self.assertFalse(self.window.pending)
        QTest.mouseRelease(plot, Qt.MouseButton.LeftButton, pos=end)
        changes = self.window.pending.copy()
        self.assertEqual(set(changes), {self.editor.key(i, 1) for i in range(211, 215)})
        self.assertTrue(all(2048 < v < 2090 for v in changes.values()))
        self.window.dispatch()
        self.window.receive("set", {"state": changes})
        self.assertEqual(plot.zoom, zoom)
        lut.fit_button.click()
        self.assertEqual(plot.index_window(), (0, 728))
        self.assertEqual(plot.value_window(), (0, 4095))
        self.assertEqual(plot.values[214], changes[self.editor.key(214, 1)])
        self.assertFalse(self.window.pending)
        self.transport.submit.assert_called_once()

    def test_lut_wheel_limits_navigation_and_new_profile(self):
        lut, plot = self.open_lut()
        for pos in (plot.plot_rect().bottomLeft(), plot.plot_rect().topRight()):
            self.wheel(plot, pos, 12000)
            left, right = plot.index_window()
            self.assertAlmostEqual(right-left, 4)
            self.assertGreaterEqual(left, 0)
            self.assertLessEqual(right, 728)
            self.wheel(plot, pos, -12000)
            self.assertEqual(plot.index_window(), (0, 728))
        self.wheel(plot, plot.plot_rect().center(), 600)
        lut.index.setValue(728)
        self.assertTrue(plot.plot_rect().adjusted(-.01, -.01, .01, .01).contains(plot.point(728, plot.values[728])))
        self.editor.selector.setCurrentIndex(0)
        self.window.workbench.show_calibration("lut3d")
        self.assertEqual(plot.zoom, 1)
        self.assertFalse(self.window.pending)
        self.transport.submit.assert_not_called()
