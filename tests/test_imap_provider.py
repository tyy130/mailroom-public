import smtplib
import socket
from email import message_from_bytes

import pytest

from mailroom.accounts import Account, ServerSettings
from mailroom.errors import AuthError, MailError
from mailroom.imap_provider import ImapSmtpProvider

RAW1 = (b"From: Ann <ann@b.com>\r\nTo: me@x.com\r\nSubject: Hello\r\nMessage-ID: <m1@b.com>\r\n"
        b"References: <m0@b.com>\r\nDate: Thu, 03 Dec 2026 10:00:00 +0000\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\nbody one\r\n")


class LoginError(Exception):
    pass


class FakeImap:
    instances = []

    def __init__(self, host, port=None, ssl=True, timeout=None, **kw):
        self.host, self.port, self.ssl = host, port, ssl
        self.logins, self.flags_added, self.appended, self.selected = [], [], [], []
        self.fail_login = False
        self.msgs = {1: RAW1}
        self.folders = ["INBOX", "Sent"]
        FakeImap.instances.append(self)

    def login(self, user, pw):
        if FakeImap.fail_login_all:
            import imapclient.exceptions
            raise imapclient.exceptions.LoginError("bad")
        self.logins.append((user, pw))

    def plain_login(self, identity, password, authorization_identity=None):
        self.logins.append((identity, password))

    def starttls(self, ctx=None):
        pass

    def select_folder(self, folder, readonly=False):
        self.selected.append((folder, readonly))
        return {b"UIDVALIDITY": 7}

    def folder_status(self, folder, what):
        return {b"UIDVALIDITY": 7}

    def search(self, criteria="ALL"):
        self.last_search = criteria
        return sorted(self.msgs)

    def fetch(self, uids, parts):
        out = {}
        for u in uids:
            if u not in self.msgs:
                continue
            raw = self.msgs[u]
            hdr = raw.split(b"\r\n\r\n")[0] + b"\r\n\r\n"
            out[u] = {b"FLAGS": (), b"RFC822.SIZE": len(raw), b"BODY[HEADER]": hdr, b"BODY[]": raw}
        return out

    def add_flags(self, uids, flags):
        self.flags_added.append((list(uids), list(flags)))

    def remove_flags(self, uids, flags):
        pass

    def find_special_folder(self, kind):
        return "Sent" if "Sent" in self.folders else None

    def list_folders(self):
        return [((), b"/", f) for f in self.folders]

    def append(self, folder, msg, flags=(), msg_time=None):
        self.appended.append((folder, msg))

    def has_capability(self, cap):
        return True

    def move(self, uids, target):
        self.moved = (uids, target)

    def logout(self):
        pass


FakeImap.fail_login_all = False


class FakeSMTP:
    instances = []
    fail_at = None   # connect | login | rcpt | data | timeout

    def __init__(self, host, port, timeout=None, context=None):
        if FakeSMTP.fail_at == "connect":
            raise ConnectionRefusedError()
        self.sent = []
        FakeSMTP.instances.append(self)

    def ehlo(self):
        pass

    def starttls(self, context=None):
        pass

    def login(self, user, pw):
        if FakeSMTP.fail_at == "login":
            raise smtplib.SMTPAuthenticationError(535, b"bad")
        self.user, self.pw = user, pw

    def send_message(self, msg, from_addr=None, to_addrs=None):
        if FakeSMTP.fail_at == "rcpt":
            raise smtplib.SMTPRecipientsRefused({"x@y.com": (550, b"no")})
        if FakeSMTP.fail_at == "data":
            raise smtplib.SMTPDataError(554, b"rejected")
        if FakeSMTP.fail_at == "timeout":
            raise socket.timeout("timed out")
        self.sent.append((msg, from_addr, list(to_addrs)))
        return {}

    def quit(self):
        pass


@pytest.fixture(autouse=True)
def reset():
    FakeImap.instances.clear()
    FakeImap.fail_login_all = False
    FakeSMTP.instances.clear()
    FakeSMTP.fail_at = None


def prov(host="imap.x.com", pw="pw"):
    acc = Account(id="me@x.com", kind="imap", address="me@x.com", display_name="Me",
                  imap=ServerSettings(host, 993, "ssl"), smtp=ServerSettings(host.replace("imap", "smtp"), 465, "ssl"))
    return ImapSmtpProvider(acc, pw, imap_factory=FakeImap, smtp_factory=FakeSMTP)


def test_me_logs_in_and_returns_one_mailbox():
    oid, refs = prov().me()
    assert oid == "me@x.com" and [(r.resource_id, r.address) for r in refs] == [("me@x.com", "me@x.com")]


def test_password_with_quotes_and_unicode_logs_in():
    p = prov(pw="p'w\"ü x")
    p.me()
    assert FakeImap.instances[-1].logins == [("me@x.com", "p'w\"ü x")]


def test_login_failure_is_autherror():
    FakeImap.fail_login_all = True
    with pytest.raises(AuthError):
        prov().me()


def test_list_and_read():
    p = prov()
    [m] = p.list_messages("me@x.com", "INBOX", per_page=10)
    assert m.uid == 1 and m.subject == "Hello" and m.sender.address == "ann@b.com" and m.message_id == "<m1@b.com>"
    assert p.get_text("me@x.com", "INBOX", 1) == "body one"
    assert p.uidvalidity("me@x.com", "INBOX") == 7


def test_missing_message_is_lookuperror():
    with pytest.raises(LookupError):
        prov().get_message("me@x.com", "INBOX", 99)


def test_unsupported_search_key():
    with pytest.raises(ValueError, match="unsupported search key"):
        prov().search("me@x.com", "INBOX", {"evil": "x"})


def test_uid_range_search_filters_below_start():
    p = prov()
    assert p.search("me@x.com", "INBOX", {"uid": "5:*"}) == []   # IMAP "5:*" still returns the top UID 1


def test_reply_sets_threading_headers_and_answered():
    p = prov()
    p.send("me@x.com", ["ann@b.com"], "Re: Hello", "thanks", in_reply_to=("INBOX", 1))
    msg, frm, to = FakeSMTP.instances[-1].sent[0]
    assert msg["In-Reply-To"] == "<m1@b.com>" and msg["References"] == "<m0@b.com> <m1@b.com>"
    assert msg["From"] == "Me <me@x.com>" and frm == "me@x.com" and to == ["ann@b.com"]
    imap = FakeImap.instances[-1]
    assert ([1], ["\\Answered"]) in imap.flags_added
    assert imap.appended and imap.appended[0][0] == "Sent"


def test_html_alternative():
    p = prov()
    p.send("me@x.com", ["ann@b.com"], "Hi", "plain", html="<p>rich</p>")
    msg = FakeSMTP.instances[-1].sent[0][0]
    assert msg.get_body(("plain",)).get_content().strip() == "plain"
    assert "<p>rich</p>" in msg.get_body(("html",)).get_content()


def test_sent_append_skipped_for_gmail():
    p = prov(host="imap.gmail.com")
    p.send("me@x.com", ["ann@b.com"], "Hi", "x")
    assert not any(i.appended for i in FakeImap.instances)


@pytest.mark.parametrize("stage,status,code", [
    ("connect", 400, "SMTP_UNREACHABLE"), ("rcpt", 400, "SMTP_REFUSED"),
    ("data", 400, "SMTP_REFUSED"), ("timeout", 0, "SMTP_UNKNOWN")])
def test_smtp_failure_stages(stage, status, code):
    FakeSMTP.fail_at = stage
    with pytest.raises(MailError) as e:
        prov().send("me@x.com", ["ann@b.com"], "Hi", "x")
    assert (e.value.status, e.value.code) == (status, code)


def test_smtp_login_failure_is_autherror():
    FakeSMTP.fail_at = "login"
    with pytest.raises(AuthError):
        prov().send("me@x.com", ["ann@b.com"], "Hi", "x")


def test_repr_hides_password():
    assert "pw" not in repr(prov(pw="pw-secret-1"))


def test_unicode_password_uses_utf8_authenticate_plain():
    class UImap(FakeImap):
        def login(self, user, pw):
            pw.encode("ascii")          # what imaplib really does

        def plain_login(self, identity, password, authorization_identity=None):
            self.logins.append(("plain", identity, password))

    p = ImapSmtpProvider(prov().account, "pässwörd", imap_factory=UImap, smtp_factory=FakeSMTP)
    p.me()
    assert UImap.instances[-1].logins == [("plain", "me@x.com", "pässwörd")]


def test_unicode_password_smtp_auth_plain_utf8():
    import base64

    class USMTP(FakeSMTP):
        def login(self, user, pw):
            pw.encode("ascii")

        def docmd(self, cmd, args=""):
            self.auth = (cmd, args)
            return (235, b"ok")

    p = ImapSmtpProvider(prov().account, "pässwörd", imap_factory=FakeImap, smtp_factory=USMTP)
    p.send("me@x.com", ["ann@b.com"], "Hi", "x")
    s = USMTP.instances[-1]
    assert s.auth[0] == "AUTH" and s.auth[1].startswith("PLAIN ")
    assert base64.b64decode(s.auth[1][6:]) == "\0me@x.com\0pässwörd".encode()
    assert s.sent


def test_unicode_smtp_auth_rejected_is_autherror():
    class USMTP(FakeSMTP):
        def docmd(self, cmd, args=""):
            return (535, b"bad")

    p = ImapSmtpProvider(prov().account, "pässwörd", imap_factory=FakeImap, smtp_factory=USMTP)
    p._imap_factory = type("I", (FakeImap,), {"plain_login": lambda self, *a, **k: None})
    with pytest.raises(AuthError):
        p.send("me@x.com", ["ann@b.com"], "Hi", "x")


def test_imap_failure_before_smtp_is_clear_failure():
    class DownImap(FakeImap):
        def fetch(self, uids, parts):
            raise OSError("down")

    p = ImapSmtpProvider(prov().account, "pw", imap_factory=DownImap, smtp_factory=FakeSMTP)
    with pytest.raises(MailError) as e:
        p.send("me@x.com", ["ann@b.com"], "Re: Hi", "x", in_reply_to=("INBOX", 1))
    assert e.value.status == 400 and not FakeSMTP.instances
