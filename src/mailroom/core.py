"""The Mailroom core: registry, store, watcher, MCP and action servers, run on background threads.

Used by the desktop app (with tray and UI) and by the headless daemon.
"""
from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import logging
import socket
import threading
import time

import uvicorn

from . import keystore
from .actions import Actions
from .config import Paths
from .logging_setup import setup_logging
from .mcp_server import TriageScope, build_mcp_app
from .notify import Notifier, notify_desktop
from .registry import Registry
from .settings import UI_PORT, Settings, load_settings, save_settings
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


def _bind_ports(ports: list[int]) -> list[socket.socket]:
    """Reserve the whole set before serving any of the apps."""
    sockets = []
    try:
        for port in ports:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sockets.append(sock)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
            sock.listen(2048)
        return sockets
    except OSError:
        for sock in sockets:
            sock.close()
        raise


class Core:
    def __init__(self, paths: Paths, mcp_port: int | None = None, action_port: int | None = None, home=None,
                 configure_logging: bool = True, desktop_alerts: bool = False, keyring_retry: float = 60):
        from .daemon import RulesLoader  # local import: daemon imports Core
        self.paths = paths
        self._fixed_ports = mcp_port is not None or action_port is not None
        self.keyring_retry = keyring_retry
        self.status = "starting"          # starting | keyring_locked | running | stopped
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._servers: list[_Server] = []
        self._extra: list[tuple[object, int]] = []
        self._sockets: list[socket.socket] = []
        self._lock_file = None
        paths.ensure()
        self.registry = Registry(paths)
        self.accounts = self.registry.accounts
        self.itok = keystore.local_token(paths, "interactive")
        self.wtok = keystore.local_token(paths, "watcher")
        self.atok = keystore.local_token(paths, "action")
        if configure_logging:
            setup_logging(paths, lambda: [*self.registry.secrets, self.itok, self.wtok, self.atok])
        self.settings: Settings = load_settings(paths, home=home)
        self.ui_port = self.settings.port_base
        self.mcp_port = mcp_port if mcp_port is not None else self.ui_port + 1
        self.action_port = action_port if action_port is not None else self.ui_port + 2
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
    def _reserve_listeners(self, desktop: bool) -> None:
        preferred = self.settings.port_base
        candidates = [preferred] if self._fixed_ports else list(dict.fromkeys(
            [preferred, *range(preferred + 3, min(preferred + 300, 65534), 3),
             *range(UI_PORT, UI_PORT + 300, 3)]))
        for base in candidates:
            if not self._fixed_ports:
                self.ui_port, self.mcp_port, self.action_port = base, base + 1, base + 2
            ports = [self.mcp_port, self.action_port]
            if desktop:
                ports.append(self.ui_port)
            ports.extend(port for _, port in self._extra)
            try:
                self._sockets = _bind_ports(ports)
            except OSError as e:
                if self._fixed_ports or e.errno != errno.EADDRINUSE:
                    raise
                continue
            if base != preferred:
                # Preserve the selected ports across restarts and let the CLI find this instance.
                self.apply_settings(self.settings.with_(port_base=base))
                log.info("Default local ports occupied; using %d–%d", base, base + 2)
            return
        raise RuntimeError("No available Mailroom port block. Quit another local server and try again.")

    def start(self, ui_factory=None) -> None:
        # Prevent duplicate watchers on the same account even if free ports exist.
        lock = (self.paths.state_dir / "core.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            lock.close()
            raise RuntimeError("Mailroom is already running for this account.") from None
        self._lock_file = lock
        try:
            self._start_servers(ui_factory)
        except Exception:
            self.stop()
            raise

    def _start_servers(self, ui_factory) -> None:
        self._reserve_listeners(ui_factory is not None)
        apps = [(build_mcp_app(self.actions, self.registry, self.store, self.itok, self.wtok, self.scope), self.mcp_port),
                (build_action_app(self.actions, self.store, self.paths, port=self.action_port, status_token=self.atok), self.action_port)]
        if ui_factory is not None:
            apps.append((ui_factory(self.ui_port), self.ui_port))
        apps.extend(self._extra)
        # Pin protocol implementations: "auto" picks up whatever httptools/websockets the OS ships
        # (Mint 22's websockets lacks the API uvicorn expects and crashed start-up). No route uses websockets.
        self._servers = [_Server(uvicorn.Config(a, host="127.0.0.1", port=p, log_level="warning",
                                                http="h11", ws="none")) for a, p in apps]

        async def serve():
            await asyncio.gather(*(s.serve(sockets=[sock]) for s, sock in zip(self._servers, self._sockets)))

        thread = self._spawn("servers", lambda: asyncio.run(serve()))
        deadline = time.monotonic() + 10
        while thread.is_alive() and not all(s.started for s in self._servers) and time.monotonic() < deadline:
            time.sleep(0.05)
        if not all(s.started for s in self._servers):
            raise RuntimeError("Mailroom could not start its local servers. Check the Mailroom log and try again.")
        self._spawn("loader", self._load_then_watch)
        self._spawn("pruner", self._prune_loop)

    def _spawn(self, name, fn):
        t = threading.Thread(target=fn, name=f"mailroom-{name}", daemon=True)
        t.start()
        self._threads.append(t)
        return t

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
        self.watcher.wake()
        for s in self._servers:
            s.should_exit = True
        for t in self._threads:
            t.join(timeout=8)
        for sock in self._sockets:
            sock.close()
        for c in list(self.registry._clients.values()):
            Registry._close(c)
        if self._lock_file is not None:
            self._lock_file.close()
            self._lock_file = None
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
        self.watcher.wake()

    def watcher_paused(self) -> bool:
        return self._paused_flag().exists()

    def retry_triage(self) -> None:
        self.watcher.retry_now()

    @property
    def phone_status_url(self) -> str:
        base = self.notifier.action_base
        return f"{base}/?key={self.atok}" if base else ""

    def apply_settings(self, s: Settings) -> None:
        save_settings(self.paths, s)
        self.settings = s
        self.notifier.topic = s.ntfy_topic
        self.notifier.action_base = (s.action_base or "").rstrip("/")
        self.watcher.interval = s.poll_seconds
        self.watcher.runner = self._runner(s)
