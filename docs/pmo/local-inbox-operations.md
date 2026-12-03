# PMO 本機收信、游標切換與復原

PMO 身分只能由 `pmo tick` 或 `pmo inbox read` 讀取；不要以相同身分執行 `aicomm inbox`、直接 `angareion read`，也不要保留舊 cron。兩個 PMO 入口與 rebuild／復原指令使用同一把 round 鎖；其他讀者不受這把鎖保護。

直送 received_at 是 PMO 首次成功掃描觀察到的 UTC 時間，不是實際送達時間。規律且每輪成功時延遲可用 tick 間隔估計；停機、鎖逾時、延遲或時鐘跳變時不保證上界。晚掃到的舊活動或同 ticket ack 可能抑制看門狗；超過 10 分鐘才掃到時可能已先 poke／升級。

## 上線與切換

1. 完成審查並確認部署前提，停止所有同身份 tick、inbox、舊 cron 與其他遠端讀者。
2. 一致備份 Angareion 原游標、PMO state（包括 SQLite 佇列、帳本與 team state）及本機 spool。未讀正文不可依年齡清除；已讀 spool 正文可能在七日後清理，佇列及 HOME 遺失後不能保證重建完整。
3. 執行 `pmo inbox cursor-cutover`。它在 round 鎖下驗證快照，將原游標改名至受保護目錄、同步目錄並記錄完成；中斷時保持讀者停止，檢查 DB 初始化旗標、原游標與備份後重試或人工處理。
4. 用 `test ! -e "$ANGAREION_STATE_DIR/cursor-<identity-slug>.json"` 檢查原路徑不存在（以實際 state 路徑與 identity slug 替換；未設定變數時使用 Angareion 的預設 state 路徑）。再啟用 tick／inbox。移走舊游標不會阻止誤啟舊讀者，舊讀者可能從初始位置讀取。

## unknown 與衝突

結果不明的外部 ack 不自動重送。停止同身份讀者並備份 DB，依警告的來信 id、動作、channel 與時間，在 Angareion log 核對收件者、thread 與內容，再核對 ledger：確認送出用 `pmo inbox resolve <id> --action ack --sent <outgoing-id>`，確認未送用 `pmo inbox resolve <id> --action ack --not-sent`；無法確認則保留 unknown。指令僅驗證 outgoing id 的 ULID 格式，不在線驗證。

同 id 內容衝突時查兩份證據及已完成的副作用；確定可信版本後用 `pmo inbox resolve-conflict <id> --keep local|remote`。審計保留兩份證據，不重設已完成階段，也不自動補送。若本機正文已被清理，無法事後比較。

`pmo inbox rebuild` 合併可用的遠端 log、持久佇列與留存直送正文；不送 ack、不移動游標。已有直送項目的人工欄位保留，缺失的直送資料無法重建，警告不代表完整歷史。`--dry-run` 不寫任何檔案；尚無 round 鎖檔時依 J-661-7 直接唯讀，已有鎖檔時限時取得並驗 owner／mode，鎖檔不安全或逾時即停止。完成後用 `pmo inbox list` 核對。

## 回退

停止所有同身份讀者，先處理 unknown、衝突及佇列未完成項，確認 spool 沒有未讀或壞信。執行 `pmo inbox cursor-rollback`；它先阻止新讀者、移除 ready，將已提交快照原子還原並同步；快照記錄不存在時保留備份且不建立原游標。完成後才能啟用舊讀者。不要刪除未處理佇列；中斷時保持讀者停止，檢查佇列、原游標及備份，確認後重試或人工修復。回退後舊讀者自行管理遠端游標；已在途、先前看見 ready 的直送仍可能在移除後寫入 spool，這些信保留在 spool，舊遠端讀者不會自動讀取，須人工處理。重新切換前須先按部署程序處理舊讀者更新過的游標與已保留佇列。
