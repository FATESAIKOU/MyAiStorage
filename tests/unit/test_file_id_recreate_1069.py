import _guard  # noqa: F401  (T8: these helpers need isolation)
"""#1069 PR-2: is the session folder the one we looked at before the copies? Judged by file IDs.

Contracts (docs/design-notes/1069-fewer-hold-calls.md, 契約 C-3～C-10). The real `store` runs
against the fake rclone (`tests/fakes/fake_rclone.py`: a file keeps its ID on overwrite, a
new file or a purge gets a new one). Nothing here replaces the function under test; "another
machine" is a real rclone call made through `store.Drive`, placed at one of the copy points.
No sleeps: the clock is the fake's own, and the look budgets are never reached.
The mutation each contract names was run against a copy of the tree (see the report).
"""

import json
from pathlib import Path

import pytest

from agora import header as h, lease, store
from test_segment_write import (_drive_folder, _joined, _stage, _update_session,
                                data_of, env)  # noqa: F401  (env is a fixture)


# --- helpers -------------------------------------------------------------------------------------


def _calls(env_dir: Path) -> list[list[str]]:
    log = env_dir.parent / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _flat(calls):
    """`folder_ids()`: one level of `sessions/` with `--dirs-only`."""
    return [c for c in calls if "lsjson" in c and "--dirs-only" in c]


def _whole(calls):
    """The recursive listing of every session folder."""
    return [c for c in calls if "lsjson" in c and "-R" in c]


def _looks(calls, ulid):
    return [c for c in calls if "lsjson" in c and f"gdrive:sessions/{ulid}" in c]


def _sessions(env_dir: Path) -> set[str]:
    root = env_dir / "agora" / "sessions"
    return {p.name for p in root.iterdir()} if root.is_dir() else set()


def _other(paths, *args):
    """Another machine's rclone call, made through the same wrapper the store uses."""
    store.Drive(paths)._run(*args)


def _confirmed(paths) -> str:
    """A two-segment session, confirmed on Drive."""
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _drain(paths, rounds: int = 3) -> None:
    """Rounds until the outbox is empty (a purged session takes one round more to be saved)."""
    for _ in range(rounds):
        if not store.outbox_ulids(paths):
            return
        store.upload_batch(store.Drive(paths), paths)


def _purge_then_our_md_lands(paths, ulid):
    """Another machine purges X, and our session.md copy lands on the new folder (its ID is new)."""
    _other(paths, "purge", f"gdrive:sessions/{ulid}")
    _other(paths, "copyto", str(paths.outbox / ulid / "session.md"), f"gdrive:sessions/{ulid}/session.md")


def _at_copy_point(monkeypatch, point: str, action) -> None:
    """Run `action()` at one of the three copy points of the round, once (#1069 C-4, C-5).

    after_query2  just before the first copy (the segments), i.e. after the pre-copy look
    after_raw     after the segments' copy, before session.md
    after_md      after session.md's copy, before the confirmation
    after_md_recopied  the same point, but the purge is followed by our session.md landing again
    """
    real = store._copy_batch
    state = {"done": False, "copies": 0}

    def hooked(drive, p, names, **kw):
        is_md = any(n.endswith("/session.md") for n in names)
        if point == "after_query2" and not state["done"] and not is_md:
            state["done"] = True
            action()
        out = real(drive, p, names, **kw)
        if point == "after_raw" and not is_md and not state["done"]:
            state["done"] = True
            action()
        if point in ("after_md", "after_md_recopied") and is_md and not state["done"]:
            state["done"] = True
            action()
        return out

    monkeypatch.setattr(store, "_copy_batch", hooked)


# --- C-3: the common case makes no listing of the sessions level ---------------------------------


def test_c3_update_of_a_confirmed_session_has_no_dirs_only_and_at_most_six_calls(env):
    """C-3: an ordinary update (the folder is still ours) is: look, look, copy raw, copy
    session.md, look, and at most one delete - and no `--dirs-only` anywhere.
    Mutation: `_identity_kind` always reads the folder IDs (the old `folder_ids()` pair)."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _update_session(paths, env, ulid, "第二版", data_of(3))
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert _flat(made) == [], f"C-3：更新一筆不該有 --dirs-only：{made}"
    assert len(made) <= 6, f"C-3：查、查、copy raw、copy session.md、查、（刪）≤6：{made}"
    assert len(_looks(made, ulid)) == 3, made
    assert "第二版" in (_drive_folder(env, ulid) / "session.md").read_text(encoding="utf-8")


# --- C-4: a purge between the looks and the confirmation is a re-created folder ------------------


@pytest.mark.parametrize("point", ["after_query2", "after_raw", "after_md", "after_md_recopied"])
def test_c4_purge_at_each_copy_point_saves_a_new_session(env, monkeypatch, point):
    """C-4: another machine purges X at one of the three points (after the second pre-copy look,
    after the segments' copy, after session.md's copy). Our copies re-create the folder with new
    file IDs; the round judges it re-created by us and saves the version as a session of its own
    - in this round, or in the next one when the confirmation finds no folder. X stays gone.
    Mutation: `folder_rebuilt` always False (the purge is never seen)."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    new = data_of(3)
    _update_session(paths, env, ulid, "第二版", new)
    action = (_purge_then_our_md_lands if point == "after_md_recopied"
              else lambda: _other(paths, "purge", f"gdrive:sessions/{ulid}"))
    _at_copy_point(monkeypatch, point, (lambda: action(paths, ulid)) if point == "after_md_recopied" else action)

    _drain(paths)

    assert not _drive_folder(env, ulid).exists(), "C-4：X 不該被我們的 copy 復活"
    saved = sorted(_sessions(env) - {ulid})
    assert len(saved) == 1, f"C-4：另存成一個新 Session：{saved}"
    assert _joined(env, saved[0]) == new, "C-4：另存的內容是這一版"
    assert store.outbox_ulids(paths) == set()


# --- C-5: other machines' ordinary activity is not a purge ---------------------------------------


def _other_new_version(paths, env_dir, ulid):
    """Another machine publishes a newer session.md (overwrite: the file keeps its ID)."""
    local = Path(paths.state) / "other-session.md"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes((_drive_folder(env_dir, ulid) / "session.md").read_bytes() + b"\n")
    _other(paths, "copyto", str(local), f"gdrive:sessions/{ulid}/session.md")
    return local.read_bytes()


def _other_clean_segment(paths, env_dir, ulid):
    """Another machine removes a stale segment of the old version (not in the new one)."""
    current = {p.name for p in _drive_folder(env_dir, ulid).iterdir()} - {"session.md"}
    outbox_md = (paths.outbox / ulid / "session.md").read_text(encoding="utf-8")
    keep = {s["file"] for s in h.split_document(outbox_md)[0]["agora"]["raw"]["segments"]}
    stale = sorted(current - keep - {"lease.json"})
    assert stale, "the fixture has a stale segment to clean"
    _other(paths, "deletefile", f"gdrive:sessions/{ulid}/{stale[0]}")


@pytest.mark.parametrize("point", ["after_query2", "after_raw", "after_md"])
def test_c5_other_machines_clean_segment_is_not_a_purge(env, monkeypatch, point):
    """C-5: at each copy point another machine removes a stale segment of the old version (one that
    is not in the new version). Nothing is purged or saved: the folder is still ours, X stays in
    Drive, no new session. This one reaches the folder-ID judgement (the segments we send keep their
    IDs, the stale one is not ours and the confirmation still goes through), so the version must
    leave the outbox.
    Mutation: `folder_rebuilt` treats any changed ID as re-created (all IDs must stay equal).
    (The other machine's new session.md is `test_c5_new_version_is_pinned_at_each_copy_point`; the
    lease case is `test_c5_lease_deleted_and_written_back_with_the_same_content_is_not_a_purge`.)"""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _update_session(paths, env, ulid, "第二版", data_of(2, tag=5))   # every segment is new: old ones are stale
    _at_copy_point(monkeypatch, point, lambda: _other_clean_segment(paths, env, ulid))

    store.upload_batch(store.Drive(paths), paths)

    calls = _calls(env)
    assert not any("purge" in c for c in calls), f"C-5：別台的正常活動不是刪除，不該 purge：{calls}"
    assert _drive_folder(env, ulid).is_dir(), "C-5：X 還在"
    assert _sessions(env) == {ulid}, f"C-5：不另存：{_sessions(env)}"
    # the session's own version is complete and must go out: "waiting" would pass the two lines
    # above without ever judging the folder (a stale segment that is not ours is not a reason to wait)
    assert store.outbox_ulids(paths) == set(), "C-5：別台只清掉舊段，我們的版本照常送出"


# The other machine's new session.md at each copy point. This is the #1077 race (an existing
# unconditional copy, not caused by the file IDs): when another machine writes session.md
# BEFORE this round's copy of session.md, our copy overwrites it, and the round confirms and
# clears the outbox. Only when it lands AFTER our copy (after_md) does the round see it and
# keep our version in the outbox. The assertions pin what is observable today; they are NOT
# a guarantee that the other machine's bytes survive (#1077 tracks that).
#
# Observed on c35fe490 (the base, no file IDs) with the same three points: see the report.


@pytest.mark.parametrize("point", ["after_query2", "after_raw", "after_md"])
def test_c5_new_version_is_pinned_at_each_copy_point(env, monkeypatch, point):
    """C-5 (new_version, #1077): another machine publishes a newer session.md at one of the copy
    points. Pinned as observed today:
    - after_query2, after_raw: our session.md copy comes after it and overwrites it (the race of
      #1077 - the other machine's bytes are gone), the round confirms and the outbox is empty.
    - after_md: our copy already landed; the other machine's bytes are on Drive, the confirmation
      sees a different md5 and our version stays in the outbox.
    In every case nothing is purged and nothing is saved as a new session."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _update_session(paths, env, ulid, "第二版", data_of(2, tag=5))
    ours = (paths.outbox / ulid / "session.md").read_bytes()
    written = {}
    _at_copy_point(monkeypatch, point, lambda: written.update(theirs=_other_new_version(paths, env, ulid)))

    store.upload_batch(store.Drive(paths), paths)

    assert not any("purge" in c for c in _calls(env)), "C-5：別台發新版不是刪除"
    assert _drive_folder(env, ulid).is_dir() and _sessions(env) == {ulid}, "C-5：X 還在、不另存"
    on_drive = (_drive_folder(env, ulid) / "session.md").read_bytes()
    if point == "after_md":
        assert on_drive == written["theirs"], "after_md：我們的 copy 已落地，別台的 bytes 仍在 Drive 上"
        assert store.outbox_ulids(paths) == {ulid}, "after_md：確認看到不同 md5，我們的版本留在 outbox"
    else:
        assert on_drive == ours, f"{point}：#1077 現況：我們的 copy 蓋掉別台的 bytes"
        assert store.outbox_ulids(paths) == set(), f"{point}：#1077 現況：outbox 清空（不是保證）"


# --- C-5 / C-4 with a lease this machine holds (#1069 r2) --------------------------------------
#
# A real session usually carries lease.json, and a lease on Drive sends the round through the
# lease protocol first. These tests hold a valid lease as this machine (owner/host from env, no
# settle wait), so the round passes the gate and reaches the folder-ID check at the confirmation.


@pytest.fixture
def me(monkeypatch):
    monkeypatch.setenv("AGORA_LEASE_OWNER", "myaistorage-impl-w1-6")
    monkeypatch.setenv("AGORA_LEASE_HOST", "fixture-host")
    monkeypatch.setenv("AGORA_LEASE_SETTLE", "0")


def _hold_lease(paths, ulid) -> None:
    """This machine takes a free session's lease (the CLI's `acquire`; settle 0, the waiter a no-op)
    and reads it back as held by us."""
    ls = lease.Leases(store.Drive(paths), waiter=lambda _: None, settle=0)
    assert ls.change("acquire", ulid)["owner_id"] == "myaistorage-impl-w1-6"
    assert ls.inspect(ulid)["state"] == "held"


def _spy_rebuilt(monkeypatch) -> list:
    """Record what `folder_rebuilt` answered; the real function still runs (proof the path is reached)."""
    seen: list = []
    real = store.folder_rebuilt

    def spy(before, after):
        out = real(before, after)
        seen.append((type(before).__name__, type(after).__name__, out))
        return out

    monkeypatch.setattr(store, "folder_rebuilt", spy)
    return seen


def _lease_bytes(env_dir, ulid) -> bytes:
    return (_drive_folder(env_dir, ulid) / "lease.json").read_bytes()


def test_c5_lease_deleted_and_written_back_with_the_same_content_is_not_a_purge(env, monkeypatch, me):
    """C-5 (lease, a): this machine holds a valid lease; after our copies another machine deletes
    lease.json and writes the same valid lease back. The lease's file ID changes, session.md and the
    segments keep theirs: the folder is the same. The round goes on through the lease gate, the
    confirmation finds the folder unchanged, and the update leaves the outbox. No purge, no new session.
    Mutation: `folder_rebuilt` requires every ID to stay equal -> the folder is judged re-created."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _hold_lease(paths, ulid)
    _update_session(paths, env, ulid, "第二版", data_of(3))
    saved = _lease_bytes(env, ulid)
    seen = _spy_rebuilt(monkeypatch)

    def delete_and_rewrite():
        local = Path(paths.state) / "lease-again.json"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(saved)
        _other(paths, "deletefile", f"gdrive:sessions/{ulid}/lease.json")
        _other(paths, "copyto", str(local), f"gdrive:sessions/{ulid}/lease.json")

    _at_copy_point(monkeypatch, "after_md", delete_and_rewrite)

    assert store.upload_batch(store.Drive(paths), paths) == []

    assert ("dict", "dict", False) in seen, f"C-5(a)：要真的走到 folder_rebuilt：{seen}"
    assert not any("purge" in c for c in _calls(env)), "C-5(a)：租約重寫不是刪除"
    assert _drive_folder(env, ulid).is_dir() and _sessions(env) == {ulid}, "C-5(a)：不另存"
    assert store.outbox_ulids(paths) == set(), "C-5(a)：照常確認離開 outbox"
    assert _joined(env, ulid) == data_of(3), "C-5(a)：Drive 上的內容是這一版"


def test_c4_purge_then_our_copies_and_the_same_lease_back_is_a_rebuild(env, monkeypatch, me):
    """C-4 (lease, b): this machine holds a valid lease. Another machine purges the whole folder
    after our segment copy; our session.md copy re-creates it, and the same valid lease is written
    back. The folder ID check sees no surviving file ID: rebuilt. The judgement says we made it
    (only our files, and lease.json is not anybody's data), so the folder is purged and the version
    is saved as a session of its own. X does not come back.
    Mutation: `folder_rebuilt` answers 「not rebuilt」 whatever the IDs say -> X is kept as a re-created copy."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _hold_lease(paths, ulid)
    new = data_of(3)
    _update_session(paths, env, ulid, "第二版", new)
    saved = _lease_bytes(env, ulid)
    seen = _spy_rebuilt(monkeypatch)

    def purge_then_our_copies_and_the_lease():
        _other(paths, "purge", f"gdrive:sessions/{ulid}")
        _other(paths, "copyto", str(paths.outbox / ulid / "session.md"), f"gdrive:sessions/{ulid}/session.md")
        local = Path(paths.state) / "lease-again.json"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(saved)
        _other(paths, "copyto", str(local), f"gdrive:sessions/{ulid}/lease.json")

    _at_copy_point(monkeypatch, "after_md", purge_then_our_copies_and_the_lease)

    _drain(paths)

    assert ("dict", "dict", True) in seen, f"C-4(lease)：要真的判成重建：{seen}"
    assert not _drive_folder(env, ulid).exists(), "C-4(lease)：刪掉的 X 沒有被復活"
    saved_sessions = sorted(_sessions(env) - {ulid})
    assert len(saved_sessions) == 1, f"C-4(lease)：另存成一個新 Session：{saved_sessions}"
    assert _joined(env, saved_sessions[0]) == new, "C-4(lease)：另存的是這一版"
    assert store.outbox_ulids(paths) == set()


# --- C-6: a confirmation that cannot read an ID says nothing ------------------------------------


def test_c6_confirmation_without_file_ids_leaves_the_outbox(env, monkeypatch):
    """C-6: the copies went up, but the confirmation look carries no file IDs. Whether the folder
    was purged is unknown: nothing is purged, nothing is saved as a new session, and the entry
    stays in the outbox for a round that can see.
    Mutation: an empty table is read as 「相同」 (confirm) or as 「不同」 (purge)."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    # a header-only update: the folder then holds only this round's files (no stale segment that is
    # not ours, which would make the judgement wait for a different reason)
    _update_session(paths, env, ulid, "第二版")
    _at_copy_point(monkeypatch, "after_md", lambda: monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1"))
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert left == [ulid], f"C-6：確認拿不到 ID，留在 outbox：{left}"
    assert ulid in store.outbox_ulids(paths)
    assert _drive_folder(env, ulid).is_dir(), "C-6：不 purge"
    assert _sessions(env) == {ulid}, "C-6：不另存"
    assert not any("purge" in c for c in _calls(env))
    assert any(f"{ulid} 確認時拿不到檔案 ID" in s for s in said), f"#1078：確認時缺的是檔案 ID：{said}"


# --- C-7: without file IDs before the copies, the calls are the old calls -------------------------


def test_c7_no_file_ids_before_the_copies_keeps_the_old_call_sequence(env, monkeypatch):
    """C-7: the pre-copy look carries no file IDs (the fallback): the round reads the folder IDs
    the old way, once before the copies and once at the confirmation, and sends the update.
    Mutation: an empty table is taken as the identity (the round then cannot send or compare)."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _update_session(paths, env, ulid, "第二版", data_of(3))
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_flat(made)) == 2, f"C-7：送出前一次、確認一次的資料夾 ID：{made}"
    assert _whole(made) == [], made
    assert "第二版" in (_drive_folder(env, ulid) / "session.md").read_text(encoding="utf-8")
    assert store.outbox_ulids(paths) == set()


# --- C-8: a round that crashed after its copies is recognised by the next round ------------------


@pytest.mark.parametrize("next_round", ["directed", "listed"])
def test_c8_crash_then_purge_and_recreate_is_seen_by_the_next_round(env, monkeypatch, next_round):
    """C-8: the round wrote its file-ID record, copied, and crashed; in between another machine
    purged the folder and our copy re-created it with new IDs. The next round must see that -
    also when it has more than 16 entries (here the listed branch, `DIRECTED_BATCH_MAX` = 0).
    The deleted session does not come back; its version is saved as a session of its own.
    Mutation: the record is written without its files, or the listing carries no file IDs."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    new = data_of(3)
    _update_session(paths, env, ulid, "第二版", new)
    real = store._copy_batch
    state = {"md": 0}

    def crash_after_md(drive, p, names, **kw):
        out = real(drive, p, names, **kw)
        if any(n.endswith("/session.md") for n in names):
            state["md"] += 1
            if state["md"] == 1:
                _other(paths, "purge", f"gdrive:sessions/{ulid}")          # another machine purges
                real(drive, p, names, **kw)                                  # our copy lands on the new folder
                raise RuntimeError("crash after the session.md copy")       # then this process dies
        return out

    monkeypatch.setattr(store, "_copy_batch", crash_after_md)
    with pytest.raises(RuntimeError):
        store.upload_batch(store.Drive(paths), paths)
    monkeypatch.setattr(store, "_copy_batch", real)
    assert ulid in store.outbox_ulids(paths), "the crashed entry is still in the outbox"
    if next_round == "listed":
        monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)

    _drain(paths)

    assert not (_drive_folder(env, ulid) / "session.md").exists(), "C-8：刪掉的 X 沒有被復活"
    saved = sorted(_sessions(env) - {ulid})
    assert len(saved) == 1 and _joined(env, saved[0]) == new, f"C-8：另存成新 Session：{saved}"


# --- C-9: an old-format record is compared by folder ID ----------------------------------------


def test_c9_old_format_record_is_compared_by_folder_id(env):
    """C-9: a record written by the previous code (`folder_id` only) is compared by the folder
    ID, so a stale ID with someone else's file in the folder is a wait (nothing purged, nothing
    sent). Mutation: the old record is ignored (the round then sends over it)."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _update_session(paths, env, ulid, "第二版", data_of(3))
    record = paths.state / "folder-ids" / f"{ulid}.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"folder_id": "not-this-folder", "sent": []}), encoding="utf-8")
    stranger = Path(paths.state) / "stranger.txt"
    stranger.write_text("someone else", encoding="utf-8")
    store.Drive(paths)._run("copyto", str(stranger), f"gdrive:sessions/{ulid}/stranger.txt")

    left = store.upload_batch(store.Drive(paths), paths)

    assert left == [ulid], f"C-9：舊格式記錄的資料夾 ID 不同、又有別人的檔，要等：{left}"
    assert _drive_folder(env, ulid).is_dir() and (_drive_folder(env, ulid) / "stranger.txt").exists()
    assert not any("purge" in c for c in _calls(env))


# --- C-10: a blocked wait counts rounds, not the whole ID table ----------------------------------


def test_c10_blocked_wait_counts_when_another_machine_only_adds_segments(env, monkeypatch):
    """C-10: the folder is re-created and holds someone else's file, so each round waits. Between
    the rounds the other machine only adds segments: the file-ID table grows, session.md's ID does
    not. The waits must still add up, and the person is told once after `folder_wait_rounds()`.
    Mutation: `wait_id` is the whole table (it changes with every added segment)."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    record = {"files": {"session.md": "S#1", "seg-a": "A#1"}, "sent": []}
    store._folder_record_path(paths, ulid).parent.mkdir(parents=True, exist_ok=True)
    store._folder_record_path(paths, ulid).write_text(json.dumps(record), encoding="utf-8")
    told: list[str] = []
    tables = [
        {"session.md": "S#1", "seg-a": "A#1", "seg-b": "B#1"},
        {"session.md": "S#1", "seg-a": "A#1", "seg-b": "B#1", "seg-c": "C#1"},
        {"session.md": "S#1", "seg-a": "A#1", "seg-b": "B#1", "seg-c": "C#1", "seg-d": "D#1"},
    ]
    monkeypatch.setenv("AGORA_FOLDER_ID_WAIT_ROUNDS", "3")
    for table in tables:
        current = store._read_folder_record(paths, ulid)
        store._note_blocked_wait(paths, ulid, current, table, ["stranger.txt"], told.append, notices=False)

    final = store._read_folder_record(paths, ulid)
    assert final["waits"] == 3, f"C-10：輪數照累計：{final}"
    assert final["wait_id"] == "S#1", "C-10：wait_id 是 session.md 的 ID"
    assert len(told) == 1, f"C-10：只說一次：{told}"
    assert "Drive 上這個 Session 的檔案 ID 和這台上次送出前記的不同" in told[0], "#1078：檔案路徑說檔案 ID"


# --- the one judgement: folder_rebuilt -----------------------------------------------------------


def test_folder_rebuilt_all_ids_different_is_rebuilt():
    assert store.folder_rebuilt({"session.md": "a", "s1": "b"}, {"session.md": "c", "s1": "d"}) is True


def test_folder_rebuilt_one_surviving_id_is_the_same_folder():
    """An overwrite keeps the ID: one survivor (session.md here) is the same folder."""
    assert store.folder_rebuilt({"session.md": "a", "s1": "b"}, {"session.md": "a", "s1": "x"}) is False


def test_folder_rebuilt_empty_table_cannot_tell():
    assert store.folder_rebuilt({}, {"session.md": "a"}) is None
    assert store.folder_rebuilt({"session.md": "a"}, {}) is None


def test_folder_rebuilt_old_format_compares_folder_ids():
    assert store.folder_rebuilt("F1", "F1") is False
    assert store.folder_rebuilt("F1", "F2") is True
    assert store.folder_rebuilt("", "F2") is None
    assert store.folder_rebuilt("F1", {"session.md": "a"}) is None


# --- a real batch above 16 entries, then a directed round (#1069 r4) -----------------------------
#
# Not DIRECTED_BATCH_MAX = 0 with one entry: 17 real entries make the round take the listed branch,
# and the records are the three kinds side by side. The records are written the way a round that
# crashed after its copies leaves them (a files record holds the file-ID table as it was; an old
# record holds the folder ID). Then another machine purges the folder and our copy of session.md
# re-creates it with new IDs (the C-8 situation), so the next round must see the record and the
# folder disagree. A purge during the round itself would prove nothing about the records: the round
# takes its own identity from the look before the copies.


def _batch(paths, n: int) -> list[str]:
    ulids = [_stage(paths, data_of(2, tag=i))[0] for i in range(n)]
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulids


def _write_record(paths, ulid: str, record: dict) -> None:
    path = store._folder_record_path(paths, ulid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


def _files_record(paths, ulid: str) -> None:
    _write_record(paths, ulid, {"files": store.Drive(paths).list_one(ulid).file_ids, "sent": []})


def _folder_record(paths, ulid: str) -> None:
    _write_record(paths, ulid, {"folder_id": store.Drive(paths).folder_ids()[ulid], "sent": []})


def test_batch_above_sixteen_judges_each_entry_by_its_own_record(env, monkeypatch):
    """Round 1: 17 entries (listed branch). Two files records (one re-created behind the record),
    two old folder-ID records (one re-created), thirteen with no record. Each re-created entry is
    judged re-created by its own record and saved as a session of its own; the others are sent.
    Round 2: 5 entries (directed branch) on the same machine: a files record and an old record kept
    as they are, a files record re-created behind it, and two with no record. The re-created one is
    saved once more; the rest are sent, each entry looked at one by one.
    Mutations (on a copy, see the report): files records ignored / old records ignored / the listing
    carries no file IDs - each must turn this test red."""
    paths = store.Paths.from_env()
    ulids = _batch(paths, 17)
    expected = {u: data_of(3, tag=20 + i) for i, u in enumerate(ulids)}
    for u in ulids:
        _update_session(paths, env, u, "第二版", expected[u])
    _files_record(paths, ulids[0])            # kept
    _files_record(paths, ulids[1])            # re-created behind the record
    _folder_record(paths, ulids[2])           # kept
    _folder_record(paths, ulids[3])           # re-created behind the record
    recreated = {ulids[1], ulids[3]}
    for u in sorted(recreated):
        _purge_then_our_md_lands(paths, u)

    before = len(_calls(env))
    store.upload_batch(store.Drive(paths), paths)
    made = _calls(env)[before:]

    assert _whole(made), f"17 entries take the listed branch: {made}"
    for u in ulids:
        if u in recreated:
            assert not _drive_folder(env, u).exists(), f"re-created {u} is not kept as the old session"
        else:
            assert _joined(env, u) == expected[u], f"sent {u}"
            assert u not in store.outbox_ulids(paths), f"sent {u} left the outbox"
    _drain(paths)
    saved = sorted(_sessions(env) - set(ulids))
    assert sorted(_joined(env, s) for s in saved) == sorted(expected[u] for u in recreated), \
        f"round 1: the re-created entries are saved as sessions of their own: {saved}"
    assert store.outbox_ulids(paths) == set()

    # round 2: directed, on the sessions the first round sent (no record left behind)
    r2 = ulids[4:9]
    expected2 = {u: data_of(3, tag=40 + i) for i, u in enumerate(r2)}
    for u in r2:
        _update_session(paths, env, u, "第三版", expected2[u])
    _files_record(paths, r2[0])               # kept
    _files_record(paths, r2[1])               # re-created behind the record
    _folder_record(paths, r2[2])              # kept
    _purge_then_our_md_lands(paths, r2[1])

    before = len(_calls(env))
    store.upload_batch(store.Drive(paths), paths)
    made = _calls(env)[before:]

    assert not _whole(made), f"5 entries take the directed branch: {made}"
    assert all(_looks(made, u) for u in r2), "each directed entry was looked at one by one"
    assert not _drive_folder(env, r2[1]).exists(), "round 2: the re-created entry is not kept"
    for u in (r2[0], r2[2], r2[3], r2[4]):
        assert _joined(env, u) == expected2[u], f"round 2: sent {u}"
    _drain(paths)
    saved = sorted(_sessions(env) - set(ulids))
    assert sorted(_joined(env, s) for s in saved) == sorted(
        [expected[ulids[1]], expected[ulids[3]], expected2[r2[1]]]), f"round 2: one more saved: {saved}"
    assert store.outbox_ulids(paths) == set()


# --- #1078: the wait messages name the ID that is missing ----------------------------------------


@pytest.mark.parametrize("listed", [False, True])
def test_files_record_without_file_ids_before_the_copies_waits_and_says_file_id(env, monkeypatch, listed):
    """#1078: a files record from an earlier round, and this round's pre-copy look carries no file
    IDs (FAKE_RCLONE_NO_FILE_ID). The entry is not sent: it stays in the outbox, the bytes on Drive
    stay as they were, nothing is purged or saved, and the message says 「檔案 ID」, not 「資料夾 ID」.
    Both branches: the directed look (default) and the listed one (DIRECTED_BATCH_MAX = 0).
    Mutation: `_identity_kind` answers ("folder", None) for a files record -> the entry is sent (red)."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    md_before = (_drive_folder(env, ulid) / "session.md").read_bytes()
    _update_session(paths, env, ulid, "第二版", data_of(3))
    _files_record(paths, ulid)
    if listed:
        monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert left == [ulid], f"#1078：送出前拿不到檔案 ID，這筆等：{left}"
    assert ulid in store.outbox_ulids(paths), "#1078：留在 outbox"
    assert (_drive_folder(env, ulid) / "session.md").read_bytes() == md_before, "#1078：Drive 上的 bytes 不變"
    assert _joined(env, ulid) == data_of(2), "#1078：Drive 上仍是上一版"
    assert not any("purge" in c for c in _calls(env)), "#1078：不 purge"
    assert _sessions(env) == {ulid}, "#1078：不另存"
    assert any(f"{ulid} 拿不到檔案 ID" in s for s in said), f"#1078：訊息寫檔案 ID：{said}"
    assert not any("資料夾 ID" in s for s in said), f"#1078：缺的不是資料夾 ID：{said}"


def test_pre_copy_without_folder_id_says_folder_id(env, monkeypatch):
    """#1078: no record, and the pre-copy look carries no folder ID (FAKE_RCLONE_NO_DIR_ID=all): the
    entry waits, and the message says 「資料夾 ID」. The other branch of the same message: the one
    above pins 「檔案 ID」, so between them the two wordings cannot be swapped unnoticed."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _update_session(paths, env, ulid, "第二版", data_of(3))
    # no file IDs either, so the entry is a folder-ID entry (the file IDs would be used otherwise)
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")
    monkeypatch.setenv("FAKE_RCLONE_NO_DIR_ID", "all")
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert left == [ulid], f"#1078：送出前拿不到資料夾 ID，這筆等：{left}"
    assert _joined(env, ulid) == data_of(2), "#1078：Drive 上仍是上一版"
    assert any(f"{ulid} 拿不到資料夾 ID" in s for s in said), f"#1078：訊息寫資料夾 ID：{said}"
    assert not any("檔案 ID" in s for s in said), f"#1078：沒有檔案 ID 的記錄，不該說檔案 ID：{said}"


def test_confirmation_without_folder_id_says_folder_id(env, monkeypatch):
    """#1078: a folder-ID entry whose folder ID is missing at the confirmation: the message says
    「確認時拿不到資料夾 ID」, the copies are not purged, nothing is saved, the entry stays."""
    paths = store.Paths.from_env()
    ulid = _confirmed(paths)
    _update_session(paths, env, ulid, "第二版")
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")         # a folder-ID entry, as above
    _at_copy_point(monkeypatch, "after_md", lambda: monkeypatch.setenv("FAKE_RCLONE_NO_DIR_ID", "all"))
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert left == [ulid], f"#1078：確認時拿不到資料夾 ID，留在 outbox：{left}"
    assert ulid in store.outbox_ulids(paths)
    assert _drive_folder(env, ulid).is_dir() and _sessions(env) == {ulid}, "#1078：不 purge、不另存"
    assert any(f"{ulid} 確認時拿不到資料夾 ID" in s for s in said), f"#1078：訊息寫資料夾 ID：{said}"
    assert not any("確認時拿不到檔案 ID" in s for s in said), said


# --- #1078 r2: the ID-changed messages say which ID changed -------------------------------------


@pytest.mark.parametrize("identity,word", [({"session.md": "S#1"}, "檔案 ID"), ("I1", "資料夾 ID")])
def test_recreated_check_names_the_id_kind_it_compares(monkeypatch, identity, word):
    """#1078 r2: the 「ID 變了，但直接查還有…」 line says 檔案 ID for a file-ID table and 資料夾 ID for a
    folder ID. A foreign file keeps the folder alive, so this is the line that is said.
    Mutation: the line fixed to 「資料夾 ID」 -> the file case is red."""
    said: list[str] = []
    monkeypatch.setattr(store, "_directed_look",
                        lambda drive, u: store._Look(True, {"session.md": "S#1", "foreign.txt": "F#1"}))
    assert store._recreated_by_us(None, "X", {"session.md"}, said.append, identity=identity) is False
    assert any(f"X：{word} 變了，但直接查還有" in s for s in said), said


@pytest.mark.parametrize("identity,word", [({"session.md": "S#1"}, "檔案 ID"), ("I1", "資料夾 ID")])
def test_recreated_check_names_the_id_kind_when_the_look_says_why(monkeypatch, identity, word):
    """#1078 r2: the 「ID 變了，{why}」 line (here: the directed look finds the folder empty) names the
    same kind of ID as the one that changed. Mutation: fixed to 「資料夾 ID」 -> the file case is red."""
    said: list[str] = []
    monkeypatch.setattr(store, "_directed_look", lambda drive, u: store._Look(True, {}))
    assert store._recreated_by_us(None, "X", {"session.md"}, said.append, identity=identity) is False
    assert any(f"X：{word} 變了，直接查是空的" in s for s in said), said
