"""#744 PR-B C-20: what the deadlines must NOT touch - pull, push, plain search, the background uploader."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import time

import pytest

from agora import background, cli, deadline as dl, store
from _deadline_744_world import budget, calls, marker_lines, run, slow, world, env  # noqa: F401


def _id(ulid):
    return f"agora:{ulid}"


@pytest.mark.parametrize("argv_of", [lambda u: ("pull", "session", _id(u)),
                                     lambda u: ("search", "session"),
                                     lambda u: ("show", "session", _id(u), "--no-sync")],
                         ids=["pull", "plain-search", "show-no-sync"])
def test_c20_settings_do_not_cut_commands_that_do_not_use_them(world, env, monkeypatch, run, argv_of):
    (ulid,) = world(1, local=True)
    slow(monkeypatch, "--fast-list", 3)
    budget(monkeypatch, 1)
    budget(monkeypatch, 1, "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS")
    code, out, err = run(*argv_of(ulid))
    assert code == 0 and marker_lines(err) == []


def test_c20_pull_waits_for_the_slow_listing(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    slow(monkeypatch, "--fast-list", 3)
    budget(monkeypatch, 1)
    t0 = time.monotonic()
    code, out, err = run("pull", "session", _id(ulid))
    assert code == 0 and time.monotonic() - t0 >= 3 and marker_lines(err) == []


@pytest.mark.parametrize("argv_of", [lambda u: ("pull", "session", _id(u)),
                                     lambda u: ("push", "session", _id(u)),
                                     lambda u: ("search", "session"),
                                     lambda u: ("search", "session", "--no-sync")],
                         ids=["pull", "push", "search", "search-no-sync"])
def test_c20_sync_calls_carry_no_deadline(world, env, monkeypatch, run, argv_of):
    (ulid,) = world(1, local=True)
    seen = []
    real = store.sync
    monkeypatch.setattr(store, "sync", lambda p, *a, **kw: (seen.append(kw), real(p, *a, **kw))[1])
    seen_for = []
    real_for = store.refresh_one
    monkeypatch.setattr(store, "refresh_one", lambda p, idx, u, **kw: (seen_for.append(kw), real_for(p, idx, u, **kw))[1])
    run(*argv_of(ulid))
    assert all("deadline" not in kw for kw in seen + seen_for)


def test_c20_background_uploader_is_given_no_deadline(world, env, monkeypatch):
    world(1, local=True)
    paths = store.Paths.from_env()
    seen = []
    real = store.Drive
    monkeypatch.setattr(store, "Drive", lambda p, **kw: (seen.append(kw), real(p, **kw))[1])
    background.run(paths)
    assert all(kw.get("deadline") is None for kw in seen)


def test_c20_upload_batch_without_a_deadline_never_raises_deadline_exceeded(world, env, monkeypatch):
    world(1, local=True)
    paths = store.Paths.from_env()
    from test_segment_write import _stage, data_of
    _stage(paths, data_of(1, tag=7), title="late")
    slow(monkeypatch, "--files-from", 1)
    store.upload_batch(store.Drive(paths), paths)             # slow, but nobody set a budget
    assert store.outbox_count(paths) == 0
