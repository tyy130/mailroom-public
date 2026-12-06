"""Polls every mailbox for new mail and hands each cycle's new messages to one triage run.

A mailbox's seen UID advances only after the batch containing its messages is
triaged (or failed twice, with an alert), so a crash never skips mail.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from typing import Callable

from .config import Paths, Rules
from .hostinger import AuthError, HostingerError, RateLimited
from .registry import Registry
from .store import Store
from .triage import Runner

log = logging.getLogger("mailroom.watcher")
BACKOFF_START = 60.0
BACKOFF_MAX = 900.0


class Watcher:
    def __init__(self, registry: Registry, store: Store, runner: Runner, notifier, paths: Paths,
                 interval: float = 120, per_page: int = 10, batch_cap: int = 25,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 rules: Callable[[], Rules] = Rules, scope=None):
        from .mcp_server import TriageScope
        self.rules = rules
        self.scope = scope or TriageScope()
        self.registry = registry
        self.store = store
        self.runner = runner
        self.notifier = notifier
        self.paths = paths
        self.interval = interval
        self.per_page = per_page
        self.batch_cap = batch_cap
        self._sleep = sleep
        self._clock = clock
        self._backoff: dict[str, float] = {}      # domain -> current backoff seconds
        self._until: dict[str, float] = {}        # domain -> clock time it may be polled again
        self.last_poll: float | None = None

    def backoff_seconds(self, domain: str) -> float:
        return self._backoff.get(domain, 0)

    def _hit_rate_limit(self, domain: str, retry_after: float | None) -> None:
        nxt = min(BACKOFF_MAX, self._backoff[domain] * 2) if domain in self._backoff else BACKOFF_START
        nxt = max(nxt, min(BACKOFF_MAX, retry_after or 0))
        self._backoff[domain] = nxt
        self._until[domain] = self._clock() + nxt
        log.warning("rate limited on %s, backing off %ss", domain, int(nxt))

    def poll_once(self) -> list[dict]:
        boxes = self.registry.mailboxes()
        gap = (self.interval * 0.5 / len(boxes)) if boxes else 0
        found: list[dict] = []
        paused = self.registry.paused()
        for i, ref in enumerate(boxes):
            addr = ref.address
            domain = self.registry.domain_of(addr)
            if domain in paused or self._until.get(domain, 0) > self._clock():
                continue
            if i:
                self._sleep(gap)
            try:
                client, rid = self.registry.client_for(addr)
                validity_changed = False
                if hasattr(client, "uidvalidity"):
                    v = client.uidvalidity(rid, "INBOX")
                    old = self.store.get_uidvalidity(addr)
                    if old != v:
                        self.store.set_uidvalidity(addr, v)
                        validity_changed = old is not None
                top = client.list_messages(rid, "INBOX", per_page=self.per_page)
                seen = self.store.get_seen(addr)
                top_uid = max((m.uid for m in top), default=0)
                if validity_changed:   # mailbox rebuilt: old UIDs mean nothing; start fresh, triage nothing
                    log.warning("UIDVALIDITY changed for %s; resetting", addr)
                    self.store.set_seen(addr, top_uid)
                    continue
                if seen is None:
                    self.store.set_seen(addr, top_uid)
                    continue
                if top_uid <= seen:
                    self._backoff.pop(domain, None)
                    continue
                if len([m for m in top if m.uid > seen]) >= self.per_page:
                    msgs = client.search(rid, "INBOX", {"uid": f"{seen + 1}:*"})
                else:
                    msgs = top
                self._backoff.pop(domain, None)
            except RateLimited as e:
                self._hit_rate_limit(domain, e.retry_after)
                continue
            except AuthError:
                self.registry.pause_account(domain, "login rejected")
                paused = self.registry.paused()
                self.notifier.send("Mailroom", f"{domain} rejected the login. Mail for it is paused. "
                                   "Open Mailroom → Accounts to fix it.", "high")
                continue
            except (HostingerError, LookupError) as e:
                log.warning("poll %s failed: %s", addr, e)
                continue
            except Exception as e:  # noqa: BLE001 - one bad mailbox must not stall the rest
                log.warning("poll %s failed unexpectedly: %s", addr, type(e).__name__)
                continue
            for m in sorted((m for m in msgs if m.uid > seen), key=lambda m: m.uid):
                # Only ids: subjects and senders are attacker text and stay out of the prompt.
                found.append({"mailbox": addr, "uid": m.uid})
        self.last_poll = time.time()
        return found

    def _run_group(self, group: list[dict]) -> list[dict]:
        """Run triage on one group, retrying once for what wasn't handled. Returns what's still unhandled."""
        pending = group
        for _attempt in range(2):
            self.scope.set((m["mailbox"], m["uid"]) for m in pending)
            try:
                self.runner.run(pending)
            finally:
                self.scope.clear()
            pending = [m for m in pending if not self.store.is_handled(m["mailbox"], m["uid"])]
            if not pending:
                break
        return pending

    def cycle(self) -> None:
        if (self.paths.state_dir / "paused").exists():
            return
        batch = self.poll_once()[: self.batch_cap]
        if not batch:
            return
        if self.runner is None:   # no AI triage: new mail just shows in the app; agents work on request
            for m in batch:
                self.store.set_seen(m["mailbox"], max(m["uid"], self.store.get_seen(m["mailbox"]) or 0))
            return
        rules = self.rules()
        # Auto-send mailboxes: one message per run, so one sender's email can't pull
        # another message's content into an auto-reply. Draft-only mail is batched.
        singles = [[m] for m in batch if rules.for_mailbox(m["mailbox"]).mode == "auto"]
        rest = [m for m in batch if rules.for_mailbox(m["mailbox"]).mode != "auto"]
        groups = singles + ([rest] if rest else [])
        failed = 0
        for g in groups:
            failed += len(self._run_group(g))
        if failed:
            self.notifier.send("Mailroom", f"triage failed for {failed} message{'s' if failed != 1 else ''}; "
                               "they are still in the inbox, unread", "high")
        top: dict[str, int] = defaultdict(int)
        for m in batch:
            top[m["mailbox"]] = max(top[m["mailbox"]], m["uid"])
        for mailbox, uid in top.items():
            self.store.set_seen(mailbox, uid)

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.cycle()
            except Exception:  # noqa: BLE001 - keep watching
                log.exception("watcher cycle failed")
            stop.wait(self.interval)
