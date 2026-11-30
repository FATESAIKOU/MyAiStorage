# #619 記錄檔名要說明擁有者：改回原名被佔用後 C-4 看不到記錄

狀態：**設計提案 v3**（架構師；#619 必經架構師）。需要非作者審查。基底：main `4b37a58`。接續 #608 設計 9.13／9.14。

| 版本 | 內容 |
|---|---|
| v1 | 改回被佔用時停靠到 `<A>.at-<B>.json`＋擁有者比對＋讀到錯位就搬回 |
| v2 | 每次移動就改名成 `<擁有者>.at-<目標>.json`；但 **誤把「碰撞消失」當成不用再保護目標端**，推翻了 #608 9.13 決定 3 而沒有標出來 |
| v3 | 照 PM 裁定 L-2：**命名只管「擁有者看得出來」，不改變 #608 C-23 的目標端排他**——目標 B 端有任何別的記錄檔（`B.json` 或別人的 `*.at-B.json`，不論持鎖與否）→ A 這次先留著不寫進 B；`continue B` 要處理或擋住 `*.at-B.json`；升級過渡期寫成關單條件；補上兩個釘名字的既有測試、T-21 前提、`continuing()` 的檔案消失競態；補存順序的推論刪掉；表格補 `cli.py:2236`、`delete`、`quarantine`、`_repair_pending` |

## 1. 問題與重現（本文自足）

**背景（#608 已合的行為）**
- `continue <來源 A>` 開啟時，`cmd_continue` 看 `pending/<A>.json`：記錄在、沒人持鎖 → 拒絕（C-4，`_refuse_unsaved`），因為那是 A 被打斷、還沒補存的接續；不拒絕會在少了一段的對話上開 agent。
- 補存或持鎖的最後寫回要把工作存進**另一個** session B（救援）時，把記錄檔先**改名成 `pending/<B>.json`**（P4：讓 `store.continuing(B)` 為真，刪除、`pull --not-exist-delete`、sync 的「接續中不刪」看對的 session），存檔沒成功再用 `_restore_pending_name` 改回原名（C-21）。
- 改名不取代既有檔（C-20）；**目的檔 `<B>.json` 已存在（B 自己有未補存記錄，或 B 正被持鎖寫入）→ `PendingNameTaken` → 這一輪保留不寫（C-23）**，因為 `store.stage` 以整份版本換掉 B 的舊資料夾，兩筆記錄寫同一個 B，後寫的整份蓋掉先寫的（#608 9.13 決定 3）。
- 改回時原名被佔用 → 記錄留在 `<B>.json`。

**缺口**（審查者用測試替身重現：`env.launched == 1`）
1. 改回原名時 `pending/<A>.json` 被別的記錄佔住 → 記錄留在 `pending/<B>.json`（內容是 A 的）。
2. 佔用者消失；補存仍失敗。
3. `continue A`：`recover_pending(only=A)` 依檔名略過 `<B>.json`；`_refuse_unsaved` 只看 `pending/<A>.json` → 不存在 → **不拒絕、agent 被開起來**。
4. 同一類缺口還有兩個：**崩潰殘留**（記錄移到 `<B>.json` 後行程被殺；`continue A` 同樣看不到）與 **並行窗口**（補存存檔那段 `A.json` 名字是空的，另一個 `continue A` 的 `continuing(A)` 為假）。

根因：C-4 與 #608 的 C-1「不讀別人的記錄」都以**檔名＝持有者**為前提，而改名之後名字不再說明記錄是誰的。

**硬條件（PM）**：不丟資料優先；不新增命令列參數；PR 單獨可合；不讓 C-4 讀別人 session 的記錄內容；**保留 #608 C-23 的目標端排他**。

## 2. 選項取捨

| # | 選項 | 涵蓋 #619 | 崩潰殘留 | 並行窗口 | 新持久狀態 |
|---|---|---|---|---|---|
| a | 用 `agora_id` 推原名、每輪再試改回 | 否（`only=A` 依檔名略過錯位的檔） | 否 | 否 | 無 |
| b | C-4 讀所有記錄內容找 `agora_id == A` | 是 | 是 | 是 | 無；**違反 C-1**，且每次 `continue` 解析整個 `pending/` |
| b2 | 轉送標記檔（含 inode） | 是 | 是 | 是 | **有** |
| c（v1） | 改回被佔用時停靠 | 是 | 否 | 否 | 無 |
| **e（採用）** | **每次移動就改名成 `<A>.at-<B>.json`；`continuing(B)` 同時看 `*.at-B.json`；目標端排他由「目標 B 端有任何別的記錄檔」判斷保留** | 是 | 是 | 是 | 無（名字就是狀態） |

**採 e 的理由與要誠實說的**
- 「名字說明擁有者」在**建立時**就成立：同一個修法涵蓋 #619、崩潰殘留、並行窗口；C-4 仍只看檔名。
- **「碰撞消失」只對檔名成立**：`A.at-B.json` 與 `B.json` 是不同名字，改名不會互相取代；但**目標排他不能因此拿掉**——兩筆記錄寫進同一個 B 會互相蓋掉。所以 #608 的 C-23（目標端有別的記錄 → 這次先留著）**保留、不是不可達碼**；v3 只是把「目標端有沒有別人的記錄」的判斷從「`B.json` 這個名字存在」擴成「`B.json` 或別人的 `*.at-B.json` 存在」。
- 代價：P4 的 `continuing` 契約要改（`continuing(B)` 多看 `*.at-B.json`、每次呼叫多一次目錄列舉）；一批 #608 測試與主 spec 條文要改寫（第 4 節）。

## 3. 決定與影響範圍

**命名規則（C-1）**：記錄檔名＝`<擁有者>.json`（目標＝擁有者）或 `<擁有者>.at-<目標>.json`（工作已移到目標）。擁有者＝`_ulid_of(record["agora_id"])`（取自**手上這筆**記錄），目標＝`_ulid_of(target_id)`。`_owner_of(path)`＝檔名第一個 `.` 之前；`_target_of(path)`＝`.at-` 之後去掉 `.json`（沒有 `.at-` 則為 `None`）。真實 ULID 沒有 `.`；既有測試的 `pending-<b>.json` 沒有 `.`，擁有者就是整個 stem。

**改動點**
1. **移動與目標端排他（`cli.py`）**：`_move_pending(path, lock, record, new_id)` 先做 **目標端檢查 `_target_holders(paths, target, exclude=path)`**：`<target>.json` 存在、或任何別人的 `*.at-<target>.json` 存在（排除自己現在的路徑；不論持鎖與否）→ 丟 `PendingNameTaken`（維持 #608 C-23：`_write_one` 接住後 `pending_kept`、不暫存、不存檔、記錄留在現在的名字；原因文字沿用 #608：「目標那邊另有一筆還沒補存的記錄（<目標 id>）；請先讓它補存完（對它執行 continue，或執行任何不是 continue 的指令），再重跑 continue」）。**檢查在改名之前、而且在「目的名＝現在名」的空操作之前**——所以已經停在 `A.at-B.json` 的殘留記錄被補存時，也會檢查 B 端有沒有別的記錄。通過後才改名成 `<擁有者>.at-<目標>.json`（目標＝擁有者時是 `<擁有者>.json`），搬法抽成低階 `_rename_pending(path, dest)`（`link`＋`unlink`，不取代；`dest` 已存在也丟 `PendingNameTaken`）。
2. **改回是整理**：`_restore_pending_name` 改呼叫 `_rename_pending(run.pending, run.origin)`（不經 id 命名）；失敗（原名被佔用、`link` 失敗）**無害**：記錄留在 `<A>.at-<B>.json`，C-4 看得到；只印一行說明。
3. **`store.py`**：`continuing(paths, X)`＝`X.json` 有人持鎖，**或**任何 `*.at-X.json` 有人持鎖（列目錄＋非阻塞試鎖，不讀內容；**列舉與 open 之間檔案被改名或刪掉（`FileNotFoundError`）一律當作沒持鎖**，不是「接續中」——L-a）；`continuing_details` 同樣找法，讀持鎖的那一筆。新增 `own_pending(paths, A)`＝`A.json` 與 `A.at-*.json`（只列名字，依名字排序）、`pending_for(paths, B)`＝`own_pending(B)` ∪ 別人的 `*.at-B.json`（「這個 session 有哪些未補存的工作和它有關」）。
4. **`cmd_continue`**：`busy`＝`pending_for(X)`（X＝來源）裡有任何一筆持鎖，或 `continuing(X)` 為真。非 fork 且 busy → `EXIT_LOCKED`（訊息描述持鎖者）；**fork 且 busy → 放行**（#608 C-4 規則不變）；不 busy 且 `pending_for(X)` 非空 → C-4 拒絕（`EXIT_ERROR`，含 fork、`--no-sync`；訊息的「記錄在」取排序後第一筆）。**這包含高-2：`continue B` 遇到別人（A）的未持鎖 `A.at-B.json` 也會擋**，因為它是「要寫進 B 的未補存工作」。
5. **`recover_pending`**：`only`／`report`／`notice_only` 的比對改成「擁有者＝它**或**目標＝它」：`only=B` 會處理 `B.json`、`B.at-*.json`（B 自己的）**以及 `*.at-B.json`（別人要寫進 B 的）**——與 main 上 `only=B` 會處理遺留在 `B.json` 的 A 記錄一致；`only=A` 處理 `A.json`、`A.at-*.json`。處理順序＝名字排序（不變）；**同 inode 去重**：記下已處理的 `(st_dev, st_ino)`，遇到同 inode 的另一個名字（`link` 與 `unlink` 之間崩潰的結果）不再補存，第一個處理成功（檔被刪）後把重複名字也 `unlink`，失敗則兩個都留。`notice_only` 印擁有者。補存成功後 `run.pending.unlink`（`cli.py:2236`）刪的是**當下的路徑**（`run.pending`），不管它現在叫什麼名字。
6. **`delete`**：「有一筆中斷的接續沒補存成功」的提示改看 `own_pending(A)`。既有行為不變（L-f）：A 自己的持鎖記錄移到 B 之後，`continuing_details(A)` 為假，`delete A` 不會擋（main 同，不是回歸）。
7. **不改**：`_write_pending`（C-5 照舊只 `link` 自己的 `A.json`；C-4 在它前面）、命令列參數、`_follow` 的呼叫點與順序、`_unheld`、`continue_shell.py`／`round_child.py`、`pending-index`、`.bad`。

**所有解析 `pending/` 檔名的地方**（grep `src/agora/` 的 `pending` 目錄 glob／stem／檔名）

| # | 位置 | 現況 | v3 的影響 |
|---|---|---|---|
| 1 | `cli.py::_write_pending`（1049–1088） | 建 `<ULID>.json`（`link`） | 不變 |
| 2 | `cli.py::_move_pending`（約 1100） | 目的名 `<new_id>.json`；目的檔存在 → `PendingNameTaken` | **改**：先做目標端檢查；目的名依 C-1；搬法抽成 `_rename_pending` |
| 3 | `cli.py::_restore_pending_name`（1161–1169） | 以 `own.stem` 當 id 呼叫 `_move_pending` | **改**：`_rename_pending(run.pending, run.origin)`；失敗無害（L4：不再有 `own.stem` 問題） |
| 4 | `cli.py::_follow`（1423） | 呼叫 `_move_pending` | 不變；`PendingNameTaken` 的意義＝目標端有別的記錄（C-23 原樣） |
| 5 | `cli.py::_repair_pending`（1814–1826） | `glob("*.json")` 找同 inode | 不變。重複名字（同 inode 兩個名字）時挑 `glob` 回傳的第一個：兩個名字是同一筆記錄，哪個都對；同 inode 去重處理重複補存 |
| 6 | `cli.py::_unheld`（2158） | 只開檔試鎖 | 不變 |
| 7 | `cli.py::recover_pending`（2192–2240） | `glob("*.json")`；`only`／`report` 比 `path.stem`；`notice_only` 印 `path.stem`；`*.json.tmp` 清理；壞檔隔離；成功後 `run.pending.unlink`（2236） | **改**：比對改「擁有者或目標」；去重；`notice_only` 印擁有者。2236 刪的是當下路徑，不變。`*.json.tmp`、`.bad` 不受影響 |
| 8 | `cli.py::_refuse_unsaved`（2433–2450） | 只看 `pending/<A>.json` | **改**：`pending_for(X)` |
| 9 | `cli.py::cmd_continue` 的 `busy`（2513） | `store.continuing(A)` | **改**：加 `pending_for(X)` 持鎖；LOCKED／fork 放行 |
| 10 | `cli.py::cmd_continue` 結尾 `run.pending.unlink`（2722） | 以現在的路徑刪 | 不變 |
| 11 | `cli.py::delete`（2855–2865） | `continuing_details(A)`＋`pending/<A>.json` 是否存在 | **改**後者 |
| 12 | `cli.py::_locked`（94） | `continuing_details(A)` | **改**：持鎖的是 `A.at-B.json`／別人的 `*.at-A.json` 時也要能描述 |
| 13 | `cli.py::cmd_search` 的 `locked`（512、561） | `continuing(列的 ulid)`、`continuing_details` | 語意不變（目標語意），經 14 自動跟上；逐列多一次目錄列舉 |
| 14 | `store.py::continuing`／`continuing_details`（3085–3122） | 只看 `<ulid>.json` | **改**：加 `*.at-<ulid>.json`、`FileNotFoundError`→沒持鎖 |
| 15 | `store.py::sync` 缺失確認候選（3418） | `not continuing(paths, u)` | 語意不變（P4），經 14 跟上 |
| 16 | `cache.py`（230）、`migrate.py`（414）、`tui.py`（2423） | `continuing`／`continuing_details` | 同 14，語意不變 |
| 17 | `continue_shell.py`（251）、`round_child.py`（75） | 行程間傳 `run.pending` 路徑字串 | 不解析名字，不變 |
| 18 | `store.py`（1279、2749、`quarantine` 2752–2760） | `pending-index`；`pending/.bad` 計數；`quarantine` 會覆寫 `.bad/` 裡同名舊檔 | 不變；新檔名只是多幾種名字，不增加 `.bad/` 內的碰撞機率 |
| 19 | `background.py`（134） | 註解 | 不變 |

**成本（未量）**：`continuing()` 每次多一次對 `pending/` 的目錄列舉；`cmd_search` 逐列與 `sync` 逐候選會呼叫它。

**升級過渡（中-1）**：升級前舊程式移到 `<B>.json` 的記錄（內容是 A 的）新程式不會搬它，只會在經過它的指令補存；更麻煩的是**仍在跑的舊版 continue 行程**可能持鎖著 `<B>.json`，新版 `busy`／C-4 看不到它。切換規則：PMO 升級時已規定避開有 agent 在 open／continue（PMO 已確認）；再寫成**關單條件**：升級前 `pending/` 裡沒有舊形狀（`<B>.json` 內容是別人的）的持鎖記錄；升級後第一輪指令不帶 `only` 的補存會把殘留的舊形狀檔補完或留下。殘留拆成兩條（§5）。

## 4. 契約、測試與對 #608 的取代

**契約**
- **C-1** 命名規則、`_owner_of`、`_target_of`。
- **C-2（目標端排他，保留 #608 C-23）**：A 的記錄要移到 B（或已在 `A.at-B.json` 要寫進 B）時，若 B 端有任何別的記錄檔（`B.json` 或別人的 `*.at-B.json`，不論持鎖與否）→ `PendingNameTaken`：這一輪保留不寫、不暫存、不存檔，兩邊的記錄 bytes 與名字都不變，stderr 印 C-23 的原因與「這筆先留在 pending」那一行；`recover_pending(report=A)` 回傳那一句原因。B 端沒有別的記錄 → 才改名成 `A.at-B.json` 並寫進 B。
- **C-3（P4，`continuing` 跟隨）**：記錄移到 B 後，存檔期間 `continuing(B)` 為真；`continuing(A)` 為假（A 已不在跑，同現況）。`continuing` 在列舉與 `open` 之間檔案消失（`FileNotFoundError`）→ 回 `False`。
- **C-4（改回是整理）**：沒補成 → 試著改回 `run.origin`；成功同 #608 C-21；失敗不丟例外、記錄留在 `A.at-B.json`、bytes 同前、印一行說明；C-5 仍擋得住。
- **C-5（C-4 看 `pending_for`）**：`pending_for(X)` 非空且沒有任何一筆持鎖 → `continue X`（含 `--fork`、`--no-sync`）→ `EXIT_ERROR`、沒開 agent、記錄 bytes 同前，訊息的路徑取排序後第一筆。涵蓋 #619 重現、崩潰殘留、**`continue B` 遇到別人的 `A.at-B.json`（高-2）**。
- **C-6（持鎖）**：`pending_for(X)` 有任何一筆持鎖、或 `continuing(X)` 為真 → 非 fork：`EXIT_LOCKED`，訊息描述持鎖者；`--fork`：放行。涵蓋並行窗口。
- **C-7（`recover_pending`）**：`only=X` 處理「擁有者或目標＝X」的檔（補成→刪；補不成→留著並回報原因）；`only=X` 以外的檔略過並只計數（C-8a）；同 inode 的兩個名字只補存一次，成功後另一名字也被刪、失敗兩個都留；`notice_only` 印擁有者。同擁有者多筆不同 inode 的記錄在 C-5／C-6 之下不可達（新的 run 被擋），所以**不規定它們的補存順序**（維持名字排序），也不做 mtime 排序。
- **C-8（不變）**：沒有新命令列參數；#608 的 C-18、C-19、C-22、C-23（原樣）、C-24 不變；`_repair_pending`、`_unheld` 行為不變。

**要改寫的 #608 測試與主 spec（不是「原樣綠」）**
- `tests/unit/test_pending_rename_608.py`：
  - **T-14、T-17、T-18**（B 自己的記錄 → 碰撞保留）：**斷言不變**（A 的工作不寫進 B、B 的記錄 bytes 不動、A 的記錄留在原名）；只需確認在新命名下仍通過。
  - **T-15**：存檔當下 `continuing(B)` 為真照舊；改回成功照舊；「改回被佔用」那一格改成「留在 `A.at-B.json`、`continue A` 仍被擋」。
  - **T-16**（`_move_pending` 單元）：目的名改依 C-1；`PendingNameTaken` 的情形改成「目標端有別的記錄」與「`dest` 已存在」。
  - **T-19、T-20**：名字換成新規則，意義不變。
  - **T-21**（`new_path == path` 的空操作）：前提改成「記錄已在 `A.at-B.json`、目標 B」——目標端檢查仍要執行，通過後才空操作。
  - T-22…T-25 與 `tests/unit/test_continue_round_child.py`（`_repair_pending` 以 inode 找回）：**不改**（只比 inode）；該檔 docstring 仍寫舊命名，可順手改。
- **`tests/unit/test_cli_sync.py`（中-2）**：
  - `test_the_pending_file_follows_the_rescue_and_the_lock_goes_with_it`（約 2059–2075）：原斷言 `pending/<RESCUED>.json` 存在（約 2064）→ 改成 `pending/<擁有者>.at-<RESCUED>.json` 存在。
  - `test_a_rescue_the_uploader_remembered_carries_the_rest_of_the_run`（約 1151–1193）：原斷言 `done["pending"][-1] == f"{b}.json"`（約 1192）→ 改成 `f"{擁有者}.at-{b}.json"`。
- **主 spec** `openspec/specs/session-continue/spec.md` 的 Requirement「記錄改名不覆蓋別人的記錄，補存沒補成就改回原名（#608）」：**MODIFIED**：記錄檔名說明擁有者；目標端有別的記錄 → 先留著（保留）；改回是整理、失敗無害；`continue <X>` 看 `pending_for(X)`。
- **#608 設計文件**：9.13 決定 3 與 C-23 標「**保留（#619 把判斷擴大成『目標端有 `B.json` 或別人的 `*.at-B.json`』）**」；決定 1、5、6 與 C-20、C-21 標「命名與停靠由 #619 取代」。

**新測試**
- **T-1（保留的紅測試：#619 重現）**：A 的記錄救援到 B；存檔期間 `pending/<A>.json` 出現別人的記錄、存檔失敗；移除佔用者；`continue A`（補存仍失敗）→ `EXIT_ERROR`、`env.launched == []`。**main 上 `launched == 1`（紅）**。
- **T-2 崩潰殘留**：記錄在 `A.at-B.json`、無鎖、`A.json` 不存在：`continue A`／`--fork`／`--no-sync` 都被擋、bytes 同前。
- **T-3 並行窗口**：另一行程持鎖 `A.at-B.json`：`continue A` → `EXIT_LOCKED`；`--fork` 放行。
- **T-4 目標端排他（高-1，反向斷言）**：B 的 `B.json` 存在且**被持鎖**（B 的 run 活著）；補存 A 的記錄：A 的內容**不寫進 B**（`_save` 的替身看不到呼叫）、`B.json` 與 A 的記錄 bytes／名字都不變、stderr 有碰撞原因；再一格：B 的 `B.json` 不持鎖、只存在 → 同樣保留。
- **T-5 目標端排他（別人的 `*.at-B.json`）**：`A1.at-B.json` 存在，補存 A2 的記錄（也要救援到 B）→ 保留不寫（C-2）。
- **T-6 `continue B` 遇到 `A.at-B.json`（高-2）**：未持鎖 → `recover_pending(only=B)` 處理它：補成 → 檔被刪、`continue B` 照常；補不成 → `continue B` 被擋（C-5）；持鎖 → `EXIT_LOCKED`。另一格：B 的 run 持鎖（`B.json`）時，不帶 `only` 的指令對未持鎖的 `A.at-B.json` **不寫進 B**（C-2，T-4 的同一道檢查）。
- **T-7 `recover_pending` 的擁有者語意**：`only=A` 處理 `A.at-B.json`；`only=B` 也處理它（目標是 B）；`only=C` 略過並計數；`notice_only` 印擁有者而不是 `A.at-B`。
- **T-8 同 inode 去重**：同一個 inode 的兩個名字 → `_final_write` 只呼叫一次；成功後兩個名字都不在；失敗兩個都在。
- **T-9 `continuing` 跟隨與競態**：`A.at-B.json` 持鎖時 `continuing(B)`／`continuing_details(B)` 為真且描述正確；不持鎖為假；列舉後檔案被改名／刪除 → 回 `False`；`search` 的 `locked`、`sync` 的缺失候選行為與 #608 相同。
- **T-10 `delete`**：`pending_for(A)` 的未補存記錄會被提示。
- **改壞驗證**：目標端檢查拿掉 → T-4、T-5 紅；目的名改回 `<B>.json` → T-1、T-2 紅；`continuing` 不看 `*.at-B.json` → T-3（P4 那一格）、T-9 紅；`_refuse_unsaved` 只看 `A.json` → T-1、T-2、T-6 紅；`only` 不算「目標＝X」→ T-6、T-7 紅；拿掉去重 → T-8 紅；`FileNotFoundError` 當持鎖 → T-9 紅。
- **PR**：單一 PR（`cli.py`、`store.py`＋測試改寫＋主 spec MODIFIED＋#608 設計註記）；單獨可合，不依賴 #624、#626。

## 5. 殘留與未驗
- **升級過渡（拆兩條）**：(1)**檔案一次性**：舊程式遺留的 `<B>.json`（內容是 A 的）不再新增，下一個不帶 `only` 的補存會處理；(2)**行程並行**：升級時仍在跑的舊版 continue 行程若持鎖著舊形狀的 `<B>.json`，新版 `busy`／C-4 看不到它；靠「升級前 `pending/` 沒有舊形狀的持鎖記錄」這個關單條件與 PMO 的升級規定避開，**沒有程式碼保護**（推論，未驗）。
- `continuing()` 的目錄列舉成本沒量。
- 重現是審查者的測試替身；沒有硬連結的檔案系統上 `_rename_pending` 失敗的行為（記錄留在原名，P4 退化）沒驗。
- 同擁有者兩筆不同 inode 的記錄在 C-5／C-6 下不可達（只剩競態），不規定順序；若有，最終收斂是 #602／P3 的寫回規則，我沒追完整。
- `_locked` 描述 `A.at-B.json`／`*.at-A.json` 持有者的訊息格式沒實作過。
- 所有 `pending/` 檔名解析的地方是我 grep `src/agora/` 的結果；`tests/` 我只讀了審查者點名的幾個與 `test_pending_rename_608.py`、`test_cli_sync.py` 的相關段落。

## 6. 決策記錄（待核准）
D-46（提案 v3）：每次移動就把擁有者寫進檔名（`<擁有者>.at-<目標>.json`）；`store.continuing(B)` 跟著看 `*.at-B.json`（找不到檔當沒持鎖）；C-4／`continue` 的 busy 看 `pending_for`（`own_pending`＋別人的 `*.at-X.json`，只看檔名）；`recover_pending` 的 `only`／`report`／`notice_only` 比「擁有者或目標」；**保留 #608 C-23 的目標端排他，並把判斷擴大成「目標端有 `B.json` 或別人的 `*.at-B.json`」**；改回原名降為整理，失敗無害。取代 #608 的移動命名與停靠（C-20 命名、C-21、決定 1／5／6）；**不取代** C-23／決定 3。不採：C-4 讀內容、轉送標記、只用 `agora_id` 推原名、改回失敗才停靠、「碰撞消失所以不用保護目標」（v2 的錯誤）。
