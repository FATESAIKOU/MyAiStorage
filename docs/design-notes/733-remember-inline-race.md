# #733：發布前從私有暫存建立本機副本

狀態：PM 已裁定縮成一個 d、單一實作 PR；待審查具體失敗處理。僅讀碼，未連真 Drive。

## 問題與範圍

`_save` 目前先 `stage` 再從正式 outbox `remember`（`src/agora/cli.py:295`）；另一個 inline uploader 可在兩者之間 claim 並刪除該目錄（`src/agora/store.py:3187`、`:3224`），令 edit 對來源開檔時發生 `FileNotFoundError`。session 寫鎖不涵蓋 uploader。

本單在 `stage` 讀取 `stage_base`（`:1323`）後，完整建好並 fsync 私有 `.tmp-<ULID>`（`:1382`～`:1387`），在 swap 前以明確 ULID 從 tmp 執行 `remember`，然後才發布 `outbox/<ULID>`；移除 `_save` 和 `_rescue_deleted`（`:3304`）的發布後 remember。update/base 與 raw manifest 仍隨版本發布，cursor 仍在 swap 後寫。上傳者不掃普通 tmp；M4 的 raw 先於 session、H1 的確認及 claim 比對、lease、L7 和 rebase 都不改，也不把 mirror 完成視為遠端確認。

## 失敗與中斷

**行程內例外。** 在 remember 前保留該 ULID 原 mirror 目錄的完整快照（包含 session、所有 raw 及原本不存在的狀態）與 index 該筆及其衍生搜尋資料的原狀；不要讓 remember 清除唯一的舊 raw。對這條路徑使用嚴格 index 寫入：現有 `remember` 在 `sqlite3.Error` 時只留 pending marker 並繼續（`:1735`～`:1745`），此處必須改成傳出錯誤，並保存／還原既有 pending marker 狀態。index 更新使用 SQLite transaction；失敗 rollback，若已提交則在補償 transaction 還原原 row 和搜尋資料。mirror 在同一檔案系統先把新目錄 rename 讓位，再以 rename 把快照放回；原本不存在則移除新目錄。每次 rename 各自原子，但兩次之間目錄可能暫時不存在，不能宣稱整次切換原子。swap 第二次 rename 失敗時先依現有 `stage` 的 `.old-` 回復（`:1411`～`:1427`），再還原 mirror／index；第一次 rename 或 index 失敗也走同一回滾。任何這些例外都向 edit 報錯，不能回報成功。

單一 rename 和 SQLite transaction 各自原子，**mirror 與 SQLite 跨系統不是一個原子交易**；回滾期間讀者可能看到中間狀態。快照及還原不得覆蓋其他寫入者的新版本：還原前比對本次寫入的身分／內容，發現已被改寫就保留快照、明確報復原失敗，不假稱回滾成功；回滾 I/O 本身失敗亦明確報錯並保留證據。測試正常可寫磁碟上的完整回滾，以及這些例外；不宣稱在持續 I/O 故障時一定能完成補償。

**SIGKILL／斷電：現有路徑的結論。** 這是讀碼推論，尚未做 crash 實測；fsync 不能把 mirror、index 和 outbox 變成跨目錄原子交易。

- `recover_pending` 僅掃 `paths.pending/*.json` 的 continue 記錄（`src/agora/cli.py:2444`、`:2471`～`:2478`），不復原 stage tmp。只有舊正式 outbox 已移到 `.old-`、完整 tmp 存在且正式項不存在才是 F1（`store.py:1592`～`:1609`）：`waiting_ulids` 保護它，`_index_outbox` 會索引 tmp（`:1685`～`:1693`、`:1787`～`:1801`）；下次同 ULID 的 `stage` 才完成 swap（`:1329`～`:1333`、`:1612`～`:1629`）。一般上傳掃描不直接發布 F1。
- 若中斷在第一次 rename **之前**：舊正式 outbox 仍在，或初次寫入沒有舊項，單獨 tmp 不是 F1；下次 `stage` 會刪 tmp（`:1332`～`:1334`）。有舊 outbox 時，下次成功 sync 的 `_index_outbox` 可用舊版本覆蓋新 mirror/index；uploader 也可能先送舊版本。無 outbox 時，不會因 mirror 較新而自動入列上傳：`_local_ahead` 看的是本輪 index 變化和 waiting，而不是比較 mirror 與 Drive（`:3910`～`:3920`）。若新 index 已提交，且 Drive 是舊版，sync 可下載舊版覆蓋 mirror 並更新 index（`:3967`～`:3968`、`:4006`、`:4043`～`:4050`、`:4059`～`:4086`）。若 index 尚未更新且其 md5 恰等於 Drive，`:4006`～`:4010` 可能跳過下載，留下新 mirror／舊 index／舊 Drive 的靜默不一致；離線或 throttle 也可能保留暫態（`:3954`～`:3978`）。因此不能把這個 crash 一概描述成無害覆蓋。

**本單最小補救。** 在 tmp fsync 後、任何 mirror/index 寫入前，在 tmp 寫入並 fsync 一個內部「remember 已開始、發布結果未明」標記，再 fsync tmp；標記隨 tmp 移入正式 outbox，成功發布並 fsync outbox 後清除。下次 sync（包括 throttle／offline 返回前）及同 ULID 的下一次 stage 清 tmp 前，檢查含標記的 tmp，持有或非阻塞探測既有 session 寫鎖，以免把仍在進行的 stage 當 crash；發現無持鎖者時保留 tmp，明確警告該 ULID 的本機狀態未確認、編輯可能未保存，禁止該 ULID 的後續 stage 清理並報錯，指引用戶核對內容後重做。F1 仍依 #640 規則辨識，不刪證據；帶標記的正式 outbox 表示可能已發布，不能僅憑標記刪除或重送。此標記只提供可見警告與保留證據，不自動判斷或完成發布；必須說明可操作的人工解除方式，且不刪除既有 outbox。已啟動的並行 sync／`_index_outbox` 仍可能覆蓋 mirror；本單不保證所有寫入者的版本次序。crash 發生前命令尚未回報成功，該次編輯可能需使用者核對後重做；這個有限制的結果可接受，但不能靜默宣稱成功。斷電下依賴檔案系統落實 fsync 語意，需測標記順序；不宣稱測試能模擬所有硬體斷電。

## 可測契約

使用隔離 fixture、fake rclone 和事件／hook；timeout 只防卡住，不用牆鐘決定交錯。

- C-1：控制舊實作於發布後、remember 前暫停，令 inline uploader 確認並清掉 outbox，重現 `FileNotFoundError`；新實作在私有 tmp 上完成 remember 後才發布，即使發布後立即清掉，edit 不再因此缺檔，排空後 Drive、mirror、index 含編輯。
- C-2：分別注入 index 失敗及兩次 swap rename 失敗，涵蓋已有與沒有舊 outbox；斷言報錯、舊 outbox 保留、mirror 含所有原 raw、index／搜尋及 pending marker 恢復原狀，不留下成功回報。另注入還原失敗，斷言明確報錯且保留快照。
- C-3：在標記持久化後、remember 前及 mirror／index 寫入後、第一次 rename 前以子行程 kill；下次 sync 和 stage 分別警告、保留 tmp，不靜默刪除；涵蓋舊 outbox 有／無、index 尚未／已提交。另測 F1 在兩次 rename 間中斷，維持 #640 的辨識與保留。斷電物理持久性未驗。
- C-4：移除 `is_remember_race` 和對新版錯誤的容忍／mirror、index 條件跳過；雙 edit、CAS 與舊新版本並行測試驗新版結果，舊版自身既有容忍可保留。既有 M4、H1、lease／rebase／L7 和 rescue 測試繼續通過。

## 檔案與後續

實作預計涉及 `src/agora/store.py`、`src/agora/cli.py`、`tests/unit/test_conformance_730.py` 及現有 stage／sync 隔離測試；必要時更新本機復原的使用者說明。此設計不要求主 spec 同步或額外 PR。

持久待發布標記加完整自動復原協定，以及 sync／`_index_outbox` 的版本協調均不在本單；**重開條件：實際觀察到上述 (ii) 中斷造成不一致**。目前保守標記是偵測／告警，不是完整待發布協定。

PM 待決：接受未回報成功的中斷編輯可能需要人工核對重做、及並行 sync 的版本次序限制；確認標記的警告文字與人工解除方式足夠可操作。若這個限制不可接受，應另開後續工單，不擴張本 d 的交付。
