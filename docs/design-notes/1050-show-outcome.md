# #1050 `show session` 機器可讀來源標記（`agora-read-source`）

- 狀態：**雙方架構師已定案**（`myaistorage-arch-w1-40` × `mylinuxpool-arch-w5-84`，2026-12-29）
- 基底：`182b99f7`（含 #1046、#1048）
- 相關：#1044、#1046、#1048、`FATESAIKOU/MyLinuxPool#3507`、`#3195`
- 決策：`docs/architecture/decisions.md` 的 `D-1050-1`（取代 `D-824-5` 中「不為 `show` 的 `failed`/`empty`/`unfinished` 新增 marker」的舊結論）

## 1. 背景與範圍

別的程式（如 worker 的 sidecar）需要知道 `agora show session` 回傳的內容是剛和 Drive 核對過的，還是節流／退回本機的舊版。過去這件事只寫在給人看的中文 stderr 句子裡，#1046／#1048 改字後呼叫端認不得，Mac 換版叫停。

本單**範圍守小**（PM 裁定＋雙方架構師定案，2026-12-29）：
1. **`show session`（不帶 `--local-only`／`--remote`，含 `--fingerprint`、`--raw`、`--no-sync`）無條件在 stderr 多印一行 `agora-read-source`**。
2. **為相容舊 sidecar（`#3195`，注意本機舊 clone 看不到此邏輯，經 `mylinuxpool-arch-w5-84` 確認 `session_admin.py:512-544, 734` 在 exit 0 會讀 show 的 stderr）：`show` 改回這三句的舊開頭**：
   - `offline` 且印本機副本 → `[agora] 連不上 Drive，改查本機索引：<原因>`
   - `unreadable`、`empty` 且印本機副本 → `[agora] <ULID> 讀不到，先跳過：<原因>`
   - `no_sessions` → `[agora] Drive 上找不到 sessions/，<說明>`
3. **`search` 這次不加標記、不加旗標**；只移除 `search --json` 在 `#1048` 新接的 `bg_sync_error_note` 句尾，回到 `#1048` 之前（經 `git diff 82575adc..182b99f7` 確認這是 `search --json` 唯一新增的 stderr 字句）。不帶 `--json` 與 `show` 的警告句尾維持現狀。
4. **`show` 的 `gone`／`orphans` 且本機有舊副本**算 fallback，並把「整個 `sessions/` 不在或 folder ID 錯」（`reason=no_sessions`）和「單筆被刪」（`reason=gone`）分開。
5. **`show --no-sync` 行為不改**（現行仍會呼叫 `refresh_one`，只關掉 `deadline`、`offer_background_sync` 並讓 `recover_pending` 為 `notice_only=True`）。
6. 結束碼與 stdout 既有意思完全不變；既有標記行（`agora-deadline`、`agora-rate-limited`、`agora-remote-offline`、`agora-local-status`、`agora-remote-status`）維持不變。

## 2. 既有缺陷驗證：`sessions/` 不見時 `show` 靜默 exit 0

在 `182b99f7` 以隔離暫存目錄與 `tests/fakes/fake_rclone.py`（`FAKE_RCLONE_NOT_FOUND_RC=3`、無 `sessions/` 目錄、本機 mirror 與 index 已有有效 session、`last-sync` 超過節流但未超過 `BACKGROUND_MAX_AGE_S`）重現：

```
EXIT: 0
STDOUT: "---\nid: agora:01J00000000000000000000001\ntitle: probe\ntags: []\nagora:\n  header: 2\n  source:\n    agent: claude\n    session_id: s1\n  updated_at: '2026-12-29T00:00:00Z'\n  relation: null\n  parents: []\n---\nhello\n"
STDERR: ''
```

根因鏈：
1. `store.py:1065` `lsjson gdrive:sessions/<ulid>` 對「單筆被刪」與「`sessions/` 不在／folder ID 錯」都回 `rc=3`／`directory not found`。
2. `store.py:2588-2589` `_look_at()` 轉成 `_Look(False, {}, e)` → `folder_state()`（`store.py:2624-2625`）回 `"gone"`。
3. `cli.py:3880-3895` `cmd_show()` 沒有處理 `"gone"`／`"orphans"`，`refresh_one()` 也不改 `index.cloud_has(ulid)`，因此本機有副本時零警告 exit 0；本機無副本時 `_header_for()` 噴 exit 1 `找不到 <id>`。

## 3. 標記格式

```
agora-read-source agora:<ULID> source=<cloud|local|none> reason=<reason>
```

- 全部小寫 ASCII 固定詞彙；**不含 session 內容、不含路徑、不含例外或 rclone 原文**。
- 適用：`show session` 不帶 `--local-only`／`--remote`（含 `--fingerprint`、`--raw`、`--no-sync`）。
- **每次結束恰好印一行**到 stderr（例外見下條「來源未判定」）：
  - `source=cloud`／`source=local`（exit 0）：來源判定後於 `done()` 返回 0 前印出。
  - `--raw` 在來源判定後才失敗（例如無 raw 或 `ensure_raw_file` 失敗）：**仍印一行已判定的 `source`／`reason`**，結束碼照失敗（向量檔的 `exit_code` 指不帶 `--raw` 的情況）。
  - `source=none`（本機也沒有，exit 1/2/11/12/13）：在離開 `cmd_show` 前**一律印出**（exit 11/12/13 保留既有標記行並加上這一行；exit 1 與 exit 2 也必印，讓呼叫端分得出「真的沒有」（`gone`、`orphans`）與「沒查成」（`unfinished`、`no_sessions`、`unreadable`、`empty`））。
  - **來源未判定就失敗**（例如 ID 格式錯、本機 I/O 錯）：印 **零行**。
- `--local-only` 與 `--remote` 印 **零行**（各自已有 `agora-local-status`／`agora-remote-status`）。

### 3.1 固定 `reason` 集合與對映

| `source` | `reason` | 觸發條件 | 結束碼 | 語意／舊 sidecar 保護前綴 |
|---|---|---|---|---|
| `cloud` | `current` | `refresh_one == "current"` | 0 | 剛和 Drive 核對一致 |
| `cloud` | `updated` | `refresh_one == "updated"` | 0 | 剛從 Drive 取得新版 |
| `local` | `throttled` | 未到期、本機已有、未 skipped（未查 Drive） | 0 | 節流內刻意用本機 |
| `local` | `local_write` | `refresh_one == "local"` | 0 | 本機有未上傳／進行中／競態 |
| `local` | `offline` | `failed`＋`classify == "offline"`（或 `gone` 探測 offline）、`has_local=True` | 0 | fallback；`[agora] 連不上 Drive，改查本機索引：<原因>` |
| `local` | `unreadable` | `failed`＋非 offline（或 `gone` 探測失敗）、`has_local=True` | 0 | fallback；`[agora] <ULID> 讀不到，先跳過：<原因>` |
| `local` | `empty` | `state == "empty"`、`has_local=True` | 0 | fallback；`[agora] <ULID> 讀不到，先跳過：<原因>` |
| `local` | `unfinished` | `state == "unfinished"`、`has_local=True` | 0 | fallback |
| `local` | `gone` | `state == "gone"` 且確認 `sessions/` 存在、`has_local=True` | 0 | fallback（sidecar 現行放行別台刪除的對話） |
| `local` | `no_sessions` | `state == "gone"` 且確認 `sessions/` 不存在或 root 不在、`has_local=True` | 0 | fallback；`[agora] Drive 上找不到 sessions/，<說明>` |
| `local` | `orphans` | `state == "orphans"`、`has_local=True` | 0 | fallback（sidecar 現行放行） |
| `local` | `deadline` | `DeadlineExceeded`（含 `gone` 探測逾時）、`has_local=True` | 0 | fallback（同時保留 `agora-deadline`） |
| `local` | `rate_limited` | `RateLimited`（含 `gone` 探測限流）、`has_local=True` | 0 | fallback（同時保留 `agora-rate-limited`） |
| `none` | `offline` | `failed`/`empty`＋offline（或 `gone` 探測 offline）、`has_local=False` | 13 | 同時保留 `agora-remote-offline` |
| `none` | `unreadable` | `failed`＋非 offline（或 `gone` 探測失敗）、`has_local=False` | 2 | 失敗原因類別 |
| `none` | `empty` | `state == "empty"`、`has_local=False` | 2 | 失敗原因類別 |
| `none` | `unfinished` | `state == "unfinished"`、`has_local=False` | 1 | 未完成（沒查成） |
| `none` | `gone` | `state == "gone"` 且確認 `sessions/` 存在、`has_local=False` | 1 | 單筆真的不在雲端 |
| `none` | `no_sessions` | `state == "gone"` 且確認 `sessions/` 不存在或 root 不在、`has_local=False` | 1 | 整個 `sessions/` 不在／設定錯（沒查成）；`[agora] Drive 上找不到 sessions/，<說明>` |
| `none` | `orphans` | `state == "orphans"`、`has_local=False` | 1 | 雲端只剩孤兒檔 |
| `none` | `deadline` | `DeadlineExceeded`（含 `gone` 探測逾時）、`has_local=False` | 11 | 同時保留 `agora-deadline` |
| `none` | `rate_limited` | `RateLimited`（含 `gone` 探測限流）、`has_local=False` | 12 | 同時保留 `agora-rate-limited` |

嚴格 regex：
```
^agora-read-source agora:[0-9A-HJKMNP-TV-Z]{26} source=(cloud|local|none) reason=(current|updated|throttled|local_write|offline|unreadable|empty|unfinished|gone|no_sessions|orphans|deadline|rate_limited)$
```

### 3.2 `no_sessions` 判斷方式

- **正常路徑零額外呼叫**：只有在 `refresh_one()` 回 `"gone"` 時，才做一次輕量非遞迴遠端檢查（例如 `lsjson gdrive: --dirs-only` 確認 `sessions` 目錄是否存在）。
- 若 root 本身 `rc=3`／`directory not found` 或列表不含 `sessions` → `reason=no_sessions`（並印 `[agora] Drive 上找不到 sessions/，<說明>`）。
- **若該次檢查本身失敗（`offline`／`unreadable`／`deadline`／`rate_limited`）：絕不誤報為 `gone` 或 `no_sessions`，改依該失敗原因回對應 `reason`。**
- `gone` 只代表「`sessions/` 在，這一筆不在」。

### 3.2b `local_write` 語意修正：兩條 `return "local"` 路徑與 `show` 的定向檢查

讀 `src/agora/store.py` 的 `refresh_one()` 共有兩處 `return "local"`：
1. **`store.py:2768-2769`（未查 Drive）**：`if pending(): return "local"`（`local_write_pending` 或 `continuing` 成立），連 `Drive()` 都沒建就返回。
2. **`store.py:2815-2816`（已查 Drive）**：`if pending() or index.md5(ulid) != before_row or mirror_md5() != before_mirror: return "local"`，已經完成 `_directed_look`、下載、md5 核對、標頭解析後，寫入鏡像前發現本機變動而保留本機。

**為什麼只拆 `reason` 不夠（`mylinuxpool-arch-w5-84` 說明，PM 同意照此評估）**：
PM 開著時，其 session 持續持有 `agora continue` 鎖，因此 `continuing()` 永遠為 True。若 `show` 在 `pending()` 時跳過 Drive 查詢，sidecar 換新對話前每次讀 PM 都會拿到「未查過」：放行就偵測不到 Drive 離線，擋下就永遠無法換 PM（退步於 `5449556a`）。

**定案規則（只改 `show` 這條路，不動寫入前的 `refresh_one`）**：
1. 到期、本機沒有該 id、或有 `skipped` 記號時，即使 `pending()` 成立（outbox 有該 id 或 `continue` 持鎖），`show` 仍對該 id 做一次定向 `_directed_look`（**不下載、不覆蓋本機**）：
   - 查得答案（`alive`、`empty`、`orphans`，或 `gone` 且 `sessions/` 存在）→ 印本機副本、`source=local reason=local_write`（語意：查過 Drive，保留本機寫入）。
   - `gone` 且 `sessions/` 不在 → `source=local reason=no_sessions`（並印 `[agora] Drive 上找不到 sessions/，`）。
   - 查失敗 → `source=local reason=offline|unreadable|deadline|rate_limited`（照印三句舊前綴）。
2. 還在節流時間內、未查 Drive → 一律 `source=local reason=throttled`（即使 `pending()` 成立也一樣）。因此「沒查過 Drive」只有 `throttled` 一種。
3. 本機沒有副本（`has_local=False`）且 `pending()` 成立：
   - 已在這台排入垃圾桶佇列且 Drive 查得答案 → `source=none reason=gone`（exit 1）。
   - 其他（例如 `pending-index` 尚未補好）→ `source=none reason=unfinished`（exit 1）。
   - 查失敗則照失敗原因回 `offline`／`unreadable`／`deadline`／`rate_limited`／`no_sessions`。
   - 因此**絕不會出現 `source=none reason=local_write`**。
4. 格式與 `reason` 集合完全不變（仍為 22 組 `source×reason` 合法向量）。

### 3.3 exit 2（`has_local=False`）的處理

最小做法：不另發明新格式，直接在同一行 `agora-read-source` 回 `source=none reason=unreadable` 或 `source=none reason=empty`（~5 行程式碼）。

## 4. `capabilities --json`

在 `src/agora/fingerprint.py`：
- `capabilities.version`: `21` → `22`
- `cli.show_read_source_line`: `True`
- `schema_version` 維持 `1`。

## 5. 相容表（可直接貼進 PR）

| 組合 | `show` | `search --json` | 結論 |
|---|---|---|---|
| **舊 sidecar ＋ 新 agora（含 #1050）** | **已改回三句舊前綴**（`連不上 Drive，改查本機索引：`、`讀不到，先跳過：`、`Drive 上找不到 sessions/，`），舊 sidecar（#3195）照舊擋住；多一行 `agora-read-source` 會被忽略 | `#1048` 的 `bg_sync_error_note` 句尾在 `--json` 已移除、無新標記，與 `5449556a` 一致 | **安全** |
| **舊 sidecar ＋ 未含 #1050 的 `182b99f7`** | 前兩句已改、第三句不印，舊 sidecar 會把本機舊副本當雲端答案 | `#1048` 句尾會讓查無對話變 `SearchUnavailable` | **不安全（禁止釘 `182b99f7`）** |
| **新 sidecar ＋ 舊 agora（`5449556a`）** | `capabilities` 沒有 `show_read_source_line: true`，sidecar 自動走舊字句相容路徑 | 無新標記、無 `#1048` 句尾 | **安全** |
| **新 sidecar ＋ 新 agora（含 #1050）** | `capabilities.cli.show_read_source_line == true`，只讀 `agora-read-source`，不再比對中文句子 | 同左 | **目標狀態** |

**Mac 換版順序**：**先換 sidecar、再換 agora，退回相反；相容表顯示 agora 含 #1050 時兩種順序都安全**。

## 6. `search` 不加標記的說明

- sidecar 開新對話前的搜尋**不帶 `--strict`**，因此結束碼幫不上；但把 `search --json` 的 `#1048` 句尾拿掉後，行為與現行釘版的 `5449556a` 完全相同，不會變差。
- `mylinuxpool-arch-w5-84` 已確認：**`search` 這次不加標記夠用**。

## 7. 契約（C-1050-1…C-1050-10）

| 編號 | 契約 | 怎麼測 | 怎麼改壞會轉紅 |
|---|---|---|---|
| C-1050-1 | `show session`（預設／`--fingerprint`／`--raw`／`--no-sync`）每次結束在 stderr 恰好印一行合法 `agora-read-source` | 分別跑 exit 0 與 exit 1/2/11/12/13，assert 行數 `== 1` 且過 regex | 漏印、印兩次、或 regex 不符 |
| C-1050-2 | `show` 未到期且本機已有時輸出 `source=local reason=throttled`（與 `source=cloud` 分開） | 本機有 session 且 `last-sync` 在節流窗內，assert `throttled` | 錯標成 `cloud` |
| C-1050-3 | `show` 各 `local`／`none` 狀態輸出對應 `reason`（含 exit 1 的 `gone`／`orphans`／`unfinished`／`no_sessions` 與 exit 2 的 `unreadable`／`empty`） | 參數化測試注入 fake `refresh_one`／`failed_err`／`RemoteStop` | 漏分支或折疊不同原因 |
| C-1050-4 | `sessions/` 不見或 root 不存在時輸出 `reason=no_sessions`；`sessions/` 存在但單筆不見時輸出 `reason=gone`；`gone` 檢查自己失敗時回 `offline`／`unreadable`／`deadline`／`rate_limited`（不回 `gone`）；正常路徑不增加 rclone 呼叫 | 以 `fake_rclone.py` 測四種情況並數呼叫次數 | 合併成 `gone`、吞掉探測失敗、或在 `current` 多呼叫一次 |
| C-1050-5 | `show` 三句舊 stderr 前綴回歸：`offline` 印 `[agora] 連不上 Drive，改查本機索引：`、`unreadable`/`empty` 印 `[agora] <ULID> 讀不到，先跳過：`、`no_sessions` 印 `[agora] Drive 上找不到 sessions/，` | 分別觸發三種路徑並斷言 `line.startswith(...)` | 改回 `182b99f7` 新句或漏印 `no_sessions` 句 |
| C-1050-6 | `--local-only` 與 `--remote` 不印 `agora-read-source` | 跑兩種旗標，assert `"agora-read-source" not in stderr` | 在 `_main` 誤印 |
| C-1050-7 | `search --json` 不接 `#1048` 的 `bg_sync_error_note` 句尾；不帶 `--json` 與 `show` 照舊保留 | 寫入合法 `bg-sync-error` 檔後分別跑 `search --json`、`search`、`show` | 無條件附加 `note` 或把不帶 `--json`／`show` 也拿掉 |
| C-1050-8 | `capabilities --json` 含 `capabilities.version >= 22` 與 `cli.show_read_source_line == true` | 呼叫 `cmd_capabilities(["--json"])` 驗證 | 漏鍵、非 `True` 或未升版 |
| C-1050-9 | 標記行不含 session 內容、路徑或 rclone／例外原文；改動 `[agora]` 人讀句子後標記測試仍全綠，移除標記則轉紅 | 塞哨兵字串進 body 與 `StoreError`，驗證不含哨兵且只斷言標記行 | 把例外文字塞進 `reason` 或讓標記測試依賴中文字句 |
| C-1050-10 | 測試載入共用向量檔 `tests/fixtures/read_source_vectors.json`（由實作 PR 落地），驗證所有合法 `source×reason` 與壞行 | 參數化讀取 JSON 向量，合法全過、壞行全拒 | 漏向量、改格式或放寬解析規則 |
| C-1050-11 | `show` 到期且 `pending()` 成立（outbox 有該 id 或 `continue` 持鎖）仍做一次定向 `_directed_look`（不下載、不覆蓋）：Drive 不通 → `source=local reason=offline`＋`[agora] 連不上 Drive，改查本機索引：`；Drive 正常 → `source=local reason=local_write`；節流內 → 一律 `throttled` | 以 fake Drive 分別測「離線＋outbox」「離線＋continue 持鎖」「正常＋outbox」「正常＋continue 持鎖」「節流內＋outbox」 | 跳過查詢直接回 `local_write`、覆蓋本機、或在節流內回 `local_write` |

## 8. 共用測試向量檔規格

路徑（由 #1050 實作 PR 建立並納入測試）：**`tests/fixtures/read_source_vectors.json`**

每筆結構：`{"line": "<標記行原文>", "valid": true|false, "source": "<cloud|local|none|null>", "reason": "<reason|null>", "exit_code": <int|null>}`

涵蓋範圍：
- 合法：全部 22 組 `source×reason`（`cloud`: 2、`local`: 11、`none`: 9），各自附預期結束碼（`0`／`1`／`2`／`11`／`12`／`13`）。
- 壞行：多空白（雙空白／前後空白）、未知 `reason`、未知 `source`、`id` 不是合法 26 字元 Crockford base32 ULID、缺少 `agora:` 前綴、非法 `source×reason` 組合（例如 `source=cloud reason=offline`、`source=none reason=throttled`）。

## 9. 捨棄的方案

1. 延伸 `agora-remote-offline`／`agora-deadline`／`agora-rate-limited`（語意衝突）。
2. 改 stdout 格式（破壞 `--raw`、`--fingerprint`、`search --json` 契約）。
3. 本 PR 加 `search` 標記或共用 opt-in 旗標（PM 裁定縮小範圍，避免拖延 2026-12-30 12:00Z 時限）。
4. 只修中文句子、不加機器標記（仍是脆弱的自然語言耦合）。
