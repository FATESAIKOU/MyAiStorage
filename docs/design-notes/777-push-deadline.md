# #777：push 的單一期限與指定項目優先

狀態：設計提案，待審查。只讀程式碼，未連線或量測真 Drive；下文時間均為設計預算而非效能保證。

## 現況與目標

`cli._pull_or_push` 呼叫 `cache.push`；後者無限輪詢 `hold_upload_lock`，鎖內 `push_outbox`／`upload_batch` 處理整個 outbox（晚到項目可能再跑一批），鎖外再列一次確認指定項。更新批次先列、copy 前再列以縮短 L7 誤復活窗口，copy raws、copy session.md 後再列以 md5 確認。`Drive._run` 預設無 timeout；既有 `Deadline`、`Drive.deadline`、exit 11 與 marker 已用於其他命令。`upload_batch` 在確認列表完成前不逐筆清除：確認列表逾時時整批仍在 outbox；確認後逐筆清理時若中斷，已安全清除的可保留進度，其餘待重試，不是每 copy 一筆就確認。

目標是在呼叫端預設 300 秒外部終止前，有預算完成指定項或明確報期限；無法保證慢網路、漫長列表或本地系統呼叫卡死時一定成功或嚴格牆鐘退出。

## 本單必做：契約

1. 新增環境變數 `AGORA_PUSH_DEADLINE_SECONDS`，預設 240 秒；沿用 `deadline.from_env`（空值視同預設、有限正數且至多 86400，無效為 exit 1，任何復原／遠端操作前報錯）。本單不加旗標。只對 `push session` 讀取，其他命令不受無效值影響。解析成功後、命令復原之前建立一個 monotonic `Deadline`，傳入復原及 `cache.push`，再交給同一個 `Drive`；不在每步重設。包含前置復原、等鎖、列表、copy、確認及本機處理；本機循環與昂貴處理的迭代間檢查期限。無法搶占單次阻塞的本機檔案系統呼叫，清理亦可超過預算；預設 60 秒餘裕非硬保證。允許呼叫方設更長值，但外部 300 秒限制仍由呼叫方協調。
2. 到期傳播 `DeadlineExceeded`，不可被 `cache.push` 每項的 `except Exception`、中介 `StoreError` 或復原流程吞掉；頂層 exit 11，stderr 恰一行既有格式 `agora-deadline push [agora:<ULID>] budget_seconds=<整數> elapsed_seconds=<整數>`（多 ID 時可省 ID），另在人類訊息列階段、目前 outbox 數（含 `.done-`；無法讀取時寫 unknown）、經過秒數。階段固定為等鎖、列表、copy raw、copy session.md、確認列表，其他本機／復原階段明確標記；用明確作用域或例外欄位傳遞，不從 rclone 參數猜測。marker 不增加欄位，既有解析器只需允許 `push` op。不要印對話內容。
3. 等鎖採非阻塞輪詢，等待時間取 poll 間隔與剩餘預算較小值，到期不得再啟工作；保留原等待提示。成功取得鎖後才原子寫本行程 PID 與起始時間到獨立的診斷檔，關閉鎖前清理；保留 `upload.lock` 原有 `agora-uploader-owner/1` 單行協定，絕不覆寫；讀取者僅作 best-effort 快照，無資料、不可讀或競態時寫「持有者未知」，不依檔案內容判斷鎖是否持有，也不列出命令列或內容。背景等所有持鎖路徑沿用同一寫入協定；舊持有者及崩潰殘留可能無可靠資料，標註快照可能過期。測試既有 owner 讀取與此診斷檔並存；診斷檔崩潰殘留不能證明持有者。
4. `Drive._run` 已取 `min(單呼叫 timeout, remaining)`；每次呼叫前檢查，包括 folder/config lock 等，時間到不啟子行程。由總預算耗盡導致的 timeout 報 exit 11；較短的既有單呼叫 timeout 先到，仍按現行 `StoreError` 處理，不能誤報總期限。各階段後及成功回傳前重新檢查。明確稽核所有中途捕捉 `StoreError` 的路徑。
5. `_communicate` 現有獨立 session、持有 `Popen`、例外時 `_stop_group` TERM／限時 KILL／wait；沿用並測試。push 範圍安裝暫時 SIGTERM handler 將訊號轉成可展開的專用 `BaseException`，終止子行程並 wait、退出 upload lock 的 context 後恢復舊 handler，再按 SIGTERM 語意結束（shell 143）；KeyboardInterrupt 同樣清理並維持既有中斷語意。處理 signal 發生於 Popen 建立與保存 handle 之間的競態（例如遮蔽 SIGTERM 至取得 handle 再解除），不以名稱搜尋或 pkill，只對自己建立的 PID 對應的獨立 process group 發訊號，避免 PID 重用和殺到其他群組。無法保證 SIGKILL 或整個環境突然消失時的清理；外層不可把這當成已解決。
6. 發送以整批 raw 成功為 session.md 的前提（M4）；被中斷的 raw copy 可能留孤兒 raw，但不開始本輪 session.md。中斷 session.md copy 時 raw 已成功，可能遠端部分項目已更新，但未經確認的 outbox 不刪；確認列表的 md5、更新 folder ID、送出快照與本機新版本比對均維持 H1、L7 與租約檢查。重試沿現有救援與確認機制，不能以已啟動 copy 推定完成。
7. **本單納入 (a)**：`push_outbox`／`upload_batch` 新增可選 ULID 集合，預設 `None` 保留背景 uploader、remember 與其他呼叫者整批行為；僅 foreground push 傳入正規化有效指定 ID，晚到再跑也限同一集合。每批只掃、隔離、記錄及傳送選中項，回傳選中項仍待送集合；另以整體 `outbox_count` 報積壓，不把未選項算作本次失敗。原子快照、`.done-` 復原、刪除排隊、late-arrival、租約與 rescue 新 ID 的歸屬都需明定：僅由選中項救援出的新 ID 可納入同批，保留原有 rescue 結果及回報；其餘不得觸碰。無效 ID 保留逐項錯誤，不作任意路徑。指定項未在 outbox 時仍走既有 mirror／`--not-exist-upload` 語意；不可將其他 outbox 當作本次失敗或無聲清掉。

## 積壓與慢列表：選項及決策

(a) 指定項過濾：本單必做，避免無關大量 raw／失敗項耗盡預算並符合 R5 的指定 ID 契約；約改 2 個生產檔、2–4 個測試檔，風險中（rescue、晚到、結果記錄、共用呼叫者）。這改變 push 原本附帶排空其他 outbox 的副作用，背景仍全推，須更新測試和使用文件。

(b) 一次 push 只列一次：**不建議本單直接實施，也不能盲目合併**。更新的兩次前置列表分別支援初判／rescue 與緊貼 copy 的 L7、租約／base 檢查；copy 後列表才有新 md5 和 folder ID。copy 前快照不能當 copy 後確認，copy 後快照不能取代 copy 前防復活。若要共用，只可在相同 Drive、明確同一回合與相同 listing 語意下，將 copy 後的成功確認結果及 folder IDs 傳回 `cache.push` 使用，且確保鎖外並行更新、指定項晚到、失敗／None、rescue 與後續鏡像推送的檢查不被舊快照誤判；不滿足則重新讀取或 fail closed。更激進的單次全庫列表需定向查詢或修改安全契約，另行設計。量測證實列表耗時才納入本單追加工作，約 2–3 生產檔、3–5 測試檔，風險高。不得聲稱單次全列表已可維持現有安全性。

(c) 分段推進：若量測證實指定多 ID 批次無法完成，按小批次各自 raw→session→確認→安全清除，剩餘下次續推；確認前中斷的整個小批仍待處理。單筆未確認不可清除，並保留 L7、lease、結果記錄；約 1–2 生產檔、2–4 測試檔，風險中高，批次越小列表越多。

(d) 先指定再其餘：指定成功後繼續推其他項，可能再次耗盡期限而讓成功的指定項得到 exit 11，且違反本單縮小副作用的選擇；不推薦，背景處理積壓。約 1–2 生產檔、2–3 測試檔，風險中。

量測門檻：隔離環境的可控延遲 fake Drive 分別計數、記時各列表及 raw/session copy，重現兩筆積壓與 >100 秒列表，以注入時鐘模擬，不等待牆鐘；另由負責人依既有運維流程以真實環境聚合量測、不收對話。記錄列表次數、單次／總耗時、項目數、成功與否；若無關積壓造成超時，(a) 已處理；若單次全列表 >100 秒使必要的前置和確認列表加 copy 無法放進 240 秒，必須在本單排入安全的 (b) 變體或 (c)，先補方案與測試，不以調大 timeout 當解法。即使 (a)，極慢的必要列表或單筆 copy 仍可能超時；無法承諾每個指定項必然完成。

## 實作檔案與驗證

預計 `src/agora/deadline.py`（常數）、`cli.py`（解析、例外、訊號）、`cache.py`（預算、階段、選中項）、`store.py`（過濾、鎖持有資訊、子行程與階段）；必要時 `fingerprint.py` 公布新 env，保持 capabilities 一致。使用文件在 `README.md` 與 `docs/design.md`（實際已有 push／期限說明；`docs/agora.md` 不存在），加入預設、覆寫、退出碼、部分完成及不再順帶排空的行為。實作時依實際內容選擇更新，避免虛構介面。

測試放 repo 的 `tests/`、遵守隔離 fixture 與 fake rclone；新增模組第一行 `import _guard`。用可注入 monotonic clock 與可注入等待函式，fake Drive 每階段推進時間，避免 sleep 等牆鐘。紅測試至少包括：

- 預設與自訂期限、非法值及只影響 push；期限從復原前開始，復原與所有後續工作共用同一物件；marker 格式、exit 11、階段／總 outbox 數／已過秒、例外不被逐項吞掉。
- 假鎖到期、正好釋放、未知／可讀／過期持有資訊，無對話資料，剩餘時間限制每次等待；到期無後續 Drive 呼叫。
- 各列表、raw、session 與確認階段分別耗盡；單呼叫 timeout 先到與總期限先到分別斷言，fake clock 注入及無多餘呼叫。
- 受控假 rclone 子行程與其後代：timeout、SIGTERM、KeyboardInterrupt 時只終止自己群組並 wait，upload lock 可由第二行程立即取得；測啟動期間訊號競態及 SIGTERM handler 還原。用事件／管線同步，不用固定 sleep；SIGKILL 不承諾清理。
- raw 半途／session 半途／確認前後中斷，遠端排序、未確認及更新中的項仍在 outbox，確認成功才清，重試安全；包含 L7 刪除／folder ID 改變、lease、md5 失敗與並行新版本。
- 指定與非指定積壓、重複／無效 ID、晚到、rescue、`.done-`、結果記錄、背景與 remember 仍全推；超慢列表與大積壓的時鐘模型量測；驗證既有 mirror 和 `--not-exist-upload`。

執行對應單元／整合測試及相關既有回歸；子行程測試使用自己的 PID，不按名稱殺行程。設計階段不執行真 Drive 或讀真狀態。


## 補充（PM 12-13）：背景呼叫硬上限

C-8. 背景 uploader 的 rclone 可能在 I/O 等待時長時間持有 upload.lock；沒有命令總期限的呼叫也必須有每次呼叫上限，適用背景上傳、remember、sync 及所有其他 Drive 呼叫。`AGORA_RCLONE_CALL_TIMEOUT_SECONDS` 可覆寫，必須是有限正數；未設定或空值時列表及其他操作預設 300 秒，copy／copyto／move／moveto 預設 1800 秒。後者容許 70 MB 以約 40 KB/s 傳輸，實際慢網路仍可能需要調高。既有單次 timeout、此上限和命令總期限取最小值；總期限先耗盡才是 `DeadlineExceeded`，否則為 `StoreError`。到期終止自己啟動的 rclone 行程群組並 wait；失敗項保持 outbox，退出鎖後可重試。

C-9. push 等鎖到期時，獨立診斷快照記錄持鎖行程起始時間，供訊息顯示已存活秒數與「可能卡住」，並提示快照可能過期；不自動終止其他行程，也不以快照認定鎖仍被持有。

C-10. 測試需以受控假 rclone 重現背景呼叫無回應，確認逾時後子行程與後代終止並回收、鎖釋放、項目保留和下輪重試；移除硬上限應轉紅。此追加供架構師審閱。
