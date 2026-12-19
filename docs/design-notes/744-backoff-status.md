# #744 第三、四步：限流退避（PR-C）與不觸網的 outbox 狀態介面（PR-D）（**全部已實作**：PR-C0、C1a～C1e、C1d-2、PR-D；#744 的實作面完成）

**12-17 PR-D 實作後補記（設計補記 4，架構師，對 main 914e1cff）**：PR-D 已合（#849），#744 的實作面全部合併（C0 #838、C1a #840、C1e #841、C1b #842、C1c #843、C1d #844、C1d-2 #847、PR-D #849）。依 PR-D 的兩輪結構審查（`ARCH-744-prd-review.md` §9 十項、`ARCH-744-prd-review2.md` 低-A／低-B）與兩輪審查（`REVIEW-744-prd.md`、`REVIEW-744-prd-2.md` 的低項與交架構師項），把設計改成已合程式的樣子：新葉模組 `outbox_errors.py` 與寫入點 `publish_results.ResultRecorder`（不是 `store`）、`StateView.at(kind)`、`Snapshot`／`window_over`、`.done-`＝`set-aside`、stage 的 `unknown` 與「探不到鎖仍可 `lease-refused`」、`outbox-errors.json` 的時刻範圍與「仍在 outbox」的定義、`store.py` 吞掉的查看失敗不登記、D-h 的實作形、§5 漏列的四個檔。詳細在新的 **§9**；契約各處只加短註指過去。未驗清單與建議的後續 d 單也在 §9。**本段優先於下面所有段落的「狀態」字樣。**同日依 `REVIEW-744-design4.md` 修正：`rec.failed` 五個登記點的位置與 §9-5 (d) 的「不登記」清單改照程式（原寫「`on_drive` 四處」是錯的）、`window_over` 的註解、§9-5 (a) 的「只」、§9-11／§9-12 的部署細節去識別化、§9-12 補 d-3。

**讀法**：#744 已全部實作，**現況以本段、§9 與已合程式為準**；下面其餘補記段、契約表與「PR-C1／PR-D 重新核對」一節是設計歷史（各自標了被誰取代）。之後不再往本檔開頭疊補記：#744 的後續 d 單（§9-12）各自另開 `docs/design-notes/<單號>-<短名>.md`，本檔只在 §9 加一行指過去。

**12-17 C1 實作後補記（架構師，對 main 0e6a146b）**：C1a～C1d 已合（#840～#844）。新契約 **C-75**（C1d-2：對外顯示的限流時刻用被擋那一類的計時器 `Hold.until`；C1d 結構審查 M-1），排在 PR-D 之前；C-25 (b)、C-26、C-29、C-31、C-32、C-33、C-34 v2、C-38、C-68、C-70 ⑱、C-71、C-72、C-73、§2 的介面、§4（C1d-2 列）、§5、PR-D 的 D-b／D-g 依實作補記；索引與待決在文末 §8。**12-17 設計審查修正（design2 審查）**：C-75 的選時刻規則收進 `Hold.at(kind)`，上傳器的兩行改用寫入計時器（`at("write")`，不看被擋呼叫的 `kind`）；C-47 的文字行時刻、C-26 欄位、P-C1-5 的順序一併對齊（§8 L-o）。本段優先於下面的「狀態」字樣。

**12-17 C1d-2 實作後補記（設計補記 3，架構師，對 main 80ff4eab）**：C1d-2 已合（#847）；C1 全部完成，**PR-D 是 #744 剩下的最後一個 PR**。§8 Q-1 已決（PM 同意併入 C1d-2）：非 inline 的 `delete` 在兩個計時器之間也印 `agora-rate-limited upload`（C-72 已改）。依 C1d-2 結構審查（中-1、低-1、低-3～低-5）、design2 覆審（低-1～低-4）與 C1d-2 審查（低-1）補 C-26、C-47、C-68 (a)、C-72、C-75、§4、§5、P-C1-5、D-b、D-g、新 D-h；索引在 §8 L-p～L-t（設計補記 3 覆審低-2 改正，原寫 L-p～L-r）。**同日 PM 回覆後再補**：新契約 **C-76**（PR-D：`Backoff.view(now)`，有效記錄的純讀入口）；C-47 的文字行在窗已過時改成另一個字面；C-44 (4)、C-45 (4)、D-a、D-g、D-h 對齊；`delete` 被拒＋機器行的測試格併入 PR-D（§8 L-s；結束碼見 C-72）。本段優先於下面的「狀態」字樣與上一段。

**12-17 設計補記 3 審查後修正（架構師，對 main 80ff4eab；依 `REVIEW-744-design3.md`）**：C-72 的 `delete` 結束碼依程式改正（被拒／被跳過＝1、inline 被窗擋＝3、`FAILED`＝3；原字面「回 2」錯），PR-D 的測試格據此；C-75 的 README 改字要同 PR 改 `test_hold_until_744.py` 的一格（列入 §5 PR-D）；C-76 的 `view` 改回 `Lookup`（`source`＋`record`），一次讀檔補出 `sources.rate_state` 的 `missing`／`invalid`，C-44 (4)、C-52、模組依賴對齊；`snapshot_at` 定為 `utc_stamp(now)`；C-47、C-75、D-a、D-b、D-g 的舊句 `rate_hold` 刪除；D-h、C-72 補改壞點；決策清單 D-744-4。索引在 §8 L-t。本段優先於上一段。

狀態（**舊字樣，已被開頭的補記取代：全部已實作**）：**PR-C0 已實作**（#838，main fc68513e）；**PR-C1、PR-D 設計已核准、未實作，12-17 對已合 C0 重新核對**（見文末「PR-C1／PR-D 重新核對」一節，優先於前文與 C1／D 有關的字面）。原狀態：設計已核准、未實作（專案決策 2026-12-13：PR-C／PR-D 不做；重開條件＝真的發生一次 429 退避不足，或換版時因看不出 outbox 狀態而卡住）。接在 `744-deadline-backoff.md`（PR-A／A2／B，已合併；契約 C-1～C-22）之後，契約編號**續編**：PR-C 為 C-23～C-41，PR-D 為 C-42～C-52。本文**取代** `744-deadline-backoff.md` 的「PR-C」「PR-D」兩節（R-1～R-8、S-1～S-5）：檔名（`rate-state.json`）、命令形狀（`agora outbox status`）、標記行格式以本文為準；那兩節已加上取代說明。

**12-16 重開複核（架構師 arch-90，對 main bb786bda）**：12-16 20:3xZ 起多台 worker 的上傳撞 Drive `RATE_LIMIT_EXCEEDED`（PM 回報：upload.log 最近 3000 行 2305：39、2308：26、2302：23 次）並有整庫列表 `lsjson` 逾時 300 秒，觸發重開條件。複核結果：
- 設計方向不變；PR-C 拆成 **PR-C0（先擋風暴，最小切分）** 與 **PR-C1（其餘）**，PR-D 不變、在最後（見「PR 切分」一節）。
- C-24 盤點依現行 main 重做（下節）：#787 PR-1～3 把定向查看集中到 `_look_at`、更新回合拆出 `_prepare_updates`；#826 PR-1 新增 `read_raw_readonly`、`lease.Leases.held`、`session_writeback.check_lineage`、`cli._import_into_session` 四個攔截點，原清單都沒有。
- C-29 的讀寫意圖改由 `Drive._run` 依子命令與來源方向推得（單一處、表驅動），不再要求每個呼叫端傳必填 `kind`（呼叫點已超過 40 處，逐一改動的風險大於收益）。
- C-33 新增 (W)：`import --session`（#826）遇 `RateLimited` 與 `DeadlineExceeded` 同樣回 8（設計 #826 §3.3：呼叫方以結束碼分類），另印 op `import-session` 的標記行。
- **12-17 覆核 N1～N3（arch-91）**：C-73 的去重只對 `agora-rate-limited`、`agora-deadline` 照 PR-B（PM 裁定 (a)）；C-74 補 `change` 第一步 `inspect` 的理由與測試格；C-32 列首註明依 C-73。
- **12-17 審查 rev-70 退回後修正（arch-91）**：H1 `classify` 照讀 `store.OFFLINE_WORDS`（C-69，副本驗證）；H2 每行程至多一行 `agora-rate-limited`（C-73；覆核 N1 後不含期限行）；H3 `agora lease` 對外不變（C-74，K-12 更正：今天是 8 不是 2）；M1 衰減依寫入方 cap（C-63 存進記錄）；M2 §5 補格；M3 機械替換前移 C1b；M5 結構定案（`exit_codes.py`、`inflight.py`、`show_remote` 的共用函式、`sync` 拆成薄包裝＋`_sync_round`、`store.py` 淨行數上限、D-69a 改判）；L1～L5。
- **12-17 C1 重新核對（arch-91，對 main fc68513e）**：對照已合的 C0 更正 12 處落差（K-1～K-12，含 R2 D-1 的 C-27「1.5 × cap」字樣）；C-24 的 47 處拆成 29 處純穿出＋18 處逐點（C-70）；C-23 改成依型別（`test_c11` 不改）、C-34 的退回只在 `sync` 最外層、C-57 改成不留痕的在途鎖、C-59 改逐 id 對映、讀寫計時器存進記錄（C-71）、上傳標記行（C-72）；C0 審查遺留 R2 L-1、S #6、R1 L-1／L-3／N-1／N-2／M-1 為 C-63～C-69（新葉模組 `remote_words.py`）；C1 拆成 C1a～C1e，PR-D 在 C1c、C1d 之後；P-C1-1～7 已由 PM 裁定（12-17，§7）。
- 新增 C-53～C-56（PR-C0 專屬的安全性質與上傳器結束規則；C-56 於 v3 移到 C1，C-57～C-60 見 v2，C-61、C-62 見 v4）。
- **v5（同日，第四輪增量確認 REVIEW-744-design-4.md＋PM 裁定）**：結束碼的承諾限定為「**沒有限流時逐位元相同；Drive 持續回限流時結束碼不變；部分限流下，同一命令在第一次限流之後的 Drive 呼叫被閘門擋，結果碼可能不同**」（N1，PM 接受為 C0 的已知差異，C-55 補 (4) 與測試點）；C-39 的三個 capabilities 欄位留在 C0，實作 PR 同步改 `test_import_session_826.py` 的 `CAPS`（N2，PM 同意）。
- **v4（同日，第三輪複審 REVIEW-744-design-3.md）**：C0 不動 `classify`（C-23 整條移到 C1），改用 `store` 內部的 `_rate_limited(rc, stderr)`（C-61），而且離線字樣優先、限流字樣在後，混合字樣照今天歸離線；`succeeded` 先無鎖讀、只有確定要刪才取鎖（C-27／C-28），沒有限流時 state 目錄逐檔不變（C-62）；C0 只有單一計時器，`_intent` 與寫入 `+base` 移到 C1；C-31 的壞值警告每個行程一次；C-58 的豁免以 Drive 實例建立時刻當 `started_at`；C-55 補已知差異 (3)；C1 延續 C-60 的結束碼 0。
- **v3（同日，第二輪複審 REVIEW-744-design-2.md＋PM 裁定縮小 C0）**：C-57（整庫列表嘗試戳）、C-59（`_import_one` 不 fail-open，連同 P-5 的結果碼改變）、C-34（`sync` 的新訊息）、C-56（逾時時的部分 stderr）整組移到 C1，並寫明移過去時要補的修正；C0 的承諾改成「沒有任何路徑改變結束碼」。C0 內的修正：`_intent` 跳過旗標取位置引數、指數封頂、`background.start` 的閘門位置、刪除佇列在窗內停止、`AGORA_RCLONE_*` 在 C0 一律寬鬆。
- **v2（同日，審查 REVIEW-744-design.md）**：PR-C0 加 C-57（整庫列表的同機單飛，用節流的嘗試戳）、C-58（`agora lease` 指令豁免閘門）、C-59（`_import_one` 不 fail-open）、C-60（窗內存檔結果碼不變）；C-27 的「截斷」改成「未來值＝無效」；C-28 的清除改在鎖內、加衰減；C-29 的 `_intent` 改看目的地；C-54 改成不依賴例外；M4 等項目明確移到 C1。

證據標記：**確定**＝讀碼可見（附符號名，行號會漂）；**推論**＝由讀碼推得、未實測；**未驗**＝需要真遠端或真 rclone 才知道。本文所有測試都用 repo 隔離 fixture 與 `tests/fakes/fake_rclone.py`，真遠端的配額行為、rclone 的限流輸出格式一律**未驗**。

## 問題與現況（讀碼，main 9183670a 之後）

- **確定**：`classify`（`store.py`）今天只分 `deadline`／`not-found`／`offline`／`other`；限流字樣歸 `other`（`OFFLINE_WORDS` 旁的註解寫明「until PR-C」）。限流時的失敗是 exit 2，且非 strict 的 `sync` 在列表失敗時會把它當離線，印「連不上 Drive」並退回本機索引——訊息是錯的。
- **確定**：`Drive._run` 沒有任何「現在不該打」的閘門；`kick_uploader`→`background.start` 只看有沒有未送的東西；上傳器 `background.run` 的迴圈在「同一批沒進展」時才停（`seen` 比較），失敗後會立刻再來一輪。多行程各自打，彼此不知道對方剛被限流。
- **確定**：PR-B 的 `DeadlineExceeded` 要靠十幾處 `except DeadlineExceeded: raise` 才不被 `except StoreError` 吞掉；限流若再各寫一份，就是第二組同樣的洞（PR-B 審查累積的「PR-C 前」清單即此）。
- **確定**：PR-B 留下三個結構債：例外上的臨時屬性（`cli.py` 的 `e.cli_op, e.cli_id = …`，四處）、全域旗標 `_UPLOAD_BUDGET`、`cmd_show_remote` 與 `_deadline_marker` 在 3800+ 行的 `cli.py` 裡且標記行不是單一出口。
- **推論**：rclone 內部對 429／403 限流自己會睡著重試（pacer）；不限制它，整個預算會被它吃掉，Agora 只看到 PR-B 的逾時（exit 11），永遠看不到限流字樣。預設不動 rclone 的內部重試（PM 裁定 U-C1，維持 3／10）：此時限流若被 rclone 內部重試用掉預算，呈現為 exit 11，屬已知限制，由 `Deadline` 保證有界；要讓限流字樣更常浮到 Agora 手上，可 opt-in 降低重試（C-31）。
- **配額事實**（診斷報告 `REPORT-agora-slow.md`、`REPORT-gd-client.md`）：Drive 配額 per-project 與 per-user；錯誤形狀有 `rateLimitExceeded`、`userRateLimitExceeded`、HTTP 429；官方建議指數退避；**共用同一 OAuth client 時配額為所有使用者共享**。

## 範圍

做：辨識、持久記錄與閘門、指數退避加抖動、讀取優先、禁止重試風暴、退出碼 12 與標記行、各命令對映、PR-B 結構債的整理（C-25）、`agora outbox status`。

不做（理由）：
- **跨行程、跨容器的全域公平做不到，本文不宣稱**。服務端限流沒有共用通道：用 Drive 當協調通道本身要耗配額、限流時正好失敗，所以**不設計 Drive 側協調**；也**不做**靜態份額（`--tpslimit` 之類，各機要知道彼此數量，沒有可靠來源）與整庫列表的跨機 single-flight（同機的重複列表：成功時由既有節流處理，失敗或在途時由 C-57 嘗試戳處理（v3 移到 C1）；本文只管「已知被限流之後」不再放大）。能做的只有：本機持久化、抖動使重試不同步、使用說明建議每個環境用自己的專用 OAuth client（部署設定，不是程式能做的）。capabilities 以 `backoff_scope: "per-state-dir"` 誠實宣告（C-39）。
- 不改租約與寫入安全語意（C-40）；不改 outbox 格式、`publish-results.jsonl`（#729，有外部讀者）、mirror／index schema。
- tui 與 `sync_child` 的畫面文字不改（它們照舊把失敗當離線處理，但同樣受閘門約束，不會放大請求）。

## PR-C：限流退避

### 模組切割

- **新增 `src/agora/backoff.py`**（葉模組，只依賴標準庫與 `errors`，**不 import `store`、不依賴 `deadline`**）：`rate-state.json` 的讀、原子寫、鎖；退避時間計算；讀取意圖旗標檔；環境變數解析；以可注入的 `wall`（牆鐘，預設 `time.time`）、`rng`、`sleeper` 達到可測。職責：回答「現在能不能打、下一次什麼時候」與記錄結果。**不做**：不認識 rclone 與 `StoreError`，不決定退出碼，不印訊息。
- **`store.py`**：新增 `RemoteStop(StoreError)` 為 `DeadlineExceeded` 與新的 `RateLimited` 的共同基底；`classify` 增加 `rate-limited`；`Drive._run` 在啟動 rclone 前問 `backoff` 的閘門、失敗後回報；`Drive` 持有 `Backoff` 物件（`wall` 傳 `store.now`，使 `AGORA_NOW` 在測試中有效）。`kick_uploader`、`upload_batch`、`process_trash_queue`、`sync`、`_directed_look`、`really_gone` 的 `except` 改為讓 `RemoteStop` 穿出。
- **新增 `src/agora/remote_exit.py`**（`cli` 之下，依賴 `store`、`deadline`、`backoff`）：標記行的**單一出口**與「`RemoteStop`→退出碼」的**唯一對映**（`marker`、`exit_code`、`emit`）。把 PR-B 在 `cli.py` 的 `_deadline_marker` 與其周邊搬進來。
- **新增 `src/agora/show_remote.py`**：把 `cmd_show_remote` 從 `cli.py` 抽出（依賴 `store`、`remote_exit`、`deadline`）；`cli._main` 的早分派改為呼叫它。只搬移加接線，行為不變（C-8～C-10 的契約不變）。
- **`background.py`**：上傳器遇到 `RateLimited`：放掉上傳鎖、鎖外睡到 `next_retry_at`、總睡眠受 `AGORA_UPLOAD_BACKOFF_TOTAL_SECONDS` 約束；新增狀態常數 `RATE_LIMITED`；上傳呼叫之間讓出給讀取（C-36）。
- **`cli.py`**：各命令的對映（C-33）、環境變數驗證（C-38）、capabilities（C-39）；去掉 `_UPLOAD_BUDGET` 全域旗標（C-25）。
- **不做**：不碰 `lease.py` 的租約判斷邏輯（只依 C-40 處理例外穿出）；不改 `Deadline`。

### 介面（簽名與型別，不含本體）

```python
# src/agora/backoff.py  (leaf: stdlib + errors only)
STATE_FILE = "rate-state.json"; LOCK_FILE = "rate-state.lock"; INTENT_DIR = "read-intent.d"

class BackoffConfig:                       # frozen dataclass
    base: float                            # AGORA_BACKOFF_BASE_SECONDS, default 5
    cap: float                             # AGORA_BACKOFF_MAX_SECONDS, default 300
    yield_seconds: float                   # AGORA_UPLOAD_YIELD_SECONDS, default 5
    upload_total: float                    # AGORA_UPLOAD_BACKOFF_TOTAL_SECONDS, default 900
def config_from_env(*, strict: bool) -> BackoffConfig: ...
    # strict=True（前景命令）：非數字、nan、inf、<=0（yield 可為 0）、超過上限、cap < base → InputError，訊息指名變數
    # strict=False（背景上傳器）：壞值改用預設，回傳的 config 帶 .warnings（由呼叫端寫進 upload.log 一行）

class Backoff:
    def __init__(self, state_dir: Path, scope: str, config: BackoffConfig, *,
                 wall: Callable[[], float] = time.time,
                 rng: Callable[[], float] = random.random,
                 sleeper: Callable[[float], None] = time.sleep) -> None: ...
    def check(self, kind: Literal["read", "write"]) -> "Hold | None": ...      # 唯讀；None＝可以打
    def failed(self, *, started_at: float, hint_seconds: float | None) -> "Hold": ...   # 記一次限流
    def succeeded(self, *, started_at: float) -> None: ...                     # 條件式清除（C-28）
    def wait_until_allowed(self, kind, *, total_budget: float) -> bool: ...    # 只給上傳器；用 sleeper
    def read_intent(self) -> "ContextManager[None]": ...                       # 讀取意圖（C-36）
    def reads_pending(self) -> bool: ...                                       # 上傳器用

class Hold:                                 # frozen
    next_retry_at: float; retry_after: int; consecutive: int; scope: str

def scope_key(conf_path: Path) -> str: ...  # C-27：只取 client_id 行，雜湊前 8 碼；讀不到＝"default"
def parse_hint(stderr_tail: str) -> float | None: ...   # C-30；解析不到回 None（未驗）
def read_state(state_dir: Path) -> "StateView | None": ...  # 無鎖、唯讀（C-27）；PR-D：本體移到私有 _load，read_state ＝ _load(d).record（C-76）；outbox_status 不呼叫它（C-52）

# src/agora/store.py
class RemoteStop(StoreError):               # 「遠端工作必須現在停，且不得從中推論任何事」
    cli_op: str | None = None               # 宣告欄位，取代臨時屬性（C-25）
    cli_id: str | None = None
    def tag(self, op: str, agora_id: str | None = None) -> "RemoteStop": ...   # 設欄位並回傳自己
class DeadlineExceeded(RemoteStop): ...     # 欄位 op／budget／elapsed 不變（PR-B）
class RateLimited(RemoteStop):
    hold: Hold                              # next_retry_at／retry_after／consecutive／scope
def classify(err) -> Literal["deadline", "rate-limited", "offline", "not-found", "other"]: ...

# src/agora/remote_exit.py
def marker(op: str, err: RemoteStop, agora_id: str | None = None) -> str: ...   # 純函式，回傳那一行
def exit_code(err: RemoteStop) -> int: ...      # DeadlineExceeded→11、RateLimited→12
def emit(err: RemoteStop, op: str, agora_id: str | None = None, *, file=sys.stderr) -> int: ...
    # 印恰一行標記行並回 exit_code(err)；op 與 id 以 err.cli_op／err.cli_id 優先，其次參數

# src/agora/background.py
RATE_LIMITED = "rate-limited"               # start()：閘門未開，沒有起上傳器（C-35）
```

### C-24 例外攔截盤點（**現行基準 main bb786bda**；原基準 14582fa8 的清單保留在下方作對照）

重跑方式：`grep -nE "except (Exception|StoreError|store\.StoreError|\(.*StoreError|\(.*Exception|DeadlineExceeded|store\.DeadlineExceeded)" src/agora/*.py`，再以 AST 對到所在函式（腳本 `MyAiStorage-team/probe-744/except_map.py`，輸出 `except_map_main.txt`，136 行，其中 47 處是 `except DeadlineExceeded`）。**實作時以函式名為準重跑**，行號會漂。

- **PR-B 已有的 47 處 `except DeadlineExceeded`（含 `store.DeadlineExceeded`）一律改為 `except RemoteStop`**，除了租約寫入閘門（C-40）：`store`：`_run`（`folder_id` 巢狀）、`download_many`、`_push_chunked`、`_ids_of`、`_listing_with_md5`、`_look_at`（取代原 `_directed_look` 的攔截點；`_directed_look`／`_confirmation_look` 都經它）、`_confirm_missing`、`_delete_batch`、`_prepare_updates`（兩處：`folder_ids` 與 purge）、`_upload_batch`（五處）、`sync`（三處）、`delete_session`（兩處）、`_ensure_segmented`、`_segments_gone`、`read_raw_readonly`；`cli`：`_presync`、`_lost_in_cloud`、`cmd_search`、`_strict_lease`、`_resolve`、`_delete_sync`、`cmd_edit`、`cmd_show`、`recover_pending`、`_import_into_session`、`_main`；`cache`：`pull`、`push`（三處）、`_fresh_drive`；`background`：`process_trash_queue`、`start`；`lease_cli.main`；`session_writeback.check_lineage`。
- **租約（C-40 的特例，逐點寫明）**：`lease._look`、`inspect`、`change`、`acquire_all` 照原清單（`RateLimited` 穿出、`DeadlineExceeded` 照 C-17 轉 unverified）。**新增 `Leases.held`（#826）**：它的契約是「不丟例外、以回傳欄位表示」，所以不穿出，而是把現有的 `deadline` 欄位改名為 `stop: RemoteStop | None`（兩處：定向查看、`lease.json` 下載），`session_writeback.check_target` 依 `stop` 的型別印 `agora-deadline` 或 `agora-rate-limited` 標記行，兩者都回 8（C-33 (W)）。
- **新增、原清單沒有的一般 `except StoreError` 點**（除了上列已有 `DeadlineExceeded` 前置的以外）：`store._prepare_updates` 的 `folder_ids` 失敗今天會「印一行、`ids_before` 為空」，所有更新因此「拿不到資料夾 ID，留在 outbox」，只有新 session 繼續上傳（審查 L8 更正）；限流時要穿出；`store.read_raw_readonly` 會把 `StoreError` 重包成新的 `StoreError`（`segments_gone`／`rclone_returncode`），`RemoteStop` 必須在重包之前穿出，`_segments_gone` 的補查也一樣；`session_writeback.check_lineage` 的 `StoreError` 分支在 `RemoteStop` 之後。
- **刻意保留（本機或程序邊界，不觸網）**：`store._stop_group`、`_entry_header`、`_named_raw`；`cli._prepare_deadlines`（只驗環境變數）、`_last_raw`、`_collect_new`、`_periodic_write`、`take_down`、`_load_for_launch`、`cmd_continue`、`cmd_show_local_only`；`fingerprint`、`publish_results`、`orphan_guard`、`round_child`、`start_child`、`sync_child`、`tui_sync`、`tui` 同原清單。
- `cli._import_one` 舊 raw 讀取的 fail-open（`except (store.StoreError, AgentError)` 後照寫）：限流要穿出（C-59，v3 移到 C1；還要先讓 `_ensure_segmented`／`_segments_gone` 穿出，見 PR-C0 一節的移動清單）；原基準清單有這一點，複核時漏列（審查 M2）。
- `cli.cmd_import` 的逐筆 `except Exception`（一個 id 失敗不擋整批）：`RemoteStop` 要先穿出，否則同一批的後續 id 會在閘門前逐個失敗（不打 Drive，但每個都印錯）；`cli.cmd_show_remote`、`_show_remote` 照原清單移到 `show_remote.py`。

#### 原基準 14582fa8 的清單（對照用，已被上面取代）

逐點以 `grep -n "except StoreError\|except Exception\|except (.*StoreError" src/agora/*.py` 盤點，另補查帶 `store.` 的單一型別攔截。行號是基準快照；實作時重跑並核對新增點。下列「穿出」指在既有攔截前加 `except RemoteStop: raise`；命令邊界依 C-33 對映，不可當普通錯誤繼續。租約寫入閘門是明確例外：`DeadlineExceeded` 保持 C-17 的 unverified，`RateLimited` 先穿出，不能以共同基底一併穿出。

- **store.py 穿出**：`list_sessions` 791、`list_sessions_with_ids` 812、`download_many` 931／950／954、`_push_chunked` 1700、`_ids_of` 1909、`_listing_with_md5` 1927（不得把停止例外當值）、`_directed_look` 1988、`_delete_batch` 2313、`_clean_segments` 2527、`_upload_batch` 2813／2870／2885／2955、`_rescue_deleted` 3051、`sync` 3758／3826／3841、`delete_session` 3984／3989（兩層均須穿出，不能重包）、`_ensure_segmented` 4068、`_segments_gone` 4107。`_entry_header` 1654、`_named_raw` 3165 是本機解析，不觸網，刻意保留；`_stop_group` 659 僅清理子行程，不觸網，保留。
- **cli.py 穿出**：`_strict_lease` 761、`cmd_import` 837、`_import_one` 922（舊 raw 讀取不可 fail-open 後寫入）、`recover_pending` 2509（保留 pending、依 C-33(B) 局部處理並印延後）、`cmd_show_remote` 3475（搬移後作命令邊界，明確對映）、以及既有 `_refuse_unreadable_raw`、`_lost_in_cloud`、`cmd_search`、`_resolve`、`cmd_edit`、`cmd_migrate` 的遠端攔截；`_main` 4173／4186 改為先對映 `RemoteStop`。`_last_raw` 1883 僅本機檔案；`_collect_new` 2059、`_periodic_write` 2132／2139、`take_down` 2275、`_load_for_launch` 2649、`cmd_continue` 2960、`_show_remote` 3513、`cmd_show_local_only` 3584／3591 為本機、agent、程序或解析清理，保留；`_show_remote` 原遠端 `StoreError` 攔截改以單一出口對映。
- **cache.py 穿出**：`pull` 187、`push` 358、`_fresh_drive` 396；另逐筆 `push` 的 `store.StoreError` 350 也須穿出，避免逐筆繼續。`fork_ops.py`：`read_consistent_snapshot` 154 穿出（避免重試與重包）；148 僅本機 raw 格式驗證，保留。`migrate.py` `_listing` 476 穿出，避免包成 `MigrateError`。
- **lease.py**：`inspect` 291 的遠端下載須穿出 `RemoteStop`；`change` 333／374、`acquire_all` 428／439 在一般 `StoreError` 前先讓 `RateLimited` 穿出，`DeadlineExceeded` 仍轉 unverified（C-40）。`lease_cli.py` 78 前接 `RemoteStop` 並以 `remote_exit.emit` 對映；原 72／74 的期限處理及直接標記一併遷移。`background.py` `process_trash_queue` 116 與 `start` 的既有期限攔截改共同基底；上傳器邊界依 C-35 處理。
- **刻意終止或無遠端工作**：`fingerprint.py` 111 只讀本機；`publish_results.py` 160 是旁路記錄失敗隔離；`orphan_guard.py` 331 是程序保護；`round_child.py` 63、`start_child.py` 43 為子程序結果邊界；`sync_child.py` 37、`tui_sync.py` 128／133、`tui.py` 126／625／720／929／1021／1308／1340／1344／1645／1665／2217 為 UI／子程序或本機操作的終止邊界，保留原顯示，不在該輪繼續遠端工作。這些邊界不宣稱 exit 12。

每個「穿出」點的測試注入兩種停止例外；租約寫入閘門依上述例外分別驗證 deadline 的 unverified 與限流穿出。UI 邊界測試確保當輪不再呼叫遠端。測試涵蓋 `delete_session` 雙層、`_ids_of`、`_listing_with_md5`、`recover_pending`、`cmd_import`、pull／push 與 lease inspect，並驗證原直接標記行已遷移。

### 依賴方向

`deadline`、`backoff`（兩個葉，互不依賴）← `store` ← `remote_exit`、`lease`、`background`、`show_remote`、`cli`；`remote_exit` ← `show_remote`、`cli`。`backoff` 不 import `store`（`StoreError` 的分類在 `store.Drive._run`，`backoff` 只收牆鐘秒數與 hint 數字）。無環，與 `docs/architecture/overview.md` 一致；總圖「#744」一節與 D-66 已隨本設計更新（新增 `remote_exit.py`、`show_remote.py`、`rate-state.json`）。

### SOLID 與該層級的檢查

- **S**：`backoff` 只管狀態與時間；`classify` 只分類；`remote_exit` 只管標記行與退出碼；命令層只決定「這個命令遇到停止時怎麼辦」（C-33）。符合。
- **O**：`Drive._run` 新增必要的關鍵字意圖參數（C-29）；沒有限流時行為與 PR-B 完全相同（rclone 內部重試旗標只在使用者設了對應環境變數時才傳，C-31）。符合。
- **L**：本 PR 修掉 PR-B 唯一不乾淨處：`DeadlineExceeded` 是 `StoreError` 子類，每個 `except StoreError` 都要先讓它穿出。改為讓共同基底 `RemoteStop` 穿出，新增第三種停止時不必再找一遍 except（C-24）。符合，且把 L 的風險點收斂成一個型別。
- **I**：`Backoff` 對 `Drive` 只露 `check`／`failed`／`succeeded`；上傳器專用的 `wait_until_allowed`、`reads_pending` 不經 `Drive`。符合。
- **D**：牆鐘、亂數、睡眠都可注入；`Drive` 仍靠 `AGORA_RCLONE` 注入假 rclone。符合。
- **不符合項**：(1) `backoff.config_from_env` 前景嚴格、背景寬鬆兩種行為。理由：背景沒有人可回報 exit 1，壞值使上傳器整個不能跑比用預設更糟；壞值一律在 upload.log 留一行。(2) `cli.py` 仍會增加對映程式；新邏輯放 `backoff`／`remote_exit`／`show_remote`，並把 PR-B 已有的 `cmd_show_remote` 搬出，淨行數不增（以 PR 說明列行數）。

### 被捨棄的方案

1. **前景命令在退避中睡到可以打**：卡住呼叫端、使 PR-B 的「期限內明確結果」變成「期限內睡著」，且多個行程同時醒來又是一次風暴。改為**前景快速失敗**（exit 12＋下次時刻），**等待只由上傳器做**（它本來就在背景）。
2. **每種停止（逾時、限流）各寫一份 `except`**：PR-B 已證明這是審查最耗時的洞。捨棄，改共同基底 `RemoteStop`。
3. **Drive 側協調檔（跨機共享 next-retry）**：限流時正好寫不進去，且多一個寫入來源。捨棄。
4. **全域單一檔 `rate-state.json` 內放多個 scope**：配額單位是 OAuth client，一個狀態目錄只對一個 client；多 scope 只增加讀改寫的衝突面。改為單一記錄加 `scope` 欄位，不符就視為無記錄（C-27）。
5. **scope 含根資料夾 ID**（上一份摘要的寫法）：配額是 per-project／per-user，與資料夾無關；加了反而使同一 client 下的不同資料夾名各自不被擋。捨棄，只用 client 識別。
6. **讀取與寫入共用同一個 `next_retry_at`**：使「讀取優先」只剩上傳器讓出的機會。改為讀取計時器與寫入計時器相差一個 `base`（C-28、C-36）。
7. **用 `rclone --tpslimit` 做靜態份額**：需要各機知道彼此數量。捨棄（見範圍）。

### 決定（PM 已裁定）

- **U-C1（決定）：rclone 內部重試為 opt-in**。預設**不**傳 `--retries`／`--low-level-retries`（維持 rclone 預設 3／10，沒有限流時行為與現況完全相同）；只有設了 `AGORA_RCLONE_RETRIES`／`AGORA_RCLONE_LOW_LEVEL_RETRIES` 才傳（C-31）。**已知限制**：預設情形下 rclone 內部重試（pacer）可能用掉整個預算，此時呈現為 exit 11 而非 12，總時間仍由 `Deadline` 保證有界；要更常拿到 12，使用者自行設低重試值。**未驗**其與真實限流的互動。
- **U-C2（決定）**：前景讀取遇到「退避中」一律快速失敗，不設「短等待」選項（理由見被捨棄方案 1）。
- **U-C3（決定）**：`Quota exceeded` 字樣只在**真樣本**證實是「每分鐘每使用者」類限流時才進清單（C-23 預設只收 `quota exceeded for quota metric`）；`storageQuotaExceeded`、`downloadQuotaExceeded`、`dailyLimitExceeded` 歸 `other`（重試無益，不寫入退避狀態）。未驗。
- `rate-state.json` 手動重設只寫進使用說明（刪檔即可），不新增命令。

### 給實作的可驗收介面契約

以下「轉紅測試點」都以 `tests/fakes/fake_rclone.py` 新增的控制為準（測試用，不碰產品碼）：
`FAKE_RCLONE_RATE_LIMIT=<子字串>`（只對引數含該子字串的呼叫生效；空字串＝全部）；`FAKE_RCLONE_RATE_LIMIT_FIRST=<K>`（前 K 次符合的呼叫回限流，其後成功；計數存 `$FAKE_REMOTE/../ratelimit.count`；未設＝持續限流）；`FAKE_RCLONE_RATE_LIMIT_TEXT=<字串>`（stderr 的限流字樣，預設 `googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded`）；`FAKE_RCLONE_RATE_LIMIT_HINT=<秒>`（在 stderr 加一行 `Retry-After: <秒>`，格式取自未驗的假設，真樣本取得後以樣本為準）；rc 固定 1。時間：牆鐘用 `AGORA_NOW` 釘住（`store.now`），單元層直接注入 `wall`／`rng`／`sleeper`；**不睡真的、不靠牆鐘**。

| 編號 | 輸入 → 輸出／錯誤 | 轉紅測試點 |
|---|---|---|
| C-23 | `classify(err)`：rc≠0 且 stderr 尾（不分大小寫）含下列任一字樣 → `rate-limited`：`ratelimitexceeded`（涵蓋 `userRateLimitExceeded`）、`rate_limit_exceeded`、`rate limit exceeded`、`too many requests`、`error 429`、`http 429`、`status code 429`、`quota exceeded for quota metric`；**但**含 `storagequotaexceeded`、`downloadquotaexceeded`、`dailylimitexceeded` 任一者 → `other`（排除優先）。判定順序：`deadline`→`not-found`（rc=3 或 "directory not found"）→`rate-limited`→`offline`→`other`。裸數字 `429`（沒有 `error`／`http`／`status code` 前綴）**不算**。字樣集中在 `store.py` 的兩個常數（`RATE_WORDS`、`NOT_RATE_WORDS`）。字樣是**未驗**：實作時以真 rclone 輸出取樣，取不到就只保留上列來自 API 錯誤名稱的字樣，其餘維持 `other`，不猜。PR-B 的 C-11 對限流字樣「一律 `other`」改為本條（PR 說明明講這是 exit 2→12 的唯一入口）。 | 表驅動：每個字樣一列→`rate-limited`；含 md5 或 ID 中出現 `429` 的訊息→`other`；排除字樣＋限流字樣並存→`other`；離線字樣＋限流字樣並存→`rate-limited`（順序）；對現況（全歸 `other`）轉紅。 |
| C-24 | **穿出基底**：`RemoteStop(StoreError)`；`DeadlineExceeded(RemoteStop)`、`RateLimited(RemoteStop)`；`classify(RateLimited)`＝`"rate-limited"`。PR-B 所有 `except DeadlineExceeded: raise` 的位置改為 `except RemoteStop: raise`，租約寫入閘門依下方盤點與 C-40 的期限例外處理（逐點，實作時以 `grep -n "DeadlineExceeded" src/agora` 核對、PR 說明列表）：`sync` 的三處（列表回退、批次回退、逐筆迴圈）、`_directed_look`／`really_gone`、`cli._lost_in_cloud`（兩處）、`cli._write_target`、edit CAS 預檢、`cmd_delete`、`upload_batch` 與 `process_trash_queue` 的逐筆 `except StoreError`、`background.start`。`sync` 的「`there=None`」處理（定向查看失敗不當「不存在」）對 `RateLimited` 同。穿出之後各命令的處理依 C-33；**不得有任何 `except StoreError`（或更寬）在 `RemoteStop` 之前吞掉它而繼續打 Drive 或繼續寫入**。 | **逐點表驅動**：對上列每一個一般穿出位置，各注入 `DeadlineExceeded` 與 `RateLimited` 一次；租約寫入閘門與命令邊界按盤點的特例驗證（monkeypatch 該位置下游的 Drive 呼叫），斷言例外穿出、之後沒有再多一次 rclone 呼叫（calls.log 筆數）、沒有寫入、沒有「連不上 Drive」「讀不到，先跳過」字樣；**改壞驗證**：把任一處的 `RemoteStop` 改回 `DeadlineExceeded`，對應那格的 `RateLimited` 版本轉紅。 |
| C-25 | **PR-B 結構債整理（行為不變，純結構）**：(a) 臨時屬性 `e.cli_op, e.cli_id = …`（`cli.py` 四處）改為 `RemoteStop` 的宣告欄位與 `tag(op, id)`；(b) `_UPLOAD_BUDGET` 全域旗標移除，改由 `args`（`argparse.Namespace` 上的 `upload_deadline`，`_prepare_deadlines` 設定）傳到 `_uploaded`／命令函式，`_main` 不再重設全域（**12-17 依 C1b 實作補記**，C1b 結構審查中-1 判可接受：`args.upload_deadline` 放的是上傳期限的**工廠**（`Callable[[], Deadline]`；寫回類動作才有，其餘 None），不是 `Deadline`；`_main` 在派發期間以 `contextvars.ContextVar`（`cli._UPLOAD_DEADLINE`，由 `_upload_deadline_of(args)` 設定）攜帶、離開即還原（含例外）；`_upload_deadline()` 讀它，只在 `AGORA_UPLOAD=inline` 時建 `Deadline`；`_save`／`_uploaded` 的簽名不變（十幾個呼叫點、測試替身釘住簽名）；不得有模組層可變旗標。**限制**：`ContextVar` 不跨執行緒——日後若有上傳路徑在 `threading.Thread` 裡跑，要用 `contextvars.copy_context().run` 帶過去，否則會靜默變成「沒有上傳期限」；今天 `cli` 不起執行緒）；(c) `cmd_show_remote` 搬到 `show_remote.py`，`_main` 早分派呼叫它；(d) 標記行**單一出口**：所有 `agora-deadline`／`agora-rate-limited` 行只由 `remote_exit.emit`／`marker` 產生，`cli.py`、`show_remote.py` 與 `lease_cli.py` 裡不再有組標記字串的程式（包含原 `lease_cli.py:74` 的直接標記行，改呼叫 `emit`）；(e) `_main` 的 `RemoteStop` 對映只呼叫 `remote_exit.exit_code`，不在別處另寫 11／12 的判斷。 | 既有 PR-B 全部測試不改即過（行為不變的證據）；新增：monkeypatch `remote_exit.emit` 為計數 stub，對每個會出標記行的命令路徑斷言恰呼叫一次；對 `cli.py`／`show_remote.py`／`lease_cli.py` 原始碼做字串掃描測試：不含 `agora-deadline`、`agora-rate-limited` 字面（出口只在 `remote_exit.py`），不含 `_UPLOAD_BUDGET`，且命令外（`_main` 之外）`_upload_deadline()` 為 None（`test_remote_exit_744.py::test_c25b_*`）；`RemoteStop` 的 `cli_op`／`cli_id` 以 `typing.get_type_hints` 或 `__annotations__` 斷言為宣告欄位。 |
| C-26 | **`RateLimited` 的內容**：`hold.next_retry_at`（牆鐘 epoch 秒，float，有限）、`hold.retry_after`（整數秒＝`max(0, ceil(hold.until − now))`，`now` 是**建立時**那次 `wall()` 讀到的時刻、不是讀屬性當下（`Hold` 是快照，C-75）；**12-17 依 C-75**：`until` 是被擋那一類的計時器，讀取就是 `next_retry_at`）、`hold.consecutive`（≥1）、`hold.scope`（8 碼十六進位或 `default`）、`hold.write_not_before`（C-71；正式碼一律有值）、`hold.kind`（`"read"`／`"write"`，被擋那一次呼叫的類別，C-75）、唯讀的 `hold.until`／`hold.at(kind)`（C-75）；`str(err)` 為單行 `[agora]` 說明（含時刻（C-75：`hold.until`）、不含 rclone 原文、不含 client 識別以外的設定）。`RateLimited` 有兩種來源：**閘門拒絕**（C-29，零 rclone 呼叫）與**剛被限流**（C-30，已記錄）；兩者型別與欄位相同，命令層不區分。 | 單元：兩種來源各構造一個（閘門拒絕＝`check`、剛被限流＝`failed`），斷言欄位型別（含 `kind` 為 `"read"`／`"write"`、`until` 為有限 float）與 C-75 的不變式；`str(err)` 不含 `rclone` 原文字樣。 |
| C-27 | **`<state>/rate-state.json`**（`paths.state` 下，與 `upload.lock`、`publish-results.jsonl` 同目錄）。格式：`{"v": 1, "scope": "<8 hex\|default>", "next_retry_at": <epoch 秒 float>, "consecutive": <int ≥1>, "last_at": <epoch 秒>, "last_hint_seconds": <float\|null>, "last_kind": "read\|write"}`，單一記錄（無陣列）。**寫**：在 `<state>/rate-state.lock`（獨立鎖檔，因為 `os.replace` 會換 inode）以 `flock(LOCK_EX\|LOCK_NB)` 加 0.2 秒輪詢，**最長等 1 秒，取不到就放棄這次寫入**（記錄是盡力而為，不得阻塞或使命令失敗）；鎖內「讀→合併（C-28）→ `tempfile.mkstemp` 同目錄暫存檔（權限 0600）→ `os.replace`」。**讀**：無鎖、只 `open`／`read`，因為替換是原子的（PR-D 也用同一個 `read_state`）。**無效即不擋**：檔案不存在、讀不到、不是 JSON、不是物件、`v`≠1、超過 64 KiB、欄位型別不對、`scope` 與現在的 scope 不符、`next_retry_at` 非有限數 → 視為**無記錄**，**不修復、不刪除、不改寫**（直到下一次真的被限流才由寫入覆蓋）。**未來值＝無效**（PR-C0 v2，審查 H2；取代原「讀時截斷」）：`next_retry_at` 大於 `現在 + HARD_MAX_WINDOW_S`（固定 `1.5 × MAX_CAP`＝129600 秒，與讀取方的 cap 無關；12-17 依已合 C0 更正，原寫 `1.5 × cap`），或 `last_at` 大於 `現在 + 60` 秒（時鐘倒退、VM 還原、手改、寫入 bug）→ 整筆視為**無效記錄（不擋）**，不改檔、不刪檔；下一次真的被限流時由寫入覆蓋。原「截斷後照擋」會讓異常記錄在牆鐘走到那個絕對時刻之前一直擋住所有呼叫，而 `succeeded()` 又要有呼叫通過閘門才清得掉，等於自鎖。`scope_key(conf_path)`：只讀 `rclone.conf` 的 `[gdrive]` 段的 `client_id` 一行，取 SHA-256 前 8 碼十六進位；沒有該行、讀不到、沒有自訂 client → `"default"`；**不讀、不存、不印 client secret 或 token**，也不印 client_id 原文。 | 單元（`tmp_path`）：寫後 `stat` 權限為 0600、內容符合格式；損壞／空檔／`v:2`／scope 不符／未來太遠，逐格斷言 `check()` 回 None（不擋）且檔案內容與 mtime 不變；兩個行程（`multiprocessing`）同時 `failed()`，檔案始終可解析（不出現半檔）；鎖被另一行程持住 1 秒以上時 `failed()` 不丟例外、回傳仍是 `Hold`、檔案不變；`scope_key` 對含 secret 的假 conf：輸出不含 secret 字串，且假 secret 不符合掃描樣式（執行時拆字串）。 |
| C-28 | **退避計算與記錄規則**。常數：`base`（預設 5 秒）、`cap`（預設 300 秒）。`failed(started_at, hint)`：讀現有記錄（無效＝無）；`n` ＝ 若現有記錄有效且 **`last_at ≥ started_at`**（限流是在本呼叫啟動之後才被別人記下的，同一波，不升級）→ 沿用 `consecutive`，否則 `consecutive+1`（無記錄＝1）；`d = min(cap, max(hint 或 0, base × 2^(n−1)))`；`wait = d × (1 + 0.5 × rng())`（`rng` ∈ [0,1)）；`next_retry_at' = max(現有有效的 next_retry_at, 現在 + wait)`（只往後延，不縮短）；`last_at = 現在`、`last_hint_seconds = hint`。**寫入計時器**：對寫入類呼叫的閘門（C-29）使用 `next_retry_at + base`（寫入多讓一個 `base`，讀取先於上傳，C-36）；不另存欄位。`succeeded(started_at)`：只有 **`started_at ≥ next_retry_at`**（該呼叫是在退避窗結束之後才啟動、且成功）才**刪除**記錄；窗內啟動的呼叫成功（極早前就在飛的呼叫）不清除。**刪除也在 `rate-state.lock` 內做**（PR-C0 v2，審查 M5）：取鎖（同 C-27 的 1 秒上限，取不到就不清，記錄留給下次）→ 鎖內重讀 → 仍是有效記錄且 `last_at < started_at` 且 `started_at ≥ next_retry_at` 才 `unlink`；不然什麼都不做（別人剛寫的新記錄不會被吃掉）。**指數封頂**（v3，複審 L2）：計算用 `base × 2^min(n−1, 20)`（之後再被 `cap` 限住），`consecutive` 大於 10000 的記錄視為無效（C-27 的有效性），避免 `OverflowError` 從 `Drive._run` 丟出非 `StoreError` 的例外。**衰減**（審查 L4）：現有記錄的 `last_at` 早於 `現在 − 2 × cap` → `failed()` 把 `consecutive` 從 1 重算（舊的連續次數不延續到很久以後的新一波）。hint 為負、nan、inf → 視為 None；hint 大於 `cap` → 以 `cap` 計。 | 單元（注入 `wall`／`rng`）：`rng=0` 時 n=1,2,3,… 的 `wait`＝5,10,20,40,80,160,300,300（cap）；`rng→1` 時 ≤1.5×；hint=30 且 n=1 → `d=30`；hint=1000 → `d=300`；同波（`last_at ≥ started_at`）不升級；`next_retry_at` 不縮短；`succeeded` 在窗內啟動的不清除、窗後啟動的清除（檔案被刪）；對現況（無此模組）轉紅。 |
| C-29 | **閘門**：`Drive._run` 在 PR-B 的期限檢查（C-3）**之後**、`folder_id()` 與啟動 rclone **之前**呼叫 `backoff.check(kind)`。**`kind` 由 `Drive._run` 依子命令與引數推得（12-16 複核改；單一函式 `_intent(args)`，表驅動測試），不由呼叫端傳入**。依遠端方向分類：`copyto gdrive:… <本機>`／`copy gdrive:… <本機>` 為 read，`copyto <本機> gdrive:…`／`copy <本機> gdrive:…` 為 write；遠端變更如 mkdir、purge、deletefile 為 write，列表與下載為 read；不可由子命令名稱單獨判斷。規則（PR-C0 v2，審查 L1；v3 依複審 L1 修正取法）：`copy`／`copyto` **看目的地**：先跳過旗標與帶值旗標（`--files-from`、`--include`、`--exclude`、`--transfers`、`--checkers`、`--config` 等，值是下一個詞），**取第二個位置引數**；它以 `gdrive:` 開頭就 write、不是就 read（遠端到遠端也算 write）；`lsjson`、`size`、`cat`、`md5sum` 為 read；`mkdir`、`purge`、`delete`（含 `delete gdrive:… --files-from …`）、`deletefile`、`move`、`moveto` 為 write；其他未知子命令一律 write。**`copy`／`copyto` 去掉旗標後的位置引數不是恰兩個**（例如表外的帶值旗標把值留成位置引數）→ 一律 write（12-17 補記：C1d 結構審查 L-7，C1d 已實作 `len(paths) == 2`；未知形狀落在等得久的一邊，反方向的代價是表外帶值旗標的下載多等一個 `base`，AST 掃描 `test_c29_every_rclone_command_the_code_runs_is_in_the_table` 會提醒補表）。表驅動測試涵蓋 `store.py`、`cache.py`、`lease.py` 實際出現的每一種形狀）。`check` 回 `Hold`（現在 < 有效的計時器）→ `_run` **不啟動 rclone**、**不呼叫 `folder_id()`**（它的 `mkdir`、`lsjson` 也是 `_run`，同被擋），直接丟 `RateLimited(hold)`。計時器：讀取＝`next_retry_at`，寫入＝`next_retry_at + base`（C-28）。`check` 是純讀（C-27 的無鎖讀），一次檢查最多一次檔案讀取。**沒有 `Backoff`（例如單元測試直接建的 `Drive`、`state` 不可寫）時不擋**；`Drive` 帶 `bypass_backoff=True`（只有 `lease_cli` 建的 Drive，見 PR-C0 的 C-58）時也不擋，但照常回報（C-30）。`check` 在 `deadline` 已用完時由 C-3 先處理（先丟 `DeadlineExceeded`）。 | 預置 `rate-state.json`（`next_retry_at` 在未來）：`Drive._run("lsjson", …)` 丟 `RateLimited`、calls.log 無新增、`folder_id` 未被呼叫；同一時間窗內下載 `copyto`／`copy`（遠端到本機）放行、上傳 `copyto`／`copy`（本機到遠端）被擋，並以 `_intent` 的表驅動測試涵蓋每個實際出現的子命令形狀；`AGORA_NOW` 推進到窗後：兩者都放行；期限已用完＋閘門也關：丟 `DeadlineExceeded`（C-3 優先）。 |
| C-30 | **回報**：`Drive._run` 的 rclone 以 rc≠0 結束且 `classify`＝`rate-limited` → `backoff.failed(started_at=啟動時牆鐘, hint=parse_hint(stderr 尾))`，然後丟 `RateLimited(hold)`（原 `StoreError` 的 rc 與尾 300 字放在例外的 `__cause__`，不印成標記行）。rc=0 → `backoff.succeeded(started_at)`（stderr 不讀，C-18 of #634）。其他失敗（`other`、`offline`、`not-found`）**不寫、不清**狀態。`parse_hint(text)`：只認兩種形狀並取第一個：`Retry-After: <秒>`（不分大小寫，整數或小數）與 `Sleeping for <秒>s`／`retrying in <秒>s`；**未驗，格式取自 rclone 慣例，實作時以真樣本調整，取不到樣本就只保留 `Retry-After`**；解析不到＝None（寫成 `last_hint_seconds: null`）。不得因 hint 解析失敗而使 `failed` 不記錄。 | 假 rclone 回限流（持續）：第一次呼叫→`RateLimited`、`rate-state.json` 出現且 `consecutive=1`；帶 `FAKE_RCLONE_RATE_LIMIT_HINT=40`：`next_retry_at − now` 落在 [40, 60]；hint 字樣亂碼：仍記錄、`last_hint_seconds` 為 null；`offline`／`other` 失敗：`rate-state.json` 不出現；成功呼叫（窗後）：檔案被刪。 |
| C-31 | **（U-C1 決定）rclone 內部重試上限，opt-in**：`AGORA_RCLONE_RETRIES`（整數 1～10）與 `AGORA_RCLONE_LOW_LEVEL_RETRIES`（整數 1～20）**預設未設**。**兩者都未設時，`Drive._run` 的 rclone 引數與 PR-B 逐位元相同**（不傳 `--retries`、`--low-level-retries`，rclone 用自己的預設 3／10）。設了其中一個，就只傳對應的那一個旗標（`--retries <R>`／`--low-level-retries <L>`，放在 `--config` 之後、其餘引數之前）。值不合法（非整數、超出範圍）→ 前景 exit 1、指名變數、在任何 IO 之前（與 C-38 同處驗證）；**例外：`agora lease`**（C-58／C-74；它不走 C-29 閘門，C-38 不對它嚴格驗證）的 rclone 呼叫仍經 `rclone_retry_flags()`，壞值當未設、每行程 stderr 一行、不 exit（12-17 補記，C1d 結構審查 L-2；README 已寫）；背景上傳器用「未設」並在 upload.log 留一行。已知限制：未設時 rclone 內部重試可能用掉預算，限流呈現為 exit 11（有界，由 `Deadline` 保證）。 | 假 rclone 記錄 argv：兩變數未設時，所有 Drive 呼叫的 argv 與不含本 PR 的基準逐位元相同（無 `--retries`／`--low-level-retries`）；只設 `AGORA_RCLONE_RETRIES=1` → 只出現 `--retries 1`；只設另一個同理；兩個都設 → 兩個旗標；壞值（0、`abc`、11、21）exit 1 且 calls.log 為空；既有以完整 argv 比對的測試**不需更新**（預設不變）；對「預設也傳旗標」的錯誤實作轉紅。 |
| C-32 | （**依 C-73**：「恰一行」指每個行程至多一行 `agora-rate-limited`，取第一個；`agora-deadline` 照 PR-B 不去重）**退出碼與標記行**：退出碼 `EXIT_RATE_LIMITED = 12`（`cli.py` 已有常數；本 PR 開始輸出）。標記行（stderr，**恰一行**，不含使用者原文與 rclone 原文）：`agora-rate-limited <op> [<id> ]next=<RFC3339 UTC，Z 結尾，秒精度> retry_after_seconds=<N>`。`<op>` 與 `agora-deadline` 同一組（`show`／`show-remote`／`sync`／`presync`／`presync-strict`／`search-strict`／`lease`／`upload`／`import-session`／`push`；K-7；唯一清單是 `remote_exit.OPS`），**由命令層決定、不取自例外內部欄位**（同 C-12）；沒有更細 op 的命令（`pull`、`migrate` 等）用 `sync`，`push` 用 `push`（`cli._default_deadline_op`）。`next` 是**被擋的那一類的計時器**（`hold.until`：讀＝`next_retry_at`，寫＝`write_not_before`，兩者都在 `rate-state.json`；C-75，12-17 補）秒向**上**取整（使「現在 ≥ next」時同一類的呼叫必可放行）；`retry_after_seconds` 與 `next` 指同一個時刻（`ceil(until − 現在)`）。**機器行的格式與正規式不變，只改時刻的來源**：寫入被擋時 `next` 比 C1d 晚 `write_not_before − next_retry_at`（預設一個 `base`）。正規式：`^agora-rate-limited (show\|show-remote\|sync\|presync\|presync-strict\|search-strict\|lease\|upload\|import-session\|push) (agora:[0-9A-Z]{26} )?next=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ retry_after_seconds=\d+$`。`PR-B` 的 `744-deadline-backoff.md` 第 12 碼那一列（`<scope> retry_after_seconds=<N\|unknown>`）由本條取代（已改）。所有 `EXIT_*` 值仍互不相同。 | 逐路徑以正規式全行比對；`next` 的時刻與 `rate-state.json` 裡被擋那一類的計時器（讀：`next_retry_at`；寫：`write_not_before`，缺欄＝`next_retry_at`）上取整一致（C-75）；斷言標記行不含 rclone 字樣；斷言 stderr 上標記行恰一條，且為第一條以 `agora-` 開頭的機器行（例外：`agora-agent-failed` 先，同 C-12）；以 `cli.EXIT_*` 反射斷言唯一。 |
| C-33 | （**12-17 C1 實作後補記**，C1c 結構審查 §7-1／低-6，判可接受（fail-closed）：(A) 只有 `import` 是「照常存 outbox、0／3／7／8」（讀舊 raw 依 C-59：12）；`merge`／`continue`／`fork`／`edit`（非 CAS）在前置同步之後還要經 `_refuse_if_gone` → `_lost_in_cloud` → `store.really_gone` 問 Drive，窗內被擋，所以**本機有來源 ID 也是 exit 12**、什麼都不寫（期限版不受影響：`_lost_in_cloud` 不帶期限）。這時的機器行：前置同步已印 `presync` 行就依 C-73 不再印；前置同步沒打 Drive（`last-sync` 新鮮）時由 `_main` 以 `_default_deadline_op` 命名——`edit`／`continue` 是 `presync-strict`，`fork`／`merge` 是 `presync`。(U) 依 C-72（非 inline 是 exit 0）。(D) `push` 的 op 是 `push`（C-32）。）**各命令對 `RateLimited` 的對映**（與 PR-B 的 C-7／C-14／C-17 同構，把「期限用完」換成「被限流」，退出碼 11→12）。**(R) 讀取類**：`show`（非 local-only、非 `--remote`）：本機有此 ID→用本機文件、stdout 文件、exit 0、stderr 印標記行（op `show`）；本機無此 ID→exit 12、stdout 空；不當成「找不到」（exit 1）。`show --raw`、`show --remote`（op `show-remote`，**不退回本機**）、`search --strict`（op `search-strict`，stdout 空、全部緩衝後才輸出，C-17）、`lease inspect`（op `lease`）→ exit 12（**12-17 改：`agora lease` 對外不變，仍 8，C-74**）、stdout 空。**預設 `search` 與其餘非 strict 同步**：照舊退回本機索引、exit 0，stderr 一行 `[agora] 遠端限流中，改用本機索引（下次 <RFC3339>）`（不印「連不上 Drive」，C-34）。**(A) 寫回、有前置同步**（`import`／`merge`／`continue`／`edit` else 分支／`fork`）：前置同步被限流→同 C-14 (A) 的放棄：印標記行 op `presync`、以本機索引繼續、照常存 outbox、退出碼只依既有 0／3／7／8；merge／continue／fork／edit 本機無來源 ID→**exit 12**（op `presync`）。**(B) 寫回、fail-closed**（edit CAS 預檢、`_write_target` 的 check_drive、`delete`、`continue` 最後寫回）：被限流→**不寫入、不入 outbox、不起上傳器**，**exit 12**，op `presync-strict`（delete 多個 ID 整批不動、`<id>` 取第一個）；`recover_pending` 補存遇到→保留 pending、印「補存延後」（同 C-21 ④），命令本身結果不變。**(U) 上傳**：inline 上傳（`AGORA_UPLOAD=inline`）被限流→`background.start` 回 `RATE_LIMITED`，`cli._uploaded` 回 False→exit 3、標記行 op `upload`（同 C-22 的 `DEADLINE`）；非 inline 若因閘門未啟動上傳器：exit 3、印 op `upload` 標記行（C-35）。**(D) 其餘會碰 Drive 但沒有期限的命令**（`pull`、`push`、`migrate`、tui、`sync_child`）：`pull`／`push`／`migrate` 的 `RateLimited` 穿至 `_main`，對映為 exit 12、op `sync`；tui 與 `sync_child` 是獨立邊界，照舊顯示失敗／離線，不承諾 exit 12，同一輪停止遠端工作。**(W) `import --session`（#826）**：寫前的遠端檢查（`Leases.held`、`read_raw_readonly`）遇 `RateLimited` → **exit 8**（與 #826 設計 §3.3 的逾時→8 同類，sidecar 以結束碼分類、稍後重試），stderr 先印 op `import-session` 的 `agora-rate-limited` 標記行，再印 `agora-lease-unverified`；寫後的上傳照 (U)。 | 每個類別至少一格，假 rclone 持續限流（或預置 `rate-state.json`）：(R) 本機有／無 ID 各一、`--remote`、`search --strict`、預設 `search`（exit 0、無「連不上」）；(A) `import`：exit 0／3、outbox 有該筆、標記行 op `presync`（`test_rate_limited_exit_744.py::test_c33_a_import_saves_…`、`…_the_pre_sync_marker_is_the_one_…`）；其餘四個命令本機無來源 ID→12（`…_a_source_this_machine_does_not_have_…`）、本機有來源 ID 也是 12 且什麼都不寫（`…_a_known_source_still_needs_the_look_…`）；(B) 三處各一格：exit 12、Drive 側與 outbox 雜湊不變、edit CAS 未呼叫寫入函式、`delete` 的 outbox 項目未移除；`continue` 最後寫回：exit 12、pending 保留；(U) inline：exit 3、outbox 仍有 entry、上傳鎖已放；(D) `pull`／`push`／`lease inspect`：exit 12、標記行各一、stdout 無誤導結果、閘門已關時 calls.log 無新增；`cache.py` 的逐筆攔截與 `lease_cli.py` 的攔截依 C-24 改寫；(W) `import --session` 在 `held` 與 `read_raw_readonly` 各被限流一次：exit 8、stdout 空、兩行標記行的順序；對現況（exit 2）轉紅。 |
| C-34 | **`store.sync` 的限流**：列表被限流（閘門拒絕或剛被限流）時，非 strict 的 `sync` 與 PR-B 的離線退回同路徑（退回本機索引、不丟錯），但 `Index.offline_error` 帶 `RateLimited`，且**不印 `OFFLINE_NOTE`（「連不上 Drive」）**，改印 C-33 預設 `search` 那行；`strict=True`、`strict_missing=True` 與有 `deadline` 的呼叫照 C-5 讓 `RemoteStop` 穿出（`RateLimited` 同 `DeadlineExceeded`）。C-6 的全部保證對 `RateLimited` 同樣成立（`last-sync` 不前進、outbox／cloud-deleted／missing／unfinished 記錄不變、不得把未取得者標成已刪）。`cmd_show` 在 `index.offline_error` 為 `RateLimited` 且本機無此 ID → exit 12（不是 13，也不是 1）。 | 假 rclone 持續限流、非 strict：stderr 不含「連不上」、含限流一行、exit 0；strict：`RateLimited` 穿出；`show` 本機無 ID：exit 12 不是 13／1；前後雜湊 mirror／index／outbox／`last-sync` 不變。 |
| C-35 | （**12-17：(b) 不做**，保留 C0 的 C-54，P-C1-2；(a) 的結束碼依 C-60／C-72）**上傳器**：(a) `kick_uploader`／`background.start`（非 inline）在 `check("write")` 回 `Hold` 時**不啟動新上傳器**，回 `RATE_LIMITED`；呼叫端的提醒文字依「有東西在等、沒有上傳器、限流到 <時刻>」組（不得說「背景上傳中」）；已存 outbox 且未啟動上傳器時依 C-15 回 **exit 3**，並印 op `upload` 的限流標記行（不變成 12）。(b) 已在跑的上傳器（`background.run`）遇到 `RateLimited`：**先放掉上傳鎖**（離開持鎖區間，`finally` 照舊），再於**鎖外**呼叫 `wait_until_allowed("write", total_budget=upload_total)`：睡到有效計時器（以 `sleeper` 分段，每段最長 5 秒，每段之間重讀狀態，因為別的行程可能已成功清除或延後）；累計睡眠超過 `AGORA_UPLOAD_BACKOFF_TOTAL_SECONDS`（預設 900）、或下一個計時器本身就超過剩餘總預算 → 回 False，上傳器**結束**（剩下的原樣留在 outbox，印一行到 upload.log，等下一次 kick）；回 True 則照舊回到迴圈再取鎖重打。**上傳器不得在持鎖期間睡眠**（否則 `push` 的阻塞取鎖會跟著睡，形成新的無期限等待）。(c) `upload_batch` 逐筆的 `except StoreError` 對 `RemoteStop` 先穿出（C-24）；`ResultRecorder.flush` 在 `finally` 照舊（entry 仍在 outbox 的記為 `waiting`，不是 `refused`）。(d) 「同一批沒進展就停」的既有規則（`seen`）不變，限流不算進展。 | 假 rclone 持續限流＋注入 `sleeper`（記錄每次睡眠秒數）：上傳器結束時 outbox 仍有 entry、睡眠總和 ≤ 900、**睡眠期間另一個行程能取得上傳鎖**（`hold_upload_lock` 非阻塞成功）、`push` 不卡；`next_retry_at` 超過剩餘總預算時不睡直接結束；非 inline 寫回在窗內 exit 3 且恰印一行 upload 限流標記；`start` 回 `RATE_LIMITED` 且 `subprocess.Popen` 未被呼叫（monkeypatch 守門）；窗後第一次 `start` 起上傳器；前 K 次限流後成功（`FAKE_RCLONE_RATE_LIMIT_FIRST=2`）：最終 outbox 清空、`rate-state.json` 被刪；raw 先、header 後、md5 確認的順序不變（對 calls.log 比對）。 |
| C-36 | **讀取優先**：`Backoff.read_intent()`（context manager）在 `<state>/read-intent.d/` 建立一個以 `O_EXCL` 建立的檔（名稱 `<pid>-<隨機 8 碼>`，權限 0600、內容空）並在離開時刪除（`finally`；行程被殺留下的由 stale 規則處理）；使用者：`show`（非 local-only）、`show --remote`、`search --strict`、`lease inspect`，在**第一次遠端呼叫前**進入、命令結束時離開。每次 `Drive._run`（讀取類）也 `os.utime` 一次自己的檔，使長預算的讀取保持新鮮。`reads_pending()`：目錄下有任何 mtime 距現在 ≤ 120 秒的檔→True（超過 120 秒視為 stale，忽略但不刪、不修復）。**上傳器讓出**：背景上傳器在取得 `upload.lock` 前檢查 `reads_pending()`；若有，鎖外以 `sleeper` 每段最多 0.5 秒睡眠並重查，直到旗標消失或本輪取得鎖前累計達 `AGORA_UPLOAD_YIELD_SECONDS`（預設 5 秒）；之後取鎖執行，下一次取鎖重新計算。0 則不讓出。睡眠期間不持有 `upload.lock` 或 `rate-state.lock`。這是盡力而為：取得鎖後才出現的讀取意圖不打斷正在進行的批次；前景 inline／push 不採此讓出。上傳**並發固定為 1**（`upload.lock`），本 PR 不新增可調的並發設定。目錄建不起來或不可寫→讀取命令不受影響（盡力而為，不報錯）。 | 注入 `sleeper`／`wall`：有新鮮旗標時背景上傳器在取鎖前分段睡最多 5 秒後仍執行；旗標消失即停止睡；睡眠期間另一行程可取得上傳鎖；旗標 mtime 超過 120 秒（用 `os.utime` 製造）→不讓出；`AGORA_UPLOAD_YIELD_SECONDS=0` 不讓出；讀取命令離開後旗標檔不存在（含例外離開）；目錄唯讀時 `show` 仍正常；讀取命令的假 rclone 呼叫期間，目錄下恰有一個旗標檔。 |
| C-37 | **禁止重試風暴**：`rate-state.json` 的有效計時器在未來時，**任何**經 `Drive._run` 的呼叫都不啟動 rclone（C-29）；因此：(a) 同一命令連續執行 N 次，第一次可能打 Drive 並被限流，其後 N−1 次的 calls.log 筆數**增加 0**、各自 exit 12（或 C-33 的對應結果）、只讀一次狀態檔；(b) 多個行程同時啟動（`multiprocessing`、各自假 rclone 持續限流）：全部行程打到 Drive 的總次數 ≤ 「啟動時狀態檔還沒有記錄」的那一小段競爭窗內的行程數（**不要求為 1**，因為跨行程沒有 single-flight，見範圍），且之後的新行程為 0；狀態檔 `consecutive` 不因同一波而被灌大（C-28 的 `last_at ≥ started_at`；斷言 ≤ 行程數）；(c) 窗過後（`AGORA_NOW` 推進）才再放行一個；(d) `rate-state.json` 損壞或讀不到時**不擋**（C-27），這是為了不被壞檔永久擋住，所以不是保證——使用說明須寫明「刪除 `rate-state.json` 即重設；它損壞時 Agora 不會擋你」。 | (a) 迴圈跑 5 次同一個 `show session`：calls.log 在第一次之後不增；(b) 8 個行程同時起：calls.log 總筆數 ≤ 8，且在全部結束後再起 1 個行程：筆數不增；`consecutive` ≤ 8；(c) `AGORA_NOW` 超過 `next_retry_at` 後恰多一次呼叫；(d) 損壞檔：行為同無記錄。 |
| C-38 | **環境變數**（皆為本機行程設定；預設值寫在使用說明與 capabilities）：`AGORA_BACKOFF_BASE_SECONDS`（5）、`AGORA_BACKOFF_MAX_SECONDS`（300）、`AGORA_UPLOAD_YIELD_SECONDS`（5）、`AGORA_UPLOAD_BACKOFF_TOTAL_SECONDS`（900；**12-17：不做**，P-C1-2）、`AGORA_RCLONE_RETRIES`（未設＝不傳）、`AGORA_RCLONE_LOW_LEVEL_RETRIES`（未設＝不傳）。合法範圍：`base`∈(0,3600]、`cap`∈(0,86400] 且 ≥ `base`、`yield`∈[0,60]、`total`∈(0,86400]、重試次數為整數（C-31）。**前景命令**（凡會建 `Drive` 且走 C-29 閘門者）在任何 IO 與 rclone 呼叫之前驗證，不合法→exit 1、`[agora]` 輸入錯誤、stdout 空、指名變數；**不碰 Drive 的命令**（`show --local-only`、`search --no-sync`、`outbox status`、`capabilities`、`status` 類）不做嚴格驗證、不因它們壞掉而失敗（同 C-2「用到才讀」；`search --no-sync` 若為取 raw 或段而碰到 Drive，走寬鬆路徑：壞值用預設、每行程一行警告）；**`show --no-sync` 不在此列**（12-17 補記，C1d 增量結構審查 §2～§3）：它的 `--no-sync` 只跳過補存（`recover_pending` 的 `notice_only`），仍會同步，所以視為 Drive 讀取——前景嚴格驗證＋讀取意圖（C-36），但**不取** 60 秒期限（C-20／C-21）；**`agora lease`** 也不嚴格（它不走 C-29 閘門，見 C-31 的例外）；**背景上傳器**不 exit，壞值用預設並在 upload.log 留一行（`[agora] 背景退避設定有誤，改用預設：<變數名>`）。 | 逐值測前景 exit 1 與 calls.log 為空；`cap < base` → exit 1；`show --local-only` 與 `search --no-sync` 設壞值仍 exit 0；`show --no-sync` 設壞值 exit 1（`test_read_priority_744.py::test_c38_show_no_sync_is_a_drive_read_and_refuses_a_bad_value`）；背景上傳器設壞值仍完成上傳且 upload.log 有一行（不含變數值以外的內容）。 |
| C-39 | **capabilities**：`capabilities --json` 遞增 `capabilities.version`（**只比較大於舊值，不寫死數字**）；新增 `cli.rate_limited_exit_code: 12`、`capabilities.backoff_state_file: "rate-state.json"`（相對 state 目錄，與 `publish_results` 的做法一致）、`capabilities.backoff_scope: "per-state-dir"`（誠實宣告：不保證跨行程／跨機器公平）、`capabilities.backoff_env`（上列六個變數名的陣列；**12-17：不含** `AGORA_UPLOAD_BACKOFF_TOTAL_SECONDS`，P-C1-2）。不改 schema 版本。使用說明與 README 加一段：限流行為、exit 12、刪檔重設、**共用同一 OAuth client 時配額為所有使用者共享，Agora 只能在本機節制，建議各環境使用自己的專用 OAuth client**。 | 逐欄斷言；版本做「新值＞舊值」比較；README 含 `rate-state.json` 與上述誠實說明各一行（字串斷言）。 |
| C-40 | **租約與寫入安全不變**：(a) 退避中的寫入**不繞過**租約閘門：被限流時上傳不發生，entry 留在 outbox，`lease` 的判斷（free／occupied／lost／stale-base／unverified）不受影響；(b) **永不回答 free**（12-17：`change` 照舊轉 unverified、`inspect` 由呼叫者決定，見 C-74）：`lease._look`、`inspect`、`change`、`acquire_all` 遇到 `RateLimited` **穿出**（不轉成 `LeaseError`）——這與 C-17 對 `DeadlineExceeded` 的處理（轉 `LeaseError("unverified")`，exit 8）**刻意不同**：期限只在前景 inline 路徑出現、需要給呼叫端一個 8；限流時整批本來就該停（再試無益），把它標成 `unverified` 會在 `publish-results.jsonl` 記成 `refused`，污染 #729 的語意，所以讓整批停止、entry 記為 `waiting`；(c) 等待期間租約過期則照現有 `lost`／`stale-base` 處理（上傳器恢復後第一輪即重新判斷）；(d) raw 先、header 後、md5 確認的順序不變；(e) 退避窗內不新增任何遠端寫入，所以不存在「半個 entry 被當成已送出」的新路徑。 | 假 rclone 在租約 look 的 `lsjson gdrive:sessions/<id>` 限流：`upload_batch` 以 `RateLimited` 停止、publish-results 該 ID 為 `waiting` 且 `code` 為 null（**不是** `refused`／`unverified`）、租約檔與 outbox 不動、絕無 `free`；限流在 raw 上傳之後、header 之前發生：header 未送出、下一輪從 raw 已在處續傳且最終順序正確（對 calls.log）。 |
| C-41 | **跨行程誠實性（不是行為契約，是文件與測試的限制）**：本 PR **不**宣稱、**不**提供跨機器或跨容器的全域公平；使用說明、README、capabilities（C-39）三處一致寫明；程式與測試不得出現「全域」「公平」「協調」之類的宣稱字樣於輸出或說明（字串掃描）。能保證的僅限同一狀態目錄：C-37。 | 文件字串掃描：README／`--help`／說明文字含「共用同一 OAuth client 時配額為所有使用者共享」，不含「全域公平」「保證不被限流」；capabilities 的 `backoff_scope` 為 `per-state-dir`。 |

### 測試策略

- 層級：`backoff` 純單元（`tmp_path`，注入 `wall`／`rng`／`sleeper`，不睡真的）；`classify`／`parse_hint` 表驅動；`Drive._run` 與 `sync`、上傳器用 `fake_rclone`（`AGORA_RCLONE` 指向包裝腳本，`AGORA_UPLOAD=inline` 讓上傳在前景完成）；命令層用 CLI 入口跑子行程，檢查退出碼、stdout、stderr 標記行、calls.log 筆數與前後雜湊。多行程格用 `multiprocessing`，只停自己的 pid。
- 時間：命令層子行程以 `AGORA_NOW` 釘住並以不同值推進（不靠牆鐘、不 sleep）；單元層注入。jitter 在命令層以區間斷言（[d, 1.5d]），單元層以 `rng` 固定值斷言精確值。
- 替身：上列 `FAKE_RCLONE_RATE_LIMIT*` 四個控制（沿用既有 `FAKE_RCLONE_FAIL*` 的比對方式）；既有 `FAKE_RCLONE_DELAY_*` 不動。
- 轉紅證據：實作前，每條契約至少一個測試對 main 轉紅（特別是 C-24 的逐點表、C-33 的 exit 12、C-35 的鎖外睡眠、C-37 的零呼叫）。**改壞驗證**：C-24（任一 `RemoteStop` 改回 `DeadlineExceeded`）、C-29（閘門移到 `folder_id()` 之後→`mkdir` 仍被呼叫而紅）、C-35（睡眠移回鎖內→「另一行程能取鎖」紅）、C-28（`last_at ≥ started_at` 拿掉→`consecutive` 被灌大而紅）。
- 驗收門檻由 PM 定；真遠端配額行為、限流字樣與 hint 格式、rclone 重試旗標與限流的互動，一律標「未驗」。

## PR-D：不觸網的 outbox 狀態介面

### 模組切割

- **新增 `src/agora/outbox_status.py`**（`cli` 之下，依賴 `backoff`（`Backoff.view`／`Lookup`、`utc_stamp`、`parse_config`；設計補記 3 審查中-3 改，原為 `backoff.read_state`）、`background.uploader_owner`、`publish_results.read_new`／`latest`、`lease.owner_id`、`store` 的**唯讀**目錄列舉與 `store.backoff_for`；**不 import `store.Drive`，不呼叫 `sync`、`kick_uploader`、`hold_upload_lock`、`uploader_is_running`、`recover_pending`**）：蒐集資料、判定 stage、組輸出。職責：把幾個既有狀態來源合成一份快照。**不做**：不寫任何檔（唯一的寫入者是 C-49 的 `outbox-errors.json`，它在上傳路徑，不在本模組）、不判租約、不連網、不修復。**已實作（#849）的依賴**：`backoff`、`background`、`deadline`（`config` 的兩個期限欄，`deadline.from_env`）、`lease`、`outbox_errors`、`publish_results`、`store`（只用 `outbox_folders`、`Paths`、`now`、`backoff_for`，測試以允許清單守）、`exit_codes`、`errors`（§9-1）。
- **新增 `src/agora/outbox_errors.py`**（**葉，只依賴標準庫**；設計原本沒有，PR-D 結構審查判可接受，§9-1、D-744-5）：`outbox-errors.json` 格式的**唯一定義**——`FILE`、`VERSION`、`KINDS`、`MAX_BYTES`、`MAX_AT`、`read(state_dir) -> (status, entries)`、`write(state_dir, entries)`。寫入端（`publish_results.ResultRecorder`）與讀取端（`outbox_status`）都經它，與 C-52 對 `rate-state.json` 的「格式只在一處」同一個做法。
- **`cli.py`**：`_main` 早分派 `outbox`（與 `lease`／`migrate`／`capabilities` 同一個 seam，在 `recover_pending` 之前）；`fingerprint.py`：capabilities。
- **`publish_results.py` 與 `store.py`（C-49）**（**12-17 補記，§9-1**：原寫「`store.py` 的 `ResultRecorder` 旁」是設計錯——`ResultRecorder` 本來就在 `publish_results.py`）：寫入在 `publish_results.ResultRecorder.flush` 的同一個 `finally`（`_flush_errors`）；登記錯誤種類的是 `ResultRecorder.failed(err)`（內部呼叫 `store.classify`，`publish_results → store` 是既有的延遲 import 邊）。`store.py` 只放五個 `rec.failed(...)` 登記點（`upload_batch` 的 `except StoreError`；`_upload_batch` 內兩個 copy 的 `except StoreError`（段、session.md）與確認迴圈的兩處（逐 ID 確認查看失敗 `unconfirmed[ulid]`、>K 整庫列表失敗 `listing_error`）；設計補記 4 審查中-2 改正，原寫「`on_drive` 的四處」是錯的，清單見 §9-5 (d)），淨 +7 行（D-744-2 (9)，結構審查同意）。此處與 PR-C 改同一批 `except`，所以 **PR-D 合併在 PR-C 之後**（已如此：#849 在 C1d-2 #847 之後）。

### 介面

```text
agora outbox status [--json]          # 早分派；純讀；退出碼見 C-50
```

```python
# src/agora/outbox_status.py
STAGES = ("staged", "uploading", "retry-wait", "lease-refused", "owner-mismatch", "unknown")
KINDS  = ("deadline", "rate-limited", "offline", "lease-conflict", "lease-unverified", "other")
JSON_VERSION = 1                               # C-46 的 v；capabilities 直接引用這個常數（C-51）
class Snapshot(dict):                          # 12-17 補記（§9-7）：--json 印的就是 dict 內容；window_over 是實例屬性、不進 JSON
    window_over: bool                          # not (記錄有效且 now < writes_at)；沒有記錄時也是 True，只在 rate_limit 非 null 時有意義（C-47「窗已過」；兩個上取整的戳記分不出，所以另帶）
def snapshot(paths, *, wall: Callable[[], float] = time.time, proc_locks: Callable[[], str | None] = read_proc_locks) -> Snapshot: ...
def render_text(snap: Snapshot) -> str: ...    # 只看 snap.window_over 判窗內／窗已過（不在渲染層重算；PR-D 結構審查中-1）
def render_json(snap: dict) -> str: ...        # 穩定鍵序、UTF-8、結尾換行

# src/agora/outbox_errors.py  (leaf: stdlib only；12-17 補記，§9-1)
FILE = "outbox-errors.json"; VERSION = 1; KINDS = ("deadline", "rate-limited", "offline", "other")
MAX_BYTES = 1 << 20; MAX_AT = 253_402_300_799  # 9999-12-31T23:59:59Z
def read(state_dir) -> tuple[Literal["ok", "missing", "invalid"], dict[str, dict]]: ...   # 只開檔讀；不修復
def write(state_dir, entries: dict[str, dict]) -> None: ...                                # mkstemp（0600）＋os.replace；失敗丟 OSError

# src/agora/publish_results.py（C-49 的寫入端；12-17 補記）
class ResultRecorder:
    def failed(self, err: object) -> None: ...   # 只認 StoreError；classify(err)，not-found 記成 other；批次層級、記最後一個
    def _flush_errors(self) -> None: ...         # flush 的 finally 內；永不丟例外，失敗只警告一次
```

JSON（`v` 為格式版本；新增欄位只能加在末尾且不改 `v`，改名或刪除要升 `v`）：

```json
{"v": 1, "snapshot_at": "<RFC3339Z>",
 "uploader": {"lock_holder": "alive|none|unknown", "owner": "<owner 或 null>"},
 "rate_limit": {"next_retry_at": "<RFC3339Z>", "write_not_before": "<RFC3339Z>", "consecutive": 3, "scope": "<8hex|default>"},
 "config": {"remote_deadline_seconds": 60, "writeback_sync_deadline_seconds": 15, "backoff_max_seconds": 300},
 "sources": {"outbox": "ok|unreadable", "publish_results": "ok|missing|unreadable", "rate_state": "ok|missing|invalid", "outbox_errors": "ok|missing|invalid", "lock_probe": "ok|unavailable"},
 "entries": [
  {"id": "agora:<ULID>", "form": "outbox|set-aside|partial",
   "stage": "staged|uploading|retry-wait|lease-refused|owner-mismatch|unknown",
   "owner": "<最後一筆結果的 owner 或 null>",
   "last_error": {"kind": "deadline|rate-limited|offline|lease-conflict|lease-unverified|other", "at": "<RFC3339Z>"} ,
   "last_attempt_at": "<RFC3339Z 或 null>", "staged_at": "<RFC3339Z 或 null>", "next_retry_at": "<RFC3339Z 或 null>"}
 ]}
```

`rate_limit` 在沒有有效記錄時為 `null`；`last_error` 沒有已知錯誤時為 `null`；`config` 的某值對應的環境變數不合法時該值為 `null`（本命令**不因此失敗**，C-38）。

### 依賴方向

`backoff`（葉）、`publish_results`、`background`（只讀 `uploader_owner`）、`lease`（只讀 `owner_id`）、`store`（只讀：目錄列舉、`backoff_for`；不碰 `Drive`）← `outbox_status` ← `cli`。`outbox_status` 不依賴 `store.Drive`；與總圖一致。無環。**12-17 補記（已合 #849，§9-2）**：另有 `outbox_status → deadline`（葉，`config` 欄）、`outbox_status → outbox_errors`、`publish_results → outbox_errors`（葉）、`fingerprint → outbox_status`／`outbox_errors`（只取 `JSON_VERSION`／`FILE` 常數）；`fingerprint` 只被 `cli` 延遲 import，方向都是由上往下，仍無環。

### SOLID 與該層級的檢查

- **S**：快照只合成既有狀態；判定表（C-45）是它唯一的邏輯；寫入錯誤種類的職責在上傳路徑（C-49），不在讀取模組。符合。
- **O／L**：不改既有命令與 `publish-results.jsonl`（#729 有外部讀者，所以**不加欄位**，錯誤種類放自己的檔）。符合。
- **I**：`snapshot` 依賴的來源都是各模組已公開的唯讀函式；鎖探測是注入的函式（`proc_locks`），便於測試。符合。
- **D**：牆鐘、`/proc/locks` 內容都可注入。符合。
- **不符合項**：「每筆 entry 的最後錯誤」在 `store._upload_batch` 的逐筆 `except` 無法歸屬到單一 ID 時（列表失敗、批次失敗），C-49 把同一種類**記給該批所有仍在等的 ID**（誠實標示：它是批次層級事實，不是該 ID 專屬）；見風險。

### 被捨棄的方案

1. **在 `publish-results.jsonl` 每列加 `err` 欄位**：該檔有外部讀者與已核准的契約（#729），新增欄位要對方確認。改用自己的 `outbox-errors.json`。
2. **用 `hold_upload_lock`／`uploader_is_running` 探測有沒有上傳器**：**確定**它們會取得鎖，且 `hold_upload_lock` 成功時會 `truncate(0)` 鎖檔（#728 的 owner 記錄會被清掉）——對狀態命令是寫入，違反唯讀。改用 `/proc/locks`（C-48）。
3. **探測時用 `LOCK_SH|LOCK_NB` 再立刻放掉**：短暫持有共享鎖會使上傳器的 `LOCK_EX|LOCK_NB` 失敗，上傳器誤判「已有別人在跑」而退出（「持有者會在放手前再看一次」的保證被打破）。捨棄。
4. **讀 outbox 內容（header、`.update`）以得知租約基底**：需要解析 entry，違反「只讀目錄名」。改只用目錄名與狀態檔。
5. **只給 `--json`**：人（含終端機裡的呼叫者）要能直接看；文字與 JSON 共用同一份 `snapshot`，只在渲染層分叉。

### 決定（PM 已裁定）與未決

- **U-D1（決定）**：「每筆最後錯誤」是**批次層級**事實（見不符合項）。若 PM 要求逐 ID 精確歸屬，需改動 `_upload_batch` 的失敗處理（超出本 PR）；本提議以「欄位誠實＋文件說明」處理。
- **U-D2（未驗）**：`/proc/locks` 在容器內是否看得到宿主上同一個 inode 的 flock（跨 pid namespace）。讀碼無法證明；契約以「看不到＝`none`，讀不了＝`unknown`」處理，並在 PR 說明記錄實測結果。**`none` 在 namespace 隔離下可能是假陰性**，所以 stage 判定把 `none` 與 `rate-limit 窗`／`staged` 的關係寫成「依據」而非「保證」（C-45 的說明列）。
- **U-D3（決定）**：`outbox status` 在 entry 為 0 筆時仍輸出完整快照（`entries: []`），exit 0。

### 給實作的可驗收介面契約

| 編號 | 輸入 → 輸出／錯誤 | 轉紅測試點 |
|---|---|---|
| C-42 | **命令與分派**：`agora outbox status [--json]`。`_main` 在 `recover_pending`、`store.Paths` 以外的任何 IO（含環境變數驗證）**之前**早分派 `argv[0]=="outbox"`；`outbox` 後必須恰為子命令 `status`，其餘（無子命令、未知子命令、多餘參數、`--json` 以外的旗標）→ exit 1、`[agora]` 用法說明、stdout 空。不吃 `--agent-arg`、`--add-tag` 等其他命令的旗標。與 argparse 的 `<action> <type>` 文法不衝突（早分派不進 argparse，同 `lease`）。`agora --help` 與 README 各有一行說明。 | 逐種壞輸入 exit 1、stdout 空；`recover_pending` 以會失敗的 stub 守門（有 pending 記錄時命令仍不呼叫它）；help 輸出含 `outbox status`。 |
| C-43 | **只讀、不取鎖、不連網（保證）**：命令全程**不**：啟動 rclone（`AGORA_RCLONE` 指向會失敗並記錄的 stub，calls.log 恆為空）、呼叫 `store.sync`／`kick_uploader`／`recover_pending`／`Drive`、取得 `upload.lock`／`index.lock`／`rate-state.lock`／任何 flock（`fcntl.flock` 以 monkeypatch 守門：任何呼叫即失敗）、`rename`／`unlink`／`truncate`／`utime`／`chmod`／`mkdir`／`write` 任何檔案或目錄、改變任何檔案的內容或 mtime、起子行程（`subprocess.Popen` 守門）。**state 目錄不存在**時也不建立它（回 `entries: []` 與各來源 `missing`）。只用 `open(…,'rb')`、`os.stat`、`os.listdir`／`scandir` 與 `/proc/locks` 的讀取。沿用 PR-A 的 C-8／C-9 守門測試做法。 | 預置各種狀態（有 outbox、有 `.old-`／`.tmp-` 殘留、有 pending、鎖被另一行程持有、`rate-state.json` 損壞）：命令前後對整個 state／cache／outbox 目錄樹做（路徑、型別、大小、mtime_ns、內容雜湊）快照，斷言完全相同；`fcntl.flock`、`os.rename`／`os.replace`／`os.unlink`／`subprocess.Popen` 守門 stub；state 目錄不存在時仍不建立。 |
| C-44 | **資料來源與優先序**（每項讀不到就把該欄設 `null` 或 `unknown`、並在 `sources` 標狀態，**不猜**）：(1) **outbox 目錄**：只讀目錄名，形狀分 `outbox/<ULID>`（`form: outbox`）、`.old-<ULID>`（`set-aside`）、`.tmp-<ULID>`（`partial`），不開啟任何 entry 內容；`staged_at`＝該目錄自身的 mtime（**推論**：最後一次 stage 的時間）。目錄列舉用與 `store.waiting_ulids` **同一個規則**（實作時若它有任何寫入或修復就另寫唯讀版，並以測試守門其結果與它一致）。(2) **`publish-results.jsonl`（#729）**：用 `publish_results.read_new(state, None)` 取全部行，每個 ID 取最後一列：`ts`→`last_attempt_at`、`owner`→`owner`、`result`／`code`→見 (5)。`lost`（讀者回報的世代遺失）→ 該來源標 `unreadable`，不推論。(3) **`outbox-errors.json`（C-49）**：`{"v":1,"entries":{"<ULID>":{"kind":…,"at":<epoch>}}}`；損壞或 `v`≠1 → `invalid`、視為無。(4) **`rate-state.json`**：只經 `backoff`——`lk = store.backoff_for(paths).view(now)`（C-76，一次讀檔）：`sources.rate_state`＝`lk.source`（`ok`／`missing`／`invalid`），`rate_limit` 為 null ⇔ `lk.record` 為 None（12-17 設計補記 3 改寫；原為「只經 `backoff.read_state`」，D-a）。(5) **`last_error.kind` 的唯一來源規則**：最後一列為 `result:"refused"` → `code` 為 `occupied`／`lost`／`stale-base` 對應 `lease-conflict`，`unverified` 對應 `lease-unverified`，`at`＝該列 `ts`；否則取 `outbox-errors.json` 該 ID 的 `kind`／`at`（僅當 `at` 不早於該 ID 最後一列的 `ts`，否則視為舊的，忽略）；都沒有→`last_error: null`（**即使 stage 是 `retry-wait`**，不從 `rate-state.json` 反推 kind，避免同一概念兩處說法）。**12-17 補記（已合 #849，§9-4、§9-5）**：(1) 列舉直接用 `store.outbox_folders`（`waiting_ulids` 的唯讀版，沒另寫）；它也回 `.done-<ULID>`，歸 `set-aside`（值域不變）。(2) `ts` 必須是存在的時刻（形狀 `YYYY-MM-DDTHH:MM:SSZ`、秒 < 60 且 `time.strptime` 接受；`2026-02-30`、秒 60／61 都不算）才進 `last_attempt_at`、才參與 (5) 的新舊比較，否則該欄 null，**`sources.publish_results` 仍是 `ok`**（單列的時刻壞了不算整個來源壞）；秒 60／61 原為已知低（`strptime` 接受、原樣印出），#850 已改成不算時刻（§9-5 (f)）。(3) `at` 必須在 `0 ≤ at ≤ outbox_errors.MAX_AT`（9999-12-31T23:59:59Z）內，否則整檔 `invalid`。 | 表驅動：每個來源「正常／缺／損壞」各一格，斷言對應欄位與 `sources`；`refused`＋`unverified`→`lease-unverified`；`outbox-errors` 的 `at` 早於 publish-results 的最後一列→忽略；`staged_at` 等於目錄 mtime；`read_new` 回 `lost` 時 `sources.publish_results=unreadable` 且不輸出 `last_attempt_at`。 |
| C-45 | **`stage` 判定**（依序，第一個成立者勝；**不得把「無資訊」判成進行中**）：(1) `uploader.lock_holder=="alive"` 且上傳器 owner 與本機 `lease.owner_id()` 不同 → `owner-mismatch`；(2) `lock_holder=="alive"` → `uploading`；(3) 該 ID 最後一列為 `refused` → `lease-refused`；(4) `lock_holder=="none"` 且 `rate_limit` 有效且 `now < write_not_before`（＝`next_retry_at + base`；**12-17 補記**：`write_not_before`＝`view(now).record.writes_at`、`now`＝`snapshot_at` 那一次讀到的時刻，與 C-47 文字行的窗內／窗已過用同一個比較，C-76）→ `retry-wait`，該筆的 `next_retry_at`＝`write_not_before`（RFC3339）；(5) `lock_holder=="none"` → `staged`；(6) 其餘（`lock_holder=="unknown"`，或 `form` 為 `set-aside`／`partial` 且資訊不足）→ `unknown`。說明：`uploading` 的依據是「有人持鎖」，不代表這一筆正在送；`none` 在 `lock_probe` 為 `ok` 時才是「沒有持鎖者」，`unavailable` 時 `lock_holder` 必為 `unknown`（U-D2）。睡眠中的上傳器不持鎖（C-35），所以顯示 `retry-wait` 而不是 `uploading`，這是正確的。**12-17 補記（已合 #849，定案，§9-4）**：(6) 的「資訊不足」讀成「沒有 (1)～(4) 更具體的判定時，`form` 不是 `outbox` 一律 `unknown`」——沒人持鎖時 `.old-`／`.done-`／`.tmp-` 是上一個寫入者沒走完的殘骸，要等下一個持鎖者修復，說 `staged` 會把「待修復」說成「等著送」；所以 (5) 只對 `form` 為 `outbox`。探不到鎖（`lock_holder` 為 `unknown`）而最後一列是 `refused` → 依序 (3) 先成立，是 `lease-refused`（那一列是 `publish-results` 記下的事實，不靠鎖）；其餘探不到鎖的情形才落到 (6) 的 `unknown`。README 與此同一字面（「探不到鎖時持鎖者是 `unknown`，不會冒充 `uploading` 或 `staged`；但最後一筆是租約拒絕時仍是 `lease-refused`」）。持鎖但 owner 讀不到（`uploader_owner` 回 None）→ `uploading`（(1) 要兩邊都有值才比）。 | 逐列表驅動（鎖狀態×最後結果×rate-state×form）每個 stage 至少一格，另加「鎖探測不可用→不得出現 `uploading`／`staged`」「rate-state 無效→不得出現 `retry-wait`」「持鎖者存在且最後一列 `refused`→`uploading`（不是 `lease-refused`）」。 |
| C-46 | **`--json` 輸出**（**12-17 補記**：`v` 的單一來源是 `outbox_status.JSON_VERSION`，capabilities 直接引用它；該常數旁的註解只寫「改名或刪除升 `v`」，以本條的「改名／刪除／改型別」為準，§9-10）：一個 JSON 物件，鍵序固定（如上節範例）、`ensure_ascii=False`、結尾單一換行；時間欄位一律 `YYYY-MM-DDTHH:MM:SSZ`（UTC，秒精度）或 `null`；`entries` 依 ID 字典序；欄位**全部出現**（不省略 `null`）。`v:1`；新增欄位只能加在物件末尾且不改 `v`，改名／刪除／改型別必須升 `v`（PR 說明與測試固定這條）。stdout 只有這個物件；機器行見 C-47。 | 以 `jsonschema` 風格的手寫斷言（欄位集合、型別、列舉值屬於 `STAGES`／`KINDS`）；同一份輸入跑兩次，輸出逐位元相同（除 `snapshot_at`，測試以 `AGORA_NOW` 釘住則整個相同）。 |
| C-47 | **文字輸出與機器行**：文字（預設）每行一個固定形狀：第一行 `outbox: <N> 筆（快照 <snapshot_at>，可能已過期）`；第二行 `上傳器：<alive\|none\|unknown>[ owner=<…>]`；若 `rate_limit` 有效再一行 `限流：下次 <until> 連續 <n> 次`（**12-17 依 C-75／D-g，取代原字面 `<next_retry_at>`**：`<until>`＝寫入計時器 `write_not_before`（與 `Hold.at("write")` 同一規則；不經 `Hold`，C-76）；`--json` 的 `rate_limit.next_retry_at` 仍是讀取計時器，兩者刻意不同；**記錄有效但兩個計時器都已過**（還沒有成功呼叫清檔）時照樣印一行，但改用另一個字面 `限流：窗已過（<until>，連續 <n> 次），下次呼叫即可重試`（PM 12-17：時刻照實印、字面不誤導）；`<until>` 一律是 `utc_stamp(view(now).record.writes_at)`（與 `Hold.at("write")` 同一規則），`now < writes_at` 用「下次」字面、`now ≥ writes_at` 用「窗已過」字面，`now` 是 `snapshot_at` 那一次讀到的時刻，見 C-76、D-g；`--json` 不變；**12-17 補記，§9-7**：「窗已過」只由 `snapshot` 算好的 `Snapshot.window_over`（同一個 `now` 比未取整的 `writes_at`）決定，`render_text(snap: Snapshot)` 不比兩個戳記字串）；之後每筆一行：`agora:<ULID> stage=<…> kind=<…\|-> last_attempt=<…\|-> next_retry=<…\|-> owner=<…\|->`（`-` 代表 null，值不含空白）。**stderr** 恰一行機器行（文字與 `--json` 兩種模式都有）：`agora-outbox-status <N> entries snapshot_at=<RFC3339Z>`，正規式 `^agora-outbox-status \d+ entries snapshot_at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$`。 | 正規式全行比對每種行；`--json` 與文字兩模式 stderr 都恰一行；文字中以空白切欄可還原各鍵值；`AGORA_NOW` 在兩個計時器之間（`rng=0`、base 5）時 `限流：下次` 的時刻＝`utc_stamp(write_not_before)`（改成讀 `next_retry_at` → 該格紅）；`AGORA_NOW` 在 `write_not_before` 之後與恰等於 `write_not_before`、記錄仍有效 → 這一行是「窗已過」字面（全行正規式 `^限流：窗已過（\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ，連續 \d+ 次），下次呼叫即可重試$`）、時刻＝`utc_stamp(write_not_before)`、`--json` 的 `rate_limit` 與窗內同形（省略這一行、丟例外、仍用「下次」字面、或邊界用 `<=` → 該格紅）；`AGORA_NOW = write_not_before − 1` → 「下次」字面。 |
| C-48 | **鎖探測（不取鎖）**：`lock_holder` 的判定只用：`os.stat(<state>/upload.lock)` 取 inode 與 device，讀 `/proc/locks` 全文（可注入 `proc_locks`），在其中找 `FLOCK` 類、鎖定該 `major:minor:inode` 的列：有→`alive`；`/proc/locks` 可讀但沒有→`none`；`upload.lock` 不存在→`none`；`/proc/locks` 讀不了或格式讀不懂→`unknown`（`sources.lock_probe=unavailable`）。**不得**用 `hold_upload_lock`／`uploader_is_running`／任何 `flock` 嘗試（C-43 守門）。`uploader.owner` 只在 `alive` 時用 `background.uploader_owner` 讀（它只 `read_bytes`，已確認不寫）；`none`／`unknown` 時為 `null`。主機環境（容器 pid namespace）下的可見性**未驗**（U-D2）。 | 注入 `proc_locks` 的三種內容（含目標 inode／不含／亂碼）與 `upload.lock` 不存在，斷言 `alive`／`none`／`unknown`；真實鎖：另一行程持 `upload.lock`（`flock`），斷言本機 `/proc/locks` 可見時為 `alive`（若環境看不到則該格標 xfail 並在 PR 說明記錄，不算通過也不算失敗）；斷言探測前後 `upload.lock` 的內容（owner 行）逐位元不變。 |
| C-49 | **`outbox-errors.json` 寫入（唯一的寫入者，在上傳路徑）**：位置 `<state>/outbox-errors.json`，格式 `{"v":1,"entries":{"<ULID>":{"kind":"deadline\|rate-limited\|offline\|other","at":<epoch 秒>}}}`，`tempfile.mkstemp` 同目錄暫存檔（0600）加 `os.replace`，**只在持有 `upload.lock` 時寫**（所有送出者都持有它，`store.hold_upload_lock` 說明），因此不需自己的鎖；讀者無鎖（原子替換）。寫入點：`store.ResultRecorder.flush` 的同一個 `finally` 出口（單一出口，與 #729 同層）——該批結束時，對**仍在 outbox** 的每個 ID：本批若有失敗（`upload_batch` 逐筆或批次層級的 `except StoreError`／`RemoteStop` 登記的 `classify(e)`；`classify` 為 `not-found` 的登記為 `other`）→ 寫該種類與 `at`＝現在；本批沒有失敗登記→保留原記錄不動；已離開 outbox（`sent`）或 `quarantined` 的 ID → 刪除其記錄；因此檔案只含仍在等的 ID。租約拒絕**不**寫入此檔（由 publish-results 的 `refused` 表達，C-44 (5)）。**12-17 補記（已合 #849，§9-1、§9-5）**：寫入點是 `publish_results.ResultRecorder`（`flush` 的 `finally` → `_flush_errors`），格式在葉 `outbox_errors`；「仍在 outbox」＝`outbox/<ULID>` 是資料夾（寫入端只認一般資料夾；讀取端的 `outbox_folders` 另含 `.old-`／`.done-`／`.tmp-`，差異見 §9-5）；「本批有失敗」記的是該批**最後一個**登記的種類，給該批所有仍在等、且不在 `publish.REFUSED` 的 ID；租約拒絕的 ID **不新寫**，但它先前的記錄照「本批沒有失敗登記→保留」留著（讀取端 (5) 先看 `refused` 列，不會說錯）；`store._prepare_updates` 自己吞掉的查看失敗（`look.error` 只說一行、留到下一輪）**不登記**（設計補記 4 審查中-2：完整的登記／不登記清單以 §9-5 (d) 為準——期限與限流一定登記，`offline`／`other` 只在五個登記點登記，`_prepare_updates` 與確認階段另有幾處不登記）。寫入失敗只警告一次、不影響上傳結果（同 #729 的旁路規則）。`deadline`：只有 inline 前景路徑才有；`rate-limited`：C-35 的上傳器路徑。**不新增、不修改 `publish-results.jsonl`**。 | 假 rclone 分別讓上傳以 `offline` 字樣、限流、逾時（inline 小預算）、`other` 失敗：各一格斷言檔案內容（ID 集合與 kind）、權限 0600；成功後該 ID 記錄被刪；租約拒絕不寫；寫入失敗（目錄唯讀）不影響 exit 與 outbox；對 `publish-results.jsonl` 前後逐位元比對不變（對 #729 的契約守門）；`outbox status` 讀到後 `last_error.kind` 與之一致（C-44 (5)）。 |
| C-50 | **退出碼**：產出快照（含 `entries: []`、各來源缺失、各欄 `unknown`）→ **exit 0**；用法錯誤→1（C-42）；未預期的內部錯誤→2、`[agora]` 說明、stdout 空。**不輸出 11／12／13／14**（不碰遠端）。呼叫端須處理 `unknown` 與 `null`：它們代表「這個命令不知道」，不是錯誤也不是「沒事」。 | 各情境斷言 exit 0；注入內部例外→2；斷言任何情境都沒有 11～14。 |
| C-51 | **capabilities**：`cli.outbox_status_command: true`、`capabilities.outbox_status_json_version: 1`（對應 C-46 的 `v`）、`capabilities.outbox_errors_file: "outbox-errors.json"`；遞增 `capabilities.version`（只比較大於舊值）。 | 逐欄斷言；版本「新值＞舊值」。 |
| C-52 | **與 PR-C 的關係（單一事實來源）**：`rate-state.json` 的格式、無效規則只由 `backoff` 的讀檔一處定義（私有 `_load`，`read_state` 就是它的 `.record`；C-27、C-76）；`outbox_status` **不自己解析、不 `stat`、不開該檔**，`sources.rate_state` 與 `rate_limit` 都取自同一次 `Backoff.view(now)` 的 `Lookup`（C-76；12-17 設計補記 3 審查中-3 改寫，原為「經 `read_state`」）。若 C-27 的 `v` 升級，`_load` 對不認得的版本回 `invalid`，`outbox status` 顯示 `rate_limit: null` 與 `sources.rate_state: invalid`，不報錯。（原「PR-C 之前降級實作」一句作廢：PR-C0、C1 已合。） | monkeypatch `backoff.Backoff.view` 回 `Lookup("missing", None)`／`Lookup("invalid", None)`／`Lookup("ok", v)` 三種，斷言 `sources.rate_state` 與 `rate_limit`（null／null／有值）、不報錯；真檔各一格見 C-76 命令層；原始碼掃描：`outbox_status.py` 不含 `rate-state.json` 字面、`STATE_FILE`、`read_state`（只經 `Backoff.view`）。 |

### 測試策略

- 層級：`snapshot` 純函式用 `tmp_path` 預置狀態（outbox 目錄名、`publish-results.jsonl`、`rate-state.json`、`outbox-errors.json`、`upload.lock`），注入 `wall`／`proc_locks`；命令層用 CLI 入口跑子行程，斷言 stdout、stderr 機器行、退出碼，並對整個 state／cache／outbox 目錄樹前後做快照比對（C-43）。真鎖的格用 `multiprocessing` 開一個持鎖行程，結束後只停自己的 pid。
- 替身：`AGORA_RCLONE` 指向「被呼叫即失敗並記錄」的 stub；`fcntl.flock`、`os.rename`、`os.replace`、`os.unlink`、`subprocess.Popen` 守門 stub（只在 `outbox status` 的測試內）。
- 轉紅證據：每條契約至少一個測試對 main 轉紅（命令不存在即紅；C-43 以「若改用 `uploader_is_running`」的改壞驗證轉紅——它會 truncate 鎖檔）。
- 驗收門檻由 PM 定；`/proc/locks` 的跨 namespace 可見性、`staged_at` 的語意為**未驗**／**推論**。

## PR-C0：先擋風暴的最小切分（12-16 複核新增；v3：PM 裁定縮小）

目的：在 PR-C1 之前，先讓「被限流之後，同一個 state 目錄在退避窗內不再打 Drive、不再新起上傳器」成立。**結束碼**（v5，PM 裁定）：沒有限流時逐位元相同；Drive 持續回限流時結束碼不變；**部分限流**（同一命令裡只有某些子命令被限流）時，第一次限流之後的 Drive 呼叫被閘門擋下，結果碼可能與今天不同（C-55 已知差異 (4)：`edit` 3→2、`delete` 0→3）。這是閘門的作用（限流時快速失敗），不是 bug。**既有測試**：除了 C-39 要同步改的 `test_import_session_826.py` 的 `CAPS`（PM 同意），不讓任何既有測試轉紅（v4：不動 `classify`）。capabilities 只加欄位。v1／v2 一度放進來的 C-34、C-56、C-57、C-59 依 PM 裁定（同一張單設計第二次退回，G4 要小）整組移到 C1（本節末列出移動理由與移過去時要補的修正）。

**規則**：退避只由「限流證據」觸發：rclone 失敗結束時，stderr 符合 C-61 的判斷（有 C-23 的限流字樣、沒有排除字樣、**也沒有離線字樣**），才寫 `rate-state.json`（C-30）。逾時（不論有沒有字樣）在 C0 照今天處理，不寫退避（逾時時讀部分 stderr 的 C-56 在 C1）。所以 C0 對「整庫列表逾時」型的事故，要靠 PM 的 P-2：worker 設 `AGORA_RCLONE_LOW_LEVEL_RETRIES`／`AGORA_RCLONE_RETRIES` 讓 rclone 在逾時之前放棄並印出限流錯誤，C0 才看得到。這是 C0 的驗收條件（未驗）。

**關鍵觀察**（推論，讀碼）：閘門在 `Drive._run`，所以就算某個 `except StoreError` 把 `RateLimited` 吞掉、照原路徑繼續，退避窗內後續的 Drive 呼叫都會被擋下、不啟動 rclone。只要保證「限流絕不被讀成『不存在』」（C-53），吞掉後走的都是既有的 fail-safe 路徑（看不到＝下一輪再判斷），結束碼與今天「那一次 rclone 失敗」相同。差別只在**同一命令後半段**：今天第一次失敗之後的呼叫仍會打 Drive、可能成功；C0 下它們被閘門擋、也算失敗（C-55 已知差異 (4)）。

**PR-C0 包含**：
- C-61（`store` 內部的限流判斷，取代 C0 裡的 C-23；`classify` 不動）；C-26（`RateLimited` 是 `StoreError` 的直接子類，欄位照 C-26；在 C0 裡 `classify(RateLimited)` 照今天的規則回 `other`，無害：`classify` 的呼叫點只比對 `offline`／`deadline`／`not-found`，`cli.py` 的 `cmd_show` 與 `_show_remote`、`cache.push`）。
- C-27（含「未來值＝無效」、`consecutive > 10000` 無效）、C-28（含衰減、指數封頂；v4：`succeeded` 先無鎖讀；不含 `read_intent`／`wait_until_allowed`）、C-62（沒有限流時 state 目錄不變）。
- C-29（閘門）、C-30（回報）。**v4：C0 只有單一計時器**：讀、寫都以 `next_retry_at` 為準，`check()` 不分讀寫、不帶 `kind`；`_intent` 與寫入的 `+base` 移到 C1（複審 L1）。窗的上限因此是 `1.5 × cap`＝450 秒。
- C-31（opt-in 重試旗標）：**C0 一律寬鬆**（複審 L4）。壞值在任何呼叫端（前景、背景、`lease`、tui、`sync_child`）都當「未設」，stderr 或 upload.log 留一行 `[agora] AGORA_RCLONE_RETRIES 的值不合法，當作未設`，不 exit；這行**每個行程只印一次**（模組層旗標，在第一次組參數時檢查；複審 L4）。前景嚴格驗證（exit 1）移到 C1，與 C-38 一起。
- C-35 (a)＋C-60：窗內不新起上傳器，結束碼不變（v3 寫明位置，見 C-60）。
- C-54（已在跑的上傳器在窗內結束；v3 刪除佇列遇 `Hold` 就停）。
- C-37、C-53、C-55。**C0 下讀這些契約的方式**：凡原文寫「exit 12」「標記行」「C-33 的對應結果」之處（C-35 (a) 的「exit 3、印 op `upload` 標記行」、C-37 (a) 的「各自 exit 12」），在 C0 一律改成「結束碼與今天相同、沒有新的標記行」；C0 只斷言 calls.log 筆數、狀態檔與 outbox／mirror 的雜湊。C-35 (a) 的結束碼以 C-60 為準；原文的 `check("write")`／`check("read")` 在 C0 一律讀成不分讀寫的 `check()`（單一計時器）。
- C-58（`agora lease` 指令豁免閘門）。
- C-39（部分：`capabilities.version` 加一、`backoff_state_file`、`backoff_scope: "per-state-dir"`、`backoff_env` 只列 `AGORA_BACKOFF_BASE_SECONDS`／`AGORA_BACKOFF_MAX_SECONDS`／`AGORA_RCLONE_RETRIES`／`AGORA_RCLONE_LOW_LEVEL_RETRIES`）、C-41（說明的誠實性）。**三個欄位留在 C0**（sidecar 要靠它們偵測；v5，PM 裁定）。**要同步改的既有測試**（唯一一處，PM 同意）：`tests/unit/test_import_session_826.py::test_c13_capabilities_say_import_session_and_nothing_else_changed` 的 `CAPS` 是全等比對，要加上這三個鍵；`version` 那裡已經只比 `>=`，不用改。其餘比 capabilities 的測試只比 `version` 的下限或個別鍵，不受影響（複審副本實測）。
- `AGORA_BACKOFF_BASE_SECONDS`、`AGORA_BACKOFF_MAX_SECONDS` 同樣一律寬鬆（壞值用預設、留一行）。

| 編號 | 輸入 → 輸出／錯誤 | 轉紅測試點 |
|---|---|---|
| C-53 | **限流絕不等於「不存在」**：`RateLimited.returncode` 一律為 None（rclone 原始 rc 與 stderr 尾只放在 `__cause__`）；`str(err)` 不含 `directory not found`，也不含 rclone 原文。所以 `_look_at` 回 `there=None`（failed），`_folder_state`→`failed`，`really_gone`→False，`sync` 不把任何 ID 標成 cloud-missing，`_rescue_deleted` 不會因它被觸發，`delete_session` 不把它當成「已刪」，`_segments_gone`→False。`_ensure_segmented`、`read_raw_readonly` 會把它重包成普通 `StoreError`（「段下載失敗：…」），這在 C0 是可接受的：重包後仍是「看不到」，不是「不存在」（複審 H1 的讀碼）。 | 表驅動：對上列每個判斷點注入 `RateLimited`（閘門來源與剛被限流兩種），斷言結果是「看不到／下一輪」；calls.log 不增；不鑄新 ULID；把 `returncode` 設回 rclone 原值 3 的改壞要轉紅。 |
| C-54 | **上傳器在窗內結束**（不依賴例外）：`background.run` 在持鎖迴圈裡，每次呼叫 `push_outbox` 之前與之後各問一次 `backoff.check()`；回 `Hold` 就離開持鎖區間（`finally` 照舊放鎖、清 owner），upload.log 寫一行 `[agora] 遠端限流中，到 <RFC3339 UTC> 再試；剩下 <N> 筆留在 outbox`，然後回傳，不睡、不重跑。`process_trash_queue` 開始前問一次，有 `Hold` 就整批跳過；**迴圈中途**任何一個 ULID 的處理之後問到 `Hold`，也立即停止（v3，複審 L7），其餘留在佇列、不逐筆 warn。結束碼：`run` 的回傳值不變（今天就是 0）。 | 假 rclone 對上傳持續限流（沿用 `FAKE_RCLONE_FAIL`＋`FAKE_RCLONE_FAIL_MESSAGE` 注入 429 字樣）：上傳器結束、outbox 不變、upload.log 的 outbox 路徑恰一行該訊息；刪除佇列 3 筆、第一筆的 purge 被限流 → 其餘 2 筆沒有 warn、仍在佇列；`upload.lock` 可被另一行程立即取得；`AGORA_NOW` 推進到窗後再 kick：起上傳器並清空 outbox。 |
| C-55 | **C0 的吞掉是安全的**：退避窗內，對一個含更新、新 session 與刪除佇列的 outbox 執行 `upload_batch`／`push`：calls.log 增加 0、outbox 與 mirror 的雜湊不變、不鑄新 ULID、不刪任何東西、結束碼與「假 rclone 對同一批回普通失敗」時相同。**已知差異（C1 修）**：(1) 受管 session 的租約查看被限流時，可能記成 `refused`／`unverified`（今天的離線語意），而不是 C-40 要求的 `waiting`，sidecar 依 #826 M-2 把 `unverified` 當「等重試」；(2) 一般 `import` 更新既有 session、而 mirror 沒有舊 raw 時，窗內照今天 fail-open（照寫、印「沒做『變少不覆蓋』比對就更新」），C1 的 C-59 修；(3) 結束碼不變，但 `agora-remote-offline … rc=` 這行在窗內會不同（複審 L3）：閘門丟的 `RateLimited` 沒有 `returncode`，`import --session` 經 `session_writeback._offline` 印成 `rc=-1`（今天是 `rc=1`），經 `read_raw_readonly` 重包的那一路整行不印；`cache.push` 同型。sidecar 依 #826 設計以結束碼分類、不讀 `rc=` 的值（#826 §8 M-2／N-9；MLP 端未驗）。另外，**被限流時**會建 state 目錄並寫 `rate-state.json`（還有 `rate-state.lock`），這是 PR-B C-6「失敗不改 state」與 C-9「唯讀」的新例外（複審 L6）；C0 的測試凡斷言「state 雜湊不變」，限流情境要排除這兩個檔。(4) **部分限流下同命令後半段被擋**（v5，複審 N1，PM 接受）：同一命令內第一次限流寫下窗之後，後面本來會成功的 Drive 呼叫（下載 raw 段、`purge` 等）也被閘門擋下。複審實測（`FAKE_RCLONE_FAIL=lsjson`＋429 字樣，只有列表被限流）：`edit` 從 3（編輯已存、進 outbox）變成 **2**（編輯被拒、outbox 沒有東西，stdout 空），`delete` 從 0 變成 **3**（本機已刪、遠端待確認）；其餘 8 條命令相同。方向安全：沒有資料遺失、不鑄新 ULID，只是少做、晚做。`import`／`continue`／`fork` 等其他多呼叫命令預期同型（未逐一驗）。 | 預置 `rate-state.json`（窗在未來）後跑上列情境，逐項斷言（state 雜湊排除 `rate-state.*`）。(4) 的測試點：不預置狀態檔，`FAKE_RCLONE_FAIL=lsjson`、`FAKE_RCLONE_FAIL_MESSAGE="googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"`：`agora edit session <id> --add-tag t` → exit 2、stdout 空、outbox 沒有該筆、calls.log 只有第一個 `lsjson`；`agora delete session <id> --yes` → exit 3、本機已刪、calls.log 只有第一個 `lsjson`（兩格都斷言新的結果碼，是 C0 的行為改變，PM 同意）。改壞「把閘門移到 `folder_id()` 之後」要轉紅：這個測試**必須從沒有 `folders` 設定的乾淨 config 開始**，`folder_id()` 才會真的發 `mkdir`／`lsjson`。 |
| C-58 | **`agora lease` 指令不受閘門擋**：`lease_cli` 建的 `Drive` 帶 `bypass_backoff=True`，`acquire`／`renew`／`release`／`inspect` 照常打 Drive，仍照 C-30 回報限流，好讓其他呼叫退避。理由：窗的上限約 `1.5 ×`（寫入方的 cap），預設 450 秒（v4：C0 只有單一計時器），而租約 TTL 最短 600 秒、續約間隔 180 秒（`docs/design-notes/695-cross-machine-lease.md` R-4，`D+W+Q < 330`）。上傳器裡的租約閘門（`lease.gate`，用上傳器自己的 Drive）**不**豁免。**副作用**（複審 L5）：租約指令若持續被限流，每次都會延長窗，所以窗的上界是「**自最後一次被觀察到的限流起**」約 450 秒，不是自第一次起。**同一個指令內的多次失敗算同一波**（v4，複審 L7）：豁免的 Drive 回報 `failed()` 時，`started_at` 一律用該 `Drive` 實例的建立時刻，所以 `agora lease inspect` 一次查 5 個 id 都被限流，`consecutive` 只加 1（C-28 的 `last_at ≥ started_at`），不會把一次短暫限流放大成約 100 秒的窗。 | 預置窗在未來：`agora lease renew` 照常打 Drive（calls.log 增加）；同一時間 `agora show`（非 local-only）被擋；`lease renew` 遇到限流字樣 → `rate-state.json` 被延後；`lease inspect` 一次 5 個 id 全被限流 → `consecutive` 為 1；`upload_batch` 的租約查看仍被擋。 |
| C-60 | **窗內存檔的結束碼不變**（複審 L3 寫明位置）：`background.start`（非 inline）的閘門放在既有順序的 **`_owner_differs`→`OWNER_MISMATCH` 判斷之後、`subprocess.Popen` 之前**；所以窗內「別的 owner 的上傳器在跑」照舊回 `OWNER_MISMATCH`（#728 的 exit 7 與標記行不變）。閘門回 `Hold` → 不起行程，回新常數 `RATE_LIMITED`，並由 `start` 自己在 stderr 印一行 `[agora] 遠端限流中，這筆留在 outbox，到 <RFC3339 UTC> 之後的下一個指令會送`（時刻取自這次 `check` 的 `Hold`；同一行程只印一次，多個 id 的 `import` 不重複）。`cli._uploaded` 把 `RATE_LIMITED` 當成 `STARTED`，回 True，`_emit` 照舊回 0。今天非 inline 時同樣回 `STARTED`、結束碼 0（上傳失敗只在背景發生），所以結束碼與今天相同。inline（`AGORA_UPLOAD=inline`）不經這條（`start` 直接在前景跑 `run`），照今天：上傳沒送完 → exit 3。 | 預置窗：`import`／`edit`／`continue` 寫回（非 inline）→ exit 0、stdout 有 id、outbox 有該筆、stderr 恰一行限流說明（兩個 id 的 `import` 也只一行）、`Popen` 未被呼叫；窗內＋另一 owner 的上傳器持鎖 → 照舊 `OWNER_MISMATCH`、exit 7；inline → exit 3。改壞：拿掉 `_uploaded` 的 `RATE_LIMITED` 分支 → exit 3 轉紅；把閘門移到 `_owner_differs` 之前 → exit 7 那格轉紅。 |
| C-61 | **C0 的限流判斷不動 `classify`**（v4，複審 M1、M2）：`store` 內部新增 `_rate_limited(returncode, stderr_tail) -> bool`，只給 `Drive._run` 用：rc≠0，且 stderr 尾（不分大小寫）**不含** `OFFLINE_WORDS` 任一字樣、**不含** C-23 的排除字樣（`storagequotaexceeded`、`downloadquotaexceeded`、`dailylimitexceeded`），**含** C-23 的限流字樣任一（`ratelimitexceeded`、`rate_limit_exceeded`、`rate limit exceeded`、`too many requests`、`error 429`、`http 429`、`status code 429`、`quota exceeded for quota metric`）→ True。rc=3 或含 `directory not found` → False（not-found 優先）。True 時 `_run` 記錄並丟 `RateLimited`；False 時照今天丟 `StoreError`。`classify` 與它的 `OFFLINE_WORDS` 不改：既有 `test_c11_classify_table` 的四列（限流字樣歸 `other`）照舊綠，混合字樣（離線＋限流）照舊歸 `offline`，`show`／`show --remote` 照舊回 13。`classify` 的第五個值（`rate-limited`）與「限流先於離線」的順序是否採用，留到 C1 的 C-23 再定（屆時要同時改那四列測試，需 PM 同意）。 | 表驅動：每個限流字樣一列 → True；排除字樣並存 → False；**離線字樣並存 → False**（混合字樣不觸發退避，`show --remote` 照舊 exit 13 並印 `agora-remote-offline`）；rc=3 → False；含 md5 或 ID 中出現 `429` 的訊息 → False；既有 `test_deadline_744.py::test_c11_classify_table` 不改即綠。 |
| C-62 | **沒有限流時 state 目錄不變**（v4，複審 M3）：`succeeded(started_at)` 先**無鎖**讀（C-27 的讀法）；沒有有效記錄、或 `started_at < next_retry_at`、或 `last_at ≥ started_at` → 直接回，**不建 state 目錄、不建 `rate-state.lock`、不取鎖**。只有確定要刪時才取鎖、在鎖內重讀並再比一次條件才 `unlink`（C-28）。`rate-state.lock` 與 state 目錄只在 `failed()` 要寫、或確定要刪時才會被建。 | 沒有任何限流的情境：`show --remote`、`sync`、上傳各成功一次，前後 state 目錄逐檔雜湊不變（沿用 `test_show_remote_744.py::test_c9_reads_only_never_writes_the_machine` 與 `test_sync_deadline_744.py` 的 C-6 兩格，皆不改即綠）；改壞「`succeeded` 先取鎖再讀」→ 這三格轉紅（複審副本已實測）。 |

**PR-C0 合了 main 不會更糟**（v3）：
1. **沒有限流時與今天相同**：沒有狀態檔就不擋；C-31 預設不傳旗標，argv 逐位元相同；成功的呼叫不碰 state 目錄（C-62）。**既有測試不改即綠，唯一例外是 C-39 要同步改的 `CAPS`**（PM 同意）：C0 不動 `classify`（C-61），也沒有任何改變同步節流或訊息的項目；複審副本的轉紅（`test_c11_classify_table` 四列、M3 三格）都已由 C-61、C-62 排除。
2. **Drive 持續回限流時，結束碼不變**（v5 限定）：`RateLimited` 是 `StoreError`，走同一條路徑；離線與限流字樣並存時照今天歸離線（C-61）；窗內存檔照舊回 0（C-60）；`OWNER_MISMATCH` 照舊 7；inline 照舊 3。C0 不引入 exit 12。**部分限流時結果碼可能不同**（C-55 (4)），PM 已接受。
3. **退避窗內**：碰 Drive 的動作快速失敗、零 API 呼叫，上傳器不新起；今天則是照打、照樣被限流，每次最長卡 300 秒。`agora lease` 指令不受擋（C-58）。**但窗內「一般 `import` 讀不到舊 raw 而 fail-open」的機率比今天高**：今天要 Drive 真的失敗才會發生，窗內是一定讀不到（mirror 沒有舊 raw 時）；結束碼不變，C1 的 C-59 才補（複審 L5 (c)）。
4. **風險有界**：
   - 誤判字樣最多擋「自最後一次被觀察到的限流起」約 450 秒；
   - 未來值、損壞、讀不到、`consecutive` 過大的記錄都不擋，刪檔即重設；
   - 前景與背景的 `cap` 不同時，同一筆記錄可能對一方有效、對另一方無效（複審 L6）；無害，偏向不擋；
   - 已知差異見 C-55。
5. **對 12-16 事故的實效**：只在限流證據浮出時成立（P-2 設定後取樣驗證，未驗）。同機重複整庫列表的單飛（C-57）不在 C0。

**移到 C1 的項目與移過去時要補的修正**（PM 12-16 裁定）：
- **C-34**（`sync` 被限流時的新訊息）：要保持 `OFFLINE_NOTE` 前綴（例如「連不上 Drive（遠端限流中，下次 …）」），或讓 `sync_child` 改以 `index.offline_error` 判斷；不然 tui 會把限流後的退回本機索引顯示成同步完成（複審 M2）。補測試「限流 → `sync_child` 的 `offline` 為 true」。
- **C-56**（逾時時讀部分 stderr）：照 v2 的寫法，加上期限優先序；機制已由審查探針證實可行。
- **C-57**（整庫列表的同機單飛，嘗試戳），要補四件事（複審 H2、M1）：
  - (a) 寫戳前先建目錄，寫戳失敗只當「沒寫成」，不得讓 `sync` 失敗；
  - (b) `last-sync` 缺檔或讀不到一律 due、不看嘗試戳，維持 `rm last-sync` 能強制同步（`docs/acceptance.md` 多處依賴）；代價是「從未成功過」的冷機器沒有單飛，接受；
  - (c) PR-B C-6 的「失敗不留痕」新增嘗試戳這個例外，列出要改的既有測試（複審列的 9 個）並請 PM 同意；
  - (d) 因嘗試戳提早 return 時仍要呼叫 `kick_uploader`（純本機，窗內由 C-35 (a) 擋住）。
- **C-59**（`_import_one` 不 fail-open，連同 P-5 的結果碼改變）：限流必須先從 `_ensure_segmented`、`_segments_gone`（以及會走到的 `_fresh_raw`）穿出，`except store.RateLimited` 才接得到（複審 H1，副本實測一行即綠）；契約測試要走真實路徑（`Drive.download_segments` 或閘門層丟限流），不能只 monkeypatch `fetch_raw`。
- 前景嚴格驗證 `AGORA_RCLONE_*` 與 `AGORA_BACKOFF_*`（C-31 的 exit 1、C-38）。
- **C-23**（`classify` 加 `rate-limited`、判定順序）：要同時改 `test_c11_classify_table` 的四列，並決定混合字樣歸哪一類（若改成限流先於離線，`show --remote` 的 13→12 要列入 C1 的行為改變）；需 PM 同意改測試。
- **讀寫計時器**：`_intent` 與寫入的 `+base`（v4 從 C0 移出），以及兩個計時器分開（M4）。
- **C1 的結束碼延續 C-60**（複審 L2）：窗內非 inline 的存檔**仍回 0**；C1 只多印 op `upload` 的 `agora-rate-limited` 標記行。C-33 (U) 與 C-35 (a) 原文的「exit 3」以此為準改寫，不在 C1 重演 0→3。
- `upload_batch` 入口先問閘門（L2）、`_confirm_missing` 提早結束（L3）、抖動形狀（L5）、`cache.push` 的訊息（L9）。
- C-24 改以「會因遠端失敗而繼續寫入或繼續打 Drive 的 except」為單位、以 AST 盤點（`_import_one`、`_ensure_segmented` 都在清單）。

移到 C1 的三條契約，原文保留如下（v2 的寫法；實作時照上列修正補齊，C-57 的 (a)～(d) 與 C-59 的穿出點優先於下表的字面）：

| 編號 | 輸入 → 輸出／錯誤 | 轉紅測試點 |
|---|---|---|
| C-56 | **逾時時的限流字樣**：每次呼叫的上限（#777）到期、rclone 被收掉時，讀 `TimeoutExpired.stderr`（審查探針 p1 已證明現有 `_communicate` 在逾時時會帶著部分 stderr）：含 C-23 字樣 → `backoff.failed` 記錄；沒有 → 不寫狀態。**之後丟什麼照期限的優先序**（v2，審查 L7）：若這次的上限就是命令的期限（`deadline_is_limit`），照 PR-B 丟 `DeadlineExceeded`（但限流記錄照寫，證據不丟）；否則有字樣丟 `RateLimited`、沒字樣照今天丟 `StoreError("…超過 N 秒沒有回應")`。**未驗**：rclone 在預設 log level 下，pacer 重試期間是否印出限流字樣；不印的話要靠 C-31 的重試上限讓 rclone 先放棄並印出錯誤（PM 的 P-2）。 | `FAKE_RCLONE_FAIL_MESSAGE` 的字樣＋假 rclone 的既有卡住控制（先印到 stderr 再卡住，若無此控制則新增 `FAKE_RCLONE_RATE_LIMIT_THEN_HANG=1`）＋小的呼叫上限：丟 `RateLimited`、狀態檔出現；只卡住不印字：丟 `StoreError`、狀態檔不出現；上限是期限時：丟 `DeadlineExceeded`、狀態檔出現。 |
| C-57 | **整庫列表的同機單飛**（v2，審查 H3）：節流的 `store.sync`（`throttle=True`）在呼叫 `drive.list_sessions()` **之前**，原子寫 `<state>/last-sync-attempt`（內容是牆鐘秒數，與 `last-sync` 同格式）。`sync_due()` 改成「`last-sync` 與 `last-sync-attempt` 兩者都距今 ≥ `SYNC_THROTTLE_S`（缺檔、讀不到、非數字＝很久以前）才為 True」；`last-sync-attempt` 在未來超過 60 秒＝無效（忽略，同 H2 的規則）。結果：列表在途、失敗或逾時時，同一 state 目錄的其他節流同步在 300 秒內都改用本機索引，不再重發整庫列表。**不變**：`sync_age`／#611 的陳舊度只看 `last-sync`（成功的那次），所以 `search --no-sync` 等的「索引多舊」照實報；非節流的同步（`throttle=False`：本機缺 ID 時的第二次同步、strict）不看這枚戳。 | 兩個行程：A 的整庫列表被假 rclone 卡住（在途）時，B 起一個會節流同步的命令 → B 的 calls.log 沒有第二次 `lsjson -R`、B 退回本機索引；A 的列表失敗後 100 秒（`AGORA_NOW`）內再跑命令 → 沒有新的 `lsjson -R`；300 秒後 → 有。`last-sync-attempt` 設在未來 3 天 → `sync_due()` 為 True（不被永久擋住）。`search --no-sync` 的陳舊度在列表失敗後仍以上次成功計。改壞：戳改成在列表之後才寫 → 第一格轉紅。 |
| C-59 | **`cli._import_one` 不 fail-open**（v2，審查 M2）：比對「變少不覆蓋」時讀舊 raw，遇 `RateLimited` → 照原樣丟出（`except store.RateLimited: raise` 放在 `except (store.StoreError, AgentError)` 之前）；`cmd_import` 的逐筆處理把該 id 記為失敗（exit 2）、其餘 id 照常。理由：閘門使「讀不到舊 raw」在窗內必定發生，fail-open 會在整個窗內失去「不用較少內容覆蓋」的保護。舊 raw 在 mirror 有完整快取時不會碰 Drive，所以只影響「更新既有 session、而本機沒有舊 raw」的 import。 | 預置窗＋mirror 沒有舊 raw：一般 `import` 更新既有 session → exit 2、該 session 的 mirror／outbox 不變、stderr 沒有「沒做『變少不覆蓋』比對就更新」；mirror 有舊 raw → 照常更新、exit 0。 |

## PR 切分與「只合這一步 main 會不會更糟」

三個 PR（12-16 複核：原 PR-C 拆成 C0、C1），依序合併：PR-C0 → PR-C1 → PR-D。

| PR | 內容 | 完成判準 | 依賴 | 只合到這裡 main 會更糟嗎 |
|---|---|---|---|---|
| **PR-C0**（12-16 新增，先做；v3 縮小、v4、v5） | 見上節「PR-C0」：C-61（取代 C0 裡的 C-23；`classify` 不動）、C-26～C-28、C-29（單一計時器）、C-30、C-31（寬鬆、每行程一行）、C-35 (a)、C-37、C-39（部分）、C-41、C-53～C-55、C-58、C-60、C-62、假 rclone 控制（沿用 `FAKE_RCLONE_FAIL*`）。 | 上列契約的測試綠；**既有測試不改即綠**（含 `test_c11_classify_table` 與 PR-B C-6／C-9 的 state 雜湊三格），唯一例外是 C-39 同步改 `test_import_session_826.py` 的 `CAPS`（PM 同意）；C-31 argv 逐位元相同；P-2 設定後取一次真樣本（未驗項的驗收）。 | PR-B（已合併） | **不會更糟**：沒有限流時逐位元相同；Drive 持續限流時結束碼不變；部分限流時同命令後半段被閘門擋、結果碼可能不同（C-55 (4)，PM 接受）；既有測試只改 `CAPS` 一處（見 PR-C0 一節）。 |
| **PR-C1**（**12-17 起由文末「PR-C1／PR-D 重新核對」一節的 C1a～C1e 取代本列**；原 PR-C 的其餘部分，加上 v3 從 C0 移回的 C-34、C-56、C-57、C-59 及其修正） | （PR-C0 已做的項目除外）`backoff.py` 的其餘（`read_intent`、`wait_until_allowed`）、`RemoteStop` 基底與逐點 `except` 改寫（C-24）、`remote_exit.py`／`show_remote.py` 與 PR-B 結構債整理（C-25）、`classify` 與 `Drive._run` 閘門／回報（C-23、C-26～C-30）、rclone 重試旗標（C-31，opt-in）、exit 12 與標記行（C-32）、各命令對映（C-33、C-34）、上傳器（C-35）、讀取優先（C-36）、風暴保護（C-37）、環境變數（C-38）、capabilities 與說明（C-39、C-41）、租約安全（C-40）、假 rclone 控制。內部順序（仍是一個 PR）：①C-25 結構整理（行為不變、PR-B 測試全綠）②C-24 `RemoteStop` 與逐點表③C-23／C-26～C-30 辨識與狀態④C-32～C-34 輸出與對映⑤C-35～C-37 上傳器與讀取優先⑥C-31、C-38、C-39、C-41。 | 全部 C-23～C-41 的測試綠；PR-B 既有測試不改即綠（C-25 證據）；C-24 逐點表與改壞驗證綠；`rate-state.json` 對損壞／缺失不擋（C-27）；去私化；真樣本取得時更新字樣表，取不到的標未驗。 | PR-B（已合併） | **不會更糟，但有要明講的行為改變**：(1) 限流從 exit 2 變 exit 12（以 capabilities 宣告；以「非零」判失敗的呼叫端不受影響，依 exit 2 精確判斷者須改認 12）；(2) 預設 `search` 在限流時不再印「連不上 Drive」，改印限流說明（exit 0 不變）；(3) C-31 為 opt-in：預設不傳 rclone 重試旗標，沒有限流時行為與現況完全相同（已知限制：預設下 rclone 內部重試用掉預算時限流呈現為 exit 11，由 `Deadline` 保證有界）；(4) 退避窗內（最長約 `1.5 × cap`，預設 450 秒）所有碰 Drive 的命令快速失敗（今天是照打、照樣被限流）。**風險**：退避狀態誤判擋住工作→C-27 的「無效即不擋」「截斷」與「刪檔重設」處理；`except` 改寫漏一處→C-24 的逐點表與改壞驗證處理。**若審查認為過大**：可在 PM 同意下把步驟①（C-25，行為不變）拆成前置 PR；本文依指示仍規劃為單一 PR。 |
| **PR-D** | `outbox_status.py`、`agora outbox status` 早分派、C-49 的 `outbox-errors.json` 寫入、capabilities、使用說明。 | 全部 C-42～C-52 的測試綠；C-43 前後快照比對綠；`publish-results.jsonl` 逐位元不變（C-49）；`/proc/locks` 實測結果記在 PR 說明。 | **實作可與 PR-C 並行**（只共用 C-27 的 `read_state` 介面與 C-26 的 `Hold` 型別，兩者已在本文定案；PR-D 先以 `read_state` 回 None 的降級實作〔**已作廢**：見 C-52、C-76；PR-D 已在 C1、C1d-2 之後合併，#849〕）；**合併在 PR-C 之後**，因為 C-49 與 PR-C 改同一批 `upload_batch` 的 `except`，先合 PR-C 可避免衝突與 `RemoteStop` 對應的 kind 判斷重做 | **不會更糟**：新命令純讀；唯一寫入是 C-49 的旁路檔（失敗不影響上傳、只警告一次、`upload.lock` 內寫），並有守門測試。呼叫端須處理 `unknown`／`null`。若 PR-D 單獨合在 PR-C 之前：`rate_limit` 為 `null`、`retry-wait` 不會出現，其餘照常（降級，不錯）。 |

## PR-C1／PR-D 重新核對（12-17，對已合併的 C0：main fc68513e）

本節由架構師 arch-91 以新眼睛對照**已合併的 C0 實作**（PR #838）重寫 C1／PR-D 的部分。**本節優先於**前面各節與 C1／PR-D 有關的字面（含「移到 C1 的項目」一段、PR 切分表的 PR-C1 列）；前面沒被本節改到的契約照原文。依據：`src/agora/backoff.py`、`store.py`（`RateLimited`、`_rate_limited`、`Drive._run`、`backoff_for`／`rate_hold`）、`background.py`（`_stop_if_limited`、`start`）、`cli._uploaded`、`lease_cli.main`；C0 審查紀錄 `REVIEW-744-impl.md`（下稱 R1）、`REVIEW-744-impl-2.md`（R2）、`REVIEW-744-838c.md`、`ARCH-744-impl-struct.md`（S）。例外攔截的 AST 盤點腳本與輸出在團隊目錄 `probe-744-c1/except_ast.py`、`except_ast_fc68513e.txt`。

### 1. 已合 C0 與本文的落差（更正）

| 編號 | 本文原寫 | 已合實作（確定，讀碼） | 處理 |
|---|---|---|---|
| K-1 | C-27「`next_retry_at` 大於 `現在 + 1.5 × cap` → 無效」；C0 節「窗的上限 450 秒」 | `_valid` 用固定的 `HARD_MAX_WINDOW_S = 1.5 × MAX_CAP`（129600 秒），不看讀取方的 cap（R1 W1 的修正，R2 釘值） | C-27 字面已改（R2 D-1）。**窗本身**仍 ≤ `1.5 ×`（寫入方的 cap），預設 450 秒；「450 秒」的字樣都是指預設寫入方。邊界不加餘裕（R2 N-1 不改，見 §7 末） |
| K-2 | C-26：`str(err)` 是 `[agora]` 單行 | `RateLimited.__init__`：`遠端限流中，<RFC3339Z> 之後再試`，沒有 `[agora]`（呼叫端自己加） | 接受（S #1）；C-26 改讀成「單行、含時刻、不含 rclone 原文、不含 `[agora]`」 |
| K-3 | C-27 格式含 `last_kind` | 沒寫這欄；`read_state` 不要求 | C1 **不加** `last_kind`（沒有讀者）；改加 `write_not_before`（C-71） |
| K-4 | `Backoff(..., config, *, wall, rng, sleeper)`、`check(kind)`、`config_from_env(*, strict)`、`wait_until_allowed`、`read_intent`、`reads_pending` | `Backoff(state_dir, scope, config=None, *, wall, rng)`，`scope`／`config` 可為值或 callable（延遲取值）；`check()` 無 `kind`；`config_from_env()` 一律寬鬆；沒有 `sleeper`、`wait_until_allowed`、`read_intent` | C1d 補 `kind`、`read_intent`、`reads_pending`、嚴格驗證（C-38）；`wait_until_allowed` 與 `sleeper` 不做（P-C1-2） |
| K-5 | `RemoteStop` 為共同基底 | `RateLimited(StoreError)` 直接子類；沒有 `RemoteStop` | C1b 加 `RemoteStop`，`DeadlineExceeded`／`RateLimited` 改掛其下（行為不變） |
| K-6 | C-24「47 處 `except DeadlineExceeded` 一律改 `except RemoteStop`」 | 47 處＝**29 處純穿出**（`except DeadlineExceeded: raise`）＋**18 處有自己的處理**（回 DEADLINE、轉 unverified、退回本機索引、記錄欄位等） | 29 處機械替換；18 處逐點定（C-70）。「一律」不成立：例如 `lease._look` 改成 `RemoteStop` 就會把限流轉成 `unverified`，正好違反 C-40 |
| K-7 | C-32 的 op 集合 | `cli._default_deadline_op` 已有 `push`（`agora-deadline push …`） | C-32 的 op 集合與正規式補 `push` |
| K-8 | 背景用 `check("write")` | `store.rate_hold(paths)`（單一計時器）用在 `background.start`、`run`、`process_trash_queue` | C1d 改 `rate_hold(paths, kind="write")` |
| K-9 | C-31 壞值前景 exit 1 | 一律寬鬆，每個行程一行（`backoff._warned`） | C1d 依 C-38 改前景嚴格（P-C1-6） |
| K-10 | — | `Drive.__init__` 一律 `created_at = now()`：壞的 `AGORA_NOW` 在建 `Drive` 時就丟 `ValueError`（S #6） | C-66 |
| K-11 | — | 分類讀 `err.strip()[-300:]`，`parse_hint` 讀整份 stderr、取最早的一個（R1 L-1） | C-67 |
| K-12 | — | `tests/perf/measure_lease_r4.py` 收尾刪自己隔離 state 的 `rate-state.json`（繞過 C-37 一次，PM 裁定 (a)） | C1 不動。`agora lease` 今天遇到限流是 **exit 8＋`agora-lease-unverified`**（`lease.inspect`／`change` 把 `StoreError` 轉 unknown／unverified，`lease_cli` 回 8；本設計 v1 誤寫成 2，審查 H3 更正），C1 維持不變（C-74）；C1c 仍要連 `tests/unit/test_measure_lease_r4.py` 一起跑 |

### 2. C1 的模組切割（增量；12-17 依審查 rev-70 定案）

- **新增 `src/agora/remote_words.py`**（葉，只依賴標準庫；R1 M-1）：rclone 呼叫的純分類。字樣表 `OFFLINE_WORDS`、`RATE_WORDS`、`NOT_RATE_WORDS` 的**唯一定義**、`TAIL_CHARS`、`offline(returncode, text, words) -> bool`、`rate_limited(returncode, tail, *, offline_words) -> bool`、`intent(args) -> "read" | "write"`（C-29 的表，C1d）。`store` 以同名保留 `OFFLINE_WORDS`、`RATE_WORDS`、`NOT_RATE_WORDS` 三個模組屬性（等於 `remote_words` 的值）；**`store.classify` 與 `store._rate_limited` 在呼叫時讀 `store.OFFLINE_WORDS` 並當參數傳入**（不在 import 時綁定），所以 `tests/unit/test_push_stderr_792.py` 的 `monkeypatch.setattr(store, "OFFLINE_WORDS", …)` 照舊生效（審查 H1，PM 裁定；副本驗證見 C-69）。**不做**：不認識 `StoreError`、不決定退避。
- **新增 `src/agora/exit_codes.py`**（葉，只依賴標準庫）：全部 `EXIT_*`（1～14，連同各自的註解）。`cli` 以同名再匯出（既有 `cli.EXIT_*` 的讀者不變）；`session_writeback` 刪掉自己的複本改 import 這裡（釘兩邊一致的既有測試照舊綠）；`remote_exit`、`show_remote`、`lease_cli` 也從這裡取。理由（審查 M5-2）：`EXIT_INPUT`、`EXIT_LOCKED` 等不是遠端的事，不該住在「`RemoteStop` → 結束碼」的模組裡。
- **新增 `src/agora/remote_exit.py`**（依賴 `store`、`backoff`、`exit_codes`）：只管 `RemoteStop` 的標記行與結束碼：`marker`、`exit_code`、`emit`、`reset`。C1c 起 `emit` 對 `RateLimited` 帶行程內去重（C-73；期限不去重）；`cli._main` 與 `lease_cli.main` 開頭呼叫 `reset()`（同一行程跑多次 `main` 的測試靠它）。
- **新增 `src/agora/show_remote.py`**（依賴 `store`、`header`、`deadline`、`errors`、`exit_codes`、`remote_exit`；**不 import `cli`**）：`cmd_show_remote`、`_show_remote`，以及從 `cli` 搬來、改成公開名的 `local_outbox_state(paths, ulid)`（`cli` 的 `--local-only` 狀態行改從這裡 import；`cli → show_remote` 是允許的方向）。`cli._remote_deadline` 的本體搬到 `deadline.remote_from_env()`（葉模組加一個函式），`cli._remote_deadline` 留作一行轉呼叫，`show_remote` 直接呼叫 `deadline.remote_from_env()`（審查 M5-1）。
- **新增 `src/agora/inflight.py`**（葉，只依賴標準庫）：`hold(state_dir: Path) -> ContextManager[Literal["held", "busy", "absent"]]`：以 `O_RDONLY | O_DIRECTORY` 開 state 目錄、`flock(LOCK_EX | LOCK_NB)`；目錄不存在或開不起來（`OSError`）→ `"absent"`（不擋同步）；被別人持有 → `"busy"`；取得 → `"held"`，離開時關 fd 放鎖。C-57 v3 的鎖只住這裡（審查 M5-4）。
- **`backoff.py`**（仍是葉）：加記錄欄位 `cap`（C-63）與 `write_not_before`（C-71）、`kind`、`utc_stamp`（C-68）、`read_intent`／`reads_pending`（C-36）、純函式 `parse_config(environ) -> (BackoffConfig, list[str])`（嚴格與寬鬆兩個包裝都用它；PR-D 用它而不印字）。**12-17 依 C1d 實作補記**（C1d 結構審查 L-1、L-3）：前景的嚴格入口是 `validate_env(environ=None) -> None`（`ValueError` 一次指名所有壞變數；`cli._prepare_deadlines`／`cmd_migrate` 與 `show_remote` 呼叫）；`config_from_env(*, strict=False)` 的 `strict` 只留作相容、沒有正式呼叫者（之後可刪）；`background_warning(environ=None) -> str | None` 是分離的上傳器寫進 upload.log 的那一行；`Backoff.touch_intent()` 是 C-36「每次讀取 `os.utime`」的落點；`failed(*, started_at, hint_seconds, kind="read")` 的預設 `read` 回「窗本身」，正式呼叫點（`store.Drive._run`）都明傳 `kind`；`check` 的預設仍是 `write`。`Hold.write_not_before` 可為 None，只出現在直接建 `Hold` 的測試（正式碼一律填值），讀法同 `StateView.writes_at`（None＝`next_retry_at`）。C1d-2 加 `Hold.kind`／`Hold.until`（C-75）。
- **`store.py`**：`RemoteStop`；`classify` 依型別回 `rate-limited`（C-23 v2）；`Drive._run` 用 `check(remote_words.intent(args))`。**`sync` 的拆法**（審查 M5-5，C1e 做）：公開的 `sync(...)` 簽名不變，變成薄包裝——讀 `Index`、`index_pending`、節流判斷、節流的同步進 `inflight.hold(paths.state)`（`"busy"` 就說一行、回本機索引），然後呼叫 `_sync_round(paths, drive, index, *, kick, strict, strict_missing, say, deadline) -> Index`；`_sync_round` 是今天 `sync` 從 `drive = drive or Drive(paths)` 起到結尾的本體，**原樣搬移**，只有 C1b／C1c 的 `except` 改動。C1c 在包裝裡加 C-34 v2 的 `except RateLimited` 退回。**淨行數約束**（審查 M5-4）：每個 C1 PR 的說明列 `store.py` 的 `git diff --numstat` 淨行數；上限 C1a ≤ 0、C1e ≤ +30、C1b ≤ +25、C1c ≤ +60、C1d ≤ +15（C1 合計 ≤ +130）；超過要在 PR 說明逐項寫理由，經架構師結構審查同意。新的字樣表、格式化、設定解析、鎖輔助一律不進 `store.py`（D-744-2）。
- **`background.py`**：`rate_hold(paths, kind="write")`；上傳器在取鎖前讓讀取（C-36）；C-54「窗內結束、不睡」保留（P-C1-2）；`run` 在 `push_outbox`／`process_trash_queue` 外接 `store.RateLimited`，用**例外帶的 `e.hold`** 印那一行（`backoff.failed` 的寫入是盡力而為，記錄可能沒寫成，`rate_hold` 會讀不到；審查 L2）。
- **`lease.py`**：從 `Leases.inspect` 抽出 `unknown_row(ulid, checked_at) -> dict`（inspect 今天「看不到」時回的那一列）；`acquire_all` 的兩處 `(StoreError, OSError)` 前加 `except store.RateLimited: raise`（C-40）；`Leases.change` **不改**（唯一呼叫者是 `lease_cli`；它第一步 `inspect` 的限流會穿出 `change`，由 `lease_cli` 的逐 id 攔截轉成 unverified，對外與今天相同，C-74）。
- **`lease_cli.py`**：C1b：期限的標記改呼叫 `remote_exit.emit`；C1c：逐 id 接 `store.RateLimited`，產生與今天逐位元相同的對外結果（C-74）。
- **`cli.py`**：`_report_refusal`、`_lease_exit`、`_owner_mismatch_exit` **留在 `cli`**（D-69a 改判，審查 M5-3）：`_report_refusal` 在 C1c 確實要改（`Refusal.deadline` 改名 `stop`，限流也要印 `agora-rate-limited import-session`），但改法是把停止那一段交給 `remote_exit.emit(refusal.stop, "import-session", id)`，函式本身仍是 `--session` 的拒絕對映；搬進 `remote_exit` 會讓它依賴 `session_writeback`、`publish`，把一個只管 `RemoteStop` 的模組變寬。
- **`sync_child.py`**：`offline` 改為「舊的字首判斷 **或** 回傳索引的 `offline_error` 不是 None」（C-34 v2）。
- **依賴方向**：葉 `deadline`、`backoff`、`remote_words`、`exit_codes`、`inflight`（互不依賴）← `store` ← `remote_exit` ← `show_remote`、`lease_cli`、`cli`；`cli` → `show_remote`；`session_writeback` → `exit_codes`。`remote_exit` 不 import `cli`、`session_writeback`、`lease`、`background`；`show_remote` 不 import `cli`。無環。（12-17 補記，C1b／C1d 結構審查：`remote_exit → backoff`（`utc_stamp`，C1b 起）、`cli → backoff` 與 `show_remote → backoff`（`validate_env`，C1d 起；`read_intent` 經 `store.backoff_for(paths)` 取得的 `Backoff`）都指向葉，方向不破。）

```python
# src/agora/remote_words.py  (leaf: stdlib only)
TAIL_CHARS = 300
OFFLINE_WORDS: tuple[str, ...]; RATE_WORDS: tuple[str, ...]; NOT_RATE_WORDS: tuple[str, ...]
def offline(returncode: int | None, text: str, words: Iterable[str]) -> bool: ...
def rate_limited(returncode: int, tail: str, *, offline_words: Iterable[str]) -> bool: ...   # C-61 的規則
def intent(args: Sequence[str]) -> Literal["read", "write"]: ...                            # C-29 的表（C1d）；copy/copyto 恰兩個位置引數且第二個不是 gdrive: 才是 read

# src/agora/exit_codes.py  (leaf)
EXIT_INPUT = 1; EXIT_ERROR = 2; ...; EXIT_DEADLINE = 11; EXIT_RATE_LIMITED = 12; EXIT_REMOTE_OFFLINE = 13; EXIT_REMOTE_MISS = 14

# src/agora/inflight.py  (leaf)
def hold(state_dir: Path) -> ContextManager[Literal["held", "busy", "absent"]]: ...

# src/agora/backoff.py  (C1 增量)
Kind = Literal["read", "write"]
def utc_stamp(t: float) -> str: ...                            # 上取整秒、"%Y-%m-%dT%H:%M:%SZ"（C-68）
def parse_config(environ: Mapping[str, str]) -> tuple[BackoffConfig, list[str]]: ...  # 不印、不丟
def config_from_env(*, strict: bool = False) -> BackoffConfig: ...   # 寬鬆（strict 留作相容，沒有正式呼叫者）
def validate_env(environ: Mapping[str, str] | None = None) -> None: ...         # 前景的嚴格入口：ValueError 指名每個壞變數（葉模組不 import errors），cli 轉 InputError
def background_warning(environ: Mapping[str, str] | None = None) -> str | None: ...   # 分離的上傳器寫進 upload.log 的一行（C-38）
@dataclass(frozen=True)
class Hold:
    next_retry_at: float; retry_after: int; consecutive: int; scope: str
    write_not_before: float | None = None    # None 只在直接建的測試出現＝next_retry_at
    kind: Kind = "read"                       # C-75（C1d-2）：被擋那一次呼叫的類別
    def at(self, kind: Kind) -> float: ...   # 唯一的選時刻規則：kind=="write" 且 write_not_before 非 None → write_not_before，否則 next_retry_at
    @property
    def until(self) -> float: ...            # ＝self.at(self.kind)；check／failed 建的 Hold：retry_after == max(0, ceil(until − 建立時的 now))
@dataclass(frozen=True)
class StateView:                               # C-27 的記錄（既有）；PR-D 加 at（12-17 補記，§9-3）
    @property
    def writes_at(self) -> float: ...          # write_not_before，C0 格式記錄（None）＝next_retry_at
    def at(self, kind: Kind) -> float: ...     # PR-D：與 Hold.at 同一規則（read → next_retry_at，其餘 → writes_at）
@dataclass(frozen=True)
class Lookup:                                  # PR-D（C-76）
    source: Literal["ok", "missing", "invalid"]  # ＝ outbox status 的 sources.rate_state
    record: StateView | None = None              # 不是 None ⇔ source == "ok"（已合的實作給了預設 None，只為 _MISSING／_INVALID 兩個單例；不變式沒有在型別內守，§9-10）
def _load(state_dir: Path) -> Lookup: ...     # PR-D（C-76）：read_state 的本體；read_state(d) ＝ _load(d).record
class Backoff:
    def check(self, kind: Kind = "write") -> Hold | None: ...
    def view(self, now: float | None = None) -> Lookup: ...   # PR-D（C-76）：一次讀檔；record＝_valid(…, now 或 wall())；不看過期、純讀、不取鎖
    def failed(self, *, started_at: float, hint_seconds: float | None, kind: Kind = "read") -> Hold: ...
    def touch_intent(self) -> None: ...      # C-36：讀取類的 Drive._run 每次 utime 自己的意圖檔
    def read_intent(self) -> ContextManager[None]: ...
    def reads_pending(self) -> bool: ...

# src/agora/store.py
class RemoteStop(StoreError):
    cli_op: str | None = None; cli_id: str | None = None
    def tag(self, op: str, agora_id: str | None = None) -> "RemoteStop": ...
class DeadlineExceeded(RemoteStop): ...                        # C1b
class RateLimited(RemoteStop): hold: backoff.Hold              # C1c 才改掛（C1b 時仍是 StoreError 的直接子類）
def rate_hold(paths: Paths, kind: backoff.Kind = "write") -> backoff.Hold | None: ...
def sync(paths, drive=None, *, throttle=False, kick=True, strict=False, strict_missing=False, warn=warn, deadline=None) -> Index: ...   # 薄包裝
def _sync_round(paths, drive, index, *, kick, strict, strict_missing, say, deadline) -> Index: ...                                      # 今天的本體

# src/agora/remote_exit.py
OPS = ("show", "show-remote", "sync", "presync", "presync-strict", "search-strict", "lease", "upload", "import-session", "push")
def marker(op: str, err: RemoteStop, agora_id: str | None = None) -> str: ...
def exit_code(err: RemoteStop) -> int: ...                     # DeadlineExceeded→11、RateLimited→12
def emit(err: RemoteStop, op: str, agora_id: str | None = None, *, file=None) -> int: ...   # C1c 起：限流行程內第一個才印；期限照印（C-73）；file=None＝呼叫當下的 sys.stderr（C1b 低-3）
def reset() -> None: ...

# src/agora/show_remote.py
def cmd_show_remote(args) -> int: ...
def local_outbox_state(paths: Paths, ulid: str) -> str: ...    # 自 cli 搬來（yes|no|unknown）

# src/agora/lease.py
def unknown_row(ulid: str, checked_at: float) -> dict: ...
```

### 3. C1 的契約（新增與修訂）

本節的契約都附**轉紅測試點**與**改壞點**（改壞點＝把實作改壞的一個具體方式，對應測試必須轉紅；實作 PR 要附改壞的實跑結果）。測試一律用 repo 隔離 fixture、`tests/fakes/fake_rclone.py`（C0 已用的 `FAKE_RCLONE_FAIL`＋`FAKE_RCLONE_FAIL_MESSAGE` 注入限流字樣）與 `AGORA_NOW`；真 rclone 的字樣與 hint 格式**未驗**。

| 編號 | 輸入 → 輸出／錯誤 | 轉紅測試點 | 改壞點 |
|---|---|---|---|
| C-23 v2 | **`classify` 依型別、不依字樣**：`DeadlineExceeded`→`deadline`；`RateLimited`→`rate-limited`；其餘照今天（`not-found`→`offline`→`other`）。字樣只在 `Drive._run` 用（`remote_words.rate_limited`，即 C-61 的規則，離線字樣優先），所以「普通 `StoreError` 帶限流字樣」仍是 `other`、混合字樣仍是 `offline`（`show --remote` 照舊 13）。取代原 C-23 的字樣分類與判定順序。 | `classify(RateLimited(hold))=="rate-limited"`；`test_deadline_744.py::test_c11_classify_table` 不改即綠；混合字樣的 `show --remote` 仍 exit 13。 | 讓 `classify` 對普通 `StoreError` 看限流字樣 → `test_c11` 的四列轉紅。 |
| C-34 v2 | **`sync` 的限流退回只在一處**：`sync` 內各點對 `RemoteStop` 一律照 PR-B 的期限路徑（列表處穿出；`download_many` 記下後不再逐筆、把已完整的編入索引後丟出；逐筆迴圈穿出），**由 `sync` 的薄包裝**（§2；`_sync_round` 的外面）決定：例外是 `RateLimited`、且 `strict=False`（`strict_missing` 也是 False）、且沒有 `deadline`（**參數與 `drive.deadline` 都沒有**；12-17 補記：帶期限的 `Drive` 就是有期限，C1c 如此實作）→ 不丟，回 `Index(paths)` 並設 `offline_error=該例外`，stderr 一行 `[agora] 遠端限流中，改查本機索引（<utc_stamp(hold.until)> 之後再試）`（時刻依 C-75）（**不**含「連不上 Drive」）；其他情形照丟。C-6 的保證全部成立（`last-sync` 不前進、標記與 unfinished 記錄不動）。`sync_child`：`offline = 字首判斷 or index.offline_error is not None`。 | 非 strict、無期限、列表被限流：`search` exit 0、stderr 恰一行限流說明、不含「連不上」；列表成功、第 2 筆下載被限流：calls.log 在那之後**不再增加**、`last-sync` 不變、exit 0；`sync_child` 的 `offline` 為 true；strict／有期限：`RateLimited` 穿出。 | 拿掉最外層的轉換 → 預設 `search` 變 exit 2；`sync_child` 只看字首 → `offline` 為 false。 |
| C-57 v3 | **整庫列表的同機在途單飛（不留痕）**：`store.sync` 的薄包裝（§2）在節流的同步（`throttle=True` 且 `sync_due` 為真）進 `kick_uploader` 與 `list_sessions` **之前**，以 `inflight.hold(paths.state)` 取 state 目錄 fd 的 `flock(LOCK_EX\|LOCK_NB)`，整輪結束（含例外）才放。`"busy"`＝另一個行程正在列 → 與「節流未到」同樣直接回本機索引（`offline_error` 為 None），stderr 一行 `[agora] 另一個 agora 正在列 Drive，這次用本機索引`。`"absent"`（state 目錄不存在或開不起來）→ 不取鎖照常同步（冷機器沒有單飛，接受）。**不建任何檔**，成功或失敗都不在 state 留痕。**涵蓋範圍**：只有節流的同步；非節流的同步（`_sync_for` 在本機缺 id 時的第二次同步、`strict`、`show --remote` 的定向查看）不參與（審查 L3）。取代 v2 的「嘗試戳」（P-C1-3）。 | 測試行程以 helper 持住 state 目錄的鎖：另一行程的 `search` 不發 `lsjson -R`、exit 0；放鎖後再跑會列；成功與失敗後 state 目錄逐檔快照不變（沿用 C-62 三格不改即綠）；`rm last-sync` 照舊強制同步；**state 目錄不存在**：`inflight.hold` 回 `"absent"`、同步照常列表、目錄沒有因取鎖而被建立（`inflight` 單元測試＋一格冷機器 `search`）。實測：本 worker 的 overlayfs 上對目錄 fd 的 `flock` 互斥成立、不建檔（審查也實測：同行程兩個 fd、另一行程皆被擋、子行程不繼承）。 | 把取鎖移到 `list_sessions` 之後 → 在途那格發出第二次列表；改用 `<state>/list.lock` 檔 → C-62 快照格轉紅；`"absent"` 時改成先 `mkdir` 再取鎖 → 冷機器那格的「目錄沒被建立」轉紅。 |
| C-59 v2 | **一般 `import` 讀舊 raw 不 fail-open**：`_ensure_segmented`、`_segments_gone` 的期限穿出改成 `RemoteStop`（C1b 的機械替換；C1c 重掛 `RateLimited` 之後它不再被重包成普通 `StoreError`）；`_import_one` 在 `except (StoreError, AgentError)` 前 `except store.RemoteStop: raise`；`cmd_import` 的逐筆迴圈在 `except Exception` 前接 `RemoteStop`：`remote_exit.emit(e, "presync", id)`（依 C-73，行程內只有第一個**限流**印 `agora-rate-limited`，例如前置同步已因限流印過就不再印；期限行不去重），並照既有格式印一行 `[agora] <id> 匯入失敗：…`，該 id 的碼為 `remote_exit.exit_code(e)`（限流＝**12**，P-C1-1）；其餘 id 照常（窗內後面的遠端讀取零呼叫），整批結束碼照舊「第一個非零」。這是 C-33 (A)「`import` 只依 0／3／7／8」的例外（審查 L1）。 | 窗內（閘門來源）＋mirror 沒有舊 raw、`last-sync` 新鮮（前置同步不打 Drive）：更新既有 session → exit 12、stderr 恰一行 `agora-rate-limited presync <id> …`、mirror／outbox 不變、沒有「沒做『變少不覆蓋』比對就更新」；同一批另一個是新 session → 照常進 outbox；**`last-sync` 過期**（前置同步也被擋）：仍 exit 12、`agora-rate-limited` 恰一行且是前置同步那一行（C-73）；mirror 有完整舊 raw → 照常更新、exit 0。測試走真實路徑（閘門），不 monkeypatch `fetch_raw`。 | 只改 `_import_one`、不改 `_ensure_segmented` 的穿出 → 例外被重包、fail-open 字樣出現。 |
| C-63 | **衰減依寫入方的 cap**（R2 L-1；審查 M1）：`failed()` 寫記錄時多存寫入方的 `cap`（選填欄位，`v` 仍為 1；有此欄但不是 (0, `MAX_CAP`] 的有限數 → 整筆無效）。判「舊的一波」改成 `current.last_at < now − 2 × (current.cap if 有 else cfg.cap)`。**預設設定下與 C0 逐值相同**（兩邊都是 2 × 300＝600，與窗長無關）；C0 寫的記錄（沒有 `cap`）照 C0 用自己的 cap。 | 預設 cap 300：以 `rng` 做出窗長 **375** 與 **450** 兩格，各在 `last_at + 599` 與 `last_at + 601` 再失敗 → 分別沿用／重算為 1（與 C0 相同）；寫入方 cap 86400、失敗方 cap 300：`last_at + 700` 再失敗 → `consecutive` 加一；C0 格式的記錄（無 `cap`）→ 用失敗方的 cap；`test_c28_an_old_streak_starts_again` 不改即綠。 | 改成 `2 × max(DEFAULT_CAP, 窗長)`（本設計 v1 的錯寫法）→ 窗長 375／450 的 `+601` 格不重算而紅；忽略記錄的 `cap` → 混合 cap 格重算為 1 而紅。 |
| C-66 | **建 `Drive` 不讀時鐘**（S #6）：`created_at` 只在 `bypass_backoff=True` 時取 `now()`，否則為 None。壞的 `AGORA_NOW` 對不碰 rclone 的路徑（`Drive(paths)`、`known_root()`、`show --remote` 的 no-root 拒絕）與 C0 之前相同。`AGORA_NOW` 只是測試注入點，`_run` 內的 `now()` 不改。 | `AGORA_NOW=bad`：`store.Drive(paths)` 不丟、`known_root()` 正常；`Drive(paths, bypass_backoff=True)` 照舊丟 `ValueError`。 | 改回無條件 `now()` → 第一格轉紅。 |
| C-67 | **分類與 hint 讀同一段文字**（R1 L-1）：`tail = err.strip()[-TAIL_CHARS:]`；`rate_limited(rc, tail)` 與 `parse_hint(tail)` 都只讀它。`parse_hint` 本身不改（仍取文字中最早的一個；C0 的 `test_c30_parse_hint` 不改即綠），所以尾段之外、較早的 rclone 內部重試行不再被當成提示。哪一種提示最可信（Google 的 `Retry-After` 或 rclone 的 pacer 行）未驗，取到真樣本再定。 | stderr 前段（尾段 300 字之外）有 `retrying in 200s`、尾段有限流字樣而沒有提示 → `last_hint_seconds` 為 null、窗依指數計；尾段內有 `Retry-After: 7` → 7。 | `parse_hint(err)` 改回讀整份 → 第一格得 200 而紅。 |
| C-68 | **三個小結構**：(a) 窗的時刻只由 `backoff.utc_stamp`（上取整）格式化，`RateLimited`、`background` 的兩行、`remote_exit.marker` 的 `next=` 都用它（R1 N-1）；格式化的時刻一律經 `Hold.at`：命令的行用 `hold.until`、上傳器的兩行用 `hold.at("write")`（C-75，12-17 補）；(b) `Backoff.__init__` 把 `scope`／`config` 正規化成 callable 存在型別固定的私有欄位，第一次需要時才呼叫（延遲取值保留，C-62）（R1 N-2）；(c) `scope_key` 逐行讀 `rclone.conf`，讀到 `[gdrive]` 的 `client_id` 就停，不把整份檔讀進記憶體（R1 L-3）。 | (a) 同一個**寫入類** `Hold` 的四處輸出時刻相同（見 C-75；讀取類 `Hold` 的命令與上傳器本來就差一個 `base`）、`next_retry_at=…​.2` 時為下一秒；(b) `scope` 傳會丟例外的 callable：沒有記錄時 `check()` 回 None 不丟；(c) `monkeypatch.setattr(backoff, "open", 替身, raising=False)`：替身在 `client_id` 之後的行被讀就丟例外，`scope_key` 仍回雜湊（`scope_key` 的實作因此要用 `open(conf_path)` 逐行讀，這就是注入點）。 | (a) 任一處改回 `floor` → 時刻不同；(b) 在 `__init__` 立即呼叫 → 丟例外；(c) 改回 `read_text()` → 替身丟例外。 |
| C-69 | **字樣表搬到 `remote_words`**（R1 M-1；審查 H1）：`remote_words.py` 只 import 標準庫；`store.py` 裡沒有三個字樣表的 tuple 字面（只有 `OFFLINE_WORDS = remote_words.OFFLINE_WORDS` 這類同名屬性）；`store.classify`、`store._rate_limited` 每次呼叫時讀 `store.OFFLINE_WORDS` 傳給 `remote_words`。行為不變。 | AST 掃描：`remote_words` 的 import 全是標準庫；`store.py` 沒有這三個名字的 tuple 字面；C0 的 `test_c61_*`、`test_deadline_744.py::test_c11_classify_table`、`test_push_stderr_792.py` 全部不改即綠。**副本驗證（12-17，架構師）**：照本條在 `/tmp` 副本實作，`test_push_stderr_792`、`test_backoff_744`、`test_deadline_744`、`test_backoff_gate_744`、`test_show_remote_744`、`test_show_deadline_744` 共 313 passed；副本已刪。 | `classify` 改呼叫 `remote_words.offline(rc, text)`（用模組自己的表）→ `test_push_stderr_792.py` 10 格紅（副本實測）；在 `store.py` 重新寫字樣 tuple → 掃描紅。 |
| C-70 | **C-24 的逐點表（取代「一律」），分兩個 PR 做**（審查 M3，PM 裁定）。<br>**C1b（行為不變）**：`DeadlineExceeded` 改掛 `RemoteStop`，`RateLimited` **仍是 `StoreError` 的直接子類**；29 處純穿出（`store` 19、`cache` 4、`cli` 4、`lease.inspect` 1、`background.process_trash_queue` 1）機械改成 `except RemoteStop: raise`；下表 ②③④⑬ 四處的 `except DeadlineExceeded` 也改成 `except RemoteStop`、處理不變（此時只有期限到得了）。因為沒有任何 `RateLimited` 是 `RemoteStop`，行為與 C0 相同。<br>**C1c**：`RateLimited` 改掛 `RemoteStop`，於是上面那些位置同時開始讓它穿出；同 PR 做下表其餘各點、②③④⑬ 的「依型別說字樣」、以及 6 處新增穿出。<br>**18 處**：① `Drive._run`（`folder_id` 巢狀，只為期限標 `op`）：不改；② `_confirm_missing`：說一行、`break`、游標不動，字樣依型別；③ `_upload_batch` 的 `_entry_md5s`：放回後丟；④ `sync` 的 `download_many`：記下、不再逐筆、編入已完整者後丟（C-34 v2 的包裝決定退回或丟出）；⑤ `background.start`（inline）：`except DeadlineExceeded` 不變，限流見 C-72；`background.run` 在 `push_outbox`／`process_trash_queue` 外接 `store.RateLimited`，以 `e.hold` 走與 `_stop_if_limited` 同一條結束路徑（一行、放鎖、結束、回傳值不變；審查 L2）——不接的話背景上傳器帶 traceback 結束、inline 則漏到命令層；⑥ `cache.push` 等鎖：只為期限記 `holder`，不改；⑦ `cli._presync`：本機缺 → `tag("presync", id)` 丟（→12／11），否則 `emit(e, "presync")`（C-73）＋人看的一行（期限／限流兩種字樣）後以本機索引繼續；⑧ `_import_into_session`：`RemoteStop` → `Refusal(…, stop=e)`（→8，C-33 (W)）；⑨ `_delete_sync`、⑩ `cmd_edit`：`tag("presync-strict", id)`；⑪ `cmd_show`：本機有就印文件、`emit(e, "show", id)`、exit 0，本機無就 `tag("show", id)` 丟；另 `offline_error` 是 `RateLimited` 且本機無 → exit 12；⑫ `_main`：`except RemoteStop` → `remote_exit.emit(e, e.cli_op or 預設 op, e.cli_id or 預設 id)`，回 `exit_code(e)`（`push` 的期限說明行照舊只對期限印）；⑬ `recover_pending`：pending 留著、「補存延後」字樣依型別；⑭ `lease._look`：**不改型別**（只接 `DeadlineExceeded` → unverified），`RateLimited` 穿出到 `upload_batch`（C-40）；⑮⑯ `Leases.held` 兩處：欄位 `deadline` 改名 `stop: RemoteStop \| None`；⑰ `lease_cli.main`：C1b 把期限的標記改由 `remote_exit.emit(e, "lease", id)` 印（仍是 11）；C1c 逐 id 接 `RateLimited`，對外照 C-74（**不是 12**）；⑱ `session_writeback.check_lineage`：`_from_deadline` 改公開的 `from_stop(e, what=None) -> Refusal`（收 `RemoteStop`；12-17 補記：C1c 實作成公開名，`cli._import_into_session`（⑧）也用它組 `Refusal`，把「停止→8 的拒絕」收在一處；依賴方向不變）。<br>**新增穿出的 6 處（C1c；沒有期限前置）**：`cli._import_one`／`cmd_import`（C-59 v2）；`show_remote._show_remote` 的 `except StoreError → classified`（多一支 `rate-limited` → `emit(e, "show-remote", id)`、12）；`migrate._listing`（不得包成 `MigrateError`）與 `cli.cmd_migrate`（`RemoteStop` → `emit(e, "sync")`、12）；`fork_ops.read_consistent_snapshot`（不重試、不重包）；`lease.Leases.acquire_all` 兩處 `(StoreError, OSError)` 前 `except RateLimited: raise`（C-40；上傳器路徑）。`Leases.change` 不改（C-74）。<br>刻意保留（本機或程序邊界）同原 C-24「刻意保留」一段；`list_sessions`／`list_sessions_with_ids`／`download_many` 的另兩處攔截是「`directory not found` 才吞」或「本機發佈後照丟」，限流訊息不含那個字樣，不必改。 | **C1b**：審查副本已實測「29 處替換、`RateLimited` 不重掛」時 7 個相關測試檔 260 passed；C1b 以全套既有測試不改即綠為證，另加逐點表的測試殼（注入 `DeadlineExceeded`）。**C1c**：對 29＋18＋6 每一點各注入 `DeadlineExceeded` 與 `RateLimited`（monkeypatch 該點下游的 Drive 呼叫，或預置窗用閘門），斷言穿出或照上表處理、之後 calls.log 不再增加、沒有寫入、沒有「連不上 Drive」「讀不到，先跳過」字樣；租約那幾格另斷言 publish-results 為 `waiting`、`code` 為 null；上傳器那格：背景 `run` 正常結束（upload.log 恰一行、沒有 traceback、`upload.lock` 已放），inline 回 C-72 的 exit 3。表的列以 AST 掃描產生並與實作比對（新增的寬攔截沒有列進表就紅）。 | 任一處 `RemoteStop` 改回 `DeadlineExceeded` → 該格的 `RateLimited` 版轉紅；⑭ 改成 `except RemoteStop` → 租約格變 `refused`／`unverified` 轉紅；拿掉 `background.run` 的攔截 → 上傳器那格出現 traceback；C1b 就把 `RateLimited` 掛到 `RemoteStop` 下 → C1b 的既有測試轉紅（審查副本 20 格）。 |
| C-71 | **讀寫兩個計時器存在記錄裡**（取代 C-28 的「寫入＝讀取＋base，不另存」；並讓 PR-D 不必讀設定）：`failed()` 寫 `write_not_before = next_retry_at + cfg.base`（與既有值取 `max`，只往後延）；`v` 仍為 1。讀：缺此欄（C0 寫的記錄）＝等於 `next_retry_at`；有此欄但不是有限數、或不在 `[next_retry_at, next_retry_at + MAX_BASE]` → 整筆無效（不擋）。`check(kind)`：read 看 `next_retry_at`、write 看 `write_not_before`；`Hold` 帶兩者，`retry_after` 依 kind 算（**12-17 補**：本條漏了「對外顯示哪一個時刻」——C1d 的 `next=`、`str(RateLimited)`、上傳器與 `sync` 退回句都用 `next_retry_at`，寫入被擋時與 `retry_after_seconds` 指不同計時器、`next=` 可以已經過去；由 **C-75**（C1d-2）補 `Hold.kind`／`Hold.until`）。`remote_words.intent(args)` 照 C-29 的表。`succeeded(started_at)` 只有 `started_at ≥ write_not_before` 才清（讀取在兩個計時器之間成功不清，寫入的讓步不被吃掉）。`background` 三處用 `kind="write"`；`lease_cli` 的豁免不變。 | 單元：`rng=0`、base 5：寫入後 `write_not_before − next_retry_at == 5`；兩個計時器之間：`check("read")` 為 None、`check("write")` 擋；C0 格式的舊記錄（無此欄）兩者同時到期；此欄壞值 → 不擋；`remote_words.intent` 表驅動涵蓋 `store`／`cache`／`lease` 實際出現的每一種形狀；`test_backoff_gate_744.py::test_c29_c0_has_one_timer_for_reads_and_writes` 依此改寫（列在 §5）。 | 寫入計時器改用 `next_retry_at` → 「之間」那格轉紅；`succeeded` 改用 `next_retry_at` → 讀取成功後寫入立即放行而紅。 |
| C-72 | **上傳的限流標記行**（取代 C-33 (U)、C-35 (a) 的「exit 3」字樣，延續 C-60）：非 inline 窗內存檔：exit 0（C-60 不變）、C-60 的人看的那一行照舊；`_uploaded` 收到 `RATE_LIMITED` 時以 `store.rate_hold(paths, "write")` 取 `Hold`（窗剛好結束、讀不到就不印），呼叫 `remote_exit.emit(RateLimited(hold), "upload", id)`——依 C-73，前面若已有 `agora-rate-limited`（例如前置同步被限流）就只剩人看的那一行；前面的 `agora-deadline` 不影響它。inline：`start` 在 `run` 結束、還有 entry、且 `rate_hold(paths, "write")` 有窗時回 `RATE_LIMITED`（今天回 `FAILED`），`_uploaded` 對 inline 的 `RATE_LIMITED` 回 False → exit 3，標記同上。**新組合**：exit 0 而 stderr 帶 `agora-rate-limited upload` 機器行（C-32 原本把機器行與 11／12 綁在一起，這裡刻意不綁：資料已存、只是沒送；審查 L1）。**12-17 依 C1c／C1d 實作補記**：人看的行——非 inline 是 C-60 的 `[agora] 遠端限流中，這筆留在 outbox，到 <時刻> 之後的下一個指令會送`（`background.start` 印，行程內一次）；inline 是 `_uploaded` 的 `[agora] 上傳失敗，已存入 outbox，之後的指令會自動再送`。`delete` 不經 `_uploaded`：inline 的 `delete` 被窗擋下仍是 exit 3（C0 的值，與「inline 沒送成＝3」一致），印 `agora-rate-limited upload`（**不帶 id**：`delete` 一次可以多個）與人看的 `[agora] 背景上傳啟動失敗，<移到 Drive 垃圾桶\|outbox 的上傳>要等之後的指令`；非 inline 的 `delete` 回 0，有 C-60 那一行，以及 `agora-rate-limited upload`（不帶 id，與 inline 同；`cli.cmd_delete` 以 `rate_hold(paths, "write")` 取 `Hold`，取不到就不印，與 `_uploaded` 同規則，去重靠 C-73；**12-17 §8 Q-1 已決，PM 同意併入 C1d-2，#847 已實作**）。`delete` 的機器行和它的結束碼無關（與上面「刻意不和 11／12 綁在一起」同一精神；C1d-2 結構審查低-4）。**`delete` 的結束碼**（`cli.cmd_delete` 末段，依判斷順序；12-17 設計補記 3 審查中-1 依程式改正，原字面「被拒而回 2」錯——`EXIT_INPUT` 是 1）：(i) `background.start` 回 `FAILED`（非 inline 起不了上傳器、inline 沒送成）→ **3**（`EXIT_IN_OUTBOX`），印「背景上傳啟動失敗」，沒有機器行（不是 `RATE_LIMITED`）；(ii) 回 `RATE_LIMITED` 且 inline → 機器行（取得到 `Hold` 時）＋**3**，即使同時有被拒或被跳過的 id（3 先回）；(iii) 其餘（非 inline 的 `RATE_LIMITED`、其他狀態、或一個都沒刪成而沒呼叫 `start`）→ 有被拒（有子 Session）或被跳過（正在接續）的 id 為 **1**（`EXIT_INPUT`），否則 **0**；非 inline 的 `RATE_LIMITED` 在這裡照樣印機器行。寫回前同步被限流時 `_presync` 的人看行（C-70 ⑦）不承諾已存：`[agora] 寫回前的同步被限流，沒有同步完；以本機索引繼續（只靠本機就能完成的寫回照常存入 outbox；還要問 Drive 的那一步若也被擋，指令會在那裡停下、不寫入）`（C1c 結構審查中-1，已改）。時刻依 C-75。 | 非 inline、`last-sync` 新鮮、兩個 id 的 `import`：exit 0、`agora-rate-limited upload` 恰一行、C-60 的人看的一行恰一行、`Popen` 未被呼叫；`last-sync` 過期（前置同步也被擋）：機器行恰一行且是 `presync` 那行；inline：exit 3、機器行恰一行；`test_backoff_uploader_744.py::test_c60_inline_in_a_window_still_answers_failed` 依此改寫（§5）；**Q-1（C1d-2，已有）**：`test_hold_until_744.py::test_q1_a_detached_delete_between_the_timers_is_exit_0_with_the_upload_marker_and_no_failure_line`、`test_q1_the_machine_line_of_a_detached_delete_is_one_line_for_two_ids`（兩個 id 仍恰一行）；`delete` 被拒而帶機器行的組合：**PM 12-17 決定併入 PR-D**（兩個 id：一個有子 Session 而被拒〔子 Session 不在這次的 id 裡〕、另一個刪成而排入垃圾桶佇列；`AGORA_NOW` 在兩個計時器之間）：**非 inline** → exit **1**、`agora-rate-limited upload` 恰一行、沒有「背景上傳啟動失敗」；**inline**（同樣構造）→ exit **3**、機器行恰一行、有「背景上傳啟動失敗」。 | `emit` 不去重 → 兩個 id 或前置同步那格出現兩行機器行；inline 仍回 `FAILED` → 沒有標記而紅；拿掉 `cmd_delete` 的 `rate_hold`／`emit` 區段 → Q-1 兩格紅（`REVIEW-744-c1d2.md` 的改壞 B 已實證）；機器行改成只在結束碼 0 時印 → PR-D 的非 inline 被拒格紅；把「被拒／被跳過 → 1」移到 inline 的 3 之前判斷 → PR-D 的 inline 被拒格紅。 |
| C-73 | **限流機器行：每個行程至多一行 `agora-rate-limited`，取第一個**（審查 H2；覆核 N1，PM 裁定 (a)）：去重**只對 `agora-rate-limited`**——一個行程裡第一個以 `RateLimited` 呼叫 `remote_exit.emit` 的印機器行，之後的限流只印人看的 `[agora]` 行（各處原本就有的那一行）。**`agora-deadline` 維持 PR-B 現狀，不去重**：例如 PR-B C-16 寫回的前置同步與上傳各自用完期限時仍是兩行（`test_c16_presync_and_upload_have_separate_budgets`），直接呼叫 `cli._uploaded` 的 `test_c22_uploaded_prints_the_marker_and_returns_false` 照印。**不跨種類**：期限行不擋限流行、限流行也不擋期限行，不另設「第一個停止是哪一種」的旗標。結束碼照各命令的對映，不受去重影響。旗標在 `remote_exit` 內、只管限流；`cli._main`、`lease_cli.main` 開頭呼叫 `remote_exit.reset()`。既有測試沒有一格會印 `agora-rate-limited`（C0 不印），所以只有新測試要顧順序：直接呼叫 `emit`／`_uploaded` 而不經 `_main` 的新測試自己先呼叫 `remote_exit.reset()`（不改 `tests/conftest.py`）。其他機器行（`agora-lease-*`、`agora-remote-offline`、`agora-cas-conflict`、`agora-local-*`、`agora-outbox-status` …）不在此規則，照各自的契約。C-32、C-33 (A)、C-59、C-72 的「恰一行」都依本條讀。（**12-17 補記**，C1c 結構審查低-5：旗標是 `remote_exit` 的模組全域，`reset()` 是 `cli._main` 與 `lease_cli.main` 在任何 Drive 呼叫之前的第一步；不經 `main` 直接呼叫 `emit`／`_uploaded` 的測試自己 reset（C1c 的新測試檔用 autouse fixture）。改成 `conftest` 統一 reset 要改本條「不改 `tests/conftest.py`」那一句，PM 決定，見 §8 Q-2。）<br>同一行程內的組合：前置同步限流＋舊 raw 讀不到（C-59）＋上傳限流（C-72）→ `agora-rate-limited` 一行（`presync`）；前置同步期限用完＋舊 raw 限流 → `agora-deadline presync` 一行＋`agora-rate-limited presync <id>` 一行；前置同步期限用完＋inline 上傳期限用完 → 兩行 `agora-deadline`（照 PR-B）。 | 窗內、`last-sync` 過期、`import` 一個要讀舊 raw 的更新加一個新 session：`agora-rate-limited` 恰一行且是 `presync`、沒有 `agora-deadline`；前置同步以小期限用完、舊 raw 被閘門擋：`agora-deadline presync` 與 `agora-rate-limited presync <id>` 各一行；同一行程跑兩次 `cli.main`：兩次各有自己的一行；`test_writeback_deadline_744.py` 的 `test_c16_presync_and_upload_have_separate_budgets`（兩行期限）與 `test_c22_uploaded_prints_the_marker_and_returns_false`、以及其他 PR-B「恰一行」的期限測試，全部不改即綠（覆核副本以「期限也去重」的模擬證實這兩格會紅，所以本條刻意不碰期限）。 | 去重套到 `agora-deadline` → `test_c16`（只剩一行）與 `test_c22`（順序相依）轉紅；拿掉限流去重 → 第一格出現兩到三行 `agora-rate-limited`；`reset()` 沒呼叫 → 第二次 `main` 沒有限流行；加跨種類旗標（期限之後不印限流）→ 第二格少一行而紅。 |
| C-74 | **`agora lease` 的對外結果在 C1 不變**（審查 H3，PM 裁定）：今天 `agora lease acquire／renew／release／inspect` 遇到限流（`lease_cli` 的 Drive 豁免閘門，只有真的 429 會遇到）一律 **exit 8＋每個 id 一行 `agora-lease-unverified <id>`**（`inspect` 那一列 `state: unknown`、`code: unverified`；`change` 的 `LeaseError("unverified")`）。C1 維持逐位元相同（`checked_at` 等時刻欄除外）：C1c 起 `RateLimited` 是 `RemoteStop`，會從 `inspect` 穿出，所以 `lease_cli` 逐 id 接 `store.RateLimited`：`inspect` → `row = lease.unknown_row(ulid, now)`、`failure = "unverified"`；其他動作 → `_row(ulid, "unverified")`、`failure = "unverified"`；之後照原路徑印行、算碼、處理下一個 id。`Leases.change` 不改：它開頭的 `self.inspect(ulid)` 與 `_plan_acquire` 裡的 `inspect` 在 `try` 之外，C1c 起限流會從那裡直接丟出 `change`；寫入之後的 `inspect` 則在 `try` 內、被 `(StoreError, OSError)` 轉 unverified。兩條路的對外結果都與今天相同，**前者是靠 `lease_cli` 的逐 id 攔截**，不是靠 `change` 自己（覆核 N2）。**不印** `agora-rate-limited lease`，不回 12；`EXIT_RATE_LIMITED` 不出現在 `agora lease`。期限照 C-17（11＋`agora-deadline lease`，C1b 改由 `remote_exit` 印）。**與 C-40 不矛盾**：C-40 (b) 的「限流不轉 `unverified`」是為了上傳器路徑不在 `publish-results.jsonl` 記成 `refused`（`lease.gate` → `_look`／`acquire_all`）；`agora lease` 指令不寫 publish-results，回 8 也不是「free」，C-40 的兩個目的都成立。C-40 (b) 的字面改成「`_look`、`acquire_all` 讓 `RateLimited` 穿出；`inspect` 穿出、由呼叫者決定；`change` 照舊轉 unverified」。 | 表驅動：4 個動作 × 「第一個 Drive 呼叫就 429（含 `acquire`／`renew`／`release` 在 `change` 第一步的 `inspect` 就被限流，穿出 `change` 的那條路）」「中途（`inspect` 的 `_read_holder`、`change` 寫後的 `inspect`）才 429」：exit、stdout JSON（去掉時刻欄）、stderr 機器行與 C0（main fc68513e）的預期字面相同（測試裡寫死，不是跑舊版）；`test_backoff_uploader_744.py` 的 C-58 各格（含 `test_c58_five_ids_limited_in_one_command_are_one_wave`：每個 id 都問到）不改即綠；`tests/unit/test_measure_lease_r4.py` 不改即綠。 | 拿掉 `lease_cli` 的 `RateLimited` 攔截 → `inspect` 的限流穿到外層 `except StoreError` 變 exit 2；或改成 `remote_exit.emit` → 出現 12 與 `agora-rate-limited lease`：兩者都紅。 |
| C-75 | **（C1d-2，**已實作 #847，main 80ff4eab**；12-17 新增，C1d 結構審查 M-1；同日依 design2 審查中-1 修正）對外顯示的限流時刻＝呼叫端接下來要等的那一類的計時器**。**規則（只寫在一處）**：`backoff.Hold` 加欄位 `kind: Kind = "read"`（被擋那一次呼叫的類別）、方法 `at(kind: Kind) -> float`（`kind == "write"` 且 `write_not_before is not None` → `write_not_before`，其餘 → `next_retry_at`；與 `StateView.writes_at` 同一規則）與唯讀屬性 `until: float`＝`self.at(self.kind)`。`Backoff.check(kind)` 與 `Backoff.failed(..., kind=…)` 建 `Hold` 時填 `kind`（`store.rate_hold(paths, kind)` 經 `check` 自然帶上；`Drive._run` 的兩處 `failed(..., kind=kind)` 已傳該次呼叫的 intent）。**不變式**：由 `check`／`failed` 回傳的每個 `Hold`，在建立那一刻（該次 `wall()` 讀到的 `now`）滿足 `retry_after == max(0, ceil(until − now))`（C1d 的 `retry_after` 已依 kind 算，本條只是把同一個時刻也交出去；`check` 只在 `now < 該類計時器` 時回 `Hold`，所以 `check` 的 `retry_after ≥ 1`）。`Hold` 是快照：建立之後 `now` 過了 `until`，`retry_after` 仍是建立時的值、`until` 照原值印（是過去的時刻，不重算、不改成「現在」）；要新答案的呼叫端重新 `rate_hold`。測試裡直接建的 `Hold(...)`（`retry_after` 任給）不受此不變式約束。**四個顯示處用哪個時刻**（都經 `backoff.utc_stamp`，C-68 (a)）：(1) `remote_exit.marker` 的 `next=` → `hold.until`（與 `retry_after_seconds=` 同一時刻）；(2) `store.RateLimited.__init__` 的 `str(err)` → `hold.until`；(3) `store.sync` 薄包裝的退回句（C-34 v2）→ `hold.until`；(4) `background._until`（上傳器 `_stop_if_limited` 的「到 … 再試」與 C-60 `_say_limited_once` 的「到 … 之後的下一個指令會送」）→ **`hold.at("write")`，不看 `kind`**：上傳器（與 C-60 等的下一個 kick）接下來要做的是寫入，放行它的是 `rate_hold(paths, "write")`；而 `background.run` 的 `except store.RateLimited as e` 用的是 `e.hold`（C-70 ⑤：記錄可能沒寫成，照舊不改成重讀），其 `kind` 是上傳批次裡**那一次**被擋的呼叫（`lease._look`、`folder_id()`、md5 的 `lsjson`／`cat` 是讀取類），讀 `until` 會印讀取計時器、比寫入閘門早一個 `base`。PR-D 的文字行（C-47、D-g）不經 `Hold`：時刻是 `utc_stamp(view(now).record.writes_at)`（C-76），與 `at("write")` 同一規則。命令的 (1)～(3) 對的是那一次被擋的呼叫：`push` 前段的讀取在兩個計時器都未到時被擋，`next=` 是讀取計時器；屆時讀取放行、寫入若仍擋會得到新的 `next=`——C-32 的「現在 ≥ next，被擋的那一類必可放行」。**「顯示時刻集中」（design2 審查低-6）**：採納「選時刻的規則集中」——規則只在 `Hold.at`，`until` 與上傳器都經它；不加 `Hold.stamp()`：格式化本來就只有 `utc_stamp` 一個（C-68 (a)），各處要選的是「哪一類」（命令選被擋的那一類、上傳器選寫入），`stamp()` 仍得帶 kind，只是 `utc_stamp(hold.at(k))` 換個寫法；它要防的「新讀者直接拿 `next_retry_at` 去印」改由原始碼掃描守（測試欄末）。**不變**：`Hold.next_retry_at`／`write_not_before` 的意義（PR-D 的 D-b 與 `--json` 照讀原值）、`rate-state.json` 格式、閘門與記錄規則（C-27～C-29、C-71）、機器行格式與正規式（C-32）、所有結束碼、`check()` 的預設 `"write"` 與 `failed()` 的預設 `"read"`（§2）、`background.run` 用 `e.hold`（C-70 ⑤）。`kind` 預設 `"read"`：直接建 `Hold(...)` 而不帶 `kind` 的既有測試（`test_rate_limited_exit_744`、`test_remote_exit_744`、`test_lease_cli_rate_744`、`test_backoff_744`、`test_remote_stop_sites_744`）結果不變。`store.py` 淨行數 0（兩處只換屬性名）。**對外**：命令的寫入類呼叫被擋時（`push`、`upload`、`import --session` 的寫入、冷機器 `folder_id()` 的 `mkdir`），`next=`、`str(err)` 與退回句的時刻，以及上傳器兩行的時刻（不論批次裡被擋的是哪一類呼叫），比 C1d 晚 `write_not_before − next_retry_at`（**至少**一個 `base`，預設 5 秒；以記錄裡的值為準：`failed` 對既有的寫入計時器取 `max`，所以別的行程用較大 `base` 留下的寫入計時器會讓差距大於這個行程的 `base`）；命令的讀取類被擋不變。README 說明 `next=<時刻>` 的地方補一句，字面含「被擋的那一類可以再試的時刻（寫入至少比讀取晚一個 `base`）」（**12-17 補記**：#847 合進的 README 寫成「寫入比讀取晚一個 `base`」，少了「至少」，理由同上一句；README 由 PR-D 順手改，C1d-2 審查低-1。**PR-D 改這一句時同 PR 改 `test_hold_until_744.py::test_c75_the_readme_says_which_timer_next_is` 的第二個斷言**：今天斷言「寫入比讀取晚一個 `base`」，改字後必紅；改成斷言「寫入至少比讀取晚一個 `base`」，列在 §5 PR-D、PM 同意後改（12-17 設計補記 3 審查中-2 改正原「改字不動測試」））。**`Kind` 加值時**：選計時器的寫法在 `backoff.py` 有三處（`Hold.at`、`check` 的 `timer`、`failed` 的 `timer`），在只有兩個值時等價、由不變式格守；`Kind` 若加值，三處一起改（C1d-2 結構審查低-2，判可接受、不改）。 | 單元（`rng=0`、base 5、`AGORA_NOW`）：兩個計時器之間：`check("write").until == write_not_before`、`check("read")` 為 None；窗內 `check("read").until == next_retry_at` 且 `.at("write") == write_not_before`；`failed(kind="write").until == write_not_before`；`failed(kind="read").until == next_retry_at` 且 `.at("write") == write_not_before`；C0 格式的記錄（無 `write_not_before`）兩類的 `until` 相同；`Hold(...)` 不帶 `kind` → `until == next_retry_at`；`Hold(kind="write", write_not_before=None)` → `until == at("write") == next_retry_at`。**不變式**：只對 `check("read")`、`check("write")`、`failed(kind="read")`、`failed(kind="write")` 回傳的四個 `Hold`，以建立時的 `AGORA_NOW` 斷言 `retry_after == max(0, ceil(until − now))`；**快照**：建完把 `AGORA_NOW` 移到 `until` 之後，同一個 `Hold` 的 `retry_after`、`until` 不變。**上傳器（讀取類被擋）**：(a) `background._until(Hold(kind="read", next_retry_at=T, write_not_before=T+5, …)) == utc_stamp(T+5)`，`_stop_if_limited(paths, 該 Hold)` 的 stderr 含 `到 {utc_stamp(T+5)} 再試`、不含 `utc_stamp(T)`；(b) 命令層：inline 上傳時讓假 rclone 對批次裡第一個讀取類呼叫（`lsjson`）回限流（新鮮來源 `failed(kind="read")`，`e.hold.kind == "read"`；與 `test_backoff_uploader_744.py` 的 C-70 ⑤ 那一路同樣構造），stderr 的「到 … 再試」等於 `utc_stamp(record()["write_not_before"])`。**命令層**：兩個計時器之間的寫入（非 inline `import` 的 `upload` 行、或 `push`；`AGORA_NOW` 放在兩計時器之間，確保被擋的是寫入呼叫而不是 `push` 前段的讀取）：`next=` 的時刻 ≥ `AGORA_NOW`、等於 `utc_stamp(write_not_before)`、`retry_after_seconds == ceil(write_not_before − now)`；以新鮮來源（`failed(kind="write")`）被擋的寫入同理；窗內讀取（`show` 本機無 ID）的 `next=` 仍等於 `utc_stamp(next_retry_at)`；同一個寫入類 `Hold` 的四處輸出時刻相同（C-68 (a) 的格改成比 `until`；`sync` 那處以 monkeypatch `_sync_round` 丟寫入類的 `RateLimited`）。**原始碼掃描**：`src/agora/` 下除 `backoff.py` 外**所有檔**裡每個 `utc_stamp(` 的引數不含 `next_retry_at`／`write_not_before`（只准 `.until` 或 `.at(`），且至少掃到 4 處（12-17 依 design2 覆審低-4 擴大；#847 已如此實作：`test_c75_no_source_file_but_backoff_formats_a_raw_timer`）。它擋不到換名匯入（`utc_stamp as …`）與不經 `utc_stamp` 的原值讀者（`f"{h.next_retry_at}"`、`datetime.fromtimestamp(…)`）——PR-D 加允許清單（D-h）。**README**：字串斷言含「被擋的那一類可以再試的時刻」與（PR-D 起）「寫入至少比讀取晚一個 `base`」。 | `until` 一律回 `next_retry_at` → 「兩計時器之間的寫入，`next=` ≥ 現在」那格紅；`check` 不填 `kind` → 同一格紅；`failed` 不填 `kind` → `failed(kind="write").until` 與新鮮來源那格紅；四處任一處仍讀 `next_retry_at` → 該處的「四處時刻相同」格與原始碼掃描紅；`background._until` 讀 `hold.until`（或 `next_retry_at`）而不是 `at("write")` → 上傳器 (a)、(b) 兩格紅；`retry_after` 或 `until` 依「現在」重算（`Hold` 是 frozen dataclass、`retry_after` 是欄位；C1d-2 實際做的改壞是「`until` 對現在取 max」）→ 快照格紅；`kind` 預設改成 `"write"` → 直接建 `Hold` 的既有測試（例如 `test_remote_exit_744` 的 C-68 (a) 格）照樣綠，但 `Hold(...)` 不帶 `kind` 那格紅；README 沒補那一句 → README 格紅。 |
| C-76 | **（**已實作 #849**；12-17 補記，§9-3：另加 `StateView.at(kind)`〔與 `Hold.at` 同一規則〕，`outbox_status` 以 `record.at("read")` 取讀取計時器、`record.writes_at` 取寫入計時器）（PR-D；12-17 設計補記 3，PM 指示；design2 覆審低-1 的入口；同日依設計補記 3 審查中-3 改回傳型別）`backoff.Backoff.view(self, now: float \| None = None) -> Lookup`——限流記錄的純讀入口：一次讀檔，同時給「有效記錄」與 `sources.rate_state`**。**型別**（`backoff.py`）：`@dataclass(frozen=True) class Lookup`，欄位 `source: Literal["ok", "missing", "invalid"]`、`record: StateView \| None`；不變式 `record is not None ⇔ source == "ok"`；`source` 就是 `--json` 的 `sources.rate_state` 的值。**讀檔一處**：`read_state` 的本體改成模組私有的 `_load(state_dir) -> Lookup`（只看檔案與格式，不看 scope 與時鐘），`read_state(d)` 就是 `_load(d).record`——對外行為與既有 `read_state` 測試不變，格式與無效規則仍只寫在這一處（C-27、C-52）。`_load` 的分法：開檔得 `FileNotFoundError`（含 state 目錄不存在）→ `missing`；其他 `OSError`（權限、該路徑是目錄…）、超過 `STATE_MAX_BYTES`、不是 UTF-8／JSON、`v`≠1、欄位形狀或 `cap`／`write_not_before` 不合 → `invalid`；否則 `ok`＋`StateView`。**定義（偽碼，順序即規則）**：`lk = _load(self.state_dir)`；`if lk.record is None: return lk`（不呼叫 `wall`、不算 `scope`，與 `check` 的常見路徑相同）；`t = self.wall() if now is None else now`；`v = self._valid(lk.record, t)`（`scope` 在這裡才讀 `rclone.conf` 到 `client_id` 那一行，C-68 (c)、D-f）；`return Lookup("ok", v) if v is not None else Lookup("invalid", None)`——所以錯 scope（別的 OAuth client 的記錄）與未來值也是 `invalid`：檔案在，但這個 client 不認它（README「不會擋你」的那幾種）。**不看過期**：兩個計時器都已過的有效記錄照樣是 `ok`（這時 `check` 兩類都回 None）——這是它與 `check` 的分工。**純讀**：不取任何鎖（不開 `rate-state.lock`）、不寫不刪不建任何檔或目錄、不讀設定（`config` 的 callable 不被呼叫）、不丟例外。**與 `check` 一致**：同一個 `t` 下，`check(kind)` 不是 None ⇔ `v = view(t).record` 不是 None 且 `t < (v.next_retry_at if kind == "read" else v.writes_at)`；不是 None 時 `check(kind).next_retry_at == v.next_retry_at`、`check(kind).write_not_before == v.writes_at`。實作只是 `_load` 與 `_valid` 的組合，不在 `view` 裡重寫 scope／未來值的規則（`check` 可改成經 `view`，不要求）。**呼叫端（`outbox_status`；取代 D-a 的 `rate_hold`）**：整個命令只讀一次時鐘（`now`）；`snapshot_at`＝`utc_stamp(now)`（與 `<until>` 同一個上取整，所以窗內 `snapshot_at ≤ <until>`、窗已過 `snapshot_at ≥ <until>`；設計補記 3 審查 nit）；以 `lk = store.backoff_for(paths).view(now)` 取一次（`backoff_for` 已公開，`store.py` 不加包裝）：`sources.rate_state`＝`lk.source`；`rate_limit` 為 null ⇔ `lk.record` 為 None；`v = lk.record` 不是 None 時 `rate_limit.next_retry_at`＝`v.next_retry_at`、`write_not_before`＝`v.writes_at`（C0 格式記錄兩者相同）、`consecutive`／`scope` 取自 `v`；C-45 (4) 與 C-47 文字行的窗內／窗已過都以同一個 `now` 比 `v.writes_at`（`now < writes_at` 為窗內）；**不呼叫 `rate_hold`／`check`／`read_state`**（兩次讀鐘在邊界會說不同的話；兩次讀檔不是同一個快照），不自己 `stat`／開該檔（C-52）。 | 單元（`tests/unit/test_outbox_status_744.py`，或 PR-D 另開的 backoff 測試檔；`rng=0`、base 5、注入 `wall`）：**`source` 三值**：沒有記錄檔、state 目錄不存在 → `Lookup("missing", None)`；空檔、不是 JSON、`{"v": 2}`、缺欄、超過 `STATE_MAX_BYTES`、該路徑是目錄 → `Lookup("invalid", None)`；以上兩類 `wall`、`scope` 傳會丟例外的 callable 也不丟（不被呼叫）；錯 scope、`next_retry_at` 超過 `t + HARD_MAX_WINDOW_S`、`last_at` 超過 `t + LAST_AT_SLACK` → `Lookup("invalid", None)`（與 `check` 同一組記錄）；有效 → `source == "ok"` 且 `record` 等於 `read_state` 對同一檔回的 `StateView`；對上面每個檔，`read_state(d) == _load(d).record`（既有 `read_state` 測試不改）。`failed(kind="write")` 之後，`t` 取窗內、兩計時器之間、恰等於 `writes_at`、`writes_at` 之後四點：`view(t)` 都是 `ok` 且 `record` 是同一份記錄，且上面的「與 `check` 一致」對 `check("read")`、`check("write")` 逐點成立；C0 格式記錄 → `v.writes_at == v.next_retry_at`；**檔案可解析時**，`now` 省略 → 注入的 `wall` 恰被呼叫一次、給了 `now` → 不被呼叫（`missing` 與解析層的 `invalid` 是 0 次，見上）；純讀守門：`fcntl.flock`、`os.replace`／`os.unlink`／`os.mkdir`／寫入模式的 `open` 守門 stub、`config` callable 丟例外，前後 state 目錄樹（路徑、大小、mtime_ns、內容雜湊）相同。命令層：沒有記錄檔 → `sources.rate_state == "missing"`、`rate_limit` 為 null；`rate-state.json` 寫 `{"v": 2}` → `invalid`、null、exit 0；錯 scope 的有效格式記錄 → `invalid`、null；有效 → `ok`；`AGORA_NOW` 恰等於 `write_not_before` → 文字行是「窗已過」字面、該筆 stage 不是 `retry-wait`；`AGORA_NOW = write_not_before − 1` → 「下次」字面、`retry-wait`；`write_not_before` 帶小數（例 `…100.4`）、`AGORA_NOW` 在它之後不到一秒（`…100.5`）→「窗已過」字面且 `<until>` 不晚於 `snapshot_at`（字串比較）；monkeypatch `backoff.Backoff.check`、`store.rate_hold`、`backoff.read_state` 為丟例外 → `outbox status` 照常回 0、輸出同上。 | `view` 過濾過期（`t ≥ writes_at` 回 `invalid` 或 `missing`）→ 「恰等於／之後」兩點與 C-47「窗已過」格紅；`view` 不經 `_valid` → 錯 scope／未來值格紅；`missing` 與 `invalid` 合併或互換（例如 `_load` 對所有 `OSError` 回 `missing`，或 `view` 對 `_valid` 的 None 回 `missing`）→ 三值格與命令層 `{"v": 2}`／錯 scope 格紅；`view` 取 `rate-state.lock`、寫檔或讀設定 → 守門格紅；沒有記錄檔時先呼叫 `wall`／`scope` → 第一格紅；`outbox_status` 改用 `rate_hold`／`check`／`read_state` → monkeypatch 格紅；窗內判斷寫成 `now <= writes_at` → 「恰等於」那格紅；`snapshot_at` 改成截斷秒數 → 小數那格紅。（`read_state` 不經 `_load`、另寫一份規則不是行為改壞，由結構審查擋。） |

**原契約在 C1 的歸屬與改壞點**（內容照原文；K 表與上表已改的除外）：

| 契約 | 歸屬 | 改壞點（對應測試必須轉紅） |
|---|---|---|
| C-25 (a)～(e) | C1b | 在 `cli.py` 放回一個 `agora-deadline` 字面 → 原始碼掃描紅；恢復 `_UPLOAD_BUDGET` → 掃描紅；`cli_op` 改回臨時屬性 → `get_type_hints` 紅 |
| C-26（依 K-2） | C1b（欄位）／C1c（`classify`） | `str(err)` 帶入 rclone 原文 → 紅 |
| C-30（C0 已做） | — | （C0 已有：不呼叫 `failed()` → 19 格紅） |
| C-32（op 補 `push`；「恰一行」依 C-73：限流行每行程至多一行，期限行照 PR-B） | C1c | `next` 改成下取整 → 與 `rate-state.json` 比對紅；標記行含 rclone 字樣 → 紅 |
| C-33 (R)(A)(B)(D)(W)（`lease inspect` 改依 C-74：仍 8；(A) 的 `import` 讀舊 raw 依 C-59：12） | C1c | 任一類別把 `RateLimited` 對映成 2 → 該類別的格紅 |
| C-35 (c)(d) | C1c | `upload_batch` 逐筆攔截吞掉 `RateLimited` → 同批後續不再呼叫的斷言紅 |
| C-35 (b) | 不做（P-C1-2） | — |
| C-36（取捨見 §4 末） | C1d | 拿掉 `finally` 的刪除 → 例外離開後旗標仍在而紅；上傳器不讓 → 「有新鮮旗標時先睡」紅；在持鎖時睡 → 「另一行程能取鎖」紅 |
| C-37（C0 已做） | — | （C0 已有） |
| C-38、C-31 前景嚴格 | C1d | 前景改回寬鬆 → 壞值格的 exit 1 紅；`show --local-only` 讀這些變數 → 壞值時非 0 而紅 |
| C-39（其餘欄位） | C1c（`rate_limited_exit_code`）／C1d（環境變數清單） | 拿掉欄位 → 紅；`version` 未遞增 → 紅 |
| C-40（(b) 的字面依 C-74 改：`change` 照舊轉 unverified） | C1c | ⑭ 改 `except RemoteStop` → `waiting` 變 `refused` 紅；`acquire_all` 吞 `RateLimited` → 紅 |
| C-41 | C1d | README／說明加「全域公平」 → 掃描紅 |
| C-56 | C1e | 不讀 `TimeoutExpired.stderr` → 「有字樣的逾時」格沒有記錄而紅；上限是期限時丟 `RateLimited` → 期限優先格紅 |

### 4. PR 切分與順序（C1 拆成 C1a～C1e；12-17 加 C1d-2；PR-D 在 C1、C1d-2 之後）

原則：每個 PR 合到 main 都不比前一步差；**會改結束碼的只有 C1c 與 C1d**，且都在 PR 說明列出（C1d-2 不改結束碼，只改機器行 `next=` 與人看行的時刻來源，C-75）。**12-17**：C1a #840、C1e #841、C1b #842、C1c #843、C1d #844 已合（main 0e6a146b）；**C1d-2 #847 已合（main 80ff4eab，含 §8 Q-1）**；PR-D 未實作，是最後一個。順序 C1d → C1d-2 → **PR-D**。**12-17 補記：PR-D 已合（#849，main 914e1cff）；#744 的 PR 全部合併。**順序照 PM 裁定（P-C1-5）；C1e 直接對著 12-16 的整庫列表逾時，所以提前。12-17 依審查 M3 把 29 處機械替換從 C1c 前移到 C1b（順序不變，只是內容移動）。

| PR | 內容（契約） | 檔案範圍 | 測試檔 | 依賴 | 只合到這裡 main 會更糟嗎 | 可能衝突 |
|---|---|---|---|---|---|---|
| **C1a** C0 遺留 | C-63、C-66～C-69 | `backoff.py`、`store.py`、`background.py`、新 `remote_words.py` | 新 `tests/unit/test_backoff_c1a_744.py`；**既有測試一律不改**（含 `test_push_stderr_792.py`，C-69 副本驗證 313 passed） | C0 | 不會：沒有結束碼改變；預設設定下退避的數字與 C0 逐值相同（C-63）；只在「舊記錄的寫入方與這次的失敗方 cap 不同」時衰減改依寫入方；hint 只從尾段取 | 同時期改 `store.py` 頂部常數的單 |
| **C1e** 列表風暴 | C-57 v3、C-56（期限優先序照原文）、`sync` 拆成薄包裝＋`_sync_round`（§2） | 新 `inflight.py`、`store.py`（`sync`、`Drive._run` 逾時分支）、`fake_rclone.py`（若需「先印再卡住」控制） | 新 `tests/unit/test_list_singleflight_744.py`、`tests/unit/test_inflight_744.py` | C1a（`remote_words`） | 不會：成功與失敗都不留痕，既有測試預期不改（讀碼推論；並行的既有測試若依賴「兩個節流同步同時都列表」，實作者以全套測試找出並列給 PM）；在途時同機其他**節流**同步改用本機索引（與 300 秒節流同一種結果）；逾時且有限流字樣時才寫退避，結束碼與今天的逾時相同（`RateLimited` 仍是 `StoreError`） | `sync` 的其他改動（#610、#833 系列）；`_sync_round` 是原樣搬移，有衝突以搬移後的位置為準 |
| **C1b** 結構 | C-25 (a)～(e)、`RemoteStop`（只有 `DeadlineExceeded` 掛其下）、C-70 的 29 處機械替換與 ②③④⑬、新 `exit_codes.py`、新 `remote_exit.py`（期限的標記行，不去重）、新 `show_remote.py`（含 `local_outbox_state`）、`deadline.remote_from_env`、`lease_cli` 的期限標記改由 `remote_exit` 印 | `store.py`、`cli.py`、`cache.py`、`lease.py`、`background.py`、`deadline.py`、`lease_cli.py`、`session_writeback.py`、新 `exit_codes.py`、`remote_exit.py`、`show_remote.py` | 新 `tests/unit/test_remote_exit_744.py`、`tests/unit/test_remote_stop_sites_744.py`（逐點表的殼，先只注入期限）；**既有測試一律不改** | C1a | 不會：純搬移與型別調整；`RateLimited` 仍是 `StoreError` 的直接子類，所以 `except RemoteStop` 只接得到期限，與 C0 相同。證據：審查副本（rev-70）只做 29 處替換、不重掛 `RateLimited`，7 個相關測試檔 260 passed | 動 `cli.py` 的任何單（行數大）；`test_show_remote_744.py` 的 import 路徑（`cli.cmd_show_remote` 留同名轉呼叫，不改測試） |
| **C1c** 限流＝12 | `RateLimited` 改掛 `RemoteStop`、C-23 v2、C-26、C-32、C-33、C-34 v2、C-35 (c)(d)、C-39（`rate_limited_exit_code`）、C-40、C-59 v2、C-70 的其餘各點與 6 處新增穿出、C-72、C-73、C-74 | `store.py`、`cli.py`、`remote_exit.py`、`show_remote.py`、`lease.py`、`lease_cli.py`、`session_writeback.py`、`background.py`、`migrate.py`、`fork_ops.py`、`sync_child.py`、`fingerprint.py` | 新 `tests/unit/test_rate_limited_exit_744.py`（C-33 各類、C-73）、`tests/unit/test_lease_cli_rate_744.py`（C-74）；逐點表的殼加上 `RateLimited`；§5 列的既有測試同 PR 改 | C1b | **不會更糟，但有明講的行為改變**：限流在 `show`（本機無）、`show --remote`、`search --strict`、(B) 寫回、`pull`／`push`／`migrate`、一般 `import` 讀舊 raw（C-59）從 exit 2 變 **12**；`import --session` 仍是 **8**、多一行 `agora-rate-limited import-session`（C-33 (W)）；**`agora lease` 對外不變**（仍是 8＋`agora-lease-unverified`，C-74）；預設 `search` 的退回不再說「連不上 Drive」；窗內非 inline 存檔是 exit 0 帶 `agora-rate-limited upload` 機器行的新組合（C-72）；每個行程至多一行 `agora-rate-limited`（C-73；`agora-deadline` 照 PR-B 不去重）；C-55 的已知差異 (1)～(4) 修掉。**為什麼不能再拆**：`RateLimited` 一旦改掛 `RemoteStop`，C1b 已換好的 33 處同時開始讓它穿出，非 strict 路徑（預設 `search`、`_presync`、`cmd_show` 有本機文件）若沒有同 PR 的 C-34 v2 退回與命令層對映，會從 exit 0 變 2——審查副本實測：重掛但沒有對映，相關測試 20 格紅；不重掛，260 passed。反過來，對映若先合、不重掛，`except RemoteStop` 的限流分支是接不到的死碼，只能靠 monkeypatch 測，沒有先合的價值 | sidecar 若以 exit 2 精確判斷 `show`／`search --strict` 等的限流，要改認 12（MLP 端，未驗）；`agora lease` 不受影響（C-74） |
| **C1d** 讀取優先與設定 | C-71、C-29 的 `intent`、C-36、C-38、C-31 前景嚴格、C-39（`backoff_env` 加 `AGORA_UPLOAD_YIELD_SECONDS`）、C-41 | `backoff.py`、`remote_words.py`（`intent`）、`store.py`（`_run`）、`background.py`、`cli.py`（`_prepare_deadlines`）、`fingerprint.py`、README | 新 `tests/unit/test_read_priority_744.py`；§5 列的既有測試同 PR 改 | C1c（`RemoteStop` 已穿出，讀取命令的 `read_intent` 包在命令層） | 不會，行為改變：前景的壞 `AGORA_BACKOFF_*`／`AGORA_RCLONE_*` 從「一行警告」變 exit 1（P-C1-6）；窗結束後寫入比讀取晚（至少）一個 `base`（預設 5 秒；「至少」見 C-75）；讀取命令在 state 目錄建刪 `read-intent.d/<pid>-…`（C-36 的取捨，見下） | 同時改 `background.run` 的單 |
| **C1d-2** 被擋那一類的時刻（**已合 #847**） | C-75（C1d 結構審查 M-1）；§8 Q-1（PM 同意併入）：`cmd_delete` 非 inline 的機器行 | `backoff.py`（`Hold.kind`／`at`／`until`、`check`／`failed` 填 `kind`）、`remote_exit.py`、`store.py`（`RateLimited.__init__`、`sync` 退回句；淨 0）、`background.py`（`_until` 讀 `hold.at("write")`）、README（`next=` 一句）、`cli.py`（`cmd_delete` 一處，Q-1） | 新 `tests/unit/test_hold_until_744.py`；§5 列的既有測試同 PR 改 | C1d | 不會：結束碼、記錄格式、閘門都不變；只有寫入被擋時 `next=` 與人看行的時刻晚（至少）一個 `base`，回到 C-32「現在 ≥ next 必可放行」；今天沒有已知的 `next=` 讀者（推論：PR-D 未做；sidecar 端未驗） | 同時改 `remote_exit.marker` 或 `background` 訊息的單 |
| **PR-D**（**已合 #849**，main 914e1cff） | C-42～C-52（含下列 D-a～D-h 更正）、C-76；C-72 的「`delete` 被拒＋機器行」測試格（PM 12-17 併入；非 inline exit 1、inline exit 3，設計補記 3 審查中-1 改正原「回 2」） | 新 `outbox_status.py`、`backoff.py`（`Backoff.view`，C-76）、`cli.py`（早分派）、`store.py`（C-49）、`fingerprint.py`、README（**12-17 補記，已合的實際範圍**：另有新葉 `outbox_errors.py`、`publish_results.py`〔`ResultRecorder.failed`／`_flush_errors`〕；`backoff.py` 另加 `StateView.at`；`store.py` 淨 +7，只有五個 `rec.failed` 登記點，§9-1、§9-6） | 新 `tests/unit/test_outbox_status_744.py`；`tests/unit/test_hold_until_744.py`：原始碼掃描改成 D-h 的三條、README 那格的第二個斷言改「至少」（C-75；兩者列在 §5 PR-D） | C1c（C-49 的 kind 用 `classify` v2、`upload_batch` 的 `RemoteStop`）、C1d（`write_not_before`、`Hold` 的兩個計時器、`parse_config`）、C1d-2（`Hold.at` 的選時刻規則與 C-75 的原始碼掃描，D-g、D-h；已合 #847） | 不會：新命令純讀；唯一寫入是 C-49 的旁路檔；README 順手把 C-75 那一句改成「至少晚一個 `base`」（同 PR 改 README 測試那一格，§5） | `upload_batch` 的逐筆攔截（與 C1c 同一批；所以在 C1c 之後） |

**C-36 的取捨**（審查 L4）：讀取意圖旗標使 `show`、`show --remote`、`search --strict`、`lease inspect` 在 state 目錄建 `read-intent.d/` 與一個暫存檔，結束即刪檔（目錄留下）；行程被 SIGKILL 時檔案殘留，120 秒後當 stale 忽略、不刪。這是 PR-B C-9（`show --remote` 唯讀）與 C-62（成功時 state 目錄不變）字面上的新例外，換來的是「上傳器知道有人在讀」。實作時：凡斷言 state 不變的既有測試，若比對到目錄層級而轉紅，就列進 C1d 的 §5 清單請 PM 同意；不改成放在 `/tmp` 或 `$XDG_RUNTIME_DIR`（跨行程要找得到同一個位置，state 目錄是唯一確定共享的地方）。

**PR-D 對照 C0 的更正**（取代 C-44 (4)、C-45 (4)、C-47 的文字行時刻（D-g）、C-52 的對應字面）：
- **D-a**：有效性不能只用 `read_state`（scope 比對與未來值界線在 `Backoff._valid`）。`outbox_status` 用 `store.backoff_for(paths).view(now)`（C-76：純讀、無鎖、經 `_valid`，同一次讀檔也給 `sources.rate_state`；會讀 `rclone.conf` 取 client_id 雜湊，C-68 (c) 之後只讀到那一行），整個命令只讀一次時鐘，不呼叫 `rate_hold`／`check`（12-17 設計補記 3 定案；原寫 `rate_hold(paths, kind="write")`，因答不出窗已過、且自己讀鐘而改）；「截斷規則」一詞作廢（C-27 v2 已改成未來值無效）。C-52 的「不自己解析該檔」照舊，原始碼掃描照舊。
- **D-b**：`rate_limit.write_not_before` 取自記錄裡的值（C-71）：`view(now).record.writes_at`（C-76；缺 `write_not_before` 的 C0 格式記錄＝`next_retry_at`，與 `Hold.at("write")` 同一規則；12-17 補記，C1d 結構審查 L-3），不再以讀取方的 `base` 計算；C-45 (4) 的 `now < write_not_before` 也一樣。記錄有效但兩個計時器都已過時照樣有值（`view` 不看過期），見 D-g。（12-17 設計補記 3 改寫：原為「取自 `Hold.write_not_before`、窗已過時改取 `StateView`」；入口統一為 `view` 後不經 `Hold`。）
- **D-g**（12-17，C-75／C-76；取代 C-47 原字面 `<next_retry_at>`，C-47 本文已改）：C-47 文字行的時刻是寫入計時器 `utc_stamp(v.writes_at)`（`v = view(now).record`；與 `Hold.at("write")` 同一規則），與 C-45 (4) 的 `retry-wait` 那筆的 `next_retry` 同一時刻；`--json` 的 `rate_limit.next_retry_at`／`write_not_before` 兩欄照 C-44 各自原值。`now < v.writes_at` 用「下次」字面；`now ≥ v.writes_at` 用「窗已過」字面（design2 覆審低-1：`_valid` 只排除錯 scope 與未來值、不看過期，記錄要等下一個成功呼叫才清，所以「記錄有效而窗已過」是常態；PM 12-17 接受印過去的時刻、要求字面不誤導）。入口定案為 **`Backoff.view(now)`（C-76，PM 12-17 指示現在定）**，`outbox_status` 不經 `rate_hold`／`check`（D-a），不在 `outbox_status` 裡重寫 `_valid` 的規則。PR-D 依賴 C1d-2（已合 #847：`Hold.at` 的選時刻規則與 C-75 的原始碼掃描）。（12-17 設計補記 3 審查低-1：刪去原先「用 `rate_hold(paths, kind="write")`，所以是寫入計時器」的舊句。）
- **D-h**（12-17，C1d-2 結構審查低-1、design2 覆審低-4；改 D-744-3 的措辭；設計補記 3 審查低-2、nit 補規則與驗證）：PR-D 的 `--json` 要讀 `next_retry_at`／`write_not_before` 原值，所以「原值不准出現在 `backoff.py` 以外」不能一律禁止。PR-D 把 C-75 的原始碼掃描（`test_c75_no_source_file_but_backoff_formats_a_raw_timer`）改成三條：(1) `backoff.py` 以外對 `.next_retry_at`／`.write_not_before` 的屬性存取只准出現在一份明列的允許清單（PR-D 的 `--json` 組 `rate_limit` 的那個函式，以「檔名＋函式名」列，不以行號）；(2) `backoff.py` 以外每個 `utc_stamp(` 的引數不含 `next_retry_at`／`write_not_before`，且含 `.until`、`.at(` 或 `.writes_at`（`StateView.writes_at` 與 `Hold.at("write")` 同一規則，C-47 文字行用它），**或**該呼叫在另一份「非限流時刻」允許清單（同樣以檔名＋函式名列：`outbox_status` 的 `snapshot_at`＝`utc_stamp(now)`〔C-76〕，以及其他非限流時間欄若也經 `utc_stamp`）；(3) 禁止 `utc_stamp` 的換名匯入（`from agora.backoff import utc_stamp as …`）。經 `utc_stamp` 印出的時刻照舊由 C-75 的「至少掃到 4 處」守。**可驗證／改壞**（把掃描寫成吃原始碼字串的函式，自測餵字串，不改正式碼）：非允許清單的函式裡寫 `h.next_retry_at` → (1) 紅；`from agora.backoff import utc_stamp as fmt` → (3) 紅；非限流清單外的 `utc_stamp(now)` → (2) 紅；允許清單裡的函式改寫 `utc_stamp(v.next_retry_at)` → (2) 紅（允許清單只放寬屬性存取，不放寬格式化）；允許清單內的函式換了行號 → 不紅（以名列）；正式碼的掃描本身照舊綠。**12-17 補記（已合 #849，§9-3）**：(1) 的允許清單實作為**空**（`outbox_status` 經 `StateView.at("read")`／`writes_at`，不碰原始欄位名）；(2) 的非限流清單是 `("outbox_status.py", "snapshot")`，並由 `test_outbox_status_744.py` 釘住該檔恰好四個 `utc_stamp(` 呼叫；字串鍵存取（`getattr`／`vars`／`asdict`）不在掃描內，是已知殘留。
- **D-c**：`config.backoff_max_seconds` 用 `backoff.parse_config(os.environ)`（不印、不丟），壞值時該欄為 null；這個命令 stderr 仍只有一行機器行（C-47），不得出現 C-31／C-38 的警告行。
- **D-d**：沒有 `last_kind`（K-3）。
- **D-e**：C-49 的 kind 用 `classify` v2（`RateLimited`→`rate-limited` 依型別）。
- **D-f**：C-43 的「只用 `open(…,'rb')`」包含讀 `rclone.conf` 的那一行；不得寫、不得取 `rate-state.lock`。

### 5. 預期要同 PR 改的既有測試（PM 同意後改；讀碼預估＋審查副本實跑，實作者每個 PR 以全套補全）

- **C1a、C1b**：不改任何既有測試（改了就是越界）。（12-17 補記：C1a 實際改了 `test_backoff_744.py::test_c27_record_is_one_object_with_mode_0600` 的期望記錄加 `cap`——C-63 的必然後果、本節漏列；C1a 結構審查中-1，已隨 C1a 合併。）`test_push_stderr_792.py` 不在任何 PR 的清單裡（H1 依 C-69 解決，副本驗證）。
- **C1e**：預期不改（見 §4 該列的但書）。
- **C1c**：
  - `test_show_remote_744.py::test_c10_rate_limit_words_stay_exit_2_in_this_version`（2→12，正是設計的改變）。
  - `test_backoff_744.py::test_c26_rate_limited_has_no_returncode_and_no_rclone_words` 末行（`classify` other→rate-limited）。
  - `test_backoff_docs_744.py::test_c39_c0_does_not_announce_an_exit_code_it_does_not_print`（C0 刻意留的絆線：C1c 加 `rate_limited_exit_code`；審查 M2）。
  - `test_backoff_gate_744.py`：`test_c53_a_directed_look_is_failed_not_gone`、`test_c53_a_ulid_that_is_not_on_drive_is_still_not_called_gone_while_limited`（`[gate]`、`[fresh]` 兩格；`really_gone` 改為穿出，仍不得判成不存在；審查副本實測轉紅，M2）、`test_c53_segments_are_not_called_gone`、`test_c55_4_a_partial_limit_blocks_the_rest_of_the_same_command`（`edit`／`delete` 的結果碼改為 C-33）。
  - `test_backoff_gate_744.py` 可能要改（審查副本在「機械替換」下仍綠，重掛後要再跑）：`test_c53_delete_session_keeps_the_local_copy_and_the_outbox`、`test_c53_raw_fetch_failure_is_a_plain_error_without_not_found_words`。
  - `test_backoff_uploader_744.py`：`test_c58_the_uploaders_own_lease_look_is_gated`（結果 `waiting`）、`test_c60_inline_in_a_window_still_answers_failed`（C-72）、`test_c55_*` 兩格（若斷言了 C-55 已知差異的值）。
  - **依 C-74 預期不改、若紅就是 C-74 沒做對**：`test_backoff_uploader_744.py::test_c58_five_ids_limited_in_one_command_are_one_wave`（審查在「`lease inspect` 回 12、第一個 id 就停」的舊設計下實測轉紅；C-74 改成逐 id 照舊之後每個 id 都會問到）、`tests/unit/test_measure_lease_r4.py`。
  - **不改**：`test_deadline_744.py::test_c11_classify_table`、`test_backoff_744.py::test_c61_*`（C-23 v2）。
  - **不改**：`test_writeback_deadline_744.py` 的 `test_c16_presync_and_upload_have_separate_budgets`、`test_c22_uploaded_prints_the_marker_and_returns_false`（C-73 只對 `agora-rate-limited` 去重；覆核 N1）；`tests/conftest.py` 不改。
  - **清單外、PM 12-17 同意、已隨 C1c 合併**（補記）：`test_import_session_826.py::test_c13_capabilities_say_import_session_and_nothing_else_changed`（`CLI_CAPS` 加 `rate_limited_exit_code`）、`test_remote_exit_744.py::test_c25a_deadline_is_a_remote_stop_and_rate_limited_is_not_yet`（C1b 自留的翻轉）、`test_remote_exit_744.py::test_d_import_session_refusal_emits_once`（`Refusal.deadline`→`stop`）、`test_backoff_uploader_744.py::test_c54_the_trash_queue_stops_at_the_first_limit_and_keeps_the_rest_quiet`（C-70 ⑤）。
- **C1d**：`test_backoff_gate_744.py::test_c29_c0_has_one_timer_for_reads_and_writes`（C-71）、`test_c31_a_bad_value_is_unset_one_line_and_no_exit`（前景改嚴格；背景仍寬鬆的那半保留）；`test_backoff_docs_744.py::test_c39_capabilities_declare_the_back_off`（`backoff_env` 從四個變成五個，加 `AGORA_UPLOAD_YIELD_SECONDS`；審查 M2）；`test_backoff_744.py` 的 `test_c38_c0_*` 若經前景入口則改，直接呼叫寬鬆函式的不改；C-36 的取捨若碰到目錄層級的 state 快照斷言（見 §4）。**清單外、PM 同意、已隨 C1d 合併**（補記，C1d 結構審查 L-6，都是 C-71／新簽名的必然後果、沒有放寬斷言）：`test_backoff_744.py` 的 `test_c26_*`（`check("read")`）、`test_c27_record_is_one_object_*`（記錄加 `write_not_before`）、`test_c28_*`（要 `started_at ≥ write_not_before` 才清）；`test_backoff_gate_744.py::test_c30_*`（冷機器 `folder_id()` 的 `mkdir` 是寫）；`test_backoff_uploader_744.py::test_c54_*`（`rate_hold(paths, "write")`）；`test_remote_stop_sites_744.py` ①（3 格，替身補 `check(kind)`／`touch_intent`）；`test_import_session_826.py` 的 `CAPS`（加 `AGORA_UPLOAD_YIELD_SECONDS`）；`test_push_deadline_777.py` 的 `SimpleNamespace` 替身補 `no_sync=False`（C1d 增量）。
- **C1d-2**（**12-17 補記：#847 實際只改兩處**——`one_marker` 加 `kind` 參數〔預設 `"read"`，斷言與舊版逐字相同〕、`test_c72_a_delete_whose_inline_purge_was_limited_is_still_exit_3` 一行改傳 `kind="write"`（`purge` 是寫入類）；下面「新鮮來源的寫入格會轉紅」的預估沒有出現；以下為原預估，讀碼）：`test_rate_limited_exit_744.py` 的 helper `one_marker`（比對 `record()["next_retry_at"]` 那一行）改成比對被擋那一類的計時器（加 `kind` 參數，寫入被擋的格傳 `"write"`，比 `write_not_before`，缺欄＝`next_retry_at`）。以閘門來源（`open_window` 寫的 C0 格式記錄，兩個計時器相同）的格不受影響；以新鮮來源（`limit()`，`failed()` 寫入 `write_not_before`）而被擋的是寫入的格會轉紅——實作者跑全套補全清單，開 PR 前回 PM。直接建 `Hold`（預設 read）的格（`test_remote_exit_744.py` 的 C-68 (a) 等）預期不改；`test_backoff_c1a_744.py::test_c68a_the_same_hold_prints_the_same_time_everywhere` 用 C0 格式記錄（兩個計時器相同），`_until` 改讀 `at("write")` 後預期不改。
- **PR-D**（12-17 設計補記 3 審查中-2；PM 同意後改）：`test_hold_until_744.py::test_c75_the_readme_says_which_timer_next_is` 的第二個斷言由「寫入比讀取晚一個 `base`」改成「寫入至少比讀取晚一個 `base`」（README 依 C-75 補「至少」後原斷言必紅；斷言不放寬，只跟著字面）；`test_hold_until_744.py::test_c75_no_source_file_but_backoff_formats_a_raw_timer` 依 D-h 改成三條（加允許清單；「`utc_stamp(` 的引數不含 `next_retry_at`／`write_not_before`」與「至少掃到 4 處」不放寬）。其餘既有測試預期不改（`read_state` 對外不變，C-76）。**12-17 補記（已合 #849；清單外，PM 在第一版實作報告後同意，§9-8）**：另改了 `test_backoff_uploader_744.py`（state 快照排除 `outbox-errors` 前綴，另以 `failures(paths)` 明確斷言該檔內容，沒有放寬既有比對）、`test_remote_stop_sites_744.py`（`REVIEWED_BROAD` 補三筆已審的寬攔截）、`test_import_session_826.py`（`CAPS`／`CLI_CAPS` 補 C-51 的鍵）、`tests/golden/publish_results_c5/generate.py`（`SKIP_STATE` 加 `outbox-errors.json`）；都是 C-49／C-51 的必然結果。
- **清單之外**：P-C1-7 的同意只涵蓋本節列出的格。每個 PR 的實作者跑全套後若有本節沒列的既有測試要改，**開 PR 前**把補全的清單回 PM，經 PM 再同意才改。

### 6. 工單 #744 各項的涵蓋（12-17 grep 已合內容）

- **① `show --local-only`**：已涵蓋。PR-A #748（`cli.cmd_show_local_only`，早分派；`EXIT_LOCAL_MISS = 9`、`EXIT_LOCAL_ERROR = 10`；設計 `744-show-deterministic.md` C-1～）與 PR-A2 #753（`--fingerprint --local-only`）。**不納入 C1／C2。**
- **② 單一 monotonic deadline＋定向取得單一 ID**：已涵蓋。PR-B #758（`deadline.py`、`show --remote`、退出碼 11／13／14）。C1 只把它的例外基底改成 `RemoteStop`。
- **③ 讀寫共用配額的限流退避**：C0 #838 已做「辨識＋持久記錄＋閘門＋上傳器窗內結束」；本節 C1a～C1e 做其餘（退出碼 12、讀取優先、hint、整庫列表單飛）。「總預算」：前景由 PR-B 的期限保證；背景上傳器依 P-C1-2 不睡，沒有需要預算的等待。
- **④ 不觸網的狀態介面**：PR-D，在 C1c、C1d 之後。**12-17 補記：已涵蓋，#849（`agora outbox status [--json]`）。**

### 7. 決定（PM 已裁定，12-17）

| 編號 | 問題 | 決定 | 理由與後果 |
|---|---|---|---|
| P-C1-1 | C-59 v2：窗內一般 `import` 讀不到舊 raw 的結果碼 | **12**＋第一個被限流的 id 一行 `agora-rate-limited presync <id> …`（不是 v2 原寫的 2） | C1c 起限流一律 12，與 C-33 (A)「本機無來源 ID → 12」一致；呼叫端看到 2 只能當一般錯誤 |
| P-C1-2 | C-35 (b) 背景上傳器在鎖外睡到窗結束（總預算 900 秒） | **不做**：保留 C0 的 C-54（窗內結束、不睡）；刪掉 `wait_until_allowed`、`sleeper`、`AGORA_UPLOAD_BACKOFF_TOTAL_SECONDS`（C-38、C-39 的清單同步拿掉） | 少一個長命的睡眠行程與一個環境變數，C0 的行為與測試不動。後果：窗後由下一個會 kick 的指令再起（節流到期或非節流的 `sync`、任何寫回、`push`；節流未到的 `sync` 不 kick），之前 outbox 不送，最長約 `SYNC_THROTTLE_S`（300 秒）加上指令間隔（推論：worker 上 agora 指令頻繁；沒有實測間隔） |
| P-C1-3 | C-57 的機制 | **v3 在途鎖**（state 目錄 fd 的 `flock`，不留痕，既有測試預期不改）；v2 的嘗試戳不做 | 只防「同時在列」，而且**只涵蓋同機、state 目錄已存在的節流同步**；非節流的同步（`_sync_for` 的第二次同步、`strict`）與冷機器不參與（審查 L3 更正：v1 寫的「已把並行降為 1」說過頭）。列表失敗後下一個節流指令會立刻再列（一次一個）。12-16 事故的命令種類沒有現場紀錄，無法確認在途鎖涵蓋了多少；失敗後的節流等真樣本再議 |
| P-C1-4 | `classify` 的限流分類 | **C-23 v2**：依型別；混合字樣照舊歸離線（`test_c11` 不改，`show --remote` 混合字樣仍 13） | 字樣只在一處判斷（`Drive._run`），`classify` 與閘門不會說不同的話 |
| P-C1-5 | C1 的切分與順序 | **C1a → C1e → C1b → C1c → C1d → PR-D**；依賴：C1e、C1b 依賴 C1a；C1c 依賴 C1b；C1d 依賴 C1c；PR-D 依賴 C1c、C1d；C1c 不再拆（§4）。**12-17 補（架構師，不改 PM 裁定的原字）**：C1d 與 PR-D 之間加 **C1d-2**（C-75、D-744-3，依 PM 指示排在 PR-D 之前），C1d-2 依賴 C1d，PR-D 另依賴 C1d-2；以 §4 為準。**12-17 補**：C1d-2 已合（#847，main 80ff4eab），PR-D 是最後一個。**12-17 再補**：PR-D 已合（#849，main 914e1cff），C1a～C1e、C1d-2、PR-D 全部完成 | 12-17 依審查 M3（PM 裁定）把 29 處機械替換從 C1c 前移到 C1b，順序不變、只是內容移動；「C1c 不能再拆」的論證改寫在 §4 |
| P-C1-6 | C-38：前景的壞退避／重試設定 | **exit 1**（與 PR-B 的期限變數一致）；C1d 的 PR 說明與 capabilities 寫明 | PM 確認的事實：sidecar 環境目前沒設過 `AGORA_RCLONE_*`／`AGORA_BACKOFF_*`（只有 2301 試點以手動 shell 設過又 unset）；其他機器**未驗** |
| P-C1-7 | §5 的既有測試改動 | **同意**，在對應的 C1c、C1d 同 PR 改 | 它們固定的是 C0 的「已知差異」或 PR-B 的「這版仍是 2」，正是 C1 要改的行為 |

**審查 rev-70 之後的 PM 裁定（12-17）**：

| 編號 | 決定 | 落在 |
|---|---|---|
| H1 | C1a 不得改既有測試；`classify` 的離線判斷仍讀 `store.OFFLINE_WORDS` | §2、C-69（副本驗證 313 passed、改壞 10 格紅） |
| H2 | 每個行程至多一行限流機器行，取第一個；其餘只印人看的行；`remote_exit.emit` 行程內去重。**覆核 N1（PM 裁定 (a)）**：去重只對 `agora-rate-limited`，`agora-deadline` 維持 PR-B 現狀，不設跨種類旗標 | C-73；C-32、C-33 (A)、C-59、C-72 依它讀 |
| H3 | C1 不改 `agora lease` 的對外結束碼與標記（維持 8＋`agora-lease-unverified`） | C-74、K-12、§4 C1c 列、C-70 ⑰；與 C-40 不矛盾（C-74 說明） |
| M3 | 29 處機械替換前移到 C1b（`RateLimited` 此時仍是 `StoreError`）；C1c 只留重掛與對映 | C-70、§4 |

架構師已判（PM 12-17 未推翻）：R2 N-2（`AGORA_BACKOFF_MAX_SECONDS=inf`／`1e400` 當不合法、用預設，不夾到上限）**不改**——`inf` 不是有限數，「不合法」的說法正確；C1d 的前景嚴格驗證兩者都 exit 1，只剩背景寬鬆時有差，兩種結果的窗都有界。R2 N-1（未來值界線沒有時鐘餘裕：寫入方 cap 86400、hint 極大、時鐘快 1～60 秒時，合法的最大窗被判無效而放行）**不改**——結果是少擋（fail-open，C-27 的方向），只發生在 cap 設到上限的極端組合；要修就得改 C0 的兩個測試（`test_backoff_744.py` 的 `BAD["next_retry_at too far"]` 與 `HARD_MAX_WINDOW_S + 1` 那格），C1a 因此不碰。R2 N-3（「的值不合法」措辭）已在 C0 的增量修正改掉（`超過上限 86400，改用上限`），不再處理。R1 L-2（租約指令可一直延長窗）照 C-58 已承認的副作用，不處理。

**未驗**（沿用並更新）：真 rclone 的限流字樣、hint 格式與哪一種提示最可信（C-67）；P-2（worker 設 `AGORA_RCLONE_*` 後能否在逾時前看到限流字樣）仍沒有真樣本；`flock` 對目錄 fd 在 macOS 與其他檔案系統的行為（C-57 v3；本 worker 的 overlayfs 實測成立）；sidecar 對 exit 12 的處理（MLP 端）；`/proc/locks` 跨 namespace（U-D2，PR-D）。**12-17 PR-D 合併後的總清單與建議的後續在 §9-11、§9-12。**

### 8. C1 實作後的補記（12-17，架構師；對 main 0e6a146b；L-p～L-t、Q-1、Q-2 為設計補記 3，對 main 80ff4eab）

C1a～C1d 已合（#840、#841、#842、#843、#844）。各 PR 的結構審查（團隊目錄 `ARCH-744-c1a-review.md`～`ARCH-744-c1d-review2.md`）列給設計的補記都已併進上文對應的契約；本表只是索引，字面以各契約為準。

| 編號 | 來源 | 補記 | 落在 |
|---|---|---|---|
| L-a | C1d 審查 M-1 | 寫入被擋時 `next=` 與 `retry_after_seconds=` 指不同計時器 → C1d-2 | C-75（新）、C-26、C-32、C-34 v2、C-47、C-68 (a)、C-71、§4、D-g、D-744-3 |
| L-b | C1d 審查 L-1、L-3 | `failed(kind="read")` 的預設、`validate_env` 為嚴格入口、`background_warning`、`touch_intent`、`Hold.write_not_before` 的 None | §2 |
| L-c | C1d 審查 L-2 | `agora lease` 的重試次數壞值當未設、不 exit | C-31 |
| L-d | C1d 審查 L-8、增量審查 §2～§3 | `--no-sync` 的字面：`search --no-sync` 不嚴格；`show --no-sync` 是 Drive 讀取（前景驗證＋讀取意圖、不取期限） | C-38 |
| L-e | C1d 審查 L-7（C1d 已實作） | `intent` 的未知形狀一律 write | C-29、§2 |
| L-f | C1b、C1d 審查 L-4 | `remote_exit → backoff`、`cli → backoff`、`show_remote → backoff` | §2 依賴方向、總圖 |
| L-g | C1b 審查中-1、低-3 | `upload_deadline` 是工廠、以 `ContextVar` 攜帶、執行緒限制；`emit(file=None)` | C-25 (b)、§2 |
| L-h | C1c 審查 §7-1、低-6 | (A) 只有 `import` 照常存；其餘有來源 ID 也是 12；機器行的 op | C-33 |
| L-i | C1c 審查 §7-2 | 「沒有 deadline」含 `drive.deadline` | C-34 v2 |
| L-j | C1c 審查中-1、低-2；C1c 報告 §8 | 上傳的人看行、`delete` 的 inline 3 與機器行、`_presync` 不承諾已存 | C-72 |
| L-k | C1c 審查低-5 | 去重旗標是模組全域、`reset()` 是入口第一步 | C-73 |
| L-l | C1c 審查低-4 | `from_stop` 是公開名 | C-70 ⑱ |
| L-m | C1c 報告 §8 | op 表：`push`→`push`、`pull`→`sync`；唯一清單 `remote_exit.OPS` | C-32 |
| L-n | C1a 審查中-1、C1c 報告 §3.2、C1d 審查 L-6 | PM 已同意、已合的清單外既有測試改動 | §5 |
| L-o | design2 審查（本補記的設計審查）中-1、中-2、低-1～低-6 | 選時刻規則收進 `Hold.at`、上傳器用寫入計時器（讀取類呼叫在上傳批次內被擋也一樣）；C-47 文字行改 `<until>`、列入 PR-D 取代清單；P-C1-5 補 C1d-2；C-26 欄位；不變式只約束 `check`／`failed` 建的 `Hold`、快照語意；README 字串斷言；「顯示時刻集中」只採納規則集中（理由在 C-75） | C-75、C-26、C-47、C-68 (a)、§2、§4、§5、PR-D 取代清單、D-g、P-C1-5、D-744-3、總圖 |
| L-p | C1d-2 結構審查（`ARCH-744-c1d2-review.md`）中-1、低-1～低-5 | Q-1 已決、C-72 非 inline `delete` 有機器行；機器行與 `delete` 的結束碼無關；原始碼掃描的繞法交 PR-D 允許清單；`Kind` 加值時三處一起改；改壞點「`retry_after` 或 `until` 依現在重算」；狀態字樣 C1d-2 已實作 | C-72、C-75、D-h、§4、§5、P-C1-5、D-744-2、D-744-3、總圖 |
| L-q | design2 覆審（`REVIEW-744-design2-2.md`）低-1～低-4 | 窗已過而記錄有效時取 `StateView.writes_at`；C-68 (a) 的格是寫入類 `Hold` 的四處；C-26 的 now 是建立時；原始碼掃描是 `src/agora/` 全部檔 | C-47、D-b、D-g、C-68 (a)、C-26、C-75、D-h |
| L-r | C1d-2 審查（`REVIEW-744-c1d2.md`）低-1 | 寫入計時器「至少」比讀取晚一個 `base`（`failed` 取 `max`）；README 由 PR-D 順手改 | C-75、§4 PR-D 列 |
| L-s | PM 12-17 對設計補記 3 的回覆 | 入口定案 `Backoff.view(now)`（新 C-76）；`outbox_status` 只讀一次時鐘、不經 `rate_hold`；C-47 窗已過的字面；`delete` 被拒＋機器行的測試格併入 PR-D（原字面「回 2」錯，見 L-t）；Q-2 維持 | C-76、C-44 (4)、C-45 (4)、C-47、§2、§4 PR-D 列、D-a、D-g、D-h |
| L-u | PR-D 已合（#849）後的設計補記 4：PR-D 兩輪結構審查（§9 十項、低-1～低-8、低-A、低-B）、兩輪審查（低-1～低-4、交架構師 1～5、L-1～L-4、N-1、N-2）、設計補記 3 覆審低-2～低-4 | 新葉 `outbox_errors`、寫入點在 `publish_results`、`StateView.at`、D-h 實作形、form／stage 詮釋定案、`outbox-errors.json` 的邊界、`Snapshot`、§5 漏列、狀態字樣、未驗與後續 d | §9、標題、開頭補記、PR-D 模組切割／介面／依賴、C-44、C-45、C-46、C-47、C-49、C-76、D-h、§2、§4、§5、§6、P-C1-5、D-744-2～D-744-5、總圖 |
| L-t | 設計補記 3 審查（`REVIEW-744-design3.md`）中-1～中-3、低-1～低-4、nit | `delete` 的結束碼依程式改正（被拒／被跳過 1、inline 被窗擋 3、`FAILED` 3）與 PR-D 的兩格；README 改字同 PR 改測試；`view` 回 `Lookup`（`source`＋`record`），一次讀檔補出 `sources.rate_state`；`snapshot_at`＝`utc_stamp(now)`；舊句 `rate_hold` 刪除；D-h 的三條與改壞、C-72 的改壞；C-76 的 `wall` 次數加條件、定義寫成偽碼；決策清單 D-744-4 | C-72、C-75、C-76、C-44 (4)、C-45 (4)、C-47、C-52、§2、模組與依賴、§4、§5、D-a、D-b、D-g、D-h、D-744-3、D-744-4、總圖 |

**已決**：
- **Q-1**（12-17 PM 同意併入 C1d-2；#847 已實作，C-72 已改；原文保留如下）：非 inline 的 `delete` 在兩個計時器之間（讀已放行、寫仍擋）走到 `background.start` 得 `RATE_LIMITED` 時，exit 0、只有 C-60 的人看行，沒有 `agora-rate-limited upload`（`_uploaded` 的入口與 inline 的 `delete` 都有）。架構師建議**併進 C1d-2**補成一致（`cli.cmd_delete` 一處；不帶 id，與 inline 的 `delete` 同）：C-72 的規則只剩這一個例外，而且 C1d-2 本來就在動這些行的時刻。不併也可以：結束碼不變、資料已在 outbox，只是機器讀者少一行。

**待決（交 PM）**：
- **Q-2**（**12-17 PM：維持**，已決）：C-73 的去重旗標由各測試自己 reset（C1c 審查低-5）。架構師建議**維持**（不改 `conftest.py`；新測試檔照 C1c 的 autouse fixture 做）；要改成 `conftest` 統一 reset，PM 改判 C-73 那一句。

**沒補記的**：C1c 審查低-3（`remote_exit` 的參數型別仍標 `store.StoreError`，§2 寫 `RemoteStop`）——實作沒有收窄，§2 的簽名照舊當目標；不擋，之後動 `remote_exit` 的單順手收窄。C1d-2 審查低-3（`cmd_delete` 與 `_uploaded` 的限流機器行重複三行）、低-5（測試細節）是程式面，不改設計；要不要抽 helper、改 docstring 由 PM 決定。C1d-2 審查範圍外所記的 `cli.py`、`store.py` 另幾處呼叫 `background.start` 而不看 `RATE_LIMITED`（不印機器行）：C-72 只涵蓋 `_uploaded` 與 `delete`，設計不擴（我沒有逐處核對它們的情境），要擴另開 d 單。

### 9. PR-D 實作後補記（12-17，設計補記 4，架構師；對 main 914e1cff）

PR-D 已合（#849）。依據：PR-D 結構審查 `ARCH-744-prd-review.md`（§9 十項、低-1～低-8）與增量審查 `ARCH-744-prd-review2.md`（低-A、低-B）、審查 `REVIEW-744-prd.md`（低-1～低-4、交架構師 1～5）與 `REVIEW-744-prd-2.md`（L-1～L-4、N-1、N-2）。本節記「已合程式怎麼做、設計怎麼讀」；前文各契約的「12-17 補記」短註都指到這裡。行號會漂，一律寫符號名。

**§9-1 模組切割：新葉 `outbox_errors.py`，寫入點在 `publish_results`**（ARCH §9-1；REVIEW 交架構師-4；D-744-5）
- `outbox_errors.py` 只依賴標準庫，是 `outbox-errors.json` 格式的唯一定義（`FILE`、`VERSION`、`KINDS`、`MAX_BYTES`、`MAX_AT`、`read`、`write`）。寫入端 `publish_results.ResultRecorder` 與讀取端 `outbox_status` 共用它。
- 判可接受，不併回、不搬：併進 `outbox_status` 會讓上傳路徑依賴一個 CLI 命令模組（方向倒置）；併進 `publish_results` 會讓它兼管兩個檔的格式，而且 `outbox_status` 要從寫入者模組取讀取函式。
- 原設計寫「`store.py` 的 `ResultRecorder` 旁」是設計錯：`ResultRecorder` 本來就在 `publish_results.py`。實作的寫入在 `ResultRecorder.flush` 的 `finally`（`_flush_errors`），符合 C-49「同一個 `finally` 出口」的本意。登記用 `ResultRecorder.failed(err)`，內部呼叫 `store.classify`；`publish_results → store` 是 main 上既有的延遲 import 邊，沒有新方向。
- `store.py` 只放五個 `rec.failed(...)` 登記點，淨 +7（§9-6）：`upload_batch` 的 `except StoreError` 一處；`_upload_batch` 內段與 session.md 兩個 copy 的 `except StoreError`；確認迴圈的 `rec.failed(unconfirmed[ulid])`（逐 ID 確認查看失敗）與 `rec.failed(listing_error)`（>K 整庫列表失敗）。（設計補記 4 審查中-2 改正：原寫「`_upload_batch` 內 `on_drive` 四處」是錯的——`on_drive` 是五行的區域函式，沒有登記。）沒登記的失敗見 §9-5 (d)。

**§9-2 依賴邊**（ARCH §9-2；REVIEW 交架構師-3；總圖的 #744 節已同步；總圖「依賴方向」的 fc5fe98 區塊沒有 #744 的模組，該處加了指標，併入列在 §9-12 d-1）
- 新邊：`publish_results → outbox_errors`、`outbox_status → outbox_errors`、`outbox_status → deadline`（`config` 的兩個期限欄）、`fingerprint → outbox_status`／`outbox_errors`（只取 `JSON_VERSION`、`FILE` 兩個常數）。
- `fingerprint` 只被 `cli` 延遲 import，方向都由上往下。`background`、`lease`、`publish_results`、`store`、`deadline`、`backoff`、`outbox_errors`、`exit_codes` 都不 import `fingerprint`／`cli`／`outbox_status`（結構審查逐檔 grep），無環。
- `outbox_status` 用到的 `store.` 名字只有 `outbox_folders`、`Paths`、`now`、`backoff_for`，由 `test_outbox_status_744.py` 的 `scan_outbox_status` 以允許清單守（同時禁 `getattr`／`eval`／`import_module`、禁 `rate-state` 字面、`open()` 只准 `/proc/locks`）。

**§9-3 `StateView.at(kind)` 與 D-h 的實作形**（ARCH §9-3；REVIEW ⑤(e)）
- 葉 `backoff` 的 `StateView` 加 `at(kind)`：`read` → `next_retry_at`，其餘 → `writes_at`，與 `Hold.at` 同一規則。所以 `outbox_status` 完全不碰原始欄位名：`--json` 的 `rate_limit.next_retry_at` 用 `record.at("read")`，`write_not_before` 用 `record.writes_at`。比設計原本預期的做法好：設計是把組 `rate_limit` 的函式列進屬性存取允許清單；現在「選哪個計時器」留在 `backoff` 一處，符合 D-744-3。
- D-h 三條的實作：
  - (1) 屬性存取允許清單 `RAW_TIMER_READERS` 是**空集合**。
  - (2) 非限流時刻清單 `NOT_A_TIMER = {("outbox_status.py", "snapshot")}`。它放寬的是整個 `snapshot` 函式，但 `test_outbox_status_744.py` 把 `outbox_status.py` 的 `utc_stamp(` 呼叫**釘成恰好四個**：`backoff.utc_stamp(now)`、`backoff.utc_stamp(record.writes_at)` ×2、`backoff.utc_stamp(record.at('read'))`。`snapshot` 裡多任何一個格式化都會紅。
  - (3) 禁換名、以參照取用、以字串查找 `utc_stamp`。
  - 掃描寫成吃字串的 `raw_timer_scan`，附自測。
- 代價（已知低，§9-10）：
  - 選時刻規則有兩份實作（`Hold.at`、`StateView.at`）。`Kind` 只有兩值時等價；C-75 的「`Kind` 加值時一起改」從三處變四處（`Hold.at`、`StateView.at`、`check` 與 `failed` 的計時器）。
  - D-h (1) 只看 `ast.Attribute`，`backoff.py` 以外以字串鍵取計時器（`getattr(v, "next_retry_at")`、`vars(v)[…]`、`dataclasses.asdict(v)[…]`）不會被抓。這是 lint，不是證明；現況乾淨（原值名只出現在 `outbox_status.py` 的 JSON 鍵字面）。

**§9-4 form 與 stage 的詮釋（定案）**（ARCH §9-4；REVIEW 交架構師-2、低-2；REVIEW-2 L-1）
- form：`.tmp-` → `partial`；`.old-`、`.done-` → `set-aside`；其餘 → `outbox`。`.done-` 是上傳器比對中暫放，或上傳器在 rename 與比對之間死掉留下的，語意就是「擱在一邊」；`form` 的值域不變。
- stage 照 C-45 的順序，第一個成立者勝：
  - (1)、(2) 持鎖 → `owner-mismatch`／`uploading`。owner 讀不到時是 `uploading`。
  - (3) 最後一列 `refused` → `lease-refused`，**不管探不探得到鎖**。
  - (4) 沒人持鎖且窗內 → `retry-wait`，不看 form。
  - (5) 沒人持鎖且 `form == outbox` → `staged`。
  - (6) 其餘 → `unknown`。這包括探不到鎖、以及沒人持鎖的 `set-aside`／`partial`（殘骸，要等下一個持鎖者修復）。
- README 已照這個字面寫（#849 第四個 commit 補了「探不到鎖時仍可 `lease-refused`」）。

**§9-5 `outbox-errors.json` 的邊界（照已合程式寫明，不改程式）**（ARCH 低-1、§9-5、低-A、低-B；REVIEW 交架構師-1、低-1；REVIEW-2 L-2～L-4）
- (a) **「仍在 outbox」的定義**：寫入端是「`outbox/<ULID>` 是資料夾」（`_flush_errors` 的 `(outbox / u).is_dir()`）；讀取端列舉用 `store.outbox_folders`（含 `.old-`／`.done-`／`.tmp-`）。
  - 凡是 `outbox/<ULID>` 不是資料夾、卻還有 `.done-`／`.old-`／`.tmp-` 形的時候，兩端就分歧：下一次 `_flush_errors` 會刪掉該 ID 的記錄，`outbox status` 仍列出它（`set-aside`／`partial`），但 `last_error` 是 null。
  - 例如上傳器 rename 成 `.done-` 之後、`_put_back` 之前被殺（`RemoteStop` 路徑有 `_put_back`，不會留下）。`.old-`／`.tmp-`（F1）是 `stage` 被殺留下的殘骸，上傳批次開頭會不會先把它修回資料夾、使分歧消失，**未驗**（設計補記 4 審查低-5；原寫「只剩被殺這一種」說得太滿）。
  - 不論哪一種，結果都是資訊變少，不會說錯。
  - 兩端改成同一個定義（寫入端也用 `outbox_folders`）列在後續 d-1。
- (b) **批次層級、記最後一個**：`ResultRecorder.failed` 只認 `StoreError`（其他型別忽略），`not-found` 記成 `other`；同一批多次登記時記**最後一個**種類，給該批所有仍在等的 ID（U-D1）。
- (c) **租約拒絕**：被拒的 ID（`publish.REFUSED`）**不新寫**。它先前的記錄照「本批沒有失敗登記→保留」留著，等它送出或隔離時才刪。
  - 讀取端 C-44 (5) 先看 `refused` 列，所以輸出不受影響；只是「檔裡沒有被拒的 ID」不是嚴格成立。
  - 改成連舊記錄也排除，列在後續 d-1。
- (d) **哪些失敗會登記、哪些不會**（設計補記 4 審查中-2 依程式重寫；行號是 main 914e1cff 的 `store.py`，會漂）：
  - **期限與限流一定登記**：`RemoteStop`（`DeadlineExceeded`、`RateLimited`）在上傳路徑的每個 `except StoreError` 之前都先 `except RemoteStop: raise`（`_listing_with_md5`、`_look_at`、`_ids_of` 同樣讓它穿出），最後由 `upload_batch` 的 `except StoreError` 登記。C-49 要回答的「為什麼停」就是這兩種，這一點沒有缺口。
  - **`offline`／`other`（非 `RemoteStop` 的 `StoreError`）只在這五個登記點登記**，其中被就地接住的是四處：`_upload_batch` 段與 session.md 兩個 copy 的 `except StoreError`（:3486、:3503）；確認迴圈的 `rec.failed(unconfirmed[ulid])`（:3566，directed 確認的逐 ID 查看失敗）與 `rec.failed(listing_error)`（:3582，>K 確認的整庫列表失敗）。後兩者是「查看失敗」，不是 `except`；`upload_batch` 的那一處另接住任何沒被吞掉、往外丟的 `StoreError`。
  - **其餘被吞掉、ID 留到下一輪的 `StoreError` 都不登記**（逐處讀碼；`_recreated_by_us`、`_sessions_verdict` 這類輔助函式內部沒有逐一追）：
    - `_prepare_updates`：存在檢查與第二輪檢查的四處 `look.error`（:3036、:3061、:3199、:3215，「直接查失敗」「直接查 sessions/ 也失敗」）；>K 更新回合的整庫列表失敗（:3115，「列不出 Drive 的檔案，N 筆更新留在 outbox 等下一次」，審查中-2 指出原清單漏了它）；第二次整庫列表失敗（:3275，「上傳前再列一次 Drive 失敗」）；讀資料夾 ID 失敗（:3253）；跨輪救回前清資料夾失敗（:3355）。
    - `_upload_batch` 確認階段：讀資料夾 ID 失敗（:3610，以及 `_ids_of` 的補查 :2230）；copy 期間被刪後清資料夾失敗（:3643）。
  - 這些 ID 的 `last_error` 可能是 null 或舊值；同批另有登記時，照 (b) 也會拿到那個種類。
  - **決定（架構師，審查交架構師-1）：維持五個登記點，`:3115` 這次也不登記，不擴大**。理由：
    - 期限與限流已全部涵蓋（上面第一點），C-49 的目的達到。
    - 沒登記的都是 `offline`／`other`，而且散在十處左右、性質各異（整庫列表、資料夾 ID、清資料夾、逐 ID 查看）。只補 `:3115` 會在「整庫列表失敗」裡再切一條沒有原則的線（`:3275` 同性質仍不登記）；要補就該整組一起補，`store.py` 約 +10，要經結構審查（D-744-2 (9)），屬另一張單，不在文件 PR 裡定。
    - 「登記與否」**不是**「批次層級／逐 ID」的二分（原文的說法錯：已登記的 `:3566` 是逐 ID，沒登記的 `:3115` 是批次層級）；正確的讀法是「C-49 實作時選的五個位置」。`last_error` 的意思是「上傳路徑在這五處登記的最後一個失敗」，不是完整的失敗史；README 的「批次層級的事實」涵蓋「給整批」這一半，沒有說「哪些失敗會登記」（列在 §9-12 d-1 的 README 補句）。
  - 若之後要讓 `offline`／`other` 也完整，另開一張（§9-12 的 d-3）。
- (e) **時刻的有效範圍**：
  - `outbox_errors.read` 要求 `0 ≤ at ≤ MAX_AT`（9999-12-31T23:59:59Z，由四位年份的時刻格式推得），否則整檔 `invalid`，所以 `sources.outbox_errors` 會照實說。
  - `outbox_status._past` 另外把印不出的時刻變 null，守的是不經 `outbox_errors` 的 `staged_at`（資料夾 mtime）。兩層職責不同；時刻格式若改，兩處一起看（ARCH-2 低-A）。
- (f) **`publish-results` 的 `ts`**：
  - 只有存在的時刻才算（`_epoch`：形狀對、秒 < 60，且 `time.strptime` 接受）。不存在的日期（`2026-02-30`）→ `last_attempt_at` 為 null、不參與 C-44 (5) 的新舊比較；**`sources.publish_results` 仍是 `ok`**，因為單列的時刻壞了不等於整個來源壞（REVIEW-2 L-3；README 沒寫這句，列在後續 d-1）。
  - 秒 60／61（`…T08:00:61Z`）：`time.strptime` 接受，所以原本會原樣印出、比較時用正規化後的值（REVIEW-2 L-2，原列已知低）。**#850 已改**：`_epoch` 另外拒絕秒 ≥ 60，與不存在的日期同樣處理——`last_attempt_at` 為 null、不參與新舊比較；最後一列是 `refused` 時也不拿它當 `last_error`（`_is_stamp`），改照 `outbox-errors.json` 的記錄；exit 仍 0（`test_outbox_status_744.py` 的 `test_c44_a_row_time_that_is_no_date_is_no_time_and_the_command_still_answers` 兩格、`test_c44_the_helpers_give_none_not_an_error_for_a_moment_that_does_not_exist`）。

**§9-6 `store.py` 淨行數與決策狀態**（ARCH §9-6）
- PR-D 的 `store.py` 淨 +7（`7 0`），全是登記點，沒有新的字樣表、格式化、設定解析、鎖輔助、函式，經結構審查同意（D-744-2 (9)）。
- D-744-4（`Backoff.view`）已實作。

**§9-7 `Snapshot` 與 `render_text`**（ARCH §9-7、中-1；REVIEW 交架構師-5）
- `snapshot` 回 `Snapshot(dict)`：`--json` 印 dict 內容，`window_over` 是實例屬性、不進 JSON。
- `render_text(snap: Snapshot)` 只看 `snap.window_over`。第一版對一般 dict 改比兩個上取整戳記的退路，已依中-1 刪除；窗內／窗已過只剩 `snapshot` 內一個比較（`now < record.writes_at`）。
- 已知低（REVIEW-2 N-2）：`Snapshot.__init__` 的 `window_over` 預設 False（＝窗未過）。今天只有 `snapshot` 一處建立；改成必填列在後續 d-1。

**§9-8 §5 漏列的既有測試**（ARCH §9-8）：見 §5 PR-D 的補記（四個檔，PM 在第一版實作報告後同意）。

**§9-9 設計補記 3 覆審遺留**（ARCH §9-9；`REVIEW-744-design3-2.md`）
- 低-2：開頭補記 3 段的索引改成 L-p～L-t；§2 的 `read_state` 註解改正（本體移到 `_load`，不是改經 `view`）。
- 低-4：PR 切分表 PR-D 列的「降級實作」加作廢註。
- 低-3（README 其餘「晚一個 `base`」）：PR-D 已把同一段兩句都改成「至少」。

**§9-10 已知低、設計不改（程式面，收進後續 d-1）**
- `Lookup` 的不變式沒有在型別內守（`Lookup("ok")` 建得出來；ARCH 低-3）。
- `ResultRecorder.failed(err: object)` 型別過寬（ARCH 低-4）。
- 選時刻規則兩份實作（ARCH 低-2）。
- D-h 抓不到字串鍵存取（ARCH 低-5）。
- `upload.lock` 檔名字面第三份（`outbox_status.LOCK_FILE`；ARCH 低-8，依 D-744-2 (9) 不為此改 `store.py`）。
- `JSON_VERSION` 旁的註解少「改型別」（REVIEW-2 N-1；以 C-46 為準）。
- `window_over` 預設值（N-2）。
- ~~`_epoch` 的秒 60／61（L-2）~~：已做（#850）。

**§9-11 未驗（#744 全部合併後的總清單）**
- **真 Drive 的限流字樣與提示**（C-23 的字樣表、C-30／C-67 的 hint 格式與哪一種可信、C-31 重試旗標與真實限流的互動、`mkdir`／`copyto` 是否同字樣）：
  - C0 的試點機沒有限流樣本。
  - 12-16 的事故有 `RATE_LIMIT_EXCEEDED` 的 upload.log 紀錄（PM 回報次數），但沒有拿原文去核對 `remote_words.RATE_WORDS` 與 `parse_hint`。
  - 現況靠「沒命中就歸 `other`、不猜」與 `Deadline` 保證有界。
- **`/proc/locks` 跨 pid namespace**（U-D2）：測試與審查副本都在同一個 namespace 內實測到真鎖。
  - 推論：部署上 state 目錄在各容器自己的家目錄（部署環境的說明：容器內的家目錄在容器自己的可寫層上，沒有跨容器共享的 volume），上傳器與 `outbox status` 在同一個容器、同一個 namespace，所以跨 namespace 的情境今天不存在。
  - 若之後出現跨容器共用 state 目錄的部署，`lock_holder: none` 可能是假陰性（README 已寫）。
- **sidecar／MLP 的使用**（推論：今天沒有讀者）：
  - C1c 起多個命令的限流從 exit 2 變 12，`import --session` 仍 8 但多一行機器行；C-72 是 exit 0 帶 `agora-rate-limited upload` 的新組合。sidecar 若以 exit 2 精確判斷要改認 12，**未驗**。
  - `agora outbox status --json` 還沒有任何外部呼叫者（換版前檢查是本工單重開的理由之一）。
- **部署**（依 12-17 的部署紀錄，之後沒核對）：C0（capabilities 15）只在一台試點機；其餘機器等部署端（MyLinuxPool）的換版。C1 與 PR-D（capabilities 18）還沒部署到任何一台。
- `staged_at`＝資料夾 mtime 的語意（推論）；`flock` 對目錄 fd 在 macOS 與其他檔案系統的行為（C-57 v3，本 worker 的 overlayfs 實測成立）。

**§9-12 建議的後續 d 單（列出，不開；由 PM 決定）**
- **d-1（建議開，低優先，一個 PR）PR-D 低項收尾**：
  - 內容：§9-10 全部；§9-5 (a) 寫入端改用 `store.outbox_folders` 判「仍在等」（`publish_results → store` 邊已在）；§9-5 (c) `keep` 也排除 `publish.REFUSED`；README 補 §9-5 (f) 那一句，並補一句「`last_error` 一定涵蓋期限與限流；`offline`／`other` 只在部分失敗點登記」（§9-5 (d)）；總圖「依賴方向」的 fc5fe98 區塊併入 #744 的模組與邊、`store →` 那行補齊（設計補記 4 審查低-4／交架構師-2；這次只加指標）。
  - 對外：只有兩個行為改變——`ts` 的秒 ≥ 60 改成 null（已由 #850 先做）；`outbox-errors.json` 的內容更貼 C-49（讀取端輸出不變）。其餘不改結束碼、不改 `--json` 形狀、不升 `v`。
  - 可順手併入 §8「沒補記的」三項：`remote_exit` 參數型別收窄、`cmd_delete`／`_uploaded` 重複的三行、其他 `background.start` 呼叫點不看 `RATE_LIMITED`。後者要先逐處核對，可能另拆。
  - **不**含擴大 `rec.failed` 的登記點（§9-5 (d) 的決定）。
- **d-3（不建議現在開；有人要再開）`offline`／`other` 的登記補齊**：§9-5 (d) 列的十處左右沒登記的失敗整組登記（不只 `:3115`），`store.py` 約 +10，要經結構審查（D-744-2 (9)）；也可以先評估改成在 `_listing_with_md5`／`_look_at`／`folder_ids` 的共用處登記以減少點數。只在有人要從 `outbox status` 回答「為什麼這筆一直不走」而 `last_error` 為 null 時才值得做。
- **d-2（建議開，要 PMO／本人提供樣本）真限流樣本核對**：
  - 用 12-16 事故留下的 upload.log 片段（若還在），或下一次真的 429，取 rclone stderr 尾段原文，核對 `remote_words.RATE_WORDS`／`NOT_RATE_WORDS`／`OFFLINE_WORDS` 與 `backoff.parse_hint`。
  - 結果：更新字樣表並加測試，或把「未驗」改「已驗」。
  - 架構師不自己讀真資料，樣本由 PM 提供（去識別化）。
- **不建議開**：
  - `/proc/locks` 跨 namespace（理由見 §9-11；出現共享 state 的部署時再開）。
  - tui／`sync_child` 的限流畫面文字（範圍外一節既有說明，沒有使用者回報）。
- **不在本 repo（交 PMO 決定）**：
  - MyLinuxPool 端：sidecar 認 exit 12 與 C-72 的新組合、換版前改用 `agora outbox status --json` 判斷 outbox 是否清空。
  - C1＋PR-D（capabilities 18）的部署：建議 PM 比照 C0 的部署說明另寫一份交 PMO，並在那時取 U-D2 與限流樣本的實測。

## 範圍外與不確定處

- **未驗（需真 rclone 與真遠端）**：限流時 rclone 的 stderr 實際字樣（C-23 清單、特別是 `Quota exceeded` 類是否為每分鐘限流）；是否存在可解析的 retry 提示、格式為何（C-30）；`--retries`／`--low-level-retries` 與真實限流的互動（C-31）；`mkdir`、`copyto` 等寫入類子命令在限流時是否也回同樣字樣。實作時以真樣本取樣，沒有就保留 `other`，不猜。
- **未驗**：`/proc/locks` 在容器 pid namespace 內對跨行程 flock 的可見性（U-D2）；`staged_at`＝目錄 mtime 的語意（推論）。PR-D 合併後的總清單、推論與建議的後續 d 單見 §9-11、§9-12。
- 上傳器每次 rclone 呼叫的上限（無前景期限）仍不在範圍（PR-B 的範圍外；本文的上傳器預算只管退避等待）。
- 匯出本身（大 raw）慢造成的 `import` 逾時，PR-B 與本文都管不到。
- 跨容器／跨機器全域公平：做不到，已誠實宣告（C-39、C-41）。
- tui 與 `sync_child` 的畫面文字不改；它們遇到限流時的使用者可見訊息仍是舊的「失敗／離線」說法（但不會放大請求）。若需要，另開 d 單。
