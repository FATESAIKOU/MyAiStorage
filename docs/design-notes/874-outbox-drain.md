# #874 把本機還沒送到 Drive 的全部推完：`agora push session --all`（設計 v1.2）

- 工單：MyAiStorage#874（d；新公開介面，架構師必經）。需求來源：MLP#2913 設計 §3.4 的 D-A1（G4：同一台 worker 重建時，在 stop 舊容器之前先把它的 outbox 送完）。
- 模式：**作者模式**（架構師 claude-opus-5-5 親寫）。v1 在 2026-12-19 寫成（da6a30d5），經非作者審查 `REVIEW-874.md`（anthropic/claude-sonnet-5-5，結論「要修」：中 6、低 7）；v1.1（50901322）經非作者複審 `REVIEW-874-2.md`（同一審查者模型、全新 session，結論「要修」：中 2、低 8；上一輪的中 1～6、低 1～7 判定已修對）；本版 v1.2 逐條修正，只改文件。
- 標示：「讀碼」附 `path:line`（main 1677652a）；「推論」是讀碼推出、沒有跑過；「未驗」是沒有證據。契約編號 C-874-n、決定編號 D-874-n 是本單自己的。

## v1.1 → v1.2 修了什麼（REVIEW-874-2）

| 審查編號 | 修正 | 位置 |
|---|---|---|
| 中-1 | 抽出 `cache.wait_upload_lock` 與 `drain.run` 的 `except RemoteStop: raise` 會讓 `test_remote_stop_sites_744.py` 的站點表轉紅。§3.4 改列出這張表要**新增或改名**的每一處（站點改名 1、新增站點 1、計數 53→54、32→33、`by_module` 加 `drain.py`、新增 1 列，並把 1 列改名），也寫明為什麼這是登記、不是放寬；§12 的「其他既有測試一律不改」改成列出清單 | §3.4、§6、§12 |
| 中-2 | `push session --all agora:X`（id 在旗標之後）在本 worker 的 CPython 3.12.3 上，argparse 就以 exit 2 結束，stdout 空，根本走不到標記那一步。C-874-1 改成：id 在前的寫法是 exit 1 加一行；id 在後的寫法取決於 Python 版本，契約不釘。§3.2 舉這個例子，並說明對 MLP 的意義 | §3.1 第 2 步、§3.2、C-874-1 |
| 低-1 | `test_push_deadline_777.py:64,499` monkeypatch 的是 `store.hold_upload_lock`（加上 `:65` 的 `upload_holder_snapshot`），不是 `acquire_upload_lock_nb`。1b：`run(lock=)` 用完第一圈後要把交進來的鎖設回 None，不能拿參數當迴圈變數 | §3.5、§2 |
| 低-2 | src 重估為約 125 行（`cli` 約 55） | §0、§6 |
| 低-3 | 標記時**先標記、緊接著**就裝 `_terminate_push`（不用等到 `cli.py:4250`）。順序不能反過來 | §3.1 第 1 步 |
| 低-4 | README 補一句：`--all` 回 exit 0 時，不必理會 stderr 的 `agora-uploader-owner` marker | §3.3、C-874-14 |
| 低-5 | C-874-2 的改壞點改成新設計裡做得到的：拿掉 `background.py:204` 的 `restore_done`，或讓 drain 不呼叫 `background.run` | C-874-2 |
| 低-6 | 只對 `trash-queue` 過濾 ULID 形狀；outbox、`pending`、兩個 `.bad` 不論名字都算 | §3.2、C-874-8 |
| 低-7 | README 補一句：11／12 時 `remaining` 裡可能有 `.bad` 這類不會自己變好的項目 | §3.3 |
| 低-8 | 照 `cache.push` 的寫法，`held = None` 之後把等鎖也放進 `try` | §3.1 第 5 步 |
| 精簡 | 刪掉 `_DRAIN.done`：收尾在最外層 `finally`，本來就只會跑一次 | §3.1 第 7 步 |

## v1 → v1.1 修了什麼

| 審查編號 | 修正 | 位置 |
|---|---|---|
| 中-1 | `remaining` 把 `outbox/.bad`、`pending/.bad` 也算進去：drain 途中把壞條目搬進 `.bad` 時，不會因此回 0 | §3.2、D-874-2、C-874-8、§13.1 |
| 中-2 | 不再改 `_stop_if_limited` 的型別；限流改由 drain 自己查 `store.rate_hold(paths, "write")` | §2、§3.1 第 6 步 |
| 中-3 | 寫明 `test_import_session_826.py` 的 `CLI_CAPS` 要加一個鍵，也寫明為什麼不改成子集比對（那會弱化測試） | §3.4、§12 |
| 中-4 | 不抽 `work_held`；改成 `background.run(..., lock=None)`：第一圈用呼叫方交進來的鎖，其餘行為不變 | §2、§3.1、§5、§8 |
| 中-5 | 分類第一步加上「期限已過、條目還在 → 11」，對應 `background.start` 已經處理的「被吞掉的單次逾時」 | §3.1 第 6 步、C-874-4 |
| 中-6 | 收尾放在 `_owner_mismatch_exit` **之後**；收尾只做一次（旗標），而且一定會做（`finally`）；收尾開始之後 `_terminate_push` 只 `SIG_IGN`、不丟例外 | §3.1「收尾」、C-874-9、C-874-10 |
| 低-1 | 「`parse_args` 一回來就標記」，位置在 `--local-only`／`--remote` 這兩個早退出口之前 | §3.1 第 1 步、C-874-1 |
| 低-2 | 7 要讀 JSON 的 `code` 才知道原因，不能只看結束碼；§6 那句改掉 | §3.3、§6、§7.2 |
| 低-3 | R-1 補上 F1 殘骸（`.old-`＋`.tmp-`）：drain 送不出去，會一直回 3 | §9 R-1 |
| 低-4 | `remaining` 的每個來源都只認 ULID 形狀的名字 | §3.2、C-874-8 |
| 低-5 | `--all` 的 13 不印 `agora-remote-offline`，並寫明為什麼和 `push <id>` 的 2 不同 | §3.3 |
| 低-6 | #728 原文只要求 owner 相同；host 相同是本設計加的要求 | §7.2 |
| 低-7 | 分類與計數放到新模組 `drain.py`，`cli` 只留旗標、前置與收尾的接線；行數重估 | §2、§6 |
| §三 | 刪掉 C-874-13／14（不是新契約，而且 13 寫錯）；改成在 PR 描述列出必須修改的既有測試；C-874-9 (a) 寫明怎麼注入 | §10、§12 |
| MLP 回覆 | Q-1：MLP 確認 `remaining`＝outbox＋待移垃圾桶＋中斷的接續，並以 exit 0 為準（本版另加 `.bad`，見中-1）。Q-3：sidecar 用一組 `(owner, host)`（MLP 推論，沒有在真機驗過） | §9 |

## 0. 一頁摘要

- **介面**：`agora push session --all`，不能帶 id、`--not-exist-upload`、`--local-only`、`--remote`、`--json`。id 寫在 `--all` 後面時，視 Python 版本，argparse 可能直接以 exit 2 結束、stdout 空（§3.2）。前置沿用 push 的（補存中斷的接續、`AGORA_PUSH_DEADLINE_SECONDS`、SIGTERM、11／12 的 marker）。
- **做什麼**：
  1. 在期限內**等**上傳鎖，等法和 push 是同一段（`cache.wait_upload_lock`）。
  2. 拿到鎖後，把鎖交給 `background.run(paths, deadline=, lock=held)`，跑背景上傳器原本那套：`restore_done`，再反覆整批送 outbox 和垃圾桶佇列，直到送完或沒有進展。
  3. 由新模組 `drain.py` 分類結果。
- **stdout**：`parse_args` 一成功、只要是 `push --all`，就**恰好一行** `{"remaining": n}`。
  - `n` 是下面這些名字的聯集：outbox（含殘骸）、待移垃圾桶（只算 ULID 形狀的名字）、中斷的接續、`outbox/.bad`、`pending/.bad`。
  - 數不出來時 `n` 是 `null`。
- **exit**：`0 ⇔ remaining == 0`（唯一例外是 exit 1 的輸入錯）。還有剩的時候，依序判斷：11 期限 → 12 限流 → 13 離線 → 8／7 租約 → 2 錯誤 → 3。
- **capabilities**：`cli.push_all_flag: true`；`capabilities.version` 從 18 升到 19（測試只能寫 `>=`）。
- **租約**：條目不記錄 owner／host；送出時用的是 drain 這個行程的身分。
  - Drive 上沒有租約的 session：一定送得對。
  - 別人持有的有效租約：7，條目留在原處。
  - 別人的租約已過期：drain 會用錯的身分接管它。
  - 所以 `docker exec` 要用 worker 使用者，並帶和 sidecar 相同的 `AGORA_LEASE_OWNER`／`AGORA_LEASE_HOST`／`AGORA_*` 路徑變數（D-874-3）。
- **規模**：一個 PR。src 約 125 行：`drain.py` 約 60、`cli` 約 55、`cache` 淨約 5、`background` 約 3、`fingerprint` 2。另有 README 約 25 行、測試約 300～350 行。既有測試要改 2 個檔：`CLI_CAPS`，以及 `test_remote_stop_sites_744.py` 的站點表（§3.4）。

## 1. 現況（讀碼）

### 1.1 `agora push` 只推指定的 id

- `cmd_push` → `_pull_or_push`（`src/agora/cli.py:3684-3703`）。沒給 id 時，`_ids_of` 丟出 `InputError`（`cli.py:3720`）；主 spec `openspec/specs/session-sync/spec.md:8` 寫明「不給 id 時 MUST 報錯」。
- `cache.push`（`src/agora/cache.py:323`）的流程：
  1. 在期限內反覆嘗試、但不阻塞地拿上傳鎖（`cache.py:356-369`）。
  2. `restore_done(paths, selected)`，接著 `push_outbox(drive, paths, selected=selected)`（`cache.py:371-373`）。
  3. 對每個 id 做鏡像 push（D-777-1）。
- 期限：`_prepare_deadlines` 從 `AGORA_PUSH_DEADLINE_SECONDS` 取 push 的期限（預設 240 秒，`src/agora/deadline.py:16-17`）。值不合法時 exit 1。
- SIGTERM：`_main` 替 push 裝上 `_terminate_push`（`cli.py:4249-4250`）。第一次收到 TERM 時，handler 先把自己改成 `SIG_IGN`，再丟 `PushTerminated`（`cli.py:4119-4124`）；`main()` 接住後回 143（`cli.py:4127-4137`）。
- 前置還會跑 `recover_pending(..., strict_deadline=True)`（約 `cli.py:4256`）。
- 結束碼：`RemoteStop` 由 `remote_exit.emit` 轉成 11 或 12（`cli.py:4298-4315`）。`push <id>` 遇到離線時印 `agora-remote-offline agora:<ULID> rc=<n>`，但 exit 是 2（README:213）。

### 1.2 背景上傳器

- `background.run(paths, *, notices, deadline)`（`src/agora/background.py:173-230`）：
  - 用不阻塞的方式拿鎖；拿不到就印「交給它」並回 0（`background.py:194-199`）。
  - 拿到鎖後跑 `restore_done(paths)`（`:204`）。
  - 內層迴圈：`seen` 記住上一輪剩下的集合，條件是 `waiting != seen`（`:205-219`）。
  - 外層迴圈：`left == seen` 時停（`:224-225`）。
  - 遇到限流窗時，用 `_stop_if_limited` 停下（`:119`）。
  - `DeadlineExceeded` 會往外丟，鎖在 `finally` 裡放掉。
- `background.start`（`:262`）：`AGORA_UPLOAD=inline` 時在前景跑 `run`。如果期限已過、條目還在，回 `DEADLINE`（`:279-280`，這是「被吞掉的單次逾時」）。
- `_UploadLock.close()` 重複呼叫是安全的（`store.py:1566-1574`）。

### 1.3 狀態與計數

- `store.outbox_folders`（`store.py:1757`）是唯讀的，含 `.old-`／`.done-`／`.tmp-` 這幾種殘骸。
- `store.waiting_ulids`（`:1793`）會改名 `.old-`，不是唯讀的。
- `upload_batch` 只送 `outbox_ulids` 列出的條目（`store.py:3484`），不含 F1（`.old-`＋`.tmp-`，由下一次 `stage` 收尾）。
- 壞條目的隔離（`quarantine`）有兩處：
  - `_upload_batch`：`outbox/<U>` → `outbox/.bad/<U>`（`store.py:3498`）。
  - `recover_pending`：`pending/<U>.json` → `pending/.bad/<U>.json`（`cli.py:2647`）。
  - `quarantine` 的說明寫的是「it may hold the only copy」。
- `queued_for_trash` 不過濾檔名（`store.py:1548-1550`）。
- 這些都放在 state：`outbox`、`pending`、`trash-queue`、`.bad`（`store.py:156-158`）。G4 只搬 cache。

### 1.4 capabilities

- 定義在 `fingerprint.CAPABILITIES_PAYLOAD`（`fingerprint.py:19-63`），目前 version 18（`:22`）。
- `tests/unit/test_import_session_826.py:1181-1198` 對整組 `cli` 鍵做**精確比對**（`CLI_CAPS`）。
- `tests/unit/_version_guard.py` 禁止測試對 version 寫 `==`。

## 2. 模組切割

| 模組 | 新增／改動 | 職責 | 不做 |
|---|---|---|---|
| `drain.py`（新） | `run(paths, *, deadline) -> Result`、`remaining(paths) -> int \| None`、`exit_after(rc, n) -> int` | 等鎖並送出，交給 `background.run`；分類（11／12 用丟例外表示，其餘回傳）；唯讀計數；套用 ⇔ 規則 | 不印 stdout，不印租約 marker（那是 `cli._lease_exit` 的工作，D-69a），不碰 `signal` |
| `cli.py` | `--all` 旗標與檢查；`_main` 在 `parse_args` 之後立刻標記；`cmd_push` 在 `--all` 時呼叫 `_drain`（把 `Result` 轉成結束碼，必要時呼叫 `_lease_exit`）；`main()` 的收尾；`_terminate_push` 加一個「收尾中只忽略」的判斷 | 指令介面、stdout、結束碼、SIGTERM | 不等鎖、不碰 Drive |
| `cache.py` | 把 `push` 裡的等鎖迴圈抽成公開的 `wait_upload_lock(paths, drive, deadline)`；`push` 改呼叫它，行為不變 | 等鎖（push 與 drain 共用） | — |
| `background.py` | `run(paths=None, *, notices=False, deadline=None, lock=None)`：第一圈用 `lock`（給了的話），用完就把它設成 None，之後各圈照舊自己拿。不能把參數直接當迴圈變數用 `lock or hold_upload_lock(...)`：`_UploadLock` 永遠為真，第二圈會拿到已關閉的鎖（低-1b） | 送出迴圈仍只有一份 | 不等鎖 |
| `fingerprint.py` | `cli.push_all_flag: True`，version 升到 19 | 宣告能力 | — |
| README | `push session --all` 一節 | 呼叫方要知道的事 | — |

`store.py` 不動。

## 3. 介面

### 3.1 指令與流程

```
agora push session --all
```

1. **標記**：`parse_args` 一回來（在 `--local-only`／`--remote` 早退之前，`cli.py:4175-4181`），只要 `args.action == "push" and args.all`：
   - 記下 `_DRAIN.paths = store.Paths.from_env()`；
   - 保存原本的 `sys.stdout`，把 `sys.stdout` 換成 `sys.stderr`；
   - **緊接著**在主執行緒裝上 `_terminate_push`（低-3）。`_main` 在 `cli.py:4250` 對 push 會再裝一次，沒有影響。順序一定是**先標記、後裝 handler**：反過來的話，TERM 落在兩者之間會一行都沒印（審查 S1 模擬過）。標記之前收到的 TERM 照預設行為處理，這時還沒做任何 IO，stdout 是空的，呼叫方要當成 `null`。

   之後不論怎麼結束，都會走 §3.1 的收尾。
2. **輸入檢查**（任何 IO 之前；不符就 exit 1；rclone 0 次）：
   - `push --all` 帶了 id（argparse 收得下的寫法，例如 `push session agora:X --all`）、`--not-exist-upload`、`--local-only`、`--remote` 或 `--json`，或型態不是 `session`，或 `AGORA_PUSH_DEADLINE_SECONDS` 不合法：exit 1，stdout 照樣印那一行。
   - `push session --all agora:X`（id 在旗標後面）：在本 worker 的 CPython 3.12.3 上，`parse_args` 就丟 `unrecognized arguments`、exit 2，stdout 空，不會走到第 1 步（審查中-2 實測；本作者也用同一個直譯器重現了）。推論：較新的 3.12.x 修補版（CI 用的 `python-version: "3.12"`）可能接受這種寫法，那就會走 exit 1 加一行；沒有驗過。
   - 其他動作帶 `--all`：exit 1，印 `[agora] <動作> 不吃 --all（只有 push 吃）`。這種情況不是 drain，所以 stdout 是空的。
3. **state 不存在**：`paths.state` 不是目錄時，印 `[agora] state 目錄不存在：<路徑>（push --all 不建立它…）`，回 2。不建立任何目錄。
4. **前置**：沿用 push 原有的（SIGTERM、期限、`recover_pending`）。
5. **`drain.run(paths, deadline=)`**：
   - 先記 `since = int(store.now())`，建 `Drive(paths, deadline=deadline)`。
   - 照 `cache.push` 的寫法（低-8）：`held = None`，然後 `try: held = cache.wait_upload_lock(paths, drive, deadline); background.run(paths, deadline=deadline, lock=held)`，`finally: if held is not None: held.close()`。等不到鎖時丟 `DeadlineExceeded`，並帶上 `holder`。
   - 非 `RemoteStop` 的 `StoreError` 在這裡接住，印 `[agora] <訊息>`，記成 `Result.error`。`RemoteStop` 照常往外丟。
6. **分類**（`drain.run` 的最後一步；`left = unsent(paths)`，定義見 §3.2）：
   1. `left` 是空的：回 `Result(left=∅)`。
   2. `deadline.expired()`：丟 `store._deadline_error(deadline, "上傳")`，由 `_main` 印 `agora-deadline push …`，結果 11。這一條處理的是「單次呼叫逾時被吞掉、期限其實已過」，和 `background.start` 的 `:279-280` 是同一個判斷。
   3. `store.rate_hold(paths, "write")` 不是 None：丟 `store.RateLimited(hold)`，結果 12。
   4. `outbox_errors.read(paths.state)` 裡，`left` 中有任一 id 的 `kind == "offline"` 且 `at >= since`：`Result.offline = True`。
   5. 回傳 `Result(left, offline, error)`。

   `cli._drain` 再依序轉成結束碼：`left` 空 → 0；`offline` → 13；`_lease_exit(sorted(left))` 不是 None → 8 或 7（它會印 marker 和 JSON 行）；有 `error` → 2；其餘 → 3。
7. **收尾**（`main()` 唯一的一處，在 `_owner_mismatch_exit` **之後**；中-6）：

   ```python
   def main(argv=None):
       publish.OWNER_MISMATCH.clear(); publish.OWNER_MISMATCH_HOST.clear(); _DRAIN.reset()
       old_handler = ...                                   # 照舊
       rc = EXIT_ERROR
       try:
           try:
               rc = _owner_mismatch_exit(_main(argv))
           except store.PushTerminated:
               rc = 128 + signal.SIGTERM
           finally:
               _DRAIN.finishing = True                     # 從這裡開始，_terminate_push 只設 SIG_IGN、不丟例外
       except store.PushTerminated:                        # TERM 落在上面 finally 設旗標之前
           rc = 128 + signal.SIGTERM
       finally:
           if _DRAIN.paths is not None:                    # 最外層 finally：只會跑一次（v1.2 刪掉 _DRAIN.done）
               n = drain.remaining(_DRAIN.paths)
               _DRAIN.stdout.write(json.dumps({"remaining": n}) + "\n"); _DRAIN.stdout.flush()
               sys.stdout = _DRAIN.stdout
               rc = drain.exit_after(rc, n)
           if old_handler is not None:
               signal.signal(signal.SIGTERM, old_handler)
       return rc
   ```

   - `_terminate_push` 改成：先 `SIG_IGN`；如果 `_DRAIN.finishing`，就直接 return，否則照舊丟 `PushTerminated`。所以收尾期間收到的 TERM 不會打斷收尾，也就不會印出零行或兩行。
   - `drain.exit_after(rc, n)` 的規則：
     - `n == 0` 且 `rc != 1` → 0；
     - `n` 是正數且 `rc == 0` → 3；
     - `n` 是 `None` 且 `rc == 0` → 2；
     - 其他情況 → `rc`。
   - 收尾在 `_owner_mismatch_exit` 之後，所以「`OWNER_MISMATCH` 非空，但全部都送完」會回 0，不會變成 7。
   - 推論：只剩位元組碼層級的窄窗（`return rc` 前那一刻），此時 handler 已經是 `SIG_IGN`，不會中斷。
8. **不做**：不起脫離的上傳器（第 4 步補存時，`_save` 照舊可能 `background.start`，drain 會在第 5 步等它放鎖）、不做鏡像 push、不放租約。
   - `run` 外層迴圈的第二圈改用不阻塞拿鎖。只有在 drain 期間有人又 stage 新東西時才會走到第二圈；那時如果別人持有鎖，`run` 回 0，接著由分類回 3。

### 3.2 stdout 與 `remaining`

- 只要第 1 步標記過，stdout 就**恰好一行**：`{"remaining": <n>}\n`，用 `json.dumps` 產生。物件只有 `remaining` 一個鍵；以後只會往後加鍵、不會改名。
- `n = len(drain.unsent(paths))`，計算方式：
  - 取下面五個來源的名字的聯集：
    - `outbox_folders(paths)` 的鍵（`outbox/<U>`、`.old-`、`.done-`、F1 的 `.tmp-`），**不論名字**：`outbox_ulids` 本來就收任何非點開頭的資料夾（`store.py:1754`）
    - `queued_for_trash(paths)`，**只算符合 `store._ULID_NAME` 的**：這是唯一不過濾檔名的來源（`store.py:1548-1550`），也只有它會被雜檔撐大（v1.1 低-4；v1.2 依 REVIEW-874-2 低-6 縮小到這一處）
    - `pending/*.json` 的檔名主幹，不論名字（`recover_pending` 也是用 `*.json` 去找）
    - `outbox/.bad/` 底下每一項，不論名字（`quarantine` 用的是原本的名字）
    - `pending/.bad/` 底下每一項，去掉 `.json` 後的名字，不論名字
  - 全程唯讀：不改名、不取鎖。
- `n` 是 `null` 的情況：`paths.state` 不是目錄，或讀上面任一處時丟出 `OSError`。
- `.bad` 會算進去（中-1）：`.bad` 裡可能是唯一的副本，而 G4 會把整個 state 丟掉；drain 自己也可能把條目搬進 `.bad`（`store.py:3498`）。所以 `.bad` 非空時，drain 不會回 0，要由人處理：把內容取出、確認之後刪掉 `.bad` 裡那一份，再 drain 一次。另外在 stderr 補印既有的 `bad_count` 那一行。
- argparse 本身判定的用法錯（exit 2）stdout 是空的，呼叫方要把它當成 `null`。例如 `push session --all agora:X`（中-2，§3.1 第 2 步）。對 MLP 的意義：MLP 固定只下 `push session --all`，不帶 id，所以不會碰到這種情況；就算碰到，`stdout 空`＋非 0 等於「沒有 drain、數不出來」，照「非 0 不刪舊容器」處理就好。

### 3.3 結束碼

| exit | 何時 | `remaining` | stderr |
|---|---|---|---|
| 0 | 全部送完 | 0 | — |
| 1 | 輸入錯（§3.1 第 2 步），drain 沒有跑 | 照實數 | `[agora] …` |
| 2 | state 不存在或讀不了；上傳路徑的其他錯誤；非預期例外 | 正數或 `null` | `[agora] …` |
| 3 | 還有剩：推不動、有接續還在跑、`.bad`、舊格式條目、F1 殘骸 | 正數 | `[agora] …` |
| 7／8 | 剩下的 id 被租約拒絕。8 優先於 7。**7 要讀 JSON 的 `code`**：`occupied`（別人持有，可能是身分設錯）、`lost`、`stale-base`（別台已改過，要人處理）（低-2） | 正數 | `agora-lease-conflict`／`agora-lease-unverified agora:<U>` 加 JSON 行 |
| 11 | 期限用完，包括等鎖、補存、被吞掉的單次逾時 | 正數 | `agora-deadline push budget_seconds=<N> elapsed_seconds=<N>` |
| 12 | 限流窗擋下 | 正數 | `agora-rate-limited push next=<UTC> retry_after_seconds=<N>`（每個行程一行） |
| 13 | 這次 drain 的上傳批次被記成 `offline` | 正數 | **不印** `agora-remote-offline`（低-5，原因見下） |
| 143 | 被 SIGTERM，而且還有剩 | 正數 | — |

- `0 ⇔ remaining == 0` 除了 exit 1 都成立，由收尾強制。
- **exit 0 時不必看 stderr 的 marker**（低-4）：補存時如果碰到別的 owner 的背景上傳器，`_owner_mismatch_exit` 會照樣印 `agora-uploader-owner` 與 JSON `owner-mismatch`，但收尾在它之後，全部送完就回 0。README 要寫明。
- **11／12 不代表重試一定會好**（低-7）：分類先看期限與限流，所以 `remaining` 裡可能還有 `.bad`、F1 殘骸這類重試也不會消失的項目。README 要寫明：重試之後如果變成 3，就交給人處理。
- 為什麼 13 不印 marker：`push <id>` 是逐個 id 判定離線，能帶 rc；`--all` 的離線是整批層級的事實（`outbox-errors.json`），沒有每個 id 的 rc。MLP 指名要 13，所以 `--all` 回 13；`push <id>` 仍然回 2，不變。

  #991 修訂：離線來源為 `outbox-errors.json` 加 `publish.OFFLINE`。

### 3.4 capabilities

- `capabilities_payload()["cli"]["push_all_flag"] = True`，`capabilities.version` 升到 19。合併時如果已經有別的 PR 升過，就取下一號。MLP 應該以這個欄位存不存在來判斷，不要比對 version。
- **必須修改的既有測試**（中-3）：在 `tests/unit/test_import_session_826.py` 的 `CLI_CAPS`（`:1181-1189`）加上 `"push_all_flag": True`。
  - **不要**把那行斷言改成子集比對。#826 C-13 的用意是「除了 `import_session_flag`，其他鍵不得被意外改動」，精確比對正是為了抓到這一點；加鍵是本單有意的改動，應該寫進預期值，而不是放寬檢查。
  - 這是既有的債：每個新增的 `cli` 鍵都要改這一處。本單不清這筆債。
- **必須修改的既有測試，之二**（REVIEW-874-2 中-1）：`tests/unit/test_remote_stop_sites_744.py`。這個測試用 AST 掃描，依「`except` 所在的函式名」登記每一個 `RemoteStop`／`DeadlineExceeded` 的處理站點，用意是「新增或搬動的攔截一定要登記」（同檔 `test_c70_no_broad_…` 的說明）。本單會搬動一個站點、新增一個站點，所以要同步登記：
  1. `DEADLINE_SITES`：`("cache.py", "push"): 1` 改名為 `("cache.py", "wait_upload_lock"): 1`（⑥ 等鎖，搬家）。
  2. 列名 `"kept: cache.push#0 (lock wait) (⑥)"`（`:951`）改成 `"kept: cache.wait_upload_lock#0 (lock wait) (⑥)"`。列的內容可以照舊經 `cache.push` 觸發，`holder` 的斷言不動。
  3. `REMOTE_SITES`：新增 `("drain.py", "run"): 1`。`drain.run` 在 `except StoreError` 前面有一個純的 `except store.RemoteStop: raise`。
  4. 計數：`test_c70_the_table_covers_every_handler…` 的 `53` 改成 `54`；`test_c70_the_counts_are_29_plus…` 的 `len(pure) == 32` 改成 `33`，`by_module` 加 `"drain.py": 1`。
  5. 新增一列 `@row("drain.run#0 (re-raise before the error capture)")`：讓 `background.run` 丟出 stop，斷言它原樣穿過 `drain.run`，鎖已放掉，條目還在。`test_c70_there_is_a_row_for_every_converted_site…` 會要求新站點至少有一列。
  6. `REVIEWED_BROAD` **不動**：`drain.run` 的寬 `except StoreError` 前面有 `RemoteStop`，算有守門（`test_c70_no_broad_…` 的規則）。
  - 這些都是**登記**，不是放寬：計數照樣是精確值，新站點也照樣要有一列實跑的測試。**不得**把精確計數改成 `>=`，也不得刪掉任何一列。PR 描述要附上不改時的紅燈輸出（審查 M1、M2 的輸出可以當作參考）。
  - 若不想動這張表，另一個做法是 `drain` 自己帶一份約 10 行的等鎖碼、不抽出。這樣會有兩份等鎖碼，**不採用**（S 原則；審查也建議抽出並登記）。

### 3.5 相容性

- 不帶 `--all` 的 `push`、其他指令、背景上傳器（`run` 沒給 `lock` 時）：行為與輸出都不變。D-777-1 照舊。
- `cache.wait_upload_lock` 內部要照原樣經 `store.acquire_upload_lock_nb`（它在 `store` 裡呼叫 `store.hold_upload_lock`）與 `store.upload_holder_snapshot` 呼叫。原因是 `test_push_deadline_777.py:64,499` 會 monkeypatch `store.hold_upload_lock`，`:65` 會用到 `store.upload_holder_snapshot`（低-1；v1.1 把 patch 的對象寫錯了）。

## 4. 依賴方向

- 新增 `drain → store, cache, background, outbox_errors`。`cache` 與 `background` 都不 import `drain`，沒有環。
- 新增 `cli → drain`，比照 `cache` 用 lazy import。
- 不新增 `cache → background` 這條邊（v1 有，本版拿掉）。
- `drain` 不 import `cli`、`publish`。租約 marker 由 `cli._lease_exit` 印，見 D-69a。

## 5. SOLID 與這一層的檢查

- **S**：送出迴圈只有一份（`background.run`）；等鎖只有一份（`cache.wait_upload_lock`）；計數與分類在 `drain`；stdout、marker、結束碼在 `cli`。✔
- **O**：push 的 id 路徑不改；`run` 只多一個預設 None 的關鍵字參數；capabilities 只加鍵。✔
- **L**：不改任何既有函式的回傳型別（v1 對 `_stop_if_limited` 的改動已撤回，中-2）。✔
- **I**：`drain.run` 只回 `Result(left, offline, error)`；計數只回 `int | None`。✔
- **D**：`cli` 不碰鎖與 Drive；`drain` 不碰 signal 與 stdout；`store` 不知道有 drain。✔

## 6. 精簡（arch v5 階梯）

- **砍掉的**：
  - 新子指令 `agora outbox drain`：它在前置之前分派，期限、補存、SIGTERM 都得重做。
  - v1 的 `work_held` 抽出與 `_stop_if_limited` 的型別變更（中-4）。
  - 以條目記錄的 owner 推送（D-874-3）。
  - 身分偵測。
  - 新的 marker、狀態檔、環境變數。
- **重用的**：`cache.push` 的等鎖迴圈、`background.run` 整段、`store.outbox_folders`／`queued_for_trash`、`outbox_errors.read`、`cli._lease_exit`、`remote_exit.emit`、`store._deadline_error`、`store.rate_hold`、`_main` 的前置。
- **估計行數**（低-7 重估）：
  - src 約 125（低-2 重估）：`drain.py` 約 60；`cli` 約 55（`main` 淨增約 14、`_DRAIN` 狀態約 10、輸入檢查約 12、`_drain` 約 12、`_terminate_push` 約 3、旗標 2）；`cache` 淨約 5；`background` 約 3；`fingerprint` 2。
  - README 約 25。
  - 測試約 300～350，另有既有測試的登記改動約 25 行。
  - 既有測試要改 2 個檔（§3.4）：`CLI_CAPS`，以及 `test_remote_stop_sites_744.py`。
- **更小的案（零程式）**：先 `outbox status --json`，再 `push session <全部 id>`。沒選，原因：
  - 垃圾桶佇列不會被處理；
  - 兩個指令之間有競態；
  - 超過 16 個 id 時會走整庫列表；
  - MLP 要的是單一指令加 capability。
- **再小一點的案**：只回 0／3／11／12，可省約 15 行。沒選：13 是 MLP 指名要的；7 可以讓 MLP 分辨「重試沒用、需要人或部署處理」，但要讀 JSON 的 `code` 才分得出是哪一種（低-2）。

## 7. 租約：`docker exec` 不帶 sidecar 的身分變數時，送出對不對

### 7.1 讀碼結論

1. **條目沒有記錄 owner／host**：`.update` 標記只有 `{"version", "kind", "base_md5"}`（`store.py:2154-2156`）。
2. **送出時用的是 drain 這個行程的身分**：
   - `lease.owner_id()`：用非空的 `AGORA_LEASE_OWNER`，否則用 `ANGAREION_IDENTITY`。
   - `lease.host_id()`：用非空的 `AGORA_LEASE_HOST`，否則用 `socket.gethostname()`（`lease.py:60-80`）。
3. **沒有租約的 session 不比身分**：Drive 上沒有 `lease.json`，本機也沒有 `lease-seen` 記號（`lease.py:220-221`）。drain 用的是舊 state，記號都還在，判斷照舊。
4. **Drive 上有租約時**，走 `lease.gate` → `acquire_all` → `_plan_acquire`（`lease.py:465-484`）：
   - 身分相同且租約有效：沿用，接著做 `base_check`。
   - 身分不同，且還在「到期＋90 秒寬限」之內：`occupied`（7）（`lease.py:477-478`）。
   - 已經超過寬限：drain **以自己的身分接管**，TTL 600 秒，等 settle 30 秒（`lease.py:479-484`、`:30-31`）。
   - 沒有任何身分：8（`lease.py:497-498`）。
5. **`stale-base` 與身分無關**（`lease.py:279-285`）。

### 7.2 結論與建議（D-874-3）

- 身分不對時有兩種結果：
  - 對方租約有效：7（`code` 是 `occupied`），條目留在原處，不會丟資料。
  - 對方租約已過期：drain 用錯的身分接管後送出。新容器的 sidecar 之後約 690 秒內會遇到 `occupied`。
- 呼叫方的要求：
  - `docker exec -u <worker 使用者>`，並帶和 agent 相同的 `HOME`／`AGORA_STATE_DIR`／`AGORA_CACHE_DIR`／`AGORA_CONFIG`。
  - 帶 `-e AGORA_LEASE_OWNER=<sidecar 的值> -e AGORA_LEASE_HOST=<sidecar 的 machine_name()>`。
- 前提：同一個 state 目錄的寫者都用同一組 `(owner, host)`。
  - **#728 原文只要求 owner 相同**（`728-lease-owner-env.md:133`）；**host 相同是本設計加的要求**，因為 #826 PR-H 之後租約也比 host（低-6）。
  - MLP 已回覆 sidecar 用同一組 `(owner, host)`，但這是推論，沒有在真機驗過（Q-3）。
- 順序：先 sidecar close 所有 agent，再 drain，回 0 之後才搬 cache 並 stop。
- 7 的處理：讀 JSON 的 `code`。
  - `occupied`：先查身分變數。
  - `stale-base`／`lost`：交給人處理，重試沒有用。
- 不採用「以條目記錄的 owner 推」：條目沒有這個欄位；就算補上，從本機檔案取身分去通過租約檢查，等於沒有檢查。

### 7.3 未驗

- 容器裡的 `ANGAREION_IDENTITY`、`docker exec` 預設的使用者與 `HOME`、sidecar 實際設定的變數。本單不讀 MLP repo。
- 重建後 `AGORA_LEASE_HOST` 會不會變。
- worker 上有沒有舊格式條目或 F1 殘骸。
- 真 Drive 上 240 秒夠不夠。

## 8. 被捨棄的方案

| 方案 | 捨棄理由 |
|---|---|
| `agora outbox drain` 子指令 | 在前置之前分派，要重做期限、補存、SIGTERM |
| `--all` 直接呼叫 `background.run(deadline=)`，不交鎖 | 拿不到鎖就回 0：exit 0 但其實還有剩 |
| 抽出 `work_held(...) -> Hold \| None`（v1） | 外層迴圈需要 `seen`，帶不出來；而且得改 `_stop_if_limited` 的型別，會讓 `test_hold_until_744.py:240,271` 轉紅（中-2、中-4） |
| `--all` 走 `background.start` 再等子行程 | 多一個行程，等待與 SIGTERM 都要另寫 |
| `remaining` 只數 outbox | 垃圾桶佇列和中斷的接續一樣會隨 state 丟掉（MLP 已確認，Q-1） |
| `remaining` 不數 `.bad`，另加 `"bad"` 鍵 | MLP 以 exit 0 為準；不數 `.bad` 時 exit 0 仍可能帶著唯一的副本被刪（中-1；PM 指示 remaining 要反映） |
| `remaining` 用 `waiting_ulids` | 它不是唯讀的 |
| 以條目記錄的 owner 推 | §7.2 |

## 9. 風險與未決

| # | 項目 | 狀態 |
|---|---|---|
| Q-1 | `remaining` 的範圍 | **已決**：MLP 確認 outbox＋待移垃圾桶＋中斷的接續，以 exit 0 為準。本版依中-1 加上 `.bad`，要轉告 MLP |
| Q-2 | state 目錄不存在時回 2、`null` | 待 PM 決定 |
| Q-3 | sidecar 是否用一組 `(owner, host)` | MLP 回覆「是」（推論，沒有在真機驗過） |
| Q-4 | 主 spec `session-sync` 要不要補 `--all` 一句 | PM |
| R-1 | 舊格式條目與 F1 殘骸（`.old-`＋`.tmp-`）drain 送不出去：`upload_batch` 只送 `outbox_ulids`（`store.py:3484`），F1 要等下一次 `stage` 收尾。結果是 drain 一直回 3（低-3） | 已知限制；看到 3 時用 `agora outbox status --json` 查（`form=partial`） |
| R-2 | 指錯的 state 目錄如果存在而且是空的，會回 0 | 已知限制；README 寫明 |
| R-3 | `.bad` 非空時一直回 3，直到人處理 | 有意的設計（中-1） |

## 10. 給實作的介面契約

每條都要有測試。「改壞點」是指改壞實作時，這條測試必須轉紅。

- **C-874-1（輸入）**：
  - `push session agora:X --all`（id 在前）、`push session --all --not-exist-upload`、`--all --local-only`、`--all --remote`、`--all --json`、`AGORA_PUSH_DEADLINE_SECONDS=abc`：都是 exit 1、rclone 0 次、stdout 恰一行 `{"remaining": <n>}`。
  - `search session --all`：exit 1，stdout 空。
  - `push session --all agora:X`（id 在後）**不釘結果**，因為 argparse 的行為取決於 Python 修補版：本 worker 的 3.12.3 是 exit 2 加 stdout 空；較新的版本可能走上一格的 exit 1 加一行（推論，未驗）。測試只斷言「exit 不是 0，而且 rclone 0 次」（中-2）。
  - 改壞點：標記放在 `--local-only` 早退之後；拿掉 id 檢查。
- **C-874-2（全推）**：
  - 情境：outbox 有 17 筆，其中一筆是 `.done-<U>`、一筆只剩 `.old-<U>`。
  - 預期：假 Drive 上 17 筆都在且 md5 相符；exit 0；stdout 正好是 `{"remaining": 0}\n`。
  - 改壞點：拿掉 `background.run` 裡的 `store.restore_done(paths)`（`background.py:204`），`.done-` 那一筆就會留下；或讓 drain 不呼叫 `background.run`（低-5）。
- **C-874-3（等鎖）**：
  - 測試先持有 `upload.lock`、1 秒後放掉：exit 0。
  - 持有超過期限（`AGORA_PUSH_DEADLINE_SECONDS=2`）：exit 11，有 `agora-deadline push budget_seconds=2`，`remaining` 等於筆數。
  - 改壞點：`run` 不收 `lock`，改成自己用不阻塞方式拿鎖。
- **C-874-4（期限）**：
  - (a) `FAKE_RCLONE_DELAY_MATCH`＋`FAKE_RCLONE_DELAY_SECONDS` 讓整體期限在 copy 中途到期（`DeadlineExceeded` 被丟出來）：exit 11。
  - (b) 單次呼叫逾時被吞掉、整體期限其實也過了（`AGORA_RCLONE_CALL_TIMEOUT_SECONDS` 小於延遲，總期限只比它多一點）：exit 11，不是 3（中-5；這個情境要在實作時先造出來，造不出來就回報）。
  - 兩格都要：條目還在、鎖已放掉。
  - 改壞點：拿掉分類的 6.2 步。
- **C-874-5（限流）**：
  - 寫入窗開著：exit 12；`agora-rate-limited push` 恰好一行；rclone 0 次。
  - 假 rclone 第一次 copy 就回限流字樣：12。
  - 改壞點：拿掉分類的 6.3 步，結果會變成 3。
- **C-874-6（離線）**：
  - 離線字樣：13，stderr 沒有 `agora-remote-offline`。
  - 非離線的失敗：3。
  - `outbox-errors.json` 只有 `since` 之前的 offline 紀錄：3。
  - 改壞點：不比 `at >= since`。
- **C-874-7（租約）**：
  - 前提：`lease.json` 是 owner A、host H，而且有效。
  - owner=B：exit 7，有 `agora-lease-conflict agora:<U>` 與 `"code": "occupied"`，`remaining ≥ 1`。
  - owner=A、host=H：exit 0，`lease.json` 的 owner 仍是 A。
  - 沒有身分：8。
  - 沒有租約、也沒有身分：0。
  - 設定：`AGORA_LEASE_SETTLE=0`，用 `_lease_gate.py`。
- **C-874-8（`remaining` 的定義）**：
  - 情境：假 Drive 全部失敗；state 裡有 `outbox/U1`、`.done-U2`、`.tmp-U3`（F1）、垃圾桶佇列 `U4`、`pending/U1.json`（重複）、`pending/U5.json`（持鎖中）、`outbox/.bad/U6`、`pending/.bad/U7.json`、`outbox/.bad/manual-copy`（非 ULID 名字），以及垃圾桶佇列裡的非 ULID 雜檔 `x.tmp`。
  - 預期：`remaining == 8`（`x.tmp` 不算，`manual-copy` 要算）；收尾之後 `.old-`／`.done-` 的名字都沒有被改。
  - 改壞點：用 `waiting_ulids`、不取聯集、不數 `.bad`、垃圾桶佇列不過濾、`.bad` 被 ULID 過濾（低-6）。
- **C-874-9（⇔ 與 owner-mismatch）**：
  - (a) state 空、`drain.run` 被 monkeypatch 成直接丟 `DeadlineExceeded`：exit 0，`remaining` 0。這格允許替換 `drain.run`：測的是收尾的規則，不是 drain 本身。
  - (b) 假 Drive 的 md5 不符，留下 1 筆：exit 3。
  - (c) 有一筆持鎖中的 `pending/U.json`：exit 3。
  - (d) `publish.OWNER_MISMATCH` 非空（假裝背景上傳器屬於別的 owner），但全部送完：exit 0，不是 7（中-6）。
  - (e) drain 途中把一筆壞條目搬進 `.bad`：exit 3，`remaining ≥ 1`（中-1）。
  - 改壞點：收尾不套 ⇔；收尾放在 `_owner_mismatch_exit` 之前；不數 `.bad`。
- **C-874-10（stdout 恰一行）**：
  - 補存中斷接續的情境：stdout 只有那一行。
  - TERM 落在 drain 進行中：143，stdout 一行。
  - TERM 落在收尾裡（monkeypatch `drain.remaining`，在裡面對自己送 `os.kill(os.getpid(), SIGTERM)`）：stdout 恰好一行，結束碼照 ⇔ 規則。
  - 改壞點：不轉向 stdout；`_terminate_push` 不看 `finishing`。
- **C-874-11（`null`）**：`AGORA_STATE_DIR` 指到不存在的路徑：exit 2、`{"remaining": null}`、rclone 0 次、那個路徑之後仍不存在。
- **C-874-12（垃圾桶與補存）**：垃圾桶佇列一筆，加上一筆沒有人持鎖的 pending：都送完，exit 0。
- **C-874-13（capabilities 與既有測試的登記）**：`cli.push_all_flag is True`、`version >= 19`，`_version_guard` 照過；`CLI_CAPS` 與 `test_remote_stop_sites_744.py` 依 §3.4 改（前者是中-3，後者是 REVIEW-874-2 中-1），計數仍是精確值，新站點有一列實跑。
- **C-874-14（README）**：寫出指令、§3.3 的表（含 7 要讀 `code`、13 沒有 marker、exit 0 不看 stderr marker、11／12 時可能有不會自己好的項目）、stdout 契約（含 id 寫在 `--all` 後面時是 argparse 的 exit 2）、`.bad` 會計入、§7.2 的要求與順序、R-1、R-2。審查時逐項對照。

v1 的 C-874-13（背景上傳器不變）與 C-874-14（push 不帶 `--all` 不變）已刪除：它們只是「CI 綠」，不是新契約，見 §12。

## 11. 測試策略

- 新增 `tests/unit/test_push_all_874.py`，第一行 `import _guard`。
  - 契約 1～7、10～12 從 CLI 層打 `cli.main([...])`。
  - 契約 8、9 可以直接打 `drain.unsent`／`drain.exit_after`，或打 CLI。
- 替身只用假 rclone 和真的 flock。唯一例外是 C-874-9 (a)、C-874-10 第三格，可以 monkeypatch `drain.run`／`drain.remaining`。
- 租約測試沿用 `_lease_gate.py`；限流測試用 `backoff` 的公開 API。
- 驗收門檻由 PM 定。

## 12. PR 切分

- **一個 PR**（d）：src、README、測試、capabilities。
  - PR 描述要列出必須修改的既有測試，並各附上不改時的紅燈輸出（§3.4）：
    - `test_import_session_826.py` 的 `CLI_CAPS` 加 `push_all_flag`；
    - `test_remote_stop_sites_744.py`：站點改名 1、新增站點 1、計數 53→54、32→33、`by_module` 加 `drain.py`、列改名 1、新增列 1。
  - 除此之外的既有測試一律不改。如果非改不可，實作者要先回報 PM。
  - 推論：MyCodeQuality 的 Q1 檢查對超過 1000 行的檔案會擋 PR（`.github/workflows/quality.yml` 的註解），`cli.py` 早就超過了，所以本 PR 可能需要架構師審過之後加上 `quality:arch-ok` label。`drain.py` 是新檔，約 60 行。
- 總圖與決策清單已經隨本設計更新；合併後由架構師把 D-874-1～3 改成「已實作」。
- **MLP 的 pin**：要包含實作 PR 的 merge commit（目前還沒有；main 1677652a 沒有 `--all`），並以 `cli.push_all_flag` 判斷能不能用。

## 13. G4 追問（MLP PM 12-19 19:25Z）

### 13.1 Q-G4-5：只搬 cache、不帶 state 時，cache 裡的本機獨有項目與下一次 sync

**結論**：只有在 drain 回 0 之後才可以搬 cache。如果 drain 沒有回 0 就只搬 cache，「Drive 上已經有的 session 的未送更新」會在新容器第一次完整 sync 時，**被雲端的舊版靜默蓋掉**。#610 擋不住這種情況，因為它認定的「還在送」全部來自 state。新建、還沒上傳過的 session 不會丟，但會被標成「雲端沒有」。非作者審查用探針 A／B 實跑確認過（`REVIEW-874.md` §四）。

#### cache 裡有什麼、哪些不經 outbox

讀碼：`Paths`（`store.py:155-164`）。

| cache 裡的項目 | 是不是本機獨有 | 不帶 state 時，新容器怎麼處理 |
|---|---|---|
| `sessions/<U>/session.md`＋raw（`remember` 會連 raw 一起放進 mirror，`store.py:1820`） | 只有在對應的 outbox 條目還沒送出時才是 | 見下面情況 A、B |
| `index.sqlite` 的 `sessions` 列（md5 是本機版本） | 同上 | 就是下面情況 A 的 `before` |
| `index.sqlite` 的 `cloud_missing` 列 | 不是，只是標記 | 照舊：雲端又出現時取消標記（`store.py:4704`） |
| `pending-index/<U>`（`store.py:1850-1853`） | 標記本身不是；它指向的 mirror 版本可能是 | `index_pending` 會用 mirror 的版本補進索引（`store.py:1856-1880`），之後走第一列的路徑 |
| `download-staging/`、`reading/` | 不是 | 照舊 |

只存在 state 裡、會和 state 一起丟掉的：`outbox/`（含殘骸）、`trash-queue/`、`pending/`、`outbox/.bad`、`pending/.bad`、`lease-seen/`、`unfinished.json`、`last-sync`。drain 的 `remaining` 會把前五項都算進去（§3.2）。

**raw 分段**：mirror 裡只有 `remember` 放進來的 raw。上傳時是從 outbox 條目切段（`_build_batch`），不是從 mirror 切。

#### 情況 A：更新既有 session，`.update` 條目沒送出

1. `_sync_round`：`before = index.known()` 是本機版本；因為 outbox 不在，`guard = waiting_ulids(paths)` 是空的（`store.py:4564-4565`）。
2. Drive 的 md5 和 `before` 不同，所以這個 session 進了 `changed`（`store.py:4594-4623`）。
3. `drive.download` 用 `os.replace` 覆蓋 mirror（`store.py:4645-4647`、`1066-1077`；`download_many` 在 `:4631`，結果相同）。
4. `_local_ahead` 回 False（`store.py:4485-4495`）。
5. `index.put` 寫入雲端版本（`store.py:4683`）。本機版本就這樣沒了，**沒有任何訊息**。
6. #824 的 `refresh_one` 也一樣：`local_write_pending` 只看 outbox／垃圾桶佇列（都在 state）和 `pending-index`（`store.py:2391-2395`），所以會把雲端版本覆蓋上去（`store.py:2515-2516`）。

#610 不保護這種情況：它的前提是「還沒確認的寫入一定在 outbox 裡」（D-43；`store.py:1793-1801`）。

#### 情況 B：新建、Drive 從沒有過的 session

- 不會被覆蓋。但它會成為缺失候選，經 `_confirm_missing` 被標成雲端沒有（`store.py:4701-4705`）；mirror 保留（`store.py:4513-4515`）。
- 救法：`push session <U> --not-exist-upload`。誤用 `pull --not-exist-delete` 會真的刪掉。
- 前提：Drive 上有 `sessions/`。整個 `sessions/` 都不存在時，這一輪不會標記（審查事實表 9）。

#### 情況 C：本機刪除還沒送到 Drive

- 垃圾桶佇列丟了，被刪的 session 會被下一次 sync 下載回來：刪除被撤銷，但不是資料遺失。

#### 情況 D：`.bad`（v1.1 補）

- `.bad` 只在 state 裡，裡面可能是唯一的副本。不帶 state 就是直接丟掉，而且 cache 裡沒有任何一處記得它。v1.1 的 `remaining` 會算進去，所以 drain 會回 3，擋住刪容器（中-1）。

#### 建議（給 MLP）

1. drain 回 0 之後才搬 cache、stop。非 0 就**不刪舊容器**，交給人處理。把 state 的一部分也帶過去，和 `ARCH-835-g4.md` 的結論相反，而且沒有驗過，不建議。
2. agora 不改 sync：沒有 outbox，就分不出是本機較新還是雲端較新（判斷需要的 `base_md5` 在 state 裡）。之後如果要補，另開 d 單。

### 13.2 Q-G4-6：`docker exec` 不帶 `AGORA_LEASE_HOST`／`AGORA_LEASE_OWNER`

見 §7。結論：

- 沒有租約的 session：一定正確（`lease.py:220-221`）。
- 他人的有效租約：7 `occupied`，條目留在原處（`lease.py:477-478`）。
- 已過期的租約：drain 以錯的身分接管（`lease.py:479-484`），新容器之後約 690 秒內會 `occupied`。
- 沒有任何身分：8（`lease.py:497-498`）。
- 條目本身不記錄身分（`store.py:2154-2156`）。
- 所以呼叫方要帶和 sidecar 相同的變數，並用 worker 使用者執行（D-874-3）。
