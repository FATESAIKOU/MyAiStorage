"""A damaged index file is rebuilt by itself (#872, contracts C-872-1 .. C-872-17).

`index.sqlite` is a cache the mirror can always refill (`rebuild_from_mirror`, no Drive). `Index()` now
deletes it and takes the version-bump road when - and only when - SQLite says the *file* is damaged
(`sqlite_errorcode` CORRUPT or NOTADB) while it is being opened or set up under `index.lock`. Busy,
locked, read-only, I/O, full and schema errors are about the situation, not the file: raised as they
are, nothing deleted. The limits (silent page damage, a garbage `-wal`) are pinned as they are, not
repaired: docs/design-notes/872-index-autorebuild.md section 2.4.

Every case first proves its *premise* with bare sqlite3 on a copy (the open really fails with 11 / 26,
or for an old-version index the DROP of the bump does), so a test cannot pass because the damage
was not damage. The Drive is the fake rclone; rebuilding never talks to it.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: refuse to run outside an isolated pytest)

import contextlib
import fcntl
import gc
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import textwrap

import pytest

from agora import cli, store
from test_bulk_download import drive, copied_since, copies_mark, sessions_on, _header  # noqa: F401  (`drive` is a fixture)
from test_cache_movable_871 import _first_sync, _move, _search_no_sync, session_on_drive

NS = 5                  # sessions in the mirror: enough for "fails at the third file"
CORRUPT, NOTADB = sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB
FILES = ("index.sqlite", "index.sqlite-wal", "index.sqlite-shm")
ANY_DAMAGE = (CORRUPT, NOTADB)


# --- the world: NS sessions synced, a cleanly closed v2 index, then an offline Drive


class World:
    def __init__(self, paths, ulids, drive):
        self.paths, self.ulids, self.drive = paths, ulids, drive

    @property
    def db(self) -> Path:
        return self.paths.cache / "index.sqlite"


@pytest.fixture
def world(drive):
    paths = store.Paths.from_env()
    ulids = {session_on_drive(paths, title=f"舊的 {i}") for i in range(NS)}
    assert _first_sync(paths) == ulids
    return World(paths, ulids, drive)


@pytest.fixture
def rebuilds(monkeypatch):
    """Counts `rebuild_from_mirror` calls: the proof that an index was (not) rebuilt."""
    calls: list[int] = []
    original = store.Index.rebuild_from_mirror

    def counting(self, paths):
        calls.append(1)
        return original(self, paths)

    monkeypatch.setattr(store.Index, "rebuild_from_mirror", counting)
    return calls


@pytest.fixture
def unlinks(monkeypatch):
    """Records every `Path.unlink` of the main `index.sqlite` (the delete this feature is about)."""
    class Seen(list):
        fail = False            # set it to make the delete refuse

    seen = Seen()
    original = Path.unlink

    def recording(self, *a, **k):
        if self.name == "index.sqlite":
            seen.append(str(self))
            if seen.fail:
                raise PermissionError(13, "Permission denied", str(self))
        return original(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", recording)
    return seen


def offline(monkeypatch, tmp_path) -> Path:
    """An rclone that fails at once and logs the call; returns the log (empty = Drive never touched)."""
    log = tmp_path / "rclone-calls.log"
    wrapper = tmp_path / "failing-rclone"
    wrapper.write_text(f"#!/bin/sh\necho \"$@\" >> {log}\nexit 1\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    return log


# --- damaging a closed index, and proving the damage is damage


def garbage(path: Path) -> None:
    path.write_bytes((b"this is not a sqlite database at all! " * 200)[:5000])


def half(path: Path) -> None:
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])


def tiny(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:100])


def bad_header(path: Path) -> None:
    data = bytearray(path.read_bytes())
    data[:16] = b"X" * 16
    path.write_bytes(bytes(data))


def roots(path: Path) -> dict[str, int]:
    db = sqlite3.connect(path)
    try:
        return {name: root for name, root in db.execute("SELECT name, rootpage FROM sqlite_master") if root}
    finally:
        db.close()


def zero_page(path: Path, page: int) -> None:
    db = sqlite3.connect(path)
    size = db.execute("PRAGMA page_size").fetchone()[0]
    db.close()
    with open(path, "r+b") as f:
        f.seek((page - 1) * size)
        f.write(b"\0" * size)


def make_v1(path: Path) -> None:
    """The index an older agora left (version bump pending): the real index with `user_version` = 1."""
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 1")
    db.close()


def probe(copy: Path, *, bump: bool) -> int | None:
    """The `sqlite_errorcode` Index's own first steps hit on `copy` (and, for `bump`, the DROPs)."""
    db = sqlite3.connect(copy)
    try:
        db.execute("PRAGMA synchronous = NORMAL")
        db.execute("PRAGMA user_version").fetchone()
        db.execute("PRAGMA journal_mode").fetchone()
        db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        if bump:
            db.execute("BEGIN IMMEDIATE")
            for table in sorted(store._INDEX_TABLES):
                db.execute(f"DROP TABLE IF EXISTS {table}")
    except sqlite3.DatabaseError as e:
        return e.sqlite_errorcode
    finally:
        db.close()
    return None


def premise(w: World, tmp_path, *, bump: bool, expect=ANY_DAMAGE) -> None:
    """Bare sqlite3, on a copy: the damage really is the kind `Index` has to recognise."""
    copy = tmp_path / "premise-copy.sqlite"
    shutil.copy(w.db, copy)
    code = probe(copy, bump=bump)
    assert code in expect, f"premise: expected {expect}, bare sqlite3 got {code}"


def check_ok(w: World, *, expect: set[str] | None = None) -> None:
    """The index on disk is a good, current one that holds `expect` (default: everything in the mirror)."""
    db = sqlite3.connect(w.db)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == store.INDEX_VERSION
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        got = {r[0] for r in db.execute("SELECT ulid FROM sessions")}
    finally:
        db.close()
    assert got == (w.ulids if expect is None else expect)


def opened(paths) -> set[str]:
    index = store.Index(paths)
    try:
        return set(index.known())
    finally:
        index.db.close()


def damage_lines(capsys) -> list[str]:
    err = capsys.readouterr().err
    return [line for line in err.splitlines() if "損壞" in line]


def stderr_of(capsys) -> str:
    return capsys.readouterr().err


def image(paths) -> dict[str, bytes | None]:
    """The three files as bytes (None: absent): what "nothing was touched" compares."""
    return {n: ((paths.cache / n).read_bytes() if (paths.cache / n).exists() else None) for n in FILES}


def fake_error(cls, code, name, message):
    e = cls(message)
    if code is not None:
        e.sqlite_errorcode, e.sqlite_errorname = code, name
    return e


def put_sentinel(paths, name: str = "SENTINEL") -> str:
    ulid = (name + "0" * 26)[:26]
    hdr = _header(name)
    hdr["id"] = f"agora:{ulid}"
    index = store.Index(paths)
    index.put(ulid, "0" * 32, hdr, "## user\nsentinel\n")
    index.db.close()
    return ulid


# --- C-872-1 .. C-872-3: the damage that is found while opening


def test_c1_garbage_v2_index_is_rebuilt_from_the_mirror(world, capsys, tmp_path, rebuilds):
    """C-872-1: 5000 bytes of garbage (NOTADB): Index succeeds, one stderr line, a readable index after."""
    garbage(world.db)
    premise(world, tmp_path, bump=False, expect=(NOTADB,))
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert rebuilds == [1]
    check_ok(world)


def test_c1_the_message_is_one_line_naming_the_error(world, capsys):
    garbage(world.db)
    capsys.readouterr()
    opened(world.paths)
    lines = stderr_of(capsys).splitlines()
    assert len(lines) == 1 and lines[0].startswith("[agora] 索引檔損壞（SQLITE_NOTADB）"), lines


def test_c1_cli_a_moved_cache_with_a_damaged_index_still_works(world, drive, tmp_path, monkeypatch, capsys):
    """C-872-1 (CLI, #871 fixtures): the cache was moved and its index is damaged: `search --no-sync` is
    exit 0, finds everything, and the one stderr line is the only notice."""
    moved = _move(monkeypatch, tmp_path, world.paths.cache)
    garbage(moved.cache / "index.sqlite")
    log = offline(monkeypatch, tmp_path)
    capsys.readouterr()

    assert cli.main(["search", "session", "--no-sync", "--json"]) == 0
    captured = capsys.readouterr()
    assert {row["id"].split(":", 1)[1] for row in json.loads(captured.out)} == world.ulids
    assert len([ln for ln in captured.err.splitlines() if "損壞" in ln]) == 1
    assert not log.exists(), "rebuilding never calls rclone"


@pytest.mark.parametrize("kind", [half, tiny, bad_header], ids=["half", "100-bytes", "header-16"])
def test_c2_truncated_or_header_damaged_v2_index_is_rebuilt(world, capsys, tmp_path, kind):
    """C-872-2: the other file-level damage: CORRUPT (truncated) and NOTADB (header), both recognised."""
    kind(world.db)
    premise(world, tmp_path, bump=False)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert len(damage_lines(capsys)) == 1
    check_ok(world)


def _page_of(w: World, which: str) -> int:
    return roots(w.db)[which]


DAMAGE_V1 = {
    "garbage": lambda w: garbage(w.db),
    "half": lambda w: half(w.db),
    "page-sessions": lambda w: zero_page(w.db, _page_of(w, "sessions")),
    "page-autoindex": lambda w: zero_page(w.db, _page_of(w, "sqlite_autoindex_sessions_1")),
}


@pytest.mark.parametrize("which", list(DAMAGE_V1))
def test_c3_old_version_index_with_damage_heals_on_the_upgrade_road(world, capsys, tmp_path, which):
    """C-872-3: the version-bump road (`user_version` 1) used to die in `DROP TABLE`: the version check
    never read a data page. The page cases open fine; the DROP is what raises 11."""
    make_v1(world.db)
    DAMAGE_V1[which](world)
    premise(world, tmp_path, bump=True)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert len(damage_lines(capsys)) == 1
    check_ok(world)


# --- C-872-4, C-872-5, C-872-16: what is not repaired (recorded as it is)


def test_c4_a_garbage_wal_beside_a_healthy_checkpointed_index_is_not_a_rebuild(world, capsys, rebuilds):
    """C-872-4: SQLite ignores a WAL with an invalid header: no error, so nothing is deleted."""
    db = sqlite3.connect(world.db)
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    (world.paths.cache / "index.sqlite-wal").write_bytes(os.urandom(4096 * 3))
    inode = world.db.stat().st_ino
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert world.db.stat().st_ino == inode
    assert rebuilds == []
    assert stderr_of(capsys) == ""


def _wal_loss(world, tmp_path, monkeypatch, *, mark: bool):
    """The state a garbage `-wal` leaves: the main file as it was before `u` was indexed, `u` itself in
    the mirror, and a `-wal` that is garbage. With `mark`, `u` is also gone from Drive and was marked
    "deleted elsewhere" - in the WAL, together with its row. Returns (u, looks) with every
    directed look counted."""
    paths, drive = world.paths, world.drive
    looks: list[str] = []
    original = store.Drive.list_one

    def counting(self, ulid, **kw):
        looks.append(ulid)
        return original(self, ulid, **kw)

    monkeypatch.setattr(store.Drive, "list_one", counting)
    holder = store.Index(paths)             # the one open connection: nothing below is checkpointed
    u = session_on_drive(paths, title="只在 WAL 裡")
    keep = [store.sync(paths, kick=False)]
    assert u in keep[0].known()
    if mark:
        shutil.rmtree(sessions_on(drive) / u)
        keep.append(store.sync(paths, kick=False))
        assert keep[-1].missing_in_cloud() == [u]
    main, wal = world.db.read_bytes(), (paths.cache / "index.sqlite-wal").read_bytes()
    assert len(wal) > 0
    holder.db.close()
    for index in keep:
        index.db.close()
    # premise (bare sqlite3, on copies): the snapshot's main file lacks u; main + that -wal has it
    copy = tmp_path / "snap"
    copy.mkdir()
    (copy / "index.sqlite").write_bytes(main)
    plain = sqlite3.connect(copy / "index.sqlite")
    assert plain.execute("SELECT count(*) FROM sessions WHERE ulid=?", (u,)).fetchone()[0] == 0
    plain.close()
    for name in FILES:
        (paths.cache / name).unlink(missing_ok=True)
    (copy / "index.sqlite-wal").write_bytes(wal)
    full = sqlite3.connect(copy / "index.sqlite")
    assert full.execute("SELECT count(*) FROM sessions WHERE ulid=?", (u,)).fetchone()[0] == 1
    full.close()
    shutil.rmtree(copy)
    world.db.write_bytes(main)              # the main file at snapshot time, without the -wal
    for name in ("index.sqlite-wal", "index.sqlite-shm"):
        (paths.cache / name).unlink(missing_ok=True)
    (paths.cache / "index.sqlite-wal").write_bytes(os.urandom(4096 * 3))
    assert (paths.mirror / u / "session.md").is_file()
    looks.clear()
    return u, looks


def test_c5a_a_garbage_wal_loses_unflushed_rows_and_sync_brings_them_back(world, tmp_path, monkeypatch, capsys, drive):
    """C-872-5 (a): no error, no stderr, the row only the WAL held is gone - and the next sync puts it
    back from the mirror without downloading anything (it is on Drive)."""
    u, _ = _wal_loss(world, tmp_path, monkeypatch, mark=False)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert stderr_of(capsys) == ""

    mark = copies_mark(drive)
    index = store.sync(world.paths, kick=False)
    assert u in index.known()
    assert copied_since(drive, mark) == [], "the mirror file matched: indexed again, nothing downloaded"
    index.db.close()


def test_c5b_a_session_deleted_elsewhere_and_kept_here_vanishes_until_the_next_rebuild(
        world, tmp_path, monkeypatch, capsys):
    """C-872-5 (b): its row and its "deleted on another machine" mark were only in the WAL. Two syncs
    do not bring it back (Drive does not list it, and `local` comes from the index); a rebuild does,
    and the next sync marks it again. The mirror file is there the whole time."""
    u, looks = _wal_loss(world, tmp_path, monkeypatch, mark=True)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert stderr_of(capsys) == ""
    for _ in range(2):
        index = store.sync(world.paths, kick=False)
        assert u not in index.known() and index.missing_in_cloud() == []
        index.db.close()
    assert (world.paths.mirror / u / "session.md").is_file(), "not data loss: only searchability"

    for name in FILES:
        (world.paths.cache / name).unlink(missing_ok=True)
    index = store.Index(world.paths)
    assert u in index.known() and index.missing_in_cloud() == []
    index.db.close()
    looks.clear()
    index = store.sync(world.paths, kick=False)
    assert index.missing_in_cloud() == [u]
    assert u in looks
    index.db.close()


def test_c16_silent_page_damage_is_not_detected_on_open(world, capsys, tmp_path, rebuilds):
    """C-872-16 (limit, recorded): the `sessions` root page zeroed on a current index. `Index` opens
    (nothing read the page), says nothing, rebuilds nothing; only `quick_check` sees it."""
    zero_page(world.db, _page_of(world, "sessions"))
    premise(world, tmp_path, bump=False, expect=(None,))
    copy = tmp_path / "quick.sqlite"
    shutil.copy(world.db, copy)
    db = sqlite3.connect(copy)
    try:
        verdict = db.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.DatabaseError as e:
        verdict = f"error {e.sqlite_errorcode}"
    db.close()
    assert verdict != "ok", "quick_check is the only thing that sees it"
    inode = world.db.stat().st_ino
    rebuilds.clear()
    capsys.readouterr()

    index = store.Index(world.paths)
    index.db.close()
    assert damage_lines(capsys) == [] and rebuilds == []
    assert world.db.stat().st_ino == inode


# --- C-872-6, C-872-7, C-872-8: nothing that is not damage is touched; stale WAL does not come along


def test_c6_a_stale_wal_and_shm_do_not_follow_a_damaged_index_into_the_new_one(world, tmp_path, capsys):
    """C-872-6: the old `-wal` held a valid row (the sentinel). After the rebuild the new database must
    not have inherited it: no sentinel, exactly the mirror's rows."""
    holder = store.Index(world.paths)
    put = store.Index(world.paths)
    hdr = _header("SENTINEL")
    sentinel = "SENTINEL" + "0" * 18
    hdr["id"] = f"agora:{sentinel}"
    put.put(sentinel, "0" * 32, hdr, "## user\nsentinel\n")
    wal = (world.paths.cache / "index.sqlite-wal").read_bytes()
    shm = (world.paths.cache / "index.sqlite-shm").read_bytes()
    assert len(wal) > 0
    holder.db.close()
    put.db.close()
    garbage(world.db)
    (world.paths.cache / "index.sqlite-wal").write_bytes(wal)
    (world.paths.cache / "index.sqlite-shm").write_bytes(shm)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert len(damage_lines(capsys)) == 1
    check_ok(world)


def test_c7_a_healthy_index_is_not_touched(world, capsys, rebuilds):
    """C-872-7: a current index (with a row the mirror does not have) is used as it is."""
    sentinel = put_sentinel(world.paths)
    inode = world.db.stat().st_ino
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids | {sentinel}
    assert world.db.stat().st_ino == inode and rebuilds == []
    assert stderr_of(capsys) == ""


def test_c7_an_old_version_index_is_rebuilt_once_without_a_damage_line(world, capsys, rebuilds):
    make_v1(world.db)
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert rebuilds == [1]
    assert stderr_of(capsys) == ""
    check_ok(world)


def test_c8_an_empty_index_file_is_not_damage(world, capsys, rebuilds):
    """C-872-8: zero bytes is a database that has no tables yet: the ordinary build, no damage line."""
    world.db.write_bytes(b"")
    rebuilds.clear()
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert rebuilds == [1]
    assert stderr_of(capsys) == ""
    check_ok(world)


# --- C-872-9: only CORRUPT and NOTADB are damage


ERRORS = [
    pytest.param(sqlite3.OperationalError, 5, "SQLITE_BUSY", "database is locked", id="busy"),
    pytest.param(sqlite3.OperationalError, 6, "SQLITE_LOCKED", "database table is locked", id="locked"),
    pytest.param(sqlite3.OperationalError, 8, "SQLITE_READONLY", "attempt to write a readonly database", id="readonly"),
    pytest.param(sqlite3.OperationalError, 3, "SQLITE_PERM", "access permission denied", id="perm"),
    pytest.param(sqlite3.OperationalError, 14, "SQLITE_CANTOPEN", "unable to open database file", id="cantopen"),
    pytest.param(sqlite3.OperationalError, 10, "SQLITE_IOERR", "disk I/O error", id="ioerr"),
    pytest.param(sqlite3.OperationalError, 13, "SQLITE_FULL", "database or disk is full", id="full"),
    pytest.param(sqlite3.OperationalError, 1, "SQLITE_ERROR", "no such table: sessions", id="schema-error"),
    pytest.param(sqlite3.DatabaseError, 17, "SQLITE_SCHEMA", "database schema has changed", id="schema-changed"),
    pytest.param(sqlite3.DatabaseError, 267, "SQLITE_CORRUPT_VTAB", "database disk image is malformed", id="extended-code"),
    pytest.param(sqlite3.DatabaseError, None, None, "no code at all", id="no-errorcode"),
    pytest.param(RuntimeError, None, None, "not sqlite at all", id="not-sqlite"),
]


def _raising_at(monkeypatch, where: str, exc: Exception) -> None:
    def boom(self, *a, **k):
        raise exc

    if where == "ready":
        monkeypatch.setattr(store.Index, "_ready", boom)
    elif where == "to_wal":
        monkeypatch.setattr(store.Index, "_to_wal", boom)
    else:
        @contextlib.contextmanager
        def tx(self):
            raise exc
            yield

        monkeypatch.setattr(store.Index, "_tx", tx)


@pytest.mark.parametrize("cls,code,name,message", ERRORS)
@pytest.mark.parametrize("where", ["ready", "to_wal", "ddl"])
def test_c9_errors_that_are_not_damage_are_raised_as_they_are(
        world, capsys, rebuilds, monkeypatch, where, cls, code, name, message):
    """C-872-9: a white list of two codes. Everything else is raised as the very same exception from
    where it came (first step: `_ready`; under the lock: `_to_wal`, the DDL) and not one file moves."""
    if where != "ready":
        make_v1(world.db)           # not ready, so the lock is reached
    exc = fake_error(cls, code, name, message)
    before = image(world.paths)
    rebuilds.clear()
    capsys.readouterr()
    _raising_at(monkeypatch, where, exc)

    with pytest.raises(cls) as raised:
        store.Index(world.paths)

    assert raised.value is exc and str(raised.value) == message
    exc.__traceback__ = None
    del raised
    gc.collect()                # the half-opened connection goes: its -wal / -shm with it
    assert image(world.paths) == before, "no file was deleted, rewritten or created"
    assert rebuilds == [] and stderr_of(capsys) == ""


def test_c9_control_the_same_hook_with_a_corrupt_code_does_heal(world, capsys, monkeypatch):
    """C-872-9 (control): `_to_wal` failing once with CORRUPT is damage: the white list is not empty."""
    make_v1(world.db)
    real = store.Index._to_wal
    state = {"n": 0}

    def once(self):
        state["n"] += 1
        if state["n"] == 1:
            raise fake_error(sqlite3.DatabaseError, CORRUPT, "SQLITE_CORRUPT", "database disk image is malformed")
        return real(self)

    monkeypatch.setattr(store.Index, "_to_wal", once)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert len(damage_lines(capsys)) == 1
    check_ok(world)


def test_c9_a_real_busy_is_raised_and_the_file_stays_byte_for_byte(tmp_path, monkeypatch, capsys):
    """C-872-9 (real): a rollback-journal index (WAL ones are not blocked for reading) with another
    connection in `BEGIN EXCLUSIVE`: OperationalError 5 `database is locked`, the file untouched."""
    monkeypatch.setattr(store, "INDEX_BUSY_MS", 300)
    paths = store.Paths.from_env()
    paths.cache.mkdir(parents=True)
    path = paths.cache / "index.sqlite"
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode = DELETE")
    db.execute(f"PRAGMA user_version = {store.INDEX_VERSION}")
    db.execute("CREATE TABLE sessions (ulid TEXT PRIMARY KEY, md5 TEXT, header TEXT, body TEXT, agent TEXT, source_id TEXT, created TEXT)")
    db.execute("CREATE TABLE cloud_missing (ulid TEXT PRIMARY KEY)")
    db.commit()
    db.close()
    before = path.read_bytes()
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    capsys.readouterr()
    try:
        with pytest.raises(sqlite3.OperationalError) as raised:
            store.Index(paths)
    finally:
        holder.execute("ROLLBACK")
        holder.close()

    assert raised.value.sqlite_errorcode == 5 and "database is locked" in str(raised.value)
    assert path.read_bytes() == before
    assert stderr_of(capsys) == ""


# --- C-872-10: rebuilding never connects to Drive


@pytest.mark.parametrize("v1", [False, True], ids=["v2", "v1"])
def test_c10_rebuild_does_not_call_rclone_or_start_any_process(world, tmp_path, monkeypatch, capsys, v1):
    """C-872-10: the mirror is the local truth. An rclone that logs every call and a `subprocess` that
    fails on any start: the rebuild succeeds and nothing was called."""
    log = offline(monkeypatch, tmp_path)
    if v1:
        make_v1(world.db)
    garbage(world.db)

    def no_process(*a, **k):
        raise AssertionError(f"a process was started: {a!r}")

    monkeypatch.setattr(subprocess, "run", no_process)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids
    assert not log.exists()
    assert len(damage_lines(capsys)) == 1


# --- C-872-11: two processes, one rebuild


CHILD = textwrap.dedent("""
    import os, sys, time
    from agora import store
    go = sys.argv[1]
    while not os.path.exists(go):
        time.sleep(0.005)
    index = store.Index(store.Paths.from_env())
    print(len(index.known()))
""")


def test_c11_two_processes_on_a_damaged_index_rebuild_it_once(world, tmp_path):
    """C-872-11: both succeed, together exactly one damage line, and the index is whole. The one that
    loses the lock race must find the winner's index, not delete it."""
    script = tmp_path / "child.py"
    script.write_text(CHILD)
    for round_ in range(3):
        garbage(world.db)
        for name in FILES[1:]:
            (world.paths.cache / name).unlink(missing_ok=True)
        go = tmp_path / f"go-{round_}"
        kids = [subprocess.Popen([sys.executable, str(script), str(go)], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True) for _ in range(4)]
        go.write_text("go")
        outs = []
        try:
            for kid in kids:
                outs.append((*kid.communicate(timeout=120), kid.returncode))
        finally:
            for kid in kids:
                if kid.poll() is None:
                    kid.kill()
                    kid.wait()
        assert [o[2] for o in outs] == [0] * 4, outs
        assert [o[0].strip() for o in outs] == [str(NS)] * 4, outs
        assert sum(o[1].count("損壞") for o in outs) == 1, outs
        check_ok(world)


def test_c11_a_winner_that_finished_while_we_waited_is_not_deleted(world, monkeypatch, capsys):
    """C-872-11 (deterministic): the first step sees damage; by the time the lock is ours another
    process has put a good index there (a sentinel the mirror does not have proves it is theirs). It
    is used as it is: not deleted, not rebuilt, no damage line."""
    sentinel = put_sentinel(world.paths)
    good = world.db.read_bytes()
    garbage(world.db)
    seen = {}
    real = fcntl.flock

    def late(fd, op):
        if op == fcntl.LOCK_EX and "inode" not in seen:      # the winner finishes before we get the lock
            tmp = world.db.with_name("winner.tmp")
            tmp.write_bytes(good)
            os.replace(tmp, world.db)
            seen["inode"] = world.db.stat().st_ino
        return real(fd, op)

    monkeypatch.setattr(fcntl, "flock", late)
    capsys.readouterr()

    assert opened(world.paths) == world.ulids | {sentinel}
    assert world.db.stat().st_ino == seen["inode"]
    assert damage_lines(capsys) == []


# --- C-872-12 .. C-872-14: failing half way, failing to delete, trying only once


@pytest.mark.parametrize("start", ["damaged", "bump"])
def test_c12_a_rebuild_that_fails_is_raised_and_never_deletes_again(world, capsys, monkeypatch, unlinks, start):
    """C-872-12: the third file fails (with a damage code, to be sure the rebuild is outside the
    handler). That error is the one raised; the new, half-filled index is not deleted; `user_version`
    was not written, so the next `Index()` fills it up, without another damage line. Started from a
    damaged file (one delete, the first) or from a good old-version index (no delete at all)."""
    if start == "damaged":
        garbage(world.db)
    else:
        make_v1(world.db)
    deletes = 1 if start == "damaged" else 0
    real = store.index_file
    state = {"n": 0, "armed": True}

    def failing(index, md):
        state["n"] += 1
        if state["armed"] and state["n"] == 3:
            raise fake_error(sqlite3.DatabaseError, CORRUPT, "SQLITE_CORRUPT", "boom in the rebuild")
        return real(index, md)

    monkeypatch.setattr(store, "index_file", failing)
    capsys.readouterr()

    with pytest.raises(sqlite3.DatabaseError, match="boom in the rebuild"):
        store.Index(world.paths)
    assert len(damage_lines(capsys)) == deletes and len(unlinks) == deletes

    state["armed"] = False
    capsys.readouterr()
    assert opened(world.paths) == world.ulids
    assert damage_lines(capsys) == [] and len(unlinks) == deletes
    check_ok(world)


def test_c13_when_the_delete_fails_nothing_is_said_and_nothing_rebuilt(world, capsys, unlinks, rebuilds):
    """C-872-13: damage confirmed but `unlink` is refused: the OSError comes out as it is, the "deleted"
    line is not printed (it is printed after the delete) and no rebuild starts."""
    garbage(world.db)
    unlinks.fail = True
    rebuilds.clear()
    capsys.readouterr()

    with pytest.raises(PermissionError):
        store.Index(world.paths)

    assert damage_lines(capsys) == [] and rebuilds == []
    assert len(unlinks) == 1


def test_c14_only_one_retry_and_a_new_file_is_never_deleted(world, capsys, monkeypatch, unlinks):
    """C-872-14: `_setup` that always says CORRUPT: the second one is raised, `unlink` ran once. With no
    index file to begin with, a CORRUPT from the setup is not "the old file is damaged": nothing deleted."""
    def corrupt(self, path):
        raise fake_error(sqlite3.DatabaseError, CORRUPT, "SQLITE_CORRUPT", "database disk image is malformed")

    garbage(world.db)
    monkeypatch.setattr(store.Index, "_setup", corrupt)
    with pytest.raises(sqlite3.DatabaseError, match="malformed"):
        store.Index(world.paths)
    assert len(unlinks) == 1

    assert not world.db.exists()
    unlinks.clear()
    with pytest.raises(sqlite3.DatabaseError, match="malformed"):
        store.Index(world.paths)
    assert unlinks == [], "the file did not exist: whatever fails is the new file's failure"


# --- C-872-15: the "deleted elsewhere" marks start again


def test_c15_marks_are_gone_after_the_rebuild_and_the_next_sync_asks_again(world, monkeypatch, capsys, drive):
    """C-872-15: the same as a version bump (§2.6): `cloud_missing` is not rebuilt from the mirror; the
    next full sync asks Drive about the session again (directed look) and marks it."""
    u = sorted(world.ulids)[0]
    index = store.Index(world.paths)
    index.add_missing([u])
    index.db.close()
    garbage(world.db)
    capsys.readouterr()

    index = store.Index(world.paths)
    assert index.missing_in_cloud() == [] and index.cloud_has(u)
    index.db.close()

    shutil.rmtree(sessions_on(drive) / u)
    looks: list[str] = []
    original = store.Drive.list_one

    def counting(self, ulid, **kw):
        looks.append(ulid)
        return original(self, ulid, **kw)

    monkeypatch.setattr(store.Drive, "list_one", counting)
    index = store.sync(world.paths, kick=False)
    assert index.missing_in_cloud() == [u]
    assert u in looks
    index.db.close()


# --- C-872-17: the notice is stderr only


def test_c17_stdout_is_the_same_as_for_an_undamaged_index(world, capsys):
    """C-872-17: `search session --no-sync --json` prints the same stdout, damaged index or not; the
    notice is on stderr."""
    capsys.readouterr()
    assert cli.main(["search", "session", "--no-sync", "--json"]) == 0
    clean = capsys.readouterr().out
    assert {row["id"].split(":", 1)[1] for row in json.loads(clean)} == world.ulids

    garbage(world.db)
    assert cli.main(["search", "session", "--no-sync", "--json"]) == 0
    captured = capsys.readouterr()
    assert captured.out == clean
    assert "損壞" not in captured.out and len([ln for ln in captured.err.splitlines() if "損壞" in ln]) == 1
