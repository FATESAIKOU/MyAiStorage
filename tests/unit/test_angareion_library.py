"""Unit tests for the library layer: wait polls check, read moves the cursor (D2/D4/v5)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
import threading

# These pre-window contracts exercise the documented from-start mode.
import pytest


@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")


from _angareion_fakes import StaticResolver, entity
from angareion.backend import Cursor, Target
from angareion.fake_backend import FakeBackend
from angareion.client import POLL_INTERVAL_SECONDS, READ_CONCURRENCY, Angareion
from angareion.messages import Message
from angareion.state import CursorStore, channel_cursor_key, recipient_cursor_key

ME = "mylinuxpool-impl-w1-1"
PM = "mypmo-pm-m1"
GENERAL = entity(channel="general", issue=10)
OTHER = entity(channel="other", backend="github-2", repo="owner/repo2", issue=7)


def _make_msg(
    channel: str = "general",
    msg_id: str = "01AAAA",
    at: str = "2026-10-10T12:00:00+00:00",
    to: str | None = ME,
) -> Message:
    return Message(from_=PM, to=to, channel=channel, content="hello", id=msg_id, at=at)


class CountingBackend(FakeBackend):
    """FakeBackend that counts check calls and records the timeout budgets."""

    def __init__(self, resolver):
        super().__init__(resolver)
        self.check_calls = 0
        self.check_timeouts: list[float | None] = []

    def check(self, entity_, cursor, *, recipient=None, timeout=None):
        self.check_calls += 1
        self.check_timeouts.append(timeout)
        return super().check(entity_, cursor, recipient=recipient, timeout=timeout)


def _backend(resolver=None, *, clock=None) -> FakeBackend:
    resolver = resolver or StaticResolver([GENERAL, OTHER])
    backend = FakeBackend(resolver, clock=clock)
    backend.add_entity("general", number=10)
    backend.add_entity("other", number=7, repo="owner/repo2")
    return backend


def _app(tmp_path, backend=None) -> Angareion:
    resolver = StaticResolver([GENERAL, OTHER])
    backend = backend or _backend(resolver)
    store = CursorStore(tmp_path, ME)
    return Angareion(backend, store, resolver, ME)


def test_wait_timeout_zero_checks_once_and_returns_false_when_empty(tmp_path):
    backend = CountingBackend(StaticResolver([GENERAL, OTHER]))
    app = _app(tmp_path, backend)

    def forbidden(*_args):
        raise AssertionError("timeout 0 must neither sleep nor consult the clock")

    assert app.wait(Target(channel="general"), 0, sleeper=forbidden, clock=forbidden) is False
    assert backend.check_calls == 1
    # Non-blocking: one check with the backend's own default timeout (30s), not a tiny one.
    assert backend.check_timeouts == [None]


def test_wait_caps_each_network_budget_at_thirty_seconds(tmp_path):
    """A long --timeout must not hand the backend an hour-long request budget (W1)."""
    from angareion.client import CHECK_TIMEOUT_CAP_SECONDS, CHECK_TIMEOUT_FLOOR_SECONDS

    backend = CountingBackend(StaticResolver([GENERAL, OTHER]))
    app = _app(tmp_path, backend)

    clock = {"now": 1000.0}
    sleeps: list[float] = []

    def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    assert app.wait(
        Target(channel="general"),
        600,
        sleeper=sleeper,
        clock=lambda: clock["now"],
    ) is False
    assert CHECK_TIMEOUT_CAP_SECONDS == 30.0
    assert CHECK_TIMEOUT_FLOOR_SECONDS == 5.0
    assert backend.check_timeouts[0] == 30.0
    assert all(budget is None or budget <= 30.0 for budget in backend.check_timeouts)


def test_wait_gives_a_short_remaining_time_five_seconds(tmp_path):
    backend = CountingBackend(StaticResolver([GENERAL, OTHER]))
    app = _app(tmp_path, backend)

    clock = {"now": 1000.0}
    sleeps: list[float] = []

    def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    assert app.wait(
        Target(channel="general"),
        2.0,
        sleeper=sleeper,
        clock=lambda: clock["now"],
    ) is False
    assert backend.check_timeouts == [5.0, 5.0]  # remaining 2s and 0s both floor at 5
    assert sleeps == [2.0]


def test_wait_timeout_zero_returns_true_with_new_message(tmp_path):
    backend = _backend()
    backend.send(GENERAL, _make_msg())
    app = _app(tmp_path, backend)

    assert app.wait(Target(channel="general"), 0) is True


def test_wait_timeout_zero_does_not_create_a_cursor_file(tmp_path):
    app = _app(tmp_path)

    app.wait(Target(channel="general"), 0)
    assert not app.cursors.path.exists()


def test_wait_polls_until_a_message_arrives(tmp_path):
    backend = _backend()
    app = _app(tmp_path, backend)

    clock = {"now": 1000.0}
    sleeps: list[float] = []

    def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds
        if len(sleeps) == 2:
            backend.send(GENERAL, _make_msg())

    result = app.wait(
        Target(channel="general"),
        600,
        poll_interval=15.0,
        sleeper=sleeper,
        clock=lambda: clock["now"],
    )

    assert result is True
    assert sleeps == [15.0, 15.0]
    assert not app.cursors.path.exists()  # waiting must not write the cursor


def test_wait_times_out_without_sleeping_past_the_deadline(tmp_path):
    backend = CountingBackend(StaticResolver([GENERAL, OTHER]))
    app = _app(tmp_path, backend)

    clock = {"now": 1000.0}
    sleeps: list[float] = []

    def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    result = app.wait(
        Target(channel="general"),
        31.0,
        poll_interval=15.0,
        sleeper=sleeper,
        clock=lambda: clock["now"],
    )

    assert result is False
    assert clock["now"] == 1031.0  # not a second longer
    assert sleeps == [15.0, 15.0, 1.0]
    # Checks at 0s, 15s, 30s and once more at the deadline itself.
    assert backend.check_calls == 4
    # Each check's network budget is min(30s, max(5s, remaining)) (W1).
    assert backend.check_timeouts == [30.0, 16.0, 5.0, 5.0]
    assert not app.cursors.path.exists()


def test_wait_without_timeout_blocks_until_a_message_arrives(tmp_path):
    backend = _backend()
    app = _app(tmp_path, backend)

    clock = {"now": 1000.0}
    sleeps: list[float] = []

    def sleeper(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds
        if len(sleeps) == 3:
            backend.send(GENERAL, _make_msg())

    assert app.wait(
        Target(channel="general"),
        None,
        poll_interval=15.0,
        sleeper=sleeper,
        clock=lambda: clock["now"],
    ) is True
    assert sleeps == [15.0, 15.0, 15.0]


def test_wait_to_me_sees_a_broadcast(tmp_path):
    backend = _backend()
    backend.send(GENERAL, _make_msg(to=None))  # a broadcast counts as "to me"
    app = _app(tmp_path, backend)

    assert app.wait(Target(recipient=ME), 0) is True


def test_default_poll_interval_is_fifteen_seconds():
    assert POLL_INTERVAL_SECONDS == 15.0


def test_read_uses_the_local_cursor_and_advances_it(tmp_path):
    backend = _backend()
    first = _make_msg(msg_id="01AAAA")
    second = _make_msg(msg_id="01BBBB")
    backend.deliver(GENERAL, first, comment_id=1, created_at="2026-10-10T12:00:00Z")
    backend.deliver(GENERAL, second, comment_id=2, created_at="2026-10-10T12:00:01Z")
    app = _app(tmp_path, backend)
    target = Target(channel="general")

    batch = app.read(target)
    assert [m.id for m in batch.messages] == ["01AAAA", "01BBBB"]
    batch.commit()
    stored = json.loads(app.cursors.path.read_text(encoding="utf-8"))
    entry = stored["channel:general"]
    assert set(entry) == {"position", "at", "seen", "pages"}  # C-15: the per-page cursor is added
    assert entry["position"] == "2"
    assert entry["at"] == "2026-10-10T12:00:01Z"
    assert entry["seen"] == ["1", "2"]

    # Nothing new the second time.
    assert app.read(target).messages == []
    assert app.check(target) is False


def test_read_only_advances_the_cursor_when_commit_is_called(tmp_path):
    """Printing happens between read and commit: a broken stdout must not skip messages (L2)."""
    backend = _backend()
    backend.send(GENERAL, _make_msg(msg_id="01AAAA"))
    app = _app(tmp_path, backend)
    target = Target(channel="general")

    batch = app.read(target)
    assert [m.id for m in batch.messages] == ["01AAAA"]
    assert not app.cursors.path.exists()  # not committed yet: the caller still has to print

    batch.commit()
    assert app.cursors.path.exists()


def test_read_with_since_is_inclusive_on_the_backend_time(tmp_path):
    backend = _backend()
    backend.deliver(GENERAL, _make_msg(msg_id="01AAAA"), comment_id=1, created_at="2026-10-10T12:00:00Z")
    backend.deliver(GENERAL, _make_msg(msg_id="01BBBB"), comment_id=2, created_at="2026-10-10T12:00:01Z")
    app = _app(tmp_path, backend)
    target = Target(channel="general")

    # Inclusive: the message recorded exactly at the given time comes back.
    batch = app.read(target, since="2026-10-10T12:00:00Z")
    assert [m.id for m in batch.messages] == ["01AAAA", "01BBBB"]
    batch.commit()
    assert not app.cursors.path.exists()  # `--since` never touches the local cursor

    # A later boundary excludes the earlier message.
    assert [m.id for m in app.read(target, since="2026-10-10T12:00:01Z").messages] == ["01BBBB"]


def test_read_to_me_spans_channels_with_one_cursor_per_channel(tmp_path):
    # #224: a new identity's first "to me" read takes a plain broadcast only from
    # the backend's own time. The fake clock is pinned before the fixture's
    # messages, so the broadcast below is not "older than the first read".
    backend = _backend(clock=lambda: "2026-10-10T09:59:00Z")
    backend.deliver(GENERAL, _make_msg(channel="general", msg_id="01AAAA"), comment_id=1, created_at="2026-10-10T10:00:00Z")
    backend.deliver(OTHER, _make_msg(channel="other", msg_id="01BBBB"), comment_id=2, created_at="2026-10-10T10:01:00Z")
    backend.deliver(GENERAL, _make_msg(channel="general", msg_id="01CCCC", to="other-pm-m1"), comment_id=3, created_at="2026-10-10T10:02:00Z")
    backend.deliver(OTHER, _make_msg(channel="other", msg_id="01DDDD", to=None), comment_id=4, created_at="2026-10-10T10:03:00Z")
    app = _app(tmp_path, backend)
    target = Target(recipient=ME)

    batch = app.read(target)
    assert [m.id for m in batch.messages] == ["01AAAA", "01BBBB", "01DDDD"]
    batch.commit()

    stored = json.loads(app.cursors.path.read_text(encoding="utf-8"))
    assert set(stored) == {
        recipient_cursor_key(ME, "general"),
        recipient_cursor_key(ME, "other"),
    }
    assert stored[recipient_cursor_key(ME, "general")]["position"] == "3"
    assert stored[recipient_cursor_key(ME, "other")]["position"] == "4"

    # Nothing new on the second read.
    assert app.read(target).messages == []


def test_read_to_me_with_since_does_not_touch_any_cursor(tmp_path):
    backend = _backend()
    backend.deliver(GENERAL, _make_msg(msg_id="01AAAA"), comment_id=1, created_at="2026-10-10T12:00:00Z")
    backend.deliver(OTHER, _make_msg(channel="other", msg_id="01BBBB"), comment_id=2, created_at="2026-10-10T12:00:01Z")
    app = _app(tmp_path, backend)

    batch = app.read(Target(recipient=ME), since="2026-10-10T12:00:01Z")
    assert [m.id for m in batch.messages] == ["01BBBB"]
    batch.commit()
    assert not app.cursors.path.exists()


class CoordinatedBackend(FakeBackend):
    """FakeBackend that forces entity reads to overlap and to finish in a pinned order (#417).

    No sleeps and no timing thresholds: a `Barrier` makes the first two reads
    wait for each other (so a sequential read blocks until the barrier times
    out), and a condition variable makes one designated channel finish only
    after every other entity read has finished.
    """

    def __init__(
        self,
        resolver,
        *,
        barrier_pair: tuple[str, str],
        last_finisher: str,
        total_entities: int,
        barrier_timeout: float = 5.0,
    ):
        super().__init__(resolver)
        self._lock = threading.Lock()
        self._finished = threading.Condition(self._lock)
        self._done: set[str] = set()
        self.in_flight = 0
        self.max_in_flight = 0
        self.read_channels: list[str] = []
        self.completion_order: list[str] = []
        self._barrier = threading.Barrier(len(barrier_pair), timeout=barrier_timeout)
        self._barrier_pair = set(barrier_pair)
        self._last_finisher = last_finisher
        self._total_entities = total_entities

    def read(self, entity_, cursor, **kwargs):
        with self._lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self.read_channels.append(entity_.channel)
        try:
            if entity_.channel in self._barrier_pair:
                # Both reads must be inside `read` at the same time; a
                # sequential read never gets a partner and breaks the barrier.
                self._barrier.wait()
            if entity_.channel == self._last_finisher:
                with self._finished:
                    if not self._finished.wait_for(
                        lambda: len(self._done) == self._total_entities - 1,
                        timeout=10.0,
                    ):
                        raise AssertionError(
                            f"{entity_.channel} read waited for the other entity reads but they never finished"
                        )
            return super().read(entity_, cursor, **kwargs)
        finally:
            with self._finished:
                self._done.add(entity_.channel)
                self._finished.notify_all()
            with self._lock:
                self.in_flight -= 1
                self.completion_order.append(entity_.channel)


def test_read_to_me_fetches_entities_concurrently_and_sorts_by_received_time(tmp_path):
    """15 channels are 15 independent listings; they must not queue one by one (#417).

    The three orders are deliberately distinct, so the output can only come
    from the shared sort:

    * submission order = ch00, ch01, …, ch11;
    * completion order ends with ch05 (it waits for every other read), so it is
      not the submission order and not the sorted order either;
    * `received_at` runs opposite to the entity order, so the expected output
      is ch11, ch10, …, ch00 (oldest arrival first).
    """
    channels = [f"ch{i:02d}" for i in range(12)]
    entities = [entity(channel=name, issue=i + 1) for i, name in enumerate(channels)]
    resolver = StaticResolver(entities)
    backend = CoordinatedBackend(
        resolver,
        barrier_pair=("ch00", "ch01"),
        last_finisher="ch05",
        total_entities=len(channels),
    )

    # One message per channel, timestamps falling with the entity order: the
    # output must follow received_at (oldest first), not submission/completion order.
    for i, target in enumerate(entities):
        backend.add_entity(target.channel, number=target.issue)
        backend.deliver(
            target,
            _make_msg(channel=target.channel, msg_id=f"01AAAA{i:02d}"),
            comment_id=i + 1,
            created_at=f"2026-10-10T12:00:{len(channels) - 1 - i:02d}Z",
        )

    store = CursorStore(tmp_path, ME)
    app = Angareion(backend, store, resolver, ME)

    batch = app.read(Target(recipient=ME))

    expected = list(reversed(channels))
    assert sorted(backend.read_channels) == sorted(channels)  # one read per channel
    assert backend.max_in_flight >= 2  # the barrier only clears when both reads overlap
    assert backend.max_in_flight <= READ_CONCURRENCY
    # The fixture really does separate the three orders.
    assert backend.completion_order != channels
    assert backend.completion_order != expected
    assert [m.channel for m in batch.messages] == expected  # oldest arrival first
    keys = [(m.received_at, m.channel, m.id) for m in batch.messages]
    assert keys == sorted(keys)


def test_read_to_me_with_a_single_channel_does_not_start_a_thread_pool(tmp_path, monkeypatch):
    """One job (a to-me read over a single channel) is read inline, not in a pool (#417)."""
    import angareion.client as client_module

    def forbidden(*_args, **_kwargs):
        raise AssertionError("a one-entity to-me read must not start a ThreadPoolExecutor")

    monkeypatch.setattr(client_module, "ThreadPoolExecutor", forbidden)
    resolver = StaticResolver([GENERAL])
    backend = FakeBackend(resolver)
    backend.add_entity("general", number=10)
    backend.deliver(GENERAL, _make_msg(msg_id="01AAAA"), comment_id=1, created_at="2026-10-10T12:00:00Z")
    app = Angareion(backend, CursorStore(tmp_path, ME), resolver, ME)

    assert [m.id for m in app.read(Target(recipient=ME)).messages] == ["01AAAA"]


def test_read_a_single_channel_does_not_start_a_thread_pool(tmp_path, monkeypatch):
    """A `--channel` read has one job; it must not pay the pool's setup cost."""
    import angareion.client as client_module

    def forbidden(*_args, **_kwargs):
        raise AssertionError("a single-entity read must not start a ThreadPoolExecutor")

    monkeypatch.setattr(client_module, "ThreadPoolExecutor", forbidden)
    backend = _backend()
    backend.deliver(GENERAL, _make_msg(msg_id="01AAAA"), comment_id=1, created_at="2026-10-10T12:00:00Z")
    app = _app(tmp_path, backend)

    assert [m.id for m in app.read(Target(channel="general")).messages] == ["01AAAA"]
