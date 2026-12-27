# `continue` 寫回前比對版本，不一致就另存（#1011）

- 工單：#1011；來源：MyLinuxPool#2786 的 MAS-6（W-3）
- 基準：`0d37968b`。讀碼結論，**尚未重現**。釘版 `c0c6c302` 只抽查了寫回段（同樣沒有版本比對）
- 狀態：**設計，未實作**；已依非作者審查（對 `1f950db2`，結論「要修」）修改，回覆見 §8
- 作者：anthropic/claude-sonnet-5-6（架構師親寫，需非作者審查）

## 0. 判斷點

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1011-1 | 比 header 的 `raw.md5`（對話內容），不比 `session.md` 的 md5，也不比 header 的 `source` | 只改標籤／標題不該分叉。claude（#190）與 agy 在另一台接續會沿用同一個 agent session id，`source` 分不出是誰寫的 |
| J-1011-2 | 可接受的版本＝載入時的版本＋本次接續寫過（含正要寫）的**全部** raw md5，每次接續各自一份 | 週期寫回之後 S 是自己的版本；本機可能讀到更早的自己版本 |
| J-1011-3 | 不一致就**另存新 session**，沿用現有「原目標沒了就另存」那條路 | 工單指定。只拒寫會讓工作永遠停在 outbox |
| J-1011-4 | 沒有 outbox 條目時，header 與基底出自**同一次讀到的 bytes**；有條目時照現行繼承 | 同步換 mirror 不拿 session 寫入鎖；有條目時同步不換 mirror，且「未確認的新 session」判斷不能被明傳的基底繞過 |
| J-1011-5 | 不與 #828 的 `own-publish` 紀錄共用（只沿用「state 下每個 session 一個小檔、原子寫入」的做法） | `own-publish` 記的是 `session.md` 的 md5、上傳確認後才寫且不是每種上傳都寫；接續要比的是內容，包含別台寫的載入版本與未確認的自己版本 |
| J-1011-6 | 每次接續有自己的 `run_id`，寫進紀錄與寫回的 header；認「本次已另存」時兩邊都有而不同就不認 | 現有判斷只看 agent session id 與 parent；本單讓「S 還在、卻有別台另存的子 session」成為常見情況 |

## 1. 現況與重現條件

週期、最後寫回與 `recover_pending` 都走 `_write_one` → `_save_continue`。鎖內的 `_latest_under_lock` 只確認目標沒換、沒被刪，不比版本；`stage` 的基底取「當下的 mirror」。

以下同時成立就蓋掉他機的版本：

1. A 的接續還在跑（或留有中斷紀錄），B 把 V2 寫進 S。
2. A 的本機 S 被換成 V2（完整同步會抓接續中的 session；`guard` 只擋有 outbox 條目的）。
3. A 之後有新內容要寫：header 取 V2、基底＝V2 → 上傳的基底比對通過。
4. 上傳時 B 的租約已不擋（已釋放，或過期後 A 自動取得）。B 仍持有租約時只是延後。

現有防線都補不起來：outbox 條目擋下載、`refresh_one` 略過接續中、租約、`stale-base`（只在 mirror 沒更新時有效）。

## 2. 設計

### 2.1 每次接續的識別

- 建立 pending 紀錄時寫入 `run_id`（新 ULID）。紀錄之後不改寫；改名、中斷後補存都帶著它。
- 每次接續的寫回（含另存）在 header 寫 `agora.continue_run = run_id`。上傳端的救援複製整個 header，自然帶著。
- 認「本次已另存」的兩處都加一條：**兩邊都有 `continue_run` 而不同 → 不是本次的**。
  - `cli._this_runs_rescue`（紀錄的 `run_id` 對子 session）。
  - 上傳端 `_rescue_deleted` 找既有子 session（條目的值對子 session）。不補這條，A 未送出的條目可能因為「已另存過」被丟掉，而那其實是 B 的另存。
- 任一邊沒有這個欄位（舊紀錄、舊版本寫的）→ 照現行判斷。

### 2.2 紀錄「自己寫過什麼」

`<state>/continue-raw/<run_id>`：本次接續寫過的 raw md5，一行一個。

- 每次寫回**在 stage 之前**讀出、加上這次的 `exported.raw_digest()`、原子寫回（先寫後做：中斷在任何一點都不會讓自己的版本被當成他人的；多記一個沒寫成的值無害）。
- 檔案不存在＝空集合。**其他讀寫錯誤一律讓這次寫回失敗、工作留在 pending**，不當成空集合、不覆寫。
- 每次接續一個檔，單一寫入者（pending 鎖）。紀錄刪掉之後才刪它；殘留無害。
- 不放進 pending 紀錄：鎖在該檔的 inode 上，只能原地改寫，寫壞會丟掉整筆紀錄。

### 2.3 寫回時比對

`_save_continue` 寫既有目標時，在 session 寫入鎖內：

1. 取「要比對、也要寫在上面」的版本：
   - **沒有** outbox 條目（`outbox_folders` 沒有它）：讀一次 mirror 的 `session.md`，header 與基底（該 bytes 的 md5）都出自它，`_save(..., base=)` 傳這個值。讀不到 mirror 就照現行用索引的 header、基底傳 None（未知）。
   - **有**條目（含 `.done-` 等）：header 從該條目讀；**不傳 base**，照現行繼承條目的基底與 `never_confirmed` 判斷（明傳 base 會把未確認的新 session 當成更新）。
   - 讀取時條目剛好改名：走現有重試，仍不行留在 pending。
2. 目標是否換了、是否被刪，照現行 `_latest_under_lock`。
3. header 的 `raw.md5` 屬於 `{record.parent.raw_md5} ∪ 寫過的集合` → 照寫。沒有 raw 的 merge session 兩邊都是 None，算一致。
4. 否則不寫 S，放掉鎖，走現有另存路徑（新 id）。

測試掛點 `save_continue_locked` 放在第 3 步之後、stage 之前。

另存時與「目標被刪」的差別：

- **不動** S 的 outbox 條目（不做認領與清除）。
- `parents` 指向被讓開的 session，`raw_md5` 用本次所依據的版本，不用他機的。
- 訊息改成「在你接續的時候被別處改過，另存成 <新 id>；原來那個不動」。
- 之後各輪與中斷後補存，靠「本次已另存」查找（`_saved_as`／`_staged_as`，含 2.1 的條件）跟到新 id；跟到的目標同樣要過第 3 步。

`recover_pending` 走同一條寫回路徑；它重建的 run 從紀錄拿 `run_id`、從檔案拿寫過的集合。

## 3. 模組切割與 SOLID

- `cli.py`：`run_id`、比對與另存（寫回路徑）、`_this_runs_rescue` 的條件。
- `store.py`：讀／追加 `continue-raw` 的小 helper（沿用 `write_atomic`）、`_rescue_deleted` 查找的條件。

S：判斷只在寫回路徑，store 只存取。D：依賴方向不變（cli → store／publish）。O、L、I 不適用。指令介面、exit 碼、能力欄位不變；header 多一個 `agora.continue_run`。

## 4. 精簡與捨棄

| 方案 | 不用的理由 |
|---|---|
| 同步時把接續中的 session 放進 `guard`（改一行） | 基底停在舊版 → 永遠 `stale-base`，不會另存；只擋同步一條下載路徑 |
| 用 `run.last_md5`／`saved_md5` 當「最後寫入值」 | 起始值是還原後匯出的 md5，沒有寫進 S |
| 用 header 的 `source` | J-1011-1 |
| 用 `own-publish` | J-1011-5 |

重用現有另存、`stage(base=)`、原子寫入。估計 `src` 80 行、測試 220 行，**1 個 PR**。

## 5. 已知限制

| 編號 | 限制 |
|---|---|
| L-1011-1 | 本機還沒拿到他機版本（含讀取後、stage 前才被換掉）：上傳 `stale-base`，本機這一版停在 outbox（不覆蓋他機，也不自動另存） |
| L-1011-2 | 升級前就中斷、且做過週期寫回的紀錄，補存時會多另存一份（不掉資料） |
| L-1011-3 | 舊紀錄或舊版本寫的 header 沒有 `continue_run`，「本次已另存」照舊只看 agent session id 與 parent，仍可能認到別台的 |
| L-1011-4 | 不是跨機的原子條件寫；上傳端的檢查到寫上 Drive 之間仍是租約的 best-effort |
| L-1011-5 | 另存後 session id 改變；啟動時印出的 `agora-session` 行不會更新（與現有「目標被刪」相同） |

## 6. 介面契約

| 編號 | 輸入 → 輸出 |
|---|---|
| C-1011-1 | S 的內容在載入後被他方改過且本機已是該版，接著週期／最後寫回或 `recover_pending` 有新內容 → S 不變；本次對話另存為以 S 為 parent 的新 session，之後各輪寫它；S 的 outbox 不清 |
| C-1011-2 | S 的內容是載入版或本次寫過的版本（含未確認、上傳中、中斷後補存）→ 照寫 S，不分叉；還沒被 Drive 確認過的新 session 下一輪仍是同一個 id，不當成更新 |
| C-1011-3 | 比對時本機已是他方只改 header 的版本（`raw.md5` 不變）→ 照寫 S，保留他方的 header 改動 |
| C-1011-4 | 比對之後、stage 之前本機副本被換成他方版本（含只改 header）→ Drive 上他方版本不變，本機這一版留在 outbox |
| C-1011-5 | 目標仍在且沒有移動、又沒有新內容 → 不寫、不另存（同今天；目標被刪的救援照舊） |
| C-1011-6 | 別的接續另存出的子 session（同 parent、同 agent session id，raw 相同或不同）→ 本次不跟過去、不寫它，上傳端也不因它丟掉本次的條目 |
| C-1011-7 | 寫過的集合讀或寫失敗（非「不存在」）→ 不寫 S、不另存，工作留在 pending |

## 7. 測試策略

單元層（`tests/unit/`），假 Drive、假 agent。「他機」用第二組本機目錄。

- **先紅**（在未修改的程式上，因 V2 實際被蓋掉而失敗）：
  1. 中斷紀錄（載入版 V1）→ 他機發佈 V2 → A 同步 → 直接呼叫 `recover_pending` → Drive 的 S 仍是 V2、另有新 session。
  2. 同一 run 先寫一輪並確認上傳 → 他機 V2 → 同步 → 最後寫回，同上。週期寫回版再加下一輪寫進新 id、不再另存。
  - 兩案都要先斷言前提：租約不擋、A 沒有 outbox 條目、mirror 確實換成 V2、agent 匯出有新內容；不能經由會先自動補存的 CLI 指令進入。
- C-2：連寫兩輪、寫一輪後中斷再補存、新 session／另存 session 未確認時下一輪（最後 Drive 同一個 id、內容完整）、條目在 `.done-` 時下一輪。
- C-3、C-4：用掛點在比對前、後各換一次完整 mirror（含只改 header），同時檢查 Drive 與本機。
- C-6：兩台同 agent session id、同 parent；檢查內容與 parents，含上傳端的刪除救援。
- C-7：讀、寫失敗各一；建立紀錄、記 digest、stage 三處中斷後補存。
- merge session 首次寫回不分叉；既有刪除救援測試保持綠。
- 改壞驗證：拿掉比對 → 先紅兩案紅；只接受載入版 → C-2 紅；一律明傳 base → C-2 未確認案紅；不傳 base → C-4 紅；拿掉 `run_id` 條件 → C-6 紅。

重現不了就回報，不硬改（工單要求）。

## 8. 審查回覆

| 發現 | 回覆 |
|---|---|
| 高 1 明傳 base 繞過未確認判斷 | 採：有條目時不傳 base（§2.3）；C-2 加未確認案 |
| 高 2 認領別人的另存 | 採：`run_id`／`continue_run`（§2.1、C-6）。同一條件也要加在上傳端 `_rescue_deleted` 的查找，審查未列 |
| 中 1 base 與 header 來源不一致 | 採：無條目時同一份 bytes；有條目時都出自條目 |
| 中 2 header-only 的時序 | 採：C-3 限定在比對前；比對後由 C-4 管，列 L-1011-1 |
| 中 3 測試不足以證明重現 | 採：§7 補前提與各案 |
| 中 4 紀錄生命週期與讀取失敗 | 採：每次接續一檔、只有「不存在」算空（§2.2、C-7） |
| 低 1 C-5 與刪除救援 | 採：C-5 加限定 |
