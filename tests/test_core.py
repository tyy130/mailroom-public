import socket
import time

import httpx
import keyring
import pytest

from mailroom import keystore
from mailroom.config import Paths
from mailroom.core import Core
from mailroom.settings import Settings, load_settings, save_settings
from mailroom.ui.app import build_ui_app
from mailroom.ui.auth import LoginLinks, Sessions
from tests.test_keystore import LockedKeyring, MemKeyring


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(cond, t=10):
    end = time.time() + t
    while time.time() < end and not cond():
        time.sleep(0.05)
    return cond()


@pytest.fixture
def paths(tmp_path):
    p = Paths.at(tmp_path / "root")
    p.ensure()
    return p


def test_core_starts_and_stops_on_free_ports(paths, tmp_path):
    keyring.set_keyring(MemKeyring())
    mcp, act = free_port(), free_port()
    core = Core(paths, mcp_port=mcp, action_port=act, home=tmp_path / "home", configure_logging=False)
    core.start()
    try:
        assert wait(lambda: core.status == "running")
        assert wait(lambda: _get(f"http://127.0.0.1:{mcp}/mcp") == 401)
        assert _get(f"http://127.0.0.1:{act}/draft/x/y") == 404
    finally:
        t0 = time.time()
        core.stop()
        assert time.time() - t0 < 10
    assert _get(f"http://127.0.0.1:{mcp}/mcp") is None


def test_locked_keyring_does_not_block_start(paths, tmp_path):
    keyring.set_keyring(LockedKeyring())
    keystore._write_domains(paths, ["x.com"])
    core = Core(paths, mcp_port=free_port(), action_port=free_port(), home=tmp_path / "home",
                configure_logging=False, keyring_retry=0.1)
    core.start()
    try:
        assert wait(lambda: core.status == "keyring_locked")
        keyring.set_keyring(MemKeyring())
        assert wait(lambda: core.status == "running")
    finally:
        core.stop()


def test_pause_resume_and_apply_settings(paths, tmp_path):
    keyring.set_keyring(MemKeyring())
    core = Core(paths, mcp_port=free_port(), action_port=free_port(), home=tmp_path / "home", configure_logging=False)
    core.start()
    try:
        core.pause_watcher()
        assert core.watcher_paused()
        core.resume_watcher()
        assert not core.watcher_paused()
        core.apply_settings(core.settings.with_(poll_seconds=600, ntfy_topic="t1", triage_engine="off"))
        assert core.watcher.interval == 600 and core.notifier.topic == "t1" and core.watcher.runner is None
        from mailroom.settings import load_settings
        assert load_settings(paths, home=tmp_path / "home").poll_seconds == 600
    finally:
        core.stop()


def test_two_profiles_choose_separate_ports_and_keep_their_own_login_links(paths, tmp_path):
    keyring.set_keyring(MemKeyring())
    save_settings(paths, Settings(port_base=18000, triage_engine="off"))
    other_paths = Paths.at(tmp_path / "other-profile")
    first = Core(paths, configure_logging=False)
    first_links = LoginLinks()
    first.start(ui_factory=lambda port: build_ui_app(first, first_links, Sessions(), port=port, test_routes=True))
    second = None
    try:
        save_settings(other_paths, Settings(port_base=first.ui_port, triage_engine="off"))
        second = Core(other_paths, configure_logging=False)
        second_links = LoginLinks()
        second.start(ui_factory=lambda port: build_ui_app(second, second_links, Sessions(), port=port, test_routes=True))
        assert not ({first.ui_port, first.mcp_port, first.action_port} &
                    {second.ui_port, second.mcp_port, second.action_port})
        assert load_settings(other_paths).port_base == second.ui_port
        with httpx.Client(follow_redirects=False) as client:
            token = second_links.new()
            assert client.get(f"http://127.0.0.1:{first.ui_port}/login/{token}").status_code == 401
            assert client.get(f"http://127.0.0.1:{second.ui_port}/login/{token}").status_code == 303
            assert client.get(f"http://127.0.0.1:{second.ui_port}/_test").status_code == 200
            assert client.get(f"http://127.0.0.1:{first.ui_port}/_test").status_code == 401
            assert client.get(f"http://127.0.0.1:{second.action_port}/").status_code == 401
            assert client.get(f"http://127.0.0.1:{second.action_port}/?key={first.atok}").status_code == 401
            assert client.get(f"http://127.0.0.1:{second.action_port}/?key={second.atok}").status_code == 200
            assert client.get(f"http://127.0.0.1:{first.mcp_port}/mcp", headers={"Authorization": f"Bearer {second.itok}"}).status_code == 401
    finally:
        if second is not None:
            second.stop()
        first.stop()


def test_two_cores_for_same_profile_cannot_run_at_once(paths):
    keyring.set_keyring(MemKeyring())
    first = Core(paths, mcp_port=free_port(), action_port=free_port(), configure_logging=False)
    first.start()
    try:
        second = Core(paths, mcp_port=free_port(), action_port=free_port(), configure_logging=False)
        with pytest.raises(RuntimeError, match="already running"):
            second.start()
    finally:
        first.stop()


def _get(url):
    try:
        return httpx.get(url, timeout=2).status_code
    except httpx.HTTPError:
        return None
