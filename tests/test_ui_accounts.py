from html import unescape

import pytest

from mailroom.accounts import Account, ServerSettings
from mailroom.autoconfig import Detected
from mailroom.errors import AuthError, MailError
from mailroom.hostinger import MailboxRef
from tests.ui_helpers import csrf_of, make_core, ui_client

PW = "S3cret-pa$$'word"


class FakeImap:
    fail = None
    seen = []

    def __init__(self, account, password):
        self.account, self.password = account, password
        FakeImap.seen.append((account, password))

    def me(self):
        if FakeImap.fail:
            raise FakeImap.fail
        return self.account.id, [MailboxRef(self.account.address, self.account.address)]

    def close(self):
        pass


class FakeHost:
    fail = None

    def __init__(self, token):
        self.token = token

    def me(self):
        if FakeHost.fail:
            raise FakeHost.fail
        return "OR1", [MailboxRef("AC9", "hello@shop.com"), MailboxRef("AC10", "sales@shop.com")]


def detected(address):
    dom = address.split("@")[1]
    if dom == "outlook.com":
        return Detected(address, [], unsupported="microsoft")
    if dom == "gmail.com":
        return Detected(address, ["imap"], ServerSettings("imap.gmail.com", 993, "ssl"),
                        ServerSettings("smtp.gmail.com", 465, "ssl"), address, note="gmail_app_password")
    if dom == "shop.com":
        return Detected(address, ["hostinger", "imap"], ServerSettings("imap.hostinger.com", 993, "ssl"),
                        ServerSettings("smtp.hostinger.com", 465, "ssl"), address)
    return Detected(address, ["imap"], ServerSettings(f"imap.{dom}", 993, "ssl"),
                    ServerSettings(f"smtp.{dom}", 465, "ssl"), address)


@pytest.fixture
def env(tmp_path):
    FakeImap.fail, FakeHost.fail, FakeImap.seen = None, None, []
    core = make_core(tmp_path)
    core.detect = detected
    core.make_imap = FakeImap
    core.make_hostinger = FakeHost
    core.registry._imap_factory = FakeImap
    core.registry._factory = lambda tok: FakeHost(tok) if tok != "T-x" else core.client
    return core, ui_client(core)


def imap_form(csrf, address="ann@fast.com", pw=PW, **kw):
    d = {"csrf": csrf, "address": address, "method": "imap", "password": pw, "display_name": "Ann",
         "username": address, "imap_host": "imap.fast.com", "imap_port": "993", "imap_security": "ssl",
         "smtp_host": "smtp.fast.com", "smtp_port": "465", "smtp_security": "ssl"}
    d.update(kw)
    return d


def test_add_imap_account_happy_path(env):
    core, c = env
    csrf = csrf_of(c, "/accounts")
    step2 = c.post("/accounts/add/detect", data={"csrf": csrf, "address": "Ann@Fast.com"})
    assert step2.status_code == 200 and "imap.fast.com" in step2.text and 'type="password"' in step2.text
    r = c.post("/accounts/add/save", data=imap_form(csrf))
    assert r.status_code == 303 and r.headers["location"] == "/accounts?msg=added"
    acc = core.accounts.get("ann@fast.com")
    assert acc.kind == "imap" and core.accounts.secret(acc) == PW
    assert core.state["reloads"] == 1
    assert "ann@fast.com" in c.get("/accounts").text


def test_wrong_password_not_saved_and_not_echoed(env):
    core, c = env
    FakeImap.fail = AuthError("no", "AUTH", 401)
    csrf = csrf_of(c, "/accounts")
    r = c.post("/accounts/add/save", data=imap_form(csrf))
    assert r.status_code == 200 and "didn't work" in unescape(r.text)
    assert PW not in r.text and core.accounts.get("ann@fast.com") is None


def test_unreachable_message(env):
    core, c = env
    FakeImap.fail = MailError("x", "ERR_NETWORK")
    r = c.post("/accounts/add/save", data=imap_form(csrf_of(c, "/accounts")))
    assert "Couldn't reach" in unescape(r.text)


def test_microsoft_shows_no_password_field(env):
    core, c = env
    r = c.post("/accounts/add/detect", data={"csrf": csrf_of(c, "/accounts"), "address": "me@outlook.com"})
    assert "not supported yet" in r.text and 'type="password"' not in r.text


def test_gmail_shows_app_password_note(env):
    core, c = env
    r = c.post("/accounts/add/detect", data={"csrf": csrf_of(c, "/accounts"), "address": "me@gmail.com"})
    assert "app password" in r.text.lower()
    FakeImap.fail = AuthError("no", "AUTH", 401)
    r = c.post("/accounts/add/save", data=imap_form(csrf_of(c, "/accounts"), address="me@gmail.com",
                                                     imap_host="imap.gmail.com", smtp_host="smtp.gmail.com"))
    assert "app password" in r.text.lower()


def test_hostinger_token_adds_domain(env):
    core, c = env
    csrf = csrf_of(c, "/accounts")
    step2 = c.post("/accounts/add/detect", data={"csrf": csrf, "address": "hello@shop.com"})
    assert "API token" in step2.text
    r = c.post("/accounts/add/save", data={"csrf": csrf, "address": "hello@shop.com", "method": "hostinger",
                                           "token": "T-shop"})
    assert r.headers["location"] == "/accounts?msg=added"
    acc = core.accounts.get("shop.com")
    assert acc.kind == "hostinger" and core.accounts.secret(acc) == "T-shop"


def test_edit_without_password_keeps_old_secret(env):
    core, c = env
    csrf = csrf_of(c, "/accounts")
    c.post("/accounts/add/save", data=imap_form(csrf))
    page = c.get("/accounts/ann@fast.com/edit").text
    assert PW not in page and 'type="password"' in page
    r = c.post("/accounts/ann@fast.com/edit", data={**imap_form(csrf, pw=""), "display_name": "Ann B"})
    assert r.headers["location"] == "/accounts?msg=updated"
    acc = core.accounts.get("ann@fast.com")
    assert acc.display_name == "Ann B" and core.accounts.secret(acc) == PW


def test_edit_with_new_password_retests_login(env):
    core, c = env
    csrf = csrf_of(c, "/accounts")
    c.post("/accounts/add/save", data=imap_form(csrf))
    FakeImap.fail = AuthError("no", "AUTH", 401)
    r = c.post("/accounts/ann@fast.com/edit", data=imap_form(csrf, pw="new-bad"))
    assert r.status_code == 200 and "didn't work" in unescape(r.text)
    assert core.accounts.secret(core.accounts.get("ann@fast.com")) == PW


def test_remove_requires_post_and_deletes_secret(env):
    core, c = env
    csrf = csrf_of(c, "/accounts")
    c.post("/accounts/add/save", data=imap_form(csrf))
    acc = core.accounts.get("ann@fast.com")
    assert "Remove" in c.get("/accounts/ann@fast.com/remove").text
    assert core.accounts.get("ann@fast.com") is not None
    r = c.post("/accounts/ann@fast.com/remove", data={"csrf": csrf})
    assert r.headers["location"] == "/accounts?msg=removed"
    assert core.accounts.get("ann@fast.com") is None and core.accounts.secret(acc) is None


def test_cap_reached_message(env, monkeypatch):
    core, c = env
    import mailroom.accounts as A
    monkeypatch.setattr(A, "MAX_ACCOUNTS", 1)
    r = c.post("/accounts/add/save", data=imap_form(csrf_of(c, "/accounts")))
    assert "limit" in r.text.lower()


def test_accounts_list_shows_paused_reason(env):
    core, c = env
    core.registry.pause_account("x.com", "login rejected")
    t = c.get("/accounts").text
    assert "x.com" in t and "login rejected" in t
