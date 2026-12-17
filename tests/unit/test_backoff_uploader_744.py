"""#744 PR-C0: what the back-off window does to the uploader and to the commands that save (C-54, C-55,
C-58, C-60). The fake rclone limits (or merely fails) the calls; `AGORA_NOW` is the clock.

C0 reads the exit codes of the contracts as "the same as today": no new exit code, no marker line.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import subprocess
import time

import pytest

from agora import background, backoff, cli, lease, outbox_errors, publish, store
from _deadline_744_world import calls, tree
from test_background import _header, _lock_is_free, _purges, _queued, _staged, _wait_until, env  # noqa: F401
from test_lease_owner_728 import A, B, _hold, _rec
from test_lease_cli import fake_drive

LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
NOW = float(int(time.time()))
SAID = "遠端限流中，這筆留在 outbox"        # what `background.start` says when it starts nothing


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(backoff, "_warned", set())
    monkeypatch.setattr(background, "_said_limited", False)
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    publish.OWNER_MISMATCH.clear()


def pin(monkeypatch, t: float = NOW) -> None:
    monkeypatch.setenv("AGORA_NOW", str(t))


def open_window(ahead: float = 120.0, *, now: float = NOW, consecutive: int = 1) -> dict:
    state = store.Paths.from_env().state
    state.mkdir(parents=True, exist_ok=True)
    rec = {"v": 1, "scope": "default", "next_retry_at": now + ahead, "consecutive": consecutive, "last_at": now,
           "last_hint_seconds": None}
    (state / backoff.STATE_FILE).write_text(json.dumps(rec))
    return rec


def record() -> dict:
    return json.loads((store.Paths.from_env().state / backoff.STATE_FILE).read_text())


def has_record() -> bool:
    return (store.Paths.from_env().state / backoff.STATE_FILE).exists()


def fail_with(monkeypatch, needle: str, message: str = LIMIT) -> None:
    monkeypatch.setenv("FAKE_RCLONE_FAIL", needle)
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", message)


def clear_failures(monkeypatch) -> None:
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    monkeypatch.delenv("FAKE_RCLONE_FAIL_MESSAGE", raising=False)


def count(env) -> int:
    return len(calls(env))


def failures(paths) -> dict | None:
    """What `outbox-errors.json` says, as `{ULID: kind}` (`None`: no such file); the time is left out, it is the clock's."""
    path = paths.state / outbox_errors.FILE
    if not path.exists():
        return None
    return {u: e["kind"] for u, e in json.loads(path.read_text(encoding="utf-8"))["entries"].items()}


def snapshot(paths, env) -> dict:
    """Everything this machine and the fake Drive hold, apart from the back-off files themselves, the
    uploader's own log and lock, the results file (a run that sent nothing still reports "waiting") and
    `outbox-errors.json` (C-49: a batch that stopped records its kind there; `failures` says what it holds)."""
    return {"outbox": tree(paths.outbox), "mirror": tree(paths.mirror), "trash": tree(paths.trash_queue),
            "state": {k: v for k, v in tree(paths.state).items() if not k.startswith(("rate-state.", "upload.", "publish-results", "outbox-errors"))},
            "drive": tree(env / "agora")}


def said(err: str) -> list[str]:
    """The uploader's own line (C-54), not the `RateLimited` text other messages quote."""
    return [line for line in err.splitlines() if line.startswith("[agora] 遠端限流中，到 ")]


# ---- C-54: the uploader ends inside the window ----------------------------------------------------

def test_c54_a_limit_that_opens_mid_run_ends_the_run_and_says_so_once(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    ulid = _staged(paths)
    fail_with(monkeypatch, "copy")                      # the batch upload is what Drive limits
    before = snapshot(paths, env)
    assert background.run(paths, notices=True) == 0     # the return value is what it always was
    err = capsys.readouterr().err
    assert len(said(err)) == 1 and "剩下 1 筆留在 outbox" in said(err)[0]
    assert snapshot(paths, env) == before and (paths.outbox / ulid).is_dir()
    assert failures(paths) == {ulid: "rate-limited"}    # the one thing it changed, and it says why the entry waits
    assert has_record() and _lock_is_free(paths)        # the lock is let go with the owner line cleared
    assert (paths.state / "upload.lock").read_text() == ""


def test_c54_inside_a_window_the_run_makes_no_call_at_all(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    _staged(paths)
    pin(monkeypatch)
    open_window()
    assert background.run(paths, notices=True) == 0
    assert count(env) == 0 if (env.parent / "calls.log").exists() else True
    err = capsys.readouterr().err
    assert len(said(err)) == 1 and "到 " in said(err)[0] and said(err)[0].count("Z") == 1
    assert not (paths.state / "upload.lock").read_bytes()


def test_c54_a_detached_uploader_that_is_limited_writes_one_line_to_upload_log(env, monkeypatch):
    paths = store.Paths.from_env()
    _staged(paths)
    pin(monkeypatch)
    fail_with(monkeypatch, "copy")
    assert background.start(paths) == background.STARTED               # no window yet: it starts, and meets the limit
    _wait_until(lambda p: _lock_is_free(p) and "背景上傳結束" in (p.state / "upload.log").read_text(encoding="utf-8"), paths)
    log = (paths.state / "upload.log").read_text(encoding="utf-8")
    assert len(said(log)) == 1, log
    assert len(store.waiting_ulids(paths)) == 1                          # the entry is still in the outbox


def test_c54_after_the_window_the_next_start_uploads_everything(env, monkeypatch):
    paths = store.Paths.from_env()
    _staged(paths)
    pin(monkeypatch)
    fail_with(monkeypatch, "copy")
    assert background.run(paths) == 0 and store.waiting_ulids(paths)
    clear_failures(monkeypatch)
    pin(monkeypatch, record()["write_not_before"] + 1)                  # C-71: a write waits one base longer
    assert background.start(paths) == background.STARTED
    _wait_until(lambda p: not store.waiting_ulids(p) and _lock_is_free(p), paths)
    assert not has_record()                              # the call that started after the window and worked cleared it


def test_c54_the_trash_queue_stops_at_the_first_limit_and_keeps_the_rest_quiet(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    queued = _queued(paths, 3)
    (env.parent / "calls.log").unlink(missing_ok=True)
    pin(monkeypatch)
    fail_with(monkeypatch, "purge")
    capsys.readouterr()
    with pytest.raises(store.RateLimited):          # C1c (C-70 ⑤): the stop leaves; `background.run` ends the run with it
        background.process_trash_queue(paths, store.Drive(paths))
    err = capsys.readouterr().err
    assert err.count("移到 Drive 垃圾桶失敗") == 0                    # nobody says "failed": the limited one and the rest all wait
    assert len(_purges(env)) == 1
    assert store.queued_for_trash(paths) == set(queued)
    assert has_record()


def test_c54_a_trash_queue_meets_a_closed_window_with_no_call_and_no_word(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    queued = _queued(paths, 2)
    (env.parent / "calls.log").unlink(missing_ok=True)
    pin(monkeypatch)
    open_window()
    capsys.readouterr()
    background.process_trash_queue(paths, store.Drive(paths))
    assert capsys.readouterr().err == "" and not (env.parent / "calls.log").exists()
    assert store.queued_for_trash(paths) == set(queued)


def test_c54_the_upload_lock_is_free_for_another_process_after_the_run(env, monkeypatch):
    paths = store.Paths.from_env()
    _staged(paths)
    fail_with(monkeypatch, "copy")
    assert background.run(paths) == 0
    lock = store.hold_upload_lock(paths)
    assert lock is not None
    lock.close()


# ---- C-55: the window changes nothing but the number of calls ----------------------------------------

def _outbox_world(env, monkeypatch):
    """An outbox with an update and a new session, and a queued delete: all waiting for Drive."""
    paths = store.Paths.from_env()
    hdr = _header(title="更新")
    store.remember(paths, store.stage(paths, hdr, "## user\n第一版\n", b'{"x": 1}'))
    (gone,) = _queued(paths, 1)            # uploads the first version too, and queues `gone` for the trash
    assert not store.waiting_ulids(paths)
    updated = hdr["id"].split(":")[1]
    store.remember(paths, store.stage(paths, hdr, "## user\n第二版\n", b'{"x": 2}', update=True))
    new = _staged(paths)
    assert store.outbox_ulids(paths) == {updated, new}
    return paths, gone, {updated, new}


def _send(monkeypatch, capsys, pending):
    """What the next command does about the outbox (inline), and `agora push session` for the ids in it."""
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    paths = store.Paths.from_env()
    state = background.start(paths)
    capsys.readouterr()
    code = cli.main(["push", "session", *sorted(f"agora:{u}" for u in pending)])
    out = capsys.readouterr()
    return state, code, out.err


def test_c55_a_window_makes_no_call_and_changes_nothing_and_the_exit_code_is_the_plain_failure_one(env, monkeypatch, capsys):
    paths, gone, pending = _outbox_world(env, monkeypatch)
    pin(monkeypatch)
    before = snapshot(paths, env)
    # (1) what a plain failure of every call does today
    fail_with(monkeypatch, "--config", "injected failure")
    plain = _send(monkeypatch, capsys, pending)
    assert not has_record() and snapshot(paths, env) == before
    assert failures(paths) == {p: "other" for p in pending}                 # a plain failure: the kind is `other`
    assert plain[0] == background.FAILED
    # (2) Drive limits every call: the first one is recorded, the answers are the same
    fail_with(monkeypatch, "--config")
    limited = _send(monkeypatch, capsys, pending)
    assert has_record() and snapshot(paths, env) == before
    assert failures(paths) == {p: "rate-limited" for p in pending}
    # C1c (C-72, C-33 (D)): the inline upload that did not get through because of a window says so
    # (RATE_LIMITED, still exit-3 material for `_uploaded`), and `push` stops with 12 - C0 answered FAILED and 2
    assert limited[:2] == (background.RATE_LIMITED, cli.EXIT_RATE_LIMITED), (plain, limited)
    # (3) inside the window: no rclone is started at all, and nothing but the back-off files is touched
    n = count(env)
    clear_failures(monkeypatch)
    inside = _send(monkeypatch, capsys, pending)
    assert count(env) == n and snapshot(paths, env) == before
    assert failures(paths) == {p: "rate-limited" for p in pending}          # inside the window it is still the same kind
    assert inside[:2] == limited[:2], (limited, inside)
    assert store.outbox_ulids(paths) == pending and store.queued_for_trash(paths) == {gone}      # no ULID was minted or lost


def test_c55_upload_batch_alone_in_a_window_does_nothing(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = _staged(paths)
    pin(monkeypatch)
    open_window()
    before = snapshot(paths, env)
    calls_before = (env.parent / "calls.log").exists()
    with pytest.raises(store.RateLimited):         # C1c (C-35 (c)): the batch stops with the stop, it does not swallow it
        store.upload_batch(store.Drive(paths), paths)
    assert snapshot(paths, env) == before
    assert failures(paths) == {ulid: "rate-limited"}
    assert (env.parent / "calls.log").exists() == calls_before


# ---- C-58: `agora lease` is not gated ---------------------------------------------------------------

LEASE_NOW = 1_000_000.0


def _lease_window(ahead=120.0):
    return open_window(ahead, now=LEASE_NOW)


def _calls_in(folder):
    log = folder.parents[3] / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def test_c58_lease_acquire_still_calls_drive_inside_the_window_and_show_does_not(monkeypatch, tmp_path, capsys):
    folder = fake_drive(monkeypatch, tmp_path)
    _lease_window()
    n = len(_calls_in(folder))
    assert cli.main(["lease", "acquire", "--session", folder.name, "--json"]) == 0
    assert len(_calls_in(folder)) > n and (folder / "lease.json").exists()
    assert has_record()                                 # a success inside the window does not clear it
    capsys.readouterr()
    n = len(_calls_in(folder))
    code = cli.main(["show", "session", f"agora:{folder.name}", "--remote"])
    assert code != 0 and len(_calls_in(folder)) == n    # the same window blocks every other command


def test_c58_a_limited_lease_renew_extends_the_window(monkeypatch, tmp_path, capsys):
    folder = fake_drive(monkeypatch, tmp_path)
    assert cli.main(["lease", "acquire", "--session", folder.name, "--json"]) == 0
    capsys.readouterr()
    rec = _lease_window(5)
    monkeypatch.setenv("AGORA_NOW", str(LEASE_NOW + 3))
    fail_with(monkeypatch, "--config")
    cli.main(["lease", "renew", "--session", folder.name, "--json"])
    after = record()
    assert after["consecutive"] == 2 and after["next_retry_at"] > rec["next_retry_at"]


def test_c58_five_ids_limited_in_one_command_are_one_wave(monkeypatch, tmp_path, capsys):
    folder = fake_drive(monkeypatch, tmp_path)
    fail_with(monkeypatch, "--config")
    ids = ["01ARZ3NDEKTSV4RRFFQ69G5F%02d" % n for n in range(10, 15)]
    cli.main(["lease", "inspect", "--sessions", *ids, "--json"])
    assert len(_calls_in(folder)) >= 5                  # every id was really asked: nothing was gated
    assert record()["consecutive"] == 1


def test_c58_a_bypassing_drive_is_one_wave_for_its_whole_life(env, monkeypatch):
    """Its `started_at` is the moment the Drive was made, so limits seen later by the same Drive do not escalate;
    an ordinary Drive in the same situation does (control)."""
    fail_with(monkeypatch, "--config")
    paths = store.Paths.from_env()
    for bypass, want in ((True, 1), (False, 3)):
        (paths.state / backoff.STATE_FILE).unlink(missing_ok=True)
        pin(monkeypatch)
        drive = store.Drive(paths, bypass_backoff=bypass)
        drive.settings = {"folders": {"agora": "agora"}}
        for step in range(3):
            pin(monkeypatch, record()["next_retry_at"] + 1 if has_record() else NOW)    # always past any window
            with pytest.raises(store.RateLimited):
                drive._run("lsjson", "gdrive:sessions")
        assert record()["consecutive"] == want, bypass


def test_c58_the_uploaders_own_lease_look_is_gated(monkeypatch, tmp_path):
    folder = fake_drive(monkeypatch, tmp_path)
    _lease_window()
    n = len(_calls_in(folder))
    service = lease.Leases(store.Drive(store.Paths.from_env()))          # a Drive that does not bypass
    with pytest.raises(store.RateLimited):         # C1c (C-40): the stop goes on to the uploader (entry `waiting`), no "unknown" row
        service.inspect(folder.name)
    assert len(_calls_in(folder)) == n


# ---- C-60: a save inside the window starts no uploader and answers as it always did ----------------------

@pytest.fixture
def spawned(monkeypatch):
    seen = []

    def popen(*a, **k):
        seen.append(a)
        raise AssertionError("an uploader was started inside the window")
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    return seen


def test_c60_start_in_a_window_returns_rate_limited_and_spawns_nothing(env, monkeypatch, spawned, capsys):
    paths = store.Paths.from_env()
    _staged(paths)
    pin(monkeypatch)
    open_window()
    assert background.start(paths) == background.RATE_LIMITED
    assert background.start(paths) == background.RATE_LIMITED
    err = capsys.readouterr().err
    assert err.count(SAID) == 1 and "之後的下一個指令會送" in err        # said once per process, however many saves
    assert spawned == [] and len(store.waiting_ulids(paths)) == 1


def test_c60_after_the_window_start_spawns_again(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    pin(monkeypatch)
    rec = open_window(60)
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    assert background.start(paths) == background.RATE_LIMITED
    pin(monkeypatch, rec["next_retry_at"] + 1)
    _staged(paths)
    assert background.start(paths) == background.STARTED
    _wait_until(lambda p: not store.waiting_ulids(p) and _lock_is_free(p), paths)


def test_c60_another_owners_uploader_is_still_owner_mismatch_inside_the_window(env, monkeypatch, spawned):
    paths = store.Paths.from_env()
    pin(monkeypatch)
    open_window()
    monkeypatch.setenv("AGORA_LEASE_OWNER", B)
    lock = _hold(paths, _rec(A))
    try:
        assert background.start(paths) == background.OWNER_MISMATCH
    finally:
        lock.close()


def test_c60_inline_in_a_window_answers_rate_limited(env, monkeypatch):
    """C-72: an inline run that stopped at a window is RATE_LIMITED (it was FAILED in C0); `_uploaded` makes it exit 3."""
    paths = store.Paths.from_env()
    _staged(paths)
    pin(monkeypatch)
    open_window()
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    assert background.start(paths) == background.RATE_LIMITED


def test_c60_a_save_in_the_window_exits_zero_with_the_id_and_one_line(env, monkeypatch, spawned, capsys):
    from test_cli import FakeAgent, in_process_start_child  # noqa: F401
    agent = FakeAgent()
    monkeypatch.setattr(cli, "load_agent", lambda name: agent)
    monkeypatch.setattr(cli, "_start_child", in_process_start_child)
    pin(monkeypatch)
    open_window()
    code = cli.main(["import", "session", "--external-session-id", "ses_a", "--agent", "opencode"])
    out = capsys.readouterr()
    assert code == 0 and out.out.strip().startswith("agora:"), out.err
    assert out.err.count(SAID) == 1 and spawned == []
    assert len(store.outbox_ulids(store.Paths.from_env())) == 1


def test_c60_inline_import_in_the_window_is_exit_3_as_today(env, monkeypatch, capsys):
    from test_cli import FakeAgent, in_process_start_child
    monkeypatch.setattr(cli, "load_agent", lambda name: FakeAgent())
    monkeypatch.setattr(cli, "_start_child", in_process_start_child)
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    pin(monkeypatch)
    open_window()
    code = cli.main(["import", "session", "--external-session-id", "ses_a", "--agent", "opencode"])
    assert code == cli.EXIT_IN_OUTBOX == 3
