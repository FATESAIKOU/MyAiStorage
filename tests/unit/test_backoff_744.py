"""#744 PR-C0: the back-off record itself (C-26, C-27, C-28, C-30 `parse_hint`, C-31 flags, C-61, C-62).

Pure units: `tmp_path`, an injected wall clock and an injected rng. Nothing sleeps for real and
nothing touches rclone.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import multiprocessing
import os
import stat
import time

import pytest

from agora import backoff, store

NOW = 1_000_000.0
CAP = 300.0


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(state, clock=None, *, rng=0.0, scope="default", base=5.0, cap=CAP):
    clock = clock or Clock()
    return backoff.Backoff(state, scope, backoff.BackoffConfig(base=base, cap=cap), wall=clock,
                           rng=lambda: rng), clock


def write(state, **over):
    record = {"v": 1, "scope": "default", "next_retry_at": NOW + 60, "consecutive": 1, "last_at": NOW,
              "last_hint_seconds": None, **over}
    state.mkdir(parents=True, exist_ok=True)
    (state / backoff.STATE_FILE).write_text(json.dumps(record))
    return record


@pytest.fixture(autouse=True)
def fresh_warnings(monkeypatch):
    monkeypatch.setattr(backoff, "_warned", set())
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


# ---- C-26 --------------------------------------------------------------------------------

def test_c26_rate_limited_has_no_returncode_and_no_rclone_words():
    gate = backoff.Hold(next_retry_at=NOW + 12.2, retry_after=13, consecutive=2, scope="ab12cd34")
    err = store.RateLimited(gate)
    assert err.returncode is None and err.hold is gate
    assert isinstance(err, store.RemoteStop) and not isinstance(err, store.DeadlineExceeded)
    text = str(err)
    assert "\n" not in text and "rclone" not in text.lower() and "directory not found" not in text
    assert store.classify(err) == "rate-limited"   # C-23 v2: by type (C0 left `classify` alone, C-61)


def test_c26_hold_from_the_gate_and_from_a_fresh_failure_have_the_same_fields(tmp_path):
    bo, clock = make(tmp_path)
    fresh = bo.failed(started_at=NOW, hint_seconds=None)
    gate = bo.check("read")                       # C-71: `check()` means a write now; the read timer is this test's
    assert isinstance(fresh.next_retry_at, float) and fresh.consecutive == 1 and fresh.scope == "default"
    assert (fresh.next_retry_at, fresh.consecutive, fresh.scope) == (gate.next_retry_at, gate.consecutive, gate.scope)
    assert fresh.retry_after == gate.retry_after == 5            # max(0, ceil(next - now))
    clock.t = NOW + 4.5
    assert bo.check("read").retry_after == 1


# ---- C-27 --------------------------------------------------------------------------------

def test_c27_record_is_one_object_with_mode_0600(tmp_path):
    bo, _ = make(tmp_path / "state")
    bo.failed(started_at=NOW, hint_seconds=12.5)
    path = tmp_path / "state" / backoff.STATE_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {"v": 1, "scope": "default", "next_retry_at": NOW + 12.5,
                                            "consecutive": 1, "last_at": NOW, "last_hint_seconds": 12.5, "cap": CAP,
                                            "write_not_before": NOW + 12.5 + 5.0}      # C-71: one base after
    assert sorted(p.name for p in (tmp_path / "state").iterdir()) == sorted([backoff.LOCK_FILE, backoff.STATE_FILE])


BAD = {
    "not json": lambda s: (s / backoff.STATE_FILE).write_text("{nope"),
    "empty": lambda s: (s / backoff.STATE_FILE).write_text(""),
    "not an object": lambda s: (s / backoff.STATE_FILE).write_text("[1]"),
    "v2": lambda s: write(s, v=2),
    "v is true": lambda s: write(s, v=True),
    "other client": lambda s: write(s, scope="deadbeef"),
    "next_retry_at too far": lambda s: write(s, next_retry_at=NOW + backoff.HARD_MAX_WINDOW_S + 1),
    "last_at in the future": lambda s: write(s, last_at=NOW + 61),
    "next_retry_at a string": lambda s: write(s, next_retry_at="soon"),
    "consecutive too big": lambda s: write(s, consecutive=10001),
    "consecutive zero": lambda s: write(s, consecutive=0),
    "consecutive a bool": lambda s: write(s, consecutive=True),
    "hint a string": lambda s: write(s, last_hint_seconds="x"),
    "over 64 KiB": lambda s: write(s, pad="x" * 70000),
    "a directory": lambda s: (s / backoff.STATE_FILE).mkdir(),
}


@pytest.mark.parametrize("name", sorted(BAD))
def test_c27_an_unusable_record_blocks_nothing_and_is_left_alone(tmp_path, name):
    state = tmp_path / "state"
    state.mkdir()
    BAD[name](state)
    path = state / backoff.STATE_FILE
    before = None if path.is_dir() else (path.read_bytes(), path.stat().st_mtime_ns)
    bo, _ = make(state)
    assert bo.check() is None
    bo.succeeded(started_at=NOW + 10_000)            # and it is not tidied up by a success either
    assert bo.check() is None
    if before is not None:
        assert (path.read_bytes(), path.stat().st_mtime_ns) == before


# ---- C-27 (W1): the window does not depend on the reader's cap ---------------------------

@pytest.mark.parametrize("writer_cap,reader_cap", [(1200.0, 300.0), (300.0, 1200.0), (1200.0, 1200.0)])
def test_c27_a_window_blocks_whatever_cap_the_reader_has(tmp_path, writer_cap, reader_cap):
    writer, clock = make(tmp_path, rng=0.0, base=1000.0, cap=writer_cap)
    hold = writer.failed(started_at=NOW, hint_seconds=1000.0)       # 1000 s: past 1.5 x 300 only
    assert hold.retry_after == 1000 if writer_cap == 1200.0 else hold.retry_after == 300
    reader, _ = make(tmp_path, clock, base=5.0, cap=reader_cap)
    clock.t = NOW + 10
    got = reader.check()
    assert got is not None and got.next_retry_at == hold.next_retry_at


def test_c27_a_window_beyond_the_fixed_limit_is_not_blocking_for_any_cap(tmp_path):
    for cap in (300.0, backoff.MAX_CAP):
        write(tmp_path, next_retry_at=NOW + backoff.HARD_MAX_WINDOW_S + 1)
        bo, _ = make(tmp_path, cap=cap)
        assert bo.check() is None
    write(tmp_path, next_retry_at=NOW + backoff.HARD_MAX_WINDOW_S - 1)
    bo, _ = make(tmp_path, cap=300.0)
    assert bo.check() is not None


def test_c27_the_largest_legal_cap_never_writes_a_window_the_limit_rejects(tmp_path):
    bo, _ = make(tmp_path, rng=0.999999, base=3600.0, cap=backoff.MAX_CAP)
    hold = bo.failed(started_at=NOW, hint_seconds=10 ** 9)
    assert hold.next_retry_at - NOW <= backoff.HARD_MAX_WINDOW_S
    reader, _ = make(tmp_path)
    assert reader.check() is not None


def test_c27_nan_next_retry_at_is_no_record(tmp_path):
    (tmp_path / backoff.STATE_FILE).write_text(
        '{"v":1,"scope":"default","next_retry_at":NaN,"consecutive":1,"last_at":1,"last_hint_seconds":null}')
    assert backoff.read_state(tmp_path) is None


def test_c27_a_missing_state_directory_is_no_record(tmp_path):
    bo, _ = make(tmp_path / "never-made")
    assert bo.check() is None and not (tmp_path / "never-made").exists()


def _fail_many(state, n, out):
    bo = backoff.Backoff(_p.Path(state), "default", backoff.BackoffConfig(), wall=lambda: NOW, rng=lambda: 0.0)
    for _ in range(n):
        bo.failed(started_at=NOW - 1, hint_seconds=None)
    out.put("done")


def test_c27_concurrent_writers_never_leave_a_half_file(tmp_path):
    state = tmp_path / "state"
    q = multiprocessing.Queue()
    procs = [multiprocessing.Process(target=_fail_many, args=(str(state), 15, q)) for _ in range(3)]
    for p in procs:
        p.start()
    reads = 0
    while any(p.is_alive() for p in procs):
        if (state / backoff.STATE_FILE).exists():
            view = backoff.read_state(state)
            assert view is not None, "a reader saw a file that does not parse"
            reads += 1
    for p in procs:
        p.join(timeout=30)
        assert p.exitcode == 0
    assert backoff.read_state(state) is not None and reads > 0


def test_c27_a_lock_held_for_over_a_second_costs_the_write_and_nothing_else(tmp_path):
    import fcntl
    state = tmp_path / "state"
    state.mkdir()
    before = write(state)
    path = state / backoff.STATE_FILE
    snapshot = (path.read_bytes(), path.stat().st_mtime_ns)
    with open(state / backoff.LOCK_FILE, "a+b") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        bo, _ = make(state)
        t0 = time.monotonic()
        hold = bo.failed(started_at=NOW + 1, hint_seconds=None)        # must not raise
        waited = time.monotonic() - t0
    assert isinstance(hold, backoff.Hold) and hold.consecutive == 2
    assert 0.9 <= waited < 5
    assert (path.read_bytes(), path.stat().st_mtime_ns) == snapshot and json.loads(path.read_text()) == before


def test_c27_scope_key_hashes_the_client_id_only(tmp_path):
    secret = "GOC" + "SPX-" + "x" * 20            # assembled here: the file holds no scanner-shaped secret
    conf = tmp_path / "rclone.conf"
    conf.write_text(f"[other]\nclient_id = nope\n[gdrive]\ntype = drive\nclient_id = my-client.apps\n"
                    f"client_secret = {secret}\ntoken = {{\"access_token\":\"t\"}}\n")
    key = backoff.scope_key(conf)
    assert len(key) == 8 and int(key, 16) >= 0
    assert secret not in key and "my-client" not in key
    assert backoff.scope_key(conf) == key
    conf.write_text("[gdrive]\ntype = drive\nclient_id = another\n")
    assert backoff.scope_key(conf) != key
    conf.write_text("[gdrive]\ntype = drive\n")
    assert backoff.scope_key(conf) == "default"
    assert backoff.scope_key(tmp_path / "missing.conf") == "default"


# ---- C-28 --------------------------------------------------------------------------------

def test_c28_waits_double_up_to_the_cap(tmp_path):
    bo, clock = make(tmp_path, rng=0.0)
    waits = []
    for _ in range(8):
        started = clock.t
        hold = bo.failed(started_at=started, hint_seconds=None)
        waits.append(hold.next_retry_at - clock.t)
        clock.t = hold.next_retry_at + 1             # the window passes; the next call fails too
    assert waits == [5, 10, 20, 40, 80, 160, 300, 300]


def test_c28_jitter_stays_within_half_again(tmp_path):
    bo, _ = make(tmp_path, rng=0.999999)
    hold = bo.failed(started_at=NOW, hint_seconds=None)
    assert 5 < hold.next_retry_at - NOW <= 7.5


def test_c28_a_hint_raises_the_wait_and_the_cap_bounds_it(tmp_path):
    bo, _ = make(tmp_path / "a")
    assert bo.failed(started_at=NOW, hint_seconds=30).next_retry_at - NOW == 30
    bo, _ = make(tmp_path / "b")
    assert bo.failed(started_at=NOW, hint_seconds=1000).next_retry_at - NOW == CAP
    for bad in (-1.0, float("nan"), float("inf")):
        bo, _ = make(tmp_path / f"c{bad}")
        assert bo.failed(started_at=NOW, hint_seconds=bad).next_retry_at - NOW == 5
        assert json.loads((tmp_path / f"c{bad}" / backoff.STATE_FILE).read_text())["last_hint_seconds"] is None


def test_c28_failures_of_one_wave_do_not_escalate(tmp_path):
    """Three calls started before the first limit was recorded: one wave, `consecutive` stays 1."""
    bo, clock = make(tmp_path)
    started = NOW - 2
    assert [bo.failed(started_at=started, hint_seconds=None).consecutive for _ in range(3)] == [1, 1, 1]


def test_c28_the_window_never_gets_shorter(tmp_path):
    bo, clock = make(tmp_path, rng=0.0)
    long = bo.failed(started_at=NOW, hint_seconds=200)
    clock.t = NOW + 1
    again = bo.failed(started_at=NOW + 1, hint_seconds=None)
    assert again.next_retry_at == long.next_retry_at


def test_c28_success_clears_only_for_a_call_that_started_after_the_window(tmp_path):
    bo, clock = make(tmp_path)
    hold = bo.failed(started_at=NOW, hint_seconds=None)
    path = tmp_path / backoff.STATE_FILE
    clock.t = hold.next_retry_at + 1
    bo.succeeded(started_at=NOW + 1)                      # started inside the window: it proves nothing
    assert path.exists()
    bo.succeeded(started_at=hold.next_retry_at - 0.1)
    assert path.exists()
    bo.succeeded(started_at=hold.next_retry_at)           # a read could start now, but a write may not yet: C-71 keeps it
    assert path.exists()
    bo.succeeded(started_at=hold.write_not_before)        # started when both timers had ended
    assert not path.exists()


def test_c28_a_record_someone_else_wrote_after_we_started_is_not_cleared(tmp_path):
    bo, clock = make(tmp_path)
    hold = bo.failed(started_at=NOW, hint_seconds=None)
    clock.t = hold.next_retry_at + 10
    write(tmp_path, next_retry_at=NOW + 5, last_at=clock.t + 1)        # a newer limit, recorded after our start
    bo.succeeded(started_at=hold.next_retry_at + 5)
    assert (tmp_path / backoff.STATE_FILE).exists()


def test_c28_an_old_streak_starts_again(tmp_path):
    bo, clock = make(tmp_path, rng=0.0)
    for _ in range(4):
        hold = bo.failed(started_at=clock.t, hint_seconds=None)
        clock.t = hold.next_retry_at + 1
    assert bo.failed(started_at=clock.t, hint_seconds=None).consecutive == 5
    clock.t += 2 * CAP + 1
    assert bo.failed(started_at=clock.t, hint_seconds=None).consecutive == 1


def test_c28_a_huge_count_neither_overflows_nor_exceeds_the_cap(tmp_path):
    write(tmp_path, consecutive=10000, next_retry_at=NOW - 1, last_at=NOW - 1)
    bo, _ = make(tmp_path, rng=0.0)
    hold = bo.failed(started_at=NOW, hint_seconds=None)
    assert hold.consecutive == 10000 and hold.next_retry_at - NOW == CAP


# ---- C-62 --------------------------------------------------------------------------------

def test_c62_a_success_with_no_record_creates_nothing(tmp_path):
    state = tmp_path / "state"
    bo, _ = make(state)
    bo.succeeded(started_at=NOW)
    assert not state.exists()
    state.mkdir()
    bo.succeeded(started_at=NOW)
    assert list(state.iterdir()) == []                  # no rate-state.lock either


def test_c62_a_success_inside_the_window_takes_no_lock(tmp_path):
    state = tmp_path / "state"
    write(state)
    bo, _ = make(state)
    bo.succeeded(started_at=NOW - 5)                    # started before the window ended
    bo.succeeded(started_at=NOW)                        # `last_at >= started_at`
    assert sorted(p.name for p in state.iterdir()) == [backoff.STATE_FILE]


# ---- C-30 parse_hint -----------------------------------------------------------------------

@pytest.mark.parametrize("text,want", [
    ("Retry-After: 40", 40.0), ("retry-after: 2.5", 2.5), ("x\nRETRY-AFTER:7\ny", 7.0),
    ("Sleeping for 12s", 12.0), ("pacer: low level retry, retrying in 3.5s", 3.5),
    ("Retry-After: 9 ... Sleeping for 1s", 9.0),         # the first one in the text
    ("nothing useful", None), ("Retry-After: soon", None), ("", None),
])
def test_c30_parse_hint(text, want):
    assert backoff.parse_hint(text) == want


# ---- C-61 -----------------------------------------------------------------------------------

@pytest.mark.parametrize("word", store.RATE_WORDS)
def test_c61_every_rate_word_counts(word):
    assert store._rate_limited(1, f"googleapi: {word.upper()}") is True


@pytest.mark.parametrize("word", store.NOT_RATE_WORDS)
def test_c61_quota_words_that_waiting_cannot_fix_do_not_count(word):
    assert store._rate_limited(1, f"Error 403: {word}, rateLimitExceeded") is False


@pytest.mark.parametrize("text", [
    "dial tcp: lookup x: no such host ... Error 429",
    "i/o timeout while rate limit exceeded",
])
def test_c61_offline_words_win_over_rate_words(text):
    assert store._rate_limited(1, text) is False
    assert store.classify(store.StoreError("rclone lsjson 失敗（rc=1）：" + text, returncode=1)) == "offline"


def test_c61_not_found_wins_and_a_bare_429_is_not_enough():
    assert store._rate_limited(3, "Error 429") is False
    assert store._rate_limited(1, "directory not found ... error 429") is False
    assert store._rate_limited(1, "md5 4290429 id 1AB429 failed") is False
    assert store._rate_limited(0, "error 429") is False
    assert store._rate_limited(1, "googleapi: Error 403: Insufficient permission") is False


def test_c61_classify_still_files_rate_words_under_other():
    """C0 does not touch `classify`: the table in test_deadline_744 keeps passing."""
    err = store.StoreError("rclone lsjson 失敗（rc=1）：googleapi: Error 429: Rate Limit Exceeded", returncode=1)
    assert store.classify(err) == "other"


# ---- C-31 / environment -----------------------------------------------------------------------

def test_c31_nothing_set_means_no_flags():
    assert backoff.rclone_retry_flags() == []


def test_c31_only_the_variables_that_are_set_make_a_flag(monkeypatch):
    monkeypatch.setenv(backoff.RETRIES_ENV, "1")
    assert backoff.rclone_retry_flags() == ["--retries", "1"]
    monkeypatch.delenv(backoff.RETRIES_ENV)
    monkeypatch.setenv(backoff.LOW_LEVEL_RETRIES_ENV, "20")
    assert backoff.rclone_retry_flags() == ["--low-level-retries", "20"]
    monkeypatch.setenv(backoff.RETRIES_ENV, "10")
    assert backoff.rclone_retry_flags() == ["--retries", "10", "--low-level-retries", "20"]


@pytest.mark.parametrize("name,value", [(backoff.RETRIES_ENV, v) for v in ("0", "abc", "11", "-1", "1.5")]
                         + [(backoff.LOW_LEVEL_RETRIES_ENV, v) for v in ("0", "abc", "21")])
def test_c31_a_bad_value_is_unset_and_said_once(monkeypatch, capsys, name, value):
    monkeypatch.setenv(name, value)
    assert backoff.rclone_retry_flags() == []
    assert backoff.rclone_retry_flags() == []
    err = capsys.readouterr().err
    assert err == f"[agora] {name} 的值不合法，當作未設\n"


@pytest.mark.parametrize("name,value", [
    (backoff.BASE_ENV, "0"), (backoff.BASE_ENV, "nan"), (backoff.BASE_ENV, "inf"), (backoff.BASE_ENV, "-3"),
    (backoff.BASE_ENV, "3601"), (backoff.BASE_ENV, "soon"), (backoff.CAP_ENV, "0"),
])
def test_c38_c0_bad_backoff_numbers_mean_the_default(monkeypatch, capsys, name, value):
    monkeypatch.setenv(name, value)
    cfg = backoff.config_from_env()
    assert (cfg.base, cfg.cap) == (5.0, 300.0)
    backoff.config_from_env()
    assert capsys.readouterr().err == f"[agora] {name} 的值不合法，改用預設\n"


def test_hard_max_window_is_pinned_to_one_and_a_half_max_cap():
    # The longest window a writer can write; changing either constant must be a deliberate edit of this line.
    assert backoff.HARD_MAX_WINDOW_S == 1.5 * backoff.MAX_CAP


@pytest.mark.parametrize("value", ["86401", "1e9"])
def test_c38_c0_a_cap_above_the_limit_is_held_at_the_limit_and_said_once(monkeypatch, capsys, value):
    monkeypatch.setenv(backoff.CAP_ENV, value)
    assert backoff.config_from_env().cap == backoff.MAX_CAP
    backoff.config_from_env()
    assert capsys.readouterr().err == f"[agora] {backoff.CAP_ENV} 超過上限 86400，改用上限\n"


def test_c38_c0_a_cap_that_is_not_a_number_is_still_the_default(monkeypatch, capsys):
    monkeypatch.setenv(backoff.CAP_ENV, "inf")
    assert backoff.config_from_env().cap == 300.0
    assert capsys.readouterr().err == f"[agora] {backoff.CAP_ENV} 的值不合法，改用預設\n"


def test_c38_c0_good_values_and_a_cap_below_the_base(monkeypatch, capsys):
    monkeypatch.setenv(backoff.BASE_ENV, "2")
    monkeypatch.setenv(backoff.CAP_ENV, "40")
    cfg = backoff.config_from_env()
    assert (cfg.base, cfg.cap) == (2.0, 40.0) and capsys.readouterr().err == ""
    monkeypatch.setenv(backoff.CAP_ENV, "1")
    assert backoff.config_from_env() == backoff.BackoffConfig()
    assert "AGORA_BACKOFF_MAX_SECONDS" in capsys.readouterr().err


def test_c28_a_record_replaced_between_the_read_and_the_lock_is_not_deleted(tmp_path, monkeypatch):
    """The re-read inside the lock: another process recorded a new limit after our lock-free read."""
    bo, clock = make(tmp_path)
    hold = bo.failed(started_at=NOW, hint_seconds=None)
    clock.t = hold.next_retry_at + 1
    real = backoff.read_state
    reads = []

    def racing(state_dir):
        view = real(state_dir)
        reads.append(view)
        if len(reads) == 1:                                  # our lock-free look sees the old record ...
            write(tmp_path, next_retry_at=clock.t + 50, consecutive=2, last_at=clock.t)   # ... then someone else limits again
        return view

    monkeypatch.setattr(backoff, "read_state", racing)
    bo.succeeded(started_at=clock.t)
    assert (tmp_path / backoff.STATE_FILE).exists() and json.loads((tmp_path / backoff.STATE_FILE).read_text())["consecutive"] == 2
