import logging

import keyring
import pytest

from mailroom import cli, keystore
from mailroom.config import Paths
from mailroom.hostinger import AuthError, MailboxRef
from mailroom.logging_setup import RedactFilter
from mailroom.settings import Settings, save_settings
from tests.test_keystore import MemKeyring


@pytest.fixture
def paths(tmp_path, monkeypatch):
    keyring.set_keyring(MemKeyring())
    p = Paths.at(tmp_path)
    p.ensure()
    monkeypatch.setattr(cli.Paths, "default", classmethod(lambda c: p))
    return p


class OkClient:
    def __init__(self, token):
        self.token = token

    def me(self):
        return "OR1", [MailboxRef("AC1", "support@x.com"), MailboxRef("AC2", "info@x.com")]


class BadClient(OkClient):
    def me(self):
        raise AuthError("401", "ERR", 401)


def test_add_domain_reads_getpass_not_argv(paths, monkeypatch, capsys):
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "T-secret")
    monkeypatch.setattr(cli, "HostingerClient", OkClient)
    assert cli.main(["add-domain", "X.com"]) == 0
    assert keystore.get_token("x.com") == "T-secret"
    out = capsys.readouterr().out
    assert "support@x.com" in out and "T-secret" not in out


def test_add_domain_rejected_token_not_stored(paths, monkeypatch, capsys):
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "T-bad")
    monkeypatch.setattr(cli, "HostingerClient", BadClient)
    assert cli.main(["add-domain", "x.com"]) == 1
    assert keystore.get_token("x.com") is None
    assert keystore.list_domains(paths) == []


def test_add_domain_empty_token_refused(paths, monkeypatch):
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": "  ")
    monkeypatch.setattr(cli, "HostingerClient", OkClient)
    assert cli.main(["add-domain", "x.com"]) == 1
    assert keystore.list_domains(paths) == []


def test_log_redaction_filter_masks_tokens():
    f = RedactFilter(lambda: ["T-secret-123", "W-tok-456"])
    rec = logging.LogRecord("x", logging.INFO, "", 0, "auth %s and %s", ("T-secret-123", "W-tok-456"), None)
    f.filter(rec)
    assert rec.getMessage() == "auth *** and ***"


def test_install_clients_dry_run_writes_nothing(paths, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text("model = 'x'\n")
    monkeypatch.setattr(cli, "HOME", home)
    assert cli.main(["install-clients"]) == 0
    out = capsys.readouterr().out
    assert "claude mcp add" in out and "[mcp_servers.mailroom]" in out and "tailscale serve" in out
    assert (home / ".codex" / "config.toml").read_text() == "model = 'x'\n"
    assert keystore.local_token(paths, "interactive") not in out  # token shown only as a file reference


def test_install_clients_without_claude_configures_codex(paths, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    config = home / ".codex" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text("model = 'x'\n")
    monkeypatch.setattr(cli, "HOME", home)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    assert cli.main(["install-clients", "--apply"]) == 0
    token = keystore.local_token(paths, "interactive")
    assert f"Bearer {token}" in config.read_text()
    assert next(config.parent.glob("config.toml.bak-*")).read_text() == "model = 'x'\n"
    assert cli.main(["install-clients", "--apply"]) == 0
    assert config.read_text().count("[mcp_servers.mailroom]") == 1
    out = capsys.readouterr().out
    assert "Claude Code: not installed, skipped" in out and "Codex: added" in out
    assert token not in out


def test_install_clients_updates_only_mailroom_urls_for_selected_ports(paths, tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    codex = home / ".codex" / "config.toml"
    hermes = home / ".hermes" / "config.yaml"
    for config in (codex, hermes):
        config.parent.mkdir(parents=True)
    codex.write_text('[mcp_servers.mailroom]\nurl = "http://127.0.0.1:8737/mcp"\n'
                     '[mcp_servers.other]\nurl = "http://127.0.0.1:8737/mcp"\n')
    hermes.write_text('mcp_servers:\n  mailroom:\n    url: http://127.0.0.1:8737/mcp\n'
                      '  other:\n    url: http://127.0.0.1:8737/mcp\n')
    monkeypatch.setattr(cli, "HOME", home)
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    save_settings(paths, Settings(port_base=8742))
    assert cli.main(["install-clients", "--apply"]) == 0
    for config in (codex, hermes):
        assert config.read_text().count("http://127.0.0.1:8743/mcp") == 1
        assert config.read_text().count("http://127.0.0.1:8737/mcp") == 1
    assert "--https=8744" in capsys.readouterr().out


def test_pause_resume(paths):
    assert cli.main(["pause"]) == 0
    assert (paths.state_dir / "paused").exists()
    assert cli.main(["resume"]) == 0
    assert not (paths.state_dir / "paused").exists()


def test_rules_check_reports_error(paths, capsys):
    paths.rules_file.write_text("mailboxes:\n  a@x.com: {mode: yolo}\n")
    assert cli.main(["rules", "--check"]) == 1
    assert "mode" in capsys.readouterr().err
