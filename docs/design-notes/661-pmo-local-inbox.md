# #661 PMO 雙來源收信：設計 v3（作者提案，待非作者審查）

基準 `41e824914d6d4b20d4d6ffff846839100b6e66d4`。範圍：PMO 的 tick 與 inbox read 收取本機 spool 及遠端信，建立 ready、記錄跨來源已讀與可恢復的處理進度，並處理直送信的看門狗時間與帳本重建限制。本文依 J-661-1～2 訂定契約；限制見 §4。

## 1. 契約

- C-1：PMO 的 tick 與 inbox read 收取本機 spool 及遠端信，建立 ready、記錄跨來源已讀與可恢復的處理進度，並處理直送信的看門狗時間與帳本重建限制。
- C-2：身份必須等於設定的 PMO 身份；檢查失敗在建立 ready、讀信或改狀態之前停止。依 #653 §2 安全開啟目錄，先建並驗 `messages/`，最後原子寫 ready；ready 單獨存在不構成有效收件能力。不得 import aicomm，兩份實作以 `tests/unit/_spool_vectors.py` 的純資料向量驗協定，兩側測試各自載入並呼叫各自實作。無法驗證 owner、mode、symlink、版本或寫入時告警，不能宣稱 ready 成功。tick 的 spool 鎖限時，逾時告警並保留信；不得持 spool 鎖執行網路。
- C-3：在 spool 鎖內驗證 v1 信封、檔名與 id、收件人；壞檔保留並告警。已讀查 `read.json`，壞檔或未知版本停止本機交付，不能覆寫。將完整正文、來源、時間證據及處理狀態持久記入佇列後才在同一鎖內依 #653 §2 寫 read.json；持久化失敗不標記。遠端 id 盡力在同鎖內查記；spool 不可用時依 §2 解耦處理。相同 id 只接納一份；內容衝突的證據與復原依 §2。墓碑與七日清理依 #653 §2。交付定義為已持久接手，並非已印出或全部副作用已完成。
- C-4：遠端正常 read 使用獨立 state 工作目錄；一次 read 成功的完整輸出和更新後游標快照在同一 SQLite transaction 提交。快照為 `cursor-<identity-slug>.json` 與 `read-<identity-slug>.json` 兩個檔各自的存在旗標和原始 bytes（#701 C-R19；讀取驗證器只是快取，取回或寫回失敗時降級為下一次 read 多一個 200，不擋回合；lock 檔不搬），保留所有 target／page 欄位；建立工作目錄時一起還原，沒有檔案表示首次讀取、沒有可用驗證器。執行 `angareion read --json`，以 `ANGAREION_STATE_DIR` 指向工作目錄，其他設定及身分沿用現有環境。空結果仍提交更新後游標；輸出、游標缺陷或非零退出不提交。初始化於 round 鎖下、停用其他同身份讀者後，複製既有游標原始 bytes 或明確記錄不存在（讀取驗證器從不存在開始，第一次 read 後才由呼叫端保存）；單次 transaction 提交初始化旗標和快照，保留切換前備份。已有檔案須是合法 JSON 物件、游標項目須可解析；拒絕不支援格式，不依賴 Angareion 靜默當空。當前 `read` 的游標由 `CursorStore` 寫該檔，pending-pages 為送信換頁用，wait 快取不參與 read；保持受控目錄私密、每輪清理工作副本。不得用 `--since` 模擬游標，保留第一次廣播的後端時間規則。PMO 身分只由 `pmo tick`／`pmo inbox read` 消費遠端；用 `aicomm inbox` 或直接 `angareion read` 讀該身分不在支援範圍（J-661-1），不得在這些命令間交替；共用 spool 格式不提供遠端游標互斥。
- C-5：直送信的有效 `received_at` 為 PMO 首次在 spool 掃描觀察該信時的 UTC 時刻，與信件及來源在同一 transaction 固定，重播不得改寫；v1 信封仍為 null。該時間相對到達時間偏晚；若 tick 規律且每次掃描成功，延遲以 tick 間隔為上界（J-661-1）。信在兩次 tick 間積壓、鎖逾時、停機、時鐘跳變或 tick 延遲時，上界不成立；本機與遠端時鐘須近似同步，本設計不偵測跳時。它不是檔案實際到達或後端時間，舊信在派工後才被首次掃到會被當作新信。不能用這個時間證明信是在派工後送出。
- C-6：直接寄 PMO 的 Mac team 信依既有 sender、team.channel、當前 ticket、closed 及內文匹配處理；活動依 #652 用 C-5 的時間與派工 `received_at` 比較，ack 沿用 #353 的 `is_ticket_ack` ticket 配對（#652 C-3）並在 team 鎖內重讀狀態，直送 ack 不依賴頻道 log。看門狗先處理已入列且可處理的信，再算 due。首次觀察偏晚可能把舊活動判為新活動，抑制升級；舊同 ticket ack 也可能讓當輪停止看門狗。新信在 tick 間隔內不能及時處理；間隔超過 10 分鐘門檻或 tick 失敗時，信未被讀到前可能先 poke／升級；如同一 tick 先處理到 ack，再執行 due，則不 poke。此設計不承諾嚴格實際送達順序；人工可查信並修正狀態。遠端信沿用後端時間與既有規則。
- C-7：佇列按 id 和處理階段持久保存，單一 PMO round 鎖序列化 tick 與 inbox read；每個階段可獨立恢復，不以 read.json 當副作用完成證明。鎖有界等待、失敗顯示。狀態損壞或寫入失敗停止相應處理並保留證據；不得把它當空佇列。外部 send 的結果不明時記 `unknown` 並要求人工核對，不能自動重送。事件輸出與標記不能原子提交，允許同 id 事件重播；不得宣稱精確一次。
- C-8：rebuild 既有遠端 log 的合併規則仍適用；直送來信不在 log。rebuild 在同一 round 鎖下使用留存的直送正文及已提交佇列補建可辨識的工作項，保留既有人工編輯與已記錄的 ack／處理狀態；不重新發送 ack、不移動游標。缺正文或本機資料時警告範圍不完整，不宣稱完整重建；七天清理及 HOME 遺失後需備份或人工恢復。dry-run 不寫檔。

## 2. 提交與復原

持久佇列採 SQLite（同一 state 目錄、可靠的本機檔系統、FULL synchronous 與明確的 transaction），以 identity 綁定，消息唯一鍵為 id；遠端游標快照作 blob 與一批消息同交易提交。工作副本與 transaction 不跨網路持 spool 鎖。狀態含每個目的階段、確定性事件、待發動作及結果。先預檢既有 ledger／team state，再取得 round 鎖；鎖定順序 round → spool → 佇列 transaction，放開 spool 後才取 ledger／team 鎖或網路，禁止反向取得。

1. 遠端 read 前崩潰：已提交快照與佇列保留；下輪重讀。read 中或返回後、提交前崩潰：只改工作副本；下輪從舊快照重讀。輸出壞 JSON、子行程錯誤或 snapshot 讀取不完整：不提交，留診斷並重試；後端對已刪除／複寫延遲資料的可見性仍受 Angareion 約束。
2. 遠端 batch 與新快照 transaction 提交後崩潰：下輪不需重讀已接收批次，從佇列恢復。提交結果未知則重開資料庫檢查 transaction 與 id，不能猜測。入列後、read.json 記遠端 id 前崩潰：佇列存有 `needs_marker`；每輪盡力持 spool 鎖逐一補墓碑，成功後置 `marked`；補標前先查同 id 本機正文並比對。根目錄、鎖或狀態不可用時印 `[warn]`，保留 `needs_marker` 並仍處理已提交遠端信，下輪重試補標。佇列 id 唯一鍵負責跨來源去重，不以墓碑為處理前提。遠端與本機同時出現時，在鎖內先查佇列及 read.json，以完整持久紀錄確定歸屬。
3. 本機掃描前崩潰，正文仍在 messages；入列前崩潰，正文未標記；入列後、墓碑前崩潰，重掃以 id 查到既有項後只補墓碑，不重新交付、不得新建或重置處理階段；墓碑後崩潰，佇列仍能恢復。標記成功但 spool 清理失敗只告警，按既定保留期重試。若其他讀者先標記，PMO 不再消費；以 PMO 身分執行 aicomm inbox 不在支援範圍。
4. 純狀態變更以 id 可重入；例如已存在 ledger 項目時不可觸發既有「重複工作補發 ack」分支，team state 在鎖內按原 ticket 重判。外部 ack 先持久化 intent，再送；明確送出前失敗可重試；成功取得 id 後持久記結果；送出中崩潰、逾時或送出後記錄前崩潰＝unknown，人工查 log／裁定，不自動重送。每個動作單獨記錄，不能因另一階段成功而整批完成。既有 notified 200 筆裁剪不能作永久去重依據。
5. 事件先持久化再輸出，flush 後標記；flush 前或 flush 後標記前崩潰可能重播，事件帶 id 供人工辨識。群交接須先持久記入 tick handoff 才完成該階段；team 鎖逾時只延後該 team，不能把它標完成。全部目的完成且事件已輸出後才標 done；保留 id 墓碑。滿碟、fsync、損壞或鎖逾時均告警，保留未完成項；恢復前不清正文。

**同 id 內容衝突。** 在 spool 鎖內即使 `read.json` 已有 id，也安全讀取並驗證仍存在的本機信封，與佇列正文比較；不沿用 frozen Reader 的已標記即跳過行為。將兩來源正規化後比較共同穩定欄位（id、from、to、content、at），排除來源與接收時間；時間格式按 UTC 時刻比較。不同時在佇列持久保存兩份完整信封及來源、時間，標記該 id 衝突、告警並暫停其尚未執行的階段；已完成的外部副作用無法撤銷。持久化證據失敗則不標記或清理本機檔。操作員停止同身份讀者並備份 DB，查證兩份證據及已完成副作用，由維護者執行 `pmo inbox resolve-conflict <id> --keep local|remote` 選定可信版本，在 round 鎖下持久保存選擇與兩份證據的審計紀錄、解除衝突；未知 id、無衝突或版本不存在時拒絕；不得重置已完成階段或自動補送，無法判定則保持停止。實作須提供可執行的離線修復指令與測試，不直接手改 DB。若本機正文已被清理則無法事後比較，見 §4。

**人工復原 unknown。** 停止同身份 tick／inbox，查報出的來信 id、動作種類、目標 channel 與時間，在 Angareion log 查對應回信／thread；再檢查 ledger。若確認送出，操作員執行 `pmo inbox resolve <id> --action <kind> --sent <outgoing-id>`，在 round 鎖內驗證待解狀態；`--action` 目前唯一合法值為 `ack`。`--sent` 必須是非空且符合既有 `pmo.inbox.ULID_RE`（`^[0-9A-HJKMNP-TV-Z]{26}$`）的 id，並由操作員事先在 log 核對收件者、thread 和內容；指令只驗格式、不宣稱在線查證，持久記結果並補對應 ledger 標記；若確認未送出，以 `--not-sent` 將該動作改成可重試；結果無法確認就保持 unknown，不執行任一選項。指令僅修改持久狀態，不直接送信；下輪恢復。重複 resolve、未知 id、已解決動作、兩選項並用、無效 outgoing id 均拒絕；報錯只列 id／動作，不印正文。`unknown` 事件明示「停止自動重送；查 log 後用 pmo inbox resolve，無法確認就保留」。每輪 tick 在 stderr 印一行 `[warn] unknown count=N ids=...`，依 id 排序最多列 10 個不同 id，超出顯示剩餘數；不印正文，每輪直到全部 resolve，即使沒有其他事件也保留此提醒。操作員若誤判，仍可能重送或漏送，不能由程式消除。

## 3. 測試與切分

建議升 c：涉及持久佇列、跨程序游標、時鐘、看門狗及重建，需多步及部署協調；不自行改 issue。建議一個實作 PR，先做可離線驗證的端到端實作及文件，通過後再部署；不將只建立 ready 的半成品獨立合併。測試使用 pytest 隔離 fixture、假 agent／假後端，新增模組第一行 `import _guard`；不連真 Drive。模組切分：`pmo/receive_queue.py` 管佇列、快照與階段；`pmo/spool_reader.py` 管 #653 協定鏡像；`pmo/receive_round.py` 協調 tick／inbox 讀信及復原；`pmo/inbox_resolve.py` 實作 resolve 與衝突離線修復。`cli.py` 只留 parser 與薄轉接，透過搬移既有 handler 抵銷新增行數，目標不超過目前 966 行加一小段且保持 1000 行以下；佇列整合不塞入 `inbox.py`。

新測試驗證：ready 順序與缺 messages 後援、身份／權限／symlink／壞檔／版本／鎖逾時；tick 與 inbox 交錯、以假讀者驗證本機鎖互斥；兩來源同 id 兩種順序與內容衝突、墓碑持久化；受控子行程在 §2 每個提交邊界終止與重啟，包括游標更新後父程序死亡、空批、壞輸出、寫入／fsync 故障、stdout 破管、外部 send 結果未知、部分階段失敗與 team 鎖逾時；以新增 `tests/fakes/fake_angareion.py` 子行程包裝腳本呼叫實際 Angareion CLI 的可注入假後端，透過真 adapter 和隔離 state 驗證快照包含所有游標更新、重啟後不漏不重及新身份廣播；使用受控首次觀察及後端派工時間驗證活動和 ack 的前／等／後邊界、延遲掃描、舊信、不同 team／ticket、tick 間隔超過門檻及先讀後 due；rebuild 有／無正文、已有人工欄位、dry-run 與無重發；遠端與廣播對照既有讀取行為。另測 spool 根目錄、鎖及 read.json 不可用時遠端仍交付、警告與恢復後補墓碑；降級期間兩來源同 id 不重送；同 id 衝突證據、已標記本機檔比對與離線修復；入列後墓碑前崩潰只補墓碑不重送或新建階段；unknown 下一輪與後續每輪均提醒、截斷及 resolve 後消失；切換游標作廢與回退還原；resolve 合法值、id 驗證、兩種結論、拒絕情境與重啟；測試使用隔離假資料及受控時鐘。

既有接縫完整清單（以 `grep -RInE 'pmo[ ._/]+(inbox|tick|teammsg)|from pmo import .*\b(inbox|tick|teammsg)\b|src/pmo/(inbox|tick|teammsg)' tests`，另查檔名與 import，並搜尋 `run_cli` 的 inbox read 呼叫、`run_tick(`、`pmo.adapters._run` 與 `Angareion().read()`；每項保留原斷言，因介面更動調整接縫而不刪弱語意）：

| 檔案（皆在 tests/unit） | 核對 |
|---|---|
| `_pmo_env.py`, `_pmo_dispatch_vectors.py` | 共用 fake、秘書向量 |
| `test_pmo_inbox.py`, `test_pmo_inbox_trust.py`, `test_pmo_suspected_dispatch.py` | 分類、送信、副作用與信任邊界 |
| `test_pmo_teammsg.py`, `test_pmo_watchdog_652.py` | 訊息、ack、活動與 due |
| `test_pmo_tick.py`, `test_pmo_tick_due.py`, `test_pmo_tick_state.py`, `test_pmo_tickstate.py` | round、watchdog、tick 狀態 |
| `test_pmo_rebuild.py`, `test_pmo_ledger.py`, `test_pmo_handoff.py` | rebuild、帳本、交接 |
| `test_pmo_ports.py`, `test_pmo_config.py`, `test_pmo_skill_consistency.py` | port、設定、CLI 與 skill 指令總覽完全相等 |
| `test_pmo_ops_adapters.py` | `_run` 假輸出經 `Angareion().read()` 的解析接線 |
| `test_pmo_decision.py` | `inbox read` 決定題不建單及輸出 |
| `test_pmo_wake.py` | tick 無事件時 `[idle]` 與 stderr 斷言 |
| `test_pmo_module_layout.py`, `test_pmo_wake_show.py`, `test_atelier_harness.py` | 模組依賴、讀原始碼／harness 文字 |
| `test_aicomm_inbox_local.py`, `test_aicomm_inbox_lock.py`, `test_aicomm_spool.py`, `test_aicomm_local_route.py` | 凍結格式、互斥及路由回歸 |

實作 PR 更新 `skills/pmo/SKILL.md`、操作文件的讀者獨占、備份、觀察時間限制、unknown 與 rebuild 限制；`skills/pmo/SKILL.md` 的 `## 指令總覽` 加入 `pmo inbox resolve <id> --action ack (--sent <outgoing-id> | --not-sent)` 與 `pmo inbox resolve-conflict <id> --keep local|remote`，並保持 parser 與總覽完全一致；現有 fake port 需支援受控 state 快照與故障注入。上線須先審查並確認部署前提，備份原游標與 state，停掉同身份其他讀者，在 round 鎖下提交初始化快照後將原路徑的游標原子改名至受保護備份位置並 fsync 目錄，確認原路徑不存在後才啟用新讀者；若中斷則保持讀者停止，檢查 DB 初始化旗標與備份後完成或還原。操作文件提供 `test ! -e "$ANGAREION_STATE_DIR/cursor-<identity-slug>.json"`（以實際 state 路徑和 slug 替換）檢查，並禁止舊 cron／腳本讀取該身分；移走舊游標不會阻止誤跑舊讀者，可能從初始位置讀取，仍須停用舊讀者；回退前先處理佇列與未讀 spool、移除 ready，再按確認過的游標遷移程序回退。不得直接刪掉未處理佇列。

## 4. 限制與交付邊界

- 本機直送只在 HOME／spool 與佇列存活期間耐久；備份必須一致包含佇列、spool、帳本及 team state。未讀正文不因年齡清理；既讀正文七日後可能清除，佇列留存直送正文供 rebuild，刪佇列、磁碟遺失或舊資料在上線前已清除則無法完整重建。SQLite、快照與墓碑隨時間增長，監看空間並備份，不自動裁剪。
- spool 根目錄、鎖或狀態不可用時遠端仍處理、警告並保留待補墓碑；期間依佇列 id 去重。恢復前其他不受支援的讀者可能重複消費；本機檔已被清理時不能再比對同 id 內容，且衝突若在遠端處理後才發現，已發生副作用無法撤銷。
- 結果不明的外部送信須人工查證；輸出和狀態各自持久化，崩潰可能重播事件。時鐘與 tick 延遲限制見 C-5／C-6；游標切換和同身份讀者限制見 C-4。#653 直送發佈後 fsync 失敗、容器重建與同 uid 信任邊界仍適用。
- 原始游標在切換後不會跟隨資料庫前進。回退須停所有讀者及處理 unknown 和佇列，移除 ready；把已提交快照原子還原至原游標路徑（不存在旗標則保留備份並移除游標），fsync 檔案和目錄，再使用舊讀者。回退後由舊讀者自行管理遠端游標；未處理本機信保留在 spool。回退跨過已持久交付但未處理項目會漏掉處理，故必須先清完。
