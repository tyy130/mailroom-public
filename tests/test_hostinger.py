import json

import httpx
import pytest

from mailroom.hostinger import AuthError, HostingerClient, RateLimited

MSG = {
    "uid": 42, "path": "INBOX", "date": "2026-12-03T10:00:00.000Z", "flags": [], "unseen": True,
    "size": 100, "subject": "Hi", "from": {"name": "Ann", "address": "ann@b.com"},
    "to": [{"name": "", "address": "support@x.com"}], "cc": [], "bcc": [],
    "messageId": "<m1@b.com>", "inReplyTo": None, "attachments": [],
}


def client(handler, token="T-secret"):
    return HostingerClient(token, transport=httpx.MockTransport(handler))


def test_auth_header_and_base_url():
    seen = {}

    def h(req):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers["authorization"]
        return httpx.Response(200, json={"data": {"orderResourceId": "OR1", "mailboxes": [
            {"resourceId": "AC1", "address": "support@x.com"}]}})

    order, boxes = client(h, "T").me()
    assert seen["url"] == "https://api.mail.hostinger.com/api/v1/me"
    assert seen["auth"] == "Bearer T"
    assert order == "OR1" and boxes[0].resource_id == "AC1" and boxes[0].address == "support@x.com"


def test_list_messages_params():
    seen = {}

    def h(req):
        seen["path"] = req.url.raw_path.decode()
        return httpx.Response(200, json={"data": [MSG], "pagination": {}})

    msgs = client(h).list_messages("AC1", folder="INBOX/Sub Folder")
    assert seen["path"] == "/api/v1/mailboxes/AC1/folders/INBOX%2FSub%20Folder/messages?page=1&perPage=10&sort=-uid"
    assert msgs[0].uid == 42 and msgs[0].sender.address == "ann@b.com" and msgs[0].folder == "INBOX/Sub Folder"


def test_message_with_null_from():
    def h(req):
        return httpx.Response(200, json={"data": {**MSG, "from": None}})

    m = client(h).get_message("AC1", "INBOX", 42)
    assert m.sender.address == ""


def test_send_reply_payload():
    seen = {}

    def h(req):
        seen["path"] = req.url.path
        seen["body"] = json.loads(req.content)
        return httpx.Response(202, json={"data": {}})

    client(h).send("AC1", to=["a@b.com"], subject="Re: Hi", text="ok", in_reply_to=("INBOX", 42))
    assert seen["path"] == "/api/v1/mailboxes/AC1/send"
    assert seen["body"]["inReplyTo"] == {"uid": 42, "folder": "INBOX"}
    assert seen["body"]["to"] == ["a@b.com"]
    assert "cc" not in seen["body"] and "bcc" not in seen["body"]


def test_429_raises_ratelimited_with_retry_after():
    def h(req):
        return httpx.Response(429, headers={"Retry-After": "30"}, json={"error": "slow", "code": "ERR_RATE"})

    with pytest.raises(RateLimited) as ei:
        client(h).list_messages("AC1")
    assert ei.value.retry_after == 30


def test_401_raises_autherror_without_token_in_message():
    def h(req):
        return httpx.Response(401, json={"error": "bad token T-secret", "code": "ERR_UNAUTHENTICATED"})

    with pytest.raises(AuthError) as ei:
        client(h).me()
    assert "T-secret" not in str(ei.value)
    assert ei.value.code == "ERR_UNAUTHENTICATED"


def test_guard_headers_decoded():
    src = (b"From: Ann <ann@b.com>\r\nList-Id: <x.list>\r\nAuto-Submitted: auto-replied\r\n"
           b"Precedence: bulk\r\nReply-To: =?utf-8?b?w6k=?= <r@x.com>\r\nReferences: <a@b> <c@d>\r\n\r\nbody\r\n")

    def h(req):
        assert req.url.path.endswith("/messages/42/source")
        return httpx.Response(200, content=src, headers={"content-type": "message/rfc822"})

    g = client(h).get_guard_headers("AC1", "INBOX", 42)
    assert g.list_id == "<x.list>"
    assert g.auto_submitted == "auto-replied"
    assert g.precedence == "bulk"
    assert g.reply_to == "r@x.com"
    assert g.references == "<a@b> <c@d>"


def test_subject_rfc2047_is_decoded():
    def h(req):
        return httpx.Response(200, json={"data": {**MSG, "subject": "=?utf-8?b?Q2Fmw6k=?="}})

    assert client(h).get_message("AC1", "INBOX", 42).subject == "Café"


def test_get_text_html_only_strips_tags():
    def h(req):
        return httpx.Response(200, json={"data": {"text": "", "html": "<p>Hi <b>there</b></p><script>x()</script>"}})

    assert client(h).get_text("AC1", "INBOX", 42) == "Hi there"


def test_get_text_truncated():
    def h(req):
        return httpx.Response(200, json={"data": {"text": "a" * 30000, "html": ""}})

    assert len(client(h).get_text("AC1", "INBOX", 42)) == 20000
