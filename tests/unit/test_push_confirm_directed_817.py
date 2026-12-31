import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#817 (PR-2 of #787): the confirmation is directed, and the folder IDs stay a flat listing.

C-2 - after the copies, each entry still in the round gets one `drive.list_one` look, no
recursive listing; H1 (the sent session.md md5 is what Drive has) still decides whether it
leaves the outbox.
C-2(a)~(d) - that look has its own 60-second budget, brings the ModTimes the cleanup dates
segments by, fails entry by entry, and says「資料夾不在 Drive 上」when it saw the folder gone.
C-3 - the `ids_after` of a ≤K update round comes from the round's one
`lsjson gdrive:sessions --dirs-only` (`drive.folder_ids()`); a directed look cannot read a
folder's own ID (w4's `--stat` probe proved it is not there), and none is invented here.
C-6 - none of this adds a way to overwrite a newer cloud version: the answer to "the cloud
has a newer version" is the same from the whole listing and from the directed look.
C-9~C-13 - the batch-size branch (design v4): `store.DIRECTED_BATCH_MAX` (16) and
`store.directed_batch()`; the confirmation is directed up to and including K and is `main`'s
one whole listing above it (whose ModTimes and `.ids` feed the same cleanup and #164 checks);
a `DeadlineExceeded` goes straight through both look wrappers; C-13 (the pre-copy stages'
own branch) belongs to PR-3 and is only asserted at the judgement here.

Every call is the fake rclone (`tests/fakes/fake_rclone.py`); counts come from its
`calls.log`/`copies.log`. The design is `docs/design-notes/787-push-outbox-directed-list.md`
(v4), §6 C-2/C-3/C-6 and §6.1 C-9~C-13, §8 PR-2.
"""

import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from agora import cache, lease, publish, store
from test_segment_write import (FAKE, _drive_folder, _drive_names, _log, _stage,  # noqa: F401
                                _update_session, data_of, env)


def _calls(env: Path) -> list[list[str]]:
    log = env.parent / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _whole(calls: list[list[str]]) -> list[list[str]]:
    """The recursive listing of every session folder (the one the confirmation no longer does)."""
    return [c for c in calls if "lsjson" in c and "-R" in c]


def _flat(calls: list[list[str]]) -> list[list[str]]:
    """`folder_ids()`: one level of `sessions/`, no `-R`."""
    return [c for c in calls
            if "lsjson" in c and "--dirs-only" in c and any(a.endswith("gdrive:sessions") for a in c)]


def _looks(calls: list[list[str]], ulid: str) -> list[list[str]]:
    return [c for c in calls if "lsjson" in c and f"gdrive:sessions/{ulid}" in c]


def _confirm_stage(calls: list[list[str]]) -> list[list[str]]:
    """The calls a round makes after its copies - that is the confirmation stage (C-2/C-11).

    Assertions about what the confirmation asks are counted here, not over the whole round:
    what the stages *before* the copies do is decided by the number of updates (C-9(c), C-13)
    and is PR-3's to change."""
    last = max((n for n, c in enumerate(calls) if "copy" in c), default=-1)
    return calls[last + 1:]


# --- C-2 ----------------------------------------------------------------------------------------


def test_c2_confirmation_is_directed_and_keeps_md5_gate(env, monkeypatch):
    """C-2: the confirmation is one directed look per entry and the H1 md5 gate is unchanged.

    Another machine replaces session.md while our copy is on its way: the confirmation's
    `list_one` is the only thing that sees it, the entry stays in the outbox with the
    existing words, and no recursive listing is made to answer it."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2), "第一版")
    assert store.upload_batch(store.Drive(paths), paths) == []
    _update_session(paths, env, ulid, "第二版")
    real_copy = store._copy_batch

    def corrupt_after_copy(drive, p, names, **kw):
        real_copy(drive, p, names, **kw)
        if any(n.endswith("/session.md") for n in names):
            (_drive_folder(env, ulid) / "session.md").write_text(
                "corrupted-by-someone-else", encoding="utf-8")

    monkeypatch.setattr(store, "_copy_batch", corrupt_after_copy)
    before = len(_calls(env))
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    made = _calls(env)[before:]
    assert left == [ulid] and ulid in store.outbox_ulids(paths)
    assert len(_looks(made, ulid)) == 3, f"送出前 2 次、確認 1 次定向查詢：{made}"
    assert len(_whole(made)) == 0, f"C-13 之後 update 回合 0 次整庫列表：{made}"
    assert any(f"{ulid} Drive 的 md5 與本機不符（session.md 或 raw），留在 outbox" in s
               for s in said), said
    assert (_drive_folder(env, ulid) / "session.md").read_text(encoding="utf-8") == \
        "corrupted-by-someone-else", "另一台寫上去的版本不該被我們蓋掉"


# --- C-3 ----------------------------------------------------------------------------------------


def test_c3_update_confirmation_uses_one_flat_listing(env):
    """C-3: an update round takes the IDs from one `--dirs-only` call (the spec's source),
    makes no `--stat` call, and invents no `folder_id_of`; a round without an update
    makes no flat listing at all."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    before = len(_calls(env))
    assert store.upload_batch(store.Drive(paths), paths) == []
    made = _calls(env)[before:]
    assert _flat(made) == [], f"沒有 update 的回合 0 次一層列表：{made}"
    _update_session(paths, env, ulid, "第二版")
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_flat(made)) == 0, f"#1069 C-3：檔案 ID 由定向查詢帶回，不再有一層列表：{made}"
    assert len(_whole(made)) == 0, f"C-13 之後 update 回合 0 次整庫列表：{made}"
    assert not any("--stat" in c for c in made), f"不呼叫 --stat：{made}"
    assert not hasattr(store, "folder_id_of"), "不新增 folder_id_of"


def test_c3_confirmation_without_ids_does_not_confirm(env, monkeypatch):
    monkeypatch.setenv("FAKE_RCLONE_NO_FILE_ID", "1")   # #1069: the folder-ID fallback is what this reads (C-7)
    """C-3 fail closed: the copy went up but the confirmation cannot read a folder ID.
    Whether the folder was purged meanwhile is then unknown, so nothing leaves the outbox
    and the reason is said - and no whole listing is made to work around it.

    PR-3 (C-13): the pre-copy `ids_before` reads the same flat listing, so the failure is
    pinned on the *second* call - that is the confirmation's; the first one is the round's
    `ids_before` and has to succeed for the copies to happen at all."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    _update_session(paths, env, ulid, "第二版")

    real_ids = store.Drive.folder_ids
    seen = {"n": 0}

    def unreadable(self):
        seen["n"] += 1
        if seen["n"] >= 2:
            raise store.StoreError("--dirs-only 讀不懂")
        return real_ids(self)

    monkeypatch.setattr(store.Drive, "folder_ids", unreadable)
    before = len(_calls(env))
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    made = _calls(env)[before:]
    assert left == [ulid] and ulid in store.outbox_ulids(paths)
    assert seen["n"] == 2, f"送出前一次、確認一次：{seen}"
    assert len(_whole(made)) == 0, f"確認不該退回整庫列表：{made}"
    assert len(_looks(made, ulid)) == 3, f"送出前 2 次與確認那一次定向查詢：{made}"
    assert any("讀資料夾 ID 失敗" in s for s in said), said
    assert any("確認時拿不到資料夾 ID" in s for s in said), said
    # The copy itself did go up; what is missing is the ID that would make it a success.
    assert "第二版" in (_drive_folder(env, ulid) / "session.md").read_text(encoding="utf-8")


# --- C-6 ----------------------------------------------------------------------------------------


def test_c6_cloud_newer_same_answer_directed_and_whole(env, monkeypatch):
    """C-6: a newer cloud version is never overwritten, and the answer does not depend on
    whether the version came from a whole listing or a directed look.

    A managed update (a lease is on Drive) whose session.md is not the base it was written
    over is refused as unverified in this round: no copy, the entry stays, Drive keeps the
    other machine's version. `publish.refuse` gives the same code for the entry a whole
    listing carried and for the one only the directed look can see (`listed=None`)."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2), "第一版")
    assert store.upload_batch(store.Drive(paths), paths) == []
    _update_session(paths, env, ulid, "第二版")
    # another machine holds a lease (a malformed one: unknown, never free - #695 C-7) and
    # has published a newer version of the session
    cloud = _drive_folder(env, ulid) / "session.md"
    (_drive_folder(env, ulid) / lease.LEASE_FILE).write_text(
        json.dumps({"holder": "other", "expires_at": "2099-01-01T00:00:00Z"}), encoding="utf-8")
    cloud.write_text(cloud.read_text(encoding="utf-8") + "\ncloud-newer\n", encoding="utf-8")
    cloud_md5 = store.md5_file(cloud)
    before = len(_calls(env))
    publish.REFUSED.clear()
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    made = _calls(env)[before:]
    assert left == [ulid] and ulid in store.outbox_ulids(paths)
    assert publish.REFUSED.get(ulid) == "unverified", publish.REFUSED
    assert not [c for c in made if "copy" in c], f"newer cloud: nothing is written: {made}"
    assert store.md5_file(cloud) == cloud_md5 and "cloud-newer" in cloud.read_text(encoding="utf-8")

    # The same state, asked from the two sources the gate accepts: the entry a whole
    # listing carried, and `None` (the directed look `lease._look` makes itself).
    drive = store.Drive(paths)
    whole = drive.list_sessions_with_ids()
    assert ulid in whole
    assert publish.refuse(drive, paths, [(ulid, whole.get(ulid))], set()) == {ulid: "unverified"}
    assert publish.refuse(drive, paths, [(ulid, None)], set()) == {ulid: "unverified"}
    assert store.md5_file(cloud) == cloud_md5


# --- C-2(a): the confirmation look has its own budget ------------------------------------------


def _slow_look(monkeypatch, ulid: str, seconds: int) -> None:
    """Make one `lsjson gdrive:sessions/<ULID>` (the confirmation look) take `seconds`."""
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", f"sessions/{ulid}")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", str(seconds))
    monkeypatch.setenv("FAKE_RCLONE_DELAY_COUNT", "1")


def test_c2_slow_but_successful_look_still_confirms(env, monkeypatch):
    """C-2(a): the confirmation look may take its own 60 seconds; the sync budget is not it.

    A 3-second look with `AGORA_LOOK_TIMEOUT_SECONDS=1` (the speculative look's cap) still
    confirms: the entry leaves the outbox, Drive keeps exactly what was sent, there is one
    look and no second copy."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    sent_md5 = store.md5_file(paths.outbox / ulid / "session.md")
    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "1")
    _slow_look(monkeypatch, ulid, 3)
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_looks(made, ulid)) == 1, f"確認恰一次定向查詢：{made}"
    assert ulid not in store.outbox_ulids(paths)
    assert store.md5_file(_drive_folder(env, ulid) / "session.md") == sent_md5
    sessions_sent = [row for row in _log(env, "copies.log")
                     if any(f["name"].endswith("/session.md") for f in row["files"])]
    assert len(sessions_sent) == 1, f"沒有第二次 copy：{sessions_sent}"


def test_c2_look_over_its_own_cap_waits(env, monkeypatch):
    """C-2(a) fail closed: with `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS=1`, a 3-second look is
    a look that said nothing; the entry stays and the existing words are said."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    sent_md5 = store.md5_file(paths.outbox / ulid / "session.md")
    monkeypatch.setenv("AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS", "1")
    _slow_look(monkeypatch, ulid, 3)
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert left == [ulid] and ulid in store.outbox_ulids(paths)
    assert any(f"{ulid} 沒能確認，留在 outbox 下一輪再試" in s and "超過 1 秒" in s
               for s in said), said
    # the copy did land; only the confirmation gave up
    assert store.md5_file(_drive_folder(env, ulid) / "session.md") == sent_md5


def test_c2_bad_confirm_look_timeout_is_a_setting_error(env, monkeypatch):
    """C-2(a): a bad `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS` is a setting error, not "not seen"."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    monkeypatch.setenv("AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS", "abc")

    with pytest.raises(store.StoreError) as info:
        store.upload_batch(store.Drive(paths), paths)

    assert "AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS" in str(info.value)
    assert (paths.outbox / ulid).is_dir(), "設定錯不是「這筆沒了」"


# --- C-2(b): the cleanup's ModTimes come from the confirmation look ----------------------------


def _old_orphan(env: Path, ulid: str, age: float) -> str:
    name = "seg-0099-0000-aaaaaaaaaaaa.part"
    folder = _drive_folder(env, ulid)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(b"o")
    old = time.time() - age
    os.utime(folder / name, (old, old))
    return name


def test_c2_new_session_round_cleans_an_old_orphan(env):
    """C-2(b): a new-session round (no `.update`) dates the segments from its own
    confirmation look, so an orphan past the grace period goes in one batch delete."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    orphan = _old_orphan(env, ulid, 7200)
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert orphan not in _drive_names(env, ulid)
    assert len([c for c in made if "delete" in c]) == 1, f"一次批次刪除：{made}"
    assert "session.md" in _drive_names(env, ulid)


def test_c2_new_session_round_keeps_a_fresh_orphan(env):
    """C-2(b): inside `AGORA_RAW_ORPHAN_GRACE` it is another machine's, not ours to remove."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    orphan = _old_orphan(env, ulid, 1)
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert orphan in _drive_names(env, ulid), "寬限期內不刪"
    assert not [c for c in made if "delete" in c], f"沒有東西要刪就不發 delete：{made}"


def test_c2_list_one_carries_modtimes(env):
    """C-2(b) shape: `list_one` is still the `{name: md5}` dict, and `.mtimes` has the dates."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(1))
    assert store.upload_batch(store.Drive(paths), paths) == []

    files = store.Drive(paths).list_one(ulid)

    assert isinstance(files, dict) and files == dict(files)
    assert "session.md" in files.mtimes
    assert files["session.md"] == store.md5_file(_drive_folder(env, ulid) / "session.md")


# --- C-2(c): one failed look does not stop the other entry -------------------------------------


def test_c2_one_failed_look_does_not_stop_the_other_entry(env, monkeypatch):
    """C-2(c): two new sessions, one look fails - that one waits, the other still leaves."""
    paths = store.Paths.from_env()
    bad, _ = _stage(paths, data_of(1), "會被查失敗的")
    good, _ = _stage(paths, data_of(1), "照常確認的")
    real = store.Drive.list_one

    def one_fails(self, looked_at, **kw):
        if looked_at == bad:
            raise store.StoreError("rclone lsjson 失敗（rc=1）：injected", returncode=1)
        return real(self, looked_at, **kw)

    monkeypatch.setattr(store.Drive, "list_one", one_fails)
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert left == [bad], f"只有那一筆等下一輪：{left}"
    assert bad in store.outbox_ulids(paths)
    assert good not in store.outbox_ulids(paths), "另一筆照常離開 outbox"
    assert any(f"{bad} 沒能確認" in s for s in said), said
    assert (_drive_folder(env, good) / "session.md").is_file()


# --- C-2(d): a folder that is not there says so ------------------------------------------------


def test_c2_folder_absent_says_so(env, monkeypatch):
    """C-2(d): a confirmation look that finds the folder gone is not an md5 mismatch; it
    stays in the outbox (fail closed) with words that say what was seen."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(1))
    real_copy = store._copy_batch

    def copy_then_vanish(drive, p, names, **kw):
        real_copy(drive, p, names, **kw)
        if any(n.endswith("/session.md") for n in names):
            shutil.rmtree(_drive_folder(env, ulid))

    monkeypatch.setattr(store, "_copy_batch", copy_then_vanish)
    monkeypatch.setenv("FAKE_RCLONE_NOT_FOUND_RC", "3")
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert left == [ulid] and ulid in store.outbox_ulids(paths)
    assert any(f"{ulid} 的資料夾不在 Drive 上" in s for s in said), said
    assert not any("Drive 的 md5 與本機不符" in s for s in said), said


# --- C-9: where K comes from, and how the count is taken ---------------------------------------


def test_c9_directed_batch_boundaries(env, monkeypatch):
    """C-9(a)(b): K is 16 and the judgement is `count <= K` read at call time.

    `directed_batch(0)`/`(16)` are directed, `(17)` is not; with the constant lowered (what a
    test does instead of laying out 17 folders) the boundary follows it."""
    assert store.DIRECTED_BATCH_MAX == 16
    assert store.directed_batch(0) is True
    assert store.directed_batch(16) is True
    assert store.directed_batch(17) is False
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    assert store.directed_batch(2) is True
    assert store.directed_batch(3) is False


def test_c9_default_k_is_sixteen_and_shared_with_cache(env, monkeypatch):
    """C-9(a): one number, one place - `cache` keeps an alias and reads `store`'s.

    Lowering `cache.DIRECTED_PUSH_MAX` alone does not move the judgement (that is what
    "alias, not a second source" means), and no environment variable is read for it."""
    assert store.DIRECTED_BATCH_MAX == 16
    assert cache.DIRECTED_PUSH_MAX == store.DIRECTED_BATCH_MAX
    paths = store.Paths.from_env()
    a = _stage(paths, data_of(1))[0]
    b = _stage(paths, data_of(1))[0]
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 1)
    assert cache._can_skip_listing(paths, {a, b}, set(), False) is False     # 2 > K
    monkeypatch.setattr(cache, "DIRECTED_PUSH_MAX", 5)      # the alias is not what is read
    assert cache._can_skip_listing(paths, {a, b}, set(), False) is False     # still store's 1
    assert cache._can_skip_listing(paths, {a}, set(), False) is True         # 1 <= K, nothing else refuses


def test_c9_count_is_entries_not_selected(env, monkeypatch):
    """C-9(c): the confirmation counts the entries *it* has to ask about, not the ids it was given.

    A round of 3 updates and 20 new sessions has 23 entries, so its confirmation keeps the one
    whole listing. The same round's pre-copy stage only has to ask about those 3 updates - a
    `directed_batch(3) is True` - and PR-3 (C-13) shows it: 2 looks per update, one flat
    listing for `ids_before`, no whole listing. So the round is W=1, F=1, L=6 and the two
    stages really do take different branches (C-9(c), §10 item 15)."""
    paths = store.Paths.from_env()
    olds = [_stage(paths, data_of(1), "第一版")[0] for _ in range(3)]
    assert store.upload_batch(store.Drive(paths), paths) == []
    for ulid in olds:
        _update_session(paths, env, ulid, "第二版", data_of(1))
    fresh = [_stage(paths, data_of(1))[0] for _ in range(20)]
    assert len(store.outbox_ulids(paths)) == 23
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    stage = _confirm_stage(made)
    assert store.directed_batch(len(olds)) is True and store.directed_batch(23) is False
    assert len(_whole(stage)) == 1, f"23 筆：確認恰一次整庫列表：{stage}"
    assert not [c for c in stage if "lsjson" in c and any(f"gdrive:sessions/{u}" in c for u in [*olds, *fresh])], \
        f"確認 0 次定向 look：{stage}"
    # C-13 (PR-3): the pre-copy stage is the other branch - directed, because U = 3.
    assert len(_whole(made)) == 1 and len(_whole(stage)) == 1, f"整輪只有確認那一次：{made}"
    assert sum(len(_looks(made, u)) for u in olds) == 6, f"送出前 2U 次定向 look：{made}"
    assert not [c for c in made
                if "lsjson" in c and any(f"gdrive:sessions/{u}" in c for u in fresh)], made
    assert len(_flat(made)) == 0, f"#1069 C-3：檔案 ID 由定向查詢帶回，不再有一層列表：{made}"
    assert store.outbox_ulids(paths) == set()


# --- C-10: at K the confirmation is still directed (the closed end of the boundary) -----------


def test_c9_at_k_entries_still_confirms_one_by_one(env, monkeypatch):
    """C-10: exactly K entries are asked one by one; only K+1 switches branch.

    With K lowered to 2, a round of 2 entries makes no whole listing and one look per entry -
    a judgement written as `count < K` (or `2 < 2`) turns this red."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ids = [_stage(paths, data_of(1))[0] for _ in range(2)]
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert _whole(made) == [], f"K 筆仍是逐筆，不列整庫：{made}"
    assert sum(len(_looks(made, u)) for u in ids) == 2, f"每一筆恰一次定向查詢：{made}"
    assert store.outbox_ulids(paths) == set()


def test_c9_confirm_look_default_is_sixty(env, monkeypatch):
    """C-10 (低-5): the default is 60, not the speculative look's 10 - setting it to 5 must red."""
    monkeypatch.delenv("AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS", raising=False)
    assert store.CONFIRM_LOOK_TIMEOUT_S == 60
    assert store.confirm_look_timeout() == 60


# --- C-11: over K the confirmation is main's one whole listing ---------------------------------


def test_c9_over_k_entries_uses_one_whole_listing(env, monkeypatch):
    """C-11(a): one entry past K (2 here) and the confirmation is a single whole listing.

    No directed look at all, every entry leaves the outbox on its md5, and a new-session round
    asks for no folder IDs (there is no update that would need one)."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ids = [_stage(paths, data_of(1))[0] for _ in range(3)]
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_whole(made)) == 1, f"確認恰一次整庫列表：{made}"
    assert not [c for c in made if "lsjson" in c and any(f"gdrive:sessions/{u}" in c for u in ids)], \
        f">K 分支 0 次定向 look：{made}"
    assert _flat(made) == [], f"沒有 update 就不查資料夾 ID：{made}"
    assert store.outbox_ulids(paths) == set()


def test_c9_over_k_keeps_the_md5_gate(env, monkeypatch):
    """C-11(a): H1 is the same gate on both branches - the whole listing's md5 decides.

    Another machine replaces one entry's session.md while our copy is on its way: that one
    stays in the outbox with the existing words, the other two leave."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ids = [_stage(paths, data_of(1))[0] for _ in range(3)]
    bad = ids[1]
    real_copy = store._copy_batch

    def corrupt_after_copy(drive, p, names, **kw):
        real_copy(drive, p, names, **kw)
        if any(n.endswith("/session.md") for n in names):
            (_drive_folder(env, bad) / "session.md").write_text(
                "corrupted-by-someone-else", encoding="utf-8")

    monkeypatch.setattr(store, "_copy_batch", corrupt_after_copy)
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert left == [bad] and bad in store.outbox_ulids(paths)
    assert sorted(store.outbox_ulids(paths)) == [bad]
    assert any(f"{bad} Drive 的 md5 與本機不符（session.md 或 raw），留在 outbox" in s
               for s in said), said
    assert (_drive_folder(env, bad) / "session.md").read_text(encoding="utf-8") == \
        "corrupted-by-someone-else", "另一台寫上去的版本不該被我們蓋掉"


def test_c9_over_k_listing_failure_leaves_every_entry(env, monkeypatch):
    """C-11(b): above K, failure is all-or-nothing with `main`'s words.

    A listing that cannot be read, and a Drive with no `sessions/` at all, are each said per
    entry and each leave every entry in the outbox. The confirmation does not consult the
    60-second look budget either - it is a look's budget, not a listing's - so a bad value
    there changes nothing in this round (no update means no look anywhere in it)."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ids = [_stage(paths, data_of(1))[0] for _ in range(3)]
    monkeypatch.setenv("AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS", "abc")   # >K does not read it
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "-R")      # only the recursive listing fails
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert sorted(left) == sorted(ids) and sorted(store.outbox_ulids(paths)) == sorted(ids)
    for ulid in ids:
        assert any(f"列不出 Drive 的檔案，{ulid} 沒能確認，留在 outbox 下一輪再試" in s
                   for s in said), said
    assert not any("AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS" in s for s in said), said

    monkeypatch.delenv("FAKE_RCLONE_FAIL")
    monkeypatch.setattr(store.Drive, "list_sessions_with_ids", lambda self: None)
    said = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert sorted(left) == sorted(ids)
    for ulid in ids:
        assert any(f"Drive 上沒有 sessions/ 可以確認，{ulid} 留在 outbox" in s
                   for s in said), said


def test_c9_over_k_round_cleans_an_old_orphan(env, monkeypatch):
    """C-11(c): above K the cleanup is dated by the whole listing's `.mtimes`, so the orphan
    rule (#787 C-2(b)) does not change with the branch: an old orphan goes in one batch
    delete, a fresh one stays."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ids = [_stage(paths, data_of(1))[0] for _ in range(3)]
    old = _old_orphan(env, ids[0], 7200)
    fresh = _old_orphan(env, ids[2], 1)
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert old not in _drive_names(env, ids[0]), "超過寬限期的孤兒段由這一份 listing 的 ModTime 判掉"
    assert fresh in _drive_names(env, ids[2]), "寬限期內不刪"
    assert len([c for c in made if "delete" in c]) == 1, f"一次批次刪除：{made}"
    assert len(_whole(_confirm_stage(made))) == 1, made


def test_c9_over_k_update_ids_come_from_the_listing(env, monkeypatch):
    """C-11(d): an over-K confirmation takes `ids_after` from its listing's `.ids`.

    No `--dirs-only` call in the confirmation while the listing carries the folder IDs (the
    spec's「listing 有目錄 ID 就不算新呼叫」); with `FAKE_RCLONE_NO_DIR_ID=1` it pays exactly
    one, once for the whole stage - not one per entry.

    Only the confirmation stage is counted here: what the stages before the copies do follows
    their own count (the number of updates, C-9(c)/C-13) and is PR-3's to change - REVIEW-787-v4
    中-1 found that part of the v4 design still contradictory."""
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)
    ulid, _ = _stage(paths, data_of(1), "第一版")
    assert store.upload_batch(store.Drive(paths), paths) == []
    _update_session(paths, env, ulid, "第二版", data_of(1))
    others = [_stage(paths, data_of(1))[0] for _ in range(2)]
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    stage = _confirm_stage(made)
    assert len(_whole(stage)) == 1, f"確認恰一次整庫列表：{stage}"
    assert _flat(stage) == [], f"ID 由 listing 的 .ids 來，確認補查 0 次：{stage}"
    assert not any("--stat" in c for c in made), made
    assert store.outbox_ulids(paths) == set()

    # The listing carries no directory entries: the confirmation pays one `--dirs-only`,
    # not one per entry.
    for u in (ulid, *others):
        _update_session(paths, env, u, "第三版", data_of(1, tag=5))
    assert len(store.outbox_ulids(paths)) == 3
    monkeypatch.setenv("FAKE_RCLONE_NO_DIR_ID", "1")
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    stage = _confirm_stage(made)
    assert len(_flat(stage)) == 1, f"確認恰補一次 --dirs-only（不是每筆一次）：{stage}"
    assert len(_whole(stage)) == 1, f"補查不換成整庫列表：{stage}"
    assert store.outbox_ulids(paths) == set()


# --- C-12: #744 C-5 - a look that ran out of budget is not a look that failed ------------------


@pytest.mark.parametrize("wrapper", [store._directed_look, store._confirmation_look])
def test_c12_look_at_lets_a_deadline_through(env, monkeypatch, wrapper):
    """C-12 (低-1): both look wrappers let `DeadlineExceeded` out unchanged.

    `_look_at` is the one place that turns errors into `_Look(...)`; swallowing the budget
    there would make `cache.push` read a timeout as "Drive unreachable" instead of exit 11.
    Neither wrapper is supposed to catch it."""
    monkeypatch.setattr(store.Drive, "list_one",
                        lambda self, ulid, **kw: (_ for _ in ()).throw(
                            store.DeadlineExceeded("確認列表超過期限", op="確認列表")))

    with pytest.raises(store.DeadlineExceeded) as info:
        wrapper(store.Drive(store.Paths.from_env()), "01" + "0" * 24)

    assert info.value.op == "確認列表"


def test_c12_deadline_in_confirmation_look_is_not_a_failed_look(env, monkeypatch):
    """C-12 (低-1): end to end, the confirmation look's deadline leaves `upload_batch` as itself.

    Not a `StoreError` the round turns into「沒能確認」: the entry stays in the outbox and
    `publish-results.jsonl` is still written by the `finally` (#729)."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(1))
    monkeypatch.setattr(store.Drive, "list_one",
                        lambda self, looked_at, **kw: (_ for _ in ()).throw(
                            store.DeadlineExceeded("確認列表超過期限", op="確認列表")))
    said: list[str] = []

    with pytest.raises(store.DeadlineExceeded) as info:
        store.upload_batch(store.Drive(paths), paths, warn=said.append)

    assert info.value.op == "確認列表"
    assert ulid in store.outbox_ulids(paths)
    assert not any(f"{ulid} 沒能確認" in s for s in said), said
    results = paths.state / "publish-results.jsonl"
    assert results.is_file() and ulid in results.read_text(encoding="utf-8")
