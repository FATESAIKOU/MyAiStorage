import _guard

# #802 (P1 of #701): C-R20 — the usage record says why each `read` request went
# out and what its answer showed (`read_mode`), and which read it belongs to
# (`run`). Design: docs/design-notes/701-github-api-usage.md §8.5.5 and §8.5.8
# (R20). Fake transport and in-process fakes only: no network, no real GitHub,
# no credentials, no real state directory.

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
import re

import pytest

from _angareion_fakes import StaticResolver
from angareion import reqmeta
from angareion.backend import Cursor, Target
from angareion.client import Angareion
from angareion.github import GitHubIssuesBackend, HttpResponse
from angareion.state import CursorStore, channel_cursor_key
from angareion.usage import UsageTransport
from test_angareion_read_validator import (
    COMMENTS,
    COMMENTS_SINCE,
    CURSOR,
    GENERAL,
    ME,
    Transport,
    _app,
    _cache,
    _comment,
    _quiet,
    _read_and_commit,
)

LATER = "2026-10-10T12:30:00Z"  # later than CURSOR.at, so the next read's window differs
RUN = re.compile(r"[0-9a-f]{8}")


@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    """The pre-window behaviour, so the first read needs no served window URL."""
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")


class Sink:
    def __init__(self):
        self.records = []

    def append(self, record):
        self.records.append(record)


class Inner:
    """A transport that answers one canned response (the usage tests' fake)."""

    def __init__(self, result):
        self.result = result

    def request(self, *args, **kwargs):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _app_with_usage(transport, state, sink, **kwargs):
    """The shared read app, with the fake transport behind the usage wrapper."""
    return _app(UsageTransport(transport, log=sink, identity=ME, command="read"), state, **kwargs)


def _rows(sink):
    return [record.fields() for record in sink.records]


def _modes(sink):
    return [row.get("read_mode") for row in _rows(sink)]


def _texts(batch):
    return [message.content for message in batch.messages]


def _world(tmp_path):
    """A channel at CURSOR with nothing new: one quiet read seeds the validator (v1)."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    sink = Sink()
    app = _app_with_usage(transport, state, sink)
    _read_and_commit(app)
    assert [row["status"] for row in _rows(sink)] == [200]
    return state, transport, sink, app


# -- R20: seed / validator -------------------------------------------------------------


def test_r20_a_quiet_read_is_a_seed_and_the_next_one_is_a_validator(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    sink = Sink()
    app = _app_with_usage(transport, state, sink)

    assert _texts(_read_and_commit(app)) == []
    first = _rows(sink)
    assert [row["status"] for row in first] == [200]
    assert first[0]["read_mode"] == reqmeta.SEED
    assert first[0]["conditional"] is False
    assert RUN.fullmatch(first[0]["run"]) and first[0]["command"] == "read"
    # no URL, channel, issue or message may ride along with the label
    assert "general" not in json.dumps(first[0]) and "http" not in json.dumps(first[0])

    assert _texts(_read_and_commit(app)) == []
    second = _rows(sink)[1:]
    assert [row["status"] for row in second] == [304]
    assert second[0]["read_mode"] == reqmeta.VALIDATOR
    assert second[0]["conditional"] is True
    assert second[0]["run"] != first[0]["run"], "one read one run, another read another"


# -- R20: delivery ---------------------------------------------------------------------


def test_r20_a_delivering_read_is_a_delivery(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet() + [_comment(101, created_at=LATER)], etag='W/"v1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    sink = Sink()
    app = _app_with_usage(transport, state, sink)

    assert _texts(_read_and_commit(app)) == ["message 101"]
    first = _rows(sink)
    assert [row["status"] for row in first] == [200]
    assert first[0]["read_mode"] == reqmeta.DELIVERY

    # C-R14 seeded the delivery: the next quiet read is a 304 in another run.
    assert _read_and_commit(app).messages == []
    second = _rows(sink)[1:]
    assert [row["status"] for row in second] == [304]
    assert second[0]["read_mode"] == reqmeta.VALIDATOR
    assert second[0]["run"] != first[0]["run"]


def test_r20_a_delivery_answered_by_a_confirmed_validator_is_still_a_delivery(tmp_path):
    """The validator was sent and the answer was 200 with a new message: a delivery, not a `validator`."""
    state, transport, sink, app = _world(tmp_path)
    transport.serve(COMMENTS_SINCE, _quiet() + [_comment(102, created_at=LATER)], etag='W/"v2"')

    assert _texts(_read_and_commit(app)) == ["message 102"]
    row = _rows(sink)[-1]
    assert row["status"] == 200 and row["conditional"] is True
    assert row["read_mode"] == reqmeta.DELIVERY


# -- R20: --since / window -------------------------------------------------------------


def test_r20_a_since_read_is_a_since(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    since = "2026-10-10T11:00:00Z"
    transport.serve(f"{COMMENTS}&since=2026-10-10T11%3A00%3A00Z", [_comment(101, created_at=LATER)], etag='W/"s1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    sink = Sink()
    app = _app_with_usage(transport, state, sink)

    app.read(Target(channel="general"), since=since).commit()

    assert _modes(sink) == [reqmeta.SINCE]
    assert _rows(sink)[0]["conditional"] is False


def test_r20_a_window_first_read_is_a_window_even_when_it_delivers(tmp_path, monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "72")
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(f"{COMMENTS}&since=2026-10-07T12%3A00%3A00Z", _quiet(), etag='W/"w1"')
    sink = Sink()
    cache = _cache(state)
    resolver = StaticResolver([GENERAL])
    backend = GitHubIssuesBackend(
        resolver,
        token="fake_token",
        transport=UsageTransport(transport, log=sink, identity=ME, command="read"),
        read_validators=cache,
        read_generation="gen-1",
    )
    app = Angareion(
        backend, CursorStore(state, ME), resolver, ME,
        read_validators=cache, wall_clock=lambda: datetime(2026, 10, 10, 12, 0, tzinfo=timezone.utc),
    )

    batch = _read_and_commit(app, Target(channel="general"))

    assert batch.messages, "the window read delivers; the read itself still fixes its mode"
    assert [row["status"] for row in _rows(sink)] == [200]
    assert _rows(sink)[0]["read_mode"] == reqmeta.WINDOW
    assert _rows(sink)[0]["conditional"] is False


# -- R20: multipage / time -------------------------------------------------------------


def test_r20_a_listing_that_spans_pages_is_multipage_in_one_run(tmp_path):
    state = tmp_path / "state"
    transport = Transport()
    page_two = f"{COMMENTS_SINCE}&page=2"
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"', link=f'<{page_two}>; rel="next"')
    transport.serve(page_two, [], etag='W/"p2"')
    CursorStore(state, ME).save(channel_cursor_key("general"), CURSOR)
    sink = Sink()
    app = _app_with_usage(transport, state, sink)

    _read_and_commit(app)

    rows = _rows(sink)
    assert [row["status"] for row in rows] == [200, 200], "two requests, no 304: nothing is seeded (C-R2)"
    assert [row["read_mode"] for row in rows] == [reqmeta.MULTIPAGE, reqmeta.MULTIPAGE]
    assert len({row["run"] for row in rows}) == 1, "the pages of one read are one run"

    _read_and_commit(app)
    later = _rows(sink)[2:]
    assert [row["read_mode"] for row in later] == [reqmeta.MULTIPAGE, reqmeta.MULTIPAGE]
    assert len({row["run"] for row in later}) == 1
    assert later[0]["run"] != rows[0]["run"]


def test_r20_a_time_cursor_page_seeds_like_any_other_page(tmp_path):
    """C-R16 (#804) removed the time cursor's exclusion: this page now seeds, then validates."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(f"{COMMENTS}&since=2026-10-10T12%3A00%3A00Z", [_comment(1)], etag='W/"t1"')
    CursorStore(state, ME).save(channel_cursor_key("general"), Cursor(at="2026-10-10T12:00:00Z"))
    sink = Sink()
    app = _app_with_usage(transport, state, sink)

    _read_and_commit(app)

    assert _modes(sink) == [reqmeta.SEED]
    assert _rows(sink)[0]["status"] == 200 and _rows(sink)[0]["conditional"] is False

    assert _read_and_commit(app).messages == []
    assert _rows(sink)[1]["status"] == 304
    assert _rows(sink)[1]["read_mode"] == reqmeta.VALIDATOR
    assert _rows(sink)[1]["conditional"] is True


def test_r20_a_first_read_that_cannot_seed_is_a_first(tmp_path):
    """A first read of a page the server gives no ETag for: nothing can be seeded, so it stays `first`."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS, [], etag=None)
    sink = Sink()
    app = _app_with_usage(transport, state, sink)

    _read_and_commit(app, Target(channel="general"))

    assert _modes(sink) == [reqmeta.FIRST]
    assert _rows(sink)[0]["conditional"] is False


def test_r20_a_read_that_does_not_validate_is_no_validator(tmp_path):
    """The backend's own read without `conditional`: there is no validator, by the caller's choice."""
    state = tmp_path / "state"
    transport = Transport()
    transport.serve(COMMENTS_SINCE, _quiet(), etag='W/"v1"')
    sink = Sink()
    backend = _app_with_usage(transport, state, sink).backend

    backend.read(GENERAL, CURSOR, explicit_since=False)

    assert _modes(sink) == [reqmeta.NO_VALIDATOR]
    assert _rows(sink)[0]["conditional"] is False


# -- the label itself, and the boundary of a marked read -------------------------------


def test_r20_the_nine_modes_are_the_designed_ones_and_the_summarizer_agrees():
    module = _script("usage_script_r20")
    assert reqmeta.MODES == {
        "first", "window", "time", "no-validator", "seed", "validator", "since", "multipage", "delivery",
    }
    assert module.READ_MODES == reqmeta.MODES


def test_r20_reqmeta_stays_io_free_and_below_github_and_usage():
    """C-R20's dependency direction: `reqmeta` reads and writes nothing and imports no angareion module."""
    source = (Path(__file__).resolve().parents[2] / "src/angareion/reqmeta.py").read_text(encoding="utf-8")
    for forbidden in ("open(", "Path(", "os.", "socket.", "urllib.", "from angareion", "import angareion"):
        assert forbidden not in source, forbidden


def test_r20_the_offline_summarizer_reads_a_labelled_record():
    module = _script("usage_script_r20b")
    row = {
        "version": 1, "at": "2026-01-01T00:00:00Z", "identity": "project-pm-w1", "command": "read",
        "method": "GET", "path_class": "issue_comments", "status": 200, "conditional": False,
        "read_mode": "seed", "run": "abcd1234",
    }
    assert module.valid(row)
    assert not module.valid(dict(row, read_mode="not-a-mode"))
    assert not module.valid(dict(row, run="ABCD1234"))
    assert not module.valid(dict(row, unknown_key=1))
    assert module.valid({key: value for key, value in row.items() if key not in ("read_mode", "run")})


def test_r20_a_record_outside_a_marked_read_carries_no_label():
    sink = Sink()
    response = UsageTransport(Inner(HttpResponse(200, {}, b"[]")), log=sink).request("GET", "/repos/a/b/issues")
    assert response.status == 200
    assert "read_mode" not in sink.records[0].fields() and "run" not in sink.records[0].fields()


def test_r20_a_label_is_written_once_the_answer_is_known_and_a_fault_does_not_escape():
    sink = Sink()
    with reqmeta.mark(reqmeta.NO_VALIDATOR, "abcd1234") as label:
        response = UsageTransport(Inner(HttpResponse(200, {}, b"[]")), log=sink).request("GET", "/repos/a/b/issues")
        assert response.status == 200 and sink.records == [], "a delivery or a seed is not known yet"
        label.set(reqmeta.SEED)
    assert [row["read_mode"] for row in _rows(sink)] == [reqmeta.SEED]
    assert _rows(sink)[0]["run"] == "abcd1234"

    class Bad:
        def append(self, record):
            raise OSError("private failure")

    with reqmeta.mark("not-a-mode") as bad:
        assert UsageTransport(Inner(HttpResponse(200, {}, b"")), log=Bad()).request("GET", "/") is not None
    assert bad.mode is None, "an unknown mode is dropped, not written"


def test_r20_current_is_none_outside_a_mark_and_the_label_inside():
    assert reqmeta.current() is None
    with reqmeta.mark(reqmeta.WINDOW, "01234567") as label:
        assert reqmeta.current() is label
        assert (label.mode, label.run) == (reqmeta.WINDOW, "01234567")
    assert reqmeta.current() is None


def _script(name):
    path = Path(__file__).resolve().parents[2] / "scripts/angareion_usage.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
