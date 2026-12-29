"""`find` / `status` say how many sessions are blocked and not indexed (#925 B3, C-925-B8). Fake data only."""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import sys
from types import SimpleNamespace

import pytest

from memrecall import cli, retrieve, store
from memrecall.scope import parse_canonical
from _memrecall_world import world  # noqa: F401


def U(n: int) -> str:
    return f"01JA{n:022d}"


def secret() -> str:
    return "sk" + "-ant-" + "Ab1" * 14          # never a complete pattern in this file


LINE = "blocked-not-indexed 2（因疑似憑證未索引全文，結果可能不含它們；見 status）"
STATUS_LINE = "blocked-not-indexed 2（因疑似憑證未索引全文，結果可能不含它們）"
SCOPED_LINE = "blocked-not-indexed 1（全索引計，不分範圍；因疑似憑證未索引全文，結果可能不含它們；見 status）"
SCOPED_STATUS_LINE = "blocked-not-indexed 1（全索引計，不分範圍；因疑似憑證未索引全文，結果可能不含它們）"
NO_HIT_BLOCKED = "沒有相關結果（索引可用，但有 session 未索引全文，不能據此認定沒有相關；這不是記憶層故障）"
SCOPED_NO_HIT = ("沒有相關結果（索引可用，但有 session 未索引全文（全索引計，不分範圍），不能據此認定沒有相關；"
                 "這不是記憶層故障）")
NO_HIT = "沒有相關結果（索引可用，查詢沒有命中；這不是記憶層故障）"


@pytest.fixture
def q(world, monkeypatch, capsys):
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))
    monkeypatch.setenv("MEMRECALL_AGORA_CMD", f"{sys.executable} {world.cli.cmd[1]}")
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=lambda: world.now, monotonic=lambda: 0))

    def run(*args):
        capsys.readouterr()
        code = cli.main(list(args))
        out, err = capsys.readouterr()
        assert code == 0, err
        return out
    return run


def build(world, blocked: bool):
    world.put(U(1), f"needle alpha, see agora:{U(2)}\n", title="T1")
    world.put(U(2), "second body\n", title="T2")
    if blocked:
        world.put(U(8), f"needle {secret()}\n", title="hidden eight")
        world.put(U(9), f"other {secret()}\n", title="hidden nine")
    world.run()


def entry(world, n: int, ulid: str, title: str, why: str, snippet: str) -> str:
    return (f"{n}. {ulid} [session] {title}\n   why: {why}\n"
            f"   body_sha256: {world.node(ulid)['body_sha256']}\n"
            f"   snippet: {snippet}\n   取回: agora show session {ulid}\n")


def result(world, ulid: str, title: str, why: str, snippet: str) -> dict:
    return {"ulid": ulid, "ulids": [ulid], "title": title, "kind": "session", "why": why, "snippet": snippet,
            "body_sha256": world.node(ulid)["body_sha256"], "blocked": False, "hint": f"agora show session {ulid}"}


def doc(results: list, **extra) -> str:
    return json.dumps({"index": "索引完整", "incomplete": False, "notice": retrieve.NOTICE, "index_scope": "all",
                       "scoped": False, "cut": 0, **extra, "results": results},
                      ensure_ascii=False, indent=2) + "\n"


def status_text(world, *, nodes: int, blocked: int, extra: str = "") -> str:
    return (f"索引完整\n{extra}nodes: {nodes}\nunindexed_count: 0\nblocked_count: {blocked}\ndeleted_count: 0\n"
            f"last_run_at: {world.store.get_meta('last_run_at')}\nlast_run_ok: 1\n"
            "index_scope: all\nindex_scope_rule: -\n"
            "last_success all: 1970-01-12T13:46:40Z\nfreshness: 落後 0；只看本機，看不到還沒同步到本機的 session\n")


def test_nothing_blocked_every_output_is_byte_for_byte_what_it_was(world, q):
    build(world, blocked=False)
    s1, s2 = f"needle alpha, see agora:{U(2)}", "second body"
    w2 = f"via cites from {U(1)}"
    assert q("find", "needle") == (retrieve.NOTICE + "\n" + entry(world, 1, U(1), "T1", "fts", s1)
                                   + entry(world, 2, U(2), "T2", w2, s2))
    assert q("find", "needle", "--json") == doc([result(world, U(1), "T1", "fts", s1),
                                                 result(world, U(2), "T2", w2, s2)])
    assert q("find", "zzz-nothing") == f"{retrieve.NOTICE}\n{NO_HIT}\n"
    assert q("find", "zzz-nothing", "--json") == doc([])
    assert q("status") == status_text(world, nodes=2, blocked=0)


def test_blocked_find_text_gives_the_count_and_nothing_about_the_sessions(world, q):
    build(world, blocked=True)
    out = q("find", "needle")
    assert out.startswith(f"{LINE}\n{retrieve.NOTICE}\n1. {U(1)} ")
    assert out.count("blocked-not-indexed") == 1
    assert U(8) not in out and U(9) not in out and "hidden" not in out


def test_blocked_find_with_no_hit_does_not_conclude_nothing_matched(world, q):
    build(world, blocked=True)
    assert q("find", "zzz-nothing") == (f"{LINE}\n{retrieve.NOTICE}\n"
                                        "沒有相關結果（索引可用，但有 session 未索引全文，不能據此認定沒有相關；這不是記憶層故障）\n")


def test_blocked_find_json_has_the_count(world, q):
    build(world, blocked=True)
    out = q("find", "zzz-nothing", "--json")
    assert out == doc([], blocked_count=2)


def test_blocked_count_is_said_for_a_from_that_is_not_indexed(world, q):
    build(world, blocked=True)
    out = q("find", "needle", "--from", U(77))
    assert out.splitlines()[:3] == [retrieve.from_missing_line(U(77)), LINE, retrieve.NOTICE]
    assert json.loads(q("find", "needle", "--from", U(77), "--json"))["blocked_count"] == 2


def test_blocked_line_goes_before_the_scope_line(world, q):
    build(world, blocked=True)
    world.store.set_meta(store.SCOPE_META, f"ulid:{U(1)}")
    lines = q("find", "needle").splitlines()
    assert lines[0] == SCOPED_LINE.replace(" 1（", " 2（")
    assert lines[1].startswith("索引範圍：") and lines[2] == retrieve.NOTICE


def test_blocked_status_has_one_more_line_under_the_header(world, q):
    build(world, blocked=True)
    assert q("status") == status_text(world, nodes=4, blocked=2, extra=STATUS_LINE + "\n")


def test_blocked_neighbors_is_unchanged(world, q):
    build(world, blocked=True)
    why = f"via cites from {U(1)}"
    assert q("neighbors", U(1)) == retrieve.NOTICE + "\n" + entry(world, 1, U(2), "T2", why, "second body")
    assert q("neighbors", U(1), "--json") == doc([result(world, U(2), "T2", why, "second body")])


@pytest.mark.parametrize("extra", [(), ("--scope", "role", "--role", "r1")])
def test_blocked_line_counts_against_max_tokens(world, q, extra):
    for n in range(1, 9):
        world.put(U(n), f"needle {n} " + "word " * 120 + "\n", title=f"title {n}", tags=("role:r1",))
    world.put(U(20), f"{secret()}\n")
    world.run()
    for budget in range(200, 601):
        out = q("find", "needle", *extra, "--limit", "8", "--max-tokens", str(budget))
        assert out.startswith("blocked-not-indexed 1（") and retrieve.tokens_of(out) <= budget, budget


def test_blocked_in_a_scoped_index_says_the_count_ignores_the_range(world, q):
    world.put(U(1), "needle alpha\n", title="T1", tags=("role:r1",))
    world.put(U(8), f"{secret()}\n", tags=("role:r1",))
    world.run(scope=parse_canonical("role:r1"))
    world.store.set_meta(store.SCOPE_META, "role:r1")      # the CLI records it when it opens the store
    head = f"{SCOPED_LINE}\n{retrieve.scope_line('role:r1')}\n{retrieve.NOTICE}\n"
    for extra in ((), ("--scope", "role", "--role", "r1")):
        assert q("find", "zzz-nothing", *extra) == f"{head}{SCOPED_NO_HIT}\n"
        assert q("find", "needle", *extra).startswith(f"{head}1. {U(1)} ")
        assert json.loads(q("find", "zzz-nothing", *extra, "--json"))["blocked_count"] == 1
    assert q("status").splitlines()[1] == SCOPED_STATUS_LINE


def test_blocked_find_by_role_on_a_whole_index_says_the_count_ignores_the_range(world, q):
    world.put(U(1), "needle alpha\n", title="T1", tags=("role:r1",))
    world.put(U(8), f"{secret()}\n")
    world.run()
    head = f"{SCOPED_LINE}\n{retrieve.NOTICE}\n"
    role = ("--scope", "role", "--role", "r2")
    assert q("find", "zzz-nothing", *role) == f"{head}{SCOPED_NO_HIT}\n"
    assert q("find", "needle", "--scope", "role", "--role", "r1").startswith(f"{head}1. {U(1)} ")
    assert json.loads(q("find", "zzz-nothing", *role, "--json"))["blocked_count"] == 1
    assert "全索引計" not in q("find", "zzz-nothing") + q("find", "needle") + q("status")


def test_nothing_blocked_find_by_role_is_unchanged(world, q):
    world.put(U(1), "needle alpha\n", title="T1", tags=("role:r1",))
    world.run()
    assert q("find", "zzz-nothing", "--scope", "role", "--role", "r1") == f"{retrieve.NOTICE}\n{NO_HIT}\n"


def test_a_deleted_session_that_was_blocked_is_not_counted(world, q):
    build(world, blocked=True)
    world.drop(U(9))
    world.run()
    gone = world.node(U(9))
    assert gone["state"] == "deleted" and gone["block_reason"] is not None
    assert q("find", "needle").startswith("blocked-not-indexed 1（")
    assert json.loads(q("find", "needle", "--json"))["blocked_count"] == 1
    status = q("status").splitlines()
    assert status[1].startswith("blocked-not-indexed 1（") and "blocked_count: 1" in status


@pytest.mark.parametrize("index", ["all", "role:r1"])
@pytest.mark.parametrize("blocked", [False, True])
@pytest.mark.parametrize("incomplete", [False, True])
def test_no_budget_is_ever_exceeded(world, q, incomplete, blocked, index):
    for n in range(1, 9):
        world.put(U(n), f"needle {n} " + "word " * (3 * n) + "\n", title="t" * n, tags=("role:r1",))
    if incomplete:
        world.put(U(19), "needle unread\n", tags=("role:r1",), show_exit=1)
    if blocked:
        world.put(U(20), f"{secret()}\n", tags=("role:r1",))
    world.run(scope=parse_canonical(index))
    world.store.set_meta(store.SCOPE_META, index)
    over = []
    for extra in ((), ("--scope", "role", "--role", "r1")):
        for text in ("needle", "zzz-nothing"):
            for limit in (1, 8):
                for budget in range(200, 401):
                    out = q("find", text, *extra, "--limit", str(limit), "--max-tokens", str(budget))
                    assert out.startswith(retrieve.INDEX_INCOMPLETE) == incomplete
                    if retrieve.tokens_of(out) > budget:
                        over.append((text, extra, limit, budget, retrieve.tokens_of(out)))
    assert not over


@pytest.mark.parametrize("incomplete", [False, True])
def test_every_entry_dropped_for_max_tokens_is_counted(world, q, monkeypatch, incomplete):
    for n in range(1, 9):
        world.put(U(n), f"needle {n} " + "word " * (3 * n) + "\n", title="t" * n)
    if incomplete:
        world.put(U(19), "needle unread\n", show_exit=1)
    world.put(U(20), f"{secret()}\n")
    world.run()
    estimated = []                      # entries `_truncate` kept, before the convergence loop in `find`
    truncate = retrieve.FtsGraph._truncate

    def spy(self, *args):
        found = truncate(self, *args)
        estimated.append(len(found.hits))
        return found
    monkeypatch.setattr(retrieve.FtsGraph, "_truncate", spy)
    args = ("find", "needle", "--limit", "8", "--max-tokens")
    total = len(json.loads(q(*args, "100000", "--json"))["results"])
    assert total == 8
    fired = 0
    for budget in range(200, 401):
        out = q(*args, str(budget))
        got = json.loads(q(*args, str(budget), "--json"))
        assert got["incomplete"] == incomplete and got["blocked_count"] == 1, budget
        shown = sum(line.split(" ")[1:2] == [U(n)] for line in out.splitlines() for n in range(1, 9))
        omitted = [line for line in out.splitlines() if line.startswith("（因 --max-tokens")]
        assert omitted == ([retrieve.cut_line(total - shown)] if shown < total else []), budget
        assert (len(got["results"]), got["cut"]) == (shown, total - shown), budget
        fired += shown < estimated[-1]
    assert fired                        # otherwise this range no longer exercises the loop


def test_c939_2_and_4_oversized_fixed_lines(world, q):
    for n in range(1, 6):
        world.put(U(n), f"needle {n}\n", tags=("role:r1",))
    world.put(U(19), "unread\n", tags=("role:r1",), show_exit=1)
    world.put(U(20), secret(), tags=("role:r1",))
    world.run()
    scope = ",".join(f"ulid:{U(n)}" for n in range(1, 41))
    world.store.set_meta(store.SCOPE_META, scope)
    hits = [retrieve.Hit(ulid=U(n), ulids=(U(n),), kind="s", title=f"t{n}", why="w",
                         body_sha256="a", snippet=f"needle {n}", hint="") for n in range(1, 6)]
    graph = retrieve.FtsGraph(world.store)
    found = graph._truncate(hits, retrieve.Query(text="needle", max_tokens=100), blocked=1)
    found = retrieve.Found(hits=found.hits, incomplete=found.incomplete, cut=found.cut,
                           index_scope=scope, blocked_count=1)
    out = retrieve.render_text(found)
    expected = "\n".join([
        retrieve.INDEX_INCOMPLETE,
        SCOPED_LINE,
        retrieve.scope_line(scope),
        retrieve.NOTICE,
        retrieve.cut_line(5),
    ]) + "\n"
    assert retrieve.tokens_of(expected) > 100
    assert out == expected
    assert found.hits == () and found.cut == 5


def test_c939_4_cli_all_hits_cut(world, q):
    for n in range(1, 6):
        world.put(U(n), f"needle {n}\n", tags=("role:r1",))
    world.put(U(19), "unread\n", tags=("role:r1",), show_exit=1)
    world.put(U(20), secret(), tags=("role:r1",))
    world.run()
    scope = ",".join(f"ulid:{U(n)}" for n in range(1, 41))
    world.store.set_meta(store.SCOPE_META, scope)
    out = q("find", "needle", "--max-tokens", "200")
    data = json.loads(q("find", "needle", "--max-tokens", "200", "--json"))
    assert out == "\n".join([retrieve.INDEX_INCOMPLETE, SCOPED_LINE, retrieve.scope_line(scope),
                             retrieve.NOTICE, retrieve.cut_line(5)]) + "\n"
    assert data["results"] == [] and data["cut"] == 5


def test_c939_2_no_hits_fixed_lines_over_budget(world, q):
    world.put(U(19), "unread\n", tags=("role:r1",), show_exit=1)
    world.put(U(20), secret(), tags=("role:r1",))
    world.run(scope=parse_canonical("role:r1"))
    world.store.set_meta(store.SCOPE_META, "role:r1")
    args = ("find", "zzz-nothing", "--scope", "role", "--role", "r1", "--from", U(77), "--max-tokens", "200")
    out = q(*args)
    expected = "\n".join([retrieve.INDEX_INCOMPLETE, retrieve.from_missing_line(U(77)), SCOPED_LINE, retrieve.scope_line("role:r1"), retrieve.NOTICE, "查詢沒有命中；索引可能缺漏，不能據此認定沒有相關結果（但有 session 未索引全文（全索引計，不分範圍），不能據此認定沒有相關；這不是記憶層故障）"]) + "\n"
    assert retrieve.tokens_of(expected) > 200 and out == expected
    assert json.loads(q(*args, "--json"))["results"] == []


def test_c939_3_one_token_over_shortens_last_snippet(world, q, monkeypatch):
    for n in range(1, 9):
        world.put(U(n), f"needle {n} " + "word " * (3 * n), title="t" * n)
    world.put(U(19), "unread", show_exit=1)
    world.run()
    original = retrieve.FtsGraph._truncate
    captured = []
    def spy(self, *args):
        found = original(self, *args)
        captured.append(found)
        return found
    monkeypatch.setattr(retrieve.FtsGraph, "_truncate", spy)
    exercised = False
    for budget in range(200, 401):
        out = q("find", "needle", "--limit", "8", "--max-tokens", str(budget))
        before = captured[-1]
        if before.hits and before.hits[-1].snippet and retrieve.tokens_of(retrieve.render_text(before)) == budget + 1:
            data = json.loads(q("find", "needle", "--limit", "8", "--max-tokens", str(budget), "--json"))
            assert len(data["results"]) == len(before.hits)
            assert len(data["results"][-1]["snippet"]) < len(before.hits[-1].snippet)
            assert retrieve.tokens_of(out) <= budget
            exercised = True
            break
    assert exercised


def test_c939_5_no_hits_without_cut_keeps_no_hit_line(world, q):
    world.run()
    assert q("find", "zzz-nothing") == f"{retrieve.NOTICE}\n{NO_HIT}\n"


def test_c939_6_unchanged_when_full_output_fits(world, q):
    build(world, blocked=False)
    full = q("find", "needle", "--max-tokens", "100000")
    for budget in (500, 1500, 2000):
        assert retrieve.tokens_of(full) <= budget
        assert q("find", "needle", "--max-tokens", str(budget)) == full


def test_c939_7_json_and_text_match_at_budget_boundaries(world, q):
    for n in range(1, 9):
        world.put(U(n), f"needle {n} " + "word " * (3 * n), title="t" * n)
    world.put(U(19), "unread", show_exit=1)
    world.run()
    for budget in range(200, 401):
        args = ("find", "needle", "--limit", "8", "--max-tokens", str(budget))
        out = q(*args)
        data = json.loads(q(*args, "--json"))
        for i, hit in enumerate(data["results"], 1):
            assert f"{i}. {hit['ulid']} " in out
            if hit["snippet"]:
                assert f"   snippet: {hit['snippet']}\n" in out
        assert sum(line[:1].isdigit() and ". " in line for line in out.splitlines()) == len(data["results"])
        assert (retrieve.cut_line(data["cut"]) in out) == bool(data["cut"])
