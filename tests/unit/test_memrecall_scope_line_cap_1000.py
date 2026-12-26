"""Cap length of the memrecall scope header line (#1000, C-1000-1..5). Fake data only."""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import re

import pytest

from memrecall import cli, retrieve, store
from _memrecall_world import world  # noqa: F401


def U(n: int) -> str:
    return f"01JA{n:022d}"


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


_TRUNCATED_RE = re.compile(
    r"^索引範圍：(.+),…（共 (\d+) 項，只列 (\d+) 項；全部見 memrecall status）"
    r"（範圍外的 session 不在索引裡；空結果不代表全庫沒有相關）$"
)


def _legacy_scope_line(index_scope: str) -> str:
    return f"索引範圍：{index_scope}（範圍外的 session 不在索引裡；空結果不代表全庫沒有相關）"


def test_c1000_1_within_200_chars_unchanged():
    exact_200 = "role:" + "a" * 195
    assert len(exact_200) == 200
    for s in ("role:r1", f"ulid:{U(1)}", f"role:r1,ulid:{U(1)}", exact_200):
        assert len(s) <= 200
        assert retrieve.scope_line(s) == _legacy_scope_line(s)


def test_c1000_2_over_200_chars_format_and_prefix():
    items = [f"ulid:{U(n)}" for n in range(1, 20)]
    scope = ",".join(items)
    assert len(scope) > 200
    line = retrieve.scope_line(scope)
    m = _TRUNCATED_RE.match(line)
    assert m, f"unexpected format: {line!r}"
    kept, total_s, shown_s = m.group(1), int(m.group(2)), int(m.group(3))
    assert len(kept) <= 200
    kept_items = kept.split(",")
    assert kept_items == items[:shown_s]
    assert total_s == len(items)
    assert shown_s == len(kept_items)
    assert shown_s < total_s
    # Cannot fit one more whole item without exceeding 200 chars
    assert len(",".join(items[:shown_s + 1])) > 200


def test_c1000_2_whole_items_filling_exactly_200_chars_are_kept():
    items = ["role:" + "a" * 95, "role:" + "b" * 94, "role:c"]
    prefix = ",".join(items[:2])
    assert len(prefix) == 200
    match = _TRUNCATED_RE.fullmatch(retrieve.scope_line(",".join(items)))
    assert match
    assert match.groups() == (prefix, "3", "2")


def test_c1000_3_token_cap_1000_ulids_and_3_long_roles():
    ulids_1000 = ",".join(f"ulid:{U(n)}" for n in range(1, 1001))
    long_roles = ",".join(f"role:{c * 128}" for c in ("a", "b", "c"))
    for s in (ulids_1000, long_roles):
        assert retrieve.tokens_of(retrieve.scope_line(s)) <= 110


def test_c1000_4_find_with_1000_ulids_returns_hits_within_budget(world, q):
    for n in range(1, 6):
        world.put(U(n), f"needle {n}\n", tags=("role:r1",))
    world.run()
    scope = ",".join(f"ulid:{U(n)}" for n in range(1, 1001))
    world.store.set_meta(store.SCOPE_META, scope)
    out = q("find", "needle")
    data = json.loads(q("find", "needle", "--json"))
    assert data["results"]
    assert retrieve.tokens_of(out) <= 1500
    assert out.splitlines()[0] == retrieve.scope_line(scope)


def test_c1000_5_json_keeps_full_scope_and_neighbors_uses_same_line(world, q):
    world.put(U(1), "needle alpha\n", tags=("role:r1",))
    world.put(U(2), "needle beta\n", tags=("role:r1",))
    world.run()
    scope = ",".join(f"ulid:{U(n)}" for n in range(1, 1001))
    world.store.set_meta(store.SCOPE_META, scope)
    data = json.loads(q("find", "needle", "--json"))
    assert data["index_scope"] == scope
    nb_out = q("neighbors", U(1))
    assert nb_out.splitlines()[0] == retrieve.scope_line(scope)
