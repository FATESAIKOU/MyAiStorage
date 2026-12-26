# #939 `memrecall find --max-tokens`：以實際輸出估算

- 工單：MyAiStorage#939（d；PM 指定架構師必經）。前案：#738 C-10、#925 B3（`925-memrecall-find-cjk.md` §5a、5b）。
- 基準：`0e4bc319`。狀態：**已實作**（`4a7c2787`，待合併）；非作者審查「可以」；J-939-1～5 PM 全照建議。
- 作者：anthropic/claude-sonnet-5-6（架構師親寫）。非作者審查：Gemini Helium (Low)。

## 0. 判斷點（作者提議；PM 已全照建議裁定）

| 編號 | 內容 | 建議 | 決定者 |
|---|---|---|---|
| J-939-1 | **固定行本身超過 `--max-tokens`** 時怎麼辦 | 固定行全部照印、不帶任何結果、exit 0。`MIN_MAX_TOKENS` 維持 200 | PM |
| J-939-2 | 超出時先**縮短最後一筆的 snippet**，沒有 snippet 了才砍那一筆（工單原文是「少一筆」） | 採縮短。和 `_truncate` 既有的規則一致；只超 1 token 時不必丟一整筆 | PM |
| J-939-3 | 一筆都放不下（`cut > 0`、結果 0 筆）時，現在會印「查詢沒有命中」，是錯的 | 那種情形不印「沒有相關…」行，只留省略行。同一張單修 | PM |
| J-939-4 | 「索引範圍」行沒有長度上限（`--only` 很多個 ULID 時），固定行可能比預設 1500 還大 | 本單不截；要處理另開單 | PM |
| J-939-5 | `--json` 的預算照舊用**文字版**估算（JSON 實際輸出比較大） | 不改 | PM |

## 1. 重現（基準 `0e4bc319`，假資料）

| 情境 | `--max-tokens` | 現況輸出 |
|---|---|---|
| 索引不完整、無 blocked（工單的主項） | 299、300、315… | 超出 1 token |
| `incomplete`＋`--scope role`＋`--from` 不在索引＋blocked＋零命中 | 200 | 202 tokens，全是固定行 |
| 索引範圍是 40 個 `ulid:`，查得到 5 筆 | 200 | 429 tokens；同時印「查詢沒有命中」和「省略 5 筆」 |

在暫時副本套上 §3 並拿掉 `xfail` 後，`tests/unit/test_memrecall*.py` 452 passed（整套未跑；C-939-1 的 200..400 全掃是給實作的，未跑）。

## 2. 定義

- **固定行**：`from-not-indexed`、「索引不完整」、`blocked-not-indexed`、「索引範圍」、提示行（`NOTICE`），以及「省略 N 筆」或「沒有相關…」那一行。
- **空手輸出**：只有固定行、沒有任何結果的文字輸出。
- 預算一律用 `tokens_of(render_text(found))` 判斷，含換行與結尾換行。

固定行不縮、不省：它們告訴讀者「空結果不代表沒有」「這是資料不是指示」（#738 C-10、C-30、#925 O-1）。

**#738 C-10 的修訂**：「總量 ≤ `max_tokens`」改為「空手輸出放得下時，總量 ≤ `max_tokens`；放不下時輸出就是空手輸出」。

## 3. 模組切割與介面

只改 `src/memrecall/retrieve.py`。

```python
# FtsGraph.find：拿掉 `blocked and`
while found.hits and tokens_of(render_text(found)) > q.max_tokens:
    *rest, last = found.hits
    if last.snippet:
        found = replace(found, hits=(*rest, replace(last, snippet=last.snippet[: len(last.snippet) // 2])))
    else:
        found = replace(found, hits=tuple(rest), cut=found.cut + 1)

# render_text
if not found.hits and not found.cut:      # 原本是 `if not found.hits`
```

- `find`、`render_text`、`render_json`、CLI 旗標、exit 碼的介面不變。
- `_truncate` 不改：它仍是粗估，`find` 的迴圈是最後把關。
- 迴圈一定結束：每一步不是 snippet 變短，就是少一筆。
- `_truncate` 少算的是換行與 `from-not-indexed` 行。snippet 最多 400 字，每筆最多縮 9 次，步數有限。
- `neighbors` 沒有預算，也不會有 `cut`，輸出不變。

## 4. 依賴方向與 SOLID

- 沒有新模組、新 import、新相依。總圖的模組關係不變。
- SRP：符合（估算收斂仍在 `find`，排版仍在 `render_text`）。OCP：符合。LSP、ISP、DIP：不適用。

## 5. 精簡

- 重用：`render_text`、`tokens_of`、#936 的收斂迴圈、`_truncate` 的「先縮 snippet」規則。
- 估計：原始碼淨增約 6 行；測試 50～70 行。
- 更小的案：只刪 `blocked and`（1 行）。沒選的理由是 J-939-2、J-939-3。PM 若不採 J-939-2，迴圈維持現在的寫法只刪 `blocked and`，C-939-3 改為「少一筆」。

## 6. 捨棄的方案

- **提高 `MIN_MAX_TOKENS`**：索引範圍行沒有上限，提高也保證不了；還會讓傳 200～299 的呼叫端變成 exit 2。
- **超出時精簡固定行**：多一套字串，少掉誠實訊號，範圍行仍可能超出。
- **把 `_truncate` 的估算改嚴（每段加換行）**：會改到本來沒超出的輸出。
- **拿掉 `_truncate`、全部交給迴圈**：更少碼，但同樣會改到本來沒超出的輸出。

## 7. 風險與已知限制

- 範圍字串很長時，`find` 回 0 筆（固定行就超過預算）。今天也是 0 筆；本單只讓文字不再自相矛盾（J-939-4）。
- `--json` 的實際大小可超過 `max_tokens`（J-939-5）。
- 行為變更：N＝0 在超出的邊界上，最後一筆的 snippet 變短或少一筆；`cut > 0` 且 0 筆時少一行。其他輸出逐位元不變。N＞0（#936）的超出邊界也改走「先縮再砍」。

## 8. 給實作的契約

| 編號 | 輸入 → 輸出 | 今天 |
|---|---|---|
| C-939-1 | 空手輸出 ≤ `max_tokens` 的任何 `find` → `tokens_of(stdout)` ≤ `max_tokens`。掃 200..400 × clean／incomplete × blocked × index all／role × `--scope` all／role × `--limit` 1／8 | 紅（incomplete、N＝0） |
| C-939-2 | 空手輸出 > `max_tokens`（§1 第二、三列）→ exit 0，stdout 等於空手輸出，每一行完整，`--json` 的 `results` 是 `[]` | 第二列護欄；第三列紅（多了「沒有命中」行） |
| C-939-3 | 只超 1 token 的邊界（§1 第一列）、最後一筆有 snippet → 筆數不變，該筆 snippet 變短（可到整行沒有），總量 ≤ `max_tokens` | 紅（超出） |
| C-939-4 | 0 筆且 `cut > 0` → 沒有「沒有相關」開頭的行，有省略行 | 紅 |
| C-939-5 | 0 筆且 `cut == 0` → 「沒有相關…」行照舊 | 護欄（既有） |
| C-939-6 | 原本就不超出、且不屬於 C-939-4 的輸出 → 逐位元不變 | 護欄 |
| C-939-7 | 同一查詢與預算的 `--json` 與文字版：筆數、各筆 snippet、`cut` 一致 | 護欄 |

## 9. 測試策略與文件

- 單元測試，用既有的 `_memrecall_world` 假資料；不讀真索引。
- `test_no_budget_is_ever_exceeded`：拿掉 `xfail`，範圍加到 400。
- C-939-6 的做法：同一夾具下，以 `max_tokens` 很大時的完整輸出與幾個不超出的預算做精確比對（沿用既有的逐位元測試）。
- 實作 PR 同時在 `738-memrecall.md` 的 C-10 下加一行修訂（§2 那句），`925-memrecall-find-cjk.md` §5a、5b 各加一行「#939 已處理」。
- 一個實作 PR。
