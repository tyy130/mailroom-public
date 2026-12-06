"""Runs one locked-down headless agent per batch of new mail.

The agent gets no built-in tools (no shell, files or web) and only the Mailroom
watcher MCP endpoint, loaded for this run alone. The watcher token is written
to a 0600 config file, never passed in argv.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from importlib.resources import files
from pathlib import Path
from typing import Protocol

log = logging.getLogger("mailroom.triage")


class Runner(Protocol):
    def run(self, batch: list[dict]) -> bool: ...


class ClaudeRunner:
    def __init__(self, mcp_url: str, watcher_token: str, work_dir: Path, model: str = "sonnet",
                 timeout: int = 600, claude_bin: str = "claude"):
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.model = model
        self.timeout = timeout
        self.claude_bin = claude_bin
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
        try:
            r = subprocess.run(self.argv(self.prompt(batch)), cwd=self.work_dir, capture_output=True, text=True,
                               timeout=self.timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            log.warning("triage timed out after %ss (%d messages)", self.timeout, len(batch))
            return False
        except OSError as e:
            log.warning("triage could not start: %s", e)
            return False
        if r.returncode != 0:
            log.warning("triage exited %s: %s", r.returncode, (r.stderr or r.stdout)[-500:])
            return False
        log.info("triage done (%d messages): %s", len(batch), r.stdout.strip()[-300:])
        return True
