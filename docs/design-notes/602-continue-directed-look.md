# #602 (a2)：`agora continue` 的開啟路徑只查要接的那一個 session

- 單：#602（d，必經架構師）。範圍依 PMO 11-29 裁定：只做 (a2)；(a1) 增量列表、(a3) 不做；(b) 屬別的專案。
- 模式：作者模式（架構師親寫；由非作者審查者照文末的架構清單審）。
- 依據的程式現況：main `5786048`。引用寫符號名，不寫行號。
- 版本：**v2**（2026-11-29）。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版：`store.refresh_one`，單查還在時就地下載並 `index.put` 這一筆 |
| v2 | 非作者審查（高 3／中 5／低 1）後**縮小範圍**：快路徑改成**唯讀**的 `store.seen_current`——只收「本機沒有待上傳、未標記、單查還在、`session.md` 的 md5 與本機相同」這一種，不下載、不寫索引、不寫任何檔；其餘一律走今天的路徑。PM 的 J-1…J-4 裁定已併入。決策清單（D-42）與總圖同一個 PR 登記 |

### 審查發現 → 處置

| 發現 | 處置 |
|---|---|
| 高-1　快路徑的 `index.put`、`index_pending` 會清 `cloud_missing` 標記 | **採納，改設計**。屬實（`Index.put` 經 `_delete` 刪該 id 的標記；`index_pending` → `index_file` → `put`）。v2 的快路徑不呼叫 `put`、不呼叫 `index_pending`，沒有任何寫入；標記在單查之後再讀一次（2.3 第 6 步）。剩下的時間窗見 2.5 |
| 高-2　`waiting_ulids` 不代表本機比別台新 | **採納，改設計**。目標在 `waiting_ulids` 就不下結論、退回今天的路徑（含原本「從未確認過」的豁免，一併拿掉）。v1 的 C-11、C-12 刪除 |
| 高-3　退回的路徑在同步失敗時本來就用本機版，J-1 的理由不屬實 | **採納，改寫**。屬實（`sync` 在列表失敗時回本機索引、`_lost_in_cloud` 在列表失敗時回 False）。J-1 的理由改成「a2 不比今天多開任何一種情況」（2.5），並寫明沿用今天離線時的既有風險；另列選項 C（確認不了就拒絕）與不採的理由 |
| 中-4　單查與下載之間變版，索引記錯 md5 | **以縮小範圍消除**。v2 不下載、不寫索引。一致性邊界寫在 2.5 |
| 中-5　回 None 並非什麼都沒改；待上傳時索引未必可用 | **採納，改設計**。v2 不呼叫 `index_pending`；目標有待補索引的標記（`<cache>/pending-index/<ULID>`）、本機沒有 header、鏡像沒有 `session.md` 或其 md5 與索引不符，都不下結論。契約 C-9 要求每一種結果都零寫入 |
| 中-6　C-6／7／9／10 前置不足；fake 做不出「單查不存在、列表有」 | **採納，改契約**。快路徑的各種「不下結論」改在 `store` 層直接測回傳值與零寫入，單查結果用可控的 `list_one` 替身；`cli` 層只驗「回 False 時走到今天的函式」，不重新規定今天路徑的結果（那是既有測試的事） |
| 中-7　呼叫次數要限定在開啟之前 | **採納**。定義「開啟之前」＝進 `cmd_continue` 到 `_start_child` 被呼叫為止；測試在 `_start_child` 被呼叫的那一刻截 `calls.log`（第 6 節）。全域完整列表數與目標單查數分開寫 |
| 中-8　現況敘述有例外 | **採納，改寫第 1 節**：「每次」加上例外、鏡像已有相同檔時不下載、`_directed_look` 是「單查結果」的判讀處而不是所有存在判斷的唯一處、raw 可多段 |
| 低-9　登記要與設計同一個 PR；共用判讀的抽取範圍 | **採納**。D-42 與總圖在這個 branch 一起交；主 spec 由 PM 派作者在實作 PR 寫。v2 沒有下載與寫索引，不再需要從 `sync` 抽共用判讀，`sync` 本體完全不動 |
| 逐項結論裡的補充（文件把 rclone 寫成模組；J-4 另有「看見但保留標記」的選項；C-15 要真的走到 look；C-18 要有基準） | 採納：2.4 改寫；J-4 補選項；C-8 指定前置；C-10 明列代表情境 |

## 1. 現況（讀碼所得）

`cmd_continue` 在開 agent 之前對 Drive 做的事：

| 步驟 | 符號 | 對 Drive 的呼叫 |
|---|---|---|
| ① | `_sync_for(paths, [id])` → `store.sync(paths, throttle=True)`；本機沒有這個 id 時再 `store.sync(paths)` | 節流（300 秒）過期時一次完整列表 `lsjson gdrive:sessions -R …`；列表裡 `session.md` 的 md5 與索引不同的才處理，其中鏡像沒有相同檔的才下載。本機不認得這個 id 時不管節流再一次。列表失敗時回本機索引（不報錯） |
| ② | `_refuse_if_gone` → `_need_in_cloud`（看標記，已標記就在這裡拒絕）→ `_lost_in_cloud` | 沒被標記擋下、而且不是「在 outbox 且從未確認過」時，一次完整列表（不節流）；列表裡沒有才 `_really_gone`（一次單查）。列表失敗時當成沒丟 |
| ③ | `_load_for_launch` → `store.fetch_raw` | 只碰這一個 session 的 raw（可能多段）；鏡像已有且 md5 對就不連線 |
| ④ | `main` 在每個指令前跑的 `recover_pending` | 有上一輪留下、沒人拿鎖、讀得出的 pending 記錄，而且不是 `--no-sync` 時：`_final_write` → `_write_target(check_drive=True)`，目標本機還在且未標記時叫 `_lost_in_cloud`（同 ②）；判定不在時再 `store.sync(strict=True)` |

所以節流過期時一次正常的開啟是兩次完整列表，節流內是一次（#602 記的 24–55 秒一次），sidecar 等 60 秒就逾時。

其他事實：

- `continue` 只收一個 id（`_the_id`）。用 tag／`role:` 搜尋挑 session 是呼叫端先跑 `agora search`、再把 id 交給 `continue`；`continue` 裡沒有搜尋。（sidecar 端怎麼挑屬別的專案，沒看；這一句是從 agora 的介面推論。）
- `--no-sync`、`--strict` 是 search 的旗標；`--no-sync` 對 `continue` 的唯一作用是讓 `recover_pending` 只印提醒。
- 這台寫回一個 session 時，`remember` → `index_file` 把鏡像 `session.md` 的 md5 記進索引；同一份檔進 outbox 等上傳。**推論**（沒有逐行驗 uploader）：上傳完成、別台沒再改的話，Drive 上 `session.md` 的 md5 等於這台索引裡的 md5。
- `Drive.list_one(ulid, timeout=…)` 回 `{檔名: md5}`，與完整列表裡單一資料夾的形狀相同。
- `_directed_look`／`_folder_state` 是「一次單查的結果」的判讀處（不存在／還在／孤兒／空／失敗）；`look_timeout()`（`AGORA_LOOK_TIMEOUT_SECONDS`，預設 10 秒）套在所有單查上，值不合法時往上拋（D-41）。「是否被刪」的判斷另外還要完整列表缺席與 `cloud_has`。

## 2. 設計

### 2.1 原則：快路徑只認「看到了，而且和本機一模一樣」，自己什麼都不寫

對要接的那一個 session 做一次單查。**只有**下面全部成立時，直接用本機已有的索引開 agent，不做完整列表：

- 本機有它的 header 與鏡像的 `session.md`，兩者 md5 一致；
- 它沒有待上傳、不在刪除佇列、沒有待補索引的標記、沒有被標「雲端沒有」；
- 單查說資料夾還在，而且 Drive 上 `session.md` 的 md5 等於本機索引的 md5。

任何其他情況快路徑**不下結論**，退回現在的 `_sync_for`＋`_refuse_if_gone`，行為與今天逐字相同。快路徑不下載、不寫索引、不寫鏡像、不動標記、不寫任何狀態檔。

理由：

- 沒有新的刪除判定、沒有新的寫入，所以 Q4（標記只在完整列表成功時移動）、#152／#159（不在要兩個訊號）、V6、#119 都不可能被這條路徑破壞。
- 「內容要更新」「本機不認得」「本機可能比較新」這些需要判斷誰新誰舊的情況，全部留給今天的路徑，不在三天的 d 裡發明新的合併規則。
- 目標情境（PM 重開：session 幾分鐘前才由同一台寫回、已上傳完）正好落在這一種。

**走不到快路徑的情況**（如實列出）：別台改過這個 session（md5 不同）；這台的寫回還在 outbox 沒傳完；本機第一次見到這個 id；有殘留 pending 記錄時 `recover_pending` 的列表（J-2，另開單）。這些情況的耗時與今天相同，查過 Drive 的再加一次單查。

### 2.2 模組切割

| 模組 | 改動 | 不做什麼 |
|---|---|---|
| `agora.store` | 新增唯讀的 `seen_current` | 不寫任何檔、不寫索引、不下載、不判定刪除、不列整個 `sessions/`、不呼叫 `index_pending`／`kick_uploader` |
| `agora.cli` | `cmd_continue` 先問 `store.seen_current`；False 才走原本的 `_sync_for`＋`_refuse_if_gone` | 不改 `_sync_for`、`_lost_in_cloud`、`_refuse_if_gone`、`_write_target`、`recover_pending`；`show`／`edit`／`merge`／`search` 不變 |

`store.sync` 本體不動。不新增模組、環境變數、旗標。

### 2.3 介面

```python
# agora/store.py
def seen_current(paths: Paths, ulid: str, drive: Drive | None = None, *, warn=warn) -> bool:
    """一次單查看到 Drive 上的這個 session，而且它的 session.md 與本機索引是同一版：True。
    其他一律 False（不是「不在」，只是這裡不下結論）。不寫任何東西。"""
```

判斷順序（任一步不成立就回 False）：

| # | 條件 | 對 Drive | 回 False 時說不說 |
|---|---|---|---|
| 1 | `ulid` 不在 `queued_for_trash`、不在 `waiting_ulids` | 無 | 不說 |
| 2 | 沒有 `<cache>/pending-index/<ulid>` 標記 | 無 | 不說 |
| 3 | 索引有這一列，記的 md5 不是空的，`index.cloud_has(ulid)` | 無 | 不說 |
| 4 | 鏡像有 `session.md`，`md5_file` 等於索引記的 md5 | 無 | 不說 |
| 5 | `_folder_state(_directed_look(drive, ulid))` 是 `alive`，而且列到的 `session.md` md5 等於索引記的 md5 | 一次 `lsjson gdrive:sessions/<ulid>` | 經 `warn` 說一行 |
| 6 | 重新開一個 `Index` 再讀一次：`cloud_has(ulid)` 仍成立、記的 md5 沒變 | 無 | 不說 |

- 第 5 步回 False 時的那一行：`直接查 <ulid> 沒有定論（<原因>），改走完整同步`，原因是固定字串：查詢失敗或逾時／不存在／空資料夾／只剩孤兒檔／內容與本機不同。只到 stderr。回 True 時不印任何字。
- `AGORA_LOOK_TIMEOUT_SECONDS` 的值不合法時，`_directed_look` 的 `StoreError` 往上拋，不吞成 False（D-41）。前四步就回 False 時不會走到，由今天的路徑處理。
- 函式裡沒有任何寫入：不建立目錄、不寫 `last-sync`。

```python
# agora/cli.py：cmd_continue 內，取代現在的「_sync_for → 第二次 cross-agent 檢查 → _refuse_if_gone」
if store.seen_current(paths, _ulid_of(source_id)):
    index = store.Index(paths)
else:                                   # 沒有定論：今天的路徑，一字不改
    index = _sync_for(paths, [source_id])
    _refuse_cross_agent_source(index, [source_id], agent.name)
    _refuse_if_gone(paths, index, source_id)
parent = _header_for(index, source_id)
```

（介面與呼叫順序的示意，不是實作。`seen_current` 之前的本機檢查——`--agent` 的各種拒絕、`_check_add_tags`、第一次用本機索引的 `_refuse_cross_agent_source`——順序不變；快路徑用的就是同一份本機索引，所以第二次 cross-agent 檢查只在退回時需要。之後的 `_header_for`、`_refuse_unreadable_raw`、鎖的檢查、`_start_child` 不變。）

- `--fork`、`--headless` 走同一條。
- 相容性：指令列、exit code、成功時的輸出都不變；第 5 步沒有定論時 stderr 多一行。

### 2.4 依賴方向

`cli → store`；`store` 內部用既有的 `Drive.list_one`（經 `_directed_look`）、`_folder_state`、`Index`（唯讀）、`md5_file`、`waiting_ulids`、`queued_for_trash`。`Drive` 是 `store` 裡的類別，由它叫 rclone 行程。沒有新的邊，沒有環；總圖的模組地圖不變，只在公開介面清單加一個函式（已在同一個 branch 登記）。

### 2.5 安全性的說法（只講屬實的）

- **a2 不比今天多開任何一種情況**。快路徑回 True 的條件是「未標記＋單查還在」。同一個時刻走今天的路徑：完整列表有它 → 開；完整列表漏了它 → `_really_gone` 單查還在 → 開。所以快路徑開的，今天也會開；快路徑不拒絕任何東西。
- **內容**：回 True 表示單查那一刻 Drive 的 `session.md` 與本機是同一份。今天的路徑給的保證是「列表那一刻」同一份。兩者都不保證之後別台不再改——這是既有的邊界，不是這張單的範圍。
- **退回的路徑就是今天的路徑，包含它離線時的行為**：列表失敗時 `sync` 回本機索引、`_lost_in_cloud` 回 False，於是以本機的版本開啟。a2 沒有改善也沒有惡化這一點。
- **標記的時間窗**：第 3 步與第 6 步之間別的行程標了「雲端沒有」→ 第 6 步看得到，回 False。第 6 步之後到 agent 啟動之間才被標 → 開得起來；今天 `_refuse_if_gone` 之後到啟動之間也有同樣的窗，之後由最後寫回的 `_write_target(check_drive=True)` 處理（被刪就另存），沒有新增風險類型。
- **沒有寫入就沒有並行寫入的問題**：兩個行程同時走快路徑互不影響。

### 2.6 回答 BRIEF 的六題（v2）

1. **哪些入口算開啟路徑**：`agora continue session <id>`（含 `--fork`、`--headless`）從進 `cmd_continue` 到 `_start_child` 之前。搜尋挑 session 是呼叫端的 `agora search`，不改：節流的完整同步，索引最多舊 300 秒；要確定看得到別台剛寫回的用既有的 `search --strict`。挑到的 id 若本機還不認得或內容不同，`continue` 會退回完整路徑，不會用舊內容開。
2. **四種結果**：在且相同 → 直接開；在但不同、不在、查不到、逾時、空、孤兒 → 不下結論，走今天的路徑。「本機比雲端舊」仍由今天的 `store.sync` 處理，不搬到新程式。
3. **存回是否依賴先前的完整同步**：不依賴。定期寫回的 `_write_target(check_drive=False)` 不問 Drive；最後寫回與補存自己叫 `_lost_in_cloud`，必要時自己 `store.sync(strict=True)`。快路徑不寫 `last-sync`、不動標記與 `unfinished.json`、`missing-look`，下一次節流判斷與刪除偵測的輸入都不變。（`_save_continue` 到它呼叫 `_save` 為止沒有呼叫同步或列表；`_save` 之後沒有逐行讀，沒驗到。）
4. **介面**：2.3。 5. **契約與測試**：第 5、6 節。 6. **PR 切分**：第 7 節。

## 3. SOLID 與該層級的檢查

- **S**：符合。`seen_current` 只回答一個是非題，沒有副作用；更新內容與刪除判定留在原處。
- **O**：符合。既有函式不改，新路徑是前面加的一個分支。
- **L**：不適用。
- **I**：符合。回 `bool`，不外露單查的內部狀態。
- **D**：符合現況的做法。`drive`、`warn` 可注入。
- **重複**：無。v2 不重做 `sync` 的單筆更新，所以沒有要抽的共用碼。
- **不符合處**：無。

## 4. 被捨棄的方案

| 方案 | 為何捨棄 |
|---|---|
| v1：單查還在時就地下載 `session.md` 並 `index.put` | `put` 會清標記（Q4）；單查與下載之間可能變版；要處理兩個行程同時換鏡像與索引。好處只在「別台改過」的情況，不是這張單要救的情境 |
| 目標在 outbox 時仍走快路徑 | 待上傳只代表 Drive 還沒確認，不代表本機比別台新；誰新誰舊留給今天的路徑 |
| 單查說「不存在」就直接拒絕或標記 | 刪除判定從兩個訊號降成一個，要改主 spec |
| 查不到或逾時時用本機版直接開（J-1 B） | PM 已裁 A |
| 確認不了就拒絕啟動（J-1 C） | 改變今天離線仍可接續的行為，屬需求變更，不在 (a2) |
| 改 `_lost_in_cloud`、`recover_pending` | 會動到最後寫回與補存（#152 出過事的路徑）；J-2 另開單 |
| 新旗標或環境變數開關 | 呼叫端要跨專案跟著改；預設就該是快的 |
| 增量列表（a1）、背景同步（a3） | PMO 裁定不做 |

## 5. 給實作的可驗收契約

名詞：「完整列表」＝ fake rclone `calls.log` 裡 argv 含 `lsjson` 與 `-R` 的列；「目標單查」＝ argv 含 `lsjson` 與 `gdrive:sessions/<目標 ULID>`、不含 `-R` 的列；「下載」＝ `copyto`／`copy` 且來源在 `gdrive:` 的列。「開啟之前」＝進 `cmd_continue` 到 `_start_child` 被呼叫為止。「基本前置」＝目標是這台已同步過的 session（索引與鏡像都有、md5 與 fake Drive 相同）、未標記、不在 outbox、不在刪除佇列、沒有待補索引標記、沒有 pending 記錄、`last-sync` 過期。

| 編號 | 層 | 輸入 | 輸出或錯誤 |
|---|---|---|---|
| C-1 | cli | 基本前置，`continue <id>` | 開啟之前：完整列表 0、目標單查恰 1、下載 0；`_start_child` 被呼叫；`last-sync` 與呼叫前相同（不存在就仍不存在） |
| C-2 | cli | 基本前置，`--fork` | 同 C-1 |
| C-3 | cli | 基本前置，但 `seen_current` 回 False（替身） | `_sync_for` 與 `_refuse_if_gone` 各被呼叫一次，順序在前；之後照它們的結果 |
| C-4 | cli | 基本前置，但 fake Drive 上的 `session.md` 已是另一版 | stderr 有「直接查 … 沒有定論（內容與本機不同）…」；開啟之前完整列表 ≥1（走了今天的路徑）；`_start_child` 拿到的 header 是 Drive 的那一版 |
| C-5 | store | 基本前置 | `seen_current` 回 True；目標單查 1、其他呼叫 0；`list_one` 收到的 `timeout` 等於 `look_timeout()` |
| C-6 | store | 下列各一：在 outbox（含「從未確認過」）；被 set-aside；在刪除佇列；有待補索引標記；索引沒有這一列；索引的 md5 是空的；已標「雲端沒有」；鏡像沒有 `session.md`；鏡像的 `session.md` 與索引 md5 不符 | 每一種都回 False、對 Drive 的呼叫 0、不說話 |
| C-7 | store | 單查的結果（用可控的 `list_one` 替身）各一：`StoreError`（一般失敗）；逾時的 `StoreError`；`returncode=3`；「directory not found」；空資料夾；有檔但沒有 `session.md`；有 `session.md` 但 md5 不同；`session.md` 的 md5 是空的 | 每一種都回 False、說一行對應原因、沒有第二次對 Drive 的呼叫 |
| C-8 | store | 基本前置，`AGORA_LOOK_TIMEOUT_SECONDS=abc` | `StoreError` 往上拋（不是 False）；cli 層：非 0 結束、`_start_child` 沒被呼叫 |
| C-9 | store | C-5、C-6、C-7 的每一種 | 呼叫前後 `<state>`、`<cache>`（含索引檔的每一列與 `cloud_missing`）、鏡像、outbox 的內容相同；特別是已標記的仍標記、未標記的仍未標記 |
| C-10 | store | 單查回來之後、第 6 步之前，另一個連線對目標 `add_missing`（在 `list_one` 替身裡做） | 回 False；標記還在 |
| C-11 | cli | 基本前置下的 `show <id>`、`edit <id>`（假編輯器不改內容）、`merge <id>`、`search` | 各自對 Drive 的呼叫序列與改動前相同：測試寫明期望的完整列表次數（改動前先在 main 上量出、寫成常數），不是只靠既有測試全綠 |
| C-12 | cli | 目標的 raw 是舊格式（`raw_state` 為 None 的那種），其餘同基本前置 | 快路徑成立（完整列表 0），接著由既有的 `_refuse_unreadable_raw` 拒絕，`_start_child` 沒被呼叫 |

## 6. 測試策略

- **層級與檔案**：新檔 `tests/unit/test_continue_directed_look.py`，第一行 `import _guard`。`store` 層直接呼叫 `seen_current`；`cli` 層經 `main`／`cmd_continue`。
- **開啟邊界**：`cli` 層測試把 `cli._start_child` 換成替身，被呼叫時記下當下的 `calls.log` 內容與收到的 header，然後照既有測試的做法結束（或丟出測試自己的例外）；呼叫次數只數到那一刻，最後寫回與背景上傳不在內。
- **替身**：fake rclone 給「還在且相同」「內容不同」「資料夾不在」；fake 做不出的結果（逾時、`returncode=3` 以外的組合、空資料夾、單查與列表不一致）用注入的 `drive`（`list_one` 可控的替身）在 `store` 層測。逾時不真的等。
- **零寫入（C-9）**：呼叫前後對四個目錄做「相對路徑 → 內容雜湊」的快照比對，索引另外比 `sessions`、`cloud_missing` 兩張表的列。
- **轉紅**：C-1、C-2、C-5、C-12 改動前必紅；C-3、C-4、C-6～C-10 是新函式的行為，分支拿掉或改錯時要紅（變異由審查隊員做，門檻 PM 定）；C-11 是迴歸。
- **不驗的**：真機耗時（要本人單次授權，本設計不量）。

## 7. PR 切分

一個實作 PR：`store.seen_current` ＋ `cmd_continue` 的分支 ＋ 新測試檔 ＋ README／`docs` 裡描述 `continue` 開啟流程的段落（若有）＋ 主 spec `session-continue` 的條文（PM 派作者寫；J-3 已裁要加，內容要涵蓋「何時只單查」「沒有定論時退回完整同步」與 2.5 的一致性邊界）。本設計、D-42 與總圖在同一個 branch。

## 8. 風險與未決

| 項目 | 說明 | 狀態 |
|---|---|---|
| R-1 | `recover_pending` 在有殘留 pending 記錄時仍做完整列表（第 1 節 ④），那一次開啟不會是零列表。重開流程會不會留下 pending 記錄取決於 sidecar 怎麼收掉 agent，沒驗到 | J-2：PM 裁另開單 |
| R-2 | 沒有定論而且問過 Drive 時，比今天多等一次單查（失敗時最多一個 `AGORA_LOOK_TIMEOUT_SECONDS`） | 接受 |
| R-3 | 命中率取決於第 1 節的推論：這台寫回並上傳完成後，Drive 的 `session.md` md5 等於本機索引的 md5。若 uploader 或 Drive 會改寫內容，快路徑永遠不成立（只是沒變快，不會出錯）。請實作加一個測試：用既有的寫回流程（`AGORA_UPLOAD=inline`）寫回後再 `continue`，驗 C-1 的次數 | 實作驗、回報 |
| R-4 | 重開若緊接在寫回之後、上傳還沒完成，目標還在 outbox → 走今天的路徑（慢）。發生頻率沒驗到 | 實測後若常見，另開單 |
| R-5 | 快路徑不叫 `kick_uploader`。目標不在 outbox 才會走快路徑，但別的 session 可能在排隊；今天節流內的開啟同樣不叫。影響沒驗到 | 實作回報，架構師判 |
| R-6 | 真機上單查一個資料夾的耗時沒有量 | 本人授權才量 |
| R-7 | 單查看到的 md5 若來自 Drive 的舊快取（最終一致性），會把已被別台更新的 session 當成沒變。與 `_really_gone` 今天對單查的信任相同，沒驗到 | 記錄 |

### 判斷點（PM 已裁）

- **J-1　單查沒有定論時**：A 退回今天的完整路徑（**已裁**）。理由：a2 不比今天多開任何一種情況，也不改今天離線時以本機版接續的既有行為與風險（2.5）。B 用本機版直接開、C 確認不了就拒絕，都會改變既有行為，不採。
- **J-2　`recover_pending` 的完整列表**：另開單（**已裁**），不在這張。
- **J-3　主 spec 加條文**：加（**已裁**），PM 派作者在實作 PR 寫。
- **J-4　本機已標「雲端沒有」**：不單查，走今天的路徑（**已裁**）。另兩個沒採的選項：單查看到就清標記（要改主 spec）；單查看到但保留標記並提示要完整同步（不破例，但多一種訊息，今天的路徑在節流過期時已會自己清）。

## 9. 架構清單（給非作者審查者）

1. 模組切割（2.2）：`seen_current` 是否真的唯讀；`cli` 有沒有長出刪除判定。
2. 介面（2.3）：六步是否涵蓋所有回 False 的理由；回 True 的條件是否足以支持 2.5 的每一句。
3. 依賴方向（2.4）：沒有新邊、沒有環。
4. SOLID（第 3 節）。
5. 與既有決策一致：Q4、#152／#159、V6、D-41、#119——在「零寫入」之下是否還有任何破口。
6. 契約（第 5 節）：C-1…C-12 是否可測、是否對得到 2.3 的每一步。
7. 測試策略（第 6 節）與 PR 切分（第 7 節）。
8. 風險（第 8 節）是否如實；D-42 與總圖的登記是否與本文一致。
