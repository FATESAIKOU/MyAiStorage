import _guard  # noqa: F401

# #800 PR-2 / C-800-1..17 (except C-800-14 which is PR-1) of
# `docs/design-notes/800-push-stale-mirror.md` v1.7.
# Only fake rclone is used; every machine has its own temp directory; no wall-clock sleeps.

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from agora import cache, cli, header as h, lease, publish, store

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
SRC = Path(__file__).resolve().parent.parent.parent / "src"
VERBS = ("lsjson", "copyto", "copy", "deletefile", "delete", "purge", "mkdir", "move", "about")
ME = "impl-owner-w1-1"
OTHER = "other-owner-w2-1"

_RAW_BYTES = b'{"raw": "1234"}'
_RAW_MD5 = hashlib.md5(_RAW_BYTES).hexdigest()
_RAW_FILE = f"raw-{_RAW_MD5[:12]}.json"
_SEG_FILE = f"seg-0001-0000-{_RAW_MD5[:12]}.part"


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.setenv("ANGAREION_IDENTITY", ME)
    monkeypatch.setenv("AGORA_LEASE_HOST", "host-a")
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)
    publish.REFUSED.clear()
    # Warm up root folder ID once so measured push call counts reflect the push itself
    store.Drive(store.Paths.from_env()).folder_id()
    return remote


def _header(ulid: str, title: str, *, kind: str = "none") -> dict:
    agora_block: dict = {
        "header": 2,
        "created_at": "2026-10-02T00:00:00Z",
        "updated_at": "2026-10-02T00:00:00Z",
        "relation": "import",
        "parents": [],
        "source": {
            "agent": "opencode",
            "session_id": "ses_x",
            "created_at": "2026-10-01T00:00:00Z",
        },
    }
    if kind == "chunks":
        agora_block["raw"] = {
            "layout": "chunks/1",
            "size": len(_RAW_BYTES),
            "md5": _RAW_MD5,
            "segments": [{"file": _SEG_FILE, "size": len(_RAW_BYTES), "md5": _RAW_MD5}],
        }
    return {
        "type": "Session",
        "title": title,
        "tags": [],
        "id": f"agora:{ulid}",
        "refs": [],
        "case": None,
        "agora": agora_block,
    }


def _make_session(paths: store.Paths, ulid: str, text: str = "v1", *, kind: str = "none") -> str:
    hdr = _header(ulid, f"t-{ulid}", kind=kind)
    body = f"## user\n{text}\n"
    folder = paths.mirror / ulid
    folder.mkdir(parents=True, exist_ok=True)
    if kind == "chunks":
        (folder / _RAW_FILE).write_bytes(_RAW_BYTES)
    content = h.dump_document(hdr, body)
    (folder / "session.md").write_text(content, encoding="utf-8")
    return hashlib.md5(content.encode("utf-8")).hexdigest()


def _cloud_dir(env: Path, ulid: str) -> Path:
    return env / "agora" / "sessions" / ulid


def _seed_drive(env: Path, paths: store.Paths, ulid: str, text: str = "v1", *, kind: str = "none") -> str:
    md5 = _make_session(paths, ulid, text, kind=kind)
    cdir = _cloud_dir(env, ulid)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "session.md").write_bytes((paths.mirror / ulid / "session.md").read_bytes())
    if kind == "chunks":
        (cdir / _SEG_FILE).write_bytes(_RAW_BYTES)
    return md5


def _write_cloud(env: Path, ulid: str, text: str, *, kind: str = "none") -> str:
    hdr = _header(ulid, f"t-{ulid}", kind=kind)
    content = h.dump_document(hdr, f"## user\n{text}\n").encode("utf-8")
    cdir = _cloud_dir(env, ulid)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "session.md").write_bytes(content)
    if kind == "chunks":
        (cdir / _SEG_FILE).write_bytes(_RAW_BYTES)
    return hashlib.md5(content).hexdigest()


def _write_lease(env: Path, ulid: str, owner: str = OTHER, *, epoch: int = 1, expired: bool = False) -> None:
    started = 1_800_000_000
    ttl = 600
    exp = started - 10 if expired else started + ttl
    cdir = _cloud_dir(env, ulid)
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "lease.json").write_text(json.dumps({
        "version": 1,
        "session_id": f"agora:{ulid}",
        "owner_id": owner,
        "host": "host-a" if owner == ME else "host-b",
        "agent": None,
        "started_at": lease.timestamp(started),
        "expires_at": lease.timestamp(exp),
        "ttl": ttl,
        "lease_epoch": epoch,
    }), encoding="utf-8")


def _set_index(paths: store.Paths, ulid: str, md5: str, text: str = "v1", *, kind: str = "none") -> None:
    idx = store.Index(paths)
    try:
        idx.put(ulid, md5, _header(ulid, f"t-{ulid}", kind=kind), f"## user\n{text}\n")
    finally:
        idx.db.close()


def _index_md5(paths: store.Paths, ulid: str) -> str | None:
    idx = store.Index(paths)
    try:
        return idx.md5(ulid)
    finally:
        idx.db.close()


def _calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "calls.log"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _verbs(tmp_path: Path, since: int) -> dict[str, int]:
    out = Counter()
    for c in _calls(tmp_path)[since:]:
        out[next((v for v in VERBS if v in c), "?")] += 1
    return dict(out)


def _uploads(tmp_path: Path, since: int) -> list[list[str]]:
    return [c for c in _calls(tmp_path)[since:] if ("copy" in c or "copyto" in c) and c[-1].startswith("gdrive:")]


def _new_ulid() -> str:
    return h.new_ulid()


def _assert_lease_marker(err: str, ulid: str, kind_word: str, code: str) -> None:
    lines = [ln for ln in err.splitlines() if ln.strip()]
    marker = f"agora-lease-{kind_word} agora:{ulid}"
    idx = next(i for i, ln in enumerate(lines) if ln == marker)
    assert json.loads(lines[idx + 1]) == {"id": f"agora:{ulid}", "code": code}


def _stale_setup(env: Path, paths: store.Paths, *, kind: str = "none") -> tuple[str, str, str, bytes]:
    """Seed V1 in mirror+index, V2' on cloud, return (ulid, m_local, m_remote, local_bytes)."""
    ulid = _new_ulid()
    m_local = _seed_drive(env, paths, ulid, "v1", kind=kind)
    _set_index(paths, ulid, m_local, "v1", kind=kind)
    m_remote = _write_cloud(env, ulid, "v2_remote", kind=kind)
    snap = (paths.mirror / ulid / "session.md").read_bytes()
    return ulid, m_local, m_remote, snap


# ---------------------------------------------------------------------------
# C-800-1 & C-800-2: A1 directed skip & A2 whole listing stale-base
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_1_directed_stale_base(env, tmp_path, capsys, kind):
    paths = store.Paths.from_env()
    ulid, m_local, m_remote, snap = _stale_setup(env, paths, kind=kind)
    mark = len(_calls(tmp_path))

    rc = cli.main(["push", "session", f"agora:{ulid}"])

    assert rc == 7
    err = capsys.readouterr().err
    _assert_lease_marker(err, ulid, "conflict", "stale-base")
    assert "已另存一份到" in err
    backup = paths.state / "push-rejected" / f"{ulid}-{m_local}.md"
    assert backup.is_file() and backup.read_bytes() == snap
    assert (paths.mirror / ulid / "session.md").read_bytes() == snap
    assert not (paths.outbox / ulid).exists()
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m_remote
    assert _uploads(tmp_path, mark) == []
    assert not any("-R" in c for c in _calls(tmp_path)[mark:])


@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_2_whole_listing_stale_base(env, tmp_path, monkeypatch, capsys, kind):
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    paths = store.Paths.from_env()
    ulid, m_local, m_remote, snap = _stale_setup(env, paths, kind=kind)
    mark = len(_calls(tmp_path))

    rc = cli.main(["push", "session", f"agora:{ulid}"])

    assert rc == 7
    err = capsys.readouterr().err
    _assert_lease_marker(err, ulid, "conflict", "stale-base")
    assert "已另存一份到" in err
    assert (paths.state / "push-rejected" / f"{ulid}-{m_local}.md").read_bytes() == snap
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m_remote
    assert _uploads(tmp_path, mark) == []
    assert any("-R" in c for c in _calls(tmp_path)[mark:])


# ---------------------------------------------------------------------------
# C-800-3: Valid edit, consecutive edits, Drive call count, E5, E7 (incl. K1)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind,expected_verbs", [
    ("none", {"lsjson": 2, "copyto": 1}),
    ("chunks", {"lsjson": 2, "copy": 1}),
])
def test_c800_3_valid_edit_call_counts_and_consecutive(env, tmp_path, kind, expected_verbs):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m1 = _seed_drive(env, paths, ulid, "v1", kind=kind)
    _set_index(paths, ulid, m1, "v1", kind=kind)

    m2 = _make_session(paths, ulid, "v2", kind=kind)
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    assert _verbs(tmp_path, mark) == expected_verbs
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m2
    assert _index_md5(paths, ulid) == m2

    # Second consecutive edit without pull succeeds because record_pushed updated index to m2
    m3 = _make_session(paths, ulid, "v3", kind=kind)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m3
    assert _index_md5(paths, ulid) == m3


@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_3_a_e5_preserves_newer_index_mirror_outbox_then_publishes(env, monkeypatch, kind):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m1 = _seed_drive(env, paths, ulid, "v1", kind=kind)
    _set_index(paths, ulid, m1, "v1", kind=kind)
    m2 = _make_session(paths, ulid, "v2_local", kind=kind)

    orig_record = store.record_pushed
    other_md5 = []

    def _stage_and_remember_v3(p, u, expect, md5, hdr, body, drv=None):
        folder = store.stage(p, _header(u, "v3_other", kind=kind), "## user\nv3_other\n",
                             _RAW_BYTES if kind == "chunks" else None, update=True, kind="edit")
        store.remember(p, folder)
        other_md5.append(store.md5_file(p.mirror / u / "session.md"))
        return orig_record(p, u, expect, md5, hdr, body, drv)

    monkeypatch.setattr(store, "record_pushed", _stage_and_remember_v3)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    monkeypatch.setattr(store, "record_pushed", orig_record)

    v3_md5 = other_md5[0]
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m2
    assert _index_md5(paths, ulid) == v3_md5
    assert store.md5_file(paths.mirror / ulid / "session.md") == v3_md5
    assert (paths.outbox / ulid).is_dir()

    # After outbox publishes V3, a subsequent edit V4 pushes cleanly
    assert store.upload_batch(store.Drive(paths), paths) == []
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == v3_md5
    m4 = _make_session(paths, ulid, "v4", kind=kind)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m4


@pytest.mark.parametrize("kind", ["none", "chunks"])
@pytest.mark.parametrize("other_finishes_index", [True, False])
def test_c800_3_b_e7_mirror_replaced_before_index_write(env, monkeypatch, kind, other_finishes_index):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m1 = _seed_drive(env, paths, ulid, "v1", kind=kind)
    _set_index(paths, ulid, m1, "v1", kind=kind)
    m2 = _make_session(paths, ulid, "v2_snap", kind=kind)

    orig_record = store.record_pushed
    v3_holder = []

    def _copy_mirror_only(p, u, expect, md5, hdr, body, drv=None):
        tmp = p.mirror / u / "session.md.other"
        content = h.dump_document(_header(u, f"t-{u}", kind=kind), "## user\nv3_unindexed\n")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, p.mirror / u / "session.md")
        v3_holder.append(hashlib.md5(content.encode("utf-8")).hexdigest())
        wrote = orig_record(p, u, expect, md5, hdr, body, drv)
        assert wrote is False
        return wrote

    monkeypatch.setattr(store, "record_pushed", _copy_mirror_only)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m2
    assert _index_md5(paths, ulid) == m1  # not updated to m2

    if other_finishes_index:
        _set_index(paths, ulid, v3_holder[0], "v3_unindexed", kind=kind)
        assert _index_md5(paths, ulid) == v3_holder[0]
    else:
        # K1 known limit: other process aborted; index stays at base m1, no crash
        assert _index_md5(paths, ulid) == m1


# ---------------------------------------------------------------------------
# C-800-4: Fork, norow, index errors, M==R/managed immunity, recovery, deadline
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_4_a_b_e_fork_norow_and_pull_recovery(env, capsys, kind):
    paths = store.Paths.from_env()
    # (a) Fork: M != I and R != I -> exit 7 + backup
    ulid = _new_ulid()
    m0 = _seed_drive(env, paths, ulid, "v0", kind=kind)
    _set_index(paths, ulid, m0, "v0", kind=kind)
    m_remote = _write_cloud(env, ulid, "v2_remote", kind=kind)
    m_local = _make_session(paths, ulid, "v1_local", kind=kind)
    snap = (paths.mirror / ulid / "session.md").read_bytes()
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 7
    assert (paths.state / "push-rejected" / f"{ulid}-{m_local}.md").read_bytes() == snap
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m_remote

    # (e) Pull recovers; next push exits 0
    assert cache.pull(paths, [ulid], {}) == (1, 0)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0

    # (b1) index.sqlite missing -> exit 7, does NOT create index.sqlite
    ulid2 = _new_ulid()
    _seed_drive(env, paths, ulid2, "v1", kind=kind)
    _make_session(paths, ulid2, "v2_local", kind=kind)
    (paths.cache / "index.sqlite").unlink(missing_ok=True)
    assert cli.main(["push", "session", f"agora:{ulid2}"]) == 7
    assert not (paths.cache / "index.sqlite").exists()

    # (b2) index.sqlite valid schema, missing row -> exit 7
    idx = store.Index(paths)
    idx.db.close()
    assert cli.main(["push", "session", f"agora:{ulid2}"]) == 7


@pytest.mark.parametrize("kind", ["none", "chunks"])
@pytest.mark.parametrize("case", ["corrupt", "bad_version", "missing_table", "unable_to_open", "busy"])
def test_c800_4_c_index_errors_are_exit_8_not_norow(env, tmp_path, monkeypatch, kind, case):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m_remote = _seed_drive(env, paths, ulid, "v1", kind=kind)
    _make_session(paths, ulid, "v2_local", kind=kind)
    db_path = paths.cache / "index.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    if case == "corrupt":
        db_path.write_bytes(b"not sqlite")
    elif case == "bad_version":
        _set_index(paths, ulid, m_remote, "v1", kind=kind)
        con = sqlite3.connect(db_path)
        con.execute("PRAGMA user_version = 999")
        con.commit()
        con.close()
    elif case == "missing_table":
        con = sqlite3.connect(db_path)
        con.execute(f"PRAGMA user_version = {store.INDEX_VERSION}")
        con.execute("CREATE TABLE sessions (ulid TEXT PRIMARY KEY, md5 TEXT)")
        con.close()
    elif case == "unable_to_open":
        db_path.write_bytes(b"placeholder")
        monkeypatch.setattr(store.sqlite3, "connect", lambda *a, **k: (_ for _ in ()).throw(
            sqlite3.OperationalError("unable to open database file")))
    elif case == "busy":
        db_path.write_bytes(b"placeholder")
        monkeypatch.setattr(store.sqlite3, "connect", lambda *a, **k: (_ for _ in ()).throw(
            sqlite3.OperationalError("database is locked")))

    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 8
    assert _uploads(tmp_path, mark) == []
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m_remote


def test_c800_4_d_same_md5_and_managed_ignore_corrupt_index(env):
    paths = store.Paths.from_env()
    # M == R with corrupt index -> exit 0
    ulid1 = _new_ulid()
    _seed_drive(env, paths, ulid1, "v1")
    (paths.cache / "index.sqlite").parent.mkdir(parents=True, exist_ok=True)
    (paths.cache / "index.sqlite").write_bytes(b"not sqlite")
    assert cli.main(["push", "session", f"agora:{ulid1}"]) == 0

    # Managed (own valid lease, M == R) with corrupt index -> exit 0
    ulid2 = _new_ulid()
    _seed_drive(env, paths, ulid2, "v1")
    _write_lease(env, ulid2, owner=ME)
    assert cli.main(["push", "session", f"agora:{ulid2}"]) == 0

    # Managed (other holder) with corrupt index -> still exit 7 (occupied, not index error 8)
    ulid3 = _new_ulid()
    _seed_drive(env, paths, ulid3, "v1")
    _write_lease(env, ulid3, owner=OTHER)
    assert cli.main(["push", "session", f"agora:{ulid3}"]) == 7


def test_c800_4_f_deadline_three_moments(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m1 = _seed_drive(env, paths, ulid, "v1")
    _set_index(paths, ulid, m1, "v1")
    m2 = _make_session(paths, ulid, "v2")
    hdr = _header(ulid, f"t-{ulid}")

    # Moment 0: _index_base already expired -> DeadlineExceeded (not ("error", ...))
    t = [0.0]
    dl0 = store.Deadline(1.0, clock=lambda: t[0])
    t[0] = 2.0
    drv0 = store.Drive(paths, deadline=dl0)
    with pytest.raises(store.DeadlineExceeded):
        store._index_base(paths, ulid, drv0)

    # Moment 1: expires BEFORE COMMIT (during mirror md5 check) -> ROLLBACK, index unchanged, exit 11
    t1 = [0.0]
    dl1 = store.Deadline(1.0, clock=lambda: t1[0])
    drv1 = store.Drive(paths, deadline=dl1)
    orig_md5_file = store.md5_file

    def _expire_during_md5(p):
        res = orig_md5_file(p)
        t1[0] = 2.0
        return res

    monkeypatch.setattr(store, "md5_file", _expire_during_md5)
    with pytest.raises(store.DeadlineExceeded):
        store.record_pushed(paths, ulid, m1, m2, hdr, "v2", drv1)
    monkeypatch.setattr(store, "md5_file", orig_md5_file)
    assert _index_md5(paths, ulid) == m1

    # Moment 2a: busy hit cap AND deadline exhausted -> DeadlineExceeded (NOT swallowed warning)
    t2 = [0.0]
    dl2 = store.Deadline(0.5, clock=lambda: t2[0])
    drv2 = store.Drive(paths, deadline=dl2)

    class _BusyConn:
        in_transaction = False

        def execute(self, sql, *args):
            if sql == "BEGIN IMMEDIATE":
                t2[0] = 1.0  # deadline exhausted during busy wait
                raise sqlite3.OperationalError("database is locked")
            if sql == "PRAGMA user_version":
                return type("R", (), {"fetchone": lambda self: (store.INDEX_VERSION,)})()
            if "sqlite_master" in sql:
                return [(name,) for name in store._INDEX_TABLES]
            return None

        def close(self):
            pass

    orig_connect = store.sqlite3.connect
    monkeypatch.setattr(store.sqlite3, "connect", lambda *a, **k: _BusyConn())
    with pytest.raises(store.DeadlineExceeded):
        store.record_pushed(paths, ulid, m1, m2, hdr, "v2", drv2)

    # Moment 2b: busy hit 2.0s cap WHILE deadline STILL has room -> warns, returns False, push exits 0
    t3 = [0.0]
    dl3 = store.Deadline(10.0, clock=lambda: t3[0])
    drv3 = store.Drive(paths, deadline=dl3)

    class _BusyWithRoom(_BusyConn):
        def execute(self, sql, *args):
            if sql == "BEGIN IMMEDIATE":
                t3[0] = 2.0  # hit 2s cap, 8s left
                raise sqlite3.OperationalError("database is locked")
            return super().execute(sql, *args)

    monkeypatch.setattr(store.sqlite3, "connect", lambda *a, **k: _BusyWithRoom())
    assert store.record_pushed(paths, ulid, m1, m2, hdr, "v2", drv3) is False
    assert "無法更新索引" in capsys.readouterr().err
    monkeypatch.setattr(store.sqlite3, "connect", orig_connect)
    assert _index_md5(paths, ulid) == m1

    # Moment 3: expires during COMMIT -> we do not assert uncommitted (commit result stands)
    t4 = [0.0]
    dl4 = store.Deadline(1.0, clock=lambda: t4[0])
    drv4 = store.Drive(paths, deadline=dl4)

    class _RealConnWrap:
        def __init__(self, inner):
            self._inner = inner

        @property
        def in_transaction(self):
            return self._inner.in_transaction

        def execute(self, sql, *args):
            res = self._inner.execute(sql, *args)
            if sql == "COMMIT":
                t4[0] = 2.0
            return res

        def close(self):
            return self._inner.close()

    monkeypatch.setattr(store.sqlite3, "connect", lambda *a, **k: _RealConnWrap(orig_connect(*a, **k)))
    assert store.record_pushed(paths, ulid, m1, m2, hdr, "v2", drv4) is True
    monkeypatch.setattr(store.sqlite3, "connect", orig_connect)
    assert _index_md5(paths, ulid) == m2


# ---------------------------------------------------------------------------
# C-800-5: Single evidence source (same dict for guard & #810 no-op)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_5_single_listed_object_drives_guard_and_noop(env, tmp_path, monkeypatch, kind):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m1 = _seed_drive(env, paths, ulid, "v1", kind=kind)
    _set_index(paths, ulid, m1, "v1", kind=kind)

    seen_ids = []
    orig_refuse = publish.refuse_mirror

    def _spy(d, p, u, m, listed=None, **kw):
        seen_ids.append(id(listed))
        return orig_refuse(d, p, u, m, listed, **kw)

    monkeypatch.setattr(publish, "refuse_mirror", _spy)
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    assert len(seen_ids) == 1
    assert _uploads(tmp_path, mark) == []
    assert _verbs(tmp_path, mark) == {"lsjson": 2}


# ---------------------------------------------------------------------------
# C-800-6: UNKNOWN fail-closed exit 8, CLI branches, spy listed is not None
# ---------------------------------------------------------------------------

def test_c800_6_a_direct_refuse_mirror_unknown(env, tmp_path):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    _make_session(paths, ulid, "v1")
    drive = store.Drive(paths)
    mark = len(_calls(tmp_path))
    for bad in [{}, {"other": "x"}, {"session.md": ""}, {"session.md": "not-hex"}, {"session.md": "A" * 32}]:
        publish.REFUSED.clear()
        with pytest.raises(lease.LeaseError) as exc:
            publish.refuse_mirror(drive, paths, ulid, "a" * 32, bad, base=("norow",))
        assert exc.value.code == "unverified"
        assert publish.REFUSED[ulid] == "unverified"
    assert _calls(tmp_path)[mark:] == []


@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_6_b_cli_branches(env, tmp_path, monkeypatch, capsys, kind):
    paths = store.Paths.from_env()
    # Skip listing + orphan folder -> exit 8, no upload
    u_orphan = _new_ulid()
    _make_session(paths, u_orphan, "v1", kind=kind)
    (_cloud_dir(env, u_orphan)).mkdir(parents=True)
    (_cloud_dir(env, u_orphan) / "seg-0001-0000-aaaaaaaaaaaa.part").write_bytes(b"o")
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u_orphan}"]) == 8
    assert _uploads(tmp_path, mark) == []
    capsys.readouterr()

    # Skip listing + empty folder -> existing _absent ("沒有傳", exit 0)
    u_empty = _new_ulid()
    _make_session(paths, u_empty, "v1", kind=kind)
    _cloud_dir(env, u_empty).mkdir(parents=True)
    assert cli.main(["push", "session", f"agora:{u_empty}"]) == 0
    assert "沒有傳" in capsys.readouterr().err

    # Whole listing + ULID in listing missing session.md -> exit 8
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    assert cli.main(["push", "session", f"agora:{u_orphan}"]) == 8
    capsys.readouterr()

    # Whole listing + ULID in listing with empty hash -> exit 8
    u_empty_hash = _new_ulid()
    _seed_drive(env, paths, u_empty_hash, "v1", kind=kind)
    orig_ls = store._listing_with_md5
    monkeypatch.setattr(store, "_listing_with_md5",
                        lambda d: {u_empty_hash: {"session.md": ""}})
    orig_l1 = store.Drive.list_one
    monkeypatch.setattr(store.Drive, "list_one",
                        lambda self, u, **kw: {"session.md": ""} if u == u_empty_hash else orig_l1(self, u, **kw))
    assert cli.main(["push", "session", f"agora:{u_empty_hash}"]) == 8
    monkeypatch.setattr(store, "_listing_with_md5", orig_ls)
    monkeypatch.setattr(store.Drive, "list_one", orig_l1)
    capsys.readouterr()

    # Whole listing + ULID NOT in listing -> existing _absent (exit 0)
    u_absent = _new_ulid()
    _make_session(paths, u_absent, "v1", kind=kind)
    assert cli.main(["push", "session", f"agora:{u_absent}"]) == 0
    assert "沒有傳" in capsys.readouterr().err


def test_c800_6_e_production_call_sites_never_pass_none(env, monkeypatch):
    paths = store.Paths.from_env()
    seen_refuse = []
    seen_gate = []
    orig_refuse = publish.refuse_mirror
    orig_gate = lease.gate

    def _spy_refuse(d, p, u, m, listed=None, **kw):
        seen_refuse.append(listed)
        return orig_refuse(d, p, u, m, listed, **kw)

    def _spy_gate(d, p, items, **kw):
        seen_gate.extend(lst for _, lst in items)
        return orig_gate(d, p, items, **kw)

    monkeypatch.setattr(publish, "refuse_mirror", _spy_refuse)
    monkeypatch.setattr(lease, "gate", _spy_gate)

    # 1. skip_listing (cache.py:441)
    u1 = _new_ulid()
    _seed_drive(env, paths, u1, "v1")
    assert cli.main(["push", "session", f"agora:{u1}"]) == 0

    # 2. whole listing (cache.py:472)
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    assert cli.main(["push", "session", f"agora:{u1}"]) == 0

    # 3. _push_back (cache.py:594)
    u2 = _new_ulid()
    _make_session(paths, u2, "v1")
    assert cli.main(["push", "session", f"agora:{u2}", "--not-exist-upload"]) == 0

    assert len(seen_refuse) == 3 and all(x is not None for x in seen_refuse)
    assert len(seen_gate) == 3 and all(x is not None for x in seen_gate)


# ---------------------------------------------------------------------------
# C-800-8: Interleavings E1, E2 (correct & counterfactual), E4
# ---------------------------------------------------------------------------

def test_c800_8_e1_not_protected_documented(env):
    """E1 (known limit): index already equals R while mirror holds old M -> allowed."""
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m_old = _make_session(paths, ulid, "v1_old")
    m_remote = _write_cloud(env, ulid, "v2_remote")
    _set_index(paths, ulid, m_remote, "v2_remote")
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m_old


def test_c800_8_e2_correct_order_vs_counterfactual(env, tmp_path, monkeypatch):
    """E2: correct order (I before M) is safe no-op; reversed order uploads old M."""
    paths = store.Paths.from_env()
    # Correct order: read I (=v1), sync lands (mirror<-v2, index<-v2), read M (=v2) -> M==R no-op
    u1 = _new_ulid()
    m1 = _seed_drive(env, paths, u1, "v1")
    _set_index(paths, u1, m1, "v1")
    m2 = _write_cloud(env, u1, "v2_cloud")
    orig_base = store._index_base

    def _sync_after_base(p, u, d=None):
        b = orig_base(p, u, d)
        _make_session(p, u, "v2_cloud")
        _set_index(p, u, m2, "v2_cloud")
        return b

    monkeypatch.setattr(store, "_index_base", _sync_after_base)
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u1}"]) == 0
    assert _uploads(tmp_path, mark) == []
    monkeypatch.setattr(store, "_index_base", orig_base)

    # Counterfactual (reversed: read M=v1 first, sync lands, then read I=v2) -> wrongly uploads old M!
    u2 = _new_ulid()
    m1_b = _seed_drive(env, paths, u2, "v1")
    _set_index(paths, u2, m1_b, "v1")
    m2_b = _write_cloud(env, u2, "v2_cloud")
    drive = store.Drive(paths)
    old_data = (paths.mirror / u2 / "session.md").read_bytes()
    old_digest = hashlib.md5(old_data).hexdigest()
    # sync completes AFTER M was read, BEFORE I is read
    _make_session(paths, u2, "v2_cloud")
    _set_index(paths, u2, m2_b, "v2_cloud")
    late_base = store._index_base(paths, u2, drive)
    assert late_base == ("row", m2_b)
    # Using reversed (old_digest, late_base) lets old M overwrite v2_cloud!
    store._push_session_md_only(drive, paths, u2, {"session.md": m2_b}, old_data, old_digest, base=late_base)
    assert hashlib.md5((_cloud_dir(env, u2) / "session.md").read_bytes()).hexdigest() == old_digest


@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_8_e4_snapshot_uploaded_when_mirror_changes_after_guard(env, monkeypatch, kind):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m1 = _seed_drive(env, paths, ulid, "v1", kind=kind)
    _set_index(paths, ulid, m1, "v1", kind=kind)
    m2_snap = _make_session(paths, ulid, "v2_snap", kind=kind)

    orig_refuse = publish.refuse_mirror

    def _swap(d, p, u, m, listed=None, **kw):
        orig_refuse(d, p, u, m, listed, **kw)
        _make_session(p, u, "v3_later", kind=kind)

    monkeypatch.setattr(publish, "refuse_mirror", _swap)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m2_snap
    # Because mirror now holds v3_later (E7), index stays at m1
    assert _index_md5(paths, ulid) == m1


# ---------------------------------------------------------------------------
# C-800-9: B path (stage after _waiting check)
# ---------------------------------------------------------------------------

def test_c800_9_b_path_stage_after_waiting(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid, _m1, m_remote, _snap = _stale_setup(env, paths)
    assert not cache._waiting(paths, ulid)

    orig_look = store._directed_look

    def _stage_during_look(d, u):
        res = orig_look(d, u)
        store.stage(paths, _header(u, "staged"), "## user\nstaged\n", None, update=True, kind="edit")
        return res

    monkeypatch.setattr(store, "_directed_look", _stage_during_look)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 7
    assert hashlib.md5((_cloud_dir(env, ulid) / "session.md").read_bytes()).hexdigest() == m_remote
    assert (paths.outbox / ulid).is_dir()


# ---------------------------------------------------------------------------
# C-800-10: Managed unchanged
# ---------------------------------------------------------------------------

def test_c800_10_managed_unchanged(env):
    paths = store.Paths.from_env()
    # Managed, M != R (own valid lease) -> exit 8
    u1 = _new_ulid()
    _seed_drive(env, paths, u1, "v1")
    _write_lease(env, u1, owner=ME)
    _make_session(paths, u1, "v2_local")
    assert cli.main(["push", "session", f"agora:{u1}"]) == 8

    # Managed, M == R (own valid lease) -> exit 0
    u2 = _new_ulid()
    _seed_drive(env, paths, u2, "v1")
    _write_lease(env, u2, owner=ME)
    assert cli.main(["push", "session", f"agora:{u2}"]) == 0


# ---------------------------------------------------------------------------
# C-800-11: record_pushed unit tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_11_record_pushed_unit(env, monkeypatch, capsys, kind):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m1 = _make_session(paths, ulid, "v1", kind=kind)
    hdr_snap = _header(ulid, "snap-title", kind=kind)

    # (d) missing index -> False, does not create index.sqlite
    assert store.record_pushed(paths, ulid, "0" * 32, m1, hdr_snap, "snap-body") is False
    assert not (paths.cache / "index.sqlite").exists()

    # (a) valid -> True, stores snapshot header/body (not mirror's title)
    _set_index(paths, ulid, "0" * 32, "v0", kind=kind)
    assert store.record_pushed(paths, ulid, "0" * 32, m1, hdr_snap, "snap-body") is True
    idx = store.Index(paths)
    assert idx.md5(ulid) == m1
    assert idx.header(ulid)["title"] == "snap-title"
    idx.db.close()

    # (b) E5: row already changed -> False, keeps newer row
    assert store.record_pushed(paths, ulid, "0" * 32, m1, hdr_snap, "other") is False
    assert _index_md5(paths, ulid) == m1

    # (c) E7: mirror md5 != M -> False, keeps existing row
    m2 = _make_session(paths, ulid, "v2_mirror", kind=kind)
    assert store.record_pushed(paths, ulid, m1, "f" * 32, hdr_snap, "body") is False
    assert _index_md5(paths, ulid) == m1

    # (d) race: exists() True then file removed before connect -> mode=rw does NOT create empty db
    db_path = paths.cache / "index.sqlite"
    orig_connect = store.sqlite3.connect

    def _unlink_then_connect(*a, **k):
        target = a[0] if a else k.get("database", "")
        if "mode=rw" in str(target):
            db_path.unlink(missing_ok=True)
        return orig_connect(*a, **k)

    monkeypatch.setattr(store.sqlite3, "connect", _unlink_then_connect)
    assert store.record_pushed(paths, ulid, m1, m2, hdr_snap, "body") is False
    monkeypatch.setattr(store.sqlite3, "connect", orig_connect)
    assert not db_path.exists()
    capsys.readouterr()

    # (d) bad version with full schema and matching row -> warns, False, does not write
    _set_index(paths, ulid, m1, "v1", kind=kind)
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA user_version = 999")
    con.commit()
    con.close()
    capsys.readouterr()
    assert store.record_pushed(paths, ulid, m1, m2, hdr_snap, "body") is False
    assert "版本不符" in capsys.readouterr().err
    con = sqlite3.connect(f"{db_path.absolute().as_uri()}?mode=ro", uri=True)
    try:
        assert con.execute("SELECT md5 FROM sessions WHERE ulid=?", (ulid,)).fetchone()[0] == m1
    finally:
        con.close()

    # (d) incomplete schema -> warns, False
    db_path.unlink()
    con = sqlite3.connect(db_path)
    con.execute(f"PRAGMA user_version = {store.INDEX_VERSION}")
    con.execute("CREATE TABLE sessions (ulid TEXT PRIMARY KEY, md5 TEXT)")
    con.close()
    assert store.record_pushed(paths, ulid, m1, m2, hdr_snap, "body") is False
    assert "資料表不完整" in capsys.readouterr().err


def test_c800_11_e_f_g_h_lock_busy_deadline_atomic(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    m1 = _seed_drive(env, paths, ulid, "v1")
    _set_index(paths, ulid, m1, "v1")
    m2 = _make_session(paths, ulid, "v2")
    hdr = _header(ulid, "v2")

    # (e) another process holding index.lock -> push still succeeds & updates index (no flock)
    lock_file = paths.cache / "index.lock"
    with open(lock_file, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    assert _index_md5(paths, ulid) == m2

    # (f) another connection holds write lock while deadline has room -> gives up, warns, push exit 0
    m3 = _make_session(paths, ulid, "v3")
    blocker = sqlite3.connect(paths.cache / "index.sqlite", isolation_level=None)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        dl = store.Deadline(10.0)
        drv = store.Drive(paths, deadline=dl)
        assert store.record_pushed(paths, ulid, m2, m3, hdr, "v3", drv) is False
        assert "無法更新索引" in capsys.readouterr().err
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()
    assert _index_md5(paths, ulid) == m2

    # (g) DeadlineExceeded propagates
    t = [0.0]
    dl_exp = store.Deadline(1.0, clock=lambda: t[0])
    t[0] = 2.0
    with pytest.raises(store.DeadlineExceeded):
        store.record_pushed(paths, ulid, m2, m3, hdr, "v3", store.Drive(paths, deadline=dl_exp))

    # (h) _write_row atomicity: trigger fails on INSERT into sessions -> all 3 tables unchanged
    con = sqlite3.connect(paths.cache / "index.sqlite", isolation_level=None)
    con.execute("INSERT OR REPLACE INTO cloud_missing VALUES (?)", (ulid,))
    con.execute("CREATE TRIGGER fail_sess BEFORE INSERT ON sessions BEGIN SELECT RAISE(ABORT, 'boom'); END")
    con.close()
    assert store.record_pushed(paths, ulid, m2, m3, hdr, "v3") is False
    con = sqlite3.connect(paths.cache / "index.sqlite")
    assert con.execute("SELECT md5 FROM sessions WHERE ulid=?", (ulid,)).fetchone() == (m2,)
    assert con.execute("SELECT COUNT(*) FROM fts WHERE ulid=?", (ulid,)).fetchone() == (1,)
    assert con.execute("SELECT COUNT(*) FROM cloud_missing WHERE ulid=?", (ulid,)).fetchone() == (1,)
    con.close()


@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_11_i_overwrite_respects_e5_e7(env, monkeypatch, kind):
    paths = store.Paths.from_env()
    # E5 on overwrite: index changed during upload -> not overwritten
    u1 = _new_ulid()
    m0 = _seed_drive(env, paths, u1, "v0", kind=kind)
    _set_index(paths, u1, m0, "v0", kind=kind)
    _write_cloud(env, u1, "v2_remote", kind=kind)
    _make_session(paths, u1, "v1_local", kind=kind)
    orig_record = store.record_pushed

    def _e5(p, u, expect, md5, hdr, body, drv=None):
        _set_index(p, u, "a" * 32, "other", kind=kind)
        return orig_record(p, u, expect, md5, hdr, body, drv)

    monkeypatch.setattr(store, "record_pushed", _e5)
    assert cli.main(["push", "session", f"agora:{u1}", "--not-exist-upload"]) == 0
    assert _index_md5(paths, u1) == "a" * 32
    monkeypatch.setattr(store, "record_pushed", orig_record)

    # E7 on overwrite: mirror changed before record_pushed -> not updated
    u2 = _new_ulid()
    m0_2 = _seed_drive(env, paths, u2, "v0", kind=kind)
    _set_index(paths, u2, m0_2, "v0", kind=kind)
    _write_cloud(env, u2, "v2_remote", kind=kind)
    _make_session(paths, u2, "v1_local", kind=kind)

    def _e7(p, u, expect, md5, hdr, body, drv=None):
        _make_session(p, u, "v3_mirror", kind=kind)
        return orig_record(p, u, expect, md5, hdr, body, drv)

    monkeypatch.setattr(store, "record_pushed", _e7)
    assert cli.main(["push", "session", f"agora:{u2}", "--not-exist-upload"]) == 0
    assert _index_md5(paths, u2) == m0_2


# ---------------------------------------------------------------------------
# C-800-13: Backup failure, corrupt rewrite, concurrent write, snapshot bytes
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_13_backup_failure_corrupt_and_snapshot(env, monkeypatch, capsys, kind):
    paths = store.Paths.from_env()
    ulid, m1, _m_remote, snap = _stale_setup(env, paths, kind=kind)

    # (a) write failure -> exit 7, says 沒有備份成功, NOT 已另存
    with monkeypatch.context() as m:
        m.setattr(store, "_backup_rejected", lambda p, u, mm, s: (False, "disk full"))
        assert cli.main(["push", "session", f"agora:{ulid}"]) == 7
        err = capsys.readouterr().err
        assert "沒有備份成功" in err and "已另存" not in err

    # (b1) corrupt existing backup -> atomically rewritten, success wording
    dest = paths.state / "push-rejected" / f"{ulid}-{m1}.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"corrupt")
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 7
    assert "已另存一份到" in capsys.readouterr().err
    assert dest.read_bytes() == snap

    # (b2) corrupt existing backup and rewrite fails -> failure wording, still exit 7
    dest.write_bytes(b"corrupt")
    with monkeypatch.context() as m:
        m.setattr(store.os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("ro")))
        assert cli.main(["push", "session", f"agora:{ulid}"]) == 7
        err = capsys.readouterr().err
        assert "沒有備份成功" in err and "已另存" not in err
        assert not list(dest.parent.glob("*.tmp"))

    # (d) backup uses snapshot even if mirror is replaced between guard and backup
    orig_backup = store._backup_rejected

    def _swap_before_backup(p, u, m, s):
        _make_session(p, u, "replaced_before_backup", kind=kind)
        return orig_backup(p, u, m, s)

    dest.unlink(missing_ok=True)
    monkeypatch.setattr(store, "_backup_rejected", _swap_before_backup)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 7
    assert dest.read_bytes() == snap


def test_c800_13_c_concurrent_backup_writes(env):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    snap = b"hello world snapshot " * 500
    m = hashlib.md5(snap).hexdigest()
    code = (
        "import sys; from agora import store; "
        f"p = store.Paths.from_env(); ok, _ = store._backup_rejected(p, {ulid!r}, {m!r}, {snap!r}); "
        "assert ok"
    )
    child_env = {**os.environ, "PYTHONPATH": str(SRC)}
    p1 = subprocess.Popen([sys.executable, "-c", code], env=child_env)
    p2 = subprocess.Popen([sys.executable, "-c", code], env=child_env)
    assert p1.wait(timeout=30) == 0 and p2.wait(timeout=30) == 0
    dest = paths.state / "push-rejected" / f"{ulid}-{m}.md"
    assert dest.read_bytes() == snap
    assert not list(dest.parent.glob("*.tmp"))


# ---------------------------------------------------------------------------
# C-800-15: Lease evidence takes managed branch (and flag cannot override)
# ---------------------------------------------------------------------------

def test_c800_15_chunks_late_lease_and_flag(env, tmp_path, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    orig_ls = store._listing_with_md5

    def _strip_lease(drive):
        data = orig_ls(drive)
        return {k: {fk: fv for fk, fv in v.items() if fk != "lease.json"} for k, v in data.items()}

    monkeypatch.setattr(store, "_listing_with_md5", _strip_lease)

    # (a) whole listing has no lease, list_one sees other's lease -> exit 7 (occupied), no upload
    u1 = _new_ulid()
    _seed_drive(env, paths, u1, "v1", kind="chunks")
    _write_lease(env, u1, owner=OTHER)
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u1}"]) == 7
    assert _uploads(tmp_path, mark) == []

    # (d) --not-exist-upload still cannot override lease!
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u1}", "--not-exist-upload"]) == 7
    assert _uploads(tmp_path, mark) == []

    # (a) own valid lease + M != R -> exit 8
    u2 = _new_ulid()
    _seed_drive(env, paths, u2, "v1", kind="chunks")
    _write_lease(env, u2, owner=ME)
    _make_session(paths, u2, "v2_local", kind="chunks")
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u2}"]) == 8
    assert _uploads(tmp_path, mark) == []

    # Control: own valid lease + M == R -> exit 0, no upload
    u3 = _new_ulid()
    _seed_drive(env, paths, u3, "v1", kind="chunks")
    _write_lease(env, u3, owner=ME)
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u3}"]) == 0
    assert _uploads(tmp_path, mark) == []


def test_c800_15_none_lease_seen_and_only_lease(env, tmp_path):
    paths = store.Paths.from_env()
    # (b) no raw: listed directly carries lease.json (other holder -> 7)
    u1 = _new_ulid()
    _seed_drive(env, paths, u1, "v1")
    _write_lease(env, u1, owner=OTHER)
    assert cli.main(["push", "session", f"agora:{u1}"]) == 7

    # (b) no raw: local lease-seen triggers gate's directed look -> own lease + M != R -> 8
    u2 = _new_ulid()
    _seed_drive(env, paths, u2, "v1")
    _write_lease(env, u2, owner=ME)
    lease.mark_seen(paths, u2)
    _make_session(paths, u2, "v2_local")
    assert cli.main(["push", "session", f"agora:{u2}"]) == 8

    # (c) only lease.json, no session.md -> exit 8, no upload
    u3 = _new_ulid()
    _make_session(paths, u3, "v1")
    _write_lease(env, u3, owner=OTHER)
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u3}"]) == 8
    assert _uploads(tmp_path, mark) == []

    # Control: own valid lease + M == R -> exit 0, no upload
    u4 = _new_ulid()
    _seed_drive(env, paths, u4, "v1")
    _write_lease(env, u4, owner=ME)
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u4}"]) == 0
    assert _uploads(tmp_path, mark) == []


# ---------------------------------------------------------------------------
# C-800-16: Latest list wins (chunks whole listing, no flag)
# ---------------------------------------------------------------------------

def test_c800_16_latest_list_wins(env, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    ulid, _m1, _m_remote, _snap = _stale_setup(env, paths, kind="chunks")

    orig_ls = store._listing_with_md5
    orig_l1 = store.Drive.list_one

    # Whole listing UNKNOWN -> list_one valid (stale) -> exit 7
    monkeypatch.setattr(store, "_listing_with_md5", lambda d: {ulid: {"session.md": ""}})
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 7

    # Whole listing UNKNOWN -> list_one valid (same md5) -> exit 0 no-op
    _write_cloud(env, ulid, "v1", kind="chunks")
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0

    # Whole listing valid -> list_one UNKNOWN -> exit 8 (does not reuse earlier valid list)
    monkeypatch.setattr(store, "_listing_with_md5", orig_ls)
    monkeypatch.setattr(store.Drive, "list_one", lambda self, u, **kw: {"session.md": ""})
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 8

    # Both UNKNOWN -> exit 8
    monkeypatch.setattr(store, "_listing_with_md5", lambda d: {ulid: {"session.md": ""}})
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 8

    # Spy: refuse_mirror receives exact same on_drive object
    monkeypatch.setattr(store, "_listing_with_md5", orig_ls)
    fake_l1 = {_SEG_FILE: _RAW_MD5, "session.md": store.md5_file(paths.mirror / ulid / "session.md")}
    monkeypatch.setattr(store.Drive, "list_one", lambda self, u, **kw: fake_l1)
    seen = []
    orig_refuse = publish.refuse_mirror

    def _spy(d, p, u, m, listed=None, **kw):
        seen.append(listed)
        return orig_refuse(d, p, u, m, listed, **kw)

    monkeypatch.setattr(publish, "refuse_mirror", _spy)
    assert cli.main(["push", "session", f"agora:{ulid}"]) == 0
    assert seen == [fake_l1] and seen[0] is fake_l1
    monkeypatch.setattr(store.Drive, "list_one", orig_l1)


# ---------------------------------------------------------------------------
# C-800-17: (A) overwrite & (B) revive (including v1.7 (m)(n))
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_17_a_overwrite_and_continuity(env, tmp_path, monkeypatch, capsys, kind):
    paths = store.Paths.from_env()
    # (a) UNKNOWN + --not-exist-upload (ULID in listing) -> overwrites
    u1 = _new_ulid()
    m1 = _make_session(paths, u1, "v1_local", kind=kind)
    _cloud_dir(env, u1).mkdir(parents=True)
    (_cloud_dir(env, u1) / "seg-0001-0000-bbbbbbbbbbbb.part").write_bytes(b"o")
    assert cli.main(["push", "session", f"agora:{u1}", "--not-exist-upload"]) == 0
    assert hashlib.md5((_cloud_dir(env, u1) / "session.md").read_bytes()).hexdigest() == m1

    # (b)(e)(g) valid md5, cloud newer (I != R) -> overwrites (new semantics), no backup, records index
    u2 = _new_ulid()
    m0 = _seed_drive(env, paths, u2, "v0", kind=kind)
    _set_index(paths, u2, m0, "v0", kind=kind)
    _write_cloud(env, u2, "v2_remote", kind=kind)
    m_v1 = _make_session(paths, u2, "v1_local", kind=kind)
    assert cli.main(["push", "session", f"agora:{u2}", "--not-exist-upload"]) == 0
    assert hashlib.md5((_cloud_dir(env, u2) / "session.md").read_bytes()).hexdigest() == m_v1
    assert not (paths.state / "push-rejected" / f"{u2}-{m_v1}.md").exists()
    assert _index_md5(paths, u2) == m_v1

    # (g) next edit V3 WITHOUT flag -> exit 0!
    m_v3 = _make_session(paths, u2, "v3_local", kind=kind)
    assert cli.main(["push", "session", f"agora:{u2}"]) == 0
    assert hashlib.md5((_cloud_dir(env, u2) / "session.md").read_bytes()).hexdigest() == m_v3

    # (c) M == R with --not-exist-upload -> session.md not re-uploaded
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u2}", "--not-exist-upload"]) == 0
    assert _uploads(tmp_path, mark) == []

    # (g) base == norow: overwrite succeeds, does not write index; next edit without flag exits 7
    u3 = _new_ulid()
    _seed_drive(env, paths, u3, "v0", kind=kind)
    _make_session(paths, u3, "v1_local", kind=kind)
    assert cli.main(["push", "session", f"agora:{u3}", "--not-exist-upload"]) == 0
    assert _index_md5(paths, u3) is None
    _make_session(paths, u3, "v2_local", kind=kind)
    assert cli.main(["push", "session", f"agora:{u3}"]) == 7

    # (d) empty folder / ULID not in listing -> unchanged existing rules (exit 2)
    u4 = _new_ulid()
    _make_session(paths, u4, "v1", kind=kind)
    _cloud_dir(env, u4).mkdir(parents=True)
    assert cli.main(["push", "session", f"agora:{u4}", "--not-exist-upload"]) == 2
    assert "空" in capsys.readouterr().err


def test_c800_17_f_wording_in_message_and_readme():
    assert "新增的覆寫用法" in publish._UNKNOWN_MSG
    assert "既有語意" not in publish._UNKNOWN_MSG
    assert "雲端的版本可以被覆蓋" in publish._UNKNOWN_MSG
    assert "雲端沒有這個 session" not in publish._UNKNOWN_MSG
    readme = (Path(__file__).resolve().parent.parent.parent / "README.md").read_text(encoding="utf-8")
    assert "新增的覆寫用法" in readme
    assert "雲端沒有這個 session" not in readme


@pytest.mark.parametrize("kind", ["none", "chunks"])
def test_c800_17_b_revive_normal_and_fresh(env, kind):
    paths = store.Paths.from_env()
    # (k) fresh Drive (no sessions/) -> revive succeeds
    u_fresh = _new_ulid()
    m_fresh = _make_session(paths, u_fresh, "v1", kind=kind)
    assert cli.main(["push", "session", f"agora:{u_fresh}", "--not-exist-upload"]) == 0
    assert hashlib.md5((_cloud_dir(env, u_fresh) / "session.md").read_bytes()).hexdigest() == m_fresh

    # (h)(l) sessions/ exists, rc=3 and second list still empty ({}) -> revive succeeds
    u_rev = _new_ulid()
    m_rev = _make_session(paths, u_rev, "v1", kind=kind)
    assert cli.main(["push", "session", f"agora:{u_rev}", "--not-exist-upload"]) == 0
    assert hashlib.md5((_cloud_dir(env, u_rev) / "session.md").read_bytes()).hexdigest() == m_rev


def test_c800_17_b_i_j_revive_chunks_late_present_or_lease(env, tmp_path, monkeypatch):
    paths = store.Paths.from_env()
    # Ensure sessions/ exists so _push_back runs (not fresh)
    keep = _new_ulid()
    _seed_drive(env, paths, keep, "keep")
    orig_ls = store._listing_with_md5

    # (i) absent in whole listing, rc=3 -> chunks second list_one sees other machine's valid md5 -> exit 7
    u1 = _new_ulid()
    _make_session(paths, u1, "v1_local", kind="chunks")
    _set_index(paths, u1, "1" * 32, "v0", kind="chunks")
    other_md5 = _write_cloud(env, u1, "v2_other", kind="chunks")
    monkeypatch.setattr(store, "_listing_with_md5", lambda d: {k: v for k, v in orig_ls(d).items() if k != u1})
    monkeypatch.setattr(store, "_directed_look", lambda d, u: store._Look(False, {}))
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u1}", "--not-exist-upload"]) == 7
    assert _uploads(tmp_path, mark) == []
    assert hashlib.md5((_cloud_dir(env, u1) / "session.md").read_bytes()).hexdigest() == other_md5

    # (j) absent in whole listing, rc=3 -> chunks second list_one sees lease.json -> managed, no revive (exit 7)
    u2 = _new_ulid()
    _make_session(paths, u2, "v1_local", kind="chunks")
    _write_cloud(env, u2, "v2_other", kind="chunks")
    _write_lease(env, u2, owner=OTHER)
    monkeypatch.setattr(store, "_listing_with_md5", lambda d: {k: v for k, v in orig_ls(d).items() if k != u2})
    mark = len(_calls(tmp_path))
    assert cli.main(["push", "session", f"agora:{u2}", "--not-exist-upload"]) == 7
    assert _uploads(tmp_path, mark) == []


@pytest.mark.parametrize("bad_val", ["", "not-hex"])
def test_c800_17_b_m_n_revive_invalid_hash_is_exit_8(env, tmp_path, monkeypatch, bad_val):
    paths = store.Paths.from_env()
    # Direct no-raw revive path: session.md key present with empty / non-hex value -> unverified (8)
    u_none = _new_ulid()
    m_none = _make_session(paths, u_none, "v1_local", kind="none")
    drive = store.Drive(paths)
    publish.REFUSED.clear()
    with pytest.raises(lease.LeaseError) as exc:
        publish.refuse_mirror(drive, paths, u_none, m_none, {"session.md": bad_val},
                              base=("row", m_none), snapshot=b"x", override="revive")
    assert exc.value.code == "unverified"
    assert publish.REFUSED[u_none] == "unverified"

    # Chunks CLI path: absent in whole listing, rc=3 on initial _directed_look,
    # then second list_one returns {"session.md": bad_val} -> exit 8, no upload, cloud kept
    keep = _new_ulid()
    _seed_drive(env, paths, keep, "keep")
    orig_ls = store._listing_with_md5
    u_chunks = _new_ulid()
    _make_session(paths, u_chunks, "v1_local", kind="chunks")
    other_md5 = _write_cloud(env, u_chunks, "v2_other", kind="chunks")
    monkeypatch.setattr(store, "_listing_with_md5", lambda d: {k: v for k, v in orig_ls(d).items() if k != u_chunks})
    monkeypatch.setattr(store, "_directed_look", lambda d, u: store._Look(False, {}))
    monkeypatch.setattr(store.Drive, "list_one", lambda self, u, **kw: {"session.md": bad_val})
    mark = len(_calls(tmp_path))

    rc = cli.main(["push", "session", f"agora:{u_chunks}", "--not-exist-upload"])

    assert rc == 8
    assert _uploads(tmp_path, mark) == []
    assert hashlib.md5((_cloud_dir(env, u_chunks) / "session.md").read_bytes()).hexdigest() == other_md5


@pytest.mark.parametrize("bad_override", ["overwrite ", "gone", "bogus", ""])
def test_refuse_mirror_unknown_override_raises_value_error(env, bad_override):
    paths = store.Paths.from_env()
    ulid = _new_ulid()
    md5 = _make_session(paths, ulid, "v1_local", kind="none")
    drive = store.Drive(paths)
    with pytest.raises(ValueError):
        publish.refuse_mirror(drive, paths, ulid, md5, {"session.md": md5},
                              base=("row", md5), snapshot=b"x", override=bad_override)
    assert ulid not in publish.REFUSED
