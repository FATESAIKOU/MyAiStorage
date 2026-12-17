"""#744 PR-C0: the gate and the report in `Drive._run`, against the fake rclone (C-29, C-30, C-31, C-37,
C-53, C-62).

The fake rclone fails every call whose arguments contain `FAKE_RCLONE_FAIL` (`--config` is in all of
them) with the words in `FAKE_RCLONE_FAIL_MESSAGE`. The clock is `AGORA_NOW`: nothing here sleeps.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agora import backoff, deadline as dl, header as h, store
from _deadline_744_world import calls, run, tree, world, env  # noqa: F401

LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
NOW = float(int(time.time()))        # a believable "now": the pinned AGORA_NOW of every test here


@pytest.fixture(autouse=True)
def pinned(monkeypatch, env):
    (env / "agora" / "sessions").mkdir(parents=True)       # the fake Drive has the folders a real one would
    monkeypatch.setattr(backoff, "_warned", set())
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")


def limit_everything(monkeypatch, message=LIMIT):
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", message)


def state_file(paths=None) -> Path:
    return (paths or store.Paths.from_env()).state / backoff.STATE_FILE


def record() -> dict:
    return json.loads(state_file().read_text())


def open_window(ahead: float = 120.0, *, now: float = NOW, consecutive: int = 1, **over) -> dict:
    state = store.Paths.from_env().state
    state.mkdir(parents=True, exist_ok=True)
    rec = {"v": 1, "scope": "default", "next_retry_at": now + ahead, "consecutive": consecutive, "last_at": now,
           "last_hint_seconds": None, **over}
    (state / backoff.STATE_FILE).write_text(json.dumps(rec))
    return rec


def advance(monkeypatch, seconds: float) -> None:
    monkeypatch.setenv("AGORA_NOW", str(NOW + seconds))


def count(env) -> int:
    return len(calls(env))


def state_tree(paths) -> dict:
    """The state directory, hashed, without the back-off files themselves."""
    return {k: v for k, v in tree(paths.state).items() if not k.startswith("rate-state.")}


# ---- C-29: the gate ---------------------------------------------------------------------------

def test_c29_a_closed_gate_starts_no_rclone_and_never_asks_for_the_folder_id(env, monkeypatch):
    """From a clean config (no `folders`) `folder_id()` would `mkdir` and list: the gate is before it."""
    paths = store.Paths.from_env()
    open_window()
    monkeypatch.setattr(store.Drive, "folder_id", lambda self: pytest.fail("folder_id() ran inside the window"))
    drive = store.Drive(paths)
    with pytest.raises(store.RateLimited) as caught:
        drive._run("lsjson", "gdrive:sessions")
    assert calls(env) == []
    assert caught.value.hold.consecutive == 1 and caught.value.hold.retry_after == 120
    assert caught.value.returncode is None


def test_c29_a_clean_config_really_makes_folder_id_call_rclone(env):
    """The control for the test above: without a window the very same call does reach rclone."""
    assert store.Drive(store.Paths.from_env()).folder_id() == "agora"
    assert [c[c.index("--ask-password=false") + 1] for c in calls(env)][:1] == ["mkdir"]


def test_c29_c0_has_one_timer_for_reads_and_writes(env, tmp_path):
    open_window()
    drive = store.Drive(store.Paths.from_env())
    local = tmp_path / "x"
    local.write_text("x")
    for argv in (("lsjson", "gdrive:sessions"), ("copyto", "gdrive:sessions/A/session.md", str(local)),
                 ("copyto", str(local), "gdrive:sessions/A/session.md"), ("purge", "gdrive:sessions/A")):
        with pytest.raises(store.RateLimited):
            drive._run(*argv)
    assert calls(env) == []


def test_c29_the_window_ends_at_next_retry_at(env, monkeypatch):
    rec = open_window(60)
    drive = store.Drive(store.Paths.from_env())
    monkeypatch.setenv("AGORA_NOW", str(rec["next_retry_at"] - 0.5))
    with pytest.raises(store.RateLimited):
        drive._run("lsjson", "gdrive:sessions")
    monkeypatch.setenv("AGORA_NOW", str(rec["next_retry_at"]))
    drive._run("lsjson", "gdrive:sessions")
    assert count(env) > 0


def test_c29_without_a_back_off_record_nothing_is_gated(env):
    drive = store.Drive(store.Paths.from_env())
    drive._run("lsjson", "gdrive:sessions")
    assert count(env) > 0


def test_c29_the_deadline_is_asked_before_the_gate(env):
    open_window()
    clock = [0.0]
    budget = dl.Deadline(5, clock=lambda: clock[0])
    clock[0] = 6.0
    with pytest.raises(store.DeadlineExceeded):
        store.Drive(store.Paths.from_env(), deadline=budget)._run("lsjson", "gdrive:sessions")
    assert calls(env) == []


# ---- C-30: the report -------------------------------------------------------------------------

def test_c30_a_limited_run_is_recorded_and_raises_rate_limited(env, monkeypatch):
    limit_everything(monkeypatch)
    drive = store.Drive(store.Paths.from_env())
    with pytest.raises(store.RateLimited) as caught:
        drive._run("lsjson", "gdrive:sessions")
    rec = record()
    assert rec["consecutive"] == 1 and rec["scope"] == "default" and rec["last_at"] == NOW
    assert rec["last_hint_seconds"] is None and 5 <= rec["next_retry_at"] - NOW <= 7.5
    assert caught.value.hold.consecutive == 1
    assert isinstance(caught.value.__cause__, store.StoreError) and caught.value.__cause__.returncode == 1
    assert "Rate Limit" not in str(caught.value)                # rclone's words stay in __cause__
    assert state_file().stat().st_mode & 0o777 == 0o600


def test_c30_a_hint_in_stderr_sets_the_wait(env, monkeypatch):
    limit_everything(monkeypatch, LIMIT + "\nRetry-After: 40")
    with pytest.raises(store.RateLimited):
        store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")
    rec = record()
    assert rec["last_hint_seconds"] == 40.0 and 40 <= rec["next_retry_at"] - NOW <= 60


def test_c30_a_hint_that_does_not_parse_still_records(env, monkeypatch):
    limit_everything(monkeypatch, LIMIT + "\nRetry-After: soon, very soon")
    with pytest.raises(store.RateLimited):
        store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")
    assert record()["last_hint_seconds"] is None


@pytest.mark.parametrize("message", [
    "injected failure",
    "Failed to create file system: dial tcp: lookup www.googleapis.com: no such host",
    "googleapi: Error 403: storageQuotaExceeded",
    "googleapi: Error 403: dailyLimitExceeded, rateLimitExceeded",
    "dial tcp 1.2.3.4:443: i/o timeout (Error 429 on the way)",
    "md5 4290429 mismatch",
])
def test_c30_other_failures_write_nothing(env, monkeypatch, message):
    limit_everything(monkeypatch, message)
    drive = store.Drive(store.Paths.from_env())
    with pytest.raises(store.StoreError) as caught:
        drive._run("lsjson", "gdrive:sessions")
    assert not isinstance(caught.value, store.RateLimited)
    assert not state_file().exists() and not (state_file().parent / backoff.LOCK_FILE).exists()


def test_c30_not_found_is_not_a_limit_even_with_the_words(env, monkeypatch):
    limit_everything(monkeypatch, "directory not found; googleapi: Error 429")
    with pytest.raises(store.StoreError) as caught:
        store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")
    assert not isinstance(caught.value, store.RateLimited) and not state_file().exists()


def test_c30_a_success_after_the_window_deletes_the_record(env, monkeypatch):
    rec = open_window(60)
    drive = store.Drive(store.Paths.from_env())
    monkeypatch.setenv("AGORA_NOW", str(rec["next_retry_at"] + 1))
    drive._run("lsjson", "gdrive:sessions")
    assert not state_file().exists()


def test_c30_the_second_limit_in_a_row_doubles_the_wait(env, monkeypatch):
    limit_everything(monkeypatch)
    for _ in range(2):
        with pytest.raises(store.RateLimited):
            store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")
        advance(monkeypatch, record()["write_not_before"] - NOW + 1)      # C-71: past both timers
    assert record()["consecutive"] == 2 and calls(env) and count(env) == 2


# ---- C-31: rclone's own retries, opt-in ---------------------------------------------------------

def _argv_of_one_call(env, monkeypatch, **envs):
    for key, value in envs.items():
        monkeypatch.setenv(key, value)
    (env.parent / "calls.log").unlink(missing_ok=True)
    drive = store.Drive(store.Paths.from_env())
    drive.settings = {"folders": {"agora": "agora"}}
    drive._run("lsjson", "gdrive:sessions")
    (argv,) = calls(env)
    return argv


def test_c31_the_default_argv_has_no_retry_flags_at_all(env, monkeypatch):
    argv = _argv_of_one_call(env, monkeypatch)
    assert argv == ["--config", str(store.Paths.from_env().config / "rclone.conf"), "--ask-password=false",
                    "--drive-root-folder-id", "agora", "lsjson", "gdrive:sessions"]


def test_c31_only_the_variable_that_is_set_adds_its_flag(env, monkeypatch):
    argv = _argv_of_one_call(env, monkeypatch, AGORA_RCLONE_RETRIES="1")
    assert argv[:5] == ["--config", argv[1], "--ask-password=false", "--retries", "1"]
    assert "--low-level-retries" not in argv
    monkeypatch.delenv("AGORA_RCLONE_RETRIES")
    argv = _argv_of_one_call(env, monkeypatch, AGORA_RCLONE_LOW_LEVEL_RETRIES="7")
    assert "--low-level-retries" in argv and argv[argv.index("--low-level-retries") + 1] == "7"
    assert "--retries" not in argv
    argv = _argv_of_one_call(env, monkeypatch, AGORA_RCLONE_RETRIES="2")
    assert argv[argv.index("--retries") + 1] == "2" and argv[argv.index("--low-level-retries") + 1] == "7"


@pytest.mark.parametrize("name,value", [("AGORA_RCLONE_RETRIES", v) for v in ("0", "abc", "11")]
                         + [("AGORA_RCLONE_LOW_LEVEL_RETRIES", v) for v in ("0", "abc", "21")])
def test_c31_a_bad_value_is_unset_one_line_and_no_exit(env, monkeypatch, capsys, name, value):
    argv = _argv_of_one_call(env, monkeypatch, **{name: value})
    assert "--retries" not in argv and "--low-level-retries" not in argv
    store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")      # a second call: still one line
    assert capsys.readouterr().err == f"[agora] {name} 的值不合法，當作未設\n"


# ---- C-37: no retry storm -----------------------------------------------------------------------

SHOW = ("show", "session")


def _show_remote(run, ulid):
    return run("show", "session", f"agora:{ulid}", "--remote")


def test_c37_a_after_the_first_limit_the_next_runs_make_no_calls(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    limit_everything(monkeypatch)
    first = _show_remote(run, ulid)
    after_first = count(env)
    assert after_first >= 1 and state_file().exists()
    codes = {first[0]}
    for _ in range(5):
        code, out, err = _show_remote(run, ulid)
        codes.add(code)
        assert out == ""
    assert count(env) == after_first                      # the other five runs never started rclone
    assert len(codes) == 1                                # and they answer as the first one did (C0: same exit codes)
    assert record()["consecutive"] == 1


def test_c37_c_one_more_call_once_the_window_has_passed(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    limit_everything(monkeypatch)
    _show_remote(run, ulid)
    after_first = count(env)
    advance(monkeypatch, record()["next_retry_at"] - NOW + 1)
    _show_remote(run, ulid)
    assert count(env) == after_first + 1                  # the first call of the new round is limited again
    assert record()["consecutive"] == 2


def test_c37_d_a_broken_record_behaves_like_none(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    state_file().parent.mkdir(parents=True, exist_ok=True)
    state_file().write_text("{ not json")
    code, out, err = _show_remote(run, ulid)
    assert code == 0 and out.strip() and count(env) == 2


def test_c37_b_eight_processes_hit_drive_at_most_once_each_and_later_ones_not_at_all(world, env, monkeypatch):
    (ulid,) = world(1, local=True)
    limit_everything(monkeypatch)
    argv = [sys.executable, "-m", "agora.cli", "show", "session", f"agora:{ulid}", "--remote"]
    procs = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(8)]
    for p in procs:
        p.communicate(timeout=120)
    total = count(env)
    assert 1 <= total <= 8, total
    assert 1 <= record()["consecutive"] <= 8
    subprocess.run(argv, capture_output=True, timeout=120)
    assert count(env) == total


# ---- C-53: a limit is never "not there" ------------------------------------------------------------

def _both_sources(monkeypatch):
    """The two sources of `RateLimited`: a window that is already open, and a run limited just now."""
    return {"gate": lambda: open_window(), "fresh": lambda: limit_everything(monkeypatch)}


@pytest.fixture(params=["gate", "fresh"])
def limited(request, monkeypatch):
    """`limited()` arms one source of `RateLimited`. The test calls it after its setup: the setup is
    another machine's upload and a sync, which must not be limited."""
    return _both_sources(monkeypatch)[request.param]


def test_c53_the_error_cannot_be_read_as_not_found(env, limited):
    limited()
    drive = store.Drive(store.Paths.from_env())
    drive.settings = {"folders": {"agora": "agora"}}
    with pytest.raises(store.RateLimited) as caught:
        drive._run("lsjson", "gdrive:sessions/01ARZ3NDEKTSV4RRFFQ69G5FAV")
    assert caught.value.returncode is None
    assert "directory not found" not in str(caught.value) and "rclone" not in str(caught.value).lower()


def test_c53_a_directed_look_is_failed_not_gone(world, env, limited):
    (ulid,) = world(1, local=True)
    limited()
    drive = store.Drive(store.Paths.from_env())
    with pytest.raises(store.RateLimited):                  # C1c (C-70): a stop leaves the look; it is no `there=None` value
        store._directed_look(drive, ulid)
    with pytest.raises(store.RateLimited):                  # ... and `really_gone` lets it through: still never "gone"
        store.really_gone(drive, ulid, lambda m: None)


def test_c53_a_ulid_that_is_not_on_drive_is_still_not_called_gone_while_limited(world, env, limited):
    world(1, local=True)
    limited()
    drive = store.Drive(store.Paths.from_env())
    stranger = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    with pytest.raises(store.RateLimited):                  # C1c: through, not False; the caller says "unknown", not "gone"
        store.really_gone(drive, stranger, lambda m: None)


def test_c53_delete_session_keeps_the_local_copy_and_the_outbox(world, env, limited):
    (ulid,) = world(1, local=True)
    limited()
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    before = (tree(paths.mirror), tree(paths.outbox), store.Index(paths).known())
    with pytest.raises(store.StoreError) as caught:
        store.delete_session(paths, drive, ulid)
    assert "directory not found" not in str(caught.value) and caught.value.returncode is None
    assert (tree(paths.mirror), tree(paths.outbox), store.Index(paths).known()) == before
    assert (paths.mirror / ulid / "session.md").exists()


def test_c53_segments_are_not_called_gone(world, env, limited):
    (ulid,) = world(1, local=True)
    limited()
    drive = store.Drive(store.Paths.from_env())
    with pytest.raises(store.RateLimited):                  # C1c: a stop through, never True (and no longer False)
        store._segments_gone(drive, ulid, ["raw-gone.json"])


def test_c53_a_sync_marks_nothing_cloud_missing(world, env, monkeypatch, limited):
    ulids = world(2, local=True)
    limited()
    paths = store.Paths.from_env()
    before = (tree(paths.mirror), store.Index(paths).known(), tree(paths.outbox), state_tree(paths))
    store.sync(paths, kick=False, warn=lambda m: None)
    assert (tree(paths.mirror), store.Index(paths).known(), tree(paths.outbox), state_tree(paths)) == before
    assert all(store.Index(paths).cloud_has(u) for u in ulids)


def test_c53_raw_fetch_failure_is_a_plain_error_without_not_found_words(world, env, limited):
    (ulid,) = world(1, local=True)
    limited()
    paths = store.Paths.from_env()
    for p in (paths.mirror / ulid).glob("raw-*"):
        p.unlink()                                  # the raw is not local: it has to come from Drive
    hdr, _ = h.split_document((paths.mirror / ulid / "session.md").read_text(encoding="utf-8"))
    with pytest.raises(store.StoreError) as caught:
        store.ensure_raw_file(paths, store.Drive(paths), ulid, hdr)
    assert "directory not found" not in str(caught.value) and caught.value.returncode != 3
    assert not list((paths.mirror / ulid).glob("raw-*"))


def test_c53_the_returncode_of_the_original_failure_is_not_copied(env, monkeypatch):
    """Mutation guard: had the error carried rclone's own status 3, every `rc == 3` check would read it as gone."""
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    monkeypatch.setenv("FAKE_RCLONE_FAIL_RC", "3")      # the words say limit, the status says not-found: not-found wins
    with pytest.raises(store.StoreError) as caught:
        store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")
    assert not isinstance(caught.value, store.RateLimited) and caught.value.returncode == 3
    assert store.classify(caught.value) == "not-found" and not state_file().exists()


# ---- C-62: no limit, no trace --------------------------------------------------------------------

def test_c62_successful_work_leaves_the_state_directory_as_it_was(world, env, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    before = tree(paths.state)
    assert _show_remote(run, ulid)[0] == 0
    assert run("search", "session")[0] == 0           # a sync, a listing and downloads
    assert {k for k in tree(paths.state) if k.startswith("rate-state.")} == set()
    after = tree(paths.state)
    assert {k: v for k, v in after.items() if k != "last-sync"} == {k: v for k, v in before.items() if k != "last-sync"}


def test_c62_a_clean_state_directory_is_not_even_created_by_a_good_run(env):
    paths = store.Paths.from_env()
    assert not paths.state.exists()
    store.Drive(paths)._run("lsjson", "gdrive:sessions")
    assert not paths.state.exists()


# ---- C-55 (4): a partial limit gates the rest of the same command ----------------------------------

PARTIAL = {"edit": (["--add-tag", "limit-test"], 3, 12), "delete": (["--yes"], 0, 12)}


@pytest.mark.parametrize("action", sorted(PARTIAL))
@pytest.mark.parametrize("message", ["injected failure", LIMIT], ids=["plain", "limit"])
def test_c55_4_a_partial_limit_blocks_the_rest_of_the_same_command(world, env, monkeypatch, run, action, message):
    """The known difference (N1, PM accepted), as C1c answers it (C-33 (A)(B)). Only `lsjson` fails. With plain
    words the codes are today's: `edit` 3 (saved to the outbox), `delete` 0. With the rate-limit words the first
    limited `lsjson` closes the gate and the calls after it are refused, and the command stops with exit 12
    (it was `edit` 2, `delete` 3 in C0): `edit` saves nothing, `delete` removes nothing - the local copy stays
    and nothing is queued for the Drive trash. Nothing is lost: it does less, later."""
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    extra, plain_code, limited_code = PARTIAL[action]
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", message)
    code, out, err = run(action, "session", f"agora:{ulid}", *extra)
    assert code == (limited_code if message == LIMIT else plain_code), err
    if message != LIMIT:
        assert not state_file().exists()
        return
    lsjson = [c for c in calls(env) if "lsjson" in c]
    assert len(lsjson) == 1 and calls(env)[-1] == lsjson[0], calls(env)       # nothing went to Drive after it
    assert state_file().exists() and out == ""
    assert len([l for l in err.splitlines() if l.startswith("agora-rate-limited ")]) == 1     # C-73: one machine line
    if action == "edit":
        assert store.outbox_ulids(paths) == set()
    else:
        assert store.queued_for_trash(paths) == set() and (paths.mirror / ulid).exists()
