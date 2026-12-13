"""#744 PR-B: `Deadline` and the abortable `Drive._run` (C-1 .. C-5 at the Drive level, C-11)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import fcntl
import json
import math
import os
import time
from pathlib import Path

import pytest

from agora import deadline as dl, store
from agora.errors import InputError
from test_segment_write import env  # noqa: F401


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _calls(env: Path) -> list[list[str]]:
    log = env.parent / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


# ---- C-1 ---------------------------------------------------------------------------------

def test_c1_counts_down_and_never_below_zero():
    clock = Clock()
    d = dl.Deadline(10, clock=clock)
    assert d.remaining() == 10 and not d.expired() and d.budget() == 10 and d.elapsed() == 0
    clock.now += 4
    assert d.remaining() == 6 and d.elapsed() == 4
    clock.now += 5.999
    assert not d.expired()
    clock.now += 0.001
    assert d.remaining() == 0 and d.expired()          # exactly used up
    clock.now += 50
    assert d.remaining() == 0.0 and d.expired()


@pytest.mark.parametrize("bad", [0, -1, math.nan, math.inf, -math.inf, "5", None, True])
def test_c1_bad_seconds_raise_value_error(bad):
    with pytest.raises(ValueError):
        dl.Deadline(bad)


# ---- C-2 (env parsing; the command-level half is in test_deadline_commands_744) ------------

def test_c2_from_env_default_and_value(monkeypatch):
    monkeypatch.delenv(dl.REMOTE_ENV, raising=False)
    assert dl.from_env(dl.REMOTE_ENV, 60).budget() == 60
    monkeypatch.setenv(dl.REMOTE_ENV, "2.5")
    assert dl.from_env(dl.REMOTE_ENV, 60).budget() == 2.5
    monkeypatch.setenv(dl.REMOTE_ENV, "86400")
    assert dl.from_env(dl.REMOTE_ENV, 60).budget() == 86400


@pytest.mark.parametrize("bad", ["abc", "0", "-3", "nan", "inf", "-inf", "86400.1", "1e9", "1,5"])
def test_c2_from_env_bad_value_names_the_variable(monkeypatch, bad):
    monkeypatch.setenv(dl.WRITEBACK_SYNC_ENV, bad)
    with pytest.raises(InputError) as info:
        dl.from_env(dl.WRITEBACK_SYNC_ENV, 15)
    assert dl.WRITEBACK_SYNC_ENV in str(info.value)


def test_c2_env_names_and_defaults():
    assert dl.REMOTE_ENV == "AGORA_REMOTE_DEADLINE_SECONDS" and dl.REMOTE_DEFAULT == 60
    assert dl.WRITEBACK_SYNC_ENV == "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS" and dl.WRITEBACK_SYNC_DEFAULT == 15


# ---- C-3 ---------------------------------------------------------------------------------

def test_c3_expired_deadline_starts_no_rclone(env, monkeypatch):
    paths = store.Paths.from_env()
    clock = Clock()
    d = dl.Deadline(10, clock=clock)
    drive = store.Drive(paths, deadline=d)
    drive._run("mkdir", "gdrive:agora", root=False)
    n = len(_calls(env))
    clock.now += 10
    monkeypatch.setattr(store.Drive, "folder_id", lambda self: pytest.fail("folder_id before the deadline check"))
    with pytest.raises(store.DeadlineExceeded) as info:
        drive._run("lsjson", "gdrive:sessions")
    assert len(_calls(env)) == n
    assert store.classify(info.value) == "deadline" and info.value.budget == 10


def test_c3_timeout_is_min_of_own_limit_and_remaining(env, monkeypatch):
    paths = store.Paths.from_env()
    clock = Clock()
    seen = []

    def fake(cmd, timeout):
        seen.append(timeout)
        return store.subprocess.CompletedProcess(cmd, 0, b"[]", b"")

    monkeypatch.setattr(store, "_communicate", fake)
    drive = store.Drive(paths, deadline=dl.Deadline(10, clock=clock))
    clock.now += 4
    drive._run("lsjson", "x", root=False, timeout=3)
    drive._run("lsjson", "x", root=False, timeout=30)
    drive._run("lsjson", "x", root=False)
    assert seen == [3, 6, 6]
    store.Drive(paths)._run("lsjson", "x", root=False)
    assert seen[-1] == 300                               # #777: hard per-call ceiling


def test_c3_drive_without_deadline_is_unchanged(env):
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    assert drive.deadline is None
    drive._run("mkdir", "gdrive:agora", root=False)
    assert drive._run("lsjson", "gdrive:", "--dirs-only", root=False)


# ---- C-4 ---------------------------------------------------------------------------------

def _hang(monkeypatch, env, tmp_path, *, ignore_term=False):
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "300")
    pids = tmp_path / "pids"
    monkeypatch.setenv("FAKE_RCLONE_SPAWN_CHILD", str(pids))
    if ignore_term:
        monkeypatch.setenv("FAKE_RCLONE_IGNORE_TERM", "1")
    return pids


@pytest.mark.parametrize("ignore_term", [False, True])
def test_c4_timeout_stops_rclone_and_its_child(env, monkeypatch, tmp_path, ignore_term):
    paths = store.Paths.from_env()
    store.Drive(paths)._run("mkdir", "gdrive:agora", root=False)
    drive = store.Drive(paths, deadline=dl.Deadline(1.0))
    drive._run("mkdir", "gdrive:agora", root=False)
    drive.settings = {"folders": {"agora": "agora"}}
    pids = _hang(monkeypatch, env, tmp_path, ignore_term=ignore_term)
    t0 = time.monotonic()
    with pytest.raises(store.DeadlineExceeded):
        drive._run("lsjson", "gdrive:sessions")
    took = time.monotonic() - t0
    assert took < 1.0 + 5.0
    rclone_pid, child_pid = map(int, pids.read_text().split())
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and (_alive(rclone_pid) or _alive(child_pid)):
        time.sleep(0.05)
    assert not _alive(rclone_pid) and not _alive(child_pid)


def test_c4_rclone_runs_in_its_own_session(env, monkeypatch, tmp_path):
    seen = {}
    real = store.subprocess.Popen

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)

    monkeypatch.setattr(store.subprocess, "Popen", spy)
    store.Drive(store.Paths.from_env())._run("mkdir", "gdrive:agora", root=False)
    assert seen.get("start_new_session") is True


def test_c4_staging_lock_wait_is_in_the_budget(env, monkeypatch):
    paths = store.Paths.from_env()
    paths.cache.mkdir(parents=True, exist_ok=True)
    holder = open(paths.staging_lock, "a")
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        drive = store.Drive(paths, deadline=dl.Deadline(1.0))
        drive.settings = {"folders": {"agora": "agora"}}
        ulids = [f"01GXX{i:021d}" for i in range(store.BULK_DOWNLOAD_MIN + 1)]
        t0 = time.monotonic()
        with pytest.raises(store.DeadlineExceeded) as info:
            drive.download_many(ulids, paths.mirror, {u: "0" * 32 for u in ulids})
        assert time.monotonic() - t0 < 1.0 + 3.0
        assert info.value.op == "lock"
        assert not any(c[:1] == ["copy"] or "copy" in c for c in _calls(env))
    finally:
        holder.close()


def test_c4_config_lock_wait_is_in_the_budget(env):
    paths = store.Paths.from_env()
    paths.config.mkdir(parents=True, exist_ok=True)
    holder = open(paths.config / "config.json.lock", "a")
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        drive = store.Drive(paths, deadline=dl.Deadline(1.0))
        t0 = time.monotonic()
        with pytest.raises(store.DeadlineExceeded) as info:
            drive.folder_id()
        assert time.monotonic() - t0 < 1.0 + 3.0
        assert info.value.op == "lock"
        assert not any("mkdir" in c for c in _calls(env))
    finally:
        holder.close()


def test_c4_locks_without_deadline_unchanged(env):
    paths = store.Paths.from_env()
    with store._staging_lock(paths) as got:
        assert got is True
    with store._config_lock(paths):
        pass


# ---- C-5 (class level) / C-11 ------------------------------------------------------------

def test_c5_deadline_exceeded_is_a_store_error_and_not_not_found():
    e = store.DeadlineExceeded("x", op="lsjson", budget=3, elapsed=3.1)
    assert isinstance(e, store.StoreError) and e.returncode is None
    assert (e.op, e.budget, e.elapsed) == ("lsjson", 3, 3.1)
    assert store.classify(e) == "deadline"


@pytest.mark.parametrize("message,rc,kind", [
    ("rclone lsjson 失敗（rc=3）：x", 3, "not-found"),
    ("rclone lsjson 失敗（rc=1）：directory not found", 1, "not-found"),
    ("rclone lsjson 失敗：lookup x: No Such Host", 1, "offline"),
    ("Network is unreachable", 1, "offline"),
    ("connection refused", 7, "offline"),
    ("dial tcp 1.2.3.4:443", 1, "offline"),
    ("read: I/O Timeout", 1, "offline"),
    ("net/http: TLS handshake timeout", 1, "offline"),
    ("rateLimitExceeded", 1, "other"),
    ("userRateLimitExceeded", 1, "other"),
    ("RATE_LIMIT_EXCEEDED", 1, "other"),
    ("googleapi: Error 429: too many", 1, "other"),
    ("500 backend error", 1, "other"),
    ("叫不起 rclone", None, "other"),
    ("connection refused", None, "other"),        # no process answer: not "offline"
])
def test_c11_classify_table(message, rc, kind):
    assert store.classify(store.StoreError(message, returncode=rc)) == kind


def test_777_rclone_calls_have_hard_limits_without_command_deadline(env, monkeypatch):
    seen = []
    def communicate(cmd, timeout):
        seen.append(timeout)
        return __import__('subprocess').CompletedProcess(cmd, 0, b'', b'')
    monkeypatch.setattr(store, '_communicate', communicate)
    drive = store.Drive(store.Paths.from_env())
    drive._run('lsjson', 'gdrive:', root=False)
    drive._run('copy', 'source', 'gdrive:', root=False)
    assert seen == [300, 1800]


def test_777_rclone_limit_honours_override_and_shorter_deadline(env, monkeypatch):
    seen = []
    def communicate(cmd, timeout):
        seen.append(timeout)
        return __import__('subprocess').CompletedProcess(cmd, 0, b'', b'')
    monkeypatch.setattr(store, '_communicate', communicate)
    monkeypatch.setenv('AGORA_RCLONE_CALL_TIMEOUT_SECONDS', '40')
    clock = Clock()
    drive = store.Drive(store.Paths.from_env(), deadline=dl.Deadline(25, clock=clock))
    drive._run('lsjson', 'gdrive:', root=False)
    assert seen == [25]
    store.Drive(store.Paths.from_env())._run('lsjson', 'gdrive:', root=False)
    assert seen[-1] == 40


@pytest.mark.parametrize("value", ["bad", "0", "-1", "nan", "inf"])
def test_777_invalid_rclone_limit_does_not_start_process(env, monkeypatch, value):
    monkeypatch.setenv("AGORA_RCLONE_CALL_TIMEOUT_SECONDS", value)
    monkeypatch.setattr(store, "_communicate", lambda *a: pytest.fail("rclone started"))
    with pytest.raises(store.StoreError, match="AGORA_RCLONE_CALL_TIMEOUT_SECONDS"):
        store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:", root=False)
