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
