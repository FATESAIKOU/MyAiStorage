# #624 把 `store._really_gone` 提成公開入口

狀態：**設計提案 v2**（照審查：呼叫點計數、改名範圍、T-1 答案表、`cache.py` 呼叫者、私有名計數）；v1 是初稿（架構師；#624 必經架構師）。需要非作者審查。基底：main `4b37a58`。#608 PR-2（#623）的結構審查建議之後做；#611 設計第 4 節也提到。

## 1. 現況

`store._really_gone(drive, ulid, say) -> bool`（`store.py:1722`）是「一個 ID 被列表漏掉或只剩沒有 `session.md` 的孤兒之後，它是不是真的被刪了」的**唯一規則**：用一次單查決定，只有 rclone 說資料夾不在、或資料夾有檔但沒有 `session.md`（孤兒）才回 `True`；在、空、單查失敗都回 `False`（不知道不算刪除）。`say` 是一個收一行字的回呼。

**所有引用（grep `src tests docs`，含 `_really_gone` 字樣）**
| 位置 | 性質 |
|---|---|
| `store.py:1722` | 定義 |
| `store.py:1794`（`_confirm_missing`）、`2281`、`2334`（`upload_batch` 內兩處） | 模組內呼叫（`2277` 是註解、`1767` 是 docstring 字樣） |
| `cli.py:346`（`_lost_in_cloud`） | **跨模組呼叫**：`store._really_gone(drive, ulid, lambda _line: None)`；改動前（#608 之前）就有 |
| `cache.py:242`（`_pull_agora`，即 `pull --not-exist-delete` 的雲端確認） | **跨模組呼叫**：`store._really_gone(drive, ulid, _line)` |
| `tests/` | **沒有任何測試用 `_really_gone` 這個名字**（只有測試函式名含 `really_gone` 字樣，例如 `test_directed_confirm.py:144、190、226、265`）；沒有 `monkeypatch.setattr(store, "_really_gone", …)`，也沒有字串路徑 |
| 文件 | `docs/architecture/overview.md`（227、230、258 行）與歷史設計文件（`491`、`602`、`608`、`611`、`364`）提到名字；`decisions.md` 的 D-44 一處 |
| `store.py` 沒有 `__all__` | 公開與否只靠底線慣例 |

與測試有關的相鄰事實：`tests/unit/test_folder_id_edges.py:128` 會 `monkeypatch.setattr(store, "_directed_look", …)`——`_really_gone` 是以模組全域查找 `_directed_look`，所以改名不影響它。

## 2. 做法與建議

**建議：改名成 `really_gone`，舊名直接刪除、不留別名。改名範圍＝定義 1 處＋ 5 個呼叫點（`store.py` 內部 3 個：1794、2281、2334；跨模組 2 個：`cli.py:346`、`cache.py:242`）＋ 3 處非呼叫字樣（`store.py:1767` 的 `_confirm_missing` docstring、`store.py:2277` 的註解、`docs/design.md:160` 主設計文件），一次改完。**

理由：
- 行為完全不變：只是名字，簽名、回傳、例外都照舊；`_directed_look`、`_folder_state`、`_Look` 等其他私有名**不動**。
- 舊名沒有任何外部引用（tests 沒有、`monkeypatch` 沒有、字串路徑沒有；agora 對外是 CLI，不是 Python API，sidecar 走命令列），所以不需要相容別名；留別名只會留下兩個名字、之後又要清。
- 刪除舊名讓「呼叫端不再引用底線開頭的 `store._really_gone`」可以用一個測試守住（舊名不存在）。
- 公開之後 docstring 要寫成**契約**（現況寫的是歷史說明）：回傳規則、`say` 的型別（收一行字的 `Callable[[str], None]`）、**可能丟的例外**——壞的 `AGORA_LOOK_TIMEOUT_SECONDS`（`look_timeout()`）丟 `StoreError`；rclone 回 0 但輸出讀不懂時 `ValueError`／`TypeError`／`KeyError`／`AttributeError` 會往上冒（#608 的 C-17：`_lost_in_cloud` 把後者當「不知道」）。這是把已經存在的行為寫下來，不是新增。
- 不加 `__all__`（模組沒有，加了反而讓其他名字的公開與否變得含糊）。

**不在這張單（記一筆）**：同一類跨模組私有名耦合還有 `cache.py` 用 `store._listing_with_md5`（2）、`_directed_look`（2）、`_folder_state`（1）、`_forget_folder_record`（1）、`_Look`（1）；`cli.py` 用 `store._fault`（6）、`_put_back`（1）；`private_tmp.py` 用 `store._build_batch`（1）（次數是我再 grep `store\.<名字>` 數的）。這張單只處理 `_really_gone`（#608 結構審查點名的那個）；其他要不要提公開入口，等需要時各自開單，不順手改。

**文件**：同一個 PR 把 `docs/design.md:160`（主設計文件）、`docs/architecture/overview.md`（227、230、258 行附近）與 `decisions.md` D-44 裡的字樣改成 `really_gone`；其餘歷史設計文件（`docs/design-notes/` 下的 `491`、`602`、`608`、`611`、`364`）是當時的紀錄，**不改**（改了會讓它們與當時的程式對不上）。

**PR**：單一 PR，約十行程式（定義＋5 個呼叫點＋2 處註解／docstring 字樣）＋一個 docstring 改寫＋文件同步；單獨可合；不依賴 #619（暫停中）、#626；與 #626 若同時動 `store.py`，改名只是機械替換、衝突容易解。

## 3. 契約與測試草案

- **C-1**：`store.really_gone(drive, ulid, say)` 存在，簽名、回傳、例外與改名前的 `_really_gone` 完全相同：資料夾不在 → `True`；只剩孤兒 → `True`；在（有 `session.md`）→ `False`；空資料夾 → `False`；單查失敗 → `False`（`say` 收到一行說明）；壞的 `AGORA_LOOK_TIMEOUT_SECONDS` → `StoreError`；回應讀不懂 → 往上冒（`ValueError` 等）。
- **C-2**：`store._really_gone` 不存在（`hasattr(store, "_really_gone")` 為假）；`store.py` 全檔、`cli.py`、`cache.py` 的原始碼裡都**不含 `_really_gone` 這串字**（註解與 docstring 也算）。
- **C-3**：行為不變：既有測試（`test_directed_confirm.py`、`test_sync_missing_looks.py`、`test_cli_sync.py`、`test_lost_in_cloud_608.py`、`test_continue_directed_look.py`、`test_folder_id_edges.py`、`test_cache*`／`delete` 相關）**原樣綠**，沒有被改動。

**新測試（一個檔，例如 `tests/unit/test_really_gone_public_624.py`，檔頭 `import _guard`）**
- **T-1（`really_gone` 自己的答案，表格式）**：用既有 `test_directed_confirm.py` 的 `world`／假 rclone 做六格，每格斷言 `store.really_gone` 的回傳與 `say` 收到的行：**不在**（單查 rc=3／`directory not found` → `_folder_state` 的 `gone`）→ `True`；**孤兒**（資料夾有檔、沒有 `session.md` → `_folder_state` 的 `orphans`，`store.py:1648–1665`；#608 設計 9.1 的答案表）→ `True`，`say` 有「只剩沒有 session.md 的檔（孤兒）」；**在**（有 `session.md`，`alive`）→ `False`，`say` 有「直接查還在」；**空資料夾**（`empty`）→ `False`；**單查失敗**（逾時、5xx、離線，`failed`）→ `False`，`say` 有「直接查也失敗」；**回應讀不懂**（rclone 回 0 但輸出不是預期的 JSON）→ **往上拋** `ValueError`（或 `TypeError`／`KeyError`／`AttributeError`），**不是** `False`。**注意**：#608 的 T-6 是 `_lost_in_cloud`（呼叫端）層級的答案——多了 outbox 判斷與列表確認，回應讀不懂在那一層才被接成 `False`——**不是** `really_gone` 的答案，T-1 不可拿 T-6 的表直接套。
- **T-2**：壞的 `AGORA_LOOK_TIMEOUT_SECONDS` → `StoreError`（不是 `False`）。
- **T-3（守門）**：`not hasattr(store, "_really_gone")`；`inspect.getsource(store)`、`inspect.getsource(cli)`、`inspect.getsource(cache)` 都不含 `_really_gone`；`callable(store.really_gone)`。
- **改壞驗證**：`really_gone` 回傳取反 → T-1 紅；把 `cache.py` 的呼叫改回舊名 → T-3 與 `pull --not-exist-delete` 相關既有測試（`AttributeError`）紅——這類測試 grep 命中 `not-exist-delete` 的有 `tests/unit/test_cache.py`、`tests/unit/test_directed_confirm.py`、`tests/integration/test_pull_push.py`（另有 `tests/integration/test_store_drive.py`、`tests/unit/test_tui.py` 也命中這個字樣，是否走到 `cache.py:242` 沒逐一確認）；`cli.py` 同；拿掉孤兒分支 → T-1 的孤兒格紅。

## 4. 未驗
- 沒跑任何測試；T-1 的「答案表」是從 `_really_gone` 的程式（`store.py:1722` 起）與 `_folder_state` 的 docstring 推得（#608 的 T-6 是呼叫端層級，只當對照），實作者要對著 `test_directed_confirm.py` 的 fixture 確認每一格怎麼造。
- 我只 grep 了 `src tests docs`；agora 之外（例如別的 repo 或使用者腳本）有沒有人 `import agora.store` 並呼叫私有名，沒查（私有名，不在相容承諾內）。
- `tui.py` 的 grep 沒有命中 `_really_gone`；其他跨模組私有名的清單來自 grep `store\._` 的計數，沒逐一讀。

## 5. 決策記錄（待核准）
D-47（提案）：把 `store._really_gone` 改名為公開的 `store.really_gone`，舊名刪除、不留別名；行為不變；5 個呼叫點（`store.py` 內部 3、`cli.py`、`cache.py`）與 3 處字樣（`store.py` 的 docstring 與註解、`docs/design.md:160`）一次改完；`overview.md` 與 D-44 的字樣同步，其餘歷史設計文件不改。不採：保留別名（沒有外部引用，留兩個名字只增加之後的清理）；順手公開其他私有名（`_directed_look`、`_listing_with_md5` 等，另案）；加 `__all__`。
