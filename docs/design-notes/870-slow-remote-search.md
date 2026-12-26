# 870：穩態遠端慢時，一般 `search` 不要等一整輪同步

狀態：設計 v1.3（依 REVIEW-870-2：刪 `AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS`、門檻改常數 3600 s；低-1／2／3；見 §8；PM 決定全採）。PMO 12-20 同意方向 A、J-870-1～6 採建議、J-870-7 已知會。作者模式，架構師親寫；待非作者審查者複審。

## 0. 結論

1. **量測（§1）**：一般 `search` 到期時是**沒有期限的前景同步**，耗時＝整庫列表＋變動 session 的批次下載（＋缺失確認）；遠端慢多少就等多少（量到 12.6 s = 列表 6 + 下載 6，兩者相加）。節流中與 `--no-sync` 不碰 Drive（0.0 s）。
2. **建議方向 A：到期的同步改放背景，這次用本機索引回答，stderr 標明索引新鮮度**（stale-while-revalidate）。理由與 B（前景加預算）、C（兩者混合）的比較見 §2。
3. 只動 `cmd_search` 一條路徑；`--strict`（warm、更新者）、`--no-sync`、寫入類指令的 presync 一律不變。
4. **完成判準（誠實版，中-4）**：在索引「夠新」（上次同步距今 ≤ 常數 `BACKGROUND_MAX_AGE_S`＝3600 s）時，遠端慢也不拖慢 `search`（本機時間）；**索引比這更舊（閒置很久後的第一次 `search`）仍前景等一整輪，與今天相同**——這是刻意的取捨（§2.1）；門檻是常數 3600 s（J-870-8，PM 已定）。
5. src 約 42 行、測試約 200 行、單一 PR。PM 要定的點：J-870-9（§6；建議不改 C-4）；J-870-1～8 已定。

## 1. 現況與量測

### 1.1 讀碼（main bbe6245a）

| 路徑 | 同步行為 | 期限 | 位置 |
|---|---|---|---|
| `search`（預設） | `store.sync(paths, throttle=True)`：`last-sync` 未滿 `AGORA_SYNC_THROTTLE_SECONDS`（預設 300）→ 回本機索引；到期 → 持 `inflight`（#873），`busy` → 回本機索引並印一行；否則**前景跑一整輪** | **沒有**（`deadline=None`） | `cli.py:633`、`store.py:4565-4590` |
| `search --no-sync` | `store.Index(paths)`，不碰 Drive；`_warn_stale_sync` 在超過 `AGORA_STALE_SYNC_MINUTES`（預設 15）時印過舊提示 | — | `cli.py:627-635`、`cli.py:597-621` |
| `search --strict` | 非節流，`AGORA_REMOTE_DEADLINE_SECONDS`（預設 60），用完 exit 11＋#873 提示行 | 60 s | `cli.py:629-631`、`cli.py:4111-4112` |
| 一輪的內容（`_sync_round`） | 整庫列表 `lsjson -R`（1 次）→ 變動 session：>1 筆用 1 次批次 `copy --files-from`，1 筆逐檔 `copyto`（`store.py:4670-4690`）→ 缺失確認（定向查詢）→ 寫 `last-sync`（只有整輪完成才寫，`store.py:4752`） | 無 | `store.py:4593-4753` |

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

**建議 A。** 理由：(1) B 在列表本身慢過預算時餓死（量測 M1 的形狀），要靠「把預算開大」才行，等於又回到等；(2) A 不在前景做任何會被切斷的事，#626 的資料風險面只剩背景行程上那一個 `deadline`（#744 已有的機制），不新增 `except` 路徑；(3) #873 已經讓「別的行程在列」變成「立刻用本機索引」，A 只是讓「到期」也先交給別的行程；(4) 工單的完成判準「遠端慢時 search 在預算內回應、輸出標明索引新鮮度」：在索引夠新時 A 直接滿足（預算＝本機時間；新鮮度＝stderr 那一行帶的「上次同步在 N 分鐘前」）。C 先不做（J-870-1 附帶問）。

### 2.1 取捨：「太舊就前景」讓閒置後的第一次 `search` 仍等一整輪（REVIEW-870 中-4）

常數 `BACKGROUND_MAX_AGE_S`（3600 s，J-870-8）把「索引太舊」的 `search` 留在前景（無期限，與今天相同）。代價：**閒置超過門檻後的第一次 `search` 仍會等列表＋下載**（量測 M1、M4 的形狀）；之後的 `search` 才是快的。換到的：久未同步的機器（換機、容器重建、閒置後恢復）第一次查詢不是用「很久以前」的索引答的。選項：

| 選項 | 閒置後第一次 search | 風險 |
|---|---|---|
| (a) 門檻小（1800 s） | 閒置 30 分鐘就又等 | 最新鮮；與工單目標衝突最大；不採 |
| (b) 門檻 3600 s（**PM 已定，常數**） | 閒置 1 小時以上才等 | 1 小時內最多落後一輪＋stderr 帶年齡 |
| (c) 不設門檻（只有從未同步／空索引前景） | 永遠不等（除冷機器） | 久未同步的索引會被拿來回答，只靠 stderr 說明；**不採**，真要時改常數（沒有環境變數，也沒有 `0` 的特殊語意） |

repo 內看得到的呼叫端（memrecall、孿生契約測試）都是 `--no-sync`，不經這條路（§4.1），所以沒有已知的呼叫端要靠 (a) 的新鮮度；未知的呼叫端（sidecar 的實際旗標未驗）有 `--strict`／`AGORA_SYNC=inline` 可用。因此建議 (b)：比 (a) 少等、比 (c) 保守，並寫明代價（本節）。

## 3. 設計（A）

### 3.1 行為（只限 `search` 預設路徑，且非 `--strict`、非 `--no-sync`）

`cmd_search` 原本呼叫 `store.sync(paths, throttle=True)`，改呼叫新的 `store.sync_or_defer(paths, say)`：

1. `AGORA_SYNC=inline`（測試與逃生口，仿 `AGORA_UPLOAD=inline`）→ 照舊 `store.sync(paths, throttle=True)`。
2. `sync_due` 為假（節流未到）→ 照舊（回本機索引，不碰鎖、不起行程）。
3. **從未同步過**（`sync_age` 為 `None`）或**本機索引是空的** → 照舊前景同步（下一點再加「太舊」）（沒有東西可以先回答，J-870-2）。
4. 其餘（到期、有舊索引）：**先**呼叫 `index_pending(paths, index, say)`（只碰本機；#222：上次 `remember` 沒建成的索引要在這次補上，中-1），再：
   - **索引太舊**（`sync_age` **嚴格大於**常數 `BACKGROUND_MAX_AGE_S`＝3600 s；剛好 3600 s 不算太舊）→ 照舊前景同步（§2.1、§4.1）。沒有環境變數、沒有壞值處理。**#985 修訂**：超過 3600 s **且沒有未完成的紀錄**才前景；前景那一輪開始了卻沒完成，之後改走下面的背景路徑並警告（`985-stale-index-sync.md` §3）。
   - 先試 `inflight.hold`：`busy` → 印 #873 的既有那行，回本機索引（不起行程）。`held` → 立刻放開。
   - 距上次背景嘗試不到 `BG_SYNC_RETRY_S`（60 s，`<state>/bg-sync-attempt` 的 mtime，J-870-4）→ 不起行程，回本機索引（不再印提示）。
   - 否則寫 `bg-sync-attempt`、起**分離的背景行程** `python -m agora.sync_child --background`（`start_new_session=True`、`close_fds=True`、stdin／stdout／stderr 接 `DEVNULL`、`env=None`；形狀仿 `background.start`，`background.py:306-308`），印一行 stderr：`[agora] 到期的同步改在背景進行，這次先用本機索引（上次同步在 N 分鐘前）`，回本機索引。**這一行不以 `[agora] 本機索引` 開頭**（那是 #611 的前綴，C-4 的斷言用它；句子本身含「這次先用本機索引」，C-870-8 只要求整行等於這句）。**起不了背景行程**（`Popen` 丟 `OSError`）→ 退回前景 `sync`（C-870-17），不印這一行。
5. 之後 `cmd_search` 的流程不變：`pending_index_count` 提示、`--json` 列形狀、`--fingerprint` 都不動。**不呼叫 `_warn_stale_sync`（中-2，採更小做法）**：新鮮度由上面那一行自己帶（「上次同步在 N 分鐘前」），所以 #611 的 C-4（plain `search` 不印 `[agora] 本機索引…` 過舊提示、不讀 `AGORA_STALE_SYNC_MINUTES`）**完全不變、既有測試不改**。（若 PM 想要背景路徑也印 #611 的三種句子，就是修訂 C-4，見 J-870-9。）
6. 背景行程：`sync_child` 加 `--background`：以**常數** 900 s（`sync_child.BACKGROUND_SYNC_DEADLINE_S = 900`，定義在 `sync_child.py`，精簡：不開環境變數；**實作要在呼叫時讀取**這個模組屬性，不可在 import 時綁成預設參數，否則 C-870-9 的 `monkeypatch.setattr(sync_child, …)` 無效）為 `deadline` 呼叫 `store.sync(paths, throttle=True, deadline=Deadline(900))`；用 `inflight` 持有；期限用完 → `DeadlineExceeded` 照 `sync_child` 現有的 `except Exception`（exit 2）結束，**不新增 exit 碼對應**（子行程的 stdout／stderr／exit 碼都沒有讀者）；**`last-sync` 不前進、已下載且建好索引的留著**（#744 C-5／C-6 現成行為，限列表與下載階段，見 R-2）。`busy`／節流未到 → 立刻 exit 0。
7. 沒有新的 `_prepare_deadlines` 驗證（沒有新的期限環境變數）。

### 3.2 模組切割與依賴方向

| 模組 | 改動 | 不做 |
|---|---|---|
| `store.py`（約 +35 行） | 新 `sync_or_defer(paths, say) -> Index`（內含 `index_pending` 與太舊判斷）；新常數 `BG_SYNC_RETRY_S = 60`、`BACKGROUND_MAX_AGE_S = 3600`；新 helper `_spawn_background_sync(paths)`（`subprocess.Popen`，放在 `kick_uploader` 旁） | 不改 `sync`／`_sync_round` 的簽名與行為；不改 `inflight`；不新增 `Drive` 路徑 |
| `sync_child.py`（約 +4 行） | 定義常數 `BACKGROUND_SYNC_DEADLINE_S = 900`；`--background` 時於呼叫時讀取它作期限（不新增 exit 碼對應） | 不改 TUI 用的現有路徑（不帶旗標＝照舊） |
| `cli.py`（約 +2 行） | `cmd_search` 預設路徑改呼叫 `sync_or_defer` | 不改 `--strict`／`--no-sync`；不改 `_sync_for`／`_presync`／寫入類指令 |
| `tests/conftest.py`（+1 行） | `isolated_home` 設 `AGORA_SYNC=inline`，**放在 `if "integration" not in request.keywords` 分支內，與 `AGORA_UPLOAD`（line 177）同處**（低-4；整合測試本來就用真的行程） | 新測試自己 `delenv` 才走背景路徑 |

依賴：`cli → store → inflight`、`store → subprocess`（標準庫）；`sync_child` 仍只 import `store`。不新增環（`store` 不 import `sync_child`，以 `-m agora.sync_child` 起行程，與 `background.py` 同形）。

### 3.3 SOLID 與層級檢查

- S：決策（要不要背景）在 `store.sync_or_defer`，起行程是一個 helper，呈現在 `cli`。
- O：`sync`、`inflight`、`remote_exit` 不改；`sync_child` 加旗標（預設不變）。
- L／I：`sync` 的簽名不變；新增一個窄函式，沒有新協定。
- D：`cmd_search` 依賴 `store` 的一個函式，與現況同。
- 不符合的項目：`sync_child` 現在由 `tui_sync` 起，加了 `--background` 後有兩種呼叫者；以旗標區分而不是第二個模組，理由是兩者都是「一輪節流同步」，差別只有期限（精簡）。

### 3.4 精簡

- 砍掉：前景預算（B）、「前景短等」（C）、JSON 列的新鮮度欄位、新的過舊門檻、**背景路徑的 `_warn_stale_sync`、`AGORA_BACKGROUND_SYNC_DEADLINE_SECONDS`（改常數 900 s）、sync_child 的 exit-11 對應（REVIEW-870 精簡三項全採）**、`AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS`（REVIEW-870-2：沒有需要在執行時調它的人，改常數 3600 s；`0` 特例隨之消失）；公開環境變數只剩 `AGORA_SYNC`（逃生口；留環境變數是因為 §4.1 要讓呼叫端能要求前景，仿 `AGORA_UPLOAD`）、`<state>` 以外的新檔（只有 `bg-sync-attempt`）、背景行程的結果回報（沒有人讀）。
- 重用：`inflight`（#873）、`sync_child`（#491）、`background.start` 的 Popen 形狀、`index_pending`（#222）、`Deadline`（#744）、`sync` 的 `deadline` 參數與其不留半套狀態的保證。
- 估計：src 約 42 行（`store` +35、`sync_child` +4、`cli` +2、`conftest` +1，加總 42；`conftest` 是測試設定）、測試約 200 行。
- 更小的案：只做 #873（已合）。沒夠用：#873 只涵蓋「別的行程正在列」，穩態沒有別的行程時一般 `search` 仍等整輪（M1、M4）。

## 4. 給實作的契約（C-870-n）

測試共同做法：`tests/unit`，`world`／`env`（`_deadline_744_world`）＋假 rclone 的延遲設定；測試先 `monkeypatch.delenv("AGORA_SYNC")`（conftest 預設 inline）才走背景路徑；背景行程用真的 `python -m agora.sync_child`（子行程，環境繼承），等它結束後再斷言。

| # | 契約（輸入 → 輸出／錯誤） | 轉紅點（改壞什麼會紅） |
|---|---|---|
| C-870-1 | 到期（`last-sync` 寫成「現在 − 600 s」，**不是刪掉**，低-5）、本機有索引、假 rclone 列表延遲 5 s：`search session` → exit 0、**1 s 內**回、列來自本機索引、stderr 恰有一行含「改在背景進行」且不以 `[agora] 本機索引` 開頭。（「前景沒打 rclone」不另斷言：共用的 calls.log 沒有 pid，背景行程也會寫，低-7；耗時 <1 s ＜ 延遲 5 s 已足以區分前景） | 前景仍同步 → 耗時 ≥5 s 紅；不印提示 → 紅 |
| C-870-2 | 背景行程結束後（等它退出）：`last-sync` 前進、「另一台新上傳的 session」在下一次 `search`（節流未到）出現 | 背景行程不同步或不寫 `last-sync` → 紅；行程被父行程結束帶走（沒 `start_new_session`）→ 在父行程結束後紅 |
| C-870-3 | `AGORA_SYNC=inline`：到期 `search` 前景完成同步（耗時 ≥ 延遲）、不起行程、無背景提示 | 忽略開關 → 紅 |
| C-870-4 | `last-sync` 不存在（從未同步）或本機索引空：到期 `search` 前景同步（與現況相同），不起行程 | 一律走背景 → 空結果＋沒有更新（紅） |
| C-870-5 | 節流未到：`search` 不起行程、不碰 `inflight`、不印提示（現況） | 每次都起行程 → 呼叫數／行程數紅 |
| C-870-6 | 另一個行程持 `inflight`（#873 的情形）：回本機索引、印 #873 的既有那行、**不起行程** | 不先看 `busy` → 多起行程紅 |
| C-870-7 | 連續兩次到期 `search`（間隔 < `BG_SYNC_RETRY_S`，背景行程失敗或未完成）：只起一個背景行程；第二次不再印提示、不起行程。兩個 `search` 同時通過檢查最多多起一個短命行程（它在 `sync()` 的 busy 分支返回），有界（低-8） | 沒有 `bg-sync-attempt` → 起兩個（紅） |
| C-870-8 | **#611 C-4 不變（中-2；對齊實作，PM 決定）**：背景路徑的 stderr：(1) **沒有任何一行以 `[agora] 本機索引` 開頭**（#611 C-4 的前綴）；(2) 不含「不是正整數」（`AGORA_STALE_SYNC_MINUTES=abc` 時不讀它）；(3) 背景那一行**整行等於 §3.1 第 4 點的句子**：`[agora] 到期的同步改在背景進行，這次先用本機索引（上次同步在 N 分鐘前）`（N＝`int(年齡秒 // 60)`）。句子本身含「這次先用本機索引」（PM 決定保留），所以**不能**再要求整行不含「本機索引」；既有 `test_T4_C4_plain_search_does_not_print_even_when_the_stamp_stays_stale` 與 `test_T4_C4_strict_does_not_print_it` 一字不改仍綠 | 背景路徑呼叫 `_warn_stale_sync` 或把句子改成以 `[agora] 本機索引` 開頭 → (1) 紅；句子被改字 → (3) 紅；讀了 `AGORA_STALE_SYNC_MINUTES` → (2) 紅 |
| C-870-17 | **起不了背景行程時退回前景（實作多出的退路，補記）**：`_spawn_background_sync` 因 `OSError` 起不了行程 → `sync_or_defer` 退回 `sync(paths, throttle=True)`（前景，與改動前相同），不印背景那一行、不回落後的索引 | 起不了就照樣回本機索引並印「改在背景進行」→ 說謊（紅） |
| C-870-9 | 背景同步在**列表階段**遇期限用完：**測試做法寫死——行程內呼叫 `sync_child.main(["--background"])`，以 `monkeypatch.setattr(sync_child, "BACKGROUND_SYNC_DEADLINE_S", 1)` 縮短期限、假 rclone 列表延遲 5 s**（不新增任何公開環境變數，也不起真子行程）：`last-sync` 不前進、本機索引與 mirror 沒有半套檔（`machine_state` 比對同 #744 測試）、再呼叫一次（過了 retry 間隔）會再嘗試。**不斷言 exit 碼**（低-2） | 把 `DeadlineExceeded` 當離線吞掉而寫 `last-sync` → 紅 |
| C-870-10 | `--strict`、`--no-sync`、`show`／`continue` 等其他指令：行為與耗時不變（沿用既有測試，加 `--strict` 不被短路、不起行程各一格） | `--strict` 也走 `sync_or_defer` → warm 失效紅 |
| C-870-11 | 門檻是常數（REVIEW-870-2）：設定 `AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS=1`（或 `0`、`abc`）對 `search` 的分支與 stderr **完全沒有影響**（不讀它）；索引年齡**剛好** 3600 s → 背景路徑，3601 s → 前景（嚴格大於） | 讀了該環境變數 → 紅；`>=` 寫成 `>`／反過來 → 邊界格紅 |
| C-870-12 | **索引超過常數門檻 → 前景**（用真常數 3600 s，與 C-870-11 同一組數字）：`last-sync` 寫成「現在 − 3601 s」、遠端有一筆「剛 push」的新 session：一般 `search` → **前景同步**，第一次呼叫就含那筆；不起背景行程；沒有「改在背景進行」那行。`last-sync` 寫成「現在 − 3000 s」→ 背景路徑（C-870-1）。行程內呼叫即可（不 monkeypatch 門檻） | 少了「太舊」判斷 → 第一次呼叫漏那筆（紅）；門檻比錯方向 → 兩格之一紅 |
| C-870-13 | memrecall 的指令形狀 `search session --json --fingerprint --no-sync`（`src/memrecall/agora_cli.py:24`）與孿生契約測試的形狀 `search session --filter tags=… --sort updated --json --no-sync`（`tests/unit/test_twin_contract.py:21-22`）：即使到期、遠端慢，也**不起行程、不碰 Drive、耗時是本機時間**；`--strict` 同理不起行程 | `--no-sync` 也走 `sync_or_defer` → 起了行程（紅） |
| C-870-14 | `search session --strict`（權威路徑）：到期、遠端有剛 push 的新 session → 第一次呼叫就含它（前景），行為與 #873 之後相同；`inflight` busy 時也不短路 | `--strict` 走 `sync_or_defer` → 第一次漏那筆（紅） |
| C-870-15 | `AGORA_SYNC=inline` 且索引在門檻內、遠端有剛 push 的新 session：第一次 `search` 就含它（呼叫端要求新鮮的做法）；README 的 `search` 段寫明這個環境變數 | 忽略開關 → 漏那筆（紅）；README 沒寫 → 文件檢查格紅（grep `AGORA_SYNC`） |
| C-870-16 | **#222 不退（中-1）**：有 `pending-index` 標記的 session（`remember` 後索引失敗）、`last-sync` 到期且走背景路徑：第一次 `search` 的結果就含該 session（`index_pending` 在背景路徑之前跑）、標記被清掉；不起行程與否都成立 | `sync_or_defer` 在背景分支前沒呼叫 `index_pending` → 結果缺列（紅） |

測試的層級：C-870-1、2、7 要真的子行程（假 rclone 延遲）；C-870-9、12 行程內呼叫（常數以 `monkeypatch` 縮短，不新增公開環境變數）；其餘單元層即可（以 `monkeypatch` 替換 `_spawn_background_sync` 計次）。驗收門檻由 PM 定。

## 4.1 交接／孿生切換後第一次查詢（PMO 條件，G2：MLP#2866；v1.2 更正）

**#985 修訂**：下文「超過 3600 s 一律前景」現為「超過 3600 s 且沒有未完成的紀錄才前景」；有未完成紀錄時回本機索引、起背景同步並警告結果可能落後（`985-stale-index-sync.md`）。

問題：換成背景同步後，換機或剛切換的 session 第一次 `search` 會不會因為本機索引落後而漏掉剛寫回的內容？

**事實（repo 內看得到的；其他標未驗）**
- **memrecall 從不同步**：只送 `search session --json --fingerprint --no-sync` 與 `show session <id> --local-only`（`src/memrecall/agora_cli.py:4-5,24,76-80`）。
- **孿生契約測試也是 `--no-sync`（更正 v1.1 的錯引）**：`tests/unit/test_twin_contract.py:21-22` 的 `_search_role` 是 `search session --filter tags=<role> --sort updated --json --no-sync`——**沒有 `--fingerprint`，有 `--no-sync`**。所以 repo 內看得到的兩條「交接／孿生」查找都**不經 #870 的路徑**（C-870-13 釘住）。
- **未驗**：sidecar／MLP 實際用的旗標（是否有人在交接時呼叫一般的、會同步的 `search`）——程式在 MLP 側，MyAiStorage 看不到；#611 P2 的週期 `--strict` 更新者是否存在、多久跑一次——repo 內沒有對應程式。

**結論**
- 對 repo 內可見的兩條路，#870 **不改變**行為：它們讀的是「別的東西」更新過的本機索引，命中與否取決於切換前那個更新者（`--strict`／warm）有沒有跑過——**與 #870 無關，也未驗**（MLP 側）。
- 對「若有人呼叫一般 `search` 做交接查找」（未驗是否存在）：影響只在「到期且遠端有上次同步之後才寫的內容」的那一次呼叫；節流窗內本來就用本機索引（#863：落後最多 300 s，worker 600 s），不是新風險。三道保證：(1) 索引比常數 3600 s 舊或從未同步 → 前景（C-870-12／4），代價見 §2.1；(2) `--strict` 不變（C-870-14）、`AGORA_SYNC=inline` 要求前景（C-870-15，README 寫明）；(3) 誠實限制：索引在門檻內且到期的那一次，第一次可能漏剛 push 的，stderr 有說明，第二次（背景完成後）就有。

**給 MLP PM 的需求（重寫；全部未驗，MLP 側確認）**：(1) 確認交接／孿生切換查 session 用的是 `--no-sync`（那就不受 #870 影響，改為確認切換前**有更新者**——warm 或週期 `--strict`——已把剛寫回的拉進索引）；(2) 若有任何一步用一般（會同步的）`search` 找剛寫回的 session，改用 `search --strict`，或在該呼叫設 `AGORA_SYNC=inline`。**不要求** MLP 改既有的 `--no-sync` 呼叫。

## 5. 風險與資料面（逐條；含 #626 提過的預算切斷風險）

- **R-1 預算切斷誤吞（#626 R1／R2）**：A 不在前景路徑加任何預算，所以 `_lost_in_cloud`、`_write_target`、`_directed_look` 等 `except StoreError` 都沒有新的被切斷來源。背景行程用的是 `sync` 既有的 `deadline`（#744 C-5：切斷＝丟 `DeadlineExceeded`，不退回離線、不寫 `last-sync`、不移動標記）。**資料風險等同現況（REVIEW-870-impl 低-1 更正；v1.2 的「只寫本機、不上傳、不刪」不實）**：背景同步做的事＝**與現在前景 `sync` 完全相同，只是換成另一個行程**。包含 `sync()` 預設的 `kick_uploader`（`store.py:4599-4600`：有待上傳項目就起上傳器，上傳 outbox；`queued_for_trash` 非空時，上傳器的 `process_trash_queue` 會處理待移垃圾桶的佇列，`background.py:148-159`）——前景 `search` 今天也這樣；**不把 `kick=False` 寫進實作**，那會改現行行為。所以本單沒有新增任何資料風險類別，只是這些工作多了一個可能發生在背景行程的時點（期限、並行與 #610 的保護都是 `sync` 既有的）。 `_lost_in_cloud`（`cli.py:454`）、`_write_target`（`cli.py:1764`）在別的指令路徑，這條路沒有新的被切斷來源。
- **R-2 `cloud_missing` 標記**：背景同步也會跑 `_confirm_missing`，和前景一樣只在完整列表之後標記。**列表或下載階段**期限用完 → `raise out_of_budget`（`store.py:4725`）在標記與 `last-sync` 之前，兩者都不動；**但缺失確認階段**期限用完是 `except RemoteStop … break`（`store.py:2614`）後函式正常返回、`last-sync` 照寫（確認留到下一輪，約 300 s 後；標記不會錯，只是慢），所以 C-870-9 限定在列表階段（低-3）。
- **R-3 與寫入的並行**：背景同步與 `continue`／`import` 的寫回並行，靠既有的 #610 `guard`／`_local_ahead`（TUI 的背景同步早就是這個情形，#491）。
- **R-4 行程洩漏／風暴**：背景行程自帶期限（900 s）並持 `inflight`，結束就放；重複起行程由 `inflight`（C-870-6）＋`bg-sync-attempt` 60 s 間隔（C-870-7）擋住。遠端離線時最壞＝每 60 s 一個短命行程各打一次列表，不比今天每次 `search` 都等一次差。`bg-sync-attempt` 的檢查與寫入不是原子的：兩個 `search` 同時通過會多起一個行程，但它在 `sync()` 的 busy 分支（`store.py:4578-4580`）立刻返回，有界（低-8）。
- **R-5 讀到過舊資料**：agent 一次可能讀到落後一輪的索引（≤ 節流 ＋ 一輪）。stderr 那一行帶年齡（不再另印 #611 的句子，見 §3.1 第 5 點）。這是設計的取捨，不是缺陷；要新鮮用 `--strict`。
- **R-6 測試與正式環境的差異**：conftest 預設 `AGORA_SYNC=inline`，既有測試不受影響；背景路徑只被新測試涵蓋。要由 C-870-1／2／7 的真子行程測試證明真的起得來（C-870-9 是行程內呼叫，證不了這點）（含 `-m agora.sync_child` 在 `uv run` 下找得到 `agora`）。
- **R-7（未驗）** `close_fds=True`＋`start_new_session=True` 下，背景行程不繼承父行程的 `continue` 鎖 fd（`background.py` 注解 design M3 同題）。讀碼成立（`os.open` 預設不可繼承、`Popen(close_fds=True)`、鎖在 `with` 區塊內且 Popen 前已放），**沒有任何契約實測它**：C-870-2 的真子行程只驗「父行程結束後背景仍完成」，C-870-9 改行程內呼叫、不涉及子行程。實作時若要驗，另加一格（起子行程後立刻另一行程取 `inflight` 得 `held`）；本設計不要求。
- **R-9 未驗／不做（REVIEW-870-impl 低-3、低-4；REVIEW-870-arch L1／L3）**：
  - `bg-sync-attempt` 在 `Popen` **之前** touch（`_spawn_background_sync`）：`Popen` 失敗而退回前景同步後，接下來 60 s 內的到期 `search` 不會再試前景、直接回本機索引（`recent`）。無害（前景同步剛跑過一輪），不改程式（L3）。
  - integration 測試（`tests/integration/`）沒有設 `AGORA_SYNC=inline`（設計 §3.2 把它放在非 integration 分支，與 `AGORA_UPLOAD` 同處）：整合測試的預設 `search` 在真 Drive 上可能走背景路徑、回到上一輪索引。需要真的 rclone 設定，**這裡無法跑，未驗**；不改程式，由 PM 決定要不要在整合分支也設（低-3）。
  - `sync_or_defer(paths, say=warn)` 的 `say` 參數目前沒有呼叫端傳值（`cli.py:633`）：**不做**，不改程式（低-4；與 `sync()` 的 `say` 簽名風格一致，留著無害）。
  - `index.db.execute("SELECT 1 FROM sessions")` 直接碰 `Index` 連線判「索引空」：同模組、`known()` 較貴，**不做**（L1）。
- **R-8（未驗）** 真 Drive 的列表時間（22～26 s）取自工單內文，沒有重新量；缺失確認的耗時沒量。

## 6. PM 要定的點（J-870-1～6：PMO 12-20 採建議；J-870-7：PMO 已知會，不問本人；J-870-8、J-870-9 待 PM）

| # | 問題 | 建議 |
|---|---|---|
| J-870-1 | 方向：A（背景）、B（前景預算）、C（A＋前景短等 G 秒）？ | **A**；C 之後若 agent 覺得「剛過期一定拿到舊的」太煩再加 |
| J-870-2 | 從未同步或索引為空時仍前景同步（即使慢）？ | 是（沒有東西可先回答；warm 與 #873 已管冷開機） |
| J-870-3 | 新鮮度只放 stderr（那一行帶年齡）、不改 `--json` 列形狀？ | 是（列形狀有測試釘住，加欄位會連動 sidecar／MLP 讀者）；v1.2：不再借用 #611 的過舊句子（J-870-9） |
| J-870-4 | 值：`BG_SYNC_RETRY_S`＝60、背景期限常數 900 s | 照建議（900 與 warm 第一次嘗試的上限同量級） |
| J-870-5 | 範圍只限 `cmd_search` 預設路徑（`_sync_for`、`tui`、寫入類 presync 不動）？ | 是 |
| J-870-6 | conftest 預設 `AGORA_SYNC=inline`（既有測試不改）？ | 是 |
| J-870-8 | 太舊就前景的門檻 | **已定（PM）：常數 3600 s，不開環境變數**（理由：repo 內可見的呼叫端都是 `--no-sync`，沒有人需要在執行時調；1800 s 讓閒置 30 分鐘就又等整輪；要改改程式碼）。§2.1 三選項留作取捨紀錄 |
| J-870-9 | 背景路徑要不要也印 #611 的過舊句子（＝修訂 #611 C-4、改該測試的預期）？ | **不要**（更小做法：新鮮度由背景那一行帶年齡；C-4 與既有測試不動）。若 PM 要改 C-4：C-4 被取代的範圍＝「plain `search` 在**到期且走背景**時印 #611 過舊句子」，只改 `test_T4_C4_plain_search_does_not_print_even_when_the_stamp_stays_stale` 該情境的預期（**修正 v1.2 的說法**：分支判斷不看 Drive 可不可達；該測試把 `last-sync` 寫成 3600 s 前，而門檻是「嚴格大於 3600 s」，所以**會走背景路徑**——它之所以現在綠，只因 conftest 預設 `AGORA_SYNC=inline` 走前景。若修訂 C-4 又在該測試 `delenv("AGORA_SYNC")`，它會印背景那一行而不是離線提示，預期要跟著改）；PR 說明貼 C-4 原文與新文 |
| J-870-7 | 這是行為改動（`search` 可能回落後一輪的結果）：要不要本人（經 PMO）同意？ | 要（#870 是 d，但「同步策略屬介面」；至少 PMO 知會） |

## 7. PR 切分與總圖／決策清單

- 單一 PR（agora）：`store.py`、`sync_child.py`、`cli.py`、`tests/conftest.py`、`tests/unit/test_search_background_sync_870.py`（新；第一行 `import _guard`）、README 的 `search` 段（`AGORA_SYNC=inline`、背景更新那一行，各一句）。契約對照表放 PR 說明；#744 C-57 與 #611 的關係（C-4 不變）寫一句。
- `docs/architecture/overview.md`、`docs/architecture/decisions.md`：**與本設計同一個 commit 已更新**（overview：`sync_child.py` 一行與依賴行；decisions：D-870-1）。
- 公開環境變數：只有 `AGORA_SYNC=inline`（無新增的門檻或期限變數）。
- 與 #873：背景行程持 `inflight`，期間的一般 `search` 走 #873 的 busy 路徑；`--strict`（warm）不短路也不起行程。與 #744：前景 `--strict` 的期限不變；背景行程的期限是常數 900 s。與 #611：C-4 不變；背景路徑不印 #611 的句子。

## 8. 審查處理表（REVIEW-870，commit 93e9c211）

| 項 | 處理 |
|---|---|
| 中-1 `index_pending`（#222） | **修**：`sync_or_defer` 在背景分支前先 `index_pending`（§3.1 第 4 點）；C-870-16（缺了即缺列而紅） |
| 中-2 #611 C-4 | **採更小做法**：背景路徑不呼叫 `_warn_stale_sync`，一行背景提示自己帶年齡且不以 `[agora] 本機索引` 開頭；C-4 與既有測試不改（C-870-8 釘住）。PM 若要明確修訂 C-4，見 J-870-9（範圍與測試改法已寫） |
| 中-3 §4.1 孿生引用 | **修**：更正為 `--no-sync`、無 `--fingerprint`（`test_twin_contract.py:21-22`）；結論與給 MLP 的需求重寫；sidecar 實際旗標、#611 P2 更新者標「未驗」；C-870-13 加入孿生形狀 |
| 中-4 MAX_AGE 取捨 | **寫明**：§0 第 4 點改成有條件的完成判準；新增 §2.1 三選項與代價；J-870-8 建議改 3600 s（理由在表中） |
| 低-1 「不上傳」 | v1.2 修過一次但仍殘留「不刪 Drive」「只寫本機」；**REVIEW-870-impl 低-1 更正**：R-1 改成「背景同步＝與前景 `sync` 完全相同、只是換行程，資料風險等同現況」（含 kick 上傳器與處理垃圾桶佇列）；不改 `kick` |
| REVIEW-870-impl 低-3／低-4、REVIEW-870-arch L1／L3 | 寫進 R-9（未驗／不做），不改程式 |
| 低-2 exit 11 | 修（並採精簡）：刪 exit-11 對應；C-870-9 改斷言狀態 |
| 低-3 `_confirm_missing` 期限 | 修：R-2 寫明；C-870-9 限定列表階段；行號更正為 4725／2614 |
| 低-4 conftest 分支 | 修：寫在 §3.2（非 integration 分支，與 `AGORA_UPLOAD` 同處） |
| 低-5 夾具 | 修：C-870-1 的到期＝寫舊時戳（現在 − 600 s），不是刪檔；`measure.py` 是量測腳本，不當夾具範本（其 `copy` 標籤誤分類只影響標籤，數字不受影響，不改） |
| 低-6 行數不一致 | 修：§3.2 與 §3.4 統一為約 40 行（store +36、sync_child +4、cli +2、conftest +1） |
| 低-7 calls.log 無 pid | 修：C-870-1 不斷言「前景呼叫數 0」，以耗時 <1 s ＜ 延遲 5 s 區分 |
| 低-8 attempt 不原子 | 修：R-4 與 C-870-7 註明有界 |
| 精簡：背景路徑 `_warn_stale_sync` | **採**（見中-2） |
| 精簡：`AGORA_BACKGROUND_SYNC_DEADLINE_SECONDS` | **採**：改常數 900 s；C-870-11 改為驗 MAX_AGE 壞值（v1.3 已取代：環境變數整個刪掉） |
| 精簡：sync_child exit-11 | **採** |
| 精簡：`AGORA_SYNC` 改模組開關 | **不採**：§4.1 需要呼叫端能要求前景（C-870-15），模組開關辦不到；先例是公開的 `AGORA_UPLOAD=inline` |
| 事實核對 #4、#7、#9、#10、#17、#18 的行號 | 已更正（`cli.py:4111-4112`、`store.py:4593-4753`、`4752`、`4725`、`2614`、`cli.py:454`／`1764`） |
| REVIEW-870-2 中-1 `MAX_AGE=0` 語意矛盾 | **消除**：刪環境變數與 `0` 特例（隨精簡），門檻是常數；C-870-11 改為「不讀該環境變數＋邊界 3600／3601」，C-870-12 改「超過常數門檻→前景」 |
| REVIEW-870-2 精簡：刪 `AGORA_BACKGROUND_SYNC_MAX_AGE_SECONDS` | **採**（PM 決定）：改常數 `BACKGROUND_MAX_AGE_S = 3600`；同步改 §0、§2.1、§3.1、§3.2、§3.4、§4（C-870-11／12）、§4.1、§6（J-870-8）、§7（README 段）、decisions D-870-1、overview |
| REVIEW-870-2 低-1 J-870-9 離線說法 | **更正**：分支與 Drive 可達與否無關；該 C-4 測試因 `AGORA_SYNC=inline` 才走前景（J-870-9 已改寫） |
| REVIEW-870-2 低-2 C-870-9 手法矛盾 | **寫死**：行程內呼叫 `sync_child.main(["--background"])`＋`monkeypatch` 縮 `BACKGROUND_SYNC_DEADLINE_S`；不新增公開環境變數；R-7 改寫為「未驗」並說明沒有契約實測 fd 繼承 |
| REVIEW-870-3 N-1～N-3＋C-870-12 數字 | **修**（文字同步）：§0 第 5 點 42 行；R-6 改 C-870-1／2／7；`BACKGROUND_SYNC_DEADLINE_S` 定義在 `sync_child.py` 且呼叫時讀取；C-870-12 統一用真常數 3601／3000 |
| REVIEW-870-2 低-3 行數不加總 | **修**：store +35、sync_child +4、cli +2、conftest +1＝約 42 行（§3.2、§3.4 一致） |
| REVIEW-870-2 新增建議：C-870-8 加「背景那行不含『本機索引』」斷言 | v1.3 曾採；**被取代（實作對齊，PM 決定）**：背景句子保留「這次先用本機索引」，C-870-8 改成三條（無行以 `[agora] 本機索引` 開頭、不含「不是正整數」、整行等於 §3.1 的句子），見下一列 |
| 實作對齊（C-870-8 改寫、C-870-17、README） | C-870-8 改寫如上；新增 C-870-17（起不了背景行程時退回前景同步，實作多出的退路，補記）；README 的 `search` 段（`AGORA_SYNC=inline`、背景更新那一行）**由實作補**（設計 §7 原本就列為同一 PR 的項目，這裡只記實際由實作完成） |
