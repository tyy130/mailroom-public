import time

import imapclient
import pytest

from mailroom.accounts import Account, ServerSettings
from mailroom.imap_provider import ImapSmtpProvider

pytestmark = pytest.mark.integration


def acct(addr, gm):
    return Account(id=addr, kind="imap", address=addr, imap=ServerSettings("127.0.0.1", gm["imap"], "none"),
                   smtp=ServerSettings("127.0.0.1", gm["smtp"], "none"))


def wait_for(fn, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        out = fn()
        if out:
            return out
        time.sleep(0.3)
    return fn()


def test_integration_send_read_reply_threads(greenmail):
    a = ImapSmtpProvider(acct("ann@a.test", greenmail), "pw")
    b = ImapSmtpProvider(acct("bob@b.test", greenmail), "pw")
    a.me(), b.me()
    c = imapclient.IMAPClient("127.0.0.1", greenmail["imap"], ssl=False)
    c.login("ann@a.test", "pw")
    c.create_folder("Sent")
    c.logout()
    a.send("ann@a.test", ["bob@b.test"], "Quote please", "Can you quote 3 widgets?")
    [m] = wait_for(lambda: b.list_messages("bob@b.test", "INBOX", per_page=10))
    assert m.subject == "Quote please" and m.sender.address == "ann@a.test"
    assert "3 widgets" in b.get_text("bob@b.test", "INBOX", m.uid)
    assert b.search("bob@b.test", "INBOX", {"subject": "Quote"})[0].uid == m.uid
    b.send("bob@b.test", ["ann@a.test"], "Re: Quote please", "Sure", in_reply_to=("INBOX", m.uid))
    replies = wait_for(lambda: a.list_messages("ann@a.test", "INBOX", per_page=10))
    assert replies[0].in_reply_to == m.message_id
    assert b.get_message("bob@b.test", "INBOX", m.uid).unseen is True   # reading via PEEK keeps it unread
    b.set_flags("bob@b.test", "INBOX", m.uid, add=["\\Seen"])
    assert b.get_message("bob@b.test", "INBOX", m.uid).unseen is False
    assert b.uidvalidity("bob@b.test", "INBOX") > 0
    a.close(), b.close()
