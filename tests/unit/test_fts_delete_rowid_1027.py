import _guard  # noqa: F401

import json

from agora import store

U1 = "01JABCDEFGHJKMNPQRSTVWXY01"
U2 = "01JABCDEFGHJKMNPQRSTVWXY02"
U3 = "01JABCDEFGHJKMNPQRSTVWXY03"
U4 = "01JABCDEFGHJKMNPQRSTVWXY04"


def _idx():
    return store.Index(store.Paths.from_env())


def _header(word):
    return {"title": f"t {word}", "agora": {"source": {}}}


def _put(i, ulid, word, md5="m"):
    i.put(ulid, md5, _header(word), f"body {word}")


def _old_write(db, ulid, word, md5="m"):
    """Old-style write (80f192f3): delete fts by ulid only if sessions had the row, insert without explicit rowid."""
    header = _header(word)
    text = store.normalize("\n".join([header["title"], "", "", "", f"body {word}"]))
    db.execute("BEGIN IMMEDIATE")
    try:
        has_row = db.execute("SELECT 1 FROM sessions WHERE ulid=?", (ulid,)).fetchone() is not None
        db.execute("DELETE FROM sessions WHERE ulid=?", (ulid,))
        if has_row:
            db.execute("DELETE FROM fts WHERE ulid=?", (ulid,))
        db.execute("DELETE FROM cloud_missing WHERE ulid=?", (ulid,))
        db.execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?)",
            (ulid, md5, json.dumps(header), text, None, None, ""),
        )
        db.execute("INSERT INTO fts VALUES (?,?)", (ulid, text))
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise


def _trace(db, fn):
    sqls = []
    db.set_trace_callback(sqls.append)
    try:
        fn()
    finally:
        db.set_trace_callback(None)
    return sqls


def _fts_rows(db, ulid):
    return db.execute("SELECT rowid, text FROM fts WHERE ulid=?", (ulid,)).fetchall()


def _has_ulid_scan(sqls):
    return any("FROM fts WHERE ulid" in s for s in sqls)


def _has_any_fts_delete(sqls):
    return any("DELETE FROM fts" in s for s in sqls)


def test_c_1027_1_t1_put_updates_old_row_without_ulid_scan():
    i = _idx()
    _old_write(i.db, U1, "alpha", "m1")
    _old_write(i.db, U2, "keep", "m2")

    sqls = _trace(i.db, lambda: _put(i, U1, "bravo", "m3"))

    assert not _has_ulid_scan(sqls), sqls
    rows = _fts_rows(i.db, U1)
    assert len(rows) == 1
    assert "bravo" in rows[0][1] and "alpha" not in rows[0][1]
    assert len(_fts_rows(i.db, U2)) == 1


def test_c_1027_2_t2_drop_old_row_without_ulid_scan():
    i = _idx()
    _old_write(i.db, U1, "alpha", "m1")
    _old_write(i.db, U2, "keep", "m2")

    sqls = _trace(i.db, lambda: i.drop(U1))

    assert not _has_ulid_scan(sqls), sqls
    assert _fts_rows(i.db, U1) == []
    assert i.db.execute("SELECT count(*) FROM sessions WHERE ulid=?", (U1,)).fetchone()[0] == 0
    assert len(_fts_rows(i.db, U2)) == 1


def test_c_1027_3_t3_missing_session_never_deletes_fts():
    i = _idx()
    _old_write(i.db, U1, "alpha")

    put_sqls = _trace(i.db, lambda: _put(i, U2, "bravo"))
    drop_sqls = _trace(i.db, lambda: i.drop(U3))

    assert not _has_any_fts_delete(put_sqls), put_sqls
    assert not _has_any_fts_delete(drop_sqls), drop_sqls


def test_c_1027_4_t4_mismatched_and_missing_rowid_preserve_other_row():
    i = _idx()
    _old_write(i.db, U1, "alpha")
    _old_write(i.db, U2, "beta")
    r1 = i.db.execute("SELECT rowid FROM sessions WHERE ulid=?", (U1,)).fetchone()[0]
    r2 = i.db.execute("SELECT rowid FROM sessions WHERE ulid=?", (U2,)).fetchone()[0]

    # Swap fts rowids via a temp rowid so U1's sessions.rowid points to U2 in fts.
    i.db.execute("UPDATE sessions SET rowid=999 WHERE ulid=?", (U1,))
    i.db.execute("UPDATE sessions SET rowid=? WHERE ulid=?", (r1, U2))
    i.db.execute("UPDATE sessions SET rowid=? WHERE ulid=?", (r2, U1))
    i.db.commit()

    # Update U1 (its sessions.rowid currently holds U2 in fts)
    _put(i, U1, "alpha_new")
    u1_rows = _fts_rows(i.db, U1)
    u2_rows = _fts_rows(i.db, U2)
    assert len(u1_rows) == 1 and "alpha_new" in u1_rows[0][1]
    assert len(u2_rows) == 1 and "beta" in u2_rows[0][1]

    # Point U1's sessions.rowid to a rowid that does not exist in fts, then drop U1.
    i.db.execute("UPDATE sessions SET rowid=5000 WHERE ulid=?", (U1,))
    i.db.commit()
    i.drop(U1)
    assert _fts_rows(i.db, U1) == []
    assert len(_fts_rows(i.db, U2)) == 1 and "beta" in _fts_rows(i.db, U2)[0][1]


def test_c_1027_5_t5a_new_write_aligns_rowid_even_after_high_fts_rowid():
    i = _idx()
    i.db.execute("INSERT INTO fts(rowid, ulid, text) VALUES (100, ?, 'high')", (U4,))
    i.db.commit()

    _put(i, U1, "alpha")
    s_rowid = i.db.execute("SELECT rowid FROM sessions WHERE ulid=?", (U1,)).fetchone()[0]
    f_rowid = i.db.execute("SELECT rowid FROM fts WHERE ulid=?", (U1,)).fetchone()[0]
    assert s_rowid == f_rowid == 1


def test_c_1027_5_t5b_occupied_target_rowid_falls_back_without_overwriting():
    i = _idx()
    # Occupy rowid 1 in fts only; sessions is empty so next sessions rowid is 1.
    i.db.execute("INSERT INTO fts(rowid, ulid, text) VALUES (1, ?, 'occupier')", (U2,))
    i.db.commit()

    _put(i, U1, "alpha")
    assert i.db.execute("SELECT text FROM fts WHERE rowid=1").fetchone() == ("occupier",)
    u1_rows = _fts_rows(i.db, U1)
    assert len(u1_rows) == 1 and "alpha" in u1_rows[0][1]
    assert u1_rows[0][0] != 1


def test_c_1027_6_t6_interleaved_old_and_new_writes_stay_consistent():
    i = _idx()
    _old_write(i.db, U1, "init1")
    _old_write(i.db, U2, "init2")
    # Introduce an initial mismatch on U1.
    i.db.execute("UPDATE sessions SET rowid=50 WHERE ulid=?", (U1,))
    i.db.commit()

    seq = [
        ("new", U1, "u1_v2"),
        ("old", U3, "u3_v1"),
        ("new", U2, "u2_v2"),
        ("drop", U3, None),
        ("old", U1, "u1_v3"),
        ("new", U3, "u3_v2"),
        ("drop", U2, None),
        ("new", U2, "u2_v3"),
        ("new", U1, "u1_v4"),
    ]
    for op, ulid, word in seq:
        if op == "new":
            _put(i, ulid, word)
        elif op == "old":
            _old_write(i.db, ulid, word)
        else:
            i.drop(ulid)
        sessions = dict(i.db.execute("SELECT ulid, body FROM sessions").fetchall())
        fts_all = i.db.execute("SELECT ulid, text FROM fts").fetchall()
        assert len(fts_all) == len(sessions), (op, ulid, fts_all, sessions)
        for s_ulid, text in sessions.items():
            rows = _fts_rows(i.db, s_ulid)
            assert len(rows) == 1, (op, ulid, s_ulid, rows)
            assert rows[0][1] == text


def test_c_1027_7_t7_existing_db_keeps_schema_and_version_without_rebuild(monkeypatch):
    p = store.Paths.from_env()
    i = store.Index(p)
    _old_write(i.db, U1, "alpha")
    i.db.execute("PRAGMA user_version = 2")
    i.db.commit()
    expected_tables = {
        "cloud_missing",
        "fts",
        "fts_config",
        "fts_content",
        "fts_data",
        "fts_docsize",
        "fts_idx",
        "sessions",
    }
    schema_before = i.db.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
    ).fetchall()
    tables_before = {
        row[0] for row in i.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert tables_before == expected_tables
    i.db.close()

    def no_rebuild(*a, **kw):
        raise AssertionError("rebuild_from_mirror must not be called")

    monkeypatch.setattr(store.Index, "rebuild_from_mirror", no_rebuild)

    i2 = store.Index(p)
    _put(i2, U1, "bravo")
    schema_after = i2.db.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
    ).fetchall()
    version_after = i2.db.execute("PRAGMA user_version").fetchone()[0]
    i2.db.close()

    assert schema_after == schema_before
    assert version_after == 2
