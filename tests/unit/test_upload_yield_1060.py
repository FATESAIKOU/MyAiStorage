import _guard

import os
import shutil
import sys
import time
from types import SimpleNamespace

import pytest

from agora import backoff, background, cache, stage_timing, store
from test_upload_batch import env, _stage  # noqa: F401


def _fake_push(paths, ulid_names, *, remove=(), on_round=None):
    """A stand-in for the detached round: the `remove` names leave the outbox, the rest stay; other calls go real."""
    calls = []
    real = store.push_outbox

    def push(drive, paths_, warn=store.warn, notices=False, **kw):
        if not notices:
            return real(drive, paths_, warn=warn, notices=notices, **kw)
        calls.append(sorted(n for n in ulid_names.values() if (paths.outbox / n).is_dir()))   # what this round found
        if on_round:
            on_round(len(calls))         # before the removal: a test may still copy what this round sends
        for key in remove:
            name = ulid_names[key]
            if (paths.outbox / name).is_dir():
                shutil.rmtree(paths.outbox / name)
                break
        return []
    return calls, push


def _holds(monkeypatch):
    """Every upload-lock take, as its `blocking` flag; the hook may answer None to a blocking take."""
    taken, real = [], store.hold_upload_lock
    box = {"none_when_blocking": False}

    def hold(paths, blocking=False):
        taken.append(blocking)
        if blocking and box["none_when_blocking"]:
            return None
        return real(paths, blocking=blocking)
    monkeypatch.setattr(store, "hold_upload_lock", hold)
    return taken, box


def _give_way(monkeypatch, hook):
    """Replace only the detached give-way; `hook(paths)` runs where a read would be waited for."""
    events = []

    def give(paths, sleep=None):
        events.append("give")
        hook(paths)
    monkeypatch.setattr(background, "_give_way_to_reads", give)
    return events


def test_c1_yield_after_one_round_lets_a_waiting_push_in_and_the_background_resumes(env, monkeypatch):
    paths = store.Paths.from_env()
    a, b, c = (_stage(paths, t) for t in ("甲", "乙", "丙"))
    bo = store.backoff_for(paths)
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)
    pending = [False]
    bo.reads_pending = lambda: pending[0]
    order = []

    def on_round(n):
        order.append(f"round:{n}")
        pending[0] = True        # a read arrives while the first round is being sent
    names = {"a": a, "b": b, "c": c}
    calls, push = _fake_push(paths, names, remove=("a", "c"), on_round=on_round)
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    taken, _ = _holds(monkeypatch)

    def hook(p):
        order.append("give")
        if pending[0]:
            assert not store.uploader_is_running(p), "the lock must be free while we give way"
            assert cache.push(p, [b], {}) == (1, 0)     # the waiting push gets the lock and finishes
            order.append("push")
            pending[0] = False
    _give_way(monkeypatch, hook)

    assert background.run(paths, notices=True) == 0
    assert order == ["give", "round:1", "give", "push", "round:2"]   # the push ran before the next round
    # first take; the hook's own uploader_is_running check (a non-blocking take); the push's take; the blocking retake
    assert taken == [False, False, False, True]
    assert len(calls) == 2
    assert not store.waiting_ulids(paths)


def test_c1_without_a_waiting_read_the_lock_is_not_released_again(env, monkeypatch):
    paths = store.Paths.from_env()
    a, b = (_stage(paths, t) for t in ("甲", "乙"))
    bo = store.backoff_for(paths)
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)
    bo.reads_pending = lambda: False
    _, push = _fake_push(paths, {"a": a, "b": b}, remove=("a", "b"))
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    taken, _ = _holds(monkeypatch)
    events = _give_way(monkeypatch, lambda p: None)

    assert background.run(paths, notices=True) == 0
    assert taken == [False]          # one hold for both rounds: no yield, no extra release
    assert events == ["give"]        # the first give-way only


def test_c3_a_failed_entry_is_not_sent_again_after_the_yield_when_nothing_changed(env, monkeypatch):
    paths = store.Paths.from_env()
    x, y = (_stage(paths, t) for t in ("失敗", "成功"))
    saved = paths.state / "saved-y"
    bo = store.backoff_for(paths)
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)
    pending = [False]
    bo.reads_pending = lambda: pending[0]

    def on_round(n):
        if n == 1:
            shutil.copytree(paths.outbox / y, saved)     # Y goes; X fails and stays
            pending[0] = True
    calls, push = _fake_push(paths, {"x": x, "y": y}, remove=("y",), on_round=on_round)
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    taken, _ = _holds(monkeypatch)

    def hook(p):
        if pending[0]:
            pending[0] = False
            shutil.copytree(saved, paths.outbox / y)     # the same version comes back during the yield
    _give_way(monkeypatch, hook)

    assert background.run(paths, notices=True) == 0
    assert len(calls) == 1                                # seen carried over: the same set is not tried again
    assert taken == [False, True]
    assert (paths.outbox / x).is_dir() and (paths.outbox / y).is_dir()


def test_c3_a_blocking_take_that_fails_ends_quietly_and_the_entries_stay(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    x, y = (_stage(paths, t) for t in ("失敗", "成功"))
    bo = store.backoff_for(paths)
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)
    pending = [False]
    bo.reads_pending = lambda: pending[0]
    calls, push = _fake_push(paths, {"x": x, "y": y}, remove=("y",),
                             on_round=lambda n: pending.__setitem__(0, True))
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    taken, box = _holds(monkeypatch)
    box["none_when_blocking"] = True
    _give_way(monkeypatch, lambda p: None)

    assert background.run(paths, notices=True) == 0          # the run ends; it does not count as the lock
    assert taken == [False, True] and len(calls) == 1        # no second round was run without the lock
    assert (paths.outbox / x).is_dir()                       # what is left stays for the next command
    err = capsys.readouterr().err
    assert "背景上傳結束，剩下 1 筆" in err


def test_c2_a_long_push_wait_keeps_its_read_intent_fresh_and_removes_it(env, monkeypatch):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True)
    offset = [0.0]
    bo = store.backoff_for(paths)
    fake_now = lambda: time.time() + offset[0]          # the fake clock: real time plus what the test waited
    bo.wall = fake_now
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)

    class IntentClockOS:
        """backoff's own `os`: a touch stamps the fake clock, so a waited-on intent ages as the test says."""
        def __getattr__(self, name):
            return getattr(os, name)

        def utime(self, path, times=None, **kw):
            now = fake_now()
            os.utime(path, (now, now))
    monkeypatch.setattr(backoff, "os", IntentClockOS())
    real_take = store.acquire_upload_lock_nb
    tries, fresh = [], []

    def take(p):
        tries.append(1)
        return None if len(tries) <= 3 else real_take(p)

    def sleep(_):
        offset[0] += 61
        fresh.append(bo.reads_pending())
    monkeypatch.setattr(store, "acquire_upload_lock_nb", take)
    monkeypatch.setattr(cache, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + offset[0], sleep=sleep))

    assert cache.push(paths, [], {}) == (0, 0)
    assert fresh == [True, True, True] and offset[0] > 120      # still fresh after more than 120 s of waiting
    assert list((paths.state / backoff.INTENT_DIR).iterdir()) == []   # gone once the lock was taken


def test_c2_an_interrupted_push_wait_also_removes_its_read_intent(env, monkeypatch):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True)
    bo = store.backoff_for(paths)
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)

    def take(p):
        raise RuntimeError("中斷")
    monkeypatch.setattr(store, "acquire_upload_lock_nb", take)
    with pytest.raises(RuntimeError):
        cache.push(paths, [], {})
    assert list((paths.state / backoff.INTENT_DIR).iterdir()) == []


def _timing_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("agora-upload-timing ")]


class _Clock:
    """Stands in for the `time` name of one module: monotonic is the test's, the rest is the real module."""

    def __init__(self, now):
        self.now = now

    def __getattr__(self, name):
        return getattr(time, name)

    def monotonic(self):
        return self.now[0]


def test_c4_detached_timing_line_has_counts_and_stage_seconds_but_no_identifiers(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "計時")
    clock = [0.0]
    monkeypatch.setattr(store, "time", _Clock(clock))
    monkeypatch.setattr(background, "time", _Clock(clock))
    monkeypatch.setattr(stage_timing, "clock", lambda: clock[0])     # #1067: the hold is timed on this clock
    monkeypatch.setattr(store, "now", lambda: 1700000000.0)
    _give_way(monkeypatch, lambda p: None)

    def push(drive, paths_, **kw):
        with drive.stage("列表"):
            clock[0] += 1.5
        with drive.stage("copy raw"):
            clock[0] += .5
        shutil.rmtree(paths.outbox / ulid)
        return []
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    real_say, held_when_printed = background._say_timing, []

    def say(*args):
        held_when_printed.append(store.uploader_is_running(paths))   # C-4: the line goes before the lock is let go
        real_say(*args)
    monkeypatch.setattr(background, "_say_timing", say)

    assert background.run(paths, notices=True) == 0
    assert held_when_printed == [True]
    lines = _timing_lines(capsys.readouterr().err)
    assert len(lines) == 1
    fields = dict(part.split("=", 1) for part in lines[0].split()[1:])
    assert fields == {"hold_ms": "2000", "rounds": "1", "entries": "1", "trash": "0",
                      "listing_ms": "1500", "copy_raw_ms": "500",
                      "copy_session_ms": "0", "confirm_listing_ms": "0",
                      "other_drive_ms": "0", "lease_wait_ms": "0", "session_lock_ms": "0", "local_ms": "0",
                      "id_list_ms": "0", "delete_ms": "0",
                      "unattributed_ms": "0", "drive_calls": "0", "drive_max_ms": "0", "drive_timeouts": "0",
                      "at": "1700000000"}
    assert ulid not in lines[0] and str(paths.state) not in lines[0] and "計時" not in lines[0]


def test_c4_inline_run_prints_no_timing_line(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "行內")

    def push(drive, paths_, **kw):
        with drive.stage("列表"):
            pass
        shutil.rmtree(paths.outbox / ulid)
        return []
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)

    assert background.run(paths) == 0                  # notices=False: inline, push, and drain
    assert _timing_lines(capsys.readouterr().err) == []


def test_c4_a_timing_line_that_cannot_be_written_changes_nothing(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "寫不出")
    real_err = sys.stderr

    class Broken:
        def write(self, text):
            if text.startswith("agora-upload-timing"):
                raise OSError("disk full")
            return real_err.write(text)

        def flush(self):
            real_err.flush()
    monkeypatch.setattr(background, "sys", SimpleNamespace(stderr=Broken()))
    _give_way(monkeypatch, lambda p: None)

    def push(drive, paths_, **kw):
        shutil.rmtree(paths.outbox / ulid)
        return []
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)

    assert background.run(paths, notices=True) == 0
    assert not store.waiting_ulids(paths)


# ---- C-5 (#1065): the four existing rules that the yield and the timing line rest on -------

def test_c5_inline_and_push_all_never_give_way_between_rounds(env, monkeypatch):
    """Mutation: drop `notices` from the yield test -> the lock is let go and taken again."""
    paths = store.Paths.from_env()
    bo = store.backoff_for(paths)
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)
    bo.reads_pending = lambda: True                       # a read is always waiting
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    taken, _ = _holds(monkeypatch)
    events = _give_way(monkeypatch, lambda p: None)       # `events` gets "give" for every give-way asked
    for include_parked in (False, True):                  # inline, then the `push --all` shape
        a, b = (_stage(paths, t) for t in ("甲", "乙"))
        calls = []

        def push(drive, paths_, notices=False, **kw):
            calls.append(notices)
            shutil.rmtree(paths.outbox / (a if len(calls) == 1 else b), ignore_errors=True)
            return []
        monkeypatch.setattr(store, "push_outbox", push)
        assert background.run(paths, include_parked=include_parked) == 0
        assert calls == [False, False]                    # both rounds ran in one hold, not detached
    assert events == []                                   # never asked to give way
    assert taken == [False, False]                        # one hold per run, no retake


def test_c5_every_retake_runs_a_round_before_it_may_give_way_again(env, monkeypatch):
    """Mutation: drop `rounds and` from the yield test -> a retake yields with nothing sent.
    The read answers are finite, so the mutant ends here instead of spinning."""
    paths = store.Paths.from_env()
    a, b = (_stage(paths, t) for t in ("甲", "乙"))
    bo = store.backoff_for(paths)
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)
    answers = [True, True, False]                         # asked only where the code asks
    bo.reads_pending = lambda: answers.pop(0) if answers else False
    calls, push = _fake_push(paths, {"a": a, "b": b}, remove=("a", "b"))
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    taken, _ = _holds(monkeypatch)
    events = _give_way(monkeypatch, lambda p: None)

    assert background.run(paths, notices=True) == 0
    assert taken == [False, True]                         # one yield: the retake is blocking
    assert len(calls) == 2 and len(events) == 2           # the retake sent a round before it could yield again
    assert not store.waiting_ulids(paths)


def test_c5_a_nested_stage_of_the_same_name_is_counted_once(env, monkeypatch):
    """Mutation: drop `before is None` -> the inner stage adds its own seconds on top of the outer."""
    paths = store.Paths.from_env()
    clock = [0.0]
    monkeypatch.setattr(store, "time", _Clock(clock))
    drive = store.Drive(paths)
    drive.stage_totals = {}
    with drive.stage("列表"):
        clock[0] += 1.0
        with drive.stage("列表"):
            clock[0] += 0.5
        clock[0] += 0.5
    assert drive.stage_totals == {"列表": 2.0}


def test_c5_the_timing_line_counts_the_trash_queue_it_saw(env, monkeypatch, capsys):
    """Mutation: drop `trash +=` (or reset it) -> the line says trash=0 while two were queued."""
    paths = store.Paths.from_env()
    ulid = _stage(paths, "垃圾")
    queued = {"on": False}
    monkeypatch.setattr(store, "queued_for_trash", lambda p: {"t1", "t2"} if queued["on"] else set())

    def push(drive, paths_, **kw):
        shutil.rmtree(paths.outbox / ulid)
        queued["on"] = True                               # the round leaves two sessions for the trash
        return []

    def trash(p, d):
        queued["on"] = False                              # the purge that follows clears them
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", trash)
    _give_way(monkeypatch, lambda p: None)

    assert background.run(paths, notices=True) == 0
    lines = _timing_lines(capsys.readouterr().err)
    assert len(lines) == 1 and " trash=2 " in lines[0] + " "
