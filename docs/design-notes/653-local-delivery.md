# #653 同機送信設計 v5（PR A，待非作者審查）

基準 `d646d857a7d66300a8048bba9287364c69276251`；本文是設計，未實作或實測真機。範圍：**單一 `--to` 且沒有任何 `--mention` 時，目標在本機 sidecar 為 idle／running、ready 版本及身份相容且同 uid 存取檢查成立，走本機 spool；其餘走 Angareion。** 決策只看通訊事實，不看職位或 agent 種類。PR A 是 aicomm 本機發送、叫醒及 inbox 雙來源讀取，並凍結 §2 共用檔案契約；PR B 另單，見 §6。J-653-10 撤回 J-653-1 的節流；J-653-8 的 PMO 行為移到 B（J-653-9）。J-653-20 改寫 wait 為 `angareion wait` 子行程；J-653-21 定 ready 的建立順序與有效性。

## 1. 選擇與限制

採共享 spool 存正文、poke 只送短句和 id；不把正文塞進 poke。直送不寫頻道，`aicomm log`、其他機器及 PMO 的 Angareion log 看不到；spool 存續期間 7 天後清理已讀正文，未讀不依年齡刪。同機直送只在收件端 HOME 存活期間有效；容器重建清除 HOME 時，含未讀信即失，sender 不會得知。覆寫至其他位置時耐久性取決於該位置；指到能撐過重建的位置是部署選項，非本單要求。sidecar poke 記錄的保留期未驗，`--no-wake` 無 poke。批次留痕另案。本輪依 J-653-6、9、20、21 進行；PMO 是否已確認留痕取捨不在本設計中假設。

身份只取合法且非空的 `ANGAREION_IDENTITY`；未設定或不合法時不建立 `messages/` 或 ready、不直送，委由 Angareion 依原規則處理。這保留 aicomm 不讀設定檔的現行 spec，亦避免從不同來源猜身份；環境變數存在時與 Angareion 的身份優先規則一致。收件者必須以自己的身份環境執行 inbox；替別人設身份執行不構成身分驗證。同 uid 程序能互相冒用，這不是安全邊界。

## 2. 凍結的共用檔案契約 v1

**路徑與權限。** 預設根目錄 `~/.local/state/aicomm/spool`（展開 HOME，與未覆寫時 Angareion 預設 `~/.local/state/angareion` 同層；不依賴 XDG 或 sidecar 傳新變數）。`AICOMM_SPOOL_DIR` 有設定時必須非空且為絕對路徑；無效時本機路徑不可用。各程序必須有相同 HOME 或一致覆寫才能共用；不同 uid 不支援，走 Angareion。根、各身份目錄及 `messages/` 均為 0700、檔案 0600，owner 均須滿足 `st_uid == os.geteuid()`；安全開啟逐層拒絕 symlink、檢查 owner/mode，無法核實即不選本機。建立順序固定：收件端先逐層建立根、身份目錄與 `messages/`（0700、owner＝euid，逐層拒絕 symlink），全部成功後最後才寫 `ready.json`；sender 只寫 `messages/`，不建立任何目錄，目錄缺或不合格即後援。身份採合法 ASCII 地址本身作單一目錄名，驗證拒絕斜線、點目錄與非法地址；不做有碰撞的替換。根路徑不可用時收件端告警並仍讀遠端。部署須確認實際 HOME 與權限，Mac、worker 未實測。

**版式。** `spool/<identity>/ready.json` 是 UTF-8 JSON `{"version":1,"identity":"<identity>"}`；只有完全支援 v1 的讀者、用其自己的身份依上述順序建立（先 `messages/`、最後 ready），先完整寫同目錄 0600 暫存檔再原子替換。sender 嚴格檢查版本、身份、型別和權限，並要求 `messages/` 存在且 mode／owner 合格；只有 ready 而缺 `messages/` 或目錄不合格視為無效，後援。ready 是能力宣告，不帶時間、不證明當前實例；降版、撤銷或 id 重用前停用該身份選路，刪除其 `ready.json`，排空或交接未讀，再啟動新實例。GET 與 ready 非原子操作；漏做撤銷或檢查後換實例仍可能把信留在無能力讀者的 spool。A 上線前已存在的 PMO ready 必須移除，且 PMO 不得用 A 的 `aicomm inbox` 以 PMO 身份建立 ready；否則 A 無法保證 PMO tick 接收。B 的讀者就緒後才宣告 PMO ready。

**信件。** `spool/<identity>/messages/<ULID>.json` 為不可變 UTF-8 JSON：`{"version":1,"message":{...},"received_at":null}`。`message` 精確包含 `id, at, from, to, channel, urgency, content, attachments, mentions, in_reply_to, datatype`，型別及值遵循 `angareion.messages.message_to_dict`；`attachments` 按現行 CLI 建立（ticket 為首個 `{"name":"ticket","ref":"..."}`，其後是各 ref），`mentions` 為空陣列。`angareion` 不屬於該 JSON 輸出；格式版本由 envelope 的 `version` 表示。`at` 使用 `datetime.now(timezone.utc).isoformat()`，與 `now_iso()` 逐字相同；UTC ISO 8601、非零時六位微秒與 `+00:00`，例如 `2026-12-01T10:00:00.500000+00:00`。`received_at` 本機固定 null。所有字串採 UTF-8；id 為 ULID、檔名與 message.id 相同、to 與目錄身份相同。版本、結構或內容壞掉的檔保留並告警，不能標已讀或刪除。

**鎖與已讀。** `spool/<identity>/read.lock` 是固定 inode 的 0600 檔，使用 POSIX `flock` 排他鎖，不能以 rename 換掉或刪除；鎖只包本機掃描、交付、已讀記錄及清理，絕不包遠端網路。`spool/<identity>/read.json` 是 UTF-8 JSON `{"version":1,"read":{"<ULID>":"<RFC3339 UTC 已讀時間>"}}`，所有模式及未來兩個讀者共用一份；在鎖下以同目錄臨時檔、fsync、原子替換及目錄 fsync 更新。不存在視為空；損壞或不支援版本時停止本機讀取並告警，不能當空覆蓋。每次交付成功後才記 id；輸出與記錄之間崩潰可能重放。鎖取得失敗或狀態無法寫入要明示失敗，不能把未記錄的交付稱為精確一次。B 可獨立實作這份檔案協定，禁止 pmo import aicomm（D-16）；A 擁有協定定義，收件者擁有自己的 ready、已讀狀態與清理，sender 只新增不可變信件。跨來源若同 id，同一次合併只交付一次；重送新 id 不視為同信。跨來源跨次去重需 B 讀取遠端時也在相同鎖下查記 id；遠端 Angareion 游標仍獨立。

**發布與清理。** sender 在 messages 目錄寫 0600 臨時檔、fsync，以同檔系統不覆蓋的原子 link 發布 `<ULID>.json`，成功的 link 是送達點；之後刪暫存及 fsync 目錄。link 確定失敗且目標不存在時才可後援；link 已成功後不重送，即使目錄 fsync 失敗也 exit 0 並在 stderr 警告持久性未確認，斷電可能丟失。若系統呼叫結果不明，先檢查目標檔與預備內容是否完全相同；無法判定則 stderr 報結果未知、勿重送，exit 0，不走 Angareion；避免呼叫端因非零重送，但少數實際未發布的未知結果可能少送（J-653-19）。程序崩潰亦可能讓呼叫者不知道結果。每次 inbox 拿到收件鎖後清理已讀時間至少 7 天的正文；先保留 read.json 的墓碑，清理失敗告警，未讀與壞檔不刪。墓碑不自動過期；文件要求管理者監看 read.json／磁碟大小並備份，暫不提供安全自動裁剪。

## 3. PR A 執行契約

**選路與驗證。** 單一 `--to` 且沒有任何 `--mention` 時，目標在本機 sidecar 為 idle／running、ready 版本及身份相容且同 uid 存取檢查成立，走本機 spool；其餘走 Angareion。ready 有效依 §2。在發布及 GET 前驗參數（包括 channel、body、urgency、地址、reply id、ticket/ref 與互斥選項），與 Angareion 合法性差分測試；stdin 只讀一次並供後援重用。本機無法離線判斷 channel 是否存在，可能成功送到拼錯的 channel；更新 spec 的 channel-not-found scenario，僅保證遠端路徑驗證。GET 僅查本機 `/agents/<quoted-id>`；404、逾時、壞回應、狀態不符或 ready／權限失敗都走原 Angareion 一次。`--no-wake` 也做 GET，不 POST；非法 `AICOMM_SIDECAR` 在此路徑驗證失敗走 Angareion 且不叫醒。peer 上同 id 不查證；同 id 的其他機器收不到此本機信，部署須接受此限制。直接讀 Angareion 的讀者同樣看不到 spool。

**叫醒。** 本機發布後只用本機 sidecar POST，禁止 `_wake_elsewhere`／`sidecar_link.read`，包括 GET 後消失、404 或逾時；不得向 peer 嘗試。`--interrupt` 只在 running 時傳 true，self 與 `--no-wake` 不戳。任何 poke 失敗含 409 均 stderr 說明，已發布仍 exit 0、不可遠端重送（J-653-13，即使 `--require-wake`）；遠端路徑保留既有 exit 4 語意。stdout 首行 id。

**收件。** 非 wait 的每次 inbox 以 §1 身份依 §2 順序建立 `messages/` 與 ready，並讀本機及執行一次 Angareion read；wait 見下。一般及 `--mentioned` 均接收 `to` 等於自己之本機直送，兩種模式共用本機已讀；遠端模式游標仍由 Angareion 管理。兩來源合併去重後依 `(at,id)` 排序，`at` 先解析為 UTC 時間值，避免不同精度字串排序錯誤；JSON 輸出一個陣列，欄位為 §2 message 加 `received_at`；text 複製 Angareion `_format_message` 版面至 aicomm，以相同向量測試。遠端錯誤仍回報並傳遞既有錯誤碼，本機已成功輸出的信不重送。兩來源均空才顯示空提示。

JSON 合併須緩衝 Angareion 輸出，其子行程可能先推進遠端游標，父行程輸出破管時遠端信可能漏交；text 亦需合併／去重時有同一風險。這是採用雙來源合併的明確限制，PR A 更新 comm-skill spec 與文件的 aicomm 破管承諾；Angareion 直接 read 的承諾不改。本機部分 flush 成功才記已讀，但 flush 後記錄前崩潰仍可能重放。

**wait。** `--wait T` 在本機路徑可用時，以 §1 身份依 §2 順序建立 `messages/` 與 ready；無論本機路徑是否可用，都啟動一個子行程執行今天同一條 `angareion wait --timeout T`（保留 `--mentioned`，`--json` 不加）。父行程不自行輪詢遠端；本機路徑可用時，起始先掃一次本機，之後以 monotonic 時鐘每至多一秒掃本機 spool，每輪先看本機再看子行程；不可用時不掃本機。本機先有信：以自己記下的 pid 終止並回收該子行程（先 terminate、必要時 kill；不用 pkill，也不掃描其他行程），不轉送其輸出，依 §3 的過濾與格式輸出本機信並記已讀，不再執行遠端 read。子行程先 exit 0：照 §3 收件讀兩來源（含本機 spool）。子行程 exit 3：不再 read，exit 3。子行程 exit 2 或其他非零：照今天轉送輸出並原樣回傳、不讀。`T=0` 仍啟動子行程查一次；本機路徑可用時也掃一次：本機有信依上述本機先到處理，否則依子行程結果：exit 0 後 read、exit 3 或原錯誤碼。子行程無法啟動視為遠端錯誤 exit 2（與今天相同）。父行程正常結束及收到 SIGTERM／SIGINT 時終止並回收子行程；被 SIGKILL 時無法清理，子行程最晚在自身 `--timeout T` 後約 5 秒內結束（最後一次 check 的網路預算下限；stdout／stderr 管道已關，寫入失敗可能提前結束），不保證回收。操作耗時、後端故障或行程停滯不保證延遲（J-653-20）。

## 4. 受影響的讀者與呼叫端（完整清單）

| 路徑／角色 | 影響 |
|---|---|
| aicomm `_cmd_send`、`_poke_port`、`_wake_one`／`_wake_elsewhere`、`sidecar_link.read` | 加本機選路及只戳本機分支；遠端仍可查 peer；同 id 跨機限制見 §3。 |
| aicomm `_cmd_inbox`、同身份其他 inbox | §2 共用狀態、兩來源、wait、清理；同身份串行本機交付。 |
| aicomm log、直接 Angareion read／wait／log、skills 呼叫者 | 只見遠端或需更新使用說明；spool 不在 log。 |
| pmo send／reply／dispatch／handoff／teammsg／decision | reply 經 aicomm；dispatch 經 Angareion 埠，其他出口應檢視；留痕及未明送達風險見 §1／§2。 |
| pmo tick／inbox read（read_round）、後續 dispatch 等消費者 | A 不改；PMO 無 ready 時遠端收信。B 才依 §6 實作本機讀取。 |
| pmo inbox rebuild／list、status 與帳本 | A 不改；rebuild 僅從 Angareion log，不能重建本機信；B 處理，見 §6。 |
| sender、收件者、部署管理者 | sender 只寫 `messages/`、不建立目錄；收件者建立 `messages/` 與 ready（順序見 §2）、維護已讀與清理；管理者控制 HOME、撤銷與磁碟。 |

## 5. PR A 交付與測試

實作 PR 包含 `src/aicomm/spool.py`（§2 檔案協定）、`src/aicomm/protocol.py`（ULID、格式與驗證）、`cli.py`（選路與輸出）、分開的 spool／protocol／CLI 測試、必要的中立 stdlib 驗證及 `tests/conftest.py` 的 `AICOMM_SPOOL_DIR` 隔離。B 依 §2 實作，不 import aicomm。交付物一併更新 `openspec/specs/comm-skill/spec.md`，並通過 `openspec validate`：

- 修改現行 send 必經 Angareion（原第 9 行）、ticket 與一般 ref 交給 Angareion（原第 20、31 行）、不叫醒時完全不請求 sidecar（原第 194、220 行）、wait 先以 Angareion wait 阻塞（原第 231 行）、require-wake 一律 exit 4（原第 455 行）的 Requirement／Scenario，明列本機分支。
- 新增本機選路條件、指向 §2 的 spool 契約、ready、本機已讀、後援、`--no-wake` 只 GET、wait 時序與子行程清理、exit 0／2 區別的 Requirement／Scenario；同步 channel 不存在、aicomm 破管、身份來源與留痕承諾。
- 依同一組行為更新 `docs/aicomm.md`、`skills/aicomm/SKILL.md` 與 argparse `--require-wake` 說明，明列本機發布後叫醒失敗及結果未知 exit 0，遠端路徑的既有退出碼另述。
- 提供下列重建前檢查給 PMO 納入其重建清單；PMO 更新其文件。

設計 PR 與實作 PR 分開。所有測試用隔離 fixture、fake Angareion／sidecar；網路測試以 socket 攔截記錄連線，確認本機 send 不接觸非 loopback 且不呼叫 Angareion；inbox 仍呼叫遠端。真機及 GitHub rate limit 的隔離帳戶驗收未做。

1. 單一 to、相容 ready、idle／running；長時間閒置後仍可選路；無身份、壞／缺 ready、版本／身份不符、只有 ready 而 `messages/` 缺或目錄 mode／owner 不合格、不同 uid、不安全 mode／symlink、空或相對覆寫、不同 HOME／不可寫、GET 404／壞回應／逾時及廣播／mention 均依契約後援。測預設路徑在沒有覆寫變數的 sidecar 子程序下可用，Mac／worker 實機另驗。
2. 先發布後 poke；`--no-wake` 只 GET（含非法 override）、self、interrupt、409、逾時、require-wake、本機發布後目標消失且 peer 有同 id，斷言無 peer GET／POST、無重送、exit 0。遠端路徑原退出碼；發布前失敗、原子競爭、link 結果未知及 fsync 失敗的輸出／碼分別驗證。
3. 非 wait 本機與遠端正常／錯誤／空、每次均呼叫遠端、JSON 單陣列與 text、完整欄位和 ticket／ref、多行、stdin、輸入驗證差分；同一訊息兩條路徑以相同 id／時間及受控 received_at 比較形狀與格式。一般與 mentioned 各自讀直送、同一身份模式切換不重複；同批跨來源 id 去重；本機與遠端同秒不同精度時間向量驗證合併順序。
4. wait 以假 `angareion wait` 子行程與可控時鐘驗：本機先到（終止並回收子行程、只輸出本機信、不再遠端 read）、遠端先到（子行程 exit 0 後照 §3 讀兩來源）、逾時不 read 且 exit 3、遠端錯誤 exit 2、零秒、每秒輪詢界線；子行程只用記下的 pid 終止；父行程正常結束與 SIGTERM／SIGINT 時子行程被回收，SIGKILL 時子行程最晚在自身 timeout 後約 5 秒內結束；破管驗證遠端游標可能前進並核對文件；本機輸出／記錄間崩潰重放、並行讀者、壞狀態 fail closed、損壞信保留、七天邊界、清理失敗、未讀保留與墓碑增長。
5. 守門以 Python AST 排除註解與一般識別字子字串；禁止 import 已知角色／種類解析表；偵測條件比較中對身份以 `split('-')` 取片段再比較字串常數的直接形式，含 `if`／`while`／條件運算式，測正反例。`search` 含 `arch` 是識別字子字串，不得誤抓；此守門不是所有語意變形的證明。用 `demo-pm-t1-1`、`x-impl-y` 等合法 id 的行為測試，確認選路僅由 §3 通訊事實決定。

既有受影響測試依行為檢視：`tests/unit/test_aicomm_send.py`、`test_aicomm_inbox.py`、`test_aicomm_log.py`、`test_aicomm_docs.py`、`test_aicomm_fakes_guard.py`、`_aicomm_fakes.py`、`test_angareion_log_e2e.py`、`test_atelier_harness.py`、`test_pmo_dispatch.py`、`test_pmo_open.py`、`test_pmo_ops.py`、`test_pmo_ops_adapters.py`、`test_pmo_ops_jobs.py`、`test_pmo_ports.py`；核對 send 先遠端、no-wake、inbox／wait 與文件斷言。`test_aicomm_inbox.py` 的既有 wait 斷言（無本機信時 `wait`→`read`、逾時與錯誤不 read、`--mentioned`／`--json` 引數）在空 spool 下維持；本機先到、子行程終止與孤兒清理是新測試。ready 先 `messages/` 後 ready 的順序沒有既有測試（spool 尚未實作），由新 spool 測試與 B 骨架驗。B 相關的 `test_pmo_tick.py`、`test_pmo_inbox.py`、`test_pmo_rebuild.py`、`src/pmo/fakes.py` 本輪作回歸參考，B 的測試骨架見 §6。測試未執行。

### worker 重建前檢查

先停止對該 worker spool 的新投遞與讀取，逐一在各席位實際使用的 HOME、身份及 `AICOMM_SPOOL_DIR` 環境執行下列唯讀檢查；任何未讀、壞狀態或檢查失敗都先排空或交接，確認後才重建。停寫須維持到重建完成；檢查無法阻止後續投遞。命令不建立 ready 或改寫檔案，輸出不含正文；實機流程尚未驗證。

```sh
python3 - <<'PY_CHECK'
import json, os, pathlib, sys
root = pathlib.Path(os.environ.get("AICOMM_SPOOL_DIR", str(pathlib.Path.home() / ".local/state/aicomm/spool")))
identity = os.environ.get("ANGAREION_IDENTITY", "")
if not root.is_absolute() or not identity or identity in (".", "..") or "/" in identity or "\\" in identity:
    sys.exit("檢查失敗：spool 路徑或身份無效")
base = root / identity
try:
    if not base.is_dir():
        raise ValueError("身份 spool 不存在；請確認 HOME、覆寫及身份")
    state = base / "read.json"
    data = json.loads(state.read_text()) if state.exists() else {"version": 1, "read": {}}
    if data.get("version") != 1 or not isinstance(data.get("read"), dict):
        raise ValueError("不支援的已讀狀態")
    messages = base / "messages"
    if not messages.is_dir():
        raise ValueError("messages 目錄不存在")
    unread = [p for p in messages.glob("*.json") if p.stem not in data["read"]]
    print(f"未讀檔案數：{len(unread)}")
    sys.exit(1 if unread else 0)
except (OSError, ValueError, TypeError, AttributeError) as exc:
    sys.exit(f"檢查失敗：{exc}")
PY_CHECK
```

此檢查按檔名與已讀狀態計數，尚未記已讀的壞信件也視為待處理；不能證明重建安全或取代停止投遞的部署程序。

## 6. 後續：PR B（另開 d）

B 引用 §2 原樣契約，不 import aicomm：tick 與 `pmo inbox read` 讀 spool，tick 以自身身份依 §2 順序建立 `messages/` 與 ready（先 `messages/`、最後 ready；不得只寫 ready），與 aicomm 共用鎖及已讀；與遠端同 id 去重。tick 的鎖等待須有明確上限、超時告警並跳過本機，不能無限等待；交付與帳本持久化的崩潰順序需 B 設計，不能宣稱精確一次。測試骨架：tick 讀信與 ready（含先 `messages/` 後 ready 的順序；只有 ready 缺 `messages/` 時送件端後援）；tick／inbox 交錯互斥和重放；跨來源同 id；鎖逾時；故障後恢復；既有 `test_pmo_tick.py`、`test_pmo_inbox.py`、`test_pmo_rebuild.py` 與 fake 的回歸。

直送信不在 Angareion log，刪帳本後單靠 rebuild 無法恢復；保留帳本及 spool／已讀備份，或人工從保留的正文恢復，七天後正文可能已清理。B 須設計並測試 rebuild／帳本處置，不能把既有 D-17 的全量可重建承諾套用到直送信。A 合併後由 PM 立即開 B 並回報 PMO（J-653-9）；A 部署時遵守 §2 的 PMO ready 限制。
