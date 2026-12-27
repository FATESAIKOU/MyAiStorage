# 上傳端刪除救援要先比內容，才能丟掉認領的條目（#1013）

- 工單：#1013（層級 d，架構師必經）；#1011 拆出
- 基準：`665b6410`。讀碼確認成立，並以臨時測試重現（測試未提交）
- 狀態：**設計，未實作**；作者 anthropic/claude-sonnet-5-6（架構師親寫）。非作者審查第一輪「要修」，本版已改

## 0. 判斷點

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1013-1 | 問題成立，做修正，不關單 | 三條路徑都重現（第 1 節） |
| J-1013-2 | 「已存下」只認**同一版**：子 session 的本機 `session.md` 就是這次另存會寫出的那一份（第 2 節） | 閱讀版是前綴不代表 raw 已存下（閱讀版不含工具結果等；分歧匯出、undo 都可能），header 的任何一欄都沒有「可再生」的保證。不放寬完成判準 |
| J-1013-3 | 證明不了就另存，多一份可接受 | 完成判準「沒有證明內容已存下的條目不丟」（PM 定方向） |
| J-1013-4 | 改一條既有測試（PM 已同意改資料）。**另需改它的一條斷言** | `test_an_uploader_that_finds_an_adopted_rescue_mints_nothing` 的子 session 改成照抄 X 條目；原本找舊 title「已另存的那份」的斷言要跟著改成條目的 title |
| J-1013-5 | 只改上傳端，不改前景救援（`cli.py`） | 工單範圍；前景疑點已另開 #1020 |
| J-1013-6 | **待 PM 決定**：三條 `test_cli_sync.py` 的「只另存一個」斷言要改，且與規格有出入 | 第 5 節 |

## 1. 現況與重現

`store._rescue_deleted` 認領 `outbox/X` 後，只要找到一個子 session 符合「`relation: continue`、同 agent、同 agent session id」，就刪掉認領的條目並回傳子 session，**不比任何內容**。

共同前置（假 Drive，`tests/unit/test_upload_batch.py` 的 `env`、`_stage`、`_kept_header`）：X 匯入並上傳確認；另一台刪掉 Drive 上的 `sessions/X`。

| 路徑 | 步驟 | 現況結果 |
|---|---|---|
| R-1 另存途中又寫入 | X 有更新條目 v1；`upload_batch` 另存出 Y，途中（包住 `store.remember`，Y 記下之後）對 X 再 `stage` v2（`update=True, kind="continue"`）；再跑一次 `upload_batch` | v2 被丟掉，Drive 與本機 outbox 都沒有 |
| R-2 只改 header | X 條目與子 session 內容相同；再寫一版只多一個 tag | tag 消失 |
| R-3 衝突另存 | X 條目是一邊的版本；子 session 帶 `conflict_from: X`、內容是另一邊；`upload_batch` | X 條目的版本被丟掉 |

R-1 是程式註解承諾保住的情況（「an edit landed in `folder` it stays for the next round」），下一輪卻丟掉。

要保留的沿用情境：上傳端在 `remember(Y)` 之後、刪 `.done-X` 之前中斷，`restore_done` 放回後再跑；Y 與條目是同一版，只應有一個 Y。

## 2. 設計

`_rescue_deleted` 現有的 `new_hdr`（另存要寫出的 header：`relation`、`parents = X 的 parents + agora:X`）**移到子 session 迴圈之前**組好；`agora.raw` 的 `pop` 留到 `stage` 前。比對和另存用同一份，不另寫一套規則。

`store.py` 加一個私有函式，只讀本機：

```python
def _holds(doc: Path, minted: dict, body: str) -> bool:
    """`doc` 的 session.md 是否就是這次另存會寫出的那一份；比不出來就是 False。"""
```

三項全部相等才是 True：

1. 閱讀版：整段相等。
2. raw 指紋：沒有 `agora.raw` 鍵是「無」；有這個鍵就必須是 mapping 且 `md5` 是 32 位小寫十六進位字串，否則比不出來。
3. header 其餘部分：只去掉 `id`、`agora.relation`、`agora.raw` 之後整個相等。

忽略的三項與理由：

- `id`：Y 本來就是新的。
- `agora.relation`：描述這一版怎麼來的，不是內容；Y 對 X 是 continue（既有篩選已要求），X 可能是 import。
- `agora.raw` 的其他子欄（size、layout、segments）：由 raw 本身決定或只是分段方式，內容由第 2 項比。

其他一律比，包括 `tags`、`generated`、`sources`、`created_at`、`updated_at` 與未知欄位：沒有一項當成可再生。

子 session 迴圈在原條件後多一個 `_holds(paths.mirror / child / "session.md", new_hdr, body)`。不符合就看下一個；都不符合就走現有的另存路徑。

## 3. 模組切割與 SOLID

只改 `src/agora/store.py`。新函式單一職責（判斷是否同一版），`_rescue_deleted` 的流程與簽名不變；沒有新模組、新相依、新鎖、新狀態檔，依賴方向不變。OCP／LSP／ISP／DIP：不涉及型別或介面擴充。

## 4. 介面契約

| 編號 | 契約 |
|---|---|
| C-1013-1 | 有符合既有篩選、且三項全部相等的子 session：沿用它，回傳其 ULID、刪掉認領、不建新 session，訊息仍是「沿用已另存的 …」 |
| C-1013-2 | 任一項不同就不沿用，**不論方向**：閱讀版任何差異（含子 session 是條目的延伸）、raw md5、或 header 任一欄只有一邊有或值不同。照現行另存建新 session（`parents` 含 X），內容是認領條目的版本，訊息仍是「存成了 …」 |
| C-1013-3 | 讀檔、解碼、解析或型別錯誤（檔案不在、權限／I/O 錯、壞 UTF-8、壞 YAML、header 或 `agora` 不是 mapping、`agora.raw` 格式不對）一律算比不出來，**兩邊壞得一樣也算**；該候選之後仍看下一個。只抓 `(OSError, ValueError, TypeError, KeyError, AttributeError)`，不寫 `except Exception`（`test_c70` 會紅） |
| C-1013-4 | 多個符合篩選的子 session：任一個通過就沿用 |
| C-1013-5 | 證明以**比較當下**本機 `session.md` 為準，不加鎖（L-1013-2）。另存本身失敗維持現行：條目放回、回傳 `None` |
| C-1013-6 | 比對不呼叫 Drive、不讀 raw 檔；函式簽名、呼叫端、狀態檔格式不變 |

## 5. 對既有行為的影響（需 PM 決定）

前景沿用上傳端剛另存的 Y、寫進較新的對話後，把舊的 `outbox/X` 放回（#59／#65）。下一輪上傳端拿舊條目比 Y，**不是同一版，所以會再另存一份** Y'（內容是舊版，`parents` 含 X）。沒有資料遺失，但多一份。

- 三條既有測試因此變紅，斷言要從「只另存一個」改成「Y 加一份舊版」：`test_an_adopted_claim_goes_back_to_the_outbox`、`test_the_recheck_adopt_write_survives_a_collision`、`test_timeout_mint_clears_only_its_own_claim`。新斷言：除 X 外恰有兩個；原本的 Y 仍含本輪新增那一段，另一個不含、`parents` 含 X。
- **與規格的出入**：`openspec/specs/session-continue/spec.md:89`「同一段工作 MUST 只另存成一個新的 Session」。一般情境（同檔「途中被刪」「離線期間被刪」兩個 Scenario）不受影響，只有「另存後同一個 X 又被放回或寫入」的競態會多一份。建議 PM 在本單附 spec 修訂，例如：「上傳端手上的條目和已另存的 Session 不是同一版時 MAY 再另存一份」。規格由 PM 定。
- 本輪寫進 Y 之後，寫回目標切到 Y，Y' 的 `parents` 只有 X，不會被挑到（讀碼推論）。若本輪寫 Y 失敗、目標還是 X，之後 `_saved_as` 挑 ULID 最大的，可能寫到 Y'；寫的是完整匯出，內容不少，但接續會換到另一份（讀碼推論，未重現）。
- 不想改規格與斷言，就要另存「哪個認領版本已進了哪個 Session」的持久紀錄；那是新機制，不在本單。

## 6. 範圍、精簡與已知限制

- 實作約 30 行，測試約 150 行。
- 不做：不改子 session 的篩選條件、不改前景 `_save_continue`、不改 #1014 的紀錄、不加鎖、不加 Drive 查詢。
- 沒選的案：一律不沿用（中斷重跑固定多一份，C-1013-1 的情境白丟）；閱讀版延伸就沿用（本版撤掉，見 J-1013-2）；比時間（不是證明）；比 raw 前綴或解析對話（不是每個 agent 的 raw 都只會附加，且 `store.py` 會反向依賴 adapter）。
- L-1013-1：子 session 是否還在雲端、是不是這一版，只依本機索引與鏡像。別台刪了或改了子 session 而本機還沒同步時，仍可能丟掉條目（現行相同）。
- L-1013-2：比較之後、刪 `.done-X` 之前，子 session 可能被另一個寫入方改版。結果和「刪掉之後才改版」或「另存出新的 Y 之後它被改版」相同：都是那個 session 的一般改版。
- L-1013-3：另存後的去重只在 Y 通過既有篩選、且已進索引時成立。條目沒有 agent session id、另存出的 Y 不是 `continue`（非 continue 的更新且 X 原本也不是）、或在 `stage` 與 `remember` 之間中斷時，重送會再建一份；**每中斷一次多一份**。現行相同，本單不改篩選。另外 Y 在重跑前又被改版，也會多一份。建議另開單處理持久關聯。

## 7. 與 #1011／#1014 的互動

- 不改 `version_accepted`、`raw-written` 紀錄、`by_source`。
- 修正後 X 可能有兩個同來源的子 session（Y 與 Y'，彼此不是父子）。
- `import`（#1014）：依新到舊挑第一個版本被接受的候選。Y' 沒有 `raw-written` 紀錄，除非內容等於這次 export，否則不會被原地覆寫；都不接受就另存（即 L-1014-2 的多一份）。
- `continue` 寫回（#1011）：見第 5 節；寫之前仍有版本比對，不接受就走衝突另存。
- 兩個兄弟子 session 不符合 `_rescued_pair`（只認父子），同步時可能多印一行「來自同一個來源 Session」（讀碼推論）。

## 8. 測試策略

實作者先寫紅測試，放 `tests/unit/test_upload_batch.py`。「只差一項」的測試要讓另外兩項真的相等；斷言看 Drive 上的 raw md5／閱讀版／header 欄位，不看 title（子 session 常沿用同一個 title，斷言會空過）。

| 測試 | 內容 | 現況 | 契約 |
|---|---|---|---|
| T-1 | R-1 | 紅 | C-1013-2 |
| T-2 | R-2（只差 tag） | 紅 | C-1013-2 |
| T-3 | 只差 raw md5 | 紅 | C-1013-2 |
| T-4 | 只差閱讀版（兩個方向：子較長、子較短）；子較長且 raw 不同（分歧匯出） | 紅 | C-1013-2 |
| T-5 | header 單邊差異，參數化：`sources` 只在 X／只在子；`generated`；`agora` 下的其他鍵；`conflict_from`（R-3） | 紅 | C-1013-2 |
| T-6 | 另存後中斷、`restore_done`、再跑 → 只有一個 Y | 綠，須保持 | C-1013-1 |
| T-7 | 子 session 照抄 X 條目 → 沿用（J-1013-4 那條） | 綠，須保持 | C-1013-1 |
| T-8 | 壞候選（索引後弄壞鏡像：缺檔、壞 UTF-8、壞 YAML、`agora.raw` 非 mapping、讀檔丟 `OSError`）→ 另存；壞的加好的（兩種建立順序）→ 沿用好的 | 紅 | C-1013-3、4 |
| T-9 | 第 5 節三條斷言修改 | — | C-1013-2 |

改壞驗證：拿掉閱讀版比對，T-4 紅；拿掉 raw md5 比對，T-3 紅；拿掉 header 比對或多忽略 `sources`，T-2／T-5 紅；`_holds` 一律 False，T-6、T-7 紅；例外清單拿掉 `ValueError`，T-8 紅。

完成判準：上表轉綠，其餘單元測試保持綠。

設計時以暫時原型驗過（原型未提交）：和刪除救援有關的 13 個單元測試檔 755 條，紅的是第 5 節三條、J-1013-4 那一條（資料未改）與 `test_c70`（原型用了 `except Exception`）。改成列舉例外型別、並照 J-1013-4 改資料與斷言後，`test_c70` 與 `test_upload_batch.py` 全過。臨時情境 R-1、只差 tag／raw／閱讀版、中斷重跑沿用共 5 條通過。
