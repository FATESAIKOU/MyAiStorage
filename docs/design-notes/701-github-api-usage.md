# #701 GitHub API 用量與降量設計提案

狀態：2026-12-06 提案，待非作者審查、PMO 帶本人看過；不授權實作。範圍是量測、降量、403 備援及跨 repo 記錄契約。沒有對真機發 poke、沒有讀憑證。

## 0. 一頁摘要（v4，PM J-701-1～15）

提案尚未實作及實機驗證。A1 減少 primary 額度；B1 在額度耗盡時傳公開急件。**直送是未驗證通知，不是授權**；接收者需用可信管道確認後才改變狀態。

| 層／repo | 範圍與介面 | 級別／決定 |
|---|---|---|
| angareion／MyAiStorage | A0 聚合 d；A1 read 條件請求及鎖 c；A2 wait 間隔 d | PMO 轉本人；§6 |
| aicomm／MyAiStorage | B1 僅 `send --direct`、本機 outbox、SKILL；B2 獨立 backfill，at-least-once、可能重複 | 各 c；本人經 PMO；§7 |
| sidecar／MyLinuxPool | 使用既有 poke；驗 text 上限、傳輸及部署 | MLP PM；未驗 |
| skill／harness | B1 附 skill；v12 草稿另案 | skill PM；harness 本人核准 |
| MCC／MyCostControl | 操作記錄採集另案 | MCC／MLP PM；§4 |

A1、B1 可並行；B2 依賴 B1，不包含自動清理或操作 JSONL。

## 1. 量的是什麼

`$ANGAREION_STATE_DIR/usage/requests.jsonl`（預設 `~/.local/state/angareion/usage/requests.jsonl`）每列是一個 HTTP **嘗試**，含失敗、重試與 304；`at` 為 UTC，`identity`、`command`、`method`、`path_class`、`status`、`conditional` 用來分組。`ratelimit_used` 是回應所見整個 bucket 的累積值，絕不能加總或當作該列的消耗。認證正確的條件 GET 回 304 不扣 primary 額度，但仍是 HTTP 請求，可能計入 secondary limit；200、403 或沒有回應不能一概推成各扣一次。[GitHub 文件](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#use-conditional-requests)。

本機唯讀聚合，2026-12-03 17:33:28Z 至 12-06 15:25:53Z，當時一檔 11,794 筆、唯一 identity `myaistorage-pm-w1`，不是所有主機、不是完整歷史。`read/GET/issue_comments` 為 10,897（200: 10,860、403: 36、502: 1），全部非條件；另 `read/GET/other` 286。`log/GET/issue_comments` 170（304: 74、條件 200: 2、非條件 200: 94），另 `log/GET/other` 290；前述 394 是只算非條件 200，完整 log 是 460。`send/GET/issue` 78、`send/POST/issue_comments` 73。403 共 45；本次統計比派工時多 6 列。範例，以下均是嘗試數、UTC 整點分桶，不代表整個 bucket：

| UTC 小時 12-06 | identity | command | path_class | 次數 |
|---|---|---|---|---:|
| 08 | myaistorage-pm-w1 | read | issue_comments | 261 |
| 08 | myaistorage-pm-w1 | send | issue / issue_comments | 5 / 5 |
| 12 | myaistorage-pm-w1 | read | issue_comments | 289 |
| 12 | myaistorage-pm-w1 | send | issue / issue_comments | 7 / 7 |
| 13 | myaistorage-pm-w1 | read | issue_comments | 213 |
| 15（不完整） | myaistorage-pm-w1 | read | issue_comments | 174 |
| 15（不完整） | myaistorage-pm-w1 | send | issue / issue_comments | 5 / 5 |

`read` 不能單憑這些欄位拆成 PMO tick、watchdog、手動 inbox：同身分同命令無 caller 欄。請操作員提供各主機匿名後的 identity→角色／作業、排程頻率和啟停時段，再以時間關聯；仍是估計。PMO tick 呼叫 read，watchdog 是否使用同身分、各隊收信與重複讀者須盤點。Gateway 的 keysync／rolesync 請 Gateway 操作員提供排程、使用的 credential **類別及 bucket 別名**（不給 token）、每小時實際嘗試／狀態／重試、覆蓋時間和缺口；本 repo 無法觀測。CI 監看請其操作員提供同樣資料及實際 `gh` 認證來源；不可先歸到共享 user bucket。

派工紀錄稱 `gh api user` integration 拒絕、gh core reset 與 angareion 使用者 token 不同；本次 `gh api rate_limit` core 顯示 used 333、remaining 4667、reset epoch 1796571934，而最後 angareion 標頭 15:25:52Z 是 47、下一筆 48，重置前為 5000。**支持不同 bucket，不是受控前後對照**：時間不同、其間其他流量與重置干擾；未額外發 angareion 請求避免耗額，且 gh 可依環境／wrapper 使用不同來源。請各操作員在不展示憑證下、同一重置窗口取 gh 的 core 前後與既有 angareion 標頭，記來源和時間，不能只靠差值排除同時流量。`gh` 不在 usage log；另列、不與該表加總成全域歸因。

本次唯讀重算目前檔案（12,358 行）中的 74 筆 `log` 304：逐筆與**前一個有標頭的本機記錄**比較 `ratelimit_used`，差值 0 有 43、+1 有 12、-1 有 9，其餘 10 筆為 -3047、-2700、-2177、-1765、+50、+112、+133、+681、+1936、+2142 各一。例：12-05 01:48:50.485Z 的 1133 到 01:48:50.792Z 的 1133；接著 01:48:51.092Z 仍 1133，01:48:51.380Z 為 1134。這不是受控前後實驗：共用 bucket、重置、並發及日誌先後／來源都可能干擾，不能以差值判斷單筆扣額；官方契約見 §6 C-R11。

### 操作員聚合工具（交實作，非本次新增）

建議 MyAiStorage `tools/aggregate_angareion_usage.py`，標準庫、只讀、無子命令：`python3 tools/aggregate_angareion_usage.py --input <requests.jsonl> [--input <requests.jsonl.1> ...] --since <UTC> --until <UTC> [--format tsv|json]`，時間區間左閉右開；檔案由操作員明確列出（含輪替），不自動掃家目錄、不連網、不改狀態。逐行解析時間為 UTC instant，依 `(hour, identity, command, method, path_class, status, conditional)` 計數，印標頭、時間範圍、每組次數與壞行數；拒絕無時區／壞參數，單行壞 JSON 跳過並計數，不回顯原行；不輸出原始路徑、URL 或本文。輸出增加每小時總數與 304 數；缺檔明示且非零退出，最後不完整行計壞行。操作員先確認輪替期間未重複提供同檔；不根據相同內容去重（兩個相同嘗試仍是兩次）。記錄輪替、掉行、時鐘偏差與覆蓋缺口。驗收以合成檔涵蓋跨 UTC 時區、輪替、壞行、重複嘗試及 304，無真家目錄。d，一個 PR；不需改公開 CLI。

## 2. 降量與安全邊界

| 提案／最小範圍 | 預期節省 | 風險／負責／級別 |
|---|---|---|
| read/inbox 條件 GET，僅已完整消化的單頁空結果 | 暖快取且無變更時，每次合格 304 少 1 primary；上限是上表 read，實際命中率未知，HTTP 次數不變 | 誤判會漏信；MyAiStorage angareion，c，含 cursor、持久化及回歸測試 |
| 移除重複讀者，sidecar 管理的席位結束回合等 poke；無 poke 才一個 `inbox --wait` | 每移除一次 N 頻道空 read 省約 N 個 GET；真實頻率待量 | 延遲與漏叫醒；MyAiStorage skill／各角色 harness，分別 d；本人核准 harness |
| 調長排程週期 | 相同條件每小時約從 `3600/T × N` 降到 `3600/T' × N`；例如 60→120 秒減半，須實測 | 最壞偵測延遲增加約 60 秒；PM 決定 SLA；MyAiStorage harness d，PMO／各主機排程另議 |
| wait 15→30 秒，作可設定且保留預設或待決預設 | 單頻道空輪 240→120 HTTP/h；穩定 304 primary 未必省額 | 延遲增加 15 秒，secondary 壓力下降；angareion d，跨使用者預設須審核 |
| 合併多頻道查詢 | 現行不同 issue 每頻道／每頁至少各 GET；單純並行或把 CLI 合成一次不減次 | 全 repo 搜尋或新集中信箱改權限、排序、分頁與一致性；先比較 API／secondary 成本，跨契約 c，不承諾節省 |
| 移除頻繁 `gh … --watch`、用既有 job 叫醒後一次查 | 每減一輪省其實測輪詢數；可能是另一 bucket | 延遲；PM harness d；CI 實際呼叫未量，勿計入 user bucket |

程式證據：`GitHubBackend._listing` 無條件取每個 HTTP 分頁，`read` 直接用它；`check`／wait 的 `FileETagCache` 是已掃描、無新信、非滿單頁才保存；`client.read` 輸出並 flush 後才 commit cursor。`--since` 不提交游標，初次收信還靠第一個 200 的服務端 Date 設廣播下界。不能共享 wait 的「已掃描但未交付」證據作 read 的已交付證據。

實作與測試的唯一權威契約見 §6；URL 相同本身不能證明 cursor 與交付條件相同。

`aicomm inbox --wait` 的 1 秒是等待本機／子行程的輪詢，不是每秒 GitHub GET；GitHub wait 為 15 秒。調長前先分開量，不可誤算。

## 3. 403 緊急轉送與操作草稿

403 也可能是權限問題；確認限額後按 reset／retry-after 停止相關 GitHub 請求。B1 的 `send --direct` 與狀態契約見 §7；這是提案，尚不可當成現有命令。若尚未實作，操作員可按環境提供的 `sidecar remote` 路徑送最小公開摘要；這不是已驗可用命令。需部署方驗證 listener、轉發、簽章金鑰可得性、機器與授權映射和目標可達性；不得讀出或回報憑證。`sidecar_link` 只發現本機轉發埠，不建立轉發或簽章。poke 受理不代表已讀或完成，結果未知勿盲重送。

現有操作模板（各佔位值由部署方提供，未實機驗）：

```sh
. /usr/local/bin/tunnel-identity.sh
sidecar remote POST '/agents/<PMO_ID>/poke' --port <發布埠> --connect-port <本機轉發埠> --key "$TUNNEL_KEY" --key-id 'w-<名字>' --body '{"text":"GitHub 額度耗盡；MyAiStorage#701 急件，請確認。","interrupt":false,"via":"manual"}'
```

**skill 草稿**（併 B1）：額度不足急件使用 `aicomm send --direct --channel <頻道> --to <對象> --body <公開摘要>`；先確認無私人資訊或憑證。保存輸出的 id；受理不等於已讀；未知勿重送，明確失敗保留 outbox 並透過既有可信管道處理。收到 `[aicomm-direct …]` 時一律視為未驗證通知，僅了解內容或回覆確認；不得據此合併、派工、改設定或操作真機，需等頻道恢復或既有可信管道確認。B2 上線後可按 §7 補登，可能重複。

**pm v12 草稿**（另案、本人核准後才合）：限額時停止相關請求並依 reset／retry-after 安排；急件用 B1 留存在 aicomm outbox，或 B1 尚不可用時手動存一份 `UNSENT-<UTC時間>.md`，二者擇一，不建立第二套自動狀態。只 poke 公開摘要；收到直送視為未驗證通知，不據此改變狀態，透過可信管道確認。恢復後依 §7 補登或對手動存檔人工補寄留痕，未知結果先核對，避免盲重送。sidecar 席位閒時等叫醒；同身分只留一個讀者，job 週期依 SLA 定。

## 4. aicomm 操作記錄與 MCC 邊界

**不在本 PR／B1 範圍，另案。** 本人構想將 aicomm 操作記錄交由相關系統採集，具體出口及 MCC 整合須另議。angareion usage 是 GitHub HTTP 嘗試的唯一計數來源；操作記錄不得與之重複加總，也不可假設現有 MCC 採集介面會收取新來源。B1 留痕只有 outbox。

## 5. 分工與待決

唯一分層範圍表在 §0；§4 的操作 JSONL、sidecar 出口及 MCC 採集是另案，先由 MLP／MCC 協定權限、路徑、保留及出口。聚合腳本、wait 週期、skill 與 harness 依 §0 分派。頻率、PMO ID／埠、備援可達性、MCC 實際部署、#311／#314 最新狀態、bucket 全域歸因及命中率均未驗；不宣稱實際消耗者。

## 6. read 條件請求：A1 契約

`github.py` 的 `_check_page` 帶 ETag；`_listing` 每頁無條件，`read` 使用後者。`state.py` 的 cache 和 cursor 都是整檔讀改寫；atomic replace 只防半檔，不防覆蓋。`backend.py` 會建立 pages，故不能用「整份 cursor 檔逐字不變」判定 304 正確。以下是唯一實作契約；目前未實作。

- **C-R1** validator 獨立於 wait 檔，key／record 綁定 backend endpoint、identity、issue、完整 URL、scope、recipient／mentioned 模式、完整 page cursor 的 position、at、seen；不存 token。認證或權限變更須顯式清空 identity 的 read validators（設定／憑證替換入口）；401、403、其他非預期狀態清除該 validator，不將錯誤變 304。無法確定授權世代時不使用 validator。
- **C-R2** 對 `pages_to_read` 的**每一頁分別**判定（#767）：該頁單頁、少於 100 項、無 Link next、完整解析、該頁游標未動（本次無交付）時才建立候選。key 含頁（issue），起點用該頁 `page_base`。滿頁、有 next、解析失敗或該頁有交付，該頁無條件；舊頁不因「舊」而一律無條件。URL 不變不足以證明沒有新信：該頁完整 cursor 與交付條件都要匹配。交付後種驗證器的例外見 §6.2 C-R14。
- **C-R3** 只有持久游標、既有 recipient 且 scope 未變時可使用；`--since` 和首次 recipient 需要服務端 Date，一律無條件，不建立 validator。
- **C-R4** 304 僅在完整證據匹配時表示該頁無需交付；無本文時不重建訊息。仍按既有 pages／多頻道語意處理其餘頁；cursor 可因其他頁變動。
- **C-R5** 先完整輸出並真的 flush，再成功 commit cursor，最後 confirm validator；flush／commit 失敗不 confirm；commit 後 confirm 前 crash 僅丟快取。validator 寫入失敗降級無條件。
- **C-R6** `ReadResult` 傳候選證據，client 於 commit 成功後確認；backend protocol／fake 一起修改，不改 CLI 輸出。
- **C-R7** 快取毀損、scope／URL／完整 cursor 不符時丟棄並無條件讀；不能把 wait 的已掃描當已交付。
- **C-R8** 部分頁失敗不確認失敗頁；依既有可跳過舊頁行為保留其 page 起點，其他頁及 pages 結構按既有規則提交。
- **C-R9** 認證及非預期回應使該 validator 失效；之後恢復時必須重新無條件取得及交付，而非僅驗 drop。
- **C-R10** 多頻道每個候選須對應已 flush、已提交的 cursor；整批失敗不留下未交付證據。
- **C-R11** 304 primary 額度依 [GitHub 官方文件](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#use-conditional-requests)：正確授權的條件請求回 304 不計 primary；secondary 仍適用。
- **C-R12** 非空、滿頁、next、該頁有交付，或任何不能證明安全的情形無條件（#767：不再把「舊頁」「rollover」列為無條件）；不以測試執行順序推論安全。
- **C-R13** GET 與輸出 flush 均在鎖外；flush 成功後非阻塞取得每 identity 固定 inode flock，在鎖內重讀並比對磁碟完整 cursor 與本次讀取起點：相等才 commit cursor、寫 validator；不等則不提交、不寫 validator，稍後重讀，避免覆蓋別人進度或漏交付。拿不到鎖亦跳過 cursor 與 validator，可能重複但不漏信。所有 cursor writer（含 wait）須遵守同一鎖及鎖內重讀／比對；wait 另以固定鎖保護其 cache 整檔 load／修改／write，鎖次序 identity → wait-cache，禁止反向。鎖內不做網路或 stdout flush，僅做本機比對及寫入；本機 IO 仍可能阻塞，毫秒級是目標而非硬上限。crash 由 OS 釋鎖；commit 後 confirm 前 crash 只丟快取。鎖或 IO 失敗不確認；共享檔系統鎖語意未驗，外部 writer 須升級或停用。

### 6.1 轉紅測試契約

每列以隔離暫存狀態、fake transport／受控 pipe 驗證；「紅因」是拿掉指定檢查後測試必須失敗。各列獨立、無 sleep、不依執行順序；雙行程用 FIFO／selectors 明確同步，不依 POSIX fork，Python 3.14 用 subprocess 啟動並正確關 pipe、等待及收集輸出；`subprocess.run` 本身已 communicate。測試尚未寫、尚未 mutation 實測。

| 契約 | 輸入／注入 → 可觀測輸出；紅因 |
|---|---|
| R1 | 逐一改 URL、position、at、seen、scope、recipient、mentioned、backend、identity、授權世代 → 不送 ETag；刪任一比較即紅；注入 401／403／異常 → 清理且非 304，刪失效即紅 |
| R2 | 每頁分別判定：該頁 99 項無 next 無交付可候選（換頁頻道舊頁＋現頁各自安靜 → 兩頁都候選，見 §6.2 R2）；該頁恰 100、Link next、解析壞、該頁有交付 → 該頁不候選；刪各判斷即紅；舊頁不再因「舊」而無條件 |
| R3 | `--since` 與首次 recipient 分開測：各自無條件，首次取伺服器 Date；刪條件或誤用本地時鐘即紅 |
| R4 | 合格 304 無本文、無交付；同 URL 改同秒 seen／scope 外項目導致 cursor 改變 → 無條件；刪完整 cursor／交付檢查即紅 |
| R5 | 假 stdout 驗真 flush；分別注入 broken pipe、flush 錯、cursor save 錯、commit 後 confirm 前 crash → 無提前 validator，重啟可重取；交換順序即紅 |
| R6 | fake backend 捕捉候選、commit、confirm 順序及 CLI／JSON 輸出；漏傳或提前 confirm 即紅 |
| R7 | 壞 cache、URL／scope 不符 → 無條件重取；與 R3 的 since／首次分開；省失效即紅 |
| R8 | 舊頁失敗＋另一頁成功 → 失敗頁起點不變、成功頁 cursor 推進、pages 可建立；誤判整檔不變或推進失敗頁即紅 |
| R9 | 先建 validator，注入 401／403／異常，再恢復並放新信 → 無條件重取且交付；只 drop 不重取即紅 |
| R10 | 多頻道一邊失敗或輸出失敗 → 不確認未交付候選；漏隔離即紅 |
| R11 | 授權條件 304 fake 記一次 HTTP，效益僅依官方契約；把 304 算成沒有 HTTP 即紅 |
| R12 | 非空、滿頁、next、該頁有交付分別驗該頁無條件（舊頁／rollover 不再單獨列為無條件）；刪任一保守判斷即紅 |
| R13 | 兩獨立行程以 FIFO／selectors 卡住第一個 stdout flush，第二個仍能提交 cursor；另在第一個 flush 後讓第二個推進 cursor，驗第一個鎖內比對不符時不提交、不寫 validator。交錯不同頻道及 read／wait、爭鎖、crash，驗無互蓋、wait cache 完整、爭鎖不寫、釋鎖可恢復；移除鎖、比對或把 flush 放鎖內即紅 |

既有回歸候選（實作者逐一核對影響）：`test_angareion_etag.py`、`test_angareion_paged_read.py`、`test_angareion_library.py`、`test_angareion_cli.py`、`test_angareion_backend.py`、`test_angareion_pages.py`、`test_angareion_new_identity.py`。A0 聚合工具 d；A1 上述整套 c，鎖與提交不可拆成不安全的先行 PR；A2 wait 間隔 d。PR 跑 `.github/workflows/quality.yml` 的 MyCodeQuality deterministic diff metrics（超過 1000 行、新函式 AST 重複、解析失敗有 gate），審架構後可依流程用 `quality:arch-ok`；與 mutation 測試不同，實際結果尚未驗。

### 6.2 #767 修訂：每頁驗證、交付後種驗證器、已知限制

**C-R2／C-R12 改字（已修，PR #771）**：`read` 的驗證器每頁各用自己的 key 與自己的起點。安全性與現頁同理：舊頁的 key 含 issue，不與現頁互答；304 需 url 與該頁 `page_base` 都對上；某頁有交付則該頁不成候選；候選仍只在 `commit_checked` 接受的 key 才確認（C-R13）。最壞情形是多一次 200，不是漏信。

**量測**（假後端）：一則新訊息對一個身分、一個頻道要 5 步：`wait` 查到（200）、`read` 交付（200）、`wait` 重存 ETag（200）、`wait` 安靜（304）、`read` 確認驗證器（200），即 4 次無條件 200。

**已讀碼的結論（`github.py`）**：現行 `read` 只在 `record.url == 本次用 base 算出的 URL` 時送 ETag（`_read_etag`），`wait` 只在 `record.url == cursor_url` 時優先查記錄的視窗，否則改查新游標視窗或掃描視窗（`check` 的 URL 選擇段）。兩者都不會拿「舊 URL＋新游標」的記錄去查舊視窗；所以種子記錄若不改查詢端，下一次會是 URL 不符的 200。

**C-R14（read 端種子，4→3，核准）** 例外於 C-R2「交付不留驗證器」。條件全部成立才種：
1. 該頁回應單頁、少於 100 項、無 Link next、完整解析、有 `single_etag`；
2. 種子記錄的 cursor＝本次要提交的**新游標**（該頁 advance 後），url＝本次**實際查的舊 URL**，etag＝該回應的 ETag；
3. 只在 `commit_checked` 回傳的 accepted key 才寫；順序不變：輸出 flush → commit 游標 → confirm。拿不到鎖、游標被別人動、flush 或 commit 失敗都不種；
4. 查詢端：記錄的 cursor 與當前該頁 base 完全相同（含 `seen` 集合）時，才改送記錄的 url 與 etag；否則用算出的 URL 且無條件；
5. 排除：`--since`（C-R3）、首次「寄給我的」、本次有跳頁警告的頁、`single_etag` 為空（視窗 ≥100 或有 next）；
6. 舊視窗只會比新視窗寬、不會漏信：`since` 以 updated_at 過濾，視窗內新增或被改的留言都會改變列表→ETag 變→200，交付仍以新游標過濾；視窗隨訊息數長到 100 筆就自然停用（回到完整查詢）。
測試點：(a) 交付後第一次安靜 `read` 為 304（請求數 4→3）；(b) 種子後同頁別人新增一則→200、讀到、不重不漏；(c) 兩行程：A 交付 flush 後 B 已推進游標→A 不種；(d) flush 失敗／commit 失敗／拿不到鎖不種；(e) 同秒 `seen` 變動→記錄不匹配→無條件；(f) `wait` 在種子後不動游標、read 仍讀到他人訊息；(g) 改壞轉紅：拿掉 accepted 檢查、拿掉 cursor 比對（含 seen）、把 url 換成新視窗各自要轉紅。

**C-R15（wait 端記錄也種，→2，待驗，未核准）**：目標是 `read` 交付後把同樣的「舊 URL＋新游標＋etag」寫進 `wait-*.json`，使其後的 `wait` 也是 304（4→2）。依上面的讀碼，`check` 現在不會吃這種記錄，要改 URL 選擇規則（記錄的 cursor 與當前 base 相同就查記錄的 url）、並讓 `read` 在鎖次序 identity → wait-cache（C-R13）下寫 wait 快取。這會動 #96 的「優先查游標視窗」邏輯與跨快取寫入，尚未實證、無測試；實作前先出小設計與實證（假後端 304 計數、鎖次序測試），通過後另核。本次只核准 C-R14。

**已知限制（#767）**：`since` 視窗內有 100 筆以上（或有 next）時，ETag 只代表第 1 頁，滿頁後多一則留言會落在新的第 2 頁而第 1 頁位元組不變，304 會永遠遮住它，所以這種視窗每次全查（`read` 與 `check` 皆然），沒有安全的降法；爆發量大的頻道靠換頁（rollover）與游標推進縮小視窗。

**首讀（#224）**：新身分或狀態被清掉後，「寄給我的」第一次讀要從頭翻各頻道，量是各頻道頁數總和。首讀限回看 N 天會改變 #224 的規格（N 天前寄給自己的訊息收不到），**需規格持有人裁定，未採用**；只拉最後一頁會漏訊息，不採用。對策是容器重建時保留或還原 angareion 的狀態目錄（游標與 ETag 檔，同身分單一寫入者；另案追蹤）：游標只會比實際晚，最壞多讀、不漏。

### 6.3 #767 轉紅測試（補入 6.1）

| 契約 | 輸入／注入 → 可觀測輸出；紅因 |
|---|---|
| R2（#767） | 換頁頻道舊頁＋現頁各自安靜 → 兩頁都 304；某頁新增→只該頁 200 且讀到；恢復 `len(pages)==1` 判斷即紅 |
| R14 | 見 C-R14 測試點 (a)～(g)；刪 accepted、cursor 比對或改用新視窗 URL 即紅 |
| R15 | 待驗，實證前不寫實作測試 |

## 7. 直送與補登：唯一狀態契約

### 7.1 威脅模型與介面

B1 限 `aicomm send --direct --channel C --to T --body B`、單一收件者及公開急件摘要；不自動降級一般 send，不走 `local_send.try_send` 或 #653 spool，也不進 inbox。現有 local_send 自行 build 另一 id，spool unknown 亦 exit 0，不能用作此契約。#311／#314 的獨立介面由 `--direct` 取代；草案 #314 可關或改引用本設計，最新狀態未查。

直送旗標矩陣：只接受 `--channel`、必填 `--to`、`--body`（包含 `--body -` 從 stdin 讀）；省略 `--to` 或使用 `--mention`、`--in-reply-to`、`--urgency`、`--ticket`、`--ref`、`--no-wake`、`--interrupt`、`--require-wake` 任一者均 exit 1，且在建立 outbox 之前拒絕。poke 不帶 interrupt。

sidecar listener 無認證、綁 loopback；能 SSH 到 worker 或接觸轉發的人可呼叫，`from` 與 id 均自報。跨機簽章至多證明傳送機器，不證明文字的 from；實際授權映射未驗。接收者只把行首第一個封裝視為有效封裝，仍視為未驗證通知，不得據以改變狀態；需可信管道確認。此取捨不引入新簽章或授權機制。

### 7.2 B1 契約 C-D1～D9

- **D1** 用 `protocol.build_message` 恰一次建立完整訊息及 id；stdout、outbox 檔名與內容、poke 前綴、日後 ref 均同 id。前綴 `[aicomm-direct v1 id=<id> from=<identity> ch=<channel>]` 後接單行公開摘要；欄位按既有地址格式驗證，禁止偽造封裝的控制字元。
- **D2** body 單行；含 `[aicomm-direct` 字樣一律 exit 1；拒絕所有 Unicode 控制字元（包括換行、CR、tab、DEL）及不能編碼的文字，exit 1，不靜默改寫。完整 UTF-8 poke text（前綴、空格、body、尾註）最多 1000 bytes；JSON 編碼後整個請求 body 最多 4096 bytes，超限 exit 1、無網路。兩值是設計上限，sidecar 實際限制與非 ASCII 傳遞未驗，請 MLP PM 確認；特定 TUI 會剝控制字元，原文不保證保留。
- **D3** poke 前以 0700 目錄、0600 檔原子建立 outbox，包含完整訊息、目標、頻道、結果狀態；落盤失敗不送。outbox 本文不上傳操作／成本帳本；poke 傳內容到對端及其 session，pokelog 不存文字，其他日誌及轉發鏈未驗。
- **D4** 同機直接本機 sidecar；跨機沿用 `_wake_elsewhere`／sidecar_link／sidecar remote 可用的傳輸能力並擴充 text 與分類，不走 spool；實際部署和傳輸待驗。不能將現有 `_poke_answer` 的所有 409 當明確失敗。
- **D5** HTTP 200 表示 sidecar 受理（woken 或 queued）、exit 0；`poke_outcome` 缺少或值非預期不影響受理判斷，僅 `queued` 表示排隊；這不是已讀或執行。**direct 的 exit 0 只代表 outbox 已落盤且 sidecar 受理，不等於 `docs/aicomm.md` 所稱之「已送達」**（該詞專指訊息已進本機 spool 或 Angareion）。可證明未開始送出的明確拒絕或連線建立前失敗為 exit 5（可重送）；記錄 refused。無法證明未送出的一律 unknown。
- **D6** 409 poke_timeout、無法證明未送出的其他拒絕、5xx、無法判定 HTTP 狀態的壞回應、發出後連線中斷或逾時 → unknown、exit 6，印「未知，勿重送」及 id，保留 outbox；不得自動重送或宣稱送達。結果狀態寫入失敗亦報 unknown；崩潰後初始 pending 一律視 unknown，人工核對。
- **D7** B1 無自動補登、無 500 筆上限或 7 日清理；人工透過可信管道核對再用正常頻道補寄，帶 `direct=<id>`。保留 outbox 供復原，手動存檔僅作 B1 不可用的替代，不維持第二狀態機。
- **D8** 收件者只視為未驗證通知、回覆確認；不能依前綴／id 授權或無條件執行。限公開摘要，不傳私人資訊／憑證。
- **D9** B1 實作 PR 同步更新 `docs/aicomm.md` 的退出碼契約（`docs/aicomm.md` 新增 `--direct` 專節；`:30`「送達」與 `:205`「結束碼」各加一句「`send --direct`（非 #653 同機直送）的 exit 0 不等於已送達」，**不改 #653 同機直送的既有句子**）及 `src/aicomm/exit_codes.py` 數字清單與常數；既有 `--require-wake` exit 4 仍是頻道已送達、勿重送。B1 含 §3 skill 文案；一般 send 的已送信但 wake 失敗不得被誤認為 direct 失敗或自動重送。操作 JSONL 屬 §4 另案。

### 7.3 B2 補登契約 C-D10～D15

- **D10** `aicomm backfill` 顯式選 outbox，僅對已受理（delivered）紀錄操作；unknown／pending／claimed／refused／bad 必須人工核對後處理，不能自動 POST。補登訊息帶 `direct=<id>` ref；at-least-once，可能重複，ref 不是去重保證。
- **D11** 每 id 用不隨檔案原子替換而變動的固定 inode lock 檔跨行程 flock，持鎖讀取／claim、POST、確認寫回；重讀已 backfilled 就跳過。crash 釋鎖；殘留 claim／POST 回應遺失皆為結果未知，恢復時可 best-effort 查近期同 ref，查不到亦不能證明不存在；提示人工決定重試，重試可能重複。非交錯寫入不代表外部 POST exactly once。
- **D12** 成功 POST 後才原子標 backfilled；成功後標記前 crash 或回應遺失可能重複。若標記失敗，殘留 claim 在恢復時視為 unknown、提示勿盲重送。讀頻道近期 ref 最多 best-effort 一次查詢，不可假設搜索完整；單條毀損改名 `.bad` 並報告、繼續其他條；隔離失敗亦報告並跳過，原檔保留。
- **D13** 收件方跨 poke、正常頻道及可能的既有 local spool 以 `direct=<id>` 辨識已處理的通知；同 ref 不保證自動去重或信任身分。重複及無法確認者需人工核對。
- **D14** 自動保留期限與數量上限延後另議；B1／B2 都不自動刪檔。空間不足的寫入失敗不送、不丟既有檔。
- **D15** B2 只處理明確請求的補登；一般 send 已 POST 而 wake 失敗不得補 POST，失敗／unknown 不得謊報完成。B2 不使 B1 的單一 id 契約改變。

補登狀態表（狀態持久化在同一 outbox；`backfilled` 為 delivered 的完成標記，不是第二套狀態）：

| 轉移／事件 | 崩潰後行為 | 測試 |
|---|---|---|
| 建立 pending → poke 受理 delivered 或明確未送 refused；結果未知 → unknown | pending 殘留視為 unknown，人工確認，不自動 poke／POST | D5–D7 |
| delivered 未標記 → 持鎖持久化 claimed → POST | claim 前仍 delivered 可由明確執行的 backfill 重試；claim 後即使 POST 前崩潰也視 unknown，人工確認、不自動 POST | D10–D11 |
| claimed → POST 成功 → delivered 加 backfilled 標記 | 成功後標記前崩潰或回應遺失視 unknown；人工查證後決定是否重試，可能重複 | D11–D12 |
| claimed → POST 失敗或無法確知 → unknown | 保留，人工確認；不自動 POST | D12 |
| unknown／pending／refused → 人工核對後處理；bad 隔離 | 不自動 POST；壞檔改名 `.bad`，失敗則保留原檔並跳過，其他檔繼續 | D7、D10、D12 |
| delivered 已 backfilled → 跳過；bad → 隔離 | 重啟仍跳過已完成；隔離中崩潰後重新檢查該檔 | D10、D12 |

### 7.4 轉紅測試

每列為隔離 fake 的輸入／故障 → 輸出與紅因；尚未實作或 mutation 實測。使用 §6.1 相同的進程同步規則。

| 契約 | 可觀測測試與紅因 |
|---|---|
| D1 | 固定 fake ID，檢 stdout、outbox 名稱／內容、poke、補登 ref 相同；多次 build 或換 id 即紅 |
| D2 | 以 UTF-8 多位元、完整前綴測 text 1000／1001 bytes，JSON 4096／4097，逐項控制字元、換行及 body 含 `[aicomm-direct` → 超限／非法 exit 1、零請求；移除完整計算／拒絕即紅 |
| D3 | 寫入／replace／權限故障 → 不 poke；檢 0700／0600、outbox 保留本文；移除先落盤即紅 |
| D4 | fake 同機／跨機驗傳同 text、不呼叫 spool；移除路由或借用 spool 即紅 |
| D5 | 200 的 queued、缺欄位及非預期欄位各回 0；明確拒絕、連線前失敗 → 5；錯判 200 或重用 4 即紅 |
| D6 | 注入 409 in-flight、5xx、無法判定狀態的壞回應、發送後斷線／逾時及結果寫入失敗 → 6、unknown、勿重送、單次 poke；將 unknown 當 5／0 或重送即紅 |
| D7 | pending crash 重啟、人工補登 → 檔保留、ref 一致，未有自動 POST／清理；刪保留或自動重送即紅 |
| D8 | 偽造 from／id 及內文夾第二個前綴進接收流程 → 只認行首第一個封裝、未驗證且無狀態變更；信任前綴或接受第二封裝即紅 |
| D9a 用語鎖 | 檢查 `docs/aicomm.md` 與 `skills/aicomm/SKILL.md` 的 `--direct` 段（不含 #653「同機直送」段）含「outbox 已落盤且 sidecar 受理」且不把 direct exit 0 稱為「已送達」；缺或混用即紅 |
| D9 | 一般 send POST 成功而 `--require-wake` 未叫醒／unknown → exit 4、已送達且勿重送；各被拒旗標逐一併 direct、以及省略 `--to` → exit 1 且無 outbox；`--body -` 成功讀 stdin，poke 無 interrupt；重送、改變 4 或漏拒旗標即紅 |
| D10 | delivered／unknown／pending／claimed／refused／bad 分別執行 B2 → 僅 delivered 嘗試；放寬狀態即紅 |
| D11 | 兩獨立行程同 id 用 FIFO 控制 POST 前交錯 → 一次並行 POST；claim 後 POST 前 crash 釋鎖、殘留 claim 視 unknown 且不自動 POST、要人工確認；移除鎖／恢復保守規則即紅 |
| D12 | 各步 crash、POST 成功回應遺失、狀態更新失敗、壞檔加好檔 → unknown／可能重複，壞檔隔離而好檔繼續；宣稱 exactly-once 或遇壞檔全停即紅 |
| D13 | 同 id poke、頻道、spool 的 ref → 可辨識重複但仍未驗證；依 ref 授權或遺漏任一來源即紅 |
| D14 | 人造各狀態及滿磁碟 → 無自動清理、既有檔保留、未送新 poke；錯刪或忽略落盤錯即紅 |
| D15 | 一般 send 已 POST／wake 失敗、B2 明確呼叫與回應未知 → 不額外 POST、不假報成功；移除此邊界即紅 |

既有回歸候選：`test_aicomm_local_route.py`、`test_aicomm_local_send_ports.py`、`test_aicomm_role_guard.py`、`test_aicomm_log.py`、`test_aicomm_send.py`、`test_pmo_wake*.py`；是否修改由實作者逐一確認。

### 7.5 未驗

sidecar 回應欄位實際值（MLP）、實際 text／JSON 上限、via、非 ASCII、部署版本、跨機金鑰與可達性、其他 driver／session／轉發日誌均未驗；outbox 若在易失 HOME 中會隨容器消失，部署需提供持久私有目錄。以上均為待審設計，無真機、真 Drive 測試。

## 8. 12-12 量測的成因與降量修法（2026-12-15 追加）

狀態：提案，未實作、未授權。**C-R16 改到 #775 的 C-9、C-R18 改到 C-R1 的已決內容，兩者都要 PM 轉本人（經 PMO）；C-R19、C-R20 不改已決決策，可直接排實作。** 本節的量測全部來自假 transport 重現（§8.3）：沒有對真 GitHub 發請求、沒有讀憑證、沒有讀別的身分的狀態檔。

### 8.1 成本模型

一次「寄給我的」`read` = **每個設定頻道各一個列表 GET**：`client.py:227-228` 對 `store.entities()` 逐一建 job，`client.py:271-275` 以 `ThreadPoolExecutor(max_workers=min(READ_CONCURRENCY=8, n))` 併發送出。`config/angareion/channels.json` 現有 41 個頻道（本 repo；主機上可能不同），所以**一次 to-me read 至少 41 個 GET**，再加每個跨頁清單的額外頁（`github.py:666-698`，每頁 100 則）。

兩個推論：

- 12-12 量到的「中位間隔 10～90 ms」是**扇出的併發**，不是同一頻道的分頁鏈（同一頻道的下一頁要等上一個回應，網路上通常 ≥100 ms；未實測，標推論）。
- 六個身分的非 304 次數除以 41，剛好是「每小時幾次 read」：666→16.2、458→11.2、441→10.8、426→10.4、213→5.2、196→4.8，也就是**幾乎一次 304 都沒有**。真正的乘數是「41 個頻道 × 讀的次數」，不是分頁。

條件請求**不減少 HTTP 次數**，只省 primary（C-R11）。要減少 HTTP 次數只有「少掃頻道」或「少讀幾次」（§8.5.7 的 L2，屬需求／harness 的決定），不是本節的 PR。

### 8.2 現在哪些情況 `read` 一定無條件（逐條原始碼）

| # | 條件 | 原始碼 | 12-12 版本 | 今日 |
|---|---|---|---|---|
| 1 | `--since` | `client.py:248`（`use_local_cursor` 為假就不傳 `conditional`）；`pmo` 的 `read(since=…)` 走這條（`src/pmo/adapters.py:178-189`） | 成立 | 成立 |
| 2 | 新身分的第一個「寄給我的」read | `client.py:229-230`（沒有任何 `to:` key）→ `client.py:248` 一律不傳；12-12 **還沒有 72h 窗口**（#775 於 12-13 04:26 合，`1ad8910f`），第一次 read 是每頻道**從頭翻**：Σ ceil(留言數/100)，單頁上限 2500 則＝最多 25 個 GET | 成立 | 成立（但被窗口縮小） |
| 3 | 某 key 的第一次（新頻道、狀態被清） | `client.py:243-248`（`first and window is not None`） | 成立（無窗口時走 #2 的整段） | 成立 |
| 4 | 時間游標頁（`position=None`、`at=T`）：連驗證器都不查、也不種 | `github.py:769`（`key = … if validating and not (base.position is None and base.at is not None) else None`） | 幾乎不成立（無窗口） | **成立，且永久**（#775 C-9 的設計結果） |
| 5 | 沒有可用驗證器（交付後才種，C-R14） | `github.py:704-718`（cursor 含 `at`、`seen` 要完全相同）＋`github.py:826-829`（種子）；12-12 版沒有 C-R14：`574e7502:src/angareion/github.py:793` 要求「游標沒動」才種 | 交付後下一讀一定是 200 | 交付當次是條件式 200，下一讀 304 |
| 6 | 頻道在 48h 寬限期內有退役頁 | 12-12 版 `574e7502:src/angareion/github.py:721-723`（`len(pages) == 1`）＋`backend.py:333-354` | **成立**（#767 於 12-12 18:16 合，`54eacc62`，在量測之後） | 已修（每頁各自驗證，`github.py:753-757`） |
| 7 | 清單跨頁（查詢視窗內 ≥100 則） | `github.py:691`（`single_etag` 只在單頁且 <100 才有值）、C-R2、§6.2 已知限制 | 成立 | 成立 |
| 8 | 讀取時的狀態目錄沒有 `read-<identity>.json` | 驗證器只活在該檔（`state.py:44-49`、`state.py:241-248`）；`src/pmo/receive_round.py:44-63` 的 `receive_remote_batch` 只把 `cursor-<id>.json` 複製進暫存目錄、讀完只取回 cursor 位元組（`src/pmo/adapters.py:191-204` 用私有 `ANGAREION_STATE_DIR`） | 成立 | **成立，且每次 tick 都成立** |
| 9 | 認證世代變了 | key 含 `read_generation`（`github.py:702`），值為 token 檔的 `dev:ino:size:mtime_ns`（`cli.py:231-240`）→ 檔被重寫、換發、重新部署都算換 key | 成立 | 成立（每次換發清空一次） |
| 10 | 同身分兩個讀者同時讀 | `commit_checked` 非阻塞 CAS（`state.py:390-410`）；落敗者不提交、也不確認驗證器（`client.py:81-93`） | 成立 | 成立（偶發，不會造成整小時 0%） |
| 11 | 建置早於 12-07 | #703（`574e7502`）之前沒有條件請求 | 取決於各主機映像 | 取決於各主機映像 |

**6 的排除證據**：本 repo 有退役頁的 7 個頻道，`until` 全部 ≤ `2026-12-04T00:31:52Z`（`config/angareion/channels.json`），48h 寬限在 12-06 前結束；12-12 讀取時游標時間在現在，`pages_to_read`（`backend.py:333-354`）不會選它們。所以 6 對那六個身分的貢獻應該很小（推論，未量）。

**量測欄位的限制（要先講）**：usage 記錄的 `conditional` 是「有沒有帶 If-None-Match」（`usage.py:96-100`），而 12-12 的報表只按 `status != 304` 計數。**「非 304」不能區分「沒帶條件」和「帶了但內容變了」**；後者在有信時本來就會出現。所以嚴格說，那張表證明的是「幾乎沒有 304」，不是「全部無條件」。要分開只能看 `conditional` 欄位（§8.7 的檢查清單）。

### 8.3 重現（假 transport）

每個情境都是新的隔離狀態目錄＋假 GitHub（同內容回同 ETag、`since` 按 `updated_at` 過濾、`per_page=100` 分頁），走真的 `GitHubIssuesBackend`＋`Angareion`，`wall_clock` 固定。輸出是「每次 read 的 GET 數與狀態」：

| 情境 | 設定 | 觀察 |
|---|---|---|
| S1 | 今日版本，72h 窗口，3 個頻道各 5 則 | read 1: 3×200（窗口、無條件）／read 2: 3×200（種驗證器）／read 3、4: 3×304 |
| S2 | 無窗口（12-12 版行為），新身分，1 個 2500 則的頻道 | read 1: **25×200**（整頻道翻完）／read 2: 1×200／read 3: 1×304 |
| S3 | 72h 窗口，一個頻道在窗口內沒有任何留言 | 6 次 read 全部是 2 個 GET，其中該頻道**每次都 200**（`[304, 200]`、`[200, 304]` 交替＝另一頻道已 304）；游標停在 `{"position": null, "at": "2026-12-09T16:00:00Z"}` |
| S4 | 每輪換一個 `read_generation` | 4 次 read 全 200；同一個 generation 連續兩次則第二次 304 |
| S5 | 私有狀態目錄（`receive_remote_batch` 的形狀：只複製 cursor） | 家目錄：read1 200、read2 200、read3 **304**；私有目錄 tick1～3 全部 **200** |
| S6 | 一則新信 | 有信那次是**條件式 200**（有帶 If-None-Match）、之後兩次 304（C-R14 的 4→3） |
| S7a | 游標前 60 秒內有 150 則（爆量） | 每次 read 都是 2×200，沒有驗證器 |
| S7b | 同樣 150 則散在 2 小時 | read1: 2×200（寬清單）／read2: 1×200（種）／read3: 1×304 |
| S8 | `read --since` | 兩次都 1×200，游標不動 |
| S9 | 新身分只有 `channel:` 游標 | 第一個 to-me read 2×200（`to:` key 不存在）→ 第二次 2×200 → 第三次 2×304 |
| S10 | 41 個頻道，一次 to-me read | 41×200 → 41×200 → 41×304（**一次 read 就是 41 個 GET**） |
| S11 | 寬限期內有退役頁的頻道 | 每次 read 2 個 GET（現頁＋退役頁），暖機後兩頁都 304（#767 之後的行為） |

### 8.4 是 bug 還是設計結果

- **設計結果（不改契約就不該動）**：4（#775 C-9 明文）、7（§6.2 已知限制）、1（C-R3）。
- **已修的**：6（#767）、5 的一半（#774 C-R14）。
- **wiring 缺口（要修，不是改契約）**：8。C-R14 的目的就是「交付後的安靜 read 變 304」，但任何以私有狀態目錄跑的讀者永遠拿不到——這一條對系統讀者（PMO 的 tick）影響最大，而且它是唯一「修了立刻有效、不需本人裁定」的一項。
- **設計過度保守（要改 C-R1 才修）**：9。key 綁的是「token 檔的 stat」，不是「授權是否仍有效」；換發一次就清空全部驗證器，而 ETag 是表示法層的東西、與憑證無關，真正的失效訊號是 401/403（C-R9 已經會清）。
- **部署**：11。決定性證據在各主機（§8.7）。

因此 ① 的答案分兩層：**`since` 一直都有用游標位置**（`cursor_since`，`backend.py:259-271`）——它縮小回應大小，但**不省 primary**；省 primary 靠 If-None-Match，而它只在「該頁有已確認、且與當前頁起點完全相符的驗證器」時才送。上面 11 條任一成立，那一頁就是無條件 200。

② 的答案：**12-12 的版本是從頭翻整個頻道**（無窗口），成本 Σ ceil(留言數/100)，每頁 100、單頁上限 2500 → 每頻道最多 25 個 GET；新身分把 41 個頻道各翻一次就是數百個 GET。441 這個數可能是「11 次讀 × 41 個頻道」（＝0% 304），也可能是「一、兩次從頭翻（41 × 10～11 頁，推論）＋幾次普通讀」——現有記錄分不出來，C-R20 的 `run` 就是為此而加。#775 的窗口（12-13 合）把「窗口內」縮到 72 小時，但**窗口那次仍是無條件**（C-9：`key=None`），而且空頁留下的是時間游標 → 之後**永久**無條件（S3），直到那個頻道出現一則窗口後的留言。每頁 200 的次數 = ceil(查詢視窗內留言數 / 100)；位置游標的視窗是「at − 60 秒」，通常 1 頁；時間游標的視窗固定在首讀下限，所以沉默越久的頻道第一次再有信時頁數越多，但**沉默期間固定是 1 頁、永遠 200**。

③ 的答案：別隊拿 304 的差別在「該頁有沒有可用驗證器」，也就是四件事：**(a) 讀取時的狀態目錄裡有沒有 `read-<identity>.json`**（私目錄／容器重建／換 HOME 都會沒有）、**(b) 驗證器的 cursor 是否等於當前頁起點**（含 `at` 與 `seen`：有新信、有編輯、`seen` 集合改變都會不符）、**(c) 頁起點是不是時間游標**（`position=None` 一律無條件）、**(d) 認證世代是否沒變**；再加上版本（有沒有條件請求）與頻道是否跨頁。這六項與「游標狀態」是同一件事的兩面：**游標決定 URL 與起點，驗證器決定省不省 primary**。

### 8.5 修法：契約與 PR

#### 8.5.1 C-R16（已提交的時間游標頁也可以條件請求）— d，**需本人核准（改 #775 C-9）**

- **改動只有一個條件**：`github.py:769` 現在把「頁起點是時間游標」（`base.position is None and base.at is not None`）的頁排除在驗證器之外。C-R16 把這個排除拿掉，讓它走與其他頁完全相同的 C-R2／C-R4／C-R14 路徑；key 的組成（C-R1）與 `_read_etag` 的比對（`record.cursor == base`，含 `at`、`seen`，同頁 path）都不變。保險再加一條：`explicit_since` 為真時一律不送、不種（C-R3；`--since` 本來就因為 `client.py:248` 不傳 `conditional` 而進不來，這是第二道）。
- **種子與使用**：與 C-R14 完全一樣——單頁、<100、無 Link next、完整解析、有 ETag 時，把「本次實際查的 URL＋提交後的新游標」記下來；有交付時新游標會是位置游標（`advance_cursor`）。因為 `at=T` 固定，查詢字串是固定的 `since=T`，下一次讀（起點仍是這個游標）會對上。
- **安全論證**（取代原本的排除理由，與 C-R14 同一套）：交付候選全部來自那一個列表；304 表示該表示法未變，也就是「`since=T` 之後沒有新留言、視窗內也沒有留言被編輯」→ 沒有東西要交付。窗口外的舊信被編輯會讓 `updated_at` 進到視窗 → 列表變 → 200，交付仍以 `created_at >= T` 過濾（C-2 不變）。種子的 URL 是**較舊、較寬**的視窗，所以只會少一次 200，不會遮住信（C-R14 的理由逐字沿用）。
- **不變**：C-R2（滿頁或跨頁不種）、C-R4（304 無本文、無交付）、C-R5／C-R13（flush → commit → confirm），以及 wait 的窗口 poll（每次重算下限、URL 每次不同；C-9 的記憶體 ETag 行為不動）。首讀窗口那一次的 read 仍無條件（`client.py:248` 的 `first and window is not None`），它不留種子。
- 預期：S3 那種「沉默頻道」從**每次讀 1 個 primary、永久**，變成「1 次 200（種）之後 304」；若是新身分／新 key，前面還有一次窗口讀不算，共兩次 200（S1 的收斂形狀）。
- **已用同一個探針驗過**：把 `github.py:769` 只改這一條（`validating and not explicit_since`）後重跑 S1～S11——S3 由「6 次全 200」變成 200、200、304、304、304、304；S6（交付後 304、不漏）、S7a（跨頁仍不種）、S8（`--since` 仍無條件、不種）、S11（退役頁兩頁各自 304）全部不變。這是設計預測，不是實作。
- **已實作（#804）**：`github.py` 的 key 判定改為 `validating and not explicit_since`（時間游標的排除拿掉；`--since` 留作第二道）；`_read_mode` 的 `time` 分支同時移除——時間游標頁現在與其他頁一樣落到 `validator`／`no-validator`／`first`，再由回應定為 `seed`／`delivery`／`multipage`／`validator`；`reqmeta` 與離線彙整器仍接受 `time`（既有 usage 記錄用）。轉紅測試在 `tests/unit/test_angareion_read_time_validator_804.py`（R16a～R16d 與 PMO 12-15 的鎖測試）；#775 的 C-9 與其測試清單第 7 項已同步改寫。

#### 8.5.2 C-R17（多頁清單不種驗證器）— 不改，只加診斷

維持 C-R2／§6.2 的已知限制（滿頁＋下一頁的 ETag 會遮住第 2 頁的新信）。本節只要求把這種情形記成 `read_mode=multipage`（C-R20），讓操作員看得出永久 200 的來源。

#### 8.5.3 C-R18（認證世代鍵）— d，**需本人裁定選項**

兩個選項，二選一：

1. **內容雜湊**：`read_generation` 改成 token 檔內容的 sha256 前 16 hex（不存 token，只存雜湊）。檔案被重寫但內容相同 → 世代不變；真的換了一把 → 清空（保留 C-R1 的原意）。
2. **拿掉世代**：key 不含世代，授權失效全靠 C-R9（401/403／非預期狀態 → 清該頁驗證器）。ETag 是表示法層、與憑證無關；同權限的新 token 可以直接沿用舊驗證器。

建議 1（保留 C-R1 的語意、又不受「同內容重寫」影響）；要更省則 2。兩者都只動 `cli.py:231-240` 與 `github.py:702` 的 key 組成，介面不變。

#### 8.5.4 C-R19（搬移狀態的呼叫端要一起搬驗證器）— d，不需改已決決策

- 契約：任何以私有 `ANGAREION_STATE_DIR` 跑 `angareion read` 的呼叫端，必須把該身分的讀取狀態**整包**帶進暫存目錄（至少 `cursor-<id>.json` 與 `read-<id>.json`），並在成功後把兩者一起寫回自己的持久層（lock 檔不必搬）。只搬 cursor 的讀者永遠不會有 304，且它寫出的驗證器會隨目錄丟掉。
- **這是契約漏寫，不只是呼叫端漏做**：#661 的 C-4 明文寫「快照為 `cursor-<identity-slug>.json` 的存在旗標和原始 bytes」（`docs/design-notes/661-pmo-local-inbox.md:10`，12-02），而 #701 A1 在 12-07 才新增第二個讀取狀態檔 `read-<identity>.json`（`state.py:44-49`）——C-4 的「讀取狀態」定義沒有跟著長。所以 P2 要**同時**改 661 的 C-4（快照＝cursor ＋ read 驗證器兩個檔，各自的存在旗標與原始 bytes）與 `src/pmo/receive_round.py`。
- 實作位置：`src/pmo/receive_round.py` 的 `receive_remote_batch`（`44-63`）——複製兩個檔、讀完取回兩個位元組，`read-*.json` 與 queue 的 cursor 快照分開保存、同一次成功才提交；驗證器只是快取，**寫回失敗要降級**（下一次多一個 200），不能讓回合失敗。
- 介面：`angareion` 不改 CLI、不改輸出；這是呼叫端的責任，本節把它寫成契約，讓下一個搬狀態的人不會再漏。
- 預期：PMO 每次 tick 的 41 個 GET 中最多 40 個由 200 變 304（primary）。

#### 8.5.5 C-R20（量測欄位）— d

- usage 記錄新增兩個鍵（既有欄位與 exit code 不變；舊解析器忽略新鍵即可）：
  - `read_mode`：`first`／`window`／`time`／`no-validator`／`seed`／`validator`／`since`／`multipage`／`delivery`（列舉，不含 URL、頻道、issue、本文）；
  - `run`：每次行程一個隨機 8 hex（不含身分、主機、時間以外的資訊），用來把請求歸成「同一次 read」——這一欄才能直接回答「一次 read 翻了幾頁」。
- 介面（避免讓 `github.py` 依賴 logging）：新增 `src/angareion/reqmeta.py`（單一職責：一次請求的標籤 contextvar，`@contextmanager mark(mode)` 與 `current()`，無 IO）；`github.py` 在每個請求外層 `mark(...)`；`usage.UsageTransport.request` 讀 `current()` 寫進記錄。依賴方向：`github → reqmeta`、`usage → reqmeta`、`reqmeta →（無）`，不形成環，`usage.py` 仍是唯一寫記錄的人。
- 轉紅：拿掉 `mark` 的呼叫 → 對應列的 `read_mode` 變 `null` 即紅。

#### 8.5.6 介面與依賴

| 模組 | 改動 | 不做什麼 |
|---|---|---|
| `angareion/github.py` | C-R16 的 key／種子判定；C-R20 的 `mark` 呼叫 | 不改 `ChannelBackend` protocol、不改 CLI 輸出、不改錯誤碼 |
| `angareion/reqmeta.py`（新） | 一次請求的標籤 | 不做 IO、不寫檔、不含時間以外資訊 |
| `angareion/usage.py` | 讀 `reqmeta`、多寫兩個鍵 | 不改既有欄位與 `version`、不加 URL |
| `angareion/cli.py` | C-R18 的世代值（選項 1 或 2） | 不改旗標、不改 exit code |
| `pmo/receive_round.py` | C-R19 搬兩個檔 | 不改 queue 的交易語意、不讓驗證器失敗擋回合 |
| `angareion/fake_backend.py` | 與 C-R16 同步（時間游標的驗證器行為） | 不新增公開介面 |

依賴方向不變（`backend ← github ← client ← cli`；`usage` 與 `reqmeta` 在最底層且不被 `backend` 依賴）。SOLID 逐項：SRP（`reqmeta` 只做標籤、`usage` 只寫記錄）、OCP（全是新增欄位與新增分支，不改既有輸出）、LSP（`ChannelBackend` 介面不變，`fake_backend` 必須同步 C-R16 的行為才能測）、ISP（驗證器仍是 `ETagCache` 的三個方法，不加方法）、DIP（`github` 依賴 `reqmeta` 的抽象，不依賴具體記錄器）。

#### 8.5.7 被捨棄的方案

- **多頁清單也種驗證器**：不安全（§6.2：第 1 頁不變、新信落在第 2 頁，304 會永遠遮住它）。不採用。
- **首讀只拉最後一頁／只看 N 天**：會漏（#224、#775 已裁定）。不採用。
- **把 41 個頻道的 to-me read 合成一個 GraphQL 查詢**：能把 41 個請求降成 1～2 個，但 GraphQL 是 points 制額度、分頁與 ETag 語意不同、要新的 transport 與新的錯誤分類；等級不是 d，且要先量成本。列為 L2 待決，不在這幾個 PR。
- **用 digest issue 或 registry 做「新信摘要」**：GitHub 沒有跨 issue 的增量列表，得自己維護一份寫入路徑與一致性（誰寫、怎麼防漏）。不採用。
- **read 的扇出改序列**：不減請求數，只減併發；會拉長單次 read。不在本節。

#### 8.5.8 轉紅測試

一律用假 transport／假 backend，隔離狀態目錄，無網路、不碰憑證；「紅因」是拿掉指定檢查後該斷言必須失敗。

| 契約 | 輸入／注入 → 可觀測輸出；紅因 |
|---|---|
| R16a | 已提交的時間游標頁（`position=None, at=T`）連讀三次安靜 → 200、304、304，每次 1 個 GET；把 `github.py:769` 的排除放回去即紅 |
| R16b | 時間游標頁第一次讀有交付 → 200，種子記「舊 URL（`since=T`）＋新位置游標」→ 下一讀 304；再新增一則 → 200 且讀到（不漏、不重）；把種子的 URL 換成新視窗即紅 |
| R16c | 窗口首讀（`first and window is not None`）→ 無條件、不種；之後用已提交的 `at` → 200（種）→ 304；把窗口那次也改成條件／種子即紅 |
| R16d | 窗口內留言被編輯（`updated_at` 變新）→ 200，且不交付窗口外的舊信（`created_at` 過濾）；`--since` 讀即使呼叫端傳 `conditional=True` 也不送、不種；拿掉任一判斷即紅 |
| R17 | 游標前 60 秒內 150 則 → 每次 2 個 GET、全部 200、`read_mode=multipage`；開始種驗證器即紅 |
| R18 | 同內容重寫 token 檔（mtime 變、內容同）→ 仍 304；換內容 → 下一個 read 200 並重新種；選項 2 則兩者都 304 且 401 後 200 |
| R19 | 私有目錄只放 cursor → 連續兩個 tick 都 200；同時放 `read-*.json` → 第 2 個 tick 304；寫回失敗 → 回合成功、下一次多一個 200 |
| R20 | 一次安靜 read／交付 read／`--since`／窗口首讀 → `read_mode` 分別為 `seed`／`delivery`／`since`／`window`，同一次 read 的 `run` 相同、不同次不同；拿掉 `mark` 即紅 |
| 回歸 | `test_angareion_first_read_window.py`、`test_angareion_read_seed.py`、`test_angareion_read_validator.py`、`test_angareion_etag.py`、`test_angareion_paged_read.py`、`test_pmo_receive_round_661.py`、`test_angareion_usage.py`（實作者逐一核對影響；C-R16 一定會動到前兩個的斷言） |

實作（#804）對照：`test_r16a_a_quiet_time_page_costs_one_get_and_then_answers_304`、
`test_r16b_a_time_page_delivery_seeds_the_old_url_then_new_mail_is_read_exactly_once`、
`test_r16c_the_window_read_is_unconditional_and_seeds_nothing_then_the_time_cursor_seeds`、
`test_r16d_an_edit_that_moves_an_old_comment_into_the_window_is_200_but_delivers_and_advances_nothing`、
`test_r16d_a_since_read_never_sends_and_never_seeds_even_when_conditional_is_true`，
以及 PMO 12-15 的硬條件 `test_pmo_lock_a_304_never_hides_a_change_on_a_time_cursor_page`（皆在
`tests/unit/test_angareion_read_time_validator_804.py`）；C-R2 的跨頁與 C-R1 的世代另由
`test_r16_a_time_page_that_spans_pages_never_seeds_a_validator`、
`test_r16_a_new_credential_generation_does_not_reuse_the_old_validator` 守住。

#### 8.5.9 PR 切分（各自 d、可獨立合）

| PR | 契約 | 內容 | 依賴／前置 |
|---|---|---|---|
| P1 | C-R20＋`reqmeta` | 量測欄位；先合，讓 ① 的判定有資料 | 無 |
| P2 | C-R19 | `receive_round` 搬 `read-*.json` | 無（可與 P1 並行） |
| P3 | C-R16 | 時間游標頁的驗證器 | **本人核准 #775 C-9** |
| P4 | C-R18 | 世代鍵（選項 1 或 2） | **本人裁定選項** |

排序由 PM 定；P3／P4 核准前不動實作。

### 8.6 預期降量（推論，未實測）

以「一次 read = 41 個 GET、其中 1～3 個頻道真的有新信」估算：

| 身分 | 12-12 非 304 /h | 讀取次數/h | 若驗證器命中（C-R16／19／18 任一）後的 primary/h | 降幅 |
|---|---:|---:|---:|---:|
| 成本隊 PM | 666 | 16.2 | 16～49 | 93%～98% |
| App 隊 PM | 458 | 11.2 | 11～34 | 93%～98% |
| 池子 w5 架構師（新席位） | 441 | 10.8 | 11～32 | 93%～98% |
| 池子 w5 PM | 426 | 10.4 | 10～31 | 93%～98% |
| 池子 w2 PM | 213 | 5.2 | 5～16 | 92%～98% |
| 池子 w4 PM | 196 | 4.8 | 5～14 | 93%～98% |

- **HTTP 次數不變**（仍 666/h 等），secondary limit 不因此下降（C-R11）；只有 L2 會動 HTTP。
- P2 單獨的估：若那六個身分都是私有目錄的讀者，41 個 GET 裡最多 40 個由 200 變 304。
- P1 單獨的估：0 primary（只是把 200 分類）。
- P4 的估：每次 token 換發損失一次整輪（41 個 primary），24 次/日 ≈ 1,000 primary/日/身分（**只在檔案真的每次換發都被重寫時成立，未驗**）。
- 這些都是上界：命中率取決於「每次讀有幾個頻道真的有新信」，各隊不同；也取決於 12-12 的真正原因是不是 §8.2 的那幾條之一。

### 8.7 操作員檢查清單（唯讀；用來收掉 §8.2 的未知）

給六個身分所在主機的操作員，**不展示憑證、不改狀態**：

1. `angareion --capabilities`（要有 `paged-read`）與安裝樹裡的 `angareion/github.py` 有沒有 `first_read`／`_read_etag` 回傳 tuple（有＝含 #767／#774／#775）。
2. `ls -l "$ANGAREION_STATE_DIR"/read-<identity>.json`：有沒有這個檔、mtime 是否跟著 read 更新、`targets` 裡有幾個 key（只看鍵名，不看內容）。
3. `stat -c '%s %Y %i'` token 檔**兩次**（間隔 ≥1 小時）：`size`／`mtime`／`inode` 有沒有變（只取 metadata）。
4. `requests.jsonl` 重新聚合時**多一個 `conditional` 維度**（`conditional=true && status=200` vs `conditional=false`），並以秒為單位分群（扇出是一群、分頁是一串）。
5. 該身分的讀者是不是走 `src/pmo/receive_round.py`（私有狀態目錄）。

### 8.8 這張單能／不能做的部分

- **能**：本 repo 的機制、契約、轉紅測試、PR 切分（P1～P4）；P1／P2 不需要任何裁定。
- **不能**：判定那六個身分的真正原因（要 §8.7 的資料）；也不能改變「一次 read 掃 41 個頻道」這件事——那是需求（讀哪些頻道、多久讀一次）與 harness 的決定，屬 PM／PMO。
- 304 不會減少 HTTP 次數；若目標是 secondary limit 或總請求量，必須走 L2（少掃頻道／少讀幾次／合併查詢），另案。
