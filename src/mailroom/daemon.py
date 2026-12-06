"""mailroomd: MCP on 127.0.0.1:8737, phone actions on 127.0.0.1:8738, and the watcher."""
from __future__ import annotations

import logging
import signal
import threading
import time
from pathlib import Path
from typing import Callable


from . import keystore
from .config import ConfigError, Paths, Rules, load_rules

log = logging.getLogger("mailroom.daemon")
PRUNE_EVERY = 6 * 3600


def wait_for_registry(registry, alert: Callable[[], None], sleep: Callable[[float], None] = time.sleep) -> None:
    alerted = False
    while True:
        try:
            registry.load()
            return
        except keystore.KeyringLocked:
            if not alerted:
                alert()
                alerted = True
            sleep(60)


class RulesLoader:
    """Reloads rules.yaml when it changes; a broken edit keeps the last good rules and alerts once."""

    def __init__(self, path: Path, on_error: Callable[[str], None]):
        self.path = path
        self.on_error = on_error
        self._mtime: float | None = None
        self._rules = Rules()
        self._bad_mtime: float | None = None

    def __call__(self) -> Rules:
        mtime = self.path.stat().st_mtime if self.path.exists() else None
        if mtime != self._mtime and mtime != self._bad_mtime:
            try:
                self._rules = load_rules(self.path)
                self._mtime = mtime
            except ConfigError as e:
                self._bad_mtime = mtime
                self.on_error(str(e))
        return self._rules


def main() -> None:
    """Headless mode (systemd/Docker): the core without tray or UI."""
    from .core import Core
    core = Core(Paths.default())
    core.start()
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    log.info("stopping")
    core.stop()


if __name__ == "__main__":
    main()
