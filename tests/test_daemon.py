from mailroom import keystore
from mailroom.daemon import RulesLoader, wait_for_registry


class Reg:
    def __init__(self, fails):
        self.fails = fails
        self.calls = 0

    def load(self):
        self.calls += 1
        if self.calls <= self.fails:
            raise keystore.KeyringLocked("locked")


def test_locked_keyring_alerts_once_and_retries():
    alerts, sleeps = [], []
    reg = Reg(fails=3)
    wait_for_registry(reg, alert=lambda: alerts.append(1), sleep=sleeps.append)
    assert reg.calls == 4 and alerts == [1] and sleeps == [60, 60, 60]


def test_rules_loader_keeps_last_good_on_error(tmp_path):
    f = tmp_path / "rules.yaml"
    f.write_text("mailboxes:\n  a@x.com: {mode: auto}\n")
    errors = []
    load = RulesLoader(f, on_error=errors.append)
    assert load().for_mailbox("a@x.com").mode == "auto"
    import os, time
    f.write_text("mailboxes:\n  a@x.com: {mode: yolo}\n")
    os.utime(f, (time.time() + 5, time.time() + 5))
    assert load().for_mailbox("a@x.com").mode == "auto"
    assert len(errors) == 1
    load()
    assert len(errors) == 1  # not re-alerted for the same broken file
