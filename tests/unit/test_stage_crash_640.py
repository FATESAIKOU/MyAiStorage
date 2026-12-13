"""#640: a `stage` killed between its two renames leaves `.old-` + `.tmp-` and no entry.

That shape (F1) used to be invisible to everything that asks whether a version is still
waiting: `pull` and `sync` took the older Drive copy and the next `stage` deleted both
leftovers. The readers now report F1 (read-only), `stage` finishes it before deleting
anything, and `delete` clears both leftovers.

Every setup drives the fake rclone and a real subprocess that dies with `os._exit(137)`
at `AGORA_TEST_FAULT=between-swap-renames`: the crash is the real one, between the two
renames, not a monkeypatched rename. Nothing here reaches Drive or the user's files.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import errno
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agora import background, cache, cli, header as h, store

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
SRC = Path(__file__).resolve().parent.parent.parent / "src"

V1 = "## user\n第一版\n"
V2 = "## user\n第二版\n"
V3 = "## user\n第三版\n"
V4 = "## user\n第四版\n"
RAW1 = b'{"x": 1}'
RAW2 = b'{"x": 2}'
RAW3 = b'{"x": 3}'
RAW4 = b'{"x": 4}'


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


def _header(ulid=None) -> dict:
    return {"type": "Session", "title": "CSV 規劃", "tags": [], "refs": [], "case": None,
            "id": f"agora:{ulid or h.new_ulid()}",
            "agora": {"header": 2, "created_at": "2026-10-02T00:00:00Z",
                      "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
                      "source": {"agent": "opencode", "session_id": "ses_source",
                                 "created_at": "2026-10-01T00:00:00Z"}}}


def _text(folder: Path) -> str:
    return (folder / "session.md").read_text(encoding="utf-8")


def _body(folder: Path) -> str:
    """The reading body, without the header the entry carries above it."""
    return h.split_document(_text(folder))[1]


def _on_drive(paths) -> str:
    """v1 staged, sent, and pulled: Drive, mirror and index all hold v1."""
    hdr = _header()
    store.stage(paths, hdr, V1, RAW1)          # no remember: pull is what brings it in
    assert store.upload_batch(store.Drive(paths), paths) == []
    ulid = hdr["id"].split(":", 1)[1]
    assert cache.pull(paths, [ulid], {}) == (0, 0)  # stage already populated the mirror
    return ulid


def _stage_v2(paths, ulid: str) -> None:
    folder = store.stage(paths, _header(ulid), V2, RAW2, update=True, kind="continue")
    store.remember(paths, folder)


_CHILD = """
import json, sys
from pathlib import Path
from agora import store
paths = store.Paths.from_env()
hdr = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
body = Path(sys.argv[2]).read_text(encoding="utf-8")
raw = bytes.fromhex(sys.argv[3])
store.stage(paths, hdr, body, raw, update=True, kind="continue")
"""


def _crash_at_swap(tmp_path: Path, ulid: str, body: str = V3, raw: bytes = RAW3) -> None:
    """Stage one more version in a real child and die between the two renames."""
    hdr_file = tmp_path / "hdr-crash.json"
    hdr_file.write_text(json.dumps(_header(ulid)), encoding="utf-8")
    body_file = tmp_path / "body-crash.md"
    body_file.write_text(body, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, str(hdr_file), str(body_file), raw.hex()],
        env={**os.environ, "AGORA_TEST_FAULT": "between-swap-renames", "PYTHONPATH": str(SRC)},
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 137, (proc.returncode, proc.stderr[-400:])


def _crashed(paths, tmp_path: Path) -> tuple[str, str]:
    """The T-1 state: v1 on Drive and in the mirror, v2 in `.old-`, v3 in `.tmp-`.

    Returns (ulid, the md5 of v2 in the mirror)."""
    ulid = _on_drive(paths)
    _stage_v2(paths, ulid)
    v2_md5 = store.md5_file(paths.mirror / ulid / "session.md")
    _crash_at_swap(tmp_path, ulid)
    # These #640 cases exercise the legacy F1 shape without a #733 marker.
    (paths.outbox / f".tmp-{ulid}" / store._REMEMBER_MARKER).unlink()
    store.remember(paths, paths.outbox / f".old-{ulid}", ulid=ulid)
    assert not (paths.outbox / ulid).exists()
    assert _body(paths.outbox / f".old-{ulid}") == V2
    assert _body(paths.outbox / f".tmp-{ulid}") == V3
    return ulid, v2_md5


# --- C-1: the readers see F1 and do not touch it -------------------------------------


def test_t1_waiting_folders_report_f1_and_leave_the_outbox_alone(drive, tmp_path, monkeypatch):
    """C-1 / T-1: `waiting_ulids` counts it, `outbox_folders` points at `.tmp-`,
    `outbox_ulids` does not - and none of the three renames or deletes anything."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    names_before = sorted(p.name for p in paths.outbox.iterdir())
    old_md5 = store.md5_file(paths.outbox / f".old-{ulid}" / "session.md")
    tmp_md5 = store.md5_file(paths.outbox / f".tmp-{ulid}" / "session.md")

    calls: list[tuple[str, str]] = []
    real_rename, real_rmtree = Path.rename, store.shutil.rmtree

    def spy_rename(self, target, *args, **kwargs):
        calls.append(("rename", str(self)))
        return real_rename(self, target, *args, **kwargs)

    def spy_rmtree(path, *args, **kwargs):
        calls.append(("rmtree", str(path)))
        return real_rmtree(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", spy_rename)
        m.setattr(store.shutil, "rmtree", spy_rmtree)
        assert ulid in store.waiting_ulids(paths)
        assert store.outbox_folders(paths)[ulid] == paths.outbox / f".tmp-{ulid}"
        assert ulid not in store.outbox_ulids(paths)

    assert not calls, calls
    assert sorted(p.name for p in paths.outbox.iterdir()) == names_before
    assert store.md5_file(paths.outbox / f".old-{ulid}" / "session.md") == old_md5
    assert store.md5_file(paths.outbox / f".tmp-{ulid}" / "session.md") == tmp_md5


def test_c1_the_shapes_that_are_not_f1_are_not_reported(drive, tmp_path):
    """C-1 rejected cases: an entry that is there, no `.old-`, and a `.tmp-` without a
    session.md (a partial staging folder) are all not F1 - and a partial `.tmp-` beside
    a `.old-` is not put back or counted either (L-4)."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)

    # `.tmp-/session.md` is not a file: partial, not F1
    (paths.outbox / f".tmp-{ulid}" / "session.md").unlink()
    assert ulid not in store._swap_remnants(paths)
    assert ulid not in store.waiting_ulids(paths)
    assert _body(paths.outbox / f".old-{ulid}") == V2, "the previous version is still there"

    # `.old-` without `.tmp-`: the plain shape, put back by outbox_ulids (C-2)
    shutil.rmtree(paths.outbox / f".tmp-{ulid}")
    assert ulid not in store._swap_remnants(paths)
    assert store.outbox_folders(paths)[ulid] == paths.outbox / f".old-{ulid}"
    assert ulid in store.outbox_ulids(paths)          # put back by the call itself
    assert (paths.outbox / ulid).is_dir()              # ...and here it is
    assert not (paths.outbox / f".old-{ulid}").exists()
    assert ulid in store.waiting_ulids(paths)

    # an entry that is there is a plain entry, not F1
    (paths.outbox / f".tmp-{ulid}").mkdir()
    (paths.outbox / f".tmp-{ulid}" / "session.md").write_text(V3, encoding="utf-8")
    assert ulid not in store._swap_remnants(paths)
    assert store.outbox_folders(paths)[ulid] == paths.outbox / ulid


# --- C-3: pull -----------------------------------------------------------------------


def test_t2_pull_does_not_overwrite_f1(drive, tmp_path, capsys):
    """C-3 / T-2: the listing has an older id; pull refuses and leaves the mirror and
    the index at v2, and both leftovers where they were."""
    paths = store.Paths.from_env()
    ulid, v2_md5 = _crashed(paths, tmp_path)
    drive_md5 = store.md5_file(sessions_on(drive) / ulid / "session.md")
    capsys.readouterr()

    assert cache.pull(paths, [ulid], {}) == (1, 0)

    err = capsys.readouterr().err
    assert err.count(f"{ulid} 還沒上傳，不覆蓋本機這一份") == 1
    assert store.md5_file(paths.mirror / ulid / "session.md") == v2_md5
    assert store.Index(paths).md5(ulid) == v2_md5
    assert store.md5_file(sessions_on(drive) / ulid / "session.md") == drive_md5
    assert (paths.outbox / f".old-{ulid}").is_dir()
    assert (paths.outbox / f".tmp-{ulid}").is_dir()


def test_t2b_not_exist_delete_does_not_delete_f1(drive, tmp_path, monkeypatch, capsys):
    """C-3 / T-2b: a new session's first write-back crashed mid-swap; Drive has no such
    id. `--not-exist-delete` says it cannot delete and never asks Drive directly."""
    paths = store.Paths.from_env()
    _on_drive(paths)                                   # so Drive has a sessions/ folder
    hdr = _header()
    ulid = hdr["id"].split(":", 1)[1]
    folder = store.stage(paths, hdr, V1, RAW1)         # never uploaded
    store.remember(paths, folder)
    v1_md5 = store.md5_file(paths.mirror / ulid / "session.md")
    _crash_at_swap(tmp_path, ulid, V2, RAW2)
    # Exercise the legacy F1 state, before stage remembered the new version.
    (paths.outbox / f".tmp-{ulid}" / store._REMEMBER_MARKER).unlink()
    store.remember(paths, paths.outbox / f".old-{ulid}", ulid=ulid)
    assert not (paths.outbox / ulid).exists()

    gone: list[tuple] = []
    monkeypatch.setattr(store, "really_gone", lambda *a, **k: gone.append(a) or True)
    capsys.readouterr()

    assert cache.pull(paths, [ulid], {}, not_exist_delete=True) == (1, 0)

    err = capsys.readouterr().err
    assert err.count(f"{ulid} 還沒上傳，不能刪") == 1
    assert not gone
    assert store.md5_file(paths.mirror / ulid / "session.md") == v1_md5
    assert store.Index(paths).header(ulid) is not None
    assert (paths.outbox / f".old-{ulid}").is_dir()
    assert (paths.outbox / f".tmp-{ulid}").is_dir()


# --- C-4 / C-5: sync and the fast path ------------------------------------------------


def test_t3_sync_keeps_off_the_id_and_indexes_the_newest_version(drive, tmp_path, capsys):
    """C-4 / T-3: the guard has the id, this round downloads nothing for it, and
    `_index_outbox` writes `.tmp-` (v3) into the mirror and the index. Drive stays v1."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    drive_md5 = store.md5_file(sessions_on(drive) / ulid / "session.md")
    tmp_md5 = store.md5_file(paths.outbox / f".tmp-{ulid}" / "session.md")
    downloads: list[str] = []
    real_download = store.Drive.download
    real_many = store.Drive.download_many

    def spy_download(self, u, name, target):
        downloads.append(u)
        return real_download(self, u, name, target)

    def spy_many(self, need, dest, names):
        downloads.extend(need)
        return real_many(self, need, dest, names)

    from unittest import mock
    with mock.patch.object(store.Drive, "download", spy_download), \
            mock.patch.object(store.Drive, "download_many", spy_many):
        store.sync(paths, throttle=False)

    err = capsys.readouterr().err
    assert ulid not in downloads
    assert "還沒寫完" not in err
    assert store.md5_file(paths.mirror / ulid / "session.md") == tmp_md5
    assert store.Index(paths).md5(ulid) == tmp_md5
    assert store.md5_file(sessions_on(drive) / ulid / "session.md") == drive_md5
    assert (paths.outbox / f".old-{ulid}").is_dir()
    assert (paths.outbox / f".tmp-{ulid}").is_dir()


def test_t8_seen_current_does_not_take_the_fast_path(drive, tmp_path, monkeypatch):
    """C-5 / T-8: `outbox_folders` names F1, so `local()` says "not current" and the
    directed look is never made."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)

    def no_drive(*a, **k):       # a directed look would have to build one
        raise AssertionError("seen_current took the fast path for F1")

    monkeypatch.setattr(store, "Drive", no_drive)
    assert store.seen_current(paths, store.Index(paths), ulid) is None


# --- C-6 / C-7 / C-8: `stage` finishes F1 first --------------------------------------


def test_t4_the_next_stage_finishes_the_crash_before_replacing_it(drive, tmp_path, monkeypatch):
    """C-6 / T-4: the entry this round replaces is `.tmp-`'s v3, not `.old-`'s v2."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    seen: list[str] = []
    real_rename = Path.rename

    def spy(self, target, *args, **kwargs):
        target = Path(target)
        result = real_rename(self, target, *args, **kwargs)
        if self.name == ulid and target.name == f".old-{ulid}":
            seen.append(_body(target))
        return result

    monkeypatch.setattr(Path, "rename", spy)
    folder = store.stage(paths, _header(ulid), V4, RAW4, update=True, kind="continue")

    assert seen and seen[0] == V3, f"the version replaced is the finished one: {seen}"
    assert _body(folder) == V4
    assert not (paths.outbox / f".old-{ulid}").exists()
    assert not (paths.outbox / f".tmp-{ulid}").exists()


def test_t5_a_failed_finish_keeps_both_versions_and_raises(drive, tmp_path, monkeypatch):
    """C-7 / T-5: `.tmp-` cannot become the entry; the stage dies and neither leftover
    is touched."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    real_rename = Path.rename

    def deny(self, target, *args, **kwargs):
        if self.name == f".tmp-{ulid}" and Path(target) == paths.outbox / ulid:
            raise PermissionError(errno.EACCES, "not allowed")
        return real_rename(self, target, *args, **kwargs)

    monkeypatch.setattr(Path, "rename", deny)
    with pytest.raises(store.StoreError):
        store.stage(paths, _header(ulid), V4, RAW4, update=True, kind="continue")

    assert not (paths.outbox / ulid).exists()
    assert _body(paths.outbox / f".old-{ulid}") == V2
    assert _body(paths.outbox / f".tmp-{ulid}") == V3


def test_t5b_an_occupied_entry_with_the_staging_folder_still_there_raises(
        drive, tmp_path, monkeypatch):
    """C-7 / T-5b: another writer's entry appears where `.tmp-` was going to land. That
    is not "another finisher did it" - the stage raises and leaves every version."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    other = "## user\n別人的版本\n"
    real_rename = Path.rename

    def occupied(self, target, *args, **kwargs):
        target = Path(target)
        if self.name == f".tmp-{ulid}" and target == paths.outbox / ulid:
            target.mkdir()
            (target / "session.md").write_text(other, encoding="utf-8")
            raise OSError(errno.ENOTEMPTY, "Directory not empty")
        return real_rename(self, target, *args, **kwargs)

    monkeypatch.setattr(Path, "rename", occupied)
    with pytest.raises(store.StoreError):
        store.stage(paths, _header(ulid), V4, RAW4, update=True, kind="continue")

    assert _text(paths.outbox / ulid) == other
    assert _body(paths.outbox / f".old-{ulid}") == V2
    assert _body(paths.outbox / f".tmp-{ulid}") == V3


def test_t4b_a_failure_after_finishing_keeps_the_finished_version(drive, tmp_path, monkeypatch):
    """C-8 / T-4b: `.tmp-` is already the entry when the new version fails to write;
    the finished v3 stays, the half-written staging folder is gone."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    real_write = store._write_file

    def fail(path, data):
        if Path(path) == paths.outbox / f".tmp-{ulid}" / "session.md":
            raise OSError(errno.ENOSPC, "disk full")
        return real_write(path, data)

    monkeypatch.setattr(store, "_write_file", fail)
    with pytest.raises(OSError):
        store.stage(paths, _header(ulid), V4, RAW4, update=True, kind="continue")

    assert _body(paths.outbox / ulid) == V3
    assert not (paths.outbox / f".old-{ulid}").exists()
    assert not (paths.outbox / f".tmp-{ulid}").exists()


# --- C-9: delete clears the leftovers -------------------------------------------------


def test_t6_delete_clears_the_leftovers_and_nothing_comes_back(drive, tmp_path, capsys):
    """C-9 / T-6 / H-1: after `delete`, neither leftover is there, nothing is counted
    as waiting, and no upload brings the session back to Drive."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    capsys.readouterr()

    code = cli.main(["delete", "session", f"agora:{ulid}", "--yes"])
    capsys.readouterr()

    assert not (paths.outbox / ulid).exists()
    assert not (paths.outbox / f".done-{ulid}").exists()
    assert not (paths.outbox / f".old-{ulid}").exists()
    assert not (paths.outbox / f".tmp-{ulid}").exists()
    assert ulid not in store.waiting_ulids(paths)
    assert code == 0
    assert store.upload_batch(store.Drive(paths), paths) == []
    assert not (sessions_on(drive) / ulid).exists()


def test_t9_the_existing_rescue_does_not_keep_the_staging_version(drive, tmp_path, capsys):
    """C-9 (旁) / T-9 / L-8: `continue`'s rescue of a `cloud_missing` session mints a new
    id and its rmtree clears `.old-` and `.tmp-` - `.tmp-`'s newest version is not kept.
    This pins the existing loss; fixing L-8 will turn it red (J-640-5)."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    agora_id = f"agora:{ulid}"
    store.Index(paths).add_missing([ulid])

    class _Agent:
        name = "opencode"

        def turns(self, raw):
            msgs = json.loads(raw)["m"]
            return [("user" if i % 2 == 0 else "assistant", [m])
                    for i, m in enumerate(msgs)]

    agent = _Agent()
    from agora.agents.base import Exported
    exported = Exported(session_id="ses_a",
                        raw=json.dumps({"id": "ses_a", "m": ["問題", "ZZ 第九句"]},
                                       ensure_ascii=False).encode(),
                        dir="/tmp", title="CSV 規劃",
                        created_at="2026-10-01T00:00:00Z", agent_version="9.9")
    record = {"agora_id": agora_id, "agent": "opencode", "dir": "/tmp",
              "agent_session_id": "ses_a", "parent": {"id": agora_id}}
    capsys.readouterr()

    _saved, target, _note = cli._write_one(paths, cli._Run(paths, record), exported, agent,
                                           check_drive=False)
    capsys.readouterr()

    assert target != agora_id, "the work is saved as a session of its own"
    assert not (paths.outbox / ulid).exists()
    assert not (paths.outbox / f".old-{ulid}").exists(), "existing behaviour: the rescue clears it"
    assert not (paths.outbox / f".tmp-{ulid}").exists(), "existing behaviour: `.tmp-` is not kept"


# --- C-10: the background agrees ------------------------------------------------------


def test_t7_background_counts_f1_and_does_not_send_it(drive, tmp_path, capsys):
    """C-10 / C-11 / T-7: `_waiting` has `(ulid, None)`, inline `start` is FAILED,
    `upload_batch` sends nothing and Drive keeps its old version."""
    paths = store.Paths.from_env()
    ulid, _ = _crashed(paths, tmp_path)
    drive_md5 = store.md5_file(sessions_on(drive) / ulid / "session.md")
    capsys.readouterr()

    assert (ulid, None) in background._waiting(paths)
    assert background.start(paths) == background.FAILED
    assert store.upload_batch(store.Drive(paths), paths) == []

    assert store.md5_file(sessions_on(drive) / ulid / "session.md") == drive_md5
    assert (paths.outbox / f".old-{ulid}").is_dir()
    assert (paths.outbox / f".tmp-{ulid}").is_dir()
