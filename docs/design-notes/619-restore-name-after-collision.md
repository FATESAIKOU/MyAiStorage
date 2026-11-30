# #619 記錄檔名要說明擁有者：改回原名被佔用後 C-4 看不到記錄

狀態：**設計提案 v2**（架構師；#619 必經架構師）。v2 照設計審查（1 高 4 中 5 低）與 PM 裁定 L-1 重做：採審查者提的結構——**每次移動就把擁有者寫進檔名**，取代 v1 的「改回失敗才停靠」。需要非作者審查。基底：main `4b37a58`。接續 #608 設計 9.13／9.14。

| 版本 | 內容 |
|---|---|
| v1 | 改回被佔用時停靠到 `<A>.at-<B>.json`＋擁有者比對＋讀到錯位就搬回 |
| v2 | 每次移動就改名成 `<擁有者>.at-<目標>.json`：同時解 #619、崩潰殘留、並行窗口，並讓「改名撞到目標自己的記錄」這一類碰撞消失；`store.continuing` 跟著看 `*.at-<目標>.json`；刪掉「讀到錯位就搬回」與 ULID 形狀判斷；列出所有解析 `pending/` 檔名的地方（第 3 節的表）；明列要改寫的 #608 測試與主 spec；補同 inode 去重、持鎖、補存順序 |

## 1. 問題與重現（本文自足）

**背景（#608 已合的行為）**
- `continue <來源 A>` 開啟時，`cmd_continue` 看 `pending/<A>.json`：記錄在、沒人持鎖 → 拒絕（C-4，`_refuse_unsaved`），因為那是 A 被打斷、還沒補存的接續；不拒絕會在少了一段的對話上開 agent。
- 補存或持鎖的最後寫回要把工作存進**另一個** session B（救援）時，把記錄檔先**改名成 `pending/<B>.json`**（P4：讓 `store.continuing(B)` 為真，刪除、`pull --not-exist-delete`、sync 的「接續中不刪」看對的 session），存檔沒成功再用 `_restore_pending_name` 改回原名（C-21）。
- 改名不取代既有檔（C-20）：目的檔已存在 → `PendingNameTaken`，這一輪保留不寫（C-23）；改回時原名被佔用 → 記錄留在 `<B>.json`。

**缺口**（審查者用測試替身重現：`env.launched == 1`）
1. 改回原名時 `pending/<A>.json` 被別的記錄佔住 → 記錄留在 `pending/<B>.json`（內容是 A 的）。
2. 佔用者消失；補存仍失敗。
3. `continue A`：`recover_pending(only=A)` 依檔名略過 `<B>.json`；`_refuse_unsaved` 只看 `pending/<A>.json` → 不存在 → **不拒絕、agent 被開起來**。
4. 同一類缺口還有兩個：**崩潰殘留**（記錄移到 `<B>.json` 後行程被殺，沒有改回；`continue A` 同樣看不到；審查者探針在 main 上重現 `launched == 1`）與 **並行窗口**（補存存檔那段 `A.json` 名字是空的，另一個 `continue A` 的 `continuing(A)` 為假、C-4 也看不到）。

根因：C-4（與 #608 的 C-1「不讀別人的記錄」）都以**檔名＝持有者**為前提，而改名之後名字不再說明記錄是誰的。

**硬條件（PM）**：不丟資料優先；不新增命令列參數；PR 單獨可合；不讓 C-4 讀別人 session 的記錄內容。

## 2. 選項取捨

| # | 選項 | 涵蓋 #619 | 涵蓋崩潰殘留 | 涵蓋並行窗口 | 新持久狀態 | 對 #608 的碰撞機制 |
|---|---|---|---|---|---|---|
| a | 用 `agora_id` 推原名、每輪再試改回 | 否（`continue A` 的 `only=A` 依檔名略過錯位的檔，走不到改回） | 否 | 否 | 無 | 不變 |
| b | C-4 讀所有記錄內容找 `agora_id == A` | 是 | 是 | 是 | 無 | 不變；**違反 C-1**，且每次 `continue` 解析整個 `pending/` |
| b2 | 轉送標記檔（含 inode） | 是 | 是 | 是 | **有**（標記要跟著每條改名／刪除路徑、崩潰後修復） | 不變 |
| c（v1） | 改回被佔用時停靠到 `<A>.at-<B>.json` | 是 | **否**（崩潰在移動之後、改回之前，記錄在 `<B>.json`） | 否 | 無 | 不變 |
| **e（v2，採用）** | **每次移動就改名成 `<A>.at-<B>.json`；`continuing(B)` 同時看 `*.at-B.json`** | 是（改回只是整理，失敗無害） | **是** | **是**（`continue A` 看到持鎖的 `A.at-*.json` → `EXIT_LOCKED`） | 無（名字就是狀態） | **消失**：移動目的名 `A.at-B.json` 不會撞到 B 自己的 `B.json` |

**為什麼採 e**
- 它把「名字說明擁有者」這個不變量**在建立時就成立**，而不是失敗後才補救；所以崩潰殘留、並行窗口、改回被佔用三個缺口是同一個修法，C-4 仍然只看檔名、不讀任何記錄內容。
- 它讓 #608 的 C-20（不取代）／C-23（碰撞先留著）針對的「A 的移動撞到 B 自己的記錄」**不再發生**：`A.at-B.json` 與 `B.json` 是不同名字，B 的記錄不會被取代，也不必「先留著」。資料不丟靠的是命名，不是碰撞處理。
- 代價（要誠實）：P4 的 `continuing` 契約要改（`store.continuing(B)` 多看 `*.at-B.json`，每次呼叫多一次目錄列舉）；#608 的一批測試與主 spec 條文要改寫（見第 4 節）。我認為值得：改動的程式更少（刪掉 v1 的停靠與搬回），不變量更簡單。

## 3. 決定與影響範圍

**命名規則（C-1）**：記錄檔名＝`<擁有者>.json`（記錄還在自己名下，目標＝擁有者）或 `<擁有者>.at-<目標>.json`（工作已移到目標）。擁有者＝`_ulid_of(record["agora_id"])`（取自**手上這筆**記錄），目標＝`_ulid_of(target_id)`。`_owner_of(path)`＝檔名第一個 `.` 之前（真實的 ULID 沒有 `.`；既有測試的 `pending-<b>.json` 沒有 `.`，擁有者就是整個 stem，行為與現況相同）。

**改動點**
1. **`cli.py` 改名**：`_move_pending(path, lock, record, new_id)` 的目的名改成上面的規則（不再是 `<new_id>.json`）；新增低階 `_rename_pending(path, dest)`（`link`＋`unlink`，現有 `_move_pending` 的搬法原樣搬進去）。`_restore_pending_name` 改呼叫 `_rename_pending(run.pending, run.origin)`——**不再經過 id 命名**（所以 L4 的 `own.stem` 問題與「origin 是停靠名」不再出現）；改回失敗**無害**（記錄仍在 `<A>.at-<B>.json`，C-4 看得到），只印一行說明。`PendingNameTaken` 只剩「`<A>.at-<B>.json` 已存在」（同一擁有者先前留下的）：維持 C-23 的保留，原因文字改成「這個 session 已有一筆停在同一目標的未補存記錄（<路徑>）」。
2. **`store.py`**：`continuing(paths, X)`＝`X.json` 有人持鎖，**或** 任何 `*.at-X.json` 有人持鎖（列目錄＋非阻塞試鎖，不讀內容）；`continuing_details` 同樣找法，讀的是持鎖的那一筆（今天讀的也是移動後的同一筆記錄）。新增 `own_pending(paths, A) -> list[Path]`：`A.json` 與 `A.at-*.json`（只列名字，依名字排序，不開檔）。
3. **`cmd_continue`**：`busy`＝`continuing(A)` **或** `own_pending(A)` 裡有任何一筆持鎖。非 fork 且 busy → `EXIT_LOCKED`（訊息用持鎖那一筆的資訊；`_locked` 的 `continuing_details` 要能描述它，見表第 12 列）；**fork 且來源 busy → 放行**（#608 C-4 的規則不變）；不 busy 且 `own_pending(A)` 非空 → C-4 拒絕（`EXIT_ERROR`，含 fork、`--no-sync`；訊息的「記錄在」取排序後第一筆，L5）。
4. **`recover_pending`**：`only`／`report`／`notice_only` 的印字一律用 `_owner_of(path)`（L1）；處理順序＝依 `(擁有者, 記錄檔 mtime 由舊到新)`（中-4：同一擁有者有多筆時，舊的先存、新的後存，讓「後存的蓋前存的」與記錄的新舊一致；實際收斂規則仍是 #602／P3 的寫回規則）；**同 inode 去重**（中-2）：記下已處理的 `(st_dev, st_ino)`，遇到同 inode 的另一個名字（`link` 與 `unlink` 之間崩潰的結果）→ 不再補存第二次，並在第一個處理成功（檔被刪）後把這個重複名字也 `unlink`；處理沒成功則兩個名字都留著。
5. **`delete`**（L3）：「有一筆中斷的接續沒補存成功」的提示改看 `own_pending(A)`。
6. **不改**：`_write_pending`（C-5 照舊只 `link` 自己的 `A.json`；C-4 在它前面）、命令列參數、`_follow` 的呼叫點與順序、`_repair_pending`（只比 inode）、`_unheld`（只開檔試鎖）。
7. **升級前遺留**：舊程式移到 `<B>.json` 的記錄（內容是 A 的）沒有任何程式搬它；它照現況在下一個經過它的指令（不開啟的指令，或 `continue B`）補存。不做搬回邏輯（v1 的 C-5 與 ULID 形狀判斷刪掉）。

**所有解析 `pending/` 檔名的地方（對每一處的影響）**——我 grep `src/agora/` 的 `pending` 目錄 glob／stem／檔名，下表逐項核對：

| # | 位置 | 現況怎麼用檔名 | v2 的影響 |
|---|---|---|---|
| 1 | `cli.py::_write_pending`（1049–1088） | 建 `pending/<ULID>.json`（`link`），`store.continuing` 探針 | 不變（只建 `A.json`） |
| 2 | `cli.py::_move_pending`（約 1100） | 改名成 `<new_id>.json` | **改**：目的名依 C-1；搬法抽成 `_rename_pending` |
| 3 | `cli.py::_restore_pending_name`（1161–1169） | 以 `own.stem` 當 id 呼叫 `_move_pending` | **改**：直接 `_rename_pending(run.pending, run.origin)`；失敗無害 |
| 4 | `cli.py::_follow`（1423） | 呼叫 `_move_pending` | 不變；`PendingNameTaken` 的意義縮小（同擁有者同目標） |
| 5 | `cli.py::_repair_pending`（1814–1826） | `glob("*.json")` 找同 inode | 不變（涵蓋新檔名） |
| 6 | `cli.py::_unheld`（2158） | 只開檔試鎖，不解析名字 | 不變 |
| 7 | `cli.py::recover_pending`（2192–2240） | `glob("*.json")`；`only`、`report` 比 `path.stem`；`notice_only` 印 `path.stem`；`*.json.tmp` 清理；壞檔隔離到 `.bad` | **改**：改比 `_owner_of`；排序與同 inode 去重；`*.json.tmp`、`.bad` 不變（不匹配／不受影響） |
| 8 | `cli.py::_refuse_unsaved`（2433–2450） | 只看 `pending/<A>.json` | **改**：`own_pending(A)` |
| 9 | `cli.py::cmd_continue` 的 `busy`（2513） | `store.continuing(A)` | **改**：加 `own_pending(A)` 持鎖；持鎖 → `EXIT_LOCKED`、fork 放行 |
| 10 | `cli.py::cmd_continue` 結尾的 `run.pending.unlink`（2722） | 以現在的路徑刪 | 不變 |
| 11 | `cli.py::delete`（2855–2865） | `continuing_details(A)` 與 `pending/<A>.json` 是否存在 | **改**：後者改看 `own_pending(A)`；前者見 14 |
| 12 | `cli.py::_locked`（94） | `continuing_details(A)` 描述「誰在接續」 | **改**：持鎖的是 `A.at-B.json` 時也要能描述（`continuing_details` 加找 own 記錄的參數或另一個小函式） |
| 13 | `cli.py::cmd_search` 的 `locked`（512、561） | `continuing(列的 ulid)`、`continuing_details` | 語意不變（目標語意）；經 14 自動跟上；迴圈裡每列多一次目錄列舉 |
| 14 | `store.py::continuing`／`continuing_details`（3085–3122） | 只看 `<ulid>.json` | **改**：加 `*.at-<ulid>.json` |
| 15 | `store.py::sync` 的缺失確認候選（3418） | `not continuing(paths, u)` | 語意不變（P4：正被寫入的 session 不當缺失候選）；經 14 跟上 |
| 16 | `cache.py`（230）、`migrate.py`（414）、`tui.py`（2423） | `continuing`／`continuing_details` | 同 14，語意不變 |
| 17 | `continue_shell.py`（251）、`round_child.py`（75） | 在行程間傳 `run.pending` 路徑字串 | 不解析名字，不變 |
| 18 | `store.py`（1279、2749） | `pending-index` 目錄；`pending/.bad` 的計數 | 不是這個目錄的檔名解析／只數 `.bad`，不變 |
| 19 | `background.py`（134） | 只是註解 | 不變 |

**成本（未量）**：`continuing()` 每次多一次對 `pending/` 的目錄列舉（通常空或很小）；`cmd_search` 逐列與 `sync` 逐候選會呼叫它。若量到影響，可讓迴圈的呼叫端先列一次 `pending/` 再傳入——不在這張單。

## 4. 契約、測試與對 #608 的取代

**契約**
- **C-1** 命名規則與 `_owner_of`（上）。
- **C-2（移動不撞別人）**：A 的記錄移到 B：目的名 `<A>.at-<B>.json`；B 自己的記錄 `<B>.json` 若在，**bytes、名字都不變**，兩筆並存；A 的工作照存進 B（不「先留著」）。目的名已存在（同擁有者先前留下的）→ `PendingNameTaken` → 保留不寫（原 C-23 縮小後的唯一情形）。
- **C-3（P4）**：記錄移到 B 後，存檔期間 `store.continuing(B)` 為真（鎖跟著 inode，名字是 `A.at-B.json`）；`continuing(A)` 為假（A 已不在跑，同現況）。
- **C-4（改回是整理）**：補存／最後寫回沒補成 → 試著改回 `<A>.json`（`run.origin`）；成功 → 同 #608 C-21；失敗（`<A>.json` 被佔用或 `link` 失敗）→ 不丟例外，記錄留在 `<A>.at-<B>.json`、bytes 同前，印一行說明；**C-4 仍然擋得住**。
- **C-5（C-4 看擁有者）**：`own_pending(A)` 非空、沒有任何一筆持鎖 → `continue A`（含 `--fork`、`--no-sync`）→ `EXIT_ERROR`、沒開 agent、記錄 bytes 同前；訊息的路徑取排序後第一筆。涵蓋 #619 重現、崩潰殘留。
- **C-6（持鎖）**：`own_pending(A)` 有任何一筆持鎖（或 `continuing(A)` 為真）→ 非 fork：`EXIT_LOCKED`、訊息描述持鎖者；`--fork`：放行。涵蓋並行窗口。
- **C-7（`recover_pending`）**：`only`／`report`／`notice_only` 用擁有者；`only=A, report=A` 會處理 `A.at-B.json`（補成→刪、回 `None`；補不成→留著、回原因）；`only=B` 不處理 `A.at-B.json`（擁有者是 A），只在 C-8a 計數；多筆同擁有者依 mtime 由舊到新；同 inode 的兩個名字只補存一次，第一個處理成功後另一個名字被刪、失敗則兩個都留。
- **C-8（不變）**：沒有新命令列參數；#608 的 C-18（被擋時記錄不動）、C-19（`report` 的回傳）、C-24（存檔後的 `_follow` 不丟）不變。

**要改寫的 #608 測試與主 spec（不是「原樣綠」）**
- `tests/unit/test_pending_rename_608.py`：
  - **T-14**（B 自己的記錄 → 碰撞）：改成「B 的記錄與 `A.at-B.json` 並存、B 的記錄 bytes 不變、A 的工作存進 B」。
  - **T-15**（含「改回被佔用留在 B 名下」那一格，`:102-126`）：存檔當下 `continuing(B)` 為真照舊；改回成功照舊；「被佔用」那一格改成「留在 `A.at-B.json`、`continue A` 仍被擋」。
  - **T-16**（`_move_pending` 單元）：目的名改依 C-1；`PendingNameTaken` 只在 `A.at-B.json` 已存在。
  - **T-17**（持鎖碰撞）、**T-18**（排序）：碰撞不再發生 → 改成 C-2 的並存斷言；T-18 改成「兩個擁有者的檔名排序不影響結果」。
  - **T-19**（存檔後 `_follow`）、**T-20**（最後寫回）、**T-21**（`new_path == path`）：名字換成新規則，意義不變。
- `openspec/specs/session-continue/spec.md` 的 Requirement「記錄改名不覆蓋別人的記錄，補存沒補成就改回原名（#608）」：**MODIFIED**（不是補一條）：改成「記錄檔名說明擁有者（`<擁有者>.json`／`<擁有者>.at-<目標>.json`）；移動不取代別人的記錄；改回是整理，失敗無害；`continue <來源>` 看擁有者」。
- #608 設計文件 `docs/design-notes/608-recover-pending-open-path.md`：9.13 決定 1、3、5、6 與 C-20、C-21、C-23 加註「（由 #619 取代／縮小，定案後生效）」（本 PR 一併改）。

**新測試**
- **T-1（保留的紅測試：#619 重現）**：A 的記錄救援到 B；存檔期間 `pending/<A>.json` 出現別人的記錄、存檔失敗；移除佔用者；`continue A`（補存仍失敗）→ 預期 `EXIT_ERROR`、`env.launched == []`。**main 上 `env.launched == 1`（紅）**；v2 下記錄一直在 `A.at-B.json`，C-4 擋下。
- **T-2 崩潰殘留**：記錄在 `A.at-B.json`、無鎖、`A.json` 不存在：`continue A`／`--fork`／`--no-sync` 都被擋、bytes 同前（C-5）。
- **T-3 並行窗口**：另一個行程持鎖 `A.at-B.json`：`continue A` → `EXIT_LOCKED`、訊息描述持鎖者；`continue A --fork` → 放行（C-6）。
- **T-4 並存**：B 自己的未補存記錄存在時補存 A 的記錄：B 的檔 bytes 不變、A 的工作存進 B、補成後 `A.at-B.json` 被刪（C-2）。
- **T-5 `recover_pending` 的擁有者語意**：`only=A, report=A` 處理 `A.at-B.json`（成功／失敗兩路）；`only=B` 略過並計數；`notice_only` 印擁有者而不是 `A.at-B`（C-7）。
- **T-6 同 inode 去重**：同一個 inode 的兩個名字（`A.json` 與 `A.at-B.json`）→ `_final_write` 只呼叫一次；成功後兩個名字都不在；失敗兩個都在（C-7）。
- **T-7 補存順序**：同擁有者兩筆不同 inode 的記錄：依 mtime 由舊到新處理，兩筆都沒有被丟（C-7）。
- **T-8 `continuing` 跟隨**：`continuing(B)`、`continuing_details(B)` 在 `A.at-B.json` 持鎖時為真／描述正確；`A.at-B.json` 不持鎖為假；`search` 的 `locked`、`sync` 的缺失確認候選行為與 #608 相同（C-3）。
- **T-9 `delete`**：`own_pending(A)` 的未補存記錄會被「有一筆中斷的接續沒補存成功」提示（L3）。
- **改壞驗證**：目的名改回 `<B>.json` → T-1、T-2、T-4 紅；`continuing` 不看 `*.at-B.json` → T-3（P4 那一格）、T-8 紅；`_refuse_unsaved` 只看 `A.json` → T-1、T-2 紅；`busy` 不算 own 持鎖 → T-3 紅；`only` 改回比 `path.stem` → T-5 紅；拿掉同 inode 去重 → T-6 紅。
- **PR**：單一 PR（`cli.py`、`store.py`＋測試改寫＋主 spec MODIFIED＋#608 設計註記）；單獨可合，不依賴 #624、#626。

## 5. 殘留與未驗
- 升級前遺留的 `<B>.json`（舊程式移的，內容是 A 的）不在 `own_pending(A)` 裡：`continue A` 仍看不到它，直到經過它的指令補存；一次性、不再新增。
- `continuing()` 的目錄列舉成本沒量；`search` 逐列與 `sync` 逐候選的次數可能大。
- 重現是審查者的測試替身；沒有硬連結的檔案系統上 `_rename_pending` 失敗的行為（記錄留在原名，P4 退化）沒驗。
- `A.json` 與 `A.at-B.json` 同時存在且 inode 不同時，兩筆都補存的最終結果由 #602／P3 的寫回規則決定，mtime 順序只保證「後存的是較新的檔」，我沒追完整的收斂規則。
- 持鎖時 `continuing_details` 讀 `A.at-B.json` 的內容（今天讀移動後的 `B.json` 也是同一筆記錄）；`own` 版本的 `_locked` 訊息格式沒實作過。
- 所有 `pending/` 檔名解析的地方是我 grep `src/agora/` 的結果（第 3 節的表）；`tests/` 與 `tui.py` 其餘行我只看了 `continuing_details` 的呼叫。

## 6. 決策記錄（待核准）
D-46（提案 v2）：**每次移動就把擁有者寫進檔名**（`<擁有者>.at-<目標>.json`），`store.continuing(B)` 跟著看 `*.at-B.json`；C-4／補存的 `only`／`report` 以擁有者比對（只看檔名）；改回原名變成整理，失敗無害；取代 #608 的 B.json 命名與碰撞處理（C-20、C-21、C-23 縮小／取代）。不採：C-4 讀內容（違反 #608 C-1）、轉送標記（新持久狀態）、只用 `agora_id` 推原名、改回失敗才停靠（崩潰殘留與並行窗口沒涵蓋）。
