# #728 agora 專用租約 owner 環境變數 `AGORA_LEASE_OWNER`（設計，作者模式，待非作者審查）

狀態：待審。作者：架構師（作者模式）。需求：issue #728、MLP 架構師 4 點、調查報告 REPORT-2244-arch（選項 O3）。本文件只定介面與契約，不含實作。沒讀 issue 原文（本次不用 GitHub API），需求以派工單轉述的 4 點為準。

## 1. 目標與非目標

目標：把「誰持有租約」與「誰在說話」（`ANGAREION_IDENTITY`）脫鉤，讓 MLP 能自選租約粒度（例如整個 team 共用一個 owner）。

非目標：
- 不改 #695 的契約、7／8 退出碼、`{"id","code"}` JSON、`lease.json` 格式。
- 不解決「uploader 以 spawner 身分替他人 outbox 發佈」（#695 §3 已承認的殘餘風險）；只讓它**可見**（C-5）。
- 不新增設定檔欄位、不新增 per-entry owner（O4）。
- 不讀 Angareion 設定檔。

## 2. 現況（讀碼，基準 `cef70e54`）

- owner 只來自 `lease.py:251`：`Leases._who()` = `identity(os.environ.get("ANGAREION_IDENTITY"))` 與 `identity(socket.gethostname())`；`identity()`（`lease.py:48`）驗非空、無空白與控制字元。
- 所有比對（acquire／renew／release／gate／發佈檢查）都經 `_who`（REPORT-2244 §1）；沒有第二個讀 `ANGAREION_IDENTITY` 的租約路徑（讀碼 grep，`src/agora` 內僅此一處）。
- uploader 以 `env=None` spawn（`background.py:138`），繼承 spawner 環境；單例由 `upload.lock` 保證（`store.hold_upload_lock`）。
- `capabilities_payload()`（`fingerprint.py:35`）目前 version 5，`test_fingerprint_683.py` 以整個 dict 相等斷言。

## 3. 對外介面與契約

**解析規則（單一函式）**：新增 `lease.owner_id() -> str`（唯一讀環境的地方；`Leases._who` 改呼叫它）。`AGORA_LEASE_OWNER` 取原值：未設或空字串→讀 `ANGAREION_IDENTITY`（現行行為）；非空→取它，**不回退**。

- **C-1 優先序。** `AGORA_LEASE_OWNER` 非空且合法時，acquire／renew／release、發佈前檢查（`lease.gate`／`publish.refuse`）取得的 owner_id 都是它；寫入 `lease.json` 的 `owner_id` 亦同。同時設 `ANGAREION_IDENTITY` 不同值時，租約只看前者。
- **C-2 未設即現況。** `AGORA_LEASE_OWNER` 未設或為空字串：行為、輸出、退出碼與現行逐位元相同（含 `ANGAREION_IDENTITY` 缺或非法時 `unverified`／8）。
- **C-3 格式同 owner_id。** `AGORA_LEASE_OWNER` 非空但含空白或控制字元：視同 `identity()` 的 ValueError——acquire／renew／release 走既有輸入錯誤路徑，發佈檢查回 `unverified`（8）；**不**回退到 `ANGAREION_IDENTITY`（失敗即封閉，避免拼錯變數靜默換身分）。
- **C-4 host 不變。** host 仍為 `socket.gethostname()`，比對鍵仍是 `(owner_id, host)`；本變數不影響 host。
- **C-5 uploader 身分記錄與不一致回應。** 單例 uploader 取得 `upload.lock` 後，立刻寫 `<state>/upload.owner`（單行 UTF-8：uploader 的有效 owner_id；原子 tmp＋rename；結束時不刪、下次啟動覆寫）。有效 owner 解析失敗時寫空內容。`background.start()` 在「已有 uploader 在跑」（`uploader_is_running`）且當前行程的有效 owner 合法、與 `upload.owner` 非空內容不同時：回新常數 `OWNER_MISMATCH`（不 spawn、不等待）。`cli` 的呼叫點對它的回應：stderr 固定獨立一行 `agora-uploader-owner <uploader_owner> <writer_owner>`，退出碼 7；stdout 與既有 JSON 不改、不新增 JSON 欄位。已 stage 的 outbox 條目保留（它仍可能被該 uploader 以其身分發佈，行為同現況，只是不再靜默）。
  - 比較雙方皆為**有效 owner**（即已套 C-1），因此兩邊只靠 `ANGAREION_IDENTITY` 不同、但同設一個 `AGORA_LEASE_OWNER` 時**不**視為不一致。
  - `upload.owner` 不存在／空／不可讀、或當前 owner 不合法：不判不一致（沿用現況），不新增拒絕。
  - inline 模式（`AGORA_UPLOAD=inline`）沒有常駐 uploader，不適用。
- **C-6 inspect 可見（唯讀）。** `agora lease inspect --json` 每列的既有欄位不動；整個回應不加欄位。可見性只靠 C-5 的標記行與 `upload.owner` 檔；MLP 若要主動查，讀該檔（`$AGORA_STATE_DIR/upload.owner`，或預設 state 目錄）。（刻意不改 inspect schema，見 §4）
- **C-7 capabilities。** `agora capabilities --json` 的 `capabilities` 物件新增兩個欄位：`"lease_owner_env": true`（布林，表本版理解此變數）與 `"lease_owner_env_name": "AGORA_LEASE_OWNER"`（字串；實作以常數保證**以 `AGORA_` 開頭**）。其餘既有鍵與值不動；`version` 不 bump（維持 5；理由見 §7 決定 D-1）。離線、唯讀、無副作用的既有性質不變。

## 4. 與 #695 的相容性與不變項

不變：C-1（#695）的格式規則、`lease.json` schema（version 1）、`(owner_id, host)` 比對、C-3 時間、C-4 取續釋語意、C-8 的 7／8 與標記行 `agora-lease-conflict`／`agora-lease-unverified` 及 `{"id","code"}`、C-9 既有 capability 鍵。僅來源由單一環境變數擴為「專用變數優先」。

放寬／新增：(a) 新增第三個標記行 `agora-uploader-owner`（僅 C-5 情境，MLP 須掃行比對，同 `agora-locked` 做法）；(b) capabilities 加兩鍵。(a) 是 7 的新來源，**不**是新退出碼。

升級風險：同一 state 下，舊 owner（`ANGAREION_IDENTITY` 值 X）寫的租約，改設 `AGORA_LEASE_OWNER=Y` 後 `(Y,host)≠(X,host)`→對舊租約回 occupied／lost，須等過期＋slack 或原持有者 release；切換前先 release（部署指引，非程式）。舊版 agora 忽略此變數且 capabilities 沒有 `lease_owner_env`，MLP 必須以該欄位為 gate，不可只設變數。

## 5. 錯誤與邊界

- 變數值只有空白（` `）：非空且不合法→C-3（不回退）。
- 值含 `\n`：同上。
- uploader 長駐期間 spawner 環境改變：uploader 環境固定（繼承值），`upload.owner` 記的是 uploader 的值，正好用來偵測 C-5。
- `upload.owner` 寫失敗（OSError）：uploader 照跑、不中止；該次等同「未記錄」。
- 競態：writer 讀 `upload.owner` 與 uploader 剛換手之間有窗口，只做提示，非安全保證。

## 6. 測試計畫（每條契約一個轉紅測試）

測試走 `tests/unit/`，隔離 fixture，`AGORA_UPLOAD=inline`、假 Drive；以 monkeypatch 環境。

- T-1（C-1）：兩變數不同值，acquire 後 `lease.json.owner_id` 等於 `AGORA_LEASE_OWNER`；另以只設 `ANGAREION_IDENTITY=B` 者 acquire 回 7。拿掉優先序即紅。
- T-2（C-2）：只設 `ANGAREION_IDENTITY`、`AGORA_LEASE_OWNER=""` 與未設兩案，輸出與既有 `test_lease_*` 一致；`ANGAREION_IDENTITY` 缺＋租約存在仍 8。
- T-3（C-3）：`AGORA_LEASE_OWNER="a b"` 且 `ANGAREION_IDENTITY` 合法：CLI 回輸入錯誤、發佈檢查 `unverified`；拿掉「不回退」即紅。
- T-4（C-4）：monkeypatch `socket.gethostname` 不同，同 owner 變數仍 occupied。
- T-5（C-5）：先建 `upload.lock` 持有者模擬＋`upload.owner=A`，當前 `AGORA_LEASE_OWNER=B` 呼叫 `background.start()` 得 `OWNER_MISMATCH`，CLI 退出 7、stderr 有該標記行且 outbox 保留；反例：兩邊有效 owner 同（但 `ANGAREION_IDENTITY` 不同）→不是 7；`upload.owner` 缺→不是 7。另測 uploader `run()` 取鎖後寫出檔。拿掉比較或記錄即紅。
- T-6（C-6）：`lease inspect --json` 的 key 集合與無此變數時完全相同（schema 凍結測試）。
- T-7（C-7）：capabilities 輸出等於新字典（更新 `test_fingerprint_683.py` 的整體相等斷言）；另斷言名稱常數以 `AGORA_` 開頭且 `os.environ` 取該名稱即為 `lease.owner_id` 實際讀的名稱（同一常數）。
- 回歸：`test_lease_*`、`test_background.py`、`test_fingerprint_683.py` 必跑。

## 7. 風險、未驗、待決

- 未驗：真機、真 Drive；`upload.owner` 在崩潰（寫一半）下的行為只靠 tmp＋rename 推論；`start()` 呼叫點完整清單未列（實作者須 grep 所有 `background.start` 呼叫並測）。
- 架構：`lease.owner_id()` 放 `lease.py`（已有 `identity()`）；`upload.owner` 讀寫放 `background.py`；依賴方向不變（`cli → background → store`、`→ lease`）；`background` 目前不 import `lease`，需 lazy import（同 #695 §5 的避環做法）。SOLID：單一職責（owner 解析只此一函式）；開放封閉（新來源以函式內優先序擴充，不改比對邏輯）。
- **D-1（待 PM／MLP 決）**：capabilities `version` 是否 bump 到 6。建議不 bump（只加欄位、舊消費者忽略；MLP 以欄位存在為 gate）。若 MLP gate 只看 version，則須 bump。
- **D-2（待 PM 決）**：C-5 不一致用 exit 7＋標記行（本文建議，因為「不靜默」且不改 JSON schema）還是只警告（exit 0）。7 會讓 `agora push`／`continue` 等已 stage 的指令回非零，MLP 須處理「已 stage 但回 7」。
- 被捨棄：(1) 不一致時 uploader 拒發他人條目（O4，已被 #695 §3 否決）；(2) inspect 加 uploader 欄位（動 JSON schema，違反需求 4）；(3) 變數非法時回退 `ANGAREION_IDENTITY`（靜默換身分）。

## 8. 給 MLP w3 確認的介面摘要（可直接貼）

- 新變數 `AGORA_LEASE_OWNER`。非空時是租約 owner（acquire／renew／release、發佈前檢查、uploader 比對、`lease.json.owner_id`）；未設或空＝讀 `ANGAREION_IDENTITY`（現況）；格式同 owner_id（非空、無空白與控制字元），**非空但不合法＝輸入錯誤／`unverified`(8)，不回退**。兩變數並存時 `ANGAREION_IDENTITY` 不影響租約。host 比對不變。
- 偵測：`agora capabilities --json` 的 `capabilities.lease_owner_env`（true）與 `capabilities.lease_owner_env_name`（`"AGORA_LEASE_OWNER"`，必以 `AGORA_` 開頭）。version 暫不 bump（待決 D-1）。
- 單例 uploader 啟動時把自己的有效 owner 寫在 `<state>/upload.owner`。後來的寫者有效 owner 與它不同時：`agora` 不 spawn、stderr 固定一行 `agora-uploader-owner <uploader_owner> <writer_owner>`、退出 7（待決 D-2）；已 stage 的 outbox 保留。
- 不變：#695 契約、7／8 退出碼、`{"id","code"}` JSON、inspect schema、`lease.json` schema。
- MLP 需自理：切換 owner 前舊租約要先 release 或等過期；部署時同一 state 目錄下所有寫者要設同一個 `AGORA_LEASE_OWNER`，才不會互相 occupied／觸發 C-5。
