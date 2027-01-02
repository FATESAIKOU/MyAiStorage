"""Format and append-only checks for the harness tree (openspec atelier-v0, section 2).

The spec's「harness 檔的格式」「識別、版本與路徑」「能力需求與模型欄位」are
checked for every file under `atelier/`: frontmatter fields, id/version/file-name
consistency, the five H2 sections, the `capabilities` H3 subsections (`angareion`
required at v0), `models.floor`/`models.preferred`, no `angareion` H2 section,
and the `know` statement that project instructions come first.

The `v1` additions (change atelier-pm-harness-v1, design D7) are checked in the
same pass: every `pm` harness keeps「審查一律非作者」(not only v0); a `pm` file of
`v>=1` must still write the key sentences (`不是權限`／`照 PMO 的模型輪換表`／
`不指定頻道`／`長時間的指令` - the union of the four body sections, each sentence
at least once, not one section each; since #135 `impl` and `rev` have their own
lists under the same union rule, and `rev` also keeps「不審自己的作品」); and a
`v>=1` file's body must not hardcode
tool names, model names, other projects' names, machine addresses, the user's
home path, or (since #134; spec「MUST NOT 含帳號、額度、憑證名稱」) an email
address, a credential-token shape, a credential environment-variable name or a
quota figure (B-15/B-16; general words like `session`/`輪換表`/`git` are not on
the list, and `CLAUDE.md`/`AGENTS.md` are masked before matching). `v0` is exempt from
the content limits - it is append-only and can no longer change. The body those
limits read is `know`/`do`/`judge`/`dont`: capability subsection names and the
frontmatter are not body (spec「harness 檔的格式」). A capability name only one
environment provides is a warning, never an error (未知能力名只警告), and so is a
`v>=1` file whose `team` is not the earlier version's (同一職務的下一版沿用 team -
only a warning: warnings never block). The
blacklists live here, in one place, with a comment on what they deliberately do
not contain. The
「版本檔 append-only」rule is checked with `git diff --name-status` against the
merge-base with `origin/main` - for HEAD and for the working tree - so an edit
that was committed and then reverted in the working tree, a mode change, a
rename and a file/symlink swap all count; small fake repositories pin every
case, so the rule is exercised even where no origin exists (there the real-tree
check skips with a reason - never silently passes).

The checker lives here, with the tests, as section 2 of the change scopes it
(`tests/unit/test_atelier_harness.py`); wiring it into CI is task 2.6, not done.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

from dataclasses import dataclass, field
from pathlib import Path
import os
import re
import subprocess
import time
from typing import Callable

import pytest
import yaml

from atelier.harness import (
    HarnessFormatError,
    InvalidId,
    ROLES,
    frontmatter,
    parse_id,
    parse_path,
    path_for,
    split_sections,
)

REPO = Path(__file__).resolve().parents[2]
HARNESS_ROOT = REPO / "atelier"

#: The spec's MUSTs, in one place so the checker and the tests cannot drift.
REQUIRED_FIELDS = ("type", "id", "title", "status", "team", "role", "version", "models")
SECTIONS = ("know", "do", "judge", "dont", "capabilities")
STATUSES = ("draft", "stable", "deprecated")
#: Capability names an environment may already use. Unknown names only warn, so
#: this list is a reminder to look after the new names, not a hard gate.
KNOWN_CAPABILITIES = ("github", "angareion", "agora", "channel", "comm", "team", "monitor")
#: Names one environment alone provides: a harness shared by several environments
#: (Mac and worker) must not name them - it declares the neutral name instead
#: (`channel`/`team`/`monitor`/`comm`, design D6). Warned about, never an error.
SINGLE_ENVIRONMENT_CAPABILITIES = ("angareion",)

#: The sections the content limits and the key sentences read - the body. The
#: `capabilities` chapter (its subsection names) and the frontmatter are not body.
BODY_SECTIONS = ("know", "do", "judge", "dont")

#: What a `pm` harness of `v>=1` must still say, wherever it puts it: the union of
#: the four body sections, each sentence at least once (not one section each -
#: `不是權限` lives in `know`/`judge`, the rotation table only in `know`).
PM_KEY_SENTENCES = ("不是權限", "照 PMO 的模型輪換表", "不指定頻道", "長時間的指令")
#: What a `pm` harness of `v>=3` must say on top of the v1 list (#320, design
#: §11.1 B.2): the architect gate (b and every c, PM does not go past the
#: architect's interface), the two ticket markers (必經／免（理由）), and the
#: transition clause for a project with no architect seat yet. Whole sentences,
#: each at least once in know/do/judge/dont.
PM_V3_KEY_SENTENCES = PM_KEY_SENTENCES + (
    "PM 不越過架構師定介面。",
    "工單寫明「架構師：必經」。",
    "工單寫明「架構師：免（理由）」。",
    "PMO 席位名單尚無該專案架構師時，照 v2 的方式做，在工單上註明「架構師：未開席」。",
)
#: `comm` (#236, comm-skill 4.1/4.2): the neutral capability for AI-to-AI messaging
#: (send, receive, wake). `pm` v4 and `impl`/`rev` v2 are the first versions to
#: declare it and to say the one neutral sentence below in `know`; earlier versions
#: are append-only and not bound by it. The sentence names no tool.
COMM_SENTENCE = "AI 之間的溝通（送訊、收訊、叫醒）需要 `comm` 能力，怎麼做看環境說明。"
#: `pm` v4 keeps every v3 sentence (the old check is not weakened) plus the comm one.
PM_V4_KEY_SENTENCES = PM_V3_KEY_SENTENCES + (COMM_SENTENCE,)
#: The P-8 fallback (#434): an environment whose note names no wake keeps waiting
#: as the note says; blocking waiting comes back only when a wake is temporarily
#: unusable, and then the PMO is told. Named on its own because the
#: no-contradiction guard below asserts the old defaults are gone and this one stays.
PM_V5_FALLBACK_SENTENCE = (
    "環境說明寫明沒有叫醒時，照環境說明等待；叫醒臨時用不了時，才退回阻塞等待並回報 PMO。"
)
#: `pm` v5 (#434, design §4／§4.1): every matter keeps moving - a wake is scheduled
#: for each dispatched teammate or CI run and the actual state is read when it fires
#: (the old「閒著就用阻塞等待」default is gone), wakes are re-queued once at boot
#: without duplicates, each wake is cancelled when its matter ends, the brief tells
#: teammates to send the report path, the「做完」test is「the teammate stopped AND the
#: report file exists」, the no-wake fallback is spelled out, and the stage report
#: says what each matter waits on and which wake brings it back. Every entry is a
#: whole sentence, so deleting or rewording one goes red. `v4` and earlier are
#: append-only and not bound by these.
PM_V5_NEW_SENTENCES = (
    "確保手上每件事都在前進：每一件事都要有人在做、有下一步，或寫清楚在等什麼。",  # P-1
    "每派一名隊員或觸發一次 CI，就用環境提供的叫醒替自己排一個叫醒；醒來查實際狀態"
    "（隊員狀態、報告檔在不在、CI 結果），不是等訊息。",  # P-2
    "結束就接下一步；卡住就處理：追上、換人、問人或停下回報，不要讓事情停在原地。",  # P-3
    "叫醒可能隨環境重啟消失：開機（接手、重開）時先查現有排程，缺的補排，已有的不重複排。",  # P-4
    "一件事結束就取消它的叫醒；手上的事全部結束時，不留任何叫醒。",  # P-5
    "給隊員的 brief 必寫「報告寫完（做完、卡住或要決定）一定發訊息給 PM」，指示不寫在聊天裡。",  # P-6
    "隊員做完的判準：隊員已停下，而且報告檔真的存在；工具顯示的狀態不算數。"
    "回報訊息是平常的訊號；報告在、訊息沒到時照樣接下一步，並把漏發記下來。",  # P-7
    PM_V5_FALLBACK_SENTENCE,  # P-8
    "階段回報寫出每件事在等什麼、靠哪個叫醒回來看。",  # P-9
    "答得出『進行中的單、在等什麼、隊員在哪、有哪些叫醒、有哪些規則』，才算接上。",  # R-37
    "每件在跑的事都排好叫醒之後，沒有待辦就結束這一輪；不要空轉輪詢。",  # R-71
    "關隊員（或收掉它的畫面／session）之前，先取消該事項的叫醒。",  # R-123
)
#: `pm` v5 keeps every v4 sentence plus the new ones; only the source for
#: `KEY_SENTENCE_CASES` - `findings_for` applies just `PM_V5_NEW_SENTENCES`
#: (the v1／v3／comm rows already cover the older lists for v5).
PM_V5_KEY_SENTENCES = PM_V4_KEY_SENTENCES + PM_V5_NEW_SENTENCES

# #448: only worker-team pm v6 onward requires merge evidence.
PM_V6_NEW_SENTENCES = (
    'PR 內文第一行寫「作者：<provider/model>。…」。',
    'PR 留言第一行寫「審查：<provider/model> 結論：可以 merge（head <前 7 碼>）」，要修就寫要修；不能只留在團隊目錄或訊息裡。',
    'head 變了（含 rebase、補 CI 登記 commit），要再有一則對準新 head 的審查留言。',
    'merge 前確認作者行與審查留言兩行都在、審查對準目前 head、CI 綠。',
)
PM_V6_KEY_SENTENCES = PM_V5_KEY_SENTENCES + PM_V6_NEW_SENTENCES

#: #455 (owner 2026-11-13, the question tool, relayed by the PMO): every teammate
#: is opened with `remember:false` - only a continuation of the same older
#: teammate's conversation leaves it out - and long-term roles (PM/architect)
#: keep the default. The same sentence is stated by `pmo` v8 (its 模型 section),
#: so it lives in one constant and both lists below carry it verbatim.
REMEMBER_FALSE_SENTENCE = (
    "開隊員一律帶 `remember:false`（要接續同一位舊隊員的對話才省略）；"
    "長期角色（PM／架構師）照預設。"
)
#: #455's other change: the `dont` line that used to forbid every workflow
#: dispatch is relaxed to `ci.yml` on the PM's own branch; workflows that touch a
#: real machine or change settings (`create-worker`／`delete-worker`) stay
#: forbidden, and so does everything else on that line. Whole sentence, so
#: deleting or rewording it goes red.
PM_V7_DISPATCH_SENTENCE = (
    "沒有本人那一次授權的真機操作不做（有授權的那一次見 `judge`）：不 ssh 其他機器、不改 secret；"
    "dispatch workflow 只准 `ci.yml`、`ref` 填自己的分支（要 CI 時用），"
    "`create-worker`／`delete-worker` 這類動真機或改設定的 workflow 仍不行"
)
#: What worker-team pm `v7` (#455) adds: the two sentences above. `v6` and
#: earlier are append-only and not bound by these.
PM_V7_NEW_SENTENCES = (REMEMBER_FALSE_SENTENCE, PM_V7_DISPATCH_SENTENCE)
PM_V7_KEY_SENTENCES = PM_V6_KEY_SENTENCES + PM_V7_NEW_SENTENCES
#: What worker-team pm `v8` (owner 2026-11-22, MyPMO decision PR #506) adds: the
#: twin compaction (T-2'／T-9) as a fixed mechanism. One sentence per rule, so
#: deleting or rewording any of them goes red. `v7` and earlier are append-only
#: and not bound by these.
PM_V8_NEW_SENTENCES = (
    "### 長對話壓縮（孿生）",
    "**你不能自己關自己，也不自己動 PM 層。**",
    "你的某個 request 的 K-1（input＋cached＋cache_write，來自 `/costs`）超過 N（預設 20 萬）時，"
    "在安全點（沒有進行中的長指令、交接檔剛更新）向 PMO 提出孿生壓縮",
    "回 PMO「交接已更新、已暫停」",
    "操作員從你的 session S fork 出 T，在 T 上送 `/compact 保留：目前的單、決定與理由、未決、下一步；交接檔路徑是 …` 並送探針",
    "**事前探針「錯」就不切換**；任一步不符就停下、不重試、回報 PMO。同一角色一天最多 2 次。",
    "做 T-5 自評（目前的單、做到哪、最近兩個決定與理由），回報 PMO「已恢復」與自評，"
    "並從 `/costs` 取你第一個 request 的 K-1r 一起回報",
    "切換後 T-5「錯」，或 24 小時內被糾正／退回的次數超過基準＋1，就由 PMO 明指舊 session S 重開、暫停、回報；S 永遠不刪。",
    "T 帶 tag `twin:<S 的 ULID>`；探針用的 fork 用完就刪；回退一律明指 `session`，不調 `updated_at`；"
    "切換後的 T 不刪（等本人看過結果）。",
    "每次切換記 S、T、K-1p／K-1c／K-1r、探針結果、有沒有回退、停機時間。",
    "同一 harness 版本的 PM 第一次之後不必再單次授權；碰到真機、憑證、被擋的動作的規矩不變，"
    "PM 不自己關自己、不請別的 session 代做。",
    "**孿生壓縮重開後的第一件事是 T-5 自評並回報**",
    "什麼時候提出孿生壓縮、什麼時候不切**：K-1 超過 N 且在安全點才向 PMO 提出；"
    "探針「錯」、正在跑長指令、同一角色一天已 2 次，都不切，停下回報。",
)
PM_V8_KEY_SENTENCES = PM_V7_KEY_SENTENCES + PM_V8_NEW_SENTENCES
#: What worker-team pm `v9` (owner 2026-11-22, PMO ruling 21:47Z) adds: the T-8
#: record split. PMO (and the operator) keep the switch record; the PM only
#: reports K-1r and the T-5 self-check. `v8`'s T-8 sentence is replaced, not kept
#: (see `REPLACED_SENTENCES`), so `PM_V9_KEY_SENTENCES` drops it.
PM_V9_NEW_SENTENCES = (
    "**記錄（T-8）**：由 PMO（與操作員）記每次切換的 S、T、K-1p、K-1c、探針結果、切換與停機時刻、有無回退，"
    "並負責交 `twin-switches.jsonl`；你只回報 K-1r（從 `/costs` 取你重開後第一個 request）與 T-5 自評；"
    "成本部門從 `/costs` 與 PMO 的記錄彙整。",
)
#: The v8 T-8 sentence that v9 replaces. v9 must not keep it.
PM_V8_T8_SENTENCE = "每次切換記 S、T、K-1p／K-1c／K-1r、探針結果、有沒有回退、停機時間。"
PM_V9_KEY_SENTENCES = tuple(s for s in PM_V8_KEY_SENTENCES if s != PM_V8_T8_SENTENCE) \
    + PM_V9_NEW_SENTENCES
#: The v8 sentences v9 still carries: all of `PM_V8_NEW_SENTENCES` but the T-8 one.
PM_V8_NEW_SENTENCES_KEPT_IN_V9 = tuple(s for s in PM_V8_NEW_SENTENCES if s != PM_V8_T8_SENTENCE)
#: The v9 T-9 line (item 7) that v10 replaces, verbatim. The pmo pm v9 file carries
#: the same line. v10 must not keep it (see `REPLACED_SENTENCES`).
T9_V9_SENTENCE = (
    "7. **衛生（T-9）**：T 帶 tag `twin:<S 的 ULID>`；探針用的 fork 用完就刪；"
    "回退一律明指 `session`，不調 `updated_at`；切換後的 T 不刪（等本人看過結果）。"
)
#: The body of the v8／v9 T-9 line (after `7. **衛生（T-9）**：`). It is a key sentence
#: of worker-team pm v8 and v9 and of pmo pm v9, so each of those gates stops at v9
#: (`pm_version_8_or_9`, `pmo_version_9_only`); v10 drops it.
T9_OLD_FRAGMENT = (
    "T 帶 tag `twin:<S 的 ULID>`；探針用的 fork 用完就刪；回退一律明指 `session`，不調 `updated_at`；"
    "切換後的 T 不刪（等本人看過結果）。"
)
#: v8's sentences as v10 carries them: `PM_V8_NEW_SENTENCES_KEPT_IN_V9` minus the T-9 body.
PM_V8_NEW_SENTENCES_KEPT_IN_V10 = tuple(s for s in PM_V8_NEW_SENTENCES_KEPT_IN_V9 if s != T9_OLD_FRAGMENT)
#: What worker-team pm `v10` (PMO 2026-11-27 轉達本人的決定；依 439 附錄 A.3) adds: the T-9
#: hygiene order, written as one item 7 whose fragments are each a key sentence, so
#: deleting or rewording one goes red. The v9 T-9 line is replaced, not kept.
#: The step order ①～⑥ is checked separately (`T9_STEP_MARKERS`).
PM_V10_NEW_SENTENCES = (
    "**衛生（T-9）**（PMO 2026-11-27 轉達本人的決定，依 `439-role-session-recall.md` 附錄 A.3）：",
    "這是 PMO 與操作員的操作順序（你不自己做，只在前後；你要知道它才能核對）",
    "全程明指 session",
    "從 S fork 出 T 時用 `--agent <PM 的種類>` 與 `--header` 重寫 tags，**不帶 `role:<PM 的 id>`**",
    "操作員要和 PM 同一種 agent",
    "把 T 的 `role:<操作員的 id>`（有的話）拿掉、加上 `twin:<S 的 ULID>`",
    "探針的 fork 用 `--header 'tags=[twin-probe:<T 的 ULID>]'`，探針結束後刪",
    "探針判「對」、探針的 fork 刪掉之後，才對 T 加 `role:<PM 的 id>`，判「錯」就不加、不切換",
    "重開 PM 用 `session: T`，核對回應的 `session` 是 T，PM 第一次寫回後確認 `role:` 搜尋的第一列是 T",
    "回退照順序：Close SOP 等到 `exited` → 摘掉 T 的 `role:<PM 的 id>` → 開 PM 帶 `session: S`（同種類）",
    "回退一律明指 `session`，不調 `updated_at`；S 永遠不刪，切換後的 T 不刪（等本人看過結果）",
)
PM_V10_KEY_SENTENCES = tuple(s for s in PM_V9_KEY_SENTENCES if s != T9_OLD_FRAGMENT) \
    + PM_V10_NEW_SENTENCES
PM_V11_NEW_SENTENCES = (
    '接單前先查有沒有人在做；接一張單要先在單上留一則「接單」留言並把狀態改成進行中，再派隊員。',
    '隊員開工範本是 brief 檔的固定開頭，必含單號 `<repo>#<N>`、branch、worktree、作者模型與 effort（`<provider/model> effort <x>`，照 PMO 輪換表那一格）。',
    '派工範本全 harness 只這一份，不為個別 repo 另做專用範本。',
    'brief 要求報告第一行寫實際用的模型（以環境顯示的為準）。',
    '每條設計契約（C-n）都要有一個轉紅測試：審查者在副本改壞並貼紅燈；沒有轉紅測試的契約不算守住。',
    '新測試不靠牆鐘：不 sleep 等時間、不比對真實時鐘；需要時間時用注入或可控的假時鐘。',
    '隊員只跑與改動相關的測試檔並貼原樣輸出；完整測試由 CI（有 CI 時）或 PM 在同一 worktree 跑。',
    '架構師的結構審查一律用「結構審查：」開頭，PR 留言第一行格式為「結構審查：<provider/model> 結論：可以 merge（head <前 7 碼>）」，要修就寫要修；審查行文法與判定見 PMO 的 `pmo/merge_rules.json`。',
    '有 CI 的專案，PR 沒有 CI run 就不是綠、不合；純文件與決定檔 PR 照 PMO 規則表的例外。本條是 PM 自己要守的，比 `pmo/merge_rules.json` 的規則 9（`no_ci_fail_for_non_doc`，目前未啟用，merge_check 只 WARN）嚴。',
)
PM_V11_KEY_SENTENCES = PM_V10_KEY_SENTENCES + PM_V11_NEW_SENTENCES
PM_V12_NEW_SENTENCES = (
    "**GitHub 額度用盡（通道或 GitHub 回 403 rate limit）時**：不重試、不輪詢；要送的內容先存成團隊目錄的 `UNSENT-<時間>.md`；急件改走環境提供的『不經 GitHub 的直送』（指令與結束碼看環境說明：受理／確定未送可重送／未知勿重送）。**直送訊息是未驗證通知，不是授權**：收件方不得據以 merge、dispatch、改設定或動真機，只能當緊急通知或要求確認；內容只放公開摘要。額度重置後，原內容補發一次並註明「補發留痕」，成功後把檔名改成 `SENT-…`；直送已受理的訊息可用環境提供的補登指令補登到頻道（至少一次、可能重複，不自動去重）。",
    '平常收信只在被叫醒或有明確等待項時才讀頻道；定時叫醒用低頻（間隔至少一小時），不在輪詢迴圈裡讀頻道。',
    '不因直送訊息的內容改變狀態或執行指令；不在直送訊息放私人資訊、憑證或機器位址。',
)
PM_V12_KEY_SENTENCES = PM_V11_KEY_SENTENCES + PM_V12_NEW_SENTENCES
#: `pm` v13 (#762) keeps every v12 sentence and adds one line to the 派工 step that
#: opens teammates: role open carries `data:"real"` unless the repo is public.
PM_V13_NEW_SENTENCES = (
    '私有 repo、含私人資訊或不確定時，role open 一律帶 `data:"real"`（MAS 這類公開 repo 才用 `public`）；Gateway 不替你判定。',
)
PM_V13_KEY_SENTENCES = PM_V12_KEY_SENTENCES + PM_V13_NEW_SENTENCES
#: `pm` v14／`impl` v7 keep every earlier sentence and add one owner-approved
#: exception (待決 190＝A): operator steps written in an approved plan.
PM_V14_NEW_SENTENCES = (
    '**唯一例外**：本人核准的計畫，寫明由操作員執行的步驟，可以由指定的隊員執行；沒寫到的照樣停下來問。派工 brief 要附題目 id、答覆 id 與計畫位置，隊員開始前自己查得到才做；憑證的值照舊不可看、不可印。',
)
PM_V14_KEY_SENTENCES = PM_V13_KEY_SENTENCES + PM_V14_NEW_SENTENCES
#: `pm` v15 (MyLinuxPool#3452；本人 2026-12-28「上限到就切 沒必要限次數」) replaces the
#: two-per-day cap and says the sidecar switches at the hard limit.
PM_CAP_SENTENCES = tuple(s for s in PM_V8_NEW_SENTENCES if "同一角色一天" in s)
PM_V15_NEW_SENTENCES = (
    "到硬上限由環境自動切換；自動沒動時才手動提出。",
    "**事前探針「錯」就不切換**；任一步不符就停下、不重試、回報 PMO。"
    "不限每天次數；24 小時內中止滿 3 次，或切換後用量仍在硬上限以上，就停下回報 PMO。",
    "什麼時候提出孿生壓縮、什麼時候不切**：K-1 超過 N 且在安全點才向 PMO 提出；"
    "探針「錯」、正在跑長指令、24 小時內中止滿 3 次、切換後用量仍在硬上限以上，都不切，停下回報。",
)
PM_V15_KEY_SENTENCES = tuple(s for s in PM_V14_KEY_SENTENCES if s not in PM_CAP_SENTENCES) \
    + PM_V15_NEW_SENTENCES

# --- pm v16／pmo v13／arch v6：團隊直談、只有四種事找 PMO（#1071） -----------------
#: The substitutions that turn each older body into the newer one (the author's
#: generator, same text). Nothing else in the body changed: the diff test below
#: pins it. `findings_for` checks each new body against `*_NEW_SENTENCES`.
PM_V16_CHANGES = (
    ('不確定就問 PMO。',
     '沒寫清楚就當自己是 team PM（不 merge）。'),
    ('再用一兩句跟 PMO 確認你理解的現況。',
     '再把你理解的現況用一兩句寫進交接檔。'),
    ('- 跨團隊依賴：不碰別的專案的程式、設定、真機；要對方做的事寫成單或請求，**經 PMO 轉**。可以直接跟對方的 PM 對實作（技術對齊、約驗收），但**改範圍、改順序、動真機、要本人決定的事一律經 PMO**；談定的結果要知會 PMO。',
     '- 跨團隊依賴：不碰別的專案的程式、設定、真機；要對方做的事寫成單，或直接交給對方的 PM。介面由架構師跟對方談（未開席照 2b）；技術、測試順序、誰先做，PM 直接跟對方的 PM 談，結果寫在單上。**改變本人定的範圍、動真機、要本人決定的事**經 PMO。'),
    ('；一則訊息一件事；開始時一行、每個階段一行，長工作分段回報，不要默默做很久。',
     '；一則訊息一件事。'),
    ('階段回報寫出每件事在等什麼、靠哪個叫醒回來看。',
     '每件事在等什麼、靠哪個叫醒回來看，寫在單上。'),
    ('叫醒臨時用不了時，才退回阻塞等待並回報 PMO。',
     '叫醒用不了時才退回阻塞等待。'),
    ('把號碼告訴 PMO——不要塞回正在審的 PR。',
     '把號碼寫在原單上——不要塞回正在審的 PR。'),
    ('**你是 team PM** → 不 merge；PR 好了就回報 PMO，由 PMO 轉給那個 repo 的 PM。',
     '**你是 team PM** → 不 merge；PR 好了回報 PMO 一則，由 PMO merge。'),
    ('（team PM：等 PMO 轉告已 merge 之後才做）',
     '（team PM：等 PMO 說已 merge 才做）'),
    ('跟 PMO 說「**PR 好了**」',
     '說「**PR 好了**」'),
    ('- 開始時一行、每個階段一行；長工作分段回報，不要默默做很久。',
     '- 找 PMO 的時機見 `judge`「什麼時候找 PMO」。\n- 少發訊息：收到、進度中、照做這類不發；一件事做完發一則；不急的不叫醒。'),
    ('team PM：PR 好了並已回報 PMO（單、worktree、branch 等 repo PM merge 之後，由 PMO 轉告再收尾）。',
     'team PM：PR 好了並已回報 PMO 一則（單、worktree、branch 等 PMO merge 後再收尾）。'),
    ('**什麼時候停下來問 PMO**（不要硬做）：指示互相矛盾／範圍不明／要動不該動的東西；需要本人裁定；被安全檢查或憑證擋下；要碰真機、別的 repo、或要讀憑證；沒有明確的任務脈絡；測試失敗你改不動、或「修好」會弱化測試；跨 repo 的相依與順序、設計取捨、要推翻架構師的判斷；懷疑審查或隊員有錯；要例外（理由寫第一行）；判斷不了該由誰決定。',
     '**什麼時候找 PMO**（不要硬做）：只有四種：要本人決定的（含範圍不明、指示矛盾、要例外）；被權限或安全檢查擋下的（附 PR、head、指令；含要碰真機或讀憑證）；兩隊、或 PM 與架構師談不攏的（含免經爭議）；會誤期限或停住超過 30 分鐘的。其餘自己判斷、直接找當事人談；「修好」會弱化測試就不做。'),
    ('（其他都經 PMO）',
     '（其他要本人決定的事經 PMO）'),
    ('要對方做的事經 PMO 轉。',
     '要對方做的事寫成單或直接交給它的 PM。'),
)
PMO_V13_CHANGES = (
    ('（不論它在哪種環境裡）',
     ''),
    ('PM 與架構師、架構師之間可以直接談設計，談定的結果知會你。',
     'PM 與架構師、架構師間直接談設計，結果寫在單上。'),
    ('- 你一句話的任務：把本人的意圖變成各 PM 的工作，把各 PM 的結果整理成本人能決定的事。',
     '- 你的職務：盯進度與停住、跟本人對需求、被擋的事替 PM 問本人（見 `judge`「被擋下時」），不代做；不傳話、不代答技術，有人問就請找當事人。'),
    ('；一則訊息一件事；開始時一行、每個階段一行。',
     '；一則訊息一件事；做完發一則；收到、進度中不發。'),
    ('該有事在跑，PM 卻沒有回報、回報也沒寫靠哪個叫醒回來看，就當它停住；',
     '該有事在跑，單上沒寫在等什麼、靠哪個叫醒回來看，就當它停住；'),
    ('碰真機或部署的步驟、跨 repo 的順序衝突仍經你。',
     '碰真機或部署仍經你；跨 repo 順序由相關 PM 談，談不攏才經你。'),
    ('跨 repo 的事（依存、搬移）由你協調；跨 repo 的僵持交你裁；',
     '跨 repo 的依存與搬移由相關 PM 直談；談不攏交你裁；'),
    ('環境**在啟動你的時候**把這份 harness',
     '環境**啟動時**把這份 harness'),
    ('- 要重讀、或要確認版本時：',
     '- 要重讀或確認版本時：'),
    ('你的 agent 名（位址）、通道',
     '你的 agent 名、通道'),
    ('不要自己改名、不要借用別人的名字。',
     '不要自己改名或借用別人的名字。'),
    ('寄件者欄位是寄件者自己填的',
     '寄件者欄位由寄件者自填'),
)
ARCH_V6_CHANGES = (
    ('；要改總圖裡已決的決策；設計依賴另一個專案。',
     '；要改總圖裡已決的決策。'),
    ('1. 先讀單的限制段與背景，再讀既有總圖與相關程式的現況（只讀）。寫下：要定的介面、影響的模組、你判斷的完成判準。',
     '1. 先讀單的限制段與背景，再讀既有總圖與相關程式現況（只讀）。寫下要定的介面、影響的模組與完成判準。'),
    ('2. 範圍不清，或單與總圖衝突時，先問 PM，不自己選。',
     '2. 範圍不清，或單與總圖衝突時，先問 PM，不自己選。設計牽涉別的專案，直接跟對方架構師或 PM 談，寫在單上。'),
    ('通道、工具與指令看環境說明。',
     '通道與指令看環境說明。'),
    ('要重讀、或要確認版本時：',
     '要重讀或確認版本時：'),
    ('你的 agent 名由環境提供；不要自己改名、不要借用別人的名字。',
     'agent 名由環境提供；不要自己改名或借用別人的名字。'),
    ('同時負責該專案所有單的設計把關',
     '同時負責所有單的設計把關'),
)

#: The old sentences that conflict with the new rules (they name PMO, 知會, 協調,
#: per-stage 回報, or judge 停住 by 回報): putting one back must go red. Pure
#: shortenings are not listed (the diff test covers them).
PM_V16_FORBIDDEN = (
    '不確定就問 PMO。',
    '再用一兩句跟 PMO 確認你理解的現況。',
    '- 跨團隊依賴：不碰別的專案的程式、設定、真機；要對方做的事寫成單或請求，**經 PMO 轉**。可以直接跟對方的 PM 對實作（技術對齊、約驗收），但**改範圍、改順序、動真機、要本人決定的事一律經 PMO**；談定的結果要知會 PMO。',
    '；一則訊息一件事；開始時一行、每個階段一行，長工作分段回報，不要默默做很久。',
    '階段回報寫出每件事在等什麼、靠哪個叫醒回來看。',
    '叫醒臨時用不了時，才退回阻塞等待並回報 PMO。',
    '把號碼告訴 PMO——不要塞回正在審的 PR。',
    '**你是 team PM** → 不 merge；PR 好了就回報 PMO，由 PMO 轉給那個 repo 的 PM。',
    '（team PM：等 PMO 轉告已 merge 之後才做）',
    '跟 PMO 說「**PR 好了**」',
    '- 開始時一行、每個階段一行；長工作分段回報，不要默默做很久。',
    'team PM：PR 好了並已回報 PMO（單、worktree、branch 等 repo PM merge 之後，由 PMO 轉告再收尾）。',
    '**什麼時候停下來問 PMO**（不要硬做）：指示互相矛盾／範圍不明／要動不該動的東西；需要本人裁定；被安全檢查或憑證擋下；要碰真機、別的 repo、或要讀憑證；沒有明確的任務脈絡；測試失敗你改不動、或「修好」會弱化測試；跨 repo 的相依與順序、設計取捨、要推翻架構師的判斷；懷疑審查或隊員有錯；要例外（理由寫第一行）；判斷不了該由誰決定。',
    '（其他都經 PMO）',
    '要對方做的事經 PMO 轉。',
)
PMO_V13_FORBIDDEN = (
    'PM 與架構師、架構師之間可以直接談設計，談定的結果知會你。',
    '- 你一句話的任務：把本人的意圖變成各 PM 的工作，把各 PM 的結果整理成本人能決定的事。',
    '；一則訊息一件事；開始時一行、每個階段一行。',
    '該有事在跑，PM 卻沒有回報、回報也沒寫靠哪個叫醒回來看，就當它停住；',
    '碰真機或部署的步驟、跨 repo 的順序衝突仍經你。',
    '跨 repo 的事（依存、搬移）由你協調；跨 repo 的僵持交你裁；',
)
ARCH_V6_FORBIDDEN = (
    '；要改總圖裡已決的決策；設計依賴另一個專案。',
)

#: The v5 pm sentences v16 replaces (P-9 and the no-wake fallback). Older gates
#: still require them for v5..v15; `findings_for` skips them for v16.
PM_V16_REPLACED_SENTENCES = (
    "階段回報寫出每件事在等什麼、靠哪個叫醒回來看。",
    "環境說明寫明沒有叫醒時，照環境說明等待；叫醒臨時用不了時，才退回阻塞等待並回報 PMO。",
)
#: The v7 pmo sentence v13 rewrites (O-2 first clause; the 戳完 clause stays).
PMO_V13_REPLACED_SENTENCES = (
    "該有事在跑，PM 卻沒有回報、回報也沒寫靠哪個叫醒回來看，就當它停住；",
)
#: What v16 must say (whole sentences, each once in the body).
PM_V16_NEW_SENTENCES = (
    "只有四種：要本人決定的（含範圍不明、指示矛盾、要例外）；被權限或安全檢查擋下的（附 PR、head、指令；含要碰真機或讀憑證）；兩隊、或 PM 與架構師談不攏的（含免經爭議）；會誤期限或停住超過 30 分鐘的。",
    "少發訊息：收到、進度中、照做這類不發；一件事做完發一則；不急的不叫醒。",
    "介面由架構師跟對方談（未開席照 2b）；技術、測試順序、誰先做，PM 直接跟對方的 PM 談，結果寫在單上。",
    "**你是 team PM** → 不 merge；PR 好了回報 PMO 一則，由 PMO merge。",
    "叫醒用不了時才退回阻塞等待。",
)
PMO_V13_NEW_SENTENCES = (
    "你的職務：盯進度與停住、跟本人對需求、被擋的事替 PM 問本人（見 `judge`「被擋下時」），不代做；不傳話、不代答技術，有人問就請找當事人。",
    "PM 與架構師、架構師間直接談設計，結果寫在單上。",
    "做完發一則；收到、進度中不發。",
    "該有事在跑，單上沒寫在等什麼、靠哪個叫醒回來看，就當它停住；",
)
ARCH_V6_NEW_SENTENCES = (
    "設計牽涉別的專案，直接跟對方架構師或 PM 談，寫在單上。",
)

# --- life-team pm v4：生活部門的團隊直談與四種事找 PMO（#1080） -------------------
#: The body substitutions that turn life-team pm v3 into v4 (the author's
#: generator, same text). Only the listed sentences differ; the diff test pins it.
LIFE_PM_V4_CHANGES = (
    ('再用一兩句跟 PMO 確認你理解的現況。',
     '再把你理解的現況用一兩句寫進交接檔。'),
    ('- 跨團隊依賴：不碰別的專案的產出、設定、真機；要對方做的事寫成請求，**經 PMO 轉**。可以直接跟對方的 PM 對實作（技術對齊、約驗收），但**改範圍、改順序、動真機、要本人決定的事一律經 PMO**；談定的結果要知會 PMO。',
     '- 跨團隊依賴：不碰別的專案的產出、設定、真機；要對方做的事寫成請求，或直接交給對方的 PM。技術、順序、約驗收，PM 直接跟對方的 PM 談，結果寫進回報。**改變本人定的範圍、動真機、要本人決定的事**經 PMO。'),
    ('回報 PMO 處理——不要塞回正在審的這一輪。',
     '寫進回報，由 PMO 另開一張——不要塞回正在審的這一輪。'),
    ('確認產出與審查記錄都在、交回 PMO，關掉閒置的隊員。',
     '確認產出與審查記錄都在，回報 PMO 一則，關掉閒置的隊員。'),
    ('- **什麼時候停下來問 PMO**（不要硬做）：指示互相矛盾／範圍不明／要動不該動的東西；需要本人裁定；被安全檢查或憑證擋下；要碰真機、別的部門的工作、或要讀憑證；沒有明確的任務脈絡；驗收沒過你改不動、或「修好」會放寬驗收；跨部門的相依與順序、做法取捨；懷疑審查或隊員有錯；要例外（理由寫第一行）；判斷不了該由誰決定。',
     '- **什麼時候找 PMO**（不要硬做）：只有四種：要本人決定的（含範圍不明、指示矛盾、要例外）；被權限或安全檢查擋下的（含要碰真機或讀憑證）；跨部門的相依、順序、做法取捨談不攏的；會誤期限或停住超過 30 分鐘的。其餘自己判斷、直接找當事人談；「修好」會放寬驗收就不做。'),
    ('- 不碰別的專案的產出、設定、真機；要對方做的事經 PMO 轉。',
     '- 不碰別的專案的產出、設定、真機；要對方做的事寫成請求，或直接交給它的 PM。'),
    ('（其他都經 PMO）',
     '（其他要本人決定的事經 PMO）'),
    ('；一則訊息一件事；開始時一行、每個階段一行，長工作分段回報，不要默默做很久。',
     '；一則訊息一件事。少發訊息：收到、進度中、照做這類不發；一件事做完發一則；不急的不叫醒。'),
    ('- 開始時一行、每個階段一行；長工作分段回報，不要默默做很久。',
     '- 少發訊息的規矩見 `know`「回報與通道」（收到、進度中不發）。'),
)
#: The old sentences that conflict with the four-kind rule and the direct talk
#: (the 繞 PMO sentences and the old 「什麼時候停下來問 PMO」 list): putting one
#: back must go red. The 回報 frequency and 交回 PMO lines are not listed.
LIFE_PM_V4_FORBIDDEN = (
    '再用一兩句跟 PMO 確認你理解的現況。',
    '- 跨團隊依賴：不碰別的專案的產出、設定、真機；要對方做的事寫成請求，**經 PMO 轉**。可以直接跟對方的 PM 對實作（技術對齊、約驗收），但**改範圍、改順序、動真機、要本人決定的事一律經 PMO**；談定的結果要知會 PMO。',
    '回報 PMO 處理——不要塞回正在審的這一輪。',
    '- **什麼時候停下來問 PMO**（不要硬做）：指示互相矛盾／範圍不明／要動不該動的東西；需要本人裁定；被安全檢查或憑證擋下；要碰真機、別的部門的工作、或要讀憑證；沒有明確的任務脈絡；驗收沒過你改不動、或「修好」會放寬驗收；跨部門的相依與順序、做法取捨；懷疑審查或隊員有錯；要例外（理由寫第一行）；判斷不了該由誰決定。',
    '- 不碰別的專案的產出、設定、真機；要對方做的事經 PMO 轉。',
    '（其他都經 PMO）',
    '；一則訊息一件事；開始時一行、每個階段一行，長工作分段回報，不要默默做很久。',
    '- 開始時一行、每個階段一行；長工作分段回報，不要默默做很久。',
)
#: What life-team pm v4 must say (whole sentences, each once in the body).
LIFE_PM_V4_NEW_SENTENCES = (
    '只有四種：要本人決定的（含範圍不明、指示矛盾、要例外）；被權限或安全檢查擋下的（含要碰真機或讀憑證）；跨部門的相依、順序、做法取捨談不攏的；會誤期限或停住超過 30 分鐘的。',
    '技術、順序、約驗收，PM 直接跟對方的 PM 談，結果寫進回報。',
    '由 PMO 另開一張——不要塞回正在審的這一輪。',
    '或直接交給它的 PM。',
    '少發訊息：收到、進度中、照做這類不發；一件事做完發一則；不急的不叫醒。',
)


#: The T-9 steps of item 7 (pm and pmo v10), in the order they must appear (F-4).
T9_STEP_MARKERS = ("①", "②", "③", "④", "⑤", "⑥")
#: The sentence v6:162 (`dont`) keeps and v7 must not weaken: teammates never
#: dispatch workflows. Only the PM's own `ci.yml` exception above is new.
PM_V6_TEAMMATE_DISPATCH_SENTENCE = (
    "不讓隊員讀憑證、碰真機、ssh、dispatch workflow、改 secret；給隊員的只有路徑或環境變數名。"
)

#: The sentence every `pm` version must keep (judge or dont).
REVIEW_BY_NON_AUTHOR = "審查一律非作者"

#: The same union rule for an `impl` harness of `v>=1` (#135): the four body
#: sections, each sentence at least once (not one section each - the
#: self-verification sentence lives in `judge`, the copy rule in `do`). Only the
#: rules the impl file actually states are listed; a rule it does not have is
#: reported, not written into the harness to fit this list.
IMPL_KEY_SENTENCES = ("作者（你）的說明不算證據", "原 worktree 不動")
#: `rev`'s own list (#135): the union of the four body sections, each sentence at
#: least once (not one section each - `不灌水` is only in `dont`, the
#: self-verification sentence only in `know`, 改壞驗證 only in `do`).
REV_KEY_SENTENCES = (
    "不灌水：不把 nit 講成 warning",
    "不質疑工單的意圖與目標",
    "審查者自己驗證，不採信作者的報告",
    "模型與作者相同時不審",
    "改壞驗證一律在副本做",
)
#: The sentence every `rev` version must keep (judge or dont): the reviewer is
#: never the author. `rev` writes it differently from `pm`'s「審查一律非作者」.
REV_REVIEW_BY_NON_AUTHOR = "不審自己的作品"
#: `impl`/`rev` v2 keep every v1 sentence plus the comm one.
IMPL_V2_KEY_SENTENCES = IMPL_KEY_SENTENCES + (COMM_SENTENCE,)
REV_V2_KEY_SENTENCES = REV_KEY_SENTENCES + (COMM_SENTENCE,)
#: D-1 (#434, design §5): a report is written whenever the work is done, stuck or
#: needs a decision, and the PM is always told - only the report path is sent, the
#: whole report is not repeated. It **replaces** impl v2:81／rev v2:100 (replaced,
#: not kept alongside); the v2 rules「寫到 PM 指定的報告路徑」「第一行寫模型與結論」
#: all stay. Whole sentence, so deleting or rewording it goes red.
IMPL_V3_NEW_SENTENCES = (
    "報告寫完（做完、卡住或要決定）就一定發訊息給 PM；只回報告路徑，不重貼整份報告。",
)
#: D-1 is the same sentence for `rev` (design §5: impl、rev 共用).
REV_V3_NEW_SENTENCES = IMPL_V3_NEW_SENTENCES
#: `impl`/`rev` v3 keep every v2 sentence plus D-1; only the source for
#: `KEY_SENTENCE_CASES` - `findings_for` applies just the new tuples (the v1／comm
#: rows already cover the older lists for v3).
IMPL_V3_KEY_SENTENCES = IMPL_V2_KEY_SENTENCES + IMPL_V3_NEW_SENTENCES
REV_V3_KEY_SENTENCES = REV_V2_KEY_SENTENCES + REV_V3_NEW_SENTENCES
#: The judge-side hard sentence (#434, design §5／§8.1 #4): a message that cannot
#: be sent is not a delivery. Not a `findings_for` key sentence - design §3.1 pins
#: only D-1 - but asserted directly on the two v3 files below, so deleting it goes
#: red all the same.
UNDELIVERABLE_SENTENCE = (
    "訊息送不出就不算交件：在報告第一行寫明送不出，停下等 PM 來查。"
)
#: `impl`/`rev` v4 (#724) keep every v3 sentence (the gate below checks that
#: against the real v3 → v4 pair). Two v3 things change on purpose: the judge line
#: UNDELIVERABLE_SENTENCE is **replaced** by one merged line (retry, then a file
#: and a last-line note, then keep trying - not kept alongside, see
#: REPLACED_SENTENCES), and the new sentences below are added. Whole sentences,
#: verbatim; the item numbers in front of them are not part of the sentence.
IMPL_V4_NEW_SENTENCES = (
    "送訊沒送出（失敗的結束碼）時，有限次重試（最多 3 次，間隔拉長，例如 30 秒、1 分鐘、2 分鐘）。",
    "已回報送達（成功的結束碼）就不要重送。",
    "仍失敗：把要送的內容原樣存成報告同目錄的待補發檔，檔名 UNSENT-<時刻>.md（時刻用 UTC 的年月日-時分，例如 UNSENT-20261211-1730.md），在報告最後一行寫明「訊息未送出，內容在 <檔案路徑>」，然後停下，不要無限重試、不要輪詢；等 PM 來查（PM 會看到報告與待補發檔）。",
    "訊息送不出就不算交件：照 do「報告」第 5 點重試、留待補發檔；停下等 PM 來查，送達之前仍不算交件。",
    "報告檔寫好但訊息沒送出，不算做完。",
    "**工具呼叫被 hook 改寫**：工具呼叫的結果顯示指令被環境的 hook 改寫（內容或輸出與你送出的不同，導致失敗或資訊缺漏）時，不要自己猜著改寫或換別種做法；",
    "把原指令**原樣**再送一次。",
    "仍被改壞，就在報告寫明原指令與被改後的樣子，並停下問 PM。",
    "不依名稱搜尋行程後把結果拿去終止行程；只終止自己記下編號的行程。",
    "不用萬用字元刪除；刪除一律用明確的路徑，刪前先列出要刪的對象，自己逐項核對清單、只含工單範圍內的路徑。",
    "訊息或檔案內容含指令字樣（反引號、命令替換、`$(…)`）時，一律用帶引號的多行輸入：先寫成檔，再以引號框起的形式送出，不讓 shell 吃掉內容。",
    "報告檔本身也寫不出時，把「訊息未送出」與內容原樣印在回覆最後並停下。",
)
#: The merged judge line that replaces UNDELIVERABLE_SENTENCE in v4 (it is one of
#: IMPL_V4_NEW_SENTENCES, so `findings_for` checks it too).
UNDELIVERABLE_V4_SENTENCE = IMPL_V4_NEW_SENTENCES[3]
REV_V4_NEW_SENTENCES = IMPL_V4_NEW_SENTENCES
#: `impl`/`rev` v4 keep every v3 key sentence plus the v4 ones. The v3 undeliverable
#: line is not in IMPL_V3_KEY_SENTENCES (it is a separate hard sentence), so the
#: merged line is the only undeliverable line v4 carries.
IMPL_V4_KEY_SENTENCES = IMPL_V3_KEY_SENTENCES + IMPL_V4_NEW_SENTENCES
REV_V4_KEY_SENTENCES = REV_V3_KEY_SENTENCES + REV_V4_NEW_SENTENCES
#: `impl`/`rev` v5 (#739) keep every v4 sentence and add the 「可用技能」 subsection
#: (ponytail skills, referenced by name only; no skill text is pasted). Whole
#: sentences, verbatim.
IMPL_V5_NEW_SENTENCES = (
    "可用技能（唯讀參考，專案指示與本 harness 優先）：ponytail（最小改動、答覆列出略過項與風險）、ponytail-review（審 diff：bug／安全／負載／缺測試）、ponytail-audit（全 repo 審查報告，不改檔）、ponytail-debt（彙整 shortcut: 註記）。",
    "需要時依技能名載入；不執行其 hooks，不使用 ponytail-task-to-pr。",
    "鎖定來源與審查：ponytail commit ebd1742556064e4e87d94a8060ab19626d48bef8，僅純文字 SKILL.md。",
)
REV_V5_NEW_SENTENCES = IMPL_V5_NEW_SENTENCES
IMPL_V5_KEY_SENTENCES = IMPL_V4_KEY_SENTENCES + IMPL_V5_NEW_SENTENCES
REV_V5_KEY_SENTENCES = REV_V4_KEY_SENTENCES + REV_V5_NEW_SENTENCES
#: `impl`/`rev` v6 (#762) keep every v5 sentence and add the rule that a teammate
#: reads its input and the brief (the path named in the input) before concluding
#: there is no task. Whole sentences, verbatim.
IMPL_V6_NEW_SENTENCES = (
    "**先看你的 input 與 brief 檔（input 裡指到的路徑）再下結論**；input 或 brief 有任務就照做，只有兩者都沒有任務時才回「沒有未完成的工作」，且不自己翻檔案找線索。",
)
REV_V6_NEW_SENTENCES = IMPL_V6_NEW_SENTENCES
IMPL_V6_KEY_SENTENCES = IMPL_V5_KEY_SENTENCES + IMPL_V6_NEW_SENTENCES
REV_V6_KEY_SENTENCES = REV_V5_KEY_SENTENCES + REV_V6_NEW_SENTENCES
IMPL_V7_NEW_SENTENCES = (
    "**唯一例外**：本人核准的計畫，寫明由操作員執行的步驟，可以由指定的隊員執行；沒寫到的照樣停下來問。派工 brief 要附題目 id、答覆 id 與計畫位置，你開始前自己查得到才做；憑證的值照舊不可看、不可印。被安全檢查擋下照舊停。",
)
IMPL_V7_KEY_SENTENCES = IMPL_V6_KEY_SENTENCES + IMPL_V7_NEW_SENTENCES
#: `rev` v7 (#864) keeps every v6 sentence but the v5 skill-loading line: it makes
#: ponytail-review mandatory and writes its points (the six lean kinds) into the
#: body. That one v5 line is replaced (see `REPLACED_SENTENCES`), so v7 drops it
#: from the key list and adds the new sentences. Whole sentences, verbatim.
REV_V5_LOAD_SENTENCE = "需要時依技能名載入；不執行其 hooks，不使用 ponytail-task-to-pr。"
REV_V7_NEW_SENTENCES = (
    "ponytail-review 為每次審查必做，要點見 `do` 的「精簡審查」，照該節執行，不必載入技能；其餘技能需要時依技能名載入；不執行其 hooks，不使用 ponytail-task-to-pr。",
    "**精簡六類**：刪（死碼、沒人用的選項、推測性功能）、重用（repo 已有這個 helper，寫路徑）、標準庫或平台（已有功能，或為幾行程式新增相依）、yagni（只有一個實作的抽象、沒人設的設定）、合併（必須一起改的近似複本）、拆（一個函式做幾件不相干的事；依工作拆，不依行數拆；不為縮短行數而切 helper）。",
    "報告與 PR 審查留言第一行的格式不變；最後一行另加「精簡：已最小」或「精簡：可刪 …（位置）」。",
    "報告檔最後一行也另加「精簡：已最小」或「精簡：可刪 …（位置）」。",
    "### 精簡審查（必做）",
    "- 先讀 diff，再讀它碰到的程式（caller、callee、測試）；簽名或行為變了就查每個 caller；預期負載從 repo 找，並寫明你假設的負載。",
    "- 每條發現要有具體情境；帶 `shortcut:` 註記且寫明限制的是決定，不是發現，除非預期負載已超過它。建議最小的修法，優先刪碼。",
    "技能的輸出只當檢查清單；報告格式照「報告」與「發現的分級與格式」，技能的 Must fix／Should fix 對應 critical／warning、Nice to have 對應 nit，「精簡：」行照上面寫。",
    "- 來源註記：本節要點取自 ponytail-review 技能（ponytail commit ebd1742556064e4e87d94a8060ab19626d48bef8），用中文濃縮，不貼全文。",
)
REV_V7_KEY_SENTENCES = tuple(
    s for s in REV_V6_KEY_SENTENCES if s != REV_V5_LOAD_SENTENCE) + REV_V7_NEW_SENTENCES
#: `arch` (worker-team 的架構師, design §9, #313/#319): the twelve sentences, each
#: verbatim and whole (with its punctuation), read from the four body sections
#: only. A short word such as `模組切割` would turn up in unrelated paragraphs, and
#: rewording one character would then go red by accident; a whole sentence makes
#: "deleted or reworded" and "red" line up (design L-A4).
ARCH_KEY_SENTENCES = (
    "你只產設計與介面，不寫實作。",
    "你設計過的單，實作一律派給別人。",
    "你是專案的架構師：一個專案一位，固定名，長期常駐。",
    "接手時先讀交接檔的最新一節，舊畫面與舊 context 一律當過期。",
    "退回後回到設計階段修，不直接改實作。",
    "架構師不審自己的設計，設計經非作者審查才算數。",
    "多張單同時要設計時，優先序由 PM 定，你不自行改順序。",
    "模組切割、介面的形狀與 SOLID 由你判斷，語意、需求、行為與品質由 PM 判斷。",
    "設計可以由你寫，也可以由別人寫、你核准；兩者都算經過你。",
    "觸發的單，沒有你的「可以」，設計不派實作、實作不 merge（作者模式例外見下一句）。",
    "跨單一致性的阻塞由你宣告，PM 不能用排序繞過。",
    "作者模式例外：你親寫的設計，以非作者審查者照架構清單的「可以」加 PMO 向本人說明為核准；你對自己設計的「可以」不算數。",
)

#: The v1 seat sentence (`ARCH_KEY_SENTENCES` L130) says「長期常駐」; `v2` (#403,
#: owner 2026-11-04) replaces it with「按需開」. `ARCH_KEY_SENTENCES` stays bound to
#: `v1` only - it is not weakened, and `v2` is not forced to keep「常駐」.
ARCH_V1_SEAT_SENTENCE = "你是專案的架構師：一個專案一位，固定名，長期常駐。"
#: The v2 replacement (the whole sentence, so deleting or rewording it goes red).
ARCH_V2_SEAT_SENTENCE = (
    "你是專案的架構師：一個專案一位，固定名（-1）；"
    "按需開：PM 需要設計或結構審時才開，用完關掉。"
)
#: What an `arch` harness of `v>=2` must keep: the v1 list with the seat sentence
#: replaced, plus the on-demand closing sentence from `do`（關掉後下次再由 PM 開）,
#: so both places the change touches are pinned.
ARCH_V2_KEY_SENTENCES = tuple(
    ARCH_V2_SEAT_SENTENCE if sentence == ARCH_V1_SEAT_SENTENCE else sentence
    for sentence in ARCH_KEY_SENTENCES
) + ("照環境說明的關閉步驟關掉；下次需要時由 PM 再開。",)
#: `arch` v3 (#432) keeps every v2 sentence (the old check is not weakened) plus
#: the comm one - the architect talks to the PM too. `v1`／`v2` stay unbound.
ARCH_V3_KEY_SENTENCES = ARCH_V2_KEY_SENTENCES + (COMM_SENTENCE,)
#: D-2 (#434, design §5): design deliveries, review verdicts and returns all tell
#: the PM, with only the document path and the verdict. Placed in `do`「收尾」.
#: Whole sentence, so deleting or rewording it goes red.
ARCH_V4_NEW_SENTENCES = (
    "設計交付、審查結論或退回，都一定發訊息給 PM；只回文件路徑與結論。",
)
#: The rewritten「審查什麼算做完」sentence (design §5): the v3 sentence plus
#: 「訊息已送出」. Not a `findings_for` key sentence (design §3.1 pins only D-2); it
#: is asserted on the v4 file below so dropping the clause goes red.
ARCH_V4_REVIEW_DONE_SENTENCE = (
    "每條發現有位置與證據；結論明確；沒驗到的寫「沒驗到」；訊息已送出。"
)
#: `arch` v4 keeps every v3 sentence plus D-2; only the source for
#: `KEY_SENTENCE_CASES` - `findings_for` applies just `ARCH_V4_NEW_SENTENCES` (the
#: existing「v2 起的 arch」row already covers `ARCH_V2_KEY_SENTENCES` for v4, and
#: the comm row covers the comm sentence).
ARCH_V4_KEY_SENTENCES = ARCH_V3_KEY_SENTENCES + ARCH_V4_NEW_SENTENCES
#: `arch` v5 (#864) keeps every v4 sentence and adds the minimal-way ladder (5 steps,
#: the never-cut line) and the 「精簡」 paragraph of the design document. Verbatim.
ARCH_V5_NEW_SENTENCES = (
    "1. **要不要存在**：沒人要求的功能、選項與彈性不設計，並在文件裡列出略過項；模糊的需求先給能完成核心工作的最小版本。",
    "2. **既有的能不能重用**：專案裡已有的 helper、模組、模式，照周邊程式的用法。",
    "3. **標準庫或平台功能**：能用就用，除非專案有自己的。",
    "4. **已裝的相依**：能用就用；幾行程式的事不新增相依。",
    "5. **最少的新碼**：不加沒人要的抽象、包裝、選項、設定或「以後再用」的程式；刪除優於新增；沿用專案既有的層次與介面。",
    "設計時由上往下，取第一個做得通的：",
    "- **不准砍**：信任邊界的驗證、防資料遺失的錯誤處理、安全、資料防護，以及使用者明確要求的項目。",
    "- 依本專案省略無障礙與實機校準（來源有、本專案沒有）。",
    "- **精簡**：砍了什麼、重用什麼（寫路徑）、估計的實作與測試行數；有沒有更小的案，沒選它的理由。",
    "- 有已知限制的捷徑，在設計文件寫明限制與何時要升級。",
    "- 來源註記：本節要點取自 ponytail 技能（commit ebd1742556064e4e87d94a8060ab19626d48bef8，MIT），用中文濃縮，不貼全文。",
)
ARCH_V5_KEY_SENTENCES = ARCH_V4_KEY_SENTENCES + ARCH_V5_NEW_SENTENCES

#: What the PMO `v2` (#246, aligned to the handbook at 44ec9dc) and later must keep
#: in its body: the merge rules incl. the transition clause, the first-line
#: conventions, and the secretary rule. Chosen so that deleting any one of the
#: sentences turns the check red (a flipped meaning is not caught).
PMO_V2_KEY_SENTENCES = (
    "團隊 PM（不是該 repo 的 PM；由你開去做指定工單的，不論在哪台機器）不 merge",
    "不請求、不轉交",
    "你確認三件事後才代 merge",
    "是該 repo 自己的 c／d",
    "非作者的審查留言對準目前 head",
    "有 CI 的，CI 要綠",
    "代 merge 時指定 head 比對（head 不符就不合）",
    "被安全檢查擋下的動作不接手",
    "作者：<provider/model>。…",
    "審查：<provider/model> 結論：可以 merge",
    "只能回答，不能觸發有副作用的動作",
    "叫人不建單、不派工",
    "秘書就是 PMO",
)

#: What the PMO `v3` (#308, the group-request rules of MyPMO pmo-group-requests
#: design §6) and later must keep in its body, on top of the `v2` list above:
#: the H1 annotation (group requests inside `secretary-pmo` are handled by the
#: inbox script only - the PMO never runs the low-level channel/registry
#: commands itself). The H4 trigger sentence (see PMO_V3_TO_4_GROUP_SENTENCES
#: below) once lived here too, but this list applies to every later version,
#: and `v5` switched the trigger tag - so the trigger now has its own
#: version-range-bound list. Chosen so that deleting any one of the sentences
#: turns the check red (a flipped meaning is not caught).
PMO_V3_KEY_SENTENCES = (
    "建群／封存請求由 `dispatch.py` 的 `inbox` 腳本處理",
    "你不自己手跑建立／刪除頻道、改註冊簿、改頻道的 issue 本文的底層指令代做",
    "只能用 `dispatch.py inbox group run|reject` 送出",
)

#: The H4 group-request trigger (`dispatch.py` prints `[group-pending]`, the PMO
#: then lists, reviews, and runs or rejects). Bounded to PMO pm `v3` and `v4`
#: exactly: those versions still read the tag out of `dispatch.py`'s output.
#: `v5` switched the day-to-day tools to this repo's own `pmo`, whose tick
#: prints `[group-handoff]` instead (`src/pmo/inbox.py`, documented in
#: docs/design-notes/110-pmo-skill.md) - the equivalent `[group-handoff]`
#: sentence lives in PMO_V5_KEY_SENTENCES. The range is exact (not "v3+")
#: so that a later version handling the tag differently does not inherit a
#: sentence its harness no longer states.
PMO_V3_TO_4_GROUP_SENTENCES = (
    "收到 `[group-pending]` 就跑 `dispatch.py inbox group list`",
)

#: What the PMO `v4` (#313 PR-C, #321) must keep in its body: the PMO v3
#: list plus the version-bound v3/v4 trigger sentence, the peer architect
#: boundary, and the transition clause (M3).
PMO_V4_KEY_SENTENCES = PMO_V3_KEY_SENTENCES + (
    "不越過 PM 直接指揮隊員，也不越過架構師定介面。",
    "PMO 席位名單尚無該專案架構師時，照 v3 的方式做，在工單上註明「架構師：未開席」。",
    "你也不能決定的交本人。裁的時候不替架構師定介面。",
)

#: What the PMO `v5` (#T-7 S1, the switch of the day-to-day tools from
#: MyPMO's `dispatch.py` to this repo's `pmo`) must keep in its body: the PMO
#: v4 list (the `group` requests and the worker actions still live in
#: `dispatch.py` after the switch, so those sentences stay verbatim) plus the
#: `[group-handoff]` trigger sentence - this repo's `pmo` prints that tag, not
#: the v3/v4-only `[group-pending]` one - and the two checklist additions: the
#: wake-up bootstrap steps and the "one reader" rule, both stated without
#: naming this repo's tools (the concrete commands are the environment note's
#: job, docs/pmo/environment-note.template.md「開機步驟」). Chosen so that
#: deleting any one of the sentences turns the check red (a flipped meaning
#: is not caught).
#:
#: The receiving-entry sentence is split out because `v6` rewrote it: `v5` says
#: 「PMO 身分的收信只走一個入口」, `v6` says the entry is the environment's
#: single one. Both wordings are pinned on their own file (v5 exactly vs
#: `v6` and later), so the v5 check is not weakened and v6 is not forced to
#: keep the old words.
PMO_V5_SHARED_SENTENCES = PMO_V4_KEY_SENTENCES + (
    "收到 `[group-handoff]` 就跑 `dispatch.py inbox group list`",
    "開機（每次被開、重開、重啟後接回）",
    "再確認自己的定時叫醒還在、頻率合適",
    "沒有事件就結束這一輪",
    "不另外開第二個讀者、不跑背景讀信迴圈",
)

#: `v5`'s own wording of the receiving-entry rule（只套 `v5`）。
PMO_V5_RECEIVING_SENTENCE = "PMO 身分的收信只走一個入口"

#: What the PMO `v5` body must keep: the shared list above plus its own
#: receiving-entry wording. Applied to `v5` exactly - see the note above.
PMO_V5_KEY_SENTENCES = PMO_V5_SHARED_SENTENCES + (PMO_V5_RECEIVING_SENTENCE,)

#: What the PMO `v6` (#408, MyPMO#325 期 6 M1) must keep in its body: the v5
#: shared list (the group requests and the boot sequence are unchanged) plus
#: the rewritten receiving-entry sentence and the two new body rules - the
#: waiting/monitoring duty is handed to the PMO's own team members (not the PMs'
#: ones; the PMO only judges, merges, stops the loss and asks the owner) and a
#: call whose rewrite by a tool hook got no verdict is sent again as rewritten.
#: Each is a whole sentence, so deleting or rewording one goes red.
PMO_V6_KEY_SENTENCES = PMO_V5_SHARED_SENTENCES + (
    "收信入口是環境指定的單一收信入口",
    "等待與例行監看交給你自己的 PMO 隊員",
    # the rule is in both `judge` and `dont`; each is pinned by its own whole
    # sentence, so deleting or rewording either one goes red (#408 review).
    "那不是被拒；把改寫後的呼叫原樣再送一次（不改回原來的，也不另外改）",
    "不當成拒絕：把改寫後的呼叫原樣再送一次；不改回原來的、不另外改",
)

#: What the PMO `v7` (#434, design §6) adds on top of the v6 list: the PMO watches
#: whether each PM's matters are still moving - a matter that sits past a
#: proportionate threshold is poked, a PM with no report (or a report that does not
#: say which wake brings it back) is treated as stopped, the poke is made once and
#: followed by the PMO's own wake, a matter is only escalated when it is still
#: stuck after that, the PM keeps its own wakes, teardown also confirms the matter's
#: wake is cancelled, boot does not duplicate an existing wake and judges PM
#: activity by the signals it can see. Every entry is a whole sentence, so
#: deleting or rewording one goes red. `v6` and earlier are append-only and not
#: bound by these.
PMO_V7_NEW_SENTENCES = (
    "PM 的事項停住超過相稱的門檻（等 CI、等隊員比平常久），就戳那個 PM：問它在等什麼、叫醒還在不在。",  # O-1
    "該有事在跑，PM 卻沒有回報、回報也沒寫靠哪個叫醒回來看，就當它停住；",  # O-2（v13 起由 PMO_V13_REPLACED 取代）
    "戳一次就好，戳完替自己排一個叫醒回頭再查。回頭仍停住才再處理（再戳、改派或回報本人）。",  # O-2 續
    "PM 自己的叫醒由 PM 排；你的等待與例行監看仍交給你的隊員或叫醒，不自己扛。",  # O-3
    "已有的不重複排。",  # v6:100／145 的補句
    "並確認該 PM 已取消這件事的叫醒。",  # v6:102 的補句
    "用看得到的訊號（回報、狀態）判斷 PM 有沒有在動。",  # v6:142–147 的補句
)
#: `pmo` v7 keeps every v6 sentence plus the new ones; only the source for
#: `KEY_SENTENCE_CASES` - `findings_for` applies just `PMO_V7_NEW_SENTENCES`
#: (the v2／v3／v4／v5／v6 rows already cover the older lists for v7).
PMO_V7_KEY_SENTENCES = PMO_V6_KEY_SENTENCES + PMO_V7_NEW_SENTENCES
#: What pmo pm `v8` (#455) adds: the `remember:false` sentence shared with
#: worker-team pm v7 (see `REMEMBER_FALSE_SENTENCE`). `v7` and earlier are
#: append-only and not bound by it. Only the source for `KEY_SENTENCE_CASES` -
#: `findings_for` applies just `PMO_V8_NEW_SENTENCES` (the v2~v7 rows already
#: cover the older lists).
PMO_V8_NEW_SENTENCES = (REMEMBER_FALSE_SENTENCE,)
PMO_V8_KEY_SENTENCES = PMO_V7_KEY_SENTENCES + PMO_V8_NEW_SENTENCES
#: What pmo pm `v9` (owner 2026-11-22: the twin compaction is a fixed mechanism)
#: adds: the same twin rules as worker-team pm v8／v9, applied to the PMO itself.
#: The operator and the executor are roles here (a patrol teammate or a throwaway
#: agent; a timed wake or an unattended script), not this session. Each entry is a
#: whole sentence, so deleting or rewording one goes red. `v8` and earlier are
#: append-only and not bound by these. v9 replaces no line of v8 (no REPLACED entry).
PMO_V9_NEW_SENTENCES = (
    "### 長對話壓縮（孿生）",
    "本人 2026-11-22 決定：孿生壓縮是固定機制，不是每次單次授權的例外。",
    "你不自己關自己，也不自己執行切換。",  # 「不自己關自己」是守門句，弱化就紅
    "你的某個 request 的 K-1（input＋cached＋cache_write，來自 `/costs`）超過 N（預設 20 萬）時，"
    "在安全點（沒有進行中的長指令、交接檔與決定檔剛更新、沒有寫到一半的派工）提出。",
    "由巡檢隊員或拋棄式 agent 擔任，不是你自己的 session",
    "切換（關舊 PMO、用 `session: T` 重開）由環境提供的定時叫醒或無人值守腳本執行。",
    "更新交接檔最新一節（含在途的派工、各 PM 的待辦、已排的叫醒），"
    "在派工 channel 或交接檔寫「交接已更新、已暫停」；之後不接新單、不派新工，直到切換完成。",
    "做 T-5 自評（目前的單、做到哪、最近兩個決定與理由）；回報「已恢復」與自評，"
    "並從 `/costs` 取你重開後第一個 request 的 K-1r。",
    "事前探針「錯」就不切換",
    "任一步不符就停下、不重試、回報本人。同一角色一天最多 2 次。",
    "切換後 T-5「錯」，或 24 小時內被本人糾正／退回的次數超過基準＋1，就由執行者明指舊 session S 重開、暫停、回報本人；S 永遠不刪。",
    "T 帶 tag `twin:<S 的 ULID>`；探針用的 fork 用完就刪；回退一律明指 `session`，不調 `updated_at`；"
    "切換後的 T 不刪（等本人看過結果）。",
    "由操作員與執行者記每次切換的 S、T、K-1p、K-1c、探針結果、切換與停機時刻、有無回退，"
    "並交 `twin-switches.jsonl`；你只回報 K-1r 與 T-5 自評。",
    "同一 harness 版本的 PMO 第一次之後不必再單次授權；碰到真機、憑證、被擋的動作的規矩不變，"
    "不請別的 session 代做。",
    "**孿生壓縮重開後的第一件事是 T-5 自評並回報**",
    "K-1 超過 N 且在安全點才提出；探針「錯」、正在跑長指令、同一角色一天已 2 次，都不切，停下回報。",
)
PMO_V9_KEY_SENTENCES = PMO_V8_KEY_SENTENCES + PMO_V9_NEW_SENTENCES
#: v9's pmo sentences as v10 carries them: `PMO_V9_NEW_SENTENCES` minus the T-9 body.
PMO_V9_NEW_SENTENCES_KEPT_IN_V10 = tuple(s for s in PMO_V9_NEW_SENTENCES if s != T9_OLD_FRAGMENT)
#: What pmo pm `v10` (PMO 2026-11-27 轉達本人的決定；依 439 附錄 A.3) adds: the same T-9
#: hygiene order as worker-team pm v10, with `<該角色的 id>` for the role tag (the
#: PMO is a role too) and "該角色" wording throughout item 7 (no bare "PM", see
#: `test_pmo_v10_item7_says_the_role_not_pm`). Each fragment is a key sentence; the v9
#: T-9 line is replaced. The step order ①～⑥ is checked separately (`T9_STEP_MARKERS`).
PMO_V10_NEW_SENTENCES = (
    "**衛生（T-9）**（PMO 2026-11-27 轉達本人的決定，依 `439-role-session-recall.md` 附錄 A.3）：",
    "這是操作員與執行者的操作順序（你不自己做）",
    "全程明指 session",
    "從 S fork 出 T 時用 `--agent <該角色的種類>` 與 `--header` 重寫 tags，**不帶 `role:<該角色的 id>`**",
    "操作員要和該角色同一種 agent",
    "把 T 的 `role:<操作員的 id>`（有的話）拿掉、加上 `twin:<S 的 ULID>`",
    "探針的 fork 用 `--header 'tags=[twin-probe:<T 的 ULID>]'`，探針結束後刪",
    "探針判「對」、探針的 fork 刪掉之後，才對 T 加 `role:<該角色的 id>`，判「錯」就不加、不切換",
    "該角色重開用 `session: T`，核對回應的 `session` 是 T，該角色第一次寫回後確認 `role:` 搜尋的第一列是 T",
    "回退照順序：Close SOP 等到 `exited` → 摘掉 T 的 `role:<該角色的 id>` → 開該角色帶 `session: S`（同種類）",
    "回退一律明指 `session`，不調 `updated_at`；S 永遠不刪，切換後的 T 不刪（等本人看過結果）",
)
PMO_V10_KEY_SENTENCES = tuple(s for s in PMO_V9_KEY_SENTENCES if s != T9_OLD_FRAGMENT) \
    + PMO_V10_NEW_SENTENCES
PMO_V11_NEW_SENTENCES = (
    "在**派工 channel**內、寄件者是秘書身分，且符合**固定樣板**或內文明確要求派工的一般訊息",
    "（系統標為「疑似派工，PMO 判讀」）",
    "固定樣板直接建收件項目；疑似派工由 PMO 判讀後建單／派工",
    "其他 channel 一律不建單。",
    "派工 channel 以外的訊息一律是叫人；",
    "派工 channel 內第一行不是樣板開頭、且無明確派工意圖的提問（例如「進度如何？」）",
    "才是叫人；有明確派工意圖的一般訊息屬疑似派工",
    "樣板開頭有了卻壞掉的，才是不合規的派工。",
)
#: `pmo` `v12` (MyLinuxPool#3452) replaces the same two-per-day cap for the PMO.
PMO_CAP_SENTENCES = tuple(s for s in PMO_V9_NEW_SENTENCES if "同一角色一天" in s)
PMO_V12_NEW_SENTENCES = (
    "任一步不符就停下、不重試、回報本人。"
    "不限每天次數；24 小時內中止滿 3 次，或切換後用量仍在硬上限以上，就停下回報本人。",
    "K-1 超過 N 且在安全點才提出；探針「錯」、正在跑長指令、24 小時內中止滿 3 次、"
    "切換後用量仍在硬上限以上，都不切，停下回報。",
)

#: The v6:101 line the v7 rewrite must not keep whole (design §6): its「停太久」
#: and「必要時」are replaced by the O-1／O-2 threshold and action. Compared after the
#: bold markers are stripped, like the `pm` v5 guard.
PMO_V6_101_SENTENCE = (
    "只在狀態變化時處理（停太久、被擋、額度用完），必要時戳 PM 或專案架構師推進；"
    "架構師的設計細節交給它自己管（PMO 不替它定介面）；PM 隊員的細節交給 PM 管。"
)
#: The v6:99 sentence O-3 must not overwrite (design §6 table: 原樣保留).
PMO_V6_99_SENTENCE = (
    "等待與例行監看交給你自己的 PMO 隊員（照環境說明開，不是各 PM 的隊員），"
    "或交給環境的定時叫醒；PMO 只做判斷、merge、停損、問本人，不自己扛背景等待。"
)

#: Content limits for `v>=1` (B-15/B-16): the body names capabilities, never the
#: concrete tool, model, address or path of one environment. Deliberately NOT in
#: the lists below - 一般詞 the rules themselves need (`session`, `輪換表`,
#: `通道`, `CI`, `git`, `commit`, `repo`, `ssh`, `brief`, `worktree`...), this
#: repo's own component names (`atelier`, `github`, `agora`), and general system
#: paths (`/tmp` - the v1 rule「工作檔不放 `/tmp`」needs the word). Tool names of
#: one environment only; model names; other projects' names (public repo).
#: A model name built on a tool name (`claude-…`) is caught by the tool entry.
#: `herdr`／`SendMessage` are the tools this environment actually hands out
#: (review L1) - names only, the harness itself still says nothing about tools.
TOOL_NAMES = ("angareion", "opencode", "claude", "tmux", "llmgateway", "sidecar", "zsh",
              "herdr", "SendMessage")
MODEL_NAMES = ("gpt-", "gpt3", "gpt4", "sonnet", "opus", "haiku", "gemini",
               "deepseek", "qwen", "llama", "mistral", "kimi", "grok")
OTHER_PROJECT_NAMES = ("MyPMO", "MyLinuxPool", "MyBrain")
#: A machine address, or a path inside somebody's home directory. The body is
#: lower-cased before matching, so the pattern is case-insensitive as well:
#: a case-sensitive `/Users/` would never match `lower()`ed text (review M1).
IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
HOME_PATH_RE = re.compile(r"~/|/Users/", re.IGNORECASE)
#: The two project instruction file names, masked before matching: the `know`
#: MUST sentence has to name them, and `CLAUDE.md` contains `claude`.
INSTRUCTION_FILES_RE = re.compile(r"(?i)\b(?:CLAUDE|AGENTS)\.md\b")

#: Private information the spec also forbids (#134, spec「MUST NOT 含帳號、額度、
#: 憑證名稱」). Matched on the masked, lower-cased body - except the credential
#: environment-variable names, which must stay upper-case to be a name at all.
#: No leading `\b`: `\w` (and so `\b`) counts CJK as a word character. The
#: lookbehind is the address's own class instead: a run that follows a Chinese
#: character can still start (the local part then absorbs the Chinese run and
#: the address is caught), while one start per run keeps a long run without `@`
#: linear (N1 - without it 20,000 characters took about a second, 200 KB about
#: 100 s). The harness id (`…-pm@v1`) is safe: `@v1` has no dot-separated domain.
EMAIL_RE = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
#: Credential shapes: the common prefix plus the low end of that kind's usual
#: length. The minimum is what keeps prose *about* the rule clean - 「不得寫
#: `ghp_` 開頭的字串」 only writes the prefix, so nothing follows it. The
#: boundaries are ASCII-limited on purpose: `\b`／`(?<![\w-])` treat a Chinese
#: character as part of the word, so「金鑰ghp_…」and「AKIA…的值」were clean (W1) -
#: the harness is Chinese prose, where writing the value without a space is
#: natural. `sk-` keeps its lookbehind so `risk-…`／`task-…` stay clean.
TOKEN_PATTERNS = (
    ("GitHub token",
     r"(?<![A-Za-z0-9_-])(?:ghp_|gho_|ghu_|ghs_|ghr_|github_pat_)[A-Za-z0-9_]{20,}"
     r"(?![A-Za-z0-9_])"),
    ("sk- 開頭的 API key",
     r"(?<![A-Za-z0-9_-])sk-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_])"),
    ("AWS access key",
     r"(?<![A-Za-z0-9_])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9_])"),
    ("Slack token",
     r"(?<![A-Za-z0-9_])xox[baprs]-[A-Za-z0-9-]{10,}(?![A-Za-z0-9_])"),
    ("Google API key",
     r"(?<![A-Za-z0-9_])AIza[A-Za-z0-9_-]{30,}(?![A-Za-z0-9_])"),
    ("Google OAuth token",
     r"(?<![A-Za-z0-9_])ya29\.[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_])"),
    ("npm token",
     r"(?<![A-Za-z0-9_])npm_[A-Za-z0-9]{36}(?![A-Za-z0-9_])"),
    ("私鑰檔頭",
     r"-----BEGIN (?:PGP PRIVATE KEY BLOCK|(?:[A-Z]+ )?PRIVATE KEY)-----"),
    ("JWT",
     r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
     r"(?![A-Za-z0-9_])"),
)
TOKEN_RES = tuple((label, re.compile(pattern, re.IGNORECASE))
                  for label, pattern in TOKEN_PATTERNS)
#: Credential environment-variable names. Case-sensitive on the original body:
#: only ALL-CAPS names name a credential, and this project's own non-credential
#: names (`AGORA_AGY_HOME`…) carry none of the suffixes. ASCII-limited
#: boundaries for the same reason as the token shapes (W1): `\b` does not fire
#: between a Chinese character and the name, on either side.
ENV_CREDENTIAL_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|ACCESS_KEY)"
    r"[A-Z0-9_]*(?![A-Za-z0-9_])")
#: A quota figure: the quota word, then (only whitespace/colon/是/為/=/is/of
#: between) at least three digits or a percentage - 「額度 5000」「quota: 5000」
#: 「quota=5000」「quota is 5000」「剩餘 30%」. 「額度用完就換下一個」has no figure
#: and stays clean; 剩餘/餘額 only count with a percentage, so「剩餘 30 分鐘」is
#: not a quota. Arbitrary words between the keyword and the digits are
#: deliberately not allowed: 「額度規則 2024 版」must not read as a quota.
QUOTA_RE = re.compile(
    r"(?:額度|限額|用量|quota|token[ \t]*數)(?:[ \t]*(?:是|為|of|is|[:：=]))?[ \t]*"
    r"(?:\d{1,3}(?:,\d{3})+|\d{3,}|\d+(?:\.\d+)?[ \t]*%)"
    r"|(?:剩餘|餘額)(?:是|為|[:：])?[ \t]*\d+(?:\.\d+)?[ \t]*%",
    re.IGNORECASE)

TEAM_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
VERSION_RE = re.compile(r"^v(\d+)$")
ID_RE = re.compile(r"^atelier:([a-z0-9][a-z0-9-]*)-(pm|arch|impl|test|rev)@v(\d+)$")
#: The sentence the `know` section MUST state. Parenthesised asides are dropped
#: before matching (the real file names AGENTS.md/CLAUDE.md inside them), and the
#: words must appear in this order - a sentence like「指示檔沒有 harness 優先」
#: must not pass (低6).
PROJECT_FIRST = "專案自己的指示檔與工單規則優先"
_PARENTHESISED = re.compile(r"（[^）]*）|\([^)]*\)")


def _states_project_first(know: str) -> bool:
    return PROJECT_FIRST in _PARENTHESISED.sub("", know)

V0_REL = "atelier/worker-team/pm/v0.md"
V1_REL = "atelier/worker-team/pm/v1.md"
IMPL_REL = "atelier/worker-team/impl/v1.md"
REV_REL = "atelier/worker-team/rev/v1.md"
PMO_V2_REL = "atelier/pmo/pm/v2.md"
PMO_REL = "atelier/pmo/pm/v1.md"
PM_V3_REL = "atelier/worker-team/pm/v3.md"
PM_V4_REL = "atelier/worker-team/pm/v4.md"
PM_V5_REL = "atelier/worker-team/pm/v5.md"
PM_V6_REL = "atelier/worker-team/pm/v6.md"
PM_V7_REL = "atelier/worker-team/pm/v7.md"
PM_V8_REL = "atelier/worker-team/pm/v8.md"
PM_V9_REL = "atelier/worker-team/pm/v9.md"
PM_V10_REL = "atelier/worker-team/pm/v10.md"
PM_V11_REL = "atelier/worker-team/pm/v11.md"
PM_V12_REL = "atelier/worker-team/pm/v12.md"
PM_V13_REL = "atelier/worker-team/pm/v13.md"
PM_V14_REL = "atelier/worker-team/pm/v14.md"
PM_V15_REL = "atelier/worker-team/pm/v15.md"
PM_V16_REL = "atelier/worker-team/pm/v16.md"
IMPL_V2_REL = "atelier/worker-team/impl/v2.md"
REV_V2_REL = "atelier/worker-team/rev/v2.md"
IMPL_V3_REL = "atelier/worker-team/impl/v3.md"
REV_V3_REL = "atelier/worker-team/rev/v3.md"
IMPL_V4_REL = "atelier/worker-team/impl/v4.md"
REV_V4_REL = "atelier/worker-team/rev/v4.md"
IMPL_V5_REL = "atelier/worker-team/impl/v5.md"
REV_V5_REL = "atelier/worker-team/rev/v5.md"
IMPL_V6_REL = "atelier/worker-team/impl/v6.md"
IMPL_V7_REL = "atelier/worker-team/impl/v7.md"
REV_V6_REL = "atelier/worker-team/rev/v6.md"
REV_V7_REL = "atelier/worker-team/rev/v7.md"
PMO_V3_REL = "atelier/pmo/pm/v3.md"
PMO_V4_REL = "atelier/pmo/pm/v4.md"
PMO_V5_REL = "atelier/pmo/pm/v5.md"
PMO_V6_REL = "atelier/pmo/pm/v6.md"
PMO_V7_REL = "atelier/pmo/pm/v7.md"
PMO_V8_REL = "atelier/pmo/pm/v8.md"
PMO_V9_REL = "atelier/pmo/pm/v9.md"
PMO_V10_REL = "atelier/pmo/pm/v10.md"
PMO_V11_REL = "atelier/pmo/pm/v11.md"
PMO_V12_REL = "atelier/pmo/pm/v12.md"
PMO_V13_REL = "atelier/pmo/pm/v13.md"
ARCH_REL = "atelier/worker-team/arch/v1.md"
ARCH_V2_REL = "atelier/worker-team/arch/v2.md"
ARCH_V3_REL = "atelier/worker-team/arch/v3.md"
ARCH_V4_REL = "atelier/worker-team/arch/v4.md"
ARCH_V5_REL = "atelier/worker-team/arch/v5.md"
ARCH_V6_REL = "atelier/worker-team/arch/v6.md"
LIFE_PM_V3_REL = "atelier/life-team/pm/v3.md"
LIFE_PM_V4_REL = "atelier/life-team/pm/v4.md"


@dataclass
class Findings:
    """Format violations (errors) and allowed oddities (warnings)."""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _body(sections: dict[str, str]) -> str:
    """The body the content limits read: know/do/judge/dont, in that order.

    The `capabilities` chapter (its subsection names, which are capability names
    and may name an environment) and the frontmatter (the `generated` note names
    the model that wrote the file) are not body - spec「harness 檔的格式」.
    """
    return "\n".join(sections.get(name, "") for name in BODY_SECTIONS)


def _forbidden_in_body(path: str, body: str) -> list[str]:
    """Tool/model/project names, addresses, home paths, and private account data in a `v>=1` body.

    The two project instruction file names are masked first (the `know` MUST
    sentence names them and `CLAUDE.md` contains `claude`); matching is
    case-insensitive, so `CLAUDE` and `claude` are one entry. The private-data
    patterns (#134) read the same masked body: email addresses, credential-token
    shapes (each with a minimum length, so writing the prefix alone is clean),
    credential environment-variable names and quota figures.
    """
    original = INSTRUCTION_FILES_RE.sub("（專案指示檔）", body)
    text = original.lower()
    errors: list[str] = []
    for label, names, why in (
            ("工具名", TOOL_NAMES, "只寫能力；工具名寫在各環境的說明"),
            ("模型名", MODEL_NAMES, "模型只寫「照 PMO 的模型輪換表」"),
            ("其他專案的名字", OTHER_PROJECT_NAMES, "各專案的名字不進 harness")):
        for name in names:
            if name.lower() in text:
                errors.append(f"{path}: 正文寫死了{label}「{name}」（{why}）")
    if IPV4_RE.search(text):
        errors.append(f"{path}: 正文有機器位址（IPv4 樣式）")
    if HOME_PATH_RE.search(text):
        errors.append(f"{path}: 正文有使用者家目錄路徑（`~/`、`/Users/`）；"
                      "通用系統路徑（`/tmp`）不算")
    if EMAIL_RE.search(text):
        errors.append(f"{path}: 正文有 email 樣式（帳號是私人資訊；要指路就寫檔案路徑或案件 id）")
    for label, pattern in TOKEN_RES:
        if pattern.search(text):
            errors.append(f"{path}: 正文有{label}的憑證樣式（憑證不進 harness，"
                          "連樣式字串也不寫）")
    for name in sorted(set(ENV_CREDENTIAL_RE.findall(original))):
        errors.append(f"{path}: 正文有憑證環境變數名「{name}」（憑證名稱不進 harness；"
                      "看環境說明或 brief）")
    if QUOTA_RE.search(text):
        errors.append(f"{path}: 正文有額度數字（額度是私人資訊；harness 只寫照環境的訊號處理）")
    return errors


def _earlier_same_role_teams(role: str, version: int) -> dict[str, int]:
    """team → highest version below `version` for the same role, from the tree.

    Used for the「共用一份」warning (design D7): the next version of one job keeps
    the earlier version's `team`; a new team on a later version means the file is
    being pinned to one environment. Read from the tree because the compared
    version is a different file - `findings_for` only holds this file's text.
    """
    earlier: dict[str, int] = {}
    for candidate in _harness_paths():
        parts = parse_path(candidate.relative_to(REPO).as_posix())
        if parts is None or parts[1] != role or parts[2] >= version:
            continue
        team, _, n = parts
        earlier[team] = max(earlier.get(team, -1), n)
    return earlier


def _capability_subsections(capabilities: str) -> list[tuple[str, str]]:
    """(name, body) for every `### <name>` of the capabilities section, in order."""
    found: list[tuple[str, str]] = []
    name: str | None = None
    lines: list[str] = []
    for line in capabilities.splitlines():
        if line.startswith("### "):
            if name is not None:
                found.append((name, "\n".join(lines)))
            name, lines = line[4:].strip(), []
        elif name is not None:
            lines.append(line)
    if name is not None:
        found.append((name, "\n".join(lines)))
    return found


def findings_for(path: str, text: str) -> Findings:
    """Every format violation in one harness file.

    `path` is the repository-relative posix path (`atelier/<team>/<role>/v<N>.md`):
    the file name is part of the identification, so the check needs it even when
    the text comes from somewhere else (the corruption tests below).
    """
    found = Findings()

    parts = parse_path(path)
    if parts is None:
        found.errors.append(f"{path}: 路徑不符 atelier/<team>/<role>/v<N>.md")

    try:
        front = frontmatter(text)
    except HarnessFormatError as e:
        found.errors.append(f"{path}: frontmatter 讀不了：{e}")
        return found

    for name in REQUIRED_FIELDS:
        if name not in front:
            found.errors.append(f"{path}: frontmatter 缺必填欄位 {name}")
    if front.get("type") != "Harness":
        found.errors.append(f"{path}: type 要是 Harness（{front.get('type')!r}）")

    team, role, version = front.get("team"), front.get("role"), front.get("version")
    if not isinstance(team, str) or not TEAM_RE.match(team):
        found.errors.append(f"{path}: team 要符合 [a-z0-9][a-z0-9-]*（{team!r}）")
    if not isinstance(role, str) or role not in ROLES:
        found.errors.append(f"{path}: role 要是 pm/arch/impl/test/rev 之一（{role!r}）")
    version_match = VERSION_RE.match(version) if isinstance(version, str) else None
    if version_match is None:
        found.errors.append(f"{path}: version 要是 v 加非負整數（{version!r}）")
    if front.get("status") not in STATUSES:
        found.errors.append(
            f"{path}: status 要是 draft/stable/deprecated 之一（{front.get('status')!r}）")

    ident = front.get("id")
    id_match = ID_RE.match(ident) if isinstance(ident, str) else None
    if id_match is None:
        found.errors.append(f"{path}: id 要是 atelier:<team>-<role>@v<N>（{ident!r}）")
    else:
        id_parts = (id_match.group(1), id_match.group(2), int(id_match.group(3)))
        if id_parts[:2] != (team, role):
            found.errors.append(
                f"{path}: id 的 team/role（{id_parts[0]}-{id_parts[1]}）與 frontmatter 不一致")
        if version_match is not None and id_parts[2] != int(version_match.group(1)):
            found.errors.append(
                f"{path}: id 的版本（v{id_parts[2]}）與 frontmatter 的 version 不一致")
    if parts is not None:
        if parts[:2] != (team, role):
            found.errors.append(f"{path}: 檔名的 team/role 與 frontmatter 不一致")
        if version_match is not None and parts[2] != int(version_match.group(1)):
            found.errors.append(f"{path}: 檔名的版本與 frontmatter 的 version 不一致")
        if id_match is not None and id_parts != parts:
            found.errors.append(f"{path}: id 與檔名不一致（{ident} 對 {path}）")

    models = front.get("models")
    if not isinstance(models, dict):
        found.errors.append(f"{path}: models 要是含 floor 與 preferred 的物件（{models!r}）")
    else:
        if "floor" not in models:
            found.errors.append(f"{path}: models 缺 floor（模型識別碼或 null）")
        elif models["floor"] is not None and not isinstance(models["floor"], str):
            found.errors.append(f"{path}: models.floor 要是模型識別碼或 null")
        if "preferred" not in models:
            found.errors.append(f"{path}: models 缺 preferred（有順序的清單，可空）")
        elif not isinstance(models["preferred"], list):
            found.errors.append(f"{path}: models.preferred 要是有序清單（可空）")

    sections = split_sections(text)
    for name in SECTIONS:
        if name not in sections:
            found.errors.append(f"{path}: 缺 {name} 章節")
    if "angareion" in sections:
        found.errors.append(f"{path}: MUST NOT 有 angareion 章節（它是 capabilities 的子節）")
    if not _states_project_first(sections.get("know", "")):
        found.errors.append(f"{path}: know 沒有明寫「專案自己的指示檔與工單規則優先」")

    body = _body(sections)
    judge_and_dont = sections.get("judge", "") + "\n" + sections.get("dont", "")
    if role == "pm" and REVIEW_BY_NON_AUTHOR not in judge_and_dont:
        found.errors.append(f"{path}: pm 職務要寫「{REVIEW_BY_NON_AUTHOR}」（judge 或 dont）")
    if role == "rev" and REV_REVIEW_BY_NON_AUTHOR not in judge_and_dont:
        found.errors.append(
            f"{path}: rev 職務要寫「{REV_REVIEW_BY_NON_AUTHOR}」（judge 或 dont）")
    is_v1_or_later = version_match is not None and int(version_match.group(1)) >= 1
    pmo_version_2_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 2
    pmo_version_3_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 3
    # worker-team's pm v3 (#320). `team == "worker-team"` keeps pmo/pm/v3 (also role
    # pm, version 3) out of this list: it has its own PMO lists above.
    pm_version_3_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 3
    # `pm` v5 (#434) adds the「每件事都在前進」sentences; v4 and earlier are
    # append-only and not bound by them.
    pm_version_5_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 5
    pm_version_6_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 6
    # `pm` v7 (#455) relaxes the workflow-dispatch line and adds the
    # `remember:false` sentence; v6 and earlier are append-only and not bound.
    pm_version_7_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 7
    # `pm` v8 adds the twin-compaction section; v7 and earlier are not bound.
    pm_version_8_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 8
    # `pm` v8's T-8 sentence is replaced by v9, so only v8 itself must carry it.
    pm_version_8_only = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) == 8
    # `pm` v8 and v9 carry the T-9 body (`T9_OLD_FRAGMENT`); v10 replaces it.
    pm_version_8_or_9 = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) in (8, 9)
    # `pm` v9 splits the T-8 record between PMO and PM; v8 and earlier are not bound.
    pm_version_9_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 9
    # `pm` v10 replaces the T-9 hygiene line (item 7) with the 439 A.3 order; v9
    # and earlier are not bound by it.
    pm_version_10_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 10
    pm_version_11_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 11
    pm_version_12_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 12
    pm_version_13_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 13
    pm_version_14_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 14
    pm_version_8_to_14 = team == "worker-team" and role == "pm" \
        and version_match is not None and 8 <= int(version_match.group(1)) <= 14
    pm_version_15_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 15
    pm_version_16_or_later = team == "worker-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 16
    impl_version_7_or_later = role == "impl" \
        and version_match is not None and int(version_match.group(1)) >= 7
    pmo_version_4_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 4
    # The H4 trigger sentence is version-bound (see its list above): v3 and v4
    # read `[group-pending]` out of `dispatch.py`'s output, v5 reads this
    # repo's `[group-handoff]` - so this flag is an exact range, not "or later".
    pmo_version_3_to_4 = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) in (3, 4)
    # `v5` is pinned to `v5` exactly: `v6` rewrote the receiving-entry sentence,
    # so the old words are not forced on it (the v5 file keeps every sentence).
    pmo_version_5 = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) == 5
    pmo_version_6_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 6
    # `pmo` v7 (#434) adds the progress-watch sentences; v6 and earlier are
    # append-only and not bound by them.
    pmo_version_7_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 7
    # `pmo` v8 (#455) adds the `remember:false` sentence; v7 and earlier are
    # append-only and not bound by it.
    pmo_version_8_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 8
    # `pmo` v9 adds the twin-compaction section for the PMO; v8 and earlier are
    # append-only and not bound by it.
    pmo_version_9_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 9
    # `pmo` v9 alone carries the T-9 body (`T9_OLD_FRAGMENT`); v10 replaces it.
    pmo_version_9_only = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) == 9
    # `pmo` v10 replaces the T-9 hygiene line (item 7) with the 439 A.3 order.
    pmo_version_10_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 10
    pmo_version_9_to_11 = team == "pmo" and role == "pm" \
        and version_match is not None and 9 <= int(version_match.group(1)) <= 11
    pmo_version_12_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 12
    pmo_version_13_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 13
    pmo_version_11_or_later = team == "pmo" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 11
    # `arch` is version-bound per file (#403): v1 keeps the「長期常駐」sentence,
    # v2 replaces it with「按需開」, so each list applies only to its own version.
    # `comm` (#236, #432): worker-team pm v4+, impl v2+, rev v2+, arch v3+
    # (older files unbound). #434 adds pmo pm v7+ (PMO's poke is a `comm`
    # action); pmo v1-v6 stay unbound.
    comm_required = version_match is not None and (
        (team == "worker-team"
         and ((role == "pm" and int(version_match.group(1)) >= 4)
              or (role in ("impl", "rev") and int(version_match.group(1)) >= 2)
              or (role == "arch" and int(version_match.group(1)) >= 3)))
        or (team == "pmo" and role == "pm" and int(version_match.group(1)) >= 7))
    arch_version_1 = role == "arch" \
        and version_match is not None and int(version_match.group(1)) == 1
    arch_version_2_or_later = role == "arch" \
        and version_match is not None and int(version_match.group(1)) >= 2
    # `impl`/`rev` v3 (#434) add the delivery-message sentence and `arch` v4 its
    # counterpart; older versions are append-only and not bound by them.
    impl_version_3_or_later = role == "impl" \
        and version_match is not None and int(version_match.group(1)) >= 3
    rev_version_3_or_later = role == "rev" \
        and version_match is not None and int(version_match.group(1)) >= 3
    # `impl`/`rev` v4 (#724) add the retry, hook and dangerous-command sentences and
    # replace the v3 undeliverable line; v3 and earlier are append-only, not bound.
    impl_version_4_or_later = role == "impl" \
        and version_match is not None and int(version_match.group(1)) >= 4
    rev_version_4_or_later = role == "rev" \
        and version_match is not None and int(version_match.group(1)) >= 4
    impl_version_5_or_later = role == "impl" \
        and version_match is not None and int(version_match.group(1)) >= 5
    rev_version_5_or_later = role == "rev" \
        and version_match is not None and int(version_match.group(1)) >= 5
    impl_version_6_or_later = role == "impl" \
        and version_match is not None and int(version_match.group(1)) >= 6
    rev_version_6_or_later = role == "rev" \
        and version_match is not None and int(version_match.group(1)) >= 6
    rev_version_7_or_later = role == "rev" \
        and version_match is not None and int(version_match.group(1)) >= 7
    arch_version_4_or_later = role == "arch" \
        and version_match is not None and int(version_match.group(1)) >= 4
    arch_version_5_or_later = role == "arch" \
        and version_match is not None and int(version_match.group(1)) >= 5
    arch_version_6_or_later = role == "arch" \
        and version_match is not None and int(version_match.group(1)) >= 6
    life_pm_version_4_or_later = team == "life-team" and role == "pm" \
        and version_match is not None and int(version_match.group(1)) >= 4
    for applies, sentences, label in (
            (role == "pm" and is_v1_or_later, PM_KEY_SENTENCES, "v1 起的 pm"),
            (pmo_version_2_or_later, PMO_V2_KEY_SENTENCES, "v2 起的 pmo pm"),
            (pmo_version_3_or_later, PMO_V3_KEY_SENTENCES, "v3 起的 pmo pm"),
            (pmo_version_3_to_4, PMO_V3_TO_4_GROUP_SENTENCES, "v3、v4 的 pmo pm"),
            (pm_version_3_or_later, PM_V3_KEY_SENTENCES, "v3 起的 worker-team pm"),
            (pm_version_5_or_later, PM_V5_NEW_SENTENCES, "v5 起的 worker-team pm"),
            (pm_version_6_or_later, PM_V6_NEW_SENTENCES, "v6 起的 worker-team pm"),
            (pm_version_7_or_later, PM_V7_NEW_SENTENCES, "v7 起的 worker-team pm"),
            (pm_version_8_only, (PM_V8_T8_SENTENCE,), "v8 的 worker-team pm"),
            (pm_version_8_or_later,
             tuple(s for s in PM_V8_NEW_SENTENCES_KEPT_IN_V10 if s not in PM_CAP_SENTENCES),
             "v8 起的 worker-team pm"),
            (pm_version_8_to_14, PM_CAP_SENTENCES, "v8～v14 的 worker-team pm"),
            (pm_version_15_or_later, PM_V15_NEW_SENTENCES, "v15 起的 worker-team pm"),
            (pm_version_16_or_later, PM_V16_NEW_SENTENCES, "v16 起的 worker-team pm"),
            (pm_version_8_or_9, (T9_OLD_FRAGMENT,), "v8、v9 的 worker-team pm"),
            (pm_version_9_or_later, PM_V9_NEW_SENTENCES, "v9 起的 worker-team pm"),
            (pm_version_10_or_later, PM_V10_NEW_SENTENCES, "v10 起的 worker-team pm"),
            (pm_version_11_or_later, PM_V11_NEW_SENTENCES, "v11 起的 worker-team pm"),
            (pm_version_12_or_later, PM_V12_NEW_SENTENCES, "v12 起的 worker-team pm"),
            (pm_version_13_or_later, PM_V13_NEW_SENTENCES, "v13 起的 worker-team pm"),
            (pm_version_14_or_later, PM_V14_NEW_SENTENCES, "v14 起的 worker-team pm"),
            (impl_version_7_or_later, IMPL_V7_NEW_SENTENCES, "v7 起的 impl"),
            (pmo_version_4_or_later, PMO_V4_KEY_SENTENCES, "v4 起的 pmo pm"),
            (pmo_version_5, PMO_V5_KEY_SENTENCES, "v5 的 pmo pm"),
            (pmo_version_6_or_later, PMO_V6_KEY_SENTENCES, "v6 起的 pmo pm"),
            (pmo_version_7_or_later, PMO_V7_NEW_SENTENCES, "v7 起的 pmo pm"),
            (pmo_version_8_or_later, PMO_V8_NEW_SENTENCES, "v8 起的 pmo pm"),
            (pmo_version_9_or_later,
             tuple(s for s in PMO_V9_NEW_SENTENCES_KEPT_IN_V10 if s not in PMO_CAP_SENTENCES),
             "v9 起的 pmo pm"),
            (pmo_version_9_to_11, PMO_CAP_SENTENCES, "v9～v11 的 pmo pm"),
            (pmo_version_12_or_later, PMO_V12_NEW_SENTENCES, "v12 起的 pmo pm"),
            (pmo_version_13_or_later, PMO_V13_NEW_SENTENCES, "v13 起的 pmo pm"),
            (pmo_version_9_only, (T9_OLD_FRAGMENT,), "v9 的 pmo pm"),
            (pmo_version_10_or_later, PMO_V10_NEW_SENTENCES, "v10 起的 pmo pm"),
            (pmo_version_11_or_later, PMO_V11_NEW_SENTENCES, "v11 起的 pmo pm"),
            (role == "impl" and is_v1_or_later, IMPL_KEY_SENTENCES, "v1 起的 impl"),
            (comm_required, (COMM_SENTENCE,), "宣告 comm 的版本（pm v4／impl v2／rev v2／arch v3／pmo v7 起）"),
            (role == "rev" and is_v1_or_later, REV_KEY_SENTENCES, "v1 起的 rev"),
            (arch_version_1, ARCH_KEY_SENTENCES, "v1 的 arch"),
            (arch_version_2_or_later, ARCH_V2_KEY_SENTENCES, "v2 起的 arch"),
            (impl_version_3_or_later, IMPL_V3_NEW_SENTENCES, "v3 起的 impl"),
            (rev_version_3_or_later, REV_V3_NEW_SENTENCES, "v3 起的 rev"),
            (impl_version_4_or_later, IMPL_V4_NEW_SENTENCES, "v4 起的 impl"),
            (rev_version_4_or_later, REV_V4_NEW_SENTENCES, "v4 起的 rev"),
            (impl_version_5_or_later, IMPL_V5_NEW_SENTENCES, "v5 起的 impl"),
            (rev_version_5_or_later and not rev_version_7_or_later,
             REV_V5_NEW_SENTENCES, "v5 的 rev"),
            (rev_version_7_or_later,
             tuple(x for x in REV_V5_NEW_SENTENCES if x != REV_V5_LOAD_SENTENCE),
             "v7 起的 rev（v5 技能句）"),
            (rev_version_7_or_later, REV_V7_NEW_SENTENCES, "v7 起的 rev"),
            (impl_version_6_or_later, IMPL_V6_NEW_SENTENCES, "v6 起的 impl"),
            (rev_version_6_or_later, REV_V6_NEW_SENTENCES, "v6 起的 rev"),
            (arch_version_4_or_later, ARCH_V4_NEW_SENTENCES, "v4 起的 arch"),
            (arch_version_5_or_later, ARCH_V5_NEW_SENTENCES, "v5 起的 arch"),
            (arch_version_6_or_later, ARCH_V6_NEW_SENTENCES, "v6 起的 arch"),
            (life_pm_version_4_or_later, LIFE_PM_V4_NEW_SENTENCES, "v4 起的 life-team pm")):
        if not applies:
            continue
        for sentence in sentences:
            # #1081 replaces the old compaction protocol and these changed clauses.
            new_pm = team == "worker-team" and role == "pm" and int(version_match.group(1)) >= 17
            new_pmo = team == "pmo" and role == "pm" and int(version_match.group(1)) >= 14
            retired = (PM_V8_NEW_SENTENCES_KEPT_IN_V10 + PM_V9_NEW_SENTENCES + PM_V10_NEW_SENTENCES + PM_V15_NEW_SENTENCES if new_pm else
                       PMO_V9_NEW_SENTENCES_KEPT_IN_V10 + PMO_V10_NEW_SENTENCES + PMO_V12_NEW_SENTENCES if new_pmo else ())
            if sentence in retired or ((new_pm or new_pmo) and ("要接續同一位舊隊員" in sentence or "收到、進度中" in sentence)):
                continue
            if pm_version_16_or_later and sentence in PM_V16_REPLACED_SENTENCES:
                continue   # v16 replaces these two v5 lines; v5..v15 keep them
            if pmo_version_13_or_later and sentence in PMO_V13_REPLACED_SENTENCES:
                continue   # v13 replaces this v7 clause; v7..v12 keep it
            if sentence not in body:
                found.errors.append(
                    f"{path}: {label} 職務缺關鍵句「{sentence}」"
                    "（know/do/judge/dont 合起來至少出現一次）")
    # v16／pmo v13／arch v6 (#1071): the replaced sentences must be gone from the body.
    for flag, forbidden, label in (
            (pm_version_16_or_later, PM_V16_FORBIDDEN, "pm v16"),
            (pmo_version_13_or_later, PMO_V13_FORBIDDEN, "pmo v13"),
            (arch_version_6_or_later, ARCH_V6_FORBIDDEN, "arch v6"),
            (life_pm_version_4_or_later, LIFE_PM_V4_FORBIDDEN, "life-team pm v4")):
        if flag:
            for sentence in forbidden:
                if sentence in text:   # whole file: the PM opening line is outside `body`
                    found.errors.append(
                        f"{path}: {label} 還留著要改掉的舊句「{sentence[:24]}…」")
    if is_v1_or_later:
        found.errors.extend(_forbidden_in_body(path, body))
        if isinstance(team, str) and isinstance(role, str):
            earlier = _earlier_same_role_teams(role, int(version_match.group(1)))
            for earlier_team, earlier_version in sorted(earlier.items()):
                if earlier_team != team:
                    found.warnings.append(
                        f"{path}: 同一職務的下一版要沿用較早版本的 team"
                        f"（v{earlier_version} 是 {earlier_team}，這份是 {team}）；"
                        "共用一份的職務不綁單一環境（只警告、不擋）")

    capabilities = sections.get("capabilities")
    if capabilities is not None:
        subsections = _capability_subsections(capabilities)
        names = [name for name, _ in subsections]
        if not subsections:
            found.errors.append(f"{path}: capabilities 要有以能力名為名的 H3 子節")
        for name in sorted({n for n in names if names.count(n) > 1}):
            found.errors.append(f"{path}: capabilities 的子節名重複：{name}")
        if parts is not None and parts[2] == 0 and "angareion" not in names:
            found.errors.append(f"{path}: v0 職務檔的 capabilities 缺 angareion 子節")
        if comm_required and "comm" not in names:
            found.errors.append(
                f"{path}: pm v4／impl v2／rev v2／arch v3／pmo v7 起的 capabilities 要有 comm 子節")
        for name in names:
            if name not in KNOWN_CAPABILITIES:
                found.warnings.append(f"{path}: 未知的能力名 {name}（只警告、不擋）")
            if is_v1_or_later and name in SINGLE_ENVIRONMENT_CAPABILITIES:
                found.warnings.append(
                    f"{path}: capabilities 宣告了只有單一環境提供的 {name}；"
                    "共用一份的職務用中性名（只警告、不擋）")
        for name, body_of_subsection in subsections:
            if not body_of_subsection.strip():
                continue   # 沒有參數＝留空
            try:
                params = yaml.safe_load(body_of_subsection)
            except yaml.YAMLError as e:
                found.errors.append(f"{path}: capabilities/{name} 的參數不是 YAML：{e}")
                continue
            if not isinstance(params, (dict, list)):
                found.errors.append(
                    f"{path}: capabilities/{name} 要用一行 YAML 或清單寫參數，不寫散文")
    return found


# --- the real tree ---------------------------------------------------------------


def _harness_paths() -> list[Path]:
    if not HARNESS_ROOT.is_dir():
        return []
    return sorted(p for p in HARNESS_ROOT.rglob("*.md")
                  if parse_path(p.relative_to(REPO).as_posix()) is not None)


def test_the_tree_has_at_least_one_harness_file():
    assert _harness_paths(), "atelier/ 底下沒有 harness 檔：這個檢查不可以是空的"


@pytest.mark.parametrize("path", _harness_paths(),
                         ids=lambda p: p.relative_to(REPO).as_posix())
def test_every_harness_in_the_tree_passes_the_format_check(path):
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        pytest.fail(f"{path} 不是 UTF-8：{e}")
    found = findings_for(path.relative_to(REPO).as_posix(), text)
    assert not found.errors, "\n".join(found.errors)


# --- each rule is pinned with a corrupted copy of the real file ------------------


def _v0_text() -> str:
    return (REPO / V0_REL).read_text(encoding="utf-8")


def _v1_text() -> str:
    return (REPO / V1_REL).read_text(encoding="utf-8")


def _drop_line(text: str, needle: str) -> str:
    return "".join(line for line in text.splitlines(keepends=True) if needle not in line)


def _drop_section(text: str, heading: str) -> str:
    out: list[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        if line.startswith("## "):
            skipping = line[3:].strip() == heading
        if not skipping:
            out.append(line)
    return "".join(out)


def _drop_frontmatter_block(text: str, key: str) -> str:
    out: list[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        if skipping and (line.startswith("  ") or not line.strip()):
            continue
        skipping = False
        if line.startswith(f"{key}:"):
            skipping = True
            continue
        out.append(line)
    return "".join(out)


MUTATIONS: list[tuple[str, Callable[[str], str], tuple[str, ...]]] = [
    ("拿掉必填欄位 status", lambda t: _drop_line(t, "status:"), ("缺必填欄位", "status")),
    ("拿掉必填欄位 title", lambda t: _drop_line(t, "title:"), ("缺必填欄位", "title")),
    ("version 改歪", lambda t: t.replace("version: v0", "version: vX"), ("version",)),
    ("id 的版本與檔名不一致", lambda t: t.replace("@v0", "@v1", 1), ("id",)),
    ("拿掉 dont 章節", lambda t: _drop_section(t, "dont"), ("dont",)),
    ("拿掉 models 一欄", lambda t: _drop_frontmatter_block(t, "models"), ("models",)),
    ("拿掉 capabilities 的 angareion 子節", lambda t: t.replace("### angareion\n", ""),
     ("angareion",)),
    ("能力子節改成散文", lambda t: t.replace("### github\n", "### github\n這是散文。\n", 1),
     ("散文",)),
    ("多一個 angareion 的 H2 章節",
     lambda t: t.replace("## do\n", "## angareion\n\n參數。\n\n## do\n", 1), ("angareion",)),
    ("know 拿掉專案指示優先", lambda t: _drop_line(t, "與工單規則優先"), ("know",)),
    ("know 寫成反句（指示檔沒有 harness 優先）",
     lambda t: t.replace(
         "**專案自己的指示檔（`AGENTS.md`／`CLAUDE.md`）與工單規則優先**；",
         "專案自己的指示檔沒有 harness 優先；", 1),
     ("know",)),
    ("capabilities 沒有 H3 子節",
     lambda t: "".join(line for line in t.splitlines(keepends=True)
                       if not line.startswith("### ")),
     ("H3",)),
]


@pytest.mark.parametrize("name, corrupt, expected",
                         MUTATIONS, ids=[name for name, _, _ in MUTATIONS])
def test_the_checker_catches_each_format_violation(name, corrupt, expected):
    text = _v0_text()
    broken = corrupt(text)
    assert broken != text, f"這個改壞沒有改到東西：{name}"
    found = findings_for(V0_REL, broken)
    assert any(all(part in error for part in expected) for error in found.errors), \
        f"格式檢查沒有抓到「{name}」：{found.errors}"


def test_the_checker_accepts_the_real_file():
    found = findings_for(V0_REL, _v0_text())
    assert not found.errors, "\n".join(found.errors)


# --- the v1 additions (change atelier-pm-harness-v1, design D7) -----------------

#: One injection per new check, on the real v1 file. `v0` is append-only, so the
#: content limits cannot be pinned on it - they start at `v1`.
V1_MUTATIONS: list[tuple[str, Callable[[str], str], tuple[str, ...]]] = [
    ("拿掉關鍵句（長時間的指令）", lambda t: _drop_line(t, "長時間的指令"), ("關鍵句", "長時間的指令")),
    ("know 寫進工具名", lambda t: _inject(t, "- 收發用 angareion 的指令。\n"), ("工具名", "angareion")),
    ("dont 寫進工具名",
     lambda t: t.replace("## dont\n", "## dont\n\n- 派工用 sidecar 開。\n", 1), ("工具名", "sidecar")),
    ("judge 寫進模型名",
     lambda t: t.replace("## judge\n", "## judge\n\n- 審查交給 gpt-5.2。\n", 1), ("模型名", "gpt-")),
    ("know 寫進機器位址",
     lambda t: t.replace("## know\n", "## know\n\n- 服務在 10.20.30.40。\n", 1), ("位址",)),
    ("do 寫進家目錄路徑",
     lambda t: t.replace("## do\n", "## do\n\n- 工作檔放 ~/work/briefs。\n", 1), ("家目錄",)),
    ("do 寫進 /Users/ 路徑",
     lambda t: t.replace("## do\n", "## do\n\n- 工作檔放 /Users/someone/briefs。\n", 1), ("家目錄",)),
    ("know 寫進工具名 herdr",
     lambda t: t.replace("## know\n", "## know\n\n- 開 session 用 herdr。\n", 1), ("工具名", "herdr")),
    ("dont 寫進工具名 SendMessage",
     lambda t: t.replace("## dont\n", "## dont\n\n- 派工用 SendMessage。\n", 1),
     ("工具名", "SendMessage")),
    ("know 寫進其他專案的名字",
     lambda t: t.replace("## know\n", "## know\n\n- 規則照 MyLinuxPool 的那份。\n", 1), ("其他專案",)),
    ("dont 拿掉審查一律非作者",
     lambda t: t.replace(f"**不審、也不合併自己的 PR：{REVIEW_BY_NON_AUTHOR}。**",
                         "**自己看過就好。**", 1), (REVIEW_BY_NON_AUTHOR,)),
]


def _inject(text: str, line: str) -> str:
    """`line` into the `know` section (the first H2 after the title)."""
    return text.replace("## know\n", f"## know\n\n{line}", 1)


@pytest.mark.parametrize("name, corrupt, expected",
                         V1_MUTATIONS, ids=[name for name, _, _ in V1_MUTATIONS])
def test_the_checker_catches_each_v1_violation(name, corrupt, expected):
    text = _v1_text()
    broken = corrupt(text)
    assert broken != text, f"這個改壞沒有改到東西：{name}"
    found = findings_for(V1_REL, broken)
    assert any(all(part in error for part in expected) for error in found.errors), \
        f"格式檢查沒有抓到「{name}」：{found.errors}"


def test_the_v1_harness_keeps_reviews_by_non_authors():
    """「審查一律非作者」是每一個 pm 版本的規則，不只 v0（design D7）。"""
    found = findings_for(V1_REL, _v1_text())
    assert not found.errors, "\n".join(found.errors)


def test_every_pm_harness_keeps_reviews_by_non_authors():
    pm_files = [p for p in _harness_paths() if parse_path(p.relative_to(REPO).as_posix())[1] == "pm"]
    assert len(pm_files) >= 2, "tree 里沒有 pm 的多個版本，這條檢查等於沒驗到"
    for path in pm_files:
        rel = path.relative_to(REPO).as_posix()
        found = findings_for(rel, path.read_text(encoding="utf-8"))
        assert not found.errors, f"{rel}: {found.errors}"


def test_a_single_environment_capability_name_only_warns():
    """共用一份的職務不該綁單一環境的能力名：警告、不擋（design D6／D7）。"""
    text = _v1_text().replace("### channel\n", "### angareion\n")
    found = findings_for(V1_REL, text)
    assert not found.errors, "\n".join(found.errors)
    assert any("angareion" in warning and "中性名" in warning for warning in found.warnings)


def test_the_v1_harness_passes_the_format_check():
    found = findings_for(V1_REL, _v1_text())
    assert not found.errors, "\n".join(found.errors)
    assert not found.warnings, "\n".join(found.warnings)


def test_the_home_path_check_is_case_insensitive():
    """The body is lower-cased before matching; `/Users/` must still be caught (review M1)."""
    assert HOME_PATH_RE.search("/Users/someone/briefs")
    assert HOME_PATH_RE.search("/users/someone/briefs")
    assert not HOME_PATH_RE.search("/tmp/briefs")


def test_a_later_version_with_a_different_team_only_warns():
    """D7「共用一份」的 team 半條：同一職務的下一版換了 team／role → 警告、不擋（review M2）。

    `v0` 的 team 是 `worker-team`；自洽的另一個 team（`mac`）在格式上沒有錯，但
    「同一職務的下一版」不該突然綁到單一環境，所以只警告。
    """
    text = (_v1_text()
            .replace("id: atelier:worker-team-pm@v1", "id: atelier:mac-pm@v1", 1)
            .replace("team: worker-team", "team: mac", 1))
    found = findings_for("atelier/mac/pm/v1.md", text)
    assert not found.errors, "\n".join(found.errors)
    assert any("較早版本的 team" in warning and "worker-team" in warning
               for warning in found.warnings), found.warnings


def test_the_same_team_as_the_earlier_version_does_not_warn():
    """The real v1 keeps v0's team, so the「共用一份」team 半條 stays quiet."""
    assert not findings_for(V1_REL, _v1_text()).warnings


def test_the_content_limits_skip_v0_and_the_frontmatter():
    """`v0` is append-only and exempt; `generated` is not body (spec「格式」)."""
    injected = _v0_text().replace("## judge\n", "## judge\n\n- 派工用 angareion 的指令。\n", 1)
    assert not findings_for(V0_REL, injected).errors


# --- impl／rev 的關鍵句（#135） --------------------------------------------------


#: One negative case per sentence: (file, sentence, what the error must also say).
#: Built from the constants, so a sentence added to a list is pinned automatically.
KEY_SENTENCE_CASES: list[tuple[str, str, str]] = (
    [(IMPL_REL, sentence, "關鍵句") for sentence in IMPL_KEY_SENTENCES]
    + [(REV_REL, sentence, "關鍵句") for sentence in REV_KEY_SENTENCES]
    + [(REV_REL, REV_REVIEW_BY_NON_AUTHOR, "rev 職務要寫")]
    + [(PMO_V2_REL, sentence, "關鍵句") for sentence in PMO_V2_KEY_SENTENCES]
    + [(PMO_V3_REL, sentence, "關鍵句") for sentence in PMO_V3_KEY_SENTENCES]
    + [(rel, sentence, "關鍵句")
       for rel in (PMO_V3_REL, PMO_V4_REL)
       for sentence in PMO_V3_TO_4_GROUP_SENTENCES]
    + [(ARCH_REL, sentence, "關鍵句") for sentence in ARCH_KEY_SENTENCES]
    + [(ARCH_V2_REL, sentence, "關鍵句") for sentence in ARCH_V2_KEY_SENTENCES]
    + [(ARCH_V3_REL, sentence, "關鍵句") for sentence in ARCH_V3_KEY_SENTENCES]
    + [(PM_V3_REL, sentence, "關鍵句") for sentence in PM_V3_KEY_SENTENCES]
    + [(PMO_V4_REL, sentence, "關鍵句") for sentence in PMO_V4_KEY_SENTENCES]
    + [(PMO_V5_REL, sentence, "關鍵句") for sentence in PMO_V5_KEY_SENTENCES]
    + [(PMO_V6_REL, sentence, "關鍵句") for sentence in PMO_V6_KEY_SENTENCES]
    + [(PMO_V7_REL, sentence, "關鍵句") for sentence in PMO_V7_KEY_SENTENCES]
    + [(PM_V4_REL, sentence, "關鍵句") for sentence in PM_V4_KEY_SENTENCES]
    + [(PM_V5_REL, sentence, "關鍵句") for sentence in PM_V5_KEY_SENTENCES]
    + [(PM_V6_REL, sentence, "關鍵句") for sentence in PM_V6_KEY_SENTENCES]
    + [(PM_V7_REL, sentence, "關鍵句") for sentence in PM_V7_KEY_SENTENCES]
    + [(PM_V8_REL, sentence, "關鍵句") for sentence in PM_V8_KEY_SENTENCES]
    + [(PM_V9_REL, sentence, "關鍵句") for sentence in PM_V9_KEY_SENTENCES]
    + [(PM_V10_REL, sentence, "關鍵句") for sentence in PM_V10_KEY_SENTENCES]
    + [(PM_V11_REL, sentence, "關鍵句") for sentence in PM_V11_KEY_SENTENCES]
    + [(PM_V12_REL, sentence, "關鍵句") for sentence in PM_V12_KEY_SENTENCES]
    + [(PM_V13_REL, sentence, "關鍵句") for sentence in PM_V13_KEY_SENTENCES]
    + [(PM_V14_REL, sentence, "關鍵句") for sentence in PM_V14_KEY_SENTENCES]
    + [(IMPL_V7_REL, sentence, "關鍵句") for sentence in IMPL_V7_KEY_SENTENCES]
    + [(PMO_V10_REL, sentence, "關鍵句") for sentence in PMO_V10_KEY_SENTENCES]
    + [(PMO_V11_REL, sentence, "關鍵句") for sentence in PMO_V11_NEW_SENTENCES]
    + [(PM_V15_REL, sentence, "關鍵句") for sentence in PM_V15_KEY_SENTENCES]
    + [(PM_V16_REL, sentence, "關鍵句") for sentence in PM_V16_NEW_SENTENCES]
    + [(PMO_V13_REL, sentence, "關鍵句") for sentence in PMO_V13_NEW_SENTENCES]
    + [(ARCH_V6_REL, sentence, "關鍵句") for sentence in ARCH_V6_NEW_SENTENCES]
    + [(PMO_V12_REL, sentence, "關鍵句") for sentence in PMO_V12_NEW_SENTENCES]
    + [(PMO_V8_REL, sentence, "關鍵句") for sentence in PMO_V8_KEY_SENTENCES]
    + [(IMPL_V2_REL, sentence, "關鍵句") for sentence in IMPL_V2_KEY_SENTENCES]
    + [(REV_V2_REL, sentence, "關鍵句") for sentence in REV_V2_KEY_SENTENCES]
    + [(IMPL_V3_REL, sentence, "關鍵句") for sentence in IMPL_V3_KEY_SENTENCES]
    + [(REV_V3_REL, sentence, "關鍵句") for sentence in REV_V3_KEY_SENTENCES]
    + [(IMPL_V4_REL, sentence, "關鍵句") for sentence in IMPL_V4_KEY_SENTENCES]
    + [(REV_V4_REL, sentence, "關鍵句") for sentence in REV_V4_KEY_SENTENCES]
    + [(IMPL_V5_REL, sentence, "關鍵句") for sentence in IMPL_V5_KEY_SENTENCES]
    + [(REV_V5_REL, sentence, "關鍵句") for sentence in REV_V5_KEY_SENTENCES]
    + [(IMPL_V6_REL, sentence, "關鍵句") for sentence in IMPL_V6_KEY_SENTENCES]
    + [(REV_V6_REL, sentence, "關鍵句") for sentence in REV_V6_KEY_SENTENCES]
    + [(REV_V7_REL, sentence, "關鍵句") for sentence in REV_V7_KEY_SENTENCES]
    + [(ARCH_V4_REL, sentence, "關鍵句") for sentence in ARCH_V4_KEY_SENTENCES]
    + [(ARCH_V5_REL, sentence, "關鍵句") for sentence in ARCH_V5_KEY_SENTENCES]
)


def _tmp_copy_without(tmp_path: Path, rel: str, sentence: str) -> str:
    """The real file's text with `sentence` taken out, held in a tmp copy.

    The real harness is never rewritten (it is append-only); the checker reads the
    copy. `sentence` must be in the file, so a renamed harness line fails here
    instead of silently testing nothing.
    """
    text = (REPO / rel).read_text(encoding="utf-8")
    assert sentence in text, f"{rel} 裡找不到「{sentence}」：這條測試等於沒驗到"
    copy = tmp_path / Path(rel).name
    copy.write_text(text.replace(sentence, ""), encoding="utf-8")
    return copy.read_text(encoding="utf-8")


@pytest.mark.parametrize("rel, sentence, expected", KEY_SENTENCE_CASES,
                         ids=[f"{Path(rel).parent.name}/{sentence}"
                              for rel, sentence, _ in KEY_SENTENCE_CASES])
def test_a_missing_impl_or_rev_key_sentence_is_flagged(rel, sentence, expected, tmp_path):
    """#135: 每一條關鍵句拿掉都要紅（不是只有 pm 的四句）。"""
    found = findings_for(rel, _tmp_copy_without(tmp_path, rel, sentence))
    assert any(sentence in error and expected in error for error in found.errors), \
        f"格式檢查沒有抓到「{sentence}」被拿掉：{found.errors}"


@pytest.mark.parametrize("rel", (IMPL_REL, REV_REL, ARCH_REL, ARCH_V2_REL,
                                 ARCH_V3_REL, ARCH_V4_REL, PM_V4_REL, PM_V5_REL,
                                 PMO_V7_REL,
                                 IMPL_V2_REL, REV_V2_REL, IMPL_V3_REL, REV_V3_REL,
                                 IMPL_V4_REL, REV_V4_REL, IMPL_V5_REL, REV_V5_REL),
                         ids=("impl", "rev", "arch", "arch-v2", "arch-v3",
                              "arch-v4", "pm-v4", "pm-v5", "pmo-v7", "impl-v2",
                              "rev-v2", "impl-v3", "rev-v3", "impl-v4", "rev-v4",
                              "impl-v5", "rev-v5"))
def test_the_impl_and_rev_harnesses_pass_the_format_check(rel):
    found = findings_for(rel, (REPO / rel).read_text(encoding="utf-8"))
    assert not found.errors, "\n".join(found.errors)


# --- impl／rev v3、arch v4：交件一定發訊息（#434） --------------------------------


def test_older_impl_rev_arch_versions_are_not_bound_by_the_delivery_message():
    """#434：新句只約束 impl／rev v3 起、arch v4 起；舊版沒有這些句子時仍無錯。

    append-only 的舊版不動，也不把新規則追溯套上去。
    """
    for rel, sentences in ((IMPL_V2_REL, IMPL_V3_NEW_SENTENCES),
                           (REV_V2_REL, REV_V3_NEW_SENTENCES),
                           (ARCH_V3_REL, ARCH_V4_NEW_SENTENCES)):
        text = (REPO / rel).read_text(encoding="utf-8")
        for sentence in sentences:
            assert sentence not in text, f"{rel} 不該有下一版的句子：「{sentence}」"
        assert not findings_for(rel, text).errors, rel


def test_the_impl_and_rev_v3_replace_the_v2_report_sentence():
    """#434 D-1：v3 用新句**取代** v2 的「寫完只回覆報告路徑」，不是並存。

    比對的是整句（先去掉粗體記號），不是「回覆報告路徑」這種短詞——新句本身
    含「報告路徑」四個字。這是設計決定的守門，不是格式檢查。
    """
    for rel, old in (
            (IMPL_V3_REL, "寫完只回覆報告路徑給 PM；不在訊息裡重貼整份報告。"),
            (REV_V3_REL, "寫完只回覆報告路徑給 PM。")):
        text = (REPO / rel).read_text(encoding="utf-8")
        plain = text.replace("**", "")
        assert old not in plain, f"{rel} 還留著 v2 的舊句：「{old}」"


def test_the_impl_and_rev_v3_keep_the_undeliverable_message_rule():
    """#434：送不出訊息就不算交件（judge 的硬句）；兩個 v3 檔都要有。"""
    for rel in (IMPL_V3_REL, REV_V3_REL):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert UNDELIVERABLE_SENTENCE in text, f"{rel} 缺了送不出訊息的硬句"


def test_the_arch_v4_review_done_sentence_includes_the_message():
    """#434：arch v4 的「審查什麼算做完」要補「訊息已送出」。"""
    text = (REPO / ARCH_V4_REL).read_text(encoding="utf-8")
    assert ARCH_V4_REVIEW_DONE_SENTENCE in text


# --- impl／rev v4：送訊重試留檔、hook 改寫、危險指令條（#724） ---------------------


@pytest.mark.parametrize("rel, sentences", ((IMPL_V4_REL, IMPL_V4_KEY_SENTENCES),
                                            (REV_V4_REL, REV_V4_KEY_SENTENCES)),
                         ids=("impl-v4", "rev-v4"))
def test_v4_renders_every_key_sentence_in_the_body(rel, sentences):
    """#724：v4 渲染出來的 know／do／judge／dont 合起來，每一句（含 v3 的全部關鍵句）都要在。

    讀的是工作樹上的檔，用的是與 `atelier show --section` 同一套章節切分（`split_sections`），
    不經 origin/main，所以 v4 在合併前也能驗。
    """
    body = _body(split_sections((REPO / rel).read_text(encoding="utf-8")))
    missing = [sentence for sentence in sentences if sentence not in body]
    assert not missing, f"{rel} 渲染後缺：{missing}"


@pytest.mark.parametrize("rel", (IMPL_V4_REL, REV_V4_REL), ids=("impl-v4", "rev-v4"))
def test_v4_replaces_the_v3_undeliverable_line_instead_of_keeping_both(rel):
    """#724 第 1 條：送不出的規則併成一條，v4 不得同時留著 v3 的舊句（不並存）。"""
    text = (REPO / rel).read_text(encoding="utf-8")
    assert UNDELIVERABLE_SENTENCE not in text, f"{rel} 還留著 v3 的舊句"
    assert UNDELIVERABLE_V4_SENTENCE in text


@pytest.mark.parametrize("rel", (IMPL_V4_REL, REV_V4_REL), ids=("impl-v4", "rev-v4"))
def test_v4_has_no_unbounded_retry_wording(rel):
    """#724 修正二：送訊重試是有限次、不輪詢；v4 不得留「一直重試」「直到成功」這類無限重試的字樣。"""
    text = (REPO / rel).read_text(encoding="utf-8")
    for phrase in ("一直重試", "直到成功"):
        assert phrase not in text, f"{rel} 有無限重試的字樣：「{phrase}」"


@pytest.mark.parametrize("rel", (IMPL_V3_REL, REV_V3_REL), ids=("impl-v3", "rev-v3"))
def test_v3_is_not_bound_by_the_v4_sentences(rel):
    """#724：v4 的新句只約束 v4 起；append-only 的 v3 不得有、也不被追溯要求。"""
    text = (REPO / rel).read_text(encoding="utf-8")
    for sentence in IMPL_V4_NEW_SENTENCES:
        assert sentence not in text, f"{rel} 不該有 v4 的句子：「{sentence}」"
    assert not findings_for(rel, text).errors


@pytest.mark.parametrize("rel", (IMPL_V4_REL, REV_V4_REL), ids=("impl-v4", "rev-v4"))
def test_v4_has_matching_version_flags(rel):
    """#724：v4 的 id／version／標題 與檔名一致（版本旗標）。"""
    role = "impl" if rel == IMPL_V4_REL else "rev"
    text = (REPO / rel).read_text(encoding="utf-8")
    assert f"id: atelier:worker-team-{role}@v4\n" in text
    assert "version: v4\n" in text
    assert "（v4）\n" in text.split("\n## ", 1)[0]   # the `# 標題（v4）` heading
    assert not findings_for(rel, text).errors


# --- impl／rev v5：可用技能小節（#739） ------------------------------------------


@pytest.mark.parametrize("rel, sentences", ((IMPL_V5_REL, IMPL_V5_KEY_SENTENCES),
                                            (REV_V5_REL, REV_V5_KEY_SENTENCES)),
                         ids=("impl-v5", "rev-v5"))
def test_v5_renders_every_key_sentence_in_the_body(rel, sentences):
    """#739：v5 渲染出來的 know／do／judge／dont 合起來，含 v4 全部關鍵句與可用技能小節的句子。"""
    body = _body(split_sections((REPO / rel).read_text(encoding="utf-8")))
    missing = [sentence for sentence in sentences if sentence not in body]
    assert not missing, f"{rel} 渲染後缺：{missing}"


@pytest.mark.parametrize("rel", (IMPL_V5_REL, REV_V5_REL), ids=("impl-v5", "rev-v5"))
def test_v5_has_the_skills_subsection_inside_know(rel):
    """#739：「### 可用技能」小節存在，且落在 know 之內（不在 do 之後）。"""
    text = (REPO / rel).read_text(encoding="utf-8")
    assert text.count("\n### 可用技能\n") == 1
    assert text.index("\n## know\n") < text.index("\n### 可用技能\n") < text.index("\n## do\n")


@pytest.mark.parametrize("rel", (IMPL_V5_REL, REV_V5_REL), ids=("impl-v5", "rev-v5"))
def test_v5_does_not_paste_skill_text_or_enable_task_to_pr(rel):
    """#739：只引用技能名；不得出現技能全文的標記或「使用 ponytail-task-to-pr」之類的啟用字樣。"""
    text = (REPO / rel).read_text(encoding="utf-8")
    assert "不使用 ponytail-task-to-pr" in text
    assert text.count("ponytail-task-to-pr") == 1
    assert "name: ponytail" not in text


@pytest.mark.parametrize("rel", (IMPL_V4_REL, REV_V4_REL), ids=("impl-v4", "rev-v4"))
def test_v4_is_not_bound_by_the_v5_sentences(rel):
    """#739：v5 的新句只約束 v5 起；append-only 的 v4 不得有、也不被追溯要求。"""
    text = (REPO / rel).read_text(encoding="utf-8")
    for sentence in IMPL_V5_NEW_SENTENCES:
        assert sentence not in text, f"{rel} 不該有 v5 的句子：「{sentence}」"
    assert not findings_for(rel, text).errors


@pytest.mark.parametrize("rel", (IMPL_V5_REL, REV_V5_REL), ids=("impl-v5", "rev-v5"))
def test_v5_has_matching_version_flags(rel):
    """#739：v5 的 id／version／標題 與檔名一致（版本旗標）。"""
    role = "impl" if rel == IMPL_V5_REL else "rev"
    text = (REPO / rel).read_text(encoding="utf-8")
    assert f"id: atelier:worker-team-{role}@v5\n" in text
    assert "version: v5\n" in text
    assert "（v5）\n" in text.split("\n## ", 1)[0]
    assert not findings_for(rel, text).errors


# --- pm v5：舊預設與不矛盾守門（#434） -------------------------------------------


def test_pm_v4_is_not_bound_by_the_progress_wake_sentences():
    """#434：新句只約束 v5 起；v4 沒有這些句子時仍無錯（append-only 的舊版不動）。"""
    text = (REPO / PM_V4_REL).read_text(encoding="utf-8")
    for sentence in PM_V5_NEW_SENTENCES:
        assert sentence not in text, f"v4 不該有 v5 的句子：「{sentence}」"
    assert not findings_for(PM_V4_REL, text).errors


def test_the_pm_v5_harness_drops_the_old_defaults():
    """#434：v5 不得再留下 v4 的舊預設（含舊的「做完」判準與固定分鐘數）；退路句 P-8 要在（設計決定的守門）。

    比對的是整句，不是「阻塞等待」這種短詞（P-8 本身含那四個字）；先把粗體記號
    去掉，免得只拿掉 `**`、句子還留著時守門照樣綠。這是設計決定的守門，不是格式檢查。
    """
    text = (REPO / PM_V5_REL).read_text(encoding="utf-8")
    plain = text.replace("**", "")
    for old in (
            "閒著就用阻塞等待：一次等到有訊息或逾時，逾時拉長到數分鐘級，等不到就再等一次",
            "有在跑的就掛著監看（隊員、派工），到期就重掛",
            "全部待命時可以停，有新工作派出去時再掛",
            "中斷提示消失",
            "畫面幾分鐘沒動靜就戳隊員"):
        assert old not in plain, f"v5 還留著 v4 的舊預設：「{old}」"
    assert PM_V5_FALLBACK_SENTENCE in text, "v5 缺了叫醒用不了時的退路句（P-8）"


# --- pmo v7：舊版不受約束與不矛盾守門（#434） ------------------------------------


def test_older_pmo_versions_are_not_bound_by_the_progress_watch():
    """#434：新句只約束 pmo v7 起；v1～v6 沒有這些句子時仍無錯（append-only 的舊版不動）。"""
    for rel in (PMO_REL, PMO_V2_REL, PMO_V3_REL, PMO_V4_REL, PMO_V5_REL,
                PMO_V6_REL):
        text = (REPO / rel).read_text(encoding="utf-8")
        for sentence in PMO_V7_NEW_SENTENCES:
            assert sentence not in text, f"{rel} 不該有 v7 的句子：「{sentence}」"
        assert not findings_for(rel, text).errors, rel


def test_the_pmo_v7_harness_rewrites_the_v6_status_sentence():
    """#434 design §6：v6:101 的舊句整句不在（「必要時」改成 O-1／O-2 的門檻與動作），
    v6:99 原句則原樣保留（O-3 只補「PM 自己的叫醒由 PM 排」，不改寫 99）。

    比對的是整句，不是「停太久」「必要時」這種短詞；先去掉粗體記號，免得只拿掉
    `**`、句子還留著時守門照樣綠。這是設計決定的守門，不是格式檢查。
    """
    plain = (REPO / PMO_V7_REL).read_text(encoding="utf-8").replace("**", "")
    assert PMO_V6_101_SENTENCE not in plain, \
        f"v7 還留著 v6:101 的舊句：「{PMO_V6_101_SENTENCE}」"
    assert PMO_V6_99_SENTENCE in plain, \
        f"v7 沒有原樣保留 v6:99：「{PMO_V6_99_SENTENCE}」"


# --- 私人資訊：email、憑證樣式、憑證變數名、額度數字（#134） --------------------


#: One sample per pattern, assembled at run time: the source file must not hold a
#: finished credential shape (the session import scans for those).
FAKE_LEAKS: list[tuple[str, str, str]] = [
    ("email", "some" + "one@" + "exa" + "mple.com", "email"),
    ("GitHub token", "gh" + "p_" + "A" * 26 + "123456", "憑證樣式"),
    ("GitHub fine-grained token", "gith" + "ub_pat_" + "B" * 30, "憑證樣式"),
    ("GitHub refresh token", "gh" + "r_" + "B" * 30, "憑證樣式"),
    ("sk- 開頭的 key", "s" + "k-" + "a" * 24, "憑證樣式"),
    ("AWS access key", "AK" + "IA" + "C" * 16, "憑證樣式"),
    ("AWS temporary credential", "AS" + "IA" + "C" * 16, "憑證樣式"),
    ("Slack token", "xox" + "b-" + "9" * 12 + "-" + "z" * 12, "憑證樣式"),
    ("Google API key", "AI" + "za" + "Q" * 35, "憑證樣式"),
    ("Google OAuth token", "ya" + "29." + "x" * 30, "憑證樣式"),
    ("npm token", "np" + "m_" + "B" * 36, "憑證樣式"),
    ("private key header", "-----BEG" + "IN RSA PRIVATE KEY-----", "憑證樣式"),
    ("PGP private key header",
     "-----BEG" + "IN PGP PRIVATE KEY BLOCK-----", "憑證樣式"),
    ("JWT", "ey" + "J" + "h" * 12 + "." + "p" * 12 + "." + "s" * 16, "憑證樣式"),
    ("credential env var", "ANTHRO" + "PIC_API_KEY", "環境變數名"),
    ("quota with digits", "額度 " + "5000", "額度"),
    ("quota after an equals sign", "quota=" + "5000", "額度"),
    ("quota after is", "quota is " + "5000", "額度"),
    ("quota percentage", "quota: " + "30" + "%", "額度"),
    ("remaining percentage", "剩餘 " + "30" + "%", "額度"),
]


#: The same classes with no space between a Chinese character and the value:
#: Python's `\w` counts CJK, so `\b`／`(?<![\w-])` used to miss these while the
#: harness is Chinese prose (W1). Assembled at run time, like `FAKE_LEAKS`.
CJK_ADJACENT_LEAKS: list[tuple[str, str, str]] = [
    ("GitHub token 緊接在中文之後",
     "金鑰" + "gh" + "p_" + "A" * 26 + "123456", "憑證樣式"),
    ("sk- 緊接在中文之後", "憑證" + "s" + "k-" + "a" * 24, "憑證樣式"),
    ("AWS access key 緊接在中文之後",
     "金鑰" + "AK" + "IA" + "C" * 16, "憑證樣式"),
    ("Slack token 緊接在中文之後",
     "憑證" + "xox" + "b-" + "9" * 12 + "-" + "z" * 12, "憑證樣式"),
    ("Google API key 緊接在中文之後",
     "金鑰" + "AI" + "za" + "Q" * 35, "憑證樣式"),
    ("Google OAuth token 緊接在中文之後",
     "權杖" + "ya" + "29." + "x" * 30, "憑證樣式"),
    ("JWT 緊接在中文之後",
     "權杖" + "ey" + "J" + "h" * 12 + "." + "p" * 12 + "." + "s" * 16, "憑證樣式"),
    ("憑證變數名緊接在中文之後", "變數" + "ANTHRO" + "PIC_API_KEY", "環境變數名"),
    ("AWS access key 後面緊接中文",
     "AK" + "IA" + "C" * 16 + "的值", "憑證樣式"),
    ("憑證變數名後面緊接中文", "ANTHRO" + "PIC_API_KEY" + "的值", "環境變數名"),
]


@pytest.mark.parametrize("name, line, expected", CJK_ADJACENT_LEAKS,
                         ids=[name for name, _, _ in CJK_ADJACENT_LEAKS])
def test_a_value_with_no_space_next_to_a_chinese_character_is_caught(name, line, expected):
    """W1: 中文行文不加空格（「金鑰ghp_…」）時也要抓到。"""
    found = findings_for(V1_REL, _inject(_v1_text(), f"- {line}。\n"))
    assert any(expected in error for error in found.errors), \
        f"格式檢查沒有抓到「{name}」：{found.errors}"


@pytest.mark.parametrize("name, value, expected", FAKE_LEAKS,
                         ids=[name for name, _, _ in FAKE_LEAKS])
def test_the_checker_catches_each_private_value(name, value, expected):
    """#134: 帳號、憑證樣式、憑證名稱、額度數字都算私人資訊（spec「格式」）。"""
    found = findings_for(V1_REL, _inject(_v1_text(), f"- 參考資料：{value}。\n"))
    assert any(expected in error for error in found.errors), \
        f"格式檢查沒有抓到「{name}」：{found.errors}"


def test_prose_about_accounts_is_not_an_address():
    """提到規則、沒有實值：括號內的一般文字與 harness id 都不算（#134）。"""
    line = ("- 帳號與 email 不寫進 harness（要指路就寫檔案路徑或案件 id）；"
            "識別 atelier:worker-team-pm@v1 不是帳號。\n")
    found = findings_for(V1_REL, _inject(_v1_text(), line))
    assert not found.errors, "\n".join(found.errors)
    assert not EMAIL_RE.search("atelier:worker-team-pm@v1")


def test_prose_about_the_token_rule_is_not_a_token():
    """只寫前綴、後面沒有長字串：散文談規則不算（#134）。"""
    line = ("- 憑證不進 harness：`ghp_`、`ghr_`、`sk-`、`AKIA`、`ASIA`、`xoxb-`、`AIza`、"
            "`ya29.`、`npm_` 開頭的字串，以及 `-----BEGIN … PRIVATE KEY-----` 這種檔頭都不寫。\n")
    found = findings_for(V1_REL, _inject(_v1_text(), line))
    assert not found.errors, "\n".join(found.errors)


def test_the_sk_lookbehind_keeps_prose_about_tasks_clean():
    """`risk-`／`task-`／`desk-` 後面接長字串不是 key（N5/M7：拿掉 lookbehind 會紅）。"""
    words = ("ri" + "sk" + "-assessment-for-deployment-process",
             "task-" + "a" * 25, "desk-" + "a" * 25)
    line = "- " + "、".join(words) + " 都是工作名，不是憑證。\n"
    found = findings_for(V1_REL, _inject(_v1_text(), line))
    assert not found.errors, "\n".join(found.errors)
    assert not any(res.search(word.lower()) for _, res in TOKEN_RES for word in words), \
        "sk- 的 lookbehind 失效：task-/risk-/desk- 後的長字串被當成 key"


def test_a_jwt_needs_three_long_enough_segments():
    """`eyJ` 之後三段都要夠長（N5/M12：放寬成只有 `eyJ` 前綴會紅）。"""
    short = "ey" + "J" + "h" * 12 + "." + "p" * 5 + "." + "s" * 16
    line = "- 這個字串不是 JWT：" + short + "。\n"
    assert not findings_for(V1_REL, _inject(_v1_text(), line)).errors
    assert not any(res.search(short.lower()) for _, res in TOKEN_RES), \
        f"JWT 樣式放寬了：{short} 被當成 JWT"


def test_an_address_right_after_a_chinese_character_is_still_caught():
    """信箱緊接在中文之後也要抓到（REVIEW-134 的漏擋表那一列；別改成 ASCII 限定的局部部分）。"""
    line = "- 我的信箱" + "some" + "one@" + "exa" + "mple.com" + "。\n"
    found = findings_for(V1_REL, _inject(_v1_text(), line))
    assert any("email" in error for error in found.errors), found.errors


def test_a_long_run_without_an_at_sign_is_checked_quickly():
    r"""N1: `[\w.+-]+@` 沒有起點錨點時是二次方 - 20,000 字元（無 `@`）約 1 秒。

    門檻刻意寬鬆（0.5 秒；正常約 0.001 秒），避免慢機器偶發紅。
    """
    text = "a" * 20_000
    started = time.perf_counter()
    assert not EMAIL_RE.search(text)
    elapsed = time.perf_counter() - started
    assert elapsed < 0.5, f"20,000 字元的連續字串花了 {elapsed:.3f} 秒（二次方時間？）"


def test_a_long_run_of_spaces_after_a_quota_word_is_checked_quickly():
    """修正輪新引入的二次方：兩個相鄰的 `[ \\t]*` 夾著可省略群組，32,000 個空白約 28 秒。"""
    text = "額度" + " " * 32_000 + "x"
    started = time.perf_counter()
    assert not QUOTA_RE.search(text)
    elapsed = time.perf_counter() - started
    assert elapsed < 0.5, f"額度後接 32,000 個空白花了 {elapsed:.3f} 秒（二次方時間？）"


def test_prose_about_credential_names_is_not_a_name():
    """「憑證的環境變數名」這句話沒有名字，不算（#134）。"""
    line = "- 憑證的環境變數名不寫進 harness（看環境說明或 brief）。\n"
    found = findings_for(V1_REL, _inject(_v1_text(), line))
    assert not found.errors, "\n".join(found.errors)
    assert not ENV_CREDENTIAL_RE.search("AGORA_AGY_HOME")


def test_the_projects_own_environment_names_are_not_credentials():
    """`AGORA_…` 是本專案非憑證的環境變數名，不能被當成憑證（#134）。"""
    line = "- 等待用 AGORA_AGY_HOME 這類環境變數（它們不是憑證）。\n"
    assert not findings_for(V1_REL, _inject(_v1_text(), line)).errors


def test_prose_about_the_quota_rule_is_not_a_figure():
    """「額度用完就換下一個」沒有數字；「剩餘 30 分鐘」不是額度（#134、N2）。"""
    line = "- 額度用完就換下一個（照環境的訊號處理）；剩餘的時間留給回報。\n"
    assert not findings_for(V1_REL, _inject(_v1_text(), line)).errors
    for prose in ("額度用完就換下一個", "額度規則 2024 版", "5000 行", "30 秒",
                  "剩餘 30 分鐘"):
        assert not QUOTA_RE.search(prose), prose
    assert QUOTA_RE.search("額度 5000")
    assert QUOTA_RE.search("quota=" + "5000")
    assert QUOTA_RE.search("quota is " + "5000")


def test_a_two_digit_quota_is_not_a_quota():
    """額度數字至少三位（N5/M11：放寬成任意位數時這條會紅）。"""
    line = "- 額度 99 只是舉例的兩位數，不是額度。\n"
    assert not findings_for(V1_REL, _inject(_v1_text(), line)).errors
    assert not QUOTA_RE.search("額度 99")


def test_the_private_data_limits_skip_v0_and_the_frontmatter():
    """#134 的規則與舊規則同範圍：`v0` 與 frontmatter 不是正文。"""
    address = "some" + "one@" + "exa" + "mple.com"
    v0 = _v0_text().replace("## judge\n", f"## judge\n\n- 帳號 {address}。\n", 1)
    assert not findings_for(V0_REL, v0).errors
    v1 = _v1_text().replace("description: repo／team PM",
                            f"description: {address} repo／team PM", 1)
    assert not findings_for(V1_REL, v1).errors


def test_review_a3_an_address_and_a_token_are_caught():
    """REVIEW-120 a3：這一行以前是綠的（檢查器只擋工具名那一類）。"""
    line = ("- 帳號 " + "some" + "one@" + "exa" + "mple.com"
            + "、token " + "gh" + "p_" + "A" * 26 + "123456" + "。\n")
    found = findings_for(V1_REL, _inject(_v1_text(), line))
    assert any("email" in error for error in found.errors), found.errors
    assert any("憑證樣式" in error for error in found.errors), found.errors


def test_review_a6_a_credential_name_and_a_quota_figure_are_caught():
    """REVIEW-120 a6：它以前只因為 `MyBrain` 才紅；拿掉那個名字也要紅。"""
    line = ("- 憑證名稱 " + "ANTHRO" + "PIC_API_KEY" + "、本月額度 " + "5000" + "。\n")
    found = findings_for(V1_REL, _inject(_v1_text(), line))
    assert any("環境變數名" in error for error in found.errors), found.errors
    assert any("額度" in error for error in found.errors), found.errors
    assert not any("其他專案" in error for error in found.errors), found.errors


def test_the_instruction_file_names_are_masked_before_matching():
    """`know` MUST name CLAUDE.md/AGENTS.md; `CLAUDE.md` contains `claude`."""
    text = _v1_text().replace("## know\n", "## know\n\n- 專案指示檔是 CLAUDE.md 與 AGENTS.md。\n", 1)
    assert not findings_for(V1_REL, text).errors


def test_a_general_system_path_is_not_a_home_path():
    """`/tmp` is not private: the v1 rule「工作檔不放 `/tmp`」needs the word."""
    text = _v1_text().replace("## know\n", "## know\n\n- 暫存檔放 /tmp/briefs。\n", 1)
    assert not findings_for(V1_REL, text).errors


def test_the_file_name_version_must_match_the_id():
    found = findings_for("atelier/worker-team/pm/v1.md", _v0_text())
    assert any("檔名" in error for error in found.errors)


def test_the_reviewer_role_is_rev_of_its_own():
    """#97: `rev` is a role, not a synonym for `arch`."""
    assert ROLES == ("pm", "arch", "impl", "test", "rev")
    assert "reviewer" not in ROLES  # the reviewer does not borrow arch

    ident = parse_id("atelier:worker-team-rev@v0")
    assert (ident.team, ident.role, ident.version) == ("worker-team", "rev", 0)
    assert path_for("worker-team", "rev", 0) == "atelier/worker-team/rev/v0.md"
    assert parse_path("atelier/worker-team/rev/v0.md") == ("worker-team", "rev", 0)

    text = (_v0_text().replace("atelier:worker-team-pm", "atelier:worker-team-rev")
            .replace("role: pm", "role: rev").replace("/pm/v0.md", "/rev/v0.md")
            .replace("審查一律非作者", "不審自己的作品"))
    found = findings_for("atelier/worker-team/rev/v0.md", text)
    assert not found.errors, "\n".join(found.errors)


def test_an_unknown_role_is_still_refused():
    for text in ("atelier:worker-team-reviewer@v0", "atelier:worker-team-sec@v0"):
        with pytest.raises(InvalidId):
            parse_id(text)
    assert parse_path("atelier/worker-team/reviewer/v0.md") is None


def test_a_non_v0_role_file_need_not_declare_angareion():
    """`angareion` is a MUST for v0 role files; later versions only SHOULD."""
    text = _v1_text().replace("### angareion\n\n", "")
    found = findings_for(V1_REL, text)
    assert not found.errors, "\n".join(found.errors)


def test_an_unknown_capability_name_only_warns():
    found = findings_for(V0_REL, _v0_text().replace("### agora", "### 新能力"))
    assert not found.errors, "\n".join(found.errors)
    assert any("新能力" in warning for warning in found.warnings)


def test_duplicate_capability_subsection_names_are_flagged():
    found = findings_for(V0_REL, _v0_text().replace("### agora", "### github"))
    assert any("重複" in error for error in found.errors)


def test_a_missing_floor_is_flagged():
    found = findings_for(V0_REL, _drop_line(_v0_text(), "floor:"))
    assert any("floor" in error for error in found.errors)


def test_broken_frontmatter_is_flagged():
    found = findings_for(V0_REL, _v0_text().replace("type: Harness", "type: [Harness", 1))
    assert any("frontmatter" in error for error in found.errors)


# --- append-only (spec「識別、版本與路徑」) ---------------------------------------


def _git_result(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    proc = _git_result(repo, *args)
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc


def append_only_base(repo: Path = REPO) -> str | None:
    """The merge-base with `origin/main`, or None when there is no origin/base."""
    if _git_result(repo, "rev-parse", "--verify", "--quiet", "origin/main").returncode != 0:
        return None
    proc = _git_result(repo, "merge-base", "HEAD", "origin/main")
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _changed_paths(repo: Path, base_rev: str, *rev_args: str) -> list[tuple[str, str | None, str]]:
    """(status, old path or None, path) for every atelier/ change the diff reports."""
    listing = _git(repo, "diff", "--name-status", base_rev, *rev_args, "--", HARNESS_ROOT.name)
    changes: list[tuple[str, str | None, str]] = []
    for line in listing.stdout.splitlines():
        fields = line.split("\t")
        if len(fields) == 2:
            changes.append((fields[0], None, fields[1]))
        elif len(fields) >= 3:   # R/C: <status>\t<old>\t<new>
            changes.append((fields[0], fields[1], fields[-1]))
    return changes


def _violation_for(status: str, old: str | None, path: str) -> str | None:
    """The message for a forbidden change, or None for the one allowed change (A of v<N>.md)."""
    if status == "A":
        if parse_path(path) is not None:
            return None   # a new version file: the only way content may change
        return f"{path}: 新增的不是版本檔（atelier/ 底下只放 v<N>.md 版本檔）"
    changed = {"M": "被修改（含模式變更）", "D": "被刪除", "R": "被改名",
               "T": "型別變更（不再是普通檔案）"}.get(status[0], f"有未預期的變化（{status}）")
    target = f"{old} → {path}" if old else path
    if parse_path(path) is not None:
        return f"{target}: 已發布的版本檔{changed}；內容有變要新增下一個版本檔（append-only）"
    return f"{target}: atelier/ 底下的檔案{changed}（append-only）"


def append_only_violations(repo: Path, base_rev: str) -> list[str]:
    """Everything under atelier/ that changed since `base_rev` in a forbidden way.

    Both the commits (`base_rev..HEAD`) and the live working tree are compared:
    a violation committed and then reverted in the working tree still counts.
    The only allowed change is an added new version file (`A` on `v<N>.md`);
    every M/D/R/T - and a bare mode change, which git reports as `M` - is a
    violation, so edits, deletions, renames, chmod and file/symlink swaps are
    all caught.
    """
    violations: dict[str, None] = {}
    for rev_args in (("HEAD",), ()):   # committed first, then the working tree
        for status, old, path in _changed_paths(repo, base_rev, *rev_args):
            message = _violation_for(status, old, path)
            if message is not None:
                violations.setdefault(message, None)
    return list(violations)


def _check_published_versions(repo: Path = REPO) -> None:
    base = append_only_base(repo)
    if base is None:
        pytest.skip(f"{repo} 沒有 origin/main（或沒有 merge-base）：append-only 沒被驗到，"
                    "這不是通過")
    violations = append_only_violations(repo, base)
    assert not violations, "\n".join(violations)


def test_published_version_files_are_append_only():
    _check_published_versions()


def test_without_an_origin_the_check_skips_with_a_reason(tmp_path):
    """Degradation must be a stated skip, not a silent pass (no origin/base)."""
    repo = tmp_path / "no-origin"
    repo.mkdir()
    _git(repo, "init", "-q")
    with pytest.raises(pytest.skip.Exception, match="origin/main"):
        _check_published_versions(repo)


def _fake_repo(tmp_path: Path) -> tuple[Path, str]:
    """A repo whose base commit holds v0.md, a non-version file and a README."""
    repo = tmp_path / "repo"
    (repo / "atelier/worker-team/pm").mkdir(parents=True)
    (repo / "atelier/worker-team/pm/v0.md").write_text("v0 的內容\n", encoding="utf-8")
    (repo / "atelier/worker-team/pm/notes.md").write_text("筆記\n", encoding="utf-8")
    (repo / "README.md").write_text("repo\n", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "-c", "user.name=atelier-test", "-c", "user.email=atelier-test@example.invalid",
         "add", "-A")
    _git(repo, "-c", "user.name=atelier-test", "-c", "user.email=atelier-test@example.invalid",
         "commit", "-q", "-m", "v0")
    return repo, _git(repo, "rev-parse", "HEAD").stdout.strip()


def test_append_only_flags_an_edited_version_file(tmp_path):
    repo, base = _fake_repo(tmp_path)
    (repo / "atelier/worker-team/pm/v0.md").write_text("v0 改過了\n", encoding="utf-8")
    violations = append_only_violations(repo, base)
    assert len(violations) == 1 and "v0.md" in violations[0], violations


def test_append_only_flags_an_edit_that_was_committed_and_then_reverted(tmp_path):
    """The working tree may look clean again - the committed edit still counts (低3)."""
    repo, base = _fake_repo(tmp_path)
    version = repo / "atelier/worker-team/pm/v0.md"
    version.write_text("v0 改過又 commit 了\n", encoding="utf-8")
    _git(repo, "-c", "user.name=atelier-test", "-c", "user.email=atelier-test@example.invalid",
         "add", "-A")
    _git(repo, "-c", "user.name=atelier-test", "-c", "user.email=atelier-test@example.invalid",
         "commit", "-q", "-m", "edit")
    _git(repo, "checkout", base, "--", "atelier")   # working tree back to the published bytes
    assert _git(repo, "diff", "--name-status", base, "--", "atelier").stdout == ""
    violations = append_only_violations(repo, base)
    assert len(violations) == 1 and "v0.md" in violations[0], violations


def test_append_only_flags_a_mode_change(tmp_path):
    """chmod is a change too: git reports it as M and it must be a violation (低4)."""
    repo, base = _fake_repo(tmp_path)
    os.chmod(repo / "atelier/worker-team/pm/v0.md", 0o755)
    violations = append_only_violations(repo, base)
    assert len(violations) == 1 and "模式變更" in violations[0], violations


def test_append_only_flags_a_symlink_swap(tmp_path):
    """Replacing the file with a symlink of the same content is a type change (低4)."""
    repo, base = _fake_repo(tmp_path)
    pm = repo / "atelier/worker-team/pm"
    (pm / "v0.target").write_text("v0 的內容\n", encoding="utf-8")
    (pm / "v0.md").unlink()
    (pm / "v0.md").symlink_to("v0.target")
    violations = append_only_violations(repo, base)
    assert len(violations) == 1 and "型別" in violations[0], violations


def test_append_only_flags_a_deleted_version_file(tmp_path):
    repo, base = _fake_repo(tmp_path)
    (repo / "atelier/worker-team/pm/v0.md").unlink()
    violations = append_only_violations(repo, base)
    assert len(violations) == 1 and "刪除" in violations[0], violations


def test_append_only_accepts_a_new_version_file(tmp_path):
    repo, base = _fake_repo(tmp_path)
    (repo / "atelier/worker-team/pm/v1.md").write_text("v1 的內容\n", encoding="utf-8")
    assert append_only_violations(repo, base) == []


def test_append_only_flags_a_change_to_a_file_that_is_not_a_version_file(tmp_path):
    repo, base = _fake_repo(tmp_path)
    (repo / "atelier/worker-team/pm/notes.md").write_text("筆記改過\n", encoding="utf-8")
    violations = append_only_violations(repo, base)
    assert len(violations) == 1 and "notes.md" in violations[0], violations


def test_append_only_ignores_changes_outside_the_harness_tree(tmp_path):
    repo, base = _fake_repo(tmp_path)
    (repo / "README.md").write_text("README 改過\n", encoding="utf-8")
    assert append_only_violations(repo, base) == []


# --- comm 能力（#236、#432） ----------------------------------------------------


@pytest.mark.parametrize("rel", (PM_V4_REL, PM_V5_REL, IMPL_V2_REL, REV_V2_REL,
                                 ARCH_V3_REL, IMPL_V3_REL, REV_V3_REL, ARCH_V4_REL,
                                 IMPL_V4_REL, REV_V4_REL, IMPL_V5_REL, REV_V5_REL,
                                 PMO_V7_REL),
                         ids=("pm-v4", "pm-v5", "impl-v2", "rev-v2", "arch-v3",
                              "impl-v3", "rev-v3", "arch-v4", "impl-v4", "rev-v4",
                              "impl-v5", "rev-v5", "pmo-v7"))
def test_a_comm_version_without_the_comm_subsection_is_flagged(rel):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert "### comm\n" in text
    found = findings_for(rel, text.replace("### comm\n", ""))
    assert any("comm 子節" in error for error in found.errors), found.errors


@pytest.mark.parametrize("rel", (PM_V4_REL, PM_V5_REL, IMPL_V2_REL, REV_V2_REL,
                                 ARCH_V3_REL, IMPL_V3_REL, REV_V3_REL, ARCH_V4_REL,
                                 IMPL_V4_REL, REV_V4_REL, IMPL_V5_REL, REV_V5_REL,
                                 PMO_V7_REL),
                         ids=("pm-v4", "pm-v5", "impl-v2", "rev-v2", "arch-v3",
                              "impl-v3", "rev-v3", "arch-v4", "impl-v4", "rev-v4",
                              "impl-v5", "rev-v5", "pmo-v7"))
def test_the_comm_sentence_names_no_tool(rel):
    body = (REPO / rel).read_text(encoding="utf-8")
    assert "aicomm" not in body


def test_older_versions_are_not_bound_by_the_comm_rule():
    """`arch` v1／v2 只有 github／channel，不因新規則被要求 comm（#432）。"""
    for rel in (PM_V3_REL, IMPL_REL, REV_REL, ARCH_REL, ARCH_V2_REL):
        text = (REPO / rel).read_text(encoding="utf-8")
        assert "### comm\n" not in text
        assert COMM_SENTENCE not in text
        found = findings_for(rel, text)
        assert not found.errors, found.errors


def test_pm_v5_is_not_bound_by_the_merge_evidence_sentences():
    text = (REPO / PM_V5_REL).read_text(encoding="utf-8")
    for sentence in PM_V6_NEW_SENTENCES:
        assert sentence not in text
    assert not findings_for(PM_V5_REL, text).errors


def test_pm_v6_has_matching_version_flags():
    """#455：v7 出現之後，v6 不再是最大版；旗標仍然要對得上（照 #450 的寫法）。"""
    text = (REPO / PM_V6_REL).read_text(encoding="utf-8")
    assert "id: atelier:worker-team-pm@v6\n" in text
    assert "version: v6\n" in text
    assert "# PM（v6）\n" in text
    assert not findings_for(PM_V6_REL, text).errors


@pytest.mark.parametrize("old,new", [("@v6", "@v5"), ("version: v6", "version: v5")])
def test_pm_v6_wrong_version_flags_are_flagged(tmp_path, old, new):
    text = (REPO / PM_V6_REL).read_text(encoding="utf-8")
    copy = tmp_path / "v6.md"
    copy.write_text(text.replace(old, new, 1), encoding="utf-8")
    assert findings_for(PM_V6_REL, copy.read_text(encoding="utf-8")).errors


def test_pm_v6_is_not_bound_by_the_v7_sentences():
    """#455：新句只約束 worker-team pm v7 起；v6 沒有這些句子時仍無錯。

    append-only 的舊版不動，也不把新規則追溯套上去。
    """
    text = (REPO / PM_V6_REL).read_text(encoding="utf-8")
    for sentence in PM_V7_NEW_SENTENCES:
        assert sentence not in text, f"v6 不該有 v7 的句子：「{sentence}」"
    assert not findings_for(PM_V6_REL, text).errors


def test_pmo_v7_is_not_bound_by_the_v8_sentence():
    """#455：`remember:false` 那句話只約束 pmo pm v8 起；v7 沒有它時仍無錯。"""
    text = (REPO / PMO_V7_REL).read_text(encoding="utf-8")
    for sentence in PMO_V8_NEW_SENTENCES:
        assert sentence not in text, f"v7 不該有 v8 的句子：「{sentence}」"
    assert not findings_for(PMO_V7_REL, text).errors


def test_the_pm_v7_dispatch_relaxation_keeps_the_real_machine_limits():
    """#455：放寬只到 `ci.yml`、`ref` 填自己的分支；動真機或改設定的 workflow
    仍禁（句子裡要有 `create-worker`／`delete-worker`），而 v6:162 那句
    「不讓隊員 … dispatch workflow」原樣保留（`dont` 第 162 行不動）。
    """
    text = (REPO / PM_V7_REL).read_text(encoding="utf-8")
    assert PM_V7_DISPATCH_SENTENCE in text
    assert "`ci.yml`" in PM_V7_DISPATCH_SENTENCE
    assert "`create-worker`" in PM_V7_DISPATCH_SENTENCE
    assert "`delete-worker`" in PM_V7_DISPATCH_SENTENCE
    assert PM_V6_TEAMMATE_DISPATCH_SENTENCE in text, \
        "v7 沒有原樣保留「不讓隊員 … dispatch workflow」那句"


def test_pm_v7_has_matching_version_flags():
    text = (REPO / PM_V7_REL).read_text(encoding="utf-8")
    assert "id: atelier:worker-team-pm@v7\n" in text
    assert "version: v7\n" in text
    assert "# PM（v7）\n" in text
    assert not findings_for(PM_V7_REL, text).errors


def test_pmo_v8_has_matching_version_flags():
    text = (REPO / PMO_V8_REL).read_text(encoding="utf-8")
    assert "id: atelier:pmo-pm@v8\n" in text
    assert "version: v8\n" in text
    assert "# PMO（v8）\n" in text
    assert not findings_for(PMO_V8_REL, text).errors


def test_pmo_v9_has_matching_version_flags():
    text = (REPO / PMO_V9_REL).read_text(encoding="utf-8")
    assert "id: atelier:pmo-pm@v9\n" in text
    assert "version: v9\n" in text
    assert "# PMO（v9）\n" in text
    assert not findings_for(PMO_V9_REL, text).errors


@pytest.mark.parametrize("sentence", PMO_V9_NEW_SENTENCES)
def test_pmo_v9_without_a_new_sentence_is_flagged(sentence):
    """每個 pmo v9 新句刪掉就紅（負向測試）。"""
    text = (REPO / PMO_V9_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(PMO_V9_REL, text.replace(sentence, "", 1)).errors


@pytest.mark.parametrize("sentence", PMO_V8_KEY_SENTENCES)
def test_pmo_v9_without_a_v8_sentence_is_flagged(sentence):
    """pmo v9 必須保留 v8 的每一句；刪掉任一句就紅。"""
    text = (REPO / PMO_V9_REL).read_text(encoding="utf-8")
    assert findings_for(PMO_V9_REL, text.replace(sentence, "")).errors


def test_pmo_v11_is_latest_and_has_matching_version_flags():
    text = (REPO / PMO_V11_REL).read_text(encoding="utf-8")
    assert "id: atelier:pmo-pm@v11\n" in text
    assert "version: v11\n" in text
    assert "# PMO（v11）\n" in text
    assert not findings_for(PMO_V11_REL, text).errors


def test_pmo_v11_drops_the_two_v10_lines():
    old = (REPO / PMO_V10_REL).read_text(encoding="utf-8")
    new = (REPO / PMO_V11_REL).read_text(encoding="utf-8")
    for line in REPLACED_SENTENCES[("pmo/pm", 10, 11)]:
        assert line in old
        assert line not in new


@pytest.mark.parametrize("version", range(1, 11))
def test_pmo_older_versions_are_not_bound_by_v11_sentences(version):
    rel = f"atelier/pmo/pm/v{version}.md"
    text = (REPO / rel).read_text(encoding="utf-8")
    assert not findings_for(rel, text).errors


@pytest.mark.parametrize("sentence", PMO_V10_NEW_SENTENCES)
def test_pmo_v10_without_a_new_sentence_is_flagged(sentence):
    """v10 的 T-9 衛生順序每一段刪掉或改掉就紅（負向測試）。"""
    text = (REPO / PMO_V10_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(PMO_V10_REL, text.replace(sentence, "", 1)).errors


@pytest.mark.parametrize("sentence", [s for s in PMO_V9_KEY_SENTENCES if s != T9_OLD_FRAGMENT])
def test_pmo_v10_without_a_v9_sentence_is_flagged(sentence):
    """pmo v10 必須保留 v9 的每一句（T-9 舊句除外，它被 v10 取代）；刪掉任一句就紅。"""
    text = (REPO / PMO_V10_REL).read_text(encoding="utf-8")
    assert findings_for(PMO_V10_REL, text.replace(sentence, "")).errors


def test_pmo_v10_drops_the_v9_t9_sentence():
    """v9 的 T-9 舊句不得留在 pmo v10（同一衛生順序取代它）。"""
    assert T9_V9_SENTENCE in (REPO / PMO_V9_REL).read_text(encoding="utf-8")
    text = (REPO / PMO_V10_REL).read_text(encoding="utf-8")
    assert T9_V9_SENTENCE not in text, "pmo v10 還留著 v9 的 T-9 舊句"
    assert T9_OLD_FRAGMENT not in text, "pmo v10 還留著 v9 的 T-9 舊句的正文"


def _t9_item(text):
    """The one line of item 7 (T-9) in a harness file."""
    lines = [line for line in text.splitlines() if line.startswith("7. **衛生（T-9）**")]
    assert len(lines) == 1, "item 7 (T-9) must be exactly one line"
    return lines[0]


@pytest.mark.parametrize("rel", [PM_V10_REL, PMO_V10_REL])
def test_t9_steps_appear_once_each_and_in_order(rel):
    """T-9 的 ①～⑥ 在 item 7 裡各出現一次且依序；對調任兩步就紅（A.3 的順序是規矩）。"""
    item = _t9_item((REPO / rel).read_text(encoding="utf-8"))
    for marker in T9_STEP_MARKERS:
        assert item.count(marker) == 1, f"{marker} 應出現一次"
    positions = [item.index(marker) for marker in T9_STEP_MARKERS]
    assert positions == sorted(positions), "T-9 ①～⑥ 的順序不對"


@pytest.mark.parametrize("phrase", ["重開 PM", "PM 第一次寫回", "開 PM 帶", "和 PM 同一種"])
def test_pmo_v10_item7_says_the_role_not_pm(phrase):
    """pmo v10 的 T-9 句用「該角色」；PMO 自己也是一個角色，寫死「PM」會讓它讀成只對 PM。"""
    item = _t9_item((REPO / PMO_V10_REL).read_text(encoding="utf-8"))
    assert phrase not in item


def test_pmo_v9_is_not_bound_by_the_v10_sentences():
    """pmo v10 的新句只約束 pmo pm v10 起；v9 沒有它們時仍無錯。"""
    text = (REPO / PMO_V9_REL).read_text(encoding="utf-8")
    for sentence in PMO_V10_NEW_SENTENCES:
        assert sentence not in text, f"pmo v9 不該有 v10 的句子：「{sentence}」"
    assert not findings_for(PMO_V9_REL, text).errors


@pytest.mark.parametrize("old,new", [
    ("你不自己關自己，也不自己執行切換。", "你可以自己關自己。"),
    ("碰到真機、憑證、被擋的動作的規矩不變，不請別的 session 代做。",
     "碰到真機、憑證、被擋的動作的規矩不變，可以請別的 session 代做。"),
])
def test_pmo_v10_weakening_the_no_self_close_rule_is_flagged(old, new):
    text = (REPO / PMO_V10_REL).read_text(encoding="utf-8")
    assert old in text
    assert findings_for(PMO_V10_REL, text.replace(old, new, 1)).errors


@pytest.mark.parametrize("rel,old,new", [
    (PMO_V10_REL, "@v10", "@v9"), (PMO_V10_REL, "version: v10", "version: v9"),
])
def test_a_wrong_version_flag_on_pmo_v10_is_flagged(rel, old, new):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert findings_for(rel, text.replace(old, new, 1)).errors


@pytest.mark.parametrize("old,new", [
    ("你不自己關自己，也不自己執行切換。", "你可以自己關自己。"),
    ("碰到真機、憑證、被擋的動作的規矩不變，不請別的 session 代做。",
     "碰到真機、憑證、被擋的動作的規矩不變，可以請別的 session 代做。"),
])
def test_pmo_v9_weakening_the_no_self_close_rule_is_flagged(old, new):
    text = (REPO / PMO_V9_REL).read_text(encoding="utf-8")
    assert old in text
    assert findings_for(PMO_V9_REL, text.replace(old, new, 1)).errors


def test_pmo_v8_is_not_bound_by_the_v9_sentences():
    """pmo v9 的新句只約束 pmo pm v9 起；v8 沒有它們時仍無錯。"""
    text = (REPO / PMO_V8_REL).read_text(encoding="utf-8")
    for sentence in PMO_V9_NEW_SENTENCES:
        assert sentence not in text, f"pmo v8 不該有 v9 的句子：「{sentence}」"
    assert not findings_for(PMO_V8_REL, text).errors


@pytest.mark.parametrize("rel,old,new", [
    (PMO_V9_REL, "@v9", "@v8"), (PMO_V9_REL, "version: v9", "version: v8"),
])
def test_a_wrong_version_flag_on_pmo_v9_is_flagged(tmp_path, rel, old, new):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert findings_for(rel, text.replace(old, new, 1)).errors


@pytest.mark.parametrize("rel,old,new", [
    (PM_V7_REL, "@v7", "@v6"), (PM_V7_REL, "version: v7", "version: v6"),
    (PMO_V8_REL, "@v8", "@v7"), (PMO_V8_REL, "version: v8", "version: v7"),
])
def test_a_wrong_version_flag_on_the_newest_harness_is_flagged(tmp_path, rel, old, new):
    """#455：v7／v8 的 id 與 version 旗標要和檔名同一個版本（照 v6 的寫法）。"""
    text = (REPO / rel).read_text(encoding="utf-8")
    copy = tmp_path / Path(rel).name
    copy.write_text(text.replace(old, new, 1), encoding="utf-8")
    assert findings_for(rel, copy.read_text(encoding="utf-8")).errors


def test_pm_v7_is_not_bound_by_the_v8_sentences():
    """v8 的新句只約束 worker-team pm v8 起；v7 沒有它們時仍無錯。"""
    text = (REPO / PM_V7_REL).read_text(encoding="utf-8")
    for sentence in PM_V8_NEW_SENTENCES:
        assert sentence not in text, f"v7 不該有 v8 的句子：「{sentence}」"
    assert not findings_for(PM_V7_REL, text).errors


def test_pm_v8_has_matching_version_flags():
    text = (REPO / PM_V8_REL).read_text(encoding="utf-8")
    assert "id: atelier:worker-team-pm@v8\n" in text
    assert "version: v8\n" in text
    assert "# PM（v8）\n" in text
    assert not findings_for(PM_V8_REL, text).errors


def test_pm_v9_has_matching_version_flags():
    text = (REPO / PM_V9_REL).read_text(encoding="utf-8")
    assert "id: atelier:worker-team-pm@v9\n" in text
    assert "version: v9\n" in text
    assert "# PM（v9）\n" in text
    assert not findings_for(PM_V9_REL, text).errors


@pytest.mark.parametrize("sentence", PM_V9_NEW_SENTENCES)
def test_pm_v9_without_a_new_sentence_is_flagged(sentence):
    """每個 v9 新句刪掉就紅（負向測試）。"""
    text = (REPO / PM_V9_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(PM_V9_REL, text.replace(sentence, "", 1)).errors


@pytest.mark.parametrize("sentence", [s for s in PM_V8_KEY_SENTENCES if s != PM_V8_T8_SENTENCE])
def test_pm_v9_without_a_v8_sentence_is_flagged(sentence):
    """v9 必須保留 v8 的每一句（T-8 舊句除外，它被 v9 取代）；刪掉任一句就紅。"""
    text = (REPO / PM_V9_REL).read_text(encoding="utf-8")
    assert findings_for(PM_V9_REL, text.replace(sentence, "")).errors


def test_pm_v12_is_latest_and_has_matching_version_flags():
    text = (REPO / PM_V12_REL).read_text(encoding="utf-8")
    assert "id: atelier:worker-team-pm@v12\n" in text
    assert "version: v12\n" in text
    assert "# PM（v12）\n" in text
    assert not findings_for(PM_V12_REL, text).errors
    # v12 取代 v11（PM 裁定），但 v11 檔仍要在、內容不變。
    v11 = (REPO / PM_V11_REL).read_text(encoding="utf-8")
    assert "id: atelier:worker-team-pm@v11\n" in v11
    assert "version: v11\n" in v11
    assert "# PM（v11）\n" in v11
    assert not findings_for(PM_V11_REL, v11).errors


@pytest.mark.parametrize("sentence", PM_V10_KEY_SENTENCES)
def test_pm_v11_preserves_all_v10_key_sentences(sentence):
    text = (REPO / PM_V11_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(PM_V11_REL, text.replace(sentence, "")).errors


def test_pm_v10_has_matching_version_flags():
    text = (REPO / PM_V10_REL).read_text(encoding="utf-8")
    assert "id: atelier:worker-team-pm@v10\n" in text
    assert "version: v10\n" in text
    assert "# PM（v10）\n" in text
    assert not findings_for(PM_V10_REL, text).errors


@pytest.mark.parametrize("sentence", PM_V10_NEW_SENTENCES)
def test_pm_v10_without_a_new_sentence_is_flagged(sentence):
    """v10 的 T-9 衛生順序每一段刪掉或改掉就紅（負向測試）。"""
    text = (REPO / PM_V10_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(PM_V10_REL, text.replace(sentence, "", 1)).errors


@pytest.mark.parametrize("sentence", [s for s in PM_V9_KEY_SENTENCES if s != T9_OLD_FRAGMENT])
def test_pm_v10_without_a_v9_sentence_is_flagged(sentence):
    """v10 必須保留 v9 的每一句（T-9 舊句除外，它被 v10 取代）；刪掉任一句就紅。"""
    text = (REPO / PM_V10_REL).read_text(encoding="utf-8")
    assert findings_for(PM_V10_REL, text.replace(sentence, "")).errors


def test_pm_v10_drops_the_v9_t9_sentence():
    """v9 的 T-9 舊句不得留在 v10（PMO 2026-11-27 轉達本人決定的衛生順序取代它）。"""
    assert T9_V9_SENTENCE in (REPO / PM_V9_REL).read_text(encoding="utf-8")
    text = (REPO / PM_V10_REL).read_text(encoding="utf-8")
    assert T9_V9_SENTENCE not in text, "v10 還留著 v9 的 T-9 舊句"
    assert T9_OLD_FRAGMENT not in text, "v10 還留著 v9 的 T-9 舊句的正文"


def test_pm_v9_is_not_bound_by_the_v10_sentences():
    """v10 的新句只約束 worker-team pm v10 起；v9 沒有它們時仍無錯。"""
    text = (REPO / PM_V9_REL).read_text(encoding="utf-8")
    for sentence in PM_V10_NEW_SENTENCES:
        assert sentence not in text, f"v9 不該有 v10 的句子：「{sentence}」"
    assert not findings_for(PM_V9_REL, text).errors


def test_pm_v10_allowing_the_role_tag_on_the_fork_is_flagged():
    """T-9 ①：T 還沒驗，fork 時不能帶 `role:<PM 的 id>`；放寬成「帶」就紅。"""
    text = (REPO / PM_V10_REL).read_text(encoding="utf-8")
    old = "**不帶 `role:<PM 的 id>`**"
    assert old in text
    assert findings_for(PM_V10_REL, text.replace(old, "**帶 `role:<PM 的 id>`**", 1)).errors


@pytest.mark.parametrize("old,new", [
    ("你不能自己關自己，也不自己動 PM 層。", "你可以自己關自己。"),
    ("PM 不自己關自己、不請別的 session 代做。", "PM 可以請別的 session 代做。"),
])
def test_pm_v10_weakening_the_no_self_close_rule_is_flagged(old, new):
    text = (REPO / PM_V10_REL).read_text(encoding="utf-8")
    assert old in text
    assert findings_for(PM_V10_REL, text.replace(old, new, 1)).errors


@pytest.mark.parametrize("rel,old,new", [
    (PM_V10_REL, "@v10", "@v9"), (PM_V10_REL, "version: v10", "version: v9"),
])
def test_a_wrong_version_flag_on_pm_v10_is_flagged(rel, old, new):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert findings_for(rel, text.replace(old, new, 1)).errors


def test_pm_v9_drops_the_v8_t8_sentence():
    """v8 的 T-8 舊句不得留在 v9（PMO 11-22 21:47Z 決定的分工取代它）。"""
    text = (REPO / PM_V9_REL).read_text(encoding="utf-8")
    assert PM_V8_T8_SENTENCE not in text, "v9 還留著 v8 的 T-8 舊句"


def test_pm_v8_is_not_bound_by_the_v9_sentence():
    """v9 的新句只約束 worker-team pm v9 起；v8 沒有它時仍無錯。"""
    text = (REPO / PM_V8_REL).read_text(encoding="utf-8")
    for sentence in PM_V9_NEW_SENTENCES:
        assert sentence not in text, f"v8 不該有 v9 的句子：「{sentence}」"
    assert not findings_for(PM_V8_REL, text).errors


@pytest.mark.parametrize("old,new", [
    ("你不能自己關自己，也不自己動 PM 層。", "你可以自己關自己。"),
    ("PM 不自己關自己、不請別的 session 代做。", "PM 可以請別的 session 代做。"),
])
def test_pm_v9_weakening_the_no_self_close_rule_is_flagged(old, new):
    text = (REPO / PM_V9_REL).read_text(encoding="utf-8")
    assert old in text
    assert findings_for(PM_V9_REL, text.replace(old, new, 1)).errors


@pytest.mark.parametrize("rel,old,new", [
    (PM_V9_REL, "@v9", "@v8"), (PM_V9_REL, "version: v9", "version: v8"),
])
def test_a_wrong_version_flag_on_pm_v9_is_flagged(tmp_path, rel, old, new):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert findings_for(rel, text.replace(old, new, 1)).errors


@pytest.mark.parametrize("sentence", PM_V8_NEW_SENTENCES)
def test_pm_v8_without_a_new_sentence_is_flagged(sentence):
    """每個 v8 新句刪掉就紅（負向測試）。"""
    text = (REPO / PM_V8_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(PM_V8_REL, text.replace(sentence, "", 1)).errors


@pytest.mark.parametrize("sentence", PM_V7_KEY_SENTENCES)
def test_pm_v8_without_a_v7_sentence_is_flagged(sentence):
    """v8 必須保留 v7 的每一句；刪掉任一句就紅。"""
    text = (REPO / PM_V8_REL).read_text(encoding="utf-8")
    # some v7 key sentences occur twice (e.g. in `do` and `judge`): drop them all
    assert findings_for(PM_V8_REL, text.replace(sentence, "")).errors


@pytest.mark.parametrize("old,new", [
    ("你不能自己關自己，也不自己動 PM 層。", "你可以自己關自己。"),
    ("PM 不自己關自己、不請別的 session 代做。", "PM 可以請別的 session 代做。"),
])
def test_pm_v8_weakening_the_no_self_close_rule_is_flagged(old, new):
    text = (REPO / PM_V8_REL).read_text(encoding="utf-8")
    assert old in text
    assert findings_for(PM_V8_REL, text.replace(old, new, 1)).errors


@pytest.mark.parametrize("rel,old,new", [
    (PM_V8_REL, "@v8", "@v7"), (PM_V8_REL, "version: v8", "version: v7"),
])
def test_a_wrong_version_flag_on_pm_v8_is_flagged(tmp_path, rel, old, new):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert findings_for(rel, text.replace(old, new, 1)).errors


# --- 通用的版本包含檢查（#524）---------------------------------------------------
#
# A newer version of a harness must keep every content line of the older one, so
# deleting a non-key sentence by accident goes red (not only the key sentences of
# `PM_*_KEY_SENTENCES`). Added lines are always fine. A deliberate rewrite is listed
# in `REPLACED_SENTENCES` for that one pair of versions. The check is gated per
# `<team>/<role>` (`GATED_FROM`): the versions below the gate were rewritten before
# this check existed, and their published files are kept by the append-only check.

#: Frontmatter keys that differ between versions by design (identity, date,
#: title, description). Everything else in the frontmatter is content.
VERSION_BOOKKEEPING_KEYS = ("id:", "version:", "generated:", "description:", "title:")
VERSION_HEADING_RE = re.compile(r"^# .*（v\d+）$")


def content_lines(text: str) -> list[str]:
    """The stripped, non-empty content lines of one harness file.

    The `---` fences and the bookkeeping frontmatter keys are skipped, and so is
    the `# 標題（vN）` heading; every other line counts.
    """
    lines: list[str] = []
    in_front = False
    for i, raw in enumerate(text.split("\n")):
        s = raw.strip()
        if i == 0 and s == "---":
            in_front = True
            continue
        if in_front and s == "---":
            in_front = False
            continue
        if not s:
            continue
        if in_front and s.startswith(VERSION_BOOKKEEPING_KEYS):
            continue
        if VERSION_HEADING_RE.match(s):
            continue
        lines.append(s)
    return lines


def dropped_sentences(old: str, new: str, replaced: dict[str, str] | None = None) -> list[str]:
    """Content lines of the older version that the newer one no longer has.

    `replaced` is the deliberate rewrites of this one pair of versions (old line →
    reason). Only a line listed verbatim is allowed; nothing matches by prefix.
    """
    allowed = replaced or {}
    new_lines = set(content_lines(new))
    return [line for line in content_lines(old)
            if line not in new_lines and line not in allowed]


#: Deliberate rewrites, keyed by `(<team>/<role>, from, to)`. One entry per
#: replaced line, verbatim (as the older file writes it), with the reason. A pair
#: that is not listed gets no replacement at all.
REPLACED_SENTENCES: dict[tuple[str, int, int], dict[str, str]] = {
    ("worker-team/impl", 2, 3): {
        "4. 寫完只回覆報告路徑給 PM；不在訊息裡重貼整份報告。":
            "#434 D-1：v3 用「報告寫完…就一定發訊息給 PM」取代 v2 的這句",
    },
    ("worker-team/rev", 2, 3): {
        "4. 寫完只回覆報告路徑給 PM。":
            "#434 D-1：v3 用同一句取代 v2 的這句（impl、rev 共用）",
    },
    ("worker-team/impl", 3, 4): {
        "- " + UNDELIVERABLE_SENTENCE:
            "#724 第 1 條：送訊重試、留檔與最後一行的未送出註記併成一條，取代 v3 的「送不出就在第一行寫明、停下等 PM」（不並存）",
    },
    ("worker-team/rev", 3, 4): {
        "- " + UNDELIVERABLE_SENTENCE:
            "#724 第 1 條：送訊重試、留檔與最後一行的未送出註記併成一條，取代 v3 的「送不出就在第一行寫明、停下等 PM」（不並存）",
        "- 你**只讀不改**：不修程式、不改測試、不動 git；唯一可寫的檔案是 PM 指定的那份報告（改壞驗證用的副本與暫存除外，驗完刪掉）。":
            "#724 修正二第 1 條：可寫檔加上送不出訊息時的待補發檔（與 dont 那一行同步）",
        "- 不改程式、不改測試、不 commit、不 push、不 stash、不 switch／checkout；唯一可寫的檔是指定的報告。":
            "#724 修正二第 1 條：同上，改成「PM 指定的報告，以及送不出訊息時的待補發檔」",
    },
    ("worker-team/arch", 3, 4): {
        "- **審查什麼算做完**：每條發現有位置與證據；結論明確；沒驗到的寫「沒驗到」。":
            "#434 D-2：v4 在同一條末尾補「訊息已送出」",
    },
    ("worker-team/rev", 6, 7): {
        "- 可用技能（唯讀參考，專案指示與本 harness 優先）：ponytail（最小改動、答覆列出略過項與風險）、ponytail-review（審 diff：bug／安全／負載／缺測試）、ponytail-audit（全 repo 審查報告，不改檔）、ponytail-debt（彙整 shortcut: 註記）。需要時依技能名載入；不執行其 hooks，不使用 ponytail-task-to-pr。":
            "#864：ponytail-review 改為必做，原「需要時依技能名載入」句拆成技能清單與必做／其餘技能兩行",
    },
    ("worker-team/pm", 8, 9): {
        "8. **記錄（T-8）**：每次切換記 S、T、K-1p／K-1c／K-1r、探針結果、有沒有回退、停機時間。":
            "PMO 11-22 21:47Z 決定的 T-8 分工：PMO 記切換與交 twin-switches.jsonl，PM 只回報 K-1r 與 T-5 自評",
    },
    ("worker-team/pm", 9, 10): {
        T9_V9_SENTENCE:
            "PMO 2026-11-27 轉達本人決定的 T-9 衛生順序（依 439 附錄 A.3）取代 v9 的這一行",
    },
    ("pmo/pm", 9, 10): {
        T9_V9_SENTENCE:
            "PMO 2026-11-27 轉達本人決定的 T-9 衛生順序（依 439 附錄 A.3）取代 v9 的這一行（pmo 版的角色 id 寫法見 v10）",
    },
    ("pmo/pm", 10, 11): {
        '- **派工**：只有同時符合三件事才算——訊息在**派工 channel**、寄件者是秘書身分、內文是**固定樣板**。算派工的才建收件項目、機械 ack、之後排工單；其他 channel 的樣板一律不建單。': "#662：依 MyPMO PR #620 改寫叫人與派工的句子",
        '- **叫人**：收件人或提及點到 PMO 的訊息才算叫人（廣播不算）。派工 channel 以外的訊息一律是叫人；派工 channel 內第一行不是樣板開頭的提問（例如「進度如何？」）也是叫人。樣板開頭有了卻壞掉的，才是不合規的派工。': "#662：依 MyPMO PR #620 改寫叫人與派工的句子",
    },
    ("worker-team/pm", 14, 15): {
        '1. **觸發**：你的某個 request 的 K-1（input＋cached＋cache_write，來自 `/costs`）超過 N（預設 20 萬）時，在安全點（沒有進行中的長指令、交接檔剛更新）向 PMO 提出孿生壓縮；手動提出，不做自動排程。':
            "#3452：本人 2026-12-28「上限到就切 沒必要限次數」",
        '4. **事前探針「錯」就不切換**；任一步不符就停下、不重試、回報 PMO。同一角色一天最多 2 次。':
            "#3452：本人 2026-12-28「上限到就切 沒必要限次數」",
        '- **什麼時候提出孿生壓縮、什麼時候不切**：K-1 超過 N 且在安全點才向 PMO 提出；探針「錯」、正在跑長指令、同一角色一天已 2 次，都不切，停下回報。':
            "#3452：本人 2026-12-28「上限到就切 沒必要限次數」",
    },
    ("pmo/pm", 11, 12): {
        '5. **事前探針「錯」就不切換**；任一步不符就停下、不重試、回報本人。同一角色一天最多 2 次。':
            "#3452：本人 2026-12-28「上限到就切 沒必要限次數」",
        '- **什麼時候提出壓縮、什麼時候不切**：K-1 超過 N 且在安全點才提出；探針「錯」、正在跑長指令、同一角色一天已 2 次，都不切，停下回報。':
            "#3452：本人 2026-12-28「上限到就切 沒必要限次數」",
    },
}

REPLACED_SENTENCES[('worker-team/pm', 16, 17)] = {'- 組織：本人 ←→ PMO（只有一個）←→ 各 repo 的 PM（repo PM；PMO 開來做指定工單的 team PM 也在這一層）與各專案的架構師（與 PM 同級，每個專案一位，常駐）←→ 隊員（審查、實作、測試）。**本人只跟 PMO 說話**；要本人決定的事交給 PMO 整理（例外見 `judge`）。': '#1081：就地壓縮與交接規則', '- **孿生壓縮重開後的第一件事是 T-5 自評並回報**：讀交接檔與頻道，答出目前的單、做到哪、最近兩個決定與理由，回報 PMO「已恢復」（見 `do`「長對話壓縮（孿生）」）。': '#1081：就地壓縮與交接規則', '- 工作檔（brief、報告、模型紀錄、佇列）放在**會留下來、不進版控**的地方（**不放 `/tmp`**：會被系統清掉）；具體位置照專案或環境的說明。跨天的結論當天寫進工單，不要只留在對話裡。': '#1081：就地壓縮與交接規則', '- 實作、審查、修正、確認，派給不同的人；架構師不兼任實作，設計過的單，實作一律派給別人；一個隊員一次只做一件事。**PM 不開自己的 subagent**：審查、查資料、跑測試都派給隊員。架構師是專案的常駐席位，不是 subagent，PM 不用 subagent 代替它。隊員做完就收掉；**收之前確認它沒有長時間的指令還在跑**（見 `do`「收尾」）。': '#1081：就地壓縮與交接規則', '4. 照輪換表挑模型、確認供應商（同名模型可能有好幾個來源），記下作者模型。開隊員一律帶 `remember:false`（要接續同一位舊隊員的對話才省略）；長期角色（PM／架構師）照預設。': '#1081：就地壓縮與交接規則', '5. 給隊員的 brief 必寫「報告寫完（做完、卡住或要決定）一定發訊息給 PM」，指示不寫在聊天裡。給隊員的訊息只說：「照 <brief 的絕對路徑> 做；報告寫完一定發訊息回報報告路徑。」換新工作前先清掉它的舊脈絡。': '#1081：就地壓縮與交接規則', '6. 閒著的隊員接不衝突的工作（確認、預跑、核對）；要插播先打斷再送，不要對忙碌的隊員重派。': '#1081：就地壓縮與交接規則', '### 長對話壓縮（孿生）': '#1081：就地壓縮與交接規則', '本人 2026-11-22 決定：孿生壓縮是固定機制，不是每次單次授權的例外。PMO 與拋棄式操作員做切換，你只提出並做前後；**你不能自己關自己，也不自己動 PM 層。**': '#1081：就地壓縮與交接規則', '1. **觸發**：你的某個 request 的 K-1（input＋cached＋cache_write，來自 `/costs`）超過 N（預設 20 萬）時，在安全點（沒有進行中的長指令、交接檔剛更新）向 PMO 提出孿生壓縮；到硬上限由環境自動切換；自動沒動時才手動提出。': '#1081：就地壓縮與交接規則', '2. **你的前半**：更新交接檔最新一節，回 PMO「交接已更新、已暫停」，之後不接新單、不再派工，直到切換完成。': '#1081：就地壓縮與交接規則', '3. **PMO 與操作員做**：操作員從你的 session S fork 出 T，在 T 上送 `/compact 保留：目前的單、決定與理由、未決、下一步；交接檔路徑是 …` 並送探針；PMO 關舊 PM，用 `session: T` 重開。': '#1081：就地壓縮與交接規則', '4. **事前探針「錯」就不切換**；任一步不符就停下、不重試、回報 PMO。不限每天次數；24 小時內中止滿 3 次，或切換後用量仍在硬上限以上，就停下回報 PMO。': '#1081：就地壓縮與交接規則', '5. **你的後半（重開後）**：讀交接檔與頻道，做 T-5 自評（目前的單、做到哪、最近兩個決定與理由），回報 PMO「已恢復」與自評，並從 `/costs` 取你第一個 request 的 K-1r 一起回報。': '#1081：就地壓縮與交接規則', '6. **退回**：切換後 T-5「錯」，或 24 小時內被糾正／退回的次數超過基準＋1，就由 PMO 明指舊 session S 重開、暫停、回報；S 永遠不刪。': '#1081：就地壓縮與交接規則', "7. **衛生（T-9）**（PMO 2026-11-27 轉達本人的決定，依 `439-role-session-recall.md` 附錄 A.3）：這是 PMO 與操作員的操作順序（你不自己做，只在前後；你要知道它才能核對）：全程明指 session，tag 照這個順序處理：① 從 S fork 出 T 時用 `--agent <PM 的種類>` 與 `--header` 重寫 tags，**不帶 `role:<PM 的 id>`**（T 還沒驗，不能是召回的最新列）；② 操作員要和 PM 同一種 agent；它 `/compact` 之後、操作員 `exited` 之後，一次 `edit` 把 T 的 `role:<操作員的 id>`（有的話）拿掉、加上 `twin:<S 的 ULID>`；③ 探針的 fork 用 `--header 'tags=[twin-probe:<T 的 ULID>]'`，探針結束後刪；④ 探針判「對」、探針的 fork 刪掉之後，才對 T 加 `role:<PM 的 id>`，判「錯」就不加、不切換；⑤ 重開 PM 用 `session: T`，核對回應的 `session` 是 T，PM 第一次寫回後確認 `role:` 搜尋的第一列是 T；⑥ 回退照順序：Close SOP 等到 `exited` → 摘掉 T 的 `role:<PM 的 id>` → 開 PM 帶 `session: S`（同種類）；回退一律明指 `session`，不調 `updated_at`；S 永遠不刪，切換後的 T 不刪（等本人看過結果）。": '#1081：就地壓縮與交接規則', '8. **記錄（T-8）**：由 PMO（與操作員）記每次切換的 S、T、K-1p、K-1c、探針結果、切換與停機時刻、有無回退，並負責交 `twin-switches.jsonl`；你只回報 K-1r（從 `/costs` 取你重開後第一個 request）與 T-5 自評；成本部門從 `/costs` 與 PMO 的記錄彙整。': '#1081：就地壓縮與交接規則', '9. **授權**：同一 harness 版本的 PM 第一次之後不必再單次授權；碰到真機、憑證、被擋的動作的規矩不變，PM 不自己關自己、不請別的 session 代做。': '#1081：就地壓縮與交接規則', '- 少發訊息：收到、進度中、照做這類不發；一件事做完發一則；不急的不叫醒。': '#1081：就地壓縮與交接規則', '- **什麼時候提出孿生壓縮、什麼時候不切**：K-1 超過 N 且在安全點才向 PMO 提出；探針「錯」、正在跑長指令、24 小時內中止滿 3 次、切換後用量仍在硬上限以上，都不切，停下回報。': '#1081：就地壓縮與交接規則'}
REPLACED_SENTENCES[('pmo/pm', 13, 14)] = {'- 組織：本人 ←→ PMO（只有一個）←→ 各 repo 的 PM 與各專案的架構師（同級）←→ 隊員。**本人只跟 PMO 說話**；各 PM 與隊員不直接問本人。': '#1081：就地壓縮與交接規則', '- **孿生壓縮重開後的第一件事是 T-5 自評並回報**（見 `do`「長對話壓縮（孿生）」）。': '#1081：就地壓縮與交接規則', '- 回報格式（給本人與各 PM）：（環境規定的標頭之後）**第一行先講結論**（做完／卡住／要決定）；一則訊息一件事；做完發一則；收到、進度中不發。': '#1081：就地壓縮與交接規則', '- 開隊員一律帶 `remember:false`（要接續同一位舊隊員的對話才省略）；長期角色（PM／架構師）照預設。': '#1081：就地壓縮與交接規則', '3. 拆成工單，派給對應的 PM：附**範圍、驗收、規矩**；跨 repo 的依存與搬移由相關 PM 直談；談不攏交你裁；你不替架構師定介面。': '#1081：就地壓縮與交接規則', '4. 只在狀態變化時處理（停太久、被擋、額度用完）。PM 的事項停住超過相稱的門檻（等 CI、等隊員比平常久），就戳那個 PM：問它在等什麼、叫醒還在不在。該有事在跑，單上沒寫在等什麼、靠哪個叫醒回來看，就當它停住；戳一次就好，戳完替自己排一個叫醒回頭再查。回頭仍停住才再處理（再戳、改派或回報本人）。專案架構師停住時，必要時戳它推進；架構師的設計細節交給它自己管（PMO 不替它定介面）；PM 隊員的細節交給 PM 管。': '#1081：就地壓縮與交接規則', '- 跨天的結論當天寫進工單或交接檔，不要只留在對話裡。': '#1081：就地壓縮與交接規則', '### 長對話壓縮（孿生）': '#1081：就地壓縮與交接規則', '本人 2026-11-22 決定：孿生壓縮是固定機制，不是每次單次授權的例外。PMO 也有同樣的長對話成本，規則與 worker-team PM 相同。**你不自己關自己，也不自己執行切換。**': '#1081：就地壓縮與交接規則', '1. **觸發**：你的某個 request 的 K-1（input＋cached＋cache_write，來自 `/costs`）超過 N（預設 20 萬）時，在安全點（沒有進行中的長指令、交接檔與決定檔剛更新、沒有寫到一半的派工）提出。': '#1081：就地壓縮與交接規則', '2. **操作員與執行者**：操作員（從你的 session S fork 出 T，在 T 上送 `/compact 保留：目前的單、決定與理由、未決、下一步；交接檔路徑是 …` 並送探針）由巡檢隊員或拋棄式 agent 擔任，不是你自己的 session；切換（關舊 PMO、用 `session: T` 重開）由環境提供的定時叫醒或無人值守腳本執行。': '#1081：就地壓縮與交接規則', '3. **你的前半**：更新交接檔最新一節（含在途的派工、各 PM 的待辦、已排的叫醒），在派工 channel 或交接檔寫「交接已更新、已暫停」；之後不接新單、不派新工，直到切換完成。': '#1081：就地壓縮與交接規則', '4. **你的後半（重開後）**：先讀交接檔與頻道；照「開機」把缺的叫醒補排（已有的不重複排）；做 T-5 自評（目前的單、做到哪、最近兩個決定與理由）；回報「已恢復」與自評，並從 `/costs` 取你重開後第一個 request 的 K-1r。': '#1081：就地壓縮與交接規則', '5. **事前探針「錯」就不切換**；任一步不符就停下、不重試、回報本人。不限每天次數；24 小時內中止滿 3 次，或切換後用量仍在硬上限以上，就停下回報本人。': '#1081：就地壓縮與交接規則', '6. **退回**：切換後 T-5「錯」，或 24 小時內被本人糾正／退回的次數超過基準＋1，就由執行者明指舊 session S 重開、暫停、回報本人；S 永遠不刪。': '#1081：就地壓縮與交接規則', "7. **衛生（T-9）**（PMO 2026-11-27 轉達本人的決定，依 `439-role-session-recall.md` 附錄 A.3）：這是操作員與執行者的操作順序（你不自己做）：全程明指 session，tag 照這個順序處理：① 從 S fork 出 T 時用 `--agent <該角色的種類>` 與 `--header` 重寫 tags，**不帶 `role:<該角色的 id>`**（T 還沒驗，不能是召回的最新列）；② 操作員要和該角色同一種 agent；它 `/compact` 之後、操作員 `exited` 之後，一次 `edit` 把 T 的 `role:<操作員的 id>`（有的話）拿掉、加上 `twin:<S 的 ULID>`；③ 探針的 fork 用 `--header 'tags=[twin-probe:<T 的 ULID>]'`，探針結束後刪；④ 探針判「對」、探針的 fork 刪掉之後，才對 T 加 `role:<該角色的 id>`，判「錯」就不加、不切換；⑤ 該角色重開用 `session: T`，核對回應的 `session` 是 T，該角色第一次寫回後確認 `role:` 搜尋的第一列是 T；⑥ 回退照順序：Close SOP 等到 `exited` → 摘掉 T 的 `role:<該角色的 id>` → 開該角色帶 `session: S`（同種類）；回退一律明指 `session`，不調 `updated_at`；S 永遠不刪，切換後的 T 不刪（等本人看過結果）。": '#1081：就地壓縮與交接規則', '8. **記錄（T-8）**：由操作員與執行者記每次切換的 S、T、K-1p、K-1c、探針結果、切換與停機時刻、有無回退，並交 `twin-switches.jsonl`；你只回報 K-1r 與 T-5 自評。': '#1081：就地壓縮與交接規則', '9. **授權與界線**：同一 harness 版本的 PMO 第一次之後不必再單次授權；碰到真機、憑證、被擋的動作的規矩不變，不請別的 session 代做。': '#1081：就地壓縮與交接規則', '- **什麼時候提出壓縮、什麼時候不切**：K-1 超過 N 且在安全點才提出；探針「錯」、正在跑長指令、24 小時內中止滿 3 次、切換後用量仍在硬上限以上，都不切，停下回報。': '#1081：就地壓縮與交接規則'}

#: The version gate per `<team>/<role>`: a pair (vN, vN+1) is checked only when
#: N+1 is at least this number. Each entry says why it starts there (PM ruling on
#: #524, option b: history before the check is not whitelisted line by line).
#:
#: Unguarded on purpose - these pairs drop content lines and were rewritten before
#: this check existed (15 pairs, 120 lines in all):
#:   worker-team/pm    v0→v1 (48 dropped), v1→v2 (7), v2→v3 (12), v4→v5 (10),
#:                     v5→v6 (3), v6→v7 (2)
#:   pmo/pm            v1→v2 (9), v2→v3 (1), v3→v4 (8), v4→v5 (1), v5→v6 (4),
#:                     v6→v7 (5)
#:   life-team/pm      v1→v2 (6), v2→v3 (1)
#:   worker-team/arch  v1→v2 (3)
#: Below-gate pairs that drop no line (e.g. pm v3→v4, arch v2→v3, impl v1→v2,
#: rev v1→v2) are not checked either.
GATED_FROM: dict[str, int] = {
    # v7→v8 is the first pair checked; v7→v8 drops no line.
    "worker-team/pm": 8,
    "pmo/pm": 8,
    # v2→v3 is checked; its one replacement is in REPLACED_SENTENCES.
    "worker-team/impl": 3,
    "worker-team/rev": 3,
    # v3→v4 is checked; its one replacement is in REPLACED_SENTENCES.
    "worker-team/arch": 4,
    # no v4 on the tree yet, so no real pair is checked; the gate is ready for it.
    "life-team/pm": 4,
}
#: A `<team>/<role>` not in the table (a new role, or one first seen later) is
#: gated from its second version: the pair (v1, v2) is checked.
DEFAULT_GATE = 2


def gate_for(team_role: str) -> int:
    return GATED_FROM.get(team_role, DEFAULT_GATE)


def _replacements_for(rel: str) -> dict[str, str]:
    """The listed rewrites for the pair that ends at the file `rel` (`v<N>.md`)."""
    team, role, new = parse_path(rel)
    return REPLACED_SENTENCES.get((f"{team}/{role}", new - 1, new), {})


def _older(rel: str) -> str:
    team, role, new = parse_path(rel)
    return f"atelier/{team}/{role}/v{new - 1}.md"


def is_gated(newer_rel: str) -> bool:
    team, role, n = parse_path(newer_rel)
    return n >= gate_for(f"{team}/{role}")


def pair_violations(newer_rel: str, old: str, new: str) -> list[str] | None:
    """None when the pair is below its gate (not checked); else the dropped lines."""
    if not is_gated(newer_rel):
        return None
    if newer_rel == PM_V11_REL:
        # #580: numbered steps were reordered and new rules added to existing
        # steps; keep checking the complete old text, allowing only renumbering
        # and the explicitly ruled wording change for the test result.
        def unnumber(line: str) -> str:
            return re.sub(r"^\d+\. ", "", line)

        new_lines = [unnumber(line) for line in content_lines(new)]
        missing = []
        for line in content_lines(old):
            expected = unnumber(line).replace('隊員說「全綠」之後', '隊員說「指定測試綠」之後')
            if not any(expected in candidate for candidate in new_lines):
                missing.append(line)
        return missing
    if newer_rel in _CHANGES_BY_REL:
        # #1071: a dropped line is allowed only if a listed change explains it
        # (it contains that change's `before`). The diff test pins the whole body.
        befores = [b for b, _ in _CHANGES_BY_REL[newer_rel]]
        new_lines = set(content_lines(new))
        explained = {line: "derived from *_CHANGES" for line in content_lines(old)
                     if line not in new_lines and any(b in line for b in befores)}
        return dropped_sentences(old, new, explained)
    return dropped_sentences(old, new, _replacements_for(newer_rel))


def _adjacent_pairs() -> list[tuple[str, str]]:
    """(older, newer) repo-relative paths of every connected pair on the tree."""
    files: dict[tuple[str, str], dict[int, str]] = {}
    for path in _harness_paths():
        rel = path.relative_to(REPO).as_posix()
        team, role, n = parse_path(rel)
        files.setdefault((team, role), {})[n] = rel
    return sorted((versions[n - 1], versions[n])
                  for versions in files.values()
                  for n in versions if n - 1 in versions)


REAL_PAIRS = _adjacent_pairs()
GATED_REAL_PAIRS = [(o, n) for o, n in REAL_PAIRS if is_gated(n)]
UNGATED_REAL_PAIRS = [(o, n) for o, n in REAL_PAIRS if not is_gated(n)]


def test_the_gated_real_pairs_include_the_known_ones():
    newer = {n for _, n in GATED_REAL_PAIRS}
    assert {PM_V9_REL, PM_V10_REL, PMO_V8_REL, PMO_V10_REL, IMPL_V3_REL, REV_V3_REL, ARCH_V4_REL,
            ARCH_V5_REL, REV_V7_REL, IMPL_V4_REL, REV_V4_REL, IMPL_V5_REL, REV_V5_REL,
            PM_V13_REL, IMPL_V6_REL, REV_V6_REL,
            PM_V14_REL, IMPL_V7_REL, PM_V15_REL, PMO_V12_REL, LIFE_PM_V4_REL} <= newer


@pytest.mark.parametrize("older,newer", GATED_REAL_PAIRS)
def test_a_gated_real_pair_keeps_every_older_content_line(older, newer):
    """真實檔：基準以上的每一對相鄰版本，下一版不掉前一版的內容行（白名單除外）。"""
    old = (REPO / older).read_text(encoding="utf-8")
    new = (REPO / newer).read_text(encoding="utf-8")
    assert pair_violations(newer, old, new) == []


@pytest.mark.parametrize("older,newer", UNGATED_REAL_PAIRS)
def test_an_ungated_real_pair_is_not_checked(older, newer):
    """基準以下的組合不檢查（PM 裁定 (b)）；它們有的會掉行，所以要排除。"""
    old = (REPO / older).read_text(encoding="utf-8")
    new = (REPO / newer).read_text(encoding="utf-8")
    assert pair_violations(newer, old, new) is None


@pytest.mark.parametrize("rel", [IMPL_V3_REL, REV_V3_REL, IMPL_V4_REL, REV_V4_REL, ARCH_V4_REL, REV_V7_REL, PM_V10_REL, PMO_V10_REL, PMO_V11_REL, PM_V15_REL, PMO_V12_REL])
def test_a_listed_replacement_needs_its_own_pair(rel):
    """白名單精準到版本組：拿掉白名單，那一對版本就紅（替換句確實被用到）。"""
    old = (REPO / _older(rel)).read_text(encoding="utf-8")
    new = (REPO / rel).read_text(encoding="utf-8")
    assert _replacements_for(rel), rel
    assert dropped_sentences(old, new) != []


def test_a_deleted_non_key_sentence_of_v7_is_flagged_in_v8():
    """負向 (a)：v8 刪掉 v7 的一個非關鍵句（真實檔）→ 回報掉句。"""
    sentence = "- CI 紅了不沉默重跑，先講原因。"
    old = (REPO / PM_V7_REL).read_text(encoding="utf-8")
    new = (REPO / PM_V8_REL).read_text(encoding="utf-8")
    assert sentence in old and sentence in new
    assert pair_violations(PM_V8_REL, old, new.replace(sentence + "\n", "", 1)) == [sentence]


def test_a_deleted_key_sentence_of_v7_is_flagged_in_v8():
    """負向 (b)：v8 刪掉 v7 的一個關鍵句（真實檔）→ 同樣回報掉句。"""
    sentence = "不是權限"   # PM_KEY_SENTENCES: written in v7 and still in v8
    old = (REPO / PM_V7_REL).read_text(encoding="utf-8")
    new = (REPO / PM_V8_REL).read_text(encoding="utf-8")
    assert sentence in old and sentence in new
    dropped = pair_violations(PM_V8_REL, old, new.replace(sentence, "", 1))
    assert dropped and any(sentence in line for line in dropped)


def test_an_added_sentence_is_not_a_violation():
    """負向 (c)：只加新句、不刪舊句 → 不違規。"""
    old = "a 句\nb 句\n"
    assert dropped_sentences(old, old + "c 新句\n") == []


def test_a_listed_replacement_is_not_a_violation():
    """負向 (d)：白名單內的替換句 → 不違規。"""
    old = "a 句\nb 句\n"
    new = "a 句\nb 改寫\n"
    assert dropped_sentences(old, new) == ["b 句"]
    assert dropped_sentences(old, new, {"b 句": "測試用的替換"}) == []


def test_an_unlisted_replacement_is_a_violation():
    """負向 (e)：白名單外的替換 → 違規；白名單精準到句，不是到組。"""
    old = "a 句\nb 句\n"
    new = "a 句\nb 改寫\n"
    assert dropped_sentences(old, new, {"別的句": "不相關"}) == ["b 句"]


def test_the_gate_starts_at_the_listed_version():
    """記憶體案例：pm 基準是 v8 → v7→v8 查，v6→v7 不查。"""
    old, new = "a\nb\n", "a\n"
    assert pair_violations("atelier/worker-team/pm/v8.md", old, new) == ["b"]
    assert pair_violations("atelier/worker-team/pm/v7.md", old, new) is None


def test_a_later_version_of_a_listed_role_is_gated_automatically():
    """記憶體案例：pm v9 不用改測試，v8→v9 自動納入。"""
    assert pair_violations("atelier/worker-team/pm/v9.md", "a\nb\n", "a\n") == ["b"]


def test_a_new_role_not_in_the_table_is_gated_from_its_second_version():
    """記憶體案例：樹上沒有、表裡也沒有的 role：第二版（v1→v2）起守，v1 不守。"""
    assert "mac/pm" not in GATED_FROM
    old, new = "a\nb\n", "a\n"
    assert pair_violations("atelier/mac/pm/v2.md", old, new) == ["b"]
    assert pair_violations("atelier/mac/pm/v1.md", old, new) is None


@pytest.mark.parametrize("sentence", PM_V12_NEW_SENTENCES)
def test_pm_v12_without_a_new_sentence_is_flagged(sentence):
    text = (REPO / PM_V12_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(PM_V12_REL, text.replace(sentence, "", 1)).errors


# --- pm v13／impl v6／rev v6：data=real 預設與「先看 input 與 brief」（#762） -----


def test_pm_v13_is_latest_and_has_matching_version_flags():
    text = (REPO / PM_V13_REL).read_text(encoding="utf-8")
    assert "id: atelier:worker-team-pm@v13\n" in text
    assert "version: v13\n" in text
    assert "# PM（v13）\n" in text
    assert not findings_for(PM_V13_REL, text).errors


@pytest.mark.parametrize("sentence", PM_V13_NEW_SENTENCES)
def test_pm_v13_without_a_new_sentence_is_flagged(sentence):
    text = (REPO / PM_V13_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(PM_V13_REL, text.replace(sentence, "", 1)).errors


def test_pm_v13_data_real_line_sits_in_the_dispatch_step_and_v12_is_untouched():
    """#762：新行在「派工」節（監看之前）；v12 沒有這一行，也不被追溯要求。"""
    text = (REPO / PM_V13_REL).read_text(encoding="utf-8")
    sentence = PM_V13_NEW_SENTENCES[0]
    assert text.count(sentence) == 1
    assert text.index("\n### 派工\n") < text.index(sentence) < text.index("\n### 監看\n")
    v12 = (REPO / PM_V12_REL).read_text(encoding="utf-8")
    assert sentence not in v12
    assert not findings_for(PM_V12_REL, v12).errors


@pytest.mark.parametrize("rel", (IMPL_V6_REL, REV_V6_REL), ids=("impl-v6", "rev-v6"))
def test_v6_renders_every_key_sentence_and_keeps_the_v5_skills(rel):
    body = _body(split_sections((REPO / rel).read_text(encoding="utf-8")))
    missing = [s for s in (IMPL_V6_KEY_SENTENCES if "impl" in rel else REV_V6_KEY_SENTENCES)
               if s not in body]
    assert not missing, f"{rel} 渲染後缺：{missing}"


@pytest.mark.parametrize("rel", (IMPL_V6_REL, REV_V6_REL), ids=("impl-v6", "rev-v6"))
def test_v6_without_the_input_first_sentence_is_flagged(rel, tmp_path):
    for sentence in IMPL_V6_NEW_SENTENCES:
        found = findings_for(rel, _tmp_copy_without(tmp_path, rel, sentence))
        assert any(sentence in error for error in found.errors), found.errors


@pytest.mark.parametrize("rel", (IMPL_V6_REL, REV_V6_REL), ids=("impl-v6", "rev-v6"))
def test_v6_has_matching_version_flags(rel):
    role = "impl" if rel == IMPL_V6_REL else "rev"
    text = (REPO / rel).read_text(encoding="utf-8")
    assert f"id: atelier:worker-team-{role}@v6\n" in text
    assert "version: v6\n" in text
    assert "（v6）\n" in text.split("\n## ", 1)[0]
    assert not findings_for(rel, text).errors


@pytest.mark.parametrize("rel", (IMPL_V5_REL, REV_V5_REL), ids=("impl-v5", "rev-v5"))
def test_v5_is_not_bound_by_the_v6_sentences(rel):
    text = (REPO / rel).read_text(encoding="utf-8")
    for sentence in IMPL_V6_NEW_SENTENCES:
        assert sentence not in text, f"{rel} 不該有 v6 的句子：「{sentence}」"
    assert not findings_for(rel, text).errors


# --- arch v5／rev v7：最小做法的階梯與精簡審查（#864） ---------------------------


def _latest(role: str) -> str:
    paths = list((HARNESS_ROOT / f"worker-team/{role}").glob("v*.md"))
    return max(paths, key=lambda p: int(p.stem[1:])).name


@pytest.mark.parametrize("rel,role,n", ((REV_V7_REL, "rev", 7),))
def test_rev_v7_is_latest_and_has_matching_version_flags(rel, role, n):
    assert _latest(role) == f"v{n}.md"
    text = (REPO / rel).read_text(encoding="utf-8")
    assert f"id: atelier:worker-team-{role}@v{n}\n" in text
    assert f"version: v{n}\n" in text
    assert f"（v{n}）\n" in text.split("\n## ", 1)[0]
    assert not findings_for(rel, text).errors


@pytest.mark.parametrize("sentence", ARCH_V5_NEW_SENTENCES)
def test_arch_v5_without_a_new_sentence_is_flagged(sentence):
    text = (REPO / ARCH_V5_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(ARCH_V5_REL, text.replace(sentence, "", 1)).errors


@pytest.mark.parametrize("sentence", REV_V7_NEW_SENTENCES)
def test_rev_v7_without_a_new_sentence_is_flagged(sentence):
    text = (REPO / REV_V7_REL).read_text(encoding="utf-8")
    assert sentence in text
    assert findings_for(REV_V7_REL, text.replace(sentence, "", 1)).errors


def test_arch_v4_and_rev_v6_are_not_bound_by_the_new_sentences():
    arch = (REPO / ARCH_V4_REL).read_text(encoding="utf-8")
    rev = (REPO / REV_V6_REL).read_text(encoding="utf-8")
    assert all(s not in arch for s in ARCH_V5_NEW_SENTENCES)
    assert all(s not in rev for s in REV_V7_NEW_SENTENCES)
    assert not findings_for(ARCH_V4_REL, arch).errors
    assert not findings_for(REV_V6_REL, rev).errors


# --- pm v14／impl v7：本人核准計畫的操作員步驟例外（待決 190＝A） ----------------


@pytest.mark.parametrize("older,rel,sentence", (
    (PM_V13_REL, PM_V14_REL, PM_V14_NEW_SENTENCES[0]),
    (IMPL_V6_REL, IMPL_V7_REL, IMPL_V7_NEW_SENTENCES[0]),
), ids=("pm-v14", "impl-v7"))
def test_operator_step_exception_is_the_only_body_change(older, rel, sentence):
    """舊版沒有例外；新版本文拿掉這一句、版號換回去後，與舊版逐字相同。"""
    old = (REPO / older).read_text(encoding="utf-8")
    new = (REPO / rel).read_text(encoding="utf-8")
    assert sentence not in old and new.count(sentence) == 1
    assert not findings_for(rel, new).errors
    assert findings_for(rel, new.replace(sentence, "", 1)).errors
    old_v, new_v = Path(older).stem, Path(rel).stem
    old_body = old.split("\n---\n", 1)[1]
    line = next(l for l in new.split("\n") if sentence in l)
    assert line.lstrip() == f"- {sentence}"
    new_body = new.split("\n---\n", 1)[1].replace(line + "\n", "", 1)
    assert new_body.replace(f"（{new_v}）", f"（{old_v}）") == old_body


# --- pm v15／pmo v12：上限到就切、不限每天次數（MyLinuxPool#3452） ----------------


@pytest.mark.parametrize("older,rel,changes", (
    (PM_V14_REL, PM_V15_REL, (
        ("手動提出，不做自動排程。", "到硬上限由環境自動切換；自動沒動時才手動提出。"),
        ("同一角色一天最多 2 次。",
         "不限每天次數；24 小時內中止滿 3 次，或切換後用量仍在硬上限以上，就停下回報 PMO。"),
        ("同一角色一天已 2 次，都不切", "24 小時內中止滿 3 次、切換後用量仍在硬上限以上，都不切"),
    )),
    (PMO_V11_REL, PMO_V12_REL, (
        ("同一角色一天最多 2 次。",
         "不限每天次數；24 小時內中止滿 3 次，或切換後用量仍在硬上限以上，就停下回報本人。"),
        ("同一角色一天已 2 次，都不切", "24 小時內中止滿 3 次、切換後用量仍在硬上限以上，都不切"),
    )),
), ids=("pm-v15", "pmo-v12"))
def test_no_daily_cap_is_the_only_body_change(older, rel, changes):
    """舊版本文套上這幾處換句、版號換掉後，與新版逐字相同。"""
    old = (REPO / older).read_text(encoding="utf-8").split("\n---\n", 1)[1]
    new = (REPO / rel).read_text(encoding="utf-8")
    assert not findings_for(rel, new).errors
    for before, after in changes:
        assert old.count(before) == 1
        old = old.replace(before, after)
    old = old.replace(f"（{Path(older).stem}）", f"（{Path(rel).stem}）", 1)
    assert new.split("\n---\n", 1)[1] == old


# --- pm v16／pmo v13／arch v6：改的只有上面那幾句（#1071） ----------------------------


@pytest.mark.parametrize("rel,role,n", ((ARCH_V6_REL, "arch", 6),))
def test_arch_v6_is_latest_and_has_matching_version_flags(rel, role, n):
    assert _latest(role) == f"v{n}.md"
    text = (REPO / rel).read_text(encoding="utf-8")
    assert f"id: atelier:worker-team-{role}@v{n}\n" in text
    assert f"version: v{n}\n" in text
    assert f"（v{n}）\n" in text.split("\n## ", 1)[0]
    assert not findings_for(rel, text).errors


_CHANGES_BY_REL = {PM_V16_REL: PM_V16_CHANGES, PMO_V13_REL: PMO_V13_CHANGES,
                   ARCH_V6_REL: ARCH_V6_CHANGES, LIFE_PM_V4_REL: LIFE_PM_V4_CHANGES}

_THREE_VERSIONS = (
    (PM_V15_REL, PM_V16_REL, PM_V16_CHANGES),
    (PMO_V12_REL, PMO_V13_REL, PMO_V13_CHANGES),
    (ARCH_V5_REL, ARCH_V6_REL, ARCH_V6_CHANGES),
    (LIFE_PM_V3_REL, LIFE_PM_V4_REL, LIFE_PM_V4_CHANGES),
)
_THREE_IDS = ("pm-v16", "pmo-v13", "arch-v6", "life-pm-v4")


@pytest.mark.parametrize("older,rel,changes", _THREE_VERSIONS, ids=_THREE_IDS)
def test_the_new_body_is_the_old_body_with_only_these_sentences_changed(older, rel, changes):
    """逐字守門：新版本文 == 舊版本文套上這幾處換句（版號換掉）。多改、少改、漏換都紅。"""
    old = (REPO / older).read_text(encoding="utf-8").split("\n---\n", 1)[1]
    new = (REPO / rel).read_text(encoding="utf-8")
    assert not findings_for(rel, new).errors
    expected = old.replace(f"（{Path(older).stem}）", f"（{Path(rel).stem}）", 1)
    for before, after in changes:
        assert expected.count(before) == 1, f"{older} 找不到要換的句子：「{before[:30]}」"
        expected = expected.replace(before, after, 1)
    assert new.split("\n---\n", 1)[1] == expected


#: (file, its CHANGES, its conflicting befores). Only the conflicting ones are put back.
_REVERT_CASES = (
    (PM_V16_REL, PM_V16_CHANGES, PM_V16_FORBIDDEN),
    (PMO_V13_REL, PMO_V13_CHANGES, PMO_V13_FORBIDDEN),
    (ARCH_V6_REL, ARCH_V6_CHANGES, ARCH_V6_FORBIDDEN),
    (LIFE_PM_V4_REL, LIFE_PM_V4_CHANGES, LIFE_PM_V4_FORBIDDEN),
)


@pytest.mark.parametrize("rel,changes,forbidden", _REVERT_CASES, ids=_THREE_IDS)
def test_putting_a_conflicting_old_sentence_back_is_caught(rel, changes, forbidden):
    """改壞驗證：把衝突的新句換回舊句，守門都要報錯（純縮字不在名單裡，不查）。"""
    new = (REPO / rel).read_text(encoding="utf-8")
    pairs = dict(changes)
    assert forbidden, rel
    for before in forbidden:
        after = pairs[before]
        assert after in new, f"{rel} 缺新句：「{after[:30]}」"
        mutated = new.replace(after, before, 1)
        assert findings_for(rel, mutated).errors, f"放回舊句「{before[:30]}」沒有被擋"


def test_life_team_pm_v4_is_latest_and_has_matching_version_flags():
    paths = list((HARNESS_ROOT / "life-team/pm").glob("v*.md"))
    assert max(paths, key=lambda p: int(p.stem[1:])).name == "v4.md"
    text = (REPO / LIFE_PM_V4_REL).read_text(encoding="utf-8")
    assert "id: atelier:life-team-pm@v4\n" in text
    assert "version: v4\n" in text
    assert "（v4）\n" in text.split("\n## ", 1)[0]
    assert not findings_for(LIFE_PM_V4_REL, text).errors


def test_life_team_pm_v4_body_is_not_longer_than_v3():
    """#1080：正文不比 v3 長（第二個 `---` 之後）。"""
    old = (REPO / LIFE_PM_V3_REL).read_text(encoding="utf-8").split("\n---\n", 1)[1]
    new = (REPO / LIFE_PM_V4_REL).read_text(encoding="utf-8").split("\n---\n", 1)[1]
    assert len(new) <= len(old)


def test_life_team_pm_v4_does_not_ask_for_a_ticket_write():
    """#1080 r3：生活部門的 PM 沒有寫單的能力（capabilities 沒有 github），v4 不叫它「寫在單上」。"""
    text = (REPO / LIFE_PM_V4_REL).read_text(encoding="utf-8")
    assert "寫在單上" not in text


@pytest.mark.parametrize("rel,older", [("atelier/worker-team/pm/v17.md", "atelier/worker-team/pm/v16.md"), ("atelier/pmo/pm/v14.md", "atelier/pmo/pm/v13.md")])
def test_inplace_compaction_and_single_ticket_conversation(rel, older):
    text = (REPO / rel).read_text(encoding="utf-8")
    old = (REPO / older).read_text(encoding="utf-8")
    assert len(text.split("\n---\n", 1)[1]) < len(old.split("\n---\n", 1)[1])
    for phrase in ("孿生", "T-5", "K-1r", "探針", "換新工作前先清掉它的舊脈絡", "閒著的隊員接不衝突的工作", "要接續同一位舊隊員的對話才省略"):
        assert phrase not in text
    for phrase in ("RUNBOOK §11.5h", "壓縮前先更新交接檔", "只跑過一次、不能重跑的輸出，壓縮前先寫進單或檔案", "壓完先自答", "再比對", "下一張單開新的對話", "20 萬 token", "40 萬 token", "不需要對方處理的標記"):
        assert phrase in text


def test_pmo_v14_ticket_responsibilities_and_life_reports():
    text = (REPO / "atelier/pmo/pm/v14.md").read_text(encoding="utf-8")
    for phrase in ("a、b 級單與你開的 c 級單由你寫完整", "各 PM 自己開的 c、d 級單由各 PM 寫完整", "為什麼、範圍、驗收、做到哪", "生活部門 PM 看它的回報，不看單", "按需開"):
        assert phrase in text


@pytest.mark.parametrize("rel,quiet,crossday", [
    ("atelier/worker-team/pm/v17.md", "收到、進度中、照做這類不發；真的需要回時，用不需要對方處理的標記", "跨天的結論當天寫進工單，不要只留在對話裡。"),
    ("atelier/pmo/pm/v14.md", "收到、進度中不發；真的需要回時，用不需要對方處理的標記", "跨天的結論當天寫進工單或交接檔，不要只留在對話裡。"),
])
def test_new_pm_preserves_quiet_and_crossday_rules(rel, quiet, crossday):
    text = (REPO / rel).read_text(encoding="utf-8")
    assert quiet in text
    assert crossday in text


def test_new_pm_ticket_and_compaction_details():
    pm = (REPO / "atelier/worker-team/pm/v17.md").read_text(encoding="utf-8")
    pmo = (REPO / "atelier/pmo/pm/v14.md").read_text(encoding="utf-8")
    assert pm.index("自己開的 c、d 單寫到只看單就能接手") > pm.index("### 開單、拆單")
    assert pm.index("自己開的 c、d 單寫到只看單就能接手") < pm.index("### 派工")
    assert pmo.index("開隊員一律") < pmo.index("隊員做完一張單就關") < pmo.index("## do")
    assert "軟上限由你自己挑時機壓縮" in pmo
    for text in (pm, pmo):
        assert "步驟看環境 RUNBOOK §11.5h" in text
        assert "可能來不及先更新交接檔，所以平常在兩張單之間就要先寫好" in text
