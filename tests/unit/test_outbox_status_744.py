import _guard

"""#744 PR-D "不觸網的 outbox 狀態介面" (design `744-backoff-status.md`, C-42 ～ C-52 and the D-a ～ D-g corrections).

`agora outbox status [--json]` reads the outbox directory names, `publish-results.jsonl`, `outbox-errors.json`, the
back-off window and `/proc/locks`, and changes nothing. Every test name starts with the contract it holds.
The clock is the injected `wall` / `AGORA_NOW`, `/proc/locks` is injected as text where a test wants a lock without
a second process, and nothing sleeps. The tests that need a real lock holder start one process of their own and
stop only that pid."""

import ast
import builtins
import contextlib
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agora import background, backoff, cli, deadline, fingerprint, lease, outbox_errors, outbox_status
from agora import publish, publish_results, store
from test_segment_write import _stage, data_of, env  # noqa: F401
from _deadline_744_world import calls, run, world  # noqa: F401
from test_hold_until_744 import _detached, lasts_sync, raw_timer_scan
from test_rate_limited_exit_744 import RATE_RE, rate_lines
from test_segment_write import _header
from agora import header as h, remote_exit

NOW = 1_800_000_000.0
STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ"
LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
SRC = Path(store.__file__).parent
README = (Path(cli.__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
MACHINE = re.compile(r"^agora-outbox-status \d+ entries snapshot_at=" + STAMP + "$")
ME = "me-owner"


def u(n: int) -> str:
    """A ULID-shaped folder name that sorts like `n`."""
    return f"{n:026d}"


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(backoff, "_warned", set())
    monkeypatch.setattr(publish_results, "_warned_errors", False)
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_LEASE_OWNER", ME)
    monkeypatch.setenv("AGORA_LEASE_HOST", "host-1")
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    monkeypatch.setattr(background, "_said_limited", False)
    publish.REFUSED.clear()
    remote_exit.reset()


@pytest.fixture
def paths(env):
    return store.Paths.from_env()


# ---- helpers -------------------------------------------------------------------------------------

def mk(paths, name: str, *, mtime: float | None = None, session: bool = True) -> Path:
    folder = paths.outbox / name
    folder.mkdir(parents=True, exist_ok=True)
    if session:
        (folder / "session.md").write_text("x", encoding="utf-8")
    if mtime is not None:
        os.utime(folder, (mtime, mtime))
    return folder


def row(ulid: str, **over) -> dict:
    return {"v": 1, "ts": "2027-01-15T07:59:00Z", "batch": "ab12cd34", "id": f"agora:{ulid}", "result": "waiting",
            "code": None, "g": 1, "owner": "someone", "mode": "background", **over}


def put_results(paths, rows: list[dict]) -> None:
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / publish_results.RESULTS_FILE).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def put_errors(paths, entries: dict) -> None:
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / outbox_errors.FILE).write_text(json.dumps({"v": 1, "entries": entries}), encoding="utf-8")


def window(paths, *, nxt: float = NOW + 60, wnb: float | None = None, count: int = 3, scope: str = "default") -> dict:
    rec = {"v": 1, "scope": scope, "next_retry_at": nxt, "consecutive": count, "last_at": NOW - 1,
           "last_hint_seconds": None}
    if wnb is not None:
        rec["write_not_before"] = wnb
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / backoff.STATE_FILE).write_text(json.dumps(rec), encoding="utf-8")
    return rec


def lock_file(paths, owner: str | None = None) -> Path:
    paths.state.mkdir(parents=True, exist_ok=True)
    f = paths.state / "upload.lock"
    f.write_text("" if owner is None else f"{background.OWNER_PREFIX} {owner} host-9\n", encoding="utf-8")
    return f


def locks_line(path: Path, *, kind: str = "FLOCK", waiter: bool = False, bump: int = 0) -> str:
    st = os.stat(path)
    return (f"7: {'-> ' if waiter else ''}{kind}  ADVISORY  WRITE 4242 "
            f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino + bump} 0 EOF\n")


NO_LOCKS = "1: FLOCK  ADVISORY  WRITE 1 00:01:1 0 EOF\n"


def snap(paths, *, locks: str | None = NO_LOCKS, now: float = NOW) -> dict:
    return outbox_status.snapshot(paths, wall=lambda: now, proc_locks=lambda: locks)


def entry(s: dict, ulid: str) -> dict:
    return next(e for e in s["entries"] if e["id"] == f"agora:{ulid}")


def tree_of(*roots: Path) -> dict:
    """Path, type, size, mtime_ns and content hash of everything under `roots` (a root that is not there is `None`)."""
    out = {}
    for root in roots:
        if not root.exists():
            out[str(root)] = None
            continue
        for p in sorted([root, *root.rglob("*")]):
            st = p.lstat()
            digest = hashlib.sha1(p.read_bytes()).hexdigest() if p.is_file() and not p.is_symlink() else None
            out[str(p)] = (st.st_mode, st.st_size, st.st_mtime_ns, digest)
    return out


def machine(paths) -> dict:
    return tree_of(paths.state, paths.cache, paths.config)


@contextlib.contextmanager
def hands_off(monkeypatch):
    """Anything that writes, locks, renames, deletes or starts a process fails the test at once (C-43)."""
    real_open, real_os_open = builtins.open, os.open

    def boom(name):
        def fail(*a, **k):
            raise AssertionError(f"{name}{a[:1]} must not be called by `outbox status`")
        return fail

    def guarded_open(file, mode="r", *a, **k):
        assert not set(mode) & set("wax+"), f"open({file!r}, {mode!r}) writes"
        return real_open(file, mode, *a, **k)

    def guarded_os_open(path, flags, *a, **k):
        assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND), f"os.open({path!r}) writes"
        return real_os_open(path, flags, *a, **k)

    with monkeypatch.context() as m:
        for mod, names in ((fcntl, ("flock", "lockf")),
                           (os, ("rename", "replace", "unlink", "remove", "rmdir", "mkdir", "makedirs", "truncate",
                                 "ftruncate", "utime", "chmod", "symlink", "link", "fork", "system")),
                           (subprocess, ("Popen", "run", "check_output")), (shutil, ("rmtree", "copy", "move"))):
            for name in names:
                m.setattr(mod, name, boom(f"{mod.__name__}.{name}"))
        m.setattr(builtins, "open", guarded_open)
        m.setattr(os, "open", guarded_os_open)
        yield


def run_cli(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


class Holder:
    """A process that holds `upload.lock` the way an uploader does, until `stop()`."""

    def __init__(self, paths, owner: str = ME):
        self.proc = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl,sys,os\n"
             "f=open(sys.argv[1],'a+'); fcntl.flock(f, fcntl.LOCK_EX|fcntl.LOCK_NB); f.truncate(0)\n"
             "f.write(f'{sys.argv[2]} {sys.argv[3]} host-9\\n'); f.flush()\n"
             "print('READY', flush=True); sys.stdin.read()", str(paths.state / "upload.lock"),
             background.OWNER_PREFIX, owner], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        paths.state.mkdir(parents=True, exist_ok=True)
        assert self.proc.stdout.readline().strip() == "READY"

    def stop(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=20)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()


@pytest.fixture
def holder(paths):
    made = []

    def start(owner: str = ME):
        h = Holder(paths, owner)
        made.append(h)
        return h
    yield start
    for h in made:
        h.stop()


# ---- C-42: the command and its early dispatch ----------------------------------------------------

@pytest.mark.parametrize("argv", [["outbox"], ["outbox", "bogus"], ["outbox", "status", "extra"],
                                  ["outbox", "status", "--bogus"], ["outbox", "--json", "status"],
                                  ["outbox", "status", "--json", "--json"], ["outbox", "status", "--agent-arg=x"],
                                  ["outbox", "status", "--add-tag", "t"], ["outbox", "status", "--json", "x"]])
def test_c42_anything_but_status_and_json_is_exit_1_with_a_usage_line_and_no_stdout(capsys, paths, argv):
    code, out, err = run_cli(capsys, *argv)
    assert code == 1 and out == ""
    assert err.startswith("[agora]") and "agora outbox status [--json]" in err
    assert "agora-outbox-status" not in err


def test_c42_it_is_dispatched_before_recover_pending_the_parser_and_env_validation(capsys, paths, monkeypatch):
    (paths.state / "pending").mkdir(parents=True)
    (paths.state / "pending" / "x.json").write_text("{}")
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **k: pytest.fail("recover_pending ran"))
    monkeypatch.setattr(cli, "build_parser", lambda *a, **k: pytest.fail("the argparse grammar ran"))
    monkeypatch.setenv("AGORA_BACKOFF_BASE_SECONDS", "not-a-number")          # a foreground command would exit 1 on this
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "-3")
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    assert code == 0 and json.loads(out)["v"] == 1
    assert [l for l in err.splitlines() if l] == [l for l in err.splitlines() if MACHINE.match(l)] and len(err.splitlines()) == 1


def test_c42_help_and_readme_have_one_line_for_it(capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["--help"])
    assert stop.value.code == 0
    assert "outbox status" in capsys.readouterr().out
    assert re.search(r"^agora outbox status \[--json\]", README, re.M)


# ---- C-43: read only, no lock, no network --------------------------------------------------------

def rich_state(paths) -> None:
    """Every shape the command may meet; nothing here is a clean state."""
    mk(paths, u(1), mtime=NOW - 500)
    mk(paths, f".old-{u(2)}", mtime=NOW - 400)                                  # a stage died after the first rename
    mk(paths, f".done-{u(3)}", mtime=NOW - 300)                                 # set aside by an uploader
    mk(paths, f".old-{u(4)}")                                                    # F1: .old- and a complete .tmp-
    mk(paths, f".tmp-{u(4)}")
    mk(paths, f".tmp-{u(5)}")                                                    # a .tmp- with no .old-: not listed
    (paths.state / "pending").mkdir(parents=True)
    (paths.state / "pending" / "p.json").write_text("{}")
    (paths.state / "trash-queue").mkdir()
    (paths.state / "trash-queue" / u(9)).write_text("")
    put_results(paths, [row(u(1), result="refused", code="unverified"), row(u(3))])
    put_errors(paths, {u(1): {"kind": "offline", "at": NOW - 10}})
    (paths.state / backoff.STATE_FILE).write_text("{ this is not json")
    lock_file(paths, ME)
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "rclone.conf").write_text("[gdrive]\nclient_id = abc\nclient_secret = def\n")
    paths.cache.mkdir(parents=True, exist_ok=True)
    (paths.cache / "marker").write_text("m")


def test_c43_the_whole_machine_is_bit_for_bit_the_same_and_no_guarded_call_is_made(capsys, paths, env, monkeypatch):
    rich_state(paths)
    stub = env.parent / "rclone-stub"
    stub.write_text(f"#!/bin/sh\necho \"$@\" >> {env.parent}/calls.log\nexit 1\n")
    stub.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(stub))
    for argv in (("outbox", "status"), ("outbox", "status", "--json")):
        before = machine(paths)
        with hands_off(monkeypatch):
            code, out, err = run_cli(capsys, *argv)
        assert code == 0 and out, err
        assert machine(paths) == before
        assert calls(env) == [] and not (env.parent / "calls.log").exists()
        assert not (paths.state / backoff.INTENT_DIR).exists()                  # C-36's read-intent file is not made for this


def test_c43_a_state_directory_that_is_not_there_is_not_made(capsys, paths):
    assert not paths.state.exists()
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    data = json.loads(out)
    assert code == 0 and data["entries"] == []
    assert data["sources"] == {"outbox": "ok", "publish_results": "missing", "rate_state": "missing",
                               "outbox_errors": "missing", "lock_probe": "ok", "pending": "ok"}
    assert not paths.state.exists() and not paths.cache.exists()


def test_c43_a_second_process_that_holds_the_lock_keeps_its_owner_line_and_its_hold(capsys, paths, holder):
    h = holder()
    lock = paths.state / "upload.lock"
    before = (lock.read_bytes(), lock.stat().st_mtime_ns)
    assert before[0].startswith(background.OWNER_PREFIX.encode())
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    assert code == 0
    assert (lock.read_bytes(), lock.stat().st_mtime_ns) == before
    f = open(lock, "a+")
    try:
        with pytest.raises(OSError):                                             # the holder still holds it
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        f.close()
    assert h.proc.poll() is None


def test_c43_the_command_starts_no_rclone_even_in_a_real_subprocess(paths, env, tmp_path):
    mk(paths, u(1))
    stub = tmp_path / "rclone-stub"
    stub.write_text(f"#!/bin/sh\necho called >> {tmp_path}/stub-calls\nexit 1\n")
    stub.chmod(0o755)
    e = {**os.environ, "AGORA_RCLONE": str(stub)}
    for extra in ([], ["--json"]):
        done = subprocess.run([sys.executable, "-m", "agora.cli", "outbox", "status", *extra], env=e,
                              capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        assert len(done.stderr.splitlines()) == 1 and MACHINE.match(done.stderr.strip())
    assert not (tmp_path / "stub-calls").exists()


def test_c43_the_module_does_not_reach_for_drive_sync_or_a_lock():
    tree = ast.parse((SRC / "outbox_status.py").read_text(encoding="utf-8"))
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    for banned in ("Drive", "sync", "kick_uploader", "hold_upload_lock", "uploader_is_running", "recover_pending",
                   "flock", "lockf", "Popen", "rename", "replace", "unlink", "truncate", "restore_done", "outbox_ulids",
                   "waiting_ulids"):
        assert banned not in names, banned


# ---- C-44: sources and priority ------------------------------------------------------------------

def test_c44_the_listing_is_the_read_only_twin_of_waiting_ulids(paths, tmp_path):
    for n in range(1, 5):
        mk(paths, u(n))
    mk(paths, f".old-{u(5)}")                      # waiting_ulids puts this one back (a rename: do it on a copy)
    mk(paths, f".done-{u(6)}")
    mk(paths, f".old-{u(7)}")
    mk(paths, f".tmp-{u(7)}")
    mk(paths, f".tmp-{u(8)}")
    mk(paths, f".old-{u(1)}")                      # next to a live entry: not a candidate
    got = {e["id"].removeprefix("agora:"): e["form"] for e in snap(paths)["entries"]}
    assert got == {u(1): "outbox", u(2): "outbox", u(3): "outbox", u(4): "outbox", u(5): "set-aside",
                   u(6): "set-aside", u(7): "partial"}
    copy = tmp_path / "copy"
    shutil.copytree(paths.state, copy / "state")
    twin = store.Paths(config=paths.config, cache=copy / "cache", state=copy / "state")
    assert set(got) == store.waiting_ulids(twin)                                 # the repairing version, on a copy


def test_c44_staged_at_is_the_directorys_own_mtime_and_ids_are_sorted(paths):
    mk(paths, u(2), mtime=NOW - 120)
    mk(paths, u(1), mtime=NOW - 3600)
    s = snap(paths)
    assert [e["id"] for e in s["entries"]] == [f"agora:{u(1)}", f"agora:{u(2)}"]
    assert entry(s, u(1))["staged_at"] == "2027-01-15T07:00:00Z" and entry(s, u(2))["staged_at"] == "2027-01-15T07:58:00Z"


def test_c44_the_last_row_of_each_id_gives_the_attempt_and_the_owner(paths):
    mk(paths, u(1))
    mk(paths, u(2))
    put_results(paths, [row(u(1), ts="2027-01-15T07:00:00Z", owner="first"), row(u(1), ts="2027-01-15T07:30:00Z", owner="second"),
                        row(u(9))])                                           # an id that is not in the outbox is not listed
    s = snap(paths)
    assert (entry(s, u(1))["last_attempt_at"], entry(s, u(1))["owner"]) == ("2027-01-15T07:30:00Z", "second")
    assert (entry(s, u(2))["last_attempt_at"], entry(s, u(2))["owner"]) == (None, None)
    assert len(s["entries"]) == 2 and s["sources"]["publish_results"] == "ok"


def test_c44_a_read_that_says_lost_is_unreadable_and_nothing_is_inferred_from_it(paths, monkeypatch):
    mk(paths, u(1))
    put_results(paths, [row(u(1), result="refused", code="occupied")])
    monkeypatch.setattr(publish_results, "read_new", lambda state, cursor: ([row(u(1), result="refused", code="occupied")], None, True))
    s = snap(paths)
    e = entry(s, u(1))
    assert s["sources"]["publish_results"] == "unreadable"
    assert (e["last_attempt_at"], e["owner"], e["last_error"]) == (None, None, None) and e["stage"] == "staged"


@pytest.mark.parametrize("write, status", [(None, "missing"), ("{ broken", "invalid"), ('{"v": 2, "entries": {}}', "invalid"),
                                           ('{"v": 1, "entries": {"x": {"kind": "weird", "at": 1}}}', "invalid"),
                                           ('{"v": 1, "entries": []}', "invalid"),
                                           ('{"v": 1, "entries": {}}', "ok")])
def test_c44_outbox_errors_is_ok_missing_or_invalid_and_invalid_counts_as_none(paths, write, status):
    mk(paths, u(1))
    if write is not None:
        paths.state.mkdir(parents=True, exist_ok=True)
        (paths.state / outbox_errors.FILE).write_text(write)
    s = snap(paths)
    assert s["sources"]["outbox_errors"] == status and entry(s, u(1))["last_error"] is None


@pytest.mark.parametrize("write, status", [(None, "missing"), ("{ broken", "invalid"), ('{"v": 7}', "invalid")])
def test_c44_rate_state_is_ok_missing_or_invalid_and_never_blocks_the_snapshot(paths, write, status):
    mk(paths, u(1))
    if write is not None:
        paths.state.mkdir(parents=True, exist_ok=True)
        (paths.state / backoff.STATE_FILE).write_text(write)
    s = snap(paths)
    assert s["sources"]["rate_state"] == status and s["rate_limit"] is None
    window(paths)
    assert snap(paths)["sources"]["rate_state"] == "ok"


@pytest.mark.parametrize("code, kind", [("occupied", "lease-conflict"), ("lost", "lease-conflict"), ("stale-base", "lease-conflict"),
                                        ("unverified", "lease-unverified")])
def test_c44_a_refused_last_row_names_the_lease_kind_at_its_own_time(paths, code, kind):
    mk(paths, u(1))
    put_results(paths, [row(u(1), result="refused", code=code, ts="2027-01-15T07:55:00Z")])
    put_errors(paths, {u(1): {"kind": "offline", "at": NOW - 5}})                 # newer, but the lease says it first
    assert entry(snap(paths), u(1))["last_error"] == {"kind": kind, "at": "2027-01-15T07:55:00Z"}


def test_c44_an_upload_error_older_than_the_last_row_is_ignored_and_one_not_older_is_used(paths):
    mk(paths, u(1))
    put_results(paths, [row(u(1), ts="2027-01-15T07:50:00Z")])                   # 1799999400
    put_errors(paths, {u(1): {"kind": "offline", "at": 1_799_999_399}})
    assert entry(snap(paths), u(1))["last_error"] is None
    put_errors(paths, {u(1): {"kind": "rate-limited", "at": 1_799_999_400}})
    assert entry(snap(paths), u(1))["last_error"] == {"kind": "rate-limited", "at": "2027-01-15T07:50:00Z"}


def test_c44_a_retry_wait_entry_without_a_recorded_error_has_no_kind_it_is_not_guessed_from_the_window(paths):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    e = entry(snap(paths), u(1))
    assert e["stage"] == "retry-wait" and e["last_error"] is None


# ---- C-45: the stage table ------------------------------------------------------------------------

def stage_of(paths, *, locks_for=None, locks=None, ulid=None, now=NOW):
    ulid = ulid or u(1)
    if locks_for is not None:
        locks = locks_line(locks_for)
    return entry(snap(paths, locks=NO_LOCKS if locks is None else locks, now=now), ulid)


def test_c45_a_holder_with_another_owner_is_owner_mismatch(paths):
    mk(paths, u(1))
    lock = lock_file(paths, "somebody-else")
    e = stage_of(paths, locks_for=lock)
    assert e["stage"] == "owner-mismatch"


def test_c45_a_holder_with_our_owner_is_uploading_even_with_a_window_or_a_refused_row(paths):
    mk(paths, u(1))
    lock = lock_file(paths, ME)
    assert stage_of(paths, locks_for=lock)["stage"] == "uploading"
    put_results(paths, [row(u(1), result="refused", code="occupied")])
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    assert stage_of(paths, locks_for=lock)["stage"] == "uploading"                # not lease-refused, not retry-wait
    s = snap(paths, locks=locks_line(lock))
    assert s["uploader"] == {"lock_holder": "alive", "owner": ME}


def test_c45_a_holder_whose_owner_cannot_be_read_is_uploading_not_a_mismatch(paths):
    mk(paths, u(1))
    lock = lock_file(paths, None)                                                  # empty file: no owner recorded
    s = snap(paths, locks=locks_line(lock))
    assert s["uploader"] == {"lock_holder": "alive", "owner": None} and entry(s, u(1))["stage"] == "uploading"


def test_c45_nobody_holds_and_the_last_row_is_refused_is_lease_refused(paths):
    mk(paths, u(1))
    put_results(paths, [row(u(1), result="refused", code="stale-base")])
    window(paths, nxt=NOW + 30, wnb=NOW + 35)                                      # (3) comes before (4)
    assert stage_of(paths)["stage"] == "lease-refused"


def test_c45_nobody_holds_and_the_write_window_is_open_is_retry_wait_with_that_time(paths):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30.2, wnb=NOW + 35.2)
    e = stage_of(paths)
    assert e["stage"] == "retry-wait" and e["next_retry_at"] == backoff.utc_stamp(NOW + 35.2)
    assert e["next_retry_at"] == "2027-01-15T08:00:36Z"                            # rounded up, as every printed window is
    others = [x for x in snap(paths)["entries"] if x["stage"] != "retry-wait"]
    assert others == []


def test_c45_a_window_that_has_ended_or_is_not_valid_is_not_retry_wait(paths):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    assert stage_of(paths, now=NOW + 35)["stage"] == "staged"                      # the write timer is over
    assert snap(paths, now=NOW + 35)["rate_limit"] is not None                     # but the record is still there to show (C-76)
    window(paths, nxt=NOW + 30, wnb=NOW + 35, scope="deadbeef")                    # another OAuth client's record
    assert stage_of(paths)["stage"] == "staged"
    (paths.state / backoff.STATE_FILE).write_text("{ nope")
    assert stage_of(paths)["stage"] == "staged"
    window(paths, nxt=NOW + 10**7, wnb=NOW + 10**7 + 5)                             # from the far future
    assert stage_of(paths)["stage"] == "staged"


def test_c45_nobody_holds_and_nothing_else_applies_is_staged(paths):
    mk(paths, u(1))
    e = stage_of(paths)
    assert e["stage"] == "staged" and e["next_retry_at"] is None
    assert not (paths.state / "upload.lock").exists()                              # no lock file at all is also "nobody"


def test_c45_when_the_lock_cannot_be_probed_no_entry_is_uploading_or_staged(paths):
    mk(paths, u(1))
    mk(paths, f".done-{u(2)}")
    lock_file(paths, ME)
    for locks in (None, "this is not a lock table\nat all\n"):
        s = snap(paths, locks=locks)
        assert s["uploader"] == {"lock_holder": "unknown", "owner": None} and s["sources"]["lock_probe"] == "unavailable"
        assert {e["stage"] for e in s["entries"]} == {"unknown"}
    put_results(paths, [row(u(1), result="refused", code="lost")])
    assert snap(paths, locks=None)["entries"][0]["stage"] == "lease-refused"        # results do not need the lock


def test_c45_an_open_window_is_not_retry_wait_when_the_lock_cannot_be_probed(paths):
    mk(paths, u(1))
    lock_file(paths, ME)                                                                  # there is a lock file, /proc/locks says nothing
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    s = snap(paths, locks=None)
    assert s["rate_limit"] is not None and entry(s, u(1))["stage"] == "unknown"          # a window says nothing about the lock


def test_c45_a_set_aside_or_partial_form_is_unknown_unless_something_more_specific_applies(paths):
    mk(paths, f".done-{u(2)}")
    mk(paths, f".old-{u(3)}")
    mk(paths, f".tmp-{u(3)}")
    s = snap(paths)
    assert {e["id"]: (e["form"], e["stage"]) for e in s["entries"]} == {
        f"agora:{u(2)}": ("set-aside", "unknown"), f"agora:{u(3)}": ("partial", "unknown")}
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    assert {e["stage"] for e in snap(paths)["entries"]} == {"retry-wait"}


def test_c45_every_stage_the_table_can_give_is_one_of_the_declared_ones(paths):
    assert outbox_status.STAGES == ("staged", "uploading", "retry-wait", "lease-refused", "owner-mismatch", "unknown")
    assert outbox_status.KINDS == ("deadline", "rate-limited", "offline", "lease-conflict", "lease-unverified", "other")


# ---- C-46: --json ---------------------------------------------------------------------------------

def full_state(paths) -> None:
    mk(paths, u(2), mtime=NOW - 120)
    mk(paths, u(1), mtime=NOW - 3600)
    put_results(paths, [row(u(1), owner="擁有者-é", result="refused", code="occupied", ts="2027-01-15T07:55:00Z")])
    put_errors(paths, {u(2): {"kind": "deadline", "at": NOW - 100}})
    window(paths, nxt=NOW + 30, wnb=NOW + 35)


def test_c46_the_object_has_the_documented_keys_in_the_documented_order_and_types(paths):
    full_state(paths)
    s = json.loads(outbox_status.render_json(snap(paths)))
    assert list(s) == ["v", "snapshot_at", "uploader", "rate_limit", "config", "sources", "entries", "stale"]
    assert s["v"] == 1 and re.fullmatch(STAMP, s["snapshot_at"]) and s["snapshot_at"] == "2027-01-15T08:00:00Z"
    assert list(s["uploader"]) == ["lock_holder", "owner"] and s["uploader"]["lock_holder"] in ("alive", "none", "unknown")
    assert list(s["rate_limit"]) == ["next_retry_at", "write_not_before", "consecutive", "scope"]
    assert s["rate_limit"] == {"next_retry_at": "2027-01-15T08:00:30Z", "write_not_before": "2027-01-15T08:00:35Z",
                               "consecutive": 3, "scope": "default"}
    assert list(s["config"]) == ["remote_deadline_seconds", "writeback_sync_deadline_seconds", "backoff_max_seconds"]
    assert s["config"] == {"remote_deadline_seconds": 60, "writeback_sync_deadline_seconds": 15, "backoff_max_seconds": 300}
    assert list(s["sources"]) == ["outbox", "publish_results", "rate_state", "outbox_errors", "lock_probe"]
    assert s["sources"] == {"outbox": "ok", "publish_results": "ok", "rate_state": "ok", "outbox_errors": "ok", "lock_probe": "ok"}
    assert [e["id"] for e in s["entries"]] == [f"agora:{u(1)}", f"agora:{u(2)}"]
    for e in s["entries"]:
        assert list(e) == ["id", "form", "stage", "owner", "last_error", "last_attempt_at", "staged_at", "next_retry_at"]
        assert e["form"] in ("outbox", "set-aside", "partial") and e["stage"] in outbox_status.STAGES
        assert e["last_error"] is None or (list(e["last_error"]) == ["kind", "at"] and e["last_error"]["kind"] in outbox_status.KINDS)
        for key in ("last_attempt_at", "staged_at", "next_retry_at"):
            assert e[key] is None or re.fullmatch(STAMP, e[key])
    assert entry(s, u(1))["last_error"] == {"kind": "lease-conflict", "at": "2027-01-15T07:55:00Z"}
    assert entry(s, u(2))["last_error"] == {"kind": "deadline", "at": "2027-01-15T07:58:20Z"}


def test_c46_a_past_moment_is_floored_and_the_snapshot_and_a_window_are_rounded_up(paths):
    mk(paths, u(1), mtime=NOW - 100 + 0.9)
    put_results(paths, [row(u(1))])
    window(paths, nxt=NOW + 30.2, wnb=NOW + 35.2)
    s = snap(paths, now=NOW + 0.7)
    assert s["snapshot_at"] == "2027-01-15T08:00:01Z" and entry(s, u(1))["staged_at"] == "2027-01-15T07:58:20Z"   # C-76: utc_stamp(now)
    assert s["rate_limit"] == {"next_retry_at": "2027-01-15T08:00:31Z", "write_not_before": "2027-01-15T08:00:36Z",
                               "consecutive": 3, "scope": "default"}
    assert entry(s, u(1))["next_retry_at"] == "2027-01-15T08:00:36Z"


def test_c46_no_rate_limit_is_null_and_every_field_is_present_even_when_null(paths):
    mk(paths, u(1))
    s = json.loads(outbox_status.render_json(snap(paths)))
    assert s["rate_limit"] is None
    assert entry(s, u(1)) == {"id": f"agora:{u(1)}", "form": "outbox", "stage": "staged", "owner": None, "last_error": None,
                              "last_attempt_at": None, "staged_at": entry(s, u(1))["staged_at"], "next_retry_at": None}


def test_c46_the_text_is_utf8_one_line_with_one_newline_and_the_same_input_gives_the_same_bytes(paths, capsys):
    full_state(paths)
    a, b = outbox_status.render_json(snap(paths)), outbox_status.render_json(snap(paths))
    assert a == b and a.endswith("}\n") and not a.endswith("\n\n") and a.count("\n") == 1
    text = outbox_status.render_text(snap(paths))                                      # the text form: lines, then one newline
    assert text == outbox_status.render_text(snap(paths)) and text.endswith("\n") and not text.endswith("\n\n")
    assert text.count("\n") == len(text.splitlines()) and outbox_status.render_text(snap(paths)).count("\n") >= 3
    assert "擁有者-é" in a and "\\u" not in a                                         # UTF-8 as it is, not \\u escapes
    outs = [run_cli(capsys, "outbox", "status", "--json") for _ in range(2)]
    assert outs[0][1] == outs[1][1] and outs[0][0] == 0                               # pinned AGORA_NOW: even snapshot_at is the same
    assert outs[0][1].encode("utf-8").decode("utf-8") == outs[0][1] and json.loads(outs[0][1])["v"] == 1


def test_c46_stdout_is_only_the_object_and_the_version_is_declared_in_one_place(capsys, paths):
    mk(paths, u(1))
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    assert code == 0 and json.loads(out) and out.count("\n") == 1 and "agora-outbox-status" not in out
    assert outbox_status.JSON_VERSION == json.loads(out)["v"] == 1


# ---- C-47: the text form and the machine line ---------------------------------------------------

LINE = re.compile(r"^agora:\d{26} stage=(staged|uploading|retry-wait|lease-refused|owner-mismatch|unknown) "
                  r"kind=(\S+) last_attempt=(\S+) next_retry=(\S+) owner=(\S+)$")


def test_c47_every_line_has_its_fixed_shape_and_the_keys_can_be_recovered_by_splitting(paths, capsys):
    full_state(paths)
    code, out, err = run_cli(capsys, "outbox", "status")
    lines = out.splitlines()
    assert code == 0 and re.fullmatch(r"outbox: 2 筆（快照 " + STAMP + r"，可能已過期）", lines[0])
    assert re.fullmatch(r"上傳器：(alive|none|unknown)( owner=\S+)?", lines[1]) and lines[1] == "上傳器：none"
    assert re.fullmatch(r"限流：下次 " + STAMP + r" 連續 \d+ 次", lines[2])
    assert len(lines) == 5 and all(LINE.match(l) for l in lines[3:])
    first = dict(p.split("=", 1) for p in lines[3].split()[1:])
    assert first == {"stage": "lease-refused", "kind": "lease-conflict", "last_attempt": "2027-01-15T07:55:00Z",
                     "next_retry": "-", "owner": "擁有者-é"}                          # (3) comes before (4): the window does not show
    assert lines[3].split()[0] == f"agora:{u(1)}"
    second = dict(p.split("=", 1) for p in lines[4].split()[1:])
    assert second == {"stage": "retry-wait", "kind": "deadline", "last_attempt": "-", "next_retry": "2027-01-15T08:00:35Z",
                      "owner": "-"}


def test_c47_the_stderr_is_exactly_one_machine_line_in_both_modes(paths, capsys):
    mk(paths, u(1))
    mk(paths, u(2))
    for argv in (("outbox", "status"), ("outbox", "status", "--json")):
        code, out, err = run_cli(capsys, *argv)
        assert code == 0 and err.count("\n") == 1 and MACHINE.match(err.strip()), err
        assert err.strip() == "agora-outbox-status 2 entries snapshot_at=2027-01-15T08:00:00Z"


def test_c47_between_the_two_timers_the_limit_line_shows_the_write_timer_not_the_read_timer(paths, capsys, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW - 2.5 + 0.0, wnb=NOW + 2.5)                                # read timer over, write timer 2.5 s away
    code, out, err = run_cli(capsys, "outbox", "status")
    limit = next(l for l in out.splitlines() if l.startswith("限流："))
    assert limit == f"限流：下次 {backoff.utc_stamp(NOW + 2.5)} 連續 3 次"
    assert backoff.utc_stamp(NOW + 2.5) != backoff.utc_stamp(NOW - 2.5)
    assert f"next_retry={backoff.utc_stamp(NOW + 2.5)}" in out                       # the entry says the same moment
    j = json.loads(run_cli(capsys, "outbox", "status", "--json")[1])
    assert j["rate_limit"]["next_retry_at"] == backoff.utc_stamp(NOW - 2.5) and j["rate_limit"]["write_not_before"] == backoff.utc_stamp(NOW + 2.5)


def test_c47_a_value_with_a_space_cannot_split_a_line_and_an_empty_owner_is_a_dash(paths):
    mk(paths, u(1))
    put_results(paths, [row(u(1), owner="two words")])
    text = outbox_status.render_text(snap(paths))
    assert LINE.match(text.splitlines()[-1]) and "owner=two_words" in text
    put_results(paths, [row(u(1), owner="")])
    assert outbox_status.render_text(snap(paths)).splitlines()[-1].endswith("owner=-")


def test_c47_no_limit_line_without_a_valid_window_and_zero_entries_still_print_the_header(paths, capsys):
    code, out, err = run_cli(capsys, "outbox", "status")
    assert code == 0 and out.splitlines()[0].startswith("outbox: 0 筆（快照 ") and len(out.splitlines()) == 2
    assert not any(l.startswith("限流") for l in out.splitlines()) and err.strip().startswith("agora-outbox-status 0 entries")


# ---- C-48: the lock probe -------------------------------------------------------------------------

def test_c48_the_three_readings_of_proc_locks_and_a_missing_lock_file(paths):
    lock = lock_file(paths, ME)
    other = locks_line(lock, bump=1)
    assert outbox_status._probe_lock(paths, lambda: locks_line(lock)) == ("alive", "ok")
    assert outbox_status._probe_lock(paths, lambda: other + NO_LOCKS) == ("none", "ok")
    assert outbox_status._probe_lock(paths, lambda: "") == ("none", "ok")                 # a table with no locks at all
    assert outbox_status._probe_lock(paths, lambda: "garbage\nnonsense 1 2\n") == ("unknown", "unavailable")
    assert outbox_status._probe_lock(paths, lambda: None) == ("unknown", "unavailable")
    lock.unlink()
    assert outbox_status._probe_lock(paths, lambda: pytest.fail("not read when there is no lock file")) == ("none", "ok")


def test_c48_only_a_flock_holder_of_this_exact_inode_counts(paths):
    lock = lock_file(paths, ME)
    probe = lambda text: outbox_status._probe_lock(paths, lambda: text)[0]
    assert probe(locks_line(lock, kind="POSIX")) == "none"                                # another kind of lock
    assert probe(locks_line(lock, waiter=True)) == "none"                                 # a waiter is not the holder
    assert probe(locks_line(lock, bump=1)) == "none"                                       # another inode
    st = os.stat(lock)
    wrong_dev = f"7: FLOCK  ADVISORY  WRITE 1 {os.major(st.st_dev) ^ 0x7f:02x}:{os.minor(st.st_dev):02x}:{st.st_ino} 0 EOF\n"
    assert probe(wrong_dev) == "none"                                                      # another device
    assert probe("junk\n" + locks_line(lock)) == "alive"                                   # one unreadable line does not hide it


def test_c48_a_reader_that_raises_is_unknown_and_the_owner_is_only_read_when_alive(paths):
    mk(paths, u(1))
    lock = lock_file(paths, "the-owner")

    def broken():
        raise OSError("no /proc")
    assert outbox_status._probe_lock(paths, broken) == ("unknown", "unavailable")
    assert snap(paths, locks=NO_LOCKS)["uploader"] == {"lock_holder": "none", "owner": None}          # file has an owner, nobody holds
    assert snap(paths, locks=locks_line(lock))["uploader"] == {"lock_holder": "alive", "owner": "the-owner"}


def test_c48_a_real_flock_in_another_process_is_seen_and_its_lock_file_is_left_alone(paths, holder):
    mk(paths, u(1))
    h = holder("the-real-owner")
    lock = paths.state / "upload.lock"
    before = (lock.read_bytes(), lock.stat().st_mtime_ns, lock.stat().st_ino)
    s = outbox_status.snapshot(paths, wall=lambda: NOW)                                    # the real /proc/locks
    if s["uploader"]["lock_holder"] != "alive":
        pytest.xfail(f"this environment does not show another process's flock in {outbox_status.PROC_LOCKS}: {s['uploader']}")
    assert s["uploader"]["owner"] == "the-real-owner" and entry(s, u(1))["stage"] == "owner-mismatch"
    assert (lock.read_bytes(), lock.stat().st_mtime_ns, lock.stat().st_ino) == before
    h.stop()
    assert outbox_status.snapshot(paths, wall=lambda: NOW)["uploader"]["lock_holder"] == "none"      # it let go: nobody holds


def test_c48_the_reader_of_proc_locks_returns_text_or_none():
    text = outbox_status.read_proc_locks()
    assert text is None or isinstance(text, str)


# ---- C-49: outbox-errors.json, written by the upload path -----------------------------------------

def two_waiting(paths) -> tuple[str, str]:
    a, _ = _stage(paths, data_of(1, tag=1), title="甲")
    b, _ = _stage(paths, data_of(1, tag=2), title="乙")
    return a, b


def errors_file(paths) -> dict:
    return json.loads((paths.state / outbox_errors.FILE).read_text(encoding="utf-8"))


def upload(paths, **kw) -> object:
    try:
        return store.upload_batch(store.Drive(paths, **kw), paths)
    except store.StoreError as e:
        return e


@pytest.mark.parametrize("needle, message, kind", [
    ("copy", "dial tcp: lookup www.googleapis.com: no such host", "offline"),
    ("copy", LIMIT, "rate-limited"),
    ("copy", "injected failure", "other"),
    ("lsjson", "injected failure", "other")])
def test_c49_a_failed_round_records_the_kind_for_every_id_still_waiting(paths, env, monkeypatch, needle, message, kind):
    a, b = two_waiting(paths)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", needle)
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", message)
    upload(paths)
    assert (paths.outbox / a).is_dir() and (paths.outbox / b).is_dir()
    assert errors_file(paths) == {"v": 1, "entries": {a: {"kind": kind, "at": int(NOW)}, b: {"kind": kind, "at": int(NOW)}}}
    assert (paths.state / outbox_errors.FILE).stat().st_mode & 0o777 == 0o600
    s = snap(paths)
    assert entry(s, a)["last_error"] == {"kind": kind, "at": "2027-01-15T08:00:00Z"}            # what `outbox status` then says


def test_c49_a_round_out_of_its_inline_budget_records_deadline(paths, env):
    a, b = two_waiting(paths)
    clock = [0.0]
    out = deadline.Deadline(1, clock=lambda: clock[0])
    clock[0] = 5.0
    assert isinstance(upload(paths, deadline=out), store.DeadlineExceeded)
    assert errors_file(paths)["entries"] == {a: {"kind": "deadline", "at": int(NOW)}, b: {"kind": "deadline", "at": int(NOW)}}


def test_c49_a_round_that_sends_everything_leaves_no_id_in_the_file(paths, env, monkeypatch):
    a, b = two_waiting(paths)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    upload(paths)
    assert set(errors_file(paths)["entries"]) == {a, b}
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    assert upload(paths) == []
    assert errors_file(paths) == {"v": 1, "entries": {}}                                          # the file only holds who is still waiting
    assert snap(paths)["entries"] == []


def test_c49_a_clean_round_with_nothing_to_say_creates_no_file_and_a_failed_one_does_not_touch_other_files(paths, env, monkeypatch):
    a, _ = _stage(paths, data_of(1))
    assert upload(paths) == [] and not (paths.state / outbox_errors.FILE).exists()
    keep = {n: (paths.state / n).read_bytes() for n in ("publish-results.jsonl",)}
    _stage(paths, data_of(1, tag=3))
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    upload(paths)
    assert (paths.state / "publish-results.jsonl").read_bytes().startswith(keep["publish-results.jsonl"])


def test_c49_publish_results_gets_no_new_field_and_no_lease_refusal_is_an_upload_error(paths, env, monkeypatch):
    a, _ = _stage(paths, data_of(1))
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    upload(paths)
    rows = [json.loads(l) for l in (paths.state / "publish-results.jsonl").read_text().splitlines()]
    assert rows and all(set(r) == {"v", "ts", "batch", "id", "result", "code", "g", "owner", "mode"} for r in rows)
    rec = publish_results.ResultRecorder(paths, background=False)                                   # a lease refusal on its own
    (paths.state / outbox_errors.FILE).unlink()
    rec.begin([a])
    publish.REFUSED[a] = "occupied"
    rec.flush()
    assert not (paths.state / outbox_errors.FILE).exists()
    assert json.loads((paths.state / "publish-results.jsonl").read_text().splitlines()[-1])["result"] == "refused"


def test_c49_the_recorder_keeps_an_old_record_when_the_batch_registers_nothing_and_drops_who_left(paths):
    for n in (1, 2, 3, 4):
        mk(paths, u(n))
    put_errors(paths, {u(1): {"kind": "offline", "at": 5}, u(2): {"kind": "other", "at": 6}, u(3): {"kind": "deadline", "at": 7},
                       u(9): {"kind": "other", "at": 8}})                              # u(9) is not in the outbox any more
    rec = publish_results.ResultRecorder(paths, background=True)
    rec.begin([u(1), u(2), u(3), u(4)])
    rec.sent(u(2))                                                                      # confirmed on Drive
    rec.quarantined(u(3))
    rec.flush()                                                                         # no failure registered
    assert errors_file(paths)["entries"] == {u(1): {"kind": "offline", "at": 5}}        # kept as it was; the others are gone


def test_c49_a_failure_overwrites_the_old_kind_of_the_ids_of_that_batch_only(paths):
    mk(paths, u(1))
    mk(paths, u(2))
    put_errors(paths, {u(1): {"kind": "offline", "at": 5}, u(2): {"kind": "offline", "at": 5}})
    rec = publish_results.ResultRecorder(paths, background=False)
    rec.begin([u(1)])
    rec.failed(store.RateLimited(backoff.Hold(next_retry_at=NOW + 9, retry_after=9, consecutive=1, scope="default")))
    rec.flush()
    assert errors_file(paths)["entries"] == {u(1): {"kind": "rate-limited", "at": int(NOW)}, u(2): {"kind": "offline", "at": 5}}


def test_c49_not_found_is_other_and_anything_that_is_not_a_store_error_is_ignored(paths):
    mk(paths, u(1))
    rec = publish_results.ResultRecorder(paths, background=False)
    rec.begin([u(1)])
    rec.failed(None)
    rec.failed("a string")
    rec.failed(OSError("not ours"))
    rec.flush()
    assert not (paths.state / outbox_errors.FILE).exists()
    rec = publish_results.ResultRecorder(paths, background=False)
    rec.begin([u(1)])
    rec.failed(store.StoreError("rclone lsjson 失敗：directory not found", returncode=3))
    rec.flush()
    assert errors_file(paths)["entries"][u(1)]["kind"] == "other"


def test_c49_a_file_that_cannot_be_written_warns_once_and_changes_nothing_else(paths, env, monkeypatch, capsys):
    a, b = two_waiting(paths)
    (paths.state / outbox_errors.FILE).mkdir()                                          # os.replace cannot put a file there
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    first = upload(paths)
    second = upload(paths)
    err = capsys.readouterr().err
    assert sorted(first) == sorted(second) == sorted([a, b]) and (paths.outbox / a).is_dir() and (paths.outbox / b).is_dir()
    assert len([l for l in err.splitlines() if l.startswith("[agora] outbox 錯誤種類寫不進")]) == 1      # said once per process
    assert len((paths.state / "publish-results.jsonl").read_text().splitlines()) == 4    # the #729 lines are still written
    assert list(paths.state.glob(outbox_errors.FILE + ".*")) == []                       # no temp file is left behind


def test_c49_the_file_is_read_back_the_way_it_was_written(paths):
    entries = {u(1): {"kind": "rate-limited", "at": 12}, u(2): {"kind": "other", "at": 13.5}}
    outbox_errors.write(paths.state, entries)
    assert outbox_errors.read(paths.state) == ("ok", entries)
    assert (paths.state / outbox_errors.FILE).stat().st_mode & 0o777 == 0o600
    assert outbox_errors.KINDS == ("deadline", "rate-limited", "offline", "other")


# ---- C-50: exit codes -----------------------------------------------------------------------------

def test_c50_any_snapshot_is_exit_0_including_missing_broken_and_unknown(paths, capsys, monkeypatch):
    for setup in (lambda: None,
                  lambda: (mk(paths, u(1)), (paths.state / "upload.lock").write_text("x")),
                  lambda: ((paths.state / backoff.STATE_FILE).write_text("{"), (paths.state / outbox_errors.FILE).write_text("{"),
                           (paths.state / publish_results.RESULTS_FILE).write_text("garbage\n\xff\n")),
                  lambda: monkeypatch.setattr(outbox_status, "read_proc_locks", lambda: None)):
        setup()
        for argv in (("outbox", "status"), ("outbox", "status", "--json")):
            code, out, err = run_cli(capsys, *argv)
            assert code == 0 and out and len(err.splitlines()) == 1, err


def test_c50_an_internal_error_is_exit_2_with_an_agora_line_and_nothing_on_stdout(paths, capsys, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(outbox_status, "snapshot", broken)
    for argv in (("outbox", "status"), ("outbox", "status", "--json")):
        code, out, err = run_cli(capsys, *argv)
        assert code == 2 and out == "" and err.startswith("[agora]") and "RuntimeError" in err and "agora-outbox-status" not in err
    monkeypatch.undo()
    monkeypatch.setattr(outbox_status, "render_json", broken)                             # a failure while rendering is the same
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    assert code == 2 and out == ""


def test_c50_it_never_answers_11_to_14_whatever_the_remote_state_is(paths, capsys, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "0.000001")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "")
    seen = set()
    for argv in (("outbox", "status"), ("outbox", "status", "--json"), ("outbox", "bogus")):
        seen.add(run_cli(capsys, *argv)[0])
    assert seen == {0, 1} and not seen & {11, 12, 13, 14}


# ---- C-51: capabilities ---------------------------------------------------------------------------

def test_c51_capabilities_declare_the_command_the_json_version_and_the_errors_file(capsys):
    caps = fingerprint.capabilities_payload()
    assert caps["cli"]["outbox_status_command"] is True
    assert caps["capabilities"]["outbox_status_json_version"] == 1 == outbox_status.JSON_VERSION
    assert caps["capabilities"]["outbox_errors_file"] == "outbox-errors.json" == outbox_errors.FILE
    assert caps["capabilities"]["version"] > 17
    assert cli.main(["capabilities", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["cli"]["outbox_status_command"] is True and printed["capabilities"]["version"] > 17
    assert printed["capabilities"]["outbox_errors_file"] == "outbox-errors.json"


# ---- C-76: `Backoff.view`, the pure read of the record -------------------------------------------

def boom_scope():
    raise AssertionError("the scope must not be read")


def boom_wall() -> float:
    raise AssertionError("the clock must not be read")


def view_bo(state, *, scope="default", wall=lambda: NOW, config=None):
    return backoff.Backoff(state, scope, config or backoff.BackoffConfig(base=5.0, cap=300.0), wall=wall, rng=lambda: 0.0)


def test_c76_a_missing_file_or_directory_is_missing_and_a_broken_one_is_invalid_and_neither_reads_clock_or_scope(tmp_path):
    state = tmp_path / "state"
    bo = backoff.Backoff(state, boom_scope, backoff.BackoffConfig(base=5.0, cap=300.0), wall=boom_wall)
    assert bo.view() == backoff.Lookup("missing", None)                                  # no state directory at all
    state.mkdir()
    assert bo.view(NOW) == backoff.Lookup("missing", None)                               # a state directory without the file
    good = {"v": 1, "scope": "default", "next_retry_at": NOW + 30, "consecutive": 1, "last_at": NOW, "last_hint_seconds": None}
    broken = {"empty": b"", "not json": b"{ nope", "not utf-8": b"\xff\xfe", "version 2": b'{"v": 2}',
              "a list": b"[]", "missing field": json.dumps({k: v for k, v in good.items() if k != "consecutive"}).encode(),
              "bool v": json.dumps({**good, "v": True}).encode(), "bad count": json.dumps({**good, "consecutive": 0}).encode(),
              "bad cap": json.dumps({**good, "cap": -1}).encode(),
              "write timer out of range": json.dumps({**good, "write_not_before": good["next_retry_at"] - 1}).encode(),
              "too big": b" " * (backoff.STATE_MAX_BYTES + 1)}
    for what, raw in broken.items():
        (state / backoff.STATE_FILE).write_bytes(raw)
        assert bo.view(NOW) == backoff.Lookup("invalid", None), what
        assert backoff.read_state(state) is None, what
    (state / backoff.STATE_FILE).unlink()
    (state / backoff.STATE_FILE).mkdir()                                                  # the path is a directory
    assert bo.view(NOW) == backoff.Lookup("invalid", None)


def test_c76_the_record_a_client_honours_is_ok_and_the_one_it_does_not_is_invalid(tmp_path):
    state = tmp_path / "state"
    view_bo(state).failed(started_at=NOW, hint_seconds=None, kind="write")                # base 5, rng 0: read NOW+5, write NOW+10
    got = view_bo(state).view(NOW)
    assert got.source == "ok" and got.record == backoff.read_state(state)
    assert (got.record.next_retry_at, got.record.writes_at) == (NOW + 5, NOW + 10)
    assert view_bo(state, scope="someone-else").view(NOW) == backoff.Lookup("invalid", None)     # another OAuth client's
    assert view_bo(state).view(NOW - 10**7) == backoff.Lookup("invalid", None)           # from the future: `next_retry_at` too far ahead
    rec = json.loads((state / backoff.STATE_FILE).read_text())
    (state / backoff.STATE_FILE).write_text(json.dumps({**rec, "last_at": NOW + 10_000}))   # a clock we cannot trust
    assert view_bo(state).view(NOW) == backoff.Lookup("invalid", None)
    assert backoff.Lookup("ok", got.record).record is not None and backoff.Lookup("missing").record is None


def test_c76_it_does_not_look_at_expiry_and_agrees_with_check_at_every_moment(tmp_path):
    state = tmp_path / "state"
    view_bo(state).failed(started_at=NOW, hint_seconds=None, kind="write")                # read timer NOW+5, write timer NOW+10
    for t in (NOW + 1, NOW + 5, NOW + 7, NOW + 10 - 0.001, NOW + 10, NOW + 100):
        bo = view_bo(state, wall=lambda t=t: t)
        got = bo.view()
        assert got.source == "ok" and got.record is not None, t                           # over or not, it is shown
        for kind, timer in (("read", got.record.next_retry_at), ("write", got.record.writes_at)):
            hold = bo.check(kind)
            assert (hold is not None) == (t < timer), (kind, t)
            if hold is not None:
                assert (hold.next_retry_at, hold.write_not_before) == (got.record.next_retry_at, got.record.writes_at)


def test_c76_a_c0_record_has_one_timer_and_the_clock_is_read_once_or_not_at_all(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / backoff.STATE_FILE).write_text(json.dumps({"v": 1, "scope": "default", "next_retry_at": NOW + 30, "consecutive": 2,
                                                         "last_at": NOW, "last_hint_seconds": None}))
    record = view_bo(state).view(NOW).record
    assert record.writes_at == record.next_retry_at and record.at("read") == record.at("write") == NOW + 30
    seen = []
    bo = view_bo(state, wall=lambda: seen.append(1) or NOW)
    bo.view()
    assert len(seen) == 1
    bo.view(NOW)
    assert len(seen) == 1                                                                 # given a time, it reads none


def test_c76_the_state_file_stays_exactly_as_it_was_and_no_lock_or_setting_is_touched(tmp_path, monkeypatch):
    state = tmp_path / "state"
    view_bo(state).failed(started_at=NOW, hint_seconds=None, kind="write")
    def no_config():
        raise AssertionError("the settings must not be read")
    bo = backoff.Backoff(state, "default", no_config, wall=lambda: NOW)
    before = tree_of(state)
    with hands_off(monkeypatch):
        assert bo.view().source == "ok"
        assert bo.view(NOW + 1000).source == "ok"
    assert tree_of(state) == before                                                       # including the lock file `failed` left


def test_c76_state_view_at_is_the_same_rule_as_hold_at(tmp_path):
    state = tmp_path / "state"
    record = view_bo(state).failed(started_at=NOW, hint_seconds=None, kind="write")
    view = view_bo(state).view(NOW).record
    for kind in ("read", "write"):
        assert view.at(kind) == record.at(kind)


# ---- C-47 (the window is over), C-45 (4), C-44 (4): one reading of the clock ----------------------

WINDOW_OVER = re.compile(r"^限流：窗已過（" + STAMP + r"，連續 \d+ 次），下次呼叫即可重試$")


def limit_line(out: str) -> str:
    return next(l for l in out.splitlines() if l.startswith("限流："))


def test_c47_at_and_after_the_write_timer_the_line_says_the_window_is_over_with_the_time_as_it_was(paths, capsys, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    until = backoff.utc_stamp(NOW + 35)
    for t in (NOW + 35, NOW + 36, NOW + 3600):                                             # exactly at it, just after, long after
        monkeypatch.setenv("AGORA_NOW", str(t))
        code, out, err = run_cli(capsys, "outbox", "status")
        assert code == 0 and WINDOW_OVER.match(limit_line(out)), out
        assert limit_line(out) == f"限流：窗已過（{until}，連續 3 次），下次呼叫即可重試"
        assert "stage=staged" in out and "retry-wait" not in out                           # nothing is waiting for the window now
        j = json.loads(run_cli(capsys, "outbox", "status", "--json")[1])
        assert j["rate_limit"] == {"next_retry_at": backoff.utc_stamp(NOW + 30), "write_not_before": until,
                                   "consecutive": 3, "scope": "default"}            # same shape as inside the window
        assert j["sources"]["rate_state"] == "ok"


def test_c47_one_second_before_the_write_timer_it_is_still_the_next_line_and_retry_wait(paths, capsys, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    monkeypatch.setenv("AGORA_NOW", str(NOW + 34))
    code, out, err = run_cli(capsys, "outbox", "status")
    assert limit_line(out) == f"限流：下次 {backoff.utc_stamp(NOW + 35)} 連續 3 次" and "stage=retry-wait" in out


def test_c47_a_fraction_of_a_second_past_the_timer_is_over_and_the_time_is_not_later_than_the_snapshot(paths, capsys, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35.4)
    monkeypatch.setenv("AGORA_NOW", str(NOW + 35.5))                                       # both stamps are :36 after rounding up
    code, out, err = run_cli(capsys, "outbox", "status")
    assert WINDOW_OVER.match(limit_line(out)), out
    until = re.search(STAMP, limit_line(out)).group(0)
    snapshot_at = json.loads(run_cli(capsys, "outbox", "status", "--json")[1])["snapshot_at"]
    assert until <= snapshot_at and snapshot_at == backoff.utc_stamp(NOW + 35.5)
    monkeypatch.setenv("AGORA_NOW", str(NOW + 35.3))                                       # just before: still waiting, stamps equal
    code, out, err = run_cli(capsys, "outbox", "status")
    assert limit_line(out).startswith("限流：下次 ")
    assert re.search(STAMP, limit_line(out)).group(0) == json.loads(run_cli(capsys, "outbox", "status", "--json")[1])["snapshot_at"]


def test_c76_the_clock_is_read_once_per_snapshot_and_the_record_is_read_once(paths, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    ticks, reads = [], []
    real = backoff._load
    monkeypatch.setattr(backoff, "_load", lambda state: reads.append(1) or real(state))
    s = outbox_status.snapshot(paths, wall=lambda: ticks.append(1) or NOW + 35 - 0.001, proc_locks=lambda: NO_LOCKS)
    assert len(ticks) == 1 and len(reads) == 1
    assert s.window_over is False and entry(s, u(1))["stage"] == "retry-wait"


def test_c76_command_level_sources_for_a_missing_broken_foreign_and_good_record(paths, capsys):
    mk(paths, u(1))
    seen = {}
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    seen["none"] = json.loads(out)
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / backoff.STATE_FILE).write_text('{"v": 2}')
    seen["v2"] = json.loads(run_cli(capsys, "outbox", "status", "--json")[1])
    window(paths, scope="not-this-client")
    seen["foreign"] = json.loads(run_cli(capsys, "outbox", "status", "--json")[1])
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    seen["good"] = json.loads(run_cli(capsys, "outbox", "status", "--json")[1])
    assert [(k, v["sources"]["rate_state"], v["rate_limit"] is None) for k, v in seen.items()] == [
        ("none", "missing", True), ("v2", "invalid", True), ("foreign", "invalid", True), ("good", "ok", False)]


# ---- C-72: a `delete` that a refusal and a window both touch --------------------------------------

def stage_child(paths, parent: str) -> str:
    hdr = _header("child")
    hdr["agora"]["parents"] = [{"id": f"agora:{parent}", "title": "p"}]
    folder = store.stage(paths, hdr, "## user\nchild\n", b'{"v": 1}')
    store.remember(paths, folder)
    return folder.name




def test_c72_a_detached_delete_with_a_refused_id_in_a_window_is_exit_1_with_the_upload_marker_and_no_failure_line(
        world, env, monkeypatch, run):
    a, b = world(2, local=True)
    paths = store.Paths.from_env()
    stage_child(paths, a)
    started = _detached(monkeypatch)
    lasts_sync()
    rec = window(paths, nxt=NOW - 1.6, wnb=NOW + 3.4)
    code, out, err = run("delete", "session", f"agora:{a}", f"agora:{b}", "--yes")
    assert started == []                                                                    # a window: no uploader was started
    assert code == 1, err                                                                   # refused → EXIT_INPUT, not 2
    assert out.split() == [f"agora:{b}"] and f"agora:{a} 有子 Session" in err
    assert len(rate_lines(err)) == 1 and RATE_RE.match(rate_lines(err)[0]) and " upload next=" in rate_lines(err)[0]
    assert rate_lines(err)[0].split(" next=")[1].startswith(backoff.utc_stamp(rec["write_not_before"]))
    assert "背景上傳啟動失敗" not in err and store.queued_for_trash(paths) == {b}


def test_c72_an_inline_delete_with_a_refused_id_in_a_window_is_exit_3_with_the_marker_and_the_failure_line(
        world, env, monkeypatch, run):
    a, b = world(2, local=True)
    paths = store.Paths.from_env()
    stage_child(paths, a)
    lasts_sync()                                                                            # the `world` fixture is inline
    window(paths, nxt=NOW - 1.6, wnb=NOW + 3.4)
    code, out, err = run("delete", "session", f"agora:{a}", f"agora:{b}", "--yes")
    assert code == 3, err                                                                   # the 3 of "not sent" comes before the refusal's 1
    assert out.split() == [f"agora:{b}"] and f"agora:{a} 有子 Session" in err
    assert len(rate_lines(err)) == 1 and RATE_RE.match(rate_lines(err)[0])
    assert "背景上傳啟動失敗，移到 Drive 垃圾桶要等之後的指令" in err


def test_c72_a_detached_delete_without_a_refusal_in_a_window_is_still_exit_0_with_the_marker(world, env, monkeypatch, run):
    (b,) = world(1, local=True)
    paths = store.Paths.from_env()
    _detached(monkeypatch)
    lasts_sync()
    window(paths, nxt=NOW - 1.6, wnb=NOW + 3.4)
    code, out, err = run("delete", "session", f"agora:{b}", "--yes")
    assert code == 0 and len(rate_lines(err)) == 1 and "背景上傳啟動失敗" not in err


# ---- C-52 and D-a/D-b/D-c: one source of truth for the window, and a scan that holds --------------

def test_d_a_a_record_of_another_oauth_client_does_not_block_and_the_readers_own_client_does(paths):
    mk(paths, u(1))
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "rclone.conf").write_text("[gdrive]\nclient_id = abc\n")
    mine = backoff.scope_key(paths.config / "rclone.conf")
    assert mine != "default"
    window(paths, nxt=NOW + 30, wnb=NOW + 35, scope="default")
    s = snap(paths)
    assert s["rate_limit"] is None and entry(s, u(1))["stage"] == "staged" and s["sources"]["rate_state"] == "invalid"
    window(paths, nxt=NOW + 30, wnb=NOW + 35, scope=mine)
    s = snap(paths)
    assert s["rate_limit"]["scope"] == mine and entry(s, u(1))["stage"] == "retry-wait"


def test_c52_the_window_comes_only_from_backoff_view(paths, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    assert snap(paths)["rate_limit"] is not None
    for lookup, source in ((backoff.Lookup("missing"), "missing"), (backoff.Lookup("invalid"), "invalid")):
        monkeypatch.setattr(backoff.Backoff, "view", lambda self, now=None, lookup=lookup: lookup)
        s = snap(paths)
        assert s["rate_limit"] is None and s["sources"]["rate_state"] == source and entry(s, u(1))["stage"] == "staged"
    record = backoff.StateView(scope="default", next_retry_at=NOW + 40, consecutive=7, last_at=NOW - 1, last_hint_seconds=None,
                               cap=300.0, write_not_before=NOW + 46)
    monkeypatch.setattr(backoff.Backoff, "view", lambda self, now=None: backoff.Lookup("ok", record))
    s = snap(paths)
    assert s["sources"]["rate_state"] == "ok"
    assert s["rate_limit"] == {"next_retry_at": backoff.utc_stamp(NOW + 40), "write_not_before": backoff.utc_stamp(NOW + 46),
                               "consecutive": 7, "scope": "default"}
    assert entry(s, u(1))["next_retry_at"] == backoff.utc_stamp(NOW + 46)


def test_c76_the_command_never_calls_check_rate_hold_or_read_state(paths, capsys, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    def boom(*a, **k):
        raise AssertionError("not through the gate or the plain reader")
    monkeypatch.setattr(backoff.Backoff, "check", boom)
    monkeypatch.setattr(store, "rate_hold", boom)
    monkeypatch.setattr(backoff, "read_state", boom)
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    assert code == 0 and json.loads(out)["rate_limit"]["consecutive"] == 3 and json.loads(out)["sources"]["rate_state"] == "ok"


def test_d_b_the_write_timer_is_the_one_in_the_record_not_a_new_sum_of_this_readers_base(paths, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 37)                                            # a writer whose base was 7
    monkeypatch.setenv("AGORA_BACKOFF_BASE_SECONDS", "1")
    assert snap(paths)["rate_limit"]["write_not_before"] == backoff.utc_stamp(NOW + 37)
    window(paths, nxt=NOW + 30)                                                           # a record without the field (C0): the same moment
    s = snap(paths)
    assert s["rate_limit"]["write_not_before"] == s["rate_limit"]["next_retry_at"] == backoff.utc_stamp(NOW + 30)


def test_d_a_a_retry_wait_entry_is_exactly_when_the_gate_would_hold_a_write(paths, monkeypatch):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35)
    for t in (NOW, NOW + 29, NOW + 30, NOW + 34, NOW + 34.5, NOW + 35, NOW + 90):
        monkeypatch.setenv("AGORA_NOW", str(t))
        hold = store.rate_hold(paths, "write")
        s = snap(paths, now=t)
        assert (entry(s, u(1))["stage"] == "retry-wait") == (hold is not None), t
        assert s["rate_limit"] is not None                                                 # shown in the window and after it


def test_d_c_a_bad_variable_is_null_in_config_and_never_a_warning_or_a_failure(paths, capsys, monkeypatch):
    mk(paths, u(1))
    monkeypatch.setenv("AGORA_BACKOFF_MAX_SECONDS", "banana")
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "-4")
    monkeypatch.setenv("AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS", "2.5")
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    assert code == 0 and len(err.splitlines()) == 1 and MACHINE.match(err.strip())           # no C-31 / C-38 line
    assert json.loads(out)["config"] == {"remote_deadline_seconds": None, "writeback_sync_deadline_seconds": 2.5,
                                         "backoff_max_seconds": None}
    monkeypatch.setenv("AGORA_BACKOFF_MAX_SECONDS", "120")
    monkeypatch.setenv("AGORA_BACKOFF_BASE_SECONDS", "zzz")                                  # a bad base does not hide a good cap
    assert snap(paths)["config"]["backoff_max_seconds"] == 120
    monkeypatch.setenv("AGORA_BACKOFF_BASE_SECONDS", "200")                                    # base above the cap: the pair is not legal
    assert snap(paths)["config"]["backoff_max_seconds"] is None
    assert backoff._warned == set()


def scan_outbox_status(source: str) -> list[str]:
    """C-52: what `outbox_status` may and may not do with the back-off record and files; returns the violations."""
    allowed_agora = {"background", "backoff", "deadline", "lease", "outbox_errors", "publish_results", "store", "exit_codes", "pending_observations"}
    allowed_std = {"__future__", "calendar", "datetime", "json", "math", "os", "re", "sys", "time", "pathlib", "typing", "agora"}
    allowed_store = {"outbox_folders", "outbox_since", "Paths", "now", "backoff_for"}
    bad: list[str] = []
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if (a.asname and (a.name, a.asname) != ("datetime", "dt")) or a.name.split(".")[0] not in allowed_std:
                    bad.append(f"import {a.name} as {a.asname}")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level or mod.split(".")[0] not in allowed_std:
                bad.append(f"from {mod} import ...")
            for a in node.names:
                if a.asname:
                    bad.append(f"rename import {a.name} as {a.asname}")
                if mod == "agora" and a.name not in allowed_agora:
                    bad.append(f"agora module {a.name}")
                if mod.startswith("agora.") and mod not in ("agora.exit_codes", "agora.errors"):
                    bad.append(f"from {mod} import {a.name}")
                if mod == "json" and a.name != "dumps":
                    bad.append(f"from json import {a.name}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and ("rate-state" in node.value or "rate_state.json" in node.value):
            bad.append(f"the file name literal {node.value!r}")
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "json" and node.attr != "dumps":
                bad.append(f"json.{node.attr}")
            if isinstance(node.value, ast.Name) and node.value.id == "pending_observations" and node.attr != "snapshot":
                bad.append(f"pending_observations.{node.attr}")
            if isinstance(node.value, ast.Name) and node.value.id == "store" and node.attr not in allowed_store:
                bad.append(f"store.{node.attr}")
            if node.attr in ("load", "loads", "JSONDecoder", "read_text", "read_bytes", "write_text", "write_bytes"):
                bad.append(f".{node.attr}")
            if node.attr in ("STATE_FILE", "read_state", "_load", "rate_hold", "check"):          # C-52, C-76: only `Backoff.view`
                bad.append(f".{node.attr}")
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in ("open", "eval", "exec", "__import__", "getattr", "compile"):
                if not (fn.id == "open" and len(node.args) >= 2 and ast.unparse(node.args[0]) == "PROC_LOCKS"):
                    bad.append(f"{fn.id}(...)")
            if isinstance(fn, ast.Attribute) and fn.attr in ("import_module", "__import__"):
                bad.append(fn.attr)
    return bad


def test_c52_the_source_never_names_or_parses_the_state_file_and_the_scan_catches_the_usual_dodges():
    assert scan_outbox_status((SRC / "outbox_status.py").read_text(encoding="utf-8")) == []
    dodges = {
        "literal": "x = 'rate-state.json'",
        "renamed import": "from agora.backoff import STATE_FILE as S",
        "module alias": "import json as j\nj.loads('{}')",
        "from json import": "from json import loads\nloads('{}')",
        "open the file": "from pathlib import Path\nopen(Path('x') / 'y').read()",
        "read_text parse": "import json\njson.loads(p.read_text())",
        "getattr smuggling": "import os\ngetattr(os, 'rename')",
        "another module": "from agora import migrate",
        "pending write": "from agora import pending_observations\npending_observations.failure(p, ident, kind)",
        "store.Drive": "from agora import store\nstore.Drive",
        "importlib": "import importlib\nimportlib.import_module('agora.backoff')",
        "JSONDecoder": "import json\njson.JSONDecoder()",
        "STATE_FILE": "from agora import backoff\nbackoff.STATE_FILE",
        "read_state": "from agora import backoff\nbackoff.read_state(d)",
        "the gate": "from agora import store\nstore.rate_hold(p)",
        "check": "from agora import backoff\nb.check('write')",
    }
    for what, source in dodges.items():
        assert scan_outbox_status(source), what


def test_c52_every_way_to_reach_utc_stamp_outside_backoff_is_on_the_allow_list():
    """D-h's scan (`test_hold_until_744.raw_timer_scan`) over every source file, and what `outbox_status` formats."""
    seen_here = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "backoff.py":
            continue
        bad, seen = raw_timer_scan(path.read_text(encoding="utf-8"), path.name)
        assert bad == [], bad
        if path.name == "outbox_status.py":
            seen_here = seen
    assert sorted(seen_here) == sorted(["backoff.utc_stamp(now)", "backoff.utc_stamp(record.writes_at)",
                                        "backoff.utc_stamp(record.at('read'))", "backoff.utc_stamp(record.writes_at)"])


# ---- a value of the right type that is out of range is broken, not an internal error (C-44 (3), C-50) ----------

def both_modes(capsys) -> tuple[dict, str]:
    """Run the command in both forms: each is exit 0 with a line on stderr; returns the `--json` object and the text."""
    code, text, err = run_cli(capsys, "outbox", "status")
    assert code == 0 and text and err.startswith("agora-outbox-status "), (code, err)
    code, out, err = run_cli(capsys, "outbox", "status", "--json")
    assert code == 0 and err.startswith("agora-outbox-status "), (code, err)
    return json.loads(out), text


@pytest.mark.parametrize("at", [1e300, -1e13, -1, outbox_errors.MAX_AT + 1])
def test_c44_an_outbox_errors_time_that_cannot_be_a_date_is_invalid_and_the_command_still_answers(paths, capsys, at):
    mk(paths, u(1))
    put_errors(paths, {u(1): {"kind": "other", "at": at}})
    assert outbox_errors.read(paths.state) == ("invalid", {})
    s, text = both_modes(capsys)
    assert s["sources"]["outbox_errors"] == "invalid" and entry(s, u(1))["last_error"] is None
    assert f"agora:{u(1)} stage=staged kind=-" in text


def test_c44_the_first_and_the_last_time_that_can_be_printed_are_still_taken(paths):
    mk(paths, u(1))
    mk(paths, u(2))
    put_errors(paths, {u(1): {"kind": "other", "at": 0}, u(2): {"kind": "offline", "at": outbox_errors.MAX_AT}})
    s = snap(paths)
    assert s["sources"]["outbox_errors"] == "ok"
    assert entry(s, u(1))["last_error"] == {"kind": "other", "at": "1970-01-01T00:00:00Z"}
    assert entry(s, u(2))["last_error"] == {"kind": "offline", "at": "9999-12-31T23:59:59Z"}


@pytest.mark.parametrize("ts", ["2026-02-30T00:00:00Z", "2027-13-01T00:00:00Z", "2027-01-15T24:00:00Z", "0000-01-01T00:00:00Z",
                                "2026-12-17T08:00:60Z", "2026-12-17T08:00:61Z"])
def test_c44_a_row_time_that_is_no_date_is_no_time_and_the_command_still_answers(paths, capsys, ts):
    mk(paths, u(1))
    put_errors(paths, {u(1): {"kind": "other", "at": NOW - 5}})
    put_results(paths, [row(u(1), ts=ts)])
    s, _ = both_modes(capsys)
    e = entry(s, u(1))
    assert e["last_attempt_at"] is None and e["last_error"] == {"kind": "other", "at": "2027-01-15T07:59:55Z"}
    put_results(paths, [row(u(1), ts=ts, result="refused", code="occupied")])         # a refusal at no time says nothing
    s, _ = both_modes(capsys)
    assert entry(s, u(1))["last_error"] == {"kind": "other", "at": "2027-01-15T07:59:55Z"}
    assert entry(s, u(1))["last_attempt_at"] is None


def test_c44_a_directory_time_that_cannot_be_printed_is_null_and_the_command_still_answers(paths, capsys, monkeypatch):
    class Folder:                                                                   # a file system keeps no such time; a stat could still say it
        name = u(1)

        def stat(self):
            return type("St", (), {"st_mtime": 1e300})()
    monkeypatch.setattr(store, "outbox_folders", lambda p: {u(1): Folder()})
    s, _ = both_modes(capsys)
    assert entry(s, u(1))["staged_at"] is None and entry(s, u(1))["id"] == f"agora:{u(1)}"


def test_c44_the_helpers_give_none_not_an_error_for_a_moment_that_does_not_exist():
    assert outbox_status._epoch("2026-02-30T00:00:00Z") is None and outbox_status._epoch("2027-01-15T08:00:00Z") == NOW
    assert outbox_status._epoch("2026-12-17T08:00:60Z") is None and outbox_status._epoch("2026-12-17T08:00:61Z") is None
    assert outbox_status._past(1e300) is None and outbox_status._past(-1e13) is None and outbox_status._past(NOW) == "2027-01-15T08:00:00Z"
    assert not outbox_status._is_stamp("2026-02-30T00:00:00Z") and outbox_status._is_stamp("2027-01-15T08:00:00Z")


# ---- C-49: a lease refusal is not an upload error ------------------------------------------------------------------

def test_c49_a_lease_refused_id_is_not_written_into_the_file_when_the_same_batch_failed(paths, monkeypatch):
    mk(paths, u(1))
    mk(paths, u(2))
    monkeypatch.setitem(publish.REFUSED, u(1), "occupied")
    rec = publish_results.ResultRecorder(paths, background=False)
    rec.begin([u(1), u(2)])
    rec.failed(store.RateLimited(backoff.Hold(next_retry_at=NOW + 9, retry_after=9, consecutive=1, scope="default")))
    rec.flush()
    assert errors_file(paths)["entries"] == {u(2): {"kind": "rate-limited", "at": int(NOW)}}
    last = {json.loads(l)["id"]: json.loads(l) for l in (paths.state / "publish-results.jsonl").read_text().splitlines()}
    assert last[f"agora:{u(1)}"]["result"] == "refused" and last[f"agora:{u(2)}"]["result"] == "waiting"


# ---- C-47: the text is one decision (`window_over`) and one newline --------------------------------------------------

def test_c47_the_window_line_follows_the_snapshots_own_window_over_and_nothing_else(paths):
    mk(paths, u(1))
    window(paths, nxt=NOW + 30, wnb=NOW + 35.4)
    s = snap(paths, now=NOW + 35.3)                                                 # both stamps are :36, the window is still open
    assert s.window_over is False and "限流：下次 " in outbox_status.render_text(s)
    s.window_over = True
    assert "限流：窗已過（" in outbox_status.render_text(s)
    s = snap(paths, now=NOW + 35.5)
    assert s.window_over is True and "限流：窗已過（" in outbox_status.render_text(s)


def test_c47_the_readme_says_both_limit_lines_and_what_a_set_aside_entry_is():
    assert "限流：窗已過（<時刻>，連續 <n> 次），下次呼叫即可重試" in README and "限流：下次 <時刻> 連續 <n> 次" in README
    assert "沒人持鎖且是一般 outbox 資料夾＝`staged`" in README and "沒人持鎖又沒有更具體的判定時是 `unknown`" in README
    assert "改名、刪除或改型別要升 `v`" in README



def test_c49_pins_current_behaviour_a_swallowed_folder_id_failure_is_not_recorded_and_last_error_stays_null(paths, env, monkeypatch):
    """釘現況（不是契約；#850 §4(f)、設計補記 4「不擴大登記點」）：`_prepare_updates` 的 `except StoreError`
    吞掉 `folder_ids()` 的失敗，只 `say(...)`，這一筆更新留在 outbox，但沒有登記到 `outbox-errors.json`，
    所以 `outbox status` 的 `last_error` 是 null。若日後要擴大登記點，這條會轉紅，應連同設計一起改。"""
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: this pins the folder-ID read (fallback, C-7)
    a, _ = _stage(paths, data_of(1, tag=1), title="甲")
    assert upload(paths) == []
    _stage(paths, data_of(2, tag=1), title="甲", ulid=a, update=True, kind="continue")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--dirs-only")                                         # only `folder_ids()` fails
    assert upload(paths) == [a]                                                                    # the update stays in the outbox
    assert not (paths.state / outbox_errors.FILE).exists()
    e = entry(snap(paths), a)
    assert e["stage"] == "staged" and e["last_error"] is None
