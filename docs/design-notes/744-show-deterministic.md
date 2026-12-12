# #744 本機讀取 session 的第一步

狀態：設計，待實作與審查。壓縮切換的確定性流程需要不連網讀完整 header；既有 `show` 先同步，未知 ID 又強制完整同步，無總時限。這份設計先提供本機讀取，遠端 deadline、退避和狀態介面分後續 PR。

## 選擇與邊界

`agora show session <id> --local-only` 回完整 header **及本機 body**，沿用普通 `show` 的 `split_document`／`dump_document` 輸出形狀，而不是只印 header：既有解析器可繼續解析，日後 #738 的 memrecall 也可用此命令取內容。這是本機快照，不保證雲端最新。未帶旗標的 `show` 完全維持原行為。

資料來源是指定 ID 的 mirror `session.md`，一次讀取同一份文件，header 和 body 來自同一份 bytes；不拼接 index 的 header 與 mirror 的 body。mirror 原子替換時，已開啟的檔案代表一個完整版本。index 是可重建的搜尋快取，不能因 index 失配就混入另一版；本路徑不初始化、重建或等待 index。`search --no-sync` 仍是按條件查 index 的列表介面；共用既有文件解析、ID 與同步時間語意，不另外做第二套搜尋，也不改 search 的結果或契約。

## 第一個實作 PR 的契約

以下 stderr 的機器行是完整一行，`<id>` 為正規化 `agora:<ULID>`；不包含使用者原文。各錯誤 stdout 均為空。退出碼 9、10 為本命令新增的 local-miss、local-error；實作時須檢查全專案未使用，若已佔用先協調並同步更新契約，不能靜默改號。

| 編號 | 輸入 → 輸出／錯誤 | 轉紅測試點 |
|---|---|---|
| C-1 | 僅 `show session` 接受 `--local-only`，且恰一個 ID。與 `--raw`、`--json`、`--strict`、`--no-sync` 互斥（`--fingerprint` 的組合見 PR-A2 的 C-11）；其他 action 帶本旗標也拒絕，exit 1、stderr `[agora]` 輸入錯誤。驗證在任何前置恢復或 IO 之前。本模式在 `_main` 的 `recover_pending` 之前早分派（仿 lease／migrate／capabilities 先例），自帶 try/except，把 OSError／UnicodeDecodeError／HeaderError 對映成 exit 10，不落入 `_main` 的 catch-all（exit 2）。普通 show、search 原有模式不變。 | 組合（不含 `--fingerprint`，見 C-11）及其他 action 逐一測 exit、空 stdout，並以會失敗的前置函式守門；注入 UnicodeDecodeError 不得得到 2（須為 10）。 |
| C-2 | 接受既有 `agora:` 前綴或無前綴 ID，但本模式在檔案操作前嚴格要求 26 字元大寫 Crockford ULID，並共用既有 `store._ULID_NAME` 正則（不另寫較嚴的首字元 0–7 規則，避免拒絕一般 show 讀得到的 ID），拒絕路徑、其他前綴及壞格式，exit 1。不做 `_the_id` 的尾逗號容忍，也不拆逗號分隔多 ID（`a,b`、`agora:ID,` 皆 exit 1）；缺 ID／多 ID 亦 exit 1；不把壞 ID 當 miss。 | 合法兩種形式、長度／字元／首字元 8 與 Z／路徑、尾逗號、逗號分隔及缺多 ID；確認沒有讀取。 |
| C-3 | mirror 文件存在且可解析、header ID 等於正規化 ID：stdout 為 `dump_document(header, body)`，完整保留解析後所有 header 欄位及 body；exit 0。這與現有 show 序列化格式相容，非 byte-for-byte 原始檔承諾。header 和 body 不得取自不同版本。已知差異：header 直接由 mirror YAML 解析，普通 show 經 index JSON 還原；本模式另要求 header id 等於正規化 id，無 `agora:` 前綴的舊格式 header 可能判 10（未驗，實作時以既有 fixture 確認）。 | 巢狀、自訂欄位、多行及 body；比較既有序列化結果；以 index 舊版、mirror 新版及原子替換情境驗證無混版。 |
| C-4 | 合法 ID 的 mirror 文件不存在：exit 9，stderr 第一行 `agora-local-miss <id>`，接一行 `[agora] 本機沒有此 session；未查詢雲端`。不表示雲端不存在；冷 index 亦相同。stderr 另印 C-6 的 `agora-local-status` 行（見 C-6，in_outbox 照 C-7）。mirror 缺但 outbox 有該 ID（stage 後尚未寫入 mirror）仍是 miss，因本模式只讀 mirror 本體、不讀 outbox 內容。 | 本機空目錄、冷 index 與遠端假資料存在均得相同結果；不得查遠端；stage 後 mirror 缺 → exit 9 且 `in_outbox=yes`。 |
| C-5 | 文件存在但讀取失敗、編碼／header 損壞或 header ID 不符：exit 10，stderr 第一行 `agora-local-error <id>`，再印 `[agora] 本機 session 無法讀取或不一致`，並同樣附 `agora-local-status` 行；不回部分 stdout、不降級為 miss。index 缺列、舊列或壞 index 不影響有效 mirror；index 有列但 mirror 缺失仍依 C-4 本機 miss，不宣稱雲端狀態。不得修復、刪除或改寫資料。 | 分別注入讀取錯誤、壞 UTF-8／YAML、錯 ID，以及缺／舊／損壞 index；檢查結果與資料不變。 |
| C-6 | 成功、miss（C-4）與 error（C-5）都在 stderr 印一行 `agora-local-status <id> sync_age_seconds=<N\|unknown\|future> in_outbox=<yes\|no\|unknown>`（格式 regex：`^agora-local-status agora:[0-9A-Z]{26} sync_age_seconds=(\d+\|unknown\|future) in_outbox=(yes\|no\|unknown)$`），讓呼叫端分辨「從沒有」與「只在 outbox」。時間沿用 `store.sync_age`（唯讀，不另寫）：回傳負值（含 −0.3 秒）一律為 future，None／nan／inf 為 unknown，其餘 N＝向下取整的非負整秒。stamp 的意義限定為「最近一次沒提早返回（未被 throttle／offline 略過）的 sync」，不是完整 listing 證明，也非該文件的雲端驗證；即使 N 小也不宣稱最新。header 的 `agora.updated_at` 是本機版本時間，不代表雲端最新。 | 注入時鐘與各種時間戳（含 −0.3、nan、缺檔），逐欄斷言，miss／error 路徑同樣有此行；stdout 仍只有文件，無新鮮度文字。 |
| C-7 | `in_outbox` 是此 ID 在本機待送狀態的保守快照，不是上傳成功證明：可明確觀察到標準 entry 或可辨識的暫存／還原／送出中殘留時為 yes；確認無相關 entry 為 no；目錄不可讀、狀態不明或並行變動無法判定為 unknown。不得修復或 rename 殘留；僅讀 `outbox_folders` 並讀取目錄名，不讀 outbox 內容（與 fingerprint「outbox 優先讀內容」的慣例不同：本模式要求確定性，不 rename、不修復，故只作狀態旗標，列為已知限制）；掃描中任何 OSError（含 iterdir 與 is_dir 之間檔案消失）一律歸 unknown；即使 yes 不證明輸出的 mirror bytes 與待送版本相同。yes 或 unknown 時另在 stderr 提示可能未上傳；no 也不代表雲端已確認。 | 標準 entry、各種 swap／done 殘留、無 entry、讀取錯誤及並行變動；快照不得改動 outbox，提示不進 stdout；注入 iterdir 中途刪除須得 unknown。 |
| C-8 | 本模式跳過一般入口的 `recover_pending`、`take_notices`、outbox 修復及其他會改狀態的前置作業；從入口到退出絕不呼叫 `store.sync`、`kick_uploader`、Drive、rclone 或任何網路操作，即使 `AGORA_UPLOAD=inline`、有待恢復／待上傳項、持有 uploader lock、ID 未知也一樣。純讀，不建立 index 或改 mirror、outbox、通知。 | 從 CLI 入口測成功、miss、錯誤；用會立即失敗並留呼叫紀錄的 fake rclone，並 monkeypatch sync、kick、Drive／網路與恢復函式為失敗；檢查全部零呼叫和資料不變。 |
| C-9 | 不取得 index build lock、SQLite lock 或 upload lock，不掃整庫；本機讀取不等待應用鎖（等待上限 0）。不得因鎖忙觸發修復；若所需狀態不能安全讀取則依 C-5／C-7 回錯或 unknown。這不保證 OS、檔案系統 IO 或排程的硬性時間上限。 | 另一行程持有上述鎖時，已存在的普通本機檔仍可讀、miss 可回；斷言不嘗試取得鎖，測試自設短 timeout 防卡死。 |
| C-10 | `agora capabilities --json` 的 `cli.show_local_only_flag` 為 `true`；遞增既有 `capabilities.version`，不改 schema 版本或其他能力語意。 | 對欄位逐項斷言並比較版本遞增，不對整份 JSON 做固定快照或寫死新版本數字。 |

## PR-A2 補述：`show session <id> --fingerprint --local-only`

C-1 原本把 `--fingerprint` 與 `--local-only` 互斥；改為允許這個組合（其餘互斥不變）。C-2、C-4～C-9 的 ID 驗證、miss／error、stderr 狀態行、純讀與零同步守門全部沿用；C-3 的 stdout 改為下表的指紋。能力欄位 `cli.show_local_only_flag` 不動。

| 編號 | 輸入 → 輸出／錯誤 | 轉紅測試點 |
|---|---|---|
| C-11 | `show session <id> --fingerprint --local-only`（ID 規則同 C-2）：成功時 stdout 恰為 `sha256:<64 位小寫 hex>` 加換行，在 outbox 沒有該 ID、或其內容與 mirror 相同時，與同一 session 上不加 `--local-only` 的 `show --fingerprint` stdout 位元組相同；兩者不同時 local-only 取 mirror（刻意，見 C-12）；exit 0，stderr 印 C-6 狀態行。`--local-only` 仍與 `--raw`、`--json`、`--strict`、`--no-sync` 互斥（exit 1、空 stdout）。header 不被支援（`is_supported_header` 為否）時沿用既有 fail-closed：exit 1、空 stdout、stderr `[agora]` 說明，仍附狀態行，不印指紋也不降級為 miss。 | 同一已 remember 且 outbox 已清空（或 outbox 與 mirror 相同）的 session 上，兩條路徑的 stdout 逐位元組比較；互斥組合逐一測 exit 與空 stdout；不支援的來源或標頭版本得 exit 1。 |
| C-12 | 資料只取 mirror 的 `session.md`：一次 `read_bytes` 後 UTF-8 解碼、`split_document`，並檢查 header id 等於正規化 id（同 C-3）。不得呼叫 `fingerprint.read_session_document`（它 outbox 優先且在缺檔時回頭讀 mirror），也不讀 outbox 內容（不用 outbox 優先的理由：確定性——不 rename、不修復、不開 SQLite；outbox 內容可能是未確認的暫存）。miss、讀取失敗、編碼或 header 損壞、id 不符依 C-4／C-5（exit 9／10 與機器行）。 | mirror 與 outbox 內容不同時，local-only 得 mirror 的指紋、非 local-only 得 outbox 的（對比舊路徑）；mirror 缺而 outbox 有 → exit 9；注入讀取錯誤與壞 UTF-8 → exit 10；以會失敗的替身守門 `read_session_document`，零呼叫。 |
| C-13 | 指紋口徑與 `search --json --fingerprint` 的 `content_fingerprint` 一致：共用 `fingerprint.content_fingerprint(header, body)`（對 body 的 UTF-8 位元組取 sha256，格式 `sha256:<hex>`）；body 的 CRLF、lone CR 不經正規化。不另寫第二套計算。 | 含 CRLF、lone CR 的正文（夾具：已 remember 且 outbox 已清空，或 outbox 與 mirror 相同），local-only 的指紋與 search 該列的 `content_fingerprint` 相等；把正規化行尾的實作改壞時轉紅。 |
| C-14 | `agora capabilities --json` 加 `cli.show_fingerprint_local_only_flag: true`，並遞增既有 `capabilities.version`（只 bump、不寫死數字）。 | 欄位級斷言與版本遞增，不對整份 JSON 做固定快照。 |

共用的守門測試與 C-8、C-9 相同：假 rclone 腳本、`store.sync`、`kick_uploader` 被呼叫即失敗，鎖由另一行程持有時仍可讀。

實作需先取得並驗證完整輸出與狀態，再開始寫 stdout；stderr 狀態不包含敏感內容。狀態只是讀取瞬間的觀察，並行寫入後可能馬上過期；不藉此授權覆寫或推論雲端刪除。`outbox_folders` 的既有殘留辨識可作為參考，但要檢查並行競態，不能呼叫會修復的 `outbox_ulids`，也禁用 `Index(paths)`（會開 SQLite／可能重建）與 `outbox_count`（經 `waiting_ulids` 會 rename）。若無法可靠觀察就回 unknown，不假裝 no。

## PR 切分與依賴

- **PR-A：本機 show。** 完成 C-1～C-10、help、能力宣告及隔離測試；在實作前先使每條對應測試對舊版轉紅，再通過。含冷索引、持鎖、inline uploader 和 fake rclone 守門。只合 A：新增明確選用的離線介面，普通 show 不變；呼叫方必須處理 miss／過期，因此不讓 main 既有行為變差。#738 日後可按能力探測改用此模式，miss 當不可用，不把它當雲端刪除；本 PR 不改 #738。
- **PR-B：deadline 與定向取得。** 在 A 後另設計單調時鐘總預算、各子操作剩餘預算與子行程清理、針對單 ID 的遠端讀取；失敗不得把不完整結果當刪除，保留 index/outbox，批次進度可續。完成判準：假遠端延遲、冷索引、listing 後下載卡住等可重跑測試，區分超時／離線／不存在並保留資料。只合至 B：既有操作不得因新預算默默丟資料，且 A 不依賴 B。
- **PR-C：限流退避。** 依賴 B 的總預算與錯誤分類；另設計讀寫協調範圍、服務端重試提示、上限與 jitter、持久 next retry、讀優先及重複呼叫抑制。完成判準：假 429、並行讀寫與重啟測試驗證有界重試、不形成風暴、保留上傳和租約安全語意。只合至 C：不可讓既有工作無限飢餓或遺失待送資料；跨機協調範圍須在實作設計明定。
- **PR-D：本機狀態介面。** 依賴 C 持久化的重試資訊；呈現每筆階段、owner、持鎖者、錯誤、時間與下次重試，區分進行中、待重試、租約拒絕、未知，且不觸網。完成判準：假資料及程序退出／owner 不符測試，無資訊時明示未知。只合至 D：唯讀觀察不改傳送狀態，也不把陳舊快照當即時事實。

- **PR-A2：本機指紋。** 依賴 A；完成 C-11～C-14、help 與測試，每條在實作前對 A 轉紅再通過。只合 A2：新增明確選用的組合，普通 show 與 A 的行為不變。

以上後續項目是範圍與依賴，不是其完整契約。所有測試使用 repo 隔離 fixture 與假遠端；真實遠端延遲及限流行為未驗。本機 IO 亦可能卡住，A 不提供整個命令的硬 deadline。
