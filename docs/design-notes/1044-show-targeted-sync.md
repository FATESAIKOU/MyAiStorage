# #1044：`show session` 定向刷新、背景同步交接與分批接續

- 工單：MyAiStorage#1044（c；架構師已核准附必改）
- 狀態：定稿（依架構師審查定案；PR-1 先解開 `show`，PR-2 接分批與背景失敗紀錄）
- 證據標記：**讀碼**（附檔案與行號）／**實測**（issue #1044 留言 `diag1044.py`）／**推論**／**未驗**。

## 0. 結論

1. **`show session <id>`（非 `--local-only`／`--remote`）不再跑整輪同步**：節流窗內零次 Drive 呼叫；到期、本機沒有該 id、或該 id 有 `skipped` 記號時，重用 `store.refresh_one` 做一次定向查（`lsjson sessions/<ulid>`，需要時一次 `copyto`）。`last-sync` 不碰；定向查不持 `inflight`，只有 offer 會短暫探測它，由背景子行程持鎖同步。`cloud_missing`：定向查下載並成功索引雲端版本時，`index.put` 會清掉錯的標記（雲端其實有）；`gone`／`orphans` **不新增**標記（詳見 §3、§6）。
2. **背景整輪同步由 `store.offer_background_sync` 統一觸發**：重用 `_spawn_background_sync`、`inflight` 鎖與 `sync_child --background`（900 s 期限）。重試間隔＝`max(BG_SYNC_RETRY_S, sync_throttle_seconds())`。兩個呼叫端共用同一個 helper，且都不等它，但**呼叫的情形不同**：`show`（到期、本機沒有該 id 且定向查一般失敗或 `empty` 時也算）**期限用完不呼叫**；`search --strict` 的整輪**期限用完會呼叫**。兩者的限流（`RateLimited`）與離線一律不呼叫。呼叫之後是否真的啟動，由 helper 看到期、inline、重試間隔、鎖與 spawn 結果決定。
3. **`refresh_one` 加可選 `on_failed` 掛勾**：交出造成 `"failed"` 的 `StoreError`，供 `show` 維持 `#744 C-7` 的 exit 11／12／13／1／2 對映。
4. **整輪同步分批接續（PR-2）**：留在 `_sync_round` 呼叫端（`download_many` 不改），批次上限 `BULK_BATCH_SIZE = 200`，實際大小跟剩餘期限算（`BULK_FILE_SECONDS = 1.0` 秒／檔，**估算值**：Mac 復原實測約 1.02 秒／檔，這個值只決定一批排幾筆，**不保證每一批都在期限內做完**；切斷由 #744 的既有行為收斂），ULID 反向（新在前）。
5. **背景失敗紀錄（PR-2）**：`sync_child --background` 在本輪結束時 `last-sync` 沒前進就原子寫入 `<state>/bg-sync-error`（僅類別與 UTC 時刻，不含 id／路徑／rclone 原文）；`_sync_round` 完成處刪除它。

## 1. 誰會讓 `last-sync` 前進與殘留語意

只有 `store._sync_round` 成功跑完列表、下載與確認後才寫 `last-sync`（`store.py:5415`；逾時則 `:5554` 提早 `raise`，不更新）。

- **期限／限流切斷（`RemoteStop`）**：`download_many` 的 `except StoreError`（`store.py:1169`）會先 `_publish` 這一批裡 md5 相符的再丟；`_sync_round`（`:5497-5501`）接著把已發布者 `index.put`（`:5550`），最後 `raise`（`:5554`）。**mirror 與索引都留下部分成果，只有 `last-sync` 不前進。**
- **外部 SIGKILL／行程被砍**：`_publish` 與 `index.put` 都沒跑，**只有 `staging` 留下**。下一輪要把同一批名字重新送進 rclone 解析（`--no-traverse --checksum`）才會發布。

改完後由 `sync_child --background`（900 s）負責收斂；PR-1 讓 `show` 與未完成的 `search --strict` 都會呼叫 `offer_background_sync`，PR-2 加上分批與 `bg-sync-error`。

## 2. 分批接續（PR-2）

- **速率與批次大小**：`need ≤ BULK_FILES_FROM_MAX`（2000）走 `--files-from --no-traverse --checksum`。Mac 復原實測（2026-12-29，issue 留言 8173547285）：**1,345 筆下載 1,370 秒（約 1.02 秒／檔）**、列表 67.5 秒、總共 1,527 秒。900 秒背景輪扣掉列表只夠約 800 筆，因此分批接續是必要的。改由剩餘期限決定：
  ```python
  BULK_BATCH_SIZE = 200
  BULK_FILE_SECONDS = 1.0

  def _bulk_batch_size(deadline: Deadline | None, left: int) -> int:
      if deadline is None:
          return min(left, BULK_BATCH_SIZE)
      return max(1, min(left, BULK_BATCH_SIZE, int(deadline.remaining() / BULK_FILE_SECONDS)))
  ```
- **位置與簡化**：分批迴圈放在 `_sync_round` 的 `if len(changed) > 1:` 區塊（`store.py:5489-5503`），**不做「每批 `index.put`」**也不搬移逐筆迴圈；`download_many` 每次呼叫結尾已 `_publish`，索引補寫由原本的單圈完成。
- **順序**：`left.sort(reverse=True)`（ULID 反向：新的在前），確保 60 秒輪次先落地最新對話。
- **邊界**：`need > 2000` 不分批（避免每批重列整棵樹）；`need ≤ 9` 不湊批；`_staging_lock` 每批取放一次（接受）。
- **進度**：`last-sync` 維持「完整一輪」語意；不加新進度檔，直接看 `index.sqlite`、`mirror` 與 `download-staging` 筆數變化。

## 3. `show` 的呼叫量、順序與失去的副作用

- **呼叫規則**：`sync_due(paths)` 為 False（節流窗內）時，且本機有該 id、無 `skipped` 記號 → **零次 Drive 呼叫**。到期、本機沒有、或有 `skipped` 記號時才呼叫 `refresh_one`。
- **呼叫順序**：`Index`＋`index_pending` →（條件成立時）一次 `refresh_one` →（到期、非離線、非 inline、間隔到了）`offer_background_sync` → 印文件／警告。
- **界線**：`show` **不寫 `last-sync`、不 kick 上傳器、不 `_index_outbox`；定向查不持 `inflight`，也不持鎖跑整輪**（offer 只短暫探測 `inflight`，由背景子行程持鎖同步）。`cloud_missing` 不是一概不碰：定向查下載並成功索引雲端版本時，`index.put` 會清掉一個**錯的**標記（雲端其實有，這是好的副作用，`store.py:2754`）；`gone`／`orphans` **不新增**標記（本次定向查的「不在」不是完整列表的證據）。先前已由完整列表標記的 id 照舊警告，見 §6。`show` 的定向查與背景輪可以重疊，防護沿用 #824（`_local_ahead` 與 `refresh_one` 的最後一次本機重讀）。
- **整庫列表次數與多行程並發**：穩態每 `SYNC_THROTTLE_S`（300 s）最多 1 次；背景重試間隔為 `max(BG_SYNC_RETRY_S, sync_throttle_seconds())`。並發多起一個短命 `sync_child` 時，因子行程的 `sync` 是 `throttle=True`，遇 `busy` 會立即返回（0 次 rclone）。
- **已知限制**：
  - `show --no-sync` 仍會定向查這一個 session（不改 #744 C-2）。
  - `refresh_one` 的 `os.replace` 與 `index.put` 不是跨檔原子（#824 K1）。
  - `refresh_one` 對「索引列有、但 `cloud_missing` 標記在，而雲端其實有」的 id 會下載並 `index.put`（`store.py:2754`），順帶清掉一個錯的「雲端沒有」標記；這與「`gone` 不新增標記」是同一個界線的兩面（只清錯的、不新增未經完整列表確認的）。

## 4. 呼叫端需求對照

| 呼叫端情境 | 指令 | 外層時限 | 只需要單筆？ | 改後行為 |
|---|---|---|---|---|
| 切換新對話讀標頭與指紋 | `show session <id>` / `--fingerprint`（先 `--local-only`） | ~50 s | 是 | 單筆定向查，數秒內回傳 |
| 切換流程整庫同步 | `search session --strict --limit 1 --json` | 170 s（指令自身 `AGORA_REMOTE_DEADLINE_SECONDS`＝60 s） | 否 | 大積壓下每次仍可能 exit 11，但會呼叫 `offer_background_sync` 交給 900 s 背景輪追上 |
| 背景更新者 | `search session --limit 1 --strict` | 120 s（指令自身 60 s） | 否 | 同上 |
| 開 PM 召回 | `search … --no-sync` | — | 否 | 不碰 Drive，靠背景／他端跑完 |
| memrecall | `search … --no-sync`、`show <id> --local-only` | — | 是/否 | 不碰 Drive，靠背景／他端跑完 |

## 5. 為什麼停在 12-25 附近

- **有證據**：`#835`（12-18～12-19）10,982 個 session、整庫列表 22–26 s、11.6 MB；`12-29` Mac 實測 15,326 個 session、列表 39.8 s（復原腳本實測列表 67.5 s、1,345 筆下載 1,370 s／約 1.02 秒每檔、總共 1,527 s，issue 留言 8173547285）。`bg-sync-attempt` 停在 12-24，`stale-attempt` 在約 20 小時前被寫一次。`#824`（12-19）讓寫回不再順帶跑整輪，減少同步機會；worker 為 12-23 版無 `#985`，故 `#985` 不是 worker 停住的原因。兩台不同機器，列表秒數不能直接相比。
- **未驗**：12-25 當下跨過門檻的具體事件。

## 6. `show session <id>` 結束碼表（非 `--local-only`／`--remote`）

| 情況 | 結果 |
|---|---|
| 本機有列，回 `local`／`current`／`updated`／`unfinished`／`failed`／`empty` | **0**，印本機版本；`failed` 依 `on_failed` 分類印一行 |
| 本機有列，回 `gone`／`orphans` | **0**，印本機版本；**這次的 gone／orphans 不新增標記，也不因此印 `cloud_lost`；先前已標記 `cloud_missing` 的照舊印**（那個標記是先前完整列表加定向查確認過的，警告仍然正確，與改動前相同） |
| 本機沒有，回 `updated`／`current` | **0** |
| 本機沒有，回 `local` | **1**「找不到」 |
| 本機沒有，回 `gone`／`orphans` | **1**「找不到」 |
| 本機沒有，回 `unfinished` | **1**「找不到」＋`[agora] <ulid> 還沒寫完（raw 不在或 md5 不符），下次再試` |
| 本機沒有，回 `failed`／`empty` | `classify`＝offline ⇒ **13**＋`agora-remote-offline <id> rc=<n>`；其他 ⇒ **2**＋`[agora]`（不是 1），**先 offer 一次到期背景輪再回報**（離線、限流、期限、`--no-sync` 不 offer；inline 不啟動） |
| 期限用完／限流（`RemoteStop`） | 本機有 ⇒ **0**＋`agora-deadline show <id> …` 或 `agora-rate-limited …`；本機沒有 ⇒ **11／12**，stdout 空 |
| `--local-only`、`--remote` | **不變**（exit 9／10、14、`--local-only` 零 Drive 呼叫） |

## 7. 契約與 PR 切分

| 編號 | 契約 | 測試重點 |
|---|---|---|
| C-1 | `show` 節流窗內零次 Drive 呼叫（無 pending 時）；過期只查該 ulid、無 `-R`、不寫 `last-sync` | 整庫列表延遲或失敗仍成功，`calls.log` 無 `-R`、`last-sync` 不變 |
| C-2 | 本機沒有的新 id 定向查＋必要時一次 `copyto`，無 `-R`，索引收進它 | 假 Drive 有該 id、本機無；exit 0 |
| C-3 | §6 結束碼表（11/12/13/1/2/0 與 `agora-*` 標記） | 涵蓋有本機／無本機 × 離線／其他、期限、限流、gone、unfinished |
| C-4 | `sync_age > 3600 s` 或從未同步時 `show` 印一句過舊警告（結束碼不變）；`≤ 3600 s` 不印；PR-2 另在句尾帶 `bg-sync-error` | 設 `last-sync` 7200 s 前、無 `last-sync`、3000 s 前各一格 |
| C-5 | `show`（先查後起；含本機沒有該 id 而定向查一般失敗或 `empty` 的那一次）與 `search --strict`（整輪失敗後）都透過 `offer_background_sync` 觸發背景。**分開寫**：`show` **期限用完不呼叫**；`search --strict` **期限用完會呼叫**（那是它收斂的唯一入口）；**兩者的限流（`RateLimited`）與離線都不呼叫**，`show --no-sync` 也不呼叫。呼叫後，未到期、inline、間隔 `max(BG_SYNC_RETRY_S, sync_throttle_seconds())` 內、鎖被占或 spawn 失敗時不啟動 | monkeypatch `_spawn_background_sync`；`show` 的限流、離線、期限、inline、`--no-sync` 各一格不啟動；strict 期限用完一格會 offer（條件允許才啟動） |
| C-6（PR-2） | 分批接續：上限 200、跟剩餘期限算、ULID 反向（新在前）；期限切斷留 mirror 與索引；SIGKILL 留 mirror／staging，下一輪無 copy 補齊索引 | 假 rclone 驗證兩格 |
| C-7（PR-2） | `sync_child --background` 結束時 `last-sync` 沒前進就寫 `bg-sync-error`（僅類別＋UTC）；`_sync_round` 完成處刪除 | 行程內呼叫 `sync_child.main(["--background"])` |

- **PR-1**：`refresh_one` 的 `on_failed`、`offer_background_sync`＋`background_sync_interval_seconds`、`cmd_show` 改寫＋過舊警告（含從未同步）、`cmd_search` `--strict` 觸發背景、刪 `_sync_for` 與改 8 個測試檔、文件（README、overview、decisions）。
- **PR-2**：分批接續（C-6）＋`bg-sync-error`（C-7）＋`search` 過舊警告尾接 `bg-sync-error`。
- **換版**：需更新下游 worker 映像裡的 agora commit 釘選，以及 Mac 上另外安裝的那一份；**PR-1 合入後即可先換一次**。
