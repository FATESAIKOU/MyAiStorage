# 1053：outbox status 的 pending

現況行號基底：`863c98ef`；2026-12-29。**實作前置條件：#1054 修復並合入後才實作本設計**；寫回未存成時清除 fingerprint，下一輪及收尾重新收集。下表是修復前讀碼，不是宣稱 #1054 已完成。PM 已裁定列所有 pending（含正常運行），納入 `since`、`sources.pending`、capability；status 的 `v` 維持 1。mylinuxpool-pm-w5 已確認欄位格式可以（#1053 留言 8202340108），並提醒 skip 可能導致誤報，見第 3 節。這是設計，尚未實作或實測。

## 1. 現況與界線（行號為基底）

| 點 | 現在留下什麼 |
|---|---|
| 啟動前 | start child 載入／fork 在建立 pending 前執行；失敗沒有這次的 pending，fork 路徑可能已存出 fork（`src/agora/cli.py:3275`, `:3281`, `:3314`）。建立時先鎖、寫入並 fsync `.json.tmp`，再 link 成 `.json`；在 link 前被殺只可能留下 tmp，status 不會看到；link 後可能同時有兩個名稱（`:1489`, `:1505`, `:1519`, `:1529`, `:1542`）。agent 還沒啟動的建立錯誤不保證有可復原工作。 |
| 正常執行、被殺 | pending 的原始 record 有 `started_at`、agent、工作目錄、來源等（`:3290`, `:3301`）；鎖隨 agent 和 round child 繼承（`:3340`, `:3401`; `src/agora/continue_shell.py:75`）。父行程 SIGKILL 無法自己記錄死亡或失敗；孩子存活期間仍持鎖，全部結束後鎖釋放，檔案留下。 |
| 讀取／匯出錯誤 | `_collect_new` 的 fingerprint 無法 stat 時先降級為重新匯出（`:1728`）；collect 例外清 fingerprint 並重拋（`:2498`, `:2513`）。定期 child 捕獲例外，僅把原文傳父行程（`src/agora/round_child.py:53`, `:63`）；pending 原始檔不記失敗。 |
| 定期 child 死亡、壞回覆、逾時 | timeout 回收行程組並丟 `RoundChildDead`，非零與壞 JSON 同類（`src/agora/continue_shell.py:81`, `:89`, `:92`）；父行程修復被子行程移名後的路徑、加記憶體計數並記 continue.log（`src/agora/cli.py:2525`, `:2587`）。若 log 開啟或寫入失敗只加記憶體數（`:2594`）；父被殺時數字消失。子行程可能在死前已 staging，不能假定未寫入。 |
| 定期未能決定目標／取鎖 | `_keep_pending`、`_collided` 留檔，原因在 child 的記憶體與 log；periodic 寫鎖逾時只是跳過（`:2037`, `:2052`, `:2062`, `:2104`, `:2132`）。child 的 protocol 未回傳 `pending_kept`（`src/agora/round_child.py:68`），父的 `saved is None` 可當成沒新內容，不能拿現有 `run.failures` 當這項功能的連續失敗計數。現有計數也把上傳失敗算入，且不在成功時歸零（`src/agora/cli.py:2571`）。 |
| 成功 staging、上傳失敗 | `_save` 放入 outbox，再 `_uploaded`；`last_md5` 在返回後更新（`:2178`, `:2185`, `:2423`）。定期未上傳會計數、記 log（`:2582`）；outbox 的上傳失敗／backoff 是另外的紀錄，不等於前段寫回失敗（`src/agora/outbox_status.py:115`, `:239`; `src/agora/backoff.py:392`, `:445`）。pending 持續存在直至收尾，因此與 entries 可以同時存在。 |
| 收尾、補存 | `_final_write` collect、等待、`_write_one`（`src/agora/cli.py:2866`）；拋錯或 `pending_kept` 還原名稱並留檔，成功或認為沒有新內容時刪檔、盡力刪 continue-state，之後釋鎖（`:3450`–`:3474`）。`recover_pending` 鎖住無主檔後做相同收尾；例外／RemoteStop／kept 保留，成功刪除（`:2931`–`:2996`）。原有 continue-state 保存 written／target、為版本安全所必需，不是失敗計數（`src/agora/store.py:6157`, `:6182`; `src/agora/cli.py:2225`）；它可能尚未建立，也可能先於 staging 留下，不能據其存在判定成功。壞 pending 被 recovery 移到 `.bad`（`src/agora/cli.py:2952`）。 |

基底有 #1054 的已重現 bug：匯出成功後寫回沒存成仍保留 fingerprint，收尾可能跳過而刪 pending、遺失未存內容；本設計依賴 #1054 先修復。啟動前的失敗、SIGKILL 前剛發生但來不及寫紀錄的失敗、只留下 tmp 的 crash，都沒有可靠失敗時間；本設計不聲稱補回這些資訊。正常 continue 的 pending 代表接續工作尚未收尾，即使上一輪已存且目前沒有新字；不是精確的未儲存內容偵測器。

## 2. 對外契約

`agora outbox status --json` 保留原有物件、鍵次序與值，在 `sources` 的原有鍵之後加入 `pending`，在頂層原有鍵之後加入 `pending`。原 `v: 1`。固定時間、相同來源下，刪除這兩個新增鍵再序列化，原 JSON 位元組與現行一致；非 JSON 指令沿用原 snapshot 路徑，不掃描 pending 或探其鎖；正常文字輸出與 stderr／exit 不變。能力加 `cli.outbox_status_pending: true`，`capabilities.version` 由 22 升 23（以實作時最新版本遞增）；`schema_version` 不變。

```json
{"sources":{"pending":"ok"},"pending":[{"id":"agora:01ARZ3NDEKTSV4RRFFQ69G5FAV","live":true,"since":"2026-01-01T00:00:00Z","failing_since":null,"failures":0,"error_kind":null}]}
```

範例只展示新增欄位；既有欄位仍完整輸出。

- 一筆是 `pending/*.json` 中一個有效的持久 record，以目前檔名的 ULID 輸出 `agora:<ULID>`（移名後為新名稱，內容 `agora_id` 可是舊值）。依 id ASCII 遞增。移名透過先 link 再 unlink（`src/agora/cli.py:1575`），掃到同一 device/inode 的兩個名稱時只列一筆，以仍存在的字典序最小名稱為準；輸出前重查名稱是否仍指向該 inode，消失或替換則略過，下一輪重讀。
- 所有有效記錄都列，包括正常運行、從未失敗、之前一版已在 entries 的工作；entries 是已 staging 的版本，pending 是尚未收尾的工作，兩者不互斥，不能用 id 去重。成功定期寫回不刪 pending；最終成功收尾／成功補存後才消失。正常關閉時檔案已刪再釋鎖，所以不會由正常次序產生持久 `live:false`；快照跨越刪除／釋鎖或異常則可能短暫看見，呼叫者應按時間門檻判斷。
- `id` 為非 null、嚴格 ULID 格式字串；`live` 為 boolean 或 null。`since` 為有效 `started_at` 的 UTC `YYYY-MM-DDTHH:MM:SSZ` 字串；舊檔缺失或時間無效時用 pending 檔 mtime 轉 UTC，無法轉換為 null。這是開始時間的近似替代，並非失敗時間。`failing_since` 同格式或 null；`failures` 非負整數，是自上次正常完成的寫回嘗試以來實際失敗的次數，skip 不加；不代表經過幾個定期間隔。正常完成包括符合第 3 節條件的 collect-none 與 fingerprint skip，不保證對話內容已儲存。`error_kind` 固定代號或 null。未記到失敗或舊檔：null、0、null；這表示未知／未觀測，不證明沒有失敗。時間受本機時鐘調整影響。
- `sources.pending` 為 `ok` 或 `unreadable`。目錄不存在視為空且 `ok`；無法列目錄、任何候選檔無法讀／JSON 壞／必要 id 或紀錄型別無效／診斷檔壞或不可讀，回 `unreadable`；有效筆仍可列，不輸出錯誤原文，不隔離、不修復。掃描中檔案消失或改名屬正常競態，略過該筆並在下一輪重讀；無法判斷是否仍為同一檔時標 unreadable。診斷檔不存在是正常舊格式；診斷檔不合格時該筆失敗欄位回 null、0、null 並標 unreadable。上傳 sources 與 entries 原樣獨立。
- 驗收依 PM 裁定改為「既有欄位不變；沒有 pending 時清單是空的」。正常對話在進行時即使沒有失敗，清單也非空。只加欄位的舊 sidecar 可忽略；需以 capability 辨認舊版而非將缺欄當作空清單。

## 3. 活性與落檔

對每筆候選檔 open 後以 `flock(LOCK_EX | LOCK_NB)` 探測，若被占用即 `live: true`；取得時立即 `LOCK_UN`，再讀取內容，為 `false`；open、flock 或 unlock 發生非「鎖被占」錯誤回 `null`。不阻塞、不建立或更改檔案，close 確保釋放。只信認是鎖競爭的 errno，其他錯誤不誤判成有持有人。探測的是原 inode；以 fd stat 和輸出前 path stat 比對，不同或消失就略過，避免把舊 inode 的結果套到新檔。這是瞬時快照，探測後狀態仍可改變。Linux 和 macOS 共用此路徑，不依賴 `/proc/locks`；原 outbox uploader probe 不變。

這個探測不會從已持鎖的寫回者奪鎖；父死而 agent／round child 繼承的鎖仍持有時應是 true。代價是原本無主時，status 取鎖與立即釋鎖之間可能撞上其他非阻塞探測：`recover_pending` 因 `BlockingIOError` 跳過，待下一次指令再補存（`src/agora/cli.py:2938`–`:2946`）；`store.continuing` 可能誤判忙、令新 `continue` 該次以 locked 拒絕（`src/agora/store.py:5182`–`:5198`; `src/agora/cli.py:3249`–`:3256`），也可能令其他讀此狀態的操作暫時跳過。status 只持鎖做一次系統呼叫後立即釋放，已執行的寫回不受影響；這個短暫、可重試的誤判依 PM 修訂指示接受。進程在持鎖瞬間被暫停或殺死時，時間不保證有界；OS 在 fd 關閉／行程退出時釋鎖。

失敗資訊獨立於鎖住的 pending inode，避免 atomic replace 換掉鎖或影響版本安全用 continue-state。`<state>/pending-observations/<continue_id>.json` 只接受嚴格 ULID `continue_id`，防路徑注入；沒有或不合法的舊 record 不記失敗，仍列 pending，失敗欄位為 null、0、null。不另做 legacy key。診斷檔只含版本及 failure 欄位，不含路徑或原文，臨時檔加原子 replace；parent／持鎖的 recovery 是唯一寫者，child 只回分類。父在 `_repair_pending` 後記 child death／timeout；收尾及 recovery 的 caller 也按結果盡力記錄。診斷操作任何例外不改寫回結果、重試、日誌、原例外或結束碼。成功 staging 或正常無新內容時先盡力清除診斷；成功刪 pending 後再盡力清除一次，孤兒不列。寫檔失敗或行程突然死亡可能漏記／留舊值；舊版不認得診斷檔，接手後無法清舊值。

`failures` 是連續未解決期間的實際失敗次數，第一次記 UTC，後續加一並更新 kind；只有上傳失敗不算。實際 staging 成功清除（即使上傳失敗）；定期寫鎖忙是既有 skip，不加亦不清。下列兩種 `saved=None` 需要結合本輪結果判斷，不能以 `saved=None` 本身判定：

1. **fingerprint skip 或 collect 已執行但回 None**：當本輪後續目標處理正常、目標未改變且不是新目標，沒有 kept、寫鎖忙或例外時，清除失敗。兩者都表示最近一次寫回嘗試正常結束，**不宣稱內容已存**。collect-none 也會留下 fingerprint，下一輪可能命中 skip，所以兩者採同一規則；任何後續處理失敗、目標改變或是新目標都不能憑此清除。#1054 會在定期 collect／write 例外、kept、碰撞或寫鎖忙清除 fingerprint，要求下一輪重試；child 死亡／壞回覆也由父清除。持有 fingerprint 並非已存證明（尤其 collect-none）；診斷寫入本身失敗也可能留下舊紀錄。
2. **digest 相等 skip**：`_write_one` 的 `md5 == run.last_md5 and not is_new and not moved_here`（`:2124`–`:2131`）證明同一目標的 raw 與最後成功 staging 的版本或載入基底相同，清失敗。兩處相同的 digest 分支都標記（含碰撞後重試 `:2159`–`:2162`）。

Claude、agy、opencode 的 collect-none 是匯出後的 `message_count <= before_count`，不是和上次儲存的內容或 cursor 做逐字比較（`src/agora/agents/claude.py:965`–`:973`; `src/agora/agents/agy.py:318`–`:336`; `src/agora/agents/opencode.py:1632`–`:1646`）。訊息數大於基準時會返回匯出，未超過時可能是沒有新增，也可能是刪減或等量改寫；因此不能保證 None 的內容與已存版本相同，這是既有行為的限制。cursor 在 outbox swap 後才寫入（`src/agora/store.py:1551`–`:1564`），不改變 None 的判斷。本設計只觀察既有行為，不修復它。

為不改寫回控制流，`_Run` 用 `observation_phase` 記錄 collect 或 write 階段的例外分類，用 `observation_result` 記錄本輪結果；不另記 fingerprint skip／collect-none／exported 的 transient 原因。`_write_one` 在 exported 為 None 且目標不變的正常出口、原有 digest 相等及 staging 成功分支標記 `clear`，在 kept／lock skip 分別標記結果；它們不影響現有 tuple、日誌及 retry。`round_child.run_round` 額外回傳固定小型 outcome，父按完整 outcome 而非單憑 `saved is None` 更新診斷。無新內容的清除須在後續目標處理完畢並確認條件後才標記；例外、kept、寫鎖忙、目標改變或新目標不因無新內容而清除。已 staging 後上傳階段才拋例外，仍按 staging 成功清除前段失敗。保留原 protocol 欄位，新增 outcome 必須正確驗證；損壞答覆沿用原 child failure 行為。最終乾淨收尾刪 pending，自然不再列。

固定 `error_kind`：`timeout`（round child communicate timeout；必須用 typed reason 而不是解析訊息），`child_died`（非零、無效／缺欄 payload、啟動子行程失敗），`export_failed`（collect／agent 匯出或讀取階段的例外，無法可靠分辨讀檔與匯出時一律此類），`target_unavailable`（目標／版本不明、碰撞、最後寫鎖逾時而 kept），`write_failed`（staging／其他寫入階段例外，包括 strict Drive 確認例外），`other`（無法可靠歸類）。不輸出 exception、訊息、路徑、內容；上傳問題維持 entries 原機制。為免變動原行為，不依文字推斷 exception 種類，也不將 periodic 的 lock skip 改成錯誤。

## 4. 契約與測試（每項含會轉紅的改壞方式）

所有測試置於 repo tests、`import _guard`、依 conftest 隔離，假的 Drive 與 agent；不跑真庫。以下為實作 PR 的必要測試，不是本設計已驗證結果。

- C-1053-1：模擬 collect 讀檔／匯出失敗、staging 前錯誤、明確 kept，驗 JSON 的時間、分類、連續數及既有退出／重試；把錯誤只記 log 或不分類會轉紅。
- C-1053-2：隔離子行程造成 round child 非零、逾時與壞 payload，父寫紀錄，再殺父／孩子釋鎖查 pending；把紀錄交給已死 child 或把 timeout 分類成其他會轉紅。
- C-1053-3：先成功 periodic staging，pending 與 entries 都列；最後成功／無新內容正常收尾及 recovery 成功後不列；把定期成功立即刪 pending 或最終成功漏刪會轉紅。
- C-1053-4：固定時間與來源，比較舊 JSON 的序列化位元組和新結果移除兩個新增鍵後的位元組，無 pending 時是空清單；文字／stderr／exit 原樣；改舊欄或排序會轉紅。
- C-1053-5：在 record、exception 與路徑放測試用私人字樣，檢查新增 JSON 與來源錯誤不含其內容；把 err／路徑直印會轉紅。既有 entries 欄位不擴張此單範圍。
- C-1053-6：同樣的假 agent／Drive 注入成功、失敗、跳過與重試，比對本單前後寫回次數、staging 結果、回傳碼、日誌及 retry；強迫診斷寫／清除失敗也相同。令診斷例外上拋或修改重試會轉紅。
- C-1053-7：持鎖 agent／child、釋鎖、探鎖錯誤及改名競態；父取鎖後把 fd 傳子行程，再殺父，確認子仍持鎖時 live 為 true、子結束後 false；同時驗證 status 探測不打斷持鎖中的寫回、無主時短暫持鎖可能使 recovery 跳過或 continue 拒絕一次；依 `/proc/locks` 判 false 或錯誤當 false 會轉紅。
- C-1053-8：以 #1054 合入後為基底，用真 round child 驗證失敗後 fingerprint 清除且下輪重新 collect；成功 staging、digest 相等、目標未變且不是新目標的 collect-none 與 fingerprint skip 各清失敗，skip 不加次數。特別測「失敗 → collect-none 正常結束當輪即清 → 同 fingerprint skip 仍為清」，以及 collect-none／skip 之後 kept、例外、寫鎖忙、目標改變或新目標時不因無新內容而清；上傳失敗不算前段失敗，寫鎖忙不清。拿掉 #1054 的清 fingerprint、把正常 collect-none 改為不清、在目標不合條件時清除、或漏清正常 skip，對應測試都會轉紅。
- C-1053-9：舊格式、舊版讀新記錄、缺 continue_id 不寫診斷且狀態預設、缺時間 fallback、格式壞／不可讀、消失／改名、硬連結去重與孤兒診斷；把壞檔默認空且 source ok、把孤兒列入或按原內容 id 顯示會轉紅。
- C-1053-10：capability true、版本遞增、v 仍為 1；大量本機 pending 的測試確認沒有網路及逐筆阻塞等鎖；取消能力或探測改成阻塞會轉紅。30 秒門檻還需在目標系統以代表性規模量測，不能由複雜度保證。

## 5. 取捨與交付

#1054 合入並驗證其不變式後，一個實作 PR：先加觀測模組與分類 protocol，再接 periodic／final／recovery 和 JSON、capability，最後以上契約測試；不改主 spec 與其他指令行為。捨棄覆寫 pending（會換 inode 破鎖）、使用 `continue-state`（安全關鍵，原子寫失敗會影響寫回）、`/proc/locks`（父死子持鎖時可漏列，macOS 不適用）、讀 log 推測（含私人字串且不可靠）、依 entries 排除（舊版與新內容可能並存）。與本單無關：link 前 crash 無可見 pending、只留下的 tmp、舊版接手診斷過期；只列限制，不在本單改寫回。
