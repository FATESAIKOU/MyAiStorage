import _guard  # noqa: F401

# #953: `restore_done` and `_rescue_deleted` must hold `session_write_lock(paths, ulid)`
# when renaming outbox folders so they cannot interleave with a writer's `stage`.
# All tests run with `AGORA_EDIT_LOCK_TIMEOUT=0` and hold the session lock directly
# (no sleeps or wall-clock races).

import contextlib
import shutil
from pathlib import Path

from agora import cache, deadline as dl, header as h, store
from test_push_directed_list_789 import _machine, world  # noqa: F401


def _header(ulid: str, title: str = "v1") -> dict:
    return {
        "type": "Session",
        "title": title,
        "tags": [],
        "id": f"agora:{ulid}",
        "refs": [],
        "case": None,
        "agora": {
            "header": h.HEADER_VERSION,
            "created_at": "2026-10-02T00:00:00Z",
            "updated_at": "2026-10-02T00:00:00Z",
            "relation": "import",
            "parents": [],
            "source": {
                "agent": "opencode",
                "session_id": "ses_953",
                "created_at": "2026-10-01T00:00:00Z",
            },
        },
    }


def _make_paths(monkeypatch) -> store.Paths:
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "0")
    return store.Paths.from_env()


def test_restore_done_respects_session_write_lock(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}')
    done = paths.outbox / f".done-{ulid}"
    folder.rename(done)

    with store.session_write_lock(paths, ulid, timeout=0):
        store.restore_done(paths)
        assert done.is_dir(), "restore_done renamed .done- while session_write_lock was held"
        assert not folder.exists(), "restore_done created outbox/<ulid> while lock was held"

    # Once unlocked, the next round puts it back cleanly.
    store.restore_done(paths)
    assert folder.is_dir()
    assert not done.exists()


def test_restore_done_selected_respects_session_write_lock(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}')
    done = paths.outbox / f".done-{ulid}"
    folder.rename(done)

    with store.session_write_lock(paths, ulid, timeout=0):
        store.restore_done(paths, selected={ulid})
        assert done.is_dir(), "restore_done(selected=...) renamed .done- while lock was held"
        assert not folder.exists(), "restore_done(selected=...) created outbox/<ulid> while lock was held"

    store.restore_done(paths, selected={ulid})
    assert folder.is_dir()
    assert not done.exists()


def test_rescue_deleted_respects_session_write_lock(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    messages: list[str] = []

    with store.session_write_lock(paths, ulid, timeout=0):
        new_id = store._rescue_deleted(paths, folder, ulid, messages.append)
        assert new_id is None, "_rescue_deleted rescued while session_write_lock was held"
        assert folder.is_dir(), "_rescue_deleted moved outbox/<ulid> while lock was held"
        assert not (paths.outbox / f".done-{ulid}").exists()
        assert messages, "_rescue_deleted gave no message when session_write_lock was held"

    # Once unlocked, the next round rescues it cleanly.
    new_id = store._rescue_deleted(paths, folder, ulid, messages.append)
    assert new_id is not None
    assert not folder.exists()
    assert (paths.outbox / new_id).is_dir()


def test_rescue_deleted_read_failure_put_back_respects_lock(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    done = paths.outbox / f".done-{ulid}"
    messages: list[str] = []
    held_stack = contextlib.ExitStack()
    orig_read_text = Path.read_text

    def failing_read_text(self: Path, *args, **kwargs):
        if self == done / "session.md":
            held_stack.enter_context(store.session_write_lock(paths, ulid, timeout=0))
            raise OSError("boom")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", failing_read_text)
    try:
        new_id = store._rescue_deleted(paths, folder, ulid, messages.append, timeout=0)
    finally:
        held_stack.close()

    assert new_id is None
    assert done.is_dir(), "read-failure _put_back renamed .done- while session_write_lock was held"
    assert not folder.exists()
    assert store._outbox_pending(paths, ulid)


def test_rescue_deleted_stage_failure_put_back_respects_lock(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    done = paths.outbox / f".done-{ulid}"
    messages: list[str] = []
    held_stack = contextlib.ExitStack()

    def failing_stage(*args, **kwargs):
        held_stack.enter_context(store.session_write_lock(paths, ulid, timeout=0))
        raise OSError("disk full")

    monkeypatch.setattr(store, "stage", failing_stage)
    try:
        new_id = store._rescue_deleted(paths, folder, ulid, messages.append, timeout=0)
    finally:
        held_stack.close()

    assert new_id is None
    assert done.is_dir(), "stage-failure _put_back renamed .done- while session_write_lock was held"
    assert not folder.exists()
    assert store._outbox_pending(paths, ulid)


def test_restore_done_shares_timeout_budget(monkeypatch):
    paths = _make_paths(monkeypatch)
    for _ in range(3):
        ulid = h.new_ulid()
        folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}')
        folder.rename(paths.outbox / f".done-{ulid}")

    now = [0.0]
    waited = [0.0]

    def fake_monotonic():
        return now[0]

    @contextlib.contextmanager
    def fake_lock(p, u, timeout=None):
        t = 0.0 if timeout is None else timeout
        now[0] += t
        waited[0] += t
        raise store.EditLockTimeout("busy")
        yield  # pragma: no cover

    monkeypatch.setattr(store.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(store, "session_write_lock", fake_lock)

    store.restore_done(paths, timeout=1.0)
    assert waited[0] <= 1.0, f"restore_done exceeded shared timeout budget: waited {waited[0]}s"


def test_restore_done_non_ulid_still_restored(monkeypatch):
    paths = _make_paths(monkeypatch)
    name = "not-a-ulid"
    done = paths.outbox / f".done-{name}"
    done.mkdir(parents=True)

    store.restore_done(paths)
    assert (paths.outbox / name).is_dir()
    assert not done.exists()


def test_restore_done_and_rescue_handle_store_error(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    messages: list[str] = []

    @contextlib.contextmanager
    def broken_lock(p, u, timeout=None):
        raise store.StoreError("寫入鎖失敗（errno 37）")
        yield  # pragma: no cover

    monkeypatch.setattr(store, "session_write_lock", broken_lock)

    assert store._rescue_deleted(paths, folder, ulid, messages.append, timeout=0) is None
    assert folder.is_dir()
    assert messages

    done = paths.outbox / f".done-{ulid}"
    folder.rename(done)
    store.restore_done(paths, timeout=0)
    assert done.is_dir()


def test_push_reports_left_when_stage_fails_and_lock_held(world, tmp_path, monkeypatch):
    a = _machine(tmp_path, "a", monkeypatch)
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "0")
    ulid = h.new_ulid()
    f1 = store.stage(a, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}')
    store.remember(a, f1)
    assert cache.push(a, [ulid], {}) == (1, 0)
    shutil.rmtree(world / "agora" / "sessions" / ulid)

    f2 = store.stage(a, _header(ulid, "v2"), "## user\nv2\n", b'{"v": 2}', update=True)
    store.remember(a, f2)
    done = a.outbox / f".done-{ulid}"
    held_stack = contextlib.ExitStack()

    def failing_stage(*args, **kwargs):
        held_stack.enter_context(store.session_write_lock(a, ulid, timeout=0))
        raise OSError("disk full")

    monkeypatch.setattr(store, "stage", failing_stage)
    try:
        result = cache.push(a, [ulid], {})
    finally:
        held_stack.close()

    assert result == (0, 1), f"push should report failure when entry stays in .done-, got {result}"
    assert done.is_dir()
    assert not f2.exists()
    assert ulid in store.waiting_ulids(a)


def test_push_passes_deadline_budget_to_restore_done_and_rescue(world, tmp_path, monkeypatch):
    a = _machine(tmp_path, "a", monkeypatch)
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "10")
    ulid = h.new_ulid()
    f1 = store.stage(a, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}')
    store.remember(a, f1)
    assert cache.push(a, [ulid], {}) == (1, 0)
    shutil.rmtree(world / "agora" / "sessions" / ulid)

    f2 = store.stage(a, _header(ulid, "v2"), "## user\nv2\n", b'{"v": 2}', update=True)
    store.remember(a, f2)

    seen_restore: list[float | None] = []
    seen_rescue: list[float | None] = []
    orig_restore = store.restore_done
    orig_rescue = store._rescue_deleted

    def spy_restore(*args, timeout=None, **kwargs):
        seen_restore.append(timeout)
        return orig_restore(*args, timeout=timeout, **kwargs)

    def spy_rescue(*args, timeout=None, **kwargs):
        seen_rescue.append(timeout)
        return orig_rescue(*args, timeout=timeout, **kwargs)

    monkeypatch.setattr(store, "restore_done", spy_restore)
    monkeypatch.setattr(store, "_rescue_deleted", spy_rescue)

    cache.push(a, [ulid], {}, deadline=dl.Deadline(2.0, clock=lambda: 0.0))

    assert len(seen_restore) == 1
    assert seen_restore[0] is not None and 0.0 < seen_restore[0] <= 2.0, seen_restore
    assert len(seen_rescue) == 1
    assert seen_rescue[0] is not None and 0.0 < seen_rescue[0] <= 2.0, seen_rescue
