# 800：mirror 比雲端舊時，`push` 不可把舊內容推上去

狀態：設計 v1（作者模式，架構師親寫；待非作者審查者複審，b／c 級核准流程照工單規則）。基於 main df7c9148 的讀碼與假 rclone 重現。未連真 Drive、未讀真目錄。重現探針（不在 repo，用完已自 worktree 移除）：`/home/worker/work/MyAiStorage-team/m800/test_probe_800.py`；原樣輸出：`/home/worker/work/MyAiStorage-team/m800/probe-before.txt`、`probe-after-prototype.txt`。

## 0. 結論

1. **洞是真的、兩條分支都重現**（§1.2）：unmanaged session、mirror＝V1、雲端＝別台的 V2'、outbox 空 → `agora push session <id>` exit 0，雲端被蓋回 V1。
2. **根因只有一行**：`publish.refuse_mirror` 的 md5 比對有 `managed` 條件（`src/agora/publish.py:112`），unmanaged 永遠放行。而那一行要的雲端 md5（`remote`）**本來就由 `lease.gate` 從已有的列表／定向查詢帶出來**（`lease.py:220-223`），不需要額外的 Drive 呼叫。
3. **建議方案（J-800-1）**：unmanaged 的 mirror push，在「雲端 md5 ≠ mirror md5」時，只有「雲端 md5 ＝ 本機索引記的、上次同步看到的版本」才放行（＝編輯過的 mirror、雲端沒動）；否則拒絕，**exit 7（`stale-base`，既有碼）**、不覆寫、提示先 `pull`。**Drive 呼叫數 +0**（§1.3 實測：被拒時反而少一次上傳）；多的只有一次本機 sqlite 讀。managed 的行為一個位元都不變。
4. 不採「拿 lease 保護 unmanaged」（§3 選項 B）：會把 unmanaged 全部變 managed，動 #695 J-695-24 的整個語意，且每次都多讀 `lease.json`。
5. **不在本單**：outbox 條目（`continue`／`import --session` 寫回／背景上傳器）對 unmanaged 的過期 `base`（路徑 D，§1.2 實測雲端被蓋成第三版）——那是並發編輯衝突，拒絕後條目要怎麼收尾需要另一個決定（J-800-3，建議另開單）。
6. src 約 12 行（`publish.py`），測試約 200 行，單一 PR。

## 1. 現況

### 1.1 完整路徑表（「mirror 或條目比雲端舊，仍會被推上去」）

名詞：**managed**＝Drive 上有 `lease.json` 或本機有 `lease-seen` 標記（`lease.py:206-240`）；其餘是 unmanaged。「條件」欄：什麼情況下舊內容會上去。

| # | 路徑 | 入口與位置 | 條件 | 守門現況 | 結果 |
|---|---|---|---|---|---|
| A1 | `push session <id>`，**略過整庫列表**（#787／#789：1～16 筆且 mirror 在） | `cache.py:303` `_can_skip_listing` → `cache.py:429-441` 先 `_directed_look`，再 `_push_mirrored(..., listed=look.files, listed_is_directed=True)` → `store.push_mirror`（`store.py:2066`）→ `_push_session_md_only`（`store.py:1957`）或 `_push_chunked`（`store.py:1984`）→ `publish.refuse_mirror` | outbox 沒這筆（或 `_waiting` 為假）、雲端 md5 ≠ mirror md5 | **managed 才比 md5**（`publish.py:112`）；unmanaged 放行 | **重現：雲端被蓋回 V1**（§1.2） |
| A2 | `push session <id>`，**整庫列表**（>16 筆、`--not-exist-upload`、或 mirror 缺） | `cache.py:443-472`：`_push_mirrored(paths, drive, ulid, listed=listing.get(ulid))` | 同 A1 | 同 A1 | **重現** |
| A3 | `push session <id> --not-exist-upload`（撤銷刪除） | `cache.py:558-593` `_push_back`：只在 `look.there` 為「不在」（rc=3）才傳 | 雲端真的沒有 | 不是「舊蓋新」：沒有新版可蓋；定向查詢有東西就拒絕（`cache.py:582-591`） | 不受影響 |
| B | outbox 檢查**之後**才有人 `stage`（#799 的空檔） | `cache.py:413-423`（略過分支）、`cache.py:446-452`（整庫）：`ulid in staged and ulid in left` / `_waiting` / `outbox / ulid` 的即時檢查只擋「檢查當下 outbox 非空」 | 檢查通過、之後別的行程 `stage`，mirror 仍是舊版（stage 不改 mirror，`remember` 才改） | 同 A1：mirror push 對 unmanaged 不看雲端 | 若同時雲端是別台的 V2' → 與 A1 同結果；若雲端＝mirror → 不覆寫（R＝M，#810 不重傳），但 push 回報成功而 outbox 的新版還沒上去（**報告不實**，非資料遺失，J-800-6） |
| C | outbox 為空且條目已被上傳器送走之後 mirror 才被舊快取取代 | 不存在這條：sync 只把雲端版本寫進 mirror（`mirror_one`），不會寫舊版 | — | — | 不是一條路徑 |
| D1 | **outbox 更新條目**（`.update`，`base_md5` 為 stage 時 mirror 的 md5）送出，unmanaged | `store.py:3140-3280` 兩段 `publish.refuse(drive, paths, checked, unpaired)`；`publish.refuse`（`publish.py:65`）對 unmanaged「never refused here」，`lease.gate` 的 `managed` 為假就不做 `base_check`（`publish.py:87-92`） | stage 時 base＝V1，送出時雲端＝V2'（別台在期間發布） | 沒有 | **重現：雲端被蓋成第三版**（§1.2；丟的是 V2'） |
| D2 | `import --session`（#826）寫回 | 走 outbox 更新條目，base 來自 `publish.stage_base`（`store.py:1436`） | 同 D1 | 同 D1（managed 才擋；#826 的 refusal 是租約／身分，不是 base） | 同 D1 |
| D3 | 背景上傳器 `agora.background` | 呼叫同一個 `store.upload_batch`／`push_outbox`（`store.py:3452`） | 同 D1 | 同 D1 | 同 D1 |
| E | managed session 的 mirror push 或條目 | `publish.refuse_mirror`／`publish.refuse` 的 `lease.base_check`（`lease.py:279-285`）：base ≠ remote → exit 7；未知 → exit 8 | — | **有守門**：#695 C-6，ARCH-799 P5 實證 exit 8 | 已擋 |

說明：A1／A2／B 是 mirror push 路徑（工單標題的對象）；D 是同一類「用舊 base 蓋掉雲端新版」，但**對象是 outbox 條目**，修法與收尾不同（§3.3）。C 不是路徑，列出來是為了回答「mirror 比雲端舊的來源」：mirror 變舊的唯一方式是別台（或別的快取）發布了新版、本機還沒 sync／pull——此時 `last-sync` 距今多久都可以。

### 1.2 重現（假 rclone，隔離環境）

方法：`env` 夾具（`FAKE_REMOTE`、`AGORA_RCLONE`＝`tests/fakes/fake_rclone.py`）。「另一台」＝另一組 cache／state；V1 由它上傳；本機 `store.sync` 後 mirror＝V1、索引＝V1；另一台再發布 V2'（同 ULID 的 `update=True`），本機**沒有再 sync**；然後本機 `cli.main(["push","session",f"agora:{U}"])`。整庫分支用 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)`。

原樣輸出（`probe-before.txt`）：

```
[A-directed(#789 skip) unmanaged exit=0] cloud now = V1 (mirror/base version, OLD)  rclone calls={'lsjson': 2, 'upload/copy': 1}
[A-whole-listing unmanaged exit=0] cloud now = V1 (mirror/base version, OLD)  rclone calls={'lsjson': 3, 'upload/copy': 1}
[D-outbox update (unmanaged, base V1, cloud V2')] cloud now = a THIRD version (the pushed one)
[E-edited mirror, cloud unchanged] exit=0 cloud==mirror: True
[I] index md5 == mirror md5 (V1): True; cloud now V2prime != index: True
```

- A1／A2：exit 0，雲端被蓋回 V1（`session.md` md5 變回 mirror 的）。
- D：同一台 stage 一筆 base＝V1 的更新、雲端已是 V2'，`upload_batch` 後雲端是「第三版」。
- E（對照，**必須保留**）：mirror 被手動改過、雲端沒動 → push 成功，雲端＝mirror（`publish.py` 模組說明 J-695-24：「mirror push of an edited mirror behaves as on main」）。
- I：mirror 是從雲端同步來的版本時，**索引裡該列的 md5＝mirror md5＝上次同步看到的雲端版本**；雲端變了之後兩者不再相等——這就是下面方案的「base」，**不需要新記錄**。

（B 路徑的「檢查後才 stage」注入點沿用 `ARCH-799-race.md` §3 的 P1／P3；本單的方案讓 P3 形狀被 A1 的守門擋住，見 C-800-9。）

### 1.3 Drive 呼叫數（先量）

上面兩個重現同時量了 `calls.log`（lsjson 次數、`copy`／`copyto` 次數）：A1 `lsjson 2、upload 1`；A2 `lsjson 3、upload 1`。**方案原型**（在一份副本改 `publish.refuse_mirror`，探針重跑後已還原；`probe-after-prototype.txt`）：

```
[A-directed(#789 skip) unmanaged exit=7] cloud now = V2prime (other machine, kept)  rclone calls={'lsjson': 1, 'upload/copy': 0}
[A-whole-listing unmanaged exit=7] cloud now = V2prime (other machine, kept)  rclone calls={'lsjson': 2, 'upload/copy': 0}
[E-edited mirror, cloud unchanged] exit=0 cloud==mirror: True
```

- 被拒的情形：Drive 呼叫**少** 1 次 lsjson（不用「確認列表」）、少 1 次上傳。**新增的 Drive 呼叫＝0**。
- 合法情形（E）：與改動前相同。#835／#870 降呼叫量的方向不受影響。
- 原型是**探針**，不是實作；契約與測試由 PR 補。

## 2. 為什麼 managed 的檢查可以直接延伸

`publish.refuse_mirror`（`publish.py:99-118`）：

```
managed, remote, code = lease.gate(drive, paths, [(ulid, listed)], errors=errors)[ulid]
...
if code is None and managed and remote is not None and mirror_md5 != remote:
    code = "unverified"
```

- `remote` 是 `gate` 回傳的第二個值：列表帶了就用列表的（`lease.py:220-223` 快速路徑：「An unmanaged session with neither is answered from the listing with no look at all」，`return False, listed.get("session.md"), False`），沒帶就一次定向查詢——兩者今天就都已經做了。
- managed 的語意是「mirror 必須就是雲端那一版」（不然 8）；unmanaged 不能照搬，因為 mirror 被**手動編輯過**而雲端沒動是合法的（E）。要分辨「mirror 舊」與「mirror 編輯過」需要一個 base——索引的 md5 就是。

## 3. 方案選項

| | A：unmanaged 也比對，base＝索引 md5 | B：unmanaged 也拿 lease | C：A＋B |
|---|---|---|---|
| 擋 A1／A2／B（mirror push） | 是 | 是（lease 路徑） | 是 |
| 擋 D（outbox 條目） | 否（本單不含，§3.3） | 是（變 managed） | 是 |
| 額外 Drive 呼叫 | **0**（`remote` 已有） | 每個 unmanaged 都要讀 `lease.json`＋定向查詢（#695 J-695-24 就是為了省這個） | 同 B |
| 語意改動 | 只改 mirror push 對 unmanaged 的「雲端變了」情形 | 所有 session 變 managed：#695 的「哪些算 managed」整個重來；`lease-seen` 標記語意變 | 最大 |
| 風險 | 索引 md5 若不可信（缺列、被重建）→ 保守拒絕 | 租約等待／接管行為出現在 unmanaged | — |
| 精簡 | 約 12 行 | 數十行＋測試重寫 | — |

**建議 A**（J-800-1）。理由：根因就是「那一行少了 unmanaged」；資料已在手；不碰租約；每一個拒絕的後果都是「不覆寫、使用者 pull 後再試」，沒有資料遺失。B 的好處（也擋 D）值得另案評估，但不該為了這個單的洞把整個 #695 翻掉。

### 3.1 設計（A）

在 `publish.refuse_mirror`（唯一的呼叫點，兩條 push_mirror 路徑都經它：`store.py:1973`、`store.py:2022`）加一段，**只對 unmanaged**：

```
elif code is None and not managed and remote is not None and mirror_md5 != remote:
    seen = store.Index(paths).md5(ulid)       # 本機索引：上次同步／寫回時這一列的 md5（`Index.md5`，`store.py:4148`）
    if seen != remote:
        code = "stale-base"
```

判斷表（M＝mirror md5、R＝雲端 md5、I＝索引 md5；R＝None 的處理見 §3.4）：

| M vs R | I | 意思 | 動作 |
|---|---|---|---|
| M＝R | 任意 | 雲端已是這一版 | 放行（#810：不重傳；不變） |
| M≠R | I＝R | mirror 在上次同步後被本機改過，雲端沒動 | **放行**（E，合法的編輯 mirror 後 push） |
| M≠R | I≠R、I＝M | mirror 沒動、雲端變了：**mirror 舊** | **拒絕 stale-base（7）** |
| M≠R | I≠R、I≠M | 兩邊都變了（分叉） | **拒絕 stale-base（7）** |
| M≠R | I 缺列（None） | 不知道上次看到什麼（索引被重建／未索引） | **拒絕 stale-base（7）**（fail-closed，J-800-4） |

- **拒絕時**：不上傳、不動 mirror、不動 outbox；`publish.REFUSED[ulid]="stale-base"`（既有機制，`cli` 把它對應成 exit 7）；human 行寫明**怎麼收尾**：`雲端的版本比這台的 mirror 新（或兩邊都改過），不覆寫；先 agora pull session agora:<ULID> 取得雲端版本，再決定要不要重做修改`。（既有 `REFUSAL_WORDS["stale-base"]` 提 outbox，不適用，mirror push 用自己的一句，J-800-2。）
- **使用者／下一輪同步**：`pull`（或任何到期的同步）把雲端版本寫進 mirror，之後 push 成為 M＝R（no-op）或讓使用者重做編輯。mirror 內被拒的本機編輯**不會被 pull 悄悄丟掉**：`pull` 的行為不變（今天 `pull`／`sync` 就會用雲端覆蓋 mirror；本單不改，列為已知，見 R-3）。
- 與 #695：`managed` 為真的分支、`lease.gate` 的呼叫、`REFUSED` 的碼表、exit 7／8 的對應都不動；J-695-24「unmanaged 走既有路徑」的**修訂範圍**只有「mirror push，且雲端版本和 mirror 不同、而且不是 mirror 編輯後雲端沒動」這一格。
- 與 #744：不新增 Drive 呼叫、不新增期限；`lease.gate` 內期限用完 → `LeaseError("unverified")`（`lease.py:225-228`）的既有路徑不變；本地 sqlite 讀不算遠端工作。
- 與 #826：`import --session` 走 outbox（路徑 D2），不經 `refuse_mirror`；#826 的 owner／host refusal 不變。

### 3.2 為什麼 base 用索引 md5 而不是新記錄

- 它已經是「這台機器最後一次從雲端（或自己寫回）看到的版本」：`sync`／`pull` 以雲端 md5 `index.put`（`store.py:2109`，`mirror_one`）、寫回以新 md5 `index.put`。探針 I 實證：同步後 `index.md5 == mirror md5 == 當時雲端 md5`；雲端變了以後 `index.md5 ≠ 雲端 md5`。
- 另設 `<state>/synced-md5/<ULID>` 之類記錄要多一份狀態、多一組寫入時機（C-57／#610 的並行教訓），且和索引會漂移。
- 代價與限制（R-1）：索引被重建（#872 的自動重建、`Index` 升版）時，重建以 mirror 為準（`I＝M`），所以「mirror 被手動編輯過、索引剛重建、雲端沒動」會被當成「mirror 舊」而拒絕（fail-closed；使用者 `pull` 後重做編輯）。這是**保守的方向**。

### 3.3 為什麼不含路徑 D（outbox 條目的過期 base）

- D 的對象是**使用者已經寫好、正在等上傳**的新內容。拒絕後，條目留在 outbox，要怎麼收尾（fork 成新 session？要求先 pull 後合併？丟棄？）managed 的作法是 exit 7 加條目留 outbox，由人處理——對 unmanaged 全面採用等於把所有 unmanaged 變成 managed 的衝突語意。這是 #695 的範圍判斷，不是這個單的洞。
- A 方案的拒絕沒有這個問題：mirror push 本來就是「把這台的 mirror 推上去」，被拒後什麼都沒有遺失（mirror 還在，使用者可以先 `pull`、再決定）。
- 建議：**另開單**（c 級，決定 unmanaged 更新的衝突語意；候選：base 不符時走 managed 的 7＋保留條目，或自動 fork）。本單在決策清單記為「D 未覆蓋」（J-800-3）。

### 3.4 離線或查不到時：fail-open 還是 fail-closed

| 情形 | 今天 | 本設計 | 資料風險 |
|---|---|---|---|
| 列表／定向查詢**成功**，雲端 md5 在手 | 放行 | 依 §3.1 判斷表 | 如表 |
| 列表整個失敗（`isinstance(listing, StoreError)`，`cache.py:443-446`） | 已拒絕「連不上 Drive」，`unverified_if_seen` 對 managed 給 8 | 不變 | 無（沒上傳） |
| 定向查詢失敗（`look.there is None`，`cache.py:429-436`） | 已拒絕 | 不變 | 無 |
| `refuse_mirror` 內拿不到雲端 md5（`listed` 為 None 且 `gate` 的 look 失敗，unmanaged 回 `remote=None`，`lease.py:228-234`） | **放行**（接著 `drive.upload`；若上傳成功就是盲目覆寫） | **fail-closed：exit 8（`unverified`）**，不上傳（C-800-6） | fail-open：查詢失敗但上傳碰巧成功＝盲寫，有資料遺失風險；fail-closed：多一次「稍後重試」，沒有遺失 |
| 資料夾不在（`look.there is False`） | 放行（`--not-exist-upload` 的復活路徑，已有 `_push_back` 的守門） | 不變 | 沒有可被覆寫的版本 |
| 索引缺列 | （不適用） | fail-closed 7 | 見 §3.2 |

建議全部 **fail-closed**（J-800-4）：這些情形都沒有「舊蓋新」的合法需求，代價只是使用者重試或 `pull`。

### 3.5 TOCTOU（殘餘風險，如實記）

守門是「讀到雲端 md5 → 比對 → 上傳」，雲端沒有 compare-and-swap：從 `refuse_mirror` 讀到 R 到 `session.md` 真的上傳之間，另一台仍可能發布新版並被蓋掉。窗口大小：`_push_session_md_only`＝一次上傳（秒級）；`_push_chunked`＝先傳缺的段（可能數分鐘）再傳 `session.md`。managed 靠租約關掉這個窗口；unmanaged 沒有。
- 事後偵測已有：上傳後的「確認列表」比對 md5（`store.py:1979-1981`、`store.py:2059-2061`），但那只確認「我傳的到了」，不能還原被蓋掉的 V2'。
- 本設計**不加**傳前再查一次（會 +1 次 Drive 呼叫，與 #835／#870 方向相反）；窗口比今天的「完全沒檢查」小幾個數量級。**可選**（J-800-5）：只對 `_push_chunked` 且 `needed` 非空（長傳輸）的情形，在 `session.md` 上傳前再 `list_one` 一次——只多一次呼叫、只影響大 raw。建議先不做。

## 4. 契約（C-800-n）

測試共同做法：`tests/unit`，`env`（假 rclone）；「另一台」＝另一組 `AGORA_CACHE_DIR`／`AGORA_STATE_DIR`；本機 `store.sync(kick=False)`；整庫分支以 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 0)`；rclone 呼叫數讀 `calls.log`（沿用 `_deadline_744_world.calls`）。「雲端 md5」讀 `FAKE_REMOTE` 底下的 `session.md`。

| # | 契約（輸入 → 輸出／錯誤） | 轉紅點（改壞什麼會紅） |
|---|---|---|
| C-800-1 | **A1（略過分支）**：unmanaged、mirror＝V1、索引＝V1、雲端＝V2'、outbox 空 → `push session <id>`：exit **7**；雲端 `session.md` md5 仍是 V2'；mirror、outbox 不變；stderr 有 `agora-lease-conflict agora:<U> stale-base` marker（既有 C-8 形狀）與一行含 `agora pull session` 的說明 | 拿掉新判斷 → exit 0＋雲端變 V1（紅）；`stale-base` 改成別的碼 → exit 碼格紅 |
| C-800-2 | **A2（整庫分支）**：同 C-800-1，但 `DIRECTED_BATCH_MAX=0`（走 `listing`） | 只在略過分支加 → 此格紅 |
| C-800-3 | **合法編輯（E）**：mirror 在 sync 後被手動改過（M≠I）、雲端沒動（R＝I）→ push exit 0、雲端 md5＝mirror md5 | 判斷寫成「M≠R 一律拒絕」→ 此格紅（這是最重要的回歸格） |
| C-800-4 | **分叉**：mirror 被改過（M≠I）而且雲端也變了（R≠I）→ exit 7、雲端不變、mirror 不變 | 只看 `I＝M` → 分叉被放行（紅） |
| C-800-5 | **相同**：M＝R（雲端已是這一版）→ exit 0，**不上傳 `session.md`**（#810：`copy` 呼叫數 0）、不拒絕 | 把「相同」也拒絕 → 紅；去掉 #810 → 上傳數紅 |
| C-800-6 | **fail-closed（查不到）**：`refuse_mirror` 拿不到雲端 md5（`listed=None` 且定向查詢失敗；以 `monkeypatch` 替換 `store._directed_look` 回失敗的 `_Look`，直接呼叫 `store.push_mirror(..., listed=None)`）→ `LeaseError("unverified")`（exit 8 對應），**沒有任何上傳呼叫** | 失敗時放行 → 出現上傳呼叫（紅） |
| C-800-7 | **索引缺列**：unmanaged、M≠R、`index.md5(U) is None`（刪列）→ exit 7、雲端不變；`pull` 之後再 push → exit 0（M＝R no-op）或可正常編輯後推 | 缺列時放行 → 紅；缺列時 raise 非 `LeaseError` → 紅 |
| C-800-8 | **managed 不變**：managed（有 `lease.json`）、mirror≠雲端 → 仍是既有的 exit **8**（`unverified`，ARCH-799 P5），**不是 7**；managed 且 mirror＝雲端 → 放行（沿用 #695 既有測試，一字不改仍綠） | 把新判斷寫到 `managed` 之前 → managed 變 7（紅） |
| C-800-9 | **B 路徑（檢查後才 stage）**：略過分支、unmanaged、雲端＝V2'、mirror＝V1，迴圈中途另一行程 `stage` 了 V2（mirror 仍 V1；ARCH-799 P3 形狀）→ exit 7、雲端仍是 V2'、outbox 的條目還在 | 守門只在 `staged` 的快照上 → P3 形狀紅 |
| C-800-10 | **Drive 呼叫數**：C-800-3、C-800-5 的 `lsjson`／`copy` 次數與改動前**相同**（先量基準：A 略過分支 lsjson 2、整庫 3 是「被蓋」的情形，被拒時 ≤ 改動前）；C-800-1／2 被拒時 `copy`／`copyto` 次數＝0 | 加了額外的查詢 → 呼叫數格紅 |
| C-800-11 | **復活路徑不變**：`--not-exist-upload` 且雲端資料夾不在（rc=3）→ 照舊上傳（沿用既有測試）；雲端有檔 → 照舊拒絕 | 守門誤擋「不在」→ 紅 |
| C-800-12 | **D 未覆蓋（文件契約，不是測試）**：本單不改 outbox 條目對 unmanaged 的 base 行為；`decisions.md` D-800-1 寫明 D 未覆蓋與原因 | — |

測試的層級：全部單元層（`env` 假 rclone）；C-800-6 直接呼叫 `store.push_mirror` 並替換 `_directed_look`；C-800-9 用探針式注入（在 `cache.push` 迴圈中途呼叫 `_save`／`stage`，沿用 #799 測試的做法）。驗收門檻由 PM 定。

## 5. 精簡

- 砍掉：拿 lease 保護 unmanaged（選項 B）、新的 base 記錄檔、傳前再查（J-800-5，預設不做）、路徑 D 的修補（另單）、新的 exit 碼／marker（重用 `stale-base` 7）、新環境變數或旗標（沒有）。
- 重用：`lease.gate` 已帶出的 `remote`（零新呼叫）、`Index.md5`（`store.py:4148`）、`publish.REFUSED` 與 `cli` 的 7／8 對應、`LeaseError`。
- 估計：src 約 12 行（`publish.py`：判斷＋一句話術），測試約 200 行（C-800-1～11），`docs` 另計。
- 更小的案：只擋 `I≠R`（不分 E）會讓 C-800-3 的合法編輯被拒，破壞既有「編輯 mirror 後 push」，不選。

## 6. 風險

- **R-1 索引不可信時偏保守**：索引重建（#872）、`Index` 升版後，M≠R 一律拒絕（§3.2）；使用者 `pull` 後可繼續。沒有資料遺失，只可能多一次 `pull`。
- **R-2 TOCTOU**：§3.5，殘餘窗口；unmanaged 沒有租約。
- **R-3 `pull`／`sync` 覆蓋 mirror 的本機編輯**：拒絕之後提示使用者 `pull`，而 `pull` 會用雲端版本覆蓋 mirror——若 mirror 有尚未保存的手動編輯，這一步就是丟編輯。**這是既有行為**（今天 `sync` 也會），本單不改，但話術應提醒「先備份 mirror 的 session.md」（J-800-2 的文字範圍）。
- **R-4 與 G2（壓縮切換收尾）**：G2 收尾用 `push session --all`（drain **outbox**，README「push session --all」），不經 `refuse_mirror`；本單不改它。G2 若另有「對特定 id 的 mirror push」才會被擋，且拒絕的後果是 exit 7（呼叫方須把它當成「雲端較新，不要刪舊容器」，與 README 呼叫順序一致）。**MLP 側未驗**：是否有人在切換流程裡對 id 呼叫 `push session <id>`（而不是 `--all`）。
- **R-5 報告不實（P1）**：路徑 B 在雲端＝mirror 的情形，push 回報成功而 outbox 的新版尚未上傳。不是資料遺失；另單（J-800-6）。
- **R-6（未驗）**：真 Drive 上索引 md5 與列表 md5 的格式一致性（假 rclone 以 md5 hex 實測一致；真 Drive 的 `lsjson --hash` 在 `_listing_with_md5` 已是同一份資料，推論一致，未驗）。

## 7. PM 要定的點

| # | 問題 | 建議 |
|---|---|---|
| J-800-1 | 方案：A（索引 md5 當 base，只動 mirror push）／B（lease）／C？ | **A** |
| J-800-2 | 拒絕的 exit 碼與話術：重用 `stale-base`（7），mirror push 專用一行（含 `agora pull session`、提醒備份 mirror 的 `session.md`）？ | 是 |
| J-800-3 | 路徑 D（outbox 條目對 unmanaged 的過期 base，含 `import --session` 與背景上傳器）：本單不含，另開 c 單決定衝突語意？ | 是（另開；本單不做） |
| J-800-4 | 索引缺列／拿不到雲端 md5 時 fail-closed（7／8）？ | 是 |
| J-800-5 | 長傳輸（`_push_chunked` 且 `needed` 非空）在 `session.md` 上傳前再查一次（+1 呼叫）？ | 先不做 |
| J-800-6 | 路徑 B 的「報告不實」（回報成功但 outbox 版本未上傳）另單？ | 另開 d |

## 8. PR 切分與總圖／決策清單

- 單一 PR（agora）：`src/agora/publish.py`（約 12 行）、`tests/unit/test_push_stale_mirror_800.py`（新；第一行 `import _guard`）、README 的 `push session` 段（一句：unmanaged 的 mirror push 遇雲端較新會 exit 7；`pull` 後再試）。契約對照表放 PR 說明。
- `docs/architecture/overview.md`：不改（沒有新模組、公開介面或依賴方向）。
- `docs/architecture/decisions.md`：本設計同一個 commit 加 D-800-1（草稿，狀態「設計 v1，待複審」）。
- #695 的 J-695-24 修訂範圍：PR 說明列出原文（`publish.py` 模組說明「Every other session takes the existing path unchanged…a mirror push of an edited mirror … behaves exactly as on main」）與新文（編輯過的 mirror 仍照舊；雲端已變的 mirror 被拒）。
