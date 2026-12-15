"""#610 reproduction: a write-back must be searchable right away, and it must be the newest one.

After `agora continue` writes a segment back (tagged `role:<id>`), a `search` a few
seconds later - throttled, so no Drive listing - has to find that segment and the
newest text in it. Foreground (`AGORA_UPLOAD=inline`) and background (the uploader is
started but not run here) are both checked: in the background case the entry is still
in the outbox when `search` runs.

The sync cases (design v2, sections 6 and 7) follow: a sync must not drop or overwrite
a local version that is not confirmed on Drive yet. Drive is the fake rclone; the
timing is put in by wrapping `Drive.list_sessions` and `Drive.download`.
"""

import _guard  # noqa: F401

import json
import os
import sqlite3
from pathlib import Path

import pytest

from agora import background, store
from test_cli_fork import env, run, _import, paths  # noqa: F401


NEW_TEXT = "接著做完了"
OTHER_ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"    # a well-formed ULID that no test session uses


def _continue(capsys, sid, *extra):
    return run(capsys, "continue", "session", sid, "--agent", "opencode", "--dir", "/tmp", *extra)


def _search(capsys, *extra):
    code, out, err = run(capsys, "search", "session", "--json", *extra)
    assert code == 0, err
    return json.loads(out)


def _background(monkeypatch):
    """Writes stay in the outbox: the uploader is started but not run."""
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    monkeypatch.setattr(background, "start", lambda *a, **k: background.STARTED)


def _wrap_drive(monkeypatch, *, ulid=None, partial=None, list_hook=None,
                download_before=None, download_after=None):
    """Drive hooks, each used once.

    `partial`: this ulid's listing entry is cut to its session.md (no raw yet).
    `list_hook` runs right after the listing is taken. `download_before` / `download_after`
    run around the real download of this ulid's session.md. A hook's own calls (a
    write-back, an upload) see the real Drive, not the cut listing. Returns `restore`.
    """
    real_list, real_download = store.Drive.list_sessions, store.Drive.download
    hooks = {"list": list_hook, "before": download_before, "after": download_after}
    busy = [False]

    def run_hook(hook):
        busy[0] = True
        try:
            hook()
        finally:
            busy[0] = False

    def listing(self):
        got = real_list(self)
        if busy[0] or got is None:
            return got
        got = {u: dict(f) for u, f in got.items()}
        if partial:
            got[partial] = {"session.md": "0" * 32}   # session.md present, its raw not there yet
        if hooks["list"]:
            hook, hooks["list"] = hooks["list"], None
            run_hook(hook)
        return got

    def download(self, u, name, local):
        mine = not busy[0] and u == ulid and name == "session.md"
        if mine and hooks["before"]:
            hook, hooks["before"] = hooks["before"], None
            run_hook(hook)
        real_download(self, u, name, local)
        if mine and hooks["after"]:
            hook, hooks["after"] = hooks["after"], None
            run_hook(hook)

    monkeypatch.setattr(store.Drive, "list_sessions", listing)
    monkeypatch.setattr(store.Drive, "download", download)

    def restore():
        monkeypatch.setattr(store.Drive, "list_sessions", real_list)
        monkeypatch.setattr(store.Drive, "download", real_download)
    return restore


def _mirror_matches_row(ulid):
    """The mirror's session.md is the indexed version: present, same md5 as the row."""
    md = paths().mirror / ulid / "session.md"
    assert md.is_file(), "mirror session.md is missing"
    assert store.md5_file(md) == store.Index(paths()).known().get(ulid)


def _mirror_agrees(ulid):
    """Either no mirror session.md, or the same version as the row (#610 C-5)."""
    md = paths().mirror / ulid / "session.md"
    if md.is_file():
        assert store.md5_file(md) == store.Index(paths()).known().get(ulid)


@pytest.mark.parametrize("upload", ["inline", "background"])
def test_search_right_after_writeback_finds_newest_segment(env, capsys, monkeypatch, upload):
    if upload == "background":
        monkeypatch.delenv("AGORA_UPLOAD", raising=False)
        monkeypatch.setattr(background, "start", lambda *a, **k: background.STARTED)
    _, sid, _ = _import(capsys)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")
    assert code == 0, err

    rows = _search(capsys, "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], (rows, err)
    assert "role:R" in rows[0]["tags"]

    newest = _search(capsys, "--filter", f"text~={NEW_TEXT}")
    assert [r["id"] for r in newest] == [sid], (newest, err)


@pytest.mark.parametrize("upload", ["inline", "background"])
def test_search_after_real_sync_still_finds_newest_segment(env, capsys, monkeypatch, upload):
    if upload == "background":
        monkeypatch.delenv("AGORA_UPLOAD", raising=False)
        monkeypatch.setattr(background, "start", lambda *a, **k: background.STARTED)
    _, sid, _ = _import(capsys)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")
    assert code == 0, err
    # Past the throttle: this search really lists Drive (and sees the older version there).
    real_now = store.now
    monkeypatch.setattr(store, "now", lambda: real_now() + 10_000)
    rows = _search(capsys, "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], (rows, err)


def _search_no_sync(capsys, *extra):
    return _search(capsys, "--no-sync", "--filter", "tags~=role:R", *extra)


@pytest.mark.parametrize("upload", ["inline", "background"])
def test_probe_stale_empty_listing_then_sync(env, capsys, monkeypatch, upload):
    """Probe E1/E2: a listing taken before the upload is finished, followed by one full sync."""
    if upload == "background":
        monkeypatch.delenv("AGORA_UPLOAD", raising=False)
        monkeypatch.setattr(background, "start", lambda *a, **k: background.STARTED)
    _, sid, _ = _import(capsys)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")
    assert code == 0, err
    before = _search_no_sync(capsys)
    assert [r["id"] for r in before] == [sid]
    real_now = store.now
    monkeypatch.setattr(store, "now", lambda: real_now() + 10_000)
    real_list = store.Drive.list_sessions
    monkeypatch.setattr(store.Drive, "list_sessions", lambda self: {})
    store.sync(paths())
    monkeypatch.setattr(store.Drive, "list_sessions", real_list)
    after = _search_no_sync(capsys)
    assert [r["id"] for r in after] == [sid], (before, after)


def test_race_sync_downloads_old_drive_version_then_upload_finishes(env, capsys, monkeypatch):
    """Probe E3 (mechanism): a sync lists S at the old version (v1, on Drive) while the newer
    write-back (v2, tagged) is still in the outbox; it downloads v1 in its download step, the
    upload of v2 finishes right after that, and the same sync's `_index_outbox` then finds
    nothing to put back. The local row is v1 from then on, until a later sync.
    """
    _, sid, _ = _import(capsys)
    code, out, err = _continue(capsys, sid)               # v1: no role tag, uploaded inline
    assert code == 0, err
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    monkeypatch.setattr(background, "start", lambda *a, **k: background.STARTED)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")   # v2: tagged, stays in outbox
    assert code == 0, err
    assert [r["id"] for r in _search(capsys, "--no-sync", "--filter", "tags~=role:R")] == [sid]

    real_download = store.Drive.download

    def download_then_upload(self, ulid, name, local):
        real_download(self, ulid, name, local)           # v1: what Drive has right now
        if name == "session.md" and ulid == sid.split(":", 1)[1]:
            background.run(paths())                      # v2 goes up before the sync is done
    monkeypatch.setattr(background, "start", lambda *a, **k: background.STARTED)
    monkeypatch.setattr(store.Drive, "download", download_then_upload)
    store.sync(paths())
    monkeypatch.setattr(store.Drive, "download", real_download)

    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], store.Index(paths()).header(sid.split(":", 1)[1])
    _mirror_matches_row(sid.split(":", 1)[1])                                  # C-5


def _all_ids(capsys):
    return [r["id"] for r in _search(capsys, "--no-sync")]


@pytest.mark.parametrize("finish_during_sync", [False, True])
def test_e4_listing_has_session_md_but_raw_incomplete_drops_row(env, capsys, monkeypatch,
                                                              finish_during_sync):
    """Probe E4 (`store.py` changed loop, `raw_state is False` → `index.drop`).

    v1 is on Drive. v2 (tagged) is staged in the outbox. The sync's listing shows S with a
    session.md whose md5 is not the one we hold and no raw segments: "still being written".

    Since the fix (#610 C-9) the two parameters take the same path: v2 is in the outbox when
    the sync starts, so the sync does not download S at all and the drop branch is not
    reached. The download hook below therefore never fires; `True` only moves the upload of
    v2 from after the sync to during it, after the download step. The check is the same in
    both: nothing is dropped, and S is found by id and by tag.
    """
    _, sid, _ = _import(capsys)
    code, out, err = _continue(capsys, sid)                       # v1 uploaded inline
    assert code == 0, err
    monkeypatch.delenv("AGORA_UPLOAD", raising=False)
    monkeypatch.setattr(background, "start", lambda *a, **k: background.STARTED)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")  # v2 in the outbox
    assert code == 0, err
    ulid = sid.split(":", 1)[1]

    real_list = store.Drive.list_sessions

    def partial_listing(self):
        listing = real_list(self)
        if listing is None:
            return None
        listing = {u: dict(f) for u, f in listing.items()}
        listing[ulid] = {"session.md": "0" * 32}   # session.md present, its raw not there yet
        return listing

    real_download = store.Drive.download

    def download(self, u, name, local):
        real_download(self, u, name, local)
        if finish_during_sync and u == ulid and name == "session.md":
            background.run(paths())                             # v2 goes up now
    monkeypatch.setattr(store.Drive, "list_sessions", partial_listing)
    monkeypatch.setattr(store.Drive, "download", download)
    assert ulid in store.waiting_ulids(paths()), "precondition: v2 is still in the outbox"
    store.sync(paths())
    monkeypatch.setattr(store.Drive, "list_sessions", real_list)
    monkeypatch.setattr(store.Drive, "download", real_download)
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said     # C-9: a session still being written here is not "unfinished"
    if not finish_during_sync:
        background.run(paths())                                 # the upload finishes afterwards

    assert ulid in [i.split(":", 1)[1] for i in _all_ids(capsys)], "by id, no tag filter"
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], "by tag"
    _mirror_agrees(ulid)                                                       # C-5


def test_m1_real_upload_finishes_between_listing_and_download(env, capsys, monkeypatch):
    """#610 M1-real (C-1): v1 is on Drive and complete; v2 (tagged) is in the outbox when the
    sync starts. The listing is v1's. Right before the download reads Drive, v2's upload
    finishes, so the download gets v2's header against v1's listing: raw not there yet, the
    drop branch in the unfixed code. Nothing is left in the outbox to put v2 back afterwards.
    """
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")   # v2 in the outbox
    assert code == 0, err
    restore = _wrap_drive(monkeypatch, ulid=ulid, download_before=lambda: background.run(paths()))
    store.sync(paths())
    restore()
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], said
    _mirror_matches_row(ulid)


def test_c1_upload_finishes_right_after_the_listing(env, capsys, monkeypatch):
    """#610 C-1 (A): the upload of v2 finishes right after the listing is taken, before any
    download. Whether this sync downloads at all does not matter to the check: the outbox
    is empty at the end either way, and the row must still be v2."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")   # v2 in the outbox
    assert code == 0, err
    restore = _wrap_drive(monkeypatch, ulid=ulid, partial=ulid,
                          list_hook=lambda: background.run(paths()))
    store.sync(paths())
    restore()
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    assert ulid not in store.waiting_ulids(paths())
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], said
    _mirror_matches_row(ulid)


def test_c2_upload_finishes_right_after_the_listing_older_complete_version(env, capsys, monkeypatch):
    """#610 C-2 (A): the listing is v1's complete one; v2's upload finishes right after the
    listing. The local row must stay v2 (not be replaced by the older version)."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")   # v2 in the outbox
    assert code == 0, err
    restore = _wrap_drive(monkeypatch, ulid=ulid, list_hook=lambda: background.run(paths()))
    store.sync(paths())
    restore()
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], said
    _mirror_matches_row(ulid)


def test_c3_unfinished_record_that_matches_the_listing_survives_a_write_back(env, capsys, monkeypatch):
    """#610 C-3: an unfinished record matches the listing (the shortcut's condition), and the
    session is in the outbox when the sync starts; the upload finishes inside the listing.
    The record stays as it was, the row stays, nothing says "not written yet"."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")   # v2 in the outbox
    assert code == 0, err
    cut = {ulid: {"session.md": "0" * 32}}
    store._write_unfinished(paths(), {ulid: {
        "session_md5": "0" * 32, "raw_manifest": [], "legacy": False,
        "raw_fingerprint": store.raw_fingerprint([], store._folder_files(cut, ulid))}})
    before = store._unfinished(paths())
    assert ulid in before
    restore = _wrap_drive(monkeypatch, ulid=ulid, partial=ulid,
                          list_hook=lambda: background.run(paths()))
    store.sync(paths())
    restore()
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    assert store._unfinished(paths()) == before
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], said
    _mirror_matches_row(ulid)


@pytest.mark.parametrize("finish_upload", [False, True])
def test_c4_write_back_lands_while_a_changed_session_is_being_downloaded(env, capsys, monkeypatch,
                                                                       finish_upload):
    """#610 C-4 (B): the session is not in the outbox when the sync starts, and its listing
    entry changed, so the changed loop downloads it. A write-back lands inside that
    download, just before the real one (written through `continue`, the sync's own
    nested run sees the real Drive). The download then gets v1 and the write-back is
    still in the outbox (`finish_upload` False), or the upload finishes after the download
    (True): the sync must not drop the row or put v1 in its place either way."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)

    def write_back():
        code, _out, err2 = _continue(capsys, sid, "--add-tag", "role:R")   # v2 in the outbox
        assert code == 0, err2

    restore = _wrap_drive(monkeypatch, ulid=ulid, partial=ulid, download_before=write_back,
                          download_after=(lambda: background.run(paths())) if finish_upload else None)
    store.sync(paths())
    restore()
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], said
    if not finish_upload:
        _mirror_matches_row(ulid)                 # the outbox's version went back into the mirror
        return
    # C-13: the write-back is up, the mirror is not the indexed version: the unlink path.
    assert not (paths().mirror / ulid / "session.md").exists(), "precondition: unlink path taken"
    store.sync(paths())                           # the next full sync, real listing, no hooks
    _mirror_matches_row(ulid)
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid]


def test_c7_protection_does_not_carry_into_the_next_round(env, capsys, monkeypatch):
    """#610 C-7: once the write-back has left the outbox, the next full sync takes what another
    machine wrote on Drive - the protection of the earlier round does not last."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")   # v2 in the outbox
    assert code == 0, err
    store.sync(paths())                                   # guarded: nothing is downloaded
    assert ulid in store.waiting_ulids(paths())
    background.run(paths())                               # v2 on Drive, the outbox empty
    assert ulid not in store.waiting_ulids(paths())

    # Another machine's newer version, put on Drive directly: the same raw segments, one header
    # tag changed, so the md5 differs and the raw is still whole. (A second local machine's
    # upload did not land in this fake Drive's folder - not diagnosed - so it is not used here.)
    remote_md = Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions" / ulid / "session.md"
    text = remote_md.read_text(encoding="utf-8")
    assert "- role:R" in text, "precondition: v2 is on Drive"
    remote_md.write_text(text.replace("- role:R", "- role:B", 1), encoding="utf-8")

    store.sync(paths())                                   # the next round
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:B")
    assert [r["id"] for r in rows] == [sid]
    _mirror_matches_row(ulid)


def test_c8_session_uploaded_during_the_listing_is_not_looked_up_as_missing(env, capsys, monkeypatch):
    """#610 C-8: a session in the outbox when the sync starts, whose upload finishes right after
    a listing that does not have it: no missing-look, no "cloud missing" marker.

    Since #787 PR-2 (C-2) the upload's own confirmation is a directed look at that folder, so a
    `list_one` spy sees it too; the round is pinned on both counts: exactly one `list_one` (that
    confirmation) and no missing-look (`really_gone`, what `_confirm_missing` asks each round)."""
    # An empty `sessions/` on the fake Drive: a listing of "no sessions/ at all" is not a list.
    (Path(os.environ["FAKE_REMOTE"]) / "agora" / "sessions").mkdir(parents=True)
    _background(monkeypatch)
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    assert ulid in store.waiting_ulids(paths())
    looked, confirmed = [], []
    real_gone, real_one = store.really_gone, store.Drive.list_one
    monkeypatch.setattr(store, "really_gone",
                        lambda drive, u, say: looked.append(u) or real_gone(drive, u, say))
    monkeypatch.setattr(store.Drive, "list_one",
                        lambda self, u, **k: confirmed.append(u) or real_one(self, u, **k))
    restore = _wrap_drive(monkeypatch, list_hook=lambda: background.run(paths()))
    store.sync(paths())
    restore()
    assert ulid not in store.waiting_ulids(paths()), "precondition: the upload finished during the listing"
    assert looked == [], "the sync made a missing-look for a session the upload finished"
    assert confirmed == [ulid], "the one list_one is the upload's confirmation (C-2), nothing else"
    assert store.Index(paths()).cloud_has(ulid)


def test_c9_a_row_with_a_broken_header_does_not_stop_the_sync(env, capsys, monkeypatch):
    """#610 C-9: a row whose header column is not JSON, and whose md5 is not Drive's, goes
    through the sync without an exception (`_local_ahead` reads only the md5)."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    index = store.Index(paths())
    with index._tx():
        index.db.execute("UPDATE sessions SET md5=?, header=? WHERE ulid=?",
                         ("0" * 32, "不是 JSON", ulid))
    store.sync(paths())                                   # must not raise
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    _mirror_matches_row(ulid)                             # the row was put back right


def test_c10_pending_index_count(env, capsys):
    """#610 C-10: counts ULID-named markers; no directory is 0; nothing is written."""
    p = paths()
    pending = p.cache / store.PENDING_INDEX
    assert store.pending_index_count(p) == 0              # no directory yet
    pending.mkdir(parents=True)
    assert store.pending_index_count(p) == 0              # empty
    for name in (OTHER_ULID, "01BX5ZZKBKACTAV9WEVGEMMVRY", "readme.txt"):
        (pending / name).touch()
    before = sorted(os.listdir(pending))
    assert store.pending_index_count(p) == 2              # the non-ULID name is not a marker
    assert sorted(os.listdir(pending)) == before


@pytest.mark.parametrize("mode", [[], ["--no-sync"], ["--strict"]])
def test_c11_search_says_the_index_is_not_complete_once(env, capsys, monkeypatch, mode):
    """#610 C-11: one marker that the index cannot take: one stderr line, exit 0, the same
    stdout; with no marker there is no such line."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, base_out, err = run(capsys, "search", "session", "--json", *mode)
    assert code == 0, err
    assert "[agora] 索引未齊" not in err                   # N = 0

    (paths().cache / store.PENDING_INDEX).mkdir(parents=True, exist_ok=True)
    (paths().cache / store.PENDING_INDEX / ulid).touch()

    def cannot_index(index, session_md):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(store, "index_file", cannot_index)
    code, out, err = run(capsys, "search", "session", "--json", *mode)
    assert code == 0, err
    lines = [line for line in err.splitlines() if line.startswith("[agora] 索引未齊")]
    assert lines == ["[agora] 索引未齊：1 筆寫回還沒進索引，這次的結果可能缺列"], err
    # #695 C-9: strict's checked_at is wall-clock time, so the two runs differ only there
    def without_checked_at(doc):
        return [{k: v for k, v in r.items() if k != "checked_at"} for r in json.loads(doc)]
    assert without_checked_at(out) == without_checked_at(base_out)


def test_c15_index_md5_three_branches(env, capsys):
    """#610 C-15: the md5 of a row; None without one; a broken header does not raise."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    index = store.Index(paths())
    known = index.known()[ulid]
    assert index.md5(ulid) == known
    assert index.md5(OTHER_ULID) is None
    with index._tx():
        index.db.execute("UPDATE sessions SET header=? WHERE ulid=?", ("不是 JSON", ulid))
    assert index.md5(ulid) == known


def test_c12_write_back_is_findable_right_after_the_sync_in_the_background(env, capsys, monkeypatch):
    """#610 C-12: the same as the first two cases, with the sync between write-back and search
    (the outbox entry stays): the row is the written version and is found by its tag."""
    _background(monkeypatch)
    _, sid, _ = _import(capsys)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")
    assert code == 0, err
    store.sync(paths())
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], err
    newest = _search(capsys, "--no-sync", "--filter", f"text~={NEW_TEXT}")
    assert [r["id"] for r in newest] == [sid], err


def test_c14_entry_that_never_leaves_the_outbox_is_not_downloaded(env, capsys, monkeypatch):
    """#610 C-14: an upload that does not succeed. Two syncs in a row keep the outbox's version
    in the row and in the mirror, and neither of them downloads the session."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)
    code, out, err = _continue(capsys, sid, "--add-tag", "role:R")   # v2 stays in the outbox
    assert code == 0, err
    assert ulid in store.waiting_ulids(paths())
    downloaded = []
    real_download = store.Drive.download
    monkeypatch.setattr(store.Drive, "download",
                        lambda self, u, name, local: downloaded.append(u) or real_download(self, u, name, local))
    store.sync(paths())
    store.sync(paths())
    monkeypatch.setattr(store.Drive, "download", real_download)
    assert ulid not in downloaded
    _mirror_matches_row(ulid)
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid]


def test_c4_index_write_fails_during_the_write_back(env, capsys, monkeypatch):
    """#610 C-4, the index write failing: the write-back is in the outbox, but its row did not
    change (`remember` left a marker). Only the outbox says the local version is newer, so the
    changed loop must still leave it alone - and `_index_outbox` puts it into the row once the
    index takes writes again."""
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)
    real_index_file = store.index_file

    def write_back():
        def refuse(index, session_md):
            raise sqlite3.OperationalError("database is locked")
        monkeypatch.setattr(store, "index_file", refuse)
        code, _out, err2 = _continue(capsys, sid, "--add-tag", "role:R")   # v2 in the outbox
        monkeypatch.setattr(store, "index_file", real_index_file)
        assert code == 0, err2
    restore = _wrap_drive(monkeypatch, ulid=ulid, partial=ulid, download_before=write_back)
    store.sync(paths())
    restore()
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], said
    _mirror_matches_row(ulid)


def test_unfinished_record_that_matches_the_listing_survives_a_write_back_in_the_listing(env, capsys, monkeypatch):
    """#610 review 中 1: the unfinished shortcut's own `_local_ahead` check.

    The session is not in the outbox when the sync starts (so it is not guarded), and its
    unfinished record matches the listing: the shortcut's condition. A write-back lands in the
    listing and is uploaded there, so nothing is left in the outbox to put it back. Only the
    row's md5 says the local version is newer; without the check the shortcut drops the row
    and unlinks the mirror. The record is written after the write-back: `continue` runs its
    own sync, which would otherwise rewrite the unfinished file before this one reads it.
    """
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    assert ulid not in store.waiting_ulids(paths()), "precondition: not in the outbox at the start"
    cut = {ulid: {"session.md": "0" * 32}}                # the listing the hook will produce
    record = {"session_md5": "0" * 32, "raw_manifest": [], "legacy": False,
              "raw_fingerprint": store.raw_fingerprint([], store._folder_files(cut, ulid))}
    wrote = []

    def write_back_then_record():
        code, _out, err2 = _continue(capsys, sid, "--add-tag", "role:R")   # v2, uploaded inline
        assert code == 0, err2
        store._write_unfinished(paths(), {ulid: record})
        wrote.append(True)
    restore = _wrap_drive(monkeypatch, ulid=ulid, partial=ulid, list_hook=write_back_then_record)
    store.sync(paths())
    restore()
    assert wrote == [True], "precondition: the write-back landed inside the listing"
    assert ulid in store._unfinished(paths()), "precondition: the record is on file"
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], said
    _mirror_matches_row(ulid)


def test_changed_session_under_a_write_back_keeps_its_unfinished_record(env, capsys, monkeypatch):
    """#610 review 低 2: the changed loop's `_local_ahead` branch keeps the unfinished record.

    The record does not match the listing, so the session is downloaded in the changed loop.
    It was not in the outbox at the start; a write-back lands in the listing and stays in the
    outbox, so `_local_ahead` is true there. The record is still on file afterwards.
    """
    _, sid, _ = _import(capsys)
    ulid = sid.split(":", 1)[1]
    code, out, err = _continue(capsys, sid)               # v1 uploaded inline
    assert code == 0, err
    _background(monkeypatch)
    assert ulid not in store.waiting_ulids(paths()), "precondition: not in the outbox at the start"
    record = {"session_md5": "1" * 32, "raw_manifest": [], "legacy": False,
              "raw_fingerprint": store.raw_fingerprint([], {})}
    assert record["session_md5"] != "0" * 32, "precondition: the record does not match the listing"
    wrote = []
    expected = []

    def write_back_then_record():
        code, _out, err2 = _continue(capsys, sid, "--add-tag", "role:R")   # v2, stays in the outbox
        assert code == 0, err2
        assert ulid in store.waiting_ulids(paths()), "precondition: v2 is in the outbox"
        store._write_unfinished(paths(), {ulid: record})
        expected.append(store._unfinished(paths())[ulid])
        wrote.append(True)
    restore = _wrap_drive(monkeypatch, ulid=ulid, partial=ulid, list_hook=write_back_then_record)
    store.sync(paths())
    restore()
    assert wrote == [True], "precondition: the write-back landed inside the listing"
    said = capsys.readouterr().err
    assert "還沒寫完" not in said, said
    assert store._unfinished(paths()).get(ulid) == expected[0], "the record is kept as it was"
    rows = _search(capsys, "--no-sync", "--filter", "tags~=role:R")
    assert [r["id"] for r in rows] == [sid], said
    _mirror_matches_row(ulid)
