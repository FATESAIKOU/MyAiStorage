# #701 GitHub API 用量與降量設計提案

狀態：2026-12-06 提案，待非作者審查、PMO 帶本人看過；不授權實作。範圍是量測、降量、403 備援及跨 repo 記錄契約。沒有對真機發 poke、沒有讀憑證。

## 1. 量的是什麼

`$ANGAREION_STATE_DIR/usage/requests.jsonl`（預設 `~/.local/state/angareion/usage/requests.jsonl`）每列是一個 HTTP **嘗試**，含失敗、重試與 304；`at` 為 UTC，`identity`、`command`、`method`、`path_class`、`status`、`conditional` 用來分組。`ratelimit_used` 是回應所見整個 bucket 的累積值，絕不能加總或當作該列的消耗。認證正確的條件 GET 回 304 不扣 primary 額度，但仍是 HTTP 請求，可能計入 secondary limit；200、403 或沒有回應不能一概推成各扣一次。[GitHub 文件](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api#use-conditional-requests)。

本機唯讀聚合，2026-12-03 17:33:28Z 至 12-06 15:25:53Z，現存一檔 11,794 筆、唯一 identity `myaistorage-pm-w1`，不是所有主機、不是完整歷史。`read/GET/issue_comments` 為 10,897（200: 10,860、403: 36、502: 1），全部非條件；另 `read/GET/other` 286。`log/GET/issue_comments` 170（304: 74、條件 200: 2、非條件 200: 94），另 `log/GET/other` 290；前述 394 是只算非條件 200，完整 log 是 460。`send/GET/issue` 78、`send/POST/issue_comments` 73。403 共 45；本次統計比派工時多 6 列。範例，以下均是嘗試數、UTC 整點分桶，不代表整個 bucket：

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

實作約束：只對一般持久游標讀取使用獨立 read validator；key 必含後端／身分／issue／完整 URL（含 `since`）／recipient 或 mentioned 模式及精確 cursor（position、at、seen），隔離授權範圍。只有所有分頁已驗證為單頁且未滿、已完整解析，且**對應輸出 flush 與 cursor commit 成功後**，才原子持久化「在此 committed cursor 上已完整讀完」的 validator；無法確保先後、快取毀損、cursor／scope／URL 改變即無條件 GET。先提交 cursor 再建立 validator，崩潰只造成多取，不可反過來。多頻道 partial failure 不留下未交付的成功證據；並行讀寫需防過期覆寫，爭用或無鎖時降級無條件。304 僅在證據仍匹配時表示此頁無新增、游標不動；304 沒有本文不可憑它重建訊息。`--since`、首次 recipient／需 Date、滿頁、next link、舊 issue rollover、憑證權限變化一律無條件或失效；不把不同查詢的 ETag 混用。測試 broken pipe、commit 失敗／崩潰、同秒 seen、翻頁第 2 頁新增、異 scope／URL、首次 Date、重啟與競態。用測量結果決定是否值得擴展，避免為了 304 犧牲可靠性。

`aicomm inbox --wait` 的 1 秒是等待本機／子行程的輪詢，不是每秒 GitHub GET；GitHub wait 為 15 秒。調長前先分開量，不可誤算。

## 3. 403 緊急轉送：現有可用路徑與草稿

GitHub 403 未必是額度（權限亦會 403）；以回應與 reset／retry-after 辨識，額度不足時停止 GitHub 請求至允許重試，429 同理。先將完整待寄內容存持久私人工作目錄 `UNSENT-<UTC時間>.md`（安全權限、唯一名稱避免覆蓋）；poke 只帶可公開的最小急件摘要、工單 id 與「GitHub 限額，請處理」；不要放私人資訊、憑證或假設 PMO 能讀另一主機的本機路徑。poke 是實際文字輸入，不是 GitHub 信；送達不等於已處理，逾時結果未知，先查狀態／poke id，勿盲目重送。

現有跨機命令模板（**只供操作員依環境填入已知目標，不曾實機測試**；`<PMO_ID>`、`<發佈埠>`、`<本機轉發埠>`、`<名字>` 由環境提供；key 是路徑，不印內容）：

```sh
. /usr/local/bin/tunnel-identity.sh
sidecar remote POST '/agents/<PMO_ID>/poke' --port <發佈埠> --connect-port <本機轉發埠> --key "$TUNNEL_KEY" --key-id 'w-<名字>' --body '{"text":"GitHub 額度耗盡；MyAiStorage#701 急件，請處理。","interrupt":false,"via":"manual"}'
```

`--port` 簽入目標發布埠，`--connect-port` 是本機轉發埠；同號可省後者。需 tunnel、遠端 listener、簽章權限及正確 ID，均未驗；不建立 tunnel、不讀 key。退出 0 是 sidecar 2xx，1 拒絕，2 參數，3 傳輸結果可能未知，4 簽章失敗；不保證對方已閱讀。同機可對已知 loopback 本機 listener `POST /agents/<PMO_ID>/poke` 發同一 JSON，不需 GitHub；端口須由環境提供。側寫記錄見 §4。`sidecar_link` 只找本機轉發埠，現有 `_wake_one` 固定 `WAKE_TEXT` 且依送信成功後才呼叫，不能提供這份急件內容或獨立喚醒。

建議採 #311／草案 #314 的獨立 `aicomm wake` 方向，先核對該 PR 最新行為，避免重複實作；須明定自訂安全 text、目標、同機／跨機授權、結果與不送 GitHub 信，並審閱中斷／重試與 #314 是否足夠。不是現有命令，不把它當已可用。

**擬補 skill 文字（待核准後改 `skills/aicomm/SKILL.md`）**：
> 遇 GitHub 額度耗盡且有急件，先在持久私人工作目錄存 `UNSENT-<UTC時間>.md`，保留收件者、頻道及原訊息；用環境提供的 sidecar 直接 poke PMO，text 只放公開工單 id、急件必要摘要及 GitHub 額度不足。poke 不等於信件或處理完成；查結果，不確定不盲重送。按 reset／retry-after 等待；恢復後用正常 aicomm 補寄並附「先前由 poke 緊急通知」及識別資訊，記下送出結果，避免重複；失敗保留 UNSENT 並升級。無急件不 poke、不重試刷額度。

**擬加 `atelier/worker-team/pm/v12` 條文**（只有草稿，harness PR 經 PMO 送本人核准）：
> 偵測到 GitHub primary／secondary 限額時停止相關請求，按服務端 reset／retry-after 排下一次叫醒。給 PMO 的內容先存持久目錄的唯一 `UNSENT-<UTC時間>.md`，記頻道、收件者、待寄內容及狀態；急件按 aicomm skill 以最小公開摘要直接 poke PMO 並記結果，不能到達則走環境既有升級路徑。恢復後核對是否已寄，再補寄正常信留痕；回報送出 id、保留待確認紀錄，未知結果不盲重送。使用者本人仍只經 PMO 決定。sidecar 管理的 PM 閒時結束回合等叫醒；同一身分只留一個讀者，不以短週期刷 inbox 或 CI，job 週期依 SLA 定並合併狀態檢查。

## 4. aicomm 操作記錄與 MCC 邊界

現況：MLP sidecar 文件 §2.10／2.11 定義 `<state_dir>/pokes/pokes.jsonl` 與 `<state_dir>/costs/costs.jsonl`，各目錄 0700、檔 0600、4 MiB 加 `.1`–`.3`、best effort；pokes 使用 id、時間、source、result 等結構且不保存文字。成本是 sidecar 自己的 schema，`GET /costs` 讀其帳本；MyCostControl `costcontrol/pull.py` 是透過各主機 `GET /costs` 分頁取得，**不是掃同一目錄中的任意 JSONL**。因此「放同處 MCC 就會收」不成立。參考 [sidecar 文件](https://github.com/FATESAIKOU/MyLinuxPool/blob/main/modules/sidecar/docs/sidecar.md) 與 [MCC pull](https://github.com/FATESAIKOU/MyCostControl/blob/main/costcontrol/pull.py)。

建議 sidecar 提供可發現的、由其部署配置明定的 `<state_dir>/costs/aicomm-operations.jsonl` 同目錄獨立檔；不得混寫 `costs.jsonl`、不得假稱現有 `/costs` 收新檔。目錄可寫權限、容器／主機路徑映射與跨 process 輪替由 MLP 確認；不可假設所有 agent 都能寫 0700 目錄。若不可安全共用，MLP 應提供受限本機 append 介面與採集出口，aicomm 仍是事件語意的產生者。容器重建會丟本機檔，需匯出與缺口告警。

每個 aicomm send／inbox／wake **一次完成一列**，包含失敗及只 poke 的情況，建議 schema v1：

```json
{"version":1,"at":"2026-12-06T12:00:00Z","identity":"example-pm-w1","channel":null,"recipient":null,"action":"inbox","github_api_attempts":null,"result":"ok"}
```

欄位為 UTC 結束時間、合法 identity、可知頻道與對象（多對象用經驗證的有界陣列；不適用／未知為 null）、封閉 action（send/inbox/wake）、非負 GitHub HTTP 嘗試數或 null、封閉結果碼（ok/refused/failed/unknown；不要存任意錯誤字串）。沿 pokelog 慣例另給隨機 `id`、`source`、`status`（HTTP 不適用 null），id 供輪替與採集去重；不可記 text、body、token、URL、命令列、原始錯誤。identity／channel／recipient 有關係資訊，白名單驗證、限制長度與數量、只交授權操作員，公開前聚合／去識別。4 MiB 輪替三代、0600／0700、跨行程鎖、上限單行 1 KiB、短寫處理、受控節流警告且絕不改送信／退出碼；不承諾 crash 一定落盤。

避免重算：**angareion usage 是 HTTP 嘗試的唯一計數來源**；aicomm 不靠時間窗口相減猜次數（同身分並行不可靠），本期 `github_api_attempts` 一律 null，純 poke/wake 能確定零才填 0。未來要精確每次 aicomm 數量需 angareion 傳遞隨機 operation id 並標到每個 HTTP attempt，涵蓋重試、子行程與多頻道；只做關聯、不把兩份數值相加。現有 usage 不含 channel／發起程式，無法獨立給 MCC 每小時「aicomm 來源」完整分解；先按 identity／command 給已知部分並標未知，不能用 null 當 0。新來源出口與 MCC 的 reader、cursor／去重、輪替／丟失偵測、授權及保留期需跨 repo 契約；現有 `/costs` 不應默默混進新 schema。操作日誌不作送達稽核或保證，sidecar pokelog 同樣不是訊息已讀證據。

## 5. 分層表與待決

| 層／repo | 負責、PR 最小範圍 | d/c | 需決定／依賴 |
|---|---|---|---|
| angareion／MyAiStorage | 聚合腳本；獨立 read ETag 安全改動；可設定 wait | 腳本 d、ETag c、wait d | PMO／本人看方案；實作者與非作者審查；先量命中率 |
| aicomm／MyAiStorage | 操作 JSONL、獨立 wake 和可選關聯 id；保留既有 send/inbox | log c、wake 先核 #311/#314；關聯 c | 本人定是否接受跨程序關聯成本；MLP 先定可寫與出口 |
| sidecar／MyLinuxPool | 成本同目錄安全授權或受限 append、匯出新事件；不改既有成本格式 | c | MLP PM 經 PMO 協調路徑、權限、保留及接口 |
| MCC／MyCostControl | 拉新來源、斷點去重、缺口及每小時分組；與 HTTP 明細分開 | c | MCC PM 定收集方式與保留；MLP 接口先定 |
| skill／MyAiStorage | 補 403 應變、單讀者及減少輪詢 | d | PM 核對實際 sidecar 環境與緊急 text 格式 |
| PM harness／MyAiStorage atelier | v12 文案、UNSENT 補發及低輪詢 | d | PMO 轉本人核准後才合；不在本次開 PR |
| PMO／Gateway、各操作員 | 提供節奏、認證類別及聚合，設定可容忍延遲 | 另由各專案定 | 不提供秘密；不能由本 repo 推定全域消費者 |

依序：先審設計與分層→本人看過→獨立 d 量測及操作規範→ETag 安全實作；日誌與跨 repo 接口先達成契約再排實作。具體頻率、PMO ID／埠與備援可達性、MCC 實際讀取部署、#314 最新狀態、整體 bucket 歸因、ETag 命中與收益皆待驗。本設計未跑測試、未接真機或 Drive。
