"""`mailroom` command: setup and admin. Tokens are only ever typed into getpass."""
from __future__ import annotations

import argparse
import getpass
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import keystore
from .accounts import Account, AccountStore
from .config import ConfigError, Paths, load_rules
from .hostinger import AuthError, HostingerClient, HostingerError
from .settings import load_settings

HOME = Path.home()
LOCAL_MCP = re.compile(r"http://(?:127\.0\.0\.1|localhost):\d+/mcp\b")


def _err(msg: str) -> int:
    print(msg, file=sys.stderr)
    return 1


def cmd_add_domain(paths: Paths, domain: str) -> int:
    domain = domain.strip().lower()
    print(f"Paste the Hostinger Mail API token for {domain} (input is hidden).")
    print("Create it in hPanel: Emails > your domain > Agentic Mail > API access.")
    token = getpass.getpass("Token: ").strip()
    if not token:
        return _err("No token entered; nothing saved.")
    try:
        order, boxes = HostingerClient(token).me()
    except AuthError:
        return _err("Hostinger rejected that token; nothing saved.")
    except HostingerError as e:
        return _err(f"Could not reach Hostinger ({e.status or e.code}); nothing saved.")
    wrong = [b.address for b in boxes if not b.address.endswith("@" + domain)]
    if boxes and len(wrong) == len(boxes):
        return _err(f"That token's mailboxes are on another domain ({wrong[0]}); nothing saved.")
    try:
        AccountStore(paths).add(Account(id=domain, kind="hostinger", address=domain), token)
    except (keystore.KeyringLocked, keystore.SecretStoreError, ValueError) as e:
        return _err(f"{e}; nothing saved.")
    print(f"Saved. {len(boxes)} mailbox(es) on {domain}:")
    for b in boxes:
        print(f"  {b.address}")
    print("Mailroom picks it up on its next restart (tray menu: Quit, then open Mailroom again).")
    return 0


def cmd_remove_domain(paths: Paths, domain: str) -> int:
    AccountStore(paths).remove(domain)
    if paths.db_file.exists():
        from .store import Store
        Store(paths.db_file).discard_triage_account(domain, domain=True)
    print(f"Removed {domain}. Also revoke the token in hPanel if you no longer need it.")
    return 0


def cmd_list(paths: Paths) -> int:
    rules = load_rules(paths.rules_file)
    store = AccountStore(paths)
    store.migrate_domains()
    for acc in store.list():
        if acc.kind == "imap":
            print(f"{acc.address:40} {rules.for_mailbox(acc.address).mode:6} imap")
            continue
        token = store.secret(acc)
        if not token:
            print(f"{acc.id}: no token in keyring")
            continue
        try:
            _, boxes = HostingerClient(token).me()
        except HostingerError as e:
            print(f"{acc.id}: unavailable ({e.status or e.code})")
            continue
        for b in boxes:
            print(f"{b.address:40} {rules.for_mailbox(b.address).mode:6} hostinger")
    return 0


def cmd_status(paths: Paths) -> int:
    import httpx
    settings = load_settings(paths)
    try:
        token = keystore.local_token(paths, "interactive")
        r = httpx.get(settings.mcp_url, headers={"Authorization": f"Bearer {token}",
                                                "Accept": "application/json, text/event-stream"}, timeout=3)
        if r.status_code == 401:
            print("daemon: another instance is using the saved port")
        else:
            print(f"daemon: running (port {settings.port_base + 1}, http {r.status_code})")
    except httpx.HTTPError:
        print("daemon: not reachable")
    print("watcher: paused" if (paths.state_dir / "paused").exists() else "watcher: active")
    if paths.db_file.exists():
        from .store import Store
        s = Store(paths.db_file)
        print(f"pending drafts: {len(s.list_drafts())}")
        print(f"sends today: {s.sends_today()} (auto: {s.auto_sends_today(None)})")
        triage = s.triage_status()
        print(f"triage pending: {triage['pending']}")
        if triage["error"]:
            from .triage import FAILURE_HELP
            print(FAILURE_HELP.get(triage["error"], "Triage is waiting to retry."))
    return 0


def cmd_rules_check(paths: Paths) -> int:
    try:
        rules = load_rules(paths.rules_file)
    except ConfigError as e:
        return _err(f"rules.yaml: {e}")
    auto = [a for a, m in rules.mailboxes.items() if m.mode == "auto"]
    print(f"OK. {len(rules.mailboxes)} mailbox(es) configured, auto-send on: {', '.join(auto) or 'none'}")
    return 0


def _codex_block(token: str, url: str) -> str:
    return (f'\n[mcp_servers.mailroom]\nurl = "{url}"\n'
            f'http_headers = {{ Authorization = "Bearer {token}" }}\n')


def _hermes_block(token: str, url: str) -> str:
    return (f"  mailroom:\n    url: {url}\n    headers:\n      Authorization: \"Bearer {token}\"\n")


def _backup(f: Path) -> None:
    shutil.copy2(f, f.with_name(f"{f.name}.bak-{datetime.now():%Y%m%d-%H%M%S%f}"))


def _refresh_local_url(lines: list[str], start: int, end: int, url: str) -> str:
    for i in range(start, end):
        if not re.match(r"\s*url\s*[:=]", lines[i]):
            continue
        updated, count = LOCAL_MCP.subn(url, lines[i], count=1)
        if count and updated != lines[i]:
            lines[i] = updated
            return "updated"
        if count:
            return "already configured"
    return "custom connection; check its URL manually"


def _configure_claude(url: str, token: str) -> str:
    """Use Claude's own config commands to move a saved local Mailroom endpoint."""
    config = HOME / ".claude.json"
    previous = None
    if config.exists():
        try:
            previous = json.loads(config.read_text()).get("mcpServers", {}).get("mailroom")
        except (ValueError, AttributeError):
            return "could not read MCP configuration"
    if previous:
        if not isinstance(previous, dict):
            return "custom connection; check its URL manually"
        old_url = previous.get("url", "")
        if old_url == url:
            return "already configured"
        if not isinstance(old_url, str) or not LOCAL_MCP.fullmatch(old_url):
            return "custom connection; check its URL manually"
        _backup(config)
        removed = subprocess.run(["claude", "mcp", "remove", "--scope", "user", "mailroom"],
                                 capture_output=True, text=True, timeout=30)
        if removed.returncode:
            return "could not update Mailroom; check your MCP configuration"
        command = ["claude", "mcp", "add-json", "--scope", "user", "mailroom", "-"]
        try:
            updated = subprocess.run(command, input=json.dumps({**previous, "url": url}),
                                     capture_output=True, text=True, timeout=30)
            if updated.returncode == 0:
                return "updated"
        except (OSError, subprocess.TimeoutExpired):
            pass
        subprocess.run(command, input=json.dumps(previous), capture_output=True, text=True, timeout=30)
        return "could not update Mailroom; see your configuration backup"
    if config.exists():
        _backup(config)
    command = ["claude", "mcp", "add", "--scope", "user", "--transport", "http", "mailroom", url,
               "--header", f"Authorization: Bearer {token}"]
    rc = subprocess.run(command, capture_output=True, text=True, timeout=30)
    return "added" if rc.returncode == 0 else "could not add Mailroom; check your MCP configuration"


def cmd_install_clients(paths: Paths, apply: bool) -> int:
    settings = load_settings(paths)
    url = settings.mcp_url
    action_port = settings.port_base + 2
    token = keystore.local_token(paths, "interactive")
    tfile = paths.config_dir / "interactive.token"
    shown = f"$(cat {tfile})"
    codex_cfg = HOME / ".codex" / "config.toml"
    hermes_cfg = HOME / ".hermes" / "config.yaml"
    tailscale = f"tailscale serve --bg --https={action_port} http://127.0.0.1:{action_port}"
    if not apply:
        print("Dry run. Run with --apply to make these changes (each file is backed up first).\n")
        print("Claude Code:")
        print(f'  claude mcp add --scope user --transport http mailroom {url} '
              f'--header "Authorization: Bearer {shown}"\n')
        print(f"Codex ({codex_cfg}): append")
        print(_codex_block(shown, url).replace("\n", "\n  "))
        print(f"Hermes ({hermes_cfg}): add under mcp_servers:")
        print(_hermes_block(shown, url))
        print("Phone buttons (tailnet only; may need sudo or tailscale operator rights):")
        print(f"  {tailscale}")
        return 0
    if shutil.which("claude"):
        try:
            print("Claude Code:", _configure_claude(url, token))
        except (OSError, subprocess.TimeoutExpired):
            print("Claude Code: could not run the MCP setup command")
    else:
        print("Claude Code: not installed, skipped")
    if codex_cfg.exists():
        text = codex_cfg.read_text()
        lines = text.splitlines(keepends=True)
        idx = next((i for i, line in enumerate(lines) if line.strip() == "[mcp_servers.mailroom]"), None)
        if idx is not None:
            end = next((i for i in range(idx + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
            result = _refresh_local_url(lines, idx + 1, end, url)
            if result == "updated":
                _backup(codex_cfg)
                codex_cfg.write_text("".join(lines))
            print("Codex:", result)
        else:
            _backup(codex_cfg)
            codex_cfg.write_text(text.rstrip("\n") + "\n" + _codex_block(token, url))
            print("Codex: added")
    else:
        print("Codex: configuration not found; open Codex once, then retry")
    if hermes_cfg.exists():
        lines = hermes_cfg.read_text().splitlines(keepends=True)
        idx = next((i for i, line in enumerate(lines) if line.rstrip() == "  mailroom:"), None)
        if idx is not None:
            end = next((i for i in range(idx + 1, len(lines)) if lines[i].strip() and not lines[i].startswith("    ")), len(lines))
            result = _refresh_local_url(lines, idx + 1, end, url)
            if result == "updated":
                _backup(hermes_cfg)
                hermes_cfg.write_text("".join(lines))
            print("Hermes:", result)
        else:
            idx = next((i for i, l in enumerate(lines) if l.rstrip() == "mcp_servers:"), None)
            _backup(hermes_cfg)
            if idx is None:
                lines.append("mcp_servers:\n" + _hermes_block(token, url))
            else:
                lines.insert(idx + 1, _hermes_block(token, url))
            hermes_cfg.write_text("".join(lines))
            print("Hermes: added")
    else:
        print("Hermes: configuration not found, skipped")
    print(f"Now run (tailnet only): {tailscale}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mailroom", description="Local mail hub for AI agents.")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add-domain", help="store a Hostinger Mail API token (typed, never as an argument)")
    a.add_argument("domain")
    r = sub.add_parser("remove-domain")
    r.add_argument("domain")
    sub.add_parser("list")
    sub.add_parser("status")
    rc = sub.add_parser("rules")
    rc.add_argument("--check", action="store_true", required=True)
    sub.add_parser("pause")
    sub.add_parser("resume")
    ic = sub.add_parser("install-clients")
    ic.add_argument("--apply", action="store_true")
    args = p.parse_args(argv)
    paths = Paths.default()
    paths.ensure()
    try:
        if args.cmd == "add-domain":
            return cmd_add_domain(paths, args.domain)
        if args.cmd == "remove-domain":
            return cmd_remove_domain(paths, args.domain)
        if args.cmd == "list":
            return cmd_list(paths)
        if args.cmd == "status":
            return cmd_status(paths)
        if args.cmd == "rules":
            return cmd_rules_check(paths)
        if args.cmd == "pause":
            (paths.state_dir / "paused").touch()
            print("Watcher paused. Agents can still use mail tools.")
            return 0
        if args.cmd == "resume":
            (paths.state_dir / "paused").unlink(missing_ok=True)
            print("Watcher resumed.")
            return 0
        if args.cmd == "install-clients":
            return cmd_install_clients(paths, args.apply)
    except keystore.KeyringLocked:
        return _err("The keyring is locked. Log in to the desktop (or unlock the keyring) and try again.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
