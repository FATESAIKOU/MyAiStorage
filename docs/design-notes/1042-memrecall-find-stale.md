# 1042：find／neighbors 的索引新鮮度

## 判斷與輸出

`find`、`neighbors` 只讀同一索引 read transaction 內的 `last_run_at`、`last_run_ok` 和既有 unindexed 等資料；不呼叫 agora、不連網、不計落後 session。時間新鮮只表示最後成功不超過門檻，不保證本機或遠端沒有新 session；落後數要另外跑 `memrecall status`。

將 `status.evaluate` 的時間解析與 `STALE_AFTER_S` 比較抽成 `status.time_freshness(last_run_at, last_run_ok, *, now)`；回傳 frozen `TimeFreshness(when, stale, unknown)`。僅 `last_run_ok == "1"`、ASCII 十進位 epoch、非未來且可轉 UTC 時間可判讀；恰 24 小時未過期，超過才過期，其餘時間（含失敗）未知。status 行為不變；`status` 新增 `INDEX_STALE`、`INDEX_UNKNOWN` 字串常數。

JSON `index` 精確值如下；`incomplete` 仍只代表有 unindexed session，其他鍵及型別不變，不新增鍵：

| unindexed | 時間／最近一輪 | `index` |
|---|---|---|
| 否 | 成功且未超齡 | `索引完整` |
| 否 | 超齡 | `索引過期` |
| 否 | 未知（含最近一輪失敗） | `索引新鮮度未知` |
| 是 | 成功且未超齡 | `索引不完整` |
| 是 | 超齡 | `索引不完整；索引過期` |
| 是 | 未知（含最近一輪失敗） | `索引不完整；索引新鮮度未知` |

兩個命令的文字也顯示相同狀態：不完整時首行仍為 `索引不完整`，過期／未知另緊接一行；不完整以外只在過期或未知時加首行，新鮮時沿用原版面。`from-not-indexed` 保持在狀態行之後、blocked／scope／notice 之前，stderr 與 exit code 不變。空結果的文字在過期、未知或不完整時改為「查詢沒有命中；索引可能缺漏，不能據此認定沒有相關」，保留既有 blocked 與 scope 提醒。`from-not-indexed` 的空結果也不可斷言沒有相關。不可用的既有保護不變：缺 `last_run_at` 或明確失敗且零節點仍 exit 3；未知輸出的缺失案例以缺 `last_run_ok` 或無效時間測試。

## 組裝與預算

`cli._query(args, st, *, clock=time.time)` 取一次可注入 UTC epoch 時鐘，以 `lambda: now` 交給 `FtsGraph(store, *, clock=time.time)`；每次查詢取一次其時鐘。`Found` 末尾新增 `freshness: str = FRESH_OK`，以 `FRESH_OK = "ok"`、`FRESH_STALE = "stale"`、`FRESH_UNKNOWN = "unknown"` 表三態；`index_label(incomplete, freshness)` 與 `header_lines(..., freshness=FRESH_OK)` 共用狀態，`_truncate` 接收 freshness。它在 read transaction 中讀 meta，直接呼叫 `status.time_freshness`，將結果帶入 `Found`，先於 `_truncate` 及最終 `render_text` 收斂；JSON 與文字使用同一個狀態。`find` 的初次 header 預算與最後完整文字長度都必須含新行及空結果文字；固定文字本身超出預算時保留警示，維持現有無 hit 可再裁的例外。不得事後才加標示而使原已裁好的結果超額。每次查詢只取一次時鐘，測試直接注入固定 epoch，無真實時鐘依賴。

依賴方向新增 `retrieve → status`，`status → {graph, scope}`、`cli → {retrieve, status, …}` 不變，無循環；同步調整 `tests/unit/test_memrecall_deps.py` 的 `ALLOWED`。這是既有模組依賴與對外輸出的變更，實作 PR 應同步更新 `docs/architecture/overview.md` 的模組依賴及查詢介面；本階段僅寫本設計。

## 技能條文（實作時修改原有第 2 點以消除衝突，並加入）

> 當 `index` 含「索引過期」或「索引新鮮度未知」時，命中的結果可以作為線索，但引用或下結論前要查原文；空結果不能回報成「沒有相關」。接著跑 `memrecall status` 查看落後數；若落後數未知，要照實回報。這個技能只讀，不自行重建索引。

原第 2 點「只有 exit 0 且可解析的空列表」改為必要而非充分條件，並保留不完整、`from-not-indexed`、範圍與 blocked 的既有例外；新鮮不等於全庫一定無相關。

## 契約與測試

- C-1：固定時鐘，成功 1 小時、恰 24 小時、超過 24 小時分別為完整、完整、過期；find／neighbors 的 JSON 和文字一致，拿掉門檻判斷即轉紅。
- C-2：明確失敗且有節點標未知；無效、缺失 ok，非 ASCII／負數／壞值／未來／超出 datetime 範圍的時間標未知；不把失敗時間當成功。缺時間與失敗且零節點的既有 exit 3 不變；status 原測試繼續通過。
- C-3：逐一斷言上表六個精確字串及 `incomplete`，含不完整與過期／未知共存；JSON 鍵集合及既有型別不變。
- C-4：兩命令文字驗狀態、`from-not-indexed`、blocked、scope、notice 相對順序及 stderr；有 hit 與空結果均驗過期／未知的警示，空結果不宣稱沒有相關。
- C-5：固定時鐘及狹窄 `--max-tokens`，含新警示、blocked、scope、from 與 cut，驗實際文字 token 預算、截斷計數與 JSON 的相同 hit；固定行已超額時驗警示仍保留。
- C-6：假索引與假呼叫器測 find、neighbors 均不執行 agora 或任何網路／同步；讀取前後索引內容不變；注入時鐘每次查詢僅取一次。
- C-7：技能文字測試驗兩種警示、命中查原文、空結果例外、status 與不重建；舊「空列表」規則不再與例外衝突。
- C-8：依賴測試驗新增的唯一 `retrieve → status` 邊及無循環；既有 status 時間邊界測試驗抽出 helper 不改原輸出。

既有可能受影響：`test_memrecall_pr3b.py` 的 `index` 精確值／from 首行、`test_memrecall_retrieve.py` 的不完整首行及空結果、`test_memrecall_blocked_notice_925.py` 的精確 JSON 與 token 截斷、`test_memrecall_find_cjk_925.py` 的鍵集合、`test_memrecall_scope_833.py` 的 scope／from 輸出、`test_memrecall_status_1040.py` 與 `test_memrecall_deps.py`。需給原本預設新鮮的 fixture 明確固定成功時間，不放寬原有斷言；新增上述各契約轉紅測試。
