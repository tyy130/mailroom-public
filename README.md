# Mailroom

Mailroom lets your AI agents (Claude, Codex, Hermes and others) read, sort and answer your email without ever seeing your passwords.

You add your mail accounts once. Passwords stay in your computer's keychain. Your AI gets mail tools through Mailroom. Background replies start as drafts you approve, unless you've enabled automatic replies for that mailbox. Connected interactive agents can send directly when you ask them to.

> **Early release.** Mailroom is at version 0.2. Linux is supported now; Mac and Windows builds are on the way. Expect rough edges and please [open an issue](../../issues) when you hit one.

## What it does

- **Keeps passwords away from your AI.** Agents get a local Mailroom key that only grants Mailroom's tools. They never see your mail password, and they can't change Mailroom's settings.
- **Drafts first.** Background replies wait for your approval in Mailroom (or on your phone) unless you've enabled automatic replies under rules you write. Trusted interactive agents can also send on request.
- **Sorts new mail.** If Claude Code is installed, Mailroom can triage new mail in the background: ignore the noise, flag what needs you, and draft replies.
- **Works with most providers.** Any provider that allows password sign-in over IMAP/SMTP, Gmail with an app password, and Hostinger with an API token. Microsoft accounts (Outlook.com, Microsoft 365) are not supported yet.
- **Runs on your computer.** TACTICDEV does not host or store your mail. Your chosen AI service may process messages you give it, and optional phone alerts use your configured notification service.

## Install (Linux)

Ubuntu 24.04 LTS or Linux Mint 22.x on x86-64 (Python 3.12). Other Linux distributions can build from source.

1. Download `mailroom_<version>_amd64.deb` from the [Releases page](../../releases).
2. Double-click it and choose **Install**, or run `sudo apt install ./mailroom_<version>_amd64.deb`.
3. Open **Mailroom** from your app menu. It opens in your browser and walks you through adding your first account.

Mailroom starts by itself when you log in and lives in your tray. If your desktop has no tray, open it from the app menu.

To remove it: `sudo apt remove mailroom`. Your accounts and settings stay in `~/.config/mailroom` and your keychain until you delete them.

## Connect your AI

Run this in a terminal to preview Mailroom's AI connection commands:

```
mailroom install-clients
```

Then apply it. Every config file is backed up first:

```
mailroom install-clients --apply
```

Supported today: Claude Code, Codex and Hermes. Open your chosen client once before applying setup, then restart the client after connecting. Try asking it to list your Mailroom mailboxes. Connect only clients you trust to read and send mail. Any other app that speaks MCP can use the local endpoint shown in **Settings** with the bearer key in `~/.config/mailroom/interactive.token`.

Mailroom normally uses local ports 8736–8738. If they are occupied, it reserves a different set for your Linux login and remembers those ports. Run `mailroom install-clients --apply` again if existing clients need to be reconnected to a changed endpoint.

## Phone alerts (optional)

Mailroom can notify your phone when a draft is waiting, using the free [ntfy](https://ntfy.sh) app. Subscribe to a topic name only you know and enter it in **Settings**. Alerts can include sender names, subjects and short AI-generated summaries, which are sent to the configured ntfy service. Full message bodies stay out of alerts.

If you use [Tailscale](https://tailscale.com) on both your computer and phone, alerts can also carry **Send** and **Ignore** buttons. Those buttons only work over your private Tailscale network. The private phone overview link is available in **Settings** when phone approvals are configured.

## Triage recovery

Mailroom keeps unfinished triage message IDs in a local retry queue. Temporary API and connectivity failures retry with increasing delays, and usage-limit failures wait for Claude Code's reported reset time when available. Handled messages are removed from the queue. Overview shows pending messages, recovery instructions and **Retry now**. Haiku is the default model for new setups; choose Sonnet or retain a custom model in Settings.

## Automatic replies

Mailboxes are drafts-only until you add rules. Rules live in `~/.config/mailroom/rules.yaml`; start from [`rules.example.yaml`](rules.example.yaml) and check your edits with `mailroom rules --check`.

Every automatic reply also passes fixed safety checks. If any check fails, the reply becomes a draft instead. Mailroom never replies to mailing lists or no-reply senders, sends at most one automatic reply per conversation per day, and stops at 10 per mailbox per day.

## How it keeps you safe

- Passwords and tokens are stored in your system keychain, never in files, logs or the AI's context.
- The app listens on `127.0.0.1`. The settings page requires a one-time desktop sign-in link and a browser session. Only expose the phone action port to a private Tailscale network you trust. Mailroom trusts programs running under your own operating-system account.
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
| Triage retry queue | up to 5,000 message IDs, retained until handled or removed with the account |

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

Add Hostinger domains with `mailroom add-domain example.com` (it asks for the API token at a hidden prompt). Optional settings in `~/.config/mailroom/settings.yaml` include `ntfy_topic`, `ntfy_server`, `phone_actions`, `triage_model` (default `haiku`), and `poll_seconds` (default 120).

## License

Mailroom is free software under the [GNU Affero General Public License v3.0 or later](LICENSE). You can use, study, change and share it. If you distribute it, or run a changed version as a service for others, you must share your source under the same license.

See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.
