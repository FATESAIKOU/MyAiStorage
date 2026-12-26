import _guard  # noqa: F401

import fcntl
import sqlite3
from pathlib import Path

import pytest

from agora import store
from agora.store import DeadlineExceeded, Index, Paths, record_pushed


def _paths(tmp_path: Path) -> Paths:
    paths = Paths.from_env()
    paths.cache.mkdir(parents=True, exist_ok=True)
    paths.mirror.mkdir(parents=True, exist_ok=True)
    paths.state.mkdir(parents=True, exist_ok=True)
    return paths


def _replace_index(paths: Paths) -> Index:
    """Delete index.sqlite / -wal / -shm and build a brand new Index."""
    db_path = paths.cache / "index.sqlite"
    for suffix in ("", "-wal", "-shm"):
        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
    return Index(paths)


def _ro(paths: Paths) -> sqlite3.Connection:
    db_path = paths.cache / "index.sqlite"
    return sqlite3.connect(f"{db_path.absolute().as_uri()}?mode=ro", uri=True)


def _header(ulid: str) -> dict:
    return {"id": ulid, "agent": "test", "source_id": ulid, "created": "2026-01-01T00:00:00Z"}


def _write_mirror(paths: Paths, ulid: str, text: str) -> str:
    d = paths.mirror / ulid
    d.mkdir(parents=True, exist_ok=True)
    f = d / "session.md"
    f.write_text(text, encoding="utf-8")
    return store.md5_file(f)


def test_c999_1_put_after_replace(tmp_path):
    paths = _paths(tmp_path)
    old = Index(paths)
    stale_db = old.db
    new = _replace_index(paths)
    try:
        old.put("01AAA", "m1", _header("01AAA"), "hello world")
        assert old.db is not stale_db
        with pytest.raises(sqlite3.ProgrammingError):
            stale_db.execute("SELECT 1")
        ro = _ro(paths)
        try:
            assert ro.execute("SELECT md5 FROM sessions WHERE ulid='01AAA'").fetchone() == ("m1",)
            assert ro.execute("SELECT ulid FROM fts WHERE fts MATCH 'hello'").fetchone() == ("01AAA",)
        finally:
            ro.close()
    finally:
        old.db.close()
        new.db.close()


def test_c999_2_drop_and_missing_after_replace(tmp_path):
    paths = _paths(tmp_path)

    # drop after replace
    old = Index(paths)
    new = _replace_index(paths)
    try:
        new.put("01AAA", "m1", _header("01AAA"), "alpha")
        old.drop("01AAA")
        ro = _ro(paths)
        try:
            assert ro.execute("SELECT 1 FROM sessions WHERE ulid='01AAA'").fetchone() is None
        finally:
            ro.close()
    finally:
        old.db.close()
        new.db.close()

    # add_missing with a generator after replace
    old = Index(paths)
    new = _replace_index(paths)
    try:
        old.add_missing(u for u in ("01BBB", "01CCC"))
        ro = _ro(paths)
        try:
            rows = [r[0] for r in ro.execute("SELECT ulid FROM cloud_missing ORDER BY ulid")]
            assert rows == ["01BBB", "01CCC"]
        finally:
            ro.close()
    finally:
        old.db.close()
        new.db.close()

    # unmark_missing with a generator after replace
    old = Index(paths)
    new = _replace_index(paths)
    try:
        new.add_missing(("01BBB", "01CCC"))
        old.unmark_missing(u for u in ("01BBB",))
        ro = _ro(paths)
        try:
            rows = [r[0] for r in ro.execute("SELECT ulid FROM cloud_missing ORDER BY ulid")]
            assert rows == ["01CCC"]
        finally:
            ro.close()
    finally:
        old.db.close()
        new.db.close()


def test_c999_3_record_pushed_retries_and_updates_new_file(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    idx = Index(paths)
    ulid = "01DDD"
    expect = "oldmd5"
    idx.put(ulid, expect, _header(ulid), "old")
    idx.db.close()

    new_md5 = _write_mirror(paths, ulid, "new body")
    real_md5_file = store.md5_file
    calls = 0

    def fake_md5_file(p):
        nonlocal calls
        calls += 1
        if calls == 1:
            new_idx = _replace_index(paths)
            try:
                new_idx.put(ulid, expect, _header(ulid), "old")
            finally:
                new_idx.db.close()
        return real_md5_file(p)

    monkeypatch.setattr(store, "md5_file", fake_md5_file)
    ok = record_pushed(paths, ulid, expect, new_md5, _header(ulid), "new body")
    assert ok is True
    assert calls == 2
    ro = _ro(paths)
    try:
        assert ro.execute("SELECT md5 FROM sessions WHERE ulid=?", (ulid,)).fetchone() == (new_md5,)
    finally:
        ro.close()


def test_c999_4_record_pushed_returns_false_when_new_file_already_updated(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    idx = Index(paths)
    ulid = "01EEE"
    expect = "oldmd5"
    idx.put(ulid, expect, _header(ulid), "old")
    idx.db.close()

    new_md5 = _write_mirror(paths, ulid, "new body")
    real_md5_file = store.md5_file
    calls = 0

    def fake_md5_file(p):
        nonlocal calls
        calls += 1
        if calls == 1:
            new_idx = _replace_index(paths)
            try:
                new_idx.put(ulid, new_md5, _header(ulid), "already there")
            finally:
                new_idx.db.close()
        return real_md5_file(p)

    monkeypatch.setattr(store, "md5_file", fake_md5_file)
    ok = record_pushed(paths, ulid, expect, new_md5, _header(ulid), "new body")
    assert ok is False
    ro = _ro(paths)
    try:
        row = ro.execute("SELECT md5, body FROM sessions WHERE ulid=?", (ulid,)).fetchone()
        assert row[0] == new_md5 and "already there" in row[1]
    finally:
        ro.close()


def test_c999_5_put_and_record_pushed_stop_after_two_replacements(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    old = Index(paths)
    tx_calls = 0
    orig_tx = old._tx

    def counted_tx():
        nonlocal tx_calls
        tx_calls += 1
        new_idx = _replace_index(paths)
        new_idx.db.close()
        return orig_tx()

    monkeypatch.setattr(old, "_tx", counted_tx)
    with pytest.raises(sqlite3.OperationalError):
        old.put("01FFF", "m1", _header("01FFF"), "body")
    assert tx_calls == 2
    old.db.close()

    # record_pushed: replaced on both attempts -> False, one warning, 2 attempts
    idx = Index(paths)
    ulid = "01GGG"
    expect = "oldmd5"
    idx.put(ulid, expect, _header(ulid), "old")
    idx.db.close()

    new_md5 = _write_mirror(paths, ulid, "new body")
    real_md5_file = store.md5_file
    rp_calls = 0
    warnings = []
    monkeypatch.setattr(store, "warn", lambda msg: warnings.append(msg))

    def always_replace_md5(p):
        nonlocal rp_calls
        rp_calls += 1
        new_idx = _replace_index(paths)
        try:
            new_idx.put(ulid, expect, _header(ulid), "old")
        finally:
            new_idx.db.close()
        return real_md5_file(p)

    monkeypatch.setattr(store, "md5_file", always_replace_md5)
    assert record_pushed(paths, ulid, expect, new_md5, _header(ulid), "new body") is False
    assert rp_calls == 2
    assert len(warnings) == 1


def test_c999_6_record_pushed_missing_on_second_attempt(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    idx = Index(paths)
    ulid = "01HHH"
    expect = "oldmd5"
    idx.put(ulid, expect, _header(ulid), "old")
    idx.db.close()

    new_md5 = _write_mirror(paths, ulid, "new body")
    real_md5_file = store.md5_file

    def delete_index_md5(p):
        db_path = paths.cache / "index.sqlite"
        for suffix in ("", "-wal", "-shm"):
            db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
        return real_md5_file(p)

    monkeypatch.setattr(store, "md5_file", delete_index_md5)
    assert record_pushed(paths, ulid, expect, new_md5, _header(ulid), "new body") is False
    assert not (paths.cache / "index.sqlite").exists()


def test_c999_7_record_pushed_deadline_exceeded_between_attempts(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    idx = Index(paths)
    ulid = "01III"
    expect = "oldmd5"
    idx.put(ulid, expect, _header(ulid), "old")
    idx.db.close()

    new_md5 = _write_mirror(paths, ulid, "new body")
    real_md5_file = store.md5_file

    class FakeDrive:
        deadline = None
        expired = False

        def check_deadline(self, stage: str) -> None:
            if self.expired:
                raise DeadlineExceeded(stage)

    drive = FakeDrive()
    real_record_once = store._record_once
    attempts = []

    def replace_on_first(p):
        if not attempts:
            new_idx = _replace_index(paths)
            try:
                new_idx.put(ulid, expect, _header(ulid), "old")
            finally:
                new_idx.db.close()
        return real_md5_file(p)

    def wrapped_record_once(*args, **kwargs):
        res = real_record_once(*args, **kwargs)
        attempts.append(res)
        if len(attempts) == 1:
            assert res is None
            drive.expired = True
        return res

    monkeypatch.setattr(store, "md5_file", replace_on_first)
    monkeypatch.setattr(store, "_record_once", wrapped_record_once)
    with pytest.raises(DeadlineExceeded):
        record_pushed(paths, ulid, expect, new_md5, _header(ulid), "new body", drive=drive)
    assert attempts == [None]


def test_c999_8_no_replace_single_tx_and_no_flock(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    idx = Index(paths)
    flocks = []
    monkeypatch.setattr(fcntl, "flock", lambda *a, **kw: flocks.append(a))

    tx_calls = 0
    orig_tx = idx._tx

    def counted_tx():
        nonlocal tx_calls
        tx_calls += 1
        return orig_tx()

    monkeypatch.setattr(idx, "_tx", counted_tx)
    idx.put("01JJJ", "m1", _header("01JJJ"), "body")
    assert tx_calls == 1
    assert flocks == []
    idx.db.close()

    ulid = "01JJJ"
    new_md5 = _write_mirror(paths, ulid, "body2")
    assert record_pushed(paths, ulid, "m1", new_md5, _header(ulid), "body2") is True
    assert flocks == []


def test_c999_9_rebuild_does_not_reopen(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    ulid = "01KKK"
    d = paths.mirror / ulid
    d.mkdir(parents=True, exist_ok=True)
    (d / "session.md").write_text(
        "---\nid: 01KKK\nagent: test\nsource_id: 01KKK\ncreated: '2026-01-01T00:00:00Z'\n---\nhello\n",
        encoding="utf-8",
    )
    orig_init = Index.__init__
    init_calls = 0

    def counted_init(self, p):
        nonlocal init_calls
        init_calls += 1
        if init_calls > 1:
            raise RuntimeError("nested Index.__init__ during rebuild")
        return orig_init(self, p)

    orig_index_file = store.index_file

    def index_file_and_unlink(idx, md):
        db_path = paths.cache / "index.sqlite"
        for suffix in ("", "-wal", "-shm"):
            db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
        return orig_index_file(idx, md)

    monkeypatch.setattr(Index, "__init__", counted_init)
    monkeypatch.setattr(store, "index_file", index_file_and_unlink)
    idx = Index(paths)
    try:
        assert init_calls == 1
        assert idx.md5(ulid) is not None
    finally:
        idx.db.close()


def test_c999_10_record_pushed_records_file_id_before_connect(tmp_path, monkeypatch):
    paths = _paths(tmp_path)
    idx = Index(paths)
    ulid = "01LLL"
    expect = "oldmd5"
    idx.put(ulid, expect, _header(ulid), "old")

    new_md5 = _write_mirror(paths, ulid, "new body")
    real_connect = sqlite3.connect
    calls = 0

    def replace_before_connect(database, *args, **kwargs):
        nonlocal calls
        if "mode=rw" in str(database):
            calls += 1
            if calls == 1:
                new_idx = _replace_index(paths)
                try:
                    new_idx.put(ulid, expect, _header(ulid), "old")
                finally:
                    new_idx.db.close()
        return real_connect(database, *args, **kwargs)

    try:
        monkeypatch.setattr(store.sqlite3, "connect", replace_before_connect)
        assert record_pushed(paths, ulid, expect, new_md5, _header(ulid), "new body") is False
        assert calls == 2
        ro = _ro(paths)
        try:
            assert ro.execute("SELECT md5 FROM sessions WHERE ulid=?", (ulid,)).fetchone() == (new_md5,)
        finally:
            ro.close()
    finally:
        idx.db.close()
