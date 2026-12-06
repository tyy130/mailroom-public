import json
import stat

import keyring
import pytest

from mailroom.accounts import Account, AccountStore, ServerSettings
from mailroom.config import Paths
from tests.test_keystore import MemKeyring


@pytest.fixture
def store(tmp_path):
    keyring.set_keyring(MemKeyring())
    p = Paths.at(tmp_path)
    p.ensure()
    return AccountStore(p), p


def imap(addr="ann@x.com", host="imap.x.com", sec="ssl"):
    return Account(id=addr, kind="imap", address=addr, imap=ServerSettings(host, 993, sec),
                   smtp=ServerSettings(host.replace("imap", "smtp"), 465, sec))


def test_add_imap_account_stores_secret_in_keyring_not_file(store):
    s, p = store
    s.add(imap(), "pw'\"ü ")
    acc = s.get("ann@x.com")
    assert s.secret(acc) == "pw'\"ü "
    f = p.config_dir / "accounts.json"
    assert "pw" not in f.read_text()
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert json.loads(f.read_text())["version"] == 1
    assert acc.secret_key == "imap:ann@x.com"


def test_ids_lowercased(store):
    s, _ = store
    s.add(imap("Ann@X.com"), "pw")
    assert s.get("ann@x.com").address == "ann@x.com"


def test_plaintext_refused_unless_loopback(store):
    s, _ = store
    with pytest.raises(ValueError, match="plaintext"):
        s.add(imap(sec="none"), "pw")
    s.add(imap("b@x.com", host="127.0.0.1", sec="none"), "pw")


def test_remove_deletes_secret(store):
    s, _ = store
    s.add(imap(), "pw")
    acc = s.get("ann@x.com")
    s.remove("ann@x.com")
    assert s.get("ann@x.com") is None
    assert s.secret(acc) is None


def test_account_cap_200(store):
    s, _ = store
    for i in range(200):
        s.add(imap(f"u{i}@x.com"), "pw")
    with pytest.raises(ValueError, match="too many accounts"):
        s.add(imap("last@x.com"), "pw")


def test_migrate_domains_creates_hostinger_accounts_once(store):
    s, p = store
    (p.config_dir / "domains.txt").write_text("a.com\nb.com\n")
    s.migrate_domains()
    s.migrate_domains()
    accs = s.list()
    assert [a.id for a in accs] == ["a.com", "b.com"]
    assert all(a.kind == "hostinger" for a in accs)
    assert [a.secret_key for a in accs] == ["a.com", "b.com"]


def test_update_keeps_secret(store):
    s, _ = store
    s.add(imap(), "pw")
    acc = s.get("ann@x.com")
    s.update(Account(**{**acc.__dict__, "display_name": "Ann"}))
    assert s.get("ann@x.com").display_name == "Ann" and s.secret(acc) == "pw"


def test_hostinger_error_alias():
    from mailroom.errors import MailError
    from mailroom.hostinger import AuthError, HostingerError, RateLimited
    assert HostingerError is MailError
    assert issubclass(AuthError, MailError) and issubclass(RateLimited, MailError)
