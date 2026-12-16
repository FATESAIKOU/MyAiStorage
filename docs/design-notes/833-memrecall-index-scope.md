# #833 `memrecall index` 的唯讀範圍參數（設計 v1）

- 工單：MyAiStorage#833（c）。來源：PMO 12-16 裁定 (a)（MyPMO#730 N1 驗收前置）：加唯讀範圍參數，全庫索引在這之前一律不跑。
- 寫法：作者模式（架構師親寫）；核准要非作者審查（照 §10 的架構清單）。
- 依據：#738 設計 `docs/design-notes/738-memrecall.md`（C-1～C-30、C-D1～C-D6、R-11、R-14）與現行 `src/memrecall`。
- 本文契約編號 C-1～C-15 是 #833 自己的；引用 #738 的契約一律寫成「#738 C-22」這種形式。

## 0. 判斷點（作者提議、PM 未指示；請 PM 逐條決定）

| # | 問題 | 建議 | 另一個選項 |
|---|---|---|---|
| J-1 | 沒給範圍時怎麼辦 | **拒絕（exit 2），什麼都不做**；全庫要明示 `--all` | 保留今天的全庫行為（違反 fail-safe）；或連 `--all` 都不提供，等本人另行授權 |
| J-2 | `--role R` 的範圍定義 | **#738 §3.4 的角色樹**（`graph.role_tree`）：帶 `role:R` 的節點，加上經 E1（雙向）、只走過「沒有 role tag 或帶 R」的節點能到的節點。與 `find --scope role` 的定義相同，所以 R 樹內的 E1／E2 與全庫索引限縮到 R 樹的結果一致 | 只取祖先：帶 R 的節點，加上沿 E1 往上（只走過 compliant 節點）的祖先。隱私面更窄，但未帶 tag 的 fork 子（#738 C-9 刻意要找得到的「驗證前的 T」）會進不了索引，E2 的冗餘判斷也可能和全庫不同。見 R-2 |
| J-3 | 範圍外的列 | **完全不進索引**（沒有節點、沒有 title／tags） | 只留 metadata 節點（title 與 tags 會留在本機索引；即使經過 credscan 也擴大了留存面） |
| J-4 | 同一個狀態目錄換範圍 | **重建**：沿用 #738 C-26 的 `.new`＋`os.replace`；一個索引檔只有一個範圍，不混用 | 累加成聯集（要記錄每個節點屬於哪個範圍、要處理退出範圍，複雜而且難以標示） |

## 1. 現況（先重現）

### 1.1 重現（假 agora CLI＋隔離暫存目錄，2026-12-16）

做法：探針放在 repo 外（`MyAiStorage-team/probe-833/test_zz_probe833_tmp.py`），跑的時候暫放 `tests/unit/`，用 `_memrecall_world.py` 的 `world` fixture（假 agora＝`tests/fakes/fake_agora_cli.py`，argv 記進 log）；同一個行程內先 assert 狀態目錄與 `HOME` 都在 `tmp_path` 底下，跑完已刪。

listing 的內容：`A`（無 tag，P1 的父）、`P1`、`P2`（`role:mas-pm-w1`，P2 的父是 P1）、`O1`、`O2`（`role:other-pm-w2`）、`X`（無 tag、無關，私人）。跑 `memrecall index --once`，原樣輸出（`probe-833/probe.log`）：

```
memrecall index --once exit=0
fetched: 6
...
agora argv log (search + show calls):
  search session --json --fingerprint --no-sync
  show session agora:01JB0000000000000000000001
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

由此確認的事實：

1. 今天的 `index` 對**每一列**都 `show`（6／6，只受 `MEMRECALL_MAX_SHOW_PER_RUN` 限量），別的 role 與無關私人 session 的內容都進了 FTS。
2. 今天沒有 `--role`，給了會是用法錯（exit 2）。

### 1.2 讀碼

- 一輪的流程：`src/memrecall/indexer.py:82` `rows = cli.list_sessions()` → `:93-102` 刪除標記 → `:106` `chosen = _choose_fetches(store, by_ulid, max_show, rnd)` → `:107-121` 對**每一列**判斷 `_needs_show`，選中的就 `_index_one`；`:265` `header, body = cli.show_session(row["id"])`；`:312` `store.replace_chunks(ulid, chunk_text(body))`（chunks 與 FTS）。
- `_choose_fetches`（`indexer.py:152-176`）只按健康／失敗與名額挑，不看 role。
- **角色樹只要 metadata 就算得出來**：agora 的 `search --json` 每一列都帶 `parents` 與 `created_at`（`src/agora/cli.py:745-746` `row["parents"] = agora.get("parents") or []`、`row["created_at"] = _created_at_utc(...)`），`tags` 也在列上（`cli.py:729`）。所以範圍可以在 `show` 之前，用列表算出來（`graph.role_tree`，`src/memrecall/graph.py:180-193`，純函式）。
  - 推論：memrecall 今天的 E1 是從 `show` 的 header 拿 `parents`（`indexer.py:273`），與列表的 `parents` 是同一個 header 欄位。
  - 假 agora 今天的列沒有 `parents`／`created_at`（`tests/unit/_memrecall_world.py:43-46`），要補。
- `index` 子命令只有 `--once`（`src/memrecall/cli.py:21-22`）；`max_show` 在取鎖之前驗（`cli.py:67-72`）。
- 索引檔的 `meta` 是鍵值表（`store.py:44`），加一個鍵不改表結構。

## 2. 介面

### 2.1 指令

```
memrecall index [--once] (--role <id>)... [--only <ULID>]...
memrecall index [--once] --all
```

- `--role <id>` 可重複，範圍是各角色樹的聯集。`<id>` 是完整的 role 值（`role:` 後面那段），字元限 `[A-Za-z0-9._-]`，長度 1～128；不合法→exit 2。
- `--only <ULID>` 可重複，就是那些 session（**不擴展**祖先或子孫）。接受 `agora:` 前綴；格式不合法→exit 2。
- `--role` 與 `--only` 可以同時給，範圍取聯集。
- `--all`＝今天的全庫行為（J-1）。與 `--role`／`--only` 互斥，同時給→exit 2。
- **都沒給**（也沒有 §2.2 的環境變數）→ **exit 2**，stderr 是 `memrecall: index needs a scope: --role <id> / --only <ULID> (or --all for the whole library)`。這時不取鎖、不開索引檔、不呼叫 agora（同 `max_show` 的驗證時機，`cli.py:67-72`）。

### 2.2 環境變數（給日後的常駐索引器，#738 R-14）

- `MEMRECALL_INDEX_SCOPE`：逗號分隔的項目，每一項是 `role:<id>`、`ulid:<ULID>`，或單獨一個 `all`（`all` 不能和其他項目並用）。例：`MEMRECALL_INDEX_SCOPE=role:myaistorage-pm-w1`。
- 優先序：命令列給了任何範圍旗標，就**完全**以命令列為準（不與環境變數合併）；沒有才讀環境變數。值不合法→exit 2（不退回預設）；空字串視同未設。
- 不新增設定檔：memrecall 目前沒有設定檔，常駐時由部署端設環境變數即可。

### 2.3 範圍的正規字串

`scope.canonical()`：`all`，或排序、去重後的 `role:<id>`／`ulid:<ULID>` 以逗號連接（例：`role:a,role:b,ulid:01J…`）。它寫進索引的 `meta.index_scope`，也是 `status`／`find` 印出來的字串。

### 2.4 `status`／`find`／`neighbors` 怎麼標示

- `status` 在既有輸出**最後**多一行 `index_scope: <canonical>`。舊索引檔沒有這個鍵時印 `index_scope: all`。
- `find`／`neighbors` 的文字輸出：範圍不是 `all` 時，在 `NOTICE` 之前多一行：`索引範圍：<canonical>（範圍外的 session 不在索引裡；空結果不代表全庫沒有相關）`。
- `--json` 多兩個頂層鍵：`"index_scope": "<canonical>"`、`"scoped": <bool>`（`all` 時為 false）。只加鍵，不改既有鍵（#738 C-30 的鍵照舊）。
- `find --scope role --role Y`：Y 不在索引的 `role:` 項目裡（範圍為 `all` 時不算），就 **exit 3**，stderr `memrecall: index-scope-excludes role:Y (index covers <canonical>)`。理由：這時空結果一定會被讀成「沒有相關」，而記憶層其實答不了（#738 C-11 的 fail-open 語意）。`--scope all` 在有範圍的索引上照常回答，並帶上述標示。
- `--from`／`neighbors` 的 ULID 不在索引：照 #738 C-30 的 `from-not-indexed`（exit 0），文字與 JSON 同樣帶範圍標示。

## 3. 範圍的語意（哪些 session 會被 `show`）

每一輪：

1. **列表照舊整份讀**：`search … --no-sync`，argv 不變（#738 C-12）。列表失敗→照今天，什麼都不改。
2. **算範圍成員 M**：只用列表的 metadata，不呼叫 `show`。
   - 節點集合是列表中 `missing_in_cloud` 不為 true 的列。每列的 roles 取 `tags` 裡的 `role:` 值（`indexer.roles_of`）；E1 取每列 `parents` 的 id（`graph.derive_e1` 的同一套解析）。
   - `M = ⋃_R graph.role_tree(R, nodes, e1) ∪ {--only 且在列表中的 ULID}`；範圍是 `all` 時 M＝全部列。
   - 範圍不是 `all`、而任一參與計算的列沒有 `parents` 鍵或它不是 list → 整輪 `Unavailable`（exit 3，`memrecall: agora listing has no parents; a scoped index needs a newer agora`），什麼都不寫，也不呼叫 `show`。
   - `--only` 的 ULID 不在列表→stderr `memrecall: only-not-listed <ULID>`，其他照常。
3. **刪除與退出範圍**（#738 C-D3 只在整份列表讀成時才做，第 1 步已保證）：
   - 節點的列不在列表或 `missing_in_cloud`→照 #738 C-D3 軟刪（保留 30 天）。
   - 節點的列**在**列表、但不在 M（例如 tag 改成別的 role、parents 改了）→**立刻硬刪**（`store.hard_delete`：chunks、FTS、node_roles、refs、它的邊一起刪），計入 `descoped`。不軟刪的理由：軟刪會保留內容 30 天，與「範圍外內容不留在索引」相違。
4. **取內容只看 M**：`_choose_fetches` 與逐列迴圈只走 M 裡的列，所以範圍外的列：
   - 一次 `show` 都不呼叫（只取 header 也不行；membership 已經從列表算出來了）；
   - 沒有節點、沒有 title／tags、沒有 chunks、不進 FTS（J-3）；
   - 不佔 #738 C-22 的名額，也不會被標成 `deferred`。
5. **邊**：`rebuild_edges` 照舊只用存在的節點（`store.graph_input`），所以：
   - E2 只在範圍內的節點之間算。`--role R` 時，R 樹對「compliant 節點的 E1 路徑」是封閉的（`role_tree` 的定義：任何一條 compliant 路徑上的節點都已在樹內），所以 R 的 E2（含冗餘與成環判斷）與全庫索引限縮到 R 樹的結果相同。這是推論，由 C-5 的測試釘住。
   - E1 的 dst 可能在範圍外：存成懸空邊，#738 已容許（`store.all_edges` 不檢查端點）。
   - E3 指向範圍外的 ULID：`derive_all` 本來就丟掉 target 不是節點的 cites；refs 表仍記著 ULID 字串（不是內容）。
   - `--only` 的集合不一定封閉，E2 可能與全庫不同；文件註明，不保證。
6. `index` 的 stdout 在既有各行**之後**多一行 `descoped: <n>`。

## 4. 與 #738 既有契約的相容

| 契約 | 影響 |
|---|---|
| #738 C-12（唯讀、`--no-sync`） | 不變：列表 argv 相同；`show` 只對 M |
| #738 C-22（名額） | 名額照舊，只在 M 裡分配；健康／失敗輪轉不變 |
| #738 C-D3（刪除） | 軟刪規則不變；新增「在列表、不在範圍」→ 立刻硬刪（只在列表整份讀成時） |
| #738 C-16（折疊） | 不變；只會折疊範圍內的節點（範圍外的同 body 副本不在索引） |
| #738 C-23（`schema_version`） | **表結構不變，`SCHEMA_VERSION` 不加**；範圍放在 `meta.index_scope`（新鍵）。舊檔沒有這個鍵＝`all` |
| #738 C-26（重建原子） | 換範圍（J-4）走同一條路：`meta.index_scope` 與這次的正規字串不同（舊檔沒有這個鍵視為 `all`）→ 在 `.new` 重建，這一輪列表成功後才 `os.replace`；列表失敗→舊檔位元組不變，`find` 照舊答、標示舊範圍 |
| #738 C-27（唯讀開檔） | `status`／`find` 只讀 `meta.index_scope`，不寫 |
| #738 C-28（互斥） | 不變；範圍在取鎖之前驗 |
| #738 C-9（role 走訪） | `--role R` 的索引裡，`find --scope role --role R` 的結果與全庫索引的 R 部分相同（J-2 選 A 時） |

## 5. 模組切割與依賴

| 模組 | 改動 | 職責 | 不做 |
|---|---|---|---|
| `scope.py`（新，純函式，估 80～120 行） | 新增 | `Scope`（roles、only、all）；`from_args`／`from_env`（驗證、正規字串）；`members(rows) -> set[str]`（用 `graph.role_tree`／`graph.derive_e1`；缺 `parents` 時丟 `ScopeError`）；`covers_role(canonical, role)` | 不讀檔、不碰 store、不呼叫 agora |
| `indexer.py` | `run_index(store, cli, *, scope, …)`：`scope` 為**必填關鍵字** | 算 M、退出範圍硬刪、只對 M 選名額與 `show`、結果多 `descoped` | 不決定預設範圍 |
| `store.py` | `SCOPE_META = "index_scope"`；`Store(state_dir, …, scope: str \| None = None)`：寫入端傳 `scope` 時，`meta.index_scope` 不同（缺鍵＝`all`）就走 C-26 的重建；新檔寫入這個鍵 | 只存字串 | 不解析範圍 |
| `retrieve.py` | `Found` 加 `index_scope`；render 加標示；role 查詢不在範圍→`StateDirError` 的子類 `ScopeExcluded`（CLI 回 3） | 讀 `meta.index_scope` | 不寫 |
| `cli.py` | `index` 的 `--role`／`--only`／`--all`；環境變數；取鎖前驗；`status` 多一行 | 組合 | — |
| `tests/unit/test_memrecall_deps.py` | `ALLOWED` 加 `"scope": {"graph"}`；`indexer`、`retrieve`、`cli` 各加 `scope` | — | — |

依賴方向：`scope → graph`；`indexer → {agora_cli, store, graph, scope}`；`retrieve → {store, graph, scope}`；`cli → {indexer, retrieve, store, agora_cli, scope}`。無環，memrecall 仍不 import agora（#738 C-17）。

## 6. 契約（每條一個轉紅測試）

測試放 `tests/unit/test_memrecall_scope_833.py`（`import _guard`），沿用 `_memrecall_world.py`：

- `World.put` 的列要像真的 agora 一樣帶 `parents`（`[{id, raw_md5}]`）與 `created_at`；新增 `World.put(..., row_parents=False)`，用來做「舊 agora 的列」。
- 「範圍外一次 `show` 都沒有」一律用假 agora 的 argv log 斷言。
- 共用的 fixture 圖：`A`（無 tag）←`P1`(R)←`P2`(R)←`F`（無 tag 的 fork 子）；`O1`←`O2`（role:Q）；`X`（無 tag、無關）。

| # | 契約（輸入→輸出） | 轉紅測試 |
|---|---|---|
| C-1 | 沒有範圍（沒有旗標、沒有 `MEMRECALL_INDEX_SCOPE`）→ exit 2，stderr 含 `--role`；argv log 沒有任何呼叫、`index.lock` 與索引檔都沒被建立 | 把預設改回 all 即紅 |
| C-2 | 參數驗證：`--all --role R`、`--role 'a b'`、`--role ''`、`--only notaulid`、`MEMRECALL_INDEX_SCOPE=all,role:R`、`MEMRECALL_INDEX_SCOPE=x:y` → exit 2，什麼都沒做；命令列優先：環境變數是 `role:Q`、命令列是 `--role R` → 只 show R 樹 | 六案 |
| C-3 | **範圍外的 `show` 一次都沒有**：`--role R` → argv log 的 `show` 集合恰好是 {A, P1, P2, F}；O1、O2、X 的次數都是 0 | 把成員判斷拿掉、或改成在名額之後才篩即紅 |
| C-4 | **範圍外的內容不進 FTS**：同上之後，`fts_hits` 查 O1／O2／X 的 body 片段都是空；`nodes` 表沒有 O1／O2／X 的列（沒有 title、tags） | 讓範圍外的列建 metadata 節點即紅 |
| C-5 | 範圍內的召回與走訪：`find "<P1 的片段>"` 命中 P1；`find --from P1 --hops 1` 經 E1 雙向找到 A 與 F（#738 C-9）。另建一個 `--all` 的索引，兩邊限縮到 R 樹的 E1／E2 邊集合（`edge_rows`）完全相同（含 dropped） | 把成員改成「只取祖先」即紅（F 不見、或邊集合不同） |
| C-6 | 名額：`MEMRECALL_MAX_SHOW_PER_RUN=1`，範圍內 4 列 → 第一輪 `show` 1 次且是範圍內的；範圍外的列沒有 `deferred` 節點；4 輪之後範圍內全部 `active` | 名額算進範圍外的列即紅 |
| C-7 | 退出範圍：第一輪 P2 在範圍內；第二輪把 P2 的 tag 改成 `role:Q`（列還在）→ P2 的 node、chunks、FTS、node_roles、refs、邊都不見，stdout 有 `descoped: 1`；P2 的 `show` 次數不增 | 改成軟刪即紅（chunks 還在） |
| C-8 | 換範圍（J-4）：先 `--role R` 建好；再跑 `--role Q`：列表之前 `index.sqlite3` 的 sha256 不變；完成後 `meta.index_scope == "role:Q"`，P1 的內容不在 FTS；若第二次的假 agora 列表失敗 → exit 3，舊檔位元組不變，`status` 仍印 `index_scope: role:R` | 改成就地累加即紅 |
| C-9 | 舊 agora：`--role R`，任一列沒有 `parents` → exit 3、stderr 含 `has no parents`；沒有任何 `show`；索引檔位元組不變（新建的情況則不 `os.replace`） | 缺 `parents` 時當成空 list 即紅（會漏掉祖先） |
| C-10 | `status`：`--role R` 建的索引印 `index_scope: role:R`；沒有 `index_scope` 鍵的舊檔印 `index_scope: all`；既有各行的順序與內容不變 | 兩案 |
| C-11 | `find` 標示：`--role R` 的索引，文字輸出有 `索引範圍：role:R` 一行；`--json` 有 `"index_scope": "role:R"`、`"scoped": true`；`--all` 的索引是 `"scoped": false`、文字沒有那一行；`find --scope role --role Q` → exit 3、stderr 含 `index-scope-excludes role:Q`；`neighbors` 同樣帶標示 | 五案 |
| C-12 | 環境變數：`MEMRECALL_INDEX_SCOPE=role:R` 的效果與 `--role R` 相同（argv log 的 `show` 集合相同）；`=all` 與 `--all` 相同 | 兩案 |
| C-13 | `--all`＝今天：既有 `test_memrecall_*.py` 全部照過（測試的 `World.run` 改成明示 `scope=Scope.all()`）；`--all` 的 argv log 與改動前相同 | 既有回歸 |
| C-14 | `--only`：`--only P1` → `show` 恰好是 {P1}（不擴展到 A、P2）；`--only <不在列表的 ULID>` → stderr `only-not-listed`、exit 0、沒有那個 ULID 的 `show`；`--role R --only X` → R 樹加上 X | 三案 |
| C-15 | 表結構：`store.SCHEMA_VERSION` 不變；`index_scope` 只在 `meta`；`run_index` 不給 `scope` → `TypeError`（必填，函式層沒有預設） | 給 `run_index` 預設 all 即紅 |

測試策略：都是單元測試（假 agora、隔離目錄）；不連 Drive、不讀真資料。驗收門檻由 PM 定。N1 驗收（worker-2301、`role:myaistorage-pm-w1`）在合併之後，由 PM 依 #833 做。

## 7. PR 切分

**一個 PR**：`scope.py`、indexer／store／retrieve／cli 的改動、假 agora 的列加 `parents`／`created_at`、deps 守門的 `ALLOWED`、新測試檔、既有測試的 `World.run` 改成明示 `scope`、README 與 `skills/session-recall/SKILL.md` 補範圍標示的讀法（「`scoped: true` 時空結果不代表全庫沒有相關」）。

合併之後 main 不會更糟：唯一的行為變化是「沒給範圍就拒絕」。repo 裡沒有其他程式呼叫 `memrecall index`（`grep` 過：只有測試與文件），也沒有已部署的常駐索引器（#738 R-14 未部署，推論）。估：`scope.py` 80～120 行，其他各 10～60 行，測試 300～450 行。

## 8. 風險與未決

- **R-1 列表的 `parents` 正確性**：範圍完全取決於本機 agora 索引裡的 `parents`。本機索引落後（他機新建的 session 還沒同步進來）時，那些 session 不在列表，本來就不會被索引；同步後下一輪補上。
- **R-2 角色樹包含沒有 tag 的節點**（J-2）：R 樹會包含 R 節點經沒有 tag 的節點連到的一切，包括：沒有 tag 的 fork 子（本人私下接續 PM 對話的分支也算）；沒有 tag 的 merge，以及它沒有 tag 的其他來源。這是 #738 §3.4 的既有定義，`find --scope role` 本來就會回傳；但對索引來說，代表這些內容會被讀取、切塊、存進本機索引（0600、不外送）。若 PM／PMO 認為這仍太寬，選 J-2 的「只取祖先」，代價是 C-5 的 E2 等價與 fork 子召回不成立。
- **R-3 換範圍會丟掉舊索引**（J-4）：同一個狀態目錄輪流跑兩個範圍，每次都會重建，名額會一直花在重取上。對策：不同範圍用不同的 `MEMRECALL_STATE_DIR`，寫進 README。
- **R-4 `show` 的同步副作用**（#738 R-11）不變；範圍只會讓 `show` 變少。
- **R-5 舊 agora**：列表沒有 `parents` 時拒絕（C-9），不猜。
- 未決：J-1～J-4（PM）；J-2 牽涉隱私面，建議經 PMO 向本人確認。
- 沒驗：真 agora 的列表在 9,700 列規模下算成員的時間（純記憶體 BFS，推論很快）；真資料的角色樹大小。

## 9. 被捨棄的方案

- **先 `show` header 再判斷範圍**：要對範圍外的列呼叫 `show`，違反「範圍外一次都不 show」；而且沒有必要，列表已經有 `parents`。
- **範圍外留 metadata 節點**（J-3 的另一案）：title／tags 也是別人的資料；查詢端不需要它們（範圍外的節點本來就不該回傳）。
- **在 agora 端加 `search --filter` 縮小列表**：角色樹需要整份圖（祖先可能沒有 tag），而 C-D3 也要整份列表才能標刪除；縮小列表做不到。

## 10. 架構清單（非作者審查照這份審）

- 模組切割：範圍的解析與成員判斷在 `scope.py`（純函式，只依賴 `graph`）；indexer 只用 M 過濾；store 只存字串；retrieve 只讀與標示；cli 組合。
- 介面：`index` 的三個旗標與一個環境變數；`status`／`find`／`neighbors` 的輸出各多一行或兩個 JSON 鍵（只加不改）；exit 碼不新增（2／3 照 #738 的語意）。
- 依賴方向：見 §5，無環，`test_memrecall_deps.py` 的 `ALLOWED` 同步更新。
- SOLID：
  - 單一職責：範圍語意集中在 `scope`。符合。
  - 開放封閉：#738 的契約都不改語意，只多一層過濾；`--all` 保留原行為。符合。
  - 里氏替換：不適用。
  - 介面隔離：`run_index` 只多一個必填關鍵字。符合。
  - 依賴反轉：成員判斷吃純資料（列表的 dict），測試用假 agora。符合。
- 契約 C-1～C-15 與 §6 一一對應。

## 11. 架構文件

本 commit 不改 `docs/architecture/*`。設計核准後，實作 PR 合併時由架構師在總圖的模組地圖補 `scope.py`、依賴方向補 `scope → graph`、公開介面補 `index` 的旗標與 `MEMRECALL_INDEX_SCOPE`；決策清單加一條（範圍＝角色樹、範圍外不進索引、一個索引檔一個範圍、預設拒絕）。
