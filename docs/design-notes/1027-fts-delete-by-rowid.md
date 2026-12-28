# #1027 FTS 刪除改依 rowid

狀態：已實作（設計已核准，非作者審查「可以」：myaistorage-rev-w1-12）。作者：myaistorage-arch-w1-33。基準：main `80f192f3`。

## 1. 問題

`fts.ulid` 是 UNINDEXED。`_write_row`（更新既有 session）與 `Index.drop` 的 `DELETE FROM fts WHERE ulid=?` 會讀完整個 `fts_content`。

## 2. 做法

不建對照表、不改 schema。**`sessions` 與 `fts` 的同一個 session 用同一個 rowid**，`sessions` 的主鍵索引就是 ulid → rowid。

現行程式寫出來的庫已經是這樣：兩張表同一個交易裡一起刪、一起插，都由 SQLite 給 `max+1`。所以舊庫不需要任何建置步驟。這是從寫入路徑與 SQLite 配號行為推得、用假資料驗過；**真實的庫沒有看**。對不上時退回現行做法，對錯只影響快慢，不影響結果。

### 2.1 刪除

```python
def _delete_fts(db, ulid: str, rowid: int) -> None:
    """rowid：`ulid` 在 sessions 的 rowid（刪掉那一列之前讀）。"""
    hit = db.execute("SELECT ulid FROM fts WHERE rowid=?", (rowid,)).fetchone()
    if hit is not None and hit[0] == ulid:
        db.execute("DELETE FROM fts WHERE rowid=?", (rowid,))
    else:
        db.execute("DELETE FROM fts WHERE ulid=?", (ulid,))   # 現行做法
```

兩個呼叫端：

- `_write_row`：原本的 `SELECT 1 FROM sessions WHERE ulid=?` 改成 `SELECT rowid …`（走覆蓋索引，不讀資料列）；有列才進 `fts_delete` 階段呼叫 `_delete_fts`。
- `Index._delete`：同樣先讀 rowid；**沒有 sessions 列就不刪 fts**（與 #866 對新 session 的假設相同）。順手拿掉沒有呼叫端傳的 `fts` 參數。

### 2.2 寫入

`sessions` 插入後，用它的 `lastrowid` 插 `fts`；那個號碼被別的列占住就讓 SQLite 自動給號：

```sql
INSERT INTO fts(rowid, ulid, text)
SELECT CASE WHEN EXISTS(SELECT 1 FROM fts WHERE rowid=?) THEN NULL ELSE ? END, ?, ?
```

只靠自動給號在正常情況也會一致；明寫 rowid 是讓錯位（例如有人手動動過庫）的列在下次寫入時對回來。

## 3. 派工單的六個問題

1. **對照存哪、誰寫、何時寫**：存在兩張表的 rowid 上，由寫 session 的同一個交易寫。沒有新表、沒有建置步驟、沒有多持鎖。
2. **舊列、過期、指錯列**：刪之前一定核對該 rowid 的 `ulid`。相符才依 rowid 刪；不符或沒有就依 ulid 全掃。舊版與新版輪流寫：每一版的每條寫入路徑都在同一交易裡先刪掉該 ulid 的列再插，所以每個 ulid 最多一列，依 rowid 命中時那就是唯一一列。舊版的寫入保持兩表同步，不會自己造成錯位。
3. **`INDEX_VERSION`**：不動。表與欄位都沒變，舊版讀寫照舊。
4. **所有刪 fts 的地方**：`_write_row`（改）、`Index._delete`（改；`drop` 用）、`Index._setup` 版本不符時的 `DROP TABLE`（整表丟，不改）。`src/agora` 沒有第四處；`memrecall` 用自己的庫，不在本單。
5. **為什麼不選別的**（都比較大，或更差）：

   | 方案 | 不選的理由 |
   |---|---|
   | 新表 `ulid → fts rowid`（單上與 #1023 §4.4 原方向） | 多一張表、每次多寫一列、要處理過期；舊庫沒有對照，每筆第一次更新仍全掃 |
   | `sessions` 加欄位 | 舊版 agora 用不列欄名的 7 值 `INSERT`，會直接失敗 |
   | rowid 由 ulid 雜湊算出 | rowid 稀疏使 FTS 索引變大（§4）；舊列仍要全掃一次 |
   | ulid 建進 FTS 或改 contentless | 改 schema，要升版重建 |

6. **省什麼、不省什麼**：見 §4。

## 4. 量測（全是假資料）

用現行程式建 400 筆（每筆約 2 萬字元）後又做 600 次更新／刪除／新增，兩表 rowid 不一致 0 筆。同一個庫、新連線，單次操作行程讀進的量（不是實體磁碟量）：

| 操作 | 現行 | 改後 |
|---|---|---|
| 更新既有 session（整個 `_write_row`） | 2.93 MB | 0.11 MB |
| `drop` 既有 | 2.92 MB | 0.07 MB |
| `drop` 不存在的 ulid | 2.89 MB | 0.01 MB |

另一組 1500 筆（只量 SQL）：依 ulid 刪 38 MB、依 rowid 刪 0.12 MB。現行的量隨庫大小成長，改後只隨那一筆的大小。

否決「雜湊 rowid」的依據（1500 筆，`fts_data` 大小）：流水號 134 MB；32 位元 174 MB；40 位元 190 MB；62 位元 232 MB。

**省**：rowid 一致的列（現行程式寫的庫預期全部）從第一次更新起就不全掃。

**不省**：

- 錯位的列第一次仍全掃；重寫後該號碼沒被占就對回來。
- 依 rowid 刪仍要讀那一筆的舊文字並重新分詞，時間隨該 session 大小。
- 舊版 agora 寫入時照舊全掃。
- `import` 的其他階段不變；這一段在現場占多少**未驗**（看部署後的 `fts_delete` 階段時間）。

`VACUUM` 可能重編 `sessions` 的 rowid（agora 不執行 `VACUUM`；假資料上手動跑一次沒有改號）。錯位由 §2.1 的核對處理，另用手動改號驗過：沒有刪錯、沒有重複，全部重寫後不一致回到 0。

## 5. 模組與介面

- 只改 `store.py`：新增私有函式 `_delete_fts`，改 `_write_row`、`Index._delete`。公開介面、呼叫端、依賴方向、schema 都不變。
- SOLID：刪哪一列的判斷只在 `_delete_fts` 一處；沒有新的抽象或模組邊。
- 精簡：估實作約 +20／-8 行、測試約 120 行、量測腳本約 200 行（假 session 重用 `measure_continue_mem.py` 的 `SessionGen`）。沒有設定、開關或新相依。

## 6. 契約與測試

新檔 `tests/unit/test_fts_delete_rowid_1027.py`。「有沒有全掃」用 `set_trace_callback` 看實際執行的 SQL，不量時間或位元組。「舊式寫入」＝測試裡照現行 SQL（依 ulid 刪、不帶 rowid 插）直接寫庫。

| 編號 | 契約 | 測試 | 改壞就轉紅 |
|---|---|---|---|
| C-1027-1 | 舊式寫入的既有 session，用 `put` 更新時不執行 `DELETE FROM fts WHERE ulid`，結束時該 ulid 只有一列、是新文字 | T-1 | `_delete_fts` 永遠走依 ulid |
| C-1027-2 | 同樣的庫 `drop` 該 ulid：不執行依 ulid 的刪除，該列消失、別的列不動 | T-2 | `Index._delete` 改回原本的一行 |
| C-1027-3 | 沒有 `sessions` 列的 ulid，`put` 與 `drop` 都不執行任何 `DELETE FROM fts` | T-3 | `_delete` 在沒有列時仍刪 fts |
| C-1027-4 | A 的 `sessions` rowid 在 `fts` 是 B 的列，或沒有列時，更新／`drop` A 只動 A 的列，A 最多一列，B 不變 | T-4（兩表號碼對調、號碼不存在） | 拿掉 `hit[0] == ulid` 的核對 |
| C-1027-5 | 新寫入的兩列 rowid 相同（即使自動給號會是別的值）；目標號碼被別的 ulid 占住時寫入仍成功、對方不變 | T-5：a 先放一列高號碼的 fts；b 占住下一號 | a：改回 `INSERT INTO fts VALUES (?,?)`；b：拿掉 `CASE` 直接指定 rowid |
| C-1027-6 | 舊式寫入與新寫法交錯（更新、刪、重建同一批 ulid，含一開始就錯位的列）後，每個 `sessions` 列恰有一列 fts、文字相同，沒有多的列 | T-6（固定序列） | 依 rowid 不中時不做依 ulid 刪除 |
| C-1027-7 | 開啟既有庫並更新：`sqlite_master` 與 `user_version` 不變，不呼叫 `rebuild_from_mirror` | T-7 | 升 `INDEX_VERSION` 或加表 |

既有的 `test_index_put_fts_866.py` 與 `test_stage_timing_1023.py`（`fts_delete` 階段仍在更新時出現）照舊要過。

## 7. 大索引量測（實作後由隊員跑）

完成判準之一（PMO 2026-12-28）。腳本 `tests/perf/measure_fts_delete_1027.py`，手動跑、不進 CI；結果（改前改後秒數、索引實際大小、限制）寫在 PR 與本單。秒數門檻由 PM 定。

**隔離**：照 `AGENTS.md`「測試隔離」的完整清單（含 `CODEX_HOME`、`AGORA_CODEX_HOME`、`TMPDIR`；`measure_continue_mem.py` 的清單少幾項，不可只抄它），每個行程斷言 `Paths.from_env()` 在腳本自己的暫存目錄、`agora.__file__` 是該版的原始碼。Drive 用 `tests/fakes/fake_rclone.py`。不讀、不複製任何真索引。

**開跑前**：暫存目錄所在磁碟至少 20 GB 可用、記憶體 `available` 至少 8 GB，不足就停。

**假資料**（固定亂數種子）：5400 筆，每筆 body 100 KB（固定詞表組出的中英混合文字）、header 約 4 KB 的合法 session header；預期 `index.sqlite` 約 2.7 GB（照 #1023 §4 的 1500 筆 757 MB 外推），不在 2.5～3.0 GB 就調筆數。由 `acdbcc03` 的 `Index.put` 寫入（等於舊版寫的庫）。另用一個小的假 claude session 先匯入一次，作為完整 `import` 的更新目標。整個 playground 存成快照，每次量之前還原到同一路徑；`import` 起的背景上傳結束後才還原。

**三個版本**（`git archive` 各解到暫存目錄）：`acdbcc03`（#1023 的 `by_source` 修改前）、`80f192f3`（其後、本單前）、本單 head。

| 項目 | 量法 |
|---|---|
| 更新既有 session | 新行程直接呼叫 `Index.put`；記整個呼叫與 `fts_delete` 階段的秒數 |
| 同一 ulid 第二次更新 | 接著上一項再呼叫一次 |
| `drop` 既有 | `Index.drop` |
| `by_source` | `Index.by_source` |
| 完整 `agora import` | 假 session 加一輪後跑指令；記總秒數與各 `stage` 行，確認走的是更新（有 `fts_delete`）、假列一筆沒少 |
| 錯位列（只量 head） | 先把目標列的 `sessions` rowid 改掉，再更新兩次：第一次全掃、第二次快 |

本設計沒有對照表，「舊庫第一次更新」預期就走快路徑；第一、二次分開記正是要驗這一點。

**冷、暖分開**，各跑 5 次，寫中位數與最小、最大：

- 暖：量之前把 `index.sqlite` 整檔讀一遍。
- 冷：`os.sync()` 後，對 playground 內每個檔 `posix_fadvise(..., POSIX_FADV_DONTNEED)`（不需 root；本機試過 200 MB 假檔，清完重讀確實從磁碟來），再開新行程量。同時記讀盤量（`/proc/self/io` `read_bytes`；子行程用 `ru_inblock`）；冷跑幾乎沒讀盤就標為無效。
- 限制：清不到主機與儲存端的快取；Python 與程式檔仍是暖的；只代表這台 worker。不用 `sudo` 清系統快取。

## 8. 風險與未決

- 前提「每個 ulid 最多一列 fts」：現有寫入路徑都維持（自第一版 `a819a7e3` 起都是依 ulid 先刪再插、同一交易提交）。若某個庫早已有重複列（沒有已知成因），依 rowid 命中只刪掉一列；現行全掃會順帶清掉。實際症狀是改寫後舊文字仍搜得到那個 session。接受，不為此加掃描。
- 同一前提下，沒有 `sessions` 列卻有 fts 列的孤兒，`drop` 不再順帶清掉；`search` 以 `JOIN sessions` 查，看不到它。之後同一 ulid 再 `put` 會變兩列、搜尋結果重複；現行程式（#866）本來就這樣，寫入路徑不會產生孤兒。實際症狀是舊文字仍搜得到那個 session；中間 `drop` 過也一樣，這一點與現行不同（現行的 `drop` 會清掉孤兒）。
- 沒有需要 PM 裁定的項目。

PR 切分：一個 PR（`store.py`、新測試、量測腳本、文件）。
