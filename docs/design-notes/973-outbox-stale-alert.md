# #973：outbox 最舊一筆積壓過久告警

- **狀態**：設計 v2（待審）
- **對應 issue**：`FATESAIKOU/MyAiStorage#973`（層級 d；P-25：背景上傳卡死無告警）
- **原則**：只做本 repo 介面與告警輸出；不改租約／上傳／退出碼語意；不新增背景守護行程。

## 1. 「最舊一筆」的年齡從哪裡算（H-2）

**事實（讀碼）**：
- `store.outbox_folders(paths)`（`src/agora/store.py:1820-1838`）唯讀列出所有未確認上傳的資料夾：`outbox/<ULID>`、可復原的 `.old-<ULID>`、`.done-<ULID>`、`.tmp-<ULID>`。
- `outbox_status.snapshot()`（`src/agora/outbox_status.py:207-210`）的 `staged_at` 用 `folder.stat().st_mtime`（最後一次 stage）。
- 週期寫回預設每 5 分鐘 stage 一次（`src/agora/cli.py:80` 的 `SYNC_PERIOD_MINUTES = 5.0`），會替換 `outbox/<ULID>`。若沿用 `st_mtime`，進行中的對話年齡永遠最多約 5 分鐘，上傳卡死時不會告警。

**做法：條目自記 `.since`**：
- `store.py` 新增標記檔 `.since`（內容為 epoch 秒文字）與唯讀函式 `outbox_since(folder) -> float | None`：
  - `.since` 是有限數字就用它；否則退回 `folder.stat().st_mtime`（相容升級前舊條目或損壞內容）；`stat` 失敗回 `None`。
- `store.stage()` 在 `_finish_crashed_swap` 之後，從 `outbox_folders(paths).get(ulid)`（含 `.done-`／`.old-`）繼承 `outbox_since`，沒有前一版就用 `store.now()`；在 `_fsync_dir(tmp)`（`src/agora/store.py:1525`）之前 `_write_file` 寫進 `tmp`。
  - 繼承**不看** `update`（與 `_inherited_sent` 在 `src/agora/store.py:1461` 只在 `update` 時不同，新 Session 的 continue 也要繼承）。
- 上傳器不改。`outbox status` 的 `staged_at` 語意不變（仍是最後一次 stage）。
- **定義與已知限制**：年齡為「條目連續待在 outbox 的時間；中途有舊版確認過、新版又排著，也不歸零，清空才歸零」。

## 2. 告警出現在哪（M-2、M-3）

**介面**：
- **一般前景指令**：走到 `src/agora/cli.py:4393-4394` 的指令，超過門檻時在 `stderr` 印：
  ```text
  agora-outbox-stale count=<N> oldest_id=agora:<ULID> age_seconds=<INT> threshold_seconds=<INT>
  [agora] 告警：outbox 最舊一筆（agora:<ULID>）已積壓 <INT> 秒（門檻 <INT> 秒，共 <N> 筆）
  ```
- **`agora outbox status --json`**：`JSON_VERSION` 維持 `1`（C-46 只增欄位），頂層末尾新增：
  ```json
  "stale": null | {"oldest_id": "agora:<ULID>", "age_seconds": <int>, "threshold_seconds": <int>, "count": <int>}
  ```
  鍵一律出現，無告警為 `null`。**`stderr` 不變**，仍只有一行 `agora-outbox-status ...`（`src/agora/outbox_status.py:271`，維持 C-47）。
- **`agora outbox status`（文字模式）**：`stderr` 不變；`stdout` 在限流行之後、條目行之前至多印一行上述中文告警（條目行維持在尾端；此為 C-47 的補記）。
- **不進 capabilities**：呼叫端看 `stale` 鍵是否存在即可判斷版本。

**不會印告警的指令（M-3）**：
- `cli.py:4393` 之前就早分派或返回的指令不會印：`lease`、`outbox`、`migrate`、`capabilities`、互動模式、`show --local-only`、`show --remote`、參數錯誤。
- 長時間執行中的 `continue` 只在開頭檢查一次，之後的週期寫回不會再印。
- 卡住期間沒有新指令就沒有 `stderr` 告警，呼叫端要自行輪詢 `agora outbox status --json`（是否請 sidecar 端另開單由 PM 定）。

## 3. 門檻與計算規則（L-2）

- **環境變數**：`AGORA_OUTBOX_STALE_SECONDS`，預設 `3600` 秒（`RCLONE_COPY_TIMEOUT = 1800.0`，`src/agora/store.py:48`，預設為單次 copy 逾時的兩倍）。
- **解析規則**：比照 `README.md:41` 的 `AGORA_SYNC_THROTTLE_SECONDS`，只收**正整數**；空字串、0、負數、非數字等其他值一律退回 `3600`，不多印行、不讓指令失敗。
- **比較與輸出**：用原始浮點 `now - since > threshold`（負的年齡不算、恰等於不告警）；輸出取整（`int`）。`count` 為 outbox 全部等待筆數。
- **文件**：`README.md` 補上 `AGORA_OUTBOX_STALE_SECONDS`、標記行與 `stale` 欄位（列入 PR 範圍）。

## 4. 不排除項目與容錯（H-1、M-1、L-1）

- **不排除 `uploading`（H-1）**：`outbox_status.py:199` 只要 `holder == "alive"`，全部條目都會是 `uploading`。排除它會讓卡住的上傳器靜音整個 outbox，漏掉本單主要情境；且 3600 秒已是單次 `rclone copy` 逾時的兩倍。
- **不排除 `lease-refused`（M-1，PM 裁定）**：資料仍不在 Drive 且停放條目不會自己好，照樣告警；同時免去在前景路徑讀 `publish-results.jsonl`。
- **純函式共用介面**：
  - `outbox_status.stale_alert(folders: dict[str, Path], *, now: float, threshold: int) -> dict | None`
  - `outbox_status.stale_threshold(environ) -> int`
  - `cli.py` 與 `snapshot()` 各傳自己的 `folders`，時鐘都用 `store.now`。
- **容錯（L-1）**：`cli.py:4393` 在大 `try` 內，告警碼絕不能讓指令失敗。單筆 `stat()`／讀 `.since` 失敗略過不拋；`outbox_folders` 丟 `OSError` → 不告警、指令照跑、退出碼不變。

## 5. 架構清單（L-4）

- **模組切割**：`store.py`（`.since` 寫入與 `outbox_since` 唯讀讀取）→ `outbox_status.py`（`stale_threshold`、`stale_alert`、`stale` JSON 欄位與文字行）→ `cli.py`（前景呼叫與輸出）。
- **依賴方向**：`cli → outbox_status → store`，`store` 不反向 import。
- **精簡與重用**：共用 `outbox_folders`、`store.now` 與 `stale_alert` 純函式；不引入鎖探測或結果檔讀取，預計改動約百行內、單一 PR。
- **被捨棄方案**：
  - `os.utime` 保留資料夾 mtime：會改掉 `staged_at` 語意，且之後有人在資料夾裡建檔就歸零。
  - 排除 `uploading`／`lease-refused`：會漏報主要情境且增加耦合。
- **風險與未決**：`tests/unit/test_outbox_status_744.py` 的 `mk()` 多數不設 mtime、`AGORA_NOW` 固定在 `2027-01-15`，真實 mtime 會觸發告警；本 PR 需同步更新 C-46 鍵清單（加 `stale`）與夾具時間，並跑全套單元測試（L-3）。`docs/architecture/overview.md` 於核准後由架構師更新（同 PR）。

## 6. 契約與轉紅測試

| 編號 | 契約 | 轉紅測試（注入 `now` 與/或 `.since`／`os.utime`） |
|---|---|---|
| C-973-1 | 超過門檻時，`stale_alert()` 回傳 `oldest_id`、`age_seconds`、`threshold_seconds`、`count`（取最舊一筆；`count` 為全部等待筆數）。 | 建立兩筆假 outbox，分別設 `now - 4000` 與 `now - 100`，斷言選出較舊那筆且 `age_seconds == 4000`、`count == 2`。 |
| C-973-2 | 未超過門檻（`now - since <= threshold`，含恰等於與負年齡）回傳 `None`，不印告警。 | 設 `since = now - 3600` 與 `now + 10`，斷言回 `None`、stderr 不含 `agora-outbox-stale`。 |
| C-973-3 | `AGORA_OUTBOX_STALE_SECONDS` 只收正整數；空字串、`0`、`-1`、`abc`、`nan`、`inf`、`1.5` 等一律退回 `3600`、不多印行、不改退出碼。 | 逐格測試合法值 `60` 與上述非法值，斷言退出碼不變、非法值套用 `3600`。 |
| C-973-4 | `agora outbox status --json` 頂層末尾有 `stale`（無告警為 `null`，`v` 維持 `1`）；`stderr` 仍只有一行 `agora-outbox-status`。 | 跑 `outbox_status.main(["status", "--json"])`，斷言 JSON `v == 1`、`stale` 正確、stderr 恰一行且符合 C-47。 |
| C-973-5 | 鎖 alive 時照樣告警；`lease-refused` 照樣告警；條目列舉後消失（`stat` 失敗）略過不拋；`outbox_folders` 丟 `OSError` 不告警、退出碼不變。 | 假 `proc_locks` alive 與 `publish-results.jsonl` refused 均斷言有告警；模擬 `stat`／`outbox_folders` 丟 `OSError` 斷言不拋例外且退出碼不變。 |
| C-973-6 | 會走到 `cli.py:4393` 的前景指令（如 `search session --no-sync`）積壓超標時，stderr 印 `agora-outbox-stale ...` 與 `[agora] 告警：...`，退出碼不變。 | 隔離目錄造一筆 `now - 7200` 的假 outbox，執行 `search session --no-sync`，斷言 stderr 含標記行與中文告警且退出碼不變。 |
| C-973-7 | 同一 ULID 在 `t0` stage、`t0 + 4000` 再 stage，年齡仍從 `t0` 算（含前一版在 `.done-`）；確認上傳清空後再 stage 重新起算。 | 模擬 `stage()` 兩次（含移到 `.done-`），斷言 `.since` 維持 `t0`；刪除後重 stage 斷言 `.since` 更新。 |
| C-973-8 | 沒有 `.since` 或 `.since` 內容損壞／非有限數字的條目，退回資料夾 `st_mtime`。 | 分別移除 `.since`、寫入 `abc`／`nan`／`inf`，斷言 `outbox_since()` 回傳資料夾 mtime。 |
