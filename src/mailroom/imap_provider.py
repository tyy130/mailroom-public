"""IMAP (read) + SMTP (send) provider with the same methods as HostingerClient.

`mbx` arguments are the account's own address; one provider serves exactly one mailbox.
"""
from __future__ import annotations

import base64
import datetime as dt
import imaplib
import logging
import smtplib
import ssl
import threading
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formataddr, formatdate, getaddresses, make_msgid

from imapclient import IMAPClient
from imapclient.exceptions import IMAPClientError, LoginError
from imapclient.imapclient import SENT

from .accounts import Account
from .errors import AuthError, MailError
from .hostinger import (TEXT_LIMIT, Address, MailboxRef, Message, decode_mime, guard_headers_from_bytes,
                        html_to_text)

log = logging.getLogger("mailroom.imap")

MAX_READ = 10 * 1024 * 1024
TOO_LARGE = "(message too large to read here; open it in your mail app)"
_FLAG_KEYS = {"\\seen": "SEEN", "\\flagged": "FLAGGED", "\\answered": "ANSWERED"}
_TEXT_KEYS = {"subject": "SUBJECT", "from": "FROM", "to": "TO", "cc": "CC", "body": "BODY", "text": "TEXT"}
_SENT_NAMES = ("Sent", "Sent Items", "Sent Messages", "INBOX.Sent")


def _addrs(value) -> list[Address]:
    if not value:
        return []
    return [Address(decode_mime(n), a.strip().lower()) for n, a in getaddresses([str(value)]) if "@" in a]


def _message(uid: int, folder: str, header: bytes, flags, attachments=None) -> Message:
    h = BytesParser(policy=policy.compat32).parsebytes(header, headersonly=True)
    sender = (_addrs(h.get("From")) or [Address("", "")])[0]
    return Message(uid=int(uid), folder=folder, date=str(h.get("Date") or ""),
                   subject=decode_mime(h.get("Subject")), sender=sender, to=_addrs(h.get("To")),
                   cc=_addrs(h.get("Cc")), message_id=(str(h.get("Message-ID")).strip() if h.get("Message-ID") else None),
                   in_reply_to=(str(h.get("In-Reply-To")).strip() if h.get("In-Reply-To") else None),
                   unseen=b"\\Seen" not in tuple(flags or ()), attachments=attachments or [])


class ImapSmtpProvider:
    def __init__(self, account: Account, password: str, imap_factory=IMAPClient, smtp_factory=None, timeout=20):
        self.account = account
        self._pw = password
        self._imap_factory = imap_factory
        self._smtp_factory = smtp_factory
        self._timeout = timeout
        self._lock = threading.RLock()
        self._conn = None

    def __repr__(self) -> str:  # never show the password
        return f"ImapSmtpProvider({self.account.address}, <password hidden>)"

    # ---- IMAP plumbing ----
    def _user(self) -> str:
        return self.account.username or self.account.address

    def _connect(self):
        s = self.account.imap
        try:
            c = self._imap_factory(s.host, port=s.port, ssl=(s.security == "ssl"), timeout=self._timeout)
            if s.security == "starttls":
                c.starttls(ssl.create_default_context())
            if self._pw.isascii() and self._user().isascii():
                c.login(self._user(), self._pw)
            else:   # LOGIN is ASCII-only; AUTHENTICATE PLAIN carries UTF-8
                c.plain_login(self._user(), self._pw)
        except (LoginError, UnicodeError):
            raise AuthError("login rejected", "AUTH", 401) from None
        except (OSError, IMAPClientError, imaplib.IMAP4.error) as e:
            if "auth" in str(e).lower() or "login" in str(e).lower():
                raise AuthError("login rejected", "AUTH", 401) from None
            raise MailError(f"IMAP unreachable: {type(e).__name__}", "ERR_NETWORK") from None
        return c

    def _run(self, fn):
        with self._lock:
            for attempt in (1, 2):
                if self._conn is None:
                    self._conn = self._connect()
                try:
                    return fn(self._conn)
                except (OSError, imaplib.IMAP4.abort) as e:
                    self._drop()
                    if attempt == 2:
                        raise MailError(f"IMAP connection lost: {type(e).__name__}", "ERR_NETWORK") from None
                except LookupError:
                    raise
                except (IMAPClientError, imaplib.IMAP4.error) as e:
                    raise MailError(f"IMAP error: {type(e).__name__}", "IMAP_ERROR", 400) from None

    def _drop(self):
        c, self._conn = self._conn, None
        if c is not None:
            try:
                c.logout()
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        with self._lock:
            self._drop()

    # ---- reading ----
    def me(self) -> tuple[str, list[MailboxRef]]:
        self._run(lambda c: None)
        return self.account.id, [MailboxRef(self.account.address, self.account.address)]

    def uidvalidity(self, mbx: str, folder: str = "INBOX") -> int:
        return int(self._run(lambda c: c.folder_status(folder, ["UIDVALIDITY"]))[b"UIDVALIDITY"])

    def _headers(self, c, folder: str, uids: list[int]) -> list[Message]:
        if not uids:
            return []
        data = c.fetch(uids, ["FLAGS", "BODY.PEEK[HEADER]"])
        return [_message(u, folder, d[b"BODY[HEADER]"], d.get(b"FLAGS")) for u, d in data.items()]

    def list_messages(self, mbx: str, folder: str = "INBOX", per_page: int = 10, sort: str = "-uid",
                      page: int = 1) -> list[Message]:
        def go(c):
            c.select_folder(folder, readonly=True)
            uids = sorted(c.search("ALL"), reverse=(sort == "-uid"))
            chosen = uids[(page - 1) * per_page: page * per_page]
            msgs = self._headers(c, folder, chosen)
            return sorted(msgs, key=lambda m: m.uid, reverse=(sort == "-uid"))
        return self._run(go)

    def search(self, mbx: str, folder: str, criteria: dict) -> list[Message]:
        crit: list = []
        start = None
        for k, v in criteria.items():
            k = k.lower()
            if k == "uid":
                lo, _, hi = str(v).partition(":")
                start = int(lo)
                crit += ["UID", f"{int(lo)}:{'*' if hi in ('', '*') else int(hi)}"]
            elif k in ("since", "before"):
                crit += [k.upper(), dt.date.fromisoformat(str(v))]
            elif k in _TEXT_KEYS:
                crit += [_TEXT_KEYS[k], str(v)]
            elif k == "flags":
                for f in (v if isinstance(v, list) else [v]):
                    if str(f).lower() not in _FLAG_KEYS:
                        raise ValueError(f"unsupported flag: {f}")
                    crit.append(_FLAG_KEYS[str(f).lower()])
            else:
                raise ValueError(f"unsupported search key: {k}")

        def go(c):
            c.select_folder(folder, readonly=True)
            uids = sorted(c.search(crit or "ALL"), reverse=True)
            if start is not None:
                uids = [u for u in uids if u >= start]   # "N:*" always includes the top UID
            return sorted(self._headers(c, folder, uids[:100]), key=lambda m: -m.uid)
        return self._run(go)

    def _full(self, c, folder: str, uid: int, readonly=True):
        c.select_folder(folder, readonly=readonly)
        d = c.fetch([int(uid)], ["FLAGS", "RFC822.SIZE", "BODY.PEEK[HEADER]"]).get(int(uid))
        if not d:
            raise LookupError("message not found")
        raw = None
        if int(d.get(b"RFC822.SIZE") or 0) <= MAX_READ:
            raw = c.fetch([int(uid)], ["BODY.PEEK[]"])[int(uid)][b"BODY[]"]
        return d, raw

    def get_message(self, mbx: str, folder: str, uid: int) -> Message:
        def go(c):
            d, raw = self._full(c, folder, uid)
            atts = []
            if raw:
                m = BytesParser(policy=policy.default).parsebytes(raw)
                atts = [{"filename": p.get_filename()} for p in m.iter_attachments() if p.get_filename()]
            return _message(uid, folder, d[b"BODY[HEADER]"], d.get(b"FLAGS"), atts)
        return self._run(go)

    def get_text(self, mbx: str, folder: str, uid: int) -> str:
        def go(c):
            _, raw = self._full(c, folder, uid)
            return raw
        raw = self._run(go)
        if raw is None:
            return TOO_LARGE
        m = BytesParser(policy=policy.default).parsebytes(raw)
        part = m.get_body(("plain",))
        text = part.get_content().strip() if part else ""
        if not text:
            h = m.get_body(("html",))
            text = html_to_text(h.get_content()) if h else ""
        return text[:TEXT_LIMIT]

    def get_guard_headers(self, mbx: str, folder: str, uid: int):
        def go(c):
            c.select_folder(folder, readonly=True)
            d = c.fetch([int(uid)], ["BODY.PEEK[HEADER]"]).get(int(uid))
            if not d:
                raise LookupError("message not found")
            return d[b"BODY[HEADER]"]
        return guard_headers_from_bytes(self._run(go))

    # ---- changing ----
    def set_flags(self, mbx: str, folder: str, uid: int, add=None, remove=None) -> None:
        def go(c):
            c.select_folder(folder)
            if add:
                c.add_flags([int(uid)], list(add))
            if remove:
                c.remove_flags([int(uid)], list(remove))
        self._run(go)

    def move(self, mbx: str, folder: str, uid: int, target: str) -> None:
        def go(c):
            c.select_folder(folder)
            if c.has_capability("MOVE"):
                c.move([int(uid)], target)
            else:
                c.copy([int(uid)], target)
                c.add_flags([int(uid)], [b"\\Deleted"])
                c.expunge([int(uid)])
        self._run(go)

    # ---- sending ----
    def _smtp(self):
        s = self.account.smtp
        ctx = ssl.create_default_context()
        if self._smtp_factory:
            return self._smtp_factory(s.host, s.port, timeout=self._timeout, context=ctx)
        if s.security == "ssl":
            return smtplib.SMTP_SSL(s.host, s.port, timeout=self._timeout, context=ctx)
        conn = smtplib.SMTP(s.host, s.port, timeout=self._timeout)
        if s.security == "starttls":
            conn.ehlo()
            conn.starttls(context=ctx)
        return conn

    def _smtp_login(self, conn) -> None:
        user, pw = self._user(), self._pw
        if pw.isascii() and user.isascii():
            conn.login(user, pw)
            return
        # smtplib's AUTH is ASCII-only; send AUTH PLAIN with UTF-8 ourselves.
        token = base64.b64encode(b"\0" + user.encode() + b"\0" + pw.encode()).decode()
        code, _ = conn.docmd("AUTH", "PLAIN " + token)
        if code != 235:
            raise smtplib.SMTPAuthenticationError(code, b"authentication failed")

    def _original_ids(self, folder: str, uid: int) -> tuple[str | None, str | None]:
        def go(c):
            c.select_folder(folder, readonly=True)
            d = c.fetch([int(uid)], ["BODY.PEEK[HEADER]"]).get(int(uid))
            if not d:
                raise LookupError("message not found")
            return d[b"BODY[HEADER]"]
        h = BytesParser(policy=policy.compat32).parsebytes(self._run(go), headersonly=True)
        mid = str(h.get("Message-ID")).strip() if h.get("Message-ID") else None
        refs = " ".join(str(h.get("References") or "").split()) or None
        return mid, refs

    def send(self, mbx: str, to: list[str], subject: str, text: str, cc: list[str] | None = None,
             bcc: list[str] | None = None, in_reply_to: tuple[str, int] | None = None,
             display_name: str | None = None, html: str | None = None) -> None:
        addr = self.account.address
        msg = EmailMessage()
        msg["From"] = formataddr((display_name or self.account.display_name or "", addr))
        msg["To"] = ", ".join(to)
        if cc:
            msg["Cc"] = ", ".join(cc)
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain=addr.split("@")[1])
        if in_reply_to:
            try:
                mid, refs = self._original_ids(*in_reply_to)
            except AuthError:
                raise
            except MailError as e:   # nothing has been sent yet: a clear failure, never "unknown"
                raise MailError(f"could not read the original: {e}", e.code or "IMAP_ERROR", 400) from None
            if mid:
                msg["In-Reply-To"] = mid
                msg["References"] = f"{refs} {mid}" if refs else mid
        msg.set_content(text)
        if html:
            msg.add_alternative(html, subtype="html")
        rcpts = list(to) + list(cc or []) + list(bcc or [])

        try:
            conn = self._smtp()
            conn.ehlo()
            self._smtp_login(conn)
        except (smtplib.SMTPAuthenticationError, UnicodeError):
            raise AuthError("SMTP login rejected", "AUTH", 401) from None
        except Exception as e:  # noqa: BLE001 - nothing was sent yet
            raise MailError(f"SMTP unreachable: {type(e).__name__}", "SMTP_UNREACHABLE", 400) from None
        try:
            conn.send_message(msg, from_addr=addr, to_addrs=rcpts)
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused):
            raise MailError("SMTP refused the message", "SMTP_REFUSED", 400) from None
        except smtplib.SMTPResponseException as e:
            if e.smtp_code >= 400:
                raise MailError("SMTP refused the message", "SMTP_REFUSED", 400) from None
            raise MailError("SMTP outcome unknown", "SMTP_UNKNOWN", 0) from None
        except Exception as e:  # noqa: BLE001 - may have been accepted
            raise MailError(f"SMTP outcome unknown: {type(e).__name__}", "SMTP_UNKNOWN", 0) from None
        finally:
            try:
                conn.quit()
            except Exception:  # noqa: BLE001
                pass

        if in_reply_to:
            try:
                self.set_flags(addr, in_reply_to[0], in_reply_to[1], add=["\\Answered"])
            except Exception as e:  # noqa: BLE001
                log.warning("could not flag original as answered: %s", type(e).__name__)
        if self.account.imap.host != "imap.gmail.com":
            try:
                self._run(lambda c: self._append_sent(c, msg))
            except Exception as e:  # noqa: BLE001
                log.warning("could not save a copy to Sent: %s", type(e).__name__)

    def _append_sent(self, c, msg: EmailMessage) -> None:
        folder = c.find_special_folder(SENT)
        if not folder:
            names = {f[2] for f in c.list_folders()}
            folder = next((n for n in _SENT_NAMES if n in names), None)
        if not folder:
            log.info("no Sent folder found; copy not saved")
            return
        c.append(folder, msg.as_bytes(), flags=[b"\\Seen"], msg_time=dt.datetime.now(dt.timezone.utc))
