import _guard

# A gate controller for two-process lease tests (#695 §5).
#
# The fake rclone (`tests/fakes/fake_rclone.py`) waits at `FAKE_RCLONE_GATE` and
# writes a `.ready` file per call; this module turns those into a script a test can
# follow. Nothing here sleeps: a control loop scans the gate directory and lets the
# test pick which waiting call to release, in which order - that ordering is what
# makes LWW and check-delete deterministic instead of a race.

import json
import os
from pathlib import Path
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[2]
FAKE = Path(__file__).resolve().parents[1] / "fakes" / "fake_rclone.py"


def child_env(tmp: Path, *, identity: str, now: int, gate: Path | None = None,
              view: Path | None = None) -> dict:
    """The child's whole environment: isolation variables, no outer FAKE_* knobs.

    `AGORA_LEASE_SETTLE=0` replaces C-3's 30-second settle in these tests; the child
    inherits everything else the isolated test run set. `AGORA_NOW` is this
    client's own wall clock.
    """
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("FAKE_RCLONE_")
           and key not in ("AGORA_TEST_HOOK_DIR", "AGORA_NOW", "ANGAREION_IDENTITY")}
    env.update(
        AGORA_CONFIG=str(tmp / "config"),
        AGORA_CACHE_DIR=str(tmp / "cache"),
        AGORA_STATE_DIR=str(tmp / "state"),
        AGORA_RCLONE=str(tmp / "rclone"),
        FAKE_REMOTE=str(tmp / "remote"),
        AGORA_UPLOAD="inline",
        AGORA_NOW=str(now),
        ANGAREION_IDENTITY=identity,
        AGORA_LEASE_SETTLE="0",
    )
    if gate is not None:
        env["FAKE_RCLONE_GATE"] = str(getattr(gate, "path", gate))
    if view is not None:
        env["FAKE_RCLONE_VIEW"] = str(view)
    return env


def world(tmp: Path, *ulids: str) -> Path:
    """A shared remote with one folder per ULID, a wrapper, and a config with the root ID.

    The config's folder ID is the fake's top-level name (`root`), so no child has to
    spend a gated call on `folder_id()`'s first-time mkdir/lsjson.
    """
    for ulid in ulids:
        folder = tmp / "remote" / "root" / "sessions" / ulid
        folder.mkdir(parents=True)
        (folder / "session.md").write_text("session", encoding="utf-8")
    (tmp / "config").mkdir()
    (tmp / "config" / "config.json").write_text(
        json.dumps({"folders": {"agora": "root"}}), encoding="utf-8")
    wrapper = tmp / "rclone"
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    return tmp / "remote" / "root" / "sessions"


def spawn(env: dict, *args: str) -> subprocess.Popen:
    """One real child: `python -m agora.cli <args>`, with exactly `env`."""
    return subprocess.Popen([sys.executable, "-m", "agora.cli", *args], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def spawn_rclone(env: dict, *args: str) -> subprocess.Popen:
    """One raw fake-rclone child, with the fake root the tests' config names."""
    return subprocess.Popen(
        [sys.executable, str(FAKE), "--drive-root-folder-id", "root", *map(str, args)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def finish(proc: subprocess.Popen, timeout: float = 20) -> tuple[int, str, str]:
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        raise AssertionError(f"child did not finish: {err[-500:]}") from None
    return proc.returncode, out, err


def command(info: dict) -> str | None:
    """The rclone subcommand in a ready file's argv, after the global flags."""
    argv, i = info["argv"], 0
    while i < len(argv):
        if argv[i] in ("--config", "--drive-root-folder-id"):
            i += 2
        elif argv[i].startswith("--ask-password="):
            i += 1
        else:
            return argv[i]
    return None


def copyto(info: dict) -> tuple[str, str]:
    argv = info["argv"]
    i = argv.index("copyto")
    return argv[i + 1], argv[i + 2]


def is_upload(info: dict) -> bool:
    return copyto(info)[1].startswith("gdrive:")


class Gate:
    """The test side of FAKE_RCLONE_GATE: find a waiting call, release it in order."""

    def __init__(self, path: Path):
        self.path = path
        self.path.mkdir(parents=True, exist_ok=True)
        self.handled: set[str] = set()
        self.releases = 0

    def wait(self, *, pid: int | None = None, cmd: str | None = None,
             timeout: float = 20) -> tuple[Path, dict]:
        """The next unhandled ready file (optionally of one pid/subcommand)."""
        deadline = time.monotonic() + timeout
        while True:
            unreadable = []
            for ready in sorted(self.path.glob("*.ready")):
                if ready.name in self.handled:
                    continue
                text = ready.read_text(encoding="utf-8")
                try:
                    info = json.loads(text)
                except json.JSONDecodeError:       # not ready yet; scan again
                    unreadable.append(f"{ready.name} ({len(text)} chars)")
                    continue
                if pid is not None and pid not in (info["pid"], info.get("parent")):
                    continue
                if cmd is not None and command(info) != cmd:
                    continue
                return ready, info
            if time.monotonic() > deadline:
                seen = sorted(p.name for p in self.path.glob("*.ready"))
                raise AssertionError(f"no ready for pid={pid} cmd={cmd}; saw {seen}; "
                                     f"unreadable {unreadable}")
            os.sched_yield()

    def release(self, ready: Path, how: str = "go", timeout: float = 20) -> None:
        """Release one waiting call; `refresh` also updates that client's view first.

        A `refresh` returns only once that snapshot is taken, so a write released
        afterwards cannot show up in it.
        """
        assert how in ("go", "refresh")
        with ready.with_suffix(".fifo").open("w", encoding="utf-8") as stream:
            stream.write(how)
        self.handled.add(ready.name)
        self.releases += 1
        if how != "refresh":
            return
        done = ready.with_suffix(".refreshed")
        deadline = time.monotonic() + timeout
        while not done.exists():
            if time.monotonic() > deadline:
                raise AssertionError(f"no {done.name} after {timeout}s: the child did not "
                                     "finish refreshing its view")
            os.sched_yield()
