# #704 aicomm direct／cli 的 sidecar 共用層（設計 v1.1）

狀態：設計提案 v1.1。核准者模式（預設）的設計作者：專案架構師；**待非作者審查**（架構師自審不算核准；見 §0 最後一條與 §11）。v1.1 依 `REPORT-704-rev.md` 中1～3 修正（C-8 兩條斷言、§7.7 的 direct 紅燈依據、未知 409 的負對照）；中4 由 PM 處理：本單只抽共用，peer 簽章另開 #714（§6）。
基準：main `f5eae55a`（#713 之後）。下面引用的行號都是這個基準的；實作時以符號名為準。
範圍：只設計，不改 `src/`、`tests/`。實作建議 1 個 PR。工單是 #704（d 單；改模組界線，必經架構師）。

## 0. 一頁摘要

- 新增 `src/aicomm/sidecar_api.py`：aicomm 對 sidecar 兩個端點（查一個 agent、戳一個 agent）的**共用字彙與答案讀法**。純函式、只依賴標準庫。
- 依賴方向 `cli → sidecar_api`、`direct → sidecar_api`；`sidecar_api` 不 import 任何 `aicomm.*`，沒有環。C-8 的 AST 守門補上這個模組。
- 抽走的是重複的**解析**與**分類骨架**：`answer_fields`／`error_code`／`agent_state`／`state_reason`／`poke_payload`／`classify_lookup`／`classify_poke`。
- direct 與 cli 的分類表**刻意不同**（#701 設計 §7.2 D4），差異用 `PokePolicy`（五個結果槽）與 `classify_lookup(unreadable=…)` 注入；不複製、不抹平、不把 unknown 409 當明確失敗。
- 傳輸（direct 的 `http.client` 先 `connect()` 再寫；cli 的 `urllib`＋停用 proxy）與 timeout 常數留在原處：它們是各自的行為契約與測試接縫，統一會改變行為（§6）。
- peer 路徑對齊 `sidecar remote` 簽章**不在本單**：那是 #701 B1 的未驗項，會改變 wire／認證／部署假設，另開後續單 #714（§6）。
- 契約 C-1～C-7；每個共用函式都有「改壞共用函式，direct 與 cli 兩邊的對應測試都轉紅」的對照（§7.7）；既有 aicomm 測試的斷言不改。

### 0.1 設計判斷點（架構師）

- 模組名 `sidecar_api`：與 `sidecar_link`（link 檔格式）分開，也不叫 `sidecar`（容易被讀成 sidecar 本體）。
- 共用的是**解析與分類骨架**，不是兩張分類表；表用 `PokePolicy`（五槽）與 `classify_lookup(unreadable=…)` 注入。這是保住 #701 D4 的最小切法。
- transport、timeout、`wake:` 行、outbox、exit code 留在 caller；不為了消行數搬它們（§10）。
- 新測試只補 direct 側缺的行為：§7.6 的三個查詢案例，加上 `test_d5`／`test_d6` parametrize 的平面 `code`、字串 `error`、深層 JSON 三個 409 形狀；cli 側既有測試已覆蓋同一個共用層。
- C-8 只**加**新斷言，既有的五碼與模組方向測試不動（§5）。

PM 未指示、由我提議（PM 可改）：

- 1 個 PR（建議；§8）。
- n1 的 C-8 五碼以外單一來源硬化（§5 第 4 點，可選）。
- 後續 peer 簽章 d 單 #714 由 PM 開（§6）。

## 1. 現況與問題

`direct.py` 是 #701 B1 的 `aicomm send --direct`，它自己寫了一份 sidecar 答案的讀法與跨機查詢／戳；`cli.py` 的是另一份（#701 審查 W3）：

| 重複 | direct.py | cli.py |
|---|---|---|
| JSON 讀取 | `_answer`（218-223） | `_answer_fields`（363-371） |
| 錯誤碼 | `_error_code`（226-236） | `_error_code`（382-399） |
| agent 狀態 | `_look` 的 200 分支（254-258） | `_agent_state`（353-360）、`_query_port`（465-486） |
| 戳的分類 | `_poke`（261-300） | `_refusal_code`（402-414）、`_poke_answer`（426-442） |
| `state-<state>` | `_state_reason`（303-304） | `_wake_elsewhere`（576）、`_wake_one_inner`（620） |
| poke body | `poke_payload`（144-146） | `_poke_body`（451-456） |
| 字彙 | `VIA_*`、原因碼（57-96） | `POKE_VIA_*`、`WAKE_QUEUED`、原因碼（57-139） |

兩張表不是偶然不同，是**刻意不同**：

- direct：409 只有 `agent_not_running`／`agent_awaiting_answer` 是明確拒絕（exit 5，可重送）；其他 409（`poke_timeout`、不認得的碼、讀不懂的 body）是 unknown（exit 6，可能已戳出，勿重送）。4xx 的其他碼是明確拒絕（exit 5）；5xx／其他 2xx 是 unknown（exit 6）。見 `direct.py:290-300`。
- cli：訊息已由 Angareion 送出，戳只是 best effort；任何 409 都是 `not-woken`（`agent-not-running`／`awaiting-answer`／`http-409`），任何非 200 都是 `not-woken http-<status>`，exit 0。見 `cli.py:437-442`。

#701 的 D4 特別寫「不能將既有 `_poke_answer` 的所有 409 當明確失敗」。抽共用若用一張表，direct 的 exit 5／6 會錯、或 cli 的 `not-woken` 會錯；這是本設計的第一個約束。

第二個約束是 C-8（`tests/unit/test_aicomm_exit_codes.py`）：`direct` 不得 import `cli`（`cli` 已經 import `direct`，反向就是環）。所以共用只能放在兩邊都能 import 的第三個模組。

## 2. 模組切割

新增 `src/aicomm/sidecar_api.py`。名稱不叫 `sidecar`（容易被讀成 sidecar 本體）、也不併進 `sidecar_link`（那是「哪幾台機器」的檔案格式，不發 HTTP、不做原因碼）。

| 模組 | 職責 | 不做什麼 |
|---|---|---|
| `sidecar_api.py`（新） | sidecar 兩個端點的共用字彙與答案讀法：JSON 物件、`error.code`、`state`、原因碼字串、`state-<state>` 的 token 規則、poke payload 欄位，以及把一個查詢／戳的狀態碼分成各 caller 要的類。純函式，只依賴標準庫。 | 不開連線、不選 timeout、不決定 exit code、不拼 `wake:` 行、不讀 `sidecar_link`、不碰 outbox、不 import 任何 `aicomm.*`。 |
| `cli.py`（改） | 保留組裝、參數驗證、傳輸（`urllib`、`_OPENER`、`_request`）、本機／跨機流程、`wake:` 行、exit code；解析與分類改用共用層；保留測試接縫的名稱（§7 的 C-7）。 | 不再自己寫 JSON／`error.code`／`state`／`state-<state>`／poke payload 欄位。 |
| `direct.py`（改） | 保留 transport（`http.client`、先 `connect()` 再寫）、outbox、`Result`、exit 5／6、`send`；解析與分類改用共用層。 | 不 import `cli`；不改 peer 路徑的未簽章 HTTP；不改 outbox。 |

## 3. 公開介面

```python
# src/aicomm/sidecar_api.py — 標準庫只；不 import aicomm.*
from typing import NamedTuple

# --- 端點字彙（兩個 caller 共用） ---
VIA_LOCAL = "aicomm"
VIA_PEER = "aicomm-peer"
QUEUED = "queued"

# --- 原因碼（跨模組共用的字串；單邊專用的留在 caller；`REASON_POKE_TIMEOUT` 由 cli 使用） ---
REASON_NOT_FOUND = "not-found"
REASON_PEER_UNAVAILABLE = "peer-unavailable"
REASON_LOOKUP_INCOMPLETE = "lookup-incomplete"
REASON_BAD_ANSWER = "bad-answer"
REASON_AGENT_NOT_RUNNING = "agent-not-running"
REASON_AWAITING_ANSWER = "awaiting-answer"
REASON_STATE = "state-"      # prefix: state-<state>
REASON_HTTP = "http-"        # prefix: http-<code>
REASON_POKE_TIMEOUT = "poke-timeout"

# --- 查詢的類 ---
FOUND = "found"          # 200 + 可讀的 state
ABSENT = "absent"        # 404
UNREADABLE = "unreadable"  # 200 + 讀不到 state
UNREACHABLE = "unreachable"  # 非 200、或傳輸失敗（由 caller 給）

class Lookup(NamedTuple):
    kind: str            # FOUND / ABSENT / UNREADABLE / UNREACHABLE / 呼叫端給的 unreadable
    state: str | None

# --- 戳的類與策略 ---
class PokePolicy(NamedTuple):
    accepted: str        # 200
    refused: str         # 409 + 已知拒絕碼
    ambiguous_409: str   # 409 + 讀不到／不認得的碼
    client_error: str    # 其他 4xx
    other: str           # 5xx、其他 2xx、3xx、壞狀態

class PokeVerdict(NamedTuple):
    kind: str            # PokePolicy 的槽值
    reason: str          # 被接受時 ""；否則原因碼
    queued: bool = False

def answer_fields(body: bytes) -> dict | None: ...
def error_code(answer: dict | None) -> str | None: ...
def agent_state(answer: dict | None) -> str | None: ...
def state_reason(state: str, *, malformed: str) -> str: ...
def poke_payload(text: str, *, interrupt: bool, via: str, ref: str | None) -> dict: ...
def classify_lookup(status: int, answer: dict | None, *, unreadable: str) -> Lookup: ...
def classify_poke(status: int, answer: dict | None, policy: PokePolicy) -> PokeVerdict: ...
```

### 3.1 語意與拒絕條件

- `answer_fields(body)`：`json.loads` 的結果是 dict 就回它，否則 `None`。`ValueError` 與 `RecursionError` 都視為讀不懂（#412／#420 的既有行為）。
- `error_code(answer)`：巢狀 `error.code`（字串）優先，其次平面 `code`，再次字串 `error`；都沒有就 `None`。一個 body 只有一個錯誤，第一個字串決定（`cli._error_code` 的既有註解）。
- `agent_state(answer)`：`answer` 是 dict 且 `state` 是字串才回它，否則 `None`。
- `state_reason(state, *, malformed)`：`state` 符合 `[A-Za-z0-9_-]+` 就回 `state-<state>`，否則回 `malformed`。direct 傳 `REASON_BAD_ANSWER`；cli 的本機路徑傳 `REASON_BAD_ANSWER`、peer 路徑傳 `REASON_PEER_BAD_ANSWER`。這三個都是既有行為。
- `poke_payload(text, *, interrupt, via, ref)`：恰 `{"text", "interrupt", "via"}`，`ref` 不是 `None` 才加；不驗證、不改寫、不補預設。`direct` 永遠傳有效的 `ref`；cli 傳 `None` 就不帶鍵（`_poke_ref` 已經驗過）。
- `classify_lookup(status, answer, *, unreadable)`：

  | status | 回傳 |
  |---|---|
  | 404 | `(ABSENT, None)` |
  | 非 200 | `(UNREACHABLE, None)` |
  | 200，`agent_state` 是字串 | `(FOUND, state)` |
  | 200，讀不到 | `(unreadable, None)` |

  direct 傳 `unreadable=UNREACHABLE`（沿用現在的「讀不懂的 200 也算查不到」）；cli 傳 `unreadable=UNREADABLE`（沿用 `QUERY_UNREADABLE` → `peer-bad-answer`）。這是 D4 之外的第二個刻意差異。
- `classify_poke(status, answer, policy)`：

  | status | 409 的碼 | 類 | reason |
  |---|---|---|---|
  | 200 | — | `policy.accepted` | `""`；`poke_outcome` 恰為 `queued` 時 `queued=True` |
  | 409 | `agent_not_running`／`agent_awaiting_answer` | `policy.refused` | `agent-not-running`／`awaiting-answer` |
  | 409 | 其他（含讀不懂、`poke_timeout`、不認得） | `policy.ambiguous_409` | `http-409` |
  | 400–499（非 409） | — | `policy.client_error` | `http-<status>` |
  | 其他（5xx、201、3xx、壞狀態） | — | `policy.other` | `http-<status>` |

  兩個 caller 的 policy：

  ```python
  # direct.py（常數留在 direct；結果名稱用 direct 既有的）
  DIRECT_POKE_POLICY = PokePolicy(ACCEPTED, REFUSED, UNKNOWN, REFUSED, UNKNOWN)

  # cli.py（訊息已送達，戳只是 best effort）
  WAKE_POKE_POLICY = PokePolicy(WAKE_WOKEN, WAKE_NOT_WOKEN, WAKE_NOT_WOKEN,
                                WAKE_NOT_WOKEN, WAKE_NOT_WOKEN)
  ```

  direct 另外把 `queued` 翻成 `REASON_QUEUED`（`Result.reason`），cli 把 accepted 的 `reason` 換成 `WAKE_LOCAL`（`_PokeAnswer.code`）；這兩個是各自的行文方式，不是分類表。

- 這些函式對任何輸入都不丟例外（`poke_payload` 由 caller 保證型別）；沒有 I/O、沒有時鐘、沒有全域狀態。

## 4. 哪些抽走、哪些留下

| 現況 | 去處 | 留下的部分 |
|---|---|---|
| `direct._answer`／`cli._answer_fields` | `sidecar_api.answer_fields` | — |
| `direct._error_code`／`cli._error_code` | `sidecar_api.error_code` | — |
| `direct._look` 的 200 狀態讀取／`cli._agent_state` | `sidecar_api.agent_state` | `cli._agent_state(bytes)` 保留為薄接縫（測試直接呼叫它；`local_send` 的 port 也用它）：`answer_fields` 後轉呼叫共用層。 |
| `direct._state_reason`／`cli._wake_elsewhere`、`_wake_one_inner` 的行內判斷 | `sidecar_api.state_reason` | 三處的 `malformed` 碼各自傳（`bad-answer`／`peer-bad-answer`）。 |
| `direct._poke` 的狀態分類／`cli._refusal_code`＋`_poke_answer` 的分類 | `sidecar_api.classify_poke`＋各自的 `PokePolicy` | direct 的 transport（connect 先於寫）、`Result`、`_summary`；cli 的 `_PokeAnswer`、`_record_id`、`_poke_port`／`_poke_local` 的傳輸結果分類。 |
| `direct._look`／`cli._query_port` 的 status 分類 | `sidecar_api.classify_lookup` | 兩邊的 transport 與例外分類（direct 的 `http.client`；cli 的 `_request`／`URLError`）。 |
| `direct.poke_payload`／`cli._poke_body` | `sidecar_api.poke_payload` | 兩個模組各留一個同簽名的薄轉接（測試直接呼叫；見 §7 的 C-7）。 |
| `VIA_*`、共用的原因碼字串 | `sidecar_api` 的常數 | `cli.POKE_VIA_LOCAL`／`POKE_VIA_PEER`、`cli.POKE_OUTCOME_QUEUED`、`direct.VIA_LOCAL`／`direct.VIA_PEER` 等**測試或程式會讀的名字**保留為 import 或一行指派（值只有一份）。 |

**留**（不動）：

- 兩邊的 transport 與例外分類：`direct._look`／`_poke` 的 `http.client`；`cli._request`／`_is_timeout`／`_is_refused`／`_poke_port`／`_poke_local`。
- timeout 常數（`GET_TIMEOUT`、`POKE_TIMEOUT`、`PEER_GET_TIMEOUT`、`PEER_POKE_TIMEOUT`、`PEER_LOOKUP_BUDGET`）：測試 monkeypatch `cli.POKE_TIMEOUT` 等名字，且兩邊的值是各自的政策；共用層一律由參數收 timeout，不讀全域。
- `cli._record_id`（只有 cli 用 `poke_id`；direct 不用）、`_PokeAnswer`、`_Wake`、`NOT_WOKEN_CODES`／`UNKNOWN_CODES`／`LINK_REASONS`、`_wake_elsewhere` 的合併與「戳每一台」語意、`_wake_one_inner` 的 404 後援。
- `direct.Result`、outbox、`_summary`、`send`；`direct._route` 的「先本機、第一個可叫醒的 peer」語意。
- `aicomm.sidecar_link`（讀檔案，不發 HTTP）。

## 5. 依賴方向與 C-8

```
sidecar_api → 標準庫
cli         → sidecar_api（＋既有：direct, inbox, local_send, exit_codes, protocol, sidecar_link, …）
direct      → sidecar_api（＋exit_codes, protocol, sidecar_link）
```

沒有環：`sidecar_api` 不 import 任何 `aicomm.*`；`direct` 仍不 import `cli`。總圖的更新見 §12。

C-8 的更新（既有斷言不改，只加新的）：

1. `tests/unit/test_aicomm_exit_codes.py` 新增 `test_c8_the_sidecar_api_module_is_standard_library_only`：

   ```python
   assert _aicomm_modules("sidecar_api.py") == set()
   assert _outside_the_standard_library(_imports_in(_tree("sidecar_api.py"))) == set()
   ```

   兩個 helper 都已在同一檔案（`tests/unit/test_aicomm_exit_codes.py:31-82`）。`_aicomm_modules` 只挑 `aicomm.*` 子模組，單獨用它會放過 `import requests`；第二條才是「只依賴標準庫」的守門（REPORT-704-rev 中1）。

2. 同檔新增 `test_c8_direct_takes_the_codes_from_exit_codes_and_does_not_import_cli`：`exit_codes` 在、`cli` 不在、`sidecar_api` 在，且 `modules <= {"exit_codes", "protocol", "sidecar_link", "sidecar_api"}`。
3. `tests/unit/test_aicomm_direct_review.py::test_c8_direct_uses_shared_exit_codes` 的 import 斷言加上 `sidecar_api`（它已經斷言 `cli` 不在）。
4. n1 的順手硬化（可選，不阻擋）：新增一個測試，用既有的 `_module_level_names` 掃 `EXIT_REFUSED`／`EXIT_UNKNOWN`／`EXIT_BACKFILL_MANUAL` 的單一定義；既有五碼測試不動。

## 6. 不做

- **peer 路徑對齊 `sidecar remote` 簽章**：這是 #701 B1 的未驗項（REPORT-701-rev-b1 §6：跨機簽章與可達性未驗；direct 目前是未簽章的 loopback HTTP）。本單只抽共用、**不改變行為**；簽章會改 wire、認證、部署前提與測試替身，另開後續 d 單 **#714**（PM 已開；設計與實作都不在本單）。
- **不統一 transport**：direct 的 `connect()` 先於寫是 D5／D6 的 refused／unknown 分界；cli 的 `_request` 停用 proxy、把 `HTTPError` 的 body 讀出來、把 `URLError` 分 refused／timeout，是既有 `wake:` 分類的依據。抽成一個 transport 會改變至少一邊的行為或測試接縫（§10）。
- **不搬 timeout 常數**：理由同上（測試 monkeypatch、兩邊政策不同）；共用層一律收參數。
- **不改 exit code、outbox 格式、`wake:` 文法、`--direct` 旗標矩陣、使用者文件（`docs/aicomm.md`、`skills/aicomm/SKILL.md`）、主 spec、#653 的 spool 契約。**
- **不刪 cli 的 `_record_id`／`_PokeAnswer`／`_Wake`／`NOT_WOKEN_CODES`／`UNKNOWN_CODES`**：它們是 cli 的介面與測試接縫，不是重複。
- **不在本單加 `poke_id` 到 direct**：direct 的 D5／D6 契約不看 `poke_id`；改變它會改變 outbox 的 `reason`／summary。

## 7. 行為不變的回歸契約

### C-1 命令層的輸出與退出碼不變

既有 aicomm 測試全綠，斷言不改（C-8 的新增與 §5 的接縫更新除外）：`tests/unit/test_aicomm_direct.py`、`test_aicomm_direct_review.py`、`test_aicomm_send.py`、`test_aicomm_local_route.py`、`test_aicomm_local_send_ports.py`、`test_aicomm_protocol.py`、`test_aicomm_exit_codes.py`、`test_aicomm_docs.py`、`test_aicomm_role_guard.py`、`test_aicomm_cli_vectors.py`。stdout／stderr 的位元組內容與順序、`wake:` 行、outbox 檔名／內容、請求次數都不變。

基準（本設計實跑，`f5eae55a`）：`test_aicomm_direct.py`＋`test_aicomm_direct_review.py`＋`test_aicomm_exit_codes.py`＋`test_aicomm_docs.py`＋`test_aicomm_role_guard.py`＝148 passed；`test_aicomm_send.py`＋`test_aicomm_local_route.py`＋`test_aicomm_local_send_ports.py`＋`test_aicomm_protocol.py`＝543 passed；`test_aicomm_cli_vectors.py`＝28 passed。合計 719 passed。

### C-2 exit 語意不變

- direct：200／缺欄位／怪欄位 → 0（`test_d5_a_queued_answer_is_exit_0_and_says_queued`、`test_d5_a_200_with_missing_or_unexpected_fields_is_still_accepted_exit_0`）；已知 409、其他 4xx、連線建立前失敗 → 5（`test_d5_an_explicit_refusal_is_exit_5_refused_and_one_poke`、`test_d5_a_refused_connection_is_refused_and_not_sent`）；未知 409、5xx、壞回應、發出後斷線／逾時、結果寫入失敗 → 6（`test_d6_an_unknown_answer_is_exit_6_unknown_and_never_resent`、`test_d6_an_unreadable_status_line_after_the_request_is_exit_6`、`test_d6_a_disconnect_after_the_request_is_exit_6`、`test_d6_a_timeout_after_the_request_is_exit_6`、`test_d6_a_failed_result_write_after_an_accept_is_exit_6`）。
- cli：訊息已送達、戳失敗 → 0（`test_sidecar_down_still_exits_0_and_says_delivered_not_woken` 等）；`--require-wake` 有人沒叫醒 → 4（`test_c19_*`）；非 direct 的 send 不變（`test_d9_the_ordinary_send_still_exits_4_for_require_wake`）。

### C-3 D4 的分類差異不變

- direct 的 409 `something_new`／`poke_timeout`／讀不懂 → exit 6、`unknown`，**不得**變成 5（`test_d6_an_unknown_answer_is_exit_6_unknown_and_never_resent` 的 409 兩列）。
- cli 的同一批 409 → `not-woken`、exit 0（`test_c12_a_poke_answer_is_read_with_the_local_pokes_table` 的 `unknown-code`／`unreadable-409`）。
- direct 的 peer 200 讀不到 → 查不到（`lookup-incomplete`），不是 `not-found`（新測試，§7.6）；cli 的 peer 200 讀不到 → `peer-bad-answer`（`test_c10_a_200_whose_body_cannot_be_read_is_peer_bad_answer`）。

### C-4 poke body 的位元組不變

`via`／`ref`／`interrupt`／`text` 的鍵、順序與值不變；`ref` 不是合格 id 時不帶鍵（cli）；direct 的 `interrupt` 永遠 `False`。`POKE_TEXT_MAX_BYTES`／`POKE_JSON_MAX_BYTES` 的計算不變。測試：`test_d1_one_id_in_stdout_outbox_name_content_poke_text_and_ref`、`test_d4_local_route...`、`test_d4_peer_route...`、`test_d2_json_request_limit_is_4096_bytes_as_sent`、`test_413_c1_local_poke_carries_via_and_ref`、`test_413_c2_peer_poke_stdin_is_the_exact_body_with_peer_via`、`test_413_c13_local_and_peer_bodies_differ_only_in_via`。

### C-5 答案解析不變

巢狀／平面錯誤碼、深層 JSON（`RecursionError`）、`state` 的 token 規則、`poke_outcome` 只有恰為 `queued` 才算排隊：`test_406_c15_the_409_error_code_is_read_from_both_shapes`、`test_c32_a_409_without_a_usable_error_code_is_http_409`、`test_412_*`、`test_l1_a_state_that_is_not_one_token_is_bad_answer_on_one_line`、`test_c12_a_peer_state_that_is_not_one_token_is_peer_bad_answer`、`test_406_c5_an_unusable_poke_outcome_is_not_queued`。

### C-6 沒有新的 I/O、重試或狀態

請求次數、`GET`／`POST` 的路徑與引數、不自動重送、outbox 不刪、`pending` 崩潰不撿：`test_d7_a_pending_record_from_a_crash_is_kept_and_never_sent_again`、`test_c11_the_pokes_transport_result`、`test_c13_every_pokeable_peer_is_poked_and_only_the_woken_ones_are_listed`、`test_a_broadcast_touches_no_sidecar_at_all`。共用層不新增任何網路呼叫。

### C-7 測試接縫與 C-8

- 既有 monkeypatch／直接呼叫的名字仍有效：`cli._request`、`cli._poke_answer`、`cli._agent_state`、`cli._poke_body`、`cli.POKE_TIMEOUT`、`cli.GET_TIMEOUT`、`cli.PEER_GET_TIMEOUT`、`cli.PEER_LOOKUP_BUDGET`、`cli.POKE_VIA_LOCAL`／`POKE_VIA_PEER`、`direct._poke`、`direct._rename`、`direct.poke_payload`、`direct.fits_limits`、`direct.VIA_PEER`。
- C-8 見 §5；`sidecar_api` 只依賴標準庫，`direct` 不 import `cli`。

### 7.6 要補的 direct 測試（cli 側既有）

查詢類的三個測試放 `tests/unit/test_aicomm_direct_review.py` 或新的 `tests/unit/test_aicomm_sidecar_shared_704.py`（用既有的 `world`／`outbox` 夾具；不連真 sidecar）：

1. `test_peer_get_200_unreadable_is_lookup_incomplete`：peer 回 200、body 不是可讀的 `{"state": ...}` → direct exit 5、record `reason == "lookup-incomplete"`、peer 沒有 POST。
2. `test_every_peer_404_is_not_found`：link 只有一個 peer、peer 對該 id 回 404 → direct exit 5、record `reason == "not-found"`。
3. `test_peer_state_that_is_not_one_token_is_bad_answer`：peer 回 200 `{"state": "idle\n…"}` → direct exit 5、record `reason == "bad-answer"`、沒有 POST。

另外，在 `tests/unit/test_aicomm_direct.py` 既有的 parametrize **追加案例**（既有案例與斷言不動；併入的是一個新案例，不是改既有斷言）：

4. `test_d5_an_explicit_refusal_is_exit_5_refused_and_one_poke` 追加兩列：
   - `(409, b'{"code": "agent_not_running"}')`（平面 `code`）
   - `(409, b'{"error": "agent_awaiting_answer"}')`（字串 `error`）

   兩列都應 exit 5、record `refused`、恰好一次戳。這是 `error_code` 漏讀平面／字串形狀時 direct 側的紅燈依據。
5. `test_d6_an_unknown_answer_is_exit_6_unknown_and_never_resent` 追加一列：深層 JSON 的 409 body（沿用 cli `test_412_*` 的 `DEEP_NESTED_BODY` 形狀：`b'{"poke_id":' + b"[" * 200000 + b"]" * 200000 + b"}"`），應 exit 6、record `unknown`、恰好一次戳。這是 `answer_fields` 只接 `ValueError`、漏 `RecursionError` 時 direct 側的紅燈依據。

（1～3 都是**現在**的行為，只是目前沒有 direct 測試；4～5 也一樣，現行 `direct._answer`／`_error_code` 已正確，補的是守門。它們讓 §7.7 的 `answer_fields`／`error_code`／`classify_lookup`／`state_reason` 在 direct 側有紅的依據。）

### 7.7 轉紅對照（每個共用函式在兩邊都要有）

下表是實作報告要逐一做的改壞（在原樹之外，套一處、跑對應檔、還原；照 #701 的做法）：

| 共用符號 | 改壞 | direct 轉紅 | cli 轉紅 |
|---|---|---|---|
| `answer_fields` | 一律回 `None` | `test_d5_an_explicit_refusal_is_exit_5_refused_and_one_poke` 的巢狀 409 列（已知 409 變 unknown／6） | `test_406_c15_the_409_error_code_is_read_from_both_shapes`（全部變 `http-409`） |
| `answer_fields` | 只接 `ValueError`（漏 `RecursionError`） | 新增 `test_d6_an_unknown_answer_is_exit_6_unknown_and_never_resent` 的深層 JSON 409 列（`RecursionError` 冒出，不是 6；紅） | `test_412_a_409_with_a_body_too_deep_to_read_is_http_409`（既有；`http-409`） |
| `error_code` | 一律回 `None` | `test_d5_an_explicit_refusal_is_exit_5_refused_and_one_poke`（已知 409 三種形狀都變 unknown／6） | `test_406_c15_the_409_error_code_is_read_from_both_shapes`（全部變 `http-409`） |
| `error_code` | 只看巢狀 `error.code`（漏平面 `code` 與字串 `error`） | 新增 `test_d5_an_explicit_refusal_is_exit_5_refused_and_one_poke` 的平面 `code`／字串 `error` 列（變 unknown／6，紅） | `test_406_c15_the_409_error_code_is_read_from_both_shapes` 的 `flat-code`／`flat-error` 列（變 `http-409`，紅） |
| `agent_state` | 一律回 `None` | `test_d4_local_route_pokes_the_local_sidecar_and_never_touches_the_spool`（狀態讀不到→不戳） | `test_c1_an_idle_local_agent_is_woken_locally_and_nobody_else_is_asked`（不戳） |
| `state_reason` | 不驗 token，直接 `state-`＋原字串 | 新增 `test_peer_state_that_is_not_one_token_is_bad_answer`（原因變 `state-…`） | `test_l1_a_state_that_is_not_one_token_is_bad_answer_on_one_line`／`test_c12_a_peer_state_that_is_not_one_token_is_peer_bad_answer` |
| `classify_lookup` | 200 讀不到當 `ABSENT` | 新增 `test_peer_get_200_unreadable_is_lookup_incomplete`（變 `not-found`） | `test_c10_a_200_whose_body_cannot_be_read_is_peer_bad_answer`（變 `not-found`） |
| `classify_lookup` | 404 當 `UNREACHABLE` | 新增 `test_every_peer_404_is_not_found`（變 `lookup-incomplete`） | `test_c10_every_port_says_404_is_not_found` |
| `classify_poke` | 已知 409 當 `ambiguous_409` | `test_d5_an_explicit_refusal_is_exit_5_refused_and_one_poke`（5→6） | `test_c25_a_local_409_is_read_for_its_reason_and_poked_once`（原因變 `http-409`） |
| `classify_poke` | 未知 409 當 `refused`（或 `client_error`） | `test_d6_an_unknown_answer_is_exit_6_unknown_and_never_resent`（6→5，紅） | **不應紅（負對照）**：cli 的 `PokePolicy` 四槽同值（`WAKE_NOT_WOKEN`），未知 409 落在哪一槽都仍是 `not-woken`；`test_c12_a_poke_answer_is_read_with_the_local_pokes_table` 的 `unknown-code`／`unreadable-409` 應維持綠 |
| `poke_payload` | 去掉 `ref` | `test_d1_one_id_in_stdout_outbox_name_content_poke_text_and_ref` | `test_413_c1_local_poke_carries_via_and_ref` |
| `poke_payload` | 去掉 `via` | `test_d4_local_route_pokes_the_local_sidecar_and_never_touches_the_spool` | `test_413_c2_peer_poke_stdin_is_the_exact_body_with_peer_via` |

`PokePolicy` 是 caller 傳入的值，不是共用函式：改 direct 的 policy 只紅 direct（`test_d6_an_unknown_answer...`），改 cli 的只紅 cli（`test_c12_a_poke_answer...`）；兩邊的 policy 常數各自被上面的 direct／cli 測試釘住。

## 8. PR 切分與 tasks

建議 **1 個 PR**（共用層＋兩邊接線＋C-8／新測試；行為不變，切兩個 PR 只多一次整合）。tasks：

- **T-1** 新增 `src/aicomm/sidecar_api.py`：常數、`Lookup`／`PokePolicy`／`PokeVerdict`、七個函式；只 import 標準庫。加純函式向量測試（可放 `tests/unit/test_aicomm_sidecar_shared_704.py`）。
- **T-2** `direct.py` 接線：`_answer`／`_error_code`／`_state_reason`／`poke_payload` 的內容改呼叫共用層（`poke_payload` 保留同簽名的薄轉接）；`_look` 用 `answer_fields`＋`classify_lookup(unreadable=UNREACHABLE)`；`_poke` 用 `classify_poke`＋`DIRECT_POKE_POLICY`；常數改成 import／一行指派。跑 `test_aicomm_direct.py`、`test_aicomm_direct_review.py`。
- **T-3** `cli.py` 接線：`_agent_state`／`_poke_answer`／`_poke_body` 保留薄接縫；`_query_port` 用 `classify_lookup(unreadable=UNREADABLE)`；`_wake_elsewhere`／`_wake_one_inner` 用 `state_reason`；原因碼改成 import；`QUERY_*` 改成共用常數的別名。跑 `test_aicomm_send.py`、`test_aicomm_local_route.py`、`test_aicomm_local_send_ports.py`。
- **T-4** C-8：§5 的四項（既有斷言不改）。
- **T-5** 補 §7.6 的 direct 測試：三個查詢案例，加上 `test_d5`／`test_d6` 的平面 `code`、字串 `error`、深層 JSON 三個 409 形狀（既有參數與斷言不動）。
- **T-6** 跑完整 aicomm 回歸（C-1 的清單），再做 §7.7 的改壞，記錄每次轉紅的測試名與輸出；全部還原。
- **T-7** `git diff --check`、`wc -l`（`sidecar_api.py` 不越 1000 行；`cli.py` 下降）、qmetrics（照 `.github/workflows/quality.yml` 的固定版本；搬移可能被判重複，先查指標再處理）。commit／開 PR；不 merge（PM 做）。

## 9. SOLID 與該層級的檢查

| 原則 | 結果 | 說明 |
|---|---|---|
| SRP | 符合 | 共用層只回答「sidecar 的答案是什麼形狀、屬於哪一類、原因碼是哪個字串」；傳輸、timeout、outbox、`wake:` 行、exit code 各留在 caller。 |
| OCP | 符合 | 新 caller 只要給一個 `PokePolicy`／`unreadable` 值；不用改共用層的分類骨架。 |
| LSP | 不適用 | 沒有繼承；policy 是值物件。 |
| ISP | 符合 | 公開介面窄；`record_id`、`_PokeAnswer`、`_Wake` 等單邊專用的留在 caller，不塞進共用層。 |
| DIP | 符合 | caller 依賴純函式模組，共用層不依賴 caller、不做 I/O。 |
| 依賴方向 | 符合 | `cli → sidecar_api ← direct`；`sidecar_api → 標準庫`；無環。 |

## 10. 被捨棄的方案

1. **共用放在 `direct.py`，`cli` import `direct`**：`cli` 已經 import `direct`，但把通用的解析放進 direct 會讓 direct 變成比 cli 更低層，語意顛倒；direct 的 `_answer`／`_poke` 是它自己的舊表，不是通用介面。
2. **共用放在 `cli.py`，`direct` import `cli`**：C-8 明文禁止，且 `cli → direct` 已經存在，反向就是環。
3. **一個 transport 給兩邊**：direct 的 `connect()` 先於寫是 exit 5／6 的分界；cli 的 `_request` 停用 proxy、讀 error body、分 `URLError`，是 `wake:` 分類的依據。任何一邊換掉都會改變行為或測試接縫（§6）。
4. **一個 lookup／poke 迴圈給兩邊**：direct 只戳第一個可叫醒的 peer、回一個 `Result`；cli 戳每一台可叫醒的 peer、合併成一行 `wake:`。演算法不同，合併會改變行為。
5. **分類表用 `mode="direct"`／`mode="cli"` 字串選**：共用層會認得 caller 的名字，新增 caller 要改共用層；policy 值留在 caller 較清楚，也讓 direct 的 D4 表在 direct 檔案裡看得到。
6. **把測試改讀共用層、刪掉 cli 的薄接縫**：違反「既有測試不改」，也失去 monkeypatch 的接縫（D-12 的教訓）。
7. **搬 timeout 常數**：測試 patch `cli.POKE_TIMEOUT` 等；兩邊的值是政策，不是協議。
8. **本單順便對齊 peer 簽章**：B1 未驗、會改行為，見 §6。

## 11. 風險與未決

- **接縫走位**：`cli._poke_answer`／`_agent_state`／`_poke_body` 必須留成模組層級的名字，且 `cli` 內部用裸名呼叫，否則 `monkeypatch.setattr(cli, …)` 不會影響實際呼叫（D-12）。實作時逐一跑既有測試確認。
- **D4 被抹平**：`classify_poke` 的 `ambiguous_409` 槽若被誤接到 `refused`／`client_error`，direct 的未知 409 會變 exit 5；§7.7 的 `classify_poke` 未知 409 列會抓到（direct 紅；cli 的 policy 四槽同值，作為負對照不應紅）。cli 的 policy 把四槽都映到 `not-woken` 是刻意的。
- **深層 JSON**：`answer_fields` 要同時接 `ValueError` 與 `RecursionError`（#412／#420）；搬移時不能只抄一半。
- **`poke_id`**：留在 cli；不要因為共用分類而把它搬進 `PokeVerdict`（direct 不用，會讓「兩邊都要紅」的契約失效）。
- **行數與 qmetrics**：新模組預估 120–180 行；`cli.py` 會下降。搬移可能被 qmetrics 判成重複函式，T-7 先查再處理；不得把既有豁免當自動授權。
- **未驗**：真 sidecar 的回應形狀、`via`／`ref` 的實際接受度、M4 之後的跨機簽章與可達性（§6，另單）、peer 路徑的實際部署。這些在本單之前就未驗，本單不新增保證。
- **由 PM 決定**：1 個 PR（建議）或拆分；驗收門檻（C-1 全綠＋§7.7 每列兩邊轉紅＋qmetrics）；是否採 n1 的 C-8 硬化。peer 簽章後續單已由 PM 開為 #714（§6），本單不含。

## 12. 決策與總圖的改動（同一個 commit／PR）

- `docs/architecture/decisions.md` 新增 **D-64**：aicomm 的 sidecar 共用層、依賴方向、policy 注入、D4 保留、transport／timeout 留在 caller、peer 簽章另單 #714。狀態：設計提案 v1.1，待非作者審查；作者是架構師（核准者模式）。
- `docs/architecture/overview.md` 新增一節「aicomm 的 sidecar 共用層（#704；設計提案 v1.1）」：模組表（`sidecar_api.py` 的職責與不做什麼）、依賴方向（`sidecar_api → 標準庫`；`cli`／`direct → sidecar_api`；無環）、公開介面清單、C-8 守門、D4 的兩個 policy。

## 13. 測試策略

- **層級**：共用層用純函式向量（dict 解析、錯誤碼形狀、state token、兩張分類表的每一列、payload 的鍵序）；命令層用既有的 `run_aicomm` 假 sidecar／假 `angareion`／`sidecar-link`，direct 與 cli 各走一次真正的入口。不連真 sidecar、真 Drive、真 agent。
- **替身**：`tests/unit/_aicomm_fakes.py` 的 `FakeSidecar`／`RawSidecar`／`LinkDir`、`AICOMM_DIRECT_OUTBOX`、`AICOMM_SIDECAR`、`AICOMM_SIDECAR_LINK`；隔離由 `tests/conftest.py` 的 `isolated_home` 負責。
- **驗收門檻**（由 PM 定，建議）：C-1 的清單全綠且斷言不改；§7.7 每一列都在 direct 與 cli 兩邊轉紅並記錄；`sidecar_api.py` 只依賴標準庫；qmetrics 通過；沒有新增網路請求。
- **沒驗到**：真 sidecar／真部署、peer 簽章（另單）、跨機可達性；本設計只據靜態讀碼與既有測試。
