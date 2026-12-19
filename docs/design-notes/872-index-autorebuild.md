# 872：索引檔確定損壞時自動重建

狀態：設計 v1，作者模式（架構師親寫），待非作者審查與 PM 裁定。基於 main 228f917b 的程式；全部用合成資料探針（暫存目錄、Python 3.12.3），未碰真目錄、未連 Drive。
範圍依 PMO 對 #872 的限制：**只在確認「檔案壞」時重建；schema 讀不懂、資料庫不可用一律不動、照原樣報錯。**

## 1. 現況（讀碼）

`Index.__init__`（`src/agora/store.py:4001-4037`）：
1. `index.sqlite` 存在 → `_connect`（`:4039`，`sqlite3.connect` 是惰性的，`PRAGMA synchronous` 不讀檔）→ `_ready()`（`:4068`：`PRAGMA user_version`、`PRAGMA journal_mode`、讀 `sqlite_master`）；就緒就回（常見路徑，不寫、不鎖）。
2. 否則在 `index.lock` 的 `flock` 內：檔不存在時刪 `-wal`／`-shm`（`:4013-4017`）；沒連線就連；`_to_wal`；再 `_ready()` 一次（別的行程可能已做完）；`user_version != INDEX_VERSION`＝`bumped` → 丟三張表、建表、`rebuild_from_mirror`（`:4094`，只讀 mirror，不連 Drive）；**最後才**寫 `user_version`（所以中途失敗的索引下次仍是 bumped，會重做）。
3. 沒有任何 `DatabaseError` 處理（grep `Index.__init__` 區段無 `except sqlite3`）。壞檔在第 1 步的 `_ready()` 第一個讀取就丟，exit 2。

「版本不符→丟表重建」可重用：**第 2 步整段原樣重用**。檔被刪掉之後，現有流程就是「新檔＋清 -wal/-shm＋bumped 重建」，本單不改它，只在它前面加一段「確認損壞 → 刪檔」。

探針（合成 3000 列的 WAL 索引，Python 3.12.3 / sqlite3 的 `sqlite_errorcode`）：

| 損壞方式 | 開檔後第一個讀取 | `sqlite_errorcode` |
|---|---|---|
| 5000 位元組亂碼 | `DatabaseError: file is not a database` | 26 `SQLITE_NOTADB` |
| 檔頭 16 位元組被改 | 同上 | 26 |
| 截成一半／截成 100 位元組 | `DatabaseError: database disk image is malformed` | 11 `SQLITE_CORRUPT` |
| 第 2 頁清零 | 同上 | 11 |
| 0 位元組檔 | `OperationalError: no such table`（不是損壞：空檔是合法的空資料庫，今天就走建新檔） | 1 `SQLITE_ERROR` |
| 垃圾 `-wal`（主檔健康） | **沒有錯誤**，資料保留（SQLite 忽略檔頭無效的 WAL） | — |
| 主檔唯讀（chmod 444） | 讀取成功（寫入才會 `READONLY`，未探） | — |

## 2. 設計

### 2.1 怎麼確認損壞（契約的核心）

`_is_corrupt(e: sqlite3.DatabaseError) -> bool`：`getattr(e, "sqlite_errorcode", None)` 非 None，且 `code & 0xFF in (SQLITE_CORRUPT=11, SQLITE_NOTADB=26)`（低 8 位是主碼，擴充碼如 `CORRUPT_VTAB` 也算；用 `sqlite3.SQLITE_CORRUPT`／`SQLITE_NOTADB` 常數，3.11 起有，專案要求 ≥3.12，`pyproject.toml:5`）。**只看錯誤碼，不比對訊息文字。**

明確**不算**損壞（原樣丟出、不刪任何檔）：`SQLITE_BUSY`(5)／`LOCKED`(6)（鎖住／busy）、`READONLY`(8)、`PERM`(3)、`CANTOPEN`(14)、`IOERR`(10)（磁碟 I/O，可能是硬體暫時問題，不能因此刪資料）、`FULL`(13)、`NOMEM`(7)、`SQLITE_ERROR`(1)（含 `no such table`、schema 讀不懂、SQL 錯）、`SCHEMA`(17)、沒有 `sqlite_errorcode` 的例外、以及任何非 `sqlite3.DatabaseError` 的例外（`OSError` 等）。白名單，不是黑名單：未列入的碼一律不算。

不跑 `PRAGMA quick_check`／`integrity_check`：2.2 GB 耗時未驗，每次啟動都付不起；也不是 PMO 要的「確認」——錯誤碼本身就是 SQLite 對「檔案壞」的確認。

### 2.2 什麼時候偵測

只在 `__init__` 的常見路徑（第 1 步，`_connect` 加 `_ready()`）丟出 `DatabaseError` 時處理。`_ready()` 的讀取會碰到檔頭與 `sqlite_master`，所以檔頭壞、檔被截、前面的頁壞都在這裡就會抓到（上表前四列）。

```
# 第 1 步
try:
    connect; if _ready(): return
except sqlite3.DatabaseError as e:
    if not _is_corrupt(e): raise
    suspect = True
# 第 2 步，鎖內，在原有流程最前面加：
if suspect: self._discard_corrupt(path)
```

`_discard_corrupt(path)`（新，約 15 行）：
1. 關掉並丟掉第 1 步的連線（`self.db.close(); del self.db`）。
2. **鎖內重新確認**：重新 `_connect` 並 `_ready()`。
   - 成功（另一個行程剛重建好）→ 不刪，往下走原流程（`_to_wal`／`_ready` 會直接就緒）。
   - 又丟 `_is_corrupt` 的錯 → 確認損壞：關連線，`warn("索引檔損壞（<錯誤名>），已刪除並從 mirror 重建")`，`path.unlink()`，其餘 `-wal`／`-shm` 由原有 `if not path.exists()` 區塊（`:4013-4017`）清掉；`del self.db` 讓原流程重新連線。
   - 其他錯誤 → 原樣丟出，不刪。
3. `unlink` 失敗（權限）→ `OSError` 原樣往外丟，不吞、不重試。

順序理由：先刪主檔、後清 -wal/-shm，中途被殺時主檔不在 → 下次啟動仍走同一個清理分支，不會讓新資料庫繼承舊 WAL。

### 2.3 並行與中途失敗

- 兩個行程同時遇到壞檔：都丟錯 → 都排 `flock`；先拿到的刪＋重建（重建中持鎖）；後拿到的鎖內重新確認時開到的是好檔 → 不刪，只開（`_ready` 為真就回）。**只重建一次、只印一行。** 這是鎖內重新確認的存在理由；沒有它，後者會把前者剛建好的索引刪掉。
- 重建途中失敗／被殺：`user_version` 最後才寫，下次是 `bumped`，重做（既有行為，`:4023-4037`）。
- 別的行程持有舊 inode 開著（例如長駐的 TUI）：unlink 後它仍用舊 inode，直到它自己結束；它看到的本來就是壞檔。**已知限制**：此時刪 `-wal`／`-shm` 對那個行程的影響未驗，但它對的是已確認損壞的檔，不再惡化；寫進 README 排錯段一句即可。

### 2.4 不涵蓋：查詢中途才出現的 malformed

建議**不涵蓋**，理由：(a) `Index` 的方法有二十幾個、散在 `search`／`list`／TUI 執行緒，包 retry 會讓每條路徑都要處理「連線被換掉、半途結果作廢」；(b) 偵測深頁損壞（`sqlite_master` 與檔頭都正常）本來就需要 `quick_check` 或在查詢時才碰到，兩者都不在本單範圍（PMO 限定「確認檔案壞」）；(c) 若查詢丟 `SQLITE_CORRUPT`，今天的結果是該指令 exit 2——本單不使它更糟。**誠實的限制：深頁損壞下一個指令不一定自癒**（`_ready()` 通過就不會進重建），仍要手動刪 `index.sqlite*`。若實際觀察到，另開 d 評估「`agora cache check`（唯讀、含 `quick_check`）」，G4 §3.4 已有草案。

### 2.5 與 G4（#835）、#871 的銜接

G4 搬來的 cache 目錄若索引損壞：任何第一個 agora 指令（含 warm）就會自癒並從搬來的 mirror 重建，不連 Drive；MLP 不需要判斷索引好壞。#871 的「cache 可搬移」測試（`520204bc` 引入）加一條「搬來後把 `index.sqlite` 弄壞，指令仍成功」（C-872-1 的 CLI 層版本，也是 PMO 指定的驗收）。成本：mirror 大時重建慢（數十分鐘級，G4 §2 同一數字），仍比冷同步（約 56 分）快；已在 stderr 那一行說明。

## 3. 精簡（arch v5）

- **砍了**：`quick_check`／`integrity_check`、查詢中途 retry、備份損壞檔（`.corrupt` 改名保留）、環境變數開關、新的 CLI 子命令。
  - 不留備份的理由：索引是可從 mirror 重建的快取（`:4045-4047`），保留壞檔只會佔 2.2 GB。若審查者要保留，成本是把 `unlink` 換成 `rename`、多一個目錄清理問題。
- **重用**：原有 bumped 重建流程（`:4023-4037`）、`-wal`/`-shm` 清理分支（`:4013-4017`）、`warn`（`:313`）、`index.lock`。
- **更小的做法**：不鎖內重新確認、直接在第 1 步刪——少 6 行，但並行時會互刪新索引（C-872-9 失敗），不選。
- 估計：`src/agora/store.py` 淨增約 25 行（`_is_corrupt` 6、`__init__` 改 6、`_discard_corrupt` 13）；測試約 150 行；README 排錯段 3 行。

## 4. 被捨棄的方案

| 方案 | 捨棄理由 |
|---|---|
| 每次啟動 `quick_check` | 2.2 GB 耗時未驗，啟動成本上升；且不是確認「已壞」的必要條件 |
| 比對錯誤訊息文字 | 不同 SQLite 版本措辭可能不同；`sqlite_errorcode` 穩定 |
| 黑名單（不是 BUSY 就重建） | 違反 PMO 限制；IOERR／FULL 會誤刪好資料 |
| `DatabaseError` 一律重建 | `OperationalError` 是其子類，會把 locked／readonly 也吃掉 |
| 壞檔改名保留 | 見精簡 |
| 查詢中途 malformed 也重建 | 見 2.4 |

## 5. 風險與未決

- R-1（PM 決定）：mirror 本身壞時重建出來的索引也是壞的——`rebuild_from_mirror` 本來就略過讀不懂的 session（`:4099-4101`），不在本單。
- R-2（審查者確認）：`sqlite_errorcode` 在「亂碼檔頭」之外的 NOTADB 來源（例如加密／別的格式檔被放在這個路徑）也會刪——這個路徑是 agora 專屬的快取，視為可接受。
- R-3（未驗）：對 2.2 GB 真實索引、以及真 WAL 有未 checkpoint 的 frame 時截斷主檔的行為；測試只用小合成資料。
- R-4：擴充碼（`code & 0xFF`）依 SQLite 文件；未對 `CORRUPT_VTAB`(267) 做探針（FTS5 虛擬表損壞可能走這條）。契約 C-872-2 用 monkeypatch 偽造帶該碼的例外驗分類，不驗真實損壞。

## 6. 架構檢查

- 模組切割：只動 `store.Index`，無新模組；`Index` 職責不變（快取的建立與修復）。
- 介面：公開簽名不變（`Index(paths)`）；行為增加一行 stderr 與可能的長時間重建；無新旗標。stdout 不變。
- 依賴方向：不變（`store` 內部）。
- SOLID：S——修復在 `_discard_corrupt` 一處，不散進呼叫端；O——呼叫者 25 處不需改；其餘無涉。未寫「不符合」項。

## 7. 給實作的契約

共通：測試依 `tests/conftest.py` 隔離；`AGORA_RCLONE` 指到失敗的假檔；每個損壞案例**先用裸 `sqlite3` 驗證前提（確實丟 `DatabaseError`）**。「改壞點」＝拿掉該行為後測試必須失敗。

| 編號 | 輸入 → 輸出 | 改壞點 |
|---|---|---|
| C-872-1 | 索引為 5000 位元組亂碼（NOTADB）：`Index(paths)` 成功，`sessions` 與 mirror 的 session 數相同，stderr 恰一行含「損壞」；之後 `index.sqlite` 可被裸 sqlite3 讀。CLI 層（#871 cache 搬移夾具）：搬來後弄壞索引，`agora list`（或同夾具的指令）exit 0 | 拿掉 `except` |
| C-872-2 | 截成一半、截成 100 位元組、第 2 頁清零（CORRUPT）同 C-872-1；另以 monkeypatch 偽造 `sqlite_errorcode=SQLITE_CORRUPT_VTAB` 的 `DatabaseError`，`_is_corrupt` 為真 | 把碼比對改成只比 `==` 主碼 |
| C-872-3 | 主檔健康、`-wal` 為亂碼：`Index(paths)` 成功，**沒有重建**（先在索引直接插一列 mirror 沒有的 sentinel，結束後還在；stderr 無「損壞」） | 把「`-wal` 有問題」也當成損壞 |
| C-872-4 | 主檔亂碼、`-wal`／`-shm` 也有舊內容：重建後三個檔都是新的，新庫沒繼承舊 WAL（sentinel 不存在、session 數對） | 不清 -wal/-shm |
| C-872-5 | 正常索引（含 mirror 沒有的 sentinel 列）：`Index(paths)` 後 sentinel 還在、`index.sqlite` inode 不變、stderr 空 | 偵測過寬 |
| C-872-6 | 0 位元組 `index.sqlite`：成功、從 mirror 填滿，stderr **不含**「損壞」（今天的新檔路徑） | 把空檔當損壞 |
| C-872-7 | 明確不算：以 monkeypatch 讓 `_ready` 依序丟 `DatabaseError`／`OperationalError` 帶 `BUSY`(5)、`LOCKED`(6)、`READONLY`(8)、`CANTOPEN`(14)、`IOERR`(10)、`FULL`(13)、`ERROR`(1，`no such table`)、無 `sqlite_errorcode` 的例外：每個都原樣丟出（同類型同訊息），`index.sqlite` 與 `-wal`／`-shm` 仍在、位元組不變、stderr 空。另一個真實案例：索引檔被另一連線 `BEGIN EXCLUSIVE` 持有、短 `INDEX_BUSY_MS` → 原樣 `OperationalError`，檔仍在 | 把白名單改成黑名單（不是 BUSY 就刪） |
| C-872-8 | 重建不連 Drive：C-872-1 的情境下 monkeypatch `subprocess.run`／`Popen` 與假 rclone 一碰就失敗，仍成功 | 重建途中呼叫 Drive |
| C-872-9 | 兩個真行程（`multiprocessing`，用 barrier 同時開）同時開亂碼索引：兩者都成功，兩者合計 stderr「損壞」恰 1 行，最後索引有效且 session 數對 | 拿掉鎖內重新確認 |
| C-872-10 | 重建途中失敗（monkeypatch `rebuild_from_mirror` 在第 N 個檔丟例外）：該次 `Index()` 丟該例外；下一次 `Index()`（不再壞）成功並補齊，session 數對 | `user_version` 提早寫 |
| C-872-11 | 確認損壞但 `unlink` 失敗（monkeypatch `Path.unlink` 丟 `PermissionError`）：`PermissionError` 往外丟，不重建、不吞 | 吞掉 `OSError` |
| C-872-12 | stdout 契約：C-872-1 的 CLI 版，stdout 與損壞前後同一指令的結果一致，不多印 | 說明印到 stdout |

## 8. 測試策略與 PR 切分

- 層級：單元（`tests/unit/test_index_corrupt_872.py`，第一行 `import _guard`，比照 `test_index_concurrency.py` 的並行寫法）驗 C-1…C-11；整合層一條（接 #871 的 cache 搬移夾具）驗 C-1 的 CLI 版與 C-12。替身：假 rclone（失敗型）、monkeypatch `_ready`／`unlink`／`rebuild_from_mirror`。驗收門檻由 PM 定。
- **一個 PR**（src 約 25 行＋測試約 150 行＋README 排錯 3 行）；總圖不變，`docs/architecture/decisions.md` 新增 D-872-1，與本設計同一個 PR。
- 順序：無依賴；#871 已 merge。與 G4 的 MLP 側無介面耦合。

## 9. 我的判斷點與作者提議（請 PM 逐條決定）

1. 不涵蓋查詢中途 malformed（2.4）——作者提議，PMO 範圍限制與之一致。
2. 不保留壞檔（直接 unlink）——作者提議。
3. 白名單只含 CORRUPT(11)／NOTADB(26)（2.1）——依 PMO 限制。
4. 未驗項見 R-3、R-4。
