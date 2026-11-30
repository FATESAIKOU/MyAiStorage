# #638：`pull` 的覆蓋拒絕要不要問活著的 `continue`

- 單：#638（d，架構師必經）。設計由架構師寫（**作者模式**）：架構師不審自己的設計，要由非作者照第 8 節的架構清單審過才算數。
- 依據的程式現況：`041280e`（#613 的 `_waiting` 已合）。**行號以這個 commit 為準**；引用的程式原樣照抄，省略處用 `…`。
- 版本：**v1**（2026-11-30）。狀態：設計提案，**建議以「作廢」關單**；若 PM 裁定要「pull 不碰活著的 continue」這條規則，第 9 節附錄 A 是完整規格。
- 寫法：讀碼＋暫存探針（`tests/unit/test_probe_638.py`，跑完刪除、未 commit；結果一次列在 2.3）。假 rclone，沒有連真的 Drive；沒有跑真的 `continue` agent（pending 鎖用 `flock` 造，與 `store.continuing` 問的是同一個鎖）。套附錄 A 的改動跑過的既有測試見 9.4。
- 結論先講：
  1. issue 寫的窗——「continue 開啟中，pull 把本機的列與 mirror 換成 Drive 的舊版」——**不成立**（2.1、2.2、2.3 的 A、B）。本機版本領先 Drive 的每一刻，`outbox/`、`.old-` 或 `.done-` 一定在（寫回一律 `stage` 之後才 `remember`，Drive 確認之前 entry 不會走），#613 的 `_waiting` 已經拒絕；`mirror_one` 下載的又是 Drive **當下**的檔案，不是列表的版本。
  2. 真正會壞的是**列表比這個 id 的寫回輪舊**：pull 先拿列表，continue 的一輪在之間送出並被確認，pull 用舊列表判 `raw_state` → 刪掉 mirror 的 `session.md` 與索引列。但這不是 continue 專屬（2.3 的 D 與 E 結果相同），而且是 D-49 R-2 已接受、下一次 sync／最後一次寫回會補回的窗（2.3 的 F）。
  3. 所以**不在 #638 加 `continuing`**（第 4 節）；建議作廢。要修真正的窗，另開 d（第 5 節），改的是「用舊列表判 raw」，不是 `continuing`。

## 1. 現況（讀碼）

### 1.1 覆蓋那一支：只看「還沒被 Drive 確認」，不看有沒有活著的 `continue`

`_pull_agora` 在 id 出現在列表上時，唯一的拒絕是 `_waiting`（`cache.py:260-266`，原樣）：

```python
    if _waiting(paths, ulid):
        # What is in the outbox is newer than anything on Drive: pulling would put
        # the older copy in the mirror and the session would go backwards (S2-7).
        # `waiting_ulids` also counts the `.done-` an uploader has set aside to
        # compare, which is the same "not on Drive yet" (design #613).
        _line(f"{ulid} 還沒上傳，不覆蓋本機這一份")
        return
```

`_waiting` 就是 `store.waiting_ulids` 的成員測試（`cache.py:216-225`），三種形狀（一般 entry、可放回的 `.old-`、上傳者認領中的 `.done-`）都算。它**不問** `store.continuing`——issue 的觀察正確。

### 1.2 `--not-exist-delete` 那一支：多問了 `continuing`

Drive 列表上沒有的 id（`cache.py:239-244`，原樣）：

```python
        if _waiting(paths, ulid):
            _line(f"{ulid} 還沒上傳，不能刪")
            return
        if store.continuing(paths, ulid):
            _line(f"{ulid} 正在接續，不能刪")
            return
```

`store.continuing`（`store.py:3138-3154`，原樣；docstring 的後半是重點）：

```python
def continuing(paths: Paths, ulid: str) -> bool:
    """A continue is running on this session right now (T1 3.1, review G1).

    The record's own lock, not its existence: a run whose agent is gone, or one
    whose `_finish` keeps failing, leaves the record behind for good, and a file
    that merely exists would keep that session from being marked, from being
    pulled away, and from being deleted - for ever.
    """
    path = paths.pending / f"{ulid}.json"
    if not path.exists():
        return False
    try:
        with open(path) as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True        # somebody holds it: a live continue (C1)
    return False           # nobody does: what is left of an interrupted one
```

它列出的三件事是「被標記、被 pull 走（刪除那一支）、被刪」——**沒有**「被覆蓋」。

### 1.3 pull 不會被 continue 的鎖擋住

`cache.py` 裡只有 `:242` 一處 `store.continuing`（上面 1.2）。pull 不拿上傳鎖（`store.hold_upload_lock` 只在 `push`，`cache.py:300-308`），也不拿 `pending/<ULID>.json` 的 flock；它只讀列表、寫索引與 mirror。所以活著的 continue 不會讓 pull「本來就進不去」——這不是擋法。

### 1.4 continue 開啟中的 mirror／索引列是什麼

寫回一律先 `stage`（outbox）再 `remember`（mirror＋索引），`cli._save`（`cli.py:262-268`，原樣）：

```python
    # change local-first-writes「還沒被 Drive 確認過的」: what is still waiting in the outbox
    # unmarked is a session Drive has never confirmed, so writing it back is still new.
    # Read before `stage`, which would leave a fresh folder that never has the marker.
    update = update and not store.never_confirmed(paths, _ulid_of(hdr["id"]))
    folder = store.stage(paths, hdr, body, raw, update=update, kind=kind, plan=plan)
    store.remember(paths, folder)
    return hdr["id"], _uploaded(paths, folder.name)
```

`remember` 在 `cli.py` 只有這一個呼叫點（`cli.py:267`）。continue 的每一輪寫回走 `_save_continue` → `_save`（`cli.py:1749-1751`）。兩件事由此決定：

- **寫回的 body 不讀 mirror**：`_save_continue` 的 `body = reading_of(agent, exported)`（`cli.py:1658`），來自 agent 自己的 session；下一輪的 header 讀索引那一列（`_write_target`：`hdr = index.header(ulid)`，`cli.py:1469`）。
- 所以 continue 開啟中的 mirror／索引列是它**最後一次已確認（或還在 outbox）的寫回**；還沒寫回的對話只在 agent 的 session 裡。pull 換掉 mirror／索引列，動到的是那份快照，不是未存的工作。

## 2. issue 的窗成不成立

### 2.1 本機比 Drive 新 ⇒ 一定有一個尚未確認的 entry

上傳者把 entry 改名成 `.done-<ULID>`、用 Drive 的 md5 比對通過之後才移除（`store.py:2587-2617`，原樣節錄）：

```python
        done = paths.outbox / f".done-{ulid}"
        try:
            folder.rename(done)                      # H1: compare what is *now* in there
…
        if now_md5 != sent_md5 or (sent_raw and now_raw != sent_raw):
            _put_back(done, folder)              # a newer version: it stays for the next round
…
        shutil.rmtree(done, ignore_errors=True)
```

`waiting_ulids` 把 outbox、可放回的 `.old-`、`.done-` 三種都算「還沒被 Drive 確認」（`store.py:1250-1257`；`.done-` 的定義在 `store.py:1236-1247`）。配合 1.4 的順序：**本機的 mirror／索引列領先 Drive 的整個期間，這個 id 都在 `waiting_ulids` 裡**，`_waiting` 已經拒絕，continue 也不例外（它的寫回沒有第二條路）。反過來，entry 一旦離開 outbox，Drive 就已經有同一個 md5。

### 2.2 pull 不會把 Drive 的舊版裝進 mirror

`mirror_one`（`store.py:1502-1513`，原樣）：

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

`files` 是 pull 这一次拿到的列表（`cache.py:167`：`remote = store._listing_with_md5(drive)   # once for the batch`）。列表只用來比 md5 與判 `raw_state`；**下載來源是 Drive 上那個路徑現在的樣子**（`Drive.download`：`self._run("copyto", f"gdrive:sessions/{ulid}/{name}", str(local))`，`store.py:718-721`）。所以 pull 不可能把「比 Drive 舊」的版本裝進 mirror；而「Drive 比本機舊」的正常情形就是 2.1 的「本機領先」＝有 entry＝已被拒絕（outbox entry 壞掉被 quarantine 成 `.bad` 是另一類，與 continue 無關，也不在 `waiting_ulids`）。

### 2.3 探針（一次列完）

暫存檔 `tests/unit/test_probe_638.py`，假 rclone；本機較新的版本用 `store.stage`＋`store.remember`＋`upload_batch` 造（等同一次已確認的寫回輪）；活著的 continue 用 `open(pending/<ULID>.json)` ＋ `fcntl.flock(LOCK_EX)` 造；「舊列表」用 `monkeypatch.setattr(store, "_listing_with_md5", …)` 回一個在寫回輪之前拿到的真列表（#613 探針的同一種時序）。每個案例都在同一個 commit 上先跑未改的程式，再套第 9 節附錄 A 的改動跑一次。

| 案例 | 時序 | 未改的程式 | 套附錄 A 後 |
|---|---|---|---|
| A | 活著的 continue；本機＝Drive（已確認）；列表新鮮 | `pull` 回 `(0, 0)`，印「已經是新的，略過」；列與 mirror 不動 | 回 `(1, 0)`，印「正在接續，不覆蓋本機這一份」；列與 mirror 不動 |
| B | 活著的 continue；本機的下一輪在 outbox（Drive 還是舊版） | `(1, 0)`，印「還沒上傳，不覆蓋本機這一份」；`outbox/<ULID>` 還在 | 同左（`_waiting` 先擋，`continuing` 沒被問到） |
| D | 活著的 continue；列表在寫回輪之前拿到（舊）；輪已送出並確認（Drive＝本機） | `(1, 0)`，印「雲端上的 raw 還沒齊，先不建索引」；**mirror 的 `session.md` 與索引列都不見** | `(1, 0)`，印「正在接續，不覆蓋本機這一份」；列與 mirror 仍是本機那一版 |
| E | 同 D，但**沒有** continue（別的寫回者） | 同 D：mirror 與索引列都不見 | **同 D（附錄 A 擋不到）**：mirror 與索引列都不見 |
| F | 先做 D，再看 continue 的下一輪與一次 sync | `_write_target(check_drive=False)` 回 `(<target>, {}, False)` → 這一輪不寫（`_keep_pending`）；之後 `store.sync` 把索引列與 mirror 補回（md5 與檔案都回來） | 同左（套附錄 A 後 D 不發生；D 真的發生時補回的路徑不變） |

（A、B 是「issue 的窗」；D、E、F 是第 3 節真正的窗。D 的「本機那一版」在本機是索引列的 md5；附錄 A 後我核對的是索引列 md5 與 mirror 的 `session.md` 文字都沒變。）

## 3. 真正會壞的窗：列表比這個 id 的寫回輪舊（不是 continue 專屬）

### 3.1 時序與程式

pull 的列表是**一個批次拿一次**（`cache.py:167`）。若這個 id 的寫回輪在列表之後送出並被確認：

1. `_waiting` 在判斷當下是 false（entry 已離開 outbox，`.done-` 已 rmtree）；
2. `mirror_one` 的本機 md5（那一輪的版本）≠ 舊列表的 md5 → `drive.download` 抓的是 **Drive 現在的檔**（也就是那一輪的版本，與本機相同）；
3. 但 `raw_state(下載到的 header 的 raw, 舊列表的 files)` 看到的是舊列表，新的段／raw 檔不在裡面 → `False`（`store.py:1509-1511`）→ 刪掉 mirror 的 `session.md`、`index.drop`；
4. `_pull_agora` 印「雲端上的 raw 還沒齊，先不建索引」（`cache.py:270-272`）。

所以實際發生的是**刪掉本機的列與 mirror**，不是 issue 寫的「換成舊版」——issue 的前提（本機較新、Drive 有舊版可以換進來）不成立（2.2），這裡是「下載到新的、判 raw 用舊的」。

### 3.2 探針 D、E、F 說明什麼

- **D 與 E 的結果相同**：有活著的 continue 只是它的一個子集；同一個窗對任何寫回者都成立（別的終端的一次 `edit`／`continue`／import 寫回，只要它的輪在列表之後被確認）。所以 `continuing` 不是這個窗的開關。
- **F**：被刪掉的那一輪之後，continue 的週期寫回輪會走 `_write_target` 的 `if not check_drive and hdr is None: return run.target, {}, False`（`cli.py:1478-1482`）→ `_write_one` 的 `if not is_new and not hdr: return _keep_pending(...)`（`cli.py:1591-1592`），**這一輪不寫**；下一次帶 `check_drive=True` 的寫回、或任何會跑 `store.sync` 的指令會把列與 mirror 補回（探針 F：補回後 md5 與檔案都在）。也就是說，這不是資料遺失，是「暫時看不到＋週期寫回暫停到下一次 sync／最後一次寫回」。
- 週期存檔暫停的機制不是 pull 造成的（`hdr is None` 的既有行為），但 pull 可以在一個正在跑的 continue 身上觸發它。這是第 5 節建議另外處理的理由。

### 3.3 這個窗已經被記錄、被接受

D-49 的 R-2 與總圖（`docs/architecture/overview.md:271`）已經寫了同一類：「上傳確認之後的 pull 若拿到舊列表仍會下載舊版（與 D-43 R-2 同類）」，當時的處置是「記錄，不做」（探針顯示這一類的實際效果是刪掉本機的列與 mirror、不是下載舊版：`mirror_one` 下載到的是 Drive 現有的檔，卻用舊列表判 `raw_state`；D-49 的 R-2 措辭不改，這是本文件補的觀察）。D-43 的 sync 也有同一類的界線（`_local_ahead` 只問 `waiting_ulids`／`Index.md5` 的變化，不問 `continuing`；`store.py:3297-3307`、`:3348`），sync 的 changed 迴圈在下載之後、`raw_state` 之前問 `_local_ahead`（`store.py:3426-3430`），那是 pull 沒有的「這一輪開始時」的快照；補它會是 pull 的列表／raw 判定問題，不是 `continuing`。

## 4. 為什麼不在 #638 加 `continuing`

1. **只擋一個子集**：真正的窗對所有寫回者成立（探針 E）；加了 `continuing` 只讓「活著的 continue」這一種寫回者不踩到，別的寫回者照樣踩，bug 還在。
2. **與 sync 不一致**：D-43 的 guard 刻意只問 `waiting_ulids`（`store.py:3348`），`_local_ahead` 也不問 `continuing`；pull 的覆蓋若多問一個，同一個「本機版本是否領先」的問題在兩個指令有兩套答案，而 continue 並不是讓本機領先的原因（2.1）。
3. **代價不對稱**：活著的 continue 可能跑數小時（headless），加了就是整段期間不能 pull 這個 id；而那種 pull 多數本來就是 no-op（探針 A：`(0,0)`）。花一個規則去拒絕一個不會改變什麼的操作，只在窄窗裡有保護。
4. **刪除那一支的 `continuing` 擋的是不可逆的事**：`--not-exist-delete` 走 `store.forget_local`（`store.py:3507-3516`），會刪索引列、mirror 與 cursor；之後這個 continue 的寫回目標解析不出來，工作會變成一個新 session（`_write_target` 的 rescue／mint 路徑）。覆蓋那一支沒有這種損失：寫回的 body 來自 agent 的 export（1.4），下一輪或 sync 會把本機補回（探針 F）。
5. **`continuing` 自己的語意**：docstring 列的是「被標記、被 pull 走、被刪」（1.2），不是「被覆蓋」；把它擴成第四件事要有自己的理由，不能只因為同一個函式。

## 5. 建議

- **以 `作廢` 關 #638**（AGENTS.md：不做以 not planned 關閉並加 `作廢`（前提不存在））：issue 寫的「換成舊版」不成立（2.1、2.2），剩下的窗不是 continue 的規則（第 4 節），而且已在 D-49 R-2 記錄、下一次 sync／最後一次寫回會補回（探針 F）。
- **要修真正的窗就另開 d**（影響所有寫回者；架構師必經）。方向（未設計、不是本單的契約）：`mirror_one` 判 `raw_state is False` 時，先用 `drive.list_one(ulid)` 拿當下的檔案再判一次（只在 False 這支多一次單查），或 pull 對這一個 id 重新列表；要改的是「用舊列表判 raw」，不是 `continuing`。要不要做、什麼時候做由 PM 排。
- **要「pull 不碰活著的 continue」這條產品規則**（與 `--not-exist-delete` 對稱、不是 bug 修法）：第 9 節附錄 A 是完整規格；採用與否由 PM 裁定，裁定採用後它就是一條要寫進 spec／測試的規則，不是重現測試。

## 6. 主 spec

不改。D-49 的 2.5 已經說明：`pull` 的刪除那一支有條文（`openspec/specs/session-sync/spec.md:78`），覆蓋那一支沒有、是 S2-7 的實作規則；本設計不改程式，沒有要補的條文。若 PM 選附錄 A，那是新規則，要不要補一條由 PM 決定。

## 7. 被捨棄的方案

- **加 `continuing` 到覆蓋那一支**（附錄 A）：不是本設計的主張，理由第 4 節；它擋不到探針 E。
- **把 `continuing` 併進 `_waiting`**：`--not-exist-delete` 的訊息會變成「還沒上傳，不能刪」（語意錯，continue 不等於等待上傳），而且 `_waiting` 是 D-49 與 sync guard 共用的「還沒被 Drive 確認」定義，不能混進「有人在寫」。
- **讓 pull 等 continue 結束或拿 pending 鎖**：pull 的契約沒有「等」；continue 可能很久或失敗（`continuing` 的 docstring 自己說了殘留記錄的情況）。刪除那一支的拒絕是既有行為，不是等待。
- **pull 之後補救（記下被換掉的列、下次寫回時比對）**：沒有東西可補——寫回的 body 是 agent 的 export，本來就是完整的；本機的列與 mirror 下一次 sync／寫回就會被 `remember` 或 `mirror_one` 重建。
- **在 `pull` 的 `fresh` 另外記一種結果**（例如 refused）：為了 1 個計數改回傳形狀，`_pull_agora` 的既有契約（#613 也不改它）要跟著動；附錄 A 用 `not store.continuing` 就夠。

## 8. 架構清單（給非作者審查者）

1. **模組切割**：沒有程式改動；沒有新模組、狀態檔、設定。
2. **介面**：沒有新公開名；`pull`／`_pull_agora`／`store.continuing`／`waiting_ulids`／`mirror_one` 的簽名與行為都不動。
3. **依賴方向**：不變（`cache → store`，沒有新邊、沒有環）。
4. **SOLID**：沒有新程式，不適用；若 PM 選附錄 A，覆蓋那一支多一個拒絕、`fresh` 多一個條件（A-C-6）。
5. **一致性**：與 D-49（pull 的等待判斷）、D-43（sync 的 guard）一致——「本機是否領先 Drive」在三個地方都用 `waiting_ulids`；`continuing` 留在它原本的三件事（1.2）。
6. **契約**：本文件沒有契約（不作改動）；若選附錄 A，A-C-1～A-C-6。
7. **不重做 #613／#610**：本文件確認 #613 的 `_waiting` 已涵蓋 continue 造成的「本機領先」，不改那兩張的任何一行。
8. **範圍**：建議作廢；若要改，附錄 A 一個實作 PR（只動 `cache.py`）。
9. **落點**：D-51 與總圖（`overview.md` 的 #613 一節與新增的小節）隨本設計在同一個 commit 更新。

## 9. 附錄 A（選項，不是本設計的主張；PM 若裁定做，這一節就是規格）

### 9.1 最小改法（`cache.py` 兩處，不新增名字）

```diff
                 fresh = (drive.fetched == before and bare in (remote or {})   # fetched nothing,
-                         and not _waiting(paths, bare) and index.header(bare) is not None)
+                         and not _waiting(paths, bare) and not store.continuing(paths, bare)
+                         and index.header(bare) is not None)
```

```diff
         _line(f"{ulid} 還沒上傳，不覆蓋本機這一份")
         return
+    if store.continuing(paths, ulid):
+        _line(f"{ulid} 正在接續，不覆蓋本機這一份")
+        return
```

沿用 `store.continuing`（既有公開名），不新增跨模組私有名；在判斷當下讀兩次（`_pull_agora` 一次、`fresh` 一次），不為批次快取，理由與 D-49 的三處相同。

### 9.2 契約

| # | 契約 |
|---|---|
| A-C-1 | 活著的 continue（`pending/<ULID>.json` 的 flock 被持有）、id 在列表上 → `_pull_agora` 不呼叫 `mirror_one`／`ensure_raw_file`／`index_file`、不呼叫 `Drive.download`、不寫索引列、不刪 mirror 的任何檔；mirror 與索引列保持呼叫前；stderr 恰一行 `<ULID> 正在接續，不覆蓋本機這一份`（`pull k/N` 的進度行照舊）；`pull` 回 `(1, 0)`；結束碼 0。**拒絕情境**：判斷回答之後 continue 才結束／才開始的窗看不到（A-R-1）；記錄存在但沒人持鎖 → `continuing` false，照常 pull（既有 G1，A-C-4）。 |
| A-C-2 | 同 A-C-1，但 Drive 那一版的 raw 在列表上不齊（`raw_state(...) is False` 的那一支）→ 索引列仍在、mirror 的 `session.md` 仍是本機那一版；stderr **沒有**「雲端上的 raw 還沒齊」。 |
| A-C-3 | `--not-exist-delete`：id 不在列表、活著的 continue → 既有行為不變（`正在接續，不能刪`）；id 在列表 → A-C-1 的拒絕（同一支）。 |
| A-C-4 | continue 不在（沒有記錄，或記錄存在但沒人持鎖）→ 行為與改動前相同：Drive 的版本下載進 mirror 並 `index.put`、`--not-exist-delete` 刪本機副本、`queued_for_trash` 的拒絕照舊。既有測試（9.4）綠。 |
| A-C-5 | A-C-1 的 id 在統計上算「拉下」：`(1, 0)`，不算 skipped，不印「已經是新的，略過」；一般 outbox（`_waiting`）的 `(1, 0)` 不變。 |
| A-C-6 | 範圍：只動 `src/agora/cache.py`（9.1 的兩處）與新測試檔；`store.continuing`、`store.waiting_ulids`、`store.mirror_one` 不動；沒有新的公開名、沒有跨模組私有名；依賴不變。由 `git diff` 與 9.3 的測試驗。 |

### 9.3 測試策略與清單

層級：單元（`tests/unit/`），假 rclone，時序用 `monkeypatch` 包 `store._listing_with_md5`；不連真的 Drive。新檔建議 `tests/unit/test_pull_continuing_638.py`，第一行照既有寫法 `import _guard`。驗收門檻由 PM 定。

| 契約 | 測試 |
|---|---|
| A-C-1 | **A-T-1**：v1 在 Drive 並拉進 mirror（`cache.pull`）；`pending/<ULID>.json` ＋ `fcntl.flock(LOCK_EX)`；`pull` → `(1, 0)`；stderr 有那一行；索引列的 md5 與 mirror 的 `session.md` 都沒變。**改壞驗證**：拿掉 9.1 的拒絕 → 回 `(0,0)` 且沒有那一行（我實測，2.3 的 A）。 |
| A-C-2 | **A-T-2**：同 A-T-1，但先拿一份舊列表（`store._listing_with_md5`），再做一輪 `stage`＋`remember`＋`upload_batch`（Drive 與本機都是 v2、outbox 空），掛上鎖、讓 `_listing_with_md5` 回那份舊列表；`pull` → `(1, 0)`、有那一行、索引列 md5 與 mirror 都是 v2。**改壞驗證**：拿掉拒絕 → 列與 mirror 被刪（我實測，2.3 的 D）。 |
| A-C-4 | **A-T-3**：沒有記錄、以及記錄存在但沒人持鎖兩種 → `pull` 照常（下載、索引），沒有拒絕行；後者與既有 `test_not_exist_delete_goes_through_when_the_pending_record_is_a_leftover` 同一個規則。 |
| A-C-5 | 併在 A-T-1 的 `(1,0)` 與「沒有『已經是新的，略過』」斷言。 |
| A-C-6 | `git diff --stat` 只有 `src/agora/cache.py` 與新測試檔。 |

**這個選項只擋 continue 那一種寫回者**：探針 E（沒有 continue）套了 9.1 之後結果不變（列與 mirror 仍被刪）——那是 3.1 的窗，要另開單，不在附錄 A。

### 9.4 會受影響的既有測試（我套了 9.1 跑過）

在 `041280e` 上套 9.1、跑完把 `cache.py` 還原（沒有 commit）：

| 檔案 | 為什麼相關 | 結果 |
|---|---|---|
| `tests/unit/test_cache.py` | pull／push 的全部案例，含 `test_pull_leaves_a_session_that_is_still_in_the_outbox_alone`、`test_not_exist_delete_keeps_a_session_being_continued`、`test_not_exist_delete_goes_through_when_the_pending_record_is_a_leftover` | 62 passed |
| `tests/unit/test_continue_directed_look.py`、`tests/unit/test_continue_round_child.py` | `continuing`／pending 的鄰近行為 | 137 passed |
| `tests/unit/test_cli_sync.py` | `.done-`／`.old-` 的上傳與同步 | 74 passed |

`grep` 過 `tests/unit/`：持有 pending 鎖又呼叫 `cache.pull` 的既有測試，只有 `--not-exist-delete`、而且 id 不在 Drive 列表上的那兩個（走的是 A-C-3 的既有路徑），沒有一個是「id 在列表上＋鎖被持有」。`test_tui.py`／`test_cli.py`／整合測試沒有在這裡跑；完整由實作 PR 的 CI 驗。

### 9.5 PR 切分

**一個實作 PR**：`src/agora/cache.py`（9.1）＋一個測試檔（9.3）。不含 spec（要補條文由 PM 決定）、不含 `store.py`、不含 docs；docs（本設計、D-51、總圖）在設計 PR。9.4 列出的測試檔綠，完整由 CI 驗。

### 9.6 殘留（選項採用時）

| # | 內容 | 誰決定 |
|---|---|---|
| A-R-1 | 拒絕回答之後到 continue 結束（或反過來）之間沒有鎖：`continuing` 回答 false 之後 continue 才開始，下一次 pull 照樣覆蓋；回答 true 之後 continue 剛好結束，這一次的 pull 白等一輪。與 D-49 R-1 同一個取捨。**沒驗到**。 | 架構師：記錄 |
| A-R-2 | 3.1 的窗對沒有 continue 的寫回者仍在（探針 E）；附錄 A 只擋 continue 這一種。 | PM（要不要另開 d） |
| A-R-3 | `continuing` 被讀兩次（`_pull_agora`、`fresh`）；兩次之間 continue 結束時，可能會印拒絕行而統計算 skipped。沒有資料效果。 | 架構師：記錄 |

## 10. 決策 D-51（提案）

見 `docs/architecture/decisions.md` 的 D-51：`pull` 的覆蓋拒絕**不**另問 `store.continuing`（#638 建議作廢）。本機版本領先 Drive 的每一刻都在 `waiting_ulids` 裡（`_save` 先 `stage` 後 `remember`，上傳者只在 Drive 的 md5 確認後移除 entry），continue 也不例外；`mirror_one` 下載的是 Drive 當下的檔案，不是列表的版本。剩下的窗是「列表比寫回輪舊」，對所有寫回者成立（探針 E），下一次 sync／最後一次寫回會補回（探針 F），屬 D-49 R-2 已接受的類；要修另開 d，改列表／raw 的判定，不是 `continuing`。若 PM 要「pull 不碰活著的 continue」這條產品規則，照本文件附錄 A，另立決定。
