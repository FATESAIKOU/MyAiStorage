# #682／#683／#684 孿生壓縮前置能力合併設計（作者提案）

基準 `8f6381d1870182b1d6d04d632189937bd057661e`；本設計對應 MyLinuxPool#2249 設計 §9（PR #2253）之 `SessionAdmin` 三項前置能力，待非作者審查，不宣稱已實作或已上線。

範圍：為 agora 提供三項供 sidecar 使用的公開介面——不啟動 code agent 的持久化 fork（`agora fork session <id>`，#682）、僅隨已持久化對話內容變動的穩定內容指紋（`agora show session <id> --fingerprint` 與 `agora search session --json` 的 `content_fingerprint` 欄位，#683）、以及帶期望舊值與同機排他鎖的 tags CAS 設定（`agora edit session <id> --expect-tags`／`--expect-updated-at`，#684）；三項皆維持既有離線／雲端缺失拒絕契約、不改動原 session（#682／#683），並拆為三個可獨立回歸的實作 PR。契約 C-1 的範圍與此句相同。

---

## 1. 現況與設計選擇

### 1.1 既有程式基準（讀碼確認）

- **`continue --fork`（`src/agora/cli.py:2255-2295, 2308-2435, 2518-2664`）**：`cli.py:2519-2526` 允許對活著的來源（`store.continuing(paths, ulid)` 為真）執行 `--fork`，但 `_load_for_launch`（`cli.py:2383-2395`）一定呼叫 `agent.start_native(...)` 並由 `subprocess.Popen`（`cli.py:2662`）啟動 code agent；`--headless` 亦啟動 agent（`cli.py:2390-2392`）。`_fork_base`（`cli.py:2255-2275`）僅建立暫定 header，不含 `body`、`raw`、`add_tags` 與落盤。
- **內部 `_fingerprint` 與 `search --json`（`src/agora/cli.py:559-582, 1272-1298`）**：`_fingerprint` 僅供 `continue` 定期寫回跳過無變動匯出，對 `claude` 取 `st_size`＋`st_mtime_ns`（只改 mtime 即變），對 `agy` 取 DB/WAL move fingerprint，對 `opencode` 與 `codex` 回 `None`。`search --json`（`cli.py:568-582`）無指紋欄位；`show`（`cli.py:3062-3078`）不吃 `--json` 且無指紋旗標。
- **`edit` 讀改存（`src/agora/cli.py:3014-3043`）**：`_sync_for` 後取 `old = _header_for(...)`，套用 `_with_user`（`--header` 覆蓋後再附加 `--add-tag`），無任何期待舊值／版本參數，亦無 per-session 寫入鎖；有實質變更時以 `_now_iso()`（`%Y-%m-%dT%H:%M:%SZ`，秒級解析度，`cli.py:134`）寫 `updated_at` 並呼叫 `_save`。

### 1.2 核心設計取捨

1. **為何 #682 採獨立動作 `agora fork session <id>`，而非 `continue --fork --no-agent`**：`openspec/specs/session-continue/spec.md:19-26` 明確規定 `continue --fork` MUST 啟動 code agent 並寫入「從 … fork」兩輪對話；獨立動作 `fork` 不收 `--agent`、`--dir`、`--headless`、`--sync-period`、`--harness-file`、`--agent-arg`，語意無歧義且與既有 `continue --fork` 互不干擾，兩者透過新模組 `fork_ops.build_fork_header` 共用 header 建立邏輯。
2. **為何 #683 指紋雜湊「已持久化的 `session.md` `body`」，而非直接讀活著的 agent 原生檔或雜湊 `raw`**：
   - `body` 由 `format_reading(agent.turns(raw))` 產生（`agents/base.py:298-334`），已過濾 `mtime`、檔案路徑、匯出時間、`idle` 列等非對話雜訊；`edit`／`sync`／`pull`／`upload` 均保留 `body` 位元組不變。
   - `sync` 只鏡像 `session.md`，不自動下載可能達數百 MB 的 `raw`；`search --json` 必須能在不觸發全庫 `raw` 下載的前提下計算指紋。
   - 活著的 session 在 `agora` 層已持久化的最新狀態即 `outbox/<ulid>/session.md`（若存在）或 `mirror/<ulid>/session.md`（兩者皆以原子替換寫入）；未寫回的 agent 記憶體／WAL 尚未進入 `agora` 快照，亦不會被 `agora fork` 複製，因此兩者對同一已持久化快照保持一致（未寫回前的等待由 sidecar 的 `flush`／`settle_sec` 負責）。
3. **為何 #684 採「本機 per-ULID `flock`＋非節流雲端預檢＋專用退出碼 `EXIT_CAS_CONFLICT = 6`」**：
   - Drive／`rclone` 不具備伺服器端條件寫入（ETag CAS）原語，且 `agora` 採 `local-first-writes` 背景上傳；本設計**不在 Drive 層虛構跨機線性一致性**，而是區分「同機嚴格原子」與「跨機盡力預檢＋失敗關閉（fail-closed）」。
   - 同機兩寫入者（包含並發 `agora edit` 與 `continue` 定期寫回 `_write_back`）共用固定 inode 的 `paths.state / "edit-locks" / f"{ulid}.lock"` 排他 `flock` 序列化。
   - 帶 `--expect-*` 時不走 5 分鐘 sync 節流，且若無本地待上傳（`outbox`）時必須連上 Drive 核對最新雲端狀態；Drive 無法連線時退出 `EXIT_ERROR (2)` 拒絕寫入，避免離線覆蓋他機已上傳的更新。

---

## 2. 契約（C-1 ～ C-14）

- **C-1（範圍）**：為 agora 提供三項供 sidecar 使用的公開介面——不啟動 code agent 的持久化 fork（`agora fork session <id>`，#682）、僅隨已持久化對話內容變動的穩定內容指紋（`agora show session <id> --fingerprint` 與 `agora search session --json` 的 `content_fingerprint` 欄位，#683）、以及帶期望舊值與同機排他鎖的 tags CAS 設定（`agora edit session <id> --expect-tags`／`--expect-updated-at`，#684）；三項皆維持既有離線／雲端缺失拒絕契約、不改動原 session（#682／#683），並拆為三個可獨立回歸的實作 PR。

### 2.1 #682：不起 agent 的持久化 fork（`agora fork session <id>`）

- **C-2（不啟動 agent 與原 session 不變）**：`agora fork session <id> [--header-file F] [--header K=V]... [--add-tag TAG]...` MUST 複製來源 session A 產生新 ULID 之 session B（含新 `id`、header、`body` 與 `raw`），MUST NOT 啟動任何 code agent 子行程（不呼叫 `start_native` 或 `subprocess.Popen`），且 MUST NOT 修改 A 的 `session.md`、`raw`、`updated_at`、`outbox/<A>`、`mirror/<A>` 或 `pending/<A>.json`。成功時 stdout 印一行 `agora:<B_ulid>`，退出碼為 `0`（已啟動上傳或 inline 上傳完成）或 `EXIT_IN_OUTBOX (3)`（已存於本機 outbox 與 mirror 但上傳失敗／未啟動）。
- **C-3（活躍來源與一致性快照）**：當來源 A 正在本機被 `agora continue` 接續（`store.continuing(paths, A_ulid)` 為真）時，`agora fork session <id>` MUST 允許執行（不回 `EXIT_LOCKED`）。讀取 A 的快照時 MUST 從單一次原子讀取的 `session.md`（優先 `outbox/<A>/session.md`，若恰被上傳者移走而 `FileNotFoundError` 則讀 `mirror/<A>/session.md`）同時取得 `header` 與 `body`；若 `header` 含有 `agora.raw`，MUST 依 `outbox/<A>/<raw_name>` → `mirror/<A>/<raw_name>` → `store.ensure_raw_file` 順序取得 `raw`，並驗證其 `md5` 與 `size` 與該份 `header.agora.raw` 完全相符，不符則以 `EXIT_ERROR (2)` 拒絕且不寫入 B。當 A 不處於 `continuing` 但存在未鎖定的 `pending/<A>.json` 時，MUST 依 `_refuse_unsaved` 拒絕。
- **C-4（雲端缺失、不支援選項與壞狀態拒絕）**：`agora fork` 執行前 MUST 檢查來源存在性（`_sync_for`＋`_refuse_if_gone`）；來源未知、已標記 `cloud_missing` 或 Drive 缺失時 MUST 以 `EXIT_INPUT (1)` 拒絕且不建立 B。來源 `raw` 為不支援的舊格式（`_refuse_unreadable_raw`）時 MUST 以 `EXIT_ERROR (2)` 拒絕。傳入 `continue` 專用旗標（`--agent`、`--dir`、`--headless`、`--headless-port`、`--sync-period`、`--harness-file`、`--agent-arg`、`--`）或多個 id 時 MUST 在同步與寫入前以 `EXIT_INPUT (1)` 拒絕。
- **C-5（B 的 header、tags、relation 與共用 `_fork_base`）**：B 的 header MUST 經 `fork_ops.build_fork_header`（同時供 `cli._fork_base` 呼叫，不重寫兩份）產生：`agora.relation = "fork"`、`agora.parents = [{"id": source_id, "raw_md5": parent_md5}]`、新 `created_at == updated_at`、複製使用者欄位（`merge` 來源依既有規則捨棄 `status`）、套用 `--header-file`／`--header` 與 `--add-tag`（含 `#595` 新增有效 `role:` 時設定 `title`）。若 A 具 `agora.source.agent`，B 的 `agora.source` MUST 僅保留 `{"agent": <agent>}`（**不複製 `session_id`**，以免撞入 `Index.by_source` 或被 `continue` 重用 A 的 `session_id`）。`body` 原樣複製 A 的 `body`（不附加 agent 對話輪）。崩潰於 `stage`／`remember` 途中由既有 `#640` outbox 恢復與 `PENDING_INDEX` 機制處理。

### 2.2 #683：穩定內容指紋

- **C-6（指紋計算與穩定性）**：已持久化對話內容的指紋定義為 `f"sha256:{hashlib.sha256(body.encode('utf-8')).hexdigest()}"`，其中 `body` 為自同一份 `session.md` 經 `header.split_document` 拆出的對話本文。以下操作均 MUST 保持該指紋不變：背景 `sync`、背景上傳、`agora pull`／`agora push`、`agora edit` 變更 `tags`／`title`／`description`／任何 header 欄位（含 `updated_at`）、以及檔案系統 `mtime` 變動。僅當 `body` 位元組實質改變（新對話輪寫回、重新匯入含新對話）時，指紋 MUST 改變。
- **C-7（Agent 種類支援與 unknown 拒絕）**：指紋計算 MUST 檢查 `header` 版本（`agora.header == 2`）與來源種類：支援 `agora.source.agent` 為 `claude`、`opencode`、`agy`、`codex` 之一，或 `agora.relation == "merge"`。當 `agora.header != 2`、非 merge 且 `agora.source.agent` 缺失或不在上述四種集合內（例如 `unknown` 或未來新 agent）時，函式 MUST 回傳 `None`（絕不猜測雜湊）：
  - `agora show session <id> --fingerprint` MUST 以 `EXIT_INPUT (1)` 拒絕並輸出明確不支援訊息至 stderr，stdout 為空；
  - `agora search session --json` 在該筆列之 `content_fingerprint` 欄位 MUST 回傳 JSON `null`（不中斷整份列表輸出）。
- **C-8（公開介面與活躍 session 一致性）**：
  - `agora show session <id> --fingerprint`（與 `--raw` 互斥，同傳則 `EXIT_INPUT (1)`）依 `_sync_for` 與 `session.md` 讀取（優先 `outbox/<ulid>/session.md`，再讀 `mirror/<ulid>/session.md`；若 `session.md` 缺或毀損則 `EXIT_ERROR (2)`），成功時 stdout 僅印一行 `sha256:<64位小寫hex>` 並 exit 0；未知 id 則 `EXIT_INPUT (1)`。
  - `agora search session --json` 每列新增 `"content_fingerprint": str | None`。
  - 來源處於 `continuing` 且寫回中時，因 `outbox`/`mirror` 的 `session.md` 皆以原子替換寫入，指紋讀取端只會讀到寫回前或寫回後的完整 `session.md`，不會讀到半寫檔；未寫回至 `agora` 的 agent 原生緩衝不納入指紋（見 §1.2）。

### 2.3 #684：帶期望值的 tags CAS 設定並推進 `updated_at`

- **C-9（CAS 參數與互斥檢查）**：`agora edit session <id>` 新增 `--expect-tags <YAML_OR_JSON_LIST>` 與 `--expect-updated-at <STR>`（僅限 `edit` 動作，其他動作收到以 `EXIT_INPUT (1)` 拒絕）。`--expect-tags` MUST 解析為字串列表（`list[str]`），否則 `EXIT_INPUT (1)`。若傳入任一 `--expect-*` 旗標但未同時提供 `--header`／`--header-file`／`--add-tag`（欲進入 `$EDITOR`），MUST 以 `EXIT_INPUT (1)` 拒絕。
- **C-10（同機排他鎖與預期比對失敗拒絕）**：當 `agora edit`（及 `continue` 的寫回 `_write_back`）執行時，MUST 取得該 session 的固定 inode 檔案鎖 `paths.state / "edit-locks" / f"{ulid}.lock"`（`fcntl.flock(..., LOCK_EX)`，不刪除、不 rename）。帶任一 `--expect-*` 旗標時，在鎖內依以下順序驗證：
  1. 若本機無待上傳版本（`ulid not in store.waiting_ulids(paths)`），MUST 執行非節流同步（`store.sync(paths, throttle=False)`）；若 Drive 無法連線或同步拋 `StoreError`，MUST 以 `EXIT_ERROR (2)` fail-closed 拒絕且不修改本機。
  2. 檢查 `_refuse_if_gone`（雲端缺失則 `EXIT_INPUT (1)`）。
  3. 自 `outbox/<ulid>/session.md`（若存在）或 `mirror/<ulid>/session.md`／`Index` 讀取當前 `old` header。
  4. 若給定 `--expect-tags`，檢查 `list(old.get("tags") or []) == expect_tags`；若給定 `--expect-updated-at`，檢查 `agora_of(old).get("updated_at") == expect_updated_at`。任一不符 MUST 不做任何寫入、釋放鎖、於 stderr 首行印 `agora-cas-conflict <agora_id>` 及原因，並以 `EXIT_CAS_CONFLICT (6)` 退出。
- **C-11（成功推進 `updated_at` 與同秒單調性）**：期望值符合且套用 `--header`／`--add-tag` 後 `new != old` 時，MUST 計算單調遞增的 `updated_at`（若 `_now_iso()` 大於 `old.agora.updated_at` 則取 `_now_iso()`，否則將 `old.agora.updated_at` 解析後加 1 秒格式化為 `%Y-%m-%dT%H:%M:%SZ`），並於同一個鎖內完成 `stage`＋`remember`（`_save(..., update=True)`）；成功時 stdout 印 `agora:<ulid>`，exit 0（或 uploader 失敗時 `EXIT_IN_OUTBOX (3)`）。若 `new == old`（實際 tags／欄位未變），不改檔、不推 `updated_at`，exit 0。
- **C-12（與既有 `--add-tag` 讀改存及跨機衝突之語意）**：不帶 `--expect-*` 的 `agora edit`（含 `--add-tag`、`--header`）在寫入階段亦取得同一把 per-ULID `edit-locks/{ulid}.lock`，使非 CAS 編輯與 CAS 編輯／`round_child` 寫回在同機上序列化；其餘既有行為（不強制連線失敗時離線編輯等）保留。跨機衝突方面：無本地待上傳時，非節流同步可偵測**他機已完成上傳至 Drive** 的 header 變更並以 `EXIT_CAS_CONFLICT (6)` 拒絕；但因 Drive／`rclone` 無伺服器端條件寫入且背景上傳非同步，兩台機器同時通過預檢後各自上傳仍為 last-writer-wins（跨機分散式鎖不在本單範圍，由 MLP #2244 處理）。

### 2.4 模組邊界、PR 切分與測試原則

- **C-13（新模組與相依方向）**：新邏輯放在 `src/agora/fingerprint.py`、`src/agora/fork_ops.py`、`src/agora/cas_edit.py`；相依方向為 `cli.py → {fingerprint, fork_ops, cas_edit} → {store, header, errors}`，禁止反向 import `cli.py`。
- **C-14（獨立 PR 與驗證要求）**：實作分為三個獨立 PR（PR 1: #683、PR 2: #682、PR 3: #684），每個 PR 各自包含單元測試、契約對應測試與既有受影響測試更新（不得弱化原斷言）；並發測試使用可控假時鐘／行程同步事件，不使用 `sleep`。

---

## 3. 對外介面清單（唯一完整處）

| 介面 | 參數／欄位 | 成功輸出（stdout） | 退出碼語意 |
|---|---|---|---|
| `agora fork session <id>` | `--header-file F`、`--header K=V`、`--add-tag TAG`（不收 `continue` 專用旗標） | `agora:<new_ulid>`（單行） | `0` 成功啟動上傳；`1` 輸入／雲端無來源／不支援旗標；`2` 讀寫或 raw 損壞；`3` 已存 outbox 但上傳失敗 |
| `agora show session <id> --fingerprint` | `--fingerprint`（與 `--raw` 互斥） | `sha256:<64-hex>`（單行） | `0` 成功；`1` 未知 id／unknown agent／不支援 header 版本／參數互斥；`2` 讀檔或同步失敗 |
| `agora search session --json` | 新增 row 欄位 `"content_fingerprint"` | JSON 陣列每物件新增 `"content_fingerprint": "sha256:..." \| null` | 同既有 `search --json`（`0` / `1` / `2`）；單筆為 unknown agent 時該列值為 `null` |
| `agora edit session <id>` CAS 旗標 | `--expect-tags <YAML/JSON list[str]>`、`--expect-updated-at <str>`（須搭配 `--header`／`--header-file`／`--add-tag`） | `agora:<ulid>`（單行） | `0` 成功或欄位未變；`1` 參數錯誤／缺變更／雲端無此 id；`2` CAS 預檢連線失敗或讀寫錯；`3` 本地寫好但上傳失敗；`6`（`EXIT_CAS_CONFLICT`，stderr 首行 `agora-cas-conflict <agora_id>`）期望值不符 |

---

## 4. 給 sidecar（`SessionAdmin`）的最小使用說明

對應 MyLinuxPool#2249 設計 §9 的三個布林前置能力：

1. **`fingerprint_stable`**：
   - 單筆查詢：`agora show session <id> --fingerprint` → exit `0` 取 stdout 單行 `sha256:...`。
   - 批次查詢：`agora search session --json` → 讀每列 `row["content_fingerprint"]`。
   - **Fail-closed**：若 `show --fingerprint` 回傳非 `0`（含 exit `1` 表示 unknown agent）或 `search --json` 該列為 `null`／缺鍵，sidecar 必須視為不支援／未知（拒絕切換，回 `503 twin_unavailable`）。
2. **`live_fork_no_spawn`**：
   - 呼叫 `agora fork session <id> --add-tag role:<temp_id>`（或 `--header`）。
   - exit `0` 或 `3`（已安全落盤於本機 outbox/mirror）皆取得 stdout 的 `agora:<new_ulid>`；不啟動任何 agent、原 `<id>` 不動。exit `1`／`2` 則中止。
3. **`set_tags_atomic_cas`**：
   - 先從 `search --json`（或剛建好時的已知列表）取得當前 `tags` 與 `updated_at`。
   - 呼叫 `agora edit session <id> --expect-tags '<json_list>' --expect-updated-at '<ts>' --header 'tags=[...]'`（或 `--add-tag ...`）。
   - exit `0`（或 `3` 本機已提交）表示 CAS 成功且 `updated_at` 已推進；exit `6`（`EXIT_CAS_CONFLICT`）表示衝突，**不得重試覆蓋**，應中止本次切換並重新讀取最新狀態；exit `2` 表示遠端預檢不可達（fail-closed）。

---

## 5. 模組規劃與 qmetrics 風險評估

目前 `src/agora/cli.py` 為 3,428 行、`src/agora/store.py` 為 3,825 行，均已偏大；若將新邏輯直接寫入這兩個檔案，將顯著拉高圈複雜度與檔案行數超標風險。因此採以下切分：

| 檔案 | 性質 | 預計行數（含 docstring） | 職責 |
|---|---|---|---|
| `src/agora/fingerprint.py` | 新增 | ~90–120 行 | `SUPPORTED_AGENTS`、`content_fingerprint`、`row_fingerprint`、`session_fingerprint` |
| `src/agora/fork_ops.py` | 新增 | ~130–160 行 | `read_consistent_snapshot`、`build_fork_header`（供 `fork` 與 `continue --fork` 共用）、`fork_session` |
| `src/agora/cas_edit.py` | 新增 | ~140–170 行 | `CasConflictError`、`parse_expect_tags`、`session_write_lock`、`next_updated_at`、`cas_edit_session` |
| `src/agora/cli.py` | 修改 | 淨增 ~65–90 行 | argparse 旗標、`EXIT_CAS_CONFLICT = 6`、`cmd_fork`、`_fork_base` 改委派、`cmd_show`／`_search_json_row`／`cmd_edit`／`_write_back` 接線 |
| `src/agora/store.py` | 修改 | 0–10 行 | 視需要暴露單純 helper，不新增協調邏輯 |

---

## 6. 測試清單（唯一完整處）

所有新測試置於 `tests/unit/`，第一行 `import _guard`，使用 `isolated_home`、假 rclone（`tests/fakes/fake_rclone.py`）與可控假時鐘／行程同步（`multiprocessing.Event`／barrier），**不使用 `sleep`**。

### 6.1 契約轉紅測試（每條契約至少一個）

| 契約 | 測試檔案（預計） | 轉紅測試案例（拿掉對應實作即失敗） |
|---|---|---|
| C-1／C-13 | `test_twin_arch_deps_682.py` | AST 檢查 `fingerprint`／`fork_ops`／`cas_edit` 不 import `agora.cli`。 |
| C-2 | `test_fork_no_spawn_682.py` | 對 session A 執行 `agora fork session A`，斷言未呼叫 `start_native`／`Popen`、回傳新 id B、B 的 `body` 與 `raw` 完整、A 的 `session.md`／`raw`／`updated_at` 位元組完全未變。 |
| C-3 | `test_fork_no_spawn_682.py` | (a) A 持有 `pending/<A>.json` 活鎖時 `fork` 成功；(b) 以測試雙行程／寫入鉤子模擬 `outbox/<A>` 正在 swap 或 `session.md` 與 `raw` 版本不一時，驗證快照一致性或 md5 不符拒絕且不留半殘 B；(c) 未鎖定 `pending/<A>.json` 存在時拒絕。 |
| C-4 | `test_fork_no_spawn_682.py` | 雲端沒有（`cloud_missing`／Drive 刪除）以 `EXIT_INPUT (1)` 拒絕；傳 `--agent`／`--headless`／`--dir` 以 `EXIT_INPUT (1)` 拒絕；legacy unreadable raw 以 `EXIT_ERROR (2)` 拒絕。 |
| C-5 | `test_fork_no_spawn_682.py` | 驗證 B 的 `relation=fork`、`parents=[A]`、`agora.source={"agent": ...}` 不含 `session_id`、`--add-tag role:X` 設定 `title=X`、`merge` 來源捨棄 `status`，且 `continue --fork` 共用 `build_fork_header` 結果不回歸。 |
| C-6 | `test_fingerprint_683.py` | 依序執行 `sync`、上傳、`pull`、`agora edit --add-tag`、`agora edit --header title=...`、改檔案 `mtime`，斷言指紋完全不變；寫入新對話輪後指紋立即改變。 |
| C-7 | `test_fingerprint_683.py` | 參數化測試 `claude`、`opencode`、`agy`、`codex` 與 `merge` 皆回 `sha256:...`；`agora.source.agent="unknown_agent"`、缺少 `agent` 的非 merge、`agora.header=99` 時 `show --fingerprint` 回 `EXIT_INPUT (1)`、`search --json` 該列 `content_fingerprint is None`。 |
| C-8 | `test_fingerprint_683.py` | `--fingerprint` 與 `--raw` 互斥回 `EXIT_INPUT (1)`；`outbox` 與 `mirror` 同時存在時優先讀 `outbox`；`continuing` 期間兩行程交替讀與原子寫入，指紋永遠只對應完整舊版或完整新版，無 `UnicodeDecodeError`／半截雜湊。 |
| C-9 | `test_cas_edit_684.py` | 非 `edit` 動作帶 `--expect-tags` 回 `EXIT_INPUT (1)`；非 list 或含非字串回 `EXIT_INPUT (1)`；帶 `--expect-*` 但無 `--header`/`--add-tag` 回 `EXIT_INPUT (1)`。 |
| C-10 | `test_cas_edit_684.py` | (a) tags 或 `updated_at` 不符回 `EXIT_CAS_CONFLICT (6)` 且 stderr 首行 `agora-cas-conflict <id>`，原檔與 `updated_at` 未變；(b) 假時鐘＋兩子行程以 `Event` 同步同時 CAS 改同一 session，恰 1 勝（exit 0）1 敗（exit 6）；(c) 假 rclone 失敗時 CAS `edit` 回 `EXIT_ERROR (2)` 不離線覆蓋。 |
| C-11 | `test_cas_edit_684.py` | 假時鐘固定在同一秒連做兩次 CAS edit，第二次 `updated_at` 仍嚴格大於第一次；`new == old` 時不推進 `updated_at` 且不重寫 `outbox`。 |
| C-12 | `test_cas_edit_684.py` | 模擬他機已上傳新 tags 到 fake Drive（本地還在 5 分鐘節流窗內），本機 CAS `edit` 強制非節流同步後偵測衝突回 exit 6；非 CAS `--add-tag` 與 CAS edit 併發時在同機鎖下序列化不遺失更新。 |

### 6.2 受影響既有測試（逐一列舉，不得弱化原斷言）

1. `tests/unit/test_search_json.py`（L93-95）：`test_json_has_every_field_with_the_right_type` 斷言 `set(row)` 精確相等，須加上 `"content_fingerprint"`（PR 1 更新，保留所有既有欄位型別與值斷言）；另 `monkeypatch.setitem(cli.ACTIONS, ...)`（L228）保留原樣。
2. `tests/unit/test_edit_add_tag.py`（L104）：確認 `ADD_TAG_ACTIONS` 包含 `"import"`、`"continue"`、`"edit"`，PR 2 新增 `"fork"` 後原斷言仍成立，可補斷言 `"fork" in cli.ADD_TAG_ACTIONS`。
3. `tests/unit/test_cli_fork.py`、`tests/unit/test_cli_fork_raw.py`：PR 2 將 `cli._fork_base` 委派至 `fork_ops.build_fork_header` 後全數回歸驗證。
4. `tests/unit/test_search_sort_limit.py`：PR 3 調整 `edit` 鎖與單調 `updated_at` 後全數回歸驗證。
5. `tests/unit/test_cli_sync.py`、`tests/unit/test_cli_more.py`、`tests/unit/test_pending_rename_608.py`：確認 `EXIT_*` 既有退出碼與 `_write_back` 行為無回歸。
6. 全量回歸：`uv run pytest tests/unit`、`git diff --check`。

---

## 7. PR 切分、上線與回退、未驗項目

### 7.1 三個獨立 PR 切分

1. **PR 1（#683 穩定內容指紋）**：`src/agora/fingerprint.py`、`cli.py`（`show --fingerprint`、`search --json` 欄位）、`tests/unit/test_fingerprint_683.py`、更新 `test_search_json.py`。合併後 `main` 不會更糟：只讀查詢，不改寫入或儲存格式。
2. **PR 2（#682 不起 agent fork）**：`src/agora/fork_ops.py`、`cli.py`（`fork` 動作、`ADD_TAG_ACTIONS`、`_fork_base` 委派）、`tests/unit/test_fork_no_spawn_682.py`、更新 `test_edit_add_tag.py`。合併後 `main` 不會更糟：新增獨立子命令，`continue --fork` 共用建置器且完整回歸。
3. **PR 3（#684 CAS tags 設定）**：`src/agora/cas_edit.py`、`cli.py`（`EXIT_CAS_CONFLICT = 6`、`--expect-tags`／`--expect-updated-at`、`_write_back` 加鎖）、`tests/unit/test_cas_edit_684.py`。合併後 `main` 不會更糟：不帶 `--expect-*` 的既有 `edit` 僅多同機寫入鎖，CLI 相容。

### 7.2 上線與回退

- **上線順序**：三個 PR 依 PR 1 → PR 2 → PR 3 各自合併後，由 MyLinuxPool 的 `SessionAdmin` adapter 實作 `capabilities()` 逐項探測／版本檢查並打開 `twin.enabled`；未全部合併前 MLP 維持 fail-closed（`503 twin_unavailable`）。
- **回退**：任一 PR 若上線後發現異常，先在 MLP 側關閉對應能力旗標（或設 `twin.enabled: false`），再於本 repo `git revert` 該 PR；因三個功能均不變更 `session.md`／`raw`／SQLite schema 格式，降版後既有資料仍可正常讀取。

### 7.3 仍「未驗」項目

- 本設計尚未實作程式碼，所有 C-1～C-14 轉紅測試與 `uv run pytest tests/unit` 均**未執行**。
- 真實 Google Drive 網路環境下的多機並發 CAS 衝突延遲與 `rclone` 實際計數**未驗**。
- 真實 `claude`／`opencode`／`agy` 活著運行中執行 `agora fork` 與 `show --fingerprint` 的端到端實測**未驗**（須於各實作 PR 或整合測試中以隔離暫存目錄＋假 agent 驗證）。
