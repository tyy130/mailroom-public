import pytest
from mailroom.config import load_rules, ConfigError


def test_missing_file_gives_defaults(tmp_path):
    rules = load_rules(tmp_path / "nope.yaml")
    mb = rules.for_mailbox("a@x.com")
    assert mb.mode == "draft"
    assert mb.daily_auto_cap == 10
    assert mb.thread_cooldown_hours == 24
    assert mb.mark_seen is False
    assert mb.fyi_alerts is True
    assert mb.auto_rules == []
    assert rules.global_daily_cap == 100


def test_mailbox_overrides_and_defaults_merge(tmp_path):
    p = tmp_path / "rules.yaml"
    p.write_text(
        "defaults: {daily_auto_cap: 5}\n"
        "mailboxes:\n"
        "  support@x.com:\n"
        "    mode: auto\n"
        "    auto_rules:\n"
        "      - {name: hours, when: 'asks about hours', senders: any}\n"
    )
    mb = load_rules(p).for_mailbox("support@x.com")
    assert mb.mode == "auto"
    assert mb.daily_auto_cap == 5
    assert mb.auto_rules[0].name == "hours"
    assert mb.auto_rules[0].senders == "any"


def test_address_lookup_case_insensitive(tmp_path):
    p = tmp_path / "rules.yaml"
    p.write_text("mailboxes:\n  support@x.com: {mode: auto}\n")
    assert load_rules(p).for_mailbox("Support@X.com").mode == "auto"


def test_bad_mode_raises_config_error(tmp_path):
    p = tmp_path / "rules.yaml"
    p.write_text("mailboxes:\n  support@x.com: {mode: yolo}\n")
    with pytest.raises(ConfigError, match="mode"):
        load_rules(p)


def test_invalid_yaml_raises_config_error(tmp_path):
    p = tmp_path / "rules.yaml"
    p.write_text("mailboxes: [unclosed\n")
    with pytest.raises(ConfigError):
        load_rules(p)
