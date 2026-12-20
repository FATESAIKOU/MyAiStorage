import _guard  # noqa: F401

import json
import os
import subprocess
import sys

import pytest

from agora import backoff, cli, continue_shell, deadline, header as h, remote_exit, start_child, store
from agora.agents.base import AgentError
from agora.errors import InputError
from test_cli import env, run  # noqa: F401

LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
NOW = 1_700_000_000.0


def _tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()} if root.exists() else {}


def _deadline_payload(
    text="m",
    *,
    op="o",
    budget=1.0,
    elapsed=2.0,
    holder="h",
    cli_op=None,
    cli_id=None,
):
    return {
        "err": {
            "kind": "DeadlineExceeded",
            "text": text,
            "stop": {
                "op": op,
                "budget": budget,
                "elapsed": elapsed,
                "holder": holder,
                "cli_op": cli_op,
                "cli_id": cli_id,
            },
        }
    }


def _sample_hold(*, kind="read", write_not_before=None):
    return backoff.Hold(
        next_retry_at=NOW + 60.0,
        retry_after=60,
        consecutive=2,
        scope="default",
        write_not_before=write_not_before,
        kind=kind,
    )


def _rate_limited_payload(hold=None, *, cli_op=None, cli_id=None, text=None):
    hold = hold or _sample_hold()
    if text is None:
        text = str(store.RateLimited(hold))
    return {
        "err": {
            "kind": "RateLimited",
            "text": text,
            "stop": {
                "cli_op": cli_op,
                "cli_id": cli_id,
                "hold": {
                    "next_retry_at": hold.next_retry_at,
                    "retry_after": hold.retry_after,
                    "consecutive": hold.consecutive,
                    "scope": hold.scope,
                    "write_not_before": hold.write_not_before,
                    "kind": hold.kind,
                },
            },
        }
    }


# --- C-896-1 -----------------------------------------------------------------


def test_c896_1_start_child_encodes_deadline_exceeded(monkeypatch):
    def boom(paths, state):
        raise store.DeadlineExceeded("m", op="o", budget=1.0, elapsed=2.0, holder="h")

    monkeypatch.setattr(cli, "_load_for_launch", boom)
    payload = start_child.run({}, store.Paths.from_env())
    assert payload == _deadline_payload()
    assert json.loads(json.dumps(payload)) == payload
    stop = payload["err"]["stop"]
    assert set(stop.keys()) == {"op", "budget", "elapsed", "holder", "cli_op", "cli_id"}


# --- C-896-2 -----------------------------------------------------------------


@pytest.mark.parametrize("kind,wnb", [("read", None), ("write", NOW + 120.0)])
def test_c896_2_start_child_encodes_rate_limited(monkeypatch, kind, wnb):
    hold = _sample_hold(kind=kind, write_not_before=wnb)
    original = store.RateLimited(hold)

    def boom(paths, state):
        raise original

    monkeypatch.setattr(cli, "_load_for_launch", boom)
    payload = start_child.run({}, store.Paths.from_env())
    assert payload == _rate_limited_payload(hold, text=str(original))
    assert json.loads(json.dumps(payload)) == payload
    assert set(payload["err"]["stop"]["hold"].keys()) == {
        "next_retry_at",
        "retry_after",
        "consecutive",
        "scope",
        "write_not_before",
        "kind",
    }


# --- C-896-3 -----------------------------------------------------------------


@pytest.mark.parametrize("op", ["o", None])
def test_c896_3_start_payload_restores_deadline_exceeded(op):
    payload = json.loads(json.dumps(_deadline_payload("m", op=op, budget=1.0, elapsed=2.0, holder="h")))
    with pytest.raises(store.DeadlineExceeded) as exc_info:
        continue_shell._start_payload(payload)
    err = exc_info.value
    assert isinstance(err, store.DeadlineExceeded)
    assert isinstance(err, store.RemoteStop)
    assert err.budget == 1.0
    assert err.elapsed == 2.0
    assert err.op == op
    assert err.holder == "h"
    assert str(err) == "m"


# --- C-896-4 -----------------------------------------------------------------


@pytest.mark.parametrize("kind,wnb", [("read", None), ("write", NOW + 120.0)])
def test_c896_4_start_payload_restores_rate_limited(kind, wnb):
    hold = _sample_hold(kind=kind, write_not_before=wnb)
    original = store.RateLimited(hold)
    payload = json.loads(json.dumps(_rate_limited_payload(hold, text="ignored wire text")))
    with pytest.raises(store.RateLimited) as exc_info:
        continue_shell._start_payload(payload)
    err = exc_info.value
    assert isinstance(err, store.RateLimited)
    assert isinstance(err, store.RemoteStop)
    assert err.hold == hold
    assert str(err) == str(original)


# --- C-896-5 -----------------------------------------------------------------


def test_c896_5_tag_roundtrip_preserved_and_untagged_stays_none(monkeypatch):
    # Tagged DeadlineExceeded
    tagged_dl = store.DeadlineExceeded("m", op="o", budget=1.0, elapsed=2.0, holder="h")
    tagged_dl.tag("presync-strict", "agora:X")
    monkeypatch.setattr(cli, "_load_for_launch", lambda paths, state: (_ for _ in ()).throw(tagged_dl))
    with pytest.raises(store.DeadlineExceeded) as exc_info:
        continue_shell._start_payload(json.loads(json.dumps(start_child.run({}, store.Paths.from_env()))))
    assert (exc_info.value.cli_op, exc_info.value.cli_id) == ("presync-strict", "agora:X")

    # Untagged DeadlineExceeded
    untagged_dl = store.DeadlineExceeded("m", op="o", budget=1.0, elapsed=2.0, holder="h")
    monkeypatch.setattr(cli, "_load_for_launch", lambda paths, state: (_ for _ in ()).throw(untagged_dl))
    with pytest.raises(store.DeadlineExceeded) as exc_info:
        continue_shell._start_payload(json.loads(json.dumps(start_child.run({}, store.Paths.from_env()))))
    assert (exc_info.value.cli_op, exc_info.value.cli_id) == (None, None)

    # Tagged RateLimited
    tagged_rl = store.RateLimited(_sample_hold())
    tagged_rl.tag("presync-strict", "agora:X")
    monkeypatch.setattr(cli, "_load_for_launch", lambda paths, state: (_ for _ in ()).throw(tagged_rl))
    with pytest.raises(store.RateLimited) as exc_info:
        continue_shell._start_payload(json.loads(json.dumps(start_child.run({}, store.Paths.from_env()))))
    assert (exc_info.value.cli_op, exc_info.value.cli_id) == ("presync-strict", "agora:X")

    # Untagged RateLimited
    untagged_rl = store.RateLimited(_sample_hold())
    monkeypatch.setattr(cli, "_load_for_launch", lambda paths, state: (_ for _ in ()).throw(untagged_rl))
    with pytest.raises(store.RateLimited) as exc_info:
        continue_shell._start_payload(json.loads(json.dumps(start_child.run({}, store.Paths.from_env()))))
    assert (exc_info.value.cli_op, exc_info.value.cli_id) == (None, None)


# --- C-896-6 -----------------------------------------------------------------


@pytest.mark.parametrize("kind", ["DeadlineExceeded", "RateLimited"])
def test_c896_6_legacy_payload_without_stop_falls_back(kind):
    payload = {"err": {"kind": kind, "text": "m"}}
    with pytest.raises(Exception) as exc_info:
        continue_shell._start_payload(payload)
    err = exc_info.value
    assert type(err).__name__ == kind
    assert not isinstance(err, store.RemoteStop)
    assert not isinstance(err, (TypeError, KeyError))
    assert str(err) == "m"


# --- C-896-7 -----------------------------------------------------------------


def _bad_rl_hold_payload(**overrides):
    hold = {
        "next_retry_at": NOW,
        "retry_after": 60,
        "consecutive": 1,
        "scope": "default",
        "write_not_before": None,
        "kind": "read",
    }
    hold.update(overrides)
    return {"err": {"kind": "RateLimited", "text": "m", "stop": {"cli_op": None, "cli_id": None, "hold": hold}}}


@pytest.mark.parametrize(
    "payload",
    [
        {"err": {"kind": "RateLimited", "text": "m", "stop": {"cli_op": None, "cli_id": None}}},
        {"err": {"kind": "RateLimited", "text": "m", "stop": "not-a-dict"}},
        {"err": {"kind": "RateLimited", "text": "m", "stop": {"cli_op": None, "cli_id": None, "hold": "bad"}}},
        {
            "err": {
                "kind": "RateLimited",
                "text": "m",
                "stop": {"cli_op": None, "cli_id": None, "hold": {"next_retry_at": NOW}},
            }
        },
        {
            "err": {
                "kind": "RateLimited",
                "text": "m",
                "stop": {
                    "cli_op": None,
                    "cli_id": None,
                    "hold": {
                        "next_retry_at": "bad",
                        "retry_after": 60,
                        "consecutive": 1,
                        "scope": "default",
                        "write_not_before": None,
                        "kind": "read",
                    },
                },
            }
        },
        {
            "err": {
                "kind": "RateLimited",
                "text": "m",
                "stop": {
                    "cli_op": None,
                    "cli_id": None,
                    "hold": {
                        "next_retry_at": NOW,
                        "retry_after": True,
                        "consecutive": 1,
                        "scope": "default",
                        "write_not_before": None,
                        "kind": "read",
                    },
                },
            }
        },
        {
            "err": {
                "kind": "RateLimited",
                "text": "m",
                "stop": {
                    "cli_op": None,
                    "cli_id": None,
                    "hold": {
                        "next_retry_at": NOW,
                        "retry_after": 60,
                        "consecutive": 1,
                        "scope": "default",
                        "write_not_before": None,
                        "kind": "invalid",
                    },
                },
            }
        },
        {"err": {"kind": "DeadlineExceeded", "text": "m", "stop": "not-a-dict"}},
        {"err": {"kind": "DeadlineExceeded", "text": "m", "stop": {"op": "o"}}},
        _deadline_payload(budget="not-a-number"),
        _deadline_payload(budget=True),
        _deadline_payload(elapsed="bad"),
        _deadline_payload(op=123),
        _deadline_payload(holder=123),
        _deadline_payload(cli_op=123),
        _deadline_payload(cli_id=123),
        pytest.param(_bad_rl_hold_payload(next_retry_at=1e300), id="rl-next_retry_at-1e300"),
        pytest.param(_bad_rl_hold_payload(next_retry_at=-1e300), id="rl-next_retry_at-neg-1e300"),
        pytest.param(_bad_rl_hold_payload(next_retry_at=float("nan")), id="rl-next_retry_at-nan"),
        pytest.param(_bad_rl_hold_payload(next_retry_at=float("inf")), id="rl-next_retry_at-inf"),
        pytest.param(
            _bad_rl_hold_payload(kind="write", write_not_before=NOW + 120.0, next_retry_at=float("nan")),
            id="rl-write-next_retry_at-nan",
        ),
        pytest.param(_bad_rl_hold_payload(retry_after=3.0), id="rl-retry_after-float"),
        pytest.param(_bad_rl_hold_payload(consecutive=True), id="rl-consecutive-bool"),
        pytest.param(_bad_rl_hold_payload(scope=5), id="rl-scope-non-str"),
        pytest.param(_bad_rl_hold_payload(write_not_before="x"), id="rl-write_not_before-non-num"),
        pytest.param(json.loads(json.dumps(_bad_rl_hold_payload(next_retry_at=10**400))), id="rl-next_retry_at-int-overflow"),
        pytest.param(
            json.loads(json.dumps(_bad_rl_hold_payload(kind="write", write_not_before=10**400))),
            id="rl-write_not_before-int-overflow",
        ),
        pytest.param(_deadline_payload(budget=float("nan")), id="dl-budget-nan"),
        pytest.param(json.loads(json.dumps(_deadline_payload(budget=10**400))), id="dl-budget-int-overflow"),
        pytest.param(json.loads(json.dumps(_deadline_payload(elapsed=10**400))), id="dl-elapsed-int-overflow"),
    ],
)
def test_c896_7_malformed_stop_falls_back_without_type_error(payload):
    kind = payload["err"]["kind"]
    with pytest.raises(Exception) as exc_info:
        continue_shell._start_payload(payload)
    err = exc_info.value
    assert type(err).__name__ == kind
    assert not isinstance(err, store.RemoteStop)
    assert not isinstance(err, (TypeError, KeyError, OverflowError))
    assert str(err) == "m"


# --- C-896-8 -----------------------------------------------------------------


@pytest.mark.parametrize(
    "exc_cls,msg",
    [
        (InputError, "bad input"),
        (AgentError, "agent failed"),
        (store.StoreError, "Drive failed"),
        (h.HeaderError, "bad header"),
    ],
)
def test_c896_8_other_errors_unchanged_without_stop(monkeypatch, exc_cls, msg):
    monkeypatch.setattr(cli, "_load_for_launch", lambda paths, state: (_ for _ in ()).throw(exc_cls(msg)))
    payload = start_child.run({}, store.Paths.from_env())
    assert payload == {"err": {"kind": exc_cls.__name__, "text": msg}}
    assert "stop" not in payload["err"]
    with pytest.raises(exc_cls) as exc_info:
        continue_shell._start_payload(payload)
    assert type(exc_info.value) is exc_cls
    assert not isinstance(exc_info.value, store.RemoteStop)
    assert str(exc_info.value) == msg


# --- C-896-9 -----------------------------------------------------------------


def test_c896_9_continue_deadline_exits_11_with_marker(env, capsys, monkeypatch, tmp_path):
    remote_exit.reset()
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    code, source, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = source.split(":")[1]
    header = store.Index(paths).header(ulid)
    (paths.mirror / ulid / store.raw_name(header["agora"]["raw"])).unlink()
    before = [_tree(p) for p in (paths.mirror, paths.outbox, tmp_path / "remote")]
    env.speak = False

    clock = [0.0]
    monkeypatch.setattr(cli, "_remote_deadline", lambda: deadline.Deadline(1, clock=lambda: clock[0]))
    real = store._communicate

    def communicate(cmd, limit):
        result = real(cmd, limit)
        if "--files-from" in cmd and f"gdrive:sessions/{ulid}" in cmd:
            clock[0] += 2.0
        return result

    monkeypatch.setattr(store, "_communicate", communicate)
    code, out, err = run(capsys, "continue", "session", source, "--agent", "opencode", "--dir", str(tmp_path))
    assert code == 11, err
    assert not out
    marker_lines = [line for line in err.splitlines() if line.startswith("agora-deadline ")]
    assert len(marker_lines) == 1, err
    assert marker_lines[0].startswith(f"agora-deadline presync-strict agora:{ulid} budget_seconds=1 elapsed_seconds=2"), err
    assert "非預期的錯誤" not in err
    assert [_tree(p) for p in (paths.mirror, paths.outbox, tmp_path / "remote")] == before


# --- C-896-10 ----------------------------------------------------------------


def test_c896_10_continue_rate_limited_exits_12_with_marker(env, capsys, monkeypatch, tmp_path):
    remote_exit.reset()
    monkeypatch.setattr(backoff, "_warned", set())
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    code, source, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = source.split(":")[1]
    header = store.Index(paths).header(ulid)
    (paths.mirror / ulid / store.raw_name(header["agora"]["raw"])).unlink()
    env.speak = False

    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--files-from")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    calls = []
    real = store._communicate

    def communicate(cmd, limit):
        if "--files-from" in cmd and f"gdrive:sessions/{ulid}" in cmd:
            calls.append(ulid)
        return real(cmd, limit)

    monkeypatch.setattr(store, "_communicate", communicate)

    code, out, err = run(capsys, "continue", "session", source, "--agent", "opencode", "--dir", str(tmp_path))
    assert calls == [ulid]
    assert code == 12, err
    assert not out
    marker_lines = [line for line in err.splitlines() if line.startswith("agora-rate-limited ")]
    assert len(marker_lines) == 1, err
    assert marker_lines[0].startswith(f"agora-rate-limited presync-strict agora:{ulid} "), err
    assert "next=" in marker_lines[0] and "retry_after_seconds=" in marker_lines[0]
    assert "非預期的錯誤" not in err


# --- C-896-11 ----------------------------------------------------------------


def test_c896_11_real_subprocess_boundary_rate_limited(env, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    code, source, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = source.split(":")[1]
    parent = store.Index(paths).header(ulid)
    (paths.mirror / ulid / store.raw_name(parent["agora"]["raw"])).unlink()

    child_env = os.environ.copy()
    child_env["FAKE_RCLONE_FAIL"] = f"gdrive:sessions/{ulid}"
    child_env["FAKE_RCLONE_FAIL_MESSAGE"] = LIMIT
    state = {
        "agent": "opencode",
        "source_id": source,
        "parent": parent,
        "fork": False,
        "updates": {},
        "add_tags": [],
        "workdir": str(tmp_path),
        "headless": False,
        "headless_port": None,
        "harness_file": None,
    }
    proc = subprocess.run(
        [sys.executable, "-m", "agora.start_child"],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        env=child_env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["err"]["kind"] == "RateLimited"
    expected_hold = backoff.Hold(**payload["err"]["stop"]["hold"])
    with pytest.raises(store.RateLimited) as exc_info:
        continue_shell._start_payload(payload)
    assert exc_info.value.hold == expected_hold
    assert str(exc_info.value) == str(store.RateLimited(expected_hold))


def test_c896_11_real_subprocess_boundary_deadline_exceeded(env, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    code, source, err = run(capsys, "import", "session", "--external-session-id", "ses_a", "--agent", "opencode")
    assert code == 0, err
    paths = store.Paths.from_env()
    ulid = source.split(":")[1]
    parent = store.Index(paths).header(ulid)
    (paths.mirror / ulid / store.raw_name(parent["agora"]["raw"])).unlink()

    hook_dir = tmp_path / "dl_hook"
    hook_dir.mkdir()
    (hook_dir / "sitecustomize.py").write_text(
        f"""
from agora import cli, deadline, store
_clock = [0.0]
cli._remote_deadline = lambda: deadline.Deadline(1, clock=lambda: _clock[0])
_real = store._communicate
def _comm(cmd, limit):
    res = _real(cmd, limit)
    if "--files-from" in cmd and "gdrive:sessions/{ulid}" in cmd:
        _clock[0] += 2.0
    return res
store._communicate = _comm
""",
        encoding="utf-8",
    )
    child_env = os.environ.copy()
    existing_pp = child_env.get("PYTHONPATH", "")
    child_env["PYTHONPATH"] = f"{hook_dir}{os.pathsep}{existing_pp}" if existing_pp else str(hook_dir)
    state = {
        "agent": "opencode",
        "source_id": source,
        "parent": parent,
        "fork": False,
        "updates": {},
        "add_tags": [],
        "workdir": str(tmp_path),
        "headless": False,
        "headless_port": None,
        "harness_file": None,
    }
    proc = subprocess.run(
        [sys.executable, "-m", "agora.start_child"],
        input=json.dumps(state),
        capture_output=True,
        text=True,
        env=child_env,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["err"]["kind"] == "DeadlineExceeded"
    with pytest.raises(store.DeadlineExceeded) as exc_info:
        continue_shell._start_payload(payload)
    assert exc_info.value.budget == 1.0
    assert exc_info.value.elapsed == 2.0
