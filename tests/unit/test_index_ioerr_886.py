"""An I/O error while `Index()` opens or sets up is looked at once more under the lock (#886, C-886-1 .. C-886-6).

`SQLITE_IOERR` (and its extended codes) describes the moment, not the file: the unlocked first step
drops its connection and goes to the lock; the setup under the lock runs once more on a new
connection (`_setup_again_on_ioerr`); a second error is raised as it is. Nothing is ever deleted for
an I/O error. `_to_wal`'s retry loop no longer swallows I/O errors (BUSY is still retried).

Deterministic: hooks sit on the methods (`_connect`, `_ready`, `_tx`); the `_to_wal` loop is only
observable through a connection proxy placed by `_connect`. No sleeps, no load, no wall-clock asserts.
Design: docs/design-notes/886-index-ioerr-race.md section 4.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import contextlib
import fcntl
import gc
import os
import sqlite3
import time
import types

import pytest

from agora import cli, store
from test_bulk_download import drive  # noqa: F401  (a fixture `world` needs)
from test_index_autorebuild_872 import (  # noqa: F401  (fixtures and helpers of #872)
    world, rebuilds, unlinks, make_v1, garbage, image, opened, check_ok, damage_lines, stderr_of,
    fake_error, put_sentinel, NS,
)

IOERR_CODES = [
    pytest.param(10, "SQLITE_IOERR", id="plain"),
    pytest.param(266, "SQLITE_IOERR_READ", id="read"),
    pytest.param(522, "SQLITE_IOERR_SHORT_READ", id="short-read"),
    pytest.param(4618, "SQLITE_IOERR_SHMOPEN", id="shmopen"),
]


def ioerr(code=10, name="SQLITE_IOERR"):
    return fake_error(sqlite3.OperationalError, code, name, "disk I/O error")


class Spy:
    """Counts the calls of `Index` methods and `flock(LOCK_EX)`; raises on the calls `fail_on` selects."""

    def __init__(self, monkeypatch):
        self.mp = monkeypatch
        self.calls: dict[str, int] = {}
        self.events: list[str] = []
        self.raised: list[Exception] = []

    def hook(self, name, fail_on, code=10, ename="SQLITE_IOERR"):
        real = getattr(store.Index, name)
        spy = self

        def wrapper(obj, *a, **k):
            n = spy.calls[name] = spy.calls.get(name, 0) + 1
            if fail_on(n):
                exc = ioerr(code, ename)
                spy.raised.append(exc)
                spy.events.append(f"{name}#{n}:fail")
                raise exc
            spy.events.append(f"{name}#{n}")
            return real(obj, *a, **k)

        self.mp.setattr(store.Index, name, wrapper)

    def count(self, name):
        return self.calls.get(name, 0)

    def watch_flock(self):
        real = fcntl.flock
        spy = self

        def counting(fd, op):
            if op == fcntl.LOCK_EX:
                spy.calls["flock"] = spy.calls.get("flock", 0) + 1
                spy.events.append("flock")
            return real(fd, op)

        self.mp.setattr(fcntl, "flock", counting)


class WalProxy:
    """The `_connect` layer: a connection that fails `PRAGMA journal_mode = WAL` as `plan(n)` says (the
    exception to raise, or None) and delegates everything else - attributes included (`_tx` reads
    `in_transaction` on its error path) - to the real connection."""

    def __init__(self, db, state, plan):
        self._db, self._state, self._plan = db, state, plan

    def execute(self, sql, *a):
        if sql == "PRAGMA journal_mode = WAL":
            self._state["wal"] += 1
            exc = self._plan(self._state["wal"])
            if exc is not None:
                self._state["raised"].append(exc)
                raise exc
        return self._db.execute(sql, *a)

    def __getattr__(self, name):
        return getattr(self._db, name)


def proxy_wal(monkeypatch, plan):
    state = {"wal": 0, "connect": 0, "raised": []}
    real = store.Index._connect

    def connect(self, path):
        state["connect"] += 1
        real(self, path)
        self.db = WalProxy(self.db, state, plan)

    monkeypatch.setattr(store.Index, "_connect", connect)
    return state


def no_damage(capsys, rebuilds_, unlinks_, *, rebuilt=()):
    assert damage_lines(capsys) == []
    assert unlinks_ == [] and list(rebuilds_) == list(rebuilt)


# --- C-886-1: an I/O error in the unlocked first step: look again under the lock


@pytest.mark.parametrize("code,name", IOERR_CODES)
@pytest.mark.parametrize("where", ["ready", "connect"])
def test_c1_ioerr_in_the_first_step_goes_to_the_lock_and_succeeds(
        world, capsys, monkeypatch, rebuilds, unlinks, where, code, name):
    """C-886-1: one I/O error in the first step (`_ready` or `_connect`) of a healthy index: Index() succeeds;
    flock(LOCK_EX) comes once, after the failure; `_connect` twice (first step + setup); nothing deleted
    or rebuilt, no damage line, the files as they were."""
    before = image(world.paths)
    spy = Spy(monkeypatch)
    spy.hook("_ready" if where == "ready" else "_connect", lambda n: n == 1, code, name)
    if where == "ready":
        spy.hook("_connect", lambda n: False)
    spy.watch_flock()
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert spy.count("flock") == 1
    assert spy.events.index("flock") > min(i for i, e in enumerate(spy.events) if e.endswith(":fail"))
    assert spy.count("_connect") == 2
    no_damage(capsys, rebuilds, unlinks)
    assert stderr_of(capsys) == ""
    gc.collect()
    assert image(world.paths) == before


# --- C-886-2: under the lock, one I/O error is looked at once more on a new connection


def count_and_fail(monkeypatch, name, fail_on):
    spy = Spy(monkeypatch)
    spy.hook("_connect", lambda n: False)
    if name == "_tx":
        real = store.Index._tx
        calls = spy.calls

        @contextlib.contextmanager
        def tx(self):
            n = calls["_tx"] = calls.get("_tx", 0) + 1
            if fail_on(n):
                exc = ioerr()
                spy.raised.append(exc)
                raise exc
            with real(self):
                yield

        monkeypatch.setattr(store.Index, "_tx", tx)
    else:
        spy.hook(name, fail_on)
    return spy


def test_c2a_ready_under_the_lock_fails_once(world, capsys, monkeypatch, rebuilds, unlinks):
    """C-886-2a: v1 index (so the lock is reached); `_ready` call 2 (first under the lock) raises: success,
    `_ready` 3 calls, `_connect` 2 (first step + the redo: the redo drops the old connection)."""
    make_v1(world.db)
    spy = count_and_fail(monkeypatch, "_ready", lambda n: n == 2)
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert (spy.count("_ready"), spy.count("_connect")) == (3, 2)
    no_damage(capsys, rebuilds, unlinks, rebuilt=[1])
    check_ok(world)


def test_c2b_ddl_under_the_lock_fails_once(world, capsys, monkeypatch, rebuilds, unlinks):
    """C-886-2b: v1 index; the first `_tx` (the DDL) raises: success, `_connect` 2."""
    make_v1(world.db)
    spy = count_and_fail(monkeypatch, "_tx", lambda n: n == 1)
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert spy.count("_connect") == 2
    no_damage(capsys, rebuilds, unlinks, rebuilt=[1])
    check_ok(world)


def test_c2c_to_wal_fails_once_and_the_redo_keeps_wal_and_shm(world, capsys, monkeypatch, rebuilds, unlinks):
    """C-886-2c: `PRAGMA journal_mode = WAL` raises I/O once (connection proxy): success with exactly 2
    attempts (one per `_setup`: no loop), `_connect` 2; the redo does not delete the -wal / -shm of a
    database that exists."""
    keeper = sqlite3.connect(world.db, isolation_level=None)    # keeps a -wal / -shm beside the file
    keeper.execute("PRAGMA user_version = 1")
    wal = [world.paths.cache / "index.sqlite-wal", world.paths.cache / "index.sqlite-shm"]
    assert all(p.exists() for p in wal), "premise: -wal and -shm exist"
    removed = []
    real_unlink = type(wal[0]).unlink

    def watching(self, *a, **k):
        if self.name.endswith(("-wal", "-shm")):
            removed.append(self.name)
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(type(wal[0]), "unlink", watching)
    state = proxy_wal(monkeypatch, lambda n: ioerr() if n == 1 else None)
    rebuilds.clear()
    capsys.readouterr()
    try:
        assert opened(world.paths) == world.ulids
    finally:
        keeper.close()

    assert state["wal"] == 2 and state["connect"] == 2
    assert removed == []
    no_damage(capsys, rebuilds, unlinks, rebuilt=[1])
    check_ok(world)


@pytest.mark.parametrize("where", ["ready", "tx", "connect", "wal"])
def test_c2d_a_second_failure_is_raised_as_it_is(world, capsys, monkeypatch, rebuilds, unlinks, where):
    """C-886-2d: the failing call fails again on the redo: that exception object comes out; files unchanged,
    nothing rebuilt or deleted, stderr empty; total calls bounded (no third attempt)."""
    if where != "ready":
        make_v1(world.db)           # a healthy index would return before these calls
    before = image(world.paths)
    state = None
    if where == "wal":
        state = proxy_wal(monkeypatch, lambda n: ioerr())
        spy = Spy(monkeypatch)
    elif where == "tx":
        spy = count_and_fail(monkeypatch, "_tx", lambda n: True)
    else:
        spy = Spy(monkeypatch)
        spy.hook("_ready" if where == "ready" else "_connect", lambda n: True)
        if where == "ready":
            spy.hook("_connect", lambda n: False)
    rebuilds.clear()
    capsys.readouterr()

    with pytest.raises(sqlite3.OperationalError) as raised:
        store.Index(world.paths)

    last = (state["raised"] if state else spy.raised)[-1]
    assert raised.value is last and raised.value.sqlite_errorcode == 10
    if where == "wal":
        assert state["wal"] == 2
    else:
        assert {"ready": spy.count("_ready"), "tx": spy.count("_tx"), "connect": spy.count("_connect")}[where] == (
            3 if where in ("ready", "connect") else 2)
    for e in (state["raised"] if state else spy.raised):
        e.__traceback__ = None      # the tracebacks hold the half-opened connection
    del raised
    gc.collect()
    assert image(world.paths) == before
    no_damage(capsys, rebuilds, unlinks)
    assert stderr_of(capsys) == ""


# --- C-886-3: a lasting I/O error is raised (the same as C-872-9, with the retry's counts)


def test_c3a_ready_always_failing_is_three_calls_and_the_same_exception(world, capsys, monkeypatch, rebuilds, unlinks):
    """C-886-3 (a): first step 1 + under the lock 2 = 3 calls; the exception raised is the very object."""
    before = image(world.paths)
    exc = ioerr()
    calls = {"n": 0}

    def boom(self):
        calls["n"] += 1
        raise exc

    monkeypatch.setattr(store.Index, "_ready", boom)
    rebuilds.clear()
    capsys.readouterr()
    with pytest.raises(sqlite3.OperationalError) as raised:
        store.Index(world.paths)
    assert raised.value is exc and calls["n"] == 3
    exc.__traceback__ = None
    del raised
    gc.collect()
    assert image(world.paths) == before
    no_damage(capsys, rebuilds, unlinks)
    assert stderr_of(capsys) == ""


@pytest.mark.parametrize("where", ["_tx", "_to_wal"])
def test_c3b_under_the_lock_only_two_attempts(world, capsys, monkeypatch, rebuilds, unlinks, where):
    """C-886-3 (b): v1 index; `_tx` / `_to_wal` always failing: 2 calls (the lock section only)."""
    make_v1(world.db)
    spy = count_and_fail(monkeypatch, where, lambda n: True)
    capsys.readouterr()
    with pytest.raises(sqlite3.OperationalError) as raised:
        store.Index(world.paths)
    assert raised.value is spy.raised[-1] and spy.count(where) == 2
    no_damage(capsys, rebuilds, unlinks)


def test_c3c_cli_exits_error_and_leaves_the_index_alone(world, capsys, monkeypatch):
    """C-886-3 (c): `search session --no-sync` with an I/O error that never goes away: a non-zero exit, the message
    on stderr, the index file byte for byte as it was."""
    before = world.db.read_bytes()

    def boom(self):
        raise ioerr()

    monkeypatch.setattr(store.Index, "_ready", boom)
    capsys.readouterr()
    code = cli.main(["search", "session", "--no-sync"])
    assert code == cli.EXIT_ERROR       # the CLI turns the unexpected error into EXIT_ERROR (2), not 1
    assert "disk I/O error" in capsys.readouterr().err
    assert world.db.read_bytes() == before


# --- C-886-4: an I/O error never deletes anything


def test_c4a_ioerr_never_deletes(world, capsys, monkeypatch, rebuilds, unlinks):
    """C-886-4 (a): an I/O error in the first step and two under the lock: no unlink of the index at all."""
    spy = Spy(monkeypatch)
    spy.hook("_ready", lambda n: True)
    capsys.readouterr()
    with pytest.raises(sqlite3.OperationalError):
        store.Index(world.paths)
    assert unlinks == [] and list(rebuilds) == []


def test_c4b_ioerr_then_real_damage_deletes_once(world, capsys, monkeypatch, unlinks):
    """C-886-4 (b): garbage file; the first attempt under the lock (`_connect` call 2) gets an I/O error; the
    redo (call 3) finds the real NOTADB: one delete, one damage line, a whole index."""
    garbage(world.db)
    spy = Spy(monkeypatch)
    spy.hook("_connect", lambda n: n == 2)      # 1: first step (real NOTADB); 2: under the lock (I/O); 3: the redo (NOTADB); 4: after the delete
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert len(unlinks) == 1 and len(damage_lines(capsys)) == 1
    check_ok(world)


def test_c4c_ioerr_in_the_setup_after_the_delete_is_looked_at_again(world, capsys, monkeypatch, unlinks):
    """C-886-4 (c): damage -> delete -> the new file's setup gets one I/O error -> again, success: still one
    delete, one damage line."""
    garbage(world.db)
    spy = Spy(monkeypatch)
    spy.hook("_setup", lambda n: n == 2)        # 1: the damaged file (NOTADB, real); 2: after the delete (I/O); 3: the redo
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert len(unlinks) == 1 and len(damage_lines(capsys)) == 1
    check_ok(world)


# --- C-886-5: the `_to_wal` loop still retries BUSY, not I/O errors


def busy():
    return fake_error(sqlite3.OperationalError, 5, "SQLITE_BUSY", "database is locked")


def test_c5_busy_is_retried_inside_to_wal_and_succeeds(world, capsys, monkeypatch):
    """C-886-5: BUSY on the first 3 attempts, then the real statement: success, more than 2 attempts."""
    make_v1(world.db)
    state = proxy_wal(monkeypatch, lambda n: busy() if n <= 3 else None)
    capsys.readouterr()
    assert opened(world.paths) == world.ulids
    assert state["wal"] > 2
    check_ok(world)


def test_c5_busy_that_lasts_is_raised_after_the_deadline_with_many_attempts(world, monkeypatch):
    """C-886-5: BUSY every time; a fake clock (+0.1 s per call) makes the deadline come after a fixed number
    of attempts: BUSY raised when the time is up; > 2 attempts (no wall clock involved)."""
    make_v1(world.db)
    now = [0.0]

    def tick():
        now[0] += 0.1
        return now[0]

    monkeypatch.setattr(store, "time", types.SimpleNamespace(
        monotonic=tick, sleep=lambda s: None, time=time.time))
    state = proxy_wal(monkeypatch, lambda n: busy())
    with pytest.raises(sqlite3.OperationalError) as raised:
        store.Index(world.paths)
    assert raised.value.sqlite_errorcode == 5 and state["wal"] > 2


# --- C-886-6: the winner swapped the file in between (a fixed interleaving instead of load)


def test_c6_a_winner_that_swapped_the_file_in_is_used_as_it_is(world, capsys, monkeypatch, rebuilds, unlinks):
    """C-886-6: the first step gets an I/O error; before we take the lock a good index with a sentinel (not in
    the mirror) is put in place: Index() sees it - not deleted, not rebuilt, no damage line."""
    original = world.db.read_bytes()
    sentinel = put_sentinel(world.paths)
    winner = world.db.read_bytes()
    world.db.write_bytes(original)
    for n in ("-wal", "-shm"):
        (world.paths.cache / f"index.sqlite{n}").unlink(missing_ok=True)
    seen = {}
    real = fcntl.flock

    def late(fd, op):
        if op == fcntl.LOCK_EX and "inode" not in seen:
            tmp = world.db.with_name("winner.tmp")
            tmp.write_bytes(winner)
            os.replace(tmp, world.db)
            seen["inode"] = world.db.stat().st_ino
        return real(fd, op)

    monkeypatch.setattr(fcntl, "flock", late)
    Spy(monkeypatch).hook("_ready", lambda n: n == 1)
    unlinks.clear()
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids | {sentinel}
    assert world.db.stat().st_ino == seen["inode"]
    no_damage(capsys, rebuilds, unlinks)
