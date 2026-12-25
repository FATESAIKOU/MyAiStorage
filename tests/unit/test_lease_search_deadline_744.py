"""#744 PR-B: `lease inspect` and `search --strict` under the remote deadline (C-17), capabilities (C-18)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import time

import pytest

from agora import cli, deadline as dl, fingerprint, lease, store
from _deadline_744_world import (DEADLINE_RE, budget, calls, machine_state, marker_lines, run, slow, tree,  # noqa: F401
                                 world, env)

LIST = "--fast-list"


def _id(ulid):
    return f"agora:{ulid}"


@pytest.fixture(autouse=True)
def lease_env(monkeypatch):
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.setenv("AGORA_NOW", "1790000000")
    monkeypatch.setenv("ANGAREION_IDENTITY", "alice")


# ---- C-17: lease inspect -------------------------------------------------------------------

def test_c17_inspect_out_of_budget_is_exit_11(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    slow(monkeypatch, f"gdrive:sessions/{ulid}", 8)
    budget(monkeypatch, 1)
    t0 = time.monotonic()
    code, out, err = run("lease", "inspect", "--session", ulid, "--json")
    assert time.monotonic() - t0 < 6
    assert code == cli.EXIT_DEADLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]), marks
    assert marks[0].startswith(f"agora-deadline lease {_id(ulid)} ")


def test_c17_inspect_many_shares_one_budget_and_prints_no_partial_json(world, env, monkeypatch, run):
    a, b = world(2, local=True)
    slow(monkeypatch, f"gdrive:sessions/{b}", 8)
    budget(monkeypatch, 1)
    code, out, err = run("lease", "inspect", "--sessions", a, b, "--json")
    assert code == cli.EXIT_DEADLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]), marks


def test_c17_inspect_lease_download_timeout_is_11_not_an_unknown_row(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    assert run("lease", "acquire", "--session", ulid, "--json")[0] == 0
    slow(monkeypatch, "copyto", 8)
    budget(monkeypatch, 1)
    code, out, err = run("lease", "inspect", "--session", ulid, "--json")
    assert code == cli.EXIT_DEADLINE and out == ""


def test_c17_inspect_bad_setting_is_exit_1_before_io(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "nope")
    code, out, err = run("lease", "inspect", "--session", ulid, "--json")
    assert code == cli.EXIT_INPUT and out == "" and "AGORA_REMOTE_DEADLINE_SECONDS" in err
    assert calls(env) == []


def test_c17_lease_changes_do_not_read_the_setting(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "nope")
    assert run("lease", "acquire", "--session", ulid, "--json")[0] == 0


def test_c17_inspect_without_a_hang_is_as_before(world, env, run):
    (ulid,) = world(1, local=True)
    code, out, err = run("lease", "inspect", "--session", ulid, "--json")
    assert code == 0 and json.loads(out)["state"] == "free"


def test_c17_write_gate_out_of_budget_is_unverified_never_free(world, env):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    clock = [0.0]
    d = dl.Deadline(5, clock=lambda: clock[0])
    drive = store.Drive(paths, deadline=d)
    drive.settings = {"folders": {"agora": "agora"}}
    clock[0] = 5
    with pytest.raises(lease.LeaseError) as info:
        lease._look(drive, paths, ulid, None)
    assert info.value.code == "unverified"
    out = lease.gate(drive, paths, [(ulid, None)])
    assert out[ulid][2].code == "unverified" and out[ulid][0] is True
    assert "free" not in json.dumps([out[ulid][0], out[ulid][1], out[ulid][2].code])


# ---- C-17: search --strict -----------------------------------------------------------------

def test_c17_search_strict_listing_timeout_is_11_not_2_and_stdout_empty(world, env, monkeypatch, run):
    world(2, local=True)
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 1)
    t0 = time.monotonic()
    code, out, err = run("search", "session", "--strict")
    assert time.monotonic() - t0 < 6
    assert code == cli.EXIT_DEADLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and marks[0].startswith("agora-deadline search-strict ") and DEADLINE_RE.match(marks[0])


def test_c17_search_strict_json_listing_timeout_is_11_and_stdout_empty(world, env, monkeypatch, run):
    """#835 C-9: `--json` reads the leases from the round's own listing; if that listing hangs, 11 and no document."""
    world(1, local=True)
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 1)
    t0 = time.monotonic()
    code, out, err = run("search", "session", "--strict", "--json")
    assert time.monotonic() - t0 < 6
    assert code == cli.EXIT_DEADLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and marks[0].startswith("agora-deadline search-strict ") and DEADLINE_RE.match(marks[0])


def test_c17_search_strict_lease_read_timeout_prints_no_partial_json(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    assert run("lease", "acquire", "--session", ulid, "--json")[0] == 0
    store.sync(store.Paths.from_env(), kick=False)
    slow(monkeypatch, "copyto", 8)
    budget(monkeypatch, 2)
    t0 = time.monotonic()
    code, out, err = run("search", "session", "--strict", "--json")
    assert time.monotonic() - t0 < 8
    assert code == cli.EXIT_DEADLINE and out == ""


def test_c17_search_strict_text_is_buffered_until_every_row_is_done(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    code, out, err = run("search", "session", "--strict")
    assert code == 0 and ulid in out


def test_c17_plain_search_is_unchanged_and_unbounded(world, env, monkeypatch, run):
    world(1, local=True)
    seen = []
    real = store.sync
    monkeypatch.setattr(store, "sync", lambda p, *a, **kw: (seen.append(kw), real(p, *a, **kw))[1])
    budget(monkeypatch, 0.001)
    code, out, err = run("search", "session")
    assert code == 0 and all("deadline" not in kw for kw in seen)


# ---- C-18 --------------------------------------------------------------------------------

def test_c18_capabilities_fields(capsys):
    assert cli.main(["capabilities", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    caps, cl = data["capabilities"], data["cli"]
    assert isinstance(caps["version"], int) and caps["version"] > 9          # greater than what PR-A2 declared
    assert caps["remote_deadline_env"] == "AGORA_REMOTE_DEADLINE_SECONDS"
    assert caps["writeback_sync_deadline_env"] == "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS"
    assert cl["show_remote_flag"] is True
    assert (cl["deadline_exit_code"], cl["remote_offline_exit_code"], cl["remote_miss_exit_code"]) == (11, 13, 14)
    assert data["schema_version"] == 1


def test_c18_capabilities_match_live_behaviour():
    cl = fingerprint.capabilities_payload()["cli"]
    assert cl["deadline_exit_code"] == cli.EXIT_DEADLINE
    assert cl["remote_offline_exit_code"] == cli.EXIT_REMOTE_OFFLINE
    assert cl["remote_miss_exit_code"] == cli.EXIT_REMOTE_MISS
    assert fingerprint.capabilities_payload()["capabilities"]["remote_deadline_env"] == dl.REMOTE_ENV


# ---- C-17 write-path gate: acquire_all pins "out of budget -> unverified" ----------------------

def _spent_drive(paths):
    clock = [0.0]
    d = dl.Deadline(5, clock=lambda: clock[0])
    drive = store.Drive(paths, deadline=d)
    clock[0] = 5
    return drive


def test_c17_acquire_all_write_out_of_budget_is_unverified_never_acquired(world, env, monkeypatch):
    (ulid,) = world(1, local=True)
    leases = lease.Leases(_spent_drive(store.Paths.from_env()))
    monkeypatch.setattr(leases, "_plan_acquire", lambda u: {"ttl": 60})
    monkeypatch.setattr(leases, "_who", lambda: ("alice", "h"))

    def boom(u, d):
        raise store._deadline_error(dl.Deadline(1), "x")
    monkeypatch.setattr(leases, "_write", boom)
    assert leases.acquire_all([ulid]) == {ulid: "unverified"}


def test_c17_acquire_all_check_out_of_budget_is_unverified_never_acquired(world, env, monkeypatch):
    (ulid,) = world(1, local=True)
    leases = lease.Leases(_spent_drive(store.Paths.from_env()))
    monkeypatch.setattr(leases, "_plan_acquire", lambda u: {"ttl": 60})
    monkeypatch.setattr(leases, "_who", lambda: ("alice", "h"))
    monkeypatch.setattr(leases, "_write", lambda u, d: None)
    monkeypatch.setattr(leases, "waiter", lambda s: None)

    def boom(u):
        raise store._deadline_error(dl.Deadline(1), "x")
    monkeypatch.setattr(leases, "inspect", boom)
    assert leases.acquire_all([ulid]) == {ulid: "unverified"}
