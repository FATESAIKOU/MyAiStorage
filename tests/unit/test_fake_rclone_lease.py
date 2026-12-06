import _guard

import json
from pathlib import Path

import _lease_gate as g

FOLDER = "abc"


def setup(tmp_path):
    sessions = g.world(tmp_path, FOLDER)
    return sessions / FOLDER, g.Gate(tmp_path / "gate")


def env(tmp_path, name, *, identity="alice", now=1000, gate, view=None):
    return g.child_env(tmp_path, identity=identity, now=now, gate=gate,
                       view=tmp_path / (view or f"view-{name}"))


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
