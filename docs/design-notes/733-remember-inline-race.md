# #733：先完成本機副本，再交付 outbox

狀態：設計提案，待 PM 審查；僅讀碼，未連真 Drive。建議選 (b)，一個實作 PR。

## 現況與交錯

`cmd_edit` 預同步、抓 raw，取得該 session 的 `session_write_lock` 後重讀最新內容、檢查 CAS，再呼叫 `_save(upload=False)`：`stage` 把完整 `.tmp-<ULID>` 換成 `outbox/<ULID>`，接著 `remember` 從該路徑複製 session、raw 至 mirror 並更新 index；放開寫鎖後才 `_uploaded`。`cache.push` 和 `background.run` 使用共同 `upload.lock`；後者在 `AGORA_UPLOAD=inline` 時由呼叫行程同步執行，非阻塞取鎖，失敗就交給現有持鎖者。此鎖不保護上述 `stage`／`remember`。

具體交錯：A 完成自己的 edit，釋放 session 寫鎖並進入 inline uploader，持 `upload.lock`；B 取得 session 寫鎖，`stage` 發布 B 的完整 outbox，尚未執行 `remember`。A 掃到 B，raw 批次成功後送 session.md，遠端列表確認 session 和各段 md5，再將目前 outbox rename 為 `.done-<ULID>`、比對送出快照，符合後刪除 `.done-`。B 的 `copy_atomic(outbox/<ULID>/session.md, mirror/...)` 開啟來源時已不存在，拋 `FileNotFoundError`；rename 到 `.done-` 當下即可觸發，不必等刪除。Drive 已有 B，mirror／index 仍是舊版。兩個 edit 的寫鎖不阻擋 A 的 uploader；A 也可能是獨立的背景上傳者。

`tests/unit/test_conformance_730.py` 的 fake rclone、隔離 state 和 inline 模式下，兩子行程 ready 後共同開閘並行 edit；這只保證同時起跑，不保證上述交錯，約 1/10 命中。`_race` 用 `is_remember_race` 容忍 exit 1/2 且 stderr 有 FileNotFoundError 和 `/outbox/`；一般 edit 與 CAS 測試在命中時跳過 mirror／index 斷言，舊新版本並行測試也容忍新版發生此錯。CAS 一勝一敗另有 exit 6；0／3 分別是成功／留待上傳。

## 選項與建議

- (a) 用鎖保護發布到 remember：只在 `remember` 取得 `upload.lock` 已太晚，發布後、取鎖前仍能被清除；必須在發布前取鎖，並涵蓋 mirror 完成。不得持鎖呼叫 inline uploader：它另開同一 flock，非阻塞時會以為已有上傳者，若改阻塞則自鎖死；`_rescue_deleted` 已在 uploader 持鎖下呼叫 `stage`／`remember`，再次取鎖亦有同樣問題。需明確鎖順序與持鎖者介面。等網路鎖也會使 edit 的 session 鎖等待遠端；#777 的 push 等鎖受同一 deadline 約束，不能讓新增等待繞過期限或無限等。現有 `_staging_lock` 是下載快取鎖，uploader 清 outbox 不持有它，單用無效；新增 outbox 鎖須涵蓋發布、claim、清理及 rescue，定鎖序、短臨界區且不能跨遠端呼叫。#695 base 必須在 mirror 更新前取得，lease/base 驗證仍在 publish，不可因本機鎖跳過。
- (b) **建議**：在 `stage` 建好、fsync 的私有完整 `.tmp-` 上，以明確 ULID 先完成 mirror 和 index，再原子發布 outbox；保留 `stage_base` 在 mirror 改變之前，update marker 與 raw manifest 隨同版本發布，cursor 仍在發布後寫。讓正常寫入、rescue 共用這條路徑，移除 `_save`／rescue 發布後對可消失路徑的 remember。上傳者只掃正式項，不能送出本次新版本直到本機副本就緒；遠端 M4（整批 raw 成功才送 session）及 H1（遠端 md5 和實際送出快照確認，claim 後比對現有版本才清）完全不變，lease、L7、rebase 也不變。不得把本機 mirror 成功當成遠端確認。
- (c) 捕捉 FileNotFoundError 後假定已送出或從 Drive 補：缺檔也可能是 swap、損壞、刪除或尚未確認，直接成功會掩蓋真錯；遠端查詢可能離線、看到舊版或另一版本，且不能在無版本證據時修復本機。故不選。

(b) 的發布順序必須處理失敗及並行，不能只把現有 `remember` 呼叫搬上去：mirror 先寫但發布失敗／中斷時，不得把未排隊的編輯當成功或讓後續讀取誤以為已提交；需保留可恢復的完整版本與明確復原規則，包含 #640 `.old-`＋`.tmp-`、沒有舊 outbox 的初次寫入及 index 失敗。確保完成版本不會被下一次 `stage` 的清理丟棄；可用獨立持久的待發布標記與復原，或等價的原子提交設計，但必須先固定其辨識、恢復及衝突規則。舊 outbox 仍可被 uploader 處理，不能讓舊版 sync／`_index_outbox` 在新 mirror 寫完後覆蓋它；需與所有 mirror 寫入者協調版本順序，或以版本驗證及重試確保最終新版本勝出，不能依賴 edit 寫鎖保護未持該鎖的 sync。raw／header 的一致性及清理也需納入。成功發布並排空後，這次競態的 Drive 已更新但 mirror 落後同時消除；不宣稱跨機其他寫入、舊版程式或一般 I/O 故障都不會造成落後。

## 可測契約

使用隔離 fixture 和 fake rclone，以行程間事件／測試 hook 精準控制交錯；timeout 只防測試卡死，不作交錯判斷。

- C-1：在 B 完成私有版本但尚未發布時暫停，A inline uploader 完成一輪；A 不得取得 B 版本。放行 B 完成發布再排空；兩命令為 0／3，Drive、mirror、index 都含兩次 edit，outbox 空。對現況於 `stage` 發布後、`remember` 前停 B，強制 A 確認並 claim／清理，B 必然失敗，作紅測試。
- C-2：暫停舊版本的 sync／`_index_outbox`，讓 B 完成新 mirror 與發布後才放行；排空後 mirror、index、Drive 均為新版本，raw 對應 header，舊副本不能最後覆蓋。再測 uploader 處理舊 outbox 與 B 發布交錯，新版本不得被清除。
- C-3：在 mirror 完成後、發布前，以及 swap 的各 rename 前後注入中斷／失敗；下次復原可辨識並保留完整新版本、舊版本和既有 update/base 語意，不把未排隊版本回報成功；新版本最終可排隊並上傳。覆蓋原無 outbox、已有 outbox、#640 殘骸；注入真實 I/O 錯誤須報錯，不吞缺檔。
- C-4：fake Drive 強制 raw 失敗，斷言該批 session 未送；再讓遠端 md5 不符或確認失敗，版本留 outbox；讓確認期間新版本到達，舊版確認只能清自己的快照，新版留待送。驗 lease 拒絕、base/rebase 與 L7 保持原行為。
- C-5：測救援在已持 upload lock 下完成且不重入死結；正常 inline 與 push 同時執行可完成，push 的 #777 deadline 和等鎖行為不變。用事件控制，不靠睡眠。
- C-6：移除 `is_remember_race` 及所有新版容忍和 mirror/index 的條件跳過；一般雙 edit、CAS 一勝一敗分別強制驗 Drive、本機及 index。舊版程式仍可能自身失敗或丟更新，舊新並行測試只保留對舊版的既有容忍，不把新版錯誤當可接受。

## 實作範圍與決定

預計修改 `src/agora/store.py`（發布、復原、mirror 協調及 rescue）、`src/agora/cli.py`（保存接線），視選定協調機制再調 `cas_edit.py`；測試以 `tests/unit/test_conformance_730.py`、現有 stage／upload／sync／lease 測試及必要的新隔離測試為主。預期不改 CLI、環境變數、退出碼、公開 Python 介面或 outbox 對外格式；若持久復原標記需要新內部格式，須明定舊版共存及清理。更新 `docs/design.md` 的本機寫入／復原說明及適用的 `openspec/specs/` 規格，實作者先確認現有文件位置；不需變更使用者操作說明，除非實作引入可見行為。

請 PM 決定是否採 (b) 並接受把發布中斷復原與 mirror 並行保護納入同一 PR；建議採納，先由實作者提出具體持久標記／鎖序或等價協定供審查，再按 C-1～C-6 驗證。若無法在單 PR 明確保證復原和版本次序，先退回補設計，勿以單純調換兩行當完成。
