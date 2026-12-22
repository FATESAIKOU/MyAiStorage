# 918：Claude 匯出的靜默型別補全（`file-history-snapshot` 等）與指紋閘門

狀態：設計 v1（作者模式，架構師親寫；待非作者審查）。作者模型：claude-sonnet-5-5。基於 origin/main 526e1eb7 的 `src/agora/agents/claude.py`、`src/agora/fingerprint.py`、`docs/design-notes/779-silent-metadata-fingerprint.md` 與 `tests/unit/test_claude_fingerprint_779.py` 的讀碼。**未實跑、未讀任何真實 session 的內容**；`file-history-delta` 與 `progress` 的內容形狀是依格式知識的推論（標「推論」處）。背景：#918（MLP#3098：PM 關閉補寫的 `file-history-snapshot` 讓 S 的內容指紋變動，twin 切換 `s_changed_after_close` 退回）；前案 #779（只加 `pr-link`）、#827。

## 0. 結論

1. 一個 d 級 PR：`_SILENT_TYPES` 加 6 個頂層型別（`file-history-snapshot`、`file-history-delta`、`custom-title`、`agent-name`、`permission-mode`、`progress`），**保留** `file-history`；比對是 `frozenset` 的精確成員，不做前綴。
2. 舊 session 的**已存 body** 一個位元不動；**重新匯出**後指紋變一次、之後穩定。可接受，前提同 #779：twin 的準備、關閉、驗證用同一版匯出者。
3. **（待 PMO 同意，§4）** 加可機器判讀的閘門：`capabilities.version` 19→20＋整數欄位 `fingerprint_reading_rev: 2`。這是對外介面的增量新增（MLP 是消費者），**需 PMO 同意才實作**；不同意則 §4 與 C-918-11 整段拿掉，其餘不變。
4. 不可放寬：真主線 `user`／`assistant` 與 `tool_use` 摘要仍進指紋；未知頂層型別仍是 `[skip X]`；`tool_result`／`thinking` 區塊維持原樣靜默；使用者原文 `[skip …]` 仍是內容。

## 1. 現況（讀碼）

- `_SILENT_TYPES`（`claude.py:41`）現有 11 個：`attachment`、`queue-operation`、`atis-latch`、`last-prompt`、`cost-state`、`mode`、`summary`、`meta`、`file-history`、`system`、`pr-link`。
- 兩條匯出路徑共用它：串流 `_take_turn`（約 `:380-395`）與非串流 `_turns`（約 `:615-630`）；不在 `handlers`（`user`／`assistant`）也不在集合的頂層型別，輸出 `("user", [f"[skip {otype}]"])`——於是進了閱讀版與內容指紋。
- Claude 實際寫的名字是 `file-history-snapshot`（不是 `file-history`），所以集合裡的 `file-history` 從來沒命中；`custom-title`、`agent-name`、`permission-mode`、`progress` 也不在集合。`claude.py:762-763` 的註解本來就說 `progress`／`custom-title` 是「session 檔尾端的簿記，不是使用者又說話」，`_asked_without_an_answer` 已把它們的 `[skip …]` 行丟掉。
- `content_fingerprint` 是對**持久化 body** 即時算的 `sha256:`（#779 設計），header 版本、演算法、輸出格式都與本單無關。

## 2. 判準與歸類（工單做法 1、2）

**判準：「無對話內容」＝這個頂層型別的行，閱讀版從不從它取任何文字。** 閱讀版只取主線 `user`／`assistant` 的訊息文字與 `tool_use` 摘要行（`tool_result`、`thinking` 已由 `_SILENT_BLOCKS` 排除；`isSidechain`、`isMeta`、本機指令標記已排除）。判準不是「長得像不像訊息」，而是「閱讀版會不會渲染它」。

| 頂層型別 | 歸類 | 依據 |
|---|---|---|
| `file-history-snapshot` | 靜默（新） | 檔案備份簿記；MLP#3098 的直接成因 |
| `file-history-delta` | 靜默（新） | 同族的檔案備份簿記（形狀未讀，**推論**；實作者若掃型別名時發現它帶 `message` 欄位要回報） |
| `custom-title` | 靜默（新） | 標題設定行。**本單只讓它不進閱讀版，不改標題取得規則**（標題仍由 `summary` 與第一個真 user turn 決定）；日後要吃它是另一單 |
| `agent-name` | 靜默（新） | 代理名設定行 |
| `permission-mode` | 靜默（新） | 權限模式設定行 |
| `progress` | 靜默（新；**推論**） | `claude.py:762-763` 的註解已把它歸為尾端簿記；它可能內嵌工具／子代理的輸出，但那是工具執行遙測，與已靜默的 `tool_result` 同類，主線閱讀版本來就不渲染（只有頂層 `user`／`assistant` 進 `handlers`）。**沒有用真實資料驗證**；用合成 fixture（含一行帶 `message` 的 `progress`）鎖契約即可 |
| `file-history` | 靜默（保留） | 既有名稱；刪掉只會讓舊版 Claude 寫的檔又變 `[skip file-history]`，沒有好處 |
| 其餘既有 10 個 | 靜默（不變） | — |
| 未知型別（`widget`、新版 Claude 新增的…） | **仍 `[skip X]`** | #779 C-5 的刻意設計：未知內容不被吞；有證據再逐個加（**推論**：新版 Claude 還會有新型別，例如標題、標籤類） |

**掃真實 jsonl 歸類**（工單做法 2）：只統計頂層 `type` 的名稱與次數，**不讀、不貼內容**；歸類表（型別名→靜默／內容／未知＋依據一句）附在 PR。

## 3. 設計

### 3.1 改什麼
- `claude.py`：`_SILENT_TYPES` 加 6 個名字，註解寫入 §2 的判準；不動 `_take_turn`、`_turns`、`_SILENT_BLOCKS`、`_is_noise`、`_accumulate`。沒有新函式、新模組、新依賴。
- **精確成員**：不做 `file-history*`、`startswith`、子字串。近似名稱（`file-history-snapshots`、`progress2`、`Progress`）仍是未知＝`[skip X]`（C-918-5）。
- SOLID／精簡：沒有新抽象；兩條匯出路徑本來就共用同一個集合，不需要各改一次；被捨棄的方案：(B) 在算指紋時過濾 `[skip …]` 行（#779 已否決：會吞掉未知內容與其他 agent 的標記）、(C) 改成「沒有 `message` 欄位就靜默」的結構判斷（不可測、會把未知內容吞掉）、預設靜默（反轉成黑名單，違反 C-4）。

### 3.2 相容
- 已存 body 不改、不遷移；`content_fingerprint` 對同一 body 的值不變（C-918-9）。
- 重新匯出：含這些型別的 session，body 少了 `[skip X]` 行、相鄰同角色 turn 的合併可能改變，指紋變**一次**，再匯出不變。
- 混版風險同 #779：新舊匯出者對同一 session 產生的 body 不同；twin 的準備、關閉、驗證必須用同一版匯出者（先以新版完成一次正常匯出並持久化，再取準備指紋）。**本單的好處**：修好之後，PM 關閉補寫 `file-history-snapshot` 不再動 S 的指紋。
- 租約管控的 `base_md5` 是檔案校驗，與內容指紋無關；舊 body→新 body 的更新仍照原規則 stale-base（#779 C-9）。

## 4. 閘門：`fingerprint_reading_rev`（**待 PMO 同意**）

#779 選「協調換版、不加 capability」；這是第二次因同類原因退回，MLP 已在用 `'pr-link' in claude._SILENT_TYPES` 這種讀私有常數的暫代，每加一個型別就多一個暫代。最小的正式做法：
- `fingerprint.CAPABILITIES_PAYLOAD["capabilities"]["fingerprint_reading_rev"] = 2`（整數；1＝#779 的 `pr-link` 靜默；2＝本單的集合；欄位不存在＝更早）。
- `capabilities.version` 19→20（沿用既有「每增一項能力就升一號」的做法）。
- 其餘不變：`schema_version`、`fingerprint_stable`、header、`sha256:` 格式。增量、舊消費者忽略未知欄位。
- twin 的判斷：`caps.get("fingerprint_reading_rev", 0) >= 2` 才用這個 agora 做準備與驗證。
- **不採**：新 CLI 旗標；改 `fingerprint_stable` 的語意（它是「同一 body 的指紋穩定」，與「匯出者的靜默集合版本」是兩件事，混用會讓既有消費者誤判）。
- 維護規則（寫進 D-918-1）：每次改 `_SILENT_TYPES` 都必須 +1 `fingerprint_reading_rev`，並由 C-918-12 的閉集合測試強制。
- **若 PMO 不同意**：拿掉本節與 C-918-11；退路是「只靠協調換版＋MLP 檢查整組新型別」（我不建議：脆弱、要讀私有常數）。**這是對外介面新增，PMO 同意前不得實作。**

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
- **C-918-10**：`_asked_without_an_answer`：以這些型別收尾的 session，最後一個真 turn 是 assistant→False；是未回答的 user 問題→True（行為與改前相同）。**轉紅**：把靜默型別當成 user 發言 → 紅。
- **C-918-11（待 PMO 同意）**：`agora capabilities` 輸出的 `capabilities.version == 20` 且 `fingerprint_reading_rev == 2`，其餘欄位（`fingerprint_stable`、`schema_version`）與改前相同。**轉紅**：忘記升號或欄位值錯 → 紅。
- **C-918-12**：`claude._SILENT_TYPES` 等於測試裡寫死的閉集合（原 11 個＋6 個新的）。**轉紅**：加一個沒登記的名字或拿掉一個 → 紅；改集合必須同時改這個測試（與 §4 的 rev）。
- 既有 `test_claude_fingerprint_779.py` 全部不改、保持綠（它 `monkeypatch` 的 `_SILENT_TYPES - {'pr-link'}` 反事實仍成立）。
- 紀律（#880 的教訓）：實作前先對全套 grep `_SILENT_TYPES`、`[skip `、`capabilities` 的 version 釘死處（含 `_version_guard`）；完成前跑大組。

## 6. 範圍與切分
一個 d 級 PR：`claude.py`（集合＋註解）、`fingerprint.py`（兩處，**待 PMO**）、新測試檔、README 的 capabilities 說明（若有列欄位）一行、PR 說明附歸類表。估計 src 約 +10 行，測試約 200 行（設計時的估計，未與實作比對）。

## 7. 已知限制
1. 新版 Claude 新增的頂層型別（推論：會有）仍會讓指紋變動、twin 再退回，直到有人加進集合；本單不預防。閉集合測試（C-918-12）與 `fingerprint_reading_rev`（§4）只是讓「加進去」有紀律、可偵測，不是自動吞未知。
2. `progress` 的靜默判斷未用真實資料驗證（§2）。若日後發現某個型別帶了閱讀版應有的對話內容，是另一單的缺口。
3. `tool_result` 的盲點沿用 #779 C-8：只變 `tool_result` 時 reading／hash 不變、raw 變；本單不涵蓋。
4. 重新匯出前，含這些型別的舊 session 在新舊匯出者之間指紋不等（§3.2）；沒有 §4 的閘門時要靠協調換版。

## 8. 未決
| 編號 | 誰決定 | 內容 |
|---|---|---|
| J-918-1 | PMO | §4 的 `fingerprint_reading_rev`＋version 20 要不要做（建議做；對外介面新增） |
| J-918-2 | PM | `progress` 先照建議納入；若要更保守，可先加其餘 5 個、`progress` 另案 |
| J-918-3 | PM | 換版安全點與 twin 重新準備的協調（同 #779） |

## 9. 建議的更新文字
`docs/architecture/decisions.md` 新增 D-918-1（本 PR 同步）。`overview.md` 不需要改（沒有新模組、新依賴邊；公開介面的 `fingerprint_reading_rev` 待 PMO 同意、實作合併後再補一行）。
