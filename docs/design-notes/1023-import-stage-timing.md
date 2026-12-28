# `agora import` 分段計時與 `by_source` 索引（#1023）

- 工單：#1023；依據 MyLinuxPool#3366（目前只有量測指令、沒有結果）
- 基準：`78db3924`；sidecar 讀碼基準：MyLinuxPool `981b03b0b`（下稱 `agora_store.py`、`diag_tail.py`、`subproc.py`）
- 狀態：**設計，未實作**；作者 anthropic/claude-sonnet-5-6（架構師，需非作者審查）。第 1 次退回後已修；J-1～J-3 PM 已同意
- 分兩個 PR：PR1 只做計時；PR2 只做索引（**待 #3366 量測後定稿**，見 §4）。`children` 與 FTS 的全掃不在本單

## 0. 判斷點

| 編號 | 判斷 | 理由 |
|---|---|---|
| P-1 | 只有 `import`（含 `--session`）印，且 stderr 不是終端機才印 | 要看它的是擷取 stderr 的呼叫端；人在終端機不需要每個 session 二三十行；`continue` 期間不得在終端機輸出 |
| P-2 | 預設開，不做門檻、不合併行 | 「開始」行在當下不知道會多久，做不了門檻；要靠環境變數開啟就得改 sidecar（見 §3） |
| P-3 | 計時點放在被量的資源旁（鎖、SQL、Drive 呼叫），不在 `cli.py` 外面包一大段 | 被殺時最後一行才指得準 |
| P-4 | PR2 不升 `INDEX_VERSION` | 升了新舊版 agora 會互相把對方的索引丟掉重建 |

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

## 4. 索引（PR2，待 #3366 量測後定稿）

本節是草案，定稿前必須解決（現在不展開）：

1. 缺索引時 `_ready` 為假，既有 `_setup` 的建表交易（store:4709-4712、4772）會先於獨立的建索引交易執行，忙或磁碟滿時可能在那裡就拋出。「schema 正確、只缺索引」要有自己受同一例外策略保護的遷移路徑（I/O 錯誤的重試／拋出語意不變）；測試：舊版連線持寫鎖時新版開庫，失敗後資料仍可讀寫、下次重試。
2. 依 `sqlite_errorcode` 分 `SQLITE_IOERR` 與 `BUSY`／`FULL`，不能一律吞 `OperationalError`；明定鎖內重查、失敗後的連線與交易狀態、索引一直建不起來時的重試與排隊成本；測試：兩個行程同時遇到缺索引（恰一個建成、資料不掉）、busy／full／IOERR 各一。
3. C-1023-12 的測試要分新庫與既有庫兩組斷言（新庫沒有既有的 `user_version` 與資料列可比）。

- DDL：`CREATE INDEX IF NOT EXISTS sessions_source ON sessions (agent, source_id, ulid)`。
- **既有的庫怎麼建到**：`Index._ready`（store:4755-4762）多要求這個索引存在；缺了就走既有的 `LOCK_EX` → `_setup`，在建表後建索引。`user_version` 不變、不丟表、不重建。
- **建立失敗**：建索引另開一個 `_tx`；`sqlite3.OperationalError`（忙、磁碟滿）只警告、照樣開索引，下次再建（I/O 錯誤照舊往外丟，走 #886 的路）。索引是加速用的，不該讓每個指令失敗。
- **第一次建多久、鎖多久**：實測（假資料、暖快取、sqlite 3.45.1）

| 筆數／body | 庫大小 | 無索引 `by_source` | 建索引 | 有索引 |
|---|---|---|---|---|
| 2000／8 KB | 19 MB | 16 ms | 23 ms | 0.1 ms |
| 2000／128 KB | 254 MB | 107 ms | 115 ms | 0.1 ms |
| 8000／64 KB | 515 MB | 246 ms | 295 ms | 0.1 ms |

  建立約等於一次全掃。冷快取沒量；依 #1023 記錄的冷快取掃描 8.8 秒推論約 10 秒。期間持 `index.lock` 獨占鎖（其他新版行程在開索引處等）與 SQLite 寫鎖（舊版的寫入最多等 30 秒，讀不受影響）。中途被殺會回捲，下次重做。
- **舊版 agora 讀同一個庫**：不會壞。舊版的 `_ready`、`_index_base`、`_record_once` 只看版本與資料表；索引由 SQLite 自動維護。
- **查詢計畫**：`by_source` 的 SQL 抽成常數；測試對同一常數做 `EXPLAIN QUERY PLAN`，要含 `COVERING INDEX sessions_source`（實測無索引時是 `SCAN sessions USING INDEX sqlite_autoindex_sessions_1`）。

`sessions` 表的 `agent`、`source_id` 排在 `body` 之後，沒索引時每列都要走過大欄位，這是 `by_source` 隨內容大小變慢的原因（推論，與上表一致）。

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
| C-1023-12（PR2） | 新庫與既有庫在 `Index(paths)` 後有索引；`user_version` 與資料列不變、不重建 | T-12：先建無索引的庫、mirror 留空（改成升版本，資料列會消失） |
| C-1023-13（PR2） | `by_source` 走覆蓋索引 | T-13：查詢計畫（欄位順序寫錯或拿掉 DDL） |
| C-1023-14（PR2） | 建索引遇非 I/O 的 `OperationalError`：警告、`Index` 可用、下次重試 | T-14：注入錯誤（拿掉 `except`） |

## 6. PR 切分

- **PR1**：`stage_timing.py`、`cli`／`store` 的計時點、`tui.spawn` 的環境、C-1023-1～11。實作約 90 行、測試約 220 行。要跑全套測試（`import` 的 stderr 變多行）。
- **PR2**（待 #3366 量測後定稿）：`store` 的 `_ready`／`_setup`／`by_source` 常數、C-1023-12～14（暫定）。行數定稿時再估。PR1 不依賴它。

## 7. SOLID 與精簡

- SRP：`stage_timing` 只管印計時行，不碰儲存與流程。OCP／LSP／ISP：沒有新的型別階層，介面兩個函式。DIP：高低層都只依賴這個葉模組；時鐘可換。
- 重用：`[agora]` 前綴（sidecar 既有白名單）、既有的 `_ready`／`_setup` 建置路徑。
- 捨棄：寫進 `store.py`（檔案已大，且 `store.stage` 已有別的意思）；`--timing` 旗標（呼叫端要改 argv）；只在結束時印一行總表（被殺就沒有）；環境變數開啟與門檻（P-2、§3）。
- 更小的案：只印三個可疑處。沒選：停在別處時看不出來，正是本單要解決的事。

## 8. 限制

- L-1：sidecar 成功時丟掉 stderr；要量慢但成功的那台，得手動 `agora import … 2><檔>`。
- L-2：最後一行是 `end X` 且沒有未配對的 `begin` 時，可能停在沒有階段的程式：分派前的本機目錄掃描與通知（cli:4634 之後）、本機讀取，如 `cas_edit.read_latest`（cli:983、1048、1112）與候選比對、`store.read_cursor`、`_branched`、鎖內改 header 與 `record_raw_written`、`raw_source`、`_auto_header`、`recover` 內嵌階段結束後的本體。
- L-3：完全沒有計時行，在 stderr 非 tty、沒設 `AGORA_STAGE_TIMING=0`、寫入沒失敗的前提下，才代表停在 `recover` 之前（Python 啟動、參數檢查）。
- L-4：Drive 階段內含 rclone 自己的鎖與退避等待，不再細分；`export` 內部也不細分。
- L-5：agent 用 shell 跑 `agora import` 時（非 tty），每個 id 約多二三十行進它的 context。
- L-6：索引建立時間只量了暖快取。
- L-7：一次多個 id 時，前面 id 的錯誤訊息後面會接著別的 id 的計時行，可能不在 sidecar 的 500／8192 字尾端內（sidecar 不這樣呼叫）。
- L-8：`recover` 先印的警告一般會被擠出 500 字尾端（§3）；完整 stderr 仍有。

## 9. PM 已決定（2026-12-28）

- J-1：預設開（非 tty）、`AGORA_STAGE_TIMING=0` 關。
- J-2：人在終端機看不到這些行；要看就接 `2>&1 | cat`。
- J-3（PR2）：建索引失敗不讓指令失敗。
