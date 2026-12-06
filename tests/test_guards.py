from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from mailroom.config import AutoRule, MailboxRules
from mailroom.guards import AutoReplyRequest, check_auto_reply, thread_key
from mailroom.hostinger import Address, GuardHeaders, Message

NOW = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)


def allowed_request(**kw) -> AutoReplyRequest:
    rules = MailboxRules(address="support@x.com", mode="auto",
                         auto_rules=[AutoRule("hours", "asks about hours", "any"),
                                     AutoRule("clients", "known client", ["clientco.com", "vip@other.com"])])
    msg = Message(uid=5, folder="INBOX", date="", subject="Hours?", sender=Address("Ann", "ann@b.com"),
                  message_id="<m@b.com>")
    base = AutoReplyRequest(mailbox="support@x.com", rules=rules, rule_name="hours", msg=msg,
                            headers=GuardHeaders(), body="We open at 9.", own_addresses={"support@x.com", "info@y.com"},
                            sends_today_mailbox=0, sends_today_global=0, global_cap=100,
                            last_thread_send=None, now=NOW)
    return replace(base, **kw)


def msg_from(addr):
    return replace(allowed_request().msg, sender=Address("", addr))


def test_allowed_request_has_no_reasons():
    assert check_auto_reply(allowed_request()) == []


@pytest.mark.parametrize("req,code", [
    (lambda: allowed_request(rules=replace(allowed_request().rules, mode="draft")), "mode_not_auto"),
    (lambda: allowed_request(rule_name="made-up"), "unknown_rule"),
    (lambda: allowed_request(rule_name="clients", msg=msg_from("x@nope.com")), "sender_not_allowed"),
    (lambda: allowed_request(headers=GuardHeaders(reply_to="evil@z.com")), "reply_to_mismatch"),
    (lambda: allowed_request(headers=GuardHeaders(list_id="<news.b.com>")), "list_mail"),
    (lambda: allowed_request(headers=GuardHeaders(auto_submitted="auto-replied")), "auto_submitted"),
    (lambda: allowed_request(headers=GuardHeaders(precedence="Bulk")), "bulk_precedence"),
    (lambda: allowed_request(msg=msg_from("No-Reply@b.com")), "robot_sender"),
    (lambda: allowed_request(msg=msg_from("Info@Y.com")), "own_mailbox"),
    (lambda: allowed_request(last_thread_send=NOW - timedelta(hours=1)), "thread_cooldown"),
    (lambda: allowed_request(sends_today_mailbox=10), "mailbox_cap"),
    (lambda: allowed_request(sends_today_global=100), "global_cap"),
    (lambda: allowed_request(body="x" * 4001), "too_long"),
])
def test_each_reason(req, code):
    assert check_auto_reply(req()) == [code]


@pytest.mark.parametrize("addr", ["noreply@b.com", "do-not-reply@b.com", "donotreply@b.com", "mailer-daemon@b.com",
                                  "postmaster@b.com", "bounces+123@b.com", "bounce@b.com", "no-reply.alerts@b.com"])
def test_robot_variants(addr):
    assert check_auto_reply(allowed_request(msg=msg_from(addr))) == ["robot_sender"]


def test_reply_to_equal_from_allowed():
    assert check_auto_reply(allowed_request(headers=GuardHeaders(reply_to="ANN@b.com"))) == []


def test_auto_submitted_no_is_allowed():
    assert check_auto_reply(allowed_request(headers=GuardHeaders(auto_submitted="No"))) == []


def test_sender_domain_and_address_matching():
    assert check_auto_reply(allowed_request(rule_name="clients", msg=msg_from("a@clientco.com"))) == []
    assert check_auto_reply(allowed_request(rule_name="clients", msg=msg_from("a@mail.clientco.com"))) == []
    assert check_auto_reply(allowed_request(rule_name="clients", msg=msg_from("vip@other.com"))) == []
    assert check_auto_reply(allowed_request(rule_name="clients", msg=msg_from("a@other.com"))) == ["sender_not_allowed"]


def test_domain_suffix_not_matched():
    assert check_auto_reply(allowed_request(rule_name="clients", msg=msg_from("a@evilclientco.com"))) == [
        "sender_not_allowed"]


def test_empty_sender_is_refused():
    assert "robot_sender" in check_auto_reply(allowed_request(msg=msg_from("")))


def test_cooldown_boundary():
    assert check_auto_reply(allowed_request(last_thread_send=NOW - timedelta(hours=24))) == []
    assert check_auto_reply(allowed_request(last_thread_send=NOW - timedelta(hours=23, minutes=59))) == [
        "thread_cooldown"]


def test_thread_key_prefers_references_root():
    msg = allowed_request().msg
    assert thread_key("s@x.com", msg, GuardHeaders(references="<root@a> <mid@a>")) == "<root@a>"
    assert thread_key("s@x.com", replace(msg, in_reply_to="<p@a>"), GuardHeaders()) == "<p@a>"
    assert thread_key("s@x.com", msg, GuardHeaders()) == "<m@b.com>"
    assert thread_key("s@x.com", replace(msg, message_id=None), GuardHeaders()) == "s@x.com:5"
