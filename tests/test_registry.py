import keyring
import pytest

from mailroom import keystore
from mailroom.accounts import Account, AccountStore, ServerSettings
from mailroom.config import Paths
from mailroom.errors import AuthError, MailError
from mailroom.hostinger import MailboxRef
from mailroom.registry import Registry
from tests.fakes import FakeClient
from tests.test_keystore import MemKeyring


class FakeImapProvider:
    fail = None
    made = []

    def __init__(self, account, password):
        self.account, self.password = account, password
        self.closed = False
        FakeImapProvider.made.append(self)

    def me(self):
        if FakeImapProvider.fail:
            raise FakeImapProvider.fail
        return self.account.id, [MailboxRef(self.account.address, self.account.address)]

    def close(self):
        self.closed = True


@pytest.fixture
def env(tmp_path):
    keyring.set_keyring(MemKeyring())
    FakeImapProvider.fail = None
    FakeImapProvider.made = []
    paths = Paths.at(tmp_path)
    paths.ensure()
    accounts = AccountStore(paths)
    accounts.add(Account(id="me@shop.com", kind="imap", address="me@shop.com",
                         imap=ServerSettings("imap.shop.com", 993, "ssl"),
                         smtp=ServerSettings("smtp.shop.com", 465, "ssl")), "imap-pw-123")
    return paths, accounts


def test_imap_account_loads_one_mailbox(env):
    paths, _ = env
    reg = Registry(paths, imap_factory=FakeImapProvider)
    reg.load()
    assert [m.address for m in reg.mailboxes()] == ["me@shop.com"]
    client, rid = reg.client_for("ME@shop.com")
    assert rid == "me@shop.com" and client.password == "imap-pw-123"
    assert reg.account_of("me@shop.com") == "me@shop.com"


def test_imap_login_failure_pauses_account(env):
    paths, _ = env
    FakeImapProvider.fail = AuthError("no", "AUTH", 401)
    reg = Registry(paths, imap_factory=FakeImapProvider)
    reg.load()
    assert reg.paused() == {"me@shop.com": "login rejected"}


def test_unreachable_pauses_with_code(env):
    paths, _ = env
    FakeImapProvider.fail = MailError("x", "ERR_NETWORK")
    reg = Registry(paths, imap_factory=FakeImapProvider)
    reg.load()
    assert reg.paused() == {"me@shop.com": "unreachable (ERR_NETWORK)"}


def test_hostinger_and_imap_accounts_together(env):
    paths, _ = env
    keystore.store_token(paths, "x.com", "T-x")
    reg = Registry(paths, client_factory=lambda tok: FakeClient(boxes=(("AC1", "support@x.com"),)),
                   imap_factory=FakeImapProvider)
    reg.load()
    assert [m.address for m in reg.mailboxes()] == ["me@shop.com", "support@x.com"]
    assert reg.account_of("support@x.com") == "x.com" and reg.domain_of("support@x.com") == "x.com"


def test_secrets_include_imap_password_for_redaction(env):
    paths, _ = env
    reg = Registry(paths, imap_factory=FakeImapProvider)
    reg.load()
    assert "imap-pw-123" in reg.secrets and reg.tokens is reg.secrets


def test_missing_password_pauses(env):
    paths, accounts = env
    keystore.delete_secret("imap:me@shop.com")
    reg = Registry(paths, imap_factory=FakeImapProvider)
    reg.load()
    assert reg.paused() == {"me@shop.com": "no password saved"}


def test_reload_closes_old_providers(env):
    paths, _ = env
    reg = Registry(paths, imap_factory=FakeImapProvider)
    reg.load()
    first = FakeImapProvider.made[0]
    reg.load()
    assert first.closed is True
