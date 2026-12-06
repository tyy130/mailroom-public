"""A per-user Unix socket: the running app answers `ping`, `login-link` and `quit`, one line each way.

Only this user can connect (directory 0700, socket 0600). It is how the launcher reaches the running app.
"""
from __future__ import annotations

import os
import socket
import socketserver
import threading
from pathlib import Path
from typing import Callable

MAX_LINE = 256


def socket_path() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base) / "mailroom" / "control.sock"
    from .config import Paths
    return Paths.default().state_dir / "control.sock"


def ask(path: Path, command: str, timeout: float = 3) -> str | None:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(path))
            s.sendall(command.encode()[:4096] + b"\n")
            data = b""
            while not data.endswith(b"\n") and len(data) < 8192:
                chunk = s.recv(1024)
                if not chunk:
                    break
                data += chunk
        return data.decode().strip() or None
    except OSError:
        return None


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline(MAX_LINE + 1)
        if len(line) > MAX_LINE:
            self.wfile.write(b"?\n")
            return
        try:
            reply = self.server.handler(line.decode(errors="replace").strip())
        except Exception:  # noqa: BLE001
            reply = "error"
        self.wfile.write((reply or "").encode() + b"\n")


class _Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class ControlServer:
    def __init__(self, path: Path, handler: Callable[[str], str]):
        self.path = Path(path)
        self.handler = handler
        self._srv: _Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.path.parent, 0o700)
        if self.path.exists() or self.path.is_symlink():
            self.path.unlink()          # stale: callers check `ping` before starting
        old = os.umask(0o177)
        try:
            self._srv = _Server(str(self.path), _Handler)
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)
        self._srv.handler = self.handler
        self._thread = threading.Thread(target=self._srv.serve_forever, name="mailroom-control", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
