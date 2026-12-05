# #682／#683／#684 孿生壓縮前置能力合併設計（修訂版 v3）

基準 `8f6381d1870182b1d6d04d632189937bd057661e`；本設計對應 MyLinuxPool#2249 設計 §9（PR #2253）之 `SessionAdmin` 三項前置能力，依審查意見 `REPORT-682-rev.md`、`REPORT-682-rev2.md` 與 PM 裁定 `RULINGS-682.md`（J-682-1～16）修訂，待非作者再審，不宣稱已實作或已上線。

範圍：為 agora 提供唯讀能力探測（`agora capabilities --json`）與三項供 sidecar 使用的公開介面——不啟動 code agent 的持久化 fork（`agora fork session <id>`，#682，維持雲端缺失拒絕且不改動原 session 內容）、僅隨已持久化對話內容變動的穩定內容指紋（`agora show session <id> --fingerprint` 維持既有 `show` 離線／雲端缺失警告契約，與 `agora search session --json --fingerprint` 的 `content_fingerprint` 欄位，#683）、以及帶期望舊值與同機排他鎖的 tags CAS 設定（`agora edit session <id> --expect-tags`／`--expect-updated-at`，#684，非節流遠端預檢 fail-closed）；實作拆為三個可獨立回歸的 PR（PR 1 含能力探測）。契約 C-1 的範圍與此句相同。

---

## 1. 現況與設計選擇

### 1.1 既有程式基準（讀碼確認）

- **`continue --fork`（`src/agora/cli.py:2255-2295, 2308-2435, 2518-2664`）**：`cli.py:2519-2526` 允許對活著的來源（`store.continuing(paths, ulid)` 為真）執行 `--fork`，但 `_load_for_launch`（`cli.py:2383-2395`）一定呼叫 `agent.start_native(...)` 並由 `subprocess.Popen`（`cli.py:2662`）啟動 code agent；`--headless` 亦啟動 agent（`cli.py:2390-2392`）。`_fork_base`（`cli.py:2255-2275`）僅建立暫定 header，不含 `body`、`raw`、`add_tags` 與落盤。
- **`continue` 寫回路徑（`src/agora/round_child.py:53-76`, `src/agora/cli.py:199-220, 1441-1765`）**：定期寫回在獨立子行程 `round_child.run_round` 執行，呼叫 `cli._write_one`（`cli.py:1554`）→ `_write_target`（`cli.py:1441`，`_resolve` 以 `index.header(ulid)` 讀入 `hdr`，且 `check_drive=True` 時可能呼叫 `store.sync(paths, kick=False, strict=True)`，`cli.py:1489`）→ `_save_continue`（`cli.py:1647`）→ `_save`（`cli.py:250`，`store.stage`＋`store.remember`）；`hdr` 在寫回末段（`cli.py:1750-1752`）每輪皆經 `_with_user(hdr, record.get("header_updates") or {}, add_tags=record.get("add_tags") or [])`（`cli.py:199-220`）疊加 `header_updates`／`add_tags` 與 `role:`→`title` 規則，並以 `_now_iso()` 設 `updated_at`（`cli.py:1738`）。
- **內部 `_fingerprint`（`src/agora/cli.py:1272-1298`）與 `search --json`（`src/agora/cli.py:559-582`）**：`_fingerprint` 僅供 `continue` 定期寫回跳過無變動匯出，對 `claude` 取 `st_size`＋`st_mtime_ns`，對 `agy` 取 DB/WAL move fingerprint，對 `opencode` 與 `codex` 回 `None`。`search --json`（`_search_json_row`，`cli.py:559-582`）無指紋欄位；`show`（`cli.py:3062-3078`）對雲端缺失僅印 stderr 警告、離線走本機鏡像，且不吃 `--json` 或指紋旗標。
- **`edit` 讀改存、`main` 前置檢查與退出碼（`src/agora/cli.py:55-59, 313-319, 393-395, 3014-3043, 3326-3390`）**：`cmd_edit` 於 `_sync_for` 後取 `old = _header_for(...)`，`body = _body_for(...)`（`read_text(encoding="utf-8")`，會將 `\r\n` 正規化為 `\n`），套用 `_with_user`，無任何期待舊值／版本參數與 per-session 寫入鎖；`new == old` 時印警告並 exit 0 不重寫（`cli.py:3032-3035`）；有實質變更時於 `_save` 前呼叫 `store.fetch_raw`（`cli.py:3041`，raw 不在本機時會從 Drive 下載）。`main` 於 `build_parser()` 前分派 `migrate`（`cli.py:3328-3329`），不走 `recover_pending`／`take_notices`／`outbox_count` 列印（`cli.py:3385-3390`），且在執行前拒絕「沒人讀的旗標」（`--add-tag`／`--json`／`--strict`／`--sort`／`--limit`，`cli.py:3360-3377`）。`_refuse_unreadable_raw`（`cli.py:313-318`）將 `StoreError` 轉為 `InputError`，由 `main` 回傳 `EXIT_INPUT (1)`。
- **`store.sync` 離線語意（`src/agora/store.py:3412-3468`）**：預設 `strict=False` 時，Drive 失敗僅印提示並回傳本機 `index`；須同時傳 `strict=True`（與 `strict_missing=True`）才會在 Drive 連線失敗或找不到 `sessions/` 時拋出 `StoreError`。

### 1.2 核心設計取捨

1. **為何 #682 採獨立動作 `agora fork session <id>`，而非 `continue --fork --no-agent`**：`openspec/specs/session-continue/spec.md:19-26` 明確規定 `continue --fork` MUST 啟動 code agent 並寫入「從 … fork」兩輪對話；獨立動作 `fork` 不收 `--agent`、`--dir`、`--headless`、`--sync-period`、`--harness-file`、`--agent-arg`，語意無歧義且與既有 `continue --fork` 互不干擾，兩者透過新模組 `fork_ops.build_fork_header` 共用 header 建立邏輯。
2. **為何 #683 指紋雜湊「已持久化的 `session.md` `body`」，而非直接讀活著的 agent 原生檔或雜湊 `raw`**：
   - `body` 由 `format_reading(agent.turns(raw))` 產生（`agents/base.py:298-334`），已過濾 `mtime`、檔案路徑、匯出時間、`idle` 列等非對話雜訊；`sync`／`pull`／`upload` 均保留 `session.md` 位元組不變，不含 `\r` 的 `body` 經 `edit` 亦保留位元組不變。維持既有 `cli._body_for`（`read_text(encoding="utf-8")`）不變以避免影響 `continue`／`fork`／`edit` 全體呼叫者；若 `body` 原含 `\r\n`／`\r`，第一次 `edit` 會正規化換行並改變指紋（屬 **fail-closed** 方向，sidecar 判定內容變動而放棄壓縮）。只增加 tool 結果或 thinking（被 `format_reading` 排除）的輪次不會改變 `body` 指紋但會改變 `raw`；此為刻意取捨，使 `search --json --fingerprint` 無須下載數百 MB 的 `raw` 即可計算。
   - `session.md` 採單次原子替換寫入，指紋反映**本機已持久化的視野**（優先 `outbox/<ulid>/session.md`，否則 `mirror/<ulid>/session.md`；`outbox` 與 `mirror` 在 `stage` 與 `remember` 之間短暫不同步時優先讀 `outbox`）。活著的 session 未寫回之 agent 記憶體／WAL 尚未進入 `agora` 快照，落後最多一個 `--sync-period`；`agora` 無外部「立即寫回」介面，sidecar 的 `flush`／`settle_sec` 屬對外假設（**未驗**）。跨機使用時，受 `_sync_for` 5 分鐘節流影響，指紋亦反映本機最近一次同步後的快照。
   - 為避免大庫（數千筆 session）執行一般 `search --json` 時觸發全庫讀檔與 SHA256，`content_fingerprint` 僅在明確傳入 `--fingerprint` 旗標時計算（不變更 SQLite `Index` schema，與 §7.2 一致）。
3. **為何 #684 採「鎖外預檢與資源準備＋本機 per-ULID 有逾時 `flock`＋專用退出碼 `EXIT_CAS_CONFLICT = 6`」**：
   - Drive／`rclone` 不具備伺服器端條件寫入（ETag CAS）原語，`Drive._run` 亦無內建逾時；若在鎖內做網路同步或 `store.fetch_raw` 下載，會卡住同機 `continue` 寫回輪（受 `continue_shell._round_timeout` 預設 1800s 限制）與其他 CAS 呼叫。因此**非節流遠端預檢、`continue` 的 `_write_target` resolve（含 `check_drive=True` 同步）、以及 `cmd_edit` 的 `store.fetch_raw` 一律放在鎖外**，進鎖後僅讀本機最新 header 比對並完成本機 `stage`＋`remember`，確保單次持鎖時間有上界。
   - **同機鎖涵蓋範圍、寫回流程與寫者邊界**：同機原子性限縮為「`agora edit`（含 CAS 與一般 `edit`）與 `continue` 寫回（`_write_one`→`_write_target`→`_save_continue`）之間」共用固定 inode 的 `paths.state / "edit-locks" / f"{ulid}.lock"` 排他鎖（帶有限逾時 `AGORA_EDIT_LOCK_TIMEOUT=10.0` 秒）。
     - **寫回流程**：(1) 鎖外執行 `_write_target` resolve（含 `check_drive=True` 的 `store.sync(strict=True)`）；(2) 若 `not is_new`（或 `is_new` 經 `_claim_rescue_entry`／`_wait_inflight_rescue`／`_find_rescue` 收養到既有救援 `hit`），以最終目標 ULID 取 `edit-locks/<target_ulid>.lock`；若確定 mint 全新 `new_ulid`，於產生 `new_ulid` 後對 `edit-locks/<new_ulid>.lock` 取鎖再 `stage`＋`remember`；(3) 進鎖後自本機（`outbox` 優先，其次 `mirror`/`Index`）重讀最新 `hdr` 並驗證目標仍存在（若與鎖外 resolve 結果不一致，放鎖並重 resolve 一次；仍不一致則放棄本輪）。此處「不一致」定義為目標 ULID 不再存在或解析到不同 ULID（header 內容差異不算，靠鎖內重讀吸收）；重 resolve 沿用 `AdoptCollision` 風格回到 `_write_one`（於 `finally` 歸還 claim），不在 `_save_continue` 內遞迴呼叫 `_write_target`；定期輪放棄於下一輪再補，最終寫回（`check_drive=True`）放棄／仍不一致則執行 `_keep_pending` 保留 `pending` 不丟內容；(4) `record["header_updates"]` 與 `record["add_tags"]` **只在該 session 首次寫入（`is_new` 或 `not run.wrote`）時套用**，之後的寫回輪（`not is_new and run.wrote`）不再套用，只覆蓋對話寫回欄位（`agora.source`、`agora.updated_at`、`agora.previous_sources`、`agora.relation`、`generated`、`sources`、空 `description`），**不回寫覆蓋鎖內最新的 `tags` 與 `title`**。
     - **寫回取鎖逾時**：定期輪（`round_child` / `check_drive=False`）取鎖逾時時跳過本輪、**不計入 `run.failures`**；最終寫回（`check_drive=True`）取鎖逾時時保留 `pending`（`_keep_pending` 語意）、不丟棄工作。其他寫者（`import` 重匯入、`pull`／`push`／`delete`、`store._rescue_deleted`）維持既有機制，不取此鎖。
   - **跨機與 `updated_at` 邊界**：預檢使用 `store.sync(paths, throttle=False, kick=False, strict=True, strict_missing=True)`，Drive 不可達或無 `sessions/` 時以 `EXIT_ERROR (2)` fail-closed 拒絕；但因 Drive 無條件寫入且上傳非同步，兩台機器同時通過預檢後仍為 last-writer-wins（跨機鎖留 MLP #2244）。此外，`updated_at` **不是單調版本號**（僅 CAS 路徑同秒 `+1s` 推進，其他寫者仍用牆鐘 `header.now_iso()`，理論上有 ABA 限制），CAS 的真正守衛是 `--expect-tags`，`--expect-updated-at` 僅作輔助。

---

## 2. 契約（C-1 ～ C-14）

- **C-1（範圍）**：為 agora 提供唯讀能力探測（`agora capabilities --json`）與三項供 sidecar 使用的公開介面——不啟動 code agent 的持久化 fork（`agora fork session <id>`，#682，維持雲端缺失拒絕且不改動原 session 內容）、僅隨已持久化對話內容變動的穩定內容指紋（`agora show session <id> --fingerprint` 維持既有 `show` 離線／雲端缺失警告契約，與 `agora search session --json --fingerprint` 的 `content_fingerprint` 欄位，#683）、以及帶期望舊值與同機排他鎖的 tags CAS 設定（`agora edit session <id> --expect-tags`／`--expect-updated-at`，#684，非節流遠端預檢 fail-closed）；實作拆為三個可獨立回歸的 PR（PR 1 含能力探測）。

### 2.1 唯讀能力探測（`agora capabilities --json`）

- **C-0（無副作用離線探測）**：`agora capabilities --json` MUST 與 `migrate` 同樣於 `main` 中在 `build_parser()` 與 `recover_pending`／`take_notices`／`outbox_count` 列印前分派，為純唯讀、離線可答、不呼叫 `store.sync`／`kick_uploader`／網路與磁碟寫入（`stderr` 無 outbox／notice 輸出），退出碼 `0`，stdout 輸出單一 JSON 物件：
  - `schema_version`: `1`
  - `capabilities`: `{"version": <int>, "fingerprint_stable": bool, "live_fork_no_spawn": bool, "set_tags_atomic_cas": bool}`（`version` 隨能力上線遞增：`1`→`2`→`3`）
  - `cli`: `{"fork_command": bool, "show_fingerprint_flag": bool, "search_fingerprint_flag": bool, "edit_expect_flags": bool, "cas_conflict_exit_code": 6}`
  - 各布林值與 `capabilities.version` 為**宣告式常數**，於對應功能接線完成的同一個 PR commit 同步更新（PR 1：`version=1`、`fingerprint_stable=true`、`show_fingerprint_flag=true`、`search_fingerprint_flag=true`；PR 2：`version=2`、`live_fork_no_spawn=true`、`fork_command=true`；PR 3：`version=3`、`set_tags_atomic_cas=true`、`edit_expect_flags=true`），並以行為測試鎖住「旗標 `true` ⇔ 該功能實際可用」（移除對應接線或寫回鎖時，對應行為測試轉紅）。

### 2.2 #682：不起 agent 的持久化 fork（`agora fork session <id>`）

- **C-2（不啟動 agent 與原 session 內容不變）**：`agora fork session <id> [--header-file F] [--header K=V]... [--add-tag TAG]...` MUST 複製來源 session A 產生新 ULID 之 session B（含新 `id`、header、`body` 與 `raw`），MUST NOT 啟動任何 code agent 子行程（不呼叫 `start_native` 或 agent `subprocess.Popen`；背景上傳者 `background.start` 之 `Popen` 排除在外，測試於 `AGORA_UPLOAD=inline` 下可驗證無額外 `Popen`），且 MUST NOT 修改 A 的內容（`session.md`、`raw` 內容、`updated_at`、`outbox/<A>` 或 `pending/<A>.json`；`_sync_for` 與 `ensure_raw_file` 對 `mirror/<A>` 的唯讀快取補抓排除在內容變更斷言外）。成功時 stdout 印一行 `agora:<B_ulid>`，退出碼為 `0`（已啟動上傳或 inline 上傳完成）或 `EXIT_IN_OUTBOX (3)`（已存於本機 outbox 與 mirror 但上傳失敗／未啟動）。
- **C-3（活躍來源、一致性快照與有界重試）**：當來源 A 正在本機被 `agora continue` 接續（`store.continuing(paths, A_ulid)` 為真）時，`agora fork session <id>` MUST 允許執行（不回 `EXIT_LOCKED`）。讀取 A 的快照時 MUST 從單一次原子讀取的 `session.md`（優先 `outbox/<A>/session.md`，若 `FileNotFoundError` 則讀 `mirror/<A>/session.md`）同時取得 `header` 與 `body`；若 `header` 含有 `agora.raw`，MUST 依 `outbox/<A>/<raw_name>` → `mirror/<A>/<raw_name>` → `store.ensure_raw_file` 順序取得 `raw`，並驗證其 `md5` 與 `size` 與該份 `header.agora.raw` 完全相符。當 A 處於 `continuing` 且因寫回換新 `raw` 並清理舊 `raw`（`_stale_raw_files`）導致 `FileNotFoundError` 或 `md5`/`size` 不符時，MUST 重讀 `session.md` 並重取 `raw` 最多 `N = 3` 次；重試後仍不符則以 `EXIT_ERROR (2)` 拒絕且不寫入 B。當 A 不處於 `continuing` 但存在未鎖定的 `pending/<A>.json` 時，MUST 依 `_refuse_unsaved` 拒絕。
- **C-4（雲端缺失、不支援選項與壞狀態拒絕）**：`agora fork` 執行前 MUST 檢查來源存在性（`_sync_for`＋`_refuse_if_gone`）；來源未知、已標記 `cloud_missing` 或 Drive 缺失時 MUST 以 `EXIT_INPUT (1)` 拒絕且不建立 B。來源 `raw` 為不支援的舊格式（`_refuse_unreadable_raw` 拋 `InputError`）時 MUST 以 `EXIT_INPUT (1)` 拒絕；`raw` 檔案損壞或讀寫 `StoreError` 則回 `EXIT_ERROR (2)`。傳入 `continue` 專用旗標（`--agent`、`--dir`、`--headless`、`--headless-port`、`--sync-period`、`--harness-file`、`--agent-arg`、`--`）或多個 id 時 MUST 在同步與寫入前以 `EXIT_INPUT (1)` 拒絕。
- **C-5（B 的 header、tags、relation 與共用建置器）**：B 的 header MUST 經 `fork_ops.build_fork_header`（`continue --fork` 也直接呼叫，不重寫兩份）產生：`agora.relation = "fork"`、`agora.parents = [{"id": source_id, "raw_md5": parent_md5}]`、新 `created_at == updated_at`、複製使用者欄位（`merge` 來源依既有規則捨棄 `status`）、套用 `--header-file`／`--header` 與 `--add-tag`（含 `#595` 新增有效 `role:` 時設定 `title`）。若 A 具 `agora.source.agent`，B 的 `agora.source` MUST 僅保留 `{"agent": <agent>}`（**不複製 `session_id`**，以免撞入 `Index.by_source` 或被 `continue` 重用 A 的 `session_id`）。`body` 原樣複製 A 的 `body`（不附加 agent 對話輪）。崩潰於 `stage`／`remember` 途中由既有 `#640` outbox 恢復與 `PENDING_INDEX` 機制處理。

### 2.3 #683：穩定內容指紋

- **C-6（指紋計算與穩定性）**：已持久化對話內容的指紋定義為 `f"sha256:{hashlib.sha256(body.encode('utf-8')).hexdigest()}"`，其中 `body` 為自同一份 `session.md` 經 `header.split_document` 拆出的對話本文。指紋讀取 `session.md` 時 MUST 以二進位讀取（`read_bytes().decode("utf-8")`）。對所有**不經 `edit` 重寫**的操作（背景 `sync`、背景上傳、`agora pull`／`agora push`、檔案系統 `mtime` 變動），以及**不含 `\r` 之 `body` 經 `agora edit` 變更 `tags`／`title`／`description`／任何 header 欄位（含 `updated_at`）**，指紋均 MUST 保持不變。維持 `cli._body_for`（`read_text(encoding="utf-8")`）不變：若 `body` 原本含 `\r\n`／`\r`，第一次 `agora edit` 重寫會將換行正規化為 `\n` 而改變 `body` 位元組與指紋（屬 fail-closed 方向，sidecar 視為內容變動而放棄壓縮；之後再次 `edit` 則穩定不變）。僅當 `body` 位元組實質改變（新對話輪寫回、重新匯入含新對話或前述含 `\r` 首次 `edit` 正規化）時，指紋 MUST 改變。
- **C-7（Agent 種類支援與 unknown 拒絕）**：指紋計算 MUST 檢查 `header` 版本（`agora.header == 2`）與來源種類：支援 `agora.source.agent` 為 `claude`、`opencode`、`agy`、`codex` 之一，或 `agora.relation == "merge"`。當 `agora.header != 2`、非 merge 且 `agora.source.agent` 缺失或不在上述四種集合內（例如 `unknown`、未來新 agent，或由 `merge` fork 出來且無 `source.agent` 之 session）時，函式 MUST 回傳 `None`（fail-closed，絕不猜測雜湊）：
  - `agora show session <id> --fingerprint` MUST 以 `EXIT_INPUT (1)` 拒絕並輸出明確不支援訊息至 stderr，stdout 為空；
  - `agora search session --json --fingerprint` 在該筆列之 `content_fingerprint` 欄位 MUST 回傳 JSON `null`（不中斷整份列表輸出）。
- **C-8（公開介面與活躍 session 一致性）**：
  - `--fingerprint` 旗標於 `main` 前置檢查僅開放給 `show` 與 `search`，且 `search --fingerprint` MUST 同時傳入 `--json`；其他動作傳入 `--fingerprint` 或 `search --fingerprint` 未帶 `--json` 時 MUST 以 `EXIT_INPUT (1)` 拒絕。
  - `agora show session <id> --fingerprint`（與 `--raw` 互斥，同傳則 `EXIT_INPUT (1)`）依 `_sync_for`（離線走本機鏡像、雲端缺失於 stderr 警告但不拒絕，維持既有 `show` 契約）與 `session.md` 讀取（優先 `outbox/<ulid>/session.md`，再讀 `mirror/<ulid>/session.md`；若 `session.md` 缺或毀損則 `EXIT_ERROR (2)`），成功時 stdout 僅印一行 `sha256:<64位小寫hex>` 並 exit 0；未知 id 則 `EXIT_INPUT (1)`。
  - `agora search session --json --fingerprint` 在每列新增 `"content_fingerprint": str | None`（未傳 `--fingerprint` 時不讀檔算雜湊亦不新增該鍵，維持一般 `search --json` 效能與既有輸出）。
  - 來源處於 `continuing` 且寫回中時，因 `outbox`/`mirror` 的 `session.md` 皆以原子替換寫入，指紋讀取端只會讀到寫回前或寫回後的完整 `session.md`，不會讀到半寫檔；未寫回至 `agora` 的 agent 原生緩衝不納入指紋（見 §1.2）。

### 2.4 #684：帶期望值的 tags CAS 設定並推進 `updated_at`

- **C-9（CAS 參數與互斥檢查）**：`agora edit session <id>` 新增 `--expect-tags <YAML_OR_JSON_LIST>` 與 `--expect-updated-at <STR>`（僅限 `edit` 動作，其他動作收到以 `EXIT_INPUT (1)` 拒絕）。`--expect-tags` MUST 解析為字串列表（`list[str]`），否則 `EXIT_INPUT (1)`。若傳入任一 `--expect-*` 旗標但未同時提供 `--header`／`--header-file`／`--add-tag`（欲進入 `$EDITOR`），MUST 以 `EXIT_INPUT (1)` 拒絕。
- **C-10（鎖外預檢與取 raw、有逾時同機鎖與預期比對）**：帶任一 `--expect-*` 旗標執行 `agora edit` 時，MUST 依以下順序執行：
  1. **鎖外預檢同步與取 `raw`**：若本機無待上傳版本（`ulid not in store.waiting_ulids(paths)`），MUST 在鎖外執行 `store.sync(paths, throttle=False, kick=False, strict=True, strict_missing=True)`；若 Drive 無法連線、無 `sessions/` 或拋 `StoreError`，MUST 以 `EXIT_ERROR (2)` fail-closed 拒絕且不修改本機、不啟動背景上傳。若 `old` 含 `agora.raw`，`store.fetch_raw(...)` 亦 MUST 在鎖外完成（避免 Drive 下載卡住鎖）。
  2. **取得有逾時之同機排他鎖**：取得 `paths.state / "edit-locks" / f"{ulid}.lock"`（固定 inode，`fcntl.flock(..., LOCK_EX | LOCK_NB)` 輪詢重試至逾時，預設 `AGORA_EDIT_LOCK_TIMEOUT=10.0` 秒）；若逾時仍無法取得鎖，MUST 結束並回傳 `EXIT_ERROR (2)`（stderr 印出逾時訊息）。`continue` 寫回（`_write_one`→`_write_target`→`_save_continue`）MUST 在鎖外完成 `_write_target` resolve（含 `check_drive=True` 之 `store.sync(strict=True)`），再對結果 ULID（`not is_new`、或 `is_new` 收養既有救援 `hit`、或 mint 新 `new_ulid` 後）取得同一把鎖；鎖內重讀最新 `hdr`（若發現與鎖外 resolve 不一致則放鎖重 resolve 一次，仍不一致則放棄本輪）並持鎖至 `stage`＋`remember` 完成。此處「不一致」＝目標 ULID 不再存在或解析到不同 ULID（header 內容差異不算，靠鎖內重讀吸收）；重 resolve 沿用 `AdoptCollision` 風格（回到 `_write_one`，`finally` 歸還 claim），不在 `_save_continue` 內遞迴呼叫 `_write_target`；定期輪放棄於下一輪再補，最終寫回（`check_drive=True`）放棄／仍不一致則以 `_keep_pending` 保留 `pending` 不丟內容。寫回定期輪取鎖逾時則跳過本輪（不計 `run.failures`）；最終寫回取鎖逾時則保留 `pending`（`_keep_pending` 語意）。
  3. **鎖內本機核對**：檢查 `_refuse_if_gone`（雲端缺失則 `EXIT_INPUT (1)`），並自 `outbox/<ulid>/session.md`（若存在）或 `mirror/<ulid>/session.md`／`Index` 讀取當前最新 `old` header。
  4. **正規化預期比對**：若給定 `--expect-tags`，將 `old.get("tags")` 依 `header.LIST_KEYS` 規則正規化（`None` → `[]`、單一 `str` → `[val]`、`list` → `list(val)`）後比對 `== expect_tags`；若給定 `--expect-updated-at`，比對 `agora_of(old).get("updated_at") == expect_updated_at`。任一不符 MUST 不做任何寫入、釋放鎖、於 stderr 首行印 `agora-cas-conflict <agora_id>` 及原因，並以 `EXIT_CAS_CONFLICT (6)` 退出。
- **C-11（成功推進 `updated_at` 與無變更不推進）**：期望值符合且套用 `--header`／`--add-tag` 後 `new != old` 時，MUST 計算單調遞增的 `updated_at`（若 `header.now_iso()` 大於 `old.agora.updated_at` 則取 `header.now_iso()`，否則將 `old.agora.updated_at` 解析後加 1 秒格式化為 `%Y-%m-%dT%H:%M:%SZ`），並於同一個鎖內完成 `stage`＋`remember`（`_save(..., update=True)` 之前置步驟），釋放鎖後啟動背景上傳；成功時 stdout 印 `agora:<ulid>`，exit `0`（或 uploader 失敗時 `EXIT_IN_OUTBOX (3)`）。若 `new == old`（實際 tags／欄位未變），釋放鎖、不改檔、不推進 `updated_at`，exit `0`。
- **C-12（與一般 `edit`、寫回及跨機衝突之語意）**：不帶 `--expect-*` 的 `agora edit`（含 `--add-tag`、`--header`、`$EDITOR`）亦於鎖外完成 `store.fetch_raw` 後，在寫入階段取得同一把 per-ULID `edit-locks/{ulid}.lock`（進入 `$EDITOR` 前不持鎖，存檔後持鎖重檢並寫入），使一般 `edit`、CAS `edit` 與 `continue` 寫回在同機上序列化；其餘既有行為（不強制離線拒絕）保留。`continue` 寫回僅於首次寫入（`is_new` 或 `not run.wrote`）套用 `record["header_updates"]`／`record["add_tags"]`（`continue --add-tag` 在首次寫回之前尚未寫進 header；此窗口約一個 sync-period 內的 CAS 不受保護）；後續寫回輪持鎖重讀 `old` 後僅更新對話寫回欄位，**不再套用 `header_updates`／`add_tags`，不覆蓋鎖內最新的 `tags` 與 `title`**。跨機方面：無本地待上傳時，非節流同步可偵測他機已上傳至 Drive 的變更並回 `EXIT_CAS_CONFLICT (6)`；兩台同時通過預檢仍為 last-writer-wins（跨機鎖留 MLP #2244）。

### 2.5 模組邊界、PR 切分與測試原則

- **C-13（新模組與相依方向）**：新邏輯放在 `src/agora/fingerprint.py`、`src/agora/fork_ops.py`、`src/agora/cas_edit.py`；相依方向為 `cli.py → {fingerprint, fork_ops, cas_edit} → {store, header, errors}`，禁止反向 import `cli.py`。
- **C-14（獨立 PR 與驗證要求）**：實作分為三個獨立 PR（PR 1: #683＋`capabilities`、PR 2: #682、PR 3: #684），每個 PR 各自包含單元測試、契約對應測試與既有受影響測試更新（不得弱化原斷言）；並發／交錯測試使用可控假時鐘（`AGORA_NOW`）、環境變數閘控之具名測試屏障鉤子（無環境變數時零成本；不使用 `store._fault` 充當同步鉤子）與行程同步事件，不使用 `sleep`（測試逾時可用 `AGORA_EDIT_LOCK_TIMEOUT=0` 立即失敗）。

---

## 3. 對外介面清單（唯一完整處）

| 介面 | 參數／欄位 | 成功輸出（stdout） | 退出碼語意 |
|---|---|---|---|
| `agora capabilities --json` | `--json`（純唯讀離線探測） | 單一 JSON 物件（`schema_version`、`capabilities`、`cli`） | `0` 成功 |
| `agora fork session <id>` | `--header-file F`、`--header K=V`、`--add-tag TAG`（不收 `continue` 專用旗標） | `agora:<new_ulid>`（單行） | `0` 成功啟動上傳；`1` 輸入／雲端無來源／不支援旗標／舊格式 raw；`2` 讀寫或 raw 內容損壞；`3` 已存 outbox 但上傳失敗 |
| `agora show session <id> --fingerprint` | `--fingerprint`（與 `--raw` 互斥） | `sha256:<64-hex>`（單行） | `0` 成功（離線走鏡像，雲端缺失僅 stderr 警告）；`1` 未知 id／unknown agent／不支援 header 版本／參數互斥；`2` session.md 缺或毀損 |
| `agora search session --json --fingerprint` | `--fingerprint`（僅於傳入時計算） | JSON 陣列每物件新增 `"content_fingerprint": "sha256:..." \| null` | 同既有 `search --json`（`0` / `1` / `2`）；單筆為 unknown／不支援版本時該列為 `null` |
| `agora edit session <id>` CAS 旗標 | `--expect-tags <YAML/JSON list[str]>`、`--expect-updated-at <str>`（須搭配 `--header`／`--header-file`／`--add-tag`） | `agora:<ulid>`（單行） | `0` 成功或欄位未變（未變時不推 `updated_at`）；`1` 參數錯誤／缺變更／雲端無此 id；`2` CAS 預檢連線失敗／無 `sessions/`／鎖逾時／讀寫錯；`3` 本地寫好但上傳失敗；`6`（`EXIT_CAS_CONFLICT`，stderr 首行 `agora-cas-conflict <agora_id>`）期望值不符 |

---

## 4. 給 sidecar（`SessionAdmin`）的最小使用說明

對應 MyLinuxPool#2249 設計 §9（含探測要求）：

0. **能力探測（不得硬編碼 `True`）**：
   - sidecar 啟動或探測時呼叫 `agora capabilities --json`（離線、無副作用），讀取 `capabilities.version`（整數）及 `capabilities.fingerprint_stable`、`capabilities.live_fork_no_spawn`、`capabilities.set_tags_atomic_cas`；任一不為 `true` 或指令不支援即回 unknown／停用對應能力。
1. **`fingerprint_stable`**：
   - 單筆查詢：`agora show session <id> --fingerprint` → exit `0` 取 stdout 單行 `sha256:...`（反映本機已持久化快照）。
   - 批次查詢：`agora search session --json --fingerprint` → 讀每列 `row["content_fingerprint"]`。
   - **Fail-closed**：若 `show --fingerprint` 回傳非 `0`（含 exit `1` 表示 unknown agent／merge-fork）或 `search --json --fingerprint` 該列為 `null`／缺鍵，sidecar 必須視為不支援／未知（拒絕切換，回 `503 twin_unavailable`）。
2. **`live_fork_no_spawn`**：
   - 呼叫 `agora fork session <id> --add-tag role:<temp_id>`（或 `--header`）。
   - exit `0` 或 `3`（已安全落盤於本機 outbox/mirror）皆取得 stdout 的 `agora:<new_ulid>`；不啟動任何 agent、原 `<id>` 內容不動。exit `1`／`2` 則中止。
   - **雙重 role tag 過渡期**：B 繼承 A 的既有 `role:` tag 並附加 `role:<temp_id>`，在執行 CAS 換標前，`--filter tags=role:<A_role>` 會同時搜到 A 與 B。
3. **`set_tags_atomic_cas`**：
   - 先從 `search --json`（或已知列表）取得當前 `tags` 與 `updated_at`。
   - 呼叫範例：`agora edit session <id> --expect-tags '["role:coder","env:prod"]' --expect-updated-at '2026-12-05T09:00:00Z' --header 'tags=["role:twin","env:prod"]'`。注意 `--header 'tags=[...]'` 為**整組取代** `tags`，`--add-tag` 則為附加。
   - `--expect-tags` 為真正 CAS 守衛；`--expect-updated-at` 僅為輔助（`updated_at` 非全域單調版本號，其他寫者仍用牆鐘）。
   - exit `0`（或 `3` 本機已提交）表示設定完成（若請求的欄位與現況完全相同則 exit `0` 且**不推進 `updated_at`**，sidecar 不應以 `updated_at` 變化作為唯一成功判據）；exit `6`（`EXIT_CAS_CONFLICT`）表示衝突，**不得重試覆蓋**，應中止並重讀最新狀態；exit `2` 表示遠端預檢不可達或鎖逾時（fail-closed）。
   - **逾時建議**：因非節流 `sync` 呼叫的 `rclone` 無內建逾時，sidecar 呼叫 `agora edit --expect-*` 時應設 subprocess 逾時（建議 30–60 秒）。跨機並發通過預檢時仍為 last-writer-wins。

---

## 5. 模組規劃與 qmetrics 風險評估

目前 `src/agora/cli.py` 為 3,428 行、`src/agora/store.py` 為 3,826 行，均已偏大；新邏輯全數置於三個新模組，使 `cli.py` 僅保留 CLI 解析與薄接線：

| 檔案 | 性質 | 預計行數（含 docstring） | 職責 |
|---|---|---|---|
| `src/agora/fingerprint.py` | 新增 | ~95–125 行 | `SUPPORTED_AGENTS`、bytes 一致讀 body、`content_fingerprint`、`row_fingerprint`、`session_fingerprint` |
| `src/agora/fork_ops.py` | 新增 | ~150–185 行 | `read_consistent_snapshot`（含 `continuing` 有界重試）、`build_fork_header`（供 `fork` 與 `continue --fork` 共用）、`fork_session` |
| `src/agora/cas_edit.py` | 新增 | ~170–210 行 | `CasConflictError`、`parse_expect_tags`、`normalize_tags`、`session_write_lock`（固定 inode＋有逾時）、`read_latest_header`、`next_updated_at`、`cas_edit_session` |
| `src/agora/cli.py` | 修改 | 淨增 ~110–145 行 | `capabilities --json`（parse 前分派）、`EXIT_CAS_CONFLICT = 6`、`--fingerprint` 前置檢查、`cmd_fork`、直接呼叫 `fork_ops.build_fork_header`、`cmd_show`／`_search_json_row`、`cmd_edit`（`fetch_raw` 鎖外）、`_write_one`／`_save_continue`（鎖外 resolve＋取鎖重讀＋`is_new or not run.wrote` 首次套用＋逾時跳過／`_keep_pending`）、`ADD_TAG_ACTIONS` help 字串 |
| `src/agora/store.py` | 修改 | 0–15 行 | 視需要暴露單純 helper 與環境變數閘控測試屏障鉤子（無環境變數時零成本），不新增協調邏輯 |

`search --json --fingerprint` 效能估算：僅在傳入 `--fingerprint` 時逐筆讀 `session.md` 計算 SHA256，不修改 SQLite `Index` schema；千筆百 KB 級對話約 100 MB 循序讀檔＋雜湊，一般無 `--fingerprint` 查詢零額外 I/O。

---

## 6. 測試清單（唯一完整處）

所有新測試置於 `tests/unit/`，第一行 `import _guard`，使用 `isolated_home`、假 rclone（`tests/fakes/fake_rclone.py`）、可控假時鐘（`AGORA_NOW`）、環境變數閘控之具名測試屏障鉤子（`AGORA_TEST_HOOK_DIR` 雙檔／FIFO 交握，無環境變數時零成本；不使用 `store._fault` 充當同步鉤子）與行程同步事件（`multiprocessing.Event`／`threading.Event`／barrier），**不使用 `sleep`**：
- **PR 2 注入點**：`fork_ops.read_consistent_snapshot`（讀完 `session.md` 後、讀 `raw` 前）與 `cli._save_continue`（`stage` 與清理舊 raw／`remember` 之間），供 C-3(b) 跨行程協調換新 raw 與刪舊 raw。
- **PR 3 注入點**：`cas_edit.session_write_lock`（取鎖後、寫入前）與 `cli._save_continue`（鎖外 resolve 後／取鎖前，以及 `stage` 與 `remember` 之間），供 C-8、C-10(b)、C-12(c) 跨行程精準交錯。

### 6.1 契約轉紅測試（每條契約至少一個）

| 契約 | 測試檔案（預計） | 轉紅測試案例（拿掉對應實作即失敗） |
|---|---|---|
| C-0 | `test_fingerprint_683.py`（PR 1，PR 2/3 同步擴充） | `agora capabilities --json` 於 parse 前分派、離線無 sync／無寫檔（`isolated_home` 執行前後目錄樹完全一致、`stderr` 無 outbox／notice 輸出）回 exit `0`；行為測試鎖住 `capabilities.version` 與布林旗標「`true` ⇔ 該功能實際可用」（移除對應接線或寫回鎖即轉紅）。 |
| C-1／C-13 | `test_twin_arch_deps_682.py` | AST 檢查 `fingerprint`／`fork_ops`／`cas_edit` 不 import `agora.cli`。 |
| C-2 | `test_fork_no_spawn_682.py` | 於 `AGORA_UPLOAD=inline` 下對 session A 執行 `agora fork session A`，斷言未呼叫 `start_native`／`Popen`、回傳新 id B、B 的 `body` 與 `raw` 完整、A 的 `session.md`、`raw` 內容、`updated_at` 與 `outbox/<A>` 未變。 |
| C-3 | `test_fork_no_spawn_682.py` | (a) A 持有 `pending/<A>.json` 活鎖時 `fork` 成功；(b) 以 `AGORA_TEST_HOOK_DIR` 屏障鉤子與 `Event` 模擬寫回換新 raw 與刪舊 raw，驗證 `N = 3` 次有界重試成功與超過上限 `md5` 不符時以 `EXIT_ERROR (2)` 拒絕且不留半殘 B；(c) 未鎖定 `pending/<A>.json` 存在時拒絕。 |
| C-4 | `test_fork_no_spawn_682.py` | 雲端沒有（`cloud_missing`／Drive 刪除）以 `EXIT_INPUT (1)` 拒絕；傳 `--agent`／`--headless`／`--dir` 以 `EXIT_INPUT (1)` 拒絕；legacy unreadable raw（`_refuse_unreadable_raw`）以 `EXIT_INPUT (1)` 拒絕；raw 損壞 `StoreError` 以 `EXIT_ERROR (2)` 拒絕。 |
| C-5 | `test_fork_no_spawn_682.py` | 驗證 B 的 `relation=fork`、`parents=[A]`、`agora.source={"agent": ...}` 不含 `session_id`、`--add-tag role:X` 設定 `title=X`、`merge` 來源捨棄 `status`，且 `continue --fork` 共用 `build_fork_header` 結果不回歸。 |
| C-6 | `test_fingerprint_683.py` | (a) 不含 `\r` 之 `body` 依序執行 `sync`、上傳、`pull`、`agora edit --add-tag`、`agora edit --header title=...`、改檔案 `mtime`，斷言指紋完全不變；(b) 含 `\r\n` 之 `body` 經 `sync`／改 `mtime` 指紋不變，第一次 `agora edit` 因 `_body_for` 正規化而改變指紋（之後再次 `edit` 則穩定不變）；(c) 寫入新對話輪後指紋立即改變。 |
| C-7 | `test_fingerprint_683.py` | 參數化測試 `claude`、`opencode`、`agy`、`codex` 與 `merge` 皆回 `sha256:...`；`agora.source.agent="unknown_agent"`、缺少 `agent` 的非 merge（含 merge 的 fork）、`agora.header=99` 時 `show --fingerprint` 回 `EXIT_INPUT (1)`、`search --json --fingerprint` 該列 `content_fingerprint is None`。 |
| C-8 | `test_fingerprint_683.py` | `--fingerprint` 用於非 `show`/`search` 或 `search` 未帶 `--json` 回 `EXIT_INPUT (1)`；`--fingerprint` 與 `--raw` 互斥回 `EXIT_INPUT (1)`；`outbox` 與 `mirror` 同時存在時優先讀 `outbox`；不傳 `--fingerprint` 時 `search --json` 不含 `content_fingerprint`；`continuing` 期間以 `AGORA_TEST_HOOK_DIR` 屏障鉤子協調兩行程交替讀與原子寫入，指紋永遠只對應完整舊版或完整新版，無 `UnicodeDecodeError`／半截雜湊。 |
| C-9 | `test_cas_edit_684.py` | 非 `edit` 動作帶 `--expect-tags` 回 `EXIT_INPUT (1)`；非 list 或含非字串回 `EXIT_INPUT (1)`；帶 `--expect-*` 但無 `--header`/`--add-tag` 回 `EXIT_INPUT (1)`。 |
| C-10 | `test_cas_edit_684.py` | (a) tags（含 `old["tags"]` 為單一字串 `"role:X"` 正規化案例）或 `updated_at` 不符回 `EXIT_CAS_CONFLICT (6)` 且 stderr 首行 `agora-cas-conflict <id>`，原檔與 `updated_at` 未變；(b) `AGORA_NOW`＋兩子行程以 `AGORA_TEST_HOOK_DIR` 屏障鉤子同步同時 CAS 改同一 session，恰 1 勝（exit 0）1 敗（exit 6）；(c) 假 rclone 失敗時一般 `edit` 仍回本機，CAS `edit` 因 `strict=True, strict_missing=True` 回 `EXIT_ERROR (2)`；(d) 鎖被另一行程持有時設 `AGORA_EDIT_LOCK_TIMEOUT=0`：CAS `edit` 立即回 `EXIT_ERROR (2)`，**寫回輪被 CAS 占鎖逾時時定期輪跳過不計失敗、最終寫回保留 pending（`pending_kept=True`）不丟內容**；(e) 最終寫回於鎖內發現目標被刪或解析改變、重 resolve 仍不一致時 `pending_kept=True`。 |
| C-11 | `test_cas_edit_684.py` | `AGORA_NOW` 固定在同一秒連做兩次 CAS edit，第二次 `updated_at` 仍嚴格大於第一次；`new == old` 時不推進 `updated_at` 且不重寫 `outbox`。 |
| C-12 | `test_cas_edit_684.py` | (a) 模擬他機已上傳新 tags 到 fake Drive（本地還在 5 分鐘節流窗內），本機 CAS `edit` 鎖外非節流同步後偵測衝突回 exit 6；(b) 非 CAS `--add-tag` 與 CAS edit 併發時在同機鎖下序列化不遺失更新；(c) **`continue` 寫回（`_write_one`→`_save_continue`）與 CAS `edit` 交錯**：`record` 帶 `add_tags=["role:X"]`，T0 首次寫入後 `run.wrote=True`，T1 CAS 成功換標為 `["role:Y"]`，T2 寫回以 `AGORA_TEST_HOOK_DIR` 交錯進鎖重讀最新 `hdr`，斷言 `tags` 恰為 `["role:Y"]`（不回加 `role:X`）且 `title` 不變；(d) **最終寫回（`check_drive=True`）於假 rclone 以 `Event` 阻塞同步慢時，不占住 `edit-locks/<ulid>.lock`**，另一行程 CAS `edit` 可正常取鎖完成。 |

### 6.2 受影響既有測試（逐一列舉，不得弱化原斷言）

1. `tests/unit/test_search_json.py`（L93-95）：一般 `search --json` 不增鍵故原 `set(row)` 斷言保留；PR 1 新增 `search --json --fingerprint` 驗證案例；`monkeypatch.setitem(cli.ACTIONS, ...)`（L228）保留原樣。
2. `tests/unit/test_edit_add_tag.py`（L98, L104）：PR 2 將 `"fork"` 加入 `ADD_TAG_ACTIONS` 並更新 `cli.py:3264` help 字串為 `"import／continue／fork／edit"`，同步更新 L98 斷言與 L104 檢查，並驗證 `capabilities` 升至 `version=2`／`live_fork_no_spawn=true`。
3. `tests/unit/test_cli_fork.py`、`tests/unit/test_cli_fork_raw.py`、`tests/unit/test_twin_contract.py`：PR 2 將 `continue --fork` 改為直接呼叫 `fork_ops.build_fork_header` 後全數回歸驗證（由前述測試間接保護）。
4. `tests/unit/test_continue_round_child.py`、`tests/unit/test_writes_final.py`、`tests/unit/test_pending_rename_608.py`：PR 3 改變 `continue` 寫回的取鎖與 header 套用規則（`header_updates`／`add_tags` 僅首次寫入套用、持鎖重讀、逾時跳過／`_keep_pending`），三份既有測試須全數通過且不得弱化原斷言。
5. `tests/unit/test_search_sort_limit.py`、`tests/unit/test_cli_sync.py`、`tests/unit/test_cli_more.py`：確認排序、sync 離線與 `EXIT_*` 既有退出碼無回歸。
6. 全量回歸：`uv run pytest tests/unit`、`git diff --check`。

---

## 7. PR 切分、上線與回退、未驗項目

### 7.1 三個獨立 PR 切分

1. **PR 1（`capabilities` 探測＋#683 穩定內容指紋）**：`src/agora/fingerprint.py`、`cli.py`（`capabilities --json` parse 前分派、`version=1`、`--fingerprint` 前置檢查、`show --fingerprint`、`search --json --fingerprint`）、`tests/unit/test_fingerprint_683.py`、更新 `test_search_json.py`。合併後 `main` 不會更糟：只讀查詢，不改寫入或儲存格式。
2. **PR 2（#682 不起 agent fork）**：`src/agora/fork_ops.py`（含 C-3(b) 測試屏障鉤子）、`cli.py`（`fork` 動作、`capabilities` 更新為 `version=2`／`live_fork_no_spawn=true`／`fork_command=true`、`ADD_TAG_ACTIONS` 與 help 字串、直接呼叫 `fork_ops.build_fork_header`、寫回側測試屏障鉤子）、`tests/unit/test_fork_no_spawn_682.py`、更新 `test_edit_add_tag.py` 與 `test_fingerprint_683.py`（`capabilities` 行為鎖定）。合併後 `main` 不會更糟：新增獨立子命令，`continue --fork` 共用建置器且完整回歸。
3. **PR 3（#684 CAS tags 設定與寫回協調）**：`src/agora/cas_edit.py`（含測試屏障鉤子）、`cli.py`（`EXIT_CAS_CONFLICT = 6`、`capabilities` 更新為 `version=3`／`set_tags_atomic_cas=true`／`edit_expect_flags=true`、`--expect-tags`／`--expect-updated-at`、`cmd_edit` `fetch_raw` 鎖外、`_write_one`／`_save_continue` 鎖外 resolve＋取鎖重讀＋僅首次套用 `header_updates`/`add_tags`＋逾時處理與測試屏障鉤子）、`tests/unit/test_cas_edit_684.py`、更新 `test_fingerprint_683.py`（`capabilities` 行為鎖定）。注意：**本 PR 改變寫回的取鎖與 header 套用規則**，須通過 `test_continue_round_child.py`、`test_writes_final.py`、`test_pending_rename_608.py` 與寫回／CAS 交錯測試；**回退＝revert 整個 PR 且 `capabilities` 旗標（`set_tags_atomic_cas`／`edit_expect_flags`）隨之恢復為 `false` 同步下線**。

### 7.2 上線與回退

- **上線順序**：三個 PR 依 PR 1 → PR 2 → PR 3 各自合併後，由 MyLinuxPool 的 `SessionAdmin` adapter 呼叫 `agora capabilities --json` 讀取 `capabilities.version` 與三項布林皆為 `true` 後才啟用 `twin.enabled`；未齊備前維持 fail-closed（`503 twin_unavailable`）。
- **回退**：任一 PR 若上線後發現異常，先在 MLP 側停用或重新探測降級，再於本 repo `git revert` 該 PR（其對應 `capabilities` 旗標與 `version` 同步退回）；因三個功能均不變更 `session.md`／`raw`／SQLite schema 格式，降版後既有資料仍可正常讀取。

### 7.3 仍「未驗」項目

- 本設計尚未實作程式碼，所有 C-0～C-14 轉紅測試與 `uv run pytest tests/unit` 均**未執行**。
- 真實 Google Drive 網路環境下的多機並發 CAS 衝突延遲與 `rclone` 實際計數**未驗**。
- 真實 `claude`／`opencode`／`agy` 活著運行中執行 `agora fork` 與 `show --fingerprint` 的端到端實測、含 `\r\n` 實際經 `edit` 重寫之位元組實測、以及 sidecar `flush`／`settle_sec` 假設均**未驗**。
