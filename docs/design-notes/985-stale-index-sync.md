# 985：索引過舊後，帶期限的前景同步永遠補不完

狀態：設計 v1（作者模式，架構師親寫；**待非作者審查者照本文審**）。修訂 #870（D-870-1）的同步策略。以 origin/main `fb4d90f7` 讀碼。

## 0. 結論

1. 前景指令的輸出、結束碼、期限一字不變。
2. 加兩個觸發點，把一輪同步交給既有的分離背景行程（期限 900 s）：
   - **A（帶期限的讀取）**：`store.sync` 的整輪超過期限，而且索引過舊（距 `last-sync` > 3600 s）→ 起背景行程，原例外照丟、不多印字。
   - **B（一般 `search`）**：過舊時仍先前景同步（#870 不變）；**上一次前景那一輪沒做完**（被砍、逾時、離線）→ 這次改背景、用本機索引回答。
3. 背景行程改成**不讓路**（不因別人持 `inflight` 就放棄），改用自己的鎖保證同時只有一個。否則連續的帶期限讀取會讓它一直搶不到。
4. `src/` 約 +35／−8 行（`store.py`、`sync_child.py`），`cli.py` 不動；單一 PR。

## 1. 現況（讀碼）

| 讀取 | 同步 | 期限 | 過舊時的結果 |
|---|---|---|---|
| `search --strict`、`delete`、CAS `edit` | `store.sync` | 60 s | 整輪超過 → exit 11，`last-sync` 不動，沒有人接手 |
| `show`（`_sync_for`） | `store.sync(throttle=True)` | 60 s | 整輪超過 → 有本機版就顯示本機版（exit 0），沒有人接手 |
| 一般 `search` | `sync_or_defer` | 無 | 超過 `BACKGROUND_MAX_AGE_S` 就在前景跑完整輪；呼叫端自己的逾時把它砍掉就什麼都不留（工單推論） |

`sync_child --background`（#870）現在呼叫 `store.sync(paths, throttle=True)`：`inflight` 被別人持著就直接返回、什麼都不做。

工單實測：停約 55 小時後，一輪 436 s（一台）、51 s（另一台）。本文沒有重新量真 Drive。

## 2. 介面與模組切割

沒有公開指令、旗標、環境變數或結束碼的改動。

| 模組 | 改動 | 不做 |
|---|---|---|
| `store.sync` | 新關鍵字參數 `rescue: bool = True`；在既有 `except RateLimited` 之前加 `except DeadlineExceeded:`，條件成立就 `_start_background_sync(paths)`，然後 `raise` | 不印字、不改例外、不管限流與其他錯誤 |
| `store._start_background_sync(paths) -> "recent" \| "started" \| "failed"` | 從 `sync_or_defer` 尾段抽出：`bg-sync-attempt` 60 s 內不重起；否則 `_spawn_background_sync` | 不看任何鎖 |
| `store._stale_round_unfinished(paths) -> bool` | `<state>/stale-sync-started` 的值**大於** `<state>/last-sync` 的值；讀不到或不是數字 → False | |
| `store.sync_or_defer` | 見 §3.2 | 從未同步、空索引、未到期、`AGORA_SYNC=inline` 不變 |
| `sync_child.py` | `--background`：持 `<state>/bg-sync/` 的 `inflight.hold`（單一實例）；被持有或 `sync_due` 為假 → exit 0、不碰 Drive；否則 `store.sync(throttle=False, deadline=900 s, rescue=False)` | 不帶旗標（互動介面用的）一字不改 |
| `cli.py`、`inflight.py` | 不改 | |

依賴方向不變：`cli → store → inflight`、`sync_child → store, inflight`；`store` 仍以 `-m agora.sync_child` 起行程、不 import 它。`sync_child → inflight` 是新的邊，`inflight` 是葉模組，無環。

## 3. 行為

### 3.1 A：帶期限的整輪超過期限

條件（全部成立才起）：`rescue`、例外是 `DeadlineExceeded`、`sync_age` 有值且**嚴格大於** `BACKGROUND_MAX_AGE_S`（3600）、`AGORA_SYNC` 不是 `inline`。

- 放在 `store.sync` 而不是 CLI 最外層：`show` 自己吞掉逾時（原型探針：放在最外層時 `show` 不會觸發）。
- `rescue=False` 只給背景行程：否則它 900 s 用完會再起一個，列表本身太慢時無限接續。
- 只起行程、不印字：`agora-deadline` 那一行仍是 stderr 第一行（#744 C-13）。

### 3.2 B：一般 `search` 的過舊分支

```
未到期或 AGORA_SYNC=inline            → 照舊
從未同步或索引空                        → 照舊前景
過舊（> 3600 s）且上次前景那輪做完了     → 寫 stale-sync-started = now()，照舊前景
其餘（未過舊；或過舊且上次沒做完）        → index_pending，然後：
    inflight 忙        → #873 那行；過舊時再印「改在背景進行…（上次同步在 N 分鐘前）」那行
    起行程失敗          → 退回前景（C-870-17）
    起了               → 印那行
    60 s 內剛試過       → 過舊時印那行；未過舊照舊不印
```

不需要訊號處理：成功的一輪會把 `last-sync` 寫得比 `stale-sync-started` 新；被 SIGKILL 的不會。

### 3.3 背景行程為什麼不讓路

帶期限的整輪（`throttle=False`）整段持 `inflight`、而且不讓路。多個呼叫端連續重試時，`throttle=True` 的背景行程會一直拿到 `busy`，什麼都不做。改 `throttle=False` 後它照跑；與前景並行的整輪今天就可能發生（`--strict` 從不讓路），下載由 `download-staging.lock` 排隊。

單一實例用 `inflight.hold(<state>/bg-sync)`：重用既有的目錄 flock，不新增鎖的寫法。父行程不探這把鎖（子行程自己退出即可，最多每 60 s 多一個短命行程）。

## 4. SOLID 與層級

- S：何時要補同步在 `store`；同時幾個背景輪在 `sync_child`；起行程仍是一個 helper。
- O：`sync` 加一個有預設值的關鍵字參數，既有呼叫端不改；`inflight`、`cli`、`remote_exit` 不改。
- L：`sync` 的回傳與例外不變。I：沒有新協定。D：依賴方向不變。
- 不符合：`sync` 多了「失敗時起行程」的副作用，參數又多一個。理由：它是唯一看得到每一個整輪逾時的地方，放呼叫端要在兩處以上各寫一次，且 `push --all` 這類自己接例外的呼叫端容易漏。

## 5. 精簡

- 重用：`sync_child`（#491／#870）、`_spawn_background_sync`、`bg-sync-attempt`、`inflight`（#873）、`Deadline` 與 #744 C-6 的「已下載的留著」、`write_atomic`、`sync_age`。
- 沒做：改期限值、新環境變數、前景預算、新的提示句、等背景行程、父行程探單一實例鎖。
- 估計：`src/` 約 +35／−8；測試約 180 行（新檔）＋`test_remote_stop_sites_744.py` 約 +12。
- 更小的案一：拿掉 `age > BACKGROUND_MAX_AGE_S`（一行，一般 `search` 一律背景）。不採：`show`／`--strict` 不經那條路，仍然卡住；而且丟掉 #870 保住的「閒置／交接後第一次查詢是新的」（870 §4.1，PMO 條件）。
- 更小的案二：只做 A。不採：只用一般 `search`、又自帶逾時的呼叫端（工單量到的機制）仍然卡住。B 可以單獨拿掉（C-985-6～9），由 PM 定。

## 6. 契約

過舊＝`sync_age > 3600`。假 Drive、假 rclone 延遲；`AGORA_SYNC` 要先 `delenv`。

| # | 契約 | 轉紅（改壞或現況） |
|---|---|---|
| C-985-1 | 過舊、列表慢過期限：`search --strict` 仍 exit 11、`delete` 仍 exit 11 且不刪不排、`show`（本機有）仍 exit 0 顯示本機版；stderr 與沒有背景行程時相同；**恰起一個**背景行程，它結束後 `last-sync` 前進（真子行程） | 現況：不起行程 |
| C-985-2 | 不起行程：年齡剛好 3600 s（3601 起）、沒有 `last-sync`、`AGORA_SYNC=inline`、限流、其他錯誤 | 拿掉任一條件 |
| C-985-3 | 背景行程自己的一輪超過期限：不再起行程（`sync_child.main(["--background"])`＋期限縮成 1 s，起行程次數 0） | 拿掉 `rescue=False` |
| C-985-4 | 別人持 `inflight` 時 `main(["--background"])` 照樣跑完一輪、`last-sync` 前進 | 現況 `throttle=True`：`last-sync` 不動 |
| C-985-5 | `<state>/bg-sync` 被持有，或未到期：`main(["--background"])` exit 0、rclone 呼叫 0 次 | 拿掉單一實例鎖或 `sync_due` 檢查 |
| C-985-6 | 過舊、沒有未完成紀錄的一般 `search`：前景同步（與 C-870-12 相同），且寫下 `stale-sync-started` | 一律背景 → C-870-12 紅；不寫 → C-985-7 紅 |
| C-985-7 | 端到端：列表慢，第一個 `search` 子行程在寫下紀錄後 SIGKILL（只殺自己起的那個行程群組）；第二個 `search` 立即回本機索引、印年齡、起背景行程；它結束後 `last-sync` 前進 | 現況：第二次又在前景等 |
| C-985-8 | `stale-sync-started` ≤ `last-sync`（上次做完了）後再次過舊：仍走前景 | 只看檔案存在 |
| C-985-9 | 過舊且用本機索引回答：**一定有**帶分鐘數的那一行（含 60 s 內不重起、`inflight` 忙）；未過舊的兩種情形輸出不變 | 只在起行程時印；沿用 870 的靜默 |
| C-985-10 | 起行程丟 `OSError`：帶期限指令的輸出與結束碼不變；過舊且未完成的 `search` 退回前景（C-870-17） | 讓例外逃出 |

既有測試要改的只有 `tests/unit/test_remote_stop_sites_744.py`（它規定每個接期限例外的地方都要登記）：`DEADLINE_SITES` 加 `("store.py", "sync")`、總數 53→54、5→6、加一列 `store.sync`（只有 `deadline`）。是登記，不是放寬。

## 7. 測試策略

C-985-1、7 用真子行程（等自己起的那個行程結束，不等時鐘）；C-985-3～5 行程內呼叫 `sync_child.main`；其餘以計次替身換 `_spawn_background_sync`（沿用 `test_slow_remote_search_870.py` 的 `spawned`／`children`）。README 的 `search` 那行補一句過舊時的行為。驗收門檻由 PM 定。

## 8. 風險與未決

| # | 事項 | 誰決定 |
|---|---|---|
| J-985-1 | B 改了一個行為：過舊時第一次前景失敗（含離線很快失敗）後，下一次 `search` 用本機索引回答、不再印離線那句，只印年齡。建議接受 | PM |
| J-985-2 | 從未同步（沒有 `last-sync`）的機器只做帶期限讀取時仍會卡住：完成判準 (c) 要求不變，所以不處理。建議要處理就另開單 | PM |
| R-1 | 單次列表超過 rclone 每次呼叫上限（300 s）時任何路徑都跑不完；436 s 是整輪、列表占多少沒量 | — |
| R-2 | 整輪超過 900 s：靠已下載的留著逐輪收斂（#744 C-6），列表本身要在期限內。沒實測 | — |
| R-3 | 分離行程只保證不在呼叫端的行程群組；呼叫端照行程樹或整個容器收掉時仍會一起死（推論）。兩個觸發點都在父行程即將結束時起它 | — |
| R-4 | 背景輪進行中（可達數分鐘），`--strict` 與它排同一把下載鎖，仍可能 exit 11；它做完後恢復 | — |
| R-5 | 部署前舊版 worker 仍卡住；手動解法是不帶逾時跑一次 `agora search session`（工單實測） | PM／PMO |

## 9. 原型驗證

`/tmp` 副本套 §2（含 §6 的登記）：四個探針（`--strict`、`show`、不讓路、SIGKILL 後改背景）與 870、873、744 期限、`sync_child` 相關檔通過。整套 `tests/unit` 結果見交付訊息。沒跑 `tests/integration`，沒碰真 Drive。C-985-2、5、8、9、10 的測試沒有寫。
