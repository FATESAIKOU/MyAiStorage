# #662 疑似派工與 PMO harness（設計 v2）

MyPMO 側同步 PR 待 PMO 提（關鍵字表、完成標記表與向量）。

狀態：作者模式設計提案，待非作者依架構清單審查；PR 2 須經 PMO 取得本人核准才合併。基底 c7545791；依據 MyPMO PR #620（e23357a）及 #662。這是設計，不是已上線行為。

## 範圍與模組

PR 1 在 `src/pmo/inbox.py` 增加與 MyPMO #620 同判定的疑似派工標記；判定範圍只比 config（`is_secretary`／`is_dispatch_channel`）；其他頻道由 config 排除，且仍須通過既有 `is_call` 及先行分流；不自動建單。PR 2 只改 PMO harness 的兩句及其版本、文件與測試守門。兩個 PR 都由他人實作；不 import MyPMO。

`inbox` 負責純判定及收信事件；`ledger` 仍持有去重與帳本，`tick`／`inbox read` 透過既有 `process_messages` 消費事件。新介面 `is_suspected_dispatch(msg: Mapping, config: Any) -> bool` 接受現有訊息形狀；使用既有 `as_dict`、`_looks_like_work`，判定範圍只比 config（`is_secretary`／`is_dispatch_channel`）；其他頻道由 config 排除。判定不依賴收件人；事件分支另受 C-3 限制。常數與此函式可由 inbox 匯出供測試，無新 CLI 或狀態格式。依賴方向沿用 inbox → ledger／ports；不引入跨 repo 執行期依賴；總圖記錄事件邊界。

## 可驗收契約

- **C-1 判定**：`is_suspected_dispatch` 判定範圍只比 config（`is_secretary`／`is_dispatch_channel`）；其他頻道由 config 排除。僅在設定的頻道與身分均相符、`_looks_like_work` 為 false、`str(content or "").strip()` 非空、內容未以 `？`／`?` 結尾、未包含任一問句標記或完成／否定標記、且含任一祈使片語時回 true，其餘回 false。依 MyPMO #620 原樣逐字比對，不做語意推論或正規化。
  - 祈使片語（順序照來源）：`請派給`、`請幫我開單`、`幫我開單`、`幫我建單`、`請幫我建單`、`請分派`、`幫我做`、`請派`、`留個構想單`。只收有證據的詞；`開個單`、`建個單`、`留個單` 因子字串會誤中單據／單位／單獨，不收，之後若有真實漏判再依證據加（必要時加排除詞）。
  - 問句標記：`嗎`、`呢`、`如何`、`怎麼`、`為什麼`、`誰`、`要不要`、`需不需要`。
  - 完成／否定標記：`已開單`、`已經開單`、`已建單`、`已經建單`、`不開單`、`不建單`、`不用開單`、`不用建單`、`已留個構想單`、`已經留個構想單`。
- **C-2 拒絕**：判定範圍只比 config（`is_secretary`／`is_dispatch_channel`）；其他頻道由 config 排除。設定不符的頻道、寄件者（包括自稱本人）、空內容、符合 `_looks_like_work` 的樣板、問句或完成／否定標記，即使包含祈使片語也回 false；未含片語也回 false。`_looks_like_work` 實際使用 `TITLE_RE`，要有 `# 工作：` 後非空標題；不可把單獨 `# 工作：` 擴充成另一規則。
- **C-3 優先與事件**：`decision_latest`、`should_poke`、decision submit、群請求照現有順序，後兩者的 `continue` 優先於叫人；隨後 `is_call` 必須為 true，秘書且該 id 尚未叫人 ack 才判 C-1。兩者同時符合只輸出 `[secretary] 疑似派工，PMO 判讀 id={msg.get('id')} channel={msg.get('channel')}`，取代該次 `[secretary] 叫人 id=... channel=...`，仍執行既有叫人 ack；不建 `items`、不自動派工。廣播、未點名／提及 PMO、自己寄的信即使純判定為 true 也不輸出此事件；樣板走既有工作解析。
- **C-4 既有分流與失敗**：已通知的 id 繼續輸出 `[secretary] 叫人 id={msg_id} 已 ack 過，略過重複 ack`，不再輸出疑似事件或重送 ack；送 ack 失敗仍輸出既有 warn、不記 call 去重，下次可重試。成功則按既有流程記 `notified.call`。獨立 poke、decision、group handoff、非秘書叫人、其他頻道叫人、樣板的工作／不合規事件與其副作用依現有分流處理。既有 ack 文本仍是「叫人只回答，不會建單或派工；要派工請在 … 用工作樣板送。」這是與疑似標記並存的可見限制，PM 決定是否另開單處理，不能在本 PR 偷改。
- **C-5 向量與同步**：PR 1 將 MyPMO `tests/dispatch/test_inbox.py` 的正例與反例保存為字面測試資料，資料檔頭標記 MyPMO PR #620／e23357a；以字面九項斷言 `tuple(字面) == DISPATCH_INTENT_KEYWORDS`，不得從被測常數產生預期資料：正例逐一使用 `f"這件事{kw}給相關隊員處理"`、kw 使用 C-1 的九項；反例依序為 `目前進度如何？`、`為什麼還沒開單？`、`這需要開單嗎？`、`要建單嗎？`、`這件事你覺得該派給誰？`、`這件要怎麼分派比較好？`、`目前進度如何，需要建單嗎？`、`這張單我已經建單了`（來源向量包含要求的七個反例及另一個一般提問）。兩 repo 各自跑同一資料與預期；任何一邊改判定或向量，該 PR 作者須提出另一 repo 的同步 PR，兩邊 PM 協調審查與部署，PMO 追蹤兩邊直到同步；CI 不跨 repo，部署間可能暫時不同步。完成標記表也以十項字面依序斷言相等；新增真實句正例 `幫我留個構想單，內容是分析這個問題`，以及 `幫我留個位置`、兩項新增完成標記各一例、單據／單位／單獨與「不要開個單了」等誤中句和 `要不要開個單？` 反例。另加含關鍵字的問句、完成／否定、配置不符等負例，避免原反例未含片語而無法驗證排除規則。

## PR 2：harness 逐字改寫

新增 `atelier/pmo/pm/v11.md`，從 pmo pm v10 複製，更新 id／version、版本說明與 `generated` 的實作者模型及日期，保留其他內容；這是 pmo 系列自己的下一版，與 worker-team PM 的版本無關。以下為 MyPMO PR #620 內文的兩組原文→新文；實作時保留 v10 原行的 Markdown 強調與其餘同一行文字，只替換對應句子：

1. 原文：`派工：只有同時符合三件事才算——訊息在派工 channel、寄件者是秘書身分、內文是固定樣板。算派工的才建收件項目、機械 ack、之後排工單；其他 channel 的樣板一律不建單。`
   新文：`派工：在派工 channel 內、寄件者是秘書身分，且符合固定樣板或內文明確要求派工的一般訊息（系統標為「疑似派工，PMO 判讀」）。固定樣板直接建收件項目；疑似派工由 PMO 判讀後建單／派工。其他 channel 一律不建單。`
2. 原文：`派工 channel 內第一行不是樣板開頭的提問（例如「進度如何？」）也是叫人。`
   新文：`派工 channel 內第一行不是樣板開頭、且無明確派工意圖的提問（例如「進度如何？」）才是叫人；有明確派工意圖的一般訊息屬疑似派工。`

`dont` 及其他規矩保留。v10 的 do 第 1 步二選一與 judge「拿不準就當不是派工」與疑似派工有衝突：疑似派工以 know 與 tick 事件為準，這兩處預設不適用於疑似派工。PR 2 說明請 PMO／本人決定是否一併修改；本提案只改上述兩句。兩句與 C-1 的字面偵測邊界及 C-4 的 ack 限制一併交 PMO 說明。

**C-6 守門契約與完整測試清單**：`tests/unit/test_atelier_harness.py` 新增 `PMO_V11_NEW_SENTENCES`，逐字釘住以下可連續比對片段，`findings_for` 僅對 pmo pm v11 起套用：

- `在**派工 channel**內、寄件者是秘書身分，且符合**固定樣板**或內文明確要求派工的一般訊息`
- `（系統標為「疑似派工，PMO 判讀」）`
- `固定樣板直接建收件項目；疑似派工由 PMO 判讀後建單／派工`
- `其他 channel 一律不建單。`
- `派工 channel 以外的訊息一律是叫人；`
- `才是叫人；有明確派工意圖的一般訊息屬疑似派工`
- `樣板開頭有了卻壞掉的，才是不合規的派工。`

append-only 的 `REPLACED_SENTENCES[("pmo/pm", 10, 11)]` 精確登記 v10 被替換的兩個完整 Markdown 行及原因，仿 v9→v10 T-9；新增 `test_pmo_v11_drops_the_two_v10_lines` 斷言兩個完整舊行均不存在。測試 v11 新片段任一刪改失敗、任一未核准舊行刪除失敗、其餘舊行保留、v10 不受新句約束且舊 gate 通過；保留 `PMO_V2_KEY_SENTENCES` 的獨立行。更新 `test_pmo_v10_is_latest_and_has_matching_version_flags` 為 v11 最新及版本旗標，pair 測試的 `test_a_listed_replacement_needs_its_own_pair` parametrize 加 `PMO_V11_REL`，檢查其他 gate 對 v11 相容。更新 `docs/atelier/harness.md` 最新版及 v11 關鍵句說明。

## 測試與切分

- PR 1：`src/pmo/inbox.py`、本 repo 測試資料及單元測試、`skills/pmo/SKILL.md` 事件表新增疑似派工事件及 PMO 讀信判讀、建單／派工的反應；`tests/unit/test_pmo_skill_consistency.py` 列入受影響測試。C-1／2／5 以純判定參數化跑來源正反例及每種排除條件；C-3／4 以假 port 和隔離 ledger 測初次、重複、ack 失敗重試、點名／提及／廣播、decision submit、群請求、urgency poke、樣板與其他頻道；驗精確事件、ack 次數與帳本。既有 `tests/unit/test_pmo_inbox.py`、`test_pmo_inbox_trust.py`、`test_pmo_decision.py`、`test_pmo_tick.py` 的分類、叫人 ack 和 tick 輸出斷言先盤點並保留；有明確匹配新事件的案例才更新期望。使用 `uv run pytest` 與既有隔離 fixture；不連真服務。
- PR 2：新增 v11、harness 測試與格式文件；跑 `uv run pytest -q tests/unit/test_atelier_harness.py`，依 C-6 驗證。

## 上線順序與驗收

PR 1 先合併並部署；PR 2 可先開好等本人核准，但不得先於 PR 1 部署完成合併。PM 安排 Mac `angareion-stable` 升至包含 PR 1 的 bundle，核對實際執行版本含該合併 commit；以秘書身分在 `secretary-pmo` 送含片語的一般訊息，執行 `pmo tick`，確認印出 `[secretary] 疑似派工，PMO 判讀 …`；再送含片語問句，確認仍是叫人；比較前後 `pmo inbox list`，確認沒有新增項目。任一項失敗或版本無法確認時記錄證據並交 PM 排除，不宣告上線完成或合併 PR 2。此實機驗收由 PM 安排，設計與測試通過不代表已上線。

## 架構檢查、取捨與風險

SOLID：S，分類留 inbox、狀態留 ledger（C-1～4）；O，新增純判定及事件分支，既有路徑用回歸驗證（C-3／4）；L，既有訊息形狀及呼叫端不變（C-1／3）；I，不增加 CLI 或狀態介面（C-3／4）；D，沿用 port 替身，不直接依賴外部服務或另一 repo（C-5）。不採自動建單（需求明定交 PMO 判讀）、引入 MyPMO import（部署耦合）、把判定獨立於 is_call 直接輸出（會擴張廣播及既有前置分流）。

C-1 是字串篩選，可能漏掉未列的明確要求，也可能因問句標記出現在非問句中而排除；PMO 判讀與跨 repo 同步不能取代語意辨識。#658 的 c7545791 改 `tick.py` 等，不改 inbox；#660 issue 的收信 spool 已拆 #661，send／reply 設計審查中，與本設計的 inbox 分類以目前所見檔案分工，但 #661 如改 `process_messages` 入口或測試有整合衝突，PM 須在合併前重核；尚未驗其最終 diff。作者模式須非作者審查；PM 定驗收，PMO／本人決定 PR 2 核准，PM 決定 C-4 後續。
