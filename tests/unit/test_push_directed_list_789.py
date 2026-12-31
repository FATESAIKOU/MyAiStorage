"""#789: push mirror directed listing (C-1..C-6)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agora import cache, cli, header as h, lease, publish, store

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


def _machine(tmp_path: Path, name: str, monkeypatch, identity: str = "impl-owner-w1-1") -> store.Paths:
    root = tmp_path / name
    for sub in ("config", "cache", "state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("AGORA_CONFIG", str(root / "config"))
    monkeypatch.setenv("AGORA_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("AGORA_STATE_DIR", str(root / "state"))
    monkeypatch.setenv("ANGAREION_IDENTITY", identity)
    return store.Paths.from_env()


def _header(ulid: str, title: str = "t") -> dict:
    return {
        "type": "Session", "title": title, "tags": [], "id": f"agora:{ulid}", "refs": [],
        "case": None,
        "agora": {
            "header": 2, "created_at": "2026-10-02T00:00:00Z",
            "updated_at": "2026-10-02T00:00:00Z", "relation": "import", "parents": [],
            "source": {"agent": "opencode", "session_id": "ses_x", "created_at": "2026-10-01T00:00:00Z"},
        },
    }


def _new_chunked(paths: store.Paths, title: str = "chunked") -> str:
    ulid = h.new_ulid()
    folder = store.stage(paths, _header(ulid, title), f"## user\n{title}\n", b'{"x": 1}')
    store.remember(paths, folder)
    assert store.upload_batch(store.Drive(paths), paths) == []
    return ulid


def _calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "calls.log"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _count_whole(calls: list[list[str]]) -> int:
    return sum(1 for c in calls if "lsjson" in c and "-R" in c)


def _count_list_one(calls: list[list[str]], ulid: str) -> int:
    return sum(1 for c in calls if "lsjson" in c and f"gdrive:sessions/{ulid}" in c)


# ---------------------------------------------------------------------------
# C-1: 略過條件與 list_one 次數
# ---------------------------------------------------------------------------

def test_c1_skip_listing_and_list_one_counts_unmanaged_and_managed(world, tmp_path, monkeypatch):
    """C-1(a,b): 略過整庫列表；chunks unmanaged list_one=2，managed list_one=3。"""
    a = _machine(tmp_path, "a", monkeypatch)
    u_unmanaged = _new_chunked(a, "unmanaged")
    u_managed = _new_chunked(a, "managed")

    # unmanaged
    (a.mirror / u_unmanaged / "session.md").write_text(
        (a.mirror / u_unmanaged / "session.md").read_text(encoding="utf-8") + "\nedit1\n", encoding="utf-8")
    before = len(_calls(tmp_path))
    assert cache.push(a, [u_unmanaged], {}) == (1, 0)
    made = _calls(tmp_path)[before:]
    assert _count_whole(made) == 0
    assert _count_list_one(made, u_unmanaged) == 2

    # managed (mark_seen makes it managed; same md5 so refuse_mirror allows)
    lease.mark_seen(a, u_managed)
    before = len(_calls(tmp_path))
    assert cache.push(a, [u_managed], {}) == (1, 0)
    made = _calls(tmp_path)[before:]
    assert _count_whole(made) == 0
    assert _count_list_one(made, u_managed) == 3


def test_c1_mixed_fallback_conditions(world, tmp_path, monkeypatch):
    """C-1(c,d,e,f,g): 混合無 mirror/trash/超限退回整庫；無效id、0筆有效id都不列（#787 C-1(b2)）。"""
    a = _machine(tmp_path, "a", monkeypatch)
    u_ok = _new_chunked(a, "ok")

    # (d) valid mirror + invalid id -> still skips whole listing, invalid fails
    before = len(_calls(tmp_path))
    assert cache.push(a, [u_ok, "bad-id"], {}) == (1, 1)
    assert _count_whole(_calls(tmp_path)[before:]) == 0

    # (e) 0 valid agora ULIDs -> #787 C-1(b2)：一筆能查的都沒有，整庫列表也不列了。
    #     判斷契約不動：`_can_skip_listing` 仍然回 False（#799 C-1(e)），變的是 push
    #     不再拿一次沒有使用者可讀的列表。
    before = len(_calls(tmp_path))
    assert cache.push(a, ["bad-id"], {}) == (0, 1)
    assert _count_whole(_calls(tmp_path)[before:]) == 0
    assert cache._can_skip_listing(a, set(), set(), False) is False

    # (c1) valid mirror + no mirror session.md -> fallback to whole listing
    u_no_mirror = h.new_ulid()
    before = len(_calls(tmp_path))
    cache.push(a, [u_ok, u_no_mirror], {})
    assert _count_whole(_calls(tmp_path)[before:]) == 1

    # (c2) no mirror + in outbox -> fallback to whole listing. `u_outbox` has no mirror
    # `session.md`, so what refuses here is the "no mirror" check; "in the outbox" is no
    # longer a refusal reason (#787 C-1) - the per-id guard below decides it
    # (test_c1_outbox_entry_arrived_late_skips_listing_and_is_not_pushed).
    u_outbox = h.new_ulid()
    (a.outbox / u_outbox).mkdir(parents=True, exist_ok=True)
    before = len(_calls(tmp_path))
    cache.push(a, [u_ok, u_outbox], {})
    assert _count_whole(_calls(tmp_path)[before:]) == 1

    # (c3) valid mirror + queued_for_trash -> fallback to whole listing
    u_trash = h.new_ulid()
    (a.mirror / u_trash).mkdir(parents=True, exist_ok=True)
    (a.mirror / u_trash / "session.md").write_text("---\n---\n", encoding="utf-8")
    a.trash_queue.mkdir(parents=True, exist_ok=True)
    (a.trash_queue / u_trash).write_text("1", encoding="utf-8")
    before = len(_calls(tmp_path))
    cache.push(a, [u_ok, u_trash], {})
    assert _count_whole(_calls(tmp_path)[before:]) == 1

    # (f) > DIRECTED_PUSH_MAX -> fallback to whole listing
    many = []
    for _ in range(cache.DIRECTED_PUSH_MAX + 1):
        u = h.new_ulid()
        (a.mirror / u).mkdir(parents=True, exist_ok=True)
        (a.mirror / u / "session.md").write_text("---\n---\n", encoding="utf-8")
        many.append(u)
    before = len(_calls(tmp_path))
    cache.push(a, many, {})
    assert _count_whole(_calls(tmp_path)[before:]) == 1


def test_c1_outbox_entry_arrived_late_skips_listing_and_is_not_pushed(world, tmp_path, monkeypatch, capsys):
    """C-1(h')（前身 #799 review S2-2）：快照之後才 stage 進來的版本 ⇒ 不列整庫、不上傳。

    方向改了（#787 C-1）：以前 `_can_skip_listing` 一看到 `outbox/<ULID>` 就退回整庫列表；
    現在略過判斷不再讀 outbox，改由逐筆的 `store.waiting_ulids` 在送出前擋下（這正是
    push_outbox 快照看不到、另一個行程在 `_arrived_late` 之後才放進來的版本）。
    整庫列表 0 次、定向列表 0 次，Drive 一個位元組都不動。
    """
    a = _machine(tmp_path, "a", monkeypatch)
    u = _new_chunked(a, "outbox-late")
    assert (a.mirror / u / "session.md").is_file()
    assert not (a.outbox / u).exists()

    # Exercise arrival after the locked outbox pass; #1059 separately tests skip arrival.
    monkeypatch.setattr(store, "session_has_pending", lambda *args: True)
    answered = []
    real_late = cache._arrived_late

    def late_then_stage(session_id, agents, staged, paths):
        answer = real_late(session_id, agents, staged, paths)
        answered.append(answer)
        if session_id == u:
            folder = a.outbox / u             # 另一個行程此刻 stage 進來的版本
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "session.md").write_text("---\n---\n", encoding="utf-8")
        return answer

    monkeypatch.setattr(cache, "_arrived_late", late_then_stage)
    publish.REFUSED.clear()
    capsys.readouterr()
    before = len(_calls(tmp_path))
    assert cache.push(a, [u], {}) == (0, 1)
    made = _calls(tmp_path)[before:]
    assert answered == [False], answered
    assert _count_whole(made) == 0, made        # 不再退回整庫列表（#787 C-1）
    assert _count_list_one(made, u) == 0, made  # 也沒有走定向列表：逐筆守門先擋下
    err = capsys.readouterr().err
    assert "還沒上傳成功，仍在 outbox" in err, err
    assert f"agora-upload-failed agora:{u}" in err, err
    assert (a.outbox / u / "session.md").is_file()   # 排隊中的那一版還在，沒有被送出去


def test_c1_staged_entry_is_published_once_and_not_pushed_again(world, tmp_path, monkeypatch, capsys):
    """C-1（S2）：ulid 在 staged、這一輪 outbox 已把它送上去 ⇒ 不再列整庫、也不做 mirror push。

    方向改了（#787 C-1）：以前「在 push 開始的快照裡」是退回整庫列表的理由，理由是
    「退回整庫才不會用 mirror 的舊版蓋掉剛送上去的新版」；現在的理由是「這一輪已發布
    ⇒ 不做 look、也不做 mirror push」（H1 已在它離開 outbox 前驗過 md5，而
    `_push_chunked` 會無條件重送整份 session.md）。剩下的整庫列表是 update 自己那 2 次
    （送出前、copy 前；PR-3 才拿掉）、定向 look 1 次（確認，C-2），cache.push 自己 0 次。
    """
    a = _machine(tmp_path, "a", monkeypatch)
    u = _new_chunked(a, "staged")
    # 同一筆的新版本排進 outbox（`.update`：對 Drive 上已有的版本做修改），這一輪 push 送出它
    store.stage(a, _header(u, "staged"), "## user\nv2\n", b'{"x": 2}', update=True, kind="continue")
    assert (a.outbox / u / "session.md").is_file()
    assert (a.mirror / u / "session.md").is_file()
    publish.REFUSED.clear()
    capsys.readouterr()
    before = len(_calls(tmp_path))
    assert cache.push(a, [u], {}) == (1, 0)
    made = _calls(tmp_path)[before:]
    # 這一輪送出去了、outbox 清空
    assert not (a.outbox / u).exists()
    # C-13（PR-3）之後 update 的送出前兩段改逐筆定向，整庫 0 次；cache.push 自己也不列整庫
    assert _count_whole(made) == 0, made
    # 本輪已發布 ⇒ 沒有第二次 look、沒有 mirror push（也就沒有第二次 session.md 的 copy）；
    # 這 3 次是送出前的存在檢查與 copy 前狀態各一次、加送出後的確認
    assert _count_list_one(made, u) == 3, made
    # 雲端是剛送上去的新版，不是 mirror 的舊版
    assert "v2" in (world / "agora" / "sessions" / u / "session.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# C-2: K1 不復活、孤兒與租約異常語意
# ---------------------------------------------------------------------------

def test_c2_absent_empty_orphan_and_lease_only(world, tmp_path, monkeypatch):
    """C-2(a,b,c): rc=3 或空資料夾走 _absent；孤兒補完；只有 lease.json 回 exit 8。"""
    a = _machine(tmp_path, "a", monkeypatch)
    u_gone = _new_chunked(a, "gone")
    u_empty = _new_chunked(a, "empty")
    u_orphan = _new_chunked(a, "orphan")
    u_lease_only = _new_chunked(a, "lease_only")

    # (a) gone (rc=3)
    import shutil
    shutil.rmtree(world / "agora" / "sessions" / u_gone)
    assert cache.push(a, [u_gone], {}) == (0, 0)
    assert not (world / "agora" / "sessions" / u_gone).exists()

    # (a) empty folder
    for p in (world / "agora" / "sessions" / u_empty).iterdir():
        p.unlink()
    assert cache.push(a, [u_empty], {}) == (0, 0)
    assert list((world / "agora" / "sessions" / u_empty).iterdir()) == []

    # (b) orphan folder (seg-* only, no session.md) -> #800 J-800-4: UNKNOWN fail-closed exit 8
    (world / "agora" / "sessions" / u_orphan / "session.md").unlink()
    publish.REFUSED.clear()
    assert cli.main(["push", "session", u_orphan]) == 8
    assert not (world / "agora" / "sessions" / u_orphan / "session.md").exists()

    # (c) lease.json only (no session.md) -> managed refusal exit 8
    for p in (world / "agora" / "sessions" / u_lease_only).iterdir():
        p.unlink()
    (world / "agora" / "sessions" / u_lease_only / lease.LEASE_FILE).write_text(
        json.dumps({"holder": "other", "expires_at": "2099-01-01T00:00:00Z"}), encoding="utf-8")
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", u_lease_only])
    assert rc == 8


# ---------------------------------------------------------------------------
# C-3: #695 租約、離線粒度與逾時分類
# ---------------------------------------------------------------------------

def test_c3_offline_granularity_timeout_and_deadline(world, tmp_path, monkeypatch, capsys):
    """C-3: 離線標記 exit 8 / 無標記 exit 2；混合批一成一敗；look 逾時/壞值 exit 2；DeadlineExceeded exit 11。"""
    a = _machine(tmp_path, "a", monkeypatch)
    u1 = _new_chunked(a, "u1")
    u2 = _new_chunked(a, "u2")
    (a.mirror / u2 / "session.md").write_text(
        (a.mirror / u2 / "session.md").read_text(encoding="utf-8") + "\nu2-ok\n", encoding="utf-8")

    # 混合批：u1 list_one 失敗，u2 成功；無 mark -> exit 2
    real = store.Drive._run

    def fail_u1(self, *args, **kw):
        if args[:2] == ("lsjson", f"gdrive:sessions/{u1}"):
            raise store.StoreError("network down")
        return real(self, *args, **kw)

    monkeypatch.setattr(store.Drive, "_run", fail_u1)
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", u1, u2])
    err = capsys.readouterr().err
    assert rc == 2
    assert "連不上 Drive：" in err
    # 一筆失敗不擋另一筆：u2 仍然上傳
    assert "u2-ok" in (world / "agora" / "sessions" / u2 / "session.md").read_text(encoding="utf-8")

    # 有 seen mark 時 -> exit 8
    lease.mark_seen(a, u1)
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", u1, u2])
    capsys.readouterr()
    assert rc == 8

    # AGORA_LOOK_TIMEOUT_SECONDS 壞值 -> exit 2
    monkeypatch.setattr(store.Drive, "_run", real)
    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "not-a-number")
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", u2])
    capsys.readouterr()
    assert rc == 2
    monkeypatch.delenv("AGORA_LOOK_TIMEOUT_SECONDS", raising=False)

    # look 逾時 -> StoreError 計 failed（exit 2）；不靠 sleep，用假 rclone 的延遲觸發逾時
    monkeypatch.setenv("AGORA_LOOK_TIMEOUT_SECONDS", "1")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", u2)
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", "2")
    monkeypatch.setenv("FAKE_RCLONE_DELAY_COUNT", "1")
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", u2])
    err = capsys.readouterr().err
    assert rc == 2
    assert "連不上 Drive：" in err
    for name in ("FAKE_RCLONE_DELAY_MATCH", "FAKE_RCLONE_DELAY_SECONDS", "FAKE_RCLONE_DELAY_COUNT"):
        monkeypatch.delenv(name, raising=False)

    # DeadlineExceeded -> exit 11 + marker
    def raise_deadline(self, *args, **kw):
        if args[:2] == ("lsjson", f"gdrive:sessions/{u2}"):
            raise store.DeadlineExceeded("列表")
        return real(self, *args, **kw)

    monkeypatch.setattr(store.Drive, "_run", raise_deadline)
    rc = cli.main(["push", "session", u2])
    err = capsys.readouterr().err
    assert rc == 11
    assert "agora-deadline push" in err


# ---------------------------------------------------------------------------
# C-4: --not-exist-upload fail closed
# ---------------------------------------------------------------------------

def test_c4_not_exist_upload_uses_whole_listing_and_fresh_drive(world, tmp_path, monkeypatch):
    """C-4(a,b): 帶 --not-exist-upload 即使有 mirror 也走整庫列表與 _fresh_drive。"""
    a = _machine(tmp_path, "a", monkeypatch)
    u_exists = _new_chunked(a, "exists")
    u_missing = _new_chunked(a, "missing")
    import shutil
    shutil.rmtree(world / "agora" / "sessions" / u_missing)

    # (b) 混合批（一個 exists、一個不存在、Drive 有 sessions/）走整庫列表且兩筆皆成功
    before = len(_calls(tmp_path))
    assert cache.push(a, [u_exists, u_missing], {}, not_exist_upload=True) == (2, 0)
    assert _count_whole(_calls(tmp_path)[before:]) == 1

    # (a) 無 sessions/ 時觸發 _fresh_drive
    shutil.rmtree(world / "agora" / "sessions")
    called = []
    real_fresh = cache._fresh_drive

    def spy_fresh(drive, count):
        called.append(count)
        return real_fresh(drive, count)

    monkeypatch.setattr(cache, "_fresh_drive", spy_fresh)
    assert cache.push(a, [u_missing], {}, not_exist_upload=True) == (1, 0)
    assert len(called) == 1


def test_c4_directed_look_not_gone_still_refuses(world, tmp_path, monkeypatch, capsys):
    """C-4(c): --not-exist-upload 時 look 回 alive／empty／failed 皆維持拒絕、不上傳。"""
    a = _machine(tmp_path, "a", monkeypatch)
    sessions = world / "agora" / "sessions"
    real = store.Drive._run

    # (alive) 整庫列表漏掉它（#152），定向查詢看得到活著的資料夾 -> 不傳
    u_alive = _new_chunked(a, "alive")
    (a.mirror / u_alive / "session.md").write_text(
        (a.mirror / u_alive / "session.md").read_text(encoding="utf-8") + "\nLOCAL-EDIT\n",
        encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_OMIT", u_alive)
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", "--not-exist-upload", u_alive])
    err = capsys.readouterr().err
    assert rc == 2
    assert "其實還在" in err
    assert "LOCAL-EDIT" not in (sessions / u_alive / "session.md").read_text(encoding="utf-8")
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)

    # (empty) 資料夾還在但是空的 -> 不傳
    import shutil
    u_empty = _new_chunked(a, "empty2")
    for p in (sessions / u_empty).iterdir():
        p.unlink()
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", "--not-exist-upload", u_empty])
    err = capsys.readouterr().err
    assert rc == 2
    assert "直接查是空的" in err
    assert list((sessions / u_empty).iterdir()) == []

    # (failed) 定向查詢失敗 -> 不傳
    u_failed = _new_chunked(a, "failed")
    shutil.rmtree(sessions / u_failed)

    def fail_look(self, *args, **kw):
        if args[:2] == ("lsjson", f"gdrive:sessions/{u_failed}"):
            raise store.StoreError("network down")
        return real(self, *args, **kw)

    monkeypatch.setattr(store.Drive, "_run", fail_look)
    publish.REFUSED.clear()
    rc = cli.main(["push", "session", "--not-exist-upload", u_failed])
    err = capsys.readouterr().err
    assert rc == 2
    assert "查不動" in err
    assert not (sessions / u_failed).exists()


# ---------------------------------------------------------------------------
# C-5: #152 plain push 與雲端較新一致
# ---------------------------------------------------------------------------

def test_c5_omit_plain_push_and_cloud_newer_consistency(world, tmp_path, monkeypatch, capsys):
    """C-5: FAKE_RCLONE_OMIT 時 plain push 上傳成功；managed 雲端較新時新舊路徑皆 exit 8。"""
    a = _machine(tmp_path, "a", monkeypatch)
    u_omit = _new_chunked(a, "omit")
    (a.mirror / u_omit / "session.md").write_text(
        (a.mirror / u_omit / "session.md").read_text(encoding="utf-8") + "\nomit-edit\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_RCLONE_OMIT", u_omit)
    assert cache.push(a, [u_omit], {}) == (1, 0)
    assert "omit-edit" in (world / "agora" / "sessions" / u_omit / "session.md").read_text(encoding="utf-8")
    monkeypatch.delenv("FAKE_RCLONE_OMIT", raising=False)

    # managed 雲端較新：新路徑 vs 舊路徑（用 2 筆 + 1 筆無 mirror 觸發舊路徑）皆 exit 8
    u_newer = _new_chunked(a, "newer")
    (world / "agora" / "sessions" / u_newer / lease.LEASE_FILE).write_text(
        json.dumps({"holder": "other", "expires_at": "2099-01-01T00:00:00Z"}), encoding="utf-8")
    (world / "agora" / "sessions" / u_newer / "session.md").write_text(
        (world / "agora" / "sessions" / u_newer / "session.md").read_text(encoding="utf-8") + "\ncloud-newer\n",
        encoding="utf-8")

    publish.REFUSED.clear()
    capsys.readouterr()      # 清掉前面幾輪推上去的進度訊息
    rc_new = cli.main(["push", "session", u_newer])
    err_new = capsys.readouterr().err
    assert rc_new == 8

    # 舊路徑（帶 --not-exist-upload 強制走整庫列表）
    publish.REFUSED.clear()
    capsys.readouterr()      # 同一把尺：兩條路徑都比自己的那一輪
    rc_old = cli.main(["push", "session", "--not-exist-upload", u_newer])
    err_old = capsys.readouterr().err
    assert rc_old == 8
    assert "cloud-newer" in (world / "agora" / "sessions" / u_newer / "session.md").read_text(encoding="utf-8")
    # C-5「stderr 一致」：兩條路徑各自那一輪的 stderr 逐字相同（先前幾輪的進度行上面已清掉）
    assert err_new == err_old


# ---------------------------------------------------------------------------
# C-6: 對外介面不變
# ---------------------------------------------------------------------------

def test_c6_external_interface_same_for_both_paths(world, tmp_path, monkeypatch, capsys):
    """C-6: 定向列表與整庫列表兩條路徑的 exit code／stdout／stderr 相同；capabilities 版本不變。"""
    from agora import fingerprint

    a = _machine(tmp_path, "a", monkeypatch)
    u = _new_chunked(a, "iface")
    (a.mirror / u / "session.md").write_text(
        (a.mirror / u / "session.md").read_text(encoding="utf-8") + "\niface-edit\n",
        encoding="utf-8")
    capsys.readouterr()      # 清掉建立 fixture 那次 upload_batch 的輸出

    rc_directed = cli.main(["push", "session", u])
    out_directed, err_directed = capsys.readouterr()
    assert rc_directed == 0

    # --not-exist-upload 強制走整庫列表（介面不變：選哪條路徑不該看得出來）
    rc_whole = cli.main(["push", "session", "--not-exist-upload", u])
    out_whole, err_whole = capsys.readouterr()
    assert rc_whole == 0
    assert out_directed == out_whole
    assert err_directed == err_whole
    assert "iface-edit" in (world / "agora" / "sessions" / u / "session.md").read_text(encoding="utf-8")
    # 探針不廣告新能力：#789 不新增能力；版本號只斷言 >=（#826 C-13）
    assert fingerprint.capabilities_payload()["capabilities"]["version"] >= 12


# ---------------------------------------------------------------------------
# C-7: 略過模式的離線出處（#792 的 marker 走定向 look；架構審查 #789 §9.2）
# ---------------------------------------------------------------------------

def test_c7_skip_mode_offline_keeps_rc_and_prints_remote_offline(world, tmp_path, monkeypatch, capsys):
    """C-7: 略過模式（plain push、mirror 已有該 id）定向 look 離線 -> exit 2（有 mark 時 8），
    stderr 的 agora-remote-offline 帶與注入相同的 rc。"""
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_chunked(a, "skip-offline")
    assert (a.mirror / ulid / "session.md").is_file()
    monkeypatch.setenv("FAKE_RCLONE_FAIL", f"gdrive:sessions/{ulid}")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_RC", "7")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "connection refused")
    publish.REFUSED.clear()
    capsys.readouterr()

    # 沒有 seen mark -> exit 2
    before = len(_calls(tmp_path))
    rc = cli.main(["push", "session", ulid])
    err = capsys.readouterr().err
    assert rc == 2, err
    assert _count_whole(_calls(tmp_path)[before:]) == 0      # 真的走了略過模式
    lines = err.splitlines()
    assert lines.count(f"agora-remote-offline agora:{ulid} rc=7") == 1, err
    assert "連不上 Drive：" in err

    # 有 seen mark -> exit 8（租約未驗證，不是上傳失敗）
    lease.mark_seen(a, ulid)
    publish.REFUSED.clear()
    before = len(_calls(tmp_path))
    rc = cli.main(["push", "session", ulid])
    err = capsys.readouterr().err
    assert rc == 8, err
    assert _count_whole(_calls(tmp_path)[before:]) == 0
    lines = err.splitlines()
    assert lines.count(f"agora-remote-offline agora:{ulid} rc=7") == 1, err
    assert f"agora-lease-unverified agora:{ulid}" in lines, err


def test_c7_skip_mode_offline_raise_carries_cause_and_rc(world, tmp_path, monkeypatch, capsys):
    """C-7: 略過模式的離線 StoreError 自己帶 rc 與 look.error 當 cause（#792 的出處）。"""
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_chunked(a, "skip-offline-cause")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", f"gdrive:sessions/{ulid}")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_RC", "7")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "connection refused")
    seen = []
    real = cache._offline_error

    def spy(exc):
        seen.append(exc)
        return real(exc)

    monkeypatch.setattr(cache, "_offline_error", spy)
    publish.REFUSED.clear()
    capsys.readouterr()

    assert cache.push(a, [ulid], {}) == (0, 1)
    assert seen, "push 沒有走到離線分類"
    err = seen[-1]
    assert isinstance(err, store.StoreError)
    assert err.returncode == 7, err.returncode
    assert isinstance(err.__cause__, store.StoreError), "沒有 from look.error"
    assert err.__cause__.returncode == 7


# --- #799 中-2（C-1(h)）：略過決定之後才 stage 進 outbox ---------------------

def _md5(p: Path) -> str:
    import hashlib
    return hashlib.md5(p.read_bytes()).hexdigest()


def _drive_md(world: Path, ulid: str) -> str:
    return _md5(world / "agora" / "sessions" / ulid / "session.md")


def _inject_late_stage(monkeypatch, paths: store.Paths, ulid: str) -> None:
    """另一個行程的 `_save`（cli.py:295-298）落在 per-id 迴圈入口（cache.py:383）。"""
    original = store.progress

    def hook(*args, **kwargs):
        monkeypatch.setattr(store, "progress", original)
        store.stage(paths, _header(ulid, "late"), "## user\nlate\n", b'{"x": 2}')
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "progress", hook)


def test_c1h_late_stage_in_outbox_is_not_pushed(world, tmp_path, monkeypatch, capsys):
    """C-1(h)／審查 799 中-2：略過模式下，迴圈中途出現的 outbox 版本不算已上傳。"""
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_chunked(a, "base")
    v1 = _md5(a.mirror / ulid / "session.md")
    assert _drive_md(world, ulid) == v1

    _inject_late_stage(monkeypatch, a, ulid)
    assert cache.push(a, [ulid], {}) == (0, 1)

    err = capsys.readouterr().err
    assert "還沒上傳成功，仍在 outbox" in err
    assert f"agora-upload-failed agora:{ulid}" in err
    assert _drive_md(world, ulid) == v1


def test_c1h_late_stage_does_not_overwrite_newer_cloud(world, tmp_path, monkeypatch, capsys):
    """C-1(h)：同一事件下，雲端比本機新（unmanaged）時不得被 mirror 蓋回去。"""
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_chunked(a, "base")
    path = world / "agora" / "sessions" / ulid / "session.md"
    path.write_text(path.read_text(encoding="utf-8") + "\n## 別台寫的較新版本\n", encoding="utf-8")
    newer = _md5(path)

    _inject_late_stage(monkeypatch, a, ulid)
    assert cache.push(a, [ulid], {}) == (0, 1)

    err = capsys.readouterr().err
    assert "還沒上傳成功，仍在 outbox" in err
    assert _md5(path) == newer
