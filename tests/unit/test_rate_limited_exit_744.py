import _guard

"""#744 PR-C1c "限流＝12" (design `744-backoff-status.md`, 重新核對 §3 and the C-33 / C-34 / C-72 / C-73 rows).

`RateLimited` is a `RemoteStop` now, so the places that let a `DeadlineExceeded` out let it out too, and the
command layer answers it: exit 12 and one `agora-rate-limited <op> [<id> ]next=… retry_after_seconds=…` line.
Every test name starts with the contract it holds. The two sources of a limit are both used: a back-off
window that is already open (`open_window`, zero rclone calls) and a call that is limited right now
(`FAKE_RCLONE_FAIL` + the 429 words). The clock is `AGORA_NOW`; nothing here sleeps."""

import json
import math
import re
import time
from pathlib import Path

import pytest

from agora import background, backoff, cache, cli, exit_codes, fingerprint, lease, publish, publish_results
from agora import remote_exit, session_writeback, store
from agora.agents.base import Exported
from _deadline_744_world import calls, machine_state, marker_lines, run, tree, world, env  # noqa: F401
from _round_seam import in_process_round_child, in_process_start_child
from test_cli import FakeAgent
from test_cli_sync import SyncAgent, _continue, _import, on_drive, paths as sync_paths
from test_import_session_826 import E1, w  # noqa: F401

LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
NOW = float(int(time.time()))
ULID_X = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
RATE_RE = re.compile(r"^agora-rate-limited (show|show-remote|sync|presync|presync-strict|search-strict|lease|upload|"
                     r"import-session|push) (agora:[0-9A-Z]{26} )?next=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ "
                     r"retry_after_seconds=\d+$")


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(backoff, "_warned", set())
    monkeypatch.setattr(background, "_said_limited", False)
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    publish.REFUSED.clear()
    publish.OWNER_MISMATCH.clear()
    remote_exit.reset()


@pytest.fixture
def drive_dirs(env):
    (env / "agora" / "sessions").mkdir(parents=True, exist_ok=True)       # the folders a real Drive would have
    return env


def snap(paths) -> dict:
    """Everything this machine keeps, hashed, except the back-off files a limit writes by design (C-27)."""
    out = machine_state(paths)
    out["state"] = {k: v for k, v in out["state"].items() if not k.startswith("rate-state.")}
    return out


def open_window(ahead: float = 120.0, *, consecutive: int = 1) -> dict:
    """The gate source: a record whose window is open; no rclone is started while it is."""
    state = store.Paths.from_env().state
    state.mkdir(parents=True, exist_ok=True)
    rec = {"v": 1, "scope": "default", "next_retry_at": NOW + ahead, "consecutive": consecutive, "last_at": NOW,
           "last_hint_seconds": None}
    (state / backoff.STATE_FILE).write_text(json.dumps(rec))
    return rec


def limit(monkeypatch, needle: str = "--config", message: str = LIMIT) -> None:
    """The fresh source: every call whose arguments contain `needle` is limited by Drive."""
    monkeypatch.setenv("FAKE_RCLONE_FAIL", needle)
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", message)


def record() -> dict:
    return json.loads((store.Paths.from_env().state / backoff.STATE_FILE).read_text())


def rate_lines(err: str) -> list[str]:
    return [l for l in err.splitlines() if l.startswith("agora-rate-limited")]


def one_marker(err: str, op: str, agora_id: str | None = None, kind: str = "read") -> str:
    """C-32/C-73: exactly one `agora-rate-limited` line, in the C-32 shape, naming `op` (and the id), with the
    timer of the record that the blocked call's `kind` waits for (C-75: a read `next_retry_at`, a write
    `write_not_before`, a C0 record without it: `next_retry_at`) and nothing of rclone; and it is the first
    machine line of the run."""
    lines = rate_lines(err)
    assert len(lines) == 1, err
    line = lines[0]
    assert RATE_RE.match(line), line
    assert line.startswith(f"agora-rate-limited {op} " + (f"{agora_id} " if agora_id else "")), line
    assert "rclone" not in line.lower() and "429" not in line.split(" next=")[1]
    stamp = line.split(" next=")[1].split(" ")[0]
    rec = record()
    timer = rec.get("write_not_before", rec["next_retry_at"]) if kind == "write" else rec["next_retry_at"]
    assert stamp == backoff.utc_stamp(timer)                                      # rounded up, as the record says
    assert next(l for l in err.splitlines() if l.startswith("agora-")) == line     # the first machine line
    return line


def _id(ulid: str) -> str:
    return f"agora:{ulid}"


def _hold(next_retry_at: float = NOW + 12.2, retry_after: int = 13) -> backoff.Hold:
    return backoff.Hold(next_retry_at=next_retry_at, retry_after=retry_after, consecutive=2, scope="default")


# ================================================================================================
# C-23 v2 / C-26: the type, not the words, says it is a rate limit
# ================================================================================================

def test_c23_classify_follows_the_type_of_the_error():
    assert store.classify(store.RateLimited(_hold())) == "rate-limited"
    assert store.classify(store.DeadlineExceeded("x", op="x", budget=1, elapsed=1)) == "deadline"
    assert store.classify(store.StoreError("x", returncode=3)) == "not-found"


def test_c23_limit_words_in_a_plain_store_error_stay_other_and_mixed_words_stay_offline():
    """The words are read once, in `Drive._run`; a `StoreError` somebody else built is not a rate limit."""
    assert store.classify(store.StoreError(f"rclone lsjson 失敗（rc=1）：{LIMIT}", returncode=1)) == "other"
    mixed = f"{store.OFFLINE_WORDS[0]} then {LIMIT}"
    assert store.classify(store.StoreError(mixed, returncode=1)) == "offline"


def test_c23_mixed_words_make_show_remote_exit_13_not_12(world, env, monkeypatch, run):
    (ulid,) = world(1)
    limit(monkeypatch, "lsjson", f"{store.OFFLINE_WORDS[0]}: {LIMIT}")
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_REMOTE_OFFLINE == 13 and rate_lines(err) == [] and not (store.Paths.from_env().state / backoff.STATE_FILE).exists()


def test_c26_the_text_of_the_error_is_one_line_without_rclone_or_the_agora_prefix():
    for hold in (_hold(), _hold(NOW + 0.2, 1)):
        text = str(store.RateLimited(hold))
        assert "\n" not in text and "rclone" not in text.lower() and "[agora]" not in text
        assert "directory not found" not in text and backoff.utc_stamp(hold.next_retry_at) in text


# ================================================================================================
# C-32 / C-73: the machine line, once per process
# ================================================================================================

def test_c32_the_marker_is_built_by_one_function_and_rounds_next_up():
    err = store.RateLimited(backoff.Hold(next_retry_at=1_000_000_000.2, retry_after=5, consecutive=1, scope="x"))
    line = remote_exit.marker("sync", err, _id(ULID_X))
    assert line == f"agora-rate-limited sync {_id(ULID_X)} next=2001-09-09T01:46:41Z retry_after_seconds=5"
    assert RATE_RE.match(line) and remote_exit.marker("push", err) .startswith("agora-rate-limited push next=")
    assert remote_exit.exit_code(err) == 12 == exit_codes.EXIT_RATE_LIMITED


def test_c32_the_exit_codes_are_all_different_and_cli_re_exports_them():
    values = {name: getattr(exit_codes, name) for name in dir(exit_codes) if name.startswith("EXIT_")}
    assert len(set(values.values())) == len(values)
    assert all(getattr(cli, name) == value for name, value in values.items())
    assert remote_exit.OPS == ("show", "show-remote", "sync", "presync", "presync-strict", "search-strict", "lease",
                               "upload", "import-session", "push")


def test_c73_only_the_first_rate_limit_of_a_process_prints_a_line_and_the_code_is_answered_every_time(capsys):
    err = store.RateLimited(_hold())
    assert remote_exit.emit(err, "presync") == 12
    assert remote_exit.emit(err, "upload", _id(ULID_X)) == 12
    assert remote_exit.emit(store.RateLimited(_hold()), "show") == 12
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and lines[0].startswith("agora-rate-limited presync next=")


def test_c73_the_deadline_line_is_not_de_duplicated_and_does_not_count_for_the_limit(capsys):
    expired = store.DeadlineExceeded("x", op="x", budget=3, elapsed=3)
    remote_exit.emit(expired, "presync")
    remote_exit.emit(store.RateLimited(_hold()), "presync", _id(ULID_X))
    remote_exit.emit(expired, "upload", _id(ULID_X))
    remote_exit.emit(store.RateLimited(_hold()), "upload", _id(ULID_X))
    lines = capsys.readouterr().err.splitlines()
    assert [l.split(" ")[0] for l in lines] == ["agora-deadline", "agora-rate-limited", "agora-deadline"]


def test_c73_reset_starts_a_new_command(capsys):
    remote_exit.emit(store.RateLimited(_hold()), "presync")
    remote_exit.reset()
    remote_exit.emit(store.RateLimited(_hold()), "presync")
    assert len(capsys.readouterr().err.splitlines()) == 2


def test_c73_two_commands_in_one_process_each_print_their_own_line(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    open_window()
    for _ in range(2):
        code, out, err = run("fork", "session", _id(ULID_X))
        assert code == 12 and len(rate_lines(err)) == 1, err
    code, out, err = run("lease", "inspect", "--session", ULID_X)       # the lease command resets too (and prints none)
    assert rate_lines(err) == []


# ================================================================================================
# C-33 (R): the read commands
# ================================================================================================

def _known(world, stale: bool):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    if not stale:
        paths.state.mkdir(parents=True, exist_ok=True)
        (paths.state / "last-sync").write_text(str(NOW))            # a fresh sync: show does not ask Drive for the list
    return ulid, paths


@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c33_r_show_with_a_local_copy_prints_it_exit_0_and_names_the_limit(world, env, monkeypatch, run, source):
    ulid, paths = _known(world, stale=True)
    open_window() if source == "gate" else limit(monkeypatch, "lsjson")
    before = snap(paths)
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and f"id: {_id(ulid)}" in out
    one_marker(err, "show", _id(ulid))
    assert "遠端限流中，顯示的是本機的版本" in err and "連不上 Drive" not in err
    assert snap(paths) == before
    if source == "gate":
        assert calls(env) == []


def test_c33_r_show_with_a_fresh_sync_needs_no_marker_and_no_call(world, env, run):
    ulid, paths = _known(world, stale=False)
    open_window()
    code, out, err = run("show", "session", _id(ulid))
    assert code == 0 and f"id: {_id(ulid)}" in out and rate_lines(err) == [] and calls(env) == []


@pytest.mark.parametrize("stale", [False, True], ids=["fresh-sync", "stale-sync"])
def test_c33_r_show_without_a_local_copy_is_12_never_1_or_13(world, env, run, stale):
    ulid, paths = _known(world, stale)
    open_window()
    before = snap(paths)
    code, out, err = run("show", "session", _id(ULID_X))
    assert code == cli.EXIT_RATE_LIMITED == 12 and out == "", err
    one_marker(err, "show", _id(ULID_X))
    assert "找不到" not in err and snap(paths) == before and calls(env) == []


def test_c34_a_show_without_a_deadline_that_fell_back_and_has_no_copy_is_12_not_13_and_not_1_or_2(world, env, run):
    """`show --no-sync` has no deadline, so its sync falls back (`offline_error`) instead of raising: still 12."""
    ulid, paths = _known(world, stale=True)
    open_window()
    code, out, err = run("show", "session", _id(ULID_X), "--no-sync")
    assert code == 12 and out == ""
    one_marker(err, "show", _id(ULID_X))
    assert "遠端限流中，本機也沒有" in err and calls(env) == []


def test_c33_r_show_raw_is_12_with_empty_stdout(world, env, run):
    ulid, paths = _known(world, stale=False)                       # the raw is not here: it has to come from Drive
    open_window()
    code, out, err = run("show", "session", _id(ulid), "--raw")
    assert code == 12 and out == "" and calls(env) == []
    one_marker(err, "show", _id(ulid))


@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c33_r_show_remote_is_12_and_never_falls_back_to_the_local_copy(world, env, monkeypatch, run, source):
    ulid, paths = _known(world, stale=False)
    open_window() if source == "gate" else limit(monkeypatch, "lsjson")
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == 12 and out == ""
    one_marker(err, "show-remote", _id(ulid))
    if source == "gate":
        assert calls(env) == []


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_c33_r_search_strict_is_12_with_nothing_on_stdout(world, env, run, flags):
    ulid, paths = _known(world, stale=True)
    open_window()
    code, out, err = run("search", "session", "--strict", *flags)
    assert code == 12 and out == "" and calls(env) == []
    one_marker(err, "search-strict")


@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c34_the_default_search_falls_back_to_the_local_index_and_does_not_say_offline(world, env, monkeypatch, run, source):
    """C-34 v2 (and C-33 (R) last sentence): exit 0 with the local rows, one line about the limit, no marker line."""
    ulid, paths = _known(world, stale=True)
    open_window() if source == "gate" else limit(monkeypatch, "lsjson")
    before = snap(paths)
    code, out, err = run("search", "session")
    assert code == 0 and _id(ulid) in out
    said = [l for l in err.splitlines() if "遠端限流中，改查本機索引" in l]
    assert len(said) == 1 and re.search(r"（\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ 之後再試）", said[0])
    assert "連不上 Drive" not in err and rate_lines(err) == []
    assert snap(paths) == before                          # `last-sync` did not move either


def test_c34_a_round_that_was_stopped_after_a_good_listing_stops_calling_drive(world, env, monkeypatch, run):
    """The listing is fine, the first download is limited: nothing more is asked, and the answer is the local index."""
    ulids = world(3)
    store.Paths.from_env().state.mkdir(parents=True, exist_ok=True)
    limit(monkeypatch, "--files-from")                                # the bulk download only
    code, out, err = run("search", "session")
    assert code == 0
    n = len(calls(env))
    assert n >= 1 and "copy" in calls(env)[-1]                          # the last thing it did was the limited download
    assert "連不上 Drive" not in err and not (store.Paths.from_env().state / "last-sync").exists()
    code, out, err = run("search", "session")                         # the window is open now: not a single call
    assert code == 0 and len(calls(env)) == n


def test_c34_strict_and_a_deadline_let_the_limit_through_instead_of_falling_back(world, env, monkeypatch):
    ulid, paths = _known(world, stale=True)
    open_window()
    with pytest.raises(store.RateLimited):
        store.sync(paths, strict=True)
    with pytest.raises(store.RateLimited):
        store.sync(paths, strict=True, strict_missing=True)
    with pytest.raises(store.RateLimited):
        store.sync(paths, strict_missing=True)                         # either flag is enough (C-5)
    from agora import deadline as dl
    with pytest.raises(store.RateLimited):
        store.sync(paths, deadline=dl.Deadline(60))
    index = store.sync(paths)                                         # the plain call is the one that falls back
    assert isinstance(index.offline_error, store.RateLimited) and index.header(ulid) is not None


def test_c34_sync_child_counts_a_rate_limit_as_offline(world, env, monkeypatch, capsys):
    from agora import sync_child
    _known(world, stale=True)
    open_window()
    assert sync_child.main([]) == 0
    out = capsys.readouterr().out
    assert sync_child.RESULT + json.dumps({"offline": True}, sort_keys=True) in out
    assert "遠端限流中" in out


# ================================================================================================
# C-33 (A): write-backs with a pre-sync
# ================================================================================================

@pytest.fixture
def agent(monkeypatch):
    a = FakeAgent()
    monkeypatch.setattr(cli, "load_agent", lambda name: a)
    monkeypatch.setattr(cli, "_start_child", in_process_start_child)
    return a


def _import_argv(*external):
    argv = ["import", "session", "--agent", "opencode"]
    for one in external:
        argv += ["--external-session-id", one]
    return argv


def _detached(monkeypatch):
    """The normal mode: the uploader would be a detached process, which a window must not start."""
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    started = []
    monkeypatch.setattr(background.subprocess, "Popen", lambda *a, **k: started.append(a))
    return started


@pytest.mark.parametrize("stale", [False, True], ids=["fresh-sync", "stale-sync"])
def test_c33_a_import_saves_to_the_outbox_and_exits_0_when_the_pre_sync_is_limited(drive_dirs, agent, capsys, monkeypatch, stale):
    started = _detached(monkeypatch)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    if not stale:
        (paths.state / "last-sync").write_text(str(NOW))
    open_window()
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 0 and out.strip().startswith("agora:"), err
    ulid = out.strip().split(":")[1]
    assert (paths.outbox / ulid).is_dir() and started == []
    one_marker(err, "presync" if stale else "upload", None if stale else out.strip())      # the first one only (C-73)
    if stale:
        assert "寫回前的同步被限流" in err


def test_c33_a_the_pre_sync_marker_is_the_one_even_when_an_import_has_two_ids(drive_dirs, agent, capsys, monkeypatch):
    agent.sessions["ses_b"] = ["第二個", "好"]
    _detached(monkeypatch)
    store.Paths.from_env().state.mkdir(parents=True, exist_ok=True)
    open_window()
    code = cli.main(_import_argv("ses_a", "ses_b"))
    out, err = capsys.readouterr()
    assert code == 0 and len(out.split()) == 2
    one_marker(err, "presync")


@pytest.mark.parametrize("argv", [
    ("fork", "session", _id(ULID_X)),
    ("edit", "session", _id(ULID_X), "--add-tag", "t"),
    ("merge", "session", _id(ULID_X), _id("01ARZ3NDEKTSV4RRFFQ69G5FAW"), "--agent", "opencode"),
    ("continue", "session", _id(ULID_X), "--agent", "opencode", "--dir", "/tmp"),
], ids=["fork", "edit", "merge", "continue"])
@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c33_a_a_source_this_machine_does_not_have_is_exit_12_with_presync_and_nothing_changes(
        world, env, monkeypatch, run, agent, argv, source):
    world(1)                                                           # the machine has nothing local, no sync yet
    paths = store.Paths.from_env()
    open_window() if source == "gate" else limit(monkeypatch, "lsjson")
    before = snap(paths)
    code, out, err = run(*argv)
    assert code == cli.EXIT_RATE_LIMITED and out == ""
    one_marker(err, "presync", _id(ULID_X))
    assert snap(paths) == before and "找不到" not in err


@pytest.mark.parametrize("argv_of", [lambda u: ("fork", "session", _id(u)),
                                     lambda u: ("edit", "session", _id(u), "--add-tag", "t")], ids=["fork", "edit"])
def test_c33_a_a_known_source_still_needs_the_look_that_the_window_refuses_so_nothing_is_written(
        world, env, run, argv_of):
    """The pre-sync gives up and the command goes on with the local index - and meets the same window at the
    look that asks whether the session is gone (`really_gone` lets the stop through, §5): exit 12, nothing saved."""
    ulid, paths = _known(world, stale=True)
    open_window()
    before = snap(paths)
    code, out, err = run(*argv_of(ulid))
    assert code == 12 and out == "" and calls(env) == []
    one_marker(err, "presync")                                         # the pre-sync's own line, once
    assert "寫回前的同步被限流" in err and snap(paths) == before


# ================================================================================================
# C-33 (B): fail closed
# ================================================================================================

@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c33_b_edit_with_cas_is_12_and_writes_nothing(world, env, monkeypatch, run, source):
    ulid, paths = _known(world, stale=True)
    drive = tree(env / "agora")
    open_window() if source == "gate" else limit(monkeypatch, "lsjson")
    before = snap(paths)
    monkeypatch.setattr(cli, "_save", lambda *a, **k: pytest.fail("a write was attempted"))
    code, out, err = run("edit", "session", _id(ulid), "--add-tag", "t", "--expect-tags", "[]")
    assert code == 12 and out == "" and "CAS 預檢連不上" not in err
    one_marker(err, "presync-strict", _id(ulid))
    assert snap(paths) == before and tree(env / "agora") == drive


@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c33_b_delete_is_12_and_deletes_nothing_of_the_batch(world, env, monkeypatch, run, source):
    ulids = world(2, local=True)
    paths = store.Paths.from_env()
    drive = tree(env / "agora")
    open_window() if source == "gate" else limit(monkeypatch, "lsjson")
    before = snap(paths)
    code, out, err = run("delete", "session", *map(_id, ulids), "--yes")
    assert code == 12 and out == ""
    one_marker(err, "presync-strict", _id(ulids[0]))
    assert snap(paths) == before and tree(env / "agora") == drive
    assert store.queued_for_trash(paths) == set()


@pytest.fixture
def sync_agent(env, monkeypatch):
    """The `continue` tests of test_cli_sync, on the fake Drive of this file."""
    agent = SyncAgent()
    monkeypatch.setattr(cli, "load_agent", lambda name: agent)
    monkeypatch.setattr(cli, "_round_child", in_process_round_child)
    monkeypatch.setattr(cli, "_start_child", in_process_start_child)
    return agent


def test_c33_b_continue_last_write_is_12_keeps_the_pending_record_and_writes_nothing(sync_agent, drive_dirs, capsys, monkeypatch):
    code, a, _ = _import(capsys)
    assert code == 0
    ulid = a.strip().split(":")[1]
    sync_agent.sleep = 0.01
    sync_agent.speak_rounds = 1
    sync_agent.sessions["ses_a"].append("ZZ 新的一句")
    drive = tree(on_drive(a).parent.parent)
    real = cli._final_write

    def closed(run_, agent):                  # the window opens when the last write-back begins
        open_window()
        return real(run_, agent)

    monkeypatch.setattr(cli, "_final_write", closed)
    monkeypatch.setattr(cli, "_save", lambda *args, **kw: pytest.fail("a write was attempted"))
    capsys.readouterr()
    code, out, err = _continue(capsys, a.strip(), "--sync-period", "0")
    assert code == 12, err
    one_marker(err, "presync-strict", a.strip())
    assert (sync_paths().pending / f"{ulid}.json").exists() and store.outbox_count(sync_paths()) == 0
    assert tree(on_drive(a).parent.parent) == drive


def _pending(paths, target_ulid):
    paths.pending.mkdir(parents=True, exist_ok=True)
    f = paths.pending / f"{target_ulid}.json"
    f.write_text(json.dumps({"agora_id": _id(target_ulid), "agent": "opencode", "dir": "/tmp",
                             "agent_session_id": "ses_x", "parent": {"id": _id(target_ulid), "raw_md5": None}}),
                 encoding="utf-8")
    return f


@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c33_b_recovery_that_meets_a_limit_keeps_the_record_and_says_it_is_deferred(world, env, monkeypatch, capsys, source):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    pend = _pending(paths, ULID_X)                                     # its target is not known here: the recovery has to ask Drive
    monkeypatch.setattr(cli, "_collect_new", lambda run_, agent: None)
    monkeypatch.setattr(cli, "load_agent", lambda name: object())
    open_window() if source == "gate" else limit(monkeypatch, "lsjson")
    reason = cli.recover_pending(paths, report=ULID_X)
    err = capsys.readouterr().err
    assert pend.exists() and pend.name == f"{ULID_X}.json"
    assert f"補存延後：{ULID_X}（遠端限流中，下次再試）" in err and reason == "遠端限流中"
    assert rate_lines(err) == []                                       # a deferral is not a failure of the command


def test_c33_b_push_stops_with_the_recovery_when_the_recovery_is_limited(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    pend = _pending(paths, ULID_X)
    monkeypatch.setattr(cli, "_collect_new", lambda run_, agent: None)
    monkeypatch.setattr(cli, "load_agent", lambda name: object())
    open_window()
    code, out, err = run("push", "session", _id(ulid))
    assert code == 12 and pend.exists()
    one_marker(err, "push", _id(ulid))


# ================================================================================================
# C-33 (U) / C-72: the upload
# ================================================================================================

def test_c72_a_save_inside_the_window_is_exit_0_with_one_upload_marker_and_the_human_line(drive_dirs, agent, capsys, monkeypatch):
    started = _detached(monkeypatch)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(NOW))
    open_window()
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 0 and started == []
    one_marker(err, "upload", out.strip())
    assert err.count("遠端限流中，這筆留在 outbox") == 1                # C-60's line stays as it was


def test_c72_with_two_ids_there_is_still_one_marker_and_one_human_line(drive_dirs, agent, capsys, monkeypatch):
    agent.sessions["ses_b"] = ["第二個", "好"]
    started = _detached(monkeypatch)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(NOW))
    open_window()
    code = cli.main(_import_argv("ses_a", "ses_b"))
    out, err = capsys.readouterr()
    assert code == 0 and started == [] and len(out.split()) == 2
    first = out.split()[0]
    one_marker(err, "upload", first)
    assert err.count("遠端限流中，這筆留在 outbox") == 1


def test_c72_an_inline_upload_that_the_window_stopped_is_exit_3_with_the_marker(drive_dirs, agent, capsys, monkeypatch):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(NOW))
    open_window()
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == cli.EXIT_IN_OUTBOX == 3
    ulid = out.strip().split(":")[1]
    one_marker(err, "upload", out.strip())
    assert (paths.outbox / ulid).is_dir()
    lock = store.hold_upload_lock(paths)
    assert lock is not None                                            # the upload lock was let go
    lock.close()


def test_c72_a_deadline_line_before_it_does_not_hide_the_limit_line(drive_dirs, agent, capsys, monkeypatch):
    """C-73 does not cross kinds: a `agora-deadline` line in the process does not keep the limit's line away."""
    _detached(monkeypatch)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(NOW))
    open_window()
    remote_exit.emit(store.DeadlineExceeded("x", op="x", budget=3, elapsed=3), "presync")
    capsys.readouterr()
    ulid = store.stage(paths, {"type": "Session", "title": "t", "tags": [], "id": _id(ULID_X), "refs": [],
                               "agora": {"header": 1, "created_at": "2026-10-01T00:00:00Z",
                                         "updated_at": "2026-10-01T00:00:00Z", "relation": "import", "parents": []}},
                        "## user\nq\n", b'{"x": 1}').name
    store.remember(paths, paths.outbox / ulid)
    assert cli._uploaded(paths, ulid) is True
    err = capsys.readouterr().err
    assert len(rate_lines(err)) == 1 and RATE_RE.match(rate_lines(err)[0])
    assert [l for l in err.splitlines() if l.startswith("agora-deadline")] == []


def test_c73_a_deadline_marker_and_a_limit_marker_can_both_stand_in_one_command(drive_dirs, agent, capsys, monkeypatch):
    """The pre-sync runs out of its small budget (a deadline line), then the old raw is limited: two lines, one each."""
    from _deadline_744_world import budget, slow
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 0, err
    ulid = out.strip().split(":")[1]
    p = store.Paths.from_env()
    agent.sessions["ses_a"] = [*agent.sessions["ses_a"], "再一個", "好"]
    for f in list((p.mirror / ulid).iterdir()):
        if f.name != "session.md":
            f.unlink()
    (p.state / "last-sync").unlink(missing_ok=True)
    slow(monkeypatch, "--fast-list", 8, count=1)                          # the pre-sync's listing hangs
    budget(monkeypatch, 1, "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS")
    limit(monkeypatch, "--files-from")                                    # and the old raw's download is limited
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 12, err
    machine = [l for l in err.splitlines() if l.startswith(("agora-deadline", "agora-rate-limited"))]
    assert [l.split(" ")[0] + " " + l.split(" ")[1] for l in machine] == ["agora-deadline presync", "agora-rate-limited presync"], machine
    assert machine[1].split(" ")[2] == _id(ulid)


def test_c73_a_limited_pre_sync_hides_the_upload_marker_and_the_old_raw_marker(drive_dirs, agent, capsys, monkeypatch):
    """The combination the design lists: pre-sync limited + old raw unreadable + upload limited = one line, `presync`."""
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 0, err
    ulid = out.strip().split(":")[1]
    p = store.Paths.from_env()
    agent.sessions["ses_a"] = [*agent.sessions["ses_a"], "再一個", "好"]
    agent.sessions["ses_b"] = ["第二個", "好"]
    for f in list((p.mirror / ulid).iterdir()):
        if f.name != "session.md":
            f.unlink()                                                # the old raw is not here: it has to come from Drive
    (p.state / "last-sync").unlink(missing_ok=True)                   # the pre-sync has to ask, too
    open_window()
    code = cli.main(_import_argv("ses_a", "ses_b"))
    out, err = capsys.readouterr()
    assert code == 12 and "沒做「變少不覆蓋」比對" not in err
    one_marker(err, "presync")
    assert "agora-deadline" not in err


# ================================================================================================
# C-59 v2: the old raw is not read -> 12, not fail-open
# ================================================================================================

def _an_update_without_its_old_raw(agent, capsys):
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 0, err
    ulid = out.strip().split(":")[1]
    p = store.Paths.from_env()
    agent.sessions["ses_a"] = [*agent.sessions["ses_a"], "再一個", "好"]
    for f in list((p.mirror / ulid).iterdir()):
        if f.name != "session.md":
            f.unlink()
    agent.sessions["ses_b"] = ["新的 session", "好"]
    return ulid, p


@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c59_an_update_that_cannot_read_the_old_raw_is_exit_12_and_changes_nothing(drive_dirs, agent, capsys, monkeypatch, source):
    ulid, p = _an_update_without_its_old_raw(agent, capsys)
    (p.state / "last-sync").write_text(str(NOW))                       # the pre-sync is not due: this is the raw's own read
    open_window() if source == "gate" else limit(monkeypatch, "copy")
    before = snap(p)
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 12 and out == ""
    one_marker(err, "presync", _id(ulid))
    assert "沒做「變少不覆蓋」比對" not in err and f"ses_a 匯入失敗" in err
    after = snap(p)
    assert {k: v for k, v in after.items() if k != "state"} == {k: v for k, v in before.items() if k != "state"}


def test_c59_the_other_ids_of_the_batch_still_go_in_and_the_first_non_zero_code_wins(drive_dirs, agent, capsys, monkeypatch):
    ulid, p = _an_update_without_its_old_raw(agent, capsys)
    (p.state / "last-sync").write_text(str(NOW))
    open_window()
    code = cli.main(_import_argv("ses_a", "ses_b"))
    out, err = capsys.readouterr()
    assert code == 12
    new_ids = [l for l in out.split() if l.startswith("agora:")]
    assert len(new_ids) == 1 and new_ids[0] != _id(ulid)               # ses_b was saved as a session of its own
    assert (p.outbox / new_ids[0].split(":")[1]).is_dir()
    one_marker(err, "presync", _id(ulid))                              # and the batch printed one machine line


def test_c59_a_mirror_that_has_the_old_raw_updates_as_before_and_exits_0(drive_dirs, agent, capsys, monkeypatch):
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 0, err
    agent.sessions["ses_a"] = [*agent.sessions["ses_a"], "再一個", "好"]
    p = store.Paths.from_env()
    (p.state / "last-sync").write_text(str(NOW))
    _detached(monkeypatch)
    open_window()
    code = cli.main(_import_argv("ses_a"))
    out2, err2 = capsys.readouterr()
    assert code == 0 and out2.strip() == out.strip(), err2


# ================================================================================================
# C-33 (D): pull / push / migrate
# ================================================================================================

@pytest.mark.parametrize("action,op", [("pull", "sync"), ("push", "push")])
@pytest.mark.parametrize("source", ["gate", "fresh"])
def test_c33_d_pull_and_push_are_12_with_one_marker(world, env, monkeypatch, run, action, op, source):
    ulid, paths = _known(world, stale=False)
    open_window() if source == "gate" else limit(monkeypatch, "lsjson")
    code, out, err = run(action, "session", _id(ulid))
    assert code == 12 and out == ""
    one_marker(err, op, _id(ulid))
    if source == "gate":
        assert calls(env) == []


def test_c33_d_push_with_an_item_in_the_outbox_leaves_it_there(world, env, monkeypatch, run):
    ulid, paths = _known(world, stale=False)
    hdr, body = store.Index(paths).header(ulid), "## user\n新版\n"
    folder = store.stage(paths, hdr, body, b'{"x": 3}', update=True)
    store.remember(paths, folder)
    open_window()
    code, out, err = run("push", "session", _id(ulid))
    assert code == 12 and (paths.outbox / ulid).is_dir()
    one_marker(err, "push", _id(ulid))


def test_c33_d_migrate_inventory_is_12_not_2_and_not_a_migrate_error(world, env, capsys):
    ulid, paths = _known(world, stale=False)
    open_window()
    code = cli.main(["migrate", "inventory"])
    out, err = capsys.readouterr()
    assert code == 12 and out == "" and calls(env) == []
    one_marker(err, "sync")


# ================================================================================================
# C-33 (W): import --session
# ================================================================================================

def test_c33_w_a_limited_look_is_8_with_the_limit_line_first_then_the_lease_line(w, monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_FAIL", w.S)
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    before = w.state()
    code, out, err = w.writeback()
    ls = err.splitlines()
    assert (code, out) == (8, "") and w.writes() == []
    rate = f"agora-rate-limited import-session agora:{w.S} "
    line = next((x for x in ls if x.startswith(rate)), None)
    assert line is not None and RATE_RE.match(line), err
    assert ls.index(line) < ls.index(f"agora-lease-unverified agora:{w.S}")
    assert {k: v for k, v in w.state().items() if k != "remote"} == {k: v for k, v in before.items() if k != "remote"}
    assert "agora-remote-offline" not in err                          # a limit is not "offline"


def test_c33_w_a_limited_read_of_the_old_raw_is_8_the_same_way(w, monkeypatch):
    hdr, _ = w.document()
    (w.paths.mirror / w.S / store.raw_name(hdr["agora"]["raw"])).unlink()      # the old raw has to come from Drive
    monkeypatch.setenv("FAKE_RCLONE_FAIL", store.READ_SEGMENTS_DIR)             # only its download
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    before = w.state()
    code, out, err = w.writeback()
    ls = err.splitlines()
    assert (code, out) == (8, "") and w.writes() == []
    line = next((x for x in ls if x.startswith(f"agora-rate-limited import-session agora:{w.S} ")), None)
    assert line is not None and ls.index(line) < ls.index(f"agora-lease-unverified agora:{w.S}"), err
    assert w.state() == before
    assert ls.count(line) == 1


def test_c33_w_a_window_that_is_already_open_does_the_same(w, monkeypatch):
    rec = {"v": 1, "scope": "default", "next_retry_at": NOW + 90, "consecutive": 1, "last_at": NOW, "last_hint_seconds": None}
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    w.paths.state.mkdir(parents=True, exist_ok=True)
    (w.paths.state / backoff.STATE_FILE).write_text(json.dumps(rec))
    mark = w.calls_len()
    code, out, err = w.writeback()
    assert (code, out) == (8, "") and w.calls_len() == mark and w.writes() == []
    assert f"agora-rate-limited import-session agora:{w.S} next=" in err


def test_c33_w_the_refusal_carries_the_stop_and_names_it_by_type():
    for stop, word in ((store.DeadlineExceeded("x", op="x", budget=1, elapsed=1), "期限用完"),
                       (store.RateLimited(_hold()), "遠端限流中")):
        refusal = session_writeback.from_stop(stop, "查 Drive")
        assert refusal.stop is stop and refusal.exit == cli.EXIT_LEASE_UNVERIFIED and word in refusal.message


# ================================================================================================
# C-35 (c)(d) / C-40: the uploader and the lease
# ================================================================================================

def _stage_three(env_):
    paths = store.Paths.from_env()
    out = []
    for i in range(3):
        hdr = {"type": "Session", "title": f"t{i}", "tags": [], "id": f"agora:{ULID_X[:-2]}{i:02d}", "refs": [],
               "agora": {"header": 1, "created_at": "2026-10-01T00:00:00Z", "updated_at": "2026-10-01T00:00:00Z",
                         "relation": "import", "parents": []}}
        out.append(hdr["id"].split(":")[1])
        store.remember(paths, store.stage(paths, hdr, f"## user\nq{i}\n", b'{"x": %d}' % i))
    return paths, out


def test_c35_c_a_limit_stops_the_batch_and_the_entries_stay_waiting(drive_dirs, env, monkeypatch):
    paths, ulids = _stage_three(env)
    limit(monkeypatch, "copy")
    with pytest.raises(store.RateLimited):
        store.upload_batch(store.Drive(paths), paths)
    copies = [c for c in calls(env) if "copy" in c or "copyto" in c]
    assert len(copies) == 1                                            # the one batch copy that was limited; nothing after it
    assert store.outbox_ulids(paths) == set(ulids)                      # nothing was lost or moved
    rows = [json.loads(l) for l in (paths.state / publish_results.RESULTS_FILE).read_text().splitlines()]
    assert rows and all(r["result"] == "waiting" and r["code"] is None for r in rows), rows


def test_c35_d_a_limit_is_not_progress_so_the_uploader_ends_and_says_so_once(drive_dirs, env, monkeypatch, capsys):
    paths, ulids = _stage_three(env)
    limit(monkeypatch, "copy")
    assert background.run(paths) == 0
    err = capsys.readouterr().err
    assert err.count("遠端限流中，到") == 1 and f"剩下 {len(ulids)} 筆留在 outbox" in err
    assert "Traceback" not in err and store.outbox_ulids(paths) == set(ulids)
    lock = store.hold_upload_lock(paths)
    assert lock is not None
    lock.close()


def test_c35_c_the_detached_uploader_runs_to_the_end_with_no_traceback(drive_dirs, env, monkeypatch, capsys):
    """C-70 ⑤: the limit that opens in the middle of `push_outbox` (no window was open when the round began)."""
    paths, ulids = _stage_three(env)
    limit(monkeypatch, "copy")
    log = []
    real = store.push_outbox

    def spy(drive, paths_, **kw):
        try:
            return real(drive, paths_, **kw)
        except store.RateLimited as e:
            log.append(e)
            raise

    monkeypatch.setattr(store, "push_outbox", spy)
    assert background.run(paths) == 0
    assert len(log) == 1 and capsys.readouterr().err.count("遠端限流中，到") == 1


def test_c40_a_limited_lease_look_leaves_the_entry_waiting_not_refused(drive_dirs, env, monkeypatch):
    """A managed *update* whose lease look is limited: the batch stops with the stop, the results say `waiting`
    with no code (never `refused`/`unverified`), the lease and the outbox are untouched, no `free` is ever answered."""
    from test_upload_batch import _update_with_old_raw
    paths = store.Paths.from_env()
    ulid, _old_raw = _update_with_old_raw(env, paths)
    lease.mark_seen(paths, ulid)                                       # a lease was seen for it: it is managed
    real, looks = store.Drive._run, []

    def run_(self, *args, **kw):                                       # the third look at the session is the lease gate's
        if args[:2] == ("lsjson", f"gdrive:sessions/{ulid}"):
            looks.append(args)
            if len(looks) == 3:
                raise store.RateLimited(_hold())
        return real(self, *args, **kw)

    monkeypatch.setattr(store.Drive, "_run", run_)
    before = tree(paths.outbox)
    with pytest.raises(store.RateLimited):
        store.upload_batch(store.Drive(paths), paths)
    assert len(looks) == 3 and tree(paths.outbox) == before and ulid not in publish.REFUSED
    rows = [json.loads(l) for l in (paths.state / publish_results.RESULTS_FILE).read_text().splitlines()]
    mine = [r for r in rows if _id(ulid) in json.dumps(r) and r["result"] != "sent"]
    assert mine and all(r["result"] == "waiting" and r["code"] is None for r in mine[-1:]), rows
    assert not (env / "agora" / "sessions" / ulid / "lease.json").exists()


def test_c40_a_limit_after_the_raw_and_before_the_header_sends_no_header_and_the_next_round_finishes(drive_dirs, env, monkeypatch):
    paths, ulids = _stage_three(env)
    ulid = ulids[0]
    limit(monkeypatch, "session.md")                                   # raw copies work, the header copy is limited
    with pytest.raises(store.RateLimited):
        store.upload_batch(store.Drive(paths), paths)
    folder = env / "agora" / "sessions" / ulid
    copies = [c for c in calls(env) if "copy" in c]
    assert len(copies) == 2                                            # raw went (and is on Drive), the header's copy was limited
    assert not (folder / "session.md").exists() and any(folder.glob("seg-*")), list(folder.glob("*"))
    assert store.outbox_ulids(paths) == set(ulids)
    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    monkeypatch.delenv("FAKE_RCLONE_FAIL_MESSAGE")
    monkeypatch.setenv("AGORA_NOW", str(record()["next_retry_at"] + 60))      # the window is over
    (env.parent / "calls.log").unlink(missing_ok=True)
    assert store.upload_batch(store.Drive(paths), paths) == []
    assert all((env / "agora" / "sessions" / u / "session.md").exists() for u in ulids)
    assert not store.outbox_ulids(paths)
    lsjson = [i for i, c in enumerate(calls(env)) if "lsjson" in c]
    copies = [i for i, c in enumerate(calls(env)) if "copy" in c]
    assert len(copies) == 2 and lsjson and min(lsjson) > max(copies)     # raw, header, and only then the md5 confirmation


# ================================================================================================
# C-39: capabilities
# ================================================================================================

def test_c39_the_exit_code_is_announced_and_the_version_moved_on(capsys):
    assert cli.main(["capabilities", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["cli"]["rate_limited_exit_code"] == 12 == cli.EXIT_RATE_LIMITED == exit_codes.EXIT_RATE_LIMITED
    assert data["capabilities"]["version"] > 15
    assert fingerprint.CAPABILITIES_PAYLOAD["cli"]["rate_limited_exit_code"] == 12


def test_c72_a_delete_whose_inline_purge_was_limited_is_still_exit_3(world, env, monkeypatch, run):
    """`delete` answers 3 when the uploader it started did not get the Drive half done; an inline run that a window
    stopped is that case (it was `FAILED` in C0, `RATE_LIMITED` now), so the answer does not move."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(NOW))
    limit(monkeypatch, "purge")
    code, out, err = run("delete", "session", _id(ulid), "--yes")
    assert code == cli.EXIT_IN_OUTBOX == 3, err
    assert store.queued_for_trash(paths) == {ulid} and not (paths.mirror / ulid).exists()
    assert "背景上傳啟動失敗" in err
    one_marker(err, "upload", kind="write")                            # C-72: the machine line, exit code unchanged
