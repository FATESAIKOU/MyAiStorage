"""`find` / `status` say how many sessions are blocked and not indexed (#925 B3, C-925-B8). Fake data only."""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json

import pytest

from memrecall import cli, retrieve, store
from _memrecall_world import world  # noqa: F401


def U(n: int) -> str:
    return f"01JA{n:022d}"


def secret() -> str:
    return "sk" + "-ant-" + "Ab1" * 14          # never a complete pattern in this file


LINE = "blocked-not-indexed 2（因疑似憑證未索引全文，結果可能不含它們；見 status）"
STATUS_LINE = "blocked-not-indexed 2（因疑似憑證未索引全文，結果可能不含它們）"
NO_HIT = "沒有相關結果（索引可用，查詢沒有命中；這不是記憶層故障）"


@pytest.fixture
def q(world, monkeypatch, capsys):
    monkeypatch.setenv("MEMRECALL_STATE_DIR", str(world.state))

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
            "index_scope: all\nindex_scope_rule: -\n")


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
    assert lines[0] == LINE and lines[1].startswith("索引範圍：") and lines[2] == retrieve.NOTICE


def test_blocked_status_has_one_more_line_under_the_header(world, q):
    build(world, blocked=True)
    assert q("status") == status_text(world, nodes=4, blocked=2, extra=STATUS_LINE + "\n")


def test_blocked_neighbors_is_unchanged(world, q):
    build(world, blocked=True)
    why = f"via cites from {U(1)}"
    assert q("neighbors", U(1)) == retrieve.NOTICE + "\n" + entry(world, 1, U(2), "T2", why, "second body")
    assert q("neighbors", U(1), "--json") == doc([result(world, U(2), "T2", why, "second body")])


def test_blocked_line_counts_against_max_tokens(world, q):
    for n in range(1, 9):
        world.put(U(n), f"needle {n} " + "word " * 120 + "\n", title=f"title {n}")
    world.put(U(20), f"{secret()}\n")
    world.run()
    for budget in range(200, 601):
        out = q("find", "needle", "--limit", "8", "--max-tokens", str(budget))
        assert out.startswith("blocked-not-indexed 1（") and retrieve.tokens_of(out) <= budget, budget
