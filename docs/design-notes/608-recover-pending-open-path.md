# #608：`agora continue` 的開啟路徑不做完整列表（recover_pending）

- 單：#608（「agora continue：recover_pending 在開啟路徑上仍會做完整列表（#602 J-2）」）。
- 設計由 Haiku 5.5 寫（核准者模式：架構師核准；本文件不自我核准）。
- 依據的程式現況：`pm/608-recover-pending` 分支、基底 `614f92e`。引用寫符號名與行號（行號以該基底為準）。
- 輸入：調查報告 `REPORT-608-investigate.md`（PM 已重跑 `tests/unit/test_recover_pending_608.py`，8 passed）；設計需求 N-1…N-6（PM 定）；一次範圍外的小驗證（見 1.4）。
- 寫法：讀碼能支持的寫成敘述；推論標「推論」；沒驗的標「沒驗到」。本文件沒改 `src/`、沒改測試。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版（本檔）。 |

## 1. 現況

### 1.1 呼叫點與順序

`recover_pending` 只有一個呼叫點，在 `main()` 裡，早於 `ACTIONS` 分派，對每個動作都跑：

```
src/agora/cli.py:3146
        recover_pending(paths, notice_only=args.no_sync)
```

`cmd_continue` 本身不呼叫它（`cli.py:2242` 起）。快路徑是 `cli.py:2291` 的 `store.seen_current(...)`：命中就不做 `_sync_for`、不做 `_refuse_if_gone`；沒命中走 `_sync_for`（`cli.py:302–310`）與 `_refuse_if_gone`（`cli.py:361–370`，含 `_lost_in_cloud`）。所以 **`recover_pending` 在命中與沒命中時都會先跑**，與快路徑無關。

### 1.2 `recover_pending` 的 Drive 成本（`cli.py:2014–2052`）

- 沒有 pending 目錄、拿不到 flock（`BlockingIOError`）、`--no-sync`（`notice_only`）、壞記錄隔離：不碰 Drive。
- 每個能拿到鎖的 pending 記錄：`_final_write`（`cli.py:2002`）→ `_collect_new`（agent 端）→ `_write_one(..., check_drive=True)`（`cli.py:2011`）。`_write_one` 第一件事是 `_write_target`（`cli.py:1429`），即使沒有新內容也一樣。
- `_write_target`（`cli.py:1320`）在目標已索引、`cloud_has` 為真時呼叫 `_lost_in_cloud`（`cli.py:1355`）。`_lost_in_cloud`（`cli.py:328–352`）在 `cli.py:344` 呼叫 `drive.list_sessions()`，即**一次完整遞迴列表**（`store.py:634–647`）。只有列表漏掉目標時才做單一查詢（`store._really_gone`，`store.py:1722`，內部是 `_directed_look`，`store.py:1631`）。
- 目標被判為不在了（`gone`）時，`cli.py:1362–1373` 呼叫 `store.sync(paths, kick=False, strict=True)`（`store.py:3217`），其列表在 `store.py:3257`。

### 1.3 量到的現況（調查報告，inline 上傳）

| 情境 | 完整列表 | 單一查詢 | 其他 Drive |
|---|---|---|---|
| (a) 沒有 pending | 0 | 1 | 0 |
| (b) 目標自己有 pending（1 筆） | 4 | 1 | 2 |
| (c1) 別的 session 有 pending（1 筆） | 4 | 1 | 2 |
| (c5) 別的 session 有 pending（5 筆） | 20 | 1 | 10 |
| (d)(e) 別的 session 在 outbox／trash | 0 | 1 | 0 |
| (f) 快路徑命中 ／ 沒命中 | 0 ／ 1 | 1 ／ 0 | 0 |

（c1 與 a 的差 = 補存 1 筆的成本：4 完整 + 2 其他。c5 = 5 × 那個成本，線性。）

其中每筆的 4 次完整列表，依堆疊追蹤，是：1 次來自 `_lost_in_cloud`（recover 自己的存在檢查）；3 次來自補存後的上傳（`background.start` → `run` → `push_outbox`（`store.py:2738`）→ `upload_batch`（`store.py:2218`）→ `_listing_with_md5`（`store.py:1576`）→ `list_sessions_with_ids`）；另有 2 次 `copy`。上傳那 3 次只在 inline 模式下會落在前景（見 1.5）。

### 1.4 一個現況的正確性問題（N-2 相關，已用暫存測試驗證，測完已刪）

目標自己的 pending 補存**失敗**時，`continue` 仍會開 agent，而且會覆寫那筆舊記錄：

- `recover_pending` 的 `except`（`cli.py:2051–2053`）把例外印成「補存 … 失敗，下次再試」，然後照常往下；`_final_write` 回 `pending_kept`（`cli.py:2054`）時也一樣不刪、不擋。
- 之後 `cmd_continue` 只檢查 `store.continuing(...)`（`cli.py:2302–2308`，看的是 flock）。未上鎖的舊記錄不算「正在續」，所以不擋。
- `_write_pending`（`cli.py:1004` 起）以 `os.rename(tmp, path)`（`cli.py:1038`）直接蓋過同名的舊記錄，不檢查它是否存在。

實測（暫存測試，`_final_write` 只第一次失敗）：`code 0`、`env.launched` 為 1（agent 已啟動）、結束後 pending 檔不存在，舊記錄指向的 `ses_OLD_UNSAVED` 沒有被補存也沒有任何提示。這違反 N-2（agent 不能接在缺一段的對話上），也讓舊記錄的「還沒存進 agora 的工作」失去指標。

### 1.5 `background.start` 與上傳是不是在開啟路徑上（N-5）

- `background.start`（`background.py:112`）在 `AGORA_UPLOAD=inline` 時才在前景跑 `run`（`background.py:122`）；否則 `subprocess.Popen` 起分離的上傳行程（`background.py:135`）並回 `STARTED`，前景不等。
- 補存與續寫的收尾都經 `background.start`（`cli.py:283`、`cli.py:1719`、`cli.py:1984`、`cli.py:2746`；`store.py:3136` 的 `kick_uploader`）。
- `_wait_target_settled`（`cli.py:1971`）只等**目標自己**在 outbox 裡的那一筆，最多 15 秒。
- 所以在正式環境（非 inline），上傳的列表不在前景；**推論**：開啟路徑上不會因上傳而有完整列表。**沒驗到**：分離行程與前景的 Drive 呼叫是否在時間上競爭（只驗了前景呼叫的來源），也沒有以 pid 分開計數（見第 7 節 T-9）。

## 2. 設計

### 2.1 需求對應與模組切割

只動 `cli.py`：`recover_pending`（加參數）、`main`（傳參數）、`_lost_in_cloud`（改成單一查詢）、`cmd_continue`（拒絕條件）、`_write_pending`（防禦式檢查）。`store.py` 不動（`_really_gone`、`_directed_look` 直接沿用）。`tests/fakes/fake_rclone.py` 只在實作時加一欄 pid（只為 T-9，不影響既有斷言）。

### 2.2 怎麼讓開啟路徑不列表（N-1）：三個選項

- **O1（建議）：開啟路徑只補自己的 pending；別人的 pending 留到下一個不開啟 session 的指令補（C-1、C-2、C-3）。**
  - 優點：開啟路徑對別人的 pending 完全不碰（不列表、不鎖、不改名，也不等 `_wait_target_settled`）；成本與 pending 筆數無關，N-1 直接成立。
  - 缺點：別人的 pending 會留到下一個非開啟指令（`search`、`import`、`pull`、`push`、`edit`、`delete`、`merge`…）才補；只用 `continue` 的人會累積，靠 C-8 的提示數字看得見。
- **O2：開啟路徑照舊補所有 pending，但存在判斷改單一查詢（只做 C-3）。**
  - 優點：不必談「誰補」。
  - 缺點：N-1 只在「沒有別人 pending 進入 gone 分支」時成立；別人的 session 被刪、pending 還在時，`_write_target` 會走 `store.sync` 完整列表（`cli.py:1368`）。補存的上傳在 inline 時還是列表。N-1 的「不論幾筆」不成立。
- **O3：把補存整個搬到分離的背景行程（像上傳者）。**
  - 優點：開啟路徑最乾淨，pickup 自動。
  - 缺點：要新的行程型態與鎖協定，也要處理「agent 還沒結束」的情況；範圍超過 d。建議留到以後，不在這張單做。

**建議 O1 + C-3**（O1 管誰補，C-3 管每次補的成本）。O2 是 O1 的退路；若 PM 不接受「留到下一個指令」，就選 O2 並接受 N-1 的例外（別人的 session 已被刪、又有 pending）。

### 2.3 目標自己的 pending（N-2）

- 補存目標自己的記錄，在 agent 啟動前完成（現況已是；C-4 補上失敗的情況）。
- 「雲端還在不在」改單一查詢（C-3），不列表。
- 目標被判為不在了（gone）時，要找 rescue 的結果（`_resolve(synced=True)` 需要同步後的索引），所以仍用 `store.sync`（`cli.py:1368`）。**做不到單一查詢的理由**：rescue 是在別台或上傳者那裡產生的新 id，只有同步後的索引看得到它。這個分支只在目標確實不在時發生，不在快路徑命中時發生（命中要求目標在 Drive 上，見 `store.py:1698`–`1716` 的 `seen_current`）。

### 2.4 別人的 pending 怎麼補、使用者看得到什麼（N-3）

- **誰補**：任何不是 `continue` 的指令（它們仍照 `main` 的規則補全部 pending，C-7），以及 `continue` 那個 session 本身。
- **什麼時候**：下一次非開啟指令執行時，在它自己的動作之前。
- **使用者看得到**：開啟路徑略過別人的 pending 時，stderr 印一行數字（C-8a）。非開啟指令補了什麼，照現行的「補存了中斷的接續：…」。
- **不得丟資料**：略過的記錄不被讀寫、不被改名（C-10）。
- **風險**：只用 `continue` 而且從不跑其他指令的使用者，別人的 pending 會一直留著。這是 O1 的代價，由 C-8a 的提示與 PM 接受。

### 2.5 `search` 與其他指令（N-4）

選項：

- **S1（建議）**：`search` 照常補全部 pending（C-7），但存在判斷已是單一查詢，所以每筆的完整列表從 1 降到 0。`search` 自己的節流同步（`cli.py:458`，`store.py:3217`）不動，屬 #611。結果：`search` 不會比現在慢，對「有很多別人 pending」的情況會變快（上傳那幾次列表仍在）。
- **S2**：`search` 也略過別人的 pending。不建議：這會讓 `search` 成為補存的另一個被遺忘的地方，而且沒有實際的效益（它本來就不在開啟路徑上）。
- **S3**：`search` 不補 pending。違反 N-3 的 pickup，不建議。

共用的是 `recover_pending` 的整段（`cli.py:2014`）、`_write_one`、`_write_target`、`_lost_in_cloud`。C-3 同時改善 `search` 與 `continue` 的成本，是 S1 的理由。

### 2.6 N-5：上傳列表

- 正式環境（非 inline）：上傳在分離行程，前景不等（1.5）→ 開啟路徑上沒有上傳列表。**推論**，待 T-9 驗證。
- 測試環境（inline）：上傳列表在前景，會被計進開啟路徑。所以測試的「完整列表 0」要分前景與背景，用 pid 區分（T-9）；在那之前，測試只能斷言「存在判斷的完整列表為 0」，由 C-3 的單一查詢計數來證明（例如 (b) 的存在判斷只剩 directed 1 次）。

## 3. 動到的函式與簽名（提案）

```python
def recover_pending(paths: store.Paths, *, notice_only: bool = False,
                    only: str | None = None) -> int:
    """…既有說明…。only：只補這個 ulid 的記錄（開啟路徑用）；其他記錄不讀、不鎖、不改名，
    回傳被略過的筆數。only 為 None 時補全部（現況）。"""
```

- `main`（`cli.py:3146`）：`action == "continue"` 時 `only=_ulid_of(_the_id(args))`，`_the_id` 在 `cli.py:390`；其餘傳 `None`。`notice_only` 時仍不補，只印現有的提示（`cli.py:2037–2040`）並照數。
- `_lost_in_cloud(paths, agora_id)`（`cli.py:328`）：保留 `waiting_ulids` 與 `never_confirmed` 的前段（`cli.py:340–341`），之後改成 `return store._really_gone(drive, ulid, lambda _line: None)`，刪掉 `list_sessions` 那一段（`cli.py:342–348`）。
- `cmd_continue`（`cli.py:2242`）：在 `store.continuing` 檢查（`cli.py:2302–2308`）之後、`seen_current` 之前，若 `paths.pending / f"{ulid}.json"` 存在 → 拒絕（C-4）。
- `_write_pending`（`cli.py:1004`）：`os.rename` 之前，若 `path` 已存在 → 不覆寫，丟 `store.StoreError`（C-5）。

## 4. 契約（每條可測）

- **C-1** `continue` 開啟 T（命中或沒命中）：`recover_pending(only=T)`；其他 ulid 的 pending 檔不開、不鎖、不改名、不寫。
- **C-2** `continue` 開啟 T、快路徑命中：完整列表次數 = 0，不論 pending 幾筆、outbox、trash。Drive 允許的呼叫：T 的單一查詢 1 次（`seen_current`）。
- **C-3** `_lost_in_cloud` 只做單一 session 查詢（`_really_gone`）。對同一份 Drive 狀態，答案與舊版相同，除了一種：舊版列表說在、單查說不在（race）時，以單查為準（寫明；`_really_gone` 對「在」回 False）。
- **C-4** T 自己的 pending：補存在 agent 啟動前完成。若補存拋例外或 `pending_kept`，`cmd_continue` 不開 agent、不覆寫該記錄、回 `EXIT_ERROR`（2），stderr 見 C-8b。`store.continuing`（鎖）為真時仍回 `EXIT_LOCKED`（4），現況不變。
- **C-5** `_write_pending` 不覆寫既有記錄：path 存在 → `StoreError`（防禦；C-4 之後正常流程不應遇到）。
- **C-6** T 被判為不在了（gone）時，仍用 `store.sync`（完整列表）找 rescue；只發生在目標不在的情況，不在命中路徑。
- **C-7** 非 `continue` 指令：補全部 pending（`only=None`），行為同現況，存在判斷照 C-3。
- **C-8** stderr 新增兩行（全部列出，N-6）：
  - (a) `continue` 略過別人的 pending（筆數 > 0）：`[agora] 有 <N> 筆中斷的接續待補存（不是這個 session 的；下一個不開啟 session 的指令會補存）`
  - (b) C-4 拒絕：`[agora] session <id> 有中斷的接續還沒補存，先不開啟；重跑 continue 會再試`
  - 其餘文字不變（既有的「補存了中斷的接續：…」「補存 … 失敗，下次再試：…」）。
- **C-9** 對外 CLI 參數與結束碼不變（N-6）：沒有新參數、沒有新結束碼；C-4 用既有的 `EXIT_ERROR`。
- **C-10** 不丟資料：pending 檔只在補存成功時刪除（現況）；略過的不碰；C-4 拒絕時原記錄原樣。
- **C-11** `search` 的 `sync`、節流、`--strict` 不動（#611 另單）；`search` 的補存行為只因 C-3 變便宜。
- **C-12** 開啟路徑的 `_wait_target_settled` 只針對目標（現況）；別人在 outbox 時不等。

## 5. 被捨棄的方案

- **只改 `_lost_in_cloud`（O2 的一半）**：每筆的存在判斷變便宜，但別人的 session 被刪時仍走完整 `store.sync`，N-1 不成立。留作 O2 的退路。
- **把別人的補存放到上傳者行程（O3）**：範圍與鎖協定超過 d；留給以後。
- **開啟路徑完全不補（連自己的也不補）**：違反 N-2。
- **用「在 outbox 或 pending 存在就跳過」代替單查**：會把 pending 裡真的遺失的情況也跳過。

## 6. 風險、未決與不做的

**未決（需 PM 或架構師定）：**

1. **O1 的 pickup 是否接受？** 別人的 pending 留到下一個非開啟指令。若不接受，選 O2（接受 N-1 的例外）或排 O3。建議 O1。
2. **C-8a 的提示是否每次都印？** 建議每次開啟、筆數 > 0 就印一行；代價是 stderr 多一行。
3. **C-4 拒絕的文字與結束碼**：建議 `EXIT_ERROR`（不新增碼）。

**風險：**

- O1 的「只用 continue 的人會累積」（見 2.4）。
- C-3 的語意變動：列表與單查不一致（race）時答案可能不同，只在 race 時發生；寫入 C-3。
- C-4 讓一個原本會（錯誤地）成功的 `continue` 變成失敗。這是預期的，但要在測試裡固定（T-3）。

**不做的：**

- 不改 `remember`、`stage`、`upload_batch`、`_index_outbox`（上傳與寫回路徑）。
- 不改 `search` 的節流與 `--strict`（#611）。
- 不做背景補存（O3）。
- 不改 `_sync_for`（miss 路徑的完整同步，N-1 不要求）。

## 7. 測試計畫

### 7.1 把 `tests/unit/test_recover_pending_608.py` 的現況斷言改成新數字

實作後跑，預期（**推論**，實作後以實測為準）：

| 測試 | 現況（斷言） | 新（預期） | 理由 |
|---|---|---|---|
| (a) | full 0 / directed 1 / other 0 | 不變 | — |
| (b) 目標自己 pending | full 4 / directed 1 / other 2 | full 3 / directed 2 / other 2 | 存在判斷改單查（+1 directed）；3 次完整列表與 2 次 copy 是 inline 上傳，T-9 會改由 pid 區分 |
| (c1) 別人 pending 1 筆 | full 4 / directed 1 / other 2 | full 0 / directed 1 / other 0 | C-1 略過別人的 |
| (c5) 別人 pending 5 筆 | full 20 / directed 1 / other 10 | full 0 / directed 1 / other 0 | C-1 |
| (d)(e) | full 0 / directed 1 | 不變 | — |
| (f) 命中 | full 0 / directed 1 | 不變 | C-2 |
| (f) 沒命中 | full 1 | 不變 | C-6／非本單 |

每個 (c) 的斷言改成 `full == 0`，註解改為「#608 已達成（C-1）」。

### 7.2 新增測試

- **T-1 C-1 略過別人的**：c5 的 stderr 含 `有 5 筆中斷的接續待補存`；5 筆記錄的 bytes 與 mtime 不變；`os.stat` 一致。
- **T-2 C-7 非開啟指令補全部**：`search --filter …` 或 `import` 跑一次後，5 筆記錄都被補存（pending 目錄清空）。
- **T-3 C-4 目標補存失敗不開 agent**：重現 1.4 的暫存測試，預期：`env.launched == []`、`code == EXIT_ERROR`、舊記錄原樣、stderr 含 C-8b 的文字。（這條現在是紅的，對應 1.4 的現況。）
- **T-4 C-4 `pending_kept` 也拒絕**：目標未索引且 sync 失敗（沿用 `test_recover_pending_keeps_pending_when_sync_fails_and_target_is_unindexed` 的設定）→ 不開 agent。
- **T-5 C-5 `_write_pending` 不覆寫**：既有未上鎖記錄 → `StoreError`，檔案 bytes 不變。
- **T-6 C-3 `_lost_in_cloud` 等價表**：(i) 列表在、單查在 → False；(ii) 列表不在、單查 gone → True；(iii) 列表不在、單查失敗 → False；(iv) 列表在、單查 gone（race）→ True（寫明的例外）。每一格只打 1 次 Drive 呼叫，不是列表。
- **T-7 C-6 gone 目標仍完整同步**：目標在 Drive 上被刪、有 rescue → 仍找到 rescue（`store.sync` 的呼叫數 ≥ 1），與現況相同。
- **T-8 C-8a 與 C-8 的字**：N=0 不印 (a)；N>0 印；字與契約一致。
- **T-9 N-5 pid 區分（實作時加）**：fake rclone 每筆記錄 `os.getpid()`；`AGORA_UPLOAD` 不設（非 inline），開啟 c5 之後，**由測試行程（開啟者）發出的**完整列表 = 0；上傳行程的列表另計。若要測正式的分離上傳，測試要等上傳行程結束（既有的 `_wait_for` 機制，`test_cli_sync.py`）。
- **T-10 search 的成本（S1）**：c5 下 `search` 的完整列表 = 節流同步（0 或 1）+ 5 × 上傳的 3 次；單查 = 5（inline）。（推論，實作後驗。）

### 7.3 不改的既有測試

`test_recover_pending_keeps_pending_when_sync_fails_and_target_is_unindexed`（`test_cli_sync.py:2523`）仍應綠：它直接呼叫 `cli.recover_pending(paths())`（`only=None`），行為不變。

## 8. 沒驗到

- 正式環境（分離上傳行程）的計數與競爭：沒驗（T-9 才驗）。
- 真實 Drive 的單查與列表不一致（race）的頻率：沒驗；C-3 的例外只寫明語意。
- `claude`、`agy` 的 `_collect_new` 行為：沒量（只有 `SyncAgent`）。
- O1 的累積（只用 continue 的人）實際多快：沒量，只有推論。
- 第 7.1 的「新數字」全部是推論，實作後以實測替換。
- 1.4 的覆寫結果只在暫存測試（`SyncAgent`）量過，沒有在真實 agent session 上驗。
