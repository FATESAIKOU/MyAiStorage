"""memrecall queries: FtsGraph, `find`, `neighbors` (#738 PR-3).

Each test names the contract it guards (C-n of docs/design-notes/738-memrecall.md, or the
PR-3 carry-overs ①-⑤ of the brief).
"""

from __future__ import annotations
import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)



from memrecall import graph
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
