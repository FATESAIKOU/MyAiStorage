# #973：outbox 最舊一筆積壓過久告警

- **狀態**：設計草案（待審）
- **對應 issue**：`FATESAIKOU/MyAiStorage#973`（層級 d；P-25：背景上傳卡死無告警）
- **原則**：只做本 repo 介面與告警輸出；不改租約／上傳／退出碼語意；不新增背景守護行程。

## 1. 「最舊一筆」的年齡從哪裡算

**事實（讀碼）**：
- `store.outbox_folders(paths)`（`src/agora/store.py:1820-1839`）唯讀列出所有未確認上傳的資料夾：`outbox/<ULID>`、可復原的 `.old-<ULID>`、`.done-<ULID>`、以及 `.tmp-<ULID>`。
- `outbox_status.snapshot()`（`src/agora/outbox_status.py:207-210`）目前用 `folder.stat().st_mtime` 計算 `staged_at`（註解標明 `inferred: the last time this entry was staged`）。
- `store.stage()`（`src/agora/store.py:1463-1472`）在同一個 Session 再次 stage 時，會把新版本寫進 `.tmp-<ULID>`，最後透過 rename 取代 `outbox/<ULID>`，舊版移到 `.old-<ULID>`。

**推論與風險**：
- **同一 Session 再次 stage**：新的 `outbox/<ULID>` 目錄 `st_mtime` 會變成**最新這次** stage 的時間，若一直有新進度寫入同一個 Session，會把年齡歸零而漏報。
- **`.done-` / 回收 / rescue / rename**：POSIX 的 `rename()` 本身**不會**改動被移動目錄的 `st_mtime`（只會改父目錄的 `st_mtime`）；但若該目錄被重新建立或寫入檔案，目錄 `st_mtime` 就會更新。
- **建議**：在 PR-1（最小、單一 PR）**沿用既有 `folder.stat().st_mtime`**（與 `outbox_status.py:208` 的 `staged_at` 一致，不改 outbox 格式、不新增 sidecar 檔）；同時在文件與測試明確記錄限制：**已知限制（同一 Session 持續覆寫 stage 時 `st_mtime` 會歸零）**。若後續實戰發現同一 Session 反覆覆寫造成漏報，再另開單於 `stage()` 保留 `first_staged_at`。
- **理由**：本單是層級 d（一個 PR 做完），沿用既有 `staged_at` 來源最簡單、零寫入風險、與 `agora outbox status` 完全一致；且 P-25 的情境是「背景上傳卡死」，其他未再被寫入的 Session 其 `st_mtime` 不會歸零。

## 2. 告警出現在哪

**事實（讀碼）**：
- 一般前景命令在 `src/agora/cli.py:4393-4394` 已經會印：
  ```python
  if waiting := (len(store.outbox_folders(paths)) if args.action == "push" else store.outbox_count(paths)):
      print(f"[agora] outbox 有 {waiting} 筆未上傳", file=sys.stderr)
  ```
- `agora outbox status [--json]` 在 `src/agora/outbox_status.py:29` 宣告 `JSON_VERSION = 1`（C-46：物件欄位**只增不刪不改名**），在 `outbox_status.py:271` 印固定 stderr 標記行 `agora-outbox-status ...`。

**建議**：
1. **哪些指令**：
   - 所有走到 `cli.py:4393-4394` 的前景命令（已讀 outbox 數量之處），在最舊一筆年齡超過門檻時，於 `stderr` 多印一行告警標記與說明。
   - `agora outbox status`（文字與 `--json`）：在 JSON 頂層**新增**選用／可為 `null` 的告警摘要物件，並在 `stderr` 印同一條固定標記行。
2. **stderr 標記行格式**：
   - 固定單行、空白分隔 key=value，方便呼叫端 grep／解析（不解析中文）：
     ```text
     agora-outbox-stale count=<N> oldest_id=agora:<ULID> age_seconds=<INT> threshold_seconds=<INT>
     ```
   - 緊接一行人類可讀說明（`cli.py` 與 `outbox status` 文字模式）：
     ```text
     [agora] 告警：outbox 最舊一筆（agora:<ULID>）已積壓 <INT> 秒（門檻 <INT> 秒，共 <N> 筆）
     ```
3. **進 `agora outbox status --json`（C-46 只加欄位）**：
   - 在頂層 `entries` 之後新增 `"stale": null | {"oldest_id": "agora:<ULID>", "age_seconds": <int>, "threshold_seconds": <int>, "count": <int>}`（`v` 維持 `1`）。
   - 文字模式 `render_text()` 在有 stale 時多印一行相同的中文告警。
4. **是否進 capabilities**：**不加**（可由 `agora outbox status --json` 的 `stale` 欄位存在與否直接判斷，避免牽動既有 `capabilities` 測試）。
5. **誰會看到**：本 repo 只提供上述 `stderr` 標記行與 `outbox status --json` 的 `stale` 欄位；sidecar 等其他 repo 若要轉發告警，另行讀取該介面。

## 3. 門檻預設值與環境變數

- **環境變數**：`AGORA_OUTBOX_STALE_SECONDS`
- **預設值**：`3600` 秒（60 分鐘）。
  - 理由：正常背景上傳／退避窗（`backoff.cap` 預設 300 秒，`upload_total` 預設 900 秒，見 `docs/design-notes/744-backoff-status.md:69-71`）在短暫限流時會自行恢復；60 分鐘遠大於單次退避總預算，能避免短暫抖動誤報，同時足夠早發現卡死。
- **非法值處理**：與 `outbox_status._config()`（`src/agora/outbox_status.py:148-158`）一致，**不讓指令失敗、不改變退出碼**。
  - 非數字、`nan`、`inf`、`<= 0`、或無法解析 → 回退預設值 `3600`，並在該次 `outbox status --json` 不報錯（前景也不改退出碼）。

## 4. 不得誤報／干擾

- **哪些 stage 要算**：
  - `staged`、`retry-wait`、`unknown`：**要算**（實際上都在等上傳；`retry-wait` 若超過 60 分鐘仍未清空，同樣是使用者需要知道的積壓）。
  - `uploading`：**不算**（目前 `lock_holder == "alive"`，代表上傳器正在工作；避免大檔案或慢上傳誤報）。
  - `lease-refused`：**不算**（屬租約拒絕／需人工處理的已知停滯，與「背景上傳卡死」不同）。
  - **簡化原則**：在 `cli.py:4393`（未跑完整 `snapshot()` 時）至少要能直接讀 `outbox_folders` 與 `st_mtime`；若希望兩處判定完全一致，直接抽一個小函式 `stale_alert(paths, *, wall=..., threshold=...)`（讀 `outbox_folders`、排除 `lock_holder == "alive"` 與 `lease-refused`），供 `cli.py` 與 `outbox_status.py` 共用。
- **退出碼不變**：無論是否觸發 stale 告警，前景命令與 `agora outbox status` 的退出碼一律維持原狀（`0` 或原本的結果碼）。
- **讀不到時間怎麼辦**：某個資料夾 `stat()` 丟出 `OSError`（例如剛好被上傳完成移走）→ 略過該筆，不炸出例外、不誤報；若全部都讀不到 → 視為無 stale（`None`）。

## 5. 契約與轉紅測試

**PR 切分**：目標 **1 個 PR**（改動集中在 `outbox_status.py` 抽 `stale_alert`／擴充 JSON 與 text、`cli.py:4393-4394` 印告警、新增對應單元測試）。

| 編號 | 契約 | 轉紅測試（不靠牆鐘：注入 `wall` 與/或 `os.utime` 設 mtime） |
|---|---|---|
| C-973-1 | 超過門檻時，`stale_alert()` 回傳 `oldest_id`、`age_seconds`、`threshold_seconds`、`count`（取最舊一筆）。 | 建立兩筆假 outbox 目錄，用 `os.utime` 設為 `now - 4000` 與 `now - 100`，注入 `wall=lambda: now`，斷言選出 `now - 4000` 那筆且 `age_seconds == 4000`、`count == 2`。 |
| C-973-2 | 未超過門檻（`age <= threshold`）時，回傳 `None`，不印告警。 | 設 `mtime = now - 3600`（恰等於預設門檻），斷言回 `None`、stderr 不含 `agora-outbox-stale`。 |
| C-973-3 | `AGORA_OUTBOX_STALE_SECONDS` 可覆寫門檻；非法值（`0`、`-1`、`abc`、`nan`、`inf`）回退預設 `3600` 且不改退出碼。 | `monkeypatch.setenv` 逐格測試合法值 `60` 與上述非法值，斷言退出碼不變、非法值套用 `3600`。 |
| C-973-4 | `agora outbox status --json` 僅新增頂層 `stale` 欄位（`v` 維持 `1`）；有告警時 stderr 印 `agora-outbox-stale ...` 標記行。 | 跑 `outbox_status.main(["status", "--json"])`，斷言 JSON `v == 1`、`stale` 欄位正確、stderr 含 `agora-outbox-stale`。 |
| C-973-5 | `uploading`（`lock_holder == "alive"`）與 `lease-refused` 不觸發告警；`stat()` 失敗的資料夾略過不拋例外。 | 假 `proc_locks` 回傳 alive 持有鎖時斷言 `stale is None`；`publish-results.jsonl` 標記 `refused` 時斷言 `stale is None`；monkeypatch `Path.stat` 丟 `OSError` 時斷言不拋例外且回 `None`。 |
| C-973-6 | 前景命令（`cli.py:4393-4394` 路徑）在積壓超過門檻時印 `agora-outbox-stale ...` 與 `[agora] 告警：...`，且退出碼不變。 | 在隔離目錄造一筆 `mtime = now - 7200` 的假 outbox，執行唯讀前景命令，斷言 stderr 含標記行且 exit code 與無告警時相同。 |
