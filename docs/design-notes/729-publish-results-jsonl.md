# #729 逐 ID 發佈結果結構化輸出（設計，作者模式，第 1 輪修正，待非作者審查）

狀態：待審（第 1 輪修正後）。作者：架構師（作者模式）。需求來源：issue #729（本次未讀原文，不用 GitHub API）；依據 MLP#2244、#695 調查中「逐 ID 結果只有 stderr／upload.log 的文字行」推導。若 #729 原文與本文欄位不同，以 PM 轉達為準並回頭修本文。

## 1. 目標與非目標

目標：背景 uploader 與前景發佈完成一個批次後，每個 ID 的結果以機器可讀的一行 JSON 追加到固定檔，讓 spawner（MLP）能在背景被拒、失敗後事後查詢，不必解析中文文字行。

非目標：不改 stderr／upload.log 既有文字行；不改 7／8 退出碼、`agora-lease-*` 標記行、`{"id","code"}` JSON；不新增常駐程序；不保證即時（檔案是事後紀錄）；不改 `notices`；不做 per-session 檔案或 RPC。

## 2. 現況（讀碼，基準 `origin/main` `cef70e54`）

- `upload_batch`（`store.py:2431`）回傳「仍在等的 ULID」，過程的被拒碼存在行程全域 `publish.REFUSED`（`publish.py:14`）；背景行程結束後這些資訊只剩 `upload.log` 的文字（`publish.REFUSAL_WORDS`）。
- 成功沒有逐 ID 專用行，只有「本輪送出的 session.md：…」。
- `upload_batch` 有多個提前 `return`（如 `store.py:2698` 的 session.md 失敗，以及 `2673`、`2685`），所以不能只在函式末尾記錄。
- **「不在回傳清單」不等於「送達」。** 條目離開批次還有三條非送達路徑：損壞隔離（`quarantine`，`store.py:2464`，`continue`，不進 `entries` 也不進 `left`）、救回（`_rescue_deleted`，`store.py:2524`、`2585`、`2638`、`2769`；舊 ID 資料夾移走，內容以新 ID 存下）、legacy（`store.py:2466`，進 `left`）。送達只發生在確認點（`store.py:2811-2822`：`shutil.rmtree(done)`、`_forget_folder_record`、`publish.REFUSED.pop`）。
- 同一指令內可有多個批次：`cache.py:310` 與 `315` 在同一把鎖內呼叫兩次 `upload_batch`；背景 uploader 迴圈多輪（`background.py:99-104`）。

## 3. 對外介面與契約

檔案：`<state>/publish-results.jsonl`（`<state>` = `Paths.state`，同 `upload.log` 所在目錄）。UTF-8，每行一個 JSON object，以 `\n` 結尾，append-only。

欄位（v1）：
- `v`：整數 1。
- `ts`：RFC3339 UTC（取自 `store.now()`，故 `AGORA_NOW` 可注入）。
- `batch`：字串 `"<pid>.<n>"`（`n` 為該行程內第幾個有記錄的批次，從 1 起）。同一次批次的所有行共用同值，供分組；**批次之間的先後以檔內行序為準**（追加在鎖內，見 C-4），不解析 `batch` 比較大小。
- `id`：`agora:<ULID>`。
- `result`：`"sent"`（本批次**確認送達**並離開 outbox）｜`"refused"`（租約／基底拒絕，`code` 必為四碼之一）｜`"waiting"`（其他原因留在 outbox，`code` 為 null；含 legacy 條目）｜`"rescued"`（原 ID 被刪除而救回，內容改存為新 ID；原 ID 並未送達；`rescued_as` 為新 ID 字串，救不回時 null）｜`"quarantined"`（條目損壞，已移到 `outbox/.bad`，沒送到 Drive）。
- `code`：`"occupied"｜"lost"｜"stale-base"｜"unverified"｜null`，值域與 #695 C-8 相同；僅 `refused` 非 null。
- `rescued_as`：只在 `rescued` 出現。
- `owner`：本批次使用的有效租約 owner_id（見 #728；解析失敗或長度超過 256 位元組為 null）。
- `mode`：`"background"｜"foreground"`（行程是否 detached uploader，由 `run(notices=True)` 決定）。

- **C-1 一批一次、每 ID 一行。** 每次 `upload_batch` 結束（含所有提前 return 與例外離開），對**開始時 outbox 內的每個 ID** 恰追加一行；沒有 ID 的批次不寫檔、不建檔。同一 ID 在一個**指令**內可因多個批次出現多行，**讀者取該 ID 檔內最後一行為最終結果**（W6）；`batch` 只供分組。
- **C-2 結果判定：以事件記錄，不由回傳清單反推。** `_upload_batch` 內帶一個結果記錄器（`ResultRecorder`），在下列**事件點**登記（登記是純旁路，不改任何既有 `say`、回傳值或流程）：
  1. 損壞隔離（`store.py:2464`，`quarantine` 之後）→ `quarantined`。
  2. 每個 `_rescue_deleted` 呼叫點（`store.py:2524`、`2585`、`2638`、`2769`）→ 舊 ID `rescued`，`rescued_as` 為其回傳值。
  3. 確認點（`store.py:2819` 附近，`publish.REFUSED.pop` 同處）→ `sent`。**只有此處產生 `sent`。**
  4. 結束時（`finally`）：已登記者照登記；其餘開始時成員，若在 `publish.REFUSED` → `refused`（`code` 取其值）；否則 `waiting`、`code:null`（含 legacy、列表失敗、md5 不符、上傳期間有新版本、提前 return 的未處理者）。
  - 因 `sent` 在確認點登記，其後 `_clean_segments` 等拋例外時（`store.py:2824`），已確認者仍為 `sent`、其餘為 `waiting`；`finally` 一律寫出，例外照常向上傳（W8）。
  - 同一 ID 同時已登記 `sent` 又在 `REFUSED`：不會發生（確認點已 `pop`）；若發生以 `sent` 為準。未登記者在 `REFUSED` 與 `left` 同時→`refused`。
  - 開始時不在 outbox 的新 ID（如救回所產生的新 ID）不記（限制；見 §6）。
- **C-3 與標記行一致（限定範圍）。** 對**該指令自己的 ID**（`_lease_exit` 檢視的集合，`cli.py:255-262`），前景模式下 `result:"refused"` 的 ID 與 code，必與當次 `agora-lease-conflict|unverified` 標記行及 exit 7／8 報告的相同。批次內屬於其他指令的 ID 可能有 `refused` 行而本指令無標記行，屬正常；**背景模式沒有標記行，C-3 不適用**。
- **C-4 原子追加。** 每行以單次 `os.write` 到 `O_APPEND` 的 fd；行長上限靠欄位長度保證（`id`、`batch`、`rescued_as` 為固定短字串，`owner` 超過 256 位元組改記 null），整行必小於 4096 B（L2）。寫入點在 `upload.lock` 內（單例 uploader 與前景 push 皆持鎖），行不會交錯。寫失敗（OSError）只警告、不影響發佈結果與退出碼。
- **C-5 不影響既有輸出。** 啟用本功能後，stderr、upload.log 內容、退出碼、outbox 內容與關閉前逐位元相同（不計新檔）。實作者在 PR 內須列出 `_upload_batch` 的所有 `say` 輸出點並逐一標示「不變」（W12；本設計只定「記錄器不得改 `say`」的規則，不在設計階段逐行枚舉）。
- **C-6 容量：換新檔。** 取得 `upload.lock` 的 `background.run` 起頭，若 `publish-results.jsonl` 超過 1 MiB：`os.replace` 成 `publish-results.jsonl.1`（覆蓋舊的 `.1`），隨後的追加會建立新檔。**不**截斷原檔。讀者以 `(st_dev, st_ino, offset)` 追蹤：inode 改變或檔案不存在→先把 `.1` 讀完（若其 inode 為先前追蹤的那個，從 offset 續讀；否則從頭讀）再讀新檔從 0 起；`offset > size` 同樣從頭讀。保證只保留最近一代備份（W10）。
- **C-7 capabilities。** `capabilities` 新增 `"publish_results_jsonl": true` 與 `"publish_results_file": "publish-results.jsonl"`（相對於 state 目錄的檔名）。**`version` bump（PM 裁定 D-1）**：本單 → 7，#728 → 6；兩單實作順序不同時，`version` 依**合併順序**遞增；測試以欄位存在為主，`version` 的值只寫進該單自己的測試。

## 4. 與 #695 的相容性與不變項

不變：#695 全部契約（C-1～C-10）、7／8、標記行、JSON schema、`lease.json`、`.update` 格式。本功能只讀 `publish.REFUSED` 並在事件點登記，不改它們的語意；是純旁路寫檔。與 #728 的關係：`owner` 欄位取 `lease.owner_id()`；兩單可獨立實作，#729 在 #728 之前以 `ANGAREION_IDENTITY` 為值，之後自動跟變。#728 的 `owner-mismatch` 不寫入 `publish.REFUSED`，所以 `code` 值域不受影響。

## 5. 架構

新增小模組 `agora/publish_results.py`（職責：記錄器、把一批結果格式化並追加；不判斷租約）。`store.upload_batch` 改名內部函式 `_upload_batch(…, rec)`，薄包裝 `upload_batch` 建立記錄器、在 `finally` 呼叫 `rec.flush()`（單一出口，解決多 return 與例外）；事件點只呼叫 `rec.quarantined(ulid)`／`rec.rescued(old, new)`／`rec.sent(ulid)` 三個一行函式。函式內 lazy import（同 `publish`）。依賴：`store → publish_results → (publish.REFUSED, store.now)`，無環；`background`（只在 `run` 起頭做 C-6 換檔）、`cli` 不動。SOLID：單一職責（格式與寫檔集中）；開放封閉（新增欄位不動發佈邏輯）。被捨棄：(1) 每個 return 前手動記錄（易漏）；(2) 由回傳清單反推結果（會把隔離、救回記成 sent，審查 H1／W9）；(3) 把結果塞進 `notices`（語意為給人看，且前景不寫）；(4) 每 session 一個結果檔（目錄膨脹）；(5) 改 `start()` 回傳逐 ID 結果（detached 做不到，違反 #695 C-8）；(6) 截斷整檔（讀者無法偵測，W10）。

## 6. 錯誤與邊界

- state 目錄不可寫：不寫、warn 一次、不改結果。
- 批次中 ID 被 `_rescue_deleted` 改存新 ID：舊 ID 記 `rescued`（附 `rescued_as`）；新 ID 若在同批次送出，因非「開始時」成員不記（限制；MLP 以 `rescued_as` 反查，並以 notices 既有行處理）。
- 損壞隔離：記 `quarantined`；條目已不在 outbox，MLP 不應等它。
- crash（行程被殺）：不寫；讀者以「outbox 仍有該 ID 且檔案無新行」推斷未知。`finally` 在一般例外會寫；`SIGKILL` 不會。
- mirror push（`push_mirror`）、`delete`／trash queue 不經 `upload_batch`，本版不記（未列入契約；見風險）。

## 7. 測試計畫（每條契約一個轉紅測試）

- T-1（C-1）：假 Drive、inline，outbox 放 2 個 ID 一批，斷言檔恰 2 行、ID 集合相等、`batch` 相同；空 outbox 檔不存在；模擬 session.md 失敗的提前 return 仍有 2 行；同指令兩個批次（`cache.py:310`／`315` 路徑）→同 ID 兩行，讀者取最後一行為最終結果（先 `waiting` 後 `sent`）。拿掉包裝 finally 即紅。
- T-2（C-2）：七案，各斷言 `result`／`code`：成功→`sent`；以 `_lease_gate` 輔助造 occupied→`refused`／`occupied`；`FAKE_RCLONE_FAIL` 造一般失敗→`waiting`／null；**損壞條目（壞 header）→`quarantined` 且絕不為 `sent`**；**legacy raw layout→`waiting`**；**`_rescue_deleted`（遠端已刪的 update）→舊 ID `rescued` 且 `rescued_as` 為新 ID、絕不為 `sent`**；**`_clean_segments` 拋例外（monkeypatch）→已確認者 `sent`、其餘 `waiting`，例外照常傳出**。拿掉任一事件點即紅。
- T-3（C-3）：被拒案同時抓 stderr 標記行與 CLI 退出碼，與 jsonl 中**該指令自己 ID** 的 id／code 相等；另案：outbox 內有他人 ID 被拒→有 jsonl 行但本指令無標記行、退出碼不受影響；背景模式不斷言標記行。
- T-4（C-4）：寫入失敗（目錄唯讀／monkeypatch `os.write` 拋 OSError）發佈結果與退出碼不變；兩個 append 序列行不交錯（行皆可 `json.loads`）；超長 `owner`（>256 B）→null 且行長 <4096。
- T-5（C-5）：同一情境（T-2 各案）開關比對 stderr、upload.log、outbox 樹與退出碼（新檔除外）。
- T-6（C-6）：寫入 >1 MiB 假檔後 `background.run` 起頭被 rename 成 `.1`、原路徑不存在（後續追加建新檔）；讀者案：先讀到 offset，換檔後再長過舊 offset，讀者仍以 inode 改變偵測並先讀 `.1` 尾巴再讀新檔，無遺漏、無半行。
- T-7（C-7）：capabilities 含 `publish_results_jsonl`、`publish_results_file`，檔名與實際寫出的檔名同一常數；`version` 為本單 PR 合併時的值（更新 `test_fingerprint_683.py`）。
- 回歸：`test_upload_batch.py`、`test_background.py`、`test_lease_publish_695.py`、`test_lease_exit_695.py`、`test_stage_crash_640.py`。

## 8. 風險、未驗、待決

- 未驗：`_upload_batch` 所有 return 路徑的完整清單（本文列到 `2673`、`2685`、`2698` 與末尾 `2825`，實作者須逐一核對）；真 Drive；多行程同時寫（靠 upload.lock，推論）；`say` 輸出點的逐行不變性（C-5，留給實作 PR）。
- 已決（PM 裁定）：D-1 version 要 bump（本單 7，#728 為 6，依合併順序）；結果以事件記錄的「確認送達」集合判定，新增 `rescued`；讀者取同 ID 最後一行並有 `batch`；C-6 採換新檔。
- 本作者新增的決定（供 PM 確認）：另加結果值 `quarantined`（brief 只指定 `rescued`；隔離也不是送達，記成 `waiting` 會讓 MLP 空等）。
- **D-2（待 PM）**：是否納入 `push_mirror` 路徑與 `delete`／trash（本版不納，若要納入需另列契約）。
- **D-3（待 MLP）**：欄位 `mode`、`owner` 是否需要。
- **D-4（待 PM）**：未讀 #729 原文，欄位以推導為準。

## 9. 給 MLP 確認的介面摘要（可直接貼）

- 檔案：`<state>/publish-results.jsonl`（state 目錄＝`AGORA_STATE_DIR` 或預設；與 `upload.log` 同目錄），append-only，每行一個 JSON：`{"v":1,"ts":"<RFC3339 UTC>","batch":"<pid>.<n>","id":"agora:<ULID>","result":"sent|refused|waiting|rescued|quarantined","code":"occupied|lost|stale-base|unverified|null","owner":"<owner_id|null>","mode":"background|foreground"}`；`rescued` 另有 `rescued_as`。
- 每次發佈批次結束，對批次開始時 outbox 內每個 ID 寫恰一行；**同一 ID 可因多批次有多行，請取檔內最後一行**。`sent`＝確認送達；`refused` 的 code 與前景標記行（該指令自己的 ID）／退出碼 7／8 一致；`waiting` 表其他原因留在 outbox（含 legacy）；`rescued`＝原 ID 未送達、內容改存為 `rescued_as`；`quarantined`＝損壞已移到 `outbox/.bad`。沒有 ID 時不寫。
- 偵測：`agora capabilities --json` 的 `capabilities.publish_results_jsonl`（true）與 `capabilities.publish_results_file`（`"publish-results.jsonl"`）。version 隨本單合併 bump（#729 先合併為 6，否則 7）；請以欄位存在為 gate。
- 檔案超過 1 MiB 時，uploader 啟動時改名為 `publish-results.jsonl.1`（只留一代）；讀者請以 inode＋offset 追蹤，inode 改變就先把 `.1` 讀完再讀新檔。事後紀錄，非即時；crash 時可能缺行。
- 不變：#695 契約、7／8、標記行、JSON schema、stderr／upload.log 文字。
