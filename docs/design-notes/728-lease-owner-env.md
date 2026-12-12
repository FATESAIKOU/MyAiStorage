# #728 agora 專用租約 owner 環境變數 `AGORA_LEASE_OWNER`（設計）

狀態：待審。需求：issue #728、#695 的調查結論（選項 O3）及 MLP 端提出的 4 點。本文件只定介面與契約，不含實作；需求以派工轉述的 4 點為準（未讀 issue 原文）。

## 1. 目標與非目標

目標：把「誰持有租約」與「誰在說話」（`ANGAREION_IDENTITY`）脫鉤，讓 MLP 能自選租約粒度（例如整個 team 共用一個 owner）。

非目標：
- 不改 #695 的契約、7／8 退出碼、`{"id","code"}` JSON、`lease.json` 格式。
- 不解決「uploader 以 spawner 身分替他人 outbox 發佈」（#695 §3 已承認的殘餘風險）；只在能偵測的時候讓它**可見**（C-5，盡力提示，**不是防止**）。
- 不新增設定檔欄位、不新增 per-entry owner（O4）；uploader 端**不**跳過外來條目（與 #695 O4 否決一致）。
- 不讀 Angareion 設定檔。

## 2. 現況（讀碼，基準 `origin/main` `cef70e54`）

- owner 只來自 `lease.py:251`：`Leases._who()` = `identity(os.environ.get("ANGAREION_IDENTITY"))` 與 `identity(socket.gethostname())`；`identity()`（`lease.py:48`）驗非空、無空白與控制字元。
- 所有比對（acquire／renew／release／gate／發佈檢查）都經 `_who`；沒有第二個讀 `ANGAREION_IDENTITY` 的租約路徑（`src/agora` 內僅此一處）。
- uploader 以 `env=None` spawn（`background.py:138`），繼承 spawner 環境；單例由 `upload.lock` 的 flock 保證（`store.hold_upload_lock`，`store.py:1207`）。`run()` 的 `while True` 每一輪都重新取鎖、`finally` 放鎖（`background.py:90`、`105`）。`uploader_is_running` 只看鎖（`store.py:1226-1233`），**前景 `push` 持鎖時它也為真**（`cache.py:302-310`）。
- `capabilities_payload()`（`fingerprint.py:35`）目前 version 5，`test_fingerprint_683.py` 以整個 dict 相等斷言。
- `background.start` 的直接呼叫點共五處（`_uploaded` 另有 4 個呼叫者，故路徑共 8 條，見 C-5 表）：`cli._uploaded`（`cli.py:244`，其呼叫者 `cli.py:229`、`1724`、`2834`、`3181` 共 4 處）、`cli.py:1987`、`cli.py:2252`、`cli.py:3068`（`delete`）、`store.kick_uploader`（`store.py:3391`，由 `sync` 在 `store.py:3545` 呼叫，回傳值不被使用）。
- `_lease_exit` 只有兩個呼叫者：`_emit`（`cli.py:284`）與 `cmd_push`（`cli.py:3244`）。`_write_one`（`cli.py:1724`）、`cmd_continue`（`cli.py:2834`）、`cmd_delete` 都**不**經 `_emit`，所以現有的 7／8 機制到不了這幾條路徑。

## 3. 對外介面與契約

**解析規則（單一函式）**：新增 `lease.owner_id() -> str`（唯一讀環境的地方；`Leases._who` 改呼叫它）。`AGORA_LEASE_OWNER` 取原值：未設或空字串→讀 `ANGAREION_IDENTITY`（現行行為）；非空→取它，**不回退**。

- **C-1 優先序。** `AGORA_LEASE_OWNER` 非空且合法時，acquire／renew／release、發佈前檢查（`lease.gate`／`publish.refuse`）取得的 owner_id 都是它；寫入 `lease.json` 的 `owner_id` 亦同。同時設 `ANGAREION_IDENTITY` 不同值時，租約只看前者。
- **C-2 未設即現況。** `AGORA_LEASE_OWNER` 未設或為空字串：行為、輸出、退出碼與現行逐位元相同（含 `ANGAREION_IDENTITY` 缺或非法時 `unverified`／8）。
- **C-3 格式同 owner_id。** `AGORA_LEASE_OWNER` 非空但含空白或控制字元：視同 `identity()` 的 ValueError——acquire／renew／release 走既有輸入錯誤路徑，發佈檢查回 `unverified`（8）；**不**回退到 `ANGAREION_IDENTITY`（失敗即封閉，避免拼錯變數靜默換身分）。
- **C-4 host 不變。** host 仍為 `socket.gethostname()`，比對鍵仍是 `(owner_id, host)`；本變數不影響 host。
- **C-5 uploader owner 記錄與不一致回應（盡力提示）。**
  - **記錄：owner 寫在持鎖者的鎖檔內容。** `upload.lock` 的內容就是「目前持鎖的 uploader 的 owner」，由持鎖者自己寫，行程崩潰時 flock 自動釋放、殘留內容不被採信（見下）。格式：單行 UTF-8 `agora-uploader-owner/1 <owner_id>\n`（owner_id 無空白）。規則：
    1. `store.hold_upload_lock` 在**每一次**取鎖成功時先把鎖檔截為空（任何持鎖者——uploader、前景 `push`、`uploader_is_running` 的探測——一取到鎖就清掉前一任留下的內容；截斷失敗忽略）。
    2. **只有** uploader（`background.run` 的每一輪，取鎖後）寫入自己的有效 owner（單次 `os.write`）；前景 `push` 與其他持鎖者**不寫**，所以它們持鎖期間鎖檔內容為空。寫入的 owner 是 uploader 行程自己環境解析出的值（`lease.owner_id()`），解析失敗（非法）時不寫（內容保持空）。
    3. 放鎖前（`finally`，`lock.close()` 之前）uploader 再截為空；崩潰沒機會截空，但鎖已釋放，下一個取鎖者依第 1 條清掉。
    4. 寫入失敗（OSError）：uploader 照跑；該輪等同「未記錄」。
  - **比較。** `background.start()` 在 `uploader_is_running` 為真時，讀 `upload.lock` 內容；僅當**全部**成立才回新常數 `OWNER_MISMATCH`（不 spawn、不等待）：(i) 內容是完整一行（以 `\n` 結尾）且前綴為 `agora-uploader-owner/1`；(ii) 當前行程有效 owner 合法；(iii) 兩個 owner 不同。任一不成立→不判不一致（沿用現況）。不使用 pid，因此沒有 pid 存活或 pid namespace 的判斷。
  - **誤報分析。** 採信內容的前提是「鎖目前被持有」。內容只可能來自當前持鎖者，或空：前一任（含崩潰者）的內容在新持鎖者取鎖時被清掉。因此只要寫者與 uploader 的 agora 版本都實作第 1 條，過期檔造成的誤報只剩一個**殘餘窗口**：新持鎖者 `flock` 成功（`store.py:1219`）到截空之間的微秒級窗口內，讀者可能讀到前一任（崩潰者）的內容而誤報 `OWNER_MISMATCH`。這個窗口與下方可見性範圍的漏報窗口同列為殘餘窗口，理由相同：O3 下不一致只會是部署錯誤，誤報的代價是多一次 exit 7 重跑；不改讀者取鎖規則（讀者在持鎖時讀不到內容，與 `uploader_is_running` 語意衝突）。跨 pid／mount namespace 不依賴 pid。另有誤報條件：(a) 新舊版 agora 混用同一 state，舊版前景 `push` 持鎖而新版崩潰的 uploader 內容尚未被清（部署錯誤的範圍）；(b) 鎖所在檔案系統的 flock 語意不成立（如部分網路檔案系統），這與 `upload.lock` 單例本身的前提相同。漏報（該提示而沒提示）仍可能出現，見下條。
  - **比較雙方皆為有效 owner**（已套 C-1），因此兩邊只靠 `ANGAREION_IDENTITY` 不同、但同設一個 `AGORA_LEASE_OWNER` 時**不**視為不一致。
  - **可見性的範圍（不宣稱阻止）。** 同機／同容器的所有寫者在 O3 下共用同一 owner，不一致只會是部署錯誤。本契約只保證「呼叫 `start()` 時，若 uploader 的 owner 已寫進鎖檔，則會被告知」；**不**保證：(a) 兩個寫者同時 `start()`、或 uploader 已取鎖但尚未寫入的窗口（`background.py:129` 檢查與 `:138` spawn 之間，子行程可能因拿不到鎖而 `return 0`，`background.py:94-95`），這種情況條目仍可能被另一個 owner 的 uploader 發佈而沒有任何提示；(b) uploader 仍會把整個 outbox 以自己的 owner 發佈，已 stage 的條目保留在 outbox。殘餘風險見 §7。
  - **inline 模式**（`AGORA_UPLOAD=inline`）沒有常駐 uploader，`start()` 在檢查前就返回（`background.py:125-127`），不適用。
  - **回報形式。** 回報＝對該指令自己的每個 ID 印標記行 `agora-uploader-owner agora:<ULID>` 並**緊接一行** `{"id":"agora:<ULID>","code":"owner-mismatch"}`（stderr；依 #695 C-8：標記行＋緊接 JSON、以 `code` 為權威），另加一行給人看的 `[agora] 背景 uploader 以 owner <A> 運作，本行程是 <B>`；退出碼 7；**不**印「上傳失敗」（條目沒有失敗）。
  - **結構：共用出口（每個呼叫點的具體路徑）。** 採「把 `OWNER_MISMATCH` 提到所有命令共用的出口」：
    1. `_uploaded`（`cli.py:232`）收到 `OWNER_MISMATCH`：把 ID 記入行程全域 `publish.OWNER_MISMATCH`（有序去重；`main()` 起頭與 `REFUSED` 一起清空），並回 `True`（uploader 存在、條目留在 outbox，不是上傳失敗，故各呼叫者不會印「上傳失敗」或改走退出 3）。
    2. `main()` 改為薄包裝：`main(argv)` 呼叫原本的內部函式（改名 `_main`），取得退出碼 `rc` 後呼叫 `_owner_mismatch_exit(rc)`：集合為空→回 `rc`；非空→對集合內每個 ID 印標記行與 JSON（成對、各自相鄰）及人看的一行，然後 `rc == 0` 時回 7，其餘 `rc` 不變（8、7、以及真正的錯誤碼都優先於 7；標記行照印，讓讀者仍看得到）。`cmd_push` 不經 `start()`（持鎖直接上傳），不受影響，仍由 `_lease_exit` 處理。
    （實作備註：不另設第二個全域。`publish.OWNER_MISMATCH` 實作為 `dict[ID→uploader owner]`，owner 在記入該 ID 當下讀一次、讀不到記 `"?"`，之後不再讀；人讀行取第一筆的值。）
    3. 無參數的互動模式（TUI，`cli.py:3571` 起）也在 `main()` 之內，**一律被包裝**，不另排除：TUI 結束後才依集合改退出碼並印標記行。只有不經 `main()` 的呼叫（測試直接呼叫 cmd 函式等）不受保護。`publish.OWNER_MISMATCH` 與 `REFUSED` 一樣只在 `main()` 起頭清空，不經 `main()` 的呼叫會跨指令累積；測試夾具須在每個測試前自行清空（`isolated_home` 不清）。

    | 呼叫點 | 位置 | 具體退出路徑 | 結果 |
    |---|---|---|---|
    | `_uploaded` ← `_save` | `cli.py:229` | `_save` 回 `(id, True)` → 呼叫的命令（`cmd_fork` 經 `_emit`，`cli.py:3311`；其他 `cli.py:803`、`811`、`1005` 經 `_emit`）回 0 → `main()` 包裝 | 7 |
    | `_uploaded` ← `_write_one` | `cli.py:1724` | `saved` 元組為 True → `cmd_continue` 的 `_finish(_emit(saved, …))`回 0 → 包裝 | 7 |
    | `_uploaded` ← `cmd_continue` | `cli.py:2834` | `ok` 為 True → `_finish(0 if ok else EXIT_IN_OUTBOX)` 回 0 → 包裝 | 7 |
    | `_uploaded` ← `cmd_edit` | `cli.py:3181` | `_emit(...)` 回 0 → 包裝 | 7 |
    | `delete` 結尾 | `cli.py:3068` | **不處理**：`state` 為 `OWNER_MISMATCH` 時只比對 `== background.FAILED`（`cli.py:3077`），其餘照走，退出碼與現況相同 | 不變 |
    | continue 迴圈重踢 | `cli.py:1987`、`2252` | **不處理**：兩處都只在 `not uploader_is_running` 時才呼叫 `start()`，`OWNER_MISMATCH` 只能在這之間被搶鎖的競態下出現；回傳值不被使用。前一個指令留下的條目不屬於本指令，不由本指令回報 | 不變 |
    | `kick_uploader`（`sync`） | `store.py:3391`、`3545` | **不處理**：回傳值不被使用（`store.py:3545`）；讀取路徑，沒有自己 stage 的條目 | 不變 |

    `_uploaded` 的「該指令自己的 ID」就是傳入的 ulid；`cmd_continue` 在 `saved is None` 時傳入的是 target（本指令所作用的 session，可能是前一輪 staged 的更新），也視為本指令的 ID。
  - **delete 為什麼不處理（含垃圾桶佇列）。** delete 本指令不 stage 任何要發佈的 outbox 條目；它寫的是垃圾桶佇列（`trash_queue/<ULID>`），那是「請 Drive 刪除」的指示，不是發佈，不經租約 gate（`publish.refuse`），owner 不一致不會讓它被錯誤 owner 發佈出去。因此垃圾桶佇列**不算**「自己的條目」；delete 在任何情況下都不回 `owner-mismatch`／7。outbox 內他人的條目只是 delete 順便喚醒 uploader（`cli.py:3067` 的 `outbox_count`），不是 delete 自己寫的，不回報。
  - **7 的新條件不會被誤讀為 occupied。** MLP 判別規則：收到 7 時，**以緊接標記行的 JSON `code` 為準**：`occupied`／`lost`／`stale-base` 是租約衝突，`owner-mismatch` 是部署設定錯誤；不得只看退出碼。新增 `code` 值只在 7 出現，`unverified` 仍專屬 8。同一指令同時有兩種 7 的來源時，各自標記行成對，退出碼仍是 7；8 仍優先。
- **C-6 inspect 不動（唯讀）。** `agora lease inspect --json` 整個回應不加欄位；可見性靠 C-5 的標記行與 `upload.lock` 的內容（MLP 要主動查，讀 `$AGORA_STATE_DIR/upload.lock` 或預設 state 目錄；非空且鎖被持有時才有意義）。刻意不改 inspect schema（見 §7 被捨棄）。
- **C-7 capabilities。** `agora capabilities --json` 的 `capabilities` 物件新增兩個欄位：`"lease_owner_env": true`（布林）與 `"lease_owner_env_name": "AGORA_LEASE_OWNER"`（字串；實作以常數保證**以 `AGORA_` 開頭**）。**`version` bump**：慣例是每個新能力 PR 都 bump（#695 PR1=4、PR2=5）。**文件不寫死數字**：合併時取當下 `fingerprint.py` 的下一個版本號。實作順序第一步（第一個 commit）：先把 `tests/unit/test_fingerprint_683.py` 的整體相等斷言（`:136-139`）改為欄位級斷言——既有各鍵與值逐一斷言，`version` 只斷言為整數且 ≥5——之後本單的 C-7 才能不寫死數字。#729 同樣在 `capabilities` 加鍵，兩單在同一 dict 加鍵的合併衝突由後合併者 rebase 解決（保留雙方的鍵）。離線、唯讀、無副作用的既有性質不變。

## 4. 與 #695 的相容性與不變項

不變：C-1（#695）的格式規則、`lease.json` schema（version 1）、`(owner_id, host)` 比對、C-3 時間、C-4 取續釋語意、C-8 的 7／8 與標記行 `agora-lease-conflict`／`agora-lease-unverified` 及 `{"id","code"}`、C-9 既有 capability 鍵。僅來源由單一環境變數擴為「專用變數優先」。

放寬／新增：(a) 新增第三個標記行 `agora-uploader-owner`，與其緊接的 JSON（`"code":"owner-mismatch"`），同 #695 C-8 的成對做法（MLP 須掃行比對）；(b) capabilities 加兩鍵並 bump version。(a) 是 7 的新來源，**不**是新退出碼，但 JSON `code` 值域在 7 底下新增 `owner-mismatch`（見 C-5 判別規則）。

升級風險：同一 state 下，舊 owner（`ANGAREION_IDENTITY` 值 X）寫的租約，改設 `AGORA_LEASE_OWNER=Y` 後 `(Y,host)≠(X,host)`→對舊租約回 occupied／lost，須等過期＋slack 或原持有者 release；切換前先 release（部署指引，非程式）。舊版 agora 忽略此變數且 capabilities 沒有 `lease_owner_env`，MLP 必須以該欄位為 gate，不可只設變數。

## 5. 錯誤與邊界

- 變數值只有空白（` `）：非空且不合法→C-3（不回退）。
- 值含 `\n`：同上。
- uploader 長駐期間 spawner 環境改變：uploader 環境固定（繼承值），鎖檔內容記的是 uploader 的值，正好用來偵測 C-5。
- 鎖檔內容寫失敗（OSError）：uploader 照跑、不中止；該輪等同「未記錄」。
- 前景 `push` 持鎖、或崩潰留下舊內容：取鎖者先截空（C-5 規則 1），讀到空內容→比較不成立（不提示，也不誤報）。uploader 每輪取鎖、放鎖，內容只存在於持鎖期間。
- 競態：見 C-5「可見性的範圍」，只做提示，非安全保證。

## 6. 測試計畫（每條契約一個轉紅測試）

測試走 `tests/unit/`，隔離 fixture；以 monkeypatch 環境。**C-5 的測試不能用 `AGORA_UPLOAD=inline`**（`tests/conftest.py:172` 預設 inline，且 `start()` 在 inline 時於檢查前返回，永遠到不了 `OWNER_MISMATCH`）：測試須 `monkeypatch.delenv("AGORA_UPLOAD")`、stub `subprocess.Popen`（否則會真的 spawn `python -m agora.background`），並以測試內持有 `store.hold_upload_lock`、手寫鎖檔內容模擬 uploader。

- T-1（C-1）：兩變數不同值，acquire 後 `lease.json.owner_id` 等於 `AGORA_LEASE_OWNER`；另以只設 `ANGAREION_IDENTITY=B` 者 acquire 回 7。拿掉優先序即紅。
- T-2（C-2）：只設 `ANGAREION_IDENTITY`、`AGORA_LEASE_OWNER=""` 與未設兩案，輸出與既有 `test_lease_*` 一致；`ANGAREION_IDENTITY` 缺＋租約存在仍 8。
- T-3（C-3）：`AGORA_LEASE_OWNER="a b"` 且 `ANGAREION_IDENTITY` 合法：CLI 回輸入錯誤、發佈檢查 `unverified`；拿掉「不回退」即紅。
- T-4（C-4）：monkeypatch `socket.gethostname` 不同，同 owner 變數仍 occupied。
- T-5（C-5 核心，`background.start`）：delenv＋stub Popen；模擬 uploader 的持鎖者取鎖後寫 `agora-uploader-owner/1 A\n`，當前 `AGORA_LEASE_OWNER=B` 呼叫 `start()` 得 `OWNER_MISMATCH` 且 Popen 未被呼叫。反例各一：
  - (i) 內容缺／空／半行（無 `\n`）→不是；
  - (ii) 當前行程有效 owner 非法（`AGORA_LEASE_OWNER="a b"`）且 uploader owner 為 A→不是（不回 `OWNER_MISMATCH`，沿用現況；拿掉此條件即紅）；
  - (iii) 兩邊有效 owner 同（`ANGAREION_IDENTITY` 不同）→不是；
  - 過期內容不被採信：先手寫內容 `… A` 後放鎖（模擬崩潰），再由「非 uploader 的持鎖者」（模擬前景 `push`，經 `hold_upload_lock`）取鎖，`start()` 不得回 `OWNER_MISMATCH`（內容已被取鎖者清空；拿掉第 1 條即紅）；
  - uploader `run()` 取鎖後寫出內容、每一輪放鎖前截空；owner 非法時不寫。
  - 本組測試是循序的，**不覆蓋**「取鎖與截空之間」的殘餘窗口（見 C-5 誤報分析）。
- 呼叫點表逐列各一條（皆走上述 delenv／stub 設定，stub 的持鎖者 owner 為 A、當前為 B）：
  - T-5a：`_save`（`cli.py:229`，例如 `cmd_fork` 或 import 路徑）→ 退出 7、stderr 有 `agora-uploader-owner agora:<ULID>` 且**下一行**是 `{"id":…,"code":"owner-mismatch"}`、stdout 無「上傳失敗」、outbox 保留。
  - T-5b：`_write_one`（`cli.py:1724`，經 `cmd_continue`），同 T-5a 斷言，並斷言退出碼是由 `main()` 包裝改成 7（內部 `_main` 回 0）。
  - T-5c：`cmd_continue`（`cli.py:2834`，`saved is None` 路徑），同 T-5a 斷言。
  - T-5d：`cmd_edit`（`cli.py:3181`），同 T-5a 斷言。
  - T-5e：`delete`：(1) 只有他人 outbox 條目、queue 為空；(2) 本次 queue 非空；兩案在 mismatch 下的退出碼、stdout／stderr 都與無 mismatch 時相同（沒有 `owner-mismatch` 行，不回 7），凍結「垃圾桶佇列不算自己的條目」。
  - T-5f：`kick_uploader`／`sync`、continue 迴圈重踢（`cli.py:1987`／`2252`）：mismatch 時退出碼與輸出與無 mismatch 時相同；這是刻意凍結「不處理」的決定（理由見 C-5 表）。
  - T-5g：同一指令同時有 `occupied`（7）與 mismatch 的 ID → 退出 7、兩種標記行各自成對；`unverified`＋mismatch → 8；`rc` 為真正錯誤碼（如 3）＋mismatch → 退出碼不變、標記行照印。
  - T-5h：`cmd_push` 在 mismatch 設定下行為不變（不經 `start()`）。
- T-6（C-6）：`lease inspect --json` 的 key 集合與無此變數時完全相同（schema 凍結測試）。
- T-7（C-7）：capabilities 輸出含 `lease_owner_env`（true）與 `lease_owner_env_name`（以 `AGORA_` 開頭）；`os.environ` 取該名稱即為 `lease.owner_id` 實際讀的名稱（同一常數）；只驗欄位存在與型別，不驗 `version` 的值；改寫後的 `test_fingerprint_683.py`（欄位級斷言，見 C-7）須通過。
- 實作順序：(1) 第一個 commit 先改 `test_fingerprint_683.py` 為欄位級斷言（C-7）；(2) 其後依契約實作。
- 回歸：`test_lease_*`、`test_background.py`、`test_fingerprint_683.py` 必跑。

## 7. 風險、未驗、待決

- 未驗：真機、真 Drive；多行程競態與崩潰行為都是讀碼推論；鎖檔內容在崩潰（寫一半）下由「完整一行才採信」＋「取鎖者先清空」保證，尚無實測；網路檔案系統上的 flock。
- **殘餘風險（明寫）：** owner 不一致＝部署錯誤，本版**只保證可見（盡力）、不阻止**。B 的條目仍可能由 uploader A 以 A 的 owner 發佈；窗口內（同時 start、uploader 尚未寫入）連提示都沒有。MLP 要避免，唯一手段是部署時同一 state 下所有寫者設同一個 `AGORA_LEASE_OWNER`。
- 架構：`lease.owner_id()` 放 `lease.py`（已有 `identity()`）；鎖檔內容讀寫放 `background.py`，截空放 `store.hold_upload_lock`；`publish.OWNER_MISMATCH` 放 `publish.py`；`main()` 薄包裝與 `_owner_mismatch_exit` 放 `cli.py`；依賴方向不變（`cli → background → store`、`→ lease`）；`background` 目前不 import `lease`，需 lazy import（同 #695 §5 的避環做法）。SOLID：單一職責（owner 解析只此一函式）；開放封閉（新來源以函式內優先序擴充，不改比對邏輯；新增呼叫點只需把 ID 記入集合，不必各自寫 7 的分支）。
- 共用出口的取捨：另一個選項是在 delete／continue／`_write_one` 各自加 7 的分支。分支法的好處是每個命令的退出碼局部、可單獨審；代價是 `_uploaded` 之外要複製三份轉換邏輯，新增呼叫點時容易漏（現行 `_lease_exit` 只被 `_emit` 與 `cmd_push` 呼叫，分支法正是漏在這裡）。共用出口的代價是 `main()` 多一層包裝、退出碼在命令結束後才被改寫、不經 `main()` 的入口（TUI）不受保護；因呼叫點多、容易漏，選共用出口。
- 決定與理由：
  - 結果判定：`version` 要 bump，但文件不寫死數字，合併時取下一個版本號；既有整體相等測試先改為欄位級斷言，後合併者 rebase 解決同 dict 加鍵的衝突。
  - 7 沿用既有退出碼，另以成對 JSON `owner-mismatch` 區分，不新增退出碼，不更動 #695 契約。
  - 不在 uploader 端跳過外來條目（#695 O4 已否決，維持）：O3 下同機同容器所有寫者共用同一 owner，所以不一致只會是部署錯誤；代發佈本來就不被阻止。
  - 兩寫者同時 `start()`、或 uploader 尚未寫入的窗口只保證盡力提示：O3 下漏提示不會產生錯誤 owner 的新風險（代發佈與有無提示無關）。此決定與上一條（代發佈不阻止）是兩件事，分開記錄。
  - owner 由持鎖者寫進鎖檔內容、不用 pid 存活判斷：flock 在崩潰時自動釋放，不依賴 pid 與 namespace，且不採信殘檔。
  - delete 不回報 mismatch：垃圾桶佇列不是發佈，不經租約 gate。
- 被捨棄：(1) 不一致時 uploader 拒發他人條目（O4，已被 #695 §3 否決）；(2) inspect 加 uploader 欄位（動 JSON schema，違反需求 4）；(3) 變數非法時回退 `ANGAREION_IDENTITY`（靜默換身分）；(4) 新退出碼（改用成對 JSON `code` 區分）；(5) 用 `upload.owner` 獨立檔加 pid 存活檢查（pid 重用、跨 namespace 會誤報，且殘檔需要額外判斷）。

## 8. 給 MLP 確認的介面摘要（可直接貼）

- 新變數 `AGORA_LEASE_OWNER`。非空時是租約 owner（acquire／renew／release、發佈前檢查、uploader 比對、`lease.json.owner_id`）；未設或空＝讀 `ANGAREION_IDENTITY`（現況）；格式同 owner_id（非空、無空白與控制字元），**非空但不合法＝輸入錯誤／`unverified`(8)，不回退**。兩變數並存時 `ANGAREION_IDENTITY` 不影響租約。host 比對不變。
- 偵測：`agora capabilities --json` 的 `capabilities.lease_owner_env`（true）與 `capabilities.lease_owner_env_name`（`"AGORA_LEASE_OWNER"`，必以 `AGORA_` 開頭）；`version` 隨本單合併 bump（合併時取下一個版本號）；請以欄位存在為 gate，不要比對 `version` 的值。
- 單例 uploader 持鎖期間把自己的有效 owner 寫在 `<state>/upload.lock` 的內容（`agora-uploader-owner/1 <owner>\n`），放鎖前清空。寫者 stage 條目後，若已有 uploader 持鎖且其 owner 與寫者有效 owner 不同：`agora` 不 spawn；stderr 對該指令每個 ID 印 `agora-uploader-owner agora:<ULID>` 並緊接 `{"id":"agora:<ULID>","code":"owner-mismatch"}`；退出 7。**收到 7 請以 JSON `code` 區分**：`occupied`／`lost`／`stale-base`＝租約衝突；`owner-mismatch`＝部署設定錯誤。已 stage 的 outbox 保留。`delete`、`sync`、continue 內部重踢不會回這個 7。這是盡力提示，**不保證偵測、不阻止代發**（同時啟動、uploader 尚未寫入的窗口不提示）。
- 不變：#695 契約、7／8 退出碼、`{"id","code"}` JSON 形狀、inspect schema、`lease.json` schema。
- MLP 需自理：切換 owner 前舊租約要先 release 或等過期；部署時同一 state 目錄下所有寫者要設同一個 `AGORA_LEASE_OWNER`，才不會互相 occupied／觸發 C-5。
