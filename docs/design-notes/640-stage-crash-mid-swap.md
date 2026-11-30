# #640：`stage` 中途被殺（`.old-`＋`.tmp-`）時，「還沒上傳」要看得到

- 單：#640（d，架構師必經）。設計由架構師寫（**作者模式**）：架構師不審自己的設計，要由非作者照第 9 節的架構清單審過才算核准。
- 依據的程式現況：main `041280e`。**行號以這個 commit 為準**；引用的程式原樣照抄，省略處用 `…`。
- 版本：**v1**（2026-11-30）。狀態：設計提案，等非作者審查。
- 寫法：讀碼＋本席在 worktree 的暫存探針（`tests/unit/test_probe_640.py`，六個 pytest 測試、涵蓋 P640-1～P640-8 的觀察，跑完刪除、未 commit；結果見 1.3）。假 rclone；沒有連真的 Drive；沒有跑真的 `continue` agent。另在 `041280e` 上**原樣**跑了第 6 節列出的既有測試（結果見該節）。
- 結論先講：
  1. **F1 成立，會丟掉未確認的本機版本**（1.1～1.3）：`stage` 在 `folder.rename(old)` 與 `tmp.rename(folder)` 之間被殺，`outbox/<ULID>` 不在、`.old-` 與 `.tmp-` 都在；`_restorable_old`（`store.py:1203`）因 `.tmp-` 在而不認 `.old-`，`waiting_ulids` 不含這個 id。`pull` 與 `sync` 都會因此把 Drive 的舊版裝進 mirror／索引；下一次寫回再刪掉 `.old-` 與 `.tmp-`。
  2. 修法在 `store.py` **一個地方**：讓 `waiting_ulids`／`_restorable_old` 認得這個形狀；用 staging 檔的 `flock` 區分「進行中的 stage」與「崩潰殘骸」；`stage` 開頭先放回殘骸。`pull`、`sync`、TUI、提醒、上傳都跟著同一個定義走，不另寫第二套（2.4）。
  3. **F2 不改**：`_waiting` 與 `mirror_one` 之間的競態留下；後果是 mirror／索引暫時是 Drive 舊版，上傳與下一次 sync 補回，沒有資料遺失（3.1）。
  4. **F4 不改**：`outbox/.bad` 的隔離版本不是可上傳的版本，不計入 `waiting_ulids`；pull 會裝入 Drive 舊版，隔離版本仍在 `.bad`（3.2）。
  5. 一個實作 PR（7）；主 spec 不改（`session-sync:463` 已經把 `.old-`／`.done-` 寫進第一類，pull 的條文說「在 outbox」，`:78`）。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版：F1 的重現、呼叫端清單、修法選項 (a)(b)(c)、F2／F4 結論、C-1～C-11、測試清單、PR 切分、D-51 |

## 1. 現況與重現

### 1.1 F1 的形狀

`stage` 用兩個 rename 把新版本換進 outbox（`src/agora/store.py:1095-1101`，原樣）：

```python
        # Swap in whole, so a crash never leaves an outbox entry without session.md
        # (C4): the old entry is renamed aside, the new one moved in, then the old removed (R6).
        shutil.rmtree(old, ignore_errors=True)
        if folder.exists():
            folder.rename(old)
        tmp.rename(folder)
        shutil.rmtree(old, ignore_errors=True)
```

`folder.rename(old)` 與 `tmp.rename(folder)` 之間，磁碟上是：`outbox/<ULID>` 不存在、`.old-<ULID>` 是**前一版完整 entry**（還沒被 Drive 確認）、`.tmp-<ULID>` 是這次 stage 已寫完的新版（`session.md` 在 `:1091` 寫入、`:1094` fsync 之後才進到 swap）。行程在這時被殺（`os._exit`／SIGKILL 沒有例外處理），就留下這個形狀。

`_restorable_old`（`:1194-1205`，原樣）：

```python
def _restorable_old(paths: Paths) -> dict[str, Path]:
    """`.old-<ULID>` with no `outbox/<ULID>` and no stage in flight (`.tmp-<ULID>`): {ULID: folder}.

    What a `stage` that crashed between its two renames leaves - the previous complete entry.
    `outbox_ulids` puts these back; a read-only caller (`outbox_folders`) only names them."""
    found = {}
    if paths.outbox.exists():
        for old in paths.outbox.glob(".old-*"):
            ulid = old.name[len(".old-"):]
            if not (paths.outbox / ulid).exists() and not (paths.outbox / f".tmp-{ulid}").exists():
                found[ulid] = old
    return found
```

`.tmp-` 在時，這個函式不認 `.old-`；`outbox_ulids`（`:1208-1214`，原樣）也就不會把它放回：

```python
def outbox_ulids(paths: Paths) -> set[str]:
    """The ULIDs waiting in the outbox. Never touches the upload lock (T3-sec3 R6)."""
    if not paths.outbox.exists():
        return set()
    for ulid, old in _restorable_old(paths).items():
        old.rename(paths.outbox / ulid)   # a stage crashed mid-swap: keep the previous complete entry
    return {p.name for p in paths.outbox.iterdir() if p.is_dir() and not p.name.startswith(".")}
```

`waiting_ulids`（`:1250-1257`，原樣）是「還沒被 Drive 確認」的唯一定義；它等於 `outbox_ulids` 加上上傳者認領中的 `.done-`（`_set_aside`，`:1236-1247`）：

```python
def waiting_ulids(paths: Paths) -> set[str]:
    """Everything not yet confirmed on Drive: the outbox plus what was set aside (K1).

    For the commands that do not send - starting the uploader, the reminders, sync
    keeping its hands off the mirror. The ones that send hold the lock, put the set-aside
    ones back first, and use `outbox_ulids`.
    """
    return outbox_ulids(paths) | set(_set_aside(paths))
```

所以在這個形狀，`waiting_ulids` 回空集合；`.old-` 裡那一版對所有讀者都不存在。

### 1.2 為什麼這會丟資料：pull 與 sync 兩條路

**pull**：`_pull_agora` 在動 mirror 之前問 `_waiting`（`src/agora/cache.py:260-266`，原樣）：

```python
    if _waiting(paths, ulid):
        # What is in the outbox is newer than anything on Drive: pulling would put
        # the older copy in the mirror and the session would go backwards (S2-7).
        # `waiting_ulids` also counts the `.done-` an uploader has set aside to
        # compare, which is the same "not on Drive yet" (design #613).
        _line(f"{ulid} 還沒上傳，不覆蓋本機這一份")
        return
```

`_waiting` 就是 `ulid in store.waiting_ulids(paths)`（`cache.py:216-225`）。這個形狀判 false 之後，`mirror_one`（`store.py:1502-1513`）看到 mirror 的 md5 與列表不同就下載 Drive 的舊版，並用舊列表的 md5／header／body `index.put` 蓋掉索引列（完整引用見 #613 的設計 1.4；`store.py:1503-1504`、`:1509-1513`）。

**sync**：`_local_ahead`（`store.py:3305-3307`，原樣）：

```python
    if ulid in guard or index.md5(ulid) != before.get(ulid):
        return True
    return ulid in waiting_ulids(paths)
```

`sync` 的 guard 也是 `waiting_ulids`（`:3348`），changed 迴圈在下載之後問 `_local_ahead`（`:3426-3433`）。這個形狀不在 guard、也不在 `_local_ahead` 的當下判斷，sync 就下載 Drive 舊版並 `index.put`；`_index_outbox`（`:1351-1362`）用的 `outbox_ulids` 也不認 `.old-`，所以沒有把本機版本補回。

**下一次寫回**：`stage` 一開始 `shutil.rmtree(tmp)`（`:1042`），swap 前 `shutil.rmtree(old)`（`:1097`），swap 後再 `rmtree(old)`（`:1101`）。`.old-` 與 `.tmp-` 都會被刪掉；如果 mirror／索引已被 pull 或 sync 換成 Drive 舊版，那一版就沒有任何地方留著。

### 1.3 探針（本席自己跑）

暫存檔 `tests/unit/test_probe_640.py`（跑完刪除，未 commit），假 rclone、`tests/conftest.py` 的 `isolated_home`；`uv run pytest tests/unit/test_probe_640.py -q -s` 六個 pytest 測試全過，涵蓋下表 P640-1～P640-8 的觀察。真實中斷用子行程：在 `pathlib.Path.rename` 的包裝裡，`folder.rename(old)` 一完成就 `os._exit(9)`。

| 案例 | 造法 | 結果 |
|---|---|---|
| P640-1 真殺 | v0 在 Drive 並 pull 進 mirror；`stage`＋`remember` 寫 v1（outbox 與 mirror／索引都是 v1）；子行程 stage v2 並在 `folder→.old-` 之後 `os._exit(9)` | exit 9；`outbox/<ULID>` 不在、`.old-` 與 `.tmp-` 都在；`waiting_ulids(paths)` 是 `set()`；`cache._waiting(paths, ulid)` 是 `False` |
| P640-2 pull | 承 P640-1，`cache.pull(paths, [ulid], {})` | 回 `(1, 0)`；stderr 只有 `pull 1/1`，沒有「還沒上傳」；mirror 與索引的 md5 都是 Drive v0；v1 的內容只剩 `.old-/session.md` |
| P640-3 下一次寫回 | 承 P640-2，再 `store.stage` 一次 | `.old-`、`.tmp-` 都被刪；搜尋整個 state 目錄找不到 v1 的內容 |
| P640-4 修法方向 | 承 P640-1，把 `_restorable_old` 的 `.tmp-` 條件拿掉（只此一處的替身） | `waiting_ulids` 含這個 id，且把 `.old-` 放回 `outbox/<ULID>`；pull 回 `(1, 0)`、印 `<ULID> 還沒上傳，不覆蓋本機這一份`；mirror／索引仍是 v1；`.tmp-` 留著，下一次 stage 換成 v3 後才消失 |
| P640-5 進行中的 stage | 手造 `.old-`（v1）＋`.tmp-`（v2），把 `.old-` 放回 `outbox/<ULID>`，再 `tmp.rename(folder)` | `OSError`（`rename(2)` 不能用非空目錄覆蓋非空目錄）；證明直接放寬會打斷進行中的 stage |
| P640-6 sync | 承 P640-1，`store.sync(paths, throttle=False)` | 沒有 stderr；mirror 與索引被換成 Drive v0；v1 只剩 `.old-` |
| P640-7 F2 | v0 在 Drive、pull 進 mirror；在 `store.mirror_one` 入口先做另一行程的 `stage`＋`remember`（v1），再呼叫真的 `mirror_one` | pull 回 `(1, 0)`；mirror 與索引是 Drive v0，outbox 仍有 v1；之後 `upload_batch`＋`store.sync` 把 mirror／索引補回 v1 |
| P640-8 F4 | v1 的 `session.md` 改成壞內容；`upload_batch` 隔離到 `outbox/.bad/<ULID>`；pull | `waiting_ulids` 不含；pull 回 `(1, 0)`、裝入 Drive v0；`.bad/<ULID>/session.md` 仍在（壞掉的 v1 沒有消失） |

第 6 節的既有測試在同一棵樹 `041280e` 上原樣跑過（116＋301 passed）。#638 的非作者審查報告（`REPORT-638-design-review.md`）的 F1、F2、F4 與這裡的結果一致；本節的數字是本席重跑的。

### 1.4 所有讀 `waiting_ulids`／`_restorable_old` 的呼叫端，與它們在這個形狀下的行為

「這個形狀」＝`outbox/<ULID>` 不在、`.old-`（前一版）與 `.tmp-`（這次 stage）都在、沒有 live stage。行號以 `041280e` 為準。

**(A) 直接讀 `waiting_ulids`**

| 呼叫端 | 它問什麼 | 現在（F1 形狀） | 修好後 |
|---|---|---|---|
| `store.outbox_count`（`store.py:1136-1137`）→ `main` 的提醒（`cli.py:3383`）、`cmd_delete` 收尾要不要起上傳器（`cli.py:2973`） | 有幾筆未上傳 | 0：不提醒、不起上傳器 | 1：印 `outbox 有 1 筆未上傳`；放回後上傳器可送前一版 |
| `store.kick_uploader`（`store.py:3188`） | 要不要起背景 | 不啟動 | 啟動；背景的 `outbox_ulids` 放回並上傳 |
| `store._local_ahead`（`store.py:3297-3307`） | sync 這一輪可不可以動這個 id | false：sync 可下載、可 `index.put` | true：sync 不丟、不蓋 |
| `store.sync` 的 guard（`:3348`）、中途的 `staged`（`:3459`）、`unlink` 條件（`:3430`）、提醒（`:3356`） | 這一輪開始／當下在不在等待 | 不在：進 `changed`，下載 Drive 舊版 | 在：這一輪不比對、不下載；`staged` 含它；mirror 與索引由 `_index_outbox` 補回 |
| `tui.agora_rows`（`tui.py:106`） | 雲端欄 | 顯示「雲端有」（索引有列） | 顯示「未上傳」 |
| `cli._lost_in_cloud`（`cli.py:343`） | 是不是本機還沒上傳的（不是別台刪的） | waiting false；`never_confirmed` 為 true 但 `and` 不成立。Drive 有舊版時單查說還在，所以不刪；Drive 沒有它時，可能單查＋列表都說沒有 → 回 `True`（lost），`_write_target` 走 rescue／mint、`_refuse_if_gone` 拒絕 | 若 `.old-` 沒有 `.update`（真正從未確認）→ 直接回 `False`（ours）、不單查；若 `.old-` 有 `.update`（本來就是既有 session 的更新）→ 照原本路徑（單查），因為 `never_confirmed` 是 false |
| `cli.cmd_search`（`cli.py:498`） | 列的「未上傳」標記 | 不加標記 | 加標記 |
| `cli._staged_as`（`cli.py:1345-1352`） | 有沒有只 staged 的 rescue | `waiting_ulids` 不含，看不到；就算看到，`outbox/<ULID>` 與 `.done-` 都不在，`read_entry` 的 `OSError` 被吞 | `waiting_ulids` 放回 `outbox/<ULID>` 後讀得到 |
| `cli._wait_target_settled`（`cli.py:2129`、`:2139`） | 目標的上傳還在不在跑 | 立即 return，不等 | 等上傳／收尾（並可能起背景） |
| `cli` 的週期寫回（`cli.py:1864`） | `saved is None` 時怎麼說 | `outbox_ulids` 不含 → 說「沒有新內容」 | 說「上傳未完成」並起背景 |
| `cache._waiting`（`cache.py:216-225`）→ pull 的三處（`cache.py:172-173`、`:239-241`、`:260-266`） | pull 可不可以動這個 id | false：覆蓋／刪除／算 skip | true：拒絕覆蓋、拒絕 `--not-exist-delete`、統計算 pulled |

**(B) 經 `outbox_ulids`／`outbox_folders`（也就是 `_restorable_old`）**

| 呼叫端 | 現在（F1 形狀） | 修好後 |
|---|---|---|
| `store.upload_batch`（`store.py:2290`） | `outbox_ulids` 不含，前一版不送上 Drive；`.tmp-` 也不送（dot 名） | 放回前一版並上傳；`.tmp-` 仍不上傳 |
| `store._index_outbox`（`:1357`） | 不含，不 `remember` 前一版 | 放回並 `remember`，mirror／索引回到前一版 |
| `store.outbox_folders`（`:1217-1233`）→ `migrate.outbox_legacy`（`migrate.py:248`）、`store.seen_current`（`:1707`） | 不含 `.old-`；`seen_current` 不會因 outbox 退回完整同步（Drive 內容不同時仍會退） | 含 `.old-`（唯讀、不 rename）；`seen_current` 一定退回完整同步；`migrate` 把它算成 outbox 的 entry |
| `cli._uploaded`（`cli.py:288`） | `outbox_ulids` 不含；這個呼叫在剛寫完的 id 上，stage 已把殘骸換掉，正常不涉及 | 若剛寫完的 id 仍是殘骸，`outbox_ulids` 放回後會讓它算未完成；正常路徑不涉及 |
| `cli` 週期寫回的 `saved is None` 分支（`cli.py:1864`） | 不含 → 說「沒有新內容」 | 含 → 說「上傳未完成」 |
| `background._waiting`（`background.py:47`） | 不含 → 背景可能判斷「沒有東西」而結束 | 含 → 放回並送前一版；「同一組失敗」的判斷看得到這一筆 |

`store.never_confirmed`（`:1551-1573`）不經 `_restorable_old`，它自己已經把 `.old-` 當成 entry（`if not folder.is_dir(): folder = paths.outbox / f".old-{ulid}"`），所以這個形狀下它回答的是前一版有沒有 `.update`；本設計不動它。

### 1.5 F2：檢查與下載之間的競態

`_pull_agora` 的 `_waiting` 回答 true／false 之後，到 `mirror_one` 下載、`index.put` 之間沒有再檢查（`cache.py:260-270`；`mirror_one` 的 `store.py:1502-1513`）。若另一行程在這個空檔 `stage`＋`remember` 了 v1，pull 仍會用 Drive 的 v0 蓋掉 mirror 與索引。P640-7 重現：pull 之後 mirror／索引是 v0、outbox 有 v1；`upload_batch` 把 v1 送上 Drive、下一次 `store.sync` 把 mirror／索引補回 v1。審查報告 P6／P6b 的結果相同。沒有資料遺失；暫時的舊版在下一次 sync 前可能被 `_write_target` 讀到（審查的推論，**未驗**）。

### 1.6 F4：`outbox/.bad` 的隔離版本不算等待

`upload_batch` 讀不懂一個 entry 時把它移到 `outbox/.bad`（`store.py:2290-2297`；`quarantine` `:2805-2812`）。`.bad` 不在 `waiting_ulids`（它只加 `outbox_ulids` 與 `_set_aside`），所以 pull 會把 Drive 舊版裝進 mirror／索引。P640-8 重現：`.bad/<ULID>/session.md` 還在（壞掉的 v1 沒有消失），mirror／索引是 Drive v0。`main` 每個指令都會用 `store.bad_count`（`:2800-2802`）印 `有 N 筆壞檔放在 …/.bad，請檢查`（`cli.py:3390`）。

## 2. 修法選項與建議

### 2.1 選項 (a)：放寬 `_restorable_old`，`.old-` 在 `.tmp-` 存在時也算

**做法**：`outbox/<ULID>` 不存在時，`.old-` 算「還沒確認」，**除了** `.tmp-<ULID>` 是一個進行中 stage 的 staging 目錄。怎麼分：

- `stage` 在 swap 之前，對 `.tmp-<ULID>/session.md` 取 `fcntl.flock(LOCK_EX)`，一直持有到 swap 完成（`tmp.rename(folder)` 之後）；行程死掉（含 SIGKILL）由核心放掉。
- `_restorable_old` 看到 `.old-`、`outbox/<ULID>` 不在、`.tmp-` 在時，開 `.tmp-/session.md` 試 `LOCK_EX | LOCK_NB`：
  - 取得 → 沒有 live owner → 是崩潰殘骸 → `.old-` 算 waiting（`outbox_ulids` 放回）。
  - 取不到（被持有）→ 進行中的 stage → 不算、不動。
  - 開不到／沒有 `session.md`（例如空 `.tmp-`）→ **當成進行中**（不能證明是殘骸就不動）。真正的「兩個 rename 之間」一定有 `session.md`：它在 `:1091` 寫、`:1094` fsync，才進 swap；所以這個保守規則不會漏掉真的殘骸。

**為什麼這是安全的**：`.old-` 只可能在 `folder.rename(old)` 之後出現，而那時 stage 已經持有鎖（鎖在 `shutil.rmtree(old)`／rename 之前取）。所以讀者看到 `.old-` 時，要嘛鎖被 live stage 持有（不動），要嘛行程已死（放回）。沒有「`.old-` 在、鎖還沒取」的窗口。

**取捨**：
- 只動 `store.py`；沒有新狀態檔、沒有新公開名、沒有新設定。`fcntl` 已經是依賴。
- `waiting_ulids` 每問一次，對每一個 `.old-`＋`.tmp-` 多做一次開檔＋flock；這個形狀很少，成本可接受。
- 檔案系統不支援 flock 時（`flock` 丟 `OSError`），stage 照常寫、讀者一律當成進行中：回到今天的行為（F1 仍在）。這是降級，不是新的失敗。
- 同一 ULID 的並行 `stage` 本來就共用 `.tmp-<ULID>`、今天也沒有 writer 鎖；本設計只加「讀者判別」的鎖，不是 writer mutex，並行 stage 的既有風險不變（R-2）。

### 2.2 選項 (b)：改 `stage` 的 rename 順序或做法，不留這個形狀

- **只換順序**：`tmp.rename(folder)` 之前一定要先把 `folder` 移走（`rename(2)` 不能用非空目錄覆蓋非空目錄）；任何兩步 swap 都有一個「`.old-` 在、`outbox/<ULID>` 不在」的窗口。
- **先刪 `folder` 再 rename**：窗口變成「`folder` 不在、`.old-` 也不在」，前一版在窗口中被刪掉，比現在更糟。
- **原子交換**：Linux 的 `renameat2(RENAME_EXCHANGE)` 可以一次換兩個目錄，但只有 Linux；這個 CLI 也要在 macOS 跑。改成 symlink＋版本目錄（`outbox/<ULID>` 指到版本）可以把 swap 變成一次 `os.replace`，但所有讀 outbox 的程式（上傳、rclone、migrate、TUI）都要改，是介面層級的改動，不是這個 d。
- **讀者放回＋`stage` 重試**（不取鎖的變體）：讀者把 `.old-` 放回、stage 的 `tmp.rename(folder)` 遇到非空目錄就重試一次。P640-5 已證明直接放回會讓 live stage 的 rename 失敗；重試可以救，但正確性依賴「重試時沒有第二個讀者再放回」，而且是在最敏感的寫回路徑加回圈。比 (a) 難驗、也難在審查時說清楚。

**取捨**：不留形狀最乾淨，但在現有 layout 下做不到；做得到的方式（symlink／版本目錄）超出這張 d 的範圍。

### 2.3 選項 (c)：其他

- **只改 pull**（在 `_waiting` 另外看 `.old-`＋`.tmp-`）：sync 有同一個洞（P640-6），而且會變成 pull 與 sync 各一套判斷，違反「同一份判斷只定義一處」。不做。
- **只計入、不修復**（`waiting_ulids` 認得形狀，但 `outbox_ulids` 不放回）：pull 會拒絕，但上傳器沒有東西可送；一個永遠清不掉的「1 筆未上傳」會讓每個指令都提醒、每次都 kick 一個不能前進的上傳器，`_index_outbox`／`_staged_as` 也假設 entry 在 `outbox/<ULID>` 或 `.done-`。不做。
- **全域 stage 鎖**（`state/stage.lock`，只包住兩次 rename）：可以，但多一個跨行程序列化點與一個狀態檔；每個 ULID 的 staging 檔本身就能當標記，較細也較少。不做（若之後發現檔案 flock 在這個環境不可用，這是退路）。
- **比 mtime／pid**：mtime 分不出「進行中」與「剛崩潰」；pid 會重用。不做。
- **`.bad` 計入 waiting**（F4）：見 3.2。不做。
- **pull 與寫回共用一把鎖**（F2）：跨行程鎖是 D-43 R-1／D-49 R-1 同一個取捨，不在這張。不做。

### 2.4 建議與完整改動清單

**建議 (a)**：把 live 判別放在 staging 檔的 flock 上，`_restorable_old` 認得殘骸，`stage` 開頭先放回殘骸，`outbox_ulids` 的放回容許輸掉 race。**完整的改動清單只在這裡寫一次**（其他節只指回這張表）；行號以 `041280e` 為準：

| # | 位置 | 現在 | 改成 | 影響 |
|---|---|---|---|---|
| 1 | `stage` 開頭（`store.py:1037-1043`，`rmtree(tmp)` 之前） | 直接清 `.tmp-`；`.old-` 留到 swap 的 `rmtree(old)` | 若 `outbox/<ULID>` 不在、`.old-` 在、而且 `.tmp-` 不是 live（下面 #3 的判別）→ 先把 `.old-` 改名回 `outbox/<ULID>`；若改名輸掉 race（`folder` 已在）就照常繼續，其他失敗就丟出（不動 `.tmp-`／`.old-`） | 下一次寫回以未確認的前一版為「被替換的 entry」；不會先刪掉它 |
| 2 | `stage` 的 swap（`store.py:1094-1101`） | 直接 rename | 在 `_fsync_dir(tmp)` 之後、`shutil.rmtree(old)` 之前，開 `tmp/session.md` 取 `LOCK_EX`（拿不到就照舊、不標記），持有到 swap 完成（`finally` 關掉）；在 `folder.rename(old)` 之後加 `_fault("between-swap-renames")` | 讓讀者分得出 live stage；測試可以在兩個 rename 之間真的 `os._exit(137)` |
| 3 | `_restorable_old`（`:1194-1205`）＋一個模組私有判別 | `not (outbox/ulid).exists() and not (outbox/.tmp-ulid).exists()` | `not (outbox/ulid).exists()`，而且（沒有 `.tmp-`，或 `.tmp-/session.md` 的 `LOCK_EX\|LOCK_NB` 取得） | 殘骸 `.old-` 算 waiting；live stage 不動；空／讀不到的 `.tmp-` 當 live（保守） |
| 4 | `outbox_ulids`（`:1208-1214`） | `old.rename(...)` 失敗就丟 | 輸掉 race（改名後 entry 已在，或 `.old-` 已不在）就吞；其他 `OSError` 照舊丟 | 兩個讀者同時放回、或 stage 剛好完成時，讀者不因 `FileNotFoundError`／`ENOTEMPTY` 失敗 |
| 5 | 三個 docstring（`stage`、`_restorable_old`、`outbox_ulids`） | 說 `.tmp-` 一律代表進行中 | 說「live stage 由 staging 檔的 flock 表示；殘骸會放回」 | 只改文字；不列入契約 |

**同一個判斷只有一處**：`_restorable_old` 是唯一決定「這個 `.old-` 算不算 waiting」的地方；它與 #3 的判別只寫一次，`stage` 的 #1 用同一個判別（對自己的 ULID），不另寫。`waiting_ulids` 的定義不變（仍是 `outbox_ulids | _set_aside`），所以 pull、sync、TUI、提醒、上傳全部走同一份。

**不做的事**（不在這張）：
- 不改 `cache.py`（`_waiting` 與 pull 的三處都不動；`_waiting` 的 docstring 已經說 `.old-` 是 crashed stage 留下的，仍然正確）。
- 不改 `store.mirror_one`、`store.sync` 的演算法、`_local_ahead`、`_index_outbox`、`_set_aside`、`never_confirmed`、push 的三處 outbox 判斷。
- 不改主 spec（`openspec/specs/session-sync/spec.md:463` 的第一類已經寫「`.old-`／`.done-`」；`:78` 的 pull 說「在 outbox」）。
- 不加新公開名、新模組邊、新狀態檔、新設定。
- 不改 `.bad`（F4）與 `_waiting` 到 `mirror_one` 之間（F2）。

## 3. F2、F4 的結論

### 3.1 F2：不改

**理由**：這是「檢查之後、下載之前」的競態；要消除得讓 pull 與寫回共用一把跨行程鎖（或下載到暫存檔、套用前再驗一次，仍然有同樣的窗）。後果是**暫時的**：v1 還在 outbox，上傳確認後下一次 sync 把 mirror／索引補回（P640-7；審查 P6b）。沒有資料遺失；與 D-43 R-1、D-49 R-1 同一個取捨。若之後要修，改的是「用舊列表判 raw／套用」的整個問題，不是 #640 的 waiting 定義，另開單。

**後果（照實）**：在上傳與下一次 sync 之前，mirror／索引是 Drive 舊版；`continue` 的 `_write_target` 若在這段期間讀索引 header，可能用舊 header 判 raw（審查的推論，**未驗**）。`pull` 的統計仍是 `(1, 0)`（它下載了東西）。

### 3.2 F4：不改

**理由**：`.bad` 是「讀不懂、不能送」的隔離區，不是「還沒確認上傳的可送版本」。把它計入 `waiting_ulids` 會：(1) 讓 sync 的 guard 永遠跳過這個 id，Drive 之後有好的新版本也收不到；(2) 讓每個指令都說「1 筆未上傳」、每次 kick 一個不能處理它的上傳器；(3) 讓 TUI 永遠顯示「未上傳」。這些比「pull 裝入 Drive 舊版」更糟。隔離版本沒有消失（`.bad/<ULID>`），`bad_count` 每個指令都提醒（`cli.py:3390`）；要救的人可以從 `.bad` 取回。

**後果（照實）**：pull 會把 Drive 舊版裝進 mirror／索引；本機的壞版本仍在 `.bad`，不再待上傳。若 PM 要「pull 遇到 `.bad` 要拒絕並說明」，那是一條新規則與新訊息，另開 d；本設計不做。

## 4. 契約

用語：
- **殘骸**：`outbox/<ULID>` 不在、`.old-<ULID>` 在，而且 `.tmp-<ULID>` 不存在或它的 `session.md` 可以取得 `LOCK_EX | LOCK_NB`（沒有 live owner）。
- **進行中的 swap**：`stage` 已經對 `.tmp-<ULID>/session.md` 持有 `LOCK_EX`，而且 `folder.rename(old)` 已發生（所以 `.old-` 在、`outbox/<ULID>` 不在）。
- 「等待中」＝ `ulid in store.waiting_ulids(paths)`，仍是唯一定義。

| # | 契約 |
|---|---|
| C-1 | 殘骸存在時 → `_restorable_old` 回這個 ULID、`waiting_ulids` 含它；`outbox_ulids` 把 `.old-<ULID>` 改名回 `outbox/<ULID>`（內容不變），`.tmp-<ULID>` 不動。**拒絕情境**：`.tmp-` 存在但它的 `session.md` 被 live stage 持有、或開不到（含空 `.tmp-`）→ 不當殘骸、不改名、`waiting_ulids` 不含（降級為今天的行為）。 |
| C-2 | 進行中的 swap 時，任何 `waiting_ulids`／`outbox_ulids`／`outbox_folders` 呼叫都不得移動 `.old-` 或 `.tmp-`；該 stage 的 `tmp.rename(folder)` 要成功；stage 返回後 `outbox/<ULID>` 是新版、`.old-` 不在。**拒絕情境**：若 stage 在取鎖之前就被殺（`.old-` 還沒出現）→ 沒有殘骸可判，下一次 stage 自己清 `.tmp-`（既有行為）。 |
| C-3 | 殘骸存在時，第一次 `stage`（在它自己 `rmtree(tmp)` 之前）把 `.old-` 放回 `outbox/<ULID>`；若放回輸掉 race（`outbox/<ULID>` 已在）就照常繼續。這一步之後，該次 stage 的 swap 以放回的前一版為被替換的 entry（不是先刪掉它）。若這個 stage 在 swap 前失敗，前一版回到 `outbox/<ULID>`、`.tmp-`／`.old-` 不留（既有例外處理）。若它在自己的兩個 rename 之間被殺，留下的仍是殘骸（C-1）。**拒絕情境**：放回 rename 丟 `OSError` 而且 `outbox/<ULID>` 仍不在 → `stage` 在刪任何東西之前丟出；殘骸原樣留著。 |
| C-4 | 殘骸存在、Drive 列表有這個 id 而且 `session.md` 的 md5 與本機索引列不同 → `pull` 不呼叫 `mirror_one`／`ensure_raw_file`／`index_file`、不呼叫 `Drive.download`、不寫索引列、不刪 mirror；mirror 與索引列保持呼叫前的前一版；stderr 恰一行 `<ULID> 還沒上傳，不覆蓋本機這一份`（`pull k/N` 照舊）；回傳 `(1, 0)`；結束碼 0。**拒絕情境**：`_waiting` 回答 false 之後才形成殘骸（F2 類）、或列表是舊的（D-49 R-2）——這一條看不到。 |
| C-5 | 殘骸存在、Drive 列表沒有這個 id、`pull --not-exist-delete` → 不呼叫 `forget_local`、不呼叫 `really_gone`；索引列與 mirror 都在；stderr 恰一行 `<ULID> 還沒上傳，不能刪`；結束碼 0。**拒絕情境**：同 C-4。 |
| C-6 | 殘骸存在 → `sync` 的 `guard` 含這個 id（`waiting_ulids` 會把它放回）；這一輪不比對、不下載、不說「還沒寫完」、不把它當「雲端沒有」的候選；`_index_outbox` 用放回的 entry `remember`，結束時 mirror 的 `session.md` 與索引列同版（前一版）。若殘骸在 guard 之後才形成（sync 中途）：`_local_ahead` 的當下 `waiting_ulids` 會含它；即使已下載，`_index_outbox` 在迴圈之後把前一版寫回。**拒絕情境**：`remember` 讀不到前一版的 `session.md`（不是這個形狀的預期；既有 `_index_outbox` 的 `except` 會跳過，mirror／索引可能停在 Drive 版）。 |
| C-7 | 殘骸存在 → `outbox_folders` 回這個 ULID（entry 指到 `.old-<ULID>`），**不 rename**、不改任何檔名；`migrate inventory` 的 `outbox_legacy` 因此讀到前一版的 header。`outbox_folders` 的集合與 `waiting_ulids` 對這個形狀相同。**拒絕情境**：`.tmp-/session.md` 開不到 → 兩者都不含（與 C-1 的保守規則一致）。 |
| C-8 | 殘骸存在 → `upload_batch` 的 `outbox_ulids` 放回並送前一版；確認成功後 entry 離開 outbox；`.tmp-<ULID>` 不上傳（dot 名）也不被刪，留到下一個同 ULID 的 `stage`。**拒絕情境**：上傳失敗（離線、段不齊）→ 既有行為：entry 留在 outbox、下一次再送。 |
| C-9 | `outbox_ulids` 的放回 rename 輸掉 race（另一個讀者已放回、或 live stage 剛好完成）時，不丟例外；回傳的集合反映呼叫當下 `outbox/` 的內容。其他 `OSError`（例如權限）照舊往上丟。**拒絕情境**：無法用「entry 已在或 `.old-` 已不在」解釋的錯誤 → 丟出，與現在相同。 |
| C-10 | 範圍：只動 `src/agora/store.py`（第 2.4 節的五項）與新測試檔；`cache.py`、`mirror_one`、`sync` 的演算法、`_local_ahead`、`_index_outbox`、`_set_aside`、`never_confirmed`、push 的三處 outbox 判斷與主 spec 都不動；沒有新公開名、新模組邊、新狀態檔、新設定。由 `git diff` 與第 5、6 節驗。 |
| C-11 | 其他形狀依原規則：一般 `outbox/<ULID>`、`.done-<ULID>`、沒有 `.tmp-` 的 `.old-`（C-4 的既有迴歸）、`outbox/<ULID>` 存在時的 `.old-`（不是 entry）、空或讀不到的 `.tmp-` 旁邊的 `.old-`（當 live，不放回）。既有測試（第 6 節）原樣跑。**拒絕情境**：`.tmp-` 的 `session.md` 存在但 header 壞掉——判別只看能不能鎖，不看 header；若鎖得住，`.old-` 仍算殘骸（前一版是完整的，`session.md` 不是我們要讀的那一份）。 |

## 5. 測試策略與重現測試清單

層級：單元（`tests/unit/`）。新檔建議 `tests/unit/test_stage_crash_640.py`，第一行照既有寫法 `import _guard`；假 rclone（`tests/fakes/fake_rclone.py`）；真實中斷用子行程＋`AGORA_TEST_FAULT=between-swap-renames`（第 2.4 節 #2 的新故障點），子行程 `os._exit(137)`。不連真的 Drive。驗收門檻由 PM 定。

| 契約 | 測試 |
|---|---|
| C-1 | **T-1（真殺，主重現）**：v0 在 Drive 並 pull；`stage`＋`remember` 寫 v1；子行程 `stage` v2、`AGORA_TEST_FAULT=between-swap-renames` → exit 137。**先斷言磁碟形狀**：`outbox/<ULID>` 不在、`.old-` 與 `.tmp-` 在；再呼叫 `waiting_ulids` 並斷言含 ULID（它會把 `.old-` 放回）。之後 `.old-` 不在、`.tmp-` 仍在、`outbox/<ULID>/session.md` 的內容是 v1。**改壞驗證**：把 `_restorable_old` 的 `.tmp-` 條件放回 → 這一條紅（P640-1／P640-4 已實測）。 |
| C-2 | **T-2（live stage 不被誤放回）**：v1 在 outbox；monkeypatch `Path.rename`，在 `folder→.old-` 的那一刻：(1) 從另一個 fd 對 `.tmp-/session.md` 試 `LOCK_EX\|LOCK_NB`，斷言失敗（stage 持有）；(2) 呼叫 `store.waiting_ulids` 與 `store.outbox_ulids`，斷言 ULID 不在集合、`.old-` 仍在、`outbox/<ULID>` 不在；(3) 讓 stage 完成。最後斷言 `outbox/<ULID>` 是新版、沒有 `.tmp-`／`.old-`。**改壞驗證**：拿掉 stage 的取鎖 → (1) 紅；(2) 會放回 `.old-`，stage 的 `tmp.rename(folder)` 丟 `OSError`（P640-5 已實測）。 |
| C-3 | **T-3（下一次寫回先放回）**：承 T-1（真殺）；直接呼叫 `store.stage`（不先跑任何 `waiting_ulids`），在 `folder→.old-` 的 rename 時讀 `outbox/<ULID>/session.md`，斷言是 v1；stage 成功後 `outbox/<ULID>` 是 v3、`.old-`／`.tmp-` 不在。**改壞驗證**：拿掉 #1 的開頭放回 → rename 時 `outbox/<ULID>` 不在（folder 不存在），這一條紅。 |
| C-4 | **T-4（pull 覆蓋）**：承 T-1；`cache.pull(paths, [ulid], {})` → `(1, 0)`；stderr 恰一次 `<ULID> 還沒上傳，不覆蓋本機這一份`；mirror 與索引的 md5 是 v1；`.tmp-` 還在。 |
| C-5 | **T-5（pull `--not-exist-delete`）**：新 session 第一次寫回 v1、`remember`、真殺（Drive 沒有它、`sessions/` 因為另一個 session 而存在）；`pull --not-exist-delete` → `<ULID> 還沒上傳，不能刪`；mirror／索引在；可選：`store.really_gone` spy 斷言沒被呼叫。 |
| C-6 | **T-6（sync）**：承 T-1；`store.sync(throttle=False)`；斷言 mirror／索引的 md5 是 v1、stderr 沒有這個 ULID 的「還沒寫完」。**T-6b（中途）**：monkeypatch `Drive.download`，在真的下載之前把殘骸造出來（`folder→.old-`、`.tmp-/session.md` 解鎖），下載之後讓 `_local_ahead` 看到；斷言結束時 mirror／索引是 v1（`_index_outbox` 補回）。 |
| C-7 | **T-7（唯讀）**：承 T-1；`names_before`；`outbox_folders` 含 ULID、指到 `.old-`；`waiting_ulids` 的集合相同；`outbox/` 的檔名不變（沒有 rename）。 |
| C-8 | **T-8（上傳）**：承 T-1；`upload_batch` 之後 Drive 的 `session.md` md5 是 v1、outbox 沒有 ULID、`.tmp-` 仍在（未被上傳、未被刪）。 |
| C-9 | **T-9（輸掉 race）**：`.old-` 存在、`outbox/<ULID>` 不在；monkeypatch `Path.rename`，在真的 rename 之前先建好 `outbox/<ULID>`（模擬另一個讀者已放回），再呼叫真的 rename（非空目錄 → `OSError`）；斷言 `outbox_ulids` 回 ULID 且不丟。**反向**：包裝直接丟 `PermissionError` 而沒有先把 entry 放回 → 要丟出。 |
| C-10 | `git diff --stat` 只有 `src/agora/store.py` 與新測試檔；`grep` 沒有新的公開名、沒有第二個 waiting 判斷。 |
| C-11 | 第 6 節的既有測試原樣綠，特別是 `test_migrate_inventory…inventory_names_the_same_entries…`（空 `.tmp-` 的 U(5)）與 `test_pull_done_window_613.py::test_pull_counts_a_crashed_stage_old_entry_as_waiting`（沒有 `.tmp-` 的 `.old-`）。**T-11（空 `.tmp-` 保守）**：`.old-`＋一個空的 `.tmp-` → `waiting_ulids` 與 `outbox_folders` 都不含、`outbox/<ULID>` 不存在、檔名不變。**改壞驗證**：把「開不到當殘骸」 → T-11 與 `test_migrate_inventory` 的 U(5) 紅。 |

**改壞驗證（實作者至少跑前四項）**：
1. 把 `_restorable_old` 的 `.tmp-` 排除放回 → T-1／T-4／T-5／T-6／T-8 紅。
2. 拿掉 `stage` 的取鎖 → T-2 紅。
3. 拿掉 `stage` 開頭的放回 → T-3 紅。
4. 把「`.tmp-/session.md` 開不到」改成當殘骸 → T-11（空 `.tmp-`）與 `test_migrate_inventory` 的 U(5) 紅。
5. 拿掉 `outbox_ulids` 的 race 容錯 → T-9 紅。

## 6. 受影響的既有測試

在 `041280e` 上**原樣**跑過（沒有改任何程式；暫存探針不在這些檔案裡）：

| 檔案 | 為什麼相關 | 結果 |
|---|---|---|
| `tests/unit/test_store.py`（33） | `stage` 的 swap、SIGTERM 在兩個 rename 之間／之後、fsync 的檔案集合 | 33 passed |
| `tests/unit/test_migrate_inventory.py`（36） | `outbox_folders` 與 `waiting_ulids` 的形狀一致；**U(5) 的空 `.tmp-` 就是「進行中的 stage」那條** | 36 passed |
| `tests/unit/test_writes_final.py`（17） | `never_confirmed` 在 swap 窗口；`.old-` 當 entry | 17 passed |
| `tests/unit/test_store_raw_copy.py`（26） | stage 中途失敗要清 `.tmp-`；不影響 `.old-` | 26 passed |
| `tests/unit/test_pull_done_window_613.py`（4） | #613 的 `.old-`／`.done-` 拒絕（沒有 `.tmp-` 的那一形） | 4 passed |
| `tests/unit/test_cache.py`（62） | pull／push 的全部案例 | 62 passed |
| `tests/unit/test_cli_sync.py`（74） | `.done-`／`.old-` 的上傳與同步、rescue | 74 passed |
| `tests/unit/test_continue_directed_look.py`（96） | `outbox_folders` 的三種形狀、`seen_current` | 96 passed |
| `tests/unit/test_segment_write.py`（69） | stage 的 manifest／崩潰點、上傳 | 69 passed |

合計 116＋301 passed。設計上不需要改任何既有測試；**實作 PR 必須原樣重跑**。若紅，先確認是不是測試在編碼舊的 `.tmp-` 規則（`test_migrate_inventory` 的 U(5)：空 `.tmp-` 代表進行中；`test_continue_directed_look` 的 `.old-` 是沒有 `.tmp-` 的既有形狀）；U(5) 是本設計要保留的行為，紅了就是判別做錯，不是測試要改。`test_store.py` 的 fsync 測試會數 `os.fsync` 的檔案；新加的開檔／`flock` 不 fsync，不應該影響它。

## 7. PR 切分

**一個實作 PR**：

- `src/agora/store.py`：第 2.4 節 #1～#5。
- 新測試檔（第 5 節）。
- 不含 `cache.py`、`store.sync` 的演算法、spec、docs。

**為什麼不切**：三個部分互相牽制——只加 #3（判別）而不加 #2（取鎖）會打斷 live stage（P640-5）；只加 #2 而不加 #3 沒有行為改變；#3＋#2 而不加 #1，下一次寫回仍可能先刪掉前一版（C-3）。所以最小可合的單位就是三個一起；#4（race 容錯）是同一個 PR 的收尾，不單獨切。docs（本設計、D-51、總圖）在設計 PR；主 spec 不改；F2／F4 不改（3.1、3.2）。

## 8. 風險、殘留與未決

| # | 內容 | 誰決定 |
|---|---|---|
| R-1 | 狀態目錄所在的檔案系統不支援 `flock` 時，stage 取不到鎖、讀者一律當成進行中：回到今天的行為（F1 仍在）。既有的 upload／pending 鎖也依賴 `flock`；這是降級，不是新的失敗。 | 架構師：記錄 |
| R-2 | 同一個 ULID 的並行 `stage` 今天共用 `.tmp-<ULID>`、沒有 writer 鎖；本設計的鎖只是「讀者判別」，不是 writer mutex，並行 stage 的既有風險不變。 | 架構師：記錄（另案） |
| R-3 | 殘骸的 `.tmp-` 留到下一個同 ULID 的 `stage` 才清；它不上傳、不索引、不影響任何讀者（dot 名），但可能佔空間。今天的行為相同（不修復時它也一直在）；本設計不放回時刪它，避免在 `outbox_ulids` 增加刪檔的副作用。 | 架構師：記錄 |
| R-4 | F2 的 `_waiting`→`mirror_one` 競態留下：暫時舊版，上傳＋下一次 sync 補回；`_write_target` 讀舊 header 的影響**未驗**。 | 架構師：不做；要修另開單 |
| R-5 | F4 的 `.bad` 不看：隔離版本不是可送版本；pull 會裝入 Drive 舊版，`.bad` 的內容還在、`bad_count` 會提醒。 | 架構師：不做；要新的拒絕規則另開 d |
| R-6 | `waiting_ulids` 現在可能在 `.old-`＋`.tmp-` 時開檔並試 `flock`；只有這個形狀才有額外成本。`flock` 與 `upload.lock`／pending 鎖沒有順序關係（`stage` 不拿 upload lock），沒有新的死鎖路徑。 | 架構師：記錄 |
| R-7 | 設計的測試用新的 `_fault("between-swap-renames")`；它只在 `AGORA_TEST_FAULT` 等於該字串時 `os._exit(137)`，與既有故障點同一個機制。 | 架構師：記錄 |
| R-8 | `pull`／`sync` 之外，`delete`、`push`、`show`、`edit` 等指令在本設計下都會經 `main` 的 `outbox_count` 或自己的 `waiting_ulids` 看到這個形狀；個別指令的完整行為見 1.4，沒有逐一跑真機。 | 架構師：記錄 |
| R-9 | macOS 的 `flock` 行為本席只在 Linux 驗過目錄 flock；本設計用的是**一般檔案**（`.tmp-/session.md`）的 `flock`，與 `private_tmp` 的 owner lock 同型；真機 macOS 未驗。 | 實作／審查：在 CI／真機確認 |
| R-10 | 只有 `.tmp-`、沒有 `.old-` 的形狀（第一次 stage、還沒有前一版，在 `tmp.rename(folder)` 之前被殺）不在本設計：今天的規則就是 `.tmp-` 不當 entry（`tests/unit/test_cli_sync.py:909` 的註解稱它「known, unhandled sliver」）。同一把 staging 鎖可以判別它是不是殘骸，但要另一條「把完整的 `.tmp-` 當新 entry」的規則與測試；PM 可另開 d。 | 架構師：記錄；PM 決定要不要另開 |

## 9. 架構清單（給非作者審查者）

1. **模組切割**：只動 `store.py`（stage 的開頭與 swap、`_restorable_old`、`outbox_ulids`、一個模組私有判別）；沒有新模組、狀態檔、設定（2.4、C-10）。
2. **介面**：`stage`、`outbox_ulids`、`outbox_folders`、`waiting_ulids` 的簽名與回傳不變；沒有新公開名；`cache.pull`、`_pull_agora`、`_waiting` 的介面不變；既有的三種 pull 訊息逐字不變（C-4、C-5）；只有這個形狀的統計從 skip 變成 pulled（C-4、C-5、C-10）。
3. **依賴方向**：`store → stdlib`（`fcntl` 已在用），`cache → store`；沒有新邊、沒有環。
4. **SOLID**：S——判別只回答「這個 `.old-` 算不算殘骸」，不寫 mirror／索引；O——新的形狀由 `_restorable_old` 一處決定，pull／sync／TUI／上傳不必跟著改；L 不適用；I——不新增介面，`waiting_ulids` 已是既有入口；D——`cache` 依賴 `store` 的公開名，沒有反向依賴。
5. **一致性**：`waiting_ulids` 仍是「還沒被 Drive 確認」的唯一定義（與 D-49、D-43 相同）；`.old-` 的放回沿用既有行為；`.done-` 的 `_set_aside` 不動；`never_confirmed` 自己看 `.old-` 的既有規則不動。
6. **契約**：C-1～C-11 逐條對到第 5 節；沒有消除的窗寫在 3.1、3.2、R-1～R-10。
7. **不重做 #610／#613**：`sync` 的 `guard`／`_local_ahead` 與 pull 的 `_waiting` 都不改一行；本設計只讓它們共用的 `waiting_ulids` 認得新形狀。`_index_outbox` 的既有 `remember` 是 sync 的補回路徑，不新增第二套。
8. **範圍**：一個實作 PR（7）；主 spec 不改（`:463` 已涵蓋 `.old-`／`.done-`，`:78` 的「在 outbox」涵蓋這個形狀）；F2／F4 不改（3.1、3.2）。
9. **落點**：D-51 與總圖（`docs/architecture/overview.md` 的 #613 節與下一節）隨本設計在同一個 commit 更新。

## 10. 決策 D-51（提案）

完整的一列在 `docs/architecture/decisions.md` 的 D-51（與本文件同一個 PR）。摘要：

- `stage` 對 `.tmp-<ULID>/session.md` 持有 `LOCK_EX` 到 swap 完成；行程死掉由核心放掉。
- `_restorable_old`：`outbox/<ULID>` 不在時，`.old-` 在沒有 `.tmp-`、或 `.tmp-/session.md` 可以取得 `LOCK_EX|LOCK_NB` 時算殘骸；live stage 或無法判別時不動。
- `stage` 開頭先把殘骸 `.old-` 放回；`outbox_ulids` 的放回容許輸掉 race。
- 判斷只有一處；pull、sync、TUI、提醒、上傳都跟著 `waiting_ulids`。
- F2 不改（暫時舊版，上傳＋sync 補回）；F4 不改（`.bad` 不是可送版本，隔離版本仍在）。
- 主 spec 不改；一個實作 PR。

完整改動見 2.4，契約見第 4 節，測試見第 5 節。
