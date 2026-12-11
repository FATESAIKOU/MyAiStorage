# #729 逐 ID 發佈結果結構化輸出（設計，作者模式，待非作者審查）

狀態：待審。作者：架構師（作者模式）。需求來源：issue #729（本次未讀原文，不用 GitHub API）；依據 REPORT-2244-arch §5「逐 ID 結果只有 stderr／upload.log 的文字行」推導。若 #729 原文與本文欄位不同，以 PM 轉達為準並回頭修本文。

## 1. 目標與非目標

目標：背景 uploader 與前景發佈完成一個批次後，每個 ID 的結果以機器可讀的一行 JSON 追加到固定檔，讓 spawner（MLP）能在背景被拒、失敗後事後查詢，不必解析中文文字行。

非目標：不改 stderr／upload.log 既有文字行；不改 7／8 退出碼、`agora-lease-*` 標記行、`{"id","code"}` JSON；不新增常駐程序；不保證即時（檔案是事後紀錄）；不改 `notices`；不做 per-session 檔案或 RPC。

## 2. 現況

- `upload_batch`（`store.py:2431`）回傳「仍在等的 ULID」，過程的被拒碼存在行程全域 `publish.REFUSED`（`publish.py:12`）；背景行程結束後這些資訊只剩 `upload.log` 的文字（`publish.REFUSAL_WORDS`）。
- 成功沒有逐 ID 專用行，只有「本輪送出的 session.md：…」。
- `upload_batch` 有多個提前 `return`（如 `store.py:2697` 的 session.md 失敗），所以不能只在函式末尾記錄。

## 3. 對外介面與契約

檔案：`<state>/publish-results.jsonl`（`<state>` = `Paths.state`，同 `upload.log` 所在目錄）。UTF-8，每行一個 JSON object，以 `\n` 結尾，append-only。

欄位（v1）：
- `v`：整數 1。
- `ts`：RFC3339 UTC（取自 `store.now()`，故 `AGORA_NOW` 可注入）。
- `id`：`agora:<ULID>`。
- `result`：`"sent"`（本批次已確認送達並離開 outbox）｜`"refused"`（租約／基底拒絕，`code` 必為四碼之一）｜`"waiting"`（其他原因留在 outbox，`code` 為 null）。
- `code`：`"occupied"｜"lost"｜"stale-base"｜"unverified"｜null`，值域與 #695 C-8 完全相同。
- `owner`：本批次使用的有效租約 owner_id（見 #728；解析失敗為 null）。
- `mode`：`"background"｜"foreground"`（行程是否 detached uploader，由 `run(notices=True)` 決定）。

- **C-1 一批一次、每 ID 一行。** 每次 `upload_batch` 結束（含所有提前 return 與例外離開），對**開始時 outbox 內的每個 ID** 恰追加一行；沒有 ID 的批次不寫檔、不建檔。
- **C-2 結果判定。** `sent`＝不在 `upload_batch` 的回傳（仍在等）清單且不在 `publish.REFUSED`；`refused`＝ID 在 `publish.REFUSED`，`code` 取其值；其餘仍在等者為 `waiting`、`code:null`。同一 ID 同時在 REFUSED 與回傳等待清單→`refused`。
- **C-3 與標記行一致。** 同一批次中 `result:"refused"` 的 ID 與 code，必與當次前景的 `agora-lease-conflict|unverified` 標記行（及 exit 7／8）報告的相同；不得出現一邊有一邊無。
- **C-4 原子追加。** 每行以單次 `os.write` 到 `O_APPEND` 的 fd（行長 < 4096 B）；同一 state 內單例 uploader＋前景 push 持有 `upload.lock` 時才寫（寫入點在鎖內），行不會交錯。寫失敗（OSError）只警告、不影響發佈結果與退出碼。
- **C-5 不影響既有輸出。** 啟用本功能後，stderr、upload.log 內容、退出碼、outbox 內容與關閉前逐位元相同（不計新檔）。
- **C-6 容量。** 檔案超過 1 MiB 時，由取得 `upload.lock` 的 `background.run` 起頭整檔清空（同 `_trim_log` 風格）；讀者須容忍檔案變小（offset 大於 size 時從頭讀）。不做輪替備份。
- **C-7 capabilities。** `capabilities` 新增 `"publish_results_jsonl": true` 與 `"publish_results_file": "publish-results.jsonl"`（相對於 state 目錄的檔名）。`version` 不 bump（待決 D-1，同 #728）。

## 4. 與 #695 的相容性與不變項

不變：#695 全部契約（C-1～C-10）、7／8、標記行、JSON schema、`lease.json`、`.update` 格式。本功能只讀 `publish.REFUSED` 與 `upload_batch` 的回傳，不改它們的語意；是純旁路寫檔。與 #728 的關係：`owner` 欄位取 `lease.owner_id()`；兩單可獨立實作，#729 在 #728 之前以 `ANGAREION_IDENTITY` 為值，之後自動跟變。

## 5. 架構

新增小模組 `agora/publish_results.py`（職責：把一批結果格式化並追加；不判斷租約）。`store.upload_batch` 改名內部函式 `_upload_batch`，薄包裝 `upload_batch` 在 finally 記錄（單一出口，解決多 return）；函式內 lazy import（同 `publish`）。依賴：`store → publish_results → (publish.REFUSED, store.now)`，無環；`background`、`cli` 不動。SOLID：單一職責（格式與寫檔集中）；開放封閉（新增欄位不動發佈邏輯）。被捨棄：(1) 每個 return 前手動記錄（易漏）；(2) 把結果塞進 `notices`（語意為給人看，且前景不寫）；(3) 每 session 一個結果檔（目錄膨脹）；(4) 改 `start()` 回傳逐 ID 結果（detached 做不到，違反 #695 C-8）。

## 6. 錯誤與邊界

- state 目錄不可寫：不寫、warn 一次、不改結果。
- 批次中 ID 被 `_rescue_deleted` 改存新 ID：舊 ID 記 `waiting`／`sent` 依 C-2，新 ID 若於本批次送出則自己無「開始時」成員→不記（限制；MLP 以 notices 既有行處理）。
- crash（行程被殺）：不寫；讀者以「outbox 仍有該 ID 且檔案無新行」推斷未知。
- mirror push（`push_mirror`）不經 `upload_batch`，本版不記（未列入契約；見風險）。

## 7. 測試計畫（每條契約一個轉紅測試）

- T-1（C-1）：假 Drive、inline，outbox 放 2 個 ID 一批，斷言檔恰 2 行、ID 集合相等；空 outbox 檔不存在；模擬 session.md 失敗的提前 return 仍有 2 行。拿掉包裝 finally 即紅。
- T-2（C-2）：三案：成功→`sent`；以 `_lease_gate` 輔助造 occupied→`refused`／`occupied`；`FAKE_RCLONE_FAIL` 造一般失敗→`waiting`／null。
- T-3（C-3）：被拒案同時抓 stderr 標記行與 CLI 退出碼，與 jsonl 的 id／code 相等。
- T-4（C-4）：寫入失敗（目錄唯讀／monkeypatch `os.write` 拋 OSError）發佈結果與退出碼不變；兩個 append 序列行不交錯（行皆可 `json.loads`）。
- T-5（C-5）：同一情境開關比對 stderr、upload.log、outbox 樹與退出碼（新檔除外）。
- T-6（C-6）：寫入 >1 MiB 假檔後 `background.run` 起頭被清空；讀者 offset 回捲案。
- T-7（C-7）：capabilities 整體相等斷言更新（`test_fingerprint_683.py`），並斷言檔名與實際寫出的檔名同一常數。
- 回歸：`test_upload_batch.py`、`test_background.py`、`test_lease_publish_695.py`、`test_lease_exit_695.py`、`test_stage_crash_640.py`。

## 8. 風險、未驗、待決

- 未驗：`upload_batch` 所有 return 路徑的完整清單（本文只列到 session.md 失敗與列表失敗兩類，實作者須逐一核對）；真 Drive；多行程同時寫（靠 upload.lock，推論）。
- **D-1（待 PM／MLP）**：capabilities version 是否 bump（建議不）。
- **D-2（待 PM）**：是否納入 `push_mirror` 路徑與 `delete`/trash（本版不納，若要納入需另列契約）。
- **D-3（待 MLP w3）**：欄位 `mode`、`owner` 是否需要；是否需要 `ts` 之外的批次 id（`batch`）供分組。
- **D-4（待 PM）**：未讀 #729 原文，欄位以推導為準。

## 9. 給 MLP w3 確認的介面摘要（可直接貼）

- 檔案：`<state>/publish-results.jsonl`（state 目錄＝`AGORA_STATE_DIR` 或預設；與 `upload.log` 同目錄），append-only，每行一個 JSON：`{"v":1,"ts":"<RFC3339 UTC>","id":"agora:<ULID>","result":"sent|refused|waiting","code":"occupied|lost|stale-base|unverified|null","owner":"<owner_id|null>","mode":"background|foreground"}`。
- 每次發佈批次結束，對批次開始時 outbox 內每個 ID 寫恰一行；`refused` 的 code 與前景標記行／退出碼 7／8 一致；`waiting` 表其他原因留在 outbox。沒有 ID 時不寫。
- 偵測：`agora capabilities --json` 的 `capabilities.publish_results_jsonl`（true）與 `capabilities.publish_results_file`（`"publish-results.jsonl"`）。version 暫不 bump。
- 檔案超過 1 MiB 由 uploader 啟動時清空；讀者請以 offset 追蹤，offset>size 時從頭讀。事後紀錄，非即時；crash 時可能缺行。
- 不變：#695 契約、7／8、標記行、JSON schema、stderr／upload.log 文字。
