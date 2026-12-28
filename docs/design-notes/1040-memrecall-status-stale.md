# 1040：status 新鮮度設計

本版依 PM 的 r3 裁定與架構師核准介面修訂。原始現況：`src/memrecall/cli.py:166-182` 只以 unindexed 數決定首行；`store.py:226-232` 唯讀開啟 memrecall 索引。status 不寫或重建 memrecall 索引、不同步、不連 Drive。Agora 本機快取可能建立鎖檔，缺檔、損壞或換版時可能自建／重建（`src/agora/store.py:4658-4707`），PM 接受。

PM 2026-12-28 既有實測：14,651 筆、load 約 28、16 核，帶 fingerprint 的列表為 84.79／66.34／75.95／83.37 秒；不帶 fingerprint 為 4.48／4.23 秒，仍有 parents、tags、updated_at。#854 曾量得單次 `show --local-only` 約 0.13 秒（[issue](https://github.com/FATESAIKOU/MyAiStorage/issues/854)）。數字受資料規模與負載影響。實作後 PM 在同一台 worker 對真索引（role 範圍、26 個節點）跑整個 `memrecall status` 三次：2.15／2.22／2.21 秒。

## 判斷與輸出

- 新 `memrecall/status.py` 放純判斷函式，接收列表、索引快照及注入的 UTC epoch 時鐘；CLI 組裝資料與印結果。counts、meta、scope、節點與橋接資料在同一 memrecall read transaction 讀取。關閉交易後才呼叫列表，避免長交易阻塞 index；列表與索引非原子快照，並行變動可能要下次檢查才反映。
- 在純模組依 `indexer.py:76-92,110-121` 重現唯讀圖與 retained deleted 橋接語意，並以測試比對；不修改 indexer、store。依 `index_scope` 只算列出的 scope 成員，排除 `missing_in_cloud`；已 unindexed 不重複計。只有 scope 含 role 且 `index_scope_rule` 與目前 `scope.ROLE_RULE` 不同時視為列表比不了，不另實作其他規則；scope 解析失敗、缺必要 parents、重複 ID 等壞列表也視為比不了。
- 列表使用 `search session --json --no-sync`，不帶 `--fingerprint`；`agora_cli.py` 白名單只增加這一組，index 仍使用原 `LIST_ARGS`。範圍內首見或 deleted 重現直接計落後；active（包含 blocked active）的列表 `updated_at` 與節點 `updated_at` 相同則不核對，不同則列入待核對，包括索引節點時間為 None 的 outbox。已 unindexed 不重複計。標題或 tag 變更也會更新列表時間，而 indexer 的 `_index_one` 早退分支可能保留舊節點時間（`indexer.py:387-398`），所以時間不同不能直接當內容變更。
- 依 ULID 排序，對待核對者使用既有 `show_session(id)` 的 `--local-only`（`agora_cli.py:124-144`）；以與 `indexer.body_sha256` 相同的本文 UTF-8 SHA-256（`indexer.py:48-49`）比對節點 `body_sha256`：相同不落後，不同計落後。show 失敗或因時間不足未核對的 session 記為未確認、不計入落後；首見與 deleted 重現不 show。列表、範圍判斷、逐筆 show 與結果彙整使用同一個 `STATUS_BUDGET_S = 10` 秒 Agora 總預算，monotonic 時鐘可注入：先設 deadline，列表 timeout 設為剩餘預算；每次 show 前重新計剩餘時間並以剩餘時間限制呼叫，預算耗盡就不再啟動 show。計算與排程仍有少量額外成本，不承諾整個命令的硬性牆鐘上限。列表與 show 的輸入、輸出不可同步或連 Drive。
- `last_run_ok=1` 且 `last_run_at` 是純 ASCII 十進位整數、介於 0 與 int(now) 且可轉 UTC datetime 的 epoch 時，為整份索引同一輪的最後成功時間；失敗、缺失、損壞或未來時間顯示未知，不冒用失敗時間或 `max(indexed_at)`（`indexer.py:127-133,192-194`）。時間未知時不推斷 24 小時。超過 `STALE_AFTER_S = 24*60*60` 才過期，恰 24 小時未過期。時間顯示 UTC ISO；每個 scope role 各一行、按 role 排序，all 一行；只有 ulid 為 scope 一行，混合 role/ulid 額外一個 scope 行；scope 無法解析時退回 scope 一行。這些行均是同一輪時間，並非個別 role 量測。
- 首行優先序：`unindexed_count > 0` 為「索引不完整」；否則已知落後 > 0 或最後成功超過 24 小時為「索引過期」並印落後數；否則列表讀取／比較失敗、有未確認 session 或最後成功時間未知為「索引新鮮度未知」；其餘為「索引完整」。時間未知但已知有落後時仍為過期。不完整且過期時加行顯示過期及落後數；時間已過期但列表不可用時落後數印「未知」。列表失敗維持 exit 0，不能單憑失敗說過期；freshness 行必須含「沒查到有沒有更新的 session」。有未確認時印「N 個未確認」；已知落後與未確認同時存在時，明示落後數是已確認下限。
- 原有各行字面與相對次序不變（包括有 blocked 時緊接首行的 `blocked-not-indexed`）；新行只追加在 `index_scope_rule` 後。無索引僅在 status stderr 補「沒有索引」，保留 `no index yet` 與 exit 3；find／neighbors／index 的訊息不改。有查到列表時 freshness 行加「只看本機，看不到還沒同步到本機的 session」；24 小時規則只提醒索引太久未成功，不能保證 mirror 新鮮。

以下為完整 stdout 範例（epoch 為示意）；無索引例為 stderr。

```text
索引完整
nodes: 2
unindexed_count: 0
blocked_count: 0
deleted_count: 0
last_run_at: 1798459200
last_run_ok: 1
index_scope: all
index_scope_rule: -
last_success all: 2026-12-28T12:00:00Z
freshness: 落後 0；只看本機，看不到還沒同步到本機的 session
```

```text
索引過期（落後 1 個 session）
nodes: 2
unindexed_count: 0
blocked_count: 0
deleted_count: 0
last_run_at: 1798459200
last_run_ok: 1
index_scope: all
index_scope_rule: -
last_success all: 2026-12-28T12:00:00Z
freshness: 落後 1；只看本機，看不到還沒同步到本機的 session
```

```text
索引不完整
nodes: 2
unindexed_count: 1
blocked_count: 0
deleted_count: 0
last_run_at: 1798459200
last_run_ok: 1
index_scope: role:alpha,role:beta
index_scope_rule: full
last_success role:alpha: 2026-12-28T12:00:00Z
last_success role:beta: 2026-12-28T12:00:00Z
freshness: 索引過期；落後 1；只看本機，看不到還沒同步到本機的 session
```

```text
索引新鮮度未知
nodes: 2
unindexed_count: 0
blocked_count: 0
deleted_count: 0
last_run_at: 1798459200
last_run_ok: 0
index_scope: all
index_scope_rule: -
last_success all: 未知（最近一輪失敗）
freshness: 沒查到有沒有更新的 session；落後 未知；最後成功時間未知
```

```text
索引新鮮度未知
nodes: 2
unindexed_count: 0
blocked_count: 0
deleted_count: 0
last_run_at: 1798459200
last_run_ok: 1
index_scope: all
index_scope_rule: -
last_success all: 2026-12-28T12:00:00Z
freshness: 落後 0；1 個未確認；只看本機，看不到還沒同步到本機的 session
```

```text
memrecall: 沒有索引: no index yet: run `memrecall index`
```

## 核准介面

`status → {graph, scope}`、`cli → status`；`agora_cli` 保留 `LIST_ARGS`，新增 `LIST_PLAIN_ARGS`，`list_sessions(*, fingerprint=True, timeout=None)` 與 `show_session(id, *, timeout=None)` 透過 `_run(..., timeout=None)` 接受每次剩餘時間，非正 timeout 在啟動前回 `Unavailable`。

`status.NodeState(state, body_sha256, updated_at)`；`DeletedBridge`、`IndexSnapshot` 保留既有快照欄位。`StatusPlan(list_ok, direct_lagging, to_verify)` 的 `to_verify` 為依 ULID 排序的 `(ulid, agora_id)`；`StatusReport` 增加 `unconfirmed`。`plan(snapshot, rows, *, now, retention_s=...)` 是純函式；`evaluate(snapshot, plan, *, verified=None, now)` 接收 `ulid → body_sha256 | None`，未列入或 None 為未確認；`render(report, snapshot, *, blocked_line=None)` 純輸出。`evaluate` 不使用 `list_error`，不保留該參數。

CLI 關閉讀交易後取得 UTC 時鐘與 monotonic deadline；以剩餘預算列出資料、交給 `plan`，依計畫順序用剩餘預算 show 並計算 `indexer.body_sha256(body)`，再呼叫 `evaluate`、`render`。兩邊 `updated_at` 都缺／空時視為相等，不需 show。核對迴圈在 CLI；`status` 不做 I/O 或讀時鐘。

## 契約（每條各有會轉紅的測試）

- C-1 scope 內新增直接計落後；既有節點時間不同時須 show 核對且本文 hash 改變才計落後，兩者均使首行過期、數字正確且輸出不含「索引完整」；移除核對即轉紅。
- C-2 凍結時鐘：24 小時整未過期，超過時過期、落後 0 且標明時間原因。
- C-3 unindexed 與新增同時存在：首行不完整、另行標過期及落後數，unindexed 不重複計。
- C-4 role、only、混合、範圍外、deleted 橋接及 missing-in-cloud 的結果符合既有範圍；含 role 的 stored rule 不同於目前規則時列表比較未知；all／only 的 `-` 正常比對。
- C-5 updated_at 相同不 show；時間不同（含索引時間為 None 的 outbox）須 show，body_sha256 相同不落後、不同才落後；標題／tag 更新但本文相同及 outbox 剛索引、上傳後不誤報，新 outbox 直接算落後。
- C-6 成功、失敗、缺失、損壞與未來時間：不將失敗時間當成功，未知不推斷 24 小時；列表有落後而成功時間未知仍過期；role、all、only 和混合範圍的時間行符合規則。
- C-7 注入 monotonic 時鐘驗列表與依 ULID 核對共用 10 秒：列表的 timeout 為剩餘時間、超時／失敗／壞輸出或缺 parents 時 exit 0 且含「沒查到有沒有更新的 session」，不印「索引完整」；show 失敗或預算用盡的待核對者均計未確認，不進落後數；落後 0 且有未確認時未知，已有落後或獨立超齡仍按優先序標過期並顯示未確認與已確認下限。驗每次 show 的 timeout 不超過剩餘預算，預算耗盡不再呼叫。
- C-8 無索引 status exit 3 且 stderr 同含「沒有索引」與 `no index yet`；其他命令同類訊息不變。
- C-9 有／無 blocked 的既有行逐字及相對順序不變，新行只追加；調整 `tests/unit/test_memrecall_scope_833.py:592-613` 原本行尾精確相等的斷言，仍驗舊行與新增行。
- C-10 假資料中 status 前後 memrecall 索引檔 SHA-256 不變，事先沒有的 memrecall `index.lock`／`.new` 不出現；列表恰一次且 argv 為 `search session --json --no-sync`，show 只對待核對者且帶 `--local-only`，沒有 sync；index 的 `LIST_ARGS` 保持原樣。

不做：find／neighbors／index 的行為或寫入資料、schema、主 spec、同步及 #927；status 不重建 memrecall 索引。
