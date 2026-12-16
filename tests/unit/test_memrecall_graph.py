"""memrecall graph: E1-E4, the E2 cycle check, role trees, multi-role storage (#738 PR-2).

Each test names the contract it guards (C-n of docs/design-notes/738-memrecall.md).
"""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import random
import sys

import pytest

from memrecall import graph, indexer, store
from memrecall.graph import Edge, NodeInfo
from memrecall.scope import Scope
from _memrecall_world import world  # noqa: F401


def U(n: int) -> str:
    return f"01JA{n:022d}"


def T(day: int, sec: int = 0) -> str:
    return f"2026-01-{day:02d}T00:00:{sec:02d}Z"


def N(roles=(), created_at=None) -> NodeInfo:
    roles = (roles,) if isinstance(roles, str) else roles
    return NodeInfo(frozenset(roles), created_at)


def succeeds(nodes, e1=()):
    d = graph.derive_all(nodes, list(e1), [])
    return {(e.src, e.dst) for e in d.edges if e.kind == graph.SUCCEEDS}, list(d.dropped)


def e1(*pairs):
    return [Edge(s, d, graph.DERIVE) for s, d in pairs]


def rows(world, kind):
    return {(s, d) for s, d, _k, _e in world.store.edge_rows(kind)}


# --- C-1 -------------------------------------------------------------------

def test_c1_parents_become_derive_edges_child_to_parent_with_raw_md5():
    edges = graph.derive_e1(U(3), [{"id": f"agora:{U(1)}", "raw_md5": "aa"}, {"id": f"agora:{U(2)}", "raw_md5": "bb"}])
    assert edges == [Edge(U(3), U(1), "derive", "aa"), Edge(U(3), U(2), "derive", "bb")]


def test_c1_malformed_parents_are_skipped_and_self_parent_ignored():
    assert graph.derive_e1(U(3), None) == []
    assert graph.derive_e1(U(3), [{"raw_md5": "x"}, 7, {"id": f"agora:{U(3)}"}]) == []


def test_c1_indexer_stores_e1_from_the_show_header(world):
    world.put(U(1))
    world.put(U(2))
    world.put(U(3), relation="fork", parents=[U(1), U(2)])
    world.run()
    assert world.store.edge_rows("derive") == [(U(3), U(1), "derive", "md5-01"), (U(3), U(2), "derive", "md5-02")]


# --- C-2 / C-3 / C-4 -------------------------------------------------------

def test_c2_neighbours_are_paired_later_to_earlier_and_no_skip_edge():
    nodes = {U(1): N("r", T(1)), U(2): N("r", T(2)), U(3): N("r", T(3))}
    edges, dropped = succeeds(nodes)
    assert edges == {(U(2), U(1)), (U(3), U(2))} and dropped == []
    assert (U(3), U(1)) not in edges


def test_c2_order_is_created_at_then_ulid_and_missing_created_at_is_not_a_candidate():
    nodes = {U(5): N("r", T(1)), U(4): N("r", T(1)), U(9): N("r", None), U(1): N("r", T(2))}
    edges, _ = succeeds(nodes)
    assert edges == {(U(5), U(4)), (U(1), U(5))}


def test_c3_nodes_joined_by_an_e1_path_get_no_e2_and_the_drop_is_logged():
    nodes = {U(1): N("r", T(1)), U(2): N((), T(2)), U(3): N("r", T(3))}
    edges, dropped = succeeds(nodes, e1((U(3), U(2)), (U(2), U(1))))
    assert edges == set()
    assert dropped == [graph.Drop("r", U(3), U(1), graph.DROP_REDUNDANT)]


def test_c3_a_path_through_another_roles_node_does_not_count_and_e2_is_made():
    nodes = {U(1): N("pm", T(1)), U(2): N("arch", T(2)), U(3): N("pm", T(3))}
    edges, dropped = succeeds(nodes, e1((U(3), U(2)), (U(2), U(1))))
    assert (U(3), U(1)) in edges and dropped == []


def test_c3_unless_it_would_close_a_cycle():
    # pm U(3) is the earlier one by the clock but derives from pm U(1) via the arch node: skew
    nodes = {U(1): N("pm", T(2)), U(2): N("arch", T(2, 1)), U(3): N("pm", T(1))}
    edges, dropped = succeeds(nodes, e1((U(3), U(2)), (U(2), U(1))))
    assert (U(1), U(3)) not in edges
    assert dropped == [graph.Drop("pm", U(1), U(3), graph.DROP_CYCLE)]


def test_c3_cycle_wins_when_cycle_and_redundant_both_hold():
    # U(1) and U(3) are joined by an E1 path of compliant (untagged) nodes -> redundant, and
    # U(1) -> U(3) also closes a cycle: the cycle mark takes precedence
    nodes = {U(1): N("pm", T(2)), U(2): N(), U(3): N("pm", T(1))}
    edges, dropped = succeeds(nodes, e1((U(3), U(2)), (U(2), U(1))))
    assert edges == set()
    assert dropped == [graph.Drop("pm", U(1), U(3), graph.DROP_CYCLE)]


def test_c4_a_candidate_whose_target_already_reaches_it_is_dropped_as_cycle():
    nodes = {U(1): N("r", T(1)), U(2): N("r", T(2))}
    edges, dropped = succeeds(nodes, e1((U(1), U(9)), (U(9), U(2))) )
    assert edges == {(U(2), U(1))}          # U(9) is no node: its edges are not part of the graph
    nodes[U(9)] = N("x")
    edges, dropped = succeeds(nodes, e1((U(1), U(9)), (U(9), U(2))))
    assert edges == set() and dropped == [graph.Drop("r", U(2), U(1), graph.DROP_CYCLE)]


def _is_acyclic(edges: dict[str, set[str]]) -> bool:
    state: dict[str, int] = {}
    for root in sorted(edges):
        stack = [(root, iter(sorted(edges.get(root, ()))))]
        if state.get(root):
            continue
        state[root] = 1
        while stack:
            node, it = stack[-1]
            for nxt in it:
                if state.get(nxt) == 1:
                    return False
                if not state.get(nxt):
                    state[nxt] = 1
                    stack.append((nxt, iter(sorted(edges.get(nxt, ())))))
                    break
            else:
                state[node] = 2
                stack.pop()
    return True


def _random_world(rng: random.Random, n: int = 14):
    ids = [U(i) for i in range(1, n + 1)]
    role_pool = ["pm", "arch", "x"]
    nodes = {}
    for u in ids:
        roles = rng.sample(role_pool, rng.choice([0, 1, 1, 1, 2]))
        nodes[u] = N(roles, T(rng.randint(1, 5), rng.randint(0, 3)) if rng.random() < 0.9 else None)
    pairs = []
    for i, u in enumerate(ids):                      # E1 is a DAG: parents come earlier in `ids`...
        for p in rng.sample(ids[:i], min(i, rng.choice([0, 0, 1, 2]))):
            pairs.append((u, p))                     # ...while created_at is random: clock skew
    return nodes, e1(*pairs)


@pytest.mark.parametrize("seed", range(40))
def test_c4_backbone_has_no_directed_cycle_whatever_the_clocks_say(seed):
    nodes, e1_edges = _random_world(random.Random(seed))
    edges, dropped = succeeds(nodes, e1_edges)
    out: dict[str, set[str]] = {}
    for e in e1_edges:
        out.setdefault(e.src, set()).add(e.dst)
    for s, d in edges:
        out.setdefault(s, set()).add(d)
    assert _is_acyclic(out)


# --- C-5 -------------------------------------------------------------------

@pytest.mark.parametrize("seed", range(25))
def test_c5_any_insertion_order_gives_the_from_scratch_edges_and_drops(seed):
    rng = random.Random(1000 + seed)
    nodes, e1_edges = _random_world(rng)
    want = graph.derive_all(nodes, e1_edges, [])
    for _ in range(4):
        order = list(nodes)
        rng.shuffle(order)
        shuffled_e1 = list(e1_edges)
        rng.shuffle(shuffled_e1)
        seen: dict[str, NodeInfo] = {}
        got = None
        for u in order:                                  # recompute after every single addition
            seen[u] = nodes[u]
            got = graph.derive_all(dict(seen), [e for e in shuffled_e1 if e.src in seen and e.dst in seen], [])
        assert got == want


def _snapshot(st):
    return st.edge_rows(), st.dropped_rows()


@pytest.mark.parametrize("seed", range(6))
def test_c5_indexer_rounds_in_any_order_equal_a_from_scratch_index(world, tmp_path, monkeypatch, seed):
    rng = random.Random(seed)
    nodes, e1_edges = _random_world(rng, 10)
    parents = {}
    for e in e1_edges:
        parents.setdefault(e.src, []).append(e.dst)
    order = list(nodes)
    rng.shuffle(order)
    monkeypatch.setenv("MEMRECALL_MAX_SHOW_PER_RUN", "3")
    for batch in range(0, len(order), 3):                # a few at a time, listing grows each round
        for u in order[batch:batch + 3]:
            info = nodes[u]
            world.put(u, f"body {u}\n", tags=[f"role:{r}" for r in sorted(info.roles)],
                      created_at=info.created_at, parents=parents.get(u, ()))
        world.run()
    for _ in range(10):                                   # let the deferred rows catch up
        world.run()
    fresh = store.Store(tmp_path / "scratch-state")
    indexer.run_index(fresh, world.cli, scope=Scope.all(), now=lambda: world.now, max_show=100)
    assert _snapshot(world.store) == _snapshot(fresh)
    fresh.close()


def test_c5_index_completed_after_incomplete_equals_from_scratch(world, tmp_path):
    for i in range(1, 7):
        world.put(U(i), f"b{i}\n", tags=["role:r"], created_at=T(i), parents=[U(i - 1)] if i % 3 == 0 else ())
    world.run(max_show=2)
    partial = world.store.edge_rows(), world.store.counts()["unindexed"]
    assert partial[1] > 0
    for _ in range(4):
        world.run(max_show=2)
    fresh = store.Store(tmp_path / "scratch-state")
    indexer.run_index(fresh, world.cli, scope=Scope.all(), now=lambda: world.now, max_show=100)
    assert world.store.counts()["unindexed"] == 0 and _snapshot(world.store) == _snapshot(fresh)
    assert world.store.edge_rows() != partial[0]
    fresh.close()


# --- C-6 -------------------------------------------------------------------

def test_c6_extract_refs_finds_ulids_and_repo_qualified_tickets_only():
    text = f"see agora:{U(7)} and owner/repo#12, but #13 and repo#14 and xagora:{U(8)} are nothing"
    assert graph.extract_refs(text) == [("cites", U(7), f"agora:{U(7)}"),
                                        ("ticket", "ticket:owner/repo#12", "owner/repo#12")]


def test_c6_cites_edge_only_when_the_target_is_in_the_listing(world):
    world.put(U(1), f"refers agora:{U(2)} and agora:{U(9)}\n")
    world.put(U(2))
    world.run()
    assert rows(world, "cites") == {(U(1), U(2))}


def test_c6_cites_edge_appears_when_the_target_joins_the_listing_later(world):
    world.put(U(1), f"refers agora:{U(2)}\n")
    world.run()
    assert rows(world, "cites") == set()
    world.put(U(2))
    world.run()
    assert rows(world, "cites") == {(U(1), U(2))}
    world.run()
    assert world.shows(U(1)) == 1                          # no re-fetch for that (C-15)


def test_c6_ticket_edges_come_from_body_and_title_and_bare_numbers_make_none(world):
    world.put(U(1), "work on FATESAIKOU/MyAiStorage#738 and also #5\n", title="T")
    world.put(U(2), "nothing here\n", title="about FATESAIKOU/MyAiStorage#738 again")
    world.put(U(3), "only #738\n", title="plain")
    world.run()
    assert rows(world, "ticket") == {(U(1), "ticket:FATESAIKOU/MyAiStorage#738"),
                                     (U(2), "ticket:FATESAIKOU/MyAiStorage#738")}


def test_c6_unchanged_body_is_not_rederived_and_a_changed_one_is_replaced(world):
    world.put(U(1), "owner/repo#1\n")
    world.run()
    stamp = world.store.db.execute("SELECT derived_at FROM edges WHERE src=?", (U(1),)).fetchone()[0]
    world.now += 100
    world.run()
    assert world.store.db.execute("SELECT derived_at FROM edges WHERE src=?", (U(1),)).fetchone()[0] == stamp
    world.put(U(1), "owner/repo#2\n", fp="sha256:" + "5" * 64)
    world.run()
    assert [d for _s, d, *_ in world.store.edge_rows("ticket")] == ["ticket:owner/repo#2"]


def test_c6_a_blocked_node_derives_no_cites_or_tickets(world):
    secret = "sk" + "-ant-" + "a" * 40
    world.put(U(1), f"owner/repo#1 agora:{U(2)} {secret}\n")
    world.put(U(2))
    world.run()
    assert world.node(U(1))["block_reason"] and world.store.edge_rows("ticket") == [] \
        and world.store.edge_rows("cites") == []


# --- C-7 -------------------------------------------------------------------

def test_c7_a_node_behind_another_roles_seat_is_not_in_the_tree():
    nodes = {U(1): N("pm"), U(2): N("arch"), U(3): N()}
    assert graph.role_tree("pm", nodes, e1((U(2), U(1)), (U(3), U(2)))) == {U(1)}
    assert graph.role_tree("arch", nodes, e1((U(2), U(1)), (U(3), U(2)))) == {U(2), U(3)}


def test_c7_a_node_behind_untagged_nodes_is_in_the_tree():
    nodes = {U(1): N("pm"), U(2): N(), U(3): N()}
    assert graph.role_tree("pm", nodes, e1((U(2), U(1)), (U(3), U(2)))) == {U(1), U(2), U(3)}


def test_c7_an_untagged_node_joined_to_two_seats_is_in_both_trees():
    nodes = {U(1): N("pm"), U(2): N("arch"), U(3): N()}
    links = e1((U(3), U(1)), (U(3), U(2)))
    assert U(3) in graph.role_tree("pm", nodes, links) and U(3) in graph.role_tree("arch", nodes, links)
    assert U(2) not in graph.role_tree("pm", nodes, links)


def test_c7_the_e1_walk_goes_both_ways():
    nodes = {U(1): N("pm"), U(2): N()}
    assert graph.role_tree("pm", nodes, e1((U(1), U(2)))) == {U(1), U(2)}   # parent below the seat
    assert graph.role_tree("pm", nodes, e1((U(2), U(1)))) == {U(1), U(2)}   # child above it


def test_c7_twin_is_in_the_pm_tree_in_all_three_phases_and_makes_no_e2(world):
    world.put(U(1), tags=["role:pm1"], created_at=T(1))                          # S
    steps = [["role:pm1"],        # tagging / verifying: T carries the role
             [],                  # rolled back: the role is taken off
             ["role:pm1"]]        # after a switch both carry it
    for tags in steps:
        world.put(U(2), tags=tags, created_at=T(2), relation="fork", parents=[U(1)])
        world.run()
        nodes, e1_rows, _ = world.store.graph_input()
        tree = graph.role_tree("pm1", graph.build_nodes(nodes), [Edge(s, d, "derive") for s, d, _ in e1_rows])
        assert tree == {U(1), U(2)}
        assert rows(world, "succeeds") == set()


# --- C-8 / C-21 / C-25 ------------------------------------------------------

def test_c8_adding_and_removing_a_role_tag_recomputes_e2_without_refetch(world):
    world.put(U(1), tags=["role:r"], created_at=T(1))
    world.put(U(2), tags=[], created_at=T(2))
    world.run()
    assert rows(world, "succeeds") == set()
    world.put(U(2), tags=["role:r"], created_at=T(2))
    world.run()
    assert rows(world, "succeeds") == {(U(2), U(1))} and world.node(U(2))["created_at"] == T(2)
    world.put(U(2), tags=[], created_at=T(2))
    world.run()
    assert rows(world, "succeeds") == set() and world.store.roles_of(U(2)) == set()


def test_c8_a_title_change_that_comes_with_a_role_tag_moves_the_ticket_edge(world):
    world.put(U(1), tags=[], title="old", created_at=T(1))
    world.run()
    world.put(U(1), tags=["role:own/repo-1"], title="own/repo#1", created_at=T(1))
    world.run()
    assert rows(world, "ticket") == {(U(1), "ticket:own/repo#1")}
    world.put(U(1), tags=[], title="plain", created_at=T(1))
    world.run()
    assert rows(world, "ticket") == set()


def test_c8_role_change_makes_the_tree_follow(world):
    world.put(U(1), tags=["role:r"], created_at=T(1))
    world.put(U(2), tags=[], created_at=T(2), parents=[U(1)])
    world.run()

    def tree(role):
        nodes, e1_rows, _ = world.store.graph_input()
        return graph.role_tree(role, graph.build_nodes(nodes), [Edge(s, d, "derive") for s, d, _ in e1_rows])
    assert tree("r") == {U(1), U(2)}
    world.put(U(1), tags=["role:q"], created_at=T(1))
    world.run()
    assert tree("r") == set() and tree("q") == {U(1), U(2)}


def test_c25_every_role_tag_is_stored(world):
    world.put(U(1), tags=["role:b", "role:a", "x:y"], created_at=T(1))
    world.run()
    assert world.store.roles_of(U(1)) == {"a", "b"} and world.node(U(1))["role"] == "a"


def test_c25_e2_runs_in_each_role_group_and_trees_hold_the_node_twice(world):
    world.put(U(1), tags=["role:a"], created_at=T(1))
    world.put(U(2), tags=["role:a", "role:b"], created_at=T(2))
    world.put(U(3), tags=["role:b"], created_at=T(3))
    world.run()
    assert rows(world, "succeeds") == {(U(2), U(1)), (U(3), U(2))}
    nodes, e1_rows, _ = world.store.graph_input()
    built = graph.build_nodes(nodes)
    assert graph.role_tree("a", built, []) == {U(1), U(2)} and graph.role_tree("b", built, []) == {U(2), U(3)}


def test_c25_a_node_with_another_role_as_well_is_still_compliant_for_its_own(world):
    nodes = {U(1): N("a", T(1)), U(2): N(("a", "b")), U(3): N("a", T(3))}
    edges, dropped = succeeds(nodes, e1((U(3), U(2)), (U(2), U(1))))
    assert edges == set() and {d.reason for d in dropped} == {graph.DROP_REDUNDANT}


def test_c25_graph_does_not_read_the_display_role_column(world):
    world.put(U(1), tags=["role:a"], created_at=T(1))
    world.put(U(2), tags=["role:a"], created_at=T(2))
    world.put(U(3), tags=["role:zzz"], created_at=T(3))
    world.run()
    before = _snapshot(world.store)
    world.store.db.execute("UPDATE nodes SET role='bogus'")
    world.store.db.execute("UPDATE nodes SET role=NULL WHERE ulid=?", (U(1),))
    world.now += 1
    indexer.rebuild_edges(world.store, world.now)
    assert _snapshot(world.store) == before
    nodes, _e1, _ = world.store.graph_input()
    assert nodes[U(3)][0] == ("zzz",)


def test_c21_c25_a_node_with_only_role_b_still_gets_created_at_fetched(world):
    world.put(U(1), tags=[], created_at=T(1))
    world.run()
    assert world.node(U(1))["created_at"] is None
    world.put(U(1), tags=["role:b"], created_at=T(1))
    world.run()
    assert world.node(U(1))["created_at"] == T(1) and world.shows(U(1)) == 2


def test_c21_a_node_without_created_at_stays_out_of_e2_while_others_are_unaffected(world):
    world.put(U(1), tags=["role:r"], created_at=T(1))
    world.put(U(2), tags=["role:r"], created_at=None)
    world.put(U(3), tags=["role:r"], created_at=T(3))
    world.run()
    assert world.node(U(2))["state"] == "unindexed"
    assert rows(world, "succeeds") == {(U(3), U(1))}
    world.put(U(2), tags=["role:r"], created_at=T(2))
    world.run()
    assert rows(world, "succeeds") == {(U(2), U(1)), (U(3), U(2))}


# --- lifecycle and C-D5 with roles -------------------------------------------

def test_deleted_nodes_leave_the_graph_and_come_back(world):
    world.put(U(1), tags=["role:r"], created_at=T(1))
    world.put(U(2), tags=["role:r"], created_at=T(2))
    world.put(U(3), tags=["role:r"], created_at=T(3))
    world.run()
    world.drop(U(2))
    world.run()
    assert rows(world, "succeeds") == {(U(3), U(1))}
    world.put(U(2), tags=["role:r"], created_at=T(2))
    world.run()
    assert rows(world, "succeeds") == {(U(2), U(1)), (U(3), U(2))}


def test_purged_node_takes_all_its_rows_along(world):
    world.put(U(1), f"owner/repo#1 agora:{U(2)}\n", tags=["role:r"], created_at=T(1), parents=[U(2)])
    world.put(U(2), tags=["role:r"], created_at=T(2))
    world.run()
    world.drop(U(1))
    world.run()
    world.now += indexer.RETENTION_S + 1
    world.run()
    assert world.node(U(1)) is None
    db = world.store.db
    assert db.execute("SELECT COUNT(*) FROM edges WHERE src=? OR dst=?", (U(1), U(1))).fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM refs WHERE src=?", (U(1),)).fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM node_roles WHERE ulid=?", (U(1),)).fetchone()[0] == 0


def test_blocked_node_keeps_only_clean_roles_and_still_takes_part_in_e2(world):
    secret = "sk" + "-ant-" + "b" * 40
    world.put(U(1), tags=["role:r"], created_at=T(1))
    world.put(U(2), f"key {secret}\n", tags=["role:r", "role:" + secret], created_at=T(2))
    world.run()
    assert world.node(U(2))["block_reason"] and world.store.roles_of(U(2)) == {"r"}
    assert rows(world, "succeeds") == {(U(2), U(1))}


# --- C-23 --------------------------------------------------------------------

def test_c23_a_version_2_index_file_is_rebuilt_with_the_new_tables(world, monkeypatch):
    assert store.SCHEMA_VERSION >= 3
    world.put(U(1), tags=["role:r"], created_at=T(1))
    world.run()
    world.store.db.execute("DROP TABLE node_roles")
    world.store.db.execute("UPDATE meta SET value='2' WHERE key='schema_version'")
    world.store.close()
    reopened = store.Store(world.state)
    assert reopened.node(U(1)) is None and reopened.roles_of(U(1)) == set()
    indexer.run_index(reopened, world.cli, scope=Scope.all(), now=lambda: world.now)
    assert reopened.roles_of(U(1)) == {"r"}
    reopened.close()
    world.store = store.Store(world.state)


def test_c21_created_at_missing_still_aligns_node_roles_with_the_header(world):
    world.put(U(1), tags=["role:r1"])
    world.run()
    assert world.store.roles_of(U(1)) == {"r1"}
    world.put(U(1), "changed body\n", tags=["role:r2"], created_at=None)
    world.run()
    assert world.node(U(1))["note"] == "created_at_missing"
    assert world.store.roles_of(U(1)) == {"r2"}
