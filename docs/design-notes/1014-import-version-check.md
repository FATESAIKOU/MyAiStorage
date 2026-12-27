# 不帶 `--session` 的 `import` 更新前比對版本（#1014）

- 工單：#1014（MAS-6-5）；前置 #1011 已合併（`cc70bcc8`）
- 基準：`cc70bcc8`。讀碼結論，**尚未重現**
- 狀態：**設計，未實作**；作者 anthropic/claude-sonnet-5-6（架構師親寫，需非作者審查）
- #1011 的設計只提供比對函式 `session_writeback.version_accepted`；「本機寫過」的集合沒有可重用的來源（`continue-state` 依 pending 紀錄、做完即刪），本節補上。`continue` 路徑的行為不改

## 0. 判斷點

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1014-1 | 新增依 session ULID 的「本機寫過的 raw md5」紀錄 | `continue-state` 活不過一次接續；`own-publish` 記的是 `session.md` 的 md5，也不是每次上傳都寫 |
| J-1014-2 | **沒有紀錄＝不是本機寫的**，要覆寫時改為另存（待 PM 決定） | 證明不了就不覆蓋。代價：升級前匯入過、之後有新內容再匯入的 session，各多一份。替代案「沒紀錄照舊覆寫」會讓舊 session 直到下一次被覆寫前都不受保護 |
| J-1014-3 | 比對只放在「原本就要原地覆寫」那一步 | 現行的拒絕（內容變少、舊格式）與分支行為不變 |
| J-1014-4 | 衝突另存出的子 session 不算讓原 session 分支 | 否則原版本的寫入方下次匯入也會多開一份 |

## 1. 現況與重現條件

`_import_one` 取 `by_source` 最新的候選，內容沒變少且未分支就原地更新。鎖內只確認 raw 與剛才比對時相同，不管它是誰寫的。

重現：A 匯入得 S（V1）→ B 把 V2 寫進 S → A 同步 → A 的 agent session 有新內容（則數不少於 V2）→ A 一般 `import` → V2 被蓋掉。

## 2. 設計

### 2.1 紀錄

`<state>/raw-written/<ulid>.json`：本機寫過的 raw md5 清單。

- **只有 raw 來自本機 agent 匯出的寫入**才記：一般 `import`（新建、更新、分支、衝突另存）、`import --session`、`continue` 的寫回（含另存）、fork 接續的首次存檔。不能放在 `stage`：`edit` 之類改 header 的寫入也帶著原 raw，會把他機版本記成自己的。
- stage 之前記；原子寫入；既有 session 在它的寫入鎖內記。
- 檔案不存在＝空集合。其他讀寫錯誤＝該 id 匯入失敗、不寫 session。

### 2.2 選目標與比對

令 `ok(u)`＝`version_accepted(u 的本機最新 header, 紀錄(u) ∪ {本次匯出的 raw md5})`。

1. 目標＝`by_source` 候選中（新到舊）第一個 `ok` 的；都不是就用最新那個。
2. 之後照現行流程（舊格式拒絕、noop、內容變少拒絕、分支另存）。
3. 走到原地更新時，目標不 `ok` → 不寫它，改走衝突另存。

匯出 cursor 仍取自原本探測的那個候選；目標換成別個時不得把 `cursor_ulid` 改標成目標（現行 `stage` 對不上就整份重切）。

### 2.3 衝突另存

與現行「已分支」的另存同一條路（`relation: import`、`parents` 指向目標），差別：

- `parents` 的 `raw_md5` 填 `null`（不拿他方的版本當依據）。
- header 加 `agora.conflict_from: agora:<目標>`。
- stderr 兩行：`agora-forked agora:<目標> agora:<新ULID>`、`[agora] 無法確認這個 session 的現在版本是本機寫的，另存成 agora:<新ULID>；原來那個不動`。
- stdout 與 exit 碼照一般匯入（stdout 是新 id）。

`_branched(S)` 除現行的 fork 外，也略過 `conflict_from` 等於 S 的子 session。

## 3. 模組切割與 SOLID

- `store.py`：紀錄的讀與加（沿用 `write_atomic`）。
- `cli.py`：各寫入點記錄、`_import_one` 的選目標與另存、`_branched`。
- `session_writeback.py`：不改。

比對仍只有一處；依賴方向不變（cli → store／session_writeback）。指令、旗標、exit 碼、能力欄位不變；header 欄位沿用 #1011 的 `agora.conflict_from`。O、L、I 不適用。

## 4. 精簡與已知限制

重用 `version_accepted`、現行分支另存路徑、告警前綴。捨棄：比對「舊 raw 是新 raw 的前綴」（只對部分 agent 成立，且是第二套規則）。估計 `src` 60 行、測試 150 行，1 個 PR。

| 編號 | 限制 |
|---|---|
| L-1014-1 | 沒有紀錄（升級前、state 目錄重建）第一次覆寫會多存一份 |
| L-1014-2 | 上傳端刪除救援出的 session 沒有紀錄，下次匯入它的來源會再多存一份 |
| L-1014-3 | 本機還沒拿到他方版本時比不出來；同 L-1011-1（上傳 `stale-base`，停在 outbox） |
| L-1014-4 | 舊版本的機器不比版本 |

## 5. 介面契約

| 編號 | 輸入 → 輸出 |
|---|---|
| C-1014-1 | 一般 `import` 原本會原地更新 S，但 S 現在的 raw 不在本機紀錄、也不等於本次匯出 → S 與其 outbox 條目不變；另存新 session（§2.3），stdout 新 id、stderr 兩行 |
| C-1014-2 | S 的現在版本是本機經一般 `import`、`import --session` 或 `continue` 寫回寫的（含未確認）→ 原地更新，不另存 |
| C-1014-3 | 他方只改 header（raw 不變）→ 原地更新並保留他方的 header 改動 |
| C-1014-4 | 本次匯出與 S 的 raw 相同 → 照現行（noop 或只更新 header） |
| C-1014-5 | 同一 agent session 有多個候選 → 寫最新一個 `ok` 的；兩台交替匯入，各自落在自己寫的那個，不會每次多一個 |
| C-1014-6 | S 只有衝突另存的子 session → 不視為已分支 |
| C-1014-7 | 他方寫的版本經本機改 header（`edit`、標籤）或同步下載後 → 仍不算本機寫過 |
| C-1014-8 | 紀錄讀不到或寫不進去（非「不存在」）→ 該 id 失敗、不寫 session，其他 id 照做 |
| C-1014-9 | 內容變少、舊格式、`--as-new`、`locked`、已分支另存、`--session` 的判斷 → 行為同今天 |

## 6. 測試策略

單元層，假 Drive、假 agent；「他機」用第二組本機目錄（沿用 #1011 的手法）。

- **先紅**：§1 的重現步驟，未改的程式上 V2 實際被蓋掉而失敗。重現不了就回報，不硬改。
- C-2：匯入→匯入、匯入→接續寫回→匯入、`--session`→匯入，都不另存。
- C-5：兩台交替至少兩輪，session 總數停在兩個。
- C-7：A `edit` 他方版本後 `import` 仍另存。
- 既有測試若因「沒有紀錄」改走另存，夾具要經正常匯入建立紀錄；要改斷言的列出來回 PM。
- 改壞驗證：拿掉比對 → 先紅案紅；拿掉 `continue` 寫回的記錄 → C-2 紅；在 `stage` 記 → C-7 紅；固定取最新候選 → C-5 紅；`_branched` 不略過 → C-6 紅。
