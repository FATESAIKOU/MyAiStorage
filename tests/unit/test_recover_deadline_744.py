"""#744 PR-B: the recovery of interrupted continues shares a read command's deadline (C-21, C-20)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import time

import pytest

from agora import cli, deadline as dl, store
from _deadline_744_world import (DEADLINE_RE, budget, calls, machine_state, marker_lines, run, slow, tree,  # noqa: F401
                                 world, env)

LIST = "--fast-list"
LOOK = "gdrive:sessions/"            # a directed look; the whole listing has no slash after `sessions`
ULID_X = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


def _id(ulid):
    return f"agora:{ulid}"


def _pending(paths, target_ulid):
    paths.pending.mkdir(parents=True, exist_ok=True)
    f = paths.pending / f"{target_ulid}.json"
    f.write_text(json.dumps({"agora_id": _id(target_ulid), "agent": "opencode", "dir": "/tmp",
                             "agent_session_id": "ses_x", "parent": {"id": _id(target_ulid), "raw_md5": None}}),
                 encoding="utf-8")
    return f


@pytest.fixture
def quiet_agent(monkeypatch):
    """Nothing new to collect: the recovery is only about where the write would go."""
    monkeypatch.setattr(cli, "_collect_new", lambda run_, agent: None)
    monkeypatch.setattr(cli, "load_agent", lambda name: object())


@pytest.fixture
def final_writes(monkeypatch):
    seen = []
    real = cli._final_write

    def spy(run_, agent):
        seen.append(run_)
        return real(run_, agent)

    monkeypatch.setattr(cli, "_final_write", spy)
    return seen


# ---- (1a) a recovery that needs a sync cannot eat the command's budget ---------------------

def test_c21_1a_show_returns_in_budget_when_the_recovery_sync_hangs_local_id(world, env, monkeypatch, run,
                                                                           quiet_agent, final_writes):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    pend = _pending(paths, ULID_X)                        # target not in the index: the recovery syncs
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 2)
    t0 = time.monotonic()
    code, out, err = run("show", "session", _id(ulid))
    assert time.monotonic() - t0 < 7
    assert code == 0 and ulid in out
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]) and marks[0].startswith("agora-deadline show "), marks
    assert pend.exists() and pend.name == f"{ULID_X}.json"
    assert f"補存延後：{ULID_X}" in err
    assert sum(1 for c in calls(env) if LIST in c) == 1           # one hung listing, nothing after the budget


def test_c21_1a_unknown_id_is_exit_11(world, env, monkeypatch, run, quiet_agent):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    pend = _pending(paths, ULID_X)
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 2)
    code, out, err = run("show", "session", _id(ulid))
    assert code == cli.EXIT_DEADLINE and out == "" and pend.exists()


def test_c21_2_search_strict_has_the_same_budget(world, env, monkeypatch, run, quiet_agent):
    world(1, local=True)
    paths = store.Paths.from_env()
    pend = _pending(paths, ULID_X)
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 2)
    t0 = time.monotonic()
    code, out, err = run("search", "session", "--strict")
    assert time.monotonic() - t0 < 7
    assert code == cli.EXIT_DEADLINE and out == "" and pend.exists()
    marks = marker_lines(err)
    assert len(marks) == 1 and marks[0].startswith("agora-deadline search-strict "), marks


# ---- (1b) records whose targets are still indexed go through the cloud look ---------------

def test_c21_1b_two_records_the_second_is_not_even_tried(world, env, monkeypatch, run, quiet_agent, final_writes):
    a, b, c = world(3, local=True)
    paths = store.Paths.from_env()
    pa, pb = _pending(paths, a), _pending(paths, b)
    slow(monkeypatch, LOOK, 8)
    budget(monkeypatch, 2)
    t0 = time.monotonic()
    code, out, err = run("show", "session", _id(c))
    assert time.monotonic() - t0 < 7
    assert code == 0 and c in out
    assert pa.exists() and pb.exists()
    assert len(final_writes) == 1                            # the second record never reached `_final_write`
    assert err.count("補存延後") == 2
    assert [x for x in marker_lines(err) if x.startswith("agora-deadline")] and len(marker_lines(err)) == 1
    assert sum(1 for c_ in calls(env) if LOOK in " ".join(c_)) == 1


def test_c21_1b_prime_a_final_write_look_timeout_writes_nothing(world, env, monkeypatch):
    """`_lost_in_cloud` out of budget: no write, no outbox entry, the pending record stays (B class)."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    slow(monkeypatch, LOOK, 8)
    drive_before = tree(env / "agora")
    run_ = cli._Run(paths, {"agora_id": _id(ulid), "agent": "opencode", "dir": "/tmp", "agent_session_id": "s",
                            "parent": {"id": _id(ulid), "raw_md5": None}}, deadline=dl.Deadline(1.0))
    monkeypatch.setattr(cli, "_save", lambda *a, **k: pytest.fail("a write was attempted"))
    with pytest.raises(store.DeadlineExceeded):
        cli._write_target(paths, run_, check_drive=True)
    assert store.outbox_count(paths) == 0 and tree(env / "agora") == drive_before


# ---- (1c) the settle wait is part of the budget --------------------------------------------

class _Time:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, s):
        self.now += s


@pytest.mark.parametrize("remaining,expected", [(0.5, 0.5), (None, 15.0), (100.0, 15.0)])
def test_c21_1c_wait_target_settled_is_bounded_by_the_remaining_budget(world, env, monkeypatch, remaining, expected):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    fake = _Time()
    monkeypatch.setattr(cli, "time", fake)
    # #1011: the wait looks at the entries as they lie (`outbox_folders`, no repair), not `waiting_ulids`.
    monkeypatch.setattr(store, "outbox_folders", lambda p: {ulid: p.outbox / ulid})
    monkeypatch.setattr(store, "uploader_is_running", lambda p: True)       # it never finishes
    clock = _Time()
    deadline = None if remaining is None else dl.Deadline(remaining, clock=lambda: 0.0)
    run_ = cli._Run(paths, {"agora_id": _id(ulid), "agent": "opencode", "dir": "/tmp", "agent_session_id": "s",
                            "parent": {"id": _id(ulid), "raw_md5": None}}, deadline=deadline)
    cli._wait_target_settled(paths, run_)
    assert expected <= fake.now <= expected + 0.2


# ---- (1e)/(4) the others keep the old behaviour --------------------------------------------

@pytest.mark.parametrize("argv_of", [
    lambda u: ("pull", "session", _id(u)),
    lambda u: ("fork", "session", _id(u)),
    lambda u: ("edit", "session", _id(u), "--add-tag", "t"),
    lambda u: ("search", "session"),
    lambda u: ("show", "session", _id(u), "--no-sync"),
], ids=["pull", "fork", "edit", "search", "show-no-sync"])
def test_c21_other_commands_recover_without_a_deadline(world, env, monkeypatch, run, quiet_agent, final_writes, argv_of):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    pend = _pending(paths, ULID_X) if argv_of(ulid)[0] != "show" else None
    given = []
    real = cli.recover_pending
    monkeypatch.setattr(cli, "recover_pending", lambda p, **kw: (given.append(kw), real(p, **kw))[1])
    run(*argv_of(ulid))
    assert given and "deadline" not in given[0]
    assert all(r.deadline is None for r in final_writes)


def test_c21_reading_commands_pass_their_deadline(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    given = []
    real = cli.recover_pending
    monkeypatch.setattr(cli, "recover_pending", lambda p, **kw: (given.append(kw), real(p, **kw))[1])
    run("show", "session", _id(ulid))
    run("search", "session", "--strict")
    assert len(given) == 2 and all(isinstance(g.get("deadline"), dl.Deadline) for g in given)


# ---- (5) the two stages share one budget ---------------------------------------------------

def test_c21_5_recovery_and_sync_share_the_same_deadline_object(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    t = [0.0]
    d = dl.Deadline(10, clock=lambda: t[0])
    monkeypatch.setattr(cli, "_remote_deadline", lambda: d)
    seen = {}
    real_recover = cli.recover_pending

    def recover(p, **kw):
        seen["recover"] = kw.get("deadline")
        t[0] += 3                                          # the recovery used 3 s
        return real_recover(p, **kw)

    real_sync = store.refresh_one

    def refresh_one(p, idx, u, **kw):
        seen["sync"] = kw.get("deadline")
        seen["left"] = kw["deadline"].remaining()
        return real_sync(p, idx, u, **kw)

    monkeypatch.setattr(cli, "recover_pending", recover)
    monkeypatch.setattr(store, "refresh_one", refresh_one)
    # force refresh_one to run even if sync is fresh
    (store.Paths.from_env().state / "last-sync").unlink(missing_ok=True)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and seen["recover"] is d and seen["sync"] is d and seen["left"] == 7


def test_c21_recovery_that_succeeds_is_unchanged(world, env, monkeypatch, run, quiet_agent):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    pend = _pending(paths, ulid)                           # target alive: it is finished and the record goes
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and not pend.exists() and "補存延後" not in err
