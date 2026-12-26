# #797：outbox 批次離線時補印 `agora-remote-offline`

基底 `5eb07dc0`。設計作者：架構師（claude-sonnet-5-6），需非作者審查。

## 0. 判斷點（PM 已裁定照提議）

| # | 裁定 | 理由 |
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
- 本單**不改任何結束碼**。

## 3. 模組與介面

**`publish.py`**

```python
OFFLINE: dict[str, int] = {}   # ULID -> rc；最後一輪批次裡因離線而留在 outbox

def note_offline(ulids: Iterable[str], err: object) -> None
```

`err` 是 `StoreError` 且 `store.classify(err) == "offline"` 時寫入（`returncode` 為 None 記 -1）；其他一律不記、不丟例外。`refuse` 在 `publish.py:118` 拿到 refusal 時呼叫 `note_offline([ulid], refusal.__cause__)`（`lease.gate` 已保留 cause）。

**每輪失效（`store.upload_batch`）**：呼叫 `_upload_batch` 之前 `publish.OFFLINE.clear()`。一次 `push` 可能跑兩輪（`cache.py:383-385`：有 ID 晚到時，同一組 `selected` 再跑一輪，`left` 取聯集），每個 ID 的原因**只反映最後一輪**：第二輪改因非離線原因留下、或第二輪送成功，第一輪的離線原因都失效。兩輪 `selected` 相同，整表清空即等於逐 ID 失效。呼叫端只有 `push_outbox`（`store.py:4332`）與 `cache.py:385`，沒有巢狀呼叫。

**登記點**：下列失敗點各加一行 `publish.note_offline(...)`，控制流程不改。前四列在 `_prepare_updates`（`store.py:3297` 起），後四列在 `_upload_batch`（`:3785` 起）。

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

- 不清表（由 `upload_batch` 清）；只在下一點讀。
- `cache.py:481`：`_offline_error(e)` 有值照舊；**否則**，若該 id 在 `OFFLINE` 且仍在等（`(ulid in staged and ulid in left) or _waiting(paths, ulid)`），印 `agora-remote-offline agora:{ulid} rc={rc}`。每個 id 最多一行，順序在 `agora-upload-failed` 與 `agora-lease-*` 之前。

依賴方向：`store → publish`（既有的函式內 import）、`publish → store`、`cache → publish`（都是既有的邊），沒有新邊。

SOLID：S 符合（`publish` 本來就放這次行程的發布判定）；O 符合（既有簽名不變）；L 不適用；I 符合（一個表、一個函式）；D 符合（無新相依）。弱點：行程全域狀態，沿用 `REFUSED` 的既有做法；**不支援同一行程內並行呼叫** `push`／`upload_batch`（與 `REFUSED` 相同，現在沒有這種呼叫端）。

## 4. 精簡與被捨棄的方案

重用：`publish.REFUSED` 的模式、`store.classify`、`cache.push` 既有的印出點。估計實作約 25 行、測試約 200 行（後段分支共用一個參數化骨架）。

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
| C-797-6 | `DIRECTED_BATCH_MAX=0`、`FAKE_RCLONE_FAIL=lsjson`（批次與 `cache.push` 的整庫列表都離線，旁表與 `__cause__` 同時有）→ 仍恰一行 | `test_c797_6_listing_branch_one_line`（護欄：`elif` 寫成 `if` 轉紅） |
| C-797-7 | 同一行程兩次 push：第一次離線，第二次因非離線原因留在 outbox → 第二次沒有該行 | `test_c797_7_offline_note_does_not_leak`（護欄：拿掉 `upload_batch` 的 `clear()` 轉紅） |
| C-797-8 | `push session --all` 查詢離線 → 無該行；exit 8／3 同現況 | `test_c797_8_drain_unchanged`（護欄） |

#991 起 C-797-8 的 exit 為 13。

**晚到 ID 的第二輪**（`push session agora:U agora:V`，沒看過租約；包住 `store.push_outbox`，第一輪 `lsjson` 離線，返回前 `_edit_here(V)` 使 V 晚到，再改故障設定）：

| # | 第二輪 → 輸出 | 轉紅測試 |
|---|---|---|
| C-797-10 | copy 失敗但字樣不算離線 → 整個 stderr 沒有 `agora-remote-offline`；exit 2；U、V 都在 outbox | `test_c797_10_second_round_other_failure`（護欄：拿掉 `clear()` 轉紅） |
| C-797-11 | 故障解除、送成功 → 沒有 `agora-remote-offline`；outbox 空；exit 2 與 U 的 `agora-upload-failed` 同現況（見 §7） | `test_c797_11_second_round_sent`（護欄：拿掉 `clear()` 轉紅） |

**後段四個分支與兩個 copy 分支**（沒看過租約、`push session agora:U`）。每支只讓指定的那一次呼叫失敗（`StoreError("injected failure", returncode=1)`），之前與之後的呼叫都走真的，所以後續列表不會補出 `__cause__`。共同斷言：exit 2；`agora-remote-offline agora:U rc=1` 恰一行；`agora-upload-failed agora:U` 一行；U 仍在 outbox；並斷言注入確實被走到（呼叫計數）。

| # | 分支（`store.py`） | 注入 | 測試（現況紅） |
|---|---|---|---|
| C-797-9a | 第二段定向查（3516） | 第 2 次 `_confirmation_look` 回 `there=None`、帶上述 error | `test_c797_9a_stage_two_look` |
| C-797-9b | 第二段整庫列表（3597） | `DIRECTED_BATCH_MAX=0`，第 2 次 `_listing_with_md5` 回該 error | `test_c797_9b_stage_two_listing` |
| C-797-9c | copy 後定向確認（3969） | 第 3 次 `_confirmation_look` 回 `there=None` | `test_c797_9c_confirm_look` |
| C-797-9d | copy 後整庫確認（3988） | `DIRECTED_BATCH_MAX=0`，第 3 次 `_listing_with_md5` 回該 error（第 4 次是 `cache.push` 的列表，成功） | `test_c797_9d_confirm_listing` |
| C-797-9e | copy 段（3884） | `_copy_batch` 只在檔案清單不是 `session.md` 時丟出 | `test_c797_9e_copy_segments` |
| C-797-9f | copy `session.md`（3912） | `_copy_batch` 只在檔案清單是 `session.md` 時丟出 | `test_c797_9f_copy_session` |
| C-797-9g | 第一段整庫列表（3421；C-797-6 走得到，但 `__cause__` 會遮住旁表） | `DIRECTED_BATCH_MAX=0`，只讓第 1 次 `_listing_with_md5` 回該 error | `test_c797_9g_stage_one_listing` |

呼叫次序以探針在現況上確認過（單筆更新：`_confirmation_look` 依序在 3361、3490、3937；整庫分支 `_listing_with_md5` 依序在 3419、3581、3952、`cache.py:394`）。測試已實作於 `tests/unit/test_push_stderr_792.py`；逐一拿掉各登記點、gate 與每輪清表，都有測試轉紅（head c92d0c5）。

測試策略：單元層，沿用 `test_lease_exit_695` 的假 rclone；驗收門檻由 PM 定。動到 `store.py`，實作者推之前跑全部單元測試。

## 6. README

只改 README:247 這一段：

- 原：`（涵蓋整庫與定向列表、以及鏡像 push 的 copy；outbox 批次逐筆上傳的 copy 失敗沒有這一行，只有下一個 marker）`
- 新：`（涵蓋整庫與定向列表、鏡像 push 的 copy，以及 outbox 批次裡離線的列表、定向查與 copy；拿不到 rclone 結束碼時 `-1`。例外：租約寫入／讀回、資料夾 ID、存在複查與 `sessions/` 查詢的失敗，沒有這一行，只有其他 marker）`

README:222 不改。

## 7. 風險與未涵蓋

- 不印的路徑：`lease.Leases.acquire_all` 寫入／讀回失敗（§1 第三列的 copy 失敗先撞在寫租約上，實作後仍不印；推論自 8 而非 2 的結果）、`folder_ids`、`really_gone`、`_sessions_verdict`。前者沒帶原因、後兩者只回布林，要改要動它們的介面；要做另開單（PM 定）。
- 新的失敗點若忘了呼叫 `note_offline`，只是少一行 marker，不影響上傳與結束碼。
- 範圍外（已另開 #991）：README:222 的 exit 13 依 `outbox-errors.json`，但第一段查詢失敗沒有 `rec.failed`，所以 §1 最後一列回 8／3 而不是 13。
- 範圍外（探針實測，PM 定是否開單）：晚到 ID 觸發第二輪且第二輪送成功時，因 `left` 取聯集，U 仍被報 `agora-upload-failed`、exit 2，而 outbox 已空。本單不改。
