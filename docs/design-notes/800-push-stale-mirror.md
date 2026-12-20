# 800：mirror 比雲端舊時，`push` 不可把舊內容推上去

狀態：設計 v1.3（依 REVIEW-800-3 修中 5、低；PM 決定 J-800-2～7 採建議、J-800-8 切兩個 PR；作者模式，架構師親寫；待非作者審查者複審）。基於 main df7c9148 的讀碼、假 rclone 重現、一份副本上的原型實測（已還原；**原型是 v1 的早期方案，不是 v1.2／v1.3 的驗證**）。未連真 Drive、未讀真目錄。證據檔（不在 repo）：`/home/worker/work/MyAiStorage-team/m800/`。**複審者請直接核對 §9.3 處理表**（逐條列了改了哪一節、哪一條契約）。

## 0. 結論（保證收窄；X 是「盡力的本地版本比對」，不是 compare-and-swap）

1. **洞是真的、兩條分支都重現**（§1.2）。根因：`publish.refuse_mirror` 的 md5 比對有 `managed` 條件（`src/agora/publish.py:112`）。
2. **能做到的（方案 X，J-800-1 已由本人採用）**：mirror push 對 unmanaged session 做一次**盡力的本地版本比對**——雲端 md5 R 與 mirror md5 M 不同時，只有 R＝本機索引記的 md5 I 才放行；否則 exit 7、不覆寫、先備份再 pull。**只在「I 真的代表這台上次記錄的雲端版本、而且比對與上傳之間沒有競爭」時成立**；它不是原子 CAS：I 可被本機未確認的寫入或索引重建改寫，雲端也沒有 CAS。
3. **仍不保護**（§3.5；路徑 D 見 §3.6）：(a) mirror 被還原成舊版、雲端沒動；(b) 守門到上傳之間的 TOCTOU；(c) 路徑 D（outbox 更新條目的過期 base，實測雲端變第三版）——另單追蹤；(d) 讀 I 之前 I 已被寫成 R 而 M 被未協調地換回舊值；(e) 索引不可信時只是偏保守拒絕；(f) **檔案／索引交錯**（mirror 已換、索引尚未寫，之後索引寫入失敗或中止，K1）與 ABA／索引庫被替換（K2）——`BEGIN IMMEDIATE` 只序列化 SQLite 寫者，不序列化檔案替換。
4. **兩個必要的做法（v1.1 矩陣逼出、v1.2 修正細節）**：
   - **同一份快照貫穿**（高 2）：`push_mirror` 讀一次 `data`，M、守門、上傳、備份、驗證、記錄全部從這份位元組來。`_chunks` 分支本來就這樣；**無 raw 分支（`_push_session_md_only`）現在不是**（它自己重讀 mirror 並直接上傳 mirror 檔，`store.py:1971-1976`），要改簽名並從快照上傳。
   - **條件記錄索引**（高 1；v1.3 收窄）：推送成功後，在**受限的單一連線**（不經 `Index(paths)`：無 `flock`、不建庫、不重建，`T＝min(2.0, 剩餘期限)`）的一個 `BEGIN IMMEDIATE` 交易內，**只有「索引列仍等於本次捕捉的 base」且「mirror 重算仍等於快照 M」才記錄**，否則不寫、保留較新的那列。後果：下一次 push 可能被保守拒絕，使用者備份＋pull 後恢復（§3.3）。不發明新的持久化基底、不加互斥。
5. **Drive 呼叫數**：production 常規路徑（`listed` 是有效 md5 的 dict）**+0**（§1.3）；**只有 `listed` 無法判斷（缺 key／空 hash／空資料夾）時多 1 次定向查詢**（§2），`listed=None` 的直接呼叫（只出現在測試）另多 1 次。多的本機成本是唯讀連線與條件寫。
6. **切兩個 PR（J-800-8，PM 已決定）**：PR-1＝「快照貫穿」，**是併發行為修正，不是行為中性**（兩次讀之間 mirror 被換掉時，結果由「推新檔」變成「推快照」；新增暫存檔的寫入失敗模式；§8）；**PR-1 不修 #800 的 stale 守門**（舊 mirror 仍能覆蓋雲端）。PR-2＝守門、備份、條件記錄。
7. **UNKNOWN 不再一律拒絕（J-800-4 v1.3 重議，中 3）**：缺 key／空 hash／空資料夾先做 1 次確證查詢；`orphans`／`gone` 放行（孤兒資料夾照常補全），`empty`／`failed` fail-closed 且有出路（重試；永遠空的資料夾＝人工刪除後走 `--not-exist-upload`，殘餘風險寫明）（§2.2）。
8. src：PR-1 約 25 行、PR-2 約 115 行；測試 PR-1 約 130 行、PR-2 約 360 行（估計，未實作驗證）。

## 1. 現況

### 1.1 完整路徑表（「mirror 或條目比雲端舊，仍會被推上去」）

名詞：**managed**＝Drive 上有 `lease.json` 或本機有 `lease-seen` 標記（`lease.py:206-240`）；其餘是 unmanaged。「條件」欄：什麼情況下舊內容會上去。

| # | 路徑 | 入口與位置 | 條件 | 守門現況 | 結果 |
|---|---|---|---|---|---|
| A1 | `push session <id>`，**略過整庫列表**（#787／#789：1～16 筆且 mirror 在） | `cache.py:303` `_can_skip_listing` → `cache.py:429-441` 先 `_directed_look`，再 `_push_mirrored(..., listed=look.files, listed_is_directed=True)` → `store.push_mirror`（`store.py:2066`）→ `_push_session_md_only`（`store.py:1957`）或 `_push_chunked`（`store.py:1984`）→ `publish.refuse_mirror` | outbox 沒這筆（或 `_waiting` 為假）、雲端 md5 ≠ mirror md5 | **managed 才比 md5**（`publish.py:112`）；unmanaged 放行 | **重現：雲端被蓋回 V1**（§1.2） |
| A2 | `push session <id>`，**整庫列表**（>16 筆、`--not-exist-upload`、或 mirror 缺） | `cache.py:443-472`：`_push_mirrored(paths, drive, ulid, listed=listing.get(ulid))` | 同 A1 | 同 A1 | **重現** |
| A3 | `push session <id> --not-exist-upload`（撤銷刪除） | `cache.py:558-593` `_push_back`：只在 `look.there` 為「不在」（rc=3）才傳 | 雲端真的沒有 | 不是「舊蓋新」：沒有新版可蓋；定向查詢有東西就拒絕（`cache.py:582-591`） | 不受影響 |
| B | outbox 檢查**之後**才有人 `stage`（#799 的空檔） | `cache.py:413-423`（略過分支）、`cache.py:446-452`（整庫）：`ulid in staged and ulid in left` / `_waiting` / `outbox / ulid` 的即時檢查只擋「檢查當下 outbox 非空」 | 檢查通過、之後別的行程 `stage`，mirror 仍是舊版（stage 不改 mirror，`remember` 才改） | 同 A1：mirror push 對 unmanaged 不看雲端 | 若同時雲端是別台的 V2' → 與 A1 同結果；若雲端＝mirror → 不覆寫（R＝M，#810 不重傳），但 push 回報成功而 outbox 的新版還沒上去（**報告不實**，非資料遺失，J-800-6） |
| C | outbox 為空且條目已被上傳器送走之後 mirror 才被舊快取取代 | 不存在這條：sync 只把雲端版本寫進 mirror（`mirror_one`），不會寫舊版 | — | — | 不是一條路徑 |
| D1 | **outbox 更新條目**（`.update`，`base_md5` 為 stage 時 mirror 的 md5）送出，unmanaged | `store.py:3140-3280` 兩段 `publish.refuse(drive, paths, checked, unpaired)`；`publish.refuse`（`publish.py:65`）對 unmanaged「never refused here」，`lease.gate` 的 `managed` 為假就不做 `base_check`（`publish.py:87-92`） | stage 時 base＝V1，送出時雲端＝V2'（別台在期間發布） | 沒有 | **重現：雲端被蓋成第三版**（§1.2；丟的是 V2'） |
| D2 | `import --session`（#826）寫回 | 走 outbox 更新條目，base 來自 `publish.stage_base`（`store.py:1436`） | 同 D1 | 同 D1（managed 才擋；#826 的 refusal 是租約／身分，不是 base） | 同 D1 |
| D3 | 背景上傳器 `agora.background` | 呼叫同一個 `store.upload_batch`／`push_outbox`（`store.py:3452`） | 同 D1 | 同 D1 | 同 D1 |
| E | managed session 的 mirror push 或條目 | `publish.refuse_mirror`／`publish.refuse` 的 `lease.base_check`（`lease.py:279-285`）：base ≠ remote → exit 7；未知 → exit 8 | — | **有守門**：#695 C-6，ARCH-799 P5 實證 exit 8 | 已擋 |

說明：A1／A2／B 是 mirror push 路徑（工單標題的對象）；D 是同一類「用舊 base 蓋掉雲端新版」，但**對象是 outbox 條目**，修法與收尾不同（§3.7）。C 不是路徑，列出來是為了回答「mirror 比雲端舊的來源」：mirror 變舊的**主要**方式是別台（或別的快取）發布了新版、本機還沒 sync／pull（另有還原與未協調寫入，見 §3.6，那些本單不保護）——此時 `last-sync` 距今多久都可以。

### 1.2 重現（假 rclone，隔離環境）

方法：`env` 夾具（`FAKE_REMOTE`、`AGORA_RCLONE`＝`tests/fakes/fake_rclone.py`）。「另一台」＝另一組 cache／state；V1 由它上傳；本機 `store.sync` 後 mirror＝V1、索引＝V1；另一台再發布 V2'（同 ULID 的 `update=True`），本機**沒有再 sync**；然後本機 `cli.main(["push","session",f"agora:{U}"])`。整庫分支用 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)`。

原樣輸出（`probe-before.txt`）：

```
[A-directed(#789 skip) unmanaged exit=0] cloud now = V1 (mirror/base version, OLD)  rclone calls={'lsjson': 2, 'upload/copy': 1}
[A-whole-listing unmanaged exit=0] cloud now = V1 (mirror/base version, OLD)  rclone calls={'lsjson': 3, 'upload/copy': 1}
[D-outbox update (unmanaged, base V1, cloud V2')] cloud now = a THIRD version (the pushed one)
[E-edited mirror, cloud unchanged] exit=0 cloud==mirror: True
[I] index md5 == mirror md5 (V1): True; cloud now V2prime != index: True
```

- A1／A2：exit 0，雲端被蓋回 V1（`session.md` md5 變回 mirror 的）。
- D：同一台 stage 一筆 base＝V1 的更新、雲端已是 V2'，`upload_batch` 後雲端是「第三版」。
- E（對照，**必須保留**）：mirror 被手動改過、雲端沒動 → push 成功，雲端＝mirror（`publish.py` 模組說明 J-695-24：「mirror push of an edited mirror behaves as on main」）。
- I：mirror 是從雲端同步來的版本時，**索引裡該列的 md5＝mirror md5＝上次同步看到的雲端版本**；雲端變了之後兩者不再相等——這就是方案 X 的「base」；**但它不是「雲端確認過的版本」的可信記錄**（見 §3.2：還原的 mirror、交錯寫入），所以 v1.1 把保證收窄。

（B 路徑的「檢查後才 stage」注入點沿用 `ARCH-799-race.md` §3 的 P1／P3；本單的方案讓 P3 形狀被 A1 的守門擋住，見 C-800-9。）

### 1.3 Drive 呼叫數與既有測試（先量）

**呼叫數**：A1 `lsjson 2、upload 1`；A2 `lsjson 3、upload 1`（改動前）。原型（副本、已還原）被拒時：

```
[A-directed(#789 skip) unmanaged exit=7] cloud now = V2prime (other machine, kept)  rclone calls={'lsjson': 1, 'upload/copy': 0}
[A-whole-listing unmanaged exit=7] cloud now = V2prime (other machine, kept)  rclone calls={'lsjson': 2, 'upload/copy': 0}
[E-edited mirror, cloud unchanged] exit=0 cloud==mirror: True
```

被拒的情形 Drive 呼叫**更少**；合法情形不變。**新增 Drive 呼叫＝0**（`remote`／`listed` 都是呼叫端已經有的）。「合法情形與改動前相同」的**呼叫數基準沒有量到**（探針只量了被拒的兩格；REVIEW-800 也指出）——C-800-3 要在 PR 內量並寫死。

**既有測試**（原型，`proto-test-run.log`：`test_cache`、`test_segment_write`、`test_undecodable_reply_634`、`test_lease_publish_695`、`test_push_outbox_directed_787`、`test_lease_exit_695`、`test_import_session_826`、`test_push_deadline_777`，共 410 個）：

| 原型 | 紅的測試 |
|---|---|
| 只加守門（unmanaged、R≠M、`index.md5 != R` → `stale-base`） | 5 個：`test_cache.py::test_push_sends_session_md_and_the_segments_it_names_and_nothing_else`（編輯後連推兩次，第二次因索引沒更新被拒）、`test_cache.py::test_push_checks_the_md5_drive_reports`、`test_segment_write.py::test_push_publishes_the_session_md_it_read_not_a_newer_one`、`test_segment_write.py::test_push_mirror_takes_the_manifest_from_the_session_md_it_sends_not_from_the_header_it_was_handed`、`test_push_deadline_777.py::…interruption…[sigterm]`（該項在補記錄後的重跑**沒有再跑**，是否為既有的不穩未驗） |
| ＋推送成功後更新索引記錄 | 剩 3 個：上述 `test_push_checks_the_md5_drive_reports`（它把 `list_one` 謊報成 `{"session.md": "0"*32}`，雲端 md5 ≠ mirror 且 ≠ 索引，新守門先於「md5 不符」觸發）；兩個 `test_segment_write.py`（它們在 `raw_segments` 第一次呼叫時 `stage`＋`remember`，那一刻索引被寫成新版，而該呼叫早於 `refuse_mirror`——這正是 §3.3 的交錯，守門拒絕是**對的**） |

→「推送成功後更新記錄」是方案的必要部分（不是優化）。**注意（v1.2 更正）**：這個原型在**守門當下才讀索引**；v1.2 設計是**在讀 mirror 之前先捕捉 I**，所以上述兩個「在守門前 `stage`＋`remember`」的 `test_segment_write.py` 測試預期**不再需要改**（捕捉到的 I 仍等於 R，快照照推；見 §4.2）。這一點**未重跑原型驗證**。`proto-test-run.log` 的檔案內只有第一輪（`5 failed, 405 passed`）的摘要；「補記錄後剩 3 個」是我另外對 4 個測試的重跑結果，**該次輸出沒有存檔**，視為未附證據。


## 2. 雲端證據：什麼才算 PRESENT／ABSENT／UNKNOWN，以及 UNKNOWN 怎麼出得去

`publish.refuse_mirror`（`publish.py:99-118`）是 mirror push 的唯一守門，兩條 `push_mirror` 分支都經它（`store.py:1973` 無 raw、`store.py:2022` chunks）。今天它對 unmanaged 什麼都不比。

**雲端證據不從 `lease.gate` 的 `remote` 取**（失敗與不存在都回 None，`lease.py:227-234`），而是**呼叫端本來就持有的 `listed`**。「沒有這個 key」不等於「不存在」；「key 在但 md5 是空字串」不等於「缺檔」（`store.py:1053-1059`：列表項沒回 hash 時輸出 `files[name] = ""`）；整庫列表可能在壞的一天漏資料夾或檔案（#152，`cache.py:562-570`）；`_Look(True, {})` 只證明「查詢成功」，空 `files` 不是「不存在」的證據（`store.py:2259-2266`）。

### 2.1 三態與動作（unmanaged；managed 的分支一個位元都不動）

| `listed`（呼叫端給的證據） | 狀態 | 動作 |
|---|---|---|
| 有 `session.md`，值是 32 位小寫 hex | **PRESENT**（R＝該值） | §3.1 判斷表 |
| 其他：dict 沒有 `session.md` key、值為 `""`／非 hex、`{}`、`None`、或 `gone=True` 與 PRESENT 矛盾 | **UNKNOWN** | **做一次確證用的定向查詢**（`store._directed_look`，**+1 次 Drive 呼叫，僅此情形**），再依 §2.2 判；**不是直接拒絕** |

### 2.2 確證查詢的結果（取代 v1.2 的「一律 fail-closed」；中 3）

REVIEW-800-3 指出：v1.2 對「只有孤兒檔的資料夾」要求改走 `--not-exist-upload` 不可行——只有整庫**沒列出該 ULID** 才會進 `_push_back`（`cache.py:454-470`），已列出的孤兒資料夾走一般 mirror push（`cache.py:472`）；即使進 `_push_back`，`cache.py:586-592` 對「資料夾在、有孤兒檔」與「資料夾在、空」都明確拒絕，只有 rc=3 或 fresh 才傳。所以那個「出路」不存在，v1.2 的那句**撤回**。改成用同一個既有判準——`_folder_state`（`store.py` 的 alive／failed／empty／orphans／gone 五種答案；sync 的存在檢查已經這樣讀：「資料夾裡只剩沒有 session.md 的檔（孤兒），當成不在了」）：

| 確證查詢的答案 | 狀態 | 動作 | 使用者的出路 |
|---|---|---|---|
| `alive`（`there=True` 且 `session.md` 是 hex） | **PRESENT**（R 用**這次**查到的值，**取代**先前任何證據，含 `gone=True`） | §3.1 判斷表 | — |
| `orphans`（資料夾在、有檔、**沒有** `session.md`） | **ABSENT**：沒有可被覆蓋的 `session.md` | **放行**（與今天 push 補全孤兒資料夾的行為相同；與 sync 把孤兒當成不在的規則一致） | 不需要出路：照常 push 就補全 |
| `gone`（`there=False`，rc=3／`directory not found`） | **ABSENT** | 放行（復活；原本就由 `_push_back`／`_absent` 把關） | — |
| `empty`（資料夾在、什麼都沒有）或 `failed`（查詢失敗） | **UNKNOWN（仍未證實）** | **fail-closed 8**（`unverified`，保留 #792 的離線原因鏈），不上傳；話術：「雲端查不到可確認的 session.md（資料夾是空的或查詢失敗），為免蓋掉雲端上其實存在的版本，這次不傳；稍後重試」 | **重試**（暫時性的壞列表／壞的一天會自己好，這與 `--not-exist-upload` 對空答案的既有政策相同：「不能確認，下一次再試」）。**殘餘風險（如實）**：資料夾**永遠**是空的（例如 purge 殘留）時，push 會一直 8；人工出路＝在 Drive 上刪掉那個空資料夾後，session 走既有的 `--not-exist-upload`（rc=3 路徑）。這種資料夾極少見，不為它放寬「空答案不是證據」的 #152 規則 |

**`gone` 的來源與優先序（中 4）**：
- `gone=True` **只由** `_push_back`（它已用 `_directed_look` 確證 rc=3，或 `_fresh_drive`）經 `_push_mirrored(…, gone=True)`→`push_mirror(…, gone=True)`→`refuse_mirror(…, gone=True)` **明確傳入**；`cache.py:593`、`cache.py:601-618` 目前只傳 `listed`，要新增並完整穿過這三層。`_push_chunked` 自己遇 rc=3 時（`store.py:2017`）也只在本呼叫內成立。
- **最新的證據優先**：同一次 push 內，**後一次**查到的 PRESENT／UNKNOWN 取代**較早**的 `gone`；只有後一次也是 rc=3 才算 gone。具體：(a) chunks：`_push_back` 不傳 `listed_is_directed`，所以 `_push_chunked` 會**再 `list_one` 一次**（`store.py:2010-2022`）——若 `_push_back` 得 rc=3 後、這次 `list_one` 之前另一台建立了 session（回有效 md5），**以這次為準＝PRESENT**，`gone=True` 被忽略；(b) 無 raw：`_push_session_md_only` 沒有第二次查詢，沿用 `_push_back` 緊接著的那次確證（中間沒有別的 Drive 呼叫），明確接受；(c) **矛盾輸入**：`gone=True` 但 `listed` 帶有效 md5 → 一律當 PRESENT（不放行）。

## 3. 方案（X：盡力的本地版本比對）

### 3.1 判斷（unmanaged、PRESENT）

M＝**快照**的 `session.md` md5、R＝雲端 md5、I＝本機索引該列的 md5（`push_mirror` **在讀 mirror 之前**捕捉，§3.3）。

| M vs R | I | 意思 | 動作 |
|---|---|---|---|
| M＝R | 任意（**不看 I**） | 雲端已是這一版 | 放行（#810：session.md 不重傳；chunks 的缺段仍會補）。不因索引失敗而新增拒絕 |
| M≠R | I＝R | 雲端自這台上次記錄後沒動；mirror 被改過 | **放行** |
| M≠R | I≠R | 雲端變了（別的寫者），不論 mirror 有沒有被改 | **拒絕 `stale-base`（exit 7）** |
| M≠R | 缺列（`norow`：索引檔不存在，或檔在、表正常、沒有這一列） | 不知道這台上次記錄了什麼 | **拒絕 `stale-base`（7）** |
| M≠R | 讀索引出錯（`error`：檔存在但開不了／busy／損毀／schema 不符） | 無法比對 | **拒絕 `unverified`（8）**；不上傳 |

**拒絕時**：不上傳、不動 mirror、不動 outbox；`publish.REFUSED[ulid]="stale-base"`。輸出沿用 #695 既有流程、**不改 CLI 順序**：`cache.push` 在迴圈內先印人看的話（`cache.py:476-489`），之後 `cli._lease_exit` 才印 marker `agora-lease-conflict agora:<ULID>` 與緊接的獨立一行 JSON `{"id": "agora:<ULID>", "code": "stale-base"}`（`cli.py:403-405`；`cli.py:388-390` 明說 marker 不保證最先）。**契約只要求 marker 與 JSON 依序、同 ID**。

**備份**：拒絕前把**守門用的快照位元組**寫成 `<state>/push-rejected/<ULID>-<M>.md`（暫存檔用 `tempfile.mkstemp` 的唯一名稱＋`os.replace`，沿用 `write_atomic` 的形狀與 state 目錄既有的權限政策；暫存檔在失敗時清掉）。結果與話術：

| 備份結果 | 話術 | 拒絕碼 |
|---|---|---|
| 成功（含「同名檔存在且位元組與快照一致」） | 「…已另存一份到 `<path>`；pull／同步會用雲端版本覆蓋 `<mirror>/session.md`，請先確認備份再 `agora pull session agora:<ULID>`」 | 7 不變 |
| 同名檔存在但內容與快照不符（損毀） | 先以原子替換重寫；成功→成功話術；失敗→失敗話術 | 7 不變 |
| 寫入失敗（磁碟滿、權限…） | 「**沒有**備份成功（原因：…）；pull／同步會覆蓋 `<mirror>/session.md`，**請在 pull 之前先自己複製它**」 | **7 不變**（備份錯誤不壓過拒絕碼） |

**揭露的限制**：若拒絕之前背景 `sync` 已用雲端版本覆蓋了 mirror，尚未讀到的本機編輯已不在，備份補救不了（`mirror_one` 的既有行為，`store.py:2099-2100`）；備份檔不自動清理。

### 3.2 可信 base 與選項（J-800-1：本人已採 X）

X／Y／Z 比較見 v1.1（不重貼）。**保證敘述**：X 是「盡力的本地版本比對」，只在「I 真的代表這台上次記錄的雲端版本、而且比對到上傳之間沒有競爭」時成立；**不新增持久化基底（Y）、不新增互斥**。「mirror 比雲端舊就絕不推」只有 Z 做得到，已由本人選 X，故列入「仍不保護」。

### 3.3 同一份快照、先捕捉 I、條件記錄索引

**`store.push_mirror` 的新流程**（兩條分支共用）：

1. **捕捉 base（只捕捉、不判斷）**：`base = _index_base(paths, ulid, drive)`，**不經 `Index(paths)`**（它的建構會 `flock` 無期限等待、可在損壞／升版時刪庫重建，`store.py:4012-4065`，REVIEW-800-3 中 2；也會改變 managed 與 M＝R 的行為）。作法：先 `drive.check_deadline("索引")`（**`RemoteStop` 往上拋，不吞成 sqlite 警告**）；索引檔不存在→`("norow",)`；檔存在則 `sqlite3.connect("file:…/index.sqlite?mode=ro", uri=True, timeout=T)`，確認 `PRAGMA user_version == INDEX_VERSION` 且表齊（`_INDEX_TABLES`），`SELECT md5 FROM sessions WHERE ulid=?`→`("row", md5)`／`("norow",)`（表正常、沒這一列）；**任何 `sqlite3.Error`（含 `unable to open database file`、權限、busy、損毀、schema 不符）→`("error", exc)`，不當作 `norow`**（檔案存在時打不開不等於沒有索引）。`T = min(2.0, drive.deadline.remaining())`；沒有 deadline 的指令（例如 `drive.deadline is None`）`T = 2.0`。
2. `data = (folder / "session.md").read_bytes()`（既有）；`M = md5(data)`；從 `data` 解 raw block。
3. **所有後續動作都用 `data`**：守門（`refuse_mirror(…, mirror_md5=M, base=base, snapshot=data, gone=…)`）、備份、上傳、驗證、記錄。
   - chunks 分支：已經是（`store.py:2038` 把 `data` 寫進暫存）。
   - **無 raw 分支**：`_push_session_md_only` 目前 `md5_file(folder/"session.md")` 並直接 `drive.upload(folder / "session.md", …)`（`store.py:1971-1976`）。改簽名為 `_push_session_md_only(drive, paths, ulid, listed, data, digest)`：在 `paths.state / f"pushbatch-{pid}"`（同 `_push_chunked` 的位置與清理，`finally` 清掉）把 `data` 寫成暫存 `session.md` 再 `drive.upload`。
4. 驗證 Drive 的 md5＝M 之後，**條件記錄索引**：`record_pushed(paths, ulid, expect=base_md5, md5=M, header, body, deadline)`（`store.py` 模組函式，**不是 `Index(paths)`**）：
   - 前置：捕捉到的 base 是 `("row", I)` 且判斷表走的是「I＝R 放行」那格；M＝R（no-op）、`norow`、`error` 不寫。
   - 先 `drive.check_deadline("索引")`；索引檔不存在→略過；`sqlite3.connect(path, timeout=T, isolation_level=None)`（**不 `flock`、不建庫、不升版、不重建**），驗 `user_version`／表，不符→略過並警告。
   - 一個 `BEGIN IMMEDIATE` 交易內：(i) 讀這一列的 md5，**不等於 `expect` → ROLLBACK、不寫**；(ii) **讀 mirror 的 `session.md` 重算 md5，不等於 M（mirror 已被別的行程換掉，例如 `remember` 已複製、索引尚未寫）→ ROLLBACK、不寫**；(iii) 通過才刪舊列＋寫新列＋清 `cloud_missing`，COMMIT。寫入用的是從 `Index.put` 抽出的**交易內共用函式**（`_write_row(db, ulid, md5, header, body)`；`Index.put` 改成 `with self._tx(): _write_row(...)`），不是在交易內再呼叫 `put`（它會再 `BEGIN`），所以 `sessions`／`fts`／`cloud_missing` 維持同一個交易的原子性。
   - 任何 `sqlite3.Error`（含 busy）→警告、不寫、推送仍成功；`DeadlineExceeded` 不吞。
5. **後果（寫明）**：條件不成立時索引保留較新的那列（不倒退）；下一次 push 時 I≠R（R 是剛推上去的 M），會被保守拒絕（備份＋pull 後恢復）；若 outbox 之後成功發布，則 R＝M＝I 恢復一致。

**這個保證的真正範圍（中 1，寫實）**：`BEGIN IMMEDIATE` 只序列化 **SQLite 的寫者**：它能防「索引列已經被改成別的 md5」，**不能**序列化「檔案替換」，也**不能**證明「沒有正在進行的較新本機寫入」。`remember` 先 `copy_atomic` 到 mirror、之後才 `index_file`（`store.py:1838-1849`）；中間索引仍等於 base。(ii) 的 mirror 重算把這個窗口縮到「檢查到 COMMIT 之間」，**不消除**。已知限制：
- (K1) mirror 已換、索引尚未寫，且另一行程**之後**成功寫索引→索引終為較新版（OK）；**若它索引寫入失敗或行程中止**→留下 mirror 新、index 舊（pending marker 只在 sqlite 例外時留，中止則沒有）；若此時 index 剛好等於雲端，`sync` 的 `before.get(u)==md5 且 mirror 存在` 會略過重新索引（`store.py:4695-4699`）。本設計**不處理**（需要另行設計同步機制，超出本單）。
- (K2) 相同 md5 的 ABA、索引庫被替換／重建：不是「較新版本不存在」的證明。
- 因此**不宣稱**「V2 的索引列、mirror、outbox 在所有時序都不倒退」，只宣稱：(a) 索引列已被改成別的版本時不倒退（E5）；(b) mirror 已被換成非快照時不記錄（E7）。

**交錯格（C-800-8 逐格；「保護」＝結果正確，「不保護」＝已知限制）**

| # | 競爭發生在 | 例子 | 結果 |
|---|---|---|---|
| E1 | **捕捉 I 之前** | 另一個本機工作已把索引寫成 R，而 mirror 被未協調地換回舊值（M 舊，I＝R） | **不保護**（X 的基底限制，§3.6-1） |
| E2 | **I 與 M 之間** | 背景 sync 完成（mirror←R、index←R） | **正確讀序（先 I 後 M）**：I＝舊記錄（≠R）、M＝R→M＝R no-op，不上傳不拒絕（保護）。**反事實排程（逆序：先讀舊 M，sync 完成，再讀 I）**：M（舊）≠R 而 I＝R→誤放行並上傳舊 M；測試用 `monkeypatch` 把讀序顛倒、注入同一個 sync 完成點，**斷言反事實確實上傳了舊 M**，證明測試敏感 |
| E3 | M 之後、守門之前 | 另一行程 `stage`＋`remember` V2（I←V2、mirror←V2、outbox V2） | 已捕捉的 I 與 M 快照不變→照快照比對與推送（保護）；記錄階段 (i) 看到 I 已變→不寫。**這是既有兩個 `raw_segments` 注入測試的形狀**，維持其原斷言（§4.2） |
| E4 | 守門之後、上傳時 | 另一行程換 mirror 檔 | 上傳的是快照暫存檔（保護）；**改前**（無 raw）會上傳新的 mirror 檔、而守門與驗證算的是舊的 |
| E5 | **驗證後到寫索引之間（索引已被改）** | 另一行程 `remember` V2 並**已完成索引寫入**（I←V2） | 條件記錄 (i) 不成立→不寫、不倒退（保護） |
| E6 | 守門之後、上傳之前 | 別台發布新版 | **不保護**（TOCTOU，§3.6-2） |
| E7 | **mirror 已換、索引尚未寫** | `remember` 已 `copy_atomic` V2 到 mirror、`index_file` 還沒做 | 記錄 (ii) 重算 mirror≠M→不寫（保護，窗口縮小）；之後 `remember` 完成→索引＝V2；`remember` 失敗或中止→K1（不保護） |

**讀序**只保證「所用的 I 不晚於 M 的讀取」，**不保證 I 是 M 的基底**。

### 3.4 與其他單相容；離線

| 情形 | 今天 | 本設計 |
|---|---|---|
| 列表整個失敗／定向查詢失敗（`cache.py:429-436`、`443-446`） | 已拒絕「連不上 Drive」 | 不變（含 #792 離線原因鏈） |
| UNKNOWN 且確證結果 `empty`／`failed` | 放行後 `drive.upload`（可能盲寫） | **fail-closed 8**（§2.2） |
| UNKNOWN 且確證結果 `orphans`／`gone` | 放行 | **放行（不變）** |
| managed、或 M＝R，遇索引 busy／損毀 | （不適用） | **不新增拒絕**（base 只捕捉不判斷；唯讀連線無建檔／重建副作用） |

- **#695**：managed 分支、`lease.gate`、碼表、exit 7／8、marker／JSON 格式不動；J-695-24 被修訂的範圍＝「mirror push、PRESENT、R≠M 且 R≠I」；exit 7 語意由「租約衝突」擴為「unmanaged 的雲端版本與這台記錄不同」，README exit 碼表補一句；PR 說明貼 J-695-24 原文與新文。
- **#744**：Drive 呼叫的期限規則不變；UNKNOWN 的確證查詢走既有 `Drive` 的期限；本機 sqlite（捕捉與記錄）**兩端都**用 `min(2.0, 剩餘期限)`＋先 `check_deadline`，`DeadlineExceeded` 往上拋、不吞；**不經 `Index(paths)`，所以沒有無期限的 `flock`／重建**；`sqlite` busy 時的實際耗時**未量測**（上限由參數保證）。
- **#826**：`import --session` 走 outbox，不經守門；離線情形**未實跑（未驗）**。
- **#870**：背景 sync 與 push 的交錯見 E2／E3／E7。
- **離線 stage／import**：outbox 路徑不經 `refuse_mirror`（只有兩個呼叫點）；本地保存與 outbox 保留不受影響（讀碼）。
- **`listed=None` 的直接呼叫**（只出現在測試）：`lease.gate` 自己查一次，UNKNOWN 確證再查一次＝多 1 次；production 不走此路。

### 3.5 仍不保護（如實列）

1. **基底限制（E1、mirror 還原）**：I 可被本機未確認的寫入或索引重建改寫；md5 無順序，還原的舊 mirror 與手動編輯不可分。只有 Z 能擋，已由本人選 X。
2. **TOCTOU（E6）**：雲端沒有 CAS；窗口＝無 raw 一次上傳（秒級）、chunks 先傳缺的段（大 raw 可能數分鐘）再傳 `session.md`；**未量測**。managed 靠租約（前提是所有寫入者都遵守，不是 Drive 層的 CAS）。可選的傳前再查（+1 呼叫）＝J-800-5，建議先不做。
3. **檔案／索引交錯（K1、K2）**：§3.3。
4. **路徑 D**：§3.6。
5. 索引不可信（重建、缺列）時只是偏保守拒絕。
6. 路徑 B 中「雲端＝mirror、outbox 新版未上傳」push 回報成功：回報不實，另單（J-800-6）。
7. 備份限制（§3.1）。
8. 「兩台各 edit→push 先到先得」**以兩次守門與上傳不重疊為前提**；重疊時屬 E6。

### 3.6 路徑 D：另開單追蹤

建議單內容：標題「agora：unmanaged session 的 outbox 更新條目（`.update`）以過期 `base_md5` 送出時，會蓋掉雲端較新的版本」；事實＝`probe-before.txt` 的 D 行（stage base＝V1、雲端已是 V2'，`upload_batch` 後雲端變第三版）、`publish.refuse` 對 unmanaged「never refused here」（`publish.py:69`、`83-92`）；`continue`、`import --session`、背景上傳器都經這條；要決定拒絕後條目怎麼收尾（保留 outbox＋exit 7、自動 fork、合併提示）與是否讓 unmanaged 更新也 `base_check`；層級 c，架構師必經。單號待 PM 開。**本單未覆蓋，寫進 D-800-1。**

## 4. 契約（C-800-n）

共同做法：`tests/unit`，`env` 假 rclone；「另一台」＝另一組 `AGORA_CACHE_DIR`／`AGORA_STATE_DIR`；本機 `store.sync(kick=False)`；整庫分支 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)`；呼叫數讀 `calls.log`。**每條涉及 session.md 內容的契約，無 raw（`kind none`）與 chunks 兩種 raw 都要測。**

### 4.1 契約表（PR-1：C-800-14；PR-2：其餘）

| # | 契約（輸入 → 輸出／錯誤） | 轉紅點 |
|---|---|---|
| C-800-1 | **A1 略過分支**：unmanaged、mirror＝V1、索引＝V1、雲端＝V2'、outbox 空 → `push session <id>`：exit **7**；雲端 `session.md` 仍是 V2'；mirror、outbox 不變；stderr 內**依序**有 marker 行 `agora-lease-conflict agora:<U>` 與緊接的 JSON 行 `{"id": "agora:<U>", "code": "stale-base"}`（同 ID；不要求它們相對於人話的先後）；另有一行人話含備份結果；備份成功時 `<state>/push-rejected/<U>-<M>.md` 存在且位元組＝快照 | 拿掉守門→exit 0＋雲端變 V1；改碼→exit 紅；marker 與 JSON 合併／不同 ID→紅 |
| C-800-2 | **A2 整庫分支**：同 C-800-1，`DIRECTED_BATCH_MAX=0`，斷言走了整庫 | 只在略過分支加→紅 |
| C-800-3 | **合法編輯與連續編輯**：pull 後編輯 mirror、雲端沒動→exit 0、雲端＝mirror；**同案例的 `lsjson`／`copy`／`copyto` 次數與改動前一致**（PR 內先量基準寫死）；連續兩次「編輯→push」第二次也 exit 0（靠條件記錄成功）。**交錯的真測試分兩格（不宣稱全時序）**：(a) E5：推送途中另一行程 `remember` V2 並**完成索引**→V2 的索引列、mirror、outbox 都不倒退、雲端是 V1 快照；其後 outbox 發布 V2，再 push 不被誤拒；(b) E7：另一行程 `copy_atomic` V2 到 mirror 但**尚未寫索引**→不記錄（索引仍是 base）；之後該行程分別「索引寫成功」（終態索引＝V2）與「中止」（終態索引＝base，**記錄為已知限制 K1，斷言不崩潰、不上傳**） | M≠R 一律拒絕→紅；無條件寫索引→(a) 紅；不重算 mirror→(b) 紅；沒有記錄→第二次紅；多打 Drive→次數格紅 |
| C-800-4 | **分叉、缺基底、索引錯誤（參數化）**：(a) M≠I 且 R≠I→exit 7、雲端不變、備份；(b) 索引檔不存在或表正常無該列→exit 7；(c) 索引檔**存在但開不了**（權限、`unable to open`、損毀、schema 不符、busy）→exit 8、無上傳，**且不被判成 `norow`**；(d) **M＝R 或 managed 時索引錯誤不產生新拒絕**；(e) `pull` 後再 push 恢復；(f) 短 deadline 下（`AGORA_REMOTE_DEADLINE_SECONDS` 或 push 期限）捕捉與記錄**不超過期限**，`DeadlineExceeded` 往上拋（exit 11）、不變成 sqlite 警告 | (b)(c) 放行→紅；(c) 判 norow→紅；(d) 開頭就判斷→紅；(f) 吞掉 RemoteStop→紅 |
| C-800-5 | **同版**：M＝R→session.md 不重傳（併入既有 #810 回歸：擴充其斷言，不新增測試檔） | — |
| C-800-6 | **雲端狀態與確證**（指定路徑）：(a) 直接測 `publish.refuse_mirror`：`listed={"session.md": <hex>}`→PRESENT；`{}`、`{"other": …}`、`{"session.md": ""}`、`{"session.md": "not-hex"}`→UNKNOWN→確證查詢（替換 `store._directed_look`）：回 `alive`→以**新查到的 R** 判斷；`orphans`→放行；`gone`→放行；`empty`→exit 8；`failed`→exit 8（#792 原因鏈）；每格**斷言只多 1 次查詢**；(b) 真實路徑 CLI：**真有孤兒檔的資料夾**，不帶 `--not-exist-upload` 的 `push session <id>`→照常補全成功（不盲寫、不鎖死）；空資料夾→exit 8 且話術含「稍後重試」；帶旗標時依 `_push_back` 既有規則（orphans／empty 拒絕）不變；rc=3 與 fresh→可復活；(c) 無 raw 與 chunks 各一格；(d) 既有「空列表／缺 md5」測例**逐測例標明**：復活與新 Drive 的意圖不變（一字不改仍綠）；「列表缺 md5 的 push」意圖由「盲傳」改為「確證後依證據」——預期改變的測例在 PR 內逐一列出 | UNKNOWN 直接放行→紅；UNKNOWN 直接拒絕（不確證）→孤兒補全測例紅；把缺 key／空 hash 當 PRESENT 或 ABSENT→紅 |
| C-800-7 | （併入 C-800-4） | — |
| C-800-8 | **交錯（§3.3 E1～E7）**：E1 不保護——測試記錄行為（`I＝R`、M 舊→放行），decisions 標已知限制；**E2 兩個排程**：正確讀序（sync 在 I 與 M 之間完成→M＝R no-op、不拒不傳）與**反事實**（`monkeypatch` 逆序，先 M、sync 完成、再 I→**斷言確實誤放行並上傳舊 M**，證明測試敏感）；E3 M 之後 `stage`＋`remember`→快照照推（既有 `test_segment_write.py` 兩測試維持）；E4 無 raw 與 chunks：讀後把 mirror 換成 V2→上傳的位元組＝快照、驗證與記錄用快照；E5、E7 見 C-800-3；E6 不測（已知限制） | 無 raw 仍上傳 mirror 檔→E4 紅；讀序顛倒→E2 正確排程變誤放行（紅） |
| C-800-9 | **B 路徑（檢查後才 stage）**：略過分支、unmanaged、雲端＝V2'、mirror＝V1，**注入點在最後一次 `_waiting` 檢查之後**（包裝 `store._directed_look`：回傳前 `store.stage` 一筆新版、**不 `remember`**；前置斷言 `_waiting` 為假）→exit 7、雲端仍 V2'、outbox 條目還在 | 守門只看 `staged` 快照→紅 |
| C-800-10 | **managed 不變**：managed、mirror≠雲端→仍 exit **8**；managed 且 M＝R→放行；managed 時索引壞也不改行為（併 C-800-4(d)）；沿用 #695 既有測試一字不改 | 新判斷放到 managed 之前／開頭讀索引並拒絕→紅 |
| C-800-11 | **條件記錄單元（`record_pushed`）**：(a) 條件成立→`Index.md5`＝M（用快照，不重讀 mirror）；(b) 索引列已被改（E5）→不寫、回 False；(c) mirror 重算≠M（E7）→不寫；(d) 索引檔不存在／schema 不符／`unable to open`→略過並警告、不建庫、不重建、**不 `flock`**；(e) **持有 `index.lock` 的另一行程存在時，推送仍在期限內完成**（因為不經 `Index(paths)`）；(f) busy（另一行程持寫鎖）→在 `T` 內放棄、警告、推送仍成功；(g) `DeadlineExceeded` 不吞；(h) 寫入用 `_write_row`，`sessions`／`fts`／`cloud_missing` 原子（交易中途失敗三表都不變）；無 raw 與 chunks 各一格 | 無條件寫→(b) 倒退；用重讀 mirror 記錄→(c) 紅；走 `Index(paths)`→(d)(e) 紅；吞 RemoteStop→(g) 紅 |
| C-800-12 | （決策文件：D 未覆蓋；K1／K2 已知限制；不是測試） | — |
| C-800-13 | **備份失敗與一致性**：(a) 寫入失敗（`monkeypatch` 讓寫備份丟 `OSError`）→仍 exit 7、人話含「沒有備份成功」且**不含**「已另存」；(b) 同名檔存在但損毀→原子重寫、成功話術；重寫也失敗→失敗話術；(c) 同名併發（兩個行程寫同一份）→最後檔案位元組＝快照、無殘留暫存檔；(d) 備份位元組＝守門快照（守門與備份之間換掉 mirror 也一樣）；無 raw 與 chunks 各一格 | 失敗仍說已另存→紅；失敗改碼→紅；備份重讀 mirror→(d) 紅 |
| C-800-14 | **PR-1（快照貫穿；併發行為修正）**：無 raw：(a) 讀 `data` 後把 mirror 換成 V2 → 上傳到 Drive 的位元組＝快照 V1；(b) 守門後換 → 同；(c) 上傳進行中換 → 同；(d) 暫存檔寫入失敗（`monkeypatch` 讓 `_write_file` 丟 `OSError`）→`StoreError`（「傳不上去」）、**無上傳呼叫**、`pushbatch-<pid>` 清乾淨；(e) 上傳中 `KeyboardInterrupt`／期限用完→暫存清乾淨；(f) managed 與 `--not-exist-upload` 復活路徑結果不變；(g) 無競爭時結果、exit 碼、Drive 呼叫數**與改動前相同** | 仍上傳 mirror 檔→(a)(b)(c) 紅；清理在 `finally` 外→(d)(e) 紅 |

### 4.2 既有測試

- **預期要改（1 處，PR-2）**：`test_cache.py::test_push_checks_the_md5_drive_reports`——夾具把 `list_one` 一律謊報成 `{"session.md": "0"*32}`，新守門先於「md5 不符」觸發（I≠R）。改成只在**上傳之後**的那次呼叫謊報，保留「`md5 不符`」的斷言。
- **維持原預期（PR 內要實跑確認；原型是晚讀索引的版本，未驗證早讀版本）**：`test_segment_write.py` 兩個在 `raw_segments` 第一次呼叫時 `stage`＋`remember` 的測試（E3）。先捕捉 I，這些注入不改已捕捉的 I，守門與快照維持原斷言——**不能以「新守門應拒絕」為由刪掉快照保證**。
- `test_push_deadline_777.py::…[sigterm]`：原型第一輪紅；補記錄後的重跑沒再跑；PR 內先確認它在 main 是否本來就不穩。

## 5. 精簡

- 砍掉：另設同步基底記錄（Y）、新互斥、新環境變數／旗標／exit 碼／marker、傳前再查（J-800-5）、路徑 D 的修補（另單）。REVIEW-800 精簡全採（契約 5 併 #810、7 併 4、12 留決策文件）。
- 重用：呼叫端的 `listed`、`_folder_state` 五態判準、`Index._tx` 的 `BEGIN IMMEDIATE` 與抽出的 `_write_row`、`publish.REFUSED` 與 `cli._lease_exit`、`_push_chunked` 的 `pushbatch-<pid>` 暫存與清理、`write_atomic` 的形狀。
- **估計（未實作驗證）**：PR-1 src 約 25 行、測試約 130 行（C-800-14）；PR-2 src 約 115 行（`publish.py` 約 +45：三態與確證、`gone`、`base`、備份；`store.py` 約 +70：`_index_base` 唯讀 約 +20、`record_pushed`＋`_write_row` 抽出 約 +25、備份 約 +15、`push_mirror` 流程 約 +10）、測試約 360 行；README 兩句。
- 更小的案：只做三態＋拒絕、不備份、不記錄——連續編輯會誤拒、拒絕後可能丟編輯，不選。

## 6. 風險

- **R-1 索引不可信時偏保守**：多一次備份＋pull，無遺失。
- **R-2 基底限制、TOCTOU、檔案／索引交錯（K1／K2）**：§3.5。
- **R-3 備份與同步**：§3.1。
- **R-4 與 G2**：G2 收尾是 `push session --all`（drain outbox），不經本守門；MLP 側是否另有對特定 id 的 mirror push **未驗**；若有，被擋是 exit 7／8＝雲端較新、兩邊不同或無法確認，呼叫方應當成「不要刪舊容器」。
- **R-5 報告不實（路徑 B）**：另單。
- **R-6（未驗）**：真 Drive 上索引 md5 與列表 md5 格式一致（假 rclone 實測一致）；`record_pushed` 在真實並發下只靠 `BEGIN IMMEDIATE` 語意推論，PR 以兩行程測試驗證。
- **R-7 既有測試**：§4.2。
- **R-8 行為改變**：「列表缺 md5／空 hash／空資料夾」的 push 不再盲傳，改為確證後依證據；空資料夾與查詢失敗 fail-closed（出路見 §2.2）。
- **R-9 本機 sqlite 等待**：上限由 `min(2.0, 剩餘期限)` 保證；busy 時實際耗時**未量測**。
- **R-10 PR-1 的行為變更**：兩次讀之間 mirror 被換掉時，PR-1 之前會推新檔、之後推快照；暫存檔新增磁碟空間／權限失敗模式與清理時機（§8）。

## 7. PM 要定的點（J-800-2～7 已採；J-800-8 已決定切兩個）

| # | 問題 | 狀態／建議 |
|---|---|---|
| J-800-1 | 方案 X（本人已採；盡力的本地版本比對） | 已定 |
| J-800-2 | 拒絕：exit 7＋專用話術＋拒絕當下自動備份 | 已採 |
| J-800-3 | 路徑 D 另開 c 單 | 已採（單號待 PM 開） |
| J-800-4 | **（v1.3 重議）UNKNOWN 不再一律 fail-closed**：先做 1 次確證查詢；`orphans`／`gone`→放行（孤兒資料夾照常補全，無需任何旗標）；只有 `empty`／`failed` fail-closed（出路＝重試；永遠空的資料夾＝人工刪除後走 `--not-exist-upload`，殘餘風險已寫）；缺列／索引錯誤 fail-closed（7／8） | **請 PM 確認新版**（範圍比 v1.2 小，沒有無出路的拒絕） |
| J-800-5 | 長傳輸傳前再查一次（+1 呼叫） | 先不做 |
| J-800-6 | 路徑 B 的「報告不實」另單 | 另開 d |
| J-800-7 | 1 個既有夾具改預期（§4.2） | 已採 |
| J-800-8 | 切兩個 PR | **已決定**：PR-1＝快照貫穿（併發行為修正）、PR-2＝守門＋備份＋條件記錄 |

## 8. PR 切分與總圖／決策清單

- **PR-1（併發行為修正；不是行為中性，不修 #800 的 stale 守門）**：`store.py`（`_push_session_md_only` 簽名與暫存上傳；`push_mirror` 傳 `data`／`digest`）、`tests/unit/test_push_snapshot_800.py`（新；第一行 `import _guard`；C-800-14）。**行為變更清單**：(1) 兩次讀之間（讀 `data` 後、守門後、上傳中）mirror 被換掉：之前推新檔，之後推快照；(2) 新增 `<state>/pushbatch-<pid>/` 暫存寫入——磁碟空間不足、權限失敗會讓該 session 的 push 失敗（`StoreError`），失敗與中斷時於 `finally` 清理（與 chunks 分支相同）；(3) 無競爭時結果、exit 碼、Drive 呼叫數、協定都不變。PR 說明寫明：PR-1 單獨合併後，舊 mirror 仍可覆蓋較新的雲端版本（#800 未修）。
- **PR-2（依賴 PR-1）**：`publish.py`、`store.py`（`_index_base`、`record_pushed`＋`_write_row`、備份、`push_mirror` 流程）、`cache.py`（`gone` 參數穿過 `_push_back`→`_push_mirrored`→`push_mirror`）、`tests/unit/test_push_stale_mirror_800.py`（新）、§4.2 的 1 處夾具、README（`push session` 與 exit 碼表各一句）。PR 說明貼 J-695-24 原文與新文。
- `overview.md`：不改。`decisions.md`：D-800-1 更新到 v1.3。

## 9. 審查處理表

### 9.3 REVIEW-800-3（openai/gpt-6，commit 8b84ffb；本輪，請直接核對這一節）

| 項 | 核對 | 改了什麼（節／契約） |
|---|---|---|
| 中 1 `BEGIN IMMEDIATE` 防不了進行中的較新本機寫入 | **成立**（`remember` 先 `copy_atomic` 後 `index_file`，`store.py:1838-1849`；中止不留 marker；`sync` 的 `before.get(u)==md5 and mirror 存在` 略過重索引，`store.py:4695-4699`） | §3.3「這個保證的真正範圍」改寫：只宣稱 (a) 索引列已被改時不倒退（E5）、(b) mirror 已被換成非快照時不記錄（E7）；新增記錄時的 mirror 重算（縮小窗口，不消除）；已知限制 K1（mirror 新 index 舊）、K2（ABA／庫被替換）寫進 §3.5；不加新機制。契約：C-800-3(b)（含「中止」只記錄為已知限制）、C-800-11(c)；E5／E7 兩格 |
| 中 2 寫入端 `busy_ms` 沒實現 deadline 上界；`Index` 建構可無限 `flock`／重建 | **成立**（`store.py:4030-4031` 無期限 `flock`；`4045-4051` 刪庫重建；`4083`、`4096-4107` 固定 `INDEX_BUSY_MS`） | §3.3：**捕捉與記錄都不經 `Index(paths)`**——唯讀連線／受限連線，不 `flock`、不建庫、不升版、不重建；兩端 `T = min(2.0, 剩餘期限)`、無 deadline 時 2.0；先 `check_deadline`，`DeadlineExceeded` 不吞；檔案不存在＝`norow`，**存在但打不開（含 `unable to open`）＝`error`，不判 `norow`**；撤回 v1.2 的 `Index(busy_ms=)`。契約：C-800-4(c)(f)、C-800-11(d)(e)(f)(g)；高 1 回顧的 `put_if` 改成交易內共用的 `_write_row`（見下列） |
| 中 3 `--not-exist-upload` 不是孤兒資料夾的修復辦法 | **成立**（`cache.py:454-470` 只有整庫沒列才進 `_push_back`；`586-592` 對孤兒／空都拒絕） | §2：**撤回「走 `--not-exist-upload`」**；UNKNOWN 改成先做 1 次確證查詢（沿用 `_folder_state` 五態）：`alive`→PRESENT（用新 R）、`orphans`／`gone`→ABSENT 放行（孤兒資料夾照常補全，無需旗標）、`empty`／`failed`→fail-closed 8，出路＝重試；永遠空的資料夾＝人工刪除後走 `--not-exist-upload`（殘餘風險寫明）。J-800-4 重議；不留無出路的拒絕。契約：C-800-6(a)(b)(d)——含「真有孤兒的資料夾不帶／帶旗標都不盲寫」、「rc=3／fresh 可復活」、既有「空列表／缺 md5」測例**逐測例標明意圖是否改變** |
| 中 4 `gone` 要明確來源、過時的不存在證據不得覆蓋新 PRESENT | **成立**（`cache.py:593,601-618` 目前只傳 `listed`；`store.py:2080-2082`／`2010-2022` chunks 會再 `list_one`） | §2.2：`gone=True` 只由 `_push_back` 經 `_push_mirrored`→`push_mirror`→`refuse_mirror` 明確傳入（PR-2 的 `cache.py` 改動）；**後一次查到的 PRESENT／UNKNOWN 取代較早的 `gone`**；矛盾輸入（`gone=True` 配有效 md5）當 PRESENT；chunks 的二次 `list_one` 為準；無 raw 沿用緊接的確證（中間無 Drive 呼叫，明確接受）。契約：C-800-6（rc=3→有效 hash／空 hash 的順序、兩種 raw、fresh） |
| 中 5 PR-1 不宜稱完全中性 | **成立**（`store.py:1971-1976` 現行上傳重算後的 mirror 檔；新做法上傳先前讀出的 data） | §0-6、§8、R-10：PR-1 改稱**併發行為修正**，列出行為變更（兩次讀之間換檔的結果、暫存寫入的失敗模式與清理、無競爭時不變），並寫明 PR-1 不修 #800。契約：C-800-14（無 raw 各注入點、暫存寫失敗、清理、中斷／期限、managed 與復活路徑、無競爭時不變） |
| 低 6a E2 轉紅點過度概括 | **成立**（該格設 M＝R，結果只是「同版不重傳」） | §3.3 E2、C-800-8：另寫反事實排程（逆序：先讀舊 M→sync 完成→再讀 I，M≠R 且 I＝R→誤放行），**斷言反事實確實上傳舊 M** |
| 低 6b 「兩台各 edit→push 先到先得」缺前提 | **成立** | §3.5-8：加「以兩次守門與上傳不重疊為前提」 |
| 低 6c 「mirror 變舊的唯一方式」 | **成立** | §1.1 說明段改為「**主要**方式…另有還原與未協調寫入（§3.6／§3.5 不保護）」 |
| 低 6d Drive +0 應限定 production 常規路徑 | **成立** | §0-5、§3.4：+0 只限 production 常規路徑；UNKNOWN 確證 +1；`listed=None` 直接呼叫 gate＋確證共 +2（非 production）；不重複查詢的處理見 §3.4 末列 |
| 前次高 1 的實作提醒：`put_if` 不可在現有交易再呼叫 `put` | **採** | §3.3-4：抽出交易內共用的 `_write_row`，`Index.put` 改成 `with self._tx(): _write_row(...)`，`record_pushed` 用同一函式；C-800-11(h) 驗三表原子 |
| 備份的臨時檔安全唯一名稱、清理、權限、不壓過 exit 7 | **採** | §3.1：`mkstemp` 唯一暫存名＋`os.replace`、失敗清理、沿用 state 權限政策；C-800-13 |
| 證據聲明（原型不是 v1.2／v1.3 的驗證） | **採** | 文件開頭與 §4.2 標明：原型是 v1 早期方案，未驗證新交易／快照設計；`m800` 的測試結果不作為新設計的驗證 |
| 其他（READ-ONLY 驗證、路徑 D 不保護） | 已列 | §3.5-4、§3.6 |

### 9.2 REVIEW-800-2（openai/gpt-6，commit 8084481）

高 1→條件記錄（v1.3 再收窄，見 9.3 中 1）；高 2→同一份快照貫穿、PR-1；中 3→三態（v1.3 以確證查詢重議，見 9.3 中 3）；中 4→E1～E7；中 5→備份三結果表；中 6→只捕捉不判斷、唯讀連線（v1.3 補上寫入端，見 9.3 中 2）；中 7→契約只要求 marker／JSON 依序同 ID；稱 CAS 過度→改稱盡力的本地版本比對。

### 9.1 REVIEW-800（Haiku，commit 5827623）

見 v1.1／v1.2 的處理（內容已併入本版）：高 1 索引非可信 base→§3.2／§3.5；中 2→§2；中 3→§3.1；中 4→§3.3；中 5→§3.1／§4.1；低 6→§3.5；D 路徑→§3.6。
