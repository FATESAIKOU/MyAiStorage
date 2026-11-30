# #611 召回查找（`agora search`）太慢：設計取捨

狀態：**設計 v10（收尾）**（架構師；#611 必經架構師）。#611 只做兩件事：**近期方案**（召回帶 `--no-sync`＋更新者，agora 不改）與 **PR-3**（`search --no-sync` 陳舊告警，C-1…C-7）；**agora 側的預算＋降級整段移出 #611，另開 c 單**，本文第 4 節是給那張單的「已知約束與必修清單」，不在 #611 設計到可實作。需要非作者審查近期方案與 PR-3。
基底：main `b9cd33b`（#608 三個 PR 都已合）。

| 版本 | 內容 |
|---|---|
| v1／v2 | 選項取捨；v2 納入 PMO 裁示（一般召回可落後一個同步週期、改帶 `--no-sync`）與真 Drive 計時 |
| v3 | 近期方案的需求文字修正（更新者週期與用 `--strict`、exit 1、`missing_in_cloud`、陳舊告警）；agora 側重做：**在 `Drive._run` 這個唯一的 rclone 出口設時間預算**（F1）、逾時不寫回（F2）、補存輪替游標（F3）、逾時退避（F8）、缺失確認與「第一筆」對齊（F7）；PR 切成三個、各自單獨可合；內部報告的數字寫進本文（L2） |
| v4 | 兩輪審查（F1…F9、R1、R2、M1…M7、L-a…L-e）顯示 agora 側預算每輪都找到新的資料風險 → 拆開：#611 收斂成近期方案＋PR-3；預算移出，第 4 節改成約束清單；陳舊告警兩版字串共用開頭（M5）、PR-3 契約與測試補齊 |
| v5 | 第三輪審查（0 高 6 中）與 PM 決定 K-5：P4 寫明「上限是新鮮度、不保證最新那一筆」；`AGORA_STALE_SYNC_MINUTES` 預設改 15 並與 P4 對齊；C-6 改成告警函式只讀、只寫 stderr；未來時戳印第三個字串；壞的門檻值退回預設＋一行說明、不讓召回失敗；C-5 與 `<N>` 進位的文字；PR-2 必含清單補齊；P2 `--strict` 組合只驗了解析 |
| v6 | 第四輪審查（0 高 1 中 9 低）與 K-6，純文字：P4 的 8～15 分鐘敘述改成有意的靜默窗；PR-2 gate 整理（完整清單以 §4 為準）；`F7` 標籤拆成 F7a／F7b；未來時戳「不靜默」只限 `--no-sync`；空字串＝未設定；壞時戳歸從未同步；P2 的 5 秒敘述加註；一行需求加「只比對 `[agora] 本機索引` 開頭的行」 |
| v7 | 第五輪審查（0 高 3 中）與 K-7，純文字：C-5 補「空字串視為未設定」；L-b 的歸屬理由改對；D-45 的測試句同步（清單以 §4 為準）；版本字樣、表格排序；`inf` 在 P5 明寫歸「從未同步」 |
| v8 | 確認審查中-4：L-b 的環境變數清單補一個變數（清單見 §4 L-b）；版本字樣 |
| v9 | 第六輪審查：**把「同步問題」一次清掉**——PR-2 必含清單與環境變數清單**只在 §4 保留一份完整的**（PR-2 gate、L-b），changelog、§6、D-45 一律改成「完整清單以 §4 PR-2 gate 為準」＋最多一句摘要；§4 M4 的行號改成現況（`_confirm_missing` 在 `store.py:1763` 起，`asked >= limit` 在 1791，已讀碼確認） |
| v10 | 確認審查中 1：§4 L-b 歸屬理由的數字改對（PR-2 新增兩個、順便把既有的三個一起驗，共五個） |

## 1. 問題與量測（本文自足；原始報告在團隊目錄，公開 repo 讀不到，需要的數字都在這裡）

- **問題**：#439 驗收時，sidecar 的召回查找 `agora search --filter tags~=role:<id> --json` 一次超過 120 秒（open 回 500 `agora_search_failed`），其餘四次 35～102 秒；帶 `fresh:true`（不查找）是 0.8 秒。
- **假 Drive 量測**（`tests/fakes/fake_rclone.py`、`AGORA_UPLOAD=inline`；每次呼叫記在 `calls.log`；與 #608 T-10 的 pin 一致）：

  | 情境（`search session`） | rclone 呼叫 |
  |---|---|
  | 沒有待補記錄、節流內 | 0 |
  | 沒有待補記錄、節流到期 | 整份列表 1 |
  | 5 筆別人的待補記錄 | 單查 5、整份列表 15（節流到期 16）、上傳 copy 10 |
  | 缺失確認（索引有、Drive 沒有） | 整份列表 1、單查 1（上限 30 次、20 秒預算、單次逾時 10 秒） |
  | `--strict` | 整份列表 1（不走節流） |
  | `--no-sync` | 0（待補記錄只印一行提示） |

- **真 Drive 計時**（PM，PMO 2026-11-30 授權，只讀）：節流內 0.8～0.9 秒（第一次 3.2 秒）；`--no-sync` 0.9 秒；**`--strict` 36.2 秒**＝1 次整份列表＋11 次缺失確認單查（`存在檢查：這次問了 11 筆，確認不在 11 筆，還有 82 筆留到下一輪`）；這台機器的索引有約 93 筆「本機有、Drive 沒有」的 session（93＝11＋82）。**真正慢的是沒被節流擋掉的那次 sync，主因是缺失確認**，不是 `recover_pending`。#439 的 120 秒沒有重現（沒有量到當時機器的狀態）。
- **我讀碼後的補充（推論，未量）**：
  1. 假 Drive 的「5 筆＝15 次整份列表」多半是 `inline` 的人為結果。正式環境上傳走分離的背景行程（`store.kick_uploader` 的 docstring），`recover_pending` 每筆在前景只剩：1 次單查（≤10 秒）＋本機寫 outbox＋`_wait_target_settled`（目標已在 outbox 且 uploader 在跑時最多等 15 秒）。
  2. **每一段各自有上限、整體沒有上限**：單查 ≤10 秒、`_wait_target_settled` ≤15 秒（每筆）、缺失確認預算 20 秒；**整份列表、下載、補存時為了「目標已不在」做的完整同步都沒有逾時**（`Drive._run` 的 `timeout` 預設 `None`）。5 筆待補記錄的上界 5×(10＋15)＝125 秒，量級正好是 #439。
- **PMO 裁示**：一般召回可落後一個同步週期（5 分鐘）；壓縮切換與帶 session 重開本來就明帶 agora id、不靠召回；sidecar 改帶 `--no-sync` 的 MLP 單由 PMO 轉。
- 現成的失敗語意：`search` 非 `--strict` 時，整份列表失敗會降級成「改查本機索引」（`store.sync` 的 `OFFLINE_NOTE`，退出碼 0）。

## 2. 選項取捨

共同前提：sidecar 在另一個 repo，只呼叫 `agora search --filter tags~=role:<id> --json`；agora 加旗標它才可能用，**預設值改變則不用它動**。J-1＝#608 的假設：不開啟 session 的指令把別人的待補記錄補完（C-7）；`continue` 只補自己的（C-1）。

| # | 選項 | 改動點 | 資料不丟／待補記錄會不會永遠沒人補 | 新鮮度 | sidecar |
|---|---|---|---|---|---|
| 1 | 召回一律 `--no-sync` | 不改 agora | `--no-sync` 時 `recover_pending` 一筆都不補（`notice_only`）。只用 `search --no-sync`＋`continue` 的機器上**永遠沒人補** → 單獨不採 | 落後到上次同步 | 要加旗標 |
| 2 | 維持節流（現況） | 無 | 會補 | 到期那次整份列表；5 分鐘內 0 次 | 不動 |
| 3 | `search` 不補別人的記錄 | `main` 對 search 傳 `only` | 同 1：**永遠沒人補**；改 C-7 | 不變 | 不動 |
| 4 | 只做 flat 列表找新 ULID | `store.sync` 新路徑 | 不影響 | 看不到既有 session 的更新 → 不可靠 | 不動 |
| 5 | 只對本機已知 ULID 單查 | `store.sync` 新路徑 | 不影響 | 看不到別台新建的 | 不動 |
| 6 | 先 `search --strict` | 無 | 不影響 | 最新 | 要改；仍付整份列表＋缺失確認＋補存 |
| 7 | **`search` 總 Drive 時間預算＋降級（v4：移出 #611，另開單；約束見第 4 節）**：在 `Drive._run` 這個唯一出口夾住逾時；補存逐筆、輪替游標；預算用完的補存「保留不寫」；逾時退避 | `store.py`（`_run`、`sync_due`、`_confirm_missing`）＋`cli.py`（`main`、`_lost_in_cloud`、`recover_pending`、`_wait_target_settled`） | 不丟；每次 `search` 至少嘗試一筆，游標讓每筆都輪得到（不餓死，F3）；預算用完的補存**不寫回**（F2） | 快時不變；慢時用本機索引並印一行 | 不動（預設值保護） |
| 8 | 補存改成分離的背景行程 | `background.py` 新模式＋`cli.py` | 補得完；但同一個 session 會「背景在補、前景 `continue A` 撞鎖」→ `EXIT_LOCKED`（4），而且正好是被打斷的 session 重開時 | 不變 | 不動 |
| 9 | 召回專用旗標 | `cli.py` 新旗標 | 同 3，除非與 7 合用 | 可調 | 要改才有效 |
| 10 | **（PMO 方向）召回帶 `--no-sync`＋更新者**：開啟路徑之外定期跑一個**帶 `--strict`** 的 `search` | agora 不改；sidecar 改呼叫＋一個定期工作 | 更新者持續補待補記錄 → 不會永遠沒人補 | 一般召回落後「更新者週期＋它的耗時」 | 要改（PMO 同意） |

**不採**：1、3（單獨）：待補記錄永遠沒人補；4、5：召回的「最新一列」不可靠；6：付最全的成本；8：`continue` 撞鎖；9：要 sidecar 改才有效，且單獨不解決待補記錄（7 之後可選）。

### 2b. 缺失確認（每輪 20 秒預算）的取捨

真 Drive 上的 36 秒主要在這裡（`store._confirm_missing`；`MISSING_LOOKS_MAX=30`、預算 20 秒、單次逾時 10 秒；**預算內第一筆必問**；游標讓各輪輪流；已確認不在的標記之後不再問）。性質：**收斂是一次性的**（93 筆約 9 輪，每輪 11 筆；之後穩態 0），但每個沒被節流擋掉的 sync 都可能付至多 20 秒。它**不涉及 session 鎖**，所以可以安全地縮預算或加速；未問的＝未標記＝「不知道、不算刪除」（V6）。

| # | 選項 | 資料不丟 | 對召回 | 備註 |
|---|---|---|---|---|
| M1 | 維持（20 秒） | 安全 | 一般 sync 每次到期最多 +20 秒 | |
| M2 | 召回路徑整個跳過缺失確認 | 安全（`pull --not-exist-delete` 看不到標記就不刪；`continue` 自己單查） | 已刪列不會被標；只用 search＋continue、又沒更新者的機器上標記**永遠不收斂** | 只在有更新者（`--strict`）時可接受；不當預設 |
| M3 | 召回路徑縮預算（預設 5 秒，`AGORA_SEARCH_MISSING_SECONDS`） | 安全 | 每次 ≤5 秒；一般 `search` 每輪約 3 筆 | **採**；收斂交給更新者（`--strict`，仍是 20 秒預算，約 11 筆／輪，93 筆約 9 輪） |
| M4 | 並行單查（k＝4） | 安全（每筆各自 `_really_gone`、即時標記） | 93 筆約 2–3 輪 | **未驗**：Drive 限流、`index.add_missing` 並行寫入；量過再開單 |
| M5 | 缺失確認搬到背景行程 | 安全（不涉及 session 鎖） | 前景 0 秒 | 改動最大、收益是一次性收斂；暫不做 |

## 3. #611 的設計結論：近期方案＋PR-3

`--no-sync` 把召回降到 ~0.9 秒（真 Drive 已量），但同時關掉**同步、待補記錄補存、缺失確認**三件事，所以必須同時成立下面的前提（**前提是設計的一部分**）。

### 3.1 近期方案（選項 10；agora 不改）
- **P1（只限一般召回）**：`--no-sync` 只給可落後一個同步週期的一般召回。需要「剛寫完就要找到」的路徑**不得**走它；壓縮切換與帶 session 重開明帶 agora id，不受影響（PMO 已確認）。
- **P2（一定要有更新者）**：這台機器上要有別的東西定期跑**帶 `--strict`** 的 `agora search session --limit 1`（開啟路徑之外、輸出丟棄、不重疊、失敗忽略）。`--strict` **不走節流**，所以週期只需大於它自己的最長耗時（建議 5～7 分鐘），不會因節流時戳「在 sync 結束才寫」而變成兩倍；缺失確認預算 20 秒，**93 筆約 9 輪、7 分鐘一輪約 1 小時收斂**。若更新者不帶 `--strict`：週期要 ≥ 300 秒＋最長 sync 時間（建議 7 分鐘），缺失確認每輪只有約 3 筆（**M3 之後才會是 5 秒預算；現況仍是 20 秒**，那是 #626 的事），收斂速度要看那張單。沒有更新者：索引永遠不更新、待補記錄永遠沒人補（`continue` 只補自己的）、缺失確認永遠不跑。離線時 `--strict` 失敗（exit 2），更新者忽略、下一輪再試。（`search session --limit 1 --strict`：**解析通過（已探針）、實際執行沒跑過**。）
- **P3（列可能是已刪的）**：`--no-sync` 下缺失未確認，召回可能回到別台已刪的 session。`--json` 的列有 **`missing_in_cloud`**（`_search_json_row`）：為真就跳過。若仍 `continue` 它，agora 以 **exit 1（`EXIT_INPUT`，`InputError`）** 拒絕、stderr 含「雲端沒有（別台機器刪掉了）」；呼叫端要當成「召回無效、改新開」，**不要**當成 exit 2 的硬錯誤。
- **P4（新鮮度）**：更新者正常時，一般召回看到的索引年齡上限＝**更新者週期＋它一次 sync 的耗時**（約 8 分鐘以內）。這個上限是**新鮮度，不保證召回到的是同 role 的最新那一筆**：落後時（別台剛寫完、更新者還沒同步）召回會拿到**同 role 較舊的 session**，而且沒有任何告警（時戳新鮮時 P5 不響）；PMO 已接受落後一個週期，這個語意要讓 MLP 知道，需要「剛寫完就要找到」的路徑不能走這條（P1）。**與 P5 的門檻對齊（有意的取捨）**：門檻預設 15 分鐘（約 2× 更新者週期）。**索引年齡超過 15 分鐘一定告警**；但**介於上面的 8 分鐘上限與 15 分鐘之間**，若更新者失敗了一輪，結果會**超過上限而且不告警**——這是有意的：門檻取約 2× 週期，容忍一輪的慢或失敗，換得更新者偶爾慢一下不會誤報。要更嚴就把 `AGORA_STALE_SYNC_MINUTES` 調小。
- **P5（更新者掛掉要看得出來）**：`search --no-sync` 在本機索引太久沒同步時，stderr 印下面三個字串之一（PR-3；三版**共用開頭 `[agora] 本機索引`**，MLP 用這個開頭比對）：
  - 太久（`<N>` 無條件進位的分鐘數，`<M>` 是門檻，預設 15）：`[agora] 本機索引上次同步在 <N> 分鐘前（超過 <M> 分鐘），結果可能落後；請確認有定期同步的更新者`
  - 從未同步（`last-sync` 缺、讀不了、空檔、非數字，或 `nan`／`inf`（含 `1e400` 這種溢位成 `inf` 的數字）——不是有限數字一律歸這一條）：`[agora] 本機索引從未同步，結果可能不是最新；請確認有定期同步的更新者`
  - 時戳在未來（時鐘倒退，或數字大到在未來的時戳；非數字的壞時戳是上一條「從未同步」）：`[agora] 本機索引的同步時戳在未來（時鐘不對？），結果可能不是最新；請確認有定期同步的更新者`（`sync_due` 的行為不改——時戳在未來時節流的 `search` 永遠不同步，直到時鐘追上；這一行讓它不靜默，約束另記在第 4 節）
  呼叫端看到任一版就當陳舊訊號（記錄／告警／重啟更新者），**不要**去讀 agora 的狀態目錄。在 PR-3 合併之前，P5 由 sidecar 自己負責偵測更新者是否還活著。

**給 PMO／MLP 的一行需求**：「一般召回改帶 `--no-sync`；另在開啟路徑之外每 5～7 分鐘跑一次 `agora search session --limit 1 --strict`（輸出丟棄、不重疊、失敗忽略）當更新者；召回結果 `missing_in_cloud` 為真的列跳過，召回到的 session `continue` 以 exit 1 被拒絕（stderr『雲端沒有』）時改新開，不當硬錯誤；召回的 stderr 若有以 `[agora] 本機索引` 開頭的行（三種：『`[agora] 本機索引上次同步在 <N> 分鐘前（超過 <M> 分鐘），結果可能落後；請確認有定期同步的更新者`』、『`[agora] 本機索引從未同步，結果可能不是最新；請確認有定期同步的更新者`』、『`[agora] 本機索引的同步時戳在未來（時鐘不對？），結果可能不是最新；請確認有定期同步的更新者`』）就當陳舊告警；**一般召回落後時可能拿到同 role 較舊的 session（上限是新鮮度，不保證是最新那一筆；PMO 已接受落後一個週期）**，需要剛寫完就找到的路徑不要走召回；壓縮切換與帶 session 重開照舊明帶 agora id；**召回只比對以 `[agora] 本機索引` 開頭的 stderr 行，其他 stderr 行（待補提示、`AGORA_STALE_SYNC_MINUTES` 設定行等）一律忽略**。」

### 3.2 PR-3：`search --no-sync` 的陳舊告警（#611 唯一的實作）
**改動點**：`store.py` 加 `sync_age(paths) -> float | None`（讀 `<state>/last-sync`，缺／讀不了／非有限數字回 `None`，否則回「現在－上次」秒數；只讀、不寫、不碰 Drive）與 `stale_sync_minutes()`（`AGORA_STALE_SYNC_MINUTES`，**預設 15**；壞值**不丟錯**，回傳預設並讓呼叫端印一行說明，見 C-5）；`cli.py` 的 `cmd_search` 在 `--no-sync` 時印告警。沒有新命令列參數。獨立、風險最低；不讓 `search` 有時間上限（那是移出的另一單）。

**契約**
- **C-1**：`search --no-sync`，`sync_age` > M 分鐘（M＝`AGORA_STALE_SYNC_MINUTES`，預設 15）→ stderr 印「太久」那一行（`<N>`＝`sync_age` 分鐘數**無條件進位**，例：age 30.4 分鐘、M＝30 → 印 31；`<M>` 是生效的門檻），exit 0，stdout（含 `--json`）與沒有這一行時完全相同。
- **C-2**：`last-sync` 不存在、讀不了、內容不是數字、`nan`／`inf`、空檔 → 印「從未同步」那一行（同樣 exit 0、stdout 不變）。
- **C-3**：`0 ≤ sync_age ≤ M`（含剛好等於 M）→ 不印。`sync_age < 0`（時戳在未來）→ **不靜默**：印第三個字串（「時戳在未來」），exit 0、stdout 不變；`sync_due` 的行為不改。
- **C-4**：只在 `search --no-sync` 印；一般 `search`、`search --strict`、其他指令不印、也不讀 `AGORA_STALE_SYNC_MINUTES`。
- **C-5**：`AGORA_STALE_SYNC_MINUTES` 不是正整數 → **退回預設 15**，stderr 先印一行 `[agora] AGORA_STALE_SYNC_MINUTES='<值>' 不是正整數，改用預設 15`，再照 C-1～C-3 判斷；**exit 0，召回照常**。**與其他 `AGORA_*`（壞值＝設定錯誤、exit 2）刻意不一致**：這條路徑是召回的生產路徑，監控門檻的打字錯誤不該讓召回整個失效；每次召回都印那一行，誤設不會沒人發現。**空字串 `''` 視為未設定：不印那一行、用預設 15，與 `_env_positive_int` 一致**（T-5 另有一格）。其他指令不讀這個變數。
- **C-6**：**告警函式（`sync_age`、`stale_sync_minutes` 與印字）只讀、只寫 stderr**：不叫 rclone（`calls.log` 沒有任何呼叫）、不寫 `last-sync` 或任何檔。`main` 既有步驟的副作用（`take_notices` 會刪 `<state>/notices`、`recover_pending` 會清超過一天的 `*.json.tmp`、`Index` 在設定或版本升級時建表）**不在這個契約內**，PR-3 不移動它們。
- **C-7**：既有的 `--no-sync` 待補記錄提示（`有中斷的接續待補存…`）不變；與告警同時出現時兩行都在；沒有新參數、`--json` 形狀不變。

**測試**（`tests/unit/`，檔頭 `import _guard`；用 `isolated_home` 與假 rclone，`last-sync` 由測試直接寫）
- **T-1 C-1**：`last-sync` 設成 16 分鐘前、`--no-sync`：stderr 含 `[agora] 本機索引上次同步在 16 分鐘前（超過 15 分鐘）`；進位格：15.4 分鐘 → 印 16；exit 0；stdout 與 30 秒前的對照組逐字相同（含 `--json`）。
- **T-2 C-2**：檔不存在、空檔、`abc`、`nan`、`inf` 五格：都印「從未同步」那一行，exit 0。
- **T-3 C-3**：剛好 15 分鐘、5 分鐘前：都不印；**未來時戳：印第三個字串**（exit 0、stdout 不變）。（邊界用 `store.now` 的替身固定時間。）
- **T-4 C-4**：同一份過期狀態下，一般 `search`、`search --strict`、`list`／`import` 之類其他指令都不印；`AGORA_STALE_SYNC_MINUTES=abc` 對它們不報錯。
- **T-5 C-5**：`AGORA_STALE_SYNC_MINUTES` 為 `abc`、`0`、`-1`、`1.5`：`search --no-sync` **exit 0**、stdout 與有效設定時相同、stderr 先有 `[agora] AGORA_STALE_SYNC_MINUTES='<值>' 不是正整數，改用預設 15` 再照預設 15 判斷（用 20 分鐘前的時戳驗證預設真的生效）；設回有效值不印那行。另一格：**空字串 `''` 當未設定**（與 `_env_positive_int` 一致）→ 不印那行、用預設 15。
- **T-6 C-6**：`calls.log` 沒有任何呼叫；`last-sync` 的位元組與 mtime 不變；`sync_age`／`stale_sync_minutes` 單獨呼叫前後 state 目錄的檔案清單與 mtime 不變（只量這兩個函式，不量整個命令）。
- **T-7 C-7**：同時有一筆待補記錄與過期時戳：兩行提示都在、順序固定；`--json` 形狀快照不變。
- **T-8（M=1）**：`AGORA_STALE_SYNC_MINUTES=1` 與 2 分鐘前的時戳：印；調大後不印（設定真的生效）。
- **改壞驗證**：把比較改成 `>=` → T-3 的邊界格紅；拿掉 `--no-sync` 條件 → T-4 紅；`None` 當作新鮮 → T-2 紅；告警改寫 `last-sync` → T-6 紅；壞值改成丟錯 → T-5 紅；未來時戳當成新鮮 → T-3 的未來格紅；`<N>` 改回四捨五入 → T-1 的進位格紅；字串開頭改掉 → T-1／T-2 的開頭斷言紅。
- **主 spec**：新 Requirement「`search --no-sync` 在索引太久沒同步時要說」＋四個 Scenario（太久、從未同步、時戳在未來、新鮮不印）；壞門檻值退回預設的行為寫進同一個 Requirement；跟著 PR-3（J-10 的做法）。

**#611 的完成判準**：有量測（已有，§1）、有設計結論（本節）、PR-3 實作合併。

## 4. 已知約束與必修清單（給後續「agora 搜尋預算＋降級」c 單 #626；**不在 #611 設計到可實作**）

背景：v2、v3 的 agora 側方案（`search` 總 Drive 時間預算＋降級）在兩輪審查中每輪都找到新的資料風險，所以拆出另單。那張單必經架構師；下面是兩輪審查（F＝第一輪、R／M／L／S＝第二輪）的每一項，寫成**約束**。方向（保留，供參考）：用 `contextvars.ContextVar` 在 `Drive._run`（`store.py:575`，唯一叫 rclone 的出口；`cache.py` 的呼叫也走它）夾逾時；背景上傳是分離行程，不繼承預算；TUI 的背景同步在別的執行緒，ContextVar 不跨執行緒。

**資料不丟（最高優先）**
- **R1**：預算切斷的呼叫——包含呼叫中途被預算上限切斷，不只是「剩餘 ≤0 才不叫」——**必須丟 `DeadlineExceeded`（`StoreError` 子類）**；只有呼叫端自己給的 timeout 才丟一般 `StoreError`（S3：先定義「哪種逾時算預算逾時」＝呼叫端沒給 timeout，或剩餘比呼叫端的 timeout 小）。否則 `_lost_in_cloud`（`cli.py:350-353` 回 `False`）會把「看不到」當「沒被刪」→ 已刪的 session 被寫回、背景上傳重建 `sessions/<ulid>/`。每個 `except StoreError` **之前**要 `except DeadlineExceeded: raise`；並且要寫明在**哪一層接住**：`sync` 的列表（`store.py:3258`）接住降級；`_confirm_missing` 與下載路徑另寫；其餘冒到 `recover_pending` 的 `except Exception`（`cli.py:2202`）保留記錄。只加 re-raise 會一路冒到 `main`、exit 2，違反「exit 0、stdout 是本機索引」。
- **R2**：`cli.py:1455-1461`（`_write_target` 的 `store.sync(strict=True)` 的 `except StoreError`）會吞掉 `DeadlineExceeded`，`marked_gone` 時回 `is_new=True` → 工作被改存成**新** session、記錄 unlink。必須 re-raise（讓 `recover_pending` 保留記錄），或回 `(run.target, {}, False)`（與 `cli.py:1446-1450` 的保留路徑同形）。測試要有「先前已標記為已刪」的案例。
- **F2**：預算用完的補存＝記錄原樣留著（bytes、名字不變）、不暫存、不上傳、不建 `sessions/<ulid>/`；離線（非預算的 `StoreError`）行為不變（離線存 outbox 是設計）。
- **S2**：加一支守門測試：`search` 路徑上每個 `except StoreError` 都必須排在 `except DeadlineExceeded: raise` 之後（grep 或 AST 檢查）。因為 ContextVar 讓預算隱式生效，每個 handler 都得知道它的存在，R1、R2 就是這樣漏的。
- **`except StoreError` 清單（第二輪審查對 `search` 路徑的完整盤點，實作要逐個處理）**：`cli.py:352`（`_lost_in_cloud`，**誤吞，寫回**）；`cli.py:1457`（R2）；`store.py:1641`（`_directed_look`，**誤吞**成 failed）；`store.py:3258`（`sync` 列表，正確但要分支：退避、訊息）；`store.py:3319`（`download_many`，訊息會誤導）；`store.py:3330`（逐筆下載，**誤吞且仍寫 `last-sync`**）；`store.py:3546`、`3583`（L-a）；`store.py:730、734`（不誤吞）；`store.py:638、658`（`list_sessions*`，只有 `directory not found` 才回 `None`，前提：`DeadlineExceeded` 的訊息不含那個字）；`cli.py:1610`（只讀本地，不相關）；`cli.py:2202`（`recover_pending`，正確）。
- **L-a**：`_ensure_segmented`（`store.py:3546-3562`）把 `DeadlineExceeded` 改寫成一般 `StoreError`（`from None`），`_segments_gone`（`3583-3584`）吞掉它：要保留型別。

**預算本身**
- **F1**：預算要涵蓋補存路徑上所有 Drive 呼叫（`_write_target`、`_lost_in_cloud`、列表、下載、補存時為了「目標已不在」做的完整同步）——單點 `_run` 達成，不要逐層傳參數（會有兩條路、會漏）。
- **M6**：`_staging_lock(wait=True)`（`store.py:532-544`）是阻塞的 `flock(LOCK_EX)`，不經 `_run`，**預算夾不到**；`download_many` 在 ≥`BULK_DOWNLOAD_MIN`（10）筆時用它（`store.py:724`、`3317`）。更新者（`--strict`）在批次下載時，一般 `search` 會在這把鎖上等 >120 秒。有預算時要 `wait=False`（拿不到就本輪略過或走逐筆），或以剩餘時間為等待上限（輪詢）。
- **M3／S4**：`recover_pending`（`cli.py:3348`）在 `cmd_search` 的 `sync`（`cli.py:3360`）之前，兩者共用同一預算；recover 可能吃光預算，使 `sync` 的列表拿到 0 秒、被當成離線、印「連不上 Drive」（誤導）、退避 120 秒、索引不更新。必須定順序與子預算（先 `sync`、`recover` 用剩餘；或 `recover` 上限 B/2）；預算降級的訊息要寫「預算用完」，不寫「連不上 Drive」。
- **M4／F7b**（缺失確認的剩餘檢查）：`_confirm_missing`（`store.py:1763` 起；迴圈的停止條件 `asked >= limit or (asked and _tick() - started >= budget)` 在 1791，已讀碼確認）迴圈頭要先檢查「剩餘 ≤0 → break」（**連第一筆**也不問）；`_directed_look` 要 re-raise 預算錯誤（同 R1）。剩餘 >0 時召回路徑的預算＝`min(AGORA_SEARCH_MISSING_SECONDS（預設 5）, 剩餘)`，預算內第一筆照問、單查逾時 `min(10, 剩餘)`。
- **L-b**：`missing_look_budget()` 在 `sync` 中間才讀（`store.py:1779`），壞值時前面已發過 Drive 呼叫；`main` 要在任何 Drive 呼叫之前把所有相關環境變數一起驗（**五個**：`AGORA_SEARCH_BUDGET_SECONDS`、`AGORA_SEARCH_MISSING_SECONDS`、`AGORA_MISSING_LOOK_SECONDS`、`AGORA_MISSING_LOOKS`、`AGORA_LOOK_TIMEOUT_SECONDS`）。`AGORA_MISSING_LOOKS`（`missing_looks_max()`，`store.py:1611–1613`）與 `missing_look_budget()` 在 `_confirm_missing` 開頭同一處讀（`store.py:1779`），問題相同。**歸屬（歸 PR-2）的理由**：PR-2 新增 `AGORA_SEARCH_BUDGET_SECONDS`、`AGORA_SEARCH_MISSING_SECONDS` 兩個變數，順便把既有的三個（`AGORA_MISSING_LOOK_SECONDS`、`AGORA_MISSING_LOOKS`、`AGORA_LOOK_TIMEOUT_SECONDS`）一起在 `main` 驗，共五個；既有的 `AGORA_MISSING_LOOK_SECONDS`、`AGORA_MISSING_LOOKS`、`AGORA_LOOK_TIMEOUT_SECONDS`（`store.py:1618`、`1613`、`1623`）**今天就有**「sync 中間才讀、壞值時前面已發過 Drive 呼叫」的問題，也在 PR-2 一起修（不另拆小修）。
- **F8／M1／M2**：降級要誠實且有退避：因預算跳過任何一段（列表、**下載**、確認）→ **不寫 `last-sync`**（P5 靠它誠實）、寫 `<state>/sync-backoff`（預設 120 秒；節流模式的 `sync_due` 在退避中回 `False`）；離線降級不退避；退避期間的一般 `search` 要在 stderr 印一行說明（「同步在退避中，結果可能落後」），不能沉默。
- **S1**：`sync()`（`store.py:3217`）一個函式負責列表、下載、確認、時戳、退避，`DeadlineExceeded` 在裡面有四種後果；建議 `sync` 回傳「這次做完了哪些段」，時戳與退避由呼叫端依段決定（同時解 M1、M2、M3）。
- **F3／L-c／L-e**：補存不餓死——拿掉「第一筆必做」；迴圈只在剩餘 >0 時開始下一筆（所以「每次 `search` 至少嘗試一筆」成立，因為 B>0 時迴圈頭的剩餘恆 >0；文件要寫清楚）；輪替游標 `<state>/recover-cursor`（**只在有預算的 `search` 模式使用；#608 的 `only` 路徑——開啟一個 session 的 `continue`——不讀、不寫它，只處理自己那一筆**；每筆嘗試後 `write_atomic`，下次從其後開始，仿 `MISSING_CURSOR`），測試要有「第一筆永遠 kept」；**游標寫失敗**（狀態目錄唯讀）時要有定義（退化為依 mtime 輪替，或印警告），否則永遠排在前面的那筆吃光預算、後面的永遠輪不到。
- **`sync_due` 與未來時戳**：時戳在未來時 `sync_due` 回 `False`（`now()-last >= 300` 為假），節流的 `search` 永遠不同步，直到時鐘追上那個時戳；PR-3 只讓 `--no-sync` 路徑不靜默（第三個字串）；一般 `search` 在未來時戳下仍然靜默且不同步，這是 C-4 有意保留的；PR-3 不改 `sync_due`。#626 若動 `sync_due`（退避）要一併處理這個情況。
- **開放問題（deadline 的傳遞，#626 設計時定）**：「單點 `Drive._run`」涵蓋列表、下載、單查（都經 `_run`），但 `_write_target`、`_lost_in_cloud` 的決策邏輯，與**不經 `_run`** 的等待——`_wait_target_settled`（本機輪詢）、`_staging_lock` 的 `flock`（M6）——也要看得到預算。是讓它們讀同一個 ContextVar，還是明確傳參數，沒有定；這是 #626 的第一個設計決定，不在 #611。
- **L-d**：`subprocess.run(timeout=)` 逾時後直接子行程會被 kill 並 wait（標準函式庫）；rclone 逾時後留下的暫存檔未驗。
- **F4／F5／F6／F7a（收斂速率）／F9／M5**：屬近期方案文字與 PR-3，已在第 3 節處理。

**PR 切分約束**
- PR-1（只加 `DeadlineExceeded`、ContextVar、`_run` 夾、退避 API、`_confirm_missing` 的剩餘檢查；**沒有人設預算**，行為不變）與 PR-3（只讀 `last-sync`）單獨合是安全的（審查者讀碼確認）。
- **PR-2 gate（這一條是 PR-2 必含清單的唯一完整版本；其他地方一律以此為準）**——PR-2（`main` 設預算、讓 `search` 真的有上限）必須同時包含下列所有項目的修法與測試，缺一就不可合：**R1、R2、M6**；**M3／S4**（`recover_pending` 吃光預算、`sync` 列表拿到 0 秒、誤報「連不上 Drive」並退避）；**M1／F8**（下載被預算跳過仍寫 `last-sync`；**P5 的誠實性依賴 M1**——只合 R1／R2／M6、不含 M1，`last-sync` 會在預算跳過下載後照寫，陳舊告警就不響）；**M4／F7b**（`_confirm_missing` 迴圈頭的剩餘檢查、`_directed_look` 的 re-raise）；**F3**（輪替游標，含與 #608 `only` 路徑的關係，拿掉「第一筆必做」會改變哪一筆先跑）；**L-a**（`_ensure_segmented` 保留型別）與 **S2**（守門測試：`search` 路徑上每個 `except StoreError` 都排在 `except DeadlineExceeded: raise` 之後）；**L-b**（`main` 在任何 Drive 呼叫之前驗預算相關環境變數；變數清單與歸屬理由只在上面的 L-b 條目）；測試要有：「列表中途被切」「look 中途被切」「先前已標記為已刪」「staging 鎖爭用」「**慢下載**」「**目標已刪的待補記錄**」「第一筆永遠 kept」。否則慢 Drive 下「寫回已刪 session」會從離線才有的偶發變成常態，**比現況更糟**。
- 這張單還要改 #608 的 C-7／主 spec（對 `search` 加預算例外）、釘呼叫次數／序列的測試（`test_recover_pending_608.py`、`test_recover_only_608.py` 的 T-9／T-10、`test_cli_sync.py`、`test_continue_directed_look.py`）要逐一檢查。
- 假 rclone 已有全域 `FAKE_RCLONE_DELAY=<秒>`（`tests/fakes/fake_rclone.py:105-122`），慢 Drive 測試直接用；要分種類才加 `<kind>:<秒>`。

## 5. 未驗與需要真機計時的地方

**已有的真機數字**：見 1。

**仍沒驗到**
- #439 的 120 秒／35～102 秒沒有重現；當時機器的待補記錄、outbox、缺失候選數都不知道。
- 整份列表單次秒數與 session 總數的關係；單查延遲；`_wait_target_settled` 實際等多久；`outbox 有 2 筆未上傳` 與背景上傳是否拉長 sync。
- 缺失確認並行（M4 選項）是否被限流；`index.add_missing` 並行寫入。
- 正式環境（分離的背景上傳）下 `recover_pending` 每筆前景成本（我推論只剩單查＋等待）。
- `search session --limit 1 --strict` 的組合沒跑過；`--strict` 離線失敗由讀碼推得。
- 第 4 節的 R2、M1–M4、M6 都是審查者的讀碼推論（只有 R1 有探針：列表中途被切 → `_lost_in_cloud` 回 `False`），沒有實測。
- PR-3：`last-sync` 的內容格式是 `str(now())`（`store.py:3387`）；實作者要確認「負值／未來」的處理與 `isfinite` 判斷與 `sync_due` 一致。

**建議的下一次真機計時（需 PMO 授權；用記時間的 `AGORA_RCLONE` 包裝腳本，不碰憑證）**：①更新者 `search --strict` 連跑幾輪：缺失確認收斂輪數與每輪耗時（驗證 P2 的「約 1 小時」）；②人為留 1、3、5 筆待補記錄各跑一次（量 `recover_pending` 每筆前景成本，給後續 c 單用）；③`rclone lsjson -R` 單獨計時與 session 總數。

## 6. 決策記錄（待核准）

D-45（提案 v10）：（1）**採用近期方案**：一般召回改帶 `--no-sync`（PMO 裁示），前提 P1–P5 寫進需求，**必須有更新者（帶 `--strict`，週期 5～7 分鐘）**；一般召回落後時可能拿到同 role 較舊的 session（上限是新鮮度）；（2）**PR-3 實作**：`search --no-sync` 的陳舊告警（三版字串共用開頭 `[agora] 本機索引`；門檻預設 15 分鐘；告警函式只讀、只寫 stderr）；（3）**agora 側預算＋降級另開 c 單**（#626）：預算切斷的呼叫要丟 `DeadlineExceeded` 並在每個 `except StoreError` 前 re-raise；**PR-2 的必含清單與測試案例以第 4 節 PR-2 gate 為準，缺一不可合，否則比現況更糟**。不採：只用 `--no-sync` 而無更新者、`search` 不補別人的、背景分離補存、缺失確認預設跳過。等 PMO 與非作者審查後定案。
