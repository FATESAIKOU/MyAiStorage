# 827：Claude 指紋邊界（未知頂層型別、tool_result、capability）

狀態：架構師已核准（claude-sonnet-5-6，2026-12-24；§1、§2、§4、§5 由架構師改寫），非作者審查通過（claude-sonnet-5-5），其低項措辭已修。只寫設計，未改程式。作者模型：claude-haiku-5-5（effort 未知）。
前案：#779（`pr-link`，`docs/design-notes/779-silent-metadata-fingerprint.md`）、#918（6 個頂層型別與 `fingerprint_reading_rev`，`docs/design-notes/918-claude-silent-types.md`，已合併於 HEAD）。

## 0. 先校正前提

工單寫於 #918 之前。現在 HEAD 已經：
- `_SILENT_TYPES` 含 `pr-link`，並已加入 `file-history-snapshot`、`file-history-delta`、`custom-title`、`agent-name`、`permission-mode`、`progress`（`src/agora/agents/claude.py:58`）。所以工單說的「在 824eb62b 仍產生 `[skip X]`」已不適用於 HEAD。
- `capabilities.version` 為 20，並有整數欄位 `fingerprint_reading_rev: 2`（`src/agora/fingerprint.py:21-28`）。所以「沒有可機器判讀的版本」的前提也已不成立。
- 已跑 `tests/unit/test_claude_fingerprint_779.py` 與 `_918.py`：43 passed（exit 0）。

下面三題的結論都以 HEAD 為準。

## 1. 未知頂層型別：型別集合，還是版本化指紋？

**結論：維持型別集合＋rev（#918 的做法），不改成版本化指紋。未知型別維持 `[skip X]`，會進指紋。**

理由：
- 版本化指紋（只對真 `user`／`assistant` 內容雜湊）會改掉**每一個既有 Claude body 的 hash**，等於所有已存 session 的 twin 比對都要重來，還需要雙版本協商。相容代價遠大於集合做法。
- 集合做法的代價只有一次性：已存 body 不動，重新匯出後指紋變一次再穩定（#918 §0.2 已接受）。
- 未知型別進指紋是**偏安全的失敗**：twin 會誤退（拒絕切換），不會誤放行。這個方向不應反轉。
- 不採「預設靜默所有頂層型別」：未知內容會被悄悄吞掉（#779 C-5 的原則）。

**真機證據（已有，本單不再要求統計）**：

- PR #920 的歸類表：4 個 Claude session 檔，只計數。`file-history-snapshot` 75 行、`file-history-delta` 3、`custom-title`／`agent-name`／`permission-mode` 各 134、`progress` 0、`file-history` 0；帶 user／assistant `message` 的行數全為 0。
- MLP#3098 的 w5 唯讀摘錄（只有型別與時間戳；單一案例）：最後的對話行之後、重新打開之前寫入的是 `cost-state`、`last-prompt`、`custom-title`、`agent-name`、`mode`、`permission-mode`、`atis-latch`、`pr-link`、`file-history-snapshot`，全部已在 `_SILENT_TYPES`。
- 仍未驗：`progress` 的靜默判斷（沒看到任何一行）；上述兩份都不是所有版本的完整型別分布。

**之後若升版後仍回退**：只取該 session 檔的型別名與次數（操作員唯讀執行，不印內容與路徑），再與 `_SILENT_TYPES` 比對。

```bash
python3 -I -c '
import collections, json, sys
c = collections.Counter()
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    try:
        c[str(json.loads(line).get("type"))] += 1
    except (ValueError, AttributeError):
        c["(unparsed)"] += 1
for name, n in c.most_common():
    print(name, n)
' <session.jsonl>
```

新的未知型別維持 `[skip X]`（twin 誤退，不誤放行），另開 d 單依證據加入並升 rev。

**介面**：不變。`_SILENT_TYPES` 與 `fingerprint_reading_rev` 的規則（改集合必須 +1 rev）沿用 #918。

**契約（現有測試已覆蓋，不新增）**：
- C-827-1：新增型別只要不帶 message，正文與 hash 不變；已由 `test_c918_1_*` 覆蓋。
- C-827-2：未知型別（例如 `zzwidget`）仍 `[skip zzwidget]` 並改變 hash；已由 `test_c918_4_*` 覆蓋。
- C-827-3：近似名稱（`progress2`、`Progress`）仍為未知；已由 `test_c918_5_*` 覆蓋。

## 2. tool_result 要不要擋？

**結論：不另外擋。維持 #779 C-8（只變 tool_result 時 raw 變、閱讀版與 hash 不變），明寫為已知缺口。**

缺口的範圍（讀 `claude._block_lines`，並用合成行實測 `_assistant_lines`／`_user_lines`）：

- **新的工具呼叫會擋**：assistant 的 `tool_use` 產生 `[tool] <名稱> <參數摘要>` 行，進閱讀版與 hash；之後的 assistant 回覆文字也是。
- **不會擋**：準備指紋時 `tool_use` 已在閱讀版裡，之後只補寫它的 `tool_result`（例如晚到的結果、或使用者對提問工具的回答），且沒有任何後續 assistant 文字或工具呼叫。
- 同類、設計上就不進閱讀版的內容也不會擋：`thinking`／`redacted_thinking` 區塊（README 已說明），以及 `_SILENT_TYPES` 的行。本單只處理 `tool_result`。

理由：

- 要涵蓋這個情形，得讓 tool_result 進閱讀版（所有含工具呼叫的 Claude body 重匯出後 hash 改變），或另設第二種指紋（新介面、sidecar 要改、舊指紋不可比）。為了這個窄缺口不划算。
- MLP#3098 的案例中，關閉前後沒有寫入任何 `user` 行（tool_result 屬 `user` 行）。單一案例，不能推到所有情形（推論）。

**回覆 MLP#2663「新工具結果仍擋下」**（該單已關，由 PMO 轉 MLP）：

> 新的工具呼叫與其後的回覆文字會改指紋、會擋下。工具呼叫的結果不擋：準備時已存在的工具呼叫，之後只補上結果、沒有任何後續回覆文字或工具呼叫，指紋不變。agora 指紋不涵蓋工具結果內容，也不涵蓋 thinking 與簿記型別（MAS#827）。若 MLP 認為這個情形必須擋，請另開單，說明實際情境。

**契約**：
- C-827-4：`test_claude_fingerprint_779.py::test_c8_tool_result_changes_raw_not_reading` 保持綠色，直到有新設計取代它。

## 3. capability 欄位名，要不要升版號？

**結論：不新增欄位，也不再升版號。直接使用 HEAD 已有的 `fingerprint_reading_rev`（整數，目前為 2）。**

理由：
- `fingerprint_reading_rev` 已由 #918 加入，PMO 已同意（`docs/architecture/decisions.md:156`）。它描述「執行中的 agora 讀哪一版型別集合」，rev 2 表示已包含 `pr-link` 與 6 個簿記型別。
- `fingerprint_stable` 只表示「有穩定指紋」，不能分辨集合版本，所以不足以判斷修正是否存在。
- 消費者（MLP 暫代）應改讀 `fingerprint_reading_rev >= 2`，取代讀私有常數。
- 注意：rev 描述的是**讀**的一側。寫入端是否已重新匯出，仍需依 #918 的協調換版（同一 twin 操作的準備、關閉、驗證使用同一版匯出者）。capability 不能取代換版。

**介面**：`capabilities` 已存在 `fingerprint_reading_rev`（整數，1＝#779，2＝#918；欄位不存在＝更早）。欄位名不變。

**契約（現有測試已覆蓋）**：
- C-827-5：`test_c918_11_capabilities_carry_the_reading_rev` 固定 rev 欄位存在且為 2。
- C-827-6：`test_c918_12_the_silent_set_and_its_rev_agree` 強制集合與 rev 的對照表一致。

## 4. 裁決

1. 型別集合＋rev；未知型別維持 `[skip X]`。
2. tool_result 不擋，缺口如 §2；MLP#2663 的回覆文字見 §2。
3. 不新增 capability；消費者讀 `fingerprint_reading_rev >= 2`。
4. 不需要向 PMO 要真機統計（§1 已有證據）。

## 5. 本單範圍

- 只做文件收尾：本設計檔與 `docs/architecture/decisions.md` 的 D-827-1。不改程式、測試；README 已說明閱讀版不含 tool result 與 `fingerprint_reading_rev`。
- 此文件 PR 合併後 #827 即可關。MLP 端改讀 `fingerprint_reading_rev`、升版後的實機切換驗證屬 MLP（MLP#3098），不擋本單。

## 6. 結構檢查

- 模組、介面、依賴方向：不變；無新程式。SOLID：無新抽象，不適用逐項違反。
- 精簡：重用 #918 的集合與 rev；估計實作與測試行數 0。
