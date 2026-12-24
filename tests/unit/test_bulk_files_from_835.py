"""#835 M-1: a bulk download fetches only what this round needs (C-1～C-4, boundaries).

At BULK_DOWNLOAD_MIN and up, with at most BULK_FILES_FROM_MAX sessions still needed, the
shadow gets one `copy --files-from <need>` (not the whole remote tree). Above it, the
list-style copy is unchanged. The shadow lags behind the mirror after small rounds, so
the old whole-tree copy re-fetched every stale folder; these tests count what was sent.

Nothing here reaches Drive: the fake rclone over a temporary folder, as in test_bulk_download.py.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: refuse to run outside an isolated pytest)

import json
from pathlib import Path
import sys

import pytest

from agora import header as h
from agora import store

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"


@pytest.fixture
def drive(tmp_path, monkeypatch):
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


def calls(drive: Path) -> list[list[str]]:
    log = drive.parent / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def copies(drive: Path) -> list[dict]:
    """Every `copy --files-from` row of copies.log: {"src", "files": [{"name", ...}]}."""
    log = drive.parent / "copies.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def names_sent(drive: Path, mark: int = 0) -> list[str]:
    return [f["name"] for row in copies(drive)[mark:] for f in row["files"]]


def copy_calls(drive: Path, mark: int = 0) -> list[list[str]]:
    """The `copy` commands after `mark`, from the global flags on (`--config` and the like cut off)."""
    return [c[c.index("copy"):] for c in calls(drive)[mark:] if "copy" in c and "copyto" not in c]


def _header(title="CSV 規劃"):
    ulid = h.new_ulid()
    return {"type": "Session", "title": title, "tags": [], "refs": [], "case": None,
            "id": f"agora:{ulid}",
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_source",
                                 "created_at": "2026-10-01T00:00:00Z"}}}


def session_on_drive(paths, title="CSV 規劃") -> str:
    hdr = _header(title)
    store.stage(paths, hdr, "## user\n把 CSV 轉成 Markdown 表格\n", b'{"x": 1}')
    store.upload_batch(store.Drive(paths), paths)
    return hdr["id"].split(":", 1)[1]


def change_on_drive(drive: Path, ulid: str) -> None:
    """Edit one session.md on the fake Drive: same header, new bytes, new md5."""
    path = sessions_on(drive) / ulid / "session.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n又改了一次。\n", encoding="utf-8")


def mirror_file(paths, ulid: str) -> Path:
    return paths.mirror / ulid / "session.md"


def staged(paths, ulid: str) -> Path:
    return paths.staging / ulid / "session.md"


def listed_md5s(paths, ulids) -> dict[str, str]:
    remote = store.Drive(paths).list_sessions()
    return {u: remote[u]["session.md"] for u in ulids}


# --- C-1: a small round leaves the shadow behind; the next round sends only what it needs


def test_C1_a_round_of_10_after_small_rounds_downloads_only_the_10(drive, monkeypatch):
    """C-1 (red first): 20 sessions cold-fetched into the shadow; 9 changed in a small round
    (the shadow is not updated); then 10 more change. The 10-round must send exactly those 10,
    not the 9 stale shadow folders as well (one-pager §1: 110 for need=10)."""
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths) for _ in range(20)]
    monkeypatch.setattr(store, "BULK_DOWNLOAD_MIN", 10)
    store.sync(paths, kick=False)                 # cold: the shadow holds all 20

    for u in ulids[:9]:
        change_on_drive(drive, u)
    store.sync(paths, kick=False)                 # need=9: small round, the shadow stays stale

    for u in ulids[9:19]:
        change_on_drive(drive, u)
    mark = len(copies(drive))
    store.sync(paths, kick=False)                 # need=10

    assert sorted(names_sent(drive, mark)) == sorted(f"{u}/session.md" for u in ulids[9:19])
    assert all(mirror_file(paths, u).read_text(encoding="utf-8").endswith("又改了一次。\n")
               for u in ulids[9:19])


# --- boundaries: 9／10 and 2000／2001 take the paths they should


def test_B_nine_takes_the_small_round_and_ten_takes_the_shadow_round(drive, monkeypatch):
    """(b) 9 changed -> the incoming-dir run (no --checksum); 10 changed -> the shadow run
    with --files-from and --checksum. Both name only the changed sessions."""
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths) for _ in range(10)]
    monkeypatch.setattr(store, "BULK_DOWNLOAD_MIN", 10)
    store.sync(paths, kick=False)

    for u in ulids[:9]:
        change_on_drive(drive, u)
    mark, sent = len(calls(drive)), len(copies(drive))
    store.sync(paths, kick=False)
    nine = [c for c in copy_calls(drive, mark) if "--files-from" in c]
    assert len(nine) == 1 and "--checksum" not in nine[0]
    assert nine[0][nine[0].index("copy") + 2] != str(paths.staging)
    assert sorted(names_sent(drive, sent)) == sorted(f"{u}/session.md" for u in ulids[:9])

    for u in ulids:                               # all ten change again: need=10
        change_on_drive(drive, u)
    mark, sent = len(calls(drive)), len(copies(drive))
    store.sync(paths, kick=False)
    ten = [c for c in copy_calls(drive, mark) if "--files-from" in c]
    assert len(ten) == 1 and "--checksum" in ten[0]
    assert ten[0][ten[0].index("copy") + 2] == str(paths.staging)
    assert not [c for c in copy_calls(drive, mark) if "--include" in c]
    assert sorted(names_sent(drive, sent)) == sorted(f"{u}/session.md" for u in ulids)


def test_B_2000_goes_by_files_from_and_2001_by_the_whole_tree(drive, monkeypatch):
    """(b) at BULK_FILES_FROM_MAX (2000) the names go through --files-from into the shadow;
    one more (2001) is the list-style copy of the whole tree, as before (C-3)."""
    paths = store.Paths.from_env()
    sessions_on(drive).mkdir(parents=True)
    paths.staging.mkdir(parents=True, exist_ok=True)

    at_max = [h.new_ulid() for _ in range(store.BULK_FILES_FROM_MAX)]
    mark = len(calls(drive))
    with pytest.raises(store.StoreError):         # the names are not on Drive: rclone fails
        store.Drive(paths).download_many(at_max, paths.mirror, {u: "0" * 32 for u in at_max})
    rows = copy_calls(drive, mark)
    assert len(rows) == 1 and "--files-from" in rows[0] and "--include" not in rows[0]
    assert len(copies(drive)[-1]["files"]) == store.BULK_FILES_FROM_MAX

    over = at_max + [h.new_ulid()]
    mark = len(calls(drive))
    store.Drive(paths).download_many(over, paths.mirror, {u: "0" * 32 for u in over})
    rows = copy_calls(drive, mark)
    assert len(rows) == 1 and "--include" in rows[0] and "--files-from" not in rows[0]


# --- C-2: a run that stops halfway keeps what is whole; the next run sends only the rest


def test_C2_a_stopped_run_publishes_what_is_whole_and_the_next_sends_the_rest(drive, monkeypatch):
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths) for _ in range(12)]
    md5s = listed_md5s(paths, ulids)
    monkeypatch.setenv("FAKE_RCLONE_FILES_FROM_PARTIAL", "5")

    with pytest.raises(store.StoreError):
        store.Drive(paths).download_many(ulids, paths.mirror, md5s)
    done = [u for u in ulids if mirror_file(paths, u).is_file()]
    assert done == ulids[:5], "the five that were whole are published, in order"
    assert not any(staged(paths, u).is_file() for u in ulids[5:]), "the rest never arrived"

    monkeypatch.delenv("FAKE_RCLONE_FILES_FROM_PARTIAL")
    mark = len(copies(drive))
    rest = [u for u in ulids if not mirror_file(paths, u).is_file()]
    store.Drive(paths).download_many(rest, paths.mirror, {u: md5s[u] for u in rest})

    assert sorted(names_sent(drive, mark)) == sorted(f"{u}/session.md" for u in ulids[5:])
    assert all(mirror_file(paths, u).is_file() for u in ulids)


def test_C2_a_deadline_mid_run_still_publishes_what_is_whole(drive, monkeypatch):
    """C-2: the budget runs out after the copy; RemoteStop still leaves the whole files published
    and the stop goes on to the caller unchanged (exit 11/12 are the caller's, not this one's)."""
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths) for _ in range(12)]
    md5s = listed_md5s(paths, ulids)
    real_run = store.Drive._run

    def run_then_run_out(self, *args, **kwargs):
        out = real_run(self, *args, **kwargs)
        if args and args[0] == "copy" and "--files-from" in args:
            raise store.DeadlineExceeded("遠端期限用完", op="copy", budget=1.0, elapsed=2.0)
        return out

    monkeypatch.setattr(store.Drive, "_run", run_then_run_out)
    with pytest.raises(store.RemoteStop):
        store.Drive(paths).download_many(ulids, paths.mirror, md5s)
    assert all(mirror_file(paths, u).is_file() for u in ulids)


# --- C-3: above the maximum the list-style copy is what runs (the boundary test is above)


def test_C3_the_list_style_copy_is_still_used_above_the_maximum(drive, monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "BULK_FILES_FROM_MAX", 9)
    ulids = [session_on_drive(paths) for _ in range(10)]     # 10 is the small-round threshold, not this
    md5s = listed_md5s(paths, ulids)
    mark = len(calls(drive))

    store.Drive(paths).download_many(ulids, paths.mirror, md5s)

    rows = copy_calls(drive, mark)
    assert len(rows) == 1 and "--include" in rows[0] and "--files-from" not in rows[0]


# --- (a) and C-4: a listed session that is gone on Drive


@pytest.mark.parametrize("silent", [False, True], ids=["rclone-fails", "rclone-skips"])
def test_a_listed_but_gone_keeps_the_others_and_is_not_published(drive, monkeypatch, silent):
    """(a): the gone one is last in the list. The others are published either way; the gone
    one is not in the mirror. Non-silent rclone (1.69 'source not found') raises; the silent
    one (FAKE_RCLONE_FILES_FROM_SILENT, exit 0) says nothing. Neither counts it as fetched."""
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths) for _ in range(11)]
    md5s = listed_md5s(paths, ulids)
    gone = ulids[-1]
    (sessions_on(drive) / gone / "session.md").unlink()
    if silent:
        monkeypatch.setenv("FAKE_RCLONE_FILES_FROM_SILENT", "1")

    if silent:
        store.Drive(paths).download_many(ulids, paths.mirror, md5s)
    else:
        with pytest.raises(store.StoreError):
            store.Drive(paths).download_many(ulids, paths.mirror, md5s)

    assert all(mirror_file(paths, u).is_file() for u in ulids[:-1]), "the others are not dropped"
    assert not mirror_file(paths, gone).exists(), "a gone session is never counted as fetched"


@pytest.mark.parametrize("silent", [False, True], ids=["rclone-fails", "rclone-skips"])
def test_C4_a_round_with_a_listed_but_gone_session_does_not_fail(drive, monkeypatch, capsys, silent):
    """C-4 at the round level: a ghost in the listing (Drive no longer has it) does not fail the
    sync; the others arrive through the per-file path, and the ghost is said to be unreadable."""
    paths = store.Paths.from_env()
    ulids = [session_on_drive(paths) for _ in range(11)]
    ghost = h.new_ulid()
    real_list = store.Drive.list_sessions

    def with_ghost(self):
        remote = real_list(self)
        return None if remote is None else {ghost: {"session.md": "0" * 32}, **remote}

    monkeypatch.setattr(store.Drive, "list_sessions", with_ghost)
    if silent:
        monkeypatch.setenv("FAKE_RCLONE_FILES_FROM_SILENT", "1")

    store.sync(paths, kick=False)

    assert all(mirror_file(paths, u).is_file() for u in ulids)
    assert not mirror_file(paths, ghost).exists()
    assert f"{ghost} 讀不到，先跳過" in capsys.readouterr().err
