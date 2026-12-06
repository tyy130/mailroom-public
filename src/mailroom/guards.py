"""Code-enforced checks every auto-reply must pass. Pure functions, no I/O.

The model decides whether a message fits a rule's `when`; these checks bound
the damage when it decides wrong.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from .config import MailboxRules
from .hostinger import GuardHeaders, Message

MAX_BODY = 4000
_AUTH_FAIL = re.compile(r"\b(dmarc|spf|dkim)=(fail|permerror)\b", re.I)
_ROBOT = re.compile(r"^(no-?reply|do-?not-?reply|mailer-daemon|postmaster|bounces?)([+.\-].*)?$", re.I)


def thread_key(mailbox: str, msg: Message, headers: GuardHeaders) -> str:
    if headers.references:
        first = headers.references.split()
        if first:
            return first[0]
    if msg.in_reply_to:
        return msg.in_reply_to.strip()
    if msg.message_id:
        return msg.message_id.strip()
    return f"{mailbox}:{msg.uid}"


@dataclass(frozen=True)
class AutoReplyRequest:
    mailbox: str
    rules: MailboxRules
    rule_name: str
    msg: Message
    headers: GuardHeaders
    body: str
    own_addresses: set[str]
    sends_today_mailbox: int
    sends_today_global: int
    global_cap: int
    last_thread_send: datetime | None
    now: datetime
    last_sender_send: datetime | None = None


def sender_matches(address: str, allowed: list[str] | str) -> bool:
    if allowed == "any":
        return True
    address = address.lower()
    domain = address.rpartition("@")[2]
    for a in allowed:
        a = a.lower()
        if "@" in a:
            if address == a:
                return True
        elif domain == a or domain.endswith("." + a):
            return True
    return False


def is_robot(address: str) -> bool:
    local = address.rpartition("@")[0]
    return not local or bool(_ROBOT.match(local))


def check_auto_reply(req: AutoReplyRequest) -> list[str]:
    reasons: list[str] = []
    sender = req.msg.sender.address.lower()
    h = req.headers

    if req.rules.mode != "auto":
        reasons.append("mode_not_auto")
    rule = next((r for r in req.rules.auto_rules if r.name == req.rule_name), None)
    if rule is None:
        reasons.append("unknown_rule")
    elif sender and not sender_matches(sender, rule.senders):
        reasons.append("sender_not_allowed")
    if h.reply_to and h.reply_to.lower() != sender:
        reasons.append("reply_to_mismatch")
    if h.list_id:
        reasons.append("list_mail")
    if h.auto_submitted and h.auto_submitted.strip().lower() != "no":
        reasons.append("auto_submitted")
    if h.precedence and h.precedence.strip().lower() in ("bulk", "list", "junk"):
        reasons.append("bulk_precedence")
    if h.auth_results and _AUTH_FAIL.search(h.auth_results):
        reasons.append("auth_failed")
    if is_robot(sender):
        reasons.append("robot_sender")
    if sender in {a.lower() for a in req.own_addresses}:
        reasons.append("own_mailbox")
    if req.last_thread_send is not None and \
            req.now - req.last_thread_send < timedelta(hours=req.rules.thread_cooldown_hours):
        reasons.append("thread_cooldown")
    if req.last_sender_send is not None and \
            req.now - req.last_sender_send < timedelta(hours=req.rules.thread_cooldown_hours):
        reasons.append("sender_cooldown")
    if req.sends_today_mailbox >= req.rules.daily_auto_cap:
        reasons.append("mailbox_cap")
    if req.sends_today_global >= req.global_cap:
        reasons.append("global_cap")
    if len(req.body) > MAX_BODY:
        reasons.append("too_long")
    return reasons
