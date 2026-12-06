import pytest

from tests.ui_helpers import csrf_of, make_core, ui_client


@pytest.fixture
def env(tmp_path):
    core = make_core(tmp_path)
    core.client.add("AC1", 3, subject="<b>Question</b>")
    d = core.actions.propose_draft("support@x.com", "INBOX", 3, "hello there", "needs a reply")
    return core, ui_client(core), d


def test_home_lists_pending_draft_and_mailboxes(env):
    core, c, d = env
    t = c.get("/").text
    assert "support@x.com" in t and f"/drafts/{d.id}" in t
    assert "&lt;b&gt;Question&lt;/b&gt;" not in t or "<b>Question</b>" not in t
    assert "<b>Question</b>" not in t and "Watching" in t


def test_send_draft_from_ui_sends_once(env):
    core, c, d = env
    csrf = csrf_of(c)
    r = c.post(f"/drafts/{d.id}/send", data={"csrf": csrf})
    assert r.status_code == 303 and r.headers["location"] == "/?msg=sent"
    c.post(f"/drafts/{d.id}/send", data={"csrf": csrf})
    assert len(core.client.sent) == 1


def test_edit_then_send_uses_new_body(env):
    core, c, d = env
    csrf = csrf_of(c)
    page = c.get(f"/drafts/{d.id}").text
    assert "hello there" in page and "Re: " in page
    c.post(f"/drafts/{d.id}/send", data={"csrf": csrf, "body": "edited body"})
    assert core.client.sent[0]["text"] == "edited body"


def test_save_keeps_draft_pending(env):
    core, c, d = env
    csrf = csrf_of(c)
    r = c.post(f"/drafts/{d.id}/save", data={"csrf": csrf, "body": "v2"})
    assert r.headers["location"] == f"/drafts/{d.id}?msg=saved"
    assert core.store.get_draft(d.id).body == "v2" and core.client.sent == []


def test_ignore(env):
    core, c, d = env
    c.post(f"/drafts/{d.id}/ignore", data={"csrf": csrf_of(c)})
    assert core.store.get_draft(d.id).status == "ignored" and core.client.sent == []


def test_msg_param_only_known_codes(env):
    core, c, d = env
    t = c.get("/?msg=<script>alert(1)</script>").text
    assert "<script>alert(1)" not in t and "&lt;script&gt;" not in t
    assert "Sent." in c.get("/?msg=sent").text


def test_pause_resume_toggles_watcher(env):
    core, c, d = env
    csrf = csrf_of(c)
    c.post("/watcher/pause", data={"csrf": csrf})
    assert core.watcher_paused() and "Paused" in c.get("/").text
    c.post("/watcher/resume", data={"csrf": csrf})
    assert not core.watcher_paused()


def test_keyring_locked_banner(env):
    core, c, d = env
    core.status = "keyring_locked"
    assert "keyring is locked" in c.get("/").text.lower()


def test_unknown_draft_404(env):
    core, c, d = env
    assert c.get("/drafts/nope").status_code == 404
