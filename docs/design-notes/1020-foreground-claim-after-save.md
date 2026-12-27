# 前景另存要先存好新 Session，才丟掉認領的條目（#1020）

- 工單：#1020（層級 d，架構師必經）
- 基準：`78db3924`（含 #1013）。以臨時測試重現（測試未提交）
- 狀態：**設計，未實作**；作者 anthropic/claude-sonnet-5-6（架構師親寫）

## 0. 判斷點（要 PM 裁定的標 ★）

| 編號 | 判斷 | 理由 |
|---|---|---|
| J-1020-1 | 問題成立，做修正，不關單 | R-1、R-2 重現（第 1 節） |
| J-1020-2 ★ | 「已存下」認**本次接續本來就可以覆蓋的版本**（第 2 節），不用 `store._holds` | 另存的 header 是重新產生的、閱讀版通常多了新對話，`_holds` 一定不成立；每次有排隊條目都會多一份，違反 spec「只另存成一個」。改用 #1011 寫回已在用的接受規則，不另寫比對 |
| J-1020-3 ★ | 主 spec 的例外句要擴到前景（第 4 節） | 不是已知版本的條目會由上傳端另存第二份 |
| J-1020-4 ★ | 認領前先補完換版中斷（`.old-`＋`.tmp-`），再照一般條目判斷 | 只把刪除拿掉的話，殘骸永遠留在待上傳，實測該次寫回回報上傳失敗。補完用既有的 `store._finish_crashed_swap`（寫回路徑的 `_continue_snapshot` 已在呼叫）。順帶解掉 #640 的 L-8 |
| J-1020-5 ★ | 改兩條既有測試（第 4 節） | 一條改資料、一條改斷言 |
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

`cli.py` 私有函式兩個，依賴方向不變（用既有的 `session_writeback.version_accepted`、`h.split_document`）：

```python
def _known_version(run, header: dict, doc_md5: str) -> bool
    # 從 _save_continue 的寫回檢查原樣抽出：
    # header 的 raw md5 在（continue_state["written"] ∪ record.parent.raw_md5），或 doc_md5 == record.parent.session_md5
def _claim_is_known(run, done: Path) -> bool
    # 讀 done/session.md；讀不到、解不開 -> False；否則回 _known_version
```

`_claim_rescue_entry`：`outbox/X` 或 `.tmp-X` 在時取 X 寫鎖，先 `store._finish_crashed_swap`，再照舊改名認領。

`_save_continue`：刪掉另存分支裡的 prefixes 迴圈；寫鎖區塊（含 `_save`）之後加一步，`own_claim and not same_id and _claim_is_known(...)` 時刪 `.done-X`。其他情形由既有的 `finally`（`_put_back_locked`）放回。

- **C-1020-1** 另存時，`_save` 回傳之前不刪任何 X 的條目；之前任一步拋錯，認領放回 `outbox/X`。
- **C-1020-2** 存好之後，只刪自己認領的 `.done-X`，且它是已知版本。
- **C-1020-3** 認領的不是已知版本，或讀不出來：放回 `outbox/X`，由上傳端的刪除救援另存（`parents` 含 X）。
- **C-1020-4** 沒認領到時（`empty`／`busy` 後另存），前景不刪 `outbox/X`、`.done-X`、`.old-X`、`.tmp-X`。認領之後才出現的 `outbox/X` 也一樣留給上傳端。
- **C-1020-5** 寫回同一 Session 的接受規則行為不變（同一個 `_known_version`）。
- **C-1020-6** 沿用已另存 Session 的路徑不變：認領一律放回。
- **C-1020-7** 認領時遇到換版中斷（`.old-`＋`.tmp-`）：`.tmp-` 的版本成為條目，再依 C-1020-2／3 處理；不得未判斷就刪掉。補不完（`StoreError`）：不認領、不刪。

## 3. 測試與改壞驗證

放 `tests/unit/test_cli_sync.py`；除 T-4 外改動前是紅的（T-1～T-3、T-5、T-6 的臨時版本在原碼紅、原型綠；T-7 以改過的 t9 在原型綠，原碼會刪掉那一版）。

| 測試 | 內容 | 契約 | 改壞後要變紅 |
|---|---|---|---|
| T-1 | R-1：上傳後 Y 與另一份（含那段對話、`parents` 含 X）都在 | 3 | `_claim_is_known` 恆回 True |
| T-2 | 已知版本的條目＋`_save` 拋錯：`outbox/X` 還在 | 1 | 把刪除移到 `_save` 之前 |
| T-3 | R-1 之後再寫一輪：目標仍是 Y，Drive 仍兩份 | 3 | 同 T-1 |
| T-4 | 已知版本的條目：另存後 `outbox/X`、`.done-X` 都不在，Drive 只有一份 | 2、5 | 拿掉刪除那一步 |
| T-5 | 認領條目的 `session.md` 是壞 UTF-8：放回，不拋錯 | 3 | 讀取失敗回 True |
| T-6 | 認領時沒有 `outbox/X`，認領後、`_save` 前另一寫入方 `stage` X：另存後 `outbox/X` 還在 | 4 | 還原 prefixes 迴圈 |
| T-7 | `.old-X`＋`.tmp-X`（`.tmp-` 是別的版本）：另存回報已送出、沒有待上傳，`.tmp-` 的版本在 Drive 上 | 7 | 拿掉 `_finish_crashed_swap` |

C-1020-6 由既有的 adopt 測試顧。

## 4. 既有測試與主 spec

原型（不含認領前補完）跑全部提到 `_save_continue`／`_write_one`／補存的單元測試與 `test_upload_batch.py`；加上補完後重跑最相關的 10 個測試檔。受影響的只有兩條：

- `test_cli_sync.py::test_a_foreground_rescue_clears_the_old_target_out_of_the_outbox`：`record.parent.raw_md5` 由 `None` 改成 X 的 raw md5（真的 `continue` 都有這個值）。斷言不變。
- `test_stage_crash_640.py::test_t9_...`：原本釘住「另存會丟掉 `.tmp-` 最新版」（#640 L-8，註明修掉會變紅）。改成斷言那一版有送出、`.old-`／`.tmp-` 不在，測試名一併改。

主 spec：

- `openspec/specs/session-continue/spec.md` 第 89 行的例外句改為：「例外：另存或沿用時，上傳端排隊的條目不是已經存下的版本（沿用時：與沿用的 Session 不是同一版；另存時：不是本次接續的起點，也不是本次接續寫過的版本），MUST 再另存一份，不得丟掉該條目。」

## 5. 與 #1011、#1013 的互動

- #1011：覆蓋與丟條目共用 `_known_version`，規則改一處兩邊一起變。
- #1013：放回的條目走 `_rescue_deleted`，`_holds` 對 Y 不成立，多存一份 Z。Z 的來源通常不是本次的 agent session，之後的寫回仍到 Y。若來源相同而版本不認得（例如接續狀態檔遺失），之後可能選到較新的 Z，再經 #1011 另存；不丟內容。

## 6. 已知限制

- L-1020-1：已知版本不保證是新內容的子集（agent 壓縮、撤銷後匯出較短）；和一般寫回覆蓋同語意。
- L-1020-2：認領期間又有人放了新的 `outbox/X`，`_put_back` 會丟掉認領的那版。與 #1021 第 1 項是同一個函式，建議 PM 在 #1021 註明前景也走到。
- L-1020-3：使用者欄位仍取自本機索引，不取自認領條目；索引寫入失敗且未補上、或換版中斷時索引還沒收到 `.tmp-`，可能舊一版。
- L-1020-4：認領條目的 raw 不是分段格式時一律當未知，多一份。
- L-1020-5：上傳端在前景持有認領時執行 `restore_done`，會多一份；不丟內容。
