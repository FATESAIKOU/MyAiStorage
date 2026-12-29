"""memrecall PR-3b: atomic rebuild, index lock, read-only status, read transactions, unindexed
`neighbors` (#738; contracts C-26..C-30 of docs/design-notes/738-memrecall.md)."""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import hashlib
import json
import os
import select
import sqlite3
import subprocess
import sys

import pytest

from memrecall import cli, indexer, retrieve, store
from memrecall.agora_cli import AgoraCli
from _memrecall_world import world  # noqa: F401


def U(n: int) -> str:
    return f"01JA{n:022d}"


@pytest.fixture
def env(world, monkeypatch, capsys):
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    monkeypatch.setenv("MEMRECALL_AGORA_CMD", f"{sys.executable} {world.cli.cmd[1]}")

    def run(*args):
        capsys.readouterr()
        code = cli.main(list(args))
        out, err = capsys.readouterr()
        return code, out, err
    return run


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stale_version(world):
    """Index one session, then make the file look like an older schema; returns its path."""
    world.put(U(1), "old body\n")
    world.run()
    world.store.db.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
    world.store.close()
    return world.state / store.DB_NAME


# --- C-26: the rebuild is written beside and swapped in whole ---------------------------------

def test_c26_rebuild_writes_new_file_and_swaps_in_only_after_the_round(world, env, monkeypatch):
    path = stale_version(world)
    world.put(U(2), "new body\n")
    before = (sha(path), path.stat().st_mtime_ns)
    seen = {}
    real_list, real_commit = AgoraCli.list_sessions, store.Store.commit_rebuild

    def spy_list(self):
        new = world.state / store.NEW_NAME
        seen["list"] = (sha(path), path.stat().st_mtime_ns, new.exists() and oct(new.stat().st_mode & 0o777))
        return real_list(self)

    def spy_commit(self):
        seen["commit"] = (sha(path), path.stat().st_mtime_ns)
        return real_commit(self)
    monkeypatch.setattr(AgoraCli, "list_sessions", spy_list)
    monkeypatch.setattr(store.Store, "commit_rebuild", spy_commit)
    assert env("index", "--all")[0] == 0
    assert seen["list"] == (*before, "0o600") and seen["commit"] == before     # old file untouched until the swap
    assert not (world.state / store.NEW_NAME).exists()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    fresh = store.Store(world.state, readonly=True)
    assert fresh.get_meta("schema_version") == str(store.SCHEMA_VERSION)
    assert fresh.chunk_texts(U(2)) == ["new body"]
    fresh.close()


def test_c26_listing_failure_leaves_the_old_bytes_and_find_still_exits_3(world, env):
    path = stale_version(world)
    before = path.read_bytes()
    world.set(search_exit=1)
    code, _out, err = env("index", "--all")
    assert code == 3 and "agora unavailable" in err
    assert path.read_bytes() == before and not (world.state / store.NEW_NAME).exists()
    code, out, err = env("find", "old body")
    assert code == 3 and out == "" and "memrecall index" in err


def test_c26_a_leftover_new_file_is_overwritten_and_find_never_reads_it(world, env):
    path = stale_version(world)
    junk = world.state / store.NEW_NAME
    junk.write_bytes(b"crashed last time")
    junk.chmod(0o644)
    assert env("find", "old body")[0] == 3                      # `.new` is not an index
    assert junk.read_bytes() == b"crashed last time"
    assert env("index", "--all")[0] == 0
    assert not junk.exists() and sqlite3.connect(path).execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == str(store.SCHEMA_VERSION)


# --- C-27: status / find / neighbors only read -------------------------------------------------

@pytest.mark.parametrize("cmd", [("status",), ("find", "old body"), ("neighbors", U(1))])
def test_c27_read_commands_do_not_rebuild_on_a_version_mismatch(world, env, cmd):
    path = stale_version(world)
    before = path.read_bytes()
    code, _out, err = env(*cmd)
    assert code == 3 and "memrecall index" in err
    assert path.read_bytes() == before and not (world.state / store.NEW_NAME).exists()


@pytest.mark.parametrize("cmd", [("status",), ("find", "old body"), ("neighbors", U(1))])
def test_c27_read_commands_do_not_chmod(world, env, cmd):
    world.put(U(1), "old body\n")
    world.run()
    world.store.close()
    path = world.state / store.DB_NAME
    path.chmod(0o644)
    assert env(*cmd)[0] == 0
    assert oct(path.stat().st_mode & 0o777) == "0o644"


# --- C-28: one `index` at a time ---------------------------------------------------------------

HOLDER = ("import sys\nfrom pathlib import Path\nfrom memrecall.store import IndexLock\n"
          "lock = IndexLock(Path(sys.argv[1]))\nassert lock.acquire()\n"
          "Path(sys.argv[2]).write_text('ready')\nprint('ready', flush=True)\nsys.stdin.read()\n")


def _start_holder(state, ready):
    holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(state), str(ready)],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    # `poll`, not `select`: `select()` refuses a descriptor >= FD_SETSIZE, and the whole suite in
    # one process (#823) can hand this child's stdout a number above 1024. Same 30 s hard limit.
    ready_watch = select.poll()
    ready_watch.register(holder.stdout, select.POLLIN)
    if not ready_watch.poll(30_000):                            # handshake with a hard limit
        holder.kill()
        holder.wait()
        pytest.fail("lock holder never became ready")
    assert holder.stdout.readline().strip() == "ready" and ready.exists()
    return holder


def _index_subprocess(tmp_path, timeout=60):
    """`memrecall index` in its own process: a lock regression that blocks fails fast, not hangs."""
    try:
        return subprocess.run([sys.executable, "-c", f"import sys; from memrecall import cli, store; store.FORBIDDEN_ROOTS = ({str(tmp_path / 'forbidden')!r},); cli.LOCK_WAIT_S = 0; sys.exit(cli.main(['index', '--all']))"],
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        pytest.fail(f"second index blocked for {timeout}s instead of returning at once (C-28)")


def test_c28_second_index_does_nothing_while_the_lock_is_held(world, env, tmp_path):
    world.put(U(1), "body\n")
    world.run()
    path = world.state / store.DB_NAME
    before = path.read_bytes()
    argv_calls = len(world.calls())
    holder = _start_holder(world.state, tmp_path / "ready")
    try:
        r = _index_subprocess(tmp_path)
        assert r.returncode == 0 and "another index run is in progress" in r.stderr and r.stdout == ""
        assert len(world.calls()) == argv_calls and path.read_bytes() == before
        assert env("status")[0] == 0 and env("find", "body")[0] == 0              # readers take no lock
    finally:
        holder.stdin.close()
        holder.wait(timeout=30)
    assert oct((world.state / store.LOCK_NAME).stat().st_mode & 0o777) == "0o600"
    assert env("index", "--all")[0] == 0 and len(world.calls()) > argv_calls              # released: runs again


def test_c28_lock_is_released_when_the_holder_is_killed(world, env, tmp_path):
    world.put(U(1), "body\n")
    world.run()
    holder = _start_holder(world.state, tmp_path / "ready")
    holder.kill()                                                                 # our own child's pid
    holder.wait(timeout=30)
    assert _index_subprocess(tmp_path).returncode == 0
    assert env("index", "--all")[0] == 0


# --- C-26 (error path): the swap-in fails ------------------------------------------------------

def test_c26_swap_failure_is_exit_3_and_leaves_the_old_file(world, env, monkeypatch):
    path = stale_version(world)
    world.put(U(2), "new body\n")
    before = sha(path)
    real_replace = os.replace

    def boom(src, dst):
        raise OSError(30, "read-only file system")
    monkeypatch.setattr(store.os, "replace", boom)
    code, out, err = env("index", "--all")
    assert code == 3 and "unavailable" in err and len(err.strip().splitlines()) == 1 and out == ""
    assert sha(path) == before
    monkeypatch.setattr(store.os, "replace", real_replace)
    assert env("index", "--all")[0] == 0 and sha(path) != before                           # a leftover `.new` is overwritten


# --- C-29: one transaction ---------------------------------------------------------------------

def test_c29_apply_derived_is_all_or_nothing(world):
    world.put(U(1), "a\n")
    world.run()
    world.store.apply_derived([(U(1), U(2), "cites", "ev")], [("r", U(1), U(2), "dropped:cycle")], 5)
    good = (world.store.edge_rows("cites"), world.store.dropped_rows())
    with pytest.raises(sqlite3.IntegrityError):                 # the drop log row breaks half-way
        world.store.apply_derived([], [("r", U(1), U(2), None)], 6)
    assert (world.store.edge_rows("cites"), world.store.dropped_rows()) == good
    assert not world.store.db.in_transaction


def test_c29_a_reader_mid_apply_derived_sees_the_state_before_the_transaction(world, env):
    world.put(U(1), "alpha\n")
    world.put(U(2), "beta\n")
    world.run()
    world.store.apply_derived([(U(1), U(2), "cites", "ev")], [], 5)
    seen = {}

    def dropped_rows():
        # the transaction is open and the old edge already deleted: read through another connection
        assert world.store.db.in_transaction
        seen["mid"] = env("neighbors", U(1), "--kinds", "cites", "--json")
        yield ("r", U(1), U(2), "dropped:cycle")

    world.store.apply_derived([], dropped_rows(), 6)
    code, out, _err = seen["mid"]
    assert code == 0 and U(2) in out                              # the full pre-transaction state
    code, out, _err = env("neighbors", U(1), "--kinds", "cites", "--json")
    assert code == 0 and U(2) not in out                          # after COMMIT the new state shows


def _hold_open_reader(world, monkeypatch, method):
    """After the query's first read, a second connection tries to commit a write with no wait.
    A query inside one read transaction keeps its lock, so the write is refused (and the query
    reads one state); a query in autocommit lets the write in between its reads."""
    outcome = {}
    real = getattr(store.Store, method)

    def hooked(self, *a, **k):
        res = real(self, *a, **k)
        if "wrote" not in outcome:
            w = sqlite3.connect(world.state / store.DB_NAME, timeout=0, isolation_level=None)
            try:
                w.execute("DELETE FROM edges")
                outcome["wrote"] = True
            except sqlite3.OperationalError as exc:
                outcome["wrote"] = False
                outcome["why"] = str(exc)
            finally:
                w.close()
        return res
    monkeypatch.setattr(store.Store, method, hooked)
    return outcome


@pytest.mark.parametrize("cmd", [("find", "alpha", "--hops", "1"), ("neighbors", U(1), "--json")])
def test_c29_find_and_neighbors_read_inside_one_transaction(world, env, monkeypatch, cmd):
    world.put(U(1), "alpha\n")
    world.put(U(2), "beta\n", parents=(U(1),))
    world.run()
    world.store.close()
    outcome = _hold_open_reader(world, monkeypatch, "live_nodes")
    code, out, _err = env(*cmd)
    assert code == 0 and U(2) in out                              # the edge was read, not deleted under it
    assert outcome["wrote"] is False and "locked" in outcome["why"]


# --- C-30: neighbors of a well-formed but unindexed ULID ---------------------------------------

def test_c30_neighbors_of_an_unindexed_ulid_is_exit_0_and_says_so(world, env):
    world.put(U(1), "alpha\n")
    world.run()
    code, out, err = env("neighbors", U(9))
    assert code == 0 and out.splitlines()[0].startswith(f"from-not-indexed {U(9)}")
    assert f"from-not-indexed {U(9)}" in err
    doc = json.loads(env("neighbors", U(9), "--json")[1])
    assert doc["from_not_indexed"] == U(9) and doc["results"] == []
    assert env("neighbors", "not-a-ulid")[0] == 2
    assert env("neighbors", U(9), "--kinds", "bogus")[0] == 2


def test_c30_json_has_a_boolean_incomplete_in_step_with_the_index_line(world, env, monkeypatch):
    monkeypatch.setenv("MEMRECALL_MAX_SHOW_PER_RUN", "1")
    world.put(U(1), "alpha\n")
    world.put(U(2), "beta\n")
    world.run(max_show=1)
    for cmd in (("find", "alpha", "--json"), ("neighbors", U(1), "--json")):
        doc = json.loads(env(*cmd)[1])
        assert doc["incomplete"] is True and doc["index"] == store.INDEX_INCOMPLETE
    world.run(max_show=5)
    for cmd in (("find", "alpha", "--json"), ("neighbors", U(1), "--json")):
        doc = json.loads(env(*cmd)[1])
        assert doc["incomplete"] is False and doc["index"] == store.INDEX_COMPLETE
