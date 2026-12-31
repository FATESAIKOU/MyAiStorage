# #1067 上傳鎖計時：補上沒有歸屬的時間（設計 r1，PM 核准；基底 `79218e38`）

**結論**：A 一個 PR，在既有計時行加 9 欄（src 約 50 行＋測試約 130 行）。B **等計時數據再說**，本單不動鎖的規則。

## A. 做法

- **模組**：`stage_timing.py`（葉，只用標準庫）加三個函式；`store`、`lease` 只插計時點，`background` 開收集與印行。依賴多 `lease`／`background` → `stage_timing`，無環。
- **介面**：`holding(totals | None)` 開收集（只有 `notices=True` 傳 dict）；`span(key | None)` 把時間記到 `totals[key]`，**已在另一個 span 裡就不記**（最外層贏，`None` 只佔位）；`drive_call()` 記次數、最長、`TimeoutExpired` 次數，並套 `span("other_drive")`。沒在收集時三者都不做事；時鐘用 `stage_timing.clock`。
- **插點**：`Drive.stage` 最外層套 `span(None)`（原累計不動）；`Drive._run` 的 `_communicate` 套 `drive_call()`（唯一 rclone 出口）；`acquire_all` 的 settle 等待套 `span("lease_wait")`；`session_write_lock` 取鎖迴圈套 `span("session_lock")`；`_md5_deadlined` 與 `_build_batch` 呼叫套 `span("local")`。

| 新欄位 | 意義 |
|---|---|
| `other_drive_ms` | 四個既有階段**以外**的 rclone 牆鐘時間 |
| `lease_wait_ms` | 租約固定等待 |
| `session_lock_ms` | 取 session 寫入鎖的等待 |
| `local_ms` | 整份 raw 的 md5、切段與寫批次目錄 |
| `unattributed_ms` | `hold_ms` 減以上四欄與既有四個 `_ms` 欄（整數相減，九欄相加恰等於 `hold_ms`；不截成 0） |
| `drive_calls`／`drive_max_ms`／`drive_timeouts` | 本次握鎖**全部** rclone（含階段內）的次數、最長一次、被我們的上限砍掉的次數 |
| `at` | 印這一行的時刻（epoch 整數秒，用 `store.now()`）；PMO 要求能和其他紀錄對時，其他 log 行不加時刻 |

既有欄位名稱與意義不變。結果寫檔、索引、改名、刪暫存、`_waiting` 留在未歸屬；它偏大再加點。

## 契約（測試全用假時鐘，3.12 與 3.14；括號是改壞法，要轉紅）

- **C-1** 四階段、階段外 rclone、租約等待、寫入鎖等待、本機、其他各花不同秒數 → 各欄正確，九欄和＝`hold_ms`。（`unattributed_ms` 固定印 0）
- **C-2** 階段內的 rclone 只進階段欄、仍計 `drive_calls`；span 內的 span 不重記。（拿掉最外層判斷，或 `Drive.stage` 的佔位）
- **C-3** 兩次呼叫 1 秒與 3 秒、後者逾時 → `2`／`3000`／`1`；拋出的 `StoreError` 與現在相同。（逾時路徑不累計）
- **C-4** 走真的 `acquire_all`（假 waiter 推時鐘）→ `lease_wait_ms`＝settle；前後的 rclone 進 `other_drive_ms`。（拿掉 span）
- **C-5** 寫入鎖被占一段才放 → `session_lock_ms`＝該段。（拿掉 span）
- **C-6** md5（送出前、確認後）與建批次各推時鐘 → `local_ms`＝總和。（拿掉任一點）
- **C-7** inline、`push --all` 不印行、執行中沒有收集器。（`holding` 不看 `notices`）
- **C-8** 讓出後第二行從 0 起算。（`totals` 移到迴圈外）
- **C-9** 行內只有固定欄名與整數；限流、例外收尾照印；寫不出不改結果。`test_upload_yield_1060.py` 的整行比對要加新欄位。`at` 等於假時鐘的整數秒。（多印路徑或 ID；不在 `finally` 印；`at` 改用開始時刻）

測試策略：單元層、假 rclone、不連 Drive；同時換 `stage_timing.clock` 與 `store.time`。

## B. 能不能移出鎖

**租約 30 秒**：觸發條件是受管更新的租約過期超過 90 秒（TTL 600），每輪最多一次，一次握鎖多輪可多次。等待時 `entries`／`documents`／遠端列表都在記憶體，**不能原地放鎖再拿回**：

1. 另一個上傳者（新起的背景、inline、`push`）送掉更新版，醒來後用舊內容蓋回去；確認步驟在 copy 之後，擋不住倒退。
2. outbox 換版：現在已有保護（`mark_sending`、確認比對），但救不了第 1 點。
3. 租約：同機第二個上傳者看到剛寫、未讀回的租約是自己的，`_plan_acquire` 回 None，**不等就發佈**。別台搶租約仍由讀回擋住。
4. 刪除：別的上傳者 purge 了該 session；資料夾 ID 在等待後才讀，偵測不到，copy 會把它建回來。
5. 崩潰：flock 自動放、條目留著、Drive 上留一份未讀回的租約（今天就如此，下一輪直接沿用）。

要做就得是「寫租約 → 結束本輪 → 鎖外等 → 重取鎖 → 整輪重做」：`acquire_all` 拆兩段；自己的租約未滿 `started_at`＋settle 算未確認；`publish.refuse` 多「待確認」（不算拒絕、不停放）；`_run` 的 `seen` 不可當成失敗；`publish-results` 每 ID 一行與 #1060 C-1 要改；inline／`push` 照舊原地等。約 100～150 行 src。最多省每輪 30 秒，只在有人等鎖時有用。**重開條件（PM 核准）**：至少 10 行計時，`lease_wait_ms` 占 `hold_ms` 中位 ≥ 25%。

- **清理舊段**：不移。刪哪些依本輪確認；放鎖後別的上傳者可能重新引用同名舊段。
- **算 md5**：送出前那次技術上可移（取鎖後要重驗沒換版）；確認後那次持有 `.done-` 認領，不可移。先看 `local_ms`。
- **切段**：暫不移。`_build_batch` 開頭刪所有 `batch-*`，要先改清理規則。
- **讀資料夾 ID**：不移。前後兩次夾住 copy 以偵測中途被刪，前一次離開鎖會讓本機的刪除插進來。

## issue 讀碼清單的核對（大致正確）

- `folder_ids` 前後各一次只在更新 ≤ 16 筆；超過時用整包列表的 ID。
- 漏列的階段外呼叫：`_sessions_verdict`、`really_gone`、`_recreated_by_us` 的定向查、`_ids_of`、刪除失敗時的遞迴列表＋定向查。
- 定向查有較短上限（推測／租約類 10 秒、確認類 60 秒），不是 300 秒。
- 寫入鎖是**每筆**各一次，`restore_done` 與刪除救援也會等。

## 檢查

- SOLID：S 計時在葉模組、業務碼只插點；O 欄位在一張表；L 不適用；I 三個小函式；D 依賴指向葉模組。符合。
- 精簡：重用 `stage_timing`、同一個 `totals`、`TIMING_STAGES`。不選：掛在 `Drive` 上累計（寫入鎖拿不到 drive）；替呼叫點包 `Drive.stage`（會改 `DeadlineExceeded.op`）；每次呼叫一行 log。
- 風險／未決：行變長；rclone 自己重試後回非 0 不算 `drive_timeouts`。B 的重開條件由 PM 定。
- PR：一個。
