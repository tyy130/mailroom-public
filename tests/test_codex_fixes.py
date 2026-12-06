"""Tests for the Codex cross-model review findings. Each one failed before its fix."""
import asyncio
import threading
import time

import httpx
import pytest

from mailroom.guards import check_auto_reply
from mailroom.hostinger import GuardHeaders, HostingerClient, HostingerError
from mailroom.mcp_server import build_servers
from tests.test_guards import allowed_request
from tests.test_review_fixes import env  # noqa: F401  (fixture)


def test_concurrent_auto_replies_send_once(env):
    actions, reg, store, client, *_ = env
    client.add("AC1", 1)
    real_send = client.send

    def slow_send(*a, **k):
        time.sleep(0.05)
        real_send(*a, **k)
    client.send = slow_send
    results = []
    ts = [threading.Thread(target=lambda: results.append(
        actions.auto_reply("support@x.com", "INBOX", 1, "x", "hours"))) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(client.sent) == 1 and sorted(results) == ["drafted"] * 4 + ["sent"]


def test_mailbox_casing_shares_one_cap(env):
    actions, reg, store, client, *_ = env
    client.add("AC1", 1, sender="a@b.com")
    client.add("AC1", 2, sender="c@d.com")
    actions.auto_reply("support@x.com", "INBOX", 1, "x", "hours")
    assert store.auto_sends_today("support@x.com") == 1
    actions.auto_reply("SUPPORT@X.com", "INBOX", 2, "x", "hours")
    assert store.auto_sends_today("support@x.com") == 2


def test_auto_reply_timeout_still_counts(env):
    actions, reg, store, client, scope, notifier, _ = env
    client.add("AC1", 1)

    def timeout(*a, **k):
        raise HostingerError("network error: ReadTimeout", "ERR_NETWORK")
    client.send = timeout
    assert actions.auto_reply("support@x.com", "INBOX", 1, "x", "hours") == "unknown"
    assert store.auto_sends_today("support@x.com") == 1
    assert "check the Sent folder" in notifier.sent[-1]["message"]


def test_auto_reply_clear_rejection_not_counted(env):
    actions, reg, store, client, *_ = env
    client.add("AC1", 1)

    def rejected(*a, **k):
        raise HostingerError("Hostinger API 422", "ERR_VALIDATION", 422)
    client.send = rejected
    assert actions.auto_reply("support@x.com", "INBOX", 1, "x", "hours") == "drafted"
    assert store.auto_sends_today("support@x.com") == 0


def test_second_terminal_call_for_handled_message_is_refused(env):
    actions, reg, store, client, scope, *_ = env
    client.add("AC2", 1)
    _, watcher = build_servers(actions, reg, store, scope)
    scope.set([("info@x.com", 1)])
    asyncio.run(watcher.call_tool("propose_draft", {"mailbox": "info@x.com", "uid": 1, "body": "a"}))
    r = asyncio.run(watcher.call_tool("propose_draft", {"mailbox": "info@x.com", "uid": 1, "body": "b"}))
    assert "already handled" in str(r.content)
    assert len(store.list_drafts()) == 1


@pytest.mark.parametrize("value", ["mx.h.com; spf=pass; dmarc=fail (p=none) header.from=b.com",
                                   "mx.h.com; spf=fail smtp.mailfrom=b.com"])
def test_failed_sender_authentication_blocks_auto_reply(value):
    src = f"From: Ann <ann@b.com>\r\nAuthentication-Results: {value}\r\n\r\nx".encode()
    c = HostingerClient("T", transport=httpx.MockTransport(lambda r: httpx.Response(200, content=src)))
    h = c.get_guard_headers("AC1", "INBOX", 1)
    assert "auth_failed" in check_auto_reply(allowed_request(headers=h))


def test_passing_authentication_allowed():
    h = GuardHeaders(auth_results="mx.h.com; spf=pass; dkim=pass; dmarc=pass")
    assert check_auto_reply(allowed_request(headers=h)) == []
