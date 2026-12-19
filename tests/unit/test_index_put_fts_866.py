"""#866: Index.put skips the O(N) `DELETE FROM fts` for a ulid that has no row yet.

Results must equal the old always-delete behaviour: add, replace, drop, drop of a missing ulid.
"""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

from agora import store

U1 = "01JABCDEFGHJKMNPQRSTVWXY01"
U2 = "01JABCDEFGHJKMNPQRSTVWXY02"


def idx():
    return store.Index(store.Paths.from_env())


def put(i, ulid, word, md5="m"):
    i.put(ulid, md5, {"title": f"t {word}", "agora": {"source": {}}}, f"body {word}")


def fts_rows(i, ulid):
    return i.db.execute("SELECT count(*) FROM fts WHERE ulid=?", (ulid,)).fetchone()[0]


def hits(i, word):
    return sorted(r[0] for r in i.db.execute("SELECT ulid FROM fts WHERE fts MATCH ?", (word,)))


def test_add_new_session():
    i = idx()
    put(i, U1, "alpha")
    assert fts_rows(i, U1) == 1
    assert hits(i, "alpha") == [U1]
    assert i.md5(U1) == "m"


def test_replace_leaves_one_fts_row_with_new_text_only():
    i = idx()
    put(i, U1, "alpha", "m1")
    put(i, U1, "bravo", "m2")
    assert fts_rows(i, U1) == 1
    assert hits(i, "bravo") == [U1]
    assert hits(i, "alpha") == []
    assert i.md5(U1) == "m2"


def test_many_puts_same_ulid_keep_one_row():
    i = idx()
    for n in range(5):
        put(i, U1, f"word{n}")
    assert fts_rows(i, U1) == 1
    assert i.db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 1
    assert hits(i, "word4") == [U1] and hits(i, "word0") == []


def test_other_sessions_untouched_by_put_and_drop():
    i = idx()
    put(i, U1, "alpha")
    put(i, U2, "alpha")
    put(i, U1, "bravo")
    i.drop(U1)
    assert hits(i, "alpha") == [U2]
    assert fts_rows(i, U1) == 0 and fts_rows(i, U2) == 1


def test_drop_removes_everything_and_missing_drop_is_quiet():
    i = idx()
    put(i, U1, "alpha")
    i.add_missing([U1])
    i.drop(U1)
    assert fts_rows(i, U1) == 0
    assert i.md5(U1) is None
    assert i.db.execute("SELECT count(*) FROM cloud_missing").fetchone()[0] == 0
    i.drop(U2)  # never existed: no error
    assert fts_rows(i, U2) == 0


def test_put_new_session_still_clears_its_cloud_missing_marker():
    i = idx()
    i.add_missing([U1])
    put(i, U1, "alpha")
    assert i.db.execute("SELECT count(*) FROM cloud_missing WHERE ulid=?", (U1,)).fetchone()[0] == 0
    assert fts_rows(i, U1) == 1
