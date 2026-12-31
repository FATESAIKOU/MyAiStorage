"""#744 PR-C1d: reads go first and the settings are checked (C-71, C-29 `intent`, C-36, C-38, C-31, C-39, C-41).

The back-off clock is `AGORA_NOW` or an injected `wall`, the uploader's sleep is a recorder, and
"another process" is a real child process that holds its read-intent file until the test lets it go.
The tests that pin a clock (`make`) cannot show a file going stale by waiting: a file just written is
"fresh" because the pinned clock never moves past its mtime, so only the stale side (a file back-dated
with `os.utime`) is really tested; the 120 s edge is checked with exactly those back-dated files.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import ast
import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from agora import backoff, background, cli, fingerprint, lease, remote_words, store
from _deadline_744_world import calls, run, tree, world, env  # noqa: F401
from test_background import _lock_is_free, _staged, _wait_until

LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
NOW = float(int(time.time()))
ROOT = Path(cli.__file__).resolve().parents[2]
ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
AGORA_ID = f"agora:{ULID}"


@pytest.fixture(autouse=True)
def pinned(monkeypatch, env):
    (env / "agora" / "sessions").mkdir(parents=True)
    monkeypatch.setattr(backoff, "_warned", set())
    monkeypatch.setattr(backoff, "_own_intents", [])
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(state: Path, *, base: float = 5.0, cap: float = 300.0, rng: float = 0.0, t: float = NOW):
    clock = Clock(t)
    return backoff.Backoff(state, "default", backoff.BackoffConfig(base=base, cap=cap), wall=clock,
                           rng=lambda: rng), clock


def state_of() -> Path:
    return store.Paths.from_env().state


def write_record(state: Path, **over) -> dict:
    state.mkdir(parents=True, exist_ok=True)
    rec = {"v": 1, "scope": "default", "next_retry_at": NOW + 60, "consecutive": 1, "last_at": NOW,
           "last_hint_seconds": None, **over}
    (state / backoff.STATE_FILE).write_text(json.dumps(rec))
    return rec


def count(env) -> int:
    return len(calls(env))


# ===== C-71: two timers in the record ====================================================================

def test_c71_a_failure_stores_a_write_timer_one_base_after_the_read_timer(tmp_path):
    bo, _ = make(tmp_path)
    hold = bo.failed(started_at=NOW, hint_seconds=None)
    rec = json.loads((tmp_path / backoff.STATE_FILE).read_text())
    assert rec["write_not_before"] - rec["next_retry_at"] == 5.0 and rec["v"] == 1
    assert hold.write_not_before == rec["write_not_before"] and hold.next_retry_at == rec["next_retry_at"]


def test_c71_between_the_two_timers_a_read_goes_and_a_write_waits(tmp_path):
    bo, clock = make(tmp_path)
    hold = bo.failed(started_at=NOW, hint_seconds=None)
    clock.t = hold.next_retry_at - 0.5
    assert bo.check("read") is not None and bo.check("write") is not None
    clock.t = hold.next_retry_at + 1
    assert bo.check("read") is None
    gate = bo.check("write")
    assert gate is not None and gate.retry_after == 4 and gate.next_retry_at == hold.next_retry_at
    clock.t = hold.write_not_before
    assert bo.check("write") is None


def test_c71_retry_after_follows_the_kind_that_was_asked(tmp_path):
    bo, _ = make(tmp_path / "a")
    assert bo.failed(started_at=NOW, hint_seconds=None, kind="read").retry_after == 5
    assert bo.check("read").retry_after == 5 and bo.check("write").retry_after == 10
    other, _ = make(tmp_path / "b")
    assert other.failed(started_at=NOW, hint_seconds=None, kind="write").retry_after == 10


def test_c71_a_record_without_the_field_has_one_timer(tmp_path):
    """What PR-C0 wrote: both kinds end together."""
    write_record(tmp_path)
    bo, clock = make(tmp_path)
    for kind in ("read", "write"):
        assert bo.check(kind).retry_after == 60
    clock.t = NOW + 60
    assert bo.check("read") is None and bo.check("write") is None


@pytest.mark.parametrize("bad", ["soon", True, None, float("nan"), "NaN", NOW + 59, NOW + 60 + backoff.MAX_BASE + 1])
def test_c71_a_bad_write_timer_voids_the_record_and_blocks_nothing(tmp_path, bad):
    write_record(tmp_path, write_not_before=bad)
    before = (tmp_path / backoff.STATE_FILE).read_bytes()
    bo, _ = make(tmp_path)
    assert bo.check("read") is None and bo.check("write") is None
    assert (tmp_path / backoff.STATE_FILE).read_bytes() == before      # never repaired


def test_c71_a_later_write_timer_in_the_record_is_kept(tmp_path):
    write_record(tmp_path, write_not_before=NOW + 60 + 100)
    bo, _ = make(tmp_path)
    bo.failed(started_at=NOW + 1, hint_seconds=None)                     # a new wave: the read timer moves later or stays
    rec = json.loads((tmp_path / backoff.STATE_FILE).read_text())
    assert rec["write_not_before"] >= NOW + 160 and rec["write_not_before"] >= rec["next_retry_at"] + 5


def test_c71_a_success_between_the_timers_clears_nothing(tmp_path):
    bo, clock = make(tmp_path)
    hold = bo.failed(started_at=NOW, hint_seconds=None)
    clock.t = hold.write_not_before + 1
    bo.succeeded(started_at=hold.next_retry_at + 1)                     # a read that began after the read window
    assert (tmp_path / backoff.STATE_FILE).exists()
    bo.succeeded(started_at=hold.write_not_before - 0.1)
    assert (tmp_path / backoff.STATE_FILE).exists()
    bo.succeeded(started_at=hold.write_not_before)                      # after both: the record goes
    assert not (tmp_path / backoff.STATE_FILE).exists()


def test_c71_through_drive_a_read_passes_and_a_write_is_refused_in_between(env, monkeypatch):
    paths = store.Paths.from_env()
    write_record(paths.state, next_retry_at=NOW + 60, write_not_before=NOW + 65)
    drive = store.Drive(paths)
    local = paths.state.parent / "up.txt"
    local.write_text("x")
    monkeypatch.setenv("AGORA_NOW", str(NOW + 62))
    drive._run("lsjson", "gdrive:", "--dirs-only", root=False)           # a read: the window is over for it
    after_read = count(env)
    assert after_read >= 1
    with pytest.raises(store.RateLimited) as caught:
        drive._run("copyto", str(local), "gdrive:sessions/A/session.md")  # a write: three seconds to go
    assert caught.value.hold.retry_after == 3 and count(env) == after_read
    assert (paths.state / backoff.STATE_FILE).exists()                   # the read did not clear the record
    monkeypatch.setenv("AGORA_NOW", str(NOW + 65))
    drive._run("mkdir", "gdrive:sessions/A", root=False)
    assert not (paths.state / backoff.STATE_FILE).exists()               # a write after both timers did


def test_c71_a_fresh_limit_on_a_write_reports_the_write_timer(env, monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    paths = store.Paths.from_env()
    with pytest.raises(store.RateLimited) as caught:
        store.Drive(paths)._run("mkdir", "gdrive:sessions/A", root=False)
    hold = caught.value.hold
    assert hold.write_not_before - hold.next_retry_at == pytest.approx(5.0)
    assert hold.retry_after == pytest.approx(hold.write_not_before - NOW, abs=1)


# ===== C-29: `intent` ====================================================================================

LOCAL = "/tmp/x/staging"


@pytest.mark.parametrize("args,expected", [
    (("lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash", "--files-only"), "read"),
    (("lsjson", "gdrive:", "--dirs-only"), "read"),
    (("size", "gdrive:sessions"), "read"),
    (("cat", "gdrive:sessions/A/lease.json"), "read"),
    (("md5sum", "gdrive:sessions/A"), "read"),
    (("copyto", "gdrive:sessions/A/session.md", LOCAL), "read"),
    (("copyto", LOCAL, "gdrive:sessions/A/session.md"), "write"),
    (("copyto", "gdrive:sessions/A/x", "gdrive:sessions/B/x"), "write"),            # remote to remote
    (("copy", "gdrive:sessions", LOCAL, "--include", "*/session.md", "--fast-list", "--checksum",
      "--transfers", "4", "--checkers", "8"), "read"),                              # the bulk download
    (("copy", "gdrive:sessions", LOCAL, "--no-traverse", "--files-from", "/x/list.txt"), "read"),
    (("copy", "gdrive:sessions/A", LOCAL, "--no-traverse", "--files-from", "/x/list.txt"), "read"),
    (("copy", "/x/outbox", "gdrive:sessions", "--no-traverse", "--ignore-times", "--files-from", "/x/l.txt"), "write"),
    (("copy", "--files-from", "/x/gdrive:odd", "/x/outbox", "gdrive:sessions"), "write"),   # a flag's value is not a path
    (("copy", "--transfers", "4", "gdrive:sessions", LOCAL), "read"),
    (("copy", "--include=*/session.md", "gdrive:sessions", LOCAL), "read"),
    (("mkdir", "gdrive:sessions/A"), "write"),
    (("purge", "gdrive:sessions/A"), "write"),
    (("delete", "gdrive:sessions/A", "--files-from", "/x/l.txt"), "write"),
    (("deletefile", "gdrive:sessions/A/x"), "write"),
    (("move", "gdrive:a", "gdrive:b"), "write"),
    (("moveto", "gdrive:a", "gdrive:b"), "write"),
    (("copy", "--drive-chunk-size", "64M", "/local/dir", "gdrive:sessions"), "write"),   # an unknown flag's value looks like a path
    (("copyto", "--bwlimit", "1M", "/local/f", "gdrive:sessions/x"), "write"),
    (("someday-new", "gdrive:sessions"), "write"),                                  # unknown: the longer wait
    (("copy",), "write"),
    ((), "write"),
])
def test_c29_intent_table(args, expected):
    assert remote_words.intent(args) == expected


def test_c29_every_rclone_command_the_code_runs_is_in_the_table():
    """A new subcommand must be placed on purpose: this reads the literal commands passed to `_run`."""
    seen: set[str] = set()
    for source in (ROOT / "src" / "agora").glob("*.py"):
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_run"
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                seen.add(node.args[0].value)
    assert seen >= {"lsjson", "copyto", "mkdir", "purge", "deletefile"}
    known = {"lsjson", "size", "cat", "md5sum", "copy", "copyto", "mkdir", "purge", "delete", "deletefile", "move", "moveto"}
    assert seen <= known, seen - known


def test_c29_the_gate_asks_with_the_kind_of_the_call(env, monkeypatch):
    asked: list[str] = []
    real = backoff.Backoff.check
    monkeypatch.setattr(backoff.Backoff, "check", lambda self, kind="write": asked.append(kind) or real(self, kind))
    drive = store.Drive(store.Paths.from_env())
    drive._run("lsjson", "gdrive:sessions")
    drive._run("mkdir", "gdrive:sessions/A", root=False)
    assert asked[-2:] == ["read", "write"]


# ===== C-36: the read-intent file ========================================================================

def intent_files(state: Path) -> list[Path]:
    d = state / backoff.INTENT_DIR
    return sorted(d.iterdir()) if d.is_dir() else []


def test_c36_the_file_is_there_while_reading_and_gone_afterwards(tmp_path):
    bo, _ = make(tmp_path)
    tmp_path.mkdir(exist_ok=True)
    with bo.read_intent():
        (path,) = intent_files(tmp_path)
        assert re.fullmatch(rf"{os.getpid()}-[0-9a-f]{{8}}", path.name)
        assert path.stat().st_size == 0 and (path.stat().st_mode & 0o777) == 0o600
        assert bo.reads_pending()
    assert intent_files(tmp_path) == [] and not bo.reads_pending()


def test_c36_an_exception_still_removes_the_file(tmp_path):
    bo, _ = make(tmp_path)
    with pytest.raises(RuntimeError):
        with bo.read_intent():
            raise RuntimeError("boom")
    assert intent_files(tmp_path) == [] and backoff._own_intents == []


def test_c36_two_readers_have_two_files(tmp_path, monkeypatch):
    names = iter(["aaaaaaaa", "bbbbbbbb"])          # not the real randomness: an earlier test (#729's golden world) can leave `secrets.token_hex` pinned
    monkeypatch.setattr(backoff.secrets, "token_hex", lambda n=None: next(names))
    a, _ = make(tmp_path)
    b, _ = make(tmp_path)
    with a.read_intent(), b.read_intent():
        assert len(intent_files(tmp_path)) == 2
    assert intent_files(tmp_path) == []


def test_c36_an_old_file_is_ignored_and_not_removed(tmp_path):
    bo, clock = make(tmp_path)
    with bo.read_intent():
        (path,) = intent_files(tmp_path)
        os.utime(path, (NOW - 119, NOW - 119))
        assert bo.reads_pending()
        os.utime(path, (NOW - 120, NOW - 120))
        assert bo.reads_pending()                                     # exactly 120 s is still fresh
        os.utime(path, (NOW - 121, NOW - 121))
        assert not bo.reads_pending() and path.exists()


def test_c36_a_missing_directory_is_no_reader(tmp_path):
    bo, _ = make(tmp_path / "nope")
    assert bo.reads_pending() is False
    with bo.read_intent():                                            # a cold machine: no state directory, no file, no error
        pass
    assert not (tmp_path / "nope").exists()


def test_c36_an_unwritable_directory_is_not_an_error(tmp_path):
    (tmp_path / backoff.INTENT_DIR).write_text("in the way")
    bo, _ = make(tmp_path)
    with bo.read_intent():
        assert bo.reads_pending() is False
    assert (tmp_path / backoff.INTENT_DIR).read_text() == "in the way"


def test_c36_a_read_call_keeps_the_file_fresh_and_a_write_does_not(env, monkeypatch):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    drive = store.Drive(paths)
    with drive.backoff.read_intent():
        (path,) = intent_files(paths.state)
        os.utime(path, (NOW - 100, NOW - 100))
        drive._run("mkdir", "gdrive:sessions/A", root=False)
        assert path.stat().st_mtime == NOW - 100                      # a write call leaves it
        drive._run("lsjson", "gdrive:sessions")
        assert path.stat().st_mtime > NOW - 100 + 50                  # a read call touched it


HOLDER = """
import sys
from pathlib import Path
from agora import backoff
with backoff.Backoff(Path(sys.argv[1]), "default").read_intent():
    print("ready", flush=True)
    sys.stdin.readline()
"""


@contextmanager
def other_process_reading(state: Path):
    """A real second process that is reading until it is told to stop (or is killed by the test)."""
    proc = subprocess.Popen([sys.executable, "-c", HOLDER, str(state)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "ready"
        yield proc
    finally:
        if proc.poll() is None:
            proc.stdin.close()
            proc.wait(timeout=30)
        proc.stdout.close()


def test_c36_another_process_is_seen_while_it_reads_and_not_after(tmp_path):
    tmp_path.mkdir(exist_ok=True)
    bo, _ = make(tmp_path)
    with other_process_reading(tmp_path) as proc:
        assert bo.reads_pending()
        (path,) = intent_files(tmp_path)
        assert path.name.startswith(f"{proc.pid}-")
        proc.stdin.write("\n")
        proc.stdin.flush()
        assert proc.wait(timeout=30) == 0
    assert not bo.reads_pending() and intent_files(tmp_path) == []


def test_c36_a_killed_reader_leaves_its_file_and_it_goes_stale(tmp_path):
    tmp_path.mkdir(exist_ok=True)
    bo, _ = make(tmp_path)
    with other_process_reading(tmp_path) as proc:
        os.kill(proc.pid, signal.SIGKILL)                              # our own child, by the pid we kept
        proc.wait(timeout=30)
    (path,) = intent_files(tmp_path)
    assert bo.reads_pending()                                          # fresh for a while: the uploader cannot tell
    os.utime(path, (NOW - 500, NOW - 500))
    assert not bo.reads_pending() and path.exists()


# ---- who says it: commands -------------------------------------------------------------------------

@pytest.fixture
def watch(env, monkeypatch, tmp_path):
    """Every rclone call writes how many read-intent files exist at that moment to `intents.log`."""
    wrapper = tmp_path / "rclone-watch"
    log = tmp_path / "intents.log"
    wrapper.write_text(f"#!/bin/sh\nls -A \"$AGORA_STATE_DIR/{backoff.INTENT_DIR}\" 2>/dev/null | wc -l >> {log}\n"
                       f"exec {os.environ['AGORA_RCLONE']} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))

    def seen() -> list[int]:
        return [int(line) for line in log.read_text().split()] if log.exists() else []
    seen.reset = lambda: log.unlink(missing_ok=True)
    return seen


def _known(world):
    (ulid,) = world(1, local=True)
    return ulid, store.Paths.from_env()


def test_c36_show_holds_exactly_one_file_during_every_call_and_none_after(world, watch, run, env):
    ulid, paths = _known(world)
    watch.reset()                                      # the "other machine" and the first sync went through the wrapper too
    code, out, err = run("show", "session", f"agora:{ulid}")
    assert code == 0 and watch() and set(watch()) == {1}
    assert intent_files(paths.state) == []


def test_c36_show_remote_holds_one_file(world, watch, run):
    ulid, paths = _known(world)
    watch.reset()
    code, out, err = run("show", "session", f"agora:{ulid}", "--remote")
    assert code == 0 and watch() and set(watch()) == {1}
    assert intent_files(paths.state) == []


def test_c36_search_strict_holds_one_file(world, watch, run):
    ulid, paths = _known(world)
    watch.reset()
    code, out, err = run("search", "session", "--strict")
    assert code == 0 and watch() and set(watch()) == {1}
    assert intent_files(paths.state) == []


def test_c36_show_no_sync_still_reads_drive_and_holds_one_file(world, watch, run):
    """`show --no-sync` only skips the index recovery: `cmd_show` still syncs, so it is a Drive read."""
    ulid, paths = _known(world)
    watch.reset()
    code, out, err = run("show", "session", f"agora:{ulid}", "--no-sync")
    assert code == 0 and watch() and set(watch()) == {1}
    assert intent_files(paths.state) == []


def test_c36_lease_inspect_holds_one_file(world, watch, run):
    ulid, paths = _known(world)
    watch.reset()
    code, out, err = run("lease", "inspect", "--session", f"agora:{ulid}")
    assert watch() and set(watch()) == {1}
    assert intent_files(paths.state) == []


@pytest.mark.parametrize("argv", [
    ("search", "session"),                                    # the plain search is not a person waiting on one answer
    ("pull", "session"),
])
def test_c36_other_commands_make_no_file(world, watch, run, argv):
    ulid, paths = _known(world)
    watch.reset()
    code, *_ = run(*argv, *((f"agora:{ulid}",) if argv[0] == "pull" else ()))
    assert watch() and set(watch()) == {0}


def test_c36_no_file_for_the_modes_that_do_not_call_drive(world, run):
    ulid, paths = _known(world)
    (paths.state / backoff.INTENT_DIR).mkdir(parents=True, exist_ok=True)
    for argv in (("show", "session", f"agora:{ulid}", "--local-only"), ("search", "session", "--no-sync")):
        run(*argv)
        assert intent_files(paths.state) == [], argv


def test_c36_an_unexpected_error_inside_the_command_still_removes_it(world, run, monkeypatch):
    ulid, paths = _known(world)

    def boom(args, paths):
        assert len(intent_files(paths.state)) == 1
        raise RuntimeError("boom")

    monkeypatch.setitem(cli.ACTIONS, "show", boom)
    code, out, err = run("show", "session", f"agora:{ulid}")
    assert code == 2 and intent_files(paths.state) == []


def test_c36_a_directory_that_cannot_be_made_does_not_stop_the_read(world, run):
    ulid, paths = _known(world)
    (paths.state / backoff.INTENT_DIR).write_text("in the way")
    code, out, err = run("show", "session", f"agora:{ulid}")
    assert code == 0 and out


# ---- who gives way: the uploader ---------------------------------------------------------------------

def flag(paths, *, age: float = 0.0, name: str = "99999-deadbeef") -> Path:
    directory = paths.state / backoff.INTENT_DIR
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text("")
    os.utime(path, (NOW - age, NOW - age))
    return path


def sleepers(paths, *, drop_after: int | None = None, path: Path | None = None):
    """A sleep that records its argument, checks the upload lock is free, and may end the read."""
    log: list[float] = []

    def sleep(seconds: float) -> None:
        log.append(seconds)
        lock = store.hold_upload_lock(paths)
        assert lock is not None, "the uploader slept while holding the upload lock"
        lock.close()
        if drop_after is not None and len(log) == drop_after:
            path.unlink()
    return log, sleep


def test_c36_the_uploader_gives_way_in_half_seconds_up_to_the_limit(env):
    paths = store.Paths.from_env()
    flag(paths)
    log, sleep = sleepers(paths)
    waited = background._give_way_to_reads(paths, sleep)
    assert log == [0.5] * 10 and waited == pytest.approx(5.0)


def test_c36_the_last_step_is_the_rest_of_the_limit(env, monkeypatch):
    monkeypatch.setenv(backoff.YIELD_ENV, "1.2")
    paths = store.Paths.from_env()
    flag(paths)
    log, sleep = sleepers(paths)
    background._give_way_to_reads(paths, sleep)
    assert log == pytest.approx([0.5, 0.5, 0.2])


def test_c36_it_stops_the_moment_the_last_read_ends(env):
    paths = store.Paths.from_env()
    path = flag(paths)
    log, sleep = sleepers(paths, drop_after=3, path=path)
    assert background._give_way_to_reads(paths, sleep) == pytest.approx(1.5)
    assert log == [0.5] * 3


def test_c36_an_old_flag_is_not_given_way_to(env):
    paths = store.Paths.from_env()
    flag(paths, age=121)
    log, sleep = sleepers(paths)
    assert background._give_way_to_reads(paths, sleep) == 0 and log == []


def test_c36_zero_turns_the_give_way_off(env, monkeypatch):
    monkeypatch.setenv(backoff.YIELD_ENV, "0")
    paths = store.Paths.from_env()
    flag(paths)
    log, sleep = sleepers(paths)
    assert background._give_way_to_reads(paths, sleep) == 0 and log == []


def test_c36_it_gives_way_to_a_reader_in_another_process(env):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    with other_process_reading(paths.state) as proc:
        log: list[float] = []

        def sleep(seconds: float) -> None:
            log.append(seconds)
            if len(log) == 2:                                          # the reader finishes while the uploader waits
                proc.stdin.write("\n")
                proc.stdin.flush()
                assert proc.wait(timeout=30) == 0

        waited = background._give_way_to_reads(paths, sleep)
    assert log == [0.5, 0.5] and waited == pytest.approx(1.0)


def test_c36_the_detached_uploader_gives_way_before_it_takes_the_lock_and_then_uploads(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _staged(paths)
    flag(paths)
    asked: list[bool] = []
    log, fake = sleepers(paths)                                         # its sleep also checks the lock is free
    real = background._give_way_to_reads

    def watched(p, sleep=None):
        asked.append(_lock_is_free(p))                                 # nothing is held when it starts to wait
        return real(p, fake)

    monkeypatch.setattr(background, "_give_way_to_reads", watched)
    assert background.run(paths, notices=True) == 0
    assert asked and asked[0] is True and log == [0.5] * 10 and not store.waiting_ulids(paths)
    assert calls(env)                                                   # and the upload went ahead after it


def test_c36_an_inline_run_does_not_give_way(env, monkeypatch):
    paths = store.Paths.from_env()
    _staged(paths)
    flag(paths)
    monkeypatch.setattr(background, "_give_way_to_reads", lambda *a, **k: pytest.fail("inline gave way"))
    assert background.run(paths) == 0 and not store.waiting_ulids(paths)


def test_c36_a_real_uploader_process_is_not_starved_by_a_reader_that_never_ends(env, monkeypatch):
    """Cross-process, nothing injected: the reader holds its file the whole time, the uploader waits its
    one second and then goes ahead anyway."""
    monkeypatch.setenv("AGORA_UPLOAD", "")
    monkeypatch.delenv("AGORA_NOW")
    monkeypatch.setenv(backoff.YIELD_ENV, "1")
    paths = store.Paths.from_env()
    _staged(paths)
    with other_process_reading(paths.state):
        assert background.start(paths) == background.STARTED
        _wait_until(lambda p: not store.waiting_ulids(p) and _lock_is_free(p), paths)
        assert intent_files(paths.state)                                # the reader was still there when it finished
    assert not store.waiting_ulids(paths)


# ===== C-38 / C-31: the settings ============================================================================

def test_c38_parse_config_is_pure_and_names_the_bad_ones(capsys):
    good, none = backoff.parse_config({})
    assert good == backoff.BackoffConfig() and none == []
    cfg, bad = backoff.parse_config({backoff.BASE_ENV: "2", backoff.CAP_ENV: "40", backoff.YIELD_ENV: "0"})
    assert (cfg.base, cfg.cap, cfg.yield_seconds) == (2.0, 40.0, 0.0) and bad == []
    cfg, bad = backoff.parse_config({backoff.BASE_ENV: "x", backoff.YIELD_ENV: "61", backoff.RETRIES_ENV: "0",
                                     backoff.LOW_LEVEL_RETRIES_ENV: "5"})
    assert cfg == backoff.BackoffConfig() and bad == [backoff.BASE_ENV, backoff.YIELD_ENV, backoff.RETRIES_ENV]
    cfg, bad = backoff.parse_config({backoff.CAP_ENV: "1e9"})
    assert cfg.cap == backoff.MAX_CAP and bad == [backoff.CAP_ENV]
    cfg, bad = backoff.parse_config({backoff.BASE_ENV: "50", backoff.CAP_ENV: "40"})
    assert (cfg.base, cfg.cap) == (5.0, 300.0) and bad == [backoff.CAP_ENV]
    assert backoff.parse_config({backoff.CAP_ENV: "inf"})[1] == [backoff.CAP_ENV]
    assert capsys.readouterr().err == ""                                              # it prints nothing
    assert backoff._warned == set()


@pytest.mark.parametrize("name,value", [
    (backoff.BASE_ENV, "0"), (backoff.BASE_ENV, "-1"), (backoff.BASE_ENV, "3601"), (backoff.BASE_ENV, "abc"),
    (backoff.BASE_ENV, "nan"), (backoff.BASE_ENV, "inf"),
    (backoff.CAP_ENV, "0"), (backoff.CAP_ENV, "86401"), (backoff.CAP_ENV, "1e400"), (backoff.CAP_ENV, "inf"),
    (backoff.YIELD_ENV, "-0.5"), (backoff.YIELD_ENV, "60.5"), (backoff.YIELD_ENV, "nan"), (backoff.YIELD_ENV, "soon"),
    (backoff.RETRIES_ENV, "0"), (backoff.RETRIES_ENV, "11"), (backoff.RETRIES_ENV, "abc"), (backoff.RETRIES_ENV, "1.5"),
    (backoff.LOW_LEVEL_RETRIES_ENV, "0"), (backoff.LOW_LEVEL_RETRIES_ENV, "21"), (backoff.LOW_LEVEL_RETRIES_ENV, "-1"),
])
def test_c38_strict_names_the_variable(name, value, monkeypatch):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError) as caught:
        backoff.config_from_env(strict=True)
    assert name in str(caught.value)
    with pytest.raises(ValueError):
        backoff.validate_env()


def test_c38_a_cap_below_the_base_is_refused_by_name(monkeypatch):
    monkeypatch.setenv(backoff.BASE_ENV, "50")
    monkeypatch.setenv(backoff.CAP_ENV, "40")
    with pytest.raises(ValueError) as caught:
        backoff.config_from_env(strict=True)
    assert backoff.CAP_ENV in str(caught.value)


def test_c38_strict_accepts_the_edges(monkeypatch):
    for name, value in ((backoff.BASE_ENV, "3600"), (backoff.CAP_ENV, "86400"), (backoff.YIELD_ENV, "0"),
                        (backoff.RETRIES_ENV, "10"), (backoff.LOW_LEVEL_RETRIES_ENV, "20")):
        monkeypatch.setenv(name, value)
    cfg = backoff.config_from_env(strict=True)
    assert (cfg.base, cfg.cap, cfg.yield_seconds) == (3600.0, 86400.0, 0.0)
    monkeypatch.setenv(backoff.YIELD_ENV, "60")
    assert backoff.config_from_env(strict=True).yield_seconds == 60.0


def test_c38_lenient_still_says_one_line_and_goes_on(monkeypatch, capsys):
    monkeypatch.setenv(backoff.YIELD_ENV, "99")
    assert backoff.config_from_env().yield_seconds == backoff.DEFAULT_YIELD
    backoff.config_from_env()
    assert capsys.readouterr().err == f"[agora] {backoff.YIELD_ENV} 的值不合法，改用預設\n"


BAD_VALUES = [(backoff.BASE_ENV, "0"), (backoff.BASE_ENV, "abc"), (backoff.CAP_ENV, "86401"), (backoff.CAP_ENV, "inf"),
              (backoff.YIELD_ENV, "-1"), (backoff.YIELD_ENV, "61"), (backoff.RETRIES_ENV, "0"), (backoff.RETRIES_ENV, "11"),
              (backoff.LOW_LEVEL_RETRIES_ENV, "21"), (backoff.LOW_LEVEL_RETRIES_ENV, "abc")]


def refused_before_io(run, env, paths, argv, name):
    before = (paths.state.exists(), tree(paths.state), tree(paths.outbox))
    code, out, err = run(*argv)
    assert code == 1 and out == "", (argv, code, err)
    assert name in err and "[agora]" in err
    assert calls(env) == []                                            # no rclone
    assert (paths.state.exists(), tree(paths.state), tree(paths.outbox)) == before     # nothing touched, not even the intent dir
    assert not (paths.state / backoff.INTENT_DIR).exists()


@pytest.mark.parametrize("name,value", BAD_VALUES)
@pytest.mark.parametrize("argv", [("search", "session"), ("push", "session", AGORA_ID)])
def test_c38_c31_a_foreground_command_refuses_every_bad_value_before_any_io(world, run, env, monkeypatch, name, value, argv):
    _, paths = _known(world)
    monkeypatch.setenv(name, value)
    refused_before_io(run, env, paths, argv, name)


@pytest.mark.parametrize("argv", [
    ("show", "session", AGORA_ID), ("show", "session", AGORA_ID, "--remote"), ("search", "session", "--strict"),
    ("pull", "session", AGORA_ID), ("delete", "session", AGORA_ID), ("migrate", "inventory"),
])
def test_c38_every_command_that_calls_drive_refuses(world, run, env, monkeypatch, argv):
    _, paths = _known(world)
    monkeypatch.setenv(backoff.CAP_ENV, "0")
    refused_before_io(run, env, paths, argv, backoff.CAP_ENV)


def test_c38_show_no_sync_is_a_drive_read_and_refuses_a_bad_value(world, run, env, monkeypatch):
    ulid, paths = _known(world)
    monkeypatch.setenv(backoff.BASE_ENV, "abc")
    code, out, err = run("show", "session", f"agora:{ulid}", "--no-sync")
    assert code == 1 and out == "" and "不合法" in err and backoff.BASE_ENV in err, (code, err)
    assert calls(env) == []


def test_c38_a_cap_below_the_base_is_exit_1_for_a_command(world, run, env, monkeypatch):
    _, paths = _known(world)
    monkeypatch.setenv(backoff.BASE_ENV, "50")
    monkeypatch.setenv(backoff.CAP_ENV, "40")
    refused_before_io(run, env, paths, ("search", "session"), backoff.CAP_ENV)


def test_c38_all_the_bad_ones_are_named_at_once(world, run, env, monkeypatch):
    _, paths = _known(world)
    monkeypatch.setenv(backoff.YIELD_ENV, "x")
    monkeypatch.setenv(backoff.RETRIES_ENV, "x")
    code, out, err = run("search", "session")
    assert code == 1 and backoff.YIELD_ENV in err and backoff.RETRIES_ENV in err


def test_c38_the_commands_that_never_call_drive_ignore_the_variables(world, run, env, monkeypatch):
    ulid, paths = _known(world)
    for name, value in BAD_VALUES:
        monkeypatch.setenv(name, value)
    for argv in (("show", "session", f"agora:{ulid}", "--local-only"), ("capabilities", "--json")):
        code, out, err = run(*argv)
        assert code == 0 and out and "不合法" not in err, (argv, code, err)
    assert calls(env) == []                                            # not one rclone call, so nothing to refuse
    for argv in (("search", "session", "--no-sync"),):
        code, out, err = run(*argv)                                    # may still fetch a raw: lenient there, never exit 1
        assert code == 0 and out and "背景退避" not in err, (argv, code, err)


def test_c38_good_values_at_the_edges_run_normally(world, run, monkeypatch):
    _, paths = _known(world)
    for name, value in ((backoff.BASE_ENV, "3600"), (backoff.CAP_ENV, "86400"), (backoff.YIELD_ENV, "0"),
                        (backoff.RETRIES_ENV, "10"), (backoff.LOW_LEVEL_RETRIES_ENV, "20")):
        monkeypatch.setenv(name, value)
    code, out, err = run("search", "session")
    assert code == 0 and "不合法" not in err


def test_c31_good_retry_values_still_reach_rclone_and_unset_ones_do_not(world, run, env, monkeypatch):
    _, paths = _known(world)
    run("search", "session")
    assert calls(env) and all("--retries" not in c and "--low-level-retries" not in c for c in calls(env))
    (env.parent / "calls.log").unlink()
    monkeypatch.setenv(backoff.RETRIES_ENV, "2")
    (paths.state / "last-sync").unlink(missing_ok=True)
    run("search", "session")
    assert calls(env) and all(c[c.index("--retries") + 1] == "2" for c in calls(env))


def test_c38_the_background_run_says_one_line_and_uses_the_defaults(env, monkeypatch, capsys):
    monkeypatch.setenv(backoff.YIELD_ENV, "soon")
    monkeypatch.setenv(backoff.RETRIES_ENV, "0")
    paths = store.Paths.from_env()
    _staged(paths)
    assert background.run(paths, notices=True) == 0
    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if "退避" in line or "不合法" in line]
    assert lines == [f"[agora] 背景退避設定有誤，改用預設：{backoff.YIELD_ENV}, {backoff.RETRIES_ENV}"], err
    assert not store.waiting_ulids(paths)                              # and it still uploaded


def test_c38_a_watched_run_does_not_repeat_what_the_command_already_refused(env, monkeypatch, capsys):
    monkeypatch.setenv(backoff.YIELD_ENV, "soon")
    paths = store.Paths.from_env()
    _staged(paths)
    assert background.run(paths) == 0
    assert "背景退避" not in capsys.readouterr().err


def test_c38_a_detached_uploader_process_with_bad_settings_logs_one_line_and_finishes(env, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "")
    monkeypatch.delenv("AGORA_NOW")
    monkeypatch.setenv(backoff.YIELD_ENV, "-3")
    monkeypatch.setenv(backoff.BASE_ENV, "abc")
    monkeypatch.setenv(backoff.LOW_LEVEL_RETRIES_ENV, "99")
    paths = store.Paths.from_env()
    _staged(paths)
    assert background.start(paths) == background.STARTED
    _wait_until(lambda p: not store.waiting_ulids(p) and _lock_is_free(p), paths)
    _wait_until(lambda p: "背景上傳結束" in (p.state / "upload.log").read_text(encoding="utf-8"), paths)
    with (paths.state / "upload.log").open("a", encoding="utf-8") as log_file:
        log_file.write("[agora] 已上傳 01arz3ndektsv4rrffq69abc99\n")
    log = (paths.state / "upload.log").read_text(encoding="utf-8")
    bad = [line for line in log.splitlines() if "背景退避設定有誤" in line]
    assert bad == [f"[agora] 背景退避設定有誤，改用預設：{backoff.BASE_ENV}, {backoff.YIELD_ENV}, {backoff.LOW_LEVEL_RETRIES_ENV}"], log
    assert "的值不合法" not in log                                       # the lenient readers did not add their own
    # Session identifiers can coincidentally contain the rejected values.
    # #1060 C-4: the timing line carries counts (hold_ms=99 is a count, not a rejected value); it is not what this checks
    plain = "\n".join(line for line in log.splitlines() if not line.startswith("agora-upload-timing "))
    without_ulids = re.sub(r"(?i)\b[0-7][0-9a-hjkmnp-tv-z]{25}\b", "<ULID>", plain)
    assert "-3" not in without_ulids and "abc" not in without_ulids and "99" not in without_ulids
    assert not store.waiting_ulids(paths)


# ===== C-39 / C-41: what is declared and what is said ========================================================

def test_c39_the_capabilities_list_the_yield_variable_and_not_the_dropped_total(capsys):
    assert cli.main(["capabilities", "--json"]) == 0
    caps = json.loads(capsys.readouterr().out)["capabilities"]
    assert caps["backoff_env"] == [backoff.BASE_ENV, backoff.CAP_ENV, backoff.YIELD_ENV, backoff.RETRIES_ENV,
                                   backoff.LOW_LEVEL_RETRIES_ENV]
    assert "AGORA_UPLOAD_YIELD_SECONDS" in caps["backoff_env"] and "AGORA_UPLOAD_BACKOFF_TOTAL_SECONDS" not in caps["backoff_env"]
    assert caps["version"] > 16 and fingerprint.CAPABILITIES_PAYLOAD["capabilities"]["version"] == caps["version"]
    assert set(caps["backoff_env"]) == set(backoff.ENV_NAMES)


README = (ROOT / "README.md").read_text(encoding="utf-8")


def _section() -> str:
    start = README.index("## Drive 限流時的退避")
    return README[start:README.index("\n## ", start + 3)]


def test_c41_the_readme_describes_the_read_priority_and_the_settings_honestly():
    text = _section()
    for must in ("read-intent.d", "AGORA_UPLOAD_YIELD_SECONDS", "盡力而為", "結束碼 1", "背景退避設定有誤",
                 "共用同一個 OAuth client 時，Drive 的配額是所有使用者", "專用的 OAuth client"):
        assert must in text, must
    for banned in ("全域公平", "保證不被限流", "全域", "公平", "協調"):
        assert banned not in text, banned


def test_c41_no_new_text_claims_fairness_or_a_guarantee():
    sources = ["backoff.py", "remote_words.py", "background.py", "show_remote.py", "lease_cli.py", "remote_exit.py"]
    texts = {name: (ROOT / "src" / "agora" / name).read_text(encoding="utf-8") for name in sources}
    texts["--help"] = cli.build_parser().format_help()
    for name, text in texts.items():
        for banned in ("全域公平", "保證不被限流", "公平", "全域"):
            assert banned not in text, f"{name} says {banned!r}"
        assert not re.search(r"guarantee[sd]? .*rate", text, re.IGNORECASE), name
