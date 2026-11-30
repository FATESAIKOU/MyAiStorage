import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#608 PR-2 (C-3, C-6, C-14, C-17): `_lost_in_cloud` asks one directed look first.

T-6 is the table from design 9.1: one row per situation, each asserting the answer and how many
directed looks and whole listings the call made. T-7 is C-6: a gone target still gets the full
sync, so the rescue that is only on Drive is still found.
"""

import json
import os
import shutil
import sys
from collections import Counter
from pathlib import Path

import pytest

from agora import cli, store
from test_cli_sync import env as sync_env, paths, run, _import, _record, _stage_rescue  # noqa: F401
from test_directed_confirm import world  # noqa: F401
from test_segment_write import FAKE, _drive_folder, _stage, data_of, env  # noqa: F401


def _count(monkeypatch) -> Counter:
    """Count the two Drive reads `_lost_in_cloud` can make; call after the scenario is set up."""
    calls = Counter()
    for name, key in (("list_one", "directed"), ("list_sessions", "full")):
        real = getattr(store.Drive, name)

        def counted(self, *args, _real=real, _key=key, **kw):
            calls[_key] += 1
            return _real(self, *args, **kw)
        monkeypatch.setattr(store.Drive, name, counted)
    return calls


def _nothing(paths_, env_, monkeypatch, x):
    return x


def _empty_folder(paths_, env_, monkeypatch, x):
    for f in _drive_folder(env_, x).iterdir():
        f.unlink()
    return x


def _look_fails(paths_, env_, monkeypatch, x):
    def broken(self, ulid, **kw):
        raise store.StoreError("rclone lsjson 失敗（rc=1）：500 backend error")
    monkeypatch.setattr(store.Drive, "list_one", broken)
    return x


def _gone(paths_, env_, monkeypatch, x):
    shutil.rmtree(_drive_folder(env_, x))
    return x


def _gone_listing_has_it(paths_, env_, monkeypatch, x):
    _gone(paths_, env_, monkeypatch, x)
    monkeypatch.setattr(store.Drive, "list_sessions", lambda self: {x: {"session.md": "m"}})
    return x


def _gone_no_sessions(paths_, env_, monkeypatch, x):
    _gone(paths_, env_, monkeypatch, x)
    monkeypatch.setattr(store.Drive, "list_sessions", lambda self: None)
    return x


def _gone_listing_fails(paths_, env_, monkeypatch, x):
    _gone(paths_, env_, monkeypatch, x)

    def broken(self):
        raise store.StoreError("rclone lsjson 失敗（rc=1）：500 backend error")
    monkeypatch.setattr(store.Drive, "list_sessions", broken)
    return x


def _only_orphans(paths_, env_, monkeypatch, x):
    folder = _drive_folder(env_, x)
    (folder / "session.md").unlink()
    (folder / "orphan.bin").write_bytes(b"left over")
    return x


def _never_confirmed(paths_, env_, monkeypatch, x):
    z, _ = _stage(paths_, data_of(1, tag=7))      # in the outbox, never sent: nobody said Drive has it
    return z


def _unreadable_look(paths_, env_, monkeypatch, x):
    # #607 C-10: rclone said 0 with output that is not a file list; `_run` returns it, so
    # the real `list_one` reads it (it used to be a JSONDecodeError from a fake list_one).
    monkeypatch.setattr(store.Drive, "_run", lambda self, *a, **kw: "<html>500</html>")
    return x


def _bad_timeout(paths_, env_, monkeypatch, x):
    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "abc")
    return x


# (id, setup, answer, directed looks, whole listings). `answer` "raises" means a StoreError comes out.
T6_CASES = [
    ("在", _nothing, False, 1, 0),
    ("空資料夾", _empty_folder, False, 1, 0),
    ("失敗", _look_fails, False, 1, 0),
    ("不在｜沒有它", _gone, True, 1, 1),
    ("不在｜有它", _gone_listing_has_it, False, 1, 1),
    ("不在｜沒有 sessions/（None）", _gone_no_sessions, False, 1, 1),
    ("不在｜列表失敗", _gone_listing_fails, False, 1, 1),
    ("只剩孤兒｜有它", _only_orphans, False, 1, 1),
    ("在 outbox 且從沒確認過", _never_confirmed, False, 0, 0),
    ("回應讀不懂", _unreadable_look, False, 1, 0),
    ("AGORA_LOOK_TIMEOUT_SECONDS 是壞值", _bad_timeout, "raises", 0, 0),
]


@pytest.mark.parametrize("case", T6_CASES, ids=[c[0] for c in T6_CASES])
def test_t6_lost_in_cloud_table(world, monkeypatch, case):
    """T-6 (C-3, C-14, C-17): each row's answer and how many of each read the call made."""
    _label, setup, answer, directed, full = case
    paths, x, y, env_ = world
    ulid = setup(paths, env_, monkeypatch, x)
    calls = _count(monkeypatch)

    if answer == "raises":
        with pytest.raises(store.StoreError):
            cli._lost_in_cloud(paths, f"agora:{ulid}")
    else:
        assert cli._lost_in_cloud(paths, f"agora:{ulid}") is answer
    assert calls["directed"] == directed, dict(calls)
    assert calls["full"] == full, dict(calls)


def test_lost_in_cloud_bootstrap_unreadable_is_false(world, monkeypatch, tmp_path):
    """#607 C-10 / M-1 (J-6): the root ID is not set, so `folder_id()` reads the root listing
    itself and gets a bad reply: that exception is the bootstrap's, not the look's, and the
    kept `except` in `_lost_in_cloud` answers False. Nothing is deleted and nothing raises."""
    paths, x, y, env_ = world
    wrapper = tmp_path / "rclone-bad-root"
    wrapper.write_text(f'#!/bin/sh\n'
                       f'case "$*" in *"lsjson gdrive: --dirs-only"*) echo "not json"; exit 0;; esac\n'
                       f'exec {sys.executable} {FAKE} "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_FOLDER_NAME", "agora-bootstrap-607")   # no root ID for this name yet
    assert cli._lost_in_cloud(paths, f"agora:{x}") is False


def test_t7_gone_target_with_a_rescue_on_drive_still_syncs_and_finds_it(sync_env, capsys, monkeypatch):
    """T-7 (C-6): the target is gone from Drive, its rescue is on Drive but not indexed here yet.

    The last write still syncs (store.sync is called), and the sync brings the rescue in, so the
    write goes to it. Same answer as before PR-2.
    """
    _, a, _ = _import(capsys)
    ulid_a = a.split(":")[1]
    rescue = _stage_rescue(a)
    store.upload_batch(store.Drive(paths()), paths())
    store.Index(paths()).add_missing([rescue])   # not yet known as a child here; the sync must bring it in
    shutil.rmtree(_drive_folder(Path(os.environ["FAKE_REMOTE"]), ulid_a))

    real_sync = store.sync
    syncs = []

    def counting_sync(*args, **kwargs):
        syncs.append(1)
        return real_sync(*args, **kwargs)
    monkeypatch.setattr(store, "sync", counting_sync)

    target, hdr, is_new = cli._write_target(paths(), cli._Run(paths(), _record(a)), check_drive=True)

    assert len(syncs) >= 1, "a gone target still gets the full sync before the write"
    assert target == f"agora:{rescue}", target
    assert is_new is False


def test_c17_edit_with_a_bad_look_timeout_is_a_setting_error_and_writes_nothing(sync_env, capsys, monkeypatch):
    """C-17 at the CLI: `edit` asks "is it still in the cloud" before it writes, so a bad
    AGORA_LOOK_TIMEOUT_SECONDS is a setting error (EXIT_ERROR, the variable named), not a silent pass."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":")[1]
    before = store.Index(paths()).header(ulid)

    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "abc")
    code, out, err = run(capsys, "edit", "session", sid, "--add-tag", "c17")

    assert code == cli.EXIT_ERROR, (code, err)
    assert "AGORA_LOOK_TIMEOUT_SECONDS" in err and "不是整數" in err, err
    assert store.Index(paths()).header(ulid) == before, "nothing was written"

    monkeypatch.delenv("AGORA_LOOK_TIMEOUT_SECONDS")
    code, out, err = run(capsys, "edit", "session", sid, "--add-tag", "c17")
    assert code == 0, err   # control: the same command succeeds once the setting is good


def _leave_record_for(a: str) -> Path:
    """An interrupted run of A that never finished: its record, not held by anyone."""
    pending = paths().pending / f"{a.split(':')[1]}.json"
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text(json.dumps(_record(a), ensure_ascii=False), encoding="utf-8")
    return pending


def test_c17_recover_pending_with_a_bad_look_timeout_keeps_the_record(sync_env, capsys, monkeypatch):
    """C-17 in the finish of an interrupted record: its write-back asks "is it still in the cloud",
    so a bad AGORA_LOOK_TIMEOUT_SECONDS fails that finish. The record stays where it was, byte for
    byte, and nothing new is saved to Drive. It is not passed through as "still there"."""
    _, a, _ = _import(capsys)
    ulid = a.split(":")[1]
    pending = _leave_record_for(a)
    before = pending.read_bytes()
    sessions = Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions"
    folders = sorted(p.name for p in sessions.iterdir())
    capsys.readouterr()   # drop the import's output

    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "abc")
    assert cli.recover_pending(paths()) is None
    err = capsys.readouterr().err

    assert f"[agora] 補存 {ulid} 失敗，下次再試：" in err, err
    assert "AGORA_LOOK_TIMEOUT_SECONDS" in err, err
    assert pending.read_bytes() == before
    assert sorted(p.name for p in sessions.iterdir()) == folders, "no new session was saved"


def test_c17_continue_with_a_bad_look_timeout_ends_with_the_setting_error_and_keeps_the_record(sync_env, capsys, monkeypatch):
    """C-17 in `continue` (J-29): the look for A's Drive folder happens in `_refuse_if_gone`, before
    `_refuse_unsaved`. A bad AGORA_LOOK_TIMEOUT_SECONDS ends it with exit 2 and the setting error as
    the last line; no agent starts, and the unsaved record stays byte for byte."""
    _, a, _ = _import(capsys)
    pending = _leave_record_for(a)
    before = pending.read_bytes()
    launched = []

    def stop_at_launch(paths_, state):
        launched.append(state)
        raise KeyboardInterrupt("launch boundary")
    monkeypatch.setattr(cli, "_start_child", stop_at_launch)
    capsys.readouterr()   # drop the import's output

    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "abc")
    code, _, err = run(capsys, "continue", "session", a, "--agent", "opencode", "--dir", "/tmp",
                       "--sync-period", "0.005")
    last = err.strip().splitlines()[-1]

    assert code == cli.EXIT_ERROR, (code, err)
    assert "AGORA_LOOK_TIMEOUT_SECONDS" in last and "不是整數" in last, err
    assert launched == [], "no agent was started"
    assert pending.read_bytes() == before, "the unsaved record is unchanged"
