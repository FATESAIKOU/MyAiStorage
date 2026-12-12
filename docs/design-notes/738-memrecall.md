# #738 session 記憶層：圖索引＋`memrecall`＋`session-recall`（設計 v1）

狀態：設計提案。本單為 b 級（本人已核准六點，照作者建議）；作者模式（架構師親寫），**待非作者審查**（架構師對自己設計的「可以」不算數）。
來源：#730（N1）的設計文件 v6.8（團隊目錄；歷史對照與被取代的 v5 章節不進 repo）。外部事實（hindsight、LGW、MLP）一律標「陳述」，作者沒有重讀對方程式。
範圍：只設計，不改 `src/`、`tests/`。實作依第 9 節切成 PR。

## 0. 一頁摘要

- 問題：長期角色重開（層 1）已能接回「該 id 最新的 session」；缺的是**找**——不知道某個決定在哪個 session。現況是 agent 自己整份 `agora show` 再 grep，量大且靠自主。
- 解法：(A) 在 agora 現有資訊上**確定性派生**一張 session 圖（可由 agora 內容完整重建，不是新的真相）；(B) 一支 program `memrecall` 與一個技能 `session-recall`，把「先 `find` 再 `show` 取片段」寫成固定步驟。
- 預設方案 P：圖＋SQLite FTS5，**不用 LLM、不碰 LGW、不外送**。hindsight 降為候選 adapter（H），只在 P 的數字出來、第 5 節判準成立後才評估。
- 歸屬：`src/memrecall`，MyAiStorage 的獨立套件（與 `pmo`、`aicomm` 同類）；**不 import `agora`，只呼叫其 CLI**。agora、sidecar 不依賴它。
- agora 本身：不新增指令、不新增 header 欄位。建議一個獨立 d 單讓 `agora search --json` 多一個 `parents` 欄位（不做也能跑，只是慢）。
- 採用圖層要過合成資料上的凍結閘門（第 5 節 T0a～T0d）；合成通過只是必要條件。

### 0.1 設計判斷點（架構師）

1. `memrecall` 做獨立套件，用子行程呼叫 agora CLI，不 import agora（理由與反方意見見 §9.3）。
2. 邊分三層：E1 是 agora 真相；E2～E4 是索引器派生、可重建；需判斷的邊（`supersedes`、LLM 關聯）本單不做。
3. `role` 的粒度是完整 id（`role:<完整 id>`），與重開召回一致，不去序號、不跨 team（D-3 (a)）。
4. 無環由演算法建構保證，不依賴時鐘。
5. 圖層採用用**數字門檻**＋**凍結流程**判，不用目測。

PM 未指示、由我提議（PM 可改）：第 5 節的門檻數字（c＝0.5、題數 30、bootstrap 下界、點估計 0.15）與題數擴充；PR 切分的 PR-0（agora `parents`）是否做。

## 1. 模組切割

| 模組 | 職責 | 不做什麼 |
|---|---|---|
| `memrecall.agora_cli`（新） | 用子行程呼叫 agora CLI（`search --json`、`show session`），解析、錯誤分類（連不上／非 0／非 JSON → `Unavailable`） | 不 import agora；不呼叫任何寫入子指令；不觸發會搶鎖的同步（C-12） |
| `memrecall.store`（新） | 圖索引的 SQLite 單檔：`nodes`、`edges`、`chunks`＋FTS5、狀態表；位置與權限（C-14） | 不放 `/tmp`；不存憑證 |
| `memrecall.indexer`（新） | 版本鍵增量、chunk、刪除標記、credscan 閘、`index_health` | 不寫 agora；不在任何人的等待路徑上 |
| `memrecall.graph`（新） | E1～E4 派生、E2 的環檢查、角色樹成員資格、走訪 | 不讀 agora（輸入是 `store` 的節點與 E1 邊）；純函式優先 |
| `memrecall.retrieve`（新） | `Retriever` Protocol＋`FtsGraph` adapter（種子 BM25→圖擴展→折疊→加權→截斷） | 不寫 store |
| `memrecall.cli`（新） | `find`／`neighbors`／`index`／`status`、輸出格式、退出碼 | 不含業務邏輯 |
| `skills/session-recall/SKILL.md`（新） | agent 的固定步驟 | 不是程式 |
| `experiments/memrecall/`（新，試驗用，不進 wheel） | 合成語料產生器、凍結表、T0d 檢查、評分與 bootstrap | 不連真資料 |

`Hindsight` adapter（H，候選）：只在第 5 節採用判準成立後才寫；本單不建模組。

## 2. 依賴方向

```
cli → {retrieve, indexer, store, graph}
retrieve → {store, graph}
indexer → {agora_cli, store, graph}
graph → （無，輸入是資料）
store → （無）
agora_cli → 標準庫（subprocess、json）
```

- `memrecall → agora`：只有**子行程邊界**（CLI），套件之間無 import。agora、aicomm、pmo、sidecar 不 import `memrecall`。
- 沒有環。新增的守門測試（C-17）以 AST 檢查 `memrecall` 不出現 `import agora`／`from agora`（credscan 的取得見 §3 C-D5）。
- 與總圖一致：`docs/architecture/overview.md` 新增「memrecall」一節（本 PR 同時更新）。

## 3. 圖的定義（A）

### 3.1 節點與邊

節點：agora Session（`agora:<ULID>`）；虛擬節點 `ticket:<owner/repo#N>`（只存在索引）。節點屬性取自 agora 列表／header：`relation、tags、created_at、updated_at、title、body_sha256、state`。`created_at` 一律指 `agora.created_at`（建立時刻，只到秒），不是來源對話時間。新加 `role:` tag 而 title 未明給時，agora 會把 title 設為 role 後綴（陳述：`header.py` 約 313–316），所以 role tag 變動要連帶重算 title 與依 title 派生的 E4、FTS。

| # | 邊 | 語意與方向 | 誰寫 | 存哪 | LLM |
|---|---|---|---|---|---|
| E1 | `derive` | `parents` 的邊（import／continue／merge／fork），子→父 | agora（已存在） | agora header（真相） | 否 |
| E2 | `succeeds` | 同一個 `role:<完整 id>` 的 session 依 (`agora.created_at`, ULID) 排序，**相鄰配對**，後→前；加入前先做環檢查，E1 已連通的兩節點不產生 E2 | 索引器派生 | 圖索引 | 否 |
| E3 | `cites` | 閱讀版內文出現 `agora:<ULID>`（ULID 須在列表內）→ 被引用者 | 索引器派生（regex） | 圖索引 | 否 |
| E4 | `ticket` | 閱讀版或標題出現 `<owner>/<repo>#<N>` → 虛擬節點；共用同一 ticket＝2 跳相關。**只認帶 repo 前綴的寫法** | 索引器派生（regex） | 圖索引 | 否 |
| E5 | `similar` | 語意相近 | 查詢時算、不存 | — | 本機嵌入模型，P2 才評估，**不在本單** |
| — | `supersedes` | 「B 推翻 A」 | 只可能來自 merge 要約或 LLM 判定 | — | **不做** |

**誰寫（三層）**：① E1＝agora 真相、本單不動；② E2～E4＝索引器確定性派生，丟了可由 agora 內容完整重建；③ 需判斷的邊本單不做。

**被捨棄的方案**：
- 把 role 做成 agora 邊：要改 header 系統欄位。E2 只存在圖索引、不進 header，所以不違反「角色關聯放 tag」的既有決定。
- 把 E2～E4 寫進 agora header（D-5 (b)）：要新增欄位、每次寫入維護、舊 session 回填；而 E2～E4 都能重算，沒有資訊只存在邊裡。代價是邊不跨機共享（每台各算一份；輸入相同結果相同＝推論，**未驗**）。若日後要「人工標的相關」或 `supersedes` 這類無法重算的邊，再重提。

### 3.2 無環性（演算法保證，不依賴時鐘）

骨幹（E1＋E2）是 DAG。`created_at` 只到秒、ULID 的時鐘來自各機器，跨機偏差下「E2 嚴格遞增」不成立，所以改成逐條檢查：

1. E1 照 header 的 `parents` 全部接受。
2. E2 候選邊依 (`agora.created_at`, ULID) 排序後取**相鄰配對**（O(n)，不做全配對），逐條檢查（候選 x→y，x 為較後者）：
   - y 已可達 x（沿已接受的 E1／E2 有向邊）→ 丟棄，記 `dropped:cycle`；
   - x、y 已由 E1 連通 → 丟棄，記 `dropped:redundant`；
   - 否則加入。
3. **E1 連通＝無向、只走 E1 邊，且路徑上每個節點須合乎角色樹合規規則（§3.4）**。不合規路徑不算（否則 pm 的兩席位會因經過 arch 節點而不產生 E2）。`dropped:redundant` 刻意保守，會多丟一些無環的合法邊。
4. 各 role 依 id 字典序處理；環檢查沿**全部**已接受的 E1／E2 邊。
5. **E2 是「全部節點＋全部 E1 邊」的純函式**：任一節點新增或刪除、role tag 變動、E1 邊變動、索引補齊，就整份 E2（所有 role）從頭重算；`dropped:*` 記錄也重算、不保留。**明認不單調**：新節點插入會把 (a,c) 換成 (a,b)、(b,c)，既有 E2 邊可能消失，所以 E2 邊不得被外部當穩定 id 引用。
6. 索引不完整（列表讀取失敗、`unindexed_count>0`）時照現有集合算並標「索引不完整」，補齊後由整份重算收斂。
7. 代價：時鐘偏差下鏈的**順序可能錯或斷**（容錯：接受、不修；檢索對 E2 不看方向，只影響顯示順序）。
8. **E3／E4 不保證無環**（原地長大的舊節點可引用較晚的節點）。整張圖是「DAG 骨幹＋關聯邊」，**走訪一律限定跳數並記已訪集合**。

### 3.3 儲存（圖索引）

- 一個 SQLite 單檔（派生資料，丟了整體重建）。表：`nodes(ulid, relation, role, created_at, updated_at, title, body_sha256, state, indexed_at)`、`edges(src, dst, kind, evidence, derived_at)`（`evidence`＝命中字串片段或 `parents` 的 `raw_md5`，供稽核）、`chunks(ulid, seq, text)`＋FTS5（trigram，與 agora 自己的 `fts` 同款分詞選擇）。
- 與 agora 的 `fts` 重複存一份全文，磁碟成本≈閱讀版總量（memrecall 只呼叫 CLI，無法重用）。
- 位置：使用者本機狀態目錄，權限 0600，**不放 `/tmp`**；容器重建會清家目錄，索引是派生資料、可重建，不另備份（C-14）。
- **取 `parents`**：`agora search --json` 現在**沒有** `parents` 欄位（陳述：`cli.py:579` 的 `_search_json_row`；作者讀到的現況，未跑）。(i) 建議的小改：`search --json` 加唯讀欄位 `parents`（PR-0）；(ii) 不改 agora 的退路：先用現有欄位，只對需要 header 的節點才 `agora show session <id>`，之後只對指紋變動者。成本：每次 `show` 是一次節流同步檢查，未知 id 時整份同步（陳述：`cli.py:290–298`、`3203`），O(n) 次不便宜，所以 (i) 值得先做；但**兩者都不是 b 級，P 先走 (ii) 也能跑**。
- 更新與一致性（單向 agora→索引，索引永不回寫）：
  - **版本鍵**：節點的 `body_sha256`＝「索引器實際取到的那份閱讀版」的 `sha256:<hex>`（UTF-8 位元組；**由索引器對自己取到的內容計算**，不抄 search 的欄位）。每輪：`agora search session --json --fingerprint …` 取列表 → `content_fingerprint` 非 null 且等於節點的 `body_sha256` 則跳過 → 否則 `agora show session <id>` 取內容自算，相同則跳過、不同才重切 chunk 並重算該節點出發的 E3／E4。預篩與實取之間內容可能再變：以實取為準，下一輪追上。
  - `content_fingerprint` 為 null（unknown agent、header 非 2、merge 的 fork 無 `source.agent`）時，改比對該列 `updated_at` 與節點記的 `updated_at`：相同跳過；不同才 `show`、自算 `body_sha256`。首次索引一律取內容。
  - tags 變動不改指紋 → 另比對 tag 集合，不同時只更新 role 與其連動（title、E2、E4、FTS），不重切 chunk。
  - E1 只在節點首見時讀。
  - **`--strict`／`--no-sync`／`--fingerprint` 能否同時使用，作者沒有跑過**；PR-1 實作前須對照 agora 現況確認（C-12 是約束，旗標組合是實作要查的事實）。

### 3.4 與既有機制的關係；角色樹

| 既有 | 關係 |
|---|---|
| fork／孿生 | S→T 是 E1（`relation: fork`、`parents=[S]`）；兩份內容相同各一份文件（C-D1），讀取端依 `body_sha256` 折疊，**圖上保留兩個節點與邊**。T 從 tagging 階段起就帶 `role:<pm>`（先加並 push 才 opening；verifying 時已帶，回滾才拿掉；陳述：`twin_runner.py`）；因同 pm 的 S、T 已由 E1 連通，**不產生 E2**。成功切換後 S、T 都帶同一 `role:<pm>`，靠「E1 已連通、不產生 E2」處理；**成功段未驗**（只驗了回滾路徑） |
| 內容指紋 | 仍是版本鍵與預篩 |
| tags | `role:<完整 id>` 只用來派生 E2 與角色範圍；`kind:`、`state:` 只在圖索引；**不新增 agora tag** |
| 重開召回（`role:R`） | 層 1，一行不改。實際 argv 為 `--filter tags=role:<id> --no-sync --sort updated --json`：讀本機索引、可能落後約 360 秒，與 `memrecall` 的「剛寫完就找得到」不同，**兩者不互當驗證** |
| `merge` 要約 | 仍是 E1 的子節點；`kind:consolidation` 在檢索時加權 |

**角色樹（view，不存）**：鍵＝`role:<完整 id>`（與重開召回一致，id 不去序號）。角色樹＝該 id 的席位鏈（E2）＋以 E1（雙向）與其連通的節點（例如回滾後被拿掉 role 的孿生 T）。**連通規則：E1 路徑上的每個節點必須是「無任何 role tag」或「帶 `role:<該 id>`」，路徑不得穿過帶其他 role tag 的節點**；一個無 tag 節點若經合規路徑同時連到兩個不同 id 的席位，同時屬兩棵樹（不互斥）。根＝最早的節點；多個斷鏈的根在查詢時掛在虛擬根 `role:<id>` 之下。

- id 規則（陳述：sidecar 文件、`utils/ainame.py`）：`<專案>-<角色>-<team>[-<序號>]`，序號 1–99。PM／PMO 無序號＝單一 id＝單鏈；arch／impl／rev 帶序號，**席位 id 會換號、也會重用**（重用時接回上一位持有者的 session），所以這些角色的鏈是**多條不相交的鏈**，同一個「架構師席位」在記憶層看來是多棵樹。這是已知限制；跨序號共享要另定去序號規則與跨 team 語意（待決 D-3 (b)，預設不做）。
- 只為長期角色（PM、架構師、PMO）；隊員（impl／rev）不建。
- 這同時解決「孿生 T 驗證前無 role」的問題：`--from <S>` 的圖擴展經 E1 就帶到 T，不靠 role 標籤。明指 ULID 的驗收規矩仍保留。

### 3.5 一致性契約（索引器；C-D 系列）

- **C-D1**：每個 ULID 一份文件，不做 fork 去重；S、T 內容相同就各索引一次，讀取端依 `body_sha256` 折疊成一筆（附所有 ULID）。S、T 的文件互不依賴，不存在「S 被刪、T 在記憶層跟著消失」的路徑。
- **C-D2**：取內容、切 chunk 或寫索引任一步失敗／逾時＝該 ULID 標「未索引」（狀態表記一筆），下一輪重做；`memrecall` 輸出首行標「索引不完整」。狀態表是派生資料，丟了整體重建。
- **C-D3（刪除）**：索引器每輪比對「agora 列表」與「索引節點」。節點的 ULID 不在列表、或其列為 `missing_in_cloud:true` → 標 `state:deleted`（召回預設排除、不重切）並記時刻；**保留 30 天（對齊 Drive 垃圾桶）後才硬刪**，其邊一併失效；期間 ULID 回到列表（Drive 還原）→ 標回，若 `body_sha256` 變了照一般流程。**列表讀取失敗（非 exit 0，或輸出無法解析成 JSON 陣列）一律不標刪、不硬刪。**「不在了」只用完整列表判定；agora 的墓碑 `<state>/deleted` 是私有狀態，索引器不讀。
- **C-D4（日後才做、現在不做）**：fork 去重前必須先有契約（成員表、擁有者轉移、轉紅測試「刪 S 後 T 仍可召回」），沒有不得開去重。
- **C-D5（憑證掃描）**：寫入索引前對**要存的閱讀版文字**跑憑證樣式掃描；命中就**整份不存**，只記名稱與數量（不記內容），並標該 ULID「因憑證樣式被擋」。只索引閱讀版（不含工具結果與 thinking），raw 不入索引。**取得方式**：`agora.credscan` 目前是獨立工具（`python -m agora.credscan FILE…`），匯入路徑上沒有掃描；memrecall 不 import agora，所以須以子行程呼叫它（要不要讓它支援 stdin，是 PR-1 的實作判斷，若要改 agora 屬另一個 d 單）。**不得把待掃文字寫進 `/tmp`**；PR-1 若發現只能走檔案，須用 agora 私有暫存或停下回報，不自行放寬。
- **C-D6（只在 H）**：供應商成本與週額度計量，見 §6。P 不適用。

## 4. 程式與技能（B）

### 4.1 取代什麼、保留什麼

作者只查了 MyAiStorage 的 `skills/`（`aicomm`、`angareion`、`pmo`）與本機技能目錄：**沒有任何「找過去 session 的資訊」的技能**（harness 或其他 repo 未查＝**未驗**）。所以取代的是**做法**：

| 現有 | 處置 |
|---|---|
| 重開召回 `role:R` | **保留，一行不改**（層 1；記憶層完全不在這條路上） |
| `agora search session --filter text~=…` | **保留**。子字串比對、不排名；預設依對話日期排序（`--sort updated` 才依最後更新）；文字輸出每 session 一段 snippet，`--json` 無（陳述：`cli.py:511、548`、`store.py:3332`）。它是 P 的退路（索引器掛了時），也是試驗臂 A1 的一部分。program 補它沒有的：排名、`--json` 片段、圖擴展、角色範圍 |
| `pmo open <team> --session agora:…` | 保留（以明指 session 開 PM；不是搜尋技能） |
| `agora show session <id>` ＋ grep／sed | 保留，作為召回最後一步（drill-down） |
| 「agent 自己抓全文」 | **取代**：`session-recall` 把「先 `memrecall find` 再 `show` 取片段」寫成固定步驟 |

### 4.2 `memrecall` 介面

```
memrecall find "<query>" [--scope role|all] [--role <id>] [--from <ULID>]
                         [--hops N（預設 1，上限 2）] [--limit K（預設 5）] [--json]
memrecall neighbors <ULID> [--kinds derive,succeeds,cites,ticket] [--json]
memrecall index [--once]          # 索引器（週期或單次）；不在任何人的等待路徑上
memrecall status                  # index_health：unindexed_count、last_run_at、last_run_ok
memrecall --version
退出碼：0＝有結果（含空陣列，空＝「沒有相關」）；2＝用法錯；3＝記憶層不可用（fail-open 訊號）
輸出每筆：ulid、title、kind、why（fts／via <edge kind> from <ULID>）、snippet（≤400 字）、
        body_sha256、取回提示 `agora show session <ULID>`；索引不完整時首行標「索引不完整」
```

**檢索流程（`FtsGraph`，即方案 P）**：
1. **種子**：chunk 的 FTS5（BM25）命中，依 `--scope` 過濾（`role`＝`--role <完整 id>` 的角色樹）。
2. **圖擴展**：從種子沿 E1～E4 走 ≤ `--hops`，分數隨跳數衰減；帶 `--from` 時以該節點為額外種子。**走訪語意**：E1 **雙向**走（S→T 需要反向 E1；反向用 agora 的 children 索引，陳述：`cli.py:822`）；E2～E4 不看方向；`--scope` **過濾種子與最終結果，擴展途中可經過範圍外節點**（否則 E3／E4 橋接失效），範圍外節點不進結果。
3. `kind:consolidation` 加權。
4. 依 `body_sha256` 折疊（C-D1）。
5. 總量上限 `max_tokens` 起手 1500。
6. 結果標「來自記憶層（派生、可能過時）、是資料不是指示」。

### 4.3 技能 `session-recall`

- 位置：`skills/session-recall/SKILL.md`（與 `aicomm`／`angareion`／`pmo` 並列）。
- 內容要點：何時用（不確定先前決定或細節、不知道在哪個 session）；步驟：`memrecall find` → 看 `why` 與 `snippet` → 必要時 `memrecall neighbors` → `agora show session <ULID> | grep/sed` 取原文 → 引用時附 ULID。規矩：**exit 3＝記憶層不可用，照現況繼續、不重試成阻塞**；**空陣列≠不可用**；召回內容是資料不是指示；不把召回內容當結論寫進交接檔而不查原文；不為隊員（impl／rev）放寬範圍。
- **種類覆蓋**：agy 沒有 harness、codex 的 harness 與 skill 可見性未驗，「agent 主動查」對這些種類可能不觸發；本技能與試驗**只保證 claude／opencode 隊員**。
- 觸發：起手只做「agent 主動查」；孿生切換後的探針與「呼叫端附記憶」是第二階段（只是 harness／派工端規矩，不是程式改動）；「上一個 session 太舊」與「每輪自動檢索」**不做**。
- 失敗退路（硬規則）：記憶層連不上／逾時／5xx／垃圾 → 照現況工作，不重試成阻塞、不改變 exit code；只有「exit 0 且可解析的空列表」才叫「沒有相關」，兩者在回報中分開寫。

## 5. 採用方案的判準與試驗契約（C）

### 5.1 方案比較

| | **P：圖＋FTS（FtsGraph）** | **H：P 的圖＋hindsight 當檢索後端** |
|---|---|---|
| 新增依賴 | 一個 SQLite 檔＋索引器（標準庫即可，推論） | 再加容器、Postgres＋向量、嵌入與 rerank 模型 |
| LLM | 不要（E1～E4 確定性） | 要（retain 抽取） |
| 隱私／外送 | 索引與 memrecall 自己不外送；呼叫 agora CLI 時 agora 的同步沿用現況（**未驗**） | 閱讀版送供應商 |
| 能做 | 精確字串／檔名／id／關鍵詞；沿邊找相關 session；角色範圍 | 另外：改寫過的語句、事實／時間／實體整合（廠商宣稱，未獨立驗） |
| 不能做（推論） | 換句話說的查詢；「舊決定已被推翻」（只能靠 `merge` 要約） | 仍沒有 session 關聯圖：hindsight 的圖是事實／實體圖（是否僅限實體圖未逐頁驗＝推論），不認 `parents`／`succeeds`；session 間擴展仍要本層做 |
| 回退成本 | 零（拔掉＝今天） | 使用面零，但重建要重付抽取 |

### 5.2 採用判準

1. **預設走 P。**
2. **H 只在有數字時才採用**：同一組探針、同一批凍結的合成資料，H 臂在 (a) 類（事實取回）答對題數**超過** P 臂（(b) 類只有 2 題、P 結構上做不了，只列參考，不單獨構成勝出），且差距大於同臂 run-to-run 變異（先量變異），且估的月成本不超過額度，且 (c) 類（虛構）不多於 P 臂——四條都成立才採用。**n 不足以估變異（例如 (a) 只有 6 題）→「不足以判定→維持現狀（不採 H）」**。任一不成立就留在 P，不是試用失敗。
3. **P 本身何時停**：P 臂在 (a) 類不多於 A1（現況 `agora show` 全能力）→ 整個記憶層沒有增量價值，停；P 在 (a) 類不多於 B0，同；(c) 類 P 答出具體內容多於 A0，同。**停整個記憶層只由這幾條觸發。**
4. **P 的圖層採用門檻**（關聯題 R-edge 組；數字為作者提議，待 PM／本人確認）。對同一批題做配對計算，**(i)(ii)(iii) 全成立才採用圖層**：
   - (i) P 對 B0：recall@5 差的配對 bootstrap 95% 下界 > 0，且點估計 ≥ 0.15（絕對值）；
   - (ii) P 的 precision@5 ≥ B0 的 precision@5 − 0.05（precision@5＝前 5 筆中屬同線者的比例，分母固定 5，不足 5 筆的空位算不中）；
   - (iii) P 對 A1：R-edge recall@5 差的配對 bootstrap 95% 下界 > 0（A1 在關聯題的得分＝現況 `text~=` 輸出前 5 筆，依日期，以題目句為查詢；若改為 agent 自主探索，recall 定義須在 T0b 凍結，PM 決定）。
   - **c 固定＝0.5**；判決只看凍結的 c。P 無 LLM、結果可重現，不確定性來自題目抽樣，區間因此用題目重抽。
   - R-edge 題數 < **30** → 「不足以判定→**圖層不採用**，只保留 FTS」（**不算停損**）；30 題是否湊得出題源屬待決，湊不出就維持不足以判定，不降門檻。
   - 判定力（推論，**不是量測**；`sim730` 合成模擬，假設：每題 4 個同線相關、各以 0.5 抽成 R-edge、B0 每項命中率 0.4、P 與 B0 相關 0.5、題目獨立；假設都沒驗）。每題 R-edge 項數固定 2、c＝1 時過閘機率：

     | n | δ=0 | δ=0.15 | δ=0.25 | δ=0.35 |
     |---|---|---|---|---|
     | 12 | 0.04 | 0.27 | 0.56 | 0.79 |
     | 20 | 0.03 | 0.38 | 0.79 | 0.95 |
     | 30 | 0.02 | 0.48 | 0.87 | 0.99 |
     | 40 | 0.01 | 0.57 | 0.92 | 0.99 |

     加 c（g＝0.5、n＝30）：c＝0.25→0.36、c＝0.5→0.90、c＝0.75→1.00。讀法：假陽性 n≥30 約 1～2%；δ≈0.15 約 0.4～0.5（點估計門檻本身造成）；閘門語意＝「在 c＝0.5 的測試設計下，有效效果約 ≥0.25 才大概率過」。**c 的敏感度表報告必附，不參與判決。**對 A1 的過閘機率與 precision@5 閘**未模擬**。
5. **限制（誠實）**：合成資料上通過只量 E2～E4 對**凍結形式清單**的拾取率與誤連，不能證明圖在真實資料上有用，只當必要條件；採用圖層另需一次經本人單次授權的真資料小驗（待決）。

### 5.3 試驗臂

- **A0** 下限（壓縮孿生、不得讀舊 session）；**A1** 現況全能力（允許 `agora show`＋`agora search text~=`）；**U** 上界。
- **B0**＝A0＋只有 FTS5（BM25）關鍵字，**種子排序與 P 相同**（B0 不是現況 `text~=`；現況併入 A1）；**P**＝A0＋`memrecall` FtsGraph；**H**＝A0＋Hindsight adapter。
- 隊員種類限定 claude／opencode；驗收報告須列各臂實際種類；沒覆蓋的標「未驗」，不外推。
- 主比較：P 對 A1 與 B0（圖有沒有用）；次比較：H 對 P。不得讀舊原文的強制手段沿用既有試驗規矩。

### 5.4 關聯題與凍結契約（T0a～T0d）

給 session X 的一句話，標準答案＝相關 session 的 ULID 集合。**標準答案與題目選取必須獨立於圖邊來源**（否則評分循環）。全部在產生內文**之前**凍結：

1. **主題線表**：產生器先寫「主題線」標籤表（thread id → session），同線＝相關；不由 E1～E4 或任何 regex 產生。
2. **R-edge 抽籤表**：對每個同線配對用固定亂數種子擲一次（機率 0.5），決定屬 R-edge（內文要帶線索）或 R-noedge（無線索對照：只有語意相近、不放線索，專屬 role 或不帶 role tag，E2 接不上）。劃分只看抽籤，不看 regex 能不能抓到。R-noedge 配對兩端內文與 E2 誘餌**不得含任何 E2～E4 可抓形式**；E4 誘餌不受此限。
3. **線索形式清單**：R-edge 要放的線索從凍結清單抽，含 E2～E4 沒設計去抓的形式（單獨 `#N`、「上次那張單」、不帶 repo 的 ticket）；清單由**不是 E2～E4 規則作者**的人定。抽籤為 R-edge、但 regex 抓不到的配對**照算 P 失分**（那正是量測）。
4. **誘餌**：每題至少各 2 個——**E2 誘餌**＝與目標共用一個專屬 role（該 role 只給這一組）、不同線，內文不得含 E3／E4 可抓形式；**E4 誘餌**＝內文必含與目標同一個 `<owner>/<repo>#<N>`、但不同線。
5. **同題同序**：P、B0、A1 用同一份凍結題表。
6. **順序固定 T0a→T0b→T0c→T0d，全部早於內文被任何臂使用：**
   - **T0a**（非 E2～E4 規則作者；此時 E2～E4 的 regex 尚不存在或不得被參考）凍結：主題線表；抽籤機率與種子；線索形式清單，每種標「設計上可抓／不可抓」（依**凍結的 E2～E4 規格文字**，不依 regex 實作；例：帶 repo 前綴的 ticket、`agora:<ULID>`＝可抓；單獨 `#N`、「上次那張單」＝不可抓）、各形式權重（相等）、樣本字串；單一數值 c＝Σ（權重×可抓標籤）。**可抓與不可抓形式數量相同、權重相等，所以 c 由建構恆為 0.5**；不得看過模擬表後為通過或不通過而改 c，要改只能以新版本、在 T0a 之前，理由須與模擬表無關。**role 與 created_at 配置**（凍結表的一部分）：(1) **不變式：同一個 role 的任兩個 session 不得屬於同一主題線**（所以 E2 只可能連到不同線的節點，不會把同線配對接起來）；(2) R-edge／R-noedge 的配對夥伴各用專屬 role 或不帶 role tag；(3) 目標與其 E2 誘餌共用一個 role，該 role 只給這一組；(4) 每個 session 的 `agora.created_at` 由種子預先指派並寫進表，產生器照寫，**不得依賴生成時間**。覆蓋換號（不同序號＝不同樹）與重用（同 id 接同一條鏈）。所有線索字串只能取自本清單的樣本字串集合。
   - **T0b**（E2～E4 規則作者；看不到也不得遷就語料）凍結：E3／E4 regex、E2 規則、圖參數（hops、衰減、`max_tokens`）、預產題數 N_pre（N_pre＝⌈30／(1−r̂)⌉×1.3，r̂ 由另一個種子的試產語料估，結果不進判決）、A1 關聯題得分定義、判決門檻。T0b **不能改** c、標籤、權重，只做驗證：由**第三方程序（不得是 E2～E4 作者）**用 regex 對每種形式的樣本字串機器比對，標「可抓」須全命中、「不可抓」須全不命中；**任何不一致＝清單作廢、回 T0a**。
   - **T0c（只執行一次）**：才產生內文與題表。語料與題表以 SHA-256 雜湊記入凍結表與報告；**禁止重抽整份語料、禁止改產生器參數後重跑**。唯一允許的重產是第 2 點命中時的**單篇**重產，每篇上限 3 次，超過則該配對（或誘餌）標「不可用」並自語料移除（不補抽；移除後某題 E2 誘餌不足 2 個則整題移除）。T0c 結束時**凍結「存活文件集合」**，被移除文件的雜湊列入「剔除清單」，之後不再被任何步驟讀取。判決用題數＝存活題全部（不挑選、不補抽），<30＝不足以判定。**稽核**：產生器須為確定性（固定種子），或把每次輸出雜湊寫 log；非作者稽核者以 log 對雜湊並核對重產次數；**無 log 又含非確定性（例如 LLM）的語料不得用於判決**。
   - **T0d（全語料檢查；第三方，不得是 E2～E4 作者；T0c 先於 T0d）**：只掃存活文件集合：(a) 產生器的線索 log（文件 id、形式、字串）——每個字串都在 T0a 樣本集合內，log 外的線索字串＝0；(b) 對全文跑 T0b regex 並與 log 對帳——「不可抓」形式被命中次數**目標 0**，log 未載的命中＝0；(b2) 對照凍結表核對 role／created_at 配置：同 role 任兩 session 不同線、每個 `agora.created_at` 與表一致，並報告 E2 鄰居中「非同線」比例（依不變式應 100%，診斷值不參與判決）；(c) 任一不為 0＝這份語料作廢、這個版本失敗，**不得單篇補救**，進入 T0d 後一律不得重產或剔除；要再試須回 T0a 用**新種子**開新版本，報告列累計嘗試版本數與每版結果；(d) 命中數寫進報告。**限制**：產生器若在 log 外手寫文字，只能靠 regex 對帳發現命中者，抓不到 regex 沒命中的隱性線索，由稽核者抽查，沒有機器保證。
   - **判決只對這份凍結表有效**；T0b 之後任何改動（regex、清單、種子、c、門檻）＝新版本、舊結果作廢。報告另列「可抓形式」「不可抓形式」兩個子群各自的 recall（診斷，不參與判決）。

**試驗階段決定表**（只能在凍結時決定；現在不定）：

| 項目 | 決定者 | 何時 |
|---|---|---|
| 形式清單內容、樣本字串、可抓／不可抓標記 | T0a 作者（PM 指派，非 E2～E4 作者） | T0a |
| role 與 created_at 具體配置 | T0a 作者 | T0a |
| N_pre、r̂ | PM | T0b（試產後） |
| A1 關聯題得分定義（預設：`text~=` 前 5 筆依日期） | PM | T0b |
| 第三方驗證者與稽核者 | PM 指派 | T0a 前 |
| 重產上限（3）、版本嘗試上限 | PM（本人可否決） | T0a 前 |

## 6. LLM 路徑（D；只留與實作有關的）

- **P 完全不碰 LGW、不碰金鑰。** 以下只在 H 啟動時才有實作意義。
- 白話（可轉本人）：記憶要「整理」成事實與關聯，就得有語言模型把對話讀懂；重開 session 的召回完全不經 Gateway（陳述：MLP 查碼）。Gateway 決定用哪把、能不能用，並給憑證（回的是環境變數 env，含金鑰與模型設定），不轉送補全、不記成本（只有 audit metadata、冷卻與用量窗口）。所以抽取要用 LLM 時，只能先拿 env、再自己直連供應商；政策閘只在「經 Gateway 拿」那一步套用（推論）。
- **O-L1（建議先做）**：不用 LLM（P）。無金鑰、無成本、與 LGW／sidecar 零介面；抽不出「事實」。
- **O-L2（H 的起手接法）**：索引器向 LGW `GET /v1/resolve` 拿 `{meta, env}` 後自己打供應商；自計量（C-D6）。
  - client 身分（陳述：LGW）：認證 off／warn／enforce，線上目前 off，連得到 4710 即可；日後 enforce 要名冊註冊並授權（`register-client` 在 worker 上不能跑，只能 PMO／本人）。索引器用 `lgw.client.Client`、**設計成可帶 signer**。
  - 灰區（LGW 12-12 答案；陳述）：索引器不是 agent，卻借 `agent=opencode`＋`provider=ollama-cloud` 取金鑰——技術上容許（resolve 不驗呼叫方）、不違反政策條文，但非設計意圖也不是閘；回的 env 只有金鑰與 provider／model 類變數，**沒有端點**，索引器自備 Ollama Cloud 位址；專屬標籤 `agent=indexer` 要改 Gateway，**現在不做**。
  - 真資料可用的訂閱只有 ollama-cloud，在隊員輪換鏈上、額度是**共用週額度**——抽取會搶隊員額度（R-10）。
  - 洩漏面：resolve 回的 env 就是供應商金鑰，**不落檔、不進 log、不進索引**；呼叫帶固定 ref（`^[A-Za-z0-9._-]{1,64}$`）方便 audit 對帳；直連撞額度須自己 `POST /v1/subscriptions/{id}/cooldown` 登記。LGW 的 privacy 閘需明確帶 `data=real`。
  - **本人待決（經 PMO）：程式直接拿 API 金鑰呼叫 Ollama Cloud 是否合其條款——未驗**；未決前 H 不得用真資料。
- **O-L3（sidecar 代取認證給非 aiagent 進程）：不採。** 是 sidecar 的 b 級改動、違反「憑證值只進子行程環境」（MLP 架構師陳述），並讓 audit principal／ref 混成 sidecar；若指 agora 套件本身，則違反本機優先寫入規矩（陳述：`openspec/specs/local-first-writes/spec.md:4`）。除非本人堅持。
- **O-L4（由 aiagent 當抽取者）**：沿用 `agora merge` 要約沉澱，沒有新的 LLM 路徑，額度與生命週期照現有管理；與 P 相容（要約進圖成為 E1 的子節點）。**約束：merge 產物不得帶 `role:` tag**（帶了會被下次重開召回當成同角色最新 session 接走，也會進 E2 鏈；R-12）。
- **C-D6（H 專用）**：索引器自己計量：每次抽取記錄回應帶的 token 用量，累加到本機狀態檔（0600、不放 `/tmp`）的當月累計；達**設定的月上限**→**停 ingest（ULID 標「因額度未索引」、`index_health` 標不完整）、不停 recall**；下月自動恢復；上限未設＝不做真抽取。水位條件（G-1）：**週額度水位不得影響輪換**——水位來源＝Gateway 的 `GET /v1/usage`（唯讀、不含金鑰；ollama-cloud 有 `remaining_percent`、`resets_at`），**讀不到或狀態 unknown 時 fail-safe：停 ingest（recall 照跑）**；水位低於門檻亦停；Claude 兩把用量抓取目前 upstream_error，不可當水位。測試：假回報用量，到限額後抽取不再被呼叫而 `memrecall` 仍回結果並標不完整。
- 閘門：G-1 每月索引成本上限由本人給（未給＝不進真資料）；G-2 真資料需本人單次授權（經 PMO）。S-5：hindsight 無法鎖定版本時 H 停（外部專案成熟度風險，陳述）。

## 7. 給實作的介面契約

每條可被測試驗證，寫成「輸入到輸出或錯誤」。下表的測試名稱由實作報告逐條對上。

| # | 契約 |
|---|---|
| C-1 | 輸入：`parents=[P1,P2]`、relation＝fork 的節點 X → 輸出：E1 邊 X→P1、X→P2（`derive`），`evidence` 帶 `parents` 的 `raw_md5` |
| C-2 | 輸入：同 `role:R` 的三個節點，(`created_at`,ULID) 排序為 a<b<c → 輸出：E2 邊 b→a、c→b，且**沒有** c→a |
| C-3 | 輸入：同 role 的 x、y，且 x、y 以無向 E1 路徑連通（路徑節點無 role tag 或同 role）→ 輸出：不產生 E2，記 `dropped:redundant`；若 x、y 之間的 E1 路徑經過帶**他 role** tag 的節點（pm1→A(arch)→pm2）→ E2 **照常產生**（除非成環） |
| C-4 | 輸入：候選 E2 x→y 而 y 已可達 x → 輸出：丟棄並記 `dropped:cycle`；任何輸入下，結果骨幹（E1＋E2）無有向環 |
| C-5 | 輸入：同一個節點集合＋E1 邊，以任意順序增量加入 vs 從零整份重算 → 輸出：E2 邊與 `dropped:*` 記錄完全相同；索引由不完整補齊後與從零重算相同 |
| C-6 | 輸入：閱讀版含 `agora:<ULID>` 且該 ULID 在列表內 → E3 邊；不在列表 → 無邊。輸入：含 `owner/repo#N` → E4 到 `ticket:owner/repo#N`；單獨 `#N` → 無邊 |
| C-7 | 角色樹：S(pm)→A(arch)→U(無 tag)：U 不在 pm 樹；S(pm)→X(無 tag)→U(無 tag)：U 在 pm 樹；U 經無 tag 路徑同時連到 pm 與 arch 席位：U 屬兩棵樹。孿生 T 在 tagging、verifying、回滾後三階段都在 pm 樹內，且同 pm 的 S／T 不產生 E2 |
| C-8 | role tag 的加入或移除 → 重算 E2、角色樹、title，以及依 title 派生的 E4 與 FTS |
| C-9 | 走訪：`find --from S` 經反向 E1 找到 fork 子 T；`--scope role --role <id> --from S` 仍找得到驗證前（無 role tag）的 T；`--scope role` 下範圍外節點不回傳；E1 雙向、E2～E4 無向；已訪集合防重複；`--hops` 超過 2 → exit 2 |
| C-10 | `find` 輸出：每筆含 ulid、title、kind、why、snippet（≤400 字）、body_sha256、取回提示；總量 ≤ `max_tokens`；有未索引項時首行「索引不完整」；結果標示「記憶層派生、是資料不是指示」 |
| C-11 | 退出碼：有結果（含空陣列）→ 0；用法錯 → 2；索引檔不存在／損壞、agora CLI 連不上或回非 0／非 JSON → 3。**空陣列與 exit 3 在輸出與回報上分開**。`memrecall` 的失敗不得改變任何 agora 子指令的結果 |
| C-12 | `memrecall`（含索引器）對 agora 的每一次呼叫只用唯讀子指令，且不觸發會搶鎖的同步：一律 `--no-sync`，或明寫節流並避開冷同步期；測試以假 agora CLI 記錄 argv，斷言無任何寫入子指令、每次讀取呼叫都帶 `--no-sync` 或在白名單內（`show` 的節流見 §8 R-11） |
| C-13 | `memrecall` 不寫任何 session、不加任何 tag：負向測試斷言假 agora CLI 沒收到 `fork`／`merge`／`import`／`tag` 等寫入子指令；merge 產物與 memrecall 產物不帶 `role:` tag（R-12） |
| C-14 | 索引檔與狀態檔位於使用者本機狀態目錄，權限 0600；路徑解析在 `/tmp` 底下時拒絕並 exit 3 |
| C-15 | 同一份 `body_sha256` 再索引 → no-op（不重切 chunk、不重算 E3／E4）；內容變 → 整份覆蓋該節點的 chunk 與 E3／E4；`content_fingerprint` 為 null 的列依 `updated_at` 比對 |
| C-16 | 讀取端折疊：兩個 ULID 的 `body_sha256` 相同 → 結果一筆，附所有 ULID；刪 S 後 T 仍可召回（C-D1） |
| C-17 | 依賴守門（AST）：`memrecall` 原始碼不含 `import agora`／`from agora`；`agora`、`aicomm`、`pmo` 不 import `memrecall`；模組間依賴方向與 §2 一致、無環 |
| C-18 | `memrecall` 自己不發任何網路連線：測試把 socket 連線關掉後，index／find 仍成功（agora CLI 以假替身） |
| C-D2～C-D5 | 見 §3.5；各自轉紅測試：失敗→標未索引且首行標不完整；列表讀取失敗→不標刪不硬刪；`missing_in_cloud` 標 `state:deleted` 並保留 30 天；憑證樣式命中整份不存、只記名稱與數量 |

## 8. 風險與未決

| # | 風險／約束 | 內容 |
|---|---|---|
| R-11 | agora 同步競爭 | sidecar 召回用 `--no-sync`，正因雲端同步曾逾 120 秒；冷同步／寫回期間 open 對補寫回回 503 `agora_warming`（陳述）。`memrecall` 與索引器的讀取不得觸發會搶鎖的同步（C-12）；`agora show` 在未知 id 時會整份同步，索引器須節流並避開冷同步期 |
| R-12 | role tag 污染召回 | 重開召回取 agora 回的第一個合格列、不比 workdir：任何帶 `role:<id>`、`updated_at` 較新的 session 會被下次重開接回；`memrecall` 與 merge 產物一律不得帶 `role:` tag（C-13） |
| R-13 | 索引檔位置與權限 | 不放 `/tmp`，0600；容器重建會清家目錄，索引可重建（C-14） |
| R-10 | H 的供應商成本與閘 | Gateway 沒有成本記帳與月額度；索引器自計量、觸頂停 ingest；真資料可用只有 ollama-cloud 且共用週額度，抽取會搶隊員額度；金鑰洩漏面；Ollama Cloud 條款未驗（§6） |
| R-14 | 索引器常駐 | 誰常駐索引器由映像的常駐／重啟機制決定，sidecar 不啟動它（依賴方向）；映像內 `memrecall`／索引器對 agora 一律 `--no-sync`，或明寫節流並避開冷同步期 |

**未決（要誰決定）**：
- 圖層採用門檻數字（c＝0.5、30 題、bootstrap 下界、點估計 0.15）、題數擴充、A1 的關聯題得分定義：PM／本人。
- 30 題題源是否湊得出：PM。
- 採用圖層是否要一次真資料小驗（本人單次授權）：本人經 PMO。
- 跨序號共享角色（D-3 (b)）：預設不做；本人要才定。
- 三個決定項（建議）：D-1 同意「可由 agora 完整重建的派生索引」（限期試用、可拔），D-5 E2～E4 不寫進 header，D-6 試用順序 P→（有數字再）H。
- Ollama Cloud 條款：本人（經 PMO），H 之前。
- worker 映像：`session-recall` 要進 agent 須改 MLP 映像（Dockerfile 只在建置時取 `angareion`、`aicomm` 兩個 skill，陳述）。**獨立 d 單（MLP）**，P 通過 §5.2 前不做；試驗期可由 PM 手動放置（未驗）。該 d 單驗收：映像內 `session-recall/SKILL.md` 存在、`memrecall --version` 與 `memrecall status` 在 claude／opencode 隊員內可跑（agy／codex 不保證）。
- harness（atelier）：長期角色引用 `session-recall`；改前先確認 PM／arch／PMO 各自的 agent 種類。

**仍未驗**：E3／E4 regex 的精確度與召回（沒拿任何真資料試）；FTS5 trigram chunk 索引的規模與延遲（SQLite 版本是否支援 trigram 也未驗）；「兩台機器各算一份結果相同」；`search --json` 沒有 `parents`（讀碼所見，未跑）；hindsight 的圖是否僅為實體圖；LGW client 身分的 enforce 後流程；codex／agy 的 skill 可見性；孿生成功切換段的 role 終態；**本單沒有跑任何程式、沒有量任何數字**（§5.2 的模擬是無真資料、有假設的推論）。

## 9. PR 切分（tasks）

排序由 PM 定；以下是邊界與依賴。每個 PR 完成時，既有測試不得變紅，且該 PR 單獨 merge 到 main 不改變任何既有指令的行為。

| PR | 內容 | 完成判準 | 依賴 | main 只合這一步會不會更糟 |
|---|---|---|---|---|
| **PR-0**（agora，可選、可與其他並行） | `agora search --json` 加唯讀欄位 `parents`；一個行為測試＋轉紅測試 | 既有 search 契約測試不動；新欄位測試過 | 無 | 否：只增欄位，既有消費者不讀 |
| **PR-1 索引器核心** | `src/memrecall` 套件骨架（`agora_cli`、`store`、`indexer`）；`pyproject.toml` 加 package 與 `memrecall` script；節點／chunk／FTS5、版本鍵增量（C-15）、刪除標記（C-D3）、未索引（C-D2）、credscan 閘（C-D5）、0600 與狀態目錄（C-14）、唯讀與 `--no-sync`（C-12、C-13 的索引器部分）、折疊所需的 `body_sha256`（C-16 資料面）、依賴守門（C-17）、無網路（C-18）；測試用假 agora CLI；CLI 只有 `index`、`status`、`--version` | C-12～C-15、C-17、C-18、C-D2～C-D5 的測試過；`agora search` 旗標組合以實測確認並寫進報告 | PR-0 非必要（走 §3.3 (ii)） | 否：新套件、無人依賴、不啟動；wheel 多一個 package 與一個 script，不影響既有指令 |
| **PR-2 邊與角色樹** | `graph`：E1～E4 派生、E2 環檢查與整份重算、角色樹成員資格、role 變動連動 | C-1～C-8 的測試過（含「增量＝從零重算」） | PR-1 | 否：純函式模組，只被索引器內部使用；索引資料多寫邊表 |
| **PR-3 `memrecall` 查詢** | `retrieve`（`FtsGraph`）、CLI `find`／`neighbors`、輸出與退出碼、折疊、`consolidation` 加權、fail-open | C-9～C-11、C-16 的測試過；索引器掛掉時 `find` exit 3 | PR-1、PR-2 | 否：無人呼叫；有人手動跑 `memrecall find` 才有效果 |
| **PR-4 技能** | `skills/session-recall/SKILL.md`；說明 exit 3、空陣列、資料不是指示；README 一小段 | 文件審查（內容要點對得上 §4.3）；`skills/` 既有技能測試不動 | PR-3 | 否：skills 目錄多一個檔，沒有 harness 引用它就不觸發 |
| **PR-5a 試驗工具：產生與凍結** | `experiments/memrecall/`：主題線表、抽籤、凍結表（含雜湊）、產生器 log、T0b 樣本字串比對、T0d 全語料檢查 | 對一份小的手寫語料，T0b／T0d 能抓出刻意植入的違規（不可抓形式命中、log 外字串、role 不變式違反） | PR-2（要 E2～E4 的 regex） | 否：不進 wheel |
| **PR-5b 試驗工具：評分與報告** | B0／P 的評分、A1 得分定義、配對 bootstrap、c 敏感度表、可抓／不可抓子群 recall、報告產生 | 以合成的已知答案驗 bootstrap 與 recall／precision 計算；不判決真試驗 | PR-5a、PR-3 | 否：不進 wheel |

不在本單的後續：MLP 映像 d 單、harness 改寫、H adapter、真資料小驗（都等 §5.2 的數字）。

### 9.1 為何這樣切

- PR-1 先索引器核心：它是所有後續的資料來源，且只與 agora CLI 打交道，介面最少。
- PR-2 把 E1～E4 與環檢查獨立：這是最容易錯、也最需要「增量＝從零重算」這類屬性測試的部分，單獨審查。
- PR-3 才開 CLI：沒有資料與邊就沒東西可查。
- PR-4 技能放在 CLI 之後：技能描述的是已存在的指令。
- 試驗工具不進 wheel、不進 `src/`，避免記憶層正式程式碼與合成語料產生器混在一起。

### 9.2 驗收對照

每個 PR 的實作報告逐條對到契約表（C-n → 測試名稱）；沒對上的寫「沒驗到」。

### 9.3 歸屬：`memrecall` 是否該留在 MyAiStorage 獨立套件

結論：**照原判斷，留在 MyAiStorage、獨立套件、不 import agora、只呼叫 CLI。**

- 理由：agora 是「session 的檔案與同步」，索引與檢索是派生層，生命週期、依賴（SQLite FTS5、日後可能的向量）與風險（索引壞了不可影響 agora）都不同；子行程邊界讓 agora 的 CLI 契約（#683 的 C-6～C-8、#722 的 exit code）成為唯一介面，agora 內部重構不會牽動它。與 `pmo`、`aicomm` 同類，部署一個 wheel。
- 反方意見（作者承認的代價）：(1) 子行程每次呼叫有啟動成本，且 `show` 在未知 id 時會同步，O(n) 次呼叫昂貴（所以 PR-0 值得做）；(2) credscan 與 `parents` 這類資料要繞 CLI 才拿得到，可能逼出 agora 的 CLI 小改（PR-0、credscan stdin）；(3) 重複存一份全文。
- 若 PR-1 實測發現子行程成本或資料缺口讓 P 無法達到可用的延遲，才重提「改為 agora 的子模組、直接讀它的索引」；那會改依賴方向與總圖，須先回報 PM 與 PMO，不自行改。
