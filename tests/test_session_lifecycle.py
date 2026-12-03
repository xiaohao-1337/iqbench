"""Board preflight, in-memory modules and verified rollback at session boundaries."""

import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "board"))
import bootstrap
import rkaiq_bridge as bridge


class SessionLifecycleTests(unittest.TestCase):
    def test_preflight_names_each_missing_tool(self):
        required = {"media-ctl", "v4l2-ctl"}
        for missing in ({"media-ctl"}, {"v4l2-ctl"}, required):
            with self.subTest(missing=missing), patch.object(
                    bootstrap.shutil, "which", side_effect=lambda name: None if name in missing else "/usr/bin/"+name):
                with self.assertRaisesRegex(ValueError, "重新连接") as error:
                    bootstrap.check_tools()
                for name in required:
                    self.assertEqual(name in str(error.exception), name in missing)
        with patch.object(bootstrap.shutil, "which", side_effect=lambda name: name if name in required else None):
            bootstrap.check_tools()

    def test_uploaded_modules_import_each_other_in_memory(self):
        loader = bootstrap.SessionModules({"rkaiq_test_first.py": "from rkaiq_test_next import value",
                                           "rkaiq_test_next.py": "value = 42"})
        sys.meta_path.insert(0, loader)
        self.addCleanup(sys.meta_path.remove, loader)
        for name in loader.sources:
            self.addCleanup(sys.modules.pop, name, None)
        module = importlib.import_module("rkaiq_test_first")
        self.assertEqual(module.value, 42)
        self.assertFalse(hasattr(module, "__file__"))

    def make_session(self):
        device = {"brightness": 130, "contrast": 5}
        cal = Mock(scene_key="scene_isp30")
        session = bridge.TuningSession("", {}, {}, {}, (0, 0), "", "", {},
                                       {"brightness":128, "contrast": 0}, cal)
        session.remember_write({"brightness":130})
        self.enterContext(patch.object(bridge, "read_live", side_effect=lambda *_: {"state": device.copy()}))
        def update(_, changes, **kwargs):
            device.update(changes)
            return {"state": changes}
        self.enterContext(patch.object(bridge, "update_live", side_effect=update))
        return session, device

    def test_exit_restores_attempted_write_without_touching_other_controls(self):
        session, device = self.make_session()
        with patch.object(bridge, "same_owner", return_value=True):
            bridge.finish_selection(session)
        self.assertEqual(device, {"brightness":128, "contrast":5})
        self.assertFalse(session.touched)

    def test_later_external_edit_is_preserved_and_reported(self):
        session, device = self.make_session()
        device["brightness"] = 137
        with patch.object(bridge, "same_owner", return_value=True), self.assertRaisesRegex(OSError, "已保留"):
            bridge.finish_selection(session)
        self.assertEqual(device["brightness"], 137)

    def test_owner_replaced_releases_socket_without_touching_new_owner(self):
        session, device = self.make_session()
        session.api = Mock(spec=bridge.SessionSocket)
        with patch.object(bridge, "same_owner", return_value=False), self.assertRaisesRegex(OSError, "3A"):
            bridge.finish_selection(session)
        session.api.close.assert_called_once()
        self.assertEqual(device["brightness"], 130)
