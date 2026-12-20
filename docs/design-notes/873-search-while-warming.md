# 873：`--strict` 期限用完的提示；warm 進行中一般 `search` 用本機索引

狀態：設計 v1.2（依 REVIEW-873 修中 A、中 B、低 C；PM 已於 12-19 決定 J-1～J-3；加原型驗證結果；作者模式，架構師親寫；待非作者審查者照架構清單審，PMO 向本人說明）。
基於 main b9cea663 的讀碼。F 設計 v1.1（`835-snapshot.md` §2.6，commit 19bed3e6，未 push）的 C-835-17～19 在此重寫成 C-873-1～7。未讀真資料、未連 Drive、未碰 MLP repo。

## 0. 結論與判斷點

1. **(3) 不讀 warm 狀態檔，也不靠環境變數或「索引存在且 last-sync 不存在」。** 用**既有**的 `inflight`（#744 C-57）：讓非節流的同步輪（warm 的 `search --strict` 就是）在進行中也持有 state 目錄的 flock；節流的一般 `search` 本來就看到 `busy` 就立刻用本機索引。agora 不需要知道 warm 是什麼，MLP 零配合。
2. (2) 只在 `_main` 的 `RemoteStop` 處理多印一行；marker、exit 碼、stdout 不變。
3. (1) 只加測試。
4. 判斷點（**PM 已決定（12-19）：J-1、J-2、J-3 都照建議**）：
   - **J-1（PM 已決定（12-19）：接受）** 範圍：非節流輪都持有 `inflight`（`pull`、`show`、寫回前置、`search --strict` 進行中，同機的一般 `search` 都改用本機索引），不只 warm。我建議接受（見 §3.2）。
   - **J-2（PM 已決定（12-19）：接受）** 提示 (2) 也涵蓋 exit 12（限流）。建議是：`--no-sync` 在限流時同樣有用。
   - **J-3（PM 已決定（12-19）：接受，不另加提示）** warm 剛開始、索引還空時，一般 `search` 會立刻回「0 列」。建議只靠既有那一行 stderr 說明，不另加訊息（§2.3、R-1）。

## 1. 現況（讀碼，main b9cea663）

| 路徑 | 行為 | 位置 |
|---|---|---|
| `search --no-sync` | `store.Index(paths)`，不呼叫 `sync`、不碰 rclone；之後 `_warn_stale_sync` 印三種 `[agora] 本機索引…` 之一（從未同步／太久／時戳在未來）；與 `--strict` 同用 → InputError exit 1 | `cli.py:627-635`、`cli.py:597-621` |
| `search --strict` | `store.sync(throttle=False, strict=True, strict_missing=True, deadline=args.deadline)`；`args.deadline` = `AGORA_REMOTE_DEADLINE_SECONDS`，預設 60 秒（`deadline.py:21-24`、`cli.py:4108-4109`）；**不持有 `inflight`**（`store.py:4573`：`if throttle else nullcontext("free")`） | `cli.py:629-631` |
| 期限用完 | `RemoteStop` 往上傳到 `_main`：`remote_exit.emit(e, "search-strict", None)` 印第一行 `agora-deadline search-strict budget_seconds=<N> elapsed_seconds=<N>`，回 11（限流：`agora-rate-limited …`，12）；再印 `[agora] 遠端期限用完，沒有完成（…）`；stdout 空，因為 strict 的列都等全部完成才印（`cli.py:651`、`cli.py:4383-4395`；`remote_exit.py:30-60`） | |
| 預設（節流）`search` | `store.sync(paths, throttle=True)`：先 `index_pending`；`sync_due` 為假（`last-sync` 在 300 秒內，`AGORA_SYNC_THROTTLE_SECONDS`）就回本機索引；到期則持有 `inflight.hold(state)`，`busy` 就印 `[agora] 另一個 agora 正在列 Drive，這次用本機索引` 並回本機索引；否則跑**沒有期限**的一整輪 | `store.py:4445-4458`、`4565-4587`；`cli.py:633` |
| `inflight.hold` | 對 state 目錄 fd 取 `LOCK_EX｜LOCK_NB`：`held`／`busy`／`absent`（目錄開不了；不為了問而建目錄）。行程結束就釋放 | `inflight.py:20-40` |
| warm | `30-agora` 每次嘗試跑 `AGORA_REMOTE_DEADLINE_SECONDS=<上限> timeout <上限> agora search session --strict --limit 1 --json`（第 k 次 900＋600(k-1) 秒）：**非節流 → 不持有 `inflight`** | `/usr/local/share/mylinuxpool/start.d/30-agora`（只讀） |

**缺口（為什麼 2308 的 `search` 還是會卡）**：warm 的一輪不持有鎖，新機的 `last-sync` 要到整輪完成才寫（`store.py:4748`），所以 warm 進行中，一般 `search` 永遠 `sync_due`、`inflight` 回 `absent`／`held`，**自己再跑一整輪沒有期限的同步**。

## 2. 設計

### 2.1 模組切割與依賴方向

| 模組 | 改動 | 不做 |
|---|---|---|
| `store.py`（`sync`，約 +6 行） | 非節流的輪也 `inflight.hold`；**`busy` 時只有節流的輪短路，非節流的輪照跑**；**`mkdir` 只在非節流輪**，節流輪的 `absent` 語意不變（#744 C-57 v3 冷機器格）。程式形狀寫死（實作照此，不另解讀）：`if not throttle: paths.state.mkdir(parents=True, exist_ok=True)` → `with inflight.hold(paths.state) as got:` → `if throttle and got == "busy": say(…); return index`。**不得保留無條件的 `if got == "busy"`**（會讓 warm 的 `search --strict` 被短路）；**不得把 `mkdir` 放到所有輪**（節流輪在冷機器就不再回 `absent`，改壞 #744 的冷機器測試格） | 不認識 warm、不讀 MLP 的任何檔；不改 `inflight.py`、不改 `_sync_round` |
| `cli.py`（`_main` 的 `RemoteStop` 分支，約 +4 行） | `args.action == "search" and args.strict` 時多印一行提示 | 不改 marker、exit 碼、stdout；不改 `cmd_search` |
| 測試 | 新 `tests/unit/test_search_while_warming_873.py`（§5） | — |

依賴方向不變（`cli → store → inflight`），沒有新模組、新 import、新環境變數、新旗標。總圖與決策清單：見 §6。

### 2.2 (3) 偵測訊號的比較與建議

| 方案 | 優 | 缺 | 結論 |
|---|---|---|---|
| A. agora 讀 `~/.local/state/agora-warm/status` | 直接 | **越界**：那是 MLP 的 30-agora 寫的、格式與路徑不是 agora 的契約；agora 要認識 `warming`／`failed`／`interrupted`，MLP 一改就壞；非 MLP 環境永遠沒有檔案；狀態在 warm 被 SIGKILL 時會卡在 `warming`（trap 擋不到 KILL），一般 `search` 就永遠不同步 | 不採 |
| B. MLP 在 warm 時設環境變數／旗標 | 邊界乾淨 | warm 是背景 hook，**agent 的環境不繼承它的環境變數**（sidecar 開 agent）；要 MLP 改 sidecar 與 agent 啟動；也要改 `search` 的旗標面 | 不採 |
| C. 「索引存在且 `last-sync` 不存在」 | 不用外部資訊 | 把「從來沒同步成功過」都當成「有人在同步」：使用者第一次一般 `search` 永遠不同步，`last-sync` 永遠寫不出來 → **鎖死** | 不採 |
| **D. `inflight`：有別的行程正在列 Drive** | 直接觀察事實，行程死了鎖就釋放（不會卡）；agora 自己的機制（#744 C-57），MLP 零配合；warm 以外的長輪（`pull`、`show`）也一併受益 | 非節流輪要先建 state 目錄；範圍變成「所有非節流輪」（J-1） | **採用** |

### 2.3 (3) 行為

- 一般 `search`（節流）到期時，若另一個行程持有 `inflight`：立刻印既有那一行 `[agora] 另一個 agora 正在列 Drive，這次用本機索引`（stderr，文字不改），用本機索引回結果，exit 0。既有行為，不改。
- **與 `--strict` 的關係**：`--strict` 與非節流的輪**永不短路**：它要連 Drive 確認，`busy` 也照跑、不等待。所以 **warm 的 `search --strict` 不會被這條短路**（C-873-6）。
- 空索引：warm 才開始時，一般 `search` 可能回 0 列。stderr 有既有那一行，且 `pending_index_count` 的「索引未齊」提示不涵蓋這種情形；要不要加提示是 J-3，建議**不加**（行為由 PM 定；加了要改 `cmd_search` 與 JSON 行形狀的測試）。
- 與 **#870**（穩態、沒有別的行程在列、遠端慢）：**不解決**。那種情形一般 `search` 仍等一整輪，要給節流輪一個短期限，是另一張單；本單的 `inflight` 範圍擴大不會妨礙它。

### 2.4 (2) 提示

`_main` 的 `except store.RemoteStop`，在既有的 `[agora] 遠端期限用完，沒有完成（…）`（或限流那行）之後：

```
[agora] 本機索引仍可用：agora search session --no-sync（不連 Drive，結果可能落後）
```

- 只在 `args.action == "search" and args.strict`；其他指令（`show`、`push`…）不印。
- marker 仍是 stderr 第一行（#744 C-13、C-25）；exit 11／12、stdout 空都不變。
- 文字固定、不含使用者文字，也不含 rclone 字樣。

### 2.5 SOLID 與該層級

- S：偵測在 `store.sync`（同步政策），提示在 `cli`（呈現）；各一個理由改變。
- O：不改 `inflight`、`remote_exit`；加一個條件。
- L／I：`sync` 簽名不變；沒有新公開介面。
- D：`store` 只依賴 `inflight`（現況）；不依賴 MLP 的狀態檔。
- 層級：沒有環；沒有新的環境變數、旗標或 capabilities 欄位。

### 2.6 精簡

- 砍掉：另設 warm 偵測、環境變數、新旗標、`inflight` 的 API 變更、新訊息文字（重用既有 busy 行）、短期限（留給 #870）。
- 重用：`inflight.hold`（`inflight.py`）、既有 busy 行（`store.py:4575`）、`_warn_stale_sync`、`remote_exit`。
- 估計：src 約 10 行（`store.py` +6、`cli.py` +4）；測試約 110 行。
- 更小的案：只做 (2)，不做 (3)。沒選它，因為驗收的核心（2308 的 agent 不被卡）要 (3)；(2) 單獨只改善失敗後的指引。

### 2.7 被捨棄的方案

見 §2.2 的 A、B、C。另：把 `--strict` 的預設期限加大（一般 agent 要等更久，不解決）；一般 `search` 加固定短期限（是 #870，且改 #744 對「哪些指令有期限」的決定）。

## 3. 風險與未決

- 3.1 **R-1（J-3）**：空索引回 0 列，agent 可能誤以為沒有 session。只靠既有 stderr 行。由 PM 決定。
- 3.2 **R-2（J-1）範圍**：非節流輪進行中，同機的一般 `search`、`_sync_for` 的第一段（節流的 presync）都會用本機索引。`_sync_for` 在 id 不認得時仍會再跑一輪非節流的完整同步（`cli.py:434-435`），所以不會誤報「找不到」；`cli.py:429-436` 以外的節流呼叫者只有 `sync_child.py:34`（背景同步，短路是想要的）。**原型驗證（12-19，架構師）**：在 main b9cea663 的一份副本（用完已刪）只改 `store.sync` 那段（非節流輪先 `mkdir` state、一律 `inflight.hold`、只有節流輪遇 `busy` 才短路），實跑：`test_list_singleflight_744.py`＋`test_inflight_744.py` 29 passed；`test_search_stale_611.py`＋`test_deadline_regression_744.py`＋`test_cli_sync.py` 104 passed。含 `test_c57_only_throttled_rounds_take_part` 與 `test_c57_a_cold_machine_...`，都沒改測試就綠。**仍未驗**：C-873-5 的兩行程情形（子行程停在 `lsjson` 時另一行程的一般 `search` 在 5 秒內回）、`kick_uploader` 子行程不繼承鎖（3.3）、`cli.py` 提示那 4 行（原型沒改 cli）、全套測試；這些由 PR 的測試驗。
- 3.3 `kick_uploader` 起的子行程不繼承 flock fd（`os.open` 預設不可繼承，PEP 446）；PR 要用測試釘住（C-873-6）。
- 3.4 state 目錄由非節流輪建立：新機上 `agora search --strict` 之前 state 目錄可能不存在；建立它是 `last-sync` 本來也要做的事（`write_atomic`），只是提早。
- 3.5 #744 C-57 範圍被翻轉：歸 PM 收尾處理主 spec，**PR 說明要列出下面的原文與新文**（原文取自 `docs/design-notes/744-backoff-status.md:501`，原樣）。
  - 原文：「涵蓋範圍**：只有節流的同步；非節流的同步（`_sync_for` 在本機缺 id 時的第二次同步、`strict`、`show --remote` 的定向查看）不參與（審查 L3）。」
  - 新文：「涵蓋範圍：**所有**同步輪都在進行中持有 `inflight`（非節流輪先建 state 目錄；#873）。`busy` 時只有節流的輪短路用本機索引；非節流的輪（`_sync_for` 在本機缺 id 時的第二次同步、`strict`、`show --remote` 的定向查看、warm）照跑、不等待。節流輪遇 `absent`（冷機器、state 目錄不存在）不取鎖照常同步，不變。」
  - `docs/design-notes/744-backoff-status.md` 不改（歷史設計），PR 說明註明以 #873 為準。

## 4. 給實作的契約（C-873-n）

| # | 契約（輸入 → 輸出） | 改壞點 |
|---|---|---|
| C-873-1 | 本機有索引、假 rclone 在任何呼叫時會失敗或睡死：`search session --no-sync` → exit 0、有列、rclone 呼叫數 0、`last-sync` 不存在時 stderr 有 `[agora] 本機索引從未同步…` | 讓 `--no-sync` 呼叫 `sync` → 呼叫數非 0（紅） |
| C-873-2 | `search session --strict` 遇 `AGORA_REMOTE_DEADLINE_SECONDS=1` 與慢的假 rclone → exit 11、stdout 空、stderr 第一行以 `agora-deadline search-strict ` 開頭（字面不變），之後有一行含 `search session --no-sync` | 拿掉提示 → 紅；提示印在 marker 之前 → 第一行格紅；改了 marker 字面或 exit 碼 → 紅 |
| C-873-3 | 限流（`AGORA_REMOTE_DEADLINE_SECONDS` 內假 rclone 回 429）→ exit 12、第一行 `agora-rate-limited search-strict…`，同樣有 C-873-2 的提示行 | 只在 `DeadlineExceeded` 印 → 此格紅 |
| C-873-4 | 其他指令（`show`、`search` 不帶 `--strict` 的失敗）的 `RemoteStop` 不印這行 | 去掉 `args.strict` 條件 → 此格紅 |
| C-873-5 | **測試前提：起點是 state 目錄不存在**（測試先 assert 這點，再起持有者；持有者的非節流輪自己建目錄）。一個非節流輪（子行程，假 rclone 停在 `lsjson`）在列表時，另一個行程的一般 `search`（到期）在 5 秒內 exit 0，stderr 恰有一行 `[agora] 另一個 agora 正在列 Drive，這次用本機索引`，rclone 呼叫數沒有因它增加 | 非節流輪不持有 `inflight`，或不先建 state 目錄 → `search` 卡住（紅）；節流輪也 `mkdir`（冷機器格：節流 `search` 在 state 目錄不存在時仍回 `absent`、不建目錄，沿用 `test_c57_a_cold_machine_...`）→ 該格紅 |
| C-873-6 | 非節流輪遇 `busy`（別人持有）：照跑、不等待、結果與改動前相同（`test_c57_only_throttled_rounds_take_part` 的情形）；`search --strict` 遇 `busy` 也列表一次、不印 busy 行。輪結束（成功、期限用完、例外）後鎖都已釋放；`kick_uploader` 的子行程不持有鎖（結束後另一行程立刻取得 `held`） | 保留無條件 busy 短路（`if got == "busy"` 沒加 `throttle and`）→ warm 的 `search --strict` 被擋而紅；例外時沒釋放 → 取不到鎖（紅） |
| C-873-7 | 一般 `search` 在 `last-sync` 未到期（節流中）→ 不碰 `inflight`、不列 Drive（現況，不變） | 改成每次都 `hold` → 此格不變，故不是改壞點；用來防止回歸 |

測試契約的層級：單元測試（`_deadline_744_world` 的 `env`／`run` 與 `fake_rclone`，沿用 `test_list_singleflight_744.py` 的 `start_holder`／`release`）；C-873-5 要兩個行程（子行程只用既有 `start_holder` 風格的 helper，假 rclone 用 `FAKE_RCLONE_DELAY…`）。驗收門檻由 PM 定。

## 5. 測試策略與 PR 切分

- 一個 PR（agora，小）：`store.py`、`cli.py`、`tests/unit/test_search_while_warming_873.py`（新；第一行 `import _guard`）。契約對照表放在 PR 說明。
- 不連真 Drive、不讀真目錄（`isolated_home`）。
- 先跑現有的 `test_list_singleflight_744.py`、`test_inflight_744.py`、`test_search_stale_611.py`、`test_deadline_regression_744.py`、`test_cli_sync.py`。
- 不需要 MLP 配合：warm 繼續用 `search --strict`，不改。**給 MLP PM 的需求：無。** 好處：warm 進行中 agent 的一般 `search` 不再等；唯一可觀察的差別是它會立刻回本機索引（可能是空的，R-1）。

## 6. 總圖與決策清單

- `docs/architecture/overview.md`：不改（沒有新模組或公開介面）。
- `docs/architecture/decisions.md`：建議加一條 D-873-1（內容：偵測用 `inflight`，不讀 MLP 狀態檔；非節流輪持有、不短路）。**本單我不改**：決策清單的路徑雖在架構師可 commit 的範圍，但此 D 依賴 J-1（PM 的範圍裁定），等 PM 定後與設計一起 commit。
- `openspec/specs/`（#744 C-57 文字）：PM 收尾時改。
