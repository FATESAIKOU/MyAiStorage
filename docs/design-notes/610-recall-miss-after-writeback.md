# #610：剛寫回的 session 被同一台的同步拿掉或換成舊版

- 單：#610（d）。設計由架構師寫（作者模式：架構師不審自己的設計，要由非作者照文末的架構清單審過才算核准）。
- 依據的程式現況：main `eb67cc1`。引用寫符號名，不寫行號。
- 版本：**v2**（2026-11-29）。狀態：**已實作、已 merge**（PR #614；設計 v2 經非作者審查，實作經架構師結構審查「通過」）。合併後的補記見第 12 節。PM 已裁定 J-1…J-3、R-3、R-4（第 9 節）。
- 輸入：#610 的調查留言、調查報告三輪、PM 的實機探針紀錄、未 commit 的重現測試 `tests/unit/test_recall_miss_610.py`（E1–E4）、v1 的審查報告、PM 的裁定。
- 寫法：只寫讀碼能支持的敘述；是推論的標「推論」，沒驗的標「沒驗到」。我沒有跑任何測試；測試結果引自調查報告與 PM 的重跑：整檔 2 紅（E3、E4[True]）、7 綠。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版：`sync` 在列表前讀 guard 與 before，套用前問 `_local_ahead`；`search` 的「索引未齊」一行；D-43 與總圖 |
| v2 | 審查（中 2／低 5）與 PM 裁定後：(1) 讀取順序定為**先 before、後 guard**並寫明理由；(2) `_local_ahead` 不經 `Index.row`，新增只查 md5 的 `Index.md5`；(3) M1 的時序與 E4[True] 的關係照實寫，補一個重播 M1 的測試；(4)「只讀」改成照實的說法；(5) 契約與測試補缺（C-13、C-14，C-9／C-10／C-7 的測試）；(6) J-1…J-3、R-3、R-4 改成已裁定，PR 併成一個。逐條回應見第 11 節 |
| 合併後補記 | 不改設計內容：狀態行；R-3 的單號（#613）；R-5 記實作採刪檔；C-7 的測試敘述放寬；新增第 12 節（詢問點的位置、解析失敗的分支、主 spec 的用語、審查留下未改的三處） |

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
| M1　changed 迴圈 `raw_state(...) is False` → `index.drop`＋刪 mirror 的 `session.md` | **成立（E4[True] 紅：整列不見，用 id 也查不到；E4[False] 綠）** | 機制：走到丟列分支，而這一筆在丟列之後、`_index_outbox` 之前離開 outbox → 沒有人補；丟列時還在 outbox 就會被補回（E4[False]）。E4 的做法是把列表造成「有 `session.md`（md5 與本機不同）、沒有任何段」，下載到的 header 是 v1，上傳在下載之後完成。**實機上怎麼走到這個分支，是讀碼的推論、沒有被重播**：v1 已在 Drive（例如先前的定期存回）、v2 上傳中；同步的列表是 v2 送完之前的；下載時 v2 若已送完，拿到的是 v2 的 header，v2 的新段不在那份舊列表裡 → `False`。這條時序與 E4[True] 不是同一條（header 一個是 v2、一個是 v1；列表一個是真的舊列表、一個是造的），兩者走同一個分支、同一個「中途離開 outbox」的缺口；第 7 節補一個重播這條時序的測試（M1-real）。下一次完整同步索引沒有這一列 → 重新下載、放回，與 PM 探針（用 id 找不到、`--strict` 之後又出現）與 stderr 的「還沒寫完」那一行相符；PM 那一次是不是這條時序，同樣是推論。 |
| M2　changed 迴圈下載到 Drive 上的舊版 `session.md`，`index.put` 蓋掉新列 | **成立（E3 紅，調查報告）** | 列表與下載都看到 v1，v2 在下載之後、`_index_outbox` 之前離開 outbox。列內容與 mirror 都變成 v1，直到下一次完整同步。tag 查找查不到，或接到舊的一段。 |
| M3（同類的第二個丟列位置）　分類迴圈裡「同一份未完成紀錄」的捷徑：`seen` 的 `session_md5` 與 raw 指紋都與列表相同 → 不下載，直接 `index.drop`＋刪 mirror 的 `session.md` | **讀碼成立，沒有測試** | 條件：這個 ulid 先前被記成 unfinished（別台寫到一半，或 M1 留下的紀錄），之後本機寫回新版、列表仍是記錄時的樣子。同樣只靠 `_index_outbox` 補。 |

沒有找到這三處以外、會在同步裡丟掉或覆蓋本機列的路徑：`_confirm_missing`（#600）只寫 `cloud_missing` 標記；列表裡沒有這個 ulid 時不進 changed（E1／E2 綠，調查報告）；`forget_local` 的呼叫端是刪除與 `pull --not-exist-delete`，不是同步。`mirror_one`（`pull`）有同樣的丟列，但 `_pull_agora` 在它之前先擋了 `outbox/<ulid>` 存在的情況；它只看 `outbox/<ulid>`、不看 `.done-<ulid>`，這個窄窗見 R-3，不在這張單。

三處的共同原因：**同步把「列表那一刻的 Drive」套到本機時，沒有先問這一列是不是本機自己剛寫、Drive 還沒被確認收到的版本**；補救放在套用之後，而且只認「此刻還在 outbox」。

#610 開單時的三個假設：(a) 寫回還沒傳完——是條件之一，但不是原因本身；(b) 本機索引還沒有那一列——不成立（探針 +1 秒查得到）；(c) 節流拿到舊索引——不成立（節流回傳的就是本機索引，新列在裡面）。

## 2. 設計

### 2.1 模組切割

只動 `store.py`（`sync`、一個模組內的私有判斷函式 `_local_ahead`、`Index` 多一個只查 md5 的方法 `Index.md5`、模組函式 `pending_index_count`）與 `cli.py` 的 `cmd_search`（多一行訊息，2.5）。沒有新模組、沒有新的狀態檔、沒有新的設定。

- `sync` 負責：在列表**之前**記下「本機當時的樣子」，並在每一次要丟列、蓋列、刪 mirror 檔之前問一次 `_local_ahead`。
- `_local_ahead` 只回答「這個 ulid 現在該不該讓同步動手」：不下載、不寫索引、不寫 mirror。它會呼叫 `waiting_ulids`，所以帶著 `waiting_ulids` 既有的行為（`outbox_ulids` 會把中斷的 `.old-<ulid>` 改名放回）；`sync` 本來就呼叫 `waiting_ulids`，這不是新的副作用，但 `_local_ahead` 不能被當成「完全不碰檔案系統」。
- 不做的事：不改 `remember`／`stage`／`upload_batch`／`_index_outbox` 的行為；不改 `raw_state` 與 G3 的判斷；不讓 `sync` 知道 `role:` 這類 tag 的意思。

### 2.2 怎麼判「本機較新」

不比時間（header 的 `updated_at` 來自各台的時鐘），也不新增帳本。用已有的兩個事實：

- **G（guard）**：`waiting_ulids(paths)`，在 `drive.list_sessions()` **之前**、而且在讀 B **之後**讀一次（順序的理由見下）。裡面的 ulid 是「列表開始時，本機有一版還沒被確認上 Drive」。這一輪同步對它們完全不動手——不管它在這一輪中途有沒有離開 outbox。這就是 M1／M2／M3 缺的那一塊：現在的補救只認「結束時還在 outbox」，改成認「開始時在」。
- **B（before）**：`index.known()`（`{ulid: md5}`），在列表之前、**讀 G 之前**讀（現在是列表之後才讀）。分類迴圈用 B 比列表的 md5；套用之前再看一次索引列現在的 md5，和 B 不同就表示這一輪期間有別的行程寫了這一列（列表之後才發生的寫回、另一個同步），這一輪不動它。

```python
def _local_ahead(paths: Paths, index: Index, ulid: str,
                 guard: set[str], before: dict[str, str]) -> bool:
    """True：這一輪同步不得丟掉、覆蓋這個 ulid 的索引列，也不得刪它在 mirror 的 session.md。"""
```

回 `True` 的條件（任一）：`ulid in guard`；`ulid in waiting_ulids(paths)`（現在）；`index.md5(ulid)` 不等於 `before.get(ulid)`。

```python
class Index:
    def md5(self, ulid: str) -> str | None:
        """這一列記的 session.md md5；沒有這一列回 None。只 SELECT md5，不讀、不解析 header。"""
```

不用 `Index.row`：它會解析整份 header，header 壞掉時丟 `ValueError`（`seen_current` 為此要接），`sync` 今天沒有任何地方解析索引裡的 header；用它會讓一列壞掉的索引列中斷整個 changed 迴圈，而且每一筆多一次 JSON 解析。`Index.md5` 與 `Index.known` 讀的是同一欄；`sqlite3.Error` 不在這裡接，和 `sync` 裡其他的索引讀取（`Index.known`、`Index.missing_in_cloud`）一樣往上。`waiting_ulids` 的 `OSError` 同樣不接（`sync` 今天呼叫它時也不接）。

**讀取順序：先 B、後 G，都在列表之前。**寫回是先 `stage`（進 outbox，時刻 t_s）、後 `remember`（寫索引，時刻 t_r），t_s < t_r。要漏掉一筆寫回，得同時「不在 G 裡」（t_s 晚於讀 G）而且「B 已經是新版的 md5」（t_r 早於讀 B）——這樣三個條件在它離開 outbox 之後都是 `False`。先讀 B、後讀 G 時，這需要 t_r < 讀 B < 讀 G < t_s，與 t_s < t_r 矛盾；先讀 G、後讀 B 則有這個洞（v1 的寫法，審查中-1）。實作不得把兩行對調。這個論證的前提是寫回都經 `stage` 再 `remember`（`_save` 的順序）；`_index_outbox` 自己的 `remember` 對象本來就在 outbox 裡。

兩次讀取相對於 `kick_uploader` 的位置不影響結論（上傳者只會讓 outbox 變少；在讀 G 之前就確認上傳的，之後的列表是在確認之後拿的）。定為：`kick_uploader` 之後、`drive.list_sessions()` 之前，先 `before = index.known()`、再 `guard = waiting_ulids(paths)`。

`sync` 裡的用法：

1. `index_pending`、節流判斷與 `kick_uploader` 之後、`drive.list_sessions()` 之前：先 `before = index.known()`，再 `guard = waiting_ulids(paths)`。
2. 分類迴圈：`u in guard` → 跳過（不進 `changed`、不走未完成捷徑；它原有的 unfinished 紀錄原樣帶到 `still_unfinished`）。其餘用 `before` 比。未完成捷徑在 `index.drop` 之前問 `_local_ahead`，`True` 就跳過並帶著原紀錄。
3. changed 迴圈：下載與解析之後、`index.drop`／`index.put`／`local.unlink` 之前問 `_local_ahead`；`True` → 這一筆不丟、不蓋、不記新的 unfinished（原有紀錄原樣帶著），並照 2.3 處理 mirror。
4. 缺失確認的候選多排除 `guard`（現在只排除列表之後讀的 `staged`）：開始時還在上傳的，不因為列表沒有它就被問。那一段的 `local = set(known) | set(index.known())` 仍要讀**當下**的索引（第二個 `index.known()` 保留，不換成 `before`）；`known` 換成 `before` 即可。
5. `_index_outbox`、`_write_unfinished`、`last-sync` 的順序與行為不變。

被跳過的 ulid 不是永遠不同步：它離開 outbox 之後的下一次完整同步，照原本的規則比 md5（別台之後寫了更新的版本，也是那時候收下）。代價是這類 ulid 要等到**離開 outbox 之後的下一輪**才收到 Drive 的變化。一筆一直傳不上去、留在 outbox 的，就一直被跳過；這與現況的結果相同（現在 `_index_outbox` 每一輪都把 outbox 的版本蓋回來），差別只是不再先下載、先蓋一次（C-14）。

`waiting_ulids` 每問一次會列一次 outbox 目錄。**沒驗到**成本；outbox 通常只有幾筆，而 changed 在冷快取時可以上千。實作可以只在 `ulid` 不在 `guard` 時才做第二、三項，但每一筆的第二、三項都必須是當下讀的，不能用快取。`Index.md5` 是一次主鍵查詢。

### 2.3 mirror 的 `session.md`

`guard` 裡的 ulid 不進 `changed`，所以不會被下載覆蓋。剩下的是「列表之後才寫回」的那種：下載可能已經把 mirror 的 `session.md` 換成 Drive 的內容，而索引列是本機的新版。規則：

- `_local_ahead` 為 `True` 而且 ulid 現在在 `waiting_ulids` 裡 → 不處理，`_index_outbox` 會用 outbox 的版本把 mirror 寫回來（既有行為）。
- 否則，若 mirror 的 `session.md` 的 md5 不等於索引列的 md5 → 刪掉 mirror 的這個檔（不留一份和索引不同版的）。下一次完整同步因為 mirror 沒有這個檔，會把它放進 `changed` 重新下載（分類迴圈既有的條件；C-13）。

第二種情況會留下「索引有列、mirror 沒有 `session.md`」直到下一次完整同步（節流未到期時不會發生，最長是節流的間隔加上下一個會同步的指令出現的時間）。這段期間：`seen_current` 不下結論而退回完整同步（它要求 mirror 的 md5 等於索引）；由 mirror 重建索引（`Index.rebuild_from_mirror`）會少這一列，到下一次完整同步補回；其他讀 mirror 的指令我**沒有逐一確認**（R-5）。它只發生在「列表之後才寫回、而且在套用之前就已上傳確認」的時序。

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

   `--no-sync` 也要說（它不跑 `index_pending`，一樣數標記）。stdout 與 `--json` 的形狀不變。**結束碼維持 0**（PM 裁定 J-1）：現有呼叫端把非 0 當失敗，sidecar 的 open 會因此開不起來，比警告重；呼叫端要分辨就認這一行的固定前綴 `[agora] 索引未齊：`。

   數標記用一個唯讀的 `store.pending_index_count(paths) -> int`（只數檔名是 ULID 的標記；目錄不在回 0）。

## 3. 給 MyLinuxPool 的請求（經 PMO 轉；不設計對方的程式）

PM 裁定（J-3）：設計 PR 合併後由 PM 交 PMO 轉。

1. **關閉與重開的先後**：同一個 id 的召回查找，請排在 sidecar 自己替這個 id 做的寫回（`agora` 寫回指令）**返回之後**。寫回返回之前本機索引還沒有那一列，agora 沒有東西可查，也沒辦法知道「有一筆正要來」。等寫回要有上限，逾時要有訊息。
2. **查不到時的處理**：sidecar 若知道這個 id 剛關閉（或剛替它寫回過），而查找回 0 列，請明確警告或拒絕，不要靜默當新對話；agora 這一側修好之後，這種情況表示有別的問題。
3. **認 agora 的訊息**：查找的 stderr 出現 `[agora] 索引未齊：` 時，結果可能缺列，請不要當成「真的沒有」。結束碼仍是 0。
4. **「選到更早的一段」**：M2 能解釋（列內容被換成舊版）。**沒驗到**是否還有另一個來源：`Index.search` 的預設排序是對話建立時間，不是寫回時間。修好之後若還看到，請附上查找用的指令列與結果。

## 4. SOLID 與該層級的檢查

| 項目 | 結果 |
|---|---|
| S | 符合。`_local_ahead` 只判斷（不寫索引、不寫 mirror）；`sync` 仍是唯一把列表套到本機的地方；`cmd_search` 只多數一個數、說一行。 |
| O | 符合。`remember`／上傳者／`_index_outbox`／`raw_state` 不改；新的寫回路徑只要照舊經 `stage`（進 outbox）就自動受保護。 |
| L | 不適用（沒有型別階層）。 |
| I | 符合。`sync` 的簽名不變；新增的公開介面有兩個，都只讀、各回一個值：`Index.md5(ulid)` 與 `store.pending_index_count(paths)`。`Index.md5` 另立而不放寬 `Index.row`，是因為 `row` 的呼叫端要 header、也要它在 header 壞掉時說出來。 |
| D | 符合。`cli → store`，沒有新邊、沒有環。 |
| 一致性 | 與 `_pull_agora` 既有的「outbox 裡的比 Drive 新，不覆蓋」（S2-7）同一條規則，這次補到 `sync`；與「還在上傳的不是別台刪的」（`staged`）同一條規則，這次補上「開始時在」。 |

## 5. 被捨棄的方案

- **只在丟列／蓋列前看「此刻在不在 outbox」**：擋不住 M1／M2 的實際時序（套用時已離開 outbox）。
- **比 header 的 `updated_at`，舊的不蓋新的**：各台時鐘不同；別台合法的改動可能被擋住，沒有解除的時機。
- **本機寫入帳本（ulid → md5，等同步看到同一個 md5 才清）**：別台在我們上傳之後又寫了新版時，列表不會再出現帳本裡的 md5，這一列會一直被當成本機較新；要再加逾期規則，比 guard 複雜而且多一個狀態檔。
- **把 `_index_outbox` 搬到 changed 迴圈之前**：調查報告的提議之一。能擋 M2 的蓋列，但 mirror 仍會被下載覆蓋、M1 的丟列仍在之後發生。
- **agora 的 `search` 查不到就等或重試**：agora 不知道該等誰；也是單上寫明的拒絕條件。
- **`search` 在索引未齊時回非 0 結束碼**：見 2.5；PM 裁定維持 0（J-1）。
- **`_local_ahead` 用 `Index.row` 取 md5**（v1）：會解析 header、多一種例外，見 2.2。
- **一律用暫存名下載、通過才換入 mirror**：能讓 2.3 的「有列無檔」不發生，但批次下載的少量路徑（`Drive.download_many` 直接寫進 mirror 的那一支）也要跟著改，動到 `Drive`；這張 d 不強制，留給實作選（單檔路徑可以這樣做），結果由 C-5、C-13 約束。

## 6. 給實作的介面契約

「保護中」指 `_local_ahead` 為 `True`。「列表之前」指 `sync` 讀 guard 的那一刻之前。每條都以 `store.sync(paths)`（不節流、列表成功）為前提，除非另寫。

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
| C-9 | `sync` 的簽名、節流與離線的回傳、`strict`／`strict_missing` 的例外、訊息的出口（`say`）不變；被保護的 ulid 不說「還沒寫完」。索引裡某一列的 header 是壞的（不是合法 JSON）時，`sync` 不因為問 `_local_ahead` 而丟例外。 |
| C-10 | `store.pending_index_count(paths)`：`<cache>/pending-index/` 不存在 → 0；否則回檔名是 ULID 的標記數（檔名不是 ULID 的不算）；不寫任何東西。 |
| C-11 | `agora search`（預設、`--no-sync`、`--strict` 三種）在取得索引之後還有 N>0 個標記 → stderr 恰有一行 `[agora] 索引未齊：<N> 筆寫回還沒進索引，這次的結果可能缺列`；N=0 → 沒有這一行；stdout 不變；結束碼與沒有標記時相同（0）。 |
| C-12 | 寫回成功返回之後，緊接著的 `agora search --filter tags~=<寫回帶的 tag>`（預設與 `--no-sync`）回到那一列，而且是寫回的那一版（重現測試的前四個案例，現在就綠，留作迴歸）。 |
| C-13 | C-5 留下「索引有列、mirror 沒有 `session.md`」的 ulid，在下一次完整同步（列表的 md5 等於索引列的 md5、它不在保護中）之後，mirror 的 `session.md` 存在而且 md5 等於索引列。 |
| C-14 | 一筆一直留在 outbox 的 ulid（上傳沒有成功），連續兩次 `sync` 之後索引列與 mirror 的 `session.md` 都仍是 outbox 的那一版；兩次都沒有為它呼叫 `Drive.download`。 |
| C-15 | `Index.md5(ulid)`：有這一列 → 回它的 md5；沒有 → `None`；這一列的 header 欄不是合法 JSON 時仍回 md5、不丟例外。 |

## 7. 測試策略

層級：單元（`tests/unit/`），假 rclone（`tests/fakes/fake_rclone.py`）；時序用 monkeypatch 把 `store.Drive.list_sessions`／`store.Drive.download` 包起來、在裡面跑 `background.run` 或寫回，照 `test_recall_miss_610.py` 現有的寫法。不連真的 Drive。驗收門檻由 PM 定。

| 契約 | 測試 |
|---|---|
| C-1 | E4（`test_e4_listing_has_session_md_but_raw_incomplete_drops_row`，兩個參數）用 id 查。**新（M1-real）**：v1 已上傳、v2 留在 outbox；`list_sessions` 的包裝先拿真的列表（v1 那一刻），`download` 的包裝在真的下載**之前**先跑 `background.run`（Drive 換成 v2），所以下載到的是 v2 的 header、列表是舊的。這個案例先在未修改的程式上跑一次，記下是否走到「還沒寫完」（前置斷言）；走不到就照實回報，不要改成別的造法充數 |
| C-2 | E3（`test_race_sync_downloads_old_drive_version_then_upload_finishes`）；E4 用 tag 查 |
| C-3 | 新：先放一筆與列表相符的 unfinished 紀錄，再寫回留在 outbox，上傳在 `list_sessions` 的包裝裡完成；斷言 stderr 沒有這個 ulid 的「還沒寫完」 |
| C-4 | 新：`sync` 開始時 outbox 是空的；列表讓這個 ulid 進 `changed`；在 `download` 的包裝裡做寫回（一個案例寫回後留在 outbox，一個寫回後上傳完成）；斷言 stderr 沒有這個 ulid 的「還沒寫完」。讀取順序（先 before、後 guard）的洞只有毫秒級，不要求用測試重播；由審查對照 2.2 確認兩行的先後 |
| C-5 | 在 E3、E4、C-3、C-4 的測試末尾加斷言：mirror 的 `session.md` md5 與索引列相同（C-4 上傳完成的案例允許不存在） |
| C-6 | 既有的 sync／G3／#119／#364 測試原樣通過；E1／E2 留作負對照 |
| C-7 | 新：接在 E3 之後，在假 Drive 上真的放一份別台的新版 v3（`session.md` 的內容真的換掉，不是只改列表的 md5；段可以沿用——實作的測試只換 header、段相同，結構審查接受，因為這條契約驗的是「照 Drive 的版本比對並收下」，不是段的下載），outbox 已空，再 `sync` 一次；斷言索引列的 header 與 mirror 的 `session.md` 都是 v3 的內容 |
| C-8 | 新：寫回一個 Drive 上沒有的新 session、上傳在 `list_sessions` 的包裝裡完成而包裝回傳的列表沒有它；斷言 `Drive.list_one` 沒有被問到這個 ulid、沒有標記 |
| C-9 | E4、M1-real、C-3、C-4 的測試都斷言：stderr 沒有這個 ulid 的「還沒寫完」。新：把索引裡另一列的 header 欄直接改成不是 JSON 的字串，讓它進 `changed`，`sync` 不丟 `ValueError` |
| C-10 | 新：目錄不存在 → 0；空目錄 → 0；兩個 ULID 檔名加一個非 ULID 檔名 → 2；呼叫前後目錄內容相同 |
| C-11 | 新（`cmd_search`）：放一個標記並讓 `index_file` 丟 `sqlite3.OperationalError`；三種模式各一，斷言那一行恰一次、結束碼 0、stdout 與沒有標記時相同；N=0 的對照 |
| C-12 | 檔裡現有的前四個案例 |
| C-13 | 新：接在 C-4「寫回後上傳完成」的案例之後；若那一輪結束時 mirror 的 `session.md` 不存在，再 `sync` 一次（真的列表），斷言檔案回來而且 md5 等於索引列。若實作用暫存名下載、那一輪結束時檔案本來就在而且相等，這個測試只斷言相等 |
| C-14 | 新：v2 留在 outbox（上傳者是 stub），列表上是 v1；連跑兩次 `sync`（越過節流），斷言列與 mirror 都是 v2、`Drive.download` 對這個 ulid 的呼叫數是 0 |
| C-15 | 新（`Index`）：三個分支各一 |

重現測試檔目前沒有 commit，由實作者收進實作 PR；實作前 E3 與 E4[True] 是紅的（調查第三輪、PM 重跑），實作後轉綠。

## 8. PR 切分

**一個實作 PR**（PM 裁定 J-1：這張是 d，`search` 的那一行併進來）：`store.sync`＋`_local_ahead`＋`Index.md5`＋`pending_index_count`＋`cmd_search` 的一行（C-1…C-15）、測試檔，以及主 spec `session-sync` 的一條「同步不得丟掉或覆蓋本機尚未確認上傳的版本」（PM 裁定 J-2：由實作作者寫在實作 PR 的 spec 變更裡，PM 核准；架構師不改 spec）。

## 9. 風險、未決與已裁定

| # | 內容 | 誰決定／結果 |
|---|---|---|
| R-1 | `_local_ahead` 回答之後到寫索引之間沒有鎖，別的行程這時寫回仍可能被蓋（推論：兩個本機操作之間，很短）。消除要加 `remember` 與 `sync` 之間的跨行程鎖。 | 架構師：這張不做；再出現就另開單 |
| R-2 | 上傳已確認、離開 outbox **之後**才開始的同步，若列表回的是舊內容（Drive 列表不一致），這份保護不涵蓋。沒有證據顯示發生過；**沒驗到**。 | 架構師：記錄，不做 |
| R-3 | `_pull_agora` 擋「還沒上傳」只看 `outbox/<ulid>`，不看 `.done-<ulid>`；`mirror_one` 在那個窄窗有同樣的丟列／蓋列。 | **PM 已裁定**：另開 d（#613），不在這張做 |
| R-4 | PM 探針那一次是不是 M1 的時序，沒有逐步重播（推論）。 | **PM 已裁定**：實作合併、PM 容器升級後，PM 用同一個探針重跑當驗收 |
| R-5 | 2.3 第二種情況留下「索引有列、mirror 沒有 `session.md`」直到下一次完整同步；讀 mirror 的指令能不能都容忍這個狀態，**沒有逐一確認**（確認過的只有 `seen_current` 與 `rebuild_from_mirror`，見 2.3）。實作採暫存名下載可以縮小到只剩批次下載的少量路徑。 | 架構師：記錄。**實作採刪檔**（PR #614；沒有改 `Drive.download_many`），所以「有列無檔」的窗照 2.3 所寫存在，由下一次完整同步補回（C-13） |
| J-1 | C-11 的結束碼。 | **PM 已裁定**：維持 0，只加 stderr 固定一行；併成一個實作 PR |
| J-2 | 主 spec（`session-sync`）要不要加一條。 | **PM 已裁定**：要；由實作作者寫在實作 PR，PM 核准 |
| J-3 | 第 3 節的請求要不要、怎麼轉給 MyLinuxPool。 | **PM 已裁定**：要；設計 PR 合併後由 PM 交 PMO 轉，附設計路徑 |

另：**#611 與 #608 不建議併**。#608 是每個指令開頭的 `recover_pending`，#611 還多了 `search` 自己的同步與缺失確認，修法的形狀不同；照 #611 單上寫的，量完若只剩 `recover_pending` 再併。這張修好之後本機索引對本機的寫回是可信的，#611 可以把「召回查找不做完整同步」當成選項之一。

## 10. 架構清單（給非作者審查者）

1. 模組切割：只有 `store.sync`、`_local_ahead`、`Index.md5`、`pending_index_count`、`cmd_search` 的一行；沒有新模組、狀態檔、設定（2.1）。
2. 介面：`sync` 簽名不變；`_local_ahead` 不寫索引、不寫 mirror（帶 `waiting_ulids` 既有的 `.old-` 修復）；新的公開介面是 `Index.md5` 與 `pending_index_count`，都只讀（2.2、2.5）。
3. 依賴方向：`cli → store`，無新邊、無環。
4. SOLID 逐項見第 4 節。
5. 判「本機較新」只用 `waiting_ulids`（列表前與當下）與索引列的 md5（列表前與當下），不比時間、不加帳本；讀取順序是先 before、後 guard（2.2、第 5 節）。
6. 相容：G3、#600、#602、節流／離線（2.4）。
7. 契約 C-1…C-15 每一條對到第 7 節的測試；沒有消除的時間窗寫在 2.3 與 R-1、R-2、R-5。
8. PMO 最低要求的分工：agora 修原因＋「索引未齊」一行；「剛關閉」的判斷與等待在 sidecar（2.5、第 3 節）。
9. 決策 D-43 與總圖隨每一版在同一個 commit 更新。

## 11. v1→v2 對審查的逐條回應

審查：anthropic/claude-sonnet-5-5，對 `4ecd090`，結論「要修」。

| 審查 | 處理 |
|---|---|
| 中-1　guard 與 before 的讀取順序留洞 | **修**。定為先 before、後 guard，理由（t_r < 讀 B < 讀 G < t_s 與 t_s < t_r 矛盾）與「不得對調」寫進 2.2；相對 `kick_uploader` 的位置也寫明（之後、列表之前；不影響結論）。這個洞是毫秒級，不要求測試重播，由審查對照兩行的先後（第 7 節 C-4 列）。 |
| 中-2　`_local_ahead` 用 `Index.row` 太重、多一種例外 | **修**。介面定為新增 `Index.md5(ulid) -> str \| None`（只 SELECT md5，不解析 header；沒有列回 `None`）。不選「當下再讀一次 `index.known()`」：每一筆讀全表。`sqlite3.Error` 仍照 `sync` 其他索引讀取往上，不在這裡吞。2.1、第 4 節 I、架構清單 1、2 一併改；新增 C-15，C-9 補「壞 header 不讓 `sync` 丟例外」與測試。 |
| 低-1　E4[True] 與 M1 的敘述不是同一條時序 | **修**。1.3 改成：機制由 E4[True] 紅證實；「下載到 v2 的 header、段不在舊列表」是讀碼推論、沒有被重播，並寫明兩者的差別。第 7 節補 M1-real，並要求先在未修改的程式上確認走得到那個分支，走不到就照實回報。 |
| 低-2　刪 mirror 檔留下「有列無檔」 | **部分修**。不強制暫存名下載（理由在第 5 節：要動 `Drive.download_many` 直接寫 mirror 的那一支）；2.3 寫明這個狀態維持多久、確認過哪兩個讀者；列入 R-5；新增 C-13（下一次完整同步補回）與測試。 |
| 低-3　「只讀」不嚴格 | **修**。2.1、第 4 節、架構清單、D-43、總圖改成「不寫索引、不寫 mirror；帶 `waiting_ulids` 既有的 `.old-` 修復」。 |
| 低-4　契約／測試缺口 | **修**。C-9 的「不說還沒寫完」加到 M1-real、C-3、C-4 的測試；2.2 的「最多晚一輪」改成「離開 outbox 之後的下一輪」，並加 C-14（卡在 outbox 的條目）；C-10 的測試補「目錄不存在」「非 ULID 檔名」；C-7 的測試寫明要連內容與段一起換。 |
| 低-5　第二個 `index.known()` 要保留 | **修**（寫進 2.2 用法 4）。 |
| 核對 6　M1 把未驗寫成事實 | 同低-1。 |

## 12. 合併後補記（PR #614）

對照的是 main 上合併後的 `store.sync`、`_local_ahead` 與主 spec `openspec/specs/session-sync/spec.md`。我沒有跑測試；測試結果引自實作與審查報告。

### 12.1 實作與設計的對照

- **詢問點是兩處**。(1) 分類迴圈的未完成捷徑：`index.drop` 之前問 `_local_ahead`。(2) changed 迴圈：下載並解析成功之後、`index.drop`／`index.put` 之前問。設計 2.2 寫的「每一次 drop／put／刪檔之前」由這兩處涵蓋；guard 裡的 ulid 在分類時就跳過，所以 `_local_ahead` 裡的 `ulid in guard` 在現有呼叫點不會為真，留著是為了定義自足。
- **刪檔**（R-5）：第二個詢問點為真、該 ulid 此刻不在 `waiting_ulids`、而 mirror 的 `session.md` 的 md5 不等於 `Index.md5(ulid)` 時刪掉 mirror 的檔。沒有採暫存名下載。
- **下載成功但解析失敗的分支不經過詢問點**：changed 迴圈裡解析丟例外時直接處理下一個 ulid，不問 `_local_ahead`。若這時正好有寫回（列表之後才寫回、已上傳確認），mirror 可能留著剛下載的那一份、與索引列不同版，到下一次完整同步才比對。這個時序比 2.3 的更窄（還要加上「下載到的那一份解析不了」）；**沒有測試，沒驗到**實際會不會出現。記錄，不在這張單處理。
- `md5_file` 讀 mirror 檔時的 `OSError` 在刪檔判斷那裡沒有另外接（檔案在判斷前被別的行程拿掉才會碰到；推論，沒驗到）。

### 12.2 主 spec 的用語

主 spec 最後把「還沒確認上傳」分成兩類寫，本文件的用語對應如下（設計內容沒有變）：

| 主 spec | 本文件 |
|---|---|
| 第一類：這一輪開始時還在 outbox（或 `.old-`／`.done-`） | `guard`（2.1、2.2）。只有這一類保證「不比對、不下載、不說還沒寫完、不查存在」（C-1…C-3、C-8） |
| 第二類：中途索引列因寫回而改變，或中途進了 outbox | `_local_ahead` 為真而不在 guard 的（2.2、2.3）。這一類可能已經下載了 Drive 的版本；保證的是索引列不丟不蓋，以及結束時 mirror 的 `session.md` 與索引列同版或不存在（C-4、C-5、C-13） |
| 「search 在索引未齊時要說」是獨立的一條 requirement | 2.5、C-10…C-12 |

本文件凡是寫「不下載」「不查存在」的地方，指的都是第一類。

### 12.3 審查留下、沒有改的三處（記錄）

1. **讀取順序對調沒有測試能重播**。把 `before` 與 `guard` 兩行對調，現有測試不會紅（審查的變異測試結果）。靠的是程式裡的註解與審查對照；第 7 節原本就不要求重播。之後動這兩行的人要照 2.2 的理由確認先後。
2. **刪檔條件的「不在 outbox」近等價**。拿掉「此刻不在 `waiting_ulids`」這個條件，現有測試不會紅：刪了之後 `_index_outbox` 會用 outbox 的版本把 mirror 寫回，結果相同（推論，不是嚴格證明）。條件留著，是為了不依賴 `_index_outbox` 一定在同一輪跑到。
3. **缺失確認的 `local` 併 `before`**。候選的本機集合是 `before` 與此刻 `index.known()` 的聯集；拿掉 `before`，現有測試不會紅。差別只在列在這一輪中途被丟掉的情況（低）。留著是為了候選不因中途的丟列而少算。

這三處都不是結構問題；若之後要補測試或精簡，另開單。
