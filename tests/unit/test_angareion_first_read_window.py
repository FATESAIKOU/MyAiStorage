import _guard

from datetime import datetime, timezone

import pytest

from _angareion_fakes import StaticResolver, entity
from angareion.backend import Cursor, PageUnavailableError, RetiredPage, Target
from angareion.client import Angareion
from angareion.config import ConfigError, first_read_window
from angareion.fake_backend import FakeBackend
from angareion.messages import Message
from angareion.state import CursorStore, channel_cursor_key

NOW = datetime(2026, 10, 13, 12, tzinfo=timezone.utc)
FLOOR = "2026-10-10T12:00:00Z"
@pytest.fixture(autouse=True)
def clean_window_environment(monkeypatch):
    monkeypatch.delenv("ANGAREION_FIRST_READ_WINDOW_HOURS", raising=False)


ME = "example-impl-w1-1"
CHANNEL = entity(channel="general", issue=10)


def setup(tmp_path, channel=CHANNEL):
    resolver = StaticResolver([channel])
    backend = FakeBackend(resolver, clock=lambda: "2026-10-13T11:00:00Z")
    backend.add_entity("general", number=10)
    store = CursorStore(tmp_path, ME)
    notices = []
    app = Angareion(backend, store, resolver, ME, wall_clock=lambda: NOW, window_notice=notices.append)
    return app, backend, store, notices


def deliver(backend, at, number, to=ME):
    backend.deliver(CHANNEL, Message(from_="example-pm-w1", to=to, channel="general", content=str(number), id=f"01J{number:023d}"), comment_id=number, created_at=at)


def test_c1_config_validation(monkeypatch):
    monkeypatch.delenv("ANGAREION_FIRST_READ_WINDOW_HOURS", raising=False)
    assert first_read_window(NOW) == FLOOR
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "24")
    assert first_read_window(NOW) == "2026-10-12T12:00:00Z"
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")
    assert first_read_window(NOW) is None
    for value in ("", "-1", "1.5", " 1", "99999999999999999999"):
        monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", value)
        with pytest.raises(ConfigError):
            first_read_window(NOW)


def test_c1_c2_boundary_and_time_cursor(tmp_path):
    app, backend, store, notices = setup(tmp_path)
    deliver(backend, "2026-10-10T11:59:59Z", 3)
    deliver(backend, FLOOR, 2)
    batch = app.read(Target(channel="general"))
    assert [m.content for m in batch.messages] == ["2"]
    assert notices == [FLOOR]
    batch.commit()
    assert store.cursor(channel_cursor_key("general")).position == "2"


def test_c3_broadcast_uses_backend_date(tmp_path):
    app, backend, _, _ = setup(tmp_path)
    deliver(backend, "2026-10-13T10:00:00Z", 1, None)
    deliver(backend, "2026-10-13T11:00:00Z", 2, None)
    deliver(backend, FLOOR, 3, ME)
    assert [m.content for m in app.read(Target(recipient=ME)).messages] == ["3", "2"]


def test_c4_c5_empty_page_persists_floor_and_later_advances(tmp_path):
    app, backend, store, _ = setup(tmp_path)
    batch = app.read(Target(channel="general"))
    batch.commit()
    saved = store.cursor(channel_cursor_key("general"))
    assert saved.at == FLOOR and saved.position is None
    assert saved.pages[10].at == FLOOR
    deliver(backend, "2026-10-10T11:00:00Z", 1)
    deliver(backend, FLOOR, 2)
    batch = app.read(Target(channel="general"))
    assert [m.content for m in batch.messages] == ["2"]
    batch.commit()
    assert store.cursor(channel_cursor_key("general")).position == "2"


def test_c6_c7_first_retired_page_failure_does_not_commit(tmp_path):
    channel = entity(channel="general", issue=10)
    from dataclasses import replace
    channel = replace(channel, retired=(RetiredPage(issue=9, until="2026-10-13T11:00:00Z"),))
    app, backend, store, notices = setup(tmp_path, channel)
    backend.set_page_error(9, PageUnavailableError("gone", status=404))
    with pytest.raises(PageUnavailableError):
        app.read(Target(channel="general"))
    assert not store.path.exists()
    assert notices == [FLOOR]


def test_c8_wait_is_noncommitting_and_notifies_once(tmp_path):
    app, backend, store, notices = setup(tmp_path)
    deliver(backend, "2026-10-10T11:00:00Z", 1)
    assert app.wait(Target(channel="general"), 0) is False
    assert notices == [FLOOR]
    assert not store.path.exists()


def test_c9_window_read_does_not_seed_read_validators_and_the_time_cursor_then_does(tmp_path):
    import json
    from angareion.backend import ETagRecord, MemoryETagCache
    from angareion.github import GitHubIssuesBackend, HttpResponse
    from angareion.messages import serialize_message

    class Transport:
        def __init__(self):
            self.requests = []
            self.comments = []

        def request(self, method, url, headers=None, body=None, timeout=None):
            self.requests.append((url, dict(headers or {})))
            return HttpResponse(200, {"etag": '"v1"'}, json.dumps(self.comments).encode())

    resolver = StaticResolver([CHANNEL])
    transport = Transport()
    cache = MemoryETagCache()
    backend = GitHubIssuesBackend(resolver, transport=transport, read_validators=cache, read_generation="test")
    store = CursorStore(tmp_path, ME)
    app = Angareion(backend, store, resolver, ME, wall_clock=lambda: NOW, read_validators=cache)
    target = Target(channel="general")
    key = backend._read_key(CHANNEL, None, None)
    url = backend._full_url(backend._listing_url(CHANNEL, since=FLOOR))
    old_validator = ETagRecord(url, Cursor(at=FLOOR), '"stale"')
    cache.put(key, old_validator)
    # C-9 still holds for the window read itself: it neither reads nor writes the page's
    # validator, even when one matches (#804 / C-R16 kept this part unchanged).
    first = app.read(target)
    assert len(transport.requests) == 1
    assert "since=2026-10-10T12%3A00%3A00Z" in transport.requests[0][0]
    assert "If-None-Match" not in transport.requests[0][1]
    first.commit()
    assert cache.get(key) == old_validator
    message = Message(from_="example-pm-w1", to=ME, channel="general", content="boundary", id="01J00000000000000000000001")
    transport.comments = [{"id": 1, "created_at": FLOOR, "updated_at": FLOOR, "body": serialize_message(message)}]
    # C-R16 (#804): the committed time cursor is now a page start like any other. The matching
    # record is sent, the changed answer is a 200 that delivers, and that read seeds the cursor
    # it leaves behind (the old test asserted the opposite: no send, no seed, no update).
    second = app.read(target)
    assert [m.content for m in second.messages] == ["boundary"]
    assert transport.requests[-1][1].get("If-None-Match") == '"stale"'
    second.commit()
    seeded = cache.get(key)
    assert seeded is not None and seeded != old_validator and seeded.cursor.position == "1"
    assert seeded.url == url  # the URL actually queried, as C-R14 records it
    third = app.read(target)
    third.commit()
    assert transport.requests[-1][1].get("If-None-Match") == '"v1"'


def test_c10_notice_is_one_stderr_line(capsys):
    from angareion.cli import _first_read_window_notice
    _first_read_window_notice(FLOOR)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"First read window starts at {FLOOR}; older messages: angareion log --since {FLOOR}\n"


def test_c1_only_resolves_config_when_needed(tmp_path, monkeypatch):
    app, backend, store, notices = setup(tmp_path)
    target = Target(channel="general")
    store.save(channel_cursor_key("general"), Cursor())
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "invalid")
    batch = app.read(target)
    batch.commit()
    assert notices == []
    store.path.unlink()
    assert app.read(target, since=FLOOR).messages == []
    with pytest.raises(ConfigError):
        app.read(target)
    assert not store.path.exists()


def test_c2_scopes_and_explicit_since(tmp_path):
    app, backend, store, notices = setup(tmp_path)
    deliver(backend, "2026-10-10T11:59:59Z", 1)
    deliver(backend, FLOOR, 2)
    assert [m.content for m in app.read(Target(mentioned=ME)).messages] == ["2"]
    assert [m.content for m in app.read(Target(recipient=ME)).messages] == ["2"]
    assert [m.content for m in app.read(Target(channel="general"), since="2026-10-10T11:00:00Z").messages] == ["1", "2"]
    assert len(notices) == 2
    assert not store.path.exists()


def test_c3_empty_cursor_marks_existing_identity(tmp_path):
    from angareion.state import recipient_cursor_key
    app, backend, store, _ = setup(tmp_path)
    store.save(recipient_cursor_key(ME, "other"), Cursor())
    deliver(backend, FLOOR, 1, None)
    batch = app.read(Target(recipient=ME))
    assert [m.content for m in batch.messages] == ["1"]
    batch.commit()
    assert store.has_to_me_cursor()


def test_c4_first_selection_and_time_fallback(tmp_path):
    from dataclasses import replace
    from angareion.backend import page_base, pages_to_read
    channel = replace(CHANNEL, retired=(
        RetiredPage(issue=8, until="2026-10-10T11:00:00Z"),
        RetiredPage(issue=9, until="2026-10-12T12:00:00Z"),
    ))
    app, backend, store, _ = setup(tmp_path, channel)
    assert [p.issue for p in pages_to_read(channel, Cursor())] == [9, 10]
    batch = app.read(Target(channel="general"))
    batch.commit()
    saved = store.cursor(channel_cursor_key("general"))
    assert set(saved.pages) == {8, 9, 10}
    assert page_base(saved, 8).at == FLOOR
    assert [p.issue for p in pages_to_read(channel, saved)] == [8, 9, 10]
    old = Message(from_="example-pm-w1", to=ME, channel="general", content="old", id="01J00000000000000000000001")
    boundary = Message(from_="example-pm-w1", to=ME, channel="general", content="boundary", id="01J00000000000000000000002")
    backend.deliver(channel, old, comment_id=1, created_at="2026-10-10T11:00:00Z", page=8)
    backend.deliver(channel, boundary, comment_id=2, created_at=FLOOR, page=8)
    batch = app.read(Target(channel="general"))
    assert [m.content for m in batch.messages] == ["boundary"]
    batch.commit()
    assert store.cursor(channel_cursor_key("general")).pages[8].position == "2"


def test_c6_retry_recomputes_floor_and_can_lose_old_edge(tmp_path):
    app, backend, store, notices = setup(tmp_path)
    deliver(backend, FLOOR, 1)
    backend.set_page_error(10, PageUnavailableError("offline", status=404))
    with pytest.raises(PageUnavailableError):
        app.read(Target(channel="general"))
    assert not store.path.exists()
    backend.set_page_error(10, None)
    app.wall_clock = lambda: datetime(2026, 10, 13, 13, tzinfo=timezone.utc)
    assert app.read(Target(channel="general")).messages == []
    assert notices == [FLOOR, "2026-10-10T13:00:00Z"]


def test_c7_first_read_zero_still_fails_retired_page(tmp_path, monkeypatch):
    from dataclasses import replace
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")
    channel = replace(CHANNEL, retired=(RetiredPage(issue=9, until="2026-10-13T11:00:00Z"),))
    app, backend, store, notices = setup(tmp_path, channel)
    backend.set_page_error(9, PageUnavailableError("gone", status=404))
    with pytest.raises(PageUnavailableError):
        app.read(Target(channel="general"))
    assert notices == [] and not store.path.exists()
    store.save(channel_cursor_key("general"), Cursor())
    batch = app.read(Target(channel="general"))
    assert len(batch.warnings) == 1


def test_c8_poll_reuses_floor_and_one_notice(tmp_path):
    app, _, store, notices = setup(tmp_path)
    now = [0.0]
    ticks = []
    app.wall_clock = lambda: (ticks.append(1) or NOW)
    assert not app.wait(Target(channel="general"), 2, poll_interval=1,
                        clock=lambda: now[0], sleeper=lambda n: now.__setitem__(0, now[0] + n))
    assert ticks == [1] and notices == [FLOOR]
    assert not store.path.exists()


def test_c7_mixed_batch_failure_preserves_all_cursors(tmp_path):
    from angareion.state import recipient_cursor_key
    other = entity(channel="other", issue=20)
    resolver = StaticResolver([CHANNEL, other])
    backend = FakeBackend(resolver, clock=lambda: "2026-10-13T11:00:00Z")
    store = CursorStore(tmp_path, ME)
    original = Cursor(position="1", at=FLOOR, seen=["1"])
    store.save(recipient_cursor_key(ME, "general"), original)
    msg = Message(from_="example-pm-w1", to=ME, channel="general", content="new", id="01J00000000000000000000002")
    backend.deliver(CHANNEL, msg, comment_id=2, created_at=FLOOR)
    backend.set_page_error(20, PageUnavailableError("gone", status=404))
    app = Angareion(backend, store, resolver, ME, wall_clock=lambda: NOW)
    with pytest.raises(PageUnavailableError):
        app.read(Target(recipient=ME))
    assert store.cursor(recipient_cursor_key(ME, "general")) == original
    assert recipient_cursor_key(ME, "other") not in store._load()


def test_c7_second_listing_page_failure_does_not_commit(tmp_path):
    from angareion.backend import BackendError
    from angareion.github import GitHubIssuesBackend, HttpResponse

    class Transport:
        def request(self, method, url, headers=None, body=None, timeout=None):
            if "page=2" in url:
                return HttpResponse(500, {}, b'{}')
            link = '<https://api.github.com/repos/owner/repo/issues/10/comments?per_page=100&page=2>; rel="next"'
            return HttpResponse(200, {"link": link}, b'[]')

    resolver = StaticResolver([CHANNEL])
    store = CursorStore(tmp_path, ME)
    app = Angareion(GitHubIssuesBackend(resolver, transport=Transport()), store, resolver, ME, wall_clock=lambda: NOW)
    with pytest.raises(BackendError):
        app.read(Target(channel="general"))
    assert not store.path.exists()


def test_c9_wait_cache_is_only_for_one_wait(tmp_path):
    from angareion.backend import MemoryETagCache
    from angareion.github import GitHubIssuesBackend, HttpResponse

    class Transport:
        def __init__(self):
            self.headers = []

        def request(self, method, url, headers=None, body=None, timeout=None):
            self.headers.append(dict(headers or {}))
            if (headers or {}).get("If-None-Match"):
                return HttpResponse(304, {}, b'')
            return HttpResponse(200, {"etag": '"v1"'}, b'[]')

    resolver = StaticResolver([CHANNEL])
    transport = Transport()
    persistent = MemoryETagCache()
    backend = GitHubIssuesBackend(resolver, transport=transport, etag_cache=persistent)
    app = Angareion(backend, CursorStore(tmp_path, ME), resolver, ME, wall_clock=lambda: NOW)
    clock = [0.0]
    assert not app.wait(Target(channel="general"), 1, poll_interval=1,
                        clock=lambda: clock[0], sleeper=lambda n: clock.__setitem__(0, clock[0] + n))
    assert "If-None-Match" not in transport.headers[0]
    assert transport.headers[1].get("If-None-Match") == '"v1"'
    assert persistent._records == {}
    assert not app.wait(Target(channel="general"), 0)
    assert "If-None-Match" not in transport.headers[-1]
    assert not app.cursors.path.exists()


def test_c2_github_filters_created_at_before_advancing(tmp_path):
    import json
    from angareion.github import GitHubIssuesBackend, HttpResponse
    from angareion.messages import serialize_message

    def comment(number, at):
        message = Message(from_="example-pm-w1", to=ME, channel="general", content=str(number), id=f"01J{number:023d}")
        return {"id": number, "created_at": at, "updated_at": "2026-10-13T12:00:00Z", "body": serialize_message(message)}

    class Transport:
        def request(self, method, url, headers=None, body=None, timeout=None):
            return HttpResponse(200, {}, json.dumps([comment(99, "2026-10-10T11:00:00Z"), comment(2, FLOOR)]).encode())

    resolver = StaticResolver([CHANNEL])
    store = CursorStore(tmp_path, ME)
    app = Angareion(GitHubIssuesBackend(resolver, transport=Transport()), store, resolver, ME, wall_clock=lambda: NOW)
    batch = app.read(Target(channel="general"))
    assert [m.content for m in batch.messages] == ["2"]
    batch.commit()
    assert store.cursor(channel_cursor_key("general")).position == "2"


def test_c7_flush_failure_keeps_window_uncommitted(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from angareion.cli import build_parser, cmd_read

    class BrokenOutput:
        def write(self, text):
            return len(text)
        def flush(self):
            raise OSError("flush failed")

    app, backend, store, _ = setup(tmp_path)
    deliver(backend, FLOOR, 1)
    app.store.ensure_fresh = lambda: None
    args = build_parser().parse_args(["read", "--channel", "general", "--json"])
    with monkeypatch.context() as scoped:
        scoped.setattr(sys, "stdout", BrokenOutput())
        with pytest.raises(OSError, match="flush failed"):
            cmd_read(args, SimpleNamespace(identity=ME), app, "")
    assert not store.path.exists()
    assert [m.content for m in app.read(Target(channel="general")).messages] == ["1"]


def test_c9_incomplete_wait_scan_never_advances(tmp_path):
    import json
    from angareion.backend import BackendError, MemoryETagCache
    from angareion.github import GitHubIssuesBackend, HttpResponse
    from angareion.messages import serialize_message

    message = Message(from_="example-pm-w1", to=ME, channel="general", content="old", id="01J00000000000000000000001")
    payload = json.dumps([{"id": 1, "created_at": "2026-10-09T12:00:00Z", "body": serialize_message(message)}]).encode()
    link = '<https://api.github.com/repos/owner/repo/issues/10/comments?per_page=100&page=2>; rel="next"'

    class Transport:
        def request(self, method, url, headers=None, body=None, timeout=None):
            if "page=2" in url:
                return HttpResponse(500, {}, b'{}')
            return HttpResponse(200, {"link": link}, payload)

    resolver = StaticResolver([CHANNEL])
    backend = GitHubIssuesBackend(resolver, transport=Transport())
    scan = {}
    with pytest.raises(BackendError):
        backend.check(CHANNEL, Cursor(), window=FLOOR, window_cache=MemoryETagCache(), window_scan=scan)
    assert scan == {}


def test_first_read_single_page_request_count_before_and_after(tmp_path):
    from angareion.github import GitHubIssuesBackend, HttpResponse

    class Transport:
        def __init__(self):
            self.urls = []
        def request(self, method, url, headers=None, body=None, timeout=None):
            self.urls.append(url)
            return HttpResponse(200, {}, b'[]')

    resolver = StaticResolver([CHANNEL])
    transport = Transport()
    backend = GitHubIssuesBackend(resolver, transport=transport)
    backend.read(CHANNEL, Cursor(), first_read=True, explicit_since=False)
    before = len(transport.urls)
    app = Angareion(backend, CursorStore(tmp_path, ME), resolver, ME, wall_clock=lambda: NOW)
    app.read(Target(channel="general"))
    after = len(transport.urls) - before
    assert (before, after) == (1, 1)
    assert "since=" not in transport.urls[0]
    assert "since=2026-10-10T12%3A00%3A00Z" in transport.urls[1]


def test_c1_zero_reads_old_messages_without_notice(tmp_path, monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")
    app, backend, _, notices = setup(tmp_path)
    deliver(backend, "2026-10-09T12:00:00Z", 1)
    assert [m.content for m in app.read(Target(channel="general")).messages] == ["1"]
    assert notices == []


def test_c5_nonempty_and_empty_pages_survive_reload(tmp_path):
    from dataclasses import replace
    channel = replace(CHANNEL, retired=(RetiredPage(issue=9, until="2026-10-13T11:00:00Z"),))
    app, backend, _, _ = setup(tmp_path, channel)
    message = Message(from_="example-pm-w1", to=ME, channel="general", content="old page", id="01J00000000000000000000001")
    backend.deliver(channel, message, comment_id=1, created_at=FLOOR, page=9)
    app.read(Target(channel="general")).commit()
    reloaded = CursorStore(tmp_path, ME)
    saved = reloaded.cursor(channel_cursor_key("general"))
    assert saved.position == "1" and saved.pages[9].position == "1"
    assert saved.pages[10].position is None and saved.pages[10].at == FLOOR
    assert reloaded.dropped_old_format == set()


@pytest.mark.parametrize("status", [403, 404, 410])
def test_c7_github_first_read_retired_4xx_fails(tmp_path, status):
    from dataclasses import replace
    from angareion.github import GitHubIssuesBackend, HttpResponse
    channel = replace(CHANNEL, retired=(RetiredPage(issue=9, until="2026-10-13T11:00:00Z"),))

    class Transport:
        def request(self, method, url, headers=None, body=None, timeout=None):
            if "/issues/9/" in url:
                return HttpResponse(status, {}, b'{"message":"unavailable"}')
            return HttpResponse(200, {}, b'[]')

    resolver = StaticResolver([channel])
    store = CursorStore(tmp_path, ME)
    app = Angareion(GitHubIssuesBackend(resolver, transport=Transport()), store, resolver, ME, wall_clock=lambda: NOW)
    with pytest.raises(PageUnavailableError):
        app.read(Target(channel="general"))
    assert not store.path.exists()


def test_c7_competing_cursor_change_is_not_overwritten(tmp_path):
    app, backend, store, _ = setup(tmp_path)
    deliver(backend, FLOOR, 1)
    batch = app.read(Target(channel="general"))
    competing = Cursor(position="9", at="2026-10-13T12:00:00Z", seen=["9"])
    store.save(channel_cursor_key("general"), competing)
    batch.commit()
    assert store.cursor(channel_cursor_key("general")) == competing


def test_existing_channel_keeps_backend_arrival_order(tmp_path):
    app, backend, store, _ = setup(tmp_path)
    store.save(channel_cursor_key("general"), Cursor())
    deliver(backend, "2026-10-13T11:00:00Z", 1)
    deliver(backend, "2026-10-13T10:00:00Z", 2)
    assert [m.content for m in app.read(Target(channel="general")).messages] == ["1", "2"]


def test_c7_held_commit_lock_replays_first_read(tmp_path):
    from angareion.state import _flock, _lock_path_for
    app, backend, store, _ = setup(tmp_path)
    deliver(backend, FLOOR, 1)
    first = app.read(Target(channel="general"))
    with _flock(_lock_path_for(store.path), blocking=True) as locked:
        assert locked
        first.commit()
    assert not store.path.exists()
    assert [m.content for m in app.read(Target(channel="general")).messages] == ["1"]


@pytest.mark.parametrize("error", [KeyboardInterrupt(), RuntimeError("network failed")])
def test_c7_interrupted_read_does_not_commit(tmp_path, monkeypatch, error):
    app, backend, store, _ = setup(tmp_path)
    def fail(*args, **kwargs):
        raise error
    monkeypatch.setattr(backend, "read", fail)
    with pytest.raises(type(error)):
        app.read(Target(channel="general"))
    assert not store.path.exists()


def test_c9_wait_cache_distinguishes_window_scope_and_page():
    from dataclasses import replace
    from angareion.backend import MemoryETagCache
    from angareion.github import GitHubIssuesBackend, HttpResponse

    class Transport:
        def __init__(self):
            self.headers = []
        def request(self, method, url, headers=None, body=None, timeout=None):
            self.headers.append(dict(headers or {}))
            if (headers or {}).get("If-None-Match"):
                return HttpResponse(304, {}, b'')
            return HttpResponse(200, {"etag": '"v1"'}, b'[]')

    resolver = StaticResolver([CHANNEL])
    transport = Transport()
    backend = GitHubIssuesBackend(resolver, transport=transport)
    cache, scan = MemoryETagCache(), {}
    def check(page, floor, **scope):
        return backend.check(page, Cursor(), window=floor, window_cache=cache, window_scan=scan, **scope)
    assert not check(CHANNEL, FLOOR)
    assert not check(CHANNEL, FLOOR)
    assert transport.headers[-1].get("If-None-Match") == '"v1"'
    assert not check(CHANNEL, FLOOR, recipient=ME)
    assert "If-None-Match" not in transport.headers[-1]
    assert not check(CHANNEL, "2026-10-11T12:00:00Z")
    assert "If-None-Match" not in transport.headers[-1]
    assert not check(replace(CHANNEL, issue=11), FLOOR)
    assert "If-None-Match" not in transport.headers[-1]


def test_c1_no_targets_does_not_resolve_invalid_setting(tmp_path, monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "invalid")
    resolver = StaticResolver([])
    app = Angareion(FakeBackend(resolver), CursorStore(tmp_path, ME), resolver, ME, wall_clock=lambda: NOW)
    assert app.read(Target(recipient=ME)).messages == []
    assert app.wait(Target(recipient=ME), 0) is False


def test_c9_finding_message_does_not_advance_wait_scan():
    import json
    from angareion.backend import MemoryETagCache
    from angareion.github import GitHubIssuesBackend, HttpResponse
    from angareion.messages import serialize_message
    message = Message(from_="example-pm-w1", to=ME, channel="general", content="new", id="01J00000000000000000000001")
    payload = json.dumps([{"id": 1, "created_at": FLOOR, "body": serialize_message(message)}]).encode()
    class Transport:
        def request(self, method, url, headers=None, body=None, timeout=None):
            return HttpResponse(200, {}, payload)
    resolver = StaticResolver([CHANNEL])
    backend = GitHubIssuesBackend(resolver, transport=Transport())
    scan = {}
    assert backend.check(CHANNEL, Cursor(), window=FLOOR, window_cache=MemoryETagCache(), window_scan=scan)
    assert scan == {}


def test_unselected_retired_page_keeps_window_with_positioned_main(tmp_path):
    from dataclasses import replace
    from angareion.backend import pages_to_read
    channel = replace(CHANNEL, retired=(
        RetiredPage(issue=8, until="2026-10-09T12:00:00Z"),
        RetiredPage(issue=9, until="2026-10-12T12:00:00Z"),
    ))
    app, backend, store, _ = setup(tmp_path, channel)
    old = Message(from_="example-pm-w1", to=ME, channel="general", content="OLD-R8", id="01J00000000000000000000001")
    backend.deliver(channel, old, comment_id=1, created_at="2026-09-20T12:00:00Z", page=8)
    deliver(backend, "2026-10-10T13:00:00Z", 2)
    assert [p.issue for p in pages_to_read(channel, Cursor())] == [9, 10]
    first = app.read(Target(channel="general"))
    assert [m.content for m in first.messages] == ["2"]
    first.commit()
    saved = store.cursor(channel_cursor_key("general"))
    assert saved.position == "2"
    assert [p.issue for p in pages_to_read(channel, saved)] == [8, 9, 10]
    assert app.read(Target(channel="general")).messages == []
    assert saved.pages[8] == Cursor(at=FLOOR)


def test_backend_read_requires_explicit_boolean_mode(tmp_path):
    app, backend, store, _ = setup(tmp_path)
    cursor = Cursor(at=FLOOR)
    with pytest.raises(TypeError):
        backend.read(CHANNEL, cursor)
    for bad in (None, 0, "false"):
        with pytest.raises(TypeError):
            backend.read(CHANNEL, cursor, explicit_since=bad)
    deliver(backend, FLOOR, 2)
    assert backend.read(CHANNEL, cursor, explicit_since=True).cursor == cursor
    assert backend.read(CHANNEL, cursor, explicit_since=False).cursor.position == "2"
    store.save(channel_cursor_key("general"), cursor)
    app.read(Target(channel="general"), since=FLOOR).commit()
    assert store.cursor(channel_cursor_key("general")) == cursor
    app.read(Target(channel="general")).commit()
    assert store.cursor(channel_cursor_key("general")).position == "2"
