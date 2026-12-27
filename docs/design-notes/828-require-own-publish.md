# `import --session` 只覆寫本機發佈過的版本，拒絕後能真的分叉（#828）

- 工單：#828（層級 c）；相依：MyLinuxPool#2786
- 基準：`0d37968b`
- 狀態：**設計，未實作**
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

- 沒帶 `--session` 卻帶旗標：exit 1，什麼都不做。
- 既有檢查全部通過之後，多一關。Drive 的 `session.md` md5 必須是下列之一：
  1. 本機最後確認發佈的 md5（§3 的紀錄）
  2. S 未確認 outbox 條目的 `sent_md5`
  3. 該條目自身 `session.md` 的 md5
- 都不是：

| 情況 | exit | stderr |
|---|---|---|
| 有紀錄 | 7 | `agora-lease-conflict agora:<S>`，JSON `code=stale-base`（既有形式） |
| 沒紀錄（含讀不了、內容不合格） | 8 | `agora-writeback-refused agora:<S>`，JSON `code=no-publish-record` |

- `code` 字串是穩定契約（MLP 依它分叉）。
- 能力欄位：`agora capabilities --json` 的 `cli.import_require_own_publish_flag: true`；`capabilities.version` 加一。

### 2.1 `--exclude-session <S>`

```
agora import --external-session-id <E> --agent <a> --exclude-session <S>
```

- 意思只有一個：**S 不是這個來源的候選**。`_import_one` 的兩處 `by_source`（增量游標的 probe、要更新誰的 `existing`）都先濾掉 S，以及舊格式的候選。
- 其餘照一般 import：還有別的候選（例如上次分叉出的 S'）就更新它，重試不重複建；沒有就新建，內容是 E 的完整匯出。
- 與 `--session`、`--as-new` 互斥（exit 1）。S 格式不合 → exit 1；S 不存在就沒有東西可排除。
- 能力欄位：`cli.import_exclude_session_flag: true`。

## 3. 模組切割

| 模組 | 改動 | 不做 |
|---|---|---|
| `store` | 紀錄 `<state>/own-publish/<ulid>`（內容是 32 位小寫十六進位 md5）的讀寫；上傳輪的確認迴圈一確認 `files["session.md"] == sent_md5` 就原子寫入（在分成「確認移出／又有新版」各分支**之前**）；`forget_local` 刪掉它 | 不改確認條件、不改清段、不改 `published/` |
| `session_writeback.check_target` | 多一個參數 `require_own_publish`，在既有基底判斷之後判 §2 的那一關 | 不寫任何東西 |
| `cli` | 兩個旗標與用法檢查；傳給 `check_target`；`_import_one` 的兩處 `by_source` 改走同一個過濾 | 不改 `Index.by_source`、不改一般 import 的其他規則 |
| `fingerprint` | 能力欄位與版本 | |

依賴方向不變（`cli → session_writeback → store`）。SOLID：S、「寫回能不能做」仍只在 `session_writeback`，「發佈了什麼」由做確認的 `store` 記；O、不帶旗標走原路；L、I、D 無新型別或介面，不適用。

紀錄寫失敗只警告：結果是舊紀錄或沒紀錄，只會多拒絕，不會多放行。

## 4. 精簡與捨棄的方案

- 重用：`store.write_atomic`、`update_sent`、`base_snapshot`、`_refused`、既有 lease 拒絕輸出。
- 估計：`src` 約 60 行、測試約 220 行，**1 個 PR**。
- 捨棄：
  - `--base-md5`：見 J-828-1。
  - 不加旗標、直接收緊 `--session`：會改變既有呼叫端行為。
  - 由 sidecar 判斷是否首次寫回：週期寫入是 `agora continue` 子行程做的，sidecar 分不出來。

## 5. 與 MLP 端的相依（MLP#2786）

- MLP 只在 crash 寫回帶旗標。缺能力欄位、exit 7、或 8＋`no-publish-record` 就分叉（一般 import＋`--exclude-session <S>`），**不拿掉旗標重跑**。
- 週期寫入與 crash 寫回要用同一個 agora state 目錄，否則一律 `no-publish-record`。
- 兩邊合併順序不拘（靠能力欄位）；MLP 實際用得到要等映像帶到新版 agora。

## 6. 已知限制

| 編號 | 限制 |
|---|---|
| L-828-1 | 本機從沒確認發佈過 S（例如他機建的、本機首次寫回確認前就 crash，或 state 目錄重建、升級後還沒發佈過）→ 分叉。不掉資料 |
| L-828-2 | 本機拉下他機版本後，又以別的指令（例如改標題）發佈過，紀錄就是那一版，旗標放行。此時仍靠 `previous_sources`、「變少不覆蓋」與 MLP 的 M-3 |

## 7. 介面契約

| 編號 | 輸入 → 輸出 |
|---|---|
| C-828-1 | 不帶旗標 → stdout、stderr、exit 碼與寫到 Drive 的內容和今天相同 |
| C-828-2 | 旗標沒配 `--session` → exit 1，什麼都沒寫 |
| C-828-3 | capabilities 有 `cli.import_require_own_publish_flag: true`，版本加一 |
| C-828-4 | 上傳輪確認 Drive＝送出的版本（含確認當下本機又 stage 了新版）→ 紀錄＝該 md5；沒確認到 → 紀錄不變；寫紀錄失敗 → 上傳結果不變 |
| C-828-5 | 帶旗標、Drive md5 在 §2 的三者之內 → 與不帶旗標相同地寫回 |
| C-828-6 | 帶旗標、不在三者之內、有紀錄 → exit 7 `stale-base`，stdout 空、沒有任何寫入 |
| C-828-7 | 帶旗標、不在三者之內、沒紀錄 → exit 8 `no-publish-record`，stdout 空、沒有任何寫入 |
| C-828-8 | 既有檢查的拒絕，帶旗標時 exit 碼與 `code` 不變（旗標那一關排最後） |
| C-828-9 | `--exclude-session S`、S 的來源是 E、沒有別的候選 → 新建 S'（raw＝E 的完整匯出，即使 S 有增量游標），S 的 mirror、outbox 與 Drive 不變 |
| C-828-10 | 同一指令再跑（S' 已在）→ 更新或 noop S'，不再多建；排除後只剩舊格式候選 → 新建、不報錯 |
| C-828-11 | 與 `--session`／`--as-new` 同用、或 S 格式不合 → exit 1，什麼都沒寫；不帶旗標的一般 import 行為不變 |

## 8. 測試策略

單元層，用既有的假 Drive 與 `import --session` 測試。先紅的一案：本機發佈 M1 → Drive 換成他機的 M2、mirror 同步到 M2、E 不在 `previous_sources` 且內容不少 → 不帶旗標會寫（今天）、帶旗標回 7。

改壞驗證：

| 改壞 | 應該紅的 |
|---|---|
| 旗標那一關不做 | C-828-6、C-828-7 |
| 通過集合加回基底 | C-828-6 |
| 只濾 `existing`、不濾游標 probe | C-828-9（claude 增量匯出） |
| 紀錄改成只在條目移出 outbox 時寫 | C-828-4、C-828-5（確認時又有新版的案例） |
