import types

import pytest
from starlette.testclient import TestClient

from mailroom.ui.app import build_ui_app
from mailroom.ui.auth import LoginLinks, Sessions

BASE = "http://127.0.0.1:8736"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env():
    clock = Clock()
    links, sessions = LoginLinks(now=clock), Sessions(now=clock)
    core = types.SimpleNamespace()
    app = build_ui_app(core, links, sessions, port=8736, test_routes=True)
    return TestClient(app, base_url=BASE, follow_redirects=False), links, sessions, clock


def login(c, links):
    r = c.get(f"/login/{links.new()}")
    assert r.status_code == 303
    return r


def test_login_link_single_use(env):
    c, links, *_ = env
    tok = links.new()
    assert c.get(f"/login/{tok}").status_code == 303
    r = c.get(f"/login/{tok}")
    assert r.status_code == 401 and "Open Mailroom" in r.text


def test_login_link_expires(env):
    c, links, _, clock = env
    tok = links.new()
    clock.t += 121
    assert c.get(f"/login/{tok}").status_code == 401


def test_no_session_gets_locked_page_401(env):
    c, *_ = env
    r = c.get("/_test")
    assert r.status_code == 401 and "Open Mailroom from your app menu" in r.text


def test_session_works_then_expires(env):
    c, links, _, clock = env
    login(c, links)
    assert c.get("/_test").status_code == 200
    clock.t += 12 * 3600 + 1
    assert c.get("/_test").status_code == 401


def test_wrong_host_400(env):
    c, links, *_ = env
    login(c, links)
    assert c.get("/_test", headers={"host": "evil.com"}).status_code == 400
    assert c.get("http://localhost:8736/_test").status_code in (200, 401)


def test_post_without_csrf_403(env):
    c, links, *_ = env
    login(c, links)
    assert c.post("/_test", data={}).status_code == 403
    assert c.post("/_test", data={"csrf": "wrong"}).status_code == 403


def test_post_with_csrf_ok_and_foreign_origin_403(env):
    c, links, *_ = env
    login(c, links)
    csrf = c.get("/_test").json()["csrf"]
    assert c.post("/_test", data={"csrf": csrf}).status_code == 200
    assert c.post("/_test", data={"csrf": csrf}, headers={"origin": "http://evil.com"}).status_code == 403
    assert c.post("/_test", data={"csrf": csrf}, headers={"origin": BASE}).status_code == 200


def test_cookie_flags_httponly_samesite_strict(env):
    c, links, *_ = env
    r = login(c, links)
    sc = r.headers["set-cookie"].lower()
    assert "mr_session=" in sc and "httponly" in sc and "samesite=strict" in sc and "path=/" in sc


def test_session_cap_drops_oldest():
    s = Sessions(cap=20)
    first, _ = s.create()
    for _ in range(20):
        s.create()
    assert s.check(first) is None


def test_link_cap_10():
    links = LoginLinks()
    first = links.new()
    for _ in range(10):
        links.new()
    assert links.redeem(first) is False
