# 918：Claude 匯出的靜默型別補全（`file-history-snapshot` 等）與指紋閘門

狀態：設計 v1（作者模式，架構師親寫；待非作者審查；PMO 已裁定同意 §4 的閘門，`progress` 與其餘 5 型別一起納入）。作者模型：claude-sonnet-5-5。基於 origin/main 526e1eb7 的 `src/agora/agents/claude.py`、`src/agora/fingerprint.py`、`docs/design-notes/779-silent-metadata-fingerprint.md` 與 `tests/unit/test_claude_fingerprint_779.py` 的讀碼。**未實跑、未讀任何真實 session 的內容**；`file-history-delta` 與 `progress` 的內容形狀是依格式知識的推論（標「推論」處）。背景：#918（MLP#3098：PM 關閉補寫的 `file-history-snapshot` 讓 S 的內容指紋變動，twin 切換 `s_changed_after_close` 退回）；前案 #779（只加 `pr-link`）、#827。

## 0. 結論

1. 一個 d 級 PR：`_SILENT_TYPES` 加 6 個頂層型別（`file-history-snapshot`、`file-history-delta`、`custom-title`、`agent-name`、`permission-mode`、`progress`），**保留** `file-history`；比對是 `frozenset` 的精確成員，不做前綴。
2. 舊 session 的**已存 body** 一個位元不動；**重新匯出**後指紋變一次、之後穩定。可接受，前提同 #779：twin 的準備、關閉、驗證用同一版匯出者。
3. 加可機器判讀的閘門（§4）：`capabilities.version` 19→20＋整數欄位 `fingerprint_reading_rev: 2`。這是對外介面的增量新增（MLP 是消費者），**PMO 已裁定同意**。
4. 不可放寬：真主線 `user`／`assistant` 與 `tool_use` 摘要仍進指紋；未知頂層型別仍是 `[skip X]`；`tool_result`／`thinking` 區塊維持原樣靜默；使用者原文 `[skip …]` 仍是內容。

## 1. 現況（讀碼）

- `_SILENT_TYPES`（`claude.py:41`）現有 11 個：`attachment`、`queue-operation`、`atis-latch`、`last-prompt`、`cost-state`、`mode`、`summary`、`meta`、`file-history`、`system`、`pr-link`。
- 兩條匯出路徑共用它：串流 `_take_turn`（約 `:380-395`）與非串流 `_turns`（約 `:615-630`）；不在 `handlers`（`user`／`assistant`）也不在集合的頂層型別，輸出 `("user", [f"[skip {otype}]"])`——於是進了閱讀版與內容指紋。
- Claude 實際寫的名字是 `file-history-snapshot`（不是 `file-history`），所以集合裡的 `file-history` 從來沒命中；`custom-title`、`agent-name`、`permission-mode`、`progress` 也不在集合。**改前**的 `claude.py:762-763` 註解（本單會改寫，見 §3.1）本來就說 `progress`／`custom-title` 是「session 檔尾端的簿記，不是使用者又說話」，`_asked_without_an_answer` 已把它們的 `[skip …]` 行丟掉。
- `content_fingerprint` 是對**持久化 body** 即時算的 `sha256:`（#779 設計），header 版本、演算法、輸出格式都與本單無關。

## 2. 判準與歸類（工單做法 1、2）

**判準（必要條件，不是充分條件）**：「無對話內容」＝這個頂層型別的行，閱讀版從不從它取任何文字。閱讀版只取主線 `user`／`assistant` 的訊息文字與 `tool_use` 摘要行（`tool_result`、`thinking` 已由 `_SILENT_BLOCKS` 排除；`isSidechain`、`isMeta`、本機指令標記已排除）。**誠實說明（REVIEW-918 中-2）**：任何不在 `handlers`（`user`／`assistant`）的型別都自動滿足這句話，所以它**分不出**「可以靜默」與「帶內容但我們不渲染」；真正的決定依據是「型別名稱＋對 Claude 檔案格式的知識」，因此**本單新增的 6 個型別全部是推論**（#779 設計 §型別盤點已寫「不憑名稱一起靜默」，本單是在有事故證據〔MLP#3098〕與下面的實作前提下刻意放寬這一條，不是無條件）。

| 頂層型別 | 歸類 | 依據 |
|---|---|---|
| `file-history-snapshot` | 靜默（新） | 檔案備份簿記；MLP#3098 的直接成因 |
| `file-history-delta` | 靜默（新） | 同族的檔案備份簿記（形狀未讀，**推論**；實作者若掃型別名時發現它帶 `message` 欄位要回報） |
| `custom-title` | 靜默（新；**推論**） | 標題設定行。**本單只讓它不進閱讀版，不改標題取得規則**（標題仍由 `summary` 與第一個真 user turn 決定）；日後要吃它是另一單 |
| `agent-name` | 靜默（新；**推論**） | 代理名設定行 |
| `permission-mode` | 靜默（新；**推論**） | 權限模式設定行 |
| `progress` | 靜默（新；**推論**） | **改前**的 `claude.py:762-763` 註解（本單會改寫，見 §3.1）已把它歸為尾端簿記；它可能內嵌工具／子代理的輸出，但那是工具執行遙測，與已靜默的 `tool_result` 同類，主線閱讀版本來就不渲染（只有頂層 `user`／`assistant` 進 `handlers`）。**沒有用真實資料驗證**；用合成 fixture（含一行帶 `message` 的 `progress`）鎖契約即可 |
| `file-history` | 靜默（保留） | 既有名稱；刪掉只會讓舊版 Claude 寫的檔又變 `[skip file-history]`，沒有好處 |
| 其餘既有 10 個 | 靜默（不變） | — |
| 未知型別（`widget`、新版 Claude 新增的…） | **仍 `[skip X]`** | #779 C-5 的刻意設計：未知內容不被吞；有證據再逐個加（**推論**：新版 Claude 還會有新型別，例如標題、標籤類） |

**實作前提（REVIEW-918 中-2；取代原本只列名稱次數的附錄）**：實作者在動手前，對真實 Claude jsonl **只統計每個頂層型別的兩個數字**——行數、以及「頂層有 `message` 欄位且其 `role` 是 `user`／`assistant`」的行數——**不讀、不貼內容**。若 6 個新型別中有任一個的第二個數字非 0，**停下回報架構師**（那表示它帶了閱讀版應有的對話內容）。`progress` 的 `data` 內嵌訊息（子代理）不算（不是頂層 `message`）。歸類表（型別名→行數／帶訊息行數／結論一句）附在實作 PR。

## 3. 設計

### 3.1 改什麼
- `claude.py`：`_SILENT_TYPES` 加 6 個名字，註解寫入 §2 的判準；**另改 `_asked_without_an_answer` 的 docstring（`claude.py` 約 `:762-764`）**：它現在說 `progress`／`custom-title` 會落成 `[skip widget]`，改完這兩型是已知靜默型別，這句變成錯的（REVIEW-918 第二輪低-2）——把例子換成真正的未知型別（`zzwidget`）或改成「未知型別」的一般說法，只改註解、不改行為；不動 `_take_turn`、`_turns`、`_SILENT_BLOCKS`、`_is_noise`、`_accumulate`。沒有新函式、新模組、新依賴。
- **精確成員**：不做 `file-history*`、`startswith`、子字串。近似名稱（`file-history-snapshots`、`progress2`、`Progress`）仍是未知＝`[skip X]`（C-918-5）。
- SOLID／精簡：沒有新抽象；兩條匯出路徑本來就共用同一個集合，不需要各改一次；被捨棄的方案：(B) 在算指紋時過濾 `[skip …]` 行（#779 已否決：會吞掉未知內容與其他 agent 的標記）、(C) 改成「沒有 `message` 欄位就靜默」的結構判斷（不可測、會把未知內容吞掉）、預設靜默（反轉成黑名單，違反 C-4）。

### 3.2 相容
- 已存 body 不改、不遷移；`content_fingerprint` 對同一 body 的值不變（C-918-9）。
- 重新匯出：含這些型別的 session，body 少了 `[skip X]` 行、相鄰同角色 turn 的合併可能改變，指紋變**一次**，再匯出不變。
- 混版風險同 #779：新舊匯出者對同一 session 產生的 body 不同；twin 的準備、關閉、驗證必須用同一版匯出者（先以新版完成一次正常匯出並持久化，再取準備指紋）。**本單的好處**：修好之後，PM 關閉補寫 `file-history-snapshot` 不再動 S 的指紋。
- 租約管控的 `base_md5` 是檔案校驗，與內容指紋無關；舊 body→新 body 的更新仍照原規則 stale-base（#779 C-9）。

## 4. 閘門：`fingerprint_reading_rev`（PMO 已裁定同意）

#779 選「協調換版、不加 capability」；這是第二次因同類原因退回，MLP 已在用 `'pr-link' in claude._SILENT_TYPES` 這種讀私有常數的暫代，每加一個型別就多一個暫代。最小的正式做法：
- `fingerprint.CAPABILITIES_PAYLOAD["capabilities"]["fingerprint_reading_rev"] = 2`（整數；1＝#779 的 `pr-link` 靜默；2＝本單的集合；欄位不存在＝更早）。
- `capabilities.version` 19→20（沿用既有「每增一項能力就升一號」的做法）。
- 其餘不變：`schema_version`、`fingerprint_stable`、header、`sha256:` 格式。增量、舊消費者忽略未知欄位。
- twin 的判斷：`caps.get("fingerprint_reading_rev", 0) >= 2` 才用這個 agora 做準備與驗證。**限制（REVIEW-918 中-3）**：rev 描述的是**跑著的 agora 這一側**的靜默集合（讀者版本），不是 body 是哪一版寫的；rev ≥ 2 是必要條件、不是充分條件。仍需 §3.2 的協調換版：先在安全點用新版完成一次正常匯出並持久化，再取準備指紋。閘門不取代這個流程。
- **不採**：新 CLI 旗標；改 `fingerprint_stable` 的語意（它是「同一 body 的指紋穩定」，與「匯出者的靜默集合版本」是兩件事，混用會讓既有消費者誤判）。
- 維護規則（寫進 D-918-1；REVIEW-918 第二輪中-1，已改為誠實版）：每次改 `_SILENT_TYPES` 都必須 +1 `fingerprint_reading_rev`。**測試只強制「集合與 `READING_REV` 對照表一致」**（C-918-12：漏改對照表會紅）；**「改集合必升號」與「已出貨的 rev 不可就地改寫」是 review 規則**——測試無法區分「新增 rev 3」與「就地改寫 rev 2」（同時改集合與 rev 2 那一列、rev 不升，測試仍綠），只能靠 diff 審查。rev 1 從未被任何已發布版本輸出，只是 #779 集合的回溯標籤。
- PMO 裁定：同意加 `fingerprint_reading_rev: 2` 與 `capabilities.version` 19→20；twin 端以 `caps.get("fingerprint_reading_rev", 0) >= 2` 判斷。

## 5. 契約（C-918-n；每條可測、可轉紅）

測試放在 `tests/unit/test_claude_fingerprint_918.py`（新），首行 `import _guard`；沿用 #779 測試的合成 raw 與 `reading_of`／`content_fingerprint` 輔助；不改既有 `test_claude_fingerprint_779.py`。

- **C-918-1**：對 6 個新型別各一（參數化），在固定前綴後追加該型別的合成行，經串流匯出（`_take_turn`）與非串流（`_turns`）的 `reading_of` 與 `content_fingerprint`，body 與 hash 和沒有該行完全相同。**轉紅**：從 `_SILENT_TYPES` 拿掉任一個 → 對應那一格紅。
- **C-918-2**：同上，raw 仍含追加的那一行（保留原始事件，同 #779 C-1）。**轉紅**：在匯出時過濾 raw → 紅。
- **C-918-3**：同一前綴追加有文字的真 `user`、真 `assistant`，body／hash 各變；`tool_use` 摘要行仍在；靜默型別夾在兩個同角色 user 之間，合併結果與沒有它的基準一致。**轉紅**：把 `user`／`assistant` 放進靜默集合或讓 handler 略過 → 紅。
- **C-918-4**：未知頂層型別（`widget`）仍輸出 `[skip widget]` 且改變 hash（串流與非串流一致）。**轉紅**：把判斷改成「預設靜默」→ 紅。
- **C-918-5**：近似名稱 `file-history-snapshots`、`progress2`、`custom-titles`、`Progress` 各輸出 `[skip X]` 並改變 hash（鎖精確比對）。**轉紅**：成員判斷改成 `startswith`／子字串 → 紅。
- **C-918-6**：使用者原文為 `[skip progress]`（及 6 個新型別名）的 `user` 訊息，reading 保留該字串、與無此訊息的 hash 不同（延伸 #779 C-3）。**轉紅**：按文字內容過濾 `[skip ` 行 → 紅。
- **C-918-7**：舊名 `file-history` 仍靜默。**轉紅**：把它移出集合 → 紅。
- **C-918-8**：同一 raw（含 6 個新型別、相鄰角色、未知型別與未知區塊）分別經串流與非串流，body 相等（延伸 #779 C-5）。**轉紅**：只改其中一條路 → 紅。
- **C-918-9**：舊 body（含 `[skip progress]` 等行）的位元組以同一 sha256 規則算出的值與改前相同（不遷移、不執行重新匯出就不改檔）；同一 raw 重新匯出後 body 少了那些行、指紋不同於舊 body，且再匯出一次不變。**轉紅**：在計算指紋時做「刪 `[skip` 行」的 B 方案、或讓匯出結果隨時間變動 → 紅。
- **C-918-10**：`_asked_without_an_answer` 兩組案例：(a) 以這 6 型收尾的 session：最後一個真 turn 是 assistant→False；是未回答的 user 問題→True（行為與改前相同）；(b) 以**真正未知的型別**（例如 `zzwidget`，產生 `[skip zzwidget]`）收尾：同樣的 False／True。**轉紅**（只對 (b)）：讓 `_asked_without_an_answer` 不濾掉 `[skip ` 開頭的行（把標記當發言）→ (b) 紅；(a) 組不會紅（6 型靜默後 `_turns` 不再產生 `[skip …]` 行，濾不濾都一樣），它的作用是鎖「靜默型別不當成 user 發言」的行為，轉紅靠 C-918-1／3。（REVIEW-918 第二輪低-1，審查者實測。）
- **C-918-11**：`agora capabilities` 輸出的 `capabilities.fingerprint_reading_rev == 2`（精確值釘在這個欄位上），`capabilities.version >= 20`（**不可寫 `==`**：repo 有 `test_import_session_826.py::test_c13_no_test_pins_the_capabilities_version_to_an_exact_number` 與 `tests/unit/_version_guard.py` 禁止測試用 `==` 釘 `capabilities.version`；README 也告訴消費者不要比對它）；其餘欄位（`fingerprint_stable`、`schema_version`）與改前相同。**轉紅**：忘記升號或欄位值錯 → 紅（`fingerprint_reading_rev` 缺或不是 2、`version < 20`）。
- **C-918-12（集合與 rev 對照表）**：測試裡寫死對照表 `READING_REV = {1: frozenset(原 11 個), 2: frozenset(原 11 個＋6 個新的)}`，一條測試同時斷言 `fingerprint_reading_rev == max(READING_REV)` 與 `claude._SILENT_TYPES == READING_REV[fingerprint_reading_rev]`。**轉紅**：加或拿掉一個名字而沒改對照表 → 紅；只升 rev 或只改對照表而不一致 → 紅。**限制（誠實）**：同時改集合與 rev 2 那一列、rev 不升，測試**仍綠**——這種「就地改寫已出貨 rev」只能靠 review 擋；因此對照表 rev 2 上方必須有註解：「rev 2 已出貨，不得就地改；新增型別就開 rev 3（並同步升 `fingerprint_reading_rev`）」。**rev 1 的性質**：只是文件上的回溯標籤（#779 的 `pr-link` 集合），**從未被任何已發布的 agora 輸出**（#779 當時沒有加 capability）；野外只會看到「欄位不存在」或 2 以上。
- 既有 `test_claude_fingerprint_779.py` 全部不改、保持綠（它 `monkeypatch` 的 `_SILENT_TYPES - {'pr-link'}` 反事實仍成立）；**除此之外**，§5.1 列的 5 條既有測試必須按該表修改。

### 5.1 實作會讓 5 個既有測試轉紅：要怎麼改（REVIEW-918 高-1，核對屬實；實作者用副本套用最小改動實測過）

硬規則：**`tests/fixtures/claude_r1_reference_985afd7.py.txt`（凍結的舊實作參考版）一個位元都不改**；既有測試的**意圖**不變，只改因本單刻意改變 reading 而不成立的斷言，不刪未知型別測試（延續 #779 設計「檢查既有 fixture／參考實作的等價斷言並按新契約調整，不刪掉未知型別測試」）。

| # | 測試 | 為什麼紅 | 怎麼改 |
|---|---|---|---|
| 1 | `test_import_session_826.py::test_c13_capabilities_say_import_session_and_nothing_else_changed`（`CAPS` 快照，約 `:1180-1192`、斷言約 `:1212`） | capabilities 多一個欄位 `fingerprint_reading_rev` | 在 `CAPS` 快照加 `"fingerprint_reading_rev": 2`（#874 加 `cli.push_all_flag` 就是這樣登記） |
| 2 | `test_agent_claude.py::test_append_native_ignores_a_line_type_it_does_not_know`（約 `:550-561`；斷言 `("user", ["[skip progress]"]) in turns`） | `progress` 不再進 turns | 斷言改成「`[skip progress]` **不在** turns 裡，且 `append_native` 的結果仍等於 `turns(raw)＋FORK`」（意圖：fork 不能把簿記讀成使用者又說話）；原本要測「未知型別」的部分改用真正未知的型別（同檔已有 `zzwidget` 形狀，約 `:254`） |
| 3 | `test_agent_claude_stream.py::test_the_new_export_is_head_bit_for_bit[silent-and-unknown-types]`（約 `:182-190`、`:364`；case 內含 `progress` 與 `custom-title` 行） | 與凍結參考版逐位元比對，而本單**刻意**讓這兩型別與參考版不同 | **保留這個 case**（不拿掉，否則丟掉對本單主題的覆蓋）；**兩邊都餵完整輸入**（`raw`、`raw_md5`、`raw_size`、`shape` 才會相同——`_observe` 比的是整個 dict，輸入少一行 raw 就不同；也與 C-918-2「raw 仍含那一行」一致），**只在比對前把參考版 turns 裡這 6 型的 `[skip X]` turn 扣掉**（REVIEW-918 第二輪高-1；審查者實測整個 `test_agent_claude_stream.py` **含守衛版** 107 passed、18 skipped；**不加守衛會 18 紅**）：`ref = _observe(reference_claude, …, old=True)`；**`if "fields" in ref:`**（匯出丟例外的 case——`bom-start` 與帶 `broken-line` 的 `random-*`——回的 dict 沒有 `fields`，不守衛會 `KeyError`）下再做 `ref["fields"]["turns"] = [t for t in ref["fields"]["turns"] if not (t[0] == "user" and len(t[1]) == 1 and t[1][0] in {f"[skip {n}]" for n in NEW_SILENT_918})]`；最後 `assert got == ref`。`NEW_SILENT_918` 是測試裡一個具名常數（6 個新型別名），並以註解寫明這是 #918 的預期差異。**不採**「餵參考版的輸入刪掉那些行」（會讓 raw 與 shape 不同，實測仍紅）。其他 case（含 `[random-*]`）不動 |
| 4 | `test_mem_golden.py`（約 `:293`；斷言 `any("[skip progress]" in line …)`） | `progress` 不再進 turns | 斷言改成「沒有任何 turn 含 `[skip progress]`」 |
| 5 | `test_mem_golden.py::test_golden_pipeline`、`::test_the_round_child_stages_the_same_golden_bytes`（約 `:324`、`:389`；`GOLDEN_MD5_SESSION_MD`，約 `:65`） | golden fixture 含 `progress`，`session.md` 的 body 少了 `[skip progress]` 行，**golden md5 會變**（`raw` 的兩個 md5 不動，與 C-918-2 一致） | 換成新值，**並且這是「**需本人簽核**」的改動**：該檔自己在約 `:54-58` 寫「Changing these values means changing the pipeline's output - only with the owner's sign-off」並記錄上一次簽核。**PMO 已裁定本單；PM 在實作 PR 向 PMO 一併請求 golden 值變更的本人簽核，簽核前不得 merge**。同時更新該處註解：寫明「#918 起 body 少了 `[skip …]` 行」的理由，讓下一個人分得清這是刻意而非漂移 |

預期基準：實作者用副本實測「只有這 5 條紅」是在 claude 三檔、fingerprint、mem_golden、826／874／744 的 capabilities 相關**有針對性的模組**上驗到的，不是全套結論；實作 PR 跑大組時以這 5 條為預期基準，出現別的紅就是新發現。

另：只有既有測試時，**拿掉 `file-history-snapshot`（就是本單事故的型別）仍全綠**（審查者實測）；所以實作 PR 的新測試檔（C-918-1 的參數化）**不能省**，那才是核心修正的轉紅點。

- 紀律（#880 的教訓）：實作前先對全套 grep `_SILENT_TYPES`、`[skip `、`capabilities` 的 version 釘死處（含 `_version_guard`）；完成前跑大組。

## 6. 範圍與切分
一個 d 級 PR：`claude.py`（集合＋註解＋`_asked_without_an_answer` 的 docstring〔只改字、不改行為〕）、`fingerprint.py`（兩處）、新測試檔 `tests/unit/test_claude_fingerprint_918.py`、**4 個既有測試檔的修改（§5.1：`test_import_session_826.py`、`test_agent_claude.py`、`test_agent_claude_stream.py`、`test_mem_golden.py`；golden 值需本人簽核）**、README 的 capabilities 說明（若有列欄位）一行、PR 說明附歸類表。估計 src 約 +10 行，測試約 200 行加既有測試的小修（設計時的估計，未與實作比對）。**順手可改（非必要）**：`docs/design.md` 約 `:382` 以行號指 `_SILENT_TYPES`（`claude.py:43-46`），行號在改前改後都會漂，**要動就照 `decisions.md` 開頭的規矩改成符號名 `claude._SILENT_TYPES`，不要只改數字**（該檔不在架構師的 commit 路徑，由實作 PR 決定）。

## 7. 已知限制
1. 新版 Claude 新增的頂層型別（推論：會有）仍會讓指紋變動、twin 再退回，直到有人加進集合；本單不預防。閉集合測試（C-918-12）與 `fingerprint_reading_rev`（§4）只是讓「加進去」有紀律、可偵測，不是自動吞未知。
2. `progress` 的靜默判斷未用真實資料驗證（§2）。若日後發現某個型別帶了閱讀版應有的對話內容，是另一單的缺口。
3. `tool_result` 的盲點沿用 #779 C-8：只變 `tool_result` 時 reading／hash 不變、raw 變；本單不涵蓋。
4. 重新匯出前，含這些型別的舊 session 在新舊匯出者之間指紋不等（§3.2）；沒有 §4 的閘門時要靠協調換版。

## 8. 未決
| 編號 | 誰決定 | 內容 |
|---|---|---|
| J-918-1 | PMO | **已決**：同意 `fingerprint_reading_rev: 2`＋version 20 |
| J-918-2 | PMO／PM | **已決**：`progress` 與其餘 5 型別一起納入 |
| J-918-3 | PM | 換版安全點與 twin 重新準備的協調（同 #779） |

## 9. 建議的更新文字
`docs/architecture/decisions.md` 新增 D-918-1（本 PR 同步）。`overview.md` 不需要改（沒有新模組、新依賴邊；公開介面的 `fingerprint_reading_rev` 在實作合併後再補一行；**補的時候一併修 `overview.md` 約 `:117`、`:426` 已過期的「`capabilities.version` 18」**——#874 已升到 19，本單再升到 20，否則新增的那一行會與旁邊的舊號碼自相矛盾；REVIEW-918 低-1）。
