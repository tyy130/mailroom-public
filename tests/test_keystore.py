import stat

import keyring
import keyring.errors
import pytest
from keyring.backend import KeyringBackend

from mailroom import keystore as secrets
from mailroom.config import Paths


class MemKeyring(KeyringBackend):
    priority = 1

    def __init__(self):
        self.d = {}

    def get_password(self, service, username):
        return self.d.get((service, username))

    def set_password(self, service, username, password):
        self.d[(service, username)] = password

    def delete_password(self, service, username):
        self.d.pop((service, username), None)


class LockedKeyring(MemKeyring):
    def get_password(self, service, username):
        raise keyring.errors.KeyringLocked("locked")


@pytest.fixture
def paths(tmp_path):
    p = Paths.at(tmp_path)
    p.ensure()
    return p


@pytest.fixture
def mem():
    kr = MemKeyring()
    keyring.set_keyring(kr)
    return kr


def test_store_get_delete_roundtrip(paths, mem):
    secrets.store_token(paths, "example.com", "T-secret")
    assert secrets.get_token("example.com") == "T-secret"
    assert secrets.list_domains(paths) == ["example.com"]
    secrets.delete_token(paths, "example.com")
    assert secrets.get_token("example.com") is None
    assert secrets.list_domains(paths) == []


def test_locked_backend_raises_keyringlocked(paths):
    keyring.set_keyring(LockedKeyring())
    with pytest.raises(secrets.KeyringLocked):
        secrets.get_token("example.com")


def test_local_token_created_0600_and_stable(paths):
    t1 = secrets.local_token(paths, "watcher")
    f = paths.config_dir / "watcher.token"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert len(t1) >= 40
    assert secrets.local_token(paths, "watcher") == t1
    assert secrets.local_token(paths, "interactive") != t1


def test_token_never_in_exception(paths):
    class Boom(MemKeyring):
        def set_password(self, service, username, password):
            raise keyring.errors.PasswordSetError(f"failed for {password}")

    keyring.set_keyring(Boom())
    with pytest.raises(secrets.SecretStoreError) as ei:
        secrets.store_token(paths, "example.com", "T-secret")
    assert "T-secret" not in str(ei.value)
    assert ei.value.__cause__ is None and ei.value.__suppress_context__
