import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#608 PR-1 round 3 (J-15, design 9.13): a pending record that is renamed never replaces another.

C-20 `_move_pending` (link+unlink, no replace), C-21 `_restore_pending_name` (put the name back
when the finish did not save), C-22 `_follow` moves first, C-23 a collision is kept, C-24 a
collision after the save is not an error. T-14 is the test kept from the first report.
"""

import json
import os
from pathlib import Path

import pytest

from agora import cli, store
from agora import header as h
from test_cli_sync import env, paths, run, _import, _record, _stage_rescue, _continue  # noqa: F401


def _unsaved(sid: str, source_id: str = "ses_a", **extra) -> Path:
    """An interrupted continue of `sid` as a crash leaves it: an unlocked pending record."""
    paths().pending.mkdir(parents=True, exist_ok=True)
    rec = _record(sid, source_id)
    rec.update(extra)
    path = paths().pending / f"{sid.split(':')[1]}.json"
    path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    return path


# ---- T-14 (C-20, C-23): a rescue of A never replaces B's own unsaved record ----------------

def test_t14_rescue_never_replaces_the_targets_own_record(env, capsys):
    """Kept from the first report. A is rescued to B (staged in the outbox only); B has its own
    unsaved record, which must not be replaced. Its finish fails here, so it stays put."""
    _, a, _ = _import(capsys)
    ulid_a = a.split(":")[1]
    ulid_b = _stage_rescue(a)                       # bare ULID of A's rescue, outbox only
    b = f"agora:{ulid_b}"
    own_b = _unsaved(b, "ses_x", title="B-OWN-UNSAVED")  # "ses_x" is not in the fake agent: finish fails
    own_b_before = own_b.read_bytes()
    path_a = _unsaved(a)
    path_a_before = path_a.read_bytes()
    capsys.readouterr()

    reason = cli.recover_pending(paths(), report=ulid_a)
    err = capsys.readouterr().err

    assert own_b.exists(), "B's own record was replaced by A's rename, then removed by its save"
    assert own_b.read_bytes() == own_b_before, "B's own record must not be replaced by A's"
    assert path_a.read_bytes() == path_a_before, "A's record stays under its own name"
    assert "補存了中斷的接續" not in err, "nothing was saved while the collision holds"
    assert f"[agora] 目標 {b} 那邊另有一筆還沒補存的記錄" in err, err
    assert reason == (f"目標那邊另有一筆還沒補存的記錄（{b}）；請先讓它補存完"
                      f"（對它執行 continue，或執行任何不是 continue 的指令），再重跑 continue"), reason

    # B's record is finished (removed by hand here - as the next run would), then A finishes.
    own_b.unlink()
    cli.recover_pending(paths())
    assert not list(paths().pending.glob("*.json")), "A's record is saved into B and removed"


def _spy_save(monkeypatch, note: list, *, raise_after: bool = True):
    """`_save_continue` that records whether the lock's file held the target name, then fails."""
    def boom(paths_, run_, agent_, exported_, **kwargs):
        note.append(store.continuing(paths(), kwargs["target_id"].split(":")[1]))
        if raise_after:
            raise RuntimeError("模擬存檔失敗")
        return real(paths_, run_, agent_, exported_, **kwargs)
    real = cli._save_continue
    monkeypatch.setattr(cli, "_save_continue", boom)


# ---- T-15 (C-21, H1): the rename is undone when the save fails; P4 holds during the save ----

def test_t15_failed_save_puts_the_name_back_and_lock_followed_during_save(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    ulid_a = a.split(":")[1]
    ulid_b = _stage_rescue(a)
    path_a = _unsaved(a)
    before = path_a.read_bytes()
    held: list = []
    _spy_save(monkeypatch, held)
    capsys.readouterr()

    cli.recover_pending(paths())
    err = capsys.readouterr().err

    assert held == [True], "while the save runs, the record's lock is under the target's name (P4)"
    assert path_a.exists() and path_a.read_bytes() == before, "back under the source's name, same bytes"
    assert not (paths().pending / f"{ulid_b}.json").exists()
    assert f"[agora] 補存 {ulid_a} 失敗，下次再試：模擬存檔失敗" in err, err

    # C-4 sees it by name: the refusal is in force and no agent starts.
    code, out, err = _continue(capsys, a)
    assert code == cli.EXIT_ERROR == 2, err
    assert not env.launched
    assert path_a.read_bytes() == before


def test_t15_name_taken_on_restore_stays_under_the_target_and_says_so(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    ulid_a = a.split(":")[1]
    ulid_b = _stage_rescue(a)
    path_a = _unsaved(a)
    ours_before = path_a.read_bytes()
    ours = paths().pending / f"{ulid_b}.json"     # where our record goes during the save (rename to B)
    other = {"agora_id": a, "agent": "opencode", "dir": "/tmp", "parent": {"id": a, "raw_md5": None},
             "agent_session_id": "ses_x", "title": "OTHER-RECORD"}
    other_bytes = json.dumps(other, ensure_ascii=False).encode()

    def take_the_name_then_fail(*args, **kwargs):
        # another record appears under the source's name while our save runs
        (paths().pending / f"{ulid_a}.json").write_bytes(other_bytes)
        raise RuntimeError("模擬存檔失敗")

    monkeypatch.setattr(cli, "_save_continue", take_the_name_then_fail)
    capsys.readouterr()

    cli.recover_pending(paths())
    err = capsys.readouterr().err

    assert (paths().pending / f"{ulid_a}.json").read_bytes() == other_bytes, "the other record is not touched"
    assert ours.exists() and ours.read_bytes() == ours_before, "ours stays under the target's name, same bytes"
    assert f"[agora] 記錄留在 {ours}，不要刪" in err, err

    # C-4 refuses `continue <source>` by the other record's name; nothing starts, nothing is replaced.
    code, out, err = _continue(capsys, a)
    assert code == cli.EXIT_ERROR == 2, err
    assert not env.launched
    assert (paths().pending / f"{ulid_a}.json").read_bytes() == other_bytes


# ---- T-16 (C-20): _move_pending's four cases, plus the N4/M2 degrades ---------------------

def _record_for(a: str) -> dict:
    return _record(a, "ses_a")


def test_t16_target_absent_renames_with_the_same_inode(env, capsys):
    _, a, _ = _import(capsys)
    ulid_b = h.new_ulid()
    old = _unsaved(a)
    ino = os.stat(old).st_ino
    new = cli._move_pending(old, None, _record_for(a), f"agora:{ulid_b}")
    assert new == paths().pending / f"{ulid_b}.json"
    assert new.exists() and not old.exists()
    assert os.stat(new).st_ino == ino, "same inode: the lock follows the name"


def test_t16_target_present_raises_and_moves_nothing(env, capsys):
    _, a, _ = _import(capsys)
    ulid_b = h.new_ulid()
    old = _unsaved(a)
    old_bytes = old.read_bytes()
    taken = paths().pending / f"{ulid_b}.json"
    taken.write_bytes(b'{"agora_id": "agora:%s", "keep": true}' % ulid_b.encode())
    taken_bytes = taken.read_bytes()
    with pytest.raises(cli.PendingNameTaken):
        cli._move_pending(old, None, _record_for(a), f"agora:{ulid_b}")
    assert old.read_bytes() == old_bytes and taken.read_bytes() == taken_bytes


def test_t16_unlink_failure_gives_the_name_back_and_stays(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    ulid_b = h.new_ulid()
    old = _unsaved(a)
    old_bytes = old.read_bytes()
    real_unlink = os.unlink

    def flaky(p, *args, **kwargs):
        if os.fspath(p) == os.fspath(old):
            raise OSError("模擬 unlink 失敗")
        return real_unlink(p, *args, **kwargs)

    monkeypatch.setattr(cli.os, "unlink", flaky)
    capsys.readouterr()
    got = cli._move_pending(old, None, _record_for(a), f"agora:{ulid_b}")
    err = capsys.readouterr().err
    assert got == old
    assert not (paths().pending / f"{ulid_b}.json").exists(), "the new name was taken back"
    assert old.read_bytes() == old_bytes
    assert "記錄無法改名" in err and str(old) in err, err


def test_t16_link_not_supported_stays_under_the_old_name(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    ulid_b = h.new_ulid()
    old = _unsaved(a)
    old_bytes = old.read_bytes()

    def no_links(*args, **kwargs):
        raise OSError(1, "模擬不支援硬連結")

    monkeypatch.setattr(cli.os, "link", no_links)
    capsys.readouterr()
    got = cli._move_pending(old, None, _record_for(a), f"agora:{ulid_b}")
    err = capsys.readouterr().err
    assert got == old and old.read_bytes() == old_bytes
    assert not (paths().pending / f"{ulid_b}.json").exists()
    assert "記錄無法改名" in err, err


def test_t16_unlink_and_take_back_both_fail_says_both_names(env, capsys, monkeypatch):
    _, a, _ = _import(capsys)
    ulid_b = h.new_ulid()
    old = _unsaved(a)
    new = paths().pending / f"{ulid_b}.json"
    real_unlink = os.unlink

    def flaky(p, *args, **kwargs):
        if os.fspath(p) in (os.fspath(old), os.fspath(new)):
            raise OSError("模擬 unlink 失敗")
        return real_unlink(p, *args, **kwargs)

    monkeypatch.setattr(cli.os, "unlink", flaky)
    capsys.readouterr()
    got = cli._move_pending(old, None, _record_for(a), f"agora:{ulid_b}")
    err = capsys.readouterr().err
    assert got == old and old.exists() and new.exists()
    assert str(old) in err and str(new) in err, err


# ---- T-17 (C-22, C-23; M3): the locked path. Collision keeps the work; no collision is as before

def _locked_run(a: str, rec: dict | None = None):
    """A run holding its own record's lock, the way `cmd_continue` does for its own write."""
    record = rec or _record_for(a)
    path, lock = cli._write_pending(paths(), record)
    return cli._Run(paths(), record, pending=path, lock=lock), path, lock


@pytest.mark.parametrize("check_drive", [False, True], ids=["periodic", "final"])
def test_t17_collision_keeps_the_work_on_the_locked_path(env, capsys, monkeypatch, check_drive):
    _, a, _ = _import(capsys)
    ulid_a = a.split(":")[1]
    ulid_b = _stage_rescue(a)                             # the target A would move to
    own_b = _unsaved(f"agora:{ulid_b}", "ses_x", title="B-OWN")   # B's own record is there
    run_, path_a, lock = _locked_run(a)
    lock_a_before = run_.pending
    b_before = own_b.read_bytes()
    a_before = path_a.read_bytes()
    target_before = run_.target
    cont_b_before = store.continuing(paths(), ulid_b)
    monkeypatch.setattr(cli, "_save_continue", lambda *a_, **k: pytest.fail("nothing may be saved"))
    agent = cli.load_agent("opencode")
    agent.sessions["ses_a"].append("ZZ 新發言")
    exported = agent.export("ses_a")
    try:
        saved, target, note = cli._write_one(paths(), run_, exported, agent, check_drive=check_drive)
    finally:
        lock.close()
    assert saved is None and note is None
    assert run_.pending_kept is True
    assert run_.kept_reason and run_.kept_reason.startswith(f"目標那邊另有一筆還沒補存的記錄（agora:{ulid_b}）")
    assert run_.target == target_before and run_.pending == lock_a_before, "no state moved"
    assert path_a.read_bytes() == a_before and own_b.read_bytes() == b_before
    assert store.continuing(paths(), ulid_a) is False, "the lock is released by close above"
    assert store.continuing(paths(), ulid_b) == cont_b_before, "continuing(B) as it was before the call"
    assert f"目標 agora:{ulid_b} 那邊另有一筆還沒補存的記錄，這筆先留在 pending" in capsys.readouterr().err


def test_t17_no_collision_renames_as_before(env, capsys):
    """Guard: without a record of its own on the target, the rename works and the lock follows it."""
    _, a, _ = _import(capsys)
    ulid_b = _stage_rescue(a)
    run_, path_a, lock = _locked_run(a)
    ino = os.stat(path_a).st_ino
    agent = cli.load_agent("opencode")
    agent.sessions["ses_a"].append("ZZ 新發言")
    exported = agent.export("ses_a")
    try:
        cli._write_one(paths(), run_, exported, agent, check_drive=False)
        assert run_.pending_kept is False
        assert run_.pending == paths().pending / f"{ulid_b}.json"
        assert not path_a.exists()
        assert os.stat(run_.pending).st_ino == ino
        assert store.continuing(paths(), ulid_b) is True, "the lock now answers for the target"
    finally:
        lock.close()


# ---- T-18 (M1): ordering - a rescue of A never replaces B's record, whichever name sorts first

@pytest.mark.parametrize("own_first", [True, False], ids=["target-first", "source-first"])
def test_t18_order_of_names_never_replaces_a_record(env, capsys, own_first):
    _, a, _ = _import(capsys)
    ulid_a = a.split(":")[1]
    # The target is an indexed rescue of A (so A's save resolves to it), with its own record.
    ulid_b = h.new_ulid(1_000) if own_first else h.new_ulid(int(store.now() * 1000) + 10**9)
    assert (ulid_b < ulid_a) == own_first
    ulid_b = _stage_rescue(a, new_id=ulid_b)
    store.upload_batch(store.Drive(paths()), paths())
    own_b = _unsaved(f"agora:{ulid_b}", "ses_a", title="B-OWN")
    own_b_before = own_b.read_bytes()
    path_a = _unsaved(a)
    path_a_before = path_a.read_bytes()
    capsys.readouterr()

    cli.recover_pending(paths())
    capsys.readouterr()

    # Whichever is first, B's own record is never replaced: it is finished (gone) or unchanged.
    if own_b.exists():
        assert own_b.read_bytes() == own_b_before
    # A's record is either still under its own name, unchanged, or has been saved.
    if path_a.exists():
        assert path_a.read_bytes() == path_a_before
    # Second round: whatever is left gets finished.
    cli.recover_pending(paths())
    assert not list(paths().pending.glob("*.json")), list(paths().pending.iterdir())


# ---- T-19 (C-24; N2): a collision after the save is not an error ---------------------------

@pytest.mark.parametrize("error", [cli.PendingNameTaken("x"), OSError("y")],
                         ids=["taken", "oserror"])
def test_t19_follow_after_save_collision_does_not_fail_the_write(env, capsys, monkeypatch, error):
    _, a, _ = _import(capsys)
    run_, path_a, lock = _locked_run(a)
    real_follow = cli._follow

    def fail_on_post_save(run, target_id, *, note=True):
        if note is False:          # the post-save follow (C-24)
            raise error
        return real_follow(run, target_id, note=note)

    monkeypatch.setattr(cli, "_follow", fail_on_post_save)
    agent = cli.load_agent("opencode")
    agent.sessions["ses_a"].append("ZZ 存檔後")
    exported = agent.export("ses_a")
    try:
        saved, target, note = cli._write_one(paths(), run_, exported, agent, check_drive=True)
    finally:
        lock.close()
    assert saved is not None, "the save happened and its answer comes back"
    assert run_.wrote is True and run_.last_md5 == exported.raw_digest()
    assert run_.target == saved[0] == target
    assert run_.pending == path_a, "the record stays under its current name"


# ---- T-20 (C-21, the last write-back): cmd_continue puts the name back, both branches ------

@pytest.mark.parametrize("branch", ["raises", "kept"])
def test_t20_last_write_back_puts_the_name_back(env, capsys, monkeypatch, branch):
    _, a, _ = _import(capsys)
    ulid_a = a.split(":")[1]
    ulid_b = _stage_rescue(a)
    env.sleep = 0.01
    env.speak_rounds = 1
    # The write resolves to B (a rescue of A, as after a deletion mid-run): the record moves to B.
    monkeypatch.setattr(cli, "_write_target",
                        lambda paths_, run_, *, check_drive: (f"agora:{ulid_b}", {"id": f"agora:{ulid_b}"}, False))
    attempted = []
    if branch == "raises":
        def boom(*args, **kwargs):
            attempted.append(kwargs.get("target_id"))
            raise RuntimeError("模擬存檔失敗")
        monkeypatch.setattr(cli, "_save_continue", boom)
    else:
        def final_kept(run_, agent_):
            cli._follow(run_, f"agora:{ulid_b}")          # the rename happened (locked, this run)
            run_.pending_kept = True
            run_.kept_reason = "目標的狀態這次確認不了"
            return None, run_.target, None
        monkeypatch.setattr(cli, "_final_write", final_kept)

    code, out, err = _continue(capsys, a)

    assert code == cli.EXIT_ERROR == 2, err
    assert (paths().pending / f"{ulid_a}.json").exists(), "back under the source's name"
    assert not (paths().pending / f"{ulid_b}.json").exists()
    if branch == "raises":
        assert attempted == [f"agora:{ulid_b}"], "the save was attempted against the target (the rename happened)"
        assert "模擬存檔失敗" in err, err
