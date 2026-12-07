# #701 fix1 (mid-2): read-side validator writes never wait for the validator file's lock (C-R13).
# Fake transport only: no network, no real GitHub. The lock is held by another open file
# description in this process, which flock treats as a rival, exactly as another process would.

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (isolation: these tests write state files)

import json
import threading
from typing import Any, Callable

import pytest

from _angareion_fakes import StaticResolver, entity
from angareion.backend import BackendError, Cursor, ETagRecord, Target
from angareion.client import Angareion
from angareion.github import GitHubIssuesBackend, HttpResponse
from angareion.state import (
    CursorStore,
    ReadValidatorCache,
    _flock,
    _lock_path_for,
    channel_cursor_key,
    read_validator_file_path,
    wait_state_file_path,
)

ME = "mylinuxpool-impl-w1-1"
GENERAL = entity(channel="general", issue=10)
COMMENTS_SINCE = "https://api.github.com/repos/owner/repo/issues/10/comments?per_page=100&since=2026-10-10T11%3A59%3A00Z"
CURSOR = Cursor(position="100", at="2026-10-10T12:00:00Z", seen=["100"])
HANG_GUARD_SECONDS = 30  # only a bound on a hung thread; no assertion depends on elapsed time


class Transport:
    """A URL -> response fake. An `If-None-Match` equal to the served ETag gets 304, as GitHub does."""

    def __init__(self) -> None:
        self.routes: dict[str, dict[str, Any]] = {}
        self.failing: dict[str, int] = {}

    def serve(self, url: str, comments: list[dict[str, Any]], *, etag: str) -> None:
        self.routes[url] = {"body": json.dumps(comments).encode("utf-8"), "etag": etag}

    def request(self, method, url, headers=None, body=None, timeout=None) -> HttpResponse:
        if url in self.failing:
            return HttpResponse(self.failing[url], {}, b'{"message": "injected"}')
        entry = self.routes[url]
        if (headers or {}).get("If-None-Match") == entry["etag"]:
            return HttpResponse(304, {"etag": entry["etag"]}, b"")
        return HttpResponse(200, {"etag": entry["etag"]}, entry["body"])


def _app(transport: Transport, state) -> tuple[Angareion, FileETagCache]:
    """The wiring the CLI uses for the read path: a non-blocking validator cache (C-R13)."""
    resolver = StaticResolver([GENERAL])
    cache = ReadValidatorCache(path=read_validator_file_path(state, ME))
    backend = GitHubIssuesBackend(
        resolver,
        token="fake_token",
        transport=transport,
        read_validators=cache,
        read_generation="gen-1",
    )
    return Angareion(backend, CursorStore(state, ME), resolver, ME, read_validators=cache), cache


def _run_in_thread(work: Callable[[], Any]) -> tuple[threading.Thread, dict[str, Any]]:
    """Run `work` in a daemon thread, so a blocked call shows up as a live thread instead of hanging pytest."""
    outcome: dict[str, Any] = {}

    def target() -> None:
        try:
            outcome["value"] = work()
        except BaseException as error:  # reported by the test, not swallowed
            outcome["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(HANG_GUARD_SECONDS)
    return thread, outcome


def _validator_lock(state):
    return _flock(_lock_path_for(read_validator_file_path(state, ME)), blocking=True)


def test_nonblocking_read_without_contention_confirms_its_validator(tmp_path):
    """Control: with the lock free, the same read confirms its validator, so the tests below are not vacuous."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, [], etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    app, _ = _app(transport, state)

    app.read(Target(channel="general")).commit()

    assert read_validator_file_path(state, ME).is_file()


def test_a_held_validator_lock_does_not_block_the_read_and_confirms_nothing(tmp_path):
    """C-R13: the put after a successful read is skipped while the lock is held; the read itself returns."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, [], etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    app, _ = _app(transport, state)

    with _validator_lock(state) as held:
        assert held
        thread, outcome = _run_in_thread(lambda: app.read(Target(channel="general")).commit())
        assert not thread.is_alive(), "read blocked on the validator file lock"

    assert "error" not in outcome
    assert not read_validator_file_path(state, ME).exists()  # no validator was written


def test_b_a_failed_read_under_a_held_lock_does_not_block_and_skips_the_drop(tmp_path):
    """C-R13 with C-R9: the drop on a failed GET is skipped while the lock is held; the error still surfaces."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, [], etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    app, cache = _app(transport, state)
    key = app.backend._read_key(GENERAL, None, None)
    cache.put(key, ETagRecord(url=COMMENTS_SINCE, cursor=CURSOR, etag='W/"v1"'))  # a confirmed validator, lock free
    transport.failing[COMMENTS_SINCE] = 500

    with _validator_lock(state) as held:
        assert held
        thread, outcome = _run_in_thread(lambda: app.read(Target(channel="general")))
        assert not thread.is_alive(), "failed read blocked on the validator file lock"

    assert isinstance(outcome.get("error"), BackendError)
    record = ReadValidatorCache(path=read_validator_file_path(state, ME)).get(key)
    assert record is not None and record.etag == 'W/"v1"'  # the drop was skipped: the validator is kept, not wrongly written


def test_c_a_cursor_save_under_a_held_identity_lock_writes_nothing(tmp_path):
    """C-R13 (mid-1): the public save goes through the identity lock like every other cursor writer."""
    state = tmp_path / "state"
    store = CursorStore(state, ME)
    with _flock(_lock_path_for(store.path), blocking=True) as held:
        assert held
        store.save(channel_cursor_key("general"), CURSOR)

    assert not store.path.exists()
    assert store.cursor(channel_cursor_key("general")) == Cursor()


def test_d_every_state_lock_is_a_hidden_file_next_to_its_state_file(tmp_path):
    """J-701-19: the lock files of cursor, wait and read state are hidden, so listings of the state dir see only the state files."""
    state = tmp_path / "state"
    cursor_path = CursorStore(state, ME).path
    wait_path = wait_state_file_path(state, ME)
    read_path = read_validator_file_path(state, ME)

    assert _lock_path_for(cursor_path) == state / f".cursor-{ME}.json.lock"
    assert _lock_path_for(wait_path) == state / f".wait-{ME}.json.lock"
    assert _lock_path_for(read_path) == state / f".read-{ME}.json.lock"

    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    visible = sorted(p.name for p in state.iterdir() if not p.name.startswith("."))
    assert visible == [cursor_path.name]
    assert (state / f".cursor-{ME}.json.lock").is_file()
