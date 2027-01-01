# harness 檔的格式（一頁）

harness ＝ 一個職務一個版本的 UTF-8 Markdown 檔，放 `atelier/<team>/<role>/v<N>.md`；識別 `atelier:<team>-<role>@v<N>`——識別、版本與路徑是同一件事的三個寫法。frontmatter 的 `team` 欄位說的是**系列**（欄位名沿用 `team`，程式與檔名都不改）。spec 全文：`openspec/specs/atelier/spec.md`（`v1` 起的變更已併進主 spec；原 delta 在 `openspec/changes/archive/2026-10-25-atelier-pm-harness-v1/specs/atelier/spec.md`）；檢查在 `tests/unit/test_atelier_harness.py`（格式＋append-only；接 CI 是已歸檔的 atelier-v0 change 的 tasks 2.6，未做）。

**現況**：`atelier/worker-team/pm/` 有 `v0.md`（期 1 單人暫定）、`v1.md`（有隊員的 PM）、`v2.md`（#200：c／d 由該 repo 的 PM 自己 merge、team PM 不 merge；環境不再寫死清單）與 `v3.md`（#320：b 與全部 c 的設計必經專案架構師，PM 不越過架構師定介面；未開席的專案照 v2 做）；`impl/` 與 `rev/` 各有 `v1.md`（隊員專屬的實作與審查職務，`draft`）；`arch/` 有 `v1.md`（#319：worker-team 的架構師職務，每專案一位，`draft`）、`v2.md`（#403：把「常駐」改成「按需開」——PM 需要設計或結構審時才開，用完照環境說明的關閉步驟關掉；其餘職務不變，`draft`）、`v3.md`（#432：capabilities 加 `comm`，`know` 加一句中性說明；其餘職務不變，`draft`）、`v4.md`（#434：設計交付、審查結論或退回都一定發訊息給 PM，只回文件路徑與結論；「審查什麼算做完」補「訊息已送出」；其餘職務不變，`draft`）與 `v5.md`（#864：`do` 加「最小做法的階梯」——要不要存在→既有的能不能重用→標準庫／平台→已裝相依→最少的新碼，安全與資料防護不砍；設計文件必含加「精簡」一段；其餘 v4 句原樣保留，`draft`）。**arch 的 `v1`～`v5` 已被 `v6` 取代**——`atelier show atelier:worker-team-arch` 不給版本讀到 `v6`；舊版因為 append-only 不改，不會自己標 `deprecated`。另有 `pm/v4.md`、`impl/v2.md`、`rev/v2.md`（#236：capabilities 加 `comm`，`know` 各加一句中性說明）、`pm/v5.md`（#434：每件事都在前進——每派一名隊員或觸發一次 CI 就替自己排一個叫醒，醒來查實際狀態，不是等訊息；開機查現有排程、缺的補排且不重複排；一件事結束就取消它的叫醒；brief 必寫「報告寫完（做完、卡住或要決定）一定發訊息給 PM」；「做完」改看隊員已停下且報告檔真的存在；沒有叫醒的環境照環境說明等待）、`impl/v3.md` 與 `rev/v3.md`（#434：交件（做完、卡住或要決定）一定發訊息給 PM，只回報告路徑；送不出訊息就不算交件；`do`「報告」的舊句換掉，不是並存）；`impl/v4.md` 與 `rev/v4.md`（#724：送訊沒送出就有限次重試，仍失敗就留待補發檔並在報告最後一行註記、停下等 PM 來查（不無限重試）；工具呼叫被 hook 改寫就原樣再送一次；加三條危險指令界線；v3 的送不出句併成一條、不並存；其餘 v3 句原樣保留，`draft`）；`impl/v5.md` 與 `rev/v5.md`（#739：`know` 加「可用技能」小節，只以名稱與用途引用 ponytail、ponytail-review、ponytail-audit、ponytail-debt，不貼技能全文，不執行其 hooks、不使用 ponytail-task-to-pr，註記鎖定的來源 commit；其餘 v4 句原樣保留，`draft`）；`impl/v6.md` 與 `rev/v6.md`（#762，**impl 的最新版；rev 的最新版是 v7**：`know` 加一條「先看 input 與 brief 檔（input 裡指到的路徑）再下結論；兩者都沒有任務時才回『沒有未完成的工作』」；其餘 v5 句原樣保留，`draft`）；另有 `pm/v6.md`（#448：PR 內文第一行作者行、PR 留言第一行審查結論須對準目前 head；head 變了含 rebase／補 CI 登記 commit 要再留言；merge 前確認兩行都在、審查對準目前 head、CI 綠）；`pm/v7.md`（#455：要 CI 時可以自己 dispatch `ci.yml`、`ref` 填自己的分支，動真機或改設定的 workflow 仍不行；開隊員一律帶 `remember:false`）；`pm/v8.md`（本人 11-22 決定：孿生壓縮寫成固定機制——長對話的 K-1 超過 N 時向 PMO 提出，PMO 與拋棄式操作員做切換，PM 做前後與 T-5 自評；探針錯不切換、一天最多 2 次、退回明指舊 session；PM 不自己關自己；只動 worker-team pm）；`pm/v9.md`（PMO 11-22 21:47Z 同意：T-8 記錄分工——PMO 與操作員記切換的 S、T、K-1p／K-1c、探針結果、時刻與回退，並交 `twin-switches.jsonl`；PM 只回報 K-1r 與 T-5 自評；取代 v8 的 T-8 句，其餘每一句原樣保留）；`pm/v10.md`（PMO 2026-11-27 轉達本人的決定，依 439 附錄 A.3：T-9 衛生改成明指 session 的固定順序——fork 時不帶 `role:`、探針用 `twin-probe:` tag、判「對」才加 `role:`、重開用 `session: T`、回退摘 `role:` 再明指 S；取代 v9 第 7 項的 T-9 舊句，其餘每一句原樣保留）；`pm/v11.md`（#580：統一派工範本、接單佔位與合併條款；保留 v10 的關鍵句）；`pm/v12.md`（GitHub 403 時急件走 direct、補發留痕；保留 v11 條文）；`pm/v13.md`（#762：派工開隊員步驟加一行——私有 repo、含私人資訊或不確定時 role open 一律帶 `data:"real"`，公開 repo 才用 `public`，Gateway 不替你判定；其餘 v12 句原樣保留）；另有 `rev/v7.md`（#864：ponytail-review 由「需要時載入」改為每次審查必做，把它的要點（含精簡六類）寫進 `do` 的「精簡審查」，審查留言第一行不變、另加一行「精簡：已最小」或「精簡：可刪 …（位置）」；v5 的技能句拆成兩行，其餘 v6 句原樣保留，`draft`）。**`pm` 的 `v0`～`v16` 已被 `v17` 取代、`impl` 的 `v1`～`v5` 已被 `v6` 取代、`rev` 的 `v1`～`v6` 已被 `v7` 取代**——`atelier show` 不給版本會讀到 `pm` 的 `v17`、`impl` 的 `v6`、`rev` 的 `v7`；舊版因為 append-only 不改，不會自己標 `deprecated`。 之後 `pm/v14.md` 與 `impl/v7.md`（本人待決 190＝A）：加唯一例外——本人核准的計畫寫明由操作員執行的步驟，可由指定的隊員執行（派工 brief 附題目 id、答覆 id 與計畫位置，隊員自己查得到才做；憑證的值不可看、不可印）；其餘規則不變。 再後有 `pm/v15.md`（MyLinuxPool#3452；本人 2026-12-28「上限到就切 沒必要限次數」：孿生切換不限每天次數，改成 24 小時內中止滿 3 次、或切換後用量仍在硬上限以上就停下回報；到硬上限由環境自動切換，自動沒動時才手動提出；取代 v8 起的「一天最多 2 次」；其餘句子原樣保留；等環境升版驗過才發佈使用）。

**#1071（團隊直談、只有四種事找 PMO）**：新增 `worker-team/pm/v16.md`、`pmo/pm/v13.md`、`worker-team/arch/v6.md`，舊版一個字不動。三份都只換逐字列在測試 `*_CHANGES` 的幾句，其餘原樣；正文字數不比舊版長。`v16`：找 PMO 的四種事集中寫在 `judge`（PM 與架構師談不攏也算）；跨團隊介面由架構師跟對方談，PM 只談技術與順序；team PM 不 merge、回報 PMO 由 PMO merge。`pmo/pm/v13`：「知會你」「由你協調」改為團隊直談、結果寫在單上；停住判斷改看單上（v7 的舊句由 v13 取代）；職務、回報格式、真機與跨 repo 順序的句子跟著改。`arch/v6`：停下來問 PM 的條件刪掉「設計依賴另一個專案」，do 2 加上「設計牽涉別的專案，直接跟對方架構師或 PM 談，寫在單上」；其餘只縮短用字（容量與排序句沒動）。`pm` 最新是 `v16`、`pmo` 的 `pm` 最新是 `v13`、`arch` 最新是 `v6`。

**#1080（生活部門 PM 跟上團隊直談）**：新增 `life-team/pm/v4.md`，`v3` 一字不動。只換測試 `LIFE_PM_V4_CHANGES` 列的 9 句（少發訊息兩處（收到、進度中不發，另一處指向它）、交接對照交接檔、跨部門依賴直接交給對方的 PM、後續問題寫進回報由 PMO 另開、做完回報 PMO 一則、四種事才找 PMO、直接問本人的例外不再說「其他都經 PMO」、dont 的跨專案請求），其餘原樣；正文字數不比 v3 長。守門同 #1071：`LIFE_PM_V4_FORBIDDEN` 放回舊句會紅，逐字守門 `test_the_new_body_is_the_old_body_with_only_these_sentences_changed` 也含 v3→v4。`life-team` 的 `pm` 最新是 `v4`。

`atelier/pmo/pm/` 有 `v1.md`（#226）、`v2.md`（#246：對齊 MyPMO handbook `44ec9dc`——合併規矩含過渡條、PR／審查第一行慣例、秘書＝PMO 的叫人與派工）、`v3.md`（#308：`secretary-pmo` 的群請求只由 `dispatch.py inbox` 腳本處理（H1）、被叫醒收到 `[group-pending]` 先 `inbox group list` 再 `run`／`reject`（H4））與 `v4.md`（#321：權限級別加上與 PM 同級的專案架構師、不越過架構師定介面、代理與過渡句）；另有未歸檔的 `v5.md`（T-7 S1：daily 工具換成本 repo 的 `pmo`，tick 印 `[group-handoff]`）、`v6.md`（#408：等待與例行監看交給 PMO 自己的隊員或定時叫醒、收信入口寫成環境指定的單一入口、工具呼叫被 hook 改寫而無判定時把改寫後的呼叫原樣再送一次）、`v7.md`（#434：PMO 監看各 PM 的事項有沒有在前進——停住超過相稱的門檻就戳那個 PM，戳一次後替自己排叫醒回頭再查，仍停住才再處理；收掉團隊前也確認該事項的叫醒已取消；宣告 `comm`）與 `v8.md`（#455：開隊員一律帶 `remember:false`，長期角色照預設）；另有 `v9.md`（本人 11-22 決定：孿生壓縮是固定機制——PMO 的 K-1 超過 N 時提出，由巡檢隊員或拋棄式 agent 當操作員、定時叫醒或無人值守腳本執行切換，PMO 不自己關自己；T-8 記錄由操作員與執行者交 `twin-switches.jsonl`，PMO 只回報 K-1r 與 T-5 自評；每一句 v8 原樣保留，只新增）。另有 `v10.md`（PMO 2026-11-27 轉達本人的決定，依 439 附錄 A.3：同一 T-9 衛生順序，角色 id 寫成 `<該角色的 id>`；取代 v9 第 7 項的 T-9 舊句，其餘每一句原樣保留）。另有 `v11.md`（#662：依 MyPMO PR #620 改寫叫人與派工兩句，疑似派工交 PMO 判讀；其餘內容保留）。**`v1`～`v13` 已被 `v14` 取代**——`atelier show atelier:pmo-pm` 不給版本讀到 `v14`；舊版因為 append-only 不改，不會自己標 `deprecated`。另有 `v12.md`（MyLinuxPool#3452：同 worker-team `pm/v15.md`，PMO 的孿生切換不限每天次數，改成 24 小時內中止滿 3 次、或切換後用量仍在硬上限以上就停下回報本人；其餘句子原樣保留；等環境升版驗過才發佈使用）。

## frontmatter（檔的第一個區塊，YAML；OKF v0.2 對齊，不認得的欄位保留）

| 欄位 | 必填 | 值 |
|---|---|---|
| `type` | ✓ | `Harness` |
| `id` | ✓ | `atelier:<team>-<role>@v<N>`；與 `team`／`role`／`version`、檔名一致 |
| `title` | ✓ | 一行標題 |
| `description` | — | 一行摘要 |
| `status` | ✓ | `draft`／`stable`／`deprecated` |
| `team` | ✓ | `[a-z0-9][a-z0-9-]*`（英文小寫與 `-`）；frontmatter 的欄位名是 `team`，它說的是**系列** |
| `role` | ✓ | `pm`／`arch`／`impl`／`test`／`rev`（審查職務是 `rev` 自己的角色；`arch` 是 worker-team 的架構師，每專案一位，按需開） |
| `version` | ✓ | `v` 加非負整數；與檔名、`id` 一致 |
| `models` | ✓ | `floor`（模型識別碼或 `null`）＋`preferred`（有順序的清單，可空）；`v0`／`v1` 的值留空（未指定，由環境決定） |
| `generated` 等 | — | 不認得的欄位保留（例：`generated: {by, at}` 產生者註記） |

## 本文：五個 H2 章節（缺一不可）

| 章節 | 寫什麼 |
|---|---|
| `know` | 背景與「為什麼」：在哪、harness 怎麼載入、怎麼收發（只寫能力，指令看環境說明）、工單與協作、模型 |
| `do` | 這個職務實際怎麼做：從收到指示到開 PR 與回報的步驟 |
| `judge` | 什麼算做完、什麼時候停下來問、品質怎麼判斷 |
| `dont` | 界線與禁止事項（憑證、真機、main、繞過、假裝完成…） |
| `capabilities` | 能力需求；一個能力一個 `### <能力名>` 子節 |

- **能力子節**：子節內用**一行 YAML 或清單**寫參數，沒有參數就留空；**不寫散文**（用途放 `know`／`do`）。子節名不重複；未知能力名只警告、不擋（能力清單要能長）。
- **已知能力名**（`KNOWN_CAPABILITIES`）：`github`／`angareion`／`agora`／`channel`／`comm`／`team`／`monitor`。`channel`／`comm`／`team`／`monitor` 是**中性名**——`v1` 起的職務由 Mac 與 worker **共用一份**，回報通道、隊員控制、監看、AI 之間的溝通在兩邊是不同的東西，所以只宣告「需要什麼能力」，誰用什麼提供寫在該環境的說明。`angareion` 只有單一環境有：`v>=1` 的檔案宣告它**只警告、不擋**。
- **v0 職務檔**（`v0.md`）MUST 有 `angareion` 子節；一般職務 SHOULD 宣告自己真正需要的能力（v0 的三個：`github`／`angareion`／`agora`）。
- **MUST NOT 有 `angareion` 章節**（Angareion 是能力子節，不是章節）。
- `know` MUST 明寫**「專案自己的指示檔與工單規則優先」**。
- **每一個 `pm` 版本**（不只 `v0`）的 `judge`／`dont` MUST 有**「審查一律非作者」**。
- 內容 MUST NOT 含帳號、額度、憑證名稱、模型輪換表、第二大腦內容等私人資訊。

## `v>=1` 的內容限制（只寫能力，不寫工具名）

`v0` 是既成事實、append-only 不能改，這一節只驗 `v>=1`。範圍＝**正文**（`know`／`do`／`judge`／`dont` 合起來）：`capabilities` 的子節名與 frontmatter（例如 `generated` 的產生者註記）不算正文。

- MUST NOT 出現**具體的工具名、模型名**（工具與模型的名稱寫在各環境的說明／PMO 的模型輪換表）、**其他專案的名字**、**機器位址**（IPv4 樣式）、**使用者家目錄路徑**（`~/…`、`/Users/…`）。
- 私人資訊（#134）：MUST NOT 出現 **email**、**憑證樣式字串**（GitHub `ghp_`／`ghr_`／`github_pat_`、`sk-`、AWS `AKIA`／`ASIA`、`xox?-`、`AIza`、`ya29.`、`npm_`、`-----BEGIN … PRIVATE KEY-----`／`-----BEGIN PGP PRIVATE KEY BLOCK-----`／JWT；前綴後面要夠長才算，只寫前綴的規則句不算；中文與值之間沒有空格也一樣算）、**憑證的環境變數名**（`*_API_KEY`／`*_SECRET`／`*_TOKEN`／`*_PASSWORD`／`*_ACCESS_KEY`；本專案非憑證的 `AGORA_…` 不算）與**額度數字**（`額度`／`quota`／`用量`／`限額`／`token 數` 後面緊跟的三位數以上數字或百分比，`quota=5000`、`quota is 5000` 也算；「額度用完就換下一個」沒有數字、不算）。
- **通用系統路徑不算**（`/tmp` 要能用——`v1` 的「工作檔不放 `/tmp`」那句要用它）。
- 清單放測試一處、不收**一般詞**（`session`／`輪換表`／`通道`／`CI`／`git`／`commit`／`repo`／`ssh`／`brief`……規矩的句子本身要用），也不收**本專案自己的元件名**（`atelier`／`github`／`agora`）。比對前先遮掉 `CLAUDE.md`／`AGENTS.md` 兩個檔名（`know` 的 MUST 句一定要寫它們，而 `CLAUDE.md` 含 `claude`）。誤殺就改清單，不要放寬原則。
- `pm` 的 `v>=1` MUST 還寫到四個關鍵句——`不是權限`、`照 PMO 的模型輪換表`、`不指定頻道`、`長時間的指令`——**放在哪一段由 harness 自己安排**，只要 `know`＋`do`＋`judge`＋`dont` 合起來每一句至少出現一次。
- `impl`／`rev` 的 `v>=1` 也各有自己的關鍵句清單（#135；清單在測試一處、規則同上：`know`＋`do`＋`judge`＋`dont` 合起來每句至少一次）；`rev` 的 `judge`／`dont` MUST 另有**「不審自己的作品」**。
- `pmo` 的 `pm` 從 `v>=2` 起另有一份關鍵句清單（#246），`v>=3` 起再加群請求的關鍵句（H1／H4；#308），`v>=4` 起再加架構師界線與過渡句（#321；都在測試同一處）。
- `pmo` 的 `pm` 從 `v>=11` 起守住疑似派工、叫人與其他 channel 的關鍵句（`PMO_V11_NEW_SENTENCES`）；舊版不受新句約束。
- `pmo` 的 `pm` 從 `v>=7` 起另有「PM 的事項有沒有在前進」的關鍵句（#434：停住超過相稱門檻就戳 PM、沒有回報或回報沒寫靠哪個叫醒就當它停住且戳一次後排叫醒回頭查、PM 自己的叫醒由 PM 排、收掉團隊前確認該事項的叫醒已取消、開機不重複排、用看得到的訊號判斷；`PMO_V7_NEW_SENTENCES`，同樣在測試同一處；更早的版本 append-only、不受約束）。
- worker-team 的 `pm` 從 `v>=3` 起另有架構師的關鍵句（#320：`PM 不越過架構師定介面。`、兩個工單標記句、未開席的過渡句；`PM_V3_KEY_SENTENCES`，同樣在測試同一處，且只套在 `team: worker-team`）。
- worker-team 的 `pm` 從 `v>=5` 起另有「每件事都在前進」的關鍵句（#434：排叫醒並查實際狀態、結束接下一步／卡住就處理、開機重排去重、一件事結束就取消叫醒、brief 必寫回報、做完的判準、沒有叫醒時的退路、階段回報寫出在等什麼與靠哪個叫醒；`PM_V5_NEW_SENTENCES`，同樣在測試同一處，且只套在 `team: worker-team`；更早的版本 append-only、不受約束）。
- worker-team 的 `impl`／`rev` 從 `v>=3` 起另有交件訊息句（#434：報告寫完（做完、卡住或要決定）就一定發訊息給 PM、只回報告路徑；judge 另有一句「訊息送不出就不算交件」；`IMPL_V3_NEW_SENTENCES`／`REV_V3_NEW_SENTENCES`，同樣在測試同一處；更早的版本 append-only、不受約束）。
- worker-team 的 `impl`／`rev` 從 `v>=4` 起另有 #724 的句子（送訊重試與待補發檔、hook 改寫原樣重送一次、三條危險指令界線；送不出句併成一條、白名單替換 v3 的舊句；`IMPL_V4_NEW_SENTENCES`／`REV_V4_NEW_SENTENCES`，同樣在測試同一處；更早的版本 append-only、不受約束）。
- worker-team 的 `impl`／`rev` 從 `v>=5` 起另有 #739 的「可用技能」小節句（ponytail 四個技能的名稱與用途、不執行 hooks 與不使用 ponytail-task-to-pr、鎖定來源註記；`IMPL_V5_NEW_SENTENCES`／`REV_V5_NEW_SENTENCES`，同樣在測試同一處；更早的版本 append-only、不受約束）。
- worker-team 的 `arch` 從 `v>=4` 起另有交件訊息句（#434：設計交付、審查結論或退回都一定發訊息給 PM、只回文件路徑與結論；`ARCH_V4_NEW_SENTENCES`，同樣在測試同一處；更早的版本 append-only、不受約束）。
- #1071：worker-team 的 `pm` `v>=16`、`pmo` 的 `pm` `v>=13`、`arch` `v>=6` 的正文：只有衝突的舊句不得再出現（`*_FORBIDDEN`，放回去就紅；純縮字不列）；新句要在（`*_NEW_SENTENCES`）；正文逐字等於舊版套上 `*_CHANGES` 那幾處換句（`test_the_new_body_is_the_old_body_with_only_these_sentences_changed`，多改、少改、偷改都紅）。被換掉的舊行由 `*_CHANGES` 推出（`pair_violations`），不另抄一份清單。`pm` `v>=16` 另跳過 v5 的 P-9 與退路句（`PM_V16_REPLACED_SENTENCES`），`pmo` `v>=13` 跳過 v7 的停住子句（`PMO_V13_REPLACED_SENTENCES`）。
- `comm` 的中性說明句（`COMM_SENTENCE`）與 `### comm` 子節，從 #236 起套在 worker-team 的 `pm` `v>=4`、`impl`／`rev` `v>=2`，從 #432 起再套在 `arch` `v>=3`，從 #434 起再套在 `pmo` 的 `pm` `v>=7`；更早的版本 append-only、不受約束。

## 怎麼載入（`v0` 與 `v1` 不同）

- **`v0`**：由 `atelier install` 寫進**使用者層級**指示檔（claude：`~/.claude/rules/`；opencode：`~/.config/opencode/AGENTS.md` 的管理區塊），同一個使用者的**每個** agent 都會載入。
- **`v1` 起：按 agent 交付**——開 agent 的一方（啟動那一個 agent 時）依它的角色把 harness 交給它，**只有 PM 角色拿 PM harness，隊員不拿**；交付只對那一個 process 生效，使用者層級的指示檔不再用作交付管道，也不會被動到。`v1` 的 PM harness **不得**用 `install` 交付（唯一例外是明寫 `--global`，且會印警告）——這道守門（含 `--global` 旗標）已實作：`atelier install` 對 `v1` 起 `role: pm` 的 harness 預設拒絕（exit 1），只有明寫 `--global` 才安裝並印警告。交付的介面在 `atelier render`（已實作，指令見 `docs/atelier/tool.md`）：啟動方在起 agent 前跑一次，把 `--out` 那個檔交給那一個 process。

## 版本與 append-only

- 一個版本一個檔（`v0.md`、`v1.md`…）；**內容有變 MUST 新增下一個版本檔**。
- **既有版本檔 MUST NOT 被修改、MUST NOT 被刪除**（append-only）；**新增版本檔（`A`）是唯一允許的變化**。檢查＝與 `origin/main` 的 merge-base 比對，對 **HEAD 與工作樹**各做一次 `git diff --name-status`：凡不是「新增 `v<N>.md`」的變化——修改（含 `chmod` 等模式變更）、刪除、改名、型別變更（例如換成符號連結）——都是違規；`atelier/` 底下不是版本檔的變更也一樣。沒有 `origin/main`（或算不出 merge-base）的環境會 skip 並說明——不是默默通過。
- 版本判定**只比版本字串**（frontmatter 的 `version` 與檔名）——本文不用來判斷版本；`atelier show <id>` 不給版本＝同一職務最大的 N。
- 改規矩的唯一路徑：對 MyAiStorage 開 PR（審查＋本人同意）；**agent 在工作時 MUST NOT 改 harness**——要改就回報提議，由人或 PM 決定。

## 怎麼跑

```
uv run pytest -q tests/unit/test_atelier_harness.py
```

`atelier show atelier:worker-team-pm` 讀的就是這棵樹的檔案（工具文件：`docs/atelier/tool.md`）；`install` 會先驗 frontmatter 與 `type: Harness`。

**#1081**：worker-team PM v17、PMO v14 改為就地壓縮，依 RUNBOOK §11.5h；一單一段隊員對話，補交接與寫單規矩。
