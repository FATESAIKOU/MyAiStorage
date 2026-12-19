# #874 把本機還沒送到 Drive 的全部推完：`agora push session --all`（設計 v1）

- 工單：MyAiStorage#874（d；新公開介面，架構師必經）。需求來源：MLP#2913 設計 §3.4 的 D-A1（G4：同一台 worker 重建時，stop 舊容器之前先把它的 outbox 送完）。
- 模式：**作者模式**（架構師 claude-opus-5-5 親寫，2026-12-19）。核准要等非作者審查者照下面的「架構清單」（§2～§8）審過。
- 標示：「讀碼」附 `path:line`（main 1677652a）；「推論」是讀碼推出、沒跑過；「未驗」是沒有證據。契約 C-874-n、決定 D-874-n 是本單自己的編號。

## 0. 一頁摘要

- **介面**：`agora push session --all`。不新增子指令，沿用 push 的前置（補存中斷的接續、`AGORA_PUSH_DEADLINE_SECONDS`、SIGTERM、11／12 的 marker）。`--all` 不能和 id 或 `--not-exist-upload` 一起用。
- **做什麼**：照 push 的方式**等**上傳鎖（不是 `background.run` 那種拿不到就走），拿到之後跑和背景上傳器**同一段**迴圈（`restore_done` 全部 → 反覆 `push_outbox` 整批＋垃圾桶佇列，直到空了或沒有進展）。
- **stdout**：只要 argparse 認得這行指令，stdout 就**恰好一行** `{"remaining": n}`（成功也印、`n` 是 0）。`n` 是還沒到 Drive 的 session 數（outbox、待移垃圾桶、待補存的接續三者的 ULID 聯集）；state 目錄不存在或讀不了時是 `null`。
- **exit**：`0 ⇔ remaining == 0`（只有 exit 1 的輸入錯例外）。剩下的時候：11 期限、12 限流、13 離線、8／7 租約、2 其他錯誤、3 還留在 outbox。
- **capabilities**：`cli.push_all_flag: true`，`capabilities.version` 18→19（測試只能寫 `>=`）。
- **租約（MLP 的另問）**：outbox 條目**沒有**記錄 owner／host，只記 `kind` 與 `base_md5`。要不要比 owner 看的是**送出那個行程**的 `AGORA_LEASE_OWNER`／`AGORA_LEASE_HOST`。沒有租約的 session 不比身分，怎麼推都對。Drive 上有租約的 session：身分和持有者不同時，若租約還有效就 7 `occupied`、條目留著；若已過期超過 90 秒，drain 會用**錯的身分接管租約**再送出，新容器的 sidecar 之後約 11.5 分鐘會撞 `occupied`。所以 `docker exec` 一定要用 worker 使用者，也一定要帶和 sidecar 同樣的 `AGORA_LEASE_OWNER`、`AGORA_LEASE_HOST`（以及 sidecar 設的 `AGORA_*` 路徑變數）。這條寫進 README，程式不做偵測（D-874-3）。
- **規模**：一個 PR；src 約 85 行（cli 45、background 淨 10、cache 15、store 10、fingerprint 2），README 約 15 行，測試約 250～300 行。

## 1. 現況（讀碼）

### 1.1 `agora push` 只推指定的 id

- `cmd_push` → `_pull_or_push`（`src/agora/cli.py:3684-3703`），沒給 id 時 `_ids_of` 丟 `InputError`（`cli.py:3720`；主 spec `openspec/specs/session-sync/spec.md:8` 的「不給 id 時 MUST 報錯」）。
- `cache.push`（`src/agora/cache.py:323`）：先在期限內**不阻塞地重試**拿上傳鎖（`cache.py:356-369`），再 `store.restore_done(paths, selected)`、`store.push_outbox(drive, paths, selected=selected)`（`cache.py:371-373`），之後對每個 id 做鏡像 push。`selected` 是給的 id，所以 outbox 裡其他 id 不會動（D-777-1）。
- `--not-exist-upload`（`cli.py:3963`）只管「雲端沒有就把它傳回去」，與全推無關。
- 期限：`_prepare_deadlines` 對 push 取 `AGORA_PUSH_DEADLINE_SECONDS`（預設 240，`src/agora/deadline.py:16-17`），壞值是 exit 1；`_main` 對 push 裝 `_terminate_push`（SIGTERM → 143），並在前置跑 `recover_pending(..., strict_deadline=True)` 補存中斷的接續（`cli.py:4249-4270`）；`RemoteStop` 由 `remote_exit.emit` 轉成 11／12，op 是 `push`（`cli.py:4298-4315`）。
- 離線**不是** 13：`cache.push` 對離線的 id 印 `agora-remote-offline agora:<ULID> rc=<n>`，但 exit 是 2（README:213）。

### 1.2 現成的「全部推」：背景上傳器

- `store.push_outbox(drive, paths, selected=None)`（`src/agora/store.py:3953`）→ `upload_batch`（`store.py:3447`）：`selected=None` 就是整批。每個 id 寫一行 `publish-results.jsonl`（#729），還在等的 id 的失敗種類寫進 `outbox-errors.json`（`publish_results.py:182-200`，`at = int(store.now())`）。
- `background.run(paths, deadline=)`（`src/agora/background.py:173-230`）：**不阻塞地**拿鎖，拿不到就印「已經有一個上傳在跑，交給它」並回 0（`background.py:194-199`）；拿到之後 `restore_done(paths)`（全部，`background.py:204`），然後反覆「`push_outbox` 整批 → `process_trash_queue`」，直到 `_waiting` 空了或和上一輪相同（沒有進展），遇到限流窗就停（`_stop_if_limited`，`background.py:119`）。期限用完時 `DeadlineExceeded` 往外丟，鎖在 `finally` 放掉。
- `background.start`（`background.py:262`）：預設起一個脫離的子行程；`AGORA_UPLOAD=inline` 時在前景跑 `run`。`store.kick_uploader`（`store.py:4342`）只是「有東西就 `start`」。
- **不能直接拿來當 drain**：`run` 拿不到鎖就回 0，呼叫方分不出是「送完了」還是「別人在送」；`start` 預設是脫離的子行程，不會等它送完。

### 1.3 狀態與計數

- `agora outbox status --json`（`src/agora/outbox_status.py:170` `snapshot`、`:259` `main`）：唯讀、不連網、不取鎖，`entries` 來自 `store.outbox_folders`（`store.py:1757`，含 `.old-`／`.done-`／`.tmp-` 三種殘骸，**不改名**）。這裡**不數**垃圾桶佇列和 `pending/`。
- `store.waiting_ulids`（`store.py:1793`）＝「還沒被 Drive 確認」的定義，但它經 `outbox_ulids` 會把 `.old-` 改名回去（`store.py:1740-1754`），不是唯讀的。
- 都放在 state：`outbox`、`pending`、`trash-queue`（`store.py:156-158`）。G4 只搬 cache（`ARCH-835-g4.md`），所以這三者在容器重建時**都會丟**。

### 1.4 capabilities

- `fingerprint.CAPABILITIES_PAYLOAD`（`src/agora/fingerprint.py:19-63`），`version` 是 18（`fingerprint.py:22`）；`cli` 已有 `deadline_exit_code` 11、`rate_limited_exit_code` 12、`remote_offline_exit_code` 13。測試不得用 `==` 釘 version（`tests/unit/_version_guard.py`）。

## 2. 模組切割

| 模組 | 新增／改動 | 職責 | 不做 |
|---|---|---|---|
| `cli.py` | `--all` 旗標與檢查；`cmd_push` 在 `--all` 時改呼叫 `_drain`；`main()` 的 drain 收尾（算 remaining、印 stdout 一行、套用 ⇔） | 指令介面、結束碼、stdout 契約 | 不碰鎖、不碰 Drive |
| `cache.py` | `drain(paths, *, deadline)`；把 `push` 裡等鎖的迴圈抽成 `_wait_upload_lock(paths, drive, deadline)`，兩邊共用 | 前景送出：等鎖、交給上傳迴圈 | 不判結束碼 |
| `background.py` | 把 `run` 持鎖後的那一段抽成 `work_held(paths, lock, *, notices, deadline) -> Hold | None`；`run` 改呼叫它（行為不變）；`_stop_if_limited` 改成回 `Hold | None`（真假值與現在相同） | 「持鎖時把 outbox 和垃圾桶推到空、或推不動為止」的唯一實作 | 不等鎖（等鎖的是 `cache`） |
| `store.py` | `unsent_ulids(paths) -> set[str]` | 唯讀地數 outbox（`outbox_folders`）∪ `queued_for_trash` ∪ `pending/*.json` 的檔名主幹 | 不改名、不修復、不取鎖 |
| `fingerprint.py` | `cli.push_all_flag: True`，version 19 | 能力宣告 | — |
| README | `push session --all` 一節 | 呼叫方要知道的事（含身分） | — |

## 3. 介面

### 3.1 指令

```
agora push session --all
```

- **輸入檢查**（都在任何 IO 之前；exit 1；不呼叫 rclone）：
  - `--all` 搭配 push 以外的動作：exit 1，`[agora] <動作> 不吃 --all（只有 push 吃）`；這種情況**不是** drain，stdout 是空的。
  - `push --all` 又給了 id、帶了 `--not-exist-upload`、型態不是 `session`，或 `AGORA_PUSH_DEADLINE_SECONDS` 的值不合法：exit 1，stdout 照 §3.2 印一行。
- **流程**：
  1. 解析完旗標後，只要是 `push --all`，就先記下 drain 的 `paths`；`sys.stdout` 從這裡開始導到 stderr（收尾那一行寫到原本的 stdout）。
  2. `paths.state` 不是目錄時，印 `[agora] state 目錄不存在：<路徑>（push --all 不建立它；確認 HOME／AGORA_STATE_DIR 與寫入者相同）`，回 2，**不建立任何目錄**。
  3. 走 push 原有的前置：SIGTERM 處理、期限、`recover_pending`（補存沒人持鎖的接續；有人持鎖的跳過）。
  4. `cache.drain`：建 `Drive(paths, deadline=deadline)` → `_wait_upload_lock`（與 push 同一段：每 0.2 秒試一次，每 10 秒說一次還在等，期限到了就丟 `DeadlineExceeded`、帶 `holder`）→ `background.work_held(paths, held, notices=False, deadline=deadline)` → `finally` 放鎖。
  5. `work_held` 回了 `Hold`（被限流擋下）→ `_drain` 丟 `store.RateLimited(hold)`，由 `_main` 轉成 12。上傳路徑丟出非 `RemoteStop` 的 `StoreError` 時，`_drain` 接住、印 `[agora] <訊息>`，再照第 6 步分類。
  6. 分類（只看 `left = store.unsent_ulids(paths)`）：空的 → 0；`left` 裡有 id 在 `outbox-errors.json` 的種類是 `offline`，而且 `at >= since`（`since = int(store.now())`，在第 4 步之前取）→ 13；`publish.REFUSED` 有 `left` 裡的 id → `_lease_exit(left)`（8 優先於 7，印 marker 與 JSON 行）；第 5 步接過錯誤 → 2；其他 → 3。
- **收尾**（`main()` 唯一的一處；`_main` 的每一種結束都會經過，包括例外、`PushTerminated`、輸入錯）：`n = remaining(paths)`（見 §3.2），把 `{"remaining": n}` 寫到原本的 stdout，然後：
  - `n == 0` 且 `rc != 1` → 回 0；
  - `n` 是正數且 `rc == 0` → 回 3；
  - `n` 是 `null` 且 `rc == 0` → 回 2；
  - 其他情況回 `rc` 原值。
- 不起脫離的上傳器（第 3 步補存時 `_save` 照舊可能 `background.start`，這時 drain 會在第 4 步等它放鎖）；不做鏡像 push；不做 `--not-exist-upload`；不放租約。

### 3.2 stdout 契約

- 只要 argparse 認得這行指令，而且是 `push --all`，stdout 就**恰好一行**：`{"remaining": <n>}\n`，用 `json.dumps` 輸出，物件**只有** `remaining` 一個鍵（之後只會往後加鍵、不改名）。
- `n` 是 `len(store.unsent_ulids(paths))`，也就是 ULID 的聯集，同一個 session 不重複計：
  - `outbox_folders(paths)` 的鍵（`outbox/<ULID>`，以及 `.old-`／`.done-`／`.tmp-` 三種殘骸）；
  - `queued_for_trash(paths)`（本機刪了、還沒移到 Drive 垃圾桶）；
  - `pending/*.json` 的檔名主幹（中斷的接續還沒補存）。
- **不數** `outbox/.bad`、`pending/.bad`：那些是壞檔，送不出去。前置照舊會在 stderr 說它們在哪（`cli.py` 的 `bad_count` 那一行）。
- `n` 是 `null` 的情況：`paths.state` 不是目錄，或讀上面三處時任一處丟 `OSError`。
- argparse 自己判的用法錯（exit 2，例如不認得的旗標）時 stdout 是空的。呼叫方應該把「stdout 空」當成 `null`。

### 3.3 結束碼

| exit | 何時 | stdout `remaining` |
|---|---|---|
| 0 | 全部送完 | 0 |
| 1 | 輸入錯（§3.1 的檢查），drain 沒跑 | 照實數，可能是 0 |
| 2 | state 目錄不存在／讀不了、上傳路徑的其他錯誤、非預期例外 | 正數或 `null` |
| 3 | 還留在 outbox（推不動、有人持鎖的接續、舊格式條目等） | 正數 |
| 7／8 | 剩下的 id 有被租約拒絕的（`agora-lease-conflict`／`agora-lease-unverified` 加 JSON 行，與 push 同一個 `_lease_exit`） | 正數 |
| 11 | `AGORA_PUSH_DEADLINE_SECONDS` 用完（含等鎖、補存；marker `agora-deadline push budget_seconds=<N> elapsed_seconds=<N>`） | 正數 |
| 12 | 限流窗擋下（marker `agora-rate-limited push next=<UTC> retry_after_seconds=<N>`，每個行程一行） | 正數 |
| 13 | 這次 drain 的上傳批次記到 `offline` | 正數 |
| 143 | SIGTERM | 正數（送完才被殺的話是 0，這時回 0） |

`0 ⇔ remaining == 0`：除了 exit 1，全部成立（收尾那一步強制）。exit 1 時 drain 沒有跑，所以 `remaining` 只是照實報。

### 3.4 capabilities

- `capabilities_payload()["cli"]["push_all_flag"] = True`，`capabilities.version` 18→19。合併時如果別的 PR 已經升過版，就取下一號。
- MLP 應該**以欄位存在與否**判斷能不能用，不要比對 version（#826 C-13 的慣例）。

### 3.5 相容性

- 不帶 `--all` 的 `push`、其他指令、背景上傳器：行為和輸出都不變（C-874-13、C-874-14）。
- D-777-1（前景 push 只推指定的 id）不變。`--all` 是明示的全推，見 D-874-1。

## 4. 依賴方向

- 新邊：`cache → background`，用 lazy import（`background` 頂層 import `store`；`cache` 頂層也只 import `store`，不會成環，但沿用 `store.kick_uploader` 的 lazy 寫法）。
- 既有的邊照舊用：`cli → cache`（lazy）、`cli → publish`、`cli → remote_exit`、`cli → outbox_errors`（新的直接 import；`outbox_errors` 是只依賴標準庫的葉模組）、`background → store`。
- 不新增環；`background` 不 import `cache`／`cli`。總圖的 #777 一節補上這條呼叫鏈。

## 5. SOLID 與這一層的檢查

- **S**：送出迴圈只有一份（`background.work_held`），背景上傳器和 drain 共用；等鎖只有一份（`cache._wait_upload_lock`），push 和 drain 共用；結束碼與 stdout 只在 `cli`。✔
- **O**：push 的 id 路徑不改，`--all` 是另一條分支；`capabilities` 只加鍵。✔
- **L**：`_stop_if_limited` 從 `bool` 改成回 `Hold | None`，它在 `run` 裡的真假值用法不變。✔
- **I**：`unsent_ulids` 只回 `set[str]`，呼叫方要的只有數量和 id。✔
- **D**：`cli` 不碰鎖與 Drive；`cache` 不判結束碼；`store` 不知道 drain。✔
- 已知的不對稱：`work_held` 的 `lock` 參數是 `_UploadLock`，`run` 傳的是 `hold_upload_lock` 的回傳值，型別相同；`notices=False` 時不呼叫 `_give_way_to_reads`、不 `roll_if_large`（這兩件事只有脫離的上傳器做，和現在相同）。

## 6. 精簡（arch v5 階梯）

- **砍了什麼**：
  - 沒有新子指令 `agora outbox drain`：`outbox` 的入口在前置之前（`cli.py:4148-4150`），要自己重做期限、補存、SIGTERM 和 11／12 的對應。
  - 沒有「以條目記錄的 owner 推」：條目沒有記 owner，硬要做就是冒用身分（D-874-3）。
  - 沒有身分偵測或警告：MLP 的部署要求已在 #728 寫明，README 再點一次就夠。
  - 沒有新 marker、新狀態檔、新環境變數；也沒有 `--all` 專用的期限。
- **重用什麼**：`cache.push` 的等鎖迴圈（`cache.py:356-369`）、`background.run` 的持鎖迴圈（`background.py:200-225`）、`store.outbox_folders`／`queued_for_trash`、`publish.REFUSED`＋`cli._lease_exit`、`outbox_errors.read`、`remote_exit.emit`、`_main` 的前置。
- **估計行數**：src 約 85（cli 約 45、background 淨約 10、cache 約 15、store 約 10、fingerprint 2）；README 約 15；測試約 250～300。
- **更小的案（零程式）**：MLP 自己跑 `agora outbox status --json` 取得 id，再 `agora push session <全部 id>`，最後再跑一次 status 數剩下的。**沒選**，理由：(1) 垃圾桶佇列不會被處理，本機刪掉的 session 在新容器會「復活」；(2) 兩個指令之間有競態；(3) 超過 16 個 id 時 push 改走整庫列表（`cache._can_skip_listing`）；(4) MLP 要的就是單一指令、`{"remaining": n}` 和 capability。
- **再小一點的案**：只分 0／3／11／12，不做 13 與 7／8，可以省約 15 行。**沒選**：13 是 MLP 指名要的；7 正是 §7 身分設錯時會出現的訊號，MLP 要靠它分辨「重試沒用，要修部署」。

## 7. 租約：`docker exec` 不帶 sidecar 的身分變數時對不對（MLP 的另問）

### 7.1 讀碼結論

1. **條目沒有記 owner／host**：`.update` 標記只有 `{"version", "kind", "base_md5"}`（`store.py:2154-2156`）。所以問題「舊容器的 outbox 項是以哪個 owner／host stage 的」答案是：**沒有記**，也不需要記。
2. **送出時的身分是送出那個行程的**：`lease.owner_id()`＝非空的 `AGORA_LEASE_OWNER`，否則用 `ANGAREION_IDENTITY`；`lease.host_id()`＝非空的 `AGORA_LEASE_HOST`，否則用 `socket.gethostname()`（`lease.py:60-80`）。兩者都是非空就用，不合法也不退回。
3. **沒有租約的 session 不比身分**：Drive 上沒有 `lease.json`、本機也沒有 `lease-seen` 記號時，`lease._look` 直接回「不受管」（`lease.py:220-221`），`publish.refuse` 不擋（`publish.py:65-96`）。這種情況下不論身分，推送都對。
4. **Drive 上有租約的 session**：`lease.gate` → `Leases.acquire_all` → `_plan_acquire`（`lease.py:465-484`）：
   - 身分相同、租約未過期 → 沿用，再照 `base_check` 比基底（`publish.py:91`）。
   - 身分不同、還沒過期超過 90 秒的寬限 → **`occupied`（7）**，條目留在 outbox（`lease.py:477-478`）。
   - 已過期超過寬限 → **接管**：寫一份新的 `lease.json`，`owner_id`／`host` 是送出者的身分，TTL 600 秒（`lease.py:479-484`），等 30 秒的 settle 之後再送。
   - 沒有身分（兩個 owner 變數都沒設）→ `unverified`（8）（`lease.py:497-498`）。
5. **`stale-base` 與身分無關**：只比 `.update` 的 `base_md5` 與 Drive 上 `session.md` 的 md5（`lease.base_check`，`lease.py:279-285`）。基底已經舊了的條目，用哪個身分送都是 7。

### 7.2 結論與建議

- **身分不對時**：有效租約 → 7、條目留著，`remaining > 0`，MLP 看得到、不會丟資料。過期租約 → drain 用**錯的身分**接管並送出，資料到了 Drive，但留下一份別人的租約。新容器的 sidecar（推論：同一台 worker 用同一組 owner／host）之後約 600＋90 秒內會撞 `occupied`。
- **建議（D-874-3）**：呼叫方要讓 drain 的身分和寫入這個 state 目錄的 sidecar 相同：
  - `docker exec -u <worker 使用者>`，並帶和 agent 相同的 `HOME`；sidecar 若有設 `AGORA_STATE_DIR`／`AGORA_CACHE_DIR`／`AGORA_CONFIG`，也要一起帶，不然 drain 看的是另一個 state（狀態目錄不存在時是 exit 2、`null`，§3.1 第 2 步；但另一個**存在的**空 state 會回 0，程式分不出來）。
  - `-e AGORA_LEASE_OWNER=<sidecar 用的值> -e AGORA_LEASE_HOST=<sidecar 用的 machine_name()>`。
  - 前提（#728 既有的部署要求，`docs/design-notes/728-lease-owner-env.md:133`）：同一個 state 目錄的所有寫者都用**同一組** `(owner, host)`。如果 sidecar 是每個 agent 各用一個 owner，一次 drain 只能有一個身分，其他 owner 的有效租約一定會 7。這種情況**未驗**，要 MLP 確認 sidecar 實際怎麼設。
  - 順序：先 sidecar close 所有 agent（讓 `continue` 做完最後寫回、放掉 pending 的鎖），再 drain，最後 stop。還有 agent 在跑時，它的 pending 會被算進 `remaining`、exit 3。
- **不採用的做法**：「drain 以條目記錄的 owner 推」——條目沒有這個欄位；就算補上，也是從本機檔案取得身分去通過租約檢查，等於沒有檢查。

### 7.3 未驗

- 容器的環境裡有沒有 `ANGAREION_IDENTITY`；`docker exec` 預設的使用者與 `HOME`；sidecar 實際設的 `AGORA_LEASE_OWNER`／`AGORA_LEASE_HOST`／`AGORA_*` 路徑變數（本單不讀 MLP repo）。
- 重建後新容器的 `AGORA_LEASE_HOST` 是否不變（只影響接管之後的租約，不影響 drain 本身）。
- worker 上還有沒有舊格式（legacy）的 outbox 條目。有的話它們永遠送不出去（`store.py` 的 `_upload_batch` 對 legacy 直接留下），drain 會一直回 3。
- 真 Drive 上 240 秒夠不夠（等鎖＋補存＋整批＋租約 settle 30 秒）。

## 8. 被捨棄的方案

| 方案 | 捨棄理由 |
|---|---|
| `agora outbox drain`（新子指令，走 `outbox` 入口） | 在前置之前分派，期限、補存、SIGTERM、11／12 都要重做，程式碼較多（§6） |
| `--all` 直接呼叫 `background.run(paths, deadline=)` | 拿不到鎖時回 0，exit 0 卻還有東西沒送，違反 ⇔ |
| `--all` 走 `background.start` 並等子行程結束 | 多一個行程、等待方式和期限都要另寫，SIGTERM 收不乾淨 |
| `remaining` 只數 outbox（MLP 原話） | 垃圾桶佇列和中斷的接續也在 state 裡，重建時一樣會丟；只數 outbox 會讓 MLP 在仍有未送寫入時 stop（D-874-2） |
| `remaining` 用 `waiting_ulids` | 它會改名 `.old-`，不是唯讀；收尾時應該只讀 |
| 以條目記錄的 owner 推 | §7.2 |

## 9. 風險與未決

| # | 項目 | 誰決定 |
|---|---|---|
| Q-1 | `remaining` 包含垃圾桶佇列與中斷的接續（建議：包含，D-874-2） | MLP 確認語意；PM 定 |
| Q-2 | state 目錄不存在時回 2、`null`（建議：照做；代價是從沒跑過 agora 的容器也會拿到非 0） | PM（MLP 知會） |
| Q-3 | sidecar 對同一個 state 目錄是不是只用一組 `(owner, host)`（§7.2 的前提） | MLP 回答 |
| Q-4 | 主 spec `session-sync` 要不要補 `--all` 一句（歸檔時同步主 spec 是 PM 的收尾） | PM |
| R-1 | 舊格式條目讓 drain 永遠回 3（§7.3） | 已知限制；MLP 看到 3 時用 `agora outbox status --json` 查 |
| R-2 | 錯的 state 目錄如果存在而且是空的，會回 0（§7.2） | 已知限制；README 寫明 |

## 10. 給實作的介面契約

每條都要有測試。「改壞點」是指刻意改壞實作時這條測試必須轉紅。

- **C-874-1（輸入）**：(a) `push session --all agora:X` → exit 1、rclone 呼叫 0 次、stdout 一行 `{"remaining": <n>}`；(b) `push session --all --not-exist-upload` 同上；(c) `search session --all` → exit 1、stdout 空；(d) `AGORA_PUSH_DEADLINE_SECONDS=abc` → exit 1、rclone 0 次、stdout 一行。改壞點：拿掉 id 檢查。
- **C-874-2（全推）**：outbox 有 17 筆（超過 `DIRECTED_BATCH_MAX`），其中一筆是 `.done-<U>`、一筆是只剩 `.old-<U>` → 假 Drive 上 17 筆都有且 md5 相符；exit 0；stdout 正好是 `{"remaining": 0}\n`。改壞點：`selected=set()`、不呼叫 `restore_done`。
- **C-874-3（等鎖）**：測試持有 `upload.lock`、1 秒後放掉 → drain 等到鎖、exit 0。持有超過期限（`AGORA_PUSH_DEADLINE_SECONDS=2`）→ exit 11，stderr 有 `agora-deadline push budget_seconds=2 elapsed_seconds=`，`remaining` 等於筆數。改壞點：改成 `background.run` 那種「拿不到就回 0」。
- **C-874-4（期限）**：`FAKE_RCLONE_DELAY_MATCH`＋`FAKE_RCLONE_DELAY_SECONDS` 讓 copy 超過期限 → exit 11；條目都還在 outbox；`remaining` 等於筆數；鎖已放掉（之後 `hold_upload_lock` 拿得到）。
- **C-874-5（限流）**：寫入窗開著（以 `backoff` 寫 `rate-state.json`）→ exit 12；`agora-rate-limited push` 恰好一行；rclone 0 次；`remaining` 等於筆數。另一格：假 rclone 第一次 copy 回限流字樣 → 12。改壞點：`work_held` 不回 `Hold`、`_drain` 不丟 `RateLimited`（會變成 3）。
- **C-874-6（離線）**：`FAKE_RCLONE_FAIL`＋離線字樣（`FAIL_MESSAGE`／`FAIL_RC`）→ exit 13。非離線的失敗訊息 → 3。`outbox-errors.json` 裡只有一筆 `since` 之前的 `offline` 紀錄、這次是非離線失敗 → 3（不是 13）。改壞點：不比 `at >= since`。
- **C-874-7（租約）**：受管的 session（假 Drive 上的 `lease.json` 是 owner A、host H、還有效），用 `AGORA_LEASE_OWNER=B` drain → exit 7；stderr 有 `agora-lease-conflict agora:<U>` 和 JSON 行 `"code": "occupied"`；`remaining ≥ 1`。用 `AGORA_LEASE_OWNER=A`、`AGORA_LEASE_HOST=H` → exit 0，`lease.json` 的 owner 仍是 A。兩個 owner 變數都沒設 → 8。沒有租約的 session、兩個 owner 變數都沒設 → 0。（`AGORA_LEASE_SETTLE=0`；沿用 `tests/unit/_lease_gate.py`／假 rclone 的租約支援。）
- **C-874-8（`remaining` 的定義）**：假 Drive 全部失敗，state 裡有 outbox 的 `U1`、`.done-U2`、`.tmp-U3`（F1 形狀）、垃圾桶佇列 `U4`、`pending/U1.json`（和 outbox 重疊）、`pending/U5.json`（測試持鎖）、`outbox/.bad/U6` → `remaining == 5`；之後 `.old-`／`.done-` 的檔名不被收尾改動（收尾是唯讀的）。改壞點：用 `waiting_ulids`、不取聯集、把 `.bad` 也數進去。
- **C-874-9（⇔）**：(a) 送完之後才到期（最後一次 `check_deadline` 丟例外）→ exit 0、`remaining` 0；(b) `work_held` 正常回來但留了 1 筆（假 Drive md5 不符）→ exit 3；(c) 有人持鎖的 `pending/U.json` → exit 3、`remaining ≥ 1`。改壞點：收尾不套 ⇔。
- **C-874-10（stdout 恰一行）**：補存中斷接續的情境（前置會寫 stdout 的路徑）→ stdout 只有那一行；SIGTERM（沿用 #777 的 SIGTERM 測試做法）→ exit 143（還有剩時）、stdout 一行。改壞點：不轉向 stdout。
- **C-874-11（`null`）**：`AGORA_STATE_DIR` 指到不存在的路徑 → exit 2、stdout `{"remaining": null}`、rclone 0 次、該路徑之後仍不存在。
- **C-874-12（垃圾桶與補存）**：垃圾桶佇列一筆，加上一筆沒人持鎖的 pending → 假 Drive 上該資料夾已清掉，接續的新版本已上去；exit 0、`remaining` 0。
- **C-874-13（背景上傳器不變）**：現有的 `test_background*.py`、`test_backoff_uploader_744.py`、`test_outbox_status_744.py` 不改都通過；`run` 拿不到鎖時仍回 0 並印「交給它」。
- **C-874-14（push 不帶 `--all` 不變）**：現有的 `test_push_*.py` 不改都通過。
- **C-874-15（capabilities）**：`cli.push_all_flag is True`；`capabilities.version >= 19`；`_version_guard` 照過（不得用 `==`）。
- **C-874-16（README）**：寫出指令、§3.3 的表、stdout 契約、`.bad` 不數、§7.2 的身分／使用者／路徑變數要求與先後順序。審查時對照。

## 11. 測試策略

- 一個新檔 `tests/unit/test_push_all_874.py`（第一行 `import _guard`）。從 CLI 層打 `cli.main([...])`，搭配假 rclone（`AGORA_RCLONE` 包裝腳本）；`AGORA_UPLOAD=inline` 照 conftest 的設定。
- 不用 mock 取代 `work_held`／`_wait_upload_lock`：契約講的是指令的行為，替身只用到假 rclone 與真的 flock（測試自己開檔、自己持鎖）。
- 租約格沿用 `_lease_gate.py` 與 `test_fake_rclone_lease.py` 的假 Drive 租約支援，`AGORA_LEASE_SETTLE=0`。
- 限流格用 `backoff` 的公開 API 寫狀態，不手寫 JSON。
- 驗收門檻（全套 CI、覆蓋率）由 PM 定。

## 12. PR 切分

- **一個 PR**（d）：src＋README＋測試＋capabilities。總圖與決策清單已隨本設計更新，實作 PR 不用再改；合併後只要把 D-874-1～3 的狀態改成「已實作」（架構師做）。
- **MLP 的 pin**：要包含這個實作 PR 的 merge commit（目前還沒有；main 1677652a 沒有 `--all`）。MLP 以 `cli.push_all_flag` 判斷能不能用。

## 13. G4 追問（MLP PM 12-19 19:25Z）

### 13.1 Q-G4-5：只搬 cache、不帶 state 時，cache 裡的「本機獨有」項目與下一次 sync

**結論**：只有 drain 回 0 之後搬 cache 才安全。drain 沒有回 0 就只搬 cache 的話，「已存在 Drive 的 session 的未送更新」會在新容器第一次完整 sync 時被**雲端舊版蓋掉，而且沒有任何提示**。#610 的保護擋不到這種情況，因為它認的「還在送」全部來自 state。新建、還沒上傳過的 session 不會丟，但會被標成「雲端沒有」。

#### cache 裡有什麼、哪些不經 outbox

讀碼：`Paths`（`store.py:155-164`）。

| cache 裡的東西 | 本機獨有嗎 | 不帶 state 時新容器怎麼處理 |
|---|---|---|
| `sessions/<U>/session.md`＋raw（`remember` 連 raw 一起放進 mirror，`store.py:1820`） | 只有對應的 outbox 條目還沒送出時才是 | 見下面兩種情況 |
| `index.sqlite` 的 `sessions` 列（md5＝本機版本） | 同上 | 它就是下面所說的 `before` |
| `index.sqlite` 的 `cloud_missing` 列 | 不是（只是「雲端沒有」的標記） | 照舊：雲端又出現就取消標記（`store.py:4704`） |
| `pending-index/<U>`（`remember` 寫索引失敗時留下，`store.py:1850-1853`） | 標記本身不是資料；它指向的 mirror 版本才可能是 | `sync` 開頭的 `index_pending` 會用 **mirror 的版本**補進索引（`store.py:1856-1880`），之後走和第一列同樣的路 |
| `download-staging/`、`reading/` | 不是（下載暫存，以及 agent 全文的快取） | 照舊 |

只存在 state 裡、會跟 state 一起丟的：`outbox/`（包括 `.done-`／`.old-`／`.tmp-`）、`trash-queue/`、`pending/`（中斷的接續）、`outbox/.bad`、`pending/.bad`、`lease-seen/`、`unfinished.json`、`last-sync`（`store.py:156-158`）。

**raw 分段**：mirror 裡只有 `remember` 放進來的 raw，沒有其他不經 outbox 的分段。上傳是從 outbox 條目切段（`_build_batch`），不是從 mirror 切。

#### 情況 A：更新既有 session（Drive 有舊版，outbox 的 `.update` 條目沒送出）

1. 新容器的 `_sync_round`：`before = index.known()` 取到本機版本的 md5。`guard = waiting_ulids(paths)` 是**空的**，因為 outbox 不在（`store.py:4564-4565`）。
2. 列表裡 Drive 的 md5 和 `before` 不同，所以這個 session 進了 `changed`（`store.py:4594-4623`）。
3. `drive.download(ulid, "session.md", local)` 用 `os.replace` **直接覆蓋** mirror 的 `session.md`（`store.py:4645-4647`、`store.py:1066-1077`）；`download_many` 也一樣（`store.py:4631`）。
4. `_local_ahead` 回 False：它只在 `guard`／`waiting_ulids` 有這個 session、或這一輪裡索引列變過時才回 True（`store.py:4485-4495`），這三個條件都不成立。
5. `index.put` 寫入雲端版本（`store.py:4683`）。**本機版本就沒了，沒有任何訊息。**推論：舊版本的 raw 檔可能還留在 `sessions/<U>/`，要等下一次 `remember` 才會被清掉（`_stale_raw_files`），但 `session.md` 和索引列已經是雲端的版本，等於找不回來。
6. 寫回前置走的是另一條路（#824 的 `refresh_one`），結果一樣：`local_write_pending` 只看 outbox、垃圾桶佇列和 `pending-index`（`store.py:2391-2395`），前兩者在 state 裡，所以判為「雲端較新」，下載並 `os.replace`＋`index.put`（`store.py:2515-2516`）。

**#610 在「state 沒帶、outbox 空」時不保護**：它的設計前提是「還沒確認的寫入一定在 outbox」（D-43；`waiting_ulids` 是唯一的定義，`store.py:1793-1801`）。

#### 情況 B：新建、Drive 從來沒有的 session（沒有 `.update` 的條目）

- 它不在列表裡，所以不會被下載覆蓋。但它不在 `staged`／`guard` 裡，會成為缺失候選；`_confirm_missing` 做一次定向查，確認不在之後就 `add_missing`（`store.py:4701-4705`）。mirror 保留（T1 R6，`store.py:4513-4515`）。
- 結果：資料還在本機，但被標成「雲端沒有（別台機器刪掉了）」。`continue`／`edit` 會拒絕，並提示 `push --not-exist-upload` 或 `pull --not-exist-delete`（`store.cloud_lost`）。救法是 `agora push session <U> --not-exist-upload`；這時 `need_raw=True`，mirror 裡要有 raw，而 `remember` 有放。如果誤用了 `--not-exist-delete`，資料就真的刪掉了。

#### 情況 C：本機刪除還沒送到 Drive（`trash-queue`）

- `delete` 在前景就 `forget_local`（mirror 與索引列都清掉）並寫垃圾桶佇列（`cli.py:3245` 起）。佇列在 state，丟了之後 Drive 上還有這個 session，新容器下一次 sync 會把它**下載回來**（刪除被撤銷，不是資料遺失）。

#### 建議（給 MLP）

1. G4 的 delete 流程：`push session --all` 回 0（`remaining == 0`）才搬 cache、才 stop。非 0 時**不刪舊容器**，交給人處理。另一個選項是把 state 的 `outbox/`、`trash-queue/`、`pending/` 一起帶過去，但這和 `ARCH-835-g4.md`「state 一律不帶」的結論相反，**沒有驗過**，本單不建議。
2. agora 這邊沒有一個便宜的「本機比雲端新」判斷可以補救：不靠 outbox 的話，索引列的 md5 和雲端不同，分不出是本機較新還是雲端較新（需要基底；`.update` 的 `base_md5` 也在 state）。所以本單不改 sync。之後如果要補，另開 d（例如 drain 成功時在 cache 寫一個「已清空」戳記），現在不提。

### 13.2 Q-G4-6：`docker exec` 不帶 `AGORA_LEASE_HOST`／`AGORA_LEASE_OWNER`

見 §7。結論：

- 沒有租約的 session 一定正確，不比身分（`lease.py:220-221`）。
- Drive 上有租約的 session：身分不同時，租約還有效 → 7 `occupied`、條目留下（`lease.py:477-478`）；租約過期超過 90 秒 → drain 以錯的身分**接管**之後送出（`lease.py:479-484`），新容器的 sidecar 之後約 690 秒內會 `occupied`。
- 兩個 owner 變數都沒設 → 8（`lease.py:497-498`）。
- 條目本身沒有記 owner／host（`store.py:2154-2156`）。
- 所以呼叫方要帶和 sidecar 相同的 `AGORA_LEASE_OWNER`、`AGORA_LEASE_HOST`，使用 worker 使用者，並帶同樣的 `AGORA_*` 路徑變數（D-874-3）。
