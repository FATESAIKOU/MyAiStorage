# #663 aicomm 拆分設計 v1

狀態：作者提案，待非作者審查；基準 `5d67273546c1cf2d50d22b711e01f5842b65ccd3`。只設計，不改實作。#653 的 J-653 裁定與 `653-local-delivery.md` §2 凍結契約照舊，不重議。

範圍：行為不變地把 inbox 協調搬到 `aicomm.inbox`、本機送信協調搬到 `aicomm.local_send`；CLI 保留解析、參數驗證、遠端後援、跨機叫醒與結果處置。契約以 §3 C-1～C-8 為準，受影響既有測試與接縫只在 §4 完整列出。

## 1. 邊界與介面

依賴方向：`cli → {inbox, local_send, exit_codes, sidecar_link}`；`inbox → {exit_codes, protocol, spool}`；`local_send → {exit_codes, protocol, spool}`；`spool → protocol`；`exit_codes` 只依賴標準庫。PR 1 後 CLI 暫時仍直接依賴 `protocol`／`spool`；PR 2 搬完後移除 CLI 對兩者的 import，並移除不再使用的 `contextlib`／`signal` import。兩個新模組均可依賴標準庫，不 import cli 或彼此；不引入 pmo 依賴。CLI 是組裝點，port 是呼叫端提供的值，不透過模組初始化時捕捉測試替身。

PR 1 搬 issue 列出的 `_Batch`、`_local_identity`、`_local_reader`、`_local_session`、`_json_items`、`_emit`、`_merge_sources`、`_parse_read_json`、`_read_remote`、`_deliver_with_remote`、`_emit_locals`、`_mark`、`_local_peek`、`_deliver_local_if_any`、`_wait_command`、`_spawn_wait`、`_WaitInterrupted`、`_signal_guard`、`_terminate`、`_inbox_wait`、`_inbox_read_after_wait`；連同只供 inbox 使用的 `_is_empty_read`、`EMPTY_INBOX_HINT`、`SPOOL_WARN`、`SPOOL_READ_STOPPED`、`SPOOL_BAD_FILE`、`SPOOL_REMOTE_UNREADABLE`、`SPOOL_REMOTE_RAW`、`WAIT_POLL_INTERVAL`。`_cmd_inbox` 留在 CLI：先驗有限且非負的 wait，失敗仍 raise `UsageError`，再呼叫 `inbox.run`。reader 在 `inbox.run` 中依既有順序建立。

PR 1 新增獨立的 `aicomm.exit_codes`，將 CLI 現有的 `EXIT_OK = 0`、`EXIT_USAGE = 1`、`EXIT_BACKEND = 2`、`EXIT_TIMEOUT = 3`、`EXIT_NOT_WOKEN = 4` 全部移到此單一來源；CLI 與 inbox 從此處取用，PR 2 的 local_send 也從此處取用，`LocalSendResult.code` 預設使用 `exit_codes.EXIT_OK`。不在各模組重複定義，也不從 CLI 重新匯出作相容別名。退出碼是命令契約，放獨立小模組可避免把它混入 spool 資料格式的 `protocol`，且依賴方向無環。子行程其他非零碼仍照原樣傳遞。

公開介面（內部套件介面，CLI 本身仍是使用者介面）：

```python
# inbox.py
@dataclass(frozen=True)
class InboxOptions:
    wait: float | None
    mentioned: bool
    json: bool

@dataclass(frozen=True)
class InboxPorts:
    angareion: Callable[[list[str], str | None], tuple[int, str, str]]
    relay: Callable[[str, str], None]

def run(options: InboxOptions, *, ports: InboxPorts) -> int: ...

# local_send.py
@dataclass(frozen=True)
class LocalSendOptions:
    to: str | None
    mention: list[str]
    channel: str
    body: str
    urgency: int | None
    ticket: str | None
    ref: list[str]
    in_reply_to: str | None
    no_wake: bool
    interrupt: bool

class LocalSendResult(NamedTuple):
    handled: bool
    code: int = exit_codes.EXIT_OK
    skip_wake: bool = False

@dataclass(frozen=True)
class LocalSendPorts:
    sidecar_base: Callable[[], str]  # 可 raise ValueError；讀現有環境 override
    request: Callable[[str, str, dict | None, float], tuple[int, bytes]]
    agent_state: Callable[[bytes], str | None]
    poke_local: Callable[[str, str, str, bool, str], WakeResult]
    unknown_wake: Callable[[str], WakeResult]
    get_timeout: float
    wakeable_states: tuple[str, ...]

def try_send(options: LocalSendOptions, identity: str | None,
             stdin_text: str | None, *, ports: LocalSendPorts) -> LocalSendResult: ...
```

`WakeResult` 是結構型別 `Protocol`，在 `local_send` 定義唯讀 `line: str`；實際由 CLI 既有 `_Wake` 滿足。`unknown_wake(name)` 是 CLI 對 `_unknown(name, REASON_INTERNAL_ERROR)` 的窄包裝。`sidecar_base()` 包裝既有 `sidecar_base(os.environ.get(SIDECAR_ENV))`，執行時讀環境。`request`、`agent_state`、`poke_local` 直接指向 CLI 現有實作；CLI 每次命令執行時組 ports，`get_timeout`、`wakeable_states` 取當時值。`_poke_local`、`_poke_body`、`_request`、`_Wake`、其回應解析、逾時與叫醒原因碼全部留 CLI：它們是原先本機／跨機叫醒共用的單一實作，經上述窄 port 提供本機選路；不複製 body 規則，也不改 D-28 的逐埠查、戳、合併及原因碼歸屬。`_local_message`、`_try_local_send` 的內容搬到 local_send，後者改名 `try_send`，`_LocalSend` 改為 `LocalSendResult`；本機警告常數跟著搬。`_cmd_send` 的候選人計算、stdin 只讀一次、遠端命令與後援、wake 處置仍在原位置。

`InboxPorts.angareion` 使用同一 `_angareion`，呼叫時明給第二參數 `None`；`relay` 同既有 `_relay`。標準輸出、錯誤輸出仍在使用時讀 `sys.stdout`／`sys.stderr`，環境在使用時讀 `os.environ`；`subprocess.Popen`、`signal`、`os` 由 inbox 自己使用。需要假子行程時 patch `inbox.subprocess.Popen`，不是在定義函式預設值時抓住真物件。跨機查詢假時鐘仍 patch `cli.time.monotonic`，因其程式留在 CLI。現有等待使用 `child.wait(timeout=WAIT_POLL_INTERVAL)`，不是自行 monotonic 算 deadline；搬移時維持此事實，用 fake child 的 wait 驅動輪次，不宣稱現有 wait 使用假時鐘。spool 時間接縫仍歸 spool。port 與選項均按次建構，避免測試 monkeypatch 不生效。

## 2. PR 與量測

建議兩個 PR，PR 1 合併後 PR 2 rebase：分別隔離收件鎖／子行程與送信發布風險；一次 PR 少一次整合，但兩組高風險路徑同時改較難審。#663 是 d、issue 寫兩 PR；若工單制度要求一個 PR，由 PM 決定工單切分，設計不自行改 issue。每個 PR 可獨立執行、回歸並符合 §3、§4，不需依賴後續 PR 補回行為。

- PR 1：inbox 與 exit_codes 模組、CLI 轉接及 §4 對應測試；以基準 1240 行減搬移約 360 行，目標 `cli.py < 950`；具體數字由實作後 `wc -l` 測量，不把估算當結果。
- PR 2：local_send 模組、CLI 組裝 port 及 §4 對應測試；目標 `cli.py < 850`，仍須低於 1000。現有共用 wake 留 CLI，勿為行數移動 D-28 職責。
- 各 PR 執行 §5；以該 PR 對合併基底跑 `.github/workflows/quality.yml` 所指定固定版本 qmetrics，檢查 Q1 與 parse、重複函式、crossing_1000 等報告，CI 必須通過；搬移可能被判 AST 重複或其他門檻，不能事先保證綠燈。若 fail 先查指標與刪除來源是否正確，必要時提架構審查；不得把既有 #659 豁免當自動授權。新檔也需在 1000 行以下。行數不足或 qmetrics 失敗時 PR 未完成。

## 3. 行為契約與驗證

C-1 **命令與輸出**：驗證順序、引數、stdin 單次讀取及重用、stdout/stderr 字節內容／順序與退出碼不變，含無信提示、JSON 單文件、非法 wait、send 驗證、後端失敗及遠端 `--require-wake` exit 4。跑原 CLI 假後端測試並加搬移前後相同固定向量的命令層比對，捕獲兩流與退出碼。

C-2 **選路與發布**：資格與順序照 #653 §3，ready 先於 GET；只有確定未發布才後援 Angareion 一次。發布成功、結果未知、目錄 fsync 警告、poke 失敗均不重送；未知結果及本機叫醒失敗（含 require-wake）照舊 exit 0。測未 ready、無身份、狀態、壞 override、廣播／mention、no-wake、self、interrupt、發布失敗／未知／fsync／poke 409／timeout，逐項核對呼叫次數、spool、兩流與碼；本機發布後不查 peer。

C-3 **持久格式**：不改 protocol／spool 的 ready、messages envelope、檔名／欄位、時間與權限、read.json、原子 link／fsync、固定 inode flock、清理及壞檔處置；逐字定義引用 #653 §2。跑 spool／protocol 既有向量，並由 CLI 檢查實際檔與已讀狀態及 ready 建立順序；不以 mock 取代持久格式測試。

C-4 **網路與鎖**：遠端 read 在本機鎖外；先 peek、解鎖後遠端讀，然後重新取得鎖掃描再交付。安排另一讀者在遠端 read 期間取得鎖並標記，證明網路期間鎖可取得、重新掃描不重交付；也測同身份並行、鎖忙／損壞狀態 fail closed。不可把遠端呼叫移入持鎖區。

C-5 **合併與已讀**：保留遠端優先的同 id 去重、UTC `(at,id)` 排序，text／JSON 格式、遠端不可解析時原文去向及錯誤碼；本機輸出成功 flush 後才標已讀，寫狀態失敗告警且可能重播。測兩來源、時間精度、遠端錯誤／壞 JSON、flush 失敗不標記、flush 後標記失敗及重播。遠端游標可能先前進、flush 與記錄間崩潰可重播，仍是既有取捨。

C-6 **wait 與回收**：保持現行 spawn 命令、首輪及每輪本機優先、child 結束後最後一次本機檢查、每次等待最多 `WAIT_POLL_INTERVAL`，本機先到不遠端 read；子行程 0 才 read、3 與其他非零原樣回傳，零秒及 spawn 失敗照舊。以 fake child／可控時序驗順序和輸出、各碼與 read 次數；本機先到、破管、SIGTERM／SIGINT 均驗記下的 child 被終止及回收；信號案例另驗父程序原信號結束；只處置自己啟動的 child。維持 terminate→wait 5 秒→必要時 kill→wait 5 秒→communicate 的既有處置與例外分支；SIGKILL 的自身 timeout 約加 5 秒為 #653 的推論，不能宣稱已實測或保證回收。

C-7 **叫醒共用**：本機與 peer 保留共用 body、解析與 wake line，ref／via、queued、record、interrupt、超時及拒絕碼原樣；本機發布路徑只呼叫 local poke。既有 send 和 local route 測試檢查實際 GET／POST body、wake 行與出口碼，含 peer fallback。

C-8 **依賴與測試接縫**：兩個新模組不得 import cli；完整既有受影響接縫按 §4 搬移，斷言與 fake 強度不減。以 AST import 檢查與原測試驗證，避免臨時相容別名掩蓋錯誤接縫。退出碼只在 `exit_codes` 定義，CLI、inbox、local_send 各自直接取用；PR 1 驗前兩者，PR 2 再驗三者。新增測試固定五個常數的數值並以 AST 檢查單一來源與依賴方向，搭配 C-1／C-2／C-6 命令層測試綁住實際退出碼。

## 4. 受影響既有測試與注入點（完整清單）

以下按基準檢索 `tests/` 中 aicomm 使用、新搬移符號及讀取 `src/aicomm/cli.py` 原始碼的直接路徑與 glob；行號供定位。原行為斷言均保留，不以刪除／跳過取代。各列也是回歸範圍，未直接 patch 的測試仍從 CLI 執行。

| 檔案 | 必須調整或驗證 |
|---|---|
| `tests/unit/test_aicomm_inbox.py:164` | `_is_empty_read` 改 `inbox._is_empty_read`；其他 CLI 測試不變。 |
| `tests/unit/test_aicomm_inbox_local.py:126,236,250,263,275,291,312,313,318,390,446,476,540,546,552` | `_angareion` 留 `cli` patch（port 每次組裝）；`SPOOL_REMOTE_UNREADABLE`／`SPOOL_REMOTE_RAW`、`_local_peek`、`WAIT_POLL_INTERVAL`、`_emit_locals`、`_deliver_local_if_any` 改指 `inbox`。`spool.Reader.mark_delivered` patch 保持原處。所有既有測試仍跑。 |
| `tests/unit/test_aicomm_local_route.py:189-193` | `cli.POKE_TIMEOUT` 保持：`_poke_local` 留 CLI，呼叫時讀值；`spool.publish` 失敗注入、socket 假 sidecar 仍 patch 原位置；其餘原斷言不變。 |
| `tests/unit/test_aicomm_role_guard.py:116,122,147` | 兩項 AST 守門透過 `src/aicomm/*.py` 的 glob 讀取各檔原始碼（包含 cli.py），維持掃描與斷言，新模組自動納入；直接呼叫改為 `local_send.try_send`，建立真實形狀 options 與不應被呼叫的 fake ports；保留非法身份斷言及守門正反例。 |
| `tests/unit/test_aicomm_send.py` | `_request`、`_poke_body`、`_poke_answer`、`_agent_state`、timeout、wake 常數等仍留 CLI，原 monkeypatch、直接呼叫及 peer fake 不搬；完整回歸。 |
| `tests/unit/_aicomm_fakes.py`、`test_aicomm_fakes_guard.py` | `run_aicomm` 繼續呼叫 `cli.main`、隔離環境與 fake Angareion／sidecar 不變；guard 不放寬。 |
| `tests/unit/test_aicomm_protocol.py`、`test_aicomm_spool.py` | 既有 protocol／spool 假時鐘、OS 故障、鎖、檔案斷言與 monkeypatch 仍在原模組；完整回歸。 |
| `tests/unit/test_aicomm_log.py`、`test_aicomm_docs.py` | log 與文件行為不變，完整回歸。PR 1 的 `test_the_hint_in_the_cli_matches_the_documented_remedy`（:152-154）與 `test_cli_hint_contains_appended_plain_sentence`（:191-197）讀原始碼的路徑改為 `inbox.py`，純接縫更新，斷言不變；`test_injection_literals_sync_with_cli`（:200-202）仍讀 `cli.py`，因 `_user_specified_recipient` 留在 CLI，斷言不變。 |
| `tests/unit/test_angareion_log_e2e.py`、`test_atelier_harness.py`、`test_pmo_dispatch.py`、`test_pmo_open.py`、`test_pmo_ops.py`、`test_pmo_ops_adapters.py`、`test_pmo_ops_jobs.py`、`test_pmo_ports.py` | #653 列出的相鄰呼叫端回歸；維持 fake／隔離，不動 PMO 契約。 |

`test_pmo_wake_after_send.py`、`test_pmo_watchdog_652.py` 只含 aicomm 提示文字，沒有搬移接縫；納入完整 unit 回歸。`tests/integration` 本次文字檢索未找到 aicomm 引用。

新測試需補上 C-4 的遠端期間實際取鎖與重掃、C-5 flush 失敗後未標已讀、C-6 可控 child 時序／訊號回收及 C-8 無反向 import；先核對既有測試已覆蓋的具體斷言，只補缺口。假 sidecar 繼續使用現有 world；新增 port 單元測試可提供假 callable，需另保留端到端 fake sidecar 測試。不得用真的 Drive、真 agent 或真 sidecar。

## 5. 驗收與風險

兩 PR 各跑 §4 所列 aicomm 檔及相鄰回歸、相關新增測試與 `uv run pytest tests/unit`，遵守 `tests/conftest.py` 的隔離；另執行 `git diff --check`、行數與 CI qmetrics。依各 PR 影響執行 integration 中既有 aicomm 相關測試（先檢索清單），記錄 skip 與原因。只停自己記下 pid 的程序。比較輸出要以固定假資料和隔離路徑測，不接真機。

風險集中在 C-2 發布後分支、C-4 鎖邊界、C-5 flush 與標記、C-6 信號／子行程：搬函式時保留 try/finally 及例外捕捉範圍，不把函式拆成跨鎖回呼或擴大 catch；port 在呼叫當次解析，避免 fake 被早綁定。既有 #653 限制（spool 不在遠端 log、容器 HOME 消失、未知發布結果可能少送、遠端游標先前進、SIGKILL 無法回收）不因重構消失。設計僅據靜態讀碼，實作前後行數、qmetrics、測試結果與實機行為尚未驗證；作者提案須非作者審查。
