"""SQLite state: seen UIDs, drafts (with single-use action nonces) and the send audit log."""
from __future__ import annotations

import secrets
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Literal

NONCE_TTL = timedelta(hours=72)
PENDING_TTL = timedelta(days=7)
RESOLVED_TTL = timedelta(days=30)
SENDS_TTL = timedelta(days=90)
DRAFT_CAP = 2000
TRIAGE_CAP = 5000


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class Draft:
    id: str
    nonce: str
    mailbox: str
    folder: str
    uid: int
    to: str
    subject: str
    body: str
    reason: str
    source: str
    status: str
    created_at: datetime


SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (mailbox TEXT PRIMARY KEY, uid INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS uidvalidity (mailbox TEXT PRIMARY KEY, value INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS drafts (
  id TEXT PRIMARY KEY, nonce TEXT NOT NULL, mailbox TEXT NOT NULL, folder TEXT NOT NULL,
  uid INTEGER NOT NULL, to_addr TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
  reason TEXT NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL,
  created_at REAL NOT NULL, resolved_at REAL
);
CREATE INDEX IF NOT EXISTS drafts_status ON drafts(status, created_at);
CREATE TABLE IF NOT EXISTS sends (
  id INTEGER PRIMARY KEY AUTOINCREMENT, mailbox TEXT NOT NULL, to_addr TEXT NOT NULL,
  subject TEXT NOT NULL, thread_key TEXT NOT NULL, rule TEXT, endpoint TEXT NOT NULL, at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sends_at ON sends(at);
CREATE INDEX IF NOT EXISTS sends_thread ON sends(thread_key, at);
CREATE INDEX IF NOT EXISTS sends_to ON sends(to_addr, at);
CREATE TABLE IF NOT EXISTS handled (mailbox TEXT NOT NULL, uid INTEGER NOT NULL, outcome TEXT NOT NULL,
  at REAL NOT NULL, PRIMARY KEY (mailbox, uid));
CREATE TABLE IF NOT EXISTS triage_pending (
  mailbox TEXT NOT NULL, uid INTEGER NOT NULL, queued_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  retry_at REAL NOT NULL DEFAULT 0, error TEXT, alerted INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (mailbox, uid)
);
"""


class Store:
    def __init__(self, db_path: Path, now: Callable[[], datetime] = utcnow):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._now = now
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._db.executescript(SCHEMA)

    def now(self) -> datetime:
        return self._now()

    def _ts(self, dt: datetime | None = None) -> float:
        return (dt or self._now()).timestamp()

    def _q(self, sql: str, args=()) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, args)

    # seen
    def get_seen(self, mailbox: str) -> int | None:
        r = self._q("SELECT uid FROM seen WHERE mailbox=?", (mailbox,)).fetchone()
        return r["uid"] if r else None

    def get_uidvalidity(self, mailbox: str) -> int | None:
        r = self._q("SELECT value FROM uidvalidity WHERE mailbox=?", (mailbox.lower(),)).fetchone()
        return r[0] if r else None

    def set_uidvalidity(self, mailbox: str, value: int) -> None:
        self._q("INSERT INTO uidvalidity(mailbox, value) VALUES(?, ?) ON CONFLICT(mailbox) DO UPDATE SET value=excluded.value",
                (mailbox.lower(), int(value)))

    def set_seen(self, mailbox: str, uid: int) -> None:
        self._q("INSERT INTO seen(mailbox, uid) VALUES(?, ?) ON CONFLICT(mailbox) DO UPDATE SET uid=excluded.uid",
                (mailbox, int(uid)))

    def reset_mailbox_tracking(self, mailbox: str, validity: int, top_uid: int) -> None:
        """UIDs belong to one mailbox epoch; never retry IDs from a rebuilt inbox."""
        address = mailbox.lower()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("DELETE FROM handled WHERE mailbox=?", (address,))
                self._db.execute("DELETE FROM triage_pending WHERE mailbox=?", (address,))
                self._db.execute("INSERT OR REPLACE INTO uidvalidity(mailbox,value) VALUES(?,?)", (address, validity))
                self._db.execute("INSERT OR REPLACE INTO seen(mailbox,uid) VALUES(?,?)", (address, top_uid))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    # durable triage queue
    def enqueue_triage(self, messages: list[dict]) -> None:
        """Advance the polling cursor only once the corresponding IDs are durable."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                count = self._db.execute("SELECT COUNT(*) FROM triage_pending").fetchone()[0]
                for m in messages:
                    mailbox, uid = m["mailbox"].lower(), int(m["uid"])
                    known = self._db.execute("SELECT 1 FROM handled WHERE mailbox=? AND uid=? UNION ALL "
                                             "SELECT 1 FROM triage_pending WHERE mailbox=? AND uid=?",
                                             (mailbox, uid, mailbox, uid)).fetchone()
                    if not known:
                        if count >= TRIAGE_CAP:
                            break
                        self._db.execute("INSERT INTO triage_pending(mailbox,uid,queued_at) VALUES(?,?,?)",
                                         (mailbox, uid, self._ts()))
                        count += 1
                    self._db.execute("INSERT INTO seen(mailbox,uid) VALUES(?,?) ON CONFLICT(mailbox) "
                                     "DO UPDATE SET uid=MAX(seen.uid,excluded.uid)", (mailbox, uid))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def due_triage(self, mailboxes: list[str], now: float, limit: int) -> list[dict]:
        if not mailboxes:
            return []
        placeholders = ",".join("?" for _ in mailboxes)
        rows = self._q(f"SELECT mailbox,uid,attempts FROM triage_pending WHERE mailbox IN ({placeholders}) "
                       "AND retry_at<=? ORDER BY queued_at,mailbox,uid LIMIT ?", (*mailboxes, now, limit)).fetchall()
        return [dict(row) for row in rows]

    def defer_triage(self, messages: list[dict], error: str, retry_at: float) -> None:
        with self._lock:
            self._db.executemany("UPDATE triage_pending SET attempts=attempts+1,error=?,retry_at=? WHERE mailbox=? AND uid=?",
                                 [(error, retry_at, m["mailbox"], m["uid"]) for m in messages])

    def triage_provider_backoff(self, errors: frozenset[str]) -> float:
        marks = ",".join("?" for _ in errors)
        row = self._q(f"SELECT MAX(retry_at) FROM triage_pending WHERE error IN ({marks})", tuple(errors)).fetchone()
        return row[0] or 0

    def retry_triage_now(self) -> None:
        self._q("UPDATE triage_pending SET retry_at=0")

    def triage_status(self) -> dict:
        count = self._q("SELECT COUNT(*) FROM triage_pending").fetchone()[0]
        failure = self._q("SELECT error,retry_at,attempts FROM triage_pending WHERE error IS NOT NULL "
                          "ORDER BY attempts DESC,retry_at DESC LIMIT 1").fetchone()
        return {"pending": count, "error": failure["error"] if failure else None,
                "retry_at": failure["retry_at"] if failure else 0, "attempts": failure["attempts"] if failure else 0}

    def claim_triage_alert(self, urgent: bool = False) -> bool:
        """One notification during a failure episode, including after a restart."""
        with self._lock:
            attempts, alerted = self._db.execute("SELECT MAX(attempts),MAX(alerted) FROM triage_pending WHERE error IS NOT NULL").fetchone()
            if attempts is None or alerted or (attempts < 2 and not urgent):
                return False
            self._db.execute("UPDATE triage_pending SET alerted=1 WHERE error IS NOT NULL")
            return True

    def discard_triage_account(self, mailbox: str, domain: bool = False) -> None:
        if domain:
            self._q("DELETE FROM triage_pending WHERE substr(mailbox,instr(mailbox,'@')+1)=?", (mailbox.lower(),))
        else:
            self._q("DELETE FROM triage_pending WHERE mailbox=?", (mailbox.lower(),))

    def _finish_queued(self, mailbox: str, uid: int, outcome: str) -> None:
        """Inside an existing transaction, complete an item only if it was queued."""
        mailbox = mailbox.lower()
        if self._db.execute("DELETE FROM triage_pending WHERE mailbox=? AND uid=?", (mailbox, uid)).rowcount:
            self._db.execute("INSERT OR REPLACE INTO handled(mailbox,uid,outcome,at) VALUES(?,?,?,?)",
                             (mailbox, uid, outcome, self._ts()))

    # drafts
    def _draft(self, r: sqlite3.Row) -> Draft:
        return Draft(id=r["id"], nonce=r["nonce"], mailbox=r["mailbox"], folder=r["folder"], uid=r["uid"],
                     to=r["to_addr"], subject=r["subject"], body=r["body"], reason=r["reason"],
                     source=r["source"], status=r["status"],
                     created_at=datetime.fromtimestamp(r["created_at"], timezone.utc))

    def add_draft(self, mailbox: str, folder: str, uid: int, to: str, subject: str, body: str, reason: str,
                  source: Literal["watcher", "interactive"]) -> Draft:
        did, nonce = uuid.uuid4().hex, secrets.token_urlsafe(16)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("INSERT INTO drafts(id, nonce, mailbox, folder, uid, to_addr, subject, body, reason, source, status,"
                                 " created_at) VALUES(?,?,?,?,?,?,?,?,?,?, 'pending', ?)",
                                 (did, nonce, mailbox, folder, int(uid), to, subject, body, reason, source, self._ts()))
                if source == "watcher" and folder == "INBOX":
                    self._finish_queued(mailbox, uid, "draft")
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return self.get_draft(did)

    def get_draft(self, id: str) -> Draft | None:
        r = self._q("SELECT * FROM drafts WHERE id=?", (id,)).fetchone()
        return self._draft(r) if r else None

    def list_drafts(self, status: str = "pending", mailbox: str | None = None) -> list[Draft]:
        if mailbox:
            rows = self._q("SELECT * FROM drafts WHERE status=? AND mailbox=? ORDER BY created_at",
                           (status, mailbox)).fetchall()
        else:
            rows = self._q("SELECT * FROM drafts WHERE status=? ORDER BY created_at", (status,)).fetchall()
        return [self._draft(r) for r in rows]

    def count_drafts(self) -> int:
        return self._q("SELECT COUNT(*) FROM drafts").fetchone()[0]

    def update_draft_body(self, id: str, body: str) -> None:
        cur = self._q("UPDATE drafts SET body=? WHERE id=? AND status='pending'", (body, id))
        if cur.rowcount != 1:
            raise ValueError("draft not found or already handled")

    def claim_draft(self, id: str, nonce: str, new_status: Literal["sent", "ignored"]) -> Draft | None:
        cutoff = self._ts(self._now() - NONCE_TTL)
        cur = self._q("UPDATE drafts SET status=?, resolved_at=? WHERE id=? AND nonce=? AND status='pending'"
                      " AND created_at > ?", (new_status, self._ts(), id, nonce, cutoff))
        return self.get_draft(id) if cur.rowcount == 1 else None

    def set_status(self, id: str, status: str) -> None:
        self._q("UPDATE drafts SET status=?, resolved_at=? WHERE id=?", (status, self._ts(), id))

    def release_draft(self, id: str) -> None:
        """Put a claimed draft back to pending (used when the send itself failed)."""
        self._q("UPDATE drafts SET status='pending', resolved_at=NULL WHERE id=?", (id,))

    # sends
    def record_send(self, mailbox: str, to: str, subject: str, thread_key: str, rule: str | None,
                    endpoint: str, *, triage_uid: int | None = None) -> int:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                cur = self._db.execute("INSERT INTO sends(mailbox, to_addr, subject, thread_key, rule, endpoint, at)"
                                       " VALUES(?,?,?,?,?,?,?)", (mailbox.lower(), to, subject, thread_key, rule, endpoint, self._ts()))
                if triage_uid is not None:
                    # An auto-send may be accepted before a crash or lost connection.
                    # Reserve its outcome before sending so retries cannot send it twice.
                    self._finish_queued(mailbox, triage_uid, "auto:outcome_unknown")
                self._db.execute("COMMIT")
                return cur.lastrowid
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def delete_send(self, send_id: int) -> None:
        self._q("DELETE FROM sends WHERE id=?", (send_id,))

    def _local_midnight(self) -> float:
        local = self._now().astimezone()
        return local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()

    def auto_sends_today(self, mailbox: str | None) -> int:
        since = self._local_midnight()
        if mailbox is None:
            return self._q("SELECT COUNT(*) FROM sends WHERE rule IS NOT NULL AND at >= ?", (since,)).fetchone()[0]
        return self._q("SELECT COUNT(*) FROM sends WHERE rule IS NOT NULL AND mailbox=? AND at >= ?",
                       (mailbox.lower(), since)).fetchone()[0]

    def recent_sends(self, limit: int = 20) -> list[dict]:
        rows = self._q("SELECT mailbox, to_addr, subject, rule, at FROM sends ORDER BY at DESC, id DESC LIMIT ?",
                       (int(limit),)).fetchall()
        return [{"mailbox": r["mailbox"], "to": r["to_addr"], "subject": r["subject"], "rule": r["rule"],
                 "auto": r["rule"] is not None, "at": datetime.fromtimestamp(r["at"], timezone.utc)} for r in rows]

    def sends_today(self) -> int:
        return self._q("SELECT COUNT(*) FROM sends WHERE at >= ?", (self._local_midnight(),)).fetchone()[0]

    def last_auto_send_to_thread(self, thread_key: str) -> datetime | None:
        r = self._q("SELECT MAX(at) FROM sends WHERE thread_key=? AND rule IS NOT NULL", (thread_key,)).fetchone()
        return datetime.fromtimestamp(r[0], timezone.utc) if r and r[0] is not None else None

    def last_auto_send_to_sender(self, address: str) -> datetime | None:
        r = self._q("SELECT MAX(at) FROM sends WHERE lower(to_addr)=lower(?) AND rule IS NOT NULL",
                    (address,)).fetchone()
        return datetime.fromtimestamp(r[0], timezone.utc) if r and r[0] is not None else None

    # handled (watcher bookkeeping)
    def mark_handled(self, mailbox: str, uid: int, outcome: str) -> None:
        mailbox = mailbox.lower()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute("INSERT OR REPLACE INTO handled(mailbox, uid, outcome, at) VALUES(?,?,?,?)",
                                 (mailbox, int(uid), outcome, self._ts()))
                self._db.execute("DELETE FROM triage_pending WHERE mailbox=? AND uid=?", (mailbox, int(uid)))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def is_handled(self, mailbox: str, uid: int) -> bool:
        return self._q("SELECT 1 FROM handled WHERE mailbox=? AND uid=?", (mailbox, int(uid))).fetchone() is not None

    # bounds
    def prune(self) -> dict[str, int]:
        now = self._now()
        expired = self._q("UPDATE drafts SET status='ignored', resolved_at=? WHERE status='pending' AND created_at < ?",
                          (self._ts(), self._ts(now - PENDING_TTL))).rowcount
        old = self._q("DELETE FROM drafts WHERE status!='pending' AND resolved_at < ?",
                      (self._ts(now - RESOLVED_TTL),)).rowcount
        over = max(0, self.count_drafts() - DRAFT_CAP)
        capped = 0
        if over:
            capped = self._q("DELETE FROM drafts WHERE id IN (SELECT id FROM drafts WHERE status!='pending'"
                             " ORDER BY created_at LIMIT ?)", (over,)).rowcount
        sends = self._q("DELETE FROM sends WHERE at < ?", (self._ts(now - SENDS_TTL),)).rowcount
        self._q("DELETE FROM handled WHERE at < ?", (self._ts(now - RESOLVED_TTL),))
        return {"drafts_expired": expired, "drafts_deleted": old, "drafts_capped": capped, "sends_deleted": sends}
