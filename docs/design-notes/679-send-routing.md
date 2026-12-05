# #679 同機送信覆蓋設計（作者提案）

基準 `fdb34cbcdbdf8683183ebc4c3ef4b9468700852b`；#653 §2 凍結契約與 J-653 裁定優先。#661、#663 已關閉且其模組存在於本基準。本設計待非作者審查及部署協調，不宣稱已上線。

範圍：讓支援本機收信的席位在自己的啟動環境中宣告 ready，並以離線計數驗證符合 #653 條件的單一收件人同機 send 不呼叫後端；保留遠端後援、收信和去重契約。契約 C-1 的範圍與此句相同；受影響既有測試完整清單只列於 §4。

## 1. 目前路徑與成本

以下是讀碼與 #590 的隔離假 transport 數字，非現場流量或扣額實測。單頻道單頁正常 send 約 2 個 GitHub HTTP（GET issue、POST comment），read 每選取頻道／舊頁 1 次以上，分頁、rollover／重試可增加；304 仍是請求，是否扣 primary 額度要看實際回應與認證。sidecar loopback HTTP 不算後端 API。

| 路徑 | 現況與歸屬 |
|---|---|
| `aicomm send` 單一 `--to`、無 mention，合法身份、相容 ready／messages、同 uid 同 spool，sidecar GET 為 idle/running，發布成功 | 本機寫 spool，可能本機 poke；後端 0。#679 擴大 ready 覆蓋。 |
| 無／壞 ready、messages、權限、不同 uid／HOME、無合法 sender 身份、非法訊息、無 `--to`、任何 `--mention`（含廣播）、本機 GET 404／錯誤／timeout／狀態非 idle/running、明確發布失敗 | 回退 `angareion send`，成功後可能查本機與 peer 並 poke；一般 2 次起；身份不合法可能由後端在網路前拒絕，不能算成一定 2 次。無 ready 先於 GET 判斷。#679 改善啟動覆蓋，其他後援保留。 |
| 發布結果未知、成功後 fsync 警告、poke 失敗 | 已發布或可能已發布，不後援；提示勿重送或叫醒結果。未知可能少送。#653。 |
| 同隊跨機 peer | peer link 只提供 sidecar 查詢與 poke，不提供遠端 spool 發布；send 先走 Angareion，再查 peer，正常 2 次起。跨機傳輸另單及跨 repo 協調。 |
| `aicomm inbox` 非 wait | 每次讀本機及 `angareion read`；沒有本機信也一樣。每頻道／頁至少一個 GET；#653 J-653-10，收信節流另單。 |
| `inbox --wait` | 啟動 `angareion wait --timeout T` 子行程並每秒看本機；遠端 wait 約每 15 秒逐頻道查，單頻道持續空等每席約 240 HTTP／小時，初輪、翻頁及終止時序影響實數；本機先到終止自己子行程，遠端先到再 read。#653 J-653-20，節流另單。 |
| `pmo tick`／`pmo inbox read` | #661 收兩來源且每輪遠端 read；tick 每輪至少一次遠端讀，依頻道／頁數增長；處理時可另 send、log、GitHub issue 等。`pmo send` 走 Angareion 並回查 log，派工可信時間依賴 log；`pmo reply` 走 aicomm。PMO 收信 #661、派工 #660，非本單改寫。 |
| `aicomm log`、其他直接 angareion 命令、PMO decision／check／rebuild、GitHub issue／PR 操作 | 仍可能呼叫後端，依實際選項、分頁與流程變動；不是本單送信優化。 |
| sidecar 排程叫醒、jobs、建刪 channel、worker 生命週期 | sidecar poke 本身非 GitHub；其 jobs 與建刪鏈上是否及多少呼叫後端需各自量測；實作跨 sidecar／MyPMO／Angareion，非本 repo，勿推定次數。 |

本機 send 0 不是「收信整個生命週期 0」：普通 inbox 仍讀遠端，wait 即使本機信先到也可能已發出首個查詢。缺乏跨程序後端觀測時不可宣稱全流程零 API。

## 2. 契約

- C-1：讓支援本機收信的席位在自己的啟動環境中宣告 ready，並以離線計數驗證符合 #653 條件的單一收件人同機 send 不呼叫後端；保留遠端後援、收信和去重契約。
- C-2：新增 `aicomm ready`，不接受目標 id 參數；只由執行者 `ANGAREION_IDENTITY` 解析合法身份，使用現有 spool reader 的安全建立流程，先建立／驗證 messages，再原子寫 ready。成功 exit 0；缺／非法身份、root 不可用、安全驗證或寫入失敗 exit 非零並給 stderr，不向 Angareion 或 sidecar 發請求、不建立他人 ready。重複執行安全，不改既有 messages、read state。ready 是能力而非存活。此指令只適合後續確實使用相容 `aicomm inbox` 的席位；PMO 必須用 #661 自己的 tick／inbox 完成初始化，不能用此指令代替 PMO 的身分／游標切換檢查。
- C-3：啟動流程預設對 worker 的 PM、隊員、架構師及其他使用相容 aicomm inbox 的席位，在其自身環境與實際收信程式已升級後執行一次 `aicomm ready`；每次 HOME 重建重新執行。PMO 由升級後自己的 tick／inbox 建 ready。啟動流程在 repo 外時由 PMO 接線；在接線與驗證前不能宣稱已覆蓋。ready 失敗警告並繼續走原遠端後援；不由 sender 代建。角色名不寫入 aicomm 選路規則。
- C-4：send 的 #653 條件、拒絕與後援保留：單 `--to`、無 mention、身份／格式合法、有效 ready 與安全目錄、同一 spool 可存取、sidecar GET idle/running 才直送。明確未發布才遠端一次；結果未知、已發布／fsync 警告、poke 失敗不重送。`--no-wake` 只 GET、self 不 poke；非法 sidecar override 遠端送後不叫醒，require-wake exit 4 依既有路徑。廣播、跨 uid／跨 HOME、peer、不可驗證與其他狀態繼續遠端；不放寬 owner、symlink、mode 或 sidecar 檢查。
- C-5：普通 inbox 每次仍讀兩來源；wait 保持 J-653-20 的子行程與本機輪詢、終止及錯誤語意；#661 游標、持久佇列、同 id 去重及衝突處置不變。遠端信與廣播仍可能遇後端故障；ready 不作為跳過遠端的依據。
- C-6：測試與上線驗收依 §4、§5；必須檢查實際後端 HTTP 計數，而不只檢查呼叫 mock。不得改弱既有測試。

## 3. 部署邊界與取捨

預設 spool 為 `HOME/.local/state/aicomm/spool`，`AICOMM_SPOOL_DIR` 可覆寫；目錄及檔案 owner 必須符合 euid。worker 上 PM／隊員／架構師和 PMO 是否共用相同 HOME、uid、mount、覆寫值，僅憑本 repo 無法證實，禁止進真機核對；同一台機器不等於同一檔案系統或 uid。上線由 PMO 在各席位自身環境核對「身份、euid、解析後 spool 路徑、版本、實際讀者」，只記非敏感結果，兩端不一致按 C-4 後援；PMO 可能在另一台機或不同 HOME，需逐席確認。不同 uid 不做 chmod、共享權限或代建。HOME 重建可能丟未讀，沿用 #653 重建前排空檢查；PMO 回退沿用 #661 備份游標與佇列程序。

跨機 peer 不建議納入：現有 peer 僅叫醒，跨機寫入需要認證、授權、能力／身份綁定、持久確認、結果未知和重送去重、網路分區及版本回退的新協議；不能把 poke 成功當作投遞。交由跨 repo 工單評估。

ready 不能證明遠端沒有信。降低 inbox／wait 遠端頻率會讓遠端信、廣播或一次 poke 後的信延遲甚至因沒有後續喚醒而無人處理；程序重啟、時鐘和故障會打破簡單節流上界。須另設有持久排程及最長延遲、喚醒補償、故障時立即恢復原輪詢的方案並取得新裁定；本案不覆蓋 J-653-10／20。

## 4. 驗證及受影響既有測試（完整清單）

新測試放 repo `tests/`，第一行 `import _guard`，使用 autouse 隔離；fake sidecar 限 loopback、假後端隔離 state。新增命令層測試：合法身份首次／重複 ready、messages 先於 ready、檔案內容與讀狀態保留；缺／非法身份、相對或不安全 root、symlink、不同 owner／mode、寫入／fsync 故障，驗拒絕與無他人 ready；在實際子行程層攔截所有非 loopback socket 並計數，假 Angareion 包裝程式記錄啟動，ready 與 eligible send 均斷言後端程序 0、外連 0，真 spool／假 loopback sidecar 檢查訊息與 poke。另以假 Angareion HTTP transport 計數後援確實啟動一次且固定單頁向量 GET／POST 各一次；禁止用外網作測試。驗 no-wake、自送、缺 ready、壞 identity、不同路徑、GET 錯誤、明確發布失敗與未知／poke 失敗，檢查退出碼、一次發布及有無重送。不得聲稱不同 uid 測試已具備 OS 權限：以現有 euid 接縫注入，另在可用多 uid 的隔離 CI 選跑真權限測試。

既有全部保留原斷言並執行：`tests/unit/test_aicomm_cli_vectors.py`、`test_aicomm_docs.py`、`test_aicomm_exit_codes.py`、`test_aicomm_fakes_guard.py`、`test_aicomm_inbox.py`、`test_aicomm_inbox_flush.py`、`test_aicomm_inbox_local.py`、`test_aicomm_inbox_lock.py`、`test_aicomm_local_route.py`、`test_aicomm_local_send_ports.py`、`test_aicomm_log.py`、`test_aicomm_protocol.py`、`test_aicomm_role_guard.py`、`test_aicomm_send.py`、`test_aicomm_spool.py`、`test_aicomm_spool_vectors_661.py`、`test_aicomm_wait_child.py`、`test_angareion_log_e2e.py`、`test_atelier_harness.py`；PMO 相鄰回歸 `test_pmo_cursor_cutover_661.py`、`test_pmo_dispatch.py`、`test_pmo_inbox.py`、`test_pmo_inbox_resolve_661.py`、`test_pmo_inbox_trust.py`、`test_pmo_open.py`、`test_pmo_ops.py`、`test_pmo_ops_adapters.py`、`test_pmo_ops_jobs.py`、`test_pmo_ports.py`、`test_pmo_rebuild.py`、`test_pmo_rebuild_local_661.py`、`test_pmo_receive_queue_661.py`、`test_pmo_receive_round_661.py`、`test_pmo_spool_reader_661.py`、`test_pmo_teammsg.py`、`test_pmo_tick.py`、`test_pmo_watchdog_652.py`。同目錄 `_aicomm_fakes.py`、`_spool_vectors.py` 為共用夾具，保持隔離與斷言強度。另跑 `uv run pytest tests/unit`、相關 integration、`git diff --check` 與 CI；依實際新 CLI 更新文件／spec 並執行 openspec validate。若既有 parser／文件斷言與新命令衝突，先核對契約並報告具體差異，不刪弱原意。

## 5. PR、上線與量測

PR 1：本 repo 的 ready 命令、文件與 §4 新舊測試，獨立可回歸；未接啟動流程時既有收信仍能建立 ready。PR 2：由擁有啟動流程的 repo 接線，分開 PR 並依其審查部署；不宣稱本 repo 能替別 repo 定義其部署。PR 1 未合併／未升級不啟用 PR 2。每個 PR 跑自己可控制的離線回歸。

上線先部署支援收信的版本，確認 #661 PMO 游標遷移和讀者獨占已完成；逐席執行啟動接線，檢查同 uid／路徑與 ready，先小範圍以合成信驗證送達、poke 與收信，再擴大。紀錄覆蓋席位、失敗後援與版本；沒有覆蓋或無法觀測的席位列未驗。量測以隔離後端假 transport 的每次 HTTP 請求計數：合格單次 send 後端進程 0 且 HTTP 0，對照關閉 ready 的相同向量為一次 send、2 HTTP；多頁向量另列，loopback sidecar GET／POST 分開計。部署後由 PMO 使用其已核准的觀測機制按 sender 操作窗口計數，不記正文或憑證；無法隔離背景流量時只報離線結果，不能把差值當零的證據。驗收須涵蓋實際部署環境與測試通過；尚未上線前不能結案。

回退先停止新直送來源、排空或交接未讀 spool，依 #653 安全撤銷各身份 ready，再停啟動接線；確認舊版讀者不再漏收後降版。PMO 另依 #661 停所有讀者、處理 unknown／佇列與還原游標，不能直接刪 state。回退過程中未能確認發布的信人工查證，不自動重送。

### 5.1 撤銷 ready 程序（單席與全面）

本節只用既有行為，不新增程式；依據是讀 `src/aicomm/spool.py`、`inbox.py` 並以隔離暫存目錄實測（`ready_is_valid`／`ensure_reader` 在各動作下的結果，見下表）。**真機各席位實測未做**；步驟在真機的結果須由執行者逐步確認並記錄，與預期不符就停手回報。

**為什麼不能只刪 `ready.json`。** `aicomm inbox`（非 wait 與 wait）每次都會依 #653 §2 重建 `messages/` 與 ready，啟動接線的 `aicomm ready` 也會；只刪檔，該席位下一次 inbox 就把能力宣告補回去，sender 又選本機。所以撤銷要讓該席位的讀者**建不回來**。可用的開關是檔案系統權限（不需重啟任何行程）：

| 動作（在該 HOME 下，執行者必須是 spool 的 owner） | sender `ready_is_valid` | 該席位 `ensure_reader`（inbox／ready） |
|---|---|---|
| 只刪 `spool/<id>/ready.json` | 否 | 下一次 inbox 重建 → 又是「是」 |
| `chmod 000 spool/<id>`（身份目錄） | 否（後援遠端） | 失敗：inbox 印一行 spool 警告並只讀遠端；`aicomm ready` 退出碼 2 |
| `chmod 000 spool`（根，整個 HOME 全面） | 否 | 全部身份同上 |
| 還原：`chmod 700` 同一路徑 | 回到「是」（ready 與 messages 都在時） | 恢復建立能力 |

**單席撤銷**（以身份 `<id>`、其實際 `HOME`／`AICOMM_SPOOL_DIR` 解析出 `<root>`；依序，每步確認再下一步）：

1. 先停該席位的啟動接線（PR 2 的 `aicomm ready` 呼叫）：不停的話，之後每次重啟都會嘗試重建，雖會因 000 失敗而警告，但解除時會被誤當成已恢復。
2. `chmod 000 <root>/<id>`。從這一刻起 sender 的下一次 send 一律走遠端；已通過 ready 檢查、正在發布的 send 不受影響。
3. 等待至少 10 秒（sender 的本機 GET 逾時 3 秒＋發布時間，留餘裕），讓在途發布落地。
4. 排空：暫時 `chmod 700 <root>/<id>`，以該身份的環境讀出尚未讀的直送信——只列檔名，不讀正文：`ls <root>/<id>/messages` 的檔名**去掉 `.json`** 後（ULID），對照 `<root>/<id>/read.json` 的 `read` 鍵（`read.json` 不存在視為空；尚未收過任何本機信時就是不存在），兩者差集就是未讀；不去掉 `.json` 差集永遠不會收斂；有未讀就以該身份執行一次 `aicomm inbox` 交給席位（或人工轉交），直到差集為空，**然後立刻**再 `chmod 000 <root>/<id>` 並回到第 3 步重新計時；連續兩輪差集為空才算排空。排空期間 ready 可能被 inbox 重建，所以每一輪都要以 `chmod 000` 收尾。殘留風險：第 4 步的短暫開放期間 sender 可能再次選本機；以「連續兩輪為空」降低而非消除，結果以第 5 步核對。
5. 確認已撤回（三項都要）：
   - 檔案系統：`stat -c '%a' <root>/<id>` 為 `0`。
   - sender 視角（唯讀，不送信）：在 sender 的 HOME 下執行 `python3 -c "from aicomm import spool; print(spool.ready_is_valid(str(spool.spool_root()), '<id>'))"`，必須印 `False`（`python3` 要用含 `aicomm` 的環境，例如該部署的 `.venv/bin/python` 或 `uv run python`；此指令只讀、不建目錄也不改檔）。
   - 端到端：由一個 sender 席位送一則合成短信給 `<id>`（`--no-wake`），用 `aicomm log` 查到它出現在 Angareion（耗一次後端 send，只做一次）。
6. 要降版或換實例（重用 id）前，確認第 5 步都過、未讀為空，**再刪 `<root>/<id>/ready.json`**（#653 §2 的撤銷順序；這樣之後恢復時 `chmod 700` 不會在 `aicomm ready` 之前就讓 sender 選本機），再動版本。

**全面回到遠端**（同一 HOME 下所有席位；一台機器各 HOME 各做一次）：

1. 停所有席位的啟動接線，再把 `ls <root>` 列出的每個身份目錄依序做單席第 2～5 步。
2. 最後 `chmod 000 <root>`：此後該 HOME 下沒有任何身份能建立或使用 spool，sender 與 inbox 都回到遠端；只做這一步而不先排空，會讓未讀信留在不可讀目錄。
3. 確認：`stat -c '%a' <root>` 為 `0`；任一 sender 席位用上面的唯讀指令對任一身份都印 `False`；`aicomm inbox` 在各席位只讀遠端且每次輸出一行 spool 警告（這是預期，不是故障）。
4. 已在跑 `aicomm inbox --wait` 的席位：`chmod 000` 不會中斷遠端等待，但每秒向 stderr 印一次「本機 spool 讀取已停止」直到該次 wait 結束（實測）；撤銷前先讓它結束一輪較乾淨。
5. PMO 不在此列：PMO 的 spool 依 #661 的程序（停讀者、unknown／佇列、還原游標）處理，不用 `chmod`。

**恢復**：反向——先 `chmod 700 <root>`（再逐一 `chmod 700 <root>/<id>`），確認 owner／mode 無誤，再啟動接線（`aicomm ready`）並以合成信小範圍驗證，才擴大。

**限制**：`chmod 000` 會擋住 owner 本人的程式（實測 `SpoolError: Permission denied`），但擋不住 root；本機直送本就不是安全邊界（#653 §1）。撤銷只保證「sender 依 #653 的檢查不再選本機」，不保證在途信、已讀狀態或他人手動寫入；不同 HOME／uid 的席位各自有自己的 `<root>`，要各做一次。

## 6. 跨 repo 依賴

MyPMO#297 課題 1 與本單節流／叫醒風險相鄰，請 PMO 確認範圍及新裁定；MyPMO#575 用量 Dashboard 請負責方定義資料來源、計數與權限，本設計只要求可區分 HTTP 與 sidecar。啟動接線、各實際 HOME／uid、PMO 部署及重建清單由 PMO／部署方確認；跨機持久傳輸涉及 sidecar／Angareion，另案討論協議與安全，不在此定義。#653 留痕取捨仍待 PMO 確認。
