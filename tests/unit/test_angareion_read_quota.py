# #767: fewer GitHub requests per `read`, with no message lost or repeated. Fake transport only
# (it counts requests and answers 304 to a matching If-None-Match); no real GitHub.

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

# These existing contracts intentionally exercise from-start mode.
import pytest


@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")


from angareion.backend import RetiredPage, Target
from test_angareion_read_quota_probe import ME, World, at, ent


def _rolled_world(tmp_path):
    """One channel rolled over 30 minutes before its messages: the retired page is inside the 48h read grace."""
    rolled = ent(200, "general", RetiredPage(issue=100, until=at(-30), side=False))
    w = World(tmp_path, [rolled])
    for i in range(5):
        w.post(100, i)
        w.post(200, i + 0.5)
    return w


def _texts(batch) -> list[str]:
    return [m.content for m in batch.messages]


def test_a_rolled_over_channel_is_304_on_every_page_once_confirmed(tmp_path):
    w = _rolled_world(tmp_path)
    first = w.read(Target(channel="general"))
    assert len(first.messages) == 10
    w.read(Target(channel="general"))  # the confirming read
    n, n304, batch = w.count(lambda: [w.read(Target(channel="general")) for _ in range(10)])
    assert n == 20  # two pages, ten reads
    assert n304 == 20  # before #767: 0 (every page was unconditional)
    assert all(b.messages == [] for b in batch)


def test_to_me_reads_across_channels_with_a_retired_page_are_all_304(tmp_path):
    w = _rolled_world(tmp_path)
    w.read(Target(recipient=ME))
    w.read(Target(recipient=ME))
    n, n304, _ = w.count(lambda: [w.read(Target(recipient=ME)) for _ in range(10)])
    assert (n, n304) == (20, 20)


def test_a_new_message_on_either_page_is_still_read_once(tmp_path):
    w = _rolled_world(tmp_path)
    w.read(Target(channel="general"))
    w.read(Target(channel="general"))
    w.post(100, 40, "late-retired")  # a late write to the retired page
    assert _texts(w.read(Target(channel="general"))) == ["late-retired11"]
    w.post(200, 41, "current")
    assert _texts(w.read(Target(channel="general"))) == ["current12"]
    assert w.read(Target(channel="general")).messages == []
    n, n304, _ = w.count(lambda: w.read(Target(channel="general")))
    assert (n, n304) == (2, 2)


def test_messages_across_the_page_boundary_are_neither_lost_nor_repeated(tmp_path):
    w = _rolled_world(tmp_path)
    seen = _texts(w.read(Target(channel="general")))
    for round_ in range(6):
        issue = 100 if round_ % 2 == 0 else 200
        w.post(issue, 50 + round_ * 2, f"r{round_}-")
        seen += _texts(w.read(Target(channel="general")))
        seen += _texts(w.read(Target(channel="general")))  # the quiet read that may be a 304
    assert len(seen) == len(set(seen)) == 16


def test_a_first_read_costs_one_request_per_listing_page_and_the_next_one_request(tmp_path):
    w = World(tmp_path, [ent(1)])
    for i in range(250):
        w.post(1, i * 0.1)
    n, _, first = w.count(lambda: w.read(Target(channel="general")))
    assert n == 3 and len(first.messages) == 250
    n, _, second = w.count(lambda: w.read(Target(channel="general")))
    assert n == 1 and second.messages == []


def test_a_multi_listing_page_window_is_never_answered_by_a_304(tmp_path):
    """The ETag speaks for listing page 1 alone: a 304 there could hide a comment that landed on page 2."""
    w = World(tmp_path, [ent(1)])
    for _ in range(250):
        w.post(1, 0.0)
    w.read(Target(channel="general"))
    n, n304, _ = w.count(lambda: [w.read(Target(channel="general")) for _ in range(3)])
    assert n304 == 0 and n == 9
    w.post(1, 5.0, "tail")
    assert _texts(w.read(Target(channel="general")))[-1:] == ["tail251"]
