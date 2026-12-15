# #775 首讀窗口設計（第 3 輪）

基準 `be796aa5`，同 branch 接續第 1 輪。採用 72h、0 還原、log 補查，接受本機時鐘偏差與編輯過的窗口外舊信不交付；決定維持 #224 失敗後重試的廣播 Date 語意，接受 wait 與後續 read 窗口不同。範圍縮為 d：不新增持久 pending 或首讀下限欄位，不改游標檔格式；第 3 輪以既有時間游標補上空頁的窗口下限。

## 可轉紅測試的契約

- **C-1 起點**：對每個實際要讀的 target key，只有該 key **沒有已提交項目**、且 read 未明示 `--since` 時才套首讀窗口。`ANGAREION_FIRST_READ_WINDOW_HOURS` 未設為 72；設為非負十進位整數小時，0 停用窗口、保留既有從頭讀。空字串、負數、小數、空白、超出可表示時間均為設定錯誤，沿用 exit 2；在首個列表及任何游標提交前報錯。只在至少一 key 需要窗口時解析；其他命令、全有游標的讀取及 `--since` 不受非法值影響。每次 read／wait 以注入的本機 UTC wall clock 計算一次 `now - hours`，截到整秒，RFC 3339 UTC `Z`；wait 全程固定。這是對 D4「進度採後端時間」的例外：時鐘誤差影響首讀下限，實際進度仍以後端時間與位置推進。
- **C-2 範圍**：預設收件、`--channel`、`--mentioned` 的無項目 key 均以窗口下限查列表；同一批次已有項目的 key 行為不變。GitHub `since` 比的是 `updated_at`；再以 `created_at >= 起點`（含邊界）過濾交付和推進游標的 entries，因此被編輯的窗口外舊信不交付也不推進。窗口內依既有 scope、排序及去重處理。`--since`、窗口 0 不套本規則或印窗口提示，原語意不變。
- **C-3 #224**：新身分仍以「沒有任何 `to:` 游標項目」判斷，而非單一頻道是否有 key。新身分預設收件的普通廣播仍須達到各 channel 的第一個成功列表回應後端 `Date`；寄給自己的信限於窗口。窗口不是廣播 Date；缺失或無法解析 Date 沿用現行處理。新增頻道沒有 key 時可套窗口，但不能把已有其他 `to:` key 的身分當新身分。`--channel`、`--mentioned` 不套 #224 廣播限制。
- **C-4 選頁**：先用真正原始游標呼叫 `pages_to_read`，其選中的每一頁使用同一窗口下限；不改新游標的退役頁選擇，不擴大歷史頁涵蓋。不能把窗口冒充 `Cursor(at=...)` 傳入既有 read：那會改變選頁且被視為 `--since` 而不提交。未選的歷史頁由 `log` 查；首讀選頁不變，成功提交時仍為所有未選退役頁保存窗口下限。
- **C-5 成功與空頁**：正常完成後 stdout 全部寫入並 flush，再用既有 `commit_checked` 提交。窗口首讀選中的每個成功頁，若窗口內無可用 entries、沒有位置，保存 `Cursor(position=None, at=<窗口下限>, seen=[])`；有 entries 的頁保存正常推進位置。所有未選退役頁也保存同一下限，有實際位置的頁照常保存位置。所有頁都沒有位置時主游標也保存同一時間；有 entries 時主游標按既有合併規則推進，空頁仍各保存時間游標。選頁先用原始空游標，成功後才填下限；不得把舊頁失敗當成空頁。下次 `page_base` 取已保存的時間游標，`cursor_since` 以該時刻查，`comment_is_new` 按 `created_at >= at` 含邊界判定。對時間游標頁在加入 entries **之前**也用相同下限過濾，避免 GitHub 因 updated_at 返回窗口外被編輯舊留言而使其推進。新頁不在 pages map 時按下方限定的時間主游標 fallback；已保存的舊頁不可退回空游標。首讀判定區分不存在項目與已提交空或時間游標，不能只比對 `Cursor()`；使用同一狀態快照的現有 `CursorStore._load()` 成員資格，CAS 原樣保留。窗口 0、明示 `--since` 和既有游標保留原語意。
- **C-6 重試限制**：失敗時不保存起點，也不記部分結果；只有成功提交的無位置頁才保存 C-5 時間游標。失敗後再執行首讀會重翻，窗口按重試當時的本機時鐘重新計算；延遲重試時原先窗口最舊端、尚未交付的信可能滑出。stderr 提示列出起點，需保留首次提示並用 `angareion log --since <首次起點>` 補查。這是明確接受的限制，不宣稱跨次首讀保證不漏。斷點續傳與持久下限如有需要另開單。
- **C-7 失敗**：首讀任一選中頁的網路錯誤、可判定的列表／分頁錯誤或 4xx（包含現行可跳過的退役頁）使整批在輸出前失敗，不提交任何 key；首讀 key 不可走 C-22 跳舊頁後前進，包含窗口 0 的首讀。中斷、stdout 寫入或 flush 失敗不提交；已寫入的輸出前綴可能重播，輸出中途失敗不承諾完全沒有輸出。現行逐筆解析對無法解析的留言如何略過維持不變，不另訂全批解析失敗。已有游標 key 的 C-22 舊頁跳過、警告及其他行為不變；混合批次若首讀 key 失敗，整批不提交。commit lock 競爭或 CAS 不接受時沿用現行：未接受 key 不推進且可能重播。
- **C-8 wait**：無項目 key 用該次固定窗口 check，wait 不存游標或窗口。每個 wait 行程真的首次發窗口列表查詢前印一次 C-10 提示，timeout=0 亦同；poll 不重印。後續獨立 read 可用較晚窗口，wait 發現的信不保證仍在後續 read 窗口內；可用 `log --since` 補查。未套窗口不印，stdout、exit code 及 timeout 訊息不變。
- **C-9 快取**：窗口 read 本身（`client.py` 的 `first and window is not None`）不讀、不產生或確認該頁 read validator（含 C-R14），即使空頁或短頁也不例外；它查的 URL 每次依本次固定窗口重算，不跨次重用。**由已提交時間游標起點的頁（`position=None`、`at=T`）不再排除在 C-R14 之外**（#804，C-R16）：它與其他頁走同一條 C-R2／C-R4／C-R14 路徑——單頁、不滿、完整解析、有 ETag 時，記下「本次實際查的 `since=T` URL＋提交後的新游標」，下一次起點相同（含 `at`、`seen`）時帶 `If-None-Match`；304 表示該表示法未變（`since=T` 之後沒有新留言、視窗內也沒有留言被編輯），因此沒有東西要交付。窗口外舊信被編輯會讓 `updated_at` 進到視窗 → 列表變 → 200，交付與推進仍以 `created_at >= T` 過濾（C-2）。明示 `--since` 一律不送、不種（C-R3；`client.py` 本來就不傳 `conditional`，這是第二道）。窗口 wait 的 ETag 與 `scan_since` 僅供同一次 wait 的記憶體使用，key 區分窗口起點、scope 和頁；不讀寫持久 wait cache，也不污染既有 `|unread` 或已讀 key。`scan_since` 只優化 check、不推游標、不供 read 使用；不能跨過尚未完整判定的結果，找到符合項或掃描未完成不得前推。其他非窗口讀取保留既有 C-R14／wait cache 行為。
- **C-10 提示**：read／wait 在第一次真正發窗口列表查詢前，stderr 恰一行 `First read window starts at <UTC>; older messages: angareion log --since <UTC>`，兩個時間相同；多 key 共用同一起點。失敗重試重新印；無需窗口、0、`--since` 或沒有待查 key 時不印。`log` 可另加 scope 旗標。stdout 的文字與 JSON 格式、成功及 timeout exit code 不變，無新旗標或新 exit code；CLI 在請求前透過 callback 接收 library 提示，避免讀取失敗時漏印，library 自身不寫 stderr。

## 讀碼與實作

`Angareion.read` 等所有 channel 結果後才回 `ReadBatch`；`cmd_read` 寫出並 flush 才 `batch.commit()`；網路失敗或中斷前沒有已交付批次可安全提交。`commit_checked` 非阻塞鎖與 CAS 不成功時不寫，下一次重翻。舊頁 `PageUnavailableError` 在 `github.read` 目前會被警告後略過，因此 C-7 須在 backend 得知該 key 是首讀時傳播該錯誤。這是首讀安全所需的最小變更，不改已讀 key。已輸出並成功提交後的終止屬已交付。

空頁與序列化：`_cursor_to_json` 將 `position: null` 與 `at` 都寫出，`_cursor_from_json` 原樣還原，主游標和 `pages` 共用此序列化；`_load` 的 `dropped_old_format` 只拒絕缺 `position` 且含舊 `id` 的項目，所以不會誤丟時間游標。`has_to_me_cursor` 依 `to:` key 存在判斷，時間游標仍是已讀身分，#224 不重啟。`page_base` 對已保存頁回傳該頁時間；`advance_cursor` 無 entries 時保留它，有合格 entries 時正常轉為實際位置。無須更改 `state.py` 或檔案格式。

必須修正一個現行歧義：`github.read` 與 `fake_backend.read` 末尾現在用 `position is None and at is not None` 判斷 `--since`，若原樣保留，已保存時間游標後續永遠不推進。改由 client 明確傳入是否為明示 `--since` 的內部模式；唯有 `--since` 不產生進度，已保存時間游標則依合格 entries 推進並經 flush／CAS 提交。對應 `check` 也要按時間游標過濾舊留言，避免編輯過的窗口外信觸發 wait。這是內部協定，不新增外部旗標。

選頁影響：首讀仍以空游標選頁；若主游標因全空而成時間游標，第二次 `pages_to_read` 走 `at < retired.until + 48h`，而非新游標的「相對最新 rollover 的 48h」規則。72h 前的下限可能選入先前沒選過的更老退役頁，也可能排除時間下限以前已過寬限的頁；這是現有有時間游標規則的結果，沿用此規則。新增選入但沒有頁項目的頁，`page_base` 現行會返回空游標；為避免重引入窗口外歷史，在主游標是時間游標且頁項目不存在時，該頁本次以主游標時間作下限，提交後保存該頁時間或位置；此 fallback 僅限該情況，其他既有游標行為不變。回傳的選頁仍照 C-4／既有 `pages_to_read` 決定。窗口設得很大可能多掃退役頁；已提交時間游標的 key 按既有 C-22 跳過不可用退役頁並警告、該頁不推進；首讀的舊頁失敗仍按 C-7 整批失敗。選頁差異與額外請求屬本方案可接受成本，歷史完整查詢仍用 log。

預期 5 個主要產品程式：`src/angareion/config.py`（env 解析）、`client.py`（key 存在判斷、單次時鐘及傳遞窗口與首讀標記）、`backend.py`（窗口／首讀／明示 since 的內部協定與時間游標處理）、`github.py`（查詢、created_at、首讀舊頁錯誤與快取隔離）、`cli.py`（提示 callback 及設定）。另更新使用者文件、help 和測試。另需修改第 6 檔 `src/angareion/fake_backend.py`，同步區分明示 `--since` 與已保存時間游標。公開介面僅新增 env；不改 `state.py` 的游標格式，不新增 CLI 旗標或 exit code。

## 測試清單與改壞驗證

全部使用 repo 內隔離 fixture、假 backend／假 transport，禁碰真帳號或 Drive。每列的改壞均須令對應斷言失敗：

1. 固定 wall clock 驗證預設 72、自訂、0、非法／溢位、只在需要時解析；比對 request URL 和提示。改壞：把 72 改 24、0 當 72、錯誤輸入靜默回預設或已有 key 也套窗口。
2. 驗證預設收件、channel、mentioned、混合 key 與 `--since`；窗口內、恰在邊界、窗口外但 updated_at 新的留言，分別檢查輸出和游標。改壞：拿掉 created_at 過濾、改成嚴格大於、或把過濾前 entries 用來推進。
3. #224 用相差明顯的本機時間與後端 Date，測窗口內自寄、Date 前後廣播、已有其他 `to:` key 的新頻道；對保存的時間游標重啟測 `has_to_me_cursor` 不再視為新身分。序列化主／頁 `position=null`、`at` round trip 且不觸發 `dropped_old_format`；明示 `--since` 不提交，而保存時間游標可隨新信推進。改壞：用本機時間當廣播 floor、時間游標誤判新身分、丟失 `at` 或將保存時間游標當 `--since`。
4. 跨 rollover 測首次以原始空游標選頁，成功後所有空頁與全空主游標保存窗口時間、有訊息頁保存位置；重啟後 since 為原下限。給空頁一封窗口外舊信及一封邊界內新信，第二次只交付後者並推進；另測舊信 updated_at 改新也不推進。改壞：空頁仍存空游標，第二次交付窗口外舊信則測試轉紅；省略時間游標的 entries 過濾也轉紅。構造多個 rollover 比較首讀空游標及下一次時間游標所選頁，測新選頁 fallback、被排除頁、C-22 保留；改壞：先合成時間游標選首讀頁、漏 fallback 或已提交後錯誤傳播退役頁 4xx。
5. 假 transport 對首讀選中現頁／退役頁回 4xx、網路錯誤、第二個 API 頁失敗；混合批次斷言無 stdout／任一 key 提交，及已讀 key 仍按 C-22 警告跳頁。注入 stdout flush 失敗、提前中斷、commit 鎖／CAS 競爭，檢查未交付項未前進與可能重播。改壞：首讀退役頁仍跳過、提早 commit 或部分 channel 提交。
6. 模擬窗口邊界的信在首次失敗時存在，延遲至下一次才重試：斷言起點更新、該信可滑出，且兩次提示可作 `log --since` 補查；不測持久 pending。改壞：失敗時移動游標或提示不帶本次起點。
7. 首讀窗口有 ETag 也不讀／寫 C-R14；已保存時間游標（及由時間游標推進至位置的那次 read）**依 #804 的 C-R16 改為與其他頁相同**：起點相同時送、單頁完整解析後種，`--since` 與窗口那次仍不送不種（本項原寫「不讀／寫 validator」，已由 C-R16 改寫，見 701 設計 §8.5.1）；之後正常 read 的 C-R14 行為不變，不能因窗口 URL 誤得 304。wait 多 poll 固定下限、一次提示、無游標提交；用不同頁／scope／起點及新信、掃描中斷檢查記憶體隔離及重啟無持久紀錄。改壞：種窗口 validator、共用持久 ETag、poll 重算起點或未完整掃描先推 scan_since、或讓 `--since` 送／種 validator。
8. JSON／文字輸出與 exit 保持既有格式；有窗口恰一條固定提示、其他情況沒有窗口提示；wait timeout 與錯誤仍保留原訊息。改壞：提示寫 stdout、重複印或不印。`src/pmo/adapters.py:_run` 成功只取 stdout、非零才把 stderr 當錯誤；測成功 JSON 加提示經 `src/pmo/tick.py` inbox round 仍入帳、不產生 `[warn]`。`src/aicomm/inbox.py` remote-only relay stderr，合併路徑成功時轉出 stderr 並解析 stdout；測兩種及 `--wait`，不得誤判錯誤，wait 和後續 read 可各印一次。改壞：將任意 stderr 視為失敗或輸出污染 JSON。更新 #224 help／文件及原從頭讀測試。

## 已知限制

`wait` 沒有套用 #224 新身分廣播 Date 下限，因此可能回報有信而隨後的 `read` 不交付該廣播；這是既有行為。
