# #701 GitHub API 用量與降量設計提案

狀態：2026-12-06 提案，待非作者審查、PMO 帶本人看過；不授權實作。範圍是量測、降量、403 備援及跨 repo 記錄契約。沒有對真機發 poke、沒有讀憑證。

## 0. 一頁摘要（v2，補充 2：本人 12-07 加碼）

兩條路並行：**少用**（angareion read 改條件請求）、**不用**（aicomm 緊急直送，不經 GitHub）。均為提案，未實作、未實機驗。

| 層／repo | 改什麼 | 既有介面 | d/c | 誰決定 |
|---|---|---|---|---|
| angareion／MyAiStorage | PR-A1 `read` 對「單頁、未滿、已消化、無新信」用獨立 validator 送 If-None-Match（§6）；PR-A2 `wait` 間隔可設定（預設不變） | 不改 CLI／輸出；`ReadResult` 多一個內部欄位 | A1＝c（第一刀）、A2＝d | 本人經 PMO 看方案；實作者與審查者不同模型 |
| aicomm／MyAiStorage | PR-B1 `send --direct`（poke 文字就是訊息，不經 GitHub）＋本機 outbox 存檔；PR-B2 `aicomm backfill`（額度恢復後補登頻道，冪等）；操作 JSONL（§4）可併 B1 | `send` 加一旗標；多一個子命令；既有 `send`／`inbox` 行為不變 | B1、B2 各 c（小） | 本人（要不要有「不經 GitHub」的送法）；PM 定旗標名 |
| sidecar／MyLinuxPool | **零改動**（用既有 `POST /agents/<id>/poke` 與 `text`；唯一待驗：`text` 長度上限與 `via` 值）；操作 log 目錄另議（§4） | 不改 | 驗證＝MLP PM 回答 | MLP PM 經 PMO |
| skill／harness | skills/aicomm/SKILL.md 補 §7.6 草稿；pm v12 條文（§3） | skill 只增段落 | d | skill＝PM；harness＝本人核准 |
| MCC | 不在本期；§4 的新來源出口待 MLP 契約 | — | — | MCC PM |

先後：A1 與 B1 互不依賴，可並行；B2 依 B1；harness／skill 文字最後。**最小第一刀**：A1（只對單頁空結果）與 B1（只送、只留痕）。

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

## 6. angareion read 條件請求：可派實作的契約（補充 2 ①）

### 6.1 為什麼 read 今天全是非條件請求（程式證據）

`client.read`（`src/angareion/client.py:148`）→ `GitHubIssuesBackend.read`（`github.py:649`）→ `_listing`（`github.py:450` 一帶；`_headers()` 不帶 etag，無條件取每個分頁）。`If-None-Match` 只出現在 `_check_page`（`github.py:567`，供 `check`／`wait`）與 `enumerate_conditional`（`log`）。`read` 從沒有被接上 ETag；不是被刻意排除，是 #96 只做 wait。**未驗**：304 不扣 primary 額度屬 GitHub 文件說法（本檔 §1 已引），本機 `log` 的 74 筆 304 與 `ratelimit_used` 的關係未做受控對照。

### 6.2 設計（一刀，最小）

只對「某個 page（一個 issue）的第一頁是**單頁、未滿頁、已完整消化、且本次沒有任何新信**」的讀取建立 validator；下次同 scope、同 cursor、同 URL 才送 `If-None-Match`。其餘一律維持今天的無條件 GET。

- `ReadResult` 多一個內部欄位 `validators: tuple[ReadValidator, ...] = ()`；`ReadValidator = (key: str, record: ETagRecord)`。`read()` 簽名、`Message`、輸出文字、`--json` 不變。
- `GitHubIssuesBackend.confirm_read(validators)`：寫入 `self._etags`（同一個 `FileETagCache`，key 加尾綴 `|read`，與 wait 的 key 互不讀寫）。`fake_backend` 與 backend Protocol 加同名空實作。
- `client.read` 的 `commit()`：**先** `cursors.save(...)`，**成功後才** `backend.confirm_read(...)`；`--since`（commit 為空）永不建立也永不使用 validator。順序反過來是唯一會漏信的錯法（崩潰＋cursor 沒存＋validator 存了 → 下次 304 吃掉未交付的信），所以契約 C-R5 專門守它。
- 304 = 該 page「沒有新信」：不放進 `entries_by_page`（`cursor_after_read` 對缺席 page 不動 cursor，與既有「舊頁 skipped」分支同路徑；**實作者先確認這一點**，不成立就在 304 分支補回原 base 的 entries）。

### 6.3 契約（C-R*，每條一個以上測試）

| 編號 | 輸入 → 輸出／錯誤 |
|---|---|
| C-R1 | 同 scope、同 `_same_cursor`、`record.url` 等於本次 URL 的 validator 存在 → 該 page 的 GET 帶 `If-None-Match: <etag>`；任一條件不符 → 不帶（與今日請求逐位相同）。 |
| C-R2 | 回 304 → `read()` 對該 page 回零則訊息、無 warning、不解析 body；其他 page 照常讀。 |
| C-R3 | 回 200 → 訊息、排序、cursor 與今日逐位相同（既有測試不改一字仍綠）。 |
| C-R4 | 只有同時成立才產生 validator：單頁（無 `rel=next`）、項數 < `LISTING_PAGE_SIZE`、回應有 ETag、**讀後 cursor 在該 page 的下次 URL 等於本次 URL**（有新信使 cursor 前進 → URL 變 → 不產生）、`page.issue == entity.issue`（舊頁不用）。 |
| C-R5 | validator 只在 `commit()` 內、cursor 存成功之後寫入；`commit` 未被呼叫（stdout 破管）、cursor 存檔丟 `OSError` → 快取裡沒有該 validator。 |
| C-R6 | key 含 `_etag_key`（後端／issue／recipient／mentioned）加 `|read`；不同 identity、state_dir、`--mentioned` 模式互不命中；wait 寫的記錄不被 read 使用，read 寫的不被 wait 使用。 |
| C-R7 | 一律無條件：`--since`、`new_recipient=True`（首次 recipient 讀要靠第一個 200 的 `Date`）、滿頁、有 next、缺 ETag、快取檔毀損或版本不符。 |
| C-R8 | 連續兩次無新信的 read：第二次單一 GET＋304，cursor 檔內容不變。 |
| C-R9 | validator 存在、對方回 200 且有新信 → 回新信、cursor 前進、舊 validator 被 drop；下一次請求無條件。 |
| C-R10 | 304 以外：403／429 限額仍是 `RateLimitError`、其他 ≥400 仍是原來的錯，且不寫、不留 validator。 |
| C-R11 | usage log：read 的 304 記為 `conditional=true,status=304`（既有 `UsageTransport` 行為；不改 usage 契約）。 |
| C-R12 | 多頻道讀取任一 entity 丟錯 → 本次不 commit → 任何 entity 都不寫 validator。 |
| C-R13 | 兩個行程同 state 並行 read：後寫者不得把較舊的 validator 蓋回（`FileETagCache.put` 既有原子替換；測試只驗不產生 cursor 之前的 validator，爭用降級為無條件即可）。 |

### 6.4 轉紅測試清單

新檔 `tests/unit/test_angareion_read_etag.py`（第一行 `import _guard`；沿用 `test_angareion_etag.py` 的 `ETagTransport`／`_comment`／`_backend`／`_targets`，不自創替身）。「紅因」是拿掉那個行為時哪個測試會變紅，這就是每條契約的鑑別力檢查。

| 測試名 | 契約 | 紅因 |
|---|---|---|
| `test_second_quiet_read_sends_if_none_match_and_gets_304` | C-R1、C-R2、C-R8 | 未接線 |
| `test_cursor_unchanged_after_304` | C-R8 | 304 誤動 cursor |
| `test_200_path_output_identical` | C-R3 | 破壞既有輸出 |
| `test_no_validator_when_cursor_advanced` | C-R4 | 有新信仍存 validator（漏信） |
| `test_no_validator_on_full_page_or_next_link` | C-R4、C-R7 | 滿頁 304 吃掉第 2 頁 |
| `test_no_validator_without_etag_header` | C-R4 | 缺 ETag |
| `test_old_page_never_conditional` | C-R4 | rollover 舊頁 |
| `test_validator_written_after_cursor_save` | C-R5 | 順序反了 |
| `test_commit_not_called_leaves_no_validator`（模擬 stdout 破管，直接不呼叫 commit） | C-R5 | 未交付仍存證據 |
| `test_cursor_save_oserror_leaves_no_validator` | C-R5 | 存檔失敗仍存 |
| `test_wait_and_read_keys_are_isolated` | C-R6 | 共用 key |
| `test_other_identity_or_mentioned_mode_does_not_hit` | C-R6 | 跨 scope 命中 |
| `test_since_new_recipient_always_unconditional` | C-R7 | 首次讀取漏 `Date` floor |
| `test_corrupt_cache_falls_back_to_full_get` | C-R7 | 壞檔例外 |
| `test_new_message_with_validator_returns_200_and_drops_record` | C-R9 | stale validator |
| `test_rate_limit_and_errors_unchanged_and_no_record` | C-R10 | 錯誤路徑寫快取 |
| `test_usage_log_marks_read_304_conditional` | C-R11 | 計數歸因錯 |
| `test_multichannel_failure_commits_no_validator` | C-R12 | 部分成功留證據 |
| `test_same_second_new_comment_seen_after_304`（同秒 seen） | C-R4、C-R9 | 同秒漏信 |
| `test_second_page_added_after_single_page_validator`（翻頁第 2 頁新增） | C-R4、C-R9 | 滿頁邊界 |

測試紀律：全部用既有假 transport 與注入的時鐘，**不 `sleep`、不真網路、不用真的 `~/.local/state`**（`isolated_home` 已導）；不依賴測試順序（每測試自建 `tmp_path` 的 state_dir）；並行測試（C-R13）用 `threading`＋`Barrier`，不用 `multiprocessing`。需要行程邊界的（真的 `angareion read` 破管）用 `subprocess.run([sys.executable, "-I", "-m", "angareion", ...], env=<明確建出的 env>, stdin=subprocess.DEVNULL, timeout=30)`，**不用 shell、不用 `preexec_fn`**，以 `communicate(timeout=)` 收，必要時用 `selectors` 等 pipe 就緒而非 `sleep`；Python 3.14 的 `multiprocessing` 預設啟動方式在 POSIX 改為 forkserver（官方說明，我未在本機實測），所以測試不碰 `multiprocessing`。`qmetrics`：本 repo 內我找不到這個詞的定義（未驗），請 PM 指明要的量；上表的「紅因」欄是我能保證的最低要求（每條契約至少一個拿掉行為就轉紅的測試）。

### 6.5 受影響的既有測試（未跑；實作者先全跑、逐檔確認）

import `GitHubIssuesBackend` 的 9 個檔：`test_angareion_etag.py`（`ETagTransport` 若也對 read 回 304，既有 wait 斷言可能被 read 的新請求影響）、`test_angareion_paged_read.py`（L299 `requests_to(10) <= 3+4` 的請求數上限、L302／L315 的 ETag 存活）、`test_angareion_github.py`、`test_angareion_mentions.py`、`test_angareion_pr1_contract.py`、`test_angareion_pr3_prereq.py`、`test_angareion_usage.py`、`test_angareion_datatype.py`、`test_angareion_log_github.py`（log 路徑不改，預期不受影響）；加上 CLI 層接線（`cli.py:775` 傳的 `FileETagCache`）的測試與 `fake_backend` 的 Protocol 實作。預期：假 transport 若忽略 `If-None-Match` 恆回 200，既有測試不變；回 304 的假替身才會改變行為。

### 6.6 PR 切分

| PR | 內容 | d/c |
|---|---|---|
| A0 | 聚合腳本（§1）；可獨立先做，量出 read 的真實命中空間 | d |
| A1 | §6.2＋§6.3 全部（`ReadResult.validators`、`confirm_read`、`client.read` commit 順序、fake backend、新測試檔）；一個 PR，不能再拆（拆開就有「只存不用」的中間態） | c（第一刀） |
| A2 | `wait` 輪詢秒數可設定（預設 15 不變）與文件 | d |
| 後續（要不要做看 A0／A1 量到的命中率） | 多頁（滿頁）read 的條件請求、跨 identity 共用 | c，先不排 |

預期節省上限：本機 read 每小時約 200～300 筆非條件 GET（§1 表）；A1 在「無新信」時每筆省 1 次 primary，實際比例取決於有信的週期，**未知**。

## 7. aicomm「不經 GitHub」的送法（補充 2 ②）

### 7.1 取捨：既有零件已經夠用

- 同機＋收件端 `ready`：#653 已能不經 GitHub（本機 spool＋戳一下）。
- 跨機：`_wake_elsewhere` 已能經 `sidecar_link` 的埠清單直接戳對方 sidecar（`src/aicomm/cli.py:515`）；只缺**把 poke 的 `text` 換成訊息**（今天固定 `WAKE_TEXT`，`_poke_body`，`cli.py:426`）。
- 所以機制只有三塊新東西：poke `text` 參數化、本機 outbox 存檔、補登子命令。**sidecar 零改動**（用既有 `POST /agents/<id>/poke` 的 `text`；`#311／#314` 的 `aicomm wake` 未核對最新狀態〔不為此多打 GitHub〕，本設計的 `--direct` 涵蓋它的「額度耗盡時只戳」用途，若 #314 仍開著建議併入或關閉）。

### 7.2 CLI（最小增量）

```
aicomm send --direct --channel <ch> --to <AI> [--interrupt] [--ticket …] [--ref …] [--in-reply-to …] [--urgency N] --body '…'
aicomm backfill [--id <ULID>] [--dry-run]
```

- `--direct`：只走不經 GitHub 的路。必須恰一個 `--to`；不得帶 `--mention`、`--no-wake`（「只寫不戳」在這裡無意義）。`--channel` 仍必填，記成「補登時要寫的頻道」。`--ticket／--ref／--in-reply-to／--urgency` 只存進 outbox 供補登，不進 poke 文字。
- 為何不用新子命令送：`--direct` 與 `send` 共用參數驗證、`--body -`、stdout 首行 id 的契約，新子命令要複製一份；為何補登卻用新子命令：補登沒有 `--channel／--body`，硬塞進 `send` 會破壞「`--channel` 必填」。被捨棄：`aicomm wake`（只戳不送，沒有留痕與補登）、在 `send` 偵測 403 自動降級（隱式改變送達語意，違反「失敗不得假裝」）。

### 7.3 流程

1. 驗證：位址、頻道格式沿用 `protocol.build_message`；body 以 UTF-8 計 **≤ 1000 bytes**（保守值；sidecar `text` 的上限**未驗**，請 MLP PM 回答，答案較小就調低）；body 命中常見憑證形狀（`sk-`、`ghp_`、`github_pat_`、`AKIA`、`-----BEGIN`、≥40 字元的連續 base64／token 樣式）就拒絕（exit 1，不寫、不送）。這是**盡力而為的篩子**，不是保證；私人資訊靠 skill 規則（見 §7.6），不靠程式判斷。
2. **先寫 outbox 再送**：`<AICOMM_OUTBOX_DIR 或 ~/.local/state/aicomm/outbox>/<寄件者>/<ULID>.json`，目錄 0700、檔 0600、原子替換（沿用 `spool` 的 `_atomic_replace`／`_open_dir_at`）。欄位白名單：`version,id,at,from,to,channel,body,ticket,refs,in_reply_to,urgency,state,route,poke_record,backfilled_at,angareion_id`；`state ∈ {pending, delivered, unknown, backfilled}`；`route ∈ {spool, poke-local, poke-peer}`。內文只存本機，**不進共用成本帳本、不進 §4 的操作 JSONL**。寫入失敗 → exit 2、不送。
3. 路由（不新增選路邏輯）：先 `local_send.try_send`（既有，同機＋ready）→ 成功即 `delivered/spool`；否則 `_wake_one(base, to, interrupt, id, text=DIRECT_TEXT)`（本機 sidecar 優先，404／連不上才看 sidecar-link 的對端，皆為既有行為）。**任何情況都不呼叫 `angareion`。**
4. poke 文字（`DIRECT_TEXT`）：

   ```
   [aicomm-direct v1 id=<ULID> from=<寄件者> ch=<頻道>]
   <body 原文>
   （此信未經 GitHub 送達；補登時會以 ref direct=<ULID> 出現在頻道，看到請略過）
   ```
   `via` 用 `aicomm-direct`（符合 `^[a-z][a-z0-9-]{0,31}$`；**sidecar 是否接受任意 via 未驗**，不接受就退回 `aicomm`）。收件端靠第一行前綴辨識；寄件者欄是自報的、不是認證，信任度與今天的頻道信相同。
5. 結果與 exit code（不假裝送達）：poke 被受理（`woken`，含排隊）→ `state=delivered`、exit 0；`not-woken`（收件人不在、`waiting-quota`、查不到…）→ `state=pending`、exit 4、stderr 明說「未送達；未經 GitHub、也沒寫頻道；已存於 outbox」；`unknown`（逾時、半個回應）→ `state=unknown`、exit 4、stderr 明說「結果未知，勿盲目重送」。stdout 第一行永遠是 id，方便對帳。poke 回應的紀錄 id 存進 `poke_record`（供查 sidecar pokelog）。
6. 大小與數量：outbox 未補登的超過 **500 筆**就拒絕新的（exit 1），防止無限長大；`backfilled` 的檔滿 7 天在下一次 `send --direct`／`backfill` 時順手刪（與 spool 的 `READ_RETENTION` 同值，不另開排程）。

### 7.4 補登（額度恢復後）

`aicomm backfill`：逐筆處理寄件者自己的 outbox，依 `state`：

- `delivered` → 以 `angareion send`（`--ref direct=<id>`，不戳）寫進頻道，成功後 `state=backfilled`、記 `angareion_id`、`backfilled_at`。
- `pending`／`unknown` → 走一般 `aicomm send` 流程（含戳人），帶同一個 `--ref direct=<id>`；`unknown` 可能造成收件人看到兩次，因為 ref 相同，收件端以 `direct=<id>` 辨識。
- `backfilled` → 跳過（**冪等**；重跑零請求）。
- 任一筆 `angareion` 回非 0（含額度）→ **立即停止**，exit 同該碼，不重試、不跳到下一筆（額度未恢復時不刷）。已成功者維持 `backfilled`。
- 冪等的剩餘縫：頻道寫成功、`state` 改寫前崩潰 → 下次再寫一次；兩則同 `direct=<id>`。這是 at-least-once，我選擇它而不選「先標記再送」（那會漏登）；接受並寫進 skill。
- `--dry-run` 只列 id／state／channel／to，不印 body、不送。`--id` 只處理一筆。補登**只由人／harness 明確執行，不做常駐程序**（本人偏好簡單）。

### 7.5 契約與轉紅測試（C-D*）

新檔 `tests/unit/test_aicomm_direct.py`（`import _guard`；沿用 `_aicomm_fakes` 的假 `_angareion`、假 sidecar `_request`、`make_ready`；`AICOMM_OUTBOX_DIR`、`AICOMM_SPOOL_DIR`、`AICOMM_SIDECAR_LINK` 全指 `tmp_path`；不 sleep、不真網路）。

| 編號 | 輸入 → 輸出 | 測試 |
|---|---|---|
| C-D1 | `--direct` 缺 `--to`、或帶 `--mention`／`--no-wake` → exit 1，stdout 空，無 HTTP、無 outbox | `test_direct_usage_errors_touch_nothing` |
| C-D2 | body > 1000 bytes 或命中憑證形狀 → exit 1，無 outbox、無 HTTP（假 secret 用拆字串組出，見 AGENTS.md） | `test_direct_refuses_oversize_and_secret_shapes` |
| C-D3 | 同機＋ready＋本機 idle → 經 spool；`_angareion` 呼叫 0 次；outbox `delivered/spool`；exit 0；stdout 首行 id | `test_direct_same_machine_uses_spool_not_angareion` |
| C-D4 | 否則本機 sidecar idle／running → 一次 POST poke，`text` 以 `[aicomm-direct v1 id=<id> from=<me> ch=<ch>]\n` 開頭且含 body；`via=aicomm-direct`；exit 0；`delivered/poke-local` | `test_direct_pokes_local_sidecar_with_message_text` |
| C-D5 | 本機 404 → 經 sidecar-link 對端 poke 同一 text；`delivered/poke-peer` | `test_direct_falls_to_peer_sidecar_with_same_text` |
| C-D6 | not-woken → exit 4、`pending`、stdout 首行仍是 id、`_angareion` 0 次、stderr 含「未送達」 | `test_direct_not_woken_is_exit_4_and_never_uses_angareion` |
| C-D7 | poke 逾時／半個回應 → exit 4、`unknown`、stderr 含「結果未知」 | `test_direct_unknown_result_is_not_reported_as_delivered` |
| C-D8 | outbox 在 poke 前已存在（假 `_request` 在 POST 時斷言檔在）；寫入 `OSError` → exit 2、不 poke | `test_direct_writes_outbox_before_poking`、`test_direct_outbox_write_failure_stops` |
| C-D9 | outbox 檔 0600、目錄 0700、欄位為白名單、不含 env／token | `test_direct_outbox_permissions_and_fields` |
| C-D10 | `backfill`：`delivered` → `angareion send` 帶 `--ref=direct=<id>`、無 poke、之後 `backfilled`；再跑一次 `_angareion` 0 次 | `test_backfill_delivered_posts_once_and_is_idempotent` |
| C-D11 | `backfill`：`pending`／`unknown` → 走一般 send（含戳人），同 ref | `test_backfill_pending_goes_through_normal_send` |
| C-D12 | 第一筆 `angareion` 非 0 → 立即停、exit 同碼、其後不處理、既有 `backfilled` 不變 | `test_backfill_stops_at_first_failure` |
| C-D13 | 送成功但改 `state` 失敗 → 下次再送，兩次 ref 相同 | `test_backfill_crash_window_repeats_same_ref` |
| C-D14 | 未補登 ≥500 筆 → 新 `--direct` exit 1；`backfilled` 滿 7 天被清、未滿保留（注入時鐘） | `test_direct_outbox_cap_and_retention` |
| C-D15 | 不帶 `--direct` 的 `send`／`inbox`／`log`／`ready` 行為與向量不變 | 既有 `test_aicomm_cli_vectors.py`、`test_aicomm_send.py` 不改一字仍綠 |

受影響的既有測試（未跑，實作者先跑）：`test_aicomm_docs.py`（`test_skill_names_the_four_commands_and_nothing_else` 要改成五個指令）、`test_aicomm_cli_vectors.py` 與任何斷言 `"aicomm 只有 send、inbox、log 與 ready 四個指令"` 的測試（`main()` 的訊息要改）、`_aicomm_fakes.py`（`WAKE_TEXT` 預設不變；`_wake_one` 新增 `text` 參數預設 `WAKE_TEXT`，既有呼叫不改）、`test_aicomm_local_route.py`／`test_aicomm_local_send_ports.py`（`poke_local` 簽名多一個 keyword 預設值）。

PR 切分：**B1**（c，小）＝`text` 參數化（純重構，先單獨一個 commit，既有測試全綠）＋`send --direct`＋outbox＋C-D1～C-D9、C-D14、C-D15；**B2**（c，小）＝`backfill`＋C-D10～C-D13＋skill＋docs 測試更新。B2 依賴 B1；B1 可與 A1 並行。操作 JSONL（§4）若同期要做，加在 B1 的 `send`／`backfill` 結尾各寫一列（`action` 擴 `direct`、`backfill`；不含內文），不是 B1 的前置。

### 7.6 `skills/aicomm/SKILL.md` 草稿（核准後才改；新增一節，並把「四個指令」改「五個」）

> ## GitHub 額度耗盡時：`--direct` 與 `backfill`
>
> `angareion` 回 403／429 且判斷是額度（不是權限）時，**停止所有 GitHub 請求**（含 `inbox`、`log`），到服務端給的重置時間再說。有急件才用不經 GitHub 的送法：
>
> ```bash
> aicomm send --direct --channel <ch> --to <AI 名> --body '<公開的最小急件摘要＋工單 id>'
> ```
>
> - 只放公開的工單 id 與必要摘要，**不放私人資訊、憑證、路徑**（內文會出現在對方的 session 紀錄裡）；上限 1000 bytes，超過就拆成「摘要＋請對方看工單」。
> - 退出碼 0＝對方的 sidecar 已受理；4＝**沒送到**（stdout 第一行的 id 仍可對帳，訊息已存在本機 outbox）；結果「未知」時不要馬上重送，先等或改用別的聯絡路徑。
> - 這種信**不會**出現在頻道或對方的 `aicomm inbox`，只出現在對方的畫面；對方看到第一行 `[aicomm-direct v1 id=… from=… ch=…]` 就知道是不經 GitHub 的信。
> - 額度恢復後執行 `aicomm backfill`（先 `--dry-run` 看清單）補登頻道；補登的信帶 `ref direct=<id>`，收信人看到同 id 就略過。補登遇到任何失敗就停，不要重試刷額度。
> - 同機且對方已 `ready` 時 `--direct` 走本機直送，與一般 `send` 的同機路徑相同。

### 7.7 未驗與限制（誠實）

- sidecar `POST /agents/<id>/poke` 的 `text` 長度上限、對 `via` 值的限制、換行與非 ASCII 是否原樣送進對方輸入框：**全部未驗**（不得為此對真機發 poke；請 MLP PM 以文件或其測試回答）。1000 bytes 是保守猜測。
- 跨機路徑的可達性依賴 sidecar-link 的埠清單（既有行為）；`sidecar remote` 簽章路徑（§3）仍是「操作員備援」，`--direct` 不使用它。
- 收件人是閒著的 LLM：poke 文字是輸入，不是結構化訊息；沒有已讀回條。送達 ≠ 已處理。
- outbox 在容器重建時隨 HOME 消失（與 #653 spool 同限制）；急件補登以 harness 的 `UNSENT-*.md`（§3）為第二份存檔；是否把 `AICOMM_OUTBOX_DIR` 指到耐久位置是部署選項。
- 與 §4 的操作記錄關係：outbox 記錄是這條路徑的本機留痕（含內文，不上報）；§4 的 JSONL（無內文）若採用，這裡只多寫一列。
