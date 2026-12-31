import _guard

import errno
import fcntl
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import builtins

import pytest

from agora import background, cli, store
from agora import deadline as dl
from test_upload_batch import env, _stage, _kept_header  # noqa: F401

ALIVE = store.ALIVE_LOCK


def _alive_path(paths):
    return paths.state / ALIVE


def _alive_conflict(paths):
    """True only when a shared holder of the alive file exists - the upload lock does not count."""
    paths.state.mkdir(parents=True, exist_ok=True)
    fd = open(_alive_path(paths), "a+")
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        fd.close()


def _rounds(monkeypatch, paths, plan, on_round=None):
    """Fake detached/inline round: call n removes the ULIDs in `plan[n-1]`; `on_round(n)` runs first."""
    calls = []

    def push(drive, paths_, notices=False, **kw):
        n = len(calls) + 1
        calls.append(n)
        if on_round:
            on_round(n)
        for ulid in (plan[n - 1] if n <= len(plan) else []):
            shutil.rmtree(paths.outbox / ulid, ignore_errors=True)
        return []
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    return calls


def _reads(bo, answers):
    """`reads_pending` answers from the list in order, then False."""
    left = list(answers)
    bo.reads_pending = lambda: left.pop(0) if left else False


def _backoff(monkeypatch):
    bo = store.backoff_for(store.Paths.from_env())
    monkeypatch.setattr(store, "backoff_for", lambda p: bo)
    return bo


_HOLDER = ("import fcntl, sys\n"
           "f = open(sys.argv[1], 'a+')\n"
           "fcntl.flock(f, fcntl.LOCK_SH)\n"
           "print('READY', flush=True)\n"
           "sys.stdin.read()\n")


def _spawn_holder(path):
    """A separate process holding the shared alive lock, like another detached uploader."""
    proc = subprocess.Popen([sys.executable, "-c", _HOLDER, str(path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "READY"
    return proc


# ---- C-1 生命週期 --------------------------------------------------------------------------

def test_c1_a_detached_run_holds_the_alive_lock_through_its_rounds_and_its_give_way(env, monkeypatch):
    paths = store.Paths.from_env()
    a, b = (_stage(paths, t) for t in ("甲", "乙"))
    bo = _backoff(monkeypatch)
    _reads(bo, [True])                                    # a read waits after the first round
    seen = []
    calls = _rounds(monkeypatch, paths, [[a], [b]],
                    on_round=lambda n: seen.append((n, _alive_conflict(paths))))
    gives = []
    monkeypatch.setattr(background, "_give_way_to_reads",
                        lambda p, sleep=None: gives.append(store.uploader_alive(p)) or 0.0)

    assert background.run(paths, notices=True) == 0
    assert calls == [1, 2]                                # the retake ran its round
    assert gives == [True, True]                          # alive at the first give-way and at the second
    assert seen == [(1, True), (2, True)]                 # and inside each round
    assert not store.uploader_alive(paths)                # gone once the run has returned


def test_c1_the_alive_file_is_one_inode_and_is_never_replaced(env, monkeypatch):
    paths = store.Paths.from_env()
    a = _stage(paths, "一")
    _rounds(monkeypatch, paths, [[a]])
    assert background.run(paths, notices=True) == 0
    first = os.stat(_alive_path(paths)).st_ino
    b = _stage(paths, "二")
    _rounds(monkeypatch, paths, [[b]])
    assert background.run(paths, notices=True) == 0
    assert _alive_path(paths).exists()
    assert os.stat(_alive_path(paths)).st_ino == first


def test_c1_inline_and_push_all_never_take_the_alive_lock(env, monkeypatch):
    paths = store.Paths.from_env()
    a, b = (_stage(paths, t) for t in ("甲", "乙"))
    _backoff(monkeypatch)
    seen = []
    _rounds(monkeypatch, paths, [[a], [b]], on_round=lambda n: seen.append(_alive_conflict(paths)))
    assert background.run(paths) == 0                     # inline
    assert seen == [False, False]
    c, d = (_stage(paths, t) for t in ("丙", "丁"))
    seen.clear()
    _rounds(monkeypatch, paths, [[c], [d]], on_round=lambda n: seen.append(_alive_conflict(paths)))
    assert background.run(paths, include_parked=True) == 0   # push --all
    assert seen == [False, False]


def test_c1_two_detached_holders_coexist_and_only_the_last_one_to_go_clears_the_probe(env):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    one = _spawn_holder(_alive_path(paths))
    two = _spawn_holder(_alive_path(paths))
    try:
        assert store.uploader_alive(paths)
        one.stdin.close()                                 # a clean exit
        one.wait()
        assert store.uploader_alive(paths), "the second holder is still alive"
        two.kill()                                        # a death: the OS closes its descriptor
        two.wait()
        assert not store.uploader_alive(paths)
    finally:
        for proc in (one, two):
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def test_c1_a_failed_open_of_the_alive_lock_uploads_as_before(env, monkeypatch):
    paths = store.Paths.from_env()
    a = _stage(paths, "失敗開檔")
    (paths.state / store.ALIVE_LOCK).mkdir(parents=True)       # a directory where the lock file goes: open() really fails
    assert store.hold_alive(paths) is None
    calls = _rounds(monkeypatch, paths, [[a]])
    assert background.run(paths, notices=True) == 0
    assert calls == [1] and not store.waiting_ulids(paths)


def test_c1_a_failed_flock_of_the_alive_lock_uploads_as_before(env, monkeypatch):
    paths = store.Paths.from_env()
    a = _stage(paths, "失敗上鎖")
    real = fcntl.flock

    def flock(fd, op):
        if op == fcntl.LOCK_SH:
            raise OSError(errno.EIO, "injected")
        return real(fd, op)
    monkeypatch.setattr(fcntl, "flock", flock)
    opened = _record_alive_opens(monkeypatch)
    assert store.hold_alive(paths) is None
    assert opened and all(f.closed for f in opened), "the failed take must close its descriptor"
    calls = _rounds(monkeypatch, paths, [[a]])
    assert background.run(paths, notices=True) == 0
    assert calls == [1] and not store.waiting_ulids(paths)


def test_c1_a_blocking_take_waits_for_a_probe_that_is_letting_go(env, monkeypatch):
    """Mutation: a non-blocking take -> the run starts with no alive lock and `got` is None."""
    paths = store.Paths.from_env()
    a = _stage(paths, "阻塞")
    paths.state.mkdir(parents=True, exist_ok=True)
    probe = open(_alive_path(paths), "a+")
    fcntl.flock(probe, fcntl.LOCK_EX)                     # a probe is mid-look
    asked = threading.Event()
    real = fcntl.flock

    def flock(fd, op):
        if op == fcntl.LOCK_SH:
            asked.set()
        return real(fd, op)
    monkeypatch.setattr(fcntl, "flock", flock)
    got = []
    real_hold = store.hold_alive

    def hold(p):
        fd = real_hold(p)
        got.append(fd is not None)
        return fd
    monkeypatch.setattr(store, "hold_alive", hold)
    seen = []
    calls = _rounds(monkeypatch, paths, [[a]], on_round=lambda n: seen.append(_alive_conflict(paths)))
    results = {}
    worker = threading.Thread(target=lambda: results.update(rc=background.run(paths, notices=True)))
    worker.start()
    assert asked.wait(timeout=10)                         # the take has begun
    fcntl.flock(probe, fcntl.LOCK_UN)
    probe.close()
    worker.join(10)
    assert not worker.is_alive(), "worker did not finish"
    assert results == {"rc": 0} and got == [True]
    assert calls == [1] and seen == [True]


# ---- C-2 探測 -------------------------------------------------------------------------------

@pytest.mark.parametrize("who", ["none", "shared", "exclusive", "upload"])
def test_c2_the_probe_sees_a_shared_holder_another_probe_or_the_upload_lock(env, who):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    held = None
    if who == "shared":
        held = open(_alive_path(paths), "a+")
        fcntl.flock(held, fcntl.LOCK_SH)
    elif who == "exclusive":
        held = open(_alive_path(paths), "a+")
        fcntl.flock(held, fcntl.LOCK_EX)
    elif who == "upload":
        held = store.hold_upload_lock(paths)
    try:
        assert store.uploader_alive(paths) is (who != "none")
    finally:
        if held is not None:
            held.close()


def test_c2_an_io_error_while_probing_is_unknown_and_counts_as_maybe_alive(env, monkeypatch):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    real = fcntl.flock

    def flock(fd, op):
        if op == (fcntl.LOCK_EX | fcntl.LOCK_NB):
            raise OSError(errno.EIO, "injected")
        return real(fd, op)
    monkeypatch.setattr(fcntl, "flock", flock)
    assert store.uploader_alive(paths) is True


def test_c2_a_state_directory_that_cannot_be_opened_is_unknown_too(tmp_path, monkeypatch):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setenv("AGORA_STATE_DIR", str(blocker))
    paths = store.Paths.from_env()
    assert store.uploader_alive(paths) is True


def test_c2_the_probe_releases_the_lock_so_the_next_take_works(env):
    paths = store.Paths.from_env()
    assert store.uploader_alive(paths) is False
    fd = store.hold_alive(paths)
    assert fd is not None
    try:
        assert store.uploader_alive(paths) is True
    finally:
        fd.close()
    assert store.uploader_alive(paths) is False


# ---- C-3 最後寫回 -----------------------------------------------------------------------------

class _Clock:
    def __init__(self, on_sleep=None):
        self.now = 0.0
        self.on_sleep = on_sleep

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(self.now)


def _settle_run(paths, ulid):
    record = {"agora_id": f"agora:{ulid}", "agent": "opencode", "dir": "/tmp", "agent_session_id": "s",
              "parent": {"id": f"agora:{ulid}", "raw_md5": None}}
    return cli._Run(paths, record)


def test_c3_while_an_uploader_may_be_alive_the_wait_runs_to_its_fifteen_seconds(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "等")
    clock = _Clock()
    monkeypatch.setattr(cli, "time", clock)
    monkeypatch.setattr(store, "uploader_alive", lambda p: True)
    monkeypatch.setattr(background, "start", lambda *a, **k: pytest.fail("no second uploader while one may be alive"))
    cli._wait_target_settled(paths, _settle_run(paths, ulid))
    assert 15.0 <= clock.now <= 15.2
    assert (paths.outbox / ulid).is_dir()                 # still pending when the wait ended: the wait is only bounded


def test_c3_with_nobody_alive_the_wait_is_the_two_second_grace(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "無人")
    clock = _Clock()
    monkeypatch.setattr(cli, "time", clock)
    monkeypatch.setattr(store, "uploader_alive", lambda p: False)
    started = []
    monkeypatch.setattr(background, "start", lambda p, **k: started.append(p))
    cli._wait_target_settled(paths, _settle_run(paths, ulid))
    assert started == [paths]
    assert 2.0 < clock.now <= 2.2


def test_c3_a_run_that_was_seen_and_then_ended_returns_without_the_grace(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "結束")
    clock = _Clock()
    monkeypatch.setattr(cli, "time", clock)
    answers = [True] * 5 + [False] * 100                  # the first look (start check) and the next five say alive
    monkeypatch.setattr(store, "uploader_alive", lambda p: answers.pop(0))
    cli._wait_target_settled(paths, _settle_run(paths, ulid))
    assert clock.now < 1.0


def test_c3_the_target_leaving_the_outbox_returns_at_once_even_while_alive(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "離開")

    def leave(now):
        if now >= 0.3:
            shutil.rmtree(paths.outbox / ulid, ignore_errors=True)
    clock = _Clock(on_sleep=leave)
    monkeypatch.setattr(cli, "time", clock)
    monkeypatch.setattr(store, "uploader_alive", lambda p: True)
    cli._wait_target_settled(paths, _settle_run(paths, ulid))
    assert clock.now <= 0.5


# ---- C-4 即時判斷 ---------------------------------------------------------------------------

def _periodic_payload(target):
    return {"err": None, "saved": None, "observation": "unchanged", "last_md5": None, "fingerprint": None,
            "collect_failed": False, "wrote": False, "target": target, "pending": None, "first_note": None}


@pytest.mark.parametrize("alive,failures,starts", [(True, 0, 0), (False, 1, 1)])
def test_c4_periodic_write_counts_and_restarts_only_when_nobody_may_be_alive(env, monkeypatch, alive, failures, starts):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "定期")
    target = f"agora:{ulid}"
    run_obj = cli._Run(paths, {"agora_id": target, "agent": "opencode", "dir": "/tmp",
                               "agent_session_id": "s", "parent": {"id": target, "raw_md5": "x"}})
    monkeypatch.setattr(cli, "_round_child", lambda *a, **k: _periodic_payload(target))
    monkeypatch.setattr(store, "uploader_alive", lambda p: alive)
    started = []
    monkeypatch.setattr(background, "start", lambda p, **k: started.append(p))

    cli._periodic_write(run_obj, None)

    assert run_obj.failures == failures
    assert len(started) == starts
    log = (paths.state / cli.CONTINUE_LOG).read_text(encoding="utf-8")
    assert ("上傳未完成" in log) is (not alive)
    assert "定期寫回：沒有新內容" in log


@pytest.mark.parametrize("alive,text", [(True, "背景上傳中，1 筆"), (False, "outbox 還有 1 筆沒上傳成功")])
def test_c4_sync_hint_says_running_while_alive_and_failed_when_nobody_is(env, monkeypatch, capsys, alive, text):
    paths = store.Paths.from_env()
    _stage(paths, "同步提示")
    monkeypatch.setattr(store, "uploader_alive", lambda p: alive)
    monkeypatch.setattr(background, "start", lambda *a, **k: None)
    store.sync(paths, store.Drive(paths), kick=True)
    err = capsys.readouterr().err
    assert text in err
    assert ("背景上傳中" in err) is alive


@pytest.mark.parametrize("alive,shown", [(True, False), (False, True)])
def test_c4_trash_reminder_is_left_out_while_an_uploader_may_be_alive(env, monkeypatch, capsys, alive, shown):
    paths = store.Paths.from_env()
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / "01ARZ3NDEKTSV4RRFFQ69G5FAV").write_text("")
    monkeypatch.setattr(store, "uploader_alive", lambda p: alive)
    monkeypatch.setattr(background, "start", lambda *a, **k: None)
    cli._main(["search", "session", "無"])
    err = capsys.readouterr().err
    assert ("等著移到 Drive 垃圾桶" in err) is shown


# ---- r2: a real detached run parked in the gap (#1065 completion criteria) ------------------
# The gap is the point after the upload lock is let go and before the blocking retake: the run
# holds only the shared alive lock there. The parked run is the real `background.run`; only the
# Drive is the fake rclone, and round 1 is held back from `X` so that `X` is still waiting.

def _park_run(monkeypatch, paths, held_back):
    """Run the real `background.run(notices=True)` in a thread and stop it in the gap after round 1."""
    bo = _backoff(monkeypatch)
    _reads(bo, [True])                                  # a read waits after the first round
    real_push = store.push_outbox
    rounds = {"n": 0}

    def push(drive, paths_, notices=False, **kw):
        rounds["n"] += 1
        if rounds["n"] == 1:                            # the first round sends everything but `held_back`
            kw["exclude"] = set(kw.get("exclude") or ()) | set(held_back)
        return real_push(drive, paths_, notices=notices, **kw)
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    parked, release = threading.Event(), threading.Event()
    gives = {"n": 0}

    def give(p, sleep=None):
        gives["n"] += 1
        if gives["n"] == 2:                             # the gap: the lock was let go, the retake has not begun
            parked.set()
            assert release.wait(timeout=10), "the gap was never released"
        return 0.0
    monkeypatch.setattr(background, "_give_way_to_reads", give)
    result = {}
    worker = threading.Thread(target=lambda: result.update(rc=background.run(paths, notices=True)), daemon=True)
    worker.start()
    assert parked.wait(timeout=10), "the run never reached the gap"
    return worker, release, result


def _assert_in_gap(paths):
    assert store.uploader_is_running(paths) is False, "the upload lock must be free in the gap"
    assert store.uploader_alive(paths) is True, "the detached run must still count as alive"


def _settle_waiter(monkeypatch, paths, run_):
    """`_wait_target_settled` in a thread, on the real clock; an event says it has looked a few times."""
    looked = threading.Event()
    sleeps = {"n": 0}
    real_time = time

    class Clock:
        def __getattr__(self, name):
            return getattr(real_time, name)

        def sleep(self, seconds):
            sleeps["n"] += 1
            if sleeps["n"] == 3:
                looked.set()
            real_time.sleep(seconds)
    monkeypatch.setattr(cli, "time", Clock())
    out = {}

    def wait():
        cli._wait_target_settled(paths, run_)
        out["returned"] = True
    waiter = threading.Thread(target=wait, daemon=True)
    waiter.start()
    assert looked.wait(timeout=10), "the settle wait never looked"
    return waiter, out


def _gap_record(ulid, agent="fake", session="sid-1"):
    return {"agora_id": f"agora:{ulid}", "agent": agent, "agent_session_id": session, "dir": "/tmp",
            "parent": {"id": f"agora:{ulid}", "raw_md5": None}}


def test_gap_the_settle_wait_holds_while_the_run_is_parked_and_returns_after_the_upload(env, monkeypatch):
    paths = store.Paths.from_env()
    x = _stage(paths, "目標")
    _stage(paths, "另一筆")
    started = []
    monkeypatch.setattr(background, "start", lambda p, **k: started.append(p))
    run_ = cli._Run(paths, _gap_record(x))
    worker, release, result = _park_run(monkeypatch, paths, {x})
    try:
        _assert_in_gap(paths)
        waiter, out = _settle_waiter(monkeypatch, paths, run_)
        assert waiter.is_alive() and "returned" not in out, "the target is still pending: no early return"
        assert started == [], "nobody to start while the run is alive"
        assert (paths.outbox / x).is_dir()
    finally:
        release.set()
    worker.join(30)
    assert not worker.is_alive(), "worker did not finish"
    waiter.join(30)
    assert not waiter.is_alive(), "waiter did not finish"
    assert out.get("returned") is True
    assert result == {"rc": 0}
    assert not (paths.outbox / x).exists(), "returned only once the target had been sent"
    assert started == []


def test_gap_the_periodic_write_neither_counts_a_failure_nor_starts_an_uploader(env, monkeypatch):
    paths = store.Paths.from_env()
    x = _stage(paths, "定期")
    _stage(paths, "另一筆")
    started = []
    monkeypatch.setattr(background, "start", lambda p, **k: started.append(p))
    run_ = cli._Run(paths, _gap_record(x))
    worker, release, result = _park_run(monkeypatch, paths, {x})
    try:
        _assert_in_gap(paths)
        payload = {"err": None, "saved": None, "observation": "unchanged", "last_md5": None,
                   "fingerprint": None, "collect_failed": False, "wrote": False,
                   "target": run_.target, "pending": None, "first_note": None}
        monkeypatch.setattr(cli, "_round_child", lambda *a, **k: payload)
        cli._periodic_write(run_, None)
        assert run_.failures == 0
        assert started == []
    finally:
        release.set()
    worker.join(30)
    assert not worker.is_alive(), "worker did not finish"
    assert result == {"rc": 0}


def test_gap_the_sync_hint_says_running_and_the_trash_reminder_stays_silent(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    x = _stage(paths, "提示")
    _stage(paths, "另一筆")
    monkeypatch.setattr(background, "start", lambda *a, **k: None)
    worker, release, result = _park_run(monkeypatch, paths, {x})
    trash = paths.trash_queue / "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    try:
        _assert_in_gap(paths)
        store.sync(paths, store.Drive(paths), kick=True)
        err = capsys.readouterr().err
        assert "背景上傳中，1 筆" in err and "沒上傳成功" not in err
        trash.parent.mkdir(parents=True, exist_ok=True)
        trash.write_text("")                            # a session waiting for the Drive trash
        cli._main(["search", "session", "無"])
        assert "等著移到 Drive 垃圾桶" not in capsys.readouterr().err
    finally:
        trash.unlink(missing_ok=True)
        release.set()
    worker.join(30)
    assert not worker.is_alive(), "worker did not finish"
    assert result == {"rc": 0}


def test_gap_remote_deletion_of_the_target_leaves_exactly_one_rescue(env, monkeypatch, capsys):
    import shutil
    paths = store.Paths.from_env()
    sessions = env / "agora" / "sessions"
    x = _stage(paths, "救援原本")
    assert store.upload_batch(store.Drive(paths), paths) == []      # X is on Drive, mirrored and indexed
    y = _stage(paths, "另一筆")                                     # waiting: round 1 sends it
    hdr = _kept_header(x, "救回來的")
    hdr["agora"]["relation"] = "continue"
    hdr["agora"]["source"] = {"agent": "fake", "session_id": "sid-1", "created_at": "2026-01-01T00:00:00Z"}
    store.stage(paths, hdr, "## user\n救回來的\n", b'{"v": 2}', update=True, kind="continue")
    run_ = cli._Run(paths, _gap_record(x))
    monkeypatch.setattr(background, "start", lambda *a, **k: None)
    worker, release, result = _park_run(monkeypatch, paths, {x})
    try:
        _assert_in_gap(paths)
        waiter, out = _settle_waiter(monkeypatch, paths, run_)
        assert waiter.is_alive() and "returned" not in out
        shutil.rmtree(sessions / x)                     # another machine deletes X while the run is parked
    finally:
        release.set()
    worker.join(30)
    assert not worker.is_alive(), "worker did not finish"
    waiter.join(30)
    assert not waiter.is_alive(), "waiter did not finish"
    assert result == {"rc": 0} and out.get("returned") is True
    assert not (paths.outbox / x).exists() and not (paths.outbox / y).exists()
    remote = {p.name for p in sessions.iterdir() if p.is_dir()}
    rescues = remote - {y}
    assert len(rescues) == 1, f"exactly one rescue on Drive, got {sorted(remote)}"
    (rescue,) = rescues
    copies = [p for p in (sessions / rescue).rglob("session.md") if "救回來的" in p.read_text(encoding="utf-8")]
    assert len(copies) == 1, "the edit is in the rescue, once"
    assert any(p.read_bytes() == b'{"v": 2}' for p in (sessions / rescue).rglob("*") if p.is_file()
               and p.name != "session.md"), "the raw is complete in the rescue"
    target, _, is_new = cli._write_target(paths, run_, check_drive=True)
    assert (target, is_new) == (f"agora:{rescue}", False), "the final write adopts the rescue, mints nothing"
    assert {p.name for p in sessions.iterdir() if p.is_dir()} == {y, rescue}


# ---- r3 ----------------------------------------------------------------------------------------

_REAL_OPEN = builtins.open


def _record_alive_opens(monkeypatch):
    """Every descriptor `store` opens on the alive lock file, so a test can see whether it was closed."""
    opened = []

    def rec(path, *args, **kwargs):
        f = _REAL_OPEN(path, *args, **kwargs)
        if str(path).endswith(store.ALIVE_LOCK):
            opened.append(f)
        return f
    monkeypatch.setattr(store, "open", rec, raising=False)
    return opened


class _CloseFails:
    """A descriptor whose close releases the file and then reports an I/O error (injected)."""

    def __init__(self, f):
        self._f = f

    def __getattr__(self, name):
        return getattr(self._f, name)

    def close(self):
        self._f.close()
        raise OSError(5, "close injected")


def _close_fails_for_alive(monkeypatch):
    def fake_open(path, *args, **kwargs):
        f = _REAL_OPEN(path, *args, **kwargs)
        return _CloseFails(f) if str(path).endswith(store.ALIVE_LOCK) else f
    monkeypatch.setattr(store, "open", fake_open, raising=False)


def test_r3_a_close_error_is_unknown_for_the_probe_and_changes_no_upload(env, monkeypatch):
    paths = store.Paths.from_env()
    a = _stage(paths, "關閉失敗")
    _close_fails_for_alive(monkeypatch)
    assert store.uploader_alive(paths) is True            # the release failed: not provably idle
    calls = _rounds(monkeypatch, paths, [[a]])
    assert background.run(paths, notices=True) == 0       # the run's own close error is swallowed
    assert calls == [1] and not store.waiting_ulids(paths)


def test_r3_a_close_error_after_a_failed_take_is_swallowed(env, monkeypatch):
    paths = store.Paths.from_env()
    real = fcntl.flock

    def flock(fd, op):
        if op == fcntl.LOCK_SH:
            raise OSError(5, "injected")
        return real(fd, op)
    monkeypatch.setattr(fcntl, "flock", flock)
    _close_fails_for_alive(monkeypatch)
    assert store.hold_alive(paths) is None               # no error reaches the caller


# B1: the real run, parked on the blocking retake (another holder has the upload lock)

def test_b1_a_run_blocked_on_the_retake_is_alive_and_not_after_it_ends(env, monkeypatch):
    paths = store.Paths.from_env()
    x = _stage(paths, "目標")
    _stage(paths, "另一筆")
    worker, release, result = _park_run(monkeypatch, paths, {x})
    holder = None
    retaking = threading.Event()
    real_hold = store.hold_upload_lock

    def hold(p, blocking=False):
        if blocking:
            retaking.set()
        return real_hold(p, blocking=blocking)
    try:
        holder = store.hold_upload_lock(paths)            # the gap: nobody holds the upload lock, so we take it
        assert holder is not None
        monkeypatch.setattr(store, "hold_upload_lock", hold)
        release.set()
        assert retaking.wait(timeout=10), "the run never reached the blocking retake"
        assert _alive_conflict(paths) is True, "the alive lock is still held while it waits for the retake"
        assert worker.is_alive()
    finally:
        if holder is not None:
            holder.close()
        release.set()
    worker.join(10)
    assert not worker.is_alive(), "the run did not finish"
    assert result == {"rc": 0}
    assert not _alive_conflict(paths), "the alive lock is gone once the run has returned"


def test_b1_an_exception_in_the_run_leaves_nothing_alive(env, monkeypatch):
    paths = store.Paths.from_env()
    _stage(paths, "會丟例外")
    seen = []

    def push(drive, paths_, **kw):
        seen.append(("round", _alive_conflict(paths)))
        raise RuntimeError("injected mid-run")

    def clear(lock):                      # the run's own cleanup, reached while the exception unwinds
        seen.append(("unwinding", _alive_conflict(paths)))
        real_clear(lock)
    real_clear = background._clear_owner
    monkeypatch.setattr(store, "push_outbox", push)
    monkeypatch.setattr(background, "process_trash_queue", lambda *args: None)
    monkeypatch.setattr(background, "_clear_owner", clear)
    with pytest.raises(RuntimeError):
        background.run(paths, notices=True)
    assert seen == [("round", True), ("unwinding", True)]     # still alive before the exception leaves run
    assert not _alive_conflict(paths)


# B2: the uploader has been started but has not taken the alive lock yet. The spawn is recorded and
# never runs, so the state is the one the window shows; the child's own timing is not reproduced.

class _Ticks:
    """A fake clock for `cli`: each sleep advances it and may run a hook at a given count."""

    def __init__(self, at=None):
        self.now = 0.0
        self.count = 0
        self.at = at or {}

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.count += 1
        self.now += seconds
        hook = self.at.get(self.count)
        if hook:
            hook()


def test_b2_window_settle_wait_returns_after_the_two_second_grace(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "窗口")
    clock = _Ticks()
    monkeypatch.setattr(cli, "time", clock)
    started = []
    monkeypatch.setattr(background, "start", lambda p, **k: started.append(p))
    cli._wait_target_settled(paths, _settle_run(paths, ulid))
    assert started == [paths]
    assert 2.0 < clock.now <= 2.2


def test_b2_window_settle_wait_returns_when_the_uploader_seen_has_gone(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "先看見")
    paths.state.mkdir(parents=True, exist_ok=True)
    other = _spawn_holder(_alive_path(paths))             # another uploader, seen by the wait
    clock = _Ticks(at={3: lambda: (other.stdin.close(), other.wait(10))})
    monkeypatch.setattr(cli, "time", clock)
    started = []
    monkeypatch.setattr(background, "start", lambda p, **k: started.append(p))
    try:
        cli._wait_target_settled(paths, _settle_run(paths, ulid))
    finally:
        if other.poll() is None:
            other.kill()
            other.wait(10)
    assert started == []
    assert clock.now < 1.0


def test_b2_window_periodic_write_counts_a_failure_and_starts_one(env, monkeypatch):
    paths = store.Paths.from_env()
    x = _stage(paths, "定期窗口")
    run_ = cli._Run(paths, _gap_record(x))
    payload = {"err": None, "saved": None, "observation": "unchanged", "last_md5": None,
               "fingerprint": None, "collect_failed": False, "wrote": False,
               "target": run_.target, "pending": None, "first_note": None}
    monkeypatch.setattr(cli, "_round_child", lambda *a, **k: payload)
    started = []
    monkeypatch.setattr(background, "start", lambda p, **k: started.append(p))
    cli._periodic_write(run_, None)
    assert run_.failures == 1 and started == [paths]


def test_b2_window_sync_and_trash_say_what_they_said_before(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _stage(paths, "同步窗口")
    started = []
    monkeypatch.setattr(background, "start", lambda p, **k: started.append(p))
    store.sync(paths, store.Drive(paths), kick=True)
    assert "outbox 還有 1 筆沒上傳成功" in capsys.readouterr().err
    trash = paths.trash_queue / "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    trash.parent.mkdir(parents=True, exist_ok=True)
    trash.write_text("")
    cli._main(["search", "session", "無"])
    assert "等著移到 Drive 垃圾桶" in capsys.readouterr().err
    assert started


# B3: the settle wait is bounded by the budget left when it is shorter than 15 seconds

@pytest.mark.parametrize("remaining", [0.5, 3.0])
def test_b3_settle_wait_while_alive_is_bounded_by_the_remaining_budget(env, monkeypatch, remaining):
    paths = store.Paths.from_env()
    ulid = _stage(paths, "預算")
    clock = _Clock()
    monkeypatch.setattr(cli, "time", clock)
    monkeypatch.setattr(store, "uploader_alive", lambda p: True)
    monkeypatch.setattr(background, "start", lambda *a, **k: pytest.fail("no start while alive"))
    run_ = cli._Run(paths, _gap_record(ulid), deadline=dl.Deadline(remaining, clock=lambda: 0.0))
    cli._wait_target_settled(paths, run_)
    assert remaining <= clock.now <= remaining + 0.2
