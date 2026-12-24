# 948：Claude 不認得的頂層型別不再進指紋（帶對話訊息者除外）

狀態：設計 v2（作者模式，架構師親寫；依非作者審查 REVIEW-948 修訂，待複審；PM 已核准推翻「未知型別一律進指紋」）。作者模型：claude-sonnet-5-6。前案：#779、#918、#827。
未讀任何真實 session 內容；依據為 repo 程式、`/usr/local/bin/claude-real`（2.1.296）程式本體的字串，以及在暫存副本的試套。

## 0. 裁決

1. 改做法：不在集合裡的頂層型別，**只有帶對話訊息時**（`message.role` 是 `user`／`assistant`，或 `user` handler 從 `message` 讀得出文字）才輸出 `[skip X]`（進指紋）；否則不進閱讀版與指紋，匯出時在 stderr 告警。
2. `_SILENT_TYPES` 只加 `api-request`、`api-request-shape`。**`api-request-blob` 不加**（§1.1）：帶訊息的 blob 仍進指紋，**本案不保證解掉 G2**（§4.1、J-948-3）。
3. `fingerprint_reading_rev` 2→3。欄位、`capabilities.version`、header、`sha256:` 格式不變。不是新介面，一個 d 級 PR。

## 1. #948 的型別是不是中繼資料

2.1.296 有一張頂層型別的寫入登記表與一張讀回政策表。

| 型別 | 依據 | 判定 |
|---|---|---|
| `api-request` | 登記表有（`route-by-agent`，讀回 `boundary-cleared`）；寫入處是 API 請求參數的紀錄（`querySource`、`shapeHash`、`params`） | 中繼資料（由程式讀出；未用真實資料驗證） |
| `api-request-shape` | 同上；以 `shapeHash` 去重的請求形狀 | 同上 |
| `api-request-blob` | 同上；`{hash, message}` | 請求紀錄，但**不能證明其訊息已在主 jsonl**（§1.1），不靜默 |
| `data-flow-records`、`api-request-route`、`call-started`、`tools-used`、`derived-from` | 2.1.296 的程式裡**找不到**這些字串 | **未驗**：可能是別的版本寫的。新規則下只要不帶對話訊息就不進指紋；若帶，仍會出現 `[skip X]` |

登記表另有二十多個型別不在 `_SILENT_TYPES`（例如 `ai-title`、`tag`、`relocated`、`continued-in`、`worktree-state`、`content-replacement`、`fork-context-ref`、`bridge-session`）。只補 #948 的 8 個名字，下一次仍會回退。

### 1.1 `api-request-blob` 的寫入端（2.1.296 程式讀出，未執行驗證）

- 寫入條件：`for(let{hash:w,message:H}of e.blobCandidates)if(!h.has(w))`。`h` 是重放索引，含已寫 blob 的 hash，以及由主 jsonl 的 `user`／`assistant` 行算出的 hash。所以 blob 只在**對不上任何對話行**時才寫，與「必已在主 jsonl」相反。
- `blobCandidates` 取自實際送出的 `params.messages`（或其裁切版），不是從 jsonl 讀回。差異可能只是請求端的改寫（推論），但不能排除只有 blob 有的文字。
- 啟用條件：來源是 main／subagent，且 `CLAUDE_CODE_ELEGANT_MEADOW`（三態布林；未設時看遠端旗標 `tengu_elegant_meadow`，預設關）。

## 2. 為什麼推翻 #827 §1「維持名單」

- #827 的理由是「未知進指紋是偏安全的失敗」。實際上這是第三次因簿記型別回退（#779、#918、#948），而登記表顯示還有大量未列名的型別。
- 未知型別的舊行為**從不把內容放進指紋**，只放型別名。它提供的保護只有「多了一行不認得的東西」，沒有提供內容完整性。
- #827 否決的另兩案仍然否決：版本化指紋（要改所有既有 hash）、無條件預設靜默（帶訊息的新型別會被吞）。本案對沒有 `[skip]` 行的 body 不改任何 hash。
- #918 否決「沒有 `message` 就靜默」的理由是不可測。本案的判斷是單一純函式，兩個方向都可轉紅（C-948-1、C-948-2）。

**誤擋殘餘（接受，PM）**：未知型別若帶非空字串 `message` 或非空 `content`，即使沒有 `role`、實際是簿記，仍會輸出 `[skip X]` 進指紋（偏安全的方向）。契約 C-948-9：未知型別、`message` 為非空字串、無 `role` → `[skip X]`。

**漏擋風險（接受）**：新版 Claude 若用新型別、且不經 `message` 承載使用者輸入或回覆（例如放在頂層 `content` 或 `data`），twin 不會擋，切換後那段不在閱讀版裡（raw 仍保留）。舊行為會擋下切換，但閱讀版一樣沒有那段內容。緩解只有告警與 `fingerprint_reading_rev`；告警不是閘門。

PM 已核准推翻。更小的案（只把名字加進 `_SILENT_TYPES`、不改規則）不採：其餘未列名型別仍會造成回退。

## 3. 設計

只動 `claude.py` 與 `fingerprint.py` 的一個值。

- 新增私有純函式 `_speaks(o) -> bool`：`_user_lines(o) is not None`，或 `message` 是 dict 且 `role` 是 `user`／`assistant`。沿用 `_user_lines`，字串 `message` 與沒有 `role` 的 `content` 才不會被靜默丟掉。
- `_take_turn`、`_turns` 的分支順序：handlers → `_SILENT_TYPES` → `_speaks(o)` 時 `[skip X]` → 靜默。兩條路共用 `_speaks`。
- 告警只在串流匯出路徑：`_Facts` 記 `Counter`（靜默丟掉的未知型別名），全檔讀完後用既有的 `base` 告警函式印**一行**。**每次匯出一行、跨次不去重**（定時同步會重複；去重要多存狀態，不做）。`turns()`／`_turns` 不告警。型別名不符 `[A-Za-z0-9_-]{1,64}` 者顯示 `?`；不印任何其他欄位。
- 沒有 `type` 欄位的行套用同一規則。`[skip X]` 照舊一律記為 `user` 回合，即使 `message.role` 是 `assistant`（既有行為，不改；role 只用來決定是否輸出）。
- `turns()` 的**預期改變**：不帶對話訊息的未知行不再產生 `[skip X]`。`_asked_without_an_answer` 與 `cli._converted_turns` 先濾掉 `[skip ` 行，`merge_turns` 再丟掉空回合，所以兩者結果不變；`content_turn_count` 的比較兩側用同一版 `turns()`。
- `_SILENT_BLOCKS`、未知 block 的 `[skip X]`、`_is_noise`、其他 adapter 不動。
- 註解要改：`_SILENT_TYPES` 上方的「An unknown type is never silently swallowed」與 `_asked_without_an_answer` docstring。
- SOLID／依賴方向：無新模組、無新依賴邊；單一判斷放在一處。

## 4. rev、重新匯出與現在的失敗

- rev +1：`_SILENT_TYPES` 與讀法都變了（D-918-1 的規則）。消費者的 `>= 2` 判斷照常通過；要確認有本修正需 `>= 3`。
- 現在卡住的 S，已存 body（舊版匯出）含 `[skip …]` 行。升版本身不改已存檔；下一次匯出或寫回會讓指紋**變一次**（不帶訊息的未知行消失；帶訊息的 blob 行仍在）。
- 因此不可在準備與驗證之間換版，否則會再得到一次 `s_changed_after_close`。順序：所有寫 S 的機器升版 → 以新版對 S 完成一次正常匯出並持久化 → 重新準備（取指紋、fork）→ 關閉 → 驗證。
- **sidecar／MLP 端**：不需改程式（程式未讀 MLP，屬推論）。需要：換上含本修正的 agora、進行中的切換作廢重做；若有寫死 `== 2` 的判斷要改 `>=`。

### 4.1 對 G2 的影響

- S 沒有 `api-request-blob`：本案解掉不帶對話訊息的簿記型別造成的回退（找不到寫入端的 5 個型別帶不帶訊息：未驗）。
- S 有 blob：升版後只要不再寫新 blob 就穩定；**準備之後又寫出新 blob，仍會 `s_changed_after_close`**。關閉前後會不會送出這類請求：未驗。
- 緩解（不改 agora）：被切換的 Claude session 以 `CLAUDE_CODE_ELEGANT_MEADOW=0` 啟動，依 §1.1 不再寫新 blob（由程式讀出，未實跑；要由 sidecar／MLP 端設）。
- 升版後仍回退時，操作員唯讀執行下列指令，只回傳型別名、次數與帶對話訊息的行數（近似 `_speaks`）：

```bash
python3 -I -c '
import collections, json, sys
c, m = collections.Counter(), collections.Counter()
for line in open(sys.argv[1], encoding="utf-8", errors="replace"):
    try:
        o = json.loads(line)
        t = str(o.get("type"))
        msg = o.get("message")
    except (ValueError, AttributeError):
        c["(unparsed)"] += 1
        continue
    c[t] += 1
    m[t] += isinstance(msg, str) or isinstance(msg, dict) and (msg.get("role") in ("user", "assistant") or "content" in msg)
for name, n in c.most_common():
    print(name, n, m[name])
' <session.jsonl>
```

## 5. 契約

新測試檔 `tests/unit/test_claude_fingerprint_948.py`（首行 `import _guard`）。「不變／改變」都指串流與非串流兩條路的 body 與 hash。

| 編號 | 契約 | 轉紅方式 |
|---|---|---|
| C-948-1 | 不認得的型別、不帶對話訊息 → body／hash 與沒有該行相同；raw 仍含該行。參數含 #948 的 8 個名字（不帶 `message`）與 `zzwidget` | 還原成無條件 `[skip X]` |
| C-948-2 | 不認得的型別（含 `api-request-blob`）帶 `message.role` `user`／`assistant`、非空字串 `message`、或無 `role` 但有非空 `content` → 有 `[skip X]`、hash 改變；再追加一行 hash 再變 | 改成未知一律靜默，或 `_speaks` 只看 `role` |
| C-948-3 | `message` 缺、空白字串、非字串非 dict、或 dict 無文字且 `role` 是其他值；沒有 `type` 且沒有訊息 → 靜默、不丟例外 | `_speaks` 只看「有沒有 `message` 鍵」 |
| C-948-4 | `api-request`、`api-request-shape` 即使帶 `message.role=user` 也靜默 | 從集合拿掉任一個 |
| C-948-5 | 真 `user`、`assistant`、`tool_use` 摘要仍進 body 並改變 hash | 讓 handlers 略過 |
| C-948-6 | 匯出含靜默未知行 → stderr 恰一行，含型別名與次數；行內其他欄位的哨兵字串不出現；不合字元集的型別名顯示 `?`；沒有未知行、或只走 `turns()` → 不印 | 拿掉告警、印整行、或每行印一次 |
| C-948-7 | `fingerprint_reading_rev == 3`；對照表 `READING_REV[3] == _SILENT_TYPES` | 沒升號或沒改對照表 |
| C-948-8 | 對 C-948-1～3 的輸入，`turns()` 與串流匯出的回合相同；`_asked_without_an_answer` 的結果與沒有未知行時相同 | 兩條路只改一條 |

C-948-5 可沿用 `test_c918_3_*`；既有 `_asked_without_an_answer` 測試不改。

### 5.1 既有測試（以 v1 規則在暫存副本試套，不含告警：942 passed、17 failed、19 skipped、2 xfailed；v2 的兩處修改未重跑）

只跑了 `test_claude*`、`test_agent_claude*`、`test_mem*`、`test_import_session_826`、`test_fingerprint*`，不是全套。`test_mem_golden` 全綠（golden md5 不變）。

| 紅的測試 | 改法（意圖不變） |
|---|---|
| `_779`：c4、c6 | 模擬舊讀法時，除了拿掉 `pr-link`，再把 `claude._speaks` patch 成恆真 |
| `_779`：c5 | `mystery` 行加上 `message.role` |
| `_918`：c4、c5（4 格） | 未知與近似名稱的行加上 `message.role`，仍驗精確比對 |
| `_918`：c9 | 同 c4 的舊讀法 patch |
| `_918`：c11、c12 | rev 3；`READING_REV` 加第 3 列，rev 2 列不動 |
| `test_agent_claude.py`：`test_turns_unknown_type_is_skipped_explicitly`、`test_append_native_ignores_a_line_type_it_does_not_know` | `zzwidget` 行加上 `message.role` |
| `test_agent_claude_stream.py`：`silent-and-unknown-types`、`random-3`、`random-15` | 沿用 #918 §5.1 的做法：只在比對前扣掉參考版中新差異的 `[skip X]` turn；凍結 fixture 不改。新增的 stderr 告警行也會使比對不同，需同樣扣掉（告警未試套，推論） |
| `test_import_session_826.py::test_c13_*` | `CAPS` 快照改 3 |

## 6. 範圍與行數

一個實作 PR：`claude.py`（約 +30）、`fingerprint.py`（1 行＋註解）、新測試檔（約 110）、§5.1 的既有測試（約 50）、`README.md` 兩處與 `docs/design.md` 的「認不得的型態」一句（Claude 頂層型別的例外；約 5 行）。估計值，未實作比對。

## 7. 未決

| 編號 | 誰決定 | 內容 |
|---|---|---|
| J-948-1 | 已決（PM 核准） | 推翻「未知頂層型別一律進指紋」（#779 C-5、D-918-1、D-827-1 ①） |
| J-948-2 | PM | 升版與重新準備 twin 的安排（§4） |
| J-948-3 | 已決（PM） | blob 維持進指紋（不靜默）；這次回退的關閉視窗裡沒有 blob。本 PR 不要求切換端設環境變數；之後若因 blob 回退再另單處理 |
