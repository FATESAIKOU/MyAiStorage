import _guard

# #804 (P3 of #701): C-R16 — a page that starts at a time cursor is a conditional request
# like every other page. It sends a confirmed validator, seeds one after a single short,
# fully parsed page (C-R2/C-R4/C-R14), and never hides a change. Design:
# docs/design-notes/701-github-api-usage.md §8.5.1 (C-R16) and §8.5.8 (R16a–R16d); it
# rewrites #775's C-9 (the first-read window itself is still unconditional and seeds
# nothing). Fake transport and in-process fakes only: no network, no real GitHub, no
# credentials, no real state directory.
#
# The PMO 2026-12-15 hard condition is the lock test at the end: when the page content
# changes, the change is always visible — a 304 must never swallow it. Unchanged time
# page → 304; a new message or an edit that moves a comment's updated_at into the window
# → 200; an edit of an old message *outside* the window is neither delivered nor advanced
# (#775 C-2); a new credential generation, `--since`, and a multi-page listing never
# reuse a validator.

from datetime import datetime, timezone

from _angareion_fakes import StaticResolver
from angareion.backend import Cursor, ETagRecord, Target
from angareion.client import Angareion
from angareion.github import GitHubIssuesBackend
from angareion.state import CursorStore, channel_cursor_key
from test_angareion_read_validator import (
    COMMENTS,
    GENERAL,
    ME,
    Transport,
    _app,
    _cache,
    _comment,
    _read_and_commit,
    _stored_keys,
)

# A committed time cursor (position=None): #775's empty first-read window leaves this.
T = "2026-10-10T12:00:00Z"
LATER = "2026-10-10T12:30:00Z"
TIME_URL = COMMENTS + "&since=2026-10-10T12%3A00%3A00Z"
FLOOR = "2026-10-07T12:00:00Z"
WINDOW_URL = COMMENTS + "&since=2026-10-07T12%3A00%3A00Z"


def _older(count: int = 2) -> list[dict]:
    """Comments entirely before the time cursor: a quiet page for a time-cursor read."""
    return [_comment(i) for i in range(1, count)]


def _time_state(tmp_path, comments, etag):
    """A state directory whose channel cursor is the time cursor T, and one served listing."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(TIME_URL, comments, etag=etag)
    CursorStore(state, ME).save(channel_cursor_key("general"), Cursor(at=T))
    return state, transport, _app(transport, state)


# -- R16a: a committed time-cursor page seeds, then is 304 on every quiet read ---------


def test_r16a_a_quiet_time_page_costs_one_get_and_then_answers_304(tmp_path):
    state, transport, app = _time_state(tmp_path, _older(), 'W/"t1"')
    key = app.backend._read_key(GENERAL, None, None)

    assert _read_and_commit(app).messages == []
    assert transport.statuses == [200] and len(transport.requests) == 1
    assert transport.sent_inm() is None, "the first read of this page has nothing to send"
    record = _cache(state).get(key)
    # The seed names the URL it actually queried and the cursor this page now has (C-R14 2).
    assert record is not None and record.url == TIME_URL and record.cursor == Cursor(at=T)
    assert CursorStore(state, ME).cursor(channel_cursor_key("general")) == Cursor(at=T, pages={10: Cursor(at=T)})

    assert _read_and_commit(app).messages == []
    assert transport.statuses[1] == 304 and transport.sent_inm() == 'W/"t1"'
    assert len(transport.requests) == 2

    assert _read_and_commit(app).messages == []
    assert transport.statuses[2] == 304 and len(transport.requests) == 3


# -- R16b: a delivery on a time page seeds the old URL + the new cursor; no repeat, no loss --


def test_r16b_a_time_page_delivery_seeds_the_old_url_then_new_mail_is_read_exactly_once(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(TIME_URL, _older() + [_comment(101, created_at=LATER)], etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), Cursor(at=T))
    app = _app(transport, state)
    key = app.backend._read_key(GENERAL, None, None)

    first = _read_and_commit(app)
    assert [message.content for message in first.messages] == ["message 101"]
    assert transport.sent_inm() is None
    record = _cache(state).get(key)
    # C-R16 keeps the older, wider window that was queried, with the cursor after the delivery.
    assert record.url == TIME_URL
    assert record.cursor.position == "101" and record.cursor.at == LATER

    assert _read_and_commit(app).messages == []
    assert transport.statuses == [200, 304]
    assert transport.requests[-1]["url"] == TIME_URL, "the seed's own URL is queried again"
    assert transport.sent_inm() == 'W/"v1"'

    # A new message changes the representation of the same URL: 200, and only the new one is read.
    transport.serve(
        TIME_URL, _older() + [_comment(101, created_at=LATER), _comment(102, created_at=LATER)], etag='W/"v2"'
    )
    third = _read_and_commit(app)
    assert [message.content for message in third.messages] == ["message 102"], "101 must not repeat"
    assert transport.statuses[2] == 200 and transport.sent_inm() == 'W/"v1"'
    assert _read_and_commit(app).messages == []
    assert transport.statuses[3] == 304


# -- R16c: the window read stays unconditional and seeds nothing; the time cursor then seeds --


def test_r16c_the_window_read_is_unconditional_and_seeds_nothing_then_the_time_cursor_seeds(tmp_path, monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "72")
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(WINDOW_URL, [], etag='W/"w1"')
    cache = _cache(state)
    resolver = StaticResolver([GENERAL])
    backend = GitHubIssuesBackend(
        resolver, token="fake_token", transport=transport, read_validators=cache, read_generation="gen-1"
    )
    now = datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc)
    app = Angareion(
        backend, CursorStore(state, ME), resolver, ME, read_validators=cache, wall_clock=lambda: now
    )

    assert _read_and_commit(app).messages == []
    assert transport.sent_inm() is None and transport.statuses == [200]
    assert _stored_keys(state) == [], "C-9: a window read seeds nothing, even a short and empty page"
    assert CursorStore(state, ME).cursor(channel_cursor_key("general")) == Cursor(at=FLOOR, pages={10: Cursor(at=FLOOR)})

    # The committed time cursor is now the page start: this read seeds (200), the next is 304.
    assert _read_and_commit(app).messages == []
    assert [request["url"] for request in transport.requests] == [WINDOW_URL, WINDOW_URL]
    assert transport.sent_inm() is None, "the window read left no validator to send"
    assert _stored_keys(state) != []
    assert _read_and_commit(app).messages == []
    assert transport.statuses == [200, 200, 304]


# -- R16d: edits, and the `--since` read -------------------------------------------------


def test_r16d_an_edit_that_moves_an_old_comment_into_the_window_is_200_but_delivers_and_advances_nothing(tmp_path):
    state, transport, app = _time_state(tmp_path, _older(), 'W/"t1"')
    _read_and_commit(app)
    before = CursorStore(state, ME).cursor(channel_cursor_key("general"))
    assert before.position is None and before.at == T, "the quiet time page kept its start"

    # GitHub's `since` compares updated_at: editing comment 1 (created long before the
    # window) puts it in the listing and changes the representation -> 200, never a 304.
    edited = _older()
    edited[0] = {**edited[0], "updated_at": LATER}
    transport.serve(TIME_URL, edited, etag='W/"t2"')

    batch = _read_and_commit(app)
    assert transport.statuses[-1] == 200 and transport.sent_inm() == 'W/"t1"'
    assert batch.messages == [], "C-2: created_at < T, so the old comment is not delivered"
    assert CursorStore(state, ME).cursor(channel_cursor_key("general")) == before, "and it moves nothing"

    # The edited representation is what the next read validates against: quiet again -> 304.
    assert _read_and_commit(app).messages == []
    assert transport.statuses[-1] == 304


def test_r16d_a_since_read_never_sends_and_never_seeds_even_when_conditional_is_true(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    since = "2026-10-10T11:00:00Z"
    since_url = COMMENTS + "&since=2026-10-10T11%3A00%3A00Z"
    transport.serve(since_url, [_comment(101, created_at=LATER)], etag='W/"s1"')
    app = _app(transport, state)
    key = app.backend._read_key(GENERAL, None, None)
    matching = ETagRecord(url=since_url, cursor=Cursor(at=since), etag='W/"s1"')
    _cache(state).put(key, matching)  # a record that would match this exact `--since` URL and cursor

    result = app.backend.read(GENERAL, Cursor(at=since), conditional=True, explicit_since=True)

    assert result.validators == (), "`--since` seeds nothing (C-R3)"
    assert all("If-None-Match" not in request["headers"] for request in transport.requests)
    assert _cache(state).get(key) == matching, "the record is neither used nor replaced"

    # The public path never passes `conditional` for `--since` to begin with.
    app.read(Target(channel="general"), since=since).commit()
    assert all("If-None-Match" not in request["headers"] for request in transport.requests)


# -- C-R2 still holds for a time page: a listing across pages never seeds ------------------


def test_r16_a_time_page_that_spans_pages_never_seeds_a_validator(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    page_two = TIME_URL + "&page=2"
    transport.serve(TIME_URL, [_comment(i) for i in range(1, 101)], etag='W/"p1"', link=f'<{page_two}>; rel="next"')
    transport.serve(page_two, [], etag='W/"p2"')
    CursorStore(state, ME).save(channel_cursor_key("general"), Cursor(at=T))
    app = _app(transport, state)

    assert _read_and_commit(app).messages == []
    assert _stored_keys(state) == []
    assert _read_and_commit(app).messages == []
    assert transport.statuses == [200, 200, 200, 200]
    assert all("If-None-Match" not in request["headers"] for request in transport.requests)


# -- C-R1's generation still stops a validator from crossing a credential change ------------


def test_r16_a_new_credential_generation_does_not_reuse_the_old_validator(tmp_path):
    state, transport, app = _time_state(tmp_path, _older(), 'W/"g1"')
    _read_and_commit(app)  # 200 and a seed under gen-1
    rotated = _app(transport, state, generation="gen-2")

    assert _read_and_commit(rotated).messages == []
    assert transport.sent_inm() is None, "a new key has no validator"
    assert transport.statuses == [200, 200]


# -- the PMO 2026-12-15 hard condition -----------------------------------------------------------


def test_pmo_lock_a_304_never_hides_a_change_on_a_time_cursor_page(tmp_path):
    """① a 304 stands for "this representation did not change": a new message or an edit that
    enters the window is a 200; ② an edit of an old message outside the window changes the
    representation (200) but is neither delivered nor advanced (#775 C-2)."""
    state, transport, app = _time_state(tmp_path, _older(), 'W/"v1"')

    assert _read_and_commit(app).messages == []  # 200: seeds
    assert _read_and_commit(app).messages == []  # 304: the page did not change
    assert transport.statuses == [200, 304]
    quiet = CursorStore(state, ME).cursor(channel_cursor_key("general"))
    assert quiet.position is None and quiet.at == T, "a quiet time page never advances (#775 C-5)"

    # ① a new message: the listing changes, so the read is 200 and delivers it — once.
    transport.serve(TIME_URL, _older() + [_comment(101, created_at=LATER)], etag='W/"v2"')
    batch = _read_and_commit(app)
    assert transport.statuses[-1] == 200 and transport.sent_inm() == 'W/"v1"'
    assert [message.content for message in batch.messages] == ["message 101"]
    after_delivery = CursorStore(state, ME).cursor(channel_cursor_key("general"))
    assert after_delivery.position == "101"
    assert _read_and_commit(app).messages == []
    assert transport.statuses[-1] == 304
    assert CursorStore(state, ME).cursor(channel_cursor_key("general")) == after_delivery

    # ① an edit of an already-read message inside the window: still a 200 (never a 304), and a
    # new message in the same representation is delivered. The edited message is not re-sent:
    # `seen` (#224/D4) decides that, not this cache.
    transport.serve(
        TIME_URL,
        _older() + [_comment(101, created_at=LATER, content="edited 101"), _comment(102, created_at=LATER)],
        etag='W/"v2b"',
    )
    more = _read_and_commit(app)
    assert transport.statuses[-1] == 200
    assert [message.content for message in more.messages] == ["message 102"]
    after_102 = CursorStore(state, ME).cursor(channel_cursor_key("general"))
    assert after_102.position == "102"

    # ② an old message *outside* the window is edited: updated_at enters the window, so the
    # listing changes (200), but C-2 keeps it out of the delivery and out of the cursor.
    edited_old = {**_older()[0], "updated_at": LATER}
    transport.serve(TIME_URL, [edited_old] + _older()[1:] + [
        _comment(101, created_at=LATER, content="edited 101"), _comment(102, created_at=LATER),
    ], etag='W/"v3"')
    moved = _read_and_commit(app)
    assert transport.statuses[-1] == 200, "an edit that enters the window is never a 304"
    assert moved.messages == [], "C-2: created_at < T, so it is not delivered"
    assert CursorStore(state, ME).cursor(channel_cursor_key("general")) == after_102, (
        "C-2: the old comment's updated_at does not move the cursor"
    )
    # The page is unchanged since that 200: the next read is a 304 and still moves nothing.
    assert _read_and_commit(app).messages == []
    assert transport.statuses[-1] == 304
