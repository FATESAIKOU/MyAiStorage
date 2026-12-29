# 1053：outbox status 的 pending

設計基底：`863c98ef`；2026-12-29。PM 已裁定列所有 pending（含正常運行），納入 `since`、`sources.pending`、capability；status 的 `v` 維持 1。mylinuxpool-pm-w5 已確認欄位格式可以（#1053 留言 8202340108），並提醒 skip 可能導致誤報，見第 3 節。這是設計，尚未實作或實測。

## 1. 現況與界線（行號為基底）

| 點 | 現在留下什麼 |
|---|---|
| 啟動前 | start child 載入／fork 在建立 pending 前執行；失敗沒有這次的 pending，fork 路徑可能已存出 fork（`src/agora/cli.py:3275`, `:3281`, `:3314`）。建立時先鎖、寫入並 fsync `.json.tmp`，再 link 成 `.json`；在 link 前被殺只可能留下 tmp，status 不會看到；link 後可能同時有兩個名稱（`:1489`, `:1505`, `:1519`, `:1529`, `:1542`）。agent 還沒啟動的建立錯誤不保證有可復原工作。 |
| 正常執行、被殺 | pending 的原始 record 有 `started_at`、agent、工作目錄、來源等（`:3290`, `:3301`）；鎖隨 agent 和 round child 繼承（`:3340`, `:3401`; `src/agora/continue_shell.py:75`）。父行程 SIGKILL 無法自己記錄死亡或失敗；孩子存活期間仍持鎖，全部結束後鎖釋放，檔案留下。 |
| 讀取／匯出錯誤 | `_collect_new` 的 fingerprint 無法 stat 時先降級為重新匯出（`:1728`）；collect 例外清 fingerprint 並重拋（`:2498`, `:2513`）。定期 child 捕獲例外，僅把原文傳父行程（`src/agora/round_child.py:53`, `:63`）；pending 原始檔不記失敗。 |
| 定期 child 死亡、壞回覆、逾時 | timeout 回收行程組並丟 `RoundChildDead`，非零與壞 JSON 同類（`src/agora/continue_shell.py:81`, `:89`, `:92`）；父行程修復被子行程移名後的路徑、加記憶體計數並記 continue.log（`src/agora/cli.py:2525`, `:2587`）。若 log 開啟或寫入失敗只加記憶體數（`:2594`）；父被殺時數字消失。子行程可能在死前已 staging，不能假定未寫入。 |
| 定期未能決定目標／取鎖 | `_keep_pending`、`_collided` 留檔，原因在 child 的記憶體與 log；periodic 寫鎖逾時只是跳過（`:2037`, `:2052`, `:2062`, `:2104`, `:2132`）。child 的 protocol 未回傳 `pending_kept`（`src/agora/round_child.py:68`），父的 `saved is None` 可當成沒新內容，不能拿現有 `run.failures` 當這項功能的連續失敗計數。現有計數也把上傳失敗算入，且不在成功時歸零（`src/agora/cli.py:2571`）。 |
| 成功 staging、上傳失敗 | `_save` 放入 outbox，再 `_uploaded`；`last_md5` 在返回後更新（`:2178`, `:2185`, `:2423`）。定期未上傳會計數、記 log（`:2582`）；outbox 的上傳失敗／backoff 是另外的紀錄，不等於前段寫回失敗（`src/agora/outbox_status.py:115`, `:239`; `src/agora/backoff.py:392`, `:445`）。pending 持續存在直至收尾，因此與 entries 可以同時存在。 |
| 收尾、補存 | `_final_write` collect、等待、`_write_one`（`src/agora/cli.py:2866`）；拋錯或 `pending_kept` 還原名稱並留檔，成功或確認沒有新內容時刪檔、盡力刪 continue-state，之後釋鎖（`:3450`–`:3474`）。`recover_pending` 鎖住無主檔後做相同收尾；例外／RemoteStop／kept 保留，成功刪除（`:2931`–`:2996`）。原有 continue-state 保存 written／target、為版本安全所必需，不是失敗計數（`src/agora/store.py:6157`, `:6182`; `src/agora/cli.py:2225`）；它可能尚未建立，也可能先於 staging 留下，不能據其存在判定成功。壞 pending 被 recovery 移到 `.bad`（`src/agora/cli.py:2952`）。 |

啟動前的失敗、SIGKILL 前剛發生但來不及寫紀錄的失敗、只留下 tmp 的 crash，都沒有可靠失敗時間；本設計不聲稱補回這些資訊。正常 continue 的 pending 代表接續工作尚未收尾，即使上一輪已存且目前沒有新字；不是精確的未儲存內容偵測器。

## 2. 對外契約

`agora outbox status --json` 保留原有物件、鍵次序與值，在 `sources` 的原有鍵之後加入 `pending`，在頂層原有鍵之後加入 `pending`。原 `v: 1`。固定時間、相同來源下，刪除這兩個新增鍵再序列化，原 JSON 位元組與現行一致；正常文字輸出與 stderr／exit 不變。能力加 `cli.outbox_status_pending: true`，`capabilities.version` 由 22 升 23（以實作時最新版本遞增）；`schema_version` 不變。

```json
{"sources":{"pending":"ok"},"pending":[{"id":"agora:01ARZ3NDEKTSV4RRFFQ69G5FAV","live":true,"since":"2026-01-01T00:00:00Z","failing_since":null,"failures":0,"error_kind":null}]}
```

範例只展示新增欄位；既有欄位仍完整輸出。

- 一筆是 `pending/*.json` 中一個有效的持久 record，以目前檔名的 ULID 輸出 `agora:<ULID>`（移名後為新名稱，內容 `agora_id` 可是舊值）。依 id ASCII 遞增。短暫 link 移名的相同 device/inode 去重：保留字典序最小名稱；掃描後重查名稱與 inode，消失或改變就省略該筆，下一輪重讀。避免假裝是原子快照。
- 所有有效記錄都列，包括正常運行、從未失敗、之前一版已在 entries 的工作；entries 是已 staging 的版本，pending 是尚未收尾的工作，兩者不互斥，不能用 id 去重。成功定期寫回不刪 pending；最終成功收尾／成功補存後才消失。正常關閉時檔案已刪再釋鎖，所以不會由正常次序產生持久 `live:false`；快照跨越刪除／釋鎖或異常則可能短暫看見，呼叫者應按時間門檻判斷。
- `id` 為非 null、嚴格 ULID 格式字串；`live` 為 boolean 或 null。`since` 為有效 `started_at` 的 UTC `YYYY-MM-DDTHH:MM:SSZ` 字串；舊檔缺失或時間無效時用 pending 檔 mtime 轉 UTC，無法轉換為 null。這是開始時間的近似替代，並非失敗時間。`failing_since` 同格式或 null；`failures` 非負整數；`error_kind` 固定代號或 null。未記到失敗或舊檔：null、0、null；這表示未知／未觀測，不證明沒有失敗。時間受本機時鐘調整影響。
- `sources.pending` 為 `ok` 或 `unreadable`。目錄不存在視為空且 `ok`；無法列目錄、任何候選檔無法讀／JSON 壞／必要 id 或紀錄型別無效／診斷檔壞或不可讀，回 `unreadable`；有效筆仍可列，不輸出錯誤原文，不隔離、不修復。檔案在掃描中消失或改名重試一次，仍競態就略過並標 unreadable。診斷檔不存在是正常舊格式；診斷檔不合格時該筆失敗欄位回 null、0、null 並標 unreadable。上傳 sources 與 entries 原樣獨立。
- 驗收依 PM 裁定改為「既有欄位不變；沒有 pending 時清單是空的」。正常對話在進行時即使沒有失敗，清單也非空。只加欄位的舊 sidecar 可忽略；需以 capability 辨認舊版而非將缺欄當作空清單。

## 3. 活性與落檔

不得 `flock` 探測：即使非阻塞取鎖，取到時也會短暫阻止真正寫入或 recovery。一次讀 `/proc/locks`，一次解析 FLOCK 持有者（排除 waiter），以每筆 opened fd 的 `fstat` 的 device/inode 比對；開檔前後及掃描後核對名稱仍是同一 inode。無可用／可解析鎖表、stat 錯誤、無法確認同一 inode 或環境無法可靠觀察鎖（例如其他 PID namespace）時回 null；能可信觀察且有鎖 true、無鎖 false。不是 PID 是否仍在：父死後 agent／round child 仍可能持鎖，故可先 true，最後釋鎖變 false；讀表與死亡同時發生是時間快照，不保證線性化。macOS 無 `/proc/locks` 時為 null；不假裝 false。保留既有 uploader probe 語意，不重讀表 N 次。唯讀、不連網、不建立目錄，單次列舉加一次 lock table，O(N+鎖表大小)，不逐筆等鎖。

失敗資訊獨立於鎖住的 pending inode，避免 atomic replace 換掉鎖及汙染版本安全用 continue-state。新目錄 `<state>/pending-observations/` 每 record 一個小 JSON，key 為 continue_id 的 SHA-256；舊 record 無 continue_id 時用 `legacy:<device>:<inode>:<started_at>` 的 SHA-256，`started_at` 缺失用空字串。只做純計算，不呼叫會 mkdir/link 的 `continue_state_path`。檔內容只含版本、該組 failure 欄位，不含路徑或原文；狀態以臨時檔＋原子 replace 寫。record 還存在時唯一持有其鎖的 parent／recovery 寫；child 只回固定分類，不能另寫診斷檔。父在 `_repair_pending` 後記錄 child death／timeout；round child 對 collect 和 write 階段以固定分類擴充 payload，保留原本 err 與控制流；parent 在已有 outcome 分支做 best effort 更新，`_final_write` 的 caller 和 recovery 同樣在實際結果決定後更新。復原持鎖但 `_Run.lock` 為 None，以 caller 的既有檔鎖作序列化。

一個實際嘗試在 staging 前拋錯或明確 kept 算一次：第一筆寫當下 UTC，之後保留起始、累加並替換 kind。定期 lock busy 明確是 skip，不算失敗；fingerprint 未變、沒有新內容的 skip 不清除先前失敗。這個 skip 不能證明內容等於上次成功存入的版本：`_collect_new` 在 collect 成功後就更新 fingerprint（`src/agora/cli.py:2506`–`:2521`），但之後 `_write_one` 仍可能因目標不可確認而 kept（`:2104`, `:2132`）；下一輪相同 fingerprint 便可跳過 collect（`:2507`），`exported is None` 的分支也沒有做 raw digest 比對（`:2114`–`:2116`）。因此失敗紀錄可能在閒置期間一直留著並造成誤報；不能把這種 skip 當成成功。確實 staging 成功清為 null／0／null；最終乾淨收尾即使無新內容，也刪 pending 並盡力刪診斷。只上傳失敗不算前段失敗；staging 成功但上傳失敗仍清前段錯誤。父子同時被殺、寫入落檔失敗、寫成後 crash 前清理等只保證 best effort：可缺記或殘留舊值，不能讓監看把此數字當精確帳本。每個診斷操作及序列化、目錄建立、替換、清除的例外都吞掉，不改返回值、原例外、重試、原日誌或結束碼。狀態讀寫不同步於主操作的短窗也可能讀到舊值。成功刪 pending 才清診斷，崩潰可能留下孤兒；status 只依現存 pending 查，不列孤兒。新 continue_id 不會讀到前一次紀錄；legacy inode 重用且 started_at 相同時仍有極小誤關聯風險，不能把診斷視為權威；不加入清掃以免影響現有流程。

舊版只讀 pending 的既有欄位且忽略另存檔；新版讀舊 record 沒診斷檔按預設顯示。若舊版接手並成功 staging 但仍運行，不會清新版診斷，會顯示過期失敗直到新版本成功或收尾刪除 pending；這是降版限制。若新的觀測紀錄寫失敗，原有寫回行為仍照常，且可能看見過期紀錄。

固定 `error_kind`：`timeout`（round child communicate timeout；必須用 typed reason 而不是解析訊息），`child_died`（非零、無效／缺欄 payload、啟動子行程失敗），`export_failed`（collect／agent 匯出或讀取階段的例外，無法可靠分辨讀檔與匯出時一律此類），`target_unavailable`（目標／版本不明、碰撞、最後寫鎖逾時而 kept），`write_failed`（staging／其他寫入階段例外，包括 strict Drive 確認例外），`other`（無法可靠歸類）。不輸出 exception、訊息、路徑、內容；上傳問題維持 entries 原機制。為免變動原行為，不依文字推斷 exception 種類，也不將 periodic 的 lock skip 改成錯誤。

## 4. 契約與測試（每項含會轉紅的改壞方式）

所有測試置於 repo tests、`import _guard`、依 conftest 隔離，假的 Drive 與 agent；不跑真庫。以下為實作 PR 的必要測試，不是本設計已驗證結果。

- C-1053-1：模擬 collect 讀檔／匯出失敗、staging 前錯誤、明確 kept，驗 JSON 的時間、分類、連續數及既有退出／重試；把錯誤只記 log 或不分類會轉紅。
- C-1053-2：隔離子行程造成 round child 非零、逾時與壞 payload，父寫紀錄，再殺父／孩子釋鎖查 pending；把紀錄交給已死 child 或把 timeout 分類成其他會轉紅。
- C-1053-3：先成功 periodic staging，pending 與 entries 都列；最後成功／無新內容正常收尾及 recovery 成功後不列；把定期成功立即刪 pending 或最終成功漏刪會轉紅。
- C-1053-4：固定時間與來源，比較舊 JSON 的序列化位元組和新結果移除兩個新增鍵後的位元組，無 pending 時是空清單；文字／stderr／exit 原樣；改舊欄或排序會轉紅。
- C-1053-5：在 record、exception 與路徑放測試用私人字樣，檢查新增 JSON 與來源錯誤不含其內容；把 err／路徑直印會轉紅。既有 entries 欄位不擴張此單範圍。
- C-1053-6：同樣的假 agent／Drive 注入成功、失敗、跳過與重試，比對本單前後寫回次數、staging 結果、回傳碼、日誌及 retry；強迫診斷寫／清除失敗也相同。令診斷例外上拋或修改重試會轉紅。
- C-1053-7：持鎖 agent／child、釋鎖、鎖表不可用、等待者及改名競態；同時持續觸發真寫入確認 status 不獲取任何鎖，殺父後孩子尚持鎖為 true、最後 false；改為 flock 探測或不可觀察當 false 會轉紅。
- C-1053-8：連續失敗、成功 staging 清除、skip 不清、上傳失敗不算前段失敗；改成使用 `run.failures` 或每個 skip 清除會轉紅。
- C-1053-9：舊格式、舊版讀新記錄、缺時間 fallback、格式壞／不可讀、消失／改名、硬連結去重與孤兒診斷；把壞檔默認空且 source ok、把孤兒列入或按原內容 id 顯示會轉紅。
- C-1053-10：capability true、版本遞增、v 仍為 1；大量本機 pending 的測試統計鎖表只讀一次、沒有網路和逐筆等待；取消能力或每筆讀鎖表會轉紅。30 秒門檻還需在目標系統以代表性規模量測，不能由複雜度保證。

## 5. 取捨與交付

一個實作 PR：先加觀測模組與分類 protocol，再接 periodic／final／recovery 和 JSON、capability，最後以上契約測試；不改主 spec 與其他指令行為。捨棄覆寫 pending（會換 inode 破鎖）、使用 `continue-state`（安全關鍵，原子寫失敗會影響寫回）、flock 探測（會干擾）、讀 log 推測（含私人字串且不可靠）、依 entries 排除（舊版與新內容可能並存）。與本單無關：link 前 crash 無可見 pending、跨 namespace 活性不可知、只留下的 tmp、舊版接手診斷過期；只列限制，不在本單改寫回。
