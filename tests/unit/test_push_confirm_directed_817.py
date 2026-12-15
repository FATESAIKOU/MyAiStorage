import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#817 (PR-2 of #787): the confirmation is directed, and the folder IDs stay a flat listing.

C-2 - after the copies, each entry still in the round gets one `drive.list_one` look, no
recursive listing; H1 (the sent session.md md5 is what Drive has) still decides whether it
leaves the outbox.
C-3 - the `ids_after` of an update round comes from the round's one
`lsjson gdrive:sessions --dirs-only` (`drive.folder_ids()`); a directed look cannot read a
folder's own ID (w4's `--stat` probe proved it is not there), and none is invented here.
C-6 - none of this adds a way to overwrite a newer cloud version: the answer to "the cloud
has a newer version" is the same from the whole listing and from the directed look.

Every call is the fake rclone (`tests/fakes/fake_rclone.py`); counts come from its
`calls.log`/`copies.log`. The design is `docs/design-notes/787-push-outbox-directed-list.md`
(v2), §6 C-2/C-3/C-6 and §8 PR-2.
"""

import json
import sys
from pathlib import Path

from agora import lease, publish, store
from test_segment_write import (FAKE, _drive_folder, _stage, _update_session,  # noqa: F401
                                data_of, env)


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
    assert len(_looks(made, ulid)) == 1, f"確認恰一次定向查詢：{made}"
    assert len(_whole(made)) == 2, f"只有送出前那兩次整庫列表：{made}"
    assert any(f"{ulid} Drive 的 md5 與本機不符（session.md 或 raw），留在 outbox" in s
               for s in said), said
    assert (_drive_folder(env, ulid) / "session.md").read_text(encoding="utf-8") == \
        "corrupted-by-someone-else", "另一台寫上去的版本不該被我們蓋掉"


# --- C-3 ----------------------------------------------------------------------------------------


def test_c3_update_confirmation_uses_one_flat_listing(env):
    """C-3: an update round takes the IDs from one `--dirs-only` call (the spec's source),
    makes no `--stat` call, and invents no `folder_id_of`."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []      # a new session: no flat listing
    _update_session(paths, env, ulid, "第二版")
    before = len(_calls(env))

    assert store.upload_batch(store.Drive(paths), paths) == []

    made = _calls(env)[before:]
    assert len(_flat(made)) == 1, f"update 回合恰一次一層列表（確認）：{made}"
    assert len(_whole(made)) == 2, f"整庫列表只剩送出前那兩次：{made}"
    assert not any("--stat" in c for c in made), f"不呼叫 --stat：{made}"
    assert not hasattr(store, "folder_id_of"), "不新增 folder_id_of"


def test_c3_confirmation_without_ids_does_not_confirm(env, monkeypatch):
    """C-3 fail closed: the copy went up but the confirmation cannot read a folder ID.
    Whether the folder was purged meanwhile is then unknown, so nothing leaves the outbox
    and the reason is said - and no whole listing is made to work around it."""
    paths = store.Paths.from_env()
    ulid, _ = _stage(paths, data_of(2))
    assert store.upload_batch(store.Drive(paths), paths) == []
    _update_session(paths, env, ulid, "第二版")

    def unreadable(self):
        raise store.StoreError("--dirs-only 讀不懂")

    monkeypatch.setattr(store.Drive, "folder_ids", unreadable)
    before = len(_calls(env))
    said: list[str] = []

    left = store.upload_batch(store.Drive(paths), paths, warn=said.append)

    made = _calls(env)[before:]
    assert left == [ulid] and ulid in store.outbox_ulids(paths)
    assert len(_whole(made)) == 2, f"確認不該退回整庫列表：{made}"
    assert len(_looks(made, ulid)) == 1, f"確認仍是那一次定向查詢：{made}"
    assert any("補查資料夾 ID 失敗" in s for s in said), said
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
