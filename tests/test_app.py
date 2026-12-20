import threading

from mailroom import app, control


class FakeCore:
    def __init__(self):
        self.started = self.stopped = False
        self.servers = []
        self.paused = False
        self.ui_port = 8736

    def add_server(self, a, port):
        self.servers.append(port)

    def start(self, ui_factory=None):
        if ui_factory:
            self.add_server(ui_factory(self.ui_port), self.ui_port)
        self.started = True

    def stop(self):
        self.stopped = True

    def watcher_paused(self):
        return self.paused

    def pause_watcher(self):
        self.paused = True

    def resume_watcher(self):
        self.paused = False


def test_second_launch_opens_link_instead_of_starting(tmp_path, monkeypatch):
    sock = tmp_path / "c.sock"
    opened, notes = [], []
    srv = control.ControlServer(sock, lambda c: {"ping": "pong", "login-link": "http://127.0.0.1:8736/login/abc"}[c])
    srv.start()
    try:
        made = []
        rc = app.main(["open"], sock=sock, core_factory=lambda: made.append(1),
                      open_browser=lambda u: opened.append(u) or True, notify=lambda t, m: notes.append(m))
        assert rc == 0 and made == [] and opened == ["http://127.0.0.1:8736/login/abc"]
    finally:
        srv.stop()


def test_open_never_prints_link_even_if_browser_fails(tmp_path, capsys):
    sock = tmp_path / "c.sock"
    notes = []
    srv = control.ControlServer(sock, lambda c: {"ping": "pong", "login-link": "http://127.0.0.1:8736/login/SECRET"}[c])
    srv.start()
    try:
        app.main(["open"], sock=sock, open_browser=lambda u: False, notify=lambda t, m: notes.append(m))
    finally:
        srv.stop()
    out = capsys.readouterr()
    assert "SECRET" not in out.out + out.err and notes and "SECRET" not in notes[0]


def test_first_launch_starts_core_ui_and_opens_browser(tmp_path):
    sock = tmp_path / "c.sock"
    core, opened = FakeCore(), []
    done = threading.Event()

    def tray(menu):
        assert control.ask(sock, "ping") == "pong"
        link = control.ask(sock, "login-link")
        assert link.startswith("http://127.0.0.1:8736/login/")
        menu.toggle_pause()
        assert core.paused
        menu.quit()
        done.set()

    rc = app.main([], sock=sock, core_factory=lambda: core, tray=tray, open_browser=lambda u: opened.append(u) or True)
    assert rc == 0 and done.is_set() and core.started and core.stopped
    assert 8736 in core.servers and len(opened) == 1
    assert control.ask(sock, "ping") is None


def test_background_does_not_open_browser(tmp_path):
    sock = tmp_path / "c.sock"
    core, opened = FakeCore(), []
    rc = app.main(["--background"], sock=sock, core_factory=lambda: core, tray=lambda m: m.quit(),
                  open_browser=lambda u: opened.append(u) or True)
    assert rc == 0 and opened == []


def test_quit_command_stops_running_app(tmp_path):
    sock = tmp_path / "c.sock"
    core = FakeCore()
    ready = threading.Event()

    def tray(menu):
        ready.set()
        menu.wait()          # blocks until quit arrives over the socket

    t = threading.Thread(target=app.main, args=(["--background"],),
                         kwargs=dict(sock=sock, core_factory=lambda: core, tray=tray, open_browser=lambda u: True))
    t.start()
    assert ready.wait(5)
    assert app.main(["quit"], sock=sock) == 0
    t.join(5)
    assert not t.is_alive() and core.stopped
