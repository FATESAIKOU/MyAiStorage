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

只在確認段加鎖（審查者建議）能關掉 1，關不掉 2。

## 2. 修法：送出前先記下「要送的版本」

`.update` 標記多一個選填鍵 `sent_md5`。上傳器在 copy `session.md` **之前**，持該 session 的寫入鎖寫標記：

- `base_md5` := 這一輪判斷時看到的雲端 md5（`park.remotes`；不是合法 32 位 hex 就不改）。
- `sent_md5` := 這一輪要送的 `session.md` md5（讀進來的那份，不重讀磁碟）。

不變式：copy 之後，雲端只會是 `base_md5`（沒送到）或 `sent_md5`（送到了），不論之後有沒有確認、行程有沒有死。守門因此多一個放行條件：**雲端 md5＝條目的 `sent_md5`**。`stage` 換入新版本時，和 `base_md5` 一起繼承 `sent_md5`。確認成功後的 `rebase_waiting` 不改，它重寫標記時自然清掉 `sent_md5`。

同時把 `base_md5` 設成雲端現值是必要的：A 送到未確認、B 疊上、B 那一輪記了標記但 copy 沒落地時，雲端仍是 A，而 `sent_md5` 已改成 B；少了它就認不出 A。

別台寫的版本不等於 `base_md5` 也不等於 `sent_md5`，照舊拒絕；守門沒有放寬到別人的版本。

### 模組切割與介面

| 模組 | 改動 |
|---|---|
| `store` | `_write_marker`／`mark_update` 多 keyword `sent_md5=None`（None 不寫鍵）；新 `update_sent(folder) -> str \| None`（讀不到或格式不合回 None）；`_parse_update` 回傳形狀不變；`stage` 繼承既有條目的 `sent_md5`（`base` 由呼叫端指定時也繼承）；`_upload_batch` 快照改為 `(md5, base, sent)`，copy `session.md` 前逐筆標記 |
| `publish` | 新 `mark_sending(folder, read_base, sent_md5, remote) -> str \| None`（回傳標記後的 base）；`refuse` 兩個分支在 `remote == sent` 時放行；`version_verdict`、`refuse_mirror`、`rebase_waiting`、`base_snapshot` 不改 |
| `cas_edit` | `session_write_lock` 多 keyword `hook=True`；上傳器傳 False，不觸發 `edit_lock_held`（否則既有 FIFO 測試會卡在上傳器） |
| `cli` | `_import_one` 的原地更新（`cli.py:1071`）改為持 `existing[0]` 的寫入鎖 `_save(upload=False)`，放鎖後 `_uploaded`；鎖逾時丟 `LockedError`（exit 4，同 `cli.py:983-984`） |

`mark_sending` 的規則：條目不是 `.update`、`read_base` 是 None、或資料夾現在的 base 不等於 `read_base` 時不動。資料夾已是較新的 B（base 相同）時照樣標記，`sent_md5` 用 A 的。標記用 `write_atomic`（這次是改寫線上條目，不能留半份）。`_upload_batch` 之後用回傳值更新 `sent_bases[ulid]`，確認段的 `rebase_waiting` 才對得上。

拿不到鎖或標記寫不進去：那一筆從本輪移除、留在 outbox、警告一行，**不送**。

### 鎖順序與相容

- 順序固定為 `upload.lock` → `edit-locks/<ulid>.lock`，一次一把，鎖內只有本機讀寫。寫入端持 session 鎖時都是 `upload=False`，不會反向取 `upload.lock`。兩邊等待都有上限（上傳器取 `lock_timeout()` 與 drive 剩餘期限的較小值），沒有死結。
- 寫入端在鎖內搬很大的 raw 超過逾時時，上傳器這一輪跳過該筆（前景 `push` 會是 exit 3），下一輪再送。
- 跨平台：沿用既有 `fcntl.flock`，不新增平台相依。
- 舊版 binary：`_parse_update` 只取 `kind`／`base_md5`（`store.py:2201-2212`），多的鍵被忽略，`version` 維持 1。舊版寫入端疊上時會丟掉 `sent_md5`、舊版上傳器不寫它：行為同今天，不更壞。

### 其他寫入路徑

| 路徑 | 同窗口 | 本設計 |
|---|---|---|
| `edit`、`continue` 寫回、`import --session` | 是（已持鎖） | 由標記涵蓋 |
| 原地 re-`import` | 是，而且**沒持鎖**（`cli.py:1071`） | 加鎖 |
| `merge`、`fork`、新匯入、`_rescue_deleted` | 否（新 ID，非 `.update`） | 不改 |
| 鏡像 push（#800） | 否（另一套 base） | 不改 |

`import --session` 的 `recheck`：`base_md5` 只有在雲端是先前未確認版本時才會改值，屆時回既有的 8（重試），不改。

## 3. 已卡住的條目

本單不做救回。停放條目沒有任何紀錄能證明雲端那版是自己送的，自動放行會是猜測。手動做法：先複製 `<state>/outbox/<ULID>/` 備份、移走、`agora pull session agora:<ULID>`、重做那次編輯（或重跑匯入）。實際出現多筆、或 `continue` 內容重做不了時另開單。

## 4. 給實作的契約

除另註明外為 unmanaged session、假 Drive、`AGORA_UPLOAD=inline`。「紅」指在 `87194d87` 上的結果。

| 編號 | 契約 | 決定性測試與轉紅 |
|---|---|---|
| C-946-1 | A 的 `session.md` 上雲後、確認前中斷，再 `edit`：exit 0，雲端有兩個 tag，outbox 空、無停放 | `AGORA_TEST_FAULT=after-session-upload` 後再 `edit`。紅：exit 7 |
| C-946-2 | 寫入端讀完 base、尚未換入時跑一輪上傳：之後送出成功，不出現 `stale-base` | 持 `session_write_lock`，把 `publish.stage_base` 包成「讀完後呼叫 `push_outbox`」，再 drain；`AGORA_EDIT_LOCK_TIMEOUT=0`。紅：B 被拒 |
| C-946-3 | session 鎖被占時，上傳器不送該筆：雲端不變、條目留著、不進 `REFUSED`、不停放 | 持鎖呼叫 `push_outbox`。紅：照樣上傳 |
| C-946-4 | copy 後、確認前中斷，標記含 `sent_md5`＝送出的 md5；之後 `stage` 繼承 `base_md5` 與 `sent_md5` | 同 C-946-1 的中斷，讀 `.update`，再不上傳地 `stage`。紅：沒有該鍵 |
| C-946-5 | A 上雲未確認、B 那一輪的 copy 失敗，之後第三版仍能送出 | alpha 帶 fault；beta 那一輪讓 `session.md` 的 copy 丟錯（替身，不加 hook）；再 `edit` gamma。紅：exit 7；改壞「不更新 `base_md5`」也紅 |
| C-946-6 | 別台在中斷後改了雲端：仍是 exit 7 `stale-base`，雲端不動 | 中斷後直接改假 Drive 的 `session.md` 再 `edit`。守門回歸（現況綠）；改壞「有 `sent_md5` 就放行」轉紅 |
| C-946-7 | managed（本機持有租約）的 C-946-1 同樣通過 | 同上加租約。紅：exit 7 |
| C-946-8 | 原地 re-`import` 在該 session 鎖被占時 exit 4，outbox 與鏡像不變 | 持鎖、改來源後 `import`，逾時 0。紅：照樣寫入 |

另外：`test_two_processes_editing_one_session_lose_nothing` 原樣保留，**不接受 exit 7**（worktree 裡未 commit 的放寬整段丟掉）。沒有 `sent_md5` 的舊標記行為不變，由既有 #880／#695 測試守。

## 5. 測試策略

契約在行程層（C-946-1、4、6、7）與函式層（C-946-2、3、5、8）驗，只用 `tests/fakes/fake_rclone.py` 與既有 fault／鎖，不加新的測試 hook、不靠時間。驗收門檻由 PM 定。

## 6. 精簡

- 估計：`src/` 約 60 行（`store` 30、`publish` 18、`cli` 8、`cas_edit` 3），測試約 140 行。
- 重用：`session_write_lock`、`_write_marker`、`write_atomic`、`park.remotes`、`_fault`。不新增指令、結束碼、狀態檔、Drive 呼叫。
- 更小的案（只在確認段加鎖，約 20 行）：不選，關不掉 §1 的第 2 條路。
- 被捨棄：上傳器遇 `stale-base` 自動 rebase／合併（會蓋掉別台的版本）；用索引或鏡像推斷「那版是我送的」（`sync` 會改寫，#880 已否決）；copy 成功後就直接改 base（copy 回報成功但沒落地時反而造出新的誤擋）。

## 7. SOLID

- S：標記格式在 `store`，「哪個雲端版本可以覆蓋」的判斷仍全在 `publish`。符合。
- O／L：`mark_update`、`session_write_lock` 只加有預設值的參數，既有呼叫端不變。符合。
- I：不新增介面類別；`update_sent` 獨立，`_parse_update` 的使用者不必改。符合。
- D：`store → cas_edit` 是新的函式內 import（`cas_edit` 本來就 import `store`），與 `store → publish` 同一種既有做法。**形式上是環**，理由：把鎖搬成葉模組要連 `EditLockTimeout` 的繼承與所有呼叫端一起改，超出本單。

## 8. 風險與未決

| 項目 | 誰決定 |
|---|---|
| 主 spec `session-sync`「unmanaged outbox 更新條目的 stale-base 守門」寫「兩者皆不等於雲端 md5 MUST 拒絕」，要加第三個放行條件 `sent_md5`，並同步 managed 的 `base` 檢查。主 spec 不在架構師可改路徑 | PM |
| 本單由「只改測試的 d」變成改寫入路徑與標記格式，層級是否維持 d | PM |
| 仍不保護：`session.md` 只傳了一半（雲端 md5 兩者皆非，照舊拒絕）；舊版 binary 混用；Drive 無 compare-and-swap | 已知限制 |
| 讀碼發現、不在本單：`stage` 與上傳器改名 `.done-` 仍可能相撞（寫入端大聲失敗，或讀到 base＝None 而不受守門） | PM 決定是否另開單 |
