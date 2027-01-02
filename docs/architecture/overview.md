# 架構總圖（agora）

維護者：專案架構師。每一次改到模組切割、依賴方向或公開介面，都和引起它的設計文件放在同一個 PR 更新（AGENTS.md「專案架構師可以 commit 的路徑」）。

- **範圍**：目前收錄 `src/agora` 與 `src/pmo`（PMO skill 見下面「PMO skill」一節）。同一個 repo 裡的 `aicomm`、`ainame`、`atelier`（`pyproject.toml` 的 `[project.scripts]`）還沒收錄，之後再補；`angareion` 只收錄待決（#468）、頻道換頁（#542）與額度記帳（#598）三節，見下面「angareion」。
- **基準**：#342 的 branch fe89ab6（#342 實作，加上 main f194fd7，含 #340、#341、#343）。行數都是實數。`src/pmo` 的基準是 main 495cec0（見該節）。

## 模組地圖

| 模組 | 行數 | 職責 |
|---|---|---|
| `cli.py` | 5047 | `agora` 指令的入口與各子指令；`continue` 的前景流程（代理監看、輪的結果、最後一次寫回、寫回目標解析） |
| `continue_shell.py`（#341） | 394 | `continue` 兩條子行程邊界在外殼這一側的協議：啟動、逾時、收行程群組、錯誤對應、diff 套回、狀態編解碼 |
| `errors.py`（#341） | 5 | 全 CLI 共用的 `InputError` |
| `round_child.py` | 109 | periodic round 的子行程本體（`python -m agora.round_child`） |
| `start_child.py` | 59 | startup load 的子行程本體（`python -m agora.start_child`） |
| `store.py` | 6052 | 本機 outbox、mirror、索引（`Index`）、Drive（`Drive`，包 rclone）、上傳、`sync`；（#973，已實作）outbox 條目的起始時間標記 `.since`（`stage` 寫入並繼承前一版，唯讀 `outbox_since`）；（#1027，已實作）fts 刪除依 `sessions` 的 rowid 指到同一列、核對 `ulid`，不符才依 ulid 全掃 |
| `header.py` | 264 | 共用 header（OKF frontmatter）的讀寫與驗證 |
| `stage_timing.py`（#1023，葉） | 42 | `import` 的分段計時行（stderr）；`cli` 與 `store` import 它，它只依賴標準庫。（#1067，已實作）另收上傳握鎖時間的分類累計，`lease`、`background` 也 import 它 |
| `background.py` | 143 | 背景上傳器 |
| `cache.py` | 455 | 預覽、快取 |
| `tui.py` | 2281 | 互動介面 |
| `sync_child.py`（#491，設計中；#870 加 `--background`） | 約 70 | 互動介面背景同步的子行程本體（`python -m agora.sync_child`）；#870 起也供一般 `search` 到期時分離起它做背景同步（自帶期限，持 `inflight`）；#985（已實作）：索引過舊且之後的同步還沒完成時，一般 `search` 也起它（子行程不變）；公開環境變數只有 `AGORA_SYNC=inline`（背景期限 900 s 與「太舊」門檻 3600 s 都是常數）；（#1044 PR-2，D-1044-2）它也是 `<state>/bg-sync-error` 的唯一寫入者：`--background` 而這一輪結束時 `last-sync` 沒前進就寫一行 `<類別> <UTC>`（`store.note_bg_sync_error`；類別為 `offline`／`busy`／`DeadlineExceeded`／`RateLimited`／其他例外的類別名，不含 id、路徑與 rclone 原文），`store._sync_round` 完整跑完處刪除；`offline` 與 `busy` 由 `store.OFFLINE_NOTE`／`store.BUSY_NOTE` 的文字前緣認出 |
| `tui_sync.py`（#491，設計中） | 約 150 | 背景同步子行程的起、讀與結果解讀（`BackgroundSync`、`SyncOutcome`、`parse_outcome`）；不 import Textual |
| `migrate.py` | 495 | 舊格式盤點與遷移 |
| `orphan_guard.py` | 298 | agora 被 `kill -9` 時不讓 agent 變成孤兒 |
| `private_tmp.py` | 259 | agora 自己 state 底下的私有暫存目錄與殘留清掃 |
| `credscan.py` | 221 | 匯入前的憑證樣式掃描（只報名稱和數量） |
| `deadline.py`（#744，葉） | 63 | 單一單調期限（`Deadline`、`from_env`、`remote_from_env`） |
| `backoff.py`（#744，葉） | 576 | 限流退避狀態 `rate-state.json`：閘門 `check`、記錄 `failed`／`succeeded`、讀取意圖、純讀入口 `view`／`Lookup`、選時刻規則 `Hold.at`／`StateView.at`、`utc_stamp`、`parse_config` |
| `remote_words.py`（#744，葉） | 81 | rclone 呼叫的純分類：字樣表的唯一定義、`offline`、`rate_limited`、`intent` |
| `exit_codes.py`（#744，葉） | 20 | 全部 `EXIT_*`（`cli` 再匯出） |
| `inflight.py`（#744，葉） | 39 | state 目錄 fd 的 `flock`：整庫列表的同機在途單飛 |
| `remote_exit.py`（#744） | 64 | `RemoteStop` 的標記行（`agora-deadline`／`agora-rate-limited`）與結束碼 11／12 的唯一對映 |
| `show_remote.py`（#744） | 143 | `show session <id> --remote`（自 `cli.py` 抽出；不 import `cli`） |
| `outbox_status.py`（#744 PR-D） | 271 | `agora outbox status [--json]`：純讀的 outbox 快照（不連網、不取鎖、不寫檔）；（#973，已實作）積壓告警的唯一判斷：`stale_threshold`、`stale_alert`（純函式） |
| `outbox_errors.py`（#744 PR-D，葉） | 77 | `outbox-errors.json` 格式的唯一定義（`read`／`write`；寫入者是上傳路徑的 `publish_results.ResultRecorder`） |
| `outbox_parked.py`（#880 PR-3，葉，已實作並合併：#910 56dd53ad） | 約 80 | `<state>/outbox-parked.json` 格式的唯一定義（`read`／`write`，比照 `outbox_errors`；寫入者是 `store.upload_batch`） |
| `active_import.py`（#1096） | 71 | 非阻塞掃描及重驗活躍 pending；公開 `find`、`valid`、`select`、`revalidate`；不依賴 cli |
| `session_writeback.py`（#826，設計 v3、未實作） | 約 250～400 | `import --session` 的寫前判斷：`check_target`（接續紀錄、本機前提、基底快照、經 `lease.Leases.held` 的一次定向查）、`check_lineage`（來源關係、變少）、`recheck`（鎖內重比快照，O 剛送完時改基底）、`continue_verdict`（接續版本判斷）；回傳 `Target`（含寫入基底）或拒絕（code／exit／marker）；不匯出、不 stage、不上傳、不取鎖、不接手租約 |
| `agents/base.py` | 334 | agent 介面（`Agent` Protocol、`Exported`、`Launch`、`AgentError`、`env_seconds`…） |
| `agents/claude.py` | 1222 | Claude Code adapter：找檔、session 解析（turns／標題／`_Facts`）、一趟式匯出 `_stream_raw`、啟動、還原 |
| `agents/claude_raw.py`（#342） | 185 | claude raw 封包格式：`FORMAT`、`_pack_raw`／`_unpack_raw`、`_RAW_HEAD`／`_AUX_SEP`、aux 串流編碼 `_iter_aux`、`_aux_files`、`PackedRaw` |
| `agents/opencode.py` | 1648 | opencode adapter |
| `agents/agy*.py` | 339＋363＋165＋582＋592 | agy adapter，分成 agy／agy_store／agy_wire／agy_restore／agy_summaries |
| `src/memrecall/*`（#738 PR-1 #742、PR-1b #746、PR-2 #754、PR-3 #756、PR-3b #760；#833 #836；已實作） | 1915（main 736a6586：`agora_cli` 176、`store` 452、`indexer` 382、`graph` 230、`retrieve` 361、`scope` 120、`cli` 185，另 `__init__` 6、`__main__` 3） | 獨立套件（與 `aicomm` 同類），八個模組：`status`（純判斷索引新鮮度與最後成功時間）、`agora_cli`（唯讀子行程包裝）、`store`（SQLite 圖索引）、`indexer`、`graph`（E1～E4）、`retrieve`、`cli`；`scope`（#833 新增，738 設計 §1 沒有：`index` 的範圍解析與成員判斷，純函式）；不 import `agora` |
| `skills/session-recall/SKILL.md`（#738 PR-4 #761，已合入） | — | agent 的固定檢索步驟（技能文件，不是程式） |

## 依賴方向

`A → B` 表示 A import B。「lazy」是函式內的 import。下面是 fc5fe98 **逐檔 grep 的完整結果**，頂層 import 和縮排的 lazy import 都算在內。標 `[#341]` 的是 #341 新增的部分，已經實作。

**這個區塊停在 fc5fe98**：之後 #744 新增的九個模組（`deadline`、`backoff`、`remote_words`、`exit_codes`、`inflight`、`remote_exit`、`show_remote`、`outbox_status`、`outbox_errors`）與改動的邊（例如今天的 `store → header, backoff, deadline, inflight, remote_words；lazy: background, publish, publish_results`、`publish_results → outbox_errors`、`fingerprint → outbox_status, outbox_errors`）不在下面，見「#744 遠端讀寫的期限與退避」一節；併進本區塊列在設計 `744-backoff-status.md` §9-12 d-1。

```
header          → （無）
errors          → （無）                                               [#341]
orphan_guard    → （無）
credscan        → （無）
private_tmp     → （無）；lazy: agents.base（只為 AgentError）
agents/base     → private_tmp
store           → header；lazy: background（background 頂層 import store，所以這裡用 lazy）
background      → store
cache           → header, store, agents.base
migrate         → header, store；lazy: agents.base, agents.claude, agents.agy_store, agents.opencode
tui             → cache, header, store, agents.agy；lazy: agents.base, cli（為了避開循環）
                  ＋ tui_sync                                          [#491 設計中]
sync_child      → store                                                [#491 設計中；#870：`store` 以 `-m agora.sync_child` 起它，不 import（無環）]
tui_sync        → （標準函式庫）                                       [#491 設計中；不得 import tui、textual、cli、store、sync_child]
continue_shell  → header, store, errors, agents.base, backoff[#896]     [#341；不得 import cli／round_child／start_child]
store           → errors（session 寫入鎖由 cas_edit 移入 store）      [#946]
cli             → active_import, header, orphan_guard, private_tmp, store, agents.agy, agents.opencode, agents.base,
                  continue_shell[#341], errors[#341]
                  lazy: background, cache, migrate, tui, agents.claude, agents.agy_store
session_writeback → lease, publish, store, header, errors, agents.base   [#826 設計中；不得 import cli、cas_edit、background]
active_import   → cas_edit, header（不 import cli）；匯入在 session 寫鎖內重驗版本
round_child     → cli, private_tmp, store, continue_shell[#341]
start_child     → cli, store, continue_shell[#896]
agents/claude   → agents.base, private_tmp, store, agents.claude_raw[#342]；lazy: store
agents/claude_raw → agents.base（只拿 AgentError）              [#342；不得 import agents.claude、store]
agents/opencode → agents.base, private_tmp, store；lazy: header
agents/agy      → agents.base, agents.agy_wire, agents.agy_store, agents.agy_summaries, agents.agy_restore,
                  private_tmp, store
agents/agy_wire → agents.base
agents/agy_store     → agents.agy_wire, agents.base, private_tmp
agents/agy_summaries → agents.agy_store, agents.base, private_tmp
agents/agy_restore   → store, agents.agy_store, agents.agy_summaries, agents.agy_wire, agents.base
```

**已知的雙向**：
- `agents/base ⇄ private_tmp`：base 頂層 import private_tmp，private_tmp 用 lazy import base 拿 `AgentError`。
- `store ⇄ background`：store 用 lazy import background。

兩者都靠一邊 lazy 避開 import 時的循環。

**continue_shell 的傳遞依賴**：header、store、errors、agents.base、private_tmp，執行時再加上 store lazy 的 background。不含 cli、round_child、start_child（由 #341 的 C-3／C-4 鎖住）。

**規則**：
1. 低層（header、errors、private_tmp、agents/base、store、background）不 import cli。
2. 子行程本體（round_child、start_child）可以依賴 cli，因為它們在子行程裡跑 cli 的 round 或 load 本體。外殼（cli）和子行程共同依賴的協議，放在 continue_shell。
3. `tui → cli` 只能 lazy。
4. 新增雙向依賴時，要在這裡記一筆，並寫明哪一邊是 lazy。

**`memrecall`（#738、#833，已實作；邊以 `tests/unit/test_memrecall_deps.py` 的 `ALLOWED` 守門）**：與 `agora` 之間只有**子行程（CLI）邊界**，沒有 import；`agora`、`aicomm` 與啟動管理程式不 import `memrecall`（C-17 以 AST 守門）。套件內部：`cli → {retrieve, indexer, store, agora_cli}`（`agora_cli` 僅為建構並注入 `indexer` 的組合根；`cli` 不 import `graph`，本總圖舊版多列的 `cli → graph` 不存在，設計 `738-memrecall.md:45` 與守門的 `ALLOWED` 也都沒有）；`retrieve → {store, graph}`；`indexer → {agora_cli, store, graph}`；`graph`、`store` 無依賴；#833 加 `scope → graph`，`indexer`、`retrieve`、`cli` 各加 `→ scope`；`agora_cli` 只用標準庫＋pyyaml（解析 agora 的 yaml header；datetime 一律正規化成 `…T…Z` 字串）。無環。#1040 加 `status → {graph, scope}`、`cli → status`，由同一測試守門。#1042 加 retrieve → status（共用 STALE_AFTER_S 與時間新鮮度純判斷），無環。

## agora push 期限與 selected 過濾（#777；設計 `docs/design-notes/777-push-deadline.md`；決策 D-777-1～3）

- **呼叫鏈**：`cli.main` → `_main`（只有 push 裝 SIGTERM 處理：`_terminate_push` 第一次轉成 `store.PushTerminated`，之後忽略 TERM，直到 finally 還原）→ `cache.push(selected)` → `store.acquire_upload_lock_nb`（遮罩 SIGTERM，直到拿到 handle）→ `store.push_outbox`／`upload_batch(selected=)` → `Drive`。`cache` 不碰 `signal`。
- **Drive 的期限**：`Drive.stage(name)` 是作用域（進出還原），`check_deadline(stage=None)` 只檢查不改狀態；`_run` 每次 rclone 呼叫先取 `rclone_call_limit(args[0])`（列表 300、copy 類 1800，`AGORA_RCLONE_CALL_TIMEOUT_SECONDS` 覆寫），與單次 timeout、剩餘期限取最小；到期由 `_communicate` 收尾自己的子行程群組（TERM→KILL→wait，只碰自己記下的 pgid）。`DeadlineExceeded` 有 `op`、`budget`、`elapsed`、`holder`。
- **selected 過濾**：`upload_batch(..., selected=None)`，None＝整批（背景與 remember 的預設）；前景 push 只傳指定的 ID，`selected=set()` 什麼都不碰；`restore_done` 與 `outbox_ulids` 只回復選中項（同一個 `_restorable_old` 規則）。
- **鎖與診斷分開（D-777-3）**：`upload.lock`（flock）是持鎖的唯一證據；`upload.lock.info` 是診斷快照，`upload_holder_snapshot` 只用來說明，pid 已不存在時寫「持有者未知（殘留快照）」。
- **鏡像 push 的定向列表（#789，已實作〔#799〕；D-68）**：`cache.push` 在 `--not-exist-upload` 未給、`1 <= 有效 id 數 <= DIRECTED_PUSH_MAX`（16）、每個選中 id 不在 `staged`／`outbox/<id>`／垃圾桶佇列、且本機 `mirror/<id>/session.md` 是檔案時，略過 `store._listing_with_md5`，逐筆 `store._directed_look`：`False` 或空資料夾 → `_absent`（K1 不復活）；`True` → `_push_mirrored`（與整庫看到同一條 #695 鏈；managed 的雲端較新仍回 8）；`None` → `unverified_if_seen` 後重拋（有 seen 記號 8、沒有 2）；`DeadlineExceeded` → 11。`chunks` 用 `listed_is_directed=True` 重用 `look.files` 省一次 `list_one`；整庫路徑與 `_push_back` 不重用。 同一個 16（`store.DIRECTED_BATCH_MAX`，`cache.DIRECTED_PUSH_MAX` 是別名）也分岔 `upload_batch`：確認段看要確認的筆數 N、送出前檢查看更新筆數 U（#787 PR-2／PR-3），各階段 ≤16 逐筆、≥17 一次整庫，兩段可以不同支。
- **全推 `push session --all`（#874，設計 v1.2，已實作（#874 的 PR，待合併）；D-874-1～3）**：`cli._main`（`parse_args` 之後立刻標記；push 的前置照舊）→ `cmd_push` → `cli._drain` → lazy `drain.run(paths, *, deadline)` → `cache.wait_upload_lock`（從 `push` 抽出，兩邊共用）→ `background.run(..., lock=held)`（第一圈用交進來的鎖）→ `drain` 分類（11／12 用丟例外表示）→ `cli._lease_exit`。`cli.main` 收尾在 `_owner_mismatch_exit` 之後：`drain.remaining(paths)`（唯讀，含 `.bad`）→ stdout 一行 `{"remaining": n}` → `drain.exit_after` 強制 `exit 0 ⇔ n == 0`。新模組 `drain → store, cache, background, outbox_errors, publish`；新邊 `cli → drain`（lazy）。`store.py` 不動。 #991 加 `drain → publish`：讀 `publish.OFFLINE`，定向查離線也回 13（D-991-1）。
- **單獨 push 可跳過上傳鎖（#1059，D-1059-1）**：可走定向列表時，`cache.push` 傳 `can_skip` 給 `cache.wait_upload_lock`，每輪用 `store.session_has_pending` 看指定項是否都已離開待傳區；是就不等 `upload.lock`，直接逐筆核對雲端。`push --all` 不傳，行為不變。
- **背景上傳輪間讓出與握鎖計時（#1060，D-1060-1）**：`push` 等鎖期間也掛 `Backoff.read_intent()`（原本只給讀取指令用）；detached 背景跑完一輪後，若還有下一輪要做而且有人在等，放 `upload.lock`、讓路、再阻塞重取。每次持鎖放掉前在 `upload.log` 寫一行匿名 `agora-upload-timing`（階段時間由 `Drive.stage` 累計到 `Drive.stage_totals`，只有背景開）；不新增模組或依賴邊。
- **背景上傳存活訊號（#1065，D-1065-1）**：detached 背景由 store 持有固定 inode 的共享存活鎖至 run 結束；四處以存活鎖或 upload lock 判斷，探測未知時保守視為可能存活；upload lock 仍負責互斥。
- **沒有的**：列表共用、分段續推（待決 P-18、P-19）。

## 公開介面清單（目前收錄的部分）

- **指令**：`agora = "agora.cli:main"`；`pmo = "pmo.cli:main"`（PMO skill，見下節）；`memrecall = "memrecall.cli:main"`（#738，已實作：`find`／`neighbors`／`index`／`status`；退出碼 0 含空陣列／2 用法錯／3 記憶層不可用）；#833：`index` 必須明示範圍：`--role <id>`／`--only <ULID>`（可重複）或 `--all`，另有 `--dry-run`，環境變數 `MEMRECALL_INDEX_SCOPE`；`status`／`find` 標示 `index_scope`。#1040：`status` 以不含 fingerprint 的 `--no-sync` 本機列表及必要的 `show --local-only` 檢查新鮮度，Agora 呼叫共用 10 秒預算，追加 `last_success` 與 `freshness`；無索引 exit 3，stderr 含「沒有索引」與 `no index yet`。 #1042：find／neighbors 依索引內 last_run_at／last_run_ok 與單次注入時鐘判斷時間新鮮度（不呼叫 agora、不計落後數），JSON index 與文字輸出標示「索引過期」／「索引新鮮度未知」（含與「索引不完整」併列共 6 種），不新增 JSON 鍵；落後數仍看 memrecall status。
- **技能**：`skills/session-recall/SKILL.md`（#738 PR-4 #761，已合入）。
- **agent 介面**：`agents/base.py` 的 `Agent`（Protocol）：`export`、`turns`、`native`、`append_native`、`list_sessions`、`last_message`、`search_text`、`summarize`、`start_native`、`collect`；`Exported`（raw 的載體：`raw_file`／`raw_md5`／`raw_size`／`raw`，以及 `turns`；`raw_digest()`、`raw_source()` 統一「有檔用檔、否則 bytes」，#340）；模組函式 `turns_of`、`reading_of`、`reading`。
- **#744 期限、限流與 outbox 狀態（已實作）**：`show session <id> --remote`、`agora outbox status [--json]`；退出碼 11（期限）、12（限流）、13／14（遠端離線／不在）；機器行 `agora-deadline`、`agora-rate-limited`、`agora-outbox-status`；state 檔 `rate-state.json`、`outbox-errors.json`；`capabilities.version` 18（#744 當時的值；現為 21：#828 加兩個 import 旗標，#874 升 19，#918 升 20 並加 `fingerprint_reading_rev`）。細節見下面 #744 一節。
- **push 全推（#874，設計 v1.2，已實作，待合併）**：`agora push session --all`，stdout `{"remaining": n}`，結束碼 0／1／2／3／7／8／11／12／13／143（見設計 §3.3）；capability `cli.push_all_flag`；新模組 `drain`（`run`、`remaining`、`exit_after`）。
- **push 期限（#777）**：環境變數 `AGORA_PUSH_DEADLINE_SECONDS`（前景 push 的總期限，預設 240 秒、最大 86400 秒，到期 exit 11）與 `AGORA_RCLONE_CALL_TIMEOUT_SECONDS`（每次 rclone 呼叫的上限，有限正數；無效值 exit 1）。`agora capabilities` 的 version 是 12，公布 `push_deadline_env`、`rclone_call_timeout_env`。
- **import 寫回既有 session（#826，設計 v3、未實作；D-69）**：`agora import session --external-session-id <E> --agent <a> --session <S>`；寫前拒絕（stdout 空、不寫、不新建）回 1（`agora-writeback-refused`＋JSON code）／4／7／8／14，寫後（stdout `agora:<S>`）回 0／3／7／8，沿用既有 marker；`store.stage` 多一個關鍵字 `base=`；`lease.Leases.held`、`publish.base_snapshot` 新公開；capability `cli.import_session_flag`。另案 `AGORA_LEASE_HOST`（capability `lease_host_env`／`lease_host_env_name`）。
- **import 自己發佈版本與排除候選（#828）**：`cli → session_writeback → store`；確認上傳時 `store.write_own_publish` 原子寫入 `own-publish/<ULID>`，`read_own_publish` 只接受小寫 md5；`forget_local` 清除。`check_target(..., require_own_publish=True)` 在既有檢查後判定紀錄、outbox 已送出／自身 md5，CLI 的 `--exclude-session` 同時過濾增量游標及更新候選。能力欄位 `cli.import_require_own_publish_flag`、`cli.import_exclude_session_flag`；最佳努力租約與 copy 並非原子。
- **#880 outbox 更新的版本比對（已實作並合併：PR-1 #906、PR-2 #907、PR-3 #910）**：`publish.version_verdict(local, remote, recorded) -> None | "stale-base"`（純函式；`refuse_mirror` 與 `refuse` 共用）；`publish.refuse(..., snapshot=None, remotes=None)` 兩個選用參數；PR-3：`store.parked_ulids(paths)`、`background.run(..., include_parked=False)`／`_waiting(paths, include_parked=False)`（`drain.run` 傳 `True`）；`store.push_outbox`／`upload_batch` 新增 keyword-only 選用參數 `exclude`（從本輪送出集合減去；`selected` 仍只代表使用者點名的 id）。exit 碼、marker、JSON、`agora outbox status` 輸出不變。
- **#973 outbox 積壓告警（已實作；`docs/design-notes/973-outbox-stale-alert.md`；D-973-1）**：環境變數 `AGORA_OUTBOX_STALE_SECONDS`（正整數，預設 3600，其他值退回預設）；一般前景指令超過門檻時 stderr 印機器行 `agora-outbox-stale count= oldest_id= age_seconds= threshold_seconds=` 與一行中文告警（不改結束碼）；`outbox status --json` 頂層末尾加 `stale`（物件或 `null`，`v` 維持 1），stderr 不變，文字模式在限流行後、條目行前至多一行；`outbox_status.stale_alert(folders, *, now, threshold)`、`stale_threshold(environ)`、`store.outbox_since(folder)`；兩行輸出的格式出處是 `outbox_status.format_stale_marker`／`format_stale_text`。不進 capabilities；沒有新的模組邊（`cli → outbox_status → store`，`store` 不反向 import）。
- **store**：`Paths`、`StoreError`、`Drive`（`folder_id`、`list_sessions` …）、`Index`、`stage`、`remember`、`index_pending`、`upload_batch`、`push_outbox`、`kick_uploader`、`hold_upload_lock`、`sync`。不變式見 decisions D-1～D-7。`Index` 的「雲端沒有」標記只有增量的 `add_missing(ulids)`／`unmark_missing(ulids)`（#600 起沒有 `mark_missing`，沒有清空整張 `cloud_missing` 的入口）；讀仍是 `cloud_has`、`missing_in_cloud`。`Drive.list_one(ulid, *, timeout=None)`。見下面「agora sync 的缺失確認」。（#602，PR #606）`seen_current(paths, index, ulid, drive=None, *, warn=warn) -> dict | None`、`Index.row(ulid)` 與唯讀的 `Drive.known_root() -> str | None`，見「agora continue 的開啟單查」。（#824，已實作，D-824-1～6；#1044 PR-1 擴充）`refresh_one(paths, index, ulid, *, deadline=None, on_failed=None) -> RefreshState`（寫回前與 `show` 對一個 session 做一次定向查，只在雲端較新時下載那一個 session.md；本機有未送出的寫入時不查、不建 `Drive`、不動 mirror；`on_failed` 回報造成 `failed` 的 `StoreError`）與 `local_write_pending(paths, ulid) -> bool`（`seen_current` 抽出的本機判斷，純重構）；`offer_background_sync(paths) -> bool` 與 `background_sync_interval_seconds() -> int`（統一觸發 `sync_child --background`，重試間隔 `max(BG_SYNC_RETRY_S, sync_throttle_seconds())`）；`cli._presync(paths, ids)` 與 `cli.cmd_show` 呼叫 `refresh_one`；`cli._sync_for` 已刪除。（#1044 PR-2，D-1044-2）`_sync_round` 的整輪下載分批：`_batches_apply(need) -> bool`（只有 10 ≤ need ≤ 2000 分批）、`_bulk_batch_size(deadline, left) -> int`（一批的大小跟剩餘期限算，上限 `BULK_BATCH_SIZE`＝200、下限 `BULK_DOWNLOAD_MIN`＝10、每檔 `BULK_FILE_SECONDS`＝1.0 秒的估算值），ULID 反向、新在前，任一批被 `RemoteStop` 切斷就停、stop 照舊上拋；`download_many` 的簽名與行為不變。背景失敗紀錄：`sync_child --background` 到期而 `last-sync` 沒前進時寫 `<state>/bg-sync-error`（一行 `<類別> <UTC>`，`note_bg_sync_error`），`_sync_round` 完成處 `clear_bg_sync_error`；`bg_sync_error_note(paths) -> str` 只把驗過的紀錄變成一句話，接在 `search`／`show` 的過舊警告句尾（沒有紀錄時輸出與 PR-1 相同）。
- **continue 的子行程協議**（在 continue_shell）：stdin 送一份 JSON 狀態，stdout 回一份 JSON payload；round 的 payload 必含 `ROUND_DIFF_KEYS`；load 的錯誤用 `{"err": {"kind", "text"}}` 回報；RemoteStop（DeadlineExceeded／RateLimited）另帶可省略的 `stop` 物件（#896，`continue_shell.child_error` ↔ `_raise_child_error`）。

## PMO skill（#110；`docs/design-notes/110-pmo-skill.md`）— 定案（本人 2026-11-02～03）；T-1～T-5 已 merge，T-6 是 `skills/pmo/SKILL.md`、環境說明範本與本節

- **形狀**：新指令 `pmo`（套件 `src/pmo`；Q-5 (a)）加上 `skills/pmo/SKILL.md`；PMO 的 harness 只寫能力（Q-1 (a)）。
- **依賴方向**：核心只依賴 `ainame`，不碰外部。指令透過四個埠碰外部：Angareion（`angareion` 子行程）、aicomm（`aicomm send` 子行程）、sidecar（HTTP）、GitHub（`gh` 子行程，唯讀）。**不 import** `agora`、`atelier`、`aicomm`、`angareion` 的 Python 模組，也不依賴 MyPMO 的程式。套件內：`cli → tick → {round, inbox, handoff, notes, wake, due, teamstate, tickstate, …}`、`cli → wake → {due, ops, teammsg, teamstate, tickstate, errors, ports, runtime, timeutil, _lock}`；`due` 是純函式（執行期只依賴 `timeutil`，`tickstate` 只在 `TYPE_CHECKING` 下 import）；功能模組（`handoff`、`notes`、`wake`）執行期不 import `tick`，只有 `cli` import（D-22）。
- **公開介面**：`pmo tick`、`pmo inbox read|list|ack|report|decision-send|rebuild|handoff-close`、`pmo check|send|open|reply|poke|status|close`、`pmo wake set|off|show`（PMO 自己開、調、停 sidecar 上的定時 poke job；頻率由 PMO 定，Q-8 (a)）；teams 設定、team 狀態、收件帳本、`tick.json` 的 schema（資料由環境變數指到本機）；teams 可選填 `notes_issue`；`GitHubPort.issue_view(repo, number)` 讀工單，`issue_comments(repo, number)` 完整讀取並驗證留言；tick 新增資訊標籤 `[便簽]` 與事件標籤 `[便簽放太久]`。
- **第一階段不做**：群請求（Q-4）、worker team 的動作（Q-3 (a)）、挑模型、MyPMO 的工單維護工具；這些留在 MyPMO，和 `pmo tick` 用 id 交接（Q-9 (a)）。
- **實作狀態**：T-1～T-5 的 PR（`pmo` 的入口、收信、重建、`check`／`send`／`open`、`reply`／`poke`／`status`／`close`、tick 骨架與看門狗、群請求交接、`due` 與 `wake`）都已在 main：`pmo wake set|off|show`、tick 的叫醒 job 健康、`pmo/due.py` 都包含在內。T-6（#359）是 `skills/pmo/SKILL.md`、環境說明範本與本節，T-7 是切換單。每個 PR 都要經架構師結構審。決策見 decisions D-15～D-20、D-22、D-23。

### `src/pmo` 模組地圖（行數是 main 495cec0 的 `wc -l src/pmo/*.py`）

| 模組 | 行數 | 職責 |
|---|---|---|
| `cli.py` | 946 | `pmo` 的入口與各子指令；把錯誤對到結束碼；不實作行為 |
| `inbox.py` | 669 | 派工信／叫人／急件／決定題的解析、去重、ack 與回報的本文、事件行 |
| `dispatch.py` | 494 | `check` 的逐項預檢、`send` 的指示信組裝與 team 狀態寫入、`[wake-hint]` |
| `ops.py` | 650 | `reply`／`poke`／`status`／`close`（Close SOP）與 job 的辨識 |
| `open.py` | 306 | `POST /agents` 的請求組裝、第一則輸入、開完寫回 team 狀態 |
| `rebuild.py` | 438 | `inbox rebuild`：由 `angareion log` 重建收件帳本 |
| `round.py` | 145 | 一輪收信：身分守門 → 預檢 → `angareion read` → 秘書階段 → 團隊訊息階段（`tick` 與 `inbox read` 共用） |
| `teammsg.py` | 135 | `[msg]` 事件與「收到 ‹工單›」的 ack 比對 |
| `handoff.py` | 171 | 群請求的交接記錄與 `[group-sweep-due]`（`handoff-close` 刪除） |
| `due.py` | 107 | 純函式：tick 與 `wake show` 共用的「最早到期」（含看門狗），以及「應該在跑」與看門狗時刻 |
| `notes.py` | 62 | tick 的唯讀便簽檢查與摘要 |
| `tick.py` | 704 | `pmo tick` 的一輪：收信、agents 比對、看門狗、worker poll、交接、叫醒 job 健康、`tick.json` 寫入 |
| `wake.py` | 563 | `wake set`／`off`／`show`（sidecar 上恰好一個自己的 poke job）與 tick 的 job 健康／孤兒檢查 |
| `ledger.py` | 252 | 收件帳本的 schema、原子寫入與鎖 |
| `teamstate.py` | 223 | team 狀態的 schema、原子寫入與每 team 一把鎖 |
| `tickstate.py` | 282 | `tick.json`（`last_tick_at`、`handoffs`、`worker_poll`、`wake`）的 schema 與寫入 |
| `config.py` | 339 | teams 設定的 schema 與驗證 |
| `runtime.py` | 122 | `Ctx`／`Deps`、身分守門、`sidecar_port` |
| `ports.py` | 415 | 四個埠的介面與資料形狀（Angareion、aicomm、sidecar、GitHub） |
| `adapters.py` | 634 | 四個埠的實作（子行程與 HTTP） |
| `decision.py` | 212 | 決定題的建構與作答解析 |
| `sanitize.py` | 99 | 輸出與內容的憑證樣式掃描 |
| `paths.py` | 35 | `PMO_SKILL_CONFIG`／`PMO_SKILL_STATE_DIR`（沒設就拒絕） |
| `errors.py` | 55 | 共用例外（`UsageError`、`SchemaError`、`SentButNotRecorded`…） |
| `_io.py`／`_jsonutil.py`／`_lock.py` | 43／181／145 | 原子寫入、JSON 欄位驗證、`path_lock` |
| `timeutil.py` | 74 | 時刻的格式與解析（一個格式一個函式）；#522 起多一個 `received_at` 的排序鍵 `received_at_key(value) -> tuple`（沒有時刻的最前、讀得出的依時刻比較而不轉 UTC、讀不出的最後且彼此依原字串；同鍵由呼叫方決勝），`cli._items_by_creation` 與 `decision.latest_decision_answers` 用它；與 angareion `messages.received_at_key` 的差別見 decisions D-33 |
| `fakes.py` | 404 | 測試用的同名方法假物件（只依賴 `ports`） |

### `src/pmo` 的依賴方向

`A → B` 表示 A import B；`TYPE_CHECKING` 只給型別用。逐檔 grep 的結果：

```
低層（不 import 其他 pmo 模組）：errors、timeutil、sanitize、ports
schema／I/O：_io → errors；_jsonutil → errors；_lock → errors；paths → errors
             config → ainame, _io, _jsonutil
             ledger → _io, _jsonutil, _lock, sanitize, timeutil
             teamstate → _io, _jsonutil, _lock, sanitize
             tickstate → _io, _jsonutil, _lock, timeutil
埠與執行環境：adapters → ports；runtime → ainame, config, errors, ports, sanitize, timeutil
              fakes → ports（測試用）
核心：inbox → ledger, sanitize, decision, errors, ports, runtime, timeutil
      decision → runtime, timeutil
      dispatch → ainame, teamstate, tickstate, config, errors, ports, runtime, timeutil
      open → teamstate, config, errors, ports, runtime
      ops → teamstate, config, errors, ports, runtime, timeutil
      rebuild → inbox, ledger, runtime, timeutil
      round → inbox, ledger, teammsg, teamstate, errors, ports, runtime
      teammsg → inbox, teamstate, _lock, runtime, timeutil
      handoff → tickstate, _lock, timeutil（TYPE_CHECKING: tick）
      notes → tickstate, ports, timeutil（TYPE_CHECKING: tick）
      due → timeutil（TYPE_CHECKING: tickstate）
上層：tick → handoff, inbox, notes, round, teammsg, teamstate, tickstate, config, errors, ports, runtime,
             timeutil, _lock, due, wake
      wake → ops, teammsg, teamstate, tickstate, due, errors, ports, runtime, timeutil, _lock
             （TYPE_CHECKING: tick）
      cli → 各指令模組（inbox、dispatch、open、ops、rebuild、decision、handoff、tick、wake）、round、ledger、adapters、runtime、config、paths、sanitize、errors、ports、timeutil、_lock
```

- 不 import `agora`、`atelier`、`aicomm`、`angareion` 的 Python 模組，也不依賴 MyPMO 的程式（D-16）；`config`／`runtime`／`dispatch` 用到的 `ainame` 是同一個 distribution 的核心套件，也在 D-16 允許的範圍。
- 狀態檔的讀寫只在各自的 schema 模組（`ledger`／`teamstate`／`tickstate`）；鎖只用 `_lock.path_lock`；`pmo` 的公開介面是指令，模組不留別名（decisions 的「pmo 的通則」）。例外是 `handoff.close` 與 `wake._write_wake` 自己拿 `tick.json.lock` 做鎖內 read-modify-write（收斂到 `tickstate` 是待決的 P-14）。

## angareion（#468；待決 datatype，PR-1～PR-4）

設計全文在 `openspec/changes/archive/2026-11-15-angareion-pending-decision/design.md`（§19 是分 PR 切法）；決定見 decisions D-30。本節寫 PR-1～PR-4 在 `src/angareion` 實作的部分。PR-4（#474）加入 `decision_cli.py` 與 `angareion decision` 子指令。#509／#510（設計 `docs/design-notes/509-510-yaml-depth-and-time-order.md`，決定 D-31；#516～#519）把 YAML flow 深度上限與後端時刻的排序鍵收進 `messages`，見下面各條。

- **`messages.py`**：`Message.datatype`（預設 `message`）。讀取寬鬆：沒有這個鍵、不是字串、或不符 `[a-z][a-z0-9-]{0,31}` 的值都讀成 `message`；合法但不認得的值（例如 `poll`）照原字串保留。寫入嚴格：`Message.validate` 拒絕不符文法的值。常數 `DEFAULT_DATATYPE`、`SELF_SILENT_DATATYPES`（`frozenset({"decision"})`，「寫的人自己不收」的 datatype 表，格式層擁有）。`message_to_dict` 多了 `"datatype"` 鍵，所以 `read --json`、`log --json` 也多這一鍵。PR-2 起 `serialize_message` 把 `datatype` 寫在 `angareion` 之後，`send` 寫 `datatype: message`。#509 起擁有 YAML flow 深度上限：常數 `FLOW_DEPTH_MAX`（32）、例外 `FlowTooDeep`（`yaml.YAMLError` 的子類）、`FlowDepthLoader`（`yaml.SafeLoader` 的子類，在 scanner 開 flow collection 時檢查，超過上限丟 `FlowTooDeep`；依賴 PyYAML 的 scanner 內部，由 `tests/unit/test_angareion_decision.py` 釘住）；`parse_message` 的 front matter 用它載入，太深的讀成非訊息（`strict` 時是 `MessageValidationError`）。#510 起擁有後端時刻的排序鍵：`parse_received_at(text: str) -> datetime | None`（帶時區的 RFC 3339，`Z` 視為 UTC；沒有時區或解析不出回 `None`）、`received_at_key(value: str | None) -> tuple`（`None` 最前；帶時區的依時刻比較、不轉 UTC，同一時刻不同寫法鍵相同；沒有時區或解析不出的最後、彼此依原字串；同鍵由呼叫方決勝）。`messages` 不 import `backend`、`decision`、`log_query`、`client`。
- **`backend.py`**：`recipient_matches`、`mention_matches` 多一條：讀者自己寫的、datatype 在 `messages.SELF_SILENT_DATATYPES` 裡的訊息不算寄給讀者。表在每次呼叫時從 `messages` 模組讀，遞送層本身不認得任何 datatype 的名字。`ChannelBackend` 的六個方法不變。新增協定 `EnumerableBackend`（`@runtime_checkable`，只有 `enumerate_conditional`），`FakeBackend` 與 `GitHubIssuesBackend` 都符合。
- **`log_cache.py`**：`LogCache.sync` 的 `backend` 型別標成 `EnumerableBackend`。快取版本與介面的現況見下面「`log` 的查詢範圍（#1090）」（#468 當時是版本 2）。
- **`cli.py`**：共用的 `_format_message` 從 `message_output` 匯入，在 datatype 不是 `message` 時多印一行 `  datatype: …`。PR-4 起註冊 `decision` 子指令（六個 action），只把參數轉交 `decision_cli.cmd_decision`。
- **`log_cli.py`**（194 行；#1094）：持有 `cmd_log`、`_validate_log_times` 和 `add_log_parser`；`cli` 委派指令和參數註冊。
- **`message_output.py`**（36 行；#1094）：`_format_message` 與 `_message_for_output` 供 `read`、`log` 共用，`cli` 也匯入原名。
- **`decision.py`**（PR-3）：純函式，不做 I/O、不讀時鐘，只 import `messages`、標準庫和 `yaml`（C-20(d)）。公開介面照設計 §13.3：`Record`、`FoldResult`（多一個只給 `snapshot_for` 用的 `snapshot_closed`）、`SubmitPlan`、`PayloadError`、`SubmitRejected`；`parse_payload`（讀取寬鬆）、`build_payload`（寫入嚴格）、`fold(records, *, use_snapshot)`、`snapshot_for(records, asker)`、`plan_submit(results, answerer, entries, *, render)`。#482 PR-3 起多一個公開的排序鍵 `order_key(q: Decision) -> tuple`，回傳 `(時間鍵, channel, id)`：時間鍵以 `asked_at` 解析後的時刻排序（`Z`、不同時區、有無小數秒都比時刻；同一時刻不同寫法鍵相同），`None` 最前，解析不出的（含沒有時區的）最後、彼此依原字串；同時刻依 channel、id 決勝。`fold` 與 `decision_cli` 的 `list` 都用它，`plan_submit` 批次內用同一個時間鍵加 `ref`。#510 PR-3（#517）起時間鍵是 `messages.received_at_key`，`snapshot_for` 的時刻解析是 `messages.parse_received_at`（沒有時區視為解析不出，與先前 `decision.py` 自己那一份行為相同）；仍不 import `backend.parse_backend_time`，依賴方向不變（`decision → messages`，不依賴 `backend`；設計 `docs/design-notes/482-decision-hardening.md` §2.2、D-31）。#509 PR-1（#516）起 payload 用 `messages.FlowDepthLoader` 載入（讀取端太深是 `bad_payload`，寫入端讀回檢查也用它），`decision.py` 不再有自己的 loader。PR-4 起 `FoldResult`、`SubmitPlan` 是 `frozen` 的 dataclass，只用關鍵字建構；`decisions`、`ignored`、`submitted` 的元素以 `TypedDict` 宣告（只給型別，執行期仍是 dict）。PR-4 起讀寫兩邊共用同一個 UTF-8 檢查（`_utf8_text`：寫入端拒送、讀取端整則 `bad_payload`），視圖的題目欄位一律經 `_question_fields` 投影（`options` 每項恰好 `{key, text}`）；`ignored` 的 `ref` 只會是字串或 `null`。§7.1 的相關紀錄計數是 `related_count(records, asker)`（PR-4 結構審 M-A1 從 `decision_cli` 移入；`decision_cli` 只做門檻比較）。`SubmitRejected.problems` 的 `ref` 照項目原樣，型別是 `Any`。snapshot 只省「套用」不省「解析」（設計 §7.5）。
- **`decision_cli.py`**（PR-4）：`cmd_decision` 與六個 action（`ask`、`update`、`withdraw`、`submit`、`list`、`snapshot`）。流程：同步頻道的 log 快取（`LogCache.sync`）→ `decision.fold` 或 `plan_submit` 預檢 → 組 `datatype: decision` 的 `Message` → 寫入前 `serialize_message` 讀回檢查 → `backend.send`。自動 snapshot 在 ask／update／withdraw 寫成功後依 `decision.SNAPSHOT_EVERY` 判斷，失敗只警告。後端參數的型別是 `DecisionBackend`（在 `decision_cli.py` 宣告、使用端擁有的窄協定：繼承 `EnumerableBackend` 取得 `enumerate_conditional`，自己只宣告 `send`，C-20(e)），它不呼叫其他後端方法；離開碼常數在本模組另寫一份（`cli` import 它，不能反向 import），值與 `cli.py` 相同；不讀寫游標檔與 `wait` 狀態檔。
- **`log_query.py`**（`angareion log` 的篩選）：`select(messages_by_channel, selected_channels, *, me, …)` 跨頻道（選了不只一個頻道）時依 `(messages.received_at_key(received_at), channel, id)` 排序；只選一個頻道時仍依 `comment_id`（#510 PR-4，#519）。#1090 起另有純函式 `lower_bound(...)`（查詢下界，見下面「`log` 的查詢範圍」）。
- **`client.py`**：`Angareion.read(target, since=None) -> ReadBatch` 把各頻道讀到的訊息合併後依 `(messages.received_at_key(received_at), channel, id)` 排序（#510 PR-4，#519；以前依時刻字串）。
- **依賴方向**：`messages` 只依賴 `ainame`、標準庫和 `yaml`，不 import angareion 的其他模組；`backend → {config, messages}`；`log_cache → {backend, config, messages}`；`decision → messages`；`log_query → {backend, messages}`；`client → {backend, messages, state}`；`decision_cli → {decision, log_cache, backend, messages}`；`message_output → messages`；`log_cli → {backend, config, log_cache, log_query, message_output, messages}`；`cli → {decision_cli, log_cli, message_output}`。沒有環（設計 §13.2）。

### angareion 頻道換頁（#542；PR-1、PR-2（2a／2b／2c）已 merge，PR-3 開工：3-0／3a／3b／3c）

設計全文在 `docs/design-notes/542-channel-rollover.md`（§6.3 是 PR-2 的 2a／2b／2c 切法與介面簽名，§6.4 是 PR-3 的 3-0／3a／3b／3c）；決定見 decisions D-34、D-35、D-36、D-37。手動換頁的操作步驟在 `docs/design-notes/542-manual-rollover-runbook.md`。本節寫 PR-1（#544）與 PR-2（2a #546、2b #547、2c #549）已經在 `src/angareion` 的部分；PR-3（`rollover.py`、`PageWriter`、`channel rollover`）合上時再補。行數是 main `4a38d72` 的 `wc -l`（括號內是 PR-1 合上時 `e324857` 的行數）。

- **`backend.py`**（911 行；718）：
  - PR-1：頁的門檻常數 `PAGE_WARN_AT`（2000）、`PAGE_ROLLOVER_AT`（2400）、`PAGE_COMMENT_LIMIT`（2500）與 `page_level(count) -> str`（`ok`／`warn`／`rollover`／`full`，`None` 是 `unknown`）。例外 `RateLimitError`（`kind` 是 `primary`／`secondary`，帶 `reset_at` 或 `retry_after`）與 `ChannelFullError`（`channel`、`count`、`presumed`；`presumed=True` 是 2400～2499 被拒，訊息是 `looks full (or the token was refused)`），兩者都是 `BackendError` 的子類，CLI 照舊 exit 2。`http_cause(status, detail) -> str` 組訊息尾。協定 `PageBackend`（`@runtime_checkable`：`page_size(entity) -> int`、`page_size_at(entity) -> tuple[int, str | None]`，後者帶回應的 `Date`）；`ChannelBackend` 不加方法。
  - 2a：`RetiredPage(issue, until, side=False)`；`Entity.retired: tuple[RetiredPage, ...] = ()`；`Cursor.pages: dict[int, Cursor] | None = None`（每一頁自己的游標，`==` 含 `pages`）；常數 `RETIRED_READ_GRACE`（48 小時）、`PAGE_FILL_WINDOW`（24 小時）。純函式 `page_entity(entity, issue)`（單頁實體，`retired=()`）、`pages_to_read(entity, cursor)`（退役頁在前、現頁最後；新游標只讀最近一次換頁 48 小時內退役的頁）、`page_base(cursor, issue)`、`pages_after_read(prev, to_read, entries_by_page)`、`cursor_after_read(prev, to_read, entries_by_page)`；GitHub 與 Fake 都呼叫它們，不各寫一份。
  - 2c：`PageUnavailableError(message, *, status)`（`BackendError` 的子類；列表回 404、410 或非 rate limit 的 403）；`ReadResult.warnings: tuple[str, ...] = ()`；`skipped_page_warning(channel, status) -> str`（不帶 `Warning: ` 前綴，由印的一方加）。
  - `FakeBackend`（檔案後段約 300 行）：PR-1 的 `page_size`／`page_size_at`／`set_page_size`／`comment_limit`；2a 起依 `(repo, issue)` 存留言（`deliver(..., page=)`）；2c 起 `read`／`check` 跨頁，`set_page_error(issue, error, *, repo=…)` 對單頁注入錯誤。src 裡沒有任何模組用到它，只有測試（D-35）。
- **`github.py`**（746 行；672）：PR-1 的 rate limit 分辨與「頁滿」探測照舊。2c：`_refusal_message(resp, url)`（`_request` 的 403 訊息抽出來，`_request` 與列表共用）、`_listing_failure(resp, url, text)`；`check`、`read`、`enumerate_conditional`（含後續分頁）的列表以 `allow_refusal=True` 呼叫 `_request`，404／410／非 rate limit 的 403 變成 `PageUnavailableError`。`read` 與 `check` 對 `pages_to_read` 的每一頁以 `page_base` 為起點照單頁規則讀；只有退役頁的 `PageUnavailableError` 被略過（`read` 回 `warnings`，`check` 不警告），現頁照舊往外丟。`check` 的 ETag 與 `_scan_since` 的 key 是每頁一份（`repo#issue|scope`，從頭讀模式另加 `|unread`）。`enumerate_conditional` 仍是單頁介面。
- **`state.py`**（330 行；286）：私有 `_pages_from_json(raw, main)`、`_pages_to_json(pages)`；`pages` 是 `None` 時不寫鍵；`save_many` 對檔案裡每一個 key 都經 `_pages_to_json`（存別的 key 不洗掉這個 key 的 `pages`）。公開方法不變。
- **`channel_config.py`**（431 行；379）：`ChannelRef.retired`；`channels()` 照 C-6 解析 `retired`，形狀不合是 `ChannelConfigError`；`entity_for`／`entities` 帶進 `Entity.retired`。
- **`registry.py`**（429 行；385）：PR-1 的 `RegistryCounter`（`comment_count() -> int`）。2b：`ACTIONS = ("register", "unregister", "rollover")`、`Action.from_issue: int | None`（JSON 鍵 `from`）、`rollover_comment(channel, backend, issue, from_issue) -> str`（一行 JSON，鍵序 `schema, action, channel, backend, issue, from`）；`parse_comment` 對 `rollover` 要恰好六鍵，`register`／`unregister` 帶 `from` 是 `unknown fields: from`。
- **`registry_rules.py`**（新，158 行）：註冊簿規則的唯一一份：`rebuild_channels(comments, backend_names)`（依 `(created_at, id)` 套用；`rollover` 的表照設計 §1.2，競態的第二頁記成 `side`）、`render_channels`、`report_text`、`CONFIG_VERSION`。只 import 標準庫與 `registry`。
- **`registry_rebuild.py`**（236 行；301）：規則搬去 `registry_rules` 後只留 `load_backend_names`、`Rebuilder`、`main` 與環境變數；`RebuildSummary.posted`（實際貼出的回報）；引用某則留言的回報，留言串裡已有一模一樣的本文就不再貼（C-25）。從 `registry_rules` import 的三個名字與 `CONFIG_VERSION` 照樣可以從這裡 import。
- **`client.py`**（211 行；205）：`ReadBatch.warnings`，收集各頻道 `ReadResult.warnings`（依頻道名排序）；不寫 stderr。
- **`log_cache.py`**（319 行；267；這裡是 #542 當時的樣子，版本與 `sync` 簽名後來由 #1090 改過，見下面「`log` 的查詢範圍」）：`LOG_CACHE_VERSION = 3`；`LogCache.sync(backend, entity)` 簽名不變，對 `(*退役頁, 現頁)` 逐頁呼叫 `enumerate_conditional(page_entity(...))`，每頁自己的 `last_created_at` 與 etag 在 `pages`，每則訊息記 `page`，依 comment id 合併；`repo` 不同才整檔重建，entity 已沒有的頁，它的訊息丟掉；退役頁的 `PageUnavailableError` 經 `warn` 回呼警告並保留那一頁的狀態。頂層的 `last_comment_id`／`last_created_at`／`etag` 仍照寫、`sync` 不讀，與 `pages` 重複（D-36）。
- **`channel_cli.py`**（320 行；245）：2b：`channel delete` 在 `ensure_fresh` 之後強制 `store.fetch()`，再以私有 `_current_page_moved(registry, backend_names, name, local_issue)` 用 `registry_rules.rebuild_channels` 重算；本機的現頁已在重算的 `retired` 就不關、不註銷，exit 2。2c：`channel status` 的頁數＝`1 + len(entity.retired)`（註冊簿一列恆為 1）；私有 `_page_flags(backend, entity, now, token)` 對 7 天內（`FLAG_WINDOW`，以後端 `Date` 計）退役的頁各讀一次，旗標 `side`／`late`，查不到是 `unknown` 並 exit 2；`PAGES_UNTIL_ROLLOVER` 已刪。
- **`cli.py`**（857 行；837）：PR-1 的 `channel` 轉交與 `cmd_send` 的 ≥2000 警告照舊。2c：`CAPABILITIES = ("paged-read",)`，`--capabilities` 由 `_CapabilitiesAction` 印一行後 exit 0（`--version` 不動）；`read` 在印訊息之前把 `ReadBatch.warnings` 逐則經 `_warn`（加 `Warning: `）寫到 stderr。
- **依賴方向**（2c 後，main `4a38d72`；逐檔 grep `from angareion…`／`import angareion…`，含上面 #468 一節的邊）：
  - `messages → ∅`（只有 `ainame`、標準庫、`yaml`）；`transport → ∅`；`config → messages`；`decision → messages`。
  - `backend → {config, messages}`；`state → {backend, config}`；`channel_config → {backend, config}`；`log_query → {backend, messages}`；`log_cache → {backend, config, messages}`；`client → {backend, messages, state}`；`github → {backend, config, messages, transport}`。
  - `registry → transport`；`registry_rules → registry`；`registry_rebuild → {registry, registry_rules}`。
  - `decision_cli → {backend, config, decision, log_cache, messages}`；`message_output → messages`；`log_cli → {backend, config, log_cache, log_query, message_output, messages}`；`channel_cli → {backend, channel_config, client, config, messages, registry, registry_rules}`。
  - `cli → {backend, channel_cli, channel_config, client, config, decision_cli, github, log_cli, message_output, messages, registry, state}`。
  - 沒有環；`registry_rules` 不 import `backend`、`channel_config`、`registry_rebuild`；`channel_cli`、`decision_cli`、`log_cli` 不 import `cli`。PR-3 要加的邊（`fake_backend → {backend, messages}`（3-0）、`rollover → {backend, messages, registry, registry_rules}`（3b）、`client → rollover`、`channel_cli → rollover`（3c））見設計 §8.2 與 §6.4，各子 PR 合上時再搬進本節。

### angareion `log` 指令拆分（#1094）

`cli.py` 現為 814 行；`log_cli.py` 負責參數與查詢指令，`message_output.py` 負責共用輸出，依賴方向見上。行為與 help 不變。

### angareion `log` 的查詢範圍（#1090，PR #1093；設計是 #1090 的留言；決定 D-1090-1）

抓取範圍跟著查詢範圍走，不再每次抓整段歷史。依賴方向不變。

- **下界 L**（`log_query.lower_bound`，純函式，時間由呼叫端給）：`--all`＝無下界；`--around`／`--thread`＝錨點 ULID 時間−72 小時，另給 `--since S` 時是 min(S, 錨點−1 小時)；`--since S`＝S；只給 `--until U`＝U−72 小時；都沒給＝現在−72 小時。`--all` 與 `--since` 互斥。算出的下界早於 1970 年或溢位時，視為沒有下界，不印 Notice。L 是預設選的（或錨點查詢）時 stderr 印起點。
- **`messages.ulid_time(value)`**：ULID 裡的時間（寄件端時鐘），只用來定抓取範圍；解不出回 `None`。
- **`LogCache.sync(backend, entity, since=None)`**：`since`＝L，`None` 是全部（`decision_cli` 用這個預設）。回傳只含收到時刻不早於 L 的訊息。
- **快取版本 4**（讀 3 與 4，寫 4）：`pages[issue]` 多 `covered_since`（這一頁的列舉涵蓋到多早，`null`＝全部；版本 3 沒有這欄，即全部），只由請求決定，不從鏡射內容推。已涵蓋就增量，否則從 L 重列。每列完一頁就寫檔。舊版程式讀到 4 會整個重抓並寫回 3：多花請求，不會少給。
- **退役頁**：`L ≥ 退役時刻＋RETIRED_READ_GRACE` 的頁不發請求，狀態保留；`--all` 與 `decision` 仍讀。
- **程式呼叫端**：`pmo/adapters.py` 的 `Angareion.log` 沒給 `since` 時補 `--all`（重建要全部）；`aicomm backfill` 的近期查詢固定帶 `--all`（單一頻道、人工補登），`aicomm` 不解 ULID 時間。

### angareion 額度記帳（#598；已 merge，PR #599）

決定見 decisions D-40。設計與兩輪結構審查在團隊目錄（不在 repo）；使用者說明在 README。

- **`usage.py`**（182 行）：每次經共用 transport 送出的 GitHub REST 請求記一筆到本機檔。`UsageRecord`（v1；只有白名單欄位：`version`、`at`（時刻）、`identity`、`command`、`method`、`path_class`、`status`、`conditional`（布林：這次 request 有沒有帶 `If-None-Match`）、`ratelimit_used`（回應的 `x-ratelimit-used`，沒有就不輸出這一欄））、`UsageLog`（Protocol）、`NullUsageLog`、`FileUsageLog(state_dir, *, max_bytes, max_line)`、`UsageTransport(inner, *, log, identity, command, clock)`（包一個 `HttpTransport`，自己也是 `HttpTransport` 的形狀）、`path_class(url)`、列舉值 `COMMANDS`／`METHODS`／`CLASSES`、`MAX_LINE`。不記 URL、query、token、body、例外文字；記帳失敗不改變原請求的結果。
- **注入點**：只有一處，`cli.main` 在 `resolve_identity` 之後把 `transport` 包成 `UsageTransport`（`ANGAREION_USAGE` 未設／空／`on`／`1` 才包），GitHub backend 與 registry client 共用同一個。不經 `cli.main` 直接建 client 的函式庫用法不記。
- **依賴方向**（接在上面 #542 的清單之後新增的邊）：`usage → transport`，另外只依賴 `ainame`（`is_valid`）與標準庫；`cli → {usage, transport}`。`usage` 不 import `cli`、`config`、`state`、`backend`、`github`、`registry`；`github`、`registry`、`transport` 不 import `usage`。沒有環。
- **本機檔案**：`<state_dir>/usage/requests.jsonl`、`requests.jsonl.1`（上一代）、`requests.lock`。與 cursor／wait 檔分開，不分身分（一個狀態目錄一份）。關閉時不建立任何檔。
- **`scripts/angareion_usage.py`**（82 行）：離線彙總腳本，repo 第一個 `scripts/` 下的檔；只用標準庫、不 import `angareion`／`ainame`、不進套件、沒有 entrypoint。它自己留一份列舉值與身分樣式，由 `tests/unit/test_angareion_usage.py` 鎖住與寫端（`usage` 的列舉值、`ainame.is_valid`／`ROLES`／`MAX_LEN`／`TEAM_MAX_LEN`）一致。

### angareion 附圖送出（#1033；`send --image`）

設計全文在 `docs/design-notes/1033-send-image.md`（對應 #880 定稿）；決定見 decisions D-1033-1。

#1074（已實作，`docs/design-notes/1074-image-100.md`、D-1074-1）：上限 100；`check_images`（取代 `load_images`）先全部檢查、只留 `CheckedImage(path, ext, sha256)`；`upload_images` 逐張重讀、比 sha256、上傳，限流最多重傳 3 次、傳輸例外／`5xx` 最多 2 次，重傳等待整批 ≤ 900 秒，相鄰兩張停 1 秒（`sleeper`、`now`、`report` 由 `cli` 注入）；`whole_seconds` 已由 `github` 搬到 `transport`（`github` 與 `images` 共用）。下面是現況。

- **`images.py`**（新）：`check_images`、`CheckedImage`、`has_unclosed_fence`、`append_image_lines`、`verify_private_repo`、`upload_images`、`ImageSendError(BackendError)`。常數 `MAX_IMAGES = 100`、`MAX_IMAGE_BYTES = 10 MiB`、`UPLOAD_TIMEOUT_SECONDS = 120.0`、`RATE_LIMIT_RETRIES = 3`、`TRANSIENT_RETRY_DELAYS = (2, 8)`、`MAX_TOTAL_WAIT_SECONDS = 900`、`UPLOAD_SPACING_SECONDS = 1`、`ASSET_URL_RE`、`PLACEHOLDER_ASSET_URL`。上傳 POST 只在 `upload_images` 內重傳（用同一份 bytes）；請求標頭用 `Authorization: token`，不跟重導向（沿用 `DefaultHttpTransport`）；貼留言與查 repo 不重傳。
- **`github.py`**：新增 `UncertainPostError(BackendError)`；`_request` 加 `uncertain: bool = False`（僅 `send` 的 comment POST 傳 `True`）；`send` 的 `5xx` 拋 `UncertainPostError`（訊息不變）。
- **`rollover.py`／`client.py`**：`PageWriter.write` 與 `Angareion.write` 加選用 kwarg `expected_repo: str | None = None`；僅 W-9 `MISMATCH` 觸發 `_refresh` 後檢查 `e.repo != expected_repo`。
- **`cli.py`**：新增 `EXIT_UNCERTAIN = 6`（結束碼 `5` 由 `ImageSendError.exit_code` 帶出，僅 `--image` 使用）；`send` 加 `--image PATH`（可重複），帶圖段落收在 `_send_with_images()`；純文字路徑不變。`aicomm send` 不轉 `--image`。
- **新增依賴邊**：`images → {backend, config, messages, transport}`；`cli → images`。`github`／`client`／`rollover` 不依賴 `images`。

## agora TUI 背景同步（#491；設計中，PR-1～PR-3）

設計：`docs/design-notes/491-tui-background-sync.md`；決策 D-38。

- 啟動順序是 `setup → reload → 起背景同步`；背景同步是子行程 `python -m agora.sync_child`，由 `tui_sync.BackgroundSync` 起、讀（本單沒有停止，D-38），不經 `cli.main`（與 `background`、`round_child` 同一做法）。`tui` 不 import `sync_child`，只用 `tui_sync.child_argv()`。
- 子行程協議：stdout 的 warn 行以 `[agora] ` 開頭；最後一行 `AGORA-SYNC {"offline": bool}`（exit 0）或 `AGORA-SYNC-ERROR <型別>: <訊息>`（exit 2）；中斷是 exit 130（解讀成失敗）。解讀只在 `tui_sync.parse_outcome`；兩個前綴在 `sync_child` 與 `tui_sync` 各寫一份，由測試鎖住一致。
- `store` 新增的公開介面：`sync_due(paths)`（節流的唯一判斷，`sync` 也用它）、`OFFLINE_NOTE`。
- 執行緒規則：UI 只在主執行緒更新；執行緒只經 `call_from_thread`，主執行緒上不呼叫它（同執行緒會丟 RuntimeError）；執行緒裡算列（`tui.build_rows`）用自己的 `Index`，不碰 `self.index` 與 widget。

## agora sync 的缺失確認（#600；已 merge，PR #601）

決定見 decisions D-41。只動 `store.py`，沒有新的模組邊。

- **呼叫鏈**：`sync`（完整列表的分支）→ `Index.unmark_missing(已標記但不再是候選的)` → `_confirm_missing(paths, drive, index, pending, say)` → `{really_gone → _directed_look → Drive.list_one → Drive._run, Index.add_missing}`；之後 `_index_outbox` → `_write_unfinished` → 寫 `last-sync` 的順序不變。`sync` 自己不再跑 look 迴圈；「這一輪問誰、問到哪、落盤、游標、診斷行」在 `_confirm_missing`，判斷仍只在 `really_gone`。
- **狀態檔**（`<state>/`，與 `last-sync`、`unfinished.json` 同層）：`missing-look`（游標：最後問過的 ULID；丟了或壞了只是從頭輪，沒有正確性後果）、`missing-look.lock`（非阻塞 `flock`；同時只有一個行程在問，其他的這一輪略過）。`cloud_missing` 表的 schema 與 `_INDEX_TABLES` 沒變。
- **設定**（都走 `_env_positive_int`：沒設或空字串視為未設、用預設值；不是整數或不是正數才是 `StoreError`）：`missing_looks_max()`（`AGORA_MISSING_LOOKS`，預設 `MISSING_LOOKS_MAX`＝30）、`missing_look_budget()`（`AGORA_MISSING_LOOK_SECONDS`，預設 20；只在兩筆之間檢查，已開始的一筆會做完或逾單筆 timeout，不是硬上限，預設下最壞約 20＋10 秒）、`look_timeout()`（`AGORA_LOOK_TIMEOUT_SECONDS`，預設 `LOOK_TIMEOUT_S`＝10）。前兩個只在有待確認的候選時讀；`look_timeout()` 在 `_directed_look` 的 `try` 之外讀，壞值不會被歸成「查不到」。時鐘是可替換的 `_tick()`。
- **timeout 的範圍**：`Drive._run(..., timeout=None)`、`Drive.list_one(ulid, *, timeout=None)` 預設不限時；只有 `_directed_look` 帶 `look_timeout()`，所以所有經 `_directed_look`／`really_gone` 的「還在不在」判斷都有（`store` 的 upload 存在檢查、`_recreated_by_us`、purge 失敗後的確認；`cache` 的 `--not-exist-delete`／`--not-exist-upload`、plain push 的略過路徑（#789，已實作；D-68）與對 `sessions/` 本身的那一筆；`cli` 的一處）。逾時是 `StoreError`（`returncode=None`）→ `folder_state` 的 `failed`，不是 gone。其餘直接呼叫 `list_one` 的地方不帶 timeout。
- **診斷**：只經 `say`（預設到 stderr），只在有候選留到下一輪、或別的行程拿著鎖時各一行；不進 stdout。
- **讀不懂的單查回應（#607，已實作，D-48）**：`Drive.list_one` 是邊界——rclone rc=0 但輸出不是檔案清單的 JSON 時丟 `StoreError`（不是 `ValueError` 等），所以 `_directed_look` 回 `failed`、`really_gone` 回 `False`（根 ID 已設定時；未設定的 bootstrap 例外見設計 C-5，所以 `cli._lost_in_cloud` 保留 `except`）。「不存在」仍只有 rc=3／`directory not found`。非 UTF-8 的輸出由 #634 處理（D-53，設計提案 v3，未實作）：設計上 `_run` 的解碼失敗是 `StoreError`（`returncode=None`）、`seen_current` 的 `except` 刪除。整份列表的讀不懂由 #633（D-52，設計 v2）處理：`list_sessions`／`list_sessions_with_ids`／`folder_ids` 讀不懂（含 0 位元組）一律 `StoreError`，同步走既有離線分支、垃圾桶佇列不被擋。詳見 `docs/design-notes/607-unreadable-look-response.md`。

## agora continue 的開啟單查（#602 (a2)；PR #606 已 merge）

決定見 decisions D-42；設計 `docs/design-notes/602-continue-directed-look.md`（v7，經非作者確認；實作 PR #606 已 merge）。沒有新的模組邊（`cli → store`）。

- **呼叫鏈**：`cmd_continue` → `store.Index(paths)`（原本就有的那一次）→ `_refuse_cross_agent_source` → `store.seen_current(paths, index, ulid)` → `{queued_for_trash, outbox_folders, Index.row／cloud_has（SELECT）, md5_file, Drive.known_root, _directed_look → Drive.list_one, folder_state, raw_complete}`。回 header → 對這一份 header 做 cross-agent 檢查，之後 `_refuse_unreadable_raw` → … → `_start_child` 都用這一份；回 `None` → `cli._presync`（寫回前的定向刷新，`store.refresh_one`；#1044 起 `_sync_for` 已刪除）→ `_refuse_cross_agent_source` → `_refuse_if_gone` → `_header_for`。
- **`seen_current` 的界線**：不建構 `Index`、不呼叫索引的寫入方法、不下載、不寫檔、設定裡沒有 Drive 根目錄 ID 時不單查（`Drive.known_root()` 是 `None` 就回 `None`，不走到 `folder_id` 的建立分支）、不呼叫 `Drive.list_sessions`／`index_pending`／`kick_uploader`／`outbox_ulids`；`None` 的意思是「這裡不下結論」，不是「不在」。刪除判定仍只在 `_lost_in_cloud` 與 `sync`。`Index` 的建構本身可能有寫入（未 ready 時建表、版本不符時重建），那發生在 `seen_current` 之外、原本就有的位置。
- **沒有消除的**：觀察之後到 agent 啟動之間，Drive 或本機被別的行程改動的時間窗，與原本的路徑同等；「還在」只靠一次單查；這次開啟不做完整列表順帶的維護；raw 仍由子行程的 `fetch_raw` 照原本的做法取得（段消失時跟隨新版 manifest，header 與 raw 可能不同版，原本的路徑也一樣）。細節見設計 2.5。
- **設定**：沒有新的；單查的 timeout 是既有的 `look_timeout()`，值不合法照 D-41 往上拋。
- **診斷**：問過 Drive 而沒有定論（逾時或查詢失敗；讀不懂的回應也是同一句，D-48）、或本機狀態讀不到（`OSError`／`sqlite3.Error`／`ValueError`；其他例外不接）時，經 `warn` 各說一行（stderr）。
- **範圍外**：`show`、`edit`、`merge` 走 `store.refresh_one`（`show` 另把整輪交給背景，D-1044-1），`search` 走 `store.sync`／`store.sync_or_defer`；`recover_pending` 的完整列表不變（另開 #608）；`_directed_look` 其他呼叫端遇到讀不懂的回應已在 #607 處理（D-48）。

## agora sync 對本機未確認上傳版本的保護（#610；PR #614 已 merge）

決定見 decisions D-43；設計 `docs/design-notes/610-recall-miss-after-writeback.md`（v2；合併後的補記在該文件第 12 節）。只動 `store.py`（`sync`、`_local_ahead`、`Index.md5`、`pending_index_count`）與 `cli.py` 的 `cmd_search`，沒有新的模組邊、狀態檔或設定。

- **呼叫鏈**：`sync` → `index_pending` →（節流判斷）→ `kick_uploader` → `Index.known`（before）→ `waiting_ulids`（guard；一定在 before 之後）→ `Drive.list_sessions` → 分類（guard 跳過；用 before 比 md5）（未完成捷徑在 `index.drop` 之前問 `_local_ahead`——第一個詢問點）→ 下載 → changed 迴圈（下載並解析成功之後、`index.drop`／`index.put` 之前問 `_local_ahead → {waiting_ulids, Index.md5}`——第二個詢問點；為真、此刻不在 `waiting_ulids`、而 mirror 檔與索引列不同版時刪 mirror 檔）→ 缺失確認（候選排除 guard）→ `_index_outbox` → `_write_unfinished` → `last-sync`。
- **`_local_ahead` 的界線**：不下載、不寫索引、不寫 mirror；帶著 `waiting_ulids` 既有的 `.old-` 修復；不解析索引裡的 header。`True` 的意思是「這一輪不動這個 ulid」，保護不延續到下一輪。
- **沒有消除的**：`_local_ahead` 回答到寫索引之間沒有鎖；上傳確認之後才開始的同步若拿到舊列表，不在保護內；被保護而 mirror 不同版時刪檔，留下「有列無檔」到下一次完整同步（設計 R-1、R-2、R-5）；changed 迴圈裡下載成功但解析失敗的分支不經過詢問點（設計第 12 節）。
- **`search` 的訊息**：`store.pending_index_count(paths)` 大於 0 時 stderr 一行 `[agora] 索引未齊：…`；stdout、`--json` 與結束碼（0）不變。
- **範圍外**：「某個 id 剛關閉」的判斷與等待（sidecar；請求直接交給 MyLinuxPool 的 PM）；`pull` 的 `.done-` 窄窗是 R-3，另開 #613（設計 `docs/design-notes/613-pull-done-window.md`；本節的 `_local_ahead` 不管 pull）；召回查找的耗時（#611）。

## agora continue 開啟路徑的補存範圍（#608；設計已核准；已實作並合併：PR-1 #618、PR-3 #621、PR-2 #623）

決定見 decisions D-44；設計 `docs/design-notes/608-recover-pending-open-path.md`（v2.15，第 9 節為準；三個 PR 都已合：#618、#621、#623）。只動 `cli.py`（`main`、`recover_pending`、`_lost_in_cloud`、`cmd_continue`、`_write_pending`），`store.py` 不動，沒有新的模組邊、狀態檔或設定。

- **呼叫鏈（`continue`）**：`main` → `recover_pending(only=<目標>, report=<目標>)` →（只有目標自己的記錄）`_final_write` → `_write_target` → `_lost_in_cloud` → `store.really_gone`（單查）→ 說不在才 `Drive.list_sessions`（確認）→ 仍不在才 `store.sync` 找 rescue；之後 `cmd_continue` → `store.seen_current`（#602）。其他指令：`recover_pending(only=None)`，補全部。
- **`_lost_in_cloud` 的呼叫端**：`_write_target`（補存、最後一次寫回）與 `_refuse_if_gone`（`continue` 沒命中、`edit`）。答案不變，目標還在時不做完整列表。
- **界線**：被略過的記錄不讀內容、不改名、不寫；`recover_pending` 自己印提示，回傳的只有「目標那一筆這次沒補成」的原因（給拒絕訊息用；由獨立的可選參數 `report` 指定是哪一筆，與 `only` 互不依賴；`main` 經 `args` 交給 `cmd_continue`）；被擋時那筆記錄不動。對呼叫端的影響見設計 9.12。來源自己的記錄還在（沒人持鎖）時 `cmd_continue` 不開 agent（含 `--fork`、`--no-sync`）；`_write_pending` 不覆寫既有記錄；`_move_pending` 不取代既有檔（碰撞就先留著），補存與持鎖的最後寫回沒補成就把記錄名字改回原名（設計 9.13；與 C-4、C-5 同一個 PR，已合）；`_write_pending` 用 `link` 原子取名（設計 9.4）。
- **沒有消除的**：來源的補存一直失敗時，這個 session 的 `continue` 持續被擋（不加丟棄的路）；補存寫回了新內容的那一次開啟，目標在 outbox 裡，`seen_current` 不會命中（走節流同步）；只跑 `continue` 的使用者，別的 session 的記錄會留到下一個其他指令。
- **範圍外**：`search` 的節流同步與耗時（#611）；補存搬到背景行程；明確放棄一段沒補存的接續（後續另開單）。

## agora pull 對本機未確認上傳版本的保護（#613；設計）

決定見 decisions D-49；設計 `docs/design-notes/613-pull-done-window.md`（v2，`1c5acec`）。只動 `cache.py`（`pull` 的 `fresh`、`_pull_agora` 的兩個拒絕，以及一個模組私有的 `_waiting`），`store.py` 不動，沒有新的模組邊、狀態檔或設定。

- **判斷**：`ulid in store.waiting_ulids(paths)`——一般 `outbox/<ULID>`、可放回的 `.old-<ULID>`（既有）、`stage` swap 的 F1 殘骸（`outbox/<ULID>` 不在、`.old-` 在、`.tmp-/session.md` 是檔案；#640 設計中，見下一節）、上傳者認領中的 `.done-<ULID>` 都算「還沒被 Drive 確認」（`store.waiting_ulids`、`store._set_aside`；F1 由 #640 設計中的 `store._swap_remnants` 認）。在當下讀，不為批次快取（上傳者可以在批次中間認領）。
- **三處**：`pull` 的 `fresh`（與一般 outbox 一樣算「拉下」，不印「已經是新的」）；`_pull_agora` 的 `--not-exist-delete`（`還沒上傳，不能刪`，不做單查）；`_pull_agora` 的覆蓋拒絕（`還沒上傳，不覆蓋本機這一份`，不呼叫 `mirror_one`、mirror 一個位元組都不動）。
- **沒有消除的**：判斷回答到 `mirror_one`／`forget_local` 之間沒有鎖（與 D-43 R-1 同一個取捨）；上傳確認之後的 pull 若拿到舊列表仍會下載舊版（與 D-43 R-2 同類）；被拒絕的 id 要等離開 outbox 之後的下一輪才收到 Drive 的變化（殘留 `.done-` 只靠 sync 的 kick 自癒，見設計 R-7）；`stage` 崩在兩次 rename 之間（`.old-`＋`.tmp-`）時 `waiting_ulids` 看不到，那是本節當時的界線，由 #640 的 v5 設計處理中（未實作；見下一節）；`pull` 的覆蓋拒絕不問活著的 `continue`（既有，另案）。
- **與 #610 的分工**：D-43 管 `store.sync` 的 changed 迴圈與未完成捷徑（`_local_ahead`）；pull 不經過 `mirror_one` 的那條路，D-43 的程式一行都不動。主 spec 不改：`session-sync` 的「在 outbox……MUST NOT 被刪」本來就涵蓋 `.done-`。

## agora 對 `stage` 中途被殺（`.old-`＋`.tmp-`）的保護（#640；設計）

決定見 decisions D-51；設計 `docs/design-notes/640-stage-crash-mid-swap.md`（v5，`041280e`）。動 `store.py`（`stage` 的第一步與故障點、`_swap_remnants`／`_finish_crashed_swap`、`outbox_folders`／`waiting_ulids`／`_index_outbox`、docstring）、`background.py` 的一行、`cli.py` 的 `delete` 兩行；沒有新設定、新狀態目錄或新公開名。`waiting_ulids` 仍是「還沒被 Drive 確認」的唯一定義。

- **形狀**：`stage` 的兩個 rename 之間被殺 → `outbox/<ULID>` 不在、`.old-`（前一版）與 `.tmp-`（這次 stage 已寫完的新版）都在；`.tmp-/session.md` 在寫入＋fsync 之後才進 swap，所以 `.old-` 在時 `.tmp-` 是完整版。這叫 F1。
- **讀者只回報**：`waiting_ulids` 含 F1；`outbox_folders` 指到 `.tmp-`；`outbox_ulids` 只有真正的 `outbox/<ULID>`；`_index_outbox` 用 `outbox_folders`，非節流的 sync 在跳過下載後把 `.tmp-` 的最新版寫進 mirror／索引。plain `.old-`（沒有 `.tmp-`）的放回仍是既有的 `outbox_ulids` 行為，不動。
- **writer 補完**：只有 `stage` 的第一步；F1 → `.tmp-` 改名 `outbox/<ULID>`、清 `.old-`，之後照常。完成判斷是「只有 `.tmp-` 已不存在且 `outbox/<ULID>` 是目錄」才算另一個 finisher 完成；`outbox/<ULID>` 是目錄、`.tmp-` 還在 → `StoreError`、不動 `.old-`／`.tmp-`（J-640-4 的 M-1；只保護那一次呼叫，見下一個項目的 M-1 限制）。
- **delete 與背景**：`cli` 的 `delete` 一併清 `.old-`／`.tmp-`；`background._waiting` 改用 `store.waiting_ulids`。
- **已知限制**：沒有下一次寫回時 F1 停在 waiting，上傳器與 `push` 不送它（非節流的 sync 才會把最新版索引到 mirror；節流中不跑 `_index_outbox`）；沒有 writer 鎖（其他 F／O／T 寫入者與同 ULID 的並行 `stage` 不在本設計）；`restore_done` 把舊 `.done-` 放回 `outbox/<ULID>` 會遮住 F1（M-2：本機版本未送就丟、Drive 收到舊版）；M-1 的 `StoreError` 只保護那一次呼叫（`outbox/<ULID>` 被別的版本佔住時，下一次 `stage` 會刪 `.old-`／`.tmp-`，後果與 M-2 同型）；`cloud_missing` 的 rescue 會清掉 `.old-`／`.tmp-`、不保留 `T`（M-3）；T-only／partial `.tmp-` 仍是既有未處理；F2／F4 不改。另開 d 的清單在設計第 8 節。
- **證據**：副本原型的 12 個探針與第 6 節的既有測試（27 個單元檔 1229 passed；integration 的 `test_pull_push.py` 因 opencode 2.x 的整合指令跳過）在設計 1.3、6；真 Drive、macOS 未驗。

## agora 整份 `sessions/` 列表讀不懂的回應（#633；設計 v2）

決定見 decisions D-52；設計 `docs/design-notes/633-unreadable-listing-response.md`（v2）。只動 `store.py` 的三個列表方法與 `upload_batch` 確認階段的一句話，另加主 spec 一句（J-633-1）；沒有新模組、新設定、新公開名；一個實作 PR。

- **邊界**：`Drive.list_sessions`／`list_sessions_with_ids`／`folder_ids` 的「讀回應」處——rc=0 但回應不是它讀的形狀（**0 位元組**、非 JSON、不是 list、元素不是 dict、該方法讀的欄位缺或型別不對、`RecursionError`）→ `StoreError`（`returncode=None`、固定訊息、不含輸出與 `directory not found`）；解析結果必須是 JSON list；真的 `[]` 是空結果，不是讀不懂。`_run`、`folder_id()` 的 bootstrap 不動；`None` 仍只代表沒有 `sessions/`；`list_one` 不改，且與這三個方法**不共用 reader／訊息**（理由在設計 3.1）。
- **不擴大嚴格度**：只收斂兩類：讀的動作丟 `ValueError`／`TypeError`／`KeyError`／`AttributeError`／`RecursionError` 五種例外，或解析結果不是 JSON list（含 0 位元組）；`_md5` 的寬鬆值域、`IsDir`／`ID`／`ModTime` 的型別、重複的鍵不新增檢查（D-48 的 J-7 只收斂一半）。
- **呼叫端**：`sync`（離線分支；標記／游標／staging／`unfinished.json`／`last-sync` 不動；`strict=True` 拋，`search --strict` 在 CLI 是 C-4 訊息、exit 2、stdout 沒有結果）、`delete_session`→`process_trash_queue`（每筆接住、下一筆照做）、`cli._lost_in_cloud`（`False`）、`migrate`（`MigrateError`）、`upload_batch`（更新留 outbox、新 id 照送；`folder_ids` 失敗 → 補查失敗＋fail-closed）、`pull`／`push`（每個 id「連不上 Drive」，不再把後面的 id 讀成雲端沒有）都不改程式；`upload_batch` 確認階段多一句區分 StoreError 與 `None`。`delete` 開頭 sync 走離線分支，本機刪除與入佇列仍完成（T-16 列入驗收）。`{}` 與 0 位元組不再被讀成空列表（今天會讓 `_lost_in_cloud` 回「已刪」、`pull --not-exist-delete` 在 root 設錯時刪本機副本）。
- **範圍外**：`_run` 的解碼（#634，D-53；見下一節）、`folder_id()` 的設定檔／根目錄解析、`_md5` 的嚴格度、`list_one` 的 0 位元組（已知限制，設計 3.1／R-9）。
- **測試**：新測試檔＋17 個既有單元檔（設計 6.2 的 654 passed 基準）＋完整 `tests/unit`；主 spec 補一句（J-633-1，設計 10.2）。真 Drive、macOS 未驗。

## agora rclone 輸出的解碼（#634；設計提案 v3，**未實作**）

決定見 decisions D-53（設計提案 v3）；設計 `docs/design-notes/634-undecodable-reply.md`（v3；作者模式，待非作者限縮確認）。設計上只動 `store.py` 的 `Drive._run` 與 `seen_current`（死碼）＋三處 docstring、`cli.py` 的 `_lost_in_cloud` 註解；沒有新模組、新設定、新公開名；一個實作 PR。下面是設計的樣子，不是現在的程式。

- **邊界**：`Drive._run`（唯一的 rclone 轉接層）改成 bytes 模式（`capture_output=True`，不帶 `text`），兩個流各自 `decode("utf-8")`；**stdout 一律嚴格**——解不開就丟 `StoreError`（`returncode=None`、固定訊息、不含輸出與 `directory not found`、`from None`；rc 是 0 或不是 0 都一樣）。
- **兩個流的嚴格度不同**（J-634-4）：rc=0 時 stderr 不讀——成功的讀取與 copy／purge 不因為 stderr 的一行壞字被當失敗；rc≠0 時 stderr 也要嚴格，解不開＝`StoreError(None)`＝沒有答案，所以 rc=3＋非法 stderr 不是「不在」（設計上 `_directed_look` 是 `failed`、`really_gone` 是 `False`、`_push_chunked` 的前置檢查不重傳、`delete_session` 走 purge 失敗的再確認、`sync` 走離線分支、`upload_batch` 留在 outbox）。一般 rc≠0（兩個流都解碼得出來）的 `returncode` 照舊；「不在」仍只有 rc=3／`directory not found` 一個來源（#607、#633 不變）。
- **死碼**：設計上 `seen_current` 的 `except (ValueError, TypeError, KeyError, AttributeError)` 刪除（`known_root()` 已保證根 ID 設定好、`_directed_look` 只會丟 `StoreError`；#607 J-11 的兌現）與 docstring（`store.py:1783-1786`）同步；`cli._lost_in_cloud` 與 `cache._fresh_drive` 的 `except ValueError` 保留（bootstrap／根目錄列表的 **JSON** 讀不懂）；只有 `cli._lost_in_cloud` 的註解拿掉「非 UTF-8 的輸出」（`cache._fresh_drive` 沒有那樣的註解、`cache.py` 不動）。
- **呼叫端**：15 個 `_run` 呼叫點、16 個接手處，設計上都不改程式（完整清單只在設計 2.2／2.3）；預期的行為變化是 `continue` 的單查警告從「回應讀不懂」變成「查詢失敗或逾時」（結果一樣是完整同步），以及 `sync`／`pull`／`push`／`migrate`／垃圾桶佇列／`upload_batch` 從「整輪中斷」變成既有的失敗語意。
- **範圍外**：其他 `text=True` 的子行程（`tui.py:2281`／`tui_sync.py:84` 已用 `encoding="utf-8", errors="replace"`；`agents/claude.py`、`orphan_guard.py` 不是 rclone）、**`tui.py:754-755` 的 `rclone config create`**（是 rclone 但不經 `_run`，依 J-634-3 不納入、不開單）、設定檔本身的解碼（不經 `_run`）、主 spec（J-634-1 不改：`local-first-writes:65` 的「輸出讀不懂」與「退出碼非 0」已涵蓋）。
- **測試**：設計上的新測試檔 `tests/unit/test_undecodable_reply_634.py`（真的非法位元組，不靠 locale）＋三處既有測試換接縫（`test_t4b`、`test_c7_unreadable_response` 的 `NON_UTF8` 格與它的 import、`test_list_one_607.py` 的常數）＋完整 `tests/unit`。真 Drive、macOS 未驗。

### #652 pmo 看門狗（設計提案 v3，待非作者審查）

`teammsg` 區分正式 ack 與綁定 ticket 的 PM 活動；`due` 統一決定 poke／升級時間，`tick` 在 team lock 內重驗 claim，`teamstate` 驗證共享欄位。J-652-1～12 已裁：本 repo `dispatch`、`open`、`cli`、同單比較模組與 skill 納入，活動下界為 `received_at`；MyPMO 後續 PR（m1-86）須補清活動欄位並先部署，本 repo PR 不得在它合併部署之前合併（#615 已合併但不含清除）；PMO 待確認跨 repo 欄位契約及部署安排。完整契約見 `docs/design-notes/652-watchdog-pm-activity.md`。

## aicomm 同機送信（#653，PR A 已實作；PR B 見 #661）

單一 `--to` 且沒有任何 `--mention` 時，目標在本機 sidecar 為 idle／running、ready 版本及身份相容且同 uid 存取檢查成立，走本機 spool；其餘走 Angareion。PR A 的非 wait inbox 每次讀兩來源；wait 以子行程執行 `angareion wait` 等遠端、父行程每秒輪詢本機，本機先到即終止子行程並輸出；發布後 poke 失敗或發布結果未知 exit 0、不重送。共用檔案契約（先建 `messages/`、後寫 ready；只有 ready 無 `messages/` 無效）、留痕及部署限制見 `docs/design-notes/653-local-delivery.md`、D-55；PMO 的讀取與帳本是後續 PR B，尚未實作。

## PMO 疑似派工事件（#662；設計提案 v2）

`inbox` 依設定的頻道與秘書身分及字串規則分類，既有前置分流與 `is_call` 後輸出疑似派工事件交 PMO 判讀；`ledger` 持有去重與帳本，不自動建單。PR 1 增加事件與 skill 說明，PR 2 更新 harness；PR 1 部署後才能合併 PR 2。跨 repo 無執行期依賴，同步責任與限制見 D-57 及 `docs/design-notes/662-suspected-dispatch.md`。

## #660 PMO 送信後叫醒（設計提案 v3，待非作者審查）

`pmo send` 送出成功後，Mac team 用既有 `pmo.ops.poke` 叫醒，worker team 印一行交由 MyPMO 叫醒的說明；不建立 PMO ready。 send 的 log 與 team state 記錄成功後才處理叫醒；`pmo reply` 及各埠不改。404／409 印預期資訊，連線等結果未知印警告；不重送，`--no-ack` 不取消叫醒。PMO spool 讀取與共用游標移至 #661；已知送信逾時限制及部署前提見 `docs/design-notes/660-pmo-local-delivery.md`。

## #663 aicomm 職責拆分（設計提案，待非作者審查）

`cli → {inbox, local_send, exit_codes, sidecar_link}`；兩個新協調模組依賴 `exit_codes`／`protocol`／`spool`，不反向 import CLI；`spool → protocol`，`exit_codes` 是退出碼的單一來源。PR 2 完成後 CLI 已不直接 import `protocol`／`spool`。CLI 持有解析、遠端後援和既有共用叫醒，以窄 port 注入；inbox 管雙來源收件及 wait，local_send 管本機選路與發布。兩個實作 PR 依序處理 inbox、local_send；持久格式與行為沿用 #653。契約、測試接縫及風險見 `docs/design-notes/663-aicomm-split.md`；尚未實作。

## #704 aicomm 的 sidecar 共用層（已實作並合併：PR #716）

`cli` 與 `direct` 的 sidecar 答案解析與跨機分類抽到新模組 `sidecar_api.py`。模組與職責：

| 模組 | 職責 |
|---|---|
| `sidecar_api.py`（新） | sidecar 兩個端點（`GET /agents/<id>`、`POST /agents/<id>/poke`）的共用字彙與答案讀法：`answer_fields`、`error_code`、`agent_state`、`state_reason`、`poke_payload`、`classify_lookup`、`classify_poke`；純函式、只依賴標準庫；不含傳輸、timeout、exit code、outbox。 |
| `cli.py`（改） | 保留組裝、`_request`／`urllib` 傳輸、本機／跨機流程、`wake:` 行、exit code；解析與分類改用共用層；保留測試接縫。 |
| `direct.py`（改） | 保留 `http.client` 傳輸（先 `connect()` 再寫）、outbox、`Result`、exit 5／6；解析與分類改用共用層；不 import `cli`。 |

依賴方向：`sidecar_api → 標準庫`；`cli → sidecar_api`、`direct → sidecar_api`；沒有環。C-8 的 AST 守門補上 `sidecar_api`（兩條斷言：`_aicomm_modules("sidecar_api.py") == set()`、`_outside_the_standard_library(_imports_in(_tree("sidecar_api.py"))) == set()`；不被反向 import）。direct 與 cli 的分類表刻意不同（#701 D4）：以 `PokePolicy`（direct：未知 409／5xx 是 `UNKNOWN`；cli：所有非 200 是 `WAKE_NOT_WOKEN`）與 `classify_lookup(unreadable=…)`（direct：`UNREACHABLE`；cli：`UNREADABLE`）注入，不複製。傳輸、timeout 常數、`wake:` 行、outbox、exit code 留在 caller；`poke_id` 留在 cli。peer 路徑對齊 `sidecar remote` 簽章不在本單（#701 B1 未驗，另開後續 d #714）。完整契約、轉紅對照與 tasks 見 `docs/design-notes/704-aicomm-sidecar-shared.md`；已實作（PR #716）。

## PMO 收信設計提案 #661

`pmo tick`／`pmo inbox read` 將以 PMO 專用佇列持久接收 spool 與遠端信；已提交的 Angareion 游標快照與遠端批次同交易，spool 用 #653 共用鎖與已讀格式。佇列保留各階段進度與 unknown，人工解決結果不明的送信。PMO 身分的遠端讀者限於這兩條路徑；直送信使用首次觀察時間，延遲與舊信風險、重建和復原詳見 [#661 設計](../design-notes/661-pmo-local-inbox.md)。提案待非作者審查，尚未實作。

## #679 同機送信覆蓋（設計提案）

`aicomm ready` 提議讓收件者自身啟動環境宣告 #653 spool 能力；sender 仍以 `local_send` 的既有安全檢查選路。啟動接線與部署確認由對應 repo 負責；PMO 使用 #661 讀者建立 ready。遠端 read／wait 不因 ready 節流；完整契約與驗證見 `docs/design-notes/679-send-routing.md`。

## #682／#683／#684 孿生壓縮前置能力（設計提案 v2）

`cli.py → {fingerprint, fork_ops, cas_edit} → {store, header, errors}`（無反向 import）。`agora capabilities --json` 提供無副作用離線能力探測（動態判定不硬編碼）；`agora fork session <id>`（#682）對含活躍 `continuing` 的來源取一致性快照（單次 `session.md`＋有界重試＋md5/size 驗證 `raw`）複製新 session 而不啟動 code agent，並與 `continue --fork` 共用 `fork_ops.build_fork_header`；`agora show session <id> --fingerprint` 與 `search --json --fingerprint` 的 `content_fingerprint`（#683）對 `claude`／`opencode`／`agy`／`codex`／`merge` 計算已持久化 `body` 的 `sha256:` 指紋（opt-in 計算不改 SQLite schema），unknown／merge-fork 明確拒絕／回 `null`；`agora edit session <id> --expect-tags`／`--expect-updated-at`（#684）於鎖外非節流遠端預檢（`strict=True, strict_missing=True`）與有逾時 per-ULID `flock` 下做 CAS（涵蓋 `edit` 與 `continue` 寫回 `_write_one`→`_save_continue` 持鎖重讀、不回寫覆蓋 `tags`），不符回 `EXIT_CAS_CONFLICT (6)`。詳細契約、三個 PR 切分與受影響測試見 `docs/design-notes/682-session-twin-primitives.md`、D-61；尚未實作。

## #695 跨機 session 租約（設計提案）

本人接受 best_effort，PM J-695-1～13 提議發布前定向檢查已有租約的 session；`upload_batch`／`push_mirror` 以函式內 import 接入 `lease.py`，沿用本機寫鎖和 outbox。受管更新比對既有 md5，無租約走既有路徑，離線依本機曾見記號分流。無原子保證；同身分重用、不同身分共用 outbox、租約釋放後舊 outbox 仍可覆寫，與 MLP 現行 C-5／C-26 不等價，接線前須協調。新 session 先租約未支援；完整契約、反例、測試與回退見 `docs/design-notes/695-cross-machine-lease.md`、D-62；尚未實作，待非作者審查。

## #880 unmanaged outbox 更新的 stale-base 守門與停止重試（設計 v6；PR-1～PR-3 已實作並合併）

`publish.refuse` 對 unmanaged `.update` 條目以條目 `base_md5` 比對雲端 md5（共用 `publish.version_verdict`，不用索引）；被拒（`stale-base`）的條目停放在 `outbox-parked.json`，背景上傳器與 `kick_uploader` 不再重試，前景 `push`／`push --all` 重新評估。依賴：`publish → lease → store`（不變）；新葉 `outbox_parked`（只依賴標準庫），`store`、`background` 依賴它，無環。細節與決策見 `docs/design-notes/880-outbox-stale-base.md`、D-880-1。

## #738 session 記憶層 `memrecall`（已實作：PR-1～PR-3b、PR-4 技能；#833 索引範圍）

新增獨立套件 `src/memrecall`（與 `aicomm` 同類），**不 import `agora`，只以子行程呼叫其 CLI**；`agora`、`aicomm` 與啟動管理程式不依賴它。完整設計與契約 C-1～C-25、C-D1～C-D6；PR 切分含 PR-1b（節流、schema_version、datetime 正規化） 見 `docs/design-notes/738-memrecall.md`。

- **依賴方向**：`cli → {retrieve, indexer, store, agora_cli}`（`agora_cli` 僅為建構並注入 `indexer` 的組合根；`cli` 不 import `graph`）；`retrieve → {store, graph}`；`indexer → {agora_cli, store, graph}`；`graph`、`store` 無依賴；#833 加 `scope → graph`，`indexer`、`retrieve`、`cli` 各加 `→ scope`；`agora_cli` 只用標準庫＋pyyaml（解析 agora 的 yaml header；datetime 一律正規化成 `…T…Z` 字串）。無環。
- **模組**：`agora_cli`（唯讀子行程包裝：列表 `--no-sync`、取內容 `show --local-only`〔#859 已實作；D-859-1〕；credscan 子行程包裝）、`store`（SQLite 單檔：`nodes`／`edges`／`chunks`＋FTS5，`meta.schema_version` 不符即重建，0600、不放 `/tmp`；PR-2 起 role 改存 `node_roles` 多 role 全存）、`indexer`（版本鍵增量、單輪 `show` 上限與 `deferred` 續取〔預設 20〕、刪除標記、credscan 閘）、`graph`（E1～E4 派生、無環保證、角色樹）、`retrieve`（`Retriever` Protocol＋`FtsGraph`）、`cli`。
- **公開介面**：指令 `memrecall = "memrecall.cli:main"`：`find`、`neighbors`、`index`、`status`；退出碼 0（含空陣列）／2 用法錯／3 記憶層不可用（fail-open）。技能 `skills/session-recall/SKILL.md`。
- **邊界**：圖索引是派生資料，可由 agora 內容完整重建，單向 agora→索引，永不回寫；memrecall 自己不寫任何 session、不加任何 tag（#462／D-29 的 merge 產物依既有決定帶 `role:R`，索引器容受）。agora 本身不新增指令與 header 欄位（可選 d 單：`search --json` 加 `parents`）。
- **#833 索引範圍（已實作；D-833-1）**：`index` 只對範圍（角色樹與／或指定 ULID）`show`；範圍由列表的 `tags`／`parents` 算（`scope.members`，軟刪節點當橋），範圍外不進索引，退出範圍以 `store.descope` 刪（只保留子節點指向它的 E1；**仍存在的**索引檔位元組也不留：寫入連線 `secure_delete=ON` 蓋頁面；`descope`／`hard_delete` 在刪除的同一個交易寫待清旗標 `fts_scrub_pending`，同輪（`run_index` 結尾）或下次開檔以 FTS5 `optimize` 合併段落、與清旗標同一個交易，不用 FTS5 的 `secure-delete` 選項、不設 SQLite 版本下限；**不在保證內**：每次刪除的交易期間 rollback journal（`index.sqlite3-journal`）含被刪原文、commit 後只 unlink 不覆寫；換範圍重建以 `os.replace` 換掉的舊檔；已釋出的檔案系統區塊、快照、SSD；沒有 `secure_delete` 的舊版本寫過的檔（含 main 上 #738 的 `--all` 索引以 `--all` 續用））；`meta.index_scope`／`index_scope_rule` 記範圍，換範圍重建；J-2 的規則切換點是 `scope.ROLE_RULE`。見 `docs/design-notes/833-memrecall-index-scope.md`。
- 範圍：以上都已實作並合入 main——#738 PR-1 #742、PR-1b #746、PR-2 #754、PR-3 #756、PR-3b #760（重建原子性、`index` 互斥、`status` 唯讀等）、PR-4 #761（技能）；#833 #836（`git log -- src/memrecall skills/session-recall`）。模組行數（main 736a6586，合計 1915；#859 後 `agora_cli` 191 行、合計 1930）見模組地圖。與 agora CLI 的契約由 #852 的契約測試（#856，`tests/unit/test_memrecall_agora_contract_852.py`）以真 agora 驗；#854 量得 plain `show` 每次約 60 s；#859 改 `show --local-only`、memrecall 不再觸發同步，索引新鮮度改由外部同步決定（設計，待實作；合併前在 2301 核對；D-859-1）。架構仍維持 D-65 的 A（12-19 再評估，見 decisions D-65）。總圖正本三節（模組地圖、依賴方向、公開介面清單）已同步列入 memrecall；本節是摘要。

## #744 遠端讀寫的期限與退避（PR-A／A2／B／C0、C1a～C1e、C1d-2、PR-D 全部已實作）

葉模組 `src/agora/deadline.py`（單一單調期限，只依賴標準庫與 `errors`；PR-B 已實作）與 `src/agora/backoff.py`（限流退避狀態 `<state>/rate-state.json`，只依賴標準庫，不依賴 `store`；PR-C0 已實作）。`DeadlineExceeded`、`RateLimited` 在 `store.py`。公開介面：`show session <id> --remote`（定向唯讀取得）、退出碼 11／13／14（已實作）與 12（限流，C1c 起已輸出）、標記行 `agora-deadline`／`agora-remote-*`（已實作）與 `agora-rate-limited`（C1c 起已輸出；C1d-2 起 `next=` 是被擋那一類的計時器，C-75，已實作）；`agora outbox status [--json]`（純讀的 outbox 狀態快照，模組 `outbox_status.py`；PR-D #849 已實作）。細節與契約見 `docs/design-notes/744-deadline-backoff.md`（PR-B）與 `docs/design-notes/744-backoff-status.md`（PR-C0、C1、PR-D）。12-16 重開複核：PR-C 拆成 PR-C0（先擋風暴：`store` 內部的限流判斷（不動 `classify`）、`rate-state.json` 單一計時器閘門在 `Drive._run`、窗內不新起上傳器且已在跑的上傳器結束、`lease_cli` 的 Drive 豁免閘門；沒有限流時逐位元相同、持續限流時結束碼不變，部分限流時同命令後半段被擋（已知差異））與 PR-C1（其餘，含 `classify` 新值、`_intent`、整庫列表嘗試戳），D-744-1。

**12-17 現況與 C1 定案**（原記 main fc68513e；下列已更新到 main 80ff4eab）：已實作 `backoff.py`、`store.Drive._run` 的閘門與回報、`store.RateLimited(RemoteStop)`（C1c 起掛 `RemoteStop`；`RemoteStop` 仍是 `StoreError` 的子類）、`store.rate_hold`、`background.RATE_LIMITED`、`lease_cli` 的閘門豁免。C1 新增五個模組（**已實作**：C1a `remote_words`、C1e `inflight`、C1b `exit_codes`／`remote_exit`／`show_remote`）：葉 `remote_words.py`（rclone 呼叫的純分類，字樣表自 `store.py` 搬出）、`exit_codes.py`（全部 `EXIT_*`）、`inflight.py`（state 目錄的在途鎖）；`remote_exit.py`（`RemoteStop` 的標記行與結束碼）、`show_remote.py`（自 `cli.py` 抽出，含 `local_outbox_state`）。依賴方向：葉 `deadline`、`backoff`、`remote_words`、`exit_codes`、`inflight` ← `store` ← `remote_exit` ← `show_remote`、`lease_cli`、`cli`；`cli` → `show_remote`；`session_writeback` → `exit_codes`；`remote_exit`（`utc_stamp`）、`cli` 與 `show_remote`（C1d 的 `validate_env`）也直接依賴葉 `backoff`；`show_remote`、`remote_exit` 不 import `cli`。`store.sync` 拆成薄包裝＋`_sync_round`。`agora lease` 的對外結果在 C1 不變。C1 依 PM 裁定（12-17）的順序 C1a → C1e → C1b → C1c → C1d → PR-D（12-17 PM 指示在 C1d 與 PR-D 之間加 C1d-2）；見設計文件「PR-C1／PR-D 重新核對」一節與 D-744-2。**12-17 C1 進度（main 80ff4eab）**：C1a～C1d 已合（#840～#844），**C1d-2 已合**（#847：`backoff.Hold` 加 `kind`、`at(kind)` 與 `until`：命令的機器行與人看行用被擋那一類的計時器，上傳器的兩行用寫入計時器；非 inline 的 `delete` 被寫入窗擋下也印 `agora-rate-limited upload`；沒有新依賴邊；C-75、D-744-3）；#744 剩 **PR-D**（**已合 #849，見下段**；最後一個；在葉 `backoff` 加公開的純讀入口 `Backoff.view(now) -> Lookup`〔`Lookup(source, record)`：`source` 是 `ok`／`missing`／`invalid`（即 `sources.rate_state`），`record` 是經 `_valid` 的有效記錄；一次讀檔、不看過期、不取鎖；`read_state` 改為私有 `_load` 的 `.record`，對外不變〕，`outbox_status` 經 `store.backoff_for(paths).view(now)` 取限流記錄與 `sources.rate_state`，不自己開該檔，沒有新依賴邊；C-76、D-744-4）。C1d 起的公開介面：前景的壞 `AGORA_BACKOFF_*`／`AGORA_RCLONE_*` 為 exit 1（`agora lease` 除外）、`capabilities.backoff_env`、讀取命令在 state 目錄建刪 `read-intent.d/<pid>-…`（讀取意圖，背景上傳器據此讓出）。

**12-17 PR-D 已合（#849，main 914e1cff）；#744 的實作面全部完成**（設計 `744-backoff-status.md` §9；D-744-4、D-744-5）：
- **模組**（行數是 main 914e1cff 的 `wc -l`）：
  - `outbox_status.py`（271）：`agora outbox status [--json]`，`cli._main` 在 `recover_pending` 之前早分派。
  - 新葉 `outbox_errors.py`（77，只依賴標準庫）：`outbox-errors.json` 格式的唯一定義。寫入者是上傳路徑的 `publish_results.ResultRecorder`（`flush` 的 `finally`），`store.py` 只加五個 `rec.failed` 登記點（淨 +7）。
  - 葉 `backoff` 加 `Backoff.view(now) -> Lookup`（`Lookup(source, record)`）與 `StateView.at(kind)`（與 `Hold.at` 同一規則）。
- **新依賴邊**（都是由上往下，無環）：
  ```
  outbox_status   → background, backoff, deadline, lease, outbox_errors, publish_results, store, exit_codes, errors
                    （store 只用 outbox_folders／Paths／now／backoff_for；不碰 Drive）
  outbox_errors   → （標準函式庫）
  publish_results → outbox_errors；lazy: store, lease, publish（三者都既有）
  fingerprint     → outbox_status, outbox_errors（只取 JSON_VERSION、FILE）；fingerprint 只被 cli lazy import
  cli             → lazy: outbox_status
  ```
- **公開介面**：
  - 指令 `agora outbox status [--json]`：結束碼 0／1／2，stderr 一行 `agora-outbox-status <N> entries snapshot_at=…`；`--json` 的 `v` 是 1。
  - `<state>/outbox-errors.json`（v1）。
  - `capabilities.version` 18（#744 當時的值；現為 20：#874 升 19，#918 升 20 並加 `fingerprint_reading_rev`）；#744 的鍵：`capabilities.backoff_state_file`、`backoff_scope`、`backoff_env`、`outbox_status_json_version`、`outbox_errors_file`、`remote_deadline_env`、`writeback_sync_deadline_env`；`cli.deadline_exit_code`、`rate_limited_exit_code`、`remote_offline_exit_code`、`remote_miss_exit_code`、`show_local_only_flag`、`show_fingerprint_local_only_flag`、`show_remote_flag`、`outbox_status_command`。
- **未驗與建議的後續**（真 Drive 限流字樣、`/proc/locks` 跨 pid namespace、sidecar 對 exit 12 與 `outbox status` 的使用、部署）：見設計 §9-11、§9-12。

### Angareion 首讀窗口（#775）

`config` 解析首讀窗口；`client` 決定窗口與明示 `--since` 模式，backend 先按原游標選頁，再套窗口。成功首讀為所有退役頁保存窗口下限，有位置的頁保留實際位置；既有游標選頁與 C-22 不變。GitHub 與 Fake 依必填模式區分明示 `--since` 和保存的時間游標。
