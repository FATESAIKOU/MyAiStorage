# #652 看門狗與 PM 活躍：設計提案 v1

狀態：作者模式草案，待 PM 對 §1 的範圍及跨 repo 契約裁定、非作者審查；尚未核准實作。來源：MyAiStorage #652 與 MyPMO#570 的留言 7313150443。以下標「提議」的是架構師的介面提案，不是已核准的需求。

## 1. 判斷點與範圍

提議一個實作 PR：`src/pmo/teammsg.py`、`tick.py`、`due.py`、`teamstate.py`、`dispatch.py` 與測試。最後一個檔是相對派工預期四個模組的範圍擴張，**須 PM 裁定**：本 repo `dispatch._record_dispatch` 也會寫共享 state，鎖內重設三個 ack 欄位、保留未知欄位（`src/pmo/dispatch.py:395-445`）。若不改它，同單重派會丟 ack，換單後舊的 `pm_active_at`、`ack_required: false` 會沿用；只靠 tick 無從可靠辨別舊欄位歸哪張單。可選方案是另外增加帶 ticket 的綁定欄位並仍解決 ack 的重派，但仍需寫入者合作。建議納入本 repo 寫入者的狀態重設，不在此 PR 加 no-ack CLI 或正文偵測；MyPMO `dispatch.py` 的修改與固定頭文字由 PMO 隊員另做。PM 請確認兩側負責人和部署順序。

#407（commit `8d07acd`）放寬正式 ack：接受 repo 短名及一個標籤，仍要求「收到」後緊接工單。#652 另記活動，不把 `收到 #1945` 變成正式 ack；原判定與 `[ack]` 保留。

## 2. 模組、介面與唯一讀寫表

共享 state 是每 team 的 JSON；下表是完整的本設計讀寫責任。欄位變更走 `teamstate` 的 schema 與同一把 team lock。新欄位沒有版本號；缺席與 null 的語意見契約。

| 欄位／介面 | 寫入者 | 讀取者與責任 |
|---|---|---|
| `ticket`, `dispatched_at`, `received_at` | 兩側派工寫入者；後者是後端時間，前者是既有 since 時間 | `teammsg` 判活動時間；`due` 算起點；`tick` 派動作 |
| `ack_at`（字串或 null） | `teammsg` 正式收到；兩側派工寫入者重設／同單沿用 | `due` 結束看門狗；不改正式收到定義 |
| `pm_active_at`（UTC 時間字串或 null） | `teammsg` 寫合格訊息的 `received_at`；兩側派工寫入者同單沿用、新單清除 | `due` 在 poke 後停升級；`teamstate` 驗型別 |
| `ack_required`（boolean，缺席視為 true） | MyPMO 派工端在明示 no-ack 時寫 false；每次派工決定並重設；本 repo 派工預設清除或設 true | `due` 讀 false 停止所有看門狗；`teamstate` 驗型別 |
| `ack_poke_at`, `ack_escalated_at`（字串或 null） | `tick` claim；兩側派工寫入者決定重設／同單沿用 | `due`、`tick` 判階段；同單沿用防重複 |
| `watchdog_deadline(st, now) -> datetime | None` | `due` 提供純計算 | `tick._watchdog_for`、`due.earliest_due`（供 tick 與 wake show）；無新增 CLI |
| `process_team_messages(ctx, messages, seen, *, lock_timeout, lock_skipped) -> list[str]` | `teammsg` 提供 | tick／inbox 呼叫；事件與 state 更新，鎖內重讀 |

依賴方向：`teammsg → teamstate/timeutil`，`tick → teammsg/teamstate/due`，`wake → due`，`due → timeutil`；`dispatch → teamstate`。不引入反向依賴。`teamstate` 不決定訊息語意，`due` 不做 I/O，`tick` 管動作。現行 `dispatched_at = received_at - 60 秒`（`dispatch.py:63,376-389`），所以它不是派送的精確時刻；本提案為排除派工前發言，使用 `received_at` 作嚴格下界，缺少或無法解析時拒絕記活動。這比提案文字的 `dispatched_at` 更嚴格，須 PM 確認；重派沿用已記活動不再與新的 received_at 比較。

## 3. 可驗收契約（提議）

- C-1：開啟且有 ticket 的 team，訊息 `from` 精確等於 `team.pm`、`channel` 精確等於 `team.channel`，訊息 `received_at` 可解析且嚴格晚於當前派工 `received_at`，在 team lock 內重讀確認後記 `pm_active_at` 為該訊息時間；多則取最晚時間。沒有內文限制；不以讀取處理時間充當訊息時間。
- C-2：秘書已認領的 dispatch 訊息、PMO 自己送的訊息、已 seen 訊息、其他寄件者／頻道、派工前或同時刻、缺失／無效時間、closed／無 ticket 的訊息均不寫活動。保留既有 `[msg]`／去重流程。時鐘與後端資料不可靠可能漏記，交測試與營運評估。
- C-3：正式 ack 仍由既有 `is_ticket_ack` 判斷並寫 `ack_at` 與印 `[ack]`；不以活動代替 ack。不可因已有 `pm_active_at` 提前跳過 ack 比對；既有 ack 比對範圍與活動的頻道／時間門檻各自獨立。
- C-4：`ack_required` 缺席或 true 時，未 ack、未 poke 的 deadline 仍為 `received_at`（否則 `dispatched_at`）加 10 分鐘，即使有活動；已 poke 時，若有 `pm_active_at` 則 deadline 為 None，否則為 poke 時間加 10 分鐘；已有 ack、已升級、closed 或無有效起點依既有規則。`ack_required: false` 在任何階段都回 None。這是「只放寬升級，poke 不動」：不能將活動一律放在 deadline 開頭回 None，否則連第一次 poke 也停；poke 成功與否既有錯誤輸出另見 C-9。
- C-5：`tick` claim 前在同一 team lock 內重讀並重算 deadline、ticket 與階段；條件已變或 ticket 已換則不 claim、不動作。因外部 poke 在鎖外，測試活動／換單與 claim 交錯；claim 後才發生的新訊息與送出動作之間仍有窗口，不能承諾撤銷已 claim 的動作。
- C-6：兩側派工者在鎖內比較原 ticket 與新 ticket 的完整字串：同單保留 `ack_at`、`pm_active_at`、`ack_poke_at`、`ack_escalated_at`；不同單清除四者。每次派工獨立決定 `ack_required`，一般派工為 true／缺席，明示 no-ack 為 false。這是兩側共同契約，MyPMO 實作不在本 PR；本 repo 寫入者也須遵守。
- C-7：舊寫入者若保留未知欄位，可能在換單後保留舊活動或 false；若丟棄未知欄位，可能失去活動或 no-ack。新讀端缺欄位時使用 C-4 預設，不能自行恢復丟失的資料。兩邊可獨立部署而能讀取欄位，但完整行為須兩邊寫入者遵守 C-6；部署期間的風險須 PMO 管理，不能宣稱先後部署皆有完整保證。
- C-8：`teamstate` 接受缺席／null／字串的 `pm_active_at`、缺席／布林的 `ack_required`；其他型別拒絕為 schema 錯誤，不把損壞值解作 false。無法解析的活動時間不視為有效活動；未知欄位照既有保存。
- C-9：no-ack 只抑制看門狗的 poke 與升級；活動只抑制升級。既有 `_poke` 送不到會直接印 `[要本人處理]`（`tick.py:530-539`），這不是 10 分鐘後升級：六筆重放須用成功的假 poke 或 worker handoff，另測送不到仍報錯；不能據此承諾所有情況都沒有該標籤。

## 4. 測試策略

在 `tests/` 使用隔離 fixture、假訊息／假時鐘／假 sidecar，不接真服務。以 C-1～C-9 對照單元測試，並在 tick 整合測試驅動訊息、deadline、claim 與輸出；測試名稱由實作者在報告逐條列出。重放時間 UTC，日期依表；收到時間即派工後端 `received_at`：

| 案例 | 派工 | 合格 PM 發言 | 預期 |
|---|---|---|---|
| 11-28 MAS #565 | 14:39:02 | 14:41:06 | 不升級 |
| 11-28 MCQ #565 | 16:13:32 | 16:20:18 | 不升級 |
| 11-28 MCC #292 | 16:42:24 | 17:07:52 | 不升級；先 poke |
| 11-28 LGW #565 | 首派 13:44:07；同單重派 14:02:35 | 13:45:40 | 同單沿用，不升級 |
| 11-28 w3 #297 | 13:57:14 | 無 | 已由派工端寫 false，不 poke、不升級 |
| 12-01 w2 #1945 | 06:18:04 | 06:20:25，收到 #1945 設計小修 r3.10 | 活動而非正式 ack，不升級 |
| 控制 MyAiEntry #604 | 11-28 16:42:17 | 無 | 一次 poke，10 分鐘後升級一次 |

六筆測試要求成功 poke／worker handoff 下 `[要本人處理]` 不出現；LGW 先處理首派發言再模擬同單重派；w3 以 state 記號模擬 MyPMO 新寫入端，不能只從正文推斷。邊界：06:17:40 的派工前發言不算；別隊頻道／非 PM／同時刻／無效時間；真正收到寫 ack 並印事件；活動在 poke 前後、已 claim 與未 claim 的交錯、換單與同單、no-ack 到一般派工、舊寫入者保留／丟棄欄位、schema 壞值與 wake 的 next due。`tests/unit/test_pmo_tick_due.py` 的 poke、升級、併發與鎖測試不得改弱；`test_pmo_teammsg.py` 的 ack 與 lookalike、`test_pmo_teamstate.py` schema／未知欄位、`test_pmo_dispatch.py::test_send_keeps_unknown_state_fields_and_clears_the_old_watchdog` 均須檢查並針對新舊單明確更新；其中 lookalike 仍不是 ack，但若合格 PM 發言可抑制升級。

## 5. SOLID、替代方案與風險

S：訊息、狀態、純到期、動作分屬各模組；O：新增狀態不改訊息匹配器；L：舊 state 缺欄位依 C-7 讀取；I：沿用小介面；D：due 不依賴 I/O，tick 依賴既有埠。逐條以 C-1～C-9 和 §4 驗證；相容是讀取相容，不代表舊寫入者提供新行為。

捨棄將活動寫進 ack（污染正式收到）、活動一律關閉 deadline（會停 poke）、tick 掃正文猜 no-ack（來源不可靠且不在派工寫入邊界）、不改本 repo dispatch（舊狀態跨單污染）。

待 PM 決定：§1 是否擴入本 repo dispatch、使用 received_at 作下界、驗收與跨 repo 上線安排；PMO 決定 MyPMO 的記號與寫入者實作。來源只提供重放時刻，未提供所有訊息正文與完整 state；測試是根據表的合成重建。排程／訊息並行在 C-5 有剩餘窗口；交錯測試需明示其邊界。設計須非作者照本清單審查，作者不自審。未跑實作測試。
