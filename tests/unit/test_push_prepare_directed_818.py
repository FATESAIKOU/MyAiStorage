import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#818 (PR-3 of #787): the two checks before the copies are directed for a small update round.

Design: `docs/design-notes/787-push-outbox-directed-list.md` (v8), §6 C-3, C-4, C-6, C-9(c),
C-13 and §8's PR-3 row. Every count is the fake rclone's `calls.log`/`copies.log`; nothing
here touches a real Drive.

C-13 - `_prepare_updates` branches on **this round's number of updates** U:
  * U <= `DIRECTED_BATCH_MAX` (16): each update gets two directed looks (the existence check
    and the state right before the copies) and `ids_before` is the round's one
    `drive.folder_ids()`; no whole listing for this stage.
  * U > 16: `main`'s two whole listings stay, and `ids_before` comes from their `.ids`
    (`_ids_of` fills in only what the listing did not carry).
C-4 - the directed stage reads the same five answers a whole listing plus a look used to:
  the folder is there, it holds no `session.md` (orphans), it is not there while `sessions/`
  is, `sessions/` is not there at all (N12: not a deletion), and a look that failed.
C-9(c) - the confirmation's own branch counts `len(entries)` N, so one round can be directed
  before the copies and whole at the confirmation (or the other way round).
"""

import json
import shutil
from pathlib import Path

import pytest

from agora import lease, publish, store
from test_segment_write import (FAKE, _drive_folder, _drive_names, _log, _stage,  # noqa: F401
                                _update_session, data_of, env)
from test_push_confirm_directed_817 import _calls, _flat, _looks, _whole  # noqa: F401


def _session_copy_count(env: Path, ulid: str) -> int:
    """How many times this session's `session.md` was really copied up (copies.log)."""
    return sum(1 for row in _log(env, "copies.log")
               for f in row["files"] if f["name"] == f"{ulid}/session.md")


def _on_drive(env: Path, ulid: str) -> dict[str, str]:
    folder = _drive_folder(env, ulid)
    return {p.name: p.read_text(encoding="utf-8") for p in folder.glob("session.md")}


def _confirmed_update(env, paths, *, data=None) -> str:
    """A session confirmed on Drive, then a `.update` of it waiting in the outbox."""
    ulid, _ = _stage(paths, data_of(1), "第一版")
    assert store.upload_batch(store.Drive(paths), paths) == []
    _update_session(paths, env, ulid, "第二版", data_of(1) if data is None else data)
    return ulid


# --- C-13: the branch, at and over K ------------------------------------------------------------


def test_c13_updates_at_k_use_directed_looks(env, monkeypatch):
    """C-13 (U <= K): U updates cost 2 looks each, and the pre-copy stage makes no whole listing.

    #1069 C-3: the folder IDs now come from the directed looks' file IDs, so the round makes no
    `--dirs-only` call at all (it used to read them once before the copies and once after).

    With K lowered to 2 and 2 updates this is the closed end of the boundary - a judgement
    written as `count < K` turns it red. The round's looks are 2U (pre-copy) + N (the
    confirmation, still directed because N = 2 <= K): 6."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ids = [_stage(paths, data_of(1), "第一版")[0] for _ in range(2)]
    assert store.upload_batch(store.Drive(paths), paths) == []
    for ulid in ids:
        _update_session(paths, env, ulid, "第二版", data_of(1))
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert _whole(made) == [], f"U <= K 的送出前不做整庫列表：{made}"
    assert sum(len(_looks(made, u)) for u in ids) == 2 * len(ids) + len(ids), \
        f"送出前 2 次、確認 1 次，每筆 update：{made}"
    assert len(_flat(made)) == 0, f"#1069 C-3：檔案 ID 由定向查詢帶回，不再有 --dirs-only 一層列表：{made}"
    assert store.outbox_ulids(paths) == set()


def test_c13_updates_over_k_keep_the_two_whole_listings(env, monkeypatch):
    """C-13 (U > K): one update past K and that stage is `main`'s two whole listings again.

    With K lowered to 2 and 3 updates the round makes those two plus the confirmation's one
    (N = 3 > K), takes `ids_before` from the listing's `.ids` (no `--dirs-only`), and asks no
    directed look about any update."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ids = [_stage(paths, data_of(1), "第一版")[0] for _ in range(3)]
    assert store.upload_batch(store.Drive(paths), paths) == []
    for ulid in ids:
        _update_session(paths, env, ulid, "第二版", data_of(1))
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_whole(made)) == 3, f"送出前 2 次、確認 1 次整庫列表：{made}"
    assert not [c for c in made
                if "lsjson" in c and any(f"gdrive:sessions/{u}" in c for u in ids)], \
        f"U > K 這一支不對 update 做定向查詢：{made}"
    assert _flat(made) == [], f"ID 由 listing 的 .ids 來：{made}"
    assert store.outbox_ulids(paths) == set()


def test_c13_over_k_ids_fallback_is_one_flat_listing(env, monkeypatch):
    """C-13 (U > K): a listing without directory entries is filled in by exactly one
    `--dirs-only` per stage - not one call per update (that is what `_ids_of` is for).

    `FAKE_RCLONE_NO_DIR_ID=1` only drops the IDs from the recursive listing, so the > K
    branch pays its fallback while the ≤K one reads `folder_ids()` directly."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ids = [_stage(paths, data_of(1), "第一版")[0] for _ in range(3)]
    assert store.upload_batch(store.Drive(paths), paths) == []
    for ulid in ids:
        _update_session(paths, env, ulid, "第二版", data_of(1))
    monkeypatch.setenv("FAKE_RCLONE_NO_DIR_ID", "1")
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_flat(made)) == 2, f"送出前與確認各一次補查，不是每筆一次：{made}"
    assert len(_whole(made)) == 3, f"補查不換成整庫列表：{made}"
    assert store.outbox_ulids(paths) == set()


def test_c13_mixed_round_stages_differ(env):
    """C-9(c)/C-13: one round can be directed before the copies and whole at the confirmation.

    1 update + 16 new sessions = 17 entries: the pre-copy stage only has to ask about U = 1
    (2 looks, no listing), the confirmation has to ask about N = 17 (one whole listing).
    Whole round: W = 1, F = 1 (`ids_before`) and L = 2 - not 3 whole listings and not 0."""
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    fresh = [_stage(paths, data_of(1), "新的")[0] for _ in range(store.DIRECTED_BATCH_MAX)]
    assert len(store.outbox_ulids(paths)) == 17
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_whole(made)) == 1, f"混合回合整輪恰一次整庫列表（確認）：{made}"
    assert len(_flat(made)) == 0, f"#1069 C-3：檔案 ID 由定向查詢帶回，不再有一層列表：{made}"
    assert len(_looks(made, ulid)) == 2, f"送出前兩次定向 look，確認是整庫：{made}"
    assert not [c for c in made
                if "lsjson" in c and any(f"gdrive:sessions/{u}" in c for u in fresh)], \
        f"新 session 不需要問：{made}"
    assert store.outbox_ulids(paths) == set()


def test_c13_managed_update_adds_the_lease_look(env, monkeypatch):
    """C-13 (managed): the lease gate at `publish.refuse` makes the same directed look once
    more for a managed update, so a 1-update, 1-entry round is 3U + N = 4 looks, not 3.

    The extra one is not new work (`lease._look` asks the same question of the same folder);
    it is what a managed round pays, and the design's bound counts it."""
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    lease.mark_seen(paths, ulid)                 # managed: this machine has seen a lease
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert _whole(made) == [], made
    assert len(_looks(made, ulid)) == 4, f"送出前 2 次 ＋ 租約 1 次 ＋ 確認 1 次：{made}"
    assert len(_flat(made)) == 0, f"#1069 C-3：檔案 ID 由定向查詢帶回，不再有一層列表：{made}"
    assert store.outbox_ulids(paths) == set()


# --- C-4: the five answers, without a whole listing ---------------------------------------------


@pytest.mark.parametrize("state", ["alive", "no_session_md", "folder_gone", "no_sessions", "failed"])
def test_c4_update_states_without_whole_listing(env, monkeypatch, state):
    """C-4: the pre-copy stage reads the update with directed looks only, one state at a time.

    - alive               the round sends it and the confirmation takes it out of the outbox
    - no_session_md       the folder holds files but no session.md: what a broken purge left,
                          so the edit is rescued as a new session (never completed)
    - folder_gone         `sessions/` answers, this folder does not: a deletion to rescue
    - no_sessions         `sessions/` itself is not there: N12, not this session's deletion -
                          the copy re-creates it and there is no rescue
    - failed              a look that said nothing: it waits, and nothing is copied
    """
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    before = len(_calls(env))
    said: list[str] = []

    if state == "no_session_md":
        (_drive_folder(env, ulid) / "session.md").unlink()      # only the segments are left
    elif state == "folder_gone":
        shutil.rmtree(_drive_folder(env, ulid))
        monkeypatch.setenv("FAKE_RCLONE_NOT_FOUND_RC", "3")
    elif state == "no_sessions":
        shutil.rmtree(env / "agora" / "sessions")
    elif state == "failed":
        monkeypatch.setenv("FAKE_RCLONE_FAIL", ulid)            # only its own directed look

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)
    made = _calls(env)[before:]

    assert _whole(made) == [], f"這一支全程不做整庫列表：{made}"
    if state == "alive":
        assert left == [] and store.outbox_ulids(paths) == set()
        assert len(_looks(made, ulid)) == 3, f"存在檢查、copy 前、確認：{made}"
        assert len(_flat(made)) == 0, f"#1069 C-3：檔案 ID 由定向查詢帶回，不再有一層列表：{made}"
        assert "第二版" in (_drive_folder(env, ulid) / "session.md").read_text(encoding="utf-8")
    elif state == "no_session_md":
        assert left == [] and store.outbox_ulids(paths) == set()
        assert any("孤兒" in s for s in said), said
        assert any("已被別台刪除" in s for s in said), said
        assert "session.md" not in _drive_names(env, ulid), "孤兒資料夾不該被補完復活"
        sessions = {p.name for p in (env / "agora" / "sessions").iterdir()}
        assert sessions - {ulid} and ulid in sessions
    elif state == "folder_gone":
        assert any("已被別台刪除" in s for s in said), said
        assert left == [] and store.outbox_ulids(paths) == set()
        assert not _drive_folder(env, ulid).exists(), "被別台刪掉的資料夾不該被傳回去"
        (new_id,) = [p.name for p in (env / "agora" / "sessions").iterdir()]
        assert new_id != ulid
        assert _drive_folder(env, new_id).is_dir()
    elif state == "no_sessions":
        assert left == [] and store.outbox_ulids(paths) == set()
        assert not any("已被別台刪除" in s for s in said), said
        assert (env / "agora" / "sessions" / ulid / "session.md").is_file(), \
            "sessions/ 不在不是刪除：這一輪把資料夾建回來並送出"
        assert "第二版" in (
            env / "agora" / "sessions" / ulid / "session.md").read_text(encoding="utf-8")
    elif state == "failed":
        assert left == [ulid] and ulid in store.outbox_ulids(paths)
        assert any(f"存在檢查 {ulid}：直接查失敗" in s for s in said), said
        assert not [c for c in made if "copy" in c], f"看不到就什麼都不送：{made}"


def test_c4_no_sessions_root_is_not_a_delete(env, monkeypatch):
    """C-4 (N12): a Drive with no `sessions/` at all is not evidence that this session was
    deleted. No rescue, no purge: the copy re-creates `sessions/` and the folder, and the
    entry leaves the outbox the usual way.

    This is what the `remote is None` round of `main` always did; PR-3 is the first path that
    can tell the two apart, so the answer is pinned here."""
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    shutil.rmtree(env / "agora" / "sessions")
    rescued = []
    monkeypatch.setattr(store, "_rescue_deleted", lambda *a, **kw: rescued.append(a))
    said: list[str] = []

    assert store.upload_batch(store.Drive(paths), paths, warn=said.append) == []

    assert rescued == [], "sessions/ 不在不是這一筆被刪"
    assert not any("不在了" in s for s in said), said
    assert store.outbox_ulids(paths) == set()
    assert (env / "agora" / "sessions" / ulid / "session.md").is_file()


# --- C-3 / C-6 / C-12 through the new stage -----------------------------------------------------


def test_c3_ids_before_comes_from_one_flat_listing(env, monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: this one is the folder-ID fallback (C-7)
    """C-3/C-13: `ids_before` is one `lsjson gdrive:sessions --dirs-only`, read once for the
    round, and the folder record on disk carries the ID the copies were aimed at."""
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    records = []
    real_copy = store._copy_batch

    def look_record(drive, p, names, **kw):
        records.append(store._read_folder_record(p, ulid))
        return real_copy(drive, p, names, **kw)

    monkeypatch.setattr(store, "_copy_batch", look_record)
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_flat(made)) == 2, f"送出前的 ids_before 一次：{made}"
    assert records and records[0] and records[0]["folder_id"], records
    assert store._read_folder_record(paths, ulid) is None, "確認後記錄要拿掉"
    assert "第二版" in (_drive_folder(env, ulid) / "session.md").read_text(encoding="utf-8")


def test_c6_managed_update_with_a_newer_cloud_version_is_refused(env, monkeypatch):
    """C-6 through the directed stage: a managed update whose cloud version is not the one it
    was written over is refused as unverified and nothing is written - the same answer the
    whole-listing path gave, because the lease gate reads `{name: md5}` and not its source."""
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    lease.mark_seen(paths, ulid)                     # managed
    cloud = _drive_folder(env, ulid) / "session.md"
    cloud.write_text(cloud.read_text(encoding="utf-8") + "\ncloud-newer\n", encoding="utf-8")
    cloud_md5 = store.md5_file(cloud)
    publish.REFUSED.clear()
    before = len(_calls(env))
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    made = _calls(env)[before:]
    assert left == [ulid] and ulid in store.outbox_ulids(paths)
    assert publish.REFUSED.get(ulid) == "stale-base", publish.REFUSED
    assert not [c for c in made if "copy" in c], f"雲端較新：什麼都不寫：{made}"
    assert store.md5_file(cloud) == cloud_md5
    assert _whole(made) == [], made


def test_c12_pre_copy_look_lets_a_deadline_through(env, monkeypatch):
    """C-12 for the new stage: a look that ran out of the command's budget is not "not seen".

    `DeadlineExceeded` leaves `upload_batch` as itself (the `finally` still writes the
    result line), the entry stays, and no copy is attempted."""
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)

    def out_of_budget(self, looked_at, **kw):
        raise store.DeadlineExceeded("送出前檢查超過期限", op="列表")

    monkeypatch.setattr(store.Drive, "list_one", out_of_budget)

    with pytest.raises(store.DeadlineExceeded) as info:
        store.upload_batch(store.Drive(paths), paths)

    assert info.value.op == "列表"
    assert ulid in store.outbox_ulids(paths)
    results = _log(env, "state/publish-results.jsonl")
    assert any(row.get("id") == f"agora:{ulid}" and row.get("result") == "waiting"
               for row in results), results


def test_822_managed_pre_copy_look_failure_exits_8_with_unverified_marker(env, monkeypatch, capsys):
    """#822 低-1: when a managed update (with a seen mark) hits a failed pre-copy
    (stage two) look, `publish.unverified_if_seen` marks it unverified so push reports
    exit 8 and `agora-lease-unverified` instead of exit 2."""
    from agora import cli, lease
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    seen = lease.seen_path(paths, ulid)
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text("seen\n", encoding="utf-8")
    publish.REFUSED.clear()
    real_look = store._confirmation_look
    calls: list[str] = []

    def fail_on_stage_two(drive, looked_at):
        calls.append(looked_at)
        if len(calls) == 2:
            return store._Look(there=None, files={}, error=store.StoreError("stage two boom"))
        return real_look(drive, looked_at)

    monkeypatch.setattr(store, "_confirmation_look", fail_on_stage_two)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 8, f"預期 exit 8（unverified），實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" in err, err
    assert len(calls) == 2, f"應在第二次 _confirmation_look（copy 前）失敗：{calls}"
    assert publish.REFUSED.get(ulid) == "unverified", publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_969_managed_stage_one_sessions_verdict_unknown_exits_8(env, monkeypatch, capsys):
    """#969: stage one folder missing + `_sessions_verdict` unknown on a managed update
    (with a seen mark) must call `publish.unverified_if_seen` (exit 8 / agora-lease-unverified)."""
    from agora import cli, lease
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    seen = lease.seen_path(paths, ulid)
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text("seen\n", encoding="utf-8")
    publish.REFUSED.clear()
    calls: list[str] = []

    def gone_on_stage_one(drive, looked_at):
        calls.append(looked_at)
        return store._Look(there=False, files={})

    monkeypatch.setattr(store, "_confirmation_look", gone_on_stage_one)
    monkeypatch.setattr(store, "_sessions_verdict", lambda drive: "unknown")

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 8, f"預期 exit 8（unverified），實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" in err, err
    assert len(calls) == 1, f"應在第一次 _confirmation_look（stage one）觸發：{calls}"
    assert publish.REFUSED.get(ulid) == "unverified", publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_969_managed_pre_copy_sessions_verdict_unknown_exits_8(env, monkeypatch, capsys):
    """#969: pre-copy folder missing + `_sessions_verdict` unknown on a managed update
    (with a seen mark) must call `publish.unverified_if_seen` (exit 8 / agora-lease-unverified)."""
    from agora import cli, lease
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    seen = lease.seen_path(paths, ulid)
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text("seen\n", encoding="utf-8")
    publish.REFUSED.clear()
    real_look = store._confirmation_look
    calls: list[str] = []

    def gone_on_stage_two(drive, looked_at):
        calls.append(looked_at)
        if len(calls) == 2:
            return store._Look(there=False, files={})
        return real_look(drive, looked_at)

    monkeypatch.setattr(store, "_confirmation_look", gone_on_stage_two)
    monkeypatch.setattr(store, "_sessions_verdict", lambda drive: "unknown")

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 8, f"預期 exit 8（unverified），實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" in err, err
    assert len(calls) == 2, f"應在第二次 _confirmation_look（copy 前）觸發：{calls}"
    assert publish.REFUSED.get(ulid) == "unverified", publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_969_unseen_stage_one_sessions_verdict_unknown_exits_2(env, monkeypatch, capsys):
    """#971: reverse case for #969 stage one — without a seen mark, exit 2 and not marked."""
    from agora import cli
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    publish.REFUSED.clear()
    calls: list[str] = []

    def gone_on_stage_one(drive, looked_at):
        calls.append(looked_at)
        return store._Look(there=False, files={})

    monkeypatch.setattr(store, "_confirmation_look", gone_on_stage_one)
    monkeypatch.setattr(store, "_sessions_verdict", lambda drive: "unknown")

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 2, f"預期 exit 2，實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" not in err, err
    assert len(calls) == 1, f"應在第一次 _confirmation_look（stage one）觸發：{calls}"
    assert ulid not in publish.REFUSED, publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_969_unseen_pre_copy_sessions_verdict_unknown_exits_2(env, monkeypatch, capsys):
    """#971: reverse case for #969 pre-copy — without a seen mark, exit 2 and not marked."""
    from agora import cli
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    publish.REFUSED.clear()
    real_look = store._confirmation_look
    calls: list[str] = []

    def gone_on_stage_two(drive, looked_at):
        calls.append(looked_at)
        if len(calls) == 2:
            return store._Look(there=False, files={})
        return real_look(drive, looked_at)

    monkeypatch.setattr(store, "_confirmation_look", gone_on_stage_two)
    monkeypatch.setattr(store, "_sessions_verdict", lambda drive: "unknown")

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 2, f"預期 exit 2，實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" not in err, err
    assert len(calls) == 2, f"應在第二次 _confirmation_look（copy 前）觸發：{calls}"
    assert ulid not in publish.REFUSED, publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_971_whole_listing_really_gone_false_managed_exits_8(env, monkeypatch, capsys):
    """#971 (a): whole-listing path where `really_gone` returns False on a managed update
    (with a seen mark) must call `publish.unverified_if_seen` (exit 8 / agora-lease-unverified)."""
    from agora import cli, lease
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    seen = lease.seen_path(paths, ulid)
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text("seen\n", encoding="utf-8")
    publish.REFUSED.clear()

    monkeypatch.setattr(store, "directed_batch", lambda n: False)
    monkeypatch.setattr(store, "_listing_with_md5", lambda drive: {})
    monkeypatch.setattr(store, "really_gone", lambda drive, u, say: False)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 8, f"預期 exit 8（unverified），實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" in err, err
    assert publish.REFUSED.get(ulid) == "unverified", publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_971_whole_listing_really_gone_false_unseen_exits_2(env, monkeypatch, capsys):
    """#971 (a): reverse case — without a seen mark, exit 2 and not marked."""
    from agora import cli
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    publish.REFUSED.clear()

    monkeypatch.setattr(store, "directed_batch", lambda n: False)
    monkeypatch.setattr(store, "_listing_with_md5", lambda drive: {})
    monkeypatch.setattr(store, "really_gone", lambda drive, u, say: False)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 2, f"預期 exit 2，實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" not in err, err
    assert ulid not in publish.REFUSED, publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_971_whole_listing_stage_two_really_gone_false_managed_exits_8(env, monkeypatch, capsys):
    """#971: whole-listing stage two `really_gone` False with a seen mark must exit 8."""
    from agora import cli, lease
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    seen = lease.seen_path(paths, ulid)
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text("seen\n", encoding="utf-8")
    publish.REFUSED.clear()
    real_listing = store._listing_with_md5
    calls: list[int] = []

    def missing_on_second(drive):
        calls.append(1)
        if len(calls) == 2:
            return {}
        return real_listing(drive)

    monkeypatch.setattr(store, "directed_batch", lambda n: False)
    monkeypatch.setattr(store, "_listing_with_md5", missing_on_second)
    monkeypatch.setattr(store, "really_gone", lambda drive, u, say: False)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 8, f"預期 exit 8（unverified），實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" in err, err
    assert len(calls) == 2, calls
    assert publish.REFUSED.get(ulid) == "unverified", publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_971_whole_listing_stage_two_really_gone_false_unseen_exits_2(env, monkeypatch, capsys):
    """#971: reverse case — whole-listing stage two `really_gone` False without a seen mark exits 2."""
    from agora import cli
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    publish.REFUSED.clear()
    real_listing = store._listing_with_md5
    calls: list[int] = []

    def missing_on_second(drive):
        calls.append(1)
        if len(calls) == 2:
            return {}
        return real_listing(drive)

    monkeypatch.setattr(store, "directed_batch", lambda n: False)
    monkeypatch.setattr(store, "_listing_with_md5", missing_on_second)
    monkeypatch.setattr(store, "really_gone", lambda drive, u, say: False)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 2, f"預期 exit 2，實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" not in err, err
    assert len(calls) == 2, calls
    assert ulid not in publish.REFUSED, publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_971_directed_stage_one_empty_managed_exits_8(env, monkeypatch, capsys):
    """#971: directed stage one `state == 'empty'` with a seen mark must exit 8."""
    from agora import cli, lease
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    seen = lease.seen_path(paths, ulid)
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text("seen\n", encoding="utf-8")
    publish.REFUSED.clear()
    calls: list[str] = []

    def empty_on_stage_one(drive, looked_at):
        calls.append(looked_at)
        return store._Look(there=True, files={})

    monkeypatch.setattr(store, "_confirmation_look", empty_on_stage_one)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 8, f"預期 exit 8（unverified），實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" in err, err
    assert len(calls) == 1, calls
    assert publish.REFUSED.get(ulid) == "unverified", publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_971_directed_stage_one_empty_unseen_exits_2(env, monkeypatch, capsys):
    """#971: reverse case — directed stage one `state == 'empty'` without a seen mark exits 2."""
    from agora import cli
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    publish.REFUSED.clear()
    calls: list[str] = []

    def empty_on_stage_one(drive, looked_at):
        calls.append(looked_at)
        return store._Look(there=True, files={})

    monkeypatch.setattr(store, "_confirmation_look", empty_on_stage_one)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 2, f"預期 exit 2，實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" not in err, err
    assert len(calls) == 1, calls
    assert ulid not in publish.REFUSED, publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_971_directed_stage_two_empty_managed_exits_8(env, monkeypatch, capsys):
    """#971: directed stage two `state == 'empty'` with a seen mark must exit 8."""
    from agora import cli, lease
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    seen = lease.seen_path(paths, ulid)
    seen.parent.mkdir(parents=True, exist_ok=True)
    seen.write_text("seen\n", encoding="utf-8")
    publish.REFUSED.clear()
    real_look = store._confirmation_look
    calls: list[str] = []

    def empty_on_stage_two(drive, looked_at):
        calls.append(looked_at)
        if len(calls) == 2:
            return store._Look(there=True, files={})
        return real_look(drive, looked_at)

    monkeypatch.setattr(store, "_confirmation_look", empty_on_stage_two)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 8, f"預期 exit 8（unverified），實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" in err, err
    assert len(calls) == 2, calls
    assert publish.REFUSED.get(ulid) == "unverified", publish.REFUSED
    assert ulid in store.outbox_ulids(paths)


def test_971_directed_stage_two_empty_unseen_exits_2(env, monkeypatch, capsys):
    """#971: reverse case — directed stage two `state == 'empty'` without a seen mark exits 2."""
    from agora import cli
    paths = store.Paths.from_env()
    ulid = _confirmed_update(env, paths)
    publish.REFUSED.clear()
    real_look = store._confirmation_look
    calls: list[str] = []

    def empty_on_stage_two(drive, looked_at):
        calls.append(looked_at)
        if len(calls) == 2:
            return store._Look(there=True, files={})
        return real_look(drive, looked_at)

    monkeypatch.setattr(store, "_confirmation_look", empty_on_stage_two)

    rc = cli.main(["push", "session", f"agora:{ulid}"])
    err = capsys.readouterr().err

    assert rc == 2, f"預期 exit 2，實際 {rc}；stderr={err}"
    assert f"agora-lease-unverified agora:{ulid}" not in err, err
    assert len(calls) == 2, calls
    assert ulid not in publish.REFUSED, publish.REFUSED
    assert ulid in store.outbox_ulids(paths)
