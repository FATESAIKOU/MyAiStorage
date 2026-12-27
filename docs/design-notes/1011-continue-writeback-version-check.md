# `continue` 寫回前比對版本，不一致就另存（#1011）

- 工單：#1011；來源：MyLinuxPool#2786 的 MAS-6（W-3）
- 基準：`0d37968b`。讀碼結論，**尚未重現**。釘版 `c0c6c302` 只抽查了寫回段（同樣沒有版本比對）
- 狀態：**設計，未實作**；三輪非作者審查後依 PM 裁定收窄，回覆見 §8
- PMO 裁定分兩張 PR：本單＝`continue` 寫回路徑（升 pin 前置）；#1014（MAS-6-5）＝不帶 `--session` 的 `import` 用**同一個比對**
- 作者：anthropic/claude-sonnet-5-6（架構師親寫，需非作者審查）
- **不涵蓋**：上傳端的刪除救援（`_rescue_deleted`）另開 #1013。它找到同 agent session id 的子 session 就丟掉條目、不比內容；本單不改它，**不宣稱該路徑安全**，而衝突另存會讓這種子 session 變多

## 0. 判斷點

原則：**拿不到可信的版本就不寫；不認不是自己記下的另存。** 寧可多存一份或留在 pending。

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1011-1 | 比對基準跟著**實際載入的東西**：載 raw 比 header 的 `raw.md5`；載 `session.md`（merge）比 `session.md` 的 md5，寫回後轉為比自己寫出的 raw。不比 header 的 `source` | 只改標籤／標題不該分叉。merge 的 header 可能帶摘要 agent 的 raw，它不隨閱讀版改變。claude（#190）與 agy 在另一台接續會沿用同一個 agent session id，`source` 分不出是誰寫的 |
| J-1011-2 | 可接受的版本＝載入時的版本＋這一筆 pending 紀錄寫過（含正要寫）的 raw | 週期寫回之後 S 是自己的版本；本機可能讀到更早的自己版本 |
| J-1011-3 | 不一致就另存新 session | 工單指定。只拒寫會讓工作永遠停在 outbox |
| J-1011-4 | 另存的新 id 只記在該筆紀錄自己的狀態；衝突另存在 header 標 `agora.conflict_from`，搜尋不認領它 | 現行 `_saved_as`／`_staged_as` 只看 agent session id：claude 兩台接續會認到對方的另存，每輪互相分叉 |
| J-1011-5 | 拿不到可信版本時保留 pending，不用索引的 header 或未知基底頂替 | unmanaged 的未知基底在上傳端會放行 |
| J-1011-6 | 不與 #828 的 `own-publish` 紀錄共用（只沿用原子寫入的做法） | `own-publish` 記的是 `session.md` 的 md5、上傳確認後才寫且不是每種上傳都寫 |

## 1. 現況與重現條件

週期、最後寫回與 `recover_pending` 都走 `_write_one` → `_save_continue`。鎖內的 `_latest_under_lock` 只確認目標沒換、沒被刪，不比版本；`stage` 的基底取「當下的 mirror」。

以下同時成立就蓋掉他機的版本：

1. A 的接續還在跑（或留有中斷紀錄），B 把 V2 寫進 S。
2. A 的本機 S 被換成 V2（完整同步會抓接續中的 session；`guard` 只擋有 outbox 條目的）。
3. A 之後有新內容要寫：header 取 V2、基底＝V2 → 上傳的基底比對通過。
4. 上傳時 B 的租約已不擋（已釋放，或過期後 A 自動取得）。B 仍持有租約時只是延後。

現有防線都補不起來：outbox 條目擋下載、`refresh_one` 略過接續中、租約、`stale-base`（只在 mirror 沒更新時有效）。

## 2. 設計

### 2.1 每筆 pending 紀錄的狀態

`<state>/continue-state/<鍵>.json`：`written`（寫過的 raw md5）、`target`（衝突另存出的新 id，沒有就不填）。

- 鍵要每筆紀錄唯一、改名與重啟後不變、舊紀錄也算得出來；不能只靠時間欄位（`now_iso` 只到秒）。做法由實作定。一筆紀錄一份，不清別筆的檔。
- 不寫進 pending 紀錄本身：鎖在該檔的 inode 上，只能原地改寫，寫壞會丟掉整筆紀錄。
- 原子寫入。`written` 在每次 **stage 之前**加上這次的 `exported.raw_digest()`。
- 只有「不存在」算空；其他讀寫錯誤＝「拿不到」（§2.2）。
- 紀錄刪掉之後刪它；殘留無害。

### 2.2 寫回既有目標

`_save_continue` 寫既有目標時，在 session 寫入鎖內：

1. **先收尾 crash-swap 殘留**：**只對這個 id** 做現行的收尾（`.old-`＋`.tmp-` 走 `_finish_crashed_swap`；單獨的 `.old-` 放回，不呼叫會動到別 id 的全域版本）。之後不會因這兩種形狀一直拿不到。
2. **取唯一一份**要比對、也要寫在上面的版本：
   - 有 `outbox/<id>`：header 從它讀；不傳 base，照現行由 `stage` 繼承同一條目的基底與 `never_confirmed` 判斷。搬動它的路徑（上傳確認、上傳端認領、前景認領）都要同一把鎖，鎖內不會換。
   - 沒有任何條目：讀一次 mirror 的 `session.md`；header 與基底（同一份 bytes 的 md5）都出自它，`_save(..., base=)` 傳這個值。
   - **拿不到**：只剩 `.done-`、收尾失敗、mirror 讀不到、header 讀不出、狀態檔讀寫失敗。不寫、不另存；週期寫回略過這一輪，最後寫回與補存保留 pending。只剩 `.done-` 時另呼叫 `kick_uploader`，背景起跑的 `restore_done` 會放回。
3. 目標是否換了、是否被刪：沿用現行判斷，但**只拿判斷結果**，header 只用第 2 步的。
4. **可接受**才寫，下列任一成立：
   - `session_writeback.version_accepted(header, {record.parent.raw_md5} ∪ written)`：`raw.md5` 在集合內（`None`、缺 raw、格式判斷不出來回 false）。
   - 紀錄有 `parent.session_md5`，且第 2 步那份 `session.md` 的 md5 等於它。
5. 兩者都不成立 → 不寫 S，放掉鎖，走衝突另存。

`parent.session_md5` 只有**載入的是 `session.md`**（merge 接續）的紀錄才寫，取自實際載入、解析出 header 的那一份 bytes；此時 `parent.raw_md5` 照舊是 `None`，即使 header 帶 raw 也不拿來當基準。首次寫回後 header 的 raw 是自己寫出的，改由第一項接受。

`version_accepted` 只有這一處，#1014 用同一個；集合從哪來由各路徑決定。

`recover_pending` 走同一條路徑。

### 2.3 衝突另存

**不走**現行「目標被刪」的認領與清除分支：S 的 outbox 條目完全不動。

順序：取新 id → 狀態檔記 `target` → 拿新 id 的鎖 stage → `remember` → 紀錄改名（`_follow`）。

- header：`relation: continue`、`parents` 照現行首次另存的寫法（本次載入版的 `raw_md5`，不用他機的）、`agora.conflict_from: agora:<被讓開的 id>`。
- 告警：走現行 `_say_note`（週期寫回時進 log，結束時一定再顯示，之後沒有新內容也一樣；補存時直接印 stderr），逐字兩行（MLP 依固定前綴辨認）：
  - `agora-forked agora:<原ULID> agora:<新ULID>`
  - `[agora] 在你接續的時候被別處改過，另存成 agora:<新ULID>；原來那個不動`
- 之後各輪照 `run.target` 寫新 id，同樣要過 §2.2。
- 補存開始時：狀態檔有 `target` 且本機認得它（outbox、mirror 或索引）→ 以它為目前目標；完全不認得（中斷在 stage 之前等）→ 忽略，照紀錄原目標處理，必要時再另存一份。

### 2.4 搜尋不認領衝突另存

`_this_runs_rescue` 多一個排除條件：正在找某個目標的子 session 時，`conflict_from` 等於該目標的不算。現行「目標被刪」救援出的子 session 照舊認得（它若複製了舊的 `conflict_from`，值是更早的那一層，不是正在找的目標）。認到的子 session 仍要過 §2.2 的比對，認錯也只會再另存、不覆蓋。

## 3. 模組切割與 SOLID

- `session_writeback.py`：`version_accepted`。
- `cli.py`：`parent.session_md5` 的記錄與比對、單一版本讀取、衝突另存、補存時套用 `target`、`_this_runs_rescue` 的排除。
- `store.py`：狀態檔讀寫刪 helper（沿用 `write_atomic`）。收尾重用 `_finish_crashed_swap`／`outbox_ulids`。

S：判斷在寫回路徑，helper 只存取。D：依賴方向不變（cli → store／publish）。O、L、I 不適用。指令介面、exit 碼、能力欄位不變；header 多一個 `agora.conflict_from`，pending 紀錄多一個 `parent.session_md5`（選填），stderr 多一行 `agora-forked`。

## 4. 精簡與捨棄

| 方案 | 不用的理由 |
|---|---|
| 同步時把接續中的 session 放進 `guard`（改一行） | 基底停在舊版 → 永遠 `stale-base`，不會另存；只擋同步一條下載路徑 |
| 用子 session 的 raw 內容認領另存 | 內容相同或等於共同載入版時證明不了是自己的 |
| 以 agent session id 為鍵的共用紀錄 | 不同 pending 會互相清掉、混用 |
| 用 `run.last_md5`／`saved_md5` 當「最後寫入值」 | 起始值是還原後匯出的 md5，沒有寫進 S |
| 用 `own-publish` | J-1011-6 |

重用現有 keep-pending、收尾、`stage(base=)`、原子寫入、測試掛點。估計 `src` 100 行、測試 260 行，**1 個 PR**。

## 5. 已知限制

| 編號 | 限制 |
|---|---|
| L-1011-1 | 本機還沒拿到他機版本（含讀取後、stage 前才被換掉）：上傳 `stale-base`，本機這一版停在 outbox（不覆蓋他機，也不自動另存）。即 MLP#2786 的 L-g(1)；PMO 裁定 W-6 有條件接受延伸到此 |
| L-1011-2 | 拿不到可信版本時工作留在 pending，下一次補存才寫得出去；mirror 一直讀不到就一直留著 |
| L-1011-3 | 可能多存一份：升級前就中斷且做過週期寫回的紀錄；另存途中中斷 |
| L-1011-4 | 不是跨機的原子條件寫；上傳端的檢查到寫上 Drive 之間仍是租約的 best-effort |
| L-1011-5 | 另存後 session id 改變；啟動時印出的 `agora-session` 行不會更新（與現有「目標被刪」相同） |
| L-1011-6 | 上傳端刪除救援不在本單（#1013） |
| L-1011-7 | 舊版本的機器不比版本、也不看 `conflict_from` |
| L-1011-8 | 不帶 `--session` 的 `import` 仍會原地覆蓋他機版本（claude／agy 沿用 session id 時），由 #1014 處理 |
| L-1011-9 | merge 接續在首次寫回前，S 被改過（含只改標籤）就另存；舊格式紀錄的 merge 接續也另存一次 |

## 6. 介面契約

| 編號 | 輸入 → 輸出 |
|---|---|
| C-1011-1 | S 的內容在載入後被他方改過且本機已是該版，接著週期／最後寫回或 `recover_pending` 有新內容 → S 與它的 outbox 條目不變；本次對話另存為以 S 為 parent、帶 `conflict_from` 的新 session，之後各輪寫它；stderr 有 `agora-forked` 一行 |
| C-1011-2 | S 是載入版或本紀錄寫過的版本（含未確認、條目仍在 outbox、中斷後補存）→ 照寫 S，不分叉；沒被 Drive 確認過的新 session 仍是同一個 id，不當成更新 |
| C-1011-3 | 比對時本機已是他方只改 header 的版本（raw 不變）→ 照寫 S，保留他方的 header 改動（merge 首次寫回前除外，見 C-1011-8） |
| C-1011-4 | 比對之後、stage 之前本機副本被換成他方版本 → Drive 上他方版本不變，本機這一版留在 outbox |
| C-1011-5 | 目標仍在且沒有移動、又沒有新內容 → 不寫、不另存（同今天） |
| C-1011-6 | 另一次接續的衝突另存（同 parent、同 agent session id，raw 相同或不同）→ 本次不認、不寫它；兩邊各分叉一次之後不再每輪多一個 |
| C-1011-7 | 本次衝突另存在任一步中斷後補存 → 寫到自己記下的新 id，或再另存一份；不寫別人的 |
| C-1011-8 | merge 接續（不論 header 有沒有 raw）→ S 的 `session.md` 與載入版 md5 相等，或 raw 是本紀錄寫過的 → 照寫；否則（含他方只改閱讀版、紀錄沒有 `session_md5`）另存。非 merge 的目標沒有 raw → 另存 |
| C-1011-9 | S 的 outbox 有 `.old-`＋`.tmp-` 或單獨 `.old-` 殘留 → 收尾後照比對處理，內容不丟、不永久卡住 |
| C-1011-10 | 拿不到可信版本 → Drive 上的 S 不變、不另存，工作保留在 pending |

## 7. 測試策略

單元層（`tests/unit/`），假 Drive、假 agent。「他機」用第二組本機目錄。

- **先紅**（在未修改的程式上，因 V2 實際被蓋掉而失敗）：
  1. 中斷紀錄（載入版 V1）→ 他機發佈 V2 → A 同步 → 直接呼叫 `recover_pending` → Drive 的 S 仍是 V2、另有新 session。
  2. 同一次接續先寫一輪並確認上傳 → 他機 V2 → 同步 → 最後寫回，同上。週期寫回版再加下一輪寫進新 id、不再另存。
  - 兩案都先斷言前提：租約不擋、A 沒有 outbox 條目、mirror 確實換成 V2、agent 匯出有新內容；不能經由會先自動補存的 CLI 指令進入。
- C-2：連寫兩輪、寫一輪後中斷再補存、新 session 未確認時下一輪。
- C-3 用既有掛點 `save_continue_before_lock` 換完整 mirror；C-4 用 `save_continue_locked`（移到比對之後）。
- C-6：兩台同 agent session id、同 parent，子 session 的 raw 分別等於載入版、本次舊版、不同值；兩邊交錯多輪。
- C-7：記 `target` 後、stage 後、`remember` 後各中斷一次再補存。
- C-8：merge（header 帶 raw、不帶 raw 兩種）未改照寫、他方只改閱讀版另存、首次寫回前只改標籤另存、首次寫回後只改標籤照寫、寫回失敗後再寫；非 merge 目標沒有 raw 另存；舊紀錄沒有 `session_md5`。既有 `test_c4_continuing_a_one_source_merge_writes_back_into_it` 不改、要綠。
- C-9：用既有故障點 `between-swap-renames` 中斷 → 重啟、補存、上傳，檢查最終內容。
- C-10：只剩 `.done-`（放回後下一次補存成功）；沒有 mirror、索引 V1、Drive V2；狀態檔讀、寫失敗。
- **既有測試要改**：`test_cli_sync._stage_rescue` 造的子 session 沒有 raw，實際的上傳端救援一定帶 raw；helper 改成帶載入版的 raw。其他既有斷言若因此要改，列出來回 PM。
- 改壞驗證：拿掉比對 → 先紅兩案紅；只接受載入版 → C-2 紅；拿掉 `conflict_from` 排除 → C-6 紅；merge 只比 raw 集合 → 既有 merge 守衛紅；把 header raw 當 merge 的 parent → 閱讀版案紅；拿掉收尾 → C-9 紅；mirror 讀不到退回索引 → C-10 紅。

重現不了就回報，不硬改（工單要求）。

## 8. 審查回覆

前兩輪（`1f950db2`、`afa3d46c`）採納的項目已併入 §2。第三輪（`3e0c55ba`）：

| 發現 | 回覆 |
|---|---|
| 高 1 用 raw 相同認領不能證明是自己的 | 拿掉；只認自己記下的 `target`，衝突另存不給搜尋認領（§2.3、§2.4） |
| 高 2 缺 raw 一律接受 | 改成不可接受，只留 merge 的窄條件（§2.2 第 4 步） |
| 高 3 crash-swap 殘留卡死 | 鎖內先用既有收尾（§2.2 第 1 步、C-9） |
| 高 4 共用鍵清檔 | 改成一筆紀錄一份，不清別筆（§2.1） |
| 中 1 上傳端只比 raw 會丟 header／body | 上傳端整段移到 #1013 |
| 中 2「上傳中」與 `.done-` 衝突 | 上傳確認全程持鎖，寫回是等鎖；只剩 `.done-` 才算拿不到（§2.2 第 2 步），C-2 改寫成「條目仍在 outbox」 |
| 中 3 另存的鎖與 crash 時序 | §2.3、C-7 |

最終輪（`88b526b3`，可以，附註記）：註記 1、2、6 併入 §2.1、§2.3、§2.2。實作中發現 merge 的 header 可帶有效 raw、載入的卻是閱讀版（假 Drive 重現），§2.2 第 4 步改為上面的聯集規則。
