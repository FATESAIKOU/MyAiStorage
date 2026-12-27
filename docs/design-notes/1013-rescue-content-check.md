# 上傳端刪除救援要先比內容，才能丟掉認領的條目（#1013）

- 工單：#1013（層級 d，架構師必經）；#1011 拆出
- 基準：`665b6410`。讀碼確認成立，並以臨時測試重現（測試未提交）
- 狀態：**設計，未實作**；作者 anthropic/claude-sonnet-5-6（架構師親寫）。非作者審查三輪，本版照 PM 裁定改；不再開第四輪設計審查

## 0. 判斷點

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1013-1 | 問題成立，做修正，不關單 | 三條路徑都重現（第 1 節） |
| J-1013-2 | 「已存下」只認**同一版**：子 session 的本機閱讀版、有效 raw 指紋與指定 header 欄位，和這次另存要寫的相等（第 2 節） | 閱讀版是前綴不代表 raw 已存下（閱讀版不含工具結果等；分歧匯出、undo 都可能），header 的任何一欄都沒有「可再生」的保證 |
| J-1013-3 | 比不出來就另存，多一份可接受 | PM 定方向 |
| J-1013-4 | 改一條既有測試的**資料**，斷言不變（PM 已裁定） | `test_an_uploader_that_finds_an_adopted_rescue_mints_nothing`：X 的更新版 title 改成「已另存的那份」，子 session 照抄 X 條目 |
| J-1013-5 | 只改上傳端，不改前景救援（`cli.py`） | 工單範圍；前景疑點已另開 #1020 |
| J-1013-6 | 三條 `test_cli_sync.py` 斷言要改，spec 加 MUST 例外（PM 已裁定） | 第 5 節 |
| J-1013-7 | **本單只管「沿用子 session 時丟掉條目」這條路**，不宣稱所有路徑都不丟（PM 已裁定） | 另存失敗放回、比對後的競態、raw 是否真的拿得到、重複中斷，切到 #1021（第 6 節） |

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
    """`doc` 的閱讀版、raw 指紋、指定 header 欄位是否和另存要寫的相等；比不出來就是 False。"""
```

三項全部相等才是 True：

1. 閱讀版：整段相等。
2. raw 指紋：沒有 `agora.raw` 鍵是「無」；有這個鍵就必須是 mapping 且 `md5` 是 32 位小寫十六進位字串，否則比不出來。
3. header 其餘部分：只去掉 `id`、`agora.relation`、`agora.raw` 之後整個相等，而且**型別敏感**：任何深度的值與 mapping 的鍵，型別和值都要一樣（`true`≠`1`、`false`≠`0`、`1`≠`1.0`≠`"1"`）。不能直接用 dict `==`；建議兩邊各做 `yaml.safe_dump(…, sort_keys=True, allow_unicode=True)` 後比字串（鍵順序不算差異）。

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
| C-1013-2 | 任一項不同就不沿用，**不論方向**：閱讀版任何差異（含子 session 是條目的延伸）、raw md5、或 header 任一欄只有一邊有、型別不同或值不同。照現行嘗試另存新 session（`parents` 含 X），內容是認領條目的版本，訊息仍是「存成了 …」 |
| C-1013-3 | 子 session 這一側讀檔、解碼、解析或型別錯誤（檔案不在、權限／I/O 錯、壞 UTF-8、壞 YAML、header 或 `agora` 不是 mapping、`agora.raw` 不是 mapping、沒有 `md5`、`md5` 不合格式）一律算比不出來，**兩邊壞得一樣也算**；該候選之後仍看下一個。只抓 `(OSError, ValueError, TypeError, KeyError, AttributeError)`，不寫 `except Exception`（`test_c70` 會紅） |
| C-1013-4 | 多個符合篩選的子 session：任一個通過就沿用 |
| C-1013-5 | 認領條目本身資料異常時**不沿用**，其餘維持 `_rescue_deleted` 現行行為、本單不改：讀檔 `OSError`、header 解析失敗、`agora.raw` 有值但 `md5` 不合格式（`raw_name` 丟 `StoreError`）→ 放回 `outbox/X`、回傳 `None`；**壞 UTF-8 → `UnicodeDecodeError` 不在現行的 except 清單，向上拋、`.done-X` 留著**；`agora` 不是 mapping → 組 `new_hdr` 時丟 `TypeError`、`.done-X` 留著。`.done-X` 由 `restore_done` 放回（其限制見 L-1013-1）。`new_hdr` 移到迴圈前不得讓異常條目多出一條刪除路徑 |
| C-1013-6 | 比對不呼叫 Drive、不讀 raw 檔；函式簽名、呼叫端、狀態檔格式不變 |

信任前提：兩側 header 的 `agora.raw.md5` 視為各自 raw 的指紋（`stage` 寫入時算出）；比對不重讀 raw 驗證，也不確認 raw 現在還拿得到（L-1013-3）。

## 5. 對既有行為的影響

前景沿用上傳端剛另存的 Y、寫進較新的對話後，把舊的 `outbox/X` 放回（#59／#65）。下一輪上傳端拿舊條目比 Y，**不是同一版，所以會再另存一份** Y'（內容是舊版，`parents` 含 X）。這次沒有資料遺失，但多一份。

- 實作 PR 改三條既有測試的斷言，從「只另存一個」改成「Y 加一份舊版」：`test_an_adopted_claim_goes_back_to_the_outbox`、`test_the_recheck_adopt_write_survives_a_collision`、`test_timeout_mint_clears_only_its_own_claim`。新斷言：除 X 外恰有兩個；原本的 Y 仍含本輪新增那一段，另一個不含、`parents` 含 X。
- 實作 PR 同時改 `openspec/specs/session-continue/spec.md`（現行 :89「同一段工作 MUST 只另存成一個新的 Session」）加例外（PM 裁定）：「上傳端條目與已另存的 Session 不是同一版時 MUST 再另存一份、不得丟掉」。這裡保證的是沿用這條路；其他路徑見 #1021。
- 這個例外是比對結果的處置，不保證另存在 I/O 失敗時一定成功，也不涵蓋其他復原路徑（#1021）。
- 本輪寫進 Y 之後，寫回目標切到 Y，Y' 的 `parents` 只有 X，不會被挑到（讀碼推論）。若本輪寫 Y 失敗、目標還是 X，之後 `_saved_as` 挑 ULID 最大的，可能寫到 Y'；寫的是完整匯出，內容不少，但接續會換到另一份（讀碼推論，未重現）。

## 6. 範圍、精簡與已知限制

- 實作約 30 行，測試約 160 行。
- 不做：不改子 session 的篩選條件、不改 `_put_back`、不改前景 `_save_continue`、不改 #1014 的紀錄、不加鎖、不加 Drive 查詢。
- 沒選的案：一律不沿用（中斷重跑固定多一份，C-1013-1 的情境白丟）；閱讀版延伸就沿用（已撤，見 J-1013-2）；比時間（不是證明）；比 raw 前綴或解析對話（不是每個 agent 的 raw 都只會附加，且 `store.py` 會反向依賴 adapter）。

以下限制都是**現行就有的路徑**，本單不處理（讀碼推論，未重現）。前四項在 #1021：

- L-1013-1（#1021）：另存失敗、或中斷後放回認領版時，`outbox/X` 已有新條目，認領版會被 `_put_back` 刪掉；新條目不一定包含它。
- L-1013-2（#1021）：比較之後、刪 `.done-X` 之前，子 session 被另一個寫入方或同步換成不含條目內容的版本，條目仍會被刪。
- L-1013-3（#1021）：只比本機鏡像的 header。子 session 的 raw 之後在雲端被移除或替換、本機未同步也沒抓過 raw 時，仍會沿用並丟掉條目。子 session 在別台被刪或改版而本機索引落後，同理。
- L-1013-4（#1021）：另存後的去重只在 Y 通過既有篩選、且已進索引時成立。條目沒有 agent session id、Y 不是 `continue`、或在 `stage` 與 `remember` 之間中斷時，重送會再建一份，**每中斷一次多一份**。Y 在重跑前又被改版，也會多一份（這項是多存，不是遺失）。
- L-1013-5：認領版的 `agora.raw` 是空值（手改或損壞才會發生）時，現行另存不帶 raw 檔。本單不改。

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
| T-7 | 子 session 照抄 X 條目 → 沿用（J-1013-4 那條，只改資料） | 綠，須保持 | C-1013-1 |
| T-8a | 壞候選（索引後弄壞鏡像：缺檔、壞 UTF-8、壞 YAML、`agora` 非 mapping、`agora.raw` 非 mapping、缺 `md5`、`md5` 不合格式、讀檔丟 `OSError`）→ 另存；壞的加好的（兩種建立順序）→ 沿用好的 | 「另存」各案紅 | C-1013-3、4 |
| T-8b | 兩側都沒有 raw 且其餘相同 → 沿用；只有一側有 raw → 另存 | 前者綠、後者紅 | C-1013-1、2 |
| T-8c | 認領版異常且有子 session，直接呼叫 `_rescue_deleted`：`md5` 不合格式 → 回 `None`、`outbox/X` 原樣；壞 UTF-8 → 丟 `UnicodeDecodeError`、`.done-X` 原樣；`agora` 非 mapping → 丟 `TypeError`、`.done-X` 原樣 | 綠，須保持 | C-1013-5 |
| T-8d | 型別不同：未知欄位 `true`／`1`、`false`／`0`，含巢狀清單與 mapping → 另存 | 紅 | C-1013-2 |
| T-9 | 第 5 節三條斷言修改 | — | C-1013-2 |

改壞驗證：拿掉閱讀版比對，T-4 紅；拿掉 raw md5 比對，T-3 紅；拿掉 header 比對或多忽略 `sources`，T-2／T-5 紅；header 改用 dict `==`，T-8d 紅；`_holds` 一律 False，T-6、T-7 紅；例外清單拿掉 `ValueError`，T-8 紅。

完成判準：上表轉綠，其餘單元測試保持綠；**沿用子 session 這條路上，沒有比出同一版的條目不丟**（依本機鏡像；其他路徑見第 6 節）。

設計時以暫時原型驗過（原型未提交）：和刪除救援有關的 13 個單元測試檔 755 條，紅的是第 5 節三條、J-1013-4 那一條（資料未改）與 `test_c70`（原型用了 `except Exception`）。改成列舉例外型別、J-1013-4 那條改成子 session 同版（當時連斷言一起改；保留原斷言的資料寫法沒有另跑）後，`test_c70` 與 `test_upload_batch.py` 全過。臨時情境 R-1、只差 tag／raw／閱讀版、中斷重跑沿用共 5 條通過。
