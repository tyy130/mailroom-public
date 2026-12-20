"""A real core (registry, store, actions) behind fakes, plus a logged-in UI client."""
import re
import types

import keyring
from starlette.testclient import TestClient

from mailroom import keystore
from mailroom.accounts import AccountStore
from mailroom.actions import Actions
from mailroom.config import Paths, Rules
from mailroom.registry import Registry
from mailroom.settings import Settings
from mailroom.store import Store
from mailroom.ui.app import build_ui_app
from mailroom.ui.auth import LoginLinks, Sessions
from tests.fakes import FakeClient, FakeNotifier
from tests.test_keystore import MemKeyring

BASE = "http://127.0.0.1:8736"


def make_core(tmp_path, with_domain=True):
    keyring.set_keyring(MemKeyring())
    paths = Paths.at(tmp_path)
    paths.ensure()
    client = FakeClient(boxes=(("AC1", "support@x.com"),))
    if with_domain:
        keystore.store_token(paths, "x.com", "T-x")
    reg = Registry(paths, client_factory=lambda tok: client)
    reg.load()
    store = Store(tmp_path / "m.db")
    actions = Actions(reg, store, lambda: Rules(), FakeNotifier())
    state = {"paused": False, "settings": Settings(), "reloads": 0}

    def reload_accounts():
        state["reloads"] += 1
        reg.load()

    def apply_settings(s):
        state["settings"] = s
        core.settings = s

    core = types.SimpleNamespace(
        paths=paths, registry=reg, store=store, actions=actions, status="running", client=client,
        notifier=actions.notifier,
        accounts=AccountStore(paths), settings=state["settings"], state=state,
        watcher_paused=lambda: state["paused"], pause_watcher=lambda: state.update(paused=True),
        resume_watcher=lambda: state.update(paused=False), reload_accounts=reload_accounts,
        retry_triage=store.retry_triage_now,
        apply_settings=apply_settings)
    return core


def ui_client(core):
    links, sessions = LoginLinks(), Sessions()
    c = TestClient(build_ui_app(core, links, sessions, port=8736), base_url=BASE, follow_redirects=False)
    assert c.get(f"/login/{links.new()}").status_code == 303
    return c


def csrf_of(c, path="/"):
    r = c.get(path, follow_redirects=True)
    m = re.search(r'name="csrf" value="([^"]+)"', r.text)
    if not m and path != "/accounts/add":
        return csrf_of(c, "/accounts/add")
    assert m, f"no csrf on {path}"
    return m.group(1)
