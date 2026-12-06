# #695 跨機 session 租約設計（修訂提案，待非作者審查）

本人選 A：Drive best_effort 租約，不原子。採 PM J-695-1～15；MLP 須評估 §3 的語意差異。範圍：**對已有 session，發佈前依 C-6 使用既有批次列表或定向查詢；有 `lease.json` 才檢查及比對基底，確認沒有則走既有路徑；查詢失敗時依 C-7 本機紀錄決定。** 新 session 依 §2；外部與舊版寫者可繞過。近同時取得、可見延遲、檢查與寫入之間 TOCTOU、check-delete、時鐘偏差及同身分重用仍有窗口。

## 1. 依賴及新增的理由

| 新增 | 為什麼不能不加 |
|---|---|
| `sessions/<ULID>/lease.json` | 他機需看到持有者與期限；本機鎖不可跨機。 |
| `agora lease inspect/acquire/renew/release` | sidecar 分別需要查、取、續、釋；既有命令無此生命週期。 |
| `--session`、inspect 的 `--sessions`、`--ttl`、`--json` | 分別指定單一目標、批次、租期與機器可讀輸出；其餘操作不需批次旗標。 |
| 租約 `version/session_id/owner_id/host/agent/started_at/expires_at/ttl/lease_epoch` | 格式與目標驗證、身分、顯示、有效期及觀察接手所需；epoch 由 search `locked_by.epoch` 顯示，不是 fencing。 |
| `.update` 的 `base_md5` | 每筆 update 須保留修改依據；stage 後 index／mirror 已變，`published` 不隨 pull 更新，均不能代替。 |
| 本機 `state/lease-seen/<ULID>` 記號 | 現有 index 不記租約存在，離線要區分曾見租約與未知，不能只靠 `.update`（mirror push 無此檔）；C-7 規定生命週期。 |
| capability、search 擴充、7／8 與 JSON code | MLP 需區分部署階段、持有者、衝突和不可確認；完整定義僅列 C-8／C-9。 |
| `lease.py`、`lease_cli.py` | 協定與命令邏輯分離，避免已超千行的 store／cli 再膨脹。 |

不新增 handle、pending 欄位、adopt、force、audit、常駐程序或 opt-in 旗標。保留 #684 的鎖外 resolve → 鎖內重讀、stage＋remember → 釋鎖後上傳；session 寫鎖內不做網路。`free/held/expired/missing/unknown` 是查詢結果；狀態集合含 `missing`（資料夾不在、空，或只有 lease.json 無 session.md），inspect 對 missing 退出 0，**不是 free**，MLP adapter 要認五態。既有 CAS 非跨機原子。

## 2. B-1：既有程式與隔離實測

本機先由 `header.new_ulid()` 產 ID；但現有 import／fork 沒有先上傳租約再發內容的完整契約。基底 `6cc129ca3b347022a5813081e60b9dfbd53a42f6`，Python 3.14.8；探針在新建暫存目錄設定 HOME、TMPDIR、AGORA_CONFIG／CACHE_DIR／STATE_DIR／CODEX_HOME，清 XDG、CLAUDE_CONFIG_DIR、OPENCODE_CONFIG_CONTENT、CODEX_HOME，在同一行程 assert `Paths.from_env()` 三路徑和 HOME、TMPDIR 均位於暫存目錄；wrapper 呼叫 `tests/fakes/fake_rclone.py`，假 Drive 只有 `sessions/<ULID>/lease.json`：

- `Drive.list_sessions()`、`list_sessions_with_ids()` 均回該 ID 和租約檔 md5；`_reading_listing` 接受正常 JSON list。`sync(strict=True, strict_missing=True, kick=False)` 成功並略過無 `session.md` 的項目，空 index 的 `Index.search([])` 無結果。
- `really_gone` 將只有租約的資料夾判成孤兒並回 True；完整列表仍有該 ID 時 `_lost_in_cloud` 回 False。既有 index 行在正常列表下仍可搜尋、未標缺失。
- `FAKE_RCLONE_OMIT` 令完整列表漏該 ID，directed look 仍看到 lease.json：sync 對既有 index 標 missing，`_lost_in_cloud` 回 True。這是實際誤判風險。
- 空 pending 的 `recover_pending` 回 None；有效 pending、既存 missing marker 清除、search CLI、先租約後 import／fork、假 Drive 並發及延遲**未驗**。實作前以現有 fixture 加有效 pending 與假 agent 測這些情境；不以空 pending 推論全部 recover 行為。

因此新 session 先租約後內容不在本版。新 import／fork 採既有新 ID 發佈路徑，MLP 對其 `guarantee:none`；要改為先租約須另解決上述 missing 誤判與生命週期。這是 B-1 的否定答覆，MLP 是否容許該路徑由 PMO 決定。新 ID 剛分配而 Drive 尚不存在的發佈保持現有路徑；若 listing 顯示該 ID 已存在則不能套新 ID 例外，改依已有 session 查租約，或不明時停止。舊客戶端、自行偽造新 ID 與不完整 listing 仍是風險。批次沿用 `remote`／`again` 完整列表；漏整個 ID 或缺 session.md 時依既有缺失確認定向查，已知記號亦查。列表只漏 lease.json 且無記號時無法察覺，不能宣稱可偵測所有 OMIT。

## 3. MLP #2310 §5 的唯一完整答覆

| 項 | 答覆與理由 |
|---|---|
| ① B-1 | **修改**：本機生成 ID；先租約後內容不支援，§2 新 session guarantee:none。 |
| ② handle／pending／adopt | **拒絕**：改發佈時檢查及 C-6 基底比對；C-5／C-26 不等價。離線可開 child 並警告，寫回先 stage 到 outbox，回線發佈時才查；離線未知且曾見租約則留 outbox。A 舊 outbox、B 發佈後 release，A 看到無租約即走既有路徑，仍可覆寫 B；有租約的 update 以 stage 前基底防止已見的遠端版本變化；實作後仍須測競態，MLP 須評估。 |
| ③ 三條件與位置 | **修改**：C-6 依是否存在租約分流；有時查 owner、期限及基底，不比 handle epoch；stage 和寫鎖內不查網路。 |
| ④ force／audit | **拒絕本版**：按 C-3 過期可嘗試接手；人工 Drive 處置流程及權限未驗，需另訂實測計畫，不假定既有營運能完成。 |
| ⑤ exit／code | **修改**：C-8 的前景 7／8；detached 不可改已返回的退出碼。 |
| ⑥ capability／TTL | **修改**：C-9 分兩版，C-3 的 TTL 須由成本量測驗證。 |
| ⑦ 批次 inspect | **修改**：逐 ID 定向列表及讀取，不做全域 sync。 |
| ⑧ op／冪等 | **拒絕**：無持久 op 帳本；未知回 8、inspect 對帳，非永久冪等。 |
| ⑨ 時間 | **修改**：C-3 的 slack／TTL 是假設，§6 用定向成本重算。 |
| ⑩ ModTime | **拒絕作權威**：來源、偏差及傳播延遲未驗。 |
| ⑪ handoff | **拒絕本版**：不增加交接狀態；R-1 預算由 PMO 處理。 |
| ⑫ conformance | **接受**：雙行程與 LWW、延遲假 Drive，不能外推真 Drive。 |
| ⑬ 舊客戶端 | **修改**：未升級及外部直寫可繞過；C-7 缺身分、離線與本機記號均有邊界。 |

R-2：不採 handle、epoch 比對或鎖內查詢；MLP C-5／C-26、離線 adapter、K-4／K-9 和 PR-3 gate 須按上述差異調整；R-4 見 §6。K-2／K-3 無 force／audit；K-10 epoch 可回退，K-11 delete 競態。此非 fencing。C-6 比對遠端 md5 與該 outbox 條目的 `base_md5`：他機只改 tags 也會擋住舊 outbox；先保全舊內容，人工 pull 後重做並重新 stage，不提供 force/adopt。只比較可見值，不能防同時寫或 ABA，亦不覆蓋無租約；基底或遠端 md5 不可用時回 8。隔離假 Drive 已重現首次 pull 後 stage 造成 index 與遠端不符、stage 前 mirror 與遠端相等；實際新協定尚未實作。

同機同 identity／host 舊 child A 可晚於新 child B release 而刪掉 B 的租約。評估 `lease_id`：要真正阻擋須讓 child 安全持有並在 renew/release 傳回識別；僅寫在遠端，任何同身分者讀回即不能區分。增加傳遞介面與狀態，且仍擋不住 uploader 和 check-delete 競態，故本版不採，殘餘風險由 MLP 評估。把 owner 放 `.update` 亦不採：來源欄位不能授權呼叫者；雖為基底擴充 `.update`，其版本配對不能證明寫入者身分。部署要求同一 state/outbox 僅一 identity，agora 偵測不到違反；既有背景 uploader 可用 A 身分替 B 發佈。實作者以雙行程與混合身分測重現，違反約束不得宣稱保障。

## 4. 契約與逐條轉紅測試

未知版本、壞資料、失敗／超時／無權限均 unknown，非 free。測試中的「拿掉」描述要實際以 mutation 或等價故障注入驗證。

**C-1 身分與格式。** owner 為非空 `ANGAREION_IDENTITY`，host 為 `socket.gethostname()`，逐字比對並拒絕控制字元及空白。UTF-8 object：version 1、session_id `agora:<ULID>`、owner_id、host、agent（可 null）、started_at、expires_at（RFC3339 UTC）、ttl 整秒、lease_epoch 正整數；錯欄位／時間順序／ID 為 unknown。epoch 初次 1、接手加 1，可重複或回退；不存憑證。**T-1** 合法往返、壞版本、ID、欄位及時間；拿掉驗證則壞資料被接受而紅。

**C-2 定向查詢。** inspect `--sessions` 去重；每 ID 用 `Drive.list_one` 的 `_directed_look` 定向列一次，有 lease 才讀其 bytes；folder rc=3／directory not found 與其他失敗區分。session.md 不存在不等於有效 session，inspect 顯示不存在／unknown，不可取得；確認正常已有 session 且無 lease 才 free；狀態集合含 `missing`（資料夾不在、空，或只有 lease.json 無 session.md），inspect 對 missing 退出 0，不是 free，MLP adapter 要認五態。單筆 unknown 時整命令 exit 8，逐列附 state、checked_at、strict 和 holder；非法 ID exit 2。不做全域 sync。**T-2** 測缺檔、rc=3、壞回應、權限、離線及 lease-only；拿掉錯誤分類或 session.md 檢查即紅。

**C-3 時間。** TTL 600～3600 整秒、預設 600；超界 exit 2。接手需 `now_wall > expires_at + 90秒`；持有者發佈／續約須 `< expires_at`。90 秒是假設 60 秒檢查上限＋30 秒相對時鐘偏差，NTP 與偏差未驗。MLP 單調鐘 deadline 從寫入前 t0 起算 `ttl-margin`，margin 不小於實測單次檢查上限＋30 秒；讀回前不延長。**T-3** 假牆鐘測期限／slack 邊界、不同機時鐘及 TTL；拿掉比較或邊界即紅。已查 `store.now()` 讀 `AGORA_NOW`，lease 尚未實作，必須顯式共用此注入點；注入 monotonic、settle waiter／slack 而非實際等待。

**C-4 取／續／釋。** acquire 先 C-2：有效同身分返回現有租約而不延長；他人未過 slack 回 7 occupied，自己過期但未過 slack 回 7 lost；無租約或過 slack 寫入，等待可注入的 30 秒 settle 後定向讀回同 owner／host 且未過期才成功；寫入前起算 TTL，時間不足回 8。renew 定向讀後僅同 owner／host 且未過期寫入，讀回驗證；不存在、過期、異主 7 lost，未知 8。acquire 遇 missing 回 8；renew 遇 missing 回 7 lost（session.md 已確定不存在，不是未知）。release 同身分才刪，不符或不存在 `{released:false}` exit 0；未知 8。寫後讀與 check-delete 非原子，不能保證冪等；未知不得盲重送。renew 在寫之前和讀回都要求 session.md 存在：刪除後通常 lost，刪除發生在檢查與寫入間仍可能重建 lease-only 目錄，讀回失敗並回 8；是否殘留未驗。**T-4** 有序異主 occupied、續期失敗不延長、不符不刪、刪除競態、LWW 雙成功和 check-delete 誤刪；移除身分／期限／session 或讀回檢查即紅。

**C-5 本機寫入。** 照 #684 鎖外 resolve、鎖內重讀 stage＋remember 與 `_keep_pending`，不存 handle、不在 session 寫鎖內網路。離線開啟警告但不拒絕，成功 stage 的版本留 outbox，依 C-6 原子記錄基底；stage 失敗仍依既有 pending，不承諾來源被清理後可重建。**T-5** 離線 stage、失敗 pending、併發 tags 與鎖內禁網路；移除 stage 保全或移入網路即紅。

**C-6 發佈。** `upload_batch` 對已有 update 使用既有 `remote`／發佈前 `again` 列表，無租約且無 lease-seen 時不另做 `list_one`；已見租約、列表漏 ID／session.md 等可疑情況須定向確認，`push_mirror` 無批次列表須定向查。列表顯示 lease 時亦定向讀取並驗證租約。確認無租約走既有路徑；查詢失敗依 C-7。有租約時自己有效通過、他人未過 slack 回 7 occupied、自己過期但未過 slack 回 7 lost、過 slack 接手依 C-4，未知回 8。

受管 update 在任何內容寫入／rescue purge 前，比對最新可用的發佈前列表或定向結果中的遠端 `session.md` md5 與該條目 `base_md5`；兩者有效且相等才繼續，不等回 7 `stale-base`，缺失、格式錯誤或讀取失敗回 8，保留 outbox。基底不是 `_read_published` 或 `Index.md5`。在持有既有 session 寫鎖且 stage 修改 mirror 前，從所依據的 mirror `session.md` bytes 算 md5；同一未發佈 outbox 已有有效基底時，後續基於該本機版本的 stage 必須繼承原基底，不可把本機修改誤當雲端基底。讀 `outbox_folders` 回報的最新條目基底，包含被認領的 `.done-<ULID>`、F1 的 `.tmp-<ULID>` 及 plain `.old-<ULID>`；uploader 認領期間若只有 `.done-`，以其基底為準，即使它同時可能被傳送或丟棄，因 `_put_back` 在新 `outbox/<ULID>` 已存在時保留新版本。若讀取時條目變動或無法確認配對，不得猜測基底。無法確認所依據版本時記為未知，發佈時回 8。stage 將基底與 kind 一起寫入 tmp 的 `.update`，隨完整條目原子 swap；舊格式保留 kind 語意但基底未知，受管發佈回 8。新格式為 UTF-8 JSON object `{"version":1,"kind":"...","base_md5":"..."}`，未知基底以 null 表示，md5 須為 32 位十六進位；parser 須同時支援原有純文字 kind，舊讀者無法理解新格式，回退須先停 uploader 並保全 outbox；不得將新格式誤當舊 kind。如有事後 `mark_update` 的路徑，須在發佈可見前原子綁定同一寫鎖內、修改 mirror 前擷取的基底，不能事後猜測或暴露未標記條目。uploader 必須將文件、標記及基底作為同一版本快照；若讀取間發現 swap 或無法確定配對，該 ID 留待重試，不可混搭。具體同步／快照實作及所有呼叫點尚未驗，PR2 實作者須驗證崩潰與並發 stage。**本版限制（J-695-31）**：`upload_batch` 對每筆條目讀 `update_base`、讀 documents、再讀一次 `update_base`；前後兩次基底不一致即視為無法確認配對，受管更新回 8、保留 outbox、不猜基底；不受管照舊。這是前後讀取一致的最小保險，**不是認領後的單次快照**（認領仍在確認階段才做）；認領後單次快照留後續，不在 PR2。

人工 pull 重做須先停止該 ID 的 stage 與 uploader，手動將 `outbox/<ULID>` 及存在的 `.old-<ULID>`、`.tmp-<ULID>`、`.done-<ULID>` 一併搬到 outbox 之外的保全位置，再確認該 ID 已不在 `outbox_folders` 待發清單，pull 並以拉下的 mirror 重做；既有 sync 會把待發條目 remember 回 mirror，直接 pull 不保證換掉基底。`push_mirror` 沒有 `.update` 時不可把已修改的 mirror 當基底：僅在能證明待發 mirror bytes 與定向列表遠端 md5 相同時通過；否則回 8 保留內容，明確復活依 §2 與既有確認規則。此 8 是確定性拒絕，單純重試無效；遺留過期 `lease.json` 時該 session 的 `agora push` 會持續回 8，須人工處理租約或走 outbox。此保守限制及 mirror 呼叫情境須實作測試，不宣稱一般修改可用 mirror 直接發佈。

batch 需接手者先全寫入，再共同 settle 一次、各自讀回，逐 ID 比對基底；不能混用結果或對被拒 ID 寫 segment、session.md、清理或 purge，outbox 保留，其他 ID 可繼續。自動接手後發佈確認才 C-4 release；sidecar 原持有者自行 release。檢查到 copy、segment 到 session.md 仍有 TOCTOU；不可回滾已上傳 bytes。

覆蓋清單：`background.run → push_outbox → upload_batch`、`cache.push → push_outbox/upload_batch`、`cache._push_mirrored → push_mirror`（含 `_push_back` 復活）、直接 `push_outbox`；`cas_edit` 只本機 stage。`_copy_batch`／`Drive.upload` 與 `_delete_batch` 的內容及清理都由入口保護。`delete_session`／trash queue 的 purge 不涵蓋：刪除是既有明確使用者動作，本版不擴大租約到刪除權限；可能連租約刪掉，renew 結果與重建窗口見 C-4。`_recreated_by_us` 的兩處呼叫皆把 `lease.json` 排除在 foreign files；但可能因此 purge 他機租約，是刻意的刪除競態，非安全證明。已搜尋 `ours`／`orphans`／`_folder_files`／`set(look.files)`：`_folder_state` 的 orphan 定義及 `_folder_files` raw fingerprint 不因租約改為 session，`really_gone`／missing 風險保留 §2；兩個 ours 呼叫均須改，其他搜尋結果不是同一檔案集合。

**T-6** 所有入口測異主／unknown、stale-base、相等基底、缺 md5、batch 混合結果及共同 settle；另測①未曾發佈的機器 pull 後首次 stage／發佈通過；②他機發佈後保全舊 outbox、pull 重做通過；③他機只改 tags 擋舊 outbox，pull 重做後通過。測連續 stage 繼承基底、上傳認領 `.done-` 中再 stage 且前版失敗被丟棄後新版本仍可發佈、F1 補完後繼承基底、舊格式／無基底回 8、stage swap 與 uploader 快照配對、mirror push 限制及失敗保全；移除 `.done-` 或 F1 基底繼承時對應案例即紅。`test_directed_confirm.py`／`test_upload_batch.py` 必跑並斷言兩處 recreated 排除租約、其他 foreign 檔仍阻擋。monkeypatch `Drive._run` 記錄每個寫入子命令與 ID，斷言之前有該 ID 的檢查或豁免登記；豁免僅租約檔寫刪、明確新 ID／已確認復活、delete_session/trash purge、根 mkdir，以及既有離線無記號路徑；不得用籠統 `copy` 豁免內容。移除任一入口檢查、基底比對、豁免分類或任一 ours 修改即紅；屏障記錄 TOCTOU 反例。

**C-7 相容與記號。** 見到遠端 lease.json（包括壞內容）或成功 acquire 時先原子持久建立 `state/lease-seen/<ULID>`；建立失敗對該 ID 回 8。確認定向列表有 session.md 且無 lease 時移除記號；移除失敗保守保留。離線／查詢未知而記號存在或記號讀取錯誤→8、保留 outbox；記號確實不存在→交給既有上傳路徑及其原本錯誤判斷，不增加租約阻擋。未觀測到他機剛 acquire、快取被清除／新機，不能偵測，仍可能繞過；無租約且無記號的正常 update 批次沿用既有列表，不新增 list_one，既有發佈內容、Drive 寫入命令及呼叫成本與 main 相同；stage 一律寫 JSON `.update`，舊讀者 `update_kind` 會把整串當 kind，回退須先停 uploader 並保全 outbox（C-6）；可疑列表、已見記號及 mirror push 仍須定向查詢。無身分且有租約→8，不假裝已驗；無租約按既有路徑。**T-7** 無租約且無記號的正常批次比對 main 的內容、寫入命令、結果及 rclone 呼叫數，新增 list_one 為零；可疑列表／有記號與 mirror push 分別斷言定向查，不 strict sync、不寫／刪租約；離線無記號沿既有流程、有記號或記號讀失敗回 8；確定無租約清記號、無身分有租約拒絕。移除記號持久化、離線分支或無租約分流即紅。

**C-8 輸出。** 7 的標記行 `agora-lease-conflict <id>`，8 的標記行 `agora-lease-unverified <id>`，兩者都是 stderr 的**固定獨立一行**（不要求是首行；其餘輸出照常），緊接下一行是 `{"id":…,"code":…}` JSON，code（`occupied`／`lost`／`stale-base`／`unverified`）為權威，客戶端須掃行比對（同 MLP `agora-locked`）。本版實作不暫存 stderr（J-695-30，PM 裁定）；#684 的 CAS 衝突仍是首行，另一個已合併的契約，不動。lease `--json` stdout 單 JSON；inline／前景可逐 ID 彙總 7／8，detached 啟動只表排隊，之後透過 notice／upload.log 回報且保留 outbox，不能追溯改退出碼。**T-8** 驗各 code、mixed batch、inline 與 detached 延遲失敗；移除 code 分類或把排隊當遠端確認即紅。

**C-9 搜尋與能力。** `fingerprint.capabilities_payload()` 保留既有 schema，PR1 capabilities version 4、`lease_v1:"best_effort"`、`pre_write_check:false`、`min_ttl:600`、`max_ttl:3600`；PR2 version 5 且 pre_write_check true。名稱沿用 MLP N-10，實際是發佈前檢查；常數 strict_check／atomic_publish／new_session_lease_first 不加，MLP gate 必須相應修改，不能宣稱現有 gate 相容。普通 search JSON 既有 local locked／locked_by，新增 `lock_authority:"hint"`、`checked_at:null`（分別區別本機提示及未知遠端新鮮度，不能省）；strict 在既有全域 strict search 後最多讀最終輸出候選中前 100 筆的租約，既有 `--limit` 預設為無上限，未指定或大於 100 時最多查前 100 筆，其餘仍輸出但 authority／checked_at 為 null，並警告未檢查數量；不截斷搜尋結果。有效租約擴充 `locked_by` 的 owner_id／host／epoch／expires_at、authority strict 與 checked_at；本機詳情保留。不可確認 authority／checked_at 為 null，不能把 false 當 free。**T-9** 精確驗各版 capability、無網路探測、local／remote／unknown 與上限；拿掉上限、能力分版或 unknown 標記即紅。

**C-10 風險與重試。** crash 後依 C-3 時鐘假設可嘗試接手，不是實測上限；舊 outbox 並無租次，§3 的無租約覆寫與同身分晚 release 仍可能發生。**T-10** 假鐘測 crash、到期；屏障重現 B release 後 A 依無租約路徑覆寫及晚 release；若錯誤聲稱能拒絕這些反例則測試紅。

## 5. PR、回歸與架構

既有測試逐檔回歸：`test_fingerprint_683.py` 能力；`test_cas_edit_684.py` 寫鎖／CAS；`test_cli_fork.py`、`test_fork_no_spawn_682.py` 新 ID；`test_import_as_new.py`、`test_import_tag_noop.py` 匯入；`test_search_json.py`、`test_search_strict.py`、`test_search_stale_611.py` 搜尋；`test_lost_in_cloud_608.py`、`test_really_gone_public_624.py`、`test_directed_confirm.py`、`test_sync_missing_looks.py`、`test_sync_missing_looks_acceptance.py` 缺失確認；`test_recover_pending_608.py`、`test_recover_only_608.py`、`test_pending_rename_608.py` pending；`test_continue_directed_look.py`、`test_continue_round_child.py`、`test_continue_headless.py` continue；`test_upload_batch.py`、`test_background.py`、`test_stage_crash_640.py`、`test_writes_final.py` 上傳及崩潰；`test_cache.py`、`test_store_raw_copy.py` 鏡像 push；`test_store.py`、`test_store_more.py`、`test_unreadable_listing_633.py`、`test_undecodable_reply_634.py` Drive 錯誤。完整測試影響集合未驗；實作者須搜尋其他 push／環境假設並補測。

conformance 由 PR1 實作者擴充 `tests/fakes/fake_rclone.py`：沿用現有 `FAKE_RCLONE_FAIL`、`FAKE_RCLONE_DELAY`（真 sleep）、`FAKE_RCLONE_HOLD`（僅遞迴列表）與 PURGE_AFTER；新測試不可依真 sleep。新增測試專用 `FAKE_RCLONE_GATE=<控制目錄>`：依呼叫序號及操作建立 ready 檔，從獨立 FIFO 收 release，限制時間並以 selectors 等待；`FAKE_RCLONE_VIEW=<視圖目錄>` 提供每客戶端延遲可見快照，受 gate 控制刷新；寫入至共享遠端最後完成者勝（LWW），可控故障仍沿用 FAIL。假牆鐘透過各子行程 `AGORA_NOW`，monotonic／settle 用可注入 waiter（跨行程用同一 gate），slack 可測試注入。新增介面只供測試，因現有 gate 不支援定向讀／寫與延遲視圖。PR1 的 fake 自測分別斷言最後完成寫獲勝、舊視圖到刷新才變、FAIL 回錯、兩側假鐘不同、ready／release 不遺失；移除 gate、刷新或錯誤注入即紅。兩行程、FIFO 用 selectors 與有界 timeout，不依測試順序或 Python 3.14 subprocess 意外行為，明確驗證子行程繼承 env；使用隔離 fixture、fake wrapper 與 `AGORA_UPLOAD=inline`。這些能力及工作量未驗。

PR1：capability、lease CLI、定向協定及 fake／conformance，version 4；不接既有發佈。PR2：stage 基底與標記格式、batch／mirror 發佈檢查、記號、search、7／8、兩處 recreated，version 5；每 PR 各跑適用契約與上列回歸。無租約且無記號的正常批次相容性與零額外查詢待測；例外情境定向讀有成本。真實相容性未驗。

`AGORA_LEASE_SETTLE` 僅測試注入、不公開（conformance 子行程走 CLI、沒有參數可傳）；slack 只由 `Leases(slack=)` 建構參數注入。

架構：`cli → lease_cli → lease → store`；`upload_batch` 與 `push_mirror` 在函式內 lazy import `lease`，直接調用，避免模組載入循環與 detached／直接呼叫漏注入；所有入口測試如 T-6。`fingerprint.capabilities_payload()` 放 capability 值。`cli.py` 3606、`store.py` 3825 行；估 lease.py 250～400、lease_cli.py 100～200，cli／store 各增 30～100，cache／background 各 10～40，記號及 fake 另增；行數／qmetrics、lazy import 與測試替身相容性未驗。實作者跑現行 qmetrics、避免新模組超 1000 行。

## 6. 成本、上線、回退與未驗

R-4：設 D 為一次定向列表加必要讀的冷上限、W 單次寫上限、Q 讀回上限、I 續約間隔，settle 30 秒。無租約且無記號的正常 upload_batch 沿用 main 列表，額外定向成本為 0；對有租約、已見記號或列表可疑的 ID，既有兩次列表階段若各需定向確認，額外預算至多 2D，接手後讀回另計 Q；mirror push 的初查付 D。實際次數及上限須量測。單筆 acquire 約 D+W+30+Q，renew 約 D+W+Q；N 筆接手採一輪寫與一次共同 settle，若逐筆執行網路呼叫上限仍為 Σ(D+W+Q)+30，並非常數成本；upload lock 期間仍阻塞同機 uploader。600 秒 TTL、180 秒續約僅在量得 `D+W+Q+180+90 < 600`（即 D+W+Q < 330）且 acquire 完成後仍有充足生命期時可 enforce。一般化須 `TTL > max(D+W+30+Q, D+W+Q+I+90)` 且 TTL≤3600；否則冷啟不得 enforce，先預熱並量測或延後啟用、選更長允許 TTL；若仍不符合須重新設計。這些都是預算假設非測量，也不能把舊全域 sync 的 455 秒當 D；需要隔離假 Drive 及授權後實際部署測冷暖上限與多 ID、重算 sidecar margin。時間上限與可見延遲皆未驗。

上線先非作者審查，MLP 接受 §3 並修改 gate、adapter 和測試；測 conformance、單一 identity 部署與冷暖成本，隔離資料集灰度。回退先停寫者及 uploader，保存 outbox／pending、盤點租約和未確認上傳，人工核對後再停續約與切版本；舊版可能繞過租約。真 Drive 可見性／ModTime、時間偏差、版本恢復、有效 pending、刪除與回退流程均未驗；需安排隔離測試及獲授權的實際部署量測，不以本次讀碼代替。
