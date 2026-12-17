"""#744 PR-C1a: what PR-C0's review left over (C-63, C-66, C-67, C-68, C-69).

Pure units plus the fake rclone. The clock is an injected `wall` or `AGORA_NOW`: nothing sleeps.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import ast
import io
import json
import pathlib
import sys
import time
from datetime import datetime, timezone

import pytest

from agora import background, backoff, remote_words, store
from _deadline_744_world import env  # noqa: F401

NOW = float(int(time.time()))
CAP = 300.0
LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
SRC = pathlib.Path(store.__file__).parent


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(backoff, "_warned", set())
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def make(state, *, rng=0.0, base=5.0, cap=CAP, t=NOW):
    clock = {"t": t}
    bo = backoff.Backoff(state, "default", backoff.BackoffConfig(base=base, cap=cap), wall=lambda: clock["t"],
                         rng=lambda: rng)
    return bo, clock


def write(state, **over):
    record = {"v": 1, "scope": "default", "next_retry_at": NOW + 60, "consecutive": 1, "last_at": NOW,
              "last_hint_seconds": None, **over}
    state.mkdir(parents=True, exist_ok=True)
    (state / backoff.STATE_FILE).write_text(json.dumps(record))
    return record


def read(state) -> dict:
    return json.loads((state / backoff.STATE_FILE).read_text())


# ---- C-63: the decay follows the cap of whoever wrote the record -----------------------------

@pytest.mark.parametrize("rng,window", [(0.5, 375.0), (1.0, 450.0)])
def test_c63_default_config_windows_and_decay_are_what_c0_had(tmp_path, rng, window):
    """Hint 300 makes the delay the cap, so rng 0.5 / 1.0 give the 375 s and 450 s windows."""
    state = tmp_path / "state"
    bo, clock = make(state, rng=rng)
    first = bo.failed(started_at=NOW, hint_seconds=300.0)
    assert first.next_retry_at - NOW == window and first.consecutive == 1
    assert read(state)["cap"] == CAP                           # what the writer says it used
    clock["t"] = NOW + 599                                     # inside 2 x cap: the same streak goes on
    assert bo.failed(started_at=NOW + 598, hint_seconds=None).consecutive == 2
    state2 = tmp_path / "state2"
    bo2, clock2 = make(state2, rng=rng)
    bo2.failed(started_at=NOW, hint_seconds=300.0)
    clock2["t"] = NOW + 601                                    # past 2 x cap: an old wave, count starts again
    assert bo2.failed(started_at=NOW + 600, hint_seconds=None).consecutive == 1


def test_c63_a_record_from_a_bigger_cap_is_not_old_after_the_readers_cap(tmp_path):
    state = tmp_path / "state"
    write(state, consecutive=3, cap=86400.0, next_retry_at=NOW + 10)
    bo, clock = make(state, cap=CAP)
    clock["t"] = NOW + 700                                     # > 2 x 300, < 2 x 86400
    assert bo.failed(started_at=NOW + 699, hint_seconds=None).consecutive == 4


def test_c63_a_record_without_cap_is_judged_by_the_failing_callers_cap(tmp_path):
    state = tmp_path / "state"
    write(state, consecutive=3, next_retry_at=NOW + 10)        # C0 format: no `cap`
    bo, clock = make(state, cap=CAP)
    clock["t"] = NOW + 700
    assert bo.failed(started_at=NOW + 699, hint_seconds=None).consecutive == 1
    state2 = tmp_path / "state2"
    write(state2, consecutive=3, next_retry_at=NOW + 10)
    bo2, clock2 = make(state2, cap=86400.0)                    # the same record, a caller with a big cap
    clock2["t"] = NOW + 700
    assert bo2.failed(started_at=NOW + 699, hint_seconds=None).consecutive == 4


@pytest.mark.parametrize("cap", [0, -5, 0.0, backoff.MAX_CAP + 1, "300", None, True, [300]])
def test_c63_a_cap_that_is_there_and_wrong_voids_the_whole_record(tmp_path, cap):
    state = tmp_path / "state"
    write(state, cap=cap)
    assert backoff.read_state(state) is None
    bo, _ = make(state)
    assert bo.check() is None


@pytest.mark.parametrize("cap", [1, 300, 86400, 0.5])
def test_c63_a_good_cap_is_read_back(tmp_path, cap):
    write(tmp_path, cap=cap)
    assert backoff.read_state(tmp_path).cap == float(cap)


# ---- C-66: building a Drive does not read the clock -------------------------------------------

def test_c66_a_plain_drive_and_known_root_work_with_a_bad_clock_pin(env, monkeypatch):
    monkeypatch.setenv("AGORA_NOW", "bad")
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    assert drive.created_at is None and drive.known_root() is None


def test_c66_a_bypassing_drive_still_reads_the_clock_when_built(env, monkeypatch):
    monkeypatch.setenv("AGORA_NOW", "bad")
    with pytest.raises(ValueError):
        store.Drive(store.Paths.from_env(), bypass_backoff=True)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    assert store.Drive(store.Paths.from_env(), bypass_backoff=True).created_at == NOW


# ---- C-67: the class and the hint read the same last 300 characters --------------------------

def _limit_with(monkeypatch, message):
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", message)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    (env_path := store.Paths.from_env().state).mkdir(parents=True, exist_ok=True)
    return env_path


def test_c67_a_hint_before_the_tail_is_not_a_hint(env, monkeypatch):
    (env / "agora" / "sessions").mkdir(parents=True)
    state = _limit_with(monkeypatch, "pacer: retrying in 200s\n" + "x" * 400 + "\n" + LIMIT)
    with pytest.raises(store.RateLimited):
        store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")
    rec = read(state)
    assert rec["last_hint_seconds"] is None and 5 <= rec["next_retry_at"] - NOW <= 7.5


def test_c67_a_hint_inside_the_tail_still_counts(env, monkeypatch):
    (env / "agora" / "sessions").mkdir(parents=True)
    state = _limit_with(monkeypatch, "pacer: retrying in 200s\n" + "x" * 400 + "\n" + LIMIT + "\nRetry-After: 7")
    with pytest.raises(store.RateLimited):
        store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")
    assert read(state)["last_hint_seconds"] == 7.0


def test_c67_the_failure_text_is_the_same_tail(env, monkeypatch):
    (env / "agora" / "sessions").mkdir(parents=True)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "HEAD" + "x" * 400 + "TAIL")
    with pytest.raises(store.StoreError) as caught:
        store.Drive(store.Paths.from_env())._run("lsjson", "gdrive:sessions")
    text = str(caught.value)
    assert text.endswith("TAIL") and "HEAD" not in text and len(text.split("：", 1)[1]) == remote_words.TAIL_CHARS


# ---- C-68: three small structures --------------------------------------------------------------

def test_c68a_one_formatter_rounds_the_second_up():
    assert backoff.utc_stamp(1_000_000.0) == "1970-01-12T13:46:40Z"
    assert backoff.utc_stamp(1_000_000.2) == "1970-01-12T13:46:41Z"
    assert backoff.utc_stamp(1_000_000.9) == "1970-01-12T13:46:41Z"


def test_c68a_the_same_hold_prints_the_same_time_everywhere(env, monkeypatch, capsys):
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    paths = store.Paths.from_env()
    nxt = NOW + 120.2
    write(paths.state, next_retry_at=nxt, last_at=NOW)
    stamp = backoff.utc_stamp(nxt)
    assert stamp == datetime.fromtimestamp(NOW + 121, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    hold = store.rate_hold(paths)
    assert stamp in str(store.RateLimited(hold))
    assert background._until(hold) == stamp
    assert background._stop_if_limited(paths) is True
    assert f"到 {stamp} 再試" in capsys.readouterr().err


def test_c68b_scope_and_config_callables_are_not_called_until_needed(tmp_path):
    def boom():
        raise RuntimeError("the scope was asked for")

    def config_boom():
        raise RuntimeError("the config was asked for")

    bo = backoff.Backoff(tmp_path / "state", boom, config_boom, wall=lambda: NOW)       # building asks for neither
    assert bo.check() is None                                                           # no record: nothing is read
    write(tmp_path / "state")
    with pytest.raises(RuntimeError, match="scope"):
        bo.check()                                                                      # a record to compare: now it is asked


def test_c68b_a_callable_is_called_once_and_values_work_too(tmp_path):
    asked = []

    def scope():
        asked.append("scope")
        return "default"

    def config():
        asked.append("config")
        return backoff.BackoffConfig()

    state = tmp_path / "state"
    write(state)
    bo = backoff.Backoff(state, scope, config, wall=lambda: NOW)
    assert bo.check().scope == "default" and bo.check().scope == "default"
    assert bo.config == backoff.BackoffConfig() and asked == ["scope", "config"]
    plain = backoff.Backoff(state, "default", backoff.BackoffConfig(), wall=lambda: NOW)
    assert plain.check().scope == "default" and plain.config.cap == CAP
    assert backoff.Backoff(state, "default", wall=lambda: NOW).config == backoff.config_from_env()


def test_c68c_scope_key_stops_reading_at_the_client_id(tmp_path, monkeypatch):
    conf = tmp_path / "rclone.conf"
    conf.write_text("[other]\nclient_id = no\n[gdrive]\ntype = drive\nclient_id = abc123\nclient_secret = s\n"
                    "token = t\n", encoding="utf-8")
    want = backoff.scope_key(conf)
    assert want != "default" and len(want) == 8

    class Boom(io.StringIO):
        """Lines are read one at a time; reading past the client_id is the failure."""

        def __iter__(self):
            yield "[gdrive]\n"
            yield "client_id = abc123\n"
            raise AssertionError("read past client_id")

    monkeypatch.setattr(backoff, "open", lambda *a, **k: Boom(), raising=False)
    assert backoff.scope_key(conf) == want


def test_c68c_scope_key_still_gives_default_without_a_file_or_an_id(tmp_path):
    assert backoff.scope_key(tmp_path / "missing.conf") == "default"
    conf = tmp_path / "rclone.conf"
    conf.write_text("[gdrive]\ntype = drive\n", encoding="utf-8")
    assert backoff.scope_key(conf) == "default"


# ---- C-69: the word tables live in `remote_words` -------------------------------------------

def _imports(path: pathlib.Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0] if node.level == 0 else "." * node.level + (node.module or ""))
    return names


def test_c69_remote_words_imports_only_the_standard_library():
    found = _imports(SRC / "remote_words.py") - {"__future__"}
    assert found <= set(sys.stdlib_module_names), found


def test_c69_store_has_no_tuple_literal_for_the_three_tables():
    tree = ast.parse((SRC / "store.py").read_text(encoding="utf-8"))
    names = {"OFFLINE_WORDS", "RATE_WORDS", "NOT_RATE_WORDS"}
    for node in ast.walk(tree):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        for t in targets:
            if isinstance(t, ast.Name) and t.id in names:
                assert not isinstance(node.value, (ast.Tuple, ast.List, ast.Set)), f"{t.id} is written out in store.py"
    assert store.OFFLINE_WORDS == remote_words.OFFLINE_WORDS
    assert store.RATE_WORDS == remote_words.RATE_WORDS and store.NOT_RATE_WORDS == remote_words.NOT_RATE_WORDS


def test_c69_classify_and_rate_limited_read_the_stores_offline_words_at_call_time(monkeypatch):
    err = store.StoreError("rclone lsjson 失敗（rc=1）：zzz-injected failure", returncode=1)
    assert store.classify(err) == "other"
    monkeypatch.setattr(store, "OFFLINE_WORDS", store.OFFLINE_WORDS + ("zzz-injected",))
    assert store.classify(err) == "offline"
    assert store._rate_limited(1, "zzz-injected failure, Error 429") is False       # offline wins over a rate word
    monkeypatch.undo()
    assert store._rate_limited(1, "zzz-injected failure, Error 429") is True


def test_c69_the_pure_rules_follow_the_words_they_are_given():
    assert remote_words.offline(1, "Dial TCP: refused", ("dial tcp",)) is True
    assert remote_words.offline(1, "Dial TCP: refused", ("nothing",)) is False
    assert remote_words.offline(0, "dial tcp", ("dial tcp",)) is False and remote_words.offline(None, "dial tcp", ("dial tcp",)) is False
    assert remote_words.rate_limited(1, "Error 429", offline_words=()) is True
    assert remote_words.rate_limited(1, "Error 429 and blorp", offline_words=("blorp",)) is False
    assert remote_words.rate_limited(3, "Error 429", offline_words=()) is False and remote_words.rate_limited(0, "Error 429", offline_words=()) is False
    assert remote_words.rate_limited(1, "directory not found, Error 429", offline_words=()) is False
    assert remote_words.rate_limited(1, "Error 429 storageQuotaExceeded", offline_words=()) is False
