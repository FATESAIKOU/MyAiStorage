# 985：索引過舊後，帶期限的前景同步永遠補不完

狀態：設計 v2（作者模式，架構師親寫）。v1 經非作者審查（高 3、中 4）與 PMO 兩個條件後改版，逐條回應見 §8。修訂 #870（D-870-1）的同步策略。以 origin/main `fb4d90f7` 讀碼。

## 0. 結論

1. 過舊（距 `last-sync` > 3600 s）時，兩個觸發點把一輪同步交給 #870 既有的分離背景行程（期限 900 s）：
   - **A（帶期限的讀取）**：`store.sync` 的整輪超過期限 → 放掉 `inflight` 之後起背景行程，原例外照丟、不多印字。
   - **B（一般 `search`）**：過舊時仍先前景同步；**過舊後已有一輪沒跑完**（被砍、逾時、離線）→ 改起背景行程、用本機索引回答並印年齡。
2. 一個計數檔 `<state>/stale-rounds`：過舊時每開始一輪加一，任何一輪完成就刪掉。B 用它判斷，一般 `search` 在它 ≥ 2 時印警告（PMO 條件 2）。
3. 完成判準（PM 裁定）：**只保證「能在背景 900 s 內、且每次 rclone 呼叫在其上限內完成」的那一輪**。超出的是已知限制，靠上面的警告看得到；不做跨輪進度機制。
4. 其他指令的資料來源、輸出、結束碼、期限不變（§3.4）。
5. `src/` 約 +45／−10 行（`store.py`、`sync_child.py`）；`cli.py`、`inflight.py` 不改；單一 PR。

## 1. 現況（讀碼）

| 讀取 | 同步 | 期限 | 過舊時的結果 |
|---|---|---|---|
| `search --strict`、`delete`、CAS `edit`、寫回的 `_write_target` | `store.sync`（不節流） | 有 | 整輪超過 → 失敗，`last-sync` 不動，沒有人接手 |
| `show`（`_sync_for`） | `store.sync(throttle=True)` | 60 s | 整輪超過 → 有本機版就顯示本機版（exit 0），沒有人接手 |
| 一般 `search` | `sync_or_defer` | 無 | 超過 3600 s 就在前景跑完整輪；呼叫端自己的逾時把它砍掉就什麼都不留（工單推論） |

工單實測：停約 55 小時後，一輪 436 s（一台）、51 s（另一台）。本文沒有重新量真 Drive。

## 2. 介面與模組切割

沒有公開指令、旗標、環境變數或結束碼的改動。

| 模組 | 改動 |
|---|---|
| `store.sync` | 新關鍵字參數 `background: bool = False`（只有背景行程傳 True）；過舊時開始前把 `stale-rounds` 加一；帶期限的過舊讀取不讓路（§3.3）；`with inflight.hold` **之外**接 `DeadlineExceeded`：過舊、非 `background`、`AGORA_SYNC` 不是 `inline` → `_start_background_sync`，然後 `raise` |
| `store._sync_round` | 寫完 `last-sync` 之後刪 `stale-rounds` |
| `store._stale_rounds(paths) -> int` | 讀計數；沒有、讀不到、不是整數 → 0 |
| `store._start_background_sync(paths) -> "recent" \| "started" \| "failed"` | 由 `sync_or_defer` 尾段抽出：`bg-sync-attempt` 60 s 內不重起，否則 `_spawn_background_sync` |
| `store.sync_or_defer` | 見 §3.2 |
| `sync_child.py` | `--background`：`store.sync(..., throttle=True, kick=False, background=True)`，其餘不變；不帶旗標（互動介面用的）行為不變 |

依賴方向與 origin/main 相同（`cli → store → inflight`、`sync_child → store`）。不新增鎖、不新增依賴邊。

## 3. 行為

過舊＝`sync_age` 有值且**嚴格大於** `BACKGROUND_MAX_AGE_S`。從未同步（沒有年齡）與時戳在未來（年齡為負）都不算過舊：行為與現況相同。

### 3.1 A 與背景行程

- 放在 `store.sync`：`show` 自己吞掉逾時，放在 CLI 最外層看不到。
- 放在 `with` 之外：子行程起來時父行程已放掉 `inflight`。
- 子行程沿用 #870 的讓路（`throttle=True`）：`inflight` 被持有或未到期就結束、不碰 Drive。**單一實例就是既有的 `inflight`**。起得出子行程表示 `bg-sync-attempt` 寫得進狀態目錄，所以鎖目錄存在。
- 子行程 `kick=False`（PM 裁定）：不啟動上傳器，`delete` 逾時後不會因救援而送出待刪版本。`background=True`：自己逾時不再起下一個。
- 突發上限：`bg-sync-attempt` 的判讀與寫入不是原子的，N 個同時逾時的呼叫最多起 N 個子行程；拿不到 `inflight` 的立即結束（0 次 rclone）。

### 3.2 B：一般 `search`

```
未到期或 AGORA_SYNC=inline                  → 照舊
從未同步、索引空、或（過舊且 stale-rounds=0） → 照舊前景
其餘（未過舊；或過舊且 stale-rounds≥1）       → index_pending，然後：
    過舊且 stale-rounds≥2 → 印警告
    inflight 忙          → #873 那行（過舊時句尾加「（上次同步在 N 分鐘前）」）
    否則先 kick_uploader（子行程不再做這件事），再 _start_background_sync：
        failed  → 退回前景（C-870-17）
        started → #870 那行「到期的同步改在背景進行…（上次同步在 N 分鐘前）」
        recent  → 過舊時印「這次用本機索引（上次同步在 N 分鐘前）」；未過舊照舊不印
```

- 只有 `started` 那行宣稱背景在跑；忙、剛試過、起失敗都不宣稱。
- 警告句：`[agora] 同步已啟動 N 次都沒有跑完；要在前景跑完整輪：AGORA_SYNC=inline agora search session`。N 可能含正在跑的那一次，所以寫「沒有跑完」而不是「失敗」。開頭不是 `[agora] 本機索引`（#611 C-4）。
- 為何用計數而不是比兩個時戳：不受同秒、時鐘回撥影響；只在真的開始一輪時寫（讓路的不算）。併行時，較早完成的一輪可能刪掉較晚那輪的紀錄：下次過舊多做一次前景，即現況。計數的讀改寫不是原子的，併發時可能少算。
- 讀寫刪 `stale-rounds` 的 `OSError` 全部吞掉：寫不進去就等於現況。

### 3.3 帶期限的過舊讀取不讓路

有了背景行程，之後的 `show` 會遇到它持著 `inflight`；照 #873 讓路的話，`show` 會**因本單**改成直接拿舊索引回答。所以 `throttle and busy` 多一個例外：過舊、有期限、非 `background` → 照跑自己那一輪（逾時才顯示本機版，訊息照舊）。一般 `search` 的前景、互動介面的子行程沒有期限，照舊讓路；索引未過舊時照舊讓路。

### 3.4 只影響一般 `search`（PMO 條件 1）

| 指令 | 讀取來源 | 本單的改動 | 依據 |
|---|---|---|---|
| 一般 `search` | `sync_or_defer` | B：可能用本機索引回答，一定印年齡 | `cmd_search` 是 `sync_or_defer` 唯一呼叫端 |
| `search --strict` | `store.sync(strict=True)` | 只多 A；失敗照舊，不退回本機 | `cmd_search` 的 `args.strict` 分支 |
| `search --no-sync`（recall 的列表） | `store.Index`，不呼叫 `sync` | 無 | 同上；`memrecall/agora_cli.py` 的 `LIST_ARGS` |
| `show --local-only`（recall 的讀取） | 只讀 mirror 的 `session.md` | 無 | `cmd_show_local_only` |
| `show --remote` | 直接向 Drive 問該 session | 無 | `show_remote.cmd_show_remote` |
| `show` | `store.sync(throttle=True)` | A、§3.3；資料來源與現況相同 | `_sync_for` |
| `show --no-sync`（名為不同步、實際仍同步，且沒有期限） | 同上 | **有一處不同**：背景行程持 `inflight` 時照 #873 讓路，印「另一個 agora…」後顯示本機版（現況是自己跑一輪）。不擴大例外：呼叫端本來就要求不同步，而且有明示那行 | `_main` 對它不設期限 |
| `push`（含 `--all`）、`pull` | 不呼叫 `store.sync` | 無 | `_drain`／`drain.run`、`_pull_or_push` |
| `delete`、CAS `edit`、寫回 `_write_target` | `store.sync` | 只多 A | `_delete_sync` 等 |

## 4. SOLID 與層級

- S：何時補同步、幾輪沒跑完在 `store`；單一實例仍是 `inflight`；起行程仍是一個 helper。
- O：`sync` 加一個有預設值的關鍵字參數，前景呼叫端不改。
- L：`sync` 的回傳與例外不變。I：沒有新協定。D：依賴方向不變。
- 不符合：`sync` 多了「失敗時起行程」的副作用與一個只給子行程用的參數。理由：它是唯一看得到每一個整輪逾時的地方；放呼叫端要寫多處，容易漏。

## 5. 精簡

- 重用：`sync_child`、`_spawn_background_sync`、`bg-sync-attempt`、`inflight`、`kick_uploader`、`write_atomic`、`sync_age`。
- v1 砍掉：另一把單一實例鎖、子行程不讓路、兩個時戳比較。
- 沒做：改期限值、跨輪進度、新環境變數、等背景行程、背景行程寫 log。
- 估計：`src/` 約 +45／−10；新測試檔約 220 行；既有測試兩處登記（§6 末）。
- 更小的案：只做 A。不採（PM 裁定保留 B）：只用一般 `search`、又自帶逾時的呼叫端仍然卡住。拿掉 `age > 3600` 那條件（一律背景）不採：`show`／`--strict` 不經那條路，且丟掉 #870 保住的「閒置／交接後第一次查詢是新的」。

## 6. 契約

假 Drive、假 rclone 延遲；`AGORA_SYNC` 要先 `delenv`。「過舊」的 fixture 用 `last-sync` = 7200 s 前。

| # | 契約 | 轉紅（改壞或現況） |
|---|---|---|
| C-985-1 | 過舊、列表慢過期限：`search --strict`、`delete`、CAS `edit`、`show`（本機有與沒有）的 stdout、stderr、結束碼與沒有背景行程時相同（`delete` 不刪不排）；每個場景各自恰起一個背景行程；真子行程結束後 `last-sync` 前進、`stale-rounds` 消失 | 現況：不起行程 |
| C-985-2 | 不起行程：年齡剛好 3600 s、沒有 `last-sync`、年齡為負或非有限數、`AGORA_SYNC=inline`、限流、其他錯誤 | 拿掉任一條件 |
| C-985-3 | `main(["--background"])`：自己超過期限不再起行程；`inflight` 被持有時 rclone 呼叫 0 次、不加計數；從不呼叫 `kick_uploader`（outbox 有待送條目時） | 拿掉 `background=True`／`kick=False`／改 `throttle=False` |
| C-985-4 | 過舊、別的行程持 `inflight`：帶期限的 `show` 仍向 Drive 列表、不印「另一個 agora」；未過舊時照舊讓路 | 拿掉 §3.3 的例外 |
| C-985-5 | 起行程、寫計數任一丟 `OSError`：帶期限指令的輸出與結束碼不變；`search` 退回前景（C-870-17） | 讓例外逃出 |
| C-985-6 | 計數：過舊時開始一輪加一（前景、strict、背景都算）；讓路與未過舊不加；任一輪完成即刪；逾時、離線、限流、被 SIGKILL 後仍在 | 改在完成時加、或完成不刪 |
| C-985-7 | 端到端：列表慢，第一個一般 `search` 子行程在計數寫下後 SIGKILL（只殺自己起的那個行程群組）；第二個立即回本機索引、印年齡、起背景行程；它結束後 `last-sync` 前進 | 現況：第二次又在前景等 |
| C-985-8 | 過舊且 `stale-rounds` = 0（含上一輪完成後再次過舊）：一般 `search` 走前景 | 一律背景（C-870-12 也紅） |
| C-985-9 | 過舊且用本機索引回答（started／recent／busy 三種）一定印分鐘數；只有 started 說「改在背景進行」；未過舊的輸出與現況相同 | 忙或剛試過時也宣稱背景、或不印年齡 |
| C-985-10 | 警告：過舊且 `stale-rounds` ≥ 2 的一般 `search` 印那一行；1 不印；該行不以 `[agora] 本機索引` 開頭。含連續兩個背景子行程各自失敗（離線／超過期限）後的端到端一例 | 拿掉警告、或完成不歸零 |
| C-985-11 | B 走背景時父行程啟動上傳器（outbox 有待送條目） | 拿掉父行程的 `kick_uploader` |
| C-985-12 | 守門（PMO 條件 1）：過舊時有沒有 `stale-rounds`，`search --no-sync`、`show --local-only`、`show --remote`、`push`、`pull` 的 stdout、stderr、結束碼相同且不起背景行程；`search --strict`、`show` 仍向 Drive 列表 | 讓任一者走 `sync_or_defer` 或讀該檔決定來源 |

既有測試要改兩處，都是登記、不放寬：`test_remote_stop_sites_744.py`（`DEADLINE_SITES` 加 `("store.py", "sync")`、53→54、5→6、加一列 `store.sync`）；`test_list_singleflight_744.py` 的簽名守門（加 `"background"`、關鍵字參數 7→8）。`test_slow_remote_search_870.py` 不改。

## 7. 測試策略

C-985-1、7、10 端到端用真子行程（等自己起的那個行程結束，不等時鐘）；背景行程內部行為在行程內呼叫 `sync_child.main`；其餘以計次替身換 `_spawn_background_sync`（沿用 870 的 `spawned`／`children`）。README 的 `search` 那行補過舊行為與警告。驗收門檻由 PM 定。

修訂 #870 的範圍：870 §4.1「超過 3600 s 一律前景」改為「超過 3600 s 且過舊後沒有未跑完的輪次才前景」；C-870-10、12～17 的測試不變。

## 8. 審查回應

| 審查點 | 處理 |
|---|---|
| 1 單一實例鎖不成立 | 拿掉新鎖，用既有 `inflight` 讓路；突發上限寫明（§3.1），C-985-3 |
| 2 救援子行程啟動上傳器 | `kick=False`（PM 裁定），父行程的一般 `search` 自己踢；C-985-3、11 |
| 3 仍可能永遠補不完 | PM 裁定縮小完成判準（§0.3）；警告看得到（§3.2）；R-1、R-2 |
| 4 busy／剛試過分支失實 | 計數只在真的開始一輪時寫；只有 started 宣稱背景；C-985-9 |
| 5 並行輪次 | 子行程照舊讓路。新增的並行只有 §3.3 的 `show` 與背景行程，屬既有種類（`--strict` 從不讓路）；交錯安全見 R-4 |
| 6 錯誤與期限 | 新增的只有讀兩個小檔、touch、一次不等待的 `Popen`，`OSError` 全吞；本機開銷沒量；C-985-1、5 |
| 7 時戳比較 | 改為計數檔（§3.2） |
| 8、9 文件與測試 | §0 改寫、§6 重列；本版仍有契約沒寫測試（§9） |
| 10 精簡 | B 保留（PM 裁定），子行程一律 `kick=False` |

## 9. 風險、未決與原型

| # | 事項 |
|---|---|
| R-1 | 單次 rclone 呼叫超過上限（列表 300 s）時任何路徑都跑不完；看得到（警告），不修 |
| R-2 | 整輪超過 900 s：已下載的會留著（#744 C-6），之後的觸發可能收斂；不保證、沒實測 |
| R-3 | 分離行程只保證不在呼叫端的行程群組；呼叫端照行程樹或整個容器收掉時仍會一起死（推論） |
| R-4 | 不節流的輪次與其他輪次並行時，下載鎖只包 staging；`unfinished` 整檔覆寫與 `cloud_missing` 的交錯是現況就有的性質（`--strict`），本單不證明也不修。建議另開 d 級查證單（PM 決定） |
| R-5 | 別的輪次持著 `inflight` 時子行程讓路；下一次觸發（≥ 60 s 後）再起 |
| R-6 | 背景輪進行中，`--strict` 與它排同一把下載鎖，仍可能 exit 11 |
| R-7 | 從未同步的機器只做帶期限讀取時仍會卡住（J-985-2，PM 接受不處理） |
| R-8 | 部署前舊版仍卡住；手動解法是不帶逾時跑一次 `agora search session`（工單實測） |

PM 已決：J-985-1（過舊時前景失敗過一次後，下一次 `search` 用本機索引回答）接受；J-985-2 接受不處理；完成判準縮小；救援子行程 `kick=False`。

原型（`/tmp` 副本套 §2 與 §6 的兩處登記）：八個探針（`--strict`、`show`、`show` 不讓路、子行程讓路且不踢上傳器、自己逾時不接續、警告與三種句子、其他指令不受計數影響、SIGKILL 後改背景）與 870、873、`sync_child`、744 相關檔通過。整套 `tests/unit` 結果見交付訊息。沒跑 `tests/integration`，沒碰真 Drive。C-985-1 的 `delete`／CAS、C-985-2、5、11、12 的大部分測試沒有寫。
