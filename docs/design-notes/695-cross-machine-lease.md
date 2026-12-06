# #695 跨機 session 租約設計（作者提案，待非作者審查）

本人已選 A：接受 Drive 上的 best_effort 租約。採 PM J-695-1～5 的發佈點檢查、既有身分、呼叫端續約與兩 PR；此設計不宣稱 atomic。**對 J-695-1／2 的限制有具體反例**：`cache._push_mirrored` → `store.push_mirror` 直接上傳，不經 `upload_batch`，必須接入同一發佈檢查；同一 `(ANGAREION_IDENTITY, host)` 在不同生命週期是同一 owner，且未綁定 outbox 來源，舊內容在他人釋放後可以被自動發佈並覆蓋他人新內容（§3）。這是比 MLP #2310 C-5／C-26 更弱的契約，須 MLP 接受後接線；不可把 PM 的簡化解讀成已保留那些保證。

## 1. 範圍、依賴與新增的理由

對已有 session，由配合的 agora 在上傳 outbox 或 mirror 前非節流 strict 查詢租約；其他 owner 有效時拒絕，空缺或過期時取得並讀回自己後發佈；不可確認時留在本機。MLP 仍在開 child 前 acquire，child 活著期間自行 renew，close 最後一次寫回並確認後 release。這減少衝突但不提供跨機原子鎖；兩機近同時取得、檢查到上傳間 TOCTOU、可見延遲、check-then-delete 誤刪、時鐘偏差、同 owner 重用、舊 outbox／外部直寫均可能造成結果不同於期望。

新增最少介面：

| 新增 | 為什麼不能不加 |
|---|---|
| `sessions/<ULID>/lease.json` | 本機 pending 不在他機可見，協作者需要共同觀察 owner、期限；採 session 旁一檔，不另建目錄或 audit。 |
| `agora lease inspect/acquire/renew/release` 子命令 | sidecar 要讀、取、續、釋生命期；既有 search 只查詢、本機鎖只約束同機。使用既有 `--json` 輸出慣例。 |
| 子命令的 `--session`／`--sessions`、`--ttl`、`--json` | 分別指定目標、批次、有效期限、機器可讀輸出；owner／host 由環境取得，不新增 owner／handle 旗標。 |
| 租約 `version/session_id/owner_id/host/agent/started_at/expires_at/ttl/lease_epoch` | version 識別格式，session_id 防讀錯，owner_id＋host 識別呼叫者，agent／started_at 供顯示，expires_at／ttl 實現到期與續期，epoch 供觀察接手；epoch 並非 fencing token。 |
| `capabilities.lease_v1`、`strict_check`、`pre_write_check`、`atomic_publish`、`min_ttl`、`max_ttl`、`new_session_lease_first` | MLP 要區分分段部署與缺失能力、可用 TTL 和新 session 邊界；併入既有 capability JSON，不另建能力指令。 |
| search `locked_by` 的 owner_id／host／epoch／expires_at、`lock_authority`、`checked_at` | 既有 local locked_by 不能顯示跨機 owner 或讀取新鮮度；只擴充既有行。 |
| 退出碼 7／8 與 JSON code | 既有 3、4、6 已有不同意義，呼叫方需區分衝突及無法確認；沿用 CLI 錯誤體系。 |

不新增 handle 檔、pending／outbox 的 handle 欄位、adopt、handoff、reconcile、force、audit、常駐程序或角色唯一性。`free/held/expired/unknown` 是查詢結果，不是持久狀態。保留 #684 `session_write_lock` 的鎖外 resolve → 鎖內重讀 header、stage＋remember → 釋鎖後上傳；不在該鎖內做網路。租約不參與本機 CAS，非租約 CAS／edit 舊客戶端及直接寫 Drive 仍可繞過協作。

## 2. B-1：既有程式與隔離實測

本機先由 `header.new_ulid()` 產 ID；但現有 import／fork 沒有先上傳租約再發內容的完整契約。基底 `6cc129ca3b347022a5813081e60b9dfbd53a42f6`，Python 3.14.8；探針在新建暫存目錄設定 HOME、TMPDIR、AGORA_CONFIG／CACHE_DIR／STATE_DIR／CODEX_HOME，清 XDG、CLAUDE_CONFIG_DIR、OPENCODE_CONFIG_CONTENT、CODEX_HOME，在同一行程 assert `Paths.from_env()` 三路徑和 HOME、TMPDIR 均位於暫存目錄；wrapper 呼叫 `tests/fakes/fake_rclone.py`，假 Drive 只有 `sessions/<ULID>/lease.json`：

- `Drive.list_sessions()`、`list_sessions_with_ids()` 均回該 ID 和租約檔 md5；`_reading_listing` 接受正常 JSON list。`sync(strict=True, strict_missing=True, kick=False)` 成功並略過無 `session.md` 的項目，空 index 的 `Index.search([])` 無結果。
- `really_gone` 將只有租約的資料夾判成孤兒並回 True；完整列表仍有該 ID 時 `_lost_in_cloud` 回 False。既有 index 行在正常列表下仍可搜尋、未標缺失。
- `FAKE_RCLONE_OMIT` 令完整列表漏該 ID，directed look 仍看到 lease.json：sync 對既有 index 標 missing，`_lost_in_cloud` 回 True。這是實際誤判風險。
- 空 pending 的 `recover_pending` 回 None；有效 pending、既存 missing marker 清除、search CLI、先租約後 import／fork、假 Drive 並發及延遲**未驗**。實作前以現有 fixture 加有效 pending 與假 agent 測這些情境；不以空 pending 推論全部 recover 行為。

因此新 session 先租約後內容不在本版，`new_session_lease_first:false`。新 import／fork 採既有新 ID 發佈路徑，MLP 對其 `guarantee:none`；要改為先租約須另解決上述 missing 誤判與生命週期。這是 B-1 的否定答覆，MLP 是否容許該路徑由 PMO 決定。新 ID 剛分配而 Drive 尚不存在的發佈保持現有路徑；若 listing 顯示該 ID 已存在則不能套新 ID 例外，改依已有 session 查租約，或不明時停止。舊客戶端、自行偽造新 ID 與不完整 listing 仍是風險。

## 3. MLP #2310 §5 的唯一完整答覆

| 項 | 接受／修改／拒絕及理由 |
|---|---|
| ① B-1 | **修改**：ID 本機生成成立，但先租約後內容不提供；§2 反例與未驗，capability false、新 session none。 |
| ② handle／pending／adopt | **拒絕**：J-695-2 改在發佈時使用環境 owner；不做 handle／記 handle／adopt。反例：A 離線排舊 outbox，B 取得、上傳新版本並 release，A 回線看到空租約、自動取得並上傳舊 outbox，覆蓋 B；新版也會發生，並未防止 stale pending／outbox 洗白。stage 前崩潰或來源被清理也不能只靠 outbox 保全。MLP C-5／C-26 不成立，須跨 repo 重新定案。 |
| ③ 三條件與位置 | **修改**：在發佈前 strict 檢查租約存在、owner＋host 相符、牆鐘未過期；沒有 handle epoch，故不做原提案的 epoch 相等。缺／逾期先嘗試取得再確認。取鎖／stage 不做網路，C-6 列順序與 TOCTOU。 |
| ④ force／audit | **拒絕本版**：J-695-4；自然過期可接手，必要人工 Drive 操作與權限由既有營運處理；非原子且無 audit，不提供自動強制。 |
| ⑤ exit／code | **修改**：同步 lease 操作及 inline／前景可回 7 occupied／lost、8 unverified；detached 發佈在呼叫方返回後，不能追溯改已返回的退出碼，只能留 outbox 與既有 notice；JSON 限 lease 子命令。 |
| ⑥ capability／TTL | **修改**：沿用現有 capabilities，PR1 version 4，PR2 version 5；TTL 600～3600（預設 600），pre_write_check 分段呈現，new session false。數值不能替代成本量測。 |
| ⑦ 批次 inspect | **接受**：一次 strict 列表，再逐 ID 讀租約；逐檔仍有網路成本，不是一次 sync 後免費讀。 |
| ⑧ op／冪等 | **拒絕本版**：不引入 op 或持久帳本；重試不保證永久冪等。寫入結果未知則 inspect；仍不明回 8，不宣稱已取得，也不得自動盲重送。release 同樣有結果未知與誤刪窗口。 |
| ⑨ 時間數字 | **修改**：TTL／slack 的本版固定值見 C-3；settle 與 strict 費用須量測，其他 budgets MLP 自定。R-4 的式子與冷同步見 §6。 |
| ⑩ ModTime | **拒絕作權威時鐘**：程式可讀 listing ModTime，但其來源、偏差與傳播延遲未驗。 |
| ⑪ handoff | **拒絕本版**：J-695-2／4，仍非原子；#1945 預算 R-1 由 PMO 處理。 |
| ⑫ conformance | **接受**：MAS 交付雙行程及含延遲、LWW 假 Drive 套件，同時記錄正向反例，不能外推真 Drive。 |
| ⑬ 舊客戶端 | **修改**：未升級者及外部寫入可繞過；空身分的相容模式見 C-7，只能警告，無法全面偵測；enforce 前盤點已知寫者。 |

R-2：不採 handle、epoch 比對和鎖內 strict；MLP 要改 adapter、離線回復與測試後才可解除其 PR-3 阻擋。R-4 見 §6；R-1、R-3 不由本 repo 單方解決。K-1～K-11 中 K-2／K-3 因無 force／audit 不適用；K-9 更新為舊寫入可能自動發佈覆蓋，K-10 epoch 回退，K-11 刪除競態；K-4 無持有期 token，不能聲稱 fencing 擋所有舊 child。

同一 owner 的具體情境：同機同 `ANGAREION_IDENTITY` 先後兩個 child A、B；A 的延遲 release 在 B 已取得同 session 後，查到的 owner／host 仍相同，可能刪掉 B 的租約，A 的 uploader 也可用同一身分提交。不同生命週期共享同一資格；此外 `background.start` 遇到已有 uploader 時會把工作交給它：身分 A 的 uploader 已在跑，身分 B 的 outbox 隨後入列時，執行者仍是 A 的環境；沒有每筆來源身分記錄，會以 A 而不是 B 的資格檢查。這個範圍與 MLP 每個 child 各自持有租約的前提不一致。MLP 必須確保同一 state/outbox 的所有寫者及 uploader 共用同一身分，否則不啟用，且外部或舊寫者仍可能繞過此約束。若 MLP 要「舊 child 不可使用新 child 的租約」，只靠 acquire／renew／release 與目前身分不夠，須另有每生命期識別和受控傳遞。這不是本版保證。

## 4. 契約與逐條轉紅測試

T-n 是對應 C-n 的實作驗收條件；測試不得宣稱本設計原子。所有網路失敗、超時、無權限、無法解析、未知版本都視為未知，不當成 free。

**C-1 身分與格式。** owner 取 `ANGAREION_IDENTITY` 非空值，host 用 `socket.gethostname()`；兩者逐字比較、拒絕控制字元與空白值。缺身分的相容行為見 C-7。`lease.json` UTF-8 JSON object：`version:1`、`session_id:"agora:<ULID>"`、`owner_id`、`host`、`agent`（可 null）、`started_at`、`expires_at`（RFC3339 UTC）、`ttl` 整秒、`lease_epoch` 正整數。欄位、類型、ID、時間順序無效則 unknown；不含 token、憑證或對話。owner 是名稱不是授權，無服務端驗證。epoch 初次 1，接手為讀到的值加 1，並發或檔案遺失可重複／回退。**T-1**：合法往返；壞格式、錯 ID、未知版本與缺欄位均 unknown，fixture 不留完整 secret 樣式。

**C-2 inspect／strict。** `agora lease inspect --sessions ID[,ID...] --json` 先 `store.sync(paths,throttle=False,strict=True,strict_missing=True,kick=False)`，再逐個直接讀遠端租約 bytes；全域 sync 失敗 exit 8，單筆讀失敗以 unknown 列出且 exit 8。有效租約未逾期含 slack 為 held，過期為 expired；確認無租約為 free；unknown 不能當 free。每列包含 session_id、state、checked_at、strict，以及可讀的 holder。不存在的判斷須用定向讀結果區分 rc=3 與其他錯誤，並驗證 session 存在，未知不降級成缺檔。相同 ID 去重、無效 ID 用法 exit 2。**T-2**：批次一次 sync、每筆讀；分別注入 absent、rc=3、斷線、非法資料、缺 sessions root；只有證實 absent 回 free，壞資料和斷線 unknown／8。

**C-3 時間。** `--ttl` 整秒限 600～3600，預設 600，範圍外 exit 2；接手需 `now_wall > expires_at + 90秒`，持有者發佈或續約以自己牆鐘 `< expires_at`。90 秒是 60 秒檢查上限＋30 秒相對時鐘偏差的暫定部署假設，NTP 與實際偏差均未驗；超限不保證安全。MLP 自己以單調時鐘計 `deadline=t0+ttl-margin`，t0 是當次租約寫入前、margin 為量得 strict 上限＋30 秒；續約讀回確認前不延長 deadline。**T-3**：假鐘在 expires_at 及 slack 邊界測發布／接手；TTL 超界 exit 2；注入不同牆鐘不假設可量出時鐘偏差。

**C-4 acquire／renew／release。** `lease acquire --session ID --ttl N --json` 先 C-2 strict，對已有 session 若他人 held 回 7 occupied；空缺／超 slack 後過期寫自己的 lease，寫後等待 `max(30秒,首次 strict 實測耗時)` 再 strict 讀回相同 owner＋host、未過期才成功。非原子寫讀允許兩機各自先看到自己；結果未知 exit 8，呼叫方 inspect 對帳，不盲重送。`renew --session ID --json` 先 strict，只有 owner＋host 相符且未過期才以記錄 TTL 更新 expires_at，strict 讀回相符才成功；不符／不存在／過期 7 lost，未知 8。`release --session ID --json` 先 strict，owner＋host 相符才刪；不符或不存在回 `{released:false}`、exit 0；未知 8。刪除只是 check-then-delete，可能誤刪他機剛接手的租約。相同 owner 重試／不同生命週期不可區分，不能保證操作冪等。**T-4**：一致觀測的有序兩個 owner 第二個 occupied；同 owner 續期、異 owner 拒、失敗不延長；釋放不符不呼叫 delete；屏障展示 check-delete 誤刪；注入 LWW 延遲展示雙成功及下一次可觀察失去者。

**C-5 stage、pending 與本機鎖。** `continue`／`import` 的本機收集、#684 resolve、鎖內重讀、stage＋remember 及 `_keep_pending` 沿現有流程；stage 不因離線拒絕、不存 lease handle，鎖內不做網路。成功 stage 後本地 outbox 有完整版本；失敗仍依既有 pending 指向來源，不承諾 agent 源資料被清理後仍可重建。離線允許開啟並警告，發佈不可確認時保留 outbox；從未 stage 成功的 crash／來源變化屬現有保全限制。**T-5**：注入離線時 stage 成功且內容完整在 outbox；stage 失敗保留既有 pending，原始資料不被測試清除；#684 競態後 tags 保留，偵測 session 寫鎖內網路呼叫即失敗。

**C-6 發佈點。** `upload_batch` 在任何 session 內容的 segment、session.md 或舊 segment 刪除之前，按每個已有 session 執行 C-2／C-4：自己的有效租約通過；他人有效→7；缺失或過期→acquire＋讀回；未知→8。拒絕的 ID 從當次 batch 的所有發送、rescue／purge、刪 segment 集合移除並保留 outbox，其他 ID 照常。最早會影響 Drive 的 rescue／purge 前即驗，不能只在 `_copy_batch` 前驗。`cache._push_mirrored → store.push_mirror`（含 `--not-exist-upload`）繞過 batch：已有 session 同樣預檢；已確認的復活／新 session 依 §2 none 路徑。刪除 session 及 trash queue 不在此內容發佈契約；直接 Drive／舊版無法約束。檢查後到 copy 間、segment 與 session.md 間仍有 TOCTOU，TTL 到期或他人接手也不能回滾已傳 bytes。上傳後再次 strict 讀可報告衝突但不能撤回；uploader 自動取得的租約上傳確認後依 C-4 release，原已持有租約則由 sidecar 負責釋放。自動取得與同 owner 的既有生命週期仍可能競爭，釋放存在 §3 誤刪風險；不在 session_write_lock 持鎖期間網路，既有 upload lock 序列化本機 uploader。**T-6**：為 batch 和 push_mirror 分別注入異主／unknown，驗 segment、session.md、purge、delete 均未執行且資料保留；不同 ID 一筆拒其他成功；屏障讓檢查後換 owner，記錄可覆寫反例。為防遺漏以測試列出上述所有內容寫入點。

**C-7 身分缺失與相容。** 設有有效 `ANGAREION_IDENTITY` 時，此程序及其 detached uploader 繼承同一環境，採 C-6；無身分的舊一般使用者走既有上傳路徑並警告 `lease_unverified`，不得宣稱租約有效，`guarantee:none`。這是明確相容例外：若受控 sidecar 意外漏傳身分也會降級，MLP enforce 必須在啟動前檢查非空身分、確保所有受控寫者與後台子行程繼承同值；不能只靠版本偵測。同一 state/outbox 僅允許單一 identity 的寫者，否則既有 uploader 可代別的 identity 發佈（§3）；這是部署約束，agora 無每筆身分資訊，無法完全偵測。身份不匹配時不默認為相同。**T-7**：有身分時離線／異主 fail-closed；缺身分不觸碰真帳號、顯示警告並走既有路徑；MLP 啟用閘門缺身分不得宣稱 best_effort。這不是針對未受控舊版的阻擋。

**C-8 輸出與非同步。** 7 的 stderr 首行 `agora-lease-conflict <id>`，JSON `code` 為 occupied／lost；8 首行 `agora-lease-unverified <id>`，code 為 unverified。lease 子命令 `--json` stdout 為單個 JSON，錯誤 stderr 首行固定；前景 push／inline uploader 可彙總首個衝突或未知並回 7／8，混合結果逐 ID 報告。已有背景程序接手或 detached 啟動後返回時，命令只表示已排隊，保留現有 0／3 語意；後續衝突經 `notices`／upload.log 通知且 outbox 保留，不假稱能返還已結束程序的 7／8。`recover_pending` 的處理依既有本機階段，不把背景上傳失败誤成同步 exit。**T-8**：lease JSON 與 stderr、inline 7／8、mixed batch 結果及 detached 延遲失敗 notice 分別驗證；不把返回 0 當遠端已確認。

**C-9 搜尋與能力。** `agora capabilities --json` 保留 schema_version 1 和既有欄位；PR1 `capabilities.version:4`、`lease_v1:"best_effort"`、`strict_check:true`、`pre_write_check:false`、`atomic_publish:false`、`min_ttl:600`、`max_ttl:3600`、`new_session_lease_first:false`；PR2 version 5 並使 pre_write_check true。一般 `search --json` 的本機 locked／locked_by 沿用現有定義，`lock_authority:"hint"`、checked_at null，不額外遠端讀；`--strict` 對輸出候選另讀租約，成功有有效租約則 locked true，擴充 locked_by 的 owner_id／host／epoch／expires_at，並標 `lock_authority:"strict"`、checked_at；本機 locked 詳情優先保留 agent／dir／started_at，遠端身份欄位仍可顯示。讀不到時 authority null、checked_at null；不能用 `locked:false` 視為 free，必須 acquire。strict 並不代表原子。**T-9**：精確斷言各 PR capability、local／remote／兩者／unknown／非 strict 各 JSON 行；探測不碰網路及檔案。

**C-10 新 session、離線與重試風險。** 新 session 依 §2 為 none；崩潰租約最多等 expires_at＋slack 後可嘗試接手（依時鐘假設，不是實測上限）。舊 outbox／pending 不記來源租次，發布者持有或新取得同 ID 租約即可能發布它：§3 的 A／B 反例屬契約已知限制；不能說它一定被拒絕，也不能說不會發生靜默覆寫。需要保證拒舊寫時，須另議跨版本基底／租次識別與資料保全。**T-10**：以 fake 鐘測 crash 前 occupied、到期後可取；屏障重現 A 舊 outbox、B 發新版本並 release、A 自取後覆寫 B，將結果列作正向反例，避免錯誤宣稱等同 MLP C-5；同身分晚 release 的反例亦測。

## 5. PR、回歸與架構

PR 1：`capabilities`、inspect、acquire／renew／release、雙行程 conformance，version 4／pre_write_check false；沒有既有發布路徑接線。PR 2：batch 與直接 mirror 發佈檢查、search、前景 7／8／背景 notice，version 5；測試及文件一起合。不得只對 batch 加檢查就宣稱涵蓋 push_mirror；在缺身分模式明示 none。兩 PR 獨立跑適用 T-n 與既有測試；現有測試及真實相容性在實作前**未驗**，不宣稱 main 不會受影響。

既有測試逐檔回歸：`test_fingerprint_683.py` 能力；`test_cas_edit_684.py` 寫鎖／CAS；`test_cli_fork.py`、`test_fork_no_spawn_682.py` 新 ID；`test_import_as_new.py`、`test_import_tag_noop.py` 匯入；`test_search_json.py`、`test_search_strict.py`、`test_search_stale_611.py` 搜尋；`test_lost_in_cloud_608.py`、`test_really_gone_public_624.py`、`test_directed_confirm.py`、`test_sync_missing_looks.py`、`test_sync_missing_looks_acceptance.py` 缺失確認；`test_recover_pending_608.py`、`test_recover_only_608.py`、`test_pending_rename_608.py` pending；`test_continue_directed_look.py`、`test_continue_round_child.py`、`test_continue_headless.py` continue；`test_upload_batch.py`、`test_background.py`、`test_stage_crash_640.py`、`test_writes_final.py` 上傳及崩潰；`test_cache.py`、`test_store_raw_copy.py` 鏡像 push；`test_store.py`、`test_store_more.py`、`test_unreadable_listing_633.py`、`test_undecodable_reply_634.py` Drive 錯誤。完整測試影響集合未驗；實作者須搜尋其他 push／環境假設並補測。

conformance：假 Drive 支援 LWW、延遲、故障、假牆鐘與可觀察屏障；兩行程同機測競態與反例。不以 sleep／測試順序判定，`AGORA_NOW` 注入牆鐘、注入 monotonic、屏障精確控序；FIFO 用 selectors 與有界 timeout，驗 Python 3.14 subprocess／子行程繼承 env。假 rclone wrapper、`AGORA_UPLOAD=inline`，使用 repo 既有隔離 fixture，不碰真 Drive。

`cli.py` 3606 行、`store.py` 3825 行，已超 1000；新協定及子命令分 `lease.py`（估 250～400 行）、`lease_cli.py`（估 100～200 行），依賴 `cli → lease_cli → lease → store`；`store` 以窄 callback 接入 lease 檢查，避免 `store → lease → store` 循環；`cache`／`background` 由組裝層注入同一 callback。新程式碼粗估 cli／store 各 30～100 行、cache／background 各 10～40 行，行數／qmetrics 和 callback 與既有測試替身的相容性**未驗**；實作者跑專案現行 qmetrics 並避免超 1000 行新模組。

## 6. 成本、上線、回退與未驗

R-4：enforce 須量冷／暖 strict 完整耗時上限，確認 `ttl ≥ renew_cost + renew_interval + slack`，且取得後剩餘有效期足夠 spawn／發布。MLP #1126 引述冷同步 394～455 秒（本設計未驗），455＋180＋正 slack 已超 600；不得用 600／180 宣稱滿足。若 `settle=max(30,S)`，兩 strict、寫入 W 的估算 `2S+W+settle`，S=455 時約 1365 秒＋W；MLP R-4 的 `2S+30=940秒` 假定固定 settle，與上式不同。兩式都是估算、未驗；需 MLP／MAS 用實測與相同 settle 統一預算，且超 TTL 時 acquire 不得成功。每個候選租約下載成本不可當零；#611 的 sync 成本不能直接外推。

上線：非作者審查；MLP 明確接受 §3 差異並修改自身 C-5／C-26、R-2、K-4／K-9 及 gate；完整 conformance、每機 identity／host 唯一性和 strict 測量；先隔離資料集，再灰度。本人已接受 best_effort，不等同已同意舊 outbox 可覆寫較新版本的具體跨 repo 語意，須由 MLP／PM 協調。真機／真 Drive 不在本次授權，需另外排程。

回退：停止所有寫者和 uploader，保存並盤點 outbox／pending、未過期租約與未確認上傳；避免舊版繞過租約或把未確認內容直接發佈。先人工對照雲端、保留本機來源與版本，再依營運流程停續約等待過期並切換版本；不要把本設計當自動恢復或資料合併。真 Drive 的列舉可見性、ModTime、版本歷史恢復、跨機時鐘、B-1 有效 pending、整套 conformance、冷啟成本和回退流程均**未驗**。
