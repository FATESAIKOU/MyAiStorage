# #1021 刪除救援：認領者持鎖到放手

作者 anthropic/claude-sonnet-5-6（架構師，需非作者審查）。

基準：`9f15ecb7`（#1020 head），下面的行號都指它。重現：`tests/unit/test_rescue_claim_loss_1021.py`（未提交），現行 10 紅 1 綠。

## 1. 原因

`outbox/.done-X` 是沒有擁有者的共用名字。上傳端（`store.py:4257-4259`）與前景（`cli.py:1796-1802`）都只在改名那一刻持有 X 寫鎖，之後讀、另存、刪、放回都不持鎖。於是 `restore_done`、另一個認領者、寫入方都能在認領期間換掉它。確認段（`store.py:4115-4170`，#946）已經是整段持鎖，本單把另外兩個認領者改成同一個規則。

## 2. 七項裁定

鎖的事實：寫既有 id 的每條路徑都持該 id 的寫鎖（`cli.py:979`、`:1111`、`:2356`、`:3787`）；`restore_done` 的兩個呼叫者都持 `upload.lock`（`background.py:221`、`cache.py:380`），放回時短暫取 X 寫鎖；`delete` 不取鎖（使用者要刪，不處理）。交錯的可行性是讀碼推論，重現測試用 monkeypatch 插入。

| # | 真實程式造得出來嗎 | 裁定 |
|---|---|---|
| 1 放回時丟掉認領版（上傳端與前景） | 可以：認領後鎖已放，任何寫入方能 `stage` 出新的 `outbox/X`，`_put_back`（`store.py:4389-4403`）刪認領。但寫入方是在本機現版（＝認領版）上做、並經版本檢查，結果等同「先放回、再正常覆寫」，單獨看不是額外遺失 | 修；下面的鎖順帶排好順序，不另加碼 |
| 2 比對後、刪認領前子 session 改版 | 可以（`store.py:4295-4296` 不持子 session 的鎖） | **不修**（J-1021-1）。比對是定案點：同一次修改晚 1 ms、在刪除之後發生，磁碟結果完全相同；鎖住子 session 只是讓它晚一點，不改結果。要保住舊版只能不再沿用（撤掉 #1013） |
| 3 子 session 的 raw 拿不到仍沿用 | `_holds`（`store.py:4214-4241`）只讀 `session.md`。本機沒有子 raw 可能發生（同步下來的 session；讀碼推論）；要本機與 Drive 都沒有，得靠外力損壞 | 修：一個條件 |
| 4 重複中斷累積多份 | 可以：另存與進索引之間中斷，或條目不合子 session 篩選 | **不修**（J-1021-2）。只多存、不遺失，要修得另做去重 |
| 5a 前景 `finally` 放回別人的認領 | 可以，但要串起來：前景認領 → 上傳端 `restore_done` 放回 → 上傳端再認領 → 前景 `finally`（`cli.py:2403`）只認名字就搬走。測試裡的替身沒取鎖就 `stage`、改名；真實的要等鎖（此時鎖是空的，拿得到） | 修：持鎖到放手 |
| 5b 放回時取鎖失敗 | `restore_done` 之後放回（測試本來就綠） | 不修，保留為守門 |
| 6 壞 UTF-8 丟例外 | 條目損壞時可以（`store.py:4264-4270` 沒接 `UnicodeError`）。例外會穿出這一輪上傳，下一輪放回後再丟一次（推論） | 修：except 多一型 |
| 7 鎖外讀取期間換手 | **照測試的寫法造不出來**：`restore_done` 要持 `upload.lock`，而正在救援的上傳端就持著它。要靠 5a 的前景 `finally` 搬走、寫入方再 `stage`、第二個前景再認領，才會讓 `store.py:4311` 刪到沒存過的版本（很窄，推論，未重現） | 修：持鎖到放手後整條鏈不成立 |

## 3. 做法

**規則：誰把 `outbox/X` 改名成 `.done-X`，誰就持有 X 寫鎖，直到它刪掉或放回。** 沒有新檔案格式、新鎖檔、新公開介面。

### 模組與私有介面

- `store._rescue_deleted`（簽名不變）：取鎖＋改名之後不放鎖，整個函式本體在鎖內。
  - 本體裡的兩處放回改用不取鎖的 `_put_back`（同一行程再取同一把 flock 會逾時），`OSError` 照舊吞掉。
  - 認領取鎖的等待照舊是剩餘預算 `max(0, end - time.monotonic())`（#959 低-2a）。
  - `index = Index(paths)` 放在函式開頭、`budget = …` 之前（不在鎖內，也不吃取鎖預算）；`children`／`header` 的查詢仍在鎖內。開索引丟 `OSError`／`sqlite3.Error` 時 `say` 原因並回 `None`：此時還沒取鎖、沒認領，條目原樣留在 `outbox/X` 下一輪再試，這一輪的其他條目照常處理。不採「當成沒有索引、照樣另存」：之後 `remember` 開索引也會失敗，認領放回後每輪多一份。
  - 認領階段只有「取鎖／認領改名」的失敗回 `None` 並印原訊息；本體丟的例外照舊往外丟，不得被取鎖的 `except` 吃掉。
  - 沿用子 session 的條件加一項：認領條目有 raw 時，該子 session 的鏡像目錄要有同名 raw 檔。只看存在，不讀內容（`remember` 用 `copy_atomic`，不會有半個檔）。`_holds` 不改。
  - `except` 清單加 `UnicodeError`。
- `cli._claim_rescue_entry(paths, ulid, holding: contextlib.ExitStack)`：回 `claimed` 時把鎖交給 `holding`；回 `busy`／`locked`／`empty` 時回傳前已放鎖。`folder`、`.tmp-` 都不在時照舊不取鎖（上傳端持鎖救援中，前景要立刻得到 `busy`）。
- `cli._save_continue`（簽名不變）：`holding` 包住現有的 `try/except/finally`。#1020 的刪認領步驟與 `finally` 的放回都**不再自己取鎖**。任何出口都放鎖。
- `_put_back_locked` 留給 `restore_done`。

### 鎖順序

- 上傳端：`upload.lock` → X。救援期間只持一把 session 鎖；確認段也是一次一把。
- 前景另存：X → 沿用到的 Y（`cli.py:2356`）或新 id。沒有路徑持子 session 的鎖再等 X；等鎖本來就有上限。前景持 X 時不取 `upload.lock`（`upload=False`，上傳在放鎖之後）。
- `busy` 路徑的 `_wait_inflight_rescue` 不持鎖。
- 索引缺或升版時 `Index(paths)` 會整批重建（`index.lock` 無上限），所以要在取 X 鎖之前開第一次。上傳端照第 3 節搬；前景不用改，`_write_one` 一定先經 `_write_target`（`cli.py:1914` 開索引）才到 `_save_continue`。之後鎖內再開（`_find_rescue`、`remember`）走快路徑；別的行程正好在重建時仍會等，和寫入方在 session 鎖內開索引相同。持 `index.lock` 的路徑不取 session 鎖，沒有死鎖。

### 代價

持鎖時間變長：大 raw 的另存（`stage`＋`remember`）在鎖內。期間對 X 的寫入等到上限後回「寫入鎖被占住」（`continue` 保留 pending 重試）；別的 `restore_done`、上傳端對同一個 X 的救援也會等到上限後跳過、下一輪再來。X 在雲端已被刪掉，接受（J-1021-4）。

### 崩潰、舊殘留、新舊版並行

- 行程死掉，核心放掉 flock，`.done-X` 留著；下一個持 `upload.lock` 的照現行 `restore_done` 放回。舊版留下的 `.done-X` 格式相同，不需轉換。
- 新舊版同時在跑（例如升版前開著的 `continue`）：舊認領者改名後就放鎖，不受保護，和現在一樣；新認領者持鎖時，舊版的 `restore_done` 取不到鎖而跳過，反而受保護。

### SOLID

S：認領的獨占由認領者自己負責，`restore_done` 與寫入方不需認識認領者。O／L／I：沒有型別或介面擴充。D：`cli` → `store` 方向不變，無環。`_claim_rescue_entry` 多一個參數是私有函式。

### 精簡與沒選的案

重用確認段的 `ExitStack`＋`session_write_lock` 寫法。估計實作 30 行上下（不含 `_save_continue` 因 `with` 造成的縮排），測試 120 行上下。略過：認領擁有者 token 檔（新格式，仍要在鎖內比）；`.done-X` 改成每次唯一的名字（讀它的地方多，舊殘留要相容）；`outbox/X` 已存在時保留 `.done-X`（下次認領改名會失敗，卡住）；刪除前重讀比對（只縮窗）；鎖子 session（不改結果，見 #2）。

## 4. 契約

「替身寫入方」一律照真實寫入方：先 `session_write_lock(paths, X, timeout=0)`，拿到才 `stage`，拿不到就放棄。原測試不取鎖就寫，修好後仍紅，斷言不合理。

| 編號 | 契約 | 測試 | 改壞 → 紅 |
|---|---|---|---|
| C-1021-1 | `_rescue_deleted` 從認領到返回持 X 寫鎖：讀取與另存期間 `restore_done(timeout=0)` 不動 `.done-X`，寫入方進不來 | `test_1_uploader…`（替身改取鎖）；`test_7…` 改成：讀 `.done-X` 時呼叫 `restore_done(timeout=0)`，`.done-X` 仍在、`outbox/X` 不在，最後回傳新 ULID | 改名後就放鎖 |
| C-1021-2 | 前景 `claimed` 後持鎖到刪除或放回完成；存檔之後、放手之前 `restore_done(timeout=0)` 不動認領 | `test_1_foreground…`（替身改取鎖）；`test_5_foreground…` 改成：`_save` 之後呼叫 `restore_done(timeout=0)`，`.done-X` 仍在 | `claimed` 回傳前放鎖 |
| C-1021-3 | 任何出口都放鎖：兩個認領者正常返回、本體丟例外（例外原樣傳出），以及 `_claim_rescue_entry` 回 `busy`／`empty`／`locked`，之後 `session_write_lock(X, timeout=0)` 立刻成功（`locked` 指自己沒多持一把） | 新增：讓 `remember`、`_save` 各丟一次例外；直接呼叫三種非 `claimed` 回傳 | `_claim_rescue_entry` 一律把鎖交給 `holding`；或鎖不經 `with` 放掉 |
| C-1021-4 | 持鎖後 #1020 的行為不變：該刪的認領仍刪、其他放回，不因自己持鎖而逾時 | `test_cli_sync.py` 既有 #1020 案例 | 刪認領步驟保留巢狀取鎖（會靜默跳過刪除） |
| C-1021-5 | 別人持 X 鎖、`.done-X` 在、`outbox/X` 不在時，`_claim_rescue_entry` 立刻回 `busy` | 新增 | 改成無條件先取鎖 |
| C-1021-6 | 認領條目有 raw、子 session 鏡像沒有同名 raw 檔 → 不沿用，另存新的（含 raw） | `test_3…` 照原樣 | 拿掉該條件 |
| C-1021-7 | 認領條目 `session.md` 不是 UTF-8：`_rescue_deleted` 回 `None`，位元組原樣回到 `outbox/X`，不丟例外 | `test_6…` 照原樣；`test_upload_batch.py` 的 `utf8` 損壞案（現斷言丟 `UnicodeDecodeError`，約 :2279）改成本契約，即取代 C-1013-5 的壞 UTF-8 一句 | 拿掉 `UnicodeError` |
| C-1021-8 | 重複中斷後認領內容一定還在（至少一份另存，可多份） | `test_4…` 斷言改成：副本 ≥1，且每份含 `recover-body` | `rmtree(done)` 移到 `stage` 之前 |
| C-1021-9 | 沒有持有者的 `.done-X`（崩潰、舊版殘留）照舊由 `restore_done` 放回 | `test_5_lock_failure…` 與既有 `restore_done` 測試 | `restore_done` 略過 `.done-` |
| C-1021-10 | 上傳端救援在取 X 鎖之前開索引：索引不存在時重建不在鎖內；開索引丟 `OSError`／`sqlite3.Error` 時回 `None`、印原因、不丟例外，`outbox/X` 位元組不變、沒有 `.done-X`、不多出條目 | `test_10_index_rebuild_is_not_under_x_lock`：刪 `index.sqlite`，把 `Index.rebuild_from_mirror` 包一層，裡面 `session_write_lock(X, timeout=0)` 要拿得到；回傳新 ULID。`test_10_index_open_failure_leaves_entry`（兩種例外各一）：`store.Index` 換成丟例外的替身 | `index = Index(paths)` 搬回鎖內；拿掉開索引的 `try` |

`test_2_child_changed_after_comparison` 刪掉（J-1021-1）；「比對前已改版就另存」由 #1013 的 T-4 守。

### 語意反過來的既有測試

由暫時原型（不提交）跑整組單元測試得出。

原型整組：24 紅。7 個是重現檔原樣（改寫見上表），17 個是下列既有測試。

只補 `holding` 參數即可（8 個，補了在原型副本上是綠的）：

- `test_cli_sync.py`：`test_an_adopted_claim_goes_back_to_the_outbox`、`test_a_failure_after_the_recheck_adopt_still_gives_the_claim_back`、`test_the_recheck_adopt_write_survives_a_collision`、`test_1020_t6…`、`test_1020_t8…`、`test_1020_t14[True]`（`_claim_rescue_entry` 的替身）。
- `test_rescue_lows_959.py`：`test_claim_rescue_entry_respects_session_write_lock`、`…_rechecks_folder_inside_lock`（直接呼叫）。

斷言要改（8 個）：

| 測試 | 原斷言 | 改成 |
|---|---|---|
| `test_cli_sync.py::test_1020_t10_locked_after_save_keeps_done` | 存檔後別人取走 X 鎖，`.done-X` 留下 | 別人拿不到鎖（`EditLockTimeout`），認領照刪；#1020「刪除時取鎖失敗」的分支不存在了 |
| `test_rescue_lows_959.py::test_save_continue_finally_puts_back_under_lock` | 取鎖 2 次，放回逾時、`.done-X` 留下 | 取鎖 1 次，同一把鎖內放回 `outbox/X` |
| `…::test_rescue_deleted_shares_timeout_budget_across_claim_and_put_back` | 同上 | 同上，總等待仍不超過預算 |
| `…::test_rescue_deleted_stage_failure_put_back_uses_remaining_budget` | 同上，放回用剩餘預算 | 同上；放回不再取鎖，沒有放回預算 |
| `test_rescue_restore_lock_953.py::test_rescue_deleted_read_failure_put_back_respects_lock` | 放回時別人持鎖，`.done-X` 留下 | 替身取鎖預期 `EditLockTimeout`，再丟原本的錯；`outbox/X` 回來、`.done-X` 不在 |
| `…::test_rescue_deleted_stage_failure_put_back_respects_lock` | 同上 | 同上 |
| `…::test_push_reports_left_when_stage_fails_and_lock_held` | 同上，`push` 回 `(0, 1)` | 同上；回傳值預期仍是 `(0, 1)`（讀碼推論） |
| `test_upload_batch.py::test_rescue_damaged_claim_preserves_existing_behavior[utf8]` | 丟 `UnicodeDecodeError` | C-1021-7 |

不用改的 1 個：`test_rescue_deleted_claim_lock_uses_remaining_budget` 紅是因為原型沒保留剩餘預算，補上即綠（實作照第 3 節保留）。但 `Index(paths)` 移到鎖外之後，這個案子要在打假時鐘之前先 `store.Index(paths)`（第一次建索引的 `_to_wal` 會用掉假時鐘的刻度，否則 `StopIteration`）；斷言不變。

`test_2` 原樣在原型上是綠的：替身換掉子 session 的 raw，舊檔名（`raw-<md5>`）不在了，放在 `_holds` 之後的 C-1021-6 檢查剛好擋到。raw 不變、只改 header／body 的改版仍不擋，#2 裁定與 J-1021-1 不變。

## 5. 測試策略

單元層，沿用假 `env`。同一行程內第二次 `open`＋`flock` 會衝突，所以「別人拿不拿得到鎖」不需要子行程或 sleep。實作者先把第 4 節的改寫寫成紅測試（`test_1`×2、`test_5` 前景、`test_7` 已在副本上驗過現行為紅），再改碼；重現檔併入實作 PR。

完成判準：第 4 節轉綠、其餘單元測試綠；**認領期間沒有別的取鎖者能放回、重認或覆寫 X**；另存失敗與壞條目不丟。

## 6. PR 與範圍

一個 PR：七項都在同一條認領路徑，拆開會有中間狀態（只有一邊持鎖）。

會動到：`store._rescue_deleted`（`store.py:4244-4317`）、`cli._claim_rescue_entry`（`cli.py:1777-1816`）、`cli._save_continue`（`cli.py:2276-2405`），加測試。不改 `_holds`、`_put_back`、`restore_done`、確認段、spec（多一份的例外 #1013 已寫進 spec）、overview（模組與依賴沒變）。

**和 #1023**：同檔、函式不重疊。#1023 改 `session_write_lock` 的取鎖迴圈（`store.py:2313-2324`）、`Index`、`cli` 的 import／`_save`／分派；本單只呼叫取鎖、不改它。文字衝突預期沒有或很小。行為上 `session_lock` 只量取鎖，持鎖變長不影響它的計時；import 觸發的 `recover` 會走到 `_save_continue`。`_save_continue` 整段縮排變動，若另一單也要改它，本單先合。

## 7. 已知限制與未決

解掉：#1013 的 L-1013-1（排序）、L-1013-3 的本機部分；#1020 的 L-1020-5、6、7 與 L-1020-2（排序）。

- L-1021-1：認領者崩潰後、`restore_done` 前，寫入方放了新的 `outbox/X`，舊認領仍被 `_put_back` 丟掉（等同正常覆寫）。
- L-1021-2：子 session 在比對後改版（#2），或在別台被刪改而本機未同步，仍沿用。
- L-1021-3：重複中斷每次可能多一份（#4，原 L-1013-4）。
- L-1021-4：舊版行程並行時不受保護（第 3 節）。
- 沒驗到：真的多行程交錯；#6 在整批上傳裡更早的步驟是否先因壞 UTF-8 出錯；大 raw 的實際持鎖秒數。

PM 決定（12-28 全部同意）：

- J-1021-1：#2 不修，刪 `test_2`。
- J-1021-2：#4 不修、不另開單，`test_4` 改斷言。
- J-1021-3：#3 修了之後，本機沒有子 raw 的情境會多一份。
- J-1021-4：接受大 raw 另存期間對 X 的其他寫入可能等鎖逾時。
