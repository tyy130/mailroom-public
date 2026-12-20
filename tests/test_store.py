import threading
from datetime import datetime, timedelta, timezone

import pytest

from mailroom.store import Store


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    return Store(tmp_path / "m.db", now=clock)


def draft(store, **kw):
    args = dict(mailbox="s@x.com", folder="INBOX", uid=1, to="a@b.com", subject="Re: hi", body="ok",
                reason="r", source="watcher")
    args.update(kw)
    return store.add_draft(**args)


def test_seen_roundtrip(store):
    assert store.get_seen("s@x.com") is None
    store.set_seen("s@x.com", 7)
    store.set_seen("s@x.com", 9)
    assert store.get_seen("s@x.com") == 9


def test_queued_watcher_draft_is_terminal_as_soon_as_it_is_saved(store):
    store.enqueue_triage([{"mailbox": "s@x.com", "uid": 1}])
    assert store.triage_status()["pending"] == 1
    d = draft(store)
    assert store.get_draft(d.id).body == "ok"
    assert store.is_handled("s@x.com", 1)
    assert store.triage_status()["pending"] == 0


def test_queued_auto_send_is_not_retried_after_creating_send_record(store):
    store.enqueue_triage([{"mailbox": "s@x.com", "uid": 1}])
    store.record_send("s@x.com", "a@b.com", "reply", "t1", rule="hours", endpoint="watcher", triage_uid=1)
    assert store.is_handled("s@x.com", 1)
    assert store.triage_status()["pending"] == 0


def test_claim_draft_once(store):
    d = draft(store)
    assert store.claim_draft(d.id, d.nonce, "sent").status == "sent"
    assert store.claim_draft(d.id, d.nonce, "sent") is None
    assert store.claim_draft(d.id, d.nonce, "ignored") is None


def test_claim_draft_wrong_nonce_or_expired(store, clock):
    d = draft(store)
    assert store.claim_draft(d.id, "wrong", "sent") is None
    clock.advance(hours=73)
    assert store.claim_draft(d.id, d.nonce, "sent") is None


def test_concurrent_claim_single_winner(store):
    d = draft(store)
    wins = []

    def go():
        if store.claim_draft(d.id, d.nonce, "sent"):
            wins.append(1)

    ts = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(wins) == 1


def test_update_draft_body_only_pending(store):
    d = draft(store)
    store.update_draft_body(d.id, "new")
    assert store.get_draft(d.id).body == "new"
    store.claim_draft(d.id, d.nonce, "sent")
    with pytest.raises(ValueError):
        store.update_draft_body(d.id, "late")


def test_auto_sends_today_counts_only_auto_rules(store, clock):
    store.record_send("s@x.com", "a@b.com", "s", "t1", rule="hours", endpoint="watcher")
    store.record_send("s@x.com", "a@b.com", "s", "t2", rule=None, endpoint="interactive")
    store.record_send("o@x.com", "a@b.com", "s", "t3", rule="hours", endpoint="watcher")
    assert store.auto_sends_today("s@x.com") == 1
    assert store.auto_sends_today(None) == 2
    clock.advance(days=1)
    assert store.auto_sends_today(None) == 0


def test_last_auto_send_to_thread(store, clock):
    assert store.last_auto_send_to_thread("t1") is None
    store.record_send("s@x.com", "a@b.com", "s", "t1", rule="hours", endpoint="watcher")
    assert store.last_auto_send_to_thread("t1") == clock.t


def test_prune_bounds(store, clock):
    old_pending = draft(store)
    old_sent = draft(store)
    store.claim_draft(old_sent.id, old_sent.nonce, "sent")
    store.record_send("s@x.com", "a@b.com", "s", "t", rule="r", endpoint="watcher")
    clock.advance(days=31)
    for i in range(2100):
        d = draft(store, uid=i)
        store.claim_draft(d.id, d.nonce, "ignored")
    clock.advance(days=60)  # sends now 91 days old; the 2100 are 60 days resolved
    counts = store.prune()
    assert store.get_draft(old_pending.id) is None or store.get_draft(old_pending.id).status != "pending"
    assert store.get_draft(old_sent.id) is None
    assert store.count_drafts() <= 2000
    assert counts["sends_deleted"] == 1


def test_prune_expires_pending_after_7_days(store, clock):
    d = draft(store)
    clock.advance(days=8)
    store.prune()
    assert store.get_draft(d.id).status == "ignored"


def test_prune_caps_recent_resolved_at_2000(store):
    for i in range(2100):
        d = draft(store, uid=i)
        store.claim_draft(d.id, d.nonce, "ignored")
    keep = draft(store, uid=9999)
    store.prune()
    assert store.count_drafts() == 2000
    assert store.get_draft(keep.id).status == "pending"
