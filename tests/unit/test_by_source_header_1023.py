import _guard

import json
import sqlite3

import pytest

from agora import store


def _ulid(n: int) -> str:
    return f"01KTEST{n:019d}"


def _hdr(agent=None, session_id=None, *, include_source=True, include_agora=True, old_shape=False):
    if old_shape:
        doc = {"id": "agora:old", "title": "t"}
        if include_source:
            src = {}
            if agent is not None:
                src["agent"] = agent
            if session_id is not None:
                src["session_id"] = session_id
            doc["source"] = src
        return doc
    doc = {"title": "t"}
    if include_agora:
        agora = {}
        if include_source:
            src = {}
            if agent is not None:
                src["agent"] = agent
            if session_id is not None:
                src["session_id"] = session_id
            agora["source"] = src
        doc["agora"] = agora
    return doc


def _paths() -> store.Paths:
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    paths.cache.mkdir(parents=True, exist_ok=True)
    paths.config.mkdir(parents=True, exist_ok=True)
    return paths


def _sql_by_source(db: sqlite3.Connection, agent, source_id) -> list[str]:
    rows = db.execute(
        "SELECT ulid FROM sessions WHERE agent=? AND source_id=? "
        "AND ulid NOT IN (SELECT ulid FROM cloud_missing) ORDER BY ulid DESC",
        (agent, source_id),
    )
    return [r[0] for r in rows]


@pytest.mark.parametrize("call", ["by_source", "sources"])
def test_t12_reads_only_ulid_and_header(call):
    paths = _paths()
    idx = store.Index(paths)
    try:
        idx.put(_ulid(1), "m1", _hdr("claude", "s1"), "body1")
        idx.put(_ulid(2), "m2", _hdr("codex", "s2"), "body2")
    finally:
        idx.db.close()

    read_cols: set[str] = set()

    def authorizer(action, arg1, arg2, dbname, source):
        if action == sqlite3.SQLITE_READ and arg1 == "sessions" and arg2 is not None:
            read_cols.add(arg2)
        return sqlite3.SQLITE_OK

    idx = store.Index(paths)
    try:
        idx.db.set_authorizer(authorizer)
        if call == "by_source":
            assert idx.by_source("claude", "s1") == [_ulid(1)]
        else:
            assert idx.sources() == {("claude", "s1"): [_ulid(1)], ("codex", "s2"): [_ulid(2)]}
    finally:
        idx.db.set_authorizer(None)
        idx.db.close()

    assert read_cols == {"ulid", "header"}


def test_t13_values_sorting_and_legacy_shapes():
    paths = _paths()
    idx = store.Index(paths)
    try:
        # Normal rows via put (increasing ULID)
        idx.put(_ulid(1), "m1", _hdr("claude", "s1"), "b1")
        idx.put(_ulid(2), "m2", _hdr("claude", "s1"), "b2")
        idx.put(_ulid(3), "m3", _hdr("claude", ""), "b3")
        idx.put(_ulid(4), "m4", _hdr("claude", None), "b4")
        idx.put(_ulid(5), "m5", _hdr(include_source=False), "b5")
        idx.put(_ulid(6), "m6", _hdr("codex", 42), "b6")
        idx.put(_ulid(7), "m7", _hdr("codex", "s1"), "b7")
        idx.put(_ulid(8), "m8", _hdr("claude", "missing"), "b8")
        idx.db.execute("INSERT INTO cloud_missing (ulid) VALUES (?)", (_ulid(8),))

        # Unsupported types: must not appear in any group or match coerced strings
        idx.put(_ulid(9), "m9", _hdr("t", True), "b9")
        idx.put(_ulid(10), "m10", _hdr("t", 1.5), "b10")
        idx.put(_ulid(11), "m11", _hdr("t", float("nan")), "b11")

        # Hand-inserted historical rows: old-shape with matching cols & old-shape with NULL cols
        idx.db.execute(
            "INSERT INTO sessions (ulid, md5, header, body, agent, source_id, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_ulid(12), "m12", json.dumps(_hdr("old", "k1", old_shape=True)), "b12", "old", "k1", ""),
        )
        idx.db.execute(
            "INSERT INTO sessions (ulid, md5, header, body, agent, source_id, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_ulid(13), "m13", json.dumps(_hdr("oldnull", "k2", old_shape=True)), "b13", None, None, ""),
        )

        # Baseline SQL checks for supported rows (excluding intentional diffs 9,10,11,13)
        for agent, sid in [("claude", "s1"), ("claude", ""), ("codex", "42"), ("codex", "s1"), ("claude", "missing"), ("old", "k1")]:
            assert idx.by_source(agent, sid) == _sql_by_source(idx.db, agent, sid)

        expected_groups = {
            ("claude", "s1"): [_ulid(2), _ulid(1)],
            ("claude", ""): [_ulid(3)],
            ("codex", "42"): [_ulid(6)],
            ("codex", "s1"): [_ulid(7)],
            ("old", "k1"): [_ulid(12)],
            ("oldnull", "k2"): [_ulid(13)],
        }
        assert idx.sources() == expected_groups

        assert idx.by_source("claude", "s1") == [_ulid(2), _ulid(1)]
        assert idx.by_source("claude", "") == [_ulid(3)]
        assert idx.by_source("codex", "42") == [_ulid(6)]
        assert idx.by_source("old", "k1") == [_ulid(12)]
        assert idx.by_source("oldnull", "k2") == [_ulid(13)]
        assert idx.by_source(None, "s1") == []
        assert idx.by_source("claude", None) == []

        for bad in ("True", "1", "nan", "1.5"):
            assert idx.by_source("t", bad) == []
    finally:
        idx.db.close()


def test_t14_existing_db_unchanged_and_not_rebuilt(tmp_path, monkeypatch):
    # Create existing DB without using Index
    paths = _paths()
    db_path = paths.cache / "index.sqlite"
    con = sqlite3.connect(db_path)
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS sessions (
        ulid TEXT PRIMARY KEY, md5 TEXT, header TEXT, body TEXT,
        agent TEXT, source_id TEXT, created TEXT)""")
    con.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
        ulid UNINDEXED, text, tokenize='trigram')""")
    con.execute("CREATE TABLE IF NOT EXISTS cloud_missing (ulid TEXT PRIMARY KEY)")
    con.execute(
        "INSERT INTO sessions (ulid, md5, header, body, agent, source_id, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (_ulid(1), "m1", json.dumps(_hdr("claude", "s1")), "body", "claude", "s1", ""),
    )
    con.execute("PRAGMA user_version = 2")
    con.commit()

    before_master = con.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
    before_ver = con.execute("PRAGMA user_version").fetchone()[0]
    before_rows = con.execute("SELECT * FROM sessions ORDER BY ulid").fetchall()
    con.close()

    rebuilt = False

    def fail_rebuild(self, *a, **kw):
        nonlocal rebuilt
        rebuilt = True
        raise AssertionError("rebuild_from_mirror must not be called")

    with monkeypatch.context() as m:
        m.setattr(store.Index, "rebuild_from_mirror", fail_rebuild)
        idx = store.Index(paths)
    try:
        old_by_source = idx.by_source("claude", "s1")
        old_sources = idx.sources()
        assert old_by_source == [_ulid(1)]
        assert old_sources == {("claude", "s1"): [_ulid(1)]}
        after_master = idx.db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall()
        after_ver = idx.db.execute("PRAGMA user_version").fetchone()[0]
        after_rows = idx.db.execute("SELECT * FROM sessions ORDER BY ulid").fetchall()
    finally:
        idx.db.close()

    assert not rebuilt
    assert after_master == before_master
    assert after_ver == before_ver
    assert after_rows == before_rows

    fresh_root = tmp_path / "fresh"
    fresh_paths = store.Paths(
        config=fresh_root / "config",
        cache=fresh_root / "cache",
        state=fresh_root / "state",
    )
    fresh = store.Index(fresh_paths)
    try:
        fresh.put(_ulid(1), "m1", _hdr("claude", "s1"), "body")
        assert fresh.by_source("claude", "s1") == old_by_source
        assert fresh.sources() == old_sources
    finally:
        fresh.db.close()


@pytest.mark.parametrize(
    "name,raw_header,sql_expr",
    [
        ("null", None, None),
        ("bad_json", b"{not json", None),
        ("top_not_obj", b"[1, 2, 3]", None),
        ("utf16_diff_source", json.dumps(_hdr("wrong", "other")).encode("utf-16"), None),
        ("text_non_utf8", None, "CAST(x'ff7b7d' AS TEXT)"),
        ("agora_not_obj", json.dumps({"agora": "oops"}).encode("utf-8"), None),
        ("source_not_obj", json.dumps({"agora": {"source": []}}).encode("utf-8"), None),
        ("huge_int", (b'{"agora":{"source":{"agent":"a","session_id":' + b"1" * 5000 + b"}}}"), None),
    ],
)
def test_t15_unreadable_header_falls_back_to_columns(name, raw_header, sql_expr):
    paths = _paths()
    idx = store.Index(paths)
    try:
        idx.put(_ulid(1), "m1", _hdr("good", "g1"), "b1")
        if sql_expr is not None:
            idx.db.execute(
                f"INSERT INTO sessions (ulid, md5, header, body, agent, source_id, created) "
                f"VALUES (?, ?, {sql_expr}, ?, ?, ?, ?)",
                (_ulid(2), "m2", "b2", "fb", name, ""),
            )
        else:
            idx.db.execute(
                "INSERT INTO sessions (ulid, md5, header, body, agent, source_id, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_ulid(2), "m2", raw_header, "b2", "fb", name, ""),
            )
        assert idx.by_source("fb", name) == [_ulid(2)]
        assert idx.by_source("good", "g1") == [_ulid(1)]
        assert idx.sources()[("fb", name)] == [_ulid(2)]

        # In cloud_missing -> excluded even with fallback
        idx.db.execute("INSERT INTO cloud_missing (ulid) VALUES (?)", (_ulid(2),))
        assert idx.by_source("fb", name) == []
        assert ("fb", name) not in idx.sources()
    finally:
        idx.db.close()


def test_t15_fallback_query_only_for_broken_row():
    paths = _paths()
    idx = store.Index(paths)
    try:
        idx.put(_ulid(1), "m1", _hdr("claude", "s1"), "b1")
        idx.put(_ulid(2), "m2", _hdr("claude", "s2"), "b2")
        idx.db.execute(
            "INSERT INTO sessions (ulid, md5, header, body, agent, source_id, created) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_ulid(3), "m3", b"{broken", "b3", "fb", "s3", ""),
        )
        traces: list[str] = []
        idx.db.set_trace_callback(traces.append)
        assert idx.sources() == {
            ("claude", "s1"): [_ulid(1)],
            ("claude", "s2"): [_ulid(2)],
            ("fb", "s3"): [_ulid(3)],
        }
        idx.db.set_trace_callback(None)
        fallback = [t for t in traces if "SELECT agent, source_id FROM sessions WHERE ulid=" in t]
        assert len(fallback) == 1
        assert _ulid(3) in fallback[0]
        assert _ulid(1) not in fallback[0]
        assert _ulid(2) not in fallback[0]
    finally:
        idx.db.close()
