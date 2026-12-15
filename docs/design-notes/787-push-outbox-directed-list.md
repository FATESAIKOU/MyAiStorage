# #787：push 的兩條常用路徑也改走定向列表（outbox／staged 上傳、背景上傳的確認列表）

狀態：設計提案，待審查。架構師只讀程式碼、只跑假 rclone；未連線、未量測真 Drive，未改任何實作碼。
本檔回答 PMO 的四個問題（①兩條常用路徑能不能走定向列表、②不違反 #799 的條件、③等鎖／背景上傳持鎖、
④「追加 2 行重寫整份」是否在本單範圍）。

**結論（先講判斷）**

- ① 可以。兩條常用路徑的整庫列表**全部**都有定向的等價查法；`cache.push` 那一處只要改「略過判斷讀哪個時間點的 outbox」，
  `upload_batch` 的三處則要換成逐筆定向查詢（含一個新的「單一資料夾 ID」查法）。
- ② 不新增覆寫路徑。所有新查法都走**同一條檢查鏈**（`publish.refuse_mirror` → `lease.gate` → `lease._look`），
  且一律 fail closed（看不到＝等下一輪）。
- ③ 定向化會把「持鎖者卡在 300 秒整庫列表」這個實測主因移除；剩下的等待是**持鎖者自己的 copy 時間**（43 MB 約 180 秒），
  那段不在本設計能解決的範圍，需要另一個單（per-session 鎖或把背景每輪切小）。
- ④ 不屬 #787（屬 C 不做）。追加 2 行要重傳 39.5 MB 是 `session.md` 整份發布的**既有格式性質**，不是 #787 的退化；
  但有一個同屬本單、便宜且安全的修正：**Drive 上 md5 已相同時不要重傳 session.md**（C-8），它才是「確認已在雲端」
  那次 push 的主要成本（推論，見 §9）。

---

## 1. 現況：兩條常用路徑的整庫列表呼叫點

`cache.push`（`src/agora/cache.py:315-465`）的鎖內段先跑一輪 outbox（`store.push_outbox`，`cache.py:365`），
鎖外再決定要不要列整庫（`_can_skip_listing`，`cache.py:300-312`）。`store.upload_batch`
（`store.py:2798-2820` → `_upload_batch`，`store.py:2823-...`）在**有 `.update` 項目**時列三次整庫，
沒有 update 時列一次（確認）。整庫列表的 argv 是
`lsjson gdrive:sessions -R --fast-list --hash`（`store.py:903`），單次上限 `RCLONE_LIST_TIMEOUT = 300.0`
（`store.py:44`，由 `rclone_call_limit`，`store.py:652-667` 決定）。

### 1.1 假 rclone 重現（`tests/fakes/fake_rclone.py`，原樣貼出）

隔離：`HOME`／`TMPDIR`／`AGORA_CONFIG`／`AGORA_CACHE_DIR`／`AGORA_STATE_DIR` 全在自己建的暫存目錄，
執行前斷言 `Paths.from_env()` 三者與 `HOME`、`TMPDIR` 都在其下（與 `tests/perf/measure_continue_mem.py` 同一寫法）。
探針不在 repo 內（`/tmp/opencode/probe787.py`），每次呼叫來自假 rclone 的 `calls.log`。
下列每行是 `calls.log` 的 argv 原樣，只有暫存目錄前綴縮成 `<cfg>`（`--config <cfg>/config/rclone.conf`）
與 `<cache>`（state 路徑）。

```
=== S1 剛 import（stage＋remember）後 push —— 6 次 rclone 呼叫 ===
 1. `<cfg> --ask-password=false mkdir gdrive:agora`          ← 空的假 Drive 第一次跑才有（root 資料夾 bootstrap）
 2. `<cfg> --ask-password=false lsjson gdrive: --dirs-only`  ← 同上
 3. `<cfg> --ask-password=false --drive-root-folder-id agora copy <cache>/state/batch-… gdrive:sessions --no-traverse --ignore-times --files-from <cache>/state/.files-from-….txt`
 4. 同 3（raw 那一趟）
 5. `<cfg> --ask-password=false --drive-root-folder-id agora lsjson gdrive:sessions -R --fast-list --hash`  ← 確認列（store.py:3107）
 6. 同 5                                                    ← cache.push 自己（cache.py:377）
  -> 整庫遞迴列表 2 次、定向列表 0 次（1、2 不是 push 的成本，第二次以後的 push 不會有）

=== S2 追加 2 行（stage update=True）後 push —— 5 次 rclone 呼叫 ===
 1. `… lsjson gdrive:sessions -R --fast-list --hash`      ← upload_batch 第一列（L7 存在檢查，store.py:2869）
 2. 同 1                                                  ← upload_batch 第二列（copy 前，store.py:2933）
 3. `… copy …batch-… gdrive:sessions --no-traverse --ignore-times --files-from …`
 4. 同 1                                                  ← upload_batch 確認列（store.py:3107）
 5. 同 1                                                  ← cache.push 自己（cache.py:377）
  -> 整庫遞迴列表 4 次、定向列表 0 次

=== S3 背景上傳器（upload_batch，無 selected）送一筆 update —— 4 次 rclone 呼叫 ===
 1、2. `… lsjson gdrive:sessions -R --fast-list --hash`（2869、2933）
 3.    copy
 4.    `… lsjson gdrive:sessions -R --fast-list --hash`（3107）
  -> 整庫遞迴列表 3 次、定向列表 0 次

=== S4 參考：#799 的略過路徑（outbox 空的、只有 mirror） —— 3 次 rclone 呼叫 ===
 1. `… lsjson gdrive:sessions/<ULID> --hash --files-only`   ← cache.push 的定向 look
 2.    `… copy <cache>/state/pushbatch-… gdrive:sessions --no-traverse --ignore-times --files-from …`
 3. `… lsjson gdrive:sessions/<ULID> --hash --files-only`   ← `_push_chunked` 的確認（store.py:1923-1924）
  -> 整庫遞迴列表 0 次、定向列表 2 次
```

與實測對照（`MyAiStorage-team/W4-787-MEASURE-MSG.txt:6-9`）：同一台 Drive 上整庫遞迴列表超過 300 秒、
同一 session 的定向列表 4.1 秒；只列第一層 53 秒。也就是說 S1 的 2 次、S2 的 4 次、S3 的 3 次，
在 9,701 個 session 的 Drive 上每一次都可能吃滿 300 秒（`RCLONE_LIST_TIMEOUT`，`store.py:44`），
而定向查詢是秒級。

### 1.2 一個必須先講的陷阱：naive 地放寬略過條件會**多傳一次 39.5 MB**

`_can_skip_listing`（`cache.py:300-312`）現在把「在 push 開始時的 outbox 快照裡」當成不能略過的理由
（`ulid in staged`）。若只把這個條件拿掉，略過分支（`cache.py:394-415`）會對「這一輪剛自己傳成功的 id」
再做一次定向 look 與 `_push_mirrored`，而 `_push_chunked` **無條件重送 session.md**（`store.py:1918-1919`）。
用假 rclone 實跑（把上述修改套在 `/tmp` 的副本上，不動 repo）確實多出一次 copy：

```
S2 calls（只改 _can_skip_listing，沒改略過分支）：
    lsjson gdrive:sessions -R …   ×2
    copy …batch-…        ← outbox 那一趟
    lsjson gdrive:sessions -R …
    lsjson gdrive:sessions/<ULID>
    copy …pushbatch-…    ← 多出來的第二次 39.5 MB
    lsjson gdrive:sessions/<ULID>
```

所以 C-1 不是「改一個判斷」，是「改判斷＋在略過分支補上『這一輪已發布』那個結果」。
兩者一起做之後（同一份 `/tmp` 副本）：

```
S1：整庫 2 → 1、copy 不變、無多餘 copy
S2：整庫 4 → 3、copy 不變、無多餘 copy
S3：整庫 3 → 3（背景那三處還沒動）
S4：整庫 0（不變）
```

---

## 2. 每個整庫列表呼叫點：為了什麼判斷？定向列表答得出來嗎？

| # | 呼叫點 | 為了什麼判斷 | 定向查法 | 答得出同樣答案？ | 風險 |
|---|---|---|---|---|---|
| A | `cache.py:375-379`（`cache.push`） | 每個指定 id「雲端有沒有它」（K1 不復活）、離線訊號、孤兒補完 | `store._directed_look(ulid)`（#799 已實作） | 是 | 無新增；見 §2.1 |
| B | `store.py:2865-2880`（update 第一列） | ①資料夾還在、裡面還有 `session.md`（L7 防復活）②裡面有沒有 `lease.json` ③列不出來就讓 update 等下輪（V6） | `_directed_look(ulid)`；`sessions/` 整個不見的歧義用 `_directed_look(drive, "")` | 是（比整庫更準） | 需要新規則分辨「folder 不在」與「`sessions/` 不在」，見 C-4 |
| C | `store.py:2932-2943`（update 第二列） | ①貼著 copy 的防復活窗口 ②給 `publish.refuse` 的雲端 session.md md5（#695 C-6 租約／base）③`on_drive` 給段去重（`store.py:3042-3049`）④`ids_before`（#164 purge 偵測） | 同一筆的 `_directed_look(ulid)`（md5／檔名）＋ `folder_id_of(ulid)`（資料夾 ID） | 是 | 資料夾 ID 要新的查法（C-3），拿不到就等 |
| D | `store.py:3106-3109`（確認列） | ①每筆 session.md 的 md5 是否就是剛送的那份（H1，決定它能不能離開 outbox）②update 的 `ids_after`（#164） | `drive.list_one(ulid)`（md5）＋ `folder_id_of(ulid)`（ID） | 是 | 每筆 1～2 次呼叫；outbox 大時呼叫數線性成長（§8.3） |
| E | `store.py:2090-2106` 的 `_ids_of` → `drive.folder_ids()`（`store.py:921-926`，一層 `--dirs-only`） | 補齊整庫列表沒帶到的資料夾 ID | 每筆 `folder_id_of(ulid)` | 是 | 一層列表實測 53 秒，不能留在快速路徑 |

不在本設計範圍（同樣會列整庫、但不在 push 路徑）：`cache.pull`（`cache.py:178`）、`store.sync`（`store.py:3975`）、
`delete_session` 的 purge 後確認（`store.py:4206`）、`cli.py:441,604`、`migrate.py:475`。它們各有自己的期限與語意，
本單不動，也不因本設計變慢或變快。

### 2.1 呼叫點 A 的細節

`_can_skip_listing` 目前的三個排除理由各有來源：`in staged`＝push 送出前的 outbox 快照（這次要改的就是它）、
`(paths.outbox / ulid).is_dir()`＝決策當下去的、`queued_for_trash`、`沒有 mirror session.md`。
前兩者其實是同一個問題的兩個時間點：**「這一刻那一版是否還沒上雲端」**。這正是
`store.waiting_ulids`（`store.py:1685-1693`，含 `.old-`、`.done-`、F1）的定義。
所以呼叫點 A 的修法是：略過判斷只留「不是 `--not-exist-upload`、1～16 筆、每筆本機有 mirror session.md、
不在刪除佇列」；**逐筆**再分三種：

1. 在快照裡（`staged`）：這一輪 outbox 那一趟就是它。
   - 不在 `left`（`push_outbox` 回傳的仍待送集合）⇒ 它已由本輪發布、H1 已在離開 outbox 前驗過 md5 ⇒
     `done += 1`，**不做 look、不做 mirror push**（與整庫分支 `cache.py:421-423` 同一個答案）。
   - 在 `left` ⇒ 丟 `StoreError("還沒上傳成功，仍在 outbox")`（與 `cache.py:422-423` 同一句）。
2. 不在快照、但此刻 `ulid in store.waiting_ulids(paths)`（另一個行程剛 stage，或有人正在比對 `.done-`）
   ⇒ 同一句錯誤、不上傳（#799 C-1(h) 的守門，只是把判準從 `outbox/<ULID>` 目錄升級為 `waiting_ulids`）。
3. 其餘 ⇒ #799 的定向 look 與 `_push_mirrored`。

`waiting_ulids` 比 `(paths.outbox / ulid).is_dir()` 嚴：另一個行程在「push 放掉鎖之後、逐筆迴圈之前」
搶到鎖把同一筆改名成 `.done-` 時，單看 `outbox/<ULID>` 會看成「沒有這筆」而把 mirror 舊版推上去；
`waiting_ulids` 看得到 `.done-`（`store.py:1671-1682`）。這是 C-1(h) 的補強，不是新行為。

---

## 3. 方案

### 3.1 選定：逐點把整庫列表換成「同一位置、同一判斷」的定向查詢（fail closed）

- A：見 §2.1（C-1）。不動 `--not-exist-upload`（`cache.py:428-444`、`_fresh_drive`、`_push_back` 全部照舊，C-5）。
- B／C：每個 update 一筆 `store._directed_look`
  - `there is True and files` ⇒ 照現行流程（存在檢查、`lease.json` 判斷、`publish.refuse` 的 base／租約、段去重）。
  - `there is False`（rc=3／"directory not found"）⇒ 再問一次 `_directed_look(drive, "")`（就是
    `_fresh_drive` 用的同一招，`cache.py:523-526`）：
    - `sessions/` 也不在 ⇒ 這是 N12 的「Drive 上根本沒有 sessions/」，不是「這筆被刪」⇒ 不 rescue，
      照現行 `remote is None` 的行為繼續（`_forget_folder_record`，然後 copy 會建立它）。
    - `sessions/` 在 ⇒ 資料夾真的不見了 ⇒ 走現行 `really_gone` 的結論（`store.py:2264-2311`）：rescure 成新 id（Y）。
    - `sessions/` 的 look 失敗 ⇒ 這一筆等下一輪（fail closed）。
  - `there is True and not files`（空資料夾）⇒ V6：不是證據，這一筆等下一輪。
  - `there is None` ⇒ 等下一輪（現行 V6 的同一句話）。
- D：每筆 `drive.list_one(ulid)` 取 md5（H1 的判準不變：只有 md5 相符才離開 outbox）；
  update 另外取 `folder_id_of(ulid)` 做 #164 的 ID 比較。
- E：`_ids_of` 在快速路徑不再呼叫 `drive.folder_ids()`。

### 3.2 「單一資料夾的 ID」怎麼拿（C-3 的未驗点）

`#164` 的 purge 偵測需要同一個資料夾 **before／after copy 的 Drive 資料夾 ID**（`store.py:3143-3160`、
`_recreated_by_us`，`store.py:2370-2403`），定向 `list_one` 只列子項、看不到資料夾自己的 ID。三個選項：

- **(a) 建議：`folder_id_of(ulid)`＝`rclone lsjson gdrive:sessions/<ULID> --stat`**。本機 rclone 1.60.1 的
  `lsjson --help` 有 `--stat  Just return the info for the pointed to file`，對目錄回一個 blob
  （本機目錄實測回 `"Size": -1` 的目錄項）。Drive backend 的這個 blob 是否帶 `ID` **未驗**（見 §8）。
  拿不到 ID ⇒ 這一筆等下一輪（與現行「拿不到資料夾 ID」同一條 fail-closed，`store.py:2989-2995`）。
- (b) 保留一層 `--dirs-only`（`folder_ids`，實測 53 秒）只在有 update 的回合用一次：可行但吃掉預算（§9），
  且在更慢的 Drive 上仍是 300 秒級。
- (c) 用「本輪沒有重送的檔案」的 **file ID** 當替代證據（需要 `list_one` 也回 ID，改動 `dict[str,str]` 契約、
  波及 `lease._look`、`_push_chunked`、#799 的 LSP 論證）。只覆蓋「有舊檔存活」的情況，
  「全部重送」時仍需要 (a)。**不建議**，列為未來優化。

### 3.3 被捨棄的方案

- **分頁式列表**：rclone 不提供 `lsjson` 分頁（`--fast-list` 就是一次抓全部），Drive 的 pageToken 沒有暴露；
  而且「第 N 頁」與「某個 ULID 在不在」無關。做不到。
- **限時快取整庫列表（TTL）**：確認列表要的是 copy **之後**的 md5，任何快照都不行；
  當成「存在證據」用的舊列表正是 #152／#164 禁止的（Drive 壞天氣會漏資料夾）。
- **把 push 的期限調大**：#787 的驗收是「在期限內」，且 300 秒 × 4 次列表在任何合理期限下都不成立。
- **背景上傳不阻擋 push（只靠鎖策略）**：這是 ③ 的另一半（§7），不是列表問題的替代方案；
  單靠它，持鎖者自己還是每次卡 300 秒 × 3。
- **整個 `upload_batch` 改成「一輪只處理一筆」**：會讓 copy 次數變成 N 倍（`copy --files-from` 的批次優點消失，
  見 `store.py:2490-2498` 與 `_build_batch`），不在本設計。

---

## 4. 模組切割與介面

- 依賴方向不變：`cache → store`、`cache → publish`、`store → publish`、`store → lease`；**不新增**反向依賴，
  `store` 不會 import `cache`（所以「`sessions/` 在不在」的查法放在 `store._directed_look(drive, "")`，
  而不是呼叫 `cache._fresh_drive`）。
- 新增模組級介面（皆向後相容）：

```python
# store.py
def folder_id_of(drive: Drive, ulid: str) -> str | None:
    """`sessions/<ULID>` 這一層資料夾自己的 Drive ID（#164 purge 偵測）；拿不到回 None。"""

def _update_state(drive: Drive, ulid: str) -> "_Look | None":
    """update 的 copy 前狀態：定向 look 的結果，或 None（sessions/ 不在，N12）。"""
```

- 既有簽名不改：`store._listing_with_md5`、`drive.list_one`、`_push_chunked`、`_push_session_md_only`、
  `publish.refuse`、`lease.gate` 全部照原樣；`upload_batch`／`push_outbox` 的對外簽名不變。
- `cache._can_skip_listing(paths, selected, staged, not_exist_upload)` 的**簽名不變**，語意改為 §2.1
  （`staged` 由「排除條件」變成「本輪已發布的候選」，逐筆在迴圈裡決定）；`cache.push` 的略過分支補上
  「在快照且不在 `left`」那一支。
- 模組各做什麼、不做什麼：
  - `cache.push`：決定「要不要整庫列表」與「這一筆要不要做 mirror push」；**不做**遠端狀態判讀（仍是 `store` 的）。
  - `store._upload_batch`：每一筆的遠端狀態由定向查詢取得；**不做**「猜不到就上傳」的選擇（fail closed 不變）。
  - `store.Drive`：只負責把 rclone 的一種查法包成一個有意義的答案（`list_one`／`folder_id_of`）。

---

## 5. SOLID 與該層級檢查

- **SRP**：`folder_id_of` 只回答一件事（資料夾 ID）；`_update_state` 只回答「這一筆 update 的 copy 前狀態」；
  略過判斷仍在 `cache._can_skip_listing`＋逐筆守門，不擴張成「順便做遠端判讀」。
- **OCP**：以新增函式與可選參數擴充，`upload_batch`／`push_outbox` 的呼叫端（`background.run`、`cache.push`、
  `remember`）不需修改。
- **LSP**：`_Look.files` 與 `drive.list_one(ulid)` 同為 `{檔名: md5}`（#799 §SOLID 的同一條），
  新的 `folder_id_of` 回傳 `str | None`，`None` 的語意與現行「列表沒帶到 ID」一致（該筆 fail closed）。
- **ISP**：`folder_id_of` 獨立存在，不需要 ID 的呼叫端（新 session 的確認）不碰它。
- **DIP**：`cache` 仍只透過 `store` 的函式談 Drive，不新增對 `Drive` 私有方法的依賴。
- 不符合處：`_upload_batch` 已經很長（`store.py:2823-...`），本設計會讓它在 update 前段多幾行分支。
  建議把「copy 前狀態」整段抽成 `_prepare_updates(...)`（C-4 的 PR 內完成），
  否則 SRP 會退步；這是實作時的必要條件，不是選項。

---

## 6. 給實作的可驗收介面契約

每條都以「輸入 → 輸出或錯誤」寫，且都能用假 rclone 的 `calls.log`／`copies.log` 驗（含呼叫次數）。
`整庫列表`＝argv 同時含 `lsjson` 與 `-R`；`定向查詢`＝`lsjson gdrive:sessions/<ULID> …`（含 `--stat`）。

- **C-1（剛 import 與追加更新都不再列整庫；不多傳一次）**
  輸入：`store.stage`＋`store.remember` 一筆新 session（S1）或一筆 `update=True`（S2），接著 `cache.push(paths,[ulid],{})`。
  輸出：`(1, 0)`；`calls.log` 中 `cache.push` 自己**不再**產生整庫列表（S1、S2 都一樣）；
  `copies.log` 對該 ULID 只有**一**次 session.md 的 copy（不能像 §1.2 那樣出現第二次 39.5 MB）；
  雲端 session.md 的內容是剛送上去的那一版（不是 mirror 的舊版）。
  轉紅測試：`test_c1_import_path_no_whole_listing`、`test_c1_append_path_no_whole_listing_and_one_copy`。
- **C-1(h')（這一輪仍待送／有人正在比對 ⇒ 不上傳、同一句話）**
  輸入：`ulid` 在 `push_outbox` 的回傳集合裡，或逐筆判定時 `ulid in store.waiting_ulids(paths)`
  （含另一個行程剛把 `outbox/<ULID>` 改名成 `.done-`）。
  輸出：`push` 回 `(0, 1)`、stderr 有 `還沒上傳成功，仍在 outbox` 與 `agora-upload-failed agora:<ULID>`、
  Drive 的 session.md md5 不變、沒有 mirror push 的 copy。
  轉紅測試：`test_c1h_waiting_in_left_is_not_pushed`、`test_c1h_done_marker_is_not_pushed`。
- **C-1(b2)（沒有有效 id 的 push 不列整庫）**
  輸入：`cache.push(paths, ["bad-id"], {})`。輸出：不產生任何整庫列表（`listing` 沒有任何使用者），
  `(0, 1)` 與現行錯誤訊息不變。`_can_skip_listing` 本身仍回 `False`（#799 C-1(e) 的判斷契約不動）。
  轉紅測試：`test_c1b2_invalid_only_push_does_no_listing`。
- **C-2（確認改為逐筆定向，H1 判準不變）**
  輸入：一輪 copy 之後仍在 `entries` 的每一筆（新 session 與 update 都算）。
  輸出：不再呼叫 `_listing_with_md5`；對每筆呼叫一次 `drive.list_one(ulid)`；
  `session.md` 的 md5 與送出的快照相同才離開 outbox（不符則留在 outbox 並印現行那句話）；
  被別台改壞的檔案（假 rclone 在 copy 後竄改）仍留在 outbox。
  轉紅測試：`test_c2_confirmation_is_directed_and_keeps_md5_gate`（沿用
  `tests/unit/test_push_batch_788.py::test_push_selected_in_outbox_still_confirms_and_keeps_md5_mismatch` 的竄改手法）。
- **C-3（update 的資料夾 ID 走單一資料夾查詢；拿不到就等）**
  輸入：一筆 update（`.update`），假 rclone 的 `--stat` 回／不回 `ID`。
  輸出：回 ID ⇒ 照 #164 做 before／after 比較；不回或呼叫失敗 ⇒ 該筆留在 outbox、印現行
  「拿不到資料夾 ID，沒辦法偵測 copy 期間被刪」那句、**不上傳**；全程不呼叫 `folder_ids()`（一層列表）。
  轉紅測試：`test_c3_folder_id_of_used_for_updates`、`test_c3_no_folder_id_waits_without_flat_listing`。
- **C-4（copy 前的兩次整庫列表改為逐筆定向；`sessions/` 不在的歧義要分辨）**
  輸入：一筆 update，Drive 狀態分別是「資料夾在且有 session.md」「資料夾在但沒有 session.md」
  「資料夾不在、`sessions/` 在」「資料夾不在、`sessions/` 也不在」「look 失敗」。
  輸出（依序）：走原流程／走 `really_gone` 的孤兒結論（當成不在、rescue 成新 id）／rescue 成新 id／
  **不**rescue，照 N12 繼續（`_forget_folder_record`，copy 會建立 `sessions/` 與資料夾）／這一筆等下一輪；
  全程**零**次整庫列表；`lease.json` 的存在判斷與現行一樣（有 `lease.json` 無 `session.md` ⇒ exit 8）。
  轉紅測試：`test_c4_update_states_without_whole_listing`（五種狀態各一）、`test_c4_no_sessions_root_is_not_a_delete`。
- **C-5（`--not-exist-upload` 與 K1 完全不動）**
  輸入：帶 `--not-exist-upload`（即使本機有 mirror session.md），或一個雲端沒有的 id（不帶旗標）。
  輸出：前者仍走整庫列表＋`_fresh_drive`／`_push_back`（與 `tests/unit/test_push_directed_list_789.py::test_c4_*` 同）；
  後者仍走 `_absent`（不復活、不計 failed）。本設計的 PR 不得改動 `cache.py:428-444` 與 `_push_back`。
  轉紅測試：沿用 #789 的 C-4／C-2 既有測試（不得修改其斷言）。
- **C-6（不新增「會覆寫雲端新版」的路徑，等價檢查鏈）**
  輸入：managed session（本機有 seen 標記）且雲端 session.md 比 outbox 的 base 新；
  以及 unmanaged 且雲端較新。輸出：managed ⇒ 不上傳、`exit 8`、`agora-lease-unverified`；
  unmanaged ⇒ 依現行 `lease._look` 的結論（`lease.py:193-194` 只用 `listed` 的 md5，不看它是整庫還是定向）；
  兩者在「整庫」與「定向」兩種來源下的 exit 碼、stderr 逐字相同。
  轉紅測試：`test_c6_cloud_newer_same_answer_directed_and_whole`（把同一情境分別用整庫與定向路徑跑，比對字串）。
- **C-7（對外介面與期限行為不變）**
  輸入：任意上述情境加上 `AGORA_PUSH_DEADLINE_SECONDS` 到期、或等鎖到期。
  輸出：exit 碼（0／2／7／8／11）、stderr marker（`agora-deadline push …`、`agora-remote-offline agora:<ULID> rc=<rc>`、
  `agora-upload-failed agora:<ULID>`、`agora-lease-unverified`）與 `README` 文字都不變；
  等鎖到期仍印持有者資訊（`upload_holder_snapshot`），**不**因為本設計而縮短或延長等待語意。
  轉紅測試：沿用 `test_push_directed_list_789.py::test_c6_external_interface_same_for_both_paths` 與
  `test_c7_*`，不得修改其斷言。
- **C-8（Drive 上 md5 已相同時不重傳 session.md）**
  輸入：mirror 一筆（無 outbox），Drive 的 session.md md5 與本機相同；與「不同」兩種。
  輸出：相同 ⇒ 沒有 copy（`copies.log` 對該 ULID 為空）、`push` 回 `(1, 0)`、結尾仍做一次定向確認；
  不同 ⇒ 仍 copy 一次並確認。段（`seg-*`）的去重行為不變。
  轉紅測試：`test_c8_same_md5_sends_no_bytes`、`test_c8_changed_md5_still_sends`。

---

## 7. ③ 等鎖與背景上傳持鎖：本設計解到哪裡、剩下的給誰

實測的持鎖者是 import 起的背景上傳（`background.run`，`src/agora/background.py:122-164`：拿鎖 → `store.push_outbox`
→ 收掉；`while` 迴圈在 outbox 還有東西時再來一輪）。一筆 update 的一輪在現況是 **3 次整庫列表**（S3），
每次上限 300 秒（`store.py:44,652-667`）；實測「持鎖者存活 346 秒」正好是這個形狀。

- 定向化之後（C-2／C-3／C-4）：一筆 update 從 3 次整庫（最多 900 秒）降到 2 次 look ＋ 2 次目錄 ID ＋ 1 次確認，
  以實測定向查詢 4.1 秒估，**約 16～20 秒**（推論，未實測）。持鎖時間回到 copy 本身（43 MB 約 180 秒，推論見 §9）。
- 因此 `push` 的等待從「可能 900 秒以上」變成「持鎖者剩下的 copy 時間」。實測的 240 秒期限在
  「43 MB copy ≈180 秒 ＋ 自己 2～3 次定向查詢 ≈12 秒」下**會過**（推論）；若 copy 本身超過期限，
  `push` 仍照 C-7 回 exit 11 並印持有者——這正是 #787 驗收第二句允許的「或在期限內明確回錯」。
- **不在本設計**：`push` 只等自己那一份（#787 工單「要做 3」的前半）。那要改鎖的粒度（per-session 鎖）
  或把背景每一輪切成小段並在段與段之間放鎖；前者牽動 `restore_done`／`.done-` 協定／`publish_results`，
  是 b 級設計，後者是 c 級，兩者都應另開單（建議 blocked-by 本設計的 PR-3）。
  本設計只提供一件事：讓持鎖者不再卡在 300 秒級的操作上。

---

## 8. PR 切分（每個都可獨立合、都是 d 級；順序＝價值／風險比）

| PR | 內容 | 契約 | 動到的檔案 | 預期整庫列表次數（S1／S2／S3） | 風險 |
|---|---|---|---|---|---|
| PR-1 | `cache.push` 略過判斷改讀「此刻的 outbox」，略過分支補「本輪已發布」；逐筆守門改用 `waiting_ulids`；無有效 id 不列 | C-1、C-1(h')、C-1(b2) | `cache.py`、`tests/unit/test_push_directed_list_789.py`（改 1 個既有測試） | 1／3／3 | 低（已用假 rclone 實跑驗證序列，§1.2） |
| PR-2 | 確認列改逐筆 `list_one`；新增 `Drive.folder_id_of`（`--stat`）與假 rclone 支援；update 的 `ids_after` 改用 `folder_id_of` | C-2、C-3、C-6 | `store.py`、`tests/fakes/fake_rclone.py`、新測試檔 | 1／2／2 | 中（新的 rclone 查法未在真 Drive 驗過，見 §9） |
| PR-3 | copy 前兩次整庫列表改逐筆 look；`_prepare_updates` 抽出；`sessions/` 不在的歧義規則；`_ids_of` 不再呼叫 `folder_ids()` | C-4、C-5、C-6 | `store.py`、新測試檔 | 0／0／0 | 中高（`upload_batch` 最敏感的一段） |
| PR-4 | 略過分支與 `_push_chunked`／`_push_session_md_only`：Drive md5 相同時不重傳 session.md | C-8 | `store.py`、新測試檔 | 0／0／0（只減 copy，不動列表） | 低 |

- PR-1 可以第一時間合（它單獨就把「剛 import」那條的 2 次整庫降到 1 次、把「追加」從 4 降到 3）。
- PR-2 必須帶 §3.2 的真 Drive 探針（`rclone lsjson gdrive:sessions/<ULID> --stat` 是否帶 `ID`）才合；
  探針失敗就改成 §3.2(b)（一層列表，只在有 update 的回合），PR-3 的設計不變但預期耗時要重估。
- PR-3 是本設計最大的一塊；若 PM 判它超出 d，切成 3a（存在／`lease.json`／`sessions/` 歧義）
  與 3b（`publish.refuse` 的 md5、段去重、`ids_before`）。
- PR-4 與前三個無依賴，可先合（它單獨就能砍掉「確認已在雲端」那次 push 的位元組，§9）。
- 既有測試影響（必須在 PR 內處理，不能只改數字）：
  - `tests/unit/test_push_directed_list_789.py::test_c1_staged_entry_falls_back_to_whole_listing`（:200-222）
    斷言「退回整庫列表 4 次、list_one 0 次」。PR-1 之後它的**結論方向**要改寫：
    這一輪已把 v2 送上去，所以是 3 次整庫（PR-1 後）→ 0 次（PR-3 後）、**仍不得有第二次 copy**、
    雲端仍是 v2。安全理由從「退回整庫才不會用舊版蓋掉新版」改成「本輪已發布 ⇒ 不做 mirror push」。
  - `tests/unit/test_push_directed_list_789.py::test_c1_mixed_fallback_conditions`（:109-158）的 (e)：
    C-1(b2) 之後 `cache.push(a, ["bad-id"], {})` 的整庫次數由 1 變 0（`_can_skip_listing` 仍回 False）。
  - `tests/unit/test_push_batch_788.py::test_push_selected_in_outbox_still_confirms_and_keeps_md5_mismatch`
    的竄改手法沿用，但確認改為定向（C-2），斷言改成 list_one 次數與 outbox 內容。
  - `tests/unit/test_background_list_hang_785.py`（#785 的「列表卡住就終止並放鎖」）不受影響，必須保持綠。

---

## 9. 預期成效（含推論標記）

基準數字取自既有量測，不是本次實測：

- 整庫遞迴列表：>300 秒（w4 實測，`W4-787-MEASURE-MSG.txt:9`，只知 >300）；單一 session 定向列表 4.1 秒（同處）；
  只列第一層 53 秒（同處）。**推論**：`RCLONE_LIST_TIMEOUT=300`（`store.py:44`）就是每次整庫列表的下限成本，
  所以 S2 的 4 次列表在該環境是「4 × 300 秒起」。
- 首次 push（43 MB）：修前 125.1 秒、修後 240.2 秒 rc=11（同檔 :6）。追加 2 行：修前 140.0 秒、修後 240.1 秒 rc=11（:7）。
- **推論**：43 MB 從 125 秒（舊版，0 次整庫列表以外的成本相同）反推有效傳輸約 340 KB/s；
  所以 39.5 MB 的 session.md 一次重傳 ≈116 秒、43 MB ≈126 秒。「218.8 秒」（#787 本文）與
  「125 秒首次 push」的差，最可能是**同一份內容被送了兩次**（import 那一趟 ＋ push 的 mirror 那一趟，§1.1 S4）
  再加列表；這與 w4 觀察到的「同一份 43 MB 其實由 import 起的背景上傳在約 180 秒後發布成功」一致。
  **這是推論，未實測**；PR-4 落地後的量測要直接比較「push 同一個已在雲端的 session」的秒數與 `copies.log`。
- 定向化後的呼叫數（推論，以 4.1 秒／次計）：
  - S1 剛 import：確認 1 ＋ 定向 look 1 ＋ `_push_chunked` 的確認 1 ⇒ 3 次 ≈ 12 秒，**0 次整庫**（PR-1+2+3）。
  - S2 追加 2 行：copy 前 2 次 look ＋ 目錄 ID 2 次 ＋ `publish.refuse` 對 managed 的 1 次 look ＋ 確認 1
    ＋ `cache.push` 0 次（本輪已發布，C-1）⇒ 5～6 次 ≈ 20～25 秒，**0 次整庫**；加 copy ≈116 秒 ⇒ **約 136～141 秒**，
    240 秒期限內。**若不落 PR-3**，S2 仍有 2 次整庫 ⇒ 該環境下必爆期限。
  - S3 背景上傳（1 筆 update）：同上 5～6 次 ＋ copy；持鎖時間由「300 秒 ×3 起」降到「copy ＋ 約 20 秒」（推論）。
  - 一個 update 積壓 N 筆的回合：4N 次定向查詢（2 look ＋ 2 目錄 ID）＋ N 次確認；N=20 時約 100 次 × 4.1 秒 ≈ 400 秒
    （推論）⇒ 超過單次 push 期限但不影響其他命令的結果（每筆獨立、fail closed）；
    這是 §7 建議另開單的背景分段動機。

---

## 10. 風險與未決（誰決定）

1. **`--stat` 在 Drive backend 是否回資料夾 ID（未驗）**：PR-2 的合併前提是真 Drive 探針（本人授權下由 PM 安排）。
   失敗則改 §3.2(b)。→ **PM 安排探針；架構師依結果調整 C-3 的查法**。
2. **每筆 1～2 次定向查詢的成本**：真實 Drive 的定向查詢是否穩定在 4.1 秒級、極端負載下是否退化。
   w4 只有單次樣本（4.1 秒）。→ **PM 定驗收門檻；架構師不改契約**。
3. **`sessions/` 整個不見時的語意（C-4）**：本設計明定「不 rescue、照 N12 繼續」，與現行 `remote is None` 一致；
   但這是第一次有路徑能分辨它與「資料夾被刪」——需要 PM 確認這就是想要的（等同確認現行 N12 行為）。
   → **PM 確認；若 PM 要改成「refuse」，那是行為變更，另開單**。
4. **確認從「一整批一次」變成「逐筆」**：離線／失敗的粒度變細（一筆失敗不擋其他筆）。
   這與 #799 C-7 對 `cache.push` 的做法一致，但 `upload_batch` 是第一次這樣分。→ **PM 確認可接受**。
5. **背景上傳的持鎖時間**（§7）：本設計不解決「push 只等自己那一份」，也不解決 copy 時間。
   → **PM 決定是否開後續單（建議 c 級：背景分段放鎖；b 級：per-session 鎖）**。
6. **④ 追加 2 行重寫整份（不屬本單）**：`session.md` 是讀者的完成標記，整份替換才能發布；
   要省位元組得改成 append-only／分頁格式，牽動 `mirror_one`、索引、pull、`_push_chunked` 的完成判準，
   是格式級變更（b 級，需本人同意）。本設計只做 C-8（相同 md5 不重傳），不改格式。
   → **PM 決定是否另開 b 級；本單的驗收文字建議加註「幾行也要 39.5 MB 是既有格式性質」**。
7. **`decisions.md` 尚未更新**：本設計新增一條已決事項（「push 的遠端狀態一律用定向查詢，整庫列表只留給
   `--not-exist-upload`、sync、pull、delete」）。→ **PM 合併後由架構師在下一次交付一起寫進
   `docs/architecture/decisions.md`**（本單指示不動該檔）。

**沒驗到的**：真 Drive 上的 `--stat` ID、定向查詢在 9,701 個 session 環境的穩定耗時、
C-8 落地後「已在雲端的 push」的實際秒數、PR-3 之後 `upload_batch` 在 update 積壓下的總時長。
