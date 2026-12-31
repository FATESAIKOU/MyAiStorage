"""#744 PR-B review 1: every `except StoreError` that falls back or carries on lets `DeadlineExceeded` through."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import shutil

import pytest

from agora import background, deadline as dl, store
from test_segment_write import (_drive_folder, _stage, _update_session, data_of,  # noqa: F401
                                env)
from _deadline_744_world import slow


def _expired_drive(paths):
    clock = [0.0]
    d = dl.Deadline(1, clock=lambda: clock[0])
    clock[0] = 5.0
    assert d.expired()
    return store.Drive(paths, deadline=d)


def _deadline_exc():
    return store._deadline_error(dl.Deadline(1), "x")


def _exactly_deadline(exc_info):
    assert type(exc_info.value) is store.DeadlineExceeded       # not a plain StoreError wearing its words


# ---- high 1: delete_session ---------------------------------------------------------------

def test_delete_session_with_a_spent_budget_raises_deadline_exceeded(env):
    paths = store.Paths.from_env()
    with pytest.raises(store.StoreError) as e:
        store.delete_session(paths, _expired_drive(paths), "01" + "0" * 24)
    _exactly_deadline(e)


def test_delete_session_purge_fails_then_the_listing_runs_out_of_budget(env, monkeypatch):
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    monkeypatch.setattr(drive, "_run", lambda *a, **k: (_ for _ in ()).throw(store.StoreError("boom")))
    monkeypatch.setattr(drive, "list_sessions", lambda: (_ for _ in ()).throw(_deadline_exc()))
    with pytest.raises(store.StoreError) as e:
        store.delete_session(paths, drive, "01" + "0" * 24)
    _exactly_deadline(e)


def test_trash_queue_with_a_spent_budget_leaves_run_with_deadline(env, monkeypatch):
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    paths = store.Paths.from_env()
    ulid = "01" + "0" * 24
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / ulid).write_text("", encoding="utf-8")
    clock = [0.0]
    d = dl.Deadline(1, clock=lambda: clock[0])
    clock[0] = 5.0
    assert background.start(paths, deadline=d) == background.DEADLINE
    assert (paths.trash_queue / ulid).exists()                  # still queued, not reported as a plain failure


# ---- high 2: _listing_with_md5 ------------------------------------------------------------

def test_listing_with_md5_raises_the_deadline_and_still_returns_other_errors(env, monkeypatch):
    paths = store.Paths.from_env()
    with pytest.raises(store.StoreError) as e:
        store._listing_with_md5(_expired_drive(paths))
    _exactly_deadline(e)
    drive = store.Drive(paths)
    monkeypatch.setattr(drive, "list_sessions_with_ids", lambda: (_ for _ in ()).throw(store.StoreError("offline")))
    got = store._listing_with_md5(drive)
    assert type(got) is store.StoreError                          # an ordinary failure is still a value


def test_upload_batch_whose_confirming_listing_times_out_raises_deadline(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(1, tag=3), title="late")
    # After #817 the confirmation is one directed look, so a slow `--fast-list` no longer
    # reaches it: make that look itself the call that runs out the budget.
    slow(monkeypatch, f"sessions/{ulid}", 6)
    with pytest.raises(store.StoreError) as e:
        store.upload_batch(store.Drive(paths, deadline=dl.Deadline(2.0)), paths)
    _exactly_deadline(e)
    assert e.value.op == "確認列表"                               # the confirmation phase ran out
    assert store.outbox_count(paths) == 1                         # nothing left the outbox unconfirmed


# ---- middle 3-5 ---------------------------------------------------------------------------

def test_ids_of_lets_the_deadline_through(env):
    paths = store.Paths.from_env()
    with pytest.raises(store.StoreError) as e:
        store._ids_of(_expired_drive(paths), {}, ["A" * 26], lambda *_: None)
    _exactly_deadline(e)


def test_ids_of_still_swallows_an_ordinary_failure(env, monkeypatch):
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    monkeypatch.setattr(drive, "folder_ids", lambda: (_ for _ in ()).throw(store.StoreError("x")))
    assert store._ids_of(drive, {}, ["A" * 26], lambda *_: None) == {}


def test_delete_batch_lets_the_deadline_through(env):
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    with pytest.raises(store.StoreError) as e:
        store._delete_batch(_expired_drive(paths), paths, ["x/seg-1"])
    _exactly_deadline(e)


def _purge_raises_deadline(monkeypatch):
    real = store.Drive._run

    def run(self, *args, **kw):
        if args and args[0] == "purge":
            raise _deadline_exc()
        return real(self, *args, **kw)

    monkeypatch.setattr(store.Drive, "_run", run)
    return real


def _purged_before_the_copy(paths, env, monkeypatch):
    """A round whose folder is purged before the copies land, so the copies re-create it.

    The caller decides how that round is kept from confirming; either way its record of the
    folder ID it aimed at is already on disk, which is what a later round compares."""
    ulid, _ = _stage(paths, data_of(2))
    store.upload_batch(store.Drive(paths), paths)
    _update_session(paths, env, ulid, "改過", data_of(2, tag=5))
    real, state = store._copy_batch, {"n": 0}

    def purge_first(drive, p, names, **kw):
        state["n"] += 1
        if state["n"] == 1:
            shutil.rmtree(_drive_folder(env, ulid))
        return real(drive, p, names, **kw)

    monkeypatch.setattr(store, "_copy_batch", purge_first)
    return ulid, real


def test_purge_of_our_own_recreated_folder_lets_the_deadline_through(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid, _ = _purged_before_the_copy(paths, env, monkeypatch)
    _purge_raises_deadline(monkeypatch)
    with pytest.raises(store.StoreError) as e:
        store.upload_batch(store.Drive(paths), paths)
    _exactly_deadline(e)
    assert (paths.outbox / ulid).exists() or any(paths.outbox.iterdir())   # the work is not gone


def test_purge_across_rounds_lets_the_deadline_through(env, monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: this test is about the folder-ID read (fallback, C-7)
    paths = store.Paths.from_env()
    ulid, real_copy = _purged_before_the_copy(paths, env, monkeypatch)
    # C-13 (#787): round one cannot confirm because the confirmation's folder-ID read loses
    # the re-created folder (`ids_before` must work - that is what writes the record).
    real_ids = store.Drive.folder_ids
    reads = {"n": 0}

    def second_without_ids(self):
        reads["n"] += 1
        return real_ids(self) if reads["n"] == 1 else {}

    monkeypatch.setattr(store.Drive, "folder_ids", second_without_ids)
    assert store.upload_batch(store.Drive(paths), paths) == [ulid]
    assert reads["n"] == 2, reads
    monkeypatch.setattr(store, "_copy_batch", real_copy)
    monkeypatch.setattr(store.Drive, "folder_ids", real_ids)
    _purge_raises_deadline(monkeypatch)
    with pytest.raises(store.StoreError) as e:
        store.upload_batch(store.Drive(paths), paths)
    _exactly_deadline(e)


def test_process_trash_queue_purge_failure_without_deadline_is_still_swallowed(env, monkeypatch):
    paths = store.Paths.from_env()
    ulid = "01" + "0" * 24
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / ulid).write_text("", encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "purge")
    background.process_trash_queue(paths, store.Drive(paths))      # no raise: it stays queued
    assert (paths.trash_queue / ulid).exists()


def test_process_trash_queue_lets_the_deadline_leave_instead_of_a_warning(env):
    paths = store.Paths.from_env()
    ulid = "01" + "0" * 24
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / ulid).write_text("", encoding="utf-8")
    with pytest.raises(store.StoreError) as e:
        background.process_trash_queue(paths, _expired_drive(paths))
    _exactly_deadline(e)
    assert (paths.trash_queue / ulid).exists()


def test_delete_session_purge_deadline_is_not_swallowed_by_a_normal_listing_and_absent_look(env, monkeypatch):
    paths = store.Paths.from_env()
    drive = store.Drive(paths)
    monkeypatch.setattr(drive, "_run", lambda *a, **k: (_ for _ in ()).throw(_deadline_exc()))
    monkeypatch.setattr(drive, "list_sessions", lambda: {})
    monkeypatch.setattr(store, "_directed_look", lambda d, u: store._Look(there=False, files={}))
    with pytest.raises(store.StoreError) as e:
        store.delete_session(paths, drive, "01" + "0" * 24)
    _exactly_deadline(e)
