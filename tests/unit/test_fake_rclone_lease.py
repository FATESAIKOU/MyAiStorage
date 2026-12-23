import _guard

import json
from pathlib import Path
import subprocess
import sys

import pytest

import _lease_gate as g

FOLDER = "abc"

# Runs the real fake, but stops its ready-file write right after the open: the file exists,
# empty, until the test writes a line to the child's stdin (#794).
STALL_AT_READY = """
import pathlib, runpy, sys
def stalled(self, data, **kwargs):
    with self.open("w", **kwargs) as stream:
        if ".ready" in self.name:
            print("opened " + self.name, file=sys.stderr, flush=True)
            sys.stdin.readline()
        stream.write(data)
pathlib.Path.write_text = stalled
"""

# The view snapshot starts a second after the release, as on a loaded machine (#794).
LATE_SNAPSHOT = """
import runpy, shutil, sys, time
real = shutil.copytree
def late(*args, **kwargs):
    shutil.copytree = real          # only the top-level call, not its recursion
    time.sleep(1)
    return real(*args, **kwargs)
shutil.copytree = late
"""

# Stops an upload between staging its temp file and renaming it over lease.json.
STALL_AT_REPLACE = """
import os, runpy, sys
real = os.replace
def stalled(src, dst):
    if str(dst).endswith("lease.json"):
        print("staged", file=sys.stderr, flush=True)
        sys.stdin.readline()
    real(src, dst)
os.replace = stalled
"""

# Every file the snapshot picks up besides session.md is gone by the time it is copied.
VANISHING = """
import runpy, shutil, sys
real = shutil.copytree
def copy(src, dst):
    if not src.endswith("session.md"):
        raise FileNotFoundError(src)
    return shutil.copy2(src, dst)
def vanishing(*args, **kwargs):
    shutil.copytree = real
    return real(*args, copy_function=copy, **kwargs)
shutil.copytree = vanishing
"""

RUN_FAKE = """
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def setup(tmp_path):
    sessions = g.world(tmp_path, FOLDER)
    return sessions / FOLDER, g.Gate(tmp_path / "gate")


def env(tmp_path, name, *, identity="alice", now=1000, gate, view=None):
    return g.child_env(tmp_path, identity=identity, now=now, gate=gate,
                       view=tmp_path / (view or f"view-{name}"))


def spawn_patched(patch, env, *args):
    """`g.spawn_rclone` with `patch` run first, and a stdin to let a stalled child go on."""
    return subprocess.Popen(
        [sys.executable, "-c", patch + RUN_FAKE, str(g.FAKE), "--drive-root-folder-id", "root",
         *map(str, args)],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True)


def stop(*procs):
    for proc in procs:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.communicate()


def test_gate_last_completed_write_wins_and_view_refreshes(tmp_path):
    folder, gate = setup(tmp_path)
    env_a = env(tmp_path, "a", gate=gate)
    env_b = env(tmp_path, "b", gate=gate)

    first = g.spawn_rclone(env_a, "lsjson", f"gdrive:sessions/{FOLDER}", "--files-only")
    ready, _ = gate.wait(pid=first.pid, cmd="lsjson")
    gate.release(ready, "refresh")
    rc, out, err = g.finish(first)
    assert rc == 0, err
    assert [entry["Name"] for entry in json.loads(out)] == ["session.md"]

    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("A", encoding="utf-8")
    b.write_text("B", encoding="utf-8")
    one = g.spawn_rclone(env_a, "copyto", a, f"gdrive:sessions/{FOLDER}/lease.json")
    two = g.spawn_rclone(env_b, "copyto", b, f"gdrive:sessions/{FOLDER}/lease.json")
    ready_one, _ = gate.wait(pid=one.pid, cmd="copyto")
    ready_two, _ = gate.wait(pid=two.pid, cmd="copyto")
    gate.release(ready_two)                       # B completes first
    assert g.finish(two)[0] == 0
    gate.release(ready_one)                       # A completes last: A wins
    assert g.finish(one)[0] == 0
    assert (folder / "lease.json").read_text(encoding="utf-8") == "A"

    stale = g.spawn_rclone(env_a, "lsjson", f"gdrive:sessions/{FOLDER}", "--files-only")
    ready, _ = gate.wait(pid=stale.pid, cmd="lsjson")
    gate.release(ready)                           # go: the old view, no refresh
    rc, out, err = g.finish(stale)
    assert rc == 0, err
    assert [entry["Name"] for entry in json.loads(out)] == ["session.md"]

    fresh = g.spawn_rclone(env_a, "lsjson", f"gdrive:sessions/{FOLDER}", "--files-only")
    ready, _ = gate.wait(pid=fresh.pid, cmd="lsjson")
    gate.release(ready, "refresh")
    rc, out, err = g.finish(fresh)
    assert rc == 0, err
    assert {entry["Name"] for entry in json.loads(out)} == {"lease.json", "session.md"}


def test_fail_injection_still_fails(tmp_path):
    folder, _ = setup(tmp_path)
    env_a = g.child_env(tmp_path, identity="alice", now=1000)
    env_a["FAKE_RCLONE_FAIL"] = "copyto"
    source = tmp_path / "lease"
    source.write_text("A", encoding="utf-8")
    proc = g.spawn_rclone(env_a, "copyto", source, f"gdrive:sessions/{FOLDER}/lease.json")
    rc, out, err = g.finish(proc)
    assert rc != 0 and "injected failure" in err
    assert not (folder / "lease.json").exists()


def test_gate_child_inherits_environment_and_clocks(tmp_path):
    _, gate = setup(tmp_path)
    proc = g.spawn_rclone(env(tmp_path, "a", identity="alice", now=1000, gate=gate),
                          "lsjson", f"gdrive:sessions/{FOLDER}", "--files-only")
    ready, info = gate.wait(pid=proc.pid, cmd="lsjson")
    assert (info["now"], info["identity"]) == ("1000", "alice")
    gate.release(ready, "refresh")
    assert g.finish(proc)[0] == 0

    proc = g.spawn_rclone(env(tmp_path, "b", identity="bob", now=2000, gate=gate),
                          "lsjson", f"gdrive:sessions/{FOLDER}", "--files-only")
    ready, info = gate.wait(pid=proc.pid, cmd="lsjson")
    assert (info["now"], info["identity"]) == ("2000", "bob")
    gate.release(ready, "refresh")
    assert g.finish(proc)[0] == 0


def test_ready_and_immediate_release_are_not_lost(tmp_path):
    folder, gate = setup(tmp_path)
    source = tmp_path / "lease"
    source.write_text("A", encoding="utf-8")
    proc = g.spawn_rclone(env(tmp_path, "a", gate=gate),
                          "copyto", source, f"gdrive:sessions/{FOLDER}/lease.json")
    ready, _ = gate.wait(pid=proc.pid, cmd="copyto")
    gate.release(ready)                           # released the moment it is ready
    rc, out, err = g.finish(proc)
    assert rc == 0, err
    assert (folder / "lease.json").read_text(encoding="utf-8") == "A"
    assert gate.releases == 1


def test_gate_never_sees_a_half_written_ready_file(tmp_path):
    _, gate = setup(tmp_path)
    proc = spawn_patched(STALL_AT_READY, env(tmp_path, "a", gate=gate),
                         "lsjson", f"gdrive:sessions/{FOLDER}", "--files-only")
    try:
        assert proc.stderr.readline().startswith("opened ")
        with pytest.raises(AssertionError, match="no ready"):
            gate.wait(pid=proc.pid, timeout=0)    # mid-write is "not ready", not a JSON error
        assert not list(gate.path.glob("*.ready"))    # the writer publishes atomically
        proc.stdin.write("\n")
        proc.stdin.flush()
        ready, _ = gate.wait(pid=proc.pid, cmd="lsjson")
        gate.release(ready, "refresh")
        rc, _, err = g.finish(proc)
        assert rc == 0, err
    finally:
        stop(proc)


def test_gate_waits_out_an_incomplete_ready_file(tmp_path, monkeypatch):
    gate = g.Gate(tmp_path / "gate")
    ready = gate.path / "000001-lsjson.ready"
    ready.write_text("", encoding="utf-8")
    done = {"argv": ["lsjson"], "pid": 1}
    later = iter(['{"argv": [', json.dumps(done)])    # one step per scan of the gate
    monkeypatch.setattr(g.os, "sched_yield",
                        lambda: ready.write_text(next(later), encoding="utf-8"))
    assert gate.wait(pid=1, cmd="lsjson") == (ready, done)


def test_gate_timeout_names_the_unreadable_ready_file(tmp_path):
    gate = g.Gate(tmp_path / "gate")
    (gate.path / "000001-lsjson.ready").write_text('{"ar', encoding="utf-8")
    with pytest.raises(AssertionError, match=r"000001-lsjson\.ready \(4 chars\)"):
        gate.wait(timeout=0)


def test_refresh_release_returns_only_after_the_snapshot(tmp_path):
    folder, gate = setup(tmp_path)
    proc = spawn_patched(LATE_SNAPSHOT, env(tmp_path, "a", gate=gate),
                         "lsjson", f"gdrive:sessions/{FOLDER}", "--files-only")
    try:
        ready, _ = gate.wait(pid=proc.pid, cmd="lsjson")
        gate.release(ready, "refresh")
        (folder / "lease.json").write_text("written after the release", encoding="utf-8")
        rc, out, err = g.finish(proc)
        assert rc == 0, err
        assert [entry["Name"] for entry in json.loads(out)] == ["session.md"]
    finally:
        stop(proc)


def test_snapshot_skips_a_write_in_flight(tmp_path):
    folder, gate = setup(tmp_path)
    source = tmp_path / "lease"
    source.write_text("A", encoding="utf-8")
    writer = spawn_patched(STALL_AT_REPLACE, env(tmp_path, "a", gate=gate),
                           "copyto", source, f"gdrive:sessions/{FOLDER}/lease.json")
    reader = None
    try:
        ready, _ = gate.wait(pid=writer.pid, cmd="copyto")
        gate.release(ready)
        assert writer.stderr.readline() == "staged\n"    # the temp file is in the remote now
        reader = spawn_patched(VANISHING, env(tmp_path, "b", identity="bob", gate=gate),
                               "lsjson", f"gdrive:sessions/{FOLDER}", "--files-only")
        ready, _ = gate.wait(pid=reader.pid, cmd="lsjson")
        gate.release(ready, "refresh")
        rc, out, err = g.finish(reader)
        assert rc == 0, err
        assert [entry["Name"] for entry in json.loads(out)] == ["session.md"]
        writer.stdin.write("\n")
        writer.stdin.flush()
        rc, _, err = g.finish(writer)
        assert rc == 0, err
        assert (folder / "lease.json").read_text(encoding="utf-8") == "A"
    finally:
        stop(writer, reader)


def test_refresh_release_timeout_says_what_is_missing(tmp_path):
    gate = g.Gate(tmp_path / "gate")
    with pytest.raises(AssertionError, match=r"no 000001-lsjson\.refreshed"):
        gate.release(gate.path / "000001-lsjson.ready", "refresh", timeout=0)
