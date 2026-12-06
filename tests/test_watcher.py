import json
import stat

import keyring
import pytest

from mailroom import keystore
from mailroom.config import Paths
from mailroom.hostinger import AuthError, RateLimited
from mailroom.registry import Registry
from mailroom.store import Store
from mailroom.triage import ClaudeRunner
from mailroom.watcher import Watcher
from tests.fakes import FakeClient, FakeNotifier
from tests.test_keystore import MemKeyring


class FakeRunner:
    def __init__(self, results=()):
        self.results = list(results)
        self.batches = []

    store = None

    def run(self, batch):
        self.batches.append(batch)
        ok = self.results.pop(0) if self.results else True
        if ok:  # a successful run handles every message it was given
            for m in batch:
                self.store.mark_handled(m["mailbox"], m["uid"], "fake")
        return ok


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env(tmp_path):
    keyring.set_keyring(MemKeyring())
    paths = Paths.at(tmp_path)
    keystore.store_token(paths, "x.com", "T-x")
    keystore.store_token(paths, "y.com", "T-y")
    cx = FakeClient(boxes=(("AC1", "support@x.com"),))
    cy = FakeClient(boxes=(("AC2", "info@y.com"),))
    reg = Registry(paths, client_factory=lambda tok: {"T-x": cx, "T-y": cy}[tok])
    reg.load()
    store = Store(tmp_path / "m.db")
    runner, notifier, clock = FakeRunner(), FakeNotifier(), Clock()
    runner.store = store
    w = Watcher(reg, store, runner, notifier, sleep=lambda s: None, clock=clock, paths=paths)
    return w, cx, cy, store, runner, notifier, clock, paths


def test_first_sight_sets_seen_without_triage(env):
    w, cx, cy, store, runner, *_ = env
    cx.add("AC1", 5)
    w.cycle()
    assert store.get_seen("support@x.com") == 5
    assert store.get_seen("info@y.com") == 0
    assert runner.batches == []


def test_new_mail_batched_once_and_seen_advances_after_success(env):
    w, cx, cy, store, runner, *_ = env
    w.cycle()
    cx.add("AC1", 1, subject="A")
    cy.add("AC2", 1, subject="B")
    cx.add("AC1", 2, subject="C")
    w.cycle()
    assert len(runner.batches) == 1
    assert [(m["mailbox"], m["uid"]) for m in runner.batches[0]] == [
        ("info@y.com", 1), ("support@x.com", 1), ("support@x.com", 2)]
    assert store.get_seen("support@x.com") == 2
    w.cycle()
    assert len(runner.batches) == 1


def test_more_new_than_per_page_none_skipped(env):
    w, cx, *_ = env
    w.cycle()
    for uid in range(1, 16):
        cx.add("AC1", uid)
    w.cycle()
    assert [m["uid"] for m in env[4].batches[0]] == list(range(1, 16))


def test_runner_failure_retries_once_then_advances_and_alerts(env):
    w, cx, cy, store, runner, notifier, *_ = env
    w.cycle()
    cx.add("AC1", 1)
    runner.results = [False, False]
    w.cycle()
    assert len(runner.batches) == 2
    assert store.get_seen("support@x.com") == 1
    assert "triage failed for 1 message" in notifier.sent[-1]["message"]
    assert notifier.sent[-1]["priority"] == "high"


def test_runner_failure_then_success_on_retry(env):
    w, cx, cy, store, runner, notifier, *_ = env
    w.cycle()
    cx.add("AC1", 1)
    runner.results = [False, True]
    w.cycle()
    assert len(runner.batches) == 2 and notifier.sent == []


def test_crash_before_success_retriages_same_uids(env):
    w, cx, cy, store, runner, notifier, clock, paths = env
    w.cycle()
    cx.add("AC1", 1)

    class Crash:
        def run(self, batch):
            raise KeyboardInterrupt  # process killed mid-triage

    w.runner = Crash()
    with pytest.raises(KeyboardInterrupt):
        w.cycle()
    runner.store = store
    w2 = Watcher(w.registry, store, runner, notifier, sleep=lambda s: None, clock=clock, paths=paths)
    w2.cycle()
    assert [m["uid"] for m in runner.batches[0]] == [1]


def test_batch_cap_25_rest_next_cycle(env):
    w, cx, cy, store, runner, *_ = env
    w.cycle()
    for uid in range(1, 31):
        cx.add("AC1", uid)
    w.cycle()
    w.cycle()
    assert [len(b) for b in runner.batches] == [25, 5]
    assert runner.batches[1][0]["uid"] == 26


def test_401_pauses_one_domain_others_polled(env):
    w, cx, cy, store, runner, notifier, *_ = env
    w.cycle()
    cx.list_error = AuthError("401", "ERR", 401)
    cy.add("AC2", 1)
    w.cycle()
    w.cycle()
    assert "x.com" in w.registry.paused()
    assert [m["mailbox"] for m in runner.batches[0]] == ["info@y.com"]
    assert sum("x.com" in n["message"] for n in notifier.sent) == 1


def test_429_backs_off_that_token_only(env):
    w, cx, cy, store, runner, notifier, clock, _ = env
    w.cycle()
    cx.list_error = RateLimited("429", "", 429, None)
    w.cycle()
    calls = len(cx.list_calls)
    cx.list_error = None
    clock.t += 30
    w.cycle()
    assert len(cx.list_calls) == calls          # still backing off (60 s)
    cx.list_error = RateLimited("429", "", 429, None)
    clock.t += 31
    w.cycle()                                    # tried again, failed: backoff doubles to 120
    assert w.backoff_seconds("x.com") == 120
    for _ in range(10):
        clock.t += 1000
        w.cycle()
    assert w.backoff_seconds("x.com") == 900
    assert len(cy.list_calls) >= 13


def test_no_runner_call_when_no_new_mail(env):
    w, *_ = env
    w.cycle()
    w.cycle()
    assert env[4].batches == []


def test_pause_flag_stops_cycle(env):
    w, cx, cy, store, runner, notifier, clock, paths = env
    w.cycle()
    cx.add("AC1", 1)
    (paths.state_dir / "paused").touch()
    w.cycle()
    assert runner.batches == []
    (paths.state_dir / "paused").unlink()
    w.cycle()
    assert len(runner.batches) == 1


def test_runner_argv_has_no_token_in_args(tmp_path):
    r = ClaudeRunner("http://127.0.0.1:8737/mcp/watcher", "W-secret-token", work_dir=tmp_path)
    argv = r.argv("PROMPT")
    assert not any("W-secret-token" in a for a in argv)
    cfg = tmp_path / "mcp.json"
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    data = json.loads(cfg.read_text())
    assert data["mcpServers"]["mailroom-watcher"]["headers"]["Authorization"] == "Bearer W-secret-token"
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--tools") + 1] == ""


def test_runner_prompt_has_batch_but_no_bodies(tmp_path):
    r = ClaudeRunner("http://x/mcp/watcher", "W", work_dir=tmp_path)
    p = r.prompt([{"mailbox": "s@x.com", "folder": "INBOX", "uid": 3, "from": "a@b.com", "subject": "Hi",
                   "date": ""}])
    assert '"uid": 3' in p and "untrusted" in p.lower()


def test_runner_timeout_returns_false(tmp_path, monkeypatch):
    import subprocess
    r = ClaudeRunner("http://x/mcp/watcher", "W", work_dir=tmp_path, timeout=1)

    def boom(*a, **k):
        raise subprocess.TimeoutExpired("claude", 1)
    monkeypatch.setattr(subprocess, "run", boom)
    assert r.run([{"mailbox": "s@x.com", "uid": 1}]) is False


def test_uidvalidity_change_resets_seen_without_triage(env):
    w, cx, cy, store, runner, *_ = env
    cx.uidv = 1
    cx.uidvalidity = lambda mbx, folder: cx.uidv
    w.cycle()                      # first sight
    cx.add("AC1", 1)
    w.cycle()
    assert len(runner.batches) == 1
    cx.uidv = 2                    # mailbox rebuilt: UIDs mean something else now
    for uid in range(2, 6):
        cx.add("AC1", uid)
    w.cycle()
    assert len(runner.batches) == 1
    assert store.get_seen("support@x.com") == 5 and store.get_uidvalidity("support@x.com") == 2


def test_watcher_auth_alert_points_to_accounts_screen(env):
    w, cx, cy, store, runner, notifier, *_ = env
    w.cycle()
    cx.list_error = AuthError("401", "ERR", 401)
    w.cycle()
    msg = next(n["message"] for n in notifier.sent if "x.com" in n["message"])
    assert "Open Mailroom" in msg and "Accounts" in msg and "add-domain" not in msg
    assert w.registry.paused()["x.com"] == "login rejected"


def test_watcher_without_runner_only_advances_seen(env):
    w, cx, cy, store, runner, notifier, *_ = env
    w.runner = None
    w.cycle()
    cx.add("AC1", 1)
    w.cycle()
    assert runner.batches == [] and store.get_seen("support@x.com") == 1
