"""One-time login links (handed out by the app) and browser sessions with CSRF tokens."""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import OrderedDict
from typing import Callable


class LoginLinks:
    def __init__(self, ttl: float = 120, cap: int = 10, now: Callable[[], float] = time.monotonic):
        self.ttl, self.cap, self.now = ttl, cap, now
        self._lock = threading.Lock()
        self._links: OrderedDict[str, float] = OrderedDict()

    def new(self) -> str:
        tok = secrets.token_urlsafe(32)
        with self._lock:
            self._links[tok] = self.now()
            while len(self._links) > self.cap:
                self._links.popitem(last=False)
        return tok

    def redeem(self, token: str) -> bool:
        with self._lock:
            match = next((t for t in self._links if hmac.compare_digest(t.encode(), token.encode())), None)
            if match is None:
                return False
            created = self._links.pop(match)
        return self.now() - created <= self.ttl


class Sessions:
    def __init__(self, ttl: float = 12 * 3600, cap: int = 20, now: Callable[[], float] = time.monotonic):
        self.ttl, self.cap, self.now = ttl, cap, now
        self._lock = threading.Lock()
        self._s: OrderedDict[str, tuple[str, float]] = OrderedDict()

    def create(self) -> tuple[str, str]:
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with self._lock:
            self._s[sid] = (csrf, self.now())
            while len(self._s) > self.cap:
                self._s.popitem(last=False)
        return sid, csrf

    def check(self, sid: str | None) -> str | None:
        if not sid:
            return None
        with self._lock:
            entry = self._s.get(sid)
            if not entry:
                return None
            if self.now() - entry[1] > self.ttl:
                self._s.pop(sid, None)
                return None
            return entry[0]

    def drop(self, sid: str) -> None:
        with self._lock:
            self._s.pop(sid, None)
