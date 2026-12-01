# #652 看門狗與 PM 活躍：設計提案 v3

狀態：作者模式，J-652-1～12 已裁；待 PMO 確認跨 repo 欄位契約、非作者審查，尚未核准實作。來源：MyAiStorage #652、MyPMO #570 留言 7313150443、MyPMO PR #615（head `124292a46fe2ae3d35eb608d80a79da709e0f582`）、`RULINGS-652.md`。PM 決定行為與驗收；本文件定介面與測試層次。

## 1. 判斷點、範圍與部署

一個實作 PR：`src/pmo/teammsg.py`、`tick.py`、`due.py`、`teamstate.py`、`dispatch.py`、`open.py`、`cli.py`（`--no-ack` 與輸出）、新建不依賴 I/O 的 `src/pmo/ticketkey.py`、`skills/pmo/SKILL.md` 與測試。`dispatch` 寫共享 state，納入同單重派及 `pmo send --no-ack`；`open.py` 兩段 `OPEN_INPUT` 依 state 選提示。skill 指令總覽的 `pmo send` 加 `--no-ack`，派工流程第 4 步同步首次 poke、活動抑制升級及 no-ack 不 poke；wake-hint 說明同步 no-ack。本 repo 不偵測正文的 no-ack 字樣；MyPMO #615 的 `--no-ack` 或正文五種明示字樣均可觸發，兩邊入口不同。MyPMO 的 dispatch 與提示由 PMO 隊員維護。

部署順序：MyPMO 後續 PR（PMO 隊員 m1-86；清活動兩欄）先合併部署 → 本 repo 讀端後上；本 repo PR 不得在該後續 PR 合併部署之前合併（#615 已於 2026-12-01 14:03 UTC 以不含 pop 的 head 合併）。兩者獨立上線，PMO 確認實際時程及寫入者。舊本 repo 派工者同單仍清 ack、換單可能保留活動及 false；舊 MyPMO 寫入者可能遺留活動或 false，丟棄未知欄位的寫入者可能丟失活動或 no-ack。新讀端以 ticket 綁定避免不同 key 的舊活動生效，但不能恢復已丟資料，也不能辨識舊寫入者遺留的 false。#615 已合併的版本沒有清活動欄位；該後續 PR 必須依 C-6 補清，避免同單關單後重派的舊活動抑制新一輪升級。ticket 綁定處理不同 key 的跨單殘留；同名不同 owner 的撞 key 是 C-4／C-6 的取捨。MyPMO 自己的 `_watchdog` 不讀活動欄位，若啟用該看門狗，活動行為與本 repo 不同；需由 PMO 另行安排同步，不能假設兩者相同。

#407 放寬正式 ack；#652 另記活動，不把 `收到 #1945` 變成正式 ack。

## 2. 模組、依賴與唯一完整讀寫表

共享 state 是每 team 的 JSON；欄位變更由 `teamstate` 驗型別，讀改寫使用 team lock。以下是本設計的完整讀寫責任。

| 欄位／介面 | 寫入者 | 讀取者與責任 |
|---|---|---|
| `ticket`, `dispatched_at`, `received_at` | 兩側派工者；`received_at` 是後端時間，`dispatched_at` 是 since 時間 | `teammsg` 判活動下界；`due` 算起點；`tick` 派動作 |
| `ack_at` | `teammsg` 正式收到；兩側派工者依 C-6 重設或沿用 | `due` 結束看門狗 |
| `pm_active_at`, `pm_active_ticket` | `teammsg` 在鎖內成對寫訊息時間與當前 state ticket；本 repo 派工者依 C-6 重設或沿用；MyPMO 寫入者（含後續 PR m1-86）須依 C-6 重設或沿用 | `due` 只在同單且時間有效時採用；`teamstate` 驗型別 |
| `ack_required` | 兩側派工者每次決定：要求 ack 則 pop，不要求則寫 false | `due` 的 false 停止看門狗；`open` 決定提示；`teamstate` 驗型別 |
| `ack_poke_at`, `ack_escalated_at` | `tick` claim；兩側派工者依 C-6 重設或沿用 | `due`、`tick` 判階段 |
| `watchdog_deadline(st, now) -> datetime 或 None` | `due` 提供純計算 | `tick._watchdog_for`、`due.earliest_due`（tick 與 wake show） |
| `process_team_messages(ctx, messages, seen, *, lock_timeout, lock_skipped) -> list[str]` | `teammsg` | tick／inbox 呼叫；鎖內重讀並更新 state |

依賴方向：`teammsg → teamstate/timeutil`，`tick → teammsg/teamstate/due`，`wake → due`，`dispatch`／`open → teamstate`；同單比較放在不依賴 I/O 的 `ticketkey.py`，供 `due` 與 `dispatch` 使用，不形成環。`teamstate` 不判訊息語意，`due` 不做 I/O，`tick` 管動作。

## 3. 可驗收契約

- C-1：開啟且有 ticket 的 team，訊息 `from` 精確等於 `team.pm`、`channel` 精確等於 `team.channel`，訊息 `received_at` 可解析且嚴格晚於當前派工 `received_at`，在 team lock 內重讀確認後成對寫 `pm_active_at` 為訊息時間及 `pm_active_ticket` 為當前 state ticket；同單多則取最晚時間。沒有內文限制；不用處理時間代替訊息時間。缺失或無法解析派工時間不記活動。已記活動同單重派沿用，不重新比較下界；首派發言若在重派之後才讀到，且不晚於新的 `received_at`，會被拒絕，可能仍誤報（J-652-2 的取捨）。
- C-2：秘書已認領的 dispatch、PMO 自己送的、已 seen、其他寄件者／頻道、派工前或同時刻、缺失／無效時間、closed／無 ticket 的訊息不寫活動；保留既有 `[msg]`／去重流程。
- C-3：正式 ack 仍由既有 `is_ticket_ack` 判斷，寫 `ack_at` 並印 `[ack]`；活動不取代 ack，已有活動不可跳過 ack 比對，兩者頻道／時間門檻各自獨立。
- C-4：`ack_required` 缺席、null 或 true 時，未 ack、未 poke 的 deadline 為 `received_at`（否則 `dispatched_at`）加 10 分鐘，即使有有效活動仍排首次 poke；已 poke 且活動時間可解析、`same_ticket(pm_active_ticket, ticket)` 為真時 deadline 為 None，否則為 poke 時間加 10 分鐘。已有 ack、已升級、closed 或無有效起點依既有規則；`ack_required` 恰為 false 在任何階段回 None。讀端同名不同 owner 的 ticket 可能撞 key，舊活動可能被視為新單活動並抑制升級（同 C-6 的取捨）。保留首次 poke 是已裁政策：即使 PM 已發言，首次提醒仍要發；不是說無活動的控制組會受此選擇影響。
- C-5：`tick` claim 前在同一 team lock 內重讀並重算 deadline、ticket 與階段；條件已變或 ticket 已換則不 claim、不動作。外部 poke 在鎖外，claim 後的新訊息與送出動作之間仍有競態；測試兩側交錯，不承諾撤銷已 claim 的動作。
- C-6：本 repo 派工者鎖內採 #615 的 `same_ticket(old, new) and not state.get("closed", True)` 判同一輪；同一輪保留 `ack_at`、`ack_poke_at`、`ack_escalated_at`、`pm_active_at`、`pm_active_ticket`，否則清除這五欄。每次派工要求 ack 則 pop `ack_required`，`--no-ack` 才寫 false。MyPMO 寫入者必須在同一輪保留這五欄，否則清除這五欄；已合併的 #615 尚缺活動兩欄的清除，由 MyPMO 後續 PR（m1-86）補上，部署前須完成。`same_ticket` 精確照 #615：任一參數為假則 false；否則先 `str(value or "").strip()`，以最後的 `#` 分割，有 `#` 則只取其前最後一個 `/` 後部分加上原數字部分，無 `#` 則用整個字串，最後小寫比較；不將數字轉整數。同名不同 owner 會撞 key，是已知取捨。`closed` 缺席預設 true，null 為假值，依 #615 原有真值語意。
- C-7：部署與舊寫入者後果依 §1；跨 repo 寫入錯型別時依 C-8 拒絕，`pmo tick` 預檢 exit 2、整輪停止，由執行 tick 者看到 `[要本人處理] SchemaError`，需由負責人修正 state 檔。`send` 可能已送信但記錄失敗，應先核對狀態，不能盲目重送；`close` 可能已關但未記 closed。
- C-8：`teamstate` 接受 `pm_active_at`、`pm_active_ticket` 缺席／null／字串，`ack_required` 缺席／null／布林；其他型別拒絕 schema 錯誤，不把壞值靜默當 false。缺任一活動欄、時間不可解析或 ticket 不符均不算活動；未知欄位照既有保存。壞型別後果與處置依 C-7。
- C-9：`pmo send --no-ack` 寫 false；一般派工 pop。`open.py` 第一則輸入依 state 選擇：恰為 false 時用以下 no-ack 版，否則沿用現行 ack 版逐字。no-ack 提示句逐字對齊 #615 `build_first_input`；其餘沿用本 repo 既有佈局及占位符（J-652-11 修正 J-652-9）。非互動版各行以換行相接，互動版是一行：

  非互動版：
  ```text
  你是 team PM（{pm}）。照你的 harness 工作。指示在 Angareion：用
  `angareion read --channel {channel} --since {since} --json` 讀，只處理工單號是 {ticket} 的那幾則，用訊息 id 去重。
  這是通知，讀到後不用回「收到 {ticket}」；有實質問題再回報。讀不到 channel（exit 1）或讀不到這張單的指示，就等 60 秒再試，最多 5 次，還是不行就回報 PMO 後停下來。
  做完或有問題，用 `aicomm send --channel {channel} --to {pmo} --body -` 回報（{report_hint}）。
  ```

  互動版：
  ```text
  你是 team PM（{pm}）。照你的 harness 工作。指示在 Angareion：用 `angareion read --channel {channel} --since {since} --json` 讀，只處理工單號是 {ticket} 的那幾則，用訊息 id 去重。這是通知，讀到後不用回「收到 {ticket}」；有實質問題再回報。讀不到 channel（exit 1）或讀不到這張單的指示，就等 60 秒再試，最多 5 次，還是不行就回報 PMO 後停下來。做完或有問題，用 `aicomm send --channel {channel} --to {pmo} --body -` 回報（{report_hint}）。
  ```

  no-ack 不印 `[wake-hint]`，改用不含看門狗的說明；no-ack 抑制看門狗 poke 與升級，活動只抑制升級。既有 `_poke` 送不到會立即印 `[要本人處理]`；成功假 poke 或 worker handoff 的重放不涵蓋此錯誤，另測之。

共用測試向量（保留／清除指 C-6 的同一輪判定；`缺席` 是不存在的 `closed` key）。以 #615 head 實際抽出 `same_ticket` 執行並套用其 `not fst.get("closed", True)`，10 筆均符合下表；#615 對應測試 `test_resend_same_ticket_keeps_the_watchdog_marks`、`test_resend_same_ticket_with_owner_prefix_keeps_the_marks`、`test_resend_new_ticket_clears_the_watchdog_marks`、`test_resend_same_ticket_after_close_starts_a_new_round`。本 repo 測試逐筆跑此表。

| old_ticket | old_closed | new_ticket | 結果 |
|---|---|---|---|
| `FATESAIKOU/MyLinuxPool#1945` | false | `MyLinuxPool#1945` | 保留 |
| `MyLinuxPool#1945` | false | `mylinuxpool#1945` | 保留 |
| `orgA/api#3` | false | `orgB/api#3` | 保留（撞 key） |
| `repo#3` | true | `repo#3` | 清除 |
| `repo#3` | null | `repo#3` | 保留 |
| `repo#3` | 缺席 | `repo#3` | 清除 |
| `repo#3` | false | `repo#4` | 清除 |
| 空字串 | false | `repo#3` | 清除 |
| `  OWNER/Repo#03  ` | false | `repo#3` | 清除 |
| `ABC` | false | `abc` | 保留 |

## 4. 測試策略

在 `tests/` 使用隔離 fixture、假訊息／假時鐘／假 sidecar，不接真服務。以 C-1～C-9 對照單元測試，tick 整合測試驅動訊息、deadline、claim 與輸出；實作者報告逐條列測試名。重放以 UTC 固定下表時間；MCC 的延遲 poke 由真實升級時刻回推，其他未知 poke 採合成到期時刻，並固定 fixture 的 tick 節奏。

| 案例 | 派工 received_at | 合格 PM 發言 | poke 時刻 | 預期 |
|---|---|---|---|---|
| 11-28 MAS #565 | 14:39:02 | 14:41:06 | 14:49:02（合成到期） | 一次 poke，不升級 |
| 11-28 MCQ #565 | 16:13:32 | 16:20:18 | 16:23:32（合成到期） | 一次 poke，不升級 |
| 11-28 MCC #292 | 16:42:24 | 17:07:52 | 約 17:42:34（回推） | 一次 poke，不升級 |
| 11-28 LGW #565 | 首派 13:44:07；同單重派 14:02:35 | 13:45:40 | 13:54:07（合成到期） | 一次 poke，同單沿用，不升級 |
| 11-28 w3 #297 | 13:57:14 | 無 | 無（no-ack） | 不 poke、不升級 |
| 12-01 w2 #1945 | 06:18:04 | 06:20:25，收到 #1945 設計小修 r3.10 | 06:28:04（合成到期） | 一次 poke，活動而非正式 ack，不升級 |
| 控制 MyAiEntry #604 | 11-28 16:42:17 | 無 | 約 17:42:34（回推） | 一次 poke，10 分鐘後升級一次 |

MCC 當時 tick 停擺，真實升級 17:52:34，poke 約從其前 10 分鐘回推；若 tick 準時，16:52:24 poke、17:02:24 升級，早於 17:07:52 首次發言；靜默超過 20 分鐘的升級符合規則。其餘五筆不受此相位影響。依上述時間重放六筆在成功 poke／worker handoff 下不印 `[要本人處理]`；LGW 先處理首派發言再重派，反序另測 C-1 的漏記。w3 用 state false，不能從正文推斷。

另測：向量表；同單與換單、closed、舊寫入者保留／丟失欄位及跨單殘留活動；活動欄缺一、壞時間、同時刻／派工前、非 PM／頻道、真正 ack；活動在 poke 前後、claim 前後換單或活動；no-ack 轉一般派工；逐字比對兩種 no-ack open 模板、不含要求句 `讀到後先回一則「收到` 且含「不用回」，兩種 ack 模板維持現行逐字；no-ack send 不印 `[wake-hint]` 並給不含看門狗的說明；MyPMO 後續 PR（m1-86）補清活動欄位後，同單關單重派的新一輪無活動時先 poke 再升級；壞型別 tick exit 2 且不靜默當 false、失敗 poke 仍報錯、poke 後活動使 wake show 無 next-due。檢查既有 `test_pmo_tick_due.py`、`test_pmo_teammsg.py`、`test_pmo_teamstate.py`、`test_pmo_dispatch.py`、`test_pmo_wake_show.py`、`test_pmo_tick.py`、`tests/unit/test_pmo_open.py`（兩種 no-ack 模板及原 ack 版逐字）、`tests/unit/test_pmo_skill_consistency.py`（`--no-ack` 與 parser 一致的變體）；不得改弱既有 poke、升級、併發、ack 與 schema 斷言，並加新欄位變體。

## 5. SOLID、替代方案與風險

S：訊息、狀態、純到期、動作分屬各模組；O：新增狀態不改正式 ack 匹配器；L：舊 state 缺欄位依 C-8 保守讀取；I：沿用小介面；D：due 不依賴 I/O，tick 依賴既有埠。C-1～C-9 與 §4 驗證；讀取相容不代表舊寫入者提供新行為。

捨棄把活動寫進 ack（污染正式收到）、活動一律關閉 deadline（已發言時會停首次 poke）、tick 掃正文猜 no-ack（不是本 repo 派工入口）、只靠寫入者清活動（舊寫入者可能遺留）。

PMO 待確認跨 repo 欄位契約與部署安排；PM 負責向 PMO 說明 MCC 驗收的時間相位。來源未提供所有正文與完整 state；重放是合成重建，poke 回推或合成，非實測。設計待非作者審查，作者不自審；尚未跑實作測試。
