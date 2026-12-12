# #744 第二步：遠端讀寫的單一期限、定向取得、限流退避與 outbox 狀態

狀態：設計提案（作者模式），待非作者審查。接在 `744-show-deterministic.md`（PR-A，`show --local-only`，已合併）之後。本文把後續三個 PR 定到可實作的程度：**PR-B 寫到契約（C-n）**；PR-C、PR-D 只寫介面與契約摘要（R-n、S-n），實作前各自補完整設計。

證據標記：**確定**＝讀碼可見（附位置）；**推論**＝由讀碼推得、未實測；**未驗**＝需要真遠端或真 rclone 才知道。本文所有測試都用 repo 隔離 fixture 與 `tests/fakes/fake_rclone.py`，真遠端延遲與配額行為一律未驗。

## 問題與現況（讀碼，main 43347bfd 之後）

- **確定**：`Drive._run` 的 `timeout` 預設 `None`（`src/agora/store.py:600-610`）；整份遠端列表 `lsjson gdrive:sessions -R --fast-list --hash`（`store.py:671-675`）、批次下載（`store.py:768-803`）、單檔下載 `copyto`（`store.py:758-761`）、`lease` 的下載（`lease.py:175`、`lease.py:283`）都沒有傳 timeout。只有定向的 `_directed_look` 有 10 秒（`store.py:1813-1835`），而且它只限那一次 look。
- **確定**：`show` 先 `_sync_for`：節流同步，ID 未知再強制完整同步（`cli.py:297-307`）；`store.sync` 先啟上傳器再列整庫（`store.py:3565-3576`）。`search --strict` 走 `store.sync(strict=True, strict_missing=True)`（`cli.py:500`）。`import` 一開始就 `store.sync(paths, throttle=True)`（`cli.py:703`），之後才匯出、入 outbox、起上傳器（`_uploaded`，`cli.py:236-262`）。
- **確定**：非 strict 的 `sync` 在列表失敗時不丟錯，只印離線說明並退回本機索引（`store.py:3576-3581`，`OFFLINE_NOTE`）。所以「show 讀不到雲端」今天是靜默退回本機。
- **推論**：外部呼叫端回報的「寫回逾時 120 秒」（`import` 沒在 120 秒內返回）有一個成因是 `cli.py:703` 的前置同步沒有期限；`AGORA_UPLOAD=inline` 時前景上傳（`background.py:179-182`）是另一個。匯出本身（大 raw）慢是第三個可能，PR-B 管不到（見「不確定處」）。
- **確定**：agora 層沒有針對 429／RATE_LIMIT_EXCEEDED 的辨識或退避；`StoreError` 只帶 rclone stderr 尾 300 字與 `returncode`（`store.py:621-627`）。
- **推論**：同一個 OAuth client 下，所有機器與行程共用同一份服務端配額；前景同步與背景上傳器各自開 rclone，會彼此競逐。

## 已有的退出碼與標記（不得衝突）

| 碼 | 現有意義 | 標記行（stderr） |
|---|---|---|
| 1 | 輸入錯誤 | — |
| 2 | 標頭／Drive／agent／未預期錯誤（argparse 用法錯也是 2） | — |
| 3 | 已存本機、尚未上到 Drive（outbox） | — |
| 4 | session 正被另一個 continue 持有 | — |
| 5 | continue 的 agent 子行程死亡 | `agora-agent-failed rc=<n>` |
| 6 | `edit --expect-*` 不成立 | `agora-cas-conflict <id>` |
| 7 | 租約衝突 | `agora-lease-conflict <id>` |
| 8 | 租約／基底無法確認 | `agora-lease-unverified <id>` |
| 9 | `show --local-only` 本機沒有 | `agora-local-miss <id>` |
| 10 | `show --local-only` 本機讀取錯 | `agora-local-error <id>` |

另有 `agora-local-status <id> …`（PR-A）與 `agora-uploader-owner agora:<ULID>`（`cli.py:3664`）。風格：第一個 token 是 `agora-<種類>`，接 `<id>`（有單一 ID 時，正規化 `agora:<ULID>`）與 `key=value`；不含使用者原文；整行一行；人看的說明另起一行 `[agora] …`。

本文新增（11～14；實作時須再 grep 全專案確認未被佔用，已被佔用就先協調、同步改契約，不能靜默改號）：

| 碼 | 意義 | 標記行 | 由誰定義 |
|---|---|---|---|
| 11 | 遠端讀取或寫回前置檢查超過期限（含子行程已中止；(A) 類寫回命令的前置同步逾時不是 11，見 C-14） | `agora-deadline <op> [<id>] budget_seconds=<N> elapsed_seconds=<N>` | PR-B |
| 12 | 遠端被限流，退避中或預算內沒等到恢復 | `agora-rate-limited <op> [<id>] next=<RFC3339Z> retry_after_seconds=<N>`（以 `744-backoff-status.md` C-32 為準） | PR-C（格式與輸出見 `744-backoff-status.md` C-32；本 PR 只保留號碼，不輸出） |
| 13 | 遠端連不上（網路層） | `agora-remote-offline [<id>] rc=<n>` | PR-B |
| 14 | 遠端明確沒有這個 session | `agora-remote-miss <id>` | PR-B |

另有 exit 2 的細分標記 `agora-remote-error <id> reason=<unfinished\|md5-mismatch\|unreadable\|no-root>`（遠端有東西但不能用；不新增碼）。

正規式（測試以它們驗每行）：

- `^agora-deadline (show\|show-remote\|sync\|presync\|presync-strict\|search-strict\|lease\|upload) (agora:[0-9A-Z]{26} )?budget_seconds=\d+ elapsed_seconds=\d+$`
- `^agora-remote-offline (agora:[0-9A-Z]{26} )?rc=-?\d+$`
- `^agora-remote-miss agora:[0-9A-Z]{26}$`
- `^agora-remote-error agora:[0-9A-Z]{26} reason=(unfinished\|md5-mismatch\|unreadable\|no-root)$`
- `^agora-remote-status agora:[0-9A-Z]{26} remote_md5=[0-9a-f]{32} in_outbox=(yes\|no\|unknown)$`

## PR-B：單一期限、明確錯誤碼、定向取得單一 ID

### 模組切割

- **新增 `src/agora/deadline.py`**（葉模組，只依賴標準庫）：`Deadline`（單調時鐘期限）與環境變數解析。職責：算剩餘預算。**不做**：不認識 rclone、不認識 store、不決定逾時後怎麼辦。
- **`store.py`**：`DeadlineExceeded(StoreError)` 定義在這裡（`StoreError` 在這，放 `deadline.py` 會成環）；`Drive` 可選地持有一個 `Deadline`；`Drive._run` 改成可中止的子行程執行；新增 `classify(StoreError)`（timeout／offline／not-found／other）與 `Drive.fetch_one(ulid, deadline)`（定向取得）。`sync` 多一個 `deadline` 參數並遵守 C-6。
- **`cli.py`**：`show` 的建立期限、`--remote` 旗標、`search --strict`、C-14 (A) 類寫回命令（import／merge／continue／edit 非 CAS／fork）的前置同步套期限，以及 C-14 (B) 三處的 fail-closed 期限（含 `_write_target` 與 edit CAS 的 `except` 改為讓 `DeadlineExceeded` 通過）、新增退出碼與標記行輸出、`_main` 在 `recover_pending` 之前為讀取類命令建立期限（C-21）、`_main` 把 `DeadlineExceeded` 對映成 exit 11（不落入 catch-all 的 exit 2）。
- **`background.py`**：只多一個可選 `deadline` 參數從 `start`／`run` 傳到上傳用的 `Drive`（C-22）；不讀環境變數，背景行程不傳。
- **`lease.py`**：不新增職責；它用的 `Drive` 帶著命令的期限，逾時依 C-17 對映。
- **`fingerprint.py`**：capabilities（C-18）。
- **不做**：不碰上傳器的每次 rclone 呼叫上限（見「範圍外」）；不改 outbox 格式；不動 mirror 與 index 的 schema。

### 介面（簽名與型別，不含本體）

```python
# src/agora/deadline.py
class Deadline:
    def __init__(self, seconds: float, *, clock: Callable[[], float] = time.monotonic) -> None: ...
        # seconds 須為有限正數，否則 ValueError（命令層再轉成 InputError）
    def remaining(self) -> float: ...            # >= 0.0
    def expired(self) -> bool: ...
    def elapsed(self) -> float: ...
    def budget(self) -> float: ...

REMOTE_ENV = "AGORA_REMOTE_DEADLINE_SECONDS"            # 預設 60
WRITEBACK_SYNC_ENV = "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS"  # 預設 15
def from_env(name: str, default: float, *, clock=time.monotonic) -> Deadline: ...
    # 非數字、<=0、nan、inf、> 86400 → InputError（命令層 exit 1），訊息指名環境變數

# src/agora/store.py
class DeadlineExceeded(StoreError):
    op: str; budget: float; elapsed: float

class Drive:
    def __init__(self, paths, *, deadline: Deadline | None = None) -> None: ...
    def _run(self, *args, root=True, timeout=None) -> str: ...      # 簽名不變
    def fetch_one(self, ulid: str) -> "RemoteSession": ...          # C-8～C-10；唯讀
    def download(self, ulid, name, local) -> None: ...             # 簽名不變；行為改為先寫同目錄暫存檔、成功後原子 rename；本步不驗 md5（C-6(a)，md5 驗證列後續）

def classify(err: StoreError) -> Literal["deadline", "offline", "not-found", "other"]: ...

def sync(paths, drive=None, *, throttle=False, kick=True, strict=False,
         strict_missing=False, warn=warn, deadline: Deadline | None = None) -> Index: ...
# 列表失敗（非 strict）退回本機索引時，回傳的 Index 帶 `offline_error: StoreError | None`（其餘為 None），
# 供呼叫端分辨「同步正常完成」與「離線退回」（C-7）。

# src/agora/cli.py
def _sync_for(paths, ids, *, deadline: Deadline | None = None, kick: bool = True) -> store.Index: ...
```

`Drive._run` 的子行程執行改為 `Popen(..., start_new_session=True)` 加 `communicate(timeout=min(timeout, deadline.remaining()))`。逾時：只對**自己剛啟動、自己記下 pid** 的那個行程群組送 TERM，等 2 秒，仍活著送 KILL，再回收；不使用名稱比對、不對呼叫者自己的行程群組動手（rclone 在自己的新 session 裡，不是呼叫者的 job group，與 `docs/design.md` 對 agent 的「不用 killpg」不衝突，該限制是針對使用者 shell 的 group）。

### 依賴方向

`deadline`（葉）← `store` ← `lease`、`cli`、`fingerprint`（唯讀常數）。`store` 不依賴 `cli`；`lease` 照現狀依賴 `store`。無環，與 `docs/architecture/overview.md` 一致，不改總圖的模組地圖；總圖「#744」一節的說明段已隨本設計 PR 提交，PR-B 實作不再改總圖。

### SOLID 與該層級的檢查

- **S**：`Deadline` 只算預算；`classify` 只分類；命令層決定退出碼與標記。符合。
- **O**：`Drive._run` 簽名不變、`deadline` 可選；沒給期限的呼叫點（`pull`、`push`、tui、migrate、背景同步）行為完全不變。符合。
- **L**：`DeadlineExceeded` 是 `StoreError` 的子類，既有 `except StoreError` 會接到它——這正是風險點，C-5 要求在列表、批次退逐筆、逐筆迴圈三處明確先 `except DeadlineExceeded: raise`，否則逾時會被當成一般下載失敗繼續跑。**這一條是替代性的唯一不乾淨處**，列入審查重點。
- **I**：`fetch_one` 只暴露單一 ID 的唯讀取得，不暴露 `_run`。符合。
- **D**：`Deadline` 的時鐘可注入（測試不 sleep）；`Drive` 仍靠 `AGORA_RCLONE` 注入假 rclone。符合。
- **不符合項**：`cli.py` 已 3800+ 行，本 PR 再加一段。理由：拆檔是 P-7／P-11 同類的獨立議題，行為改動與純搬移分開；新邏輯盡量放 `deadline.py` 與 `store.py`，`cli.py` 只放對映與輸出。

### 被捨棄的方案

1. 在呼叫端用外部 `timeout 60 agora …` 包起來：只能殺 agora，不保證 rclone 孫行程被收，而且 agora 中途被殺會留下半寫的狀態；呼叫端也分不出逾時與別種失敗。捨棄。
2. 用 `signal.alarm` 全程定時：與既有的 SIGTERM／SIGHUP 處理（continue 收尾）互撞，且在批次與子行程內不可預測。捨棄。
3. 每個 rclone 呼叫給固定常數 timeout：不能保證整個命令的總時間（多個呼叫串起來），也無法表達「逾時後保持原樣」。捨棄。
4. 把普通 `show` 直接改成定向取得（不同步）：會改變既有行為（index 不再更新），且 PR-A 已承諾「未帶旗標的 show 完全維持原行為」。改用明示的 `--remote`。捨棄。
5. 逾時後自動退回本機：對 `--remote` 不做（呼叫端要確定性，退回本機會把「過期」偽裝成成功）；對普通 `show` 保留既有的退回行為（C-7）。

### 決定（PM 已裁定）與實作時要做的列表

- **U-1（決定）**：普通 `show` 與 `_sync_for` 的 show 路徑預設 60 秒期限（`AGORA_REMOTE_DEADLINE_SECONDS` 可調）。接受冷啟動首次同步在 show 內做不完；C-6 的逐筆持久化使重跑可續。
- **U-2（決定）**：`pull`／`push`／tui／migrate／背景同步不套期限（C-20）；若日後要套，需另一個環境變數與續跑語意，另單處理。
- **U-3（決定，「預設不套」部分已被 U-5 與 C-14 的分類取代）**：`store.sync` 的全部呼叫點（`grep -n "store.sync\|_sync_for" src/agora/cli.py`）逐點分類為 (A)／(B)／(C)／不套，分類見 C-14；實作時把這張表（點、分類、套哪個期限）寫進 PR 說明，審查時核對。`cli.py:1554`、`:2954`、`:3124` 三處因 U-5 套 60 秒 fail-closed。
- **U-4（決定）**：`classify` 的離線字樣清單（C-11）**未驗**；實作時以真 rclone 在斷網下取樣，取不到就保留 `other`，不猜。
- **U-5（決定）**：C-14 的 (B) 類（edit CAS 預檢、`_write_target` 的 check_drive、delete）套 60 秒讀取期限＋fail-closed：逾時不寫入、exit 11；理由是這三類的正確性依賴最近的遠端狀態，寧可明確失敗讓呼叫端重試，不盲寫也不無限等。`_write_target` 的期限只在 `continue` 自己的最後寫回生效，補存（`recover_pending`）不套，見 C-14。
- 其餘未決：無。

### 給實作的可驗收介面契約

| 編號 | 輸入 → 輸出／錯誤 | 轉紅測試點 |
|---|---|---|
| C-1 | `Deadline(s)`：`s` 為有限正數；`remaining()` 隨注入時鐘遞減且不小於 0；`expired()` 在 `remaining()==0` 時為真；`s` 為 0、負、nan、inf 時 `ValueError`。 | 注入假時鐘逐步前進，斷言邊界（恰好用完）；對舊碼（無此模組）轉紅。 |
| C-2 | 命令只在用到時讀環境變數：`AGORA_REMOTE_DEADLINE_SECONDS`（預設 60，用於非 local-only 的 `show`、`show --remote`、`search --strict`、`lease` 的遠端查看，以及 C-14 (B) 類 fail-closed 寫回前置同步）、`AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS`（預設 15，用於 C-14 (A) 類寫回命令的前置同步）。值非數字、≤0、nan、inf、>86400：exit 1、`[agora]` 輸入錯誤、stdout 空，且在任何 IO 與 rclone 呼叫之前。沒用到它的命令忽略這兩個變數（不因它們壞掉而失敗）；`recover_pending` 本身不讀環境變數：寫回類與其餘命令的補存不套期限（C-14、C-20），讀取類命令則由 `_main` 先建期限再傳入（C-21）；`continue` 自己的最後寫回才讀 `AGORA_REMOTE_DEADLINE_SECONDS`。 | 逐值測 exit 與 calls.log 為空；對 `pull`／`push` 設壞值仍正常。 |
| C-3 | 帶期限的 `Drive._run`：每次呼叫的 timeout＝`min(呼叫自己的上限, remaining())`；呼叫前 `remaining()==0` → 直接 `DeadlineExceeded`，**不啟動 rclone**。此檢查在 `_run` 最前面，先於 `root=True` 時的 `folder_id()`；`folder_id()` 內的 `_run(root=False)` 用同一個 `Drive` 物件，繼承同一個期限。 | 假時鐘在第 N 次呼叫前用完；斷言 calls.log 的筆數不再增加。 |
| C-4 | 逾時中止：自己啟動的 rclone 在新 session 中執行；逾時後對該行程群組送 TERM，2 秒後仍存活則 KILL，並回收；`_run` 在 `budget + 5 秒`內返回；不留下該行程或它的子行程。只動自己記下的 pid，不使用名稱比對。**鎖等待也在期限內**：`_staging_lock(wait=True)`（`store.py:568`，`download_many` 大批次用）在給了期限時改成 `LOCK_NB` 加輪詢（間隔 0.2 秒，每次先看 `remaining()`），預算用完 → `DeadlineExceeded`（`op` 為內部欄位 `lock`）；沒給期限時行為不變。`download_many` 以 `self` 上的期限呼叫 `_staging_lock(…, deadline=…)`。`_config_lock`（`store.py:552`）**也納入**：`folder_id()`（`store.py:648`）首次建立資料夾時，鎖內包著兩次遠端呼叫（`mkdir gdrive:<name>`、`lsjson gdrive:`，`store.py:661-662`），不是只有本機寫檔，所以另一個行程在首次建立時，本行程會在這把鎖上無限等待；做法同 staging 鎖（給了期限就 `LOCK_NB`＋0.2 秒輪詢，預算用完 → `DeadlineExceeded`，內部 `op` 為 `lock`；沒給期限行為不變），簽名 `_config_lock(paths, *, deadline=None)`，由 `folder_id()` 傳入 `self.deadline`。`show --remote` 本來就靠 `known_root()` 不走此路徑（C-8）。 | 假 rclone 睡 300 秒並啟一個孫行程；斷言命令在預算加寬限內結束、兩個 pid 都不存在；另測對 TERM 免疫的假 rclone 被 KILL；另開一個行程持 staging 鎖不放，帶 2 秒期限的大批次同步在約 2 秒後丟 `DeadlineExceeded`（對 `LOCK_EX` 阻塞版轉紅）；同樣另一行程持 config 鎖不放、`folders` 尚無該名稱，帶 2 秒期限的 `Drive.folder_id()` 在約 2 秒後丟 `DeadlineExceeded`，且 calls.log 沒有 `mkdir`。 |
| C-5 | `DeadlineExceeded` 是 `StoreError` 子類，帶 `op`／`budget`／`elapsed`；`classify` 回 `"deadline"`；它**不**被當成「directory not found」或離線。`store.sync` 內**必須**先 `except DeadlineExceeded: raise` 的三處（行號為 bbac50fc 之後 main 的現況）：(1) 列表失敗回退 `store.py:3576-3581`（今天印 `OFFLINE_NOTE` 並退回本機索引）；(2) 批次下載失敗回退 `store.py:3630-3645`；(3) 逐筆迴圈 `store.py:3649-3651`（`except (StoreError, …)` 後 `continue`）。因此**機制定案**：`sync(deadline=…)` 逾時就**向呼叫端丟 `DeadlineExceeded`**（不回傳旗標、不由 cli 看 `deadline.expired()` 猜）；呼叫端自己接住並決定退回本機（C-7）或繼續（C-14）。沒給 `deadline` 的 `sync` 行為不變（不會有 `DeadlineExceeded`）。**`_directed_look`（`store.py:1823-1835`）的 `except StoreError` 前先 `except DeadlineExceeded: raise`**（它是 `StoreError` 子類，現況會被接成 `_Look(None, …)`）；因此 `really_gone`（`store.py:1919`）也讓它穿出，不再把逾時讀成 False。僅 `sync` 內自己的定向查看呼叫處（`store.py:3806` 一帶）在呼叫處接住並當 `there=None`（失敗的 look，不是「不存在」）——這是 `sync` 回退專用的處理；其他呼叫者（`cli._lost_in_cloud`、`cache.py`、`lease.py`）不吞，見 C-14、C-21。未傳 `deadline` 的 `Drive` 不會丟它，所以這些呼叫者無期限時行為不變。 | 假 rclone 讓列表、批次下載、單檔下載各卡一次；每種斷言 `sync` 丟 `DeadlineExceeded`、沒有印「連不上 Drive」或「讀不到，先跳過」、沒有進入逐筆回退、calls.log 在期限後不增；`there` 為 None 而不是 False。 |
| C-6 | `sync(deadline=…)` 逾時後（現況，已讀碼確定：逐筆路徑在 `store.py:3679` 每筆就 `index.put`，**本 PR 不需補**；批次路徑不是，見下）：`last-sync` 不前進（下一次節流同步不會被抑制）；outbox 內容、cloud-deleted／missing 標記、unfinished 記錄不變；**不得**把未列出或未取得的 session 標成雲端已刪除；列表尚未完整返回時逾時，視為列表失敗，不移動任何標記（Q4 規則）。**mirror 與 index 的保證依寫入路徑分三種，不再宣稱整體「逐位元一致」**：(a) 逐筆路徑（`drive.download(ulid,"session.md",local)`，`store.py:3645`，`copyto` 直接寫 mirror 最終路徑）：每筆只有「已完整下載並 rename 進 mirror、且已 `index.put`」的才算留下；被中止的那一筆，其 mirror 檔可能是半寫（**推論，未驗**：rclone 是否先寫暫存檔再改名），**實作須改成先下載到同目錄暫存檔、下載成功後原子 rename 進 mirror**，使被中止的那一筆不改變 mirror 與 index。**本步不驗 md5**：`Drive.download` 簽名沒有 md5 參數，現況逐筆路徑（`store.py:3644-3650`）下載後也只讀 header、不比 md5；保證只來自 rename 的原子性（半檔只會是同目錄暫存檔）。下載後 md5 驗證（以 `session.md` 的列表 md5 比對暫存檔再 rename）**列為後續**，不在 PR-B；(b) 少於 `BULK_DOWNLOAD_MIN`（10）的批次（`store.py:781-784`，單次 `--files-from` `copy` 直接寫 mirror，並行、無順序）：逾時後**不保證**哪幾筆已落地，只保證不留半寫檔（同 (a)，改走 staging＋原子替換）；**現況此路徑直寫 mirror、沒有 md5 比對**（`store.py:793-796`；index 以列表 md5 寫入，`:3679`），故同 (a) **本步不驗 md5**，不宣稱已落地者 md5 正確；(c) 大批次（`store.py:804-811`）：逾時後對 staging 中 md5 正確者 `_publish` 仍**允許**（本機檔案操作、不碰網路），這是「已完整下載並驗過 md5」的例外（本路徑現況就驗），index 與 mirror 同步更新；staging 目錄保留（`--checksum` 續傳）。三種路徑共同的可驗斷言：逾時後 mirror 內沒有半寫的 `session.md`（只可能多出同目錄暫存檔），且不在三類「已完成」集合內的 session 其 mirror 與 index 列不變；只有 (c) 另可斷言已落地者 md5 等於遠端列表值，(a)(b) 不斷言 md5。 | (a) 假 rclone 在第 K 筆下載卡住（前置：session 數 < 批次門檻且走逐筆路徑）：前 K−1 筆在 mirror 與 index、第 K 筆之後兩處都沒有、`last-sync` 不變；(b) 逾時後掃 mirror 沒有半檔（不斷言 md5）、(c) 逾時後掃 mirror 沒有半檔且已落地者 md5 等於遠端值；兩者其餘 state／outbox／index 列以雜湊比對不變；被 KILL 的假 rclone 留下半檔時，斷言 mirror 路徑沒有該半檔。**(a) 另加半檔格**：假 rclone 在第 K 筆寫出一半內容後被 KILL（或逾時被中止）：mirror 內第 K 筆路徑不存在或內容仍為舊版、沒有任何半寫的 `session.md`，index 無第 K 筆新列；同目錄只允許留下暫存檔（下次 sync 會清掉）。對現況的 `copyto` 直寫最終路徑轉紅。 |
| C-7 | 普通 `show`（無新旗標）：在 `cmd_show` 建**一個** `Deadline`（C-2 的預設）。`_sync_for` 新增可選參數 `deadline: Deadline | None = None`，由 show 與 C-14 (A) 傳入（見下）；`_sync_for` 的呼叫點分三種：show 傳 60 秒；C-14 (A) 的寫回命令（merge／continue／edit 的 else 分支／fork）傳 15 秒寫回期限；其餘不傳、行為不變（C-20）；C-14 (B) 的三個 `store.sync` 呼叫點（不經 `_sync_for`）直接傳 60 秒讀取期限。傳入時同一個物件用於第一次節流同步與 ID 未知時的第二次完整同步，且 `_sync_for` 在 `deadline.expired()` 時**不發第二次同步**；此時若本機仍無此 ID，**不當成「列表成功但找不到」（exit 1）**，而是丟 `DeadlineExceeded`（由 `cmd_show` 對映為 **exit 11**＋`agora-deadline show <id> …`）；只有第二次同步實際完成且列表成功仍無此 ID 才是 exit 1。`_sync_for` 的簽名為 `_sync_for(paths, ids, *, deadline=None, kick=True)`，並把 `deadline` 與 `kick` **兩個都傳給內部兩次 `store.sync`**（`cli.py:305`、`:307`；今天兩處皆為預設 `kick=True`，上傳器在 `store.py:3567` 列表之前就起來）；show 路徑傳 `kick=False`（不啟動另一個行程的上傳器，使「本行程零 rclone」可驗；`kick` 在 show 路徑本來就不是讀取所需），其他呼叫點用預設。`sync` 逾時會丟 `DeadlineExceeded`（C-5），`cmd_show` 接住後：**本機索引有此 ID** → 用本機文件、stdout 文件、exit 0，stderr 印 `agora-deadline show <id> …`；**本機索引沒有此 ID** → **exit 11**（不是 1）、stdout 空、同一行標記行；不丟 `InputError(找不到)`。**離線退回同理**：非 strict 的 `sync` 在列表失敗時正常返回（`store.py:3576-3581`），所以「同步沒丟錯」不等於「同步完成」；`sync` 回傳的 Index 帶 `offline_error`（介面段），`cmd_show` 在 `_sync_for` 之後若本機無此 ID 且 `index.offline_error` 非 None：`classify`＝offline → **exit 13**、stdout 空、`agora-remote-offline <id> rc=<n>`（格式同 C-10）；非離線的其他列表失敗 → exit 2、`[agora]` 說明，**都不是 exit 1**。`cli.py:322` `_header_for` 的 exit 1 只在列表**成功**（`offline_error` 為 None）後仍找不到時發生；本機有此 ID 時離線仍 exit 0 用本機文件（舊行為，stderr 的 `OFFLINE_NOTE` 照舊）。逾時後讀本機索引用 `--no-sync` 同路徑（不再連網）。`show --raw` 的 raw 取得：`cli.py:3226` 現為 `store.ensure_raw_file(paths, store.Drive(paths), …)` 沒帶期限，**必須改為 `store.Drive(paths, deadline=d)`（同一個 `d`），且 `ensure_raw_file` 內所有 Drive 呼叫都走傳入的這個 Drive 物件**；逾時 → exit 11、stdout 空。**期限的建立點與 `recover_pending` 的關係見 C-21（期限在 `_main` 於 `recover_pending` 之前建立，show 的 60 秒涵蓋 recover 與同步兩段）；`cmd_show` 用 `args.deadline`，不自己另建。** | (1) 本機有 ID＋假 rclone 吃光預算：exit 0、標記行；(2) 本機無 ID＋吃光預算（冷啟動）：exit 11、stdout 空、**不是 exit 1**；(3) 同步正常完成但無此 ID：exit 1（既有）；(3b) 假 rclone 以離線字樣失敗（C-11）、本機無此 ID：exit 13、stdout 空、標記行 `agora-remote-offline`，**不是 exit 1**（對現況轉紅）；同情境本機有此 ID：exit 0；(4) 第一次同步用掉全部預算且本機無此 ID：第二次同步被跳過，exit 11 而非 1；並且第二次同步零 rclone 呼叫、calls.log 筆數不增、且沒有啟動上傳器（monkeypatch `kick_uploader` 為失敗 stub，並斷言兩次 `store.sync` 的 `kick` 引數都是 False）；(5) `--raw` 假 rclone 卡在 raw 下載：exit 11、stdout 空（對現況 `Drive(paths)` 會卡住而轉紅）；標記行以正規式驗；monkeypatch `_sync_for` 其餘呼叫點，斷言 `deadline is None`。 |
| C-8 | `show session <id> --remote`：只在 `show session`、恰一個 ID、嚴格 ULID（沿用 PR-A 的規則與 `store._ULID_NAME`）；與 `--local-only`、`--raw`、`--fingerprint`、`--json`、`--strict`、`--no-sync` 互斥，違規 exit 1，驗證在任何 IO 之前。本模式在 `_main` 的 `recover_pending` 之前早分派（同 PR-A 先例），自帶例外對映，不落入 catch-all。rclone 呼叫**恰為兩個**：`lsjson gdrive:sessions/<ULID> --hash --files-only`（即 `Drive.list_one`），然後 `copyto gdrive:sessions/<ULID>/session.md <私有暫存檔>`（即 `Drive.download` 的形狀）；兩者都帶 `--drive-root-folder-id <已設定的根 ID>`。**不得**出現 `-R`、`--fast-list`、對 `gdrive:sessions` 整層的列表、`copy` 批次、`--files-from`；不呼叫 `store.sync`、`kick_uploader`、`recover_pending`；根 ID 取 `Drive.known_root()`，沒有就 exit 2、`agora-remote-error <id> reason=no-root`，**不建立資料夾、不探索根**。 | 假 rclone 記錄每個呼叫；斷言恰兩筆、形狀如上、無旗標違規；用會失敗的 stub 守門 sync／kick／recover／`folder_id`；互斥組合逐一測。 |
| C-9 | **md5 責任歸屬：`Drive.download` 不驗 md5（C-6(a)）；`--remote` 的 md5 驗證由命令層（`cmd_show` 的 remote 分支）對暫存檔做，與 `Drive.download` 的後續 md5 工作無關。** `--remote` 成功：下載後驗 md5 等於列表中 `session.md` 的 md5、header 的 id 等於請求的 ID、header 為支援的格式，且 raw 完整性沿用 `store.sync` 判定 unfinished 的同一函式（實作時指名，不另寫第二套）。通過 → stdout 為 `dump_document(header, body)`（與 `show` 同形狀）、exit 0，並在 stderr 印 `agora-remote-status <id> remote_md5=<hex> in_outbox=<yes\|no\|unknown>`；`in_outbox` 沿用 PR-A 的 C-7 掃描函式（抽成共用 helper，不得呼叫會修復的函式）。任何一項不通過 → exit 2、`agora-remote-error <id> reason=<unfinished\|md5-mismatch\|unreadable>`、stdout 空。**唯讀**：不寫 mirror、index、outbox、通知；暫存檔結束即刪。本機有尚未上傳的版本時照樣輸出遠端版本（由 `in_outbox=yes` 讓呼叫端知道本機另有較新的待送版），不覆寫、不推論雲端已刪。 | 遠端假資料各種壞法（md5 不符、id 不符、raw 缺、非 UTF-8）；前後雜湊 mirror／index／outbox 不變；outbox 有該 ID 時 `in_outbox=yes`。 |
| C-10 | `--remote` 的失敗分類：期限用完 → exit 11、`agora-deadline show-remote <id> …`；`classify`＝offline → exit 13、`agora-remote-offline <id> rc=<n>`；`list_one` 的 rc=3 或 "directory not found"（沿用 `_directed_look` 的判法，`store.py:1819-1836`）→ exit 14、`agora-remote-miss <id>`；資料夾在但 `list_one` 的 listing 沒有 `session.md` → exit 2、`reason=unfinished`（以 listing 有無判定，**不**依 `copyto` 的 rc 判定）；其他 → exit 2。所有失敗 stdout 空；列表「不是 JSON／讀不懂」仍是 exit 2（沿用 #607 的不當成「不存在」）。 | fake_rclone 的 `FAKE_RCLONE_FAIL`／`FAKE_RCLONE_FAIL_RC`／`FAKE_RCLONE_FAIL_MESSAGE` 注入各種 rc 與訊息；假延遲注入 11。 |
| C-11 | `classify(err)`：`DeadlineExceeded` → `deadline`；`returncode` 為 3 或訊息含 "directory not found" → `not-found`；rc≠0 且 stderr 尾含下列任一字樣（不分大小寫）→ `offline`：`no such host`、`network is unreachable`、`connection refused`、`dial tcp`、`i/o timeout`、`TLS handshake timeout`；其餘 → `other`。字樣清單集中在一處常數。限流字樣（`rateLimitExceeded`、`userRateLimitExceeded`、`RATE_LIMIT_EXCEEDED`、`429`）**本 PR 一律歸 `other`**，由 PR-C 接手；這使 exit 2 的既有行為對限流不變。 | 表驅動：每個字樣一列；限流字樣斷言為 `other`。 |
| C-12 | 標記行格式：上節五個正規式；**標記行的 `<op>` 一律由命令層依自己的命令決定（`show`／`show-remote`／`presync`／`presync-strict`／`search-strict`／`lease`／`upload`，見正規式），不取自 `DeadlineExceeded.op`；後者只是內部診斷欄位（可為 `lock`、rclone 子命令名等），永不直接印成標記行**；每條錯誤路徑恰印一行標記行，且為 stderr 上第一個以 `agora-` 開頭的機器行（例外：`continue` 的 agent 已失敗時，既有的 `agora-agent-failed rc=<n>` 先印，其後才是本標記行）；不含使用者原文與 rclone 原文（rclone 原文只放在其後的 `[agora]` 說明行，且沿用既有的尾 300 字截斷）。 | 逐路徑以正規式全行比對；斷言標記行不含 rclone stderr 內容。 |
| C-13 | 退出碼常數 `EXIT_DEADLINE=11`、`EXIT_REMOTE_OFFLINE=13`、`EXIT_REMOTE_MISS=14`（12 保留給 PR-C，常數可先定義但本 PR 不輸出）；全部 `EXIT_*` 值互不相同；`_main` 把 `DeadlineExceeded` 對映為 11，不落入 catch-all 的 2。 | 以 `cli.EXIT_*` 反射斷言唯一；注入 `DeadlineExceeded` 於各命令得 11。 |
| C-14 | **寫回命令的前置同步（全部，逐一讀碼確認：`grep -n "store.sync\|_sync_for" src/agora/cli.py`）**。分類：**(A) 寫回、有前置同步、套 15 秒（`AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS`，預設 15）**：`cmd_import`（`cli.py:703`，`store.sync(throttle=True)`）、`cmd_merge`（`:951`，`_sync_for`）、`cmd_continue`（`:2609`，`_sync_for`）、`cmd_edit` 的 else 分支（`:3128`，`_sync_for`；含非 CAS，以及 CAS 但 ID 在 `waiting_ulids` 的情形）、`cmd_fork`（`:3384`，`_sync_for`）。實作以一個共用 helper 包 `_sync_for`／`store.sync`：建一個 15 秒 `Deadline`，逾時（`DeadlineExceeded`，C-5）時**不當成命令失敗**——印 `agora-deadline presync budget_seconds=<N> elapsed_seconds=<N>` 與一行 `[agora]` 說明，索引維持逾時前（C-6），以本機索引繼續，照常匯出／寫入、存入 outbox、起上傳器；退出碼仍只依既有規則 0／3／7／8（輸入錯誤 1、其他 2），**不會因這個期限而是 11**。例外（同 C-7 期限用完的處理）：`merge`／`continue`／`fork`／`edit` 需要來源或目標 ID 存在，放棄前置同步後本機索引仍無該 ID → **exit 11**、`agora-deadline presync …`，不是「找不到」的 exit 1。**(B) 寫回且正確性依賴最近的遠端狀態：套 60 秒讀取期限（`AGORA_REMOTE_DEADLINE_SECONDS`）＋fail-closed（U-5 決定）**：`cmd_edit` 的 CAS 預檢（`:3124`，條件是 `cas and ulid not in store.waiting_ulids(paths)`；`strict=True, strict_missing=True`）、`_write_target` 的 `check_drive` 同步（`:1554`，`strict=True`）、`cmd_delete`（`:2954`，`kick=False`）。期限用完（`DeadlineExceeded`）時**不寫入**、不入 outbox、不起上傳器，回 **exit 11**＋`agora-deadline presync-strict <id> …`（delete 多個 ID 時整批不動、`<id>` 取第一個）。這三處**不**走 (A) 的「放棄後照常寫」。**必須改的 `except` 點（現況會吞掉或改寫逾時）**：(i) `_write_target` 的 `except store.StoreError:`（`cli.py:1549-1557`，現況 `marked_gone` 為真時回 `is_new=True` 照寫 rescue、否則回 unknown）→ 在它前面先 `except store.DeadlineExceeded: raise`，**逾時不論 `marked_gone` 為何都不寫**，讓例外穿出；(ii) `cmd_edit` CAS 預檢的 `except store.StoreError as e: raise store.StoreError(…)`（`cli.py:3125-3126`，現況改寫成一般 `StoreError` → exit 2）→ 在它前面先 `except store.DeadlineExceeded: raise`（保留原例外與「沒有寫入」語意，exit 11 而非 2）；(iii) `cmd_delete` 的 `store.sync` 周圍不得有吞掉 `StoreError` 的 try（現況無，實作時守住）；(iv) **`_lost_in_cloud`（`cli.py:326-359`）的逾時必須穿出**：它收 `deadline` 後，`really_gone`／`_directed_look` 的逾時（見 C-5）與第二段 `drive.list_sessions()` 周圍的 `except store.StoreError: return False`（`cli.py:355-357`）都要先 `except store.DeadlineExceeded: raise`，**不得回 False**（False＝「不是刪除」，會讓 `_write_target` 照寫目標、讓 recover 把該筆完成）。穿出後各自處理：`_write_target` 在 `check_drive=True` 的 `:1541` 呼叫它，例外沿 (i) 穿出（B 類 → exit 11、不寫入、不入 outbox）；`recover_pending` 接住後該筆**保留 pending**、印 `[agora] 補存延後：<id>（期限用完，下次再試）`，與其後的記錄同 C-21 ④；(v) `_write_target` 內 `_resolve` 的 `except store.StoreError`（`cli.py:1549`）已由 (i) 的前置 `except DeadlineExceeded: raise` 涵蓋，實作時正文點名：`DeadlineExceeded` 不得落入 `marked_gone` 分支（不回 `is_new=True` rescue）也不得落入「unknown 回 `{}`, False」（會被上層當成可繼續）。**`_write_target` 的呼叫鏈分類（讀碼：`grep -n "_write_target\|_final_write\|recover_pending" src/agora/cli.py`）**：`_write_target` 有三個呼叫處：`_write_one`（`:1668`、`:1710` 的重新解析）與 `_latest_under_lock`（`:1611`，`check_drive=False`）；`check_drive=False`（定期寫回與 `:1611`）不連 Drive、不套期限。`check_drive=True` 只經 `_final_write`（`:2280`），它有兩個呼叫者：(1) `cmd_continue` 自己的最後寫回（`:2812`）→ **套 60 秒期限**：`_Run` 帶一個 `deadline`，`_write_target` 逾時依 (i) 穿出，`:2812` 周圍的 `except Exception` 會還原 pending 檔名並重新丟出，`_main` 對映為 **exit 11**，pending 記錄保留、下次補存再試；(2) `recover_pending`（`:2362`，`_main` 在一般分派路徑對**每個**命令先呼叫，`:3780`）→ **依命令類別**（C-21）：寫回類與其餘命令（`pull`／`push`／tui／migrate 等）**不套期限**（`_Run.deadline` 為 None，行為與本 PR 之前相同；其 `except Exception` 本來就保留記錄並印「補存失敗，下次再試」），所以這些命令即使有 pending 記錄也不讀兩個環境變數（C-20 成立）；**讀取類命令（`show` 非 local-only、`search --strict`、`lease` 遠端查看）把命令自己的 60 秒 `Deadline` 傳給 `recover_pending`**，使其補存同步與命令後續的同步共用同一份預算（C-21）。`continue` 的 (A) 15 秒前置同步（`:2609`）與最後寫回是**兩個獨立階段**：前置同步逾時照常往下；最後寫回逾時 exit 11 並保留 pending。`_lost_in_cloud` 的定向查看自帶 10 秒（`store.py:1813-1835`），不改。 **(C) 讀取（非寫回）**：`cmd_show`（`:3213`）與 `search --strict`（`:500`）、`lease` 的遠端查看，套 60 秒（C-2、C-7）逾時為 exit 11 或退回本機；`cli.py:479`／`:3250` 只是 `sync_age` 讀本機狀態、不連網。 | 每個 (A) 命令一格：假 rclone 讓 `lsjson -R` 睡過預算：斷言命令在「預算＋本機處理時間」內返回、outbox 有該筆或上傳器已啟動、exit 為 0 或 3、有標記行；同一情境對舊碼轉紅（舊碼卡到假延遲結束）；merge／continue／fork／edit 另加「本機無來源 ID＋放棄」→ exit 11 一格；(B) 三處各一格：假 rclone 讓列表睡過 60 秒預算（測試用小預算）：exit 11、標記行、outbox 與 Drive 側沒有任何新寫入（雜湊比對）、edit CAS 沒有退成盲寫（斷言未呼叫寫入函式）且 exit 為 11 而非 2（對 `:3125` 的改寫轉紅）、`_write_target` 另加「逾時＋`marked_gone` 為真」一格（不得回 `is_new=True`、無 rescue 寫入，exit 11，pending 保留）、`delete` 的 outbox 項目未被移除；`continue` 最後寫回一格：exit 11、pending 檔在；同一情境對舊碼轉紅（舊碼卡到假延遲結束）。 |
| C-15 | **寫回成功／逾時／可重試的判讀（呼叫端契約）**：exit 0＝已存本機 outbox 且上傳器已啟動（上傳非同步，**尚未確認在 Drive**）；exit 3＝已存本機、尚未上到 Drive（上傳器沒起來、inline 失敗、或期限用完），**可重試，下一個 agora 指令會自動再送**；exit 7／8＝租約拒絕，entry 留在 outbox，不要盲目重試（依 `agora-lease-*` 標記行）；exit 1／2＝沒有存成。Drive 上的確認只在 `<state>/publish-results.jsonl`（#729），或 PR-D 的狀態介面。呼叫端自己在期限內等不到 agora 返回而中止它時：先以 `show --local-only`（PR-A，不連網）看 `in_outbox` 與是否已有本機文件判斷是否已入 outbox；不得把「等不到」當成「已寫回」。本契約寫入使用說明與 capabilities（C-18）。 | 對 0／3／7／8／1／2 各構造一個情境，斷言 outbox 內容與退出碼的對應；斷言 exit 0 時不宣稱 Drive 已確認（無任何「已上傳」字樣）。 |
| C-16 | `AGORA_UPLOAD=inline` 的前景上傳在寫回命令中也用同一個寫回期限（**定案**：前置同步與前景上傳**各自**一份 `AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS`，兩個 `Deadline` 物件互相獨立、前置用掉的不扣，總上限為其兩倍；測試釘住此上限）；逾時後尚未送出的 entry 留在 outbox（raw 先、header 後、md5 確認的順序不變，沒走完的 entry 不算成功），命令 exit 3，印 `agora-deadline upload …`。模組與介面見 C-22。 | 假 rclone 讓 `copyto` 卡住；斷言 exit 3、outbox 仍有 entry、沒有半個 header 被當成已送出。 |
| C-17 | `lease` 與 `search --strict`：`lease inspect`（`lease_cli.py`）的遠端查看用 `AGORA_REMOTE_DEADLINE_SECONDS` 的期限，逾時 → exit 11（讀取命令）；**寫入路徑的租約閘門**（`lease._look`，`lease.py:179`）遇到期限用完 → 與現有「失敗的 look」同語意，丟 `LeaseError("unverified")`，entry 留在 outbox、exit 8；**永不回答 free**。`search --strict`（`cli.py:499-501`）：列表用同一個期限，逾時 → exit 11（取代今天的 exit 2）、stdout 空（輸出須在全部列處理完才寫：**定案：實作一律先緩衝全部列、期限內全部成功才一次輸出**，不依現況是否逐列）；每列租約的查看也吃剩餘預算，用完 → 同樣 exit 11，不輸出部分 JSON。`search --no-sync` 與預設 search 不變（預設 search 的節流同步依 C-20 不套期限）。 | 假 rclone 在列表、在租約下載各卡一次；斷言 exit 11／8、stdout 空、租約檔與 outbox 不動；`LeaseError` 路徑絕不得出現 `free`。 |
| C-18 | `capabilities --json`：遞增 `capabilities.version`（**只比較大於舊值，不寫死數字**）；新增 `capabilities.remote_deadline_env`（字串，值為 C-2 的環境變數名）、`capabilities.writeback_sync_deadline_env`；`cli.show_remote_flag: true`、`cli.deadline_exit_code: 11`、`cli.remote_offline_exit_code: 13`、`cli.remote_miss_exit_code: 14`。不改 schema 版本。 | 逐欄斷言；對版本做「新值＞舊值」比較，不做整份快照。 |
| C-19 | `--remote` 在 `agora --help`／`show --help` 與 README 的命令說明中有一行；PR-A 的 C-1 互斥清單與 help 一併更新。 | help 輸出含 `--remote`；互斥清單含兩個旗標。 |
| C-20 | **回歸保護**：未列在 C-2 用途中的命令（`pull`、`push`、tui、migrate、背景 `sync_child`、`recover_pending` 的補存（含其 `_final_write`→`_write_target`、`_lost_in_cloud`、`_wait_target_settled`，見 C-14；**例外：讀取類命令（`show` 非 local-only／非 `--remote`／非 `--no-sync`、`search --strict`）把自己的 60 秒期限傳入，見 C-21；寫入類命令的 recover 段不套期限**）、`_sync_for` 中非 C-14 (A)、非 show 的呼叫點，及預設 `search`）不讀這兩個環境變數、不建期限、行為與本 PR 之前相同。 | 設 `AGORA_REMOTE_DEADLINE_SECONDS=1`＋假延遲 5 秒：`pull` 仍完成（另一格：先放一筆 pending 記錄使 `recover_pending` 走 `_write_target`，`pull` 仍完成、`_Run.deadline` 為 None）；呼叫點以 monkeypatch 記錄 `deadline` 引數為 None。 |
| C-21 | **`_main` 的分派順序與 `recover_pending`（讀碼：`cli.py:3770-3792`）**：一般命令在 `ACTIONS[args.action]` 之前先呼叫 `recover_pending`（`:3780`），其補存路徑 `_final_write → _write_one(check_drive=True) → _write_target → store.sync(strict=True)`（`:1554`）原本無期限。契約：(a) **讀取類命令**（`show` 非 `--local-only`／`--remote`／`--no-sync`、`search --strict`）：`_main` 在 `recover_pending` **之前**用 C-2 建立**一個** `Deadline`（`AGORA_REMOTE_DEADLINE_SECONDS`；環境變數驗證仍在任何 IO 與 rclone 之前，C-2），存 `args.deadline`；`recover_pending(…, deadline=args.deadline)`（新增可選參數，預設 None）把它放進每個 `_Run.deadline`，使 `_write_target` 的同步套這份期限；補存逾時時走既有的 `except Exception`（保留 pending、印「補存失敗，下次再試」，`:2363-2368`），**不中止命令**，也不因此 exit 11（`DeadlineExceeded` 是 `StoreError` 子類，該 except 接得住；C-5 的「不被吞」只針對 `push_outbox` 等逐筆吞例外處）。**`recover_pending` 內所有 Drive 呼叫與等待都被同一個 Deadline 涵蓋**，逐點：①`_write_target` 的 `store.sync(strict=True)`（`:1554`，經 `_Run.deadline`）；②`_lost_in_cloud(paths, id, deadline=None)`（`:326`；`_write_target` 在 `check_drive=True` 時於 `:1541` 先呼叫它，原本內部 `store.Drive(paths)` 無期限）改成 `store.Drive(paths, deadline=deadline)`，`_write_target` 傳 `run.deadline`；`:388` 的另一個呼叫處傳該命令自己的期限或維持 None（寫回類，見 (c)）；**`_lost_in_cloud` 內 `DeadlineExceeded` 一律穿出（C-14 (iv)），不回 False**：recover 正處理的那筆因此**保留 pending 並印「補存延後」**，不被完成；③`_wait_target_settled`（`:2249`，`_final_write` 先呼叫，15 秒輪詢）的等待上限改為 `min(15, deadline.remaining())`（`run.deadline` 為 None 時維持 15）；④`recover_pending` 的迴圈在每筆記錄處理**之前**檢查 `deadline is not None and deadline.expired()`：已用完就**不再呼叫 `_final_write`**，該筆與其後的 pending 都原樣保留（不改名、不隔離）、印一行 `[agora] 補存延後：<id>（期限用完，下次再試）`，exit 照命令本身結果。K 筆 pending 的 recover 段因此總耗時受同一個 Deadline 限制（單一 Drive 呼叫由 C-3 截到剩餘預算，進入下一筆前由 ④ 擋住）。補存之後命令自己的同步用**同一個物件的剩餘預算**，用完即依 C-7 回 exit 11（本機無此 ID）或退回本機文件（有此 ID）。因此 `show` 非 local-only 在有 pending 記錄時，整個命令（recover＋sync）仍在 60 秒＋C-4 寬限內返回。(b) **`--no-sync`**：`recover_pending` 本來就是 `notice_only`（`:2349`），不同步，不建期限也不讀環境變數（讀取類命令加 `--no-sync` 不因變數壞掉而失敗，維持 C-2「用到才讀」）。(c) **寫入類（寫回）命令與其餘命令**：`import`、`edit`、`delete`、`continue`、`fork`、`pull`、`push` 等（C-14 (A)(B) 與 C-20 所列）的 `recover_pending` **維持現行語意**（`deadline=None`、不讀環境變數、不套讀取期限，`_lost_in_cloud`／`_wait_target_settled` 照舊無期限／15 秒）；僅 (a) 列的讀取類走期限那條；(A) 類命令自己的 15 秒期限只用於命令自己的前置同步，不傳給 `recover_pending`。(d) `show --local-only`、`show --remote`、`status` 類早分派命令在 `recover_pending` 之前返回，不受影響。 | (1a) 一筆未鎖 pending，目標**未入索引**（或 `cloud_has` 為假）使 recover 進入 `store.sync`，假 rclone 在 `lsjson -R` 睡過預算（測試用小預算，如 2 秒）：`show session <id>`（非 local-only）在預算＋寬限內返回，本機有 ID → exit 0＋標記行、本機無 ID → exit 11；pending 檔仍在；對舊碼（`recover_pending` 無期限）轉紅；(1b) **兩筆** pending，目標都仍在索引（recover 不進 `store.sync`，走 `_lost_in_cloud`），假 rclone 在 `lsjson gdrive:sessions/<id>` 睡過預算：斷言 `show` 在預算＋寬限內回 11（本機無此 ID）、兩筆 pending 都仍在、第二筆沒有被呼叫 `_final_write`（monkeypatch 記錄）且印「補存延後」；對現況（`_lost_in_cloud` 無期限，兩筆各睡滿）轉紅；(1b′) **`_lost_in_cloud` 逾時不寫入**：`check_drive=True` 的 `_write_target`（B 類，如 `continue` 最後寫回）假 rclone 在 `lsjson gdrive:sessions/<id>` 睡過 60 秒預算（測試用小預算）：exit 11、目標沒有任何寫入（Drive 側雜湊不變、outbox 無新項）、pending 保留；同一情境 recover 那筆（讀取類命令，預算內第一筆就逾時）：該筆保留、印「補存延後」、沒有呼叫寫入函式；`really_gone` 單測：`Drive` 的 look 丟 `DeadlineExceeded` → 穿出而非回 False；`list_sessions` 逾時（第二段）同；對現況（回 False→照寫）轉紅；改壞驗證加一條：`_lost_in_cloud` 拿掉任一 `except DeadlineExceeded: raise` → 1b′ 紅；(1c) `_wait_target_settled`：目標在 outbox 且上傳器起不來／不結束，`run.deadline` 剩 0.5 秒：等待在剩餘預算內返回（假時鐘斷言上限＝`min(15, remaining)`），`run.deadline=None` 時仍是 15；(1d) **改壞驗證**：C-21 的程式點各改一次必須有測試轉紅——`_lost_in_cloud` 拿掉 `deadline=`（1b 紅）、`_wait_target_settled` 改回固定 15（1c 紅）、`recover_pending` 拿掉 `deadline.expired()` 檢查（1b 的「第二筆不呼叫 `_final_write`」紅）、`_write_target` 不傳 `run.deadline` 給 `store.sync`（1a 紅）；(1e) 寫入類命令（`import`／`edit`／`continue` 等）的 recover 段：`recover_pending` 收到 `deadline is None`（monkeypatch 記錄），`_lost_in_cloud`／`_wait_target_settled` 行為與現況相同；(2) 同 (1a) 對 `search --strict`；(3) 同情境 `show --no-sync`：不讀環境變數（設壞值仍 exit 0）、calls.log 空；(4) 同情境 `pull`／一個 (A) 類命令：`recover_pending` 的 `_Run.deadline is None`（monkeypatch 記錄）、`pull` 仍完成（C-20）；(5) `recover_pending` 補存成功（假 rclone 正常）時 `show` 照常顯示，預算由兩段共用（假時鐘斷言第二段拿到的是剩餘預算）。 |
| C-22 | **inline 上傳期限的模組與介面（C-16 的實作面）**：`src/agora/background.py` 納入模組切割（職責：把呼叫端給的期限傳到上傳所用的 `Drive`；**不做**：不讀環境變數、不決定期限長度、背景行程不傳期限）。介面：`run(paths=None, *, notices=False, deadline: Deadline | None = None) -> int`、`start(paths=None, *, deadline: Deadline | None = None) -> str`，並新增狀態常數 `DEADLINE`（與 `STARTED`／`FINISHED`／`FAILED`／`OWNER_MISMATCH` 並列）。`deadline` 只在 `AGORA_UPLOAD=inline` 的分支有意義：`start` 把它交給 `run`，`run` 內 `store.Drive(paths, deadline=deadline)` 取代現在的 `store.Drive(paths)`（`background.py:143`）；`store.push_outbox`／`process_trash_queue` 內逐筆吞 `StoreError` 的地方須先 `except DeadlineExceeded: raise`（只有 drive 帶期限時才會有此例外，無期限行為不變；實作時讀碼確認各 except 位置）；`store.delete_session` 在 `purge` 失敗後呼叫 `list_sessions` 若逾時，會被該函式包成一般 `StoreError`（「purge 失敗…列表也失敗…」，`store.py:3788-3792`）而非穿出 `DeadlineExceeded`——行為可接受：項目留在垃圾桶佇列，之後再試，不當成成功；`run` 的 `finally` 照舊放掉上傳鎖；`start` 接住穿出的 `DeadlineExceeded` 並回 `DEADLINE`（entry 仍在 outbox，raw 先、header 後、md5 確認順序不變）。非 inline（偵測起子行程）的 `start` 忽略 `deadline`，子行程入口 `python -m agora.background` 一律以 `deadline=None` 呼叫 `run`（C-20：背景不讀環境變數）。`cli._uploaded(paths, ulid, *, deadline=None)`：把 `deadline` 轉給 `background.start`；回 `DEADLINE` 時印標記行 `agora-deadline upload [<id>] budget_seconds=<N> elapsed_seconds=<N>` 與 `[agora]` 說明，回傳 False（呼叫端既有路徑即 exit 3）。只有 C-14 (A)／(B) 寫回命令在 `AGORA_UPLOAD=inline` 時才傳 `deadline`＝新建的獨立 15 秒 `Deadline`（C-16）；`_uploaded` 的四個呼叫處（`cli.py:233`、`:1734`、`:2844`、`:3191`）由各自命令傳入。 | 假 rclone 讓 `copyto` 睡過預算（`AGORA_UPLOAD=inline`，小預算）：`start` 回 `DEADLINE`、`_uploaded` False、exit 3、標記行符合正規式、outbox entry 仍在、上傳鎖已釋放；背景（非 inline）路徑：monkeypatch `run` 記錄 `deadline is None`。 |

### 測試策略

- 層級：`Deadline` 與 `classify` 純單元；`Drive._run` 與 `sync` 用 `fake_rclone`（`AGORA_RCLONE` 指向包裝腳本）；命令層用 CLI 入口跑子行程，檢查退出碼、stdout、stderr 標記行與前後狀態雜湊。
- 替身：`fake_rclone.py` 新增（測試用，不碰產品碼）：`FAKE_RCLONE_DELAY_MATCH=<子字串>`＋`FAKE_RCLONE_DELAY_SECONDS`（只對符合的呼叫睡眠，目前 `FAKE_RCLONE_DELAY` 的語意以 `tests/fakes/fake_rclone.py:124-141` 為準，實作時擴充而不破壞既有用法）、`FAKE_RCLONE_SPAWN_CHILD=1`（啟一個孫行程並記 pid，驗 C-4）、`FAKE_RCLONE_IGNORE_TERM=1`。時鐘用 `Deadline(clock=…)` 注入，避免測試真睡。
- 轉紅證據：實作前，每條契約至少一個測試對 main 轉紅（特別是 C-14 的 import 在假延遲下卡住、C-5 的批次回退吞掉逾時、C-8 的呼叫形狀）。
- 驗收門檻由 PM 定；真遠端的延遲、離線字樣、配額行為標「未驗」。

## PR-C：限流退避（介面與契約摘要；**已由 `744-backoff-status.md` 取代**：檔名 `rate-state.json`、標記行格式、scope、閘門與上傳器規則以該文 C-23～C-41 為準，本節保留為歷史）

依賴 PR-B 的 `Deadline` 與 `classify`。

### 範圍與模組

新增 `src/agora/backoff.py`（`store` 之下的葉模組，只依賴標準庫與 `deadline`）：限流狀態的讀寫、退避時間計算、單一飛行（single-flight）鎖。`store.Drive._run` 在呼叫前問它「現在能不能打」，呼叫後把限流結果回報給它。`classify` 增加 `rate-limited` 一類（把 C-11 中歸 `other` 的限流字樣移過去；這是 PR-C 對 exit 2 既有行為的唯一改動，並以 capabilities 宣告）。

### 介面（摘要）

```python
# src/agora/backoff.py
def scope_key(paths) -> str: ...        # 同一份服務端配額的識別，見「跨行程與跨容器」
class BackoffState:                      # <state>/remote-backoff.json，原子寫、flock 內讀改寫
    scope: str; next_retry_at: float     # 牆鐘（epoch 秒），因為要跨行程與重開機
    consecutive: int; last_kind: str; updated_at: float
def may_call(paths, *, deadline, kind: Literal["read", "write"]) -> Wait | None: ...
def record(paths, err: StoreError | None, *, hint_seconds: float | None) -> None: ...
```

### 契約摘要

| 編號 | 摘要 |
|---|---|
| R-1 | 辨識：rclone 失敗的 stderr 含 `rateLimitExceeded`、`userRateLimitExceeded`、`RATE_LIMIT_EXCEEDED`、HTTP 429 或 403 的限流字樣 → `classify` 回 `rate-limited`；rclone 自己回報的重試等待秒數若能解析就當服務端提示（`hint_seconds`），解析不到就是 `unknown`（**未驗**：rclone 輸出格式要以真樣本確認）。 |
| R-2 | 退避：等待＝`max(hint, base × 2^n)`，上限 `AGORA_BACKOFF_MAX_SECONDS`（預設 300），再加 0～50% 的抖動（亂數源可注入以便測試）；Agora 呼叫 rclone 時把 rclone 內部重試壓低（`--retries 1`、`--low-level-retries 3`，**未驗**其與限流的互動），使 Agora 的預算成為唯一的時間控制。 |
| R-3 | 總預算：前景命令的總預算就是 PR-B 的 `Deadline`，用完 → exit 12、`agora-rate-limited <scope> retry_after_seconds=<N\|unknown>`，stdout 空，狀態不動（C-6 語意）；上傳器每輪另有 `AGORA_BACKOFF_TOTAL_SECONDS`（預設 900），用完即停，等待下一次啟動（沿用「同一批沒進展就停」的既有規則，`background.py:140-151`）。 |
| R-4 | 持久記錄：`<state>/remote-backoff.json` 記 `next_retry_at`、連續次數、最後種類；損壞或讀不到 → 視為無記錄（不阻擋），並不修復。時鐘倒退或 `next_retry_at` 超過「現在＋上限」時以上限截斷，避免被壞值永久擋住。 |
| R-5 | 禁止重試風暴：`next_retry_at` 在未來時，讀取命令**不啟動 rclone**，立即 exit 12；`kick_uploader`／`background.start` 不啟動新上傳器（回一個新狀態，寫回命令照 C-15 為 exit 3，標記行同 R-3）；已在跑的上傳器在呼叫之間睡到 `next_retry_at` 或預算用完。重複下同一個命令只會一次讀檔，不產生遠端請求。 |
| R-6 | 讀取優先：上傳器在兩次 rclone 呼叫之間檢查「有讀取意圖」旗標檔（讀取命令在遠端呼叫前後建立／移除；上傳器見到就讓出至多 5 秒，之後仍照常執行，避免飢餓）；上傳並發固定為 1（`AGORA_UPLOAD_CONCURRENCY` 預設 1）。**不**在持鎖期間做無期限的網路操作（沿用 `hold_upload_lock` 非阻塞的規則）。 |
| R-7 | 租約與寫入安全語意不變：退避中的寫入不繞過租約閘門；等待期間租約過期則照現有 `lost`／`stale-base` 處理；raw 先、header 後、md5 確認的順序不變。 |
| R-8 | **多行程／多容器共用同一 client 的配額（不放大請求）**：`scope_key` 由 rclone 設定中的 client 識別（沒有自訂 client 時為固定的共用值；只存雜湊，不存也不印 client 秘密）與根資料夾 ID 組成。(a) **同機**：狀態檔加 flock，同一 scope 的所有行程共用 `next_retry_at`，且同一時間最多一個整庫列表（single-flight；晚到的讀取在一個節流視窗內改用上次結果的本機索引並印標記，不另開列表）。(b) **跨容器**：服務端限流沒有共用通道可用——用 Drive 當協調通道本身要消耗配額、限流時正好失敗，所以**不設計 Drive 側協調**。能做的只有：把退避抖動拉開使重試不同步；提供**靜態份額**設定 `AGORA_QUOTA_SHARE`（形如 `1/3`，預設不限制＝行為不變）讓各機各取一份 rclone `--tpslimit`；以及文件建議每個環境使用自己的專用 OAuth client（部署設定，不是程式能做的）。這個限制必須寫進使用說明，不宣稱 Agora 能做到全域公平。 |

### PR-C 的測試策略與「只合到 C」

假 rclone 增加可控的 429 回應（rc＋stderr 字樣、第 N 次起恢復）；測有界重試、`next_retry_at` 持久與重啟後生效、兩個行程同時打只有一個列表、重複命令零遠端請求、上傳與租約安全語意不變。只合到 C：PR-B 已使讀取有期限，C 增加的是「不再放大」；風險是退避狀態誤判導致工作被擋，所以 R-4 的截斷與「讀不到記錄就不擋」是必要的。**真實配額與 rclone 提示格式未驗。**

## PR-D：不觸網的 outbox 狀態介面（介面與契約摘要；**已由 `744-backoff-status.md` 取代**：命令為 `agora outbox status`，契約 C-42～C-52；本節保留為歷史）

依賴 PR-C 持久化的重試資訊；**也可在 C 之前以「無下次重試資訊」降級先做**（見切分）。

### 介面

`agora status outbox [--json]`（早分派，在 `recover_pending` 之前，同 PR-A 先例；純讀）。每筆：

```json
{"id": "agora:<ULID>", "stage": "staged|uploading|retry-wait|lease-refused|owner-mismatch|unknown",
 "owner": "<uploader owner 或 null>", "lock_holder": "alive|none|unknown",
 "last_error": {"kind": "deadline|rate-limited|offline|lease-conflict|lease-unverified|other|null", "at": "<RFC3339 或 null>"},
 "staged_at": "<…|null>", "last_attempt_at": "<…|null>", "next_retry_at": "<…|null>",
 "snapshot_at": "<RFC3339>"}
```

stderr 保持機器行風格：`agora-outbox-status <N> entries snapshot_at=<RFC3339>`。

### 契約摘要

| 編號 | 摘要 |
|---|---|
| S-1 | 完全不觸網：不呼叫 `sync`、`kick_uploader`、`Drive`、rclone，不取 index／upload 鎖，不修復或 rename outbox（沿用 PR-A 的 C-8／C-9 與其測試守門）；不讀 outbox 內容，只讀目錄名與下列既有狀態檔。 |
| S-2 | 資料來源：outbox 目錄名（entry 是否存在與殘留型態）、`<state>/publish-results.jsonl`（#729，最後結果與時間）、上傳器 owner 記錄（`background.uploader_owner`）、對 upload 鎖的**非阻塞探測**（只判有沒有人持有，不取得）、PR-C 的 `remote-backoff.json`。任何一項讀不到 → 該欄為 `null` 或 `unknown`，**不猜**。 |
| S-3 | `stage` 判定：有活著的持鎖者且 entry 在處理中＝`uploading`；沒有持鎖者且有 `next_retry_at` 在未來＝`retry-wait`；最後結果為租約拒絕＝`lease-refused`；owner 與本機身分不同且 entry 待送＝`owner-mismatch`；只存在於 outbox 且無其他資訊＝`staged`；其餘＝`unknown`。不得把「無資訊」判成進行中。 |
| S-4 | 唯讀快照：輸出帶 `snapshot_at`，說明可能已過期；兩次連續執行在無外部變動時輸出相同（除 `snapshot_at`）；不改任何檔案的內容或時間戳。 |
| S-5 | capabilities：`cli.outbox_status_command: true`、遞增 `capabilities.version`。 |

只合到 D：純唯讀新增命令，不改傳送狀態，不會使 main 更差；呼叫端須處理 `unknown`。

## PR 切分與「只合這一步 main 會不會更糟」

| PR | 內容 | 依賴 | 只合到這裡 main 會更糟嗎 |
|---|---|---|---|
| **PR-B** | `deadline.py`；`Drive._run` 可中止子行程；`sync` 的期限與 C-6 保證；普通 `show` 與 `search --strict`、`lease`、C-14 (A) 類寫回命令前置同步套期限；`show --remote`；退出碼 11／13／14 與標記行；capabilities；測試替身擴充。單一 PR 做得完：新增行為集中在一個新模組與 `store.Drive`／`sync` 一處、`cli.py` 的對映與各命令的接線；若審查認為過大，內部順序為①`deadline.py`＋C-1～C-5 ②`sync` 的 C-6 ③`show`／`--remote`（C-7～C-10）④寫回與 lease（C-14～C-17）⑤capabilities／help，**但仍是一個 PR**。 | PR-A（已合併）；不依賴 C、D | **不會更糟，但有下列要明講的行為改變**：普通 `show` 與 `_sync_for` 家族在 60 秒後退回本機（今天是無限等，且本來就有離線退回的先例）；`search --strict` 逾時從 exit 2 變 exit 11（兩者都非零，既有以「非零」判失敗的呼叫端不受影響）。**寫入路徑新增失敗模式（U-5）**：`edit` 的 CAS 預檢、`delete`、`continue` 的最後寫回在 60 秒內問不到遠端時 exit 11 且不寫入（今天是無限等或 exit 2）；以「非零」判失敗者不受影響，依 exit 2 精確判斷者須改認 11。`import` 的前置同步 15 秒後放棄：寫回命令更快返回、本機存檔不受影響，且不改退出碼規則。限流仍是既有的 exit 2。 |
| **PR-C** | `backoff.py`；限流辨識、退避、持久記錄、讀取優先、single-flight、`AGORA_QUOTA_SHARE`；exit 12。 | B | 不會更糟：新增的是節制；風險是退避狀態誤判擋住工作，以 R-4 的截斷與「讀不到就不擋」處理。一個行為改變：限流從 exit 2 變 12（以 capabilities 宣告）。 |
| **PR-D** | `agora outbox status`（細節見 `744-backoff-status.md`）。 | 理想上在 C 之後；可先做降級版（`next_retry_at` 為 null） | 不會更糟：純唯讀新增。 |

## 範圍外與不確定處

- **上傳器每次 rclone 呼叫的上限**（背景行程，無前景期限）不在 PR-B：大 raw 的上傳時間不可預期，用固定上限會誤殺，需要「無進度」判斷，另單。PR-C 的上傳器預算只管退避等待。
- **匯出本身（大 raw）慢**造成的 `import` 逾時，PR-B 與 PR-C 都管不到；PR-B 只移除「前置同步」與「inline 上傳」兩個無期限成分。因此外部呼叫端回報的 120 秒逾時能否由 PR-B 完全消除，**未驗**（推論：若成因是前置同步，會消除）。
- 子行程中止後，若 agora 自己被 `kill -9`，rclone 孫行程不會被收（沒有父死訊號機制）；可接受，因為 rclone 自己有結束條件，且不影響資料。
- `classify` 的離線字樣、rclone 的限流提示格式、rclone 內部重試旗標與 Drive 限流的互動：**未驗**，需真 rclone 樣本。
- `show --remote` 在「本機從未同步過、沒有根 ID」時回 exit 2（`no-root`），而不是自己探索根；這是為了不在讀取路徑上建立資料夾，列為 PM 可推翻的選擇。
