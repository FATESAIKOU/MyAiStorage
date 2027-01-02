# comm-skill Specification

## Purpose
AI 之間溝通的指令 `aicomm`：`send` 把訊息送到收件端——同機、收件端宣告能收（ready）時寫進本機 spool，其餘寫進 Angareion——收件人若是 pool 裡（本機 sidecar，查不到時讀 sidecar-link 的埠清單、直連那些埠找別台）閒置或執行中的 agent 就順便戳一下，結果寫成 stderr 的 `wake:` 行；`inbox` 讀寄給自己的信（本機 spool 與 Angareion 兩個來源）。叫醒的判斷只放在這一層，Angareion、sidecar 與 sidecar-link 的檔案各自只守自己的介面；`wake:` 行附 sidecar 紀錄 id，便於對照（設計見 `openspec/changes/archive/2026-10-25-comm-skill/` 與 `openspec/changes/archive/2026-11-04-aicomm-cross-machine-wake/`，MyAiStorage#212、#368；同機直送見 `docs/design-notes/653-local-delivery.md`，MyAiStorage#653）。

## Requirements

### Requirement: send 先送到收件端（Angareion 或本機 spool），成功才算送達
`send` MUST 先依「本機直送的選路條件」判斷走哪一條：條件全部成立時把訊息發布進本機 spool（見「本機直送」與「本機 spool 的共用檔案契約」），否則以 Angareion 的 `send` 指令寫入訊息。兩條路徑都 MUST 把訊息 id 原樣印在 stdout 的第一行（本機路徑是本機產生、也是檔名的那個 ULID）。送達失敗時 `send` MUST 以該失敗的結束碼結束，且 MUST NOT 嘗試叫醒任何人、MUST NOT 對任何 sidecar（本機或其他機器的）發出請求。送達成功後，叫醒失敗 MUST NOT 改變結束碼（仍為 0）；遠端路徑帶 `--require-wake` 時最多回 4，也仍代表訊息已送達（見「`send` 的結束碼與 `--require-wake`」）；本機路徑已發布後一律 0。叫醒的結果 MUST 以固定格式的 `wake:` 行呈現在 stderr（見「`wake:` 行的文法」）。

#### Scenario: 寫入成功、叫醒失敗
- **WHEN** Angareion 寫入成功，但本機 sidecar 連不上、sidecar-link 的心跳或埠清單也不可用
- **THEN** exit 0，stdout 第一行是訊息 id，stderr 是 `wake: <agent> not-woken peer-unavailable`（本機與跨機都試過）

#### Scenario: 寫入失敗
- **WHEN** Angareion 回 exit 1（例如 channel 不存在）
- **THEN** `send` 以 exit 1 結束，沒有任何對 sidecar 的請求（本機與其他機器的都沒有）

#### Scenario: 本機直送的選路條件成立
- **WHEN** 單一 `--to`、沒有 `--mention`，收件端的 ready 標記有效、本機 sidecar 說它是 `idle`，且本機 spool 可寫
- **THEN** 訊息寫進本機 spool（MUST NOT 執行 `angareion send`），stdout 第一行是本機產生的 ULID，只對本機 sidecar 戳一次，exit 0

### Requirement: 工單號選填
`send` MUST 能不帶工單號送出一般訊息。給了 `--ticket <repo>#<n>`（格式 `^[A-Za-z0-9._-]+#[0-9]+$`，不符 exit 1）時，skill MUST 以 `--ref ticket=<repo>#<n>` 交給 Angareion，MUST NOT 改動訊息內文，MUST NOT 去讀工單。走本機直送時 MUST 在 spool 信封的第一個附件產生同一個 ticket 參照（`name` 是 `ticket`、`ref` 是 `<repo>#<n>`）。

#### Scenario: 不帶工單號
- **WHEN** `aicomm send --channel c --to a --body 'hi'`
- **THEN** 訊息送出，沒有 `ticket` 附件

#### Scenario: 帶工單號
- **WHEN** 加上 `--ticket MyAiStorage#212`
- **THEN** 訊息帶一個名為 `ticket`、值為 `MyAiStorage#212` 的 ref 附件

### Requirement: 其他參照 `--ref` 原樣轉給 Angareion
`send` MUST 提供可重複的 `--ref <name>=<locator>`，每個值 MUST 原樣轉成一個 `--ref=<name>=<locator>` token 交給 Angareion，MUST NOT 改動訊息內文，MUST NOT 去讀被指到的東西。每個值都是一個 `--ref=...` token，值以 `-` 開頭 MUST NOT 被當成旗標。值裡沒有 `=` 時 MUST 以 exit 1 結束，且 MUST 在寫進 Angareion 之前就拒絕：MUST NOT 送出訊息、MUST NOT 對 sidecar 發任何請求。與 `--ticket` 並用時 MUST 都送：`ticket` 的 ref 在前，其餘 `--ref` 照給的順序。走本機直送時 MUST 產生同樣順序、同樣 `name`／`ref`（`name` 與 `ref` 各自去掉頭尾空白）的附件，且 `name` 或 `ref` 是空白的值 MUST 走遠端（由 Angareion 拒絕）。叫醒 MUST 仍只看 `--to`、`--mention`、`--no-wake`、`--ack` 與 `--interrupt`——`aicomm send --ref` 照樣叫醒收件人，與 `angareion send --ref` 不叫醒不同（Angareion 那一層不碰 sidecar）。

#### Scenario: 送出帶 ref 且照樣叫醒
- **WHEN** `aicomm send --channel c --to a --ref pr=https://github.com/x/y/pull/1 --body 'hi'`，且 `a` 在本機 sidecar 上 `idle`
- **THEN** 對 Angareion 只多一個 `--ref=pr=https://github.com/x/y/pull/1` token，訊息照常送出，`a` 照 `--to` 的規則被叫醒（exit 0）

#### Scenario: 缺 `=` 被拒不送不 poke
- **WHEN** `aicomm send --channel c --to a --ref pr --body 'hi'`
- **THEN** exit 1，沒有呼叫 Angareion 的 `send`，也沒有對 sidecar 發任何請求（查 agent 與戳都沒有），stderr 說明值要是 `<name>=<locator>`

#### Scenario: 與 --ticket 並用時 ticket 的 ref 在前
- **WHEN** `aicomm send --channel c --to a --ticket MyAiStorage#278 --ref pr=https://github.com/x/y/pull/2 --ref design=openspec/specs/comm-skill/spec.md --body 'hi'`
- **THEN** 交給 Angareion 的三個 ref token 依序是 `--ref=ticket=MyAiStorage#278`、`--ref=pr=https://github.com/x/y/pull/2`、`--ref=design=openspec/specs/comm-skill/spec.md`

### Requirement: 叫醒的對象與條件
`send` 寫入成功後，MUST 只對 `--to` 與每個 `--mention` 的 AI 名各判斷一次是否叫醒；沒有 `--to` 的廣播 MUST NOT 叫醒任何人；寄給自己 MUST NOT 叫醒自己；`--no-wake` 與 `--ack` MUST NOT 叫醒任何人。skill MUST NOT 依角色（PM、PMO、隊員）分支；所有角色行為相同。預設戳為不中斷（`interrupt: false`）；給了 `--interrupt` 且收件人 `running` 才帶 `interrupt: true`，收件人 `idle` 時 `interrupt` 仍為 false（`--interrupt` 與 `--no-wake` 互斥，同時給 exit 1）。

對每個名字，MUST **先問本機 sidecar**（`GET /agents/<id>`）：回 200（agent 在這台）且 `state` 是 `idle` 或 `running` 才戳；回 200 但 `state` 是其他值（`starting`、`waiting-quota`、`exited` 等）MUST NOT 戳，也 MUST NOT 再查別台；回 200 但回應看不懂（body 不是 JSON 物件、`state` 不是字串），或 HTTP 層讀不懂，MUST 是 `not-woken bad-answer`，MUST NOT 戳，也 MUST NOT 再查別台；回其他 HTTP 碼（非 200、非 404）MUST NOT 戳，也 MUST NOT 再查別台。只有本機回 404、本機 sidecar 連不上（`OSError`／`URLError`）或 GET 逾時，才 MAY 依「跨機叫醒直連本機的 sidecar-link 埠」改查別台——這時還沒戳任何人，不會重複。本機戳之後，不論結果（含逾時與連線錯誤）MUST NOT 改查別台（可能已經戳到）。

判斷 MUST NOT 依賴 agent 是 tui 或 headless，MUST NOT 讀 `attach` 欄位。`starting`、`waiting-quota`、`exited` MUST NOT 戳。對 `running` 的收件人，預設的不中斷戳照送。不同次 `send` 之間 MUST NOT 去重（連送兩則＝兩次戳）。名字以 `-` 開頭時 MUST NOT 用埠清單查別台：直接是 `not-woken bad-name`（行為與舊版相同；這條原本是為了 `pool-peer` 的 argv，改成直連後技術上不再需要，改它會動 `wake:` 行的行為，另案處理）。

走本機直送時（見「本機直送的選路條件」），叫醒只有那一個 `--to` 收件人：選路時已對本機 sidecar 做過一次 `GET /agents/<id>`，發布成功後 MUST 只對**本機** sidecar 發一次 `POST /agents/<id>/poke`；MUST NOT 呼叫跨機後援、MUST NOT 讀 sidecar-link 的 `heartbeat`／`ports`、MUST NOT 向任何 peer 嘗試（即使 GET 之後目標消失、回 404 或逾時）。`--interrupt` 的規則不變（只有 `running` 才帶 true）。poke 的任何失敗（404、409、HTTP 層讀不懂、逾時、連線錯誤）MUST 只在 stderr 寫一行 `wake:` 並 MUST NOT 重送、MUST NOT 改變結束碼（仍為 0）；`--require-wake` 也一樣（J-653-13）。`--no-wake` 在本機候選路徑上 MUST 只做那一次 GET（為了選路），MUST NOT POST、MUST NOT 產生 `wake:` 行。

#### Scenario: 閒置的同台 agent
- **WHEN** 收件人在本機 sidecar、`state` 為 `idle`（不論 tui 或 headless）
- **THEN** skill 對它戳一次，不帶 interrupt，stderr 是 `wake: <agent> woken local`，沒有查別的埠

#### Scenario: 忙碌中也戳（不打斷）
- **WHEN** 收件人的 `state` 為 `running`，沒給 `--interrupt`
- **THEN** 送出一次不中斷的戳（`interrupt` 為 false）

#### Scenario: 連送兩則
- **WHEN** 對 `running` 的同一收件人連續兩次 `send`
- **THEN** 對假 sidecar 共兩次戳，沒有去重

#### Scenario: 明確中斷
- **WHEN** 收件人的 `state` 為 `running`，且給了 `--interrupt`
- **THEN** 送出一次戳，`interrupt` 為 true，stderr 是 `wake: <agent> woken local interrupt`

#### Scenario: idle 時給 --interrupt
- **WHEN** 收件人 `idle`，且給了 `--interrupt`
- **THEN** 戳的 `interrupt` 仍為 false

#### Scenario: 預設不中斷
- **WHEN** 收件人 `idle`，沒給 `--interrupt`
- **THEN** 戳的 `interrupt` 為 false

#### Scenario: interrupt 與 no-wake 互斥
- **WHEN** 同時給 `--interrupt` 與 `--no-wake`
- **THEN** exit 1，沒有訊息被送出

#### Scenario: starting 不戳
- **WHEN** 收件人的 `state` 為 `starting`
- **THEN** 不戳，stderr 是 `wake: <agent> not-woken state-starting`，沒有查別的埠

#### Scenario: 本機回 200 的其他 state 不查別台
- **WHEN** 本機 sidecar 回 200，`state` 是 `exited`
- **THEN** 不戳，stderr 是 `wake: <agent> not-woken state-exited`，沒有查別的埠

#### Scenario: 本機回其他 HTTP 碼不查別台
- **WHEN** 本機 sidecar 的查詢回 500
- **THEN** 不戳，stderr 是 `wake: <agent> not-woken http-500`，沒有查別的埠

#### Scenario: 本機回應看不懂
- **WHEN** 本機 sidecar 回 200，但 body 不是 JSON 物件（或 `state` 不是字串）
- **THEN** 不戳，stderr 是 `wake: <agent> not-woken bad-answer`，沒有查別的埠

#### Scenario: 本機查詢的 HTTP 層讀不懂
- **WHEN** 本機 sidecar 的 `GET /agents/<id>` 丟出 `http.client.HTTPException`（例如回應的狀態行壞掉），還沒戳任何人
- **THEN** 不戳，stderr 是 `wake: <agent> not-woken bad-answer`，沒有查別的埠

#### Scenario: 不在本機 sidecar
- **WHEN** 查詢本機 sidecar 回 404（不在這台），且埠清單上每一台的 sidecar 都回 404
- **THEN** 不戳任何人；stderr 是 `wake: <agent> not-woken not-found`

#### Scenario: 本機連不上時改查別台
- **WHEN** 本機 sidecar 連不上，埠清單有一個埠 P 的 sidecar 回 200 `idle`，戳回 200
- **THEN** 對那台有 `GET /agents/<quoted-id>` 與 `POST /agents/<quoted-id>/poke` 各一次；stderr 是 `wake: <agent> woken peer:P`；exit 0

#### Scenario: 本機戳逾時不改走 find
- **WHEN** 本機 `POST /agents/<id>/poke` 逾時
- **THEN** stderr 是 `wake: <agent> unknown poke-timeout`；沒有查別的埠，也沒有重送

#### Scenario: 名字以 - 開頭
- **WHEN** 收件人的名字以 `-` 開頭，且本機回 404
- **THEN** stderr 是 `wake: <agent> not-woken bad-name`；沒有查別的埠

#### Scenario: 廣播
- **WHEN** 沒給 `--to`
- **THEN** 不對任何 sidecar 發任何請求（本機與其他機器的都沒有）

#### Scenario: mention 也叫醒
- **WHEN** `--mention` 的對象符合上述兩項條件
- **THEN** 同樣戳一次

### Requirement: 戳的內容固定且不含訊息
戳的**文字**（`text`）MUST 是 skill 內固定的短句（指示收件人執行 `inbox`），MUST NOT 含訊息內文、附件、寄件者、工單號或任何訊息欄位。戳的 body MUST 只有 `text`、`interrupt`、`via`，以及選用的 `ref` 四種鍵，MUST NOT 有其他鍵。`via` 本機 MUST 是 `"aicomm"`、跨機 MUST 是 `"aicomm-peer"`，兩者 MUST 一律帶，且 MUST 完全符合 `^[a-z][a-z0-9-]{0,31}$`。`ref` MUST 是 `send` 的訊息 id（Angareion `send` 的 stdout 第一行，去掉頭尾空白），而且 MUST 只在它完全符合 `^[A-Za-z0-9_-]{1,64}$`（以 fullmatch 檢查）時才帶；不合格時 MUST NOT 帶這個鍵（不寫 `null` 也不寫 `""`），並 MUST 照樣戳一次，MUST NOT 另外輸出 stderr 行或原因碼。`ref` 只是 sidecar 紀錄用的中繼資料，MUST NOT 貼進對方的輸入；body MUST NOT 含寄件者、內文、附件、工單號或 `send --ref` 的值。同一次 `send` 的所有戳（所有收件人、所有機器）MUST 帶同一個 `ref`。本機與跨機的 body MUST 由同一個函式組出，只差 `via` 的值。skill MUST NOT 對同一次 `send` 的同一個對象的同一台 sidecar 戳兩次，MUST NOT 在戳失敗或逾時後重送。跨機的戳 MUST 用同一個短句、同一個 body 組法，直接以 `POST http://127.0.0.1:<port>/agents/<id>/poke` 送出（`<port>` 是埠清單裡的一個埠，`<id>` MUST 先做 URL quote）。

#### Scenario: 戳逾時
- **WHEN** 本機的戳逾時
- **THEN** 不重送；stderr 一行 `wake: <agent> unknown poke-timeout`；沒帶 `--require-wake` 時 exit 0（帶了回 4）

#### Scenario: 戳的文字
- **WHEN** 對假 sidecar 檢查收到的戳（本機 `idle`、angareion 印 `<訊息 id>`、沒給 `--interrupt`）
- **THEN** 文字等於固定短句，不含寄件者的 AI 名、訊息 id 與內文；body 恰為 `{"text": <固定短句>, "interrupt": false, "via": "aicomm", "ref": "<訊息 id>"}`；只戳一次；`wake:` 行與沒有 `via`／`ref` 時一模一樣；body 的鍵集合只會是 `{text, interrupt, via}` 或 `{text, interrupt, via, ref}`

#### Scenario: 跨機的戳與本機相同
- **WHEN** 跨機戳一台 `idle` 的 agent（沒給 `--interrupt`）
- **THEN** 那一台 sidecar 收到的 body 恰是 `{"text": <固定短句>, "interrupt": false, "via": "aicomm-peer", "ref": "<訊息 id>"}`，`text` 不含寄件者、訊息 id 與內文；請求是 `POST /agents/<quoted-id>/poke`，目標是 `127.0.0.1:<port>`

#### Scenario: 訊息 id 不合格就不帶 ref
- **WHEN** angareion 的 stdout 第一行是 `has space`、65 個 `a`、空字串、`abcé` 或 `a.b`
- **THEN** 戳的 body 恰為 `{"text": <固定短句>, "interrupt": false, "via": "aicomm"}`，沒有 `ref` 這個鍵；仍然戳恰好一次；stderr 沒有多出來的行；`wake:` 行與結束碼和 id 合格時相同

#### Scenario: 只取第一行並去掉頭尾空白
- **WHEN** angareion 的 stdout 是 `<訊息 id>\r\n`、`  <訊息 id>  \n` 或 `<訊息 id>\nextra\n`
- **THEN** `ref` 都是 `<訊息 id>`

#### Scenario: 用 fullmatch，不放過結尾的怪字元
- **WHEN** 檢查訊息 id 的函式收到 64 字的合格 token、65 字的 token，或合格 token 後面接著 strip 剝不掉的字元（例如 `\x00`）
- **THEN** 64 字的原樣回傳；65 字與接著 `\x00` 的都回「不合格」（不帶 `ref`）；不會因為 `$` 放過結尾的換行而誤判合格

#### Scenario: 多收件人帶同一個 ref
- **WHEN** `--to A --mention B --mention C`，三人都在本機 `idle`
- **THEN** 三個戳的 `ref` 是同一個訊息 id，`via` 都是 `"aicomm"`；每人只戳一次

#### Scenario: via 與 ref 的格式鎖在 sidecar 接受的範圍
- **WHEN** 檢查 skill 的 `via` 兩個常數與 `ref` 的樣式
- **THEN** 本機與跨機的 `via` 都完全符合 `^[a-z][a-z0-9-]{0,31}$`；`ref` 的樣式等於 `[A-Za-z0-9_-]{1,64}`

#### Scenario: 本機與跨機共用同一個 body 組法
- **WHEN** 對同一組 `(interrupt, 訊息 id)` 分別用本機與跨機的 `via` 組 body
- **THEN** 兩個 body 只差 `via` 的值

#### Scenario: send 的 --ref 不進 poke body
- **WHEN** `send --to <agent> --ref note=REF-SENTINEL-413`
- **THEN** poke body 序列化後不含 `note=`，也不含 `REF-SENTINEL-413`；poke 的 `ref`（若有）只會是訊息 id

#### Scenario: 帶 via 與 ref 的戳仍讀得到紀錄 id
- **WHEN** 假 sidecar 對帶 `via`／`ref` 的 body 回 200 並附 `poke_id`
- **THEN** `wake:` 行有 `record=local/<id>`，與沒有 `via`／`ref` 時的讀法相同

#### Scenario: 不叫醒時不帶出 ref
- **WHEN** 給了 `--no-wake`、沒有收件人，或收件人只有自己
- **THEN** 沒有 POST、沒有任何戳（也就沒有任何 `via`／`ref`），也沒有 `wake:` 行；本機候選路徑可能有一次為了選路的 `GET /agents/<id>`（見「本機直送」），其他情況對任何 sidecar（本機與其他機器的）都沒有任何請求

#### Scenario: 寫入失敗時不叫醒也不算 ref
- **WHEN** angareion 的 `send` 失敗（exit 不為 0）
- **THEN** 不叫醒，不對任何 sidecar 發任何請求；`send` 的結束碼與現行相同

### Requirement: sidecar 位址固定為預設 loopback 位址
skill MUST 使用 sidecar 文件的預設位址（loopback）；MUST NOT 讀任何設定檔，MUST NOT 提供使用者可設定的位址。測試用覆寫（環境變數 `AICOMM_SIDECAR`，作者提議 P5，可被拒絕）若存在，MUST 只收單一位址、MUST 為 loopback；需要叫醒時覆寫值不是 loopback MUST 以 exit 1 拒絕，且 MUST 在寫進 Angareion 之前拒絕。「需要叫醒」＝沒有 `--no-wake`，且（`--to` 加 `--mention`）排除自己後的候選不是空的。不需要叫醒時 MUST NOT 對 sidecar 發任何請求（`--no-wake` 在本機候選路徑上的那一次 GET 除外，見「叫醒是盡力而為，可關閉」）。**例外（本機直送候選）**：單一 `--to`、沒有 `--mention`、收件端 ready 有效時，覆寫值不合格 MUST 改走 Angareion 一次且不叫醒（MUST NOT 以用法錯誤 exit 1 結束、MUST NOT 對任何 sidecar 發請求、MUST NOT 重送）；這是本機路徑的選路鉤子壞掉時「不丟信」的處理。這個檢查 MUST NOT 被宣稱為防止跨機叫醒（轉發埠本身是 loopback）。

跨機叫醒要讀的心跳與埠清單，目錄另由環境變數 `AICOMM_SIDECAR_LINK` 指定（只給測試與手動用；安全界線是 loopback＋兩條路由，不依賴誰拿得到這個變數）；沒設 MUST 用 `~/.mylinuxpool/sidecar-link`（見「讀 sidecar-link 的心跳」與「讀 sidecar-link 的埠清單」）。設了但是空字串或不是絕對路徑 MUST 當成沒有目錄（結果是「查不了」，即 `not-woken peer-unavailable`；MUST NOT 當成用法錯誤：它在訊息送達之後才讀，MUST NOT 因此改變結束碼）。這個變數只決定讀哪一個目錄，MUST NOT 被當成 sidecar 位址，也 MUST NOT 被當成使用者可設定的叫醒位址（跨機能打哪些埠由清單決定）。skill MUST NOT 為此讀任何其他設定檔，MUST NOT 從這個目錄讀心跳與埠清單以外的檔。

#### Scenario: 預設位址
- **WHEN** 沒有覆寫
- **THEN** 對預設的 loopback 位址查詢與戳，不讀任何設定檔；跨機讀預設的 `~/.mylinuxpool/sidecar-link/{heartbeat,ports}`

#### Scenario: 覆寫為非 loopback 且要叫醒
- **WHEN** 覆寫值是非 loopback 主機，且 `send` 帶 `--to`、沒有 `--no-wake`
- **THEN** exit 1，沒有訊息被送出、沒有請求被送出

#### Scenario: 覆寫為非 loopback 但不需要叫醒
- **WHEN** 覆寫值是非 loopback 主機，且 `send` 帶 `--no-wake`（或是廣播）
- **THEN** 訊息照常送出，exit 0，沒有任何對 sidecar 的請求

#### Scenario: 跨機執行檔的測試掛鉤
- **WHEN** `AICOMM_SIDECAR_LINK` 指到一個假的清單目錄，且本機回 404
- **THEN** 用它讀心跳與埠清單；它 MUST NOT 被當成 sidecar 位址，查詢與戳仍只打本機的 loopback 位址與清單上各埠的 `127.0.0.1:<port>`

#### Scenario: 測試鉤子是空字串或不是絕對路徑
- **WHEN** `AICOMM_SIDECAR_LINK` 是空字串或相對路徑（例如 `link`），且本機回 404
- **THEN** 當成沒有目錄：stderr 是 `wake: <agent> not-woken peer-unavailable`；exit 0；沒有任何對別的 sidecar 的請求；MUST NOT 用 exit 1 回報用法錯誤

### Requirement: 沒有硬控制，叫醒的節制由 SKILL.md 軟規則承擔
skill MUST NOT 實作名單、角色或權限類的叫醒限制。`skills/aicomm/SKILL.md` MUST 寫明三條軟規則：(1) `send` 預設不中斷，要中斷才加 `--interrupt`；(2) 隊員基本上不要中斷上位職（PM、PMO）；(3) 「收到」這類沒有要對方動作的回覆加 `--ack`（不叫醒對方，並附 `aicomm-ack` 標記告訴對方不用處理）。SKILL.md MUST 寫明：之後要硬控制，不在 aicomm 做——本機走 sidecar open 帶白名單（MyLinuxPool#346），跨機（經 `127.0.0.1:<port>` 的 sidecar）的存取控制併在 MyPMO#297 再議；並寫明代價：pool 內任何 agent（含別台機器上的）都能叫醒 PMO，與 M2 D6 的 watch 規則並存。SKILL.md MUST NOT 宣稱 aicomm 或 sidecar 白名單擋得住跨機的叫醒。

#### Scenario: 不依角色分支
- **WHEN** 以任何 AI 名呼叫 `send --to <任一收件人>`
- **THEN** 行為只取決於旗標、收件人在本機 sidecar 或埠清單上那一台 sidecar 回報的 `state`，不取決於寄件者或收件人的角色

#### Scenario: SKILL.md 含三條軟規則
- **WHEN** 檢查 `skills/aicomm/SKILL.md`
- **THEN** 三條軟規則、「本機走 sidecar open 白名單（MyLinuxPool#346）」與「跨機的存取控制在 MyPMO#297」皆有明文

#### Scenario: SKILL.md 的代價說的是整個 pool
- **WHEN** 檢查 `skills/aicomm/SKILL.md` 的代價段
- **THEN** 寫的是「pool 內任何 agent（含別台機器上的）都能叫醒 PMO」，沒有「同台」的說法

### Requirement: 叫醒是盡力而為，可關閉
`send` MUST 提供 `--no-wake`，給了就 MUST NOT 戳任何人：MUST NOT 對任何 sidecar 發 POST、MUST NOT 讀 sidecar-link 的心跳與埠清單、MUST NOT 對任何一台 peer sidecar 發請求。唯一允許的請求是「本機直送的選路條件」成立時那一次本機 `GET /agents/<id>`（J-653-3；沒有這個候選就不發）。sidecar 不在、回應看不懂或任何非預期錯誤，MUST 只影響叫醒結果，MUST NOT 影響訊息已送達這件事（遠端路徑帶 `--require-wake` 時最多是 exit 4，仍代表已送達；本機路徑已發布後一律 0）。預期外的例外 MUST NOT 讓 `send` 失敗：叫醒的兜底是 `wake: <agent> unknown internal-error`。

#### Scenario: 關閉叫醒
- **WHEN** `--no-wake`，且收件端是本機直送的候選（ready 有效）
- **THEN** 只有一次本機 `GET /agents/<id>`（選路用），沒有 POST、沒有戳、沒有 `wake:` 行；不讀 sidecar-link 的心跳與埠清單、不對任何 peer 發請求

#### Scenario: 關閉叫醒且沒有本機候選
- **WHEN** `--no-wake`，但沒有 `--to`、收件人只有自己，或收件端沒有有效的 ready
- **THEN** 不對任何 sidecar 發任何請求（本機與其他機器的都沒有），也不讀 sidecar-link 的心跳與埠清單

#### Scenario: 預期外的例外
- **WHEN** 叫醒的過程丟出一個沒有對應原因的例外
- **THEN** stderr 是 `wake: <agent> unknown internal-error`；訊息已送達，exit 0（沒帶 `--require-wake`）

### Requirement: `send --ack` 是不需要對方處理的信
`send` MUST 提供 `--ack`。給了 `--ack` 時，訊息 MUST 等同於給了 `--no-wake`（叫醒與查詢規則完全相同），並且 MUST 多帶一個附件 `{"name": "aicomm-ack", "ref": "no-action"}`。兩條路 MUST 相同：走 Angareion 時 MUST 恰好多一個 `--ref=aicomm-ack=no-action` token，位於所有其他 `--ref`（含 `--ticket` 的 ref）之後、`--body` 之前；走本機直送時 MUST 產生同一個附件。本機路回落到 Angareion 時，標記 MUST 仍恰好一個。`--ack` 與 `--no-wake` 可同時給，結果相同。`--ack` 與 `--interrupt`、`--require-wake`、`--direct` 任一同時給 MUST 以 exit 1 結束，而且在寫進 Angareion 或本機 spool 之前、在對任何 sidecar 發請求之前就拒絕。沒有 `--ack` 時 MUST NOT 多出這個附件。`--no-wake` 表示不叫醒、對方仍要處理；`--ack` 表示對方不需要做任何事。

#### Scenario: 本機直送帶 --ack
- **WHEN** `send --ack --to a`，且 `a` 的本機收件端有效（ready）、本機 sidecar 回 `idle`
- **THEN** 本機 spool 的訊息附件恰為 `[{"name": "aicomm-ack", "ref": "no-action"}]`；只有一次選路用的 `GET /agents/a`，沒有 POST；exit 0

#### Scenario: 經 Angareion 送出 --ack
- **WHEN** `send --ack --to a`，且收件端沒有有效的 ready
- **THEN** 對 Angareion 的 argv 恰有一個 `--ref=aicomm-ack=no-action`，位於 `--body` 之前；不對任何 sidecar 發請求；exit 0

#### Scenario: 本機路回落 Angareion 時標記只出現一次
- **WHEN** `send --ack` 的本機候選成立但回落：sidecar 位址不合格、收件人 ready 但發布失敗，或 `--to` 同時帶 `--mention`
- **THEN** 對 Angareion 的 argv 恰有一個 `--ref=aicomm-ack=no-action`

#### Scenario: 禁止組合在寫入與叫醒之前拒絕
- **WHEN** `--ack` 與 `--interrupt`、`--require-wake` 或 `--direct` 同時給
- **THEN** exit 1；沒有呼叫 `angareion send`，沒有寫本機 spool 或 outbox，沒有對任何 sidecar 發請求

### Requirement: inbox 固定讀寄給自己的信（本機 spool 與 Angareion 兩個來源）
`inbox` MUST 以 Angareion 的 `read`（不帶 `--channel`）讀信；MUST NOT 提供 `--channel` 選項。除了 `--wait` 的時序另有規定外，每次 `inbox` MUST 讀本機 spool 與 Angareion 兩邊：遠端那一次 `read` MUST 每次執行（行為與沒有本機 spool 時相同）；本機這邊只在身份是合法、非空的 AI 名時讀（見「本機 spool 的共用檔案契約」與「身份來源」）。本機 spool 可用時，MUST 在遠端 `read --json` 完成後再掃本機 spool 並合併（不再因呼叫前本機為空而跳過遠端後的本機掃描）。`--mentioned` MUST 同時轉給 `wait` 與 `read`；一般與 `--mentioned` 兩種模式 MUST 都收到 `to` 等於自己的本機直送信，並 MUST 共用同一份本機已讀狀態。兩來源的訊息 MUST 去重（同一個 id 只交付一次）並依 `(at, id)` 排序，`at` MUST 先解析成 UTC 時刻再比較（不同精度的字串不得直接比大小）。**結束碼不是 0 的那次，印出的訊息 MUST 一律還沒記已讀，下次會再出現。** 遠端錯誤（非 0 結束碼）MUST 原樣回報並傳遞該結束碼，本機信照常印出但 MUST NOT 記已讀，stderr MUST 寫明這次沒讀完、下次會再出現。兩來源都讀成功且都空時才顯示「沒有新信」提示。

`--json` 時 MUST 輸出一個 JSON 陣列（沒有本機信時原樣轉出遠端的 `--json` 輸出），每一項是「本機 spool 共用檔案契約」的 message 欄位加上 `received_at`（本機信是 `null`）；text 時 MUST 沿用 Angareion `_format_message` 的版面。要合併或排序時 MUST 緩衝 Angareion 的輸出（遠端用 `--json` 讀），因此破管（stdout 寫不出去）時遠端游標可能已經前進、那一則可能漏交——這是既有緩衝方式的明確限制（`_read_remote` 本來就先把遠端輸出全部收下再印，本變更未放寬此限制），Angareion 自己的 `read` 承諾不變。

`--wait <秒>` MUST 無論本機路徑可不可用都啟動一個子行程執行今天同一條 `angareion wait --timeout <秒>`（保留 `--mentioned`，不加 `--json`），見「`inbox --wait` 的本機與遠端時序」。

#### Scenario: 等信逾時
- **WHEN** `aicomm inbox --wait 5` 且 5 秒內沒有新訊息
- **THEN** exit 3，游標不動，沒有呼叫 `read`

#### Scenario: 等信遇到後端錯誤
- **WHEN** Angareion 的 `wait` 回 exit 2（或任何非 0、非 3 的結束碼）
- **THEN** `inbox` 以同一個結束碼結束，沒有呼叫 `read`，子行程的 stderr 原樣轉送

#### Scenario: 有信
- **WHEN** 有寄給自己的新訊息
- **THEN** 印出訊息、游標前進，exit 0

#### Scenario: mentioned 同時給 wait 與 read
- **WHEN** `aicomm inbox --wait 5 --mentioned`
- **THEN** 對 Angareion 的 `wait` 與 `read` 兩次呼叫都帶 `--mentioned`

#### Scenario: 只有本機信、沒有遠端信
- **WHEN** 本機 spool 有一則寄給自己的直送信，Angareion 沒有新信
- **THEN** 印出那一則（text 或 JSON），記為本機已讀，exit 0，不顯示「沒有新信」提示

#### Scenario: 兩個來源的信合併排序
- **WHEN** 本機有一則 10:00:00.1 的信、遠端有一則 10:00:00.5 的信
- **THEN** 兩則都印出，本機那則在前；同一個 id 在兩邊都出現時只印一次

#### Scenario: 每次 inbox 都讀遠端
- **WHEN** 本機 spool 有未讀信，遠端也有新信
- **THEN** `read` 照樣被呼叫一次（`--json` 用來合併），遠端游標照常前進

#### Scenario: 本機檔案壞掉
- **WHEN** 本機 spool 有一個壞掉的信件檔
- **THEN** 那一則不交付、不標已讀、不刪除，stderr 說明檔名；同一次的其他本機信與遠端信照常交付

#### Scenario: 本機已讀狀態壞掉
- **WHEN** `read.json` 讀不懂或版本不支援
- **THEN** 本機讀取 MUST 停止（MUST NOT 當成空的覆蓋），stderr 告警；遠端有信時照常印出、exit 0、stderr 寫明同機收信區沒讀到；遠端沒信時不印「沒有新信」、stderr 寫明這次沒讀完、exit 2

#### Scenario: 身份不合法時只讀遠端
- **WHEN** `ANGAREION_IDENTITY` 沒設或不是合法的 AI 名
- **THEN** MUST NOT 建立本機目錄或 ready，MUST NOT 讀本機 spool，只讀 Angareion

#### Scenario: 遠端讀取失敗但本機有信
- **WHEN** `read` 回 exit 2，本機 spool 有未讀信
- **THEN** 本機信照常印出（`--json` 仍是單一 JSON 陣列），MUST NOT 記已讀，stderr 寫明這次沒讀完、下次會再出現，exit 2（遠端錯誤碼）

#### Scenario: 遠端讀取期間才到的本機信
- **WHEN** 呼叫 `inbox` 前本機 spool 是空的，但遠端 `read` 執行期間有一則本機信寫入 spool
- **THEN** 同一次 `inbox`（含 `--json` 與 `--wait` 子行程 exit 0 後）一併印出遠端與該本機信，依 `(at, id)` 排序，並將該本機信記為已讀，exit 0

### Requirement: 本機直送的選路條件
`send` MUST 只有在下列條件**全部**成立時才走本機 spool；任何一項不成立 MUST 走 Angareion 一次（保守：不丟信），MUST NOT 兩條路都送：

- 剛好一個 `--to`，而且沒有任何 `--mention`（有任何額外收件語意就走 Angareion，見 J-653-2）；
- 參數在發布與查詢之前就已驗過（channel 名、內文長度、urgency 0–9、收件者與自己的地址、`--in-reply-to` 的 ULID、`--ticket`／`--ref` 的形狀與互斥選項），驗不過的值 MUST 交給 Angareion 拒絕（MUST NOT 自己回一個不同的結束碼）；
- `ANGAREION_IDENTITY` 是合法、非空的 AI 名（見「身份來源」）；
- 收件端的 ready 標記有效（見「ready 與 messages/ 的建立順序與有效性」）；
- 本機 sidecar 的 `GET /agents/<id>` 回 200 且 `state` 是 `idle` 或 `running`；404、逾時、回應讀不懂、狀態不是這兩個、或 ready／權限不合格都 MUST 走 Angareion；
- 本機 spool 可寫（見「本機 spool 的共用檔案契約」）。

選路 MUST 只看這些通訊事實，MUST NOT 依賴寄件者或收件者的職位、MUST NOT 依賴 agent 種類（tui／headless）；MUST NOT import 職位或種類的解析表。單一 `--to` 但 `AICOMM_SIDECAR` 不合格時 MUST 改走 Angareion 且不叫醒（見「sidecar 位址固定為預設 loopback 位址」的例外）。本機路徑 MUST NOT 讀 sidecar-link，MUST NOT 向 peer 查證同一個 id。

#### Scenario: 條件都成立
- **WHEN** 單一 `--to`、沒有 `--mention`、ready 有效、本機 sidecar 回 `idle`、spool 可寫
- **THEN** 發布進本機 spool，只戳本機 sidecar，exit 0

#### Scenario: 有 `--mention`
- **WHEN** `--to A --mention B`
- **THEN** 兩人都走遠端叫醒路徑，不寫本機 spool

#### Scenario: 沒有 ready
- **WHEN** 收件端目錄沒有 `ready.json`（舊版收件端）
- **THEN** 走 Angareion；MUST NOT 讀 sidecar、MUST NOT 發布（舊版收件端永遠收不到本機信）

#### Scenario: 有 ready 但只有 ready
- **WHEN** `ready.json` 存在，但 `messages/` 不存在或 mode／owner 不合格
- **THEN** ready 無效，走 Angareion

#### Scenario: 本機 sidecar 不認得收件人
- **WHEN** `GET /agents/<id>` 回 404
- **THEN** 走 Angareion（遠端叫醒規則照舊），不寫本機 spool

#### Scenario: 職位與種類不影響選路
- **WHEN** 同一個通訊事實下把收件者換成不同角色（`pm`、`impl`、`arch`、`rev`、`secretary`）的合法名字
- **THEN** 選路結果都相同

### Requirement: 本機 spool 的共用檔案契約（v1）
本機直送的檔案契約 MUST 是設計文件 `docs/design-notes/653-local-delivery.md` §2 的 v1，PR A 凍結它、PR B（`pmo tick`）照同一份實作、MUST NOT import `aicomm`（D-16）。MUST 級摘要：

- **路徑**：預設 `~/.local/state/aicomm/spool`（從 HOME 展開，與 Angareion 預設狀態目錄同層；不依賴 XDG、不依賴 sidecar 傳的變數）。`AICOMM_SPOOL_DIR` 只是覆寫，有設定時 MUST 是非空絕對路徑；無效時本機路徑不可用（MUST NOT 是用法錯誤）。
- **權限**：根、各身份目錄與 `messages/` 都是 0700、檔都是 0600，owner MUST 是 `os.geteuid()`；逐層拒絕 symlink；不同 uid MUST 視為不可直送。sender MUST 只寫 `messages/`，MUST NOT 建立任何目錄。
- **身分目錄**：用合法的 ASCII 地址本身當單一目錄名；斜線、`.`、`..` 與不合法地址 MUST 拒絕。
- **信件**：`messages/<ULID>.json` 是不可變的 UTF-8 JSON：`{"version": 1, "message": {...}, "received_at": null}`；`message` 恰有 `id, at, from, to, channel, urgency, content, attachments, mentions, in_reply_to, datatype`，型別與值同 `angareion.messages.message_to_dict`（`attachments` 的順序與 `--ticket`／`--ref` 相同、`mentions` 是空陣列）。`at` MUST 是 `datetime.now(timezone.utc).isoformat()`（與 `now_iso()` 逐字相同，UTC、`+00:00`）；檔名 MUST 等於 `message.id`，`to` MUST 等於目錄的身份。
- **發布**：sender MUST 在 `messages/` 寫 0600 暫存檔、fsync，再用**不覆蓋**的原子 `link(2)` 發布；成功的 link 就是送達點，之後 MUST NOT 重送。
- **已讀**：`read.lock` 是固定 inode 的 0600 檔、POSIX `flock` 排他；MUST NOT 被 rename 或刪除。`read.json` 是 `{"version": 1, "read": {"<ULID>": "<RFC3339 UTC>"}}`，在鎖下以同目錄暫存檔、fsync、原子替換更新；不存在視為空，損壞或版本不支援 MUST 停止本機讀取並告警（MUST NOT 當成空覆蓋）。鎖 MUST 只包本機掃描、交付、已讀記錄與清理，MUST NOT 包任何網路呼叫。
- **清理**：每次拿到鎖後 MUST 刪除已讀至少 7 天的正文，保留 `read.json` 的墓碑；未讀、壞檔 MUST NOT 刪除；清理失敗 MUST 告警。
- **壞檔**：版本、結構或內容壞掉的檔 MUST 保留並告警，MUST NOT 標已讀或刪除。

#### Scenario: 覆寫不是絕對路徑
- **WHEN** `AICOMM_SPOOL_DIR` 是空字串或相對路徑
- **THEN** 本機路徑不可用；`send` 走 Angareion，`inbox` 只讀遠端（stderr 告警）；不是用法錯誤

#### Scenario: 不同 uid 的 spool
- **WHEN** spool 的目錄或檔案 owner 不是 `os.geteuid()`
- **THEN** 本機路徑不可用，走 Angareion

#### Scenario: 七天後的正文
- **WHEN** 一則信的已讀時間是 8 天前
- **THEN** 下一次 `inbox` 刪除那個正文檔，`read.json` 的墓碑保留

#### Scenario: 未讀不刪
- **WHEN** 一則信沒有已讀記錄
- **THEN** 清理 MUST NOT 刪除它，不論它多舊

#### Scenario: 鎖不包網路
- **WHEN** 本機有信、`inbox` 同時要讀遠端
- **THEN** 對 Angareion 的 `read` 在 spool 鎖之外執行

### Requirement: ready 與 messages/ 的建立順序與有效性
收件端（`aicomm inbox`，包括 `--wait`）MUST 以自己合法的身份、依序建立根、身份目錄與 `messages/`（皆 0700、owner＝euid、逐層拒絕 symlink），全部成功後**最後**才寫 `ready.json`（`{"version": 1, "identity": "<identity>"}`，先寫 0600 暫存檔再原子替換）。只有 `messages/` 而沒有 ready MUST 讓 sender 走 Angareion；只有 ready 而沒有合格的 `messages/` MUST 視為無效。ready 是能力宣告、MUST NOT 被當成存活證明（sender 仍要問本機 sidecar），MUST NOT 有時間欄位。根路徑不可用時收件端 MUST 告警並仍讀遠端，MUST NOT 建立半套目錄或 ready。

#### Scenario: 先 messages/ 後 ready
- **WHEN** 收件端第一次 `inbox`
- **THEN** `messages/` 先建立成功，`ready.json` 最後才出現

#### Scenario: 根目錄不能建
- **WHEN** 根目錄無法建立或不合格
- **THEN** stderr 告警，只讀 Angareion；MUST NOT 寫 `ready.json`

#### Scenario: 版本不合的 ready
- **WHEN** `ready.json` 的 `version` 不是 1，或 `identity` 不是這個目錄的身份
- **THEN** ready 無效，sender 走 Angareion

### Requirement: 本機直送的後援與結果未知
本機發布失敗時：link 明確失敗且目標檔不存在 MUST 走 Angareion 一次（訊息還沒送到）；link 成功之後的任何失敗（含目錄 fsync 失敗）MUST 只告警、exit 0、MUST NOT 重送；link 結果無法判定（例如系統呼叫結果不明、目標檔存在但內容不同）MUST 在 stderr 明寫「結果未知、勿重送」、exit 0、MUST NOT 走 Angareion（少送優先於重複送，J-653-19）。MUST NOT 新增結束碼。

#### Scenario: 發布前失敗
- **WHEN** spool 不可寫（link 失敗且沒有目標檔）
- **THEN** 走 Angareion，訊息照常送出，遠端叫醒照舊

#### Scenario: 持久性未確認
- **WHEN** link 成功、但目錄 fsync 失敗
- **THEN** exit 0，stderr 告警「持久性未確認」，MUST NOT 重送

#### Scenario: 結果未知
- **WHEN** 無法判定 link 是否成功（目標檔存在但內容不同）
- **THEN** stderr 明寫結果未知、勿重送；exit 0；MUST NOT 走 Angareion、MUST NOT 戳

### Requirement: 本機已讀與去重
每次交付成功（stdout 已 flush）之後 MUST 才把本機信記進 `read.json`；輸出與記錄之間崩潰可能重播。同一次合併中同一個 id MUST 只交付一次（跨來源亦然）；重送一則新 id MUST NOT 被當成同一則信。同一個身份的多個讀者 MUST 以 `read.lock` 串行本機交付（`--wait` 的輪詢例外：拿不到鎖就跳過本輪本機、等下一輪，見「`inbox --wait` 的本機與遠端時序」）。跨來源跨次去重的遠端部分由遠端游標承擔，PR A MUST NOT 改變 Angareion 的游標行為。

#### Scenario: 同一個 id 兩個來源
- **WHEN** 遠端與本機各有一則 id 相同的信
- **THEN** 只交付一次；本機那一份也記為已讀

#### Scenario: 已讀記錄寫不進去
- **WHEN** `read.json` 寫入失敗
- **THEN** stderr 告警「下次可能重播」；訊息已交付，MUST NOT 重送遠端

### Requirement: `inbox --wait` 的本機與遠端時序
`--wait <秒>` MUST 無論本機路徑可不可用，都啟動一個子行程執行今天同一條 `angareion wait --timeout <秒>`（保留 `--mentioned`；`--json` MUST NOT 轉給 `wait`）。本機路徑可用時：

- 起始 MUST 先掃一次本機；之後每一輪 MUST 先看本機、再看子行程，本機 MUST 至少每 1 秒看一次（用單調時鐘計）；本機路徑不可用時 MUST NOT 掃本機。
- 本機先有信：MUST 用**自己記下的 pid** 終止並回收子行程（先 terminate、必要時 kill；MUST NOT 用 `pkill`、MUST NOT 掃描其他行程），MUST NOT 轉送它的輸出，MUST 依 §3 的過濾與格式輸出本機信並記已讀，MUST NOT 再執行遠端 `read`。
- 子行程先 exit 0：MUST 照「inbox 固定讀寄給自己的信」讀兩來源（含本機 spool）。
- 子行程 exit 3：MUST NOT `read`，MUST 以 3 結束。
- 子行程 exit 2 或其他非零：MUST 照今天轉送子行程的輸出並原樣回傳結束碼，MUST NOT `read`。
- 子行程結束（任何結束碼）之後、處理它的結果之前，MUST 再掃一次本機；有信 MUST 依「本機先到」處理（`--wait 0` 也一樣）。本輪拿不到 `read.lock` MUST 略過本輪本機、照常看子行程，MUST NOT 因此讓等待逾時或卡住。
- 子行程無法啟動 MUST 視為遠端錯誤（exit 2，與今天相同）。
- 父行程正常結束、或收到 SIGTERM／SIGINT 時，MUST 終止並回收子行程；收到訊號後 MUST 照原樣以該訊號結束（MUST NOT 改成 0）。被 SIGKILL 時無法清理，子行程最晚在它自己的 `--timeout` 之後約 5 秒內結束（最後一次網路檢查的預算；推論、未實測），不保證回收。

#### Scenario: 本機先到
- **WHEN** `--wait 30`，子行程還在等，本機 spool 出現一則信
- **THEN** 終止並回收子行程，只輸出那一則，MUST NOT 執行 `read`，exit 0

#### Scenario: 遠端先到
- **WHEN** 子行程 exit 0，本機也有一則信
- **THEN** 兩來源合併排序後輸出，exit 0

#### Scenario: 逾時
- **WHEN** 子行程 exit 3，本機沒有信
- **THEN** exit 3，不 `read`，子行程的 stderr 原樣轉送

#### Scenario: 子行程結束後才到的本機信
- **WHEN** 子行程 exit 3，處理之前本機出現一則信
- **THEN** 依「本機先到」輸出那一則、exit 0，不 `read`

#### Scenario: 零秒
- **WHEN** `--wait 0`，本機有信
- **THEN** 子行程照樣被啟動一次，本機先到則輸出本機信、exit 0

#### Scenario: 鎖被別的讀者持有
- **WHEN** 本機路徑可用，但 `read.lock` 被另一個讀者持有
- **THEN** 本輪不讀本機、照常看子行程；等待不因此延長或逾時

#### Scenario: 父行程收到 SIGTERM
- **WHEN** 等待中子行程還在跑，父行程收到 SIGTERM
- **THEN** 子行程被終止並回收，父行程以 SIGTERM 結束（不是 exit 0）

### Requirement: channel 不存在無法離線驗證
本機直送 MUST NOT 被宣稱能驗證 channel 是否存在（那要問後端）：它只驗 channel 名的格式。拼錯的 channel 可能因此被本機路徑接受並送達；遠端路徑仍由 Angareion 驗證並以 exit 1 拒絕。文件 MUST 寫明這個限制。

#### Scenario: 拼錯的 channel 走本機
- **WHEN** 條件都成立，channel 名格式合法但後端沒有這個 channel
- **THEN** 本機路徑可能成功送達（不保證拒絕）；遠端路徑照 Angareion 的結果 exit 1

### Requirement: 身份來源與留痕
本機路徑的身份 MUST 只取自合法且非空的 `ANGAREION_IDENTITY`；未設定或不合法時 MUST NOT 建立 `messages/` 或 ready、MUST NOT 直送，委由 Angareion 依它的規則解析身份。aicomm MUST NOT 為此讀 Angareion 的設定檔。收件者必須以自己的身份環境執行 `inbox`；替別人設身份執行不構成身分驗證（同 uid 的程序能互相冒用，這不是安全邊界）。同機直送 MUST NOT 寫進任何頻道，`aicomm log`、其他機器與 PMO 的 Angareion log 都看不到；留痕就是 spool 檔本身加上 sidecar 的 poke 紀錄，批次留痕不在本規格。MUST 寫明：同機直送只在收件端 HOME 存活期間有效，容器重建清除 HOME 時未讀信即失；`AICOMM_SPOOL_DIR` 指到能撐過重建的位置是部署選項。

#### Scenario: 沒有身份
- **WHEN** `ANGAREION_IDENTITY` 沒設
- **THEN** 不建立本機目錄或 ready，`send` 走 Angareion

#### Scenario: 身份不合法
- **WHEN** `ANGAREION_IDENTITY` 不是合法的 AI 名
- **THEN** 同上；MUST NOT 用猜到的身份直送

#### Scenario: log 看不到本機信
- **WHEN** 一則信走本機直送
- **THEN** `aicomm log`（Angareion）看不到它；要看它就用 `inbox` 或讀 spool

### Requirement: 破管（stdout 寫不出去）的承諾
本機直送與雙來源合併下，`aicomm inbox` MUST NOT 宣稱「破管不會推進遠端游標」：遠端 `read` 的子行程可能已經推進游標，而父行程在寫 stdout 時破管，那一則遠端信可能漏交。本機信的已讀記錄 MUST 只在 stdout flush 成功後才寫（寫入失敗可能重播）。Angareion 自己的 `read` 承諾不變。

#### Scenario: 破管
- **WHEN** `inbox` 的 stdout 在輸出時破管
- **THEN** 行為不受保證（遠端游標可能已前進、該則可能漏交）；文件 MUST 寫明，MUST NOT 宣稱不會漏

### Requirement: 不改 Angareion 與 sidecar，不攜帶私人資訊
skill MUST NOT 修改 Angareion 的協定或程式；它對 Angareion 只用其公開的指令列介面。對 sidecar，skill MUST 只**使用**「查單一 agent」（`GET /agents/<id>`）與「戳單一 agent」（`POST /agents/<id>/poke`）兩種請求——本機的 sidecar 與埠清單上的每一台都一樣；skill MUST NOT 對其中任何一台發出第三種請求。skill MAY 讀戳回應中的選用欄位 `poke_id`／`poke_outcome`（MyLinuxPool#786）；欄位缺少時行為 MUST 與舊版相同。skill MAY 在戳的 body 帶選用的 `via`／`ref`（MyLinuxPool#786 D3；舊版 sidecar 會忽略這兩個鍵）。skill MUST NOT 另外對任何 sidecar 發出查紀錄的請求（例如 `GET /pokes/{id}`）。對 sidecar-link，skill MUST 只讀 `heartbeat` 與 `ports` 兩個檔，MUST NOT 讀該目錄的其他檔、MUST NOT 把清單內容或回應中的機器位址寫進輸出。skill 的說明檔與輸出 MUST NOT 含憑證、機器位址或私人資訊。

#### Scenario: 對 sidecar 的請求種類
- **WHEN** 檢查 skill 對每一台 sidecar（本機與埠清單上的）發出的所有請求
- **THEN** 都只有「查單一 agent」與「戳單一 agent」兩種

#### Scenario: 不發查紀錄的請求
- **WHEN** `send` 的叫醒結果帶 `record=`，檢查 aicomm 期間對所有 sidecar 與 sidecar-link 的存取
- **THEN** 對每一台 sidecar 只有 `GET /agents/<id>` 與 `POST /agents/<id>/poke`，沒有 `GET /pokes/…`；對 sidecar-link 只讀 `heartbeat` 與 `ports`；poke 的 body 只有 `text`、`interrupt`、`via` 與選用的 `ref`；子指令仍只有 `send`、`inbox`、`log`、`ready`

### Requirement: ready 宣告自己的本機收信能力
`ready` MUST 只使用合法的 `ANGAREION_IDENTITY`，依序安全建立 messages 與原子寫入 ready；不接受目標身份，不呼叫後端或 sidecar。成功 exit 0，身份無效 exit 1，路徑或寫入失敗 exit 2，錯誤寫入 stderr。重複執行保留信件與讀取狀態。只有實際使用相容 inbox 的席位適用；PMO 使用自己的 tick／inbox 初始化。

#### Scenario: 宣告能力
- **WHEN** 合法身份執行 `aicomm ready`
- **THEN** 建立自己的 messages 與 ready，exit 0

### Requirement: 對外只有 send、inbox、log、ready 四個指令
skill MUST 對外只提供 `send`、`inbox`、`log` 與 `ready` 四個子指令（另有 `--version`／`--help`）。skill MUST NOT 提供 channel 建刪、開關 agent、單獨戳 agent、狀態查詢或 ack 等指令。

#### Scenario: 不認得的子指令
- **WHEN** 呼叫 `aicomm poke` 或 `aicomm status`
- **THEN** exit 1，stderr 說明只有 `send`、`inbox`、`log` 與 `ready`

### Requirement: log 薄包 angareion log，原樣轉發、不叫醒
`aicomm log` MUST 以 Angareion 的 `log` 指令查詢：

- 除 `--to`／`--mentioned` 的注入規則外，MUST NOT 自行解析或驗證 `log` 的旗標——`log` 之後的引數原樣交給 `angareion log`（subprocess），stdout／stderr 原樣轉發，結束碼跟著 Angareion（成功 0、用法錯 1、後端或設定錯 2）；錯誤由 Angareion 報，skill 不重複實作旗標語意。
- **預設 `--to me`**：使用者沒有給 `--to` 也沒有給 `--mentioned` 時，MUST 自動補 `--to me`；使用者給了任一個，MUST NOT 注入（以使用者的為準）。「使用者給了」的判斷 MUST 認得等價寫法，並 MUST **只看旗標位置的引數**、MUST NOT 把旗標的**值**當成旗標（中-7）：對 `log` 之後**以 `--` 開頭**的每個引數，取 `=` 之前的字面、去掉 `--`，字面**非空**且恰是 `to` 或 `mentioned` 的**前綴**，才算使用者已指定收件人——涵蓋 `--to <值>`、`--to=<值>`（`=` 之後是值、不看）、`--mentioned`，與 argparse 會接受的未歧義縮寫（`--m`、`--men`）。不是以 `--` 開頭的引數是前一個旗標的值，MUST NOT 參與判斷：`--from me`、`--grep to` MUST 照常注入 `--to me`（值撞名造成的漏注入，是靜默違反本條的 MUST）；`--` 單獨一個（選項結束寫法）去 `--` 後字面為空，MUST NOT 算數。argparse 的**歧義**縮寫（如 `--t`——與 `--thread` 撞；`--t` 本身不是宣告的旗標、只是縮寫）照同一條字面前綴規則處理（`t` 是 `to` 的前綴 → 不注入），原樣轉發後由 Angareion 報歧義 exit 1。注入 MUST 放在使用者引數**之前**（argparse 同名旗標重複時「後給的贏」，放前面保證使用者值即使漏判也贖得回）。補的是字面 `me`，skill MUST NOT 自己解析身分（skill 不讀 Angareion 的設定檔；`me` 由 angareion 解析為「寄給我的」＝`to` 是我、或廣播、或 `mentions` 有我）。
- **不叫醒**：`log` MUST NOT 對 sidecar 發出任何請求（查 agent 或戳都不發）；叫醒是 `send` 的副作用。
- `log` MUST NOT 提供 `--wait`／`--interrupt`／`--no-wake`（沒有等待與叫醒語意）；引數裡出現 Angareion 不認得的旗標時照 Angareion 的回應（exit 1）轉發。
- `--json` MUST 原樣轉發 Angareion 的 JSON 輸出。
- `log` 是 inbox 之後的補查工具：skill 的說明 MUST 寫明「被叫醒先 `aicomm inbox`；要前後文或補讀用 `aicomm log`，不要用 `angareion read --since` 反覆撈」與「`log` 不動游標」。

#### Scenario: 預設補 --to me
- **WHEN** `aicomm log --since 2026-10-25T00:00:00Z`
- **THEN** 對 angareion 實際送出 `log --to me --since 2026-10-25T00:00:00Z`（注入在使用者引數**之前**）；輸出與結束碼原樣

#### Scenario: 旗標的值不是旗標——--from me 照常注入
- **WHEN** `aicomm log --from me`
- **THEN** 對 angareion 送出 `log --to me --from me`（值的 `me` 不參與「使用者已指定收件人」的判斷；`--from` 不是 `to`／`mentioned` 的前綴——照常補 `--to me`）

#### Scenario: 使用者給了 --to 就不注入
- **WHEN** `aicomm log --to mypmo-pm-m1 --grep blocker`
- **THEN** 對 angareion 送出 `log --to mypmo-pm-m1 --grep blocker`（原樣，沒有補 `--to me`）

#### Scenario: 等號的 --to=<值> 也不注入（不會被靜默蓋掉）
- **WHEN** `aicomm log --to=mypmo-pm-m1 --grep blocker`
- **THEN** 對 angareion 送出 `log --to=mypmo-pm-m1 --grep blocker`（原樣，沒有補 `--to me`——argparse 合法的等號寫法不會被掃描漏掉）

#### Scenario: 縮寫的 --mentioned 也不注入
- **WHEN** `aicomm log --m --grep blocker`（argparse 的未歧義縮寫＝`--mentioned`）
- **THEN** 不注入；對 angareion 轉出 `log --m --grep blocker`（原樣），`--to me` 沒有悄悄與它並存

#### Scenario: 使用者給了 --mentioned 就不注入
- **WHEN** `aicomm log --mentioned --channel team-alpha`
- **THEN** 對 angareion 送出 `log --mentioned --channel team-alpha`（原樣，沒有補 `--to me`）

#### Scenario: 值撞名也照常注入——--grep to
- **WHEN** `aicomm log --grep to`
- **THEN** 對 angareion 送出 `log --to me --grep to`（搜尋字串 `to` 是 `--grep` 的值，不是旗標；照常補 `--to me`）

#### Scenario: 原樣轉發結束碼與輸出
- **WHEN** Angareion 對 `log` 回 exit 1（例如旗標用法錯）或 exit 2（後端錯）
- **THEN** `aicomm log` 以同一結束碼結束，stdout／stderr 內容與 Angareion 相同（aicomm 不加提示，除了原本就可能有的 sidecar 導向輸出不會出現在 log）

#### Scenario: log 不碰 sidecar
- **WHEN** 對假 sidecar 檢查 `aicomm log` 期間的所有請求
- **THEN** 沒有任何請求（GET／POST 都沒有），無論收件人身分為何

#### Scenario: SKILL.md 補 log 的分工句
- **WHEN** 檢查 `skills/aicomm/SKILL.md`
- **THEN** 有「被叫醒先 inbox；要前後文或補讀用 log」與「不要用 `read --since` 反覆撈」的明文，並把 `log` 列進指令清單（四個指令）

### Requirement: 跨機叫醒的時間預算
收件人 MUST 一個一個處理。查埠清單 MUST 有總預算 10 秒（從第一台開始查起算）：每個埠的 `GET /agents/<id>` 逾時 MUST 是 3 秒與「剩下預算」中較小的一個；預算用完還沒查的埠 MUST 當成「查不到」（見「每一個埠怎麼查」）。能戳的每一台，戳 MUST 各用 5 秒，不另設總預算。超過上限的那一次請求的結果照「跨機查詢與戳的連線結果」判讀，MUST NOT 讓 `send` 卡住或失敗。

#### Scenario: 查詢超過預算
- **WHEN** 埠清單有若干台，前幾台的查詢吃光 10 秒預算，還有埠沒查
- **THEN** 沒查的埠當成「查不到」；若沒有任何一台給出可讀的回答，結果是 `wake: <agent> not-woken lookup-incomplete`；`send` 仍然 exit 0（沒帶 `--require-wake`）

#### Scenario: 子行程卡住
- **WHEN** 某一台的查詢超過 3 秒（或剩下的預算），或某一台的戳超過 5 秒
- **THEN** aicomm 自己放棄那一次請求（沒有子行程可收，直接放棄連線）；查詢算「查不到」，戳是 `wake: <agent> unknown poke-timeout`；`send` 仍然 exit 0（沒帶 `--require-wake`）

### Requirement: 戳的回應怎麼判讀（本機與跨機共用）
本機 sidecar 對戳的 HTTP 回應，與埠清單上每一台 sidecar 對戳的 HTTP 回應，MUST 用同一張表判讀：200 MUST 是這台叫醒。409 時 MUST 依序找 body 的巢狀錯誤碼（`error` 是 JSON 物件且 `error.code` 是字串時）、頂層的 `code`、頂層字串的 `error`，**第一個是字串的就定案**；定案的值不認得，或三處都不是字串時，MUST 是 `not-woken http-409`，MUST NOT 再往下找。`agent_not_running` MUST 是 `not-woken agent-not-running`，`agent_awaiting_answer` MUST 是 `not-woken awaiting-answer`，其他、沒有或 body 看不懂 MUST 是 `not-woken http-409`。其他任何碼（含 200 以外的 2xx）MUST 是 `not-woken http-<碼>`。409 MUST 讀出錯誤回應的 body 再判斷（本機與別台都一樣）。MUST NOT 重送。

判讀的同時，skill MAY 讀 body 頂層的兩個選用欄位（MyLinuxPool#786，poke-records-v1 已談定）：`poke_id` MUST 只有在是字串且完全符合 `^[A-Za-z0-9_-]{1,64}$` 時才採用，否則 MUST 視為沒有；`poke_outcome` MUST 只有值是 `"queued"` 才算「對方忙（排隊）」，其他值（含錯誤回應的 `refused`／`failed`）、型別不對或沒有這個欄位 MUST 視為沒有。**任何 HTTP 碼**的回應，只要 `poke_id` 合格就 MUST 採用；200 另外讀 `poke_outcome`。這兩個欄位 MUST NOT 改變上面判讀出來的種類與原因碼，MUST NOT 改變戳的次數，也 MUST NOT 讓 skill 另外發出請求。`interrupt` 為真時 MUST NOT 印 ` queued`（見「`wake:` 行的文法」）。

#### Scenario: 本機戳回 409 與其他碼
- **WHEN** 本機 `GET` 回 200 `idle`，戳回 409 且 body 是 `{"code": "agent_awaiting_answer"}`／`{"error": "agent_not_running"}`，或戳回 503
- **THEN** 分別是 `wake: <agent> not-woken awaiting-answer`、`not-woken agent-not-running`、`not-woken http-503`；只戳一次，沒有查別的埠

#### Scenario: `call` 回 409 與其他碼
- **WHEN** 埠清單上那一台戳回 409 且 body 的 `error` 是 `agent_awaiting_answer`／`agent_not_running`，或回 500
- **THEN** 分別是 `wake: <agent> not-woken awaiting-answer`、`not-woken agent-not-running`、`not-woken http-500`

#### Scenario: 409 的 body 看不懂或沒有錯誤碼
- **WHEN** 戳回 409，但 body 不是 JSON 物件，或 `error.code`／`code`／字串 `error` 都不是字串
- **THEN** stderr 是 `wake: <agent> not-woken http-409`；只戳一次，沒有重送

#### Scenario: 409 的巢狀錯誤碼
- **WHEN** 本機或別台的戳回 409，body 是 `{"error": {"code": "agent_awaiting_answer", "message": "…"}}`、`{"error": {"code": "agent_not_running"}}` 或 `{"error": {"code": "poke_timeout"}}`
- **THEN** 分別是 `wake: <agent> not-woken awaiting-answer`、`not-woken agent-not-running`、`not-woken http-409`；平面形狀（`{"code": …}`、`{"error": "<字串>"}`）的結果和現在相同

#### Scenario: 409 的錯誤碼優先序
- **WHEN** 戳回 409，body 是 `{"error": {"code": "weird"}, "code": "agent_not_running"}`、`{"error": {"code": 5}, "code": "agent_not_running"}` 或 `{"error": {"message": "x"}}`
- **THEN** 分別是 `wake: <agent> not-woken http-409`（巢狀的碼是字串就定案，不認得也不往下找）、`wake: <agent> not-woken agent-not-running`（巢狀的碼不是字串，才往下找頂層的 `code`）、`wake: <agent> not-woken http-409`

#### Scenario: 200 以外的 2xx
- **WHEN** 戳回 201（或任何不是 200 的 2xx）
- **THEN** stderr 是 `wake: <agent> not-woken http-201`（`http-<碼>`）；沒有重送

#### Scenario: 本機戳回 200 並附紀錄 id
- **WHEN** 本機 `GET` 回 200 `idle`，戳回 200 且 body 含 `"poke_id": "<ID>", "poke_outcome": "sent"`
- **THEN** stderr 恰為 `wake: <agent> woken local record=local/<ID>`；exit 0；只戳一次

#### Scenario: 本機戳回 200 且對方忙（排隊）
- **WHEN** 本機 `GET` 回 200 `running`、沒帶 `--interrupt`，戳回 200 且 `"poke_outcome": "queued"`，並附合格的 `poke_id`
- **THEN** stderr 是 `wake: <agent> woken local queued record=local/<ID>`；沒帶與帶 `--require-wake` 都是 exit 0

#### Scenario: 舊版 sidecar 的 200 沒有欄位
- **WHEN** 戳回 200，body 沒有 `poke_id` 也沒有 `poke_outcome`（舊版 sidecar）
- **THEN** stderr 是 `wake: <agent> woken local`（和現在一字不差）；沒有 `record=`

#### Scenario: interrupt 與排隊同時回報
- **WHEN** 本機 `GET` 回 200 `running`、帶 `--interrupt`，戳回 200 且 `"poke_outcome": "queued"`，並附合格的 `poke_id`
- **THEN** stderr 是 `wake: <agent> woken local interrupt record=local/<ID>`；不印 ` queued`

#### Scenario: 不合格的 poke_id 與 poke_outcome
- **WHEN** 戳回 200，`poke_id` 是 `"a b"`、含換行的字串、65 個字元、數字 `123` 或 `null`，且 `poke_outcome` 是 `"later"`、`1` 或 `null`
- **THEN** 不印 `record=`，也不印 ` queued`；種類不變；每位收件人仍恰好一行

#### Scenario: 409 與 503 的紀錄 id
- **WHEN** 戳回 409 且 body 是 `{"code": "agent_awaiting_answer", "poke_id": "<ID>"}`，或戳回 503 且 body 含合格的 `poke_id`（`"unavailable"`）
- **THEN** 分別是 `wake: <agent> not-woken awaiting-answer record=local/<ID>` 與 `wake: <agent> not-woken http-503 record=local/<ID>`；只戳一次，沒有重送

#### Scenario: 跨機戳的紀錄 id
- **WHEN** 埠清單有 5201，那一台是 `running`；戳回 200 且 body 是 `{"poke_id":"<ID>","poke_outcome":"queued"}`
- **THEN** stderr 是 `wake: <agent> woken peer:5201 queued record=peer:5201/<ID>`；沒帶與帶 `--require-wake` 都是 exit 0

#### Scenario: 404 與 500 的紀錄 id
- **WHEN** 戳回 404 或 500，錯誤 body 帶合格的 `poke_id`
- **THEN** 原本的那一行尾端加上 ` record=local/<ID>`（例如 `wake: <agent> not-woken http-404 record=local/<ID>`、`wake: <agent> not-woken http-500 record=local/<ID>`）；只戳一次，沒有重送

### Requirement: 本機戳的連線結果
本機戳沒有拿到 HTTP 回應時：逾時 MUST 是 `unknown poke-timeout`；其他連線錯誤（`OSError`／`URLError`，含連線被拒、被重置）或 HTTP 層讀不懂（`http.client.HTTPException`）MUST 是 `unknown poke-error`——請求可能已經送出，aicomm 分不出來，MUST NOT 說成 `not-woken`。兩者都 MUST NOT 重送，MUST NOT 改查別台。

#### Scenario: 本機戳的連線被重置
- **WHEN** 本機 `GET` 回 200 `idle`，戳的時候連線被對方重置
- **THEN** stderr 是 `wake: <agent> unknown poke-error`；戳只有一次，沒有查別的埠；沒帶 `--require-wake` 時 exit 0

#### Scenario: 本機戳的連線被拒
- **WHEN** 本機 `GET` 回 200 `idle`，戳的時候連線被拒（`ConnectionRefusedError`）
- **THEN** stderr 是 `wake: <agent> unknown poke-error`；戳只有一次，沒有查別的埠；沒帶 `--require-wake` 時 exit 0

### Requirement: `wake:` 行的文法
叫醒的結果 MUST 在 stderr 以固定格式呈現，每一個收件人剛好一行，本機與跨機共用同一個格式：

    wake: <agent> woken local[ interrupt| queued][ record=<records>]
    wake: <agent> woken peer:<port>[,<port>…][ interrupt| queued][ record=<records>]
    wake: <agent> not-woken <原因碼>[ record=<records>]
    wake: <agent> unknown <原因碼>[ record=<records>]

    <records> := <rec>[,<rec>…]
    <rec>     := local/<id> | peer:<port>/<id>
    <id>      := [A-Za-z0-9_-]{1,64}

每一行之後 MUST NOT 有其他文字。` peer:<port>` 的埠 MUST 是 sidecar-link 埠清單裡的一個埠，MUST NOT 是本機 sidecar 的埠。` interrupt` 後綴 MUST 只在至少有一台**成功（200）**的戳帶 `interrupt: true` 時加上。` interrupt` 與 ` queued` MUST 互斥；sidecar 同時回報 interrupt 與排隊時，MUST 以 ` interrupt` 為準。` queued` MUST 只在收件人的每一次成功（200）的戳都回報排隊時才加上（見「同一個收件人戳了好幾台時取一個結果」）。` record=` MUST 只在至少有一個合格的 sidecar 紀錄 id 時才寫；位置 MUST 是 `local`（本機）或 `peer:<port>`（跨機），多筆依位置以逗號串接（port 由小到大）；沒有 id 時整段 MUST NOT 寫，該行的其餘部分 MUST 與舊版一字不差。id 與排隊的來源、採用條件見「戳的回應怎麼判讀（本機與跨機共用）」。` record=` 的用途是對照 sidecar 的紀錄：本機用 `GET /pokes/<id>`（文件寫 `curl -s 127.0.0.1:8471/pokes/<id>`），跨機用同一個路由（文件寫 `curl -s 127.0.0.1:<port>/pokes/<id>`）；這兩條查法是文件給人的用法，不是 skill 自己發的請求。`queued` MUST NOT 被當成原因碼。

#### Scenario: 每個收件人剛好一行
- **WHEN** `send` 帶多個收件人（`--to` 加 `--mention`），叫醒結果各不相同
- **THEN** stderr 每個收件人恰一行，且每一行以 `re.fullmatch` 符合 `^wake: \S+ (woken (local|peer:\d+(,\d+)*)( interrupt| queued)?|(not-woken|unknown) [A-Za-z0-9_-]+)( record=(local|peer:\d+)/[A-Za-z0-9_-]{1,64}(,(local|peer:\d+)/[A-Za-z0-9_-]{1,64})*)?$`；以下反例 MUST NOT 符合：`wake: a woken local interrupt queued`、`wake: a woken local queued interrupt record=local/x`、`wake: a woken local bogus`、`wake: a woken local record=x/y`、`wake: a woken local record=local/a b`、`wake: a woken local record=local/` 加 65 個字元

#### Scenario: 沒有戳就沒有 record
- **WHEN** 叫醒結果是 `state-exited`、`not-found`、`bad-name`、`peer-unavailable`、`lookup-incomplete` 或 `peer-port-out-of-range`（沒有戳任何人）
- **THEN** 沒有 `record=`；該行與現在一字不差

#### Scenario: 戳的傳輸失敗沒有 record
- **WHEN** 戳逾時、連線錯誤，或某一台的戳連線被拒、回應 HTTP 層讀不懂（回應沒有可用 body）
- **THEN** 沒有 `record=`；結果是 `unknown poke-timeout`、`unknown poke-error`、`not-woken peer-unavailable` 或 `unknown peer-bad-answer` 等，與現在一字不差

### Requirement: 同一個收件人戳了好幾台時取一個結果
同一個收件人在埠清單上有一台以上的結果時，MUST 照這個順序取一個：只要有一台 200 就是 `woken`（列出成功的那幾個 port，由小到大）；否則只要有一台 `unknown`，就是 `unknown`；都不是就是 `not-woken`。`unknown` 或 `not-woken` 有好幾台時，原因碼 MUST 取 port 由小到大的第一個。`record=` MUST 列出每一台有拿到合格 `poke_id` 的戳（含失敗的那幾台），依 port 由小到大。` queued` MUST 只在成功（200）的每一台都回報排隊時才加；只要有一台是當下送出，MUST NOT 加 ` queued`。

（契約 C-13。）

#### Scenario: 多台取一個結果
- **WHEN** 同一個收件人在兩台都可戳，一台 200、另一台的戳逾時；成功的那台沒有回 id（舊版 sidecar）
- **THEN** stderr 是 `wake: <agent> woken peer:<成功的 port>`（有一台 200 就是 `woken`，不寫 `unknown`）；逾時的那台沒有紀錄 id

#### Scenario: 一台當下送、一台排隊不印 queued
- **WHEN** 收件人在 5201 與 5202 都可戳；5201 回 200 `"poke_outcome": "sent"` 並附 `<A>`，5202 回 200 `"poke_outcome": "queued"` 並附 `<B>`
- **THEN** stderr 是 `wake: <agent> woken peer:5201,5202 record=peer:5201/<A>,peer:5202/<B>`；不印 ` queued`

#### Scenario: 多台都排隊才印 queued
- **WHEN** 同一個收件人在 5201 與 5202 都回 200 `"poke_outcome": "queued"`，兩台都有合格的 `poke_id`
- **THEN** stderr 是 `wake: <agent> woken peer:5201,5202 queued record=peer:5201/<A>,peer:5202/<B>`

#### Scenario: 失敗的那台也列紀錄 id
- **WHEN** 收件人在 5201 回 409 並附 `<A>`，在 5202 回 200 `"poke_outcome": "queued"` 並附 `<B>`
- **THEN** stderr 是 `wake: <agent> woken peer:5202 queued record=peer:5201/<A>,peer:5202/<B>`

### Requirement: 叫醒的原因碼清單
原因碼 MUST 只有這些（新增要改 `design.md` 或後續 change，並同步 cli 的常數與文件）：`not-woken` 是 `not-found`、`peer-unavailable`、`lookup-incomplete`、`peer-port-out-of-range`、`peer-bad-answer`、`bad-answer`、`bad-name`、`state-<state>`、`agent-not-running`、`awaiting-answer`、`http-<碼>`；`unknown` 是 `poke-timeout`、`poke-error`、`peer-bad-answer`、`internal-error`。跨機的碼 MUST 對應到「讀 sidecar-link 的心跳」、「讀 sidecar-link 的埠清單」、「每一個埠怎麼查」與「每一個埠怎麼戳」的結果：`not-found`＝清單上每一台都 404；`lookup-incomplete`＝至少一台查不到、而且沒有任何一台給出可讀的回答；`peer-unavailable`＝心跳或清單不可用（含扣掉本機埠後一個埠都不剩），或某一台的戳連線被拒；`peer-port-out-of-range`＝清單的某一行是整數但不在 1–65535（整份清單不用）；`peer-bad-answer`＝清單格式不對（同一份清單有多個壞行時，依檔案順序第一個不合格的行決定；非 UTF-8 一律這個碼）、某一台的查詢回應讀不懂，或某一台的戳回應 HTTP 層讀不懂。`unknown` MUST 只用於「可能已經戳到」的情況：看到它 MUST NOT 重送。

#### Scenario: 原因碼與常數一致
- **WHEN** 檢查 `src/aicomm/cli.py` 的原因碼常數
- **THEN** `not-woken` 與 `unknown` 兩組恰好是上面的清單（`state-<state>`、`http-<碼>` 以前綴表示），沒有多也沒有少

### Requirement: `send` 的結束碼與 `--require-wake`
`send` 的結束碼 MUST 不因叫醒失敗而改變（仍為 0）。選用旗標 `--require-wake` 給了時：只要有任何一位是 `not-woken` 或 `unknown`，MUST 以 **4** 結束（訊息已送達，不要重送）；全部叫醒（`woken`，**含 `woken … queued`**），或沒有人要叫醒（廣播、只寄給自己），MUST 以 0 結束。**本機直送已發布後 MUST 一律 0**，即使 poke 失敗或 `--require-wake` 給了（J-653-13：本機信不得重送，4 只會鼓勵重送）。`--require-wake` 與 `--no-wake` 同時給 MUST 是 exit 1，且 MUST 在寫進 Angareion 之前就拒絕（MUST NOT 送出訊息、MUST NOT 對任何 sidecar 發任何請求、MUST NOT 讀 sidecar-link 的心跳與埠清單）。

`docs/aicomm.md` 與 `skills/aicomm/SKILL.md` MUST 寫明「exit 0 只代表已送達；看 stderr 的 `wake:` 行；exit 4 不要重送」，本機直送已發布後叫醒失敗仍 exit 0，`woken … queued` 的意思是對方忙（排隊）、不要重送，`record=` 的意思與兩條查法（本機 `GET /pokes/<id>`，跨機同一個路由 `curl -s 127.0.0.1:<port>/pokes/<id>`），以及「回報一律帶 `--to`」。原因碼的清單 MUST 與 cli 的常數一致，`queued` MUST NOT 列為原因碼。`--require-wake` 的 argparse 說明 MUST 寫明本機發布後一律 0、遠端路徑才是 4。

#### Scenario: `--require-wake` 全部叫醒
- **WHEN** `send --require-wake`，所有收件人都是 `woken`
- **THEN** exit 0

#### Scenario: `--require-wake` 有人沒叫醒
- **WHEN** `send --require-wake`，有一位是 `not-woken` 或 `unknown`
- **THEN** exit 4；訊息已寫進 Angareion（stdout 第一行仍是訊息 id）；不要重送

#### Scenario: `--require-wake` 沒有人要叫醒
- **WHEN** `send --require-wake` 是廣播，或只寄給自己
- **THEN** exit 0

#### Scenario: `--require-wake` 與 `--no-wake` 互斥
- **WHEN** 同時給 `--require-wake` 與 `--no-wake`
- **THEN** exit 1，而且是在寫進 Angareion 之前就拒絕：沒有呼叫 `angareion send`，也沒有對任何 sidecar 發任何請求，也沒有讀 sidecar-link 的心跳與埠清單

#### Scenario: 不加旗標時結束碼不變
- **WHEN** 沒帶 `--require-wake`，叫醒失敗或結果未知
- **THEN** exit 0

#### Scenario: 文件與常數一致
- **WHEN** 檢查 `docs/aicomm.md` 與 `skills/aicomm/SKILL.md`
- **THEN** 兩者都寫明「exit 0 只代表已送達、看 stderr 的 `wake:` 行、exit 4 不要重送」，且列出的原因碼與 `src/aicomm/cli.py` 的常數一致

#### Scenario: 本機已發布後要求叫醒失敗
- **WHEN** 本機直送已發布，poke 回 409（或逾時），而且給了 `--require-wake`
- **THEN** exit 0（不是 4）；stderr 有那一行 `wake:`；MUST NOT 重送、MUST NOT 走 Angareion

#### Scenario: 排隊算叫醒
- **WHEN** `send --require-wake`，所有收件人都是 `woken … queued`
- **THEN** exit 0（排隊不需要重送）

#### Scenario: 文件寫明排隊與紀錄 id 的用法
- **WHEN** 檢查 `docs/aicomm.md` 與 `skills/aicomm/SKILL.md`
- **THEN** 兩者都含 `woken local queued`、`record=`、「回報一律帶 `--to`」、`GET /pokes/`（本機與跨機兩條查法），以及「`queued` 不要重送」；`queued` 沒有被列為原因碼

### Requirement: 跨機叫醒直連本機的 sidecar-link 埠
本機查不到人時，skill MUST 依「讀 sidecar-link 的心跳」與「讀 sidecar-link 的埠清單」讀出埠清單，並對清單裡**每一個**埠 P（跳過與本機 sidecar 同一個埠）直接以 `GET http://127.0.0.1:P/agents/<id>` 查、以 `POST http://127.0.0.1:P/agents/<id>/poke` 戳；MUST NOT 呼叫 `pool-peer` 或任何其他外部指令，MUST NOT 連任何非 loopback 位址。`<id>` MUST 先做 URL quote。aicomm 對每一台 sidecar MUST 只打兩個路由：`GET /agents/<id>` 與 `POST /agents/<id>/poke`。同一個 id 在好幾台上時 MUST 全部戳（與舊版 `pool-peer find` 都列出的語意相同），結果合併成一行（見「同一個收件人戳了好幾台時取一個結果」）。

（契約 C-16。）

#### Scenario: 只打兩個路由
- **WHEN** 本機回 404，跨機在兩台找到並戳了
- **THEN** 對那兩台都只有 `GET /agents/<id>` 與 `POST /agents/<id>/poke`，沒有任何第三種請求；poke 的 body 只有 `text`、`interrupt`、`via`（`aicomm-peer`）與選用的 `ref`；`text` 不含寄件者、訊息 id 或內文

#### Scenario: 找到一台並戳成功
- **WHEN** 本機回 404，埠清單有一個埠 5201，那一台的 `GET` 回 200 `idle`、戳回 200
- **THEN** stderr 是 `wake: <agent> woken peer:5201`；對 `127.0.0.1:5201` 有 `GET /agents/<quoted-id>` 與 `POST /agents/<quoted-id>/poke` 各一次；exit 0

#### Scenario: 同一個 id 在兩台
- **WHEN** 本機回 404，埠清單的兩台都回 200 `idle`
- **THEN** 兩台都戳；stderr 是 `wake: <agent> woken peer:<兩個埠，由小到大>`

### Requirement: 讀 sidecar-link 的心跳
跨機叫醒用的目錄 MUST 是 `~/.mylinuxpool/sidecar-link`（或 `AICOMM_SIDECAR_LINK` 指定的目錄，只給測試與手動用）；`Path.home()` 丟 `RuntimeError`／`OSError`、或 `AICOMM_SIDECAR_LINK` 是空字串／非絕對路徑時，MUST 當成沒有目錄（查不了）。skill MUST 先讀 `heartbeat`：讀不到、mtime 與現在的差超過 90 秒（絕對值；mtime 遠在未來也算不新鮮）MUST 視為「查不了」（見「查不了」的結果）；pid 的驗證見「心跳的 pid 驗證」。

（契約 C-1、C-2、C-9。）

#### Scenario: 沒有心跳
- **WHEN** 本機回 404，目錄裡沒有 `heartbeat`
- **THEN** stderr 是 `wake: <agent> not-woken peer-unavailable`；exit 0；沒有任何對別的 sidecar 的請求

#### Scenario: 心跳不新鮮
- **WHEN** 本機回 404，`heartbeat` 的 mtime 是 91 秒前，或 mtime 遠在未來（例如 300 秒後）
- **THEN** stderr 是 `wake: <agent> not-woken peer-unavailable`；沒有任何對別的 sidecar 的請求

#### Scenario: 取家目錄失敗
- **WHEN** 沒有設 `AICOMM_SIDECAR_LINK`，而 `Path.home()` 丟 `RuntimeError`／`OSError`
- **THEN** 當成沒有目錄：stderr 是 `wake: <agent> not-woken peer-unavailable`；exit 0

#### Scenario: 心跳剛好在新鮮窗內
- **WHEN** 本機回 404，`heartbeat` 的 mtime 是 89 秒前、內容是活著的 pid，`ports` 有一個可用的埠
- **THEN** 照那個埠查；不是 `peer-unavailable`

### Requirement: 心跳的 pid 驗證
`heartbeat` 的內容 MUST 去掉頭尾空白後符合 `^[1-9][0-9]*$` 且不大於 2147483647；否則 MUST 當成不新鮮（查不了）。pid 超過 2147483647 時 `os.kill` 會丟 `OverflowError`（不是 `OSError`），MUST 在呼叫前擋掉。`os.kill(pid, 0)`：`ProcessLookupError` 或其他 `OSError` MUST 算不在；`PermissionError` MUST 算活著。MUST NOT 把 0 或負數交給 `os.kill`。

（契約 C-3、C-4。）

#### Scenario: 心跳的 pid 已經不在
- **WHEN** 本機回 404，`heartbeat` 的 mtime 是 5 秒前，但檔內 pid 已經不在（`ProcessLookupError`）
- **THEN** stderr 是 `wake: <agent> not-woken peer-unavailable`；沒有任何對別的 sidecar 的請求

#### Scenario: 心跳的 pid 讀不懂或太大
- **WHEN** 本機回 404，`heartbeat` 的內容是 `0`、`-1`、`12 34`、空字串，或 `2147483648`（合樣式但 `os.kill` 收不下）
- **THEN** 當成不新鮮：stderr 是 `wake: <agent> not-woken peer-unavailable`；`os.kill` MUST NOT 被呼叫（不會變成 `unknown internal-error`）；沒有任何對別的 sidecar 的請求

### Requirement: 讀 sidecar-link 的埠清單
心跳新鮮時 skill MUST 讀同一個目錄的 `ports`：每行一個十進位埠；重複的埠 MUST 只留第一次出現的那一筆，處理時由小到大。讀不到、或扣掉本機埠後沒有任何可用的埠 MUST 視為「查不了」（見「查不了」的結果）；不是 UTF-8、有空行（只允許最後一個換行造成的一個空字串）、或某一行不是 `^[0-9]{1,5}$` MUST 是 `not-woken peer-bad-answer`；某一行是整數但不在 1–65535 MUST 是 `not-woken peer-port-out-of-range`。清單含本機 sidecar 的埠時 MUST 跳過它；錯誤怎麼定案見「清單的錯誤是整份的」。

（契約 C-5～C-7。）

#### Scenario: 沒有埠清單或清單是空的
- **WHEN** 本機回 404，心跳新鮮，但目錄裡沒有 `ports`，或 `ports` 是空的
- **THEN** stderr 是 `wake: <agent> not-woken peer-unavailable`（MAS-2：查不了，不改走別的路徑）

#### Scenario: 清單格式不對
- **WHEN** `ports` 不是 UTF-8、中間有空行、或某一行不是十進位（例如 `52x1`）
- **THEN** stderr 是 `wake: <agent> not-woken peer-bad-answer`；不戳任何人

#### Scenario: 清單的埠超出範圍
- **WHEN** `ports` 有一行是 `0` 或 `70000`
- **THEN** stderr 是 `wake: <agent> not-woken peer-port-out-of-range`；不戳任何人

#### Scenario: 同一個埠出現兩次
- **WHEN** `ports` 有兩行同一個埠
- **THEN** 只查、只戳那個埠一次；不重複

#### Scenario: 本機的埠在清單裡
- **WHEN** `ports` 含著本機 sidecar 的埠（預設 8471，或 `AICOMM_SIDECAR` 的埠）
- **THEN** 跳過那個埠；不會對同一個 sidecar 查第二次或戳第二次

### Requirement: 清單的錯誤是整份的
只要有一行不合格，這台機器上所有的跨機收件人 MUST 拿到同一個原因碼，MUST NOT 跳過壞行改用剩下的行（與舊版逐台的 `peer-port-out-of-range` 不同）。有好幾個不合格的行時，原因碼 MUST 依檔案順序由第一個不合格的行決定；不是 UTF-8 時整檔解不開，MUST 一律是 `peer-bad-answer`。本機的埠 MUST 這樣算：`urllib.parse.urlsplit(sidecar_base(...)).port`；沒有埠 MUST 用 80；只比埠號，不比主機。扣掉本機埠後一個埠都不剩 MUST 是 `not-woken peer-unavailable`（與空檔相同），MUST NOT 回 `not-found`。

（契約 C-8。）

#### Scenario: 有一行壞就整份不用
- **WHEN** `ports` 是 `5201`、`52x1`，而 5201 上的 sidecar 其實有這個 id
- **THEN** 不查也不戳 5201；stderr 是 `wake: <agent> not-woken peer-bad-answer`（整份清單不用，不是只跳過壞行）

#### Scenario: 好幾個壞行時依檔案順序取第一個
- **WHEN** `ports` 依序是 `0`、`52x1`（或反過來：`52x1`、`0`）
- **THEN** 分別是 `wake: <agent> not-woken peer-port-out-of-range`、`wake: <agent> not-woken peer-bad-answer`（第一個不合格的行決定，與後面還有哪些壞行無關）

#### Scenario: 扣掉本機埠後沒有埠
- **WHEN** 本機回 404，心跳新鮮，`ports` 只有本機 sidecar 的那個埠（例如只有 8471）
- **THEN** stderr 是 `wake: <agent> not-woken peer-unavailable`（查不了：一台都沒查，MUST NOT 說成 `not-found`）；沒有任何對別的 sidecar 的請求

### Requirement: 「查不了」的結果
「查不了」＝心跳或埠清單不可用。MUST 是 `not-woken peer-unavailable`（MAS-2；與舊版 `pool-peer` rc 2 同一個語意），且 MUST NOT 改走別的路徑（MUST NOT 退回 `pool-peer`、MUST NOT 讀別的檔、MUST NOT 試非 loopback 位址）。skill MUST NOT 快取 `heartbeat` 與 `ports`：每一位收件人的後援都重新讀。

（契約 C-15。）

#### Scenario: 查不了不改走別的路徑
- **WHEN** 本機回 404，心跳或埠清單不可用，而 PATH 上（或 `AICOMM_POOL_PEER`）有一個可用的 `pool-peer`
- **THEN** 仍然是 `wake: <agent> not-woken peer-unavailable`；那一個 `pool-peer` MUST NOT 被執行

#### Scenario: 不快取
- **WHEN** 一次 `send` 有兩個收件人都要走跨機後援，兩次之間 `ports` 的內容變了
- **THEN** 第二位收件人用新的清單（每一位都重新讀，沒有快取）

### Requirement: 每一個埠怎麼查
對清單裡每一個埠 P（跳過本機的埠），MUST 以 `GET http://127.0.0.1:P/agents/<id>` 查（`<id>` 先 URL quote），結果 MUST 分成四類：404＝這台確定沒有；200 且 body 是 JSON 物件、`state` 是字串＝這台有回答；200 但 body／`state` 讀不懂＝讀不懂；連不上、逾時、HTTP 層讀不懂、200／404 以外的狀態碼、或查詢預算用完＝查不到。404 與查不到的埠 MUST NOT 列入結果清單（與舊版只列找到的機器相同）；所有埠都 404 MUST 是 `not-woken not-found`；不是所有埠都 404（至少一台查不到）且沒有任何一台給出回答（全部是 404 或查不到），MUST 是 `not-woken lookup-incomplete`。

查詢的總預算與每個請求的上限見「跨機叫醒的時間預算」；預算 MUST 用單調時鐘計（`time.monotonic()`），心跳的 age MUST 用 `time.time() - st_mtime`。

（契約 C-10、C-14。）

#### Scenario: 全部 404
- **WHEN** 清單的每一個埠都回 404
- **THEN** 不戳任何人；stderr 是 `wake: <agent> not-woken not-found`

#### Scenario: 部分查不到
- **WHEN** 清單有兩個埠，一個回 404、一個連不上
- **THEN** 不戳任何人；stderr 是 `wake: <agent> not-woken lookup-incomplete`（不知道那一台在不在）

#### Scenario: 別台的查詢回應讀不懂
- **WHEN** 清單有一個埠回 200，但 body 不是 JSON 物件或 `state` 不是字串
- **THEN** 不戳那一台，stderr 是 `wake: <agent> not-woken peer-bad-answer`

#### Scenario: 別台的 200 body 太深讀不懂
- **WHEN** 清單有一個埠回 200，body 是超過解析上限的巢狀 JSON（`json.loads` 丟 `RecursionError`）
- **THEN** 不戳那一台，stderr 是 `wake: <agent> not-woken peer-bad-answer`（與本機的 `bad-answer` 分開：這是跨機這台讀不懂；不會變成 `unknown` 或讓 `send` 失敗）

### Requirement: 每一個埠怎麼戳
對「有回答」的每一台：`state` 是 `idle`／`running` MUST 戳（`POST http://127.0.0.1:P/agents/<id>/poke`，body 與本機同一個組法、`via` 是 `"aicomm-peer"`）；其他值 MUST NOT 戳，結果是 `not-woken state-<state>`；`state` 不是一個 token（`[A-Za-z0-9_-]+`）MUST NOT 戳，結果是 `not-woken peer-bad-answer`。「讀不懂」的那一台 MUST NOT 戳，結果是 `not-woken peer-bad-answer`。能戳的每一台 MUST 都戳（MAS-3）；每一台的 `interrupt` MUST 各自判斷（只有那一台是 `running` 且呼叫端帶 `--interrupt` 才是 true）；`via`／`ref` 每一台都相同。

（契約 C-12。）

#### Scenario: 只有一台有這個 id
- **WHEN** 清單有三個埠，兩個回 404、一個回 200 `idle`
- **THEN** 只戳那一台；stderr 是 `wake: <agent> woken peer:<那一個埠>`

#### Scenario: 別台回的 state 不是一個 token
- **WHEN** 清單有一個埠回 200、`state` 是 `"idle\nwake: x woken local"`
- **THEN** 不戳那一台，stderr 只有一行 `wake: <agent> not-woken peer-bad-answer`

#### Scenario: 多台都可戳
- **WHEN** 清單有兩台都是 `idle`，一台戳回 200、另一台回 500
- **THEN** 兩台都戳；stderr 是 `wake: <agent> woken peer:<成功的那個 port>`（只列成功的 port）

#### Scenario: 多台時只要有一台被打斷就加 interrupt
- **WHEN** 本機回 404，清單有兩台：5201 是 `running`、5202 是 `idle`，給了 `--interrupt`，兩台的戳都回 200
- **THEN** 5201 的 body 是 `{"text": <固定短句>, "interrupt": true, "via": "aicomm-peer", "ref": "<訊息 id>"}`，5202 的是 `{"text": <固定短句>, "interrupt": false, "via": "aicomm-peer", "ref": "<訊息 id>"}`（兩台的 `via`、`ref` 相同）；stderr 是 `wake: <agent> woken peer:5201,5202 interrupt`

#### Scenario: 被打斷的那台沒成功就不加 interrupt
- **WHEN** 同上，但 5201 的戳回 500、5202 回 200
- **THEN** stderr 是 `wake: <agent> woken peer:5202`（沒有 ` interrupt`）

### Requirement: 跨機查詢與戳的連線結果
跨機查詢（`GET /agents/<id>`）沒有可用回答時：連不上、逾時、HTTP 層讀不懂（`http.client.HTTPException`）、200／404 以外的狀態碼，MUST 都算那一台「查不到」（見「每一個埠怎麼查」），MUST NOT 說成 `unknown`（還沒戳任何人）。跨機戳（`POST /agents/<id>/poke`）沒有拿到 HTTP 回應時：逾時 MUST 是 `unknown poke-timeout`；連線被拒（`ConnectionRefusedError`，含包在 `urllib.error.URLError` 裡的）MUST 是 `not-woken peer-unavailable`（確定沒送出去）；其他連線錯誤（被重置等）MUST 是 `unknown poke-error`；HTTP 層讀不懂 MUST 是 `unknown peer-bad-answer`（那一台回了東西，可能已經戳到）。每一種都 MUST NOT 重送、MUST NOT 改查別台。

（契約 C-11。）

#### Scenario: 某一台連不上
- **WHEN** 本機回 404，清單有一個埠沒有人監聽
- **THEN** 那一台算「查不到」；若沒有其他台給出回答，stderr 是 `wake: <agent> not-woken lookup-incomplete`

#### Scenario: 某一台戳的連線被拒
- **WHEN** 查詢回 200 `idle`，戳的時候連線被拒
- **THEN** stderr 是 `wake: <agent> not-woken peer-unavailable`；戳只有一次，沒有重送

#### Scenario: 某一台戳的連線被重置
- **WHEN** 查詢回 200 `idle`，戳的時候連線被重置
- **THEN** stderr 是 `wake: <agent> unknown poke-error`；戳只有一次，沒有重送

#### Scenario: 某一台戳逾時
- **WHEN** 查詢回 200 `idle`，戳超過 5 秒沒有回應
- **THEN** stderr 是 `wake: <agent> unknown poke-timeout`；戳只有一次，沒有重送

#### Scenario: 某一台戳的回應讀不懂
- **WHEN** 查詢回 200 `idle`，戳的時候 HTTP 層讀不懂（例如狀態行壞掉）
- **THEN** stderr 是 `wake: <agent> unknown peer-bad-answer`（那一台回了東西，可能已經戳到）；沒有重送
