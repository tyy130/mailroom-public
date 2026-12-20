"""Every send and every draft goes through here. Auto-replies also pass guards.check_auto_reply."""
from __future__ import annotations

import logging
import threading
from typing import Callable, Literal

from .config import Rules
from .guards import AutoReplyRequest, check_auto_reply, thread_key
from .hostinger import HostingerError, Message
from .registry import Registry
from .store import Draft, Store

log = logging.getLogger("mailroom.actions")


def reply_subject(subject: str) -> str:
    s = subject.strip()
    return s if s.lower().startswith("re:") else f"Re: {s}"


def _who(msg: Message) -> str:
    return msg.sender.name or msg.sender.address or "unknown sender"


class Actions:
    def __init__(self, registry: Registry, store: Store, rules: Callable[[], Rules], notifier):
        self.registry = registry
        self.store = store
        self.rules = rules
        self.notifier = notifier
        self._auto_lock = threading.Lock()  # check caps + send + record happen as one step

    def _title(self, mailbox: str, msg: Message | None = None) -> str:
        local = mailbox.split("@")[0]
        return f"{local}@ · {_who(msg)}" if msg else f"{local}@"

    # interactive -------------------------------------------------------
    def send_interactive(self, mailbox: str, to: list[str], subject: str, body: str, cc: list[str] | None = None,
                         reply_to_uid: int | None = None, folder: str = "INBOX") -> str:
        mailbox = mailbox.lower()
        client, rid = self.registry.client_for(mailbox)
        reply = (folder, int(reply_to_uid)) if reply_to_uid is not None else None
        client.send(rid, to=list(to), subject=subject, text=body, cc=list(cc or []), in_reply_to=reply)
        key = f"{mailbox}:{reply_to_uid}" if reply_to_uid is not None else f"{mailbox}:new"
        self.store.record_send(mailbox, ", ".join(to), subject, key, rule=None, endpoint="interactive")
        self.notifier.send(self._title(mailbox), f"Sent to {', '.join(to)}: {subject}", "low")
        return "sent"

    def reply_interactive(self, mailbox: str, uid: int, body: str, folder: str = "INBOX") -> str:
        mailbox = mailbox.lower()
        client, rid = self.registry.client_for(mailbox)
        msg = client.get_message(rid, folder, uid)
        reply_to = client.get_guard_headers(rid, folder, uid).reply_to
        usable = reply_to and "@" in reply_to and "," not in reply_to and not reply_to.startswith("<")
        to = reply_to if usable else msg.sender.address
        return self.send_interactive(mailbox, [to], reply_subject(msg.subject), body, reply_to_uid=uid, folder=folder)

    # drafts ------------------------------------------------------------
    def propose_draft(self, mailbox: str, folder: str, uid: int, body: str, reason: str,
                      summary: str = "", source: Literal["watcher", "interactive"] = "watcher") -> Draft:
        mailbox = mailbox.lower()
        client, rid = self.registry.client_for(mailbox)
        msg = client.get_message(rid, folder, uid)
        d = self.store.add_draft(mailbox, folder, uid, to=msg.sender.address, subject=reply_subject(msg.subject),
                                 body=body, reason=reason, source=source)
        base = self.notifier.action_base
        actions = [] if not base else [
            {"action": "http", "label": "Send", "url": f"{base}/act/{d.id}/{d.nonce}/send", "method": "POST",
             "clear": True},
            {"action": "http", "label": "Ignore", "url": f"{base}/act/{d.id}/{d.nonce}/ignore", "method": "POST",
             "clear": True},
            {"action": "view", "label": "Open", "url": f"{base}/draft/{d.id}/{d.nonce}"},
        ]
        line = f"{msg.subject} — {summary}" if summary else f"{msg.subject} — draft reply ready"
        self.notifier.send(self._title(mailbox, msg), line, "default", actions)
        return d

    def _finish(self, d: Draft, status: str) -> str:
        if status == "ignored":
            return "ignored"
        try:
            client, rid = self.registry.client_for(d.mailbox)
            client.send(rid, to=[d.to], subject=d.subject, text=d.body, in_reply_to=(d.folder, d.uid))
        except HostingerError as e:
            if 400 <= e.status < 500 and e.status != 429:
                log.warning("approved draft %s rejected by Hostinger (%s)", d.id, e.status)
                self.store.release_draft(d.id)
                return "send failed"
            # Timeout, 5xx, network: Hostinger may have accepted it. Never re-arm the button.
            log.warning("approved draft %s: send outcome unknown (%s)", d.id, e.code or e.status)
            self.store.set_status(d.id, "unknown")
            return "send status unknown, check the Sent folder"
        except LookupError:
            self.store.release_draft(d.id)
            return "send failed"
        except Exception as e:  # noqa: BLE001
            log.warning("approved draft %s: send outcome unknown (%s)", d.id, type(e).__name__)
            self.store.set_status(d.id, "unknown")
            return "send status unknown, check the Sent folder"
        self.store.record_send(d.mailbox, d.to, d.subject, f"{d.mailbox}:{d.uid}", rule=None, endpoint="approved")
        return "sent"

    def approve(self, draft_id: str, nonce: str) -> str:
        d = self.store.claim_draft(draft_id, nonce, "sent")
        return self._finish(d, "sent") if d else "already handled"

    def ignore(self, draft_id: str, nonce: str) -> str:
        d = self.store.claim_draft(draft_id, nonce, "ignored")
        return "ignored" if d else "already handled"

    # watcher -----------------------------------------------------------
    def auto_reply(self, mailbox: str, folder: str, uid: int, body: str, rule_name: str,
                   summary: str = "", extra_reasons: tuple[str, ...] = ()) -> Literal["sent", "drafted", "unknown"]:
        mailbox = mailbox.lower()
        client, rid = self.registry.client_for(mailbox)
        msg = client.get_message(rid, folder, uid)
        headers = client.get_guard_headers(rid, folder, uid)
        rules = self.rules()
        mrules = rules.for_mailbox(mailbox)
        key = thread_key(mailbox, msg, headers)
        subject = reply_subject(msg.subject)
        with self._auto_lock:
            req = AutoReplyRequest(
                mailbox=mailbox, rules=mrules, rule_name=rule_name, msg=msg, headers=headers, body=body,
                own_addresses=self.registry.own_addresses(),
                sends_today_mailbox=self.store.auto_sends_today(mailbox),
                sends_today_global=self.store.auto_sends_today(None), global_cap=rules.global_daily_cap,
                last_thread_send=self.store.last_auto_send_to_thread(key), now=self.store.now(),
                last_sender_send=self.store.last_auto_send_to_sender(msg.sender.address),
            )
            reasons = list(extra_reasons) + check_auto_reply(req)
            if not reasons:
                # Count it before sending: a timeout after Hostinger accepted it must still count.
                send_id = self.store.record_send(mailbox, msg.sender.address, subject, key, rule=rule_name,
                                                 endpoint="watcher", triage_uid=uid)
                try:
                    client.send(rid, to=[msg.sender.address], subject=subject, text=body, in_reply_to=(folder, uid))
                except HostingerError as e:
                    if 400 <= e.status < 500 and e.status != 429:
                        self.store.delete_send(send_id)
                        reasons = [f"send_rejected_{e.status}"]
                    else:
                        log.warning("auto-reply outcome unknown for %s uid %s", mailbox, uid)
                        self.notifier.send(self._title(mailbox, msg), f"Auto-reply to {msg.subject}: outcome "
                                           "unknown, check the Sent folder", "default")
                        return "unknown"
        if reasons:
            self.propose_draft(mailbox, folder, uid, body, "auto refused: " + ",".join(reasons), summary)
            return "drafted"
        self.notifier.send(self._title(mailbox, msg), f"Auto-replied ({rule_name}): {msg.subject}", "low")
        return "sent"

    def classify(self, mailbox: str, folder: str, uid: int, label: Literal["ignore", "fyi", "needs_you"],
                 summary: str) -> None:
        mailbox = mailbox.lower()
        if label not in ("ignore", "fyi", "needs_you"):
            raise ValueError("label must be ignore, fyi or needs_you")
        client, rid = self.registry.client_for(mailbox)
        mrules = self.rules().for_mailbox(mailbox)
        if label != "ignore":
            msg = client.get_message(rid, folder, uid)
            if label == "needs_you":
                self.notifier.send(self._title(mailbox, msg), f"{msg.subject} — {summary}", "high")
            elif mrules.fyi_alerts:
                self.notifier.send(self._title(mailbox, msg), f"{msg.subject} — {summary}", "low")
        if mrules.mark_seen:
            client.set_flags(rid, folder, uid, add=["\\Seen"])
