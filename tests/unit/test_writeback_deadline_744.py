"""#744 PR-B: write-back commands under the deadlines (C-14, C-15, C-16, C-22)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import time

import pytest

from agora import background, cli, deadline as dl, store
from _deadline_744_world import (DEADLINE_RE, budget, calls, machine_state, marker_lines, run, slow, tree,  # noqa: F401
                                 world, env)

LIST = "--fast-list"
WB = "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS"
ULID_X = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


def _id(ulid):
    return f"agora:{ulid}"


def _drive_tree(env):
    return tree(env / "agora")


def _merge_ids(ulid):
    """Two different sources for `merge`. The second ID must differ from the first even when the
    random ULID already ends in "0" (replacing the last char with "0" would then repeat it)."""
    other = "1" if ulid[-1] != "1" else "2"
    return [_id(ulid), _id(ulid[:-1] + other)]


def test_merge_ids_stay_distinct_when_the_ulid_ends_in_zero():
    """Deterministic repro of the 1/32 flake: a ULID ending in "0" must not yield a duplicate."""
    ulid = "01ARZ3NDEKTSV4RRFFQ69G5FA0"
    first, second = _merge_ids(ulid)
    assert first != second, (first, second)
    assert _merge_ids(ULID_X)[0] != _merge_ids(ULID_X)[1]


# ---- C-14 (A): the pre-sync gives up, the write goes on ----------------------------------

@pytest.mark.parametrize("argv_of", [
    lambda u: ("fork", "session", _id(u)),
    lambda u: ("edit", "session", _id(u), "--add-tag", "extra"),
], ids=["fork", "edit"])
def test_c14_a_presync_gives_up_and_the_write_goes_on(world, env, monkeypatch, run, argv_of):
    (ulid,) = world(1, local=True)
    slow(monkeypatch, f"sessions/{ulid}", 8, count=1)    # only the pre-sync's directed look hangs (#824)
    delayed_pid = env.parent / "presync-delay.pid"
    monkeypatch.setenv("FAKE_RCLONE_DELAY_PID", str(delayed_pid))
    budget(monkeypatch, 1, WB)
    # Pre-sync and inline upload otherwise share the same environment setting. Keep the
    # real pre-sync deadline, but do not let upload scheduling consume this test's budget.
    monkeypatch.setattr(cli, "_upload_deadline", lambda: None)
    code, out, err = run(*argv_of(ulid))
    assert delayed_pid.exists()  # the delayed fake rclone actually started
    assert code == 0, err
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]), marks
    assert marks[0].startswith("agora-deadline presync budget_seconds=1 ")      # no id: the command went on
    assert out.strip().startswith("agora:")
    assert store.outbox_count(store.Paths.from_env()) == 0                      # inline upload finished


def test_c14_a_without_the_deadline_the_old_code_waits_for_the_slow_listing(world, env, monkeypatch, run):
    """The red/green pair: what the same command does when the look is merely slow (no hang)."""
    (ulid,) = world(1, local=True)
    slow(monkeypatch, f"sessions/{ulid}", 2, count=1)
    budget(monkeypatch, 30, WB)
    t0 = time.monotonic()
    code, out, err = run("fork", "session", _id(ulid))
    assert code == 0 and time.monotonic() - t0 >= 2 and marker_lines(err) == []


@pytest.mark.parametrize("argv", [("fork", "session", f"agora:{ULID_X}"),
                                  ("edit", "session", f"agora:{ULID_X}", "--add-tag", "t")])
def test_c14_a_missing_source_after_giving_up_is_exit_11_not_1(world, env, monkeypatch, run, argv):
    world(1)
    slow(monkeypatch, f"sessions/{ULID_X}", 8)           # the directed look at the id this machine lacks (#824)
    budget(monkeypatch, 1, WB)
    paths = store.Paths.from_env()
    before = machine_state(paths)
    code, out, err = run(*argv)
    assert code == cli.EXIT_DEADLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]) and f"presync {_id(ULID_X)} " in marks[0], marks
    assert machine_state(paths) == before


@pytest.mark.parametrize("action,extra", [("import", ["--agent", "claude", "--external-session-id", "x"]),
                                          ("merge", ["--agent", "claude"]),
                                          ("continue", ["--agent", "claude"])])
def test_c14_a_every_listed_command_uses_the_presync_helper(world, env, monkeypatch, run, action, extra):
    (ulid,) = world(1, local=True)
    seen = []

    class Stop(Exception):
        pass

    def spy(paths, ids):
        seen.append(list(ids))
        raise cli.InputError("stop here")

    monkeypatch.setattr(cli, "_presync", spy)
    monkeypatch.setattr(store, "seen_current", lambda *a, **k: None)     # continue: the directed look did not settle it
    ids = [] if action == "import" else _merge_ids(ulid) if action == "merge" else [_id(ulid)]
    run(action, "session", *ids, *extra)
    assert len(seen) == 1, (action, seen)


def test_c14_a_presync_helper_sources(world, env, monkeypatch):
    """`_presync` passes one 15 s deadline built from the writeback variable to every refresh, fresh each call (#824)."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    budget(monkeypatch, 7, WB)
    seen = []
    monkeypatch.setattr(store, "refresh_one", lambda p, index, u, *, deadline=None: (seen.append(deadline), "current")[1])
    cli._presync(paths, _merge_ids(ulid))
    cli._presync(paths, [_id(ulid)])
    cli._presync(paths, [])                                    # import: no id, no refresh, nothing to compare
    assert len(seen) == 3 and [d.budget() for d in seen] == [7, 7, 7]
    assert seen[0] is seen[1] and seen[0] is not seen[2]


# ---- C-14 (B): fail closed ---------------------------------------------------------------

def test_c14_b_edit_cas_fails_closed_exit_11_not_2(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 1)
    paths = store.Paths.from_env()
    before, drive = machine_state(paths), _drive_tree(env)
    monkeypatch.setattr(cli, "_save", lambda *a, **k: pytest.fail("a write was attempted"))
    code, out, err = run("edit", "session", _id(ulid), "--add-tag", "t", "--expect-tags", "[]")
    assert code == cli.EXIT_DEADLINE == 11 and out == ""
    marks = marker_lines(err)
    assert marks and DEADLINE_RE.match(marks[0]) and f"presync-strict {_id(ulid)} " in marks[0], marks
    assert machine_state(paths) == before and _drive_tree(env) == drive
    assert "CAS 預檢連不上" not in err                    # not rewritten into the plain StoreError


def test_c14_b_delete_fails_closed_and_deletes_nothing(world, env, monkeypatch, run):
    ulids = world(2, local=True)
    slow(monkeypatch, LIST, 8)
    budget(monkeypatch, 1)
    paths = store.Paths.from_env()
    before, drive = machine_state(paths), _drive_tree(env)
    code, out, err = run("delete", "session", *[_id(u) for u in ulids], "--yes")
    assert code == cli.EXIT_DEADLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and f"presync-strict {_id(ulids[0])} " in marks[0], marks
    assert machine_state(paths) == before and _drive_tree(env) == drive
    assert not paths.trash_queue.exists() or list(paths.trash_queue.iterdir()) == []


def _record(paths, ulid):
    return {"agora_id": _id(ulid), "agent": "opencode", "dir": "/tmp", "agent_session_id": "ses_x",
            "parent": {"id": _id(ulid), "raw_md5": None}}


def _run_for(paths, ulid, deadline):
    return cli._Run(paths, _record(paths, ulid), deadline=deadline)


def test_c14_b_write_target_timeout_is_not_a_rescue_even_when_marked_gone(world, env, monkeypatch):
    """C-14 (i): the deadline never becomes `is_new=True` (a rescue write) or "unknown"."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    store.Index(paths).add_missing([ulid])               # this machine already marked it gone
    slow(monkeypatch, LIST, 8)
    run_ = _run_for(paths, ulid, dl.Deadline(1.0))
    with pytest.raises(store.DeadlineExceeded):
        cli._write_target(paths, run_, check_drive=True)
    assert store.outbox_count(paths) == 0


def test_c14_b_lost_in_cloud_look_timeout_is_not_false(world, env, monkeypatch):
    """C-14 (iv) / C-21 (1b′): a look that ran out of budget never says "it is not gone"."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    slow(monkeypatch, f"sessions/{ulid}", 8)
    with pytest.raises(store.DeadlineExceeded):
        cli._lost_in_cloud(paths, _id(ulid), dl.Deadline(1.0))
    # and through the resolver of a final write-back
    run_ = _run_for(paths, ulid, dl.Deadline(1.0))
    with pytest.raises(store.DeadlineExceeded):
        cli._write_target(paths, run_, check_drive=True)


def test_c14_b_lost_in_cloud_listing_timeout_is_not_false(world, env, monkeypatch):
    """The second half of the check (the listing after a "folder is gone" look)."""
    world(1, local=True)
    paths = store.Paths.from_env()
    ghost = _id(ULID_X)
    slow(monkeypatch, LIST, 8)
    with pytest.raises(store.DeadlineExceeded):
        cli._lost_in_cloud(paths, ghost, dl.Deadline(1.0))


def test_c14_lost_in_cloud_without_a_deadline_is_unchanged(world, env, monkeypatch):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    assert cli._lost_in_cloud(paths, _id(ulid)) is False
    assert cli._lost_in_cloud(paths, _id(ULID_X)) is True


# ---- C-15 --------------------------------------------------------------------------------

def test_c15_exit_0_in_outbox_and_no_claim_of_a_confirmed_upload(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    monkeypatch.delenv("AGORA_UPLOAD")
    monkeypatch.setattr(background, "start", lambda paths, **kw: background.STARTED)
    code, out, err = run("fork", "session", _id(ulid))
    assert code == 0 and store.outbox_count(store.Paths.from_env()) == 1
    assert "已上傳" not in err and "已上傳" not in out


def test_c15_exit_3_when_the_upload_does_not_get_through(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--ignore-times")     # only the upload's own copy
    code, out, err = run("fork", "session", _id(ulid))
    assert code == cli.EXIT_IN_OUTBOX == 3
    assert store.outbox_count(store.Paths.from_env()) == 1


def test_c15_exit_1_and_2_store_nothing(world, env, monkeypatch, run):
    world(1, local=True)
    paths = store.Paths.from_env()
    code, _, _ = run("fork", "session", _id(ULID_X))
    assert code == cli.EXIT_INPUT and store.outbox_count(paths) == 0
    monkeypatch.setattr(cli, "_save", lambda *a, **k: (_ for _ in ()).throw(store.StoreError("boom")))
    (ulid,) = [u for u in store.Index(paths).known()]
    code, _, _ = run("fork", "session", _id(ulid))
    assert code == cli.EXIT_ERROR and store.outbox_count(paths) == 0


# ---- C-16 / C-22 -------------------------------------------------------------------------

def test_c16_inline_upload_that_hangs_is_exit_3_with_the_entry_kept(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    slow(monkeypatch, "--ignore-times", 8)          # the upload's own copy
    budget(monkeypatch, 1, WB)
    paths = store.Paths.from_env()
    t0 = time.monotonic()
    code, out, err = run("fork", "session", _id(ulid))
    assert time.monotonic() - t0 < 7
    assert code == cli.EXIT_IN_OUTBOX
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]) and marks[0].startswith("agora-deadline upload agora:"), marks
    assert store.outbox_count(paths) == 1                        # not counted as sent
    new_id = out.strip().split(":", 1)[1]
    assert not (env / "agora" / "sessions" / new_id / "session.md").exists()    # no header ahead of its segments
    lock = store.hold_upload_lock(paths)
    assert lock is not None                                      # the upload lock was let go
    lock.close()


def test_c16_presync_and_upload_have_separate_budgets(world, env, monkeypatch, run):
    """The pre-sync gives up at its 1 s, then the upload's first Drive look gets its own 1 s:
    two markers, and the total is bounded by the settings (plus the abort grace)."""
    (ulid,) = world(1, local=True)
    slow(monkeypatch, f"sessions/{ulid},--ignore-times", 8)    # #824: the pre-sync's directed look, then the upload's own calls
    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "1")      # `_refuse_if_gone`'s look (no deadline of its own) is slowed too: it gives up at 1 s
    budget(monkeypatch, 1, WB)
    t0 = time.monotonic()
    code, out, err = run("fork", "session", _id(ulid))
    took = time.monotonic() - t0
    assert took < 3 * (1 + 2) + 6, took                      # three bounded waits (1 s each, up to 2 s to stop rclone) + slack; a hang is 8 s each
    marks = marker_lines(err)
    assert any(m.startswith("agora-deadline presync ") for m in marks), marks
    assert any(m.startswith("agora-deadline upload ") for m in marks), marks
    assert len(marks) == 2 and all(DEADLINE_RE.match(m) for m in marks)
    assert code == cli.EXIT_IN_OUTBOX
    assert store.outbox_count(store.Paths.from_env()) == 1


def test_c22_start_returns_deadline_and_run_lets_go_of_the_lock(world, env, monkeypatch):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    cli.fork_ops  # noqa: B018  (module is importable)
    # stage something into the outbox the ordinary way
    from test_segment_write import _stage, data_of
    _stage(paths, data_of(1, tag=9), title="up")
    slow(monkeypatch, "--ignore-times", 8)
    d = dl.Deadline(1.0)
    assert background.start(paths, deadline=d) == background.DEADLINE
    assert background._waiting(paths)
    lock = store.hold_upload_lock(paths)
    assert lock is not None
    lock.close()


def test_c22_non_inline_start_ignores_the_deadline(world, env, monkeypatch):
    world(1, local=True)
    paths = store.Paths.from_env()
    monkeypatch.delenv("AGORA_UPLOAD")
    popen_args = []
    monkeypatch.setattr(background.subprocess, "Popen", lambda *a, **k: popen_args.append((a, k)))
    assert background.start(paths, deadline=dl.Deadline(1.0)) == background.STARTED
    assert len(popen_args) == 1 and popen_args[0][0][0][-2:] == ["-m", "agora.background"]


def test_c22_detached_entry_point_runs_without_a_deadline():
    src = open(background.__file__, encoding="utf-8").read()
    tail = src[src.index('if __name__ == "__main__"'):]
    assert "run(" in tail and "deadline" not in tail


def test_c22_run_passes_the_deadline_to_the_drive(world, env, monkeypatch):
    world(1, local=True)
    paths = store.Paths.from_env()
    from test_segment_write import _stage, data_of
    _stage(paths, data_of(1, tag=8), title="q")
    seen = []
    real = store.Drive

    def spy(p, **kw):
        seen.append(kw.get("deadline"))
        return real(p, **kw)

    monkeypatch.setattr(store, "Drive", spy)
    d = dl.Deadline(30)
    background.run(paths, deadline=d)
    assert seen and all(x is d for x in seen)


def test_c22_uploaded_prints_the_marker_and_returns_false(world, env, monkeypatch, capsys):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    monkeypatch.setattr(background, "start", lambda p, **kw: background.DEADLINE)
    d = dl.Deadline(30)
    assert cli._uploaded(paths, ulid, deadline=d) is False
    err = capsys.readouterr().err
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]) and f"upload {_id(ulid)} " in marks[0]


def test_c22_only_writeback_commands_give_the_inline_upload_a_deadline(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    seen = []
    real = background.start
    monkeypatch.setattr(background, "start", lambda p, **kw: (seen.append(kw.get("deadline")), real(p, **kw))[1])
    run("fork", "session", _id(ulid))
    assert len(seen) == 1 and isinstance(seen[0], dl.Deadline)
    seen.clear()
    run("pull", "session", _id(ulid))
    assert all(d is None for d in seen)


def test_c22_trash_queue_lets_a_deadline_through_and_keeps_the_entry(world, env, monkeypatch):
    """`process_trash_queue` must not log a budget that ran out as one more failed delete and
    carry on: the exception leaves, the queue entry stays for the next command."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / ulid).write_text("", encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "purge")                       # the purge fails; the look decides
    monkeypatch.setattr(store, "_directed_look",
                        lambda drive, u: (_ for _ in ()).throw(store.DeadlineExceeded("x", op="lsjson")))
    monkeypatch.setattr(store.Drive, "list_sessions", lambda self: {})     # the listing came back without it
    drive = store.Drive(paths, deadline=dl.Deadline(30))
    with pytest.raises(store.DeadlineExceeded):
        background.process_trash_queue(paths, drive)
    assert (paths.trash_queue / ulid).exists()
