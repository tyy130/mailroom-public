"""Which mailboxes exist, and which account's client serves each one (Hostinger token or IMAP/SMTP login)."""
from __future__ import annotations

import logging
import threading
from typing import Callable

from . import keystore
from .accounts import Account, AccountStore
from .config import Paths
from .errors import AuthError, MailError
from .hostinger import HostingerClient, MailboxRef

log = logging.getLogger("mailroom.registry")


def _default_imap_factory(account: Account, password: str):
    from .imap_provider import ImapSmtpProvider
    return ImapSmtpProvider(account, password)


class Registry:
    def __init__(self, paths: Paths, client_factory: Callable[[str], HostingerClient] = HostingerClient,
                 token_getter: Callable[[str], str | None] = keystore.get_secret,
                 imap_factory: Callable[[Account, str], object] = _default_imap_factory,
                 accounts: AccountStore | None = None):
        self.paths = paths
        self.accounts = accounts or AccountStore(paths)
        self._factory = client_factory
        self._imap_factory = imap_factory
        self._get_secret = token_getter
        self._lock = threading.Lock()
        self._clients: dict[str, object] = {}                # account id -> client
        self._boxes: dict[str, tuple[str, MailboxRef]] = {}  # address -> (account id, ref)
        self._paused: dict[str, str] = {}
        self.secrets: list[str] = []                          # for log redaction only

    @property
    def tokens(self) -> list[str]:  # old name, kept for callers
        return self.secrets

    def load(self) -> None:
        """(Re)load every account. Raises keystore.KeyringLocked if the keyring is locked."""
        self.accounts.migrate_domains()
        clients, boxes, paused, secrets = {}, {}, {}, []
        for acc in self.accounts.list():
            secret = self._get_secret(acc.secret_key)
            if not secret:
                paused[acc.id] = "no password saved" if acc.kind == "imap" else "no token saved"
                continue
            secrets.append(secret)
            client = self._factory(secret) if acc.kind == "hostinger" else self._imap_factory(acc, secret)
            try:
                _, refs = client.me()
            except AuthError:
                paused[acc.id] = "login rejected"
                self._close(client)
                continue
            except MailError as e:
                paused[acc.id] = f"unreachable ({e.code or e.status})"
                self._close(client)
                continue
            clients[acc.id] = client
            for ref in refs:
                boxes.setdefault(ref.address.lower(), (acc.id, ref))
        with self._lock:
            old = self._clients
            self._clients, self._boxes, self._paused, self.secrets[:] = clients, boxes, paused, secrets
        for c in old.values():
            if all(c is not n for n in clients.values()):
                self._close(c)
        for a, why in paused.items():
            log.warning("account %s paused: %s", a, why)

    @staticmethod
    def _close(client) -> None:
        close = getattr(client, "close", None)
        if close:
            try:
                close()
            except Exception:  # noqa: BLE001
                pass

    def mailboxes(self) -> list[MailboxRef]:
        with self._lock:
            return [ref for _, ref in sorted(self._boxes.values(), key=lambda v: v[1].address)]

    def account_of(self, address: str) -> str:
        with self._lock:
            entry = self._boxes.get(address.lower())
        if not entry:
            raise LookupError("mailbox not found")
        return entry[0]

    domain_of = account_of

    def client_for(self, address: str):
        with self._lock:
            entry = self._boxes.get(address.lower())
            if not entry:
                raise LookupError("mailbox not found")
            acc, ref = entry
            if acc in self._paused:
                raise LookupError(f"account paused: {self._paused[acc]}")
            return self._clients[acc], ref.resource_id

    def own_addresses(self) -> set[str]:
        with self._lock:
            return set(self._boxes)

    def pause_account(self, account_id: str, reason: str) -> None:
        with self._lock:
            self._paused[account_id] = reason
        log.warning("account %s paused: %s", account_id, reason)

    pause_domain = pause_account

    def paused(self) -> dict[str, str]:
        with self._lock:
            return dict(self._paused)
