# #602 (a2)：`agora continue` 的開啟路徑只查要接的那一個 session

- 單：#602（d，必經架構師）。範圍依 PMO 11-29 裁定：只做 (a2)；(a1) 增量列表、(a3) 不做；(b) 屬別的專案。
- 模式：作者模式（架構師親寫；要由非作者審查者照文末的架構清單審）。
- 依據的程式現況：main `5786048`。引用寫符號名，不寫行號。
- 版本：v1（2026-11-29）。

## 1. 現況（讀碼所得）

`cmd_continue` 在開 agent 之前對 Drive 做的事：

| 步驟 | 符號 | 對 Drive 的呼叫 |
|---|---|---|
| ① | `_sync_for(paths, [id])` → `store.sync(paths, throttle=True)`；本機沒有這個 id 時再 `store.sync(paths)` | 節流（300 秒）過期時一次完整列表 `lsjson gdrive:sessions -R …`，加上改過的 `session.md` 下載；本機不認得時不管節流再一次 |
| ② | `_refuse_if_gone` → `_need_in_cloud`（看標記）→ `_lost_in_cloud` | **每次**一次完整列表（不節流）；列表裡沒有才 `_really_gone`（一次 directed look） |
| ③ | `_load_for_launch` → `store.fetch_raw` | 只抓這一個 session 的 raw（鏡像已有且 md5 對就不連線） |
| ④ | `main` 在每個指令前跑的 `recover_pending` | 有上一輪留下的 pending 記錄時：`_final_write` → `_write_target(check_drive=True)` → `_lost_in_cloud`，每筆記錄一次完整列表；判定不在時再一次 `store.sync(strict=True)` |

所以一次正常的開啟最少一次、常見兩次完整列表（#602 記的 24–55 秒一次），sidecar 等 60 秒就逾時。

其他事實：

- `continue` 只收一個 id（`_the_id`）。用 tag／`role:` 搜尋挑 session 是呼叫端先跑 `agora search`、再把 id 交給 `continue`；`continue` 裡沒有搜尋。（sidecar 端怎麼挑，屬別的專案，沒看；這一句是從 agora 的介面推論。）
- `--no-sync`、`--strict` 是 search 的旗標；`--no-sync` 對 `continue` 的唯一作用是讓 `recover_pending` 只印提醒。
- 完整同步對單一 session 做的「取得最新內容」是 `store.sync` 的這一段：列表裡的 `session.md` md5 與索引的不同（或鏡像沒有檔）→ 下載 `session.md` 到鏡像 → `split_document`／`validate` → `raw_state(raw, 這個資料夾的檔)` → `index.put`。`_load_for_launch` 之後照索引裡的 header 抓 raw。索引的 header 過期，接續的起點就過期。
- `Drive.list_one(ulid, timeout=…)` 的回傳（`{檔名: md5}`）與完整列表裡單一資料夾的形狀相同（完整列表只留第二層的檔）。
- `_directed_look`／`_folder_state` 已是「不存在」與「查不到」的唯一判讀處；`look_timeout()`（`AGORA_LOOK_TIMEOUT_SECONDS`，預設 10 秒）已套在所有 directed look 上（D-41）。

## 2. 設計

### 2.1 原則：快路徑只處理「還在、沒有疑點」；其他情況原封不動走現在的路徑

對要接的那一個 session 做一次 directed look。**只有**「資料夾還在、有 `session.md`、內容可用」時，就地把這一個 session 的鏡像與索引更新到 Drive 的版本，然後直接開 agent，不做完整列表。

任何其他結果（查不到、逾時、不存在、空的、孤兒、本機已標「雲端沒有」、還沒寫完、讀不到）**快路徑不下結論、不動任何標記**，退回現在的 `_sync_for`＋`_refuse_if_gone`，行為與今天逐字相同。

理由：

- 刪除判定完全沒有新規則。「不在」仍然要完整列表＋directed look 兩個訊號（`_lost_in_cloud`、#152／#159），標記仍只在完整列表成功時移動（Q4）。快路徑唯一的新結論是「看到了」，而看到不會誤判成刪除（V6 的反面）。
- 常見情況（session 還在）省掉全部完整列表；少見情況的代價與今天相同（查不到時多付一次最多 10 秒的 look）。
- 三天內要合、要與 #600 一起部署：改動面只有開啟路徑的一個分支。

### 2.2 模組切割

| 模組 | 改動 | 不做什麼 |
|---|---|---|
| `agora.store` | 新增 `refresh_one`：對一個 session 做 directed look，還在就把這一個的鏡像與索引更新到 Drive 的版本 | 不判定刪除、不動 `cloud_missing` 標記、不寫 `last-sync`／`unfinished.json`／`missing-look`、不列整個 `sessions/` |
| `agora.cli` | `cmd_continue` 先叫 `store.refresh_one`；回 `None` 才走原本的 `_sync_for`＋`_refuse_if_gone` | 不改 `_sync_for`、`_lost_in_cloud`、`_refuse_if_gone`、`_write_target`、`recover_pending`；`show`／`edit`／`merge`／`search` 不變 |

不新增模組、不新增環境變數、不新增旗標。

### 2.3 介面

```python
# agora/store.py
def refresh_one(paths: Paths, ulid: str, drive: Drive | None = None, *,
                warn=warn) -> "Index | None":
    """一次 directed look 就能確定「還在、可用」時，回傳已含這個 session 最新版的索引；
    不能確定時回 None（原因經 warn 說一行），呼叫端改走完整同步。"""
```

步驟與各種結果（順序即判斷順序）：

| # | 條件 | 對 Drive | 本機寫入 | 回傳 |
|---|---|---|---|---|
| 0 | 一律先 `index_pending`（只動本機，與 `sync` 相同） | 無 | 既有行為 | — |
| 1 | `ulid` 在 `queued_for_trash`（這台刪的，等搬走） | 無 | 無 | `None` |
| 2 | 索引已標「雲端沒有」（`not index.cloud_has`） | 無 | 無 | `None` |
| 3 | `ulid` 在 `waiting_ulids` 且 `never_confirmed`（這台剛建、還沒上去） | 無 | 無 | 索引（本機就是唯一的版本；與 `_lost_in_cloud` 的同一條豁免一致） |
| 4 | `_folder_state(_directed_look(...))` 是 `failed`（含逾時）／`gone`／`empty`／`orphans` | 一次 `lsjson gdrive:sessions/<ulid>` | 無 | `None` |
| 5 | `alive`，`ulid` 在 `waiting_ulids`（本機有比 Drive 新的版本在排隊） | 同上一次 | 無（不下載較舊的 Drive 版） | 索引 |
| 6 | `alive`，索引的 md5 等於列到的 `session.md` md5，鏡像有檔 | 同上一次 | 無 | 索引 |
| 7 | `alive`，內容不同或本機沒有：下載 `session.md`，header 讀得出、`raw_state` 是 `True` 或 `None`（舊格式 raw，與 `sync` 相同只說一行） | 再一次 `copyto …/session.md` | 鏡像的 `session.md` 換成新版、`index.put` | 索引 |
| 8 | 同 7，但下載失敗、header 讀不出，或 `raw_state` 是 `False`（還沒寫完） | 同 7 | **無**（鏡像與索引維持原樣） | `None` |

要求：

- 第 7、8 步的下載先落在暫存位置，確定可用才換進鏡像（同一個檔案系統上改名）；第 8 步不能留下換到一半的鏡像。「還沒寫完」的記帳（`unfinished.json`、從索引拿掉）留給完整同步，它有完整列表才准改（#119）。
- `AGORA_LOOK_TIMEOUT_SECONDS` 的值不合法時照 D-41 報錯往上拋，不當成「查不到」。
- 不寫 `<state>/last-sync`：沒有做完整列表，節流的時鐘不能被它推進。
- 第 3、5 步之外不讀 outbox 的內容；不呼叫 `_index_outbox`、`_trim_staging`、`_confirm_missing`。

```python
# agora/cli.py：cmd_continue 內，取代現在的「_sync_for → 第二次 cross-agent 檢查 → _refuse_if_gone」
index = store.refresh_one(paths, _ulid_of(source_id))
if index is None:                       # 沒有定論：今天的路徑，一字不改
    index = _sync_for(paths, [source_id])
    _refuse_cross_agent_source(index, [source_id], agent.name)
    _refuse_if_gone(paths, index, source_id)
else:
    _refuse_cross_agent_source(index, [source_id], agent.name)
parent = _header_for(index, source_id)
```

（上面是介面與呼叫順序的示意，不是實作；抽成一個小 helper 與否由實作決定，但 `refresh_one` 之前的本機檢查——`--agent` 的各種拒絕、`_check_add_tags`、第一次 `_refuse_cross_agent_source`——順序不變。）

- `--fork` 走同一條：它同樣要讀父 session 的最新版，今天也過同樣的檢查。
- 診斷輸出：快路徑成立時不多印任何字。回 `None` 且曾經問過 Drive 時（第 4、8 步）經 `warn` 說一行，格式 `直接查 <ulid> 沒有定論（<原因>），改走完整同步`；原因是固定字串（查詢失敗或逾時／不存在／空資料夾／只剩孤兒檔／還沒寫完／讀不到）。第 1、2 步不印（沒有問 Drive，接下來的路徑自己會說）。
- 相容性：指令列、exit code、成功時的輸出都不變。查不到時多一行 stderr。

### 2.4 依賴方向

`cli → store → (header、rclone)`，與總圖相同；`refresh_one` 只用 `store` 內既有的 `Drive.list_one`／`Drive.download`、`_directed_look`、`_folder_state`、`raw_state`、`Index`、`index_pending`、`waiting_ulids`、`never_confirmed`、`queued_for_trash`。沒有新的邊，沒有環。總圖不必改結構；合併後在公開介面清單加 `store.refresh_one`、決策清單登記一條（收尾時另一個 PR，照 #598／#600 的做法）。

### 2.5 回答 BRIEF 的六題

1. **哪些入口算開啟路徑**：`agora continue session <id>`（含 `--fork`、`--headless`）從進 `cmd_continue` 到開 agent 之前。`continue` 只收 id；用搜尋挑 session 是呼叫端的 `agora search`，那一段**不改**：search 維持節流的完整同步，索引最多舊 300 秒，與今天相同；要確定看得到別台剛寫回的就用既有的 `search --strict`。理由：(a2) 的裁定是開啟路徑，搜尋要「看得到新 session」本質上需要列表，那是 (a1) 的題目。挑出 id 之後，內容的新舊由 `refresh_one` 保證（第 6、7 步），不受搜尋索引過期影響。`--no-sync` 的語意不變。
2. **四種結果**：在 → 更新這一個、開 agent；不在／查不到／逾時（以及空的、孤兒）→ 快路徑不下結論，走今天的完整路徑，刪除判定與標記規則完全沿用（Q4、#152／#159、V6、D-41 的 timeout）。「本機比雲端舊」今天靠 `store.sync` 的逐 session 更新那一段；之後由 `refresh_one` 的第 7 步對這一個 session 做同一件事，raw 仍由 `_load_for_launch` → `fetch_raw` 依新 header 抓。
3. **存回是否依賴先前的完整同步**：不依賴。定期寫回的 `_write_target(check_drive=False)` 本來就不問 Drive；最後一次寫回與補存自己叫 `_lost_in_cloud`，必要時自己 `store.sync(strict=True)`。快路徑不寫 `last-sync`，下一個節流同步照自己的時鐘判斷；不動標記、`unfinished.json`、`missing-look` 游標，刪除偵測的輸入不變。快路徑 `index.put` 進去的 md5 就是 Drive 的 md5，下一次完整同步看到相同就跳過，不會重抓。（`_save_continue` 的前段——到它呼叫 `_save` 為止——沒有呼叫 `store.sync`、`_lost_in_cloud` 或列表；它呼叫的 `_save` 與其後的部分沒有逐行讀，標為沒驗到。）
4. **介面**：見 2.3。
5. **契約與測試**：見第 5、6 節。
6. **PR 切分**：一個 PR（第 7 節）。

## 3. SOLID 與該層級的檢查

- **S**：符合。`refresh_one` 只做「把一個 session 更新到 Drive 的版本，或說做不到」；刪除判定留在 `_lost_in_cloud`／`sync`。
- **O**：符合。既有的 `sync`、`_lost_in_cloud`、`_refuse_if_gone` 不改，新路徑是加在前面的一個分支。
- **L**：不適用（沒有繼承或替換）。
- **I**：符合。`cli` 只多用一個函式；回傳 `Index | None`，不外露 look 的內部狀態。
- **D**：符合現況的做法。`drive` 可注入（測試與 `sync` 相同的方式），`warn` 可注入。
- **重複**：`refresh_one` 第 7 步與 `sync` 迴圈裡的單筆更新是同一套規則。要求實作抽出共用的單筆判讀（讀 header、`validate`、`raw_state`），不要抄一份；`sync` 的批次下載與 `unfinished` 記帳留在 `sync`。這是唯一會碰到 `sync` 本體的地方，只准抽函式、行為不變（既有測試全綠為證）。
- **不符合處**：無。

## 4. 被捨棄的方案

| 方案 | 為何捨棄 |
|---|---|
| directed look 說「不存在」就直接拒絕／標記 | 把刪除判定從兩個訊號降成一個，要改 session-sync 主 spec 的「只有完整列表成功時才標」，超出 d 的範圍；而且「不在」很少見，省不到什麼 |
| 查不到或逾時時用本機的版本直接開 | 壞日子比較快，但本機可能比 Drive 舊，接續後寫回會蓋掉別台的新內容。列為 J-1 的選項 B，不建議 |
| 把 `_lost_in_cloud` 整個改成只做 directed look | 會同時改到 `edit`、最後寫回與補存；補存判定「不在」會另存新 session，正是 #152 出過事的地方 |
| 在 `continue` 加 `--no-sync`／新旗標或環境變數開關 | 呼叫端（sidecar）要跟著改、要跨專案協調；預設行為就該是快的 |
| 開啟時只在節流內沿用索引、不問 Drive | 300 秒內別台寫回的內容看不到，接續起點過期 |
| 增量列表（a1）、背景同步（a3） | PMO 裁定不做 |

## 5. 給實作的可驗收契約

測試一律用既有的 fake rclone，從它的 `calls.log` 數呼叫：「完整列表」＝含 `lsjson` 與 `-R` 的列；「單查」＝ `lsjson gdrive:sessions/<ulid>` 的列。前置除另外說明外：本機沒有 pending 記錄、目標沒有被標記、不在 outbox、不在刪除佇列。「開了 agent」用既有的假 agent 判定。

| 編號 | 輸入 | 輸出或錯誤 |
|---|---|---|
| C-1 | Drive 與本機同版，`last-sync` 過期（或不存在），`continue <id>` | 完整列表 0 次、單查恰 1 次、`session.md` 下載 0 次；開了 agent；`last-sync` 沒有被建立或改動 |
| C-2 | Drive 的 `session.md` 比本機新（raw 完整） | 完整列表 0 次、單查 1 次、`session.md` 下載 1 次；索引的 header 與鏡像是 Drive 的版本；agent 以新版的 raw 啟動 |
| C-3 | 本機索引沒有這個 id，Drive 上有且完整 | 完整列表 0 次；索引有了這一筆；開了 agent |
| C-4 | 單查失敗（fake 讓那一個 `lsjson` 失敗） | stderr 有一行「直接查 … 沒有定論（查詢失敗或逾時）…」；之後的行為與今天相同（至少 1 次完整列表，照其結果開或拒絕）；快路徑沒有新增或清掉任何標記 |
| C-5 | 單查逾時（`list_one` 收到的 `timeout` 等於 `look_timeout()`，逾時回 `StoreError`） | 同 C-4 |
| C-6 | 單查說不存在，完整列表裡也沒有 | exit 1、訊息是既有的「雲端沒有」兩個選擇、沒有開 agent（今天的 `_refuse_if_gone` 結果） |
| C-7 | 單查說不存在，但完整列表裡有（壞日子的不一致） | 不拒絕為「雲端沒有」；不新增標記（兩個訊號的規則沒有被繞過） |
| C-8 | 單查回空資料夾，或只有沒有 `session.md` 的檔 | `refresh_one` 回 `None`、不動標記、鏡像與索引不變；走完整路徑 |
| C-9 | 本機已標「雲端沒有」 | 單查 0 次；exit 1 與今天相同的訊息；沒有開 agent |
| C-10 | 目標在這台的刪除佇列 | 單查 0 次、`session.md` 下載 0 次；結果與今天相同 |
| C-11 | 目標在 outbox 且 Drive 從未確認過 | 對這個 id 的 `lsjson` 0 次（完整列表與單查都是 0）；開了 agent |
| C-12 | 目標在 outbox、Drive 上有較舊的版本 | 完整列表 0 次、單查 1 次、`session.md` 下載 0 次；索引那一列不變；開了 agent |
| C-13 | Drive 的 `session.md` 是新的，但它指的 raw 還沒齊 | `refresh_one` 回 `None`；鏡像的 `session.md`、索引那一列、`unfinished.json` 與呼叫前逐位元相同；之後走完整路徑 |
| C-14 | 下載到的 `session.md` header 讀不出 | 同 C-13 的「不變」；回 `None` |
| C-15 | `AGORA_LOOK_TIMEOUT_SECONDS=abc` | 報設定錯誤、非 0 結束、沒有開 agent；不是「查不到」 |
| C-16 | `continue <id> --fork`，其餘同 C-1 | 同 C-1 的呼叫次數；fork 出新 session |
| C-17 | `refresh_one` 的任何一種結果 | 不寫 `last-sync`、`unfinished.json`、`missing-look`，不呼叫完整列表（對 `store.refresh_one` 直接測，逐種結果比對檔案與 `calls.log`） |
| C-18 | `show`／`edit`／`merge`／`search` 在同樣前置下 | 對 Drive 的呼叫與改動前相同（既有測試不改而全綠） |

## 6. 測試策略

- **層級**：C-17、C-8、C-13、C-14 在 `store` 層直接測 `refresh_one`（單元）；其餘在 `cli` 層以 `cmd_continue`／`main` 加假 agent 測（與 `tests/unit/test_continue_start_child.py`、`test_directed_confirm.py` 同層）。新檔 `tests/unit/test_continue_directed_look.py`，第一行 `import _guard`。
- **替身**：fake rclone（`calls.log` 數呼叫；`FAKE_RCLONE_FAIL` 讓單查失敗；`FAKE_RCLONE_OMIT` 做 C-6／C-7 的列表缺漏；不存在用 fake 既有的「directory not found」與 `FAKE_RCLONE_NOT_FOUND_RC=3` 各一）。逾時沿用 `test_sync_missing_looks.py` 的做法（替換 `Drive.list_one` 或 fake 的延遲），不真的等 10 秒。
- **轉紅**：C-1、C-2、C-3、C-11、C-12、C-16 在改動前必紅（今天至少 1 次完整列表）；其餘是保護既有行為的迴歸，改動前後都要綠，但把 `refresh_one` 的對應分支拿掉或改錯時要紅（由審查隊員以變異確認，門檻由 PM 定）。
- **不驗的**：真機耗時（要本人單次授權，本設計不量）。

## 7. PR 切分

一個 PR：`store.refresh_one`（含抽出與 `sync` 共用的單筆判讀）＋ `cmd_continue` 的分支 ＋ 新測試檔 ＋ README／`docs` 裡描述 `continue` 開啟流程的段落（若有）。主 spec（`session-continue`）要不要加一條「開啟時只查要接的那一個」由 PM 決定並撰寫；建議加，文字可直接取 C-1、C-4、C-6。

## 8. 風險與未決

| 項目 | 說明 | 誰決定 |
|---|---|---|
| R-1 | **`recover_pending` 仍在開啟路徑上做完整列表**：有上一輪留下的 pending 記錄時，每筆一次（見第 1 節 ④）。PM 重開若緊接在上一輪被收掉之後，而上一輪沒來得及自己收尾，這次開啟仍會慢。會不會留下 pending 記錄取決於 sidecar 怎麼收掉 agent，沒驗到 | J-2 |
| R-2 | 壞日子（單查失敗或逾時）比今天多等最多一個 `AGORA_LOOK_TIMEOUT_SECONDS`，之後與今天一樣慢 | J-1 |
| R-3 | 快路徑不叫 `kick_uploader`。今天節流內的開啟同樣不叫，接續後的寫回會自己處理 outbox；但「節流過期的開啟順手喚起上傳」這個副作用沒有了。影響沒驗到；建議實作時確認寫回路徑確實會喚起，不行就在 `cmd_continue` 的快路徑補叫一次（只起本機背景行程） | 實作回報、架構師判 |
| R-4 | 第 5 步假設「在 outbox 的 session，索引裡已是本機的新版」（寫入時 `remember`、`_index_outbox`）。只看了 `_index_outbox` 與 `remember` 的呼叫點，沒有逐一驗每條寫入路徑 | 實作以 C-12 驗 |
| R-5 | 單查「還在」而完整列表其實會說它被刪——不可能同時成立；反向（單查看到舊快取）屬 rclone／Drive 的一致性，沒驗到，與 `_really_gone` 今天的假設相同 | — |
| R-6 | 真機上單查一個資料夾要多久沒有量（#600 的 look 逾時預設 10 秒是同一個呼叫） | 本人授權才量 |

### 判斷點

- **J-1　單查查不到或逾時時怎麼辦**
  - A（建議）：退回今天的完整路徑。行為與今天相同，不會以過期的本機版本接續；代價是壞日子仍可能超過 sidecar 的 60 秒。
  - B：直接用本機的版本開。壞日子也快；但本機若比 Drive 舊，接續後寫回可能蓋掉別台的內容。
  - 屬行為取捨，請 PM 定；選 B 要改 C-4、C-5。
- **J-2　`recover_pending` 的完整列表要不要一起處理**
  - A（建議）：這張單不動，另開單。補存判定「不在」會另存新 session，是 #152 出事的同一條路，要兩個訊號，不適合在三天的 d 裡改。請 PM 先確認實際的重開流程會不會留下 pending 記錄（看 sidecar 收掉 agent 的方式或既有 log），再決定那張單的優先序。
  - B：這張單一起改成「單查還在就不列表」。可行，形狀與 `refresh_one` 相同（還在 → 目標沒丟；其他 → 今天的路徑），但要多一組補存的契約與測試，範圍變成兩條路徑。
- **J-3　主 spec 要不要加條文**（第 7 節）：建議加；PM 的職權。
- **J-4　本機已標「雲端沒有」、但單查會看到它（別台傳回來了）**
  - A（建議）：照 C-9，不單查，走今天的路徑（節流內仍拒絕，節流過期後完整同步會清標記）。標記只在完整列表時移動的規則不破例。
  - B：單查看到就清標記並開啟。較順，但要改主 spec「標記何時移動」。

## 9. 架構清單（給非作者審查者）

1. 模組切割（2.2）：新函式的職責與「不做什麼」是否成立；`cli` 有沒有長出刪除判定。
2. 介面（2.3）：`refresh_one` 的八種結果是否窮盡、互斥；回 `None` 的每一種是否都真的「什麼都沒改」。
3. 依賴方向（2.4）：沒有新邊、沒有環。
4. SOLID（第 3 節）：逐項；特別看「重複」那一條的抽取範圍。
5. 與既有決策一致：Q4（標記只在完整列表時動）、#152／#159（不在要兩個訊號）、V6（看不到不是不在）、D-41（look 的 timeout、設定錯不吞）、#119（`unfinished.json` 只在完整列表時改）。
6. 契約（第 5 節）：C-1…C-18 每條是否可測、是否對得到 2.3 的某一步；有沒有哪一步沒有契約。
7. 測試策略（第 6 節）與 PR 切分（第 7 節）。
8. 風險與判斷點（第 8 節）：J-1…J-4 的選項是否完整。
