# 925：`memrecall find` 對中文（CJK）查詢幾乎必 0 命中——查詢組法（A 段）與「節點有、全文沒有」的成因（B 段）

狀態：設計 v2（作者模式，架構師親寫；依 REVIEW-926 修訂；PMO 已裁定 B1／J-925-3／J-925-4，見 §6）。作者模型：claude-sonnet-5-5。基於 origin/main bd225343 的讀碼與**假資料**重現（repo 公開：設計與測試只用假資料，不放真的查詢或 session 內容；證據檔在 repo 外 `MyAiStorage-team/` 的 `probe925/`）。背景：#925（G2 驗收；PMO 12-23 追加第二個原因）、#738 設計 `docs/design-notes/738-memrecall.md`、#833。

## 0. 結論（最前面）

1. **A 段（CJK 查詢組法）不動介面**：參數、輸出欄位、JSON 鍵、exit 碼、`check_query` 都不變；純英文（無 CJK）查詢走**原本的** `match_expr`，行為逐位元不變。只改「含 CJK 的查詢怎麼組成 FTS5 表達式與怎麼篩」。
2. **B 段的成因已由 C 台只讀證據確認（§8.1）：`agora.credscan` 的 `sk-key` 樣式沒有左邊界，被 `task-…`／`desk-…` 之類的詞誤中（假資料重現，§8.2），整份 session 內文被擋、不進 `chunks`／`chunks_fts`；節點與 neighbors 仍在，`status` 的「索引完整」只看 `unindexed==0`。** 修法：樣式改成「`sk-` 前面剛好是完整的 `task-`／`desk-`／`disk-`／`risk-`／`mask-` 的前兩字（`ta`／`de`／`di`／`ri`／`ma`，且再往前不是英數字）時，才要求 body 含『大寫＋數字』或連續 ≥20 個英數字；**其餘一律照舊擋**（含各種黏連）」（PR-B1，不改介面；**PMO 第二輪裁定，J-925-6**）；已被擋者回補用 `agora.credscan --rules-rev`（**PMO 已同意，J-925-4**）；`find`／`status` 對 blocked 誠實採 O-1（**PMO 已同意，J-925-3**）。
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

**純英文查詢（沒有任何 CJK 字元）完全照舊**（原 `match_expr`）。**查詢含 CJK 時**（REVIEW-926 低-3，與 C-925-2／11 一致）：所有 ≥3 字元的單位都進 OR——含 CJK 的詞依下面規則切；**不含 CJK 的空白分隔詞若 ≥3 字元，整個詞（不再切分，`skill-effect` 仍是一個詞）當一個 FTS 單位**。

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
- **只有 2 字詞時**（例如「停放 重試」）：用後備 `LIKE`（`instr(lower(text), lower(?))>0`）掃 `chunks` 表（非 FTS），**`ORDER BY ulid DESC, seq LIMIT CANDIDATE_CAP`**（ULID 依時間排序＝新的優先；排序必須確定，否則超過上限時取到哪 500 筆不固定，REVIEW-926 低-4），門檻同 `need(n)`（2 個詞＝都要出現）。**不新增索引**。成本：全表掃描；作者在合成資料（3 萬 chunk×約 800 字）上量到約 0.4 秒（`probe925/perf.py`），**非真實分佈；審查者沒有重現這個數字，視為未驗**；索引小時可忽略。FTS 候選的 `ORDER BY` 同樣補成 `bm25, ulid, seq`（與現有 `fts_scored` 一致）。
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
- **PR-B1／B2／B3**：見 §8.7；與 PR-A 不互等，A 先（12-25 期限）。

## 5. 已知限制（A 段）
1. 門檻是啟發式：措辭差異大的改述（同義詞、不同斷詞）仍 0 命中；它只救「同一段文字的部分重疊」。真正的語意查詢要另外的機制（不在本單）。
2. 候選以 bm25 取前 500 再篩：極常見窗口的查詢可能漏掉高覆蓋率但 bm25 低的 chunk（推論；假資料構造的 `common_chars` 例子會回很多筆，是合成資料的人為效果，未在真資料驗證）。
3. 2 字詞的 `LIKE` 後備是全表掃描，大索引的成本未量測。
4. 簡繁、全半形、同音字不處理。
5a. **既有問題（非 #925 引入；已開 #939）：`--max-tokens` 在特定組合會超出約 1 token**。#738 C-10 寫「總量 ≤ `max_tokens`」，但 `FtsGraph._truncate` 的預算是 `max_tokens` 減標頭（`"\n".join` 整串一次）減 cut 行、各筆再各自以 `tokens_of`（4 個 ASCII 字元 1 token、其餘字元各 1 token，**各片段各自向上取整**）扣除，**沒有計入片段之間的換行字元**；實作者在 #936 發現 origin/main 在「`incomplete`、無 blocked」時就會超出 1 token（測試以 xfail 記錄）。性質：#738 的輸出預算計算缺陷（估算與實際輸出不一致，不是 #925 的 A／B 段）；修法方向是以同一個 `render_text` 的實際輸出估算（#936 為 N>0 加的收斂迴圈即此做法）並對所有情形生效，屆時 #936 的 `blocked and` 條件可拿掉；這會讓**只有原本超出的邊界情形**的輸出少一筆，其餘位元不變，應有自己的測試。

   #939 已處理：依實際文字輸出估算，固定行超出預算時保留完整空手輸出。
5b. **已知限制（#936，併入 #939 的範圍；REVIEW-938 W2）：最小預算下，標頭本身就超過 `--max-tokens`**。夾具：索引範圍 `role:r1`、有一筆 `show` 失敗（`incomplete`）、有一筆 blocked（N＝2），`find zzz-nothing --scope role --role r1 --from <不在索引的 ULID> --max-tokens 200` → 輸出 **202 tokens**（> 200，`MIN_MAX_TOKENS`）；同一組但沒有 blocked 節點 → **137 tokens**。原因：`render_text` 在標頭加了 `from-not-indexed` 行（`_truncate` 的預算沒計入），再加上 B3 的提示行（約 45 token），零命中時收斂迴圈沒有 hit 可砍，只能超出。PM 裁定列為**已知限制**，不在 #936 修；#939 以 `render_text` 實際輸出估算時，要定義「標頭本身超過 `max_tokens`」的行為（例如縮短標頭行、或明列為不可達的最小預算並調高 `MIN_MAX_TOKENS`）。

   #939 已處理：依實際文字輸出估算，固定行超出預算時保留完整空手輸出。
5. **候選上限造成的漏召回（REVIEW-926 低-4）**：匹配 chunk 超過 `CANDIDATE_CAP` 時，只看排序（FTS 為 bm25、LIKE 為最新優先）前 500 筆；其餘的永遠不會被篩，即使它們覆蓋率更高。這是刻意的成本上限，結果確定但不完整。
6. 以 3 字元窗口取樣上限 24：很長的查詢只取樣，可能漏掉尾段；這是刻意的成本上限。

## 6. 風險與未決
| 編號 | 誰決定 | 內容 |
|---|---|---|
| J-925-1 | PM | 單獨一個 2 字中文詞（`重試`）要不要放寬 `MIN_QUERY_CHARS`（會把這類查詢的 exit 碼由 2 變 0）。建議本單不做 |
| J-925-2 | PM | `need(n)` 的 ½ 比例與 ≥2 的下限（我的建議；假資料驗證，真資料未驗；實作 PR 可用 PMO 同意的非私人樣本再校準） |
| J-925-3 | PMO | **已決**：採 O-1（blocked=0 輸出逐位元不變；提示只給筆數；JSON 加欄位前先查 sidecar、session-recall 技能等讀取端，列為 PR-B3 前置檢查） |
| J-925-4 | PMO | **已決**：同意 `--rules-rev`（純新增、預設行為不變；重掃走完整金鑰檢查） |
| J-925-5 | 本人／PMO | 是否採「命中只遮蔽片段、其餘照索引」（§8.3 不採 (a)）；建議不採 |
| J-925-6 | PMO | **第二輪裁定（採固定字表）**：`sk-` 前面剛好是完整小寫的 `ta`／`de`／`di`／`ri`／`ma`（即 `task-`／`desk-`／`disk-`／`risk-`／`mask-`，且再往前不是英數字）時，才要求 body 滿足 (a) 同時含大寫與數字，或 (b) 有連續 ≥20 個英數字；**其餘一律照舊擋**（所有黏連、前面非英數字）。維持 (b) 現況（`task-internationalization-plan` 這類全字母長詞仍誤中）。`{0,256}` 上界仍需要（無上界 `task-`×5000 約 4.2 秒；C-925-B10）。**PMO 已接受的漏擋範圍（寫明）**：僅限「完整的 `task`／`desk`／`disk`／`risk`／`mask` ＋ 短段小寫 body（無『大寫＋數字』且無連續 ≥20 個英數字，或訊號在 256 字元之外）」；一把真 key 要漏擋，必須剛好黏在這五個英文字之一後面，且 body 是 UUID 形或每 4 字元分段的小寫構造之類。**作者核對 OpenAI／OpenRouter／DeepSeek（§8.3 表）皆被 (a) 或 (b) 擋住（非官方來源已標「第三方」）；Langfuse 的 `sk-lf-`＋UUID 原本落在漏擋範圍，已由 2026-12-23 的第四分支補上；目前沒有其他已核對的一手格式落在漏擋範圍**。其他黏連（`Bearersk-`、`tokenxsk-`、`ABCsk-`、字面 `\n`、`subtask-`、`Task-`…）都不漏，**漏擋範圍不比 PMO 提出的更大**。已知誤中：不在字表內的黏連 slug（`subtask-…`、`Task-…`、`xtask-…`）與 `internationalization` 類。影響所有 `agora.credscan` 呼叫者（memrecall、封存掃描、手動使用者）。若實作時發現另一類會漏的真格式，PR-B1 先不合並回報 **2026-12-23 PMO 追加裁定（採縮小版 C）**：B1 加**第四分支**——只認 `sk-lf-` 接**完整 UUID（8-4-4-4-12 hex，大小寫都算）**，**黏在任何字母後都擋**；**不用「body 含任何 UUID 形」**（`task-<uuid>` 是常見 id 寫法，會把 #925 要解的問題帶回來，所以 `task-<uuid>`、`disk-<uuid>` 仍放行）。格式一手確認：Langfuse 原始碼（§8.3 表）。**LiteLLM 形（`sk-`＋22 url-safe 字元，黏在 `ta` 後約 1.4% 放行）接受為已知漏擋，格式未驗。** **自訂金鑰殘餘（REVIEW-930 低-4）**：Langfuse 自訂金鑰只受前綴檢查（原始碼 `startsWith(secretKeyPrefix)`），不一定是 UUID；非 UUID 形、黏在五詞後、且無 (a)(b) 者漏擋；token 字元少於 20 個的 `sk-lf-…` 本來就不命中（既有的 20 字元下限，本單不變）；Langfuse 自己的遮罩規則 `sk-lf-[A-Za-z0-9_-]+` 可作自訂金鑰可含 `_`、`-` 且長度不定的旁證。**base64 豁免優先於所有分支**見 §8.3（既有行為，另開 d 單）。 |

## 7. 與既有設計的關係
#738 §3.3 的「title 不在 FTS」、§3.4 的角色樹、C-1～C-30 不動；#833 的索引範圍不動；本單不改索引格式、不要求重建索引。

## 8. B 段：憑證掃描的偽陽性把整份 session 內文丟掉，節點與 neighbors 仍在，`status` 仍說索引完整

### 8.1 事實（C 台只讀輸出，只含筆數與狀態，無內容；原樣來源 `MyAiStorage-team/925-c-station-readonly-out.txt`）
- `nodes` 11：9 個有全文（`chunks` 10886＝`chunks_fts` 10886，`quick_check` ok）＋ **2 個 blocked**：`block_reason = sk-key=1`、`chunks=0`、`fts_rows=0`、`body_sha256` 有值、`state=active`。
- `status`：標頭「索引完整」、`unindexed_count: 0`、`blocked_count: 2`、`last_run_ok: 1`。
- 單詞查詢在 `chunks`／`chunks_fts` 的筆數：兩個詞 0 筆、另一個詞 7901 筆——索引與 FTS 本身正常，沒有命中是因為該內容所在的 session 被擋、根本沒有 chunk。
- 結論（含 MCQ PM 的推論，其中「誤判字樣」一項經下面假資料重現確認）：**成因＝`agora.credscan` 的 `sk-key` 樣式沒有左邊界，被含 `sk-` 的一般英文詞誤中，整份 session 內文被擋。**

### 8.2 樣式定義位置與誤中（假資料重現，用 repo 的 `credscan.scan_text`）
定義：`src/agora/credscan.py` 的 `PATTERNS`，`("sk-key", rf"sk-{_TOKEN}{{20,}}")`，`_TOKEN = [A-Za-z0-9_-]`；`memrecall` 以子行程 `python -m agora.credscan FILE` 呼叫它（`agora_cli.CredScan`，C-17：不 import agora），只取「樣式名＝次數」。**樣式前面沒有任何邊界**，所以任何「字母＋`sk-`＋20 個以上 token 字元」都命中。假資料（字串在測試裡拆開組出，檔案不留完整樣式）：

```
current: false-positive samples                 current: true samples
  task-implement-credscan-fix-now   ['sk-key']    sk-<隨機 40 字>                         ['sk-key']
  desk-reservation-system-calendar… ['sk-key']    Authorization: Bearer sk-<…>            ['sk-key']
  disk-usage-report-generator-tool  ['sk-key']    "api_key":"sk-proj-<…>"                 ['sk-key']
  risk-assessment-framework-doc…    ['sk-key']    KEY=sk-<…>  /  (sk-<…>)  /  x-sk-<…>    ['sk-key']
  mask-all-sensitive-fields-befo…   ['sk-key']
  branch: fix/task-918-silent-types-fingerprint  ['sk-key']
```
任何提到「長的 `task-…` 分支名／slug」的對話都會被整份擋下（一個命中＝`sk-key=1`，與 C 台的 `sk-key=1` 吻合）。

### 8.3 (2) 改成更精確的樣式（PMO 第二輪裁定的固定字表版）
- **採用（PMO J-925-6 第二輪裁定；取代前兩版的「所有黏連都套 (a)／(b)」）**：`sk-` 前面**剛好是完整的** `ta`／`de`／`di`／`ri`／`ma`（即 `task-`／`desk-`／`disk-`／`risk-`／`mask-` 的詞首，且再往前**不是英數字**）時，才套用條件——body 要滿足 (a) 同時含大寫與數字，或 (b) 有連續（中間沒有 `-`、`_`）≥20 個英數字，才命中；**其餘情形（前面不是英數字、或黏在任何其他英數字後：`Bearersk-…`、`tokenxsk-…`、`ABCsk-…`、字面 `\n` 後、`subtask-…`、`Task-…`…）一律照舊命中**：
  ```
  W = (?<![^\W_])(?<![MARKS])(?:ta|de|di|ri|ma)     # 完整的 task／desk／disk／risk／mask 的詞首；`[^\W_]` ＝ Unicode 字母數字（不含底線）；`MARKS` ＝ 組合標記與不可見格式字元（Mn／Mc／Me／Cf，見下）
  T = [A-Za-z0-9_-]    H = [0-9A-Fa-f]
  (?: (?<!W)sk-T{20,}                                                         # 其餘：照舊
    | (?<=W)sk-(?:(?=T{0,256}?[A-Z])(?=T{0,256}?[0-9]) | (?=T{0,256}?[A-Za-z0-9]{20})) T{20,}   # task- 類 + ((a) 或 (b))；第二、三分支已合併
    | sk-lf-H{8}-H{4}-H{4}-H{4}-H{12} )                                         # 第四分支（PMO 2026-12-23）：Langfuse secret key，不限前面是什麼
  ```
  （寫成實際的 Python 正則時，`W` 以字面展開；巢狀 lookbehind 是固定寬度 2，作者已在副本驗證可編譯。**詞首邊界用 Unicode 字母數字**（REVIEW-926 第五輪中-1）：若寫成只認 ASCII 的 `(?<![A-Za-z0-9])`，`中task-…`、`étask-…` 之類前面是非 ASCII 字母的黏連會被當成「詞首」而走放寬分支，漏擋範圍就比 PMO 的字表大；作者實測 `中ta`／`éta`／`中ma` ＋ UUID 形 body 皆命中（擋住）。底線與 `-`、`/` 仍視為詞首邊界——PMO 字面範圍內，見 C-925-B2b(1)。）
  **詞首邊界也把「組合標記」與「不可見格式字元」視為詞的一部分**（PMO 2026-12-23 裁定，REVIEW-929 中-1、REVIEW-930 rev2 中-1）：NFD 寫成的 `e`＋U+0301 與 NFC 的 `é`，或夾了零寬字元、軟連字號 U+00AD、LRM／RLM／bidi 控制、不可見運算子（U+2061–2064）等的文字，看起來是同一個字，邊界判斷必須一致（都擋）。Python 的 `re` 沒有 `\p{M}`，且 `\w` 不含組合標記（它們不是 `isalnum()`），所以採**靜態字元類**：`MARKS = [` ＋ **所有 Unicode 類別為 Mn、Mc、Me、Cf 的碼位範圍**（PMO 裁定：不是挑子集；零寬字元 U+200B–200D、U+2060、U+FEFF 本來就是 Cf 的一部分，所以不再另列）＋ `]`（作者以 `unicodedata`，Unicode 15.0／Python 3.12.3 產生，**以 CI 矩陣中最新 Python 的 `unicodedata` 產生；升版帶新標記時重新產生**（#929 實作時實測：Python 3.12／Unicode 15.0 產生 323 個範圍、2620 個碼位；CI 矩陣含 3.14／Unicode 16.0，後者有 51 個新碼位，所以 3.12 產生的類在 3.14 上讓 C-925-B2d 轉紅；改以 3.14 產生後為 **334 個範圍、2671 個碼位**，在 3.14 上與 `unicodedata` 完全相同、在 3.12 上是超集〔多出的 51 個在 Unicode 15 是未指派碼位，無害〕）。全平面，字面約 4.6 KB，開頭為 `\u00ad\u0300-\u036f\u0483-\u0489\u0591-\u05bd…`；比只含 Mn／Mc／Me 的版本（310 個範圍、2450 碼位）多約 170 碼位）；`W` 是兩個連續的 negative lookbehind（各固定寬度 1）再接 `(?:ta|de|di|ri|ma)`，整體固定寬度 2，可放進外層 lookbehind。**不在匯入時用 `unicodedata` 計算**（掃 110 萬碼位約 0.3 秒，而 `agora.credscan` 每個 session 都是一次新行程），也避免 `PATTERNS` 字串（`--rules-rev` 的雜湊來源）隨 Python 的 Unicode 版本漂動。**採用（PM 同意）**：第二、三分支合併在同一個 `(?<=W)sk-(?:(?=…(a))|(?=…(b)))` 之下，讓 `W` 只出現兩次（整個樣式約 9.5 KB；語意不變）。成本（作者副本、Python 3.12 以**新類別（Mn／Mc／Me／Cf）重測**）：冷編譯約 15～21 ms（`agora.credscan` 每個 session 是新行程，每次多付這段，可接受）；對『每個詞都是 `task-`／`desk-`』的 700 KB 極端文字掃描約 260～390 ms（舊樣式 2 ms；不含 `sk-` 的一般文字不受影響，lookbehind 只在 `sk-` 處求值）；`--rules-rev` 雜湊吃靜態字面、只在樣式改動時才變。**不採精簡類**（約 668 字元、只涵蓋 Latin／Greek／Cyrillic／Hebrew／Arabic 的 NFD 與變體選擇符，**不涵蓋** Indic／Thai 等文字的組合標記約 2000 碼位，不是『同樣覆蓋』）。**維護測試**（C-925-B2d）：對 CI 矩陣每個 Python 的 `unicodedata` 逐碼位斷言「Mn／Mc／Me／Cf 都在 `MARKS` 內」（單向 ⊇）；Python 升級帶來新標記時此測試紅，提醒重新產生字元類（附產生腳本於測試註解）。作者以假值驗證（`probe925/`，套在 #929 的樣式上）：五詞尾 × 前一字元為 NFC `é`、NFD `e`＋U+0301、ZWSP、ZWJ、WJ U+2060、BOM、**U+00AD、LRM U+200E、U+202A、U+2061、U+2066、Arabic number sign U+0600、tag 字元 U+E0041**、Devanagari 的 `कि` ＋ UUID 形 body → **70 格全部命中（擋）**；`task-<uuid>`／`desk-`／`disk-`／`risk-`／`mask-<uuid>` 在字串開頭、空白後、`fix/` 後 → **放行（不變）**；ASCII 黏連（`x`＋詞尾）仍擋；對 `unicodedata` 的 Mn／Mc／Me／Cf 全平面比對 **0 個漏**。副作用（fail-closed）：前面是零寬字元或組合標記的 `task-…` slug 也會被擋（與 NFC 的 `étask-…` 一致）。
  理由：PMO 要的是「漏擋範圍越小越好」。前兩版（純左邊界、混合樣式）讓**所有黏連**都吃 (a)／(b)，漏擋面包含任意前綴＋短段小寫 body；固定字表版把放寬限縮在**五個完整英文字**的黏連，其餘黏連的行為與現況逐位元相同。條件 (a)／(b) 的理由不變：一般 slug 用 `-` 分段，單段很少 ≥20 個英數字；真 key（OpenAI／OpenRouter／DeepSeek 見下表）即使黏在這五個詞後，仍被 (a) 或 (b) 擋住。
- **為什麼 `{0,256}` 上界仍需要**（作者在副本重測）：固定字表之後，`task-`×N 的輸入每個 `task-` 都落在第二、三分支，lookahead 仍會掃到 token 段尾——無上界時 `task-`×5000 約 4.2 秒（二次方）；加上 `{0,256}` 後 `task-`×20000 約 0.36 秒、`desk-`×20000 約 0.47 秒、`mask-`×20000 約 0.48 秒，其餘病態輸入（`sk-`×33334、`sk-`＋99997 個 `a`、`sk-`＋`a-`×49999、`ask-Ab1` 重複、`tsk-`×25000）都在 0.03 秒內（真的 `credscan.scan_text`、假資料、10 萬字元單行）。上界 256 遠大於真 key（OpenAI 舊式 48、`sk-proj-` 約 164、OpenRouter 73、DeepSeek 35）；**副作用只剩這個分支內**：黏在這五個詞後、且 (a)／(b) 的訊號只在 `sk-` 後 256 字元之外成立者會放行。
- **一手資料核對（各家 `sk-` 格式；2026-12-23 由作者查，來源逐列附上）**：
  | 家 | 格式 | 來源 | 黏在這五個詞後時被哪個條件擋住 |
  |---|---|---|---|
  | OpenAI 舊式 | `sk-`＋48 英數；內含固定標記 `T3BlbkFJ`（大寫＋數字） | **第三方整理**（OpenAI 沒有公布格式規格）：vibekit.bot/openai-api-key-format；OpenAI 開發者論壇「Project API Key Length」討論串（community.openai.com，主題 920777） | (a)，也 (b)（連續 48） |
  | OpenAI `sk-proj-`／`sk-svcacct-`／`sk-admin-` | 前綴後約 120～160 字 base64url（`A-Za-z0-9_-`），同樣含 `T3BlbkFJ` | 同上（第三方） | (a) |
  | OpenRouter | `sk-or-v1-`＋**64 個小寫十六進位**（共 73 字元） | **官方文件**：openrouter.ai/docs/api_reference/authentication（作者讀到原文）；其 secret-format 文件（openrouter.ai/docs/guides/features/guardrails/secret-formats）列於搜尋結果、**未讀全文** | (b)（連續 64 個英數字） |
  | DeepSeek | `sk-`＋32 個小寫英數 | **第三方**：TruffleHog 偵測式 `sk-[a-z0-9]{32}`（由 github.com/verJSON/.github 的 PR #1860 引用）、sequirly.com/tool/api-key/deepseek；DeepSeek 官方文件未載格式 | (b)（連續 32） |
  | Langfuse | `sk-lf-`＋**UUID v4**（`randomUUID()`，小寫 8-4-4-4-12 hex）；自訂金鑰只檢查前綴 `sk-lf-` | **一手（原始碼）**：github.com/langfuse/langfuse 的 `packages/shared/src/server/auth/apiKeys.ts`（作者讀到原文：`sk: `${secretKeyPrefix}${randomUUID()}``；自訂金鑰僅 `keys.secretKey.startsWith(secretKeyPrefix)`）與 `packages/shared/src/constants.ts`（`export const secretKeyPrefix = "sk-lf-";`，`publicKeyPrefix = "pk-lf-"`）；raw.githubusercontent.com 取得 | **第四分支**（UUID 形 body 沒有 (a)(b)，所以另立；不限前面字元） |
  | Anthropic | `sk-ant-…`（另有 `anthropic-key` 規則，無左邊界、本單不動） | repo 既有規則 | 不受本規則影響 |
  取得日期 2026-12-23；沒有官方來源的列已標「第三方」，結論在這些資料缺席時不保證成立。
- **漏擋範圍（PMO 接受，寫明；以規則本身描述，不是範例清單——REVIEW-926 第五輪低-1）**：**僅限**「`sk-` 前面是完整、小寫的 `task`／`desk`／`disk`／`risk`／`mask`（詞首前不是 Unicode 字母數字）、**且 body 既沒有 (a)（同時含大寫與數字）也沒有 (b)（連續 ≥20 個英數字）**（含 (a)／(b) 的訊號只在 256 字元之外成立）」的 `sk-…`。UUID 形（8-4-4-4-12）、每 4 字元分段的小寫構造、每 18 字母＋1 個數字一段共 5 段的小寫加數字 body（審查者找到）都只是這條規則下的例子，不是完整清單。**目前沒有任何已核對的一手格式如此**（Langfuse 的 `sk-lf-`＋UUID 原本落在這裡，已由第四分支補上、黏在任何字母後都擋；`task-<uuid>`／`disk-<uuid>` 這類**沒有 `lf-`** 的 id 寫法仍放行，PMO 明定）；**已知殘餘（格式未驗）**：LiteLLM 風格的 `sk-`＋22 個 url-safe base64 字元（作者印象，**沒有一手資料驗證**），黏在 `ta` 後約 1.4% 放行（沒有數字、或被 `-`／`_` 切到沒有連續 20 個英數；作者模擬 2 萬把）——PMO 接受為已知漏擋；**自訂的 Langfuse 金鑰**（只受前綴檢查，不一定是 UUID）若不是 8-4-4-4-12 形、黏在這五個詞後、且沒有 (a)(b)，也會漏（同一殘餘規則）；其他所有黏連（`Bearersk-`、`tokenxsk-`、`ABCsk-`、字面 `\n` 後、`subtask-`…）都照舊擋，不漏。**不比 PMO 提出的範圍更大。**
- **既有的 base64 豁免優先於所有分支（REVIEW-930 中-1；既有行為、非本單引入，本單不改程式）**：`credscan.scan_text` 對每個命中都先套 `_in_base64_run`——金鑰前後各有連續 base64 字元（`A-Za-z0-9+/`），且兩側加起來 ≥200 個、金鑰緊接 `+` 或 `/` 時，整個命中被當成編碼器產生的字母而丟棄。這條對**所有分支**（含第四分支與 `sk-lf-`）都成立：作者與審查者實測 `"A"*200 + sk-lf-<UUID> + "+" + "BBBBB"` 與 `"A"*200 + "sk-" + 40 個小寫 + "+" + "BBBBB"` 都不報。所以「黏在任何字母後都擋」是指**不受本單詞首規則影響**，不包含 base64 豁免這條既有路徑。真實情境少見（需要金鑰兩側各 ≥ 約 100 個連續 base64 字元），**另開 d 單處理**（PM 開，不在本單）。
- **已知誤中（fail-closed 精確度，PMO：維持現況）**：(1) `task-internationalization-plan`、`desk-internationalization` 這類全字母長詞（(b) 命中）；(2) **不在字表內的黏連 slug**：`subtask-…`、`Task-…`（首字大寫）、`xtask-…`、`multitask-…` 等照舊被擋（整份 session 會被擋）；(3) 前面是 `/`、空白等非英數字的 `sk-…` slug（`fix/sk-…`）。其他規則（`github-token`、`AKIA…`、`xox…`、`AIza…`）也沒有左邊界，但沒有證據顯示它們誤中，本單不動。
- **不採**：(a) 命中時只遮蔽該片段、其餘文字照索引（改變 #738 的 fail-closed 模型；需本人裁定，J-925-5）；(b) 另加熵／字元種類門檻；(c) 把 (b) 改成「連續 ≥20 且含數字」以放行 `internationalization`（PMO 維持現況）；(d) 字表加首字大寫（`Task-`）或 `sub`／`multi` 前綴——會擴大漏擋範圍，需 PMO 另行裁定。
- **不在範圍（REVIEW-926 第五輪記下）**：token 連續段會在 `+`、`/` 等非 `[A-Za-z0-9_-]` 字元處截斷，是 `sk-key` 樣式既有的行為（base64 風格的 key 含 `+`／`/` 時只比對到第一段）；與本設計無關，本單不處理。
- 影響範圍：`agora.credscan` 是單一定義，`memrecall` 與任何呼叫 `python -m agora.credscan` 的工具（含 12-21 的封存掃描）都受影響（只少擋「完整 task／desk／disk／risk／mask 後的短段小寫 slug」這一類）；`PATTERNS` 條數不變（`test_credscan.py` 的「12 條」守門不動）。

### 8.4 (4) 已被擋的 session 怎麼回補
現況（讀碼）：`_needs_show` 只看清單的 `content_fingerprint`／`updated_at`；blocked 節點的內容沒變就不會再 `show`，也就**不會重掃**；`_gate_meta` 的註解明說 blocked 節點「只有 body 變更才會釋放」。所以**只修樣式不會讓那 2 個 session 自己回來**。設計：
- `agora.credscan` 新增唯讀旗標 `--rules-rev`（**PMO 已同意：純新增、預設行為不變**）：印**規則集雜湊**（`sha256` 對每條 `PATTERNS` 的「名稱 NUL 樣式**字串（`re.Pattern.pattern`**，因為 `PATTERNS` 存的是編譯後的物件）」依序串接，取前 12 個十六進位字元），不掃檔、exit 0。**版本由 `PATTERNS` 算出，不靠人工遞增**（REVIEW-926 低-5：人工 +1 容易忘，忘了就不回補而且不報錯）；另有**釘值測試**（C-925-B7）：改樣式而沒更新釘值時測試紅。
- `memrecall index` 每輪開頭取 `--rules-rev`（取不到＝視為沒變，不重掃、不報錯）；與 `meta.credscan_rules_rev` 不同時，對 blocked 節點做**強制重掃**。**機制（狀態機 `meta.blocked_rescan_rev`／`meta.blocked_rescan_done`、每輪預算分配與不變式、規則回退、重掃時的 role 掃描）見 C-925-B6／B6a／B6e**；重掃**走完整的金鑰檢查（同一份 `PATTERNS`，PMO 要求）**：乾淨→寫 chunks、清 `block_reason`、補回標題／tags／relation；仍命中→維持 blocked（真憑證仍被擋）。（設計初版的 `blocked_rescan_pending` 已由 `blocked_rescan_done` 取代，不再使用。）
- 不需要重建索引；回補只發生在**下一次授權的 `memrecall index`**，不是現在（C 台那份索引是現場證據，不可動）。

### 8.5 (3) 擋下時告知（PMO 已裁定採 O-1；J-925-3 已決）
現況：`status` 標頭「索引完整」只看 `unindexed_count`，`blocked_count` 另列一行；`find` 沒命中時印「沒有相關結果（索引可用，查詢沒有命中；這不是記憶層故障）」——對 blocked 的 session 這句話是誤導。**O-1**：
- `find`：`blocked_count > 0` 時文字輸出多一行 `blocked-not-indexed N（因疑似憑證未索引全文，結果可能不含它們；見 status）`（**只給筆數，不給 id、不給原因**），JSON 多一個 `blocked_count`；沒命中的那句在 N>0 時改為不下「查詢沒有命中」的結論。`status`：`blocked_count > 0` 時標頭下多一行提示，**標頭字樣「索引完整」不改**。**N＝0 時所有輸出與改前逐位元相同。**
- **PR-B3 的前置檢查（PMO 要求）**：加 JSON 欄位之前，實作者先查現有讀取端——`sidecar` 對 `memrecall find --json` 的解析、`session-recall` 技能（`skills/session-recall/SKILL.md`）對輸出的使用——確認多一個頂層鍵、多一行文字不會壞（不是以「鍵集合完全相等」或逐行比對的方式讀）；結果寫進 PR 說明；查不到或會壞就停下回報 PMO。
- **N 的定義與字面（#936 實作，審查認可，補成設計明文）**：N＝`counts()["blocked"]`（`block_reason IS NOT NULL AND state='active'`），**整個索引的數**，與 `status` 的 `blocked_count` 同定義；**軟刪除（`state='deleted'`）的節點不計入 N**。`--scope role` 時 N **不分範圍**（會多報範圍外的 blocked 節點，方向保守：寧可多提醒、不漏提醒）；因此當 `find` 帶 `--scope role`、或索引範圍 `index_scope` 不是 `all` 時，提示行**明說**「全索引計，不分範圍」（`status` 只看 `index_scope`）。字面：`find`：`blocked-not-indexed N（因疑似憑證未索引全文，結果可能不含它們；見 status）`，範圍情形為 `blocked-not-indexed N（全索引計，不分範圍；因疑似憑證未索引全文，結果可能不含它們；見 status）`；`status`：同句、不含「；見 status」；沒命中且 N>0：`沒有相關結果（索引可用，但有 session 未索引全文，不能據此認定沒有相關；這不是記憶層故障）`（範圍情形在「未索引全文」後加「（全索引計，不分範圍）」）。提示行位置：在「索引不完整」與 `from-not-indexed` 之後、「索引範圍」與 NOTICE 之前；`--max-tokens` 預算把它算進去。技能 `skills/session-recall/SKILL.md` 第 2 條**改寫（+1／−1，指向輸出、不複述字面）**：`find --json` 的 `blocked_count > 0`（文字輸出有 `blocked-not-indexed N`）時，空結果**照輸出的 `blocked-not-indexed N` 那行與「沒有相關結果」那句寫**——措辭只定義在程式輸出一處，技能不複寫，避免漂移（#937，與 B3 同 PR；REVIEW-938 W1 更正設計原本寫成複述字面的錯誤）。
- blocked 明細（session id＋固定原因碼）**不在本單**：PMO 已決定另開單 #927。

### 8.6 契約（C-925-B1～B10，含 B2b／B2c／B2d、B6／B6a～B6e；與 A 段不互等）
測試用的假憑證一律在執行時拆字串組出（檔案不留完整樣式，AGENTS.md「測試資料」）。
- **C-925-B1（誤中不再命中）**：上表 6 個誤中樣本 → `credscan.scan_text(...) == []`。**轉紅**：還原 `sk-key` 為無邊界 → 紅。
- **C-925-B2（仍擋的矩陣；PMO 指定，第二輪）**：假金鑰全部於執行時拆字串組出（檔案不留完整樣式）。格式共 **八種**：base62 48 字；32 位小寫 hex；`sk-proj-`＋含 `T3BlbkFJ` 的長 base64url；`sk-or-v1-`＋64 位小寫 hex；短段含大寫＋數字（`sk-Ab1-Cd2-Ef3-Gh4-Ij5-Kl6-Mn7`）；全小寫 48 字；**UUID 形**（8-4-4-4-12 小寫 hex）；**每 4 字元以 `-` 分段的全小寫 48 字**。(1) **其餘黏連一律擋**：前綴 `Bearer`、`tokenx`、`ABC`、字面 `\n`、`subta`（`subtask-` 形）、`Ta`／`Task`（首字大寫）、**`中ta`、`éta`、`中ma`（前面是非 ASCII 字母；REVIEW-926 第五輪中-1）**、**`e`＋U+0301＋`ta`（NFD）、ZWSP／ZWJ／ZWNJ／U+2060／BOM＋`ta`、Devanagari `कि`＋`ta`（組合標記與零寬；REVIEW-929 中-1）**、**U+00AD（軟連字號）、LRM（U+200E）、U+202A、U+2061、U+2066＋`ta`（不可見格式字元 Cf；REVIEW-930 rev2 中-1，PMO 指定各一格）**× 八種格式 → **全部** `['sk-key']`（含 UUID 形與分段小寫——這兩種在前兩版會放行，現在都擋）；(2) **沒黏連**：八種格式各一 → 命中；(3) **前面是** `_`、`-`、`/`、`"`、換行、空白、`=`、`:` × 八種格式 → 全部命中（含 `x-sk-…`）；(4) **黏在完整的 `ta`／`de`／`di`／`ri`／`ma` 後**（`task-`／`desk-`／`disk-`／`risk-`／`mask-` 形，再往前非英數字）× 前六種格式（base62、hex32、proj、or-v1、短段含大寫＋數字、全小寫 48）→ 全部命中；`sk-ant-…` 仍是 `anthropic-key`、不重複算 `sk-key`。**轉紅（各對應樣本）**：把「字表限定」拿掉、改成所有黏連都套 (a)／(b) → (1) 的 UUID 形與分段小寫格紅；把字表放寬（例如不要求詞首前非英數字）→ `subta`／`xde` 之類的 (1) 格紅；**把 `W` 的詞首邊界寫成只認 ASCII 的 `(?<![A-Za-z0-9])` → `中ta`／`éta`／`中ma` 的 (1) 格紅**；**拿掉 `(?<![MARKS])`（只剩 `(?<![^\W_])`）→ NFD／零寬／Devanagari 與 U+00AD／LRM／U+202A／U+2061／U+2066 的 (1) 格紅**；**把字元類縮回只含 Mn／Mc／Me（不含 Cf）→ U+00AD／LRM／U+202A／U+2061／U+2066 的 (1) 格紅（零寬字元也不在內，ZWSP 等格同紅）**；拿掉 (b) → (4) 的 hex32／or-v1／全小寫格紅；拿掉 (a) → (4) 的「短段含大寫＋數字」格紅；把第一分支的 `(?<!W)` 寫成純 `(?<![A-Za-z0-9])` → (1) 的所有黏連格紅。
- **C-925-B2d（字元類的維護；REVIEW-929 中-1、REVIEW-930 rev2 中-1）**：對**CI 矩陣中的每一個 Python** 的 `unicodedata`，每個類別為 **Mn、Mc、Me、Cf** 的碼位（全平面）都被 `MARKS` 比對到（單向斷言「類 ⊇ unicodedata」：較舊的 Python 上類多出的碼位無害；`MARKS` 以矩陣中最新 Python 的 `unicodedata` 產生）（含 `\u200b`–`\u200d`、`\u2060`、`\ufeff`、`\u00ad`、`\u200e`、`\u202a`、`\u2061`、`\u2066`）；`W` 的寬度為 2（`re.compile` 成功、可放進 lookbehind）。**轉紅**：從字元類拿掉任一範圍、或 Python 升級新增標記／格式字元而字元類沒更新 → 紅（訊息指出缺的碼位並附產生腳本）。
- **C-925-B2c（第四分支：Langfuse；PMO 2026-12-23）**：假值於執行時組出（`sk-lf-` 拆字串）。(1) `task`／`desk`／`disk`／`risk`／`mask` 五個詞尾各黏 `sk-lf-<假 UUID v4（小寫 hex）>` → 5 格全部 `['sk-key']`；(2) **大寫 hex** UUID 與**大小寫混合 hex** 同樣 → 命中；(3) 黏在 `xta`、`Ta`、`中ta`、`tokenx` 後、單獨、前面是空白／`=`／引號 → 命中；(4) **缺一位、錯位、非 hex 字元**的 `sk-lf-…` → 第四分支不命中（仍可能被其他分支命中，測試只斷言第四分支獨立行為，用僅含該分支的 `re.compile` 取出）；**多字元的尾端（UUID 之後還有字元，例如最後一段多一位）→ 第四分支命中（過擋）**——第四分支刻意**沒有結尾邊界**：加結尾邊界反而會讓黏在五詞後、尾端多一個字元的完整金鑰漏擋（REVIEW-930 低-2）；(5) **`task-<假 UUID>`、`desk-`／`disk-`／`risk-`／`mask-<假 UUID>`（沒有 `lf-`）→ `[]`（放行；PMO 明定）——只對**小寫** UUID 成立**；**大寫 UUID（`task-<大寫 UUID>`）會因 (a)（同時含大寫與數字）命中而被擋，記為已知行為（fail-closed，REVIEW-930 低-6）**。**轉紅**：把第四分支改成「body 含任何 UUID 形」→ (5) 紅（逼回頭解 #925 的問題）；把第四分支加上詞首限制或拿掉 → (1) 紅；只認小寫 hex → (2) 紅。
- **C-925-B2b（放行／已知誤中／已知缺口；寫明的取捨）**：(1) **放行**：`task-`／`desk-`／`disk-`／`risk-`／`mask-` 開頭、以 `-` 分段的長 slug 與分支名（`fix/task-918-…`、`(task-…)`、`branch: task-…`）→ `[]`（`_`、`-`、`/` 不是 Unicode 字母數字，所以 `fix/task-918-…`、`_task-…` 的 `task` 算詞首、因此放行；這在 PMO 字面範圍內，不另處理）。(2) **已知誤中（fail-closed，PMO：維持現況）**：`task-internationalization-plan`、`desk-internationalization`、`subtask-implement-credscan-fix-now`、`Task-implement-credscan-fix-now`、`xtask-…` → `['sk-key']`；測試以註解寫明「已知誤中、非 bug、改動前須經 PMO」。(3) **已知缺口（PMO 接受，J-925-6；缺口＝「`sk-` 前是字表內的詞首，且 body 沒有 (a) 也沒有 (b)」這條規則本身，下列只是樣本）**：`ta`／`de`／`di`／`ri`／`ma`（詞首前非 Unicode 字母數字）＋ `sk-` ＋ UUID 形（8-4-4-4-12 小寫 hex）、每 4 字元分段的全小寫 48 字、**每 18 個小寫字母＋1 個數字為一段、共 5 段的 body** → `[]`（5 前綴 × 3 body = 15 格）；**非 ASCII 詞首仍擋**：`中ta`、`éta`、`中ma` ＋ UUID 形 body → `['sk-key']`；同樣的 body 前面是其他前綴（`tokenx`、`Bearer`…）或沒黏連 → 命中；另有 **256 視窗樣本**：`ta`＋`sk-`＋（`ab-`×100）＋`Ab1Cd2Ef3Gh4`（第一個 (a)／(b) 訊號在 `sk-` 後 300 多字元處）→ `[]`。(4) **已知殘餘（PMO 接受，格式未驗）**：LiteLLM 風格樣本——`ta` ＋ `sk-` ＋ 22 字元 url-safe 值，**構造成沒有數字且被 `-` 切成短段**（例如 `AbCdEfGhIj-KlMnOpQrSt-Uv`）→ `[]`；測試註解寫明「格式未驗、已知漏擋、改動前須經 PMO」。**轉紅**：把 (b) 放寬到涵蓋它 → 本樣本紅（逼更新 J-925-6）。**轉紅**：把字表擴大（加 `Ta`、`sub` 等）→ (2) 的 `Task-`／`subtask-` 紅（鎖住「擴大需 PMO」）；把 (b) 收緊成「連續 ≥20 且含數字」→ (2) 的 `internationalization` 紅；有人補上缺口規則 → (3) 紅（逼改動者更新 J-925-6）。
- **C-925-B3（規則數不變）**：`len(credscan.PATTERNS) == 12`、既有 `test_credscan.py` 不改且保持綠。
- **C-925-B4（索引端：樣式修好後 slug 不再被擋；真金鑰仍擋）**：含一個長 `task-…` slug 的假 session 經 `memrecall index`（真 `agora.credscan` 子行程）後有 chunks、不是 blocked，`find` 命中其中的文字；含一把假 `sk-<隨機>`（執行時拆字串）的 session 仍 blocked、`chunks=0`。**轉紅**：改回舊樣式 → 第一個斷言紅。
- **C-925-B5（回補：規則集變了就重掃，且走完整金鑰檢查）**：先建立一個 blocked 節點（`meta.credscan_rules_rev` 設為與目前 `--rules-rev` 不同的值，模擬舊規則時被擋），再跑 `index` → 該節點被**強制重掃**（略過「內容沒變就不重做」的兩個捷徑：`_needs_show` 與 `same`）：乾淨→寫 chunks、清 `block_reason`、補回標題／tags／relation、`find` 命中；**重掃走的是同一份 `PATTERNS` 的完整掃描**（真金鑰節點重掃後仍 blocked、`chunks=0`、`block_reason` 保留）。**轉紅**：略過重掃 → 第一個斷言紅；重掃時不經 credscan（直接放行）→ 真金鑰那格紅。
- **C-925-B6（有界、可續、只在清空時動版本；狀態機＝「本 rev 已處理的 ULID 集合」）**：meta 鍵：`credscan_rules_rev`（已套用的規則集版本）、`blocked_rescan_rev`（正在處理的版本）、`blocked_rescan_done`（本版本下已重掃完成的 ULID，JSON 清單；取代設計初版的 `blocked_rescan_pending`）。**每輪**：`rules-rev` 取得值與 `credscan_rules_rev` 不同時，若 `blocked_rescan_rev` 不等於它就改寫並把 `blocked_rescan_done` 清成 `[]`；待辦＝**當下所有 blocked 節點 − `blocked_rescan_done`**（所以重掃進行中新被擋的節點也會輪到；暫時不在清單的節點不算完成、等它回來），依 `last_try_round` 由小到大排（**失敗的排後面、輪替，不霸占預算**）；每個重掃的節點先記 `last_try_round`，成功（`state==active`，乾淨或仍命中皆算）才進 `done`，`show`／掃描失敗的留待辦；**待辦清空才**把 `credscan_rules_rev` 設成新值並清 `done`；中斷後下一輪接著做、已完成的不重做；規則集在進行中又變 → 以新版本重新開始；**規則回到已套用的版本**（`--rules-rev` 等於 `credscan_rules_rev`）而 `blocked_rescan_rev` 是別的版本（進行到一半就回退）→ 把進行中狀態清掉（`blocked_rescan_rev` 設成該版本、`blocked_rescan_done` 清成 `[]`），這樣日後再切到新規則時一律重新重掃，不會沿用已過期的 done（#933 實作；對應測試：規則回退再前進，done 不得保留）。（已知：一個永遠不在清單的 blocked 節點——例如軟刪除、等保留期過了才 hard delete——會讓 `credscan_rules_rev` 暫時不前進；無害，只是每輪多一次 `--rules-rev`。）**轉紅**：待辦不扣 `done` 或不分版本 → 重做／漏做；失敗的不排後面 → 下一條不變式紅；在待辦還有剩時就更新 `credscan_rules_rev` → 紅。
- **C-925-B6a（不變式：重掃與一般索引互不餓死；預算分配）**：`max_show` 是兩邊共用的每輪 show 預算（#738 C-22）。`want`＝這輪需要 `show` 的一般列數（`_needs_show` 為真且在清單內）。(1) `max_show ≥ 2`：`floor = max(1, max_show // 2)`；重掃預算＝`max_show − min(want, max_show − floor)`——**重掃至少 `floor` 個、一般列至少 `min(want, max_show − floor)` 個**，某一邊用不完的讓給另一邊（一般列取得 `max_show − 重掃實際使用數`）。(2) `max_show == 1`：**輪流**——`want == 0` 時重掃拿那一格；否則奇數輪重掃、偶數輪一般列，並把 `rnd // 2` 交給 `_choose_fetches`（保住它自己的 healthy／failed 輪替）。(3) `max_show ≤ 0`：重掃 0。**不變式**：只要有一般列需要 show，它一定會分到名額（`max_show ≥ 2` 時每輪、`max_show == 1` 時至少每兩輪一次）；blocked 的 `show` 持續失敗**不能**讓一般列永遠被標成 deferred。一般更新最多延後的輪數由重掃預算決定（約 ⌈N／重掃預算⌉，N＝待辦節點數）。**轉紅**：把預算寫回「重掃先用 `max_show`、剩下才給一般」→ 『blocked 的 `show` 永遠失敗時，新的健康列仍在 N 輪內被索引』那條測試紅（`max_show` 為 1 與為 2 各一）；一般列把重掃擠到 0 → 『重掃仍會推進』那條紅。
- **C-925-B6d（範圍外）**：規則集變**嚴**時，已被索引且未被擋的內容**不會**被重掃（`_rescan_blocked` 只處理 `block_reason` 非空的節點）；那是另一張單（**#935**；內容變更時照舊套新規則）。
- **C-925-B6e（不變式：role 值寫入索引前必須掃描過）**：凡是會寫 `node_roles`／`nodes.role` 的路徑，每個 role 值要嘛**已在庫裡**（先前掃描過才寫入的；**僅限一般路徑**）、要嘛**這次用 credscan 掃過、乾淨才寫**；掃描器不可用或命中 → 該 role 丟掉、不寫。**強制重掃路徑不走「已在庫」短路——對所有 role 值重掃**（`_blocked_roles(..., rescan=True)`，PMO／審查者指出：規則變嚴後，舊規則下乾淨寫入、新規則下命中的 role 值不能因為『已在庫』就留著，與 B5「重掃走完整掃描」一致；#933 實作；對應測試：節點仍 blocked、role 值在舊規則下乾淨、新規則下命中 → 重掃後該 role 被移除）。涵蓋的路徑：一般路徑與**強制重掃**路徑下的 (1) blocked 節點（`_blocked_roles`）、(2) **`created_at_missing` 分支**（原本把未掃描的 `roles` 直接寫進 `node_roles`，一般路徑與重掃路徑同樣有這個洞，#933 一併修為經 `_blocked_roles`）、(3) 乾淨節點（role 值包含在被掃描的 tags 文字內：`_gate_meta` 對變動的 title／tags／relation 先掃描才寫入，命中就改為 blocked、role 只保留各自掃描乾淨者；#933 補了 `_gate_meta` 的 role 過濾測試）。**同輪不重複 show**：重掃回傳本輪已 show 過的 ULID，一般路徑（`_choose_fetches` 與逐列迴圈）排除它們——失敗的 blocked 節點不會在同一輪被 show 兩次。**轉紅**：(a) `created_at_missing` 的節點、role 值是假憑證形狀（執行時拆字串）→ 一般路徑與重掃路徑下 `node_roles` 都**沒有**這個值；把 `_blocked_roles` 換回直接寫 `roles` → 紅；(b) 掃描器不可用時 role 被丟掉、節點留 `unindexed`；(c) 失敗的 blocked 節點在同一輪只 `show` 一次（假 agora 記 argv，計數 1）；(d) 重掃進行中規則集再變（`--rules-rev` 換值）→ 以新版本重新取得待辦（補測）。**不在範圍**：舊版程式已經把未掃描的 role 值寫進索引的，不會被這個修正清掉——建議另開 d 單（對現有索引的 distinct role 值各掃一次，命中者移除並標 blocked；可先以唯讀方式在 C 台只回命中筆數確認有沒有）。
- **C-925-B6b（`--rules-rev` 取不到 ＝ 視為沒變）**：`CredScan.rules_rev()` 在子行程失敗、逾時、exit≠0、輸出不是 12 個十六進位字元時回 `None`，`_rescan_blocked` 對 `None` 不動任何東西（不重掃、不報錯、`index` 不失敗）；替身沒有 `rules_rev` 方法同樣視為未知。（與 C-925-B7 同一組測試的 memrecall 側。）**轉紅**：取不到當成「變了」→ 每輪重掃 → 紅。
- **C-925-B6c（暫時狀態說實話）**：重掃時 `show` 失敗的節點暫為 `unindexed`（`status` 的 `unindexed_count` 會計入、標頭顯示「索引不完整」），下一輪由清單與一般的失敗輪替重試；不丟節點、不改 `block_reason` 以外的欄位。
- **C-925-B10（效能上限；REVIEW-926 rev2 中-1，PMO 同意）**：病態輸入（單行、無空白、10 萬字元）：`task-`×20000、`desk-`×20000、`mask-`×20000、`sk-`×33334、`sk-`＋99997 個 `a`、`sk-`＋`a-`×49999、`ask-Ab1` 重複、`tsk-`×25000 → 對 `credscan.scan_text` 每一個的耗時 **< 2 秒**（作者在副本實測最慢約 0.5 秒；**2 秒是上限、不是目標**；若 CI 偶發接近上限，實作者可把輸入縮到 ×10000——無上界時 `task-`×5000 已約 4.2 秒，轉紅能力不變）；同時斷言命中數（`task-`／`desk-`／`mask-` 重複為 0 命中；`sk-`×33334 等為 1）。上界 256 與固定字表分支的關係見 §8.3。**效能註記（PM 裁定接受，REVIEW-929 中-2）**：耗時對輸入長度**線性、常數大**——單行 1 MB 的 `task-` 重複約 4.5～6 秒（舊樣式約 0.003 秒；作者副本 100 KB 約 0.6 秒、1 MB 約 4.5 秒；`sk-`×350000 約 0.2 秒），不降 `{0,256}` 上界（上界來自一手格式長度：48／64／約 164）。B10 的 2 秒門檻維持在 100 KB 量級，**不要**把輸入放大到 1 MB 再套 2 秒。**第四分支是固定長度（`sk-lf-` 加 36 字元的 UUID 形），沒有 lookahead、不回溯**，B10 的病態輸入集合不變，另加 `sk-lf-`×20000 一條（預期 <2 秒、**命中數 1**——第一分支把整串當一個 token 命中；沒有完整 UUID 所以第四分支本身不貢獻命中；REVIEW-930 低-3）。**轉紅**：把 `{0,256}` 換回 `*` → `task-`×20000 超過 2 秒 → 紅。
- **C-925-B9（新舊樣式比對；PMO 要求；含第四分支）**：一條測試，對 repo 現有測試語料（`git ls-files tests` 的文字檔，加上 B2／B2b 的假樣本集）各以**舊樣式**與**新樣式**掃一次，收集「舊擋、新放」的片段；斷言每個片段都屬於「**前面是完整小寫的 `ta`／`de`／`di`／`ri`／`ma`（詞首前非英數字），且 body 無『大寫＋數字』且無連續 ≥20 個英數字**」這一類，否則紅（**第四分支只會讓『舊擋新放』變少，不會新增類別**；Langfuse 樣本必須不在清單內）；並把分類清單（每類的筆數與一句「為什麼安全」）輸出到 `-s` 下可見的報告，**貼在 PR**。作者以現況測得：除了設計文件自己舉的誤中範例外，現有語料沒有任何舊擋新放的片段。**轉紅**：新樣式多放行任何字表外的黏連片段 → 紅。
- **C-925-B7（`--rules-rev`）**：`python -m agora.credscan --rules-rev` 印 12 個十六進位字元（對每條 `PATTERNS` 的名稱與 `.pattern` 字串雜湊）、exit 0、不要求檔案；同一份規則多次執行相同；monkeypatch 改一條 `PATTERNS` → 值改變；**釘值測試**：測試裡寫死目前的值，改樣式而沒更新釘值 → 紅（PR-B1 改樣式時一併更新）；memrecall 取不到時（旗標不存在或 exit≠0）視為沒變、不重掃、`index` 不失敗。**轉紅**：取不到時當成「變了」→ 每輪重掃 → 紅；把版本改成固定字串 → 「monkeypatch 改樣式值會變」那條紅。
- **C-925-B8（誠實輸出，O-1，PMO 已決；字面與 N 的定義見 §8.5）**：N>0 → find 文字含 `blocked-not-indexed N`、JSON 含 `blocked_count`、`status` 多一行；N＝0 → 與改前逐位元相同；`neighbors` 不變。**轉紅**：N＝0 時也印 → 既有輸出測試紅。**前置**：PR-B3 實作前先做 §8.5 的讀取端檢查。

### 8.7 PR 切分與不在範圍
- **PR-B1**（樣式；PMO 第二輪裁定的固定字表版；**若實作時發現另一類會漏的真格式或固定字表有問題，先不合、回報 PMO**；**PR 內文必須寫明：本改動影響所有 `agora.credscan` 呼叫者**，並貼 C-925-B9 的分類清單）：`credscan.py` 的 `sk-key` 固定字表樣式（三個分支＋`{0,256}`）＋B1～B3（含 B2／B2b／B9／B10）測試＋`_RULE_LITERALS` 對照不變；估計 src +4、測試約 120 行。
- **PR-B2**（回補＋索引端測試；J-925-4 PMO 已同意）：`--rules-rev`（雜湊）、`meta` 兩個鍵、`indexer` 的強制重掃分支、B4～B7；估計 src 約 +70、測試約 200 行（設計時的估計，未與實作比對）。
- **PR-B3**（誠實輸出，O-1；J-925-3 PMO 已決）：B8；**前置：§8.5 的讀取端檢查**。
- **不在範圍**：`status` 的 blocked 明細；其他樣式的邊界；片段遮蔽；現場那份 C 台索引的任何重建或修改（B2 回補只發生在日後授權的 `memrecall index`）。

## 9. 建議的更新文字
`docs/architecture/decisions.md` 新增 D-925-1（本 PR 同步）：含 CJK 的 find 查詢改為 3 字元窗口 OR＋命中比例門檻、2 字詞 LIKE 後備、純英文路徑不變、介面不變。`overview.md` 不需改（沒有新模組或依賴邊）。B 段決定後再補一列（`sk-key` 左邊界、`credscan_rules_rev` 回補）。
