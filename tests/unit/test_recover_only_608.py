import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#608 PR-3: an opening `continue` finishes only its own interrupted record (design 9.3, 9.11).

C-1 the other records are left alone (only counted, C-8a); C-2 a fast-path hit lists nothing;
C-7 every other command still finishes all of them; C-12/C-13 the target and the no-id /
two-id / no---agent cases are unchanged. The helpers come from the count file.
"""

import time
import fcntl
import json
from collections import Counter

import pytest

from agora import cli, store
from test_cli_sync import env, run, paths, _import, _record, _wait_spawned, clean_subprocesses  # noqa: F401
from test_recover_pending_608 import (  # noqa: F401  (fixtures: inline upload, the calls.log)
    inline_upload, calls_log, _measure, _kind, _other_session, _leave_pending,
)

C8A = "筆中斷的接續待補存（不是這個 session 的；下一個不開啟 session 的指令會補存）"


def _open(capsys, monkeypatch, sid, *extra):
    """An opening continue, stopped where the agent would start. Returns (code, out, err)."""
    def stop_at_launch(paths_, state):
        raise KeyboardInterrupt("launch boundary")
    monkeypatch.setattr(cli, "_start_child", stop_at_launch)
    return run(capsys, "continue", "session", sid, "--agent", "opencode", "--dir", "/tmp",
               "--sync-period", "0.005", *extra)


def _snapshot(path):
    st = path.stat()
    return path.read_bytes(), st.st_mtime_ns, st.st_ino


def _five_others(env, capsys):
    others = [_other_session(env, capsys, i) for i in range(5)]
    for i, sid in enumerate(others):
        _leave_pending(sid, f"ses_o{i}")
    return others


# ---- C-1 / C-8a: the open skips the other sessions' records ------------------------------

def test_t1_open_leaves_other_sessions_records_alone(env, capsys, monkeypatch):
    _, target, _ = _import(capsys)
    _five_others(env, capsys)
    before = {p.name: _snapshot(p) for p in paths().pending.glob("*.json")}
    assert len(before) == 5, before

    code, _, err = _open(capsys, monkeypatch, target)

    assert code == 130, err
    assert f"有 5 {C8A}" in err, err
    assert "補存了中斷的接續" not in err, err
    after = {p.name: _snapshot(p) for p in paths().pending.glob("*.json")}
    assert after == before   # bytes, mtime and inode: not read, not renamed, not written


def test_t2_other_commands_still_finish_every_record(env, capsys):
    _import(capsys)
    _five_others(env, capsys)

    _other_session(env, capsys, 9)             # an import: a non-open command (C-7)

    assert list(paths().pending.glob("*.json")) == []


# ---- C-8a: the number and when it is printed ------------------------------------------

def test_t8_no_other_records_prints_nothing(env, capsys, monkeypatch):
    _, target, _ = _import(capsys)

    code, _, err = _open(capsys, monkeypatch, target)

    assert code == 130, err
    assert C8A not in err, err


def test_t8_locked_record_is_not_counted(env, capsys, monkeypatch):
    _, target, _ = _import(capsys)
    others = [_other_session(env, capsys, i) for i in range(3)]
    for i, sid in enumerate(others):
        _leave_pending(sid, f"ses_o{i}")
    # Another run is holding the first record: it is running, not interrupted, so not counted.
    held = open(paths().pending / f"{others[0].split(':')[1]}.json")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        code, _, err = _open(capsys, monkeypatch, target)
    finally:
        held.close()

    assert code == 130, err
    assert f"有 2 {C8A}" in err, err


def test_t8_no_sync_prints_the_old_line_not_c8a(env, capsys, monkeypatch):
    _, target, _ = _import(capsys)
    _five_others(env, capsys)

    code, _, err = _open(capsys, monkeypatch, target, "--no-sync")

    assert code == 130, err
    assert C8A not in err, err
    assert err.count("有中斷的接續待補存：") == 5, err   # the existing --no-sync line, once per record


# ---- C-2: a fast-path hit lists nothing, whatever is pending -------------------------------

def test_t2_fast_path_hit_with_other_pending_lists_nothing(env, capsys, monkeypatch, calls_log):
    _, target, _ = _import(capsys)
    _open(capsys, monkeypatch, target)                # warm: the target is verified now
    _five_others(env, capsys)
    counts = _measure(calls_log, lambda: _open(capsys, monkeypatch, target))
    assert counts == Counter({"directed": 1}), counts


# ---- C-13: no id, two ids, no --agent: the old finish of every record ----------------------

def test_t11_no_id_finishes_every_record_and_refuses(env, capsys):
    # The type word is there, the ids are not: report=None and only=None, so every record is
    # finished (C-13, the old behaviour), and then cmd_continue refuses the missing id.
    _import(capsys)
    _five_others(env, capsys)

    code, _, err = run(capsys, "continue", "session", "--agent", "opencode")

    assert code == 1, err
    assert "continue 要給一個 session id" in err, err
    assert err.count("補存了中斷的接續") == 5, err
    assert list(paths().pending.glob("*.json")) == []


def test_t11_two_ids_finish_every_record_and_refuse(env, capsys):
    target = _import(capsys)[1]
    _five_others(env, capsys)

    code, _, err = run(capsys, "continue", "session", target, "session-x", "--agent", "opencode")

    assert code == 1, err
    assert "只能給一個 session id" in err, err
    assert err.count("補存了中斷的接續") == 5, err
    assert list(paths().pending.glob("*.json")) == []


def test_t11_no_agent_finishes_every_record_and_refuses(env, capsys):
    _, target, _ = _import(capsys)
    _five_others(env, capsys)

    code, _, err = run(capsys, "continue", "session", target)

    assert code == 1, err
    assert "continue 要給 --agent" in err, err
    assert err.count("補存了中斷的接續") == 5, err
    assert list(paths().pending.glob("*.json")) == []


# ---- report × only combinations (PR-1 review) -----------------------------------------------

def _two_records_one_failing(env, capsys, monkeypatch, failing_index: int):
    """Two other records; _final_write fails for the one at failing_index, the other finishes."""
    a, b = [_other_session(env, capsys, i) for i in range(2)]
    _leave_pending(a, "ses_o0")
    _leave_pending(b, "ses_o1")
    failing = [a, b][failing_index].split(":")[1]
    real = cli._final_write

    def failing_final_write(run_, agent_):
        if run_.record["agora_id"].split(":")[1] == failing:
            raise RuntimeError("boom")
        return real(run_, agent_)
    monkeypatch.setattr(cli, "_final_write", failing_final_write)
    return a, b


def test_report_control_without_only_returns_the_reason(env, capsys, monkeypatch):
    # Control: with no `only`, report=B hands back B's failure, so the next test is not vacuous.
    _, b = _two_records_one_failing(env, capsys, monkeypatch, failing_index=1)
    assert cli.recover_pending(paths(), report=b.split(":")[1]) == "boom"


def test_report_on_a_record_only_skips_returns_none(env, capsys, monkeypatch):
    # report=B but only=A: B is skipped, so there is no reason to report for it.
    a, b = _two_records_one_failing(env, capsys, monkeypatch, failing_index=1)
    a_ulid, b_ulid = a.split(":")[1], b.split(":")[1]
    b_before = _snapshot(paths().pending / f"{b_ulid}.json")
    assert cli.recover_pending(paths(), only=a_ulid, report=b_ulid) is None
    assert _snapshot(paths().pending / f"{b_ulid}.json") == b_before
    assert not (paths().pending / f"{a_ulid}.json").exists()   # A itself was finished


def test_only_without_report_returns_none_and_finishes_only_the_target(env, capsys, monkeypatch):
    a, b = _two_records_one_failing(env, capsys, monkeypatch, failing_index=0)
    a_ulid = a.split(":")[1]
    b_path = paths().pending / f"{b.split(':')[1]}.json"
    b_before = _snapshot(b_path)

    # A is the one that fails: only=A (report=None) finishes nothing of it, returns None.
    assert cli.recover_pending(paths(), only=a_ulid) is None
    assert _snapshot(b_path) == b_before
    assert (paths().pending / f"{a_ulid}.json").exists()


def test_only_and_report_on_the_same_failing_record_returns_its_reason(env, capsys, monkeypatch):
    a, b = _two_records_one_failing(env, capsys, monkeypatch, failing_index=0)
    a_ulid = a.split(":")[1]
    assert cli.recover_pending(paths(), only=a_ulid, report=a_ulid) == "boom"
    assert (paths().pending / f"{a_ulid}.json").exists()


# ---- N-5 (T-9): this process's listings, with uploads in the background -------------------

def test_t9_open_lists_nothing_in_this_process_with_background_uploads(env, capsys, monkeypatch, clean_subprocesses):
    _, target, _ = _import(capsys)
    _five_others(env, capsys)
    monkeypatch.delenv("AGORA_UPLOAD")          # production: uploads run in a detached process

    seen: list[list[str]] = []
    real_run = store.Drive._run

    def counting_run(self, *args, **kwargs):
        seen.append(list(args))
        return real_run(self, *args, **kwargs)
    monkeypatch.setattr(store.Drive, "_run", counting_run)

    code, _, err = _open(capsys, monkeypatch, target)
    assert code == 130, err
    assert Counter(_kind(argv) for argv in seen) == Counter({"directed": 1}), seen

    # Positive control: the same counter sees a whole listing when one is made here, and a finish
    # that really runs here shows up as directed looks. Since PR-2 (C-3) the finish's existence
    # check is a directed look, so a finish no longer makes a whole listing; the control used to
    # rely on that listing (it passed on the pre-PR-2 code). The open assertion above is unchanged.
    seen.clear()
    store.Drive(paths()).list_sessions()
    assert Counter(_kind(argv) for argv in seen)["full"] >= 1, seen
    seen.clear()
    cli.recover_pending(paths())
    assert Counter(_kind(argv) for argv in seen)["directed"] >= 1, seen
    _wait_spawned(clean_subprocesses, "t9 background uploads")


# ---- N-5 (T-10): what `search` costs with the same pending records (S1; measured) -------------

def test_t10_search_with_other_pending_records(env, capsys, calls_log):
    _, target, _ = _import(capsys)
    _five_others(env, capsys)
    (paths().state / "last-sync").write_text(str(time.time()))     # #824: an import no longer leaves the stamp its sync did; search is throttled as before
    counts = _measure(calls_log, lambda: run(capsys, "search", "session"))
    print("\n(t10 search)", dict(counts))
    # S1 / C-7: search finishes all five. PR-2 (C-3): each record's existence check
    # (_lost_in_cloud) is one directed look, not the whole listing it used to be (design 9.7);
    # before that, per record was 3 full + 1 directed + 2 copies. PR-2 (C-2) confirms each
    # finished record with one directed look instead of a whole listing, and (C-3) the update's
    # `ids_after` becomes one `lsjson … --dirs-only` (the ids used to ride on that listing).
    # PR-3 (C-13) then drops the two pre-copy whole listings of that finished update: they are
    # two more looks at the same folder, and its `ids_before` is a second flat listing.
    # Per record now: 0 full + 4 directed (existence, the two pre-copy checks, confirmation)
    # + 2 flat (ids_before, ids_after) + 2 other (the two copies) = 8; five records:
    # directed 20, flat 10, other 10 and no whole listing at all. This pin changes on purpose.
    assert counts == Counter({"directed": 20, "other": 10}), counts   # #1069 C-3: no --dirs-only, the file IDs come with the looks
    assert counts.get("full", 0) == 0, counts
