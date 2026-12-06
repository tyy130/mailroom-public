import stat
import threading

from mailroom import control


def test_control_roundtrip_and_permissions(tmp_path):
    path = tmp_path / "run" / "mailroom" / "control.sock"
    srv = control.ControlServer(path, lambda cmd: {"ping": "pong"}.get(cmd, "?"))
    srv.start()
    try:
        assert control.ask(path, "ping") == "pong"
        assert control.ask(path, "nope") == "?"
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    finally:
        srv.stop()
    assert control.ask(path, "ping") is None


def test_stale_socket_removed(tmp_path):
    path = tmp_path / "c.sock"
    import socket
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(path))
    s.close()                         # file left behind, nobody listening
    assert control.ask(path, "ping") is None
    srv = control.ControlServer(path, lambda c: "pong")
    srv.start()
    try:
        assert control.ask(path, "ping") == "pong"
    finally:
        srv.stop()


def test_long_command_ignored(tmp_path):
    path = tmp_path / "c.sock"
    srv = control.ControlServer(path, lambda c: "pong" if c == "ping" else "?")
    srv.start()
    try:
        assert control.ask(path, "x" * 5000) in ("?", None)
        assert control.ask(path, "ping") == "pong"
    finally:
        srv.stop()


def test_socket_path_uses_xdg_runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert control.socket_path() == tmp_path / "mailroom" / "control.sock"
