"""#979: a connection opened before `index.lock` must be dropped before waiting on the lock.

When `_ready()` returned `False` (no exception), `Index.__init__` kept `self.db` open while waiting
on `fcntl.flock(lock, LOCK_EX)`. If another process replaced `index.sqlite` in that window, `_setup`
reused the stale connection to the unlinked inode instead of opening the winner's new file.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import fcntl
import os

from agora import store
from test_bulk_download import drive  # noqa: F401
from test_index_autorebuild_872 import (  # noqa: F401
    world, make_v1, put_sentinel, opened, damage_lines,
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
            tmp = world.db.with_name("winner.tmp")
            tmp.write_bytes(good)
            os.replace(tmp, world.db)
            seen["inode"] = world.db.stat().st_ino
        return real_flock(fd, op)

    monkeypatch.setattr(fcntl, "flock", winner_replaces)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids | {sentinel}
    assert world.db.stat().st_ino == seen["inode"]
    assert damage_lines(capsys) == []
