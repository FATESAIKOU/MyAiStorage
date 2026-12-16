"""#787 PR-1: push 的兩條常用路徑不再列整庫（C-1、C-1(h')、C-1(b2)）。

設計：`docs/design-notes/787-push-outbox-directed-list.md` §6。契約都靠假 rclone 的
`calls.log`（每次 rclone 呼叫的 argv）與 `copies.log`（每次 copy 真的送了哪些檔）驗，
不連真 Drive、不讀憑證。`整庫列表`＝argv 同時含 `lsjson` 與 `-R`；`定向查詢`＝
`lsjson gdrive:sessions/<ULID> …`。
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import hashlib
import json
from pathlib import Path

from agora import cache, header as h, publish, store

from test_push_directed_list_789 import (  # noqa: F401  (共用世界與計數，見 #799)
    _calls, _count_list_one, _count_whole, _header, _machine, _new_chunked, world,
)


def _copies(tmp_path: Path) -> list[dict]:
    log = tmp_path / "copies.log"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _count_session_md_copies(tmp_path: Path, ulid: str) -> int:
    """How many times this session's `session.md` was really copied up (copies.log)."""
    name = f"{ulid}/session.md"
    return sum(1 for row in _copies(tmp_path) for f in row["files"] if f["name"] == name)


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def _drive_md5(world: Path, ulid: str) -> str:
    return _md5(world / "agora" / "sessions" / ulid / "session.md")


# ---------------------------------------------------------------------------
# C-1: 剛 import 與追加更新都不再列整庫；不多傳一次
# ---------------------------------------------------------------------------

def test_c1_import_path_no_whole_listing(world, tmp_path, monkeypatch):
    """C-1（S1）：`stage`＋`remember` 一筆之後 push，整庫列表 0 次。

    PR-1 拿掉 cache.push 自己那一次；PR-2（#817）把送出後的確認也改成定向 look，
    所以這裡不再有整庫列表。剩下的 1 次定向 look 就是送出後的確認，在 copy 之後；
    session.md 只 copy 一次，雲端就是剛送上去的那一版。
    """
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = h.new_ulid()
    folder = store.stage(a, _header(ulid, "import-787"), "## user\nimport-787\n", b'{"x": 1}')
    store.remember(a, folder)
    assert (a.outbox / ulid).is_dir()
    publish.REFUSED.clear()

    before = len(_calls(tmp_path))
    assert cache.push(a, [ulid], {}) == (1, 0)
    made = _calls(tmp_path)[before:]

    # S1 的 outbox 那一輪（沒有 update）：cache.push 不列（PR-1）、確認也定向（PR-2）
    assert _count_whole(made) == 0, made
    assert _count_list_one(made, ulid) == 1, made
    first_copy = next(i for i, c in enumerate(made) if "copy" in c)
    first_look = next(i for i, c in enumerate(made)
                      if "lsjson" in c and f"gdrive:sessions/{ulid}" in c)
    assert first_look > first_copy, made       # 是送出後的確認 look，不是 push 自己列的
    # 不多傳一次：那一版 session.md 只 copy 一次
    assert _count_session_md_copies(tmp_path, ulid) == 1
    assert "import-787" in (world / "agora" / "sessions" / ulid / "session.md").read_text(encoding="utf-8")


def test_c1_append_path_no_whole_listing_and_one_copy(world, tmp_path, monkeypatch):
    """C-1（S2）：追加一筆 update 之後 push，cache.push 自己 0 次整庫、也不多傳一次。

    設計 §1.2 的陷阱：只放寬略過判斷時，略過分支會對「這一輪剛自己傳成功的 id」再做
    一次 look 與 mirror push，而 `_push_chunked` 無條件重送整份 session.md。這裡同時
    釘住「整庫 2 次（送出前、copy 前的再查；確認改定向，第 3 次要 PR-3 才拿掉）」
    「定向 look 只有確認那 1 次（不是 mirror push 的）」「session.md 只 copy 一次」。
    """
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_chunked(a, "append-787")
    store.stage(a, _header(ulid, "append-787"), "## user\nv2-787\n", b'{"x": 2}',
                update=True, kind="continue")
    copies_before = _count_session_md_copies(tmp_path, ulid)
    assert (a.outbox / ulid / "session.md").is_file()
    publish.REFUSED.clear()

    before = len(_calls(tmp_path))
    assert cache.push(a, [ulid], {}) == (1, 0)
    made = _calls(tmp_path)[before:]

    # C-13（PR-3）：送出前兩段改逐筆定向，整庫 0 次；確認也是定向（PR-2）
    assert _count_whole(made) == 0, made
    # 本輪已發布 ⇒ 沒有 mirror push；3 次 look = 送出前 2 次 ＋ 送出後確認 1 次
    assert _count_list_one(made, ulid) == 3, made
    assert _count_session_md_copies(tmp_path, ulid) == copies_before + 1
    # 雲端是剛送上去的那一版，不是 mirror 的舊版
    assert "v2-787" in (world / "agora" / "sessions" / ulid / "session.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# C-1(h'): 這一輪仍待送／有人正在比對 ⇒ 不上傳、同一句話
# ---------------------------------------------------------------------------

def test_c1h_waiting_in_left_is_not_pushed(world, tmp_path, monkeypatch, capsys):
    """C-1(h')：id 在 `push_outbox` 的回傳集合（left）裡 ⇒ 不上傳、Drive 不動。

    讓這一輪的 session.md copy 失敗，outbox 留下一筆 update；接著 push 的逐筆迴圈
    看到 `ulid in staged and ulid in left`，就該丟同一句錯誤、不進定向 look。
    """
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_chunked(a, "waiting-left")
    v1 = _drive_md5(world, ulid)
    store.stage(a, _header(ulid, "waiting-left"), "## user\nleft-v2\n", b'{"x": 2}',
                update=True, kind="continue")
    monkeypatch.setenv("FAKE_RCLONE_FAIL", f"{ulid}/session.md")   # 這一輪的 session.md 送不上去
    publish.REFUSED.clear()
    capsys.readouterr()
    before = len(_calls(tmp_path))

    assert cache.push(a, [ulid], {}) == (0, 1)
    made = _calls(tmp_path)[before:]
    err = capsys.readouterr().err
    assert "還沒上傳成功，仍在 outbox" in err, err
    assert f"agora-upload-failed agora:{ulid}" in err, err
    # 沒有做 mirror push：逐筆守門先擋下，所以沒有第三次 look（那會是 mirror push 的
    # 定向查詢）；這 2 次是 C-13 送出前的存在檢查與 copy 前狀態。Drive 上的 session.md
    # 還是前一版。
    assert _count_list_one(made, ulid) == 2, made
    assert _drive_md5(world, ulid) == v1
    assert _count_session_md_copies(tmp_path, ulid) == 1, _copies(tmp_path)


def test_c1h_done_marker_is_not_pushed(world, tmp_path, monkeypatch, capsys):
    """C-1(h')：另一個行程把 `outbox/<ULID>` 改名成 `.done-`（正在比對）⇒ 不上傳。

    這是 `waiting_ulids` 比 `(outbox/<ULID>).is_dir()` 嚴的地方（design #613）：
    改名成 `.done-` 之後 outbox 目錄已經不在，但那一版還沒上雲端。
    """
    a = _machine(tmp_path, "a", monkeypatch)
    ulid = _new_chunked(a, "done-marker")
    v1 = _drive_md5(world, ulid)
    # 本機 mirror 有一版新的：若守門失效、真的做了 mirror push，雲端內容會變
    mirror = a.mirror / ulid / "session.md"
    mirror.write_text(mirror.read_text(encoding="utf-8") + "\nmirror-newer-787\n", encoding="utf-8")

    original = store.progress

    def hook(*args, **kwargs):
        monkeypatch.setattr(store, "progress", original)
        done = a.outbox / f".done-{ulid}"        # 上傳器剛把 entry 收起來，還沒比對完
        done.mkdir(parents=True, exist_ok=True)
        (done / "session.md").write_text("---\n---\n", encoding="utf-8")
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "progress", hook)
    publish.REFUSED.clear()
    capsys.readouterr()
    before = len(_calls(tmp_path))

    assert cache.push(a, [ulid], {}) == (0, 1)
    made = _calls(tmp_path)[before:]
    err = capsys.readouterr().err
    assert "還沒上傳成功，仍在 outbox" in err, err
    assert f"agora-upload-failed agora:{ulid}" in err, err
    assert _count_list_one(made, ulid) == 0, made
    assert _drive_md5(world, ulid) == v1
    assert "mirror-newer-787" not in (
        world / "agora" / "sessions" / ulid / "session.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# C-1(b2): 沒有有效 id 的 push 不列整庫
# ---------------------------------------------------------------------------

def test_c1b2_invalid_only_push_does_no_listing(world, tmp_path, monkeypatch, capsys):
    """C-1(b2)：一筆有效 agora id 都沒有 ⇒ 一次 rclone 都不打，錯誤訊息不變。

    `_can_skip_listing` 本身仍回 False（#799 C-1(e) 的判斷契約不動）；變的是
    `cache.push` 不再拿一次沒有使用者可讀的整庫列表。
    """
    a = _machine(tmp_path, "a", monkeypatch)
    publish.REFUSED.clear()
    capsys.readouterr()
    before = len(_calls(tmp_path))

    assert cache.push(a, ["bad-id"], {}) == (0, 1)
    made = _calls(tmp_path)[before:]
    err = capsys.readouterr().err
    assert made == [], made
    assert "無效的 agora session id：bad-id" in err, err
    assert cache._can_skip_listing(a, set(), set(), False) is False
