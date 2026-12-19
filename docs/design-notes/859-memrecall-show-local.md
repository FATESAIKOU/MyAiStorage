# #859 memrecall 取內容改用 `agora show session <id> --local-only`（設計 v1.1）

- 工單：MyAiStorage#859（d）。來源：#854 量測（worker 2301，真 Drive 唯讀）：一輪 `memrecall index --role <pm> --once` 16m44.867s，16 個 `show session` 各 60.22～60.29 s（每個都把 #744 的 60 秒遠端期限用完才回本機版本）；同一 session `show --local-only` 0.128 s。數字出自 #854 的量測留言，**未獨立複驗**；「用完期限才回本機版本」的機制與讀碼一致（`src/agora/cli.py:3535-3543` `RemoteStop` 時本機有就照本機回、記下 `timed_out`）。
- 寫法：作者模式（專案架構師親寫，claude-opus-5-5）；核准要非作者審查（照 §11 的架構清單）。
- v1.1（12-19）：依非作者審查（claude-sonnet-5-5；中 3、低 8，無結構阻擋）修正 C-859-4、-5、-10 的可驗證欄與改壞點、§3.1 的成立範圍、§8.1 的轉紅要求、§8.3 的改法與行號；並寫入 PM 對 Q-1～Q-5 的決定（§9）。
- 依據（讀碼以 main `29233158` 為準）：#738 設計 `738-memrecall.md`（C-12、C-15a、C-20、C-22、R-11、§9.3）、#833 設計 `833-memrecall-index-scope.md`、#744 設計 `744-show-deterministic.md`（C-1～C-9；`:45` 寫明 #738 可改用此模式、miss 當不可用）、decisions D-65／D-833-1、#852 契約測試。
- 契約編號 C-859-1～C-859-10 是本單自己的；引用別單的寫成「#738 C-22」「#744 C-4」。
- 標示：「讀碼」附檔案與行號；「推論」是由讀碼推出、沒跑過；「未驗」是沒有證據。

## 0. 一頁摘要

- `AgoraCli.show_session` 的 argv 從 `show session <id>` 改成 `show session <id> --local-only`；列表 argv（`LIST_ARGS`）不變。memrecall 對 agora 的兩個呼叫從此**都不連網**。
- 唯讀守門由「子指令在白名單」收緊成「**argv 恰好是兩種形狀之一**」（C-859-3）：不帶 `--local-only` 的 `show`、`--remote`、多出的旗標，一律在起子行程前 `ValueError`。
- `--local-only` 的 body 不做換行正規化（plain `show` 會），所以 `AgoraCli` 自己把 CRLF／lone CR 轉成 LF（C-859-4），讓 `body_sha256` 與 #738 C-15a 的口徑不變、既有索引不因換路徑而整批重切。
- exit 9／10 **不另分辨**（PM 決定 Q-1 A）：與其他非 0 一樣是 `ShowFailed` → `unindexed`＋`show_failed`，進 #738 C-22 的失敗輪轉（C-859-5）。理由：兩者都會在本機下一次 agora 同步後自己好，重試是對的；每次重試從 60 s 變 0.13 s，「永遠 9」的列每輪最多佔一格、成本可忽略。
- **不做預熱**（C-859-9；PM 決定 Q-2 A，寫進文件）：memrecall 不觸發同步。**單輪可索引的 ID 集合不變**（列表本來就是 `--no-sync`，§3.1）；失去的是 plain `show` 順帶的節流同步，索引的**新鮮度**改由外部同步決定（本機其他 agora 活動或呼叫端先同步，例如 MLP 預熱 MLP#2878；目前有沒有元件定期同步本機，未驗，§3.3）。
- `indexer.py` **零改動**：`show_session` 的回傳形狀與 `ShowFailed` 的語意都不變。實作只動 `agora_cli.py`、假 agora 與測試，加文件同步。一個 PR（PM 決定 Q-5）。
- **合併前提**（PM 決定 Q-3 做）：實作 PR merge 前，在 worker 2301 照 #854 的方法跑一輪，看有沒有 exit 10 的列（R-1）；結果寫進實作 PR（§9）。

## 1. 現況（讀碼）

- `src/memrecall/agora_cli.py:22` `LIST_ARGS = ("search", "session", "--json", "--fingerprint", "--no-sync")`；`:23` `READ_ONLY_SUBCOMMANDS = frozenset({"search", "show"})`；`:88-90` `_run` 只檢查 `args[0]` 在白名單；`:95-96` 任何非 0 → `Unavailable(f"agora {args[0]} exited {rc}")`；`:116` `show_session` 送 `("show", "session", agora_id)`；`:117-122` 非 0、切不開、YAML 壞都變成 `ShowFailed`。
- `src/memrecall/indexer.py:326-331`：`ShowFailed` → `upsert_node(state="unindexed", note="show_failed")`，下一輪重試；`:208-211` `_is_failed`、`:214-238` `_choose_fetches`（#738 C-22：每輪 ≤ N 次 `show`，有失敗列時保留 1 格給失敗輪轉，依 `last_try_round` 由小到大）。
- agora plain `show`：`src/agora/cli.py:3529-3583` `cmd_show` 先 `_sync_for`（`:3534`），header 取自 index（`:3557` `_header_for` → `store.py:4099-4101` `Index.header`），body 取自 mirror 的 `read_text`（`cli.py:523-525` `_body_for`，Python 通用換行：CRLF、lone CR → LF）。
- agora `show --local-only`：`cli.py:4165-4168` 在 `recover_pending` 之前早分派到 `cmd_show_local_only`（`:3605-3659`）：`:3630` 讀 mirror 的 `session.md` **位元組**，`:3639` `decode("utf-8")` 後 `split_document`、`dump_document`——**不轉換行**；`:3641` header id 要等於正規化 id，否則 exit 10；缺檔 exit 9（`:3631-3635`）；stderr 另印 `agora-local-status` 行（`:3654`、`:3657`）。退出碼常數 `src/agora/exit_codes.py:15-16`（9＝local-miss、10＝local-error）。
- 列表 `search --no-sync`：`cli.py:622` 只開 `store.Index(paths)`，不同步；列只來自 index（`:645` `index.search(...)`）。
- index 與 mirror 的先後：`store.remember`（`store.py:1819-1849`）先 `copy_atomic` 進 mirror（`:1834`），再寫 index（`:1843`）；`sync` 對 mirror 缺檔或 md5 不符的列重新下載（`store.py:2092-2094`）；index 可由 mirror 重建（`store.py:4018`）。

## 2. 模組切割（不新增模組）

| 模組 | 本單改什麼 | 不做什麼 |
|---|---|---|
| `memrecall.agora_cli` | `show_session` 的 argv 加 `--local-only`；`_run` 的守門改成 argv 形狀檢查；body 換行正規化；模組 docstring 改寫 | 不讀 stderr 的 `agora-local-*` 機器行；不呼叫 `capabilities`；不加新的公開方法 |
| `memrecall.indexer` | **不改** | 不分辨 9／10；不預熱；不改 #738 C-22 的名額規則 |
| `tests/fakes/fake_agora_cli.py` | `show` 帶 `--local-only` 時照真 agora 不轉換行；plain `show` 維持轉 LF | 不模擬 stderr 狀態行 |

## 3. 判斷與理由

### 3.1 單輪可索引的 ID 集合不變，新鮮度會變差（推論，讀碼支撐）

**成立的範圍是「單輪可索引的 ID 集合」。** memrecall 要 `show` 的 ID **只來自** `search --no-sync` 的列表，而列表只讀本機 index（`cli.py:622`）。index 的列都由 mirror 的文件寫入（`store.py:1834` 先 mirror、`:1843` 再 index；`sync` 的 `store.py:2103` 也是先有本機檔再 `put`；重建從 mirror 來，`:4018`；拿掉也是兩邊一起：`store.py:4520-4521` 先 `index.drop` 再刪 mirror 檔、`:4640-4643` `forget_local` 同時 `Index.drop` 與 `rmtree`；`sync` 對 mirror 缺檔的列重下，`:4504`）。所以「列表有、mirror 沒有」只在少數競態下出現（列表與 `show` 之間該 session 被移出 mirror，例如 G3 的未完成 raw `store.py:2100-2102`、手動刪檔）。「另一台機器才有的 session」本機 index 也沒有，今天就不在列表裡——**#854 擔心的冷機缺口是列表的缺口，不是 `show` 的缺口**，改 `--local-only` 不讓它變大。

**不成立的是長期新鮮度。** 真正改變的是**副作用**：今天每個 plain `show` 會順帶做一次（節流的）整庫同步，把雲端新 session 帶進本機 index，下一輪列表就看得到；改 `--local-only` 後 memrecall 不再順帶同步，新鮮度完全取決於本機其他 agora 活動（存檔、`continue`、不帶 `--no-sync` 的 `search`、MLP 預熱）。§3.3 決定不在 memrecall 補回這個副作用。這帶出一條外部依賴：**誰**定期讓本機 index／mirror 追上雲端。只跑 `memrecall index`、沒有其他 agora 活動的機器，索引會停在舊的；目前有沒有元件在做，**未驗**（MLP#2878 在別的 repo）。所以本單只說「單輪 ID 集合不變」，不說「覆蓋不縮小」。

### 3.2 exit 9／10 不另分辨（C-859-5）

- 9（mirror 沒有這份）：列表有、mirror 沒有 → 下一次本機 `sync` 會因缺檔重新下載（`store.py:2092-2094`），或該列從列表消失（C-D3 照常標刪）。重試是對的。
- 10（讀不了／header 不一致）：mirror 檔 md5 與 Drive 不符時 `sync` 會重新下載（同上）。重試也是對的。已知會「永遠 10」的情況：header `id` 沒有 `agora:` 前綴的舊格式（#744 C-3 標未驗；`header.upgrade` 只升級有前綴的，`header.py:72`），plain `show` 讀得到、`--local-only` 讀不到——這是本單唯一可能的覆蓋退步。非作者審查在副本重現了機制：mirror 的 header 改成 `id: <ULID>` 後 `--local-only` exit 10、plain `show` exit 0；整份改成 CRLF 也一樣（R-5）。真資料裡有沒有這種檔，**未驗**；PM 決定 Q-3 做，列為合併前提（§9）。失敗樣式是每輪重試、`status` 一直是「索引不完整」，不是靜默。
- 成本：失敗列走 #738 C-22 的輪轉，每輪至少 1 格（N≥2）。每次重試從 ~60 s 變成 ~0.13 s（#854 單一 session 量測，其他規模未驗），「永遠 9／10」的列不會拖慢一輪。
- 不分辨的代價：`note` 只有 `show_failed`，看不出是 9、10 還是別的。`note` 目前沒有任何輸出會印（`src/memrecall` 只有 `store.py:38` 宣告），所以只影響直接查 SQLite 的除錯。PM 決定 Q-1 A：不分辨。
- **不是刪除訊號**：exit 9 只表示本機沒有（#744 C-4「不表示雲端不存在」）；刪除只看列表（#738 C-D3），本單不改。

### 3.3 不預熱（C-859-9）

選項：(A) 不做，文件化，由呼叫端負責；(B) `index` 加選用旗標，輪首先跑一次不帶 `--no-sync` 的列表；(C) 每輪都先同步。

選 **(A)**（PM 決定 Q-2 A）。(C) 正好把 #854 要拿掉的網路等待放回 twin 切換的等待路徑上（同步可能卡滿期限），而且改壞 #738 C-12「列表一律 `--no-sync`」。(B) 要改 C-12 的列表 argv 固定規則、守門多一種形狀，而需求方（MLP twin 切換）已有自己的預熱單 MLP#2878；等 MLP 實測說預熱不夠再開 d，不先做。(A) 的代價寫進契約與文件：索引新鮮度＝本機 mirror 新鮮度。文件的位置：README「記憶召回」一節與 #738 R-11（§8.3）；目前有哪個元件定期同步本機 agora，未驗，文件只寫「要新就先同步」，不宣稱有人在做。

### 3.4 換行正規化放在 `agora_cli`（C-859-4）

`show_session` 的 docstring（`agora_cli.py:114`）承諾「body as `show` prints it (line ends already LF)」，#738 C-15a、`body_sha256` 與既有索引都建立在這個口徑上。`--local-only` 不轉換行（`cli.py:3630`、`:3639`），若不補，含 CR 的 session 換路徑後 `body_sha256` 改變、整份重切重掃一次，而且 #738 C-15a(1) 的「CRLF 時不等於 `content_fingerprint`」變成相等。正規化規則與 Python 通用換行相同：先 `\r\n` → `\n`，再 `\r` → `\n`（與 `fake_agora_cli.py:39` 同一條）。只對 body；header 由 pyyaml 解析，本來就容忍 CR。歸屬：這是「把 agora 的輸出整理成 memrecall 的形狀」，屬於轉接層 `agora_cli`（與 datetime 正規化 C-24 同類），不放 indexer。另一個理由：credscan 的輸入也是這個 body（`indexer.py:327` 取得、`:359` `credscan.scan(f"{title}\n{meta}\n{body}")`），正規化讓 credscan 吃到的字串與今天逐位元組相同。`show_session` 在 `src/memrecall` 內只有 `indexer.py:327` 一個呼叫端（非作者審查 grep `src/memrecall`、`tests`）。

### 3.5 outbox 窗口（C-859-10；讀碼＋推論）

`cli.py:312` `stage` → `:315` `remember`（`store.py:1819-1849`）之間崩潰：

- **新 session**：只在 outbox，mirror 與 index 都沒有 → 不在 `search --no-sync` 的列表 → memrecall 不會 `show` 它。今天也一樣不在列表；差別只在今天別的列的 plain `show` 會順帶 `sync`，`sync` 對每個 outbox 項目再 `remember`（`store.py:1825` docstring），下一輪就列得到；改後要等本機其他 agora 活動。可接受：屬 §3.3 (A) 的新鮮度代價。
- **既有 session 的寫回**：index 與 mirror 是舊版，outbox 是新版 → 列表該列 `in_outbox: true`、`content_fingerprint` 取 outbox 的新版（#738 §3.3「預篩讀 outbox、`show` 讀 mirror 的差異」）；`--local-only` 回 mirror 的**舊版、exit 0**（不是 9）。非作者審查已在 #852 的夾具上驗過（`store.stage(..., update=True)` 不 `remember`）：該列 `in_outbox: true`、`content_fingerprint` 換新、`updated_at` 仍是 index 的舊值；`--local-only` exit 0 回舊 body。#738 C-20 已處理：`in_outbox` 的列不記 `list_fp`（`indexer.py:342-344`），每輪重 `show`，等下一次 `sync` 把新版 `remember` 進 mirror 後追上。不會把舊內容當成最新而永遠跳過。
- 結論：窗口內最多「暫時是舊版」或「暫時不在列表」，不會錯標刪除、不會卡死。可接受。

## 4. 介面

- `AgoraCli.show_session(agora_id: str) -> tuple[dict, str]`：簽名不變。子行程 argv 固定為 `[*cmd, "show", "session", agora_id, "--local-only"]`。回傳的 body 換行已正規化為 LF；header 的 datetime 正規化不變（#738 C-24）。任何非 0 退出、切不開、YAML 壞、header 不是 mapping → `ShowFailed`（訊息含 `exited <rc>`，非 0 時）。列表給出不合格的 id（空字串或以 `-` 開頭）→ 送出前就 `ShowFailed`（訊息含 id 的 repr）、不起子行程，該列走 `show_failed`，不中斷整輪（`_run` 的守門 `ValueError` 不穿出 `show_session`）。
- `AgoraCli._run(args)`：只接受兩種 argv（C-859-3），其他一律 `ValueError`、不起子行程。
- `AgoraCli.list_sessions()`、`CredScan`：不變。
- 常數：`LIST_ARGS` 不變；`READ_ONLY_SUBCOMMANDS` 由形狀檢查取代（名稱由實作定；守門只在 `_run` 一處）。
- 相容性：memrecall 與 agora 同一個 wheel（`pyproject.toml:30` 同列 `src/agora`、`src/memrecall`），不做 `capabilities` 探測。`MEMRECALL_AGORA_CMD` 指到沒有 `--local-only` 的舊 agora 時，每個 `show` 都非 0 → 全部 `show_failed`、`status` 首行「索引不完整」（fail-closed，不會錯標刪除）。

## 5. 依賴方向

不變：`indexer → agora_cli`，`agora_cli` 只用標準庫＋pyyaml，`memrecall → agora` 只有子行程邊界（#738 §2、C-17；`tests/unit/test_memrecall_deps.py` 的 `ALLOWED` 不改）。不新增模組、不新增邊。與總圖一致。

## 6. SOLID 與該層級的檢查

- **S**：`agora_cli` 仍是唯一對 agora 的門，argv、守門、輸出整理都在它；indexer 不知道 `--local-only` 的存在。符合。
- **O**：indexer 依賴 `show_session` 的回傳形狀與 `ShowFailed`，兩者都不變，所以 indexer 零改動。符合。
- **L**：假 agora 跟著真 agora 改（`--local-only` 不轉換行），測試替身與真實作的契約一致；#852 契約測試以真 agora 驗。符合。
- **I**：不新增介面。不適用。
- **D**：indexer 透過注入的 `AgoraCli` 取內容（組合根在 `cli`），不變。符合。

## 7. 契約（每條附可驗證與改壞點）

| 編號 | 輸入 → 輸出／錯誤 | 可驗證（測試） | 改壞點（改了應轉紅） |
|---|---|---|---|
| C-859-1 | `show_session(id)` 起的子行程 argv 恰為 `show session <id> --local-only`（id 原樣、旗標在最後）。`run_index` 一輪對每個要取內容的列都只用這個形狀，**零次**不帶 `--local-only` 的 `show` | 改 `test_memrecall_indexer.py:32`：`show` 呼叫一律 `== ["show", "session", f"agora:{u}", "--local-only"]`（現行斷言 `len(c) == 3`，舊碼對新斷言轉紅）；新增：兩輪、多列（含首見、更新、失敗重試）後 argv log 的 `show` 全部帶 `--local-only` | 拿掉旗標；加 `--fingerprint`／`--remote`；只在部分路徑（重試）帶旗標 |
| C-859-2 | 列表 argv 不變，仍是 `LIST_ARGS`（#738 C-12） | 既有 `test_c12_list_argv_is_fixed...` 的 `search` 斷言不改、仍綠 | 動到 `LIST_ARGS` |
| C-859-3 | `_run` 只接受：(a) 恰為 `LIST_ARGS`；(b) 恰為 `("show", "session", <id>, "--local-only")` 且 `<id>` 不以 `-` 開頭。其餘（`show session <id>` 不帶旗標、`--remote`、`--raw`、多一個旗標、`search` 少 `--no-sync`、`capabilities`、任何寫入子指令）→ `ValueError`，**不起子行程** | 新增參數化測試逐一送上述 argv：`ValueError`，且假 agora 的 argv log 為空；`("show","session","--remote","--local-only")` 亦 `ValueError` | 守門退回只看 `args[0]`（plain `show` 會通過而轉紅）；檢查放在 `subprocess.run` 之後 |
| C-859-4 | `show_session` 回的 body：CRLF、lone CR 都轉成 LF（先 `\r\n` 再 `\r`），其餘位元不動；等於同一份 mirror 文件經 plain `show` 印出的 body | **守門**（舊碼上就綠，§8.1）。(1) 假 agora 在 `--local-only` 下照真 agora 不轉換行；既有 #738 C-15a 三種正文（`test_memrecall_indexer.py:85-106`）不改斷言、仍綠；(2) #852 契約測試新增：真 agora 存一份 CRLF＋lone CR 正文，`show_session` 的 body 等於 plain `agora show session <id>` 子行程輸出切出的 body | 對**新實作**改壞（送 `--local-only` 之後）：拿掉正規化（CRLF 時 `body_sha256 == content_fingerprint`，`c15a[cr]`、`c15a[crlf]` 轉紅——非作者審查在副本實測）；只轉 `\r\n`（lone CR 那格轉紅，推論）。實作報告附這兩個紅燈 |
| C-859-5 | `show` 任何非 0（含 9、10、1）→ `ShowFailed`（訊息含 `exited <rc>`）；indexer 照現行：`unindexed`＋`note=show_failed`、`last_try_round` 照記、進失敗輪轉；既有 chunks 與 `body_sha256` 不動；**不標刪除**；下一輪該列再 `show` 成功即回 `active`。註：列表混入不合格 id（空、`-` 開頭）同走此路徑（`ShowFailed`，§4），好的列照常 `active` | **守門**（indexer 本來就把任何非 0 當 `show_failed`，舊碼上就綠，§8.1）。新增 indexer 測試（假 agora `show_exit` 9 與 10 各一格）：一輪後 `state=unindexed`、`note=show_failed`、未 `deleted`、原 chunks 仍可 `fts_hits`；修好後下一輪 `active`。名額不另寫新測試：把既有 `test_memrecall_pr1b.py:171` `test_c22_failed_row_keeps_one_slot_while_healthy_backlog_lasts`（`show_exit=1`）參數化成 `show_exit ∈ {1, 9, 10}`、斷言不改（壞列先單獨失敗一輪；之後 N＝2、10 個健康列時，一輪恰 1 次給壞列、1 個健康列）。若另寫，照 `indexer.py:234-236` 算：壞列排在列表最前、N＝2、三個健康列 → 第 1 輪壞列（還是首見健康列）與 1 個健康列；之後每輪壞列 1 次、健康列 1 個，健康列共 3 輪取完 | 對**新實作**改壞：把 9 當刪除（`state=deleted`）；把 9／10 當永久略過（不再重試）；給 9 開獨立重試路徑而繞過 C-22 名額（參數化那格的 `shows() == 3` 轉紅）。實作報告附紅燈 |
| C-859-6 | （#852 契約，真 agora）`show_session(未知 id)` → `ShowFailed` 且訊息含 `exited 9`；mirror 文件內容壞 → `ShowFailed` 含 `exited 10`。原 `exited 1`（未知 id）、`exited 12`（限流）、`exited 13`（離線）三格改為：即使假 rclone 回 429／離線，未知 id 一律 `exited 9` | 改寫 `test_memrecall_agora_contract_852.py:200-254`（見 §8.2） | 仍走 plain `show`（未知 id 會是 1／12／13） |
| C-859-7 | （#852 契約，真 agora）`show_session` 不碰 Drive：對已 mirror 的 session 與未知 id，假 rclone 的 `calls.log` 前後位元組相同；假 rclone 全部失敗（429）時已 mirror 的 session 仍 exit 0 取得內容 | 新增 `test_show_session_never_calls_rclone`（仿 `:144-150` 的列表那格） | 退回 plain `show`（會同步，`calls.log` 變長） |
| C-859-8 | （#852 契約，真 agora）新路徑上 memrecall 讀的欄位與列表一致：`agora.parents`、正規化後的 `agora.created_at`、`id`、`tags` | 既有 `:155-196` 四格不改斷言，改走 `--local-only` 後仍綠 | 新路徑漏做 datetime 正規化；header 取錯來源 |
| C-859-9 | memrecall 不做預熱：`index` 一輪 agora 子行程恰為 1 次 `LIST_ARGS`＋若干次 C-859-1 形狀，沒有其他 argv；索引新鮮度＝本機 mirror／index 的新鮮度（文件化，§3.3） | 由 C-859-1、C-859-3 的 argv log 斷言涵蓋（一輪的 argv 集合 ⊆ 兩種形狀） | 輪首加一次不帶 `--no-sync` 的 `search` |
| C-859-10 | （#852 契約，真 agora）寫回 stage 後、remember 前（以 `store.stage(..., update=True)` 不呼叫 `remember` 模擬）：列表該列 `in_outbox: true`、`content_fingerprint` 是新版；`show_session` exit 0 回 **mirror 的舊版** body。新 session 只 stage 不 remember：不在列表 | 新增一格。夾具可行：非作者審查已在 #852 的夾具上跑過這個模擬，結果與本條一致（見 §3.5）。不要求對舊碼轉紅（舊碼 plain `show` 會不會先同步取決於節流是否到期，推論） | 把 in_outbox 的列當 miss；`show_session` 改讀 outbox |

## 8. 測試策略與要改的檔

### 8.1 層級與替身（歸架構師；驗收門檻歸 PM）

- indexer 行為（C-859-1、-3、-5、-9）：單元測試，假 agora `tests/fakes/fake_agora_cli.py`＋argv log（`_memrecall_world.py`）。
- 與真 agora 的契約（C-859-4(2)、-6、-7、-8、-10）：`test_memrecall_agora_contract_852.py`，真 `python -m agora.cli`＋假 rclone＋`AGORA_UPLOAD=inline`，照 `AGENTS.md`「測試隔離」。
- **先對舊碼轉紅再實作**：C-859-1、-3、-6、-7（-7 靠未知 id 那一半：舊碼會整份同步、`calls.log` 變長）。
- **守門，不要求對舊碼轉紅**：C-859-2、-8（「不得變紅」）；C-859-4、-5（舊碼上就綠；改壞點是對**新實作**改壞，實作報告附紅燈）；C-859-10（見 §7）。C-859-9 由 -1、-3 的 argv 斷言涵蓋。

### 8.2 檔案清單

- `src/memrecall/agora_cli.py`：docstring（`:1-6`）、守門（`:23`、`:88-90`）、`show_session` argv（`:116`）與 body 正規化。預估淨增 ≤ 15 行（提議值）。
- `tests/fakes/fake_agora_cli.py`：`--local-only` 時不轉換行；`--local-only` 時缺 session 回 **9**（與真 agora `src/agora/exit_codes.py:15` 一致；現在 `:38` 一律回 1，plain `show` 維持 1）；docstring 說明兩種路徑。
- `tests/unit/test_memrecall_indexer.py`：`:32` 改 C-859-1 形狀；`:45-47` 旁加 C-859-3 參數化；加 C-859-5 兩格（或新檔 `tests/unit/test_memrecall_show_local_859.py`，第一行 `import _guard`）。
- `tests/unit/test_memrecall_pr1b.py`：`:171` 那格參數化 `show_exit ∈ {1, 9, 10}`（C-859-5 名額）。
- `tests/unit/test_memrecall_agora_contract_852.py`：
  - docstring `:8-10`：「current behaviour」說明改成本單契約。
  - `:200-203` 未知 id → `exited 9`（經 `show_session`）。
  - `:206-212`、`:215-222` 限流／離線兩格 → 改成「Drive 壞也碰不到：未知 id 仍 `exited 9`、`calls.log` 不變」。
  - `:225-231` 保留（改述：本機版本、不碰 Drive）。
  - `:234-239` `--remote` 那格 → 改成 `_run` 拒絕 `--remote`（`ValueError`，C-859-3）。
  - `:242-246`、`:249-254` 兩格改經 `show_session`，斷言 `ShowFailed` 含 `exited 9`／`exited 10`。
  - 新增 C-859-4(2)、C-859-7、C-859-10。
- 不改：`src/memrecall/indexer.py`、`cli.py`、`store.py`、`tests/unit/test_memrecall_deps.py`、`skills/session-recall/SKILL.md`（`:22` 已教 `--local-only`）、`docs/design-notes/744-show-deterministic.md`（`:45` 本來就寫「#738 可改用此模式」，本單是那句的實現）。

### 8.3 文件同步清單（同一個 PR）

行號以 main `29233158` 為準，非作者審查逐列核過。另掃過 738 內含「節流／同步」的其餘行（`:138`、`:314`、`:322`、`:332`、`:354`、`:380`），沒有需要同步的陳述（`:332`「`show` 須節流」指名額）；`skills/session-recall/SKILL.md`、`openspec/specs/` 沒有 show 同步的陳述；`overview.md:43` 的行數表與 `:99` 的邊界段只在 merge 時補行數。新增的文字只有公開 repo 的單號、`MLP#2878` 與「worker 2301」（已見於 `744-backoff-status.md`、`833-memrecall-index-scope.md`），不含私有 repo 的內容。

| 檔案 | 位置 | 改成 |
|---|---|---|
| `docs/design-notes/738-memrecall.md` | `:31` §1 表 `agora_cli` 列「`show` 的節流同步是已知且允許的代價（C-12）」 | 「取內容用 `show session <id> --local-only`（不同步；#859）」 |
| 同上 | `:115` 成本句 | **取代、不附加**。刪去「成本：`show` **沒有** `--no-sync`，每次都先 `_sync_for`＝一次節流同步檢查（…）；整份同步只在 id 不在本機索引時才發生，…正常情況幾乎不觸發（讀碼；列表與 `show` 之間的競態除外），真正的成本是每次 `show` 一個子行程的啟動與節流檢查（未量測）」，換成「成本（#859 更正）：plain `show` 每次先 `_sync_for`，#854 量得每次約 60 s；原寫的『整份同步正常幾乎不觸發』只涵蓋 id 未知的第二段。推論（未驗）：60 s 來自第一段 `store.sync(throttle=True)`（`cli.py:419`）用滿 #744 的期限。#859 起取內容改 `--local-only`，不同步（#854：0.13 s）」；後半「所以 (i) 仍值得先做；但兩者都不是 b 級…」保留 |
| 同上 | `:119` C-15a 的「`show` 的 body 來自 `_body_for`（`cli.py:401-403`）的 `read_text`…」 | 行號改 `cli.py:523-525`；加「#859 起 `--local-only` 不轉換行，由 `agora_cli` 依同一規則轉 LF（#859 C-859-4），口徑不變」 |
| 同上 | `:126` 旗標組合末句「`show` 沒有 `--no-sync`，每次呼叫都是節流同步（R-11）」 | 「`show` 一律帶 `--local-only`（#859）」 |
| 同上 | `:127` C-22 的 N 的理由 | **取代、不附加**。刪去從「N 的理由：每次 `show` 是一個子行程加一次節流同步檢查」到「待 PR-1b 實測；」整段（含「整份同步…正常幾乎不觸發，見 `cli.py:296-304`」與「未量測」），換成「N 的理由：每次 `show` 是一個子行程；#859 起 `--local-only` 只讀一個本機檔（#854：0.13 s；之前 plain `show` 每次約 60 s）。N 的作用是讓單輪執行時間可預期；20 是保守預設值，本單不動（#859 Q-4）；」；其後「它是**提議值，驗收門檻歸 PM，可改**」保留 |
| 同上 | `:212` 隱私／外送列「`show` 例外會做節流同步（R-11）」 | 「`show` 也不連 Drive（`--local-only`，#859）」 |
| 同上 | `:304` C-12「取內容用 `agora show session <id>`（`show` 沒有 `--no-sync`…R-11）」 | 「取內容 argv 固定為 `agora show session <id> --local-only`（#859 C-859-1、-3）」 |
| 同上 | `:328` R-11 | 改成：兩個呼叫都不連網（#859）；索引新鮮度＝本機 mirror 新鮮度，冷機由呼叫端先同步（MLP#2878） |
| 同上 | `:381` §9.3 反方意見 (1)「每次 `show` 都是一個子行程加節流同步檢查」 | 加「（#854 量得 60 s／次；#859 改 `--local-only` 後 0.13 s／次）」 |
| `README.md` | 「記憶召回」一節 `:302` 之後加一條 | 「`memrecall index` 不同步：只讀本機 agora 的索引與鏡像（`search --no-sync`、`show --local-only`）。別台機器剛存的 session，要等本機 agora 同步過（例如跑一次不帶 `--no-sync` 的 `agora search`）才索引得到；show 的 exit 9／10 會在下一輪重試（#859）」 |
| `docs/design-notes/833-memrecall-index-scope.md` | `:253` R-4「`show` 的同步副作用（#738 R-11）不變」 | 「已由 #859 移除（`show --local-only`）」 |
| `docs/architecture/decisions.md` | D-65 理由欄「#854（`show` 同步成本待量）」；新列 D-859-1 | 設計 commit 已改；merge 時 D-859-1 狀態改「已實作」，並記 Q-3 的核對結果 |
| `docs/architecture/overview.md` | `:389` `agora_cli` 模組說明、`:393` 「`index` 的 `show` 同步成本待 #854 量」 | 設計 commit 已改；merge 時把「待實作」改成「已實作」並補行數 |

## 9. PM 的決定（12-19）

- **Q-1（exit 9／10 要不要分辨）→ A 不分辨**：全部 `show_failed`（行為相同、`note` 無人讀、改動最小）。未採：(B) `ShowFailed` 帶 `returncode`、indexer 寫 `local_miss`／`local_error`；(C) 9 不重試。
- **Q-2（預熱）→ A 不做，寫文件**：§3.3；文件位置見 §8.3（README、#738 R-11）。目前有哪個元件定期同步本機 agora，未驗，文件不宣稱有人在做。未採：(B) 選用旗標（等 MLP#2878 實測需要時另開 d）；(C) 每輪預熱。
- **Q-3（真資料核對）→ 做，合併前提**：實作 PR merge 前在 worker 2301 照 #854 的方法（空的 `MEMRECALL_STATE_DIR`、記 argv 的包裝、`memrecall index --role <pm> --once`）跑一輪，記 real 時間、`unindexed` 數、有沒有 exit 10。唯讀、不新增寫入。有 exit 10 的列時：照 R-1 另開 d，是否仍合由 PM 定。結果寫進實作 PR 與 D-859-1。
- **Q-4（`MEMRECALL_MAX_SHOW_PER_RUN` 預設 20）→ 不動**；需要時另開 d。
- **Q-5（PR 切分）→ 一個 PR**（設計＋實作＋§8.3 文件同步）。

## 10. 被捨棄的方案

- **給 `show` 加短期限（`AGORA_REMOTE_DEADLINE_SECONDS`）**：仍有同步、仍在等待路徑上，只是等得短；`--local-only` 已存在且確定。
- **改用 `search` 列表帶 body**：要改 agora 的 JSON 列（大輸出），違反「不新增 agora 介面」。
- **memrecall 讀 stderr 的 `agora-local-status`，`in_outbox=yes` 時改呼叫 plain `show`**：把同步放回等待路徑；C-20 已能追上。
- **`capabilities --json` 探測後再選路徑**：同一個 wheel，探測只多一次子行程；舊 agora 的情況已 fail-closed（§4）。
- **在 indexer 分辨 9 並跳過名額**：繞過 #738 C-22 的單一名額規則，多一條路徑。

## 11. 架構清單（非作者審查照這份審）

1. 模組切割（§2）：只動 `agora_cli` 與假 agora；`indexer` 零改動是否成立。
2. 介面（§4）：`show_session` 簽名不變；argv 形狀；錯誤種類；相容性（同 wheel、舊 agora fail-closed）。
3. 依賴方向（§5）：無新邊，`ALLOWED` 不動。
4. SOLID（§6）逐項。
5. 契約（§7）：C-859-1～C-859-10 都可測、都有改壞點；C-859-10 的夾具已由非作者審查驗過。
6. 測試策略（§8.1）與檔案清單（§8.2）；轉紅要求分「先轉紅」與「守門」兩類。
7. 文件同步（§8.3）逐列對到原文行號。
8. 風險與未決（§12）與 PM 對 Q-1～Q-5 的決定（§9）。

## 12. 風險與未決

| # | 內容 | 誰決定／怎麼收 |
|---|---|---|
| R-1 | header `id` 無 `agora:` 前綴的舊 session 在 `--local-only` 永遠 exit 10（#744 C-3 未驗）→ 這些 session 不再能被索引 | 合併前提（Q-3，PM 已決定做）；若存在，另開 d（agora 端或 memrecall 端的處理），本單不擴 |
| R-2 | 新鮮度改由本機其他 agora 活動決定（§3.1、§3.3）；長時間沒有同步的機器，索引會停在舊的 mirror；目前有沒有元件定期同步本機，未驗 | 文件化（Q-2 A，§8.3 README）；冷機由 MLP#2878 |
| R-3 | #854 只量了一個 session 的 `--local-only`（0.128 s）；大量 session 的總時間、mirror 缺檔比例未驗 | Q-3 一併量（合併前） |
| R-4 | `remember` 寫 index 失敗（`store.py:1843-1849` 留待補記號）的 session 在 mirror 有、列表沒有，直到下一次 `sync`；今天 plain `show` 會順帶補 | 屬 R-2，可接受 |
| R-5 | `--local-only` 對 CRLF header（手改的檔）會切不開 → 10；plain `show` 可讀。機制已由非作者審查在副本重現（整份 CRLF → `--local-only` 10、plain 0）。agora 寫檔一律 LF（`header.py:82-88`），推論真資料不會有 | 未驗；Q-3 的核對一併涵蓋（exit 10 不分原因）；不另處理 |
