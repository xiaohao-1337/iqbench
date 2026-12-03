"""Regressions for preview sampling, capture ordering, and reference lifetime."""

import base64
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import rkaiq_preview as preview
from rkaiq_desktop.app import Window
from rkaiq_desktop.comparison import camera_image


class PreviewTests(unittest.TestCase):
    def test_layout_and_variance(self):
        text = ("Width/Height : 10/4\nPixel Format : 'NV21'\nBytes per Line : 16\n"
                "Size Image : 96\nQuantization : Full Range\nYCbCr/HSV Encoding: Rec. 709")
        self.assertEqual(preview.layout(text), (10, 4, 16, "NV21", "bt709", "full"))
        with self.assertRaises(ValueError):
            preview.layout(text.replace("96", "88"))
        self.assertEqual(list(preview.temporal_variances([b"\x07\x01", b"\x07\x02", b"\x07\x03"])), [0, 1])

    def test_pc_converts_padded_nv12_and_nv21_with_the_declared_range(self):
        for pixel, chroma in [("NV12", [90, 240]), ("NV21", [240, 90])]:
            data = {"source": ["self", 2, 2, pixel, "bt601", "limited"], "stride": 4,
                    "pixels": base64.b64encode(bytes([81,81,0,0]*2 + chroma + [0,0]))}
            image = camera_image(data)
            self.assertEqual(image.pixelColor(1, 1).getRgb()[:3], (254, 0, 0))
            data["source"][5] = "full"
            self.assertEqual(camera_image(data).pixelColor(0, 0).getRgb()[:3], (238, 14, 14))
            data["pixels"] = "AA=="
            with self.assertRaisesRegex(ValueError, "长度"):
                camera_image(data)

    def test_missing_selfpath_never_opens_mainpath(self):
        with patch.object(preview, "checked_run") as run:
            with self.assertRaisesRegex(ValueError, "副路"):
                preview.capture({"video": "/dev/video0"})
            run.assert_not_called()

    def test_stale_reply_cannot_replace_last_image_or_skip_restore(self):
        app = QApplication.instance() or QApplication([])
        window = Window()
        window.session = Mock()
        panel = window.workbench.comparison
        panel.path = Path("reference.png")
        frame = panel.views[1].shot = object()
        window.restore_queued = True
        window.finish_capture("capture", {"frame": {}})
        self.assertIs(panel.views[1].shot, frame)
        window.dispatch()
        window.session.submit.assert_called_once_with("restore", {"restore": True}, None)
        window.session = None
        window.reset_tuning()
        self.assertIsNone(panel.views[0].shot)
        self.assertIsNone(panel.path)
        window.close()

    def test_failed_replacement_preserves_reference(self):
        app = QApplication.instance() or QApplication([])
        window = Window()
        panel = window.workbench.comparison
        panel.path = Path("old.png")
        original = panel.views[0].shot = object()
        window.reference_target = Path("new.png")
        with patch("rkaiq_desktop.app.Shot.read", return_value=Mock()), patch(
                "rkaiq_desktop.app.save_png", side_effect=OSError("磁盘空间不足")):
            window.finish_capture("reference", {"frame": {}})
        self.assertIs(panel.views[0].shot, original)
        self.assertEqual(panel.path, Path("old.png"))
        self.assertIsNone(window.reference_target)
        self.assertIn("磁盘空间不足", panel.note.text())
        window.close()
