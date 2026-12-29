import _guard  # noqa: F401  (must stay the first line: the isolation guard)

"""#870: a due plain `search` hands its sync to a detached child and answers from the local index.

Design `docs/design-notes/870-slow-remote-search.md` (§4 C-870-1..16). Every test name starts with the contract it
holds. Fake rclone only (a listing that is slow on purpose); `AGORA_SYNC=inline` is the conftest default, so a test
that wants the background path starts with `background` (it unsets it). The tests that need a real child process
(C-870-1, 2, 7) wait for the very process they started (`Popen.wait`), never for a clock; the others replace
`store._spawn_background_sync` with a counter."""

import os
import subprocess
import time
from pathlib import Path

import pytest

from agora import inflight, store, sync_child
from _deadline_744_world import calls, machine_state, run, slow, env  # noqa: F401
from test_inflight_744 import release, start_holder
from test_segment_write import _header, data_of

BUSY_LINE = "[agora] 另一個 agora 正在列 Drive，這次用本機索引"
BG_WORDS = "改在背景進行"
PREFIX_611 = "[agora] 本機索引"        # test_search_stale_611.PREFIX: the #611 C-4 lines start with it
README = Path(__file__).resolve().parents[2] / "README.md"
NOW = float(int(time.time()))


_serial = iter(range(1000))


def _put(paths, title: str) -> str:
    """One session in `paths`' outbox and mirror, with a source of its own (equal sources are one row in a search)."""
    hdr = _header(title)
    hdr["agora"]["source"]["session_id"] = f"ses_{next(_serial)}"
    folder = store.stage(paths, hdr, f"## user\n{title}\n", data_of(1, tag=len(title)))
    store.remember(paths, folder)
    return folder.name


def push_more(tmp_path, monkeypatch, n: int = 1) -> list[str]:
    """`n` sessions another machine puts on Drive."""
    with monkeypatch.context() as m:
        m.setenv("AGORA_CACHE_DIR", str(tmp_path / "other" / "cache"))
        m.setenv("AGORA_STATE_DIR", str(tmp_path / "other" / "state"))
        p = store.Paths.from_env()
        ulids = [_put(p, f"s{next(_serial)}") for _ in range(n)]
        store.upload_batch(store.Drive(p), p)
    (tmp_path / "calls.log").unlink(missing_ok=True)
    return sorted(ulids)


@pytest.fixture
def world(env, tmp_path, monkeypatch, capsys):
    """`make(n, local=False)`: n sessions on Drive; with `local=True` this machine has them too, and no `last-sync`."""
    def make(n: int, *, local: bool = False) -> list[str]:
        ulids = push_more(tmp_path, monkeypatch, n)
        if local:
            store.sync(paths_(), kick=False)
            (paths_().state / "last-sync").unlink(missing_ok=True)
        (tmp_path / "calls.log").unlink(missing_ok=True)
        capsys.readouterr()
        return ulids
    return make


@pytest.fixture
def background(monkeypatch):
    """The background path: what the conftest sets for every unit test is taken away."""
    monkeypatch.delenv("AGORA_SYNC", raising=False)


@pytest.fixture
def spawned(monkeypatch, background):
    """Counts the children `sync_or_defer` would start, without starting one."""
    made: list[store.Paths] = []

    def fake(paths):
        made.append(paths)
        (paths.state / "bg-sync-attempt").touch()
        return True
    monkeypatch.setattr(store, "_spawn_background_sync", fake)
    return made


@pytest.fixture
def children(monkeypatch, background):
    """The real children: every `agora.sync_child` Popen is kept, so a test waits for that very process."""
    made: list[subprocess.Popen] = []
    real = subprocess.Popen

    def spy(*a, **k):
        proc = real(*a, **k)
        if "agora.sync_child" in a[0]:
            made.append(proc)
        return proc
    monkeypatch.setattr(store.subprocess, "Popen", spy)
    yield made
    for proc in made:               # a test that failed half way leaves nothing behind
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def paths_() -> store.Paths:
    return store.Paths.from_env()


def stamp(seconds_ago: float) -> None:
    """`last-sync` as it would be `seconds_ago` seconds ago (due once it is >= the 300 s throttle)."""
    p = paths_()
    p.state.mkdir(parents=True, exist_ok=True)
    (p.state / "last-sync").write_text(str(store.now() - seconds_ago))


def ids(out: str) -> set[str]:
    import json
    return {row["id"].split(":")[1] for row in json.loads(out)}


def search(run_, *extra):
    return run_("search", "session", "--json", *extra)


def finish(children_: list[subprocess.Popen]) -> None:
    for proc in children_:
        assert proc.wait(timeout=120) == 0


@pytest.fixture
def due(world, tmp_path, monkeypatch):
    """Two sessions synced here, one more on Drive since; `last-sync` 600 s ago (due, inside the 3600 s limit)."""
    have = world(2, local=True)
    new = push_more(tmp_path, monkeypatch)
    stamp(600)
    return have, new[0]


# ---- C-870-1: due + local index + slow listing: answered from the local index, one line says so -----------------

def test_c870_1_a_due_search_answers_from_the_local_index_and_says_it_runs_in_the_background(
        due, env, monkeypatch, run, children):
    have, new = due
    slow(monkeypatch, "lsjson", 3)
    code, out, err = search(run)
    assert code == 0
    assert ids(out) == set(have), "the rows come from the local index: the session pushed since is not in them"
    said = [l for l in err.splitlines() if BG_WORDS in l]
    assert len(said) == 1 and "分鐘前" in said[0]
    assert not said[0].startswith(PREFIX_611)
    assert len(children) == 1
    finish(children)


# ---- C-870-2: the child finishes the round; the next search has it ----------------------------------------------

def test_c870_2_the_background_child_syncs_and_the_next_search_has_the_new_session(due, env, monkeypatch, run, children):
    have, new = due
    slow(monkeypatch, "lsjson", 3)
    before = float((paths_().state / "last-sync").read_text())
    code, out, err = search(run)
    assert code == 0 and new not in ids(out)
    child = children[0]
    assert os.getsid(child.pid) == child.pid, "the child leads its own session: the parent's end does not take it along"
    finish(children)
    assert float((paths_().state / "last-sync").read_text()) > before
    code, out, err = search(run)
    assert code == 0 and new in ids(out) and BG_WORDS not in err
    assert len(children) == 1, "the throttle is not due any more: no second child"


# ---- C-870-3: AGORA_SYNC=inline: the foreground does the round --------------------------------------------------

def test_c870_3_inline_syncs_in_the_foreground_and_starts_nothing(due, monkeypatch, run, spawned):
    have, new = due
    monkeypatch.setenv("AGORA_SYNC", "inline")
    code, out, err = search(run)
    assert code == 0 and new in ids(out)
    assert spawned == [] and BG_WORDS not in err


# ---- C-870-4: nothing to answer from (never synced, or an empty index): the foreground does it -----------------

def test_c870_4_never_synced_goes_to_the_foreground(world, tmp_path, monkeypatch, run, spawned):
    have = world(2, local=True)             # `last-sync` is gone
    new = push_more(tmp_path, monkeypatch)[0]
    code, out, err = search(run)
    assert code == 0 and ids(out) == set(have) | {new}
    assert spawned == [] and BG_WORDS not in err


def test_c870_4_an_empty_index_goes_to_the_foreground(world, monkeypatch, run, spawned):
    remote = world(2)                       # on Drive, never pulled here
    stamp(600)
    code, out, err = search(run)
    assert code == 0 and ids(out) == set(remote)
    assert spawned == [] and BG_WORDS not in err


# ---- C-870-5: not due: nothing started, `inflight` not touched, no line -----------------------------------------

def test_c870_5_inside_the_throttle_nothing_starts_and_inflight_is_not_looked_at(due, run, spawned):
    have, new = due
    stamp(10)
    holder = start_holder(paths_().state)
    try:
        code, out, err = search(run)
    finally:
        release(holder)
    assert code == 0 and ids(out) == set(have)
    assert spawned == []
    assert BG_WORDS not in err and BUSY_LINE not in err, "a round that is not due does not ask for the lock"


# ---- C-870-6: somebody lists already (#873): its line, no child -------------------------------------------------

def test_c870_6_a_busy_state_directory_gives_the_873_line_and_starts_nothing(due, run, spawned):
    have, new = due
    holder = start_holder(paths_().state)
    try:
        code, out, err = search(run)
    finally:
        release(holder)
    assert code == 0 and ids(out) == set(have)
    assert BUSY_LINE in err.splitlines() and BG_WORDS not in err
    assert spawned == []


def test_c870_6_the_child_holds_inflight_while_it_lists_and_a_search_meanwhile_starts_no_second_one(
        due, env, monkeypatch, run, children):
    have, new = due
    slow(monkeypatch, "lsjson", 3)
    search(run)
    child = children[0]
    while not calls(env) and child.poll() is None:      # its first rclone call is made inside `hold`
        time.sleep(0.05)
    assert child.poll() is None, "the child ended before it listed"
    with inflight.hold(paths_().state) as got:
        assert got == "busy", "a detached round holds the state directory for as long as it lists"
    attempt = paths_().state / "bg-sync-attempt"
    old = time.time() - store.background_sync_interval_seconds() - 5   # #1044: max(BG_SYNC_RETRY_S, 節流秒數)
    os.utime(attempt, (old, old))
    code, out, err = search(run)
    assert code == 0 and BUSY_LINE in err.splitlines() and BG_WORDS not in err
    assert len(children) == 1
    finish(children)


# ---- C-870-7: one attempt per max(BG_SYNC_RETRY_S, the throttle) -----------------------------------------------

def test_c870_7_a_second_due_search_inside_the_retry_window_starts_no_second_child(due, env, monkeypatch, run, children):
    have, new = due
    code, _, err = search(run)
    assert code == 0 and BG_WORDS in err
    finish(children)
    stamp(600)                      # the child's success moved `last-sync`: due again
    code, out, err = search(run)
    assert code == 0 and BG_WORDS not in err and BUSY_LINE not in err
    assert len(children) == 1, "inside the retry window: no second child, and no second line"
    attempt = paths_().state / "bg-sync-attempt"
    old = time.time() - store.background_sync_interval_seconds() - 5   # #1044: the retry window is the throttle here
    os.utime(attempt, (old, old))
    code, out, err = search(run)
    assert code == 0 and BG_WORDS in err and len(children) == 2, "past the window it tries again"
    finish(children)


# ---- C-870-8: #611 C-4 does not move -----------------------------------------------------------------------------

def test_c870_8_the_background_path_prints_none_of_the_611_lines(due, monkeypatch, run, spawned):
    stamp(20 * 60)                  # older than the 15 minutes `--no-sync` warns at
    monkeypatch.setenv("AGORA_STALE_SYNC_MINUTES", "abc")      # and it is not even read
    code, out, err = search(run)
    assert code == 0 and BG_WORDS in err
    lines = err.splitlines()
    assert not [l for l in lines if l.startswith(PREFIX_611)]
    assert "不是正整數" not in err
    assert [l for l in lines if BG_WORDS in l] == [
        "[agora] 到期的同步改在背景進行，這次先用本機索引（上次同步在 20 分鐘前）"]


# ---- C-870-9: the background deadline runs out in the listing: nothing moves -----------------------------------

def test_c870_9_a_deadline_that_runs_out_in_the_listing_moves_nothing_and_the_next_search_tries_again(
        due, env, monkeypatch, run, spawned, capsys):
    p = paths_()
    last = (p.state / "last-sync").read_text()
    before = machine_state(p)
    slow(monkeypatch, "lsjson", 5)
    monkeypatch.setattr(sync_child, "BACKGROUND_SYNC_DEADLINE_S", 1)
    sync_child.main(["--background"])           # the exit code is not part of the contract
    capsys.readouterr()
    assert (p.state / "last-sync").read_text() == last, "an out-of-time round does not claim it synced"
    record = p.state / "bg-sync-error"          # #1044 C-7: the one thing a stopped round writes
    assert record.exists() and record.read_text(encoding="utf-8").startswith("DeadlineExceeded ")
    record.unlink()
    assert machine_state(p) == before, "no half file in the mirror, the index or the state directory"
    attempt = p.state / "bg-sync-attempt"
    attempt.touch()
    old = time.time() - store.background_sync_interval_seconds() - 5   # #1044: max(BG_SYNC_RETRY_S, 節流秒數)
    os.utime(attempt, (old, old))
    code, out, err = search(run)
    assert code == 0 and BG_WORDS in err and len(spawned) == 1


# ---- C-870-10: other read commands: `--strict` starts no child, a due `show` starts exactly one (#1044) ---------

def test_c870_10_strict_starts_no_child_and_a_due_show_starts_exactly_one(due, run, spawned):
    have, new = due
    code, out, err = search(run, "--strict")
    assert code == 0 and new in ids(out) and spawned == []
    stamp(4000)                     # due, and old enough for `show` to say the round is in the background
    paths = paths_()
    attempted = paths.state / "bg-sync-attempt"
    attempted.unlink(missing_ok=True)
    code, out, err = run("show", "session", f"agora:{have[0]}")
    assert code == 0
    assert len(spawned) == 1, "a due `show` offers the whole round to one background child (#1044 C-5)"
    assert spawned[0] == paths, "the child is handed this machine's paths: it is the background sync's own entry"
    assert [l for l in err.splitlines() if BG_WORDS in l] == [], "the #870 line belongs to plain `search`"
    assert "已在背景啟動同步" in err, "the stale warning says the round was handed over"


# ---- C-870-11: the limit is a constant --------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["1", "0", "abc"])
def test_c870_11_the_limit_environment_variable_is_not_read(due, monkeypatch, run, spawned, value):
    monkeypatch.setenv("AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS", value)
    stamp(3000)
    code, out, err = search(run)
    assert code == 0 and BG_WORDS in err and len(spawned) == 1
    assert "AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS" not in err


def test_c870_11_exactly_the_limit_is_still_background_one_second_more_is_not(due, monkeypatch, run, spawned):
    have, new = due
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    (paths_().state / "last-sync").write_text(str(NOW - store.BACKGROUND_MAX_AGE_S))
    code, out, err = search(run)
    assert code == 0 and BG_WORDS in err and len(spawned) == 1 and new not in ids(out)
    (paths_().state / "last-sync").write_text(str(NOW - store.BACKGROUND_MAX_AGE_S - 1))
    code, out, err = search(run)
    assert code == 0 and BG_WORDS not in err and len(spawned) == 1 and new in ids(out)


# ---- C-870-12: older than the limit: the foreground, first call has it ----------------------------------------

def test_c870_12_an_index_past_the_limit_syncs_in_the_foreground(due, run, spawned):
    have, new = due
    assert store.BACKGROUND_MAX_AGE_S == 3600
    stamp(3000)
    code, out, err = search(run)
    assert code == 0 and BG_WORDS in err and new not in ids(out) and len(spawned) == 1
    stamp(3601)
    code, out, err = search(run)
    assert code == 0 and new in ids(out) and BG_WORDS not in err
    assert len(spawned) == 1


# ---- C-870-13: `--no-sync` (memrecall, the twin contract) and `--strict` never start a child -----------------

@pytest.mark.parametrize("argv", [
    ("search", "session", "--json", "--fingerprint", "--no-sync"),                                  # memrecall
    ("search", "session", "--filter", "tags=x", "--sort", "updated", "--json", "--no-sync"),        # twin contract
])
def test_c870_13_no_sync_shapes_do_not_start_a_child_or_touch_drive(due, env, monkeypatch, run, spawned, argv):
    have, new = due
    slow(monkeypatch, "lsjson", 5)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")        # any rclone call at all fails
    code, out, err = run(*argv)
    assert code == 0
    assert spawned == [] and BG_WORDS not in err
    assert calls(env) == []


# ---- C-870-14: `--strict` is the authority: the foreground, even when somebody lists -------------------------------

def test_c870_14_strict_has_the_new_session_on_the_first_call_even_when_the_state_is_busy(due, run, spawned):
    have, new = due
    code, out, err = search(run, "--strict")
    assert code == 0 and new in ids(out) and spawned == []
    holder = start_holder(paths_().state)
    try:
        stamp(600)
        code, out, err = search(run, "--strict")
    finally:
        release(holder)
    assert code == 0 and new in ids(out)
    assert BUSY_LINE not in err and BG_WORDS not in err and spawned == []


# ---- C-870-15: AGORA_SYNC=inline inside the limit: the new session on the first call ------------------------------

def test_c870_15_inline_inside_the_limit_has_the_new_session_on_the_first_call(due, monkeypatch, run, spawned):
    have, new = due
    monkeypatch.setenv("AGORA_SYNC", "inline")
    stamp(900)
    code, out, err = search(run)
    assert code == 0 and new in ids(out) and spawned == []


def test_c870_15_the_readme_names_the_variable():
    text = README.read_text(encoding="utf-8")
    assert "AGORA_SYNC=inline" in text


# ---- C-870-16: #222 does not retreat -----------------------------------------------------------------------------

def test_c870_16_a_session_waiting_for_its_index_row_is_in_the_first_background_answer(due, run, spawned):
    have, new = due
    p = paths_()
    lost = have[0]
    store.Index(p).drop(lost)
    marker_dir = p.cache / store.PENDING_INDEX
    marker_dir.mkdir(parents=True, exist_ok=True)
    (marker_dir / lost).touch()
    code, out, err = search(run)
    assert code == 0 and BG_WORDS in err
    assert lost in ids(out), "`index_pending` ran before the background branch answered"
    assert not (marker_dir / lost).exists()


# ---- C-870-17: a child that cannot be started: the foreground does the round ---------------------------------------

def test_c870_17_a_child_that_cannot_be_started_syncs_in_the_foreground_and_says_nothing_about_the_background(
        due, monkeypatch, run, background):
    have, new = due

    real = subprocess.Popen

    def cannot(*a, **k):
        if "agora.sync_child" in a[0]:      # `subprocess.Popen` is the module's: the fake rclone goes through it too
            raise OSError("no more processes")
        return real(*a, **k)
    monkeypatch.setattr(store.subprocess, "Popen", cannot)
    code, out, err = search(run)
    assert code == 0
    assert BG_WORDS not in err, "no child runs: the line would be a lie"
    assert new in ids(out), "the foreground round ran, so the session pushed since is in the first answer"
    assert float((paths_().state / "last-sync").read_text()) > store.now() - 60
