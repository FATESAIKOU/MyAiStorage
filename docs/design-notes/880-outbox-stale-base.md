# 880：unmanaged session 的 outbox 更新條目，以過期 base 送出時不可蓋掉雲端較新版

狀態：**設計 v6；PR-1／PR-2／PR-3 已實作並合併**（#906 ce67118a、#907 40bf27b8、#910 56dd53ad；設計 PR #905、#909）。v6 只補 §4.2 的通則、`OSError`／`ValueError` 例外範圍、§7 的既有測試修訂紀律，並更新狀態。以下為 v5 的狀態說明：

設計 v5（v4 之上只改一點：§4.2「誰跳過」第 3 點與 C-880-17 的 `selected`→`exclude`，見 §11.4；以下是 v4 的說明）：作者模式，架構師親寫；**只修 §4.2／PR-3**：依 REVIEW-880-3（google/gemini-helium-high：無高；PR-1／PR-2 已收斂；中×3、低×3 全在 §4.2）修訂；v3 的十項審查者已確認修好；處理表 §11.2（v2→v3）、§11.3（v3→v4））。作者模型：claude-sonnet-5-5。基於 main a6217a32 的讀碼；**未實跑、未連 Drive、未量測**。背景：`docs/design-notes/800-push-stale-mirror.md`；#695 J-695-24；D-800-1。

## 0. 結論

1. **修法**：`publish.refuse` 對 unmanaged 的 `.update` 條目也做版本比對，**單一修改點**。`upload_batch` 的四個 `publish.refuse` 呼叫點（`store.py:3191`、`3246`、`3297`、`3381`）已全部走這個函式，所以 `continue`、`import --session`、`cache.push` 先送 outbox、背景上傳器（D1～D3）一次涵蓋，呼叫端不改。
2. **判斷共用，不複製**：把 #800 `refuse_mirror` 內 PRESENT 的那張 R／M／I 表抽成 `publish.version_verdict(local_md5, remote_md5, recorded)`，mirror push 與 outbox 都呼叫它。outbox 的對應是 **local＝條目 `session.md` 的 md5、recorded＝條目的 `base_md5`**（見 §2.2：outbox 不能用索引 I，會被 sync 洗掉）。
3. **拒絕後收尾（建議 A）**：保留 outbox、不上傳、exit 7（`stale-base`），與 managed 完全同一條路；自動 fork（B）與合併提示（C）列為選項，**建議另單**（§4）。
4. **介面**：exit 碼、marker、JSON、訊息文字**一個字都不改**；**不需先回 PMO 改介面**。但有一個**行為變更要知會 PMO**：這些指令對 unmanaged 原本「靜默蓋掉」的情形，現在會 exit 7（§5）。
5. **被拒條目停止重試（§4.2，PMO 條件）**：在 `<state>/outbox-parked.json` 記「被 `stale-base` 拒絕、且條目 md5＋base 仍相同」的條目；`kick_uploader`、`background` 的 `_waiting` 與送出集合都跳過它，**條目被重新 stage、或前景 `push` 會解除**。不改 `agora outbox status` 的輸出、不改 `waiting_ulids`（sync 保護與提醒不變），**不需先回 PMO**。
6. **誠實的限制（§8）**：base 是「stage 當下 mirror 的 md5」，不是「這次編輯實際讀過的內容」；所以只保護 mirror 上次 sync 到發布之間的窗口。另外 A 案之下，被拒的條目**目前沒有現成指令可以收掉**（§4）。
7. PR 切分：3 個（§7）。src 估計約 110 行，測試約 420 行（設計時的估計，未與實作比對）。

## 1. 現況（讀碼）

- `publish.refuse`（`publish.py:85-116`）：`lease.gate` 回 `(managed, remote, code)`；只有 `code is None and managed` 才做 `lease.base_check(update_base(entry), remote)`。unmanaged 整段略過（docstring「Unmanaged sessions are never refused here」）。
- `lease._look`（`lease.py:206-246`）：unmanaged 且列表沒有 `lease.json`、本機沒有 seen mark → **不做額外查詢**，直接回 `listed.get("session.md")` 當 remote。所以 unmanaged 的 `remote` 本來就在手上，**修法不新增 Drive 呼叫**。
- `.update` 標記：`store.mark_update(folder, kind, base_md5)`；`stage` 時 base＝`publish.stage_base`（沿用未發布條目的 base，否則是 stage 當下 mirror 的 session.md md5，`publish.py:57-71`）；舊格式標記沒有 base＝`None`。
- `publish.rebase_waiting`（`publish.py:201-210`，`store.py:3796`、`3808`）：送出一版之後，等在後面的新條目若繼承了同一個 base，base 改成剛送出的 md5。它不分 managed，所以 unmanaged 連續本機編輯不會被自己擋住。
- 重現與現況測試：`tests/unit/test_unmanaged_same_as_main_695.py::test_a_stale_base_on_an_unmanaged_session_overwrites_as_on_main` 把「A 後蓋掉 B 先」寫成**期望**（J-695-24）；本單要把它轉成相反的期望。

## 2. 設計

### 2.1 模組切割

PR-1／PR-2 只動 `publish.py`（`lease.py`、`cli.py` 不動；`store.py` 只有 PR-2 的註解與 `refuse` 呼叫多傳一個快照參數，§2.6）；PR-3 的停止重試動 `store.py`、`background.py`（§4.2）：

| 單元 | 職責 | 不做什麼 |
|---|---|---|
| `publish.version_verdict(local, remote, recorded) -> str \| None`（新，純函式） | 回 `None`（放行）或 `"stale-base"`：`local == remote` → 放行；`recorded == remote` → 放行；否則 `stale-base` | 不讀檔、不讀索引、不碰 Drive、不判 unknown（unknown 由呼叫端決定，因為兩個呼叫端的 unknown 規則不同，§2.3） |
| `publish.refuse_mirror`（改） | PRESENT 那段的 `M==R` 與 `I==R` 兩行改呼叫 `version_verdict(M, R, I)` | 行為**位元不變**（#800 全部測試不改） |

**PR-1 抽出時的三條規則（REVIEW-880 中-3，已核對 `publish.py:155-163`）**：
1. `recorded` 要由呼叫端先取：`recorded = base[1] if (base is not None and base[0] == "row") else None`；`base` 可能是長度 1 的 `("norow",)` 或 `("error", exc)`，**不可直接取 `base[1]`**。
2. **順序不可動**：`if version_verdict(mirror_md5, remote_md5, recorded) is None: return` 必須在 `base[0] == "error"` 的 `unverified` 檢查**之前**——否則 M＝R 且索引讀不出來時會從放行變成 exit 8，破壞 #800／#902（`test_c800_4_d_same_md5_and_managed_ignore_corrupt_index`）。原有的「`row` 且 I＝R 放行」併入 `version_verdict` 之後，`error` 與 `norow` 的分支原樣留在其後。
3. `version_verdict` **不判 unknown**：呼叫端必須先確保 `remote` 是 32 位小寫 hex（`store._HEX32`）；否則 `(None, None, *)` 會因 `None == None` 回放行。`refuse_mirror` 已在 `publish.py:144` 做 `valid_hex`；`refuse` 的新分支同樣要做（§2.3）。
| `publish.refuse`（改） | unmanaged 的 `.update` 也進判斷，呼叫 `version_verdict(entry_md5, remote, base)` | 不看索引、不備份、不 fork |

這樣 R／M／I 的「放行條件」只寫在一處（`version_verdict`），符合 SRP；#800 與 #880 的差別只在 `recorded` 的來源（索引 vs 條目 base）與 unknown 規則。

### 2.2 為什麼 outbox 不能用索引 I（排除的方案）

直接把 #800 原樣搬來（M＝條目 md5、I＝索引）**是錯的**：`sync` 會把 mirror 與索引寫成雲端版本。已在 outbox 的 session，`sync` 以 `guard = waiting_ulids(paths)` 略過（`store.py:4841`、`4871`），所以條目**存在期間**索引不會被洗成 V2'；但是：`stage` 之前的 sync 會先把 I 寫成 V2'，之後 `remember` 又把本機草稿 md5 寫進索引，**I 在條目存在時是「本機草稿」或「V2'」，兩者都不是這次編輯依據的版本**。「M≠R 且 I＝R → 放行」因此會在 I＝V2' 的時序放行過期條目，或在 I＝草稿時無意義。條目自己的 `base_md5` 才是「這次寫回依據哪個版本」的唯一證據，等同 #800 判斷表裡 I 的角色。所以對應是：

| #800 mirror push | #880 outbox |
|---|---|
| M＝快照 md5 | local＝條目 `session.md` md5（`store._outbox_session_md5`） |
| I＝索引上次記錄的雲端版本 | recorded＝條目 `base_md5`（`store.update_base`） |
| R＝`listed["session.md"]` | R＝`lease.gate` 回的 remote（同一個 listed） |

### 2.3 `publish.refuse` 的新流程（只描述形狀，不寫本體）

對每個 `ulid`，在 `lease.gate` 之後：

1. `code` 已有（managed 的租約拒絕）→ 照舊。
2. `managed`：照舊（含 unpaired→unverified、`remote == entry md5` 略過、`lease.base_check`）。**一個位元都不動**。
3. **unmanaged（新）**：
   - 非 `.update` 條目（新 session）→ 不判（沒有 base 的概念）。
   - `ulid in unpaired` → `unverified`（8）：條目在讀取期間變了，base 不可信；與 managed 同一規則，下一輪會再試（**不停放**，§4.2）。**這會讓既有的 `test_lease_publish_695.py::test_an_unmanaged_entry_that_changes_while_it_is_read_publishes_as_on_main`（第 689 行，J-24「不受管也照舊」）必紅**（REVIEW-880 高-2，核對屬實）。**我選擇修訂規則、不維持放行**：unpaired 時 `sent_bases` 被設成 `None`（`store.py:3534`），條目的 base 與內容已不成對，放行就是「用不成對的 base 靜默蓋掉」，正是本單要擋的；代價只是多等一輪。該測試隨 J-695-24 一起修訂、改名，期望改為「`unverified`、條目留在 outbox、下一輪（不再 unpaired）上傳」。
   - `recorded is None`（舊格式標記、毀損或未來版本的 `.update` 標記、或這台沒拉過那個 session，base 未知）→ **放行（維持今天）**。毀損／`version != 1`／`base_md5` 格式不符時 `store._parse_update` 也回 `None`（`store.py:2159-2165`，REVIEW-880 低-4），所以這類條目一律當「base 未知」放行；要升級標記格式的單必須留意這條。
   - **`remote` 不是合法 32 位小寫 hex md5**（`None`、`""`、非 hex——`store.py:1056-1059` 缺 hash 時是 `""`；`lease._look` 原樣回 `listed.get("session.md")`）→ **放行（維持今天）**（REVIEW-880 高-1，核對屬實；判斷比照 `publish.py:144`：`isinstance(remote, str) and store._HEX32.fullmatch(remote)`）。**不 fail-closed**：#800 的 UNKNOWN→exit 8 有 `--not-exist-upload` 當出路，outbox 路徑（含背景上傳器）沒有人為覆寫旗標，永遠不回 md5 的來源會讓條目永遠卡住。
   - 否則 `version_verdict(entry_md5, remote, recorded)`；`"stale-base"` → 與其他拒絕相同寫入 `REFUSED[ulid]`、回傳 `{ulid: "stale-base"}`。

呼叫端（四處）已經對回傳的 code 做「印 `REFUSAL_WORDS`、`entries.pop`、`left.append`」，**不需改**。其中 `store.py:3293-3294` 與 `3377-3378` 的註解寫「Unmanaged sessions are not decided here」、`store.py:2186`（`mark_update` docstring）寫「It only matters for a managed session」，PR-2 順手改註解。`3297` 在預設（directed）整批路徑、`3381` 在 `DIRECTED_BATCH_MAX=0` 的整庫列表路徑；`3191`、`3246` 只在資料夾沒有 `session.md` 且有 `lease.json` 時進來，unmanaged 不會到。

### 2.4 依賴方向

不變：`publish → lease → store`、`store` 函式內才 import `publish`（既有）。`version_verdict` 是 `publish` 內的純函式，沒有新依賴；不影響 `docs/architecture/overview.md` 的箭頭，只在 `publish` 的公開介面清單加一列。

### 2.5 SOLID 與精簡

- S：`version_verdict` 只管「兩個 md5 加一個記錄值 → 放不放行」；來源讀取留在呼叫端。
- O：兩個呼叫端共用同一個判斷，未來第三個來源（例如別的寫回路徑）加呼叫端、不改判斷。
- L／I／D：沒有新型別或繼承；介面只有一個純函式。
- 精簡（PR-1／PR-2）：不新增旗標、不新增環境變數、不新增 Drive 呼叫；只新增一個 `refuse` 的選用參數（§2.6）；PR-3 才新增一個狀態檔（§4.2）；重用 `lease.gate` 已回的 remote、`store.update_base`、`store._outbox_session_md5`、既有 REFUSAL_WORDS／REFUSED／exit 映射。略過項：自動 fork、合併、覆寫旗標、索引比對（§4、§2.2）。
- 估計：PR-1 約 +25／−8 行；PR-2 約 +45 行；PR-3 約 +45 行；測試合計約 420 行（設計時的估計，未與實作比對）。

### 2.6 `refuse` 改讀 `_upload_batch` 的快照（REVIEW-880 中-2，核對屬實；**採**）

`_upload_batch` 先讀 `entries[ulid], documents[ulid]` 與 `sent_bases[ulid]`（`store.py:3528-3531`），但 `refuse` 之後用 `store._outbox_session_md5(paths.outbox / ulid)` 與 `store.update_base(paths.outbox / ulid)` **重讀磁碟**（managed 分支既有同樣的做法）。若兩者之間有 `stage` 換掉條目，判斷用的是新條目、上傳的卻是舊快照 `documents[ulid]`。managed 本來就帶這個競爭；unmanaged 繼承它會讓本單的保護多一個洞。做法：`publish.refuse(drive, paths, items, unpaired=frozenset(), *, snapshot=None)`，`snapshot` 為 `{ulid: (md5 of documents[ulid], sent_bases[ulid])}`；有給就用快照、沒給就讀磁碟（維持直接呼叫 `refuse` 的既有測試）。`store.py:3297`、`3381` 兩個呼叫點傳入快照；`3191`、`3246`（lease 孤兒）不需要。managed 同時受益（既有競爭一併修，行為只在競爭發生時不同）。契約 C-880-14。

**交出判斷用的 R（v4，REVIEW-880-3 中-3，核對屬實：`publish.refuse` 回 `{ulid: code}`，不含 `remote`；managed 的 `lease._look` 會另做 `_directed_look`，其 `session.md` md5 可能與傳入的 `listed` 不同，`lease.py:223-246`）**：`publish.refuse(..., snapshot=None, remotes=None)` 再加一個選用 out-dict `remotes: dict[str, str | None] | None`；有給時，對 `items` 的每個 ulid 在 `lease.gate` 回來之後（判斷之前）寫入 `remotes[ulid] = remote`（managed 或 unmanaged 都是**判斷實際用的那個值**）。不給就不寫、既有呼叫端與直接呼叫 `refuse` 的測試完全不受影響。停放寫列取 `remotes[ulid]`（§4.2）。這是 PR-2 的一個選用參數（連同 `snapshot`），PR-3 才用到它；放在 PR-2 是因為它與快照同一個函式簽名，一次改完。

## 3. 被捨棄的方案

| 方案 | 為什麼不 |
|---|---|
| 直接套 #800（M＝條目、I＝索引） | §2.2：sync 之後 I＝R，漏掉主要情境 |
| unmanaged 一律 `lease.base_check`（base 缺或 remote 缺→8） | 舊格式標記與「沒拉過」的條目會被新擋住，打破 `test_an_old_format_marker_…`、`test_an_update_over_a_session_never_pulled_…` 兩個既有契約，且背景上傳器沒有出路 |
| 先拿 lease 再發布 | 會翻掉 J-695-24（unmanaged 不用租約），D-800-1 已否決同類做法 |
| 傳前再查一次雲端（+1 呼叫）縮 TOCTOU | 本單要求不新增 Drive 呼叫；TOCTOU 列為限制（§8） |

## 4. 拒絕後條目怎麼收尾（選項與建議）

三個選項，**要 PM 決定（J-880-1）**：

| 選項 | 做法 | 利 | 弊 |
|---|---|---|---|
| **A（建議，本單做）**：保留 outbox＋exit 7 | 條目不動、不上傳、`REFUSED[ulid]="stale-base"`，之後每一輪都再拒絕 | 與 managed 同一條路（沒有新語意、沒有新介面）；本機編輯一個位元都不丟；最小做法 | **目前沒有現成指令讓人收掉這筆**（`agora` 沒有 outbox 的 rebase／丟棄指令；README 對 managed 的 `stale-base` 也只寫「要人處理」）。使用者要靠手動：自己把 `<state>/outbox/<ULID>/session.md` 複製出來，再刪該資料夾（**推論**，未實跑）。每個指令開頭的背景上傳器都會重試並再拒絕（log 重複，輪詢成本小，**未量測**） |
| B：自動 fork | 拒絕時把條目搬成新 ULID 的 session（`relation` 指回原 ULID），沿用既有 `_rescue_deleted`（`store.py:3835`，「雲端被別台刪掉→另存新 session」的先例） | 不會卡住、不丟編輯、不需人處理；有先例可重用 | 新增使用者看得到的語意（衝突就多一個 session）；`relation` 的值與 fork 的 ULID 沿用規則要定；MLP 孿生流程看到的 id 會變；需要 PMO／本人同意語意 |
| C：合併提示 | 拒絕訊息指出 `pull`＋重做的步驟 | 零風險 | 訊息文字是現有介面（C-8），要改 `REFUSAL_WORDS` 就是改介面；而且在沒有收尾指令之前，提示無處可導 |

**建議**：本單做 A（含 §4.2 的停止重試），因為它是唯一不改介面、也能立刻關掉「靜默蓋掉雲端版本」這種**資料遺失**的做法；卡住的代價是**可恢復的**（本機條目還在、雲端版本還在），而蓋掉是不可恢復的。同時**另開一單做 B**（重用 `_rescue_deleted`），排在 A 之後；在 B 落地前，A 的卡住是已知缺口，我認為可接受但請 PM 確認（這是需要你決定的第一件事）。**（PMO 條件）因為卡住會每個指令重起背景上傳器、重複耗列表呼叫（§4.1），PMO 裁定「停止重試」要在本單做，見 §4.2。**

### 4.1 被拒條目現在的重試行為（讀碼，REVIEW-880 低-3 核對）

- 單次 `background.run`：迴圈以 `waiting != seen` 控制（`background.py:212`、`231`），只有被拒條目時跑 1 輪就停；同批有合法條目被送走時最多 2 輪。被拒條目只 `entries.pop`＋`left.append`，**不擋同批其他條目**（`store.py:3299-3300`、`3383-3384`）。
- **但每個指令都會重起**：`sync(kick=True)`（`store.py:4836`）→ `kick_uploader`（`store.py:4579-4580`）只要 `waiting_ulids(paths)` 非空就 `background.start`；存檔路徑也無條件 `background.start`（`cli.py:353`、`2278`、`2543`、`3403`）。每輪每個被拒條目多 **2 次列表呼叫**（第一段存在檢查＋第二段再列一次），並且算進 `directed_batch(len(updates))`（`store.py:3136`）——卡住的條目一多，會把整批從 directed 擠到 2 次整庫列表。
- **可見度**：`outbox-errors.json` 刻意不放租約／stale 拒絕（`publish_results.py:190`）；但 `agora outbox status` **已經**從 `publish-results.jsonl` 最後一列的 `refused`＋code 顯示 `stage: lease-refused` 與 `last_error.kind: lease-conflict`（`outbox_status.py:35`、`128-129`、`198-201`）。所以審查報告「status 不會顯示 stale-base」**不屬實於 `status` 本身**（只對 `outbox-errors.json` 屬實）；本單不需要改 `status`。

### 4.2 停止重試（PMO 條件；PR-3）

**目標**：被 `stale-base` 拒絕、而且條目沒有變的 outbox 條目，背景上傳器與 `kick_uploader` 不再為它重起、不再為它多打列表；使用者有明確動作時才再試。

**標記（停放）**：新狀態檔 `<state>/outbox-parked.json`，內容 `{"v": 1, "parked": {"<ULID>": {"md5": "<hex32>", "base": "<hex32>", "remote": "<hex32>", "at": <epoch 秒>}}}`。**照 `outbox_errors` 的慣例做成同樣的葉模組 `outbox_parked.py`**（標準庫 only；鍵名 `"v"`、`MAX_BYTES = 1 << 20`、讀時 `v` 排除 `bool`、`at` 有限且在範圍內；寫時 `state.mkdir(parents=True, exist_ok=True)`＋`tempfile.mkstemp`＋`chmod 0o600`＋`os.replace`，即 `outbox_errors.py:43, 63-70` 的形狀，**不用** `store.write_atomic`——它不建父目錄也不設權限）。理由（為什麼不放進條目資料夾）：`stage` 以整個資料夾 swap，條目內的新檔要確認 `outbox_folders`、`_entry_for_batch`、`mark_update`、migrate 對陌生檔的處理；state 目錄的側檔有先例。

**寫入者只有 `upload_batch`**（呼叫它的路徑都持有 `upload.lock`，核對 `background.py:199, 218`、`cache.py:378-385`、`drain.py:71-72`；`upload_batch` 本身不取鎖，與 `outbox_errors` 同慣例）。**寫檔時機與資料來源（v4，REVIEW-880-3 中-2，核對屬實）**：`_upload_batch` 的 `entries.pop`（`store.py:3297-3300`、`3381-3384`）會在拒絕當下把條目從 `entries` 拿掉，且有多處早退（`3586`、`3598`、`3603`、`3615`、`3620`、`3628`；**`3628` `if not entries: return sorted(left)` 正是「全數被拒」的正常路徑**）與 `RemoteStop` 例外路徑（`3598`、`3615`、`3674`、`3784`）；所以不能在主路徑尾端寫，也不能用「不在回傳的 `left`」判斷移除（例外路徑沒有 `left`，會誤移除）。做法比照 `ResultRecorder`（`publish_results.py:189` 以明確終態事件決定、`store.py:3510` 的 `finally` 收尾）：
- `upload_batch` 建一個**本輪的收集物** `park`（與既有的 `rec` 同形，傳給 `_upload_batch`），欄位：`snapshot: {ulid: (md5, base)}`（在讀完條目、`sent_bases` 重讀與 `unpaired` 判斷**之後**、`_prepare_updates` **之前**一次建好：`md5 = entries[ulid][0]`〔已是 `documents[ulid]` 的 md5，`store.py:3940-3943`〕、`base = sent_bases[ulid]`）、`remotes: {ulid: R}`（§2.6 的 out-dict）、`refused_now: {ulid: code}`（`_prepare_updates` 的四個 `publish.refuse` 呼叫點本來就在迴圈裡處理回傳值〔`entries.pop`／`left.append`〕，同一處補一行記錄；**本輪**才算，不用行程全域的 `publish.REFUSED`，它可能帶著前一輪的碼）、`started_with`。
- **在 `upload_batch` 的 `finally`**（`rec.flush()` 旁；例外與早退路徑都會跑到）呼叫 `outbox_parked` 的更新函式，**寫檔只依這些明確事件，不依 `left`**：
  - **寫入／更新**：`refused_now[ulid] == "stale-base"`，且 `snapshot[ulid]` 的 `base` 不是 `None`，且 `snapshot` 的 `md5`、`snapshot` 的 `base`、`remotes[ulid]` **三者都是合法 32 位小寫 hex `str`**（`store._HEX32`）→ 寫列（`at = int(store.now())`）。**任一不合法就不寫該列、條目維持今天的重試**（REVIEW-880-3 中-1，核對屬實：managed 遇缺 hash 時 `remote == ""`，`lease.base_check("<hex>", "")` 回 `stale-base`〔`lease.py:279-285`〕，若寫進去，`parked_ulids` 的「任何一列格式不合→整檔當空」會**毒化檔內所有其他停放列**；所以非法列在寫入端就擋掉，讀端的整檔 fail-open 只是第二道防線）。
  - **移除（高-2 的窄條件，v4 改用明確事件）**：只移除下列列，**其餘原封保留**：(1) `ulid` 在 `started_with` 內，且 `rec` 記錄它本輪的終態是 `sent`／`quarantined`／`rescued`（`publish_results.py:189` 同一個集合；PR-3 在 `ResultRecorder` 加一個唯讀存取 `terminal()` 回這個集合，不重寫判斷），或 `refused_now[ulid]` 是別的碼（`occupied`／`lost`／`unverified`）；(2) 孤兒列：`ulid` 在 `outbox_folders(paths)` 找不到（`outbox/<ULID>`、`.done-`、`.old-`、`.tmp-` 都沒有）。**不在 `started_with` 內（被 `exclude` 減去）、本輪暫時失敗（離線、列表失敗、`empty`、deadline）、以及 `RemoteStop` 例外中途結束而沒有終態事件的，列一律保留。**
  - **不產生空檔（REVIEW-880-3 低-3）**：算出的新內容與舊內容相同就不寫；檔缺且新內容無列也不寫（比照 `publish_results.py:196` 的 `keep != old or status == "invalid"`；壞檔 `invalid` 則重寫成有效內容）。
- **寫入失敗**：`OSError`／`ValueError`（`outbox_parked.read/write` 與 `outbox_folders` 已知的失敗型態；其他意外例外不吞，照 `store._flush_parked` 已合版本）不中斷發佈（側檔，與 `publish_results._flush_errors` 同）；`store.warn` 只警告一次（行程內旗標）。後果＝這一輪沒停放／沒移除，退回今天的行為，不丟資料。

**判停放**（唯讀、不加鎖）：`store.parked_ulids(paths) -> set[str]`。檔缺、壞、`v` 不符、超過 `MAX_BYTES`、任何一列格式不合 → 整檔當空（fail-open＝今天行為；寫入端已先擋非法列，§上）。一列要算「停放」，必須**同時**滿足：(a) `md5`、`remote` 是 32 位小寫 hex `str`，`base` 是 32 位小寫 hex `str`（**不接受 `None`**；這樣 `None == None` 不可能誤判，REVIEW-880-2 中-3）；(b) `outbox/<ULID>/` 存在，`store._outbox_session_md5` 讀得到（不是 `None`）且等於 `md5`；(c) `store.update_base` 等於 `base`。**所以條目只要被重新 `stage`（內容 md5 變、或 base 變）就自動解除**；新條目被再試一次，仍 stale 就以新快照重新停放（base 會繼承，C-880-11）。**邊界（寫明）**：條目改了又**改回**同一個 md5＋base，仍算停放（雲端未回到 base 時答案本來就是 `stale-base`）；要重試靠前景 `push`（§8-10）。

**結束訊息（REVIEW-880-3 低-1；決定：改印含停放的數字）**：`background.py` 的兩處「剩下 N 筆」（限流訊息與結束訊息；現行約 138、248 行）目前用 `_waiting(paths)`；停放條目預設被排除後，只剩停放條目時會印「剩下 0 筆」而條目其實還在 outbox。改為 `len(_waiting(paths, include_parked=True))`（只是記錄文字，沒有停放條目時數字與今天相同，既有測試不受影響；`upload.log` 的格式不變）。理由：不誠實的 0 比多傳一個參數的成本大。

**誰跳過（高-1 修正：改成明確參數，不是隱含）**：`background.run(paths, *, notices=False, deadline=None, lock=None, include_parked=False)` 新增 `include_parked`，`background._waiting(paths, include_parked=False)` 同。預設（偵測 uploader、`kick_uploader`、`background.start`）跳過停放；**`drain.run`（`push session --all`，`drain.py:72`）傳 `include_parked=True`**，`run` 內的迴圈條件、`seen` 比對、`push_outbox` 都用「含停放」的集合，且不傳 `selected`。**通則（v6，PR-3 實作與審查的回饋；v4／v5 曾寫「只有這三處」，實證漏了 `cli._periodic_write`）**：凡是判斷「背景上傳器有沒有事可做」的地方都排除停放；凡是判斷「本機有沒有還沒確認上雲端的東西」的地方都**不**排除（`waiting_ulids` 及其呼叫點：sync guard、提醒文字、`cache` 的「正在刪除」判斷、`search` 的標記、`cli` 採用既有條目等）。已實作的第一類呼叫點（`kick_uploader`、`background._waiting`／`run`、`cli._periodic_write`）：

1. `store.kick_uploader`：條件改成 `(waiting_ulids(paths) - parked_ulids(paths)) or queued_for_trash(paths)`。
2. `background._waiting(paths, include_parked=False)`：不含停放時減去 `parked_ulids`，所以只剩停放條目時 `run` 不跑任何一輪、**零 Drive 呼叫**。`background.start` 的 inline 判斷 `FINISHED／FAILED` 用預設值（見 §8-9 的邊界）。
3. `background.run`：`include_parked=False` 時 `store.push_outbox(drive, paths, notices=notices, exclude=parked_ulids(paths))`，**`selected` 維持 `None`**；`True` 時 `exclude` 也是 `None`（全部重新評估）。**v5 更正（PR-3 實作時發現，PM 採納）**：v4 寫成 `selected=waiting_ulids − parked_ulids`，但 `selected` 的語意是「使用者點名的 id」，`outbox_ulids` 會對它套 `_ULID_NAME.fullmatch`（`store.py:1753`），非 `None` 時名稱不合的資料夾（例如既有 `test_cli.py::test_broken_local_files_do_not_brick_commands` 的壞名資料夾）不再被 `upload_batch` 看到、也就不再隔離到 `outbox/.bad`。改用獨立的 `exclude`：`push_outbox`／`upload_batch`／`_upload_batch` 各加 keyword-only 選用參數 `exclude: set[str] | frozenset[str] | None = None`，語意只有一句：`started_with = sorted(outbox_ulids(paths, selected) - (exclude or set()))`（`store.py:3524` 一行）；不動 `outbox_ulids`（純查詢），`exclude` 是減法、不做 `_ULID_NAME` 檢查、不影響壞名隔離、`.old-` 還原、`.done-`。`cache.push` 不傳 `exclude`。預設 `None`，既有呼叫端與測試不受影響（相容性擴充，不是 CLI 介面變更）。
4. `cli._periodic_write`（`cli.py` 約 2274）：「沒有新內容」時的上傳器存活檢查改為 `(store.outbox_ulids(paths) - store.parked_ulids(paths)) and not store.uploader_is_running(paths)`——停放條目背景上傳器不會再碰，不該被當成「上傳器該在跑卻沒在跑」的失敗（PR-3 審查 H-3 發現）。

**已知限制（v6，PR-3 審查 中-1，決定改文件不改程式）**：`cli.py` 約 3402 行（`outbox_count`）與 `_wait_target_settled`（約 2539／2551 行）目前**沒有**排除停放條目，屬於第一類呼叫點卻未套用通則。後果：只剩停放條目時，`delete` 或結束寫回會多啟動一次背景上傳器、多等約 2 秒；該次 `_waiting` 為空、**零 Drive 呼叫、不掉資料**。因代價小而且再動 cli 會擴大 PR-3 已合的範圍，列為已知限制，不在本單處理；若日後要補，套同一個通則（`outbox_ulids − parked_ulids`）即可。

**實作備註（PR-3）**：為相容既有測試對 `background._waiting` 與 `upload_batch` 的 monkeypatch／spy，預設路徑保持原呼叫形狀（`_waiting(paths)` 單參數；沒有停放時不傳 `exclude`）；`background._waiting` 因此拆成 `_waiting`（薄轉呼）與 `_waiting_versions(paths, include_parked)`，進度與結束訊息直接用後者（含停放的數字）。

**不跳過（明確重送；早期版本對 `cache.push` 的敘述有誤，已更正，REVIEW-880-2 高-1）**：
- `agora push session --all`：經 `drain.run`→`background.run(include_parked=True)`，重新評估所有條目；仍 stale → `REFUSED` 有碼 → `_lease_exit` 給 **exit 7**＋marker＋JSON（`cli.py:3694-3711`；README `:216` 的契約）；若本來不傳 `include_parked`，`run` 會零呼叫、`unsent` 仍非空，`exit_after` 回 **exit 3**，違反 README——這就是本參數存在的原因。
- `agora push session <id>…`（`cache.push`）：呼叫 `store.push_outbox(drive, paths, selected=selected)`（`cache.py:382`，**有**傳 `selected`，早期版本寫成「不傳 selected」是錯的）；`selected` 是**使用者點名的 id**，`upload_batch` 不過濾停放，所以**點名到的停放條目會重新評估**，沒點名的（例如 A 停放、`push session B`）原封不動，列也保留（高-2）。
- 兩者重新評估之後：仍 stale → 列更新（`at` 更新）；雲端已回到 base → 送出、列移除。

**刻意不改**：`waiting_ulids`（sync 的 guard、`cache.py` 的「正在刪除」判斷、`tui`、提醒文字「outbox 還有 N 筆沒上傳成功」都照舊算上被停放的條目——它們**確實**還沒上雲端，保持誠實，也保住 sync 不覆蓋本機編輯）；`agora outbox status` 的輸出（欄位與值不變：條目 `stage: lease-refused` 來自 `publish-results.jsonl` 最後一列，停止重試之後那一列不會再被新列蓋掉，反而更穩定）；`publish-results.jsonl`／`upload.log` 格式。**不是介面變更，不需先回 PMO。**

**只停放 `stale-base`**：`occupied`／`lost`／`unverified` 是「租約會釋放／網路會好」的暫時狀態，仍照今天每輪重試。

**managed**：managed 的 `stale-base` 目前同樣每指令重試；停放對它**同樣生效**，受益相同（條目不變時，雲端不動就永遠同一個答案）。行為差別只有「`stale-base` 之後不再自動重試」；租約類（`occupied`／`lost`）不受影響。既有 managed 測試若斷言「被拒後下一輪又試」會紅，PR-3 要逐一核對並隨本單修訂（列在 PR-3 完成判準）。

**不用 TTL**：不定時解除；解除只靠條目變更或明確重送。理由：stale-base 來自一份有效的雲端 md5，自動再試不可能得到不同答案，除非條目或雲端變了，而雲端變回 base 這種情形使用者重送即可。（未驗證的假設：沒有人期待雲端自己回到 base。）

## 5. 對外介面影響

| 項目 | 影響 |
|---|---|
| exit 碼 | 無新碼。**哪些入口當場 exit 7、哪些只記錄**（REVIEW-880 中-4，核對 `cli.py:353`、`373-374`、`1077`、`3521`）：**前景當場 exit 7**＝`agora push session <id>`、`push session --all`、`cache.push`（先送 outbox）與 `AGORA_UPLOAD=inline`；**只在背景記錄、前景 exit 0**＝預設（脫離）模式下的 `continue`、`import --session`、`edit`（`cli.py:3521`，`upload=False`，之後由背景送）、re-`import`（`cli.py:1077`，`_save(update=True)`）——父行程的 `publish.REFUSED` 是空的，拒絕只寫進 `upload.log` 與 `publish-results.jsonl`，`agora outbox status` 顯示 `lease-refused`。`unpaired` 時既有 exit 8（同樣只在前景入口當場可見） |
| marker／JSON | 不變（`agora-lease-conflict agora:<ULID>` 加 `{"id":…,"code":"stale-base"}`；沿用 `cli._lease_exit`） |
| 訊息文字 | 不變（沿用 `REFUSAL_WORDS["stale-base"]`） |
| 旗標／環境變數 | 無 |
| 行為變更（**知會 PMO，不是改介面**） | 這幾個入口對 unmanaged 原本**靜默覆蓋**，現在 exit 7。MLP sidecar 把 7 映射為 `refused／lease_conflict`（#800 §3.8；`retryable` 未驗）。`continue`／`edit`／`import` 在預設模式前景**仍是 exit 0**（只在 `AGORA_UPLOAD=inline` 與 `push` 才當場 exit 7；測試與 MLP 用 inline 或 `push` 時會看到），所以風險主要是「編輯默默沒上雲端」而非「指令突然失敗」；`agora outbox status` 看得到。要請 PMO 轉告 MLP PM |
| README | `README.md:248`（主 exit 碼表第 7 列「寫入／unmanaged mirror push 所依據…」）加「／outbox 更新條目」；`README.md:216` 是 `push session --all` 的碼表，不用改碼意義 |
| 主 spec | `openspec/specs/session-sync/spec.md`：新增 Requirement／Scenario「unmanaged 的 outbox 更新 base 過期 → exit 7、雲端不動、條目留在 outbox」，與備註段加 §8 的限制；不在本單改（PM 收尾） |
| `agora outbox status`、`publish-results.jsonl`、`upload.log`、`outbox-errors.json` | **不改**（§4.2）。新增的只有內部狀態檔 `<state>/outbox-parked.json`（不是 CLI 介面；`outbox-errors.json` 是先例）；README 的狀態目錄表（約 368 行）補一列 |
| J-695-24 | 修訂：「unmanaged 的 mirror push of an edited mirror」維持；「an update with a stale base on an unmanaged session」改為被拒；**連帶修訂** `test_lease_publish_695.py:689`（unmanaged `unpaired`，J-24）。PR 說明貼原文與新文 |

## 6. 契約（C-880-n）與可轉紅測試

測試夾具：沿用 `tests/unit/test_unmanaged_same_as_main_695.py` 的 `world`／`machine`／`_new`／`_edit`（假 rclone、兩台機器）。新測試檔 `tests/unit/test_outbox_stale_base_880.py`，第一行照慣例 `import _guard`。「轉紅」＝把該處改壞後，指定測試要失敗。

| 編號 | 契約（輸入→輸出） | 轉紅方式與測試 |
|---|---|---|
| C-880-1 | **重現**：unmanaged；A 拉到 V1、B 發布 V2'、A `stage` base＝V1 的更新（`update=True, kind="continue"`），`upload_batch(A)` → 回傳 `[ulid]`（留在 outbox）、`publish.REFUSED[ulid]=="stale-base"`、**雲端 `session.md` 仍是 V2'（不是第三版）**、條目資料夾與 `session.md` 位元組不變 | 把 `publish.refuse` 的 unmanaged 分支拿掉 → `test_stale_base_unmanaged_is_refused_and_cloud_keeps_v2prime` 紅（雲端變 A 的第三版）。分兩個參數：`DIRECTED_BATCH_MAX` 預設（directed，`store.py:3297` 的呼叫點）與 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)`（整庫列表，`store.py:3381` 的呼叫點）；`3191`／`3246` 只對 lease 孤兒，unmanaged 到不了 |
| C-880-2 | base＝R（A 拉到 V1、雲端仍是 V1、A 編輯）→ 照常上傳，雲端＝A 的版本、`REFUSED` 空、`left==[]` | 把 `version_verdict` 的 `recorded == remote` 比對寫反 → `test_current_base_publishes` 紅 |
| C-880-3 | 雲端 md5＝條目 md5（上一輪崩潰時已複製）、base≠R → 放行 | 拿掉 `local == remote` 那一支 → `test_remote_equals_entry_md5_passes` 紅 |
| C-880-4 | 舊格式標記（base＝None）、或這台沒拉過（base＝None）的 unmanaged 更新 → 放行（維持今天）；既有的 `test_an_old_format_marker_on_an_unmanaged_session_publishes`、`test_an_update_over_a_session_never_pulled_publishes_as_on_main` **不改且保持綠** | 把 `recorded is None` 當 unverified 或 stale → 這兩個既有測試紅 |
| C-880-5 | 雲端的 `session.md` md5 不是合法 32 位小寫 hex → 放行（維持今天），不 exit 7／8。三個參數：`remote` 為 `None`（列表沒有該 key）、`""`（缺 hash）、`"zz"*16` 之類非 hex／大寫 hex；每個都搭配 base≠該值（若被當有效值比對會得 `stale-base`） | 把 `refuse` 的有效性判斷改成只檢查 `is None` → 參數 `""` 與非 hex 兩格紅（`""` 會得 `stale-base`）；對無效值回 `unverified` → 三格都紅。測試 `test_unusable_remote_md5_still_publishes[none,empty,nonhex]` |
| C-880-6 | unmanaged、`unpaired` 含該 id → `REFUSED[ulid]=="unverified"`、條目留著、雲端不動；同條目下一輪（不 unpaired、base＝R）→ 上傳。**取代** `test_lease_publish_695.py:689` 的舊期望（該測試隨 PR-2 改名為 `test_an_unmanaged_entry_that_changes_while_it_is_read_is_unverified_then_publishes`，沿用 `_swap_marker_during_read`） | 拿掉 unmanaged 的 unpaired 分支 → 改寫後的該測試紅（會直接上傳） |
| C-880-7 | **共用**：`version_verdict` 真值表 `(local, remote, recorded)`：`(x,x,*)`→None；`(x,r,r)`→None；`(x,r,y)`→`stale-base`；`(x,r,None)`→`stale-base`。`refuse_mirror` 與 `refuse` 都呼叫它（以 spy 計次：一次 mirror push 被拒＋一次 outbox 被拒，`version_verdict` 各被呼叫一次） | 在 `refuse` 裡自己寫比對（複製一套）→ spy 測試 `test_both_paths_use_version_verdict` 紅；改壞真值表一格 → `test_version_verdict_table` 紅；#800 的 `test_push_stale_mirror_800.py`、`test_push_snapshot_800.py` **不改且保持綠** |
| C-880-8 | 三個入口都被擋：(a) `continue` 路徑（`stage(kind="continue")`＋`upload_batch`）、(b) `import --session` 寫回（`kind` 為 import 的 update，#826，沿用 `test_import_session_826.py` 的夾具）、(c) 背景上傳器（`agora.background` 的一輪）→ 都是 C-880-1 的結果 | 在 `store.upload_batch` 前加一條「不經 refuse 的捷徑」→ 對應入口的測試紅；測試名 `test_entrypoint_{continue,import_session,background}_is_refused` |
| C-880-9 | CLI：前景 `agora push session`（outbox 先送）遇 C-880-1 → exit 7；stderr 含 `agora-lease-conflict agora:<ULID>`，緊接獨立一行 JSON `{"id": "agora:<ULID>", "code": "stale-base"}`（只要求 marker 與 JSON 依序、同 ID，沿用 #800 §3.1） | 把 `REFUSED` 寫成別的 code 或不寫 → `test_cli_exit7_marker_and_json_for_outbox_stale_base` 紅 |
| C-880-10 | managed 行為不變：既有 `test_lease_publish_695.py`（**唯一例外：第 689 行那一個是 unmanaged 的測試，依 C-880-6 修訂**）、`test_lease_base_695.py`、`test_lease_exit_695.py` 不改且保持綠；managed＋base 缺 → 仍 exit 8 | 讓 unmanaged 的 `None→放行` 規則漏到 managed → `test_lease_base_695.py` 紅 |
| C-880-11 | **不洗白**：被拒的條目之後再 `stage`（另一次 `continue`）→ 新條目**繼承舊 base**：直接斷言 `store.update_base(new_folder) == base_v1`（A 拉到 V1 時 `update_base` 讀出的值）；再 `upload_batch` 仍被拒、雲端仍是 V2'。**第二個情境**（讓突變可穩定轉紅，REVIEW-880 中-1，核對屬實：第一次 `remember` 後 mirror 是 A 的草稿，不是 V2'）：stage 前**手動把 `mirror/<ULID>/session.md` 寫成 V2' 的位元組**（模擬 sync 後的 mirror），再 `stage` → `update_base` 仍＝`base_v1`（因為 `stage_base` 先看未發布條目） | 讓 `stage_base` 改成「一律讀當下 mirror md5」→ 第一個情境的 `update_base == base_v1` 斷言紅（它會是草稿 md5）、第二個情境斷言紅（它會是 V2' md5）；`test_restage_inherits_the_unpublished_base[plain,mirror_synced_to_v2prime]` |
| C-880-12 | Drive 呼叫數不新增：C-880-2 的合法情形，假 rclone 的呼叫計數（`lsjson`、`upload/copy`）與改動前相同；數字在 PR-2 內量出來寫死在測試裡（本設計**沒有量到基準**） | 在 unmanaged 分支內加一次 `drive.list_one` → `test_no_extra_drive_calls_for_current_base` 紅 |
| C-880-13 | 拒絕不動別的狀態：C-880-1 之後 mirror、索引、`<state>/push-rejected/`、`lease-seen/` 的內容與改動前相同（不備份、不寫 seen mark） | 讓 unmanaged 分支呼叫 `mark_seen` 或寫索引 → `test_refusal_touches_nothing_else` 紅 |

| C-880-14 | **判斷用快照（§2.6，PR-2）**：條目被 `_upload_batch` 讀完（**包含 `sent_bases[ulid]` 的重讀與 `unpaired` 判斷之後**）、`_prepare_updates`／`publish.refuse` 之前，另一行程 `stage` 換掉條目（base 改成 R、md5 不同）→ 判斷仍用先讀的快照（base＝V1）→ 被拒（`stale-base`）、雲端仍是 V2'。**注入點（REVIEW-880-2 高-3，核對屬實：`store.py:3528-3534` 若在 `_entry_for_batch` 後立刻 stage，第 3531 行重讀會讀到 R≠`base_before` 而進 `unpaired`，結果是 `unverified`、突變不紅）**：`monkeypatch` 包住 `store._prepare_updates`（`store.py:3109`、呼叫在 `3557`），在呼叫原函式**之前**執行 `stage(..., base=<R>)` | 讓 `refuse` 忽略 `snapshot` 改讀磁碟 → `test_refuse_judges_the_snapshot_not_the_disk` 紅（會判新條目放行、上傳舊快照、雲端被蓋）；測試先斷言**未**命中 `unpaired`（`REFUSED[ulid] == "stale-base"` 而非 `unverified`）。managed 同形一個參數 |
| C-880-15 | **停放（PR-3）**：unmanaged 或 managed 的條目被 `stale-base` 拒絕後，`<state>/outbox-parked.json` 有該 ULID 的列，**列的 `md5`／`base` 等於本輪快照**（測試：包住 `_prepare_updates` 在 `refuse` 之後、寫檔之前換掉條目，列仍是舊快照的 md5，`parked_ulids` 不含該 ULID——REVIEW-880-2 中-1）；`occupied`／`lost`／`unverified` 拒絕**不**寫列；檔案權限 `0o600` | 讓寫列重讀磁碟 → 並行 stage 那格紅；對所有碼都寫列 → `test_only_stale_base_is_parked` 紅；改成 `0o644` → `test_parked_file_is_0600` 紅。**另一格（REVIEW-880-3 低-2：經 `upload_batch` 時 `state` 一定已存在，拔掉 `mkdir` 不會轉紅）**：直接呼叫 `outbox_parked.write(tmp_path / "missing", rows)`，斷言父目錄被建出、檔案 `0o600`；拿掉 `mkdir` → `test_parked_write_creates_state_dir` 紅 |
| C-880-16 | **只剩停放條目時不重起、不打 Drive**：`kick_uploader(paths)` 回 `None` 且 `background.start` 沒被呼叫（spy）；`background.run(paths)` 的假 rclone 呼叫數（`lsjson`、`upload/copy`）**全為 0** | 把 `kick_uploader` 的過濾拿掉 → `test_kick_uploader_skips_parked_only` 紅；把 `background._waiting` 的過濾拿掉 → `test_run_with_only_parked_makes_no_drive_calls` 紅 |
| C-880-17 | **混合**：同一輪有停放的 A 與合法新條目 B：B 被送出；**A 沒有被列表／存在檢查**（假 rclone 的 lsjson 路徑不含 A；`upload_batch` 的 `exclude` 含 A 且 `selected is None`；v5 由「`selected` 不含 A」更正）；**送出 B 之後 A 的列仍在、`parked_ulids=={A}`**（REVIEW-880-2 高-2）。另一格：前景 `cache.push([B])` 同樣不動 A 的列 | 拿掉 `background.run` 傳的 `exclude`（或拿掉 `started_with` 的減法）→ `test_run_does_not_look_at_parked_when_sending_others` 紅；GC 寫成「本輪沒再被拒就移除」→ `test_sending_b_keeps_a_parked`（含 `cache.push([B])` 格）紅 |
| C-880-18 | **條目變了就解除**：停放後 `stage` 同 ULID 的新版本（md5 變）→ `parked_ulids` 為空、`kick_uploader` 重起；再被拒則以**新 md5** 重新停放。僅 base 變（md5 同）也解除 | 只用 ULID 當 key（不比 md5／base）→ `test_restaged_entry_is_retried_and_reparked[md5,base]` 紅 |
| C-880-19 | **明確重送會重新評估**：(a) 前景 `agora push session <A>`（`cache.push`，`selected={A}`）；(b) **`agora push session --all`**（`drain.run`→`background.run(include_parked=True)`，REVIEW-880-2 高-1）。仍 stale → (a)(b) 都 **exit 7**＋marker＋JSON、列保留且 `at` 更新（測試以 `monkeypatch` 推進 `AGORA_NOW`／`store.now`，兩次 `push` 相隔至少 1 秒，斷言 `at` 變大，REVIEW-880-2 低-2）；雲端被改回 base（`FAKE_REMOTE` 還原）→ 送出、列被清、`parked_ulids` 為空；(c) `push session <B>`（沒點名 A）不動 A | `background.run` 無條件過濾停放（忽略 `include_parked`）→ `test_push_all_reevaluates_parked_entry` 紅（會 exit 3、無 marker）；讓 `cache.push` 套過濾 → (a) 紅 |
| C-880-20 | **fail-open 與型別**：`outbox-parked.json` 缺、空、非 JSON、`v` 不符、`v` 是 `True`、超過 `MAX_BYTES`、列欄位型別錯（`md5`／`base`／`remote` 非 hex 或為 `null`、`at` 是 `bool`／NaN／負數）→ `parked_ulids` 回空集合、不拋例外；**特別是列 `{"md5": null, "base": null}` 搭配 `session.md` 讀不到（`_outbox_session_md5` 回 `None`）不得被判為停放**（`None == None`，REVIEW-880-2 中-3）；`write` 遇 `OSError`（例如 `state` 是檔案）→ 發佈不中斷、只警告一次 | `parked_ulids` 對壞檔拋例外、或不檢查 `v` 的 bool → 對應格紅；把 `None` 當合法 base → `test_none_row_is_never_parked` 紅；寫失敗上拋 → `test_parked_write_failure_is_one_warning` 紅 |
| C-880-21 | **不改既有輸出與保護**：停放條目仍在 `store.waiting_ulids`；`sync` 仍略過它（不覆蓋 mirror，guard）；`sync` 的提醒仍算它；`agora outbox status --json` 對該條目是 `stage: "lease-refused"`、`last_error.kind: "lease-conflict"`，**欄位集合與停放前完全相同**（golden：以停放前後兩次 `status --json` 逐欄比較） | 把過濾加到 `waiting_ulids` → `test_waiting_ulids_still_counts_parked` 與 sync guard 測試紅；在 status 加新欄位 → golden 測試紅 |
| C-880-22 | **GC（窄，明確事件）**：(1) 停放條目本輪被送出／隔離／救援（`rec` 終態）或被別的碼拒絕，**且在 `started_with` 內**，列被移除；(2) `outbox_folders` 找不到的孤兒列被移除；(3) **不在 `started_with` 內（被 `exclude` 減去）、只因暫時失敗（離線、列表失敗、`empty`、deadline）留在 `left` 的列保留**；(4) **例外路徑**：`upload_batch` 中途丟出 `RemoteStop`（`DeadlineExceeded`／`RateLimited`，用假 rclone 讓第二次呼叫逾時）→ `finally` 仍執行，**已停放且本輪無終態事件的列保留**，本輪稍早已確定的 `stale-base` 仍寫入；(5) **全數被拒的早退路徑**（`store.py:3628`）也會寫檔（單一條目 stale-base、`entries` 因而為空，列仍被寫出）| 把移除條件寫成「不在回傳的 `left`」→ (4) 與 (3) 紅（`test_parked_rows_survive_skipped_transient_and_remotestop`）；只在主路徑尾端寫檔 → (5) 紅（`test_all_refused_round_still_parks`）；不做孤兒 GC → (2) 紅 |
| C-880-23 | **`refuse` 交出判斷用的 R（PR-2，§2.6）**：`publish.refuse(..., remotes={})` 之後，`remotes[ulid]` 等於判斷實際用的 remote：unmanaged＝`listed["session.md"]`；managed 且 `lease._look` 另做了 `_directed_look` 時＝那次查到的值（測試讓傳入的 `listed` 與定向查詢的 md5 不同，斷言取到後者）；不給 `remotes` 時所有既有呼叫與測試行為不變 | 讓 `refuse` 一律寫 `listed.get("session.md")` → managed 那格紅（`test_refuse_remotes_out_dict_is_the_value_used`）；漏掉 managed → 同測試紅 |
| C-880-24 | **非法列不寫、不毒化（REVIEW-880-3 中-1）**：(a) managed 條目、雲端 `session.md` 缺 hash（`remote == ""`）、base 為合法 hex → `lease.base_check` 回 `stale-base`，**不寫列**、條目維持每指令重試；(b) 檔內已有停放列 A 時發生 (a)，A 的列**仍在、`parked_ulids` 仍含 A**；(c) `snapshot` 的 `md5` 或 `base` 非 hex／`None` → 不寫 | 不在寫入端驗 hex → (b) 紅（整檔被讀端判無效，A 失效）；`remote` 不驗 → (a) 紅（`test_illegal_row_is_not_written_and_does_not_poison`） |
| C-880-25 | **不產生空檔、結束訊息誠實（REVIEW-880-3 低-1／低-3）**：檔缺且本輪無任何停放列需寫 → 不建 `outbox-parked.json`；新舊內容相同 → 不重寫（mtime 不變）；只剩停放條目時 `background.run` 的結束訊息是「剩下 1 筆」而不是「剩下 0 筆」 | 無條件寫檔 → `test_no_empty_parked_file` 紅；結束訊息改回預設 `_waiting` → `test_end_message_counts_parked` 紅 |
| C-880-26 | **停放與壞名資料夾並存（v5，PR-3）**：outbox 有停放的 A 與名稱不合 `_ULID_NAME` 的壞資料夾（如 `01K6BADYAML000000000000000`）時，`background.run`（`include_parked=False`）仍把壞資料夾隔離到 `outbox/.bad/`，A 仍不被列表；`include_parked=False` 且無停放條目時行為與 PR-3 之前逐位元相同（既有 `test_cli.py::test_broken_local_files_do_not_brick_commands` 保持綠） | 改回 `selected=waiting−parked` → 本測試與 test_cli 那條同時紅；`exclude` 對壞名也生效（誤把 `outbox_ulids` 加了過濾）→ 本測試紅（`test_parked_and_broken_name_coexist`） |

審查隊員的對照表就用 C-880-1…26。

## 7. PR 切分

| PR | 內容 | 完成判準 |
|---|---|---|
| PR-1 | 純重構：抽出 `publish.version_verdict`，`refuse_mirror` 改呼叫它；新增 C-880-7 的真值表測試與 spy 測試的 mirror 側 | #800 兩個測試檔、`test_unmanaged_same_as_main_695.py`、`test_lease_*_695.py` **未改一行且全綠**；無行為變更；`uv run pytest` 全綠 |
| PR-2 | `publish.refuse` 的 unmanaged 分支（含 `remote` hex 有效性、快照參數 §2.6）；C-880-1～6、8～14 的測試；**修訂兩個既有測試**：`test_unmanaged_same_as_main_695.py::test_a_stale_base_on_an_unmanaged_session_overwrites_as_on_main`（改成相反期望並改名）與 `test_lease_publish_695.py:689`（C-880-6）——都是 J-695-24 的條文；改 `store.py:3293-3294`、`3377-3378`、`2186` 註解與 `publish.py` 模組 docstring 的 J-695-24 文字；README `:248`；spec 新增與備註（PM 收尾可另做） | 每條 C-880 都有對應測試名稱；C-880-1、5、14 在拿掉對應程式時確實轉紅（PR 內貼一次 mutation 結果）；Drive 呼叫數基準量出並寫死（C-880-12）；`uv run pytest` 全綠；PR 說明貼 J-695-24 原文與新文；**既有測試若假設「舊 base 的更新照蓋」，改 setup（讓 base＝當前雲端 md5 或標 base 未知）、不改斷言；實作前先對全套 grep，完成前跑一次大組（不只相關檔）——PR-2 當時漏列 5 條、PR-3 漏列 5 條既有測試（PR-2 的 fddc89ff、PR-3 的 spy／monkeypatch 相容），設計階段只能靠讀碼盤點，漏的由全套測試暴露**。**PR-2 單獨合併時，被拒條目仍會每指令重試（§4.1）；PM 若要 PR-2 先上線，需接受這段，或直接 PR-2、PR-3 連續合併** |
| PR-3 | 停止重試（§4.2；**可獨立於 PR-1／2 之外另開單，見 §11.2**）：新葉模組 `outbox_parked.py`（`read`／`write`，比照 `outbox_errors.py`）、`store.parked_ulids`、`upload_batch` 的停放寫入與窄 GC、`kick_uploader`／`background._waiting`／`background.run(include_parked=)` 的過濾、`drain.run` 傳 `include_parked=True`；README 狀態目錄表補一列；C-880-15～25 的測試 | C-880-15～25 各有測試名稱且各自轉紅過一次（PR 內貼 mutation 結果）；`agora outbox status --json` golden 不變（C-880-21）；`push session --all` 對停放條目仍 exit 7（C-880-19(b)）；既有 `test_background*`、`test_outbox_status*`、`test_push_all_874.py` 與 managed 的 `test_lease_*_695.py` 全綠。**既有 managed 測試核對（REVIEW-880-2 低-3 的 grep 結果，供實作者複核）**：`test_lease_publish_695.py:142-153, 169-176` 的第二次 `_publish` 都在重新 `stage` 之後；`test_import_session_826.py:722-732` 第一次是 `unverified`（不停放）；`test_claude_fingerprint_779.py:128-151`、`test_lease_exit_695.py:142-161`、`test_push_all_874.py:255-335` 沒有「不改條目再背景重試」的斷言——grep 未見會因停放而紅的既有測試（實作者仍要全跑）；PR 說明列出「managed 的 stale-base 也停止自動重試」 |

## 8. 已知限制（誠實列出仍不保護的）

1. **base 是「stage 當下 mirror 的 md5」，不是「這次編輯讀過的內容」**：`continue` 等是從 agent 的 session 內容 stage 的。若本機 sync 已把 mirror 更新到 V2'、之後才 stage，base＝V2'＝R，會放行，**即使這次編輯的內容根本沒包含 V2'**。本單只保護「mirror 上次 sync → 發布」之間的窗口。要解需要記錄編輯實際依據的版本，屬另一個設計。
2. **base 未知放行**（舊格式標記、這台沒拉過）與 **雲端 md5 未知放行**：維持今天，仍會蓋掉。
3. **TOCTOU**：最後一次列表到複製之間別台發布，雲端沒有 CAS（同 #800 §3.5-2）。
4. **mirror 被手動編輯後又走 outbox 更新**：base＝被編輯過的 md5≠R → 會被**誤拒**（偏保守）。這在實務上少見（手動編輯 mirror 的流程是 `push session`，走 #800 的索引比對，不是 outbox），但存在。
5. **被拒條目沒有現成的收尾指令**（§4 A 案的代價）；停止重試（§4.2）起背景上傳器**不再**自動重試（§4.2），只有重新 stage 或前景 `push` 才再試；被停放期間，使用者只能從 `agora outbox status`（`lease-refused`）看到它。
6. unmanaged 的 `unpaired` 現在會被 `unverified` 擋一輪（偏保守，下一輪重試；**不停放**）；原本不擋；`test_lease_publish_695.py:689` 因此修訂。
7. **`publish.refuse` 讀快照之後**（§2.6），競爭只剩「`_upload_batch` 的快照本身」與上傳之間的 TOCTOU；`documents[ulid]` 與實際上傳的位元組是否一致沿用既有保證，本單不新增。
8. **停放的假設**：stale-base 不會自己好；若雲端自己回到 base（極少），條目要等重新 stage 或前景 `push` 才送出（未驗證有沒有這樣的使用情境）。停放狀態檔在容器重建時會一起清掉（見環境說明：狀態目錄在重建時歸零）→ 退回今天的重試行為，不丟資料。
9. **`AGORA_UPLOAD=inline` 的邊界（REVIEW-880-2 中-2，核對屬實；決定：明記為已知限制，不改設計）**：對已停放條目，使用者在 inline 模式下**重新 stage 出相同的 md5＋base**（同一份外部內容的 `import --session`、內容未變的 `continue`）時，列仍符合，`background._waiting` 為空，`background.start` 回 `FINISHED`、前景 exit 0、不印 marker；條目仍在 outbox、`agora outbox status` 仍是 `lease-refused`。理由：（a）預設的脫離模式本來就是前景 exit 0（§5），inline 只在測試與 MLP 的特殊用法；（b）要擋就得讓 `stage` 去動停放檔（`store.stage`→`outbox_parked`），把新耦合放進熱路徑，與「停止重試」這個附加功能不成比例；（c）使用者用 `push session <id>` 就會當場 exit 7。若 PM 認為 inline 必須 exit 7，替代方案是 `stage` 結束時 `unpark(ulid)`（約 +8 行、改一個熱路徑），列為 J-880-7。
10. **條目「改了又改回」仍停放**（§4.2 判停放的邊界）：停放後改成 M2 再改回 M1（base 同），列仍符合；雲端未回到 base 時答案本來就是 `stale-base`；使用者若期待重試，靠前景 `push session <id>`／`--all`。
11. 這些都是靜默蓋掉變成 exit 7，外部自動化（MLP 孿生、腳本）的重試行為**未驗**。

## 9. 風險與未決

| 編號 | 要誰決定 | 內容 |
|---|---|---|
| J-880-1 | PM（涉及語意再交 PMO） | §4 的收尾：A（建議）／B／C；B 另開單 |
| J-880-2 | PM | §2.3 `remote is None` 放行而不是 exit 8（我建議放行，理由：沒有覆寫旗標、背景上傳器會永遠卡住） |
| J-880-3 | PMO | §5 的行為變更是否需要通知 MLP PM；README／spec 文字 |
| J-880-4 | PM | §4.2 停放只對 `stale-base`、不設 TTL；解除＝重新 stage 或前景 `push`（我建議如此；替代：加 TTL，代價是 TTL 到了又多打列表、仍得到同一個答案） |
| J-880-5 | PM | PR-2 與 PR-3 是否連續合併（PR-2 單獨上線時仍每指令重試）；**若 PR-3 再被審出高級問題，建議拆成另一張單（§11.2）** |
| J-880-6 | PM | §2.3 `unpaired`→`unverified` 要修訂 `test_lease_publish_695.py:689`（我建議修訂；替代：unmanaged 的 unpaired 維持放行，少改一個測試、多留一個洞） |
| J-880-7 | PM | §8-9：`inline` 重 stage 相同內容回 exit 0 是否接受（我建議接受；替代：`stage` 時解除停放） |

## 10. 建議的更新文字（不在本 PR 改；之後與實作同 PR）

**`docs/architecture/decisions.md` 新增一列：**

> | D-880-1 | （設計 v4，作者模式，經 REVIEW-880～-3 修正，待複審）`publish.refuse` 對 **unmanaged** 的 `.update` 條目也比對版本：條目 md5＝雲端 md5，或條目的 `base_md5`＝雲端 md5 才放行，否則 `stale-base`（exit 7，條目留在 outbox，沿用 #695 的 marker／JSON／訊息）。判斷與 #800 的 mirror push **共用 `publish.version_verdict`**；outbox 以條目 base 當「記錄的雲端版本」，**不用索引**（sync 會把索引寫成 R）。base 未知（含毀損標記）、雲端 md5 不是合法 hex 維持放行；unpaired 為 `unverified`；判斷讀 `_upload_batch` 的快照。**被 `stale-base` 拒絕的條目在 `<state>/outbox-parked.json` 停放：條目（md5＋base）不變時，`kick_uploader` 與背景上傳器不再重試（零 Drive 呼叫）；重新 stage 或前景 `push` 解除；`waiting_ulids`、`agora outbox status` 不變。**修訂 J-695-24（unmanaged 的過期 base 不再「as on main」）。不新增 Drive 呼叫、不改介面。**仍不保護**：base 只是 stage 時 mirror 的 md5、TOCTOU、base／md5 未知。 | outbox 條目的 base 是唯一可信的「依據版本」；索引在 sync 後等於雲端；沒有覆寫旗標所以未知不能 fail-closed；收尾（A）最小且可恢復，B（自動 fork，重用 `_rescue_deleted`）另單 | 架構師提（待 PM 核准） | #880；`docs/design-notes/880-outbox-stale-base.md` |

並在 D-800-1 的「仍不保護」中把「路徑 D…另單追蹤」改為「路徑 D 見 D-880-1」。

**`docs/architecture/overview.md`：** `publish` 的公開介面清單加 `version_verdict(local, remote, recorded)`（純函式；mirror push 與 outbox 共用）；依賴方向不變。

## 11. REVIEW-880 與 PMO 條件的處理表（v1→v2）

| 項 | 核對 | 處理 |
|---|---|---|
| 高-1 `remote` 空字串／非 hex | **屬實**（`store.py:1056-1059` 缺 hash 為 `""`；`lease.py:220-221` 原樣回傳） | 採：§2.3 改為「非合法 32 位 hex 即放行」，C-880-5 補三格測試 |
| 高-2 `test_lease_publish_695.py:689` 必紅 | **屬實**（該測試名為 `…publishes_as_on_main`，斷言 unmanaged unpaired 照常上傳） | 採（修訂測試，不改規則）：理由見 §2.3；§5、C-880-6、C-880-10、PR-2 同步；J-880-6 留給 PM 否決的機會 |
| 中-1 C-880-11 突變 | **屬實**（第一次 `remember` 後 mirror＝A 草稿，不是 V2'） | 採：直接斷言 `update_base`＋第二情境把 mirror 寫成 V2' |
| 中-2 refuse 重讀磁碟 | **屬實**（`publish.py:108-111` 與 `store.py:3528-3531`） | 採且改設計：§2.6 快照參數，C-880-14（不只是列限制） |
| 中-3 抽出的順序與 `recorded` | **屬實**（`publish.py:155-163`） | 採：§2.1 三條規則，PR-1 完成判準照這三條審 |
| 中-4 §5 漏 edit／re-import、前景與背景 | **屬實**（`cli.py:353`、`373-374`、`1077`、`3521`） | 採：§5 exit 碼列重寫 |
| 低-1 行號 | 核對：`publish.py:85-116`、`201-210`、`store.py:3293-3294`／`3377-3378`、README `:248`／`:216` 都**屬實** | 採：全部更正；補 `store.py:2186` 註解；C-880-1 措辭釐清 |
| 低-2 §2.2 敘述 | **屬實**（`store.py:4841`、`4871` 的 guard） | 採：改寫因果，結論不變 |
| 低-3 背景重試行為 | **大部分屬實**；但「`status` 不會顯示 stale-base」**不屬實**（`outbox_status.py:128-129`、`198-201`：由 `publish-results.jsonl` 的 `refused` 列顯示 `lease-refused`），只對 `outbox-errors.json` 屬實 | 採（修正後的版本）：§4.1；並升級成 §4.2／PR-3 |
| 低-4 毀損／未來版本標記＝base None | **屬實**（`store.py:2159-2165`） | 採：§2.3 補述 |
| PMO 條件：停止重試 | 讀碼確認每指令重起、每輪多 2 次列表 | 做：§4.2、C-880-15～22、PR-3；managed 同受益；**不改 `status` 輸出，不需先回 PMO** |

### 11.2 REVIEW-880-2（v2→v3）處理表

| 項 | 核對 | 處理 |
|---|---|---|
| (A) v2 十項 | 審查者確認皆已修 | 無動作 |
| 高-1 `push --all` 經 `drain.run`→`background.run`，被跳過會 exit 3 | **屬實**（`drain.py:72`；`cache.py:382` 有傳 `selected`，v2 寫「不傳」是錯） | 採：`include_parked` 明確參數，`drain.run` 傳 True；更正 §4.2 對 `cache.push` 的敘述；C-880-19 補 `--all`（含 exit 7 斷言） |
| 高-2 GC 誤解除 | **屬實**（`store.py:3522` 的 `started_with` 受 `selected` 限制） | 採：移除條件窄化為「在 `started_with` 內且送出／被別碼拒」＋「孤兒列」，其餘保留；C-880-17／22 補「送出 B 後 A 仍停放」 |
| 高-3 C-880-14 注入點 | **屬實**（`store.py:3528-3534`：`sent_bases` 重讀會把中途 stage 判成 `unpaired`） | 採：注入點改為包住 `_prepare_updates`（`store.py:3109`），並先斷言未命中 `unpaired` |
| 中-1 停放列取自快照 | **屬實**（v2 寫「當下條目」語意含糊） | 採：值取自 `entries[ulid][0]`、`sent_bases[ulid]`；C-880-15 補並行 stage 測試 |
| 中-2 inline 回 exit 0 | **屬實** | 採（明記為已知限制，說理由）：§8-9；替代方案列為 J-880-7 |
| 中-3 型別檢查／寫入失敗／「改回」 | **屬實**（`outbox_errors.py:43, 63-70`；`write_atomic` 不建父目錄） | 採：葉模組 `outbox_parked.py` 比照 `outbox_errors`；停放列的 `base` 不接受 `None`；寫失敗警告一次；§8-10；C-880-20 補格 |
| 低-1 `"v"` 鍵名與 `MAX_BYTES` | **屬實**（核對 `upload_batch` 持鎖主張也屬實） | 採：`{"v": 1, "parked": …}`、`MAX_BYTES = 1 << 20` |
| 低-2 `at` 測試推進時鐘 | **屬實**（`store.now` 以 `AGORA_NOW` 固定） | 採：C-880-19 |
| 低-3 managed 測試 grep | 審查者核對報告 | 採：寫進 PR-3 備註（§7） |

**範圍判斷（架構師的建議，作者對自己設計的判斷，不算核准）**：停止重試是 PMO 加的條件，v2、v3 兩輪審查的高級問題**全部出在它**（v3 三個高之中兩個在 PR-3，另一個是 PR-2 的測試注入點）；PR-1／PR-2 本身（共用判斷＋啟用 unmanaged＋快照）已經收斂。建議：**v3 仍把 §4.2 留在 #880，但維持 PR-3 可獨立合併**；PR-1＋PR-2 先審先合不依賴 PR-3（代價：被拒條目在 PR-3 之前每指令重試，§4.1，是效能與記錄噪音，**不是資料遺失**）。**若 v3 複審仍有高級問題出在 §4.2，請直接把它拆成獨立工單**（標題：「agora：被 stale-base 拒絕的 outbox 條目停止自動重試」，c 級，依存 #880；本節與 C-880-15～22 原樣搬過去），不要讓它拖住 #880 的資料保護。

### 11.3 REVIEW-880-3（v3→v4）處理表（只動 §4.2／PR-3 與 §2.6 的簽名）

| 項 | 核對 | 處理 |
|---|---|---|
| (A) v3 十項 | 審查者確認皆已修；PR-1／PR-2 無新發現 | 無動作 |
| 中-1 managed `remote==""` 毒化整檔 | **屬實**（`lease.py:279-285`：`base != ""`→`stale-base`；`store.py:1056-1059` 缺 hash 為 `""`） | 採：寫入端 `md5`／`base`／`remote` 皆須合法 hex32，否則不寫該列、條目維持重試；C-880-24 |
| 中-2 `entries.pop`、`3628` 早退、`RemoteStop` | **屬實**（`store.py:3297-3300`、`3628`、`3598/3615/3674/3784`） | 採：本輪收集物 `park`（快照、remotes、refused_now）＋`upload_batch` 的 `finally` 統一寫檔；移除只依明確終態事件（`rec` 的 `sent／quarantined／rescued`＋別的拒絕碼），不依 `left`；例外路徑不誤移除；快照在 `_prepare_updates` 前建好；C-880-22(4)(5) |
| 中-3 `refuse` 沒交出 R | **屬實**（`publish.refuse` 只回 `{ulid: code}`） | 採：選用 out-dict `remotes`（§2.6，PR-2，不破壞既有呼叫端）；C-880-23 |
| 低-1 結束訊息「剩下 0 筆」 | **屬實**（`background.py:127`、`235`） | 採（改印含停放）：理由見 §4.2；C-880-25 |
| 低-2 C-880-15 mkdir 測試 | **屬實**（經 `upload_batch` 時 `state` 一定存在） | 採：直接呼叫 `outbox_parked.write(tmp_path/"missing", …)` |
| 低-3 不建空檔、版本字樣 | **屬實**（`publish_results.py:196`；§0、§8、§10 殘留 v2） | 採：「新舊相同或檔缺且無列不寫」；字樣更新為 v4（歷史處理表中的 v1→v2、v2→v3 保留原樣）；C-880-25 |

本輪是設計最後一輪修訂：PR-1／PR-2 自 v3 起無新發現；PR-3 的剩餘風險在實作（`finally` 內的事件收集），不在規格；若複審仍在 §4.2 出高級問題，維持 §11.2 的建議：拆成獨立工單。

### 11.4 v4→v5（PR-3 實作回饋，PM 採納架構師的選項 B 最小版）

| 項 | 處理 |
|---|---|
| 設計 §4.2 的 `selected = waiting − parked` 與既有 `test_cli.py::test_broken_local_files_do_not_brick_commands` 衝突（`outbox_ulids` 對非 `None` 的 `selected` 套 `_ULID_NAME` 過濾，壞名資料夾不再被隔離） | 設計瑕疵（把「使用者點名」與「排除」兩種語意混在 `selected`）。改為獨立的 `exclude` 參數（§4.2 第 3 點）；`selected` 在背景維持 `None`。未選選項 A（沒有停放時才傳 `None`）：它讓背景行為依停放狀態分兩條路，壞名資料夾的隔離時機因此依賴停放狀態 |
| 其他副作用盤點（讀碼） | `_upload_batch` 內 `selected` 只有 `outbox_ulids(paths, selected)` 一個消費點；`.old-` 還原、`.done-`、`.tmp-`、隔離、lost／orphan 都與 `selected` 無關；唯一受影響的是名稱不合 `_ULID_NAME` 的資料夾 |
| 契約 | C-880-16、22 不受影響；C-880-17 的斷言由「`selected` 不含 A」改為「`exclude` 含 A 且 `selected is None`」（Drive 呼叫斷言不變）；新增 C-880-26 |
