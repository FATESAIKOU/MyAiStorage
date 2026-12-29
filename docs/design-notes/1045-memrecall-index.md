# #1045 `memrecall index` 太慢：指紋快取、沒變不寫、限時排隊、中斷記號

狀態：設計定案（架構師設計，PM 裁定採用），待實作。基底 `ba923b6f`（#1044 PR-2 的 head）。

## 1. 問題

`memrecall index` 一輪分兩段，成本都跟 session 總數成正比：

1. 列清單（`agora search session --json --fingerprint --no-sync`，逾時 120 秒）：每列讀 `session.md`、解 YAML header、算 sha256，大部分時間在解 YAML。
2. 列完之後：沒變的節點每輪仍改寫 3 列；寫入連線逐敘述提交，每句各 fsync。

另外兩個缺口：第二個 `index` 直接放棄（#738 C-28）；整個行程被外層砍掉時沒有任何紀錄，`status` 仍印「索引完整」（已用假庫重現）。

### 前提（PM 提供，本 repo 看不到呼叫端、未驗）

- 呼叫端（sidecar 的換手流程）跑 `memrecall index --role` 的時間窗預設 **240 秒**，可重複多輪。等鎖 60 秒以此為前提；呼叫端的時間窗縮到接近「60 秒＋一輪」時要重新評估。
- 只排 `memrecall` 對 `memrecall`。

## 2. 量測摘要

假庫：body 每筆 100 KB，範圍 `--all`，零變動；16 核、page cache 熱。秒。**worker、真庫、與其他工作重疊的情境都沒有量。**

| 庫 | 列清單不帶指紋 | 列清單帶指紋 | 列完之後的索引 | 整個 `index` 指令 |
|---|---|---|---|---|
| 1350 現行 | 0.6 | 5.6～7.0 | 62～95 | 76～112 |
| 5400 現行 | 2.5～3.0 | 29～33 | 約 300 | 約 250 |
| 1350 原型 | — | 首次 8.5，之後 0.7～1.1 | 0.8～1.5 | 沒量 |
| 5400 原型 | — | 首次 38，之後 1.9～2.1 | 2.5～4.0 | 沒量 |

- 現行碼只把 `synchronous=OFF`（僅歸因用）：列完之後 5.0 秒（1350）、12.3 秒（5400），所以那段主要是 fsync。
- 原型只含指紋快取查找、不選 body、沒變不寫；不含 racy／版本／分批落盤、鎖與記號。

### 真實負載新證據（`MyLinuxPool#3513`，重建後的 worker 實測）

- 總筆數約 **15,480 筆**，該角色範圍（`--role`）只有 **41 筆**。
- 帶 `--fingerprint` 列整份清單：**142～145 秒**（超過 `TIMEOUT_S = 120` 秒，整輪失敗）。
- 不帶 `--fingerprint` 列整份清單：**5 秒**。
- **驗收新增**：重建後的機器不用人工處理，索引能跑到 `deferred: 0`，負載 40 以上也成立。只加大 120 秒不算解決。
- **現設計缺口**：指紋快取靠逐輪落盤收斂，首輪在 15,480 筆上仍會逾時失敗一次以上，高負載時更多次。

### 仍然是 O(N) 的部分

**這不是嚴格的「與總數無關」。** 改完後，讀內容、算指紋、寫索引只跟新增或改過的 session 成正比；列舉清單、每份文件兩次以內的 `stat`、memrecall 逐節點讀取仍跟總數成正比（5400 筆假庫約 2 秒列清單＋3 秒一輪）。裁定：算達標。要再降得做增量列清單，另開單。

## 3. 模組切割

| 模組 | 改什麼 | 不做什麼 |
|---|---|---|
| `agora/fingerprint.py` | 新增 `RowFingerprints`：讀寫快取、比簽章、分批落盤 | 不改指紋算法；不改 `session_fingerprint` |
| `agora/cli.py` `cmd_search` | `--json --fingerprint` 經快取；傳 `snippets` | 不改輸出 |
| `agora/store.py` `Index.search` | 無文字條件且不要 snippet 時不選 body | 不改表、不改 `INDEX_VERSION` |
| `memrecall/store.py` | `IndexLock` 加等待與記號；`upsert_node`／`set_refs` 相同就不寫 | 不加表、不加欄、不升 schema |
| `memrecall/cli.py` | `LOCK_WAIT_S`；寫、清、讀記號 | |
| `memrecall/status.py` | `"open"` 的一句文字 | 不做檔案 IO（維持純函式） |
| `memrecall/indexer.py` | 不改 | |

依賴方向：`agora.cli → fingerprint → {store, header}`（和總圖現行一致）；memrecall 沒有新的 import 邊；兩套件之間仍只有子行程邊界。

## 4. 介面

### 4.1 指紋快取

- `RowFingerprints(paths).get(ulid, hdr) -> str | None`、`.flush()`。`get` 保留現行的 `is_supported_header`（先判、不合格回 `None`，不查快取）與 fail-closed。
- 檔案 `<cache>/fingerprints.json`：每個 ulid 存「實際會讀的那份文件」（outbox 的 `session.md` 優先，否則 mirror）的簽章與指紋。簽章＝`path, st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns`。簽章相同回快取值、不讀檔。
- 寫入規則：
  - 讀之前與讀之後各 `stat` 一次，兩次相同才存。
  - ctime 距現在不到 `FINGERPRINT_RACY_S`（2 秒）不存。
  - 只存非 `None` 的結果。
  - 每累積 `FINGERPRINT_FLUSH_EVERY`（200）筆新計算落盤一次，迴圈結束再一次；被 120 秒砍掉的首輪會逐輪收斂。
- 檔案帶版本字串（`fingerprint_reading_rev`、排序後的 `SUPPORTED_AGENTS`、`HEADER_VERSION`），不符整份丟掉。**改指紋的讀法就要升 `fingerprint_reading_rev`。**
- 用 `store.write_atomic`（0600、唯一暫存名）。檔案缺、壞、不可寫：照現行計算，exit code 與輸出不變。
- 內容只有 ulid、路徑、stat 值與雜湊，沒有 session 內文。
- `show --fingerprint`（寫回的版本比對）不用快取，照舊實讀。

**為什麼保留指紋快取（有了 4.1b 的範圍內指紋之後）**：
1. `--all` 範圍仍要列全部，沒有快取則 15,480 筆每輪都要 142～145 秒。
2. `--role`／`--only` 的第二步（4.1b）同樣重用 `RowFingerprints`，範圍內數十到數百筆在後續輪次不必重解 YAML。
3. 快取實作已就緒（`fingerprint.py` 約 95 行）並有 C-1～C-6 覆蓋，保留成本極低。

### 4.1b 範圍內算指紋（`--role`／`--only` 兩步列清單）

**為什麼不能直接用 `agora search` 既有的 `--filter`**：
1. 多個 `--filter` 是 **AND** 語意（`store.py:5075` `all(_matches(...))`），不能用多個 `--filter tags=role:<R>` 查多個角色，也不能一次查多個 `id`。
2. `scope.members()` 會沿 `E1` `parents` 邊納進不含該 `role:<R>` tag 的祖先／後代節點，只靠 `--filter tags=role:<R>` 會漏掉它們。
3. `cmd_search`（`cli.py:614`）明文拒絕位置參數 `args.ids`。

**定案做法（一步整份＋一步指定 ULID，固定兩次子行程，不隨範圍筆數線性起行程）**：
1. **Step 1（整份，不帶指紋）**：`memrecall` 先呼叫既有的 `LIST_PLAIN_ARGS = ("search", "session", "--json", "--no-sync")`（15,480 筆約 5 秒）。
   - Step 1 是**唯一的拓撲與存活真相來源**：`_listed_graph`、刪除標記（`deleted`）、逾保留期清除（`hard_delete`）、`_members` 範圍展開、`descope` 全都只靠 Step 1。
2. **Step 2（只對範圍內算指紋）**：從 `listed = covered & nodes.keys()` 篩出需要指紋的 ULID（`missing_in_cloud is not True` 且 `not in_outbox`；`in_outbox` 一律設 `list_fp=None` 並走 `show_session`）。
   - 若清單為空，**跳過 Step 2**（零額外呼叫）。
   - 否則呼叫新增的 `agora search session --json --fingerprint --no-sync --ids-file -`，把 ULID（每行一個，送出前以 `graph.parse_ulid` 驗過）從 **stdin** 傳入，無命令列長度上限。
   - `agora` 端：`--ids-file -` 只在 `search` 接受（其他指令回 `EXIT_INPUT`）；每行嚴格驗證為合法 26 字元 ULID（不合法回 `EXIT_INPUT`）；`Index.search` 對這組 ULID 查 `WHERE ulid IN (...)`（不掃全表，重用 `RowFingerprints` 快取）。
   - `memrecall` 端：`agora_cli.py` 新增固定常數 `LIST_IDS_ARGS = ("search", "session", "--json", "--fingerprint", "--no-sync", "--ids-file", "-")`，`_is_allowed()` 只額外放行這一個完全相符的 tuple（依然禁止 `--strict`、禁止缺 `--no-sync`、禁止任意路徑或旗標）。
   - 合併時**只取 Step 2 的 `content_fingerprint` 欄位**，依 ULID 併回 Step 1 的 row dict，絕不覆蓋 Step 1 的 `tags`／`parents`／`title`／`relation`／`updated_at`／`in_outbox`／`missing_in_cloud`。

**兩次列清單之間的競態處理**：
- **Step 1～Step 2 之間新增**：不在 Step 1，Step 2 不查、不標刪、不索引，下一輪收。
- **Step 1～Step 2 之間刪除（Step 2 未回該 ULID）**：
  - **不可誤刪節點**（只有 Step 1 能標刪除）。
  - **不可標成最新**：對 `not in_outbox` 且 `not missing_in_cloud` 的 `listed` 列，若 Step 2 沒回 `content_fingerprint`，**不允許 `_needs_show` 退回比對 `updated_at`**（`indexer.py:323`）；必須當成未核實（標 `unindexed` 交給下一輪重查）。
- **Step 1～Step 2 之間換角色**：Step 2 只提供指紋，角色／`parents` 以 Step 1 為準，下一輪 Step 1 再反映換角色。

**`--all` 與新舊版搭配**：
- `--all` 照舊只呼叫一次 `LIST_ARGS`（靠 `RowFingerprints` 快取）。
- `memrecall` 與 `agora` 位於同一個 repo／套件，正常一起安裝。若意外混用「新版 `memrecall` ＋ 不支援 `--ids-file` 的舊版 `agora`」，舊版回 exit 2 → `AgoraCli` 轉 `Unavailable` → `run_index` 回 `listed=False`、`last_run_ok="0"`、exit 3，**不動既有索引（fail-closed）**。

改了一定重算的根據：寫入者用 `os.replace`（新 inode、新 ctime）；就地改寫也會動 ctime，而 ctime 在使用者空間設不回去。時鐘倒退、或檔案系統沒有可靠的 ctime／inode 時，這個保證不成立。重算出的指紋和節點的 `list_fp` 不同，`_needs_show` 才 `show`（既有，不改）。

### 4.2 `Index.search(..., snippets: bool = True)`

無文字條件且 `snippets=False` 時，SQL 不選 body（以空字串代替）。`cmd_search` 傳 `snippets=not args.json`。

### 4.3 沒變不寫

`upsert_node`、`set_refs` 簽名不變。

- `upsert_node`：節點已存在時，`roles` 集合相同就不動 `node_roles`；其他欄位值相同的不列入 `UPDATE`；沒有剩下的欄位就不寫。
- `set_refs`：以 `{(kind, target): evidence}` 比對既有列（和 `INSERT OR REPLACE` 的主鍵一致，重複項取最後一個），相同就不寫。

### 4.4 排隊

- `IndexLock.acquire(wait_s: float = 0) -> bool`：約每 0.2 秒試一次非阻塞 flock，到期回 `False`。
- `memrecall/cli.py` 的常數 `LOCK_WAIT_S = 60`，呼叫時才讀模組變數（測試可改）。
- 到期：和原 C-28 相同（同一句訊息、exit 0、不列清單、不寫）。
- 不沿用 agora 的鎖：`inflight.hold` 在整輪同步期間持有（可能數分鐘）；agora 快取目錄的 `index.lock` 是開 SQLite 的最內層鎖。兩者都不是排隊鎖，且 memrecall 只以子行程用 agora。

### 4.5 中斷記號

- `IndexLock.mark_open()`、`mark_done()`、`IndexLock.unfinished(state_dir) -> bool`。記號就是 `index.lock` 的內容，不開新檔、不用 fsync（防行程被殺，不防斷電）。
- `index` 取得鎖後立刻寫 `open\n`；`run_index` **正常回傳**（列清單成功或失敗都算，結果已記在 meta）才清空。寫不了記號視同鎖錯誤（`StateDirError`）。
- 例外離開（`ScopeError`、重建換檔失敗、agora 建不起來、其他例外）保留記號：那一輪沒跑完。下一次正常回傳就清掉。
- `unfinished`：檔案不存在回 `False`；大小大於 0 回 `True`；讀不到狀態時回 `True`（保守）。
- `status` 不取鎖，在讀快照**之前與之後**各看一次，任一次有記號就讓 snapshot 的 `last_run_ok = "open"`。
- `status.evaluate`：`time_freshness` 本來只認 `"1"`，所以標題不會是「索引完整」；時間欄印「未知（最近一輪沒跑完或還在跑）」；`last_run_ok: open`。
- `find`／`neighbors` 行為不變。不改記在 meta：會影響 `find`，且重建時寫的是 `.new`。
- 限制：還在等鎖就被殺的不留記號（什麼都沒跑）。

## 5. 舊索引檔過渡與 #1044

- agora 的 `index.sqlite`、memrecall 的 schema 都不改。快取檔不存在就全部算一次；舊的 `index.lock` 是空檔，等於沒有記號；降版時舊碼兩樣都不理。
- 升級後第一輪約和現在一樣慢一次（分批落盤）。
- #1044 的 `refresh_one`、分批接續、背景同步寫鏡像都走 `os.replace`，快取靠 `stat` 自己失效，不需要掛勾。
- 中途被殺不會留下「標成最新、內容沒寫完」的節點：`_index_one` 的 chunks、refs、node（含 `list_fp`）在同一個交易。

## 6. SOLID 與精簡

- S：快取類別只管「算過的不重算」；IO 在 cli，`status` 仍是純判斷。
- O／L：沒有新的繼承或擴充點，不適用。
- I：新參數的預設值等於現行行為。
- D：沒有反向依賴。
- 重用：`IndexLock`、`write_atomic`、`list_fp` 比對、`time_freshness` 只認 `"1"` 的規則。
- 不加相依、環境變數、表或欄。估計 src 約 120 行、測試約 200 行。

## 7. 捨棄的方案

- 指紋存成 `index.sqlite` 欄位：`index_file` 用 `read_text`（轉換行），和指紋雜湊的位元組不一定相同；outbox 寫完到入索引之間被殺會留舊值；要遷移。
- 全面換 `CSafeLoader`：解 header 快約 8 倍，但仍跟總數成正比，且要另證行為相同。
- memrecall 整輪一個交易：`show` 子行程落在交易裡，被殺就全部白做。
- `synchronous=OFF`：拿耐久性換速度，仍在寫沒必要寫的東西。
- 記號另開新檔：鎖檔本來就在。
- 跨工具的排隊鎖：其他工作不是同一個寫入者，靠降低成本解決。
- 只加大 `TIMEOUT_S = 120`：不解決首輪 15,480 筆算指紋的浪費，高負載仍可能超時。
- 對範圍內每一筆分別呼叫 `agora show session <id> --fingerprint --local-only`：41 筆即 41 次 Python 子行程啟動，負載 40 以上會把啟動開銷放大到數十秒；範圍擴大到數百筆時更容易逾時。
- 用 `agora search --filter tags=role:<R>` 查範圍：`--filter` 為 AND 語意，且會漏掉沿 `parents` 納入但未帶 `role:<R>` tag 的祖先／後代節點。

## 8. 介面契約

| 編號 | 契約 | 怎麼測 | 怎麼改壞會轉紅 |
|---|---|---|---|
| C-1 | 文件沒變且不在 racy 窗內時，第二次 `search --json --fingerprint` 不讀它，指紋相同 | racy 常數設 0，監看讀檔次數 | 拿掉快取查找 |
| C-2 | 內容改了指紋一定變：原子置換；就地改寫、大小相同、`os.utime` 還原 mtime；outbox 版本出現與消失 | 三格；就地改寫前 sleep 0.05 避開時間刻度 | 簽章拿掉 ctime／ino／path |
| C-3 | ctime 還很新、或讀取前後簽章不同的，不存 | 預設窗下連跑兩次都實算；讀取中置換檔案 | 一律存 |
| C-4 | 快取缺、壞 JSON、不可寫：exit 0、輸出和沒快取相同；舊 `index.sqlite` 照用 | 三格 | 拿掉容錯 |
| C-5 | 列清單中途失敗，已落盤的進度留著 | 落盤間隔設 1，第 3 次計算丟例外，檔裡有 2 筆 | 只在結尾存 |
| C-6 | 版本字串不符整份重算 | 改版本後監看計算次數 | 不比版本 |
| C-7 | `--json` 無文字條件的查詢不選 body；文字輸出不變 | `set_trace_callback` 看 SQL；既有文字輸出測試 | 一律選 body |
| C-8 | 零變動一輪的 `db.total_changes` 增量和節點數無關 | N=3 與 N=30 增量相等 | 拿掉相同比較 |
| C-9 | 只改 title／tags／role／relation 仍寫得進去 | 各一格 | 只比指紋就跳過寫入 |
| C-10 | 第二個 `index` 等持鎖者放開後照常跑 | 持鎖子行程稍後釋放 | 等待秒數給 0 |
| C-11 | 等到期：訊息、exit 0、agora 沒被呼叫、索引位元組不變 | 既有 C-28 測試把等待改成 0 或很短 | 到期照跑 |
| C-12 | 在列清單中、`show` 中各 SIGKILL 自己開的 `index`：`status` 標題不是「索引完整」且有「沒跑完」那句；沒寫完的節點下一輪重抓 | 兩格，假 agora 放慢 | 拿掉記號 |
| C-13 | 正常回傳的一輪清掉記號；列清單失敗時仍不是完整、顯示「最近一輪失敗」 | 兩格 | 不清記號／失敗時保留記號 |
| C-14 | 別人持鎖且有記號時，`status` 不被擋並顯示「沒跑完或還在跑」 | 持鎖子行程寫記號後跑 `status` | `status` 取鎖或不讀記號 |
| C-15 | 真 agora CLI＋假 Drive：改內容 → `fetched: 1`；沒改 → `fetched: 0` | 照 `tests/unit/test_memrecall_agora_contract_852.py` | 快取鍵只用 ulid |
| C-16 | `--role`／`--only` 範圍先呼叫不帶指紋的整份 `LIST_PLAIN_ARGS`，再呼叫一次 `LIST_IDS_ARGS` 只傳範圍內（`not in_outbox`、`not missing_in_cloud`）的 ULID | 記錄假 agora 收到的兩次 argv 與 stdin，確認 Step 1 無 `--fingerprint`、Step 2 stdin 恰為該 ULID 集合 | 仍帶 `--fingerprint` 列整份、或對每筆各起一次 `show` |
| C-17 | `agora search --ids-file -` 只接受每行一個合法 26 字元 ULID，只查這些列（`WHERE ulid IN (...)`），非法輸入回 `EXIT_INPUT`（1），不存在的 ULID 靜默略過 | 測合法子集、含非法行、含不存在 ULID、以及非 `search` 指令帶 `--ids-file` | 仍掃全表、放過非法行、或因缺 ULID 失敗 |
| C-18 | `memrecall/agora_cli.py` 的 `_is_allowed()` 只額外放行完全相符的 `LIST_IDS_ARGS`；其他 `--ids-file` 路徑或額外旗標拋 `ValueError` | 測合法 `LIST_IDS_ARGS` 通過；測 `--ids-file /tmp/x`、缺 `--no-sync`、加 `--strict` 皆拋 `ValueError` | 放寬成允許任意 `--ids-file` 參數 |
| C-19 | 兩次列清單競態：Step 2 新增忽略；Step 2 缺某 `listed` ULID 時**不刪節點且不退回比對 `updated_at`**（標未核實／下一輪重查）；Step 2 角色不同仍以 Step 1 的 `tags`/`parents` 為準 | 假 agora 讓 Step 2 多一筆、少一筆（且 `updated_at` 與庫相同）、改另一筆的 `tags` | 用 Step 2 標刪、退回 `updated_at` 當成最新、或用 Step 2 覆蓋 `tags`/`parents` |
| C-20 | `--all` 照舊只呼叫一次 `LIST_ARGS`；範圍內無需指紋的列（空集合、全 `in_outbox` 或全 `missing_in_cloud`）時跳過 Step 2 | 記錄假 agora 呼叫次數：兩種情境分別為 1 次與 1 次 | `--all` 也走兩步、或空清單仍叫 Step 2 |
| C-21 | 新版 `memrecall` 配不支援 `--ids-file` 的舊版 `agora`：fail-closed（`listed=False`、`last_run_ok="0"`、exit 3），既有索引的節點、內容與參照不變（`meta.last_run_ok` 照規則寫成 `"0"`） | 假 agora 對 `--ids-file -` 回 exit 2，assert exit 3 且節點、內容與參照未改 | 吞掉 exit 2 或誤把空結果當成全部刪除 |

測試策略：C-1～C-7 在 agora 單元層（假 Drive 不需要），C-8～C-14 在 memrecall 單元層（假 agora CLI），C-15 整合一格。秒數不進單元測試；完成判準的「改前／改後時間」用同一個大假庫、少量新 session、整個 `memrecall index` 指令量，貼在 PR，PR 並寫明剩下的 O(N)。

## 9. 現有測試

問題：有沒有現有測試依賴「每輪重寫」。**沒有。**

做法：在暫存目錄的複本套上原型（沒變不寫、限時等 60 秒、中斷記號與 `status` 字樣），跑 `tests/unit/test_memrecall_*.py`，和未改的複本對照；repo 的 `src`／`tests` 沒動。

- 未改：`495 passed in 1407.10s`。
- 套原型：`1 failed, 494 passed in 1447.19s`。唯一失敗是 `test_memrecall_pr3b.py::test_c28_second_index_does_nothing_while_the_lock_is_held`：第二個 `index` 現在會等 60 秒，撞到該測試子行程的 60 秒上限。原因是排隊，不是沒變不寫。

要跟著改的既有測試只有這一格：`_index_subprocess` 的子行程把 `cli.LOCK_WAIT_S` 設成 0 或很短（C-11）。原型沒有含指紋快取與 `snippets`（那兩項在 agora 端），它們對現有測試的影響沒驗。

## 10. PR 切分

**一個 PR**：四件互相支撐完成判準，分開合併會有「變快了但 `status` 仍說錯」的中間態。開在 #1044 PR-2 合併後的 main 上。

## 11. 限制與風險

- 快取不清已刪 session 的條目（清單可能是過濾過的，不能拿來修剪），量很小。
- 落盤中途被 SIGKILL 會在 cache 目錄留一個 `.tmp`，無害。
- 兩個 `search` 同時落盤，後寫的蓋掉先寫的，只是多算一次。
- 新機器首輪，範圍內每個節點仍要寫一次「deferred」記號（寫過就不再寫）。
- 「別的工作重疊」是哪些工作不清楚；降成本是否足夠，沒量。
