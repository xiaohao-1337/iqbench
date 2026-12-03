"""Password-authenticated SSH transport for a single board tuning session."""

import json
import hashlib
import logging
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shlex
import socket
import sys
import tempfile
from threading import Event, Thread
from time import monotonic

import paramiko
from PySide6.QtCore import QIODevice, QLockFile, QSaveFile


BOARD_DIR = Path(__file__).resolve().parent.parent / "board"
USER_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "RKAIQ Workbench"
MAX_REPLY = 64 * 1024 * 1024
LOGIN_DEFAULTS = dict.fromkeys(("host", "user", "password"), "")


def device_defaults():
    folder = Path(sys.executable).parent if getattr(sys, "frozen", False) else BOARD_DIR.parent
    try:
        settings = json.loads((folder / "device.local.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        settings = {}
    defaults = LOGIN_DEFAULTS.copy()
    if isinstance(settings, dict):
        defaults.update((key, settings[key]) for key in defaults if isinstance(settings.get(key), str))
    return defaults


DEVICE_DEFAULTS = device_defaults()


def validate_login(host, user, password):
    if not re.fullmatch(r"[A-Za-z0-9:][A-Za-z0-9_.:%-]*", host):
        raise ValueError("请输入有效的设备 IP 或主机名")
    if not user:
        raise ValueError("请输入有效的 SSH 用户名")
    if not password:
        raise ValueError("请输入 SSH 密码")


def remember_host_key(host, key):
    """Replace this address's entries in the workbench cache after authentication."""
    USER_DIR.mkdir(parents=True, exist_ok=True)
    known_hosts = USER_DIR / "known_hosts"
    lock = QLockFile(str(known_hosts) + ".lock")
    if not lock.tryLock(2000):
        raise OSError("无法锁定主机密钥缓存")
    try:
        original = known_hosts.read_bytes() if known_hosts.exists() else b""
        address = host.encode("ascii")
        retained = []
        for line in original.splitlines(keepends=True):
            fields = line.split(None, 1)
            names = fields[0].split(b",") if len(fields) == 2 else []
            if address not in names:
                retained.append(line)
            else:
                aliases = [name for name in names if name != address]
                if aliases:
                    retained.append(b",".join(aliases) + b" " + fields[1])
        content = b"".join(retained)
        if content and not content.endswith(b"\n"):
            content += b"\n"
        content += f"{host} {key.get_name()} {key.get_base64()}\n".encode("ascii")
        if content != original:
            target = QSaveFile(str(known_hosts))
            if not target.open(QIODevice.OpenModeFlag.WriteOnly) or target.write(content) != len(content) or not target.commit():
                raise OSError(target.errorString())
    finally:
        lock.unlock()


def connect(client, host, user, password):
    # Boards are swapped at the same address. Each session negotiates the presented
    # host key and records it only after the password has been accepted.
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, username=user, password=password, timeout=8, banner_timeout=8,
                   auth_timeout=8, channel_timeout=8, allow_agent=False, look_for_keys=False)
    try:
        remember_host_key(host, client.get_transport().get_remote_server_key())
    except OSError as error:
        logging.getLogger(__name__).warning("无法更新工作台主机密钥缓存：%s", error)


def save_iq(target, iq):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=target.parent, delete=False) as output:
            temporary = Path(output.name)
            json.dump(iq, output, ensure_ascii=False, indent=2, allow_nan=False)
            output.write("\n")
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class Cancelled(Exception):
    pass


class Replies:
    def __init__(self, channel):
        self.channel = channel
        self.buffer = bytearray()
        self.diagnostic = ""
        self.cleaned = False

    def read(self, deadline, stop=None):
        search_from = 0
        while monotonic() < deadline:
            if stop is not None and stop.is_set():
                raise Cancelled
            newline = self.buffer.find(b"\n", search_from)
            if newline >= 0:
                line = bytes(self.buffer[:newline])
                del self.buffer[:newline + 1]
                search_from = 0
                try:
                    reply = json.loads(line)
                except (ValueError, UnicodeError):
                    self.diagnostic = line.decode("utf-8", errors="replace").strip()[-600:]
                    continue
                if isinstance(reply, dict):
                    if reply.get("phase") == "cleaned":
                        self.cleaned = True
                    return reply
                continue
            search_from = len(self.buffer)
            try:
                data = self.channel.recv(65536)
            except socket.timeout:
                continue
            if not data:
                raise EOFError(self.diagnostic or "板端调参会话已关闭")
            self.buffer.extend(data)
            if len(self.buffer) > MAX_REPLY:
                raise OSError("板端响应超过允许大小")
        raise TimeoutError("等待板端响应超时")


class SshSession:
    def __init__(self, notify, finished):
        self.notify = notify
        self.finished = finished
        self.commands = Queue()
        self.stop = Event()

    def start(self, host, user, password):
        Thread(target=self.run, args=(host, user, password), daemon=True).start()

    def submit(self, operation, message, target=None):
        self.commands.put((operation, message, target))

    def close(self):
        self.stop.set()
        self.commands.put(None)

    def wait_for(self, replies, phase=None):
        deadline = monotonic() + 40
        while True:
            reply = replies.read(deadline, self.stop)
            if "fatal" in reply:
                raise OSError(reply["fatal"])
            if (phase is None and "phase" not in reply) or (phase is not None and reply.get("phase") == phase):
                return reply

    def cleanup(self, channel, replies):
        if replies.cleaned:
            return True
        try:
            channel.shutdown_write()
            deadline = monotonic() + 75
            while not replies.cleaned:
                reply = replies.read(deadline)
                if "fatal" in reply:
                    raise ValueError(reply["fatal"])
        except (OSError, EOFError, paramiko.SSHException):
            return False
        return True

    def run(self, host, user, password):
        channel = None
        deployed = False
        cleaned = True
        error = ""
        with paramiko.SSHClient() as client:
            try:
                connect(client, host, user, password)
                if self.stop.is_set():
                    raise Cancelled
                self.notify("phase", "connected")
                bootstrap = (BOARD_DIR / "bootstrap.py").read_text(encoding="utf-8")
                scripts = {script.name: script.read_text(encoding="utf-8") for script in BOARD_DIR.glob("rkaiq_*.py")}
                transport = client.get_transport()
                transport.set_keepalive(15)
                channel = transport.open_session(timeout=8)
                channel.set_combine_stderr(True)
                channel.settimeout(0.25)
                replies = Replies(channel)
                channel.exec_command("exec python3 -I -B -S -u -c " + shlex.quote(bootstrap))
                self.wait_for(replies, "upload")
                self.notify("phase", "upload")
                deployed = True
                channel.sendall((json.dumps(scripts) + "\n").encode("utf-8"))
                self.wait_for(replies, "start")
                self.notify("phase", "start")
                last_request = monotonic()
                while not self.stop.is_set():
                    try:
                        command = self.commands.get(timeout=1)
                    except Empty:
                        if channel.closed or not transport.is_active():
                            raise EOFError("SSH 会话已断开，请重新连接")
                        if monotonic() - last_request >= 15:
                            channel.sendall(b'{"ping":true}\n')
                            if self.wait_for(replies) != {"pong": True}:
                                raise OSError("板端会话心跳异常")
                            last_request = monotonic()
                        continue
                    if command is None or self.stop.is_set():
                        break
                    operation, message, target = command
                    channel.sendall((json.dumps(message, allow_nan=False) + "\n").encode("utf-8"))
                    reply = self.wait_for(replies)
                    last_request = monotonic()
                    if target is not None and "iq" in reply:
                        try:
                            save_iq(target, reply["iq"])
                            del reply["iq"]
                            reply.update(saved=str(target), sha256=hashlib.sha256(target.read_bytes()).hexdigest())
                        except (OSError, ValueError) as exc:
                            reply = {"error": f"保存失败 · {exc}"}
                    self.notify(operation, reply)
            except Cancelled:
                pass
            except paramiko.AuthenticationException:
                error = "SSH 身份验证失败，请检查用户名与密码"
            except (OSError, EOFError, ValueError, paramiko.SSHException) as exc:
                error = str(exc)
            finally:
                if deployed:
                    try:
                        cleaned = self.cleanup(channel, replies)
                    except ValueError as exc:
                        cleaned = False
                        error = str(exc)
        self.finished(error, cleaned)
