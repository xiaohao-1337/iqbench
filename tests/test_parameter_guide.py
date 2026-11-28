"""Exercise the guide through the real workbench controls with a recording transport."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtGui import QFocusEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from board.rkaiq_controls import MANUAL_EXPOSURE, PARAMETERS
from rkaiq_desktop.app import Window
from rkaiq_desktop.guide import FRAME
from rkaiq_desktop.guide_topics import TOPICS
from rkaiq_desktop.widgets import GAMMA_X


class GuideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.settings = QSettings(str(Path(temp.name) / "guide.ini"), QSettings.Format.IniFormat)
        settings_patch = patch("rkaiq_desktop.workbench.QSettings", return_value=self.settings)
        settings_patch.start()
        self.addCleanup(settings_patch.stop)
        self.window = Window()
        self.wb = self.window.workbench
        self.window.show()
        self.addCleanup(self.close_window)
        self.session = self.window.session = Mock()
        self.window.host = "test"
        self.state = {"gamma_curve": list(GAMMA_X), "ae_mode": "RK_AIQ_OP_MODE_AUTO",
                      "ae_time": 2., "brightness": 128, "contrast": 128, "saturation": 128,
                      "sharp": True, "ae_flicker": False, "wb_mode": "CALIB_WB_MODE_AUTO"}
        self.window.open_selection(dict(state=self.state, defaults=self.state.copy(), iq_file="test.json",
                                        ranges={"ae_time": [1, 20]}, work_mode="RK_AIQ_WORKING_MODE_NORMAL"))

    def close_window(self):
        self.window.session = None
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_every_topic_loads_distinct_comparisons_without_io(self):
        self.assertEqual(set(TOPICS), set(self.wb.rows) | {"gamma_curve"})
        self.assertEqual(set(PARAMETERS), set(self.wb.rows))
        for key, topic in TOPICS.items():
            with self.subTest(key=key):
                entry = self.wb.gamma_example if key == "gamma_curve" else self.wb.rows[key].example
                self.assertTrue(entry.isEnabled())
                entry.click()
                guide = self.wb.guide
                self.assertEqual(guide.key, key)
                self.assertEqual(guide.atlas.width(), FRAME.width()*len(topic.states))
                self.assertEqual(guide.atlas.height(), FRAME.height()*guide.frames)
                base = guide.plates[0].frame.toImage()
                for index in range(1, len(topic.states)):
                    guide.variant.setCurrentIndex(index)
                    self.assertNotEqual(base, guide.plates[1].frame.toImage())
        self.assertEqual(self.window.pending, {})
        self.window.dispatch()
        self.session.submit.assert_not_called()

    def test_follow_f1_pin_and_synchronized_playback(self):
        self.wb.open_guide("brightness")
        guide = self.wb.guide
        self.wb.rows["ae_time"].example.click()
        self.assertIn("手动曝光", guide.live.text())
        self.assertTrue(guide.timer.isActive())
        guide.play.click()
        self.assertFalse(guide.timer.isActive())
        guide.advance()
        self.assertEqual(guide.index, 1)
        for column, plate in enumerate(guide.plates):
            frame = guide.atlas.copy(column*FRAME.width(), FRAME.height(), FRAME.width(), FRAME.height())
            self.assertEqual(plate.frame.toImage(), frame.toImage())
        guide.replay()
        self.assertEqual(guide.index, 0)
        focus = QFocusEvent(QEvent.Type.FocusIn)
        guide.pin.setChecked(True)
        control = self.wb.rows["sharp"].control
        self.app.sendEvent(control, focus)
        self.assertEqual(guide.key, "ae_time")
        QTest.keyClick(control, Qt.Key.Key_F1)
        self.assertEqual(guide.key, "sharp")
        guide.pin.setChecked(False)
        self.app.sendEvent(self.wb.gamma_plot, focus)
        self.assertEqual(guide.key, "gamma_curve")
        self.wb.open_guide("bayer3d")
        guide.close()
        self.assertFalse(guide.timer.isActive())
        self.session.submit.assert_not_called()

    def test_disabled_context_compact_preference_and_display_recovery(self):
        self.window.resize(760, 490)
        self.wb.open_guide("ae_time")
        self.assertFalse(self.wb.rows["ae_time"].control.isEnabled())
        self.assertIn("手动曝光", self.wb.guide.live.text())
        self.wb.open_guide("wb_scene")
        self.assertIn("未提供此项读数", self.wb.guide.live.text())
        self.window.state["ae_mode"] = MANUAL_EXPOSURE
        self.window.render()
        self.assertTrue(self.wb.rows["ae_time"].control.isEnabled())
        self.wb.show_hints.setChecked(False)
        self.assertTrue(self.wb.rows["sharp"].hint.isHidden())
        self.assertFalse(self.settings.value("guide/hints", True, type=bool))
        self.wb.guide.move(30000, 30000)
        self.wb.guide.ensure_visible()
        self.assertTrue(self.app.primaryScreen().availableGeometry().intersects(self.wb.guide.frameGeometry()))
        self.wb.guide.close()
        self.assertTrue(self.settings.value("guide/geometry"))
        self.window.reset_tuning()
        self.wb.open_guide("hdr3_gain")
        self.assertIn("设备会话未打开", self.wb.guide.live.text())
        self.session.submit.assert_not_called()

    def test_direct_edits_still_coalesce_and_readback_is_distinct(self):
        for key in ("brightness", "contrast", "saturation"):
            self.wb.rows[key].control.setValue(135)
        self.wb.open_guide("brightness")
        self.assertIn("待确认目标：135", self.wb.guide.live.text())
        self.assertIn("已回读：128", self.wb.guide.live.text())
        self.window.dispatch()
        edits = {key: 135 for key in ("brightness", "contrast", "saturation")}
        self.session.submit.assert_called_once_with("set", {"set": edits}, None)
        self.window.receive("set", {"state": edits})
        self.assertNotIn("待确认目标", self.wb.guide.live.text())
        self.assertIn("已回读：135", self.wb.guide.live.text())
        self.assertIn("IQ 基线：128", self.wb.guide.live.text())
        self.wb.guide.close()
        self.window.state["brightness"] = 140
        self.window.render()
        self.wb.open_guide("brightness")
        self.assertIn("已回读：140", self.wb.guide.live.text())


if __name__ == "__main__":
    unittest.main()
