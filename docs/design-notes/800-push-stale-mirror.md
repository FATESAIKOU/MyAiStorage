# 800：mirror 比雲端舊時，`push` 不可把舊內容推上去

狀態：設計 v1.2（依 REVIEW-800-2：高 2、中 5；PM 方向：X 稱「盡力的本地版本比對」、不發明新持久化基底或互斥機制；作者模式，架構師親寫；待非作者審查者複審）。基於 main df7c9148 的讀碼、假 rclone 重現、一份副本上的原型實測（已還原）。未連真 Drive、未讀真目錄。證據檔（不在 repo）：`/home/worker/work/MyAiStorage-team/m800/`（`test_probe_800.py`、`probe-before.txt`、`probe-after-prototype.txt`、`proto-test-run.log`）。

## 0. 結論（保證收窄；X 是「盡力的本地版本比對」，不是 compare-and-swap）

1. **洞是真的、兩條分支都重現**（§1.2）。根因：`publish.refuse_mirror` 的 md5 比對有 `managed` 條件（`src/agora/publish.py:112`）。
2. **能做到的（方案 X，J-800-1 已由本人採用）**：mirror push 對 unmanaged session 做一次**盡力的本地版本比對**——雲端 md5 R 與 mirror md5 M 不同時，只有 R＝本機索引記的 md5 I 才放行；否則 exit 7、不覆寫、先備份再 pull。**只在「I 真的代表這台上次記錄的雲端版本、而且比對與上傳之間沒有競爭」時成立**；它不是原子 CAS：I 可被本機未確認的寫入或索引重建改寫，雲端也沒有 CAS。
3. **仍不保護**（§3.6）：(a) mirror 被還原成舊版、雲端沒動；(b) 守門到上傳之間的 TOCTOU；(c) 路徑 D（outbox 更新條目的過期 base，實測雲端變第三版）——另單追蹤；(d) 讀 I 之前 I 已被寫成 R 而 M 被未協調地換回舊值；(e) 索引不可信時只是偏保守拒絕。
4. **兩個必要的做法（v1.1 矩陣逼出、v1.2 修正細節）**：
   - **同一份快照貫穿**（高 2）：`push_mirror` 讀一次 `data`，M、守門、上傳、備份、驗證、記錄全部從這份位元組來。`_chunks` 分支本來就這樣；**無 raw 分支（`_push_session_md_only`）現在不是**（它自己重讀 mirror 並直接上傳 mirror 檔，`store.py:1971-1976`），要改簽名並從快照上傳。
   - **條件更新索引**（高 1）：推送成功後只在「索引列仍等於本次讀到的 base I」時才記錄，單一 `BEGIN IMMEDIATE` 交易內檢查＋寫入；否則**不寫、保留較新的那列**。後果：下一次 push 可能被保守拒絕，使用者 pull 後恢復（§3.3）。不發明新的持久化基底、不加互斥。
5. **Drive 呼叫數 +0**（§1.3）；多的是本機 sqlite 讀（唯讀連線）與條件寫。
6. **PR 要不要切兩個（J-800-8）**：建議切——PR-1 只做「快照貫穿」（行為中性的重構＋並行測試），PR-2 才是守門、備份、條件記錄（§8）。
7. src：PR-1 約 25 行、PR-2 約 100 行；測試 PR-1 約 120 行、PR-2 約 330 行。若合成單一 PR 就是約 125 行／450 行測試，審不完一次，所以建議切。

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

說明：A1／A2／B 是 mirror push 路徑（工單標題的對象）；D 是同一類「用舊 base 蓋掉雲端新版」，但**對象是 outbox 條目**，修法與收尾不同（§3.7）。C 不是路徑，列出來是為了回答「mirror 比雲端舊的來源」：mirror 變舊的唯一方式是別台（或別的快取）發布了新版、本機還沒 sync／pull——此時 `last-sync` 距今多久都可以。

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


## 2. 為什麼是 `refuse_mirror`、雲端證據從哪來、什麼才算「不存在」

`publish.refuse_mirror`（`publish.py:99-118`）是 mirror push 的唯一守門，兩條 `push_mirror` 分支都經它（`store.py:1973` 無 raw、`store.py:2022` chunks）。今天它對 unmanaged 什麼都不比。

**雲端證據不從 `lease.gate` 的 `remote` 取**（它在失敗與不存在時都回 None，`lease.py:227-234`），而是呼叫端本來就持有的 `listed`。v1.1 的三態過寬（REVIEW-800-2 中 3），v1.2 改成下表；**「沒有這個 key」不等於「不存在」，「有 key 但 md5 是空字串」不等於「缺檔」**：

- `Drive.list_one`／整庫列表對**有檔但沒回 md5** 的項目輸出 `files[name] = ""`（`store.py:1053-1059`，`hashes` 缺→`""`）：這是「有 key、未知 hash」。
- 整庫列表可能在壞的一天漏掉資料夾或檔案（#152，`cache.py:562-570`）；`_directed_look` 的 `_Look(True, {})` 只證明「資料夾查詢成功」，`files` 為空**不是**「不存在」的證據（`store.py:2259-2266`：「an empty `files` is not proof of anything」）。

| 呼叫端給的證據 | 狀態 | 守門動作（unmanaged） |
|---|---|---|
| `listed["session.md"]` 是 32 位小寫 hex | **PRESENT**（R＝該值） | §3.1 的判斷表 |
| **明確的「不在」證據**：`_push_chunked` 的 `list_one` 以 rc=3／`directory not found` 回 `{}`（`store.py:2017`），或 `_push_back` 已用 `_directed_look` 確證 rc=3／`_fresh_drive`（`cache.py:578-593`）。以新參數 `gone=True` 從 `push_mirror` 傳入 | **ABSENT** | **不動**（維持今天的復活行為；沒有可被覆蓋的版本） |
| `listed` 是 dict 但**沒有 `session.md` key**、或 key 的值不是 32 位 hex（含 `""`）、或 `listed=={}` 而沒有 `gone=True`（空資料夾、列表漏檔、只有孤兒） | **UNKNOWN（hash 不可用／未證實不存在）** | **fail-closed**：`REFUSED[ulid]="unverified"`、exit 8，不上傳；話術說明「雲端沒有可用的 session.md md5」 |
| `listed is None`（只有直接呼叫 `push_mirror(..., listed=None)`；production 的呼叫端都傳 dict） | 守門**自己做一次 `store._directed_look`**（+1 次呼叫，僅此情形）：`there is False`→ABSENT（rc=3 證據）；`there is True` 且 `files["session.md"]` 是 hex→PRESENT；`there is True` 其餘→UNKNOWN；`there is None`（查詢失敗）→UNKNOWN，`LeaseError("unverified") from look.error`（保留 #792 的離線原因鏈） | 同上 |

**行為改變（要 PM 知道，J-800-4）**：「資料夾在、但 `session.md` 不在列表裡（只有孤兒檔）」今天會被 push 補上；v1.2 一律 fail-closed（8），因為列表可能不完整。需要補上的人走 `--not-exist-upload`（已有 rc=3 的確證流程）。**Drive 呼叫數不變**（沒有為此多查）。managed 的分支（`gate` 的結果）不動。

## 3. 方案（X）

### 3.1 判斷（unmanaged、PRESENT）

M＝**快照**的 `session.md` md5、R＝雲端 md5、I＝本機索引該列的 md5（`push_mirror` **在讀 mirror 之前**捕捉，§3.3）。

| M vs R | I | 意思 | 動作 |
|---|---|---|---|
| M＝R | 任意（**不看 I**） | 雲端已是這一版 | 放行（#810：session.md 不重傳；chunks 的缺段仍會補）。**不因索引失敗而新增拒絕**（中 6） |
| M≠R | I＝R | 雲端自這台上次記錄後沒動；mirror 被改過 | **放行** |
| M≠R | I≠R | 雲端變了（別的寫者），不論 mirror 有沒有被改 | **拒絕 `stale-base`（exit 7）** |
| M≠R | 缺列（`norow`） | 不知道這台上次記錄了什麼 | **拒絕 `stale-base`（7）** |
| M≠R | 讀索引出錯（`error`：busy、損毀、…） | 無法比對 | **拒絕 `unverified`（8）**；不上傳 |

**拒絕時**（C-800-1）：不上傳、不動 mirror、不動 outbox；`publish.REFUSED[ulid]="stale-base"`。輸出沿用 #695 既有流程，**不改 CLI 順序**（REVIEW-800-2 中 7）：`cache.push` 在迴圈內先印人看的話（`cache.py:476-489`：`{agora_id} 傳不上去：{e}`），之後 `cli._lease_exit` 才印 marker `agora-lease-conflict agora:<ULID>` 與**緊接的獨立一行** JSON `{"id": "agora:<ULID>", "code": "stale-base"}`（`cli.py:403-405`；`cli.py:388-390` 明說 marker 不保證最先）。**契約只要求 marker 與 JSON 依序、同 ID**；備份提示與人話獨立存在，不規定它們在 marker 之前或之後。

**備份（中 3、REVIEW-800-2 中 5）**：拒絕前，把**守門用的那份快照位元組**（不是重讀 mirror）寫成 `<state>/push-rejected/<ULID>-<M>.md`（暫存檔＋`os.replace`，`write_atomic` 的形狀）。結果三種，話術只在成功時說「已另存」：

| 備份結果 | 話術 | 拒絕碼 |
|---|---|---|
| 成功（含「同名檔存在且位元組與快照一致」） | 「…已另存一份到 `<path>`；pull／同步會用雲端版本覆蓋 `<mirror>/session.md`，請先確認備份再 `agora pull session agora:<ULID>`」 | 7 不變 |
| 同名檔存在但內容與快照不符（損毀） | 先以原子替換重寫；重寫成功→成功話術；失敗→失敗話術 | 7 不變 |
| 寫入失敗（磁碟滿、權限…） | 「**沒有**備份成功（原因：…）；pull／同步會覆蓋 `<mirror>/session.md`，**請在 pull 之前先自己複製它**」 | **7 不變**（備份錯誤不得壓過拒絕碼，也不得變成別的退出碼） |

**揭露的限制**：若在拒絕之前背景 `sync` 已經用雲端版本覆蓋了 mirror，本機尚未讀到的編輯就已不在，備份補救不了（`mirror_one` 的既有行為，`store.py:2099-2100`；本單不改）。備份檔不自動清理（同版本同名，不會在同一版本無限增長）。

### 3.2 可信 base 與選項（J-800-1：本人已採 X）

與 v1.1 §3.2 相同的 X／Y／Z 比較不重貼；**v1.2 的差別只在措辭與範圍**：X **不叫 CAS**，保證敘述為「盡力的本地版本比對，只在 I 真的代表基底、且比對到上傳之間沒有競爭時成立」；**不新增持久化基底（Y）、不新增互斥（不為索引與 push 之間加鎖）**。「mirror 比雲端舊就絕不推」仍只有 Z 做得到，已由本人選 X，故列入「仍不保護」。

### 3.3 同一份快照、先捕捉 I、條件更新索引：怎麼做、各格保護什麼

**`store.push_mirror` 的新流程**（兩條分支共用）：

1. 捕捉 base：`base = _index_base(paths, ulid, drive)`——**唯讀連線**（`sqlite3.connect("file:…/index.sqlite?mode=ro", uri=True, timeout=…)`，**不用 `Index(paths)`**：它的初始化會建檔、升版、依 #872 重建，會改變 managed 與 M＝R 的行為，REVIEW-800-2 中 6），`SELECT md5 FROM sessions WHERE ulid=?`；回 `("row", md5)`、`("norow",)`（檔案不存在或沒有這一列）、`("error", exc)`（`sqlite3.Error`）。**只捕捉、不判斷**：managed 與 M＝R 一律不看它。逾時 `min(2.0 s, drive.deadline.remaining())`（`drive.check_deadline("索引")` 先檢查；本機鎖等待因此受 push 的整體期限約束，**上限由參數保證，未實測 busy 時的實際耗時**）。
2. `data = (folder / "session.md").read_bytes()`（既有）；`M = md5(data)`；從 `data` 解 raw block（既有）。
3. **所有後續動作都用 `data`**：守門（`refuse_mirror(..., mirror_md5=M, base=base, snapshot=data)`）、備份、上傳、驗證、記錄。
   - chunks 分支：已經是（`_write_file(target / "session.md", data)`，`store.py:2038`）。
   - **無 raw 分支（高 2）**：`_push_session_md_only(drive, paths, folder, ulid, listed)` 目前自己 `md5_file(folder/"session.md")` 並 `drive.upload(folder / "session.md", …)`（`store.py:1971-1976`），上傳的是**當下的 mirror 檔**，不是 `push_mirror` 讀的 `data`。改簽名為 `_push_session_md_only(drive, paths, ulid, listed, data, digest)`：在 `paths.state / f"pushbatch-{pid}"`（同 `_push_chunked` 的暫存位置與清理）把 `data` 寫成暫存 `session.md`，`drive.upload(暫存, ulid, "session.md")`。測試呼叫者：`test_segment_write.py:1248`、`test_push_same_md5_810.py:156`、`test_lease_publish_695.py:358`（走公開的 `push_mirror`，不受簽名影響）。
4. 驗證 Drive 的 md5＝M 後（既有），**條件更新索引**：`Index(paths, busy_ms=2000).put_if(ulid, expect=base_md5, md5=M, header, body)`（`header, body` 從 `data` 解析）：在一個 `BEGIN IMMEDIATE` 交易內（`Index._tx`，`store.py:4119`）讀這一列的 md5，**只有仍等於 `expect`（本次捕捉的 base）才刪舊列＋寫新列＋清 `cloud_missing`**，否則不寫、回 False。前置：捕捉到的 base 是 `("row", I)` 且 I＝R（放行的那一格）；M＝R（no-op）與 `norow`／`error` 不寫。索引寫入失敗（`sqlite3.Error`）只警告，推送仍成功。

**後果（寫明）**：條件不成立（`remember`／別的行程在期間把這一列改成較新版本）→ 索引保留較新那一列，**不倒退**；下一次 push 時 I≠R（R 是剛推上去的 M），會被保守拒絕，使用者備份＋pull 後恢復；若 outbox 之後成功發布 V2，則 R＝M＝I＝V2 恢復一致。這就是「不能安全更新就不寫」的代價。

**交錯格（C-800-8 逐格；「保護」＝結果正確，「不保護」＝X 的已知限制）**

| # | 競爭發生在 | 例子 | 結果 |
|---|---|---|---|
| E1 | **捕捉 I 之前** | 另一個本機工作已把索引寫成 R，而 mirror 被未協調地換回舊值（M 舊，I＝R） | **不保護**（X 的基底限制：I 不是 M 的基底，§3.6-1） |
| E2 | **I 與 M 之間** | 背景 sync 在兩次讀之間完成（`mirror_one` 先寫 mirror 後 `index.put`，`store.py:2098-2109`）：I＝舊、M＝R | M＝R → no-op，不上傳、不拒絕（保護，且不誤拒） |
| E3 | M 之後、守門之前 | 另一行程 `stage`＋`remember` V2（I←V2、mirror←V2、outbox V2） | 已捕捉的 I 不變、M 是快照：照快照的比對結果推送；**這條就是既有兩個 `raw_segments` 注入測試的形狀**，預期維持「推送快照、`第二版` 不在 Drive」（§4.2） |
| E4 | 守門之後、上傳時 | 另一行程換 mirror 檔 | 無 raw 分支改為從快照上傳後，上傳的仍是快照（保護）；**改前**會上傳新檔而記錄／守門算的是舊的（高 2） |
| E5 | **驗證後到寫索引之間** | 另一行程 `remember` V2 讀到索引（I←V2） | 條件更新失敗→不寫、不倒退（保護；C-800-11 的核心） |
| E6 | 守門之後、上傳之前 | 別台發布新版 | **不保護**（TOCTOU，§3.6-2） |

**讀序**只保證「所用的 I 不晚於 M 的讀取」，**不保證 I 是 M 的基底**；v1.1 的「讀序解背景 sync 交錯」的說法已撤回，限縮成 E2／E3。

### 3.4 其他 v1.1 矩陣格（保留，語意修正）

- #1 pull 後編輯再 push、#2 連續兩次編輯後 push（靠「推送後記錄」；**v1.2：條件更新**）、#3 別台發布新版→拒絕 7、#4 分叉→拒絕 7、#5 正常 stage→upload→push→M＝R、#6 stage 後 outbox 非空→既有 `_waiting` 先擋；「檢查後才 stage」→ I≠R→拒絕 7（保守，無遺失）、#7 `remember` 索引寫入失敗→放行、#10 兩台各 edit→push→先到先得、#11 `import --session` 首推不經守門、#12／#14／#15 索引重建／缺列／sqlite 錯誤→保守拒絕（7／8）、#13 mirror 還原→**不保護**。
- #8（v1.1「背景 sync 交錯被讀序解決」）→ 以 E2／E3 取代並限縮。

### 3.5 離線或查不到時；與其他單相容

| 情形 | 今天 | 本設計 |
|---|---|---|
| 列表整個失敗／定向查詢失敗（`cache.py:429-436`、`443-446`） | 已拒絕「連不上 Drive」 | 不變（含 #792 離線原因鏈） |
| UNKNOWN（§2 表） | 放行後 `drive.upload`（可能盲寫） | **fail-closed 8** |
| ABSENT（明確 rc=3／`_push_back` 確證） | 放行 | 不變 |
| managed、或 M＝R、遇索引 busy／損毀 | （不適用） | **不新增拒絕**（base 只捕捉不判斷；唯讀連線，無建檔／重建副作用） |

- **#695**：managed 分支、`lease.gate`、碼表、exit 7／8、marker／JSON 格式不動；J-695-24 被修訂的範圍＝「mirror push、PRESENT、R≠M 且 R≠I」；exit 7 的語意由「租約衝突」擴為「unmanaged 的雲端版本與這台記錄不同」，README 的 exit 碼表補一句；PR 說明貼 J-695-24 原文與新文。
- **#744**：不新增遠端呼叫（UNKNOWN 才 +1，且不在 production 路徑）、不新增期限；本機 sqlite 等待以 `min(2.0, 剩餘期限)` 為界、先 `check_deadline`；`lease.gate` 內期限用完→`unverified` 的既有路徑不變。
- **#826**：`import --session` 走 outbox，不經守門；離線情形仍**未實跑（未驗）**。
- **#870**：背景 sync 與 push 的交錯見 E2／E3；`inflight` 與本守門無關。
- **離線 stage／import**：outbox 路徑不經 `refuse_mirror`（只有兩個呼叫點）；本地保存與 outbox 保留不受影響（讀碼）。

### 3.6 仍不保護（如實列）

1. **基底限制（E1、mirror 還原）**：I 可被本機未確認的寫入或索引重建改寫；md5 無順序，還原的舊 mirror 與手動編輯不可分。只有 Z 能擋，已由本人選 X。
2. **TOCTOU（E6）**：雲端沒有 compare-and-swap；窗口＝無 raw 一次上傳（秒級）、chunks 先傳缺的段（大 raw 可能數分鐘）再傳 `session.md`；窗口大小**未量測**。managed 靠租約（前提是所有寫入者都遵守，不是 Drive 層的 CAS）；unmanaged 沒有。可選的傳前再查（+1 呼叫）＝J-800-5，建議先不做。
3. **路徑 D**：§3.7。
4. 索引不可信時只是偏保守拒絕。
5. 路徑 B 中「雲端＝mirror、outbox 新版未上傳」push 回報成功：回報不實，另單（J-800-6）。
6. 備份限制（§3.1）。

### 3.7 路徑 D：另開單追蹤（PM 傾向現在就開；建議同意）

建議單內容：標題「agora：unmanaged session 的 outbox 更新條目（`.update`）以過期 `base_md5` 送出時，會蓋掉雲端較新的版本」；事實＝`probe-before.txt` 的 D 行（stage base＝V1、雲端已是 V2'，`upload_batch` 後雲端變第三版）、`publish.refuse` 對 unmanaged「never refused here」（`publish.py:69`、`83-92`）；`continue`、`import --session`、背景上傳器都經這條；要決定拒絕後條目怎麼收尾（保留 outbox＋exit 7、自動 fork、合併提示）與是否讓 unmanaged 更新也 `base_check`；層級 c，架構師必經。單號待 PM 開。**本單未覆蓋，寫進 D-800-1。**

## 4. 契約（C-800-n）

共同做法：`tests/unit`，`env` 假 rclone；「另一台」＝另一組 `AGORA_CACHE_DIR`／`AGORA_STATE_DIR`；本機 `store.sync(kick=False)`；整庫分支 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)`；呼叫數讀 `calls.log`。**每條涉及 session.md 內容的契約，無 raw（`kind none`，如 merge 產生的）與 chunks 兩種 raw 都要測。**

### 4.1 契約表

| # | 契約（輸入 → 輸出／錯誤） | 轉紅點 |
|---|---|---|
| C-800-1 | **A1 略過分支**：unmanaged、mirror＝V1、索引＝V1、雲端＝V2'、outbox 空 → `push session <id>`：exit **7**；雲端 `session.md` 仍是 V2'；mirror、outbox 不變；stderr 內**依序**有 marker 行 `agora-lease-conflict agora:<U>` 與緊接的 JSON 行 `{"id": "agora:<U>", "code": "stale-base"}`（同 ID；不要求它們相對於人話的先後）；另有一行人話含備份結果；備份成功時 `<state>/push-rejected/<U>-<M>.md` 存在且位元組＝快照 | 拿掉守門→exit 0＋雲端變 V1；改碼→exit 紅；marker 與 JSON 合併／不同 ID→紅 |
| C-800-2 | **A2 整庫分支**：同 C-800-1，`DIRECTED_BATCH_MAX=0`，斷言走了整庫 | 只在略過分支加→紅 |
| C-800-3 | **合法編輯**：pull 後編輯 mirror、雲端沒動→exit 0、雲端＝mirror；**同案例的 `lsjson`／`copy`／`copyto` 次數與改動前一致**（PR 內先量基準寫死）；**連續兩次「編輯→push」第二次也 exit 0**；並含「推送途中另一行程 `remember` V2」的**真交錯**：V2 的索引列、mirror、outbox 條目都不倒退、雲端是 V1 快照；**之後**outbox 成功發布 V2，再 push 不被誤拒 | M≠R 一律拒絕→紅；無條件寫索引→V2 的索引被抹成 V1（紅）；沒有推送後記錄→第二次紅；多打 Drive→次數格紅 |
| C-800-4 | **分叉＋缺基底（併參數化）**：(a) M≠I 且 R≠I→exit 7、雲端不變、備份；(b) 索引缺列（`norow`）→exit 7；(c) 讀索引出錯（`sqlite3.OperationalError` busy／損毀）→exit 8、**無上傳**；(d) **M＝R 或 managed 時索引出錯不產生新拒絕**（exit 0／既有碼）；(e) `pull` 後再 push 恢復 | (a) 只看 I＝M→紅；(b)(c) 放行→紅；(d) 開頭就判斷→managed／M＝R 變拒絕（紅） |
| C-800-5 | **同版**：M＝R→session.md 不重傳（併入既有 #810 回歸：擴充其斷言，不新增測試檔） | — |
| C-800-6 | **雲端狀態**（指定路徑）：(a) 直接測 `publish.refuse_mirror`：`listed={"session.md": <hex>}`→PRESENT；`{}`、`{"other": …}`、`{"session.md": ""}`、`{"session.md": "not-hex"}`（不帶 `gone`）→UNKNOWN→exit 8、無上傳；`gone=True`→放行；(b) 真實路徑：**無 raw session** 以 `listed=None` 呼叫 `store.push_mirror`，替換 `store._directed_look` 回 `there=None`→exit 8、無上傳、#792 原因鏈保留；回 `there=False`→放行（rc=3）；回 `_Look(True, {})`（空資料夾）→exit 8；(c) chunks：`list_one` 丟 rc=3→放行（復活）、丟其他 `StoreError`→raise、無上傳；(d) `--not-exist-upload` 復活、新 Drive／`_fresh_drive`、空列表／缺 md5 的既有測試**一字不改仍綠** | 把「缺 key／空 hash」當 PRESENT 或 ABSENT→紅；UNKNOWN 放行→出現上傳（紅） |
| C-800-7 | （併入 C-800-4） | — |
| C-800-8 | **交錯（§3.3 E1～E6）**：E1 不保護——用測試**記錄**行為（`I＝R`、M 舊→放行），並在 decisions 標「已知限制」；E2 sync 在兩次讀之間完成→M＝R no-op、不拒不傳；E3 M 之後 `stage`＋`remember` V2→快照照推（`test_segment_write.py` 既有兩測試維持）；E4 無 raw 與 chunks：讀後把 mirror 換成 V2，上傳到 Drive 的位元組＝快照 V1、驗證與記錄用快照；E5 見 C-800-3；E6 不測（已知限制） | 無 raw 分支仍上傳 mirror 檔→E4 紅；讀序顛倒（先 M 後 I）→E2 變誤放行（紅） |
| C-800-9 | **B 路徑（檢查後才 stage）**：略過分支、unmanaged、雲端＝V2'、mirror＝V1，**注入點在最後一次 `_waiting` 檢查之後**（包裝 `store._directed_look`：回傳前 `store.stage` 一筆新版、**不 `remember`**；前置斷言 `_waiting` 為假）→exit 7、雲端仍 V2'、outbox 條目還在 | 守門只看 `staged` 快照→紅 |
| C-800-10 | **managed 不變**：managed、mirror≠雲端→仍 exit **8**（不是 7）；managed 且 M＝R→放行；**managed 時即使索引壞也不改行為**（併 C-800-4(d)）；沿用 #695 既有測試一字不改 | 新判斷放到 managed 之前／開頭讀索引並拒絕→紅 |
| C-800-11 | **條件記錄**：成功推送且條件成立→`index md5`＝M（用快照，不重讀 mirror）；條件不成立（索引列已被改）→不寫、回 False、索引保留較新列；索引寫入 `sqlite3.Error`→只警告、推送仍成功；無 raw 與 chunks 各一格 | 無條件寫→倒退（紅）；用重讀的 mirror 記錄→推送途中改 mirror 的格紅 |
| C-800-12 | （決策文件：D 未覆蓋；不是測試） | — |
| C-800-13 | **備份失敗與一致性（中 5）**：(a) 寫入失敗（`monkeypatch` 讓寫備份丟 `OSError`）→仍 exit 7（不是別的碼）、人話含「沒有備份成功」且**不含**「已另存」；(b) 同名檔存在但損毀→被原子重寫、成功話術；重寫也失敗→失敗話術；(c) 同名併發（兩個行程寫同一份）→最後檔案位元組＝快照、無殘留 `.tmp`；(d) 備份位元組＝守門快照（不是重讀的 mirror：在守門與備份之間換掉 mirror 也一樣）；無 raw 與 chunks 各一格 | 失敗仍說已另存→紅；失敗改成別的碼→紅；備份重讀 mirror→(d) 紅 |

### 4.2 既有測試

- **預期要改（1 處）**：`test_cache.py::test_push_checks_the_md5_drive_reports`——夾具把 `list_one` 一律謊報成 `{"session.md": "0"*32}`，新守門先於「md5 不符」觸發（I≠R）。改成只在**上傳之後**的那次呼叫謊報，保留「`md5 不符`」的斷言。
- **v1.1 要改、v1.2 撤回**：`test_segment_write.py` 兩個在 `raw_segments` 第一次呼叫時 `stage`＋`remember` 的測試（E3）。先捕捉 I 之後，這些注入不改已捕捉的 I，守門與快照維持原斷言（「推送讀到的版本」「`第二版` 不在 Drive」「manifest 取自讀到的位元組」）——**不能以「新守門應拒絕」為由刪掉快照保證**。**未重跑驗證**（原型是晚讀索引的版本），PR 內要實跑確認。
- `test_push_deadline_777.py::…[sigterm]`：原型第一輪紅；補記錄後的重跑沒有再跑，PR 內先確認它在 main 是否本來就不穩。

## 5. 精簡

- 砍掉：另設同步基底記錄（Y）、新互斥、新環境變數／旗標／exit 碼／marker、傳前再查（J-800-5，預設不做）、路徑 D 的修補（另單）。契約 5 併入 #810 回歸、7 併 4、12 留決策文件（REVIEW-800 精簡全採）。
- 重用：呼叫端已有的 `listed`、`Index._tx` 的 `BEGIN IMMEDIATE`、`publish.REFUSED` 與 `cli._lease_exit`、`_push_chunked` 的 `pushbatch-<pid>` 暫存、`write_atomic` 的形狀。
- **估計（v1.2 重估；PR 切分見 §8）**：PR-1（快照貫穿）src 約 25 行（`_push_session_md_only` 簽名＋暫存上傳＋`push_mirror` 傳 `data`）、測試約 120 行；PR-2（守門）src 約 100 行（`publish.py` 約 +40：三態、`gone`、`base`、備份呼叫；`store.py` 約 +60：`_index_base` 唯讀連線約 +15、`Index.put_if` 約 +12、`Index(busy_ms=)` 約 +2、備份函式約 +15、`push_mirror` 流程約 +16）、測試約 330 行；README 兩句。**這些仍是估計，未實作驗證**。
- 更小的案：只做三態＋拒絕、不備份、不記錄——連續編輯會誤拒、拒絕後可能丟編輯，不選。

## 6. 風險

- **R-1 索引不可信時偏保守**（重建、缺列）：多一次備份＋pull，無遺失。
- **R-2 基底限制與 TOCTOU**：§3.6。
- **R-3 備份與同步**：備份失敗話術、背景 sync 在拒絕前已覆蓋的限制（§3.1）；備份檔不自動清理。
- **R-4 與 G2**：G2 收尾是 `push session --all`（drain outbox），不經本守門；MLP 側是否另有對特定 id 的 mirror push **未驗**；若有，被擋是 exit 7／8＝雲端較新、兩邊不同或無法確認，呼叫方應當成「不要刪舊容器」。
- **R-5 報告不實（路徑 B）**：另單。
- **R-6（未驗）**：真 Drive 上索引 md5 與列表 md5 格式一致（假 rclone 實測一致）；`Index.put_if` 在真實並發下的行為只靠 `BEGIN IMMEDIATE` 的語意推論，PR 以兩行程測試驗證。
- **R-7 既有測試**：§4.2。
- **R-8 行為改變**：orphan-only 資料夾與缺 md5 的列表項，push 改成 fail-closed（§2）。
- **R-9 本機 sqlite 等待**：唯讀連線與條件寫的等待由參數上限（2.0 s、不超過剩餘期限）約束；busy 時的實際耗時**未量測**。

## 7. PM 要定的點

| # | 問題 | 建議 |
|---|---|---|
| J-800-1 | 方案 X（本人已採；稱「盡力的本地版本比對」，保證限於 I 代表基底且無競爭） | 已定 |
| J-800-2 | 拒絕：exit 7＋專用話術＋拒絕當下自動備份（失敗時明說未備份、不壓過拒絕碼） | 是 |
| J-800-3 | 路徑 D：現在開另單（c 級），本單決策文件寫「未覆蓋」 | 是（§3.7 有單內容） |
| J-800-4 | fail-closed：索引缺列／讀索引出錯／UNKNOWN（含缺 key、空 hash、空資料夾、列表漏檔）；**orphan-only 資料夾的 push 補全改成需 `--not-exist-upload`** | 是 |
| J-800-5 | 長傳輸（chunks 需補段）在 `session.md` 上傳前再查一次（+1 呼叫） | 先不做 |
| J-800-6 | 路徑 B 的「報告不實」另單 | 另開 d |
| J-800-7 | 1 個既有夾具改預期（§4.2） | 可以 |
| J-800-8 | **切兩個 PR**：PR-1 快照貫穿（行為中性重構＋並行測試）、PR-2 守門＋備份＋條件記錄；或合成單一 PR | **切兩個**（合起來約 125 行 src／450 行測試，審不完一次；PR-1 可獨立合併，也修了無 raw 上傳的快照缺口） |

## 8. PR 切分與總圖／決策清單

- **PR-1**（agora，行為中性）：`store.py`（`_push_session_md_only` 簽名與暫存上傳；`push_mirror` 傳 `data`／`digest`）、`tests/unit/test_push_snapshot_800.py`（新；第一行 `import _guard`；E4 兩種 raw、讀後／守門後／上傳時替換 mirror）。
- **PR-2**（agora，依賴 PR-1）：`publish.py`、`store.py`（`_index_base`、`Index.put_if`／`busy_ms`、備份、`push_mirror` 流程）、`tests/unit/test_push_stale_mirror_800.py`（新）、§4.2 的 1 處夾具、README（`push session` 與 exit 碼表各一句）。PR 說明貼 J-695-24 原文與新文。
- `overview.md`：不改。`decisions.md`：D-800-1 隨本 commit 更新到 v1.2。

## 9. 審查處理表

### 9.1 REVIEW-800-2（openai/gpt-6，commit 8084481）

| 項 | 核對與處理 |
|---|---|
| 高 1 推送後無條件寫索引會抹掉並行 V2 | **成立**（讀碼：`Index.put` 無條件 delete＋insert，`store.py:4156`；`remember` 先 mirror 後索引，`store.py:1840-1857`；sync 以 `before.get(u)==md5 and mirror 存在` 判定無變化，不修復不一致）。處理：改**條件更新**（`put_if`，`BEGIN IMMEDIATE` 內檢查 base）；不能更新就不寫、保留較新列，後果寫明；C-800-3 加真交錯測試與連續兩次編輯回歸；C-800-11 改寫。不新增持久化基底／互斥 |
| 高 2 無 raw 實際上傳不是讀到的 `data` | **成立**（`store.py:1971` 重 `md5_file(folder/"session.md")`、`:1976` 上傳 mirror 檔；`_push_chunked` 才從 `data` 寫暫存）。處理：§3.3：快照貫穿兩分支；`_push_session_md_only` 改簽名並從暫存上傳；列進 src 估計；PR 切分（J-800-8）；C-800-8 E4、C-800-13(d) 無 raw 與 chunks 各一格 |
| 中 3 缺 key≠不存在、空 hash≠缺檔 | **成立**（`store.py:1053-1059` 輸出 `""`；`store.py:2259-2266` 註解）。處理：§2 重寫：ABSENT 只在明確 rc=3／`_push_back` 確證（新參數 `gone`）；缺 key／空 hash／空資料夾／列表漏檔＝UNKNOWN fail-closed；C-800-6 補測；+0 呼叫仍成立（不為此多查）；行為改變列入 J-800-4 |
| 中 4 讀序不解所有交錯 | **成立**。處理：撤回「讀序解決」；§3.3 E1～E6 逐格寫保護與不保護；C-800-8 加「I 之前」「I 與 M 之間」「驗證後到寫索引之間」；**v1.1 把兩個 `raw_segments` 測試改成預期拒絕的決定撤回**（先捕捉 I，E3 維持快照）；未重跑，標明 |
| 中 5 備份失敗仍說已另存 | **成立**。處理：§3.1 三種結果表；失敗話術明說未備份；不壓過拒絕碼；C-800-13（失敗、損毀同名、併發、位元組＝快照）；揭露背景 sync 已覆蓋的限制 |
| 中 6 讀索引位置造成新拒絕；deadline | **成立**。處理：只捕捉不判斷；唯讀連線、不用 `Index(paths)`（避免建檔／升版／重建副作用）；M＝R 與 managed 不看；C-800-4(d)、C-800-10；本機等待 `min(2.0, 剩餘期限)`＋先 `check_deadline`，實際耗時**未量測**（R-9） |
| 中 7 stderr 順序 | **成立**（`cache.py:476-489` 迴圈內先印人話、`cli.py:403-405` 後印 marker／JSON、`cli.py:388-390`）。處理：契約只要求 marker、JSON 依序同 ID；人話與備份提示獨立；不改 CLI 流程 |
| 稱 CAS 過度 | **採**：全文改稱「盡力的本地版本比對」；保證限於 I 代表基底且無競爭（§0-2、§3.2） |
| 證據未附（補記錄後剩 3 個紅） | **採**：§1.3 標明該次輸出未存檔；v1.2 另撤回其結論（§4.2） |
| 契約 1／6／7／8／10／11 | 依上列修（1 順序、6 三態、7 例外時機併 4、8 多交錯、10 managed 索引失敗、11 不倒退且用快照） |
| 路徑 D | 另單，§3.7；不視為已防護 |
| 估計 40 行 | 重估並切 PR（§5、§8）；仍是估計 |

### 9.2 REVIEW-800（Haiku，commit 5827623）

見 v1.1 的處理（已併入本版內容；該表的條目在 v1.2 沒有被推翻，只被上表修訂）：高 1 索引非可信 base→§3.2／§3.6；中 2→§2；中 3→§3.1；中 4→§3.3；中 5→§3.1／§4.1；低 6→§3.6；D 路徑→§3.7。
