# #789：push mirror 改用定向列表取代整庫列表

狀態：設計提案，待審查。只讀程式碼，未連線或量測真 Drive。

## 現況與整庫列表用途

`cache.push`（`src/agora/cache.py:297-408`）在釋放 `upload.lock` 後、進入逐筆迴圈前，於鎖外呼叫 `store._listing_with_md5(drive)`（呼叫 `drive.list_sessions_with_ids()`，argv 為 `lsjson gdrive:sessions -R --fast-list --hash`，`store.py:903`）。目前 `listing` 在 `cache.push` 兼做以下判斷：

1. **離線／列表失敗判斷（`isinstance(listing, store.StoreError)`，`cache.py:371-374`）**：對所有進入此分支的 `ulid` 呼叫 `publish.unverified_if_seen(paths, [ulid])`（#695 C-7，若本機見過租約則標記 `REFUSED[ulid] = "unverified"` 使頂層回 exit 8），再 `raise store.StoreError(f"連不上 Drive：{listing}")`（無租約時頂層回 exit 2，見 `cli.py:64, 3654-3658`）。`DeadlineExceeded` 不被 `_listing_with_md5` 攔截，直接向上傳播（exit 11）。
2. **鎖內快照、鎖外逐筆 outbox 殘留檢查（`cache.py:345-350, 375-381`）**：`ulid in staged` 且 `ulid in left`，或 `(paths.outbox / ulid).is_dir()` 時報「還沒上傳成功，仍在 outbox」。此分支在 `isinstance(listing, StoreError)` 之後執行，實際上不讀取 `listing` 的內容。
3. **遠端不存在判斷（`listing is None or ulid not in listing`，`cache.py:382-398`）**：
   - 不帶 `--not-exist-upload`：呼叫 `_absent(paths, ulid, "沒有傳")`（K1：不悄悄復活被別台刪掉的 session，印一行後 `continue`，不計 failed）。
   - 帶 `--not-exist-upload`：若 `listing is None`（Drive 無 `sessions/`），每輪最多呼叫一次 `_fresh_drive(drive, _revive_count(...))`（#162 驗證 root 存在、無 `sessions/`、且 `_directed_look(drive, "")` 為 `gone`）；接著呼叫 `_push_back(paths, drive, ulid, listing, fresh=...)`（#152 以 `_directed_look(drive, ulid)` 確認真的 `gone` 才 `_push_mirrored(..., need_raw=True, listed=look.files)` 並 `_forget_folder_record`）。
4. **遠端存在時傳入 `listed`（`ulid in listing`，`cache.py:400`）**：只要資料夾內有**任何檔案**（含只有孤兒段無 `session.md`、`store.py:912-916`），`ulid` 就會進入 `found`，呼叫 `_push_mirrored(paths, drive, ulid, listed=listing.get(ulid))` → `store.push_mirror`：
   - `chunks`（有 raw）：`_push_chunked`（`store.py:1863-1928`）目前忽略 `listed`，自己呼叫 `drive.list_one(ulid)`（`rc=3`／`"directory not found"` 視為 `on_drive = {}`，其他 `StoreError` 呼叫 `publish.unverified_if_seen` 後重拋）。
   - `none`（無 raw 的 merge session）：`_push_session_md_only`（`store.py:1844-1860`）將 `listed` 傳給 `publish.refuse_mirror` → `lease.gate` → `lease._look`（`lease.py:193-194`：若 `listed is not None and not seen and LEASE_FILE not in listed`，直接用 `listed.get("session.md")` 省一次 `_directed_look`；否則仍做 `_directed_look`）。
   - **孤兒資料夾（有檔無 `session.md`）**：現行 plain push 會走 `_push_mirrored` 補完（與 `really_gone`／#164「孤兒＝不在」不同），本設計保留此現行行為。

## 方案與選項比較

- **選項 (i)（建議）：僅在安全條件全滿足時略過整庫列表，其餘保留整庫列表（fail closed）**。
  - **略過條件**：`not not_exist_upload`，且 `1 <= len(selected) <= DIRECTED_PUSH_MAX`（`cache` 模組常數 `DIRECTED_PUSH_MAX = 16`，不開環境變數；依 `REPORT-787-measure.md` 整庫 19.5s、單查 0.5s 計算，unmanaged 2 次/筆臨界約 19.5 筆，managed 3 次/筆臨界約 13 筆，16 在 managed 全滿最壞約 24s 仍可接受），且 `selected` 中每個 `ulid` 皆不在 `staged`（屬安全的 fail closed）、不在 `(paths.outbox / ulid).is_dir()`、不在 `queued_for_trash`，且本機 `(paths.mirror / ulid / "session.md").is_file()` 為真。建議將此判斷抽為 `cache._can_skip_listing(paths, selected, staged, not_exist_upload)`。
  - **替代做法**：略過 `store._listing_with_md5(drive)`，在逐筆迴圈內對每個有效 `ulid` 呼叫 `store._directed_look(drive, ulid)`（包在 `with drive.stage("列表"):`）：
    - `look.there is False`（`rc=3` 或 `"directory not found"`）**或** `look.there is True and not look.files`（空資料夾，對應 `list_sessions_with_ids` 不收錄空資料夾之現行行為；若整庫有檔而單查回空／gone，採單查為準、不上傳的 fail closed 選擇）：走 `_absent(paths, ulid, "沒有傳")`，守住 K1 不復活。
    - `look.there is True and look.files`：以 `listed=look.files, listed_is_directed=True` 呼叫 `_push_mirrored` → `store.push_mirror` → `_push_chunked`；`_push_chunked` 在 `listed_is_directed=True` 時直接重用 `listed` 作為 `on_drive`，不再重複呼叫 `drive.list_one(ulid)`（整庫列表退回路徑維持 `listed_is_directed=False`，`_push_chunked` 照舊自己呼叫 `drive.list_one(ulid)`，不受 #152 `-R` 漏檔影響）。本單不動 `_push_back`（`cache.py:498` 維持 `listed_is_directed=False`）。注意重用 `look.files` 後，若資料夾在 pre-look 與上傳之間被刪，`on_drive` 仍為舊值，結尾驗證會失敗（比現行 `_push_chunked` 重新 `list_one` 看到 `rc=3` 就重送全部更保守）。
    - `look.there is None`（離線、逾時、非 `rc=3` 之 `StoreError`、輸出讀不懂）：呼叫 `publish.unverified_if_seen(paths, [ulid])` 後 `raise store.StoreError(f"連不上 Drive：{look.error}")`。失敗粒度由整批改為逐筆（一筆失敗只計該筆 `failed += 1`，另一筆成功仍可上傳），exit 碼仍由 `failed`／`REFUSED` 決定（無租約標記 exit 2、有標記 exit 8）；`rc=0` 非 JSON 時尾字為 `list_one` 的「不是檔案清單的 JSON」（不同於整庫 `_UNREADABLE_LISTING`），非 UTF-8 同為 `_UNREADABLE_REPLY`。`_directed_look` 使用 `look_timeout()`（預設 10 秒，不同於整庫 `rclone_call_limit("lsjson")` 預設 300 秒），為刻意的 fail closed；若 `AGORA_LOOK_TIMEOUT_SECONDS` 為非法值，會拋 `StoreError` 計 `failed += 1`（exit 2）。
    - `DeadlineExceeded` 直接向上傳播（exit 11 + `agora-deadline push` marker 行）。
  - **有意行為變化（#152 plain push，待 PMO 確認）**：當整庫列表漏掉活著的資料夾（`FAKE_RCLONE_OMIT`）且無 `--not-exist-upload` 時，現行會誤走 `_absent` 跳過；新路徑因定向查詢看得到 `look.files`，會走 `_push_mirrored` 上傳（unmanaged 覆寫、managed 走 #695 檢查，與「整庫列表有看到」完全相同）。理由：plain push 的職責即為推送本機版本，且定向列表比整庫列表可信。
  - **「雲端較新」新舊路徑逐行比對（PMO 裁定 b 條件）**：
    - 舊路徑（整庫列表有看到，`cache.py:400`）與新路徑（定向列表看到 `look.there is True and look.files`）皆呼叫 `_push_mirrored` → `store.push_mirror`（`store.py:1930-1947`）→ `_push_session_md_only`（`store.py:1853`）或 `_push_chunked`（`store.py:1892`）→ `publish.refuse_mirror`（`publish.py:84-100`）→ `lease.gate`（`lease.py:222-244`）→ `lease._look`（`lease.py:179-219`）。
    - 當 session 為 managed 且雲端 `session.md` md5 與本機不同（雲端較新）時，兩條路徑皆在 `publish.refuse_mirror`（`publish.py:96-100`）因 `mirror_md5 != remote` 設 `REFUSED[ulid] = "unverified"` 並拋 `LeaseError("unverified")`，頂層同為 exit 8、不上傳；unmanaged 則皆由 `lease._look`（`lease.py:193-194`）放行覆寫。兩者走完全同一條檢查鏈，無新增覆寫路徑。
- **選項 (ii)（不建議）：定向列表一律取代整庫列表**。
  - **接不住的條件**：帶 `--not-exist-upload` 且 Drive 沒有 `sessions/` 時，單靠 `list_one(ulid)` 只會看到 `rc=3`，無法區分「root／token 設定錯誤」與「新／清空的 Drive」（#162 必須靠 `_fresh_drive` 查 root 與 `sessions/`）。

## 模組切割與依賴方向

- 維持既有單向依賴 `cache → store`、`cache → publish`、`store → publish`，無新增循環依賴。
- 介面簽名變更（皆向後相容）：
  - `cache._push_mirrored(..., *, need_raw: bool = False, listed: dict | None = None, listed_is_directed: bool = False)`
  - `store.push_mirror(drive, paths, ulid, header, listed: dict | None = None, *, listed_is_directed: bool = False)`
  - `store._push_chunked(drive, paths, folder, ulid, data, raw, *, on_drive: dict[str, str] | None = None)`（僅當 `listed_is_directed=True` 時由 `push_mirror` 傳入 `on_drive=listed`）。

## SOLID 檢查

- **單一職責（SRP）**：`cache._can_skip_listing` 專責略過判斷，`store._directed_look` 專責遠端狀態判讀，`store._push_chunked` 專責上傳與驗證。
- **開放封閉／介面隔離（OCP／ISP）**：以可選關鍵字參數擴充，既有呼叫端無需修改。
- **里氏替換（LSP）**：`look.files` 與 `drive.list_one(ulid)` 同為 `dict[str, str]`（`{檔名: md5}`），可無縫替換。

## 契約與對外介面

- **C-1（略過條件與 `list_one` 次數）**：滿足略過條件時，`cache.push` 不得呼叫 `store._listing_with_md5`／`list_sessions_with_ids`（注意：全程 0 次整庫列表**依賴 #788 先合併**；若 #789 先合，僅計 `cache.push` 自身那次為 0）；`chunks` session 全程 `list_one` 次數為 **unmanaged 2 次、managed 3 次**（lease gate 的 look 為 #695 C-6 必要，不得省）。轉紅測試：(a) 假 Drive 計數 `cache.push` 整庫列表若 > 0 則紅；(b) `chunks` unmanaged 計數 `list_one` 若 != 2 則紅、managed 若 != 3 則紅；(c) 多 id 混合（valid mirror + 無 mirror `session.md`／在 `staged`／在 `outbox`／在 `queued_for_trash`）若未退回整庫列表則紅；(d) 多 id 混合（valid mirror + 無效／非 `agora` id）仍可略過整庫列表且無效項正確報錯；(e) `0` 筆有效 `agora` ULID 不誤略過；(f) 超過 `DIRECTED_PUSH_MAX` 退回整庫列表；(g) late update 觸發 `push_outbox` 時不誤算為略過。
- **C-1(h)（略過決定之後才進 outbox 的 id 不上傳）**：`_can_skip_listing`（`cache.py:300-312`）答應略過之後，per-id 迴圈在送出 mirror 前仍要即時看一次 `(paths.outbox / ulid).is_dir()`；還在 outbox ⇒ 丟 `store.StoreError("還沒上傳成功，仍在 outbox")`，不上傳、`failed += 1`、stderr 有 `agora-upload-failed agora:<ULID>`，與整庫分支（`cache.py:413-419`）同一個答案。`ulid in staged` 那半不需要對應（略過條件已排除）。
  轉紅測試：`test_c1h_late_stage_in_outbox_is_not_pushed`（迴圈中途 `stage` 同一 id ⇒ push 回 `(0, 1)`、`agora-upload-failed`、Drive 的 `session.md` md5 不變）與 `test_c1h_late_stage_does_not_overwrite_newer_cloud`（同事件＋雲端較新（unmanaged）⇒ push 回 `(0, 1)`、雲端 md5 不變）。
- **C-2（K1 不復活、孤兒與租約異常語意）**：略過整庫列表時，`look.there is False` 或 `look.there is True and not look.files`（空資料夾）皆走 `_absent(paths, ulid, "沒有傳")` 而不上傳、不計 failed；孤兒資料夾（無 lease、只有 `seg-*`）維持走 `_push_mirrored` 補完；有 `lease.json` 無 `session.md` 回 exit 8。轉紅測試：(a) `list_one(ulid)` 回 `rc=3` 或 `{}` 時若上傳或回非 0 則紅；(b) 回 `{"seg-0": "..."}` 時若未補完則紅；(c) 回 `{"lease.json": "..."}` 時若未回 exit 8 則紅。
- **C-3（#695 租約、離線粒度與逾時分類）**：略過整庫列表時，`look.there is None` 呼叫 `publish.unverified_if_seen(paths, [ulid])` 並拋 `StoreError`（有租約標記回 exit 8；無標記回 exit 2 且 stderr 含 `連不上 Drive：…`）；混合批（一筆 `list_one` 失敗、一筆成功）應成功上傳一筆並失敗一筆（有 mark 回 exit 8、無 mark 回 exit 2）；`_directed_look` 逾時／`AGORA_LOOK_TIMEOUT_SECONDS` 壞值皆視為 `StoreError` 計 failed（exit 2）；`DeadlineExceeded` 回 exit 11 且 stderr 含 `agora-deadline push`。轉紅測試：覆蓋上述有／無 mark 失敗、混合批、look 逾時／壞設定與 `DeadlineExceeded`。
- **C-4（`--not-exist-upload` fail closed）**：帶 `--not-exist-upload`（即使本機已有 mirror `session.md`）仍走既有整庫列表與 `_fresh_drive`／`_push_back` 路徑。轉紅測試：(a) 帶 `--not-exist-upload` 推有 mirror 的不存在 session 到無 `sessions/` 的假 Drive，若未觸發 `_fresh_drive` 則紅；(b) 混合批（一個 exists、一個不存在、Drive 有 `sessions/`）應走整庫列表且兩筆皆成功；(c) 不存在的 look 回 alive／empty／failed 時維持拒絕。
- **C-5（#152 plain push 與雲端較新一致）**：`FAKE_RCLONE_OMIT=<ulid>`、無旗標、本機有 mirror 時，新路徑上傳並通過結尾 md5 驗證（不同於現行 0 次上傳）；當雲端版本比本機新（managed session，`session.md` md5 不同）時，新舊路徑皆不上傳、皆回 exit 8、stderr 一致。轉紅測試：分別驗證 `FAKE_RCLONE_OMIT` plain push 上傳成功，以及 managed 雲端較新時新舊路徑結果完全相同。
- **C-6（對外介面不變）**：exit 碼（0／2／7／8／11）、stderr marker（`agora-deadline push ...`）、`capabilities` 探針與 `README` 文字皆不變。
- **C-7（略過模式的離線出處：rc 與 `agora-remote-offline`、有／無 mark 的 exit 2／8）**：略過整庫列表時，一筆的「離線」只由該筆的 `store._directed_look(drive, ulid)`（`cache.py:395-396`）決定。`look.there is None`（非 `rc=3`／`"directory not found"` 的 `StoreError`、look 逾時、rclone 輸出讀不懂）時依序：(1) `publish.unverified_if_seen(paths, [ulid])`（`publish.py:113-118`；本機有 `lease.seen_path` 標記時設 `REFUSED[ulid]="unverified"`，無標記則什麼都不設）；(2) 丟出 `store.StoreError(f"連不上 Drive：{look.error}", returncode=<look.error.returncode>)` 並 `from look.error`（`cache.py:397-403`），把 rclone 的 rc 與失敗原因一起帶上去，讓 `cache._offline_error`（`cache.py:461-468`）能沿 `__cause__` 找到它（#792 的出處）；(3) 逐筆失敗的共用處理在 stderr 印一行 `agora-remote-offline agora:<ULID> rc=<rc>`（`cache.py:446-449`；`returncode` 為 None 時印 `-1`）。exit 碼：無 seen mark ⇒ `failed` 計 1、`REFUSED` 無此 id ⇒ exit 2（`cli.py:3654-3658` 的 `_pull_or_push` 先問 `_lease_exit`、再看 `failed`）；有 seen mark ⇒ `publish.REFUSED` 讓 `cli._lease_exit`（`cli.py:344-364`）回 exit 8 並印 `agora-lease-unverified agora:<ULID>`。粒度差異是本設計的預期行為：整庫分支的離線是一整批一次（`listing` 是 `StoreError`，`cache.py:409-412`），略過模式是逐筆（同批其他 id 仍照常上傳，`done`／`failed` 各自計）。本條不改整庫分支與 `--not-exist-upload`（C-4）。轉紅測試：`tests/unit/test_push_directed_list_789.py` 的 `test_c7_skip_mode_offline_keeps_rc_and_prints_remote_offline`（`FAKE_RCLONE_FAIL=gdrive:sessions/<ULID>`、`FAKE_RCLONE_FAIL_RC=7`：無 mark＝exit 2、有 mark＝exit 8，兩者 stderr 都**恰好一行** `agora-remote-offline agora:<ULID> rc=7`、都有 `連不上 Drive：`，且整庫列表 0 次）與 `test_c7_skip_mode_offline_raise_carries_cause_and_rc`（`StoreError` 自己帶 `returncode`、`__cause__` 是 `look.error`）。
- **既有測試影響**：`tests/unit/test_unreadable_listing_633.py:416-425` 與 `tests/unit/test_undecodable_reply_634.py:467-476` 無 mirror，不受影響；真正受影響須調整的是 `tests/unit/test_md_only_argv_695.py:25-33, 93-103`（由 #788 先處理序列、#789 實作再調整為新序列）。`test_cache.py:1041-1061` 仍會過，但語意由「`_push_chunked` 前置檢查讀不懂」變成「skip pre-look 讀不懂」。
- **預期成效**：配合 #788（A）移除 `push_outbox(selected=空)` 的整庫列表，假 Drive 下 `agora push session <mirror-ulid>`（不在 outbox／`staged`）的整庫列表次數由 `2 → 1（A）→ 0（B，略過時）`；若 `selected` 在 `staged`，B 仍退回整庫列表。

## 風險、未驗與未決

- **依賴方**：MyLinuxPool sidecar 的切換流程依賴 `agora push session` 的 exit 碼（現行離線無租約為 2，非 3）。
- **未決**：
  1. **PM 與 MLP**：確認 MLP sidecar 實際讀取 exit 2 還是 3（既有行為確認，非本單變更）。
  2. **PMO／PM**：確認接受 #152 plain push 行為變化（C-5）。
  3. **PM**：確認孤兒資料夾在 plain push 維持補完，暫不套用 #164（C-2）。
- **未驗**：真實 Drive 上 `list_one` 與整庫列表的實際耗時比例（9,500 個 session 約 20 秒為單上數字，非實測）；與 #788（A）合併後的端到端整合測試尚未執行。
