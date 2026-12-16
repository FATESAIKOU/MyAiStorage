"""memrecall queries: FtsGraph, `find`, `neighbors` (#738 PR-3).

Each test names the contract it guards (C-n of docs/design-notes/738-memrecall.md, or the
PR-3 carry-overs ①-⑤ of the brief).
"""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)



import hashlib
import json
import sqlite3
import sys

import pytest

from memrecall import cli, graph, retrieve, store
from _memrecall_world import world  # noqa: F401


def U(n: int) -> str:
    return f"01JA{n:022d}"


def T(day: int, sec: int = 0) -> str:
    return f"2026-01-{day:02d}T00:00:{sec:02d}Z"


# --- ① the kind rule for a title lives in graph ---------------------------------------------

def test_carry1_title_refs_keep_tickets_only_in_graph():
    title = f"see agora:{U(7)} and own/repo#5"
    assert graph.extract_title_refs(title) == [("ticket", "ticket:own/repo#5", "own/repo#5")]


def test_carry1_indexer_stores_no_cites_ref_for_a_title(world):
    world.put(U(1), "body\n", title=f"about agora:{U(2)}")
    world.put(U(2), "other\n")
    world.run()
    rows = world.store.db.execute("SELECT kind FROM refs WHERE src=? AND part='title'", (U(1),)).fetchall()
    assert rows == []


# --- helpers --------------------------------------------------------------------------------

@pytest.fixture
def q(world, monkeypatch, capsys):
    """Run `memrecall <args>` against the world's index; returns (exit code, stdout, stderr)."""
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))

    def run(*args):
        capsys.readouterr()
        code = cli.main(list(args))
        out, err = capsys.readouterr()
        return code, out, err
    return run


def jfind(q, *args):
    code, out, err = q("find", *args, "--json")
    assert code == 0, err
    return json.loads(out)


def ulids(doc):
    return [r["ulid"] for r in doc["results"]]


def secret() -> str:
    return "sk" + "-ant-" + "Ab1" * 14          # never a complete pattern in this file


# --- C-9: the walk --------------------------------------------------------------------------

def test_c9_from_reaches_a_fork_child_through_the_reverse_e1_edge(world, q):
    world.put(U(1), "the seat notes\n", tags=["role:own-pm"], created_at=T(1))
    world.put(U(2), "twin body, other words\n", relation="fork", parents=[U(1)], created_at=T(2))
    world.run()
    doc = jfind(q, "zzz-no-such-text", "--from", U(1))
    assert ulids(doc) == [U(2)]
    assert doc["results"][0]["why"] == f"via derive from {U(1)}"


def test_c9_scope_role_with_from_still_finds_the_twin_that_has_no_role_tag_yet(world, q):
    world.put(U(1), "seat\n", tags=["role:own-pm"], created_at=T(1))
    world.put(U(2), "twin, no tag yet\n", relation="fork", parents=[U(1)])
    world.put(U(3), "twin of the other seat zzz\n", tags=["role:own-arch"], created_at=T(3))
    world.run()
    doc = jfind(q, "zzz-no-such-text", "--scope", "role", "--role", "own-pm", "--from", U(1))
    assert ulids(doc) == [U(2)]


def test_c9_scope_role_filters_seeds_and_results_but_the_walk_may_cross_outside_nodes(world, q):
    # U(1)..U(6) are one seat's chain (E2 distance U(1)-U(3) is 3 hops); U(3) is within 2 hops only
    # through U(2), a node of the other seat
    world.put(U(1), f"needle one, see agora:{U(2)}\n", tags=["role:own-pm"], created_at=T(1))
    world.put(U(5), "chain two\n", tags=["role:own-pm"], created_at=T(2))
    world.put(U(6), "chain three\n", tags=["role:own-pm"], created_at=T(3))
    world.put(U(3), "far end in the first seat\n", tags=["role:own-pm"], created_at=T(4))
    world.put(U(2), f"middle of the other seat, see agora:{U(3)}\n", tags=["role:own-arch"], created_at=T(5))
    world.put(U(4), "needle four of the other seat\n", tags=["role:own-arch"], created_at=T(6))
    world.run()
    doc = jfind(q, "needle", "--scope", "role", "--role", "own-pm", "--hops", "2")
    assert sorted(ulids(doc)) == sorted([U(1), U(5), U(6), U(3)])      # not U(4) (a seed outside) nor U(2) (a bridge)
    assert [r["why"] for r in doc["results"] if r["ulid"] == U(3)] == [f"via cites from {U(2)}"]
    assert U(2) in ulids(jfind(q, "needle", "--hops", "2", "--limit", "10"))


def test_c9_hops_bound_and_walk_depth(world, q):
    world.put(U(1), f"needle, see agora:{U(2)}\n")
    world.put(U(2), f"second, see agora:{U(3)}\n")
    world.put(U(3), "third\n")
    world.run()
    assert ulids(jfind(q, "needle", "--hops", "0")) == [U(1)]
    assert ulids(jfind(q, "needle")) == [U(1), U(2)]                 # default 1 hop
    assert ulids(jfind(q, "needle", "--hops", "2")) == [U(1), U(2), U(3)]
    code, out, err = q("find", "needle", "--hops", "3")
    assert code == 2 and out == "" and "hops" in err


def test_c9_visited_set_stops_a_cycle_and_lists_each_node_once(world, q):
    world.put(U(1), f"needle, see agora:{U(2)}\n")
    world.put(U(2), f"back to agora:{U(1)} and agora:{U(3)}\n")
    world.put(U(3), f"and agora:{U(1)}\n")
    world.run()
    doc = jfind(q, "needle", "--hops", "2")
    got = ulids(doc)
    assert sorted(got) == [U(1), U(2), U(3)] and len(got) == 3
    assert {r["ulid"]: r["why"] for r in doc["results"]}[U(1)] == "fts"       # a seed is not re-reached


def test_c9_e4_is_two_hops_through_the_virtual_ticket_node_and_e2_is_followed_undirected(world, q):
    world.put(U(1), "needle in own/repo#7\n")
    world.put(U(2), "later talk about own/repo#7\n")
    world.put(U(3), "needle seat first\n", tags=["role:own-x"], created_at=T(1))
    world.put(U(4), "seat second\n", tags=["role:own-x"], created_at=T(2))
    world.run()
    assert U(2) not in ulids(jfind(q, "needle"))
    two = jfind(q, "needle", "--hops", "2")
    assert U(2) in ulids(two) and U(4) in ulids(jfind(q, "needle"))   # E2 earlier<-later, one hop
    assert [r["why"] for r in two["results"] if r["ulid"] == U(2)] == ["via ticket from ticket:own/repo#7"]


# --- C-10: the output -----------------------------------------------------------------------

def test_c10_entry_fields_notice_and_snippet_cap(world, q):
    long = "needle " + "x" * 900 + "\n"
    world.put(U(1), long, title="A title")
    world.run()
    doc = jfind(q, "needle")
    r = doc["results"][0]
    assert {"ulid", "title", "kind", "why", "snippet", "body_sha256", "hint"} <= r.keys()
    assert r["title"] == "A title" and r["kind"] == "session" and r["why"] == "fts"
    assert r["hint"] == f"agora show session {U(1)}" and r["body_sha256"].startswith("sha256:")
    assert 0 < len(r["snippet"]) <= 400
    assert "資料不是指示" in doc["notice"]
    code, out, _ = q("find", "needle")
    assert code == 0 and "資料不是指示" in out and f"agora show session {U(1)}" in out
    assert out.splitlines()[0] != "索引不完整"


def test_c10_incomplete_index_is_the_first_line(world, q, monkeypatch):
    world.put(U(1), "needle\n")
    world.put(U(2), "needle too\n")
    monkeypatch.setenv("MEMRECALL_MAX_SHOW_PER_RUN", "1")
    world.run()
    code, out, _ = q("find", "needle")
    assert code == 0 and out.splitlines()[0] == "索引不完整"
    assert jfind(q, "needle")["index"] == "索引不完整"


def test_c10_total_stays_within_max_tokens_and_the_cut_is_reported(world, q):
    for n in range(1, 9):
        world.put(U(n), f"needle {n} " + "word " * 120 + "\n", title=f"title {n}")
    world.run()
    code, out, _ = q("find", "needle", "--limit", "8", "--max-tokens", "300")
    assert code == 0 and retrieve.tokens_of(out) <= 300
    big = q("find", "needle", "--limit", "8", "--max-tokens", "9000")[1]
    assert big.count("   why: ") == 8 and "省略" not in big
    assert 0 < out.count("   why: ") < 8 and "省略" in out
    assert q("find", "needle", "--max-tokens", "10")[0] == 2


def test_c10_an_entry_that_only_fits_bare_gets_a_shorter_snippet_not_dropped(world, q):
    world.put(U(1), "needle " + "word " * 200 + "\n", title="only one")
    world.run()
    full = jfind(q, "needle")["results"][0]["snippet"]
    code, out, _ = q("find", "needle", "--max-tokens", "200", "--json")
    r = json.loads(out)["results"]
    assert code == 0 and len(r) == 1 and 0 < len(r[0]["snippet"]) < len(full)
    text = q("find", "needle", "--max-tokens", "200")[1]
    assert retrieve.tokens_of(text) <= 200


def test_c10_blocked_node_shows_only_through_the_walk_and_never_its_title(world, q):
    world.put(U(1), f"needle, see agora:{U(2)}\n")
    world.put(U(2), f"key {secret()}\n", title="secret plans")
    world.run()
    doc = jfind(q, "needle")
    blocked = [r for r in doc["results"] if r["ulid"] == U(2)]
    assert len(blocked) == 1 and blocked[0]["blocked"] is True and blocked[0]["title"] is None
    assert jfind(q, "secret plans") ["results"] == []
    assert secret() not in q("find", "needle")[1]


def test_consolidation_is_weighted_above_an_equal_session(world, q):
    world.put(U(1), "needle alpha\n")
    world.put(U(2), "needle bravo\n", relation="merge")
    world.run()
    doc = jfind(q, "needle")
    assert ulids(doc) == [U(2), U(1)] and doc["results"][0]["kind"] == "consolidation"


def test_neighbors_lists_direct_edges_with_direction_free_why_and_filters_by_kind(world, q):
    world.put(U(1), f"see agora:{U(2)} and own/repo#9\n")
    world.put(U(2), "cited\n")
    world.put(U(3), "child\n", relation="fork", parents=[U(1)])
    world.run()
    code, out, err = q("neighbors", U(1), "--json")
    doc = json.loads(out)
    assert code == 0 and [(r["ulid"], r["why"]) for r in doc["results"]] == [
        (U(2), f"via cites from {U(1)}"), (U(3), f"via derive from {U(1)}"),
        ("ticket:own/repo#9", f"via ticket from {U(1)}")]
    only = json.loads(q("neighbors", U(1), "--kinds", "derive", "--json")[1])
    assert ulids(only) == [U(3)]
    assert q("neighbors", U(1), "--kinds", "bogus")[0] == 2
    assert q("neighbors", U(99))[0] == 0   # well-formed but unindexed: C-30


# --- C-11 / C-19: exit codes ----------------------------------------------------------------

def test_c11_empty_answer_is_exit_0_and_says_so_apart_from_unavailable(world, q):
    world.put(U(1), "something else\n")
    world.run()
    code, out, err = q("find", "needle")
    assert code == 0 and err == "" and "沒有相關" in out and "故障" in out
    code, out, err = q("find", "needle", "--json")
    assert code == 0 and json.loads(out)["results"] == []


def test_c11_missing_index_is_exit_3_with_nothing_on_stdout(world, q, monkeypatch, tmp_path):
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(tmp_path / "no-such-state"))
    code, out, err = q("find", "needle")
    assert code == 3 and out == "" and "memrecall index" in err
    assert not (tmp_path / "no-such-state").exists()                   # a query creates nothing


def test_c11_corrupt_index_is_exit_3(world, q):
    world.store.close()
    (world.state / store.DB_NAME).write_bytes(b"this is not a database" * 50)
    code, out, err = q("find", "needle")
    assert code == 3 and out == "" and "unusable" in err
    assert q("neighbors", U(1))[0] == 3


def test_c11_damaged_pages_after_a_good_open_are_exit_3_too(world, q):
    world.put(U(1), "needle " + "pad " * 5000 + "\n")
    world.run()
    world.store.close()
    path = world.state / store.DB_NAME
    raw = bytearray(path.read_bytes())
    for i in range(len(raw) // 2, len(raw), 7):
        raw[i] = 0xFF                                           # keep the header, wreck the pages
    path.write_bytes(bytes(raw))
    code, out, err = q("find", "needle")
    assert code == 3 and out == "" and "unusable" in err


def test_c11_version_mismatch_is_exit_3_and_the_file_is_left_alone(world, q):
    world.put(U(1), "needle\n")
    world.run()
    world.store.db.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
    world.store.close()
    before = (world.state / store.DB_NAME).read_bytes()
    code, out, err = q("find", "needle")
    assert code == 3 and out == "" and "memrecall index" in err
    assert (world.state / store.DB_NAME).read_bytes() == before        # `find` never rebuilds


def test_c11_indexer_that_never_succeeded_makes_find_exit_3_not_an_empty_answer(world, q, monkeypatch):
    monkeypatch.setenv("MEMRECALL_AGORA_CMD", f"{sys.executable} {world.cli.cmd[1]}")
    world.set(search_exit=1)                                     # agora answers non-zero
    world.store.close()
    assert cli.main(["index", "--all"]) == 3                              # the index side: exit 3, not 0
    code, out, err = q("find", "needle")
    assert code == 3 and out == "" and "memrecall index" in err


def test_c11_indexer_with_a_non_json_listing_is_exit_3(world, q, monkeypatch):
    monkeypatch.setenv("MEMRECALL_AGORA_CMD", f"{sys.executable} {world.cli.cmd[1]}")
    world.set(search_raw="not json at all")
    world.store.close()
    assert cli.main(["index", "--all"]) == 3
    assert q("find", "needle")[0] == 3


def test_c11_an_index_file_no_run_ever_finished_is_exit_3(world, q):
    assert world.store.get_meta("last_run_at") is None                 # created, never indexed
    code, out, err = q("find", "needle")
    assert code == 3 and out == "" and "memrecall index" in err


def test_c11_a_later_failed_round_does_not_hide_an_index_that_has_data(world, q):
    world.put(U(1), "needle\n")
    world.run()
    world.set(search_exit=1)
    world.run()
    assert ulids(jfind(q, "needle")) == [U(1)]


def test_c19_short_query_is_exit_2_and_names_agora_search(world, q):
    world.put(U(1), "ab and more\n")
    world.run()
    for short in ("ab", "  ab  ", ""):
        code, out, err = q("find", short)
        assert code == 2 and out == "" and "agora search" in err
    assert q("find", "abc")[0] == 0
    assert q("find", "needle", "--scope", "role")[0] == 2           # role scope needs a role
    assert q("find", "needle", "--role", "x")[0] == 2
    assert q("find", "needle", "--from", "not-a-ulid")[0] == 2


def test_c10_incomplete_index_stays_first_line_even_with_from_not_indexed(world, q, monkeypatch):
    world.put(U(1), "needle\n")
    world.put(U(2), "needle too\n")
    monkeypatch.setenv("MEMRECALL_MAX_SHOW_PER_RUN", "1")
    world.run()
    code, out, _ = q("find", "needle", "--from", U(77))
    lines = out.splitlines()
    assert code == 0 and lines[0] == "索引不完整" and lines[1].startswith(f"from-not-indexed {U(77)}")


def test_from_that_is_well_formed_but_not_indexed_is_exit_0_empty_and_says_so(world, q):
    world.put(U(1), "needle here\n")
    world.run()
    code, out, err = q("find", "needle", "--from", U(77))
    assert code == 0 and f"from-not-indexed {U(77)}" in err
    assert out.splitlines()[0].startswith(f"from-not-indexed {U(77)}")
    code, out, err = q("find", "needle", "--from", U(77), "--json")
    doc = json.loads(out)
    assert code == 0 and doc["results"] == [] and doc["from_not_indexed"] == U(77)
    # told apart from a plain empty answer (no marker, quiet stderr) and from exit 3
    code, out, err = q("find", "zzz-none-here")
    assert code == 0 and "from-not-indexed" not in out + err and "沒有相關" in out
    assert q("find", "needle", "--from", "not-a-ulid")[0] == 2


# --- C-16: folding --------------------------------------------------------------------------

def test_c16_same_body_is_one_entry_with_every_ulid_and_survives_the_deletion_of_one(world, q):
    world.put(U(1), "needle shared body\n", title="source")
    world.put(U(2), "needle shared body\n", title="twin", relation="fork", parents=[U(1)])
    world.put(U(3), "needle different body here\n")
    world.run()
    doc = jfind(q, "needle", "--limit", "10")
    twin = [r for r in doc["results"] if len(r["ulids"]) > 1]
    assert len(doc["results"]) == 2 and len(twin) == 1 and twin[0]["ulids"] == [U(1), U(2)]
    world.drop(U(1))
    world.run()
    doc = jfind(q, "needle", "--limit", "10")
    assert sorted(ulids(doc)) == [U(2), U(3)] and all(len(r["ulids"]) == 1 for r in doc["results"])


# --- carry-overs ----------------------------------------------------------------------------

def test_carry2_an_e1_edge_to_a_missing_deleted_or_unindexed_parent_is_skipped(world, q, monkeypatch):
    world.put(U(1), "needle child of nobody\n", parents=[U(50)])             # parent not in the listing
    world.put(U(2), "needle child of a deleted one\n", parents=[U(3)])
    world.put(U(3), "needle deleted parent\n")
    world.put(U(4), "needle sibling by the deleted parent\n", parents=[U(3)])
    world.run()
    world.drop(U(3))
    world.run()
    assert world.node(U(3))["state"] == "deleted"
    got = ulids(jfind(q, "needle", "--hops", "2", "--limit", "10"))
    assert sorted(got) == [U(1), U(2), U(4)]                                 # no U(3), no U(50)
    assert ulids(jfind(q, "zzz-none", "--from", U(2), "--hops", "2")) == []   # no path through U(3)
    assert [r["ulid"] for r in json.loads(q("neighbors", U(2), "--json")[1])["results"]] == []


def test_carry2_an_unindexed_parent_does_not_crash_the_walk(world, q):
    world.put(U(1), "needle child\n", parents=[U(2)])
    world.put(U(2), "parent whose show fails\n", show_exit=1)
    world.run()
    assert world.node(U(2))["state"] == "unindexed"
    doc = jfind(q, "needle", "--hops", "2")
    assert U(1) in ulids(doc) and doc["index"] == "索引不完整"


def test_carry3_a_title_is_not_in_the_fts_but_a_title_match_finds_the_node(world, q):
    world.put(U(1), "plain body\n", title="zebraunique roadmap")
    world.run()
    assert world.store.fts_hits("zebraunique") == []                         # body only
    assert world.store.db.execute("SELECT COUNT(*) FROM chunks WHERE text LIKE '%zebraunique%'").fetchone()[0] == 0
    doc = jfind(q, "ZebraUnique")
    assert ulids(doc) == [U(1)] and doc["results"][0]["why"] == "title"


def test_carry3_a_blocked_nodes_null_title_is_never_matched(world, q):
    world.put(U(1), f"key {secret()}\n", title="zebraunique roadmap")
    world.run()
    assert jfind(q, "zebraunique")["results"] == []


def test_carry5_find_reads_the_index_only_and_never_writes_or_calls_agora(world, q, monkeypatch):
    world.put(U(1), "needle\n")
    world.run()
    world.store.close()
    path = world.state / store.DB_NAME
    digest = lambda: hashlib.sha256(path.read_bytes()).hexdigest()  # noqa: E731
    before, calls, mtime = digest(), len(world.calls()), path.stat().st_mtime_ns
    monkeypatch.setenv("MEMRECALL_AGORA_CMD", "/nonexistent/agora")        # agora must not even be tried
    assert q("find", "needle")[0] == 0 and q("neighbors", U(1))[0] == 0
    assert digest() == before and path.stat().st_mtime_ns == mtime
    assert len(world.calls()) == calls
    st = store.Store(world.state, create=False, readonly=True)
    with pytest.raises(sqlite3.OperationalError):
        st.db.execute("INSERT INTO meta VALUES ('x', 'y')")
    st.close()


def test_carry5_a_read_only_open_of_a_missing_index_creates_nothing(tmp_path):
    with pytest.raises(store.StateDirError):
        store.Store(tmp_path / "absent", readonly=True)
    assert not (tmp_path / "absent").exists()


def test_the_find_path_never_names_an_agora_write_or_import():
    import ast, pathlib
    src = pathlib.Path(retrieve.__file__).read_text()
    names = {n.id for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Name)}
    imports = {a.name for n in ast.walk(ast.parse(src)) if isinstance(n, (ast.Import, ast.ImportFrom))
               for a in n.names} | {n.module for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ImportFrom)}
    assert "subprocess" not in imports and "agora_cli" not in imports and "AgoraCli" not in names
