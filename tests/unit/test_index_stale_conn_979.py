"""#979: discard the probe connection before waiting for the exclusive lock."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import fcntl
import os
import sqlite3

import pytest

from agora import store
from test_bulk_download import drive  # noqa: F401
from test_index_autorebuild_872 import (  # noqa: F401
    world, make_v1, put_sentinel, opened, damage_lines, fake_error,
)


def test_stale_connection_from_unlocked_probe_is_dropped_before_lock(world, monkeypatch, capsys):
    """Deterministic (#979): `_ready()` returns False on an old-version index (no exception); before
    `flock(LOCK_EX)` returns, a winner replaces `index.sqlite` with a healthy v2 index holding a
    sentinel row. After the lock is acquired, `Index()` must open the winner's new file — not keep
    using the unlinked old inode."""
    sentinel = put_sentinel(world.paths)
    good = world.db.read_bytes()
    make_v1(world.db)           # `_ready()` returns False without raising

    seen = {}
    real_flock = fcntl.flock

    def winner_replaces(fd, op):
        if op == fcntl.LOCK_EX and "inode" not in seen:
            assert not hasattr(instance[0], "db")
            tmp = world.db.with_name("winner.tmp")
            tmp.write_bytes(good)
            os.replace(tmp, world.db)
            seen["inode"] = world.db.stat().st_ino
        return real_flock(fd, op)

    instance = []
    original_connect = store.Index._connect

    def capture(self, path):
        instance[:] = [self]
        return original_connect(self, path)

    monkeypatch.setattr(store.Index, "_connect", capture)
    monkeypatch.setattr(fcntl, "flock", winner_replaces)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids | {sentinel}
    assert world.db.stat().st_ino == seen["inode"]
    assert damage_lines(capsys) == []


def test_c979_1_healthy_probe_takes_only_shared_lock(world, monkeypatch):
    ops = []
    real_flock = fcntl.flock
    def record(fd, op):
        ops.append(op)
        return real_flock(fd, op)
    monkeypatch.setattr(fcntl, "flock", record)
    index = store.Index(world.paths)
    try:
        assert ops == [fcntl.LOCK_SH]
    finally:
        index._drop_connection()


@pytest.mark.parametrize("outcome", ["not_ready", "corrupt", "ioerr"])
def test_c979_2_probe_drops_connection_under_shared_lock(world, monkeypatch, outcome):
    if outcome == "not_ready":
        make_v1(world.db)
    real_ready = store.Index._ready
    real_drop = store.Index._drop_connection
    calls = []
    def ready(self):
        if not calls and outcome != "not_ready":
            code = sqlite3.SQLITE_CORRUPT if outcome == "corrupt" else sqlite3.SQLITE_IOERR
            raise fake_error(sqlite3.DatabaseError, code, "TEST", "test error")
        return real_ready(self)
    def drop(self):
        if not calls:
            with open(world.paths.cache / "index.lock", "a") as other:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            calls.append(1)
        return real_drop(self)
    monkeypatch.setattr(store.Index, "_ready", ready)
    monkeypatch.setattr(store.Index, "_drop_connection", drop)
    index = store.Index(world.paths)
    assert calls == [1]
    index._drop_connection()


def _rebuilding_writer(paths, channel):
    original = store.Index.rebuild_from_mirror

    def paused_rebuild(self, paths):
        channel.send("rebuilding")
        assert channel.recv() == "continue"
        return original(self, paths)

    store.Index.rebuild_from_mirror = paused_rebuild
    try:
        index = store.Index(paths)
        index._drop_connection()
        channel.send("rebuilt")
    finally:
        channel.close()


def _reader_during_rebuild(paths, channel):
    original = fcntl.flock
    original_ready = store.Index._ready
    blocked = False

    def observing(fd, op):
        nonlocal blocked
        if op == fcntl.LOCK_SH:
            try:
                original(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                blocked = True
                channel.send("blocked")
            else:
                original(fd, fcntl.LOCK_UN)
                channel.send("unexpectedly-unlocked")
        return original(fd, op)

    def ready(self):
        if not blocked:
            channel.send("probe-before-lock")
        return original_ready(self)

    fcntl.flock = observing
    store.Index._ready = ready
    try:
        channel.send(("result", opened(paths)))
    finally:
        channel.close()


def test_reader_waits_for_rebuild_and_reads_finished_index(world):
    """An actual rebuilding writer holds EX until the mirror is fully indexed."""
    import multiprocessing

    make_v1(world.db)
    ctx = multiprocessing.get_context("fork")
    writer_parent, writer_child = ctx.Pipe()
    reader_parent, reader_child = ctx.Pipe()
    writer = ctx.Process(target=_rebuilding_writer, args=(world.paths, writer_child))
    reader = ctx.Process(target=_reader_during_rebuild, args=(world.paths, reader_child))
    writer.start()
    try:
        assert writer_parent.poll(30), "writer did not reach rebuild"
        assert writer_parent.recv() == "rebuilding"
        reader.start()
        assert reader_parent.poll(30), "reader did not attempt the shared lock"
        assert reader_parent.recv() == "blocked"
        writer_parent.send("continue")
        assert writer_parent.poll(30), "writer did not finish"
        assert writer_parent.recv() == "rebuilt"
        assert reader_parent.poll(30), "reader did not finish"
        assert reader_parent.recv() == ("result", world.ulids)
        writer.join(30)
        reader.join(30)
        assert writer.exitcode == reader.exitcode == 0
    finally:
        for process in (writer, reader):
            if process.pid is not None:
                if process.is_alive():
                    process.terminate()
                process.join(30)
        writer_parent.close()
        writer_child.close()
        reader_parent.close()
        reader_child.close()
