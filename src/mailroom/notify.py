"""Phone alerts through ntfy. Never raises: an alert failure must not break mail handling."""
from __future__ import annotations

import logging
import shutil
import subprocess
from typing import Callable, Literal

import httpx

log = logging.getLogger("mailroom.notify")
_PRIO = {"low": 2, "default": 3, "high": 4}
MAX_MESSAGE = 300


class Notifier:
    def __init__(self, topic: str | None, action_base: str, base_url: str = "https://ntfy.sh",
                 transport: httpx.BaseTransport | None = None,
                 desktop: Callable[[str, str], None] | None = None):
        self.topic = topic
        self.action_base = (action_base or "").rstrip("/")
        self.desktop = desktop
        self._http = httpx.Client(base_url=base_url, timeout=10, transport=transport)

    def send(self, title: str, message: str, priority: Literal["low", "default", "high"] = "default",
             actions: list[dict] | tuple = ()) -> bool:
        if self.desktop:
            try:
                self.desktop(title[:120], message[:MAX_MESSAGE])
            except Exception:  # noqa: BLE001
                pass
        if not self.topic:
            return False
        payload = {"topic": self.topic, "title": title[:120], "message": message[:MAX_MESSAGE],
                   "priority": _PRIO.get(priority, 3)}
        if actions:
            payload["actions"] = list(actions)
        try:
            r = self._http.post("/", json=payload)
            if r.status_code >= 400:
                log.warning("ntfy returned %s", r.status_code)
                return False
            return True
        except Exception as e:  # noqa: BLE001 - alerts are best effort
            log.warning("ntfy send failed: %s", type(e).__name__)
            return False


def notify_desktop(title: str, body: str) -> None:
    """Desktop notification through notify-send when present. Never raises."""
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.run(["notify-send", "--app-name=Mailroom", title, body], check=False, timeout=5)
    except Exception:  # noqa: BLE001
        pass
