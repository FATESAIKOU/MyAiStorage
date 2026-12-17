import _guard

"""#744 PR-C1c, C-74: `agora lease` answers a rate limit exactly as it did before C1c.

Since C1c `RateLimited` is a `RemoteStop`, so it leaves `Leases.inspect` instead of turning into an
"unknown" row; `lease_cli` answers it per id and the outside is unchanged: exit 8, one
`agora-lease-unverified <id>` line per id, the JSON row of an unverified id. It is never exit 12 and never
prints an `agora-rate-limited` line. The expected values below are written out here (what main fc68513e
answered); they are not computed by running another version."""

import json
import re
import time

import pytest

from agora import backoff, cli, lease, remote_exit, store
from _deadline_744_world import DEADLINE_RE  # noqa: F401
from test_lease_cli import ID, OTHER, fake_drive

LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
NOW = 1_000_000.0


@pytest.fixture(autouse=True)
def pinned(monkeypatch):
    monkeypatch.setattr(backoff, "_warned", set())
    for name in backoff.ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _held_by_me(folder):
    """A lease of the CLI's own identity that is valid at the pinned clock (alice, 600 s)."""
    (folder / "lease.json").write_text(json.dumps({
        "version": 1, "session_id": f"agora:{ID}", "owner_id": "alice", "host": lease.host_id(), "agent": None,
        "started_at": lease.timestamp(NOW - 10), "expires_at": lease.timestamp(NOW + 590), "ttl": 600,
        "lease_epoch": 1}), encoding="utf-8")


def _limit_nth(monkeypatch, n):
    """From the n-th Drive call of the command on, every call is a fresh rate limit (the gate is bypassed
    by `agora lease`, so a real limit is only ever "fresh"); the calls before it really run."""
    real, seen = store.Drive._run, []

    def run(self, *args, **kw):
        seen.append(args)
        if len(seen) >= n:
            raise store.RateLimited(backoff.Hold(next_retry_at=NOW + 30, retry_after=30, consecutive=1, scope="default"))
        return real(self, *args, **kw)

    monkeypatch.setattr(store.Drive, "_run", run)
    return seen


def _answer(capsys, *argv):
    code = cli.main(["lease", *argv, "--json"])
    out = capsys.readouterr()
    return code, json.loads(out.out), out.err.splitlines()


def _no_time(value):
    if isinstance(value, list):
        return [_no_time(v) for v in value]
    return {k: v for k, v in value.items() if k != "checked_at"}


UNVERIFIED_ROW = {"session_id": f"agora:{ID}", "state": "unknown", "code": "unverified"}
INSPECT_ROW = {"session_id": f"agora:{ID}", "state": "unknown", "strict": True, "holder": None, "code": "unverified"}
MARKER = [f"agora-lease-unverified agora:{ID}"]


def _nothing_of_C1c_leaks(err_lines):
    assert not [l for l in err_lines if l.startswith("agora-rate-limited")]


# --- the first Drive call is limited (for `change` that is its first step, the `inspect`, outside its own try) ---------

@pytest.mark.parametrize("action", ["inspect", "acquire", "renew", "release"])
def test_c74_first_call_limited_is_8_and_unverified(monkeypatch, tmp_path, capsys, action):
    fake_drive(monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    code, row, err = _answer(capsys, action, "--session", ID)
    assert code == 8 == cli.EXIT_LEASE_UNVERIFIED and code != cli.EXIT_RATE_LIMITED
    assert _no_time(row) == (INSPECT_ROW if action == "inspect" else UNVERIFIED_ROW)
    assert err == MARKER
    _nothing_of_C1c_leaks(err)


def test_c74_inspect_of_many_asks_every_id_and_answers_each(monkeypatch, tmp_path, capsys):
    folder = fake_drive(monkeypatch, tmp_path)
    (folder.parent / OTHER).mkdir()
    (folder.parent / OTHER / "session.md").write_text("s", encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    code, rows, err = _answer(capsys, "inspect", "--sessions", ID, OTHER)
    assert code == 8
    assert [r["session_id"] for r in rows] == [f"agora:{ID}", f"agora:{OTHER}"]
    assert all(r["state"] == "unknown" and r["code"] == "unverified" for r in rows)
    assert err == [f"agora-lease-unverified agora:{ID}", f"agora-lease-unverified agora:{OTHER}"]


# --- limited in the middle -------------------------------------------------------------------------------------------

def test_c74_inspect_read_of_the_lease_is_limited(monkeypatch, tmp_path, capsys):
    folder = fake_drive(monkeypatch, tmp_path)
    _held_by_me(folder)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    _limit_nth(monkeypatch, 2)                    # the look is call 1, `_read_holder`'s download is call 2
    code, row, err = _answer(capsys, "inspect", "--session", ID)
    assert code == 8 and _no_time(row) == INSPECT_ROW and err == MARKER


@pytest.mark.parametrize("action,n", [("acquire", 3), ("renew", 4), ("release", 4)])
def test_c74_the_inspect_after_the_write_is_limited(monkeypatch, tmp_path, capsys, action, n):
    folder = fake_drive(monkeypatch, tmp_path)
    if action != "acquire":
        _held_by_me(folder)
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    seen = _limit_nth(monkeypatch, n)
    code, row, err = _answer(capsys, action, "--session", ID)
    assert code == 8 and _no_time(row) == UNVERIFIED_ROW and err == MARKER
    assert len(seen) == n                          # it really got that far: the write was done, the read-back was not
    _nothing_of_C1c_leaks(err)


def test_c74_the_exit_code_12_never_appears_in_lease(monkeypatch, tmp_path, capsys):
    """`EXIT_RATE_LIMITED` is a code of the other commands; `lease` keeps its own protocol (C-74)."""
    fake_drive(monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    for action in ("inspect", "acquire", "renew", "release"):
        code, _row, err = _answer(capsys, action, "--session", ID)
        assert code != cli.EXIT_RATE_LIMITED
        _nothing_of_C1c_leaks(err)
