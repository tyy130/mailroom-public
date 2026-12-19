"""`mailroom` command: setup and admin. Tokens are only ever typed into getpass."""
from __future__ import annotations

import argparse
import getpass
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

from . import keystore
from .accounts import Account, AccountStore
from .config import ConfigError, Paths, load_rules
from .hostinger import AuthError, HostingerClient, HostingerError
from .settings import ACTION_PORT, MCP_PORT

HOME = Path.home()
MCP_URL = f"http://127.0.0.1:{MCP_PORT}/mcp"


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
    try:
        r = httpx.get(f"{MCP_URL}", timeout=3)
        print(f"daemon: running (port {MCP_PORT}, http {r.status_code})")
    except httpx.HTTPError:
        print("daemon: not reachable")
    print("watcher: paused" if (paths.state_dir / "paused").exists() else "watcher: active")
    if paths.db_file.exists():
        from .store import Store
        s = Store(paths.db_file)
        print(f"pending drafts: {len(s.list_drafts())}")
        print(f"sends today: {s.sends_today()} (auto: {s.auto_sends_today(None)})")
    return 0


def cmd_rules_check(paths: Paths) -> int:
    try:
        rules = load_rules(paths.rules_file)
    except ConfigError as e:
        return _err(f"rules.yaml: {e}")
    auto = [a for a, m in rules.mailboxes.items() if m.mode == "auto"]
    print(f"OK. {len(rules.mailboxes)} mailbox(es) configured, auto-send on: {', '.join(auto) or 'none'}")
    return 0


def _codex_block(token: str) -> str:
    return (f'\n[mcp_servers.mailroom]\nurl = "{MCP_URL}"\n'
            f'http_headers = {{ Authorization = "Bearer {token}" }}\n')


def _hermes_block(token: str) -> str:
    return (f"  mailroom:\n    url: {MCP_URL}\n    headers:\n      Authorization: \"Bearer {token}\"\n")


def _backup(f: Path) -> None:
    shutil.copy2(f, f.with_name(f"{f.name}.bak-{date.today():%Y%m%d}"))


def cmd_install_clients(paths: Paths, apply: bool) -> int:
    token = keystore.local_token(paths, "interactive")
    tfile = paths.config_dir / "interactive.token"
    shown = f"$(cat {tfile})"
    claude_cmd = ["claude", "mcp", "add", "--scope", "user", "--transport", "http", "mailroom", MCP_URL,
                  "--header", f"Authorization: Bearer {token}"]
    codex_cfg = HOME / ".codex" / "config.toml"
    hermes_cfg = HOME / ".hermes" / "config.yaml"
    tailscale = f"tailscale serve --bg --https={ACTION_PORT} http://127.0.0.1:{ACTION_PORT}"
    if not apply:
        print("Dry run. Run with --apply to make these changes (each file is backed up first).\n")
        print("Claude Code:")
        print(f'  claude mcp add --scope user --transport http mailroom {MCP_URL} '
              f'--header "Authorization: Bearer {shown}"\n')
        print(f"Codex ({codex_cfg}): append")
        print(_codex_block(shown).replace("\n", "\n  "))
        print(f"Hermes ({hermes_cfg}): add under mcp_servers:")
        print(_hermes_block(shown))
        print("Phone buttons (tailnet only; may need sudo or tailscale operator rights):")
        print(f"  {tailscale}")
        return 0
    if shutil.which("claude"):
        try:
            rc = subprocess.run(claude_cmd, capture_output=True, text=True, timeout=30)
            print("Claude Code:", "added" if rc.returncode == 0 else "could not add Mailroom; check your MCP configuration")
        except (OSError, subprocess.TimeoutExpired):
            print("Claude Code: could not run the MCP setup command")
    else:
        print("Claude Code: not installed, skipped")
    if codex_cfg.exists():
        text = codex_cfg.read_text()
        if "[mcp_servers.mailroom]" in text:
            print("Codex: already configured")
        else:
            _backup(codex_cfg)
            codex_cfg.write_text(text.rstrip("\n") + "\n" + _codex_block(token))
            print("Codex: added")
    else:
        print("Codex: configuration not found; open Codex once, then retry")
    if hermes_cfg.exists():
        lines = hermes_cfg.read_text().splitlines(keepends=True)
        if any(l.startswith("  mailroom:") for l in lines):
            print("Hermes: already configured")
        else:
            idx = next((i for i, l in enumerate(lines) if l.rstrip() == "mcp_servers:"), None)
            _backup(hermes_cfg)
            if idx is None:
                lines.append("mcp_servers:\n" + _hermes_block(token))
            else:
                lines.insert(idx + 1, _hermes_block(token))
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
