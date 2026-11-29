# #602 (a2)：`agora continue` 的開啟路徑只查要接的那一個 session

- 單：#602（d，必經架構師）。範圍依 PMO 11-29 裁定：只做 (a2)；(a1) 增量列表、(a3) 不做；(b) 屬別的專案。
- 模式：作者模式（架構師親寫；由非作者審查者照文末的架構清單審）。
- 依據的程式現況：main `5786048`。引用寫符號名，不寫行號。
- 版本：**v7**（2026-11-29）。狀態：**已實作、已 merge**（PR #606）；v7 經非作者確認。經過：v1…v4 各被非作者審查退回一次；v6 是實作回報矛盾（Drive 根目錄 ID）後的裁定；v7 是實作結構審查時的兩項裁定（例外的種類、單查回應讀不懂）。本文的「今天的路徑」指 #606 之前的開啟流程，也就是現在沒有定論時退回的那一段。另開的單：R-11 → #607，J-2（R-1）→ #608。
- 寫法：本文只寫讀碼能支持的敘述；是推論的標「推論」，沒驗的標「沒驗到」。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版：`store.refresh_one`，單查還在時就地下載並 `index.put` 這一筆 |
| v2 | 第一次審查（高 3／中 5／低 1）後縮小範圍：快路徑不下載、不寫索引，只收「未待上傳、未標記、單查還在、`session.md` md5 與本機相同」；J-1…J-4 併入；登記 D-42 與總圖 |
| v3 | 第二次審查（高 3／中 3／低 1）後：(1) `seen_current` 不自己建 `Index`，用呼叫端今天本來就建的那一個，不再宣稱「零寫入」；(2) 單查結果也要與 header 記的每一段 raw 相符；(3) 回傳驗過的那一份 header，`cmd_continue` 之後只用這一份；(4) 單查之後整組本機條件重驗；(5) 本機讀取失敗一律不下結論；(6) 刪掉絕對句，改成條件與差異的列舉；(7) 契約改成兩個邊界（進子行程之前、agent 實際被執行之前）；(8) 文件狀態字樣改成屬實 |
| v4 | 第三次審查（無高／中 1／低 2）後，只改文字與契約、不動介面：(1) raw 的取得照實寫成「完全沿用既有 `fetch_raw`」，含它在段消失時跟隨新版 manifest 的既有行為；刪掉「照 header 下載並驗證」「以 header 的 md5 驗 raw」；C-12 的前置加「單查之後 Drive 不變」；(2) 下面 v1 處置表裡已被取代的句子逐條標明；(3) C-3 拆成允許與拒絕兩個案例，C-4 補新版資料完整的前置 |
| v5 | v4 確認（中 1／低 1）後只改文字，介面與契約結構不動：(1) 2.5 裡 v4 新增的「今天的路徑會收下新版」「下一次由完整同步收齊」改成有條件的敘述（節流、列表失敗、下載失敗、raw 不完整時都不成立）；混版例外的「觸發條件」改成程式實際檢查的條件，別台寫新版只是例子；(2) 全文再清一次讀碼證明不了的全稱句（2.1、2.5、R-3）；(3) D-42 的出處版本與總圖同步 |
| v6 | 實作者回報的矛盾（下表）後：`Drive` 加唯讀的 `known_root()`；`seen_current` 在單查之前先看「設定裡已記著根目錄 ID」，沒有就不下結論；`Drive` 的建構納入「本機讀取失敗」；基本前置、C-6、C-8、C-10 補案例，新增 C-15；2.2、2.3、2.4、R-10、D-42、總圖同步 |
| v7 | 實作結構審查的兩項裁定（下表）：本機讀取失敗接的例外種類定為 `OSError`、`sqlite3.Error`、`ValueError` 三種，header 解不開由 `Index.row` 一律轉成 `ValueError`；單查的回應讀不懂算「沒有定論」，在 `seen_current` 呼叫 `_directed_look` 的那一處接；C-7、C-8 補案例；R-11 |

### 實作結構審查（`c0dc806`，合併前分支上的 commit；squash 合併後不在 main 的歷史裡）→ 裁定

| 問題 | 裁定 |
|---|---|
| A　`seen_current` 的本機讀取 except 比 2.3 多接了 `TypeError`、`KeyError`、`AttributeError` | **收窄**。兩處 except 只接 `OSError`、`sqlite3.Error`、`ValueError`。理由：那個 try 包的是整組本機檢查，多接的三種也會把程式錯誤（改名、傳錯型別）變成「本機狀態讀不到」而每次都走完整同步，等於這張單要解的逾時悄悄回來。多接它們想擋的情況只有一種是讀碼找得到的：`sessions.header` 欄可以是 NULL（欄位沒有 NOT NULL），`json.loads(None)` 丟 `TypeError`。這屬於「header 解不開」，由解的那一處負責：`Index.row` 把「欄位不是字串、JSON 壞、解出來不是物件」都轉成 `ValueError`（2.3） |
| B　單查時 rclone 回 0 但輸出不是合法 JSON（或形狀不對），`list_one` 的 `json.loads` 等丟 `ValueError`／`TypeError`／`KeyError`／`AttributeError`，`_directed_look` 只接 `StoreError`，會往上拋 | **算「單查沒有定論」，要退回**（2.3 寫的「唯一往上拋的是 timeout 設定錯誤」本來就包含它；實作漏了）。改在 `seen_current`：只包 `_directed_look(drive, ulid)` 這一個呼叫，接這四種，回 `None`、說一行，原因是新的固定字串「回應讀不懂」。這裡接得寬是因為 try 只包一個呼叫，而它處理的是外部行程的輸出。`look_timeout()` 的 `StoreError` 是 `RuntimeError`，不在這四種裡，照舊往上拋。`_directed_look`、`list_one` 不改：它們的其他呼叫端（`_really_gone` 等）今天遇到同樣的輸出也是往上拋，那是既有行為，改它會動到刪除判定的路徑，不在這張單（R-11） |

### 實作回報的矛盾（v5 之後）→ 裁定

| 回報 | 裁定 |
|---|---|
| `Drive.list_one` → `_run` → `folder_id`；設定裡沒有根目錄 ID 時會拿設定鎖、`mkdir`、列根目錄並寫設定，與「不多寫、對 Drive 只有一次目標單查」及 C-10 衝突 | **屬實**（讀碼）。`Drive._run` 在 `root=True`（預設）時先叫 `self.folder_id()`；`folder_id` 在 `self.settings["folders"]` 有目前資料夾名（`AGORA_FOLDER_NAME`，預設 `agora`）的真值時直接回它——這個分支不拿鎖、不叫 rclone、不寫檔（只在記憶體裡 `pop` 舊格式的兩個鍵與 `setdefault("folders")`）；沒有時進 `_config_lock`，重讀磁碟上的設定，磁碟上也沒有才 `_run("mkdir", …, root=False)`、`_run("lsjson", "gdrive:", "--dirs-only", root=False)`、`write_atomic(設定檔)`。**裁定**：根目錄 ID 已在設定裡才單查；沒有就回 `None`、不說話，走今天的路徑（由它照原樣建立）。判斷用新的唯讀查詢 `Drive.known_root()`（2.3），放在 `Drive`（設定的格式是它的事），`seen_current` 在第 4 步之後、單查之前問它 |
| `Drive` 建構在設定檔讀不到或壞掉時會在單查前拋例外，C-8 沒涵蓋 | **屬實**（`Drive.__init__`：設定檔存在時 `json.loads(self.settings_file.read_text())`，沒有 try）。**裁定**：`seen_current` 自己建 `Drive` 時（沒有傳入 `drive`），建構放在與本機讀取同一類的處理裡：`OSError`、`ValueError`（含 JSON 與編碼的錯）→ 回 `None`、說一行「本機狀態讀不到…」，不往上拋（C-8 補案例）。今天的路徑接下來自己建 `Drive` 時怎麼報，不改 |

### v3 複審（第三次）的發現 → 處置

| 發現 | 處置 |
|---|---|
| 中-1　`fetch_raw` 在段下載失敗且段已消失時會跟隨新版 manifest，「照 header 下載並驗證」「以 header 的 md5 驗 raw」不成立 | **採納，改寫**。屬實（`_ensure_segmented`：下載失敗且 `_segments_gone` 時 `_fresh_raw` 重抓 `session.md` 進鏡像、改用它的 raw 清單；`_join_segments` 驗的是那一份新清單的 md5／大小）。v4：命中後 raw 的取得**完全沿用既有 `fetch_raw`**，不新增保證；header 與實際 raw 可能不同版列入 2.5「兩條路徑都有的時間窗」。與今天的比較寫在 2.5：讀碼沒有找到快路徑比今天多出來的情況，不另列限制、不另開單。C-12 的前置加「單查之後 Drive 不變」，輸出改成「raw 的 md5 等於 header 記的」。上一張表高-2 那一列的舊句已改 |
| 低-1　v1 處置表殘留已撤回的全稱句 | **採納**。該表標題與高-3、中-5、中-6、中-7 四列各加「已被取代」的註記，寫明現行對應的位置 |
| 低-2　C-3 把拒絕與允許的 header 寫在同一分支；C-4 的新版要資料完整 | **採納**。C-3 拆成 (a) 允許的 header、(b) 會被拒的 header、(c) `None` 三個案例；C-4 的前置加「新版的 `session.md` 所記的每一段 raw 都在 fake Drive 上、md5 相符、是這個版本讀得懂的格式」（否則 `sync` 會把它當未完成的 session 不收） |

### v2 複審（第二次）的發現 → 處置

| 發現 | 處置 |
|---|---|
| 高-1　`Index(paths)` 建構會 mkdir、開鎖檔、版本不符時重建並清標記；不能宣稱零寫入 | **採納**。屬實（`Index.__init__`：`paths.cache.mkdir`；未 ready 時在 `index.lock` 下建表，版本變動時 `rebuild_from_mirror` → `index_file` → `put`）。v3：`seen_current` **收一個已建好的 `Index`**，自己不建構、不重開；`cmd_continue` 傳入的是它今天在同一個位置本來就建的那一個（第一次 `_refuse_cross_agent_source(store.Index(paths), …)`）。宣稱改成：「除了今天開啟路徑本來就做的那一次 `Index` 建構，快路徑不多寫任何東西」。C-10 改成可測的版本（2.3、第 6 節） |
| 高-2　只比 `session.md` 的 md5，不代表 raw／chunks 相同 | **採納**。命中條件加一條：`raw_complete(header 的 raw, 單查列到的檔)` 是 `True`（沿用既有判讀；每一段的檔名與 md5 都要在單查結果裡相符）。`None`（這個版本不讀的 raw）與 `False` 都不下結論。本機 raw 是否齊不在 `seen_current` 管：照舊由子行程的 `fetch_raw` → `ensure_raw_file` 處理（鏡像有且 md5 對就不連線；否則下載，下載途中段已消失時既有程式會跟隨新版 manifest——v4 更正，原句「照 header 下載並驗證」不成立）。範圍寫在 2.5 |
| 高-3　單查、重讀、實際使用是三份快照 | **採納**。`seen_current` 回傳它驗過的 header（或 `None`）；`cmd_continue` 用這一份當 `parent`，不再從索引取。第二次 cross-agent 檢查對這一份 header 做（2.3 的順序，契約 C-3）。單查之後 2.3 的第 1–4 步整組重做並要求與單查前相同（含佇列與鏡像）。之後別的行程再改本機：與今天的路徑同等的時間窗（2.5 逐項寫） |
| 中-4　「今天一定也會開」「不會用舊內容開」不成立 | **採納**。這類句子全部刪除。2.5 改成三欄的列舉：快路徑命中的條件、今天的路徑在同條件下做什麼、少做了什麼。J-1 的理由、D-42、總圖同步改 |
| 中-5　截在 `_start_child` 入口不等於 agent 啟動前；C-4 攔截資料寫錯 | **採納**。原邊界改名「父行程進入子行程之前」（C-1）；新增 C-2：在假 agent 被執行的第一刻截 `calls.log`，驗完整列表 0、下載 0（前置加「本機 raw 已在鏡像」）。C-4 改查 `state["parent"]`。命令在進子行程前就結束的，計數截到命令結束 |
| 中-6　失敗情境未定義；C-9 觀察不足；C-3 順序；C-8 要走到 look | **採納**。本機讀取的任何失敗（`OSError`、`sqlite3.Error`、header 解不開、`md5_file` 拋錯）一律回 `None` 並說一行（C-8）；只有 `look_timeout()` 的設定錯誤往上拋（C-9，前置保證走到單查）。零寫入的觀察改成攔截寫入入口＋目錄快照（C-10）。C-3 寫明順序。補 `--headless`、佇列交錯、raw 清單不符、鏡像缺 raw 的案例。「零列表」只對 `cmd_continue` 內成立，`recover_pending` 在它之前，不在此限（第 5 節開頭寫明） |
| 低-7　狀態字樣；D-42 漏「重讀 md5」 | **採納**。總圖節名與 D-42 改成「設計審查中、待實作」，寫明前兩版被退回；D-42 補單查後整組重驗 |

### v1 審查（第一次）的發現 → 處置（歷史紀錄：這是 v2 當時的處置，不是現行設計；標「已被取代」的句子以前兩張表與正文為準）

| 發現 | 處置 |
|---|---|
| 高-1　快路徑的 `index.put`、`index_pending` 會清 `cloud_missing` 標記 | **採納，改設計**。屬實（`Index.put` 經 `_delete` 刪該 id 的標記；`index_pending` → `index_file` → `put`）。v2 的快路徑不呼叫 `put`、不呼叫 `index_pending`，沒有任何寫入；標記在單查之後再讀一次（2.3 第 6 步）。剩下的時間窗見 2.5 |
| 高-2　`waiting_ulids` 不代表本機比別台新 | **採納，改設計**。目標在 `waiting_ulids` 就不下結論、退回今天的路徑（含原本「從未確認過」的豁免，一併拿掉）。v1 的 C-11、C-12 刪除 |
| 高-3　退回的路徑在同步失敗時本來就用本機版，J-1 的理由不屬實 | **採納，改寫**。屬實（`sync` 在列表失敗時回本機索引、`_lost_in_cloud` 在列表失敗時回 False）。v2 當時把 J-1 的理由寫成「a2 不比今天多開任何一種情況」——**已被 v3 取代**：這個全稱句已撤回，現行的理由是「退回的就是今天的程式原樣」（J-1），差異照 2.5 逐項列 |
| 中-4　單查與下載之間變版，索引記錯 md5 | **以縮小範圍消除**。v2 不下載、不寫索引。一致性邊界寫在 2.5 |
| 中-5　回 None 並非什麼都沒改；待上傳時索引未必可用 | **採納，改設計**。v2 不呼叫 `index_pending`；目標有待補索引的標記（`<cache>/pending-index/<ULID>`）、本機沒有 header、鏡像沒有 `session.md` 或其 md5 與索引不符，都不下結論。v2 當時的契約要求「每一種結果都零寫入」——**已被 v3 取代**：現行不宣稱零寫入，可測的版本是 C-10（`Index` 的建構不在內），現行的 C-9 是 timeout 設定錯誤 |
| 中-6　C-6／7／9／10 前置不足；fake 做不出「單查不存在、列表有」 | **採納，改契約**。快路徑的各種「不下結論」改在 `store` 層直接測回傳值與零寫入，單查結果用可控的 `list_one` 替身；`cli` 層只驗「沒有定論時走到今天的函式」，不重新規定今天路徑的結果（那是既有測試的事）。v2 當時 `seen_current` 回 `bool`——**已被 v3 取代**：現行回 header 或 `None`（C-3） |
| 中-7　呼叫次數要限定在開啟之前 | **採納**。v2 當時把「開啟之前」定義成進 `cmd_continue` 到 `_start_child` 被呼叫為止——**已被 v3 取代**：現行分成邊界 P（即這個定義）與邊界 A（假 agent 被執行的第一刻），見第 5 節。全域完整列表數與目標單查數分開寫 |
| 中-8　現況敘述有例外 | **採納，改寫第 1 節**：「每次」加上例外、鏡像已有相同檔時不下載、`_directed_look` 是「單查結果」的判讀處而不是所有存在判斷的唯一處、raw 可多段 |
| 低-9　登記要與設計同一個 PR；共用判讀的抽取範圍 | **採納**。D-42 與總圖在這個 branch 一起交；主 spec 由 PM 派作者在實作 PR 寫。v2 沒有下載與寫索引，不再需要從 `sync` 抽共用判讀，`sync` 本體完全不動 |
| 逐項結論裡的補充（文件把 rclone 寫成模組；J-4 另有「看見但保留標記」的選項；C-15 要真的走到 look；C-18 要有基準） | 採納：2.4 改寫；J-4 補選項；C-8 指定前置；C-10 明列代表情境 |

## 1. 現況（讀碼所得）

`cmd_continue` 在開 agent 之前對 Drive 做的事：

| 步驟 | 符號 | 對 Drive 的呼叫 |
|---|---|---|
| ① | `_sync_for(paths, [id])` → `store.sync(paths, throttle=True)`；本機沒有這個 id 時再 `store.sync(paths)` | 節流（300 秒）過期時一次完整列表 `lsjson gdrive:sessions -R …`；列表裡 `session.md` 的 md5 與索引不同的才處理，其中鏡像沒有相同檔的才下載。本機不認得這個 id 時不管節流再一次。列表失敗時回本機索引（不報錯） |
| ② | `_refuse_if_gone` → `_need_in_cloud`（看標記，已標記就在這裡拒絕）→ `_lost_in_cloud` | 沒被標記擋下、而且不是「在 outbox 且從未確認過」時，一次完整列表（不節流）；列表裡沒有才 `_really_gone`（一次單查）。列表失敗時當成沒丟 |
| ③ | `_load_for_launch` → `store.fetch_raw` | 只碰這一個 session 的 raw（可能多段）；鏡像已有且 md5 對就不連線 |
| ④ | `main` 在每個指令前跑的 `recover_pending` | 有上一輪留下、沒人拿鎖、讀得出的 pending 記錄，而且不是 `--no-sync` 時：`_final_write` → `_write_target(check_drive=True)`，目標本機還在且未標記時叫 `_lost_in_cloud`（同 ②）；判定不在時再 `store.sync(strict=True)` |

所以節流過期時一次正常的開啟是兩次完整列表，節流內是一次（#602 記的 24–55 秒一次），sidecar 等 60 秒就逾時。

其他事實：

- `continue` 只收一個 id（`_the_id`）。用 tag／`role:` 搜尋挑 session 是呼叫端先跑 `agora search`、再把 id 交給 `continue`；`continue` 裡沒有搜尋。（sidecar 端怎麼挑屬別的專案，沒看；這一句是從 agora 的介面推論。）
- `--no-sync`、`--strict` 是 search 的旗標；`--no-sync` 對 `continue` 的唯一作用是讓 `recover_pending` 只印提醒。
- 這台寫回一個 session 時，`remember` 把 `session.md` 與 raw 檔複製進鏡像，`index_file` 把鏡像 `session.md` 的 md5 記進索引；同一份進 outbox 等上傳。**推論**（沒有逐行驗 uploader）：上傳完成、別台沒再改的話，Drive 上 `session.md` 與各段 raw 的 md5 等於這台索引與 header 記的。
- `Drive.list_one(ulid, timeout=…)` 回 `{檔名: md5}`，與完整列表裡單一資料夾的形狀相同。
- `_directed_look`／`_folder_state` 是「一次單查的結果」的判讀處（不存在／還在／孤兒／空／失敗）；`look_timeout()`（`AGORA_LOOK_TIMEOUT_SECONDS`，預設 10 秒）套在所有單查上，值不合法時往上拋（D-41）。「是否被刪」的判斷另外還要完整列表缺席與 `cloud_has`。

- `cmd_continue` 今天在同步之前就建一次 `store.Index(paths)`（給第一次 `_refuse_cross_agent_source`）。`Index.__init__` 在索引已 ready 時只連線、不建表、不拿鎖（但會 `paths.cache.mkdir(exist_ok=True)`）；未 ready 或版本不符時在 `index.lock` 下建表、必要時從鏡像重建（重建會清掉標記）。連線是 autocommit（`isolation_level=None`），每個 `SELECT` 讀到當下已提交的內容。
- `raw_complete(raw, files)`：header 的 raw 清單裡每一段的 `files.get(檔名) == md5` 都成立才是 `True`；沒有 raw（merge、手寫）是 `True`；這個版本不讀的 raw 是 `None`。
- `waiting_ulids` 經 `outbox_ulids` 會把當掉的 `.old-` 改名回去（有寫入）；`outbox_folders` 是同一組規則、不改名的版本。`queued_for_trash` 只列目錄。
- 今天 `sync` 對「索引 md5 與列表相同、鏡像有檔」的 session 直接跳過，不看 raw 是否還齊。

## 2. 設計

### 2.1 原則

對要接的那一個 session 做一次單查。**只有** 2.3 的條件全部成立時，用驗過的那一份本機 header 開 agent，`cmd_continue` 內不做完整列表。其他任何情況快路徑**不下結論**（回 `None`），`cmd_continue` 照今天的 `_sync_for`＋`_refuse_if_gone` 走，那一段程式不改。

快路徑不下載、不呼叫索引的寫入方法、不動標記、不寫狀態檔、不判定刪除。它唯一的結論是「這一刻看到了，而且列到的與本機記的相符」。

取捨：「內容要更新」「本機不認得」「本機可能較新」「raw 不齊」這些要判斷誰新誰舊的情況全部留給今天的路徑，這張單不發明新的合併或刪除規則。

**走不到快路徑的情況**：別台改過這個 session；這台的寫回還在 outbox 沒傳完；本機第一次見到這個 id；raw 是這個版本不讀的格式；本機任何一項讀不到。這些情況走今天的路徑；其中已經問過 Drive 的，比今天多一次單查。另外，`recover_pending` 在 `cmd_continue` 之前執行，有殘留 pending 記錄時它自己的完整列表不受這張單影響（J-2，另開單）。

### 2.2 模組切割

| 模組 | 改動 | 不做什麼 |
|---|---|---|
| `agora.store` | 新增 `seen_current`；`Index` 加一個唯讀的 `row(ulid)`（同一次查詢取 md5 與 header）；`Drive` 加一個唯讀的 `known_root()`（v6） | 不建構 `Index`、不走到 `Drive.folder_id` 的建立分支（設定鎖、`mkdir`、列根目錄、寫設定）、不呼叫 `Index._tx` 或任何寫入方法、不下載、不呼叫 `Drive.list_sessions`／`index_pending`／`kick_uploader`／`outbox_ulids`（會改名）、不寫檔、不判定刪除 |
| `agora.cli` | `cmd_continue` 在既有的第一次 cross-agent 檢查之後問 `store.seen_current`；有 header 就用它，`None` 才走原本的 `_sync_for`＋`_refuse_if_gone`。`_refuse_cross_agent_source` 裡「看一份 header 該不該拒絕」抽成對 header 的小函式，兩處共用，行為不變 | 不改 `_sync_for`、`_lost_in_cloud`、`_refuse_if_gone`、`_write_target`、`recover_pending`、`_load_for_launch`；`show`／`edit`／`merge`／`search` 不變 |

`store.sync` 本體不動。不新增模組、環境變數、旗標。

### 2.3 介面

```python
# agora/store.py
class Index:
    def row(self, ulid: str) -> tuple[str, dict] | None:
        """(md5, header)，同一個 SELECT 取出；沒有這一列是 None。唯讀。
        header 解不開（欄位不是字串、JSON 壞、解出來不是物件）一律是 ValueError。"""

class Drive:
    def known_root(self) -> str | None:
        """設定裡已記著目前資料夾名（AGORA_FOLDER_NAME，預設 agora）的根目錄 ID：回它；
        否則 None。只看建構時讀進來的 self.settings；不拿鎖、不叫 rclone、不寫檔、
        不改 self.settings。形狀不對（settings 或 folders 不是 dict、值不是非空字串）也是 None。"""

def seen_current(paths: Paths, index: Index, ulid: str, drive: Drive | None = None, *,
                 warn=warn) -> dict | None:
    """一次單查看到 Drive 上的這個 session，列到的 session.md 與每一段 raw 都和本機索引
    記的相符，而且本機沒有待處理的變動：回傳驗過的那一份 header。其他一律 None
    （不是「不在」，只是這裡不下結論）。只讀，用傳進來的 index，不另開。"""
```

判斷順序（任一步不成立就回 `None`）：

| # | 條件 | 讀什麼 |
|---|---|---|
| 1 | `ulid` 不在 `queued_for_trash(paths)`，不在 `outbox_folders(paths)`（outbox、`.old-`、`.done-` 三種形狀，不改名） | 目錄 |
| 2 | 沒有 `<cache>/pending-index/<ulid>` | 目錄 |
| 3 | `index.row(ulid)` 有值，md5 不是空的；`index.cloud_has(ulid)` | 索引（SELECT） |
| 4 | 鏡像有 `session.md`，`md5_file` 等於第 3 步的 md5 | 鏡像 |
| 4a | （v6）`drive`（沒傳入就在這裡建 `Drive(paths)`）的 `known_root()` 不是 `None` | 設定檔（建構時讀一次） |
| 5 | `_folder_state(_directed_look(drive, ulid))` 是 `alive`；列到的 `session.md` md5 等於第 3 步的 md5；`raw_complete(h.agora_of(header).get("raw"), 列到的檔)` 是 `True` | Drive：一次 `lsjson gdrive:sessions/<ulid>` |
| 6 | 第 1–4 步整組重做一次，結果與單查前相同：兩個佇列仍沒有它、沒有待補索引標記、`index.row` 的 md5 與 header 與第 3 步讀到的相等、仍未標記、鏡像 md5 仍相等 | 同 1–4 |

回傳的是第 3 步讀到（第 6 步確認沒變）的那一份 header。

- **第 4a 步為什麼足夠**（讀碼）：第 5 步用的是同一個 `Drive` 物件；`known_root()` 回非空字串時，`folder_id` 的第一個判斷 `folders.get(name)` 為真，直接回傳，不會走到設定鎖之後的那一段。`known_root()` 與 `folder_id` 取資料夾名的方式要相同（`os.environ.get("AGORA_FOLDER_NAME", "agora")`）。`known_root()` 是 `None`（設定檔不存在、沒有這個名字、舊的單一 `folder_id` 格式、形狀不對）→ 回 `None`、不說話、不問 Drive；根目錄的建立留給今天的路徑。傳入的 `drive`（測試替身）也要有 `known_root`。
- **本機讀取失敗**：第 4a 步建 `Drive` 時的 `OSError`、`ValueError`（設定檔讀不到、JSON 或編碼壞了），以及第 1–4、6 步裡的 `OSError`（含讀檔途中檔案被刪）、`sqlite3.Error`（鎖逾時、損壞）、`ValueError`（header 解不開，`Index.row` 統一轉成這一種）→ 回 `None`，經 `warn` 說一行 `本機狀態讀不到（<錯誤>），改走完整同步`。不往上拋。接的就是這三種（v7）；其他種類的例外（`TypeError`、`KeyError`、`AttributeError` 等）不接，照常往上拋。
- **單查沒有定論**（第 5 步）：回 `None`，說一行 `直接查 <ulid> 沒有定論（<原因>），改走完整同步`；原因是固定字串：查詢失敗或逾時／不存在／空資料夾／只剩孤兒檔／內容與本機不同／raw 與 header 不符／raw 是這個版本不讀的格式／回應讀不懂。「回應讀不懂」（v7）＝`_directed_look(drive, ulid)` 這一個呼叫丟出 `ValueError`、`TypeError`、`KeyError` 或 `AttributeError`（rclone 回 0 但輸出不是預期的 JSON）；`seen_current` 只在這一個呼叫外面接這四種。
- **第 1–4 步條件不成立**（不是讀取失敗）與**第 6 步發現變了**：回 `None`，不說話（接下來的路徑自己會說）。
- **唯一往上拋的**：`AGORA_LOOK_TIMEOUT_SECONDS` 不合法時 `look_timeout()` 的 `StoreError`（D-41：設定錯不當成查不到）。它在 `_directed_look` 的 try 之外發生；`seen_current` 不得把它接成 `None`。第 1–4a 步就回 `None` 時不會走到。
- 回傳 header 時不印任何字。

```python
# agora/cli.py：cmd_continue 內（示意，不是實作）
index = store.Index(paths)                                  # 今天就在這裡建的那一個
_refuse_cross_agent_source(index, [source_id], agent.name)  # 今天的第一次檢查，不變
parent = store.seen_current(paths, index, _ulid_of(source_id))
if parent is not None:
    _refuse_cross_agent_header(parent, agent.name)          # 對驗過的那一份再做一次
else:                                                       # 沒有定論：今天的路徑，不改
    index = _sync_for(paths, [source_id])
    _refuse_cross_agent_source(index, [source_id], agent.name)
    _refuse_if_gone(paths, index, source_id)
    parent = _header_for(index, source_id)
# 以下不變：agora = h.agora_of(parent)、_refuse_unreadable_raw(parent)、鎖的檢查、
# state["parent"] = parent、_start_child
```

- 快路徑命中後，`cmd_continue` 到 `_start_child` 為止不再從索引讀這個 session 的 header；子行程拿到的 `state["parent"]` 就是 `seen_current` 回傳的那一份。
- `seen_current` 之前的本機檢查（`--agent` 的各種拒絕、`_check_add_tags`）順序不變。`--fork`、`--headless` 走同一條。
- 相容性：指令列、exit code、成功時的輸出不變；沒有定論或本機讀不到時 stderr 多一行。

### 2.4 依賴方向

`cli → store`；`store` 內 `seen_current` 用既有的 `_directed_look`（→ `Drive.list_one`）、`_folder_state`、`raw_complete`、`Index`（唯讀查詢）、`md5_file`、`outbox_folders`、`queued_for_trash`、`h.agora_of`，以及新的 `Drive.known_root`（`Drive` 內部，只讀自己的 `settings`）。`Drive` 是 `store` 裡的類別，由它叫 rclone 行程。沒有新的邊，沒有環。

### 2.5 快路徑與今天的路徑：條件、行為、差異

**快路徑命中時，已觀察到的事**（都是「讀的那一刻」，彼此不是同一瞬間）：

- 本機：不在刪除佇列與 outbox、沒有待補索引標記、索引有這一列且未標「雲端沒有」、鏡像的 `session.md` 與索引 md5 相同——單查前後各讀一次，兩次相同。
- 設定：建 `Drive` 時讀到的設定裡有目前資料夾名的根目錄 ID（v6）。
- Drive（一次單查）：資料夾在；`session.md` 的 md5 等於本機索引的；header 記的每一段 raw 都列得到且 md5 相符。

**同樣條件下，今天的路徑做什麼**：

| | 今天（節流過期） | 今天（節流內） | 快路徑 |
|---|---|---|---|
| 對 Drive | 完整列表（`sync`）＋完整列表（`_lost_in_cloud`） | 完整列表（`_lost_in_cloud`） | 一次單查 |
| 目標的 `session.md` 與本機比對 | 有（列表的 md5 對索引） | 沒有（`_lost_in_cloud` 只看在不在） | 有 |
| 目標的 raw 與 header 比對 | 沒有（md5 相同就跳過） | 沒有 | 有 |
| 目標是否還在 | 列表有它；或列表沒有而單查說不在才算丟 | 同左 | 單查說在 |
| 其他 session 的維護（更新索引、標記的增減、`unfinished.json`、`_index_outbox`、`_trim_staging`、`index_pending`、`kick_uploader`、寫 `last-sync`） | 有 | 只有 `index_pending` | 沒有 |

**快路徑少做的事**（照實列）：

1. 不做完整列表，所以這一次開啟不會順手做上表最後一列的維護；它們留給下一個會同步的指令（`search` 等）。快路徑不寫 `last-sync`。
2. 判斷「還在」只靠一次單查，沒有完整列表這第二個觀察。單查若回了過期的結果（Drive 的最終一致性；沒驗到），快路徑會以本機版開啟，而今天的完整列表**可能**（不保證）看到不同的狀態。反向來說，今天的路徑在列表漏掉資料夾時也是靠同一種單查決定。
3. 不叫 `kick_uploader`（R-5）。

**兩條路徑都有、這張單不改的時間窗**：

- 觀察之後、agent 啟動之前，別台改了或刪了 Drive 上的 session：兩條路徑都以先前觀察到的版本開啟；之後由最後寫回的 `_write_target(check_drive=True)` 處理（它自己的檢查，這張單不動，也不宣稱它涵蓋所有交錯）。
- 觀察之後，本機別的行程（另一個同步、uploader、寫回）改了索引、鏡像或佇列：快路徑用的是回傳的那一份 header，不受之後索引變動影響；但子行程之後讀的鏡像檔（`fetch_raw` 的 raw、merge 型 session 的 `_body_for`）與今天一樣是當下再讀的，這個窗與今天同等。
- **raw 的取得完全沿用既有 `fetch_raw`，這張單不改、不新增保證**。它做的事（讀碼）：鏡像已有檔名對應、md5 等於 header 所記的 raw → 直接用，不連線；否則照 header 的清單下載各段、逐段驗 md5、接起來驗整份的 md5 與大小。**例外**：下載失敗、而且再單查發現要的段已不在 Drive 上時（`_segments_gone`），`_fresh_raw` 重抓一次 `session.md` **寫進鏡像**（不更新索引），改照新版的清單下載並以**新版**的 md5 驗。這時子行程手上的 `parent` 仍是先前那一份 header，raw 卻是新版——header 與 raw 不同版；`parent_md5` 記的是實際讀到的 raw 的雜湊。程式實際檢查的條件只有三項：鏡像沒有 md5 相符的 raw 檔、段的下載失敗、再單查成功而且要的段有缺；它不驗證是誰刪了段、也不驗證是否真的有新版寫入。「觀察之後、raw 下載完成之前，別台寫了新版並清掉舊段」是會走到這裡的一個例子，不是唯一情況。重抓到的 `session.md` 若不是 `chunks` 格式、或照它的清單仍湊不齊，結果是 `StoreError`（不啟動）。
  - 與今天比較：今天的路徑在 `sync`／`_refuse_if_gone` 之後取 header，到子行程下載 raw 之間有同一類的窗，走的是同一段 `fetch_raw`。觀察**當下** Drive 已是新版時：快路徑的單查若成功，看到 `session.md` md5 不同而回 `None`、退回今天的路徑。今天的路徑這時是否拿到新版的 header 是有條件的——`_sync_for` 的同步未被節流（`sync_due`）、完整列表成功、`session.md` 下載成功、新版的 raw 在列表裡完整，這些都成立時索引才換成新版；被節流（直接回本機索引）、列表失敗（回本機索引）、`session.md` 下載或讀取失敗（跳過這一筆）時，沿用本機的舊 header，與快路徑命中時一樣可能走到上面的例外；新版的 raw 在列表裡不完整時，`sync` 把這一列從索引拿掉（`index.drop`），之後照今天的路徑處理本機沒有這個 id 的情況（那一段沒有逐行讀，沒驗到）。之後的 `_lost_in_cloud` 只判在不在，不更新索引。**推論**（讀碼，沒有執行重現）：沒有找到「今天的路徑不混版、快路徑才混版」的情況，所以不列為 a2 的新限制；這不是兩條路徑結果相同的保證。
  - 連帶的既有後果：例外發生後鏡像的 `session.md` 是新版而索引還是舊的 md5；下一次 `continue` 在 2.3 第 4 步不成立（鏡像與索引 md5 不同），回 `None`、走今天的路徑。索引是否在那一次換成新版同樣有條件：同步未被節流、完整列表成功、`session.md` 讀得到、新版 raw 完整時才會；節流內或列表失敗時 `_sync_for` 回的仍是舊索引，以舊 header 開啟，鏡像與索引的不一致留到之後某一次條件成立的同步。這張單不改這個行為。
- 第 6 步之後才被別的行程標「雲端沒有」：開得起來；今天 `_refuse_if_gone` 之後到啟動之間也一樣。

**退回的路徑**就是今天的路徑，包含它在列表失敗時的行為：`sync` 回本機索引、`_lost_in_cloud` 回 False，於是以本機版本開啟。所以「單查看到內容不同 → 退回 → 完整列表剛好失敗」時，仍可能以本機的舊版開啟，和今天離線時相同。a2 不改這一點。

**標記**：`seen_current` 不呼叫任何會動 `cloud_missing` 的方法。`Index` 的建構（可能重建並清標記）發生在 `seen_current` 之外、今天就有的位置，兩條路徑相同。

### 2.6 回答 BRIEF 的六題（v3）

1. **哪些入口算開啟路徑**：`agora continue session <id>`（含 `--fork`、`--headless`）的 `cmd_continue`，從進入到 agent 被執行之前。搜尋挑 session 是呼叫端的 `agora search`，不改（節流的完整同步；要確定用既有的 `search --strict`）。挑到的 id 若本機不認得或單查看到不同，`continue` 退回今天的路徑。
2. **單查的結果**：在且與本機相符 → 用驗過的 header 開；其餘（不同、不在、查不到、逾時、空、孤兒、raw 不符）→ 不下結論，走今天的路徑。「本機比雲端舊」仍由今天的 `store.sync` 處理。
3. **存回是否依賴先前的完整同步**：讀到的部分不依賴——定期寫回的 `_write_target(check_drive=False)` 不問 Drive；最後寫回與補存自己叫 `_lost_in_cloud`，必要時自己 `store.sync(strict=True)`。快路徑不寫 `last-sync`、不動標記與 `unfinished.json`、`missing-look`。`_save` 之後的寫回細節沒有逐行讀，沒驗到。
4. **介面**：2.3。 5. **契約與測試**：第 5、6 節。 6. **PR 切分**：第 7 節。

## 3. SOLID 與該層級的檢查

- **S**：符合。`seen_current` 只回答「能不能用本機這一份」，沒有寫入；更新內容與刪除判定留在原處。
- **O**：符合。既有流程不改，新路徑是前面加的分支；`_refuse_cross_agent_source` 只抽出判斷式，行為不變。
- **L**：不適用。
- **I**：符合。回 header 或 `None`，不外露單查的內部狀態；`Index.row` 是一個窄的唯讀查詢。
- **D**：符合現況的做法。`index`、`drive`、`warn` 都由呼叫端給。
- **重複**：raw 的比對沿用 `raw_complete`，單查判讀沿用 `_folder_state`，不另寫。
- **不符合處**：無。

## 4. 被捨棄的方案

| 方案 | 為何捨棄 |
|---|---|
| v1：單查還在時就地下載 `session.md` 並 `index.put` | `put` 會清標記；單查與下載之間可能變版；要處理並行寫入 |
| v2：`seen_current` 自己開（並重開）`Index`、回 `bool`、只比 `session.md` | 建構可能有寫入；驗的與用的不是同一份；raw 沒比（第二次審查） |
| `seen_current` 用 SQLite 唯讀連線自己開索引、版本不符就回 None | 可行，但要在 `Index` 之外另寫一套開法與版本判斷；呼叫端今天本來就在同一位置建 `Index`，傳進來即可，少一份重複 |
| 目標在 outbox 時仍走快路徑 | 待上傳不代表本機比別台新 |
| 單查說「不存在」就直接拒絕或標記 | 刪除判定從兩個觀察降成一個，要改主 spec |
| 查不到時用本機版直接開（J-1 B）／確認不了就拒絕（J-1 C） | 都改變既有行為；PM 已裁 A |
| 改 `_lost_in_cloud`、`recover_pending` | 動到最後寫回與補存；J-2 另開單 |
| 新旗標或環境變數開關 | 呼叫端要跨專案跟著改 |
| 增量列表（a1）、背景同步（a3） | PMO 裁定不做 |

## 5. 給實作的可驗收契約

適用範圍：以下的「完整列表 0 次」只對 `cmd_continue` 內成立。`recover_pending` 在它之前執行，有殘留 pending 記錄時不在此限，所以基本前置排除它。

名詞：

- 「完整列表」＝ fake rclone `calls.log` 裡 argv 含 `lsjson` 與 `-R` 的列；「目標單查」＝ argv 含 `lsjson` 與 `gdrive:sessions/<目標 ULID>`、不含 `-R` 的列；「下載」＝ `copyto`／`copy` 且來源在 `gdrive:` 的列。
- 邊界 P「父行程進入子行程之前」＝進 `cmd_continue` 到 `_start_child` 被呼叫為止。邊界 A「agent 實際被執行之前」＝到假 agent 行程被執行的第一刻為止。命令在邊界之前就結束的，數到命令結束。
- 「基本前置」＝目標是這台已同步過的 chunks 型 session：索引與鏡像都有、`session.md` 與每一段 raw 的 md5 與 fake Drive 相同、整份 raw 已在鏡像；未標記；不在 outbox（三種形狀）與刪除佇列；沒有待補索引標記；沒有 pending 記錄；索引已 ready；設定檔裡已有目前資料夾名的根目錄 ID（v6）；`last-sync` 過期；沒有背景 uploader 在跑。

| 編號 | 層 | 輸入 | 輸出或錯誤 |
|---|---|---|---|
| C-1 | cli | 基本前置，`continue <id>`；另各跑一次 `--fork`、`--headless` | 邊界 P 之前：完整列表 0、目標單查恰 1、下載 0；`_start_child` 被呼叫；`last-sync` 與呼叫前相同 |
| C-2 | cli | 基本前置，真的起假 agent | 邊界 A 之前：完整列表 0、下載 0、目標單查恰 1 |
| C-3 | cli | 基本前置；`seen_current` 換成記錄用的替身，分別回一份 header、回 `None` | 順序：第一次 `_refuse_cross_agent_source`（本機索引）在 `seen_current` 之前。三個案例分開測——(a) 回一份允許的 header：對**那一份** header 做了 cross-agent 檢查，`_sync_for`／`_refuse_if_gone` 沒被呼叫，`_start_child` 被呼叫，`state["parent"]` 與回傳的 header 相等。(b) 回一份會被拒的 header（索引裡的那一列是允許的）：拒絕、非 0 結束，`_start_child`、`_sync_for`、`_refuse_if_gone` 都沒被呼叫。(c) 回 `None`：依序呼叫 `_sync_for`、`_refuse_cross_agent_source`、`_refuse_if_gone` 各一次 |
| C-4 | cli | 基本前置，但 fake Drive 上的 `session.md` 已是另一版；新版所記的每一段 raw 都在 fake Drive 上、md5 相符、是這個版本讀得懂的格式（`sync` 才會收，不當成未完成的 session）；完整列表成功 | stderr 有「直接查 … 沒有定論（內容與本機不同）…」；邊界 P 之前完整列表 ≥1；`state["parent"]` 是 Drive 的那一版 |
| C-5 | store | 基本前置 | 回傳的 header 等於 `index.row(ulid)` 的 header；對 Drive 的呼叫只有一次目標單查；`list_one` 收到的 `timeout` 等於 `look_timeout()`；沒有說話 |
| C-6 | store | 下列各一：在 outbox；只有 `.old-`；只有 `.done-`；在刪除佇列；有待補索引標記；索引沒有這一列；索引的 md5 是空的；已標「雲端沒有」；鏡像沒有 `session.md`；鏡像的 `session.md` 與索引 md5 不符；（v6，用真的 `Drive`＋fake rclone，不傳 `drive`）設定檔不存在；設定檔有 `folders` 但沒有目前資料夾名；`AGORA_FOLDER_NAME` 設成沒記過的名字；設定檔只有舊格式的 `folder_id`；設定檔是合法 JSON 但不是物件 | 每一種都回 `None`、對 Drive 的呼叫 0（`calls.log` 沒有新的列，含 `mkdir` 與 `lsjson gdrive:`）、不說話；outbox 裡的 `.old-` 沒有被改名；設定的五種另驗：設定檔內容（或不存在）前後相同、`_config_lock` 沒被進入 |
| C-7 | store | 單查的結果（可控的 `list_one` 替身）各一：一般 `StoreError`；逾時的 `StoreError`；`returncode=3`；「directory not found」；空資料夾；有檔但沒有 `session.md`；`session.md` md5 不同；`session.md` md5 是空的；少一段 raw；某一段 raw 的 md5 不同；header 的 raw 是這個版本不讀的格式；（v7）`list_one` 分別丟 `ValueError`、`TypeError`、`KeyError`、`AttributeError`；（v7，真的 `Drive`）rclone 回 0 而輸出不是 JSON | 每一種都回 `None`、說一行對應原因（v7 的五種是「回應讀不懂」）、沒有第二次對 Drive 的呼叫 |
| C-8 | store | 本機讀取失敗各一（替身注入）：`index.row` 丟 `sqlite3.OperationalError`；`md5_file` 丟 `OSError`；`queued_for_trash`／`outbox_folders` 丟 `OSError`；索引那一列的 header 解不開（v7：壞 JSON、NULL、合法 JSON 但不是物件各一）；（v6，不傳 `drive`，其餘基本前置）設定檔不是合法 JSON；設定檔讀取丟 `OSError` | 每一種都回 `None`、說一行「本機狀態讀不到…」、不往上拋；發生在單查之前的，對 Drive 的呼叫 0 |
| C-8b | store | （v7）基本前置；`md5_file`（第 4 步）丟 `TypeError`；另一次在第 6 步丟（單查替身裡換掉） | `TypeError` 往上拋，不是 `None`、沒有說「本機狀態讀不到」 |
| C-9 | store＋cli | 基本前置（保證走到第 5 步；測試先確認同前置下 C-5 成立），`AGORA_LOOK_TIMEOUT_SECONDS=abc` | store：`StoreError` 往上拋，不是 `None`。cli：非 0 結束、`_start_child` 沒被呼叫、完整列表 0 |
| C-10 | store | C-5～C-8 的每一種，傳入已 ready 的 `Index` | (a) 呼叫期間 `Index._tx` 沒被進入、傳入連線的 `total_changes` 不變、沒有建立新的 `Index`；(b) `write_atomic`、`copy_atomic`、`_config_lock` 都沒被進入；`Drive` 的公開方法只有 `known_root` 與 `list_one` 被呼叫（`list_one` 內部經 `_run`、`folder_id` 的直接回傳分支不算）；用真的 `Drive` 的案例另驗 rclone 的 argv 只有那一次目標單查；設定檔與 `config.json.lock` 前後相同（不存在的仍不存在）；(c) `<state>`、鏡像、outbox、刪除佇列、`<cache>/pending-index` 的「相對路徑→(內容雜湊, mtime_ns)」前後相同；(d) `sessions`、`cloud_missing` 兩張表的列前後相同 |
| C-11 | store | 單查回來之後、第 6 步之前（在 `list_one` 替身裡做）各一：另一個連線對目標 `add_missing`；另一個連線把這一列換成另一份 header（md5 同或不同各一）；把目標放進 outbox；放進刪除佇列；建待補索引標記；改掉鏡像的 `session.md` | 每一種都回 `None`；替身做的改動原樣留著（標記還在） |
| C-12 | cli | 基本前置，但鏡像沒有 raw 檔（其餘不變）；**單查之後到 agent 被執行為止 fake Drive 不變** | 邊界 P 之前完整列表 0、下載 0；邊界 A 之前完整列表 0，下載只有這個 session 的 raw 段；agent 啟動時讀到的 raw，md5 等於 `state["parent"]` 所記的 raw md5。（Drive 在這段期間變了的情況走既有 `fetch_raw` 的行為，見 2.5，這條不規定） |
| C-13 | cli | 用既有的寫回流程在這台做一次接續並寫回（`AGORA_UPLOAD=inline`，上傳完成），之後再 `continue` 同一個 id | 第二次的邊界 P 之前：完整列表 0、目標單查 1。**這條證不出來（寫回後 md5 對不上、或目標留在 outbox）就停下回報，不改條件硬過** |
| C-14 | cli | 基本前置下的 `show <id>`、`edit <id>`（假編輯器不改內容）、`merge <id>`、`search` | 各自對 Drive 的完整呼叫序列（argv 列表）與改動前相同；期望序列在 main 上先錄下來寫進測試，前置與假 agent 固定 |
| C-15 | store | （v6）`Drive(paths).known_root()`，設定檔各一：有目前資料夾名的非空字串 ID；`AGORA_FOLDER_NAME` 換名且該名有記；不存在；沒有 `folders`；`folders` 沒有這個名字；值是空字串；`folders` 不是物件；整份不是物件；只有舊格式 `folder_id` | 前兩種回那個 ID，其餘回 `None`；每一種：rclone 呼叫 0、`_config_lock` 沒被進入、設定檔前後相同、`drive.settings` 與呼叫前相等（沒有被 `pop`／`setdefault`）。另一條：回非 `None` 之後同一個物件的 `list_one` 只產生一次 rclone 呼叫（目標單查），設定檔不變 |

## 6. 測試策略

- **層級與檔案**：新檔 `tests/unit/test_continue_directed_look.py`，第一行 `import _guard`。`store` 層直接呼叫 `seen_current`（自己建 `Index` 後傳入）；`cli` 層經 `main`／`cmd_continue`。C-2、C-12、C-13 要真的起假 agent，放在既有起假 agent 的那一層（單元或整合由 PM 與實作依現有慣例定）。
- **邊界 P**：把 `cli._start_child` 換成替身，被呼叫時記下當下的 `calls.log` 與收到的 `state`，然後照既有測試的做法結束。
- **邊界 A**：agent 指令指到測試自己的包裝腳本，它被執行的第一步把 `calls.log` 複製成快照，再交給既有的假 agent。背景 uploader 不啟動（前置沒有 outbox）。
- **單查的替身**：fake rclone 給「還在且相同」「內容不同」「資料夾不在」；其餘（逾時、空資料夾、缺段、md5 不符、途中改本機）用注入的 `drive`，其 `list_one` 可控。逾時不真的等。
- **零寫入（C-10）**：攔截寫入入口（`Index._tx`、`write_atomic`、`copy_atomic` 換成會記錄的包裝）＋連線的 `total_changes`＋目錄快照（含 mtime）＋兩張表的列。`index.sqlite` 的 `-wal`／`-shm` 不納入快照（讀取也可能動到，屬 SQLite 自己的檔）。這組觀察能抓到「同內容覆寫」（mtime、攔截）與索引寫入（`_tx`、`total_changes`）；「建了又刪的暫存檔」只靠攔截已知的寫入入口，沒有攔截到的寫法抓不到，由結構審查看程式補。
- **轉紅**：C-1、C-2、C-12、C-13 改動前必紅；C-3～C-11 是新函式與新分支的行為，分支拿掉或改錯時要紅（變異由審查隊員做，門檻 PM 定）；C-14 是迴歸。
- **不驗的**：真機耗時（要本人單次授權，本設計不量）；Drive 單查的最終一致性；`fetch_raw` 在段消失時跟隨新版 manifest 的既有行為（這張單不改它；既有測試是否已涵蓋沒查）。

## 7. PR 切分

一個實作 PR：`store.seen_current`、`Index.row`、`Drive.known_root` ＋ `cmd_continue` 的分支與 cross-agent 判斷式的抽取 ＋ 新測試檔 ＋ README／`docs` 裡描述 `continue` 開啟流程的段落（若有）＋ 主 spec `session-continue` 的條文（J-3；PM 派作者寫，內容要涵蓋命中條件、沒有定論時退回完整同步、2.5 的差異與時間窗，不寫成保證）。本設計、D-42 與總圖在同一個 branch。

## 8. 風險與未決

| 項目 | 說明 | 狀態 |
|---|---|---|
| R-1 | `recover_pending` 在有殘留 pending 記錄時仍做完整列表，那一次開啟不是零列表。重開流程會不會留下 pending 記錄取決於 sidecar 怎麼收掉 agent，沒驗到 | J-2：已另開 #608 |
| R-2 | 沒有定論而且問過 Drive 時，比今天多等一次單查（失敗時最多一個 `AGORA_LOOK_TIMEOUT_SECONDS`） | 接受 |
| R-3 | 命中率取決於第 1 節的推論（寫回上傳完成後，Drive 的 `session.md` 與各段 raw 的 md5 等於本機記的）。不成立時 2.3 第 5 步的比對不過，快路徑不命中、走今天的路徑（沒變快）。C-13 是必要契約，證不出來就停下回報 | 實作驗 |
| R-4 | 重開若緊接在寫回之後、上傳還沒完成，目標還在 outbox → 走今天的路徑。頻率沒驗到 | 實測後若常見，另開單 |
| R-5 | 快路徑不叫 `kick_uploader`；別的 session 若在排隊，這次開啟不會喚起上傳（今天節流內的開啟也不叫）。影響沒驗到 | 實作回報，架構師判 |
| R-6 | 真機上單查一個資料夾的耗時沒有量 | 本人授權才量 |
| R-7 | 單查若回過期結果（最終一致性），快路徑會以本機版開啟；見 2.5「少做的事」2。沒驗到 | 記錄；主 spec 條文要寫到 |
| R-8 | 索引未 ready 或版本不符時，`cmd_continue` 既有的那一次 `Index` 建構會建表或重建（清標記）。這是今天就有的行為、兩條路徑相同；重建後標記不見，快路徑靠單查，今天的路徑靠列表＋單查 | 記錄 |
| R-11 | （v7）`_directed_look` 的其他呼叫端遇到 rclone 回 0 但輸出讀不懂時仍往上拋（既有行為，這張單不改）。是否統一當成「查詢失敗」要看刪除判定各路徑，沒逐一讀 | 已另開 #607 |
| R-10 | （v6）設定裡沒有根目錄 ID（第一次使用、換了 `AGORA_FOLDER_NAME`、設定檔被移除）時快路徑不命中，走今天的路徑。這台同步過目標 session 而設定卻沒有 ID 的情況多常見，沒驗到。`migrate` 裡有一處同樣的查法（直接讀 `drive.settings`），這張單不改它 | 記錄 |
| R-9 | SQLite 讀取在 WAL 模式下可能更新 `-shm`；不視為快路徑的寫入（C-10 排除） | 記錄 |

### 判斷點（PM 已裁）

- **J-1　單查沒有定論時**：A 退回今天的完整路徑（**已裁**）。理由：退回的就是今天的程式原樣，包含它在列表失敗時以本機版開啟的既有行為；a2 不新增也不移除這個行為。B（直接用本機版開）、C（確認不了就拒絕）都改變既有行為，不採。
- **J-2　`recover_pending` 的完整列表**：另開單（**已裁**；#608）。
- **J-3　主 spec 加條文**：加（**已裁**），PM 派作者在實作 PR 寫。
- **J-4　本機已標「雲端沒有」**：不單查，走今天的路徑（**已裁**）。沒採的：單查看到就清標記（要改主 spec）；單查看到但保留標記並提示（多一種訊息）。

## 9. 架構清單（給非作者審查者）

1. 模組切割（2.2）：`seen_current` 用到的每個函式是否都不寫入；`cli` 有沒有長出刪除判定。
2. 介面（2.3）：各步（含 v6 的 4a 與 `Drive.known_root`）與四類回 `None` 的處理是否窮盡；回傳的 header 是否就是之後唯一使用的那一份。
3. 依賴方向（2.4）：沒有新邊、沒有環。
4. SOLID（第 3 節）。
5. 2.5 的每一句是否有程式依據（含 raw 取得沿用 `fetch_raw` 的那一段）、有沒有殘留的絕對句；與 Q4、#152／#159、V6、D-41、#119 是否一致。
6. 契約（第 5 節）：C-1…C-15 是否可測、是否對得到 2.3 的每一步與每一類失敗。
7. 測試策略（第 6 節）與 PR 切分（第 7 節）。
8. 風險（第 8 節）是否如實；D-42 與總圖是否與本文一致、狀態字樣是否屬實。
