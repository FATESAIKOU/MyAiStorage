# 800：mirror 比雲端舊時，`push` 不可把舊內容推上去

狀態：設計 v1.1（依 REVIEW-800 修高 1、中 2～5、低；作者模式，架構師親寫；待非作者審查者複審，b／c 級核准流程照工單規則）。基於 main df7c9148 的讀碼、假 rclone 重現、與一份副本上的原型實測（已還原）。未連真 Drive、未讀真目錄。證據檔（不在 repo）：`/home/worker/work/MyAiStorage-team/m800/`（`test_probe_800.py`、`probe-before.txt`、`probe-after-prototype.txt`、`proto-test-run.log`）。

## 0. 結論（v1.1 把保證收窄，不再宣稱「普遍阻擋舊 mirror」）

1. **洞是真的、兩條分支都重現**（§1.2）。根因：`publish.refuse_mirror` 的 md5 比對有 `managed` 條件（`src/agora/publish.py:112`）。
2. **能保證的（方案 X，建議）**：mirror push 對 unmanaged session 做一次 **compare-and-swap on「這台機器上次記錄的雲端版本」**——雲端 md5 R 與 mirror md5 M 不同時，只有 R＝本機索引記的 md5 I 才放行（雲端自從這台上次記錄後沒人動過）；否則 exit 7、不覆寫、先備份再 pull。它保護的是「**另一個寫者在這台上次看到之後發布了新版**」。
3. **不保證的（仍不保護，§3.6 逐條）**：(a) 本機 mirror 被還原成舊版、而雲端沒動（`I＝R`、`M` 舊）——和「手動編輯」在 md5 上無法區分，會放行；(b) 守門到上傳之間的 TOCTOU（雲端沒有 CAS）；(c) **outbox 更新條目**（`continue`／`import --session`／背景上傳器）對 unmanaged 的過期 base（路徑 D，實測雲端被蓋成第三版）——**現在就建議開另單追蹤**（§3.7）；(d) 索引不可信（重建、缺列）時偏保守拒絕，不是保護。
4. **可信 base 的決定（J-800-1，高 1）**：三個選項（§3.2）——X 索引 md5＋推送成功後記錄、Y 另設同步基底記錄、Z 一律拒絕 M≠R。我的評估：Y 對「mirror 還原」那個反例**同樣不保護**，只多出遷移與交錯成本；Z 最保守但**破壞既有、有測試的「pull 後編輯 mirror 再 push」流程**。建議 X，但**必須同時**做兩件事：先讀 I 再讀 M（防背景 sync 交錯）、成功推送後把索引記錄更新成剛驗證過的版本（否則連續兩次「編輯後 push」第二次會被誤拒）。
5. **Drive 呼叫數 +0**（§1.3：被拒時還少一次 lsjson、一次上傳）；多的是本機 sqlite 讀寫。
6. **原型實測的既有測試影響**（§1.3）：只加守門時 8 個 push 相關檔 410 個測試 5 個紅；補上「推送成功後記錄」後剩 3 個，其中 2 個測試的**夾具與新守門不相容**（一個把 `list_one` 謊報、一個在 gate 之前注入 `remember`）。PR 要改這兩處夾具的預期（§4.2），不弱化其他斷言。
7. src 約 40 行（`publish.py`＋`store.py`），測試約 300 行，單一 PR（不含 D）。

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

→「推送成功後更新記錄」是方案的必要部分（不是優化）；另外 3 個夾具要改（§4.2）。

## 2. 為什麼是 `refuse_mirror`，以及它今天看得到什麼

`publish.refuse_mirror`（`publish.py:99-118`）是 mirror push 的唯一守門，兩條 `push_mirror` 分支都經它（`store.py:1973` 無 raw、`store.py:2022` chunks）。今天它對 unmanaged 什麼都不比：

```
managed, remote, code = lease.gate(drive, paths, [(ulid, listed)], errors=errors)[ulid]
...
if code is None and managed and remote is not None and mirror_md5 != remote:
    code = "unverified"
```

**雲端證據的來源（不靠 `gate` 的 `remote`，REVIEW-800 中 2）**：`gate` 回傳的 `remote` 為 None 時分不出「查詢失敗」「資料夾不在」「在但缺 session.md」（`lease.py:227-234`：兩處都 `return …, None, False`）。但呼叫端在呼叫 `refuse_mirror` 時**已經有證據**：`listed` 參數（`cache.py:441`／`472`／`593` 傳 dict；`_push_chunked` 在 `on_drive is None` 時自己 `list_one`，rc=3 或 `directory not found` → `{}`，其他錯誤 raise，`store.py:2010-2022`）。因此守門的雲端狀態直接從 `listed` 判，不動 `lease.py`：

| `listed` | 意思 | 守門動作 |
|---|---|---|
| dict 且有 `session.md` | PRESENT：R＝`listed["session.md"]` | 依 §3.1 判斷表 |
| dict 沒有 `session.md`（含 `{}`：rc=3／資料夾不在；空資料夾；只有孤兒） | ABSENT：沒有可被覆蓋的版本（呼叫端已用既有規則決定可不可復活：`_push_back`、`_absent`） | **不動**（維持今天的行為） |
| `None`（只有直接呼叫 `push_mirror(..., listed=None)` 才會；production 的呼叫端都傳 dict） | UNKNOWN | 守門**自己做一次 `store._directed_look`**（+1 次呼叫，僅此情形）：`look.there is True` → PRESENT；`False` → ABSENT；`None`（查詢失敗）→ **fail-closed**：`REFUSED[ulid]="unverified"`、`LeaseError("unverified") from look.error`（exit 8，保留 #792 的離線原因鏈），不上傳 |

managed 的分支（`gate` 的結果）一個位元都不動。

## 3. 方案

### 3.1 判斷（unmanaged、PRESENT）

M＝mirror 的 `session.md` md5、R＝雲端 md5、I＝本機索引該列的 md5（`Index.md5`，`store.py:4148`；**在讀 mirror 之前先讀**，§3.3）。

| M vs R | I | 意思 | 動作 |
|---|---|---|---|
| M＝R | 任意 | 雲端已是這一版 | 放行（#810：session.md 不重傳；chunks 的缺段仍會補） |
| M≠R | I＝R | 雲端自這台上次記錄後沒動；mirror 被改過（手動編輯，或本機寫入） | **放行** |
| M≠R | I≠R | 雲端變了（別的寫者），不論 mirror 有沒有被改 | **拒絕 `stale-base`（exit 7）** |
| M≠R | I 缺列、或讀索引丟 `sqlite3.Error` | 不知道這台上次記錄了什麼 | **拒絕**：缺列＝`stale-base`（7）；sqlite 錯誤＝`unverified`（8）；皆不上傳 |

**拒絕時**（C-800-1）：不上傳、不動 mirror、不動 outbox；`publish.REFUSED[ulid]="stale-base"`；沿用 #695 的輸出契約——stderr 先是 marker 行 `agora-lease-conflict agora:<ULID>`，下一行**另外**是 JSON `{"id": "agora:<ULID>", "code": "stale-base"}`（`cli.py:403-405`，不改 marker 格式來遷就新守門；混合拒絕時 8 優先，`cli.py:406`）；再有一行**專用的人看的話**（取代既有的 `REFUSAL_WORDS["stale-base"]`，它提 outbox，不適用 mirror push）：

```
[agora] agora:<ULID> 傳不上去：雲端的版本和這台上次記錄的不同，不覆寫。要保留這台的修改，請先備份（已另存一份到 <state>/push-rejected/<ULID>-<md5>.md；pull／同步會用雲端版本覆蓋 <mirror>/session.md），再 agora pull session agora:<ULID>，然後把要保留的修改重做一次
```

**備份（中 3）**：備份發生在**拒絕當下、pull 之前**，不靠使用者記得：`push_mirror` 在回 `stale-base` 前把 mirror 的 `session.md`（M 的那份位元組）寫成 `<state>/push-rejected/<ULID>-<M>.md`（`write_atomic`，同名就略過；失敗只警告、仍拒絕）。話術、README 與 C-800-1 的斷言都要求「備份在 pull 之前」。**同步的風險要揭露（R-3）**：拒絕之後下一次到期的 `sync` 本來就會用雲端版本覆蓋 mirror（`mirror_one`，`store.py:2099-2100`，既有行為，本單不改），所以 mirror 內未保存的修改可能在使用者動手之前就被覆蓋——備份檔就是為此而存。

### 3.2 可信 base：三個選項（J-800-1）

REVIEW-800 高 1 的反例：本機把 V2 寫入 mirror／索引（outbox 上傳成功或離線本機寫入），雲端也是 V2；之後 mirror 因舊快照、還原或並行工作變回 V1，索引仍 V2；R＝I＝V2、M＝V1 → 放行並把 V1 推上去覆蓋 V2。**這個反例成立**（讀碼：`remember`＝先複製 mirror 再 `index_file`，`store.py:1840-1857`；索引與 mirror 各自可寫）。

| | X：索引 md5（I）＋讀序＋推送成功後記錄 | Y：另設「同步基底」記錄（只在確認雲端＝該版時寫） | Z：不依賴 base，M≠R 一律拒絕（只放行 M＝R） |
|---|---|---|---|
| 擋「別的寫者在我上次記錄後發布新版」（A1／A2／B 的實測洞） | 是 | 是 | 是 |
| 擋「mirror 還原成舊版、雲端沒動」（高 1 反例） | **否**（I＝R） | **否**（基底＝R，M≠R；md5 無順序） | **是**（M≠R 就拒絕） |
| 保留既有「pull 後編輯 mirror 再 push」（`test_push_overwrites_the_copy_on_drive` 等） | 是 | 是 | **否**：所有手動編輯後的 push 都被拒，只剩 M＝R |
| 新狀態 | 無（推送成功後多寫索引一列） | 新記錄（`<state>/…`／每個 ULID 一檔）＋寫入時機：`mirror_one` 下載後、上傳驗證後；**既有 session 沒有記錄**＝全部先拒絕或要補寫（遷移）；與 #870 背景 sync、`index_pending` 重試、outbox 上傳交錯要各自設計 | 無 |
| src 增量 | 約 +40（含備份、tri-state、讀序、記錄） | 約 +100（記錄、寫入點×3、遷移、失效規則） | 約 +15 |
| 與 #870 | 讀序規則解交錯（§3.3） | 多一個寫入者（背景行程）要和 mirror／索引同序 | 無關 |

**建議 X，且明寫它不保護 Y 也不保護的那一格（還原的 mirror）。** Y 的額外成本買不到高 1 要的保護（還原／並行工作造成的 M 舊在 md5 上就是「M≠基底」，與編輯相同）；Z 會把支援中的流程拿掉。**如果 PM 的要求是「mirror 比雲端舊就絕不推」，唯一做得到的是 Z**——代價是失去手動編輯後 push。把這個二選一列給 PM（J-800-1）。

### 3.3 矩陣：索引與 mirror 的各種交錯（中 4）

I＝索引 md5、M＝mirror md5、R＝雲端 md5；「讀序」＝`push_mirror` 先讀 I（在讀 `session.md` 之前）。

| # | 情境 | 狀態 | 結果 |
|---|---|---|---|
| 1 | sync／pull 後編輯 mirror，雲端沒動（`test_push_overwrites_the_copy_on_drive`） | I＝R，M≠R | 放行 ✓ |
| 2 | 同上，**推送成功後再編輯再推**（`test_push_sends_session_md…`） | 第一次推送後記錄把 I 更新成推上去的版本；第二次 I＝R | 放行 ✓（沒有「推送成功後記錄」→第二次被誤拒，原型實測） |
| 3 | 別台發布新版，這台沒 sync（A1／A2 重現） | I≠R，M＝I | **拒絕 7** ✓ |
| 4 | 兩邊都改（分叉） | I≠R，M≠I | 拒絕 7 |
| 5 | 正常 stage→remember→upload→push | 上傳後 R＝M＝I | M＝R，no-op ✓ |
| 6 | stage 已 remember、上傳還沒完成（outbox 非空） | I＝M（新）≠R | 既有 `_waiting` 先擋（`cache.py:413-423`）；若是「檢查後才 stage」的空檔（路徑 B）→ I≠R → 拒絕 7（保守，訊息略誤導，無遺失；V2 仍在 outbox） |
| 7 | `remember` 的索引寫入失敗（`pending-index` 標記，`store.py:1849-1857`） | I＝舊（＝R）、M＝新 | 放行（合法：mirror 比記錄新、雲端沒動） |
| 8 | **背景 sync（#870）在 push 讀取之間完成**：`mirror_one` 先下載 mirror、後 `index.put`（`store.py:2098-2109`） | 若 push **先讀 M 後讀 I**：M＝V1（舊）、I＝V2'（剛寫）＝R → **誤放行 V1** | **讀序規則**：先讀 I 再讀 M → I＝舊記錄≠R → 拒絕 ✓（C-800-8 指定的交錯測試） |
| 9 | 背景 sync 寫了 mirror、尚未 `index.put` | M＝R（新）、I＝舊 | M＝R，no-op ✓ |
| 10 | 兩台各自 edit→push（先到先得） | A 先推：R＝A 的版本；B 的 I＝舊≠R | B 被拒 7 ✓（本單的主要價值） |
| 11 | `import --session` 首推 | 新 ULID：雲端沒有 → ABSENT／`_absent`，由 outbox 送出；送出後 M＝R | 不經此守門 ✓；之後的 mirror push 是 M＝R no-op |
| 12 | 索引被重建（#872）或升版：I＝M（以 mirror 為準） | 若 R≠M：拒絕 7（保守）；使用者備份＋pull | 偏保守，不是保護（§3.6） |
| 13 | mirror 被還原成舊版（高 1 反例） | I＝R，M 舊 | **放行（不保護）** |
| 14 | 索引列缺（未索引、`index.drop` 的 unfinished） | I＝None | 拒絕 7 |
| 15 | sqlite 鎖住／損毀（`sqlite3.Error`） | 讀不到 I | 拒絕 8，不上傳；#744 期限不涉及（本機） |

**讀序與記錄的實作位置**：兩者都在 `store.push_mirror`（它已有 `ulid`、`paths`、讀 `data` 的第一步）：開頭先 `base = Index(paths).md5(ulid)`（`sqlite3.Error` → 8），傳進 `publish.refuse_mirror(..., base=base)`；兩條分支驗證 Drive 的 md5 通過之後，用**剛才讀過的 `data`**（不是重讀 mirror）更新索引列（`index.put(ulid, digest, hdr, body)`），失敗只警告。

### 3.4 離線或查不到時（fail-open／fail-closed）

| 情形 | 今天 | 本設計 | 資料風險 |
|---|---|---|---|
| 列表整個失敗／定向查詢失敗（`cache.py:429-436`、`cache.py:443-446`） | 已拒絕「連不上 Drive」 | 不變（含 #792 的離線原因鏈） | 無 |
| `refuse_mirror` 的 UNKNOWN 且查詢失敗（§2 表第三列） | 放行後接 `drive.upload`（若上傳碰巧成功＝盲寫） | **fail-closed 8** | fail-open＝盲目覆寫；fail-closed＝重試 |
| ABSENT（`{}`、空、缺 session.md、rc=3、新 Drive） | 放行（復活路徑已有 `_push_back`／`_absent`／`_fresh_drive` 的守門） | **不變** | 沒有可覆蓋的版本 |
| 索引缺列／sqlite 錯誤 | （不適用） | fail-closed 7／8 | 見 §3.3 #12／#14／#15 |

**離線 stage／import**：outbox 路徑完全不經 `refuse_mirror`（只有 `store.py:1973`、`2022` 兩個呼叫點），所以本地保存與 outbox 保留不受影響；mirror push 本來就不能離線上傳。**未驗**：#826 `import --session` 的離線情形沒有實跑（讀碼：走 outbox）。

### 3.5 與其他單的相容

- **#695**：managed 分支、`lease.gate`、碼表、exit 7／8 對應、marker／JSON 分行格式都不動；J-695-24「unmanaged 走既有路徑」被修訂的範圍＝「mirror push、PRESENT、R≠M 且 R≠I」這一格；PR 說明貼原文（`publish.py` 模組說明：「Every other session takes the existing path unchanged, so an ordinary publish, a mirror push of an edited mirror, … behaves exactly as on main」）與新文。exit 7 的語意由「租約衝突」擴為「unmanaged 的雲端版本與這台記錄不同」，**README 的 exit 碼表要補一句**。
- **#744**：不新增遠端呼叫（UNKNOWN 才 +1，且不在 production 路徑）、不新增期限；`lease.gate` 內期限用完→`unverified` 的既有路徑不變；本機 sqlite 錯誤不是遠端工作。
- **#826**：`import --session` 走 outbox，不經守門；owner／host refusal 不變。
- **#870**：背景 sync 與 push 的交錯由讀序規則處理（§3.3 #8）；`inflight` 與本守門無關。
- **#835／#870 降呼叫量**：+0。

### 3.6 仍不保護（如實列）

1. **mirror 還原成舊版而雲端沒動**（§3.3 #13）：md5 無順序，與手動編輯不可分。要擋只能用方案 Z。
2. **TOCTOU**：從讀到 R 到 `session.md` 上傳之間，另一台仍可能發布而被蓋掉；雲端沒有 compare-and-swap。窗口：無 raw＝一次上傳；chunks＝先傳缺的段（大 raw 可能數分鐘）再傳 `session.md`。managed 靠租約**（前提是所有寫入者都遵守租約，不是 Drive 層的 CAS）**；unmanaged 沒有。事後只能偵測（上傳後確認列表：`store.py:1979-1981`、`2059-2061`），不能還原。可選的「長傳輸前再查一次」（+1 呼叫）列為 J-800-5，建議先不做。窗口大小**沒有量測**（v1 的「小幾個數量級」已撤回）。
3. **路徑 D**：§3.7。
4. **索引不可信時偏保守拒絕**（重建、升版、缺列）：拒絕是保護的反面（造成多一次備份＋pull），不是對 mirror 舊的保護。
5. 路徑 B 中「雲端＝mirror、outbox 新版尚未上傳」時 push 回報成功：不是資料遺失，是回報不實（J-800-6，另單）。

### 3.7 路徑 D：另開單追蹤（PM 傾向：現在就開）

我同意現在就開、且設計明寫「**仍未保護**」。建議單內容（PM 開單時可用）：
- 標題：agora：unmanaged session 的 outbox 更新條目（`.update`）以過期 `base_md5` 送出時，會蓋掉雲端較新的版本
- 事實：本單的探針（`probe-before.txt` 的 D 行）——同一台 stage 一筆 base＝V1 的更新、雲端已是別台的 V2'，`upload_batch` 後雲端變成第三版；`publish.refuse` 對 unmanaged「never refused here」（`publish.py:69`、`publish.py:83-92`）；`continue`、`import --session`（#826）、背景上傳器都經這條。
- 要決定的：拒絕後條目怎麼收尾（保留 outbox＋exit 7、自動 fork、合併提示），以及是否讓 unmanaged 的更新也 `base_check`（#695 J-695-24 的修訂）。
- 層級：c（同步／衝突語意屬介面，架構師必經）。

## 4. 契約（C-800-n）

共同做法：`tests/unit`，`env` 假 rclone；「另一台」＝另一組 `AGORA_CACHE_DIR`／`AGORA_STATE_DIR`；本機 `store.sync(kick=False)`；整庫分支 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)`；呼叫數讀 `calls.log`（`_deadline_744_world.calls`）。

### 4.1 契約表

| # | 契約（輸入 → 輸出／錯誤） | 轉紅點 |
|---|---|---|
| C-800-1 | **A1 略過分支**：unmanaged、mirror＝V1、索引＝V1、雲端＝V2'、outbox 空 → `push session <id>`：exit **7**；雲端 `session.md` 仍是 V2'；mirror、outbox 不變；stderr 依序有 marker 行 `agora-lease-conflict agora:<U>`、**獨立一行** JSON `{"id": "agora:<U>", "code": "stale-base"}`（#695 `cli.py:403-405`）、一行人看的話（含「備份」且「備份」出現在「pull」之前、含 mirror 路徑）；`<state>/push-rejected/<U>-<M>.md` 存在且位元組＝被拒當下的 mirror | 拿掉守門 → exit 0＋雲端變 V1；把碼改成別的 → exit 紅；沒備份檔／話術順序顛倒 → 紅；marker 與 JSON 合併成一行 → 紅 |
| C-800-2 | **A2 整庫分支**：同 C-800-1，`DIRECTED_BATCH_MAX=0`，並斷言走了整庫（列表呼叫數） | 只在略過分支加 → 紅 |
| C-800-3 | **合法編輯（pull 後編輯 mirror、雲端沒動）**：exit 0、雲端＝mirror；**同一案例的 `lsjson`／`copy`／`copyto` 次數與改動前一致**（PR 內先量基準寫死）；**再編輯再推第二次**也 exit 0（「推送成功後記錄」） | M≠R 一律拒絕 → 紅；沒有推送後記錄 → 第二次紅；多打 Drive → 次數格紅 |
| C-800-4 | **分叉**：mirror 被改（M≠I）而且雲端也變（R≠I）→ exit 7、雲端不變、有備份檔 | 只看 I＝M → 紅 |
| C-800-5 | **同版**：M＝R → exit 0，session.md 不重傳（**併入既有 #810 回歸**：不新增測試檔，擴充該回歸的斷言）| — |
| C-800-6 | **雲端狀態三態（中 2）**，指定路徑：(a) **直接測 `publish.refuse_mirror`**：`listed={"session.md": X}`（PRESENT）、`listed={}`（ABSENT，含 rc=3 的 chunked 路徑）、`listed={"other": …}`（缺 session.md＝ABSENT）、`listed=None` 且 `_directed_look` 回 `there=None`（UNKNOWN 失敗）／`True`／`False`；(b) 真實路徑：**無 raw 的 session**（`kind none`）以 `listed=None` 呼叫 `store.push_mirror`，替換 `store._directed_look` 失敗 → `LeaseError("unverified")`（exit 8）、**無任何上傳呼叫**、#792 原因鏈保留；(c) chunks 的 `list_one` 丟非 rc=3 的 `StoreError`（沿用既有 `unverified_if_seen` 路徑）→ raise、無上傳；(d) 新 Drive／`_fresh_drive` 與 `--not-exist-upload` 復活（rc=3、空列表、缺 md5）→ **照舊上傳**（沿用既有測試，一字不改） | UNKNOWN 失敗時放行 → 出現上傳（紅）；ABSENT 也拒絕 → 復活測試紅 |
| C-800-7 | **索引缺列／sqlite 錯誤**（**併 C-800-4 參數化**：缺列、`Index.md5` 丟 `sqlite3.OperationalError`（busy）、損毀）：缺列 → exit 7；sqlite 錯誤 → exit 8；都不上傳、都有備份（缺列時）；`pull` 之後再 push 成功 | 缺列放行／sqlite 錯誤放行 → 紅；缺列時 raise 非 `LeaseError` → 紅 |
| C-800-8 | **讀序（背景 sync 交錯，§3.3 #8）**：注入在 `push_mirror` 讀完 mirror 之後、`refuse_mirror` 之前，模擬 `mirror_one` 完成（mirror 改為 V2'、`index.put` V2'）→ 因為 I 已在讀 M 之前讀走（舊記錄），push 拒絕 7、雲端仍 V2'；**對照**把讀序改成先 M 後 I → 誤放行 V1 | 讀序顛倒 → 紅 |
| C-800-9 | **B 路徑（檢查後才 stage）**：略過分支、unmanaged、雲端＝V2'、mirror＝V1；**注入點在最後一次 `_waiting` 檢查之後**（取 `store._directed_look` 的包裝：它在 `cache.py:429` 的檢查之後被呼叫，回傳前 `store.stage` 一筆新版、**不 `remember`**，以免提早改 mirror／索引）→ exit 7、雲端仍 V2'、outbox 條目還在 | 守門只看 `staged` 快照 → 紅；注入點提前（測到既有拒絕）→ 這格失去意義（用「`_waiting` 必須為假」的前置斷言防呆） |
| C-800-10 | **managed 不變**：managed、mirror≠雲端 → 仍 exit **8**（不是 7）；managed 且 M＝R → 放行（沿用 #695 既有測試一字不改） | 把新判斷放到 managed 之前 → managed 變 7（紅） |
| C-800-11 | **推送成功後記錄**：成功推送後 `Index.md5(U)` ＝剛推上去的版本（用讀過的 `data` 的 md5，而不是重讀 mirror：在推送途中把 mirror 改掉也一樣）；索引寫入失敗只警告、推送仍成功 | 記錄用重讀的 mirror → 推送途中改 mirror 的格紅 |
| C-800-12 | （併入 §4.2／決策文件，不另列測試）D 未覆蓋與原因寫進 `decisions.md` D-800-1 | — |

### 4.2 既有測試的預期要改（只改這 3 處，不弱化其他斷言）

1. `test_cache.py::test_push_checks_the_md5_drive_reports`：夾具把 `list_one` 一律回 `{"session.md": "0"*32}`。改成只在**上傳之後**的那次呼叫回謊報值（或把索引設成與假 md5 一致），保留「`md5 不符`」的斷言。
2. `test_segment_write.py::test_push_publishes_the_session_md_it_read_not_a_newer_one`、`test_push_mirror_takes_the_manifest_from_the_session_md_it_sends_not_from_the_header_it_was_handed`：它們在 `raw_segments` 第一次呼叫時 `stage`＋`remember`（那一刻索引被寫成新版，早於守門）。新守門在此情形**拒絕**（C-800-8／§3.3 #6、#8 的形狀）。預期改成「exit 7／`LeaseError`、雲端不變、outbox 的新版還在」，保留「manifest 取自讀到的位元組」的意圖（改在 `remember` 之前注入，或用 managed 的對照）。
3. `test_push_deadline_777.py::…[sigterm]`：原型第一輪紅，補記錄後的重跑**沒有再跑**；PR 內先確認它在 main 上是否本來就不穩。

## 5. 精簡（逐項回答 REVIEW-800）

| 建議 | 處理 |
|---|---|
| 契約 5 與 10 併入既有 #810／呼叫數回歸 | **採**：C-800-5 併入 #810 回歸；呼叫數基準併入 C-800-3 |
| 契約 7 併 4 參數化 | **採** |
| 契約 12 留決策文件 | **採**（C-800-12 不是測試） |
| 保留 1～4、6、8、9、11 為獨立行為 | 採（重新編號後為 C-800-1～4、6、8、9、11） |
| 守門不依賴 `lease.gate` 的 `remote` | 採（§2：用 `listed` 三態；`lease.py` 不動） |
| 另設同步基底記錄（Y） | **不採**，理由 §3.2（不保護還原、遷移與交錯成本、+60 行） |
| 其他：沒有新旗標、環境變數、exit 碼、marker 格式 | — |

估計：src 約 40 行（`publish.py` 約 +22：三態、`base` 參數、備份呼叫；`store.py` 約 +18：讀序、推送後記錄、備份函式）；測試約 300 行；README 兩句。比 v1 的「12 行」多，因為 v1 沒計入三態、讀序、記錄、備份。

## 6. 風險

- **R-1 索引不可信時偏保守**（§3.3 #12／#14）：多一次備份＋pull，無遺失。
- **R-2 TOCTOU**：§3.6。
- **R-3 備份與同步**：§3.1：拒絕後 mirror 的未保存修改可能在使用者動手前被下一次 `sync` 覆蓋（既有行為）；備份檔在拒絕當下寫入。**未驗**：備份檔累積的清理（每次被拒一份；同名略過，不會無限增長於同一版本）。
- **R-4 與 G2**：G2 收尾是 `push session --all`（drain outbox，README），不經本守門；**MLP 側是否另有對特定 id 的 mirror push 未驗**——若有，被擋是 exit 7＝雲端較新或兩邊不同，呼叫方應當成「不要刪舊容器」（與 README 呼叫順序一致）。
- **R-5 報告不實（路徑 B）**：另單。
- **R-6（未驗）**：真 Drive 上索引 md5 與列表 md5 的格式一致性（假 rclone 實測一致；`_listing_with_md5` 與 sync 用同一份列表資料，推論一致）。
- **R-7 既有測試**：§1.3／§4.2：3 個夾具要改，已列。

## 7. PM 要定的點

| # | 問題 | 建議 |
|---|---|---|
| J-800-1 | 可信 base（高 1）：**X**（索引 md5＋讀序＋推送後記錄；保留手動編輯流程，**不保護 mirror 還原**）／Y（另設基底記錄；成本高、同樣不保護還原）／**Z**（M≠R 一律拒絕；唯一擋還原，但拿掉編輯後 push 的流程，且 `test_push_overwrites_the_copy_on_drive` 等要改為預期拒絕） | **X**，並接受 §3.6 的「仍不保護」；若 PM 要「mirror 比雲端舊絕不推」→ Z |
| J-800-2 | 拒絕：exit 7＋專用話術＋拒絕當下自動備份到 `<state>/push-rejected/`（C-800-1）？ | 是 |
| J-800-3 | 路徑 D：現在開另單（c 級）並在本單決策文件寫「未覆蓋」？ | 是（§3.7 有可貼的單內容） |
| J-800-4 | 索引缺列／sqlite 錯誤／UNKNOWN 查詢失敗 fail-closed（7／8）？ | 是 |
| J-800-5 | 長傳輸（chunks 且需補段）在 `session.md` 上傳前再查一次（+1 呼叫）？ | 先不做 |
| J-800-6 | 路徑 B 的「報告不實」另單？ | 另開 d |
| J-800-7 | 本單 PR 要改 3 個既有測試的夾具預期（§4.2），可以嗎？ | 可以 |

## 8. PR 切分與總圖／決策清單

- 單一 PR（agora）：`publish.py`、`store.py`（`push_mirror` 讀序／記錄／備份）、`tests/unit/test_push_stale_mirror_800.py`（新；第一行 `import _guard`）、§4.2 的 3 處夾具、README（`push session` 與 exit 碼表各一句）。契約對照表放 PR 說明；PR 說明貼 J-695-24 的原文與新文。
- `overview.md`：不改（沒有新模組、介面、依賴方向；`store` 已 import `publish`，lazy）。
- `decisions.md`：D-800-1 隨本 commit 更新到 v1.1（保證收窄、D 未覆蓋與另單、J-800-1 選項）。

## 9. 審查處理表（REVIEW-800，commit 5827623）

| 項 | 處理 |
|---|---|
| 高 1 索引不是可信 base | **成立**（反例讀碼成立：`remember` 先 mirror 後索引、兩者各自可寫、`mirror_one` 先下載後 `index.put`）。處理：不再宣稱普遍阻擋；§3.2 三選項（X／Y／Z）與評估、§3.6 逐條「仍不保護」、§3.3 矩陣；X 加兩個必要部分（讀序、推送後記錄）；J-800-1 給 PM；C-800-8 測讀序 |
| 中 2 查詢失敗 vs 確認不存在 | **成立**（`lease.py:227-234` 兩處都 `return …, None, False`）。處理：不依賴 `gate` 的 `remote`；§2 用呼叫端的 `listed` 三態（PRESENT／ABSENT／UNKNOWN），UNKNOWN 才自己查一次且失敗 fail-closed；偽碼與 C-800-6 重寫（含失敗、空資料夾、缺 md5、rc=3、新 Drive、兩種 raw 的指定路徑）；「只改 `publish.py`」的說法撤回（`store.py` 也要改） |
| 中 3 提示先 pull 會丟本機修改 | **成立**（`store.py:2099-2100` `drive.download` 覆蓋）。處理：拒絕當下自動備份（`<state>/push-rejected/`），話術與 README 先備份再 pull，C-800-1 斷言順序與備份檔；揭露下一次 `sync` 也會覆蓋（R-3） |
| 中 4 矩陣 | **採**：§3.3 十五格（含 stage→remember→upload→push、索引失敗重試、兩機、import 首推、背景 sync 交錯、索引重建、mirror 還原）；發現並寫入兩個必要部分（讀序、推送後記錄） |
| 中 5 marker／JSON 與測試路徑 | **成立**（`cli.py:403-406`）。處理：C-800-1 把 marker 與 JSON 分行斷言、不改 marker；C-800-6 指定 `refuse_mirror` 直接測＋無 raw 真實路徑；C-800-9 注入點指定在最後 `_waiting` 檢查之後、不 `remember`，並加前置斷言 |
| 低 6 事實與工期 | **修**：「managed 靠租約」加前提（不是 Drive CAS）；「小幾個數量級」撤回、窗口標「未量測」；「remote 由已有列表帶出」改成「`listed` 由呼叫端提供；chunks 無列表時 `_push_chunked` 自己 `list_one`（既有呼叫）」；src 重估 12→約 40 行 |
| 探針／原型可信度 | 原型已附輸出與測試結果（`probe-after-prototype.txt`、`proto-test-run.log`）；原型程式不附（已還原），PR 以契約測試取代；呼叫數基準缺「合法情形」已在 §1.3 註明並放進 C-800-3 |
| 離線 stage／import 驗證 | §3.4：讀碼確認 outbox 不經守門；`import --session` 離線未實跑，標未驗 |
| 契約逐條評估（1、2、3、4、6、7、8、9、10、11、12） | 見 §4.1 與 §5：1、2、3、4、6、7、9、10、11 已依評估修；5 修成「只斷言 session.md 不重傳」；8 控制租約狀態（用既有 #695 夾具） |
| D 路徑（回答 PM 的問題） | 同意現在就開另單、設計明寫未保護：§3.6／§3.7（附單內容草稿）；單號待 PM 開 |
