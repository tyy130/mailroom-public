"""The Mailroom core: registry, store, watcher, MCP and action servers, run on background threads.

Used by the desktop app (with tray and UI) and by the headless daemon.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading

import uvicorn

from . import keystore
from .actions import Actions
from .config import Paths
from .logging_setup import setup_logging
from .mcp_server import TriageScope, build_mcp_app
from .notify import Notifier, notify_desktop
from .registry import Registry
from .settings import ACTION_PORT, MCP_PORT, Settings, load_settings, save_settings
from .store import Store
from .triage import ClaudeRunner
from .watcher import Watcher
from .web import build_action_app

log = logging.getLogger("mailroom.core")
PRUNE_EVERY = 6 * 3600


class _Server(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self):  # signals belong to the main thread / app
        yield


class Core:
    def __init__(self, paths: Paths, mcp_port: int = MCP_PORT, action_port: int = ACTION_PORT, home=None,
                 configure_logging: bool = True, desktop_alerts: bool = False, keyring_retry: float = 60):
        from .daemon import RulesLoader  # local import: daemon imports Core
        self.paths = paths
        self.mcp_port, self.action_port = mcp_port, action_port
        self.keyring_retry = keyring_retry
        self.status = "starting"          # starting | keyring_locked | running | stopped
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._servers: list[_Server] = []
        self._extra: list[tuple[object, int]] = []
        paths.ensure()
        self.registry = Registry(paths)
        self.accounts = self.registry.accounts
        self.itok = keystore.local_token(paths, "interactive")
        self.wtok = keystore.local_token(paths, "watcher")
        if configure_logging:
            setup_logging(paths, lambda: [*self.registry.secrets, self.itok, self.wtok])
        self.settings: Settings = load_settings(paths, home=home)
        self.notifier = Notifier(self.settings.ntfy_topic, self.settings.action_base, base_url=self.settings.ntfy_server,
                                 desktop=notify_desktop if desktop_alerts else None)
        self.store = Store(paths.db_file)
        self.rules = RulesLoader(paths.rules_file, on_error=lambda e: self.notifier.send(
            "Mailroom", f"Auto-reply rules have an error; keeping the previous rules: {e}"[:300], "high"))
        self.actions = Actions(self.registry, self.store, self.rules, self.notifier)
        self.scope = TriageScope()
        self.watcher = Watcher(self.registry, self.store, self._runner(self.settings), self.notifier, paths,
                               interval=self.settings.poll_seconds, rules=self.rules, scope=self.scope)

    def _runner(self, s: Settings):
        if s.resolved_engine() != "claude":
            return None
        return ClaudeRunner(f"http://127.0.0.1:{self.mcp_port}/mcp/watcher", self.wtok, self.paths.state_dir / "triage",
                            model=s.triage_model)

    def add_server(self, app, port: int) -> None:
        """Serve another ASGI app (e.g. the UI) on 127.0.0.1:port alongside the core's servers."""
        self._extra.append((app, port))

    # ---- lifecycle ----
    def start(self) -> None:
        apps = [(build_mcp_app(self.actions, self.registry, self.store, self.itok, self.wtok, self.scope), self.mcp_port),
                (build_action_app(self.actions, self.store, self.paths, port=self.action_port), self.action_port)] + self._extra
        # Pin protocol implementations: "auto" picks up whatever httptools/websockets the OS ships
        # (Mint 22's websockets lacks the API uvicorn expects and crashed start-up). No route uses websockets.
        self._servers = [_Server(uvicorn.Config(a, host="127.0.0.1", port=p, log_level="warning",
                                                http="h11", ws="none")) for a, p in apps]

        async def serve():
            await asyncio.gather(*(s.serve() for s in self._servers))

        self._spawn("servers", lambda: asyncio.run(serve()))
        self._spawn("loader", self._load_then_watch)
        self._spawn("pruner", self._prune_loop)

    def _spawn(self, name, fn):
        t = threading.Thread(target=fn, name=f"mailroom-{name}", daemon=True)
        t.start()
        self._threads.append(t)

    def _load_then_watch(self) -> None:
        alerted = False
        while not self._stop.is_set():
            try:
                self.registry.load()
                break
            except keystore.KeyringLocked:
                self.status = "keyring_locked"
                if not alerted:
                    log.warning("keyring locked; waiting")
                    self.notifier.send("Mailroom", "The keyring is locked. Mail watching starts after you unlock it.")
                    alerted = True
                self._stop.wait(self.keyring_retry)
        if self._stop.is_set():
            return
        self.status = "running"
        log.info("loaded %d mailboxes; paused: %s", len(self.registry.mailboxes()), self.registry.paused() or "none")
        self.watcher.run_forever(self._stop)

    def _prune_loop(self) -> None:
        while not self._stop.is_set():
            try:
                log.info("prune: %s", self.store.prune())
            except Exception:  # noqa: BLE001
                log.exception("prune failed")
            self._stop.wait(PRUNE_EVERY)

    def stop(self) -> None:
        self._stop.set()
        for s in self._servers:
            s.should_exit = True
        for t in self._threads:
            t.join(timeout=8)
        for c in list(self.registry._clients.values()):
            Registry._close(c)
        self.status = "stopped"

    # ---- controls used by the UI and tray ----
    def reload_accounts(self) -> None:
        self.registry.load()

    def _paused_flag(self):
        return self.paths.state_dir / "paused"

    def pause_watcher(self) -> None:
        self._paused_flag().touch()

    def resume_watcher(self) -> None:
        self._paused_flag().unlink(missing_ok=True)

    def watcher_paused(self) -> bool:
        return self._paused_flag().exists()

    def apply_settings(self, s: Settings) -> None:
        save_settings(self.paths, s)
        self.settings = s
        self.notifier.topic = s.ntfy_topic
        self.notifier.action_base = (s.action_base or "").rstrip("/")
        self.watcher.interval = s.poll_seconds
        self.watcher.runner = self._runner(s)
