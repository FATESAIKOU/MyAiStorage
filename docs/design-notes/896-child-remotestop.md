# #896 載入子行程的 RemoteStop 傳輸（continue 遇到遠端期限／限流要回 11／12）

作者：架構師（Sonnet 5.5）。範圍：d 級，一個 PR。不動 `openspec/`。

## 1. 問題與現況（已讀過的程式）

- `start_child.run`（`src/agora/start_child.py`）把所有 `Exception` 壓成 `{"err": {"kind": type(e).__name__, "text": str(e)}}`。
- `continue_shell._raise_child_error` 只認 `_CHILD_ERRORS` 四個名字（InputError／AgentError／StoreError／HeaderError）；`DeadlineExceeded`、`RateLimited` 查不到，被重建成同名的一般 `Exception` 子類，父端落到 cli 的「非預期的錯誤」→ exit 2，沒有 marker 行。
- 若直接把 `DeadlineExceeded` 加進 `_CHILD_ERRORS` 並用 `cls(text)` 還原：`budget`／`elapsed` 變 0，marker 印成 `budget_seconds=0 elapsed_seconds=0`；`RateLimited(hold)` 要 `Hold`，`cls(text)` 直接 TypeError。所以非加名字就好，要傳資料。
- 父端 cli 的 `except store.RemoteStop`（`cli.py:4390`）已會 `remote_exit.emit` 並回 11／12，所以**只要父端還原成同型別，exit code 與 marker 自動對**，不用動 cli。
- `remote_exit.marker` 讀：`DeadlineExceeded.budget`／`elapsed`；`RateLimited.hold.until`／`hold.retry_after`；`cli_op`／`cli_id`（`RemoteStop.tag` 設的）。`cli` 另讀 `e.op`、`e.holder`（push 才用）。
- `Hold`（`backoff.py:218`）是 frozen dataclass：`next_retry_at`、`retry_after`、`consecutive`、`scope`、`write_not_before`、`kind`，全是 JSON 基本型別。

## 2. 傳輸格式

`err` 物件保留 `kind`、`text`（舊欄位，語意不變），**RemoteStop 時多加一個可省略的 `stop` 物件**：

```
{"err": {"kind": "DeadlineExceeded", "text": "...",
         "stop": {"op": "", "budget": 1.0, "elapsed": 2.0, "holder": null,
                  "cli_op": null, "cli_id": null}}}

{"err": {"kind": "RateLimited", "text": "...",
         "stop": {"cli_op": null, "cli_id": null,
                  "hold": {"next_retry_at": 0.0, "retry_after": 0, "consecutive": 1,
                           "scope": "...", "write_not_before": null, "kind": "read"}}}}
```

- 判別看 `kind` 加 `stop` 都在才還原成 RemoteStop；`stop` 缺、或 `kind` 是 RemoteStop 名字但 `stop` 壞掉（缺欄位、型別不對）時**不報 TypeError**，退回舊行為（一般例外，exit 2）。理由：向後相容，且壞資料不能讓父端崩在還原函式裡。
- **向後相容兩個方向**：舊子行程（沒有 `stop`）→ 新父端：照舊讀（`kind`／`text`）；新子行程 → 舊父端：多的 `stop` 鍵被忽略，行為等同今天。`kind`、`text` 不改名。
- 其他例外（`InputError` 等）的 payload 不變、不加 `stop`。

### 模組切割

- **編碼與解碼都放 `continue_shell`**（協議層，D-10：它不 import cli／round_child／start_child）：
  - `child_error(e: BaseException) -> dict`：產生 `err` 物件（含 `stop`）。**這同時補上 P-6（寫的一邊與讀的一邊沒有共同的常數）**：寫與讀同一個模組、同一組欄位名常數。
  - `_raise_child_error(err)`：讀的一邊，認 `stop` 還原。
- `start_child.run` 改成 `return {"err": continue_shell.child_error(e)}`；`start_child` 新增 `from agora import continue_shell`（`start_child → cli, store, continue_shell`，無環；總圖那行要補）。
- `store`、`backoff`、`remote_exit`、`cli` 不改。`continue_shell` 已依賴 store；解碼 `Hold` 需 `backoff`——`continue_shell` 新增 `from agora import backoff`（`store` 本來就 import `backoff`，continue_shell 的傳遞依賴不變；#341 的 C-3／C-4 不改）。

## 3. 介面

```
continue_shell.child_error(e: BaseException) -> dict
    # {"kind": type(e).__name__, "text": str(e)} 加上 e 是 RemoteStop 時的 "stop"
continue_shell._raise_child_error(err: dict) -> NoReturn   # 簽名不變
continue_shell._start_payload(payload) -> dict             # 不變
```

還原規則：
- `kind == "DeadlineExceeded"`：`store.DeadlineExceeded(text, op=, budget=, elapsed=, holder=)`，再把 `cli_op`／`cli_id` 設回（直接用 `.tag(cli_op, cli_id)`，兩者皆 None 時不呼叫）。
- `kind == "RateLimited"`：`store.RateLimited(backoff.Hold(**hold))`；`str()` 由 Hold 重新產生（與子行程端相同，因為 `RateLimited.__init__` 是 `hold` 的函式），不使用 `text` 重建。
- 還原後的例外 `__cause__` 不傳（rclone 的字句本來就不在訊息裡，C-53）。

## 4. 依賴方向

`start_child → cli, store, continue_shell`（新增最後一項）；`continue_shell → header, store, errors, agents.base`＋（若需要）`backoff`。無環。`continue_shell` 仍不得 import cli／round_child／start_child。overview.md 的 `start_child` 那行與「continue_shell 的傳遞依賴」段需同步（見 §9）。

## 5. SOLID

- S：編碼與解碼同在 continue_shell，一個地方知道錯誤線上格式（補 P-6）。
- O：之後若有新的 RemoteStop 種類，只加一個還原分支；`kind` 不認得時仍走舊的 fallback。（不做註冊表／反射：只有兩種，YAGNI。）
- L：還原的例外是同型別，`isinstance(e, store.RemoteStop)` 的 handler 全都照常。
- I／D：不引入新介面；父端對子行程只依賴 JSON 形狀。

## 6. 精簡

- 重用：`RemoteStop.tag`、`remote_exit.emit`、cli 現有的 `except store.RemoteStop`（不改）。
- 略過：不做通用例外序列化（pickle／反射）；不傳 traceback；不傳 `__cause__`；不為 `StoreError` 以外的類型加欄位。
- 估計：`continue_shell` +約 35 行；`start_child` ±3 行；測試約 +120 行。
- **實作後實際**（#900）：`continue_shell` 約 +125 行（394 行）、測試檔 503 行，都超出上面的估計。超出的原因：(1) 欄位名常數 20 個（寫讀共用，補 P-6）；(2) 還原端的驗證比 §2 嚴：數字要有限（finite）、`retry_after`／`consecutive` 要嚴格 int（排除 bool）、Hold 的 `kind` 要在白名單內。理由：`stop` 來自子行程的 JSON，壞值若混進 `Hold`／`DeadlineExceeded`，會在父端 `remote_exit.marker` 或印時間時才炸，而不是在還原函式內退回舊行為。
- **已知取捨**：`_HOLD_KINDS = ("read", "write")` 複製了 `backoff.Kind` 的字面值（兩份知識）；日後 `Kind` 新增值，還原會悄悄退回舊行為（exit 2）而不是報錯。可簡化的方向（不阻擋）：欄位名改用字面字串、Hold 以 `try: Hold(**d) except TypeError` 還原並去掉白名單；PM 要保留現狀就維持此記載。

## 7. 被捨棄的方案

- 把兩個名字加進 `_CHILD_ERRORS` 並 `cls(text)`：丟 budget／elapsed／hold，RateLimited 建構失敗。
- 只把 exit code 當 payload 回傳：失去 marker 行（`agora-deadline continue … budget_seconds=N elapsed_seconds=N`）與 `cli_op`，且 exit code 的對照表會有兩份。
- 用 pickle 傳例外：子行程輸出的 JSON 約定（payload 小、可讀、不執行）會被破壞。

## 8. 契約（給實作；每條對應一個轉紅測試）

- **C-896-1**：`start_child.run` 在 `cli._load_for_launch` 丟 `DeadlineExceeded("m", op="o", budget=1.0, elapsed=2.0, holder="h")` 時，回傳 `{"err": {"kind": "DeadlineExceeded", "text": "m", "stop": {…}}}`，且 `stop` 含 `op`／`budget`／`elapsed`／`holder`／`cli_op`／`cli_id`，整個 payload `json.dumps` 後 `json.loads` 相等。
- **C-896-2**：同上，丟 `RateLimited(hold)` 時 `stop.hold` 含 `Hold` 的六個欄位，JSON 來回相等。
- **C-896-3**：`_start_payload` 收 C-896-1 的 payload → 丟 `store.DeadlineExceeded`，且 `budget==1.0`、`elapsed==2.0`、`op=="o"`、`holder=="h"`、`str(e)=="m"`。
- **C-896-4**：`_start_payload` 收 C-896-2 的 payload → 丟 `store.RateLimited`，`e.hold == 原 hold`（dataclass 相等），`str(e)` 與原例外相同。
- **C-896-5**：被 `tag("presync-strict","agora:X")` 過的 RemoteStop 來回之後 `cli_op`／`cli_id` 保留；沒 tag 的來回後兩者是 None。
- **C-896-6**（相容）：舊形狀 `{"err": {"kind": "DeadlineExceeded", "text": "m"}}`（沒有 `stop`）→ 與今天相同：丟一個名為 `DeadlineExceeded` 的一般例外，**不是** `store.RemoteStop`，不丟 TypeError／KeyError。
- **C-896-7**（壞資料）：`kind` 是 `RateLimited` 但 `stop` 缺 `hold`、或 `hold` 缺欄位／型別錯 → 同 C-896-6 的 fallback，不丟 TypeError。`kind` 是 `DeadlineExceeded` 而 `stop.budget` 不是數字 → 同。
- **C-896-8**（不回歸）：`InputError`／`AgentError`／`StoreError`／`HeaderError` 的 payload 沒有 `stop` 鍵，還原不變；非 RemoteStop 的 `StoreError`（例如 Drive failed）仍還原成 `StoreError`，不被誤當 RemoteStop。
- **C-896-9**（端對端，exit code）：`agora continue session <id>` 遇到遠端期限用完（#895 測試的情境：mirror 缺 raw、`Deadline(1)`、`_communicate` 讓時鐘走 2 秒）→ exit **11**，stderr 第一行以 `agora-deadline presync-strict agora:<ulid> budget_seconds=1 elapsed_seconds=2` 開頭，stdout 空，mirror／outbox／remote 不變。
- **C-896-10**（端對端，12）：同情境，Drive 回限流（`store.rate_hold` 有 hold，或 fake rclone 回 429）→ exit **12**，stderr 含 `agora-rate-limited`，`next=`、`retry_after_seconds=` 有值；不顯示「非預期的錯誤」。
- **C-896-11**（子行程邊界）：真的跑 `python -m agora.start_child`（不用 seam）時，上述兩種停止的 stdout 是單一 JSON、`returncode == 0`，父端還原同 C-896-3／4。（現有 `tests/unit` 有走真子行程的測試時沿用其做法；沒有就加一個，以 `isolated_home` 隔離。）
- **C-896-12**（依賴）：`continue_shell` 的傳遞依賴仍不含 cli、round_child、start_child（#341 C-3／C-4 的既有測試要過，不改）。

#895 的 `tests/unit/test_fetch_raw_deadline_895.py:58-59`：把 `assert code != 0 if action == 'continue' else code == 11` 收緊成 `assert code == 11`，並刪掉 `:57` 的註解與 `:61-62` 的 `if action != 'continue'` 條件（continue 也要有 `agora-deadline`）。

## 9. 測試計畫

- 單元（不碰 Drive、不開真子行程）：C-896-1～8 在新檔 `tests/unit/test_child_remotestop_896.py`（第一行 `import _guard`）；用 `start_child.run` 加 monkeypatch `cli._load_for_launch` 丟例外，再 `continue_shell._start_payload` 還原。`Hold` 用建構式直接造，不碰時鐘。
- 端對端：C-896-9 靠收緊 #895 測試（seam 路徑：`_round_seam.in_process_start_child` 呼叫的就是 `start_child.run` 與 `_start_payload`，所以走同一個編碼）。C-896-10 另寫一個，沿用 `test_remote_stop_sites_744.py` 製造限流的做法（實作者先讀它的 fixture；找不到現成的就用 `store.rate_hold` monkeypatch 成回傳 Hold）。
- C-896-11 用真子行程做一次（慢，一個測試），其餘走 seam。
- 轉紅證明：實作前 C-896-3／4／9／10 在 main 上必紅（exit 2 或 TypeError），C-896-6／7／8 必綠（鎖住不回歸）。
- 層級與替身歸架構師；通過門檻（全套 `uv run pytest`）由 PM 定。

## 10. PR 切分

單一 PR：continue_shell 編解碼＋start_child 改呼叫＋新測試檔＋收緊 #895 測試＋架構文件。估計約 +160 行（含測試）。同一個 PR 內同步（本設計一併改的檔）：
- `docs/architecture/overview.md`：`start_child` 的依賴行加 `continue_shell`；`continue_shell` 公開介面加 `child_error`。
- `docs/architecture/decisions.md`：P-6 標為「由 #896 解決」（PM 合併後可移到已決）；新增 D-決策（見 §11）。

## 11. 風險與未決

- 已決（架構師，形狀與一致性）：編解碼放 continue_shell；`stop` 為可省略的附加物件；壞資料退回舊行為而不是新增錯誤。
- 未決（PM）：C-896-10 的限流情境要不要真的在 continue 端對端驗（需要製造限流的 fixture；若成本高，只保留 C-896-4 的單元＋C-896-11 的真子行程）。我的建議：保留，因為 12 是這張單的標題之一。
- 風險：子行程把 `Hold.next_retry_at` 的 wall-clock 原樣傳回，父端用 `until` 印 UTC；時鐘同機，不需換算。
- 風險：`RateLimited` 的 `_printed_rate_limited`（每行程只印一次，C-73）是在父端 emit 時計；子行程不 emit，所以父端的第一次一定會印，沒有重複問題。
- 既有已知限制：本設計沒有處理 `KeyboardInterrupt`／`BaseException`（子行程那邊本來就只收 `Exception`）。

## 12. 架構決策（要寫進 decisions.md 的字句）

D-新：載入子行程的錯誤回答的線上格式與兩端的程式都在 `continue_shell`（`child_error` ↔ `_raise_child_error`）；RemoteStop 以可省略的 `stop` 物件攜帶資料；缺或壞時退回舊行為。理由：父端還原後 cli 現有的 `except store.RemoteStop` 自動答 11／12，不需第二份對照表；補 P-6。
