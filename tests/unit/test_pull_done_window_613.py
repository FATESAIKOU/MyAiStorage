"""#613: `pull` must count a `.done-` (and a `.old-`) as "not on Drive yet".

A write-back that is between the uploader's rename to `.done-<ULID>` and its md5
confirmation is not in `outbox/<ULID>` any more, but it is still waiting
(`store.waiting_ulids`). `pull` used to look only at `outbox/<ULID>`, so it would
download the older Drive copy over the mirror and the index, or delete it with
`--not-exist-delete`.

Every test drives the fake rclone and a fake agent: nothing here reaches Drive,
nor the user's own agent sessions. The listing is wrapped so the uploader
"claims" the entry after `pull` has taken the list, which is the real window.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json
from pathlib import Path
import sys

import pytest

from agora import cache, store

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"

V1 = "## user\n雲端那一版\n"
V2 = "## user\n本機較新的那一版\n"


@pytest.fixture
def drive(tmp_path, monkeypatch):
    """A Drive that is a folder, and an rclone that is a python script."""
    root = tmp_path / "remote"
    root.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(root))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    return root


def sessions_on(drive: Path) -> Path:
    return drive / "agora" / "sessions"


def _header(ulid=None):
    return {"type": "Session", "title": "CSV 規劃", "tags": [], "refs": [], "case": None,
            "id": f"agora:{ulid or store.h.new_ulid()}",
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_source",
                                 "created_at": "2026-10-01T00:00:00Z"}}}


def _on_drive(paths, body=V1, raw=b'{"x": 1}') -> str:
    """One session staged and pushed, so it is really on the fake Drive."""
    hdr = _header()
    store.stage(paths, hdr, body, raw)
    store.upload_batch(store.Drive(paths), paths)
    return hdr["id"].split(":", 1)[1]


def _stage_v2(paths, ulid: str) -> str:
    """The newer version a write-back left in the mirror and index; returns its md5."""
    folder = store.stage(paths, _header(ulid), V2, b'{"x": 2}')
    store.remember(paths, folder)
    return store.md5_file(paths.mirror / ulid / "session.md")


def _claim_after_listing(monkeypatch, paths, ulid: str, shape: str = ".done-") -> None:
    """Take the real Drive list first, then rename the entry as the uploader does."""
    real = store._listing_with_md5

    def listing(drive_):
        listing_ = real(drive_)
        (paths.outbox / ulid).rename(paths.outbox / f"{shape}{ulid}")
        return listing_

    monkeypatch.setattr(store, "_listing_with_md5", listing)


def test_pull_does_not_overwrite_when_the_uploader_claims_the_entry_after_listing(
        drive, monkeypatch, capsys):
    """T-1 / R1 / C-1, C-5: v1 on Drive, v2 in `.done-`; the mirror and index stay v2."""
    paths = store.Paths.from_env()
    ulid = _on_drive(paths)
    assert cache.pull(paths, [ulid], {}) == (1, 0)          # v1 is in the mirror now
    capsys.readouterr()
    v2_md5 = _stage_v2(paths, ulid)
    index = store.Index(paths)
    assert index.md5(ulid) == v2_md5 and v2_md5 != store.md5_file(
        sessions_on(drive) / ulid / "session.md")

    _claim_after_listing(monkeypatch, paths, ulid)
    assert cache.pull(paths, [ulid], {}) == (1, 0)

    err = capsys.readouterr().err
    assert err.count(f"{ulid} 還沒上傳，不覆蓋本機這一份") == 1
    assert "已經是新的，略過" not in err
    assert "pull 1/1" in err
    assert store.md5_file(paths.mirror / ulid / "session.md") == v2_md5
    assert store.Index(paths).md5(ulid) == v2_md5
    assert (paths.outbox / f".done-{ulid}").is_dir()


def test_pull_does_not_overwrite_when_the_drive_copy_has_no_whole_raw(
        drive, monkeypatch, capsys):
    """T-2 / R2 / C-2: the old Drive version lost its segments; nothing is dropped."""
    paths = store.Paths.from_env()
    ulid = _on_drive(paths)
    assert cache.pull(paths, [ulid], {}) == (1, 0)
    capsys.readouterr()
    v2_md5 = _stage_v2(paths, ulid)

    old = sessions_on(drive) / ulid
    hdr, _ = store.h.split_document((old / "session.md").read_text())
    segments = {seg["file"] for seg in hdr["agora"]["raw"]["segments"]}
    assert segments
    for name in segments:                        # only session.md is left on Drive
        (old / name).unlink()

    _claim_after_listing(monkeypatch, paths, ulid)
    assert cache.pull(paths, [ulid], {}) == (1, 0)

    err = capsys.readouterr().err
    assert err.count(f"{ulid} 還沒上傳，不覆蓋本機這一份") == 1
    assert "雲端上的 raw 還沒齊" not in err
    assert store.md5_file(paths.mirror / ulid / "session.md") == v2_md5
    assert store.Index(paths).header(ulid) is not None
    assert store.Index(paths).md5(ulid) == v2_md5


def test_not_exist_delete_keeps_one_the_uploader_claimed_after_listing(
        drive, monkeypatch, capsys):
    """T-3 / R3 / C-3: a new session's first write-back sits in `.done-`."""
    paths = store.Paths.from_env()
    _on_drive(paths)                                   # so Drive has a sessions/ folder
    hdr = _header()
    ulid = hdr["id"].split(":", 1)[1]
    folder = store.stage(paths, hdr, V2, b'{"x": 2}')
    store.remember(paths, folder)
    v2_md5 = store.md5_file(paths.mirror / ulid / "session.md")

    gone = []
    monkeypatch.setattr(store, "really_gone", lambda *a, **k: gone.append(a) or True)
    _claim_after_listing(monkeypatch, paths, ulid)
    assert cache.pull(paths, [ulid], {}, not_exist_delete=True) == (1, 0)

    err = capsys.readouterr().err
    assert err.count(f"{ulid} 還沒上傳，不能刪") == 1
    assert not gone                                     # never asked Drive about this id
    assert store.md5_file(paths.mirror / ulid / "session.md") == v2_md5
    assert store.Index(paths).header(ulid) is not None
    assert (paths.outbox / f".done-{ulid}").is_dir()


def test_pull_counts_a_crashed_stage_old_entry_as_waiting(drive, monkeypatch, capsys):
    """T-4 / C-4: `.old-<ULID>` with no entry beside it is put back and pull stays off."""
    paths = store.Paths.from_env()
    ulid = _on_drive(paths)
    assert cache.pull(paths, [ulid], {}) == (1, 0)
    capsys.readouterr()
    v2_md5 = _stage_v2(paths, ulid)

    _claim_after_listing(monkeypatch, paths, ulid, shape=".old-")
    assert cache.pull(paths, [ulid], {}) == (1, 0)

    err = capsys.readouterr().err
    assert err.count(f"{ulid} 還沒上傳，不覆蓋本機這一份") == 1
    assert store.md5_file(paths.mirror / ulid / "session.md") == v2_md5
    assert (paths.outbox / ulid).is_dir()               # put back by waiting_ulids
    assert not (paths.outbox / f".old-{ulid}").exists()
