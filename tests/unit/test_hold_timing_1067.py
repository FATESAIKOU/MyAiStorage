import _guard

import fcntl
import shutil
import subprocess
import time

import pytest

from agora import backoff, background, lease, stage_timing, store
from test_upload_batch import env, _stage  # noqa: F401

EPOCH = 1_700_000_000.0
ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"    # any name the lease and the edit lock accept; nothing is sent


class Clock:
    """The one clock these tests run on: the `time` name the store reads, and stage_timing's clock.

    `sleep` moves it forward, so nothing waits on the real clock. `hooks` run after every move."""

    def __init__(self):
        self.t = 0.0
        self.hooks = []

    def monotonic(self):
        return self.t

    def time(self):
        return EPOCH + self.t

    def sleep(self, seconds):
        self.t += seconds
        for hook in list(self.hooks):
            hook(self.t)

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(store, "time", c)
    monkeypatch.setattr(stage_timing, "clock", c.monotonic)
    monkeypatch.setattr(store, "LOCK_POLL_S", 0.5)       # exact steps, so the waits add up to whole seconds
    return c


class Rclone:
    """Stands in for the one subprocess call under `Drive._run`: a call takes the seconds `next` set for it.

    A call that would outlast its own limit is stopped at the limit, as `_communicate` does."""

    def __init__(self, clock, monkeypatch):
        self.clock = clock
        self.queue = []
        monkeypatch.setattr(store, "_communicate", self)

    def next(self, seconds):
        self.queue.append(seconds)

    def __call__(self, cmd, timeout):
        took = self.queue.pop(0) if self.queue else 0.0
        if timeout is not None and took > timeout:
            self.clock.t += timeout
            raise subprocess.TimeoutExpired(cmd, timeout, stderr=b"")
        self.clock.t += took
        return subprocess.CompletedProcess(cmd, 0, b"", b"")


def shutil_done(paths, ulid):
    """The push took this entry: it leaves the outbox, as a sent one does."""
    shutil.rmtree(paths.outbox / ulid)


def _fields(line: str) -> dict:
    return dict(part.split("=", 1) for part in line.split()[1:])


def _timing_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("agora-upload-timing ")]


def _acquire(drive, clock, rc, ulid, settle=8):
    """The real `Leases.acquire_all`. Its drive edges are stubs that cost rclone time on the fake clock:
    a look that finds another holder whose lease ran out, the write, the settle, and a look that finds ours."""
    other = {"state": "held", "holder": {"owner_id": "other", "host": "h", "agent": "a",
                                          "expires_at": lease.timestamp(0), "lease_epoch": 1}}
    mine = {"state": "held", "holder": {"owner_id": "me", "host": "host-a", "agent": "a",
                                         "expires_at": lease.timestamp(EPOCH + 10**9), "lease_epoch": 2}}
    rows = [other, mine]
    ls = lease.Leases(drive, waiter=clock.sleep, monotonic=clock.monotonic, settle=settle)
    ls._who = lambda: ("me", "host-a")

    def inspect(value):
        rc.next(0.5)
        drive._run("lsjson", root=False)
        return rows.pop(0)

    def write(value, data):
        rc.next(0.5)
        drive._run("copyto", root=False)
    ls.inspect = inspect
    ls._write = write
    return ls.acquire_all([ulid])


def _hold_the_session_lock(paths, clock, ulid, seconds):
    """Another writer holds `edit-locks/<ulid>.lock` for `seconds` of fake time from now."""
    folder = paths.state / "edit-locks"
    folder.mkdir(parents=True, exist_ok=True)
    holder = open(folder / f"{ulid}.lock", "a+", encoding="utf-8")
    fcntl.flock(holder, fcntl.LOCK_EX)
    release_at = clock.t + seconds

    def release(now):
        if now >= release_at and not holder.closed:
            holder.close()                 # closing the one open file is what lets the flock go
    clock.hooks.append(release)


def test_c1_every_second_of_the_hold_lands_in_one_field_and_the_nine_add_up(env, clock, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "全部")
    rc = Rclone(clock, monkeypatch)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    armed = [False]
    real_md5 = store.md5_file

    def slow_md5(path):                    # local work only while the push below is running
        if armed[0]:
            clock.t += 7.0
        return real_md5(path)
    monkeypatch.setattr(store, "md5_file", slow_md5)

    def push(drive, paths_, **kw):
        rc.next(5.0)
        drive._run("about", root=False)                  # outside every stage: other_drive
        with drive.stage("列表"):
            rc.next(1.0)
            drive._run("lsjson", root=False)
        with drive.stage("copy raw"):
            rc.next(2.0)
            drive._run("copyto", root=False)
        with drive.stage("copy session.md"):
            rc.next(3.0)
            drive._run("copyto", root=False)
        with drive.stage("確認列表"):
            rc.next(4.0)
            drive._run("lsjson", root=False)
        assert _acquire(drive, clock, rc, ulid) == {ulid: None}      # lease_wait 8 s, other_drive 1.5 s
        _hold_the_session_lock(paths_, clock, ulid, 6.0)
        with store.session_write_lock(paths_, ulid):                 # session_lock 6 s
            pass
        armed[0] = True
        store._md5_deadlined(paths.outbox / ulid / "session.md", None)   # local 7 s
        armed[0] = False
        clock.t += 2.5                                               # Python outside every span: unattributed
        shutil_done(paths_, ulid)
        return []
    monkeypatch.setattr(store, "push_outbox", push)

    assert background.run(paths, notices=True) == 0
    lines = _timing_lines(capsys.readouterr().err)
    assert len(lines) == 1
    assert _fields(lines[0]) == {
        "hold_ms": "40000", "rounds": "1", "entries": "1", "trash": "0",
        "listing_ms": "1000", "copy_raw_ms": "2000", "copy_session_ms": "3000", "confirm_listing_ms": "4000",
        "other_drive_ms": "6500", "lease_wait_ms": "8000", "session_lock_ms": "6000", "local_ms": "7000",
        "id_list_ms": "0", "delete_ms": "0",                         # #1070 C-2: nothing in this hold asks for them
        "unattributed_ms": "2500", "drive_calls": "8", "drive_max_ms": "5000", "drive_timeouts": "0",
        "at": str(int(EPOCH + 40)),
    }
    nine = ["listing_ms", "copy_raw_ms", "copy_session_ms", "confirm_listing_ms",
            "other_drive_ms", "lease_wait_ms", "session_lock_ms", "local_ms", "unattributed_ms"]
    assert sum(int(_fields(lines[0])[k]) for k in nine) == 40000


def test_c2_rclone_inside_a_stage_counts_for_the_stage_only_and_a_span_inside_a_span_is_not_counted_twice(
        env, clock, monkeypatch):
    paths = store.Paths.from_env()
    rc = Rclone(clock, monkeypatch)
    drive = store.Drive(paths)
    drive.stage_totals = totals = {}
    with stage_timing.holding(totals):
        with drive.stage("列表"):
            rc.next(1.0)
            drive._run("lsjson", root=False)
        with stage_timing.span("local"):
            clock.t += 2.0
            with stage_timing.span("session_lock"):
                clock.t += 3.0
    assert totals["列表"] == 1.0
    assert totals.get("other_drive", 0.0) == 0.0          # the stage's own call is not "other"
    assert totals["drive_calls"] == 1
    assert totals["local"] == 5.0
    assert totals.get("session_lock", 0.0) == 0.0          # the inner span did not count again


def test_c3_a_timed_out_call_is_counted_as_a_call_and_a_timeout_and_raises_as_before(env, clock, monkeypatch):
    paths = store.Paths.from_env()
    rc = Rclone(clock, monkeypatch)
    drive = store.Drive(paths)
    totals = {}
    with stage_timing.holding(totals):
        rc.next(1.0)
        drive._run("about", root=False)
        rc.next(10.0)                                       # would take 10 s; the limit is 3
        with pytest.raises(store.StoreError, match="超過 3 秒沒有回應"):
            drive._run("about", root=False, timeout=3)
    assert totals["drive_calls"] == 2
    assert totals["drive_max"] == 3.0
    assert totals["drive_timeouts"] == 1
    assert totals["other_drive"] == 4.0                     # the stopped call still took its wall time


def test_c4_acquire_all_settle_is_lease_wait_and_the_looks_around_it_are_other_drive(env, clock, monkeypatch):
    paths = store.Paths.from_env()
    rc = Rclone(clock, monkeypatch)
    drive = store.Drive(paths)
    totals = {}
    with stage_timing.holding(totals):
        assert _acquire(drive, clock, rc, ULID) == {ULID: None}
    assert totals["lease_wait"] == 8.0
    assert totals["other_drive"] == 1.5                     # look, write, look
    assert totals["drive_calls"] == 3


def test_c5_waiting_for_the_session_write_lock_is_session_lock_and_only_that_wait(env, clock, monkeypatch):
    paths = store.Paths.from_env()
    ulid = ULID
    _hold_the_session_lock(paths, clock, ulid, 6.0)
    totals = {}
    with stage_timing.holding(totals):
        with store.session_write_lock(paths, ulid):
            pass
    assert totals["session_lock"] == 6.0
    assert totals.get("local", 0.0) == 0.0


def test_c6_md5_before_and_after_the_send_and_the_batch_build_are_all_local(env, clock, monkeypatch):
    paths = store.Paths.from_env()
    _stage(paths, "本機")
    spent = []
    real_md5, real_build = store.md5_file, store._build_batch

    def timed_md5(path):
        clock.t += 2.0
        spent.append(2.0)
        return real_md5(path)

    def timed_build(*args, **kw):
        clock.t += 4.0
        spent.append(4.0)
        return real_build(*args, **kw)
    monkeypatch.setattr(store, "md5_file", timed_md5)
    monkeypatch.setattr(store, "_build_batch", timed_build)
    totals = {}
    with stage_timing.holding(totals):
        store.upload_batch(store.Drive(paths), paths)
    assert len(spent) >= 3                                  # two md5 reads and a build, at least
    assert totals["local"] == sum(spent)


def test_c7_inline_and_push_all_collect_nothing_and_print_no_line(env, clock, monkeypatch, capsys):
    paths = store.Paths.from_env()
    todo = [_stage(paths, "行內")]
    seen = []

    def push(drive, paths_, **kw):
        seen.append(stage_timing._acc.get() is not None)
        with drive.stage("列表"):
            clock.t += 1.0
        for ulid in todo:
            shutil_done(paths, ulid)
        todo.clear()
        return []
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)

    # inline: notices=False, no lock passed in
    assert background.run(paths) == 0
    assert seen == [False]
    assert _timing_lines(capsys.readouterr().err) == []

    # push --all: drain.run hands background.run the lock it already holds, with include_parked=True
    todo.append(_stage(paths, "推送"))
    lock = store.hold_upload_lock(paths)
    assert lock is not None
    assert background.run(paths, deadline=None, lock=lock, include_parked=True) == 0
    assert seen == [False, False]
    assert _timing_lines(capsys.readouterr().err) == []


def test_c8_after_a_yield_the_next_hold_starts_its_own_line_from_zero(env, clock, monkeypatch, capsys):
    paths = store.Paths.from_env()
    a, b = (_stage(paths, t) for t in ("甲", "乙"))
    bo = store.backoff_for(paths)
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)
    pending = [False]
    bo.reads_pending = lambda: pending[0]
    monkeypatch.setattr(background, "_give_way_to_reads", lambda p, sleep=None: 0.0)   # no real waiting
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    rounds = []

    def push(drive, paths_, **kw):
        n = len(rounds) + 1
        rounds.append(n)
        with drive.stage("列表"):
            clock.t += 3.0 if n == 1 else 1.0
        if n == 1:
            pending[0] = True                               # a read arrives during round one
            shutil_done(paths, a)
        else:
            pending[0] = False
            shutil_done(paths, b)
        return []
    monkeypatch.setattr(store, "push_outbox", push)

    assert background.run(paths, notices=True) == 0
    lines = [_fields(line) for line in _timing_lines(capsys.readouterr().err)]
    assert [ln["listing_ms"] for ln in lines] == ["3000", "1000"]     # the second hold does not carry the first
    assert [ln["hold_ms"] for ln in lines] == ["3000", "1000"]
    assert [ln["at"] for ln in lines] == [str(int(EPOCH + 3)), str(int(EPOCH + 4))]


@pytest.mark.parametrize("failure", ["exception", "rate-limited"])
def test_c9_the_line_is_fixed_names_and_integers_only_and_is_printed_on_the_way_out(env, clock, monkeypatch, capsys, failure):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "收尾")
    monkeypatch.setattr(background, "_give_way_to_reads", lambda p, sleep=None: 0.0)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)

    def push(drive, paths_, **kw):
        with drive.stage("列表"):
            clock.t += 1.0
        if failure == "exception":
            raise RuntimeError("中斷")
        raise store.RateLimited(backoff.Hold(next_retry_at=store.now() + 60, retry_after=60,
                                             consecutive=1, scope="ab12cd34"))
    monkeypatch.setattr(store, "push_outbox", push)

    if failure == "exception":
        with pytest.raises(RuntimeError):
            background.run(paths, notices=True)
    else:
        assert background.run(paths, notices=True) == 0     # a window ends the run quietly, as before
    lines = _timing_lines(capsys.readouterr().err)
    assert len(lines) == 1
    names = [part.split("=", 1)[0] for part in lines[0].split()[1:]]
    assert names == ["hold_ms", "rounds", "entries", "trash", "listing_ms", "copy_raw_ms", "copy_session_ms",
                     "confirm_listing_ms", "other_drive_ms", "lease_wait_ms", "session_lock_ms", "local_ms",
                     "id_list_ms", "delete_ms", "unattributed_ms", "drive_calls", "drive_max_ms", "drive_timeouts", "at"]
    values = [part.split("=", 1)[1] for part in lines[0].split()[1:]]
    assert all(v.lstrip("-").isdigit() for v in values)
    assert _fields(lines[0])["at"] == str(int(EPOCH + 1))
    assert ulid not in lines[0] and str(paths.state) not in lines[0] and "收尾" not in lines[0]


def test_c9b_an_unreadable_clock_skips_the_line_and_the_lock_is_still_let_go(env, clock, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "壞時刻")
    monkeypatch.setattr(background, "_give_way_to_reads", lambda p, sleep=None: 0.0)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)

    def push(drive, paths_, **kw):
        shutil_done(paths_, ulid)
        return []
    monkeypatch.setattr(store, "push_outbox", push)

    def bad_now():
        raise ValueError("AGORA_NOW 寫壞了")
    monkeypatch.setattr(store, "now", bad_now)

    assert background.run(paths, notices=True) == 0          # the run is not changed by its own timing line
    assert _timing_lines(capsys.readouterr().err) == []      # no line, because the clock could not be read
    assert not store.uploader_is_running(paths)              # and the upload lock was let go all the same
