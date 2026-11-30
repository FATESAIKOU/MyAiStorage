# #619 改回原名被佔用後，C-4 看不到那筆未補存記錄：設計

狀態：**設計提案 v1**（架構師；#619 必經架構師）。需要非作者審查。基底：main `4b37a58`（#608 三個 PR、#611 PR-3 都已合）。接續 #608 設計 9.13／9.14（決定 8 第一條）。

## 1. 問題與重現（本文自足）

**背景（#608 已合的行為）**
- `continue <來源 A>` 開啟時，`cmd_continue` 先看 `pending/<A>.json`：記錄在、沒人持鎖 → 拒絕（C-4，`_refuse_unsaved`，`cli.py:2433` 起），因為那是 A 被打斷、還沒補存的接續；不拒絕會在少了一段的對話上開 agent。
- 補存（`recover_pending`）或持鎖的最後寫回在把工作存進**另一個** session B（救援）時，會把記錄檔先改名成 `pending/<B>.json`（為了讓 `continuing(B)` 為真，P4），存檔沒成功再用 `_restore_pending_name` 改回原名（C-21）。
- 改回時原名若被別的記錄佔住，改名不取代既有檔（C-20），記錄就**留在 `pending/<B>.json`**，印一行「記錄留在 …，不要刪」。
- 「原名」是 `run.origin`（這一輪開始時 `run.pending` 的名字；見 #608 設計 9.13 決定 8）。

**缺口（#619）**
1. A 的記錄在補存失敗時要改回 `pending/<A>.json`，但那個名字被別的記錄佔用 → 記錄留在 `pending/<B>.json`（內容是 A 的，`agora_id` 是 A）。
2. 佔用者之後消失（被補存或被刪）。
3. 補存仍然失敗（例如目標那邊暫時確認不了）。
4. 使用者 `continue A`：`recover_pending(only=A)` 依**檔名**略過 `<B>.json`（名字不是 A）；`_refuse_unsaved` 只看 `pending/<A>.json`，不存在 → **不拒絕、agent 被開起來**，接續從少一段的內容開始。審查者用測試替身重現：`env.launched == 1`、記錄仍在 `<B>.json`。
5. 「每輪再試改回」其實沒做：下一輪 `run.origin` 就是 `<B>.json`，改回成了空操作。

資料本身不丟（記錄還在，補存成功時會補進目標）；缺的是 C-4 的保護。觸發需要「改回時原名被佔用」加「佔用者之後消失而補存仍失敗」兩個失敗，可達性是推論，沒在真機重現。

**硬條件（PM）**：不丟資料優先；不新增命令列參數；PR 單獨可合；**不讓 C-4 去讀別人 session 的記錄內容**（#608 的 C-1）。

## 2. 選項取捨

C-4 的判斷是 `pending/<A>.json` 這個**名字**；#608 的所有「不讀別人的記錄」都建立在「檔名就是持有者」上。缺口的本質是：記錄跑到別人的名字底下之後，名字不再說明它是誰的。

| # | 選項 | 改動點（`cli.py`） | 資料不丟 | 對既有測試 | 對 `recover_pending(only,report)` |
|---|---|---|---|---|---|
| a | **用 `agora_id` 推原名，每次補存都再試改回**（#619 的第一個建議） | `recover_pending` 讀到記錄後：若檔名不是它的擁有者名字，先 `_move_pending` 搬回 `<ULID(agora_id)>.json`；`_restore_pending_name` 改回 `agora_id` 的名字而不是 `run.origin` | 安全（`link` 不取代；被佔用就留著） | **會動**：既有測試把記錄存成 `pending-<b>.json`（非 ULID 名），推原名會把它們搬走；要限定「檔名是 ULID 形狀才算錯位」 | 不變；但**單獨不夠**：`continue A` → `only=A` 依檔名略過 `<B>.json`，不會走到「讀到記錄再搬回」，C-4 仍看不到（重現情境照樣啟動）。只在會經過那個檔的指令（`only=None`、或開 B）才治好 |
| b | **C-4 認得「記錄已在別的名字下」，不靠檔名**：讀 `pending/*.json` 的內容找 `agora_id == A` | `_refuse_unsaved` 掃全部記錄 | 安全 | 不動 | 不變 | 
| b2 | b 的變體：改名時留一個**轉送標記**（`pending/.moved/<A>`，內容＝目標名與 inode），C-4 只看自己的標記並 `stat` 目標檔的 inode，不讀別人的記錄 | `_move_pending` 寫標記、`_restore_pending_name` 與刪記錄時清標記、C-4 驗標記 | 安全 | 動（所有 rename 路徑） | 不變 |
| c | **改回被佔用時，把記錄「停靠」到一個把擁有者寫在名字裡的檔名**：`pending/<A>.at-<B>.json`；擁有者＝檔名第一個 `.` 之前（`_owner_of`）。C-4 與 `only`／`report` 都用「擁有者」比對（**只看檔名，不讀內容**） | 新 `_owner_of(path)`；`_restore_pending_name` 在原名被佔用時停靠；`_refuse_unsaved` 改成 `<A>.json` 或 `<A>.*.json`；`recover_pending` 的 `only`／`report` 比 `_owner_of(path)`（原本比 `path.stem`） | 安全（停靠用 `link`＋`unlink`，不取代、失敗留原處） | **不動**：`pending-<b>.json` 這種名字沒有 `.`，`_owner_of` 就是整個 stem，行為與現況相同 | `only=A` 會處理 `<A>.at-<B>.json`（先試補存、補成就刪、補不成就回報原因給 C-8b）——是改善，不是風險 |
| d | 不修，明寫為已知殘留 | 無 | 安全 | 不動 | 不變 |

**為什麼不是 b、b2**
- b 要讀別人的（名字是 B 的）記錄內容才能知道它是 A 的——正是「不讀別人 session 的記錄」要避免的，而且每次 `continue` 都得掃整個 `pending/`（O(記錄數) 的 JSON 解析）。
- b2 不讀內容，但**新增一份持久狀態**（標記）：要在每條改名路徑、刪除路徑、崩潰後清理；標記與記錄不同步（標記殘留、記錄已被補存刪掉）時要靠 inode 比對自我修復。要維護的不變量比 c 多，而 c 只用檔名。
- d 的代價：C-4 對這筆記錄失效，已有審查者重現；而修法（c）很小。

**為什麼 a 要併進來（但單獨不夠）**：c 解決「改回時被佔用」這一條路；a 的「讀到錯位的記錄就搬回」處理另一條路——記錄已經在別人的名字底下（崩潰在改名之後、存檔之前，#608 9.13 決定 6 的殘留 (b)；或舊版留下的）。這兩條合起來，記錄停在別人名字下的時間只剩「崩潰到下一個經過它的指令」。

## 3. 建議與理由：選項 c＋a 的「讀到錯位就搬回」

**決定**
1. **新增 `_owner_of(path) -> str`**：檔名去掉 `.json`，取第一個 `.` 之前。真實記錄的名字是 `<ULID>.json`（沒有 `.`），所以擁有者就是 ULID；停靠名 `<A>.at-<B>.json` 的擁有者是 A；測試用的 `pending-<b>.json` 擁有者是 `pending-<b>`，與現況相同。
2. **停靠（c）**：`_restore_pending_name` 在原名（`run.origin`）被佔用、或搬不回時，**不再留在 `<B>.json`**：改成 `link`＋`unlink` 到 `pending/<owner>.at-<B>.json`，`<owner>` 是 `_ulid_of(record["agora_id"])`（從**自己手上的記錄**取，不是別人的）。成功 → 印 `[agora] 記錄停靠在 <路徑>，不要刪`；停靠名也被佔用（或 `link` 失敗）→ 才留在目標名下並印既有的「記錄留在 …，不要刪」。這一步只發生在補存／最後寫回已經結束、沒人要再寫這筆記錄的時候（P4 的保護此時已不需要）。
3. **C-4 看擁有者**：`_refuse_unsaved` 找 `pending/<A>.json` **或** `pending/<A>.*.json`（只列目錄名字，不開檔）；拒絕訊息的「記錄在 <路徑>」用找到的那一個。
4. **`only`／`report` 看擁有者**：`recover_pending` 的 `path.stem != only`、`path.stem == report`（`cli.py:2200`、`2232`、`2239`）改成 `_owner_of(path)`。所以 `continue A` 會先試補存停靠的記錄；補成功就刪掉（C-4 不再擋），補不成就把原因交給 C-8b。
5. **讀到錯位就搬回（a）**：`recover_pending` 讀完一筆要處理的記錄後，若檔名 stem 是 **ULID 形狀（26 個英數字）而且不等於** `_ulid_of(record["agora_id"])`，先試 `_move_pending` 搬回 `<ULID>.json`，被佔用就停靠；然後照常處理（`run.pending`、`run.origin` 設成新名）。非 ULID 形狀的名字（既有測試的 `pending-<b>.json`、停靠名）不動。這把「每輪再試改回」做成真的。
6. **`_restore_pending_name` 的目標名**：維持 `run.origin`（不為了推原名去動既有測試）；因為第 5 條在處理前先把錯位的記錄搬正，`run.origin` 在真實情況下就是 `<ULID>.json`。
7. **不改**：`store.continuing`／`continuing_details`（只認 `<ulid>.json`，停靠的記錄沒人持鎖，本來就是「不在跑」）；`_write_pending` 的 C-5（C-4 先擋）；`recover_pending` 的 C-8a 計數（`_unheld` 數檔案，停靠的檔也算一筆，行為合理）；命令列參數（沒有新增）。

**理由**：只用檔名（不讀別人的記錄、沒有新的持久狀態）；改動集中在三個函式；既有測試不動；停靠與搬回都用 `link`（不取代、失敗留在原處），不丟資料；`continue A` 因擁有者比對而能直接處理它。

**代價與殘留**
- 記錄在崩潰（行程被殺）後、**第一個經過它的指令之前**，仍停在 `<B>.json`：此時 `continue A` 看不到它（#608 9.13 決定 6 的殘留 (b)，這張單縮短它但不消除）。經過它的指令＝任何不開啟的指令（`only=None`）或開 B 的 `continue`。
- 停靠名讓 `pending/` 目錄多一種檔名；只有 `recover_pending` 的 `glob("*.json")`、`_repair_pending` 的 inode 掃描（都用 `*.json`，會涵蓋停靠名）和 C-4 認得它；`delete` 的「有一筆中斷的接續」提示只看 `<ulid>.json`，停靠的不會被提到（小，可後續）。
- `A.json` 與 `A.at-B.json` 同時存在（佔用者其實也是 A 的記錄）：`only=A` 兩筆都會試補存，都往同一個 session 寫，新的蓋舊的（P3，既有規則）。

## 4. 契約與測試編號草案

**契約**
- **C-1** `_owner_of(path)`：`<ULID>.json` → `<ULID>`；`<A>.at-<B>.json` → `<A>`；`pending-<b>.json` → `pending-<b>`（無 `.` 的 stem 原樣）。
- **C-2（停靠）**：補存沒補成而原名被佔用 → 記錄被移到 `pending/<A>.at-<B>.json`、bytes 同前、`<B>.json`（若原本不存在）不再有；佔用者 bytes 同前；stderr 有 `記錄停靠在 <路徑>，不要刪`。停靠名也被佔用或 `link` 失敗 → 記錄留在目標名下、bytes 同前、stderr 有「記錄留在 …，不要刪」（現況），不丟例外。
- **C-3（C-4 看擁有者）**：`pending/<A>.json` 不存在、`pending/<A>.at-<B>.json` 存在且沒人持鎖時，`continue A`（含 `--fork`、`--no-sync`）→ `EXIT_ERROR`、沒開 agent、記錄 bytes 同前；訊息的路徑是停靠檔。
- **C-4（`only`／`report` 看擁有者）**：`recover_pending(only=A, report=A)` 處理 `pending/<A>.at-<B>.json`：補成 → 檔被刪、回 `None`；補不成 → 檔仍在（改回／停靠規則照 C-2）、回傳原因。別的擁有者的檔照 C-1（#608）略過並計數。
- **C-5（讀到錯位就搬回）**：`recover_pending` 處理一筆 ULID 形狀檔名 ≠ 其記錄 `agora_id` 的記錄 → 搬回 `<ULID(agora_id)>.json`（被佔用則停靠）後再處理；非 ULID 形狀的檔名不動。
- **C-6（不變）**：沒有新命令列參數；既有測試（含 `pending-<b>.json`）原樣綠；C-20／C-21／C-22／C-23／C-24（#608）的行為不變。

**測試**（`tests/unit/`，檔頭 `import _guard`）
- **T-1（保留的紅測試：#619 的重現）**：A 的記錄要救援到 B；存檔期間 `pending/<A>.json` 出現別人的記錄且存檔失敗 → 改回被佔用；移除佔用者；`continue A`（補存仍失敗）→ 預期 `EXIT_ERROR`、`env.launched == []`。**現況**：`env.launched == 1`（紅）；修後綠。
- **T-2 C-2**：上面第一段之後斷言：記錄在 `<A>.at-<B>.json`、bytes 同前、`<B>.json` 不在、佔用者 bytes 同前、stderr 有停靠那一行；另一格：停靠名也先被佔用 → 留在 `<B>.json`、不丟例外。
- **T-3 C-3**：`<A>.at-<B>.json` 存在、`A.json` 不存在：`continue A`、`continue A --fork`、`continue A --no-sync` 三種都 `EXIT_ERROR`、沒開 agent、bytes 同前、訊息路徑是停靠檔。
- **T-4 C-4**：`recover_pending(only=A, report=A)`：補成功路徑（檔被刪、回 `None`）與補失敗路徑（檔仍在、回原因）；別的擁有者的檔被略過並計數。
- **T-5 C-5**：`pending/<B>.json` 內容是 A 的（ULID 形狀的錯位）、`A.json` 不存在：`recover_pending()` → 記錄先回到 `<A>.json` 再被處理；`A.json` 被佔用 → 停靠。
- **T-6 C-1／C-6 守門**：`pending-<b>.json` 這種非 ULID 名字不被搬、行為同現況（既有測試原樣綠）；`_owner_of` 的三種輸入。
- **改壞驗證**：拿掉停靠 → T-1、T-2 紅；C-4 只看 `<A>.json` → T-1、T-3 紅；`only` 改回比 `path.stem` → T-4 紅；拿掉「ULID 形狀」限制 → T-6 紅（既有測試會被搬）；拿掉錯位搬回 → T-5 紅。
- **PR**：單一 PR（`cli.py` 三個函式加 helper＋測試）；主 spec 補一個 Requirement／Scenario（改回被佔用時記錄停靠、C-4 仍擋）；單獨可合，不依賴 #624、#626。

## 5. 未驗
- 重現是審查者的測試替身，沒有在真機或多 session 並行情境驗；可達性（雙重失敗）是推論。
- 停靠名的 `link`／`unlink` 在沒有硬連結的檔案系統上會失敗（退回「留在目標名下」，殘留如上）；沒驗。
- `A.json` 與 `A.at-B.json` 同時存在時兩筆都補存的結果（P3 newest-wins）只由規則推得，沒測。
- `delete` 的「中斷的接續」提示不提停靠的檔：沒查是否有別處也只看 `<ulid>.json`（`store.py:3093`、`3116` 的 `continuing`／`continuing_details` 我讀過，只認 `<ulid>.json`）。
- ULID 形狀的判斷（26 個英數字）是否與所有真實記錄名一致：真實名來自 `_write_pending` 的 `_ulid_of(agora_id)`，我讀過，沒有實測各種 id。

## 6. 決策記錄（待核准）
D-46（提案）：改回原名被佔用時，記錄**停靠**到把擁有者寫在名字裡的檔名（`<A>.at-<B>.json`），C-4 與 `recover_pending` 的 `only`／`report` 改看**擁有者**（只看檔名）；`recover_pending` 讀到 ULID 形狀的錯位記錄時先搬回。不採 C-4 讀記錄內容（違反 #608 C-1）、不採轉送標記（新持久狀態）、不採只用 `agora_id` 推原名（`only=A` 依檔名略過，單獨不夠）。
