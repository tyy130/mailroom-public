"""mailroom-app: the desktop app. Starts the core, the UI and the tray, or talks to the copy already running.

    mailroom-app                 open Mailroom (start it if needed)
    mailroom-app --background    start without opening the browser (login autostart)
    mailroom-app quit            stop the running copy

The login link is only ever handed to the browser. It is never printed: an AI agent running this
command through a shell must not end up holding a working session link.
"""
from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
import webbrowser
from pathlib import Path
from typing import Callable

from . import control
from .notify import notify_desktop

log = logging.getLogger("mailroom.app")


def _open_browser(url: str) -> bool:
    try:
        return bool(webbrowser.open(url, new=2))
    except Exception:  # noqa: BLE001
        return False


class Menu:
    """What the tray can do. The tray calls these; `wait()` blocks until quit (used when there is no tray)."""

    def __init__(self, core, on_open: Callable[[], None]):
        self.core = core
        self._on_open = on_open
        self._quit = threading.Event()
        self.on_quit: Callable[[], None] | None = None

    def open(self) -> None:
        self._on_open()

    def paused(self) -> bool:
        return self.core.watcher_paused()

    def toggle_pause(self) -> None:
        (self.core.resume_watcher if self.core.watcher_paused() else self.core.pause_watcher)()

    def quit(self) -> None:
        self._quit.set()
        if self.on_quit:
            self.on_quit()

    def wait(self) -> None:
        self._quit.wait()

    @property
    def quitting(self) -> bool:
        return self._quit.is_set()


def _default_core():
    from .config import Paths
    from .core import Core
    return Core(Paths.default(), desktop_alerts=True)


def _default_tray(menu: Menu) -> None:
    from .tray_linux import run
    run(menu)


def main(argv: list[str] | None = None, *, sock: Path | None = None, core_factory=None, tray=None,
         open_browser: Callable[[str], bool] = _open_browser,
         notify: Callable[[str, str], None] = notify_desktop) -> int:
    p = argparse.ArgumentParser(prog="mailroom-app")
    p.add_argument("command", nargs="?", default="open", choices=["open", "quit"])
    p.add_argument("--background", action="store_true", help="start without opening the browser")
    args = p.parse_args(argv)
    sock = sock or control.socket_path()

    if control.ask(sock, "ping") == "pong":
        if args.command == "quit":
            control.ask(sock, "quit")
            return 0
        if not args.background:
            link = control.ask(sock, "login-link")
            if not link or not open_browser(link):
                notify("Mailroom", "Couldn't open your browser. Open Mailroom from your app menu to try again.")
        return 0
    if args.command == "quit":
        return 0

    from .ui.app import build_ui_app
    from .ui.auth import LoginLinks, Sessions

    core = (core_factory or _default_core)()
    links, sessions = LoginLinks(), Sessions()

    try:
        core.start(ui_factory=lambda port: build_ui_app(core, links, sessions, port=port))
    except (OSError, RuntimeError) as e:
        log.warning("Mailroom startup failed: %s", e)
        notify("Mailroom", str(e))
        return 1

    def login_url() -> str:
        return f"http://127.0.0.1:{core.ui_port}/login/{links.new()}"

    def open_ui() -> None:
        if not open_browser(login_url()):
            notify("Mailroom", "Couldn't open your browser. Open Mailroom from your app menu to try again.")

    menu = Menu(core, open_ui)

    def handle(cmd: str) -> str:
        if cmd == "ping":
            return "pong"
        if cmd == "login-link":
            return login_url()
        if cmd == "quit":
            threading.Thread(target=menu.quit, daemon=True).start()
            return "bye"
        return "?"

    srv = control.ControlServer(sock, handle)
    try:
        srv.start()
    except OSError as e:
        core.stop()
        notify("Mailroom", f"Could not start the desktop control socket: {e}")
        return 1
    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: menu.quit())
    if not args.background:
        open_ui()
    try:
        (tray or _default_tray)(menu)
        menu.wait()
    finally:
        srv.stop()
        core.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
