import _guard  # noqa: F401  (must stay the first line: the isolation guard)

"""#873: `search --strict` out of time points at `--no-sync`; a round that is not throttled holds `inflight` too.

Design `docs/design-notes/873-search-while-warming.md` (§4 C-873-1..7). Why: `warm` runs `agora search session
--strict`, which is not throttled, so while it lists a plain `agora search` on the same machine used to start a whole
round of its own. Now every round holds the state directory's flock; only a throttled round that finds it taken
answers from the local index. Every test name starts with the contract it holds. Fake rclone only; the one place
that waits is a child that sits at its listing until the test kills the fake rclone (a pid the fake wrote down)."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from agora import backoff, cli, inflight, store
from _deadline_744_world import budget, calls, marker_lines, run, slow, env  # noqa: F401
from _deadline_744_world import world as _world
from test_inflight_744 import release, start_holder
from test_segment_write import _stage, data_of

LIST = "--fast-list"
LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
BUSY_LINE = "[agora] 另一個 agora 正在列 Drive，這次用本機索引"
HINT = "[agora] 本機索引仍可用：agora search session --no-sync（不連 Drive，結果可能落後）"
NOW = float(int(time.time()))


@pytest.fixture(autouse=True)
def pinned(monkeypatch, env):
    (env / "agora" / "sessions").mkdir(parents=True, exist_ok=True)   # the folders a real Drive would have
    monkeypatch.setattr(backoff, "_warned", set())
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_NOW", str(NOW))


@pytest.fixture
def world(_world, capsys):
    """`_deadline_744_world.world`, minus what the setup said on stderr: the tests read the command's own lines."""
    def make(*a, **k):
        out = _world(*a, **k)
        capsys.readouterr()
        return out
    return make


def listings(env) -> int:
    return sum(1 for c in calls(env) if "lsjson" in c and "-R" in c)


def open_window(ahead: float = 120.0) -> None:
    """A back-off window that is already open: no rclone is started while it is."""
    state = store.Paths.from_env().state
    state.mkdir(parents=True, exist_ok=True)
    rec = {"v": 1, "scope": "default", "next_retry_at": NOW + ahead, "consecutive": 1, "last_at": NOW,
           "last_hint_seconds": None}
    (state / backoff.STATE_FILE).write_text(json.dumps(rec))


def hint_lines(err: str) -> list[str]:
    return [l for l in err.splitlines() if "search session --no-sync" in l]


def state_is_free(paths) -> bool:
    with inflight.hold(paths.state) as got:
        return got == "held"


# ---- C-873-1: `--no-sync` never talks to Drive (pins the present behaviour) --------------------------------------

def test_c873_1_no_sync_lists_from_the_local_index_with_zero_rclone_calls(world, env, monkeypatch, run):
    ulids = world(1, local=True)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")        # any rclone call at all fails
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "rclone must not be called")
    code, out, err = run("search", "session", "--no-sync")
    assert code == 0 and f"agora:{ulids[0]}" in out
    assert calls(env) == []
    assert not (store.Paths.from_env().state / "last-sync").exists()
    assert "[agora] 本機索引從未同步" in err


# ---- C-873-2: `--strict` out of time: the marker is still first, a hint follows -----------------------------------

def test_c873_2_strict_out_of_time_prints_the_marker_first_then_the_no_sync_hint(world, env, monkeypatch, run):
    world(1, local=True)
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 1)
    t0 = time.monotonic()
    code, out, err = run("search", "session", "--strict")
    assert time.monotonic() - t0 < 7
    assert code == cli.EXIT_DEADLINE == 11 and out == ""
    lines = err.splitlines()
    assert lines[0].startswith("agora-deadline search-strict ")
    assert len(marker_lines(err)) == 1
    assert hint_lines(err) == [HINT]
    assert lines.index(HINT) > next(i for i, l in enumerate(lines) if "遠端期限用完，沒有完成" in l)
    assert "rclone" not in HINT.lower()


# ---- C-873-3: the same hint when the stop is a rate limit (exit 12) ----------------------------------------------

@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c873_3_strict_rate_limited_prints_the_same_hint_after_the_marker(world, env, monkeypatch, run, source):
    world(1, local=True)
    if source == "gate":
        open_window()
    else:
        monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
        monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    code, out, err = run("search", "session", "--strict")
    assert code == 12 and out == ""
    lines = err.splitlines()
    assert lines[0].startswith("agora-rate-limited search-strict ")
    assert len(marker_lines(err)) == 1
    assert hint_lines(err) == [HINT]
    assert lines.index(HINT) > next(i for i, l in enumerate(lines) if "遠端限流中，沒有完成" in l)


# ---- C-873-4: no other command prints it -------------------------------------------------------------------------

def test_c873_4_show_remote_stopped_does_not_print_the_hint(world, env, run):
    ulids = world(1, local=True)
    open_window()
    code, out, err = run("show", "session", f"agora:{ulids[0]}", "--remote")
    assert code == 12 and out == ""
    assert err.splitlines()[0].startswith("agora-rate-limited show-remote ")
    assert hint_lines(err) == []


@pytest.mark.parametrize("stop", ["deadline", "rate-limited"])
def test_c873_4_a_search_without_strict_that_is_stopped_does_not_print_the_hint(world, env, monkeypatch, run, stop):
    world(1, local=True)

    def stopped(*a, **k):
        if stop == "deadline":
            raise store.DeadlineExceeded("budget", op="sync", budget=1.0, elapsed=1.0)
        raise store.RateLimited(backoff.Hold(next_retry_at=NOW + 12.2, retry_after=13, consecutive=1, scope="default"))

    monkeypatch.setattr(cli.store, "sync", stopped)
    code, out, err = run("search", "session")
    assert code in (11, 12) and out == ""
    assert err.splitlines()[0].startswith(("agora-deadline ", "agora-rate-limited "))
    assert hint_lines(err) == []


# ---- C-873-5: a round that is not throttled holds the lock, across processes -------------------------------------

def test_c873_5_a_plain_search_answers_from_the_local_index_while_a_strict_round_is_listing(env, monkeypatch, tmp_path, run):
    paths = store.Paths.from_env()
    assert not paths.state.exists()           # the premise: a cold machine; the holder's own round makes the directory
    fifo = tmp_path / "ready.fifo"
    os.mkfifo(fifo)
    pid_file = tmp_path / "rclone.pid"
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "-R")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "600")
    monkeypatch.setenv("FAKE_RCLONE_READY_FIFO", str(fifo))
    monkeypatch.setenv("FAKE_RCLONE_DELAY_PID", str(pid_file))
    a = subprocess.Popen([sys.executable, "-m", "agora.cli", "search", "session", "--strict"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    rclone = None
    try:
        with open(fifo) as ready:                           # opens when A's rclone is at its whole listing
            assert ready.readline().strip() == "ready"
        rclone = int(pid_file.read_text())
        assert paths.state.is_dir()                         # A, not throttled, made it
        before = listings(env)
        assert before == 1
        monkeypatch.delenv("FAKE_RCLONE_DELAY_MATCH")       # B is not delayed: if it listed, it would show
        t0 = time.monotonic()
        code, out, err = run("search", "session")
        assert time.monotonic() - t0 < 5
        assert code == 0
        assert err.splitlines().count(BUSY_LINE) == 1
        assert listings(env) == before                      # B made no second listing
    finally:
        if rclone:                                          # only the pid the fake wrote down
            try:
                os.kill(rclone, signal.SIGKILL)
            except ProcessLookupError:
                pass
        a.communicate(timeout=60)
    assert a.returncode != 0                                # its listing died: a strict search says so


def test_c873_5_only_a_round_that_is_not_throttled_makes_the_state_directory_a_throttled_one_stays_absent(env, monkeypatch):
    """The cold-machine cell of #744 C-57 v3 stays: a throttled round finds nothing to ask and does not make the directory."""
    paths = store.Paths.from_env()
    assert not paths.state.exists()
    seen = []
    real = store.Drive.list_sessions

    def spy(self):
        seen.append(paths.state.exists())                    # at the listing
        return real(self)

    monkeypatch.setattr(store.Drive, "list_sessions", spy)
    store.sync(paths, throttle=True)
    assert seen == [False]                                   # "absent": no lock, no directory made for it
    import shutil
    shutil.rmtree(paths.state)
    store.sync(paths, throttle=False)
    assert seen == [False, True]                             # not throttled: the directory is there, the lock was taken


# ---- C-873-6: a round that is not throttled never gives way; the lock always goes ---------------------------------

def test_c873_6_a_round_that_is_not_throttled_lists_when_the_state_is_busy_and_says_nothing(env, capsys):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True)
    holder = start_holder(paths.state)
    try:
        index = store.sync(paths, throttle=False)
        strict = store.sync(paths, strict=True)
    finally:
        release(holder)
    assert listings(env) == 2
    assert index.offline_error is None and strict is not None
    assert BUSY_LINE not in capsys.readouterr().err


def test_c873_6_search_strict_when_the_state_is_busy_lists_once_and_prints_no_busy_line(world, env, run):
    ulids = world(1, local=True)
    paths = store.Paths.from_env()
    holder = start_holder(paths.state)
    try:
        code, out, err = run("search", "session", "--strict")
    finally:
        release(holder)
    assert code == 0 and f"agora:{ulids[0]}" in out
    assert listings(env) == 1
    assert BUSY_LINE not in err


def test_c873_6_the_lock_is_free_after_a_round_that_succeeded_failed_or_ran_out_of_time(world, env, monkeypatch, run):
    world(1, local=True)
    paths = store.Paths.from_env()
    store.sync(paths, throttle=False)
    assert state_is_free(paths)
    with monkeypatch.context() as m:
        m.setenv("FAKE_RCLONE_FAIL", "-R")
        with pytest.raises(store.StoreError):
            store.sync(paths, throttle=False, strict=True)
    assert state_is_free(paths)
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 1)
    code, out, err = run("search", "session", "--strict")
    assert code == 11
    assert state_is_free(paths)


def test_c873_6_an_uploader_the_round_starts_does_not_inherit_the_lock(env, monkeypatch):
    paths = store.Paths.from_env()
    _stage(paths, data_of(1))                                # something waiting in the outbox: the round kicks an uploader
    monkeypatch.delenv("AGORA_UPLOAD")                       # detached, like production
    pid_file = env.parent / "uploader-rclone.pid"
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "copy")    # the uploader's first upload sits there
    monkeypatch.setenv("FAKE_RCLONE_DELAY_COUNT", "1")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "600")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_PID", str(pid_file))
    rclone = None
    try:
        store.sync(paths, throttle=False, kick=True)
        deadline = time.monotonic() + 30
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert pid_file.exists()
        rclone = int(pid_file.read_text())
        assert store.uploader_is_running(paths)              # the child outlived the round...
        assert state_is_free(paths)                          # ...and the round's lock went with the round
    finally:
        if rclone:
            try:
                os.kill(rclone, signal.SIGKILL)
            except ProcessLookupError:
                pass
        deadline = time.monotonic() + 60
        while store.uploader_is_running(paths) and time.monotonic() < deadline:
            time.sleep(0.1)
    assert not store.uploader_is_running(paths)


# ---- C-873-7: inside the throttle a plain search does not touch the lock (no regression) ----------------------------

def test_c873_7_a_plain_search_inside_the_throttle_neither_asks_for_the_lock_nor_lists(world, env, monkeypatch, run):
    world(1, local=True)
    paths = store.Paths.from_env()
    store.sync(paths, throttle=True)
    assert listings(env) == 1 and (paths.state / "last-sync").exists()
    asked = []
    real = inflight.hold
    monkeypatch.setattr(inflight, "hold", lambda d: asked.append(d) or real(d))
    code, out, err = run("search", "session")
    assert code == 0 and asked == [] and listings(env) == 1
    assert BUSY_LINE not in err
