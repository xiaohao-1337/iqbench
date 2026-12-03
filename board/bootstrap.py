"""Load the SSH session's Python sources directly from stdin into memory."""

import importlib.abc
import importlib.util
import json
import re
import shutil
import signal
import socket
import sys


class SessionModules(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, scripts):
        self.sources = {}
        for name, source in scripts.items():
            if not re.fullmatch(r"rkaiq_[a-z_]+\.py", name) or not isinstance(source, str):
                raise ValueError("无效的板端脚本")
            self.sources[name[:-3]] = source

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.sources:
            return importlib.util.spec_from_loader(fullname, self)
        return None

    def exec_module(self, module):
        name = module.__name__
        exec(compile(self.sources[name], f"<ssh:{name}>", "exec"), module.__dict__)


def phase(name):
    print(json.dumps({"phase": name}), flush=True)


def interrupt(*_):
    raise KeyboardInterrupt


def check_tools():
    missing = [name for name in ("media-ctl", "v4l2-ctl") if not shutil.which(name)]
    if missing:
        raise ValueError("板卡缺少可执行工具：" + "、".join(missing)
                         + "。请先在板卡上部署缺失工具，确认 SSH 登录后可通过 PATH 调用，再重新连接调参。")


def serve():
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as lock:
        try:
            lock.bind("\0rkaiq-win-panel")
        except OSError:
            raise OSError("该板卡已有调参会话，请先退出另一客户端") from None
        check_tools()
        phase("upload")
        signal.alarm(75)
        line = sys.stdin.readline()
        signal.alarm(0)
        if line:
            modules = SessionModules(json.loads(line))
            sys.meta_path.insert(0, modules)
            try:
                from rkaiq_bridge import main

                phase("start")
                main()
            finally:
                sys.meta_path.remove(modules)
    phase("cleaned")


if __name__ == "__main__":
    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGALRM):
        signal.signal(sig, interrupt)
    try:
        serve()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, TypeError, AttributeError, ImportError) as error:
        print(json.dumps({"fatal": str(error)}), flush=True)
