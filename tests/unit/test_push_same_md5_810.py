import _guard

# #810 PR-4／C-8 of `docs/design-notes/787-push-outbox-directed-list.md`: a mirrored push
# whose session.md is already on Drive with the same md5 sends no session.md bytes at all.
#
# The old behaviour was a `copy --files-from` of the whole session.md (39.5 MB in the measured
# case) on the "confirm it is on Drive" push. What has to stay: the lease gate
# (`publish.refuse_mirror`) is still asked, the directed confirmation after it is still made,
# a lost segment still goes back, and a *changed* session.md still goes up. Only the fake
# rclone is used, and every machine is its own temp directory.

import json
import sys
from pathlib import Path

import pytest

from agora import cache, header as h, store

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
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)
    return remote


def _machine(tmp_path: Path, name: str, monkeypatch) -> store.Paths:
    root = tmp_path / name
    for sub in ("config", "cache", "state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGORA_CONFIG", str(root / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(root / "state"))
    monkeypatch.setenv("ANGAREION_IDENTITY", "impl-owner-w1-1")
    return store.Paths.from_env()


def _header(ulid: str, title: str) -> dict:
    return {
        "type": "Session", "title": title, "tags": [], "id": f"agora:{ulid}", "refs": [],
        "case": None,
        "agora": {
            "header": 2, "created_at": "2026-10-02T00:00:00Z",
            "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
            "source": {"agent": "opencode", "session_id": "ses_x",
                       "created_at": "2026-10-01T00:00:00Z"},
        },
    }


def _new_mirrored(paths: store.Paths, title: str, raw: bytes | None = b'{"x": 1}') -> str:
    """A session on Drive and in the mirror: no outbox entry left behind (C-8's input)."""
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", raw)
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "calls.log"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _count_whole(calls: list[list[str]]) -> int:
    return sum(1 for c in calls if "lsjson" in c and "-R" in c)


def _count_list_one(calls: list[list[str]], ulid: str) -> int:
    return sum(1 for c in calls if "lsjson" in c and f"gdrive:sessions/{ulid}" in c)


def _sent(tmp_path: Path, mark: tuple[int, int], ulid: str) -> list[str]:
    """Names this session was sent under since `mark`, from both places a push writes.

    `copy --files-from` rows land in copies.log (with their sizes); `copyto` - what a
    raw-less session's session.md goes by - is only in calls.log. Both count as "sent
    bytes", so a C-8 assertion has to look at both.
    """
    calls_mark, rows_mark = mark
    names = []
    log = tmp_path / "copies.log"
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines()[rows_mark:]:
            for f in json.loads(line)["files"]:
                if f["name"].startswith(f"{ulid}/"):
                    names.append(f["name"].split("/", 1)[1])
    for c in _calls(tmp_path)[calls_mark:]:
        if "copyto" in c and c[-1].startswith(f"gdrive:sessions/{ulid}/"):
            names.append(c[-1].rsplit("/", 1)[1])
    return sorted(names)


def _mark(tmp_path: Path) -> tuple[int, int]:
    """Where the push under test starts: (calls.log rows, copies.log rows) so far."""
    log = tmp_path / "copies.log"
    rows = len(log.read_text(encoding="utf-8").splitlines()) if log.exists() else 0
    return len(_calls(tmp_path)), rows


def _drive_file(world: Path, ulid: str, name: str = "session.md") -> Path:
    return world / "agora" / "sessions" / ulid / name


# ---------------------------------------------------------------------------
# C-8: Drive 上 md5 已相同 ⇒ 不重傳 session.md
# ---------------------------------------------------------------------------

def test_c8_same_md5_sends_no_bytes(world, tmp_path, monkeypatch):
    """C-8: mirror 一筆、Drive 的 session.md md5 與本機相同 ⇒ 零 copy、(1, 0)、結尾仍有定向確認。"""
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_mirrored(a, "same")
    cloud = _drive_file(world, ulid)
    before = cloud.read_bytes()
    mark = _mark(tmp_path)

    assert cache.push(a, [ulid], {}) == (1, 0)

    assert _sent(tmp_path, mark, ulid) == [], "同一份 session.md 不該再送；沒有任何 copy／copyto"
    assert cloud.read_bytes() == before, "雲端仍是剛好那一版"
    made = _calls(tmp_path)[mark[0]:]
    assert _count_whole(made) == 0, made
    # 略過判斷自己的一次定向 look，再加上 C-8 說「結尾仍做一次」的那一次確認
    assert _count_list_one(made, ulid) == 2, made


def test_c8_changed_md5_still_sends(world, tmp_path, monkeypatch):
    """C-8: md5 不同 ⇒ 仍 copy 一次並確認（不因為 C-8 而少送真的變了的版本）。"""
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_mirrored(a, "changed")
    local = a.mirror / ulid / "session.md"
    local.write_text(local.read_text(encoding="utf-8") + "\n本機改的\n", encoding="utf-8")
    mark = _mark(tmp_path)

    assert cache.push(a, [ulid], {}) == (1, 0)

    assert _sent(tmp_path, mark, ulid) == ["session.md"]
    assert "本機改的" in _drive_file(world, ulid).read_text(encoding="utf-8")
    made = _calls(tmp_path)[mark[0]:]
    assert _count_whole(made) == 0, made
    assert _count_list_one(made, ulid) == 2, made      # look 一次＋確認一次


def test_c8_no_raw_session_same_md5_sends_no_bytes(world, tmp_path, monkeypatch):
    """C-8 也管沒有 raw 的 session（`_push_session_md_only`）：相同不送、改了才送一次。"""
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_mirrored(a, "merge", raw=None)
    cloud = _drive_file(world, ulid)
    before = cloud.read_bytes()
    mark = _mark(tmp_path)

    assert cache.push(a, [ulid], {}) == (1, 0)
    assert _sent(tmp_path, mark, ulid) == [], "沒有 raw 的 session 也一樣：相同 md5 不送"
    assert cloud.read_bytes() == before

    local = a.mirror / ulid / "session.md"
    local.write_text(local.read_text(encoding="utf-8") + "\n本機改的\n", encoding="utf-8")
    mark = _mark(tmp_path)
    assert cache.push(a, [ulid], {}) == (1, 0)
    assert _sent(tmp_path, mark, ulid) == ["session.md"]
    assert "本機改的" in cloud.read_text(encoding="utf-8")


def test_c8_lost_segment_still_goes_and_session_md_is_not_resent(world, tmp_path, monkeypatch):
    """C-8 只砍 session.md 的重送：段（`seg-*`）的去重行為不變，Drive 缺的段照樣補。"""
    monkeypatch.setenv("AGORA_RAW_CHUNK", "4096")
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_mirrored(a, "segments", raw=b"a" * 4096 + b"b" * 100)
    segments = sorted(p.name for p in _drive_file(world, ulid).parent.iterdir() if p.name.endswith(".part"))
    assert len(segments) == 2, segments
    lost = segments[0]
    _drive_file(world, ulid, lost).unlink()
    mark = _mark(tmp_path)

    assert cache.push(a, [ulid], {}) == (1, 0)

    assert _sent(tmp_path, mark, ulid) == [lost], "缺的段要回去，沒有變的 session.md 不送"
    assert _drive_file(world, ulid, lost).is_file(), "Drive 上的段補回來了"
    made = _calls(tmp_path)[mark[0]:]
    assert _count_whole(made) == 0, made
    assert _count_list_one(made, ulid) == 2, made
