# 不帶 `--session` 的 `import` 更新前比對版本（#1014）

- 工單：#1014（MAS-6-5）；前置 #1011 已合併（`cc70bcc8`）
- 基準：`cc70bcc8`。讀碼結論，**尚未重現**
- 狀態：**設計，未實作**；作者 anthropic/claude-sonnet-5-6（架構師親寫，需非作者審查）
- #1011 的設計只提供比對函式 `session_writeback.version_accepted`；「本機寫過」的集合沒有可重用的來源（`continue-state` 依 pending 紀錄、做完即刪），本節補上。`continue` 路徑的寫回判斷不改
- PMO 裁定（2026-12-27，經 PM）：沒有紀錄且內容有變就另存；但容器重建後接回不得每次換 id

## 0. 判斷點

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1014-1 | 新增本機紀錄：每個 session ULID、每個 agent session 寫過或載入過的 raw md5 | `continue-state` 活不過一次接續；`own-publish` 記的是 `session.md` 的 md5。分 agent session 記，舊的 agent session 不能借別個載入的版本去覆寫 |
| J-1014-2 | 沒有紀錄＝不是本機寫的，要覆寫時改為另存（PMO 裁定） | 證明不了就不覆蓋 |
| J-1014-3 | 比對只放在「原本就要原地覆寫」那一步 | 現行的拒絕（內容變少、舊格式）與分支行為不變 |
| J-1014-4 | 衝突另存出的子 session 不算讓原 session 分支 | 否則原版本的寫入方下次匯入也會多開一份 |
| J-1014-5 | `continue` 啟動時就記下載入版本 | 重建後接回有基準；本機已有全部資訊，不必改 header 或任何介面 |

## 1. 現況與重現條件

`_import_one` 取 `by_source` 最新的候選，內容沒變少且未分支就原地更新。鎖內只確認 raw 與剛才比對時相同，不管它是誰寫的。

重現：A 匯入得 S（V1）→ B 把 V2 寫進 S → A 同步 → A 的 agent session 有新內容（則數不少於 V2）→ A 一般 `import` → V2 被蓋掉。

## 2. 設計

### 2.1 紀錄

`<state>/raw-written/<ulid>.json`：`<agent>:<agent session id>` → raw md5 清單。

兩種時機記：

- **寫入**：只有 raw 來自本機 agent 匯出的寫入——一般 `import`（新建、更新、分支、衝突另存）、`import --session`、`continue` 的寫回（含另存）、fork 接續的首次存檔。stage 之前記。不能放在 `stage`：`edit` 之類改 header 的寫入也帶著原 raw，會把他機版本記成自己的。
- **載入**：`continue` 啟動、寫下 pending 紀錄時，把 `parent.raw_md5` 記在（該 session, 這次的 agent session id）。`parent.raw_md5` 是空的（merge）就不記。

原子寫入；在該 session 的寫入鎖內記。紀錄是輔助資料：讀不到或讀壞＝沒有紀錄；寫不進去只警告，**不擋 `continue` 或寫入**。兩者最壞的結果都是之後多存一份，不會覆蓋。

### 2.2 選目標與比對

令 `ok(u)`＝`version_accepted(u 的本機最新 header, 紀錄(u)[本次匯出的 agent session] ∪ {本次匯出的 raw md5})`。

1. 目標＝`by_source` 候選中（新到舊）第一個 `ok` 的；都不是就用最新那個。
2. 之後照現行流程（舊格式拒絕、noop、內容變少拒絕、分支另存）。
3. 走到原地更新時，目標不 `ok` → 不寫它，改走衝突另存。

匯出 cursor 仍取自原本探測的那個候選；目標換成別個時不得把 `cursor_ulid` 改標成目標（現行 `stage` 對不上就整份重切）。

### 2.3 衝突另存

與現行「已分支」的另存同一條路（`relation: import`、`parents` 指向目標），差別：

- `parents` 的 `raw_md5` 填 `null`（不拿他方的版本當依據）。
- header 加 `agora.conflict_from: agora:<目標>`。
- 目標的使用者欄位（標題、tag 等）照 #1011 衝突另存的做法帶到新 session，再蓋上本次的 `--header`／`--add-tag`。
- stderr 兩行：`agora-forked agora:<目標> agora:<新ULID>`、`[agora] 無法確認這個 session 的現在版本是本機寫的，另存成 agora:<新ULID>；原來那個不動`。
- stdout 與 exit 碼照現行新建 session（stdout 是新 id；exit 0，或已存本機但未上傳的 3）。

`_branched(S)` 除現行的 fork 外，也略過 `conflict_from` 等於 S 的子 session。

### 2.4 使用者與呼叫端看到什麼、之後回到哪一筆

- 另存當下：stdout 是新 id、stderr 上述兩行、退出碼 0 或 3（同現行新建）。原 session 不動。
- 之後同一個 agent session 再匯入：候選有新舊兩筆，新的那筆 `ok` → 回新 id，不再多存。新 session 與它的紀錄在 stage 時就在本機，不等上傳確認。
- 只有這些情況會再多一份：他方又寫過目前這筆（且沒有別的候選 `ok`）；本機紀錄遺失而 agent session 還在（例如只刪了 state 目錄）。

### 2.5 `continue` 載入之後的不帶 `--session` 匯入

| 情形 | 匯入走到哪 |
|---|---|
| 沿用 agent session id 的載入（claude、agy） | 原 session S；S 仍是載入版或本機寫的就原地更新。他機在載入後寫過 → 另存（本機還沒同步到時見 L-1014-3） |
| 這次接續已寫回過 | S（S 的來源已是這個 agent session） |
| 載入換了新的 agent session id（opencode、claude 撞名）且還沒寫回 | S 不是候選，照現行新建（本單不改） |

### 2.6 MLP sidecar（讀 `981b03b0` 的程式與文件，未在真機驗）

sidecar 的定期寫回與 close 寫回用不帶 `--session` 的 `import`，並把回傳的 id 記成該 agent 目前的 session（MLP w2 架構師讀 `ecb94403f` 確認，未實跑）。另據同一次讀碼：它丟掉 stderr，另存在 sidecar 端沒有提示；lease 與載入錨點仍指舊 id（推論：舊 session 被佔到 close）。兩者是 sidecar 自己的狀態，不需要改 agora 介面，不在本單。

- **容器重建**：本機 state 與 agent 的對話檔一起清掉。同一個 role 重開時以 tag 召回 S，claude、opencode 走 `agora continue`，寫回走 #1011：S 仍是載入版或這次接續寫過的就寫回 **S，id 不變**；之後若改走不帶 `--session` 的匯入（claude 換訂閱），載入時的紀錄讓它仍落在 S。codex、agy 本來就開新對話、新 session（現行行為）。
- **容器重啟**：state 保留，紀錄仍在。
- **升版當下仍在跑、S 是升版前匯入的**：下一次內容有變的匯入另存一次，之後固定寫新的那筆；新的那筆帶 sidecar 每次匯入所加的 `role:` tag。拿舊 id 明指重開會接到另存前的內容。

## 3. 模組切割與 SOLID

- `store.py`：紀錄的讀與加（沿用 `write_atomic`）。
- `cli.py`：寫入點與 `continue` 啟動處記錄、`_import_one` 的選目標與另存、`_branched`。
- `session_writeback.py`：不改。

比對仍只有一處；依賴方向不變（cli → store／session_writeback）。指令、旗標、exit 碼、能力欄位不變；header 欄位沿用 #1011 的 `agora.conflict_from`。O、L、I 不適用。

## 4. 精簡與已知限制

重用 `version_accepted`、現行分支另存路徑、告警前綴。捨棄：比對「舊 raw 是新 raw 的前綴」（只對部分 agent 成立，且是第二套規則）。估計 `src` 70 行、測試 180 行，1 個 PR。

| 編號 | 限制 |
|---|---|
| L-1014-1 | 沒有紀錄（升版前匯入且升版後沒經 `continue` 載入、只有 state 目錄遺失）第一次覆寫會多存一份，呼叫端拿到新 id |
| L-1014-2 | 上傳端刪除救援出的 session 沒有紀錄，下次匯入它的來源會再多存一份 |
| L-1014-3 | 本機還沒拿到他方版本時比不出來；同 L-1011-1（上傳 `stale-base`，停在 outbox） |
| L-1014-4 | 舊版本的機器不比版本 |
| L-1014-5 | MLP sidecar 的定期寫回與 close 寫回依賴「再匯入落在同一筆」（§2.6）；上列另存情形會讓它記的 id 換一次。sidecar 端另存無提示、lease／載入錨點留在舊 id（§2.6），由 MLP 另開單 |

## 5. 介面契約

| 編號 | 輸入 → 輸出 |
|---|---|
| C-1014-1 | 一般 `import` 原本會原地更新 S，但 S 現在的 raw 不在本機紀錄、也不等於本次匯出 → S 與其 outbox 條目不變；另存新 session（§2.3），stdout 新 id、stderr 兩行 |
| C-1014-2 | S 的現在版本是本次匯出的同一個 agent session 經一般 `import`、`import --session` 或 `continue` 寫回寫的（含未確認）→ 原地更新，不另存 |
| C-1014-3 | 他方只改 header（raw 不變）→ 原地更新並保留他方的 header 改動 |
| C-1014-4 | 本次匯出與 S 的 raw 相同 → 照現行（noop 或只更新 header） |
| C-1014-5 | 同一 agent session 有多個候選 → 寫最新一個 `ok` 的；兩台交替匯入，各自落在自己寫的那個，不會每次多一個 |
| C-1014-6 | S 只有衝突另存的子 session → 不視為已分支 |
| C-1014-7 | 他方寫的版本經本機改 header（`edit`、標籤）或同步下載後 → 仍不算本機寫過 |
| C-1014-8 | 紀錄讀不到、讀壞或寫不進去 → 指令照做不失敗；讀當作沒有紀錄（至多多存一份，不覆蓋他方版本） |
| C-1014-9 | 內容變少、舊格式、`--as-new`、`locked`、已分支另存、`--session` 的判斷 → 行為同今天 |
| C-1014-10 | 本機沒有紀錄 → `continue` 載入 S（沿用 agent session id）→ 尚未寫回就不帶 `--session` 匯入 → 更新 S，id 不變；載入後他方又寫過 → 另存、S 不變 |
| C-1014-11 | 另存之後同一個 agent session 再匯入（新 session 尚未上傳也一樣）→ 回新 id、不再多存；新 session 帶 S 的標題與 tag |

## 6. 測試策略

單元層，假 Drive、假 agent；「他機」用第二組本機目錄（沿用 #1011 的手法）。

- **先紅**：§1 的重現步驟，未改的程式上 V2 實際被蓋掉而失敗。重現不了就回報，不硬改。
- C-2：匯入→匯入、匯入→接續寫回→匯入、`--session`→匯入，都不另存。
- C-10：清掉紀錄（模擬重建）→ `continue` 載入 → 匯入，id 不變；中間插入他方寫入則另存。另測重建後 `continue` 寫回仍是 S（#1011 的行為，守住即可）。
- C-11：另存後連續匯入兩次，session 總數不再增加，新 session 有原 tag。
- C-5：兩台交替至少兩輪，session 總數停在兩個。
- C-7：A `edit` 他方版本後 `import` 仍另存。
- 既有測試若因「沒有紀錄」改走另存，夾具要經正常匯入建立紀錄；要改斷言的列出來回 PM。
- 改壞驗證：拿掉比對 → 先紅案紅；拿掉 `continue` 寫回的記錄 → C-2 紅；拿掉載入時的記錄 → C-10 紅；在 `stage` 記 → C-7 紅；固定取最新候選 → C-5 紅；`_branched` 不略過 → C-6 紅。
