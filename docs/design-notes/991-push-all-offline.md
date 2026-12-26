# #991 `push session --all` 定向查離線回 8／3，README 寫 13

- 工單：MyAiStorage#991。前案：#874（`push --all`）、#797（`publish.OFFLINE`）。
- 基準：`c854dd20`（含 #996 的 main）。狀態：**已實作**（`40db4740`，PR #1002）；非作者審查「可以」；J-991-1～4 PM 全照建議。
- 作者：anthropic/claude-sonnet-5-6（架構師親寫）。非作者審查：Gemini Helium (Low)。
- 結論：**重現成立**。修程式（`drain.py` 約 2 行），不把 README 改成 8／3。

## 0. 判斷點（作者提議；PM 已全照建議裁定）

| 編號 | 內容 | 建議 | 決定者 |
|---|---|---|---|
| J-991-1 | 租約託管的更新定向查離線，`--all` 由 8 改 13（不只 unmanaged 的 3 改 13），那一次不印 `agora-lease-unverified` | 改。#874 §3.2 的順序是 13 在 8／7 之前 | PM |
| J-991-2 | 同一批裡「一筆被別人占用＋一筆離線」由 7 改 13，那一次不印 `agora-lease-conflict`；重連後的下一次 `--all` 才回 7 | 接受。順序同上；上傳（copy）離線的路徑今天就是這樣（由程式推得，未實跑） | PM |
| J-991-3 | 不升 `capabilities.version` | 不升。結束碼的意義不變，是讓實作符合 README | PM |
| J-991-4 | §8 的兩個已知限制（只有垃圾桶佇列離線回 3；只有租約檔呼叫失敗回 8）本單不處理 | 不處理 | PM |

## 1. 重現

暫時副本、假 rclone（`FAKE_RCLONE_FAIL`／`FAKE_RCLONE_FAIL_MESSAGE`），`push session --all` 的結束碼。「定向查」指那幾列的第一段存在檢查（直接查或整批列表）。

| 情境 | 現況 | 套用 §3 後 |
|---|---|---|
| 新的條目，全部離線 | 13 | 13 |
| unmanaged 更新，全部離線 | **3** | 13 |
| managed 更新，全部離線 | **8**＋`agora-lease-unverified` | 13，無 marker |
| unmanaged，超過 K（走整批列表） | **3** | 13 |
| managed，超過 K | **8** | 13 |
| 只有第二段定向查離線 | **3** | 13 |
| 只有垃圾桶佇列離線 | 3 | 3 |
| 非離線的失敗（unmanaged） | 3 | 3 |
| 只有 `lease.json` 的呼叫失敗（Drive 上是自己的租約） | 8 | 8 |
| 一筆被占用＋另一筆定向查離線 | **7** | 13 |

套用 §3 後跑 `test_push_all_874.py`、`test_push_stderr_792.py` 與探針：101 過、2 紅，紅的只有 `test_c797_8_drain_unchanged[False／True]`（它釘的是現況，見 §9）。沒有跑整套。

## 2. 根因

- `drain.run` 只用 `outbox-errors.json` 判斷離線（`drain.py:89-90`）。
- 那個檔只由 `ResultRecorder.failed()` 寫。`_prepare_updates` 的四個離線分支（`store.py:3366`、`:3427`、`:3519`、`:3605`）只呼叫 `publish.note_offline`，沒有呼叫 `rec.failed`。
- 所以 `offline` 是 False，往下走 `cli._drain`（`cli.py:3736-3739`）：看過租約的 id 由 `unverified_if_seen` 得到 8，其他是 3。
- #797 已經在 `publish.OFFLINE` 記下這些 id，但只有 `cache.push` 讀。

## 3. 模組切割與介面

只改 `src/agora/drain.py`：

```python
from agora import background, cache, outbox_errors, publish, store
...
offline = any(u in publish.OFFLINE
              or (entries.get(u, {}).get("kind") == "offline" and entries[u]["at"] >= since)
              for u in left)
```

- `drain.run`、`Result`、`cli._drain` 的簽名與結束碼順序不變。
- `publish`、`store`、`cli` 不改；`outbox-errors.json`、`outbox status`、`push <id>`、stderr 行格式不變。`--all` 仍不印 `agora-remote-offline`。
- `outbox-errors.json` 的判斷**保留**：整輪被 `StoreError` 中止時由 `upload_batch` 的 `except` 記下（`store.py` `upload_batch`），那些 id 不一定在 `OFFLINE`。
- `OFFLINE` 每輪 `upload_batch` 開頭清空，所以讀到的是最後一輪。每一輪都重送整個 outbox，剩下的 id 在最後一輪都重新判過。不需要在 `drain` 另外清。

## 4. 依賴方向

新增一條邊 `drain → publish`。`publish` 只 import `lease`、`store`，不成環。總圖的 `drain` 那一行同次更新。

## 5. SOLID

- SRP：符合。分類仍只在 `drain`。
- OCP：符合。不加分支到 `cli`。
- LSP、ISP：不適用（沒有新型別或介面）。
- DIP：讀 `publish` 的模組層級 dict，和 `cache.push` 相同的既有做法（D-797-1）；不另抽介面。

## 6. 精簡

- 重用：`publish.OFFLINE`／`note_offline`（`publish.py:41-46`）。
- 估計：原始碼約 2 行；測試 60～80 行；文件 README 一列。
- 沒有更小的案。

## 7. 捨棄的方案

- **在四個分支補 `rec.failed`**：managed 仍回 8（`outbox-errors` 排除被租約拒絕的 id，C-49），而且會改到 `outbox status`。
- **README 改寫成 8／3**：違反 #874 §3.2 的順序，也違反 MLP 指名要的 13。
- **只看 `OFFLINE`、拿掉 `outbox-errors`**：漏掉整輪中止的情形。

## 8. 風險與已知限制

- 只有垃圾桶佇列離線仍回 3（`process_trash_queue` 只警告）。
- 只有租約檔的呼叫失敗仍回 8：租約取得只回代碼、不帶原因（由程式推得，與 #797 的限制相同）。
- `folder_ids`、`really_gone`、`_sessions_verdict` 的查詢失敗不在本單範圍，沒有驗。
- PR #998（#992）只改 `cache.push` 第二輪彙整；`--all` 不經過它。只可能在 `test_push_stderr_792.py` 有文字衝突。

## 9. 給實作的契約

共同前提：假 rclone、`push session --all`、`FAKE_RCLONE_FAIL_MESSAGE` 明寫（離線字樣或 `injected failure`）。

| 編號 | 輸入 → 輸出 | 今天 |
|---|---|---|
| C-991-1 | unmanaged 更新、全部離線 → exit 13，stdout `{"remaining": 1}`，stderr 無 `agora-remote-offline`，條目仍在 outbox | 紅（3） |
| C-991-2 | managed 更新、全部離線 → exit 13，stderr 無 `agora-lease-` 行 | 紅（8） |
| C-991-3 | `store.DIRECTED_BATCH_MAX=0`，managed 與 unmanaged 全部離線 → 13 | 紅（8／3） |
| C-991-4 | 只有第二段定向查離線 → 13 | 紅（3） |
| C-991-5 | 非離線失敗 → unmanaged 3、managed 8 | 護欄 |
| C-991-6 | 只有租約占用、沒有離線 → 7 帶 marker | 護欄（既有 C-874-7） |
| C-991-7 | outbox 空、只有垃圾桶佇列離線 → 3 | 護欄 |
| C-991-8 | 一筆被占用＋另一筆定向查離線 → 13，兩筆都留著，stderr 沒有以 `agora-lease-conflict ` 開頭的行（`[agora] …` 診斷行照舊） | 紅（7）；依 J-991-2 |
| C-991-9 | `publish.note_offline` 換成 no-op、新條目全部離線 → 仍是 13 | 護欄（擋「只看 `OFFLINE`」） |

## 10. 測試策略與文件

- 測試放新檔 `tests/unit/test_push_all_offline_991.py`，重用 `test_push_all_874.py` 與 `test_lease_exit_695.py` 的 fixture。
- C-991-4、-8 用替身換掉 `store._confirmation_look`，回 `store._Look(None, {}, store.StoreError(<離線字樣>, returncode=1))`。
- C-991-8 要先建兩筆、再改兩筆（`_new` 會順便送掉待送的編輯）。
- `test_push_stderr_792.py` 的 `test_c797_8_drain_unchanged` 改為兩個參數都是 13；#797 設計的 C-797-8 列加一行「#991 起為 13」。
- README 結束碼表的 13 列改為（保留「不印 `agora-remote-offline`」這串，`test_c14_the_readme_says` 在查）：
  「| 13 | 這次 drain 有剩下的 id 是因為離線（列 Drive、查單一 session、上傳或上傳後確認連不上），租約託管的也算 | 不印 `agora-remote-offline`，也不印 7／8 的租約行：13 排在 7／8 之前；`push <id>` 的離線仍是 exit 2 |」
- #874 設計 §3.3「為什麼 13 不印 marker」那一條加一行修訂：離線的來源是 `outbox-errors.json` 加 `publish.OFFLINE`。
- 一個實作 PR。
