"""App settings (~/.config/mailroom/settings.yaml); every key optional, nothing tied to one user's machines."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal

import yaml

from .config import ConfigError, Paths

UI_PORT = 8736
MCP_PORT = 8737
ACTION_PORT = 8738
ENGINES = ("auto", "claude", "off")


@dataclass(frozen=True)
class Settings:
    ntfy_topic: str | None = None
    ntfy_server: str = "https://ntfy.sh"
    phone_actions: bool = False
    triage_engine: Literal["auto", "claude", "off"] = "auto"
    triage_model: str = "sonnet"
    poll_seconds: int = 120

    def with_(self, **kw) -> "Settings":
        return replace(self, **kw)

    def resolved_engine(self) -> Literal["claude", "off"]:
        if self.triage_engine == "auto":
            return "claude" if shutil.which("claude") else "off"
        return self.triage_engine

    @property
    def action_base(self) -> str:
        """Where phone buttons point. Empty = no phone buttons (alerts are informational)."""
        return tailnet_base() if self.phone_actions else ""


def tailnet_base() -> str:
    try:
        out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=10)
        name = json.loads(out.stdout)["Self"]["DNSName"].rstrip(".")
        return f"https://{name}:{ACTION_PORT}"
    except Exception:  # noqa: BLE001
        return ""


def _file(paths: Paths) -> Path:
    return paths.config_dir / "settings.yaml"


def save_settings(paths: Paths, s: Settings) -> None:
    paths.ensure()
    tmp = _file(paths).with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        yaml.safe_dump(asdict(s), fh, sort_keys=True)
    os.replace(tmp, _file(paths))


def load_settings(paths: Paths, home: Path | None = None) -> Settings:
    f = _file(paths)
    raw = {}
    if f.exists():
        try:
            raw = yaml.safe_load(f.read_text()) or {}
        except yaml.YAMLError as e:
            raise ConfigError(f"{f}: {e}") from None
    known = {k: raw[k] for k in Settings.__dataclass_fields__ if k in raw}
    try:
        s = Settings(**known)
        s = s.with_(poll_seconds=max(60, min(3600, int(s.poll_seconds))))
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{f}: {e}") from None
    if s.triage_engine not in ENGINES:
        s = s.with_(triage_engine="auto")
    return s
