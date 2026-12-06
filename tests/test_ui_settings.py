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


def test_settings_saves_and_applies_poll(env):
    core, c = env
    r = c.post("/settings", data=form(csrf_of(c, "/settings"), ntfy_topic="my-topic-123"))
    assert r.status_code == 303 and r.headers["location"].startswith("/settings?msg=")
    s = core.state["settings"]
    assert s.poll_seconds == 300 and s.triage_engine == "off" and s.ntfy_topic == "my-topic-123"
    assert s.phone_actions is False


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
