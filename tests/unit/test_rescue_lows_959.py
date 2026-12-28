import _guard  # noqa: F401

# #959: low-priority follow-ups from #953 review:
# 1. `cli._claim_rescue_entry` must hold `session_write_lock` when renaming `outbox/<ulid>`.
# 2. `publish_results._flush_errors` must keep and record entries parked in `.done-<ulid>`.
# 3. `store._rescue_deleted` must share one deadline budget across claim and put-back (#1021: one lock).
# All tests avoid wall-clock sleeps/races (timeout=0 or injected clock + fake lock).

import contextlib
from pathlib import Path

from agora import cli, header as h, outbox_errors, publish_results, store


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
                "session_id": "ses_959",
                "created_at": "2026-10-01T00:00:00Z",
            },
        },
    }


def _make_paths(monkeypatch) -> store.Paths:
    monkeypatch.setenv("AGORA_EDIT_LOCK_TIMEOUT", "0")
    return store.Paths.from_env()


def test_claim_rescue_entry_respects_session_write_lock(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    done = paths.outbox / f".done-{ulid}"

    with store.session_write_lock(paths, ulid, timeout=0):
        with contextlib.ExitStack() as holding:
            status = cli._claim_rescue_entry(paths, ulid, holding)
        assert status == "locked", f"expected 'locked' when lock held and outbox/<ulid> still present, got {status!r}"
        assert folder.is_dir(), "_claim_rescue_entry moved outbox/<ulid> while lock was held"
        assert not done.exists(), "_claim_rescue_entry created .done-<ulid> while lock was held"

    # Once unlocked, claiming succeeds.
    with contextlib.ExitStack() as holding:
        assert cli._claim_rescue_entry(paths, ulid, holding) == "claimed"
    assert done.is_dir()
    assert not folder.exists()


def test_claim_rescue_entry_rechecks_folder_inside_lock(monkeypatch):
    # 低-1: if another process renames outbox/X -> .done-X while we wait for the lock,
    # the re-check inside `session_write_lock` must see it is gone and return "busy".
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    done = paths.outbox / f".done-{ulid}"
    renamed = []

    @contextlib.contextmanager
    def race_lock(p, u, timeout=None):
        folder.rename(done)
        yield

    orig_rename = Path.rename

    def tracked_rename(self: Path, target):
        renamed.append((self, target))
        return orig_rename(self, target)

    monkeypatch.setattr(store, "session_write_lock", race_lock)
    monkeypatch.setattr(Path, "rename", tracked_rename)

    with contextlib.ExitStack() as holding:
        status = cli._claim_rescue_entry(paths, ulid, holding)
    assert status == "busy", f"expected 'busy' after concurrent move, got {status!r}"
    assert len(renamed) == 1, f"expected only the racing move, not a second rename: {renamed}"
    assert done.is_dir()


def test_write_one_keeps_pending_and_outbox_when_claim_lock_busy(monkeypatch):
    # 中-1: when `_claim_rescue_entry` cannot acquire X's lock and `outbox/X` is still
    # present, `_write_one` must treat it as `_lock_busy`: keep pending, do not mint a
    # new session, and do not delete `outbox/X`.
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    target_id = f"agora:{ulid}"
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    done = paths.outbox / f".done-{ulid}"

    record = {
        "agora_id": target_id,
        "agent": "opencode",
        "agent_session_id": "ses_959",
        "title": "v1",
    }
    run = cli._Run(paths=paths, record=record)
    exported = cli.Exported(session_id="ses_959", raw=b'{"v": 2}', title="v1")

    monkeypatch.setattr(cli, "_write_target", lambda *a, **kw: (target_id, _header(ulid, "v1"), True))
    monkeypatch.setattr(cli, "_follow", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "_auto_header", lambda *a, **kw: _header(h.new_ulid(), "minted"))

    class DummyAgent:
        name = "opencode"

        def turns(self, raw):
            return []

    with store.session_write_lock(paths, ulid, timeout=0):
        saved, ret_target, _ = cli._write_one(paths, run, exported, DummyAgent(), check_drive=True)

    assert saved is None
    assert ret_target == target_id
    assert run.pending_kept is True
    assert folder.is_dir(), "outbox/X was deleted while X's lock was held"
    assert not done.exists()
    assert [p.name for p in paths.outbox.iterdir()] == [ulid], "unexpected new session minted"


def test_save_continue_finally_puts_back_under_lock(monkeypatch):
    # 中-2: `_save_continue`'s `finally` puts the entry back under the claim's own
    # lock (#1021): one acquisition, and nobody else can write X in between.
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    target_id = f"agora:{ulid}"
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    done = paths.outbox / f".done-{ulid}"

    record = {
        "agora_id": target_id,
        "agent": "opencode",
        "agent_session_id": "ses_959",
        "title": "v1",
    }
    run = cli._Run(paths=paths, record=record)
    exported = cli.Exported(session_id="ses_959", raw=b'{"v": 2}', title="v1")

    class DummyAgent:
        name = "opencode"

        def turns(self, raw):
            return []

    # Let `_claim_rescue_entry` succeed, then fail inside `_save_continue` so `finally`
    # tries to put `.done-X` back under lock; fake `session_write_lock` yields for claim
    # (call 1) and times out for put-back (call 2).
    monkeypatch.setattr(cli, "_find_rescue", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("stop")))
    lock_calls = [0]

    @contextlib.contextmanager
    def claim_ok_putback_busy(p, u, timeout=None):
        lock_calls[0] += 1
        if lock_calls[0] == 1:
            yield
        else:
            raise store.EditLockTimeout("busy")

    monkeypatch.setattr(store, "session_write_lock", claim_ok_putback_busy)

    try:
        cli._save_continue(paths, run, DummyAgent(), exported, target_id=target_id,
                           hdr=_header(ulid, "v1"), is_new=True)
    except RuntimeError as e:
        assert str(e) == "stop"
    else:
        raise AssertionError("expected RuntimeError('stop')")

    assert lock_calls[0] == 1, f"expected single claim lock covering put-back, got {lock_calls[0]}"
    assert folder.is_dir(), "outbox/X was not put back under the held claim lock"
    assert not done.exists()


def test_flush_errors_keeps_and_records_done_entries(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid_keep = h.new_ulid()
    ulid_new = h.new_ulid()
    for ulid in (ulid_keep, ulid_new):
        folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
        folder.rename(paths.outbox / f".done-{ulid}")

    paths.state.mkdir(parents=True, exist_ok=True)
    outbox_errors.write(paths.state, {ulid_keep: {"kind": "offline", "at": 100}})

    rec = publish_results.ResultRecorder(paths, background=False)
    rec._ids = [ulid_new]
    rec._failure = "deadline"
    rec._flush_errors()

    status, data = outbox_errors.read(paths.state)
    assert status == "ok"
    assert ulid_keep in data, f"existing .done- entry dropped from outbox-errors.json: {data}"
    assert data[ulid_keep]["kind"] == "offline"
    assert ulid_new in data, f"new .done- entry not recorded in outbox-errors.json: {data}"
    assert data[ulid_new]["kind"] == "deadline"


def test_rescue_deleted_puts_back_under_same_lock_within_budget(monkeypatch):
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    done = paths.outbox / f".done-{ulid}"
    messages: list[str] = []

    now = [0.0]
    waited: list[float] = []
    calls = [0]

    def fake_monotonic():
        return now[0]

    @contextlib.contextmanager
    def fake_lock(p, u, timeout=None):
        t = 0.0 if timeout is None else timeout
        calls[0] += 1
        waited.append(t)
        if calls[0] == 1:
            # Claim succeeds after spending 0.6s of the 1.0s budget.
            now[0] += 0.6
            yield
        else:
            # Put-back lock fails after spending whatever timeout it was given.
            now[0] += t
            raise store.EditLockTimeout("busy")

    orig_read_text = Path.read_text

    def failing_read_text(self: Path, *args, **kwargs):
        if self == done / "session.md":
            raise OSError("boom")
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(store.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(store, "session_write_lock", fake_lock)
    monkeypatch.setattr(Path, "read_text", failing_read_text)

    assert store._rescue_deleted(paths, folder, ulid, messages.append, timeout=1.0) is None
    assert calls[0] == 1
    assert now[0] <= 1.0, (
        f"_rescue_deleted exceeded shared 1.0s budget: elapsed={now[0]}s, timeouts={waited}"
    )
    assert folder.is_dir()
    assert not done.exists()


def test_rescue_deleted_claim_lock_uses_remaining_budget(monkeypatch):
    # 低-2a: claim lock in `_rescue_deleted` must use `end - time.monotonic()`, not raw `timeout`.
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    messages: list[str] = []

    ticks = iter([0.0, 0.4, 0.4])
    seen_timeouts: list[float] = []

    @contextlib.contextmanager
    def fake_lock(p, u, timeout=None):
        seen_timeouts.append(0.0 if timeout is None else timeout)
        raise store.EditLockTimeout("busy")
        yield  # pragma: no cover

    # Build index before mocking the clock so first-time creation doesn't consume fake ticks.
    store.Index(paths)
    monkeypatch.setattr(store.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(store, "session_write_lock", fake_lock)

    assert store._rescue_deleted(paths, folder, ulid, messages.append, timeout=1.0) is None
    assert len(seen_timeouts) == 1
    assert abs(seen_timeouts[0] - 0.6) < 1e-9, f"expected remaining budget 0.6, got {seen_timeouts}"
    assert folder.is_dir()


def test_rescue_deleted_stage_failure_puts_back_under_same_lock(monkeypatch):
    # 低-2b, #1021: a stage failure puts the entry back under the claim's own lock, without locking again.
    paths = _make_paths(monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, "v1"), "## user\nv1\n", b'{"v": 1}', update=True)
    done = paths.outbox / f".done-{ulid}"
    messages: list[str] = []

    now = [0.0]
    waited: list[float] = []
    calls = [0]

    @contextlib.contextmanager
    def fake_lock(p, u, timeout=None):
        t = 0.0 if timeout is None else timeout
        calls[0] += 1
        waited.append(t)
        if calls[0] == 1:
            now[0] += 0.6
            yield
        else:
            now[0] += t
            raise store.EditLockTimeout("busy")

    def failing_stage(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(store, "session_write_lock", fake_lock)
    monkeypatch.setattr(store, "stage", failing_stage)

    assert store._rescue_deleted(paths, folder, ulid, messages.append, timeout=1.0) is None
    assert calls[0] == 1
    assert folder.is_dir()
    assert not done.exists()
    assert now[0] <= 1.0
