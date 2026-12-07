"""aicomm backfill across real processes (#701 B2): the flock and the leftover claim.

D11 says the per-id lock is a fixed-inode file held across processes, and that a crash after
the claim but before the POST leaves a `claimed` record that the next run must report as
unknown and never post again. These are the two things an in-process test cannot show, so
this module starts real `python -m aicomm backfill` processes and a fake `angareion` that
blocks on a FIFO.

No sleep and no wall-clock assertion decides the outcome: the fake `angareion send` opens the
`started` FIFO (the test reads it, which is how it learns the first process is inside the
POST) and then opens the `release` FIFO (the test closes it, which is how it lets the POST
finish). A `wchan` check is only a readiness guard so the second process is known to be
waiting on the lock before the first is released; the hand-off itself is the FIFO.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
import os
import selectors
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from aicomm import direct
from _aicomm_fakes import SENDER, make_message
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)

RECIPIENT = "demo-pm-t1"
CHANNEL = "team-demo"
BODY = "跨行程補登 BACKFILL-BODY"
# 26-character Crockford ULIDs: the base plus one more character.
IDS = tuple("01ARZ3NDEKTSV4RRFFQ69G5FA" + char for char in "0123456789")
WAIT_DEADLINE = 20.0  # only a failure bound; the FIFO is what orders the processes
PROC_TIMEOUT = 30.0  # a POST that never gets its release must not hang the suite
# `wchan` is how the test knows the second process is blocked in `flock`, not merely slow.
HAS_WCHAN = Path("/proc/self/wchan").is_file()


# The fake `angareion`: it logs every call, and `send` blocks on two FIFOs so the test can
# hold the POST open while another process tries the same id.
_FAKE = r'''#!{python}
import json, os, sys
with open(os.environ["FAKE_ANG_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "pid": os.getpid()}}) + "\n")
cmd = sys.argv[1] if len(sys.argv) > 1 else ""
if cmd == "send":
    fd = os.open(os.environ["FAKE_ANG_SEND_STARTED"], os.O_WRONLY)
    try:
        os.write(fd, str(os.getpid()).encode())
    finally:
        os.close(fd)
    fd = os.open(os.environ["FAKE_ANG_SEND_RELEASE"], os.O_RDONLY)
    try:
        os.read(fd, 1)  # EOF once the test closes the write end
    finally:
        os.close(fd)
    out = os.environ.get("FAKE_ANG_SEND_OUT", "")
    if out:
        print(out)
    sys.exit(int(os.environ.get("FAKE_ANG_SEND_EXIT", "0")))
if cmd == "log":
    sys.stdout.write(os.environ.get("FAKE_ANG_LOG_OUT", ""))
    sys.exit(int(os.environ.get("FAKE_ANG_LOG_EXIT", "0")))
sys.exit(64)
'''

# Claims the record, then dies inside the POST without an answer: the claim is on disk, the
# lock is released by the OS, and nothing was sent.
_CRASH = '''
import os, sys
from pathlib import Path
from aicomm import backfill
def crash(argv):
    os._exit(9)
sys.exit(backfill.run(
    backfill.Options(outbox=Path(sys.argv[1]), ids=(sys.argv[2],)),
    ports=backfill.Ports(angareion=crash)))
'''


@pytest.fixture
def outbox(world, tmp_path, monkeypatch):  # noqa: F811
    path = tmp_path / "outbox"
    path.mkdir(mode=0o700)
    monkeypatch.setenv("AICOMM_DIRECT_OUTBOX", str(path))
    return path


def put(outbox: Path, message_id: str, status: str = "delivered") -> dict:
    """One outbox record in B1's format (the one `send --direct` writes)."""
    message = make_message(identity=SENDER, to=RECIPIENT, channel=CHANNEL, content=BODY,
                           message_id=message_id)
    record = direct._record(message, RECIPIENT, CHANNEL, status, "local", "")
    path = outbox / f"{message_id}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)
    return record


def stored(outbox: Path, message_id: str) -> dict:
    return json.loads((outbox / f"{message_id}.json").read_text(encoding="utf-8"))


def sends(world) -> list[dict]:
    return [call for call in world.calls() if call["argv"][:1] == ["send"]]


def _fifo(path: Path) -> Path:
    os.mkfifo(path, 0o600)
    return path


def _install_fake(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / "angareion"
    path.write_text(_FAKE.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _env(tmp_path: Path, started: Path, release: Path, message_id: str) -> dict:
    bin_dir = tmp_path / "bin-blocking"
    _install_fake(bin_dir)
    return {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_ANG_SEND_STARTED": str(started),
        "FAKE_ANG_SEND_RELEASE": str(release),
        "FAKE_ANG_SEND_OUT": message_id,
    }


def _spawn(env: dict, message_id: str, outbox: Path) -> subprocess.Popen:
    # Its own session: cleanup kills the whole group, including the fake `angareion` child
    # that a second (unexpected) POST would leave blocked on the `started` FIFO.
    return subprocess.Popen(
        [sys.executable, "-m", "aicomm", "backfill", "--id", message_id,
         "--outbox", str(outbox)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        start_new_session=True)


def _kill_group(process: subprocess.Popen) -> None:
    """Kill a process and anything it started (only the group we recorded)."""
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.communicate()


def _read_fifo(path: Path) -> str:
    """Wait (selectors) until a writer opens the FIFO, then read what it sent."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            if not selector.select(PROC_TIMEOUT):
                raise TimeoutError(f"nothing wrote to {path}")
        return os.read(fd, 4096).decode("utf-8", "replace")
    finally:
        os.close(fd)


def _release(path: Path) -> None:
    """Take both ends of the FIFO (never blocks) and close them: every reader sees EOF."""
    fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    os.close(fd)


def _waiting_on_flock(pid: int, deadline: float) -> bool:
    """True once the process is blocked in `flock`; False if it exited or the bound passed."""
    while time.monotonic() < deadline:
        try:
            wchan = Path(f"/proc/{pid}/wchan").read_text(encoding="utf-8").strip()
        except (FileNotFoundError, ProcessLookupError):
            return False
        if "lock" in wchan:
            return True
        os.sched_yield()
    return False


# ---------------------------------------------------------------- D11: one POST, two processes


@pytest.mark.skipif(not HAS_WCHAN, reason="needs /proc/<pid>/wchan to see the lock wait (Linux)")
def test_d11_two_processes_on_one_id_post_once_and_the_second_waits(world, outbox, tmp_path):
    message_id = IDS[0]
    put(outbox, message_id)
    started = _fifo(tmp_path / "started")
    release = _fifo(tmp_path / "release")
    env = _env(tmp_path, started, release, message_id)

    first = _spawn(env, message_id, outbox)
    try:
        # The first process has claimed the record and is inside the POST, holding the lock.
        assert _read_fifo(started).isdigit()
        second = _spawn(env, message_id, outbox)
        try:
            waited = _waiting_on_flock(second.pid, time.monotonic() + WAIT_DEADLINE)
            _release(release)
            out_first, err_first = first.communicate(timeout=PROC_TIMEOUT)
            out_second, err_second = second.communicate(timeout=PROC_TIMEOUT)
        finally:
            _kill_group(second)
    finally:
        _kill_group(first)

    assert waited, f"the second process never waited on the lock: {err_second}"
    assert first.returncode == 0, err_first
    assert out_first == message_id + "\n"
    assert second.returncode == 0, err_second
    assert out_second == message_id + "\n"
    assert "already" in err_second
    # Exactly one POST: the second process read the completion, it did not post again.
    assert len(sends(world)) == 1
    record = stored(outbox, message_id)
    assert record["status"] == "delivered"
    assert record["backfilled"]


# ---------------------------------------------------------------- D11: a crash after the claim


def test_d11_a_crash_after_the_claim_leaves_claimed_and_the_next_run_is_unknown(world, outbox, tmp_path):
    message_id = IDS[0]
    put(outbox, message_id)
    # The crash port never starts `angareion`, and the rerun only asks for `log`, so the two
    # FIFO paths are never opened; a `send` here would fail loudly instead of blocking.
    env = _env(tmp_path, tmp_path / "unused-started", tmp_path / "unused-release", message_id)

    crashed = subprocess.run(
        [sys.executable, "-c", _CRASH, str(outbox), message_id],
        capture_output=True, text=True, env=env, timeout=PROC_TIMEOUT)
    assert crashed.returncode == 9, crashed.stderr
    # The claim survived the crash; the POST never happened.
    record = stored(outbox, message_id)
    assert record["status"] == "claimed"
    assert "backfilled" not in record
    assert sends(world) == []

    # The next run finds the leftover claim: unknown, no POST, and it says not to resend.
    rerun = subprocess.run(
        [sys.executable, "-m", "aicomm", "backfill", "--id", message_id,
         "--outbox", str(outbox)],
        capture_output=True, text=True, env=env, timeout=PROC_TIMEOUT)
    assert rerun.returncode == 6, rerun.stderr
    assert rerun.stdout == ""
    assert "claimed" in rerun.stderr and "勿盲目重送" in rerun.stderr
    assert sends(world) == []
    assert stored(outbox, message_id)["status"] == "claimed"
