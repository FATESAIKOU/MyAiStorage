"""#744 PR-C1e: the whole-Drive listing storm (C-57 v3, C-56, the `sync` wrapper of design §2).

C-57 v3: a throttled round that is due holds `inflight.hold(<state>)`; another process on this machine
that finds it held answers from the local index. C-56: a call that is stopped by its time limit still
reads what rclone had said, and a rate limit in it is remembered. Neither leaves a file in `state`.

The exclusion is tested across processes. The only waiting is on a call limit that the test itself
makes small (C-56 tests: the limit is the thing under test).
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import ast
import inspect
import json
import os
import pathlib
import signal
import subprocess
import sys

import pytest

from agora import backoff, cli, deadline as dl, inflight, store
from _deadline_744_world import calls, env, run, tree  # noqa: F401
from test_inflight_744 import release, start_holder

LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
BUSY_LINE = "[agora] 另一個 agora 正在列 Drive，這次用本機索引"
SRC = pathlib.Path(store.__file__).parent


@pytest.fixture(autouse=True)
def pinned(monkeypatch, env):
    (env / "agora" / "sessions").mkdir(parents=True)       # the fake Drive has the folders a real one would
    monkeypatch.setattr(backoff, "_warned", set())
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGORA_UPLOAD", "inline")


def listings(env) -> int:
    return sum(1 for c in calls(env) if "lsjson" in c and "-R" in c)


def paths_with_state() -> store.Paths:
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    return paths


def state_without_stamp(paths) -> dict:
    return {k: v for k, v in tree(paths.state).items() if k != "last-sync"}


# ---- C-57 v3: the wrapper ---------------------------------------------------------------

def test_c57_a_busy_state_directory_makes_a_throttled_sync_use_the_local_index(env, capsys):
    paths = paths_with_state()
    holder = start_holder(paths.state)
    try:
        index = store.sync(paths, throttle=True)
    finally:
        release(holder)
    assert calls(env) == []                                  # no listing, no rclone at all
    assert index.offline_error is None                       # like "not due", not like "offline"
    assert capsys.readouterr().err.splitlines() == [BUSY_LINE]
    assert not (paths.state / "last-sync").exists()          # nothing was said to have synced


def test_c57_after_the_holder_lets_go_the_next_command_lists_again(env):
    paths = paths_with_state()
    holder = start_holder(paths.state)
    store.sync(paths, throttle=True)
    assert listings(env) == 0
    release(holder)
    store.sync(paths, throttle=True)
    assert listings(env) == 1
    assert (paths.state / "last-sync").exists()


def test_c57_the_search_command_does_not_list_while_another_process_does_and_exits_0(env, run):
    paths = paths_with_state()
    holder = start_holder(paths.state)
    try:
        code, out, err = run("search", "session")
    finally:
        release(holder)
    assert code == 0
    assert listings(env) == 0
    assert err.splitlines().count(BUSY_LINE) == 1


def test_c57_a_listing_in_flight_in_a_real_process_stops_the_next_command_from_listing(env, monkeypatch, tmp_path):
    """A is `agora search`, stopped by the fake rclone *at* its whole listing; B is this process."""
    paths_with_state()            # a machine that has run before; a cold one is "absent" and has no single-flight
    fifo = tmp_path / "ready.fifo"
    os.mkfifo(fifo)
    pid_file = tmp_path / "rclone.pid"
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "-R")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "600")
    monkeypatch.setenv("FAKE_RCLONE_READY_FIFO", str(fifo))
    monkeypatch.setenv("FAKE_RCLONE_DELAY_PID", str(pid_file))
    a = subprocess.Popen([sys.executable, "-m", "agora.cli", "search", "session"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    rclone = None
    try:
        with open(fifo) as ready:                            # opens when A's rclone is at the listing
            assert ready.readline().strip() == "ready"
        rclone = int(pid_file.read_text())
        before = listings(env)
        assert before == 1
        monkeypatch.delenv("FAKE_RCLONE_DELAY_MATCH")        # B is not delayed: if it listed, it would show
        index = store.sync(store.Paths.from_env(), throttle=True)
        assert listings(env) == before                       # B made no second listing
        assert index.offline_error is None
    finally:
        if rclone:                                           # only the pid the fake wrote down
            try:
                os.kill(rclone, signal.SIGKILL)
            except ProcessLookupError:
                pass
        a.communicate(timeout=60)
    assert a.returncode == 0                                 # the listing died: A fell back to its local index


def test_c57_removing_last_sync_still_forces_a_sync_and_a_fresh_one_does_not_take_the_lock(env, monkeypatch):
    paths = paths_with_state()
    store.sync(paths, throttle=True)
    assert listings(env) == 1
    asked = []
    real = inflight.hold
    monkeypatch.setattr(inflight, "hold", lambda d: asked.append(d) or real(d))
    store.sync(paths, throttle=True)                         # fresh last-sync: not due
    assert listings(env) == 1 and asked == []                # ...and the lock was not even asked for
    (paths.state / "last-sync").unlink()
    store.sync(paths, throttle=True)                         # `rm last-sync` forces it
    assert listings(env) == 2 and asked == [paths.state]


def test_c57_only_throttled_rounds_take_part(env):
    paths = paths_with_state()
    holder = start_holder(paths.state)
    try:
        index = store.sync(paths, throttle=False)            # a second sync, strict, a directed look
        strict = store.sync(paths, strict=True)
    finally:
        release(holder)
    assert listings(env) == 2
    assert index.offline_error is None and strict is not None


def test_c57_the_lock_is_released_when_the_round_fails(env, monkeypatch):
    paths = paths_with_state()
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "-R")
    with pytest.raises(store.StoreError):
        store.sync(paths, throttle=True, strict=True)
    with inflight.hold(paths.state) as got:
        assert got == "held"
    index = store.sync(paths, throttle=True)                 # failing listing, not strict: local index
    assert index.offline_error is not None
    with inflight.hold(paths.state) as got:
        assert got == "held"


def test_c57_a_cold_machine_without_a_state_directory_lists_as_before_and_the_lock_makes_none(env, monkeypatch):
    paths = store.Paths.from_env()
    assert not paths.state.exists()
    seen = []
    real = store.Drive.list_sessions

    def spy(self):
        seen.append(paths.state.exists())                    # at the listing: nothing has made it
        return real(self)

    monkeypatch.setattr(store.Drive, "list_sessions", spy)
    store.sync(paths, throttle=True)
    assert seen == [False] and listings(env) == 1            # "absent": no lock, the round goes on


@pytest.mark.parametrize("failing", [False, True])
def test_c57_success_or_failure_leaves_the_same_state_as_a_round_without_the_lock(env, monkeypatch, failing):
    """C-62's three rows stay as they are: compare a real round with one whose lock is a no-op."""
    import contextlib
    paths = paths_with_state()
    if failing:
        monkeypatch.setenv("FAKE_RCLONE_FAIL", "-R")
    store.sync(paths, throttle=True)
    with_lock = state_without_stamp(paths)
    (paths.state / "last-sync").unlink(missing_ok=True)
    monkeypatch.setattr(inflight, "hold", lambda d: contextlib.nullcontext("held"))
    store.sync(paths, throttle=True)
    assert state_without_stamp(paths) == with_lock
    assert not [k for k in with_lock if "lock" in k or "inflight" in k or "list" in k]


def test_c57_the_wrapper_keeps_the_public_signature_and_the_round_is_a_separate_function():
    params = inspect.signature(store.sync).parameters
    assert list(params) == ["paths", "drive", "throttle", "kick", "strict", "strict_missing", "warn", "deadline",
                            "keep_listing", "on_round"]
    assert [p.kind.name for p in params.values()] == ["POSITIONAL_OR_KEYWORD"] * 2 + ["KEYWORD_ONLY"] * 8
    rounds = inspect.signature(store._sync_round).parameters
    assert list(rounds) == ["paths", "drive", "index", "kick", "strict", "strict_missing", "say", "deadline",
                            "keep_listing"]
    tree_ = ast.parse((SRC / "store.py").read_text())
    top = {n.name: n for n in tree_.body if isinstance(n, ast.FunctionDef)}
    calls_in_sync = {ast.unparse(n.func) for n in ast.walk(top["sync"]) if isinstance(n, ast.Call)}
    assert "inflight.hold" in calls_in_sync and "_sync_round" in calls_in_sync
    assert not any("list_sessions" in ast.unparse(n) for n in ast.walk(top["sync"]) if isinstance(n, ast.Attribute))
    text = (SRC / "store.py").read_text()
    assert "last-sync-attempt" not in text and "flock" not in ast.unparse(top["sync"])


# ---- C-56: what rclone said before a time limit stopped it -----------------------------------

@pytest.fixture
def hang(monkeypatch):
    """Every whole listing says `message` on stderr and then hangs; the call limit is small."""
    def go(message: str | None, limit: float = 2.0):
        monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "-R")
        monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "600")
        monkeypatch.setenv(store.RCLONE_CALL_TIMEOUT_ENV, str(limit))
        if message is not None:
            monkeypatch.setenv("FAKE_RCLONE_DELAY_STDERR", message)
    return go


def record_of(paths) -> dict | None:
    f = paths.state / backoff.STATE_FILE
    return json.loads(f.read_text()) if f.exists() else None


def test_c56_a_timeout_after_a_rate_limit_message_is_rate_limited_and_remembered(env, hang):
    hang(LIMIT)
    paths = store.Paths.from_env()
    with pytest.raises(store.RateLimited) as caught:
        store.Drive(paths).list_sessions()
    assert caught.value.returncode is None and "429" not in str(caught.value)
    rec = record_of(paths)
    assert rec is not None and rec["consecutive"] == 1
    assert caught.value.hold.next_retry_at == rec["next_retry_at"]
    with pytest.raises(store.RateLimited):                   # the window is now known to the next call
        store.Drive(paths).list_sessions()
    assert listings(env) == 1


def test_c56_a_timeout_that_said_nothing_is_the_plain_timeout_and_writes_nothing(env, hang):
    hang(None)
    paths = store.Paths.from_env()
    with pytest.raises(store.StoreError) as caught:
        store.Drive(paths).list_sessions()
    assert type(caught.value) is store.StoreError and "沒有回應" in str(caught.value)
    assert record_of(paths) is None


@pytest.mark.parametrize("message", ["dial tcp: lookup x: no such host (after 429 too many requests)",
                                     "storageQuotaExceeded (error 429)", "something about retrying"])
def test_c56_words_c61_does_not_count_are_not_a_limit_when_the_run_times_out_either(env, hang, message):
    hang(message)
    paths = store.Paths.from_env()
    with pytest.raises(store.StoreError) as caught:
        store.Drive(paths).list_sessions()
    assert type(caught.value) is store.StoreError
    assert record_of(paths) is None


def test_c56_when_the_limit_is_the_commands_deadline_it_is_a_deadline_but_the_record_is_written(env, hang):
    hang(LIMIT, limit=60.0)                                  # the call limit is far; the deadline is the limit
    paths = store.Paths.from_env()
    drive = store.Drive(paths, deadline=dl.Deadline(1.0, clock=lambda: 0.0))
    with pytest.raises(store.DeadlineExceeded):
        drive.list_sessions()
    assert record_of(paths) is not None                      # the evidence is not thrown away


def test_c56_a_deadline_timeout_without_the_words_writes_nothing(env, hang):
    hang(None, limit=60.0)
    paths = store.Paths.from_env()
    drive = store.Drive(paths, deadline=dl.Deadline(1.0, clock=lambda: 0.0))
    with pytest.raises(store.DeadlineExceeded):
        drive.list_sessions()
    assert record_of(paths) is None


def test_c56_the_hint_in_the_partial_stderr_sets_the_window(env, hang):
    hang(LIMIT + " Retry-After: 120")
    paths = store.Paths.from_env()
    with pytest.raises(store.RateLimited):
        store.Drive(paths).list_sessions()
    assert record_of(paths)["last_hint_seconds"] == 120
