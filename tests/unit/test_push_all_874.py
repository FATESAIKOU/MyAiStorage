import _guard

"""#874 `agora push session --all`: send everything this machine has not put on Drive yet.

Each contract of design `docs/design-notes/874-outbox-drain.md` §10 (C-874-n) has its tests below, named
`test_c<n>_…`. The commands run in-process (`cli.main`) against the fake rclone; a lock is a real flock,
a signal is a real SIGTERM to this process, and the one place a function is replaced is said where it is
(C-874-9 (a), C-874-10's third case; `drain.run` is wrapped, not replaced, in C-874-9 (d)).
"""

import hashlib
import json
import os
import signal
import threading
import time
from pathlib import Path

import pytest

from agora import background, backoff, cache, cli, drain, fingerprint, outbox_errors, publish, remote_exit, store
from _deadline_744_world import calls, slow          # noqa: F401
from test_upload_batch import env, _stage, _header    # noqa: F401
import test_lease_exit_695 as L
from test_cli_sync import env as sync_env, _import, _record     # noqa: F401  (the fake agent world, for pending records)
from test_cli_sync import paths as sync_paths

NOW = float(int(time.time()))
LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
OFFLINE = "dial tcp: lookup www.googleapis.com: no such host"


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(backoff, "_warned", set())
    monkeypatch.setattr(background, "_said_limited", False)
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.delenv("AGORA_PUSH_DEADLINE_SECONDS", raising=False)
    remote_exit.reset()


def drain_cli(capsys, *extra):
    code = cli.main(["push", "session", "--all", *extra])
    out = capsys.readouterr()
    return code, out.out, out.err


def line(n) -> str:
    return json.dumps({"remaining": n}) + "\n"


def on_drive(env, ulid) -> Path:
    return env / "agora" / "sessions" / ulid


def md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def stage_n(paths, n):
    return [_stage(paths, f"第 {i} 筆") for i in range(n)]


def fail_everything(monkeypatch, message="injected failure"):
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", message)


def open_window(ahead=120.0):
    state = store.Paths.from_env().state
    state.mkdir(parents=True, exist_ok=True)
    rec = {"v": 1, "scope": "default", "next_retry_at": NOW + ahead, "consecutive": 1, "last_at": NOW,
           "last_hint_seconds": None}
    (state / backoff.STATE_FILE).write_text(json.dumps(rec))


# --- C-874-1: input ------------------------------------------------------------------------


@pytest.mark.parametrize("extra", [["--not-exist-upload"], ["--local-only"], ["--remote"], ["--json"]])
def test_c1_a_flag_that_does_not_mix_is_exit_1_with_the_line_and_no_rclone(env, monkeypatch, capsys, extra):
    paths = store.Paths.from_env()
    _stage(paths)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    code, out, err = drain_cli(capsys, *extra)
    assert code == 1, err
    assert out == line(1)
    assert calls(env) == []


def test_c1_an_id_before_the_flag_is_exit_1_with_the_line(env, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    code = cli.main(["push", "session", f"agora:{ulid}", "--all"])
    out = capsys.readouterr()
    assert code == 1, out.err
    assert out.out == line(1)
    assert calls(env) == []


def test_c1_a_bad_deadline_setting_is_exit_1_with_the_line(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _stage(paths)
    monkeypatch.setenv("AGORA_PUSH_DEADLINE_SECONDS", "abc")
    code, out, err = drain_cli(capsys)
    assert code == 1, err
    assert out == line(1)
    assert calls(env) == []


def test_c1_another_action_does_not_take_all(env, capsys):
    code = cli.main(["search", "session", "--all"])
    out = capsys.readouterr()
    assert code == 1
    assert out.out == ""
    assert "不吃 --all" in out.err
    assert calls(env) == []


def test_c1_an_id_after_the_flag_is_not_pinned_but_never_a_drain(env, capsys):
    """argparse alone decides here, and it differs between Python patch releases (exit 2 with an empty
    stdout on 3.12.3; a newer one may let it through to exit 1 with the line): only 'not 0, no rclone'."""
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    try:
        code = cli.main(["push", "session", "--all", f"agora:{ulid}"])
    except SystemExit as e:                     # argparse's own usage error (the line 135 case of the design)
        code = e.code
    capsys.readouterr()
    assert code not in (0, None)
    assert calls(env) == []
    assert (paths.outbox / ulid).is_dir()


# --- C-874-2: everything goes ----------------------------------------------------------------


def test_c2_seventeen_entries_including_done_and_old_all_reach_drive(env, capsys):
    paths = store.Paths.from_env()
    ulids = stage_n(paths, 17)
    (paths.outbox / ulids[3]).rename(paths.outbox / f".done-{ulids[3]}")
    (paths.outbox / ulids[9]).rename(paths.outbox / f".old-{ulids[9]}")
    code, out, err = drain_cli(capsys)
    assert code == 0, err
    assert out == line(0)
    for ulid in ulids:
        assert md5(on_drive(env, ulid) / "session.md") == md5(paths.mirror / ulid / "session.md"), ulid
    assert drain.unsent(paths) == set()


# --- C-874-3: the wait for the lock ----------------------------------------------------------


def test_c3_it_waits_for_the_lock_and_then_sends(env, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    held = store.hold_upload_lock(paths)
    assert held is not None
    timer = threading.Timer(1.0, held.close)
    timer.start()
    try:
        code, out, err = drain_cli(capsys)
    finally:
        timer.join()
        held.close()
    assert code == 0, err
    assert out == line(0)
    assert (on_drive(env, ulid) / "session.md").is_file()


def test_c3_a_lock_held_past_the_deadline_is_11_with_the_entries_left(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    stage_n(paths, 3)
    held = store.hold_upload_lock(paths)
    monkeypatch.setenv("AGORA_PUSH_DEADLINE_SECONDS", "2")
    try:
        code, out, err = drain_cli(capsys)
    finally:
        held.close()
    assert code == 11, err
    assert "agora-deadline push budget_seconds=2" in err
    assert out == line(3)
    assert calls(env) == []
    assert len(store.outbox_ulids(paths)) == 3


# --- C-874-4: the deadline ---------------------------------------------------------------------


def test_c4_a_deadline_that_runs_out_in_a_copy_is_11_with_the_entry_and_no_lock_left(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    slow(monkeypatch, "copy", 30)
    monkeypatch.setenv("AGORA_PUSH_DEADLINE_SECONDS", "2")
    started = time.monotonic()
    code, out, err = drain_cli(capsys)
    assert time.monotonic() - started < 20
    assert code == 11, err
    assert "agora-deadline push budget_seconds=2" in err
    assert out == line(1)
    assert (paths.outbox / ulid).is_dir()
    free = store.hold_upload_lock(paths)
    assert free is not None, "the lock was not let go"
    free.close()


def test_c4_a_swallowed_per_call_timeout_with_the_budget_gone_is_still_11_not_3(env, monkeypatch, capsys):
    """The one call timed out (rclone killed, the batch counts it as a failure of the entry) and the whole
    budget ran out with it: `background.start` answers DEADLINE for this, and so does drain."""
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    slow(monkeypatch, "copy", 30)
    monkeypatch.setenv("FAKE_RCLONE_IGNORE_TERM", "1")            # only KILL stops it: the stop outlasts the budget
    monkeypatch.setattr(store, "TERM_GRACE_SECONDS", 1.5)
    monkeypatch.setenv(store.RCLONE_CALL_TIMEOUT_ENV, "1")
    monkeypatch.setenv("AGORA_PUSH_DEADLINE_SECONDS", "2.5")
    code, out, err = drain_cli(capsys)
    assert code == 11, err
    assert out == line(1)
    assert (paths.outbox / ulid).is_dir()
    free = store.hold_upload_lock(paths)
    assert free is not None
    free.close()


# --- C-874-5: rate limit -----------------------------------------------------------------------


def test_c5_an_open_window_is_12_with_one_marker_and_no_rclone(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _stage(paths)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    open_window()
    code, out, err = drain_cli(capsys)
    assert code == 12, err
    assert err.count("agora-rate-limited push") == 1
    assert out == line(1)
    assert calls(env) == []


def test_c5_a_limit_found_by_the_first_copy_is_12(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    stage_n(paths, 2)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    code, out, err = drain_cli(capsys)
    assert code == 12, err
    assert err.count("agora-rate-limited push") == 1
    assert out == line(2)


@pytest.fixture
def leased(env, monkeypatch, tmp_path):
    """One session on the fake Drive that this machine pulled, and a newer version waiting in its outbox."""
    monkeypatch.setenv("AGORA_NOW", str(L.NOW))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    publish.REFUSED.clear()
    a = L.machine(tmp_path, "a", monkeypatch)
    ulid = L._new(a)
    cache.pull(a, [ulid], {})
    folder = store.stage(a, store.Index(a).header(ulid), "## user\n新版\n", b'{"x": 3}', update=True)
    store.remember(a, folder)
    return a, ulid


# --- C-874-6: offline --------------------------------------------------------------------------


def test_c6_an_offline_batch_is_13_without_the_per_id_marker(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    stage_n(paths, 2)
    fail_everything(monkeypatch, OFFLINE)
    code, out, err = drain_cli(capsys)
    assert code == 13, err
    assert "agora-remote-offline" not in err
    assert out == line(2)


def test_c6_another_failure_is_3(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    stage_n(paths, 2)
    fail_everything(monkeypatch)
    code, out, err = drain_cli(capsys)
    assert code == 3, err
    assert out == line(2)


def test_c6_an_offline_record_from_before_this_run_is_not_this_runs_offline(leased, env, capsys):
    """The old record stays (a lease-refused id is not rewritten by the batch); only a record made at or
    after this run's start counts. Were it counted, this would be 13; the refusal makes it 7."""
    a, ulid = leased
    L._write_lease(env, ulid, L.OTHER, L.NOW + 300)
    outbox_errors.write(a.state, {ulid: {"kind": "offline", "at": L.NOW - 100}})
    code, out, err = drain_cli(capsys)
    assert code == 7, err
    assert f"agora-lease-conflict agora:{ulid}" in err


# --- C-874-7: the lease --------------------------------------------------------------------------


def test_c7_another_owners_valid_lease_is_7_occupied_and_the_entry_stays(leased, env, capsys):
    a, ulid = leased
    L._write_lease(env, ulid, L.OTHER, L.NOW + 300)
    code, out, err = drain_cli(capsys)
    assert code == 7, err
    lines = err.splitlines()
    at = lines.index(f"agora-lease-conflict agora:{ulid}")
    assert json.loads(lines[at + 1]) == {"id": f"agora:{ulid}", "code": "occupied"}
    n = json.loads(out)["remaining"]
    assert n >= 1
    assert (a.outbox / ulid).is_dir()


def test_c7_the_same_owner_and_host_sends_and_keeps_the_lease(leased, env, capsys):
    a, ulid = leased
    L._write_lease(env, ulid, L.ME, L.NOW + 300)
    code, out, err = drain_cli(capsys)
    assert code == 0, err
    assert out == line(0)
    assert json.loads((on_drive(env, ulid) / "lease.json").read_text())["owner_id"] == L.ME


def test_c7_no_identity_with_a_lease_is_8(leased, env, monkeypatch, capsys, tmp_path):
    a, ulid = leased
    L._write_lease(env, ulid, L.OTHER, L.NOW + 300)
    monkeypatch.delenv("ANGAREION_IDENTITY", raising=False)
    code, out, err = drain_cli(capsys)
    assert code == 8, err
    assert f"agora-lease-unverified agora:{ulid}" in err
    assert json.loads(out)["remaining"] >= 1


def test_c7_no_lease_and_no_identity_is_0(env, monkeypatch, capsys):
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.delenv("ANGAREION_IDENTITY", raising=False)
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    code, out, err = drain_cli(capsys)
    assert code == 0, err
    assert out == line(0)
    assert (on_drive(env, ulid) / "session.md").is_file()


# --- C-874-8: what `remaining` counts -------------------------------------------------------------


def _fill_state(paths):
    """U1 outbox, U2 `.done-`, U3 F1 (`.old-` and `.tmp-/session.md`), U4 trash queue, U5 pending (and U1's
    pending, a duplicate), U6 outbox/.bad, U7 pending/.bad, a non-ULID name in outbox/.bad, a stray file in the queue."""
    u1, u2 = _stage(paths, "u1"), _stage(paths, "u2")
    (paths.outbox / u2).rename(paths.outbox / f".done-{u2}")
    u3 = "01HZ0000000000000000000003"
    (paths.outbox / f".old-{u3}").mkdir()
    (paths.outbox / f".tmp-{u3}").mkdir()
    (paths.outbox / f".tmp-{u3}" / "session.md").write_text("newest", encoding="utf-8")
    u4, u5, u6, u7 = (f"01HZ000000000000000000000{i}" for i in (4, 5, 6, 7))
    paths.trash_queue.mkdir(parents=True)
    (paths.trash_queue / u4).write_text("")
    (paths.trash_queue / "x.tmp").write_text("")
    paths.pending.mkdir()
    (paths.pending / f"{u1}.json").write_text("{}")
    (paths.pending / f"{u5}.json").write_text("{}")
    (paths.outbox / ".bad" / u6).mkdir(parents=True)
    (paths.outbox / ".bad" / "manual-copy").mkdir()
    (paths.pending / ".bad").mkdir()
    (paths.pending / ".bad" / f"{u7}.json").write_text("{}")
    return u1, u2, u3, u4, u5, u6, u7


def test_c8_remaining_is_the_union_of_the_five_sources_and_it_renames_nothing(env):
    paths = store.Paths.from_env()
    u1, u2, u3, u4, u5, u6, u7 = _fill_state(paths)
    before = sorted(p.name for p in paths.outbox.iterdir())
    assert drain.unsent(paths) == {u1, u2, u3, u4, u5, u6, u7, "manual-copy"}
    assert drain.remaining(paths) == 8
    assert sorted(p.name for p in paths.outbox.iterdir()) == before
    assert (paths.outbox / f".done-{u2}").is_dir() and (paths.outbox / f".old-{u3}").is_dir()


def test_c8_a_run_that_sends_nothing_reports_the_same_count_on_the_line(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    u1 = _stage(paths, "u1")
    u3 = "01HZ0000000000000000000003"
    (paths.outbox / f".old-{u3}").mkdir()
    (paths.outbox / f".tmp-{u3}").mkdir()
    (paths.outbox / f".tmp-{u3}" / "session.md").write_text("newest", encoding="utf-8")
    (paths.outbox / ".bad" / "01HZ0000000000000000000006").mkdir(parents=True)
    (paths.outbox / ".bad" / "manual-copy").mkdir()
    paths.trash_queue.mkdir()
    (paths.trash_queue / "x.tmp").write_text("")
    fail_everything(monkeypatch)
    code, out, err = drain_cli(capsys)
    assert code == 3, err
    assert out == line(4)               # u1, the F1 remnant, the .bad one and manual-copy; x.tmp is not a session


# --- C-874-9: exit 0 if and only if nothing remains --------------------------------------------------


def test_c9a_an_empty_state_is_0_whatever_the_run_said(env, monkeypatch, capsys):
    """`drain.run` is replaced on purpose: this is the closing rule, not the drain."""
    store.Paths.from_env().state.mkdir(parents=True)

    def expired(*a, **kw):
        raise store.DeadlineExceeded("expired", op="等鎖", budget=240, elapsed=240)
    monkeypatch.setattr(drain, "run", expired)
    code, out, err = drain_cli(capsys)
    assert code == 0, err
    assert out == line(0)


def test_c9b_a_session_that_stays_on_the_outbox_is_3(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "session.md")            # the session.md copy fails, the entry stays
    code, out, err = drain_cli(capsys)
    assert code == 3, err
    assert out == line(1)
    assert (paths.outbox / ulid).is_dir()


def test_c9c_a_pending_record_held_by_somebody_is_3(env, capsys):
    import fcntl
    paths = store.Paths.from_env()
    paths.pending.mkdir(parents=True)
    path = paths.pending / "01HZ0000000000000000000005.json"
    path.write_text("{}")
    with open(path) as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        code, out, err = drain_cli(capsys)
    assert code == 3, err
    assert out == line(1)


def test_c9d_a_foreign_background_uploader_does_not_make_a_clean_drain_a_7(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    real = drain.run

    def with_a_mismatch(*a, **kw):          # what `background.start` records when the uploader is somebody else's
        publish.OWNER_MISMATCH[ulid] = "other-owner"
        return real(*a, **kw)
    monkeypatch.setattr(drain, "run", with_a_mismatch)
    code, out, err = drain_cli(capsys)
    assert code == 0, err
    assert out == line(0)
    assert "agora-uploader-owner" in err        # the marker is said all the same; 0 is what counts


def test_c9e_an_entry_the_run_moves_to_bad_is_3_not_0(env, capsys):
    paths = store.Paths.from_env()
    good = _stage(paths)
    bad = "01HZ0000000000000000000009"
    (paths.outbox / bad).mkdir()
    (paths.outbox / bad / "session.md").write_text("no header here", encoding="utf-8")
    code, out, err = drain_cli(capsys)
    assert (on_drive(env, good) / "session.md").is_file()
    assert (paths.outbox / ".bad" / bad).is_dir(), err
    assert code == 3, err
    assert json.loads(out)["remaining"] >= 1


def test_c9_exit_after_is_the_rule_table():
    assert [drain.exit_after(rc, 0) for rc in (0, 1, 2, 3, 7, 11, 12, 13, 143)] == [0, 1, 0, 0, 0, 0, 0, 0, 0]
    assert [drain.exit_after(rc, 2) for rc in (0, 1, 2, 3, 7, 11, 12, 13, 143)] == [3, 1, 2, 3, 7, 11, 12, 13, 143]
    assert [drain.exit_after(rc, None) for rc in (0, 1, 2, 3, 143)] == [2, 1, 2, 3, 143]


# --- C-874-10: exactly one line on stdout --------------------------------------------------------------


def test_c10_finishing_an_interrupted_continue_adds_nothing_to_stdout(sync_env, capsys, monkeypatch):
    code = cli.main(["import", "session", "--external-session-id", "ses_a", "--agent", "opencode"])
    a = capsys.readouterr().out.strip()
    assert code == 0
    sync_paths().pending.mkdir(parents=True, exist_ok=True)
    (sync_paths().pending / f"{a.split(':')[1]}.json").write_text(json.dumps(_record(a), ensure_ascii=False), encoding="utf-8")
    code, out, err = drain_cli(capsys)
    assert out == line(0), (out, err)
    assert code == 0, err
    assert "補存了中斷的接續" in err


def test_c10_a_stray_print_before_the_drain_stays_off_stdout(env, monkeypatch, capsys):
    """stdout is stderr from the moment `--all` is parsed: whatever a step before the drain prints plainly
    (`store.take_notices` is wrapped here, it still answers) cannot reach the one line."""
    paths = store.Paths.from_env()
    _stage(paths)
    real = store.take_notices

    def noisy(p):
        print("stray line from the preamble")
        return real(p)
    monkeypatch.setattr(store, "take_notices", noisy)
    code, out, err = drain_cli(capsys)
    assert code == 0, err
    assert out == line(0)
    assert "stray line from the preamble" in err


def test_c10_a_term_during_the_drain_is_143_with_one_line(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _stage(paths)
    slow(monkeypatch, "copy", 30)
    timer = threading.Timer(1.0, os.kill, (os.getpid(), signal.SIGTERM))
    timer.start()
    try:
        code, out, err = drain_cli(capsys)
    finally:
        timer.cancel()
    assert code == 143, err
    assert out == line(1)
    assert (paths.outbox / ulid).is_dir()
    assert signal.getsignal(signal.SIGTERM) != cli._terminate_push


def test_c10_a_term_inside_the_closing_does_not_cut_it(env, monkeypatch, capsys):
    """`drain.remaining` is wrapped (it still answers): the TERM lands while the closing line is made."""
    paths = store.Paths.from_env()
    _stage(paths)
    fail_everything(monkeypatch)
    real = drain.remaining

    def remaining_with_a_term(p):
        os.kill(os.getpid(), signal.SIGTERM)
        return real(p)
    monkeypatch.setattr(drain, "remaining", remaining_with_a_term)
    code, out, err = drain_cli(capsys)
    assert out == line(1)
    assert code == 3, err           # the run's own 3 stands: the TERM came after it was over


# --- C-874-11: null ---------------------------------------------------------------------------------


def test_c11_a_state_directory_that_is_not_there_is_exit_2_with_null_and_is_not_made(env, monkeypatch, capsys, tmp_path):
    missing = tmp_path / "no" / "such" / "state"
    monkeypatch.setenv("AGORA_STATE_DIR", str(missing))
    code, out, err = drain_cli(capsys)
    assert code == 2, err
    assert out == '{"remaining": null}\n'
    assert str(missing) in err
    assert calls(env) == []
    assert not missing.exists() and not missing.parent.exists()


# --- C-874-12: the trash queue and a pending record --------------------------------------------------


def test_c12_a_queued_trash_and_an_unheld_pending_record_are_both_done(sync_env, capsys):
    code = cli.main(["import", "session", "--external-session-id", "ses_a", "--agent", "opencode"])
    a = capsys.readouterr().out.strip()
    assert code == 0
    sync_env.sessions["ses_b"] = ["別的問題", "別的回答"]
    code = cli.main(["import", "session", "--external-session-id", "ses_b", "--agent", "opencode"])
    b = capsys.readouterr().out.strip().split(":")[1]
    assert code == 0
    p = sync_paths()
    remote = Path(os.environ["FAKE_REMOTE"])
    assert (remote / "agora" / "sessions" / b / "session.md").is_file()
    p.trash_queue.mkdir(parents=True, exist_ok=True)
    (p.trash_queue / b).write_text("")
    p.pending.mkdir(parents=True, exist_ok=True)
    (p.pending / f"{a.split(':')[1]}.json").write_text(json.dumps(_record(a), ensure_ascii=False), encoding="utf-8")
    code, out, err = drain_cli(capsys)
    assert code == 0, err
    assert out == line(0)
    assert not (remote / "agora" / "sessions" / b).exists()
    assert drain.unsent(p) == set()


# --- C-874-13: capabilities and the registered tests ----------------------------------------------------


def test_c13_the_capability_is_declared_and_the_version_only_grows():
    payload = fingerprint.capabilities_payload()
    assert payload["cli"]["push_all_flag"] is True
    assert payload["capabilities"]["version"] >= 19


def test_c13_the_two_registered_test_files_carry_the_874_entries():
    here = Path(__file__).resolve().parent
    caps = (here / "test_import_session_826.py").read_text(encoding="utf-8")
    assert '"push_all_flag": True' in caps
    sites = (here / "test_remote_stop_sites_744.py").read_text(encoding="utf-8")
    assert '("drain.py", "run")' in sites and '("cache.py", "wait_upload_lock")' in sites


# --- C-874-14: README ---------------------------------------------------------------------------------------


def _readme_section() -> str:
    text = (Path(cli.__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
    start = text.index("\n### push session --all（#874）\n")
    end = text.find("\n### ", start + 1)
    return text[start:end if end != -1 else len(text)]


@pytest.mark.parametrize("needle", [
    "push session --all", '{"remaining"', "remaining", "`.bad`", "agora-uploader-owner", "occupied", "stale-base",
    "不印 `agora-remote-offline`", "argparse", "AGORA_LEASE_OWNER", "AGORA_LEASE_HOST", "docker exec",
    "舊格式", ".old-", "指到對的 state", "push_all_flag",
])
def test_c14_the_readme_says(needle):
    assert needle in _readme_section()
