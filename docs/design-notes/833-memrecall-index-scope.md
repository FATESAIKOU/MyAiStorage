# #833 `memrecall index` 的唯讀範圍參數（設計 v3）

- 工單：MyAiStorage#833（c）。來源：PMO 12-16 裁定 (a)（MyPMO#730 N1 驗收前置）：加唯讀範圍參數，全庫索引在這之前一律不跑。
- 寫法：作者模式（架構師親寫）；核准要非作者審查（照 §10 的架構清單）。v1（6b439645）經審查（`REVIEW-833-design.md`）要修，v2（e691d056）逐條處理，對照表在 §12；v2 經複審（`REVIEW-833-design-2.md`）要修，v3 的對照在 §13。
- 依據：#738 設計 `docs/design-notes/738-memrecall.md`（C-1～C-30、C-D1～C-D6、R-11、R-14）與現行 `src/memrecall`。
- 契約編號 C-1～C-19 是 #833 自己的；引用 #738 的一律寫成「#738 C-22」。

## 0. 判斷點（PM 已決）

| # | 問題 | 決定 |
|---|---|---|
| J-1 | 沒給範圍 | 拒絕（exit 2），什麼都不做；全庫要明示 `--all` |
| J-2 | `--role R` 的範圍定義 | **完整角色樹**（#738 §3.4 的 `graph.role_tree`）。PMO 已送本人待決，之後可能改成「只取祖先」，所以設計把兩條規則都實作，切換只在 `scope.ROLE_RULE` 這一個常數（§3.1） |
| J-3 | 範圍外的列 | 完全不進索引（沒有節點、沒有 title／tags） |
| J-4 | 同一個狀態目錄換範圍 | 重建（#738 C-26 的 `.new`＋`os.replace`）；一個索引檔只有一個範圍 |

PM 另外交代：本人回答之前，不在真資料上跑 `index`。§2.5 的 `--dry-run` 只列表、不 `show`，可以先用來看範圍有多大（L-1）；要不要先跑由 PM 決定。

## 1. 現況（先重現）

### 1.1 重現（假 agora CLI＋隔離暫存目錄，2026-12-16）

做法：探針放在 repo 外（`MyAiStorage-team/probe-833/test_zz_probe833_tmp.py`），跑的時候暫放 `tests/unit/`，用 `_memrecall_world.py` 的 `world` fixture（假 agora＝`tests/fakes/fake_agora_cli.py`，argv 記進 log）；同一個行程內先 assert 狀態目錄與 `HOME` 都在 `tmp_path` 底下，跑完已刪。

listing 的內容：`A`（無 tag，P1 的父）、`P1`、`P2`（`role:mas-pm-w1`，P2 的父是 P1）、`O1`、`O2`（`role:other-pm-w2`）、`X`（無 tag、無關，私人）。跑 `memrecall index --once`，原樣輸出（`probe-833/probe.log`）：

```
memrecall index --once exit=0
fetched: 6
...
show called for:
  agora:01JB0000000000000000000001  (A_untagged_ancestor)
  agora:01JB0000000000000000000002  (P1_pm)
  agora:01JB0000000000000000000003  (P2_pm)
  agora:01JB0000000000000000000004  (O1_other_role)
  agora:01JB0000000000000000000005  (X_private_untagged)
  agora:01JB0000000000000000000006  (O2_other_role)
FTS hits 'private diary': ['01JB0000000000000000000005']
FTS hits 'other role': ['01JB0000000000000000000004']
index --role today: 2
stderr: memrecall: error: unrecognized arguments: --role mas-pm-w1
```

由此確認：今天的 `index` 對**每一列**都 `show`（只受 `MEMRECALL_MAX_SHOW_PER_RUN` 限量），別的 role 與無關私人 session 的內容都進了 FTS；也還沒有 `--role` 參數。

### 1.2 讀碼

- 一輪的流程：`src/memrecall/indexer.py:82` `rows = cli.list_sessions()` → `:93-102` 刪除標記 → `:106` `chosen = _choose_fetches(...)` → `:107-121` 對**每一列**判斷 `_needs_show`，選中的就 `_index_one`；`:265` `header, body = cli.show_session(row["id"])`；`:312` `store.replace_chunks(...)`（chunks 與 FTS）。失敗分支 `:83-86` 會先寫 `last_run_at`／`last_run_ok`。
- `_choose_fetches`（`indexer.py:152-176`）只按健康／失敗與名額挑，不看 role。
- **角色樹只靠 metadata 就算得出來**：agora 的 `search --json` 每一列都帶 `parents` 與 `created_at`（`src/agora/cli.py:745-746`；c7cd6ab5，#738 PR-0 已在 main），`tags` 也在列上（`cli.py:729`）。所以範圍可以在 `show` 之前，由列表算出來（`graph.role_tree`，`src/memrecall/graph.py:180-193`，純函式）。假 agora 的列今天沒有 `parents`／`created_at`（`tests/unit/_memrecall_world.py:43-46`），要補。
- `roles_of` 在 `indexer.py:68-70`；ULID 的解析在三處：`agora_cli.ulid_of`、`retrieve.parse_ulid`（`retrieve.py:75`）、`graph._ulid`（`graph.py:52`）。
- `index` 子命令只有 `--once`（`src/memrecall/cli.py:21-22`）；`max_show` 在取鎖之前驗（`cli.py:67-72`）。
- 新建索引檔時，`executescript(SCHEMA)` 與 `set_meta("schema_version")` 都是 autocommit，逐句提交（`store.py:166-168`）。

## 2. 介面

### 2.1 指令

```
memrecall index [--once] [--dry-run] (--role <id>)... [--only <ULID>]...
memrecall index [--once] [--dry-run] --all
```

- `--role <id>` 可重複，範圍是各角色的聯集。`<id>` 是完整的 role 值（`role:` 後面那段），字元限 `[A-Za-z0-9._-]`、長度 1～128，不合法就 exit 2。
  - 這樣限制，是因為範圍的正規字串（§2.3）用 `,` 與 `:` 當分隔，值裡不能出現它們。agora 端的 role 值沒有字元限制（`src/agora/header.py` 只規定前綴），超出這個字元集的 role 沒辦法用範圍索引。現有的 role id（例如 `myaistorage-pm-w1`）都在這個集合裡（L-5）。
- `--only <ULID>` 可重複，就是那些 session，**不擴展**到祖先或子孫；接受 `agora:` 前綴，格式不合法就 exit 2。
- `--role` 與 `--only` 可以同時給，範圍取聯集。
- `--all`＝今天的全庫行為，與 `--role`／`--only` 互斥，同時給就 exit 2。
- 都沒給（也沒有 §2.2 的環境變數）→ **exit 2**，stderr `memrecall: index needs a scope: --role <id> / --only <ULID> (or --all for the whole library)`。這時不取鎖、不開索引檔、不呼叫 agora（同 `max_show` 的驗證時機）。

### 2.2 環境變數（給日後的常駐索引器，#738 R-14）

`MEMRECALL_INDEX_SCOPE`：逗號分隔的項目。邊界規則一次寫死（L-5）：

- 每一項的前後空白會去掉；去掉後是空的項目（例如結尾的逗號）就 exit 2。
- 項目是 `role:<id>`（`<id>` 同 §2.1 的規則，空值 exit 2）、`ulid:<ULID>`（只收裸 ULID，不收 `agora:` 前綴），或 `all`。
- 大小寫有別：`ALL`、`Role:x` 都是 exit 2。
- 重複的項目去重，不算錯。`all` 必須單獨出現（例如 `all,all` 去重後是 `all`，可以；`all,role:x` 是 exit 2）。
- 整個值是空字串，視同沒有設。
- **命令列只要給了 `--role`／`--only`／`--all` 任何一個，就完全不讀這個變數**：值再怎麼不合法也不影響（C-2 有一案）。

不新增設定檔：memrecall 目前沒有設定檔，常駐時由部署端設環境變數即可。

### 2.3 範圍的正規字串與規則

- `scope.canonical()`：`all`，或排序、去重後的 `role:<id>`／`ulid:<ULID>` 以逗號連接（例：`role:a,role:b,ulid:01J…`）。
- 寫進索引的兩個 meta 鍵：`meta.index_scope`（正規字串）與 `meta.index_scope_rule`。兩個鍵**在建檔的同一個交易裡**和 `schema_version` 一起寫（§4，L-2）。
- `index_scope_rule` 只在範圍含 `role:` 項目時有意義：這時寫 `scope.ROLE_RULE`（`full` 或 `ancestors`）；`all` 與只有 `ulid:` 的範圍寫 `-`。重建判斷（§4 C-26 列）也只在範圍含 `role:` 時比規則，所以舊檔（缺鍵＝`all`、`-`）跑 `--all` 不會重建，以後切 `ROLE_RULE` 也不會讓 `--all`／`--only` 的索引白白重建（複審低-3）。

### 2.4 `status`／`find`／`neighbors` 的標示

- `status`：在既有輸出**最後**多兩行 `index_scope: <canonical>`、`index_scope_rule: <rule>`。舊檔沒有這兩個鍵時印 `index_scope: all`、`index_scope_rule: -`。
- `find`／`neighbors` 的文字輸出：範圍不是 `all` 時，在 `NOTICE` 之前多一行 `索引範圍：<canonical>（範圍外的 session 不在索引裡；空結果不代表全庫沒有相關）`。範圍是 `all` 時，輸出位元組不變。
- `--json` 多兩個頂層鍵：`"index_scope": "<canonical>"`、`"scoped": <bool>`（`all` 時為 false）。只加鍵，不改既有的鍵（#738 C-30 的鍵照舊）。
- `find --scope role --role Y`：Y 不在索引的 `role:` 項目裡（範圍為 `all` 時不檢查），就 **exit 3**，stderr 一行 `memrecall: index-scope-excludes role:Y (index covers <canonical>)`。
  - 由 `retrieve.ScopeExcluded`（獨立的例外，不是 `StateDirError` 的子類）報出，cli 另開一個 handler，所以這行不會被加上 `memory layer unavailable` 的前綴（L-4）。
  - 只看範圍的 `role:` 項目：節點即使同時帶 R 與 Y（#738 C-25），只要範圍是 `role:R`，查 Y 一樣 exit 3。這是保守的選擇。
- `--from`／`neighbors` 的 ULID 不在索引：照 #738 C-30 的 `from-not-indexed`（exit 0），文字與 JSON 同樣帶範圍標示。

### 2.5 `--dry-run`（範圍有多大，事先看得到；L-1）

`memrecall index … --dry-run`：

- 只讀一次列表、算出範圍 M，不 `show`、不開索引檔（也不建）、不取鎖。
- stdout 印 `in_scope: <n>`，接著每行一個 ULID（排序）；exit 0。
- 因為不開索引檔，dry-run **不含軟刪的橋**（§3.1 第 2 步）：`in_scope` 是「乾淨狀態下的範圍」，真實一輪在有軟刪橋時可能更大（多出橋下游還在索引裡的節點）。N1 之前要看的就是這個數（複審低-2）。
- 列表失敗→exit 3；範圍不合法→exit 2。

### 2.6 `index` 的 stdout

範圍不是 `all` 時，在既有各行之後多兩行 `in_scope: <n>`、`descoped: <n>`；`--all` 的 stdout 與今天位元組相同（C-13）。另外：

- `--role` 的某個 id 在列表裡沒有任何帶 `role:<id>` 的列→stderr `memrecall: role-not-in-listing <id>`（多半是 id 打錯），exit 0。
- `--only` 的 ULID 不在列表→stderr `memrecall: only-not-listed <ULID>`，exit 0。

## 3. 範圍的語意

### 3.1 成員 M 怎麼算（只用 metadata）

1. **列表照舊整份讀**：`search … --no-sync`，argv 不變（#738 C-12）。列表失敗就照今天，不改任何東西。
2. **組出圖**（純資料，`scope.members` 的輸入）：
   - 列表中 `missing_in_cloud` 不為 true 的列，每列取 roles（`graph.roles_of(tags)`）與 E1（`graph.derive_e1(ulid, parents)`）。
   - 再加上索引裡**軟刪中**（`state=deleted`、還在 #738 C-D3 的 30 天保留期內）、而且這一輪不在上一項的節點：它的 roles 取 `node_roles`，E1 取 `edges` 表的 `derive` 邊。它們只當作**橋**，讓連通性不因「某列暫時不在列表」而斷（中-2）。它們自己的內容與狀態照 C-D3，不會因此被 `show`。
3. **參與計算的列**＝第 2 步第一項的列（`missing_in_cloud` 的列不算）。範圍含 `role:` 項目（只有 `ulid:` 的範圍用不到 `parents`，不檢查；複審低-4）、而其中任一列沒有 `parents` 鍵或值不是 list → `scope.ScopeError`。這個錯在**寫任何東西之前**丟出（包括 `last_run_at`／`last_run_ok`），exit 3，stderr `memrecall: agora listing has no parents; a scoped index needs a newer agora`（L-7）。
4. **規則（J-2 的單一切換點）**：`scope.ROLE_RULE = "full"`。
   - `"full"`：`graph.role_tree(R, nodes, e1)`，即帶 R 的節點，加上經 E1（雙向）、只走過「沒有 tag 或帶 R」的節點能到的節點。
   - `"ancestors"`：`graph.role_ancestors(R, nodes, e1)`（新的純函式），即帶 R 的節點，加上沿 E1 **只往父的方向**、只走過同樣 compliant 節點能到的節點。
   - 切換只要改這個常數：測試把兩個規則都參數化跑；`meta.index_scope_rule` 不同就重建（J-4），舊規則的內容不會殘留。
5. `M = ⋃_R rule(R) ∪ {--only 且在列表中的 ULID}`；範圍是 `all` 時 M＝第 2 步的全部列。
   - M 會含軟刪的橋（它們沒有列）。**`in_scope`、`show` 候選、退出範圍的判斷，一律用 `M_listed = M ∩ 列表中非 missing 的列`**；橋只參與連通性（複審低-1）。
6. 成員判斷只吃純資料：`scope.members(nodes: Mapping[str, graph.NodeInfo], e1: list[graph.Edge], scope) -> set[str]`。把列與軟刪節點組成這份資料的是 indexer（它本來就讀列表與 store）；`scope` 不碰 store，也不碰列的 dict（中-3 (b)）。

### 3.2 每一輪怎麼處理

**順序寫死**（複審低-1）：列表 → 第 1 步的 C-D3 標記（軟刪寫進 `nodes.state`）→ 依 §3.1 算 M（這時才讀得到本輪剛軟刪的節點，把它當橋）→ 第 2 步退出範圍 → 第 3 步取內容 → 第 4 步邊。若先算 M、後標軟刪，本輪剛從列表消失的橋還是 `active`、又沒有列，會被漏掉，下游當輪被誤刪（C-8 會紅）。

1. **刪除**（#738 C-D3，只在整份列表讀成時才做，§3.1 第 1 步已保證）：節點的列不在列表、或是 `missing_in_cloud` → 照 C-D3 軟刪（保留 30 天），**不論在不在 M**。
   - 優先序寫死：C-D3 先判，所以「在列表但 `missing_in_cloud`」的列一律走軟刪，不走下一步的硬刪。這些內容本來就是在範圍內時合法讀到的，保留規則與全庫索引一致（中-2 的優先序問題）。
2. **退出範圍**：節點的列**在**列表、不是 `missing_in_cloud`、但不在 M → **立刻用 `store.descope(ulid)` 刪掉**，計入 `descoped`。`descope` 與 #738 的 `hard_delete` 不同：**刪這個節點的資料與碰到它的邊，唯一保留的是別的節點指向它的 `derive` 邊**（複審中-1；字樣以實作 `store.descope` 為準）：
   - 刪：它的 chunks、FTS 列、`node_roles`、`refs`（`src=` 它）、`nodes` 列，以及 `src=` 它的所有邊（它自己的 E1、以它為起點的衍生邊）。
   - **保留**：別的節點指向它的 `derive` 邊（`dst=` 它、`kind='derive'`，例如範圍內的子 P2→P1）。它們是子節點自己的 E1，只在子節點被 `show` 時才會重寫；刪了之後子節點內容沒變就不會補回。保留的同時把這些邊的 `evidence` 改成 NULL：dst 已經在範圍外，與 §3.2 第 4 步「dst 不在 M 的 E1 存 NULL」一致。
   - 指向它的衍生邊（`succeeds`／`cites`／`ticket`，`dst=` 它）也刪：這些由 `rebuild_edges` 每輪從零重算（`store.apply_derived`），它不是節點，就不會再被算出來。
   - #738 的 `hard_delete`（C-D3 保留期滿）的 `dst=` 刪除不改，那是 #738 既有的行為，不在本單範圍；它只多包成一個交易並寫待清旗標（見下面「位元組層」）。
   - 退出範圍是**連通性**的後果，不只看這個節點自己的 tag：橋斷了，橋後面的節點一起退出。
   - 列「暫時不在列表」不會觸發這一步：那一列走第 1 步軟刪，同時在 §3.1 第 2 步當作橋，下游照樣連得上（中-2）。
   - 會觸發這一步的只有列表上的真實變化（tag、parents 改了，或橋那一列變成 `missing_in_cloud`、保留期滿被硬刪）。這時重新 `show` 的成本，也就是名額內逐輪補回，是可以接受的代價。
   - **例外窗口**（複審低-4）：已在第 1 步軟刪的節點，即使同時已不在範圍內，也照 C-D3 留到保留期滿才硬刪。這是「範圍外內容不留」唯一的例外，內容是它在範圍內時合法讀到的，最多多留 30 天。
   - **位元組層**（實作審查中-1；審查 M-1、W-1～W-3 修正）：「不留」含索引檔的位元組，分兩層。**頁面層**：`Store` 的每條寫入連線開啟時 `PRAGMA secure_delete=ON`，`DELETE` 釋出的頁面被覆寫。**FTS5 索引段**：頁面層覆寫不到它——FTS5 刪一列只寫刪除標記，被刪文字的 trigram 片段（三字，帶位置）留在 `chunks_fts_data` 的段裡，直到下次 merge（架構師實測：30 份隨機 body 刪除後，只開 pragma 的檔案裡仍有 43 個不同的三字片段）。做法是**刪除時記下待清旗標，同輪（或下次開檔）以 FTS5 `optimize` 合併段落**，不用 FTS5 的 `secure-delete` 選項，也不用 `VACUUM`：
     - `descope` 與 `hard_delete`（保留期滿的硬刪）各在**自己刪資料的同一個交易**裡寫 `meta[fts_scrub_pending]='1'`（`store.SCRUB_META`）。`replace_chunks`（範圍內的內容更新）不寫：舊版本是範圍內合法的內容。
     - `Store.scrub_fts()`：旗標在時，在**一個交易**（`BEGIN IMMEDIATE`）裡做 `INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')` 與 `DELETE FROM meta WHERE key='fts_scrub_pending'`，然後 COMMIT；旗標不在就什麼都不做（`--all`、沒有刪除的輪次零成本）。`optimize` 把所有段合併成一段、丟掉刪除標記，釋出的舊段頁面由頁面層的 `secure_delete` 覆寫。
     - 呼叫點兩處：`indexer.run_index` 在 `rebuild_edges` 之後、寫 `last_run_at` 之前；`Store` 開寫入連線、建表之後。旗標與刪除同一個交易、清除與清旗標同一個交易，所以刪除與清除之間在任何一點中斷，檔案不是「已刪、沒旗標」，也不是「旗標已清、段還在」，下次開檔會重做（W-2）。
     - 不依賴 FTS5 的 `secure-delete` 選項，所以沒有 SQLite 版本下限的守門（W-3）：下限回到 #738 原有的要求（FTS5 與 trigram tokenizer）。平台的記憶體安全修補（例如發行版對 FTS5 的 CVE 修補）由部署方負責，memrecall 不檢查版本，README 寫一句。
     - 結果：`descope` 或硬刪的那一輪結束後，範圍外原文與它的三字片段在**仍存在的**索引檔（含 `-wal`／`-shm`／`-journal`，若有）裡 0 處；交易期間的 rollback journal 見下面「不宣稱的部分」。測試（C-4、C-7、C-19 與 `scrub` 一組）讀索引檔原始位元組：30 份以上的隨機 body 同批刪除（只刪一兩份可能碰巧不留殘留），已刪 body 與存活 body、schema 文字用不相交的字母，三字片段與長 marker 都斷言為 0；拿掉 `PRAGMA secure_delete`、拿掉 `optimize`、拿掉任一處 `scrub_fts` 呼叫、把 `optimize` 與清旗標拆成兩個交易、旗標在刪除交易之外寫入，都要轉紅（連線在第 k 句死掉的掃描測試）。
     - **不宣稱的部分**（PM 12-16 接受，審查 REVIEW-833-impl-4 W-1、W-2）：
       - **rollback journal**：每一次 `descope`／`hard_delete` 的交易期間，SQLite 先把要改的頁面原樣寫進 `index.sqlite3-journal`，所以那段時間裡 journal 含被刪 body 的原文（審查探針：交易中途 journal 裡找得到被刪 body 的長標記 2 處）。COMMIT 後 journal 被刪除（unlink），但它佔過的檔案系統區塊**不會被覆寫**。這是每一次刪除的常態路徑，不只換範圍。
       - **換範圍重建（C-9）**：以 `os.replace` 換掉的舊檔（含另一個範圍的 body）只是被 unlink，不會被覆寫。
       - 檔案系統／快照／SSD 的已釋出區塊。

       以上都不在這版的保證內（舊檔不先覆寫，因為要維持「換入前舊檔不動」的原子性，C-9）；要連這些也清，需要加密儲存或專用的清除步驟，另案。**沒有 `PRAGMA secure_delete` 的版本寫過的檔**（W-1）也不在保證內：那些版本刪過的頁面，之後不會被覆寫，`optimize` 只重寫 FTS 段。這包括兩種檔：(1) 未合併的中間 commit（bf56bc55，memrecall 還沒有 `secure_delete` 的版本）寫出、之後同範圍續用的檔；(2) **main 上 #738 寫的 `--all` 索引繼續以 `--all` 續用**（審查 N-1）：它沒有範圍鍵、視為 `all`，`--all` 不會觸發重建，`scrub_fts` 只看旗標，所以 #738 留下的頁面與 FTS 段殘留不會被清。換成任何範圍會重建（C-9），重建出的新檔是乾淨的。程式不處理這種檔；如果有，刪掉那個 state 目錄裡的索引重建，或換一個範圍讓它重建。
3. **取內容只看 M**：`_choose_fetches` 與逐列迴圈只走 M 裡的列。範圍外的列：
   - 一次 `show` 都不呼叫；
   - 沒有節點、沒有 title／tags、沒有 chunks、不進 FTS（J-3）；
   - 不佔 #738 C-22 的名額，也不會被標成 `deferred`。
4. **邊**：`rebuild_edges` 照舊只用存在的節點。
   - E1 的 dst 可能在範圍外，存成懸空邊（#738 已容許）；**dst 不在 M 時，邊的 `evidence`（父的 `raw_md5`）存 NULL**，範圍外的雜湊也不留（L-3）。`retrieve` 只用 `src, dst, kind`。
   - E3 指向範圍外：`derive_all` 本來就丟掉 target 不是節點的 cites；refs 表只記 ULID 字串，不是內容。
   - E2 與全庫索引的關係（L-6，修正 v1 的說法）：
     - **冗餘判斷**相同：R 樹對 compliant 的 E1 路徑是封閉的，任何一條 compliant 路徑上的節點都在樹內。
     - **成環判斷**可能不同：`_reaches`（`graph.py:124-134`）走的是全部 E1 邊，不分 compliant。只有在時鐘不一致（子的 `created_at` 早於祖先），而且環經過範圍外的節點時，限縮索引才會多出全庫會丟掉的 succeeds 邊。這只影響走訪多一條邊，不影響範圍。
     - `"ancestors"` 規則與 `--only` 的集合不封閉，E2 不保證相同。

## 4. 與 #738 既有契約的相容

| 契約 | 影響 |
|---|---|
| #738 C-12（唯讀、`--no-sync`） | 不變：列表的 argv 相同；`show` 只對 M；`--dry-run` 只列表 |
| #738 C-22（名額） | 名額照舊，只在 M 裡分配 |
| #738 C-D3（刪除） | 規則與優先序不變（§3.2 第 1 步）；另加「在列表、不在 M」→ 硬刪；軟刪節點在保留期內當作成員計算的橋 |
| #738 C-16（折疊） | 不變 |
| #738 C-23（`schema_version`） | **表結構不變，`SCHEMA_VERSION` 不加**。`index_scope`、`index_scope_rule` 放在 `meta`；**建檔（含 `.new` 重建）時與 `schema_version` 在同一個 `BEGIN…COMMIT` 寫入**，崩潰不會留下「有 schema、沒範圍」的檔。舊檔沒有這兩個鍵＝`all`、規則 `-` |
| #738 C-26（重建原子） | 範圍或規則與這次的不同（缺鍵＝`all`）→ 在 `.new` 重建，這一輪列表成功後才 `os.replace`；列表失敗或 `ScopeError` → `.new` 丟棄，舊檔位元組不變 |
| #738 C-27（唯讀開檔） | `status`／`find` 只讀這兩個 meta 鍵，不寫 |
| #738 C-28（互斥） | 不變；範圍在取鎖之前驗；`--dry-run` 不取鎖 |
| #738 C-9（role 走訪） | `--role R`（`full`）的索引裡，`find --scope role --role R` 的結果與全庫索引的 R 部分相同（成環判斷的例外見 §3.2 第 4 步） |

## 5. 模組切割與依賴

| 模組 | 改動 | 職責 | 不做 |
|---|---|---|---|
| `graph.py` | 搬入 `roles_of(tags)`（原 `indexer.roles_of`，indexer 改 import）；新增公開的 `parse_ulid(text) -> str`（格式不合法丟 `ValueError`，`retrieve.parse_ulid` 改成包它並轉 `QueryError`）；新增 `role_ancestors(role, nodes, e1)` | 與 id、role、圖有關的純函式。`roles_of` 與**驗證版**的 ULID 解析各只留一份（`graph.parse_ulid`）；只剝 `agora:` 前綴的小函式仍有兩份（`agora_cli.ulid_of`、`graph._ulid`），因為 `agora_cli` 依 `ALLOWED` 不能 import `graph`（複審低-5） | 不讀檔 |
| `scope.py`（新，純函式，估 100～150 行） | 新增 | `Scope`（roles、only、all）；`ROLE_RULE`；`from_args`、`from_env`（§2.1、§2.2 的驗證，ULID 用 `graph.parse_ulid`）；`canonical()`；`members(nodes, e1, scope)`；`parse_canonical(text) -> Scope`（給 retrieve 判斷 `covers_role`）；`ScopeError` | 不讀檔、不碰 store、不碰列的 dict、不呼叫 agora |
| `indexer.py` | `run_index(store, cli, *, scope, …)`：`scope` 是**必填關鍵字** | 把列與軟刪節點組成 `nodes`／`e1`、呼叫 `scope.members`、退出範圍硬刪、只對 M 選名額與 `show`、`evidence` 的 NULL 規則；`dry_run_scope(cli, scope)` | 不決定預設範圍 |
| `store.py` | `descope(ulid)`（§3.2 第 2 步：刪該節點的資料與碰到它的邊，只保留別人指向它的 `derive` 邊並把 evidence 改 NULL；指向它的 `succeeds`／`cites`／`ticket` 一併刪除，由 `rebuild_edges` 每輪重算）；`hard_delete`、`descope` 各在刪除的同一個交易寫 `SCRUB_META`；`scrub_fts()`；`SCOPE_META`、`SCOPE_RULE_META`；`Store(state_dir, …, scope: tuple[str, str] \| None = None)`：寫入端傳 `(canonical, rule)`，和 meta 不同就走 C-26 重建；新檔在同一個交易寫 schema_version 與兩個範圍鍵 | 只存字串 | 不解析範圍 |
| `retrieve.py` | `Found` 加 `index_scope`；render 加標示；`ScopeExcluded`（獨立例外） | 讀兩個 meta 鍵；用 `scope.parse_canonical` 判斷 role 是否在範圍內 | 不寫 |
| `cli.py` | `index` 的 `--role`／`--only`／`--all`／`--dry-run`；環境變數；取鎖前驗；`status` 多兩行；`ScopeExcluded` 的 handler | 組合 | — |
| `tests/unit/test_memrecall_deps.py` | `ALLOWED` 加 `"scope": {"graph"}`；`indexer`、`retrieve`、`cli` 各加 `scope` | — | — |

依賴方向：`scope → graph`；`indexer → {agora_cli, store, graph, scope}`；`retrieve → {store, graph, scope}`；`cli → {indexer, retrieve, store, agora_cli, scope}`。無環；memrecall 仍不 import agora（#738 C-17）。

`retrieve → scope` 只為了 `parse_canonical`。另一個做法是把 roles 另存一個 meta 鍵，讓 retrieve 不 import scope；但那樣範圍字串就有兩個解析處，所以保留這條依賴（審查的 nit）。

## 6. 契約（每條一個轉紅測試）

測試放 `tests/unit/test_memrecall_scope_833.py`（`import _guard`），沿用 `_memrecall_world.py`：

- `World.put` 的列要像真的 agora 一樣帶 `parents`（`[{id, raw_md5}]`）與 `created_at`；新增 `row_parents=False` 表示舊 agora 的列。
- 「範圍外一次 `show` 都沒有」一律用假 agora 的 argv log 斷言。
- `MEMRECALL_MAX_SHOW_PER_RUN` 在需要一輪就建完的案例設成 100，避免名額造成差異。
- 共用的 fixture 圖：`A`（無 tag）←`P1`(R)←`P2`(R)←`F`（無 tag 的 fork 子）；`O1`←`O2`（role:Q）；`X`（無 tag、無關）。
- 規則相關的案例（C-3、C-5、C-7）對 `ROLE_RULE` 的兩個值參數化，各寫出期望。

| # | 契約（輸入→輸出） | 轉紅測試 |
|---|---|---|
| C-1 | 沒有範圍（沒有旗標、沒有環境變數）→ exit 2，stderr 含 `--role`；argv log 沒有任何呼叫；`index.lock` 與索引檔都沒有被建立 | 把預設改回 all 即紅 |
| C-2 | 參數與環境變數：`--all --role R`、`--role 'a b'`、`--role ''`、`--only notaulid`、`MEMRECALL_INDEX_SCOPE` 為 `all,role:R`／`x:y`／`role:R,`／`ALL`／`ulid:agora:<ULID>` → exit 2，什麼都沒做；`role:R, role:R` → 去重後照跑；命令列優先：環境變數是 `garbage`、命令列 `--role R` → 照跑，只 show R 的範圍 | 九案 |
| C-3 | **範圍外的 `show` 一次都沒有**：`--role R` → argv log 的 `show` 集合，`full` 時恰好是 {A, P1, P2, F}，`ancestors` 時恰好是 {A, P1, P2}；O1、O2、X 的次數都是 0 | 把成員判斷拿掉、或改成在名額之後才篩即紅 |
| C-4 | **範圍外的資料不進索引**：同上之後，O1／O2／X 的 body 片段 `fts_hits` 為空；`nodes`、`chunks`、`chunks_fts`、`node_roles`、`refs`（src）、`edges`（src）裡以 O1／O2／X 為鍵的列數都是 0；dst 不在 M 的 E1 邊（例如 A 的父若在範圍外）`evidence` 是 NULL | 讓範圍外的列建 metadata 節點、或保留 evidence 即紅 |
| C-5 | 範圍內的召回與走訪（`full`）：`find "<P1 的片段>"` 命中 P1；`find --from P1 --hops 1` 經 E1 雙向找到 A 與 F（#738 C-9）。另建一個 `--all` 的索引，比較兩邊：兩端都在 M 的邊的集合（`edge_rows`）相同，`dropped` 只比 `role == R` 的列且相同。fixture 另加一條跨 role 的 E1：`P3`(R) fork 自 `O1`(Q)。P3 本身帶 R，所以在 M；O1 不在 M。時鐘一致時，兩邊的邊仍相同（期望照 `role_tree` 算好寫死） | 把規則改成 `ancestors` 而沒改期望即紅 |
| C-6 | 名額：`MEMRECALL_MAX_SHOW_PER_RUN=1`，M 有 4 列 → 第一輪 `show` 1 次而且是 M 裡的；範圍外的列沒有 `deferred` 節點；4 輪之後 M 全部 `active` | 名額算進範圍外的列即紅 |
| C-7 | 退出範圍是連通性的後果：第一輪建好；第二輪把 P2 的 tag 改成 `role:Q`（列還在）→ `full` 時 P2 **與 F** 都被硬刪（node、chunks、FTS、node_roles、refs、邊都不見），stdout `descoped: 2`，兩者的 `show` 次數不增；`ancestors` 時只有 P2（F 本來就不在 M），`descoped: 1`。另一案把 P2 的 tag 拿掉（變成無 tag）→ `full` 時 F 仍連得到，`descoped: 0`；`ancestors` 時 P2 已不是任何 R 節點的祖先，`descoped: 1`（中-1） | 只看節點自己的 tag、或改成軟刪即紅 |
| C-19 | 退出範圍不刪子節點的 E1（複審中-1）；指向它的衍生邊（`succeeds`／`cites`／`ticket`）照刪（store 層測試 `test_c19_descope_removes_only_the_nodes_own_data` 斷言：`P2→P1` 的 `succeeds` 不見、`P2→P1` 的 `derive` 留下且 evidence 為 NULL）：`full`，第一輪建好；第二輪把 **P1**（P2 的父）的 tag 改成 `role:Q` → P1 被 descope（`descoped` 計入 P1 與 A；A 只經 P1 連到 R），而 `edges` 裡 `P2→P1`（`derive`）**還在**、`evidence` 是 NULL；第三輪把 P1 的 tag 改回 R → P1、A 重新 `show`，**P2 的 `show` 次數不增**，`P2→P1` 仍在，`find --from P2 --hops 1` 找得到 P1 | 用 `hard_delete`（`dst=` 一起刪）即紅 |
| C-8 | 橋暫時不在列表（中-2；`full`）：fixture 改成 `F←B←P1(R)`（B 無 tag）；第一輪建好；第二輪假 agora 的列表少了 B → B 照 C-D3 軟刪；F **不**被硬刪（`descoped: 0`，F 的 chunks 還在）；第三輪 B 回來 → B 標回 active，F 的 `show` 次數不增 | 成員計算不把軟刪節點當橋即紅 |
| C-9 | 換範圍（J-4）：先 `--role R` 建好；再跑 `--role Q` → 列表之前 `index.sqlite3` 的 sha256 不變；完成後 `meta.index_scope == "role:Q"`，P1 的內容不在 FTS；假 agora 的列表失敗 → exit 3，舊檔位元組不變，`status` 仍印 `index_scope: role:R`。另一案：只改 `ROLE_RULE`（monkeypatch）→ 同樣重建；但 `--all` 與 `--only X` 的索引在改 `ROLE_RULE` 後**不**重建（檔案 sha256 不變），舊檔（缺鍵）跑 `--all` 也不重建（複審低-3） | 改成就地累加、或對非角色範圍也比規則即紅 |
| C-10 | 舊檔遷移（L-7）：用今天的程式（`--all` 路徑）建一個沒有 `index_scope` 鍵的全庫檔，再跑 `--role R` → 完成後 O1／X 的 body 不在 FTS、`meta.index_scope == "role:R"`；這次列表失敗 → 舊檔位元組不變 | 把缺鍵當成「與任何範圍相同」即紅 |
| C-11 | 舊 agora：`--role R`，參與計算的任一列沒有 `parents` → exit 3、stderr 含 `has no parents`；沒有任何 `show`；既有索引檔的**位元組**不變（`last_run_at`／`last_run_ok` 也沒寫，L-7）；`missing_in_cloud` 的列沒有 `parents` 不影響 | 缺 `parents` 時當成空 list、或錯誤在寫 meta 之後才丟，即紅 |
| C-12 | 建檔原子（L-2）：新建索引（0 輪，在 `run_index` 列表之前中斷）時，`meta` 已經同時有 `schema_version`、`index_scope`、`index_scope_rule`；`.new` 重建亦同 | 分兩句寫即紅（以 monkeypatch 在兩句之間丟例外測） |
| C-13 | `--all`＝今天：既有 `test_memrecall_*.py` 全部照過（測試的 `World.run` 改成明示 `scope=Scope.all()`）；`--all` 的 argv log 與 stdout 與改動前位元組相同（沒有 `in_scope`／`descoped` 行） | 既有回歸 |
| C-14 | `--only`：`--only P1` → `show` 恰好是 {P1}；`--only <不在列表的 ULID>` → stderr `only-not-listed`、exit 0、沒有它的 `show`；`--role R --only X` → R 的範圍加上 X；`--role ZZ`（列表沒有）→ stderr `role-not-in-listing ZZ`、exit 0 | 四案 |
| C-15 | 表結構：`store.SCHEMA_VERSION` 不變；`run_index` 不給 `scope` → `TypeError`（必填，函式層沒有預設） | 給 `run_index` 預設 all 即紅 |
| C-16 | `status`：`--role R` 建的索引印 `index_scope: role:R`、`index_scope_rule: full`；`--only X` 的印 `index_scope: ulid:X`、`index_scope_rule: -`；舊檔印 `index_scope: all`、`index_scope_rule: -`；既有各行的順序與內容不變 | 三案 |
| C-17 | `find`／`neighbors` 標示：`--role R` 的索引，文字輸出有 `索引範圍：role:R` 一行；`--json` 有 `"index_scope": "role:R"`、`"scoped": true`；`--all` 的索引是 `"scoped": false`，文字輸出位元組不變；`find --scope role --role Q` → exit 3，stderr **恰好**是 `memrecall: index-scope-excludes role:Q (index covers role:R)` 一行（L-4）；`neighbors` 同樣帶標示 | 五案 |
| C-18 | `--dry-run`（L-1）：`--role R --dry-run` → stdout 第一行 `in_scope: 4`、之後 4 個 ULID；argv log 只有一次 `search`、沒有 `show`；狀態目錄裡沒有索引檔與 `index.lock`；環境變數範圍同樣適用 | 讓 dry-run 開檔或 show 即紅 |

測試策略：都是單元測試（假 agora、隔離目錄）；不連 Drive、不讀真資料。驗收門檻由 PM 定。N1 驗收（worker-2301、`role:myaistorage-pm-w1`）要等本人回答 J-2、而且實作合併之後，由 PM 依 #833 做；可以先用 `--dry-run` 看 M 的大小。

## 7. PR 切分

**一個 PR**，內容：

- `scope.py` 新增；`graph`（`roles_of`／`parse_ulid` 搬入、`role_ancestors`）、indexer、store、retrieve、cli 的改動；
- 假 agora 的列加 `parents`／`created_at`；
- deps 守門的 `ALLOWED`；
- 新測試檔，以及既有測試的 `World.run` 改成明示 `scope`；
- README 與 `skills/session-recall/SKILL.md` 補範圍標示的讀法（「`scoped: true` 時空結果不代表全庫沒有相關」「exit 3 `index-scope-excludes`」「不同範圍用不同 `MEMRECALL_STATE_DIR`」）。

合併之後 main 不會更糟：唯一的行為變化是「沒給範圍就拒絕」。repo 裡沒有其他程式呼叫 `memrecall index`（grep 過：只有測試與文件），也沒有已部署的常駐索引器（推論）。估：`scope.py` 100～150 行，其他各 10～80 行，測試 400～550 行；沒有檔案跨 1000 行。

## 8. 風險與未決

- **R-1 列表的 `parents` 正確性**：範圍完全取決於本機 agora 索引裡的 `parents`。本機索引落後時，那些 session 不在列表，不會被索引；同步後下一輪補上。已索引的下游不會因「橋那一列暫時不在列表」被刪（§3.1 第 2 步、C-8）。
- **R-2 完整角色樹的大小**（J-2、L-1）：只要與 R 共享一個沒有 tag 的祖先，那個祖先底下所有沒有 tag 的分支（含本人私下的接續）都在範圍內。這是 #738 §3.4 的定義、PM 已決，本人待答；實際有多大可以先用 `--dry-run` 看。改規則只要改 `ROLE_RULE`。
- **R-3 換範圍會丟掉舊索引**（J-4）：輪流跑兩個範圍，每次都會重建，名額一直花在重取上。對策：不同範圍用不同的 `MEMRECALL_STATE_DIR`（寫進 README）。重建後第一輪 `os.replace` 時，新檔最多只有名額個節點，之後幾輪 `find` 會是「索引不完整」，與 schema 重建一致。
- **R-4 `show` 的同步副作用**（#738 R-11）已由 #859 移除（`show --local-only`）。
- **R-5 舊 agora**：列表沒有 `parents` 時拒絕（C-11），不猜。
- **R-6 退出範圍的重取成本**：真的退出範圍時（tag、parents 改了，或橋保留期滿），橋後面的子樹會被硬刪，之後若又回到範圍，要在名額內逐輪重取。這是用成本換隱私（範圍外的內容不留），已接受（中-2）。
- 未決：J-2 本人待答（切換點已就緒）；N1 什麼時候在真資料上跑（PM）。
- 沒驗：9,700 列規模下算成員的時間（純記憶體 BFS，推論很快）；真資料的 M 有多大（先 `--dry-run`）。

## 9. 被捨棄的方案

- **先 `show` header 再判斷範圍**：要對範圍外的列呼叫 `show`；而且沒有必要，列表已經有 `parents`。
- **範圍外留 metadata 節點**：title／tags 也是別人的資料，查詢端也不需要。
- **在 agora 端加 `search --filter` 縮小列表**：角色樹需要整份圖（祖先可能沒有 tag），C-D3 也需要整份列表。
- **退出範圍時留內容幾輪再刪**（中-2 的另一案）：橋暫時不在列表這種情況，已由「軟刪節點當橋」處理；真的退出範圍時保留內容，違反「範圍外內容不留」，不採用。
- **退出範圍時丟內容、留 ULID 樁**：樁回到範圍時仍要重 `show`，不省成本，只多一種狀態。

## 10. 架構清單（非作者審查照這份審）

- 模組切割：範圍的解析與成員判斷在 `scope.py`（純函式，只依賴 `graph`）；`roles_of` 與驗證版的 ULID 解析各只留一份，在 `graph`；退出範圍的刪除語意在 `store.descope`；indexer 組資料並用 M 過濾；store 只存字串；retrieve 只讀與標示；cli 組合。
- 介面：`index` 的四個旗標與一個環境變數；`status`／`find`／`neighbors` 的輸出各多一行、兩行或兩個 JSON 鍵（只加不改）；exit 碼不新增（2／3 照 #738 的語意）。
- 依賴方向：見 §5，無環，`test_memrecall_deps.py` 的 `ALLOWED` 同步更新。
- J-2 的切換點：只有 `scope.ROLE_RULE` 一處；規則寫進 meta，換規則會重建。
- SOLID：
  - 單一職責：範圍語意集中在 `scope`。符合。
  - 開放封閉：#738 的契約不改語意，只多一層過濾；`--all` 保留原行為。符合。
  - 里氏替換：不適用。
  - 介面隔離：`run_index` 只多一個必填關鍵字；`scope.members` 只吃純資料。符合。
  - 依賴反轉：成員判斷吃 `NodeInfo`／`Edge`，測試用假 agora。符合。
- 契約 C-1～C-19 與 §6 一一對應。

## 11. 架構文件（同一個 commit 更新，AGENTS.md「總圖與決策清單的改動，和引起它的設計文件放在同一個 PR」；中-3 (a)）

- `docs/architecture/overview.md`：模組地圖的 memrecall 列、依賴方向段、公開介面清單、#738 小節，都加上 `scope`（`scope → graph`）、`index` 的範圍旗標、`MEMRECALL_INDEX_SCOPE`。
- `docs/architecture/decisions.md`：加 **D-833-1**（設計提案，待非作者再審）。

## 12. v2 修訂對照（REVIEW-833-design.md）

| 項 | 處理 | 位置 |
|---|---|---|
| 中-1 | C-7 改成 `descoped: 2`（P2 與 F），寫明退出範圍是連通性的後果；另補「P2 改成無 tag→0」 | §3.2 第 2 步、C-7 |
| 中-2 | 軟刪節點在保留期內當成員計算的橋，暫時少一列不會把下游硬刪；寫死 C-D3 先於硬刪的優先序；真的退出範圍時接受重取成本（R-6）；新增 C-8 | §3.1 第 2 步、§3.2、C-8、R-1、R-6、§9 |
| 中-3 (a) | 總圖與決策清單在同一個 commit 更新 | §11、`overview.md`、`decisions.md` D-833-1 |
| 中-3 (b) | `roles_of`、`parse_ulid` 搬到 `graph`（各只留一份）；`scope.members` 只吃 `NodeInfo`／`Edge`，由 indexer 組資料 | §3.1 第 6 步、§5 |
| 低-1 | 新增 `--dry-run`（只列表、零 show、零寫入）與 `in_scope` 行；`role-not-in-listing` 提示 | §2.5、§2.6、C-14、C-18 |
| 低-2 | 範圍鍵與 `schema_version` 同一個交易寫入；C-12 | §2.3、§4、C-12 |
| 低-3 | dst 不在 M 的 E1 邊，`evidence` 存 NULL；C-4 斷言 | §3.2 第 4 步、C-4 |
| 低-4 | `ScopeExcluded` 獨立例外與 handler，stderr 字串寫死；多 role 的保守語意寫明 | §2.4、C-17 |
| 低-5 | 環境變數的邊界規則寫死（空白、結尾逗號、空值、大小寫、重複、`agora:` 前綴、命令列給了就不讀）；role 字元集的理由 | §2.1、§2.2、C-2 |
| 低-6 | E2 的說法改成「冗餘相同，成環在時鐘不一致且經範圍外節點時可能不同」；C-5 加跨 role 的 E1 | §3.2 第 4 步、C-5 |
| 低-7 | 舊檔遷移案（C-10）；C-4 擴到所有表；`ScopeError` 在任何寫入之前丟（C-11），參與計算的列不含 `missing_in_cloud`；C-5 的比較範圍與名額寫明；`--all` 不印新行 | C-4、C-5、C-10、C-11、C-13 |
| nit | `retrieve → scope` 保留（範圍字串只有一個解析處），理由寫明 | §5 |
| J-2 | 兩個規則都實作，切換點是 `scope.ROLE_RULE`，規則寫進 meta、換了就重建 | §0、§3.1 第 4 步、§10 |

## 13. v3 修訂對照（REVIEW-833-design-2.md）

| 項 | 處理 | 位置 |
|---|---|---|
| 中-1 | 退出範圍改用新的 `store.descope`：刪該節點的資料、`src=` 它的邊與指向它的衍生邊；別人指向它的 `derive` 邊保留、`evidence` 改 NULL；指向它的衍生邊由 `rebuild_edges` 重算。新增 C-19（P1 退出又回來，P2→P1 還在，P2 不重 show） | §3.2 第 2 步、§5、C-19 |
| 低-1 | 順序寫死（C-D3 標記 → 算 M → 退出範圍 → 取內容 → 邊）；`in_scope`、`show` 候選與退出範圍判斷用 `M_listed`，橋只參與連通性 | §3.1 第 5 步、§3.2 開頭 |
| 低-2 | 寫明 dry-run 不含軟刪的橋，`in_scope` 是乾淨狀態下的範圍 | §2.5 |
| 低-3 | `index_scope_rule` 只在範圍含 `role:` 時寫與比；`all`／只有 `ulid:` 的寫 `-`；C-9、C-16 補斷言 | §2.3、C-9、C-16 |
| 低-4 | 寫明軟刪節點是「範圍外內容不留」唯一的例外窗口（最多 30 天）；只有 `ulid:` 的範圍不檢查 `parents` | §3.1 第 3 步、§3.2 第 2 步 |
| 低-5 | 「各只留一份」改成「`roles_of` 與驗證版 ULID 解析各一份」，剝前綴的小函式仍有兩份，寫明原因 | §5、§10 |

## 14. v4 修訂對照（REVIEW-833-impl-3.md W-1／W-2／W-3、ARCH-833-w3.md）

| 項 | 處理 | 位置 |
|---|---|---|
| W-1 | 不寫程式處理；「不宣稱的部分」寫明沒有 `PRAGMA secure_delete` 的版本寫過的檔不在保證內，並說明哪些檔會中招與處置 | §3.2 第 2 步「位元組層」 |
| W-2 | 拿掉「先設選項再 optimize」的兩段式升級；刪除與待清旗標同一個交易，`optimize` 與清旗標同一個交易，中斷後下次開檔重做 | 同上、`store.scrub_fts` |
| W-3 | 不再依賴 FTS5 `secure-delete` 選項，拿掉版本守門；版本下限回到 #738 原要求，記憶體安全修補由平台負責 | 同上、README |
