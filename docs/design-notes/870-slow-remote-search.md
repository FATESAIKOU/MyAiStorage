# 870：穩態遠端慢時，一般 `search` 不要等一整輪同步

狀態：設計 v1.1（加 §4.1 交接／孿生切換後第一次查詢、C-870-12～15、J-870-8；PMO 12-20 同意方向 A、J-870-1～6 採建議、J-870-7 已知會；作者模式，架構師親寫；待非作者審查者照架構清單審，b／c 級核准流程由 PM／PMO 照工單規則走）。基於 main bbe6245a（含 #873）的讀碼與量測。假 rclone、隔離環境；未連真 Drive、未讀真目錄。

## 0. 結論

1. **量測（§1）**：一般 `search` 到期時是**沒有期限的前景同步**，耗時＝整庫列表＋變動 session 的批次下載（＋缺失確認）；遠端慢多少就等多少（量到 12.6 s = 列表 6 + 下載 6，兩者相加）。節流中與 `--no-sync` 不碰 Drive（0.0 s）。
2. **建議方向 A：到期的同步改放背景，這次用本機索引回答，stderr 標明索引新鮮度**（stale-while-revalidate）。理由與 B（前景加預算）、C（兩者混合）的比較見 §2。
3. 只動 `cmd_search` 一條路徑；`--strict`（warm、更新者）、`--no-sync`、寫入類指令的 presync 一律不變。
4. src 約 50 行、測試約 200 行、單一 PR。PM 要定的點：J-870-1～6（§6）。

## 1. 現況與量測

### 1.1 讀碼（main bbe6245a）

| 路徑 | 同步行為 | 期限 | 位置 |
|---|---|---|---|
| `search`（預設） | `store.sync(paths, throttle=True)`：`last-sync` 未滿 `AGORA_SYNC_THROTTLE_SECONDS`（預設 300）→ 回本機索引；到期 → 持 `inflight`（#873），`busy` → 回本機索引並印一行；否則**前景跑一整輪** | **沒有**（`deadline=None`） | `cli.py:633`、`store.py:4565-4590` |
| `search --no-sync` | `store.Index(paths)`，不碰 Drive；`_warn_stale_sync` 在超過 `AGORA_STALE_SYNC_MINUTES`（預設 15）時印過舊提示 | — | `cli.py:627-635`、`cli.py:597-621` |
| `search --strict` | 非節流，`AGORA_REMOTE_DEADLINE_SECONDS`（預設 60），用完 exit 11＋#873 提示行 | 60 s | `cli.py:629-631`、`cli.py:4108-4109` |
| 一輪的內容（`_sync_round`） | 整庫列表 `lsjson -R`（1 次）→ 變動 session：>1 筆用 1 次批次 `copy --files-from`，1 筆逐檔 `copyto`（`store.py:4670-4690`）→ 缺失確認（定向查詢）→ 寫 `last-sync`（只有整輪完成才寫，`store.py:4748`） | 無 | `store.py:4589-4748` |

### 1.2 量測方法與原樣數字

腳本：`/home/worker/work/MyAiStorage-team/m870/measure.py`（不在 repo；用法 `uv run python measure.py <wt> /tmp/m870-run`）。原樣輸出：`/home/worker/work/MyAiStorage-team/m870/result.json`。

- 隔離：`HOME`、`TMPDIR`、`AGORA_CONFIG`、`AGORA_CACHE_DIR`、`AGORA_STATE_DIR`、`AGORA_CODEX_HOME` 全在 `/tmp/m870-run` 下；清掉 `XDG_*`、`CLAUDE_CONFIG_DIR`、`OPENCODE_CONFIG_CONTENT`、`CODEX_HOME`、`ANGAREION_IDENTITY`；`AGORA_RCLONE` 指到 `tests/fakes/fake_rclone.py` 的包裝；執行前 assert 路徑都在暫存根目錄下（`tests/_guard.py` 也擋）。假 Drive 由「另一台機器」（另一組 cache/state）上傳；本機先同步 20 個 session，再清掉 `last-sync` 製造「到期」。
- 延遲：`FAKE_RCLONE_DELAY_MATCH`＋`FAKE_RCLONE_DELAY_SECONDS`（假 rclone 對符合的呼叫 sleep）。**縮小比例**：列表延遲 L=6 s（真實約 22～26 s，來源：#870 工單內文；沒有重新量真 Drive）、每次下載呼叫 2～6 s（真實單次往返約 3.5 s，`docs/perf.md`）。時間是**加總模型的驗證**，不是真 Drive 的預測。
- 指令：`agora search session --json --limit 1`（非 strict），在行程內以 `cli.main` 計時（`time.monotonic`）。

| # | 情境 | exit | 秒（原樣） | rclone 呼叫 |
|---|---|---|---|---|
| M0 | 到期、遠端不慢、無變動 | 0 | 0.3 | 列表 1 |
| M1 | 到期、**只有列表慢**（6 s）、無變動 | 0 | **6.4** | 列表 1 |
| M2 | 到期、3 筆變動，只延遲 `copyto`（每次 2 s） | 0 | 0.6 | 列表 1、批次 `copy` 1 |
| M3 | 到期、12 筆變動，延遲 `copy`（每次 2 s） | 0 | **2.5** | 列表 1、`copy` 1 |
| M4 | 到期、3 筆變動、列表與下載各慢 6 s | 0 | **12.6** | 列表 1、批次 `copy` 1 |
| M5 | 同 M4，`--strict`、期限 8 s | 11 | 8.0 | 列表 1、`copy` 1（被切斷） |
| M6 | 節流中（`last-sync` 剛寫）、遠端慢 6 s | 0 | 0.0 | 0 |
| M7 | `--no-sync`、遠端慢 6 s | 0 | 0.0 | 0 |
| M8 | `--strict`、列表慢 6 s、期限 3 s | 11 | 3.0 | 列表 1（被切斷） |

讀法：
- 非 strict 到期的一般 `search` 耗時 ≈ **列表延遲 ＋ 下載延遲**（M1：6.4；M4：12.6），**沒有上限**；真實值 ≈ 22～26 s ＋（>1 筆變動時）1 次批次下載（約 3.5 s 以上）。
- 「卡在哪一步」：兩步各自線性相加；3 筆變動就已走批次（`len(changed) > 1`），不是逐檔。M2 的 `copyto` 延遲沒生效（批次用 `copy`），是我選的 match 字串不對，表中照實列出；M3 補了 `copy` 的情形。單檔路徑（恰 1 筆變動）**沒有量**（讀碼：`drive.download` 一次，與批次同量級）。
- 節流中與 `--no-sync` 不受遠端慢影響（M6、M7）。`--strict` 受 #744 期限切斷（M5、M8），與 #873 一致。
- **沒量到**：缺失確認（`_confirm_missing`）在遠端慢時的耗時；真 Drive 的數字；多個 agent 同時到期的疊加（#873 的 `inflight` 已讓第二個以後回本機索引）。

## 2. 選項比較

| | A：到期同步改背景，這次用本機索引 | B：前景同步加預算，用完退回本機索引 | C：A＋前景短等（最多 G 秒看背景完成沒） |
|---|---|---|---|
| 遠端慢時 `search` 耗時 | ≈ 本機（~0.1 s） | ≤ 預算 | ≤ G |
| 列表本身 > 預算時 | 背景照常完成（有自己的期限） | **永遠完成不了**：預算切斷整輪，`last-sync` 不前進，下次又從頭（M1 的 6 s > 3 s 預算就是這樣）→ 索引永遠不更新 | 同 A |
| 新鮮度 | 落後一輪（≤ 節流 ＋ 一輪），stderr 標示 | 同步完成就新鮮；否則落後 | 比 A 新 |
| 資料風險 | 同步仍是一輪完整的 `sync`；期限只在背景行程上 | #626 的 R1／R2 風險面（預算切斷後各 `except StoreError` 誤吞）要在前景路徑重走一遍 | A＋B 的風險 |
| 改動 | 約 45 行 | 約 30 行但需處理上列風險；且與 #744「哪些指令有期限」的決定衝突（C-14） | 最多 |
| 與 #873 | 背景行程持 `inflight`，期間的一般 `search` 走 #873 的 busy 路徑，零新機制 | 無關 | 同 A |

**建議 A。** 理由：(1) B 在列表本身慢過預算時餓死（量測 M1 的形狀），要靠「把預算開大」才行，等於又回到等；(2) A 不在前景做任何會被切斷的事，#626 的資料風險面只剩背景行程上那一個 `deadline`（#744 已有的機制），不新增 `except` 路徑；(3) #873 已經讓「別的行程在列」變成「立刻用本機索引」，A 只是讓「到期」也先交給別的行程；(4) 工單的完成判準「遠端慢時 search 在預算內回應、輸出標明索引新鮮度」A 直接滿足（預算＝本機時間）。C 先不做（J-870-1 附帶問）。

## 3. 設計（A）

### 3.1 行為（只限 `search` 預設路徑，且非 `--strict`、非 `--no-sync`）

`cmd_search` 原本呼叫 `store.sync(paths, throttle=True)`，改呼叫新的 `store.sync_or_defer(paths, say)`：

1. `AGORA_SYNC=inline`（測試與逃生口，仿 `AGORA_UPLOAD=inline`）→ 照舊 `store.sync(paths, throttle=True)`。
2. `sync_due` 為假（節流未到）→ 照舊（回本機索引，不碰鎖、不起行程）。
3. **從未同步過**（`sync_age` 為 `None`）或**本機索引是空的** → 照舊前景同步（下一點再加「太舊」）（沒有東西可以先回答，J-870-2）。
4. 其餘（到期、有舊索引）：
   - **索引太舊**（`sync_age` > `AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS`，預設 1800 s，J-870-8）→ 照舊前景同步（§4.1：閒置很久後的第一次查詢要新鮮）。
   - 先試 `inflight.hold`：`busy` → 印 #873 的既有那行，回本機索引（不起行程）。`held` → 立刻放開。
   - 距上次背景嘗試不到 `BG_SYNC_RETRY_S`（60 s，`<state>/bg-sync-attempt` 的 mtime，J-870-4）→ 不起行程，回本機索引（不再印提示，避免每次都吵；已有過舊提示）。
   - 否則寫 `bg-sync-attempt`、起**分離的背景行程** `python -m agora.sync_child --background`（`start_new_session=True`、`close_fds=True`、stdin／stdout／stderr 接 `DEVNULL`、`env=None`；形狀仿 `background.start`，`background.py:306-308`），印一行 stderr：`[agora] 本機索引的同步已到期，改在背景更新；這次先用本機索引（上次同步在 N 分鐘前）`，回本機索引。
5. 之後 `cmd_search` 的流程不變：`pending_index_count` 提示、`--json` 列形狀、`--fingerprint` 都不動。**過舊提示**（#611）：背景路徑也呼叫 `_warn_stale_sync`（超過 `AGORA_STALE_SYNC_MINUTES` 才印），所以門檻語意與 `--no-sync` 相同，沒有第二個門檻（J-870-3）。
6. 背景行程：`sync_child` 加 `--background`：以 `AGORA_BACKGROUND_SYNC_DEADLINE_SECONDS`（預設 900 s，`deadline.from_env`）為 `deadline` 呼叫 `store.sync(paths, throttle=True, deadline=…)`；用 `inflight` 持有；期限用完 → `DeadlineExceeded` 往上，行程以 exit 11 結束，**`last-sync` 不前進、已下載且建好索引的留著**（#744 C-5／C-6 現成行為）；`busy`／節流未到 → 立刻 exit 0。不印到終端（stdout 已是 DEVNULL）。
7. 壞的 `AGORA_BACKGROUND_SYNC_DEADLINE_SECONDS`、`AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS` 在 `_prepare_deadlines` 就驗（只驗，不用；與 `_writeback_deadline` 的「validate only」同一個作法），不到起行程才發現。

### 3.2 模組切割與依賴方向

| 模組 | 改動 | 不做 |
|---|---|---|
| `store.py`（約 +32 行） | 新 `sync_or_defer(paths, say) -> Index`；新常數 `BG_SYNC_RETRY_S = 60`；新 helper `_spawn_background_sync(paths)`（`subprocess.Popen`，放在 `kick_uploader` 旁） | 不改 `sync`／`_sync_round` 的簽名與行為；不改 `inflight`；不新增 `Drive` 路徑 |
| `sync_child.py`（約 +8 行） | `--background` 時帶期限，期限用完回 11 | 不改 TUI 用的現有路徑（不帶旗標＝照舊） |
| `cli.py`（約 +6 行） | `cmd_search` 預設路徑改呼叫 `sync_or_defer`，並在背景路徑呼叫 `_warn_stale_sync`；`_prepare_deadlines` 驗環境變數 | 不改 `--strict`／`--no-sync`；不改 `_sync_for`／`_presync`／寫入類指令 |
| `tests/conftest.py`（+1 行） | `isolated_home` 設 `AGORA_SYNC=inline`（仿 line 177 的 `AGORA_UPLOAD`） | 新測試自己 `delenv` 才走背景路徑 |

依賴：`cli → store → inflight`、`store → subprocess`（標準庫）；`sync_child` 仍只 import `store`。不新增環（`store` 不 import `sync_child`，以 `-m agora.sync_child` 起行程，與 `background.py` 同形）。

### 3.3 SOLID 與層級檢查

- S：決策（要不要背景）在 `store.sync_or_defer`，起行程是一個 helper，呈現在 `cli`。
- O：`sync`、`inflight`、`remote_exit` 不改；`sync_child` 加旗標（預設不變）。
- L／I：`sync` 的簽名不變；新增一個窄函式，沒有新協定。
- D：`cmd_search` 依賴 `store` 的一個函式，與現況同。
- 不符合的項目：`sync_child` 現在由 `tui_sync` 起，加了 `--background` 後有兩種呼叫者；以旗標區分而不是第二個模組，理由是兩者都是「一輪節流同步」，差別只有期限（精簡）。

### 3.4 精簡

- 砍掉：前景預算（B）、「前景短等」（C）、JSON 列的新鮮度欄位、新的過舊門檻、新環境變數之外的旗標（只有 `AGORA_SYNC`、`AGORA_BACKGROUND_SYNC_DEADLINE_SECONDS`、`AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS` 三個）、`<state>` 以外的新檔（只有 `bg-sync-attempt`）、背景行程的結果回報（沒有人讀）。
- 重用：`inflight`（#873）、`sync_child`（#491）、`background.start` 的 Popen 形狀、`_warn_stale_sync`／`AGORA_STALE_SYNC_MINUTES`（#611）、`deadline.from_env`（#744）、`sync` 的 `deadline` 參數與其不留半套狀態的保證。
- 估計：src 約 50 行（`store` +32、`sync_child` +8、`cli` +8、`conftest` +1＝49）、測試約 200 行。
- 更小的案：只做 #873（已合）。沒夠用：#873 只涵蓋「別的行程正在列」，穩態沒有別的行程時一般 `search` 仍等整輪（M1、M4）。

## 4. 給實作的契約（C-870-n）

測試共同做法：`tests/unit`，`world`／`env`（`_deadline_744_world`）＋假 rclone 的延遲設定；測試先 `monkeypatch.delenv("AGORA_SYNC")`（conftest 預設 inline）才走背景路徑；背景行程用真的 `python -m agora.sync_child`（子行程，環境繼承），等它結束後再斷言。

| # | 契約（輸入 → 輸出／錯誤） | 轉紅點（改壞什麼會紅） |
|---|---|---|
| C-870-1 | 到期、本機有索引、假 rclone 列表延遲 5 s：`search session` → exit 0、**1 s 內**回、列來自本機索引、**呼叫 rclone 的是背景行程而不是前景**（前景行程的 rclone 呼叫數 0）、stderr 恰有一行含「改在背景更新」 | 前景仍同步 → 耗時 ≥5 s 紅；不印提示 → 紅 |
| C-870-2 | 背景行程結束後（等它退出）：`last-sync` 前進、「另一台新上傳的 session」在下一次 `search`（節流未到）出現 | 背景行程不同步或不寫 `last-sync` → 紅；行程被父行程結束帶走（沒 `start_new_session`）→ 在父行程結束後紅 |
| C-870-3 | `AGORA_SYNC=inline`：到期 `search` 前景完成同步（耗時 ≥ 延遲）、不起行程、無背景提示 | 忽略開關 → 紅 |
| C-870-4 | `last-sync` 不存在（從未同步）或本機索引空：到期 `search` 前景同步（與現況相同），不起行程 | 一律走背景 → 空結果＋沒有更新（紅） |
| C-870-5 | 節流未到：`search` 不起行程、不碰 `inflight`、不印提示（現況） | 每次都起行程 → 呼叫數／行程數紅 |
| C-870-6 | 另一個行程持 `inflight`（#873 的情形）：回本機索引、印 #873 的既有那行、**不起行程** | 不先看 `busy` → 多起行程紅 |
| C-870-7 | 連續兩次到期 `search`（間隔 < `BG_SYNC_RETRY_S`，背景行程失敗或未完成）：只起一個背景行程；第二次不再印提示、不起行程 | 沒有 `bg-sync-attempt` → 起兩個（紅） |
| C-870-8 | 過舊：`last-sync` 比 `AGORA_STALE_SYNC_MINUTES` 舊 → 背景路徑 stderr 另有 #611 的「本機索引上次同步在 N 分鐘前…」；不舊 → 沒有 | 背景路徑不呼叫 `_warn_stale_sync` → 紅；用了另一個門檻 → 紅 |
| C-870-9 | 背景行程遇期限用完（`AGORA_BACKGROUND_SYNC_DEADLINE_SECONDS=1`、列表慢）：行程 exit 11、`last-sync` 不前進、本機索引與 mirror 沒有半套檔（`machine_state` 比對同 #744 測試）、下一次到期 `search`（過了 retry 間隔）再起一個 | 把 `DeadlineExceeded` 當離線吞掉而寫 `last-sync` → 紅 |
| C-870-10 | `--strict`、`--no-sync`、`show`／`continue` 等其他指令：行為與耗時不變（沿用既有測試，加 `--strict` 不被短路、不起行程各一格） | `--strict` 也走 `sync_or_defer` → warm 失效紅 |
| C-870-11 | `AGORA_BACKGROUND_SYNC_DEADLINE_SECONDS=abc`：`search`（非 strict、非 `--no-sync`）→ exit 1、InputError，**沒有任何 rclone 呼叫、不起行程**；`--no-sync`／`--strict` 不看它 | 驗證放在起行程之後 → 紅 |
| C-870-12 | 本機索引太舊（`last-sync` 比 `AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS` 舊；測試設 60 s 並把 `last-sync` 寫成 120 s 前）、遠端有一筆「剛 push」的新 session：一般 `search` → **前景同步**，第一次呼叫就含那筆；不起背景行程；沒有「改在背景更新」那行。在門檻內（30 s 前）→ 背景路徑（C-870-1） | 少了「太舊」判斷 → 第一次呼叫漏那筆（紅）；門檻比錯方向 → 兩格之一紅 |
| C-870-13 | memrecall 的指令形狀 `search session --json --fingerprint --no-sync`（`src/memrecall/agora_cli.py:24`）：即使到期、遠端慢，也**不起行程、不碰 Drive、耗時是本機時間**；`--strict` 同理不起行程 | `--no-sync` 也走 `sync_or_defer` → 起了行程（紅） |
| C-870-14 | `search session --strict`（權威路徑）：到期、遠端有剛 push 的新 session → 第一次呼叫就含它（前景），行為與 #873 之後相同；`inflight` busy 時也不短路 | `--strict` 走 `sync_or_defer` → 第一次漏那筆（紅） |
| C-870-15 | `AGORA_SYNC=inline` 且索引在門檻內、遠端有剛 push 的新 session：第一次 `search` 就含它（呼叫端要求新鮮的做法）；README 的 `search` 段寫明這個環境變數 | 忽略開關 → 漏那筆（紅）；README 沒寫 → 文件檢查格紅（grep `AGORA_SYNC`） |

測試的層級：C-870-1、2、7、9 要真的子行程（假 rclone 延遲）；其餘單元層即可（以 `monkeypatch` 替換 `_spawn_background_sync` 計次）。驗收門檻由 PM 定。

## 4.1 交接／孿生切換後第一次查詢（PMO 條件，G2：MLP#2866）

問題：換成背景同步後，換機或剛切換的 session 第一次 `search` 會不會因為本機索引落後而漏掉剛寫回（別台、別 session 剛 push）的內容？

**事實（repo 內看得到的；其他的標未驗）**
- **memrecall 從不同步**：它只送 `search session --json --fingerprint --no-sync` 與 `show session <id> --local-only`，`_is_allowed` 擋掉其他（`src/memrecall/agora_cli.py:4-5,24,76-80`；README／skill 也只用 `memrecall find`）。所以「交接後第一次 memrecall 就命中」**與 #870 無關**：命中與否取決於本機索引在那之前是否已被**別的東西**更新（warm 的 `search --strict`、#611 P2 的週期 `--strict` 更新者、#873 的 busy 路徑）。#870 不改這條路（C-870-13）。**未驗**：G2 實際用哪個更新者保證「切換前索引已含剛寫回的」——那是 MLP 側的排程，MyAiStorage 看不到。
- **孿生／sidecar 的 session 查找**：repo 內只看得到契約測試的形狀 `search session --filter tags=<role> --json --fingerprint`（`tests/unit/test_twin_contract.py:21-23`），是**一般（非 strict、有同步）的 search**——會受 #870 影響。sidecar 實際用的旗標（是否帶 `--strict`）**未驗**（程式在 MLP 側）。

**答案：會，但範圍很窄，且有三道保證。**
- 窄在哪：改動前，到期的一般 `search` 會先同步再答；改動後，到期的一般 `search` 先用上次同步的索引答（背景補）。差別只在「到期（≥ 節流秒數）且遠端有上次同步之後才寫的內容」的那一次呼叫；節流窗內本來就用本機索引（#863：最多落後 300 s，worker 600 s），這不是新風險。
- 保證 1（**太舊就前景**，C-870-12）：上次同步比 `AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS`（預設 1800 s）還舊，照舊前景同步。涵蓋「換機、容器重建（`last-sync` 不在，C-870-4）、閒置很久後的第一次查詢」——這是交接最常見的形狀。
- 保證 2（**要新鮮就用權威路徑**，C-870-14／15）：`--strict` 不變（一定連 Drive，第一次就含剛 push 的）；一般 `search` 想前景同步，設 `AGORA_SYNC=inline`（README 寫明；零新旗標）。**建議 MLP 的交接／孿生切換步驟用其中之一**，而不是靠一般 `search` 的副作用同步。
- 保證 3（誠實）：落在「索引在 30 分鐘內、距上次同步 ≥ 節流秒數」的呼叫，第一次可能漏掉剛 push 的；stderr 有「改在背景更新」那一行，**第二次**（背景完成後，通常數十秒）就有。這是 A 的取捨（§5 R-5），由 J-870-8 調整門檻大小。

**給 MLP PM 的需求（寫在摘要）**：G2 若用一般 `search` 找孿生／接手的 session，改用 `search --strict` 或在該呼叫設 `AGORA_SYNC=inline`；若用 memrecall，確認切換前已有 `--strict` 更新者跑過（memrecall 不同步）。這兩項**未驗**，由 MLP 側確認。

## 5. 風險與資料面（逐條；含 #626 提過的預算切斷風險）

- **R-1 預算切斷誤吞（#626 R1／R2）**：A 不在前景路徑加任何預算，所以 `_lost_in_cloud`、`_write_target`、`_directed_look` 等 `except StoreError` 都沒有新的被切斷來源。背景行程用的是 `sync` 既有的 `deadline`（#744 C-5：切斷＝丟 `DeadlineExceeded`，不退回離線、不寫 `last-sync`、不移動標記）。**不可逆風險＝無**：背景行程只寫本機索引／mirror／`last-sync`／`unfinished`／`cloud_missing` 標記，與前景同步同一份程式碼；不上傳、不刪 Drive。
- **R-2 `cloud_missing` 標記**：背景同步也會跑 `_confirm_missing`，和前景一樣只在完整列表之後標記；期限用完則不動（`store.py:4721`）。
- **R-3 與寫入的並行**：背景同步與 `continue`／`import` 的寫回並行，靠既有的 #610 `guard`／`_local_ahead`（TUI 的背景同步早就是這個情形，#491）。
- **R-4 行程洩漏／風暴**：背景行程自帶期限（900 s）並持 `inflight`，結束就放；重複起行程由 `inflight`（C-870-6）＋`bg-sync-attempt` 60 s 間隔（C-870-7）擋住。遠端離線時最壞＝每 60 s 一個短命行程各打一次列表，不比今天每次 `search` 都等一次差。
- **R-5 讀到過舊資料**：agent 一次可能讀到落後一輪的索引（≤ 節流 ＋ 一輪）。stderr 有提示；超過 15 分鐘另有 #611 提示。這是設計的取捨，不是缺陷；要新鮮用 `--strict`。
- **R-6 測試與正式環境的差異**：conftest 預設 `AGORA_SYNC=inline`，既有測試不受影響；背景路徑只被新測試涵蓋。要由 C-870-1／2／9 的子行程測試證明真的起得來（含 `-m agora.sync_child` 在 `uv run` 下找得到 `agora`）。
- **R-7（未驗）** `close_fds=True`＋`start_new_session=True` 下，背景行程不繼承父行程的 `continue` 鎖 fd（`background.py` 注解 design M3 同題）；以 C-870-2 的子行程測試釘住，未實跑。
- **R-8（未驗）** 真 Drive 的列表時間（22～26 s）取自工單內文，沒有重新量；缺失確認的耗時沒量。

## 6. PM 要定的點（J-870-1～6：PMO 12-20 採建議；J-870-7：PMO 已知會，不問本人；J-870-8 待 PM）

| # | 問題 | 建議 |
|---|---|---|
| J-870-1 | 方向：A（背景）、B（前景預算）、C（A＋前景短等 G 秒）？ | **A**；C 之後若 agent 覺得「剛過期一定拿到舊的」太煩再加 |
| J-870-2 | 從未同步或索引為空時仍前景同步（即使慢）？ | 是（沒有東西可先回答；warm 與 #873 已管冷開機） |
| J-870-3 | 新鮮度只放 stderr、過舊用 #611 同一個門檻；不改 `--json` 列形狀？ | 是（列形狀有測試釘住，加欄位會連動 sidecar／MLP 讀者） |
| J-870-4 | 值：`BG_SYNC_RETRY_S`＝60、`AGORA_BACKGROUND_SYNC_DEADLINE_SECONDS`＝900 | 照建議（900 與 warm 第一次嘗試的上限同量級） |
| J-870-5 | 範圍只限 `cmd_search` 預設路徑（`_sync_for`、`tui`、寫入類 presync 不動）？ | 是 |
| J-870-6 | conftest 預設 `AGORA_SYNC=inline`（既有測試不改）？ | 是 |
| J-870-8 | `AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS` 預設值（太舊就前景）：1800 s？越小越新鮮、越常前景等。 | 1800 s（比 #611 過舊提示 15 分鐘寬一倍；交接與容器重建一定超過）；PM 可依 G2 的容忍度調 |
| J-870-7 | 這是行為改動（`search` 可能回落後一輪的結果）：要不要本人（經 PMO）同意？ | 要（#870 是 d，但「同步策略屬介面」；至少 PMO 知會） |

## 7. PR 切分與總圖／決策清單

- 單一 PR（agora）：`store.py`、`sync_child.py`、`cli.py`、`tests/conftest.py`、`tests/unit/test_search_background_sync_870.py`（新；第一行 `import _guard`）、README 的 `search` 段（一句）。契約對照表放 PR 說明；#744 C-57 與 #611 過舊門檻的關係寫一句。
- `docs/architecture/overview.md`、`docs/architecture/decisions.md`：**與本設計同一個 commit 已更新**（overview：`sync_child.py` 一行與依賴行；decisions：D-870-1）。
- 與 #873：背景行程持 `inflight`，期間的一般 `search` 走 #873 的 busy 路徑；`--strict`（warm）不短路也不起行程。與 #744：前景 `--strict` 的期限不變；背景行程的期限是另一個變數。與 #611：過舊門檻共用。
