# `import --session` 寫回前要求 Drive 是本機發佈過的版本，拒絕後能真的分叉（#828）

- 工單：#828（層級 c）；相依：MyLinuxPool#2786
- 基準：`0d37968b`
- 狀態：**已實作**（`c82218be`）。已依非作者審查（GPT-6 Codex，對 `ec297dc8`、`85800281`、`b3c0b0c5`、`fd48e245`，結論都是「要修」）修改，回覆見 §9
- 作者：anthropic/claude-sonnet-5-6（架構師親寫）

## 0. 判斷點

| 編號 | 判斷 | 理由／誰定 |
|---|---|---|
| J-828-1 | 介面是一個旗標，**不是** issue 留言草案的 `--base-md5`＋`lease inspect` 的 `remote_session_md5` | 本機發佈過哪一版，agora 自己知道；呼叫端不必取得、保存、再傳回。已和 MLP 架構師談定 |
| J-828-2 | 通過集合不含「未確認條目的基底」 | 基底可能是別的寫入者的版本（同步後又 stage）；拿掉只會多分叉。MLP 要求，作者同意 |
| J-828-3 | `agora push session`（mirror push）不寫紀錄 | 記了只會放寬。雙方同意 |
| J-828-4 | 紀錄另存一檔，不沿用 `published/<ulid>.json`，也不回退去讀它 | 那一檔是清舊段的保護依據，清理之後才寫，且「確認時本機又有新版」不寫。改它的寫入時機會動到清段語意 |
| J-828-5 | 帶旗標時，內容與 S 相同的寫回（noop）遇到他機版本也回 7 | 檢查在匯出 E 之前；代價是偶爾多一個分叉 |
| J-828-6 | 同一單加 `--exclude-session <S>` | MLP 被拒後用不帶 `--session` 的一般 import 分叉，`by_source(E)` 仍可能挑到 S，原地更新 S（本機索引舊時停在 outbox、exit 0）。MLP 架構審提出；PM 12-27 同意納入本單 |

## 1. 現況與缺口

`session_writeback.check_target` 只確認「Drive＝本機 mirror 的基底」。R-1（`826-import-session-writeback.md` §11）：他機接手發佈後，本機同步把他機版本拉進 mirror，基底就跟著變，寫回會通過。`check_lineage` 的 `previous_sources` 只在 E 曾發佈過時擋得住。

## 2. 介面

```
agora import --external-session-id <E> --agent <a> --session <S> [--require-own-publish]
```

- 沒帶 `--session` 卻帶旗標：exit 1，在同步與任何寫入之前拒絕。
- `check_target` 的既有檢查全部通過之後、匯出 E 之前，多一關。觀察到的 Drive `session.md` md5 必須是下列之一：
  1. 本機最後確認發佈的 md5（§3 的紀錄）
  2. S 未確認 outbox 條目的 `sent_md5`
  3. 該條目自身 `session.md` 的 md5
- 都不是：

| 情況 | exit | stderr |
|---|---|---|
| 有紀錄 | 7 | `agora-lease-conflict agora:<S>`，JSON `code=stale-base`（既有形式） |
| 沒紀錄（含讀不了、內容不合格） | 8 | `agora-writeback-refused agora:<S>`，JSON `code=no-publish-record` |

- `code` 字串是穩定契約（MLP 依它分叉）。
- 順序：`check_target` 的既有拒絕 → 本關 → 匯出 → `check_lineage`。本關與 lineage 拒絕（`previous_sources`、`source-elsewhere`、`less-content`）同時成立時回本關的碼。
- 判斷的是「這次看到的 Drive 版本是不是本機發佈的」，這是不會事後失效的事實，所以寫鎖內不重判紀錄與 marker；本機狀態的變動仍由既有 `recheck` 擋，Drive 之後的變動由上傳前的基底檢查擋（限制見 L-828-3）。
- 讀取順序：先讀 outbox 條目（`sent_md5`、自身 md5），後讀紀錄。確認時紀錄先於條目移出寫入，推論是並行確認只會造成多拒絕（實作以可控交錯測試確認，§8）。
- 能力欄位：`agora capabilities --json` 的 `cli.import_require_own_publish_flag: true`；`capabilities.version` 加一。

### 2.1 `--exclude-session <S>`

```
agora import --external-session-id <E> --agent <a> --exclude-session <S>
```

- 意思只有一個：**S 不是這個來源的候選**。`_import_one` 的兩處 `by_source`（增量游標的 probe、要更新誰的 `existing`）都先濾掉 S，以及舊格式的候選。
- 其餘照一般 import：依來源複用任一合格候選（取 ULID 最新的），不保證那一個就是上次分叉出的 S'；沒有就新建，內容是 E 的完整匯出。讀不到舊 raw 時照既有行為警告後更新。取捨：和一般 import 同一套規則，不另加分叉識別碼。
- **只管本次匯入寫哪個 session，不管上傳器。** 新建或更新 S' 會啟動上傳，上傳器照舊處理整個 outbox；S 若有先前已 stage、尚未上傳的條目，照既有的基底檢查上傳或拒絕（任何指令都會如此），本單不排除。
- 重試不重複建不是保證。只在：同一個 state 目錄、前一次已成功且索引看得到的**循序**重跑，且**這次實際選中的最新合格候選**（不一定是上次的 S'）走原地更新時成立。選中者已被接續／合併而內容又有變 → 照既有規則保留舊版、另建一個。原地更新路徑上讀得到舊 raw 且內容變少 → 拒絕（exit 1）；讀不到照既有行為警告後更新。並行分叉、換或重建 state、stage 中途中斷，都可能多建一個（多一份副本，不掉資料）。
- 與 `--session`、`--as-new` 互斥。格式（寫法與 `--session` 相同，正規化後比對；只收一個，逗號分隔不合格）與互斥在命令入口驗證，早於載入 agent、presync 與任何寫入；不合 → exit 1。S 不存在就沒有東西可排除。可與多個 external id 同用，每個都排除 S。
- 能力欄位：`cli.import_exclude_session_flag: true`。

## 3. 模組切割

| 模組 | 改動 | 不做 |
|---|---|---|
| `store` | 紀錄 `<state>/own-publish/<ulid>`（內容是 32 位小寫十六進位 md5）的讀寫。寫入點：確認迴圈裡資料夾 ID、purge、段完整性各關都通過且**取得 S 寫鎖之後**、`folder.rename(done)` 之前（之後才分「移出／又有新版」各分支）；`forget_local` 刪掉它 | 不改確認條件、不改清段、不改 `published/` |
| `session_writeback.check_target` | 多一個參數 `require_own_publish`，在既有基底判斷之後判 §2 的那一關 | 不寫任何東西 |
| `cli` | 兩個旗標與用法檢查；傳給 `check_target`；`_import_one` 的兩處 `by_source` 改走同一個過濾 | 不改 `Index.by_source`、不改一般 import 的其他規則 |
| `fingerprint` | 能力欄位與版本 | |

依賴方向不變（`cli → session_writeback → store`）。SOLID：S、「寫回能不能做」仍只在 `session_writeback`，「發佈了什麼」由做確認的 `store` 記；O、不帶旗標走原路；L、I、D 無新型別或介面，不適用。

紀錄寫失敗只用既有的 `say` 警告一行（前景是 stderr；背景上傳器照它既有的去處），上傳結果不變：結果是舊紀錄或沒紀錄，只會多拒絕。
delete 與在途確認不另外序列化（`forget_local` 之後，在途確認可能又寫出紀錄）：殘留的紀錄只在 Drive 仍是「本機發佈過的那一版」時放行，且 `deleted`／`not-local`／remote-miss 的既有檢查排在前面。

## 4. 精簡與捨棄的方案

- 重用：`store.write_atomic`、`update_sent`、`base_snapshot`、`_refused`、既有 lease 拒絕輸出。
- 估計：`src` 約 60 行、測試約 220 行，**1 個 PR**。
- 捨棄：
  - `--base-md5`：見 J-828-1。
  - 不加旗標、直接收緊 `--session`：會改變既有呼叫端行為。
  - 由 sidecar 判斷是否首次寫回：週期寫入是 `agora continue` 子行程做的，sidecar 分不出來。

## 5. 與 MLP 端的相依（MLP#2786）

- MLP 只在 crash 寫回帶旗標。**兩個能力欄位分開檢查**。分叉只在**寫前**（**stdout 空**），判定沿用 #826 M-2（1、7、14 分叉；4、8 稍後再試、上限後分叉；2 照現行 retry），本單只加：8＋`no-publish-record` 不重試、直接分叉。分叉＝一般 import＋`--exclude-session <S>`，**不拿掉旗標重跑**。
- stdout 有 `agora:<S>` 就是已寫進 S（含 inline 上傳回 3／7／8）：照 #826 的寫後處理，**不分叉**。
- 缺任一能力欄位：不寫回也不分叉，保留原始資料、回報 agora 待升級。不可改用一般 import（可能寫到 S）或 `--as-new`（同來源已有 `chunks/1` session 時只回它的 id、什麼都沒匯入）。兩個旗標同一個 PR 出，正常只會兩個都有或都沒有。
- 週期寫入與 crash 寫回要用同一個 agora state 目錄，否則拿不到紀錄（沒有可通過的未確認條目時就是 `no-publish-record`）。
- 兩邊合併順序不拘（靠能力欄位）；MLP 實際用得到要等映像帶到新版 agora。

## 6. 已知限制

| 編號 | 限制 |
|---|---|
| L-828-1 | 既有檢查通過，但沒有有效紀錄、也沒有可通過的未確認條目（例如他機建的 S、本機首次寫回上傳前就 crash、state 目錄重建、升級後還沒發佈過）→ 拒絕後分叉。不掉資料 |
| L-828-2 | 本機拉下他機版本後，又以別的指令（例如改標題）發佈過，紀錄就是那一版，旗標放行。此時仍靠 `previous_sources`、「變少不覆蓋」與 MLP 的 M-3 |
| L-828-3 | **本單不杜絕覆寫。** 上傳前的租約／基底檢查和 copy 不是原子的：兩者之間他機取得租約並寫入，仍會被蓋掉。假設是既有的 best-effort 租約互斥（持有期間他機不寫）。PM 12-27 裁定不求原子寫入 |

## 7. 介面契約

| 編號 | 輸入 → 輸出 |
|---|---|
| C-828-1 | 不帶旗標、紀錄寫得進去 → stdout、stderr、exit 碼與寫到 Drive 的內容和今天相同；本機只多 `own-publish/<ulid>`。紀錄寫失敗 → 只多一行警告 |
| C-828-2 | 旗標沒配 `--session` → exit 1，不同步、不寫 mirror／索引／outbox／Drive |
| C-828-3 | capabilities 的 `cli.import_require_own_publish_flag`、`cli.import_exclude_session_flag` 都是 `true`，版本加一 |
| C-828-4 | 上傳輪通過既有各關並取得寫鎖、Drive＝送出的版本（含又 stage 了新版）、紀錄寫入成功 → 紀錄＝該 md5。寫入失敗 → 舊紀錄或無紀錄、上傳結果不變、一行警告。資料夾 ID 拿不到或變了、缺段、拿不到寫鎖 → 紀錄不變 |
| C-828-5 | 帶旗標、既有檢查（含 lineage）通過、Drive md5 是 §2 三者之一（三者各自單獨成立都算）→ 寫回結果與不帶旗標相同 |
| C-828-6 | 帶旗標、`check_target` 通過、不在三者之內、有紀錄 → exit 7 `stale-base`，stdout 空、不寫 mirror／索引／outbox／Drive |
| C-828-7 | 同上但沒有有效紀錄（缺、壞）→ exit 8 `no-publish-record`，stdout 空、同樣什麼都不寫 |
| C-828-8 | `check_target` 的既有拒絕，帶旗標時 exit 碼與 `code` 不變；本關與 lineage 拒絕同時成立 → 回本關的碼（noop 亦然） |
| C-828-9 | `--exclude-session S`、S 的來源是 E、沒有別的候選 → 新建 S'（raw＝E 的完整匯出，即使 S 有增量游標）；本次匯入不 stage、不改寫 S（S 既有的待上傳條目仍由上傳器照常處理） |
| C-828-10 | 同一 state、索引看得到前次成果時循序重跑，且實際選中的最新合格候選未分支（或內容沒變）、內容比較通過 → 更新或 noop 它，不新建（其他情形照一般 import 的分支與「變少不覆蓋」規則）；排除後只剩舊格式候選 → 新建、不報錯 |
| C-828-11 | 與 `--session`／`--as-new` 同用、或 S 格式不合 → exit 1，state、索引、outbox、Drive 都不變、stdout 空；不帶旗標的一般 import 行為不變 |

## 8. 測試策略

單元層，用既有的假 Drive 與 `import --session` 測試。先紅的一案：本機發佈 M1 → Drive 換成他機的 M2、mirror 同步到 M2、E 不在 `previous_sources` 且內容不少 → 不帶旗標會寫（今天）、帶旗標回 7。

另外要有的案例（斷言看 exit、JSON、stdout、outbox／state、假 Drive 內容）：

| 案例 | 對應 |
|---|---|
| 三種通過依據各自單獨；紀錄缺、壞、state 重建但條目有效 | C-828-5、C-828-7 |
| 缺紀錄＋`less-content`、缺紀錄＋`source-elsewhere`、noop＋他機版本 | C-828-8 |
| 紀錄寫失敗（故障注入），比較 stdout、exit、Drive | C-828-1 |
| directed 與整份列表兩條確認路徑各一；資料夾 ID 未知／改變、缺段、拿鎖失敗、確認時又有新版 | C-828-4 |
| 通過本關後、上傳前 Drive 被改 → 上傳 7、條目留在 outbox（既有行為，補一案固定） | §2 |
| 旗標無 `--session` 時沒有任何 Drive 呼叫 | C-828-2 |
| 寫前拒絕 stdout 空；寫後 inline 上傳回 7／8 時 stdout 有 S | C-828-6、§5 |
| 選中的候選已分支且內容有變（含 S' 未分支、但較新的 T 已分支）、原地更新路徑內容變少 | C-828-10 |
| 紀錄寫失敗：已有舊紀錄、首次寫入各一 | C-828-4 |
| 可控交錯：確認移出、`sent_md5` 更新、delete 各與本關讀取交錯 → 不放行非本機發佈的版本 | C-828-5、C-828-6 |
| 兩個能力欄位各自的值；呼叫端四種組合由 MLP 測 | C-828-3、§5 |
| S 有待上傳條目時分叉（上傳 inline 代打）：本次匯入寫下的只有 S' | C-828-9 |
| S 的不同寫法都被排除；多候選、只剩舊格式候選、舊 raw 讀不到 | C-828-10、C-828-11 |
| 格式不合、互斥：state、索引、outbox、Drive 不變 | C-828-11 |

能力版本依實作時基準加一（現為 20）。

改壞驗證：

| 改壞 | 應該紅的 |
|---|---|
| 旗標那一關不做 | C-828-6、C-828-7 |
| 通過集合加回基底 | C-828-6 |
| 紀錄寫在資料夾 ID／段檢查之前 | C-828-4 |
| 只濾 `existing`、不濾游標 probe | C-828-9（claude 增量匯出） |
| 紀錄改成只在條目移出 outbox 時寫 | C-828-4、C-828-5（確認時又有新版的案例） |

## 9. 審查回覆

| 發現 | 回覆 |
|---|---|
| 高 1 分叉可能寫回 S | `--exclude-session`（§2.1、C-828-9～11）；PM 已同意 |
| 高 2 檢查到 copy 的空窗 | 列為 L-828-3 與假設，不求原子寫入（PM 裁定） |
| 中 3 紀錄寫入太早 | 採：移到各關與寫鎖之後；delete 不序列化，理由見 §3 |
| 中 4 拒絕順序矛盾 | 採：順序寫進 §2，C-828-8 改寫 |
| 中 5 逐字不變與警告 | 採：C-828-1、C-828-2 改寫 |
| 中 6 並行重判 | 不加鎖內重判；理由與讀取順序寫進 §2 |
| 低 7 敘述過於絕對 | 採：L-828-1、§5 改寫 |
| 低 8 測試不足 | 採：§8 補案例表 |

`85800281` 補審：

| 發現 | 回覆 |
|---|---|
| 高 9 上傳器仍會推 S 的既有 outbox | 改窄契約並明示（§2.1、C-828-9）。不讓上傳器排除 S：下一個任何指令照樣會推，它本來就有基底檢查 |
| 高 10 缺能力的舊版 | 採：分開檢查，缺任一就不分叉、保留資料（§5） |
| 中 11 重試不重複建的前提 | 採：限定循序重試（§2.1、C-828-10），不加跨行程來源鎖 |
| 中 12 複用任一候選 | 採：§2.1 寫明取捨 |
| 中 13 驗證時點 | 採：命令入口驗證（§2.1、C-828-11） |

對 `b3c0b0c5` 的複審：

| 發現 | 回覆 |
|---|---|
| 高 14 寫前／寫後的 7、8 | 採：§5 只在 stdout 空時分叉 |
| 中 15 循序重試遇分支或變少 | 採：限定 C-828-10 與 §2.1，不改一般 import 的規則 |
| 中 16 C-828-4 缺寫入失敗 | 採 |
| 低 17 兩個能力欄位 | 採：C-828-3、§8 |
| 部分解決的 3、6～9 | §3 寫明 forget 後可能重建；§2 的「只會多拒絕」標為推論並加交錯測試；L-828-1 限定；§8 補案例 |

對 `fd48e245` 的再複審：

| 發現 | 回覆 |
|---|---|
| 中 18 前提限定錯候選 | 採：改限定「實際選中的最新合格候選」，不加 S' 識別 |
| 低 19 內容變少只在原地更新路徑 | 採 |
