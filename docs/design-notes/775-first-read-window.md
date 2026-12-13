# #775 首讀窗口設計（第 2 輪）

基準 `be796aa5`，同 branch 接續第 1 輪。PM 已核准 72h、0 還原、log 補查，接受本機時鐘偏差與編輯過的窗口外舊信不交付；決定維持 #224 失敗後重試的廣播 Date 語意，接受 wait 與後續 read 窗口不同。本輪依 PM 要求縮為 d：不新增持久 pending 或首讀下限欄位，不改游標檔格式。

## 可轉紅測試的契約

- **C-1 起點**：對每個實際要讀的 target key，只有該 key **沒有已提交項目**、且 read 未明示 `--since` 時才套首讀窗口。`ANGAREION_FIRST_READ_WINDOW_HOURS` 未設為 72；設為非負十進位整數小時，0 停用窗口、保留既有從頭讀。空字串、負數、小數、空白、超出可表示時間均為設定錯誤，沿用 exit 2；在首個列表及任何游標提交前報錯。只在至少一 key 需要窗口時解析；其他命令、全有游標的讀取及 `--since` 不受非法值影響。每次 read／wait 以注入的本機 UTC wall clock 計算一次 `now - hours`，截到整秒，RFC 3339 UTC `Z`；wait 全程固定。這是對 D4「進度採後端時間」的例外：時鐘誤差影響首讀下限，實際進度仍以後端時間與位置推進。
- **C-2 範圍**：預設收件、`--channel`、`--mentioned` 的無項目 key 均以窗口下限查列表；同一批次已有項目的 key 行為不變。GitHub `since` 比的是 `updated_at`；再以 `created_at >= 起點`（含邊界）過濾交付和推進游標的 entries，因此被編輯的窗口外舊信不交付也不推進。窗口內依既有 scope、排序及去重處理。`--since`、窗口 0 不套本規則或印窗口提示，原語意不變。
- **C-3 #224**：新身分仍以「沒有任何 `to:` 游標項目」判斷，而非單一頻道是否有 key。新身分預設收件的普通廣播仍須達到各 channel 的第一個成功列表回應後端 `Date`；寄給自己的信限於窗口。窗口不是廣播 Date；缺失或無法解析 Date 沿用現行處理。新增頻道沒有 key 時可套窗口，但不能把已有其他 `to:` key 的身分當新身分。`--channel`、`--mentioned` 不套 #224 廣播限制。
- **C-4 選頁**：先用真正原始游標呼叫 `pages_to_read`，其選中的每一頁使用同一窗口下限；不改新游標的退役頁選擇，不擴大歷史頁涵蓋。不能把窗口冒充 `Cursor(at=...)` 傳入既有 read：那會改變選頁且被視為 `--since` 而不提交。未選的歷史頁由 `log` 查。
- **C-5 成功與空頁**：正常完成後 stdout 全部寫入並 flush，再用既有 `commit_checked` 提交；不改空頁或空結果的游標存檔。現行 `cursor_after_read` 為每個選中頁保存 `Cursor()`，而 `client.read` 對每個 key 提交結果，`commit_checked` 將空項目也寫入：空結果仍是「已有項目」，下一次不再套首讀窗口。空頁沒有位置或時間，下次依既有 `page_base`／`cursor_since` 可能從頭掃描，甚至交付窗口外舊訊息；不新增欄位抑制，這是保留現行空游標語意及已知成本。首讀判定必須區分不存在項目與已保存的空 `Cursor()`，不能僅用 `cursor(key) == Cursor()`；讀取同一狀態快照的現有 `CursorStore._load()` 成員資格即可，無須修改 `state.py` 或格式；CAS 原樣保留。
- **C-6 重試限制**：不保存起點，也不記部分結果。失敗後再執行首讀會重翻，窗口按重試當時的本機時鐘重新計算；延遲重試時原先窗口最舊端、尚未交付的信可能滑出。stderr 提示列出起點，需保留首次提示並用 `angareion log --since <首次起點>` 補查。這是明確接受的限制，不宣稱跨次首讀保證不漏。斷點續傳與持久下限如有需要另開單。
- **C-7 失敗**：首讀任一選中頁的網路錯誤、可判定的列表／分頁錯誤或 4xx（包含現行可跳過的退役頁）使整批在輸出前失敗，不提交任何 key；首讀 key 不可走 C-22 跳舊頁後前進，包含窗口 0 的首讀。中斷、stdout 寫入或 flush 失敗不提交；已寫入的輸出前綴可能重播，輸出中途失敗不承諾完全沒有輸出。現行逐筆解析對無法解析的留言如何略過維持不變，不另訂全批解析失敗。已有游標 key 的 C-22 舊頁跳過、警告及其他行為不變；混合批次若首讀 key 失敗，整批不提交。commit lock 競爭或 CAS 不接受時沿用現行：未接受 key 不推進且可能重播。
- **C-8 wait**：無項目 key 用該次固定窗口 check，wait 不存游標或窗口。每個 wait 行程真的首次發窗口列表查詢前印一次 C-10 提示，timeout=0 亦同；poll 不重印。後續獨立 read 可用較晚窗口，wait 發現的信不保證仍在後續 read 窗口內；可用 `log --since` 補查。未套窗口不印，stdout、exit code 及 timeout 訊息不變。
- **C-9 快取**：窗口 read 不讀、不產生或確認該頁 read validator（含 C-R14），即使空頁或短頁也不例外。窗口 wait 的 ETag 與 `scan_since` 僅供同一次 wait 的記憶體使用，key 區分窗口起點、scope 和頁；不讀寫持久 wait cache，也不污染既有 `|unread` 或已讀 key。`scan_since` 只優化 check、不推游標、不供 read 使用；不能跨過尚未完整判定的結果，找到符合項或掃描未完成不得前推。非窗口讀取保留既有 C-R14／wait cache 行為。
- **C-10 提示**：read／wait 在第一次真正發窗口列表查詢前，stderr 恰一行 `First read window starts at <UTC>; older messages: angareion log --since <UTC>`，兩個時間相同；多 key 共用同一起點。失敗重試重新印；無需窗口、0、`--since` 或沒有待查 key 時不印。`log` 可另加 scope 旗標。stdout 的文字與 JSON 格式、成功及 timeout exit code 不變，無新旗標或新 exit code；CLI 在請求前透過 callback 接收 library 提示，避免讀取失敗時漏印，library 自身不寫 stderr。

## 讀碼與實作

`Angareion.read` 等所有 channel 結果後才回 `ReadBatch`；`cmd_read` 寫出並 flush 才 `batch.commit()`；網路失敗或中斷前沒有已交付批次可安全提交。`commit_checked` 非阻塞鎖與 CAS 不成功時不寫，下一次重翻。舊頁 `PageUnavailableError` 在 `github.read` 目前會被警告後略過，因此 C-7 須在 backend 得知該 key 是首讀時傳播該錯誤。這是首讀安全所需的最小變更，不改已讀 key。已輸出並成功提交後的終止屬已交付。

空頁確認：`pages_after_read` 對選中空頁建立空游標；`cursor_after_read` 保存 pages map；`client.read` 將每個 key 交給 `_commit`；`commit_checked` 即使新值是空游標仍寫入 accepted 項目。`has_to_me_cursor` 依 key 存在判斷，故空項目也能完成 #224 身分標記。要判斷一般 key 是否存在需查同一 snapshot 的 key 集合；不能靠 `cursor()`，因它把不存在和空游標都回 `Cursor()`。空頁後續掃描與舊訊息效果依 C-5 接受，不加狀態格式或修法。

預期 5 個產品程式：`src/angareion/config.py`（env 解析）、`client.py`（key 存在判斷、單次時鐘及傳遞窗口與首讀標記）、`backend.py`（窗口／首讀參數的內部協定與 Fake 對應）、`github.py`（查詢、created_at、首讀舊頁錯誤與快取隔離）、`cli.py`（提示 callback 及設定）。另更新使用者文件、help 和測試。需讓實際 Fake backend 實作相同語意，若它位於其他檔則一併改該檔。公開介面僅新增 env；不改 `state.py` 的游標格式，不新增 CLI 旗標或 exit code。

## 測試清單與改壞驗證

全部使用 repo 內隔離 fixture、假 backend／假 transport，禁碰真帳號或 Drive。每列的改壞均須令對應斷言失敗：

1. 固定 wall clock 驗證預設 72、自訂、0、非法／溢位、只在需要時解析；比對 request URL 和提示。改壞：把 72 改 24、0 當 72、錯誤輸入靜默回預設或已有 key 也套窗口。
2. 驗證預設收件、channel、mentioned、混合 key 與 `--since`；窗口內、恰在邊界、窗口外但 updated_at 新的留言，分別檢查輸出和游標。改壞：拿掉 created_at 過濾、改成嚴格大於、或把過濾前 entries 用來推進。
3. #224 用相差明顯的本機時間與後端 Date，測窗口內自寄、Date 前後廣播、已有其他 `to:` key 的新頻道、空 cursor 已提交項目。改壞：用本機時間當廣播 floor、用單頻道項目判定新身分、把空游標視為不存在。
4. 跨 rollover 測 `pages_to_read` 先以原始游標選頁，選中頁各帶窗口；首讀空結果後重新載入，斷言 key 和頁空項目已存、下一次不套窗口且可重掃。改壞：先合成時間游標選頁、空結果不提交或下一次仍套窗口。
5. 假 transport 對首讀選中現頁／退役頁回 4xx、網路錯誤、第二個 API 頁失敗；混合批次斷言無 stdout／任一 key 提交，及已讀 key 仍按 C-22 警告跳頁。注入 stdout flush 失敗、提前中斷、commit 鎖／CAS 競爭，檢查未交付項未前進與可能重播。改壞：首讀退役頁仍跳過、提早 commit 或部分 channel 提交。
6. 模擬窗口邊界的信在首次失敗時存在，延遲至下一次才重試：斷言起點更新、該信可滑出，且兩次提示可作 `log --since` 補查；不測持久 pending。改壞：失敗時移動游標或提示不帶本次起點。
7. 首讀窗口有 ETag 也不讀／寫 C-R14；下一次正常 read 不因窗口 URL 誤得 304。wait 多 poll 固定下限、一次提示、無游標提交；用不同頁／scope／起點及新信、掃描中斷檢查記憶體隔離及重啟無持久紀錄。改壞：種窗口 validator、共用持久 ETag、poll 重算起點或未完整掃描先推 scan_since。
8. JSON／文字輸出與 exit 保持既有格式；有窗口恰一條固定提示、其他情況沒有窗口提示；wait timeout 與錯誤仍保留原訊息。改壞：提示寫 stdout、重複印或不印。`src/pmo/adapters.py:_run` 成功只取 stdout、非零才把 stderr 當錯誤；測成功 JSON 加提示經 `src/pmo/tick.py` inbox round 仍入帳、不產生 `[warn]`。`src/aicomm/inbox.py` remote-only relay stderr，合併路徑成功時轉出 stderr 並解析 stdout；測兩種及 `--wait`，不得誤判錯誤，wait 和後續 read 可各印一次。改壞：將任意 stderr 視為失敗或輸出污染 JSON。更新 #224 help／文件及原從頭讀測試。
