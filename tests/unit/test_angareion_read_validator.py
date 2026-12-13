# #701 A1: read-side conditional requests, contracts C-R1..C-R13 (design
# docs/design-notes/701-github-api-usage.md §6 and §6.1). Fake transport and
# in-process fakes only: no network, no real GitHub. Each test name carries the
# contract it guards (test_rN_...).

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (isolation: these tests write state files)

import dataclasses
import json
import subprocess
import sys
from typing import Any

import pytest

# These pre-window contracts exercise the documented from-start mode.


@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")


from _angareion_fakes import StaticResolver, entity
from angareion.backend import BackendError, Cursor, ETagRecord, ReadValidator, RetiredPage, Target
from angareion.client import Angareion
from angareion.github import GitHubIssuesBackend, HttpResponse
from angareion.messages import Message, serialize_message
from angareion.state import (
    CursorStore,
    FileETagCache,
    _flock,
    _lock_path_for,
    channel_cursor_key,
    read_validator_file_path,
    recipient_cursor_key,
    wait_state_file_path,
)

ME = "mylinuxpool-impl-w1-1"
OTHER_ME = "mylinuxpool-rev-w1-2"
PM = "mypmo-pm-m1"
GENERAL = entity(channel="general", issue=10)
OTHERCH = entity(channel="other", backend="github-main", repo="owner/repo2", issue=7)
COMMENTS = "https://api.github.com/repos/owner/repo/issues/10/comments?per_page=100"
COMMENTS_SINCE = COMMENTS + "&since=2026-10-10T11%3A59%3A00Z"
OTHER_COMMENTS = "https://api.github.com/repos/owner/repo2/issues/7/comments?per_page=100"
OTHER_SINCE = OTHER_COMMENTS + "&since=2026-10-10T11%3A59%3A00Z"
CURSOR = Cursor(position="100", at="2026-10-10T12:00:00Z", seen=["100"])
OLD = "2026-10-10T10:00:00Z"
NEW_AT = "2026-10-10T12:00:00Z"
NEW_ID = f"01J{101:023d}"


class Transport:
    """A URL -> body fake. An `If-None-Match` equal to the served ETag gets 304, as GitHub does."""

    def __init__(self) -> None:
        self.routes: dict[str, dict[str, Any]] = {}
        self.failing: dict[str, int] = {}
        self.requests: list[dict[str, Any]] = []
        self.statuses: list[int] = []

    def serve(self, url: str, comments: list[dict[str, Any]], *, etag: str | None, link: str | None = None) -> None:
        self.routes[url] = {"body": json.dumps(comments).encode("utf-8"), "etag": etag, "link": link}

    def request(self, method, url, headers=None, body=None, timeout=None) -> HttpResponse:
        self.requests.append({"method": method, "url": url, "headers": dict(headers or {})})
        if url in self.failing:
            self.statuses.append(self.failing[url])
            return HttpResponse(self.failing[url], {}, b'{"message": "injected"}')
        entry = self.routes.get(url)
        if entry is None:
            self.statuses.append(404)
            return HttpResponse(404, {}, b'{"message": "Not Found"}')
        sent = (headers or {}).get("If-None-Match")
        if sent is not None and sent == entry["etag"]:
            self.statuses.append(304)
            return HttpResponse(304, {"etag": entry["etag"]}, b"")
        response_headers: dict[str, str] = {}
        if entry["etag"]:
            response_headers["etag"] = entry["etag"]
        if entry["link"]:
            response_headers["link"] = entry["link"]
        self.statuses.append(200)
        return HttpResponse(200, response_headers, entry["body"])

    def sent_inm(self, index: int = -1) -> str | None:
        return self.requests[index]["headers"].get("If-None-Match")


def _comment(comment_id: int, *, created_at: str = OLD, to: str | None = ME, content: str | None = None) -> dict[str, Any]:
    message = Message(
        from_=PM,
        to=to,
        channel="general",
        content=content or f"message {comment_id}",
        id=f"01J{comment_id:023d}",
        at="2026-10-10T10:00:00+00:00",
    )
    return {"id": comment_id, "body": serialize_message(message), "created_at": created_at, "updated_at": created_at}


def _quiet(count: int = 2) -> list[dict[str, Any]]:
    """A listing with nothing new for CURSOR: older filler, then the cursor's own comment (100, in `seen`)."""
    return [_comment(i) for i in range(1, count)] + [_comment(100, created_at=NEW_AT)]


def _stored_keys(state, identity: str = ME) -> list[str]:
    path = read_validator_file_path(state, identity)
    if not path.is_file():
        return []
    return list(json.loads(path.read_text(encoding="utf-8")).get("targets", {}))


def _cache(state, identity: str = ME) -> FileETagCache:
    return FileETagCache(path=read_validator_file_path(state, identity))


def _app(
    transport: Transport,
    state,
    *,
    generation: str | None = "gen-1",
    identity: str = ME,
    base_url: str = "https://api.github.com",
    resolver: StaticResolver | None = None,
    etag_cache: FileETagCache | None = None,
) -> Angareion:
    resolver = resolver or StaticResolver([GENERAL, OTHERCH])
    cache = _cache(state, identity)
    backend = GitHubIssuesBackend(
        resolver,
        token="fake_token",
        transport=transport,
        base_url=base_url,
        etag_cache=etag_cache,
        read_validators=cache,
        read_generation=generation,
    )
    return Angareion(backend, CursorStore(state, identity), resolver, identity, read_validators=cache)


def _read_and_commit(app: Angareion, target: Target | None = None):
    batch = app.read(target or Target(channel="general"))
    batch.commit()
    return batch


@pytest.fixture
def world(tmp_path):
    """A channel at CURSOR, one confirmed quiet read (v1), and the transport that served it."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    app = _app(transport, state)
    _read_and_commit(app)
    assert _stored_keys(state), "the first quiet read must confirm a validator"
    return {"state": state, "transport": transport, "app": app}


# -- C-R1: key and comparison ------------------------------------------------------


@pytest.mark.parametrize("variant", ["position", "seen", "at", "scope", "backend", "identity", "generation", "no-generation"])
def test_r1_a_validator_is_sent_only_for_the_same_endpoint_identity_scope_and_cursor(world, variant):
    state, transport = world["state"], world["transport"]
    app = world["app"]
    target = Target(channel="general")
    cursor = CURSOR
    if variant == "position":
        # Same `at`, so the same URL: only the page cursor's position tells them apart.
        cursor = Cursor(position="101", at=CURSOR.at, seen=["100"])
    elif variant == "seen":
        cursor = Cursor(position="100", at=CURSOR.at, seen=["100", "50"])
    elif variant == "at":
        cursor = Cursor(position="100", at="2026-10-10T12:00:30Z", seen=["100"])
        transport.serve(COMMENTS + "&since=2026-10-10T11%3A59%3A30Z", _quiet(), etag='W/"v1"')
    elif variant == "scope":
        target = Target(recipient=ME)
        transport.serve(OTHER_SINCE, [], etag='W/"o1"')
        CursorStore(state, ME).save(recipient_cursor_key(ME, "general"), CURSOR)
        CursorStore(state, ME).save(recipient_cursor_key(ME, "other"), CURSOR)
    elif variant == "backend":
        ghe = "https://ghe.example/api/v3"
        transport.serve(f"{ghe}/repos/owner/repo/issues/10/comments?per_page=100&since=2026-10-10T11%3A59%3A00Z", _quiet(), etag='W/"g1"')
        app = _app(transport, state, base_url=ghe)
    elif variant == "identity":
        app = _app(transport, state, identity=OTHER_ME)
        CursorStore(state, OTHER_ME).save(channel_cursor_key("general"), CURSOR)
    elif variant == "generation":
        app = _app(transport, state, generation="gen-2")
    elif variant == "no-generation":
        app = _app(transport, state, generation=None)
    if variant in {"position", "seen", "at"}:
        CursorStore(state, ME).save(channel_cursor_key("general"), cursor)

    _read_and_commit(app, target)

    assert transport.sent_inm() is None, f"{variant}: a validator that does not match was sent"


@pytest.mark.parametrize("status", [401, 403, 500])
def test_r1_an_auth_or_unexpected_answer_clears_the_validator_and_is_never_a_304(world, status):
    state, transport, app = world["state"], world["transport"], world["app"]
    transport.failing[COMMENTS_SINCE] = status
    with pytest.raises(BackendError):
        _read_and_commit(app)
    assert _stored_keys(state) == []

    del transport.failing[COMMENTS_SINCE]
    _read_and_commit(app)
    assert transport.sent_inm() is None
    assert transport.statuses[-1] == 200


# -- C-R2: which listing may become a validator -----------------------------------


@pytest.mark.parametrize("shape", ["ninety-nine", "one-hundred", "link-next", "rollover", "unparsable-comment"])
def test_r2_only_a_single_short_fully_parsed_page_becomes_a_validator(tmp_path, shape):
    state = tmp_path / "state"
    transport = Transport()
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    resolver = StaticResolver([GENERAL, OTHERCH])
    if shape == "ninety-nine":
        transport.serve(COMMENTS_SINCE, _quiet(99), etag='W/"v1"')
    elif shape == "one-hundred":
        transport.serve(COMMENTS_SINCE, _quiet(100), etag='W/"v1"')
    elif shape == "link-next":
        transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"', link=f'<{COMMENTS_SINCE}&page=2>; rel="next"')
        transport.serve(COMMENTS_SINCE + "&page=2", [], etag='W/"p2"')
    elif shape == "rollover":
        rolled = dataclasses.replace(GENERAL, retired=(RetiredPage(issue=9, until="2026-10-10T11:00:00Z"),))
        resolver = StaticResolver([rolled, OTHERCH])
        transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"')
        transport.serve(COMMENTS_SINCE.replace("/issues/10/", "/issues/9/"), [], etag='W/"r9"')
    else:  # a comment without a usable id: not a complete parse
        bad = _quiet() + [{"body": "no id here", "created_at": OLD}]
        transport.serve(COMMENTS_SINCE, bad, etag='W/"v1"')

    _read_and_commit(_app(transport, state, resolver=resolver))

    # #767: a rollover channel validates page by page, so both of its quiet pages are candidates.
    expected_keys = {"ninety-nine": 1, "rollover": 2}.get(shape, 0)
    assert len(_stored_keys(state)) == expected_keys, f"{shape}: wrong number of validator candidates"


# -- C-R3: `--since` and a first "to me" read are always unconditional --------------


def test_r3_a_since_read_never_sends_a_validator_even_when_one_matches(world):
    state, transport, app = world["state"], world["transport"], world["app"]
    since = "2026-10-10T11:00:00Z"
    since_url = f"{COMMENTS}&since=2026-10-10T11%3A00%3A00Z"
    transport.serve(since_url, [], etag='W/"s1"')
    # A record that would match this exact `--since` URL and cursor, if the read were allowed to use it.
    _cache(state).put(app.backend._read_key(GENERAL, None, None), ETagRecord(url=since_url, cursor=Cursor(at=since), etag='W/"s1"'))

    app.read(Target(channel="general"), since=since).commit()

    assert all("If-None-Match" not in request["headers"] for request in transport.requests if request["url"] == since_url)


def test_r3_a_first_to_me_read_is_unconditional_and_adds_no_validator(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS, _quiet(), etag='W/"v1"')
    transport.serve(OTHER_COMMENTS, [], etag='W/"o1"')
    app = _app(transport, state)
    # A matching record for the first read's own key: a first read must still not send it (C-R3).
    seed_key = app.backend._read_key(GENERAL, ME, None)
    _cache(state).put(seed_key, ETagRecord(url=COMMENTS, cursor=Cursor(), etag='W/"v1"'))

    _read_and_commit(app, Target(recipient=ME))

    assert all("If-None-Match" not in request["headers"] for request in transport.requests)
    assert _stored_keys(state) == [seed_key]  # the read itself added no validator


# -- C-R4: a 304 is evidence only when the whole page start matches -----------------


def test_r4_a_matching_304_delivers_nothing_and_keeps_the_cursor(world):
    state, transport, app = world["state"], world["transport"], world["app"]
    before = CursorStore(state, ME).cursor(channel_cursor_key("general"))

    batch = _read_and_commit(app)

    assert transport.sent_inm() == 'W/"v1"'
    assert transport.statuses[-1] == 304
    assert batch.messages == []
    assert CursorStore(state, ME).cursor(channel_cursor_key("general")) == before


def test_r4_the_same_url_with_a_different_seen_set_is_unconditional(world):
    state, transport, app = world["state"], world["transport"], world["app"]
    CursorStore(state, ME).save(channel_cursor_key("general"), Cursor(position="100", at=CURSOR.at, seen=["100", "50"]))

    _read_and_commit(app)

    assert transport.sent_inm() is None


# -- C-R5: flush, then commit, then confirm -----------------------------------------


class _Order:
    def __init__(self) -> None:
        self.events: list[str] = []


class _OrderedCursors(CursorStore):
    def __init__(self, state, identity, order: _Order, *, fail: bool = False):
        super().__init__(state, identity)
        self._order = order
        self._fail = fail

    def commit_checked(self, changes):
        self._order.events.append("cursor")
        if self._fail:
            raise OSError("cursor write failed")
        return super().commit_checked(changes)


class _OrderedValidators(FileETagCache):
    def __init__(self, path, order: _Order, *, crash: bool = False):
        super().__init__(path=path)
        self._order = order
        self._crash = crash

    def put(self, key, record):
        self._order.events.append("validator")
        if self._crash:
            raise KeyboardInterrupt("crash after the commit, before the confirm")
        super().put(key, record)


def test_r5_a_validator_is_confirmed_only_after_the_cursor_commit(world):
    state, transport = world["state"], world["transport"]
    order = _Order()
    cache = _OrderedValidators(read_validator_file_path(state, ME), order)
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v2"')  # the server changes its ETag: a fresh candidate
    backend = GitHubIssuesBackend(StaticResolver([GENERAL, OTHERCH]), token="fake_token", transport=transport, read_validators=cache, read_generation="gen-1")
    app = Angareion(backend, _OrderedCursors(state, ME, order), StaticResolver([GENERAL, OTHERCH]), ME, read_validators=cache)

    _read_and_commit(app)

    assert order.events == ["cursor", "validator"]


def test_r5_a_cursor_write_failure_confirms_nothing(world):
    state, transport = world["state"], world["transport"]
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v2"')
    order = _Order()
    backend = _app(transport, state).backend
    app = Angareion(backend, _OrderedCursors(state, ME, order, fail=True), StaticResolver([GENERAL, OTHERCH]), ME, read_validators=_cache(state))

    with pytest.raises(OSError):
        _read_and_commit(app)

    record = _cache(state).get(backend._read_key(GENERAL, None, None))
    assert record is not None and record.etag == 'W/"v1"'  # the confirmed v1 stays; the v2 candidate is not confirmed


def test_r5_a_crash_between_commit_and_confirm_loses_only_the_cache(world):
    state, transport = world["state"], world["transport"]
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v2"')
    order = _Order()
    cache = _OrderedValidators(read_validator_file_path(state, ME), order, crash=True)
    backend = _app(transport, state).backend
    app = Angareion(backend, CursorStore(state, ME), StaticResolver([GENERAL, OTHERCH]), ME, read_validators=cache)

    with pytest.raises(KeyboardInterrupt):
        _read_and_commit(app)

    assert _cache(state).get(backend._read_key(GENERAL, None, None)).etag == 'W/"v1"'  # v2 never confirmed
    # The restart still gets a correct answer: the server returns the full listing (its ETag moved).
    _read_and_commit(_app(transport, state))
    assert transport.statuses[-1] == 200


# -- C-R6: candidates travel from the backend to the client, confirmed after the commit ----


class _CandidateBackend:
    """Wraps the GitHub backend and attaches one candidate to every read (C-R6)."""

    def __init__(self, inner, log: list[str]):
        self.inner = inner
        self.log = log

    def read(self, entity_, cursor, **kwargs):
        result = self.inner.read(entity_, cursor, **kwargs)
        self.log.append("read")
        return result._replace(validators=(ReadValidator("k", ETagRecord(url="u", cursor=cursor, etag="e")),))


class _LoggedCache(FileETagCache):
    def __init__(self, path, log: list[str]):
        super().__init__(path=path)
        self._log = log

    def put(self, key, record):
        self._log.append(f"put:{key}")
        super().put(key, record)


class _LoggedCursors(CursorStore):
    def __init__(self, state, identity, log: list[str]):
        super().__init__(state, identity)
        self._log = log

    def commit_checked(self, changes):
        self._log.append("commit")
        return super().commit_checked(changes)


def test_r6_candidates_reach_the_client_and_are_confirmed_after_the_commit(world):
    state, transport = world["state"], world["transport"]
    log: list[str] = []
    inner = _app(transport, state).backend
    cache = _LoggedCache(read_validator_file_path(state, ME), log)
    app = Angareion(_CandidateBackend(inner, log), _LoggedCursors(state, ME, log), StaticResolver([GENERAL, OTHERCH]), ME, read_validators=cache)

    batch = app.read(Target(channel="general"))
    assert log == ["read"], "a read alone confirms nothing"
    batch.commit()

    assert log == ["read", "commit", "put:k"]


# -- C-R7: unusable state falls back to an unconditional read -----------------------


@pytest.mark.parametrize("damage", ["garbage", "other-version", "other-url"])
def test_r7_a_damaged_or_mismatched_validator_file_is_dropped_and_read_in_full(world, damage):
    state, transport, app = world["state"], world["transport"], world["app"]
    path = read_validator_file_path(state, ME)
    if damage == "garbage":
        path.write_text("{not json", encoding="utf-8")
    elif damage == "other-version":
        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["version"] = 999
        path.write_text(json.dumps(payload), encoding="utf-8")
    else:
        payload = json.loads(path.read_text(encoding="utf-8"))
        for record in payload["targets"].values():
            record["url"] = OTHER_COMMENTS  # another page's listing: a record never speaks for it
        path.write_text(json.dumps(payload), encoding="utf-8")

    _read_and_commit(app)

    assert transport.sent_inm() is None
    assert transport.statuses[-1] == 200


def test_r7_a_wait_record_for_the_same_listing_never_answers_for_a_read(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    wait_cache = FileETagCache(path=wait_state_file_path(state, ME))
    app = _app(transport, state, etag_cache=wait_cache)
    # A wait-side record under the read's own key, URL and cursor: a scanned listing, not a delivered one.
    wait_cache.put(
        app.backend._read_key(GENERAL, None, None), ETagRecord(url=COMMENTS_SINCE, cursor=CURSOR, etag='W/"v1"')
    )

    _read_and_commit(app)

    assert transport.sent_inm() is None


# -- C-R8: a failed older page neither confirms nor moves --------------------------------


def test_r8_an_older_page_failure_keeps_its_start_and_the_current_page_moves(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    rolled = dataclasses.replace(GENERAL, retired=(RetiredPage(issue=9, until="2026-10-10T11:00:00Z"),))
    transport.serve(COMMENTS_SINCE, _quiet() + [_comment(101, created_at=NEW_AT)], etag='W/"v1"')
    # Page 9 has no route: its 404 is an unavailable older page, skipped with a warning (C-22).
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    app = _app(transport, state, resolver=StaticResolver([rolled, OTHERCH]))

    batch = _read_and_commit(app)

    assert batch.warnings
    stored = CursorStore(state, ME).cursor(channel_cursor_key("general"))
    assert stored.pages is not None
    assert stored.pages[10].position == "101"  # the current page advanced
    assert stored.pages[9].position == "100"  # the failed page kept its start


# -- C-R9: an auth or unexpected answer, then recovery: read and deliver in full ----------


@pytest.mark.parametrize("status", [401, 403, 500])
def test_r9_after_a_failure_the_next_read_is_unconditional_and_delivers_new_messages(world, status):
    state, transport, app = world["state"], world["transport"], world["app"]
    transport.failing[COMMENTS_SINCE] = status
    with pytest.raises(BackendError):
        _read_and_commit(app)

    del transport.failing[COMMENTS_SINCE]
    transport.serve(COMMENTS_SINCE, _quiet() + [_comment(101, created_at=NEW_AT, content="new after recovery")], etag='W/"v2"')
    batch = _read_and_commit(app)

    assert transport.sent_inm() is None
    assert [message.id for message in batch.messages] == [NEW_ID]


# -- C-R10: several channels, one failing: nothing unseen is confirmed --------------------


def test_r10_when_one_channel_fails_the_batch_commits_nothing_and_confirms_nothing(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"')
    transport.serve(OTHER_SINCE, [], etag='W/"o1"')
    CursorStore(state, ME).save(recipient_cursor_key(ME, "general"), CURSOR)
    CursorStore(state, ME).save(recipient_cursor_key(ME, "other"), CURSOR)
    app = _app(transport, state)
    _read_and_commit(app, Target(recipient=ME))
    assert len(_stored_keys(state)) == 2
    cursor_before = CursorStore(state, ME).cursor(recipient_cursor_key(ME, "general"))

    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v2"')  # GENERAL: a fresh candidate
    transport.failing[OTHER_SINCE] = 500  # OTHER fails
    with pytest.raises(BackendError):
        _read_and_commit(app, Target(recipient=ME))

    assert CursorStore(state, ME).cursor(recipient_cursor_key(ME, "general")) == cursor_before
    assert _cache(state).get(app.backend._read_key(GENERAL, ME, None)).etag == 'W/"v1"'


# -- C-R11: a 304 is one request and no body (the primary-limit rule is GitHub's) ---------


def test_r11_a_304_is_one_http_request_with_no_body(world):
    state, transport, app = world["state"], world["transport"], world["app"]
    before = len(transport.requests)

    batch = _read_and_commit(app)

    assert len(transport.requests) == before + 1
    assert transport.statuses[-1] == 304
    assert batch.messages == []


# -- C-R12: every case that cannot prove safety is unconditional ----------------------------


@pytest.mark.parametrize("case", ["delivered", "out-of-scope-moves-cursor"])
def test_r12_a_read_that_delivers_or_moves_the_cursor_seeds_the_old_url_with_the_new_cursor(tmp_path, case):
    """C-R14 (#773): the record keeps the queried (old) URL and the cursor the page has after this read."""
    state = tmp_path / "state"
    transport = Transport()
    extra = _comment(101, created_at=NEW_AT, to=ME if case == "delivered" else PM)  # PM->PM: not for me, still moves
    transport.serve(COMMENTS_SINCE, _quiet() + [extra], etag='W/"v1"')
    transport.serve(OTHER_SINCE, [], etag='W/"o1"')
    CursorStore(state, ME).save(recipient_cursor_key(ME, "general"), CURSOR)
    CursorStore(state, ME).save(recipient_cursor_key(ME, "other"), CURSOR)
    app = _app(transport, state)

    _read_and_commit(app, Target(recipient=ME))

    record = _cache(state).get(app.backend._read_key(GENERAL, ME, None))
    assert record.url == COMMENTS_SINCE and record.cursor.position == "101"
    assert record.etag == 'W/"v1"'


# -- C-R13: the identity lock and the re-read comparison ------------------------------------


def test_r13_a_held_identity_lock_skips_the_cursor_and_the_validator(world):
    state, transport, app = world["state"], world["transport"], world["app"]
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v2"')
    batch = app.read(Target(channel="general"))

    with _flock(_lock_path_for(CursorStore(state, ME).path), blocking=True) as held:
        assert held
        batch.commit()

    assert _cache(state).get(app.backend._read_key(GENERAL, None, None)).etag == 'W/"v1"'

    _read_and_commit(app)  # once released, the next commit goes through
    assert _cache(state).get(app.backend._read_key(GENERAL, None, None)).etag == 'W/"v2"'


def test_r13_a_cursor_moved_by_another_writer_is_not_overwritten(world):
    state, app = world["state"], world["app"]
    batch = app.read(Target(channel="general"))
    newer = Cursor(position="101", at="2026-10-10T12:30:00Z", seen=["101"])
    CursorStore(state, ME).save(channel_cursor_key("general"), newer)

    batch.commit()

    assert CursorStore(state, ME).cursor(channel_cursor_key("general")) == newer


def test_r13_a_crashed_lock_holder_releases_the_lock_for_the_next_writer(tmp_path):
    lock = _lock_path_for(tmp_path / "cursor-x.json")
    code = (
        "import fcntl, os, sys\n"
        "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "os._exit(0)\n"  # the process dies holding the lock; the kernel releases it
    )
    subprocess.run([sys.executable, "-c", code, str(lock)], check=True, timeout=120)
    with _flock(lock, blocking=False) as held:
        assert held


def test_r13_two_processes_a_blocked_flush_does_not_hold_the_identity_lock(tmp_path):
    """C-R13: flush is outside the lock. The child blocks in its stdout flush (more output than the
    pipe holds; the parent reads it only after its own commit). The parent must commit meanwhile,
    and the child's later commit must not write back its older cursor."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    _read_and_commit(_app(transport, state))  # confirm v1 for the child to start from

    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD, str(state), ME],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert child.stderr.readline().decode().strip() == "READY"

        other = Transport()
        other.serve(COMMENTS_SINCE, _quiet() + [_comment(101, created_at=NEW_AT)], etag='W/"v2"')
        _read_and_commit(_app(other, state))  # must succeed while the child is blocked in its flush
        assert CursorStore(state, ME).cursor(channel_cursor_key("general")).position == "101"

        _, err = child.communicate(timeout=120)  # the child's flush completes, then its commit runs
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
    assert child.returncode == 0, err.decode()
    assert CursorStore(state, ME).cursor(channel_cursor_key("general")).position == "101"


_CHILD = r'''
import sys
from dataclasses import dataclass

from angareion.backend import Cursor, Entity, Target
from angareion.client import Angareion
from angareion.github import GitHubIssuesBackend
from angareion.state import CursorStore, FileETagCache, read_validator_file_path
from angareion.transport import HttpResponse

COMMENTS_SINCE = "https://api.github.com/repos/owner/repo/issues/10/comments?per_page=100&since=2026-10-10T11%3A59%3A00Z"


class Resolver:
    def __init__(self, entity):
        self._entity = entity

    def entity_for(self, channel):
        return self._entity

    def entities(self):
        return [self._entity]


class Transport:
    """Only the 304 that the parent's confirmed v1 makes possible; nothing else is needed."""

    def request(self, method, url, headers=None, body=None, timeout=None):
        if url == COMMENTS_SINCE and (headers or {}).get("If-None-Match") == 'W/"v1"':
            return HttpResponse(304, {"etag": 'W/"v1"'}, b"")
        return HttpResponse(404, {}, b"{}")


state, identity = sys.argv[1], sys.argv[2]
entity = Entity(channel="general", backend="github-main", repo="owner/repo", issue=10)
resolver = Resolver(entity)
cache = FileETagCache(path=read_validator_file_path(state, identity))
backend = GitHubIssuesBackend(resolver, token="fake_token", transport=Transport(), read_validators=cache, read_generation="gen-1")
app = Angareion(backend, CursorStore(state, identity), resolver, identity, read_validators=cache)
batch = app.read(Target(channel="general"))
sys.stderr.write("READY\n")
sys.stderr.flush()
sys.stdout.write("x" * (4 * 1024 * 1024))  # bigger than the pipe buffer: this flush blocks until the parent reads
sys.stdout.flush()
batch.commit()
'''
