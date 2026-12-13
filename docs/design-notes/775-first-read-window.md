# #775 首讀窗口設計

基準：`be796aa5`。本文件是提案，尚待 PM 裁定；不使用 GitHub API，工單內容以指派簡報為準。此設計有意改變 #224「首次寄給自己的訊息從頭讀」及 `--channel`／`--mentioned` 從頭讀的承諾，也要更新相應文件與測試。

## 契約

- **C-1 起點**：對每個實際要讀的 target key，只有該 key 沒有已提交游標、且 read 沒有明示 `--since`，才使用首讀窗口。`ANGAREION_FIRST_READ_WINDOW_HOURS` 未設為 72；設為非負十進位整數小時，0 停用窗口、保留既有從頭讀；空字串、負數、小數、空白及超出可表示時間的值均為設定錯誤，沿用既有設定錯誤 exit 2，開始網路讀取與寫狀態前給錯誤。只在需要窗口的 read／wait 解析，其他命令及已有游標／`--since` 不受非法值影響。每次操作以注入的本機 UTC wall clock 計算一次 `now - hours`，截到整秒，輸出 RFC 3339 UTC `Z`；不是 monotonic clock。這是對 D4「進度採後端時間」的明示例外：本機時鐘的誤差直接影響首讀窗口，並非由後端保證；實際游標仍以後端時間與位置推進。
- **C-2 範圍**：窗口只限制 GitHub 列表的 `since`，並對 `created_at >= 起點` 再做包含邊界的過濾，包括用來推進游標的 entries。GitHub `since` 比 `updated_at`，舊留言編輯後可能進列表，但建立時間早於起點時既不交付也不推進游標。窗口內留言依既有 scope、去重與排序處理。此規則適用預設收件、`--channel`、`--mentioned` 的無游標 key；同一操作中其他有游標 key 保持原行為。明示 `--since`、窗口 0 保持原邏輯，不存首讀起點、不印提示。
- **C-3 #224**：新身分的預設收件仍只收後端第一個成功列表回應 `Date` 起的廣播；寄給自己只從窗口起讀。窗口不是廣播起點，兩條下限各自生效；缺少／無法解析 Date 保持既有 #224 的處理。`--channel`、`--mentioned` 不套廣播限制。新增頻道無 key 也套窗口，但不能把已有其他 `to:` key 的身分重新視為 #224 新身分。
- **C-4 頁**：先以真正的原始游標呼叫 `pages_to_read`，不可用合成時間游標改變其新游標的退役頁選擇；其選中的每一頁皆以同一起點限制查詢。沒有被 `pages_to_read` 選中的更早頁仍需 `log` 查歷史；窗口不擴大既有舊頁涵蓋。不可把時間起點冒充 `Cursor(at=...)` 傳給既有 `read`，因為它被當作 `--since` 而不提交，且會改變選頁。
- **C-5 成功與空頁**：起點是列表下限，並非已交付位置。正常完成後 stdout 完整 flush 才以 `commit_checked` 比對原始起點提交實際讀取結果；空結果也要記住已完成首讀及窗口下限，後續查詢不再從頭翻。對沒有實際位置的頁，保留該頁原窗口下限作查詢下限，直到有真正的後端位置可按 D4 接續；不能只存 `Cursor()` 然後遺失起點。若新頁沒有頁游標，沿用該 key 的首讀下限，既有游標的頁選擇及游標行為不變。首讀下限用獨立欄位，不改位置、`seen` 或 #224 身分判斷。
- **C-6 持久重試**：首次首讀在列表前，於 identity lock 下重新讀狀態，將每個仍無已提交游標的 key 的起點寫入與游標同一個原子狀態檔的獨立 pending metadata；已存在則沿用原起點，絕不隨重試向前滑。pending 不是已讀游標，不得令 `has_to_me_cursor` 為真。首讀使用 pending 的起點；成功 flush 後在同一鎖／同一次原子替換內對比起始游標與 pending，僅 accepted key 提交游標及其空頁下限並清 pending。鎖競爭、比較失敗或寫入失敗不得清 pending、不得確認驗證器；失敗時可重播，不能漏交。並行首次讀取共用先寫入的起點；另一行程已提交時重載並按已提交游標處理。pending 的建立與讀取錯誤應中止讀取，沿用既有錯誤碼，不得悄悄另算較晚窗口。舊版游標檔可讀，其他寫入路徑須保留新 metadata；狀態損毀不可當成新身分默默重新起算。明示 `--since` 不讀寫 pending；窗口 0 不建立 pending，但若已存在未完成 pending，無論環境值如何，繼續該次起點直到成功，避免設定變更造成漏信。
- **C-7 失敗**：首讀任一選中頁的網路錯誤、4xx（含現行可跳過的退役頁）、解析／分頁失敗，整批不輸出、不提交任何 key；保留 pending 供重試。中斷、stdout 寫入或 flush 失敗同樣不提交，已寫到管線的前綴可能重播；提交成功後再中斷可視為已交付。首讀期間禁止沿用 C-22 的跳過舊頁後前進，否則會跨過未交付訊息。已有游標 key 的 C-22 舊頁跳過、警告及其他行為完全不變；混合批次只要首讀 key 失敗就全批不提交。
- **C-8 wait**：無已提交游標時用同一窗口過濾 check；一次 wait 的起點固定，不隨 poll 前進；優先採用已存在的 pending 起點，否則取本次本機時刻減窗口，但 wait 不建立 pending、也不移動游標。每次 wait 行程真正首次對至少一 key 發窗口列表請求前，只印一次下述提示；timeout=0 亦然；不論 poll 次數不重印。wait 不承諾將其暫時起點保留給後續獨立 read，後續 read 首讀起點可能較晚；需要嚴格交付時應立即 read 或指定歷史查詢。未套窗口、0 或已有游標不印。現有 wait exit code、stdout 與超時訊息不變。
- **C-9 快取**：窗口首讀的 read 不讀、不產生或確認任何該頁 read validator（包括 C-R14 種子），即使短頁、空頁、交付後亦然；禁止窗口 URL 被以已提交 cursor 重新使用。wait 窗口的 ETag／`scan_since` 與原 `|unread`、既有游標的 key 隔離，key 必須包含固定起點及 scope／頁；只能在同一次 wait 使用，結束丟棄，不落地。`scan_since` 只能優化 check、不推游標、不供 read 使用；不可讓它把查詢帶過窗口內尚未判定的訊息，遇到找到符合項或不完整掃描不可前推。非窗口讀者保留原 C-R14、ETag 及 scan 行為。
- **C-10 提示**：read 第一次真正發出窗口查詢前，stderr 一行 `First read window starts at <UTC>; older messages: angareion log --since <UTC>`，兩個時間相同。一次多 key 的 pending 起點若不同，印最早的起點，且查詢各用各自起點；此命令供補查，`log` 的 scope 可由使用者加旗標，並非保證列出未選舊頁以外的所有資料。失敗後重試有套窗口也再印一次；不存在待查 key 時不印。stdout JSON／文字格式、成功與 timeout exit code 不變；已有錯誤類別沿用，沒有新 exit code。

## 讀碼結論與實作邊界

`client.Angareion.read` 收集所有 channel 的結果後才回 `ReadBatch`，`cli.cmd_read` 印完並 flush 才呼叫 `batch.commit()`；任何 backend 例外、行程中斷或 flush 失敗都不提交。`CursorStore.commit_checked` 用非阻塞 identity lock 及起始游標比較，未取得鎖或比較失敗會不寫，故下一次會重翻；現有重翻安全但昂貴，單純每次重新算 72h 更會使未交付訊息滑出窗口。C-6 是本單的必要修法：固定的是查詢起點，不是把未交付的訊息標已讀；它不試圖保存部分頁結果，失敗仍重抓窗口。真正的斷點續傳需要保存未交付內容及一致性協定，範圍較大，若要避免重抓窗口另開單。

`github.read` 現在先收每頁 entries，再做 scope 過濾；需在 entries 之前執行窗口的建立時間檢查。`pages_to_read` 的空游標選頁與 `page_base` 要維持。C-6 的 metadata 應與游標同檔、同鎖、同次原子寫入，禁止兩檔各自提交造成 crash 窗口；狀態存取 API 必須區分不存在 key、已提交空游標及 pending。廣播 Date 維持每次成功首讀的現行規則：失敗後重試以重試的後端 Date 判斷，這是 #224 既有語意；若要失敗期間的廣播也必達，需另行持久化後端 floor，交 PM 決定。

預期產品程式約 5 檔：`src/angareion/config.py`（env 解析）、`client.py`（逐 key 分派、固定時間、read／wait）、`backend.py`（明確的窗口參數及 backend 協定、頁下限；Fake 同步語意）、`github.py`（列表、created_at、錯誤及 cache 隔離）、`state.py`（同檔 pending／下限與 CAS）。`cli.py` 還需輸出提示與注入設定，故實際為 6 檔；另更新現有使用者文件及對應測試，不能為了符合檔數省略 CLI。庫呼叫只回傳提示 metadata，不直接寫 stderr；CLI 負責印。公開介面新增上述 env，不加旗標或 exit code；backend／state 是內部介面變動。

## 驗證清單

使用 repo 的隔離 fixture、假 backend／假 transport，禁止真帳號或 Drive：

1. 固定本機時鐘，測預設 72、指定小時、0、非法值與溢位；無 key、已提交空游標、既有游標、明示 `--since` 及混合 key；比對 URL、包含邊界、舊信更新但 `created_at` 過舊的排除與游標不前進。`--channel`、`--mentioned`、預設收件各測，#224 用後端 Date 與本機時鐘故意不同，覆蓋新舊廣播和寄給自己。
2. 有退役頁的 `pages_to_read` 選頁不因窗口改變；所有選中頁查同一起點，空頁提交後及重啟不整頁重翻。注入現頁／舊頁 4xx、第二個 API 分頁失敗、網路錯誤、輸出 flush 失敗、進程中斷、鎖競爭與 CAS 競爭：重試跨過窗口邊界時原窗口內尚未交付的信仍可讀，且不錯誤確認 validator；既有游標舊頁失敗仍保留 C-22。測 pending 原子寫失敗、損毀、兩行程及設定變更。
3. read 窗口回應有 ETag 也不產生 C-R14 種子；第二次正常 read 的請求與安全條件一致。wait 多輪固定窗口，無游標持久化；隔離 cache／scan、頁、scope 和不同起點，測新留言及 delayed replica，驗證窗口頁不污染既有記錄。`--since`／0／已有游標時零提示；套用時恰一行、正確起點，wait 多 poll 只一行，stdout 與 exit 不變。
4. `src/pmo/adapters.py:_run` 只在非零 returncode 把 stderr 當錯誤，成功時只回 stdout；以成功 JSON 加此 stderr 行測 adapter 與 `src/pmo/tick.py` 的 inbox round 不產生失敗／`[warn]`，訊息仍入帳。`src/aicomm/inbox.py` 的 remote-only 會 relay stderr，合併路徑成功時也轉出 stderr 並解析 stdout；測兩種路徑及 `--wait` 成功時提示可轉出、JSON 可解析且不誤判錯誤，wait 與後續 read 各自可能各一行。更新 #224 文件、help 與既有從頭讀測試。

## 待 PM 決定

1. **核准變更 #224 與首讀歷史保證**：建議核准 72h 預設、0 還原、`log` 補查；接受本機時鐘偏差及被編輯舊信不交付。
2. **失敗期間廣播**：建議維持現行重試時後端 Date，避免擴張本單；如要讓首次嘗試至成功之間的廣播必達，另核持久化後端 floor。窗口內寄給自己的未交付訊息則由 C-6 保護。
3. **wait 與下一次 read 的窗口可能不同**：建議接受 C-8 的非持久 wait；若要求 wait 發現的每封信必由後續 read 找到，需另定跨行程起點生命週期。
