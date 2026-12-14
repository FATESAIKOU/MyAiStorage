# #789：push mirror 改用定向列表取代整庫列表

狀態：設計提案，待審查。只讀程式碼，未連線或量測真 Drive。

## 現況與整庫列表用途

`cache.push`（`src/agora/cache.py:297-408`）在釋放 `upload.lock` 後、進入逐筆迴圈前，於鎖外呼叫 `store._listing_with_md5(drive)`（`lsjson gdrive:sessions -R --hash --files-only`）。目前 `listing` 在 `cache.push` 兼做以下判斷：

1. **離線／列表失敗判斷（`isinstance(listing, store.StoreError)`，`cache.py:371-374`）**：對所有進入此分支的 `ulid` 呼叫 `publish.unverified_if_seen(paths, [ulid])`（#695 C-7，若本機見過租約則標記 `REFUSED[ulid] = "unverified"` 使頂層回 exit 8），再 `raise store.StoreError(f"連不上 Drive：{listing}")`（無租約時頂層回 exit 3）。`DeadlineExceeded` 不被 `_listing_with_md5` 攔截，直接向上傳播（exit 11）。
2. **鎖內 outbox 殘留檢查（`cache.py:375-381`）**：`ulid in staged` 且 `ulid in left`，或 `(paths.outbox / ulid).is_dir()` 時報「還沒上傳成功，仍在 outbox」。此分支在 `isinstance(listing, StoreError)` 之後執行，實際上不讀取 `listing` 的內容。
3. **遠端不存在判斷（`listing is None or ulid not in listing`，`cache.py:382-398`）**：
   - 不帶 `--not-exist-upload`：呼叫 `_absent(paths, ulid, "沒有傳")`（K1：不悄悄復活被別台刪掉的 session，印一行後 `continue`，不計 failed）。
   - 帶 `--not-exist-upload`：若 `listing is None`（Drive 無 `sessions/`），每輪最多呼叫一次 `_fresh_drive(drive, _revive_count(...))`（#162 驗證 root 存在、無 `sessions/`、且 `_directed_look(drive, "")` 為 `gone`）；接著呼叫 `_push_back(paths, drive, ulid, listing, fresh=...)`（#152 以 `_directed_look(drive, ulid)` 確認真的 `gone` 才 `_push_mirrored(..., need_raw=True, listed=look.files)` 並 `_forget_folder_record`）。
4. **遠端存在時傳入 `listed`（`ulid in listing`，`cache.py:400`）**：呼叫 `_push_mirrored(paths, drive, ulid, listed=listing.get(ulid))` → `store.push_mirror`：
   - `chunks`（有 raw）：`_push_chunked`（`store.py:1863-1928`）目前忽略 `listed`，自己呼叫 `drive.list_one(ulid)`（`rc=3`／`"directory not found"` 視為 `on_drive = {}`，其他 `StoreError` 呼叫 `publish.unverified_if_seen` 後重拋）。
   - `none`（無 raw 的 merge session）：`_push_session_md_only`（`store.py:1844-1860`）將 `listed` 傳給 `publish.refuse_mirror` → `lease.gate` → `lease._look`（`lease.py:193-194`：若 `listed is not None and not seen and LEASE_FILE not in listed`，直接用 `listed.get("session.md")` 省一次 `_directed_look`；否則仍做 `_directed_look`）。

## 方案與選項比較

- **選項 (i)（建議）：僅在安全條件全滿足時略過整庫列表，其餘保留整庫列表（fail closed）**。
  - **略過條件**：`not not_exist_upload`，且 `1 <= len(selected) <= DIRECTED_PUSH_MAX`（`cache` 模組常數 `DIRECTED_PUSH_MAX = 16`，不開環境變數，低於 ~20–40 筆的成本臨界點），且 `selected` 中每個 `ulid` 皆不在 `staged`（屬安全的 fail closed）、不在 `(paths.outbox / ulid).is_dir()`、不在 `queued_for_trash`，且本機 `(paths.mirror / ulid / "session.md").is_file()` 為真。
  - **替代做法**：略過 `store._listing_with_md5(drive)`，在逐筆迴圈內對每個有效 `ulid` 呼叫 `store._directed_look(drive, ulid)`（包在 `with drive.stage("列表"):`）：
    - `look.there is False`（`rc=3` 或 `"directory not found"`）**或** `look.there is True and not look.files`（空資料夾，對應 `list_sessions_with_ids` 不收錄空資料夾之現行行為）：走 `_absent(paths, ulid, "沒有傳")`，守住 K1 不復活。
    - `look.there is True and look.files`：以 `listed=look.files, listed_is_directed=True` 呼叫 `_push_mirrored` → `store.push_mirror` → `_push_chunked`；`_push_chunked` 在 `listed_is_directed=True` 時直接重用 `listed` 作為 `on_drive`，不再重複呼叫 `drive.list_one(ulid)`（整庫列表退回路徑維持 `listed_is_directed=False`，`_push_chunked` 照舊自己呼叫 `drive.list_one(ulid)`，不受 #152 `-R` 漏檔影響）。
    - `look.there is None`（離線、逾時、非 `rc=3` 之 `StoreError`、輸出讀不懂）：呼叫 `publish.unverified_if_seen(paths, [ulid])` 後 `raise store.StoreError(f"連不上 Drive：{look.error}")`，維持 exit 3／8 與現行訊息。
    - `DeadlineExceeded` 直接向上傳播（exit 11 + marker 行）。
  - **優點**：所有 #152／#162／K1／#695 語意完全不變；任何邊界條件（含 `--not-exist-upload`、outbox 殘留、超限筆數、混合無 mirror 項目）直接退回整庫列表，零誤判風險。
- **選項 (ii)（不建議）：定向列表一律取代整庫列表**。
  - **接不住的條件**：帶 `--not-exist-upload` 且 Drive 沒有 `sessions/` 時，單靠 `list_one(ulid)` 只會看到 `rc=3`，無法區分「root／token 設定錯誤」與「新／清空的 Drive」（#162 必須靠 `_fresh_drive` 查 root 與 `sessions/`）。強行取代會破壞 #162 防呆。

## 模組切割與依賴方向

- 維持既有單向依賴 `cache → store`、`cache → publish`、`store → publish`，無新增循環依賴。
- 介面簽名變更（皆向後相容）：
  - `cache._push_mirrored(..., *, need_raw: bool = False, listed: dict | None = None, listed_is_directed: bool = False)`
  - `store.push_mirror(drive, paths, ulid, header, listed: dict | None = None, *, listed_is_directed: bool = False)`
  - `store._push_chunked(drive, paths, folder, ulid, data, raw, *, on_drive: dict[str, str] | None = None)`（僅當 `listed_is_directed=True` 時由 `push_mirror` 傳入 `on_drive=listed`）。

## SOLID 檢查

- **單一職責（SRP）**：`cache.push` 只負責決定是否略過整庫列表與逐筆調度；遠端狀態判讀仍集中於 `store._directed_look`，`chunks` 上傳與驗證仍集中於 `store._push_chunked`。
- **開放封閉／介面隔離（OCP／ISP）**：以可選關鍵字參數 `listed_is_directed: bool = False` 與 `on_drive: dict[str, str] | None = None` 擴充，既有呼叫端無需修改。
- **里氏替換（LSP）**：`look.files` 與 `drive.list_one(ulid)` 同為 `dict[str, str]`（`{檔名: md5}`），可無縫替換。

## 契約與對外介面

- **C-1（略過條件與 0 次整庫列表）**：滿足略過條件時，`cache.push` 不得呼叫 `store._listing_with_md5`／`list_sessions_with_ids`；且對 `chunks` session 全程只呼叫 2 次 `list_one`（前查 1 次 + 結尾驗證 1 次，不得為 3 次）。轉紅測試：(a) 假 Drive 計數 `list_sessions_with_ids` 若 > 0 則紅；(b) `chunks` session 計數 `list_one` 若 != 2 則紅；(c) 多 id 混合（valid mirror + 無 mirror `session.md`／在 `staged`／在 `outbox`／在 `queued_for_trash`）若未退回整庫列表則紅；(d) 多 id 混合（valid mirror + 無效／非 `agora` id）仍可略過整庫列表且無效項正確報錯；(e) `0` 筆有效 `agora` ULID 不誤略過；(f) 超過 `DIRECTED_PUSH_MAX` 退回整庫列表。
- **C-2（K1 不復活與租約異常語意）**：略過整庫列表時，`look.there is False` 或 `look.there is True and not look.files`（空資料夾）皆走 `_absent(paths, ulid, "沒有傳")` 而不上傳、不計 failed；有 `lease.json` 無 `session.md` 則回 exit 8。轉紅測試：(a) 假 Drive 對 `list_one(ulid)` 回 `rc=3` 或 `{}` 時若發生上傳或回非 0 則紅；(b) 回 `{ "lease.json": "..." }` 時若未回 exit 8 則紅。
- **C-3（#695 租約與離線／逾時分類）**：略過整庫列表時，`look.there is None` 呼叫 `publish.unverified_if_seen(paths, [ulid])` 並拋出 `StoreError`（有租約標記回 exit 8；無標記回 exit 3 且 stderr 含 `連不上 Drive：…`）；`_directed_look` 遇 `DeadlineExceeded` 回 exit 11 且 stderr 含 `agora-deadline push`。轉紅測試：分別在有／無租約標記下讓 `list_one` 失敗，以及在 `_directed_look` 觸發 `DeadlineExceeded`，比對 exit 碼與 stderr。
- **C-4（`--not-exist-upload` fail closed）**：帶 `--not-exist-upload`（即使本機已有 mirror `session.md`）仍走既有整庫列表與 `_fresh_drive`／`_push_back` 路徑。轉紅測試：帶 `--not-exist-upload` 推有 mirror 的不存在 session 到無 `sessions/` 的假 Drive，若未觸發 `_fresh_drive` 則紅。
- **C-5（對外介面不變）**：exit 碼（0／3／8／11）、stderr marker（`agora-deadline push ...`）、`capabilities` 探針與 `README` 文字皆不變。
- **既有測試影響**：實作時須調整 `tests/unit/test_unreadable_listing_633.py:420-425` 與 `tests/unit/test_undecodable_reply_634.py:471-476`（目前對有 mirror 的 `TWO` 以 `match=RECURSIVE` 測整庫列表失敗；須改為測退回整庫列表情境，並補測略過路徑下 `list_one` 讀不懂）。
- **預期成效**：配合 #788（A）移除 `push_outbox(selected=空)` 的整庫列表，假 Drive 下 `agora push session <mirror-ulid>` 的整庫列表次數由 `2 → 1（A）→ 0（B，略過時）`。

## 風險與未驗

- **依賴方**：MyLinuxPool sidecar 的切換流程依賴 `agora push session` 的 exit 碼（0／3／8／11）；本設計維持所有 exit 碼與 marker 語意不變。
- **未驗**：真實 Drive 上 `list_one` 與整庫列表的實際耗時比例（9,500 個 session 約 20 秒為單上數字，非實測）；與 #788（A）合併後的端到端整合測試尚未執行。
