"""#695 J-695-35: an unmanaged session with no raw (a merge) pushes the same rclone calls as main.

Only `cache` and `store` are used here, nothing from #695, so the same file runs against main's
source to pin the expected argv (the list below was recorded that way). The calls are read from
the fake rclone's log; the per-machine `--config` path is normalised to `<CONF>`, the rest is as
rclone was called. Nothing reaches real Drive.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
import sys
from pathlib import Path

import pytest

from agora import cache, header as h, store

FAKE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"

_BASE = ["--config", "<CONF>", "--ask-password=false", "--drive-root-folder-id", "agora"]

#: What main calls for one edited mirror push of an unmanaged, raw-less session, in order (`<T>` is
#: the test's temp dir, `<ULID>` the session): two whole listings, the session.md copy, then the
#: one directed look after it. Recorded by running this file against main's source (J-695-35).
MAIN_MD_ONLY_PUSH: list[list[str]] = [
    _BASE + ["lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash"],
    _BASE + ["lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash"],
    _BASE + ["copyto", "<T>/a/cache/sessions/<ULID>/session.md", "gdrive:sessions/<ULID>/session.md"],
    _BASE + ["lsjson", "gdrive:sessions/<ULID>", "--hash", "--files-only"],
]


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


def _new_without_raw(paths, title) -> str:
    """A merge: a session with no raw, sent once (its first version on Drive)."""
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", None)
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _calls(tmp_path: Path, ulid: str) -> list[list[str]]:
    """Every rclone call so far, with the temp dir, the per-machine config and the ID normalised."""
    log = tmp_path / "calls.log"
    if not log.exists():
        return []
    out = []
    for line in log.read_text(encoding="utf-8").splitlines():
        args = json.loads(line)
        if "--config" in args:
            args[args.index("--config") + 1] = "<CONF>"
        out.append([a.replace(str(tmp_path), "<T>").replace(ulid, "<ULID>") for a in args])
    return out


def test_an_unmanaged_mirror_push_without_raw_makes_main_s_rclone_calls(world, tmp_path, monkeypatch):
    a = machine(tmp_path, "a", monkeypatch)
    ulid = _new_without_raw(a, "無 raw")
    cache.pull(a, [ulid], {})
    (a.mirror / ulid / "session.md").write_text(
        (a.mirror / ulid / "session.md").read_text(encoding="utf-8") + "\n本機改的\n", encoding="utf-8")
    before = len(_calls(tmp_path, ulid))
    assert cache.push(a, [ulid], {}) == (1, 0)
    made = _calls(tmp_path, ulid)[before:]
    assert "本機改的" in (world / "agora" / "sessions" / ulid / "session.md").read_text(encoding="utf-8")
    assert made == MAIN_MD_ONLY_PUSH, json.dumps(made, ensure_ascii=False, indent=1)
