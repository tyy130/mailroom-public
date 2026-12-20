"""Runs one locked-down headless agent per batch of new mail.

The agent gets no built-in tools (no shell, files or web) and only the Mailroom
watcher MCP endpoint, loaded for this run alone. The watcher token is written
to a 0600 config file, never passed in argv.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

log = logging.getLogger("mailroom.triage")

FAILURE_HELP = {
    "network": "Claude Code could not reach its API. Check your internet connection or DNS.",
    "rate_limit": "Claude Code reached its usage or spend limit. Mailroom will wait for the reset. You can use a lighter triage model in Settings.",
    "auth": "Claude Code needs authentication. Open Claude Code, sign in and retry.",
    "missing_cli": "Claude Code could not start. Install or repair Claude Code, then retry.",
    "timeout": "The triage run timed out. Mailroom will retry the unfinished messages in smaller groups.",
    "incomplete": "The AI left some messages unfinished. Mailroom will retry them.",
    "provider": "Claude Code returned an error. Open Claude Code to check its connection and model, then retry.",
}
PROVIDER_FAILURES = frozenset({"network", "rate_limit", "auth", "missing_cli", "provider"})


def failure_kind(output: str) -> str:
    value = output.lower()
    if any(s in value for s in ("enotfound", "eai_again", "econnreset", "can't reach the api", "could not connect", "network error", "connection refused")):
        return "network"
    if any(s in value for s in ("rate limit", "usage limit", "429", "quota", "credit balance", "billing",
                                "limit reached", "5-hour limit", "spend limit", "out of usage credits", "weekly limit")):
        return "rate_limit"
    if any(s in value for s in ("401", "unauthorized", "authentication", "not logged in", "sign in", "login required", "invalid api key")):
        return "auth"
    return "provider"


def quota_retry_at(output: str, now: datetime | None = None) -> float | None:
    """Claude Code reports reset times with an explicit local timezone."""
    now = now or datetime.now(timezone.utc)
    resets = []
    for hour, minute, meridian, zone in re.findall(
            r"resets\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s*\(([^)]+)\)", output, re.IGNORECASE):
        try:
            local = now.astimezone(ZoneInfo(zone))
            h = int(hour)
            if not 1 <= h <= 12:
                continue
            target = local.replace(hour=h % 12 + (12 if meridian.lower() == "pm" else 0),
                                   minute=int(minute or 0), second=0, microsecond=0)
            if target <= local:
                target += timedelta(days=1)
            resets.append(target.timestamp() + 60)  # wait a little past the reset
        except (ValueError, ZoneInfoNotFoundError):
            continue
    return max(resets) if resets else None


class Runner(Protocol):
    def run(self, batch: list[dict]) -> bool: ...


class ClaudeRunner:
    def __init__(self, mcp_url: str, watcher_token: str, work_dir: Path, model: str = "haiku",
                 timeout: int = 600, claude_bin: str = "claude"):
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.model = model
        self.timeout = timeout
        self.claude_bin = claude_bin
        self.last_failure: str | None = None
        self.retry_at: float | None = None
        self.config_path = self.work_dir / "mcp.json"
        cfg = {"mcpServers": {"mailroom-watcher": {
            "type": "http", "url": mcp_url, "headers": {"Authorization": f"Bearer {watcher_token}"}}}}
        fd = os.open(self.config_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(cfg, fh)
        os.chmod(self.config_path, 0o600)

    def prompt(self, batch: list[dict]) -> str:
        base = files("mailroom").joinpath("prompts/triage.md").read_text()
        return base + json.dumps(batch, indent=1, ensure_ascii=False)

    def argv(self, prompt: str) -> list[str]:
        return [self.claude_bin, "-p", prompt,
                "--model", self.model,
                "--tools", "",
                "--strict-mcp-config", "--mcp-config", str(self.config_path),
                "--allowedTools", "mcp__mailroom-watcher__*",
                "--permission-mode", "dontAsk",
                "--no-session-persistence"]

    def run(self, batch: list[dict]) -> bool:
        self.last_failure = None
        self.retry_at = None
        try:
            r = subprocess.run(self.argv(self.prompt(batch)), cwd=self.work_dir, capture_output=True, text=True,
                               timeout=self.timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            self.last_failure = "timeout"
            log.warning("triage timed out after %ss (%d messages)", self.timeout, len(batch))
            return False
        except OSError as e:
            self.last_failure = "missing_cli"
            log.warning("triage could not start: %s", type(e).__name__)
            return False
        if r.returncode != 0:
            output = f"{r.stderr}\n{r.stdout}"
            self.last_failure = failure_kind(output)
            if self.last_failure == "rate_limit":
                self.retry_at = quota_retry_at(output)
            log.warning("triage exited %s (%s)", r.returncode, self.last_failure)
            return False
        log.info("triage run completed (%d messages)", len(batch))
        return True
