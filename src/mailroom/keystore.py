"""Hostinger tokens in the OS keyring, and local bearer tokens for MCP/actions."""
from __future__ import annotations

import os
import secrets as _secrets
from typing import Literal

import keyring
import keyring.errors

from .config import Paths

SERVICE = "mailroom"


class KeyringLocked(Exception):
    """The keyring is locked or unavailable (e.g. before login)."""


class SecretStoreError(Exception):
    pass


def _domains_file(paths: Paths):
    return paths.config_dir / "domains.txt"


def list_domains(paths: Paths) -> list[str]:
    f = _domains_file(paths)
    if not f.exists():
        return []
    return [d for d in (l.strip() for l in f.read_text().splitlines()) if d]


def _write_domains(paths: Paths, domains: list[str]) -> None:
    paths.ensure()
    _domains_file(paths).write_text("".join(d + "\n" for d in sorted(set(domains))))


def set_secret(key: str, value: str) -> None:
    try:
        keyring.set_password(SERVICE, key, value)
    except keyring.errors.KeyringLocked:
        raise KeyringLocked("keyring is locked") from None
    except keyring.errors.KeyringError:
        raise SecretStoreError("could not save the secret in the keyring") from None


def get_secret(key: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, key)
    except (keyring.errors.KeyringLocked, keyring.errors.InitError, keyring.errors.NoKeyringError):
        raise KeyringLocked("keyring is locked or unavailable") from None


def delete_secret(key: str) -> None:
    try:
        keyring.delete_password(SERVICE, key)
    except keyring.errors.PasswordDeleteError:
        pass
    except keyring.errors.KeyringLocked:
        raise KeyringLocked("keyring is locked") from None


def store_token(paths: Paths, domain: str, token: str) -> None:
    domain = domain.lower()
    set_secret(domain, token)
    _write_domains(paths, list_domains(paths) + [domain])


def get_token(domain: str) -> str | None:
    return get_secret(domain.lower())


def delete_token(paths: Paths, domain: str) -> None:
    domain = domain.lower()
    delete_secret(domain)
    _write_domains(paths, [d for d in list_domains(paths) if d != domain])


def local_token(paths: Paths, name: Literal["interactive", "watcher", "action"]) -> str:
    paths.ensure()
    f = paths.config_dir / f"{name}.token"
    if f.exists():
        return f.read_text().strip()
    tok = _secrets.token_urlsafe(32)
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(tok + "\n")
    return tok
