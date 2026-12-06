"""Mail accounts: settings in accounts.json (0600), secrets only in the OS keyring."""
from __future__ import annotations

import ipaddress
import json
import os
import threading
from dataclasses import asdict, dataclass, replace
from typing import Literal

from . import keystore
from .config import Paths

MAX_ACCOUNTS = 200


@dataclass(frozen=True)
class ServerSettings:
    host: str
    port: int
    security: Literal["ssl", "starttls", "none"]


@dataclass(frozen=True)
class Account:
    id: str
    kind: Literal["hostinger", "imap"]
    address: str
    display_name: str = ""
    username: str = ""
    imap: ServerSettings | None = None
    smtp: ServerSettings | None = None

    @property
    def secret_key(self) -> str:
        return self.id if self.kind == "hostinger" else f"imap:{self.address}"


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _normalize(a: Account) -> Account:
    if a.kind not in ("hostinger", "imap"):
        raise ValueError("unknown account kind")
    a = replace(a, id=a.id.strip().lower(), address=a.address.strip().lower())
    if a.kind == "imap":
        if not a.imap or not a.smtp:
            raise ValueError("IMAP and SMTP settings are required")
        for s in (a.imap, a.smtp):
            if s.security not in ("ssl", "starttls", "none"):
                raise ValueError("unknown security setting")
            if s.security == "none" and not _is_loopback(s.host):
                raise ValueError("plaintext only allowed on loopback")
            if not (0 < int(s.port) < 65536):
                raise ValueError("bad port")
    return a


def _from_dict(d: dict) -> Account:
    d = dict(d)
    for k in ("imap", "smtp"):
        if d.get(k):
            d[k] = ServerSettings(**d[k])
    return Account(**d)


class AccountStore:
    def __init__(self, paths: Paths):
        self.paths = paths
        self._lock = threading.Lock()

    @property
    def _file(self):
        return self.paths.config_dir / "accounts.json"

    def _read(self) -> list[Account]:
        if not self._file.exists():
            return []
        raw = json.loads(self._file.read_text())
        return [_from_dict(d) for d in raw.get("accounts", [])]

    def _write(self, accounts: list[Account]) -> None:
        self.paths.ensure()
        tmp = self._file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump({"version": 1, "accounts": [asdict(a) for a in accounts]}, fh, indent=2)
        os.replace(tmp, self._file)

    def list(self) -> list[Account]:
        with self._lock:
            return self._read()

    def get(self, id: str) -> Account | None:
        id = id.strip().lower()
        return next((a for a in self.list() if a.id == id), None)

    def add(self, account: Account, secret: str) -> Account:
        account = _normalize(account)
        with self._lock:
            accounts = [a for a in self._read() if a.id != account.id]
            if len(accounts) >= MAX_ACCOUNTS:
                raise ValueError("too many accounts")
            keystore.set_secret(account.secret_key, secret)
            self._write(accounts + [account])
        return account

    def update(self, account: Account) -> Account:
        account = _normalize(account)
        with self._lock:
            accounts = self._read()
            if not any(a.id == account.id for a in accounts):
                raise LookupError("account not found")
            self._write([account if a.id == account.id else a for a in accounts])
        return account

    def set_secret(self, account: Account, secret: str) -> None:
        keystore.set_secret(account.secret_key, secret)

    def remove(self, id: str) -> None:
        id = id.strip().lower()
        with self._lock:
            accounts = self._read()
            gone = [a for a in accounts if a.id == id]
            self._write([a for a in accounts if a.id != id])
        for a in gone:
            keystore.delete_secret(a.secret_key)
            if a.kind == "hostinger":
                keystore._write_domains(self.paths, [d for d in keystore.list_domains(self.paths) if d != a.id])

    def secret(self, account: Account) -> str | None:
        return keystore.get_secret(account.secret_key)

    def migrate_domains(self) -> None:
        """Each domain from the pre-accounts layout becomes a hostinger account (idempotent)."""
        with self._lock:
            accounts = self._read()
            have = {a.id for a in accounts}
            new = [Account(id=d, kind="hostinger", address=d) for d in keystore.list_domains(self.paths)
                   if d not in have]
            if new:
                self._write(accounts + new)
