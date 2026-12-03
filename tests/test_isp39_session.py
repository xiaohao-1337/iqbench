"""ISP39 receiver lifetime, calibration routing and exposure mode guards."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import rkaiq_bridge as bridge
from rkaiq_calibration import Calibration


class ReceiverTests(unittest.TestCase):
    def test_read_reconnects_after_eof(self):
        endpoint = bridge.SessionSocket("camera")
        old = endpoint.connection = Mock()
        self.enterContext(patch.object(bridge.socket, "AF_UNIX", 1, create=True))
        with patch.object(bridge.socket, "socket") as new, patch.object(
                bridge, "socket_request", side_effect=[ConnectionError(), {"field": 5}]) as request:
            self.assertEqual(endpoint.request(["field"], None), {"field": 5})
        old.close.assert_called_once()
        new.return_value.connect.assert_called_once_with("camera")
        self.assertEqual(request.call_count, 2)

    def test_ambiguous_write_is_never_repeated(self):
        endpoint = bridge.SessionSocket("camera")
        old = endpoint.connection = Mock()
        with patch.object(bridge, "socket_request", side_effect=ConnectionError()) as request:
            with self.assertRaises(ConnectionError):
                endpoint.request(["field"], {"field": 5})
        old.close.assert_called_once()
        self.assertIsNone(endpoint.connection)
        request.assert_called_once()

    def test_module_read_write_paths_keep_separate_iq_export_paths(self):
        cal = Calibration({}, "scene_isp39")
        for iq, native in (
            ("/bayertnr/stAuto/dyn", "/uapi/0/btnr_uapi/attr/stAuto/dyn"),
            ("/lut3d/calibdb", "/uapi/0/lut3d_uapi/calibdb"),
            ("/lut3d/tunning/stMan/dyn", "/uapi/0/lut3d_uapi/attr/stMan/dyn"),
        ):
            self.assertEqual(cal.native_path(iq), native)

    def test_manual_exposure_rejects_automatic_compensation(self):
        op = bridge.isp39.EXP_ATTR + "/commCtrl/sw_aeT_opt_mode"
        with patch.object(bridge, "read_parameters", return_value={op: bridge.MANUAL_EXPOSURE}), patch.object(
                bridge, "exchange") as exchange:
            with self.assertRaisesRegex(ValueError, "自动曝光"):
                bridge.isp39_auto_exposure("camera", {"ae_ev"}, "RK_AIQ_WORKING_MODE_NORMAL", {"ae_ev": 12})
            exchange.assert_not_called()


if __name__ == "__main__":
    unittest.main()
