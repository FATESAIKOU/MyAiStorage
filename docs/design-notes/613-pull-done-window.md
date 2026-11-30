# #613：`pull` 的「還沒上傳」要看 `waiting_ulids`（`.done-` 窄窗）

- 單：#613（d，架構師必經）。設計由架構師寫（**作者模式**）：架構師不審自己的設計，要由非作者照第 8 節的架構清單審過才算核准。
- 依據的程式現況：main `1c5acec`。**行號以這個 commit 為準**；引用的程式原樣照抄。
- 版本：**v2**（2026-11-30，第 1 次退回後修訂）。狀態：設計提案，等非作者確認（rev-91，只驗已修＋diff）。
- 寫法：讀碼＋我自己在 worktree 跑的探針（暫存測試檔，未 commit；結果見 1.5）。沒有跑真的 Drive、沒有跑整合測試。測試結果照實引用。
- 結論先講：**窗口成立**（1.3～1.5），不是作廢；最小改法只動 `src/agora/cache.py`（2.1），一個實作 PR（2.6）。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版：三處改用 `waiting_ulids`、C-1～C-7、T-1～T-4、D-49 與總圖 |
| v2 | 審查（中 1／低 2／低 3；J-613-3）後：R 清單補 R-7（殘留 `.done-` 只靠 sync 的 kick 自癒）並改準 R-3；D-49 補 pull 會把可放回的 `.old-` 放回 outbox 的副作用（設計 2.3）；2.6 去掉「其他行為一項都不變」，改成「列出的測試檔綠；完整 unit 與整合由實作 PR 的 CI 驗」。低 4（`pull` 的 `fresh` 在等待中仍算「拉下」）記下不改：那是既有行為、設計 1.5／2.1／C-5 已寫明與一般 outbox 相同 |

## 1. 現況與窗口

### 1.1 `pull` 問「這一筆還沒上傳」的三處，只看 `outbox/<ULID>`

三處都在 `src/agora/cache.py`，都是資料夾探測：

1. `pull` 的統計（`cache.py:172-173`）——決定這一筆算「拉下」還是「已經是新的，略過」：

```python
                fresh = (drive.fetched == before and bare in (remote or {})   # fetched nothing,
                         and not (paths.outbox / bare).is_dir() and index.header(bare) is not None)
```

2. `_pull_agora` 的 `--not-exist-delete` 拒絕（`cache.py:227-229`）——Drive 列表上沒有的 id，刪本機副本之前：

```python
        if (paths.outbox / ulid).is_dir():
            _line(f"{ulid} 還沒上傳，不能刪")
            return
```

3. `_pull_agora` 的覆蓋拒絕（`cache.py:248-252`）——Drive 列表上有的 id，交給 `mirror_one` 之前：

```python
    if (paths.outbox / ulid).is_dir():
        # What is in the outbox is newer than anything on Drive: pulling would put
        # the older copy in the mirror and the session would go backwards (S2-7).
        _line(f"{ulid} 還沒上傳，不覆蓋本機這一份")
        return
```

`pull` 的 docstring 自己也是這個意思（`cache.py:143-148`）：

> (Q1). `--not-exist-delete` is that call: the local copy goes, except when the session is still in the outbox or a continue is running on it - work that has not reached Drive yet is not something to tidy away.

`pull` 這條路徑上沒有別的擋法：`queued_for_trash` 只擋正在刪除的；`continuing` 只在 `--not-exist-delete` 的分支、而且只看 `pending/<ulid>.json` 的鎖（不看 outbox）；`mirror_one` 自己不問本機版本；`recover_pending`（每個指令都會跑）處理的是 `pending/` 的記錄，不碰 outbox 的 `.done-`、也不擋 pull；`store.sync`／`_index_outbox` 不在 pull 的呼叫鏈上。

### 1.2 「還沒被 Drive 確認」的定義是 `waiting_ulids`，它包含 `.done-`

`store.waiting_ulids`（`store.py:1250-1257`）：

```python
def waiting_ulids(paths: Paths) -> set[str]:
    """Everything not yet confirmed on Drive: the outbox plus what was set aside (K1).

    For the commands that do not send - starting the uploader, the reminders, sync
    keeping its hands off the mirror. The ones that send hold the lock, put the set-aside
    ones back first, and use `outbox_ulids`.
    """
    return outbox_ulids(paths) | set(_set_aside(paths))
```

`_set_aside`（`store.py:1236-1247`）就是上傳者認領中的 `.done-<ULID>`（沒有 `outbox/<ULID>` 並存時）：

```python
def _set_aside(paths: Paths) -> dict[str, Path]:
    """`.done-<ULID>` with no `outbox/<ULID>` next to it: {ULID: folder}.

    Either an uploader comparing it right now, or one that died between the rename and
    the comparison (T3-final4 K1). Until an uploader has confirmed it, that version is
    not on Drive as far as anybody else knows - and only the lock holder may put it
    back (`restore_done`), so everybody else reads it where it is.
    """
```

`outbox_ulids` 另外會把可放回的 `.old-<ULID>` 放回 `outbox/<ULID>`（`store.py:1212-1214`）。所以三種形狀——一般 entry、`.old-`、`.done-`——`waiting_ulids` 都算「還沒上傳」；1.1 的三處只看第一種。

### 1.3 窗口：上傳者把 entry 改名成 `.done-` 之後、確認之前

上傳者送完段與 `session.md`、用列表核對過段之後，把 entry 認領成 `.done-<ULID>` 再讀一次本機的 md5 才確認（`store.py:2587-2589`）：

```python
        done = paths.outbox / f".done-{ulid}"
        try:
            folder.rename(done)                      # H1: compare what is *now* in there
```

確認成功才 `shutil.rmtree(done, ...)`（`store.py:2617`）；中間失敗就 `_put_back`（`store.py:2598`、`2602`）。`stage` 也刻意不碰它（`store.py:1102-1105`）：

```python
        # `.done-<ULID>` is left alone (review R1): an uploader may be comparing it right
        # now, and what it holds is a version that was current a moment ago - deleting it
        # loses an edit. Whoever finds `outbox/<ULID>` already there drops it instead:
        # `_rename_back` while comparing, `restore_done` when the background takes the lock.
```

所以在「改名之後、確認之前」，本機有一版沒被確認（`waiting_ulids` 看得到），但 `outbox/<ULID>` 不在（1.1 的三處看不到）。`pull` 的列表是一次拿的、之後才逐一處理 id（`cache.py:167`），上傳者可以在這兩者之間認領；Drive 上的版本也可能是舊的（列表在上傳之前拿的）。`--not-exist-delete` 的分支同理：列表上沒有它，不代表本機那一版已經上傳過。

### 1.4 在那個窗口，`mirror_one` 會丟掉或覆蓋本機較新的列

`_pull_agora` 通過 1.1 的第 3 處之後呼叫 `mirror_one`（`cache.py:256`）。`mirror_one`（`store.py:1502-1513`）：

```python
    local = paths.mirror / ulid / "session.md"
    if not (local.exists() and md5_file(local) == files.get("session.md")):
        drive.download(ulid, "session.md", local)
    hdr, body = h.split_document(local.read_text(encoding="utf-8"))
    # False: the raw is not whole on Drive yet - out of the mirror and the index (G3).
    # None: a raw this version does not read (legacy / unknown layout) - kept and
    # indexed like any other session, only its raw is unusable (design C.3, E.1).
    if raw_state(h.agora_of(hdr).get("raw"), files) is False:
        local.unlink(missing_ok=True)
        index.drop(ulid)
        return None
    index.put(ulid, files.get("session.md"), hdr, body)
```

本機 mirror 是較新的 v2、列表是 Drive 的 v1（md5 不同）時，`mirror_one` 的結果：

- 先 `drive.download` 把 v1 蓋進 mirror；v1 的 raw 在列表上齊 → `index.put(ulid, files.get("session.md"), hdr, body)` 再用**列表的舊 md5 與舊 header／body** 蓋掉索引列（**覆蓋**）。
- 先 `drive.download` 把 v1 蓋進 mirror；v1 的 raw 在列表上不齊 → `local.unlink`＋`index.drop`（**丟掉** mirror 與索引列）；`_pull_agora` 再說「雲端上的 raw 還沒齊」（`cache.py:257-259`）。
- md5 相同（本機就是列表那一版）→ 不下載，`index.put` 只是用同一份內容重寫索引列，不是這一節的問題。

之後 `_pull_agora` 還會 `store.ensure_raw_file`（`cache.py:264`）與 `store.index_file`（`cache.py:267`），把 mirror 的 raw 與索引列再校成舊版。`--not-exist-delete` 的分支則是 `store.forget_local(paths, ulid)`（`cache.py:245`，清索引列與 mirror）——**丟掉**。

### 1.5 重現（探針）與結果

三個案例都在暫存 worktree 跑（`tests/unit/` 下的臨時檔，跑完刪除，沒有 commit）。時序照真實情況造：`pull` 先拿列表；`store._listing_with_md5` 的替身拿到真列表之後，才把 `outbox/<ULID>` 改名成 `.done-<ULID>`（模擬「列表之後、pull 使用之前，上傳者認領」）。本機的較新版用 `stage`＋`remember` 造（`_save` 的順序）。

| 案例 | 未修改的程式 | 修改後 |
|---|---|---|
| R1：Drive 有 v1、本機 v2 在 `.done-`、`pull` | 索引列與 mirror 的 md5 都變成 v1；印 `pull 1/1`，沒有拒絕行 | 印 `<ULID> 還沒上傳，不覆蓋本機這一份`；索引列與 mirror 仍是 v2；`.done-` 還在；回傳 `(1, 0)` |
| R2：同 R1，但 v1 的段在 Drive 上已被刪（`mirror_one` 會走 `False` 分支） | 印 `<ULID> 雲端上的 raw 還沒齊，先不建索引`；mirror 的 `session.md` 與索引列都不見 | 印「還沒上傳，不覆蓋本機這一份」；mirror 與索引列都還在 |
| R3：新 session 第一次寫回在 `.done-`、列表上沒有它、`pull --not-exist-delete` | 印 `<ULID> 雲端沒有，本機的副本已刪`；mirror 與索引列都不見 | 印 `<ULID> 還沒上傳，不能刪`；mirror 與索引列都還在 |

修改前的結果：R1 的 `(1, 0)` 斷言仍然通過（它下載了舊版，所以 `fresh` 為假），但 mirror 與索引列都變成 v1；R2、R3 的探針是印出結果再核對（兩者都是上面「未修改」欄的結果，不是斷言）。修改後：R1 的斷言通過，R2／R3 的核對都符合第 3 節。三個案例都在**同一個 commit** 上先跑原版、再套 2.1 的改動各跑一次；R1 另外跑了「只改第 2、3 點」的變體，不是推論。

只改 2.1 的第 2、3 點、不改第 1 點時，`pull` 會印「已經是新的，略過」並回傳 `(0, 0)`——和一般 outbox 的情形（回傳 `(1, 0)`）不一致；所以 2.1 的第 1 點也要改（契約 C-5）。

### 1.6 與 #610 的關係（不重做）

#610 已合（PR #614；設計 `docs/design-notes/610-recall-miss-after-writeback.md` v2、第 12 節；D-43）。它修的是 `store.sync`：列表之前讀 `before`（`Index.known`）與 `guard`（`waiting_ulids`），changed 迴圈與未完成捷徑在丟列／蓋列／刪 mirror 之前問 `_local_ahead`；`_index_outbox` 的行為也照舊。那些程式與本單無關：

- `store.sync` 的 changed 迴圈不呼叫 `mirror_one`；這個窗在 `cache._pull_agora` 的 `mirror_one`，sync 不會走到。
- `_local_ahead(paths, index, ulid, guard, before)` 需要 pull 沒有的「這一輪開始時」的 `before`／`guard`；pull 只有「給的 id」與一次列表。把 #610 的機制搬進 pull 會多一份同類判斷與一次列表前的快照，但 pull 的規則本來就只是「這一筆還在上傳就不動」（S2-7），缺的只是判斷的範圍。
- 本單**不改** D-43 與 sync 的任何一行；D-49 只記錄 pull 的範圍。

## 2. 設計

### 2.1 最小改法：一行共用判斷＋三個呼叫點

在 `cache.py` 加一個模組私有的具名判斷（放在 `_pull_agora` 之前），三處都呼叫它：

```python
def _waiting(paths: store.Paths, ulid: str) -> bool:
    """True when a version of this id has not been confirmed on Drive yet.

    The same answer the sync guard uses (#610): `store.waiting_ulids` is the one
    definition of "not on Drive yet" - a plain outbox entry, a `.old-` a crashed
    stage left, or a `.done-` an uploader set aside to compare (H1). Read at the
    moment of the decision, never cached for the batch: an uploader can claim the
    entry between two ids, and a write-back can start after the listing was taken.
    """
    return ulid in store.waiting_ulids(paths)
```

**完整的改動清單只在這裡寫一次**（其他節只指回這張表）：

| # | 位置（`1c5acec`） | 現在 | 改成 | 使用者看到 |
|---|---|---|---|---|
| 1 | `pull` 的 `fresh`，`cache.py:172-173` | `not (paths.outbox / bare).is_dir()` | `not _waiting(paths, bare)` | 與一般 outbox 一樣算「拉下」；不印「已經是新的，略過」 |
| 2 | `_pull_agora` 的 `--not-exist-delete` 拒絕，`cache.py:227` | `if (paths.outbox / ulid).is_dir():` | `if _waiting(paths, ulid):` | `<ULID> 還沒上傳，不能刪`（逐字不變） |
| 3 | `_pull_agora` 的覆蓋拒絕，`cache.py:248` | `if (paths.outbox / ulid).is_dir():` | `if _waiting(paths, ulid):` | `<ULID> 還沒上傳，不覆蓋本機這一份`（逐字不變） |

第 3 處的註解（`cache.py:249-250`）順手把「set-aside 也算」補一句是選用的文字，不影響任何契約。三處都**在當下讀**：不為整個批次快取一份集合（上傳者可以在兩個 id 之間認領；寫回也可以在列表之後才發生）。

### 2.2 為什麼放 `cache.py`、不新增公開名

- `store.waiting_ulids` 已經公開，而且就是「還沒被 Drive 確認」的定義；不需要第二個公開入口，也不需要在 `store` 多一個只給一個呼叫模組用的名字。
- `cache.py` 的三處是**同一個決定**（「這一筆還在等待，pull 不動它」），用一個模組私有的 `_waiting` 具名，不新增跨模組的私有名（#624 的方向是減少那些名字）。
- **不用 `store.never_confirmed`**：語意不同——它在 `.done-<ULID>` 存在時回 `False`（`store.py:1569-1570`，那是「有人正在比對，不能替它判斷 Drive 有沒有」）；pull 要的是「還沒被確認」，`.done-` 反而是它的主要案例。
- **不用 `store.outbox_folders`**：那是 `migrate inventory` 用的「完全不 rename」版本；pull 不是那類指令，而 `waiting_ulids` 的 `.old-` 修復（放回）正是 `sync`、TUI、提醒等讀取方既有行為。

### 2.3 副作用與成本

- `waiting_ulids` 每問一次會掃 `outbox/`（一般 entry、`.old-*`、`.done-*`），且會把可放回的 `.old-<ULID>` 放回 `outbox/<ULID>`（`store.py:1212-1214`）。**pull 以前不會做這個修復，現在會**；那是 `stage` 崩在兩次 rename 之間留下的前一版，放回是它本來的意思。
- 一個 id 最多問兩次（`_pull_agora` 一次、`pull` 的 `fresh` 一次）；批次有 N 個 id 就是 2N 次目錄掃描。pull 是 id 形狀（規格 T1 R5：沒有 `--all`，不給 id 會報錯），outbox 通常只有幾筆，成本可接受；答案必須是當下的，**不做批次快取**。
- 不寫索引、不寫 mirror、不新增狀態檔或設定。

### 2.4 不做的事

- 不改 `store.mirror_one`：它的契約是「把一個 Drive 有的 session 放進 mirror 與索引」，`None` 已經有「不齊」的意思，拒絕與統計由呼叫端措辭（1.1 的訊息）。把判斷放進去要多一個回傳值、而且 `--not-exist-delete` 那一支根本不會走到它。
- 不改 `store.sync`／`_local_ahead`／`_index_outbox`（1.6）。
- 不改 `push` 裡三處 `(paths.outbox / ulid).is_dir()`（`cache.py:105` 的 `_arrived_late`、`:320` 的「仍在 outbox」、`:357` 的 `_revive_count`）：它們是「這一輪有沒有晚到的 entry」「這一筆送出後還在不在 outbox」「要復活幾個」的意思，方向是送出，不是刪或覆蓋本機的列；本單的缺口是 pull 的刪除／覆蓋，push 不在完成判準內，要改另開單。
- 不比 `updated_at`、不加帳本、不在 `remember` 與 pull 之間加鎖（取捨與 #610 R-1 相同，見第 6 節）。
- 不動 `store.py`（連 docstring 都不改）：`waiting_ulids` 的用途清單是舉例，不是封閉清單；要補一句是選用的文字，不列入契約。

### 2.5 主 spec

**不需要改。** 主 spec 已經寫了 pull 的這一條（`openspec/specs/session-sync/spec.md:78`）：

> `pull --not-exist-delete` MUST 刪掉給的 id 中雲端沒有的本機副本；在 outbox 或接續中的 MUST NOT 被刪，並印出原因。

`.done-<ULID>` 是 `outbox/` 底下的一個資料夾，本來就在「在 outbox」的範圍內；同一份 spec 對同步的那一條也把 `.done-` 明寫進第一類（`spec.md:463`：「這一輪同步開始時該 Session 還在 outbox（或被暫存為 `.old-`／`.done-`）」）。所以這是**程式沒照 spec 做**，不是 spec 缺條文。覆蓋的那一支（1.1 第 3 點）主 spec 沒有對應條文，是 S2-7 的實作規則；要不要補一條由 PM 決定，本設計不要求（不補也不影響本單）。

### 2.6 PR 切分

**一個實作 PR**（預期就是一個）：`src/agora/cache.py`（`_waiting`＋三處，2.1）＋一個測試檔（第 4 節）＋選用的註解一句。不含 spec、不含 `store.py`、不含 docs；docs（本設計、D-49、總圖）在設計 PR。單獨可合：它只把三處既有判斷從「一般 entry」擴到 `waiting_ulids` 的另外兩種形狀；第 5 節列出的測試檔綠，完整 unit 與整合由實作 PR 的 CI 驗。

## 3. 契約

用語：「**等待中**」＝ 在判斷當下 `ulid in store.waiting_ulids(paths)`（一般 `outbox/<ULID>`、可放回的 `.old-<ULID>`、set-aside 的 `.done-<ULID>` 三種形狀，見 1.2）。「列表」＝ `pull` 這次拿到的 Drive 檔案清單（`remote`）。每條都以 `cache.pull(paths, [ulid], {})`（或命令列同一個路徑）為前提。

| # | 契約 |
|---|---|
| C-1 | ulid 等待中、列表上有它、列表的 `session.md` md5 與本機索引列不同 → `pull` 不呼叫 `mirror_one`／`ensure_raw_file`／`index_file`、不呼叫 `Drive.download`、不寫索引列、不刪 mirror 的任何檔；mirror 目錄的內容與索引列都保持呼叫前的版本；stderr 有一行（恰一次）`<ULID> 還沒上傳，不覆蓋本機這一份`（`pull k/N` 的進度行照舊）；回傳 `(1, 0)`；結束碼 0。**拒絕情境**：上傳在 `_waiting` 之前就完成、`.done-` 已被拿掉時，這一條看不到它；列表若是舊的，仍會下載舊版——那是判斷本身的窗（R-2）。 |
| C-2 | 同 C-1，但 Drive 那一版的 raw 在列表上不齊（`raw_state(...) is False`，也就是 `mirror_one` 會回 `None` 的那一支）→ 索引列仍在、mirror 的 `session.md` 仍是本機那一版；stderr **沒有** `<ULID> 雲端上的 raw 還沒齊，先不建索引`。 |
| C-3 | ulid 不在列表上、等待中、`pull --not-exist-delete` → 不呼叫 `store.forget_local`、不呼叫 `store.really_gone`（不對這個 id 做單查）；索引列與 mirror 都還在；stderr 有一行（恰一次）`<ULID> 還沒上傳，不能刪`（`pull k/N` 的進度行照舊）；結束碼 0。 |
| C-4 | C-1～C-3 對三種形狀都成立：一般 `outbox/<ULID>`（既有行為，留作迴歸）、`.old-<ULID>`（無 `outbox/<ULID>`、無 `.tmp-<ULID>`）、`.done-<ULID>`（無 `outbox/<ULID>`）；訊息逐字相同。`.old-` 的情況在判斷之前會被 `waiting_ulids` 放回 `outbox/<ULID>`（既有行為），pull 結束後 `outbox/<ULID>` 存在、`.old-<ULID>` 不在。 |
| C-5 | C-1／C-2 的 id 在 `pull` 的統計與一般 outbox 的情形相同：回傳 `(1, 0)`，stderr 沒有「已經是新的，略過」。 |
| C-6 | 不在等待中的 id 行為與改動前相同：Drive 的版本會下載進 mirror 並 `index.put`（正常的 pull）、`--not-exist-delete` 會刪本機副本、列表上沒有的 id 在沒加 flag 時只印一行並離開、`queued_for_trash`／`continuing` 的拒絕照舊。既有測試（第 5 節）原樣綠。 |
| C-7 | 改動範圍：只動 `src/agora/cache.py`（一個模組私有的 `_waiting` 與 2.1 的三處）與新測試檔；`store.waiting_ulids`、`store.mirror_one`、`store.sync`、`store._local_ahead`、`store.outbox_ulids` 的程式與行為不變；沒有新的公開名、沒有跨模組私有名；依賴方向不變（`cache → store`，沒有新邊、沒有環）。由 `git diff` 與第 5 節的測試驗，不另寫測試。 |

## 4. 測試策略與重現測試清單

層級：單元（`tests/unit/`），假 rclone（`tests/fakes/fake_rclone.py`），時序用 monkeypatch 包 `store._listing_with_md5`；不連真的 Drive。新檔建議 `tests/unit/test_pull_done_window_613.py`，第一行照既有寫法 `import _guard`。驗收門檻由 PM 定。

| 契約 | 測試 |
|---|---|
| C-1 | **T-1（主重現，R1）**：v1 已在 Drive 並拉進 mirror（`cache.pull`）；`stage`＋`remember` 寫 v2；`_listing_with_md5` 的替身先拿真列表，再把 `outbox/<ULID>` 改名成 `.done-<ULID>`，回傳那份列表（列表是 v1 的）。`pull` 之後：回傳 `(1, 0)`；stderr 有那一行；`Index.md5` 與 mirror 的 `session.md` md5 都等於 v2；`outbox/.done-<ULID>` 還在 |
| C-2 | **T-2（R2）**：同 T-1，但在 pull 之前把 Drive 上 v1 的段檔刪掉（只留 `session.md`）；斷言 mirror 與索引列都還在、md5 是 v2，且 stderr 沒有「raw 還沒齊」那一行 |
| C-3 | **T-3（R3）**：Drive 上先放另一個 session（讓 `sessions/` 存在）；新 session `stage`＋`remember`、列表上沒有它；同一個替身在列表之後把它改名成 `.done-`。`pull --not-exist-delete` 之後：mirror 與索引列都還在、stderr 有「還沒上傳，不能刪」；可選：`monkeypatch.setattr(store, "really_gone", spy)` 斷言沒被呼叫 |
| C-4 | **T-4**：把 T-1 的 `.done-` 換成 `.old-`（`(outbox/<ULID>).rename(outbox/".old-<ULID>")`，不留 `outbox/` 與 `.tmp-`）；`pull` 之後斷言拒絕、`outbox/<ULID>` 存在、`.old-` 不在。一般 entry 的形狀用既有 `test_pull_leaves_a_session_that_is_still_in_the_outbox_alone` 當迴歸 |
| C-5 | 併在 T-1／T-2 的 `(1, 0)` 與「沒有『已經是新的，略過』」斷言；**改壞驗證**：只做 2.1 的第 2、3 點、不改第 1 點 → T-1 回 `(0, 0)` 紅（我實測過） |
| C-6 | 第 5 節的既有測試原樣綠；`test_pull_brings_one_session_down_with_its_raw_and_says_k_of_n`、`test_pull_of_one_that_is_already_fresh_asks_rclone_for_nothing`、`test_not_exist_delete_drops_the_local_copy` 是正對照 |
| C-7 | `git diff --stat` 只有 `src/agora/cache.py` 與新測試檔；`monkeypatch`／`inspect` 不需要 |

**改壞驗證（實作者至少跑前兩項）**：把 `_waiting` 改回 `(paths.outbox / ulid).is_dir()` → T-1／T-2／T-3 紅；把 `_waiting` 改成 `ulid in store.outbox_ulids(paths)` → T-1 紅（`.done-` 不在 `outbox_ulids`）；只做 2.1 的第 2、3 點、不改第 1 點 → T-1 回 `(0, 0)` 紅；只做第 1 點、不改第 2、3 點 → T-1／T-2／T-3 的 mirror／索引列斷言紅。

## 5. 會受影響的既有測試

我在 `1c5acec` 的 worktree 上、套了 2.1 的最小改動後跑過（跑完把 `cache.py` 還原，沒有 commit），**全部原樣綠，沒有任何測試需要改**：

| 檔案 | 為什麼相關 | 結果 |
|---|---|---|
| `tests/unit/test_cache.py` | pull／push 的全部案例，含 `test_pull_leaves_a_session_that_is_still_in_the_outbox_alone`、`test_not_exist_delete_keeps_what_has_not_been_uploaded` | 62 passed |
| `tests/unit/test_cli_sync.py` | `.done-`／`.old-` 的上傳與同步行為 | 74 passed |
| `tests/unit/test_directed_confirm.py`、`tests/unit/test_cli.py` | `pull --not-exist-delete` 的單查與 CLI 路徑 | 157 passed |
| `tests/unit/test_tui.py` | 互動模式的 pull | 192 passed |
| `tests/unit/test_continue_directed_look.py`、`tests/unit/test_continue_round_child.py`、`tests/unit/test_segment_write.py` | `waiting_ulids`／outbox 形狀的鄰近行為 | 206 passed |

整合測試（`tests/integration/test_pull_push.py` 等）**沒有跑**：那組連真的 Drive。實作 PR 的 CI 照常跑。

## 6. 風險、殘留與未決

| # | 內容 | 誰決定 |
|---|---|---|
| R-1 | 判斷（`_waiting`）回答之後到 `mirror_one`／`forget_local` 之間沒有鎖，別的行程仍可能在這段寫回或認領（推論：兩個本機操作之間，很短）。消除要跨行程鎖，與 #610 R-1 同一個取捨。**沒驗到**實際發生。 | 架構師：這張不做 |
| R-2 | 上傳確認在 `_waiting` 之前完成（`.done-` 已不在）時，這一次的判斷看不到它；列表若是舊的，仍會下載舊版。與 #610 R-2 同類（確認之後才開始的同步若拿到舊列表）。pull 每次重新列表，視窗比 sync 的更小。**沒驗到**。 | 架構師：記錄，不做 |
| R-3 | 被拒絕的 id 要等它離開 outbox 之後的下一次 pull／同步才收到 Drive 的變化（例如別台寫了更新的版本）。一般情形上傳完成就會離開；殘留的 `.done-` 要等人跑 sync 的 kick（R-7）。代價與 S2-7、#610 C-7 相同，不新增規則。 | 架構師：記錄 |
| R-4 | `stage` 崩在兩次 rename 之間（`.old-<ULID>` 與 `.tmp-<ULID>` 同在）時，`waiting_ulids` 看不到這一筆（`_restorable_old` 排除有 `.tmp-` 的）；那是 `waiting_ulids` 既有的界線，sync 的 guard 也一樣。**沒驗到**。 | 架構師：記錄，不在這張 |
| R-5 | `pull` 的**覆蓋**拒絕不問 `store.continuing`（活著的 continue 的寫回還沒進 outbox）；那是既有的、與 `.done-` 不同的窗（`--not-exist-delete` 那一支有問）。要不要另開 d 由 PM 決定。 | PM |
| R-6 | 主 spec 是否替「覆蓋」那一支補一條（2.5）。 | PM |
| R-7 | 上傳者已用列表核對過段（Drive 上已有這一版）、把 entry 改名成 `.done-<ULID>` 再比對本機 md5 通過之後，在 `shutil.rmtree(done)` 之前崩潰時，`.done-` 會留下（`store.py:2613-2617` 的「確認 → rmtree」順序；`_fault("after-confirm")` 在 rmtree 之後，這個窗沒有故障點）。`_set_aside`（`store.py:1236-1247`）仍把它算成「還沒被確認」，所以 `pull` 會一直拒絕這個 id；`pull` 本身不 kick，要等有人跑 `store.sync`：`kick_uploader`（`store.py:3342-3343`）起背景，背景拿到鎖後跑 `restore_done`（`store.py:1179-1191`；`background.py:94`），把它放回 `outbox/<ULID>` 重送，確認後才離開。這是保守方向、不是資料風險（拒絕不丟資料，只延後收到 Drive 的變化）。**沒驗到**實際崩潰。 | 架構師：記錄 |

## 7. 被捨棄的方案

- **把判斷放進 `store.mirror_one`**：它會多一個結果形狀，`--not-exist-delete` 那一支也不會經過它；而且拒絕的理由（「還沒上傳」）是呼叫端的措辭。
- **在 `store` 新增公開的單筆判斷**（例如 `store.waiting(paths, ulid)`）：只為一個呼叫模組；`waiting_ulids` 已經是定義，cache 內一行具名即可。
- **整批先算一次 `waiting_ulids` 快取**：上傳者可以在批次中間認領、寫回可以在列表之後才發生；快取會漏掉或誤擋。成本可接受（2.3）。
- **把 #610 的 `before`／`guard`／`_local_ahead` 搬進 pull**：pull 沒有「這一輪」的概念，也沒有 sync 的 changed 迴圈；會多一份同類判斷與一次列表前的快照，而本單的缺口只是判斷範圍（1.6）。
- **在 pull 之後補救**（呼叫 `_index_outbox` 或重讀 `.done-` 把列寫回）：會讓 pull 寫索引／mirror，還要處理「Drive 那一版剛好也是新的」；在套用之前擋住更簡單，而且 mirror 一個位元組都不用動。
- **讓 pull 等上傳完成或拿上傳鎖**：pull 的契約沒有「等」，而且上傳可能很久或失敗；擋住是既有行為（S2-7）。

## 8. 架構清單（給非作者審查者）

1. **模組切割**：只動 `cache.py`（一個模組私有的 `_waiting` 與三處呼叫）；沒有新模組、狀態檔、設定；`store.py` 一行都不動（2.1、2.4）。
2. **介面**：沒有新的公開介面；`cache.pull`／`cache._pull_agora` 的簽名與回傳不變；使用者看到的只有三種既有訊息與統計（2.1 的表、C-1～C-5）。
3. **依賴方向**：`cache → store`（既有），沒有新邊、沒有環（C-7）。
4. **SOLID**：S——`_waiting` 只回答一個是非題，不寫任何東西；O——新的等待形狀由 `waiting_ulids` 決定，pull 不必跟著改；I——不新增介面，沿用既有的 `waiting_ulids`（回傳集合，pull 只做成員測試；見 2.2 為何不另開單筆入口）；D——`cache` 依賴 `store` 的公開名，沒有反向依賴。L 不適用。
5. **一致性**：與 sync 的 guard（#610）、`--not-exist-delete` 的既有規則（spec `session-sync:78`）、背景與提醒用的 `waiting_ulids` 同一個定義；`.old-` 的修復沿用既有行為（2.3）。
6. **契約**：C-1～C-7 逐條對到第 4 節；沒有消除的窗寫在 R-1～R-5。
7. **不重做 #610**：sync 的 changed 迴圈不經過 `mirror_one`；本單不改 `_local_ahead`、`before`／`guard`、`_index_outbox`（1.6）。
8. **範圍**：一個實作 PR（2.6）；主 spec 不改（2.5）；push 與 `stage` 的殘留（R-4、2.4）不在這張。
9. 決策 D-49 與總圖隨本設計在同一個 commit 更新（第 9 節、`docs/architecture/overview.md`）。

## 9. 決策 D-49（提案）

`pull` 的「這一筆還沒上傳」一律用 `ulid in store.waiting_ulids(paths)`（一般 entry、可放回的 `.old-`、上傳者認領中的 `.done-`）；三處：`pull` 的 `fresh`、`_pull_agora` 的 `--not-exist-delete` 拒絕、`_pull_agora` 的覆蓋拒絕；在當下讀、不為批次快取；`cache.py` 內一個模組私有的 `_waiting` 具名這一行，不新增公開名或跨模組私有名；`store` 與 push 的判斷不動。完整的決定、理由、誰決定與出處寫在 `docs/architecture/decisions.md` 的 D-49 一列（與本文件同一個 PR）。
