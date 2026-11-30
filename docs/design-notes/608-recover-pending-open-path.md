# #608：`agora continue` 的開啟路徑不做完整列表（recover_pending）

- 單：#608（「agora continue：recover_pending 在開啟路徑上仍會做完整列表（#602 J-2）」）。
- 設計由 Haiku 5.5 寫（核准者模式：架構師核准；本文件不自我核准）。**v2：架構師核准，附修改**（第 9 節逐條列出改了什麼與理由；第 2～7 節與第 9 節不一致的地方以第 9 節為準）。PM 裁定 J-1…J-6 已納入。
- 依據的程式現況：`pm/608-recover-pending` 分支、基底 `614f92e`。引用寫符號名與行號（行號以該基底為準）。
- 輸入：調查報告 `REPORT-608-investigate.md`（PM 已重跑 `tests/unit/test_recover_pending_608.py`，8 passed）；設計需求 N-1…N-6（PM 定）；一次範圍外的小驗證（見 1.4）。
- 寫法：讀碼能支持的寫成敘述；推論標「推論」；沒驗的標「沒驗到」。本文件沒改 `src/`、沒改測試。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版（作者）。 |
| v2 | 架構師核准時的修改：C-3 改成「先單查、說不在才用完整列表確認」（保住 `sessions/` 不存在時的答案）；C-1／C-8a 的筆數只數鎖是空的記錄；C-4 的位置、fork 與 `--no-sync`；`main` 取 `only` 不得丟例外；`recover_pending` 維持回傳 `None`；T-9 不改 `calls.log` 的行格式；(b) 補存後這一次開啟不會命中快路徑；PR 切分；J-6 的前後次數。見第 9 節 |
| v2.2 | 照非作者審查（1 中 4 低）與 PM 第三輪裁定 J-12、J-13：C-8b／C-8c 的文字改老實（不含前綴、記錄位置、不要刪、不說會再試）、列出 C-5 的文字；第 3、4 節與 7.2 的 T-6／T-9 就地改成第 9 節的版本；C-3 把「回應讀不懂」與「設定錯」分開並補 T-6 兩格、寫明 `edit` 的行為變動（C-17）；補 T-11、T-8 的 `--no-sync`；互動模式的結論 |
| v2.3 | PM／PMO 的 J-14：C-8b／C-8c 一行就看得懂（原因、哪個 session、記錄在哪、出口是開新對話），因此 `recover_pending` 改成交出原因（回傳 `str | None`）；新增 9.12「對呼叫端的影響」；被擋時記錄不動的契約 C-18 與測試 T-12 |
| v2.4 | 確認輪的 1 中 1 低：回報原因用獨立的參數 `report`（PR-1 加），`only` 只管「略過別人」（PR-3 加），兩者互不依賴，PR-3 不改 PR-1 的介面；契約 C-19、測試 T-13；`pending_kept` 的成因由實作核對 |
| v2.5 | PM 的 J-15（PR-1 實作者發現）：`_move_pending` 不覆蓋既有記錄；新增 9.13 |
| v2.6 | 照 J-15 設計審查（J-17）：重現後推翻 v2.5 的「補存沒持鎖」，不再主張補存不改名；改成「保留改名（P4）、不覆蓋、碰撞就先留著（`pending_kept`）、補存沒補成就把名字改回來」；契約 C-20…C-23、測試 T-14…T-18；9.13 整節重寫 |
| v2.7 | 照 J-15 確認審查（J-18）：PR-1 切成 1a（9.13）→1b；N1：持鎖的最後寫回也改回原名（`_restore_pending_name`），被殺與並行當殘留風險並寫明理由；N2：存檔成功之後的 `_follow` 不再丟（C-24）；N3：碰撞的原因文字說清楚誰要先補；N4：`link` 不支援或 `unlink` 失敗改成留在原名、印原因、不丟（C-20 改寫）；C-24、T-19、T-20 |
| v2.8 | J-19（確認三的 H-A）：撤回 v2.7 的 1a／1b，改回單一 PR-1（改回原名與 C-4、C-5 必須同一個 PR 合，理由寫在 9.13 的「PR 切分」）；C-21 的呼叫點改成「兩個函式三個分支」；C-24 的 `run.target` 在呼叫點另設；N3 的殘留只在 PR-3 之後成立；`_refuse_if_gone` 拿不到列表時放行也列為殘留 |
| v2.9 | J-20（確認四，只改文字）：N1(c) 的窗口改寫成「第一次改名到 run 結束」並明列為殘留；C-21 的保證改成「改回成功時」；9.9 加一行指向 9.13；7.2 補 T-19、T-20；總圖版本字樣 |
| v2.10 | J-21：C-21 條文與 T-15 第二格改成有條件（改回成功時保證 `pending/<來源>.json` 在；改回失敗時原名底下是別人的記錄，我們的記錄留在目標名下） |
| v2.11 | 補記（PR-1 已合，#618；main `b737862`）：實作與設計的 4 個偏離（9.13 決定 8）、C-5 改用 `link` 原子取名與退回路徑殘留（9.4）、T-18 的預期、T-21…T-25（J-22…J-26）、同 inode 兩個名字的殘留、PR 表標示 PR-1 已合 |
| v2.12 | 照補記審查（J-27）：「改回失敗後每輪再試」的說法刪掉，改寫成明確殘留（改回失敗後 C-4 看不到這筆記錄、佔用者消失後也不會自動搬回；實作缺口另開 #619）；決定 8 第三條改成回傳碰撞前的目標 id |
| v2.13 | 補記二（PR-3 已合，#621；main `899d9f3`）：`main` 傳 `only` 的條件加「且有 `--agent`」；T-11 的無 id（`continue session --agent …`）與無 `--agent` 兩種寫清楚；T-10 pin 住 `search` 的現況數字、PR-2 同步改 T-10 與 (b)；PR 表標示 PR-3 已合、PR-2 實作中 |
| v2.14 | 補記二照審查：§3 `main` 那條的「兩者的目標 ulid」改成分開寫（`report` 是目標 ulid；`only` 是目標 ulid 且 `--agent` 有值，否則 `None`）；§3 的行號改成現況（PR-3 合後）；T-10 註明 20＝5 筆 × 每筆 4 次 |
| v2.15 | 收尾補記（三個 PR 都已合，#608 已關）：7.1 的 (f-miss) 改 `directed 1`、(b)／T-10 記為預測成立；9.11 的 PR-2 動了主 spec（C-17）、三個 PR 都標已合；#602 的 C-14 基線 `edit` 一格有意更新；新增 9.14（殘留、後續、未驗） |
| v2.16 | PMO 對 #619 的裁示（以 not planned 關閉）：9.4 的 C-8b 旁與 9.14 的殘留條目補說明文字（零行為變更）：改回原名失敗後 C-4 看不到那筆記錄，使用者的出口是開新對話並由人處理 `pending/` 裡那筆記錄 |
| v2.17 | 出口句的範圍改對：會補存停靠記錄的是**不帶 `--no-sync` 的指令**的 `recover_pending`；`search --no-sync`（#611 一般召回的形式）只印提示、不補（`notice_only`）；9.4、9.14、C-7 與 N1 (b) 的寬鬆說法一併標出例外 |
| v2.18 | C-7 正文補「帶 `--no-sync` 時只印提示、不補」的例外（與 2.4 一致）；出口句改成「不是 `continue`、也不帶 `--no-sync` 的指令」（`continue <來源>` 的 `only` 會把它限制在來源自己的記錄，改不到目標名下那筆） |
| v2.1 | PM 第二輪裁定 J-7…J-11：C-4 對 fork 也擋（只擋鎖是空的記錄）；`--no-sync` 的文字 C-8c；C-15、C-16；主 spec 跟著 PR-1／PR-3；設計先單獨合（9.4、9.8、9.9、9.11） |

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

- **誰補**：任何不是 `continue` 的指令（它們仍照 `main` 的規則補全部 pending，C-7；**例外：帶 `--no-sync` 的指令（含 `search --no-sync`）只印提示、不補**，`notice_only`），以及 `continue` 那個 session 本身。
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
                    only: str | None = None,
                    report: str | None = None) -> str | None:
    """…既有說明…。only：只補這個 ulid 的記錄（開啟路徑用）；其他記錄不讀內容、不改名、不寫、
    不補存，只探測鎖來數筆數並印 C-8a。only 為 None 時補全部（現況）。
    report：要回報原因的 ulid；不影響補哪些記錄。
    回傳：report 那一筆這次沒補成而留著時的原因（一行字）；其餘情況 None（9.3）。"""
```

（v2.2：本節已就地改成第 9 節的定案；細節與理由在 9.1、9.3、9.4。）

- `main`（`cli.py:3287` 起；PR-3 合後的現況）：`args.action == "continue"` 而且 `args.ids` 恰好一個時，`report` 是目標 ulid（`_ulid_of(args.ids[0].rstrip(","))`）；`only` 是同一個目標 ulid **且 `args.agent` 有值**，否則 `None`（v2.13，實作 PR-3 與主 spec 如此：沒有 `--agent` 的 `continue` 本來就會被拒絕，所以保留補全部）；id 不是恰好一個時兩者都是 `None`；不呼叫 `_the_id`（9.3）。`notice_only` 時不補，只印現有的提示（`recover_pending` 內，`cli.py:2187`），不印 C-8a。
- `_lost_in_cloud(paths, agora_id)`（`cli.py:328`）：保留 `waiting_ulids` 與 `never_confirmed` 的前段；之後先單查（`store._really_gone`），說不在才用 `drive.list_sessions()` 確認（9.1）。
- `cmd_continue`（`cli.py:2424` 起；`store.continuing` 在 2484）：緊接在 `store.continuing` 檢查之後，若沒人持鎖而 `paths.pending / f"{ulid}.json"` 存在 → 拒絕（C-4；fork 也一樣，9.4）。
- `_write_pending`（`cli.py:1004`）：`os.rename` 之前，若 `path` 已存在 → 收拾後丟 `store.StoreError`，不覆寫（C-5，9.4）。

## 4. 契約（每條可測）

- **C-1** `continue` 開啟 T（命中或沒命中）：`recover_pending(only=T)`；其他 ulid 的 pending 檔不讀內容、不改名、不寫、不補存；只做與 `store.continuing` 相同的鎖探測來數筆數（9.3）。
- **C-2** `continue` 開啟 T、快路徑命中：完整列表次數 = 0，不論 pending 幾筆、outbox、trash。Drive 允許的呼叫：T 的單一查詢 1 次（`seen_current`）。
- **C-3** `_lost_in_cloud` 先做單一 session 查詢；目標還在時 0 次完整列表，單查說不在時才多做 1 次完整列表確認。對不變的 Drive 狀態答案與現況相同；例外處理與唯一的行為變動見 9.1 與 C-17。
- **C-4** T 自己的 pending：補存在 agent 啟動前完成。若補存拋例外或 `pending_kept`，`cmd_continue` 不開 agent、不覆寫該記錄、回 `EXIT_ERROR`（2），stderr 見 C-8b。`store.continuing`（鎖）為真時仍回 `EXIT_LOCKED`（4），現況不變。
- **C-5** `_write_pending` 不覆寫既有記錄：path 存在 → `StoreError`（防禦；C-4 之後正常流程不應遇到）。
- **C-6** T 被判為不在了（gone）時，仍用 `store.sync`（完整列表）找 rescue；只發生在目標不在的情況，不在命中路徑。
- **C-7** 非 `continue` 指令：補全部 pending（`only=None`），行為同現況，存在判斷照 C-3；**例外：帶 `--no-sync` 時只印提示、不補（`notice_only`，同 2.4）**。
- **C-8** stderr 新增的文字（N-6）：C-8a、C-8b、C-8c 與 C-5 的一行，確切文字見 9.4。其餘文字不變（既有的「補存了中斷的接續：…」「補存 … 失敗，下次再試：…」）。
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
| (f) 沒命中 | full 1 | **directed 1（v2.15 更正：原預測「不變」是錯的）** | 這一次列表來自最後寫回的 `_write_target` → `_lost_in_cloud`；C-3 管的正是這個函式的所有呼叫端，所以那次列表也變成單查。不是 C-6 |

每個 (c) 的斷言改成 `full == 0`，註解改為「#608 已達成（C-1）」。

**實測結果（v2.15 補記，三個 PR 都已合）**：(b) full 3 / directed 2 / other 2（預測成立）；(c1)(c5) directed 1（PR-3，預測成立）；(f-miss) directed 1（預測錯，見上）；T-10 的 `search`：full 15 / directed 5 / other 10（15＝5 筆×3、5＝每筆一次單查，預測成立）。

### 7.2 新增測試

- **T-1 C-1 略過別人的**：c5 的 stderr 含 `有 5 筆中斷的接續待補存`；5 筆記錄的 bytes 與 mtime 不變；`os.stat` 一致。
- **T-2 C-7 非開啟指令補全部**：`search --filter …` 或 `import` 跑一次後，5 筆記錄都被補存（pending 目錄清空）。
- **T-3 C-4 目標補存失敗不開 agent**：重現 1.4 的暫存測試，預期：`env.launched == []`、`code == EXIT_ERROR`、舊記錄原樣、stderr 含 C-8b 的文字。（這條現在是紅的，對應 1.4 的現況。）
- **T-4 C-4 `pending_kept` 也拒絕**：目標未索引且 sync 失敗（沿用 `test_recover_pending_keeps_pending_when_sync_fails_and_target_is_unindexed` 的設定）→ 不開 agent。
- **T-5 C-5 `_write_pending` 不覆寫**：既有未上鎖記錄 → `StoreError`，檔案 bytes 不變。
- **T-6 C-3 `_lost_in_cloud` 等價表**：照 9.1 的表，每格斷言答案與單查／完整列表各幾次。
- **T-7 C-6 gone 目標仍完整同步**：目標在 Drive 上被刪、有 rescue → 仍找到 rescue（`store.sync` 的呼叫數 ≥ 1），與現況相同。
- **T-8 C-8a 的字**：N=0 不印；N>0 印；N 不含被持鎖的記錄；`continue --no-sync` 時不印 C-8a（印的是既有的 `--no-sync` 提示）；字與 9.4 一致。
- **T-9 N-5 前景與背景分開數**：`AGORA_UPLOAD` 不設（非 inline），開啟 c5 之後，由測試行程（開啟者）發出的完整列表 = 0；上傳行程的另計。計數的做法照 9.6（不改 `calls.log` 的行格式）；要等上傳行程結束時用既有的 `_wait_for`（`test_cli_sync.py`）。
- **T-11 C-13**（v2.13 寫清楚三種）：stderr 與結束碼都和基底相同。
  - **無 id**：`continue session --agent …`（型態字有、`ids` 空）：`report=None`、`only=None`，別的 session 的記錄照現況被補存，之後 `cmd_continue` 的 `_the_id` 拒絕。（`continue --agent …` 連型態字都沒有，擋在 `main` 的型態檢查、早於 `recover_pending`，記錄不會被補存，也不動；那是另一個既有的拒絕，不是 C-13 的無 id。）
  - **兩個 id**：`only=None`，補全部，之後拒絕。
  - **無 `--agent`**（`continue session <id>`）：`only=None`（本節 9.3 的條件），補全部，之後拒絕。
- **T-3f、T-3n**：見 9.9 的 C-15、C-16。
- **T-14…T-20**：見 9.13。
- **T-13 C-19**：直接呼叫 `recover_pending`，兩筆記錄 T、U：`report=T` 而 T 的補存失敗 → 回傳原因字串、U 照樣被補存；T 補成 → `None`；不帶 `report` 的同一情境 stderr 與留下的檔相同。
- **T-12 C-18**：一般、`--fork`、`--no-sync` 三種被擋的情況，指令前後記錄檔仍在、bytes 相同；stderr 的最後一行是 C-8b（或 C-8c）的整行，含原因、`agora:<ULID>`、記錄檔路徑與「開新對話」。補存失敗的替身要在碰記錄之前就失敗（例如 `_collect_new` 丟例外），見 9.12 的「沒驗到」。
- **T-10 search 的成本（S1）**：c5 下 `search` 的完整列表 = 節流同步（0 或 1）+ 5 × 上傳的 3 次；單查 = 5（inline）。（推論，實作後驗。）**v2.13**：PR-3 的測試把 `search` 的**現況**數字 pin 住（`{'full': 20, 'other': 10}`；20＝5 筆 × 每筆 4 次完整列表）；PR-2（`_lost_in_cloud` 先單查）一合這些數字會變。PR-2 與 PR-3 誰後合，由後合的那個 PR 同步改 T-10 與 7.1 (b) 的預期。

### 7.3 不改的既有測試

`test_recover_pending_keeps_pending_when_sync_fails_and_target_is_unindexed`（`test_cli_sync.py:2523`）仍應綠：它直接呼叫 `cli.recover_pending(paths())`（`only=None`），行為不變。

## 8. 沒驗到

- 正式環境（分離上傳行程）的計數與競爭：沒驗（T-9 才驗）。
- 真實 Drive 的單查與列表不一致（race）的頻率：沒驗；C-3 的例外只寫明語意。
- `claude`、`agy` 的 `_collect_new` 行為：沒量（只有 `SyncAgent`）。
- O1 的累積（只用 continue 的人）實際多快：沒量，只有推論。
- 第 7.1 的「新數字」全部是推論，實作後以實測替換。
- 1.4 的覆寫結果只在暫存測試（`SyncAgent`）量過，沒有在真實 agent session 上驗。
- （v2.15）實作完成後仍沒驗的清單見 9.14。

## 9. 架構師核准時的修改（v2；與前文不一致時以本節為準）

我讀了基底 `614f92e` 的 `cli.py`、`store.py`、`cache.py`、`background.py` 與 `tests/fakes/fake_rclone.py`；作者引用的行號我抽查的都相符。沒有跑測試。下面每條寫「改什麼」與「為什麼」。

### 9.1 C-3 改寫：先單查，說「不在」才用完整列表確認

**原提案**（第 3 節）把 `_lost_in_cloud` 的列表整段刪掉、直接回 `store._really_gone(...)`。**不採用**，理由是它會改掉一個既有的答案：

- 現況 `_lost_in_cloud` 在 `drive.list_sessions()` 回 `None`（Drive 上沒有 `sessions/`）時回 `False`——docstring 寫的「having no sessions/ to list (N12)」，`cache.py` 的 `pull --not-exist-delete` 也把它讀成「不知道」。
- `_directed_look` 把「directory not found」當成「不在」；`list_sessions` 把同一句當成「`sessions/` 不存在」。所以 `sessions/` 整個不在時，只做單查會答「不在了」（推論：真的 rclone 對 `sessions/<ulid>` 在這種情況回什麼**沒驗到**；假 rclone 的行為由 T-6 固定）。
- `_really_gone` 現有的呼叫端（`_confirm_missing`、`upload_batch`、`cache.py` 的刪除）都是在「手上有一份不是 `None` 的列表」之後才問它；`_lost_in_cloud` 若單獨問，就少了這個前提。
- `_lost_in_cloud` 的呼叫端不只補存：`_write_target`（補存、最後一次寫回）與 `_refuse_if_gone`（`continue` 沒命中時、`edit` 開編輯器前後各一次）。答錯的後果是把還在的 session 拒絕掉，或把補存存成新的 session。

**定案的形狀**（簽名不變：`_lost_in_cloud(paths, agora_id) -> bool`）：

1. 前段不變：在 `waiting_ulids` 而且 `never_confirmed` → `False`，不碰 Drive。
2. 問 `store._really_gone(drive, ulid, …)`（一次單查）。回 `False`（在、空、查詢失敗）→ `False`，不列表。這一步的兩種例外分開處理：
   - **回應讀不懂**（rclone 回 0 但輸出不是 `list_one` 讀得懂的形狀：`ValueError`、`TypeError`、`KeyError`、`AttributeError`，與 `seen_current` 接的同一組）→ 當成 `False`，不列表。不知道不是刪除。（其他呼叫端怎麼處理是 #607。）
   - **設定錯**（`AGORA_LOOK_TIMEOUT_SECONDS` 是壞值，`look_timeout()` 丟 `StoreError`）→ **往上拋**，與 `seen_current`、`_really_gone` 的其他呼叫端相同；不吞成 `False`。
3. 回 `True`（不在，或只剩孤兒）時，才做現況那一次 `drive.list_sessions()` 當確認：失敗 → `False`；`None` → `False`；列表裡有這個 ulid → `False`；列表裡沒有 → `True`。

**C-3（改寫）**：`_lost_in_cloud` 在目標還在時只做 1 次單查、0 次完整列表；只有單查說不在時才多做 1 次完整列表。對一份不變的 Drive 狀態，答案與現況相同（現況是「列表沒有，而且單查說不在」，新的是「單查說不在，而且列表沒有」，同一個「而且」，只是先後對調）。所有呼叫端的語意不變，變的只有成本：`edit` 與 `continue` 沒命中的 `_refuse_if_gone` 各少一次完整列表。

作者列的「race 時以單查為準」這個例外因此不存在，從 C-3 拿掉。

**唯一的行為變動（C-17）**：現況在「列表裡有它」時根本不做單查，所以壞的 `AGORA_LOOK_TIMEOUT_SECONDS` 不會被碰到；改成先單查之後，`_lost_in_cloud` 每次都會讀這個設定。後果：設定是壞值時，`edit`（開編輯器前後的 `_refuse_if_gone`）會從「成功」變成報設定錯（`EXIT_ERROR`）；補存會印「補存 … 失敗」而把記錄留著。`continue` 不受影響（它的 `seen_current` 本來就先讀這個設定而報錯）。這是設定錯誤被更早說出來，不是答案變了；C-3 的「語意不變」不含這一項。

**T-6（改寫）**，每格斷言答案與兩種呼叫各幾次：

| 單查 | 列表 | 答案 | 單查／完整列表 |
|---|---|---|---|
| 在 | （不問） | False | 1／0 |
| 空資料夾 | （不問） | False | 1／0 |
| 失敗 | （不問） | False | 1／0 |
| 不在 | 沒有它 | True | 1／1 |
| 不在 | 有它 | False | 1／1 |
| 不在 | `None`（沒有 `sessions/`） | False | 1／1 |
| 不在 | 失敗 | False | 1／1 |
| 只剩孤兒 | 有它（孤兒檔會出現在列表） | False | 1／1 |
| （在 outbox 且從沒確認過） | （不問） | False | 0／0 |
| 回應讀不懂 | （不問） | False | 1／0 |
| （`AGORA_LOOK_TIMEOUT_SECONDS` 是壞值） | （不問） | 丟 `StoreError` | 0／0 |

### 9.2 C-6：「不在了」保留 `store.sync` 的理由成立

`_write_target._resolve(synced=True)` 靠 `_saved_as`（`index.children` 裡找這一次接續的 rescue）與 `_staged_as`；別台或上傳者做的 rescue 要同步後索引才有。成立，不改。這個分支現在是「單查 1＋確認列表 1＋`store.sync` 的列表」，與現況的次數相同（現況是列表 1＋單查 1＋sync）；它不在快路徑命中的情況裡。`store.sync` 裡 #610（D-43）的保護對這一次同步照常生效，沒有新的互動。

### 9.3 `recover_pending` 與 `main`

- 簽名：`recover_pending(paths, *, notice_only=False, only: str | None = None, report: str | None = None) -> str | None`。C-8a 那一行由 `recover_pending` 自己印，不回傳筆數。
- **兩個參數各管一件事，互不依賴**（v2.4）：`only` 決定**補哪些**（有值就略過別人的記錄）；`report` 決定**回報誰的原因**，不改變補哪些、不改變任何輸出。四種組合都合法：`report=T, only=None`（PR-1 合進去時的樣子：照現況補全部，回 T 的原因）、`report=T, only=T`（PR-3 之後 `continue` 的樣子）、兩者都 `None`（其他指令與既有測試的直接呼叫）、`only=T, report=None`（只補 T、不要原因）。`report` 指到被 `only` 略過的記錄時回 `None`。PR-1 加 `report` 與回傳值，PR-3 只加 `only`，不改 `report` 與回傳的語意。
- **回傳值是「`report` 那一筆這次試了補存、沒補成、記錄留著」的原因**（J-14 要 C-8b 一行就帶原因，而原因只有這裡知道）：
  - 補存丟例外 → 例外的字串（與既有「補存 … 失敗，下次再試：…」那一行的原因同一個字串；那一行照舊印）；
  - 沒有例外但記錄被留著（`pending_kept`）→ `run.kept_reason`：每個成因一個字串。實作者已追過（impl 報告 2(2)）：三個「確認不了目標狀態」的成因共用預設字串 `目標的狀態這次確認不了`；v2.6 新增改名碰撞（9.13，C-23）用 `目標那邊另有一筆還沒補存的記錄，等它補存後再試`。**實作時再核對一次所有成因（含之後新增的），寫進實作報告**；有別的成因就回報，由架構師定字串（字串要對每一種成因都不說錯）。
  - 其餘（`report=None`、沒有那一筆、補成了、`notice_only`、取不到鎖、被 `only` 略過）→ `None`。
  - 原因裡的換行換成空白，保持一行。
- `main` 把回傳值放在 `args.unsaved_reason`（`main` 已經這樣在 `args` 上放 `agent_arg_dash`）；`cmd_continue` 用 `getattr(args, "unsaved_reason", None)` 讀，讀不到或是 `None` 時原因寫 `這次沒有試補存`。拒不拒絕**不看這個值**，只看「記錄還在、沒人持鎖」（9.4）；這個值只決定訊息裡的原因。
- `only` 有值時：只處理 `pending/<only>.json`；`*.json.tmp` 的清理照舊。其他記錄**不讀內容、不改名、不寫、不補存**。
- **C-1／C-8a 的筆數只數「鎖是空的」的記錄**（用與 `store.continuing` 相同的探測：開檔、非阻塞取鎖、立刻放掉）。原提案寫「不開、不鎖」，但那樣只能數檔名，會把別的終端機正在跑的接續也說成「中斷的接續」。探測不讀內容；它與另一個行程的 `recover_pending` 同時發生時，對方那一輪可能跳過那一筆、下一個指令再補（既有的行為：取不到鎖就 `continue`）。
- `notice_only`（`--no-sync`）時 `only` 不改變行為：照現況對每一筆鎖是空的記錄印既有的那一行，不印 C-8a。
- `main` 取目標 ulid（給 `report`，PR-3 之後也給 `only`）**不得丟例外、不得改變既有拒絕的先後**：`args.action == "continue"` 而且 `args.ids` 恰好一個時，取 `_ulid_of(args.ids[0].rstrip(","))` 給 `report`，且 `args.agent` 有值時也給 `only`（v2.13）；否則 `only` 是 `None`（`report` 在 id 不是恰好一個時也是 `None`），照現況補全部，之後由 `cmd_continue` 自己拒絕。不要在這裡呼叫 `_the_id`（它會丟 `InputError`，搶在 `--agent` 等檢查之前）。
- `continue --fork` 也帶 `report` 與 `only`（來源的 ulid）。

### 9.4 C-4、C-5

- **位置**：C-4 的檢查放在 `cmd_continue` 既有的 `store.continuing` 檢查之後、緊接著（同一段）。原文寫「之後、`seen_current` 之前」，但 `seen_current` 在那個檢查之前，兩者不能同時成立；以「緊接在 `store.continuing` 檢查之後」為準。先後：有人持鎖 → `EXIT_LOCKED`；沒人持鎖而記錄還在 → C-4。
- **丟什麼**：`store.StoreError`（`main` 既有的對應是 `EXIT_ERROR`）。**例外的文字不含 `[agora] ` 前綴**——前綴由 `main` 的處理加上；下面 C-8b、C-8c 與 C-5 列的是使用者在 stderr 看到的整行，測試比整行。此時還沒有 `_start_child`，沒有要收的東西。
- **C-5**：`_write_pending` 在持有 `.json.tmp` 的鎖、`store.continuing` 檢查之後，若 `path` 存在 → 關鎖、刪掉自己的 tmp（與旁邊 `_locked` 那一支相同的收拾），丟 `store.StoreError`。
  - **v2.11 補記（實作 PR-1，J-23／J-25）：取名改用 `os.link(tmp, path)`**，與 C-20 同一個原語：`link` 不取代既有名字，所以「檢查」與「取名」是同一步；`FileExistsError` → 關鎖、刪 tmp、丟同一句 `StoreError`（`_pending_taken`）；取名成功後 `unlink(tmp)`（鎖在 inode 上，記錄出現時仍是上鎖的；`unlink` 失敗只留下一個 `*.json.tmp`，`recover_pending` 一天後清，它不被 `*.json` 匹配）。原先寫的「只有 `_write_pending` 會建立這個檔名」**不再成立**：C-20 的改回原名（`_restore_pending_name`）也會建立同一個名字，所以不能靠「全程持有 tmp 的鎖」來證明先檢查後改名安全，改成原子取名。
  - **退回路徑（殘留）**：`link` 因別的 `OSError` 失敗（沒有硬連結的檔案系統）→ 退回「先 `exists` 再 `rename`」。這裡是**建立**記錄，一定要有名字，不能像 C-20 那樣「留在原名」降級；退回路徑有一個極窄的非原子空窗（檢查與改名之間另一筆記錄落地會被取代）。接受為殘留；沒驗過沒有硬連結的檔案系統（只有測試替身，T-23）。
  - **低（接受）**：`link` 回 `FileExistsError` 時一律說「已有一筆還沒補存」；若那筆其實是剛被別的 run 持鎖建起來的（探針與 `link` 之間的競爭），更精確的是 `_locked`（EXIT_LOCKED）。窗口極窄，PR-1 之前這種情況是直接覆蓋，現在只是訊息與結束碼不夠精確；不改。
- **fork（PM 裁定 J-7）**：擋，條件與非 fork 相同——來源的記錄還在、而且鎖是空的（中斷的）。來源的記錄被持鎖（正在跑的接續）時 fork 照現況放行，不因 C-4 改變。所以檢查的形狀是：先問一次 `store.continuing`；非 fork 而且為真 → `EXIT_LOCKED`（現況）；為假而且 `pending/<來源 ulid>.json` 存在 → C-4（fork 與非 fork 都一樣）。fork 的 `recover_pending(only=)` 帶的是來源的 ulid（9.3），所以拒絕之前已經試過補存。
- **`--no-sync`（PM 裁定 J-8）**：`continue --no-sync` 時 `recover_pending` 不補，來源自己的中斷記錄一定還在，C-4 照樣拒絕（`EXIT_ERROR`），但文字改用 C-8c，不說「重跑會再試」。`cmd_continue` 用 `args.no_sync` 選文字。
- **C-8 的文字（定案；J-12、J-13）**。`<路徑>` 是 `paths.pending / "<ULID>.json"` 的完整路徑：
  - C-8a（`recover_pending` 自己印）：`[agora] 有 <N> 筆中斷的接續待補存（不是這個 session 的；下一個不開啟 session 的指令會補存）`；N 只數鎖是空的記錄（J-9）。
  - C-8b（不帶 `--no-sync`）：`[agora] session <id> 有中斷的接續還沒補存，先不開啟（原因：<原因>）。排除原因後重跑 continue，或開新對話（不接續這個 session）。記錄在 <路徑>，不要刪`
  - C-8c（帶 `--no-sync`）：`[agora] session <id> 有中斷的接續還沒補存，先不開啟（原因：帶了 --no-sync，這次沒有補存）。請不帶 --no-sync 重跑 continue，或開新對話（不接續這個 session）。記錄在 <路徑>，不要刪`
  - **已知例外（說明文字，零行為變更；#619 以 not planned 關閉）**：C-8b／C-8c 的前提是「`pending/<來源 ULID>.json` 在」。**改回原名失敗**（改回時原名被別的記錄佔用，**之後佔用者消失、而補存仍失敗**——雙重失敗）時，記錄會留在**目標的名字**底下，C-4 只看來源的名字，**看不到它**，所以 `continue <來源>` 可能照常開起 agent，接續的對話缺少那一段。資料不丟（記錄還在、補存成功時會補進目標）；可達性是推論，沒有在真機重現（見 #619）。**使用者的出口**：開新對話（不接續該 session），並由人處理 `pending/` 裡那筆記錄（它的內容仍是原 session 的；**記錄不要刪**）。**具體做法**：跑**不是 `continue`、也不帶 `--no-sync` 的指令**（例如 `agora list`、`agora import`、`agora search session --strict --limit 1`；`continue <來源>` 的 `only` 會把補存限制在來源自己的記錄，改不到目標名下那筆）——它們的 `recover_pending` 會處理停在別人名字下的記錄（9.13 決定 6 的 N1 (b)），補成就消掉；補不成就留著由人看。**`search --no-sync` 只印「有中斷的接續待補存」的提示、不補**（`notice_only`，C-7 的例外；那正是 #611 一般召回的形式），所以不能拿它當出口。9.13 決定 8 與 9.14 有同一條。
  - 兩行都是單獨一行就完整（J-14）：哪個 session（`<id>` 是 `agora:<ULID>`）、原因、記錄檔的位置、出口。只用 agora 自己的說法，不寫任何呼叫端的參數名。
  - C-5（防禦，正常流程不應出現）：`[agora] session <id> 已有一筆還沒補存的接續記錄，不覆寫：<路徑>`
- **失敗原因怎麼帶（J-12、J-14）**：原因字串直接寫在 C-8b 那一行，來源是 `recover_pending` 的回傳值（9.3）。既有的 `[agora] 補存 <ULID> 失敗，下次再試：<原因>` 那一行照舊在前面印（文字不改，它對其他指令仍然成立），所以原因會出現兩次；呼叫端只帶回最後一行也看得懂。離線與壞掉不分兩句，原因字串帶出來即可。
- **沒有出口的情況（J-12）**：補存一直失敗時，這個 session 的 `continue`（與 `--fork`）會持續被擋；這是接受的（不丟資料優先）。#608 不加新參數、不加丟棄的路；出口是開新對話，或由人處理那筆記錄。「明確放棄那一段」另開後續的 d。
- **互動模式**（審查者讀到的，我沒有另外驗）：不帶參數的 `agora` 走 `tui.main`，不經過 `main` 的 `recover_pending`；TUI 的接續是再呼叫 `cli.main`／子行程帶 `continue session …`，所以仍然經過 `main` → `recover_pending(only=…)` → `cmd_continue`，C-4 與命令列相同。依據只有 `tui.py` 的兩個呼叫行，沒有追完整的畫面流程。

### 9.5 (b)：目標自己有待補存的內容時，這一次開啟不會命中快路徑

`seen_current` 的本機檢查在目標位於 `outbox_folders` 時回 `None`。補存若寫回了新內容，目標就在 outbox 裡，直到背景上傳確認；所以正式環境（非 inline）下，這一次開啟會走 `_sync_for`（節流同步，可能是一次完整列表）。這不違反 N-1（N-1 說的是命中時），N-2 要求的「存在判斷不用完整列表」由 C-3 達成。7.1 表裡 (b) 的 3 次完整列表全算在 inline 上傳上；非 inline 時的數字**沒驗到**，T-9 要一併量並寫進測試註解。（推論，依 `seen_current` 的 `local()`。）

### 9.6 T-9（J-5）：不改 `calls.log` 的行格式

`calls.log` 一行是一個 JSON 的參數陣列，很多既有測試照這個形狀讀；加欄會改掉行的形狀。另外假 rclone 每次呼叫都是新的行程，它自己的 pid 分不出是誰叫的。定案：

- 首選：測試在行程內包住 `store.Drive._run` 計數（`run()` 是在測試行程裡直接呼叫 `cli.main`），分離的上傳行程不在這個計數裡。不改 `tests/fakes/fake_rclone.py`。
- 行程內計數做不到時的退路：假 rclone 在環境變數開啟時**另寫一個檔**（仿 `FAKE_RCLONE_RECORD_STDIN` 的 `stdin.log`），記父行程 pid 與參數；`calls.log` 不動。包裝腳本是 `exec`，父行程就是呼叫的 agora 行程（讀 `test_cli_sync.py` 的包裝腳本所見）。

### 9.7 J-6：先 `search` 再 `continue` 的前後次數

前景（發指令的行程）裡、每一筆別的 session 的待補存記錄：

| | 現況 | 之後 |
|---|---|---|
| `search` 補存一筆（目標還在） | 完整列表 1、單查 0 | 完整列表 0、單查 1 |
| `search` 補存一筆（目標不在了） | 完整列表 1＋sync 的 1、單查 1 | 相同（先後對調） |
| 接著的 `continue`（別人的記錄已被 `search` 補完） | 0 筆要補 | 0 筆要補 |
| 只跑 `continue`（別人有 N 筆） | 完整列表 N 起 | 0（C-1），印 C-8a |

補存後的上傳列表在非 inline 時不在前景（1.5，推論，T-9 驗）。`search` 自己的節流同步不動。所以 `search` 那一步的完整列表不增加、目標還在時每筆少 1；#611 不因這張單變糟。每筆補存另有 `_collect_new`（問 agent）與 `_wait_target_settled`（目標在 outbox 時最多等 15 秒），這兩項本來就在、這張單不動，是 `search` 在有很多待補存時仍然慢的來源之一（記給 #611）。

### 9.8 PM 的裁定（第二輪，J-7…J-11；已寫進上面各節）

| 裁定 | 內容 | 寫在哪 |
|---|---|---|
| J-7 | C-4 對 `--fork` 也擋，但只擋「來源有未補存、鎖是空的記錄」；來源正在跑時 fork 照現況放行 | 9.4 |
| J-8 | `continue --no-sync` 遇到來源自己的中斷記錄：拒絕，文字請使用者不帶 `--no-sync` 重跑 | 9.4（C-8c） |
| J-9 | C-8a 的 N 只數鎖是空的記錄 | 9.3 |
| J-10 | 主 spec 跟著行為所在的 PR：PR-1（C-4／C-5／C-8b／C-8c）、PR-3（C-1／C-8a）；PR-2 行為不變，不動 spec | 9.11 |
| J-11 | 設計文件、D-44、總圖先以單獨的設計 PR 合（非作者審查後），再派 PR-1 | 9.11 |

### 9.9 契約編號對照（實作報告照這張對到測試名稱）

C-1（9.3 修）、C-2、C-3（9.1 改寫）、C-4（9.4 修）、C-5（9.4 修）、C-6、C-7、C-8（a 的筆數依 9.3）、C-9、C-10、C-11、C-12 不變。新增：

- **#602 的 C-14 基線有意更新（v2.15 補記）**：`tests/unit/test_continue_directed_look.py` 的 `C14_BASELINE` 把各指令的 rclone 呼叫序列釘死；C-3 讓 `edit` 的存在檢查從完整列表變成單查，所以 `edit` 那一格有意更新（PR-2 #623 已改，檔內有註解），其他指令不變。**教訓**：之後凡是釘「呼叫序列或次數」的測試檔（`test_continue_directed_look.py`、`test_recover_pending_608.py`、`test_recover_only_608.py` 的 T-9／T-10、`test_directed_confirm.py` 等），改動 `_lost_in_cloud`、`recover_pending` 或 `Drive` 的呼叫時都要檢查一遍。
- **C-20…C-24**（記錄檔名：不覆蓋、碰撞先留著、改回原名、存檔後的 `_follow`；v2.6 起）的契約文字與測試（T-14…T-20）都在 9.13，這張表不重複；實作報告照 9.13 的契約與測試對。
- **C-19** `recover_pending(report=T)`：T 的補存丟例外 → 回傳那個例外的字串（一行）、記錄仍在；T 補成了、沒有 T 的記錄、`report=None`、`notice_only` → 回傳 `None`；帶不帶 `report`，補了哪些記錄與 stderr 都相同。（測試 T-13。）
- **C-13** `main` 取目標 ulid 不丟例外：`continue` 沒給 id 或給了兩個以上時，`recover_pending` 照 `only=None`、`report=None` 跑，之後的拒絕訊息與結束碼和現況相同。（測試 T-11。）
- **C-15** `continue --fork`：來源的記錄還在而且鎖是空的 → 不開 agent、不建 fork、`EXIT_ERROR`、C-8b（或 C-8c）；來源的記錄被持鎖 → 照現況放行。（測試 T-3f：兩種各一。）
- **C-16** `continue --no-sync`（含 `--fork`）遇到來源自己的中斷記錄 → 不開 agent、記錄原樣、`EXIT_ERROR`、stderr 是 C-8c 而不是 C-8b。（測試 T-3n。）
- **C-17** `AGORA_LOOK_TIMEOUT_SECONDS` 是壞值時 `_lost_in_cloud` 丟 `StoreError`（不回 `False`、不列表）；回應讀不懂時回 `False`、不列表（9.1；T-6 的最後兩格）。
- **C-18** 被擋時那筆記錄不被動到：C-4 拒絕（一般、`--fork`、`--no-sync` 三種）前後，`pending/<來源 ULID>.json` 仍在、bytes 相同；`cmd_continue` 從檢查到丟例外之間不寫、不改名、不刪任何 pending 檔，也不建 `.json.tmp`。（測試 T-12：三種各一，比指令前後的 bytes。）
- **C-14** `_lost_in_cloud` 在 `sessions/` 不存在時回 `False`（T-6 的那一格）；`edit` 與 `continue` 沒命中在這個狀態下不說「雲端沒有」。

無專屬測試的：**C-9**（沒有新參數與結束碼；由 T-3、T-3f、T-3n 的結束碼斷言間接涵蓋）、**C-11**（`search` 的同步與節流不動；既有測試原樣通過即是）、**C-10**（由 T-1、T-3 的「記錄原樣」斷言涵蓋）、**C-12**（現況，不動）。

### 9.10 SOLID 與該層級的檢查

- 單一職責：`_lost_in_cloud` 仍只回答「Drive 上是不是沒有了」；`recover_pending` 多一個範圍參數，不多一個職責；「補誰」由 `main` 依動作決定。符合。
- 開放封閉：沒有新的模組或擴充點；`only` 是既有函式的可選參數，預設值保留現況。符合。
- 介面隔離／依賴反轉：`cli` → `store` 的方向不變；`cli` 用 `store._really_gone` 是既有的用法（現況的 `_lost_in_cloud` 與 `cache.py` 都這樣用），這張單不擴大也不整理它。不新增依賴邊。
- 里氏替換：不適用（沒有繼承）。
- 不符合而接受的：`cli.py` 直接用 `store` 的底線開頭函式（既有）。

### 9.11 PR 切分

每一個單獨合進 main 都不會比現在差；順序由 PM 定，下面是依賴。

| PR | 內容 | 契約 | 測試 | 依賴 |
|---|---|---|---|---|
| PR-1 | 記錄檔名的處理（9.13：`_move_pending` 不覆蓋、`_follow` 先搬後改狀態、`_write_one` 碰撞先留著、`_keep_pending` 加原因、`_restore_pending_name`、存檔成功後的 `_follow` 不丟）＋`recover_pending` 加 `report` 與回傳原因（9.3；仍補全部），`main` 在 `continue` 恰好一個 id 時傳 `report` 並把回傳放進 `args.unsaved_reason`＋`cmd_continue` 的拒絕（含 fork、`--no-sync`）＋`_write_pending` 不覆寫＋C-8b／C-8c；主 spec 的這一部分（J-10）。**單一 PR，可分多個 commit**（J-19） | C-4、C-5、C-8b、C-8c、C-9、C-10、C-15、C-16、C-18、C-19、C-20、C-21、C-22、C-23、C-24 | T-3（先紅後綠，留在 repo）、T-3f、T-3n、T-4、T-5、T-12、T-13、T-14（先紅後綠，留在 repo）…T-20 | 無。**已合**：PR #618（main `b737862`）；實際加了 T-21…T-25（9.13） |
| PR-2 | `_lost_in_cloud` 先單查 | C-3、C-6、C-11、C-14、C-17 | T-6、T-7；`test_recover_pending_608.py` 的 (b)、(f-miss) 改數字；T-10 的 pin；`test_continue_directed_look.py` 的 `edit` 一格 | 無。**已合**：PR #623（main `b9cd33b`）；有動主 spec（C-17） |
| PR-3 | `recover_pending` 加 `only`（`report`、回傳值與 `args.unsaved_reason` 不動）、`main` 多傳 `only`（同一個 ulid）、C-8a；主 spec 的這一部分（J-10） | C-1、C-2、C-7、C-8a、C-12、C-13 | T-1、T-2、T-8、T-9、T-10、T-11；(c1)(c5) 改數字 | 建議在 PR-1 之後（C-1 讓「只補自己的」成為開啟前唯一的補存，C-4 先在比較單純）。**已合**：PR #621（main `899d9f3`）；T-10 pin 住 `search` 現況數字 |

PR-2 **只有 C-17 一處行為變動**（`edit` 在 `AGORA_LOOK_TIMEOUT_SECONDS` 壞掉時由靜默成功變成 exit 2；補存會印失敗、記錄留著；`continue` 本來就先讀這個設定，不變），所以主 spec 加了一個 Requirement 與三個 Scenario（edit、補存、continue）；原寫的「PR-2 行為不變，不動主 spec」不對（v2.15 更正；實作者第一次就為此停下來問）。設計文件、D-44 與總圖先以單獨的設計 PR 合，再派 PR-1（J-11）。PR-1 不切（J-19，理由見 9.13「PR 切分」）。**三個 PR 都已合**：PR-1 #618（main `b737862`）、PR-3 #621（main `899d9f3`）、PR-2 #623（main `b9cd33b`）；#608 已關。PR-2 與 PR-3 的測試預期（T-10、(b)）已由後合的 PR-2 同步。架構師不寫 `openspec/`。

### 9.12 對呼叫端的影響（J-14）

呼叫端指的是替使用者或別的程式執行 `agora continue session <id> …` 的東西（例如開隊員的服務）。agora 不知道呼叫端是誰，下面只用 agora 的說法。

- **什麼情況會被擋**：要接續（或 `--fork`）的 session 在這台機器上有一筆中斷的接續還沒補存（`pending/<ULID>.json` 在、沒人持鎖），而這一次補存沒有成功（離線、agent 端那一段對話的檔不在了、目標狀態確認不了…），或帶了 `--no-sync` 所以沒有補。
- **看到什麼**：結束碼 `EXIT_ERROR`（2），沒有開 agent；stderr 最後一行是 C-8b 或 C-8c，一行裡有 session id、原因、記錄檔的位置與出口。呼叫端把這一行原樣帶回給操作的人就夠。
- **和以前的差別**：以前這種情況會照樣開 agent，而且把那筆記錄蓋掉——接上的是少一段的對話，而且沒有任何提示。現在是被擋，不是悄悄少一段。
- **「帶著原 session 重開」的路都會遇到**：凡是最後落到 `continue` 原 session 的做法（包括切換失敗後退回去接原 session 的回退路徑），在上面的情況下都會被擋。重試只有在原因排除之後才會過；原因排除不了時，不要一直重試。
- **出口**：開新對話（不接續這個 session），由操作的人用交接檔接手；那筆記錄留在原地等人處理，不要刪。#608 不提供「放棄那一段」的參數（J-12；後續另開單）。
- **那筆記錄不會被動到**（C-18）：被擋前後檔案還在、內容相同。
- **不受影響的**：session 正被另一個接續持鎖時仍是 `EXIT_LOCKED`（4）與 `agora-locked <id>` 那一行；`--fork` 在來源被持鎖時照舊放行。
- **沒驗到（v2.5 已有答案，見 9.13）**：補存在失敗之前會不會已經改寫過那筆記錄（例如先存了一部分再失敗），我沒有逐條讀 `_write_one` 之後的路徑；C-18 保證的是 `cmd_continue` 的拒絕本身不動記錄，T-12 用「碰記錄之前就失敗」的替身。實作時若發現補存失敗的路上本來就會改寫記錄，在實作報告列出，不在這張單改它。

### 9.13 記錄的檔名：不覆蓋、碰撞先留著、補存沒補成就改回原名（J-15、J-17；v2.6 整節重寫）

PR-1 實作者發現的既有問題，在 C-4 依賴的路上；與 C-4、C-5 同一個 PR（見「PR 切分」）。以下的碼我自己讀過（`src/agora/cli.py`，main `12dd27e` 之後的 main；行號同 main）。

**事實**
- **事實 1**：`_write_one`（`cli.py:1418`）一開始就 `_follow(run, target_id)`（1431；撞到競爭時 1465 再一次），`_follow`（1297）先更新 `run.target`、再呼叫 `_move_pending`（1043），後者 `os.rename(path, <目標>.json)`（1056）。這在 `_save_continue`（1455）**之前**；存檔成功之後還有一個 `_follow(run, saved[0], note=False)`（1481）。`_follow` 只有 `_write_one` 在用，而 `_write_one` 被週期寫（持鎖）、最後一次寫回（持鎖）、補存（`recover_pending`，`_Run(lock=None)`，`cli.py:2048`）三處共用。
- **事實 2（覆蓋）**：`os.rename` 遇到已存在的目的檔會無聲取代。補存 A 的記錄時若 A 要救援到 B，而 `pending/B.json` 是 B 自己未補存的記錄，B 的記錄被取代，成功後 `run.pending.unlink` 再把它刪掉，B 自己那一段不在任何地方（實作者的暫存測試；我從碼確認路徑，沒有重跑）。
- **事實 3（C-4 漏看）**：改名之後存檔若失敗，A 的記錄跑到 `pending/B.json`，C-4 看 `pending/<來源 ULID>.json` 看不到。（讀碼推得，沒有重現。）
- **事實 4（v2.5 的前提是錯的；我重現過）**：`recover_pending` 的 `_Run(lock=None)` 只是 `_Run` 沒有 fd，**flock 仍由 `with f:`（2030–2055）持著**，鎖在 inode 上，改名不換 inode。我在暫存目錄、不改 `src/`，用與審查者同一種做法：先對 `pending/A.json` 取 flock，再呼叫 `cli._move_pending`，之後呼叫 `store.continuing`：

  ```
  held, B absent (recover today)          -> 01B  continuing(A)=False continuing(B)=True
  held, B own record present (overwrite)  -> 01B  continuing(A)=False continuing(B)=True   （B 的 bytes 變成 A 的）
  NOT held, B absent                      -> 01B  continuing(A)=False continuing(B)=False
  ```

  所以補存期間的改名**有**買到東西：`continuing(B)` 為真，P4 保護（`delete`、`pull --not-exist-delete`、sync 的「接續中不刪」、`search` 的 `locked`、`cache.py:230`）看的是真正被寫的 session。v2.5 的 C-21「補存不改名」會在補存存檔的那段時間拿掉它；撤回。

**選項與後果**（`continuing()`／C-4／C-18／持鎖週期寫）

| 選項 | 補存期間 `continuing(B)` | 補存失敗後 C-4 | C-18 | 持鎖週期寫 | 判斷 |
|---|---|---|---|---|---|
| a. 補存不改名（v2.5 的 C-21） | 假（拿掉 P4） | 看得到（名字沒動） | 成立 | 不受影響 | 否：拿掉 P4 保護 |
| b. C-4 改看每筆記錄內容的 `agora_id` | 真 | 看得到，但 `cmd_continue` 每次都要讀完 `pending/` 所有記錄 | 成立 | 不受影響 | 否：把「別人的記錄不讀」的規矩從補存挪到每次開啟；失敗後記錄仍在別人的名字底下，`continue B` 要另外處理 |
| c. 補存的改名移到存檔成功之後 | **存檔那段是假** | 看得到 | 成立 | 不受影響 | 否：窗口正好是存檔 |
| d. **保留改名；不覆蓋；碰撞就先留著；補存沒補成就改回原名**（採用） | 真（同現況） | 看得到（名字改回來了） | 成立（改回後 bytes 與名字都同前） | 行為同現況，碰撞時改成「先留著」 | 採用 |

**決定**（採 d；v2.7 照 J-18 修）
1. **`_move_pending` 不取代既有檔（C-20）**：用 `os.link(舊, 新)` 再 `os.unlink(舊)`；`link` 在目的檔存在時以 `FileExistsError` 失敗，是原子的不覆蓋。
   - 目的檔存在 → 丟新的例外 `PendingNameTaken`（`cli.py` 內的小類別，不是 `OSError` 的子類，免得被別處的 `except OSError` 吞掉）。這是**唯一**會丟的情況。
   - **N4（硬連結不支援）與 M2（`link` 成功、`unlink` 失敗）一律降級成「留在原名」**：`link` 因別的 `OSError` 失敗，或 `unlink` 失敗（先把新名字 `unlink` 還原），都**不丟例外**，回傳舊路徑，印一行 `[agora] 記錄無法改名（<原因>），留在 <原路徑>`。寫回照常往目標走；代價只是 `continuing(<目標>)` 這次沒有跟上（退回到「鎖在原名」），救援接續不會因此在最後寫回炸掉。還原也失敗時（兩個名字同 inode）同一行訊息帶出兩個路徑；仍回傳舊路徑、不丟。
   - 簽名不變，回傳「記錄現在的路徑」。
2. **`_follow` 先搬檔、後改狀態（C-22）**：`_move_pending` 丟 `PendingNameTaken` 時，`run.target`、記錄器標籤、`first_note`、`run.pending` 都沒變（現況是先改 `run.target`）。簽名不變。
3. **碰撞就先留著（C-23；M1、M3）**：`_write_one` 在存檔**之前**的兩處 `_follow`（1431、1465）遇到 `PendingNameTaken` → 當成「這次不寫」：`run.pending_kept = True`、不暫存、不存檔，`run.kept_reason` 是 `目標那邊另有一筆還沒補存的記錄（<目標 id>）；請先讓它補存完（對它執行 continue，或執行任何不是 continue 的指令），再重跑 continue`（J-18 N3：寫明誰先補），並印一行 `[agora] 目標 <目標 id> 那邊另有一筆還沒補存的記錄，這筆先留在 pending，下次補存會再試`（週期寫時仍是「這一輪先不寫、交給最後一次寫回」）。理由：
   - M1：碰撞時不寫，同一輪不會有兩筆不同來源的記錄各自往 B 寫；`A.json`、`B.json` 依序處理，B 自己的先補完、刪掉，下一輪 A 再改名、再寫（A 之後寫到 B 是既有的「新的蓋舊的」P3）。
   - M3：碰撞時鎖留在 `A.json`、這一輪沒有往 B 寫，沒有「寫回指向 B 但保護沒跟上」的時刻；`continuing(B)` 與碰撞前相同。沒有碰撞時行為同現況。
   - 不採「碰撞照樣寫到 B」：B 會被兩筆記錄競寫，A 的保護沒跟上。代價：A 晚一輪補存，`continue A` 在這期間被 C-4 擋下，訊息是上面那個原因。
   - **N3 的殘留**（PR-3 之後才成立；PR-3 之前每個指令開頭都跑完整的 `recover_pending`，B 的記錄通常在同一個指令裡就補完）：`continue A` 擋在 `only=A`，自己不會補 B 的記錄；原因文字已寫明要「對 B 執行 continue 或任何不是 continue 的指令」才補。若 B 的記錄自己一直補不成，A 一直被擋；出口是 J-12 的「開新對話」，A 的記錄留著不刪，不丟資料。
4. **存檔成功之後的 `_follow`（1481）不丟（C-24；N2）**：此時內容已存（`run.last_md5`、`run.wrote` 已設）。這一處遇到 `PendingNameTaken` 或 `OSError` → 吞下，`run.target` 照樣改成 `saved[0]`（`_follow` 例外時不動 `run.target`（C-22），所以這一處呼叫點要自己設，不靠 `_follow`）、記錄留在現在的名字（結尾照舊刪現在的名字），不丟例外、不印訊息。可達性很低（只有 `saved[0] != run.target`，即鑄新 ULID 時才改名，而新 ULID 不會有待補存記錄），寫進契約是為了不讓「已存」被一個改名失敗翻成失敗。
5. **記錄名字改回原名（`_restore_pending_name`；C-21；N1 (a)）**：新的小函式 `_restore_pending_name(run)`：若 `run.pending` 的名字不是 `run.record["agora_id"]` 的 ulid，就 `_move_pending(run.pending, run.lock, run.record, run.record["agora_id"])` 改回；**不丟例外**（`PendingNameTaken`、`OSError` 都吞下並印 `[agora] 記錄留在 <路徑>，不要刪`）。**兩個函式、三個分支**的呼叫（不是三處各寫一份）：
   - `recover_pending`：補存丟例外，或結束時 `pending_kept`；
   - `cmd_continue` 的最後寫回：`_final_write` 丟例外（在 `raise` 之前，`cli.py:2490–2497`），或結果是 `pending_kept`（在 `lock.close()` 之前，我們還握著鎖）；
   - 週期寫**不改回**（agent 還在跑、鎖在、名字跟著鎖；最後一次寫回會處理）。
   補存或最後寫回成功就照舊刪掉現在的名字。保證（**改回成功時**）：沒補成的最後寫回與補存，結束後 `pending/<來源 ULID>.json` 在、bytes 不變（C-4、C-18 成立）。改回失敗（原名已被別的記錄佔用）時：原名底下的是**別人的記錄**，C-4 以它擋住 `continue <來源>`；我們的記錄留在目標名下，由補存之後處理，不丟內容。
6. **N1 (b) 被殺、(c) 並行：接受為殘留風險，理由如下**（我讀了 `cmd_continue` 的順序：`_refuse_cross_agent_source` → `seen_current` →（沒命中才）`_sync_for`＋`_refuse_if_gone` → `store.continuing` → C-4，`cli.py:2285–2303`）：
   - **只在「記錄被改到目標名下」時才有**，而改名只發生在目標 ≠ 來源：來源已不在雲端（被刪）而救援／鑄新，或這個 run 先前已把工作另存成別的 session（`saved_as`）。來源不在雲端時，`continue A` 在 `seen_current` 沒命中（單查說不在）→ `_sync_for` → `_refuse_if_gone` 多半先擋下，到不了 C-4（**例外**：`_lost_in_cloud` 拿不到列表時回 `False`（`cli.py:343–346`），標記說還在、Drive 這一刻說不知道時會放行，這也列為殘留，結論不變）。真正漏的只有「來源仍在雲端、而記錄已改到目標名下」的組合，例如 `saved_as` 之後 A 又在雲端出現；我沒有重現，也不認為常見。
   - (b) 被殺在 `link`／`unlink` 之後、存檔之前：記錄留在 `B.json`，沒有鎖，內容沒丟；任何不是 `continue` 的指令的 `recover_pending` 會處理它（**帶 `--no-sync` 的指令除外**：只印提示、不補）。這是現況就有的行為，不是 #608 引入，也不是 C-4 引入的新缺口（沒有 C-4 時它更糟：根本沒人擋）。
   - (c) 並行：**窗口不是一次存檔，而是「第一次改名到這個 run 結束」**。持鎖的週期寫（`check_drive=False`）與最後一次寫回也會改名（事實 1、決定 3），改名之後 `pending/A.json` 不在、鎖在 `B.json` 上，直到結尾 `unlink` 之前，`continuing(A)` 與 C-4 的名字判斷整段都看不到 A（補存只是其中最短的一種）。另一個 `continue A` 只要通過 `seen_current` 與 `_refuse_if_gone`（A 仍在雲端、而這個 run 的 `saved_as` 已指到 B；A 已不在雲端時會被擋），就會開第二個 run，兩個 run 都寫 B，後寫的蓋掉先寫的（P3）。**這段殘留我（PM 在 J-20 同意）接受**：main 現況同樣（改名時機相同、也沒有 C-4），#608 沒有讓它更差，不是新的丟資料路徑；可達性要 A 仍在雲端且 `saved_as` 指到 B，是推論、沒重現。
   - 要完全封住得讓 C-4 去讀別人記錄的內容（動 C-1），或改名後在原名留指向新名的連結（改變 `glob("*.json")` 的語意）；兩者的代價都比殘留風險大，不採。
7. **不改**：`_write_pending` 的對外介面（建立時不覆寫是 **PR-1 的 C-5**，v2.11：取名改用 `link`，見 9.4）、`_save_continue`、`_write_target`、`store.continuing`、命令列參數（沒有新增）。
8. **實作 PR-1 時與本節的偏離（v2.11 補記；結構審查已接受）**：
   - **`run.origin`**：`_restore_pending_name` 改回的是「這一輪開始時 `run.pending` 的名字」（`_Run.origin`），不是 `agora_id` 的 ULID 名。真實記錄的名字都是 ULID，行為相同；它讓既有測試（記錄存成 `pending-<b>.json`）不被搬到 `<b>.json`。**殘留（v2.12 照 J-27 寫明；實作缺口另開 #619，不在 #608）**：改回失敗而記錄留在目標名下之後，（a）`pending/<來源>.json` 若已被別的記錄佔用，C-4 以那筆擋住；（b）**之後佔用者消失、而我們的補存又失敗時，C-4 看不到這筆記錄**（C-4 只看 `pending/<來源 ULID>.json`），`continue <來源>` 會照常開 agent；（c）下一輪的 `origin` 就是目標名，**不會自動搬回來源名**（本節原先寫的「每輪再試改回」實作沒有做，已刪）。記錄本身不丟：補存成功時刪現在的名字，失敗就留著。觸發要同時有「改回時原名被佔」與「佔用者之後消失而補存仍失敗」，可達性是推論，沒在多 session 情境重現。修法方向（#619 決定）：改回時以記錄的 `agora_id` 推原名並每輪再試，或讓 C-4 認得這種記錄；兩者都要動既有測試的 `pending-<b>.json` 命名。
   - **`new_path == path` 直接回傳**（`_move_pending`）：改回失敗後同一筆記錄已在目標名下，`_follow` 會試著搬到自己的名字，沒有這一行 `link` 會對自己丟 `PendingNameTaken`。測試 T-21。
   - **來源檔不存在也降級**：`_move_pending` 的 `link` 遇到任何 `OSError`（含來源不見的 `FileNotFoundError`）都回舊路徑、不丟（印「記錄無法改名」，對這一種不精確）；`cmd_continue` 結尾改 `run.pending.unlink(missing_ok=True)`。理由：讓寫回失敗只會丟掉這一輪的存檔，降級至少讓內容存進去。測試 T-24。極窄競爭（`link` 成功後來源被別人刪、還原時把最後一個名字也刪掉）：被刪的是別人已處理完的記錄，不算新的丟資料；沒驗到。
   - **`_collided` 回傳碰撞前的目標 id（`run.target`）**：碰撞時沒有存任何東西；`fork` 的最後寫回在 `pending_kept` 時印「fork 已存成 <target>」，`run.target` 是 fork 自己的 id，比解析出的 B 正確。
   - 可選的低：`PendingNameTaken` 定義在使用它的 `_move_pending` 之後（`cli.py:1110` 對 `1068`），執行期沒問題，順序要不要調由後續改動順手決定。

**`_follow` 共用的影響**：持鎖路徑（週期寫、最後一次寫回）在沒有碰撞時的行為與現況相同；不同處有（i）碰撞時先留著（原本是覆蓋 B 的記錄），（ii）`_move_pending` 因 `link` 不支援或 `unlink` 失敗而降級時，名字留在原處、`continuing(<目標>)` 沒跟上，（iii）`_follow` 丟 `PendingNameTaken` 時 `run.target` 不再先動，（iv）持鎖的最後寫回沒補成時多一步改回原名。`_repair_pending`（靠 inode 找回名字）、結尾的 `unlink` 不受影響。

**契約**（每條可驗收）
- **C-20** `_move_pending(path, lock, record, new_id)`：目的檔 `<new_id>.json` 不存在 → 回傳新路徑，內容與 inode 同前，原名不在。目的檔存在 → 丟 `PendingNameTaken`，兩個檔的 bytes 都同前。`link` 因別的 `OSError` 失敗、或 `unlink` 失敗 → **不丟**，回傳舊路徑，新名字不在（`unlink` 失敗時已還原）、原名在、bytes 同前，stderr 有 `記錄無法改名`。
- **C-21** `_restore_pending_name(run)`：記錄在這一輪被改過名之後，`recover_pending` 補存丟例外或 `pending_kept`、或 `cmd_continue` 的最後寫回丟例外或 `pending_kept` → 補存存檔當下 `store.continuing(<目標>)` 為真；結束時依改回的結果分兩支：**改回成功**：`pending/<來源 ULID>.json` 是我們的記錄、bytes 同前，`pending/<目標>.json`（若原本沒有）不在。**改回失敗**（原名已被別的記錄佔用，或 `OSError`）：不丟例外、印 `[agora] 記錄留在 <路徑>，不要刪`；我們的記錄留在目標名下、bytes 同前，原名底下若有檔，那是別人的記錄、bytes 同前（C-4 以它擋住 `continue <來源>`；決定 5）。補存成功 → 原名與目標名都沒有這筆記錄；目標名原本有別的記錄時它仍在、bytes 同前。持鎖的週期寫不改回。
- **C-22** `_follow(run, target_id)`：`_move_pending` 丟 `PendingNameTaken` 時 `run.target`、`run.pending`、`first_note`、記錄器標籤都同前；例外往上丟。
- **C-23** `_write_one` 在存檔前的 `_follow` 遇到 `PendingNameTaken` → 回「沒寫」，`run.pending_kept` 為真、`run.kept_reason` 是 N3 那一句（含目標 id）、沒有暫存也沒有存檔；兩個記錄檔 bytes 同前；`run.pending` 仍是原名。`recover_pending(report=A)` 因此回傳那一句（接 C-19）。
- **C-24** 存檔成功之後的 `_follow`（`saved[0]`）遇到 `PendingNameTaken` 或 `OSError` → 不丟、不印；`run.last_md5`、`run.wrote` 已設，`run.target` 是 `saved[0]`，`run.pending` 是現在的名字；`_write_one` 回傳已存的結果。

**測試**
- **T-14（C-20、C-23；先紅後綠，留在 repo）**：實作者的覆寫情境：A 的記錄要救援到只在 outbox 的 B（`_stage_rescue`），`pending/B.json` 是 B 自己的未補存記錄（可辨認的標題）。跑 `cli.recover_pending()`：`pending/B.json` bytes 同前、`pending/A.json` 在且 bytes 同前、沒有存檔、stderr 有碰撞那一行。現況 B 的記錄被取代，所以紅。再讓 `B.json` 先補存完（刪掉）後第二次 `recover_pending`：A 補成、`pending/` 空。（M1）
- **T-15（C-21；H1）**：同一情境但 B 沒有自己的記錄；替身在 `_save_continue` 內記錄 `store.continuing(B)` 並丟例外。斷言：存檔當下 `continuing(B)` 為真（P4 沒被拿掉）；結束後（改回成功）`pending/A.json` 在且 bytes 同前、`pending/B.json` 不在。再加一格改回失敗（原名先被另一個檔佔走）：不丟例外、stderr 有 `記錄留在`；原名底下的檔（別人的記錄）bytes 同前，我們的記錄在 `pending/B.json` 且 bytes 同前。兩格都接著 `continue A` 被 C-4 擋下（`EXIT_ERROR`、沒有開 agent）。
- **T-16（C-20 單元）**：`_move_pending` 四種：目的檔不存在（改名、inode 同；守護，現況綠）、存在（丟 `PendingNameTaken`、兩檔不動）、`os.unlink` 被替身弄失敗（回舊路徑、新名字不在、原名在、有訊息；M2）、`os.link` 被替身弄成 `OSError`（回舊路徑、有訊息；N4）。
- **T-17（C-22、C-23；持鎖路徑；M3）**：持鎖的 `_Run`，`pending/B.json` 在：`_write_one`（週期，`check_drive=False`）與最後一次（`check_drive=True`）各一：`pending_kept` 為真、`run.target` 與 `run.pending` 同前、`continuing(A)` 仍為真、`continuing(B)` 的值與呼叫前相同、兩檔 bytes 同前、沒有存檔。另一格 `B.json` 不在：改名成功、`continuing(B)` 為真（守護）。
- **T-18（M1；順序）**：`pending/` 有 `A.json`（要寫到 B）與 `B.json`（B 自己的）。`recover_pending()`（`only=None`）一輪：不論 A、B 的檔名順序，過程中沒有任何一筆記錄被取代。**v2.11 的預期（實作 PR-1 後修正）**：B 在本機索引裡（A 的存檔解到 B），B 自己的記錄在假 agent 上補不成（`ses_x` 不在），所以**兩種排序都會碰撞**：A 的移動遇到 B 的記錄 → `_collided`、A 先留著；兩筆記錄都在、bytes 同前、stderr 有碰撞那一行（原先寫的「B 自己的先補存、A 同輪補成」只在 B 的記錄補得成時才發生）。B 的記錄處理掉（測試裡手動移除）之後，下一輪 A 補成、`pending/` 空。（用 ULID 的字母順序造兩種。）
- **T-19（C-24；N2）**：存檔成功後的 `_follow` 以替身丟 `PendingNameTaken`（另一格 `OSError`）：`_write_one` 仍回傳已存的結果，`run.last_md5`、`run.wrote` 已設，`run.target == saved[0]`，沒有例外。
- **T-20（C-21 的最後寫回；N1 (a)）**：`cmd_continue` 持鎖跑完 agent，最後寫回時目標已改到 B（救援）而 `_save_continue` 的替身丟例外：例外照舊往上丟（`main` 轉 `EXIT_ERROR`），結束後 `pending/A.json` 在且 bytes 同前、`pending/B.json` 不在（改回了）；另一格 `pending_kept`：同樣改回。
- **T-21（J-22；對應 `new_path == path`）**：B 已入索引、記錄以 B 的名字存、`agora_id` 是 A：`_write_one` 要存成功、`run.pending` 仍是 B、`pending_kept` 為假；拿掉那個分支要紅。
- **T-22（J-23、J-25；C-5 原子取名）**：測試替身同時包 `os.link` 與 `os.rename`，在真的呼叫之前（armed 一次）把另一筆記錄寫到 `path`：`_write_pending` 拒絕、不取代、tmp 被收掉；真碼綠，換成 check-then-rename 的突變要紅。
- **T-23（C-5 的退回路徑）**：`os.link` 被替身弄成 `OSError`（沒有硬連結）：記錄照舊寫成、上鎖。
- **T-24（J-24；來源檔不存在也降級）**：來源記錄在 run 期間不見：存檔成功、exit 0、輸出新 id。
- **T-25（J-26；C-21 的 kept 分支）**：`recover_pending` 時 `_final_write` 走 `_keep_pending`（已先移到 B 的名字）：記錄回到來源名、bytes 同前、回報 kept 原因；拿掉 `recover_pending` 的 kept 分支的 `_restore_pending_name` 要紅。
- 全部放 `tests/unit/test_pending_rename_608.py` 與 `test_unsaved_refuse_608.py`；T-14 先紅後綠。T-21…T-25 是實作時依審查補的（J-22…J-26）。

**PR 切分（J-19：不切，單一 PR-1）**
- v2.7 曾切成 1a（本節）→1b（C-4、C-5…）；確認審查的 H-A 指出 1a 單獨合會讓 main 多一條丟記錄的路，v2.8 撤回。PR-1 可以分多個 commit，但只開一個 PR；若實在太大，由審查者與 PM 再判斷，不預先切。
- **為什麼「改回原名」與 C-4、C-5 必須同一個 PR 合**（H-A 的兩個情境）：
  1. 改回原名之後，`pending/<來源>.json` 是**沒有鎖**的殘留記錄。現況 `cmd_continue` 在 `_start_child`（`cli.py:2323`）之後才 `_write_pending`（2360），中間沒有檢查那個名字是否已有記錄（C-4 還沒有）；`_write_pending` 只檢查鎖（`store.continuing`，1029），對未鎖的既有檔直接 `os.rename(tmp, path)`（1038）覆寫（審查者在暫存副本重現：未鎖的殘留記錄被新記錄取代）。所以沒有 C-4／C-5 時，改回原名**製造**了下一次 `continue A` 會覆寫的殘留（現況同一個失敗停在目標名下、不會被 `_write_pending(A)` 碰到）。
  2. 碰撞先留著（C-23）：`A.json`、`B.json` 同在，A<B 時 A 先被留著、B 補完刪掉，接著沒有 C-4 的 `cmd_continue` 通過、`_write_pending(A)` 覆寫 A 的殘留。現況是 A 的救援覆寫 B 的記錄；丟的對象換了，沒有更好。
  - N4 的降級（硬連結不支援，記錄留在原名）同樣落在情境 1。
  - 結論：C-21（改回原名）、C-23（碰撞先留著）依賴 C-4（開 agent 前看 `pending/<來源>.json` 存在就拒絕）與 C-5（`_write_pending` 不覆寫）才安全；它們一起合。兩者只用檔名，不讀別人的記錄內容，不違反 C-1。
- PR-2、PR-3 不變，不重做 PR-1 的介面。

**SOLID**：改名政策仍只在 `_move_pending`；碰撞的處理在 `_write_one`（已管「這次不寫」的 `_keep_pending`）；改回原名集中在 `_restore_pending_name`，兩個呼叫端不各寫一份；補存的善後仍在 `recover_pending`。新增一個小例外類別、一個 `kept_reason` 欄位、一個小函式；沒有新的依賴方向、模組或命令列參數。

**風險與沒驗到**
- **（v2.12）改回失敗後 C-4 看不到這筆記錄、佔用者消失後也不會自動搬回**：見決定 8 第一條；#619 處理。
- **（v2.11）`link` 與 `unlink` 之間被殺**：`_move_pending` 或 `_write_pending` 在 `link` 成功、`unlink` 之前行程死掉，留下同一個 inode 的兩個名字（`_move_pending`：來源名與目標名；`_write_pending`：`*.json` 與 `*.json.tmp`）。前者下一輪補存會各處理一次，**可能存出兩份內容相同的 session**（第二次是否只是重寫同樣內容、還是多出一份，沒驗）；後者 `*.json.tmp` 不被 `*.json` 匹配、一天後清，無害。記錄不丟，列為殘留。
- N1 (b)、(c) 的殘留見決定 6（含 `_lost_in_cloud` 拿不到列表時放行）；(b)(c)(N1 的收窄) 都是讀碼推論，沒有重現。
- 硬連結不支援的檔案系統沒驗，也沒查 worker 的檔案系統；降級後的行為只由 T-16 的替身驗。
- 事實 2、3 的重現是實作者的暫存測試（我沒重跑）；事實 4 是我的暫存探針，只驗了鎖與改名的關係。
- 1481 可達性（C-24）是推論。
- `link` 與 `unlink` 都失敗時的兩個名字：下一輪補存各處理一次，第二次是否只是重寫同樣內容是推論，沒驗。

### 9.14 收尾：殘留、後續與沒驗到的（v2.15；三個 PR 都已合，#608 已關）

**殘留與後續單**
- **#619（以 not planned 關閉；PMO 裁示「關閉＋補說明文字」，零行為變更）**：改回原名被別的記錄佔用後，記錄留在目標的名字底下；佔用者消失後也不會自動搬回來源名（9.13 決定 8 第一條）。此時 **C-4 看不到那筆記錄**（雙重失敗：改回時原名被佔用，加上之後佔用者消失而補存仍失敗；資料不丟；可達性是推論，沒有在真機重現）。遇到時 `continue <來源>` 可能照常開起 agent 但缺那一段；**使用者的出口是開新對話（不接續該 session），並由人處理 `pending/` 裡那筆記錄（記錄不要刪）**。**具體做法**：跑**不是 `continue`、也不帶 `--no-sync` 的指令**（例如 `agora list`、`agora import`、`agora search session --strict --limit 1`；`continue <來源>` 的 `only` 限制在來源自己的記錄，改不到目標名下那筆；它們的 `recover_pending` 會處理停在別人名字下的記錄，9.13 決定 6 的 N1 (b)），補成就消掉，補不成就留著由人處理；`search --no-sync` 只印提示、不補，不是出口。同一段文字也在 9.4 的 C-8b 旁。#619 的設計分支（`arch/619-design`，v1…v3）與報告保留作為紀錄、不實作。
- **`store._really_gone` 提公開入口**：`cli.py`（`_lost_in_cloud`）與 `cache.py:242` 都在跨模組呼叫私有名；另開 d 單 #624，會動 `store.py`，所以不在 #608。
- **T-23 缺段頭註解**：`tests/unit/test_pending_rename_608.py` 的 `test_t23_…` 前少了與其他 T 一致的段頭註解；下一個動到那個檔的實作 PR 順手補（#619 已關）。
- **總圖版本字樣**：`docs/architecture/overview.md` 的版本字樣隨設計版本更新（v2.15）。
- 可選：`PendingNameTaken` 定義在使用它的 `_move_pending` 之後（9.13 決定 8）。
- 不在範圍、另開：明確放棄一段（J-12）。

**設計「沒驗到」清單（實作完成後仍成立）**
1. 真的 rclone 對 `sessions/` 不存在的回應（C-14 只用假 rclone）。
2. 沒有硬連結的檔案系統：`_move_pending` 的降級與 `_write_pending` 的退回路徑只有測試替身（T-16、T-23）；worker 的檔案系統是否支援也沒查。
3. `link` 與 `unlink` 之間被殺：留下同 inode 的兩個名字，下次補存可能存出兩份同內容 session（9.13 風險）。
4. 改回失敗後 C-4 失效（#619）。
5. `_unheld` 與別的行程同時探鎖（9.3 提過的競爭）。
6. 非 inline 上傳的數字（T-9 只數了行程內的呼叫，背景上傳行程沒分開數）。
7. 互動模式（`tui.main`）：只讀到呼叫行，沒有跑。
8. 另：真實 Drive、真實 agent session 上的覆寫與補存，一律只在假 rclone／`SyncAgent` 驗過。
