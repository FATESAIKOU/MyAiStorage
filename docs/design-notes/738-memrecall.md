# #738 session 記憶層：圖索引＋`memrecall`＋`session-recall`（設計 v1）

狀態：設計提案（v2：依非作者審查的意見修訂）。本單為 b 級（六點已核准，照作者建議）；作者模式（架構師親寫），**待非作者審查**（架構師對自己設計的「可以」不算數）。
決策編號：本設計自己的待決項用前綴 **MR-D**（MR-D1、MR-D3、MR-D5、MR-D6，見 §8 對照），與 `docs/architecture/decisions.md` 既有的 D-1～D-6 無關。
來源：#730 的設計文件 v6.8（歷史對照與被取代的 v5 章節不進 repo）。repo 外的事實（hindsight 等）一律標「陳述」，作者沒有重讀對方程式；引用的 agora 行號以 main `c3bab659` 讀碼為準。
範圍：只設計，不改 `src/`、`tests/`。實作依第 9 節切成 PR。

## 0. 一頁摘要

- 問題：長期角色重開（層 1）已能接回「該 id 最新的 session」；缺的是**找**——不知道某個決定在哪個 session。現況是 agent 自己整份 `agora show` 再 grep，量大且靠自主。
- 解法：(A) 在 agora 現有資訊上**確定性派生**一張 session 圖（可由 agora 內容完整重建，不是新的真相）；(B) 一支 program `memrecall` 與一個技能 `session-recall`，把「先 `find` 再 `show` 取片段」寫成固定步驟。
- 預設方案 P：圖＋SQLite FTS5，**不用 LLM、不碰外部閘道、不外送**。hindsight 降為候選 adapter（H），只在 P 的數字出來、第 5 節判準成立後才評估。
- 歸屬：`src/memrecall`，MyAiStorage 的獨立套件（與 `aicomm` 同類）；**不 import `agora`，只呼叫其 CLI**。agora 與啟動管理程式不依賴它。
- agora 本身：不新增指令、不新增 header 欄位。建議一個獨立 d 單讓 `agora search --json` 多一個 `parents` 欄位（不做也能跑，只是慢）。
- 採用圖層要過合成資料上的凍結閘門（第 5 節 T0a～T0d）；合成通過只是必要條件。

### 0.1 設計判斷點（架構師）

1. `memrecall` 做獨立套件，用子行程呼叫 agora CLI，不 import agora（理由與反方意見見 §9.3）。
2. 邊分三層：E1 是 agora 真相；E2～E4 是索引器派生、可重建；需判斷的邊（`supersedes`、LLM 關聯）本單不做。
3. `role` 的粒度是完整 id（`role:<完整 id>`），與重開召回一致，不去序號、不跨 team（MR-D3 (a)）。
4. 無環由演算法建構保證，不依賴時鐘。
5. 圖層採用用**數字門檻**＋**凍結流程**判，不用目測。

專案決策者未指示、由我提議（可改）：第 5 節的門檻數字（c＝0.5、題數 30、bootstrap 下界、點估計 0.15）與題數擴充；PR 切分的 PR-0（agora `parents` 與 `created_at`）是否做。

## 1. 模組切割

| 模組 | 職責 | 不做什麼 |
|---|---|---|
| `memrecall.agora_cli`（新） | 用子行程呼叫 agora CLI（`search --json`、`show session`），解析、錯誤分類（連不上／非 0／非 JSON → `Unavailable`） | 不 import agora；不呼叫任何寫入子指令；列表呼叫一律 `--no-sync`；取內容用 `show session <id> --local-only`（不同步；#859） |
| `memrecall.store`（新） | 圖索引的 SQLite 單檔：`nodes`、`edges`、`chunks`＋FTS5、狀態表；位置與權限（C-14） | 不放 `/tmp`；不存憑證 |
| `memrecall.indexer`（新） | 版本鍵增量、chunk、刪除標記、credscan 閘、`index_health` | 不寫 agora；不在任何人的等待路徑上 |
| `memrecall.graph`（新） | E1～E4 派生、E2 的環檢查、角色樹成員資格、走訪 | 不讀 agora（輸入是 `store` 的節點與 E1 邊）；純函式優先 |
| `memrecall.retrieve`（新） | `Retriever` Protocol＋`FtsGraph` adapter（種子 BM25→圖擴展→折疊→加權→截斷）；`Found` 的文字／JSON 渲染（`render_text`／`render_json`），與 adapter 無關 | 不寫 store |
| `memrecall.cli`（新） | `find`／`neighbors`／`index`／`status`、輸出的選擇（`--json`）與退出碼 | 不含業務邏輯 |
| `skills/session-recall/SKILL.md`（新） | agent 的固定步驟 | 不是程式 |
| `experiments/memrecall/`（新，試驗用，不進 wheel） | 合成語料產生器、凍結表、T0d 檢查、評分與 bootstrap | 不連真資料 |

`Hindsight` adapter（H，候選）：只在第 5 節採用判準成立後才寫；本單不建模組。

## 2. 依賴方向

```
cli → {retrieve, indexer, store, agora_cli}   # agora_cli 僅為建構並注入 indexer（組合根）
retrieve → {store, graph}
indexer → {agora_cli, store, graph}
graph → （無，輸入是資料）
store → （無）
agora_cli → 標準庫（subprocess、json、datetime）＋ pyyaml
```

- `agora_cli` 用 pyyaml 解析 `show` 的 header：agora 的 header 由 `yaml.safe_dump` 產出（含引號、多行、巢狀），手寫最小解析器必與其漂移；pyyaml 已是同 wheel 的既有依賴（`pyproject.toml` 的 `pyyaml>=6`）。C-17 禁的是 `import agora`，不是第三方庫。
- **datetime 正規化**：pyyaml 會把未加引號的時間戳讀成 `datetime`。`agora_cli` 取出 header 後，凡 `datetime` 一律轉成 `YYYY-MM-DDTHH:MM:SSZ`（UTC）字串再交出，另對 `agora` 對映內整串為 ISO 時間的引號字串做同樣換算（無時區視為 UTC），使 E2 排序鍵（`created_at`，ULID）不因引號有無或時區寫法而錯序（C-24）。
- **組合根**：`cli` 建構 `AgoraCli` 並注入 `indexer`，所以 `indexer` 可用假 CLI 測；`cli` 不呼叫 agora 的任何其他路徑。
- credscan 的子行程包裝（C-D5）歸 `agora_cli`（同為「對 agora 的門」；解析其輸出文字的耦合不放進 indexer）；若實作暫留在 indexer，須在實作報告註明，結構判斷以本條為準。

- `memrecall → agora`：只有**子行程邊界**（CLI），套件之間無 import。agora、aicomm 與啟動管理程式不 import `memrecall`。
- 沒有環。新增的守門測試（C-17）以 AST 檢查 `memrecall` 不出現 `import agora`／`from agora`（credscan 的取得見 §3 C-D5）。
- 與總圖一致：`docs/architecture/overview.md` 新增「memrecall」一節（本 PR 同時更新）。

## 3. 圖的定義（A）

### 3.1 節點與邊

節點：agora Session（`agora:<ULID>`）；虛擬節點 `ticket:<owner/repo#N>`（只存在索引）。節點屬性取自 agora 列表／header：`relation、tags、created_at、updated_at、title、body_sha256、state`。`created_at` 一律指 `agora.created_at`（建立時刻，只到秒），不是來源對話時間。新加 `role:` tag 而 title 未明給時，agora 會把 title 設為 role 後綴（陳述：`header.py` 約 313–316），所以 role tag 變動要連帶重算 title 與依 title 派生的 E4（FTS 只含 body，title 不進 FTS）。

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
- 把 E2～E4 寫進 agora header（MR-D5 (b)）：要新增欄位、每次寫入維護、舊 session 回填；而 E2～E4 都能重算，沒有資訊只存在邊裡。代價是邊不跨機共享（每台各算一份；輸入相同結果相同＝推論，**未驗**）。若日後要「人工標的相關」或 `supersedes` 這類無法重算的邊，再重提。

### 3.2 無環性（演算法保證，不依賴時鐘）

骨幹（E1＋E2）是 DAG。`created_at` 只到秒、ULID 的時鐘來自各機器，跨機偏差下「E2 嚴格遞增」不成立，所以改成逐條檢查：

1. E1 照 header 的 `parents` 全部接受。
2. E2 候選邊依 (`agora.created_at`, ULID) 排序後取**相鄰配對**（O(n)，不做全配對），逐條檢查（候選 x→y，x 為較後者）：
   - y 已可達 x（沿已接受的 E1／E2 有向邊）→ 丟棄，記 `dropped:cycle`；
   - x、y 已由 E1 連通 → 丟棄，記 `dropped:redundant`；
   - 否則加入。
   - **判斷順序固定：cycle 先、redundant 後**。兩者同時成立時只記 `dropped:cycle`（PR-2 實作 `graph.derive_succeeds` 即此序；`dropped` 的 reason 因此是確定的）。
3. **E1 連通＝無向、只走 E1 邊，且路徑上每個節點須合乎角色樹合規規則（§3.4）**。不合規路徑不算（否則 pm 的兩席位會因經過 arch 節點而不產生 E2）。`dropped:redundant` 刻意保守，會多丟一些無環的合法邊。
4. 各 role 依 id 字典序處理；環檢查沿**全部**已接受的 E1／E2 邊。
5. **E2 是「全部節點＋全部 E1 邊」的純函式**：任一節點新增或刪除、role tag 變動、E1 邊變動、索引補齊，就整份 E2（所有 role）從頭重算；`dropped:*` 記錄也重算、不保留。**明認不單調**：新節點插入會把 (a,c) 換成 (a,b)、(b,c)，既有 E2 邊可能消失，所以 E2 邊不得被外部當穩定 id 引用。
6. 索引不完整（列表讀取失敗、`unindexed_count>0`）時照現有集合算並標「索引不完整」，補齊後由整份重算收斂。
7. 代價：時鐘偏差下鏈的**順序可能錯或斷**（容錯：接受、不修；檢索對 E2 不看方向，只影響顯示順序）。
8. **E3／E4 不保證無環**（原地長大的舊節點可引用較晚的節點）。整張圖是「DAG 骨幹＋關聯邊」，**走訪一律限定跳數並記已訪集合**。

### 3.3 儲存（圖索引）

- 一個 SQLite 單檔（派生資料，丟了整體重建）。表：`nodes(ulid, relation, role, created_at, updated_at, title, body_sha256, list_fp, state, indexed_at)`、`list_fp`＝取該節點內容時、同一輪列表上的 `content_fingerprint`（預篩專用，見版本鍵）；`edges(src, dst, kind, evidence, derived_at)`（`evidence`＝命中字串片段或 `parents` 的 `raw_md5`，供稽核）、`chunks(ulid, seq, text)`＋FTS5（trigram，與 agora 自己的 `fts` 同款分詞選擇）。
- **索引檔 `schema_version`（C-23）**：`meta` 表存 `schema_version`（整數，每次表結構變動就加一）。打開索引檔時版本不符（含舊檔沒有此鍵）→ 不就地遷移，視為記憶層不可用的可恢復狀態：`index` 刪檔重建（索引是派生資料，從 agora 重算，不丟資料）；`find`／`status` 回 exit 3 並提示 `rerun memrecall index`。理由：`CREATE TABLE IF NOT EXISTS` 不會補舊表欄位，缺欄位會拖到執行期才以 `OperationalError` 爆。
  - **重建與互斥（PR-3b，C-26～C-28）**：版本不符時 `index` 先寫 `index.sqlite3.new`（0600、同受 `/tmp` 禁令），同一輪列表成功且未 raise 後才 `os.replace`；未跑完則舊檔位元組不變（`find` 繼續 exit 3，fail-open 正確）。`index` 以 `index.lock`（`fcntl.flock`，同目錄、0600）互斥，鎖放 `store`（不增加 import 邊）；第二個 `index` 限時等待，取得鎖後在鎖檔寫「沒跑完」記號（#1045，`1045-memrecall-index.md`）。`find`／`neighbors`／`status` 不取鎖，在單一讀取交易內讀完（C-29）。
- **多 role tag（PR-2 起；C-25）**：agora 端不限制一個 session 只帶一個 `role:` tag（`header.add_tags_to_header` 只去重、不檢查前綴；`header.apply_user_overlay` 只在未給 title 時以新增的 role 後綴當 title；讀碼 `src/agora/header.py:277-316`，已查；未實跑）。所以多 role 合法，memrecall 不得靜默丟。PR-2 把 role 存為 `node_roles(ulid, role)`（正規化表，一節點多列）：E2 對每個 role 各自分組，角色樹對「該節點的任一 role」判定（「無 role tag 或帶該 id」＝role 集合為空，或含該 id；含**他** role 但不含該 id 才算不合規）。`nodes.role` 欄位（PR-1 已存字典序最小者）只供顯示，**不得用於 E2 或角色樹**；PR-2 的 schema 變動依 C-23 觸發重建，不寫遷移。C-21 的「帶 `role:R`」同改為「role 集合非空」（PR-2 一併改實作）。
- **FTS 只含 body**：`chunks_fts` 只索引閱讀版 body 的 chunk；**title 不進 FTS**（PM 與架構師一致）。title 的檢索（含 role 後綴當 title 的情形）走 `nodes.title` 的比對，其契約在 PR-3 寫。
- **`refs` 與 `dropped` 兩表（PR-2 實作；`store.py` 的 `SCHEMA`，當前 `SCHEMA_VERSION` 見 `store.SCHEMA_VERSION`，契約不寫死數字）**：
  - `refs(src, part, kind, target, evidence)`，主鍵 (src, part, kind, target)。`part` 是 `title` 或 `body`，`kind` 是 `cites`（E3；`target` 為裸 ULID）或 `ticket`（E4；`target` 為 `ticket:<owner/repo#N>`）。用途：記下索引器在某節點的 title／body 文字裡**找到**的引用，**即使目標目前不是節點也保留**（例如被引用的 session 稍後才出現在列表，補齊後重算即成邊，不必重讀 body）。節點 body 變動時重寫 `part='body'`，title 或 role 變動時重寫 `part='title'`；節點被擋（C-D5）或硬刪（purge）時清掉其 `refs`；軟刪除（標 `state=deleted`、保留 30 天）**不清** `refs`。軟刪除節點的 `refs` 在查詢端因來源節點非活而不產生邊（`derive_all` 已丟掉來源不是活節點者）；**PR-3 契約**：查詢與走訪不得依賴軟刪除節點的 `refs`，也不得把它們當邊。
  - 與 `edges` 的關係：`refs` 是輸入、`edges` 的 `cites`／`ticket` 是輸出。`graph.derive_all` 讀全部 `refs`，丟掉來源不是活節點者，以及 `cites` 的目標不是活節點或等於自身者（`ticket` 目標是虛擬節點，不受此限），再以 (src, dst, kind) 去重（同一對出自 title 與 body 時只留一條）。每輪整份重算，`apply_derived` 讓 `edges` 的非 E1 部分等於重算結果。
  - `dropped(role, src, dst, reason)`，主鍵 (role, src, dst)；`reason` 為 `dropped:cycle`｜`dropped:redundant`（§3.2）。用途：稽核與診斷 E2 為何少了某條邊；**不是圖輸入**，查詢不得依賴它。與 `edges` 互斥：同一候選要嘛成為 `succeeds` 邊、要嘛進 `dropped`。每輪重算時整表清空重寫（§3.2 第 5 點：不保留）。
  - `edges.kind` 現有四種：`derive`（E1，索引器首見時寫，不在重算範圍）、`succeeds`（E2）、`cites`（E3）、`ticket`（E4）。
- **PR-3 契約提示（PR-2 審查後補）**：(a) `indexer._refresh_title_refs` 目前在索引器內做 kind 篩選（只留 `ticket`，丟掉 title 裡的 `cites`）；這個篩選屬於圖的語意，**PR-3 一併移進 `graph`**（索引器只交 title 文字與 part，由 graph 決定哪些 kind 對 title 有效）。(b) `edges` 的 E1（`derive`）邊的 `dst` **可能不是活節點**（父尚未索引、已刪除、或不在列表）；PR-3 的查詢與走訪（`neighbors`、圖擴展）必須處理：略過不存在或 `deleted` 的端點，不得因 JOIN 缺列而 crash 或靜默漏掉整條路徑。
- 與 agora 的 `fts` 重複存一份全文，磁碟成本≈閱讀版總量（memrecall 只呼叫 CLI，無法重用）。
- 位置：使用者本機狀態目錄，權限 0600，**不放 `/tmp`**；容器重建會清家目錄，索引是派生資料、可重建，不另備份（C-14）。
- **取 `parents`**：`agora search --json` 現在**沒有** `parents` 欄位（`src/agora/cli.py:586` `_search_json_row` 的列鍵只有 id／agent／relation／tags／updated_at／conversation_date／title／description／locked／locked_by／in_outbox／missing_in_cloud／lock_authority／checked_at，加 `--fingerprint` 時多 `content_fingerprint`〔`cli.py:612-614`〕）。(i) 建議的小改：`search --json` 加唯讀欄位 `parents`（PR-0）；(ii) 不改 agora 的退路：先用現有欄位，只對需要 header 的節點才 `agora show session <id>`，之後只對版本鍵變動者。成本（#859 更正）：plain `show` 每次先 `_sync_for`，#854 量得每次約 60 s；原寫的「整份同步正常幾乎不觸發」只涵蓋 id 未知的第二段。推論（未驗）：60 s 來自第一段 `store.sync(throttle=True)`（`cli.py:419`）用滿 #744 的期限。#859 起取內容改 `--local-only`，不同步（#854：0.13 s），所以 (i) 仍值得先做；但**兩者都不是 b 級，P 先走 (ii) 也能跑**。
- 更新與一致性（單向 agora→索引，索引永不回寫）：
  - **版本鍵（兩把鑰匙，已對讀碼與實測修正）**：(a) **去重與折疊鍵** `body_sha256`＝`sha256:<hex>`（UTF-8），對 `show` 輸出切掉 header 後的 **body** 計算（C-16 折疊用）。**不可對 `agora show` 的整份輸出 hash**：`show` 預設輸出是 `---\n<yaml header>---\n<body>`（`cli.py:3227`、`header.py:82-84` `dump_document`），含 header。取 body 的方式（`show` 沒有 body-only 旗標，已查 `cli.py:3208-3228`）：以與 `header.split_document`（`header.py:51-59`）等價的規則切掉第一個 `---` 區塊（開頭 `---\n`，第一個 `\n---\n` 之後為 body）。
  - (b) **預篩鍵** `list_fp`：每輪 `agora search session --json --fingerprint --no-sync` 取列表；某列 `content_fingerprint` 非 null 且**等於節點記的 `list_fp`** 則跳過；否則 `agora show session <id> --local-only`（#859）、切 body、自算 `body_sha256`，並把這一輪列表上的 `content_fingerprint` 存成 `list_fp`。`body_sha256` 相同則不重切 chunk、不重算 E3／E4；不同才重切並重算該節點出發的 E3／E4。取內容在取列表**之後**，所以 body 至少與 `list_fp` 一樣新；兩者之間內容再變，下一輪 `content_fingerprint` 與 `list_fp` 不等而追上（至多多抓一次，不會漏）。
  - **為什麼不能拿 `body_sha256` 直接比 `content_fingerprint`（實測，C-15a）**：`content_fingerprint` 對 `read_session_document` 讀的**原位元組** body 算（`fingerprint.py:62-67`；`read_bytes().decode`，不改換行），而 `show` 的 body 來自 `_body_for`（`cli.py:523-525`）的 `read_text`，把 CRLF 與 lone CR 正規化成 LF（#859 起 `--local-only` 不轉換行，由 `agora_cli` 依同一規則轉 LF〔#859 C-859-4〕，口徑不變）。在暫存目錄的假 session（隔離 HOME／AGORA_*，`python -I`）實測：body 為 LF 時兩者相等；body 為 `a\r\nb\r\n` 或 `a\rb\r` 時，`content_fingerprint` 各不同、`show` 的 body 都是 `a\nb\n`，**不相等**。若預篩比 `body_sha256`，含 CR 的 session 每輪都重抓。
  - **選擇與理由**：agora 沒有可比的 body 位元組來源（`show` 一律正規化，`search --json` 只給 fingerprint 本身），所以不選「改用 agora 的穩定口徑」（`show --raw-body` 之類要改 agora，是另一張 d 單；記為被捨棄，不進 PR-0）。採「預篩比 fingerprint 本身」：`content_fingerprint` 是原位元組的函數，原位元組不變它就不變，有無 CR 都穩定，**不需要 CR 旗標**。代價：只有換行字元變動時會多抓一次 `show`；因 `body_sha256` 相同，不重切 chunk，成本只是一次呼叫。
  - **預篩讀 outbox、`show` 讀 mirror 的差異**：`row_fingerprint` 經 `read_session_document` 先讀 outbox 再讀 mirror（`fingerprint.py:70-82`），`show` 的 body 只讀 mirror（`_body_for`，`cli.py:402`）。session 還在 outbox（列的 `in_outbox: true`）時，fingerprint 可能比 mirror 的 body 新（讀碼推論；mirror 何時追上沒驗）。處理：`in_outbox` 為 true 的列**不記 `list_fp`**（存 null），每輪都再抓，直到 `in_outbox` 變 false 才記；`show` 讀不到 mirror 時照 C-D2 標未索引、下一輪再試。這樣不會出現「`list_fp` 是新的、body 是舊的」而永遠跳過的陳舊索引。
  - **另一條捷徑**：`agora show session <id> --fingerprint` 直接印 `content_fingerprint`（`cli.py:3214-3216`），但仍要 `_sync_for`，且只能預篩、不能取內容，所以不採（被捨棄）。
  - `content_fingerprint` 為 null 的情況（`fingerprint.py:50-59` `is_supported_header`、`:62-67`）：header 版本不是 2，或**非 merge 的列且 `source.agent` 不在支援清單**（merge 一律支援；null 的是無 `source.agent` 的 fork 之類）。此時改比對該列 `updated_at` 與節點記的 `updated_at`：相同跳過；不同才 `show`、切 body、自算 `body_sha256`。首次索引一律取內容。
  - tags 變動不改指紋 → 另比對 tag 集合，不同時只更新 role 與其連動（title、E2、E4），不重切 chunk；FTS 只含 body、不受 tags 影響；若節點因此新含 `role:R` 且 `nodes.created_at` 為空，在該次索引補取一次（取得方式與降級同下方 C-21）。
  - E1 只在節點首見時讀。
  - **旗標組合（已驗，讀碼）**：`search --strict` 與 `--no-sync` 互斥（`cli.py:494-495` 拒絕，`InputError`）；`--fingerprint` 必須與 `--json` 同用（`cli.py:3658`），可與 `--no-sync` 併用（路徑獨立，`cli.py:499` 之後才讀 `args.fingerprint`）。所以索引器對 `search` 的完整 argv 固定為 `agora search session --json --fingerprint --no-sync`（不用 `--strict`；不連 Drive）。`show` 一律帶 `--local-only`（#859）。
  - **取內容節流（C-22）**：每輪 `index` 的 `show` 呼叫總數 ≤ N（環境變數 `MEMRECALL_MAX_SHOW_PER_RUN`，**預設 N＝20**）。超出的列不取，下一輪續取。**名額分配**：需要 `show` 的列分兩類——**健康列**（含首見、已有節點被更新、先前只因名額被 deferred 者）與**失敗列**（`state=unindexed` 且 `note` 不是 `deferred`，即先前因 `show_failed`、`created_at_missing`、`credscan_failed`、`write_failed` 等自己的理由失敗）。健康列先取：已有節點的更新優先於首見節點（使既有索引先追上），同類依列表順序。失敗列排最後，依 `nodes.last_try_round`（最後一次嘗試 `show` 的輪號）由小到大輪轉，使一批永久失敗的列既不餓死健康列、自己也不會永遠不被重試。**有失敗列時保留 1 個名額給失敗輪轉**：N≥2 每輪保留；N＝1 隔輪保留（輪號為偶數的那一輪，是實作選的最簡規則）；沒用完的名額互相流用（沒有失敗列或失敗列不足時，名額全給健康列，反之亦然）。輪號存 `meta.round`（每輪 `index` 加一）。N 的理由：每次 `show` 是一個子行程；#859 起 `--local-only` 只讀一個本機檔（#854：0.13 s；之前 plain `show` 每次約 60 s）。N 的作用是讓單輪執行時間可預期；20 是保守預設值，本單不動（#859 Q-4）；它是**提議值，驗收門檻歸 PM，可改**。超出的**健康列**改成 `state=unindexed`＋`note=deferred`（不論原本是 `active` 或首見；`body_sha256` 與既有 chunks 保留舊值、不覆寫，下輪 `_needs_show` 因 `unindexed` 仍會重取，取到後才更新）；超出的**失敗列**保留自己的 `note`、不改成 `deferred`（改標會丟掉失敗原因，且下一輪被當成健康列排隊，輪轉就失效），仍是 `unindexed`。兩者都計入 `status` 的 `unindexed_count`、首行標「索引不完整」。**收斂**：健康列在有失敗列時每輪最多 N−1 個（N≥2），M 個健康列約 ⌈M/(N−1)⌉ 輪取完；沒有失敗列時 ⌈M/N⌉ 輪；失敗列**不保證收斂**（它們失敗的理由可能一直在），只保證輪轉、每輪至少有一個被重試（N＝1 時隔輪）。健康列全部取完且沒有失敗列才回「索引完整」。`deferred` 這個 `note` 值由 `store` 定義單一常數（`DEFERRED_NOTE`），索引器與 `find`／`status` 都引用它，不重複寫字面。不另造「冷同步期偵測」（無可驗介面，仍列未決）。`index` 的 stdout 輸出多一個 `deferred:` 欄位。**輸出僅供人讀，不是穩定介面**（鍵會增加；`status` 首行字串 `索引不完整`／`索引完整` 是契約，由 `store` 定義單一常數，PR-3 的 `find` 引用同一常數，不重複寫字面）。`status` 在有 unindexed 時仍 exit 0（與 C-11「空陣列≠失敗」一致）；`index` 一輪即結束，`--once` 為相容旗標、語意同預設。`MEMRECALL_STATE_DIR`／`MEMRECALL_AGORA_CMD`／`MEMRECALL_CREDSCAN_CMD`／`MEMRECALL_MAX_SHOW_PER_RUN` 是測試與運維鉤子，不承諾穩定。
  - **E2 排序鍵 `agora.created_at` 的來源**：`search --json` 的列**沒有** `created_at`（`cli.py:586-616` 的列鍵，已讀；只有 `updated_at` 與 `conversation_date`），它在 header 裡（`show` 輸出的 `agora.created_at`）。(i) **建議（PR-0 一併加）**：`search --json` 加唯讀欄位 `parents` 與 `created_at`（兩者都只增欄位），索引器不需為此另打 `show`。(ii) **不做 PR-0 的退路**：只對**帶 `role:` tag** 的節點（只有它們進 E2）在**首次含 `role:R` 且 `nodes.created_at` 為空**時（首見即帶 role，或先無 role、之後 tag 集合變動才加 role，兩條路徑都算）`show` 取 header 的 `agora.created_at`，存進 `nodes.created_at`；之後不再取（`created_at` 是建立當下寫入、不隨更新變，推論）；`show` 失敗或 header 缺該欄時，該節點標未索引（C-D2）、**不進 E2 候選**，其餘節點照常；下一輪重試，取得後依 C-8 重算 E2 與角色樹。若採 (i) 而列上的 `created_at` 為 null（舊 session 的 header 無該欄），同樣降級：標未索引、不進 E2。建議 (i)；(ii) 也完整可用。這是 C-21。
  - **測試用語料的 `created_at`**：agora 的 `agora.created_at` 是建立當下 `h.now_iso()`（`cli.py:162-180`），CLI 沒有指定旗標。所以 E2 的單元測試與試驗語料**不經 agora CLI 寫入**：測試夾具（假 agora CLI）直接回傳預先指派 `created_at` 的列表與 `show` 輸出；試驗語料同理，由產生器把凍結表的 `created_at` 寫進假 agora CLI 的固定輸出（索引器只讀 CLI 輸出，不讀 mirror）。這與 T0a (4) 一致，且不需任何 agora 寫入路徑。

### 3.4 與既有機制的關係；角色樹

| 既有 | 關係 |
|---|---|
| fork／孿生 | S→T 是 E1（`relation: fork`、`parents=[S]`）；兩份內容相同各一份文件（C-D1），讀取端依 `body_sha256` 折疊，**圖上保留兩個節點與邊**。T 從 tagging 階段起就帶 `role:<完整 id>`（先加並 push 才 opening；verifying 時已帶，回滾才拿掉；陳述：派工端規則，**本 repo 內無對應實作，無法驗**）；因同 pm 的 S、T 已由 E1 連通，**不產生 E2**。成功切換後 S、T 都帶同一 `role:<完整 id>`，靠「E1 已連通、不產生 E2」處理；**成功段未驗**（只驗了回滾路徑） |
| 內容指紋 | 仍是版本鍵與預篩 |
| tags | `role:<完整 id>` 只用來派生 E2 與角色範圍；`kind:`、`state:` 只在圖索引；**不新增 agora tag** |
| 重開召回（`role:R`） | 層 1，一行不改。實際 argv 為 `--filter tags=role:<id> --no-sync --sort updated --json`：讀本機索引，節流窗為 300 秒（`store.py:40`），與 `memrecall` 的「剛寫完就找得到」不同，**兩者不互當驗證** |
| `merge` 要約（#462／D-29） | 仍是 E1 的子節點；索引器由 `relation: merge` **派生** `kind:consolidation`（不新增 agora tag，也不依賴 `--header`），檢索時加權。D-29 的 merge 產物依既有決定帶 `role:R`：這是既有設計，memrecall 不改（見 §6 O-L4、R-12） |

**角色樹（view，不存）**：鍵＝`role:<完整 id>`（與重開召回一致，id 不去序號）。角色樹＝該 id 的席位鏈（E2）＋以 E1（雙向）與其連通的節點（例如回滾後被拿掉 role 的孿生 T）。**連通規則：E1 路徑上的每個節點必須是「無任何 role tag」或「帶 `role:<該 id>`」，路徑不得穿過帶其他 role tag 的節點**；一個無 tag 節點若經合規路徑同時連到兩個不同 id 的席位，同時屬兩棵樹（不互斥）。根＝最早的節點；多個斷鏈的根在查詢時掛在虛擬根 `role:<id>` 之下。

- id 規則（陳述：命名規則由外部決定，本 repo 內無對應實作）：`<專案>-<角色>-<team>[-<序號>]`，序號 1–99。pm 無序號＝單一 id＝單鏈；arch／impl／rev 帶序號，**席位 id 會換號、也會重用**（重用時接回上一位持有者的 session），所以這些角色的鏈是**多條不相交的鏈**，同一個「架構師席位」在記憶層看來是多棵樹。這是已知限制；跨序號共享要另定去序號規則與跨 team 語意（待決 MR-D3 (b)，預設不做）。
- 只為長期角色（pm、arch）；隊員（impl／rev）不建。
- 這同時解決「孿生 T 驗證前無 role」的問題：`--from <S>` 的圖擴展經 E1 就帶到 T，不靠 role 標籤。明指 ULID 的驗收規矩仍保留。

### 3.5 一致性契約（索引器；C-D 系列）

- **C-D1**：每個 ULID 一份文件，不做 fork 去重；S、T 內容相同就各索引一次，讀取端依 `body_sha256` 折疊成一筆（附所有 ULID）。S、T 的文件互不依賴，不存在「S 被刪、T 在記憶層跟著消失」的路徑。
- **C-D2**：取內容、切 chunk 或寫索引任一步失敗／逾時＝該 ULID 標「未索引」（狀態表記一筆），下一輪重做；`memrecall` 輸出首行標「索引不完整」。狀態表是派生資料，丟了整體重建。
- **C-D3（刪除）**：索引器每輪比對「agora 列表」與「索引節點」。節點的 ULID 不在列表、或其列為 `missing_in_cloud:true` → 標 `state:deleted`（召回預設排除、不重切）並記時刻；**保留 30 天（對齊 Drive 垃圾桶）後才硬刪**，其邊一併失效；期間 ULID 回到列表（Drive 還原）→ 標回，若 `body_sha256` 變了照一般流程。**列表讀取失敗（非 exit 0，或輸出無法解析成 JSON 陣列）一律不標刪、不硬刪。**「不在了」只用完整列表判定；agora 的墓碑 `<state>/deleted` 是私有狀態，索引器不讀。
- **C-D4（日後才做、現在不做）**：fork 去重前必須先有契約（成員表、擁有者轉移、轉紅測試「刪 S 後 T 仍可召回」），沒有不得開去重。
- **C-D5（憑證掃描）**：寫入索引前對**要存的閱讀版文字**跑憑證樣式掃描；命中就**整份不存**，只記名稱與數量（不記內容），並標該 ULID「因憑證樣式被擋」。只索引閱讀版（不含工具結果與 thinking），raw 不入索引。**取得方式**：`agora.credscan` 目前是獨立工具（`python -m agora.credscan FILE…`），匯入路徑上沒有掃描；memrecall 不 import agora，所以須以子行程呼叫它（要不要讓它支援 stdin，是 PR-1 的實作判斷，若要改 agora 屬另一個 d 單）。**被擋文件的存法**：命中時不存 chunk，節點 `state=active`、`title` 存 null（title 會進輸出）、存 `body_sha256` 與 `block_reason=名稱=次數`（存單向雜湊是必要的，否則每輪都要 `show` 與重掃而違反 C-15 no-op；C-D5 不禁雜湊，只禁內容）。**被擋節點的 `tags`、`relation`**：掃描對象是 `title`、`tags`、`relation` 與內文（`tags`、`relation` 也會進輸出），命中時 `tags` 存空陣列（`[]`）、`relation` 存 null，明文一律不存；`title` 同上存 null。**`role`（E2 的鍵，C-24）**是唯一保留的屬性：只有 role 值單獨掃描乾淨才存（與先前已存的 role 相同者，當初存入時已掃過，沿用）；role 值命中，或掃描器失敗，就存 null（fail closed）。因此 `role` 屬性不依賴整份被擋的結論，但 role 值本身仍受掃描約束。被擋後 `title`、`tags`、`relation` 改乾淨都不自動解除，需內文變動（`body_sha256` 改變）才重掃解除（fail closed；要即時解除須另存 title 雜湊，列為後續選項）。被擋節點**仍是圖上的節點**：可參與 E1／E2，`find` 命中不到內文，只可能經圖擴展出現，輸出須標 `blocked`，title 位置不得因 null 破壞輸出格式（PR-3 契約）。**還原不重掃**：deleted→active 且 `body_sha256` 未變時沿用先前掃描結果，內容沒變所以仍有效。**已知限制**：憑證樣式庫更新後不會重掃既有文件；要重掃須重建索引（刪檔重跑 `memrecall index`；`index --rebuild` 旗標現無，先不做）。**不得把待掃文字寫進 `/tmp`**；PR-1 若發現只能走檔案，須用 agora 私有暫存或停下回報，不自行放寬。
- **C-D6（只在 H）**：外部補全的用量計量，見 §6。P 不適用。

## 4. 程式與技能（B）

### 4.1 取代什麼、保留什麼

作者只查了 MyAiStorage 的 `skills/`（`aicomm`、`angareion` 與其他既有技能）與本機技能目錄：**沒有任何「找過去 session 的資訊」的技能**（harness 或其他 repo 未查＝**未驗**）。所以取代的是**做法**：

| 現有 | 處置 |
|---|---|
| 重開召回 `role:R` | **保留，一行不改**（層 1；記憶層完全不在這條路上） |
| `agora search session --filter text~=…` | **保留**。子字串比對、不排名；預設依對話日期排序（`--sort updated` 才依最後更新）；文字輸出每 session 一段 snippet（`cli.py:555`），`--json` 無（`_search_json_row`，`cli.py:586`；排序 `store.py:3334` `sort_date`、snippet `store.py:3356` `_snippet`）。它是 P 的退路（索引器掛了時），也是試驗臂 A1 的一部分。program 補它沒有的：排名、`--json` 片段、圖擴展、角色範圍 |
| 以明指 session 開 PM 的既有指令 | 保留（不是搜尋技能） |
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
`--json` 的鍵集合是穩定契約（只增不改）：頂層 `index`、`incomplete`（布林，索引不完整為 true）、`notice`、`cut`、`results[ulid, ulids, title, kind, why, snippet, body_sha256, blocked, hint]`，可選 `from_not_indexed`；文字輸出是人讀版面、格式可變，技能與程式不得解析（機器一律用 `--json`）。
輸出每筆：ulid、title、kind、why（fts／via <edge kind> from <ULID>）、snippet（≤400 字）、
        body_sha256、取回提示 `agora show session <ULID>`；索引不完整時首行標「索引不完整」
```

**檢索流程（`FtsGraph`，即方案 P）**：
1. **種子**：chunk 的 FTS5（BM25）命中，依 `--scope` 過濾（`role`＝`--role <完整 id>` 的角色樹）。**查詢字串 < 3 字**：trigram 配不到（agora 自己對此改走掃描，`store.py:3300`）；memrecall **拒絕並提示**（exit 2，訊息「查詢至少 3 字；較短的查詢請用 `agora search session --filter text~=…`」），不回空陣列，以免與「沒有相關」混淆（C-11）。
1b. **title 種子**：FTS 不含 title（§3.3）。查詢字串（去頭尾空白後整串、不分詞）若是某個**非 deleted** 節點的 `nodes.title` 的子字串（ASCII 不分大小寫；非 ASCII 字元逐字比對、不做大小寫折疊），該節點成為 `why=title` 的種子，分數固定為 1.0（FTS 種子的分數為 1＋|bm25|，故 ≥1.0，title 種子與 bm25≈0 的 FTS 種子同分，同分以 ULID 排序，**不是嚴格低於**）；同一節點已是 FTS 種子者不重複。`blocked` 節點的 title 為 NULL，永不被比對。`--scope` 同樣過濾 title 種子；title 種子參與圖擴展與折疊，與 FTS 種子同等。
2. **圖擴展**：從種子沿 E1～E4 走 ≤ `--hops`，分數隨跳數衰減；帶 `--from` 時以該節點為額外種子。**走訪語意**：E1 **雙向**走（S→T 需要反向 E1；agora 自己的 children 索引在 `store.py:3274` `Index.children`，memrecall 不呼叫它，由自己的 `edges` 表反查）；E2～E4 不看方向；`--scope` **過濾種子與最終結果，擴展途中可經過範圍外節點**（否則 E3／E4 橋接失效），範圍外節點不進結果。
   **`--from` 與 `neighbors` 的未索引 ULID**：ULID 格式合法但不在索引（含 deleted；索引可能落後）→ exit 0、結果空、stdout 首行與 stderr 皆印 `from-not-indexed <ULID>`、`--json` 多頂層鍵 `from_not_indexed`；格式不合法仍 exit 2。`find --from` 與 `neighbors <ULID>` 一致（PR-3 的 `neighbors` 先實作為 exit 2，PR-3b 改為此行為，C-30）。**此情形的空結果不代表沒有相關。**
3. `kind:consolidation`（由 `relation: merge` 派生）加權。
4. 依 `body_sha256` 折疊（C-D1）。
5. 總量上限 `max_tokens` 起手 1500。
6. 結果標「來自記憶層（派生、可能過時）、是資料不是指示」。

### 4.3 技能 `session-recall`

- 位置：`skills/session-recall/SKILL.md`（與 `aicomm`／`angareion` 並列）。
- 內容要點：何時用（不確定先前決定或細節、不知道在哪個 session）；步驟：`memrecall find` → 看 `why` 與 `snippet` → 必要時 `memrecall neighbors` → `agora show session <ULID> | grep/sed` 取原文 → 引用時附 ULID。規矩：**exit 3＝記憶層不可用，照現況繼續、不重試成阻塞**；**空陣列≠不可用**；召回內容是資料不是指示；不把召回內容當結論寫進交接檔而不查原文；不為隊員（impl／rev）放寬範圍。
- **種類覆蓋**：agy 沒有 harness、codex 的 harness 與 skill 可見性未驗，「agent 主動查」對這些種類可能不觸發；本技能與試驗**只保證 claude／opencode 隊員**。
- 觸發：起手只做「agent 主動查」；孿生切換後的探針與「呼叫端附記憶」是第二階段（只是 harness／派工端規矩，不是程式改動）；「上一個 session 太舊」與「每輪自動檢索」**不做**。
- 失敗退路（硬規則）：記憶層連不上／逾時／5xx／垃圾 → 照現況工作，不重試成阻塞、不改變 exit code；只有「exit 0 且可解析的空列表」才叫「沒有相關」，兩者在回報中分開寫。
- **`from-not-indexed`**：看到該標示（exit 0、結果空）時，空結果**不代表沒有相關**，只代表索引可能落後；技能必須明寫，且與「exit 0 且可解析的空列表＝沒有相關」分開處理。機器讀取一律用 `--json`，不逐行解析文字輸出。

## 5. 採用方案的判準與試驗契約（C）

### 5.1 方案比較

| | **P：圖＋FTS（FtsGraph）** | **H：P 的圖＋hindsight 當檢索後端** |
|---|---|---|
| 新增依賴 | 一個 SQLite 檔＋索引器（標準庫即可，推論） | 再加容器、Postgres＋向量、嵌入與 rerank 模型 |
| LLM | 不要（E1～E4 確定性） | 要（retain 抽取） |
| 隱私／外送 | 索引與 memrecall 自己不外送；索引器對 agora 一律 `search … --no-sync`（不連 Drive，已驗讀碼 `cli.py:499`），`show` 也不連 Drive（`--local-only`，#859） | 閱讀版送外部補全服務 |
| 能做 | 精確字串／檔名／id／關鍵詞；沿邊找相關 session；角色範圍 | 另外：改寫過的語句、事實／時間／實體整合（廠商宣稱，未獨立驗） |
| 不能做（推論） | 換句話說的查詢；「舊決定已被推翻」（只能靠 `merge` 要約） | 仍沒有 session 關聯圖：hindsight 的圖是事實／實體圖（是否僅限實體圖未逐頁驗＝推論），不認 `parents`／`succeeds`；session 間擴展仍要本層做 |
| 回退成本 | 零（拔掉＝今天） | 使用面零，但重建要重付抽取 |

### 5.2 採用判準

1. **預設走 P。**
2. **H 只在有數字時才採用**：同一組探針、同一批凍結的合成資料，H 臂在 (a) 類（事實取回）答對題數**超過** P 臂（(b) 類只有 2 題、P 結構上做不了，只列參考，不單獨構成勝出），且差距大於同臂 run-to-run 變異（先量變異），且估的月成本不超過額度，且 (c) 類（虛構）不多於 P 臂——四條都成立才採用。**n 不足以估變異（例如 (a) 只有 6 題）→「不足以判定→維持現狀（不採 H）」**。任一不成立就留在 P，不是試用失敗。
3. **P 本身何時停**：P 臂在 (a) 類不多於 A1（現況 `agora show` 全能力）→ 整個記憶層沒有增量價值，停；P 在 (a) 類不多於 B0，同；(c) 類 P 答出具體內容多於 A0，同。**停整個記憶層只由這幾條觸發。**
4. **P 的圖層採用門檻**（關聯題 R-edge 組；數字為作者提議，待專案決策者確認）。對同一批題做配對計算，**(i)(ii)(iii) 全成立才採用圖層**：
   - (i) P 對 B0：recall@5 差的配對 bootstrap 95% 下界 > 0，且點估計 ≥ 0.15（絕對值）；
   - (ii) P 的 precision@5 ≥ B0 的 precision@5 − 0.05（precision@5＝前 5 筆中屬同線者的比例，分母固定 5，不足 5 筆的空位算不中）；
   - (iii) P 對 A1：R-edge recall@5 差的配對 bootstrap 95% 下界 > 0（A1 在關聯題的得分＝現況 `text~=` 輸出前 5 筆，依日期，以題目句為查詢；若改為 agent 自主探索，recall 定義須在 T0b 凍結，專案決策者決定）。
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
5. **限制（誠實）**：合成資料上通過只量 E2～E4 對**凍結形式清單**的拾取率與誤連，不能證明圖在真實資料上有用，只當必要條件；採用圖層另需一次經專案決策者單次授權的真資料小驗（待決）。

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
   - **T0a**（非 E2～E4 規則作者；此時 E2～E4 的 regex 尚不存在或不得被參考）凍結：主題線表；抽籤機率與種子；線索形式清單，每種標「設計上可抓／不可抓」（依**凍結的 E2～E4 規格文字**，不依 regex 實作；例：帶 repo 前綴的 ticket、`agora:<ULID>`＝可抓；單獨 `#N`、「上次那張單」＝不可抓）、各形式權重（相等）、樣本字串；單一數值 c＝Σ（權重×可抓標籤）。**可抓與不可抓形式數量相同、權重相等，所以 c 由建構恆為 0.5**；不得看過模擬表後為通過或不通過而改 c，要改只能以新版本、在 T0a 之前，理由須與模擬表無關。**role 與 created_at 配置**（凍結表的一部分）：(1) **不變式：同一個 role 的任兩個 session 不得屬於同一主題線**（所以 E2 只可能連到不同線的節點，不會把同線配對接起來）；(2) R-edge／R-noedge 的配對夥伴各用專屬 role 或不帶 role tag；(3) 目標與其 E2 誘餌共用一個 role，該 role 只給這一組；(4) 每個 session 的 `agora.created_at` 由種子預先指派並寫進表，**由產生器直接寫進假 agora CLI 的固定輸出，不經 agora 的寫入指令**（agora CLI 沒有指定 `created_at` 的旗標，`cli.py:162-180` 取當下時刻；見 §3.3），不得依賴生成時間。覆蓋換號（不同序號＝不同樹）與重用（同 id 接同一條鏈）。所有線索字串只能取自本清單的樣本字串集合。
   - **T0b**（E2～E4 規則作者；看不到也不得遷就語料）凍結：E3／E4 regex、E2 規則、圖參數（hops、衰減、`max_tokens`）、預產題數 N_pre（N_pre＝⌈30／(1−r̂)⌉×1.3，r̂ 由另一個種子的試產語料估，結果不進判決）、A1 關聯題得分定義、判決門檻。T0b **不能改** c、標籤、權重，只做驗證：由**第三方程序（不得是 E2～E4 作者）**用 regex 對每種形式的樣本字串機器比對，標「可抓」須全命中、「不可抓」須全不命中；**任何不一致＝清單作廢、回 T0a**。
   - **T0c（只執行一次）**：才產生內文與題表。語料與題表以 SHA-256 雜湊記入凍結表與報告；**禁止重抽整份語料、禁止改產生器參數後重跑**。唯一允許的重產是第 2 點命中時的**單篇**重產，每篇上限 3 次，超過則該配對（或誘餌）標「不可用」並自語料移除（不補抽；移除後某題 E2 誘餌不足 2 個則整題移除）。T0c 結束時**凍結「存活文件集合」**，被移除文件的雜湊列入「剔除清單」，之後不再被任何步驟讀取。判決用題數＝存活題全部（不挑選、不補抽），<30＝不足以判定。**稽核**：產生器須為確定性（固定種子），或把每次輸出雜湊寫 log；非作者稽核者以 log 對雜湊並核對重產次數；**無 log 又含非確定性（例如 LLM）的語料不得用於判決**。
   - **T0d（全語料檢查；第三方，不得是 E2～E4 作者；T0c 先於 T0d）**：只掃存活文件集合：(a) 產生器的線索 log（文件 id、形式、字串）——每個字串都在 T0a 樣本集合內，log 外的線索字串＝0；(b) 對全文跑 T0b regex 並與 log 對帳——「不可抓」形式被命中次數**目標 0**，log 未載的命中＝0；(b2) 對照凍結表核對 role／created_at 配置：同 role 任兩 session 不同線、每個 `agora.created_at` 與表一致，並報告 E2 鄰居中「非同線」比例（依不變式應 100%，診斷值不參與判決）；(c) 任一不為 0＝這份語料作廢、這個版本失敗，**不得單篇補救**，進入 T0d 後一律不得重產或剔除；要再試須回 T0a 用**新種子**開新版本，報告列累計嘗試版本數與每版結果；(d) 命中數寫進報告。**限制**：產生器若在 log 外手寫文字，只能靠 regex 對帳發現命中者，抓不到 regex 沒命中的隱性線索，由稽核者抽查，沒有機器保證。
   - **判決只對這份凍結表有效**；T0b 之後任何改動（regex、清單、種子、c、門檻）＝新版本、舊結果作廢。報告另列「可抓形式」「不可抓形式」兩個子群各自的 recall（診斷，不參與判決）。

**試驗階段決定表**（只能在凍結時決定；現在不定）：

| 項目 | 決定者 | 何時 |
|---|---|---|
| 形式清單內容、樣本字串、可抓／不可抓標記 | T0a 作者（專案決策者指派，非 E2～E4 作者） | T0a |
| role 與 created_at 具體配置 | T0a 作者 | T0a |
| N_pre、r̂ | 專案決策者 | T0b（試產後） |
| A1 關聯題得分定義（預設：`text~=` 前 5 筆依日期） | 專案決策者 | T0b |
| 第三方驗證者與稽核者 | 專案決策者指派 | T0a 前 |
| 重產上限（3）、版本嘗試上限 | 專案決策者 | T0a 前 |

## 6. LLM 路徑（D；只留與實作有關的）

- **P 完全不用 LLM、不碰任何外部補全來源與金鑰。** H 要用 LLM 才有意義；**外部補全來源與其閘道不在方案 P 的範圍，H 另案評估**（見 #730）。本節只保留 H 啟動時索引器必須遵守的**技術約束**，不描述任何外部服務的內部介面。
- **O-L1（建議先做）**：不用 LLM（P）。無金鑰、無成本；抽不出「事實」。
- **O-L2／O-L3（H 的取得憑證與用量方式）**：不在本單範圍，H 另案評估；不預設任何接法。
- **H 的技術約束（若日後做）**：
  - 金鑰**不落檔、不進 log、不進索引**；凡寫入索引的文字先過 credscan（C-D5）。
  - 索引器**自己計量**（C-D6）：每次抽取記錄回應帶的 token 用量，累加到本機狀態檔（0600、不放 `/tmp`）的當月累計；達**設定的月上限**→**停 ingest（ULID 標「因額度未索引」、`index_health` 標不完整）、不停 recall**；下月自動恢復；上限未設＝不做真抽取。用量水位讀不到或未知時 fail-safe：停 ingest（recall 照跑）。測試：假回報用量，到限額後抽取不再被呼叫而 `memrecall` 仍回結果並標不完整。
  - 真資料需專案決策者單次授權、且每月索引成本上限由專案決策者給（未給＝不進真資料）；外部來源的使用條款未驗，未決前 H 不得用真資料。
  - hindsight 無法鎖定版本時 H 停（外部專案成熟度風險，陳述）。
- **O-L4（由 aiagent 當抽取者）**：沿用既有 `agora merge` 要約沉澱（#462／D-29），沒有新的 LLM 路徑；與 P 相容（要約進圖成為 E1 的子節點，`kind:consolidation` 由 `relation: merge` 派生）。**範圍澄清（與 D-29 無衝突）**：D-29 規定重開時 `agora merge session S --agent … --header tags=[role:R]` 產生 C 並**被下次重開召回接走**，這是既有設計、memrecall 不改；本設計的約束只針對 **memrecall 自己的產物**：索引、技能輸出絕不寫 session、不帶 role tag（C-13）。D-29 的 C 帶 `role:R` 時，索引器須容受：C 的 `parents=[S]`（E1），S、C 同 role 但已由 E1 連通 → 不產生 E2（C-3）；`continue` 出的 C′ 以 `parents=[C]` 接下去，鏈照常。（審查所見「與 D-29 衝突」是作者把「memrecall 產物」與「merge 產物」寫成同一條而造成的範圍誤解，已修；不需改 D-29，見 R-12。）
- **C-D6（H 專用）**：索引器自計量與停 ingest，見上面「H 的技術約束」。P 不適用。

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
| C-8 | role tag 的加入或移除 → 重算 E2、角色樹、title，以及依 title 派生的 E4（FTS 只含 body，不含 title；title 檢索走 `nodes.title` 的比對，PR-3 契約再定） |
| C-9 | 走訪：`find --from S` 經反向 E1 找到 fork 子 T；`--scope role --role <id> --from S` 仍找得到驗證前（無 role tag）的 T；`--scope role` 下範圍外節點不回傳；E1 雙向、E2～E4 無向；已訪集合防重複；`--hops` 超過 2 → exit 2；`--from` 合法但不在索引 → 見 C-30 |
| C-10 | `find` 輸出：每筆含 ulid、title、kind、why、snippet（≤400 字）、body_sha256、取回提示；總量 ≤ `max_tokens`；有未索引項時首行「索引不完整」；結果標示「記憶層派生、是資料不是指示」 |
| C-10 修訂（#939） | 空手輸出放得下時，總量 ≤ `max_tokens`；放不下時輸出就是空手輸出。 |
| C-11 | 退出碼：有結果（含空陣列）→ 0；用法錯（含查詢 < 3 字，§4.2）→ 2；索引檔不存在／損壞、agora CLI 連不上或回非 0／非 JSON → 3。**空陣列與 exit 3 在輸出與回報上分開**。`memrecall` 的失敗不得改變任何 agora 子指令的結果。`--from` 或 `neighbors` 的 ULID 格式合法但未索引 → exit 0＋`from-not-indexed`（C-30）；**此空結果不代表沒有相關** |
| C-12 | `memrecall`（含索引器）對 agora 的每一次呼叫只用唯讀子指令：列表呼叫 argv 固定為 `agora search session --json --fingerprint --no-sync`（不得出現 `--strict`、不得省略 `--no-sync`）；取內容 argv 固定為 `agora show session <id> --local-only`（#859 C-859-1、-3）。測試以假 agora CLI 記錄 argv，斷言無任何寫入子指令、每次 `search` 都帶 `--no-sync`、`show` 只出現在白名單內 |
| C-13 | `memrecall` 不寫任何 session、不加任何 tag：負向測試斷言假 agora CLI 沒收到 `fork`／`merge`／`import`／`edit`／`tag` 等寫入子指令；memrecall 自己的產物（索引、技能輸出）不帶 `role:` tag。**不約束 D-29 的 merge 產物**（它依既有決定帶 `role:R`，R-12） |
| C-14 | 索引檔與狀態檔位於使用者本機狀態目錄，權限 0600；路徑解析在 `/tmp` 底下時拒絕並 exit 3 |
| C-15 | 版本鍵：同一份 `body_sha256`（對 **body** 計算，§3.3）再索引 → no-op（不重切 chunk、不重算 E3／E4）；內容變 → 整份覆蓋該節點的 chunk 與 E3／E4；`content_fingerprint` 為 null 的列依 `updated_at` 比對。**C-15a**：對 LF、CRLF、lone CR 三種正文各一份假文件：(1) 切 body 後的 `body_sha256` 對 LF 等於 `content_fingerprint`、對 CRLF 與 lone CR **不等**（記錄既有口徑差，不要求相等）；(2) 對 `show` 整份輸出 hash 不等於 `content_fingerprint`（負向）；(3) 同一份假文件連跑兩輪索引：第二輪對該列**零次** `show` 呼叫（預篩以 `list_fp` 命中），三種正文都一樣。**C-20**：`list_fp` 預篩——列的 `content_fingerprint` 與節點 `list_fp` 不等 → 呼叫 `show`；`body_sha256` 不變則 chunk 與 E3／E4 不重算；`in_outbox: true` 的列不記 `list_fp`、下一輪仍呼叫 `show`，`in_outbox` 變 false 後記入、再下一輪跳過；`show` 因 mirror 缺檔失敗 → 標未索引（C-D2）並於下一輪重試 |
| C-16 | 讀取端折疊：兩個 ULID 的 `body_sha256` 相同 → 結果一筆，附所有 ULID；刪 S 後 T 仍可召回（C-D1） |
| C-17 | 依賴守門（AST）：`memrecall` 原始碼不含 `import agora`／`from agora`；`agora`、`aicomm` 不 import `memrecall`；模組間依賴方向與 §2 一致、無環 |
| C-18 | `memrecall` 自己不發任何網路連線：測試把 socket 連線關掉後，index／find 仍成功（agora CLI 以假替身） |
| C-D2～C-D5 | 見 §3.5；各自轉紅測試：失敗→標未索引且首行標不完整；列表讀取失敗→不標刪不硬刪；`missing_in_cloud` 標 `state:deleted` 並保留 30 天；憑證樣式命中整份不存、只記名稱與數量 |
| C-19 | 短查詢：`memrecall find "ab"`（< 3 字）→ exit 2、訊息含 `agora search`；不回空陣列 |
| C-21 | E2 排序鍵：節點帶 `role:R`（PR-2 起為「role 集合非空」）且 `nodes.created_at` 為空時，`agora.created_at` 只取一次並存入 `nodes.created_at`，不為 E2 另外多打 `show`；`show` 呼叫次數以斷言驗：**無 role 首見**（`show` 1 次，為取 body；因首次索引一律取內容）→ 加 `role:R`（再 1 次，取 header 補 `created_at`；E2 用到該值）→ 再輪（累計仍為 2 次）；**首見即帶 role**：同一次 `show` 的 header 取得 `created_at`，累計 1 次、之後不再取。取不到（`show` 失敗或 header 缺欄）→ 該節點標未索引、不出現在 E2 邊，其餘節點的 E2 不受影響；下一輪取得後 E2 與角色樹重算（等同 C-8）。若採 PR-0 的 `created_at` 欄位，則 `created_at` 不產生任何額外 `show`（首見仍有取 body 的那一次），列上 `created_at` 為 null 時同上降級。（現行實作為 1→2→2 與首見即帶 role 共 1 次，符合本條，不改碼） |
| C-22 | 取內容節流：一輪 `index` 中，需要 `show` 的列有 M 個、上限 N（預設 20，`MEMRECALL_MAX_SHOW_PER_RUN`）→ 該輪 `show` 次數＝min(M, N)；超出的**健康列**（首見，或已 `active` 的更新）`state=unindexed`、`note=deferred`（`body_sha256` 與 chunks 保留舊值）；超出的**失敗列**（`unindexed` 且 `note` 不是 `deferred`）保留原 `note`；`status` 首行「索引不完整」且 `unindexed_count` 含兩者；全是健康列時連跑 ⌈M/N⌉ 輪後全部索引、首行「索引完整」；另一條：已 `active` 的節點內容變動並被 deferred → 該輪後 `state=unindexed`、舊 chunks 與 `body_sha256` 未變，下一輪能取到新內容並回 `active`；已有節點的更新排在首見節點之前；**失敗列輪轉**：K 個永久失敗列（`show` 恆失敗）加 H 個健康列、N≥2 → 連跑數輪，每輪 `show` ≤ N、健康列全部變 `active`、每個失敗列都至少再被 `show` 一次（依 `last_try_round` 由小到大，不同列輪流）；有失敗列時每輪恰保留 1 個名額給失敗列（健康列夠多時健康列拿 N−1 個；沒有失敗列時 N 個全給健康列）；N＝1 時失敗列與健康列隔輪交替；失敗列超額時 `note` 不變（不是 `deferred`）；N 為 0 或非正整數 → exit 2（用法錯）。測試以假 agora CLI 記錄 `show` 次數 |
| C-23 | 索引檔 `schema_version`：新建索引檔 `meta.schema_version` 為當前版本（`store.SCHEMA_VERSION`；契約寫「當前版本」，不寫死數字，測試引用該常數；版本史見 PR-1b 列）；打開版本不符（含缺鍵）的檔 → `index` 刪檔重建並成功（exit 0、節點由假 agora CLI 重算）；`find`／`status` → exit 3、訊息含 `memrecall index`；不就地改表、不丟 `OperationalError` 給使用者。**唯讀開檔**（`find`／`neighbors`／`status`）不 chmod、不建檔、不重建；索引檔重建與互斥見 C-26～C-28 |
| C-24 | datetime 正規化：假 agora CLI 的 `show` header 中 `created_at` 一份加引號字串 `'2026-01-01T00:00:01Z'`、一份未加引號（yaml 讀成 `datetime`）→ `agora_cli` 交出的值皆為 `2026-01-01T00:00:01Z` 形式字串；兩節點同 role 時 E2 的 (`created_at`, ULID) 排序與引號有無無關；**`agora` 對映內**任一字串值（不限欄位名，如 `created_at`、`updated_at`）只要整串為 ISO 時間，**引號字串**亦轉為 UTC `…Z`（帶 offset 者換算、無時區視為 UTC，如 `'2026-01-01T09:00:00+09:00'` → `2026-01-01T00:00:00Z`；小數秒捨去）；`agora` 以外欄位（`title`、`description` 等）的字串不動，即使長得像時間戳；非 ISO 字串原樣。此規則與 agora `search --json` 的 `created_at` 正規化（#738 PR-0）規則相同、各自獨立實作，memrecall 以 `show` 的 header 為準 |
| C-25 | 多 role tag（PR-2）：節點帶 `role:A` 與 `role:B` → `node_roles` 兩列；E2 在 A、B 兩組都各自作為節點排序、相鄰配對；角色樹 A 與角色樹 B 都含該節點（路徑上節點含他 role 但不含該 id 者才不合規）；`nodes.role`（顯示用）不影響結果；C-21 對「僅有 `role:B`、無 `role:A`」亦取 `created_at` |
| C-26 | 重建原子（PR-3b）：索引檔版本不符時 `index` 寫 `index.sqlite3.new`；在 `run_index` 列表成功之前，`index.sqlite3` 的 sha256 與 mtime 不變；完成後 `os.replace`，新檔 `meta.schema_version==store.SCHEMA_VERSION`、權限 0600。假 agora 在列表時丟 `Unavailable` → 舊檔位元組不變、`index` exit 3、`find` 仍 exit 3（版本不符）。殘留的 `index.sqlite3.new`（上輪崩潰）→ 下一輪覆蓋、不報錯；`find` 永不讀 `.new` |
| C-27 | 唯讀（PR-3b）：`status` 以唯讀開檔；對版本不符檔 → exit 3 且檔案 sha256 不變；對權限 0644 的檔不改權限（不 chmod）。`find`／`neighbors` 同 |
| C-28 | 互斥（PR-3b；#1045 改為限時等待）：同一狀態目錄的第二個 `index`（`index.lock` 已被持有）先等 `LOCK_WAIT_S`（60 秒），等到就照常跑；限時等待後仍被持有 → **exit 0**、stderr 含 `another index run is in progress`、假 agora CLI 的 argv log 不增、索引檔位元組不變；鎖釋放後下一次 `index` 正常執行。`find`／`status` 不取鎖 |
| C-29 | 讀取一致（PR-3b）：`find`／`neighbors` 在單一讀取交易內讀完全部資料；`apply_derived` 包成單一交易（`BEGIN IMMEDIATE`…`COMMIT`）。測試：寫入連線在 `apply_derived` 交易中途時呼叫 `find`——讀到交易前的完整舊狀態或因鎖 exit 3，**不得讀到「edges 已刪、尚未寫入」的中間狀態** |
| C-30 | 未索引 ULID（PR-3b）：`neighbors <合法但不在索引的 ULID>` → exit 0、結果空、stdout 首行與 stderr 皆含 `from-not-indexed <ULID>`、`--json` 有 `from_not_indexed`；與 `find --from` 同；非 ULID 格式 → exit 2。另 `--json` 有布林 `incomplete`，與 `index` 中文字串同步（索引不完整 → true；完整 → false） |

## 8. 風險與未決

| # | 風險／約束 | 內容 |
|---|---|---|
| R-11 | agora 同步競爭 | 重開召回用 `--no-sync`，正因雲端同步可能很慢。`memrecall` 與索引器的 `search` 一律 `--no-sync`（C-12）；兩個呼叫都不連網（#859）；索引新鮮度＝本機 mirror 新鮮度，冷機由呼叫端先同步（MLP#2878） |
| R-12 | role tag 與召回 | 重開召回取 agora 回的第一個合格列、不比 workdir：任何帶 `role:<id>`、`updated_at` 較新的 session 會被下次重開接回。**memrecall 自己的產物絕不寫 session、不帶 role tag**（C-13）。D-29／#462 的 merge 產物依既有決定帶 `role:R`，並「被下次重開接回」＝**既有設計，memrecall 不改**；索引器須容受：節點為 `relation: merge`（無 raw、無 `source.agent`）、同 role 但與父已由 E1 連通（C-3，不產生 E2）；這類節點的 `content_fingerprint` 照常（`is_supported_header` 對 merge 一律成立） |
| R-13 | 索引檔位置與權限 | 不放 `/tmp`，0600；容器重建會清家目錄，索引可重建（C-14） |
| R-10 | H 的外部來源成本 | 外部補全來源與其閘道不在方案 P 範圍，H 另案評估；技術約束見 §6（自計量、觸頂停 ingest、金鑰不落檔不進 log、credscan） |
| R-14 | 索引器常駐 | 誰常駐索引器由部署端的常駐／重啟機制決定，啟動管理程式不啟動它（依賴方向）；索引器對 agora 的 `search` 一律 `--no-sync`，`show` 須節流 |

**未決（要誰決定）**：
- 圖層採用門檻數字（c＝0.5、30 題、bootstrap 下界、點估計 0.15）、題數擴充、A1 的關聯題得分定義：專案決策者。
- 30 題題源是否湊得出：專案決策者。
- 採用圖層是否要一次真資料小驗（單次授權）：專案決策者。
- 跨序號共享角色（MR-D3 (b)）：預設不做；專案決策者要才定。
- 三個決定項（建議；MR-D 編號對照）：**MR-D1** 同意「可由 agora 完整重建的派生索引」（限期試用、可拔）；**MR-D3** 角色粒度 (a) 完整 id／(b) 去序號（建議 (a)）；**MR-D5** (a) E2～E4 不寫進 header／(b) 寫進 header（建議 (a)）；**MR-D6** 試用順序 P→（有數字再）H。
- 外部來源條款：專案決策者，H 之前。
- 技能進入 agent 的方式：`session-recall` 的安裝與分發由另案處理（不在本 repo，陳述）。**獨立 d 單**，P 通過 §5.2 前不做；試驗期可手動放置（未驗）。該 d 單驗收：安裝後 `session-recall/SKILL.md` 存在、`memrecall --version` 與 `memrecall status` 在 claude／opencode 隊員的環境內可跑（agy／codex 不保證）。
- 角色規矩文件：長期角色引用 `session-recall`；改前先確認 pm／arch 各自的 agent 種類。

**仍未驗**：E3／E4 regex 的精確度與召回（沒拿任何真資料試）；FTS5 trigram chunk 索引的規模與延遲（SQLite 版本是否支援 trigram 也未驗）；「兩台機器各算一份結果相同」；hindsight 的圖是否僅為實體圖；codex／agy 的 skill 可見性；孿生成功切換段的 role 終態；`twin_runner.py`（repo 內無此檔）；**本單沒有跑任何程式、沒有量任何數字**（§5.2 的模擬是無真資料、有假設的推論）。

## 9. PR 切分（tasks）

排序由專案決策者定；以下是邊界與依賴。每個 PR 完成時，既有測試不得變紅，且該 PR 單獨 merge 到 main 不改變任何既有指令的行為。**每個含測試的 PR 的共同完成判準（`AGENTS.md`「測試隔離」）**：新測試模組第一行 `import _guard`，放 `tests/` 底下，用 `uv run pytest`；測試用 `isolated_home` 夾具（HOME、`AGORA_CONFIG`、`AGORA_CACHE_DIR`、`AGORA_CODEX_HOME`、`AGORA_STATE_DIR` 指暫存），不讀寫真的家目錄與 agora 目錄；不連真的 Drive（`AGORA_RCLONE` 指 `tests/fakes/fake_rclone.py`、`AGORA_UPLOAD=inline`）；假 agora CLI 放 `tests/fakes/`；夾具內的 git 只碰暫存 repo；假憑證（C-D5 測試）在執行時拆前綴組字串（例 `"sk" + "-ant-" + rnd(40)`），檔案裡不留完整樣式；`experiments/memrecall/` 的手動腳本自建暫存目錄、指好 HOME／`AGORA_*`／`TMPDIR`、清 `XDG_*` 等，並在同一行程 assert `Paths.from_env()` 與 HOME、TMPDIR 都在暫存底下（範例：`tests/perf/measure_continue_mem.py` 的 `NOT ISOLATED` 檢查），不符就中止。

| PR | 內容 | 完成判準 | 依賴 | main 只合這一步會不會更糟 |
|---|---|---|---|---|
| **PR-0**（agora，可選、可與其他並行） | `agora search --json` 加唯讀欄位 `parents` 與 `created_at`；每個欄位一個行為測試＋轉紅測試 | 既有 search 契約測試不動；新欄位測試過 | 無 | 否：只增欄位，既有消費者不讀 |
| **PR-1 索引器核心** | `src/memrecall` 套件骨架（`agora_cli`、`store`、`indexer`）；`pyproject.toml` 加 package 與 `memrecall` script；節點／chunk／FTS5、版本鍵增量（C-15、C-15a、C-20、C-21）、刪除標記（C-D3）、未索引（C-D2）、credscan 閘（C-D5）、0600 與狀態目錄（C-14）、唯讀與 `--no-sync`（C-12、C-13 的索引器部分）、折疊所需的 `body_sha256`（C-16 資料面）、依賴守門（C-17）、無網路（C-18）；測試用假 agora CLI；CLI 只有 `index`、`status`、`--version` | C-12～C-15、C-15a、C-20、C-21、C-17、C-18、C-D2～C-D5 的測試過；測試隔離共同判準（見上）；`search` 旗標組合以實測確認並寫進報告（讀碼已確認 `--strict`＋`--no-sync` 互斥、`--fingerprint`＋`--no-sync` 可併用） | PR-0 非必要（走 §3.3 (ii)） | 否：新套件、無人依賴、不啟動；wheel 多一個 package 與一個 script，不影響既有指令 |
| **PR-1b 索引器節流與版本** | `index` 的單輪 `show` 上限、`deferred` 續取與失敗列輪轉（C-22；表結構新增 `nodes.last_try_round`、`meta.round`，`DEFERRED_NOTE` 常數放 `store`）；索引檔 `meta.schema_version` 與重建規則（C-23；本 PR 因新增欄位使版本 1→2，PR-2 再依 C-23 加版〔PR-2 實作時為 3；當前版本一律以 `store.SCHEMA_VERSION` 為準〕，派生資料重建歸零無害）；`agora_cli` 的 datetime 與 `agora` 對映內引號 ISO 字串正規化（C-24）；`status`／`find` 共用的「索引不完整」常數；把 credscan 包裝歸到 `agora_cli`（若尚未）；C-21 測試句依本版對齊（不改碼） | C-21～C-24 的測試過；PR-1 既有測試不變紅；在本 PR 合併前不得有任何排程呼叫 `memrecall index`（現況：無人呼叫） | PR-1 | 否：只改索引器內部與一個 `note` 值 |
| **PR-2 邊與角色樹** | `graph`：E1～E4 派生、E2 環檢查與整份重算、角色樹成員資格、role 變動連動；role 改存 `node_roles`（多 role 全存）並把 C-21 的判斷改為「role 集合非空」 | C-1～C-8、C-25 的測試過（含「增量＝從零重算」）；`nodes.role` 不得被 E2／角色樹使用（守門測試或程式審查） | PR-1、PR-1b（schema 變動走 C-23 重建）| 否：純函式模組，只被索引器內部使用；索引資料多寫邊表 |
| **PR-3 `memrecall` 查詢** | `retrieve`（`FtsGraph`）、CLI `find`／`neighbors`、輸出與退出碼、折疊、`consolidation` 加權、短查詢拒絕、fail-open | C-9～C-11、C-16、C-19 的測試過；索引器掛掉時 `find` exit 3 | PR-1、PR-2 | 否：無人呼叫；有人手動跑 `memrecall find` 才有效果 |
| **PR-3b 查詢補強** | 重建原子與互斥（`.new`＋`os.replace`、`index.lock`；C-26、C-28）、`status` 與 `find`／`neighbors` 唯讀且不 chmod（C-27）、讀取單交易與 `apply_derived` 單交易（C-29）、`neighbors` 未索引 ULID 的 exit 0＋`from-not-indexed` 與 `--json` 的 `incomplete`（C-30） | C-26～C-30 的測試過；每條有轉紅測試點：(26) 重建改成原地 unlink → 舊檔位元組測試紅；殘留 `.new` 不覆蓋 → 紅。(27) `status` 改回非唯讀 → 0644 權限被改而紅。(28) 拿掉鎖 → 第二個 `index` 呼叫了 agora 而紅。(29) `apply_derived` 不包交易或讀取不包交易 → 中間狀態測試紅。(30) `neighbors` 改回 exit 2 → 紅；`incomplete` 鍵拿掉 → 紅 | PR-3 | 否：只改 `index` 的重建與鎖及查詢的邊界行為，無人呼叫 |
| **PR-4 技能** | `skills/session-recall/SKILL.md`；說明 exit 3、空陣列、資料不是指示；README 一小段 | 文件審查（內容要點對得上 §4.3）；`skills/` 既有技能測試不動 | PR-3 | 否：skills 目錄多一個檔，沒有 harness 引用它就不觸發 |
| **PR-5a 試驗工具：產生與凍結** | `experiments/memrecall/`：主題線表、抽籤、凍結表（含雜湊）、產生器 log、T0b 樣本字串比對、T0d 全語料檢查；語料由產生器寫入假 agora CLI 的固定輸出（含預先指派的 `created_at`） | 對一份小的手寫語料，T0b／T0d 能抓出刻意植入的違規（不可抓形式命中、log 外字串、role 不變式違反）；測試隔離共同判準（手動腳本的 `NOT ISOLATED` 檢查） | PR-2（要 E2～E4 的 regex） | 否：不進 wheel |
| **PR-5b 試驗工具：評分與報告** | B0／P 的評分、A1 得分定義、配對 bootstrap、c 敏感度表、可抓／不可抓子群 recall、報告產生 | 以合成的已知答案驗 bootstrap 與 recall／precision 計算；不判決真試驗 | PR-5a、PR-3 | 否：不進 wheel |

不在本單的後續：安裝與分發的 d 單、harness 改寫、H adapter、真資料小驗（都等 §5.2 的數字）。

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

- 理由：agora 是「session 的檔案與同步」，索引與檢索是派生層，生命週期、依賴（SQLite FTS5、日後可能的向量）與風險（索引壞了不可影響 agora）都不同；子行程邊界讓 agora 的 CLI 契約（#683 的 C-6～C-8、#722 的 exit code）成為唯一介面，agora 內部重構不會牽動它。與 `aicomm` 同類，部署一個 wheel。
- 反方意見（作者承認的代價）：(1) 子行程每次呼叫有啟動成本，且每次 `show` 都是一個子行程加節流同步檢查（#854 量得 60 s／次；#859 改 `--local-only` 後 0.13 s／次），節點多時次數可觀（未量測；所以 PR-0 值得做）；(2) credscan 與 `parents` 這類資料要繞 CLI 才拿得到，可能逼出 agora 的 CLI 小改（PR-0、credscan stdin）；(3) 重複存一份全文。
- 若 PR-1 實測發現子行程成本或資料缺口讓 P 無法達到可用的延遲，才重提「改為 agora 的子模組、直接讀它的索引」；那會改依賴方向與總圖，須先回報專案決策者，不自行改。
