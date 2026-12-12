"""#744 PR-B C-14 (B): `continue`'s last write-back fails closed when Drive cannot be asked in time."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import time

import pytest

from agora import cli, store
from test_cli_sync import _continue, _import, env, on_drive, paths, run  # noqa: F401
from _deadline_744_world import DEADLINE_RE, marker_lines, tree


def _hang_the_final_write(monkeypatch, match, *, mark_gone=None):
    """The Drive looks start hanging only when the last write-back begins (the ones before are the
    command's own opening checks); `mark_gone` is a ULID this machine "learns" is gone just then."""
    real = cli._final_write

    def hang(run_, agent):
        if mark_gone:
            store.Index(paths()).add_missing([mark_gone])    # the resolver then goes to the strict sync
        monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", match)
        monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "8")
        return real(run_, agent)

    monkeypatch.setattr(cli, "_final_write", hang)


@pytest.mark.parametrize("match", ["gdrive:sessions/", "--fast-list"], ids=["look", "listing"])
def test_c14_b_continue_final_write_is_exit_11_and_keeps_the_pending_record(env, capsys, monkeypatch, match):
    code, a, _ = _import(capsys)
    assert code == 0
    ulid = a.strip().split(":")[1]
    env.sleep = 0.01
    env.speak_rounds = 1
    env.sessions["ses_a"].append("ZZ 新的一句")
    drive_before = tree(on_drive(a).parent.parent)
    _hang_the_final_write(monkeypatch, match, mark_gone=ulid if match == "--fast-list" else None)
    monkeypatch.setenv("AGORA_REMOTE_DEADLINE_SECONDS", "1")
    monkeypatch.setattr(cli, "_save", lambda *args, **kw: pytest.fail("a write was attempted"))
    capsys.readouterr()
    t0 = time.monotonic()
    code, out, err = _continue(capsys, a.strip(), "--sync-period", "0")
    assert time.monotonic() - t0 < 8
    assert code == cli.EXIT_DEADLINE == 11, err
    marks = [m for m in marker_lines(err) if m.startswith("agora-deadline")]
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]) and f"presync-strict {a.strip()} " in marks[0], marks
    assert (paths().pending / f"{ulid}.json").exists()            # next command's recovery tries again
    assert store.outbox_count(paths()) == 0
    assert tree(on_drive(a).parent.parent) == drive_before
