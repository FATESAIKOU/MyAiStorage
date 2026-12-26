# #797：outbox 批次離線時補印 `agora-remote-offline`

基底 `5eb07dc0`。設計作者：架構師（claude-sonnet-5-6），需非作者審查。

## 0. 判斷點（作者提議、PM 未指示）

| # | 提議 | 理由 |
|---|---|---|
| J-1 | 範圍除了工單寫的 lease 定向查，也含批次的列表、copy 與 copy 後確認 | 同一個根因；`test_push_stderr_792.py:104` 的註解寫「現況，#797 會改」指的是 copy |
| J-2 | `push --all` 不改（不印、結束碼不動） | README:222 已定 |
| J-3 | `capabilities.version` 不升 | 行格式與欄位不變，只是多一些情況會印 |

## 1. 現況（實測，`FAKE_RCLONE_FAIL`，outbox 裡有一筆更新）

| 情況 | exit | marker |
|---|---|---|
| `push <id>`，查詢離線，沒看過租約 | 2 | 只有 `agora-upload-failed` |
| `push <id>`，查詢離線，看過租約 | 8 | 只有 `agora-lease-unverified` |
| `push <id>`，copy 離線，看過租約 | 8 | 只有 `agora-lease-unverified`（見 §7） |
| `push <id>`，走整庫列表（`DIRECTED_BATCH_MAX=0`） | 8 | 已有 `agora-remote-offline` |
| `push --all`，查詢離線 | 8／3（看過／沒看過） | 沒有 `agora-remote-offline` |

原因：`upload_batch` 只回「還在等的 ULID」，`StoreError` 在批次裡被 `say` 掉；`cache.push` 丟出的「仍在 outbox」沒有 `__cause__`。README:247 說定向列表離線會印這行，第一、二列與它不符。

## 2. 決定

- `push_outbox`／`upload_batch` 的簽名與回傳型別**不變**。
- 原因走行程內的旁表，比照 `publish.REFUSED`。
- 印的人仍只有 `cache.push`（D-798-1 的四個生產者不增加），行格式不變。
- 結束碼**全部不變**（2／7／8；`--all` 照舊）。

## 3. 模組與介面

**`publish.py`**

```python
OFFLINE: dict[str, int] = {}   # ULID -> rc；這一輪批次因離線而留在 outbox

def note_offline(ulids: Iterable[str], err: object) -> None
```

`err` 是 `StoreError` 且 `store.classify(err) == "offline"` 時寫入（`returncode` 為 None 記 -1）；其他一律不記、不丟例外。`refuse` 在 `publish.py:118` 拿到 refusal 時呼叫 `note_offline([ulid], refusal.__cause__)`（`lease.gate` 已保留 cause）。

**`store._upload_batch`**：只在下列失敗點各加一行 `publish.note_offline(...)`，控制流程不改。

| 行（`store.py`） | 失敗 | 傳入 |
|---|---|---|
| 3365 | 第一段定向查 | `[ulid], look.error` |
| 3421 | 第一段整庫列表（要在 `updates = []` 之前） | `updates, remote` |
| 3516 | 第二段定向查 | `[ulid], look.error` |
| 3597 | 第二段整庫列表 | `pending, again` |
| 3884 | copy 段 | `entries, e` |
| 3912 | copy `session.md` | `entries, e` |
| 3969 | copy 後定向確認 | `[ulid], unconfirmed[ulid]` |
| 3988 | copy 後整庫確認 | `[ulid], listing_error` |

**`cache.push`**

- `cache.py:382` 的 `push_outbox` 之前 `publish.OFFLINE.clear()`（寫讀同一個擁有者）。
- `cache.py:481`：`_offline_error(e)` 有值照舊；**否則**，若該 id 在 `OFFLINE` 且仍在等（`(ulid in staged and ulid in left) or _waiting(paths, ulid)`），印 `agora-remote-offline agora:{ulid} rc={rc}`。每個 id 最多一行，順序在 `agora-upload-failed` 與 `agora-lease-*` 之前。

依賴方向：`store → publish`（既有的函式內 import）、`publish → store`、`cache → publish`（都是既有的邊），沒有新邊。

SOLID：S 符合（`publish` 本來就放這次行程的發布判定）；O 符合（既有簽名不變）；L 不適用；I 符合（一個表、一個函式）；D 符合（無新相依）。弱點：行程全域狀態，沿用 `REFUSED` 的既有做法。

## 4. 精簡與被捨棄的方案

重用：`publish.REFUSED` 的模式、`store.classify`、`cache.push` 既有的印出點。估計實作約 25 行、測試約 120 行。

| 方案 | 不採的理由 |
|---|---|
| `push_outbox` 改回傳 `{ulid: 原因}` | 改到 `background.py:231`、`cache.py` 兩處呼叫與既有測試 |
| `cache.push` 讀 `outbox-errors.json` | 沒有 rc、要改格式；寫失敗只警告；補 `rec.failed` 會改 `--all` 的結束碼 |
| `Drive` 記「最後一次離線 rc」（只改一處） | 批次級歸因，會把離線標到因別的理由留下的 id |
| 批次裡直接印 | 多一個生產者，背景上傳器也會印進 `upload.log` |

## 5. 介面契約

前置除另述外：outbox 裡有 U 的更新、U 在 mirror、`push session agora:U`、假 rclone 的失敗字樣算離線。

| # | 輸入 → 輸出 | 轉紅測試（`tests/unit/test_push_stderr_792.py`） |
|---|---|---|
| C-797-1 | 沒看過租約、查詢離線 → exit 2；`agora-remote-offline agora:U rc=1` 恰一行，在 `agora-upload-failed` 之前；條目仍在 | `test_c797_1_batch_look_offline_unmanaged`（現況紅） |
| C-797-2 | 看過租約、查詢離線 → exit 8；該行恰一行，在 `agora-lease-unverified` 之前；無 `upload-failed` | `test_c797_2_batch_look_offline_managed`（現況紅） |
| C-797-3 | 沒看過租約、copy 離線 → exit 2；兩行 marker 各一 | 改寫 `:104` 那一支並刪掉「現況」註解（現況紅） |
| C-797-4 | `lease.gate` 的 refusal 其 `__cause__` 是離線 `StoreError` → `publish.OFFLINE[U] == rc`；cause 是 None 或非離線 → 沒有 U | `test_c797_4_gate_offline_cause_is_noted`（直接測 `publish.refuse`；現況紅） |
| C-797-5 | 查詢失敗但字樣不算離線 → 沒有 `agora-remote-offline`，結束碼同 C-797-1／2 | `test_c797_5_other_failure_no_offline_line`（護欄） |
| C-797-6 | `DIRECTED_BATCH_MAX=0`、查詢離線 → 仍恰一行 | `test_c797_6_listing_branch_one_line`（護欄：`elif` 寫成 `if` 轉紅） |
| C-797-7 | 同一行程：先離線 push，再一次因非離線原因留在 outbox 的 push → 第二次沒有該行 | `test_c797_7_offline_note_does_not_leak`（拿掉 `clear()` 轉紅） |
| C-797-8 | `push session --all` 查詢離線 → 無該行；exit 8／3 同現況 | `test_c797_8_drain_unchanged`（護欄） |

§3 表中第二段與 copy 後確認的四列另需至少一支讓第一段成功、後段離線的測試（替身讓第二次 `_confirmation_look` 失敗）：`test_c797_9_late_look_offline_prints_line`。

測試策略：單元層，沿用 `test_lease_exit_695` 的假 rclone；驗收門檻由 PM 定。動到 `store.py`，實作者推之前跑全部單元測試。

## 6. README

只改 README:247 這一段：

- 原：`（涵蓋整庫與定向列表、以及鏡像 push 的 copy；outbox 批次逐筆上傳的 copy 失敗沒有這一行，只有下一個 marker）`
- 新：`（涵蓋整庫與定向列表、鏡像 push 的 copy，以及 outbox 批次裡離線的列表、定向查與 copy；拿不到 rclone 結束碼時 `-1`。例外：租約寫入／讀回、資料夾 ID、存在複查與 `sessions/` 查詢的失敗，沒有這一行，只有其他 marker）`

README:222 不改。

## 7. 風險與未涵蓋

- 不印的路徑：`lease.Leases.acquire_all` 寫入／讀回失敗（§1 第三列的 copy 失敗先撞在寫租約上，實作後仍不印；推論自 8 而非 2 的結果）、`folder_ids`、`really_gone`、`_sessions_verdict`。前者沒帶原因、後兩者只回布林，要改要動它們的介面；要做另開單（PM 定）。
- 新的失敗點若忘了呼叫 `note_offline`，只是少一行 marker，不影響上傳與結束碼。
- 範圍外觀察：README:222 的 exit 13 依 `outbox-errors.json`，但第一段查詢失敗沒有 `rec.failed`，所以 §1 最後一列回 8／3 而不是 13。本單不改，是否另開單由 PM 定。
