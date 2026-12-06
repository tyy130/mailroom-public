import stat

import httpx
import pytest

from mailroom.config import Paths
from mailroom.notify import Notifier
from mailroom.settings import load_settings, save_settings


@pytest.fixture
def paths(tmp_path):
    p = Paths.at(tmp_path / "root")
    p.ensure()
    return p


def test_defaults_have_no_phone_alerts(paths, tmp_path):
    s = load_settings(paths, home=tmp_path / "home")
    assert s.ntfy_topic is None and s.phone_actions is False and s.poll_seconds == 120
    assert s.triage_engine == "auto" and s.ntfy_server == "https://ntfy.sh"
    assert s.action_base == ""


def test_save_is_0600_and_roundtrips(paths, tmp_path):
    s = load_settings(paths, home=tmp_path / "home").with_(poll_seconds=300, ntfy_topic="abc")
    save_settings(paths, s)
    f = paths.config_dir / "settings.yaml"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    s2 = load_settings(paths, home=tmp_path / "home")
    assert s2.poll_seconds == 300 and s2.ntfy_topic == "abc"


def test_poll_minimum_60(paths, tmp_path):
    (paths.config_dir / "settings.yaml").write_text("poll_seconds: 5\n")
    assert load_settings(paths, home=tmp_path / "home").poll_seconds == 60


def test_triage_engine_auto_resolves(paths, tmp_path, monkeypatch):
    import mailroom.settings as st
    monkeypatch.setattr(st.shutil, "which", lambda n: None)
    assert load_settings(paths, home=tmp_path / "home").resolved_engine() == "off"
    monkeypatch.setattr(st.shutil, "which", lambda n: "/usr/bin/claude")
    assert load_settings(paths, home=tmp_path / "home").resolved_engine() == "claude"


def test_notifier_without_topic_is_noop_but_desktop_fires():
    calls, desk = [], []
    n = Notifier(None, action_base="", transport=httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200)),
                 desktop=lambda t, m: desk.append((t, m)))
    assert n.send("t", "m") is False
    assert calls == [] and desk == [("t", "m")]
