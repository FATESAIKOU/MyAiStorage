"""#744 PR-B: `show` under the single remote deadline (C-7, C-12, C-13, C-2 at the command level)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import time

import pytest

from agora import cli, deadline as dl, store
from _deadline_744_world import (DEADLINE_RE, OFFLINE_RE, budget, calls, machine_state, marker_lines, run,  # noqa: F401
                                 slow, world, env)

LIST = "--fast-list"        # only the whole `lsjson -R` listing carries it


def _id(ulid):
    return f"agora:{ulid}"


# ---- C-13 --------------------------------------------------------------------------------

def test_c13_exit_codes_are_distinct_and_as_designed():
    values = {k: v for k, v in vars(cli).items() if k.startswith("EXIT_") and isinstance(v, int)}
    assert len(set(values.values())) == len(values), values
    assert (cli.EXIT_DEADLINE, cli.EXIT_RATE_LIMITED, cli.EXIT_REMOTE_OFFLINE, cli.EXIT_REMOTE_MISS) == (11, 12, 13, 14)


# ---- C-7 (1) .. (4) ----------------------------------------------------------------------

def test_c7_1_local_copy_is_shown_when_the_budget_runs_out(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    slow(monkeypatch, f"sessions/{ulid}", 8)
    (store.Paths.from_env().state / "last-sync").unlink(missing_ok=True)
    budget(monkeypatch, 1)
    t0 = time.monotonic()
    code, out, err = run("show", "session", _id(ulid))
    assert time.monotonic() - t0 < 6
    assert code == 0 and out.startswith("---") and ulid in out
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]), marks
    assert marks[0].startswith(f"agora-deadline show {_id(ulid)} ")
    assert "rclone" not in marks[0] and "dial" not in marks[0]


def test_c7_2_cold_start_without_the_id_is_exit_11_not_1(world, env, monkeypatch, run):
    (ulid,) = world(1)                                   # Drive has it, this machine never synced
    slow(monkeypatch, f"sessions/{ulid}", 8)
    budget(monkeypatch, 1)
    paths = store.Paths.from_env()
    before = machine_state(paths)
    code, out, err = run("show", "session", _id(ulid))
    assert code == cli.EXIT_DEADLINE == 11 and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]) and f"show {_id(ulid)} " in marks[0], marks
    assert machine_state(paths) == before
    assert not (paths.state / "last-sync").exists()


def test_c7_3_complete_listing_without_the_id_is_still_exit_1(world, env, run):
    world(1)
    code, out, err = run("show", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV")
    assert code == cli.EXIT_INPUT and out == "" and "找不到" in err
    assert marker_lines(err) == []


def test_c7_3b_offline_without_the_id_is_exit_13_not_1(world, env, monkeypatch, run):
    world(1)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "dial tcp: lookup www.googleapis.com: no such host")
    code, out, err = run("show", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV")
    assert code == cli.EXIT_REMOTE_OFFLINE == 13 and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and OFFLINE_RE.match(marks[0]) and marks[0].endswith("rc=1"), marks


def test_c7_3b_offline_with_a_local_copy_is_still_exit_0(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "dial tcp: lookup x: no such host")
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and ulid in out
    assert "連不上 Drive" in err                           # the old OFFLINE_NOTE, as before


def test_c7_3b_other_listing_failure_is_exit_2(world, env, monkeypatch, run):
    world(1)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "500 backend error")
    code, out, err = run("show", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV")
    assert code == cli.EXIT_ERROR and out == "" and marker_lines(err) == []


def test_c7_4_show_after_the_budget_makes_one_directed_look_and_starts_nothing(world, env, monkeypatch, run):
    """#1044: the budget runs out inside the one directed look, so there is no second look and
    no whole round behind it - no background child, no uploader. An id that is still unknown is
    exit 11, never "not found"."""
    (ulid,) = world(1)                                  # Drive has it, this machine never synced
    paths = store.Paths.from_env()
    slow(monkeypatch, f"sessions/{ulid}", 8)
    budget(monkeypatch, 1)
    seen = []
    real = store.refresh_one

    def spy(paths_, idx, u, **kw):
        seen.append((paths_, idx, u, kw))
        return real(paths_, idx, u, **kw)

    monkeypatch.setattr(store, "refresh_one", spy)
    monkeypatch.setattr(store, "_spawn_background_sync",
                        lambda p: pytest.fail("a whole round was started after the budget ran out"))
    monkeypatch.setattr(store, "kick_uploader", lambda *a, **k: pytest.fail("the uploader was started"))
    before = machine_state(paths)
    code, out, err = run("show", "session", _id(ulid))
    assert code == cli.EXIT_DEADLINE == 11 and out == ""
    assert len(seen) == 1, "one directed look, not a second round"
    looks = [c for c in calls(env) if "lsjson" in c]
    assert len(looks) == 1 and LIST not in looks[0] and "-R" not in looks[0], looks
    assert any(f"sessions/{ulid}" in x for x in looks[0])
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]) and f"show {_id(ulid)} " in marks[0], marks
    assert machine_state(paths) == before, "nothing half-written by the round that ran out"
    assert not (paths.state / "bg-sync-attempt").exists(), "no background child, so no attempt stamp"


def test_c7_4_show_path_passes_deadline_to_refresh_one_without_kick(world, env, monkeypatch, run):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    store.write_atomic(paths.state / "last-sync", str(store.now()))      # a fresh sync: the first one is throttled
    seen = []
    real = store.refresh_one

    def spy(paths, idx, u, **kw):
        seen.append(kw)
        return real(paths, idx, u, **kw)

    monkeypatch.setattr(store, "refresh_one", spy)
    monkeypatch.setattr(store, "kick_uploader", lambda *a, **k: pytest.fail("uploader started"))
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and len(seen) == 1
    assert isinstance(seen[0].get("deadline"), dl.Deadline)


def test_c7_5_raw_download_is_under_the_same_deadline(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    store.sync(store.Paths.from_env(), kick=False)       # throttle: the sync before the raw is quick
    slow(monkeypatch, "--files-from", 8)
    budget(monkeypatch, 1)
    t0 = time.monotonic()
    code, out, err = run("show", "session", _id(ulid), "--raw")
    assert time.monotonic() - t0 < 6
    assert code == cli.EXIT_DEADLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]), marks


def test_c7_plain_search_does_not_call_refresh_one(world, env, monkeypatch, run):
    """C-20: `store.refresh_one` is not called by plain `search`."""
    (ulid,) = world(1, local=True)
    seen = []
    real = store.refresh_one
    monkeypatch.setattr(store, "refresh_one", lambda paths, idx, u, **kw: (seen.append(kw), real(paths, idx, u, **kw))[1])
    run("search", "session")                              # search (not strict) does not use it at all
    assert seen == []


# ---- C-2 at the command level ------------------------------------------------------------

BAD = ["abc", "0", "-5", "nan", "inf", "86401", ""]


@pytest.mark.parametrize("bad", [b for b in BAD if b])
@pytest.mark.parametrize("argv", [("show", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV"),
                                  ("show", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV", "--remote"),
                                  ("search", "session", "--strict")])
def test_c2_bad_remote_value_is_exit_1_before_any_io(world, env, monkeypatch, run, bad, argv):
    world(1)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", bad)
    paths = store.Paths.from_env()
    before = machine_state(paths)
    code, out, err = run(*argv)
    assert code == cli.EXIT_INPUT and out == ""
    assert "AGORA_REMOTE_DEADLINE_SECONDS" in err and "[agora]" in err
    assert calls(env) == [] and machine_state(paths) == before


@pytest.mark.parametrize("bad", ["abc", "0", "-5", "nan", "inf"])
@pytest.mark.parametrize("argv", [("import", "session", "--agent", "claude", "--external-session-id", "x"),
                                  ("fork", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV"),
                                  ("edit", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV", "--add-tag", "t")])
@pytest.mark.parametrize("inline", [True, False], ids=["inline-upload", "detached-upload"])
def test_c2_bad_writeback_value_is_exit_1_before_any_io(world, env, monkeypatch, run, bad, argv, inline):
    world(1)
    if not inline:
        monkeypatch.delenv("AGORA_UPLOAD")       # only the pre-sync reads the setting then
    monkeypatch.setenv("AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS", bad)
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **k: pytest.fail("the recovery ran before the setting was read"))
    code, out, err = run(*argv)
    assert code == cli.EXIT_INPUT and out == "" and "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS" in err
    assert calls(env) == []


@pytest.mark.parametrize("argv", [("search", "session", "--no-sync"), ("search", "session")])
def test_c2_commands_that_do_not_use_the_settings_ignore_them(world, env, monkeypatch, run, argv):
    world(1, local=True)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "garbage")
    monkeypatch.setenv("AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS", "garbage")
    code, out, err = run(*argv)
    assert code == 0


def test_c2_pull_ignores_bad_settings(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "garbage")
    monkeypatch.setenv("AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS", "garbage")
    code, out, err = run("pull", "session", _id(ulid))
    assert code == 0


def test_c2_show_no_sync_does_not_read_the_setting(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    store.sync(store.Paths.from_env(), kick=False)       # fresh last-sync: nothing to ask Drive
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "garbage")
    (env.parent / "calls.log").unlink(missing_ok=True)
    code, out, err = run("show", "session", _id(ulid), "--no-sync")
    assert code == 0 and ulid in out and calls(env) == []


def test_c2_validation_comes_before_the_recovery(world, env, monkeypatch, run):
    world(1)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "x")
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **k: pytest.fail("recover ran first"))
    code, out, err = run("show", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV")
    assert code == cli.EXIT_INPUT


@pytest.mark.parametrize("argv", [("delete", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV", "--yes"),
                                  ("edit", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV", "--add-tag", "t",
                                   "--expect-tags", "[]"),
                                  ("continue", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV", "--agent", "claude")],
                         ids=["delete", "edit-cas", "continue"])
def test_c2_fail_closed_commands_read_the_remote_setting_before_any_io(world, env, monkeypatch, run, argv):
    world(1)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "nope")
    monkeypatch.setattr(cli, "recover_pending", lambda *a, **k: pytest.fail("the recovery ran before the setting was read"))
    code, out, err = run(*argv)
    assert code == cli.EXIT_INPUT and out == "" and "AGORA_REMOTE_DEADLINE_SECONDS" in err
    assert calls(env) == []


def test_c2_plain_edit_with_local_raw_does_not_read_the_remote_setting(world, env, monkeypatch, run):
    """Plain edit skips `_remote_deadline()` when the session's raw is already in the local mirror."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    store.ensure_raw_file(paths, store.Drive(paths), ulid, store.Index(paths).header(ulid))
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "nope")
    code, out, err = run("edit", "session", _id(ulid), "--add-tag", "t")
    assert code == 0, err


def test_c2_plain_edit_without_local_raw_reads_the_remote_setting(world, env, monkeypatch, run):
    """Plain edit reads `_remote_deadline()` and fails closed with EXIT_INPUT when raw is not local."""
    (ulid,) = world(1, local=True)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "nope")
    code, out, err = run("edit", "session", _id(ulid), "--add-tag", "t")
    assert code == cli.EXIT_INPUT and out == "" and "AGORA_REMOTE_DEADLINE_SECONDS" in err
    assert "t" not in store.Index(store.Paths.from_env()).header(ulid).get("tags", [])
