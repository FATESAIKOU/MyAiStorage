# #660 PMO 送信後叫醒 team PM（設計 v3，待非作者審查）

基準 `c7545791f9df0e0a12d0cfa2f12aa54e42220c54`（#658 已合）；以 PM 裁定 J-660-5 為準。本設計的範圍：**`pmo send` 送出成功後，Mac team 用既有 `pmo.ops.poke` 叫醒，worker team 印一行交由 MyPMO 叫醒的說明；不建立 PMO ready。** 本文是設計，未實作、未測真機；#661 的五個後續問題見 §5。

## 1. 現況、模組切割與判斷

`dispatch.send` 經 Angareion 送信，按 id 回查頻道 log 的時間，持鎖記 team state，釋鎖後回傳 id、時間及 wake hint。`cli.cmd_send` 負責印結果；`ops.poke` 用指定 team 的 sidecar 與 PM。設計由 `cli.cmd_send` 在 `dispatch.send` 成功返回後呼叫 `ops.poke`；`dispatch.py` 保留送信和記錄職責，不反向依賴 CLI。叫醒不在 team 鎖內。此安排將「送出成功後」具體解讀為 send 的 log 與狀態記錄也成功；若已送出但記錄失敗，先保留現有人工修復路徑，避免在缺派工狀態時叫醒。這個順序已由 PM 裁定（J-660-6）：已送出但狀態記錄失敗時不叫醒，並另印一行說明本次未叫醒。

`pmo reply` 保持現況，走 aicomm，其現有路徑會叫醒；本單不改其傳輸、結果或測試語意。`AngareionPort`、adapter、回傳型別、`AicommPort`、`FakeAicomm`、`runtime.Deps` 均不改。此設計不依賴 #653 PR A，也不測其選路。PMO 無有效 ready 是 J-660-2 的部署安全前提：本單不建立 ready；部署管理者須確認並處理其他程序或殘留的有效 ready。J-660-2 描述的「無 ready 時 PR A 後援 Angareion」是對該 PR 的裁定，不是本基準已驗證的行為。

## 2. 可驗收契約

- **C-1 範圍與輸入**：`pmo send` 送出成功後，Mac team 用既有 `pmo.ops.poke` 叫醒，worker team 印一行交由 MyPMO 叫醒的說明；不建立 PMO ready。既有身分、team、retired、工單與正文驗證失敗時，不送信也不叫醒。`pmo reply` 及其他命令不改。
- **C-2 順序與失敗**：send 依序建信、Angareion send、依 id 從 channel log 查 `received_at`、在 team 鎖內寫狀態、釋鎖，成功返回後才依 C-3／C-4 處理；保留 #658 的同單、`ack_required` 和 wake hint。送出後 log／state 失敗仍以 `SentButNotRecorded` exit 2，保留 id 和勿重送提示，另說明本次未叫醒；不 poke。程序中途崩潰可能需人工處理，不保證原子性。send 的 Angareion 錯誤分類不改，失敗時不 poke、不自動重送。
- **C-3 URL team 叫醒**：CLI 呼叫一次 `ops.poke(ctx, team=team, text="有新訊息：請執行 aicomm inbox。", interrupt=False)`，目標是 `team.sidecar` 的 `team.pm`，不帶正文或 ticket；沿用 aicomm 既有的可執行動作提示。2xx 表示 sidecar 接受，不證明已讀。叫醒邏輯與文字常數放在 `ops.py`，`cli.py` 只留一行呼叫（J-660-7）。明確 HTTP 404 或 409 `agent_not_running` 時輸出一行 `[info] 訊息已送出 id=…，PM 尚未開啟或已結束；請依派工流程 open`；這是 send 在 open 前的預期情境，不說勿重送。409 `agent_awaiting_answer`（PM 正等人回答、訊息已送達但未叫醒）輸出一行 `[info]` 另述，不叫人去 open。其他 409 與無 code 者輸出 `[warn]` 叫醒結果未知。連線失敗、逾時、無法取得有效 HTTP 狀態等傳輸壞回應，輸出一行 `[warn] 訊息已送出 id=…，叫醒結果未知`；其他非 2xx 明確拒絕輸出一行 `[warn] 訊息已送出 id=…，叫醒遭側車拒絕（HTTP <狀態碼>）`。這些情況 stdout 仍報 id、exit 0，不重送或重試 POST，也不輸出側車原文。現有 poke 只讀 HTTP status、不解析 body，故不把非 JSON body 當壞回應。每種結果恰一行符合其指定格式；其他獨立既有警告可另輸出。
- **C-4 worker team**：`team.sidecar == "worker"` 時不呼叫 poke、sidecar、peer、SSH 或 MyPMO 子行程；stderr 輸出一行 `[info] 訊息已送出 id=…；worker team 的叫醒由 MyPMO dispatch.py 負責`，stdout 正常報 id、exit 0。這不是叫醒失敗；MyPMO 負責其工具與轉發。其他獨立既有警告可另輸出。
- **C-5 旗標**：`--no-ack` 只改既有 ack／watchdog 規則，不取消 C-3／C-4；不新增 `--no-wake` 或 `--require-wake`，未知旗標依現行 argparse 拒絕且不送信。
- **C-6 邊界**：不引入 SSH／forward_port 設定或 aicomm sidecar-link；不保證 worker PM 被本命令叫醒。叫醒外部失敗在 CLI 邊界轉為 C-3 的結果，不掩蓋 send／state 失敗；不得把已送出的信轉成需要重送。

已知限制（J-660-5）：現有 Angareion adapter 將 send 逾時歸為 `PortError`，CLI 印「指示信送不出去」並 exit 2；實際信可能已送達，依此重送可能重複派工。此問題另單處理，不在本單修正；非零、啟動失敗及輸出處理也維持現況。

## 3. 呼叫端、依賴與設計取捨

| 呼叫端或模組 | v3 責任與相容性 |
|---|---|
| `cli.cmd_send` → `dispatch.send` | 現有送信、log、state 成功返回後，由 CLI 使用同一 `team` 處理 C-3／C-4，維持成功 stdout 和 hint。 |
| `cli.cmd_send` → `ops.poke` → `SidecarPort` | 只對 URL team 單次 POST；`ops.poke` 原簽名與其他呼叫端不變。CLI 已依賴 ops、dispatch，不形成環。 |
| `cli.cmd_reply` → `ops.reply` → `AicommPort` | 不改；adapter、fake、timeout、Deps 仍有現有讀者，不刪不擴充。 |
| Angareion send 的 `dispatch`、`inbox`、`decision` 呼叫端 | 埠及回傳 `str` 不變；其他呼叫端不參與新叫醒。 |
| `open`／`tick`／`teammsg`、MyPMO | 本單不改；worker 由 MyPMO 叫醒；#661 處理 PMO 收信擴充。 |

SOLID：S，CLI 協調送後動作，既有送信與 poke 各保留職責；O，重用現有埠與 team 設定；L，不改 port 契約與替身；I，不擴充無關埠；D，叫醒仍走注入的 `sidecar_for`。捨棄改 reply 為 Angareion 與共用送後函式：現有 reply 已叫醒，會擴大埠、測試與傳輸範圍；捨棄本 repo 的 worker SSH／peer 映射：部署設定由 MyPMO 掌握（J-660-4）。

## 4. 測試與交付

新測試集中 `tests/unit/test_pmo_wake_after_send.py`，第一行 `import _guard`，使用隔離 fixture 與 fake Angareion、GitHub、sidecar；不連真機或真 Drive。契約對照：C-1／C-2 驗拒絕、單次送信、log 時間、狀態與鎖釋放後才 poke、log／state 失敗不 poke；C-3 驗 200／204、404、409、500、逾時、連線中斷及無有效 HTTP 狀態，各驗一次 POST、文字、目標、interrupt、stdout／exit；明確 404／409 的資訊與未知結果的警告分別斷言。C-4 驗 worker 提示及各外部叫醒路徑零呼叫；C-5 驗有／無 `--no-ack` 的兩類 team 與未知旗標；C-6 驗叫醒異常不使送信重送或改成失敗。按訊息前綴篩選並斷言各指定行恰一行，不要求整個 stderr 僅一行。

受影響既有測試與交付清單只列於此：一個實作 PR 預定改 `src/pmo/cli.py`、新測試模組，以及 `skills/pmo/SKILL.md`、`docs/pmo/environment-note.template.md` 中 send 的說明；如文件使用 `[info]`，在 `tests/unit/test_pmo_skill_consistency.py` 的 `EVENT_TAGS` 加入 `info` 並驗文件與程式一致。調整 `tests/unit/test_pmo_dispatch.py` 成功 send fixture 的 sidecar／新資訊斷言，保留原送信、時間、狀態與 hint 斷言；回歸 `tests/unit/test_pmo_watchdog_652.py` 的 no-ack／同單測試，必要時調整 fixture。`tests/unit/test_pmo_ops.py` 的 reply 五項（含無 aicomm 埠與 timeout）、`test_pmo_ops_adapters.py`、`test_pmo_ports.py`、`test_pmo_ops_jobs.py` 的既有 aicomm 測試保留，不改寫或刪除；`test_pmo_open.py`、`test_pmo_tick.py`、`test_pmo_tick_due.py`、`test_pmo_teammsg.py` 是相鄰回歸。既有 fixture 若需 sidecar 只改接線，不弱化斷言。沒有指定不存在的 pmo 主 spec。

#658 已合於基準：`cli.py`、`dispatch.py`、`skills/pmo/SKILL.md`、`test_pmo_watchdog_652.py` 有直接或測試重疊；`open.py`、`teammsg.py`、`tick.py`、`due.py`、`teamstate.py`、`ticketkey.py`、`test_pmo_tick_due.py` 為相鄰依賴。以已合內容實作，不還原同單與 `--no-ack`。驗收門檻由 PM 定；作者不審自己的設計。

## 5. 後續：#661

依原 `REPORT-660-arch.md` 的五項問題，#661 設計須逐一處理：

1. 凍結契約的跨次跨來源 id 去重與 A 的遠端 id 未記錄缺口，以及 Angareion 游標提前造成的漏交與恢復。
2. 若後續也考慮改變 PMO 派工傳輸，直送無頻道 log 與 `pmo open` 只讀頻道的相容性、派工時間與可觀察結果；#660 本身保持 Angareion，不需改這條路徑。
3. 直送 `received_at=null` 時 #658 的活動／ack 判定、可信接收時間、時鐘與舊輪風險。
4. 原報告的 worker 叫醒與部署問題已由 J-660-4 裁定：worker 的叫醒交 MyPMO，#661 應評估此分工對跨機收信／部署假設的影響。
5. spool 鎖不能包網路，而帳本、輸出、遠端游標與 read.json 沒有共同交易；設計可重放持久佇列、冪等副作用、故障恢復與限制。

#661 另處理 tick／inbox read 讀 spool、ready 建立順序、帳本／rebuild、與 aicomm 共用狀態；在具備收信能力前不得宣告 PMO ready。
