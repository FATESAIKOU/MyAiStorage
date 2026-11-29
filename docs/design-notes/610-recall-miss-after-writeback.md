# #610：剛寫回的 session 被同一台的同步拿掉或換成舊版

- 單：#610（d）。設計由架構師寫（作者模式：架構師不審自己的設計，要由非作者照文末的架構清單審過才算核准）。
- 依據的程式現況：main `eb67cc1`。引用寫符號名，不寫行號。
- 版本：**v1**（2026-11-29）。狀態：**設計中，待非作者審查、待 PM 裁定 J-1…J-3**。
- 輸入：#610 的調查留言、調查報告三輪中的前兩輪（第三輪在寫這份時還沒有內容）、PM 的實機探針紀錄、未 commit 的重現測試 `tests/unit/test_recall_miss_610.py`（E1–E4）。
- 寫法：只寫讀碼能支持的敘述；是推論的標「推論」，沒驗的標「沒驗到」。我沒有跑任何測試，E3 紅、E1／E2 綠是調查報告的結果；E4 的結果我沒有看到。

## 1. 現況與原因判定

### 1.1 寫回之後本機有什麼

`_save` → `store.stage`（寫進 outbox）→ `store.remember`（把 `session.md` 與 raw 複製進 mirror、`index_file` 寫索引列）→ 交給上傳者。所以寫回一返回，本機的 mirror 與索引就是新版（`remember` 的索引寫入失敗時例外：留 `pending-index/<ulid>` 標記，由 `index_pending` 補）。上傳者 `upload_batch` 先送段、再送 `session.md`，用一次列表確認 md5 之後才讓這一筆離開 outbox（中間會先改名成 `.done-<ulid>`；`waiting_ulids` 把兩種都算「還沒確認上 Drive」）。

### 1.2 同步怎麼動到這一列

`store.sync` 的順序是：`Index(paths)` → `index_pending` →（節流未到期就回傳）→ `kick_uploader` → `drive.list_sessions()` → `known = index.known()` → 逐一分類 → 下載 → changed 迴圈 → 缺失確認 → `_index_outbox` → 寫 `unfinished.json` 與 `last-sync`。

對一個「本機是新版 v2、Drive 列表上是別的 md5」的 ulid，changed 迴圈會：

1. mirror 的 `session.md` md5 不等於列表的 md5 → `drive.download` 直接覆蓋 mirror 的 `session.md`（拿到的是 Drive **下載當下**的內容，不一定是列表那一刻的）。
2. 用下載到的 header 的 raw 對**列表那一刻**的檔案清單算 `raw_state`。
3. `False` → 說「還沒寫完…」、`index.drop`、刪 mirror 的 `session.md`、記一筆 unfinished。否則 `index.put(ulid, 列表的 md5, 下載到的 header, body)`。

本機較新的版本只靠最後的 `_index_outbox`（把仍在 outbox 與 `.done-` 的版本 `remember` 回來）補救。這一筆若在 changed 迴圈與 `_index_outbox` 之間確認上傳、離開了 outbox，就沒有人補。

### 1.3 兩條機制的判定

| 機制 | 判定 | 依據 |
|---|---|---|
| M1　changed 迴圈 `raw_state(...) is False` → `index.drop`＋刪 mirror 的 `session.md` | **成立（讀碼）；重現測試 E4 的結果沒驗到** | 讀碼得出的一條時序：v1 已在 Drive（例如先前的定期存回）、v2 在 outbox 上傳中；同步的列表是 v2 送完之前的（`session.md` 是 v1 的 md5、沒有 v2 的新段）；下載時 v2 已送完，拿到 v2 的 header；v2 的段不在那份舊列表裡 → `False` → 丟列；同時 v2 已離開 outbox，`_index_outbox` 不補。下一次完整同步列表是 v2、索引沒有這一列 → 重新下載、放回。與 PM 探針（用 id 找不到、`--strict` 之後又出現）與 stderr 的「還沒寫完」那一行相符。**推論**：PM 那一次走的是這條時序；沒有逐步重播。 |
| M2　changed 迴圈下載到 Drive 上的舊版 `session.md`，`index.put` 蓋掉新列 | **成立（E3 紅，調查報告）** | 列表與下載都看到 v1，v2 在下載之後、`_index_outbox` 之前離開 outbox。列內容與 mirror 都變成 v1，直到下一次完整同步。tag 查找查不到，或接到舊的一段。 |
| M3（同類的第二個丟列位置）　分類迴圈裡「同一份未完成紀錄」的捷徑：`seen` 的 `session_md5` 與 raw 指紋都與列表相同 → 不下載，直接 `index.drop`＋刪 mirror 的 `session.md` | **讀碼成立，沒有測試** | 條件：這個 ulid 先前被記成 unfinished（別台寫到一半，或 M1 留下的紀錄），之後本機寫回新版、列表仍是記錄時的樣子。同樣只靠 `_index_outbox` 補。 |

沒有找到這三處以外、會在同步裡丟掉或覆蓋本機列的路徑：`_confirm_missing`（#600）只寫 `cloud_missing` 標記；列表裡沒有這個 ulid 時不進 changed（E1／E2 綠，調查報告）；`forget_local` 的呼叫端是刪除與 `pull --not-exist-delete`，不是同步。`mirror_one`（`pull`）有同樣的丟列，但 `_pull_agora` 在它之前先擋了 `outbox/<ulid>` 存在的情況；它只看 `outbox/<ulid>`、不看 `.done-<ulid>`，這個窄窗見 R-3，不在這張單。

三處的共同原因：**同步把「列表那一刻的 Drive」套到本機時，沒有先問這一列是不是本機自己剛寫、Drive 還沒被確認收到的版本**；補救放在套用之後，而且只認「此刻還在 outbox」。

#610 開單時的三個假設：(a) 寫回還沒傳完——是條件之一，但不是原因本身；(b) 本機索引還沒有那一列——不成立（探針 +1 秒查得到）；(c) 節流拿到舊索引——不成立（節流回傳的就是本機索引，新列在裡面）。

## 2. 設計

### 2.1 模組切割

只動 `store.py` 的 `sync`，加一個模組內的私有判斷函式；`cli.py` 的 `cmd_search` 加一行訊息（2.5，等 J-1）。沒有新模組、沒有新的狀態檔、沒有新的設定。

- `sync` 負責：在列表**之前**記下「本機當時的樣子」，並在每一次要丟列、蓋列、刪 mirror 檔之前問一次 `_local_ahead`。
- `_local_ahead` 只回答「這個 ulid 現在該不該讓同步動手」，不下載、不寫任何東西。
- 不做的事：不改 `remember`／`stage`／`upload_batch`／`_index_outbox` 的行為；不改 `raw_state` 與 G3 的判斷；不讓 `sync` 知道 `role:` 這類 tag 的意思。

### 2.2 怎麼判「本機較新」

不比時間（header 的 `updated_at` 來自各台的時鐘），也不新增帳本。用已有的兩個事實：

- **G（guard）**：`waiting_ulids(paths)`，在 `drive.list_sessions()` **之前**讀一次。裡面的 ulid 是「列表開始時，本機有一版還沒被確認上 Drive」。這一輪同步對它們完全不動手——不管它在這一輪中途有沒有離開 outbox。這就是 M1／M2／M3 缺的那一塊：現在的補救只認「結束時還在 outbox」，改成認「開始時在」。
- **B（before）**：`index.known()`（`{ulid: md5}`），同樣在列表之前讀（現在是列表之後才讀）。分類迴圈用 B 比列表的 md5；套用之前再看一次索引列現在的 md5，和 B 不同就表示這一輪期間有別的行程寫了這一列（列表之後才發生的寫回、另一個同步），這一輪不動它。

```python
def _local_ahead(paths: Paths, index: Index, ulid: str,
                 guard: set[str], before: dict[str, str]) -> bool:
    """True：這一輪同步不得丟掉、覆蓋這個 ulid 的索引列，也不得刪它在 mirror 的 session.md。"""
```

回 `True` 的條件（任一）：`ulid in guard`；`ulid in waiting_ulids(paths)`（現在）；`index.row(ulid)` 的 md5（沒有列當成 `None`）不等於 `before.get(ulid)`。只讀；`sqlite3.Error`／`OSError` 不在這裡接，照 `sync` 現在的做法往上。

`sync` 裡的用法：

1. `index_pending` 與節流判斷之後、`drive.list_sessions()` 之前：`guard = waiting_ulids(paths)`、`before = index.known()`。
2. 分類迴圈：`u in guard` → 跳過（不進 `changed`、不走未完成捷徑；它原有的 unfinished 紀錄原樣帶到 `still_unfinished`）。其餘用 `before` 比。未完成捷徑在 `index.drop` 之前問 `_local_ahead`，`True` 就跳過並帶著原紀錄。
3. changed 迴圈：下載與解析之後、`index.drop`／`index.put`／`local.unlink` 之前問 `_local_ahead`；`True` → 這一筆不丟、不蓋、不記新的 unfinished（原有紀錄原樣帶著），並照 2.3 處理 mirror。
4. 缺失確認的候選多排除 `guard`（現在只排除列表之後讀的 `staged`）：開始時還在上傳的，不因為列表沒有它就被問。
5. `_index_outbox`、`_write_unfinished`、`last-sync` 的順序與行為不變。

被跳過的 ulid 不是永遠不同步：它離開 outbox 之後的下一次完整同步，照原本的規則比 md5（別台之後寫了更新的版本，也是那時候收下）。代價是這類 ulid 最多晚一輪收到 Drive 的變化。

`waiting_ulids` 每問一次會列一次 outbox 目錄。**沒驗到**成本；outbox 通常只有幾筆，而 changed 在冷快取時可以上千。實作可以只在 `ulid` 不在 `guard` 時才做第二、三項，但每一筆的第二項都必須是當下讀的，不能用快取。

### 2.3 mirror 的 `session.md`

`guard` 裡的 ulid 不進 `changed`，所以不會被下載覆蓋。剩下的是「列表之後才寫回」的那種：下載可能已經把 mirror 的 `session.md` 換成 Drive 的內容，而索引列是本機的新版。規則：

- `_local_ahead` 為 `True` 而且 ulid 現在在 `waiting_ulids` 裡 → 不處理，`_index_outbox` 會用 outbox 的版本把 mirror 寫回來（既有行為）。
- 否則，若 mirror 的 `session.md` 的 md5 不等於索引列的 md5 → 刪掉 mirror 的這個檔（不留一份和索引不同版的）。下一次完整同步因為 mirror 沒有這個檔，會把它放進 `changed` 重新下載（分類迴圈既有的條件）。

實作若改成「單檔下載先落在同目錄的暫存名，通過 `_local_ahead` 才換入」，可以讓第二種情況不發生；這是實作的選擇，契約只看結果（C-5）。批次下載的大量路徑本來就經 `download-staging` 再複製進 mirror（D-21），不必動。

**沒有消除的**：`_local_ahead` 回答之後到 `index.put`／`drop` 之間，別的行程仍可能寫回（兩個本機操作之間，沒有鎖）。要消除得在 `remember` 與 `sync` 之間加一把跨行程的鎖，這張 d 不做（R-1）。

### 2.4 與 G3、#600、#602 的相容

- **G3（未寫完的 session 不進離線重建）**：G3 管的是「從 Drive 下載到、raw 還沒齊的 `session.md`」。被保護的 ulid，mirror 裡的是 `remember` 放的整份（`session.md` 加 raw），不是半份；而且這一輪不替它下載 Drive 的版本（guard），或下載了但不同版就刪掉（2.3）。不在 `guard`、也沒被本機改過的 ulid，丟列與刪檔照舊（C-6）。
- **#600／D-41**：`_confirm_missing`、標記、游標、鎖都不動；只是候選少了 `guard`。`guard` 裡的 ulid 原本多半也在 `staged` 裡，差別只在這一輪中途離開 outbox 的那幾筆：不問、不標，下一輪照常。
- **#602／D-42**：`seen_current` 不動，仍是唯讀。它本來就在「在 outbox／有 pending-index／mirror 與索引 md5 不同」時不下結論而退回 `_sync_for`；退回後走的 `sync` 有了這份保護。這次修改不新增 `seen_current` 會收下的情況。
- **節流、離線**：不變。節流未到期時 `sync` 在讀 `guard` 之前就回傳。

### 2.5 PMO 的最低要求在 agora 這一側做什麼

要求：「查不到時若該 id 剛關閉不久就等或明確警告，不要靜默當新對話」。

判定：

1. **「剛關閉不久」agora 不知道**。`role:<id>` 對 agora 只是一個 tag；哪個身分何時關閉、它的寫回有沒有開始，是 sidecar 的事。所以「等」與「依關閉時刻警告」不在 agora 做（第 3 節）。agora 也不加「多等 N 秒」。
2. **agora 自己造成的「有了又不見」由 2.2／2.3 修掉**。修掉之後，同一台上寫回成功返回的那一列，之後的 `search`（節流、`--no-sync`、完整同步後）都看得到新版，直到別的指令刪它或別台真的改了它。
3. **agora 自己知道「索引不齊」的只剩一種**：`index_pending` 跑完還有 `pending-index/<ulid>` 標記（寫回時索引寫不進去、這次也沒補進去）。這時 `search` 的結果可能少列，現在只有 `index_pending` 的逐筆警告。`cmd_search` 在印結果之前多說固定的一行（stderr）：

   ```
   [agora] 索引未齊：<N> 筆寫回還沒進索引，這次的結果可能缺列
   ```

   `--no-sync` 也要說（它不跑 `index_pending`，一樣數標記）。stdout 與 `--json` 的形狀不變。**結束碼**是行為，交 PM 裁定（J-1）；我的建議是預設維持 0、只加這一行，理由：現有呼叫端把非 0 當失敗，sidecar 的 open 會因此開不起來，比警告重；呼叫端要分辨就認這一行的固定前綴 `[agora] 索引未齊：`。

   數標記用一個唯讀的 `store.pending_index_count(paths) -> int`（只數檔名是 ULID 的標記；目錄不在回 0）。

## 3. 給 MyLinuxPool 的請求（經 PMO 轉；不設計對方的程式）

1. **關閉與重開的先後**：同一個 id 的召回查找，請排在 sidecar 自己替這個 id 做的寫回（`agora` 寫回指令）**返回之後**。寫回返回之前本機索引還沒有那一列，agora 沒有東西可查，也沒辦法知道「有一筆正要來」。等寫回要有上限，逾時要有訊息。
2. **查不到時的處理**：sidecar 若知道這個 id 剛關閉（或剛替它寫回過），而查找回 0 列，請明確警告或拒絕，不要靜默當新對話；agora 這一側修好之後，這種情況表示有別的問題。
3. **認 agora 的訊息**：查找的 stderr 出現 `[agora] 索引未齊：` 時，結果可能缺列，請不要當成「真的沒有」。（若 PM 對 J-1 裁定成非 0 結束碼，這一條改成認結束碼。）
4. **「選到更早的一段」**：M2 能解釋（列內容被換成舊版）。**沒驗到**是否還有另一個來源：`Index.search` 的預設排序是對話建立時間，不是寫回時間。修好之後若還看到，請附上查找用的指令列與結果。

## 4. SOLID 與該層級的檢查

| 項目 | 結果 |
|---|---|
| S | 符合。`_local_ahead` 只判斷；`sync` 仍是唯一把列表套到本機的地方；`cmd_search` 只多數一個數、說一行。 |
| O | 符合。`remember`／上傳者／`_index_outbox`／`raw_state` 不改；新的寫回路徑只要照舊經 `stage`（進 outbox）就自動受保護。 |
| L | 不適用（沒有型別階層）。 |
| I | 符合。`sync` 的簽名不變；新的公開函式只有 `pending_index_count`。 |
| D | 符合。`cli → store`，沒有新邊、沒有環。 |
| 一致性 | 與 `_pull_agora` 既有的「outbox 裡的比 Drive 新，不覆蓋」（S2-7）同一條規則，這次補到 `sync`；與「還在上傳的不是別台刪的」（`staged`）同一條規則，這次補上「開始時在」。 |

## 5. 被捨棄的方案

- **只在丟列／蓋列前看「此刻在不在 outbox」**：擋不住 M1／M2 的實際時序（套用時已離開 outbox）。
- **比 header 的 `updated_at`，舊的不蓋新的**：各台時鐘不同；別台合法的改動可能被擋住，沒有解除的時機。
- **本機寫入帳本（ulid → md5，等同步看到同一個 md5 才清）**：別台在我們上傳之後又寫了新版時，列表不會再出現帳本裡的 md5，這一列會一直被當成本機較新；要再加逾期規則，比 guard 複雜而且多一個狀態檔。
- **把 `_index_outbox` 搬到 changed 迴圈之前**：調查報告的提議之一。能擋 M2 的蓋列，但 mirror 仍會被下載覆蓋、M1 的丟列仍在之後發生。
- **agora 的 `search` 查不到就等或重試**：agora 不知道該等誰；也是單上寫明的拒絕條件。
- **`search` 預設改成非 0 結束碼**：見 2.5 與 J-1。

## 6. 給實作的介面契約

「保護中」指 `_local_ahead` 為 `True`。每條都以 `store.sync(paths)`（不節流、列表成功）為前提，除非另寫。

| # | 契約 |
|---|---|
| C-1 | ulid 在列表之前就在 `waiting_ulids` 裡，列表上它的 `session.md` md5 與索引不同、header 的 raw 在列表上不齊 → `sync` 之後索引列仍在，內容與 md5 是寫回的那一版；不論上傳在 `sync` 期間完成還是之後完成。 |
| C-2 | 同上的 ulid，列表與 Drive 上是較舊而完整的版本 → `sync` 之後索引列的 header 仍是寫回的那一版（不被舊版蓋掉），即使上傳在下載之後、`_index_outbox` 之前完成。 |
| C-3 | ulid 有一筆 unfinished 紀錄而且與列表相符（未完成捷徑的條件），同時在列表之前就在 `waiting_ulids` 裡 → 不丟列、不刪 mirror 的 `session.md`；`unfinished.json` 裡它的紀錄不變。 |
| C-4 | ulid 在列表之前不在 `waiting_ulids`，但在列表之後、套用之前被寫回（索引列的 md5 與列表前讀到的不同，或此刻在 `waiting_ulids`）→ 不丟列、不蓋列。 |
| C-5 | 任何保護中的 ulid，`sync` 回傳時 mirror 的 `session.md` 要嘛 md5 等於索引列的 md5，要嘛不存在；不留一份不同版的。C-1…C-3 的情況下必須是前者（存在而且相等）。 |
| C-6 | 不在保護中的 ulid 行為不變：raw 不齊 → 丟列、刪 mirror 的 `session.md`、記 unfinished（G3、#119）；md5 不同而完整 → 下載並 `index.put`；與 unfinished 紀錄相符 → 不重複下載。既有測試不改就要過。 |
| C-7 | 保護中的 ulid 在它離開 outbox 之後的下一次完整同步，若列表的 md5 與索引不同，照 C-6 處理（保護不延續到下一輪）。 |
| C-8 | 列表之前就在 `waiting_ulids` 裡、列表上沒有的 ulid → 這一輪不做 directed look、不寫 `cloud_missing`，即使它在這一輪中途離開了 outbox。 |
| C-9 | `sync` 的簽名、節流與離線的回傳、`strict`／`strict_missing` 的例外、訊息的出口（`say`）不變；被保護的 ulid 不說「還沒寫完」。 |
| C-10 | `store.pending_index_count(paths)`：`<cache>/pending-index/` 不存在 → 0；否則回檔名是 ULID 的標記數；不寫任何東西。 |
| C-11 | `agora search`（預設、`--no-sync`、`--strict` 三種）在取得索引之後還有 N>0 個標記 → stderr 恰有一行 `[agora] 索引未齊：<N> 筆寫回還沒進索引，這次的結果可能缺列`；N=0 → 沒有這一行；stdout 不變。結束碼依 J-1。 |
| C-12 | 寫回成功返回之後，緊接著的 `agora search --filter tags~=<寫回帶的 tag>`（預設與 `--no-sync`）回到那一列，而且是寫回的那一版（重現測試的前四個案例，現在就綠，留作迴歸）。 |

## 7. 測試策略

層級：單元（`tests/unit/`），假 rclone（`tests/fakes/fake_rclone.py`）；時序用 monkeypatch 把 `store.Drive.list_sessions`／`store.Drive.download` 包起來、在裡面跑 `background.run` 或寫回，照 `test_recall_miss_610.py` 現有的寫法。不連真的 Drive。驗收門檻由 PM 定。

| 契約 | 測試 |
|---|---|
| C-1 | E4（`test_e4_listing_has_session_md_but_raw_incomplete_drops_row`，兩個參數）用 id 查 |
| C-2 | E3（`test_race_sync_downloads_old_drive_version_then_upload_finishes`）；E4 用 tag 查 |
| C-3 | 新：先放一筆與列表相符的 unfinished 紀錄，再寫回留在 outbox，上傳在 `list_sessions` 的包裝裡完成 |
| C-4 | 新：`sync` 開始時 outbox 是空的；列表讓這個 ulid 進 `changed`；在 `download` 的包裝裡做寫回（一個案例寫回後留在 outbox，一個寫回後上傳完成） |
| C-5 | 在 E3、E4、C-3、C-4 的測試末尾加斷言：mirror 的 `session.md` md5 與索引列相同（C-4 上傳完成的案例允許不存在） |
| C-6 | 既有的 sync／G3／#119／#364 測試原樣通過；E1／E2 留作負對照 |
| C-7 | 新：接在 E3 之後，把列表改成別台的新版（outbox 已空）再 `sync` 一次，列變成新版 |
| C-8 | 新：寫回一個 Drive 上沒有的新 session、上傳在 `list_sessions` 的包裝裡完成而包裝回傳的列表沒有它；斷言 `Drive.list_one` 沒有被問到這個 ulid、沒有標記 |
| C-9 | E4 加斷言：stderr 沒有這個 ulid 的「還沒寫完」 |
| C-10、C-11 | 新（`cmd_search`）：放一個標記並讓 `index_file` 丟 `sqlite3.OperationalError`；三種模式各一；N=0 的對照 |
| C-12 | 檔裡現有的前四個案例 |

重現測試檔目前沒有 commit，由實作者收進實作 PR；實作前 E3（與 E4，若它現在是紅的）應該是紅的，實作後轉綠。

## 8. PR 切分

- **PR-1**：`store.sync`＋`_local_ahead`（C-1…C-9、C-12）與測試檔。這一個就解決 #610 的現象。
- **PR-2**：`pending_index_count`＋`cmd_search` 的那一行（C-10、C-11），等 J-1。J-1 若很快裁定，可以併進 PR-1（單是 d）。

順序由 PM 定；PR-2 不依賴 PR-1。

## 9. 風險與未決

| # | 內容 | 誰決定 |
|---|---|---|
| R-1 | `_local_ahead` 回答之後到寫索引之間沒有鎖，別的行程這時寫回仍可能被蓋（推論：兩個本機操作之間，很短）。消除要加 `remember` 與 `sync` 之間的跨行程鎖。 | 架構師：這張不做；再出現就另開單 |
| R-2 | 上傳已確認、離開 outbox **之後**才開始的同步，若列表回的是舊內容（Drive 列表不一致），這份保護不涵蓋。沒有證據顯示發生過；**沒驗到**。 | 架構師：記錄，不做 |
| R-3 | `_pull_agora` 擋「還沒上傳」只看 `outbox/<ulid>`，不看 `.done-<ulid>`；`mirror_one` 在那個窄窗有同樣的丟列／蓋列。 | PM：要不要另開 d |
| R-4 | PM 探針那一次是不是 M1 的時序，沒有逐步重播（推論）。修好後請 PM 用同一個探針再跑一次當驗收。 | PM |
| J-1 | C-11 的結束碼：建議維持 0、只加 stderr 一行；另一個選項是標記未清時回非 0（呼叫端會當失敗）。 | PM |
| J-2 | 主 spec（`session-sync`）要不要加一條「同步不得丟掉或覆蓋本機尚未確認上傳的版本」。架構師不改 spec。 | PM |
| J-3 | 第 3 節的請求要不要、怎麼轉給 MyLinuxPool。 | PM／PMO |

另：**#611 與 #608 不建議併**。#608 是每個指令開頭的 `recover_pending`，#611 還多了 `search` 自己的同步與缺失確認，修法的形狀不同；照 #611 單上寫的，量完若只剩 `recover_pending` 再併。這張修好之後本機索引對本機的寫回是可信的，#611 可以把「召回查找不做完整同步」當成選項之一。

## 10. 架構清單（給非作者審查者）

1. 模組切割：只有 `store.sync`、`_local_ahead`、`pending_index_count`、`cmd_search` 的一行；沒有新模組、狀態檔、設定（2.1）。
2. 介面：`sync` 簽名不變；`_local_ahead` 只讀；`pending_index_count` 只讀（2.2、2.5）。
3. 依賴方向：`cli → store`，無新邊、無環。
4. SOLID 逐項見第 4 節。
5. 判「本機較新」只用 `waiting_ulids`（列表前與當下）與索引列的 md5（列表前與當下），不比時間、不加帳本（2.2、第 5 節）。
6. 相容：G3、#600、#602、節流／離線（2.4）。
7. 契約 C-1…C-12 每一條對到第 7 節的測試；沒有消除的時間窗寫在 2.3 與 R-1、R-2。
8. PMO 最低要求的分工：agora 修原因＋「索引未齊」一行；「剛關閉」的判斷與等待在 sidecar（2.5、第 3 節）。
9. 決策 D-43 與總圖已在同一個 commit 更新。
