import _guard

"""#744 PR-C1d-2 "被擋那一類的時刻" (design `744-backoff-status.md`, C-75; with §8 Q-1 and the C-26 / C-32 / C-34 v2 /
C-68 (a) / C-71 / C-72 wording that follows it).

`Hold.until` is the timer of the kind of call that was stopped (a read: `next_retry_at`, a write:
`write_not_before`), `Hold.at(kind)` is the one rule that picks, and the four places that print a time
(`remote_exit.marker`, `RateLimited.__init__`, the `sync` fall-back line, the uploader's two lines) go through
them. The clock is an injected `wall` or `AGORA_NOW`; the random part of a window is `rng=0`: nothing sleeps.
Every test name starts with the contract it holds."""

import ast
import json
import math
import time
from pathlib import Path

import pytest

from agora import background, backoff, cli, remote_exit, store
from agora.backoff import Hold
from _deadline_744_world import calls, marker_lines, run, world, env  # noqa: F401
from test_background import _staged
from test_rate_limited_exit_744 import (RATE_RE, agent, _id, _import_argv, drive_dirs,  # noqa: F401
                                        one_marker, rate_lines)

NOW = float(int(time.time()))
BASE = 5.0
LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
SRC = Path(store.__file__).parent
README = (Path(cli.__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(backoff, "_warned", set())
    monkeypatch.setattr(background, "_said_limited", False)
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    remote_exit.reset()


def make(state, *, t=NOW, rng=0.0):
    clock = {"t": t}
    bo = backoff.Backoff(state, "default", backoff.BackoffConfig(base=BASE, cap=300.0), wall=lambda: clock["t"],
                         rng=lambda: rng)
    return bo, clock


def put(state, **over) -> dict:
    record = {"v": 1, "scope": "default", "next_retry_at": NOW + 60, "consecutive": 1, "last_at": NOW,
              "last_hint_seconds": None, **over}
    state.mkdir(parents=True, exist_ok=True)
    (state / backoff.STATE_FILE).write_text(json.dumps(record))
    return record


def between(ahead: float = 3.4) -> dict:
    """A record whose read timer is over and whose write timer is `ahead` seconds away (AGORA_NOW = NOW):
    a read goes, a write is stopped. `ahead` is fractional on purpose: the time shown is rounded up."""
    state = store.Paths.from_env().state
    return put(state, next_retry_at=NOW + ahead - BASE, write_not_before=NOW + ahead, last_at=NOW - BASE - 1)


def inside(ahead: float = 30.2) -> dict:
    """Both timers still to come: the read at NOW + ahead, the write one `base` later."""
    state = store.Paths.from_env().state
    return put(state, next_retry_at=NOW + ahead, write_not_before=NOW + ahead + BASE)


def record() -> dict:
    return json.loads((store.Paths.from_env().state / backoff.STATE_FILE).read_text())


def lasts_sync() -> None:
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(NOW))


def _detached(monkeypatch) -> list:
    """The normal mode, where the uploader would be a detached process: it is recorded, not started. Unlike
    the helper of `test_rate_limited_exit_744`, an rclone call still runs (`delete` asks Drive before it queues)."""
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    started, real = [], background.subprocess.Popen

    def popen(cmd, *a, **k):
        if "agora.background" in cmd:
            started.append(cmd)
            return None
        return real(cmd, *a, **k)
    monkeypatch.setattr(background.subprocess, "Popen", popen)
    return started


def held(kind="read", *, t=NOW + 30.2, write=NOW + 30.2 + BASE, retry_after=31) -> Hold:
    return Hold(next_retry_at=t, retry_after=retry_after, consecutive=1, scope="default", write_not_before=write,
                kind=kind)


# ---- C-75: the one rule, `Hold.at` and `Hold.until` ----------------------------------------------

def test_c75_between_the_timers_a_write_is_held_until_its_own_timer_and_a_read_is_not_held(tmp_path):
    bo, clock = make(tmp_path / "state")
    bo.failed(started_at=NOW, hint_seconds=None)                      # rng 0: read NOW + 5, write NOW + 10
    clock["t"] = NOW + 7
    rec = json.loads((tmp_path / "state" / backoff.STATE_FILE).read_text())
    assert rec["write_not_before"] - rec["next_retry_at"] == BASE
    assert bo.check("read") is None
    hold = bo.check("write")
    assert hold.kind == "write" and hold.until == rec["write_not_before"] == hold.write_not_before


def test_c75_inside_the_window_a_read_hold_waits_for_the_read_timer_and_says_the_write_one_on_request(tmp_path):
    bo, clock = make(tmp_path / "state")
    bo.failed(started_at=NOW, hint_seconds=None)
    clock["t"] = NOW + 1
    rec = json.loads((tmp_path / "state" / backoff.STATE_FILE).read_text())
    hold = bo.check("read")
    assert hold.kind == "read" and hold.until == rec["next_retry_at"]
    assert hold.at("read") == rec["next_retry_at"] and hold.at("write") == rec["write_not_before"]


def test_c75_a_fresh_limit_holds_until_the_timer_of_the_kind_that_was_limited(tmp_path):
    for kind, key in (("write", "write_not_before"), ("read", "next_retry_at")):
        bo, clock = make(tmp_path / kind)
        hold = bo.failed(started_at=NOW, hint_seconds=None, kind=kind)
        rec = json.loads((tmp_path / kind / backoff.STATE_FILE).read_text())
        assert hold.kind == kind and hold.until == rec[key]
        assert hold.at("write") == rec["write_not_before"] and hold.at("read") == rec["next_retry_at"]


def test_c75_a_c0_record_has_one_timer_so_both_kinds_say_the_same_time(tmp_path):
    state = tmp_path / "state"
    put(state, next_retry_at=NOW + 60)                                 # no write_not_before: C0's format
    bo, clock = make(state)
    assert bo.check("read").until == bo.check("write").until == NOW + 60


def test_c75_a_hold_built_without_a_kind_is_a_read_and_without_a_write_timer_both_kinds_agree():
    plain = Hold(next_retry_at=NOW + 9, retry_after=9, consecutive=1, scope="default", write_not_before=NOW + 14)
    assert plain.kind == "read" and plain.until == NOW + 9
    bare = Hold(next_retry_at=NOW + 9, retry_after=9, consecutive=1, scope="default", kind="write",
                write_not_before=None)
    assert bare.until == bare.at("write") == NOW + 9


def test_c75_the_invariant_holds_for_the_four_holds_check_and_failed_hand_out(tmp_path):
    bo, clock = make(tmp_path / "a", rng=0.3)                          # a fractional window: the rounding shows
    made = [bo.failed(started_at=NOW, hint_seconds=None, kind="read"),
            bo.failed(started_at=NOW, hint_seconds=None, kind="write")]
    clock["t"] = NOW + 1.3
    made += [bo.check("read"), bo.check("write")]
    for hold, now in zip(made, (NOW, NOW, NOW + 1.3, NOW + 1.3)):
        assert hold.retry_after == max(0, math.ceil(hold.until - now)), hold
    assert made[2].retry_after >= 1 and made[3].retry_after >= 1       # `check` only answers while the timer is to come


def test_c75_a_hold_is_a_snapshot_it_does_not_move_when_the_clock_passes_its_time(tmp_path, monkeypatch):
    bo, clock = make(tmp_path / "state")
    hold = bo.failed(started_at=NOW, hint_seconds=None, kind="write")
    before = (hold.retry_after, hold.until, hold.at("read"), hold.at("write"))
    clock["t"] = hold.until + 100
    monkeypatch.setenv("AGORA_NOW", str(hold.until + 100))
    assert (hold.retry_after, hold.until, hold.at("read"), hold.at("write")) == before
    assert bo.check("write") is None                                   # a new answer takes a new call


# ---- C-75: the four places that print a time ---------------------------------------------------

def test_c75_a_write_held_command_prints_a_next_that_is_not_in_the_past_and_means_the_write_timer(drive_dirs, agent,
                                                                                                capsys, monkeypatch):
    started = _detached(monkeypatch)
    lasts_sync()
    rec = between()
    code = cli.main(_import_argv("ses_a"))
    out, err = capsys.readouterr()
    assert code == 0 and started == []
    line = one_marker(err, "upload", out.strip(), kind="write")
    stamp = line.split(" next=")[1].split(" ")[0]
    assert stamp == backoff.utc_stamp(rec["write_not_before"]) != backoff.utc_stamp(rec["next_retry_at"])
    assert backoff.utc_stamp(NOW) <= stamp                             # C-32: not already over
    assert line.endswith(f"retry_after_seconds={math.ceil(rec['write_not_before'] - NOW)}")
    assert f"到 {stamp} 之後的下一個指令會送" in err                   # the C-60 line says the same time


def test_c75_a_push_whose_write_is_held_between_the_timers_prints_the_write_timer(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    folder = store.stage(paths, store.Index(paths).header(ulid), "## user\n新版\n", b'{"x": 3}', update=True)
    store.remember(paths, folder)
    lasts_sync()
    rec = between()
    code, out, err = run("push", "session", _id(ulid))
    assert code == 12, err
    line = one_marker(err, "push", _id(ulid), kind="write")
    assert line.split(" next=")[1].startswith(backoff.utc_stamp(rec["write_not_before"]))
    assert line.endswith(f"retry_after_seconds={math.ceil(rec['write_not_before'] - NOW)}")


def test_c75_a_write_that_a_fresh_limit_stopped_prints_the_write_timer_too(world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    folder = store.stage(paths, store.Index(paths).header(ulid), "## user\n新版\n", b'{"x": 3}', update=True)
    store.remember(paths, folder)
    lasts_sync()
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "copy")                     # only the write is limited
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    code, out, err = run("push", "session", _id(ulid))
    assert code == 12, err
    one_marker(err, "push", _id(ulid), kind="write")
    rec = record()
    assert rec["write_not_before"] > rec["next_retry_at"]              # so the line above is not the read timer by luck


def test_c75_a_read_held_command_still_prints_the_read_timer(world, env, monkeypatch, run):
    (ulid,) = world(1, local=False)                                    # not on this machine: `show` asks Drive
    rec = inside()
    code, out, err = run("show", "session", _id(ulid))
    assert code == 12, err
    line = one_marker(err, "show", _id(ulid))
    assert line.split(" next=")[1].startswith(backoff.utc_stamp(rec["next_retry_at"]))
    assert backoff.utc_stamp(rec["next_retry_at"]) != backoff.utc_stamp(rec["write_not_before"])
    assert line.endswith(f"retry_after_seconds={math.ceil(rec['next_retry_at'] - NOW)}")


def test_c75_the_four_places_print_one_time_for_one_write_hold(env, monkeypatch, capsys):
    paths = store.Paths.from_env()
    rec = inside()
    wstamp, rstamp = backoff.utc_stamp(rec["write_not_before"]), backoff.utc_stamp(rec["next_retry_at"])
    assert wstamp != rstamp
    hold = store.rate_hold(paths, "write")
    assert hold.kind == "write"
    err = store.RateLimited(hold)
    assert wstamp in str(err) and rstamp not in str(err)                                     # (2)
    assert f"next={wstamp} " in remote_exit.marker("upload", err)                           # (1)
    assert background._until(hold) == wstamp                                                 # (4)
    assert background._stop_if_limited(paths) is True
    assert f"到 {wstamp} 再試" in capsys.readouterr().err
    assert background._say_limited_once(hold) is None
    assert f"到 {wstamp} 之後的下一個指令會送" in capsys.readouterr().err
    fallback = []

    def limited_round(*a, **k):
        raise store.RateLimited(hold)
    monkeypatch.setattr(store, "_sync_round", limited_round)
    index = store.sync(paths, kick=False, strict=False, warn=fallback.append)                # (3)
    assert isinstance(index.offline_error, store.RateLimited)
    assert fallback == [f"遠端限流中，改查本機索引（{wstamp} 之後再試）"]


def test_c75_the_fall_back_line_of_sync_names_the_read_timer_for_a_read_hold(env, monkeypatch):
    paths = store.Paths.from_env()
    inside()
    hold = store.rate_hold(paths, "read")
    assert hold.kind == "read"
    monkeypatch.setattr(store, "_sync_round", lambda *a, **k: (_ for _ in ()).throw(store.RateLimited(hold)))
    said = []
    store.sync(paths, kick=False, strict=False, warn=said.append)
    assert said == [f"遠端限流中，改查本機索引（{backoff.utc_stamp(hold.next_retry_at)} 之後再試）"]


# ---- C-75: the uploader waits for a write, whatever the batch was stopped on ---------------------

def test_c75_the_uploader_names_the_write_timer_for_a_hold_that_a_read_made(env, capsys):
    paths = store.Paths.from_env()
    hold = held("read", t=NOW + 30.0, write=NOW + 35.0)
    assert background._until(hold) == backoff.utc_stamp(NOW + 35.0)
    assert background._stop_if_limited(paths, hold) is True
    err = capsys.readouterr().err
    assert f"到 {backoff.utc_stamp(NOW + 35.0)} 再試" in err and backoff.utc_stamp(NOW + 30.0) not in err


def test_c75_the_uploader_line_of_a_batch_stopped_on_a_read_call_says_the_write_gate_time(env, monkeypatch, capsys):
    """The batch's first read-kind call (the md5 confirmation's `lsjson`) is limited: `e.hold.kind` is `read`
    (C-70 ⑤ keeps using it), yet the line must be the time the write gate opens, `record()["write_not_before"]`."""
    paths = store.Paths.from_env()
    _staged(paths)
    seen = []
    real = background._stop_if_limited
    monkeypatch.setattr(background, "_stop_if_limited", lambda p, h=None: seen.append(h) or real(p, h))
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    assert background.run(paths, notices=True) == 0
    err = capsys.readouterr().err
    assert [h.kind for h in seen if h is not None] == ["read"], seen      # the one `e.hold` of C-70 ⑤
    rec = record()
    assert rec["write_not_before"] > rec["next_retry_at"]
    assert f"到 {backoff.utc_stamp(rec['write_not_before'])} 再試" in err
    assert backoff.utc_stamp(rec["next_retry_at"]) not in err


# ---- Q-1: a non-inline `delete` that a window stopped says so on the machine line ----------------

def test_q1_a_detached_delete_between_the_timers_is_exit_0_with_the_upload_marker_and_no_failure_line(
        world, env, monkeypatch, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    started = _detached(monkeypatch)
    lasts_sync()
    rec = between()
    code, out, err = run("delete", "session", _id(ulid), "--yes")
    assert code == 0 and started == [], err
    assert store.queued_for_trash(paths) == {ulid}
    line = one_marker(err, "upload", kind="write")                    # no id: one delete names several
    assert line.split(" next=")[1].startswith(backoff.utc_stamp(rec["write_not_before"]))
    assert err.count("遠端限流中，這筆留在 outbox") == 1                 # C-60's line, once, unchanged
    assert "背景上傳啟動失敗" not in err                                 # that one stays with the exit 3 of an inline run


def test_q1_the_machine_line_of_a_detached_delete_is_one_line_for_two_ids(world, env, monkeypatch, run):
    ulids = world(2, local=True)
    _detached(monkeypatch)
    lasts_sync()
    between()
    code, out, err = run("delete", "session", *map(_id, ulids), "--yes")
    assert code == 0
    assert len(rate_lines(err)) == 1 and RATE_RE.match(rate_lines(err)[0])


# ---- C-75: nobody new prints a raw timer ---------------------------------------------------------

#: D-h (1): the files and functions that may read a raw `.next_retry_at` / `.write_not_before` outside `backoff.py`.
#: Empty: `outbox status --json` gets both timers through `StateView.at("read")` and `.writes_at`, never by name.
RAW_TIMER_READERS: set[tuple[str, str]] = set()
#: D-h (2): the `utc_stamp(` calls that format a moment which is no back-off timer (the snapshot's own clock,
#: and #1044 C-7's record of when the background round gave up - the same "now", not a window).
NOT_A_TIMER = {("outbox_status.py", "snapshot"), ("store.py", "note_bg_sync_error")}
_RAW = ("next_retry_at", "write_not_before")


def raw_timer_scan(source: str, name: str) -> tuple[list[str], list[str]]:
    """(violations, the `utc_stamp(` calls seen) of one source text - D-h's three rules, as a function so it can be
    tried on strings. (1) a raw timer attribute is read only by a listed function; (2) every `utc_stamp(` argument has no
    raw name and goes through `.until`, `.at(` or `.writes_at` (or the call is in `NOT_A_TIMER`); (3) `utc_stamp` is
    not imported under another name, not taken by reference and not looked up by string. Calls are found through the
    module under any alias as well as through a renamed function."""
    tree = ast.parse(source)
    parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}

    def function_of(node):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node.name
        return ""

    modules, funcs = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for a in node.names:
                if (node.module or "").split(".")[-1] == "backoff" and a.name == "utc_stamp":
                    funcs.add(a.asname or a.name)
                    if a.asname:
                        return [f"{name}: utc_stamp imported as {a.asname}"], []
                if a.name == "backoff":
                    modules.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[-1] == "backoff":
                    modules.add(a.asname or a.name.split(".")[-1])
    bad, seen, called = [], [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            if (isinstance(fn, ast.Name) and fn.id in funcs) or (
                    isinstance(fn, ast.Attribute) and fn.attr == "utc_stamp" and isinstance(fn.value, ast.Name)
                    and fn.value.id in modules):
                called.add(id(fn))
                text = ast.unparse(node)
                seen.append(text)
                if any(r in text for r in _RAW):
                    bad.append(f"{name}: utc_stamp of a raw timer: {text}")
                elif not (".until" in text or ".at(" in text or ".writes_at" in text) and (name, function_of(node)) not in NOT_A_TIMER:
                    bad.append(f"{name}: utc_stamp of something that is not a timer rule: {text}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _RAW and (name, function_of(node)) not in RAW_TIMER_READERS:
            bad.append(f"{name}: raw timer read in {function_of(node) or '<module>'}: {ast.unparse(node)}")
        if isinstance(node, ast.Attribute) and node.attr == "utc_stamp" and id(node) not in called:
            bad.append(f"{name}: utc_stamp by reference: {ast.unparse(node)}")
        elif isinstance(node, ast.Name) and node.id == "utc_stamp" and id(node) not in called and node.id not in funcs:
            bad.append(f"{name}: utc_stamp by reference")
        elif isinstance(node, ast.Constant) and node.value == "utc_stamp":
            bad.append(f"{name}: utc_stamp looked up by string")
    return bad, seen


def test_c75_no_source_file_but_backoff_formats_a_raw_timer():
    """D-h: outside `backoff.py`, every `utc_stamp(` argument goes through `Hold.until`, `Hold.at(` or `StateView.writes_at`
    (the one call that formats the snapshot's own clock is on the `NOT_A_TIMER` list), nobody reads a raw timer
    attribute, and `utc_stamp` is never renamed or taken by reference."""
    bad, seen = [], []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "backoff.py":
            continue
        found, calls_ = raw_timer_scan(path.read_text(encoding="utf-8"), path.name)
        bad += found
        seen += [(path.name, c) for c in calls_]
    assert bad == []
    assert {name for name, _ in seen} >= {"remote_exit.py", "store.py", "background.py"}, seen
    assert len(seen) >= 4, seen


def test_c75_the_scan_itself_catches_what_it_is_for():
    """D-h's改壞 rows, as strings fed to the scan (the real source is not touched)."""
    def bad(source, name="x.py"):
        return raw_timer_scan("from agora import backoff\n" + source, name)[0]
    assert bad("def f(h):\n    return h.next_retry_at") and bad("def f(h):\n    return h.write_not_before")      # (1)
    assert bad("def snapshot(h):\n    return h.next_retry_at", "outbox_status.py")                           # only a listed function; none is
    assert bad("def f(h):\n    return backoff.utc_stamp(h.next_retry_at)")                                      # (2) raw name
    assert bad("def f(h):\n    return backoff.utc_stamp(h.something)")                                        # (2) no rule
    assert bad("def snapshot(h):\n    return backoff.utc_stamp(h.next_retry_at)", "outbox_status.py")        # the list does not widen it
    assert bad("def f(h):\n    return backoff.utc_stamp(now)")                                               # not on the list
    assert bad("from agora.backoff import utc_stamp as fmt\ndef f(h):\n    return fmt(h.until)")           # (3) renamed
    assert bad("import agora.backoff as b\ndef f(h):\n    return b.utc_stamp(h.next_retry_at)")             # module alias
    assert bad("from agora import backoff as bo\ndef f(h):\n    return bo.utc_stamp(h.write_not_before)")
    assert bad("fmt = backoff.utc_stamp\ndef f(h):\n    return fmt(h.until)")                                # by reference
    assert bad("def f():\n    return getattr(backoff, 'utc_stamp')")                                          # by string
    assert not bad("def f(h):\n    return backoff.utc_stamp(h.until) + backoff.utc_stamp(h.at('write'))")
    assert not bad("def f(v):\n    return backoff.utc_stamp(v.writes_at)")
    assert not bad("def snapshot(now):\n    return backoff.utc_stamp(now)", "outbox_status.py")             # on the list, by name
    assert not bad("\n\n\n\ndef snapshot(now):\n    return backoff.utc_stamp(now)", "outbox_status.py")       # a moved line is no change


# ---- C-75: README ------------------------------------------------------------------------------

def test_c75_the_readme_says_which_timer_next_is():
    assert "被擋的那一類可以再試的時刻" in README
    assert "寫入至少比讀取晚一個 `base`" in README          # PR-D: README says "at least" (the write timer is a max; C-75)
