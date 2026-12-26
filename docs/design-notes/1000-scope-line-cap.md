# #1000 memrecall「索引範圍」行的長度上限

- 工單：MyAiStorage#1000（架構師必經）。前案：#833（範圍行的格式，C-17）、#939（J-939-4、固定行不縮）。
- 基準：`3c91a05d`。狀態：**已實作**（`08682987`、`857bbe50`，待合併）；J-1000-1～3 PM 全照建議。
- 作者：anthropic/claude-sonnet-5-6（架構師親寫）。需非作者審查。

## 0. 判斷點（作者提議；PM 已全照建議裁定）

| 編號 | 內容 | 建議 | 決定者 |
|---|---|---|---|
| J-1000-1 | 上限多少、怎麼算 | 列出的部分 ≤ 200 字元，只列整項（`ulid:` 約 6 項）。整行約 100 tokens | PM |
| J-1000-2 | `--json` 的 `index_scope` 要不要一起截 | **不截**。它是機器讀的欄位（C-17）。代價見 §6-1 | PM |
| J-1000-3 | stderr 的 `index-scope-excludes … (index covers …)` 一樣沒有上限 | 本單不動：它不佔 `--max-tokens` | PM |

## 1. 問題

範圍行原樣印出整個 canonical 字串（`retrieve.py:203`）。`--only` 很多個時，固定行就超過預算，`find` 回 0 筆。

## 2. 輸出格式

canonical 字串長度 ≤ 200：**位元組與今天相同**。

超過時：

```
索引範圍：<前 k 項>,…（共 N 項，只列 k 項；全部見 memrecall status）（範圍外的 session 不在索引裡；空結果不代表全庫沒有相關）
```

- 前 k 項＝依 canonical 既有順序（`role:` 排在 `ulid:` 前），取相連後 ≤ 200 字元的最多整項。
- N＝全部項數。`memrecall status` 照舊印完整範圍。
- **#939 的修訂**：固定行仍不省略；只有範圍行可以縮短清單，且要寫出總數。

## 3. 模組切割與介面

只改 `src/memrecall/retrieve.py`。

```python
SCOPE_LINE_CHARS = 200

def scope_line(index_scope: str) -> str:      # 簽名不變
    if len(index_scope) > SCOPE_LINE_CHARS:   # 單項最長 133 字元，一定列得出至少一項
        kept = index_scope[:SCOPE_LINE_CHARS + 1].rsplit(",", 1)[0]
        ...
```

- `header_lines` 是唯一呼叫處，所以 `find`、`neighbors`、`_truncate` 的估算一起生效。
- `Scope.canonical()`、索引裡存的值、`render_json`、CLI 旗標、exit 碼不變。
- `README.md` 講「索引範圍」的那一段補一句：太長時只列前幾項並註明總數。

## 4. 依賴方向與 SOLID

- 沒有新模組、新 import、新相依；總圖不變。
- SRP：符合（排版仍在 `retrieve`，`scope` 不管顯示）。OCP：符合。LSP、ISP、DIP：不適用。

## 5. 精簡

- 重用：canonical 的逗號分隔與排序、`status` 當完整清單的出口。不加旗標。
- 原型：原始碼增約 7 行。測試估 40 行。
- 更小的案：只印項數、一項都不列（約 3 行）。沒選：讀者看不出範圍是哪個 role。
- 捨棄：提高 `--max-tokens` 預設（沒有上限可言）；只在超出預算時才縮（輸出隨預算變，估算要多一輪）。

## 6. 風險與已知限制

1. `--json` 仍帶完整字串，很長的 `--only` 會讓 JSON 很大（#939 J-939-5：JSON 的預算用文字版估）。
2. 沒列出的項目，讀者要看 `memrecall status` 才知道。
3. `decisions.md` 表尾和 #999 的 D-999-1、#1002 的 D-991-1 可能衝突，保留各列即可。
4. 長範圍加上接近下限的 `--max-tokens`（200），`find` 仍回 0 筆：固定行約 193，放不下任何一筆。預設 1500 不受影響。

## 7. 給實作的契約

| 編號 | 輸入 → 輸出 | 今天 |
|---|---|---|
| C-1000-1 | canonical ≤ 200 字元（含恰 200）→ 範圍行與今天逐位元組相同 | 護欄 |
| C-1000-2 | 201 字元以上 → §2 的格式；列出的是原字串的整項前綴、≤ 200 字元、不能再多放一項；N、k 正確 | 紅 |
| C-1000-3 | 1000 個 `ulid:`，或 3 個 128 字元的 `role:` → `tokens_of(scope_line(s)) ≤ 110` | 紅 |
| C-1000-4 | 索引範圍 1000 個 `ulid:`、預設 `--max-tokens` → `find` 有結果，輸出 `tokens_of ≤ 1500` | 紅 |
| C-1000-5 | 同 4：`--json` 的 `index_scope` 是完整字串；`neighbors` 的文字輸出用同一行 | 護欄／紅 |
| C-1000-6 | #939 的超長固定行檢查分兩條：`test_c939_2_and_4_oversized_fixed_lines` 走 render 層（`_truncate` 給小預算，再 `render_text`），`test_c939_4_cli_all_hits_cut` 走 CLI（`--max-tokens 200`）。兩條都要固定行全印、0 筆、`cut` 5。限長後有省略行時固定行約 193，CLI 湊不出超過 200（`--from` 不在索引時沒有命中，`cut` 是 0），所以超預算那一面只在 render 層驗 | 改測試 |

## 8. 測試策略

- 單元測試；C-1000-1～3 直接測 `scope_line`，4、5 沿用既有的 `set_meta(SCOPE_META, …)` 夾具。
- 原型（暫時副本）跑 `tests/unit/test_memrecall*.py`：457 passed、1 failed，就是 C-1000-6 那一條（整套未跑）。
- 一個實作 PR。
