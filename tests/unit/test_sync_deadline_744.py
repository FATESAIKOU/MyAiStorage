"""#744 PR-B: `store.sync(deadline=…)` (C-5, C-6) against the fake rclone."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from agora import deadline as dl, store
from test_segment_write import _stage, data_of, env  # noqa: F401


def _calls(env: Path) -> list[list[str]]:
    log = env.parent / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _ncalls(env: Path, word: str) -> int:
    return sum(1 for c in _calls(env) if word in c)


def _tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.md5(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()} if root.exists() else {}


@pytest.fixture
def remote_with(env, monkeypatch, tmp_path):
    """`make(n)`: n sessions uploaded to the fake Drive by "another machine"; this machine
    starts empty (fresh cache, state and mirror) with the same remote and rclone config."""
    def make(n: int) -> list[str]:
        other = tmp_path / "other"
        with monkeypatch.context() as m:
            m.setenv("AGORA_CACHE_DIR", str(other / "cache"))
            m.setenv("AGORA_STATE_DIR", str(other / "state"))
            paths = store.Paths.from_env()
            ulids = [_stage(paths, data_of(1, tag=i), title=f"s{i}")[0] for i in range(n)]
            store.upload_batch(store.Drive(paths), paths)
        (env.parent / "calls.log").unlink(missing_ok=True)     # the setup's calls are not the test's
        return sorted(ulids)
    return make


def _sync(deadline, said=None, **kw):
    paths = store.Paths.from_env()
    return store.sync(paths, kick=False, deadline=deadline,
                      warn=(said.append if said is not None else (lambda m: None)), **kw)


def _mirror(ulid):
    return store.Paths.from_env().mirror / ulid / "session.md"


def _last_sync():
    return store.Paths.from_env().state / "last-sync"


def _snapshot_state():
    paths = store.Paths.from_env()
    return {"outbox": _tree(paths.outbox), "state": {k: v for k, v in _tree(paths.state).items()
                                                      if k != "last-sync"}}


# ---- C-5 ---------------------------------------------------------------------------------

def test_c5_listing_timeout_raises_not_offline(remote_with, env, monkeypatch):
    remote_with(2)
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "300")
    said: list[str] = []
    before = _snapshot_state()
    t0 = time.monotonic()
    with pytest.raises(store.DeadlineExceeded):
        _sync(dl.Deadline(1.0), said)
    assert time.monotonic() - t0 < 7
    assert not any(store.OFFLINE_NOTE in m or "讀不到" in m for m in said), said
    assert not _last_sync().exists()
    assert _snapshot_state() == before
    assert not any("copy" in c or "copyto" in c for c in _calls(env))


def test_c5_batch_timeout_raises_without_per_file_fallback(remote_with, env, monkeypatch):
    remote_with(3)
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "--files-from")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "300")
    said: list[str] = []
    with pytest.raises(store.DeadlineExceeded):
        _sync(dl.Deadline(1.5), said)
    assert not any("批次下載失敗" in m or "讀不到" in m for m in said), said
    assert _ncalls(env, "copyto") == 0                 # no per-file fallback
    assert not _last_sync().exists()


def test_c5_single_download_timeout_raises_not_skipped(remote_with, env, monkeypatch):
    remote_with(1)
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "copyto")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "300")
    said: list[str] = []
    with pytest.raises(store.DeadlineExceeded):
        _sync(dl.Deadline(1.5), said)
    assert not any("讀不到，先跳過" in m for m in said), said
    assert not _last_sync().exists()


def test_c5_calls_stop_once_the_budget_is_gone(remote_with, env):
    remote_with(2)
    clock = [0.0]
    d = dl.Deadline(10, clock=lambda: clock[0])
    paths = store.Paths.from_env()
    drive = store.Drive(paths, deadline=d)
    drive.settings = {"folders": {"agora": "agora"}}
    clock[0] = 10
    n = len(_calls(env))
    with pytest.raises(store.DeadlineExceeded):
        store.sync(paths, drive=drive, kick=False)
    assert len(_calls(env)) == n


def test_c5_directed_look_and_really_gone_let_it_through(remote_with, env):
    (ulid,) = remote_with(1)
    clock = [0.0]
    d = dl.Deadline(5, clock=lambda: clock[0])
    drive = store.Drive(store.Paths.from_env(), deadline=d)
    drive.settings = {"folders": {"agora": "agora"}}
    clock[0] = 5
    with pytest.raises(store.DeadlineExceeded):
        store._directed_look(drive, ulid)
    with pytest.raises(store.DeadlineExceeded):
        store.really_gone(drive, ulid, lambda _m: None)


def test_c5_no_deadline_is_old_behaviour(remote_with, env):
    ulids = remote_with(2)
    _sync(None)
    assert all(_mirror(u).exists() for u in ulids) and _last_sync().exists()


def test_c5_confirm_missing_look_timeout_is_a_failed_look_not_gone(remote_with, env, monkeypatch):
    ulids = remote_with(2)
    _sync(None)                                         # everything local now
    index = store.Index(store.Paths.from_env())
    ghost = "01GXX" + "0" * 21
    from test_sync_missing_looks import plant
    plant(store.Paths.from_env(), 1)
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", f"sessions/{ghost}")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "300")
    said: list[str] = []
    _sync(dl.Deadline(2.0), said)                       # listing is quick; the one look runs out
    assert store.Index(store.Paths.from_env()).missing_in_cloud() == []     # unknown is not deleted
    assert any("期限用完" in m for m in said)


# ---- C-6 ---------------------------------------------------------------------------------

def test_c6_per_file_path_keeps_finished_and_nothing_else(remote_with, env, monkeypatch):
    ulids = remote_with(3)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--files-from")          # the batch fails: one by one
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "copyto")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_AFTER", "1")                 # K = 2: the second download hangs
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "300")
    paths = store.Paths.from_env()
    with pytest.raises(store.DeadlineExceeded):
        _sync(dl.Deadline(2.0))
    assert _mirror(ulids[0]).exists() and not _mirror(ulids[1]).exists() and not _mirror(ulids[2]).exists()
    index = store.Index(paths)
    assert index.header(f"{ulids[0]}") is not None and index.header(ulids[1]) is None \
        and index.header(ulids[2]) is None
    assert not _last_sync().exists()


def test_c6_per_file_half_written_file_never_reaches_the_mirror(remote_with, env, monkeypatch):
    ulids = remote_with(2)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--files-from")
    monkeypatch.setenv("FAKE_RCLONE_PARTIAL_HANG", "copyto")
    paths = store.Paths.from_env()
    with pytest.raises(store.DeadlineExceeded):
        _sync(dl.Deadline(1.5))
    assert not any(_mirror(u).exists() for u in ulids)
    assert [p for p in paths.mirror.rglob("session.md")] == []
    assert store.Index(paths).header(ulids[0]) is None
    # only a same-directory temporary file could ever be left behind, and none is
    assert [p.name for p in paths.mirror.rglob("*.part-*")] == []


def test_c6_small_batch_hang_leaves_no_half_file(remote_with, env, monkeypatch):
    ulids = remote_with(3)
    monkeypatch.setenv("FAKE_RCLONE_PARTIAL_HANG", "--files-from")
    paths = store.Paths.from_env()
    before = _snapshot_state()
    with pytest.raises(store.DeadlineExceeded):
        _sync(dl.Deadline(1.5))
    assert list(paths.mirror.rglob("session.md")) == []
    assert not list(paths.cache.glob(".incoming-*"))
    assert store.Index(paths).known() == {}
    assert _snapshot_state() == before and not _last_sync().exists()


@pytest.mark.parametrize("names_only", [False, True], ids=["list-style", "files-from"])
def test_c6_bulk_publishes_only_verified_files_and_indexes_them(remote_with, env, monkeypatch, tmp_path, names_only):
    """Both bulk downloads (#835): the list-style copy (BULK_FILES_FROM_MAX=0) and the names-only
    copy the default takes for this many sessions. Each one is hung halfway; the deadline stops it."""
    n = store.BULK_DOWNLOAD_MIN + 2
    ulids = remote_with(n)
    paths = store.Paths.from_env()
    # the last session's file is already in the mirror (its index row is not): it comes after the
    # sessions the bulk copy never reached, and must still be indexed on the way out
    store.Index(paths)                                   # the (empty) index exists first: a new one would be rebuilt from the mirror
    seeded = _mirror(ulids[-1])
    seeded.parent.mkdir(parents=True, exist_ok=True)
    seeded.write_bytes((env / "agora" / "sessions" / ulids[-1] / "session.md").read_bytes())
    if names_only:
        monkeypatch.setenv("FAKE_RCLONE_FILES_FROM_PARTIAL", "4")
        monkeypatch.setenv("FAKE_RCLONE_FILES_FROM_PARTIAL_HANG", "1")
    else:
        monkeypatch.setattr(store, "BULK_FILES_FROM_MAX", 0)
        monkeypatch.setenv("FAKE_RCLONE_BULK_PARTIAL", "4")
        monkeypatch.setenv("FAKE_RCLONE_BULK_PARTIAL_HANG", "1")
    pid_file = tmp_path / "rclone.pid"
    monkeypatch.setenv("FAKE_RCLONE_DELAY_PID", str(pid_file))
    before = _snapshot_state()
    with pytest.raises(store.DeadlineExceeded):
        _sync(dl.Deadline(2.0))
    with pytest.raises(ProcessLookupError):              # the hung rclone was stopped by the deadline, not left running
        os.kill(int(pid_file.read_text()), 0)
    landed = [u for u in ulids if _mirror(u).exists()]
    assert ulids[-1] in landed and 2 <= len(landed) <= 5
    drive_md5 = {u: hashlib.md5((env / "agora" / "sessions" / u / "session.md").read_bytes()).hexdigest()
                 for u in landed}
    for u in landed:
        assert hashlib.md5(_mirror(u).read_bytes()).hexdigest() == drive_md5[u]
    index = store.Index(paths)
    assert {u for u in ulids if index.header(u) is not None} == set(landed)     # mirror and index agree
    assert not any(p.name != "session.md" for p in paths.mirror.rglob("*") if p.is_file())
    assert _snapshot_state() == before and not _last_sync().exists()


def test_c6_markers_and_unfinished_do_not_move(remote_with, env, monkeypatch):
    remote_with(2)
    _sync(None)
    paths = store.Paths.from_env()
    from test_sync_missing_looks import plant
    plant(paths, 1)
    _last_sync().unlink()
    before_missing = store.Index(paths).missing_in_cloud()
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "300")
    with pytest.raises(store.DeadlineExceeded):
        _sync(dl.Deadline(1.0))
    assert store.Index(paths).missing_in_cloud() == before_missing == []
    assert not _last_sync().exists()


def test_c7_offline_fallback_is_marked_on_the_index(remote_with, env, monkeypatch):
    remote_with(1)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "dial tcp: lookup x: no such host")
    index = _sync(dl.Deadline(30))
    assert isinstance(index.offline_error, store.StoreError)
    assert store.classify(index.offline_error) == "offline"


def test_c7_ok_sync_has_no_offline_error(remote_with, env):
    remote_with(1)
    assert _sync(dl.Deadline(30)).offline_error is None
