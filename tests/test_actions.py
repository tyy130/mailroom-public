import keyring
import pytest

from mailroom.actions import Actions
from mailroom.config import AutoRule, MailboxRules, Paths, Rules
from mailroom.hostinger import AuthError, GuardHeaders
from mailroom.registry import Registry
from mailroom.store import Store
from tests.fakes import FakeClient, FakeNotifier
from tests.test_keystore import MemKeyring
from mailroom import keystore


@pytest.fixture
def env(tmp_path):
    keyring.set_keyring(MemKeyring())
    paths = Paths.at(tmp_path)
    keystore.store_token(paths, "x.com", "T-x")
    client = FakeClient(boxes=(("AC1", "support@x.com"), ("AC2", "info@x.com")))
    reg = Registry(paths, client_factory=lambda tok: client)
    reg.load()
    rules = Rules(mailboxes={"support@x.com": MailboxRules(
        "support@x.com", mode="auto", auto_rules=[AutoRule("hours", "hours", "any")])})
    store = Store(tmp_path / "m.db")
    notifier = FakeNotifier()
    return Actions(reg, store, lambda: rules, notifier), client, store, notifier


def test_auto_reply_allowed_sends_only_to_sender_with_inreplyto(env):
    actions, client, store, notifier = env
    client.add("AC1", 5, sender="ann@b.com", subject="Hours?")
    assert actions.auto_reply("support@x.com", "INBOX", 5, "9 to 5", "hours") == "sent"
    s = client.sent[0]
    assert s["to"] == ["ann@b.com"] and not s["cc"] and not s["bcc"]
    assert s["in_reply_to"] == ("INBOX", 5)
    assert s["subject"] == "Re: Hours?"
    assert store.auto_sends_today("support@x.com") == 1
    assert notifier.sent[-1]["priority"] == "low"


def test_auto_reply_refused_becomes_draft_with_reasons(env):
    actions, client, store, notifier = env
    client.add("AC1", 6, headers=GuardHeaders(list_id="<l.b.com>"))
    assert actions.auto_reply("support@x.com", "INBOX", 6, "hi", "hours") == "drafted"
    assert client.sent == []
    [d] = store.list_drafts()
    assert "list_mail" in d.reason


def test_auto_reply_second_in_same_thread_is_drafted(env):
    actions, client, store, _ = env
    client.add("AC1", 5)
    assert actions.auto_reply("support@x.com", "INBOX", 5, "a", "hours") == "sent"
    assert actions.auto_reply("support@x.com", "INBOX", 5, "b", "hours") == "drafted"
    assert len(client.sent) == 1


def test_draft_mailbox_never_auto_sends(env):
    actions, client, _, _ = env
    client.add("AC2", 1)
    assert actions.auto_reply("info@x.com", "INBOX", 1, "a", "hours") == "drafted"
    assert client.sent == []


def test_approve_twice_sends_once(env):
    actions, client, store, notifier = env
    client.add("AC1", 7, subject="Re: Question")
    d = actions.propose_draft("support@x.com", "INBOX", 7, "answer", "needs ok")
    assert actions.approve(d.id, d.nonce) == "sent"
    assert actions.approve(d.id, d.nonce) == "already handled"
    assert len(client.sent) == 1
    assert client.sent[0]["subject"] == "Re: Question"
    assert client.sent[0]["text"] == "answer"


def test_approve_unexpected_failure_is_unknown_not_rearmed(env):
    actions, client, store, _ = env
    client.add("AC1", 7)
    d = actions.propose_draft("support@x.com", "INBOX", 7, "answer", "r")

    def boom(*a, **k):
        raise RuntimeError("network")
    client.send = boom
    assert actions.approve(d.id, d.nonce) == "send status unknown, check the Sent folder"
    assert store.get_draft(d.id).status == "unknown"


def test_ignore(env):
    actions, client, store, _ = env
    client.add("AC1", 7)
    d = actions.propose_draft("support@x.com", "INBOX", 7, "answer", "r")
    assert actions.ignore(d.id, d.nonce) == "ignored"
    assert actions.approve(d.id, d.nonce) == "already handled"


def test_draft_alert_has_no_body_and_has_buttons(env):
    actions, client, _, notifier = env
    client.add("AC1", 8, subject="Invoice")
    d = actions.propose_draft("support@x.com", "INBOX", 8, "SECRET-DRAFT-TEXT", "r", summary="asks for invoice")
    n = notifier.sent[-1]
    assert "SECRET-DRAFT-TEXT" not in str(n)
    assert "Invoice" in n["message"] and "asks for invoice" in n["message"]
    labels = [a["label"] for a in n["actions"]]
    assert labels == ["Send", "Ignore", "Open"]
    assert n["actions"][0]["url"] == f"{notifier.action_base}/act/{d.id}/{d.nonce}/send"
    assert n["actions"][0]["method"] == "POST"


def test_classify_priorities_and_mark_seen(env):
    actions, client, _, notifier = env
    client.add("AC1", 9)
    actions.classify("support@x.com", "INBOX", 9, "needs_you", "contract question")
    assert notifier.sent[-1]["priority"] == "high"
    actions.classify("support@x.com", "INBOX", 9, "ignore", "spam")
    assert len(notifier.sent) == 1
    assert client.flags == []


def test_send_interactive_records_and_notifies(env):
    actions, client, store, notifier = env
    actions.send_interactive("support@x.com", ["z@q.com"], "Hello", "body")
    assert client.sent[0]["to"] == ["z@q.com"]
    assert store.sends_today() == 1 and store.auto_sends_today(None) == 0
    assert notifier.sent[-1]["priority"] == "low"


def test_unknown_mailbox_raises_lookup(env):
    actions, *_ = env
    with pytest.raises(LookupError):
        actions.send_interactive("nobody@x.com", ["z@q.com"], "s", "b")


def test_registry_pauses_domain_on_401_others_load(tmp_path):
    keyring.set_keyring(MemKeyring())
    paths = Paths.at(tmp_path)
    keystore.store_token(paths, "bad.com", "T-bad")
    keystore.store_token(paths, "good.com", "T-good")
    clients = {"T-bad": FakeClient(fail_me=AuthError("401", "ERR", 401)),
               "T-good": FakeClient(boxes=(("AC9", "hi@good.com"),))}
    reg = Registry(paths, client_factory=lambda tok: clients[tok])
    reg.load()
    assert [m.address for m in reg.mailboxes()] == ["hi@good.com"]
    assert "bad.com" in reg.paused()


def test_draft_alert_has_no_buttons_without_action_base(env):
    actions, client, store, notifier = env
    client.add("AC1", 3)
    notifier.action_base = ""
    actions.propose_draft("support@x.com", "INBOX", 3, "hello", "r")
    assert actions.notifier.sent[-1]["actions"] == []
