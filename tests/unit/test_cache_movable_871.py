"""The cache directory is movable (#871, #835 G4: C-G4-1～C-G4-3).

The contract (README「檔案放哪」): the whole `AGORA_CACHE_DIR` can be moved or renamed while no
agora process has it open. `index.sqlite` and its `-wal` / `-shm` go together; the state
directory does not (and must not) go along. Nothing absolute and nothing tied to a host is
ever stored in the cache.

What these tests pin down, with a fake Drive (tests/fakes/fake_rclone.py) and no real home:

- C-G4-1: a cache closed normally and renamed to a new `AGORA_CACHE_DIR`, with an empty state
  directory: `Index()` does not rebuild, `search --no-sync` finds everything, and the first sync
  against the same listing copies no session.md. With k >= BULK_DOWNLOAD_MIN changes it copies
  exactly k - which only holds because `download-staging` came along.
- C-G4-2: sync killed (SIGKILL) while it is indexing, so `-wal` holds committed rows: moved with
  its `-wal` / `-shm`, the rows committed before the kill are all there.
- C-G4-3: the wrong move (`index.sqlite` without `-wal`). A counter-example for the caller, not
  something agora repairs; the tests record what actually happens.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: refuse to run outside an isolated pytest)

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import pytest

from agora import cli, store
from test_bulk_download import drive, copied_since, copies_mark, _header  # noqa: F401  (`drive` is a fixture)

N = 14                  # at or above BULK_DOWNLOAD_MIN (10): the bulk path, with a staging copy
K = 12                  # new on Drive after the move: still on the bulk path

# A sync that stops dead while it is indexing: the first `after` rows are committed, then it
# waits to be killed. What it prints is only what the parent needs (the ulids committed so far).
CHILD = """
import sys, time
from agora import store

after = int(sys.argv[1])
done = []
put = store.Index.put


def stopping(self, ulid, *rest, **kw):
    put(self, ulid, *rest, **kw)
    done.append(ulid)
    print("PUT", ulid, flush=True)
    if len(done) >= after:
        print("HANG", flush=True)
        time.sleep(600)


store.Index.put = stopping
store.sync(store.Paths.from_env(), kick=False)
"""


def _wal(cache: Path) -> Path:
    return cache / "index.sqlite-wal"


def _close(index: store.Index) -> None:
    """A normal shutdown: the last connection closing checkpoints and removes the -wal."""
    index.db.close()


def _first_sync(paths) -> set[str]:
    """Sync the whole fake Drive into `paths`, close normally, return the ulids now indexed."""
    index = store.sync(paths, kick=False)
    known = set(index.known())
    _close(index)
    return known


def _kill_midway(tmp_path, after: int) -> list[str]:
    """Run a sync in a child, SIGKILL it once `after` rows are committed; return their ulids."""
    script = tmp_path / "child.py"
    script.write_text(CHILD)
    proc = subprocess.Popen([sys.executable, str(script), str(after)], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    watchdog = threading.Timer(60, proc.kill)      # only this child's pid
    watchdog.start()
    committed: list[str] = []
    try:
        for line in proc.stdout:
            if line.startswith("PUT "):
                committed.append(line.split()[1])
            elif line.startswith("HANG"):
                break
        else:
            pytest.fail(f"the child ended before it hung: {proc.wait()} {proc.stderr.read()[-300:]}")
        proc.kill()                                 # SIGKILL: no checkpoint, no close
        proc.wait()
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert proc.returncode == -9, proc.returncode
    return committed


def _move(monkeypatch, tmp_path, old: Path, *, name: str = "moved", state: bool = True) -> store.Paths:
    """Rename the whole cache directory and point the environment at the new place.

    The state directory is a new, empty one (what a rebuilt worker has).
    """
    new = tmp_path / name / "cache"
    new.parent.mkdir(parents=True)
    os.rename(old, new)
    assert not old.exists()
    monkeypatch.setenv("AGORA_CACHE_DIR", str(new))
    fresh_state = tmp_path / name / "state"
    monkeypatch.setenv("AGORA_STATE_DIR", str(fresh_state))
    paths = store.Paths.from_env()
    assert paths.cache == new and not paths.state.exists()
    return paths


@pytest.fixture
def rebuilds(monkeypatch):
    """Counts `rebuild_from_mirror` calls: the proof that an index was used, not rebuilt."""
    calls: list[int] = []
    original = store.Index.rebuild_from_mirror

    def counting(self, paths):
        calls.append(1)
        return original(self, paths)

    monkeypatch.setattr(store.Index, "rebuild_from_mirror", counting)
    return calls


def session_on_drive(paths, title: str) -> str:
    """One finished session on the fake Drive; its own source session id, so `search` (which shows
    one row per source session) lists each of them."""
    hdr = _header(title)
    hdr["agora"]["source"]["session_id"] = f"ses_{hdr['id'][-8:]}"
    store.stage(paths, hdr, f"## user\n{title}\n", b'{"x": 1}')
    store.upload_batch(store.Drive(paths), paths)
    return hdr["id"].split(":", 1)[1]


def _search_no_sync(capsys) -> set[str]:
    """The ulids `agora search --no-sync --json` prints."""
    capsys.readouterr()
    assert cli.main(["search", "session", "--no-sync", "--json"]) == 0
    out = capsys.readouterr().out
    return {row["id"].split(":", 1)[1] for row in json.loads(out)}


def _add_to_drive(count: int) -> set[str]:
    """`count` more finished sessions on the fake Drive, uploaded as if from another machine."""
    other = store.Paths.from_env()
    other = store.Paths(config=other.config, cache=other.cache.parent / "other-cache",
                        state=other.state.parent / "other-state")
    return {session_on_drive(other, title=f"新的 {i}") for i in range(count)}


# --- C-G4-1: a normally closed cache, renamed


def test_renamed_cache_is_used_without_rebuild_and_syncs_only_the_difference(
        drive, tmp_path, monkeypatch, capsys, rebuilds):
    """C-G4-1: no rebuild; every row searchable; same listing copies 0; then exactly K."""
    paths = store.Paths.from_env()
    everything = {session_on_drive(paths, title=f"舊的 {i}") for i in range(N)}
    assert _first_sync(paths) == everything
    assert not _wal(paths.cache).exists(), "a normal close leaves no -wal"
    assert (paths.staging).is_dir(), "the bulk path left its staging copy (it has to move too)"
    rebuilds.clear()        # a brand new index counts one (empty) rebuild; what follows must add none

    moved = _move(monkeypatch, tmp_path, paths.cache)

    index = store.Index(moved)
    assert rebuilds == [], "the renamed index is used as it is"
    assert set(index.known()) == everything
    _close(index)
    assert _search_no_sync(capsys) == everything, "search --no-sync sees every session"

    copies = copies_mark(drive)
    index = store.sync(moved, kick=False)
    assert copied_since(drive, copies) == [], "the same listing: no session.md is copied"
    assert set(index.known()) == everything
    _close(index)
    assert rebuilds == []

    added = _add_to_drive(K)
    copies = copies_mark(drive)
    index = store.sync(moved, kick=False)
    assert sorted(copied_since(drive, copies)) == sorted(f"{u}/session.md" for u in added), \
        "exactly the K changes are copied: the moved download-staging made the rest match"
    assert set(index.known()) == everything | added
    _close(index)
    assert rebuilds == []


def test_without_the_staging_copy_the_first_bulk_sync_copies_only_the_new(
        drive, tmp_path, monkeypatch, rebuilds):
    """C-G4-1 control (#835 M-1): leave `download-staging` behind and the K changes still cost exactly K.

    The round asks only for the names it needs, and the N old ones are in the mirror already. Only a
    round above BULK_FILES_FROM_MAX would copy the whole tree again without the staging copy.
    """
    paths = store.Paths.from_env()
    everything = {session_on_drive(paths, title=f"舊的 {i}") for i in range(N)}
    assert _first_sync(paths) == everything
    shutil.rmtree(paths.staging)
    rebuilds.clear()

    moved = _move(monkeypatch, tmp_path, paths.cache)
    added = _add_to_drive(K)
    copies = copies_mark(drive)
    index = store.sync(moved, kick=False)

    assert sorted(copied_since(drive, copies)) == sorted(f"{u}/session.md" for u in added), \
        "exactly the K changes: the N old ones are in the mirror, and the names-only copy asks for nothing else"
    assert set(index.known()) == everything | added
    assert rebuilds == []


# --- C-G4-2: killed while indexing, moved with its -wal


def test_killed_sync_moved_with_its_wal_keeps_every_committed_row(
        drive, tmp_path, monkeypatch, capsys, rebuilds):
    """C-G4-2: the rows committed before SIGKILL are in the moved index; no rebuild; 0 copies."""
    paths = store.Paths.from_env()
    everything = {session_on_drive(paths, title=f"舊的 {i}") for i in range(N)}
    committed = _kill_midway(tmp_path, after=5)
    rebuilds.clear()        # the child built the index; only what the moved cache does is counted
    assert len(committed) == 5
    assert _wal(paths.cache).stat().st_size > 0, "the kill left committed rows in the -wal"

    moved = _move(monkeypatch, tmp_path, paths.cache)
    assert _wal(moved.cache).stat().st_size > 0, "the -wal went with the index"

    index = store.Index(moved)
    assert rebuilds == [], "a -wal that came along is replayed, not rebuilt"
    assert set(index.known()) == set(committed), "every row committed before the kill, and no other"
    _close(index)
    assert _search_no_sync(capsys) == set(committed)

    # the mirror has every file (the bulk copy published them before indexing began), so the
    # first sync only indexes the rest: nothing is copied from Drive
    copies = copies_mark(drive)
    index = store.sync(moved, kick=False)
    assert copied_since(drive, copies) == []
    assert set(index.known()) == everything
    assert rebuilds == []


# --- C-G4-3: the wrong move, index.sqlite without its -wal


def test_moving_index_sqlite_without_its_wal_loses_the_rows_the_wal_held(
        drive, tmp_path, monkeypatch, capsys, rebuilds):
    """C-G4-3 (counter-example): an index that was complete in the main file, plus rows that
    were only in the -wal when the process died. Without the -wal: no error, no rebuild, and
    those rows are silently missing from `search --no-sync` until the next sync indexes them."""
    paths = store.Paths.from_env()
    old = {session_on_drive(paths, title=f"舊的 {i}") for i in range(N)}
    assert _first_sync(paths) == old
    _add_to_drive(K)
    committed = _kill_midway(tmp_path, after=5)
    rebuilds.clear()
    assert _wal(paths.cache).stat().st_size > 0

    moved = _move(monkeypatch, tmp_path, paths.cache)
    for stale in ("index.sqlite-wal", "index.sqlite-shm"):
        (moved.cache / stale).unlink(missing_ok=True)

    index = store.Index(moved)
    assert rebuilds == [], "nothing tells agora the -wal is missing: it does not rebuild"
    assert set(index.known()) == old, "the rows committed only in the -wal are gone"
    assert not set(committed) & set(index.known())
    _close(index)
    assert _search_no_sync(capsys) == old

    copies = copies_mark(drive)           # the next sync heals it: the mirror already has the files
    index = store.sync(moved, kick=False)
    assert copied_since(drive, copies) == []
    assert set(index.known()) >= old | set(committed)


def test_moving_a_wal_only_index_without_its_wal_is_rebuilt_from_the_mirror(
        drive, tmp_path, monkeypatch, capsys, rebuilds):
    """C-G4-3 (counter-example, other shape): an index created by the killed process itself, so
    even its tables lived only in the -wal. Without it the main file is an empty database: the
    version check fails and the whole index is rebuilt from the mirror (slow, but correct)."""
    paths = store.Paths.from_env()
    for i in range(N):
        session_on_drive(paths, title=f"舊的 {i}")
    committed = _kill_midway(tmp_path, after=5)
    mirrored = {d.name for d in paths.mirror.iterdir() if (d / "session.md").is_file()}
    assert len(mirrored) == N
    rebuilds.clear()

    moved = _move(monkeypatch, tmp_path, paths.cache)
    for stale in ("index.sqlite-wal", "index.sqlite-shm"):
        (moved.cache / stale).unlink(missing_ok=True)

    index = store.Index(moved)
    assert rebuilds == [1], "an empty main file is a version bump: rebuilt from the mirror"
    assert set(index.known()) == mirrored, "the rebuild indexes every mirrored session.md"
    assert set(committed) <= set(index.known())
    _close(index)
    assert _search_no_sync(capsys) == mirrored
