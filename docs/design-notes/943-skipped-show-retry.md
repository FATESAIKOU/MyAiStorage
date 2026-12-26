# 同步跳過的 session：節流窗內 `show` 重查一次（#943）

- 工單：#943（層級 d，維持 d）
- 基準：`0d37968b`
- 狀態：**設計，未實作**
- 作者：anthropic/claude-sonnet-5-6（架構師親寫）。需非作者審查。

## 0. 判斷點

| 編號 | 內容 | 建議 | 決定者 |
|---|---|---|---|
| J-943-1 | 有記號的 id 怎麼重試：定向重查這一個（`store.refresh_one`），或照工單「做法」做一次完整同步 | 定向重查 | PM |
| J-943-2 | 「解析失敗」那一支：今天 `show` 是 rc 2、拿不到舊版（第 1 節）。完成判準第 2 條「回舊版」限定下載失敗；解析失敗只加重查，壞檔蓋掉鏡像舊版另開 d 單 | 照此 | PM |
| J-943-3 | 「記號移除」以「索引那一列的 md5 一變，記號就失效」實作；檔案裡的條目在下一輪跑完時清掉。寫入端都不改 | 接受 | PM |
| J-943-4 | 記號檔寫不進去：不報錯、不印行（等同今天） | 接受 | PM |

## 1. 問題

讀碼確定：

- `_sync_round` 逐筆下載或解析 `session.md` 失敗時印 `讀不到，先跳過`、`continue`（`store.py` 約 5366），整輪照樣寫 `last-sync`。「讀不到」只有這一個跳過點；「還沒寫完」會 `index.drop`（`show` 本來就會完整同步），本機較新與 outbox 兩條是本機版本較新。
- `cmd_show` 經 `_sync_for`，節流窗內且索引有這一列就不碰 Drive。

暫存副本加假 rclone 重現（基準 `0d37968b`）：

| 跳過原因 | 節流窗內 `show` |
|---|---|
| 下載失敗 | rc 0、舊版、stderr 空、rclone 0 次（工單的症狀） |
| 解析失敗 | rc 2、`檔案開頭不是 header（---）`、rclone 0 次 |

解析失敗時，新的壞檔已下載到鏡像路徑、蓋掉舊版；索引只存正規化後的搜尋文字，拼不回原文。所以這一支今天不是靜默回舊版，本單也救不回舊版。

## 2. 做法與取捨

| 候選 | 取捨 |
|---|---|
| **A. 記號＋`show` 定向重查（建議）** | 一次資料夾查詢加一次下載，只動這一個 session；重用 #824 的 `refresh_one`；不動 `last-sync`、`_sync_for` |
| B. 記號＋`show` 做完整同步（工單做法） | 一次完整列表（D-42 記的真 Drive 值是 24–55 秒，`show` 預設期限 60 秒）；一直壞的 session 每次 `show` 都付一次 |
| C. 有跳過就不寫 `last-sync` | 工單已否決：一直壞的 session 會讓節流永遠失效 |

PM 若選 B：改成在 `_sync_for` 加一個只有 `show` 傳的旗標，C-943-2、3、9 的「定向重查」換成「完整同步」，其餘不變。

## 3. 模組切割與介面

公開介面（指令、旗標、exit 碼、stdout）不變。

| 模組 | 改動 | 不做 |
|---|---|---|
| `store`：狀態檔 `<state>/skipped.json` | `{"version": 1, "sessions": {ulid: md5}}`；`md5` 是該輪開始時索引那一列的值（`before`），沒有列是 `""` | 不進索引 schema |
| `store`：`_skipped(paths)` | 讀；讀不了、不是預期形狀一律回 `{}`（照 `_unfinished`） | 不印訊息 |
| `store`：`skipped_before(paths, index, ulid) -> bool` | 有條目且 `(index.md5(ulid) or "") == 條目的 md5` | 不寫任何東西 |
| `store`：`_sync_round` | 跳過點收集；寫 `last-sync` **之前**、listing 完整（`not missing`）時整份改寫；新舊相同不寫；`OSError` 吞掉 | 跳過、下載、索引的行為不變 |
| `cli.cmd_show` | 見下 | `_sync_for`、其他指令不改 |

整份改寫的內容：本輪跳過的 id，加上舊條目中「資料夾在列表裡但沒列到 `session.md`」的 id（這輪沒讀它）。其他舊條目丟掉：讀成功、本來就是最新、完整列表沒有它、本機較新。

`cmd_show`：在 `_header_for` 之後、輸出之前，若 `_sync_for` 沒有因 `RemoteStop` 結束且 `skipped_before` 成立：

1. `store.refresh_one(paths, index, ulid, deadline=d)`。
2. `updated`：重取 header，往下照常輸出。
3. `current`、`local`：照常輸出，不印。
4. 其他（`failed`、`unfinished`、`gone`、`orphans`、`empty`）：stderr 印 `[agora] <ulid> 讀不到，先跳過（這次沒拿到新版）`，照常輸出本機版。
5. `RemoteStop`：走既有的逾時／限流路徑（marker、「顯示的是本機的版本」、rc 0）。

不必判斷節流窗：窗外那次 `_sync_for` 剛跑過一輪又跳過時，多查一次是可接受的成本；因 `inflight` busy 沒跑時，這次重查補上。

依賴方向：`cli → store`，不新增模組，無環。SOLID：記號的讀寫與判斷都在 `store`（單一職責、同 `unfinished.json` 的層次），`cli` 只問一個布林；`refresh_one` 原樣重用，不改其契約。

## 4. 精簡、限制

- 重用：`refresh_one`、`_unfinished` 的讀法、`write_atomic`、既有逾時路徑。估計 `store.py` 約 25 行、`cli.py` 約 12 行、測試約 120 行。
- 略過：重試退避、記號的過期、TUI 提示、解析失敗時保留舊鏡像（J-943-2）。
- 兩輪同時跑完時後寫者勝，可能蓋掉另一輪剛記的 id；與 `last-sync` 本身的競態同一級，下一個到期輪修正。
- 一直讀不到的 session，每次 `show` 多一次查詢與一次下載嘗試。
- 升級前已經跳過的 session 沒有記號，要等下一個到期輪。
- 真 Drive 的耗時沒有量。

## 5. 介面契約

前置：假 rclone；「節流窗內」＝`last-sync` 剛寫；下載失敗以讓 `copyto` 失敗製造（單筆變更不走批次）。

| 編號 | 輸入 → 輸出 | 今天 |
|---|---|---|
| C-943-1 | 跑完的一輪（listing 完整）跳過某 id → `skipped.json` 有它，且寫在 `last-sync` 之前 | 沒有記號 |
| C-943-2 | 下載失敗被跳過、之後 Drive 恢復，節流窗內 `show`（含 `--fingerprint`） → 新版、rc 0、索引更新 | 舊版 |
| C-943-3 | 同上但仍下載失敗，節流窗內 `show` → 舊版、rc 0、stderr 有 `讀不到，先跳過` | 舊版、無提示 |
| C-943-4 | 索引那一列之後被寫入（同步讀成功，或本機寫回 `remember`） → 節流窗內 `show` 是 0 次 rclone；下一輪跑完、或完整列表已沒有該 id → 條目從檔案消失 | 不適用 |
| C-943-5 | 沒記號的 id，節流窗內 `show` → 0 次 rclone | 相同 |
| C-943-6 | listing 失敗（離線）、沒有 `sessions/`、或該輪因 `RemoteStop` 中止 → `skipped.json` 不變 | 不適用 |
| C-943-7 | `skipped.json` 是壞 JSON、非預期形狀、或是一個目錄 → `show`、`search` 不報錯、行為同沒記號；同步照樣寫 `last-sync` | 不適用 |
| C-943-8 | 有記號的 id，節流窗內 `show` 以外的指令 → 行為與 rclone 呼叫不變；`show` 的重查不改 `last-sync` | 相同 |
| C-943-9 | 重查時期限用完或限流 → 本機版、rc 0、既有 marker 與「顯示的是本機的版本」 | 不適用 |
| C-943-10 | 解析失敗被跳過、之後 Drive 上修好，節流窗內 `show` → 新版、rc 0 | rc 2 |

## 6. 測試策略

- 新檔 `tests/unit/test_skipped_show_943.py`，沿用 `test_bulk_files_from_835.py` 的 `drive`、`session_on_drive`、`calls`；走 `cli.main`，不 mock `refresh_one`（C-943-9 可直接讓它拋 `RemoteStop`）。
- 改壞驗證：拿掉 `cmd_show` 的重查 → C-943-2、3、10 轉紅；`skipped_before` 不比 md5 → C-943-4 轉紅。
- 回歸：#744、#800、#824、#835、#870、#873 的既有測試。

## 7. PR 切分

一個 PR：`store.py`、`cli.py`、測試、本文件與 D-943-1 標記已實作。
