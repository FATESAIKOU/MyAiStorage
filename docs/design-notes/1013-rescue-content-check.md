# 上傳端刪除救援要先比內容，才能丟掉認領的條目（#1013）

- 工單：#1013（層級 d，架構師必經）；#1011 拆出
- 基準：`665b6410`。讀碼確認成立，並以臨時測試重現（測試未提交）
- 狀態：**設計，未實作**；作者 anthropic/claude-sonnet-5-6（架構師親寫，需非作者審查）

## 0. 判斷點

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1013-1 | 問題成立，做修正，不關單 | 三條路徑都重現（第 1 節） |
| J-1013-2 | 「已存下」看子 session 的本機 `session.md`：使用者欄位相同，而且是**同一版**（閱讀版與 `agora.raw.md5` 都相同）或**延伸**（子 session 的閱讀版以條目的閱讀版開頭且更長） | 使用者欄位＝`id`、`agora`、`generated`、`sources` 以外的頂層欄位（`cli.py` 另存時沿用的同一組）。只要求全相等會破壞 #59／#65 的正常流程：前景沿用 Y、寫進較新的對話後放回舊條目，實測 3 條既有測試變紅 |
| J-1013-3 | 證明不了就另存，寧可多一份 | 完成判準「沒有證明內容已存下的條目不丟」 |
| J-1013-4 | 改一條既有測試的資料（**PM 確認**） | `test_an_uploader_that_finds_an_adopted_rescue_mints_nothing` 的子 session 內容與 X 條目不同，卻要求沿用，正是本單要改的行為。子 session 改成照抄 X 條目，斷言不變 |
| J-1013-5 | 只改上傳端，不改前景救援（`cli.py`） | 工單範圍；前景的疑點見第 5 節 |

## 1. 現況與重現

`store._rescue_deleted` 認領 `outbox/X` 後，只要找到一個子 session 符合「`relation: continue`、同 agent、同 agent session id」，就刪掉認領的條目並回傳子 session，**不比任何內容**。

共同前置（假 Drive，`tests/unit/test_upload_batch.py` 的 `env`、`_stage`、`_kept_header`）：X 匯入並上傳確認；另一台刪掉 Drive 上的 `sessions/X`。

| 路徑 | 步驟 | 現況結果 |
|---|---|---|
| R-1 另存途中又寫入 | X 有更新條目 v1；`upload_batch` 另存出 Y，途中（包住 `store.remember`，Y 記下之後）對 X 再 `stage` v2（`update=True, kind="continue"`）；再跑一次 `upload_batch` | v2 被丟掉，Drive 與本機 outbox 都沒有 |
| R-2 只改 header | X 條目與子 session 內容相同；再寫一版只多一個 tag | tag 消失 |
| R-3 衝突另存 | X 條目是一邊的版本；子 session 帶 `conflict_from: X`、內容是另一邊；`upload_batch` | X 條目的版本被丟掉 |

R-1 是程式註解承諾保住的情況（「an edit landed in `folder` it stays for the next round」），下一輪卻丟掉。

要保留的兩個沿用情境：

- 上傳端在 `remember(Y)` 之後、刪 `.done-X` 之前中斷；`restore_done` 放回後再跑。Y 與條目是同一版。
- 前景沿用別人剛另存的 Y、把本次 export 寫進 Y，之後放回舊的 `outbox/X`（#65）。Y 是條目的延伸；`sources` 可能多一筆。

## 2. 設計

`store.py` 加一個私有函式，只讀本機：

```python
def _holds(doc: Path, header: dict, body: str) -> bool:
    """`doc` 的 session.md 是否已含這筆認領條目的內容；讀不出就是 False。"""
```

```
使用者欄位不同            -> False
閱讀版相同                -> raw md5 相同（兩邊都沒有算相同）
閱讀版不同                -> 條目閱讀版非空，且子的閱讀版以它開頭
```

兩邊都用 `h.split_document` 解析。`_rescue_deleted` 的子 session 迴圈在原條件後多一個 `_holds(paths.mirror / child / "session.md", hdr, body)`。不符合就看下一個子 session；都不符合就走現有的另存路徑。

## 3. 模組切割與 SOLID

只改 `src/agora/store.py`。新函式單一職責（判斷內容是否已存下），`_rescue_deleted` 維持原本的流程與簽名；沒有新模組、新相依、新狀態檔，依賴方向不變。OCP／LSP／ISP／DIP：不涉及型別或介面擴充。

## 4. 介面契約

| 編號 | 契約 |
|---|---|
| C-1013-1 | 有符合既有篩選、使用者欄位相同、且閱讀版與 raw md5 都相同的子 session：沿用它，回傳其 ULID、刪掉認領、不建新 session，訊息仍是「沿用已另存的 …」 |
| C-1013-2 | 同上，但子 session 的閱讀版是條目閱讀版的延伸（條目非空）：同樣沿用 |
| C-1013-3 | 其他情況（使用者欄位不同、閱讀版不是延伸、閱讀版相同但 raw md5 不同）：不沿用；照現行另存建新 session（`parents` 含 X），內容是認領條目的版本，訊息仍是「存成了 …」 |
| C-1013-4 | 子 session 的本機 `session.md` 不存在、讀不到或解析失敗：當成沒有證明，另存；不拋例外、不讓該輪失敗 |
| C-1013-5 | 多個符合篩選的子 session：任一個通過就沿用，不因第一個不通過而停 |
| C-1013-6 | 比對不呼叫 Drive、不把 raw 讀進記憶體；函式簽名、呼叫端、狀態檔格式不變 |

## 5. 範圍、精簡與已知限制

- 實作約 20 行，測試約 120 行。
- 不做：不改子 session 的篩選條件、不改前景 `_save_continue`、不改 #1014 的紀錄、不加 Drive 查詢。
- 沒選的案：一律不沿用，或只沿用完全相同的版本（#59／#65 會固定多一份，既有測試紅）；比時間（不是證明）；比 raw 前綴或解析對話（不是每個 agent 的 raw 都只會附加，且要把 raw 讀進來、`store.py` 反向依賴 adapter）。
- L-1013-1：子 session 是否還在雲端只依本機索引（`cloud_has`）。別台把子 session 也刪了而本機還沒同步時，內容相同的條目仍會丟（兩份相同內容都被刪），與現行相同。
- L-1013-2：「延伸」只用閱讀版證明。閱讀版不含的資料（工具呼叫等）靠的是同一個 agent session id 的對話只往後長；較早版本的 raw 本身不另外保留。
- L-1013-3：對話 undo 之後、比子 session 短的版本會被視為已含（文字都在子 session 裡，但「已 undo」這件事不保留）。
- L-1013-4：閱讀版若不是逐字往後長（例如最後一輪抓到一半），會判成沒證明而多存一份，不會遺失。
- **觀察，不在本單（讀碼推論，未重現）**：前景 `_save_continue` 走另存時，在存下新 session **之前**就刪掉 `outbox/X`，也不比內容；新版本取自本次 export，若 `outbox/X` 是別的寫入方（例如另一個終端的 `import --session`）放的，內容可能沒被帶走。建議 PM 決定是否另開單。

## 6. 與 #1011／#1014 的互動

- 不改 `version_accepted`、`raw-written` 紀錄、`by_source`。
- 修正後 X 可能有兩個同來源的子 session（舊 Y 與新 Y'，彼此不是父子）。
- `import`（#1014）：依新到舊挑第一個版本被接受的候選。Y' 沒有 `raw-written` 紀錄，除非內容等於這次 export，否則不會被原地覆寫；都不接受就另存（即 L-1014-2 的多一份）。
- `continue` 寫回（#1011）：`_saved_as` 取 ULID 最大的子 session，可能改寫到 Y'；寫之前仍有版本比對，不接受就走衝突另存。
- 兩個兄弟子 session 不符合 `_rescued_pair`（只認父子），同步時可能多印一行「來自同一個來源 Session」（讀碼推論）。

## 7. 測試策略

實作者先寫紅測試，放 `tests/unit/test_upload_batch.py`。**每條只讓一個維度不同**，斷言看 Drive 上的 raw md5／閱讀版／tag，不看 title（子 session 常沿用同一個 title，斷言會空過）。

| 測試 | 內容 | 契約 |
|---|---|---|
| T-1 | R-1（現況紅） | C-1013-3 |
| T-2 | 只差 tag（現況紅） | C-1013-3 |
| T-3 | 閱讀版相同、只差 raw（現況紅） | C-1013-3 |
| T-4 | 子 session 照抄 X 條目 → 沿用（改既有測試的資料） | C-1013-1 |
| T-5 | 另存後中斷、`restore_done`、再跑 → 只有一個 Y | C-1013-1 |
| T-6 | 子 session 是條目的延伸（`sources` 多一筆）→ 沿用；另有 `test_cli_sync.py` 的 `test_an_adopted_claim_goes_back_to_the_outbox`、`test_the_recheck_adopt_write_survives_a_collision`、`test_timeout_mint_clears_only_its_own_claim` 守整條流程 | C-1013-2 |
| T-7 | 子 session 的 mirror `session.md` 移除 → 另存 | C-1013-4 |
| T-8 | 兩個子 session，只有一個通過 → 沿用通過的那個（兩種建立順序） | C-1013-5 |

改壞驗證：拿掉使用者欄位比對，T-2 紅；拿掉「閱讀版相同時比 raw md5」，T-3 紅；拿掉延伸分支，T-6 紅；延伸分支改成一律 True，T-1 紅。

完成判準：上表轉綠，其餘單元測試保持綠。設計時以暫時原型驗過：和刪除救援有關的 13 個單元測試檔只有 J-1013-4 那一條失敗（原型未提交；紅測試由實作者寫）。
