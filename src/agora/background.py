"""The background uploader: one detached process, one at a time (change local-first-writes).

Started as `[sys.executable, "-m", "agora.background"]`, never through `cli.main()`:
it must not run `recover_pending`, print reminders, show up in `--help`, or spawn
itself (design M3). It takes the lock at `<state>/upload.lock`, works until the outbox
and the trash queue are empty, and looks once more after letting the lock go: a session
staged while it was running would otherwise wait for the next command (design M1).

Nothing it does reaches the terminal that started it: its output goes to
`<state>/upload.log`, so a pipe reading our stdout still gets its EOF (T2-archive X1).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

from agora import backoff, publish_results, stage_timing, store
from agora.deadline import Deadline

LOG_MAX = 1 << 20            # above this the log starts again when the next one starts

STARTED = "background"       # handed to a detached uploader
FINISHED = "foreground"      # ran right here, and there is nothing left
DEADLINE = "deadline"        # (inline) the caller's deadline ran out before the outbox was empty (#744 C-22)
FAILED = "failed"            # could not start, or (inline) did not get through
OWNER_MISMATCH = "owner-mismatch"   # #728 C-5: a running uploader holds the lease as another owner
RATE_LIMITED = "rate-limited"       # #744 C-35: Drive is in a back-off window; no uploader was started, the entries wait
OWNER_PREFIX_V1 = "agora-uploader-owner/1"   # `<owner>`: what an uploader before #826 PR-H left; read, never written
OWNER_PREFIX = "agora-uploader-owner/2"      # `<owner> <host>` (#826 C-H2)


def _trim_log(paths: store.Paths) -> None:
    """Over the limit the log starts again: it belongs to a process nobody is
    watching, and a tail nobody will read is not worth the code that keeps it."""
    try:
        if (paths.state / "upload.log").stat().st_size > LOG_MAX:
            (paths.state / "upload.log").write_bytes(b"")
    except OSError:
        pass


def _record_owner(lock) -> None:
    """#728 C-5, #826 C-H2: the holder's own lease owner and host, as the lock file's content (one write).

    An owner or host that does not resolve, or a write that fails, leaves the file empty: "not recorded".
    """
    from agora import lease      # lazy: lease imports store, and this module is kept light
    try:
        os.write(lock.fileno(), f"{OWNER_PREFIX} {lease.owner_id()} {lease.host_id()}\n".encode("utf-8"))
    except (OSError, ValueError):
        pass


def _clear_owner(lock) -> None:
    try:
        lock.truncate(0)
    except OSError:
        pass


def uploader_identity(paths: store.Paths) -> tuple[str, str | None] | None:
    """`(owner, host)` the running uploader recorded in `upload.lock`, or None (#728 C-5, #826 C-H2).

    Only a complete line with an exact prefix counts; the caller has already seen the lock held.
    `/2` carries `<owner> <host>`; the older `/1` carries the owner only, so its host is None.
    """
    try:
        raw = (paths.state / "upload.lock").read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    if not text.endswith("\n") or text.count("\n") != 1:
        return None
    prefix, sep, rest = text[:-1].partition(" ")
    if not sep or not rest:
        return None
    if prefix == OWNER_PREFIX_V1:
        return (rest, None) if " " not in rest else None
    if prefix == OWNER_PREFIX:
        owner, sep, host = rest.partition(" ")
        return (owner, host) if owner and sep and host and " " not in host else None
    return None


def uploader_owner(paths: store.Paths) -> str | None:
    """The owner the running uploader recorded in `upload.lock`, or None (#728 C-5)."""
    found = uploader_identity(paths)
    return found[0] if found else None


def _waiting_versions(paths: store.Paths, include_parked: bool) -> set[tuple[str, str | None]]:
    versions = set()
    # `waiting_ulids`, not `outbox_ulids`: a crash between `stage`'s two renames leaves the
    # newest complete version in `.tmp-` with no entry, and that is still not on Drive
    # (design #640 C-10). Its md5 cannot be read at `outbox/<ULID>`, so it is `(ulid, None)`.
    waiting = store.waiting_ulids(paths)
    if not include_parked:
        waiting -= store.parked_ulids(paths)
    for ulid in waiting:
        try:
            versions.add((ulid, store.md5_file(paths.outbox / ulid / "session.md")))
        except OSError:
            versions.add((ulid, None))
    return versions | {(ulid, "trash") for ulid in store.queued_for_trash(paths)}


def _waiting(paths: store.Paths, include_parked: bool = False) -> set[tuple[str, str | None]]:
    """What is left, as versions: each entry with the md5 of what we would send.

    Comparing ULIDs is not enough (review P2): a session edited while we were sending it
    stays in the outbox under the same ULID, so "the same set as last time" would read
    as "it is failing, stop" and leave this round's version to the next command, which
    the spec does not allow.

    `include_parked=False` (#880 §4.2) leaves out entries parked after `stale-base` so the
    background uploader does not spin or call Drive for them; `drain.run` (`push --all`)
    passes `True` to re-evaluate everything.
    """
    return _waiting_versions(paths, include_parked)


def _until(hold) -> str:
    # What the uploader waits for next is a write, whatever kind of call the batch was stopped on (C-75).
    return backoff.utc_stamp(hold.at("write"))


def _stop_if_limited(paths: store.Paths, hold=None) -> bool:
    """C-54: the back-off window is open, so the uploader has nothing it may do: say so once and stop.

    `hold` is the one a `RateLimited` carried (C-70 ⑤): writing the record is best effort, so a
    window that was just opened may not be readable here."""
    hold = hold or store.rate_hold(paths, "write")
    if hold is None:
        return False
    print(f"[agora] 遠端限流中，到 {_until(hold)} 再試；剩下 {len(_waiting_versions(paths, True))} 筆留在 outbox",
          file=sys.stderr, flush=True)
    return True


def _give_way_to_reads(paths: store.Paths, sleep=None) -> float:
    """C-36: a read command is running, so wait a little before taking the upload lock; seconds waited.

    Best effort and bounded: at most `AGORA_UPLOAD_YIELD_SECONDS` (0 turns it off) in steps of half a
    second, looking again each time, so the wait ends the moment the last read does. Nothing is held
    while it sleeps."""
    bo = store.backoff_for(paths)
    allowed = bo.config.yield_seconds
    waited = 0.0
    while waited < allowed and bo.reads_pending():
        step = min(backoff.YIELD_STEP, allowed - waited)
        (sleep or time.sleep)(step)
        waited += step
    return waited


def process_trash_queue(paths: store.Paths, drive: store.Drive) -> None:
    """Move the queued sessions to the Drive trash (design「背景刪除」).

    One `purge` per ULID, and the decision is `store.delete_session`'s (S1-4, S1-4b):
    a purge that fails does not mean the folder is gone, so a listing settles it.
    Written out here a second time, those two rules would be two rules.

    A success leaves the queue; a failure stays in it, and the very next command
    starts this loop again (spec). One session that cannot be deleted does not hold
    up the ones behind it.
    """
    for ulid in sorted(store.queued_for_trash(paths)):
        if store.rate_hold(paths, "write") is not None:
            return                      # C-54: in a back-off window every purge would be refused; the rest wait quietly
        try:
            store.delete_session(paths, drive, ulid,
                                 never_confirmed=store.queue_never_confirmed(paths, ulid))
        except store.RemoteStop:
            raise                       # #744 C-22: only a drive with a deadline can raise this
        except store.StoreError as e:
            store.warn(f"{ulid} 移到 Drive 垃圾桶失敗，還在佇列裡等下一個指令：{e}")
            continue
        (paths.trash_queue / ulid).unlink(missing_ok=True)


TIMING_STAGES = (("列表", "listing_ms"), ("copy raw", "copy_raw_ms"), ("copy session.md", "copy_session_ms"),
                 ("確認列表", "confirm_listing_ms"))     # #1060 C-4: the fixed names the timing line may carry
# #1067 C-1: the seconds the four stages do not cover, each under its own span key
TIMING_SPANS = (("other_drive", "other_drive_ms"), ("lease_wait", "lease_wait_ms"),
                ("session_lock", "session_lock_ms"), ("local", "local_ms"),
                ("id_list", "id_list_ms"), ("delete", "delete_ms"))     # #1070 C-2: folder IDs, the obsolete-segment delete


def _say_timing(hold_ms: int, rounds: int, entries: int, trash: int, totals: dict) -> None:
    """#1060 C-4: one anonymous line before the lock goes; best effort, it never changes the run.

    #1067: the fields after the four stages are appended in the same order: the rest of the hold
    (`unattributed_ms` is what none of the nine above covers, so they add up to `hold_ms`), the
    rclone calls (`drive_calls`, `drive_max_ms`, `drive_timeouts`), and `at`, the epoch second it was printed.
    """
    try:
        fields = [f"hold_ms={hold_ms}", f"rounds={rounds}", f"entries={entries}", f"trash={trash}"]
        fields += [f"{key}={int(totals.get(name, 0.0) * 1000)}" for name, key in TIMING_STAGES]
        spans = [(key, int(totals.get(name, 0.0) * 1000)) for name, key in TIMING_SPANS]
        fields += [f"{key}={ms}" for key, ms in spans]
        unattributed = hold_ms - sum(int(totals.get(name, 0.0) * 1000) for name, _ in TIMING_STAGES) \
            - sum(ms for _, ms in spans)
        fields += [f"unattributed_ms={unattributed}", f"drive_calls={int(totals.get('drive_calls', 0.0))}",
                   f"drive_max_ms={int(totals.get('drive_max', 0.0) * 1000)}",
                   f"drive_timeouts={int(totals.get('drive_timeouts', 0.0))}", f"at={int(store.now())}"]
        print("agora-upload-timing " + " ".join(fields), file=sys.stderr, flush=True)
    except (OSError, ValueError):     # a bad clock setting (AGORA_NOW) or a closed stderr: no line, nothing else changes
        pass


def run(paths: store.Paths | None = None, *, notices: bool = False,
        deadline: Deadline | None = None, lock=None, include_parked: bool = False) -> int:
    """#1065 C-1: a detached run keeps the shared liveness lock from its start to its end, even
    while it gives way between rounds; a failed take changes nothing (the run goes on as before)."""
    paths = paths or store.Paths.from_env()
    alive = store.hold_alive(paths) if notices else None
    try:
        return _run(paths, notices=notices, deadline=deadline, lock=lock, include_parked=include_parked)
    finally:
        if alive is not None:
            store.release_alive(alive)


def _run(paths: store.Paths, *, notices: bool, deadline: Deadline | None, lock, include_parked: bool) -> int:
    """Upload and delete until there is nothing left, then look once more.

    `notices` says who is watching: the detached process writes its own words to
    upload.log, so the lines a person needs are left for the next command instead
    (review G3). Inline and `push` are watched, so they only say it once.

    `deadline` (#744 C-22) is the foreground caller's budget for an inline run: it is handed to
    the `Drive`, and when it runs out `DeadlineExceeded` leaves `run` with the lock let go and
    every unfinished entry still in the outbox. The detached uploader never passes one.

    `lock` (#874) is an upload lock the caller already holds (`push --all` waited for it): the first
    round works under it instead of taking one without blocking, and `run` lets it go with the rest.
    Later rounds take their own, as always.

    #1060 C-1/C-3: the detached uploader that finished a round while a read is waiting lets the lock
    go, gives way, and takes it back blocking; `seen` carries over, so the same failures are not retried.
    A blocking take that fails ends the run quietly; the entries stay for the next command.
    """
    paths = paths or store.Paths.from_env()
    print("[agora] 背景上傳開始", file=sys.stderr, flush=True)
    if notices and (bad := backoff.background_warning()):   # C-38: the detached uploader cannot exit 1
        print(bad, file=sys.stderr, flush=True)
    held = True       # F1: a run that never got the lock has no "剩下" to report
    limited = False
    given = lock          # not the loop's variable: a closed lock must never be handed to a second round
    seen = None           # C-3: kept across a yield, so the same failures are not sent again
    yielded = False       # the next hold is taken blocking, after giving way (C-1)
    while True:
        if notices:
            _give_way_to_reads(paths)       # C-36: only the detached uploader; inline and push are in someone's way already
        if given is not None:
            lock, given = given, None
        else:
            lock = store.hold_upload_lock(paths, blocking=yielded)
        if lock is None:
            if yielded:
                break                       # C-3: a blocking take that failed is not ours; the end is quiet
            # P8 / T7 F1: not a run of our own, so no start/finish pair that reads like
            # one - the holder looks again before it lets go, so ours is its.
            print("[agora] 已經有一個上傳在跑，交給它", file=sys.stderr, flush=True)
            return 0
        yielded = False
        t0, rounds, entries, trash, totals = stage_timing.clock(), 0, 0, 0, {}
        with stage_timing.holding(totals if notices else None):    # #1067: only the detached uploader collects
            try:
                _record_owner(lock)
                if notices:                 # #729 C-6: only the detached uploader rolls the results file over
                    publish_results.roll_if_large(paths)
                store.restore_done(paths)   # E3: what a crashed uploader left, now that it is ours
                while (waiting := _waiting(paths, include_parked=True) if include_parked else _waiting(paths)) and waiting != seen:
                    if rounds and notices and store.backoff_for(paths).reads_pending():
                        yielded = True      # C-1: a round is done and a read waits: let the lock go, once it is retaken
                        break
                    seen = waiting  # nothing new since the last round: it is failing, stop
                    if limited := _stop_if_limited(paths):   # C-54: asked before and after each call to Drive,
                        break                                #   so a window that opens mid-run ends the run
                    drive = store.Drive(paths, deadline=deadline)
                    drive.stage_totals = totals if notices else None
                    rounds += 1
                    entries += sum(1 for _, version in waiting if version != "trash")
                    try:
                        exclude = None if include_parked else store.parked_ulids(paths)
                        kw = {"exclude": exclude} if exclude else {}
                        store.push_outbox(drive, paths, notices=notices, **kw)   # outbox first, then
                        if limited := _stop_if_limited(paths):
                            break
                        trash += len(store.queued_for_trash(paths))
                        process_trash_queue(paths, drive)   # the trash queue
                    except store.RateLimited as e:   # C-70 ⑤: the same end as a window seen before the call
                        limited = _stop_if_limited(paths, e.hold)
                        break
                    if limited := _stop_if_limited(paths):
                        break
            finally:
                if notices:                 # C-4: before the lock goes; the close after it is not counted
                    _say_timing(int((stage_timing.clock() - t0) * 1000), rounds, entries, trash, totals)
                _clear_owner(lock)
                lock.close()      # closing the file is what lets the flock go
        if yielded:
            continue
        left = _waiting(paths, include_parked=True) if include_parked else _waiting(paths)
        if limited or not left or left == seen:
            break               # empty, in a back-off window, or the same ones that just failed: leave them be
    # stderr, like every progress line: stdout carries the ids and nothing else
    if held:
        print(f"[agora] 背景上傳結束，剩下 {len(_waiting_versions(paths, True))} 筆", file=sys.stderr, flush=True)
    return 0


def _owner_differs(paths: store.Paths) -> bool:
    """#728 C-5, #826 C-H2: the uploader recorded a valid owner (and host) and ours is valid and different.

    A `/1` line has no host, so only the owner is compared; with `/2` a different host counts too.
    """
    from agora import lease
    theirs = uploader_identity(paths)
    if theirs is None:
        return False
    try:
        if lease.owner_id() != theirs[0]:
            return True
        return theirs[1] is not None and lease.host_id() != theirs[1]
    except ValueError:
        return False


_said_limited = False


def _say_limited_once(hold) -> None:
    """C-60: one line per process, whatever the number of ids that were saved."""
    global _said_limited
    if _said_limited:
        return
    _said_limited = True
    print(f"[agora] 遠端限流中，這筆留在 outbox，到 {_until(hold)} 之後的下一個指令會送", file=sys.stderr, flush=True)


def start(paths: store.Paths | None = None, *, deadline: Deadline | None = None) -> str:
    """Hand the outbox to a detached uploader: STARTED, FINISHED, FAILED, OWNER_MISMATCH (#728),
    DEADLINE (#744 C-22: an inline run's `deadline` ran out; the entries are still waiting) or
    RATE_LIMITED (#744 C-35: a back-off window is open, nothing was started, the entries wait).

    `AGORA_UPLOAD=inline` runs the very same code in the foreground instead, which is
    what the unit tests use: they assume Drive already has the session when the command
    returns (design「測試開關」). Inline is not a shortcut - the trash queue is handled
    there too, and a failure is FAILED so the caller still answers exit 3 with the
    message it always used (review N1).
    """
    paths = paths or store.Paths.from_env()
    if os.environ.get("AGORA_UPLOAD") == "inline":
        try:
            run(paths, deadline=deadline)
        except store.DeadlineExceeded:
            return DEADLINE
        if deadline is not None and deadline.expired() and _waiting(paths):
            return DEADLINE         # a swallowed per-call timeout left entries behind: same answer
        if not _waiting(paths):
            return FINISHED
        return RATE_LIMITED if store.rate_hold(paths, "write") is not None else FAILED     # C-72: inline, the window is why
    paths.state.mkdir(parents=True, exist_ok=True)
    if not store.uploader_is_running(paths):
        _trim_log(paths)     # P7: rewriting the file under a running uploader loses lines
    elif _owner_differs(paths):
        return OWNER_MISMATCH    # #728 C-5: best effort; nothing is spawned, the entry stays in the outbox
    hold = store.rate_hold(paths, "write")    # C-60: after the owner check, so exit 7 still wins; before the Popen
    if hold is not None:
        _say_limited_once(hold)
        return RATE_LIMITED
    try:
        with open(paths.state / "upload.log", "ab") as log:
            # env=None: the caller's AGORA_* settings must reach the child, or a test
            # folder would turn into the real one. stdin is DEVNULL so an agent started
            # further down cannot read the user's keys, and the fds are closed so this
            # process does not hand its locks (a continue's pending one) to a process
            # that outlives it - `continuing()` would then never clear (design M3).
            subprocess.Popen([sys.executable, "-m", "agora.background"],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             start_new_session=True, close_fds=True, env=None)
    except OSError:
        return FAILED
    return STARTED


if __name__ == "__main__":       # detached: nobody sees this process's stderr
    sys.exit(run(notices=True))