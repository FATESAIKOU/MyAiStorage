# 800：mirror 比雲端舊時，`push` 不可把舊內容推上去

狀態：設計 v1.7（依 REVIEW-800-7：高 1；**只改 `revive` 對後查列表的判定這一點，不加新機制**；作者模式，架構師親寫；待非作者審查者複審）。基於 main df7c9148 的讀碼、假 rclone 重現、一份副本上的原型實測（已還原；**原型是 v1 的早期方案，不是 v1.2～v1.7 的驗證**）。未連真 Drive、未讀真目錄；MLP 只讀 `origin/master`。證據檔（不在 repo）：`/home/worker/work/MyAiStorage-team/m800/`。**複審者請直接核對 §9.7 處理表**。

## 0. 結論（保證收窄；X 是「盡力的本地版本比對」，不是 compare-and-swap）

1. **洞是真的、兩條分支都重現**（§1.2）。根因：`publish.refuse_mirror` 的 md5 比對有 `managed` 條件（`src/agora/publish.py:112`）。
2. **能做到的（方案 X，J-800-1 已由本人採用）**：mirror push 對 unmanaged session 做一次**盡力的本地版本比對**——雲端 md5 R 與 mirror md5 M 不同時，只有 R＝本機索引記的 md5 I 才放行；否則 exit 7、不覆寫、先備份再 pull。**只在「I 真的代表這台上次記錄的雲端版本、而且比對與上傳之間沒有競爭」時成立**；它不是原子 CAS：I 可被本機未確認的寫入或索引重建改寫，雲端也沒有 CAS。
3. **仍不保護**（§3.5；路徑 D 見 §3.6）：(a) mirror 被還原成舊版、雲端沒動；(b) 守門到上傳之間的 TOCTOU；(c) 路徑 D（outbox 更新條目的過期 base，實測雲端變第三版）——另單追蹤；(d) 讀 I 之前 I 已被寫成 R 而 M 被未協調地換回舊值；(e) 索引不可信時只是偏保守拒絕；(f) **檔案／索引交錯**（mirror 已換、索引尚未寫，之後索引寫入失敗或中止，K1）與 ABA／索引庫被替換（K2）——`BEGIN IMMEDIATE` 只序列化 SQLite 寫者，不序列化檔案替換。
4. **兩個必要的做法（v1.1 矩陣逼出、v1.2 修正細節）**：
   - **同一份快照貫穿**（高 2）：`push_mirror` 讀一次 `data`，M、守門、上傳、備份、驗證、記錄全部從這份位元組來。`_chunks` 分支本來就這樣；**無 raw 分支（`_push_session_md_only`）現在不是**（它自己重讀 mirror 並直接上傳 mirror 檔，`store.py:1971-1976`），要改簽名並從快照上傳。
   - **條件記錄索引**（高 1；v1.3 收窄）：推送成功後，在**受限的單一連線**（不經 `Index(paths)`：無 `flock`、不建庫、不重建，`T＝min(2.0, 剩餘期限)`）的一個 `BEGIN IMMEDIATE` 交易內，**只有「索引列仍等於本次捕捉的 base」且「mirror 重算仍等於快照 M」才記錄**，否則不寫、保留較新的那列。後果：下一次 push 可能被保守拒絕，使用者備份＋pull 後恢復（§3.3）。不發明新的持久化基底、不加互斥。
5. **Drive 呼叫數 +0**（§1.3）：守門只用呼叫端本來就持有的 `listed`，**沒有任何確證查詢**（v1.3 的 `_folder_state` 確證查詢整段刪除，§2、§9.4）。多的本機成本是唯讀連線與條件寫。
6. **切兩個 PR（J-800-8，PM 已決定）**：PR-1＝「快照貫穿」，**是併發行為修正，不是行為中性**（兩次讀之間 mirror 被換掉時，結果由「推新檔」變成「推快照」；新增暫存檔的寫入失敗模式；§8）；**PR-1 不修 #800 的 stale 守門**（舊 mirror 仍能覆蓋雲端）。PR-2＝守門、備份、條件記錄。
7. **UNKNOWN 一律 fail-closed（J-800-4）；旗標＝人為覆寫（v1.5）**：缺 key、空 hash、空列表、漏檔，不帶旗標時一律 exit 8，**不確證、不放行 orphan**。**`--not-exist-upload`（unmanaged 的 mirror push）＝人為覆寫：跳過本單新增的守門整段**（stale-base 與 UNKNOWN 都不判）。**這是本單新增的旗標語意，不是既有語意**（既有旗標只用於「雲端沒有→傳回去」，`cache.py:558-593`；`cache.py:472` 原本根本不把旗標傳給守門）。managed 與其他路徑不受影響（租約仍照既有 `lease.gate`）。**行為變更（寫明）**：只有孤兒檔的資料夾、列表缺 md5 的項目，今天 push 會補上，v1.5 起不帶旗標會 exit 8；帶旗標＝使用者承擔可能蓋掉雲端版本的風險。
8. src：PR-1 約 25 行、PR-2 約 85 行（v1.3 的 115 行因刪確證查詢而下修）；測試 PR-1 約 130 行、PR-2 約 300 行（估計，未實作驗證）。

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


## 2. 雲端證據、UNKNOWN 與旗標覆寫（v1.5）

`publish.refuse_mirror`（`publish.py:99-118`）是 mirror push 的唯一守門，兩條 `push_mirror` 分支都經它（`store.py:1973` 無 raw、`store.py:2022` chunks）。今天它對 unmanaged 什麼都不比。

**證據只來自呼叫端本來就持有的 `listed`；本單不新增任何 Drive 查詢**（取消的是 **v1.3 新增的 post-gate 確證查詢**；現有流程本來就會取得的列表——chunks 的 `list_one`（`store.py:2010-2022`）、`lease.gate` 見到 lease 標記時的定向查詢（`lease.py:220-223`）——**沿用**，並以**最新那一份**為準，見 §2.4）。「沒有這個 key」不等於「不存在」；「key 在但 md5 是空字串」不等於「缺檔」（`store.py:1053-1059`）；列表可能在壞的一天漏檔（#152，`cache.py:562-570`）。

### 2.1 狀態與動作（unmanaged；互斥，涵蓋全部輸入）

`push_mirror` 新增**一個**參數 `override: None | "overwrite" | "revive" = None`（兩個值各有唯一的來源）：`"overwrite"`＝`cache.py:472` 在 `--not-exist-upload` 時傳入（使用者的明確覆寫）；`"revive"`＝`_push_back` 傳入（它已用 `_directed_look` 確證 rc=3／fresh，這是**「不存在」的證據**，不是覆寫授權）。**不再有 `gone` 參數**（v1.4 的 `gone=not_exist_upload` 與有效 md5／chunks 二次列表的交互造成 REVIEW-800-5 中 1／2，整個移除）。

| 條件（依序判，第一個成立者為準） | 動作 |
|---|---|
| **managed**（`lease.gate` 判為 managed） | **完全不經本守門**：既有的 managed 行為（`publish.py:112` 的 `unverified` 等）一個位元都不動；**旗標也不能覆寫租約** |
| `listed is None`（只有直接呼叫 `push_mirror(…, listed=None)`；production 的三個呼叫點 `cache.py:441`、`472`、`593` 都傳 dict） | 不套用本守門（維持今天行為）；測試以 spy 斷言 production 呼叫點不傳 None（C-800-6(e)） |
| **`override="overwrite"`**（`--not-exist-upload`，ULID 已列在列表） | **跳過本守門的判斷整段**：不判 PRESENT／UNKNOWN、不判 stale-base、不備份（這是本單新增的覆寫語意，見 §2.2）。M＝R 時 #810 的「同位元組不重傳」照舊（上傳端既有判斷）。**成功後仍做條件記錄 `record_pushed`**（§3.3-4；使用者承擔旗標風險，但之後的編輯不應被誤拒） |
| **`override="revive"`**（`_push_back`） | **不是覆寫**：它只表示「`_push_back` 已確證這個 ULID 不存在」。守門看**實際用於上傳的最新列表**：該列表**沒有 `session.md` 這個鍵**（`{}`／缺 key）→視為 ABSENT、放行復活（與今天相同）；**`session.md` 鍵存在但 hash 為空字串、非 32 位 hex 或其他無效值**（檔案**存在**、只是沒回 hash，`store.py:1053-1059`）→**UNKNOWN、exit 8、不上傳**（**不能把「存在但 hash 無效」當成不存在**，v1.6 此處有誤）；該列表**有**有效 `session.md` md5（例如 `_push_back` 查到 rc=3 之後、chunks 的第二次 `list_one` 前，另一台發布了新版）→**當 PRESENT，照 §3.1 判斷表**（過期 exit 7；**不 override**）；該列表出現 `lease.json`→走 managed。無 raw 沒有第二次查詢，沿用 `_push_back` 緊接的那次（中間沒有別的 Drive 呼叫，明確接受） |
| `listed["session.md"]` 是 32 位小寫 hex（PRESENT，R＝該值） | §3.1 判斷表（M＝R 放行；R≠M 且 I＝R 放行；R≠M 且 I≠R／缺列→exit 7；索引讀出錯→exit 8） |
| 其他一切（dict 沒有 `session.md` key、值為 `""`／非 hex、`{}`）＝**UNKNOWN** | **fail-closed**：`REFUSED[ulid]="unverified"`、`LeaseError("unverified")`、exit **8**；不上傳、不確證；話術見 §2.2 |

### 2.2 拒絕訊息與出路（寫進話術與 README；文字刻意不稱旗標為既有語意）

UNKNOWN 的人話（`LeaseError` 訊息，經 `cache.push` 的「傳不上去：…」印出）：「雲端上沒有可用的 `session.md` md5（缺檔、缺 hash、列表不完整或查詢不到），為免蓋掉雲端上其實存在的版本，這次不傳。**暫時性的列表問題請稍後重試。若你已自行確認雲端沒有這個 session、或願意承擔蓋掉雲端版本的風險，可加 `--not-exist-upload`：對這個指令它會『略過本檢查、直接以本機版本覆蓋』（這是 #800 新增的覆寫用法）。**」README 的 `push session` 與 exit 碼表（8）補同一句。MLP 的 sidecar 把 exit 8 當成 `offline／lease_unverified`（§3.8），所以「重試」對自動化也是現成的路徑。

**旗標的誠實描述（REVIEW-800-5 中 4）**：
- 這是**本單擴大的旗標語意**：既有旗標只在「雲端沒有→傳回去」（`_push_back`，`cache.py:558-593`：定向查詢確證 rc=3 或 fresh 才傳，資料夾仍在就拒絕）；v1.5 另外讓它在 **unmanaged、ULID 已列在列表** 的 mirror push 路徑**略過新守門**。
- **使用者能確認什麼、承擔什麼**：旗標＝「我確認雲端沒有這個 session，或我接受蓋掉它」。若 `session.md` 其實存在（hash 永遠不回的來源就是這樣），旗標會**蓋掉雲端那一版**；若雲端有有效 md5 而且比 mirror 新，旗標**同樣蓋掉**（不是 stale-base 的出路，是覆寫）。這個許可**只限這一個新增分支**。
- **旗標不是所有 UNKNOWN 的出路**：空資料夾（`look.files={}`）與「ULID 不在整庫列表」仍走既有規則——前者 `cache.py:429-440` 的 `_absent`、後者 `cache.py:454-470` 的 `_push_back`（資料夾仍在則拒絕、只有 rc=3／fresh 才傳）——旗標不改變它們。

### 2.3 CLI 實際會走到哪裡（不改 `cache.push` 的空列表／缺列分流）

| 情形 | 既有行為（不改） | v1.5 |
|---|---|---|
| 略過整庫列表（1～16 個 id、無旗標）：定向查詢 `look.there=True` 且 `look.files={}`（空資料夾） | `cache.py:429-440`：`_absent(…, "沒有傳")` 並 `continue`（**不呼叫** `refuse_mirror`） | **不變** |
| 同上，`look.files` 非空但沒有可用 `session.md` md5（孤兒檔／缺 hash） | `cache.py:441` 直接 `_push_mirrored`，今天會補上 | **UNKNOWN→exit 8**（行為變更） |
| 整庫列表：ULID **不在**列表且無旗標 | `cache.py:446-452`：`_absent` | 不變 |
| 整庫列表：ULID 在列表、`listing[ulid]` 有有效 `session.md`（無旗標） | `cache.py:472` `_push_mirrored` | §3.1 判斷表 |
| 整庫列表：ULID 在列表、缺 `session.md` 或 hash 為空（無旗標） | 今天補上 | **UNKNOWN→exit 8**（行為變更） |
| `--not-exist-upload`：ULID **不在**列表 | `cache.py:454-470` → `_push_back`（既有規則；`cache.py:582-591`） | 不變；`_push_back` 呼叫 `push_mirror` 時傳 `override="revive"`（確證不存在的**證據**；若 chunks 的第二次列表又看見 `session.md`：有效 md5→當 PRESENT 判、不覆寫；鍵存在但 hash 無效→exit 8、不上傳；只有**沒有該鍵**才算仍不存在，§2.1） |
| `--not-exist-upload`：ULID **在**列表（不論有效 md5、UNKNOWN） | 今天走 `cache.py:472`，旗標沒有作用 | `cache.py:472` 改傳 `override="overwrite" if not_exist_upload else None`（一個傳遞參數）→ **略過守門整段、以本機版本覆蓋**（新增的覆寫語意）；M＝R 時仍不重傳（#810） |

**因此被消除的情形（REVIEW-800-5 中 1／2，逐條標「因簡化消失」見 §9.5）**：「`gone` 與有效 md5 矛盾」「旗標與同版／合法編輯衝突」「旗標與 chunks 二次列表的優先序」——旗標一旦為真就**不再看列表內容**，所以沒有交互可言。

### 2.4 不帶旗標時：守門用「最新那一份列表」，租約證據沿用 managed 分支（REVIEW-800-5 中 3）

- chunks 在整庫路徑（`listed_is_directed=False`）會再 `list_one` 一次（`store.py:2080-2082`、`2010-2022`），並把**這次**的結果傳給 `refuse_mirror`、也用同一份算 `same`／`needed`。守門與 #810 的 no-op 因此讀**同一份、最新**的 `on_drive`（不是整庫那份）。**不帶旗標時**：整庫是 UNKNOWN、`list_one` 回有效 md5→**照最新的有效 R 判 §3.1**（不 exit 8）；整庫有效、`list_one` 回 UNKNOWN→**照最新的 UNKNOWN exit 8**（不沿用較早的有效證據）。
- **租約**：`refuse_mirror` 把「實際用於上傳的那份列表」交給 `lease.gate`（`publish.py:108`，`gate` 的 `listed` 參數）。若這份列表（或 `gate` 因 seen 標記做的既有定向查詢）出現 `lease.json`，**走 managed 分支（既有 exit 7／8），不走本守門、旗標也不能覆寫**。本單**不新增**查詢；只保證既有取得的租約證據不被「先以較早的整庫資料判成 unmanaged」遮住（C-800-15）。

## 3. 方案（X：盡力的本地版本比對）

### 3.1 判斷（unmanaged、PRESENT；UNKNOWN 見 §2）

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

1. **捕捉 base（只捕捉、不判斷）**：`base = _index_base(paths, ulid, drive)`，**不經 `Index(paths)`**（它的建構會 `flock` 無期限等待、可在損壞／升版時刪庫重建，`store.py:4012-4065`，REVIEW-800-3 中 2；也會改變 managed 與 M＝R 的行為）。作法：先 `drive.check_deadline("索引")`（**`RemoteStop` 往上拋，不吞成 sqlite 警告**）；索引檔不存在→`("norow",)`；檔存在則 `sqlite3.connect("file:…/index.sqlite?mode=ro", uri=True, timeout=T)`，確認 `PRAGMA user_version == INDEX_VERSION` 且表齊（`_INDEX_TABLES`），`SELECT md5 FROM sessions WHERE ulid=?`→`("row", md5)`／`("norow",)`（表正常、沒這一列）；**任何 `sqlite3.Error`（含 `unable to open database file`、權限、busy、損毀、schema 不符）→`("error", exc)`，不當作 `norow`**（檔案存在時打不開不等於沒有索引）。`T = min(2.0, drive.deadline.remaining())`；沒有 deadline 時 `T = 2.0`。**期限的實際約束（REVIEW-800-4 中 6）**：在**每一個**可能阻塞的步驟（開連線、`BEGIN IMMEDIATE`、重算 mirror md5 的整檔讀取）**之前重算剩餘時間、之後重檢 `drive.check_deadline`**；可保證的是「步驟之間不超期」，**不保證單一步驟內部（SQLite 的 busy 等待上限＝`T`、整檔讀取）不跨過期限**——本機 I/O 沒有可中斷的 deadline。**每次可能等待的操作（開連線、`BEGIN IMMEDIATE`）都用「當時」的剩餘時間重設 busy timeout**（`T_i = min(2.0, 當時剩餘)`），**`COMMIT` 之前再檢查一次期限，逾期則 `ROLLBACK` 並拋 `DeadlineExceeded`（不是提交之後才說沒寫）**；若 busy 等待到頂時**期限已用完**（`T` 是被剩餘時間壓低的），拋 `DeadlineExceeded`（exit 11），**不當成警告吞掉**（deadline 優先於「任何 `sqlite3.Error`→警告成功」的一般規則）；若只是撞到 2.0 s 的上限而期限仍有餘，才警告並略過（推送仍成功）。
2. `data = (folder / "session.md").read_bytes()`（既有）；`M = md5(data)`；從 `data` 解 raw block。
3. **所有後續動作都用 `data`**：守門（`refuse_mirror(…, mirror_md5=M, base=base, snapshot=data, override=…)`（`None`／`"overwrite"`／`"revive"`））、備份、上傳、驗證、記錄。
   - chunks 分支：已經是（`store.py:2038` 把 `data` 寫進暫存）。
   - **無 raw 分支**：`_push_session_md_only` 目前 `md5_file(folder/"session.md")` 並直接 `drive.upload(folder / "session.md", …)`（`store.py:1971-1976`）。改簽名為 `_push_session_md_only(drive, paths, ulid, listed, data, digest)`：在 `paths.state / f"pushbatch-{pid}"`（同 `_push_chunked` 的位置與清理，`finally` 清掉）把 `data` 寫成暫存 `session.md` 再 `drive.upload`。
4. 驗證 Drive 的 md5＝M 之後，**條件記錄索引**：`record_pushed(paths, ulid, expect=base_md5, md5=M, header, body, deadline)`（`store.py` 模組函式，**不是 `Index(paths)`**）：
   - 前置：捕捉到的 base 是 `("row", I)`，且（判斷表走的是「I＝R 放行」那格，**或 `override="overwrite"` 且上傳驗證成功**）；M＝R（no-op）、`norow`、`error` 不寫。**override 成功也走同一個 `record_pushed`（與一般成功同一個函式、同樣的 E5／E7 檢查，不繞過）**：理由是此時雲端已＝M（上傳驗證過），索引記成 M 是真實的；不記的話使用者承擔旗標風險後的下一次**不帶旗標**編輯會因 I≠R 被誤拒（REVIEW-800-6 中 2）。若 base 是 `norow`／`error`，仍不寫（保守），那種情況下一次編輯會被拒、需備份＋pull，已在 §3.7 限制揭露。
   - 先 `drive.check_deadline("索引")`；索引檔不存在→略過；`sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=T, isolation_level=None)`（**`mode=rw` 不會建立檔案**：即使「檢查存在」與「open」之間檔案被移除，也只會 `unable to open`→略過並警告，不會建出空庫；**不 `flock`、不升版、不重建**），驗 `user_version`／表，不符→略過並警告。
   - 一個 `BEGIN IMMEDIATE` 交易內：(i) 讀這一列的 md5，**不等於 `expect` → ROLLBACK、不寫**；(ii) **讀 mirror 的 `session.md` 重算 md5，不等於 M（mirror 已被別的行程換掉，例如 `remember` 已複製、索引尚未寫）→ ROLLBACK、不寫**；(iii) 通過才刪舊列＋寫新列＋清 `cloud_missing`，COMMIT。寫入用的是從 `Index.put` 抽出的**交易內共用函式**（`_write_row(db, ulid, md5, header, body)`；`Index.put` 改成 `with self._tx(): _write_row(...)`），不是在交易內再呼叫 `put`（它會再 `BEGIN`），所以 `sessions`／`fts`／`cloud_missing` 維持同一個交易的原子性。
   - 任何 `sqlite3.Error`（含 busy）→警告、不寫、推送仍成功，**例外：期限已用完時一律 `DeadlineExceeded`（exit 11），優先於警告**。
5. **後果（寫明）**：條件不成立時**不寫、索引保持原樣**（E5：保留較新的那列；E7：仍是 base）；下一次 push 時 I≠R（R 是剛推上去的 M），會被保守拒絕（備份＋pull 後恢復）；若 outbox 之後成功發布，則 R＝M＝I 恢復一致。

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
| UNKNOWN（§2.1：缺 key、空 hash、空列表、漏檔） | 放行後 `drive.upload`（可能盲寫） | **fail-closed 8**（不帶旗標）；出路＝重試，或 `--not-exist-upload`（新增的覆寫用法，§2.2；對空資料夾與「ULID 不在列表」無效，§2.2、§2.3） |
| managed、或 M＝R，遇索引 busy／損毀 | （不適用） | **不新增拒絕**（base 只捕捉不判斷；唯讀連線無建檔／重建副作用） |

- **#695**：managed 分支、`lease.gate`、碼表、exit 7／8、marker／JSON 格式不動；J-695-24 被修訂的範圍＝「mirror push、PRESENT、R≠M 且 R≠I」；exit 7 語意由「租約衝突」擴為「unmanaged 的雲端版本與這台記錄不同」，README exit 碼表補一句；PR 說明貼 J-695-24 原文與新文。
- **#744**：Drive 呼叫的期限規則不變（本單不新增 Drive 呼叫）；本機 sqlite（捕捉與記錄）**兩端都**用 `min(2.0, 剩餘期限)`＋先 `check_deadline`，`DeadlineExceeded` 往上拋、不吞；**不經 `Index(paths)`，所以沒有無期限的 `flock`／重建**；`sqlite` busy 時的實際耗時**未量測**（上限由參數保證）。
- **#826**：`import --session` 走 outbox，不經守門；離線情形**未實跑（未驗）**。
- **#870**：背景 sync 與 push 的交錯見 E2／E3／E7。
- **離線 stage／import**：outbox 路徑不經 `refuse_mirror`（只有兩個呼叫點）；本地保存與 outbox 保留不受影響（讀碼）。
- **`listed=None` 的直接呼叫**（只出現在測試）：不套用本守門（§2.1）；`lease.gate` 的既有行為不變。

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

### 3.7 已知限制：可貼 #800 單的文字，與要同步的主 spec 位置（PMO 追加 (b)）

**可貼到 #800 單的「已知限制」**（原樣貼上即可）：

> **#800 已知限制（設計 v1.4，PR-1／PR-2 合併後仍成立）**
> 本單對 **unmanaged** session 的 `agora push session <id>`（mirror push）加上「盡力的本地版本比對」：雲端 `session.md` 的 md5 與本機 mirror 不同、而且不等於本機索引上次記錄的版本時，**不覆寫**（exit 7，拒絕當下先備份 mirror 到 `<state>/push-rejected/`，再請 `agora pull`）；雲端 md5 不可用（缺檔、缺 hash、列表不完整、查詢不到）時 exit 8，不上傳。**這不是 compare-and-swap；保證只在「索引記的版本真的是這台上次看到的雲端版本、且比對到上傳之間沒有競爭」時成立。以下情形仍不保護：**
> 1. **本機 mirror 被還原成舊版**（或被未協調的寫入換回舊值），而雲端自上次記錄後沒有變：md5 沒有順序，與「手動編輯 mirror」不可分，會放行。要擋只能「mirror 與雲端不同就一律拒絕」，代價是拿掉「pull 後編輯 mirror 再 push」的流程（已決定不採）。
> 2. **比對到上傳之間的競爭（TOCTOU）**：Drive 沒有 compare-and-swap；窗口＝無 raw 一次上傳、chunks 先傳缺的段再傳 `session.md`（大 raw 可能數分鐘）。managed session 由租約保護，unmanaged 沒有。
> 3. **檔案／索引交錯**：`remember` 先寫 mirror、後寫索引；若另一行程在中間中止或索引寫入失敗，會留下「mirror 新、索引舊」；條件記錄只序列化 SQLite 寫者，不序列化檔案替換。相同 md5 的 ABA、索引庫被替換也不在保證內。
> 4. **outbox 更新條目（`continue`、`import --session` 寫回、背景上傳器）對 unmanaged 的過期 `base_md5`**：本單**未覆蓋**，實測雲端會被蓋成第三版；另單追蹤（#<待開>）。
> 5. **索引重建、缺列**時只是偏保守地拒絕（exit 7），不是保護。
> 6. **行為變更與新增的旗標語意**（含 `_push_back` 復活：rc=3 之後若最新列表又看見有效 `session.md`，當 PRESENT 判而不覆蓋；覆寫成功後若索引列不存在，下一次不帶旗標的編輯會 exit 7，需備份＋pull）：只有孤兒檔的資料夾、列表缺 md5 的項目，今天 push 會補上；本單起 exit 8。**`--not-exist-upload` 在 unmanaged、ULID 已列在列表的 mirror push 上，新增「略過本檢查、直接覆蓋」的語意（不是既有語意）**：使用者承擔蓋掉雲端版本的風險（含雲端其實有較新或有效的 `session.md`）；對空資料夾與「ULID 不在列表」，旗標仍只走既有 `_push_back` 規則，不保證是出路。永遠不回 md5 的來源只剩旗標覆寫。
> 7. 拒絕之前若背景 `sync` 已用雲端版本覆蓋了 mirror，尚未讀到的本機編輯已不在，備份補救不了（既有行為）。

**要同步的主 spec 位置（PM 在 PR 收尾處理；本設計不改 `openspec/specs/`）**：
- `openspec/specs/session-sync/spec.md`：`### Requirement: push 只寫回該寫的檔案`（第 30 行起）——(i) 內文「同名覆蓋」需加例外句：**unmanaged 且雲端版本與這台上次記錄的不同時不覆寫**；(ii) `#### Scenario: 覆蓋雲端的版本`（約第 37 行）加前提「雲端自本機上次記錄後沒有變」；(iii) 新增 Scenario：**雲端較新（unmanaged）→ exit 7、不覆寫、有備份**、**雲端 md5 不可用 → exit 8**、**`--not-exist-upload` 覆寫 UNKNOWN**。
- `openspec/specs/session-sync/spec.md` 另需寫明 **`--not-exist-upload` 的新增覆寫用法**（略過 unmanaged 的 stale／UNKNOWN 檢查）；README 的 `--not-exist-upload` 說明同。
- 同檔或 `docs/design.md` 的 exit 碼表（README「exit 碼」表第 7、8 列）：7 的語意由「租約衝突」擴為「…或 unmanaged 的雲端版本與這台記錄不同」；8 補「雲端 md5 不可用」。
- 已知限制（上列 1～5）建議放進 spec 的 `#### Scenario` 之外的**備註段**，不要寫成 MUST。
- #695 的 J-695-24 原文（`publish.py` 模組說明：「Every other session takes the existing path unchanged, so an ordinary publish, a mirror push of an edited mirror, … behaves exactly as on main」）在 PR 說明貼原文與新文。

### 3.8 MLP 有沒有對單一 id 做 mirror push（PMO 追加 (a)；讀 MLP `origin/master`，唯讀）

**版本與方法**：`/home/worker/work/MyLinuxPool` 的預設分支是 **`master`**（不是 main；工作樹乾淨、與 `origin/master` 同步，`cfbd96185 Merge pull request #2887 …`，12-19）；只用 `git grep`／`git show origin/master:<path>`，未切 branch、未改任何檔。

**結論：有。** 孿生（twin）切換流程對**單一 id**呼叫 `agora push session <id>`：
- 指令組裝：`modules/sidecar/src/sidecar/adapters/session/agora/session_admin.py:344` 原樣 `'push': ('push', 'session'),`；`:383` 原樣 `if args[:2] == list(_COMMANDS['push']): return len(args) == 3 and _id_ok(args[2])`（**只允許恰好一個 id，不允許 `--all`**）；`:868` 原樣 `output = self._call(_build('push', ref.value), self._bound('push', timeout), classify_deadline=True, classify_lease=True)`。
- 呼叫者：`modules/sidecar/src/sidecar/core/twin_runner.py`——`_precheck`（docstring 原樣「Push roleless T with bounded retry under precheck budget, before closing S.」，約 `:3444-3474`，呼叫 `self._session_admin.push(run.T, timeout=call_timeout)`）；step 2「push(T) with bounded exponential retry」（約 `:3840-3861`，`pushed = self._session_admin.push(T, timeout=call_timeout)`）；rollback／barrier（約 `:4620-4640`，`self._push_with_retry(run, ref, budget, …)`）。`T` 是孿生的**目標 session**。
- **exit 碼的映射**：`session_admin.py:641-643` 原樣 `elif classify_lease and result.returncode in (7, 8): code = 'refused' if result.returncode == 7 else 'offline'; reason = 'lease_conflict' if result.returncode == 7 else 'lease_unverified'`；`:672-675` 同樣把 7→`_Exit2Error('refused', 'lease_conflict')`、8→`_Exit2Error('offline', 'lease_unverified')`。**對 #800 的意義**：新的 stale-base（exit 7）在 sidecar 會顯示成 `refused／lease_conflict`（原因字串名稱不精確，但流程上是「拒絕、不關 S」）；UNKNOWN／索引錯誤（exit 8）會顯示成 `offline／lease_unverified`（走重試）。**未驗**：`refused` 與 `offline` 的 `retryable` 實際值（`session_admin_error` 的欄位在本次沒有讀）；T 在這個時點是否一定在 outbox（若是，`push` 先送 outbox、對該 id 的 mirror push 不會走到守門）。
- **沒有**對 `push session --all` 的呼叫：`git grep` 搜 `modules`、`scripts`、`shared-configs`（`origin/master`）找不到程式呼叫；`--all` 只出現在文件與 README 的建議呼叫順序。**所以 README 建議的「先 `push session --all` 再搬 cache」在 MLP 程式裡未實作（未驗是否另有 shell 腳本在 repo 之外）**。
- 另有一處寫進 `openspec/changes/sidecar-cross-machine-session-lock/writer-inventory.md:28`（原樣 `| push | :630-632 | twin_runner.py:2268,2719,2750 | agora push session …（('push','session')） | 無（PR-4e） |`）——行號是舊的盤點，以上面的行號為準。

**對本設計的結論**：G2／孿生切換**確實會**對單一 id 做 `agora push session <id>`，所以 #800 的 exit 7／8 **會被 MLP 看到**；兩者都落在 sidecar 既有的 `lease_*` 分類內，不需要 MLP 改碼就不會被當成未知錯誤（**未驗**實際重試行為與 `retryable`）。MLP 側若想區分「租約衝突」與「stale-base」，那是 MLP 的分類字串問題，建議 MLP PM 評估，**不是本單的前提**。

### 3.9 孿生切換「回退」：先 strict sync、再 `push session <id>`，在 #800 守門下還會 exit 7 嗎？（PMO 追問；沒有新機制）

**簡答**：**strict sync 完整成功之後**，對**這個 session**再 push，**不會**因 #800 守門回 7（M＝I＝R，走「同版 no-op」）；**仍會 7 的條件只有兩類**：(A) strict sync **沒有真的對齊**（逾時 exit 11、離線 13、限流 12，或該 session 沒被這輪處理），雲端又比本機新；(B) strict sync 之後、push 之前**別的寫者又發布了新版**（這種 7 是對的，要再 strict sync 一次）。另外兩個「不是 #800 的 7」要分清：managed 的租約／base 的 7／8（既有，#695）；以及 outbox 待送條目被 strict sync 順手送出時**蓋掉別人的新版（路徑 D，不是 7，是靜默覆蓋）**。

**依據（`df7c9148`）**：
- 回退用的 strict sync 是非節流的整輪同步：`search --strict` 走 `store.sync(paths, throttle=False, strict=True, strict_missing=True, …)`（`cli.py:630`）；`edit --expect-tags`（MLP 的 `set_tags`）自己也先做同樣的 strict 預檢（`cli.py:3449`，原樣 `index = store.sync(paths, throttle=False, kick=False, strict=True, strict_missing=True, deadline=_remote_deadline())`）。
- `_sync_round` 對每個雲端有的 session：先 `kick_uploader`（`store.py:4653`）；在 outbox 的（`guard`）跳過（`store.py:4688` `if u in guard:`）；`before.get(u) == f["session.md"] and mirror 存在` → 視為已對齊、略過（`store.py:4696`）；否則下載並 `index.put(ulid, files.get("session.md"), hdr, body)`（`store.py:2099-2109`，`mirror_one`）——**所以成功處理過的 session：mirror＝I＝R**；本機比列表新（`_local_ahead`，`store.py:4526`、`4749`）則保留本機。
- push 的守門只看 M、R（`listed`）與捕捉的 I（§3.1）。

**逐格走判斷表（unmanaged；R＝push 當下雲端 `session.md` md5，M＝mirror，I＝索引）**：

| # | strict sync 之後、push 之前的狀態 | 判斷（§3.1） | push 結果 |
|---|---|---|---|
| 1 | 對齊：M＝I＝R（成功處理過；含「列表沒變」「剛下載」） | M＝R | **exit 0，不重傳**（實測 R1、R3：strict→push 0；strict→CAS edit→push 0） |
| 2 | M≠R、I＝R（strict 後使用者又手動編輯 mirror，雲端沒動） | I＝R 放行 | exit 0（合法編輯） |
| 3 | **(A) strict sync 沒對齊**（exit 11／12／13，未處理到該 session）：M＝I＝舊版≠R | I≠R | **exit 7**（實測 R6：strict 被 2 s 期限切斷 exit 11，M＝I＝舊≠R，push→7）；對照 R2：完全沒 strict 也是 7 |
| 4 | **(B) strict 之後別台又發布**：M＝I＝R_old≠R_new | I≠R | **exit 7**（實測 R4）；這是對的：回退不應蓋掉別台剛發布的新版；再 strict sync 一次就對齊 |
| 5 | 兩邊都動：M≠I、R≠I（strict 沒覆蓋掉本機未送的編輯，且雲端又變） | I≠R | exit 7（分叉；備份＋pull） |
| 6 | 該 session 在 strict 中被當成「未完成」（`index.drop`＋mirror 刪，raw 還沒齊） | — | **不是 7**：`本機沒有這個 Session，先 pull 或匯入`（`cache.py` `_push_mirrored`），一般失敗 |
| 7 | 索引缺列（`norow`） | M≠R 時缺列→7 | 成功 strict 之後不會缺（`mirror_one` 會 `index.put`）；缺列只出現在索引被刪／重建後、且尚未 strict 到它 |
| 8 | **outbox 有待送條目**（回退前本機已有未送編輯）：strict 的 `kick_uploader` 會**先送出它**（`store.py:4653`） | 不經 mirror 守門（outbox 路徑） | **不是 7**；實測 R5：本機 pending（M＝mine）＋他台 V2' → strict → 條目被送出，**雲端＝mine，V2' 被靜默蓋掉**、之後 push exit 0。這是**路徑 D（本單未覆蓋）**，不是 #800 的拒絕 |
| 9 | managed（有租約） | 不經本守門 | 既有 #695：他人佔有 7、M≠R 或無法確認 8；與 #800 無關 |

**回退流程的建議（只用既有行為，不新增機制；給 MLP PM 評估）**：(1) strict sync 的**退出碼要檢查**：非 0 就不要 push（case 3 就是這樣來的）；(2) strict 之後盡快 push，若仍 7（case 4），**再 strict 一次**再 push 一次（雲端確實有新版，不是守門誤拒）；(3) 若回退一開始就有本機未送條目（case 8），**先確認它該不該送**——strict 會順手送出並可能蓋掉他人版本（路徑 D，另單）。

**測試方法與範圍（如實）**：假 rclone、隔離環境、前景（`AGORA_UPLOAD=inline`）、`timeout 110`；守門用**副本上的原型**（只加 unmanaged 的 I≠R→`stale-base`，晚讀索引），**不是 PR-2 的實作**；`m800/test_probe_800_rollback.py`、`m800/probe-rollback.txt` 保存了探針與原樣輸出（探針已從 worktree 移除，repo 沒有變動）。**未驗**：(a) MLP #2937 實際卡住的 7 是不是這幾格——也可能是 managed 的既有 7（case 9），我沒讀 #2937；(b) 真 Drive 的 strict 對齊時間與逾時機率；(c) MLP 回退在 strict 與 push 之間的實際間隔。

## 4. 契約（C-800-n）

共同做法：`tests/unit`，`env` 假 rclone；「另一台」＝另一組 `AGORA_CACHE_DIR`／`AGORA_STATE_DIR`；本機 `store.sync(kick=False)`；整庫分支 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)`；呼叫數讀 `calls.log`。**每條涉及 session.md 內容的契約，無 raw（`kind none`）與 chunks 兩種 raw 都要測；CLI 分支要走真正的 `cache.push`／`cli.main`。**

### 4.1 契約表（PR-1：C-800-14；PR-2：其餘）

| # | 契約（輸入 → 輸出／錯誤） | 轉紅點 |
|---|---|---|
| C-800-1 | **A1 略過分支**：unmanaged、mirror＝V1、索引＝V1、雲端＝V2'、outbox 空 → `push session <id>`：exit **7**；雲端 `session.md` 仍是 V2'；mirror、outbox 不變；stderr 內**依序**有 marker 行 `agora-lease-conflict agora:<U>` 與緊接的 JSON 行 `{"id": "agora:<U>", "code": "stale-base"}`（同 ID；不要求它們相對於人話的先後）；另有一行人話含備份結果；備份成功時 `<state>/push-rejected/<U>-<M>.md` 存在且位元組＝快照 | 拿掉守門→exit 0＋雲端變 V1；改碼→exit 紅；marker 與 JSON 合併／不同 ID→紅 |
| C-800-2 | **A2 整庫分支**：同 C-800-1，`DIRECTED_BATCH_MAX=0`，斷言走了整庫 | 只在略過分支加→紅 |
| C-800-3 | **合法編輯與連續編輯**：pull 後編輯 mirror、雲端沒動→exit 0、雲端＝mirror；**同案例的 `lsjson`／`copy`／`copyto` 次數與改動前一致**（PR 內先量基準寫死）；連續兩次「編輯→push」第二次也 exit 0（靠條件記錄成功）。**交錯的真測試分兩格（不宣稱全時序）**：(a) E5：推送途中另一行程 `remember` V2 並**完成索引**→V2 的索引列、mirror、outbox 都不倒退、雲端是 V1 快照；其後 outbox 發布 V2，再 push 不被誤拒；(b) E7：另一行程 `copy_atomic` V2 到 mirror 但**尚未寫索引**→不記錄（索引仍是 base）；之後該行程分別「索引寫成功」（終態索引＝V2）與「中止」（終態索引＝base，**記錄為已知限制 K1，斷言不崩潰、不上傳**） | M≠R 一律拒絕→紅；無條件寫索引→(a) 紅；不重算 mirror→(b) 紅；沒有記錄→第二次紅；多打 Drive→次數格紅 |
| C-800-4 | **分叉、缺基底、索引錯誤（參數化）**：(a) M≠I 且 R≠I→exit 7、雲端不變、備份；(b) 索引檔不存在或表正常無該列→exit 7；(c) 索引檔**存在但開不了**（權限、`unable to open`、損毀、schema 不符、busy）→exit 8、無上傳，**且不被判成 `norow`**；(d) **M＝R 或 managed 時索引錯誤不產生新拒絕**；(e) `pull` 後再 push 恢復；(f) 短 deadline 下（push 期限）：**測試要區分三個時點**——「`COMMIT` 前已到期」必 `ROLLBACK`、索引維持未寫、exit 11；「busy 等待到頂」：期限已用完→exit 11，**期限仍有餘（只撞到 2.0 s 上限）→警告、推送仍成功（exit 0）**；「`COMMIT` 進行期間才到期」→**不斷言未提交**（以 `COMMIT` 實際結果為準，設計不保證單步內部不跨期限）。**期限已用完時**捕捉與記錄在每個阻塞步驟前後重檢，`DeadlineExceeded` 往上拋（exit 11），**busy 等待到頂而期限已用完時也拋 exit 11、不變成 sqlite 警告（deadline 優先於「任何 `sqlite3.Error`→警告成功」）**；**`COMMIT` 前逾期→`ROLLBACK` 並拋，索引維持未寫（不是提交後才宣稱沒寫）**；只撞到 2.0 s 上限而期限仍有餘→警告略過、推送仍成功（exit 0）；斷言**不保證**單一步驟內部不跨期限（已知範圍） | (b)(c) 放行→紅；(c) 判 norow→紅；(d) 開頭就判斷→紅；(f) 吞掉 RemoteStop→紅 |
| C-800-5 | **同版與單一證據來源**：M＝R→session.md 不重傳（併入既有 #810 回歸：擴充其斷言，不新增測試檔）；**守門比對的 R 與 #810 的「是否上傳」判斷（`listed.get("session.md") != digest`／chunks 的 `same`）讀的是同一個 `listed` 值**（v1.4 沒有第二個 R 來源；以 spy 斷言 `refuse_mirror` 不另查） | 守門另用別處的 R→兩者不一致時紅 |
| C-800-6 | **UNKNOWN 一律 exit 8（不帶旗標），與 CLI 分支（§2.3）**：(a) 直接測 `publish.refuse_mirror`：`listed={"session.md": <hex>}`→PRESENT；`{}`、`{"other": …}`、`{"session.md": ""}`、`{"session.md": "not-hex"}`→exit 8、無上傳、**無任何額外 Drive 呼叫**；(b) **真正的 CLI 各分支**（不只直接呼叫守門）：略過分支＋孤兒檔資料夾→exit 8；略過分支＋空資料夾→**既有** `_absent`「沒有傳」（不變、不是失敗）；整庫＋ULID 在列表缺 `session.md`／空 hash→exit 8；整庫＋ULID 不在列表→既有 `_absent`；`--not-exist-upload`＋ULID 不在列表→既有 `_push_back` 規則（rc=3／fresh 可復活，其餘拒絕）不變，且復活不被新守門擋（`override="revive"`，最新列表無有效 `session.md`）；(c) 無 raw 與 chunks 各一格；(d) 既有「復活」「新 Drive」「空列表／缺 md5」測例**逐測例標明意圖是否改變**：復活與新 Drive 不變（一字不改仍綠）；「列表缺 md5／孤兒檔的 push」意圖由「照傳」改為「exit 8；`--not-exist-upload` 可覆寫」——預期改變的測例在 PR 內逐一列出；(e) production 的三個呼叫點（`cache.py:441`、`472`、`593`）**以 spy 觀察 `lease.gate`／`refuse_mirror` 實際收到的 `listed` 參數不是 None** | UNKNOWN 放行→紅；UNKNOWN 時多打 Drive→呼叫數格紅；production 呼叫點傳 None→(e) 紅；`_push_back` 不傳 `revive`→復活被擋（紅） |
| C-800-15 | **租約證據沿用 managed 分支（中 3；v1.6 修正敘述）**：以 `lease.gate` 實際取得的 listed／定向查詢為準，**不假設**列表一定帶 lease。**拒絕格**：(a) chunks（整庫路徑）：初次整庫列表無 `lease.json`、`list_one`（**實際用於上傳的那份**）出現 `lease.json`＋有效 md5，且 **M≠R 或持有者是他人**→既有 exit 7（他人佔有）／8（M≠R，`publish.py:112-113`）、無上傳，**不被較早的整庫資料判成 unmanaged 遮住**；(b) 無 raw：`listed`（整庫項目或 `_directed_look`）直接帶 `lease.json`，或本機有 seen 標記使 `lease.gate` 做既有定向查詢→同上；(c) 只有 `lease.json`、無 `session.md`→既有 `unverified`（`lease.py:244-245`）、無上傳；(d) 帶 `--not-exist-upload`（`overwrite`）時租約仍擋；(e) `_push_back` rc=3 後 chunks 的 `list_one` 看見租約→走 managed、不復活。**成功對照格**：**自己的有效租約且 M＝R**→放行、#810 不重傳（managed 既有行為，本單不改）。(f) 全程 Drive 呼叫數與改動前相同；無 raw 與 chunks 各一格，並分別標明租約證據的來源（`list_one`／整庫項目／`gate` 定向查詢） | 守門先用整庫資料判 unmanaged 後不再看後查列表→(a) 紅；旗標覆寫租約→(d) 紅；把自己的有效租約＋M＝R 也拒絕→對照格紅；多查→(f) 紅 |
| C-800-16 | **最新列表為準（不帶旗標，§2.4）**：chunks 整庫路徑：UNKNOWN→`list_one` 有效 md5→照最新 R 判 §3.1（過期 exit 7、同版不重傳、合法編輯放行）；有效→`list_one` UNKNOWN→exit 8（不沿用較早的有效證據）；兩次都 UNKNOWN→exit 8；守門與 `same`／`needed` 讀同一份 `on_drive`（spy 斷言） | 沿用較早的列表→兩格之一紅；守門與 no-op 讀不同份→紅 |
| C-800-17 | **旗標覆寫與復活（新增語意，§2.1／§2.2）**：(A) `overwrite`（unmanaged＋`--not-exist-upload`＋ULID 在列表）：(a) UNKNOWN→放行覆蓋；(b) 有效 md5 且雲端較新（I≠R）→**覆蓋**（不是 exit 7，使用者承擔；測試明寫這是新增語意）；(c) M＝R→session.md 不重傳；(d) 空資料夾、ULID 不在列表→仍走既有規則；(e) 不產生備份檔；(f) 拒絕訊息與 README 含「新增的覆寫用法」字樣（grep）；(g) **延續情境（中 2）**：覆寫成功（索引列＝V0、雲端 V2→M＝V1 覆蓋）→再編輯成 V3→**不帶旗標** push→exit 0、雲端＝V3（因為 override 成功後做了條件記錄，I＝V1＝R）；`base` 為 `norow` 時覆寫成功但不記錄，**下一次不帶旗標編輯 exit 7（已知、README 揭露）**。(B) `revive`（`_push_back`）：(h) rc=3 且最新列表無 `session.md`→復活放行（無 raw 與 chunks）；(i) **rc=3→chunks 第二次 `list_one` 看見他台新發布的有效 md5（unmanaged）→當 PRESENT 判，I≠R→exit 7、雲端仍是他台版本、不覆蓋**；(j) rc=3→`list_one` 看見 `lease.json`→managed 路徑、不復活；(k) fresh（新 Drive）→復活放行；(l) rc=3→第二次列表仍空（缺 `session.md` 鍵）→**放行復活**（保留：rc=3 持續成立時復活仍成功）；**(m)（v1.7）rc=3→第二次列表回 `{"session.md": ""}`（檔案存在、無 hash；`store.py:1053-1059`）→exit 8、無任何上傳呼叫、雲端保留他台新版（unmanaged）；(n)（v1.7）rc=3→第二次列表回 `{"session.md": "not-hex"}`（非 32 位 hex）→同 (m)**；(m)(n) 無 raw 與 chunks 各一格（無 raw 沒有第二次查詢，直接以 `listed` 為 `{"session.md": ""}`／非 hex 呼叫守門的 `revive` 路徑）。**(m)(n) 屬 PR-2（守門）**，實作審查**必須實跑改壞轉紅**（把「鍵存在但無效」改回當 ABSENT → (m)(n) 紅）。 | 旗標不傳進守門→(a)(b) 紅；`revive` 被當 `overwrite`→(i) 紅（蓋掉他台版本）；`revive` 對「鍵存在但 hash 空／非 hex」放行（當 ABSENT）→(m)(n) 紅（盲寫）；override 成功不記錄→(g) 紅；旗標改變 (d)→紅；文字稱「既有語意」→(f) 紅 |
| C-800-7 | （併入 C-800-4） | — |
| C-800-8 | **交錯（§3.3 E1～E7）**：E1 不保護——測試記錄行為（`I＝R`、M 舊→放行），decisions 標已知限制；**E2 兩個排程**：正確讀序（sync 在 I 與 M 之間完成→M＝R no-op、不拒不傳）與**反事實**（`monkeypatch` 逆序，先 M、sync 完成、再 I→**斷言確實誤放行並上傳舊 M**，證明測試敏感）；E3 M 之後 `stage`＋`remember`→快照照推（既有 `test_segment_write.py` 兩測試維持）；E4 無 raw 與 chunks：讀後把 mirror 換成 V2→上傳的位元組＝快照、驗證與記錄用快照；E5、E7 見 C-800-3；E6 不測（已知限制） | 無 raw 仍上傳 mirror 檔→E4 紅；讀序顛倒→E2 正確排程變誤放行（紅） |
| C-800-9 | **B 路徑（檢查後才 stage）**：略過分支、unmanaged、雲端＝V2'、mirror＝V1，**注入點在最後一次 `_waiting` 檢查之後**（包裝 `store._directed_look`：回傳前 `store.stage` 一筆新版、**不 `remember`**；前置斷言 `_waiting` 為假）→exit 7、雲端仍 V2'、outbox 條目還在 | 守門只看 `staged` 快照→紅 |
| C-800-10 | **managed 不變**：managed、mirror≠雲端→仍 exit **8**；managed 且 M＝R→放行；managed 時索引壞也不改行為（併 C-800-4(d)）；沿用 #695 既有測試一字不改 | 新判斷放到 managed 之前／開頭讀索引並拒絕→紅 |
| C-800-11 | **條件記錄單元（`record_pushed`）**：(a) 條件成立→`Index.md5`＝M（用快照，不重讀 mirror）；(b) 索引列已被改（E5）→不寫、回 False；(c) mirror 重算≠M（E7）→不寫；(d) 索引檔不存在／schema 不符／`unable to open`→略過並警告、**不建庫（含「檢查存在後、open 前檔案被移除」的競爭：結果不得出現新建的空 `index.sqlite`，用 `mode=rw`）**、不重建、**不 `flock`**；(e) **持有 `index.lock` 的另一行程存在時，推送仍在期限內完成**（因為不經 `Index(paths)`）；(f) busy（另一行程持寫鎖）→在 `T` 內放棄、警告、推送仍成功（**僅限「期限仍有餘」；期限已用完則 exit 11，與 C-800-4(f) 一致**）；(i) **override 成功也經 `record_pushed`**，E5／E7 檢查不被繞過（索引列已被改或 mirror 已被換→不寫）；(g) `DeadlineExceeded` 不吞；(h) 寫入用 `_write_row`，`sessions`／`fts`／`cloud_missing` 原子（交易中途失敗三表都不變）；無 raw 與 chunks 各一格 | 無條件寫→(b) 倒退；用重讀 mirror 記錄→(c) 紅；走 `Index(paths)`→(d)(e) 紅；吞 RemoteStop→(g) 紅 |
| C-800-12 | （決策文件：D 未覆蓋；K1／K2 已知限制；不是測試） | — |
| C-800-13 | **備份失敗與一致性**：(a) 寫入失敗（`monkeypatch` 讓寫備份丟 `OSError`）→仍 exit 7、人話含「沒有備份成功」且**不含**「已另存」；(b) 同名檔存在但損毀→原子重寫、成功話術；重寫也失敗→失敗話術；(c) 同名併發（兩個行程寫同一份）→最後檔案位元組＝快照、無殘留暫存檔；(d) 備份位元組＝守門快照（守門與備份之間換掉 mirror 也一樣）；無 raw 與 chunks 各一格 | 失敗仍說已另存→紅；失敗改碼→紅；備份重讀 mirror→(d) 紅 |
| C-800-14 | **PR-1（快照貫穿；併發行為修正）**：無 raw：(a) 讀 `data` 後把 mirror 換成 V2 → 上傳到 Drive 的位元組＝快照 V1；(b) 守門後換 → 同；(c) 上傳進行中換 → 同；(d) 暫存檔寫入失敗（`monkeypatch` 讓 `_write_file` 丟 `OSError`）→`StoreError`（「傳不上去」）、**無上傳呼叫**、`pushbatch-<pid>` 清乾淨；(e) 上傳中 `KeyboardInterrupt`／期限用完→暫存清乾淨；(f) managed 與 `--not-exist-upload` 復活路徑結果不變；(g) 無競爭時結果、exit 碼、Drive 呼叫數**與改動前相同** | 仍上傳 mirror 檔→(a)(b)(c) 紅；清理在 `finally` 外→(d)(e) 紅 |

### 4.2 既有測試

- **預期要改（1 處，PR-2）**：`test_cache.py::test_push_checks_the_md5_drive_reports`——夾具把 `list_one` 一律謊報成 `{"session.md": "0"*32}`，新守門先於「md5 不符」觸發（I≠R）。改成只在**上傳之後**的那次呼叫謊報，保留「`md5 不符`」的斷言。
- **維持原預期（PR 內要實跑確認；原型是晚讀索引的版本，未驗證早讀版本）**：`test_segment_write.py` 兩個在 `raw_segments` 第一次呼叫時 `stage`＋`remember` 的測試（E3）。先捕捉 I，這些注入不改已捕捉的 I，守門與快照維持原斷言——**不能以「新守門應拒絕」為由刪掉快照保證**。
- `test_push_deadline_777.py::…[sigterm]`：原型第一輪紅；補記錄後的重跑沒再跑；PR 內先確認它在 main 是否本來就不穩。

## 5. 精簡

- 砍掉：另設同步基底記錄（Y）、新互斥、新環境變數／旗標／exit 碼／marker、傳前再查（J-800-5）、路徑 D 的修補（另單）。REVIEW-800 精簡全採（契約 5 併 #810、7 併 4、12 留決策文件）。
- 重用：呼叫端的 `listed`、`Index._tx` 的 `BEGIN IMMEDIATE` 與抽出的 `_write_row`、`publish.REFUSED` 與 `cli._lease_exit`、`_push_chunked` 的 `pushbatch-<pid>` 暫存與清理、`write_atomic` 的形狀。
- **估計（未實作驗證；v1.4 下修，v1.5 不變：`override` 取代 `gone`，行數相同）**：PR-1 src 約 25 行、測試約 130 行（C-800-14）；PR-2 src 約 85 行（`publish.py` 約 +25：三態、`gone`、`base`、備份呼叫；`store.py` 約 +55：`_index_base` 唯讀 約 +20、`record_pushed`＋`_write_row` 抽出 約 +25、備份 約 +15、`push_mirror` 流程 約 +10；`cache.py` 約 +5：`gone` 穿過 `_push_back`／`cache.py:472` 與 `_push_mirrored`）、測試約 300 行；README 兩句。v1.3 的確證查詢（約 +30 行 src、約 60 行測試）已刪。
- 更小的案：只做三態＋拒絕、不備份、不記錄——連續編輯會誤拒、拒絕後可能丟編輯，不選。

## 6. 風險

- **R-1 索引不可信時偏保守**：多一次備份＋pull，無遺失。
- **R-2 基底限制、TOCTOU、檔案／索引交錯（K1／K2）**：§3.5。
- **R-3 備份與同步**：§3.1。
- **R-4 與 G2／MLP（§3.8，已讀 MLP master 碼）**：**孿生切換確實對單一 id 呼叫 `agora push session <id>`**，所以 exit 7／8 會被 sidecar 看到（分別映射 `refused／lease_conflict`、`offline／lease_unverified`）；MLP 程式沒有 `push session --all` 的呼叫。`retryable` 實際值與 T 是否在 outbox 未驗。
- **R-5 報告不實（路徑 B）**：另單。
- **R-6（未驗）**：真 Drive 上索引 md5 與列表 md5 格式一致（假 rclone 實測一致）；`record_pushed` 在真實並發下只靠 `BEGIN IMMEDIATE` 語意推論，PR 以兩行程測試驗證。
- **R-7 既有測試**：§4.2。
- **R-8 行為改變**：只有孤兒檔的資料夾、列表缺 md5／空 hash 的項目，push 不再盲傳而是 exit 8；出路＝重試或確認後加 `--not-exist-upload`（§2.2、§2.3）；對永遠不回 md5 的來源，只剩旗標覆寫（人為決定，風險寫明）。
- **R-9 本機 sqlite 等待**：上限由 `min(2.0, 剩餘期限)` 保證；busy 時實際耗時**未量測**。
- **R-10 PR-1 的行為變更**：兩次讀之間 mirror 被換掉時，PR-1 之前會推新檔、之後推快照；暫存檔新增磁碟空間／權限失敗模式與清理時機（§8）。

## 7. PM 要定的點（J-800-2～7 已採；J-800-8 已決定切兩個）

| # | 問題 | 狀態／建議 |
|---|---|---|
| J-800-1 | 方案 X（本人已採；盡力的本地版本比對） | 已定 |
| J-800-2 | 拒絕：exit 7＋專用話術＋拒絕當下自動備份 | 已採 |
| J-800-3 | 路徑 D 另開 c 單 | 已採（單號待 PM 開） |
| J-800-4 | **UNKNOWN 一律 fail-closed exit 8（不確證、不放行 orphan）；`--not-exist-upload` 對 unmanaged mirror push＝人為覆寫、跳過本單新增守門整段（v1.5，PM 決定）**。**新增的旗標語意，不是既有語意**，文件／話術／README 都這樣說。**我看到的缺點（給 PM，我沒有自己加機制）**：(1) 旗標一旦為真就連**有效且較新的** `session.md` 都蓋掉（沒有 stale-base 保護），旗標變成「蓋掉雲端」的單一大開關——使用者若只是想補一個缺 hash 的 session，會連帶失去對較新版本的保護；(2) 對**永遠不回 md5** 的來源，旗標是唯一出路，每次 push 都要加旗標、每次都盲寫；(3) 旗標對空資料夾與「ULID 不在列表」無效，與話術的「出路」期待可能不一致（已在 §2.2 寫明）；(4) 與 `--not-exist-upload` 既有的「雲端沒有→傳回去」語意混用同一個旗標，README 的旗標說明要拆成兩段。(5) override 成功後做條件記錄（與一般成功同一函式）才讓之後的編輯正常；索引列不存在（`norow`）時不記，下一次不帶旗標的編輯會 exit 7，需備份＋pull，README 揭露。**若 PM 想降低 (1)，最小的做法是「旗標只覆寫 UNKNOWN、對有效 md5 仍判 §3.1」，但那正是 v1.4 被 REVIEW-800-5 中 1／2 打到的互動，我不建議；先維持 v1.5** | 已決定（v1.5 落實；缺點待 PM 知悉） |
| J-800-5 | 長傳輸傳前再查一次（+1 呼叫） | 先不做 |
| J-800-6 | 路徑 B 的「報告不實」另單 | 另開 d |
| J-800-7 | 1 個既有夾具改預期（§4.2） | 已採 |
| J-800-8 | 切兩個 PR | **已決定**：PR-1＝快照貫穿（併發行為修正）、PR-2＝守門＋備份＋條件記錄 |

## 8. PR 切分與總圖／決策清單

- **PR-1（併發行為修正；不是行為中性，不修 #800 的 stale 守門）**：`store.py`（`_push_session_md_only` 簽名與暫存上傳；`push_mirror` 傳 `data`／`digest`）、`tests/unit/test_push_snapshot_800.py`（新；第一行 `import _guard`；C-800-14）。**行為變更清單**：(1) 兩次讀之間（讀 `data` 後、守門後、上傳中）mirror 被換掉：之前推新檔，之後推快照；(2) 新增 `<state>/pushbatch-<pid>/` 暫存寫入——磁碟空間不足、權限失敗會讓該 session 的 push 失敗（`StoreError`），失敗與中斷時於 `finally` 清理（與 chunks 分支相同）；(3) 無競爭時結果、exit 碼、Drive 呼叫數、協定都不變。PR 說明寫明：PR-1 單獨合併後，舊 mirror 仍可覆蓋較新的雲端版本（#800 未修）。
- **PR-2（依賴 PR-1）**：`publish.py`、`store.py`（`_index_base`、`record_pushed`＋`_write_row`、備份、`push_mirror` 流程）、`cache.py`（單一 `override` 參數〔`None`／`"overwrite"`／`"revive"`〕穿過 `_push_back`〔`revive`〕、`cache.py:472` 的 `--not-exist-upload` 路徑〔`overwrite`〕→`_push_mirrored`→`push_mirror`→`refuse_mirror`）、`tests/unit/test_push_stale_mirror_800.py`（新）、§4.2 的 1 處夾具、README（`push session` 與 exit 碼表各一句）。PR 說明貼 J-695-24 原文與新文。
- `overview.md`：不改。`decisions.md`：D-800-1 更新到 v1.5。

## 9. 審查處理表

### 9.7 REVIEW-800-7（openai/gpt-6，commit 3a1d794；本輪，請直接核對這一節）

| 項 | 核對 | 處理 |
|---|---|---|
| 高 1 `revive` 把後查列表中「`session.md` 鍵存在但 hash 空／無效」當成不存在，可盲寫 | **成立**（`cache.py:581-593` 初查 rc=3 後呼叫 mirror push；`store.py:2080-2082` 丟掉舊列表、`2010-2022` 再 `list_one`；`store.py:1053-1059` 對「檔案存在但沒回 hash」輸出 `files[name] = ""`，是**有 key、值為空**，不是缺 key。v1.6 §2.1 的 `revive` 列與 §9.6 中 1 的處理寫「無有效 md5→ABSENT」，把這種情形當成不存在） | **只改這一點**：`revive` 對後查（實際用於上傳的最新）列表——**沒有 `session.md` 這個鍵**（`{}`／缺 key）→ABSENT、放行復活；**鍵存在但值為 `""`／非 32 位 hex／其他無效**→**UNKNOWN、exit 8、不上傳**（不能把存在但無效的 hash 當不存在）；有效 md5→PRESENT 走 §3.1；有 `lease.json`→managed（不變）。改動位置：§2.1 `revive` 列（`:96`）、§2.3 `_push_back` 列（`:118`）、§9.6 中 1 的處理文字（加更正註記）、C-800-17(B) 與其轉紅點（`:300`）。**契約**：C-800-17(B) 新增 **(m) rc=3→`{"session.md": ""}`、(n) rc=3→`{"session.md": "not-hex"}`**，各斷言 exit 8、無上傳呼叫、雲端保留他台新版；**(l) 保留**「rc=3 持續成立、第二次列表仍缺鍵→復活成功」；(m)(n) 無 raw 與 chunks 各一格；**歸 PR-2（守門），實作審查必須實跑改壞轉紅**（把「鍵存在但無效」改回當 ABSENT→(m)(n) 紅）。審查者提的「後續空列表是否足以作 ABSENT」：維持原判——**空列表／缺鍵＝仍不存在**，與既有 `_push_back` 語意（rc=3／fresh 才傳；`_push_back` 自己的確證緊接在 push 之前）一致；風險（初查 rc=3 之後、第二次查詢之前被他台建立且第二次列表仍漏列）屬 §3.5 的 TOCTOU／列表漏檔，不新增機制，已在已知限制 2、5 範圍內 |
| §9.6 逐條核對（中 1 對有效 hash／租約已修；中 2、低 3、低 4） | 審查者確認方向正確、待實作驗證 | 不動 |

### 9.6 REVIEW-800-6（openai/gpt-6，commit 26dbe4b；本輪，請直接核對這一節）

最後一輪設計，**不加新機制**：用同一個 `override` 參數的兩個值（`overwrite`／`revive`）與既有的 `record_pushed` 解掉兩個中項。

| 項 | 核對 | 處理 |
|---|---|---|
| 中 1 `_push_back` 確證不存在後 chunks 又查到新版，override 仍跳過守門 | **成立**（`cache.py:581-593` 先查 rc=3；`store.py:2080-2082` 非 directed 的 chunks 捨棄先前列表、`:2010-2022` 再 `list_one`；v1.5 的 `override=True` 把後查到的有效版本也蓋掉；且此例 ULID 原本不在列表，屬 `_push_back`，不在 v1.5 寫的「ULID 已列在列表」範圍） | **採 PM 的最小做法**：`_push_back` 傳 `override="revive"`（只是「不存在」的證據，不是覆寫）；守門看**實際用於上傳的最新列表**：無有效 `session.md` md5→ABSENT 放行；有有效 md5→**當 PRESENT 走判斷表（過期 exit 7，不覆蓋）**；有 `lease.json`→managed。**〔v1.7 更正：此處「無有效 md5→ABSENT」過寬，已改為「沒有 `session.md` 鍵才 ABSENT；鍵存在但 hash 無效→UNKNOWN exit 8」，見 §9.7〕**`cache.py:472` 才傳 `"overwrite"`（使用者的明確覆寫）。同一個參數、兩個值，**沒有新增機制**，`gone` 仍不回來（`revive` 不與有效 md5 產生「矛盾」，只是改走 PRESENT）。契約：C-800-17(B) (h)～(l)，含 rc=3→有效 R（i）與 rc=3→租約（j）；C-800-15(e)。§2.1、§2.3、§3.7 同步 |
| 中 2 override 成功後不更新索引，下一次編輯被誤拒 | **成立**（v1.5 的 `record_pushed` 前置條件只涵蓋「I＝R 放行」那格） | **採 PM 的做法**：`override="overwrite"` 上傳驗證成功後**也走 `record_pushed`**（同一個函式、同樣的 E5／E7 檢查，不繞過）；`norow`／`error` 時仍不寫，並揭露：下一次不帶旗標的編輯會 exit 7（J-800-4 缺點 5、§3.7 限制 6、README）。契約：C-800-17(g)（覆寫→再編輯→不帶旗標 push 成功）、C-800-11(i) |
| 低 3 C-800-15 把自己的租約一律寫成拒絕 | **成立**（`publish.py:112-113`：managed 且 M≠R 才 8；自己的有效租約＋M＝R 可放行） | C-800-15 重寫：拒絕格明寫條件（他人佔有→7、M≠R→8），另列「自己的有效租約＋M＝R」成功對照格；**無 raw 與 chunks 分開**描述租約證據來源（`list_one`／整庫項目帶 lease／`gate` 的 seen 定向查詢） |
| 低 4 COMMIT 邊界與 C-800-11(f) 一致 | **成立** | C-800-4(f) 區分三個時點：COMMIT 前已到期必回滾；busy 到頂（期限已用完→11、仍有餘→警告成功）；COMMIT 進行中才到期→不斷言未提交。C-800-11(f) 加「僅限期限仍有餘」 |
| §9.5 逐條核對中的小項：`:95`「等同今天旗標的盲寫」與新增語意矛盾 | **採** | §2.1 該列刪掉「等同今天旗標的盲寫」，改寫為本單新增的覆寫語意 |
| `listed=None` 測試觀察真正 gate 的呼叫參數 | **採** | C-800-6(e) 的 spy 改為觀察 `lease.gate`／`refuse_mirror` 實際收到的 `listed` 參數 |

### 9.5 REVIEW-800-5（openai/gpt-6，commit 618dd95；本輪，請直接核對這一節）

PM 再簡化：`--not-exist-upload`（unmanaged、mirror push）＝**人為覆寫，跳過本單新增的守門整段**；移除 `gone` 參數。下表標明哪些「因簡化消失」。

| 項 | 核對 | 處理 |
|---|---|---|
| 中 1 `gone=not_exist_upload` 使有效 md5 的契約互相衝突（同版／合法編輯被擋） | **成立**（`cache.py:454-472` 在旗標＋ULID 已列時走 472；v1.4 的 `gone` 與「有效 md5→PRESENT」與「矛盾→8」三處互相衝突） | **因簡化消失**：旗標為真時守門整段跳過、不看列表內容；沒有 `gone`，也沒有「`gone` 與有效 md5 矛盾」這一格。§2.1 的表改為**互斥、依序判**（managed→`listed is None`→`override`→PRESENT→UNKNOWN）；C-800-6 重寫、C-800-17 明寫旗標下的 (a)UNKNOWN (b)有效且較新 (c)M＝R (d)空資料夾與未列出者不變 |
| 中 2 旗標對 chunks 二次列表（整庫 UNKNOWN／`list_one` 有效，或相反）的優先序 | **成立**（`store.py:2080-2082`、`2010-2022`；`list_one` 是 chunks 的**既有**第二次呼叫，不是 v1.3 的確證查詢） | **旗標部分因簡化消失**（旗標為真不看任何列表）；**不帶旗標部分仍要寫明**：§2.4 規定守門與 `same`／`needed` 用**同一份、最新**的 `on_drive`（整庫 UNKNOWN→最新有效 R 照 §3.1；整庫有效→最新 UNKNOWN 則 exit 8，不沿用較早證據）；C-800-16 測 UNKNOWN→有效、有效→UNKNOWN、兩次 UNKNOWN、守門與 no-op 讀同一份（spy）。`_push_back`／fresh：以 `override=True` 傳入，C-800-6(b) 驗復活不被擋 |
| 中 3 「不再確證」不等於沒有更新的租約證據；`:320` 說法不精確 | **成立**（chunks 本來就可重 `list_one`；`lease.py:220-223` 在 seen／listed 帶 lease 時本來就會定向查詢） | **改精確**：§2 與 §2.4 改說「**取消的是 v1.3 新增的 post-gate 確證查詢；現有流程本來就取得的列表與租約證據沿用 managed 分支**」；§9.4 該列的「沒有第二次查到租約的情形」說法**更正**如此。補契約 **C-800-15**：租約出現在既有列表輸出（初次無、`list_one` 有 `lease.json`＋有效 md5／僅 lease）→走 managed、exit 7／8、無上傳；**旗標也不覆寫租約**；不新增 Drive 呼叫 |
| 中 4 空 hash 的人工旗標是新增盲寫語意，文件稱「既有語意」誤導 | **成立**（`cache.py:558-572`、`586-592`；`cache.py:472` 原本不把旗標傳給守門） | **文字全面更正**：§0-7、§2.2、§2.3、§3.7（可貼單文字第 6 點）、J-800-4、C-800-17(f) 明寫「**本單新增的覆寫用法，不是既有語意**」；寫清使用者能確認什麼、承擔什麼（含有效且較新的 `session.md` 也會被蓋）；寫明**旗標對空資料夾與「ULID 不在列表」無效**、不是所有 UNKNOWN 的出路；需同步 spec 與 README 的旗標說明（§3.7） |
| 中 6 回顧：SQLite 每次等待用當時剩餘時間、COMMIT 前檢查、deadline 優先於「任何 sqlite 錯誤→警告」 | **成立** | §3.3：`T_i＝min(2.0, 當時剩餘)`、`COMMIT` 前檢查期限、逾期 `ROLLBACK` 並拋；deadline 優先於警告成功；C-800-4(f)、C-800-11 補列 |
| 「`listed=None` 另列 bypass，故『一律』應限定 production 進 gate 的情形」 | **採** | §2.1 表第二列與 J-800-4 的「一律」都限定為「production 真正進守門的輸入」；C-800-6(e) 以 spy 釘住 production 呼叫點不傳 None |
| 筆誤：`:310` 稱 D-800-1 更新到 v1.3 | **採** | 改為 v1.5 |
| 給 PM 的缺點（J-800-4 欄） | — | 已寫：旗標＝蓋掉雲端的單一大開關；永遠不回 md5 的來源每次都要旗標；旗標對空資料夾／未列出者無效；與既有「雲端沒有→傳回去」語意混用同一旗標。**未自行加機制** |

### 9.4 REVIEW-800-4（openai/gpt-6，commit ca64f03；v1.4 的處理；其中 `gone` 參數已於 v1.5 移除，見 9.5）

PM 決定**縮小、不再加機制**：v1.3 的確證查詢（`_folder_state`）整段刪除，J-800-4 改回「UNKNOWN 一律 fail-closed exit 8」。下表逐條標明「因簡化而消失」或「仍修」。

| 項 | 核對 | 處理 |
|---|---|---|
| 高 1 確證結果出現租約，不能沿用 unmanaged 判定 | **成立**（`lease.py:220-221` 的快速路徑會在舊列表無 lease 時先判 unmanaged；`store.py:2373-2390` 的 `orphans`） | **因簡化而消失**：v1.4 不做確證查詢，沒有「第二次查到租約」的情形；守門只用 `listed`，managed 判定仍是 `lease.gate` 對**同一份 `listed`** 的既有行為（不變） |
| 中 2 alive 但 md5 無效的確證結果不在決策表 | **成立**（`store.py:1053-1059`、`2384-2390`） | **消失**：無確證；`listed` 中 md5 無效＝UNKNOWN→exit 8（§2.1 表第三列，C-800-6(a) 含 `""` 與非 hex） |
| 中 3 CLI 空目錄／旗標路徑與 C-800-6 不一致 | **成立**（`cache.py:429-440` 的 `_absent` 先於守門；`:454` 才進 `_push_back`；`:472` 在列表內仍走一般 push） | **仍修，且比預期大**：§2.3 把每個 CLI 分支的**既有行為／v1.4 行為**逐列寫明；**不改 `cache.push` 的空列表／缺列分流**（空資料夾維持既有 `_absent`，不再承諾 exit 8）；因為 `--not-exist-upload` 在「ULID 已列在列表」的路徑**今天沒有作用**，v1.4 讓 `cache.py:472` 傳 `gone=not_exist_upload`，使旗標成為真正的人為覆寫（PM 的「出路＝旗標」才成立）；C-800-6(b) 改為真 CLI 各分支測試。永久空資料夾的出路不再宣稱（維持既有 `_absent`／`_push_back` 規則） |
| 中 4 `orphans` 放行重開盲寫風險 | **成立** | **消失（方向反轉）**：v1.4 **不放行 orphan**；孤兒檔／缺 key／缺 hash 一律 exit 8，只有使用者加旗標才覆寫（人為決定，殘餘風險寫在 §2.2(b)(c)） |
| 中 5 較新的 R 要同時驅動守門與上傳／no-op | **對 v1.3 成立；在 v1.4 因簡化而消失**：v1.4 沒有「確證後的新 R」，守門與 #810 的 no-op 判斷本來就讀同一個 `listed` | **仍補一格防回歸**：C-800-5 斷言兩者用同一個 `listed` 值、`refuse_mirror` 不另查 |
| 中 6 `gone` 規則自相矛盾；`mode=rw`；deadline 實作細節 | **成立**（`:92` 與 `:107` 互相矛盾；`sqlite3.connect` 預設可建庫；單一 deadline check 不能約束多步驟） | **仍修**：(a) 矛盾規則統一為「`gone` 只是 ABSENT 證據；與有效 md5 矛盾→UNKNOWN→exit 8」（§2.1、C-800-6(a)(b)）；(b) 記錄端改 `file:…?mode=rw` URI（不會建庫，含「檢查後 open 前檔案被移除」的競爭測試，C-800-11(d)）；(c) 期限：每個阻塞步驟前重算剩餘時間、後重檢，**明寫不保證單一步驟內部不跨期限**；busy 到頂且期限已用完→`DeadlineExceeded`（exit 11），否則警告成功（§3.3-1，C-800-4(f)） |
| §9.3 逐條核對（中 1～5、低 6） | 審查者確認方向正確；中 1「保留較新的那列」過度概括 | **修**：§3.3 後果句改為「不寫、索引保持原樣（E5 較新列；E7 仍是 base，K1）」 |
| 「J-800-4 不宜稱沒有無出路的拒絕」 | **成立** | v1.4 不再宣稱「沒有無出路」：§2.2 寫明殘餘風險（永遠不回 md5 的來源只剩旗標覆寫；旗標覆寫可能蓋掉較新的雲端版本）與出路 |
| PMO 追加 (a) MLP 有無對 id 的 mirror push | 已讀 MLP `origin/master`（預設分支是 `master`，不是 main） | **有**（孿生切換 `_precheck`／step 2／rollback 都對單一 id 呼叫 `agora push session <id>`）；行號與原樣引用、exit 7／8 映射、未驗項目見 §3.8、R-4 |
| PMO 追加 (b) §3.6 限制寫進單與 spec | — | §3.7：可貼 #800 單的「已知限制」全文＋要同步的主 spec 位置（`openspec/specs/session-sync/spec.md` 的「push 只寫回該寫的檔案」與 exit 碼表）；PR 收尾由 PM 處理 |

### 9.3 REVIEW-800-3（v1.3 的處理；其中**中 3、中 4 的確證查詢方案已被 v1.4 取代**，見 9.4）（openai/gpt-6，commit 8b84ffb；本輪，請直接核對這一節）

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
