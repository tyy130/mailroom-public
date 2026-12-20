import keyring
import pytest
from starlette.testclient import TestClient

from mailroom import keystore
from mailroom.actions import Actions
from mailroom.config import Paths, Rules
from mailroom.registry import Registry
from mailroom.store import Store
from mailroom.web import build_action_app
from tests.fakes import FakeClient, FakeNotifier
from tests.test_keystore import MemKeyring

STATUS_TOKEN = "private-overview-key"


@pytest.fixture
def env(tmp_path):
    keyring.set_keyring(MemKeyring())
    paths = Paths.at(tmp_path)
    keystore.store_token(paths, "x.com", "T")
    client = FakeClient(boxes=(("AC1", "support@x.com"),))
    client.add("AC1", 3, subject="Question")
    reg = Registry(paths, client_factory=lambda tok: client)
    reg.load()
    store = Store(tmp_path / "m.db")
    actions = Actions(reg, store, lambda: Rules(), FakeNotifier())
    d = actions.propose_draft("support@x.com", "INBOX", 3, "<script>alert(1)</script> hello", "r")
    return TestClient(build_action_app(actions, store, status_token=STATUS_TOKEN), base_url="http://127.0.0.1:8738"), d, client


def test_send_then_replay_says_already_handled(env):
    c, d, client = env
    r = c.post(f"/act/{d.id}/{d.nonce}/send")
    assert r.status_code == 200 and r.text == "sent"
    assert c.post(f"/act/{d.id}/{d.nonce}/send").text == "already handled"
    assert len(client.sent) == 1


def test_ignore(env):
    c, d, client = env
    assert c.post(f"/act/{d.id}/{d.nonce}/ignore").text == "ignored"
    assert client.sent == []


def test_wrong_nonce_404_same_as_unknown_id(env):
    c, d, _ = env
    a = c.get(f"/draft/{d.id}/wrong")
    b = c.get(f"/draft/nope/{d.nonce}")
    assert a.status_code == b.status_code == 404 and a.text == b.text
    assert c.post(f"/act/{d.id}/wrong/send").text == "already handled"


def test_draft_page_escapes_html(env):
    c, d, _ = env
    r = c.get(f"/draft/{d.id}/{d.nonce}")
    assert r.status_code == 200
    assert "<script>alert(1)</script>" not in r.text
    assert "&lt;script&gt;" in r.text
    assert "Question" in r.text and "ann@b.com" in r.text


def test_get_does_not_send(env):
    c, d, client = env
    assert c.get(f"/act/{d.id}/{d.nonce}/send").status_code == 405
    c.get(f"/draft/{d.id}/{d.nonce}")
    assert client.sent == []


def test_foreign_host_cannot_read_status_or_approve_draft(env):
    c, d, client = env
    headers = {"Host": "untrusted.example"}
    assert c.get("/", headers=headers).status_code == 400
    assert c.get(f"/draft/{d.id}/{d.nonce}", headers=headers).status_code == 400
    assert c.post(f"/act/{d.id}/{d.nonce}/send", headers=headers).status_code == 400
    assert client.sent == []


def test_configured_phone_host_can_review_and_approve_draft(env):
    c, d, client = env
    headers = {"Host": "mailroom.example.test:8738"}
    assert c.get(f"/draft/{d.id}/{d.nonce}", headers=headers).status_code == 200
    assert c.post(f"/act/{d.id}/{d.nonce}/send", headers=headers).text == "sent"
    assert len(client.sent) == 1


def test_another_local_user_cannot_discover_draft_links(env):
    c, d, _ = env
    for url in ("/", "/?key=another-account"):
        r = c.get(url)
        assert r.status_code == 401 and d.nonce not in r.text and d.to not in r.text
    assert d.nonce in c.get(f"/?key={STATUS_TOKEN}").text


def test_handled_draft_page_shows_status_without_buttons(env):
    c, d, _ = env
    c.post(f"/act/{d.id}/{d.nonce}/ignore")
    r = c.get(f"/draft/{d.id}/{d.nonce}")
    assert "ignored" in r.text and "<form" not in r.text


# ---- status page ----
from mailroom.config import AutoRule, MailboxRules  # noqa: E402


@pytest.fixture
def status_env(tmp_path):
    keyring.set_keyring(MemKeyring())
    paths = Paths.at(tmp_path)
    paths.ensure()
    keystore.store_token(paths, "x.com", "TOKSECRET123")
    client = FakeClient(boxes=(("AC1", "support@x.com"), ("AC2", "sales@x.com")))
    client.add("AC1", 3, subject="<b>Question</b>")
    reg = Registry(paths, client_factory=lambda tok: client)
    reg.load()
    store = Store(tmp_path / "m.db")
    rules = Rules(mailboxes={"sales@x.com": MailboxRules(
        address="sales@x.com", mode="auto", daily_auto_cap=5,
        auto_rules=[AutoRule(name="hours", when="asks opening hours", senders="any")])})
    actions = Actions(reg, store, lambda: rules, FakeNotifier())
    d = actions.propose_draft("support@x.com", "INBOX", 3, "hello", "r")
    store.record_send("sales@x.com", "ann@b.com", "Re: <hours>", "t1", "hours", "auto")
    return TestClient(build_action_app(actions, store, paths, status_token=STATUS_TOKEN), base_url="http://127.0.0.1:8738"), d, client, paths, reg


def test_status_page_lists_mailboxes_drafts_and_sends(status_env):
    c, d, client, _, _ = status_env
    r = c.get(f"/?key={STATUS_TOKEN}")
    assert r.status_code == 200
    t = r.text
    assert "support@x.com" in t and "sales@x.com" in t
    assert "auto" in t and "1 / 5" in t                      # auto sends today / cap for sales@
    assert f"/draft/{d.id}/{d.nonce}" in t                    # pending draft links to its page
    assert "Watcher: active" in t
    assert "&lt;b&gt;Question&lt;/b&gt;" in t and "<b>Question</b>" not in t
    assert "Re: &lt;hours&gt;" in t
    assert client.sent == []


def test_status_page_shows_paused_watcher_and_domain(status_env):
    c, _, _, paths, reg = status_env
    (paths.state_dir / "paused").touch()
    reg.pause_domain("x.com", "token rejected")
    t = c.get(f"/?key={STATUS_TOKEN}").text
    assert "Watcher: paused" in t
    assert "x.com" in t and "token rejected" in t


def test_status_page_never_shows_tokens(status_env):
    c, *_ = status_env
    assert "TOKSECRET123" not in c.get(f"/?key={STATUS_TOKEN}").text


def test_recent_sends_newest_first_and_capped(tmp_path):
    s = Store(tmp_path / "m.db")
    for i in range(30):
        s.record_send("a@x.com", f"p{i}@y.com", f"s{i}", f"t{i}", None, "interactive")
    out = s.recent_sends(20)
    assert len(out) == 20 and out[0]["to"] == "p29@y.com" and out[0]["auto"] is False
