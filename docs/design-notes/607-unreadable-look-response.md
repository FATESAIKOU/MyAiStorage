# #607 讀不懂的單查回應：`Drive.list_one` 當邊界，所有呼叫端一起當成查詢失敗

狀態：**已實作**（設計 v7，PR #632 經七輪非作者審查合併；#607 必經架構師，實作經結構審查）。實作 PR 改了 `src/`、`tests/`、`openspec/`。

## 1. 要回答的問題

#602 的 R-11：`Drive.list_one` 對 rclone 的輸出直接 `json.loads`；rclone 回 0 但輸出不是 JSON（或形狀不對）時，丟出的是 `ValueError`／`TypeError`／`KeyError`／`AttributeError`，不是 `StoreError`。`_directed_look` 只接 `StoreError`，所以這些例外會穿過它。#602 只在 `seen_current` 一處接；#608 在 `cli._lost_in_cloud` 又接一處。其他呼叫端沒有逐一看過。

原則（PM）：**讀不懂＝查詢失敗＝沒有定論**；不得誤判為「不在」，不得中斷整輪。

## 2. 現況：每個呼叫端遇到「rc=0、輸出讀不懂」會怎樣（逐一讀過，行號是本分支 head `5088eee`）

`Drive.list_one` 的直接呼叫端（5 個：`store.py:1382`、`1405`、`1437`、`1640`〔`_directed_look` 內〕、`3637`；第 13～15 列加上第 1 列）與 `_directed_look` 的直接呼叫端（6 個），`really_gone` 的呼叫端（5 個）：

| # | 呼叫端（檔案:行） | 今天遇到讀不懂 | 後果 | 結論（「改碼」＝要動程式；「行為改變」＝程式不動、行為隨 `list_one` 變） |
|---|---|---|---|---|
| 1 | `store.py:1640` `_directed_look`（所有「還在不在」的樞紐；只接 `StoreError`） | 例外穿過 | 下面所有 `_directed_look` 呼叫端都受影響 | **不改本體**：`list_one` 改丟 `StoreError` 後，既有的「rc≠3 且沒有 `directory not found`」分支自然回 `_Look(None, {}, e)`＝`failed` |
| 2 | `store.py:1698` `seen_current`（#602 的 R-11 那一處，接四種例外） | 接住、回 `None`、說「回應讀不懂」 | 正確，但是靠呼叫端自己接 | **不改碼（`except` 保留，J-11）**：JSON 讀不懂現在由 `list_one` 變 `StoreError`、走 `failed` 的單一警告「查詢失敗或逾時」，這個 `except` 對 JSON 讀不懂不再觸發；但它仍接住非 UTF-8 輸出的 `UnicodeDecodeError`（`ValueError` 子類，今天由它轉成「警告＋完整同步」），刪掉會讓這種 `continue` 從「完整同步」變成失敗（回歸）。零回歸；刪除留給編碼那張 d 單。只改 docstring |
| 3 | `store.py:1750` `really_gone`（docstring 寫「raised, never read as `False`」，#624 的 T-1 把它釘成契約） | 例外往上拋 | 見 4～8 | **行為改變（只改 docstring，不改碼）**：單查讀不懂時不再拋；回 `False`，`say` 一行（`failed` 那一行，帶原因）。根 ID 未設定的 bootstrap 例外照舊，見 C-5 |
| 4 | `store.py:1809` `_confirm_missing`（`sync` 的缺失確認，經 `really_gone`） | 例外穿出 `sync` | **整輪 sync 中斷**（`sync_child` 回 2、前景 `search` 印「非預期的錯誤」）。而且游標是在 `really_gone` 之後才寫（`write_atomic(cursor, ulid)`），出錯那一筆沒寫到游標：下一輪從同一個位置的同一筆開始問，**每一輪都卡在它，排在它後面的永遠問不到**（一個資料夾回壞輸出就卡住整個缺失確認）。已標記的不受影響（增量落盤），但新候選收斂不了 | **行為改變（不改碼）**（靠 3）：回 `False`＝不標記、游標前進、後面的照問 |
| 5 | `store.py:2296` `upload_batch` 第一次存在檢查（經 `really_gone`） | 例外穿出 `upload_batch` | 還沒複製任何東西，沒有半套狀態，但**整批 outbox 都不送**：`background.run` 沒接，上傳程序死掉，下一個指令再起、再死；一筆壞資料夾擋住 outbox 裡所有 session | **行為改變（不改碼）**（靠 3）：回 `False`＝這筆 `entries.pop`、`left.append`，其餘照送 |
| 6 | `store.py:2349` `upload_batch` 第二次存在檢查 | 同 5 | 同 5；前面幾筆可能已經 `_rescue_deleted` | **行為改變（不改碼）**（靠 3）：同第一次檢查 |
| 7 | `store.py:1833` `_recreated_by_us`（經 `_directed_look`；呼叫點 `2391`、`2515`） | 例外穿出 `upload_batch` | `2515` 在**複製之後**：段與 session.md 已經送了、outbox 還沒清，資料夾紀錄還在；例外讓這一輪停在半路，下一輪又走到同一處再停，上傳卡住。`2391` 在複製之前，同 5 | **行為改變（不改碼）**（靠 1）：`_folder_state` 說 `failed`，既有的 `why = {"failed": …}` 分支回 `False`，這筆留在 outbox 等下一輪，其餘照走 |
| 8 | `store.py:3539` `delete_session`（purge 失敗、列表說不在之後的單查） | 例外穿出 | `background.process_trash_queue` 只接 `StoreError`，例外穿出 `run`：**垃圾桶佇列按 ULID 排序，一筆壞的卡住後面所有的**，每一輪都這樣。本機與 outbox 沒被動（purge 失敗在前）；這個「不動」是對的，但不該卡住別人 | **行為改變（不改碼）**（靠 1）：`look.there is None` 分支丟既有的 `StoreError`「purge 失敗…直接查也失敗（…）」，佇列留著、往下一筆 |
| 9 | `cli.py:346` `_lost_in_cloud`（#608 C-17 自己接四種例外回 `False`） | 接住、回 `False` | 正確，但同樣是呼叫端接；而且 `TypeError`／`AttributeError` 會吞掉程式錯誤 | **不改（保留 `except`，J-6）**：單查讀不懂時 `really_gone` 已回 `False`，不靠它；但根 ID 未設定時的 bootstrap 壞回應（見 C-5）仍會丟，這個 `except` 是它唯一的接點，所以**留著**，`_lost_in_cloud` 因此對任何讀不懂都回 `False`。只改 docstring 與註解（寫明兩個來源）。`TypeError`／`AttributeError` 會被它吞掉的缺點是既有的，不在本單 |
| 10 | `cache.py:242` `_pull_agora` 的 `--not-exist-delete`（經 `really_gone`） | 例外穿出 `_pull_agora`，被 `pull` 迴圈的 `except Exception` 接成「{id} 拉不到：JSONDecodeError…」 | 沒有誤刪、沒有中斷整輪（每個 id 各自接），但說的話不對（沒說「確認不了，本機不動」） | **行為改變（不改碼）**（靠 3）：走既有的 `_line("…確認不了雲端真的沒有它，本機的副本不動；下一次再試")` |
| 11 | `cache.py:390` `_fresh_drive` 的 `_directed_look(drive, "")`（`sessions/` 本身） | 例外穿出，`push` 迴圈的 `except Exception` 接成「傳不上去」 | 沒有誤判（沒讓 revive 通過）、沒中斷整輪；字樣不對 | **行為改變（不改碼）**（靠 1）：`failed` → 既有的 `StoreError("…直接查 sessions/ 也失敗（…）")` |
| 12 | `cache.py:421` `_push_back`（`--not-exist-upload`） | 例外穿出，同 11 | 沒有誤判、沒傳 | **行為改變（不改碼）**（靠 1）：`look.there is None` → 既有的「Drive 上查不動 … 這次不傳」 |
| 13 | `store.py:1382` `_push_session_md_only`、`1437` `_push_chunked` 上傳後驗證（`list_one`） | 例外穿出 `push_mirror` | 檔已經傳了，驗證沒結論。`push` 迴圈各自接，這個 id 算失敗、下次重試；沒有誤報成功 | **不改邏輯**，靠 C-2 變成 `StoreError`（訊息從「Expecting value: line 1…」變成讀得懂的一句）。**不得**因為讀不懂就當成「md5 不符」以外的結論；`StoreError` 本來就是這兩處的失敗 |
| 14 | `store.py:1405` `_push_chunked` 傳之前的 `on_drive` | 例外穿出 | 還沒傳東西，這個 id 失敗。**不得**讀成 `{}`（那是「資料夾不在，全部重傳」，只有 rc=3 或 `directory not found` 才是） | **不改邏輯**：`StoreError` 且 `returncode is None`、訊息沒有 `directory not found`，既有的 `else: raise` 就是這條。C-2 的訊息要保證這點 |
| 15 | `store.py:3637` `_segments_gone`（下載段失敗後問「是不是 Drive 已經沒有」） | 例外穿出（它只接 `StoreError`） | 原本的下載錯誤（`failure`）被蓋掉，變成 `ValueError`；`show --raw`／`continue`／`edit` 的訊息是「非預期的錯誤」 | **行為改變（不改碼）**（靠 C-2）：`StoreError` 被既有的 `except StoreError: return False` 接住，「下載自己的錯誤照舊」 |

**不在這張單、但同類（列出，不做）**：`Drive.list_sessions`（`store.py:643`）、`list_sessions_with_ids`（`663`）、`folder_ids`（`678`）、`folder_id()`（`625`，bootstrap 讀壞回應見 C-5）的 `json.loads`／`e["Name"]` 讀不懂時同樣丟例外。`_listing_with_md5`（`1583`）也只接 `StoreError`，所以完整列表讀不懂會讓 `sync`／`upload_batch` 的列表分支整個中斷。這是**整份列表**，不是單查；列表有自己的「沒有定論」語意（`StoreError` 回傳給呼叫端、`None` 是沒有 `sessions/`），而且 `list_sessions` 讀不懂不會產生「不在」的誤判（完整列表本來就只當證據之一，缺失還要單查確認）。要不要統一是**另一張單**（見 J-3）。

## 3. 做法與建議

**把邊界放在 `Drive.list_one`**：它是 rclone 的轉接層，`_run` 已經把「逾時」「叫不起 rclone」「rc≠0」都轉成 `StoreError`；「rc=0 但輸出不是它要讀的形狀」是同一類，應該同一個地方轉。這樣 15 個呼叫端裡 13 個不用自己知道「有四種例外」，`_directed_look` 的唯一規則（「不存在」只有 rc=3／`directory not found`）不變。

`list_one` 的讀法（契約見第 5 節）：

```
def list_one(self, ulid, *, timeout=None) -> dict[str, str]:
    out = self._run("lsjson", f"gdrive:sessions/{ulid}", "--hash", "--files-only", timeout=timeout)
    try:
        entries = json.loads(out or "[]")
        if not isinstance(entries, list): raise ValueError
        files = {}
        for e in entries:
            name = e["Name"]                      # 條件見 C-2
            hashes = e.get("Hashes")              # 不用 `_md5`（見 C-2）
            if hashes is not None and not isinstance(hashes, dict): raise ValueError
            md5 = (hashes or {}).get("md5", "")
            if not isinstance(name, str) or not name or not isinstance(md5, str): raise ValueError
            files[name] = md5
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise StoreError("rclone lsjson 的回應讀不懂（不是檔案清單的 JSON）") from None
    return files
```

（示意，不是要照抄的實作；**讀不懂的條件只以 C-2 為準**，不一致時照 C-2。）

要點：
- **接這四種是對的，因為 try 只包「讀 rclone 輸出」這幾行**，不包 `_run`（`_run` 內的 `folder_id()` 會讀設定檔，設定檔壞掉的 `ValueError` 不能被當成「rclone 回應讀不懂」）。
- **訊息規則（C-2）是本單最重要的負面條件**：`_directed_look` 與 `_push_chunked` 都用子字串判斷「資料夾不在」，訊息若帶輸出，含這幾個字的壞回應就會被讀成「不在」（後果是刪本機副本或重傳）。條文只在 C-2。
- **編碼（rclone 輸出不是 UTF-8）不在本單**：`_run` 不動，這種輸出的行為今天怎樣就怎樣（J-1 撤回，另開 d 單，見 §8）。本單的「讀不懂」只指 rc=0 但輸出不是檔案清單的 JSON。
- **所有現有的 `except` 都保留**（J-11）：`seen_current` 的 `except` 仍接非 UTF-8 輸出的 `UnicodeDecodeError`（零回歸）；`cli._lost_in_cloud` 的 `except` 還接 bootstrap 的壞回應（J-6）。兩者吞 `TypeError`／`AttributeError` 的缺點是既有的，連同編碼問題由那張 d 單一併處理（屆時才刪死碼）。

被捨棄的方案：
- **A. 只改 `_directed_look`（接四種例外轉 `_Look(None)`）**：能修 1～12，但 13～15（`list_one` 的非單查呼叫端）還是丟原始例外；而且 `_directed_look` 變成第三個「知道這四種例外」的地方。捨棄。
- **B. 每個呼叫端自己接**（#602、#608 的做法，再補 8 處）：15 處各接一次，下一個新呼叫端又會漏；且 `TypeError`／`AttributeError` 在呼叫端會吞程式錯誤。捨棄。
- **C. `really_gone` 內接**：只修 3～6、9、10；`_recreated_by_us`、`delete_session`、`cache` 兩處、`_segments_gone` 不經它。捨棄。
- **D. 讀不懂當成「空資料夾」（`{}`）**：`empty` 也不是 `gone`，看起來安全；但 `_push_chunked` 會讀成「Drive 上什麼都沒有」而重傳全部，`_segments_gone` 會讀成「段都沒了」而去追新版 manifest。捨棄。

## 4. 結構檢查（SOLID 與依賴方向）

- **模組切割**：只動 `store.Drive.list_one` 的程式；`seen_current`、`really_gone`、`_directed_look` 只改 docstring（C-5、C-13，§9；`except` 保留）；`cli.py` 只改 `_lost_in_cloud` 的 docstring 與註解；`cache.py` 不動程式（行為跟著變）。沒有新模組、沒有新私有名、沒有新公開名。
- **依賴方向**：不變。
- **S（單一職責）**：符合，且更好——「把 rclone 的輸出讀成檔案清單、讀不了就是 `StoreError`」屬於 `Drive.list_one`，「這個失敗算不算不在」屬於 `_directed_look`／`_folder_state`，各一處。
- **O／L**：`list_one` 的回傳型別不變、失敗型別收斂到 `StoreError`（它的簽名本來就會丟 `StoreError`）；單查讀不懂時 `really_gone` 的例外集合縮小（拿掉四種），呼叫端既有的 `except` 對 JSON 讀不懂變成多餘（保留，J-11）而非錯誤；bootstrap 的來源不在縮小範圍內（J-6）。
- **I／D**：不適用（沒有新介面；`Drive` 仍是具體類別，測試用 `monkeypatch`／假 rclone）。
- **介面相容性**：`really_gone` 的 docstring 契約變了（#624 D-47 寫的「Raises ValueError…」要改）：這是**有意的行為變更**，不是語意不變的改名；#624 的 T-1 測試翻轉（第 6 節）。

## 5. 契約（給實作；每條可由測試驗證）

每一條的測試名稱與層級在第 6 節。「讀不懂」指 rclone rc=0 且 stdout 不是 `lsjson` 的檔案清單 JSON。**非 UTF-8 的輸出不在本單**：`_run` 的 `UnicodeDecodeError` 照舊穿出（既有），不算讀不懂；`seen_current` 保留的 `except` 照舊接它（J-11）。

- **C-1（`list_one` 的好路徑，不變）** rc=0 且 stdout 是 JSON list、每個元素是 dict、`Name` 是非空字串、`Hashes` 缺或 `null` 或 dict（只有「缺」與 `null` 算沒有 Hashes）、md5（有的話）是字串 → 回 `{Name: md5}`（沒有 md5 的檔是 `""`）。stdout 為空字串或 `[]` → `{}`；只有空白或換行（如 `"\n"`）不算空，照 C-2 是讀不懂。
- **C-2（`list_one` 讀不懂 → `StoreError`）** rc=0 且下列任一（stdout 已成功解碼為文字；非 UTF-8 不在本單）：stdout 不是合法 JSON；JSON 不是 list（物件、字串、數字、`null`）；元素不是 dict；元素沒有 `Name`、或 `Name` 不是字串、或是空字串；`Hashes` 存在、不是 `null` 也不是 dict（`[]`、`0`、`""`、`false`、字串等 falsy 或 truthy 一律算；**不沿用 `_md5` 的 `or {}`**）；md5 不是字串；`json.loads` 丟 `RecursionError`（深巢狀輸入）→ 丟 `StoreError`，`returncode is None`，訊息以「rclone lsjson 的回應讀不懂」開頭，**不含 rclone 的輸出內容**、**不含 `directory not found`**（即使輸出本身含這幾個字）。不回傳部分結果。（為什麼 `Name` 要驗：`[{"Name": 5}]` 今天回 `{5: ""}`，`_folder_state` 讀成 `orphans`、`really_gone` 回 `True`，是真的誤判成「不在」。空輸出照舊讀成 `{}`＝`empty`，不會是 `gone`，不改。）
- **C-3（已撤，J-10）** 編號保留不重排（讓 C-4…C-15 與測試名、報告的引用不變）；原條文（`_run` 的解碼失敗轉 `StoreError`）撤回，另開 d 單。
- **C-4（`_directed_look`）** 讀不懂 → `_Look(there=None, files={}, error=<C-2 的 StoreError>)`，`_folder_state` 是 `"failed"`；**不得**是 `gone`、`orphans`、`empty`。`AGORA_LOOK_TIMEOUT_SECONDS` 不合法仍丟 `StoreError`（在 try 之前，不變）。
- **C-5（`really_gone`）** 單查讀不懂（根 ID 已設定）→ 回 `False`，`say` 收到一行，含「直接查也失敗」與「回應讀不懂」；不丟。**根 ID 未設定時 bootstrap 讀壞根目錄列表（JSON 讀不懂這一種）照舊丟 `ValueError`／`KeyError`／`TypeError`（既有，J-6，不改）**；docstring 的 Raises 寫「`StoreError`（逾時設定）」與這一句。
- **C-6（`sync`／`_confirm_missing`）** 一輪裡某個候選的單查讀不懂：該筆不標記，游標前進到它，後面的候選照問，`sync` 正常結束並寫 `last-sync`，不丟。（對照今天：丟、游標不動、下一輪同一筆再丟。）
- **C-7（`upload_batch` 的存在檢查）** 一筆 update 的單查讀不懂（第一次檢查或第二次檢查）：該筆留在 outbox（出現在回傳的 `left`），**同一輪的其他 entry 照送**，不丟；`_rescue_deleted` 不被呼叫（不當成已刪）。
- **C-8（`_recreated_by_us`）** 讀不懂 → 回 `False`，`say` 含「直接查也失敗」與「回應讀不懂」；`blocked` 不被填。（呼叫端既有的處理：留在 outbox 等下一輪。）
- **C-9（`delete_session`／`process_trash_queue`）** purge 失敗、列表沒有它、單查讀不懂 → `StoreError`（「直接查也失敗」），本機鏡像與 outbox 不動、佇列檔不刪；`process_trash_queue` 接住、印一行、**繼續處理排在後面的 ULID**。（整份列表讀不懂不在此條，見 §8 J-4。）
- **C-10（`cli._lost_in_cloud`）** 單查讀不懂 → `False`（來自 `really_gone`）；根 ID 未設定時的 bootstrap 壞回應（見 C-5）→ `False`（來自**保留的** `except`，J-6）。`cli.py` 的 `except (ValueError, TypeError, KeyError, AttributeError)` 不動。`edit`、補存、`continue` 的行為與 #608 的 T 表相同（C-17 的格子「回應讀不懂」答案不變）。（整份列表讀不懂不在此條，見 §8 J-4。）
- **C-11（`pull --not-exist-delete`）** 讀不懂 → 本機副本不動，輸出含「確認不了雲端真的沒有它，本機的副本不動」，不是「拉不到：…」。
- **C-12（`push --not-exist-upload`、`_fresh_drive`）** 單查讀不懂 → 該 id 被拒（`_push_back` 的「Drive 上查不動 … 這次不傳」；`_fresh_drive` 的「直接查 sessions/ 也失敗」），Drive 沒被寫，`push` 其他 id 繼續。
- **C-13（`seen_current`；`except` 保留，J-11）** 讀不懂 → `None`，**恰好一個**警告（以「直接查 <ulid> 沒有定論（」開頭、「），改走完整同步」結尾，與現行 `seen_current` 的字串一致；括號裡是 `查詢失敗或逾時`），**恰好一次** rclone 單查；`seen_current` 的 `except (ValueError, TypeError, KeyError, AttributeError)` **保留**（零回歸）：JSON 讀不懂不再到達它（`list_one` 已轉 `StoreError`），非 UTF-8 的 `UnicodeDecodeError` 仍由它接住、走原本的「警告＋完整同步」（警告字樣為既有的「回應讀不懂」，且仍是恰好一個、一次單查）；`md5_file` 的 `TypeError` 仍往上拋（#602 C-8b 不變）。
- **C-14（`_segments_gone`／`_ensure_segmented`）** 下載段失敗後，單查讀不懂 → `_segments_gone` 回 `False`；呼叫端丟的是「{ulid} 的 raw 段下載失敗：<下載自己的錯>」，不是 `ValueError`。
- **C-15（推送路徑）** `_push_chunked` 的 `on_drive`（傳之前）讀不懂 → 該 id 丟 `StoreError`、**一個 rclone 複製都不做**（不得讀成「資料夾不在，全部重傳」）；`_push_session_md_only`／`_push_chunked` 傳之後的驗證讀不懂 → 丟 `StoreError`（訊息是 C-2 的），不是 md5 不符的訊息、不是成功；`push` 把該 id 算失敗、其他 id 繼續。

## 6. 測試策略與清單

**一律走真的 `Drive`＋假 rclone 包裝腳本**（`tests/fakes/fake_rclone.py` 外面再包一層，對 `lsjson gdrive:sessions/<ulid>` 回壞輸出，照 `test_c7_real_drive_not_json` 的做法），或 `monkeypatch.setattr(store.Drive, "_run", …)` 回壞字串。**不要**再用「替身的 `list_one` 直接丟 `ValueError`」當讀不懂的接縫——那個接縫在 C-2 之後不是真實的失敗路徑（`list_one` 不會丟那些例外），留著等於測一條不存在的路。

**壞輸出的案例表**（C-2 參數化，同一張表給 C-4、C-5 用）：`not json`、`""`（空，**這一格是 C-1：回 `{}`**）、`{}`（物件）、`"abc"`、`null`、`[1]`、`[{"Path": "x"}]`（沒有 `Name`）、`[{"Name": 5}]`、`[{"Name": ""}]`、`[{"Name": "session.md", "Hashes": []}]`、`[{"Name": "x.bin", "Hashes": []}]`、`[{"Name": "x.bin", "Hashes": 0}]`、`[{"Name": "x.bin", "Hashes": false}]`、`[{"Name": "x.bin", "Hashes": {"md5": null}}]`（§8 的新嚴格度；期望 `StoreError`）、`"\n"`（只有換行；期望 `StoreError`）（H-1：只有孤兒檔、Hashes 壞，**`really_gone` 不得回 `True`**）、`"[" * 100000`（`RecursionError`）、`[{"Name": "session.md", "Hashes": {"md5": 5}}]`、`directory not found`（非 JSON，內容含「不在」的字樣）、`{"error": "directory not found"}`（合法 JSON、不是 list）。拒絕情境的重點是 `directory not found` 兩格、`[{"Name": 5}]` 與三個 `x.bin`＋壞 `Hashes` 的格子（C-4 期望 `failed`、C-5 期望 `False`）：**不得**變成 `gone`／`orphans`。

| 測試（建議名，檔案） | 驗 | 層級 |
|---|---|---|
| `test_list_one_good_shapes[<形狀>]`（`tests/unit/test_list_one_607.py`，新檔，**第一行 `import _guard`**，照 AGENTS.md「測試隔離」） | C-1 的 `Hashes` 形狀：缺 `Hashes`、`Hashes: null`、`Hashes: {}`、`Hashes: {"md5": "…"}`（期望依 C-1；`Hashes` 為 `""`、`[]` 是 C-2 的讀不懂，不在這列） | 單元，假 rclone |
| `test_list_one_empty_output_is_empty_dict[<輸出>]`（同） | C-1 的空輸出：stdout `""` 與 `[]` → `{}` | 單元，假 rclone |
| `test_list_one_unreadable_raises_store_error[<案例>]`（同） | C-2：每個案例 `StoreError`、`returncode is None`、訊息以固定開頭、不含 `directory not found`、不含輸出內容 | 單元 |
| `test_list_one_unreadable_keeps_config_errors_apart`（同） | C-2 的邊界：設定檔壞掉的 `ValueError`（`folder_id()` 內）不被改成「rclone 回應讀不懂」。**順序**：`Drive(paths)` 建構時就會讀設定檔，所以先建 `Drive`（`folders` 未設定），**之後**才把 `config.json` 寫壞，再呼叫 `list_one`（`folder_id()` 在鎖內才重讀，`store.py:611–616`）；順序反了，測試會在建構時就紅、測不到 `list_one` | 單元（`Drive._run` 不包在 try 裡） |
| `test_directed_look_unreadable_is_failed[<案例>]`（同） | C-4：`_folder_state == "failed"`；案例含 `directory not found` 那兩格與 `[{"Name": 5}]` | 單元 |
| `test_directed_look_bad_timeout_still_raises`（同；已有同義測試，**指回** `tests/unit/test_really_gone_public_624.py::test_t2_a_bad_look_timeout_is_a_StoreError` 與 `tests/unit/test_lost_in_cloud_608.py` 的 `_bad_timeout`，不重寫） | C-4 的設定錯誤照舊 | 單元 |
| `test_really_gone_unreadable_is_false`（`tests/unit/test_really_gone_public_624.py`，**取代** `test_t1_an_unreadable_response_is_raised_not_read_as_false`） | C-5：根 ID 已設定；斷言回 `False`，且 `say` 的字串含「直接查也失敗」與「回應讀不懂」 | 單元 |
| `test_really_gone_bootstrap_unreadable_still_raises`（同） | C-5 的 bootstrap 條：假 rclone 對根目錄 `lsjson gdrive: --dirs-only` 回 `not json`（rc=0）→ `really_gone` 丟 `ValueError`（釘住「照舊」；日後要修時翻轉） | 單元，假 rclone，**不替換 `_run`** |
| `test_sync_unreadable_look_does_not_stall_the_round`（`tests/unit/test_sync_missing_looks.py`） | C-6：三個候選、第一個回壞輸出：第一個沒標記、游標前進、後兩個照問；第二輪不再從它開始；`last-sync` 有寫 | 單元＋假 rclone |
| `test_upload_unreadable_look_on_first_check_keeps_the_rest_going`、`…_on_second_check…`（`tests/unit/test_upload_batch.py`） | C-7：兩個 entry，其中一個 update 的單查回壞輸出，另一個新 id：新 id 上傳成功、update 留在 outbox、不丟、`_rescue_deleted` 沒被呼叫 | 單元＋假 rclone |
| `test_recreated_by_us_unreadable_is_false`（`tests/unit/test_folder_id_edges.py`） | C-8：直接呼叫私有函式（該檔本來就這樣測）；`blocked` 沒被填；`say` 含「直接查也失敗」與「回應讀不懂」 | 單元 |
| `test_delete_session_unreadable_look_keeps_everything`、`test_trash_queue_continues_past_unreadable`（`tests/unit/test_segment_write.py` 或 `tests/unit/test_directed_confirm.py`，擇一，與既有 purge 測試同處） | C-9：兩個佇列檔，第一個壞輸出：第一個還在佇列、第二個被刪、無例外。**接縫**：假 rclone 對 `gdrive:sessions -R`（`store.py:3525` 的整份列表）回**正常**列表（不含該 ulid）、只對 `lsjson gdrive:sessions/<ulid>` 回壞輸出、且 `purge` 失敗（rc≠0）；三者缺一，測試會停在列表那步而測不到單查 | 單元，假 rclone |
| `test_lost_in_cloud_608.py` 的「回應讀不懂」格 | C-10：**接縫改成 `_run` 回壞字串**（原本是 `list_one` 丟 `JSONDecodeError`；`except` 保留所以不改也會綠，但那是測一條不存在的路），期望不變（`False, 1, 0`） | 單元 |
| `test_lost_in_cloud_bootstrap_unreadable_is_false`（同檔） | C-10／M-1：`folders` 未設定、假 rclone（**不替換 `_run`**）對根目錄 `lsjson` 回 `not json`（rc=0）→ `_lost_in_cloud` 回 `False`、不丟；釘住保留的 `except` | 單元，假 rclone |
| `test_pull_not_exist_delete_unreadable_look_keeps_local`（`tests/unit/test_cache.py`） | C-11：輸出含新句子、副本在、沒有「拉不到」 | 單元 |
| `test_push_not_exist_upload_unreadable_look_refuses`、`test_fresh_drive_unreadable_look_refuses`（`tests/unit/test_cache.py`） | C-12：被拒、Drive 沒被寫、第二個 id 照傳 | 單元 |
| `test_c7_unreadable_response`（`tests/unit/test_continue_directed_look.py`）：**四個參數化案例換接縫**（替身丟原始例外的那條路 C-2 之後不真實；`except` 保留所以不改也會綠），改成吃上面的案例表、走真的 `Drive`，並**另留一格非 UTF-8**（`_run` 丟 `UnicodeDecodeError`）釘住保留的 `except`：`None`、一個「回應讀不懂」警告 | C-13：`None`、一個警告、一次單查 | 單元 |
| `test_c7_real_drive_not_json`（同檔） | C-13：**斷言改**：警告含「沒有定論（查詢失敗或逾時）」，不再含「回應讀不懂」 | 單元（不變，只改一個斷言） |
| `test_segments_gone_unreadable_keeps_the_download_error`（`tests/unit/test_segment_write.py`） | C-14 | 單元 |
| `test_push_unreadable_pre_check_sends_nothing`、`test_push_unreadable_post_check_is_not_success`（`tests/unit/test_segment_write.py`） | C-15：傳之前讀不懂時沒有任何 `copy`（看假 rclone 的呼叫記錄）；傳之後讀不懂時該 id 失敗、其他 id 繼續 | 單元＋假 rclone |
| `test_seen_current_non_utf8_still_falls_back`（`tests/unit/test_list_one_607.py`） | C-13 零回歸：真的 `Drive`、替身 `_run` 丟 `UnicodeDecodeError`（不依賴 locale）→ `seen_current` 回 `None`、恰好一個警告、不丟 | 單元 |

### 會受影響的既有測試（釘序列／次數／例外型別；**以 CI 為準**，這是我讀碼能預測到的）

1. `tests/unit/test_really_gone_public_624.py::test_t1_an_unreadable_response_is_raised_not_read_as_false`：**翻轉**（本單的有意行為變更）。#624 設計的 T-1 答案表要標「#607 改」。
2. `tests/unit/test_continue_directed_look.py::test_c7_unreadable_response`（4 個參數）：`seen_current` 的 `except` 保留，所以**不會失敗**；但替身丟原始例外是 C-2 之後不真實的接縫，換成真的 `Drive`（上表）。
3. `tests/unit/test_continue_directed_look.py::test_c7_real_drive_not_json`：警告字樣的斷言要改（上表）。
4. `tests/unit/test_lost_in_cloud_608.py` 的 `_unreadable_look`（行 92～95，`list_one` 被換成丟 `JSONDecodeError`）：`cli` 的 `except` 保留，所以不會失敗；但它測的是一條 C-2 之後不存在的路，要換成讓 `_run` 回壞字串（上表）。
5. 預期**不受影響**（好路徑沒多一次 rclone 呼叫，`list_one` 的好輸出與舊版同）：`test_directed_confirm.py`、`test_sync_missing_looks.py`（`Look` 替身的好路徑）、`test_folder_id_edges.py`（`monkeypatch _directed_look`）、`test_upload_batch.py`、`test_recall_miss_610.py`、`test_cache.py`、`tests/integration/*`。**風險點**：任何用假 `_run` 或假 rclone 對 `lsjson gdrive:sessions/<ulid>` 回「不是標準形狀」輸出的測試（元素沒有 `Name`、`Hashes` 不是 dict）現在會被拒；`tests/fakes/fake_rclone.py` 的 `lsjson` 輸出一律有 `Name`（行 363）、`Hashes` 是 dict（行 377），預期沒問題。實作者跑完整套件後把失敗的列在 PR 描述。

## 7. 架構清單（給非作者審查者）

審查者逐項核對：（a）第 2 節 15 列（`list_one` 呼叫端 5 個）每一列都有結論、行號對得上；（b）`list_one` 的 try 只包讀輸出、不包 `_run`（C-2 的設定錯誤邊界測試）；（c）C-2 的訊息不含輸出、不含 `directory not found`，且 `[{"Name": 5}]` 不會變成 `gone`；（d）單查的**讀輸出**不再丟那四種例外，但**所有現有的 `except` 都保留**（`seen_current` 接非 UTF-8、`_lost_in_cloud` 接 bootstrap；零回歸，J-11）；bootstrap 的例外來源與其影響的完整敘述在 C-5，C-10 與第 2 節第 9 列只有簡短指回；（e）第 6 節的接縫改動不是把測試弄弱；（f）依賴方向不變、沒有新的跨模組私有名；（g）`really_gone` docstring 與 `overview.md`、D-44、D-47 的字樣一致。

## 8. 風險與未決

- **J-1（撤回，J-10）：另開 d 單（PM 開）。** 原案是 `_run` 把 `UnicodeDecodeError` 轉 `StoreError`（會擴到所有 rclone 呼叫、含 bootstrap，與 C-5 打架）。#607 的主題是「rc=0 但輸出不是檔案清單 JSON」，編碼是另一件事；`UnicodeDecodeError` 今天怎樣就怎樣：`_run` 照舊穿出、`seen_current` 的 `except` 照舊接住（所以 `continue` 仍是「警告＋完整同步」，J-11 保留該 `except` 以零回歸），沒有丟掉已定的安全性。與整份列表那張單（J-3、J-4）一起，PM 收尾時開。
- **J-2（PM 已裁：接受）：`seen_current` 的警告字樣。** 今天讀不懂說「回應讀不懂」，這個設計之後說「查詢失敗或逾時」（與逾時、5xx 同一句）。診斷精度掉了一點（原因在 `look.error`，沒有印出來）。選項：維持（建議，最簡單）；或把 `failed` 那一格改成「查詢失敗（<原因>）」（會動 #602 的其他字樣測試，不建議在這張單做）。
- **J-3（PM 已裁：不併入）：整份列表（`list_sessions` 等）讀不懂要不要另開單。** 我的建議：**另開 d 單，不併入**。理由：列表讀不懂不產生「不在」的誤判，只產生中斷（`_listing_with_md5` 只接 `StoreError`），而且那裡的契約（`None`＝沒有 `sessions/`、回傳 `StoreError` 當值）不同，要另外設計；併進來會讓這個 PR 的審查面翻倍。
- **J-4（PM 已裁，M-1）：C-9 與 C-10 只覆蓋單查。** `delete_session` 在單查之前先呼叫 `drive.list_sessions()`（`store.py:3525`），`_lost_in_cloud` 在單查說「不在」之後也呼叫它（`cli.py:351`）；整份列表 rc=0 但讀不懂時丟 `ValueError`／`KeyError`／`TypeError`，仍會穿出 `delete_session`（`process_trash_queue` 只接 `StoreError`，佇列同樣被擋）與 `_lost_in_cloud`。**本單不處理**（列表解析牽涉所有 `list_sessions` 呼叫端，含同步），另開 d 單（J-3），由 PM 收尾時開。D-48 與 PR 說明要寫同一句。
- **J-6（PM 已裁，round-2 M-1，選 b）：保留 `cli._lost_in_cloud` 的 `except`，不把 `folder_id()` bootstrap 拉進邊界。** 理由：拉進邊界要動 `folder_id` 與設定寫入，超出 #607。事實與契約只在 C-5（C-10 指回）；§6 有兩個不替換 `_run` 的 bootstrap 測試。
- **J-7（PM 已裁，L-6）：兩套「可讀」定義並存。** `list_one`（單查，嚴格：規則見 C-2）與 `list_sessions`／`list_sessions_with_ids`（整份列表，沿用 `_md5` 的寬鬆規則；嚴格那邊的形狀定義只見 C-2）。**完整列表保留寬鬆規則**，不隨本單改；D-48 同記。
- **J-8（PM 已裁，第三輪退回）：範圍不改。** 第三輪無高、方向沒被質疑，只剩測試表缺格與文件重述；確認審查限縮為逐條驗證已修＋diff。D-45／D-47 狀態更新留在本 PR（同一個 `decisions.md`，PR 說明寫明）。
- **J-9（PM 已裁，第四輪）：** 殘留重述降為低、順手刪；新低-1…5 全修；（原 C-3 測試不依賴 locale 的修法隨 C-3 撤回而作廢，J-10）；J-8、J-9 補進本節；確認審查只驗已修，不再開新條目除非高。
- **J-11（PM 已裁，第六輪，中-1 選 (a)）：所有現有的 `except` 都保留，零回歸。** `seen_current` 與 `cli._lost_in_cloud` 都不刪；#607 只做「`list_one` 把 rc=0 但不是檔案清單 JSON 的輸出變成 `StoreError`」。理由：J-10 縮小範圍後，刪 `seen_current` 的 `except` 會讓非 UTF-8 的 `continue` 從「警告＋完整同步」變成失敗；刪死碼留給編碼那張 d 單。中-2：非 UTF-8 不在本單，`_run` 的 `UnicodeDecodeError` 照舊穿出（§5 開頭、C-2、D-48、overview 都有這句）。
- **J-10（PM 已裁，第五輪，改範圍＝縮小）：** 撤回 J-1（見上）；C-3 已撤；C-5／C-10／D-48／overview 的 bootstrap 句子只剩 JSON 讀不懂一種；低-1…3 全修，低-4（C-3 測試）因 C-3 撤回而作廢。
- **新增的嚴格度、未驗**：`list_one` 比 `_md5` 嚴（C-2）：C-2 列的 `Hashes` 形狀今天列表照收，現在單查判成讀不懂。若真 rclone 會輸出這些形狀，該資料夾的單查會一直是 `failed`，缺失確認與 `--not-exist-delete` 一直留著；方向安全（不誤判為不在），但**真 rclone 是否輸出這些形狀沒驗到**（`lsjson --hash` 對沒有 md5 的後端通常省略該鍵；推論）。案例表已釘住 `md5: null`。
- 沒驗到：真 rclone 在什麼情況下 rc=0 卻印非 JSON（沒有重現，只有 #602 的實作報告提到這個情況；假 rclone 的包裝腳本是構造的）；`background.run` 在例外穿出時的實際行為是讀碼推論（沒有跑）。
- **殘留（不處理）**：rc=0、輸出是合法的檔案清單但內容是錯的（例如 Drive 壞日子回了不完整的清單）——這是 #152 的範圍，由「單查之後還有完整列表確認」處理，本單不管。

## 9. 實作範圍與 PR 切分

**一個 PR**（預期；改動小、各處互相依賴：`list_one` 改丟 `StoreError` 後，`really_gone` 才不再丟、T-1 才翻）。

- `src/agora/store.py`：`Drive.list_one`（C-1、C-2）；`seen_current` 只改 docstring（`except` 保留，C-13）；`really_gone` docstring（C-5，含 bootstrap 例外）。`_run` 不動。**不改邏輯**：`_directed_look`、`_recreated_by_us`、`delete_session`、`upload_batch`、`_confirm_missing`、`_segments_gone`、`_push_*`（行為隨 `list_one` 變；`_directed_look` 只改 docstring 一句，說「讀不懂也是 failed」，其餘不動）。
- `src/agora/cli.py`：`_lost_in_cloud` 的 `except` **保留**（J-6）；docstring 的「A look whose answer we cannot read is unknown too (C-17)」改成指向 `really_gone`，並說明 `except` 接的是根 ID 未設定時 bootstrap 的壞回應。
- `src/agora/cache.py`：**不動**。
- 測試：第 6 節。
- PR 說明要寫：D-45、D-47 的狀態更新（`decisions.md`）是順手改，與 #607 無關（PM 同意，J-8；範圍見 §8 J-8）。
- 主 spec（由實作者寫，**只改一處**）：`openspec/specs/local-first-writes/spec.md` 已有規則「定向查詢逾時／其他錯誤／權限／空結果／退出碼非 0 MUST 當成不確定」（「定向查詢」那一段，與 Scenario「列表少了資料夾但定向查詢說它還在」），在那串列舉裡加「rclone 回 0 但輸出讀不懂」，並在那個 Scenario 的括號加同一詞；**不另加 `session-sync` 的條文**（同一規則不兩處寫）。`session-continue` 已寫「單查沒有定論時 MUST 退回既有流程」，不用改。
- 總圖：`docs/architecture/overview.md` 的「缺失確認」一節加一句（本設計 PR 已附）；`:242`（診斷：「含回應讀不懂」→ 不含，J-2）與 `:243`（範圍外：「仍往上拋（另開 #607）」→ 指向 D-48）也已在本設計 PR 改掉（L-7，J-7）。D-48 見 `decisions.md`。

**規則來源**：契約只在第 5 節（C-1～C-15，其中 C-3 已撤；讀不懂的條件與訊息規則的完整文字只在 C-2、bootstrap 例外的完整文字只在 C-5）。第 2、3、8 節與 C-10 只指回 C-編號並帶一句簡述，不重寫條件；第 6 節的案例表只列測試格子；decisions、overview 只摘要並指回。

## 10. 版本

| 版本 | 內容 |
|---|---|
| v1 | 初稿：15 個呼叫端的結論、邊界放在 `Drive.list_one`、C-1～C-15、一個 PR |
| v2 | 照審查（Haiku）與 PM 裁定 J-1～J-5：H-1 `Hashes` 規則寫死（不沿用 `_md5` 的 `or {}`）、案例表加 `x.bin`＋壞 `Hashes`；M-1 明寫 C-9／C-10 只覆蓋單查（J-4）；L-1 改寫 §7(d)；L-2 `RecursionError`；L-3 C-13 字串；L-4 overview 兩行；L-5 `import _guard`；L-6 spec 只改 `local-first-writes` |
| v3 | 照第二輪審查（Haiku）與 PM 裁定 J-6、J-7：M-1 保留 `cli._lost_in_cloud` 的 `except`（C-5／C-10／§2 第 9 列／§7(d)／§9 同步，§6 補兩個 bootstrap 測試）；L-1 D-48 與 sketch 都指回 C-2；L-2 J-1 已裁定（C-3 去「可選」）；L-3 呼叫端 4→5；L-4 C-9／C-10 加「整份列表不在此條」、C-9 測試接縫、C-5／C-8 的 `say` 斷言；L-5 C-3 寫明編碼假設；L-6 兩套可讀定義與 `md5: null` 寫進 §8；L-7 overview 242／243 同 PR 改 |
| v4 | 照第三輪審查（Haiku）與 PM 裁定 J-8（範圍不改）：中-1 案例表加 `md5: null`、C-1 列形狀；中-2 規則收到 C-2／C-5 一處（§3、§7、§8、C-10 改指回）；低-1 空白輸出；低-2 C-3 加 rc≠0 格；低-3 bootstrap 測試順序；低-4 §2 分「改碼」與「行為改變」；低-5 PR 說明；低-6 §8 擴寫；低-7 timeout 測試指回 |
| v5 | 照第四輪審查（Haiku）與 PM 裁定 J-9：新中-1 刪 §8、§2、§3 的規則重述、§9 規則來源改成實情；新低-1 §9 「不動」與 docstring 一致；新低-2 J-8、J-9 補進 §8；新低-3 C-1 測試拆「空輸出」與「`Hashes` 形狀」；新低-4 C-3 測試改不靠 locale；新低-5 D-48 狀態與裁定名（J-1…J-9）對齊 |
| v6 | 照第五輪審查（Haiku）與 PM 裁定 J-10（縮小範圍）：撤回 J-1，C-3 已撤（編號保留）並刪其測試與 §3、§9 的 `_run` 句；C-5 只剩 JSON 一種；低-1 §2 第 13、15 列改指 C-2；低-2 §4 補 `really_gone`／`_directed_look` docstring；低-3 §7(d)、§9 規則來源的宣稱改成與實際一致 |
| v7 | 照第六輪審查（Haiku）與 PM 裁定 J-11：中-1 所有 `except` 保留、零回歸（§2 第 2 列、§3、§4、§7(d)、§8 J-1、§9、C-13、§6 測試）；中-2 非 UTF-8 不在本單（§5 開頭、C-2、D-48、overview）；低-1 §8 J-6 指回 C-5 |
