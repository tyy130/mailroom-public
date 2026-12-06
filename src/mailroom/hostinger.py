"""Thin client for the Hostinger Mail API (https://api.mail.hostinger.com/api/v1)."""
from __future__ import annotations

from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.parser import BytesHeaderParser
from email.utils import getaddresses
from html.parser import HTMLParser
from urllib.parse import quote

import httpx

from .errors import AuthError, MailError, RateLimited  # noqa: F401 (re-exported)

BASE_URL = "https://api.mail.hostinger.com/api/v1"
TEXT_LIMIT = 20_000


HostingerError = MailError


@dataclass(frozen=True)
class MailboxRef:
    resource_id: str
    address: str


@dataclass(frozen=True)
class Address:
    name: str
    address: str


@dataclass(frozen=True)
class Message:
    uid: int
    folder: str
    date: str
    subject: str
    sender: Address
    to: list[Address] = field(default_factory=list)
    cc: list[Address] = field(default_factory=list)
    message_id: str | None = None
    in_reply_to: str | None = None
    unseen: bool = True
    attachments: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class GuardHeaders:
    list_id: str | None = None
    auto_submitted: str | None = None
    precedence: str | None = None
    reply_to: str | None = None
    references: str | None = None
    auth_results: str | None = None


def decode_mime(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("br", "p", "div", "li", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    p = _TextExtractor()
    p.feed(html)
    lines = [" ".join(l.split()) for l in "".join(p.parts).splitlines()]
    return "\n".join(l for l in lines if l)


def _addr(d: dict | None) -> Address:
    if not d:
        return Address("", "")
    return Address(decode_mime(d.get("name")), (d.get("address") or "").strip())


def _message(d: dict, folder: str) -> Message:
    return Message(
        uid=int(d["uid"]),
        folder=folder,
        date=d.get("date") or "",
        subject=decode_mime(d.get("subject")),
        sender=_addr(d.get("from")),
        to=[_addr(a) for a in d.get("to") or []],
        cc=[_addr(a) for a in d.get("cc") or []],
        message_id=d.get("messageId"),
        in_reply_to=d.get("inReplyTo"),
        unseen=bool(d.get("unseen", True)),
        attachments=list(d.get("attachments") or []),
    )


def _f(folder: str) -> str:
    return quote(folder, safe="")


def guard_headers_from_bytes(raw: bytes) -> GuardHeaders:
    h = BytesHeaderParser().parsebytes(raw)

    def get(name):
        v = h.get(name)
        return decode_mime(str(v)).strip() if v is not None else None

    reply_to = get("Reply-To")
    if reply_to is not None:
        addrs = [a.lower() for _, a in getaddresses([reply_to]) if "@" in a]
        # Exactly one usable address, or a marker that never equals a sender (fail closed).
        reply_to = addrs[0] if len(addrs) == 1 else f"<unusable reply-to: {len(addrs)} addresses>"
    return GuardHeaders(
        list_id=get("List-Id"),
        auto_submitted=(get("Auto-Submitted") or None),
        precedence=(get("Precedence") or None),
        reply_to=reply_to,
        references=get("References"),
        auth_results=" | ".join(str(v) for v in (h.get_all("Authentication-Results") or [])) or None,
    )


class HostingerClient:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None, base_url: str = BASE_URL):
        self._http = httpx.Client(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=20,
            transport=transport,
        )

    def __repr__(self) -> str:  # never show the token
        return "HostingerClient(<token hidden>)"

    def _req(self, method: str, path: str, **kw) -> httpx.Response:
        try:
            r = self._http.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise HostingerError(f"network error: {type(e).__name__}", "ERR_NETWORK") from None
        if r.status_code < 400:
            return r
        code = ""
        try:
            code = (r.json() or {}).get("code", "")
        except Exception:
            pass
        # Never echo the server's message: it could contain request details.
        msg = f"Hostinger API {r.status_code} {code}".strip()
        if r.status_code in (401, 403):
            raise AuthError(msg, code, r.status_code)
        if r.status_code == 429:
            ra = r.headers.get("retry-after")
            try:
                ra_f = float(ra) if ra is not None else None
            except ValueError:
                ra_f = None
            raise RateLimited(msg, code, 429, ra_f)
        raise HostingerError(msg, code, r.status_code)

    def _base(self, mbx: str, folder: str) -> str:
        return f"/mailboxes/{mbx}/folders/{_f(folder)}/messages"

    def me(self) -> tuple[str, list[MailboxRef]]:
        d = self._req("GET", "/me").json()["data"]
        return d["orderResourceId"], [MailboxRef(m["resourceId"], m["address"].lower()) for m in d["mailboxes"]]

    def list_messages(self, mbx: str, folder: str = "INBOX", per_page: int = 10, sort: str = "-uid",
                      page: int = 1) -> list[Message]:
        url = f"{self._base(mbx, folder)}?page={page}&perPage={per_page}&sort={quote(sort)}"
        return [_message(m, folder) for m in self._req("GET", url).json()["data"]]

    def search(self, mbx: str, folder: str, criteria: dict) -> list[Message]:
        r = self._req("POST", f"{self._base(mbx, folder)}/search", json=criteria)
        return [_message(m, folder) for m in r.json()["data"]]

    def get_message(self, mbx: str, folder: str, uid: int) -> Message:
        return _message(self._req("GET", f"{self._base(mbx, folder)}/{int(uid)}").json()["data"], folder)

    def get_text(self, mbx: str, folder: str, uid: int) -> str:
        d = self._req("GET", f"{self._base(mbx, folder)}/{int(uid)}/text").json()["data"]
        text = (d.get("text") or "").strip()
        if not text and d.get("html"):
            text = html_to_text(d["html"])
        return text[:TEXT_LIMIT]

    def get_guard_headers(self, mbx: str, folder: str, uid: int) -> GuardHeaders:
        raw = self._req("GET", f"{self._base(mbx, folder)}/{int(uid)}/source").content
        return guard_headers_from_bytes(raw)

    def send(self, mbx: str, to: list[str], subject: str, text: str, cc: list[str] | None = None,
             bcc: list[str] | None = None, in_reply_to: tuple[str, int] | None = None,
             display_name: str | None = None) -> None:
        body: dict = {"to": list(to), "subject": subject, "text": text}
        if cc:
            body["cc"] = list(cc)
        if bcc:
            body["bcc"] = list(bcc)
        if in_reply_to:
            body["inReplyTo"] = {"uid": int(in_reply_to[1]), "folder": in_reply_to[0]}
        if display_name:
            body["displayName"] = display_name
        self._req("POST", f"/mailboxes/{mbx}/send", json=body)

    def set_flags(self, mbx: str, folder: str, uid: int, add: list[str] | None = None,
                  remove: list[str] | None = None) -> None:
        self._req("PATCH", f"{self._base(mbx, folder)}/{int(uid)}",
                  json={"addFlags": list(add or []), "removeFlags": list(remove or [])})

    def move(self, mbx: str, folder: str, uid: int, target: str) -> None:
        self._req("POST", f"{self._base(mbx, folder)}/{int(uid)}/move", json={"targetFolder": target})
