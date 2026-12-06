# Mailroom

Mailroom lets your AI agents (Claude, Codex, Hermes and others) read, sort and answer your email without ever seeing your passwords.

You add your mail accounts once. Passwords stay in your computer's keychain. Your AI gets mail tools through Mailroom, and every reply starts as a draft you approve, unless you've allowed automatic replies for that mailbox.

> **Early release.** Mailroom is at version 0.2. Linux is supported now; Mac and Windows builds are on the way. Expect rough edges and please [open an issue](../../issues) when you hit one.

## What it does

- **Keeps passwords away from your AI.** Agents get a local Mailroom key that only grants Mailroom's tools. They never see your mail password, and they can't change Mailroom's settings.
- **Drafts first.** Replies wait for your approval in Mailroom (or on your phone) unless you've turned on automatic replies for that mailbox, with rules you write.
- **Sorts new mail.** If Claude Code is installed, Mailroom can triage new mail in the background: ignore the noise, flag what needs you, and draft replies.
- **Works with most providers.** Any provider that allows password sign-in over IMAP/SMTP, Gmail with an app password, and Hostinger with an API token. Microsoft accounts (Outlook.com, Microsoft 365) are not supported yet.
- **Runs only on your computer.** There is no Mailroom server. Your mail and passwords never pass through anyone else.

## Install (Linux)

Ubuntu 24.04 or newer, Linux Mint 22 or newer, Debian 13 or newer.

1. Download `mailroom_<version>_amd64.deb` from the [Releases page](../../releases).
2. Double-click it and choose **Install**, or run `sudo apt install ./mailroom_<version>_amd64.deb`.
3. Open **Mailroom** from your app menu. It opens in your browser and walks you through adding your first account.

Mailroom starts by itself when you log in and lives in your tray. If your desktop has no tray, open it from the app menu.

To remove it: `sudo apt remove mailroom`. Your accounts and settings stay in `~/.config/mailroom` and your keychain until you delete them.

## Connect your AI

Run this in a terminal to see which AI apps Mailroom found and what it would change:

```
mailroom install-clients
```

Then apply it. Every config file is backed up first:

```
mailroom install-clients --apply
```

Supported today: Claude Code, Codex and Hermes. Any other app that speaks MCP can connect to `http://127.0.0.1:8737/mcp` with the key Mailroom shows you.

## Phone alerts (optional)

Mailroom can notify your phone when a draft is waiting, using the free [ntfy](https://ntfy.sh) app. Subscribe to a topic name only you know and enter it in **Settings**. Alerts never include the text of your email.

If you use [Tailscale](https://tailscale.com) on both your computer and phone, alerts can also carry **Send** and **Ignore** buttons. Those buttons only work over your private Tailscale network.

## Automatic replies

Mailboxes are drafts-only until you add rules. Rules live in `~/.config/mailroom/rules.yaml`; start from [`rules.example.yaml`](rules.example.yaml) and check your edits with `mailroom rules --check`.

Every automatic reply also passes fixed safety checks. If any check fails, the reply becomes a draft instead. Mailroom never replies to mailing lists or no-reply senders, sends at most one automatic reply per conversation per day, and stops at 10 per mailbox per day.

## How it keeps you safe

- Passwords and tokens are stored in your system keychain, never in files, logs or the AI's context.
- Everything listens on `127.0.0.1` only. The settings page needs a sign-in link that only the desktop app can open, so an AI running on the same computer can't change its own rules.
- Email content is treated as untrusted. Background triage runs without shell, file or web access, can only touch the messages it was given, and keeps no session history.
- Mailroom has no delete tool. Agents can move mail between folders, which you can always undo in your mail app.

Found a security problem? Please report it privately; see [SECURITY.md](SECURITY.md).

## Day to day

- `mailroom status`: watcher state, pending drafts, sends today
- `mailroom pause` / `mailroom resume`: stop or start background triage (agent tools keep working)
- `mailroom list`: mailboxes and their sending mode
- Log: `~/.local/state/mailroom/log`

## Limits

Everything Mailroom keeps is capped, so it never grows without bound.

| Thing | Limit |
|---|---|
| Pending drafts | expire after 7 days |
| Resolved drafts | deleted after 30 days, at most 2,000 kept |
| Send log | 90 days |
| Log file | 1 MB × 3 files, passwords and tokens masked |
| Automatic replies | 10 per mailbox per day (adjustable), 100 total, one per conversation per 24 hours |
| Triage | up to 25 messages per run |

## Build from source

Needs Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run pytest
```

Build the Linux package with `packaging/linux/build-deb.sh` (needs Docker), then check it in a clean container with `packaging/linux/test-install.sh`.

### Running without the desktop app

On a server or a desktop without a tray, run Mailroom as a user service. Edit `ExecStart` in `packaging/mailroomd.service` to point at your checkout, then:

```
cp packaging/mailroomd.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now mailroomd
```

Add Hostinger domains with `mailroom add-domain example.com` (it asks for the API token at a hidden prompt). Optional settings in `~/.config/mailroom/settings.yaml`: `ntfy_topic`, `ntfy_server`, `action_base`, `triage_model` (default `sonnet`), `poll_seconds` (default 120).

## License

Mailroom is free software under the [GNU Affero General Public License v3.0 or later](LICENSE). You can use, study, change and share it. If you distribute it, or run a changed version as a service for others, you must share your source under the same license.

See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.
