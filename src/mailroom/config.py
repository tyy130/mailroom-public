"""Paths and the per-mailbox sending rules (rules.yaml)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Paths:
    config_dir: Path
    state_dir: Path

    @classmethod
    def default(cls) -> "Paths":
        home = Path.home()
        return cls(home / ".config" / "mailroom", home / ".local" / "state" / "mailroom")

    @classmethod
    def at(cls, root: Path) -> "Paths":
        return cls(root / "config", root / "state")

    @property
    def rules_file(self) -> Path:
        return self.config_dir / "rules.yaml"

    @property
    def db_file(self) -> Path:
        return self.state_dir / "mailroom.db"

    @property
    def log_file(self) -> Path:
        return self.state_dir / "log"

    def ensure(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)


@dataclass(frozen=True)
class AutoRule:
    name: str
    when: str
    senders: list[str] | Literal["any"]


@dataclass(frozen=True)
class MailboxRules:
    address: str
    mode: Literal["draft", "auto"] = "draft"
    auto_rules: list[AutoRule] = field(default_factory=list)
    daily_auto_cap: int = 10
    thread_cooldown_hours: int = 24
    mark_seen: bool = False
    fyi_alerts: bool = True


_MAILBOX_KEYS = {"mode", "auto_rules", "daily_auto_cap", "thread_cooldown_hours", "mark_seen", "fyi_alerts"}


@dataclass(frozen=True)
class Rules:
    global_daily_cap: int = 100
    defaults: dict = field(default_factory=dict)
    mailboxes: dict[str, MailboxRules] = field(default_factory=dict)

    def for_mailbox(self, address: str) -> MailboxRules:
        addr = address.lower()
        if addr in self.mailboxes:
            return self.mailboxes[addr]
        return _build_mailbox(addr, self.defaults, {})


def _build_mailbox(address: str, defaults: dict, own: dict) -> MailboxRules:
    merged = {**defaults, **own}
    unknown = set(merged) - _MAILBOX_KEYS
    if unknown:
        raise ConfigError(f"{address}: unknown keys {sorted(unknown)}")
    mode = merged.get("mode", "draft")
    if mode not in ("draft", "auto"):
        raise ConfigError(f"{address}: mode must be 'draft' or 'auto', got {mode!r}")
    rules = []
    for i, r in enumerate(merged.get("auto_rules") or []):
        if not isinstance(r, dict) or not r.get("name") or not r.get("when"):
            raise ConfigError(f"{address}: auto_rules[{i}] needs name and when")
        senders = r.get("senders", [])
        if senders != "any":
            if not isinstance(senders, list) or not all(isinstance(s, str) for s in senders):
                raise ConfigError(f"{address}: auto_rules[{i}].senders must be 'any' or a list")
            senders = [s.lower() for s in senders]
        rules.append(AutoRule(name=str(r["name"]), when=str(r["when"]), senders=senders))
    try:
        return MailboxRules(
            address=address,
            mode=mode,
            auto_rules=rules,
            daily_auto_cap=int(merged.get("daily_auto_cap", 10)),
            thread_cooldown_hours=int(merged.get("thread_cooldown_hours", 24)),
            mark_seen=bool(merged.get("mark_seen", False)),
            fyi_alerts=bool(merged.get("fyi_alerts", True)),
        )
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{address}: {e}") from None


def load_rules(path: Path) -> Rules:
    if not path.exists():
        return Rules()
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: invalid YAML: {e}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    defaults = raw.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise ConfigError("defaults must be a mapping")
    boxes = {}
    for addr, own in (raw.get("mailboxes") or {}).items():
        a = str(addr).lower()
        boxes[a] = _build_mailbox(a, defaults, own or {})
    try:
        cap = int(raw.get("global_daily_cap", 100))
    except (TypeError, ValueError):
        raise ConfigError("global_daily_cap must be a number") from None
    # validate defaults alone too
    _build_mailbox("defaults", defaults, {})
    return Rules(global_daily_cap=cap, defaults=defaults, mailboxes=boxes)
