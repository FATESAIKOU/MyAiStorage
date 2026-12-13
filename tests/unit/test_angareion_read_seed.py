# #773 (C-R14): after a delivering `read` commits, the page's validator is seeded with the
# OLD URL that was queried and the NEW cursor, so the next quiet read is a 304 (4 -> 3).
# Fake transport only; no network, no real angareion state.

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import pytest

# These existing contracts intentionally exercise from-start mode.


@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")


from angareion.backend import Cursor, Target
from angareion.state import CursorStore, _flock, _lock_path_for, channel_cursor_key, recipient_cursor_key
from test_angareion_read_validator import (
    COMMENTS, COMMENTS_SINCE, GENERAL, ME, NEW_AT, OTHER_SINCE, CURSOR,
    Transport, _app, _cache, _comment, _quiet, _read_and_commit, _stored_keys,
)

CH = Target(channel="general")
NEW_WINDOW = COMMENTS + "&since=2026-10-10T12%3A29%3A00Z"  # the window of the cursor after the delivery
LATER = "2026-10-10T12:30:00Z"  # later than CURSOR.at, so the new cursor's window differs from the old one


def _delivering(tmp_path, *, listing_etag='W/"v1"'):
    """A channel at CURSOR whose window holds one new message (101) for me."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet() + [_comment(101, created_at=LATER)], etag=listing_etag)
    transport.serve(NEW_WINDOW, [_comment(101, created_at=LATER)], etag='W/"n1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    return state, transport, _app(transport, state)


def _texts(batch):
    return [m.content for m in batch.messages]


def test_a_delivery_then_a_quiet_read_is_304_on_the_old_url(tmp_path):
    state, transport, app = _delivering(tmp_path)
    first = _read_and_commit(app)
    assert _texts(first) == ["message 101"]
    second = _read_and_commit(app)
    assert second.messages == []
    # new sequence: 200 (delivers), 304. Before #773 the second read was an unconditional 200.
    assert transport.statuses == [200, 304]
    assert [r["url"] for r in transport.requests] == [COMMENTS_SINCE, COMMENTS_SINCE]
    assert transport.sent_inm() == 'W/"v1"'


def test_a_comment_added_after_the_seed_is_read_once_not_lost_or_repeated(tmp_path):
    state, transport, app = _delivering(tmp_path)
    _read_and_commit(app)
    transport.serve(COMMENTS_SINCE, _quiet() + [_comment(101, created_at=LATER), _comment(102, created_at=LATER)], etag='W/"v2"')
    third = _read_and_commit(app)
    assert _texts(third) == ["message 102"]
    assert transport.statuses[-1] == 200
    assert _read_and_commit(app).messages == []


def test_a_held_lock_seeds_nothing(tmp_path):
    state, transport, app = _delivering(tmp_path)
    batch = app.read(CH)
    with _flock(_lock_path_for(CursorStore(state, ME).path), blocking=True) as held:
        assert held
        batch.commit()
    assert _stored_keys(state) == []


def test_a_cursor_moved_by_another_process_seeds_nothing(tmp_path):
    state, transport, app = _delivering(tmp_path)
    batch = app.read(CH)
    CursorStore(state, ME).save(channel_cursor_key("general"), Cursor(position="150", at="2026-10-10T12:30:00Z", seen=["150"]))
    batch.commit()
    assert _stored_keys(state) == []


def test_a_since_read_seeds_nothing(tmp_path):
    state, transport, app = _delivering(tmp_path)
    transport.serve(f"{COMMENTS}&since=2026-10-10T11%3A00%3A00Z", [_comment(101, created_at=LATER)], etag='W/"s"')
    app.read(CH, since="2026-10-10T11:00:00Z").commit()
    assert _stored_keys(state) == []


def test_a_first_to_me_read_seeds_nothing(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS, [_comment(101, created_at=LATER)], etag='W/"v1"')
    transport.serve(f"https://api.github.com/repos/owner/repo2/issues/7/comments?per_page=100", [], etag='W/"o1"')
    app = _app(transport, state)
    _read_and_commit(app, Target(recipient=ME))
    assert _stored_keys(state) == []


@pytest.mark.parametrize("shape", ["one-hundred", "link-next"])
def test_a_window_of_100_or_with_next_seeds_nothing(tmp_path, shape):
    state, transport, app = _delivering(tmp_path)
    if shape == "one-hundred":
        transport.serve(COMMENTS_SINCE, _quiet(99) + [_comment(101, created_at=LATER)], etag='W/"v1"')
    else:
        transport.serve(COMMENTS_SINCE, _quiet() + [_comment(101, created_at=LATER)], etag='W/"v1"',
                        link=f'<{COMMENTS_SINCE}&page=2>; rel="next"')
        transport.serve(COMMENTS_SINCE + "&page=2", [], etag='W/"p2"')
    _read_and_commit(app)
    assert _stored_keys(state) == []
    _read_and_commit(app)
    assert all("If-None-Match" not in r["headers"] for r in transport.requests)


def test_a_record_whose_cursor_is_not_the_page_start_is_unconditional(tmp_path):
    """A same-second change of `seen` (or any other cursor drift) means the record does not speak for this start."""
    state, transport, app = _delivering(tmp_path)
    _read_and_commit(app)
    stored = _cache(state).get(app.backend._read_key(GENERAL, None, None))
    CursorStore(state, ME).save(
        channel_cursor_key("general"),
        Cursor(position=stored.cursor.position, at=stored.cursor.at, seen=[*stored.cursor.seen, "999"]),
    )
    _read_and_commit(app)
    assert transport.statuses[-1] == 200 and transport.sent_inm() is None


def test_keys_of_different_recipient_and_mentioned_modes_do_not_share_a_seed(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, [_comment(100, created_at=NEW_AT), _comment(101, created_at=LATER)], etag='W/"v1"')
    transport.serve(OTHER_SINCE, [], etag='W/"o1"')
    for key in (recipient_cursor_key(ME, "general"), recipient_cursor_key(ME, "other")):
        CursorStore(state, ME).save(key, CURSOR)
    app = _app(transport, state)
    _read_and_commit(app, Target(recipient=ME))
    keys = set(_stored_keys(state))
    assert app.backend._read_key(GENERAL, ME, None) in keys
    assert app.backend._read_key(GENERAL, None, None) not in keys
    assert app.backend._read_key(GENERAL, None, ME) not in keys
    assert app.backend._read_key(GENERAL, "other-recipient", None) not in keys
    # another identity has its own validator file and never sees this record
    assert _stored_keys(state, "mylinuxpool-rev-w1-2") == []


def test_a_seed_that_meets_a_changed_listing_re_seeds_the_url_actually_queried(tmp_path):
    """The 200 answered by the OLD url must record that old url, not the url of the new cursor."""
    state, transport, app = _delivering(tmp_path)
    _read_and_commit(app)
    transport.serve(COMMENTS_SINCE, _quiet() + [_comment(101, created_at=LATER), _comment(102, created_at=LATER)], etag='W/"v2"')
    _read_and_commit(app)
    record = _cache(state).get(app.backend._read_key(GENERAL, None, None))
    assert record.url == COMMENTS_SINCE and record.etag == 'W/"v2"'
    _read_and_commit(app)
    assert transport.statuses[-1] == 304
