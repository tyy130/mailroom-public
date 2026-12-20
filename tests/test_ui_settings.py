from html import unescape

import pytest

from tests.ui_helpers import csrf_of, make_core, ui_client


@pytest.fixture
def env(tmp_path):
    core = make_core(tmp_path)
    return core, ui_client(core)


def form(csrf, **kw):
    d = {"csrf": csrf, "triage_engine": "off", "poll_seconds": "300", "ntfy_topic": "", "phone_actions": ""}
    d.update(kw)
    return d


def test_settings_page_shows_current_values(env):
    core, c = env
    t = c.get("/settings").text
    assert 'name="poll_seconds"' in t and "120" in t and "Claude Code" in t


def test_settings_shows_selected_port_and_reconnection_instructions(env):
    core, c = env
    core.settings = core.settings.with_(port_base=8742)
    text = c.get("/settings").text
    assert "http://127.0.0.1:8743/mcp" in text
    assert "selected available ports" in text and "mailroom install-clients --apply" in text


def test_overview_shows_retry_help_and_requeues_on_request(env):
    core, c = env
    items = [{"mailbox": "support@x.com", "uid": 42}]
    core.store.enqueue_triage(items)
    core.store.defer_triage(items, "network", 9999999999)
    text = c.get("/").text
    assert "Triage queue" in text and "Claude Code could not reach its API" in text
    response = c.post("/watcher/retry", data={"csrf": csrf_of(c)})
    assert response.status_code == 303
    assert core.store.triage_status()["retry_at"] == 0


def test_settings_saves_and_applies_poll(env):
    core, c = env
    r = c.post("/settings", data=form(csrf_of(c, "/settings"), ntfy_topic="my-topic-123", triage_model="sonnet"))
    assert r.status_code == 303 and r.headers["location"].startswith("/settings?msg=")
    s = core.state["settings"]
    assert s.poll_seconds == 300 and s.triage_engine == "off" and s.ntfy_topic == "my-topic-123"
    assert s.phone_actions is False
    assert s.triage_model == "sonnet"


def test_poll_out_of_range_rejected(env):
    core, c = env
    r = c.post("/settings", data=form(csrf_of(c, "/settings"), poll_seconds="5"))
    assert r.status_code == 200 and "between 60 and 3600" in unescape(r.text)
    assert core.state["settings"].poll_seconds == 120


def test_bad_topic_rejected(env):
    core, c = env
    r = c.post("/settings", data=form(csrf_of(c, "/settings"), ntfy_topic="has spaces/and slashes"))
    assert r.status_code == 200 and core.state["settings"].ntfy_topic is None


def test_test_alert(env):
    core, c = env
    core.settings = core.state["settings"] = core.settings.with_(ntfy_topic="t1")
    r = c.post("/settings/test-alert", data={"csrf": csrf_of(c, "/settings")})
    assert r.headers["location"] == "/settings?msg=test_sent"
    assert core.notifier.sent[-1]["title"] == "Mailroom"


def test_first_run_redirects_to_welcome(tmp_path):
    core = make_core(tmp_path, with_domain=False)
    c = ui_client(core)
    r = c.get("/")
    assert r.status_code == 303 and r.headers["location"] == "/welcome"
    assert "Add your first account" in c.get("/welcome").text


def test_skip_welcome(tmp_path):
    core = make_core(tmp_path, with_domain=False)
    c = ui_client(core)
    assert c.get("/?skip=1").status_code == 200
