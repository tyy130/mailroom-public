"""Poll mail, persist new message IDs, and retry unfinished triage with backoff."""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from .config import Paths, Rules
from .hostinger import AuthError, HostingerError, RateLimited
from .registry import Registry
from .store import Store
from .triage import FAILURE_HELP, PROVIDER_FAILURES, Runner

log = logging.getLogger("mailroom.watcher")
BACKOFF_START = 60.0
BACKOFF_MAX = 900.0
TRIAGE_DELAY = {"network": 60, "rate_limit": 900, "auth": 900, "missing_cli": 900,
                "timeout": 120, "incomplete": 60, "provider": 300}


class Watcher:
    def __init__(self, registry: Registry, store: Store, runner: Runner, notifier, paths: Paths,
                 interval: float = 120, per_page: int = 10, batch_cap: int = 25,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 rules: Callable[[], Rules] = Rules, scope=None, wall_clock: Callable[[], float] = time.time):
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
        self._wall_clock = wall_clock
        self._wake = threading.Event()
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
            addr = ref.address.lower()
            domain = self.registry.domain_of(addr)
            if domain in paused or self._until.get(domain, 0) > self._clock():
                continue
            if i:
                self._sleep(gap)
            try:
                client, rid = self.registry.client_for(addr)
                validity_changed = False
                v = None
                if hasattr(client, "uidvalidity"):
                    v = client.uidvalidity(rid, "INBOX")
                    old = self.store.get_uidvalidity(addr)
                    if old != v:
                        validity_changed = old is not None
                top = client.list_messages(rid, "INBOX", per_page=self.per_page)
                seen = self.store.get_seen(addr)
                top_uid = max((m.uid for m in top), default=0)
                if validity_changed:   # mailbox rebuilt: old UIDs mean nothing; start fresh, triage nothing
                    log.warning("UIDVALIDITY changed for %s; resetting", addr)
                    self.store.reset_mailbox_tracking(addr, v, top_uid)
                    continue
                if v is not None and old != v:
                    self.store.set_uidvalidity(addr, v)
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

    def _attempt(self, group: list[dict]) -> tuple[list[dict], str | None]:
        self.scope.set((m["mailbox"], m["uid"]) for m in group)
        try:
            self.runner.run([{"mailbox": m["mailbox"], "uid": m["uid"]} for m in group])
            failure = getattr(self.runner, "last_failure", None)
        except Exception as e:  # a failed runner must leave the IDs available for retry
            log.warning("triage runner failed: %s", type(e).__name__)
            failure = "provider"
        finally:
            self.scope.clear()
        pending = [m for m in group if not self.store.is_handled(m["mailbox"], m["uid"])]
        return pending, (failure or "incomplete") if pending else None

    def _run_group(self, group: list[dict]) -> tuple[list[dict], str | None]:
        pending, reason = self._attempt(group)
        if not pending or reason in PROVIDER_FAILURES:
            return pending, reason
        # A partial batch or timeout is more likely to succeed in smaller pieces.
        failed = []
        for start in range(0, len(pending), 5):
            missed, reason = self._attempt(pending[start:start + 5])
            failed.extend(missed)
            if reason in PROVIDER_FAILURES:
                return failed + pending[start + 5:], reason
        return failed, reason or ("incomplete" if failed else None)

    def cycle(self) -> None:
        if (self.paths.state_dir / "paused").exists():
            return
        batch = self.poll_once()[: self.batch_cap]
        if self.runner is None:   # no AI triage: new mail just shows in the app; agents work on request
            for m in batch:
                self.store.set_seen(m["mailbox"], max(m["uid"], self.store.get_seen(m["mailbox"]) or 0))
            return
        self.store.enqueue_triage(batch)
        if self.store.triage_provider_backoff(PROVIDER_FAILURES) > self._wall_clock():
            return
        paused = self.registry.paused()
        available = [m.address.lower() for m in self.registry.mailboxes()
                     if self.registry.domain_of(m.address) not in paused]
        batch = self.store.due_triage(available, self._wall_clock(), self.batch_cap)
        if not batch:
            return
        rules = self.rules()
        # Auto-send mailboxes: one message per run, so one sender's email can't pull
        # another message's content into an auto-reply. Draft-only mail is batched.
        singles = [[m] for m in batch if rules.for_mailbox(m["mailbox"]).mode == "auto"]
        rest = [m for m in batch if rules.for_mailbox(m["mailbox"]).mode != "auto"]
        groups = singles + ([rest] if rest else [])
        for g in groups:
            pending, reason = self._run_group(g)
            if pending:
                reason = reason or "incomplete"
                delay = min(3600, TRIAGE_DELAY[reason] * 2 ** min(max(m["attempts"] for m in pending), 6))
                retry_at = self._wall_clock() + delay
                if reason == "rate_limit":
                    retry_at = max(retry_at, getattr(self.runner, "retry_at", None) or 0)
                self.store.defer_triage(pending, reason, retry_at)
                if self.store.claim_triage_alert(urgent=reason in {"auth", "missing_cli"}):
                    count = self.store.triage_status()["pending"]
                    self.notifier.send("Mailroom", f"Triage waiting to retry ({count} {'message' if count == 1 else 'messages'}). {FAILURE_HELP[reason]} "
                                       "Open Mailroom → Overview to see the queue and retry now.", "high")
                if reason in PROVIDER_FAILURES:
                    break

    def retry_now(self) -> None:
        self.store.retry_triage_now()
        self.wake()

    def wake(self) -> None:
        self._wake.set()

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self._wake.clear()
            if stop.is_set():
                break
            try:
                self.cycle()
            except Exception:  # noqa: BLE001 - keep watching
                log.exception("watcher cycle failed")
            if not stop.is_set():
                self._wake.wait(self.interval)
