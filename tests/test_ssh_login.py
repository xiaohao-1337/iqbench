"""Login form defaults, password authentication and per-address host key replacement."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import paramiko
from PySide6.QtWidgets import QApplication

from rkaiq_desktop import session
from rkaiq_desktop.connection import ConnectionPage
from rkaiq_desktop.theme import STYLE


class LoginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.old_key = paramiko.ECDSAKey.generate()
        cls.new_key = paramiko.ECDSAKey.generate()

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.cache = self.folder / "known_hosts"
        self.enterContext(patch.object(session, "USER_DIR", self.folder))

    def test_defaults_and_mask_without_device_file(self):
        with patch.object(session, "BOARD_DIR", self.folder / "board"):
            defaults = session.device_defaults()
            self.assertEqual(defaults, {"host": "", "user": "", "password": ""})
            (self.folder / "device.local.json").write_text('{"host":"other-board","password":""}')
            self.assertEqual(session.device_defaults(), {"host":"other-board", "user":"", "password":""})
        with patch("rkaiq_desktop.connection.DEVICE_DEFAULTS", defaults):
            page = ConnectionPage()
        page.setStyleSheet(STYLE)
        page.ensurePolished()
        page.host.setText("example.invalid")
        page.user.setText("fixture")
        page.password.setText("demo")
        self.assertEqual(page.password.displayText(), "****")
        login = Mock()
        page.login_requested.connect(login)
        page.login_button.click()
        login.assert_called_once_with("example.invalid", "fixture", "demo")
        page.close()

    def test_changed_key_at_a_nondefault_address(self):
        device, other = "first.invalid", "second.invalid"
        self.cache.write_text(f"{device},{other} {self.old_key.get_name()} {self.old_key.get_base64()}\n")
        with paramiko.SSHClient() as client:
            with patch.object(client, "connect") as authenticate, patch.object(client, "get_transport") as transport:
                transport.return_value.get_remote_server_key.return_value = self.new_key
                session.connect(client, device, "operator", "test password")
                self.assertEqual(authenticate.call_count, 1)
                self.assertFalse(authenticate.call_args.kwargs["look_for_keys"])
                self.assertFalse(authenticate.call_args.kwargs["allow_agent"])
        saved = paramiko.HostKeys(str(self.cache))
        self.assertTrue(saved.check(device, self.new_key))
        self.assertFalse(saved.check(device, self.old_key))
        self.assertTrue(saved.check(other, self.old_key))

    def test_failed_authentication_preserves_the_old_key(self):
        device = "test-board"
        session.remember_host_key(device, self.old_key)
        before = self.cache.read_bytes()
        with paramiko.SSHClient() as client, patch.object(client, "connect", side_effect=paramiko.AuthenticationException):
            with self.assertRaises(paramiko.AuthenticationException):
                session.connect(client, device, "operator", "wrong")
        self.assertEqual(self.cache.read_bytes(), before)

    def test_deployment_error_follows_successful_login_event(self):
        events, finished = Mock(), Mock()
        with patch.object(session, "BOARD_DIR", self.folder), patch.object(session, "connect") as authenticate:
            session.SshSession(events, finished).run("test-board", "operator", "test password")
        authenticate.assert_called_once()
        events.assert_called_once_with("phase", "connected")
        self.assertTrue(finished.call_args.args[0])
