#!/usr/bin/env python3
"""Cold-cache `agora search session --strict --json` cost on a FAKE Drive (MAS#737).

NOT a pytest test: run by hand from the worktree root::

    uv run python tests/perf/measure_cold_sync_737.py --i-know-this-is-fake-drive \
        --sizes 20 --delays 0 --reps 1 --kill-n 20          # development check
    uv run python tests/perf/measure_cold_sync_737.py --i-know-this-is-fake-drive \
        --out /path/outside/repo/cold-sync.json              # the full run: N=50,200,400

Only the fake Drive is ever used: ``AGORA_RCLONE`` is a wrapper around
``tests/fakes/fake_rclone.py``, and every directory (HOME, config, cache, state, codex home,
TMPDIR) is a fresh temporary one. The script asserts that in THIS process (``Paths.from_env()``)
before anything is measured, and refuses to run without ``--i-know-this-is-fake-drive``.
Real Drive latency and quota are NOT measured - the fake has no network.

Part 1, the size/delay grid: for each N and each per-call delay (``FAKE_RCLONE_DELAY_MATCH=gdrive:``
with ``FAKE_RCLONE_DELAY_SECONDS``), ``--reps`` cold runs (cache and state wiped) of
``search session --strict --json`` in a child process. The rclone wrapper stamps every call, so a run
splits into: ``list`` (``lsjson``), ``bulk`` (``copy --include``, the batch download), ``files``
(``copy --files-from`` / ``copyto``, per-file downloads) and ``local`` (= wall - all rclone time:
python start-up, header validation, index writes). p50 and max per cell, plus a least-squares line
of wall against N for each delay.

Part 2, "killed, then run again" on ``--kill-n`` sessions (no delay):

* ``deadline-bulk``     ``AGORA_REMOTE_DEADLINE_SECONDS=<small>``, the bulk download call is slowed past it:
                        the run should end with exit 11; the rerun is plain.
* ``deadline-partial``  same deadline, the bulk download copies half of the files and then hangs: exit 11,
                        and the half that arrived should be indexed (#744 C-6).
* ``sigterm-nodeadline`` deadline set to its maximum (86400 s, the nearest to "none": the CLI always
                        has one), the bulk download copies half and hangs; this script sends SIGTERM to
                        the one pid it started, then reruns.
After each kill it records exit code, index rows, mirror and staging files, whether ``last-sync`` exists;
after the rerun, the same plus how many files the rerun's rclone really transferred (``copies.log``).

Stop losses: ``--max-seconds`` (default 7200) in total, ``--run-timeout`` (default 300) per child; any
child over its timeout is killed (only the pid this script started) and the run stops and prints what it has.
Leftover fake-rclone processes are found from the wrapper's own pid record and killed one by one by pid,
after checking /proc/<pid>/cmdline names the fake rclone; no name-based kill is used.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FAKE_RCLONE = REPO / "tests" / "fakes" / "fake_rclone.py"
sys.path.insert(0, str(REPO / "src"))

ISOLATION_VARS = ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                  "CLAUDE_CONFIG_DIR", "OPENCODE_CONFIG_CONTENT", "CODEX_HOME")
#: Knobs of the fake that this script sets itself per run; anything inherited is dropped.
FAKE_KNOBS_PREFIX = "FAKE_RCLONE_"
DEADLINE_ENV = "AGORA_REMOTE_DEADLINE_SECONDS"
NO_DEADLINE_S = 86400            # deadline.MAX_SECONDS: the CLI always has a deadline; this is "none in practice"
CMD = [sys.executable, "-c", "import sys; from agora.cli import main; sys.exit(main(sys.argv[1:]))",
       "search", "session", "--strict", "--json"]


class Refused(Exception):
    pass


class Stopped(Exception):
    pass


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="cold strict-sync cost on a fake Drive (MAS#737)")
    ap.add_argument("--i-know-this-is-fake-drive", action="store_true", dest="fake_ok",
                    help="required: this script only ever talks to tests/fakes/fake_rclone.py")
    ap.add_argument("--sizes", default="50,200,400", help="comma-separated session counts")
    ap.add_argument("--delays", default="0,0.05,0.2", help="comma-separated per-rclone-call delays (s)")
    ap.add_argument("--reps", type=int, default=3, help="cold runs per (N, delay) cell")
    ap.add_argument("--kill-n", type=int, default=200, help="sessions for the killed-then-rerun part (0: skip)")
    ap.add_argument("--deadline", type=float, default=3.0, help="small AGORA_REMOTE_DEADLINE_SECONDS for part 2")
    ap.add_argument("--max-seconds", type=float, default=7200.0, help="stop loss for the whole script")
    ap.add_argument("--run-timeout", type=float, default=300.0, help="stop loss for one child run")
    ap.add_argument("--work-dir", default=None, help="parent for the temporary root (default: system temp)")
    ap.add_argument("--out", default=None, help="write the JSON here as well (outside the repo)")
    args = ap.parse_args(argv)
    try:
        args.size_list = [int(x) for x in args.sizes.split(",") if x]
        args.delay_list = [float(x) for x in args.delays.split(",") if x]
    except ValueError:
        ap.error("--sizes / --delays: numbers separated by commas")
    if not args.size_list or any(n < 1 for n in args.size_list):
        ap.error("--sizes: positive integers")
    if not args.delay_list or any(d < 0 or not math.isfinite(d) for d in args.delay_list):
        ap.error("--delays: finite numbers >= 0")
    if (args.reps < 1 or args.kill_n < 0 or any(not math.isfinite(x) or x <= 0
            for x in (args.deadline, args.max_seconds, args.run_timeout))):
        ap.error("--reps >= 1, --kill-n >= 0, and positive --deadline/--max-seconds/--run-timeout")
    if args.kill_n and args.kill_n < 4:
        ap.error("--kill-n: 0 (skip) or at least 4 (half of it must be downloaded before the hang)")
    return args


# ---------------------------------------------------------------------------
# Isolation
# ---------------------------------------------------------------------------

def make_env(root: Path) -> None:
    """Point every directory at `root` and drop inherited knobs. Call before importing agora's paths."""
    for var in list(os.environ):
        if var in ISOLATION_VARS or var.startswith(FAKE_KNOBS_PREFIX):
            os.environ.pop(var)
    home = root / "home"
    home.mkdir(parents=True, exist_ok=True)
    tmp = root / "tmp"
    tmp.mkdir(exist_ok=True)
    os.environ.update({
        "HOME": str(home), "AGORA_CONFIG": str(root / "config"),
        "AGORA_CACHE_DIR": str(root / "local" / "cache"), "AGORA_STATE_DIR": str(root / "local" / "state"),
        "AGORA_CODEX_HOME": str(root / "codex-home"), "TMPDIR": str(tmp),
        "AGORA_UPLOAD": "inline", "AGORA_FOLDER_NAME": "agora-test",
        "AGORA_RAW_CHUNK": "1024",
    })
    (root / "config").mkdir(exist_ok=True)


def assert_isolated(root: Path) -> None:
    """Refuse to go on unless config/cache/state/HOME/TMPDIR all resolve under `root` (same process)."""
    from agora.store import Paths
    p = Paths.from_env()
    base = root.resolve()
    for name, d in (("config", p.config), ("cache", p.cache), ("state", p.state)):
        assert d.resolve().is_relative_to(base), f"NOT ISOLATED: {name}={d} not under {base}"
    for var in ("HOME", "TMPDIR", "AGORA_CODEX_HOME"):
        assert Path(os.environ[var]).resolve().is_relative_to(base), f"NOT ISOLATED: {var}"
    leaked = [v for v in ISOLATION_VARS if v in os.environ]
    assert not leaked, f"NOT ISOLATED: still set {', '.join(leaked)}"
    rclone = Path(os.environ.get("AGORA_RCLONE", ""))
    assert rclone.is_file() and rclone.resolve().is_relative_to(base), "NOT ISOLATED: AGORA_RCLONE is not our wrapper"
    assert str(FAKE_RCLONE) in rclone.read_text(), "NOT ISOLATED: AGORA_RCLONE does not run the fake rclone"
    print(f"[probe] isolation OK: config={p.config} cache={p.cache} state={p.state} "
          f"HOME={os.environ['HOME']} TMPDIR={os.environ['TMPDIR']} (all under {base})", flush=True)


# ---------------------------------------------------------------------------
# The fake Drive world
# ---------------------------------------------------------------------------

class World:
    """One fake Drive (`remote`) filled by "another machine", and the stamping rclone wrapper for it."""

    def __init__(self, root: Path, n: int) -> None:
        self.n = n
        self.dir = root / f"world-{n}"
        self.remote = self.dir / "remote"
        self.timing = self.dir / "timing.log"
        self.wrapper = self.dir / "rclone"

    def build(self, clock: Clock, timeout: float, *, sessions: int | None = None) -> None:
        with clock.limit(timeout):
            self._build(clock, sessions=sessions)

    def _build(self, clock: Clock, *, sessions: int | None = None) -> None:
        from agora import header as h, store
        self.remote.mkdir(parents=True, exist_ok=True)
        # The wrapper stamps start/end of every call; the fake runs in the background so its pid is on record.
        self.wrapper.write_text(
            "#!/bin/sh\n"
            "s=$(date +%s.%N)\n"
            f"{sys.executable} {FAKE_RCLONE} \"$@\" &\n"
            "pid=$!\n"
            f"echo \"S $pid $s $*\" >> {self.timing}\n"
            "wait $pid\nrc=$?\n"
            "e=$(date +%s.%N)\n"
            f"echo \"E $pid $e $rc\" >> {self.timing}\n"
            "exit $rc\n")
        self.wrapper.chmod(0o755)
        saved = {k: os.environ[k] for k in ("AGORA_CACHE_DIR", "AGORA_STATE_DIR")}
        os.environ["FAKE_REMOTE"] = str(self.remote)
        os.environ["AGORA_RCLONE"] = str(self.wrapper)
        try:
            os.environ["AGORA_CACHE_DIR"] = str(self.dir / "other" / "cache")
            os.environ["AGORA_STATE_DIR"] = str(self.dir / "other" / "state")
            paths = store.Paths.from_env()
            for i in range(sessions if sessions is not None else self.n):
                clock.check()
                ulid = h.new_ulid()
                hdr = {"type": "Session", "title": f"s{i}", "tags": [], "id": f"agora:{ulid}", "refs": [],
                       "case": None,
                       "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                                 "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                                 "source": {"agent": "opencode", "session_id": f"ses_{i}",
                                            "created_at": "2026-10-01T00:00:00Z"}}}
                raw = (b"%08d" % i) * 200
                folder = store.stage(paths, hdr, f"## user\nsession {i}\n", raw, update=False, kind="")
                store.remember(paths, folder)
            with contextlib.redirect_stderr(io.StringIO()):      # the uploader's "本輪送出" lists every ulid
                store.upload_batch(store.Drive(paths), paths)
        finally:
            os.environ.update(saved)
        for name in ("calls.log", "copies.log", "delay.count"):
            (self.dir / name).unlink(missing_ok=True)
        self.timing.unlink(missing_ok=True)
        got = sum(1 for _ in (self.remote / os.environ["AGORA_FOLDER_NAME"] / "sessions").iterdir())
        assert got == (sessions if sessions is not None else self.n), f"fake Drive has {got} sessions"

    def activate(self) -> None:
        os.environ["FAKE_REMOTE"] = str(self.remote)
        os.environ["AGORA_RCLONE"] = str(self.wrapper)

    def reset_logs(self) -> None:
        for name in ("calls.log", "copies.log", "delay.count"):
            (self.dir / name).unlink(missing_ok=True)
        self.timing.unlink(missing_ok=True)

    def calls(self) -> list[dict]:
        """One row per rclone call: {pid, start, end, rc, argv(str), kind, seconds}."""
        rows: dict[str, dict] = {}
        if self.timing.exists():
            for line in self.timing.read_text().splitlines():
                parts = line.split(" ", 3)
                if parts[0] == "S" and len(parts) == 4:
                    rows[parts[1]] = {"pid": parts[1], "start": float(parts[2]), "argv": parts[3],
                                      "end": None, "rc": None}
                elif parts[0] == "E" and len(parts) == 4 and parts[1] in rows:
                    rows[parts[1]].update(end=float(parts[2]), rc=int(parts[3]))
        out = []
        for r in rows.values():
            r["kind"] = classify(r["argv"])
            r["seconds"] = (r["end"] - r["start"]) if r["end"] is not None else None
            out.append(r)
        return sorted(out, key=lambda r: r["start"])

    def files_copied(self) -> int:
        log = self.dir / "copies.log"
        if not log.exists():
            return 0
        return sum(len(json.loads(line)["files"]) for line in log.read_text().splitlines() if line.strip())

    def leftover_pids(self) -> list[int]:
        """Fake-rclone pids the wrapper started that are still alive (proc cmdline must name the fake)."""
        out = []
        for r in self.calls():
            if r["end"] is None:
                pid = int(r["pid"])
                try:
                    cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                except OSError:
                    continue
                if str(FAKE_RCLONE) in cmd:
                    out.append(pid)
        return out


def classify(argv: str) -> str:
    words = argv.split()
    if "lsjson" in words:
        return "list"
    if "copy" in words and "--include" in words:
        return "bulk"
    if "copy" in words and "--files-from" in words and "gdrive:sessions" in words:
        return "bulk"       # #835: the names-only batch, copied from the whole sessions folder
    if "copy" in words or "copyto" in words:
        return "files"
    return "other"


def reap(world: World) -> list[int]:
    """Kill the fake-rclone processes this script's wrapper started and that are still alive, by pid."""
    killed = []
    for pid in world.leftover_pids():
        try:
            os.kill(pid, signal.SIGKILL)
            killed.append(pid)
        except OSError:
            pass
    return killed


# ---------------------------------------------------------------------------
# Running the child
# ---------------------------------------------------------------------------

def wipe_local() -> None:
    from agora.store import Paths
    p = Paths.from_env()
    for d in (p.cache, p.state):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)


def local_state() -> dict:
    from agora import store
    p = store.Paths.from_env()
    count = lambda d: sum(1 for x in d.rglob("*") if x.is_file()) if d.exists() else 0  # noqa: E731
    return {"index_rows": len(store.Index(p).known()), "mirror_files": count(p.mirror),
            "staging_files": count(p.staging), "last_sync": (p.state / "last-sync").exists()}


class Clock:
    def __init__(self, max_seconds: float) -> None:
        self.t0 = time.monotonic()
        self.max = max_seconds

    def check(self) -> None:
        if time.monotonic() - self.t0 >= self.max:
            raise Stopped(f"--max-seconds {self.max:g} used up")

    def remaining(self, deadline: float) -> float:
        self.check()
        left = min(self.t0 + self.max, deadline) - time.monotonic()
        if left <= 0:
            raise Stopped("--run-timeout used up")
        return left

    @contextlib.contextmanager
    def limit(self, timeout: float):
        # Interrupt synchronous staging/upload too, including a blocked subprocess call.
        deadline = time.monotonic() + timeout
        def expired(signum, frame):
            raise Stopped("--max-seconds or --run-timeout used up during build")
        remaining = self.remaining(deadline)
        previous = signal.signal(signal.SIGALRM, expired)
        old_timer = signal.setitimer(signal.ITIMER_REAL, remaining)
        try:
            yield
            self.remaining(deadline)
        finally:
            signal.setitimer(signal.ITIMER_REAL, *old_timer)
            signal.signal(signal.SIGALRM, previous)


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env.update(extra or {})
    return env


def run_child(world: World, args, clock: Clock, extra: dict[str, str] | None = None) -> dict:
    clock.check()
    world.reset_logs()
    t0 = time.monotonic()
    deadline = t0 + args.run_timeout
    proc = subprocess.Popen(CMD, env=child_env(extra), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, cwd=str(REPO), stdin=subprocess.DEVNULL)
    try:
        stdout, stderr = proc.communicate(timeout=clock.remaining(deadline))
        clock.remaining(deadline)
    except BaseException:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()
        raise
    result = subprocess.CompletedProcess(CMD, proc.returncode, stdout, stderr)
    return summarize(world, result, time.monotonic() - t0)


def summarize(world: World, proc: subprocess.CompletedProcess, wall: float) -> dict:
    calls = world.calls()
    sums = {k: round(sum(c["seconds"] or 0 for c in calls if c["kind"] == k), 4)
            for k in ("list", "bulk", "files", "other")}
    rclone = sum(sums.values())
    try:
        results = len(json.loads(proc.stdout))
    except (ValueError, TypeError):
        results = None
    return {"rc": proc.returncode, "wall": round(wall, 4), **{f"t_{k}": v for k, v in sums.items()},
            "local": round(max(0.0, wall - rclone), 4), "rclone_calls": len(calls),
            "files_copied": world.files_copied(), "results": results,
            "stderr_tail": proc.stderr.strip().splitlines()[-1:] if proc.returncode else []}


def run_cell(world: World, args, clock: Clock, delay: float) -> list[dict]:
    rows = []
    for _ in range(args.reps):
        wipe_local()
        extra = {"FAKE_RCLONE_DELAY_MATCH": "gdrive:", "FAKE_RCLONE_DELAY_SECONDS": str(delay)} if delay else {}
        row = run_child(world, args, clock, extra)
        row.update(local_state())
        rows.append(row)
    return rows


def pctl(values: list[float], q: float) -> float:
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def cell_stats(rows: list[dict]) -> dict:
    out = {"runs": len(rows), "rc": sorted({r["rc"] for r in rows}),
           "index_rows": sorted({r["index_rows"] for r in rows})}
    for key in ("wall", "t_list", "t_bulk", "t_files", "local"):
        vals = [r[key] for r in rows]
        out[key] = {"p50": round(pctl(vals, 0.5), 4), "max": round(max(vals), 4)}
    out["rclone_calls"] = sorted({r["rclone_calls"] for r in rows})
    return out


def fit_line(points: list[tuple[float, float]]) -> dict | None:
    """Least squares y = a + b x, with r2; None for fewer than two distinct x."""
    if len({x for x, _ in points}) < 2:
        return None
    n = len(points)
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    sxy = sum((x - mx) * (y - my) for x, y in points)
    syy = sum((y - my) ** 2 for _, y in points)
    b = sxy / sxx
    return {"intercept_s": round(my - b * mx, 4), "slope_ms_per_session": round(b * 1000, 3),
            "r2": round((sxy * sxy) / (sxx * syy), 5) if syy else 1.0}


# ---------------------------------------------------------------------------
# Part 2: killed, then run again
# ---------------------------------------------------------------------------

def rerun(world: World, args, clock: Clock) -> dict:
    row = run_child(world, args, clock, {DEADLINE_ENV: "300"})
    row.update(local_state())
    return row


def bulk_hang(n: int, half: int) -> tuple[str, dict[str, str]]:
    """The fake's switches for a download of n sessions that hangs after `half` files (#835 C-6).

    Up to BULK_FILES_FROM_MAX names go through one `--files-from` copy; more through the
    list-style `--include` copy. Returns (the argument to delay, the switches that hang it).
    """
    from agora import store
    if n <= store.BULK_FILES_FROM_MAX:
        return "--files-from", {"FAKE_RCLONE_FILES_FROM_PARTIAL": str(half),
                                "FAKE_RCLONE_FILES_FROM_PARTIAL_HANG": "1"}
    return "--include", {"FAKE_RCLONE_BULK_PARTIAL": str(half), "FAKE_RCLONE_BULK_PARTIAL_HANG": "1"}


def kill_scenarios(root: Path, args, clock: Clock, worlds: dict[int, World]) -> dict:
    n = args.kill_n
    world = worlds.setdefault(n, World(root, n))
    if not world.remote.exists():
        world.build(clock, args.run_timeout)
    world.activate()
    half = n // 2
    dl = str(args.deadline)
    scenarios: dict[str, dict] = {}
    needle, hang = bulk_hang(n, half)

    def killed_by_deadline(name: str, extra: dict[str, str]) -> None:
        wipe_local()
        first = run_child(world, args, clock, {DEADLINE_ENV: dl, **extra})
        first.update(local_state())
        leftovers = reap(world)
        second = rerun(world, args, clock)
        scenarios[name] = {"first": first, "rerun": second, "leftover_fake_rclone_killed": len(leftovers),
                           "rerun_from_scratch": second["files_copied"] >= n}

    killed_by_deadline("deadline-bulk", {"FAKE_RCLONE_DELAY_MATCH": needle,
                                         "FAKE_RCLONE_DELAY_SECONDS": str(args.deadline * 4)})
    killed_by_deadline("deadline-partial", hang)

    # SIGTERM, no (practical) deadline: the one pid this script started.
    wipe_local()
    world.reset_logs()
    from agora.store import Paths
    staging = Paths.from_env().staging
    proc = subprocess.Popen(CMD, env=child_env({DEADLINE_ENV: str(NO_DEADLINE_S), **hang}),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=str(REPO),
                            stdin=subprocess.DEVNULL)
    pid = proc.pid
    t0 = time.monotonic()
    reached = False
    deadline = t0 + args.run_timeout
    try:
        while time.monotonic() - t0 < 60.0:
            clock.remaining(deadline)
            if proc.poll() is not None:
                break
            if staging.exists() and sum(1 for x in staging.rglob("session.md")) >= half:
                reached = True
                break
            time.sleep(min(0.1, clock.remaining(deadline)))
        time.sleep(min(0.5, clock.remaining(deadline)))
        clock.remaining(deadline)
        if proc.poll() is None:
            os.kill(pid, signal.SIGTERM)
        try:
            proc.communicate(timeout=min(15, clock.remaining(deadline)))
            clock.remaining(deadline)
            term = "exited"
        except subprocess.TimeoutExpired:
            clock.remaining(deadline)
            os.kill(pid, signal.SIGKILL)
            proc.communicate(timeout=clock.remaining(deadline))
            clock.remaining(deadline)
            term = "ignored SIGTERM for 15 s, SIGKILL"
    except BaseException:
        if proc.poll() is None:
            os.kill(pid, signal.SIGKILL)
        proc.wait()
        raise
    first = {"rc": proc.returncode, "wall": round(time.monotonic() - t0, 4), "halfway_reached": reached,
             "term": term, **local_state()}
    leftovers = reap(world)
    second = rerun(world, args, clock)
    scenarios["sigterm-nodeadline"] = {"first": first, "rerun": second, "leftover_fake_rclone_killed": len(leftovers),
                                       "rerun_from_scratch": second["files_copied"] >= n}
    return {"n": n, "half": half, "deadline_s": args.deadline, "scenarios": scenarios}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def tsv(report: dict) -> str:
    lines = ["# grid\tN\tdelay_s\twall_p50\twall_max\tlist_p50\tbulk_p50\tfiles_p50\tlocal_p50\trclone_calls\tindex_rows\trc"]
    for c in report["grid"]:
        s = c["stats"]
        lines.append("\t".join(str(x) for x in (
            "cell", c["n"], c["delay_s"], s["wall"]["p50"], s["wall"]["max"], s["t_list"]["p50"],
            s["t_bulk"]["p50"], s["t_files"]["p50"], s["local"]["p50"], s["rclone_calls"], s["index_rows"], s["rc"])))
    for d, fit in report["linear_fit"].items():
        lines.append(f"fit\tdelay={d}\t{fit}")
    for name, sc in report.get("kill", {}).get("scenarios", {}).items():
        f, r = sc["first"], sc["rerun"]
        lines.append("\t".join(str(x) for x in (
            "kill", name, f"first_rc={f['rc']}", f"index={f['index_rows']}", f"staging={f['staging_files']}",
            f"last_sync={f['last_sync']}", f"rerun_rc={r['rc']}", f"rerun_wall={r['wall']}",
            f"rerun_files_copied={r['files_copied']}", f"rerun_index={r['index_rows']}",
            f"rerun_last_sync={r['last_sync']}", f"from_scratch={sc['rerun_from_scratch']}")))
    return "\n".join(lines)


def run(args, root: Path, clock: Clock | None = None) -> dict:
    clock = clock or Clock(args.max_seconds)
    report: dict = {"fake_drive": True, "real_drive_latency_and_quota": "NOT MEASURED",
                    "python": sys.version.split()[0], "args": {k: v for k, v in vars(args).items()
                                                               if k not in ("fake_ok",)},
                    "grid": [], "linear_fit": {}, "stopped": None}
    worlds: dict[int, World] = {}
    try:
        for n in args.size_list:
            clock.check()
            worlds[n] = World(root, n)
            worlds[n].build(clock, args.run_timeout)
        for delay in args.delay_list:
            for n in args.size_list:
                worlds[n].activate()
                rows = run_cell(worlds[n], args, clock, delay)
                report["grid"].append({"n": n, "delay_s": delay, "runs": rows, "stats": cell_stats(rows)})
        for delay in args.delay_list:
            pts = [(c["n"], c["stats"]["wall"]["p50"]) for c in report["grid"] if c["delay_s"] == delay]
            report["linear_fit"][str(delay)] = fit_line(pts)
        if args.kill_n:
            report["kill"] = kill_scenarios(root, args, clock, worlds)
        clock.check()
    except Stopped as e:
        report["stopped"] = str(e)
    except subprocess.TimeoutExpired as e:
        report["stopped"] = f"child exceeded remaining --max-seconds or --run-timeout: {e.cmd[-3:]}"
    finally:
        report["leftover_fake_rclone_killed"] = sum(len(reap(w)) for w in worlds.values())
    return report


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if not args.fake_ok:
        print("refused: this script only talks to the fake Drive; pass --i-know-this-is-fake-drive", file=sys.stderr)
        return 2
    clock = Clock(args.max_seconds)
    base = tempfile.mkdtemp(prefix="cold-sync-737-", dir=args.work_dir)
    root = Path(base).resolve()
    try:
        make_env(root)
        # The wrapper must exist (and be ours) before the assert looks at AGORA_RCLONE.
        probe = World(root, 0)
        probe.dir.mkdir(parents=True)
        probe.wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n")
        probe.wrapper.chmod(0o755)
        os.environ["FAKE_REMOTE"] = str(probe.dir / "remote")
        os.environ["AGORA_RCLONE"] = str(probe.wrapper)
        assert_isolated(root)
        report = run(args, root, clock)
        out = json.dumps(report, indent=2, ensure_ascii=False)
        print(out)
        print("\n" + tsv(report))
        if args.out:
            Path(args.out).write_text(out + "\n", encoding="utf-8")
        return 0 if report["stopped"] is None else 3
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
