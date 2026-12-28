# `agora import` 分段計時與 `by_source` 全掃（#1023）

- 工單：#1023；依據 MyLinuxPool#3366（量測結果在該單最後三則留言）
- 基準：`78db3924`（§4～§6 的 PR2：`acdbcc03`）；sidecar 讀碼基準：MyLinuxPool `981b03b0b`（下稱 `agora_store.py`、`diag_tail.py`、`subproc.py`）
- 狀態：PR1 已實作、合併；**PR2 已實作**（改案：不建索引，J-4 PM 已同意）；PR2 設計退回兩次後已修（§4.2）。作者 anthropic/claude-sonnet-5-6（架構師，需非作者審查）
- 分兩個 PR：PR1 只做計時；PR2 讓 `by_source`／`sources` 不讀 `body`（§4）。FTS 依 ulid 刪除的全掃不在本單（#1027）

## 0. 判斷點

| 編號 | 判斷 | 理由 |
|---|---|---|
| P-1 | 只有 `import`（含 `--session`）印，且 stderr 不是終端機才印 | 要看它的是擷取 stderr 的呼叫端；人在終端機不需要每個 session 二三十行；`continue` 期間不得在終端機輸出 |
| P-2 | 預設開，不做門檻、不合併行 | 「開始」行在當下不知道會多久，做不了門檻；要靠環境變數開啟就得改 sidecar（見 §3） |
| P-3 | 計時點放在被量的資源旁（鎖、SQL、Drive 呼叫），不在 `cli.py` 外面包一大段 | 被殺時最後一行才指得準 |
| P-4 | PR2 不改索引庫的 schema：不建索引、不加表、不升 `INDEX_VERSION` | 要的資料在 `header` 欄就有（讀不出的列才退回欄位）；記憶體吃緊的機器上任何建置步驟都可能被 480 秒上限砍掉 |

## 1. 階段（PR1）

行號是 `78db3924`。`store` = `src/agora/store.py`，`cli` = `src/agora/cli.py`。

| 階段名 | 起訖位置 | 量什麼 |
|---|---|---|
| `recover` | cli:4634 `recover_pending` 呼叫 | 分派前補存中斷的 continue（可能匯出、寫庫、問 Drive） |
| `index_open` | store:4636-4681 `Index.__init__` 全段 | 開索引（含下面兩項與 `_setup`） |
| `index_lock` | store:4644、4657 的 `flock` | **等** `index.lock` |
| `index_rebuild` | store:4677 `rebuild_from_mirror` | 從 mirror 重建 |
| `db_lock` | store:4772 `_tx` 的 `BEGIN IMMEDIATE`（重建中不印） | **等** SQLite 寫鎖（最多 30 秒） |
| `index_pending` | cli:225 | 補上次沒寫進的索引 |
| `export` | cli:953-959、cli:972、cli:1026-1037 | 讀 agent 的 session、產生閱讀版（同一次可出現兩段） |
| `digest` | cli:967（`is_noop`）、cli:989、cli:1043、cli:1076（`is_noop`） | 算匯出內容的 `raw_digest`（大 raw 要整份算） |
| `by_source` | store:4865-4876 | **可疑 1** |
| `children` | store:4899-4910 | **可疑 2**（讀全部 header） |
| `fts_delete` | store:4476 的 `DELETE FROM fts` | **可疑 3** |
| `compare` | cli:1086-1096 | 變少不覆蓋的比對（解析新舊內容） |
| `drive_raw` | cli:1089 `store.fetch_raw` | **Drive**：抓舊 raw |
| `check_target` | cli:948 | **Drive**：`--session` 的寫前查核 |
| `check_lineage` | cli:962 | **Drive**：`--session` 的來源比對 |
| `session_lock` | store:2313-2324 的取鎖迴圈（只含取鎖） | **等** session 寫鎖 |
| `outbox` | cli:330 `store.stage` | 寫 outbox |
| `mirror` | cli:333 `store.remember` | 複製到 mirror、寫索引 |
| `upload` | cli:339 `_uploaded` 函式內 | 交給背景上傳 |

階段可以巢狀（例如 `mirror` 裡有 `index_open`、`db_lock`、`fts_delete`），時間不可加總。同一個名字可以出現多次。

`--session` 不一定走完全部階段：`check_target`（拒絕在 cli:951-952 返回）→ `export` → `check_lineage`（拒絕在 cli:963-964；空匯出在 cli:960-961 拋錯）→ `digest`（內容與 header 沒變在 cli:967-971 返回，只有 outbox 有待傳時走 `upload`）→ 有寫入才有 `export`（閱讀版）、`session_lock`（鎖內再查拒絕在 cli:981-982 返回）、`outbox`、`mirror`、`upload`。

**怎麼讀 tail**：找沒有配對 `end` 的 `begin`，最內層那個就是停住處。tail 裡的階段都配對時，代表停在兩個階段之間（L-2）。tail 只有最後 5 行，外層階段（`recover`、`index_open`、`mirror`、`upload`）的 `begin` 可能已在視窗外，所以看到內層的 `end` 時，仍可能在外層階段裡。

## 2. 模組、介面、行格式

新葉模組 `src/agora/stage_timing.py`（只依賴標準庫），只管印計時行：

```python
ENV = "AGORA_STAGE_TIMING"            # "0" 關掉
clock = time.monotonic                # 測試注入

@contextmanager
def reporting(wanted: bool): ...      # 開啟條件：wanted 且 ENV != "0" 且 stderr 不是 tty；離開時還原
@contextmanager
def stage(name: str): ...             # 沒開啟時什麼都不做
```

- `cli._main` 以 `reporting(args.action == "import")` 包住分派（含 `recover_pending`）。同一行程裡、屬於這次 `import` 的工作都照印：import 觸發的 `recover`、inline 上傳（`AGORA_UPLOAD=inline`，cli:201-205、351-353）。另起的背景行程（`python -m agora.background`，不經 `cli._main`）與 `continue` 指令不印。不做暫停作用域。
- `cli`、`store` → `stage_timing`；它不 import 任何 agora 模組，不成環。
- `tui.spawn`（tui.py:2268-2281，stderr 併進 stdout 給視窗顯示）的環境加 `AGORA_STAGE_TIMING=0`。
- 行格式（stderr，各一行、立刻 flush）：

```
[agora] stage by_source begin t=1234
[agora] stage by_source end ms=8790
```

`t=` 是從 `reporting` 開始的毫秒，`ms=` 是該階段耗時，都是整數。階段因例外離開也印 `end`。行裡沒有別的內容（沒有 id、標題、路徑、內容）。寫 stderr 失敗（`OSError`／`ValueError`）吞掉，不讓診斷弄壞匯入。

## 3. 對呼叫端的相容（sidecar，唯讀查證）

sidecar 每次只給一個 id：`agora_store.py:496-501`（`--external-session-id external_id`）與 `:633-639`（再加 `--session agora:<key>`）。

| sidecar 做的事 | 位置 | 多這些行的影響 |
|---|---|---|
| 成功（rc 0／3）丟掉 stderr | `agora_store.py` `import_external`、`import_into_session` | 無；也表示成功那次的時間不會留下 |
| 逾時：只留開頭是 `[agora]`／`agora-deadline ` 的行，取最後 5 行、接成一行、超過 480 字**砍尾** | `agora_store.py:526、658`；`diag_tail.py:10-16、86-89` | 這就是要看的輸出，盡力而為（下述） |
| rc≠0：錯誤訊息取最後 500 字 | `agora_store.py:567、696` | 單一 id 時最後的錯誤訊息之後沒有計時行（C-1023-7）；**之前**的警告可能被擠出（下述） |
| 寫回被拒：取最後 8192 字，第一個 `agora-<詞>` 當 marker、最後一行 `{` 開頭的 JSON 當 code | `agora_store.py:293-333、687` | 計時行不含 `agora-<詞>`、不以 `{` 開頭；一次 import 的計時行約 2 KB 以內，窗放得下 |

**保證的範圍**：只保證「單一 id 的一次 `import`」的最後錯誤訊息（含其前一行的 `agora-locked` 等標記）不被計時行蓋過。下面兩種不保證，列為限制（L-7、L-8），不加機制。

- 一次多個 id（cli:881-900）：前面 id 的錯誤後面接著後面 id 的計時行，可能落在 500／8192 字之外。
- `recover` 裡先印的警告（推算）：警告之後至少有 `end recover`、`index_open`、`index_lock`、`index_pending`、`export` 約 9 行、約 340 字（每行約 36～42 字）；完整寫入路徑約 30～45 行、1.1～1.7 KB。500 字的尾端要同時放下警告、這些行與最後的錯誤，只有「警告＋錯誤 ≤ 160 字」才放得下，一般會被擠掉；8192 字放得下。`--session` 路徑的 `recover` 只印通知（`notice_only`），行數相近。

**逾時 tail**：判準是「一般情況下 tail 看得到最後開始的階段；前面有很長的 `[agora]` 警告時可能被砍」（480 字砍尾，砍掉的是最新的部分）。sidecar 把 stderr 與 stdout 依序接起來再濾；`import` 的 stdout 只有 `agora:<ULID>` 行，不符合白名單、會被濾掉（`src/agora` 裡 `[agora]` 開頭的 stdout 只有 `pull／push` 摘要 cli:3982 與 TUI 同步子行程 `sync_child.py:22`，`import` 都不走），所以排在後面的 stdout 不影響。

不用改 sidecar。不採「環境變數開啟」：sidecar 給子行程的是白名單環境（`subproc.py:70-99`），要開啟得改它的原始碼。sidecar 用 `import --session` 做的寫回會印，它的 stderr 是被擷取的。

## 4. `by_source` 只讀 `header`（PR2 定稿）

### 4.1 現場與原因

MyLinuxPool#3366：`index.sqlite` 約 2.7 GB、WAL 約 192 MB；容器 `memory.max` 2 GiB 已頂滿（`oom_kill` 4、memory full avg60 約 12%、io full avg60 約 15%）；匯入多數在 480 秒上限被砍。停在哪一段還不知道（那台還沒有 PR1 的計時）。

`sessions` 的欄位順序是 `ulid, md5, header, body, agent, source_id, created`。讀 `agent`、`source_id` 要先走過 `body` 的 overflow 頁，所以沒索引的 `by_source` 等於把整張表的內容讀一遍。同樣的資料本來就在 `header` 的 `agora.source`，而 `header` 排在 `body` 前面。

實測（假資料 1500 筆、body 100 KB，庫 757 MB，sqlite 3.45.1；量的是行程讀進的位元組 `/proc/self/io` `rchar`，含頁快取命中，不是磁碟時間；每次新連線）：

| 操作 | 讀進 | 暖快取耗時 |
|---|---|---|
| 現行 `by_source` | 153.7 MB（= 整張 `sessions`） | 63 ms |
| 讀全部 `ulid, header`、Python 過濾 | 6.2 MB | 21 ms |
| `CREATE INDEX (agent, source_id, ulid)` | 153.6 MB | 63 ms |
| `DELETE FROM fts WHERE ulid=?` | 150.8 MB（= 整個 `fts_content`） | 76 ms |
| `DELETE FROM fts WHERE rowid=?` | 0.3 MB | 35 ms |

### 4.2 做法

`src/agora/store.py`，只動 `Index`。公開簽名與回傳型別不變，沒有新的模組邊（依賴方向照舊）；SOLID：「一列的來源是什麼」收在一處（SRP），沒有新型別或抽象，OCP／LSP／ISP／DIP 不受影響。

- 一個私有產生器讀 `SELECT ulid, CAST(header AS BLOB) FROM sessions WHERE ulid NOT IN (SELECT ulid FROM cloud_missing)`（不加 `ORDER BY`，照表的順序讀），每列回 `(ulid, agent, source_id)`：
  - **以 header 為準**：`header` 嚴格 `decode("utf-8")` 成字串後才 `json.loads`（直接餵 bytes 會自動認 UTF-16／32 與 BOM；帶 BOM 因此算讀不出）；頂層是物件才 `h.upgrade`，再取 `agora.source`。缺 `agora` 或缺 `source`＝沒有來源。
  - **值**：字串照用（含空字串）；整數轉字串；其他型別（`null`、布林、浮點、`NaN`、清單、物件）與缺欄一律是 `None`，不用 `str()` 硬轉（`bool` 是 `int` 的子類，要先排除）。
  - **讀不出的列**：`header` 是 `NULL`、解碼或解析失敗、頂層不是物件，或 `agora`／`agora.source` **存在但不是物件**（含 `null`、空清單、空字串）。只對這一列 `SELECT agent, source_id FROM sessions WHERE ulid=?`，欄位值原樣用，等於現行行為；不印訊息、不拋錯。`CAST(... AS BLOB)` 讓非 UTF-8 的列在逐列解碼時才失敗，否則整個查詢拋 `OperationalError`。
  - **接哪些錯**：只包住單列的解碼、解析與形狀檢查，接 `(ValueError, RecursionError)`（`ValueError` 涵蓋 `UnicodeDecodeError`、`JSONDecodeError`、過長整數）；`NULL` 與形狀用明確判斷，不靠例外。SQLite 的錯誤（含退路查詢的）不接。
- `by_source(agent, source_id)`：參數是呼叫端實際傳的字串（`agent.name`、命令列或 adapter 給的 id），任一是 `None` 回 `[]`，其他型別不支援；過濾該產生器，ULID 新到舊。`by_source` 階段照舊包住整個讀取。
- `sources()`：同一個產生器分組，任一值是 `None` 的列不分組，每組 ULID 新到舊（`tui.py` 取第一個）。兩者共用一份讀法，結果才不會分岔。
- `h.upgrade` 是必要的：舊形狀的 header 把 `source` 放在頂層（`header()`、`children()` 已經這樣讀）。
- `agent`、`source_id` 兩欄照舊寫入（舊版 agora 讀它們），新版只在讀不出的列拿來用。`_setup`、`_ready`、`_write_row`、呼叫端都不改。
- 過濾放在 Python，不用 SQL `json_extract`：`json.dumps` 可能寫出 `NaN`，SQLite 3.42 以前會讓整個查詢失敗；舊版面還得另寫一個路徑。

**欄位與 header 會不會不一致**（查 git 歷史）：

- 第一版（`a819a7e3`）欄位取 header 頂層 `source`；`0fddb0b5`／`195827da` 起讀檔時 `upgrade`、欄位取 `agora_of(header)`。兩者都早於 `INDEX_VERSION = 2`（`b7722918`），版本不符的庫會丟掉重建。
- 版本 2 的寫入端，欄位與 `header` 出自同一個物件、同一句 `INSERT`；src 歷史上沒有 `UPDATE sessions`；現行產品路徑（`put` 的各呼叫端，與經 `record_pushed` 走 `_record_once` 的那一條）傳入的 header 都先經 `split_document` 升級。`put`、`record_pushed` 本身也收未升級的 dict，介面不保證這件事。
- 所以在**正常產品路徑、受支援的型別（字串、整數）**下，查不到「欄位有、header 沒有」或兩邊不同的成因；這是查現行呼叫端與上面幾個 commit 的結果，不涵蓋外部改寫或任意呼叫端。第一天的舊程式若寫過版本 2 的庫（舊形狀 header＋頂層 `source` 算出的欄位），`upgrade` 後兩邊相同。
- 「header 有、欄位 `NULL`」（舊形狀未升級就寫入）在上述路徑不會產生；若有這種列，新版查得到、現行查不到。**這是有意的修正。**
- 同樣有意的差異：布林、浮點的 `session_id` 現行靠 `TEXT` 欄轉型查得到（`True` 是 `'1'`），新版當成沒有來源。實際寫入端只寫字串。

### 4.3 工單要答的三點

- **建索引要多久、會不會永遠建不成**：建一次等於讀整張 `sessions`，也就是現行一次 `by_source` 的量；期間持 `index.lock` 獨占鎖（沒有上限）與 SQLite 寫鎖，被砍就回捲、下次重來。在現場那種機器上，你擔心的循環成立：`by_source` 跑不完，建索引同樣跑不完。本案沒有建置步驟，所以沒有重建循環、沒有新的持鎖、也沒有建置失敗要處理。原草案的遷移路徑、`SQLITE_BUSY／FULL／IOERR` 分流三點因此不再需要；新庫與既有庫 schema 相同，測試照樣分兩組（C-1023-14）。
- **計時**：不需要新階段。停在查詢時，stderr 是沒有 `end` 的 `[agora] stage by_source begin`。
- **省什麼、不省什麼**：見下。

### 4.4 省得了什麼、省不了什麼

- 省：每次 `by_source` 從讀整張 `sessions`（含全部 `body`）降到讀全部 `header`（每筆約一兩個 4 KB 頁，header 大就多）。一次 `import` 呼叫它一到兩次（`--as-new` 再多一次）。按假資料的比例外推（`sessions` 約占庫的兩成），現場每次約少讀數百 MB；**這是推算**，現場的筆數與各表大小沒有量。
- 讀不出的列另外各讀一次欄位（要走過那一列的 `body`）。
- body 很小（約 4 KB 以下）的庫，逐列解析 JSON 會比現行慢，審查實測 6000 筆約 9 → 18 ms，可接受。
- 不省：等鎖、`export`、`digest`、Drive、`children`（本來就只讀 `header`，不是大讀取）、FTS 依 ulid 刪除。**不保證匯入因此能在 480 秒內完成**；要看那台部署 PR1 後的 tail。

**另開單 #1027（不在本單）**：`_write_row` 更新既有 session 與 `drop` 的 `DELETE FROM fts WHERE ulid=?` 會讀整個 `fts_content`（上表 150.8 MB，依 rowid 只要 0.3 MB）。`sync` 下載到每一筆有更新的 session 都做一次，N 筆就讀 N 遍；按比例推算現場一遍約 0.5 GB，可能比 `by_source` 更重（推論，看 `fts_delete` 階段出現次數即可證實）。方向：另存 `ulid → fts rowid` 對照表，只在寫入時填（沒有建置步驟）；用之前核對 `SELECT ulid FROM fts WHERE rowid=?` 相符，不符或沒有就走現行全掃，舊版 agora 寫過也不會刪錯。

## 5. 契約與測試

計時行指 §2 的格式。測試用假時鐘（換 `stage_timing.clock`）與假 stderr，不靠牆鐘。

| 契約 | 內容 | 測試（改壞方式） |
|---|---|---|
| C-1023-1 | 只有 `import`、stderr 非 tty、`AGORA_STAGE_TIMING`≠`0` 時有計時行；import 內的 inline 上傳與 `recover` 照印，背景行程入口與 `continue` 不印；指令結束後關閉 | T-1：四種情況與事後呼叫；inline 上傳、import 觸發的 `recover` 有行；`agora.background` 入口、`continue`（含其 `recover`）沒有（拿掉任一條件、不還原、或在上傳時暫停） |
| C-1023-2 | 格式如 §2；例外離開也有 `end` | T-2：假時鐘比整行（`end` 移出 `finally`） |
| C-1023-3 | 階段本體開始時，`begin` 行已寫出並 flush | T-3：假流記下每次 flush 時的內容，本體內檢查 `begin` 行在已 flush 的部分（拿掉 `flush=True`） |
| C-1023-4 | `by_source`、`children`、`fts_delete` 各自有階段 | T-4：改內容後重匯入，三名都出現（拿掉任一個） |
| C-1023-5 | 等鎖（`index_lock`、`db_lock`、`session_lock`）與 Drive（`check_target`、`check_lineage`、`drive_raw`）分開，且量到的就是那個操作；`session_lock` 只含取鎖 | T-5：在假鎖／假 Drive／假 SQL 的操作本體內看到 `begin` 已 flush、返回後有 `end`；取得 session 鎖後、仍持鎖時 `end session_lock` 已出現，含鎖內拒絕與例外（把持鎖區段包進去、把階段移到操作前後） |
| C-1023-6 | §1 其餘階段（含 `digest`、`--session` 的閱讀版 `export`）都有 | T-6：兩條路徑的名稱與次數（拿掉任一個） |
| C-1023-7 | 每條計時行整行符合 `^\[agora\] stage [a-z_]{1,20} begin t=[0-9]+$` 或 `^\[agora\] stage [a-z_]{1,20} end ms=[0-9]+$`；**單一 id** 的 `import` 失敗或 `--session` 拒絕時，最後的錯誤訊息之後沒有計時行、在 stderr 最後 500 字內 | T-7：兩個正規式＋順序，含「階段內先印警告、之後失敗」（行尾加 id；用階段包住 `_report_refusal` 或錯誤列印） |
| C-1023-8 | 寫或 flush 計時行丟 `OSError`／`ValueError` 不影響匯入結果 | T-8：假流對計時行的 write、flush 各丟兩種錯（少吞任一種） |
| C-1023-9 | 重建索引期間沒有逐筆的 `db_lock` 行 | T-9：mirror 放三筆觸發重建（拿掉 `_building` 判斷） |
| C-1023-10 | TUI 起的子行程帶 `AGORA_STAGE_TIMING=0` | T-10：查 `spawn` 的環境（拿掉） |
| C-1023-11 | 開與關時 stdout、結束碼、寫出的內容相同 | T-11：用相同的初始假資料各自獨立跑一次（開、關），比 stdout、結束碼、寫出的內容（ULID 與時間欄位固定或正規化）（計時行改印到 stdout） |
| C-1023-12（PR2） | `by_source`、`sources` 對 `sessions` 只讀 `ulid`、`header` 兩欄；**例外**：讀不出的列才多讀該列的 `agent`、`source_id` | T-12：兩個呼叫**分開**斷言，各用新的 `Index`（新連線），建好之後才 `set_authorizer`、`finally` 裡關掉；資料沒有壞列；只收 `sessions` 的 `SQLITE_READ`（`cloud_missing` 不算），集合等於 `{ulid, header}`（換回舊查詢、多選 `body`，各自轉紅） |
| C-1023-13（PR2） | 字串與整數的 `session_id` 結果與現行 SQL 相同：新到舊、不含 `cloud_missing`、空字串是一個值、缺值不屬任何組、參數 `None` 回 `[]`。有意的差異只有 §4.2 兩項（舊形狀 `NULL` 欄查得到；其他型別當沒有來源）。`sources()` 每組新到舊 | T-13：一張表格。資料經 `put` 寫入（字串、空字串、`None`、無 `source`、整數、同 id 不同 agent、同鍵多筆、`cloud_missing`），期望值用**測試裡照抄的現行 SQL** 查同一個庫；布林、浮點、`NaN` 另斷言不在任何組，且查 `'True'`、`'1'`、`'nan'` 不誤認；手插歷史列：舊形狀欄位相同、舊形狀欄位 `NULL`。插入順序用 ULID 遞增；`by_source` 與 `sources()` 都比明確的期望清單，不只互比（拿掉 `upgrade`、改用 `str()`、不轉整數、不排序、拿掉 `cloud_missing` 條件，各有一例紅） |
| C-1023-14（PR2） | 開既有庫不改它、不重建；新庫與既有庫查詢結果相同 | T-14：既有庫不經 `Index` 建：`sessions`、`fts`、`cloud_missing` 三表照現行 DDL、`journal_mode=WAL`、`user_version=INDEX_VERSION`、資料非空。開庫前後比 `sqlite_master`、版本、所有列，查詢結果對，且 `rebuild_from_mirror` 沒被呼叫；新庫＝`Index(paths)` 後 `put` 同樣內容（加索引或升版本） |
| C-1023-15（PR2） | 一列讀不出的 header 不讓 `by_source`、`sources` 失敗，該列照欄位值判斷；退路查詢只對讀不出的列執行 | T-15：表格：`NULL`、壞 JSON、頂層不是物件、非 UTF-8（UTF-16 編碼的合法 header，其來源**與欄位值不同**）、`agora` 不是物件、`source` 不是物件、過長整數；各驗「照欄位值查得到」「無關的目標照常」「在 `cloud_missing` 就不回」。另一例：一個壞列加多個正常列，用 `set_trace_callback` 記下退路查詢，只出現壞列的主鍵。深層巢狀不測（拿掉退路、拿掉 `CAST`、直接 `json.loads(bytes)`、對每列都走退路，各轉紅） |

## 6. PR 切分

- **PR1**：`stage_timing.py`、`cli`／`store` 的計時點、`tui.spawn` 的環境、C-1023-1～11。實作約 90 行、測試約 220 行。要跑全套測試（`import` 的 stderr 變多行）。
- **PR2**：`store.Index` 的 `by_source`、`sources` 與一個私有讀法，C-1023-12～15。實作約 35 行、測試約 130 行。跑整組單元測試。

## 7. SOLID 與精簡

- SRP：`stage_timing` 只管印計時行，不碰儲存與流程。OCP／LSP／ISP：沒有新的型別階層，介面兩個函式。DIP：高低層都只依賴這個葉模組；時鐘可換。
- 重用：`[agora]` 前綴（sidecar 既有白名單）、既有的 `_ready`／`_setup` 建置路徑。
- 捨棄：寫進 `store.py`（檔案已大，且 `store.stage` 已有別的意思）；`--timing` 旗標（呼叫端要改 argv）；只在結束時印一行總表（被殺就沒有）；環境變數開啟與門檻（P-2、§3）。
- 更小的案（PR1）：只印三個可疑處。沒選：停在別處時看不出來，正是本單要解決的事。
- PR2 重用：`children()` 的讀法（`header`＋`h.upgrade`）。捨棄：欄位索引（原草案；建置即一次全掃、持鎖、可能永遠建不成）；`header` 的 expression index（建置只讀 `header`，但要改 schema、舊版寫入端要跑同一運算式，現在只省最後那幾 MB）；另建 `source` 對照表（舊版 agora 不維護，過期就重複匯入）；把欄位移到 `body` 前（要重建整張表）。

## 8. 限制

- L-1：sidecar 成功時丟掉 stderr；要量慢但成功的那台，得手動 `agora import … 2><檔>`。
- L-2：最後一行是 `end X` 且沒有未配對的 `begin` 時，可能停在沒有階段的程式：分派前的本機目錄掃描與通知（cli:4634 之後）、本機讀取，如 `cas_edit.read_latest`（cli:983、1048、1112）與候選比對、`store.read_cursor`、`_branched`、鎖內改 header 與 `record_raw_written`、`raw_source`、`_auto_header`、`recover` 內嵌階段結束後的本體。
- L-3：完全沒有計時行，在 stderr 非 tty、沒設 `AGORA_STAGE_TIMING=0`、寫入沒失敗的前提下，才代表停在 `recover` 之前（Python 啟動、參數檢查）。
- L-4：Drive 階段內含 rclone 自己的鎖與退避等待，不再細分；`export` 內部也不細分。
- L-5：agent 用 shell 跑 `agora import` 時（非 tty），每個 id 約多二三十行進它的 context。
- L-6：PR2 只量了讀進的位元組與暖快取耗時、假資料；查詢仍隨筆數與 header 大小線性成長。
- L-9：讀不出的列只在 `by_source`、`sources` 有退路。`children`、`search`、`header()` 照舊會拋錯，而更新既有 session 的匯入在內容有變時會呼叫 `children`（`cli._branched`）：壞列今天就擋得住這種匯入，本單不改。
- L-10：退路只處理 `header` 讀不出。欄位本身也無法解碼、或其他 SQLite 錯誤屬於資料庫損壞，照現行方式拋出。
- L-7：一次多個 id 時，前面 id 的錯誤訊息後面會接著別的 id 的計時行，可能不在 sidecar 的 500／8192 字尾端內（sidecar 不這樣呼叫）。
- L-8：`recover` 先印的警告一般會被擠出 500 字尾端（§3）；完整 stderr 仍有。

## 9. PM 已決定（2026-12-28）

- J-1：預設開（非 tty）、`AGORA_STAGE_TIMING=0` 關。
- J-2：人在終端機看不到這些行；要看就接 `2>&1 | cat`。
- J-3（PR2）：建索引失敗不讓指令失敗。（改案後沒有建索引，不再適用。）

- J-4（PR2）：同意改案「不建索引、讀 `header`」，連同 `sources()` 一起改。
- J-5：同意 FTS 依 ulid 刪除的全掃另開單（§4.4），單號 #1027。
- 審查裁定：值只承諾字串與整數；嚴格 UTF-8 解碼、只接 `ValueError`／`RecursionError`；以 header 為準、舊形狀是有意修正；讀不出的列退回欄位。
