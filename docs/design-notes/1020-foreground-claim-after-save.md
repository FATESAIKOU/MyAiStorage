# 前景另存要先存好新 Session，才丟掉認領的條目（#1020）

- 工單：#1020（層級 d，架構師必經）
- 基準：`78db3924`（含 #1013）。以臨時測試重現（測試未提交）
- 狀態：**設計，未實作**；作者 anthropic/claude-sonnet-5-6（架構師親寫）；非作者審查（GPT-6）兩輪後修正

## 0. 判斷點（要 PM 裁定的標 ★）

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1020-1 | 問題成立，做修正，不關單 | R-1、R-2 重現（第 1 節） |
| J-1020-2 ★ | 「已存下」＝**本次接續本來就可以覆蓋的版本**，**而且**認領條目的使用者欄位都在剛存好的 Session 裡；不用 `store._holds` | 另存的 header 是重新產生的、閱讀版通常多了新對話，`_holds` 一定不成立，每次會多一份。版本用 #1011 寫回已在用的接受規則；欄位用另存時既有的篩選 |
| J-1020-3 ★ | 主 spec 的例外句要擴到前景（第 4 節） | 不算已存下的條目會由上傳端另存第二份 |
| J-1020-4 ★ | 認領前先補完換版中斷（`.old-`＋`.tmp-`），再照一般條目判斷 | 只把刪除拿掉的話，殘骸永遠留在待上傳，實測該次寫回回報上傳失敗。用既有的 `store._finish_crashed_swap`（`_continue_snapshot` 已在呼叫）。順帶解掉 #640 的 L-8 |
| J-1020-5 ★ | 兩條既有測試要改（第 4 節） | 一條改資料、一條登記新的 except |
| J-1020-6 | 只改 `cli.py`；不碰 `store.py` 與 #1021 四項 | 工單範圍 |

J-1020-2 的替代案：前景什麼都不刪，全交上傳端。程式更少，但只要有排隊條目就多一份，既有「只有一個另存」的測試與 spec 要一起改。不建議。

## 1. 現況與重現

`_save_continue` 走另存時，在 `_save` **之前**就 `rmtree` 掉 `outbox/X`、`.done-X`、`.old-X`、`.tmp-X`，不看內容。

共同前置：`tests/unit/test_cli_sync.py` 的 `_deleted_mid_run`（X 已上傳、有一筆排隊更新、Drive 上的 X 被刪），`record.parent.raw_md5` 填 X 的 raw md5，呼叫 `_write_one(check_drive=True)`。

| 路徑 | 步驟 | 現況結果 |
|---|---|---|
| R-1 別的寫入方 | 排隊條目換成另一段對話（另一個 agent session 的匯出，拿掉舊的 `agora.raw` 再 `stage`）；`_write_one`；`upload_batch` | Drive 上只有 Y，那段對話消失 |
| R-2 另存失敗 | 讓 `cli._save` 拋 `OSError` | `outbox/X` 已不在 |
| R-3 換版中斷 | `.old-X`＋`.tmp-X`、沒有 `outbox/X`；`_write_one` | `.tmp-X`（最新版）被刪（#640 L-8） |

排隊中只改 tag 的情形沒有遺失（tag 經本機索引帶到 Y）。

## 2. 介面與契約

`cli.py` 私有函式三個，依賴方向不變（用既有的 `session_writeback.version_accepted`、`h.split_document`）：

```python
def _carried_fields(header: dict) -> dict
    # 另存時帶走的使用者欄位，從 _save_continue 原樣抽出（含 merge 拿掉 status）
def _known_version(run, header: dict, doc_md5: str) -> bool
    # 從寫回檢查原樣抽出：raw md5 在（continue_state["written"] ∪ record.parent.raw_md5），
    # 或 doc_md5 == record.parent.session_md5
def _claim_is_known(run, done: Path, saved: dict) -> bool
    # 讀 done/session.md；讀不到、解不開 -> False。
    # _known_version 成立，且 _carried_fields(認領) 的每個鍵都在 saved（交給 _save 的 header）且值相同；
    # 值用索引同一種表示比（json.dumps、default=str、sort_keys）；比較拋 TypeError／ValueError -> False
```

`_claim_rescue_entry`：`outbox/X` 或 `.tmp-X` 在時取 X 寫鎖，先 `store._finish_crashed_swap`，再照舊改名認領。取鎖失敗時先看換版殘骸（`store._swap_remnants`）：在就回 `locked`，**不論 `.done-X` 是否存在**；不在才走既有的 `busy`／`locked`／`empty`。

`_save_continue`：刪掉另存分支裡的 prefixes 迴圈；Y 的寫鎖區塊（含 `_save`）結束後，`own_claim and not same_id` 時**取 X 寫鎖、在鎖內重讀 `.done-X` 判斷，通過才刪**。這一步的 `StoreError`／`OSError` 吞掉。兩把鎖先後取、不巢狀。之後照舊由 `finally`（`_put_back_locked`）嘗試放回。

`.done-X` 的改名認領與放回都在 X 寫鎖下（上傳端確認 `store.py:4118-4153`、`_rescue_deleted` `:4257-4259`、`restore_done` 經 `_put_back_locked`）。例外是 `delete` 指令直接刪（使用者要刪），以及 `_rescue_deleted` 改名後在鎖外讀（L-1020-6）。

- **C-1020-1** 另存時，`_save` 回傳之前不刪任何 X 的版本；唯一例外是補完換版中斷：以完整的 `.tmp-X` 取代並清掉 `.old-X`（C-1020-7），補完後的最新版適用本條。之前任一步拋錯，認領交給 `finally` 嘗試放回。
- **C-1020-2** 刪除只在 Y 存好後、持 X 寫鎖時做，且 `own_claim`、鎖內重讀的 `.done-X` 是已知版本、使用者欄位都在 Y。鎖拿不到就不刪、不拋錯。欄位「相同」以索引的表示法為準：未加引號的日期與同文字的字串這類差異視為已帶到（另存的欄位本來就取自索引，文字內容沒有遺失）。比較時任何 `TypeError`／`ValueError` 算未知：不刪、不拋錯，另存照樣成功。
- **C-1020-3** 其他情形（版本不認得、有欄位不在 Y、讀不出來）不刪，交 `finally` 嘗試放回。結果：正常回到 `outbox/X`，由上傳端的刪除救援另存（`parents` 含 X）；X 鎖逾時則留在 `.done-X`，等上傳端 `restore_done`；已有新的 `outbox/X` 時 `_put_back` 會丟掉認領那版（#1021）。讀不出來的條目（含壞 UTF-8）只要求前景不刪、不拋錯，不保證上傳端能另存。
- **C-1020-4** 沒認領到時（`empty`／`busy` 後另存），前景不刪 `outbox/X`、`.done-X`、`.old-X`、`.tmp-X`。認領之後才出現的 `outbox/X` 也留給上傳端。
- **C-1020-5** 寫回同一 Session 的接受規則行為不變。
- **C-1020-6** 沿用已另存 Session 的路徑不變：認領一律嘗試放回。
- **C-1020-7** 認領時遇到換版中斷（`.old-`＋`.tmp-`）：鎖內補完，`.tmp-` 的版本成為條目，再依 C-1020-2／3 處理。**X 鎖拿不到或補不完時，本輪停在保留 pending**（同時有 `.done-X` 也一樣）：不認領、不另存、不回報送出，殘骸原樣。取鎖失敗回 `locked`（不得回 `busy`／`empty`），走 `_lock_busy`；補完的 `StoreError` 轉 `_VersionUnavailable`，走 `_keep_pending`。

## 3. 測試與改壞驗證

放 `tests/unit/test_cli_sync.py`。以臨時測試驗過：T-8、T-11、T-12、T-13 原碼紅、本版原型綠；T-9、T-10 本版原型綠（原碼在 `_save` 前就刪掉，靠改壞驗證）；T-4 兩邊綠；T-1～T-3、T-5、T-6 是前一版原型驗的；T-7 前一版原型綠，原碼紅是由 R-3 推得；T-11 的 `.done-X` 案例、T-14、T-15 未以原型驗。

| 測試 | 內容 | 契約 | 改壞後要變紅 |
|---|---|---|---|
| T-1 | R-1：上傳後 Y 與另一份（含那段對話、`parents` 含 X）都在 | 3 | `_claim_is_known` 恆回 True |
| T-2 | 已知版本的條目＋`_save` 拋錯：`outbox/X` 還在 | 1 | 把刪除移到 `_save` 之前 |
| T-3 | R-1 之後再寫一輪：目標仍是 Y，Drive 仍兩份 | 3 | 同 T-1 |
| T-4 | 已知版本的條目：另存後 `outbox/X`、`.done-X` 都不在，Drive 只有一份 | 2、5 | 拿掉刪除那一步 |
| T-5 | 認領條目的 `session.md` 是壞 UTF-8（只驗 `_save_continue`，不跑上傳）：不拋錯、條目還在 | 3 | 讀取失敗回 True |
| T-6 | 認領時沒有 `outbox/X`，認領後、`_save` 前另一寫入方 `stage` X：另存後 `outbox/X` 還在 | 4 | 還原 prefixes 迴圈 |
| T-7 | `.old-X`＋`.tmp-X`（`.tmp-` 是別的版本）：另存回報已送出、沒有待上傳，`.tmp-` 的版本在 Drive 上 | 7 | 拿掉 `_finish_crashed_swap` |
| T-8 | 解析目標後、認領前，另一寫入方以同一份 raw `stage` 一個新的自訂欄位：該欄位最後在 Drive 上 | 2、3 | 拿掉欄位比對 |
| T-9 | 換手發生在 X 鎖外、刪除步驟取鎖前（`_save` 返回後）把 `.done-X` 換成別的內容：那份內容最後在 Drive 上 | 2 | 改在 `_save` 前判斷、之後照結果刪 |
| T-10 | `_save` 之後占住 X 鎖直到 `finally` 結束（刪除與放回都逾時）：不拋錯，`.done-X` 還在 | 2、3 | 不取鎖就刪 |
| T-11 | 換版中斷＋X 鎖被占住（另一案同時有 `.done-X`）：回報未寫、pending 保留、殘骸原樣、沒有新 Session | 7 | 逾時回 `empty`；`.done-X` 判斷排在殘骸前 |
| T-12 | 換版中斷＋補完拋 `StoreError`：同上 | 7 | 認領函式吞掉錯誤回 `empty` |
| T-13 | 第一次 `_save` 失敗後、重試前：條目還在且 digest 已在 `written`；重試成功：Drive 只有一份，`outbox/X` 清掉 | 1、5 | 還原 prefixes 迴圈 |
| T-14 | 同一份 raw、索引已跟上的自訂欄位是未加引號的日期：視為已帶到，條目刪掉、只有一份。解析後認領前改成不同文字：條目保留，該文字最後在 Drive 上 | 2 | 改成型別敏感比較（前半紅）；拿掉欄位比對（後半紅） |
| T-15 | 索引已跟上的自訂欄位是混合型別鍵的 mapping：另存成功、不拋錯、條目不刪 | 2 | 不接 `TypeError` |

C-1020-6 由既有的 adopt 測試顧。欄位在解析目標**之前**寫入的情形，解析時索引已跟著更新，不必另測。

## 4. 既有測試與主 spec

本版原型跑最相關的 10 個測試檔（440 條）。要改的：

- `test_cli_sync.py::test_a_foreground_rescue_clears_the_old_target_out_of_the_outbox`：`record.parent.raw_md5` 由 `None` 改成 X 的 raw md5（真的 `continue` 都有這個值）。斷言不變。
- `test_remote_stop_sites_744.py` 的 `REVIEWED_BROAD`：`_claim_rescue_entry` 1 改 2、新增 `_save_continue` 1（兩處都只碰本機，不呼叫 Drive）。

`test_stage_crash_640.py::test_t9_...` 改動後仍綠，但名稱與訊息（「`.tmp-` 不保留」，#640 L-8）不再屬實：實作 PR 改名並補一條「那一版有送出」的斷言。

主 spec：

- `openspec/specs/session-continue/spec.md` 第 89 行的例外句改為：「例外：另存或沿用時，上傳端排隊的條目不是已經存下的版本（沿用時：與沿用的 Session 不是同一版；另存時：不是本次接續的起點或寫過的版本，或使用者欄位沒有全部帶到另存的 Session），能解析的條目 MUST 再另存一份；讀不出來的條目 MUST 留著，不得由前景丟掉。」

## 5. 與 #1011、#1013 的互動

- #1011：覆蓋與丟條目共用 `_known_version`，規則改一處兩邊一起變。
- #1013：放回的條目走 `_rescue_deleted`，`_holds` 對 Y 不成立，多存一份 Z。Z 的來源通常不是本次的 agent session，之後的寫回仍到 Y。若來源相同而版本不認得（例如接續狀態檔遺失），之後可能選到較新的 Z，再經 #1011 另存；不丟內容。

## 6. 已知限制

- L-1020-1：已知版本不保證是新內容的子集（agent 壓縮、撤銷後匯出較短）；先前 `_save` 失敗留下的 digest 也算已知（#1011 既有規則）。
- L-1020-2：放回時已有新的 `outbox/X`，`_put_back` 會丟掉認領那版。歸 #1021。
- L-1020-3：欄位比對只看「認領條目有的鍵」；認領條目刪掉的欄位、而 Y 仍帶舊值時看不出來。索引落後、或 `--header`／`--add-tag` 蓋過認領條目的值時，放回另存，多一份。
- L-1020-4：認領條目的 raw 不是分段格式時一律當未知，多一份。
- L-1020-5：上傳端在前景持有認領時執行 `restore_done`，會多一份。
- L-1020-6：認領期間 `.done-X` 可能換手（`restore_done` 放回、另一寫入方 `stage`、上傳端再認領）。刪除步驟只刪已證明存下的內容；但 `finally` 可能把別人的認領放回，`_rescue_deleted` 在鎖外讀的那份也可能被前景刪掉。不做認領身分協定，歸 #1021。
- L-1020-7：壞 UTF-8 的條目，上傳端的刪除救援不接這個例外（`store.py:4265-4270`），既有行為。
- L-1020-8：欄位比對用索引表示法，日期與同文字字串、非字串鍵與字串鍵視為相同；另存的 Y 型別可能與認領條目不同。
