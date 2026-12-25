import _guard  # noqa: F401

# #959: low-priority follow-ups from #953 review:
# 1. `cli._claim_rescue_entry` must hold `session_write_lock` when renaming `outbox/<ulid>`.
# 2. `publish_results._flush_errors` must keep and record entries parked in `.done-<ulid>`.
# 3. `store._rescue_deleted` must share one deadline budget across claim and `_put_back_locked`.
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
        status = cli._claim_rescue_entry(paths, ulid)
        assert status == "busy", f"expected 'busy' when lock held, got {status!r}"
        assert folder.is_dir(), "_claim_rescue_entry moved outbox/<ulid> while lock was held"
        assert not done.exists(), "_claim_rescue_entry created .done-<ulid> while lock was held"

    # Once unlocked, claiming succeeds.
    assert cli._claim_rescue_entry(paths, ulid) == "claimed"
    assert done.is_dir()
    assert not folder.exists()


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


def test_rescue_deleted_shares_timeout_budget_across_claim_and_put_back(monkeypatch):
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
    assert calls[0] == 2
    assert now[0] <= 1.0, (
        f"_rescue_deleted exceeded shared 1.0s budget: elapsed={now[0]}s, timeouts={waited}"
    )
    assert done.is_dir()
