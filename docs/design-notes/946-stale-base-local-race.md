# #946：本機連續／並行寫入被誤判 `stale-base`

架構師直接寫的短設計。行號以 HEAD `87194d87` 為準。

## 1. 根因

`stale-base` 守門假設「條目的 `base_md5` 是雲端現在應有的版本」。本機自己的上一版送上去之後，下一版可能沒拿到這個事實。

- B 寫入時，`base_md5` 從尚未確認的 A 條目繼承（`publish.py:66-69`、`store.py:1453-1454`），早於換入資料夾（`store.py:1519-1525`）。
- 唯一的補救是 `publish.rebase_waiting`（`publish.py:247-256`），只在確認成功、且當下看得到 B 時執行（`store.py:3921-3937`）。
- 雲端是 A、B 的 base 仍是更舊的 V0 時，`publish.py:149` 回 `stale-base`（managed 走 `publish.py:130`），條目停放；之後的編輯都繼承 V0。B 的內容是由 A 讀出來改的（`cas_edit.py:105-119`），所以是誤擋。

走到這裡的路有兩條：

1. **競爭**（非作者審查重現）：寫入鎖只包寫入端（`cli.py:3494-3515`），上傳器不拿。A 的確認落在 B「讀 base」與「換入」之間。
2. **不需要競爭**（本次在暫存副本用假 Drive 重現）：`session.md` 已上雲、確認前中斷，之後才編輯。重現：`AGORA_TEST_FAULT=after-session-upload` 下 `edit --add-tag alpha`（exit 137），再 `edit --add-tag beta`：exit 7、雲端只有 `alpha`、條目停放。讀碼推論，確認查詢失敗（`store.py:3805-3811`）、拿不到資料夾 ID（`store.py:3861-3864`）、copy 後逾時（`store.py:3774`）也走同一條。

只在確認段加鎖（重現時的建議）能關掉 1，關不掉 2；本設計兩者都做（§2）。

## 2. 修法：送出前記下「要送的版本」，確認收尾持鎖

`.update` 標記多一個選填鍵 `sent_md5`。上傳器在 copy `session.md` **之前**，持該 session 的寫入鎖寫標記：

- `base_md5` := 這一輪判斷時看到的雲端 md5（`park.remotes`；不是合法 32 位 hex 就不改）。
- `sent_md5` := 這一輪要送的 `session.md` md5（讀進來的那份，不重讀磁碟）。

不變式：copy 之後，雲端只會是 `base_md5`（沒送到）或 `sent_md5`（送到了），不論之後有沒有確認、行程有沒有死。守門因此多一個放行條件：**雲端 md5＝條目的 `sent_md5`**。`stage` 換入新版本時，和 `base_md5` 一起繼承 `sent_md5`。確認成功後的 `rebase_waiting` 重寫標記時自然清掉 `sent_md5`。

同時把 `base_md5` 設成雲端現值是必要的：A 送到未確認、B 疊上、B 那一輪記了標記但 copy 沒落地時，雲端仍是 A，而 `sent_md5` 已改成 B；少了它就認不出 A。

**確認收尾持鎖**：`_upload_batch` 對每一筆從 `folder.rename(done)` 起到該筆結束（比對、`rebase_waiting`、刪 `.done-`），持同一把 session 寫入鎖。寫入端的「讀 base／sent → 換入」因此不會和確認段交錯（`_rescue_deleted`、`restore_done` 及 CLI 的 `_claim_rescue_entry`／`_put_back` 改名已於 #953、#959 補上同一把鎖），`rebase_waiting` 也不會在寫入端兩次 rename 之間用 `mark_update` 的 `mkdir` 把資料夾建回來。拿不到鎖：不 rename、不算確認，該筆留在 outbox 並進 `left`；下一輪雲端＝`sent_md5`，照樣放行再確認。遠端呼叫（確認查詢、資料夾 ID、purge／另存分支）不在鎖內。

別台寫的版本不等於 `base_md5` 也不等於 `sent_md5`，照舊拒絕；守門沒有放寬到別人的版本。

### 模組切割與介面

| 模組 | 改動 |
|---|---|
| `store` | `_write_marker`／`mark_update` 多 keyword `sent_md5=None`（None 不寫鍵）；新 `update_sent(folder) -> str \| None`（讀不到或格式不合回 None）；`_parse_update` 回傳形狀不變；`stage` 在換入前讀既有條目（含 `.done-`）的 `sent_md5` 並繼承（`base` 由呼叫端指定時也繼承）；接收 `session_write_lock`、`EditLockTimeout`、`lock_timeout`（由 `cas_edit` 搬來）；`_upload_batch` 快照改為 `(md5, base, sent)`，copy `session.md` 前逐筆持鎖標記，確認收尾持鎖 |
| `publish` | 新 `mark_sending(folder, read_base, sent_md5, remote) -> str \| None`（回傳標記後的 base）；`refuse` 兩個分支在 `remote == sent` 時放行；`version_verdict`、`refuse_mirror`、`rebase_waiting`、`base_snapshot` 不改 |
| `cas_edit` | 鎖本體移出；`session_write_lock` 留同簽名的包裝（取鎖後 `hit_test_hook("edit_lock_held")`，上傳器直接用 `store` 的，不觸發 hook，否則既有 FIFO 測試會卡在上傳器）；`EditLockTimeout`、`lock_timeout`、鎖的常數改為指向 `store` 的別名，呼叫端不改 |
| `cli` | `_import_one` 的原地更新，見下段 |

`mark_sending` 的規則：條目不是 `.update`、`read_base` 是 None、或資料夾現在的 base 不等於 `read_base` 時不動。資料夾已是較新的 B（base 相同）時照樣標記，`sent_md5` 用 A 的。標記用 `write_atomic`（這次是改寫線上條目，不能留半份）。`_upload_batch` 之後用回傳值更新 `sent_bases[ulid]`，確認段的 `rebase_waiting` 才對得上。

拿不到鎖或標記寫不進去：比照 `cut_failed`（`store.py:3716-3718`），那一筆 `entries.pop` 並 `left.append`、警告一行，**不送**；`push_outbox` 的回傳因此含它。本輪沒有可送的 `session.md` 時不呼叫 copy。

**原地 re-import**（`cli.py:1029-1071`）今天在鎖外讀 header、之後做網路下載再寫，期間完成的 `edit` 會被蓋掉；今天它停放在 outbox，放行後會被發布，所以本單要一起修：

- 鎖外的 `old` 改用 `cas_edit.read_latest` 的 header（不用索引列），格式檢查、no-op、「變少不覆蓋」照舊用它。
- 持 `existing[0]` 的寫入鎖後**重讀** `latest`，`hdr` 從 `latest` 套 user overlay、source、`updated_at`（同 `_write_one`，`cli.py:971-975`），`_save(upload=False)`，放鎖後 `_uploaded`。
- `latest` 是 None：同 `_write_one` 丟「找不到」。`latest` 的 `raw.md5` 與 `old` 的不同（內容比對已過期）：丟 `LockedError`（exit 4，訊息說明被別的寫入改過、請重跑），不寫。鎖逾時同 `cli.py:983-984`。

### 鎖順序與相容

- 順序固定為 `upload.lock` → `edit-locks/<ulid>.lock`，一次一把，鎖內只有本機讀寫（確認收尾含 raw 的本機雜湊，仍受 drive 期限檢查）。寫入端持 session 鎖時都是 `upload=False`，不會反向取 `upload.lock`。兩邊等待都有上限（上傳器取 `lock_timeout()` 與 drive 剩餘期限的較小值），沒有死結。
- 寫入端在鎖內搬很大的 raw 超過逾時時，上傳器這一輪跳過該筆或不收尾（前景 `push` 會是 exit 3），下一輪再處理。
- 跨平台：沿用既有 `fcntl.flock`，不新增平台相依。
- 舊版 binary：`_parse_update` 只取 `kind`／`base_md5`（`store.py:2201-2212`），多的鍵被忽略，`version` 維持 1。舊版寫入端疊上時會丟掉 `sent_md5`、舊版上傳器不寫它：行為同今天，不更壞。

### 其他寫入路徑

| 路徑 | 同窗口 | 本設計 |
|---|---|---|
| `edit`、`continue` 寫回、`import --session` | 是（已持鎖） | 由標記涵蓋；`import --session` 的 `session_writeback.check_target` 另外把「雲端＝最新條目的 `sent_md5`」當成可覆蓋（同 `publish.refuse`） |
| 原地 re-`import` | 是，而且**沒持鎖**（`cli.py:1071`） | 加鎖＋鎖內重讀 |
| `merge`、`fork`、新匯入、`_rescue_deleted` | 否（新 ID，非 `.update`） | 不改 |
| 鏡像 push（#800） | 否（另一套 base） | 不改 |

`import --session` 的 `recheck`：`base_md5` 只有在雲端是先前未確認版本時才會改值，屆時回既有的 8（重試），不改。

## 3. 已卡住的條目

本單不做救回。停放條目沒有任何紀錄能證明雲端那版是自己送的，自動放行會是猜測。手動做法：先複製 `<state>/outbox/<ULID>/` 備份、移走、`agora pull session agora:<ULID>`、重做那次編輯（或重跑匯入）。實際出現多筆、或 `continue` 內容重做不了時另開單。

## 4. 給實作的契約

除另註明外為 unmanaged session、假 Drive、`AGORA_UPLOAD=inline`；凡是讓鎖被占的測試一律 `AGORA_EDIT_LOCK_TIMEOUT=0`。「紅」指在 `87194d87` 上的結果。

| 編號 | 契約 | 決定性測試與轉紅 |
|---|---|---|
| C-946-1 | A 的 `session.md` 上雲後、確認前中斷，再 `edit`：exit 0，雲端有兩個 tag，outbox 空、無停放 | `AGORA_TEST_FAULT=after-session-upload` 後再 `edit`。紅：exit 7 |
| C-946-2 | 寫入端讀完 base、尚未換入時跑一輪上傳：之後送出成功，不出現 `stale-base` | 持 `session_write_lock`，把 `publish.stage_base` 包成「讀完後呼叫 `push_outbox`」，再 drain。紅：B 被拒 |
| C-946-2b | A 的 `session.md` 已上雲、確認之前寫入端取得鎖：這一輪不收尾（條目與標記不動、回傳值含它）；寫入端在鎖內 `stage` B 後，下一輪送出成功 | 包住 `store._copy_batch`，在 `session.md` copy 之後於同一測試取鎖、`stage` B，並持鎖到 `push_outbox` 返回（不需執行緒）；另斷言 B 的標記是 `base`＝舊版、`sent_md5`＝A。紅：條目已被移除；改壞「收尾不取鎖」或「`stage` 不繼承 `sent_md5`」也紅 |
| C-946-3 | session 鎖被占或標記寫入丟 `OSError` 時，上傳器不送該筆：雲端不變、條目留著、**`push_outbox` 回傳值含該 ULID**、不進 `REFUSED`、不停放 | 持鎖呼叫 `push_outbox`；另一例讓 `.update` 的 `write_atomic` 丟錯。紅：照樣上傳 |
| C-946-4 | copy 後、確認前中斷，標記含 `sent_md5`＝送出的 md5；之後 `stage` 繼承 `base_md5` 與 `sent_md5` | 同 C-946-1 的中斷，讀 `.update`，再不上傳地 `stage`。紅：沒有該鍵 |
| C-946-5 | A 上雲未確認、B 那一輪的 copy 失敗，之後第三版仍能送出 | alpha 帶 fault；beta 那一輪讓 `session.md` 的 copy 丟錯（替身，不加 hook）；再 `edit` gamma。紅：exit 7；改壞「不更新 `base_md5`」也紅 |
| C-946-6 | 別台在中斷後改了雲端：仍是 exit 7 `stale-base`，雲端不動 | 中斷後直接改假 Drive 的 `session.md` 再 `edit`。守門回歸（現況綠）；改壞「有 `sent_md5` 就放行」轉紅 |
| C-946-7 | managed（本機持有租約）的 C-946-1 同樣通過 | 同上加租約。紅：exit 7 |
| C-946-8 | 原地 re-`import` 在該 session 鎖被占時 exit 4，outbox 與鏡像不變 | 持鎖、改來源後 `import`。紅：照樣寫入 |
| C-946-9 | 原地 re-`import` 讀完舊 header 之後、取鎖之前完成一次 `edit --add-tag beta`：import 成功，新內容與 `beta` 都在 | 包住 `store.fetch_raw`，回傳前執行該 `edit`。紅：`beta` 不見 |
| C-946-10 | 同一空檔別的寫入換了 raw：exit 4，不覆蓋那一版 | 同上，改為 `stage` 另一份 raw。紅：被覆蓋 |

| C-946-11 | `import --session` 的目標檢查：雲端是未確認的上一版（＝`sent_md5`）時放行 | 直接呼叫 `check_target`。改壞「只比條目 md5」轉紅 |
| C-946-12 | 同上，雲端是別台版本時仍 `stale-base` | 改壞「任何版本都放行」轉紅 |
| C-946-13 | `mark_sending` 在標記的 base 已不是本輪讀到的值時不動標記 | 改壞「拿掉比對」轉紅 |
| C-946-14 | `mark_sending` 寫標記保留 `kind` | 改壞「`kind` 寫空」轉紅 |

另外：`test_two_processes_editing_one_session_lose_nothing` 原樣保留，**不接受 exit 7**（worktree 裡未 commit 的放寬整段丟掉）。沒有 `sent_md5` 的舊標記行為不變，由既有 #880／#695 測試守。

## 5. 測試策略

契約在行程層（C-946-1、4、6、7）與函式層（其餘）驗，只用 `tests/fakes/fake_rclone.py` 與既有 fault／鎖，不加新的測試 hook、不靠時間。`test_cas_edit_684.py:702-703` 對 `cas_edit.fcntl`／`cas_edit.time` 的替身改指 `store`。確認成功後的 rebase 由既有 #695 測試守。驗收門檻由 PM 定。

## 6. 精簡

- 估計：`src/` 淨增約 90 行（`store` 75 含搬入的鎖、`publish` 18、`cli` 20、`cas_edit` -25），測試約 200 行。
- 重用：`session_write_lock`、`_write_marker`、`write_atomic`、`park.remotes`、`_fault`。不新增指令、結束碼、狀態檔、Drive 呼叫。
- 更小的案（只在確認段加鎖，約 20 行）：不選，關不掉 §1 的第 2 條路。只用 `sent_md5`、確認段不取鎖：不選，`stage` 分次讀 base／sent 會和確認交錯，`rebase_waiting` 仍無鎖寫標記。
- 被捨棄：上傳器遇 `stale-base` 自動 rebase／合併（會蓋掉別台的版本）；用索引或鏡像推斷「那版是我送的」（`sync` 會改寫，#880 已否決）；copy 成功後就直接改 base（copy 回報成功但沒落地時反而造出新的誤擋）。

## 7. SOLID

- S：標記格式在 `store`，「哪個雲端版本可以覆蓋」的判斷仍全在 `publish`。符合。
- O／L：`mark_update`、`session_write_lock` 只加有預設值的參數，既有呼叫端不變。符合。
- I：不新增介面類別；`update_sent` 獨立，`_parse_update` 的使用者不必改。符合。
- D：鎖本體放 `store`（它已用 `fcntl`），`cas_edit → store` 方向不變、無環；新增的邊只有 `store → errors`（葉模組，`lock_timeout` 的 `InputError`）。

## 8. 風險與未決

| 項目 | 誰決定 |
|---|---|
| 主 spec `session-sync`「unmanaged outbox 更新條目的 stale-base 守門」寫「兩者皆不等於雲端 md5 MUST 拒絕」，要加第三個放行條件 `sent_md5`，並同步 managed 的 `base` 檢查。主 spec 不在架構師可改路徑 | PM |
| 本單由「只改測試的 d」變成改寫入路徑與標記格式，層級是否維持 d | PM |
| 確認收尾持鎖時要雜湊 raw：raw 大到雜湊超過鎖逾時（預設 10 秒，估計要數 GB，未量測）時，同一 session 的寫入會 exit 4，重跑即可 | 已知限制（PM 2026-12-24） |
| 仍不保護：`session.md` 只傳了一半（雲端 md5 兩者皆非，照舊拒絕）；舊版 binary 混用；Drive 無 compare-and-swap | 已知限制 |
| 已於 #953／#959 處理：`_rescue_deleted`、`restore_done`（#953）及 CLI 的 `_claim_rescue_entry`／`_put_back`（#959）動 outbox 資料夾現已持 session 寫入鎖 | 已關閉 |
