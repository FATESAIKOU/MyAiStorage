"""#695 J-695-24: a session that is not managed (no lease.json on Drive, no lease-seen mark
here) publishes exactly as on main. The lease gate and the base check never apply to it.

Each test here is a case that the managed rules would refuse; for an unmanaged session it must
still go through the existing path, with the same result as main. Nothing reaches real Drive.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import shutil
import sys
from pathlib import Path

import pytest

from agora import cache, header as h, publish, store

FAKE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"


@pytest.fixture
def world(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")
    monkeypatch.delenv("FAKE_RCLONE_FAIL", raising=False)
    return remote


def machine(tmp_path, name, monkeypatch, identity="impl-owner-w1-1") -> store.Paths:
    root = tmp_path / name
    for sub in ("config", "cache", "state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGORA_CONFIG", str(root / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(root / "state"))
    monkeypatch.setenv("ANGAREION_IDENTITY", identity)
    return store.Paths.from_env()


def _header(ulid: str, title: str) -> dict:
    return {"type": "Session", "title": title, "tags": [], "id": f"agora:{ulid}", "refs": [],
            "case": None,
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_x",
                                 "created_at": "2026-10-01T00:00:00Z"}}}


def _new(paths, title="第一版") -> str:
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 1}')
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _edit(paths, ulid, title) -> Path:
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"v": 2}',
                         update=True, kind="continue")
    store.remember(paths, folder)
    return folder


def _remote(remote: Path, ulid: str) -> str:
    return (remote / "agora" / "sessions" / ulid / "session.md").read_text(encoding="utf-8")


def test_an_edited_mirror_pushes_and_writes_back_as_on_main(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    (a.mirror / ulid / "session.md").write_text(
        (a.mirror / ulid / "session.md").read_text(encoding="utf-8") + "\n本機改的\n", encoding="utf-8")
    assert cache.push(a, [ulid], {}) == (1, 0)
    assert "本機改的" in _remote(world, ulid)


def test_an_old_format_marker_on_an_unmanaged_session_publishes(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    folder = _edit(a, ulid, "舊格式標記")
    (folder / store.UPDATE_MARK).write_text("continue", encoding="utf-8")   # base unknown
    publish.REFUSED.clear()
    left = store.upload_batch(store.Drive(a), a)
    assert left == [] and publish.REFUSED == {}
    assert "舊格式標記" in _remote(world, ulid)


def test_a_stale_base_on_an_unmanaged_session_is_refused(world, tmp_path, monkeypatch):
    """Revised J-695-24 (#880): an unmanaged update with a stale base is refused (exit 7)."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    b = machine(tmp_path, "b", monkeypatch)
    cache.pull(b, [ulid], {})
    _edit(b, ulid, "B 先")
    assert store.upload_batch(store.Drive(b), b) == []
    a = machine(tmp_path, "a", monkeypatch)
    _edit(a, ulid, "A 後")
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(a), a) == [ulid]
    assert publish.REFUSED == {ulid: "stale-base"}
    assert "B 先" in _remote(world, ulid) and "A 後" not in _remote(world, ulid)


def test_an_update_over_a_session_never_pulled_publishes_as_on_main(world, tmp_path, monkeypatch):
    """A machine with no mirror of the session: base unknown, unmanaged, so it publishes."""
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    b = machine(tmp_path, "b", monkeypatch)
    folder = store.stage(b, _header(ulid, "B 沒拉過"), "## user\nB\n", b'{"v": 2}', update=True, kind="continue")
    store.remember(b, folder)
    assert store.update_base(folder) is None
    publish.REFUSED.clear()
    assert store.upload_batch(store.Drive(b), b) == []
    assert publish.REFUSED == {} and "B 沒拉過" in _remote(world, ulid)


def test_the_pushed_mirror_of_an_unmanaged_session_has_no_refusal_codes(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new(a)
    cache.pull(a, [ulid], {})
    (a.mirror / ulid / "session.md").write_text(
        (a.mirror / ulid / "session.md").read_text(encoding="utf-8") + "\n改\n", encoding="utf-8")
    publish.REFUSED.clear()
    assert cache.push(a, [ulid], {}) == (1, 0)
    assert ulid not in publish.REFUSED
