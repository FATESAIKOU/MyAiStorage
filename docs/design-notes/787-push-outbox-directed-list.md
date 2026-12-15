# #787：push 的兩條常用路徑也改走定向列表（outbox／staged 上傳、背景上傳的確認列表）

狀態：設計提案 **v3**，待（非作者）審查。架構師只讀程式碼、只跑假 rclone；未連線、未量測真 Drive，未改任何實作碼。
本檔回答 PMO 的四個問題（①兩條常用路徑能不能走定向列表、②不違反 #799 的條件、③等鎖／背景上傳持鎖、
④「追加 2 行重寫整份」是否在本單範圍）。

**v2 修訂（2026-12-15，回應 w4 的真 Drive 探針）**

w4 的唯讀探針證明 `rclone lsjson gdrive:sessions/<ULID> --stat` 回傳的資料夾項**沒有 `ID`**
（`MyAiStorage-team/W4-787-PROBE-MSG.txt:1`：只有 Path／Name／Size／MimeType／ModTime／IsDir），
所以 v1 §3.2(a) 的 `folder_id_of`（PR-2 的「單一資料夾 ID」查法）前提不成立，PR-2／PR-3 隨之修訂：
資料夾 ID 回到主 spec 已經規定的既有做法（一次一層 `--dirs-only`，`local-first-writes:132`），
**不新增 `folder_id_of`、不呼叫 `--stat`、不改假 rclone**。這也讓 PR-2 少一個檔案、少一個前提。

改到的段落（其餘不動）：開頭結論 ①③（不修就與 §3.2 矛盾）、§2 的 C／D／E 三列、§3.1 的 C／D、
§3.2（整節重寫，含各取法的成本與風險）、§4 的介面（拿掉 `folder_id_of`）、§5 的三句措辭、
§6 的 C-3／C-4、§7 的耗時句、§8 的 PR-2／PR-3 兩列與下方的前提句（另加一張「一層列表次數」表）、
§9（數字與結論）、§10 的風險 1 與新增第 8、9 條。**PR-1、PR-4 的範圍不動。**

**v3 修訂（2026-12-15，回應 PR-2 #820 的審查 `MyAiStorage-team/REVIEW-787-pr2.md` 中-1、中-2）**

兩條中都是**設計缺口**，不是實作寫錯：v2 §6 C-2 只寫「對每筆呼叫一次 `drive.list_one(ulid)`」，沒寫它的**上限**
（實作自然套了 sync 的 `LOOK_TIMEOUT_S`＝10 秒，`store.py:2162`／`:2197`），也沒寫確認**要不要帶 ModTime**
（實作沒帶，於是不帶 update 的回合 `remote.mtimes == {}`，`_clean_segments` 因 `modified is None` 一律保留，
`store.py:3145-3146`、`:2767-2769`）。v3 的兩個決定：

- **中-1 ⇒ 確認的 look 用自己的上限**：`CONFIRM_LOOK_TIMEOUT_S`＝60 秒，環境變數
  `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`；**仍然有上限**，不是「不設上限」（值與理由見 §6 C-2(a)、§10 第 10 條）。
  sync／存在檢查／租約的 look 仍是 10 秒（`look_timeout()`），不動。
- **中-2 ⇒ 確認的 look 把 ModTime 帶回來**：`Drive.list_one` 的簽名與 `{檔名: md5}` 語意不變，改回一個帶 `.mtimes`
  的 `dict` 子類（`_Files`，與既有的 `_Listing(dict)` 同一個手法，`store.py:2102-2108`）；不新增 rclone 呼叫、
  不新增旗標、不改假 rclone。清理的時間來源從「這一輪的整庫列表」改成「這一輪的確認 look」。
  **不採**「接受清理只在 update 回合發生」：那會讓 #787 的主路徑（import ⇒ 新 session）永遠不清孤兒段，
  而且與主 spec `session-sync:263-265` 的孤兒段 scenario 相反（理由見 §6 C-2(b)、§10 第 11 條）。

改到的段落：開頭狀態、§2 的 D 列、§3.1 的 D、§4 的介面（新增一段 v3 介面）、§5（LSP／SRP／ISP 各一條）、
§6 的 C-2（拆成 C-2、C-2(a)～C-2(d)）、§7（一句）、§8 的 PR-2 列與 v3 追加清單、§9（加一句最壞情況）、
§10（新增第 10～12 條）、結尾「沒驗到的」。
**PR-1、PR-3、PR-4 的範圍與契約不動**（PR-3 的一條限制寫在 §10 第 10 條）。

**結論（先講判斷）**

- ① 可以。兩條常用路徑的整庫列表**全部**都有定向的等價查法；`cache.push` 那一處只要改「略過判斷讀哪個時間點的 outbox」，
  `upload_batch` 的三處則要換成逐筆定向查詢。**寫入本身不需要資料夾 ID**（`copy` 的目的地是路徑
  `gdrive:sessions` 加 `--files-from`，`store.py:2488-2497`）；唯一需要 ID 的是確認階段那條
  「送出前後同一個資料夾」的判斷，它用既有的 `drive.folder_ids()`（一層 `--dirs-only`，實測 53 秒），
  見 §3.2。
- ② 不新增覆寫路徑。所有新查法都走**同一條檢查鏈**（`publish.refuse_mirror` → `lease.gate` → `lease._look`），
  且一律 fail closed（看不到＝等下一輪）。
- ③ 定向化會把「持鎖者卡在 300 秒整庫列表」這個實測主因移除；剩下的等待是**持鎖者自己的 copy 時間**
  （43 MB 約 180 秒，推論）**加上 update 回合那兩次一層列表**（實測 53 秒／次，共約 106 秒）。
  per-session 鎖或把背景每輪切小仍是另一個單；update 能不能在 240 秒內成功，答案在 §9（**推論：不行**）。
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
| C | `store.py:2932-2943`（update 第二列） | ①貼著 copy 的防復活窗口 ②給 `publish.refuse` 的雲端 session.md md5（#695 C-6 租約／base）③`on_drive` 給段去重（`store.py:3042-3049`）④`ids_before`（#164 purge 偵測） | 同一筆的 `_directed_look(ulid)`（md5／檔名）＋ 該回合一次共用的 `drive.folder_ids()`（資料夾 ID，C-3） | 是 | 資料夾 ID 只能從父層列舉拿，實測 53 秒（C-3）；拿不到就等 |
| D | `store.py:3106-3109`（確認列） | ①每筆 session.md 的 md5 是否就是剛送的那份（H1，決定它能不能離開 outbox）②每筆檔案的 `ModTime`（清理孤兒段的寬限期，C-2(b)）③update 的 `ids_after`（#164） | `store._confirmation_look(ulid)`（v3：md5＋ModTime，自己的上限 C-2(a)）＋ 該回合一次 `drive.folder_ids()`（ID，C-3） | 是 | 每筆 1 次定向查詢（上限 60 秒，C-2(a)）；update 另加一次一層列表（53 秒級）；outbox 大時呼叫數線性成長（§9） |
| E | `store.py:2090-2106` 的 `_ids_of` → `drive.folder_ids()`（`store.py:921-926`，一層 `--dirs-only`） | 補齊整庫列表沒帶到的資料夾 ID | 不再需要：沒有整庫列表可補，直接就是那一次 `folder_ids()`（與 C／D 同一回合共用） | 是 | 一層列表實測 53 秒（`--fast-list` 版約 2 分鐘），不能留在「每個 update 回合兩次以上」之外的地方 |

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
- D：每筆 `store._confirmation_look(ulid)`（v3：與 `_directed_look` 同一套判讀，只換上限）取 md5（H1 的判準不變：
  只有 md5 相符才離開 outbox）**與 ModTime**（清理的寬限期要用，C-2(b)）；上限是
  `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`（預設 60 秒），不是 sync 的 `AGORA_LOOK_TIMEOUT_SECONDS`（10 秒，C-2(a)）。
  update 的 `ids_after` 用該回合一次的 `drive.folder_ids()` 做 #164 的 ID 比較（C-3，v2 改）。
- E：`_ids_of` 在 update 路徑不再「先看 listing 再看缺多少」——PR-3 之後沒有 listing，
  直接就是那一次 `drive.folder_ids()`（與 C／D 共用同一回合的那一次）。

### 3.2 「單一資料夾的 ID」怎麼拿（v2：不新增 `folder_id_of`，回到主 spec 既有的那一次一層列表）

`#164` 的 purge 偵測需要同一個資料夾 **before／after copy 的 Drive 資料夾 ID**（`store.py:3143-3160`、
`_recreated_by_us`，`store.py:2370-2403`），定向 `list_one` 只列子項、看不到資料夾自己的 ID。

**先講一件 v1 沒講清楚的事：寫入不需要 ID。** `_copy_batch` 的目的地是路徑 `gdrive:sessions` 加
`--files-from`（`store.py:2488-2497`），送出的名字是 `<ULID>/session.md`、`<ULID>/seg-…`；假 rclone 的
`calls.log` 裡 update 回合的 copy argv 是
`copy gdrive:sessions --no-traverse --ignore-times --files-from …`，**整串沒有任何資料夾 ID**
（本輪探針，`/tmp/opencode/probe787b.py`，輸出見 §3.2.1）。所以「update 要 copy 到既有資料夾」用路徑就夠；
真正需要 ID 的只有兩處：送出前記下「這一輪瞄準的資料夾 ID」（`_note_folder_record`，`store.py:3051-3052`）
與確認時「送出前後是同一個資料夾」的比較（主 spec `local-first-writes:55`）。

在**這個 rclone 版本**上，ID 的唯一來源是**父層（`sessions/`）的子項列舉**：本機 rclone 1.60.1-DEV 的
`--drive-*` 旗標清單裡沒有「用名字查單一子資料夾」的選項（只有 `--drive-root-folder-id` 這類），
`lsjson`／`lsf` 的 `--include` 是客戶端過濾（先列舉再篩），省不掉列舉。可用的取法與成本：

| 取法 | rclone 呼叫 | 實測／推論耗時 | 風險 | 判斷 |
|---|---|---|---|---|
| (a) `lsjson gdrive:sessions/<ULID> --stat` | 1 | 44～60 秒（第一次 60 秒逾時） | **回傳的資料夾項沒有 `ID`**（w4 實測）⇒ 拿不到東西 | **v1 的前提已否證，不採** |
| **(b) 既有的 `drive.folder_ids()`：`lsjson gdrive:sessions --dirs-only`** | 1，一次拿全部 ID | **53 秒**（w4：只列第一層 53 秒，單一取樣）；加 `--fast-list --max-depth 1` 反而約 **2 分鐘**（w4 另一支探針） | 隨 session 數線性成長；整個 Drive 很慢時會吃滿 `RCLONE_LIST_TIMEOUT=300`（`store.py:44`），該筆就等下一輪 | **建議**（主 spec 已經這樣規定，見下） |
| (c) 用定向列表裡的**檔案 ID** 當「同一個資料夾」的證據 | 0（look 已經要打） | 4.1 秒 | 未驗：假 rclone 的檔案 ID 是它自己編的 `p.name`（`tests/fakes/fake_rclone.py:471`），真 Drive 的檔案項帶不帶 `ID` 沒探過；而且別台正常清舊段（`_delete_batch`，`store.py:2500-2507`）時「送出前那個檔不見了」與 purge 在列舉上長得一樣，誤判會清掉別台正在寫的資料夾 | 不建議 |
| (d) 本機快取父資料夾 ID（`sync`／`pull` 的整庫列表順手記下） | 0 | 0 | 快取一過期，「ID 不同」就不再是 purge 的證據，`_recreated_by_us` 的整個論證失效；而這台 Drive 的整庫列表本身就 >300 秒，快取根本不會被更新 | 不建議 |
| (e) `--dump bodies` 解析 Drive 回應裡的 `id` | 1 | 同 (a) | 實作細節、版本相依；body 可能很大，也有把私人內容寫進 log 的風險 | 不建議 |
| (f) 用 `--stat` 的資料夾 `ModTime` 當「同一個資料夾」的證據（重建 ⇒ 建立時間較新） | 2 | 44～60 秒 ×2 | 比 (b) 更慢更不穩（有一支探針 60 秒逾時）；「重建的資料夾 ModTime 一定較新」未驗 | 不建議 |
| (g) `lsf gdrive:sessions --dirs-only --format i --max-depth 1` | 1 | 與 (b) 同一個父層列舉 | 沒有好處，只是輸出格式不同 | 不採 |

主 spec 早就規定了 (b)：`local-first-writes:132`——「送出前取 ID 與確認用的 listing 若都沒有目錄 ID，
MUST 各補一次 `lsjson gdrive:sessions --dirs-only`；送出前補不到 MUST NOT 送那一筆更新；確認時補不到
MUST NOT 當成成功（留在 outbox）」；`:135` 也把「更新路徑的 rclone 次數上限」寫成 7→9
（只有一邊缺是 8）。所以 v2 的修法不是新機制，**而是回到主 spec 既有的那一條**：
拿掉 `folder_id_of`，update 回合用既有的 `drive.folder_ids()`，一回合兩次（送出前一次、確認一次），
拿不到就等（fail closed）。

**不要**給 `folder_ids()` 加 `--fast-list`：w4 的兩支探針在 9,701 個 session 的 Drive 上分別量到
「一層 53 秒」與「`--fast-list --max-depth 1` 約 2 分鐘」——Drive 的 `--fast-list` 是整棵子樹的遞迴列舉
再過濾，這台 Drive 上反而貴兩倍以上（兩支探針不同時刻，這是推論，但方向明確）。

代價（詳見 §9）：update 回合多兩次一層列表 ≈106 秒。這是 #787 對 update 的一半答案，也是 §9 結論
（update 在這台 Drive 上仍過不了 240 秒）的主要成分之一。

#### 3.2.1 本輪的假 rclone 查證（`/tmp/opencode/probe787b.py`，輸出 `/tmp/opencode/probe787b.out`）

隔離：`HOME`／`TMPDIR`／`AGORA_CONFIG`／`AGORA_CACHE_DIR`／`AGORA_STATE_DIR`／`AGORA_CODEX_HOME` 全在
自己建的暫存目錄，執行前斷言 `Paths.from_env()` 三者與 `HOME`、`TMPDIR` 都在其下；`FAKE_REMOTE` 指到
同一個暫存目錄（不連真 Drive）。三件事：

```
--- drive.folder_ids() (1 calls)
    lsjson gdrive:sessions   | --dirs-only
    -> {'01M9X27R…': '01M9X27R…#2'}
--- update round (current code) (5 calls)
    lsjson gdrive:sessions  | -R           ← 送出前存在檢查（帶目錄 ID）
    lsjson gdrive:sessions  | -R           ← copy 前再看一次（帶目錄 ID）
    copy gdrive:sessions FILES-FROM        ← 段
    copy gdrive:sessions FILES-FROM        ← session.md
    lsjson gdrive:sessions  | -R           ← 確認（帶目錄 ID）
    copy argv（沒有 ID）：
      ['--ask-password=false', '--drive-root-folder-id', 'agora', 'copy', 'gdrive:sessions',
       '--no-traverse', '--ignore-times', '--files-from']
--- update round, no folder IDs (fail closed) (3 calls)
    lsjson gdrive:sessions  | -R
    lsjson gdrive:sessions  | -R
    lsjson gdrive:sessions   | --dirs-only
    left: ['01M9X27R…'] | outbox still has it: True
```

（那幾行是探針 `show()` 的精簡輸出，不是原樣 argv：`FILES-FROM`＝argv 裡有 `--files-from`，`|` 後面是旗標；
原樣的 copy argv 是下面第 2 點那串。）

1. `folder_ids()` 恰 **1** 次 rclone 呼叫、一層、回 `{ULID: ID}`。
2. update 回合的 **copy 不帶 ID**——寫入走的是路徑。
3. 把目錄 ID 整個拿掉（`FAKE_RCLONE_NO_DIR_ID=all`）時，`_ids_of` 會退回一次 `--dirs-only`，
   還是拿不到就印「拿不到資料夾 ID，沒辦法偵測 copy 期間被刪，這筆更新留在 outbox 等下一次」並留在
   outbox —— **C-3 的 fail-closed 用既有的假 rclone 就驗得到，假的不需要改**（v1 說要改假 rclone 支援
   `--stat`，那個「支援」等於自己編一個真 rclone 的行為，驗不到真的；而且假 rclone 的 `lsjson` 把
   `params[0]` 當路徑（`tests/fakes/fake_rclone.py:429-431`），`lsjson --stat <path>` 的旗標在路徑前面
   會直接壞掉）。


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
- 新增模組級介面（皆向後相容）；**v2 拿掉 v1 的 `folder_id_of`**，資料夾 ID 回到既有的
  `drive.folder_ids()`（`store.py:921-926`）：

```python
# store.py
def _update_state(drive: Drive, ulid: str) -> "_Look | None":
    """update 的 copy 前狀態：定向 look 的結果，或 None（sessions/ 不在，N12）。"""

# store.py（v3：確認 look 的上限與 ModTime 的來源，回應 PR-2 #820 審查中-1、中-2）
CONFIRM_LOOK_TIMEOUT_S = 60      # 一筆確認 look 的上限（秒）；sync 的 LOOK_TIMEOUT_S＝10 不動

def confirm_look_timeout() -> int:
    """`AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`: 一筆確認 look 的上限（預設 60）。"""

def _look_at(drive: Drive, ulid: str, timeout: float | None) -> "_Look":
    """一次定向 look 的唯一判讀處（不在／還在／不確定，`store.py:2187-2206`）；
    `timeout` 由呼叫端決定，是「這一種 look 失敗一次要付多少代價」的函式。"""

def _directed_look(drive: Drive, ulid: str) -> "_Look":
    """投機性 look（#600 的缺失確認、#152／#155 的存在檢查、租約、`cache.push`）：
    上限 `look_timeout()`（`AGORA_LOOK_TIMEOUT_SECONDS`，10 秒）。行為與今天完全相同。"""

def _confirmation_look(drive: Drive, ulid: str) -> "_Look":
    """確認的 look（#787 C-2）：上限 `confirm_look_timeout()`（60 秒）。判讀與 `_directed_look` 同一份。"""

class _Look:                     # 既有 dataclass，v3 多一個欄位
    there: bool | None
    files: dict[str, str]
    error: StoreError | None
    mtimes: dict[str, str]       # {檔名: ModTime}；rclone 沒給時間的檔名不在裡面（v3）

class _Files(dict):              # `Drive.list_one` 的回傳型別：仍是 {檔名: md5}，多帶 .mtimes
    mtimes: dict[str, str]       # {檔名: ModTime}（v3）
```

- `_directed_look` 的簽名與預設行為**不動**：現有 9 個呼叫點（`cache.py:404`、`:523`、`:555`、
  `lease.py:196`、`:281`、`store.py:2264`、`:2316`、`:2406`、`:4264`）一個都不用改，測試裡
  `monkeypatch.setattr(store, "_directed_look", ...)`（`tests/unit/test_folder_id_edges.py:128`、
  `tests/unit/test_writeback_deadline_744.py:354`）也照舊有效。
- `_confirmation_look` 只被確認階段（`store.py:3136`）使用；它是 `_look_at` 的**薄包裝**，判讀只有一份
  （`store.py:2188` 的「the one place that tells『不存在』from a failed look」那句話仍然成立）。
- `_clean_segments` 讀時間的方式不變（`getattr(remote, "mtimes", {})`，`store.py:2753`），變的只有
  `remote.mtimes` 的來源（確認的 look 帶回來的，C-2(b)）；`_Listing` 與它的 `.mtimes` 保留（sync 路徑仍用）。

- 資料夾 ID 的呼叫點（模組私有，不算新介面）：
  - PR-2：確認階段對「這一輪還有 entry 的 update」呼叫一次 `drive.folder_ids()`，結果就是 `ids_after`；
    某一筆不在結果裡就不當成功（留在 outbox，現行那句話）。
  - PR-3：送出前那一格（`_ids_of(drive, again, staying, say)`，`store.py:2987`、`:3144`）改成同樣一次
    `drive.folder_ids()`，並**刪掉 `_ids_of`**（它存在的理由就是「listing 沒帶目錄項時才補查」，
    PR-3 之後 update 路徑上已經沒有 listing 可補）。
- 既有簽名不改：`store._listing_with_md5`、`drive.list_one`、`drive.folder_ids`、`_push_chunked`、
  `_push_session_md_only`、`publish.refuse`、`lease.gate` 全部照原樣；`upload_batch`／`push_outbox`
  的對外簽名不變。**v3**：`drive.list_one` 的**簽名與 `{檔名: md5}` 語意都不變**（`store.py:928`），只是回傳
  型別從 `dict` 換成它的子類 `_Files`，多一個 `.mtimes`；讀的一方一律用 `getattr(files, "mtimes", {})`，
  所以測試替身回普通 `dict`（例如 `monkeypatch.setattr(store.Drive, "list_one", lambda self, _u, **kw: {})`，
  `tests/unit/test_upload_batch.py:1523`）照舊成立、而且「沒有時間就保留」是安全的方向（C-2(b)）。
- `cache._can_skip_listing(paths, selected, staged, not_exist_upload)` 的**簽名不變**，語意改為 §2.1
  （`staged` 由「排除條件」變成「本輪已發布的候選」，逐筆在迴圈裡決定）；`cache.push` 的略過分支補上
  「在快照且不在 `left`」那一支。
- 模組各做什麼、不做什麼：
  - `cache.push`：決定「要不要整庫列表」與「這一筆要不要做 mirror push」；**不做**遠端狀態判讀（仍是 `store` 的）。
  - `store._upload_batch`：每一筆的遠端狀態由定向查詢取得；**不做**「猜不到就上傳」的選擇（fail closed 不變）。
  - `store.Drive`：只負責把 rclone 的一種查法包成一個有意義的答案（`list_one`／`folder_ids`）。

---

## 5. SOLID 與該層級檢查

- **SRP**：`_update_state` 只回答「這一筆 update 的 copy 前狀態」；資料夾 ID 由既有的 `drive.folder_ids()`
  回答（一次問全部，不是每筆一個函式）；略過判斷仍在 `cache._can_skip_listing`＋逐筆守門，
  不擴張成「順便做遠端判讀」。**v3**：`_look_at` 只回答「這一次 look 看到什麼」，**上限由呼叫端決定**
  （`_directed_look`／`_confirmation_look` 各自一行），失敗的代價屬於呼叫端，不屬於 look 本身。
- **OCP**：以新增函式與可選參數擴充，`upload_batch`／`push_outbox` 的呼叫端（`background.run`、`cache.push`、
  `remember`）不需修改。
- **LSP**：`_Look.files` 與 `drive.list_one(ulid)` 同為 `{檔名: md5}`（#799 §SOLID 的同一條）；
  **v3**：`list_one` 回 `_Files`（`dict` 子類）——`isinstance(x, dict)`、相等比較、`get`／`in` 全部照舊，
  讀時間的地方用 `getattr(..., "mtimes", {})`，所以任何「只保證 `dict`」的替身都仍然滿足這個介面
  （少了時間＝少刪，方向安全）；
  `drive.folder_ids()` 回的 `{ULID: ID}` 沿用現行語意：某一筆不在結果裡就是「拿不到 ID」，該筆 fail closed。
- **ISP**：`folder_ids()` 是既有函式，只有 update 回合呼叫；不需要 ID 的路徑（新 session 的確認、`--not-exist-upload`）
  不碰它。**v3**：只有確認階段呼叫 `confirm_look_timeout()`；sync 路徑讀不到這個變數、也不受它影響。
- **DIP**：`cache` 仍只透過 `store` 的函式談 Drive，不新增對 `Drive` 私有方法的依賴。
- 不符合處：`_upload_batch` 已經很長（`store.py:2823-...`），本設計會讓它在 update 前段多幾行分支。
  建議把「copy 前狀態」整段抽成 `_prepare_updates(...)`（C-4 的 PR 內完成），
  否則 SRP 會退步；這是實作時的必要條件，不是選項。

---

## 6. 給實作的可驗收介面契約

每條都以「輸入 → 輸出或錯誤」寫，且都能用假 rclone 的 `calls.log`／`copies.log` 驗（含呼叫次數）。
`整庫列表`＝argv 同時含 `lsjson` 與 `-R`；`定向查詢`＝`lsjson gdrive:sessions/<ULID> …`；
`一層列表`＝`lsjson gdrive:sessions --dirs-only`（沒有 `-R`；v2 起資料夾 ID 只從這裡拿）。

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
  輸出：不再呼叫 `_listing_with_md5`；對每筆呼叫一次 `_confirmation_look(ulid)`（＝一次定向 look）；
  `session.md` 的 md5 與送出的快照相同才離開 outbox（不符則留在 outbox 並印現行那句話）；
  被別台改壞的檔案（假 rclone 在 copy 後竄改）仍留在 outbox。
  轉紅測試：`test_c2_confirmation_is_directed_and_keeps_md5_gate`（沿用
  `tests/unit/test_push_batch_788.py::test_push_selected_in_outbox_still_confirms_and_keeps_md5_mismatch` 的竄改手法）。
- **C-2(a)（確認 look 的上限是它自己的 60 秒，不是 sync 的 10 秒。v3 新增）**
  輸入：一筆新 session 的確認 look 花掉 3 秒才成功，且 `AGORA_LOOK_TIMEOUT_SECONDS=1`（sync 的上限故意調到很小）；
  另一組是 `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS=1` 配 3 秒的 look。
  輸出：前者**照樣確認成功**（離開 outbox、Drive 的 session.md 就是送上去的那一版、該回合
  `lsjson gdrive:sessions/<ULID>` 恰 **1** 次、沒有第二次 copy）；後者留在 outbox（`upload_batch` 回傳含它，
  對外的 failed 計數與 exit 碼走既有出口、不變）、印現行「…沒能確認，留在 outbox 下一輪再試…」那句（fail closed 不變）。
  `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS` 是壞值（`abc`／0／負數）時是**設定錯誤**：`StoreError` 往上拋
  （訊息指出變數名），**不是**「查不到」——與 `look_timeout()` 同一條規矩（D-41／J-2），而且它只在
  真的要做確認 look 時才讀（與 `AGORA_LOOK_TIMEOUT_SECONDS` 的「實際發出查詢時報錯」一致）。
  測試斷言 `pytest.raises(store.StoreError)`、訊息含變數名，而且 outbox 仍有那一筆（`upload_batch` 的 `finally`
  照樣寫完 `publish-results.jsonl`）。
  轉紅測試：`test_c2_slow_but_successful_look_still_confirms`、
  `test_c2_look_over_its_own_cap_waits`、`test_c2_bad_confirm_look_timeout_is_a_setting_error`。
  （3 秒的 look 用假 rclone 的 `FAKE_RCLONE_DELAY_MATCH=sessions/<ULID>` ＋ `FAKE_RCLONE_DELAY_SECONDS=3`，
  `tests/fakes/fake_rclone.py:98-101`；`FAKE_RCLONE_DELAY_COUNT=1` 只延遲那一次，不動 copy。）
- **C-2(b)（清理的時間來源是確認 look 帶回來的 ModTime；新 session 的回合也要清。v3 新增）**
  輸入：不帶 `.update` 的一輪（新 session）在同一個 ULID 的 Drive 資料夾裡留著一個 7200 秒前的孤兒 `seg-0099-…`
  （`os.utime` 設舊，`tests/fakes/fake_rclone.py:33-35`），再跑一輪 `upload_batch`；以及同一個安排但孤兒只放了 1 秒。
  輸出：前者**在這一輪就被清掉**（`delete` 的 argv 含那個檔名，恰一次批次刪除），與 update 回合今天的行為相同；
  後者**不被刪**（在 `AGORA_RAW_ORPHAN_GRACE` 內）。`remote.mtimes` 來自這一輪的確認 look，
  **不再**來自 `again`（`store.py:3145-3146` 的註解要改成事實）；沒有時間的檔名一律保留（不猜）。
  新 session 的回合**沒有**前一版 manifest 的保護（`again` 是 `None`），與 `main` 相同——新 session 本來就沒有前一版。
  轉紅測試：`test_c2_new_session_round_cleans_an_old_orphan`、
  `test_c2_new_session_round_keeps_a_fresh_orphan`；既有的三條 update 回合清理測試
  （`test_cleanup_keeps_the_manifest_the_previous_one_and_anything_inside_the_grace_period`、
  `test_cleanup_does_not_trust_a_record_that_no_longer_matches_drive`、
  `test_upload_batch.py::test_obsolete_segments_are_cleaned_even_when_the_entry_still_holds_the_old_raw`）
  **不得修改**、必須保持綠。
- **C-2(c)（一筆的 look 失敗不擋其他筆。v3 補測試）**
  輸入：同一輪兩筆新 session，其中一筆的 `list_one` 拋 `StoreError`（替身只對那一個 ULID 失敗，另一筆走真的）。
  輸出：失敗那筆留在 outbox 並印「沒能確認」那句；**另一筆照常確認、離開 outbox**（不是整批 return、也不是中止迴圈）。
  轉紅測試：`test_c2_one_failed_look_does_not_stop_the_other_entry`（把失敗後 `break`、或整批
  `return sorted(set(left) | set(entries))` 都會紅）。
- **C-2(d)（資料夾不在與 md5 不符說不同的話。v3 新增，只改訊息）**
  輸入：確認 look 回「資料夾不在」（假 rclone 的 `FAKE_RCLONE_NOT_FOUND_RC=3`，`tests/fakes/fake_rclone.py:435-437`）。
  輸出：留在 outbox（fail closed，與今天相同），但訊息說明**資料夾不在 Drive 上**（可能是被刪、或整個
  `sessions/` 不在），不再借用「Drive 的 md5 與本機不符」那句（PR-2 引進的誤導；本條只改字，不改行為與 exit 碼）。
  轉紅測試：`test_c2_folder_absent_says_so`。
- **C-3（update 的資料夾 ID 用既有的 `drive.folder_ids()`；拿不到就等；不新增 `folder_id_of`）**
  輸入：一回合含 update（送出前一次、確認一次），假 rclone 分別回目錄 ID／完全不回
  （`FAKE_RCLONE_NO_DIR_ID=all`）。
  輸出：回 ID ⇒ 照 #164 做 before／after 比較（`I1 ≠ I2` 才進 `_recreated_by_us`）；
  有 update 的回合恰 **2** 次一層列表（PR-2 只有確認那一次、PR-3 補送出前那一次）、**0** 次 `--stat`、
  0 次整庫列表；沒有 update 的回合 0 次一層列表。
  送出前拿不到某筆 ID ⇒ 該筆留在 outbox、印現行「拿不到資料夾 ID，沒辦法偵測 copy 期間被刪，這筆更新留在
  outbox 等下一次」、**不上傳**；確認時拿不到 ⇒ 不當成功（留在 outbox，現行「確認時拿不到資料夾 ID…」那句）。
  `store.py` 不新增 `folder_id_of`；`tests/fakes/fake_rclone.py` 不改。
  轉紅測試：`test_c3_updates_use_two_flat_listings`、`test_c3_no_dir_ids_waits_without_whole_listing`
  （後者用既有的 `FAKE_RCLONE_NO_DIR_ID=all`；§3.2.1 的探針已跑過這條路：拿不到 ID ⇒ 留在 outbox）。
- **C-4（copy 前的兩次整庫列表改為逐筆定向；`sessions/` 不在的歧義要分辨）**
  輸入：一筆 update，Drive 狀態分別是「資料夾在且有 session.md」「資料夾在但沒有 session.md」
  「資料夾不在、`sessions/` 在」「資料夾不在、`sessions/` 也不在」「look 失敗」。
  輸出（依序）：走原流程／走 `really_gone` 的孤兒結論（當成不在、rescue 成新 id）／rescue 成新 id／
  **不**rescue，照 N12 繼續（`_forget_folder_record`，copy 會建立 `sessions/` 與資料夾）／這一筆等下一輪；
  全程**零**次整庫列表、恰 **1** 次一層列表（`ids_before`，與 C-3 的確認那一次合計 2 次）；
  `lease.json` 的存在判斷與現行一樣（有 `lease.json` 無 `session.md` ⇒ exit 8）。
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

- 定向化之後（C-2／C-3／C-4）：一筆 update 從 3 次整庫（最多 900 秒）降到 3～4 次定向 look（約 12～16 秒；
  每次的上限是 60 秒，最壞 3～4 × 60 秒，§9）**＋ 2 次一層列表**（送出前一次、確認一次；實測 53 秒／次 ⇒ 約 106 秒），
  合計**約 118～122 秒**（推論，未實測）。
  持鎖時間因此是「那 118～122 秒 ＋ copy 本身」（43 MB 約 180 秒，推論見 §9）。
- 因此 `push` 的等待從「可能 900 秒以上」變成「約 118～122 秒 ＋ 持鎖者的 copy」。實測的 240 秒期限在
  「43 MB copy ≈180 秒 ＋ 118～122 秒」下**不會過**（推論），以 116 秒的 copy 算才剛好落在 234～238 秒的邊緣；
  這是 v1「會過」那句話被 w4 的探針推翻的部分（v1 假設目錄 ID 只要 4.1 秒級的 `--stat`，實際上是一層列表
  53 秒 ×2，而且 `--stat` 根本不回 ID）。細節與「誰該補」見 §9。
- 期限到了 `push` 仍照 C-7 回 exit 11 並印持有者——那是 #787 驗收第二句允許的「或在期限內明確回錯」，
  但 update 的「在期限內成功」這半邊本設計做不到（原因不是列表，是 39.5 MB 的整份重寫，§9、§10 第 8 條）。
- **不在本設計**：`push` 只等自己那一份（#787 工單「要做 3」的前半）。那要改鎖的粒度（per-session 鎖）
  或把背景每一輪切成小段並在段與段之間放鎖；前者牽動 `restore_done`／`.done-` 協定／`publish_results`，
  是 b 級設計，後者是 c 級，兩者都應另開單（建議 blocked-by 本設計的 PR-3）。
  本設計只提供一件事：讓持鎖者不再卡在 300 秒級的操作上。

---

## 8. PR 切分（每個都可獨立合、都是 d 級；順序＝價值／風險比）

| PR | 內容 | 契約 | 動到的檔案 | 預期整庫列表次數（S1／S2／S3） | 風險 |
|---|---|---|---|---|---|
| PR-1 | `cache.push` 略過判斷改讀「此刻的 outbox」，略過分支補「本輪已發布」；逐筆守門改用 `waiting_ulids`；無有效 id 不列 | C-1、C-1(h')、C-1(b2) | `cache.py`、`tests/unit/test_push_directed_list_789.py`（改 1 個既有測試） | 1／3／3 | 低（已用假 rclone 實跑驗證序列，§1.2） |
| PR-2 | 確認列改逐筆 `_confirmation_look`（md5＋ModTime，上限 60 秒，C-2(a)～(d)）；update 的 `ids_after` 改用既有的 `drive.folder_ids()`（該回合一次一層列表） | C-2、C-2(a)、C-2(b)、C-2(c)、C-2(d)、C-3、C-6 | `store.py`、新測試檔、`README.md`（新變數一行；**不動假 rclone**） | 1／2／2（整庫）＋ 0／1／1（一層） | 中（一層列表實測 53 秒／次，吃預算；確認 look 上限 60 秒見 §10 第 10 條；見 §9） |
| PR-3 | copy 前兩次整庫列表改逐筆 look；`_prepare_updates` 抽出；`sessions/` 不在的歧義規則；`ids_before` 改用 `drive.folder_ids()` 並刪掉 `_ids_of` | C-3、C-4、C-5、C-6 | `store.py`、新測試檔 | 0／0／0（整庫）＋ 0／2／2（一層） | 中高（`upload_batch` 最敏感的一段） |
| PR-4 | 略過分支與 `_push_chunked`／`_push_session_md_only`：Drive md5 相同時不重傳 session.md | C-8 | `store.py`、新測試檔 | 0／0／0（只減 copy，不動列表） | 低 |

一層列表（`lsjson gdrive:sessions --dirs-only`）次數，只列有 update 的回合；沒有 update 的回合一律 0：

| 回合 | 現況 | PR-1 | ＋PR-2 | ＋PR-3 |
|---|---|---|---|---|
| S1 剛 import（無 update） | 0 | 0 | 0 | 0 |
| S2 追加（1 筆 update） | 0 | 0 | 1（確認） | 2（送出前＋確認） |
| S3 背景（1 筆 update） | 0 | 0 | 1（確認） | 2（送出前＋確認） |

- PR-1 可以第一時間合（它單獨就把「剛 import」那條的 2 次整庫降到 1 次、把「追加」從 4 降到 3）。
- **PR-2 的前提已經不需要探針**（v2）：真 Drive 探針由 w4 做完（唯讀），結論是 `--stat` 不回資料夾 ID
  （`MyAiStorage-team/W4-787-PROBE-MSG.txt:1`），所以 PR-2 改成用既有的 `drive.folder_ids()`，
  **不必等任何探針**、也不必改假 rclone。剩下的未驗只有「一層列表在 9,701 個 session 上是否穩定 53 秒級」
  （單一取樣），那是驗收門檻（PM 定），不是合併前提。
- PR-3 是本設計最大的一塊；若 PM 判它超出 d，切成 3a（存在／`lease.json`／`sessions/` 歧義）
  與 3b（`publish.refuse` 的 md5、段去重、`ids_before`）。
- PR-4 與前三個無依賴，可先合（它單獨就能砍掉「確認已在雲端」那次 push 的位元組，§9）。
- **PR-2 的 v3 追加（同一個 PR，回應審查中-1、中-2 與低項）**：
  - `store.py`：`CONFIRM_LOOK_TIMEOUT_S`＋`confirm_look_timeout()`、`_look_at`／`_directed_look`／`_confirmation_look`
    三層、`_Files(dict)`＋`Drive.list_one` 多帶 `.mtimes`、`_Look.mtimes`、`remote.mtimes` 改讀確認的 look、
    確認階段的呼叫點改 `_confirmation_look`（C-2(a)(b)）。
  - `README.md`：設定段加一行 `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`（預設 60；新變數是公開介面，J-4 的先例）。
    這是設定說明，不是 C-7 說的 stderr marker／exit 碼，C-7 不變。
  - 測試：C-2(a) 三條、C-2(b) 兩條、C-2(c) 一條、C-2(d) 一條（名字見 §6）；
    另外把審查指出的三個測試缺口一起補掉（都是同一個 PR 的檔案）：
    `tests/unit/test_push_batch_788.py:77` 的 `<= 1` 改成 `== 1`（0 次也放行，釘不住 PR-2 的結論）；
    `tests/unit/test_push_confirm_directed_817.py:93` 的 `before = len(_calls(env))` 要移到那一輪**之前**，
    並加 `assert _flat(_calls(env)) == []`（現在那一輪的呼叫沒被計入，「0 次一層列表」只有註解）；
    `tests/unit/test_segment_write.py:885-915` 與 `tests/unit/test_deadline_review1_744.py:154` 的 docstring
    改成「這一輪停在資料夾 ID 的查詢」（假 rclone 的 `FAKE_RCLONE_OMIT` 連 `--dirs-only` 也濾，
    `tests/fakes/fake_rclone.py:443`、`:463`，與它自己的文件 `:19-23` 不一致——**fake 的行為不在本 PR 改**，
    見 §10 第 12 條）。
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
- **v2 新增**：一層 `--dirs-only`（就是 `folder_ids()`）53 秒（同上，單一取樣）；
  同一支一層列表加 `--fast-list --max-depth 1` 反而約 **2 分鐘**（`W4-787-PROBE-MSG.txt:1`）；
  `--stat` 44～60 秒**且資料夾項沒有 `ID`**（同檔）。
- 首次 push（43 MB）：修前 125.1 秒、修後 240.2 秒 rc=11（`W4-787-MEASURE-MSG.txt:6`）。追加 2 行：修前 140.0 秒、
  修後 240.1 秒 rc=11（:7）。
- **推論**：43 MB 從 125 秒（舊版）反推有效傳輸約 340 KB/s；所以 39.5 MB 的 session.md 一次重傳 ≈116 秒、
  43 MB ≈126 秒。「218.8 秒」（#787 本文）與「125 秒首次 push」的差，最可能是**同一份內容被送了兩次**
  （import 那一趟 ＋ push 的 mirror 那一趟，§1.1 S4）再加列表；這與 w4 觀察到的「同一份 43 MB 其實由
  import 起的背景上傳在約 180 秒後發布成功」一致。**這是推論，未實測**；PR-4 落地後的量測要直接比較
  「push 同一個已在雲端的 session」的秒數與 `copies.log`。
- 定向化後的呼叫數（推論，定向查詢以 4.1 秒／次、一層列表以 53 秒／次計）：
  - S1 剛 import（無 update）：整庫 0、一層 0；定向 look 1～2 次 ＋ 確認 1 次 ⇒ 約 8～12 秒 ＋ copy 43 MB
    ⇒ 以推論的 126 秒到 w4 看到的 180 秒估，**134～192 秒，240 秒內**（餘裕 48～106 秒）。
  - S2 追加 2 行（1 筆 update）：整庫 0、一層 **2**（送出前 53 ＋ 確認 53 = 106 秒）＋ 定向 look 3～4 次
    （12～16 秒）＋ copy 39.5 MB（推論 116～180 秒）⇒ **234～302 秒**。
    **推論結論：在這台 Drive 上過不了 240 秒**；只有「copy 剛好 116 秒」那一端才勉強在邊緣。
  - S3 背景上傳（1 筆 update）：同 S2 ⇒ 持鎖時間由「300 秒 ×3 起」降到「copy ＋ 約 118～122 秒」，
    前景 push 的等待因此仍可能回 exit 11（等待語意與 C-7 不變）。
  - 一個 update 積壓 N 筆的回合：一層列表仍是 2 次（不分 N）；look 是 3N～4N 次（推論）；N=20 時約 60～80 次
    × 4.1 秒 ≈ 246～328 秒 ＋ copy ⇒ 超過單次 push 期限但不影響其他命令的結果（每筆獨立、fail closed）；
    這是 §7 建議另開單的背景分段動機。
- **v3：確認 look 的上限從 10 秒改成 60 秒（C-2(a)）**。正常情況的期望值不變（實測 4.1 秒，遠低於兩個上限），
  變的是**慢但成功**的那一端：4.1～60 秒之間成功的 look 現在會確認（舊上限下會判「沒能確認」而下一輪重送 39.5 MB）；
  **最壞**情況多花的是 60 秒 × 這一輪要確認的筆數（只有真的卡住時才發生；有期限的前景 push 仍被
  `AGORA_PUSH_DEADLINE_SECONDS` 與 `drive.check_deadline` 夾住，§9.1 的估計不受影響）。
  背景上傳器沒有期限（`background.py:132`），所以那 60 秒 × N 是它持鎖上限的一部分——這是刻意用
  「有上限但寬一點」換「不重送」。要誠實記下方向：**卡住的 look 在最壞情況下的持鎖時間是舊上限的 6 倍**
  （10 秒 × N → 60 秒 × N）；判準是「卡住的 look 是 Drive 壞天氣（少數），重送 39.5 MB 是每次慢一點就發生」，
  如果實測發現卡住的 look 比預期常見，先調 `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`，不改 code。

### 9.1 #787 在 9,701 個 session 的環境到底能不能在期限內成功（v2 的答案）

- **首次 push（S1，新 session）：可以。** PR-1＋PR-2＋PR-3 之後整庫 0 次、一層 0 次，只剩 1～2 次定向 look
  與 copy；推論 134～192 秒。這是本設計真正兌現的部分（現況在該環境是 2 次整庫 = 600 秒起，或卡在
  持鎖者的整庫列表）。
- **update（S2／S3）：不行，而且卡住的不是列表，是 39.5 MB 的整份重寫。** 兩次**必要**的一層列表
  （主 spec `local-first-writes:132` 要的送出前／確認各一次）就已經 106 秒，加上推論 116～180 秒的 copy
  是 234～302 秒；就算把列表全部拿掉，180 秒的 copy 加起來也只到約 192 秒——剩不到 50 秒的餘裕，
  任何一次 Drive 慢下來就爆。**「只加幾行也要跟首次一樣久」的根因在格式（`session.md` 整份替換），
  不在列表**（#787 要做 3 的後半、本設計 §10 第 6 條）。
- 因此需要的後續（本設計不做，交 PM 排）：
  1. **（b 級，需本人同意）`session.md` 的增量／append-only 格式**：把 update 重送的位元組從 39.5 MB 降下來。
     這是唯一能讓 S2 穩進 240 秒的路；沒有它，PR-3 之後 update 仍會在期限邊緣徘徊。
  2. **（c 級，需改主 spec 與本人）把確認時的資料夾 ID 檢查移出 push 路徑**（例如延到下一次有 ID 的列檔再判），
     可再省 53 秒；但那是改 `local-first-writes:55`／`:132` 的**保證**，不是 d 級可以自行決定的事。
  3. **（d 級）`folder_ids()` 自己的 timeout，且不要加 `--fast-list`**（本機實測 fast-list 版約 2 分鐘），
     並在診斷裡寫明它隨 session 數線性成長；它現在吃的是 `RCLONE_LIST_TIMEOUT=300`（`store.py:44`）。
  4. **（PM 決定）240 秒期限與「update 也要在期限內成功」是否都要維持**：兩者同時要，只有第 1 條可行；
     若允許 update 走「在期限內明確回錯」，本設計的 PR-3 已經把它從 900 秒級降到 118～122 秒＋copy。


---

## 10. 風險與未決（誰決定）

1. **`--stat` 不回資料夾 ID（v2 已驗，風險結案）**：w4 的唯讀探針證明 `rclone lsjson … --stat` 的資料夾項
   沒有 `ID`（`W4-787-PROBE-MSG.txt:1`）；同一支探針也量到它 44～60 秒（一次 60 秒逾時）。v1 的
   `folder_id_of` 因此拿掉，改用既有的 `drive.folder_ids()`（§3.2）。→ **不需要探針、不需要假 rclone 改動**；
   `--stat` 不再出現在任何 PR 裡。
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
8. **（v2 新增）update 在這台 Drive 上仍過不了 240 秒**：兩次必要的一層列表 106 秒 ＋ copy 116～180 秒
   = 234～302 秒（§9.1，推論）。根因是 39.5 MB 的整份重寫，不是列表。→ **PM 決定：**
   (a) 開 b 級單做 `session.md` 的增量格式（**需本人同意**；這是唯一能讓 update 穩進期限的路）；
   (b) 接受 update 回 exit 11（#787 驗收第二句允許「在期限內明確回錯」），本設計的 PR-3 已把它從
   900 秒級降到 118～122 秒＋copy；
   (c) 若 PM 認為 53 秒的確認列表不值得，要把它移出 push 路徑，那是**改主 spec**
   （`local-first-writes:55`／`:132`）與**改保證**，需本人裁定，本設計不自行放寬。
9. **（v2 新增）一層列表本身也可能超時**：`folder_ids()` 在 9,701 個 session 上是 53 秒（單一取樣），
   在更慢的 Drive（或同一個 Drive 的壞天氣）可能吃滿 `RCLONE_LIST_TIMEOUT=300`；那時該筆 update 等下一輪
   （fail closed，主 spec 已這樣規定）。→ **PM 定驗收門檻**；`folder_ids()` 要不要有自己的 timeout 見 §9.1 第 3 條。
10. **（v3 新增）確認 look 的上限值 60 秒，以及它對 D-41 的局部修訂**。值與理由：
    (i) 實測單次定向查詢 4.1 秒（`W4-787-MEASURE-MSG.txt:9`；**單一取樣**），60 秒 ≈ 15 倍餘裕，也高於同一支探針
    量到的「同一個 Drive 上最慢的一次單一目錄 rclone 呼叫」44～60 秒（`W4-787-PROBE-MSG.txt:1`）；
    (ii) 確認的 look 失敗一次要付**整份 39.5 MB 重送 ＋ 一輪**（§9），sync 的投機性 look 失敗只是晚一輪發現，
    兩者不對稱，所以不吃 sync 的 10 秒；
    (iii) **不能無上限**：背景上傳器沒有期限（`background.py:132`），無上限時 N 筆卡住的 look 會吃
    N × `RCLONE_LIST_TIMEOUT`（300 秒，`store.py:44`）的持鎖時間，與 ③、§7 相反。
    這是對 **D-41（`decisions.md`：「timeout 給所有 directed look」、J-2）的局部修訂**：仍然每個 look 都有上限，
    只是確認路徑用自己的值；上限仍在 `_look_at`（模組層，不在 `list_one`），與 D-41「不放在 `list_one`」的理由一致。
    → **PM 確認 60 秒與新變數**（新變數是公開介面：README 一行，J-4 的先例）；PM 若要維持單一值，
    把 `CONFIRM_LOOK_TIMEOUT_S` 併回 `look_timeout()` 即可，但 C-2(a) 的「慢但成功仍確認」測試要一起改成
    「兩者都調大才確認」，而且 PR-2 的價值（不重送）在 10 秒下不成立。
    **PR-3 的限制**：PR-3 把 update 前段的存在檢查改成逐筆 look（C-4），那些 look 的失敗也是「等下一輪、下一輪重送」，
    同一個不對稱 ⇒ **PR-3 落地時要一起用 `_confirmation_look`（或同一個上限）**，否則 PR-3 會把「慢但成功」
    判成等待，重演中-1。PR-3 的 53 秒級一層列表與這件事無關。
11. **（v3 新增）清理的 ModTime 改成確認 look 帶回來的**（(a)＝確認 look 帶回 ModTime，**採**；
    (b)＝接受「清理只在 update 回合發生」，**不採**）：`Drive.list_one` 的回傳是 `dict` 子類 `_Files`，
    多帶 `{檔名: ModTime}`（同一支 `lsjson` 就有，不需要新旗標或第二次呼叫；假 rclone 也已經有，
    `tests/fakes/fake_rclone.py:472-475`；真 rclone 的 `--dirs-only` 資料夾項帶 `ModTime`（w4 探針），
    `list_sessions_with_ids` 也已經在讀檔案項的 `ModTime`，`store.py:917`——**推論**檔案項一樣有）。
    不採「接受清理只在 update 回合」的三個理由：(i) #787 的主路徑（import ⇒ 新 session）就永遠不清，
    「段傳完、session.md 沒傳完」留下的約 39.5 MB 孤兒（`store.py:3104` 的 `_fault("after-segment-upload")`）
    會在 Drive 上累積，而下一輪仍是非 update 回合；(ii) 主 spec `session-sync:263-265` 的孤兒段 scenario 說
    「之後任何一次成功的清理會刪掉它」，(b) 讓那一句永遠不成立，那是改主 spec 的保證（PM／本人），不是 d 級；
    (iii) PR-3 之後 update 路徑也沒有 `again`，(b) 等於**所有**回合都不清，這一條不能留給 PR-3。
    對主 spec `session-sync:245-251` 的影響：(a) 讓清理的範圍回到 `main` 的形狀（每個確認成功的回合都清），
    MUST／MAY 的字面不變，孤兒段 scenario 照舊成立。
    風險：新 session 的回合沒有「前一版 manifest」保護（`again is None`），與 `main` 相同（新 session 本來沒有前一版）；
    沒有 `ModTime` 的檔名一律保留（不猜，`store.py:2767-2769` 的 `modified is None` 分支不動）。
    → **架構師定案（(a)）**；若 PM 要改回 (b)，必須先改主 spec 的孤兒段 scenario，並補一條
    「Drive 上的孤兒段累積風險」的評估。
12. **（v3 新增）假 rclone 的 `FAKE_RCLONE_OMIT` 對非 `-R` 的呼叫也生效**（`tests/fakes/fake_rclone.py:443`、`:463`），
    與它自己的文件「只影響遞迴列表，定向 `lsjson` 仍看得到」（`:19-23`）不一致。PR-2 之後
    `tests/unit/test_segment_write.py:885` 與 `tests/unit/test_deadline_review1_744.py:154` 是靠這個副作用
    停在「資料夾 ID 查詢」那一關（現有斷言仍成立）。**本 PR 只改 docstring 寫明現況，不動 fake**；
    要不要把 OMIT 收斂成只影響 `-R`（那兩條測試會變成第一輪就 purge＋另存）→ **另開 d 級單，PM 排**。

**沒驗到的**：`--dirs-only` 在 9,701 個 session 環境的穩定耗時（只有 53 秒這一個樣本，另一次 fast-list
版本是約 2 分鐘）、定向查詢在該環境的穩定耗時（只有 4.1 秒一個樣本）、C-8 落地後「已在雲端的 push」的
實際秒數、PR-3 之後 `upload_batch` 在 update 積壓下的總時長、`--stat` 以外的資料夾 ID 來源
（§3.2 的 (c)～(e) 都沒探過，所以本設計不採用）、**v3**：確認 look 在真 Drive 的耗時分布（決定 60 秒夠不夠的唯一
資料仍是 4.1 秒一個樣本）、真 rclone 的 `lsjson … --files-only --hash` 檔案項帶 `ModTime`（推論，見第 11 條）、
壞天氣下確認階段的最壞總時長（60 秒 × 筆數）。
