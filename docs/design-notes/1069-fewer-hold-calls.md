# #1069 握鎖太久：不再為了判斷「資料夾有沒有被重建」列整層（設計 r1，PM 核准；基底 `9bc88832`；PR-1、PR-2 已實作）

## 結論

- **用檔案 ID 取代資料夾 ID**。覆寫既有檔案時 Drive 保留檔案 ID；purge 後重建的資料夾裡，全是新 ID。copy 前後的兩次定向查詢（第 2、6 次）本來就在讀這些檔，所以**第 3、7 次整個省掉，不新增任何呼叫**。
- **刪舊段改以 `sessions/<ULID>` 為根**（只有一個 ULID 要刪時），不再列整層。
- 平常更新一筆：**8 次 → 6 次**（沒有舊段可刪時 7 → 5），三次整層列表全部消失。推估握鎖 96 秒降到 20 秒上下（推估，未量）。
- 分兩個 PR：PR-1（刪舊段＋計時）不必等真機；PR-2（檔案 ID）要先驗 V1～V3。

## issue 那張表

讀碼對得上，順序與內容正確。兩點補充：第 8 次只在有超過寬限期的舊段時才有；受租約管理的 session 會多幾次（`publish.refuse` → `lease.gate` 的定向查與租約讀寫，計在階段外），不是那筆樣本（`lease_wait` 為 0、恰 8 次；推論）。

**刪舊段為什麼慢**：`_delete_batch` 是 `delete gdrive:sessions --files-from`。本機 rclone 1.60.1 的 local backend 實測：根目錄設成不可讀，這個指令就失敗（`failed to open directory ""`），即它一定先列指令根那一層。推論 Drive 上相同，等於又列一次一萬六千個資料夾。

## 做法

### PR-1：刪舊段與計時

- `_delete_batch`：名單全屬同一個 ULID 時，改 `delete gdrive:sessions/<ULID>`，名單用段名；多個 ULID 照舊（仍是一次呼叫，spec「再一次刪除」不變）。要刪哪些、失敗只警告、時機都不變。約 8 行。
- 計時加兩欄：`id_list_ms`（`folder_ids`）、`delete_ms`（`_delete_batch`），各包一個 `stage_timing.span`；`other_drive_ms` 就是其他。約 6 行。

### PR-2：以檔案 ID 偵測重建

- `Drive.list_one` 回傳的 `_Files` 多帶 `.file_ids={檔名: ID}`；**有任一項缺 ID 就整個給空**。`list_sessions_with_ids` 也帶每筆的 `file_ids`。`_Look` 同步帶。
- 「送出前身分」`ids_before[u]` 可以是檔案 ID 表（新）或資料夾 ID 字串（退路）。判斷收在一個純函式：資料夾 ID → 不相等即重建；檔案 ID → **前後沒有任何一個 ID 留下**即重建。任一個留下＝同一個資料夾（舊檔不會出現在新資料夾裡）。
- 判成重建後照舊：`_recreated_by_us` 定向查、只有本輪送的檔才 purge＋另存。
- 跨輪記錄（`folder-ids/<ULID>.json`）新增 `files`。比對方式跟著記錄走：記錄有 `files` 就比檔案 ID（這輪拿不到就留 outbox）；舊格式只有 `folder_id` 就照舊呼叫 `folder_ids()`。既有記錄保留原證據、只追加 `sent`。
- `_note_blocked_wait` 的 `wait_id` 用 `session.md` 的檔案 ID（更新不會變，輪數不會被別台的段打斷）。
- 超過 16 筆的整庫列表分支照舊用資料夾 ID（本來就免費），除非記錄是 `files`。
- 約 70 行 src、220 行測試、假 rclone 10 行。

**退路（看不清楚就跟現在一樣）**：送出前拿不到檔案 ID → 原本的 `folder_ids()` 兩次；確認時拿不到 → 不確認、不 purge、不另存，留 outbox。

### 競態與反例（檔案 ID）

| 情形 | 結果 |
|---|---|
| 別台在查詢 2 之後、任一 copy 前後 purge | 新資料夾沒有舊 ID → purge＋另存。窗口比現在（從第 3 次起算）大一點點、沒有漏 |
| copy 中途 purge，我們寫進垃圾桶裡的舊檔 | 照路徑查不到或只有新檔 → 留 outbox／另存；與現在相同 |
| 別台發佈新版、清舊段、加新段、換租約 | `session.md` 是覆寫、ID 不變 → 不算刪除 |
| 同名資料夾重複 | 前後解析到不同資料夾時會判成重建；現在的資料夾 ID 也有同一風險 |
| 搬移／垃圾桶 | 一律照**路徑**查，不會誤查到搬走或丟掉的資料夾 |
| 崩潰後重來 | 靠記錄裡的 `files`，語意同 #166 |
| 有人繞過 agora 刪掉並重建，而**所有納入比對的舊檔 ID（`session.md`、各段、`lease.json` 等）都不在** | **行為差異**：現在當活的，新做法當重建（舊的進垃圾桶、內容另存，不遺失）。見 J-2。只要有任何一個舊 ID 留下（例如 `lease.json` 或任一段），就仍是同一個資料夾，不判重建 |

## PM 的候選

| | 判斷 |
|---|---|
| a 用資料夾 ID 列那一層 | 不採用。要靠「垃圾桶裡的資料夾用 ID 列出來是空的」，搬移則分不出來；還得先有前一個 ID |
| b 用本機記的前次 ID | 不採用。建在 a 上；確認後記錄就丟，要另存一份長期快取 |
| c 合併查詢 | 不做。第 1、2 次之間沒有救援時確實沒事發生，但只省一次短查詢，還會改掉「送出前再查」的既有安全測試路徑 |
| d 刪舊段累積或延後 | 不需要。縮小根目錄就夠；延後多一份要持久化的待刪清單，且仍要在鎖內重新驗 |
| e 唯讀並行 | 不做。改完沒有可並行的慢呼叫，只會增加限流 |

## 待驗問題（PM 安排在測試資料夾；worker 的 1.60.1 與 Mac 的版本都跑）

`T` 是測試用 ULID，裡面放 `session.md` 與一個 `seg-*`；`L` 是兩個檔名的清單。

| | 指令 | 預期 | 不符代表 |
|---|---|---|---|
| V1 | `lsjson gdrive:sessions/T --hash --files-only`；再跑 `lsjson gdrive:sessions -R --fast-list --hash` | 每個檔都有非空 `ID`，兩邊一致 | 沒有 ID：永遠走退路，PR-2 沒用 |
| V2 | `copy <dir> gdrive:sessions --files-from L --no-traverse --ignore-times` 覆寫兩檔，內容相同、不同各一次 | 前後 `ID` 不變，也沒多出同名檔 | 會換 ID：只有 `session.md` 的 session 會被誤判，**PR-2 不能合** |
| V3 | `purge gdrive:sessions/T`，再跑同一個 copy | 所有 `ID` 都和原本不同 | 沿用舊 ID：偵測失效，**PR-2 不能合** |
| V4（不擋合併） | 以 `-vv` 計時比較 `delete gdrive:sessions/T --files-from L1` 與 `delete gdrive:sessions --files-from L2` | 前者只刪列出的檔、沒有整層列表，明顯較快 | 一樣慢：刪舊段的推論錯，回頭看別的原因 |

## 契約（單元層、假 rclone、假時鐘，3.12 與 3.14；括號是改壞法）

**PR-1**
- **C-1** 一個 ULID 的舊段 → 恰一次 `delete gdrive:sessions/<ULID>`，刪掉的檔與現在相同；兩個 ULID → 現行指令；失敗只警告、結束結果不變。（根改回 `sessions/`，或相對名稱拼錯）
- **C-2** `folder_ids`、刪舊段各推時鐘 → 只進 `id_list_ms`、`delete_ms`，各欄和仍等於 `hold_ms`。（拿掉任一 span）

**PR-2**
- **C-3** 更新一筆既有 session → 沒有任何 `--dirs-only`；呼叫是查、查、copy raw、copy session.md、查、（刪），≤6。（一律呼叫 `folder_ids`）
- **C-4** 在查詢 2 後、copy raw 後、copy session.md 後各插入 purge → 最終另存新 session（本輪，或查詢說資料夾不在時的下一輪），X 不在 Drive。（重建判斷恆為否）
- **C-5** 同樣三個點插入別台的新版、清舊段、刪掉重建 `lease.json` → 不 purge、不另存。（改成要求全部 ID 相等）
  - 實作後的測試範圍（r4）：別台的**清舊段**走到 ID 判斷，結果是不 purge、不另存、我們的版本送出。別台的**新版**（`session.md` 覆寫）不是這樣：本輪的無條件 copy 會蓋掉它（既有的競態，**#1077 追蹤，本 PR 不修**）。在 after_query2、after_raw，別台的新版被我們的版本蓋掉，確認通過、outbox 清空（**這是 #1077 的現況，不是保證**）；只有在 after_md 才看得到：別台的 bytes 仍在雲端、我們的版本留在 outbox。三個時點都不 purge、不另存。刪掉重建 `lease.json`（同一把、同內容）由兩支持鎖測試直接覆蓋。
- **C-6** 確認的查詢缺 ID → 留 outbox、不 purge、不另存。（空表當相同或當不同）
- **C-7** 送出前缺 ID → 呼叫序列與現在相同。（拿空表當身分）
- **C-8** copy 後崩潰、期間被 purge 重建 → 下一輪認出，含下一輪超過 16 筆。（不寫 `files`，或整庫列表不帶 `file_ids`）
- **C-9** 舊格式記錄 → 用資料夾 ID 比對。（忽略舊記錄）
- **C-10** 擋住等待時別台只加段 → 輪數照累計。（`wait_id` 用整張 ID 表）

**既有測試**：假 rclone 現在把檔案 `ID` 設成檔名，改為建立時給新號、覆寫保留、刪除忘掉。既有的刪除／救援測試**不改，直接要在新路徑上通過**；靠 `FAKE_RCLONE_NO_DIR_ID` 驗 fail-closed 的加 `FAKE_RCLONE_NO_FILE_ID=1` 走退路（只加環境變數，不改斷言）；數呼叫次數的斷言照新次數改。

## spec 要改的句子（PR-2；我沒改）

`openspec/specs/local-first-writes/spec.md`：
- `:55`「資料夾 ID 與送出前相同」→「送出前的檔案 ID 至少一個還在（拿不到檔案 ID 時：資料夾 ID 相同）」。
- `:63`、`:65`、`:85`、`:92`：「資料夾 ID 不同／相同」改成同一個「重建／沒重建」定義；`:63`「只有它算證據」改成 ID（資料夾或檔案）才算、名字仍不算；directory-not-found 與定向查詢規則不動。
- `:132`、`:135`：「逐筆那一支 MUST 用一次 `--dirs-only`」改成只在拿不到檔案 ID 或舊記錄時。

## 檢查

- 模組與依賴不變（只在 `store`、`background`，沿用 `stage_timing`），總圖不改。SOLID：S 判斷收在一個函式；O 退路是原碼；L `_Files` 仍是 `{檔名: md5}`，假物件給 plain dict 即走退路；I 不加介面方法；D 不新增依賴。符合。
- 精簡：重用既有兩次定向查詢、記錄檔、`_recreated_by_us`。更小的案是只做 PR-1（省一次整層列表，約三分之一，未達降一半）。
- 風險（降版）：舊版讀不到 `files` 記錄時，會當成「沒有記錄」（`_read_folder_record` 要求非空的 `folder_id`）。若同一份本機狀態先由新版送到一半、改由舊版接著送，而期間 session 又被別台刪掉重建，舊版可能把刪掉的 session 送回去，或讓它留在遠端，而且沒有任何警告。**部署約束**：降版前先用新版把待送區送完：`agora push session --all`（stdout 是 `{"remaining": n}`），再跑 `agora outbox status`，確認沒有任何待送的 session；還有待送就不要降版。升版不受影響（舊格式記錄照樣可讀）。
- 行數：PR-1 src 約 15、測試約 90；PR-2 src 約 70、測試約 230。

## PM 裁定

- **J-1** PR-2 走 openspec delta，和實作同一個 PR。拆成兩張 d：PR-1（刪舊段＋計時）另開單，PR-2（檔案 ID）留在 #1069。
- **J-2** 接受該行為差異：內容會另存，不遺失。
- **J-3** V1～V4 由 PMO 在測試資料夾跑；V1～V3 有任何一項不符，PR-2 不做。
