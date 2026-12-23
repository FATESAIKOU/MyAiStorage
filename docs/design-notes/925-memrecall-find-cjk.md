# 925：`memrecall find` 對中文（CJK）查詢幾乎必 0 命中——查詢組法（A 段）與「節點有、全文沒有」的成因（B 段）

狀態：設計 v1（作者模式，架構師親寫；待非作者審查）。作者模型：claude-sonnet-5-5。基於 origin/main bd225343 的讀碼與**假資料**重現（repo 公開：設計與測試只用假資料，不放真的查詢或 session 內容；證據檔在 repo 外 `MyAiStorage-team/` 的 `probe925/`）。背景：#925（G2 驗收；PMO 12-23 追加第二個原因）、#738 設計 `docs/design-notes/738-memrecall.md`、#833。

## 0. 結論（最前面）

1. **A 段（CJK 查詢組法）不動介面**：參數、輸出欄位、JSON 鍵、exit 碼、`check_query` 都不變；純英文（無 CJK）查詢走**原本的** `match_expr`，行為逐位元不變。只改「含 CJK 的查詢怎麼組成 FTS5 表達式與怎麼篩」。
2. **B 段（節點有、全文沒進 FTS；status 仍說索引完整）要等 C 台唯讀證據**（指令清單已交 PM：`MyAiStorage-team/925-readonly-cmds.md`）。讀碼的**最可能成因（推論，未驗）**是 credscan 命中的 `blocked` 節點：節點與邊保留、`chunks`／`chunks_fts` 被刪、標題隱藏；`status` 的「索引完整」只看 `unindexed==0`，不看 `blocked`。**若要讓 `find`／`status` 對此誠實，需要新增輸出（一行文字＋JSON 欄位），是對外介面變更，標「需 PMO 裁定」（§9 J-925-3）。**
3. **不在本單**：`status` 的 blocked 明細（列 session id＋固定原因碼）——PM 另開單。
4. 兩段不互等，各一個 PR；A 段可以先做。

## 1. 現況與重現（假資料）

`src/memrecall/retrieve.py` 的 `match_expr(text)`：`text.split()` 後只留長度 ≥3 的詞、每個詞包成引號 phrase、以 `AND` 串起；沒有任何詞 ≥3 字元時，整段文字當成**一個** phrase。索引是 `chunks_fts`（`tokenize='trigram'`，`store.py`），`fts_scored` 用 `MATCH` 加 `bm25` 排名。`MIN_QUERY_CHARS = 3` 只用在 `check_query`（`len(text.strip()) < 3` 回 exit 2）。

重現：副本內建記憶體 SQLite（3.45.1），`chunks_fts` 與生產同 schema，放 6 段**假**文（中文、英文、中英混合各幾段），直接跑 `match_expr` 與 `MATCH`（`probe925/probe.py`，原樣輸出）：

```
'上傳器的重試改成停放為什麼'          -> "上傳器的重試改成停放為什麼"                    -> []
'capabilities fingerprint 欄位版本'  -> "capabilities" AND "fingerprint" AND "欄位版本"  -> ['C']
'停放 重試'                          -> "停放 重試"                                    -> []
'twin 切換 退回'                      -> "twin"                                         -> ['B', 'C']
'今天天氣 deploy 順利嗎'              -> "今天天氣" AND "deploy" AND "順利嗎"            -> []
'重試改成停放'                        -> "重試改成停放"                                  -> ['A']
```

解讀：
- **長句**：中文沒有空白，整句成為一個 phrase，要求索引內有**同一段連續字串**；改一個字或多問一句（「為什麼」）就 0 命中。最後一列證明：文字真的連續存在時是命中的，所以不是索引壞。
- **中英多詞**：每個 ≥3 字元的詞都 AND；中文詞整個當 phrase，措辭稍有不同就整體 0 命中。
- **2 字元中文詞**：`len(w) >= 3` 把它丟掉（第 4 列的「切換」「退回」被靜默丟棄）；全都是 2 字詞時（「停放 重試」）退到整段當 phrase，內含空白，也湊不出任何連續字串。trigram 的 `MATCH` 對不足 3 字元的 phrase 本來就不命中，所以 2 字詞無法用 FTS 查。
- 結論：工單的初步原因屬實（AND of 長 phrase；2 字被丟）。

## 2. A 段設計：含 CJK 的查詢

### 2.1 單位（unit）切分

只對**含 CJK 字元**的空白分隔詞（term）改行為；不含 CJK 的 term 與純英文查詢完全照舊。

- CJK 判定：Hiragana／Katakana（U+3040–30FF）、CJK Unified Ideographs 與 Ext-A（U+3400–4DBF、U+4E00–9FFF）、Hangul（U+AC00–D7AF）、CJK Compatibility Ideographs（U+F900–FAFF）。
- 含 CJK 的 term 先以 `\w+` 取出連續的文字／數字 run（標點、全形符號、引號把 run 切開，所以**窗口不會跨過標點**）。對每個 run：
  - run 含 CJK 且長度 ≥3：取**每個 3 字元滑動窗口**（`run[i:i+3]`）當 FTS 單位（trigram 索引本來就是 3 字元，窗口＝索引的最小匹配單位）；
  - run 含 CJK 且長度 ＝2：**2 字單位**（FTS 查不到，§2.3）；
  - run 不含 CJK 且長度 ≥3：整個 run 當一個 FTS 單位（混合 term 裡的英文詞）；
  - 其餘（1 字元、空）忽略。
- FTS 單位去重並保序；**上限 `MAX_UNITS = 24`**：超過時以等距取樣（保留第一個與最後一個）。2 字單位上限同樣 24。
- 沒有任何單位（例如全是 1 字元）→ 退回**舊行為**（整段文字一個 phrase），所以不會比現在更差。

### 2.2 匹配：OR 取候選、以「命中單位比例」篩

AND 對長句太嚴（一個字不同整句落空）；純 OR 對常見窗口太鬆（「我們的」「是不是」會撈回無關段落）。做法：

1. **候選**：FTS 單位以 `OR` 串成 `MATCH` 表達式（每個單位仍是引號 phrase，引號內的 `"` 雙寫，所以 `AND`／`NEAR`／`*` 等字樣在引號內無意義），`ORDER BY bm25 LIMIT CANDIDATE_CAP`（`CANDIDATE_CAP = 500`）。
2. **篩**：對每個候選 chunk，數有幾個單位以**子字串**出現在 chunk 文字（`unit.casefold() in text.casefold()`；trigram 索引本來就是子字串匹配，等價）。設單位總數 n，**需要命中 `need(n)` 個**：

   ```
   need(n) = n            若 n ≤ 2
           = max(2, ceil(n / 2))   若 n ≥ 3
   ```
   n=1→1、2→2、3→2、4→2、5→3、11→6、24→12。理由：≤2 個單位時證據薄，必須全中；之後至少兩個、至少一半。**至少 2 個命中**避免單一常見窗口造成雜訊；**一半**讓「措辭稍有不同的整句」仍能命中（假資料：11 個窗口的長句命中其中 8 個）、同時讓不相關的句子落在門檻之下。
3. **同一 session 多個 chunk**：取命中單位最多（再比 bm25）的那一個；`snippet` 用它。
4. **分數**：`score = 1.0 + coverage + max(0, -bm25)`（`coverage = 命中單位 / n`），讓覆蓋率高的排前面；之後的圖展開、折疊、截斷與英文路徑相同。

### 2.3 2 字元中文詞

- **有 FTS 單位時**（查詢裡還有 ≥3 字元的詞或窗口）：2 字詞**只當加分、不當條件**（命中就 `+0.5/n` 分）。理由：這是今天的行為（2 字詞被忽略），所以「英文詞＋幾個 2 字中文詞」不會因多問而變成 0 命中（假資料：`twin 切換 退回` 仍回含 `twin` 的 session，與現在相同）。
- **只有 2 字詞時**（例如「停放 重試」）：用後備 `LIKE`（`instr(lower(text), lower(?))>0`）掃 `chunks` 表（非 FTS；`LIMIT CANDIDATE_CAP`），門檻同 `need(n)`（2 個詞＝都要出現）。**不新增索引**。成本：全表掃描，假資料 3 萬 chunk×約 800 字約 0.4 秒（`probe925/perf.py`，**合成資料、非真實分佈，未在真索引量測**）；索引小時可忽略。
- **單獨一個 2 字詞**（例如「重試」）：`check_query` 的 `MIN_QUERY_CHARS = 3` 仍擋下（exit 2、同一句提示）。**MIN_QUERY_CHARS 的角色不變**：它擋「總長度不足」的輸入，不是 FTS 的限制；A 段不放寬它，因為放寬等於把某些查詢的 exit 碼由 2 變 0（介面行為變更）。這是 J-925-1，PM 可決定要不要另案放寬。

### 2.4 效能與上限
- FTS 表達式最多 24 個單位（約 24×(3 字＋引號＋` OR `) < 400 字元）；候選上限 500；篩選在 Python 做、500×24 次子字串比對，可忽略。
- 假資料 3 萬 chunk：32 個窗口的長句約 0.5 秒（`MAX_UNITS=24` 會更快）；常見字窗口的短查詢約 0.1 秒。**未量真實索引**；若實作時量到 >2 秒再調 `CANDIDATE_CAP`。
- `title_matches`（標題子字串）不變，繼續用整段查詢文字。

### 2.5 英文不退步
無 CJK 的查詢（含 `needle`、`a b`、`skill-effect`、帶引號者）走**原本的** `match_expr`（逐位元不變）與原本的 `fts_scored`；含 CJK 的查詢才走新路徑。既有 `tests/unit/test_memrecall_retrieve.py` 等 find 測試全不改、保持綠。

### 2.6 模組切割與依賴
- `retrieve.py`：新增純函式 `query_units(text) -> Units`（`fts: tuple[str, ...]`、`short: tuple[str, ...]`、`has_cjk: bool`）、`need(n) -> int`、`coverage(chunk, units) -> int`；`match_expr` 不動；`FtsGraph._find` 依 `units.has_cjk` 選路徑。
- `store.py`：新增 `fts_candidates(match: str, cap: int) -> list[tuple[ulid, seq, text, bm25]]` 與 `like_candidates(terms, cap) -> list[tuple[ulid, seq, text]]`；`fts_scored`、`fts_hits` 不動。
- 依賴方向不變（`retrieve → store`，`tests/unit/test_memrecall_deps.py` 的邊不變）。不新增模組、環境變數、參數。
- SOLID／精簡：切分與門檻是純函式（可單測）；`store` 只管取候選；沒有新抽象。略過項：詞典斷詞（jieba 等）、字元 bigram 索引、重建索引（兩者都要改索引格式，不在本單）。

## 3. 契約（C-925-n；每條可測、可轉紅）

測試檔 `tests/unit/test_memrecall_find_cjk_925.py`（新），首行 `import _guard`；資料全是**假**文，用 `_memrecall_world` 的假 agora 與 `store.replace_chunks` 建索引；純函式（`query_units`、`need`）直接單測。既有 memrecall 測試不改。

- **C-925-1（長句）**：索引有一段含「上傳器的重試改成停放」的 chunk；查詢「上傳器的重試改成停放為什麼」（無空白）→ find 命中該 session。**轉紅**：讓含 CJK 的查詢仍走舊 `match_expr` → 紅。
- **C-925-2（中英多詞）**：chunk 含 `capabilities`、`fingerprint` 與「欄位」；查詢 `capabilities fingerprint 欄位版本` → 命中（舊行為 0 筆）。**轉紅**：把 `need` 改成 `n`（AND 語意）→ 紅。
- **C-925-3（2 字詞）**：兩個 chunk 分別含「停放」「重試」；查詢 `停放 重試`（5 字元，通過 `check_query`）→ 只命中**兩詞都含**的 chunk。**轉紅**：拿掉 LIKE 後備 → 紅（0 筆）。
- **C-925-4（不相關仍 0 筆）**：對含「今天天氣很好，我們去公園散步」「記憶層的索引…」等假文的索引，查詢 `我們今天去公園吃飯`（只有零星窗口重疊）、`明天的會議在哪裡舉行`、隨機不相關中文 → 都是 0 筆。**轉紅**：把 `need` 改成 1 → 第一條回 1 筆 → 紅。
- **C-925-5（門檻表）**：`need(1..5, 11, 24) == [1,2,2,2,3,6,12]`；邊界行為測：n=4 的查詢，chunk 命中 1 個單位不出現、命中 2 個出現。**轉紅**：改動 `need` 任何一格 → 紅。
- **C-925-6（英文逐位元不變）**：參數化 `needle`、`a b`、`foo bar`、`skill-effect`、`say "hi"`、`ab cd`：`retrieve.match_expr(text)` 與改前輸出相同，且 find 對它們走舊路徑（spy `fts_candidates` 不被呼叫）。**轉紅**：讓無 CJK 查詢也進新路徑 → 紅。
- **C-925-7（單位上限與等距取樣）**：200 字連續中文 → `len(units.fts) <= 24`，含第一個與最後一個窗口；MATCH 表達式不拋例外。**轉紅**：移除上限 → 紅。
- **C-925-8（標點切 run）**：`上傳器，重試改成停放？` → 沒有任何單位含「，」或「？」；且「上傳器」「重試改成停放」各自產生窗口。**轉紅**：不以 `\w+` 切 run → 紅。
- **C-925-9（引號與保留字）**：查詢含 `"`、`AND`、`NEAR`、`*` 的中英混合句不使 FTS5 丟 `sqlite3.OperationalError`（find 回 0 筆或有命中，不是 exit 3）。**轉紅**：不雙寫引號 → 紅。
- **C-925-10（排序）**：兩個 session，一個命中 8／11 個單位、一個命中 6／11，前者排前。**轉紅**：移除 coverage 加分 → 順序可能反轉（用 bm25 刻意相反的假資料構造）→ 紅。
- **C-925-11（2 字詞只是加分）**：`twin 切換 退回`（FTS 單位只有 `twin`）→ 回含 `twin` 的 session（與改前相同）；含「切換」者分數較高。**轉紅**：把 2 字詞當必要條件 → 紅。
- **C-925-12（候選上限）**：`CANDIDATE_CAP` monkeypatch 成 2，匹配 chunk 5 個 → store 只被要求 2 筆（spy `LIMIT`），結果不超過上限、不拋例外。**轉紅**：忽略 cap → 紅。
- **C-925-13（無單位退回舊行為）**：`的 了 是`、`ab cd`（無可用單位）→ 與改前相同（整段一個 phrase，不拋例外）。**轉紅**：無單位時回空表達式 → 紅（FTS 語法錯）。
- **C-925-14（介面不變）**：`find --json` 的鍵集合與改前相同（既有測試）；`check_query` 對 2 字元輸入仍 exit 2 並給原提示；`--scope`／`--from`／`--hops` 行為不變（既有測試保持綠）。**轉紅**：改 `MIN_QUERY_CHARS` → 既有測試紅。

## 4. PR 切分
- **PR-A**（本設計的實作）：`retrieve.py`（`query_units`、`need`、`coverage`、`_find` 分流）、`store.py`（兩個候選函式）、新測試檔；估計 src 約 +90 行、測試約 250 行（設計時的估計，未與實作比對）。完成判準：C-925-1～14 各有測試且各轉紅過一次；`uv run pytest tests/unit/test_memrecall*.py` 全綠；PR 說明附假資料重現的前後輸出；實作前先對全套 grep `match_expr`、`fts_scored`、`MIN_QUERY_CHARS`，完成前跑 memrecall 全組。
- **PR-B**：視 §8 的證據另開；與 PR-A 不互等。

## 5. 已知限制（A 段）
1. 門檻是啟發式：措辭差異大的改述（同義詞、不同斷詞）仍 0 命中；它只救「同一段文字的部分重疊」。真正的語意查詢要另外的機制（不在本單）。
2. 候選以 bm25 取前 500 再篩：極常見窗口的查詢可能漏掉高覆蓋率但 bm25 低的 chunk（推論；假資料構造的 `common_chars` 例子會回很多筆，是合成資料的人為效果，未在真資料驗證）。
3. 2 字詞的 `LIKE` 後備是全表掃描，大索引的成本未量測。
4. 簡繁、全半形、同音字不處理。
5. 以 3 字元窗口取樣上限 24：很長的查詢只取樣，可能漏掉尾段；這是刻意的成本上限。

## 6. 風險與未決
| 編號 | 誰決定 | 內容 |
|---|---|---|
| J-925-1 | PM | 單獨一個 2 字中文詞（`重試`）要不要放寬 `MIN_QUERY_CHARS`（會把這類查詢的 exit 碼由 2 變 0）。建議本單不做 |
| J-925-2 | PM | `need(n)` 的 ½ 比例與 ≥2 的下限（我的建議；假資料驗證，真資料未驗；實作 PR 可用 PMO 同意的非私人樣本再校準） |
| J-925-3 | **PMO** | **B 段的輸出誠實性是否要新增輸出（見 §8）——對外介面變更，需 PMO 裁定** |

## 7. 與既有設計的關係
#738 §3.3 的「title 不在 FTS」、§3.4 的角色樹、C-1～C-30 不動；#833 的索引範圍不動；本單不改索引格式、不要求重建索引。

## 8. B 段：節點有、全文沒進 FTS；status 仍說索引完整

**事實（讀碼）**：
- `indexer._index_one`：body 或 title／tags 經 credscan 命中 → `store.drop_chunks`（同時刪 `chunks` 與 `chunks_fts`）＋ `upsert_node(state='active', block_reason=<型樣名=次數>, …)`；節點、邊、角色保留，標題、tags、relation 不存。這樣的節點只能經圖展開（`neighbors`、`--hops`）出現，不可能被 `find` 的 FTS 命中；`Hit.blocked` 時標題顯示 `(blocked)`。
- `status`（`cli.py`）：標頭是 `索引完整`／`索引不完整`，只看 `unindexed_count > 0`；`blocked_count` 是另一行。**所以「status 說索引完整」與「有節點全文沒進索引」在設計上同時成立**，不是壞掉。
- `find` 沒命中時印「沒有相關結果（索引可用，查詢沒有命中；這不是記憶層故障）」——對 blocked 的 session 這句話是**誤導**：相關內容可能就在被擋的 session 裡。
- 另兩個可能的成因（較不可能，需 C 台證據排除）：(a) `chunk_text(body)` 產生 0 個 chunk（空白 body）→ 節點 active 但沒有全文；(b) `replace_chunks` 交易失敗 → `unindexed／write_failed`（這會被 `unindexed_count` 計入，與 C 台「unindexed 0」不符）。

**推論（未驗）**：C 台 `blocked 2` 就是那兩個舊 session（credscan 命中；原因碼只有型樣名與次數，不含內容）。要驗證：§0 的唯讀指令（每節點 `chunks`／`fts_rows` 筆數、`block_reason` 分佈、三個詞在 `chunks_fts`／`chunks`／`nodes.title` 的筆數）。**證據回來前不實作 B；索引是現場證據，不可 index／重建。**

**若證實是 blocked**（設計草案，**需 PMO 裁定**，因為新增輸出）：
- B-1：`find` 在文字輸出多一行 `blocked-not-indexed N`（僅當 N>0）與 JSON 多一個 `blocked_count`，說明「N 個 session 因疑似憑證不索引全文，結果可能不含它們」；沒命中的那句話在 N>0 時改為不下「查詢沒有命中」的結論。
- B-2：`status` 標頭在 `blocked_count>0` 時多一行提示（不改標頭字樣「索引完整」，避免破壞消費者）。
- B-3：不在本單：blocked 明細（session id＋原因碼）。
- 契約草案：C-925-B1（blocked>0 時 find 文字輸出含該行、JSON 含 `blocked_count`，N=0 時兩者都不出現＝與改前逐位元相同）；C-925-B2（status 多一行僅在 N>0）；C-925-B3（`neighbors` 不變）。轉紅：忘記 N=0 的分支 → 既有輸出測試紅。
- 不改的選項（零介面變更）：只在 PR／文件說明「blocked 的 session 不在全文索引」，由使用者看 `status`；缺點是 find 仍誤導。**這兩個選項請 PMO 裁定。**

## 9. 建議的更新文字
`docs/architecture/decisions.md` 新增 D-925-1（本 PR 同步）：含 CJK 的 find 查詢改為 3 字元窗口 OR＋命中比例門檻、2 字詞 LIKE 後備、純英文路徑不變、介面不變。`overview.md` 不需改（沒有新模組或依賴邊）。B 段決定後再補一列。
