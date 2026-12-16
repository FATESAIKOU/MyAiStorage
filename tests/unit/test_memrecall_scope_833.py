"""#833: `memrecall index` takes a read-only scope (contracts C-1..C-19 of
docs/design-notes/833-memrecall-index-scope.md; each test name carries its contract number).

The fixture graph: A (no tag) <- P1 (role R) <- P2 (role R) <- F (no tag, a fork); O1 <- O2 (role Q);
X (no tag, unrelated, private). `ROLE_RULE` is the one switch for J-2, so the cases that depend on it
run with both values.
"""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import hashlib
import json
import sqlite3
import sys

import pytest

from memrecall import cli, graph, indexer, retrieve, scope as scope_mod, store
from memrecall.agora_cli import AgoraCli
from memrecall.scope import Scope
from _memrecall_world import world  # noqa: F401


def U(n: int) -> str:
    return f"01JB{n:022d}"


A, P1, P2, F, O1, O2, X, P3, Z0, B = U(1), U(2), U(3), U(4), U(5), U(6), U(7), U(8), U(90), U(9)
R, Q = "mas-pm-w1", "other-pm-w2"
RT, QT = (f"role:{R}",), (f"role:{Q}",)
NAMES = {A: "A", P1: "P1", P2: "P2", F: "F", O1: "O1", O2: "O2", X: "X", P3: "P3", B: "B"}
RULES = ["full", "ancestors"]
# who the scope `--role R` covers in the fixture graph, per rule (A is the untagged ancestor of P1)
M_OF = {"full": {A, P1, P2, F}, "ancestors": {A, P1, P2}}
OUTSIDE = (O1, O2, X)


# a three-letter fragment that is in one node's text and nowhere else (FTS5 keeps trigrams, not only words)
TRI = {A: "qja", P1: "qjb", P2: "qjc", F: "qjd", O1: "qje", O2: "qjf", X: "qjg", P3: "qjh", B: "qji"}


def body(ulid: str) -> str:
    return f"body of {NAMES.get(ulid, ulid)} zq{ulid[-3:]}marker {TRI.get(ulid, '')}\n"


def marker(ulid: str) -> str:
    return f"zq{ulid[-3:]}marker"


def build(w, *, p2_tags=RT, p1_tags=RT, with_p3=False):
    """The shared fixture graph in the fake agora's listing."""
    w.put(A, body(A), tags=(), parents=(Z0,), created_at="2026-01-01T00:00:01Z")      # Z0 is not in the listing
    w.put(P1, body(P1), tags=p1_tags, parents=(A,), created_at="2026-01-01T00:00:02Z")
    w.put(P2, body(P2), tags=p2_tags, parents=(P1,), created_at="2026-01-01T00:00:03Z")
    w.put(F, body(F), tags=(), parents=(P2,), created_at="2026-01-01T00:00:04Z")
    w.put(O1, body(O1), tags=QT, created_at="2026-01-01T00:00:05Z")
    w.put(O2, body(O2), tags=QT, parents=(O1,), created_at="2026-01-01T00:00:06Z")
    w.put(X, "private diary entry " + marker(X) + " " + TRI[X] + "\n", tags=(), created_at="2026-01-01T00:00:07Z")
    if with_p3:                                                       # R's seat forked from Q's O1
        w.put(P3, body(P3), tags=RT, parents=(O1,), created_at="2026-01-01T00:00:08Z")


class Ix:
    """The command line over the fake agora, on the world's state directory."""

    def __init__(self, w, capsys):
        self.w, self.capsys = w, capsys

    def run(self, *args):
        self.capsys.readouterr()
        code = cli.main(list(args))
        out, err = self.capsys.readouterr()
        return code, out, err

    def shown(self, since: int = 0) -> list[str]:
        return [c[2].removeprefix("agora:") for c in self.w.calls()[since:] if c[:2] == ["show", "session"]]

    def ncalls(self) -> int:
        return len(self.w.calls())

    def db(self, state=None):
        return sqlite3.connect(f"file:{(state or self.w.state) / store.DB_NAME}?mode=ro", uri=True)

    def q(self, sql, *args, state=None):
        con = self.db(state)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def meta(self, key, state=None):
        rows = self.q("SELECT value FROM meta WHERE key=?", key, state=state)
        return rows[0][0] if rows else None

    def node_ulids(self):
        return {r[0] for r in self.q("SELECT ulid FROM nodes")}

    def path(self):
        return self.w.state / store.DB_NAME


def raw_count(ix, needle: str) -> int:
    """How often `needle` is in the index file's own bytes, plus its -wal/-shm/-journal if any."""
    base = ix.path()
    data = b"".join(p.read_bytes() for p in (base, *(base.with_name(base.name + s) for s in ("-wal", "-shm", "-journal")))
                    if p.exists())
    return data.count(needle.encode())


def fts_secure_delete(ix, state=None):
    rows = ix.q("SELECT v FROM chunks_fts_config WHERE k='secure-delete'", state=state)
    return rows[0][0] if rows else None


def sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def ix(world, monkeypatch, capsys):
    world.store.close()                                  # the CLI opens its own; start from no file at all
    (world.state / store.DB_NAME).unlink()
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    monkeypatch.setenv("MEMRECALL_AGORA_CMD", f"{sys.executable} {world.cli.cmd[1]}")
    monkeypatch.setenv("MEMRECALL_MAX_SHOW_PER_RUN", "100")
    monkeypatch.delenv("MEMRECALL_INDEX_SCOPE", raising=False)
    return Ix(world, capsys)


@pytest.fixture(params=RULES)
def rule(request, monkeypatch):
    monkeypatch.setattr(scope_mod, "ROLE_RULE", request.param)
    return request.param


# --- C-1 ----------------------------------------------------------------------------------------

def test_c1_no_scope_is_refused_and_nothing_happens(world, ix):
    build(world)
    code, out, err = ix.run("index")
    assert code == 2 and out == "" and "--role" in err and "--all" in err
    assert err.startswith("memrecall: index needs a scope: ")      # design 2.1: no `error:` prefix
    assert world.calls() == []                                    # agora was never asked
    assert not ix.path().exists() and not (world.state / store.LOCK_NAME).exists()
    code, _out, err = ix.run("index", "--once")
    assert code == 2 and world.calls() == []


# --- C-2 ----------------------------------------------------------------------------------------

BAD_ARGS = [
    ["--all", "--role", R],
    ["--all", "--only", P1],
    ["--role", "a b"],
    ["--role", ""],
    ["--only", "notaulid"],
]
BAD_ENV = ["all,role:" + R, "x:y", f"role:{R},", "ALL", f"ulid:agora:{P1}", "Role:" + R, "role:", "role:a b"]


@pytest.mark.parametrize("args", BAD_ARGS, ids=lambda a: " ".join(a) or "none")
def test_c2_bad_arguments_do_nothing(world, ix, args):
    build(world)
    code, _out, err = ix.run("index", *args)
    assert code == 2 and err.startswith("memrecall: ")
    assert world.calls() == [] and not ix.path().exists() and not (world.state / store.LOCK_NAME).exists()


@pytest.mark.parametrize("value", BAD_ENV)
def test_c2_bad_environment_does_nothing(world, ix, monkeypatch, value):
    build(world)
    monkeypatch.setenv("MEMRECALL_INDEX_SCOPE", value)
    code, _out, err = ix.run("index")
    assert code == 2 and err.startswith("memrecall: ")
    assert world.calls() == [] and not ix.path().exists() and not (world.state / store.LOCK_NAME).exists()


def test_c2_environment_duplicates_are_folded_and_empty_means_unset(world, ix, monkeypatch, rule):
    build(world)
    monkeypatch.setenv("MEMRECALL_INDEX_SCOPE", f"role:{R}, role:{R}")
    assert ix.run("index")[0] == 0
    assert set(ix.shown()) == M_OF[rule] and ix.meta("index_scope") == f"role:{R}"
    monkeypatch.setenv("MEMRECALL_INDEX_SCOPE", "")
    assert ix.run("index")[0] == 2                                # empty = not set = no scope
    monkeypatch.setenv("MEMRECALL_INDEX_SCOPE", "all,all")
    assert ix.run("index")[0] == 0 and ix.meta("index_scope") == "all"


def test_c2_the_command_line_wins_and_the_environment_is_not_read(world, ix, monkeypatch, rule):
    build(world)
    monkeypatch.setenv("MEMRECALL_INDEX_SCOPE", "garbage")
    code, _out, _err = ix.run("index", "--role", R)
    assert code == 0 and set(ix.shown()) == M_OF[rule]


# --- C-3 ----------------------------------------------------------------------------------------

def test_c3_nothing_outside_the_scope_is_ever_shown(world, ix, rule):
    build(world)
    code, out, err = ix.run("index", "--role", R)
    assert code == 0, err
    shown = ix.shown()
    assert set(shown) == M_OF[rule] and len(shown) == len(M_OF[rule])
    assert all(ix.shown().count(u) == 0 for u in OUTSIDE)
    assert f"in_scope: {len(M_OF[rule])}" in out


# --- C-4 ----------------------------------------------------------------------------------------

def test_c4_outside_data_is_not_in_the_index(world, ix, rule):
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    for u in OUTSIDE:
        for table, col in (("nodes", "ulid"), ("chunks", "ulid"), ("chunks_fts", "ulid"),
                           ("node_roles", "ulid"), ("refs", "src"), ("edges", "src")):
            assert ix.q(f"SELECT COUNT(*) FROM {table} WHERE {col}=?", u)[0][0] == 0, (table, NAMES[u])
        assert ix.q("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", f'"{marker(u)}"')[0][0] == 0
    assert ix.q("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", '"private diary"')[0][0] == 0
    ev = {(s, d): e for s, d, e in ix.q("SELECT src, dst, evidence FROM edges WHERE kind='derive'")}
    assert ev[(A, Z0)] is None                                    # Z0 is outside: no hash of it is kept
    assert ev[(P1, A)] is not None and ev[(P2, P1)] is not None   # inside: kept
    assert all(raw_count(ix, marker(u)) == 0 for u in OUTSIDE)    # not in the file's bytes either
    assert raw_count(ix, "private diary") == 0
    assert all(raw_count(ix, marker(u)) > 0 for u in M_OF[rule])  # (the counter does see what is inside)
    assert all(raw_count(ix, TRI[u]) > 0 for u in M_OF[rule])
    assert fts_secure_delete(ix) == 1


def test_c4_a_new_scope_rebuild_leaves_no_outside_bytes(world, ix, rule):
    build(world)
    assert ix.run("index", "--all")[0] == 0
    assert all(raw_count(ix, marker(u)) > 0 for u in OUTSIDE)     # the whole index holds them
    assert ix.run("index", "--role", R)[0] == 0                   # rebuilt beside, swapped in
    assert not (world.state / store.NEW_NAME).exists()
    assert all(raw_count(ix, marker(u)) == 0 for u in OUTSIDE)
    assert all(raw_count(ix, TRI[u]) == 0 for u in OUTSIDE) and fts_secure_delete(ix) == 1


# --- C-5 ----------------------------------------------------------------------------------------

def test_c5_scoped_answers_match_the_whole_index_where_both_have_the_data(world, ix, monkeypatch, rule):
    build(world, with_p3=True)
    whole_state = world.state.parent / "whole-state"
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(whole_state))
    assert ix.run("index", "--all")[0] == 0
    whole_edges, whole_dropped = ix.q("SELECT src, dst, kind, evidence FROM edges ORDER BY kind, src, dst", state=whole_state), \
        ix.q("SELECT role, src, dst, reason FROM dropped ORDER BY role, src, dst", state=whole_state)
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    assert ix.run("index", "--role", R)[0] == 0
    members = M_OF[rule] | {P3}                                   # P3 carries R itself; O1 (Q) stays out
    assert ix.node_ulids() == members
    inside = lambda rows: sorted(r for r in rows if r[0] in members and r[1] in members)  # noqa: E731
    assert inside(ix.q("SELECT src, dst, kind, evidence FROM edges ORDER BY kind, src, dst")) == inside(whole_edges)
    assert [r for r in ix.q("SELECT role, src, dst, reason FROM dropped ORDER BY role, src, dst") if r[0] == R] \
        == [r for r in whole_dropped if r[0] == R]
    assert ix.q("SELECT evidence FROM edges WHERE src=? AND dst=?", P3, O1) == [(None,)]   # O1 is outside
    # the queries
    code, out, _err = ix.run("find", marker(P1), "--json")
    assert code == 0 and json.loads(out)["results"][0]["ulid"] == P1
    code, out, _err = ix.run("find", marker(P1), "--from", P2, "--hops", "1", "--json")
    got = {r["ulid"] for r in json.loads(out)["results"]}
    assert got == ({P1, A, F, P3} if rule == "full" else {P1, A, P3})          # E1 both ways, E2 P3 -> P2
    if rule == "full":                                            # the role tree of R is the same in both
        code, out, _err = ix.run("find", "body of", "--scope", "role", "--role", R, "--json")
        scoped_hits = {r["ulid"] for r in json.loads(out)["results"]}
        monkeypatch.setenv("MEMRECALL_STATE_DIR", str(whole_state))
        code, out, _err = ix.run("find", "body of", "--scope", "role", "--role", R, "--json")
        assert scoped_hits == {r["ulid"] for r in json.loads(out)["results"]} == members


# --- C-6 ----------------------------------------------------------------------------------------

def test_c6_the_show_budget_is_spent_inside_the_scope_only(world, ix, monkeypatch, rule):
    build(world)
    monkeypatch.setenv("MEMRECALL_MAX_SHOW_PER_RUN", "1")
    members = M_OF[rule]
    for _ in members:
        before = ix.ncalls()
        assert ix.run("index", "--role", R)[0] == 0
        new = ix.shown(before)
        assert len(new) == 1 and new[0] in members
        assert ix.node_ulids() <= members                          # no node of the outside, deferred or not
    states = {u: s for u, s in ix.q("SELECT ulid, state FROM nodes")}
    assert states == {u: "active" for u in members}


# --- C-7 ----------------------------------------------------------------------------------------

def gone_from_index(ix, ulid) -> bool:
    return (ix.q("SELECT COUNT(*) FROM nodes WHERE ulid=?", ulid)[0][0] == 0
            and ix.q("SELECT COUNT(*) FROM chunks WHERE ulid=?", ulid)[0][0] == 0
            and ix.q("SELECT COUNT(*) FROM chunks_fts WHERE ulid=?", ulid)[0][0] == 0
            and ix.q("SELECT COUNT(*) FROM node_roles WHERE ulid=?", ulid)[0][0] == 0
            and ix.q("SELECT COUNT(*) FROM refs WHERE src=?", ulid)[0][0] == 0
            and ix.q("SELECT COUNT(*) FROM edges WHERE src=?", ulid)[0][0] == 0)


def test_c7_leaving_the_scope_is_a_matter_of_connectivity(world, ix, rule):
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    before = ix.ncalls()
    build(world, p2_tags=QT)                                       # P2 moves to another role; the row stays listed
    code, out, _err = ix.run("index", "--role", R)
    assert code == 0 and ix.shown(before) == []
    gone = {"full": {P2, F}, "ancestors": {P2}}[rule]
    assert f"descoped: {len(gone)}" in out
    assert all(gone_from_index(ix, u) for u in gone)
    assert ix.node_ulids() == (M_OF[rule] - gone)
    assert all(raw_count(ix, marker(u)) == 0 for u in gone)       # the bytes are gone too (secure_delete)
    assert all(raw_count(ix, marker(u)) > 0 for u in M_OF[rule] - gone)
    assert all(raw_count(ix, TRI[u]) == 0 for u in gone)          # and the FTS5 trigrams (secure-delete)
    assert all(raw_count(ix, TRI[u]) > 0 for u in M_OF[rule] - gone)
    assert fts_secure_delete(ix) == 1


def test_c7_an_untagged_node_stays_connected_only_under_the_full_rule(world, ix, rule):
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    before = ix.ncalls()
    build(world, p2_tags=())                                       # P2 loses its tag
    code, out, _err = ix.run("index", "--role", R)
    assert code == 0 and ix.shown(before) == []
    if rule == "full":
        assert "descoped: 0" in out and ix.node_ulids() == M_OF[rule]       # F is still reached through P2
    else:
        assert "descoped: 1" in out and gone_from_index(ix, P2) and ix.node_ulids() == {A, P1}


# --- C-19 ---------------------------------------------------------------------------------------

def test_c19_leaving_the_scope_keeps_the_child_edge_and_coming_back_costs_no_child_show(world, ix, monkeypatch):
    monkeypatch.setattr(scope_mod, "ROLE_RULE", "full")
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    edge = lambda: ix.q("SELECT evidence FROM edges WHERE src=? AND dst=? AND kind='derive'", P2, P1)  # noqa: E731
    assert edge() != [(None,)] and len(edge()) == 1
    before = ix.ncalls()
    build(world, p1_tags=QT)                                       # P1 (P2's parent) leaves; A hangs off P1 only
    code, out, _err = ix.run("index", "--role", R)
    assert code == 0 and "descoped: 2" in out and ix.shown(before) == []
    assert gone_from_index(ix, P1) and gone_from_index(ix, A)
    assert raw_count(ix, marker(P1)) == 0 and raw_count(ix, marker(A)) == 0 and raw_count(ix, marker(P2)) > 0
    assert raw_count(ix, TRI[P1]) == 0 and raw_count(ix, TRI[A]) == 0 and raw_count(ix, TRI[P2]) > 0
    assert edge() == [(None,)]                                     # the child's own edge stays, without the hash
    p2_shows = ix.shown().count(P2)
    before = ix.ncalls()
    build(world)                                                   # P1 is R again
    code, out, _err = ix.run("index", "--role", R)
    assert code == 0 and set(ix.shown(before)) == {P1, A}
    assert ix.shown().count(P2) == p2_shows                        # P2 is not fetched again
    code, out, _err = ix.run("neighbors", P2, "--kinds", "derive", "--json")
    assert {r["ulid"] for r in json.loads(out)["results"]} == {P1, F}


# --- C-8 ----------------------------------------------------------------------------------------

def test_c8_a_row_missing_from_one_listing_does_not_cut_its_subtree_off(world, ix, monkeypatch):
    monkeypatch.setattr(scope_mod, "ROLE_RULE", "full")
    world.put(P1, body(P1), tags=RT, created_at="2026-01-01T00:00:01Z")
    world.put(B, body(B), tags=(), parents=(P1,), created_at="2026-01-01T00:00:02Z")
    world.put(F, body(F), tags=(), parents=(B,), created_at="2026-01-01T00:00:03Z")
    assert ix.run("index", "--role", R)[0] == 0
    assert ix.node_ulids() == {P1, B, F}
    bridge_ev = lambda: ix.q("SELECT evidence FROM edges WHERE src=? AND dst=? AND kind='derive'", F, B)  # noqa: E731
    assert bridge_ev() != [(None,)] and len(bridge_ev()) == 1       # F's edge to B carries B's hash
    world.drop(B)                                                  # B is briefly absent from the listing
    code, out, _err = ix.run("index", "--role", R)
    assert code == 0 and "descoped: 0" in out
    assert ix.q("SELECT state FROM nodes WHERE ulid=?", B) == [("deleted",)]       # soft-deleted (C-D3)
    assert ix.q("SELECT COUNT(*) FROM chunks WHERE ulid=?", F)[0][0] > 0           # F kept
    assert bridge_ev() != [(None,)] and len(bridge_ev()) == 1       # B is in the scope (3.1 step 5): its hash stays
    f_shows = ix.shown().count(F)
    world.put(B, body(B), tags=(), parents=(P1,), created_at="2026-01-01T00:00:02Z")
    code, out, _err = ix.run("index", "--role", R)
    assert code == 0 and ix.q("SELECT state FROM nodes WHERE ulid=?", B) == [("active",)]
    assert ix.shown().count(F) == f_shows                          # F is not fetched again


# --- C-9 ----------------------------------------------------------------------------------------

def test_c9_a_new_scope_rebuilds_beside_and_swaps_in_after_the_listing(world, ix, monkeypatch):
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    before = sha(ix.path())
    seen = {}
    real = AgoraCli.list_sessions

    def spy(self):
        seen["sha"] = sha(ix.path())
        seen["new"] = (world.state / store.NEW_NAME).exists()
        return real(self)
    monkeypatch.setattr(AgoraCli, "list_sessions", spy)
    assert ix.run("index", "--role", Q)[0] == 0
    assert seen == {"sha": before, "new": True}
    assert ix.meta("index_scope") == f"role:{Q}"
    assert ix.q("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", f'"{marker(P1)}"')[0][0] == 0
    assert ix.meta("round") == "1"                                 # a rebuild starts over
    monkeypatch.setattr(AgoraCli, "list_sessions", real)
    # a listing that fails leaves the old file as it was
    kept = sha(ix.path())
    world.set(search_exit=1)
    code, _out, err = ix.run("index", "--role", R)
    assert code == 3 and sha(ix.path()) == kept and not (world.state / store.NEW_NAME).exists()
    code, out, _err = ix.run("status")
    assert code == 0 and f"index_scope: role:{Q}" in out


def test_c9_a_new_rule_rebuilds_a_role_index_but_not_the_others(world, ix, monkeypatch):
    build(world)
    monkeypatch.setattr(scope_mod, "ROLE_RULE", "full")
    assert ix.run("index", "--role", R)[0] == 0 and ix.meta("round") == "1"
    assert ix.run("index", "--role", R)[0] == 0 and ix.meta("round") == "2"        # same scope, same rule: no rebuild
    monkeypatch.setattr(scope_mod, "ROLE_RULE", "ancestors")
    assert ix.run("index", "--role", R)[0] == 0
    assert ix.meta("round") == "1" and ix.meta("index_scope_rule") == "ancestors"  # rebuilt
    assert ix.node_ulids() == M_OF["ancestors"]                                    # nothing of the old rule remains
    for args in (["--all"], ["--only", P1]):
        state = world.state.parent / f"state-{args[0].strip('-')}"
        monkeypatch.setenv("MEMRECALL_STATE_DIR", str(state))
        monkeypatch.setattr(scope_mod, "ROLE_RULE", "full")
        assert ix.run("index", *args)[0] == 0 and ix.meta("round", state=state) == "1"
        monkeypatch.setattr(scope_mod, "ROLE_RULE", "ancestors")
        assert ix.run("index", *args)[0] == 0 and ix.meta("round", state=state) == "2"   # not rebuilt


def drop_scope_keys(ix):
    con = sqlite3.connect(ix.path())
    con.execute("DELETE FROM meta WHERE key IN ('index_scope', 'index_scope_rule')")
    con.commit()
    con.close()


def test_c9_a_file_from_before_the_scope_keys_counts_as_all(world, ix):
    build(world)
    assert ix.run("index", "--all")[0] == 0
    drop_scope_keys(ix)
    assert ix.run("index", "--all")[0] == 0 and ix.meta("round") == "2"            # still `all`: not rebuilt


# --- C-10 ---------------------------------------------------------------------------------------

def test_c10_a_whole_library_file_without_scope_keys_is_rebuilt_for_a_scope(world, ix, rule):
    build(world)
    assert ix.run("index", "--all")[0] == 0
    assert ix.q("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", f'"{marker(X)}"')[0][0] == 1
    drop_scope_keys(ix)
    world.set(search_exit=1)                                       # a listing that fails: the old file stays as it was
    old = sha(ix.path())
    assert ix.run("index", "--role", R)[0] == 3 and sha(ix.path()) == old
    world.set(search_exit=0)
    assert ix.run("index", "--role", R)[0] == 0
    assert ix.meta("index_scope") == f"role:{R}"
    for u in (O1, X):
        assert ix.q("SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ?", f'"{marker(u)}"')[0][0] == 0
    assert ix.node_ulids() == M_OF[rule]


# --- C-11 ---------------------------------------------------------------------------------------

def test_c11_an_old_agora_without_parents_is_refused_before_anything_is_written(world, ix):
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    old = sha(ix.path())
    build(world)
    for u in (A, P1):
        world.put(u, body(u), tags=RT if u == P1 else (), created_at="2026-01-01T00:00:01Z", row_parents=False)
    before = ix.ncalls()
    code, out, err = ix.run("index", "--role", R)                  # the same scope, in place
    assert code == 3 and "has no parents" in err and out == ""
    assert ix.shown(before) == [] and sha(ix.path()) == old        # not even last_run_at moved
    code, _out, err = ix.run("index", "--role", Q)                 # another scope: the rebuild is thrown away
    assert code == 3 and "has no parents" in err and sha(ix.path()) == old
    assert not (world.state / store.NEW_NAME).exists()


def test_c11_rows_that_are_missing_in_the_cloud_and_scopes_without_roles_need_no_parents(world, ix):
    build(world)
    world.put(Z0, body(Z0), missing=True, row_parents=False)
    assert ix.run("index", "--role", R)[0] == 0
    world.put(A, body(A), row_parents=False)
    code, _out, _err = ix.run("index", "--only", P1)               # only ULIDs: parents are not read
    assert code == 0


# --- C-12 ---------------------------------------------------------------------------------------

def meta_of(path) -> dict:
    con = sqlite3.connect(path)
    try:
        return dict(con.execute("SELECT key, value FROM meta").fetchall())
    finally:
        con.close()


def test_c12_a_new_file_gets_its_schema_version_and_scope_together(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    st = store.Store(tmp_path / "s1", scope=(f"role:{R}", "full"))
    st.close()
    assert meta_of(tmp_path / "s1" / store.DB_NAME) == {"schema_version": str(store.SCHEMA_VERSION),
                                                         "index_scope": f"role:{R}", "index_scope_rule": "full"}
    real = store.Store.set_meta

    def break_between(self, key, value):
        if key == store.SCOPE_META:
            raise RuntimeError("stopped between the two writes")
        real(self, key, value)
    monkeypatch.setattr(store.Store, "set_meta", break_between)
    with pytest.raises(RuntimeError):
        store.Store(tmp_path / "s2", scope=("all", "-"))
    assert meta_of(tmp_path / "s2" / store.DB_NAME) == {}          # neither the version nor the scope was left


def test_c12_a_rebuild_beside_gets_them_together_too(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    store.Store(tmp_path / "s", scope=("all", "-")).close()
    path = tmp_path / "s" / store.DB_NAME
    old = sha(path)
    st = store.Store(tmp_path / "s", scope=(f"role:{R}", "ancestors"))
    assert meta_of(tmp_path / "s" / store.NEW_NAME) == {"schema_version": str(store.SCHEMA_VERSION),
                                                         "index_scope": f"role:{R}", "index_scope_rule": "ancestors"}
    st.close()
    assert sha(path) == old and not (tmp_path / "s" / store.NEW_NAME).exists()
    real = store.Store.set_meta

    def break_between(self, key, value):
        if key == store.SCOPE_RULE_META:
            raise RuntimeError("stopped")
        real(self, key, value)
    monkeypatch.setattr(store.Store, "set_meta", break_between)
    with pytest.raises(RuntimeError):
        store.Store(tmp_path / "s", scope=(f"role:{R}", "ancestors"))
    assert meta_of(tmp_path / "s" / store.NEW_NAME) == {} and sha(path) == old


# --- C-13 ---------------------------------------------------------------------------------------

def test_c13_all_is_what_it_was(world, ix):
    build(world)
    code, out, err = ix.run("index", "--all")
    assert code == 0 and err == ""
    assert out == "fetched: 7\nunindexed: 0\ndeferred: 0\nblocked: 0\ndeleted: 0\n"      # no in_scope / descoped line
    calls = world.calls()
    assert calls[0] == ["search", "session", "--json", "--fingerprint", "--no-sync"]
    assert sorted(c[2] for c in calls[1:]) == sorted(f"agora:{u}" for u in (A, P1, P2, F, O1, O2, X))
    assert all(c[:2] == ["show", "session"] for c in calls[1:])


# --- C-14 ---------------------------------------------------------------------------------------

def test_c14_only_names_sessions_without_expanding(world, ix):
    build(world)
    assert ix.run("index", "--only", P1)[0] == 0
    assert ix.shown() == [P1] and ix.meta("index_scope") == f"ulid:{P1}" and ix.meta("index_scope_rule") == "-"


def test_c14_only_accepts_the_agora_prefix(world, ix):
    build(world)
    assert ix.run("index", "--only", f"agora:{P1}")[0] == 0 and ix.shown() == [P1]


def test_c14_an_unlisted_ulid_is_said_and_not_fetched(world, ix):
    build(world)
    code, out, err = ix.run("index", "--only", U(777))
    assert code == 0 and f"only-not-listed {U(777)}" in err and ix.shown() == [] and "in_scope: 0" in out


def test_c14_role_and_only_make_a_union(world, ix, rule):
    build(world)
    assert ix.run("index", "--role", R, "--only", X)[0] == 0
    assert set(ix.shown()) == M_OF[rule] | {X}


def test_c14_a_role_no_listed_row_carries_is_said(world, ix):
    build(world)
    code, out, err = ix.run("index", "--role", "ZZ")
    assert code == 0 and "role-not-in-listing ZZ" in err and ix.shown() == []


# --- C-15 ---------------------------------------------------------------------------------------

def test_c15_the_schema_is_unchanged_and_run_index_has_no_default_scope(world):
    assert store.SCHEMA_VERSION == 3
    with pytest.raises(TypeError):
        indexer.run_index(world.store, world.cli, now=lambda: world.now)       # no `scope`


# --- C-16 ---------------------------------------------------------------------------------------

STATUS_HEAD = ["nodes", "unindexed_count", "blocked_count", "deleted_count", "last_run_at", "last_run_ok"]


def status_lines(ix):
    code, out, _err = ix.run("status")
    assert code == 0
    lines = out.splitlines()
    assert [ln.split(":")[0] for ln in lines[1:7]] == STATUS_HEAD           # the old lines, in the old order
    return lines[7:]


def test_c16_status_says_what_the_index_covers(world, ix, rule):
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    assert status_lines(ix) == [f"index_scope: role:{R}", f"index_scope_rule: {rule}"]


def test_c16_status_for_only_whole_and_old_files(world, ix):
    build(world)
    assert ix.run("index", "--only", P1)[0] == 0
    assert status_lines(ix) == [f"index_scope: ulid:{P1}", "index_scope_rule: -"]
    assert ix.run("index", "--all")[0] == 0
    assert status_lines(ix) == ["index_scope: all", "index_scope_rule: -"]
    drop_scope_keys(ix)
    assert status_lines(ix) == ["index_scope: all", "index_scope_rule: -"]


# --- C-17 ---------------------------------------------------------------------------------------

def test_c17_queries_say_what_the_index_covers(world, ix):
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    line = retrieve.scope_line(f"role:{R}")
    code, out, _err = ix.run("find", marker(P1))
    lines = out.splitlines()
    assert code == 0 and lines[-len(lines):].count(line) == 1 and lines.index(line) + 1 == lines.index(retrieve.NOTICE)
    code, out, _err = ix.run("find", marker(P1), "--json")
    doc = json.loads(out)
    assert doc["index_scope"] == f"role:{R}" and doc["scoped"] is True and doc["results"] and doc["notice"] == retrieve.NOTICE
    code, out, _err = ix.run("neighbors", P1)
    assert code == 0 and line in out.splitlines()
    code, out, err = ix.run("find", marker(P1), "--from", U(555))
    assert code == 0 and line in out.splitlines() and "from-not-indexed" in err
    assert ix.run("find", marker(P1), "--scope", "role", "--role", R)[0] == 0


def test_c17_a_role_the_index_does_not_cover_is_refused_with_one_line(world, ix):
    build(world)
    assert ix.run("index", "--role", R)[0] == 0
    code, out, err = ix.run("find", marker(P1), "--scope", "role", "--role", Q)
    assert code == 3 and out == ""
    assert err == f"memrecall: index-scope-excludes role:{Q} (index covers role:{R})\n"
    code, _out, err = ix.run("find", marker(P1), "--scope", "role", "--role", Q, "--json")
    assert code == 3 and err.count("\n") == 1


def test_c17_a_whole_index_is_not_marked_and_prints_what_it_printed(world, ix):
    build(world)
    assert ix.run("index", "--all")[0] == 0
    code, out, _err = ix.run("find", marker(P1))
    assert code == 0 and "索引範圍" not in out and out.startswith(retrieve.NOTICE + "\n")
    doc = json.loads(ix.run("find", marker(P1), "--json")[1])
    assert doc["index_scope"] == "all" and doc["scoped"] is False
    assert ix.run("find", marker(P1), "--scope", "role", "--role", Q)[0] == 0     # `all` covers every role


# --- C-18 ---------------------------------------------------------------------------------------

def test_c18_dry_run_lists_the_scope_and_touches_nothing(world, ix, rule, monkeypatch):
    build(world)
    code, out, err = ix.run("index", "--role", R, "--dry-run")
    assert code == 0, err
    lines = out.splitlines()
    assert lines[0] == f"in_scope: {len(M_OF[rule])}" and lines[1:] == sorted(M_OF[rule])
    assert [c[0] for c in world.calls()] == ["search"] and ix.shown() == []
    assert not ix.path().exists() and not (world.state / store.LOCK_NAME).exists()
    monkeypatch.setenv("MEMRECALL_INDEX_SCOPE", f"role:{R}")                       # the environment applies as well
    code, out2, _err = ix.run("index", "--dry-run")
    assert code == 0 and out2 == out and not ix.path().exists()


def test_c18_dry_run_errors(world, ix):
    build(world)
    assert ix.run("index", "--dry-run")[0] == 2 and world.calls() == []
    world.set(search_exit=1)
    assert ix.run("index", "--role", R, "--dry-run")[0] == 3 and not ix.path().exists()


# --- the pieces ---------------------------------------------------------------------------------

def test_role_ancestors_goes_up_only():
    nodes = {u: graph.NodeInfo(frozenset({"r"} if u in ("p", "q") else ()), None) for u in "abpqcx"}
    nodes["x"] = graph.NodeInfo(frozenset({"z"}), None)
    e1 = [graph.Edge("p", "a", "derive"), graph.Edge("q", "p", "derive"), graph.Edge("c", "q", "derive"),
          graph.Edge("a", "x", "derive"), graph.Edge("b", "p", "derive")]
    assert graph.role_ancestors("r", nodes, e1) == {"p", "q", "a"}       # not c, b (descendants), not x (another role)
    assert graph.role_tree("r", nodes, e1) == {"p", "q", "a", "b", "c"}


def test_scope_canonical_is_sorted_and_stable():
    s = scope_mod.parse_canonical("ulid:" + P1 + ",role:b,role:a,role:a")
    assert s.canonical() == f"role:a,role:b,ulid:{P1}" and scope_mod.parse_canonical(s.canonical()) == s
    assert Scope.all().canonical() == "all" and scope_mod.parse_canonical("all").whole
    with pytest.raises(scope_mod.ScopeArgError):
        scope_mod.parse_canonical(f"ulid:agora:{P1}")


def old_file(path, texts):
    """An index file as it was before FTS5 `secure-delete` was switched on: no such config row;
    `texts` {ulid: text} were indexed, and then each of those in `gone` was deleted."""
    path.mkdir(mode=0o700)
    con = sqlite3.connect(path / store.DB_NAME, isolation_level=None)
    con.executescript(store.SCHEMA)
    con.execute("INSERT INTO meta VALUES ('schema_version', ?)", (str(store.SCHEMA_VERSION),))
    for ulid, text in texts.items():
        con.execute("INSERT INTO chunks VALUES (?, 0, ?)", (ulid, text))
        con.execute("INSERT INTO chunks_fts (ulid, seq, text) VALUES (?, 0, ?)", (ulid, text))
    con.execute("PRAGMA secure_delete=ON")                         # the page-level setting alone leaves the trigrams
    con.execute("DELETE FROM chunks_fts WHERE ulid=?", (P2,))
    con.execute("DELETE FROM chunks WHERE ulid=?", (P2,))
    assert con.execute("SELECT COUNT(*) FROM chunks_fts_config WHERE k='secure-delete'").fetchone()[0] == 0
    con.close()


def test_fts_secure_delete_is_switched_on_for_a_new_file_and_stays(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    path = tmp_path / "s" / store.DB_NAME
    store.Store(tmp_path / "s").close()
    con = sqlite3.connect(path)
    assert con.execute("SELECT v FROM chunks_fts_config WHERE k='secure-delete'").fetchone() == (1,)
    con.close()
    st = store.Store(tmp_path / "s")                                # opened again: nothing to do, still on
    st.replace_chunks(P1, ["qjb alone"])
    st.drop_chunks(P1)
    st.close()
    assert path.read_bytes().count(b"qjb") == 0
    con = sqlite3.connect(path)
    assert con.execute("SELECT v FROM chunks_fts_config WHERE k='secure-delete'").fetchone() == (1,)
    con.close()


def test_fts_secure_delete_upgrade_cleans_what_an_old_file_still_holds(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    state = tmp_path / "s"
    old_file(state, {P1: "kept text qjb", P2: "dropped text qjc"})
    path = state / store.DB_NAME
    assert path.read_bytes().count(b"qjc") > 0                      # the leftovers the architect measured
    store.Store(state).close()                                      # no scope: the file is taken as it is
    assert path.read_bytes().count(b"qjc") == 0
    assert path.read_bytes().count(b"qjb") > 0                      # what is indexed is still there
    con = sqlite3.connect(path)
    assert con.execute("SELECT v FROM chunks_fts_config WHERE k='secure-delete'").fetchone() == (1,)
    assert con.execute("SELECT ulid FROM chunks_fts WHERE chunks_fts MATCH '\"qjb\"'").fetchall() == [(P1,)]
    con.close()


def test_a_sqlite_without_fts5_secure_delete_is_refused_before_any_file_is_made(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (3, 43, 2))
    monkeypatch.setattr(sqlite3, "sqlite_version", "3.43.2")
    with pytest.raises(store.StateDirError, match="too old"):
        store.Store(tmp_path / "s")
    assert not (tmp_path / "s").exists()


def test_c19_descope_removes_only_the_nodes_own_data(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FORBIDDEN_ROOTS", (str(tmp_path / "forbidden"),))
    st = store.Store(tmp_path / "s")
    for u in (P1, P2, A):
        st.upsert_node(u, state="active", roles=[R])
        st.replace_chunks(u, [f"text {u}"])
        st.set_refs(u, "body", [("ticket", "ticket:o/r#1", "o/r#1")])
    st.set_derive_edges(P1, [(A, "md5-a")], 1)                     # P1's own E1
    st.set_derive_edges(P2, [(P1, "md5-p1")], 1)                   # the child's E1 into P1
    st.apply_derived([(P2, P1, "succeeds", R), (P2, A, "cites", "agora:x")], [], 1)
    st.descope(P1)
    assert st.node(P1) is None and st.chunk_texts(P1) == [] and st.fts_hits(f"text {P1}") == []
    assert st.roles_of(P1) == set() and not st.db.execute("SELECT 1 FROM refs WHERE src=?", (P1,)).fetchall()
    assert st.edge_rows() == [(P2, A, "cites", "agora:x"), (P2, P1, "derive", None)]   # child's edge stays, hash gone
    assert st.node(P2) is not None and st.chunk_texts(P2) == [f"text {P2}"] and st.chunk_texts(A) == [f"text {A}"]
    assert not st.db.in_transaction
    st.close()
