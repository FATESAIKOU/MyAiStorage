# 872：索引檔確定損壞時自動重建

狀態：設計 v1.2，作者模式（架構師親寫），非作者審查三輪「可以」，PM 已接受（12-19），已實作。基於 main 228f917b 的程式與 `REVIEW-872.md`（對 v1 c89d59f1）的實跑對照表；探針皆為暫存目錄裡的合成資料（Python 3.12.3、sqlite 3.45.1），未碰真目錄、未連 Drive。
範圍（PMO）：**只在「確認檔案壞」時重建；schema 讀不懂、資料庫不可用一律不動、原樣報錯。** 小而可退。

## 0. 變更紀錄

**v1.1 → v1.2（對 REVIEW-872-2）**：N-1 重寫 §2.4／§9（「理論上不存在」不成立，已實跑）；N-2、N-3、N-4 補進 §2.2；C-872-9 寫明用 rollback journal；C-872-5 加「他機刪除、本機保留」案例。

**v1 → v1.1（對 REVIEW-872）**

H-1 偵測範圍改成整段鎖內設定（§2.2）；M-1、M-2 §1 表與契約改寫，明列限制（§2.4）；M-3 §2.6；L-1…L-5 §1、§2.2、§8；精簡：刪 `& 0xFF`、`CORRUPT_VTAB` 偽造；`_discard_corrupt` 與「鎖內重新探測」合併進同一個 try（比 v1 少一個方法）。

## 1. 現況（讀碼＋實測）

`Index.__init__`（`src/agora/store.py:4001-4037`）：
1. 檔存在 → `_connect`（`:4039`；`PRAGMA synchronous` 會讀檔頭，檔頭壞在 `:4043` 就丟，L-2）→ `_ready()`（`:4068`）。**`_ready()` 先讀 `user_version`，不符就直接回 False（`:4070-4071`），不讀任何資料頁**；相符才讀 `journal_mode` 與 `sqlite_master`（只在第 1 頁）。就緒就回（不寫、不鎖）。
2. 否則在 `index.lock` 的 `flock` 內：檔不存在時清 `-wal`／`-shm`（`:4013-4017`）；`_connect`；`_to_wal`；`_ready()`；`bumped`（`user_version != INDEX_VERSION`）→ 在 `_tx` 內 `DROP TABLE`×3（`:4026-4027`）、`CREATE … IF NOT EXISTS`×3、`rebuild_from_mirror`（`:4094`，只讀 mirror）；`user_version` **最後**才寫（中途失敗下次仍是 bumped，會重做）。
3. 整段沒有 `sqlite3.DatabaseError` 處理。

實測錯誤碼（REVIEW 實跑對照表，3000 列合成索引；「v1」＝`user_version=1`，即升版後的舊索引）：

| 情境 | 結果 | 碼／丟在哪 |
|---|---|---|
| v2：5000 位元組亂碼、檔頭 16 位元組被改 | `DatabaseError` | 26 NOTADB，`_connect`（`:4043`） |
| v2：截成一半、截成 100 位元組 | `DatabaseError` | 11 CORRUPT，`_connect`／`_ready` |
| v1：截半、頭亂碼 | 同上 | 11／26，`_connect` |
| **v1：第 2 頁或第 3 頁清零** | `DatabaseError` | 11，丟在 **`:4027` 的 `DROP TABLE`**（`_ready` 看到版本不符就沒讀頁；H-1） |
| **v2：第 2 頁（`sessions` root）清零** | **`Index` 成功**；只有 `quick_check` 報 11 | 開啟時不丟（M-1） |
| v2：第 3 頁清零 | `Index` 成功；`count(*)` 才丟 11 | 查詢時才丟 |
| v2：第 4 頁（fts shadow）清零 | `Index` 成功；`quick_check` 才報 | 同上 |
| 0 位元組檔 | `PRAGMA user_version`＝0，`_ready()` 在 `:4070` 回 False，從未讀 `sqlite_master`；`Index` 成功（bumped 建表） | 不是損壞（L-1） |
| 垃圾 `-wal`，主檔健康 | `Index` 成功、無 stderr、不重建；**WAL 裡未 checkpoint 的列靜默消失**（實測 sentinel 3000→3000、sentinel 消失）；已 checkpoint 的資料保留 | 無錯誤（M-2） |
| 主檔 chmod 444 | `Index` 成功 | — |
| 別的連線 `BEGIN EXCLUSIVE` | `OperationalError` 5 BUSY，檔不動 | 不算損壞 |

結論：**只有「開檔／`_ready()`／鎖內設定（`_to_wal`、DDL）這一段丟出 CORRUPT 或 NOTADB」的損壞才偵測得到。**

## 2. 設計

### 2.1 怎麼確認損壞

`_is_corrupt(e)`：`getattr(e, "sqlite_errorcode", None) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)`（11、26；3.12 有此屬性與常數，`pyproject.toml:5`）。只看錯誤碼，不比訊息。白名單，不是黑名單。

明確**不算**損壞（原樣丟出、不刪任何檔）：BUSY(5)、LOCKED(6)、READONLY(8)、PERM(3)、CANTOPEN(14)、IOERR(10)、FULL(13)、NOMEM(7)、ERROR(1，含 `no such table`／schema 讀不懂)、SCHEMA(17)、沒有 `sqlite_errorcode` 的例外、非 `sqlite3.DatabaseError` 的例外。擴充碼（例如 FTS 虛擬表的 `CORRUPT_VTAB`）不在 `(11, 26)` 內＝不算：偏保守、寧可原樣報錯（本單的偵測路徑只在開檔與 DDL，沒有實際的擴充碼來源；未實測）。

不跑 `quick_check`：2.2 GB 耗時未驗；且實測 `SELECT 1 FROM sessions LIMIT 1` 也抓不到第 2 頁清零（REVIEW），沒有便宜的替代偵測。

### 2.2 偵測放哪（H-1）

H-1 的 (a)（`_ready` 先讀 `sqlite_master`）**不採**：`sqlite_master` 只在第 1 頁，v1 第 2、3 頁清零時它照樣讀得過，不會抓到。採 (b)：把鎖內「設定」一段整個放進同一個 `try`。

```
# 第 1 步（常見路徑）
if path.exists():
    try:
        self._connect(path)
        if self._ready(): return
    except sqlite3.DatabaseError as e:
        if not _is_corrupt(e): raise
        if hasattr(self, "db"):             # connect 本身丟錯時還沒有 db（N-3）
            self.db.close(); del self.db    # 只當「值得進鎖看一眼」，不在這裡刪；不能省（N-4）
# 第 2 步
with lock:
    existed = path.exists()
    try:
        bumped = self._setup(paths, path)    # 原 :4013-4033 搬進方法；None＝已就緒（原本的 return）
    except sqlite3.DatabaseError as e:
        if not (existed and _is_corrupt(e)): raise
        self.db.close(); del self.db
        path.unlink()                         # 失敗的 OSError 原樣往外丟
        warn("索引檔損壞（<錯誤名>），已刪除並從 mirror 重建")
        bumped = self._setup(paths, path)    # 第二次不再 catch：新檔再出錯就原樣丟出（只重試一次）
    if bumped is None: return
    if bumped: self.rebuild_from_mirror(paths)
    with self._tx(): write user_version
```

- `_setup`＝原 `:4013-4033`：清 stale `-wal/-shm`（檔不存在時）、**沒有連線才 `_connect`**（`if not hasattr(self, "db")`，同原 `:4018-4019`；第 1 步 `_ready()` 回 False 時連線還在，不能再開第二條，N-2）、`_to_wal`、`_ready()`（就緒回 None）、算 `bumped`、`_tx` 內 DROP（bumped）＋CREATE。**`rebuild_from_mirror` 與寫 `user_version` 留在 try 之外**：重建中途的錯誤（含剛建的新檔出錯）不被當成「舊檔損壞」。
- **鎖內重新確認是自然成立的**（L-3）：第 1 步的錯只代表「進鎖」，鎖內 `_setup` 對當下的檔重新探測。三種結果：開得起來且就緒 → 回（另一個行程剛重建好，不刪）；開得起來但版本不符／缺表 → 原 bumped 流程，不刪；`_setup` 在鎖內丟 `_is_corrupt` 且檔本來就存在 → 確認損壞，刪。其他錯誤 → 原樣丟。
- `existed` 排除「檔本來不存在、新建時出錯」的情況：新檔的錯不是「舊檔損壞」，不刪。
- **第 1 步的 `close`／`del` 不能當作「精簡」省掉**（N-4）：不關的話，鎖內 `_setup` 會重用指向已損壞舊檔的連線，在它上面重試。
- 刪除順序：先 `unlink` 主檔，再由 `_setup` 既有的分支清 `-wal`／`-shm`；中途被殺時主檔不在，下次啟動走同一個清理分支。`warn` 在 `unlink` 成功之後才印。

### 2.3 並行與中途失敗

兩行程同時遇到壞檔：都排 `flock`；先拿到的刪＋重建（持鎖）；後拿到的 `_setup` 開到好檔、`_ready()` 為真 → 回。**只重建一次、只印一行。**沒有這個鎖內重新探測，後者會刪掉前者剛建好的索引。重建途中失敗／被殺：`user_version` 最後才寫，下次 bumped 重做（既有行為）。別的行程持有舊 inode 開著（例如長駐 TUI）：unlink 後它仍用舊 inode；對 `-wal`／`-shm` 的影響未驗，但對象是已確認損壞的檔。

### 2.4 明確限制（不涵蓋）（M-1、M-2）

**只自癒「開啟時（開檔、`_ready()`、鎖內 `_to_wal`／DDL）就丟 CORRUPT 或 NOTADB」的損壞。以下不保證，也不在本單偵測：**
- 頁級靜默損壞：`_ready()` 通過者，例如 v2 第 2 頁清零（`Index` 成功，資料讀到空列）、第 3／4 頁損壞（查詢時才丟 11）。要抓需 `quick_check`（成本未驗）；之後查詢丟 CORRUPT 時，該指令 exit 2，仍須手動刪 `index.sqlite*`。若實際遇到，另開 d：唯讀 `agora cache check`（G4 §3.4 草案）。
- 查詢中途才出現的 malformed：不涵蓋——`Index` 方法二十多個、散在 `search`／`list`／TUI 執行緒，包 retry 要處理連線被換、半途結果作廢；且 PMO 範圍只要「確認」。
- **垃圾 `-wal`**：SQLite 忽略檔頭無效的 WAL，不報錯、不重建；**WAL 裡尚未 checkpoint 的列會靜默消失**。索引（派生資料，mirror 才是真相）因此比 mirror 少列。補回要分兩類（`sync` 的補回迴圈只走 Drive 清單，`for u, f in remote.items()`，`store.py:4594`；而「本機有」的集合 `local = set(before) | set(index.known())` 也來自索引，`:4692`）：
  - **Drive 上有的 session**：索引缺列＝`changed`（`:4603`、`:4623`），mirror 檔 md5 相符就不下載、直接 `index.put`（`:4644`、`:4683`）→ **下次 sync 補回**。outbox／pending-index 的項目由 `_index_outbox`、`index_pending` 補。
  - **「他機刪除、本機保留」的 session（`cloud_missing` 標記）**：不在 Drive 清單、在 mirror、不在 outbox（`store.py:4162-4163`）。索引列與標記一起丟失後，sync 既不補回（`remote` 沒有它），也因為 `local` 來自索引而不再把它當候選重新標記。**實跑（小例子，真的 `store.sync`＋假 Drive，暫存目錄）**：標記後刪掉它的索引列與標記，連跑兩輪 sync，列沒回來、標記是 `[]`；刪 `index.sqlite*` 重建後列回來（`cloud_missing` 為空），再 sync 一次才重新標回。**也就是：它從搜尋靜默消失（mirror 本體仍在，不是資料遺失），直到下一次重建。**
  - **判斷**：垃圾 `-wal`（磁碟或複製出錯、WAL 檔頭被毀）本身罕見，且後果限於「他機已刪除、本機特地保留、且當時還有未 checkpoint 寫入」那一小類的可搜尋性，可以接受，不加保守處理；但這**不是**「sync 會補回」。若 PM 不接受，最小做法：偵測「`index.sqlite-wal` 存在、大小 > 0 且檔頭不是有效 WAL 魔數」就視為確認損壞、走同一條重建（約 +6 行；WAL 魔數 `0x377f0682／0x377f0683`；本單未驗證此偵測，也會把正在被別的行程寫入的 WAL 誤判的風險要先排除）。本單不採。

### 2.5 與 G4（#835）、#871 的銜接

G4 搬來壞索引：第一個 agora 指令（含 warm）在開啟時自癒，從搬來的 mirror 重建，不連 Drive；MLP 不需判斷索引好壞。**限制同 2.4**：搬到的是 2.4 列的靜默損壞時不保證。#871 的夾具是單元測試（`tests/unit/test_cache_movable_871.py`，`520204bc`）：CLI 層測試放在本單新檔 `tests/unit/test_index_autorebuild_872.py`，import 同一批夾具（`from test_bulk_download import drive, …`，如 871 檔做法），不新增整合測試檔（L-5）。mirror 大時重建慢（數十分鐘級，G4 §2），仍比冷同步（約 56 分）快；stderr 那一行說明。

### 2.6 `cloud_missing`（M-3）

`cloud_missing`（`_INDEX_TABLES`，`:3994`）只存在索引裡，`rebuild_from_mirror` 不重填它；重建後 `missing_in_cloud()`＝`[]`，`cloud_has()`＝True（REVIEW 實跑）。**這與今天版本升級（bumped：`:4026-4027` 也 `DROP TABLE cloud_missing`）的後果完全相同，不是本單新增的風險。** 後果：重建後到下一次 `sync` 之前，「Drive 已被他機刪除」的 session 被當成還在雲端（`cli.py`／`tui.py` 的標記消失）；mirror 本體仍在，不是資料遺失。自癒：下一次完整清單的 `sync` 裡 `marked` 為空（`:4699`），Drive 清單沒有的本機 session 進 `candidates`，由 `_confirm_missing`（`:2581`）做定向查詢重新標記，每輪最多 `AGORA_MISSING_LOOKS`（預設 30）筆、20 秒預算，多的留到下一輪（有游標）。額外成本＝這些定向查詢（只在 sync，重建本身不連 Drive）。可接受；以 C-872-15 驗證。

## 3. 精簡（arch v5）

- **砍了**：`quick_check`、查詢中途 retry、壞檔改名保留（索引是可重建快取，`:4045-4047`；保留會佔 2.2 GB）、環境變數開關、新 CLI 子命令、`& 0xFF`／擴充碼、`_discard_corrupt` 獨立方法、v1 的「先重新連線再探測」（改由同一個 `try` 自然做到）。
- **重用**：bumped 重建（`:4023-4037`）、`-wal/-shm` 清理分支（`:4013-4017`）、`warn`（`:313`）、`index.lock`。
- **更小的做法**：只在第 1 步包 try（v1，約 −10 行）——漏掉 v1 頁級損壞（H-1），不選。只在鎖內包 try 而取消第 1 步的 catch——第 1 步的壞檔會直接 exit 2，更不行。
- 估計：`store.py` 淨增約 25–30 行（`_is_corrupt` 4、第 1 步 5、第 2 步 try 12、`_setup` 搬移約 ±0 另加方法簽名 4）；測試約 190 行；README 3 行。

## 4. 被捨棄的方案

| 方案 | 捨棄理由 |
|---|---|
| 每次啟動 `quick_check` | 2.2 GB 耗時未驗；啟動成本 |
| `_ready` 先讀 `sqlite_master`（H-1 (a)） | 只讀第 1 頁，抓不到 v1 第 2、3 頁 |
| 比對錯誤訊息 | 措辭隨版本變；`sqlite_errorcode` 穩定 |
| 黑名單（不是 BUSY 就重建） | 違反 PMO；IOERR／FULL 會誤刪好資料 |
| `DatabaseError` 一律重建 | `OperationalError` 是子類，會吃掉 locked／readonly |
| 壞檔改名保留、查詢中途重建、啟動時處理 `-wal` | 見 §3、§2.4 |

## 5. 風險與未決

- R-1：mirror 本身壞時重建出的索引也壞（`rebuild_from_mirror` 本來就略過讀不懂的 session，`:4099-4101`），不在本單。
- R-2：NOTADB 也可能來自「別的格式檔放在這個路徑」；此路徑是 agora 專屬快取，可接受。
- R-3（未驗）：2.2 GB 真索引；`-journal` hot journal 損壞；擴充碼的真實案例。
- R-4：2.4 的靜默損壞限制由 PM 認可；是否另開 `cache check` 的 d 由 PM 決定。

## 6. 架構檢查

模組：只動 `store.Index`；介面：`Index(paths)` 簽名不變，行為增加一行 stderr 與可能的長時間重建；依賴方向不變；SOLID：S——修復集中在 `__init__` 的一處 try 與 `_is_corrupt`，25 處呼叫端不改；其餘無涉，無「不符合」項。

## 7. 給實作的契約

共通：依 `tests/conftest.py` 隔離；`AGORA_RCLONE` 指失敗型假 rclone；每個損壞案例先用裸 sqlite3 驗證**前提**（v2 案例：`PRAGMA user_version` 或 `_ready` 讀取丟 `DatabaseError`；v1 案例：`BEGIN IMMEDIATE; DROP TABLE IF EXISTS sessions` 丟 11）。頁碼不寫死：由 `sqlite_master.rootpage` 取。v1 索引＝以真 `Index` 建好後把 `user_version` 設 1。「改壞點」＝拿掉該行為後測試必須失敗。

| 編號 | 輸入 → 輸出 | 改壞點 |
|---|---|---|
| C-872-1 | v2 索引為 5000 位元組亂碼（NOTADB）：`Index(paths)` 成功，sessions 數＝mirror 數，stderr 恰一行含「損壞」，之後 `index.sqlite` 可被裸 sqlite3 讀。CLI 層（用 871 的夾具：搬來後弄壞索引）：`agora list` exit 0 | 拿掉第 1／2 步的 except |
| C-872-2 | v2：截成一半、截成 100 位元組、檔頭 16 位元組改掉：同 C-872-1 | 偵測碼只收 26 |
| C-872-3 | **v1 索引（升版路徑）**：亂碼、截半、第 2 頁清零、第 3 頁清零（頁取 `rootpage`）：`Index(paths)` 成功並重建，stderr 恰一行（前提：DROP 丟 11） | 只在第 1 步包 try（H-1） |
| C-872-4 | 主檔健康且已 `wal_checkpoint(TRUNCATE)`、`-wal` 換成亂碼：`Index` 成功、**不重建**（`index.sqlite` inode 不變、列數不變）、stderr 無「損壞」 | 把垃圾 `-wal` 當損壞 |
| C-872-5 | **限制記錄（兩個案例）**：(a) 索引另插一列 sentinel 留在 WAL（未 checkpoint）、`-wal` 換亂碼：`Index` 成功、無 stderr、sentinel 消失；其 session 在 mirror 且在假 Drive 清單內，接著 `sync` 後 sentinel 回來，且沒有重新下載（假 rclone 計次 0）。(b) 一個已被標記為「他機刪除」的 session（mirror 有、假 Drive 清單沒有、`cloud_missing` 有）：其索引列與標記隨 WAL 丟失後，連跑兩輪 `sync` 列**不**回來、標記為空；刪 `index.sqlite*` 讓 `Index()` 重建後列回來，再 `sync` 一次重新標回（已實跑確認） | 驗 §2.4；若 (b) 意外被補回，§2.4 與 §9 第 2 點要改 |
| C-872-6 | 主檔亂碼且帶舊 `-wal`／`-shm`：重建後新庫沒繼承舊 WAL（舊 sentinel 不在、列數對） | 不清 -wal/-shm |
| C-872-7 | 正常 v2 索引（含 mirror 沒有的 sentinel）：`Index(paths)` 後 sentinel 在、`index.sqlite` inode 不變、stderr 空；v1 正常索引：bumped 重建一次、無「損壞」行 | 偵測過寬 |
| C-872-8 | 0 位元組 `index.sqlite`：成功、從 mirror 填滿、stderr 無「損壞」 | 把空檔當損壞 |
| C-872-9 | 明確不算：monkeypatch 讓 `_ready`（第 1 步）與 `_to_wal`／DDL（鎖內）分別丟 `DatabaseError`／`OperationalError` 帶 BUSY、LOCKED、READONLY、CANTOPEN、IOERR、FULL、ERROR（`no such table`）、無 `sqlite_errorcode`：原樣丟出（同類型同訊息），三個檔不動、stderr 空。真實案例：**索引必須是 rollback journal 模式（`journal_mode=DELETE`，用裸 sqlite3 建）**——WAL 索引不會被 `BEGIN EXCLUSIVE` 擋住讀取；另一連線 `BEGIN EXCLUSIVE`、短 `INDEX_BUSY_MS` → `OperationalError`（5，`database is locked`），檔仍在、位元組不變 | 白名單改黑名單 |
| C-872-10 | 重建不連 Drive：C-872-1／3 情境下 monkeypatch `subprocess.run`／`Popen` 一碰就失敗，仍成功 | 重建呼叫 Drive |
| C-872-11 | 兩個真行程（`multiprocessing`＋barrier）同時開亂碼索引：都成功，合計 stderr「損壞」恰 1 行，索引有效、列數對 | 拿掉鎖內重新探測 |
| C-872-12 | 重建途中失敗（monkeypatch `rebuild_from_mirror` 在第 N 個檔丟例外）：該次丟該例外且**不再刪檔**；下一次 `Index()` 補齊 | `user_version` 提早寫；把重建放進 try |
| C-872-13 | 確認損壞但 `unlink` 失敗（monkeypatch 丟 `PermissionError`）：原樣丟出，無「損壞」行、不重建 | 吞 `OSError`；`warn` 在 `unlink` 前 |
| C-872-14 | 只重試一次：monkeypatch `_setup` 一律丟 CORRUPT：丟出該錯，`unlink` 恰一次；檔本來不存在時丟 CORRUPT：不 `unlink`、原樣丟出 | 無限重試／新檔也刪 |
| C-872-15 | cloud_missing：已 `add_missing([u])` 後損壞→重建：`missing_in_cloud()==[]`；之後 `sync`（假 Drive 清單沒有 u、定向查詢回「不在」）重新標回，定向查詢計數 ≥1 | 驗 §2.6 |
| C-872-16 | **限制記錄**：v2 索引第 2 頁（`sessions` root）清零：`Index` 成功、無「損壞」行、不重建（並註明 `quick_check` 才抓得到） | 若實作意外偵測到（改行為）要同步改 §2.4 |
| C-872-17 | stdout：C-872-1 的 CLI 版，stdout 與未損壞時同一指令一致，說明只在 stderr | 說明印到 stdout |

## 8. 測試策略與 PR 切分

- 層級：單元，新檔 `tests/unit/test_index_autorebuild_872.py`（第一行 `import _guard`，並行測試比照 `test_index_concurrency.py`；CLI 與 sync 計次用 871／`test_bulk_download` 的 `drive` 夾具）。替身：失敗型假 rclone、monkeypatch。驗收門檻由 PM 定。
- **一個 PR**：`store.py` 約 +25–30 行、測試約 190 行、README「檔案放哪」節（`README.md:361`）加 3 行（壞索引會自動重建與其限制）；`docs/architecture/decisions.md` 的 D-872-1 與本設計同一個 PR；總圖不變。無依賴，#871 已 merge。

## 9. 作者提議，請 PM 逐條決定

1. 靜默頁級損壞不涵蓋，限制寫進 README（§2.4）。
2. 垃圾 `-wal` 的未 checkpoint 列遺失：Drive 上有的 session 由 sync 補回；「他機刪除、本機保留」的 session 不會補回、從搜尋消失直到下次重建（§2.4，已實跑）。**PM 已接受（12-19）；不採 §2.4 的最小偵測（WAL 檔頭魔數，+6 行）。**
3. 不保留壞檔；偵測碼只收 11、26。
4. 未驗：2.2 GB 真索引、hot journal、擴充碼真實案例。
