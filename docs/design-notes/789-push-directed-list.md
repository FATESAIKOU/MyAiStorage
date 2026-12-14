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
   - `chunks`（有 raw）：`_push_chunked`（`store.py:1863-1928`）完全忽略 `listed`，自己呼叫 `drive.list_one(ulid)`（`rc=3`／`"directory not found"` 視為 `on_drive = {}`，其他 `StoreError` 呼叫 `publish.unverified_if_seen` 後重拋）。
   - `none`（無 raw 的 merge session）：`_push_session_md_only`（`store.py:1844-1860`）將 `listed` 傳給 `publish.refuse_mirror` → `lease.gate` → `lease._look`（`lease.py:193-194`：若 `listed is not None and not seen and LEASE_FILE not in listed`，直接用 `listed.get("session.md")` 省一次 `_directed_look`；否則仍做 `_directed_look`）。

## 方案與選項比較

- **選項 (i)（建議）：僅在安全條件全滿足時略過整庫列表，其餘保留整庫列表（fail closed）**。
  - **略過條件**：`not not_exist_upload`，且 `wanted` 中所有有效 `agora` ULID 皆不在 `staged`、不在 `(paths.outbox / ulid).is_dir()`、不在 `queued_for_trash`，且本機 `paths.mirror / ulid / "session.md"` 存在（至少有一筆有效項）。
  - **替代做法**：略過 `store._listing_with_md5(drive)`，在逐筆迴圈內對每個 `ulid` 呼叫 `store._directed_look(drive, ulid)`（包在 `with drive.stage("列表"):`）：
    - `look.there is False`（`rc=3` 或 `"directory not found"`）：走 `_absent(paths, ulid, "沒有傳")`，與 K1 完全一致（且不受 #152 整庫列表漏列影響）。
    - `look.there is True`：以 `listed = look.files` 呼叫 `_push_mirrored(paths, drive, ulid, listed=look.files)`。
    - `look.there is None`（離線、逾時、非 `rc=3` 之 `StoreError`、輸出讀不懂）：呼叫 `publish.unverified_if_seen(paths, [ulid])` 後 `raise store.StoreError(f"連不上 Drive：{look.error}")`，維持 exit 3／8 與現行訊息。
    - `DeadlineExceeded` 直接向上傳播（exit 11 + marker 行）。
  - **優點**：所有 #152／#162／K1／#695 語意完全不變；任何邊界條件（含 `--not-exist-upload`、outbox 殘留、無效項目混合）直接退回整庫列表，零誤判風險。
- **選項 (ii)（不建議）：定向列表一律取代整庫列表**。
  - **接不住的條件**：帶 `--not-exist-upload` 且 Drive 沒有 `sessions/` 時，單靠 `list_one(ulid)` 只會看到 `rc=3`，無法區分「root／token 設定錯誤」與「新／清空的 Drive」（#162 必須靠 `_fresh_drive` 查 root 與 `sessions/`）。強行取代會破壞 #162 防呆。

## 契約與對外介面

- **C-1（略過條件與 0 次整庫列表）**：當 `not not_exist_upload` 且所有指定有效 `agora` ULID 皆不在 outbox／刪除佇列且皆有本機 mirror `session.md` 時，`cache.push` 不得呼叫 `store._listing_with_md5`／`list_sessions_with_ids`。轉紅測試：假 Drive 計數 `list_sessions_with_ids` 呼叫次數，若 > 0 則紅。
- **C-2（K1 不復活語意）**：略過整庫列表時，若 `_directed_look` 回傳 `there is False`（`rc=3`／`"directory not found"`），必須走 `_absent(paths, ulid, "沒有傳")` 而不上傳、不計 failed。轉紅測試：假 Drive 對 `list_one(ulid)` 回 `rc=3`，若發生 `upload`/`copy` 或回非 0 則紅。
- **C-3（#695 租約與離線分類）**：略過整庫列表時，若 `_directed_look` 回傳 `there is None`（逾時、網路錯、JSON 讀不懂），必須呼叫 `publish.unverified_if_seen(paths, [ulid])` 並拋出 `StoreError`，本機有租約標記時頂層回 exit 8、無標記時回 exit 3。轉紅測試：設租約標記並讓 `list_one` 失敗，若頂層未回 exit 8 則紅。
- **C-4（`--not-exist-upload` fail closed）**：帶 `--not-exist-upload` 時仍走既有整庫列表與 `_fresh_drive`／`_push_back` 路徑。轉紅測試：帶 `--not-exist-upload` 推一個不存在的 session 到無 `sessions/` 的假 Drive，若未觸發 `_fresh_drive` 檢查則紅。
- **C-5（對外介面不變）**：exit 碼（0／3／8／11）、stderr marker（`agora-deadline push ...`）、`capabilities` 探針與 `README` 文字皆不變。
- **預期成效**：配合 #788（A）移除 `push_outbox(selected=空)` 的整庫列表，假 Drive 下 `agora push session <mirror-ulid>` 的整庫列表次數由 `2 → 1（A）→ 0（B，略過時）`。

## 風險與未驗

- **依賴方**：MyLinuxPool sidecar 的切換流程依賴 `agora push session` 的 exit 碼（0／3／8／11）；本設計維持所有 exit 碼與 marker 語意不變。
- **未驗**：真實 Drive 上 `list_one` 與整庫列表的實際耗時比例（9,500 個 session 約 20 秒為單上數字，非實測）；與 #788（A）合併後的端到端整合測試尚未執行。
