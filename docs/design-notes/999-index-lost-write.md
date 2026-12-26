# #999 索引檔被重建後，舊連線的寫入回報成功卻看不到

- 工單：MyAiStorage#999（優先度低，改動求小；架構師必經）。查證：#990（探針在留言）。相關：#800（`record_pushed`）、#979（D-979-1）。
- 基準：`3c91a05d`。狀態：**已實作**（`0bbd9c3c`、`2aedea1f`，待合併）；J-999-1～4 PM 全照建議。
- 作者：anthropic/claude-sonnet-5-6（架構師親寫）。非作者審查的發現只在測試，已補。

## 0. 判斷點（作者提議；PM 已全照建議裁定）

| 編號 | 內容 | 建議 | 決定者 |
|---|---|---|---|
| J-999-1 | 寫完比對索引檔身分、換過就重做（不加鎖），或寫入前取 `index.lock` 的共享鎖 | **不加鎖**。#800 的「不取鎖、不建庫、不重建」與 C-800-11(e) 原樣保留。代價是 §6-1 的窗口沒有關上 | PM |
| J-999-2 | #990 只實測 `put` 與 `record_pushed`；`drop`、`add_missing`、`unmark_missing` 是否一起 | 一起。同一個函式，不多成本 | PM |
| J-999-3 | 重做後索引檔又被換掉 | 不再試。`Index` 丟 `sqlite3.OperationalError`；`record_pushed` 警告並回 False | PM |
| J-999-4 | 長壽命 `Index` 的查詢仍看舊檔（到下一次寫入才換） | 本單不處理：#990 沒列為傷害 | PM |

## 1. 問題與重現

索引檔損壞或未就緒時，另一行程會刪檔重建（只在 `LOCK_EX` 下）。已經開著舊檔的連線之後寫入會成功，但寫進已被刪掉的檔。

- 寫入者：`Index.put`／`drop`／`add_missing`／`unmark_missing`（`store.py:4696-4726`）、`record_pushed`（`store.py:4449-4507`）。
- #990 的探針 `PROBE990_ASSERT=push` 與 `old`：基準上兩條都 `AssertionError`；套 §3 的原型後兩條都通過（2026-12-26，暫時副本）。
- 同一原型跑 `tests/unit` 的 index／sync／missing／TUI／#800 各檔：712 passed（暫時副本；整套未跑）。
- `_index_base` 只讀，#990 沒看到傷害，不改。

## 2. 為什麼寫後比對就夠

各呼叫端都是**先改 mirror、再寫索引**，重建讀的是 mirror。所以：

- 換檔在 COMMIT **之後**：重建較晚，讀到的 mirror 已含這次內容。
- 換檔在 COMMIT **之前**：COMMIT 後索引路徑的 `(st_dev, st_ino)` 和連線開的檔不同，看得出來。舊連線還開著舊 inode，新檔不會重用它。

例外見 §6-3、§6-4。

## 3. 模組切割與介面

只改 `src/agora/store.py`。公開簽名不變。

```python
def _file_id(path: Path) -> tuple[int, int] | None:      # (st_dev, st_ino)；檔不存在 → None

class Index:
    # __init__ 記下 paths；_connect 開檔後記 self._file = _file_id(path)（呼叫時都持有 index.lock）
    def _write(self, apply: Callable[[], None]) -> None:
        for _ in range(2):
            with self._tx():
                apply()
            if self._building or _file_id(路徑) == self._file:
                return
            fresh = Index(self._paths)          # 丟例外時 self 保持原狀
            self.db.close()
            self.db, self._file = fresh.db, fresh._file
        raise sqlite3.OperationalError("index file replaced while writing")
```

- `put`、`drop`、`add_missing`、`unmark_missing` 改走 `_write`。後兩個先把 `ulids` 轉成 list 再交給 `apply`（重做時不能重讀 generator）。
- `_building`：`__init__` 持 `LOCK_EX` 跑 `rebuild_from_mirror` 時為 True，不比對。否則這時重開會在同一行程再取鎖而卡住。
- `record_pushed`：現有本體改成私有的 `_record_once(...) -> bool | None`。開連線**之前**記身分，COMMIT 後不同就回 None。`record_pushed` 最多呼叫兩次；兩次都 None → 警告、回 False。每一次照舊重檢期限、用 `mode=rw`、重檢版本／資料表／`expect`／mirror md5。
- 不取任何新鎖。`Index(...)` 在沒有持 `index.lock` 時呼叫，D-979-1 不變。

## 4. 依賴方向與 SOLID

- 沒有新模組、新 import、新相依；總圖不變。
- SRP：符合（換檔偵測集中在 `_write` 一處，加上 `record_pushed` 的外層）。OCP：符合。LSP、ISP、DIP：不適用。

## 5. 精簡

- 重用：`Index()` 既有的建立／重建流程、`_tx`、`record_pushed` 既有的條件寫入。不另寫重連邏輯。
- 原型：原始碼增 46 行、刪 12 行。測試估 90 行。
- 更小的案：只偵測、不重做（`record_pushed` 回 False、`put` 留 pending 標記）。沒選：`drop` 與缺席標記沒有補寫的路，探針也不會轉綠。
- 捨棄：寫入前取共享鎖（改 #800 契約、要處理同行程自鎖）；重建時不刪檔而原地清表（改 #872）。

## 6. 風險與已知限制

1. `record_pushed` 的連線在「開檔」到「第一條語句」之間被換檔，可能是舊主檔配新 `-wal`（推論，未實測）。寫後比對看得出換檔，但擋不住這個窗口。
2. 重做寫的是呼叫端原本的內容。若另一行程在兩次之間已把較新版本寫進新索引，`put` 會蓋回舊的（`put` 本來就不比版本，同 #800 的 K1；下次 sync 依雲端 md5 修正）。`record_pushed` 有 `expect` 條件，不會。
3. `store.py:5339` 先 `drop`、後刪 mirror 檔；重建剛好落在兩者之間，該列會回來，下次 sync 再處理。
4. `cloud_missing` 標記本來就不在 mirror，任何重建都會清掉（既有行為）；本單只保證換檔**之後**的寫入看得到。
5. 舊連線寫入時直接丟 sqlite 錯誤的情形照舊往外丟，不重試（不是「回報成功」）。

## 7. 給實作的契約

「換檔」＝刪掉 `index.sqlite`／`-wal`／`-shm` 後另建一個 `Index(paths)`。

| 編號 | 輸入 → 輸出 | 今天 |
|---|---|---|
| C-999-1 | 開著的 `Index` A → 換檔 → `A.put(u, …)` 正常回傳 → 全新唯讀連線看得到 `sessions` 與 `fts` 列 | 紅 |
| C-999-2 | 同上，`A.drop`、`A.add_missing`（傳 generator）、`A.unmark_missing` → 全新連線反映結果 | 紅 |
| C-999-3 | `record_pushed` 開連線後、COMMIT 前換檔，新檔該列＝`expect`、mirror＝`md5` → 回 True，全新連線該列＝`md5` | 紅 |
| C-999-4 | 同 3，但新檔該列已是 `md5` → 回 False、列不變 | 紅（回 True） |
| C-999-5 | 兩次嘗試都換檔 → `put` 丟 `sqlite3.OperationalError`（`remember` 走既有路徑留 pending 標記）；`record_pushed` 回 False、一行警告；各恰嘗試 2 次 | 紅 |
| C-999-6 | `record_pushed` 第二次嘗試時索引檔不存在 → 回 False，沒有建出 `index.sqlite` | 紅（回 True） |
| C-999-7 | 兩次嘗試之間期限用完 → `DeadlineExceeded` | 紅 |
| C-999-8 | 沒換檔：每次寫入恰一個 `_tx`，寫入不呼叫 `flock`；`record_pushed` 不取鎖 | 護欄 |
| C-999-9 | `__init__` 的重建不觸發重開；#800／#872／#886／#979 既有測試一字不改仍綠 | 護欄 |
| C-999-10 | `record_pushed` 在記下檔身分之後、`sqlite3.connect` 之前換檔 → 看得出來並重試；新檔該列＝`md5`（回 False：第二次看到已是 `md5`） | 紅 |

## 8. 測試策略

- 新檔 `tests/unit/test_index_lost_write_999.py`，同一行程內用兩個 `Index` 物件換檔即可，不需多行程或損壞檔。
- C-999-3～7 的注入點：包 `sqlite3.connect` 或 `store.md5_file`（它在交易內、COMMIT 之前）。
- 一個實作 PR。
