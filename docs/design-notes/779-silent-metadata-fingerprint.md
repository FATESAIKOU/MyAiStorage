# 779：Claude 中繼資料與內容指紋

狀態：設計提案，待非作者審查與 PM 裁定。基於 97de27c8 的程式與 repo 內合成資料；未讀真實 session，未驗證 Claude 各版本關閉時所有事件。

## 建議

選 A：在 `src/agora/agents/claude.py` 的 `_SILENT_TYPES` **只加入 `pr-link`**。串流 `_take_turn` 與非串流 `_turns` 共用此集合，兩條路都要測。raw 保留原始事件；reading 匯出忽略此已知中繼資料。未知頂層及未知 block 保持 `[skip X]`，以免新型別可能承載的資訊悄悄消失；新型別經證據確認後再逐一納入 silent。這不保證未來其他未知中繼資料不會改 hash。

`format_reading` 會合併相鄰同角色 turn：移除標記可能連同 `## user`、空行及原本被標記分開的兩段 user turn 一起改變，不能把舊 body 作文字刪行視為等價的新匯出。只有重新從 raw 匯出或後續寫回才轉換；現存檔、既有 fork 和遠端不會因升版自行改寫。若歷史 raw 含多個 pr-link，首次新匯出會一起消失，故升版前保存的舊指紋可能與首次新匯出不等，即使沒有真正新訊息。

## 選項與相容性

| | A：匯出時靜默 pr-link | B：hash 時過濾 `[skip …]` 行 | C：從結構化 raw 算另一種語意指紋 |
|---|---|---|---|
| 既有 body | 未動；重新匯出後標記消失，角色合併也可能變 | 未動；重新匯出仍有標記 | 未動；視是否另改匯出，原則上不動 |
| 同一現存 body 的新舊 hash | 相同，仍為原始 body UTF-8 SHA-256；重新匯出後一般不同 | 含標記時不同；還須定義空 turn、合併、換行及其他 agent，以免只刪行仍不穩定 | 通常不同；需要明確版本、raw 可用性與所有來源的語意 |
| 使用者原文 `[skip pr-link]` | 保留在 reading/hash；僅按頂層 type 過濾。現有列表標題／預覽的 `_line_text` 本來另有按前綴排除行的行為，不在本單 | 純文字無法分辨使用者原文與合成標記，會漏判；僅限 Claude 或精確整行也無法解決 | 有來源身分即可區分，但舊資料缺 raw 時無法可靠重建 |
| 混版 | 同一存檔兩版一致；舊版重新匯出保留標記、新版移除，跨版本比較一般不等；可能互相覆寫使指紋震盪 | 同一舊 body 就可不等，跨版混用範圍更大 | 需雙版本協商及遷移，不適合緊急修復 |

B 若過濾所有 skip 也會忽略未知內容與其他 agent 的標記，不採。C 若新增獨立版本化介面和雙軌遷移可以另案評估；不得把既有 `sha256:` 值換成不同語意卻假裝可互比。

**雲端與比較者。** 目前 `content_fingerprint` 是 `show`／`search --fingerprint` 對持久化 body 即時計算的 `sha256:`，repo 未見把它寫入雲端 header；題目所稱「已存雲端 header 的 hash」不應假設存在。若外部消費者自行保存舊指紋，A 在首次重新匯出後可能對不上；原封不動的舊檔仍相同。pull/sync 搬運、檢查檔案及 raw 的 MD5／清單，不比較此 SHA-256；push 的受租約管理更新透過 `publish`／`lease.base_check` 比較整份 `session.md` 的 base MD5 與遠端 MD5，不是內容指紋。body 改變會改整檔 MD5，若另一寫者已更新遠端仍可依現有規則拒絕 stale-base，不能繞過租約。sidecar twin 會比較先前保存與之後查詢的內容指紋，不等應拒絕切換；跨版／首次新匯出可誤退，不能把不等強制視為相等。sidecar 內部實作未在本次核實。

**換版**：同一 twin 操作的準備、關閉與驗證須使用同一新版匯出者；在安全點先以新版完成一次正常匯出並確定已持久化，再以同版重新取得準備指紋和 fork，之後關閉、重新查詢再比較。舊版寫者不得在這個期間寫入同一 session；不滿足或有 pending／同步不明時中止並重新準備，保留既有安全檢查。單純兩邊執行新版但準備指紋仍取自舊 body 並不夠。部署與同步操作由 PM 安排，這是操作條件，不是程式能保證的跨機鎖。

header 格式、`agora.header` 版本、hash 演算法及輸出格式不變，不遷移已存資料。建議 capabilities schema／version 不變：沒有新增可協商能力，現有 `fingerprint_stable` 也不能辨認此修正；若需要自動 gate 新版寫者，應另定明確 capability 與版本並由消費者實作，不能只依既有旗標推斷。版本或部署 gate 由 PM 決定。

## 型別盤點與範圍

`_SILENT_TYPES` 現有 attachment、queue-operation、atis-latch、last-prompt、cost-state、mode、summary、meta、file-history、system；user／assistant 走訊息解析。repo 的 `tests/fixtures/claude/*.jsonl` 可解析的頂層型別是 user、assistant、attachment、summary、queue-operation、last-prompt、cost-state、mode、system；後七者已靜默。`tests/unit/test_claude_reopen.py` 有未列入的 `file-history-snapshot`；`claude.py` 註解提及真 session 末尾可能有 `progress`、`custom-title`，也未列入。工單證實 `pr-link` 在關閉時出現；以上其餘型別僅代表 repo 測例或註解，**不能推論它們必在關閉時出現或一定全是無內容中繼資料**。不憑名稱將它們一起靜默；若未來證據確認造成誤退再另案。無法由這些資料完整盤點外部程式所有版本的關閉事件。

reading 不含 tool result／thinking；僅結果變更時 hash 不變，raw 仍可變。沿用 #683 的 body 指紋取捨：快速查詢不下載大量 raw；它不是完整上下文或安全性證明。此次不擴大到 tool result；若 twin 必須偵測這類變化，需另設版本化完整性契約與成本評估。

## 契約（各項可轉紅）

- C-1：合成 Claude raw，從同一份前綴匯出，再只追加頂層 `pr-link`；經實際串流匯出、`reading_of` 與 `content_fingerprint`，body 和 hash 均完全相同；raw 仍含追加事件。移除 silent 項即紅。
- C-2：同一前綴分別追加有可閱讀文字的真 user 和 assistant 訊息，body/hash 各變；同時測 pr-link 夾在同角色 user 訊息之間，確認 turn 合併與無 pr-link 基準一致。
- C-3：真 user 訊息單獨為 `[skip pr-link]`，reading 保留該字串、與沒有該訊息的 hash 不同；再測多行文字中該字串及 assistant 原文。只要求 reading/hash，不改既有 title/preview。
- C-4：舊 body 含標記時，以新舊相同 SHA-256 規則讀取其原位元組（含 CRLF）得到相同值；不執行重新匯出時不改檔。以合成舊 raw 含多個 pr-link 生成舊 body／新 body，驗證新匯出會移除所有標記、原始碼有真訊息的內容不消失，兩者 hash 可不同；其後再追加 pr-link 不變。測試不靠人工刪行生成新 body。
- C-5：同一 raw 分別經串流匯出 `reading_of` 與非串流 `turns`／`reading`，包含 pr-link、相鄰角色、未知頂層型別與未知 block，body 相等；未知型別仍呈現 `[skip X]` 並參與 hash。
- C-6：合成新舊匯出者分別生成同一含 pr-link 的 body，證明跨版本指紋可能不等；準備與關閉都使用新版且先完成舊資料重新匯出時，僅追加 pr-link 的前後指紋相等。外部 twin 若提供測試替身，另驗不等仍拒絕、不得放寬比較；不假稱本 repo 測到外部部署。
- C-7：同一 body 的 show、search 與直接計算一致；支持 header、`sha256:` 格式和 unsupported fail-closed 不變；能力與 header 版本依裁定固定。沿用既有 fingerprint 測試，且驗 CR 換行不被正規化。
- C-8：只變 tool result 的合成 raw，reading/hash 不變但 raw 不同；明確鎖定本次不涵蓋的缺口。
- C-9：用 fake Drive 的既有測試基礎驗舊 body 更新為新 body 後，租約管控的遠端 base MD5 不同仍依原規則 stale-base 拒絕；pull/push 不拿內容 SHA 當檔案校驗。

## 實作清單與公開介面

一個實作 PR：`src/agora/agents/claude.py` 加一個集合項；`tests/unit/` 新增或擴充 Claude 匯出與 fingerprint 測試，使用既有隔離 fixture、fake Drive，測試模組首行 `import _guard`。檢查既有 fixture／參考實作的等價斷言並按新契約調整，不刪掉未知型別測試。相關文件更新使用者文件中 fingerprint 的限制與混版／重新匯出操作，並更新 `docs/architecture/overview.md` 如有必要；主 spec 若需同步由 PM 安排。CLI 簽章、header、raw 格式、capabilities 不變；可觀察變更是新 Claude 匯出的 reading 與其指紋。

## PM 待決

1. 核准 A 的刻意範圍及首次重新匯出造成一次性指紋變更；安排換版安全點、舊寫者停用與重新準備 twin。
2. 是否需要可機器辨識的新版 capability／消費者 gate？建議本次不加，採協調換版；若必須自動判定，先設計雙方契約與測試。
3. 是否接受 tool result 的既有盲點及其他未知型別仍可能誤退？建議接受，另案處理有證據的缺口。
