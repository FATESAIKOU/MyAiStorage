# #640：`stage` 中途被殺（`.old-`＋`.tmp-`）時，「還沒上傳」要看得到

- 單：#640（d，架構師必經）。設計由架構師寫（**作者模式**）：架構師不審自己的設計，要由非作者照第 9 節的架構清單審過才算核准。
- 依據的程式現況：main `041280e`。**行號以這個 commit 為準**；引用的程式原樣照抄，省略處用 `…`。
- 版本：**v2**（2026-11-30）。狀態：設計提案（第 1 次退回後的修正），等非作者審查。
- 寫法：讀碼＋本席在副本的暫存原型（`/tmp/opencode/rev640-v2`，`agora.__file__` 指到副本；跑完不進 repo）＋既有測試在副本跑（結果見第 6 節）。假 rclone；沒有連真的 Drive；沒有跑真的 `continue` agent；macOS 未驗。
- 結論先講：
  1. **F1 成立，會丟掉未確認的本機版本**（1.1～1.3）：`stage` 在 `folder.rename(old)` 與 `tmp.rename(folder)` 之間被殺，`outbox/<ULID>` 不在、`.old-` 與 `.tmp-` 都在；`_restorable_old`（`store.py:1203`）因 `.tmp-` 在而不認 `.old-`，`waiting_ulids` 不含這個 id。`pull` 與 `sync` 都會因此把 Drive 的舊版裝進 mirror／索引；下一次寫回再刪掉 `.old-` 與 `.tmp-`。
  2. **方向換掉（回應審查 H1／M1／M2 與 J-640-1）**：**讀者只回報，不改名、不取鎖**；`.old-`／`.tmp-`／`outbox/<ULID>` 的改名只在 **writer**：`stage`（自己的第一步）與上傳器（持有 upload lock 時）在**該 ULID 的 swap lock** 下做。F1 的形狀**往前補完**（`.tmp-` 是最新完整版，搬進 `outbox/<ULID>`），沒有 `.tmp-/session.md` 的 `.old-` 才放回；`outbox/<ULID>` 與 `.old-` 同時在時，`.old-` 是被取代的舊版，清掉（不讓它日後復活）。這**不是** v1 的 `.tmp-/session.md` flock probe：讀者不再判活。
  3. **H1、M1、M2 為什麼不再成立**（2.1、2.2）：H1 的執行者（讀者記下 `.old-` 後改名）不存在，讀者函式只讀；修復與 `stage` 對同一 ULID 互斥，stale 的 rename 不能落在 live swap 上。M1 的 probe 不存在（讀者不取鎖），stage 的 lock 只會被另一個 stage 或檔案系統不支援影響。M2 寫死：`open`／`flock` 丟 `OSError` 時 stage 不鎖照寫、修復跳過、讀者照回報，不丟例外；測試 T-14。
  4. **F2 不改**：`_waiting` 與 `mirror_one` 之間的競態留下；後果是暫時舊版，上傳與下一次 sync 補回（3.1）。
  5. **F4 不改**：`outbox/.bad` 的隔離版本不是可上傳的版本，不計入 `waiting_ulids`；pull 會裝入 Drive 舊版，隔離版本仍在 `.bad`（3.2）。
  6. 範圍：`store.py`、`background.py`、`cache.py`、`cli.py`；新的 `state/stage-locks/<ULID>`（空的鎖檔）；主 spec 有三處字樣要改（第 11 節），因為「讀者會放回」不再成立。一個實作 PR。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版：F1 的重現、呼叫端清單、修法選項 (a)(b)(c)、F2／F4 結論、C-1～C-11、測試清單、PR 切分、D-51 |
| v2 | 回應 `REPORT-640-design-review.md`（H1、M1、M2、M3、L1～L6、S1～S3）與 J-640-1：讀者改成只回報（不 rename、不 probe）；修復移到 `stage` 第一步與上傳器（upload lock 下），用每 ULID 的 swap lock 互斥；F1 往前補完、plain `.old-` 放回、`.old-`＋`outbox/<ULID>` 清掉舊版；契約、測試、風險全部重編；新增 spec 字樣三處（第 11 節）。 |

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

`waiting_ulids`（`:1250-1263`，原樣）是「還沒被 Drive 確認」的唯一定義；它等於 `outbox_ulids` 加上上傳者認領中的 `.done-`（`_set_aside`，`:1236-1247`）：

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

在副本 `/tmp/opencode/rev640-v2`（`agora.__file__` 指到副本；假 rclone；`tests/conftest.py` 的 `isolated_home`）跑兩組探針：

- **既有測試**：第 6 節的九個檔 417 個測試，**415 passed、2 failed**，兩個失敗都是本設計要改的既有斷言（5.2）；L1 的十個未列單元檔 **432 passed**；`test_cli.py`／`test_cli_fork.py`／`test_cli_sync.py`／`test_continue_directed_look.py` 在加上 `cli.py` 的三處改動後 **354 passed**。
- **新行為探針**：`tests/unit/test_probe_640v2.py`（副本，8 個 pytest 測試，跑完不進 repo）——讀者只讀、F1 的 waiting／folder、`stage` 往前補完、`upload_batch` 送最新版、`pull` 拒絕且不動、修復不碰 live swap、`flock` OSError 降級、sync 索引最新版、`.old-`＋`outbox/<ULID>` 不復活。全部 8 passed。

v1 的 P640-1～P640-8 觀察（真殺、pull、下一次寫回、直接放寬、live stage、sync、F2、F4）仍成立；P640-4／P640-5 的「直接放寬 `.old-` 會打斷 live stage」正是 v2 不讓讀者放回的理由；v1 的探針檔已刪、未 commit。第 6 節的既有測試在 `041280e` 上原樣跑過（116＋301 passed）；#638 的非作者審查報告的 F1、F2、F4 與這裡一致。

### 1.4 所有讀 `waiting_ulids`／`outbox_ulids`／`outbox_folders` 的呼叫端，與它們在這個形狀下的行為

「這個形狀」＝`outbox/<ULID>` 不在、`.old-`（前一版）與 `.tmp-`（這次 stage 的新版，`session.md` 已在）都在。行號以 `041280e` 為準；「驗」欄：**原型**＝本席在副本跑過；**設計**＝第 5 節有測試；**推論**＝只讀碼、沒有跑。

**(A) 直接讀 `waiting_ulids`**

| 呼叫端 | 它問什麼 | 現在（F1 形狀） | v2 | 驗 |
|---|---|---|---|---|
| `store.outbox_count`（`store.py:1136-1137`）→ `main` 的提醒（`cli.py:3383`）、`cmd_delete` 收尾要不要起上傳器（`cli.py:2973`） | 有幾筆未上傳 | 0：不提醒、不起上傳器 | 1：印 `outbox 有 1 筆未上傳`；上傳器可送最新版 | 設計（T-1） |
| `store.kick_uploader`（`store.py:3188`） | 要不要起背景 | 不啟動 | 啟動；背景的 `recover_swaps` 先補完再送 | 設計（T-9） |
| `store._local_ahead`（`store.py:3297-3307`） | sync 這一輪可不可以動這個 id | false：sync 可下載、可 `index.put` | true：sync 不丟、不蓋 | 設計（T-6） |
| `store.sync` 的 guard（`:3348`）、中途的 `staged`（`:3459`）、`unlink` 條件（`:3430`） | 這一輪開始／當下在不在等待 | 不在：進 `changed`，下載 Drive 舊版 | 在：這一輪不比對、不下載；`_index_outbox` 用殘骸的最新版補回 | 設計（T-6、T-6b） |
| `tui.agora_rows`（`tui.py:106`） | 雲端欄 | 顯示「雲端有」 | 顯示「未上傳」 | 推論 |
| `cli._lost_in_cloud`（`cli.py:343`） | 是不是本機還沒上傳的（不是別台刪的） | waiting false；`never_confirmed` 為 true 但 `and` 不成立 | waiting true；`never_confirmed` 看 `.old-`（與 `.tmp-` 的 `.update` 同一個寫入決定，`stage` 的 `update` 在 stage 前算好（`store.py:1029-1035`））→ 未確認的新 session 回 `False`（ours）、不單查；本來就是更新則照原本路徑 | 推論 |
| `cli.cmd_search`（`cli.py:498`） | 列的「未上傳」標記 | 不加標記 | 加標記 | 推論 |
| `cli._staged_as`（`cli.py:1345-1352`） | 有沒有只 staged 的 rescue | `waiting_ulids` 不含，看不到 | 用 `outbox_folders` 找到 `.tmp-`／`.old-` 的殘骸並讀 header | 推論 |
| `cli._wait_target_settled`（`cli.py:2129`、`:2139`） | 目標的上傳還在不在跑 | 立即 return，不等 | 等上傳／收尾（並可能起背景） | 推論 |
| `cli` 的週期寫回（`cli.py:1864`） | `saved is None` 時怎麼說 | `outbox_ulids` 不含 → 說「沒有新內容」 | 說「上傳未完成」並起背景 | 推論 |
| `cache._waiting`（`cache.py:216-225`）→ pull 的三處（`cache.py:172-173`、`:239-241`、`:260-266`） | pull 可不可以動這個 id | false：覆蓋／刪除／算 skip | true：拒絕覆蓋、拒絕 `--not-exist-delete`、統計算 pulled | 原型（T-4） |

**(B) 經 `outbox_ulids`／`outbox_folders`／`_index_outbox`**

| 呼叫端 | 現在（F1 形狀） | v2 | 驗 |
|---|---|---|---|
| `store.upload_batch`（`store.py:2290`） | `outbox_ulids` 不含，前一版不送上 Drive；`.tmp-` 也不送（dot 名） | 開頭 `recover_swaps` 把 `.tmp-` 補成 `outbox/<ULID>` 再送最新版；`.old-` 清掉 | 原型（T-8） |
| `store._index_outbox`（`:1351-1362`） | 不含，不 `remember` 前一版 | 用 `outbox_folders`；殘骸指到 `.tmp-`（有 `session.md` 時）或 `.old-`，`remember` 最新版 | 原型（T-6） |
| `store.outbox_folders`（`:1217-1233`）→ `migrate.outbox_legacy`（`migrate.py:248`）、`store.seen_current`（`:1707`） | 不含 `.old-`；`seen_current` 不會因 outbox 退回完整同步 | 含殘骸（唯讀、不 rename）；`seen_current` 一定退回完整同步；`migrate` 把它算成 outbox 的 entry | 設計（T-7） |
| `cli._uploaded`（`cli.py:288`） | `outbox_ulids` 不含 | 改用 `waiting_ulids`：殘骸／`.done-` 都算還沒上傳 | 推論 |
| `background._waiting`（`background.py:47`） | 不含 → 背景可能判斷「沒有東西」而結束 | 在 upload lock 下先 `recover_swaps`，之後 `.tmp-` 已是 `outbox/<ULID>`；同一組失敗的判斷看得到這一筆 | 設計（T-9） |
| `cache.push` 的 `staged`（`cache.py:309`）→ `_arrived_late`（`cache.py:95-105`） | `outbox_ulids` 不含；上傳前不修復 | upload lock 下先 `recover_swaps`；`staged` 含補完後的 entry，`_arrived_late` 不會把它當「新到的」 | 設計（T-9b） |

`store.never_confirmed`（`:1551-1573`）不經 `_restorable_old`，它自己已經把 `.old-` 當成 entry（`if not folder.is_dir(): folder = paths.outbox / f".old-{ulid}"`）；F1 形狀它回答的是前一版有沒有 `.update`。`.update` 是寫回方在 `stage` 前決定、寫進新 folder 的（`store.py:1029-1035`；`mark_update` 在 `session.md` 之後、swap 之前），前一版與 `.tmp-` 同值；本設計不動它（R-11）。

## 2. 修法：先回答 J-640-1，再定方向

### 2.1 J-640-1 逐項評估（「讀者只回報、修復只在 stage 第一步、往前補完」）

下表的 T-x 是第 5 節給實作 PR 的正式測試；本席在副本做的等價探針見 1.3（檔名不同）。

| J-640-1 的主張 | 評估 |
|---|---|
| (1) **讀者只回報、不改名**：`waiting_ulids` 對「`outbox/<ULID>` 不在、`.old-` 在、`.tmp-` 在」算「還沒上傳」；pull／sync／TUI／提醒因此拒絕或跳過；不在讀者路徑做新的 rename | **成立，採用**。H1 的執行者是「讀者記下 `.old-` 後再 rename」；讀者不再 rename 就沒有這個執行者。副本探針（1.3）已做等價斷言；正式 T-13 斷言 `waiting_ulids`／`outbox_folders`／`outbox_ulids` 不呼叫 `Path.rename`／`shutil.rmtree`／`_stage_lock`；T-1 斷言 F1 形狀被回報且檔案沒動。 |
| (2) **修復只在 stage 第一步，且用「往前補完」**：F1 形狀代表 `folder→.old-` 已發生、`.tmp-` 已完整；補完 swap（`tmp→folder`）即得最新版 | **往前補完成立、採用；「只在 stage 第一步」不成立**。`stage` 的 `session.md` 在 swap 之前寫入＋fsync（`:1091`、`:1094`），所以 `.old-` 出現 ⇒ `.tmp-` 是完整版；`tmp.rename(folder)` 得到最新版，`old.rename(folder)` 會退回舊版（v1 的做法，反而讓最新的 `.tmp-` 留在原地）。**但只靠 stage 第一步有 liveness 洞**：沒有下一次寫回的 session 會停在 waiting，直到下一次寫回；在那之前每個指令提醒「1 筆未上傳」、`kick_uploader` 每次起一個送不出去的上傳器、pull 一直拒絕。v1 §2.3 已用同一個理由拒絕「只計入、不修復」。所以修復點有兩個：`stage` 的第一步（在它 `rmtree(tmp)` 之前）與**上傳器（持有 upload lock 時）**。 |
| (3) stage 自己的 swap 兩個 rename 之間被讀者看到 F1 形狀，讀者只算 waiting，不會誤動 | **成立，採用**。T-12 在 `folder→.old-` 的那一刻呼叫讀者函式，斷言回報 waiting、檔案名不變，stage 的 `tmp→folder` 仍成功。 |

**J-640-1 列出的新縫，逐項回答：**

- **stage 並行同一個 ULID**：今天兩個 `stage` 共用 `.tmp-<ULID>`、沒有 writer 鎖，交錯可以互刪 staging（R-2）。v2 給每個 ULID 一個 `state/stage-locks/<ULID>` 的 `flock(LOCK_EX)`，`stage` **blocking** 取得，第二個等第一個完成；這讓 swap 序列化，但不改變「後寫的內容贏」的語意（不比較內容新舊）。`flock` 不可用時退回今天的交錯（M2 降級）。測試 T-12c 用兩個行程驗 blocking（可選，見 5.1）。
- **`.tmp-` 寫到一半的形狀怎麼區分**：不以 `.tmp-` 存在本身當完整。**有 `.old-`** 時，`.old-` 只可能在 `session.md` 寫入＋fsync 之後出現，所以 `.tmp-/session.md` 是檔案即視為完整（read-only 回報也用它決定最新版是 `.tmp-` 還是 `.old-`）；**沒有 `.old-` 的 `.tmp-`**（第一次 stage 在 swap 前被殺）仍不是 entry（R-10，今天的 `tests/unit/test_cli_sync.py:909` 的 known sliver），不在本設計。
- **macOS rename 語意**：本設計只用兩種目錄 rename——目的不存在、目的為非空目錄時失敗（ENOTEMPTY）。兩者都是 POSIX；Linux 原型已驗，macOS 未驗（R-9）。`flock` 在 macOS 也未驗（R-9）。
- **舊 `outbox_ulids` 的 `.old-` 放回如何與新規則相容**：放回從 `outbox_ulids`（讀者）移到 `recover_swaps`（writer，upload lock 下）與 `stage` 第一步（自己的 ULID，swap lock 下）。plain `.old-`（沒有 `.tmp-/session.md`）只由這兩個 writer 放回；`waiting_ulids` 仍回報它，pull 仍拒絕。`tests/unit/test_pull_done_window_613.py::test_pull_counts_a_crashed_stage_old_entry_as_waiting` 的「pull 會放回」斷言因此要改（5.2）。

**J-640-1 沒有列、v2 補上的縫**：

- **`.old-` 與 `outbox/<ULID>` 同時在**（swap 成功後、`rmtree(old)` 之前被殺）：舊版 `.old-` 若留著，上傳器把 `outbox/<ULID>` 改名成 `.done-`、確認、刪掉之後，`.old-` 就變成「`outbox/<ULID>` 不在、只有 `.old-`」的殘骸，下一次被放回並上傳**舊版**（本席原型的前一版沒有清 `O`，`test_f_o_left_after_the_swap_is_not_resurrected` 看到 `.old-` 在確認後復活；v2 的 `recover_swaps` 在 `outbox/<ULID>` 在時清掉 `.old-`，測試 T-16）。這是現況就有的類 H1 路徑，v2 一併關掉。
- **`.done-` 與 `.old-` 同時在**：`.done-` 是從 `outbox/<ULID>` 移出來的較新版本；`.old-` 是被它取代的舊版。v2 的修復在 `.done-` 在時清掉 `.old-`，不讓它日後復活（C-14、T-17）。
- **修復自己的失敗**：`stage` 第一步的放回失敗（權限等）如果照舊往下走，swap 的 `rmtree(old)` 會先刪掉前一版。v2 在第一版收不回來、且 `outbox/<ULID>` 仍不在時**丟 `StoreError`**，不動 `.old-`／`.tmp-`（C-4、T-15）。

### 2.2 選了什麼、為什麼

**選 J-640-1 的 (1)(2) 為核心，加上兩個修正：上傳器也修復、每個 ULID 一把 swap lock；不選 v1 的 `.tmp-/session.md` flock probe。** 理由：

1. **H1**：v1 把「判別」與「修復」分開，修復在讀者路徑上；H1 是 stale 的讀者拿舊的 `.old-` 路徑改名，偷走 live stage 的新 `.old-`，stage 的 `tmp.rename(folder)` 撞非空目錄、`except` 刪掉新 `.tmp-`。v2 的讀者**只讀**（T-13）；修復的所有 rename 在 swap lock 下（T-12、T-15），stale 的 rename 沒有執行者。
2. **M1**：v1 的讀者用 `LOCK_EX|LOCK_NB` 試 `.tmp-/session.md`，會讓 stage 第一步的 probe 誤判 live。v2 的讀者不取任何鎖、不 probe（T-13）；stage 的 lock 只會與另一個 stage 或檔案系統不支援有關。
3. **M2**：`_stage_lock` 的 `open`／`flock` `OSError` 一律回 `None`；`stage` 不鎖照寫，`recover_swaps` 跳過，讀者照回報，不丟例外（C-11、T-14）。v1 的「拿不到就照舊」有兩種讀法，v2 寫死。
4. **為什麼仍要 lock**：(a) plain `.old-` 的放回是一個 rename，若與 live stage 同時，S3 的名字重用會讓 stale 的 `old→folder` 偷走 live stage 的新 `.old-`（與 H1 同型）；(b) 上傳器的往前補完若與 live stage 同時，會讓 stage 的 `tmp.rename(folder)` 失敗（內容不丟，但寫回報錯）。一個**名字穩定、不被 rename** 的鎖檔把兩者隔開；它不建在 `.tmp-/session.md`（S3 的 inode 會被下一個 stage 的 `rmtree` 換掉），也不由讀者取。
5. **為什麼不只靠「往前補完」不用 lock**：只用 `.tmp-` 的往前補完時，兩個 actor 搶同一個 rename 的輸家不丟版本（同一個 `.tmp-` 被搬進 `outbox/<ULID>`）——這是推論，本席**沒有**在原型上跑「不加鎖的修復與 live stage 同時」的交錯；v2 用 lock 避開這個問題，沒有依賴這個推論。plain `.old-` 的放回仍有上述 stale 名字問題，而完全不做 plain `.old-` 放回，會讓沒有下一次寫回的 session 在下一次寫回前不能上傳。加一把只在 writer 之間的 lock，比在讀者路徑上做更小的讓步。

### 2.3 F1 的完整規則（定義）

以 `<ULID>` 為單位，`F`＝`outbox/<ULID>`、`O`＝`outbox/.old-<ULID>`、`T`＝`outbox/.tmp-<ULID>`、`D`＝`outbox/.done-<ULID>`：

- **F1 殘骸**：`F` 不在、`O` 在、`T/session.md` 是檔案。最新完整版是 `T`；`O` 是被取代的舊版。
- **legacy 殘骸**：`F` 不在、`O` 在、`T/session.md` 不是檔案（`T` 不在、空 `T`、或寫到一半）。唯一完整版是 `O`。
- **T-only**：`F`、`O` 都不在、只有 `T`。不是 entry（R-10）。
- **F＋O**：`F` 在、`O` 在。`O` 是被 `F` 取代的舊版。
- **live swap**：`stage` 持有該 ULID 的 swap lock，而且正在寫 `T` 或已到兩個 rename 之間。讀者分不出它與殘骸，也不需要分：讀者只回報；修復對 lock 互斥。

**讀者**（不 rename、不 rmtree、不取 lock）：

- `_remnants(paths)`：`{ULID: T}` 對 F1 殘骸，`{ULID: O}` 對 legacy 殘骸；`F` 在時不看 `O`。
- `waiting_ulids`＝`outbox_ulids`（只有 `F`）∪ `_set_aside`（`D`）∪ `_remnants`。
- `outbox_folders`：`F` 優先，`D` 次之（`D` 在時不報 `O`／`T`），再 `T`（F1），再 `O`（legacy）。唯讀。
- `outbox_ulids`：只有 `F`。不再 rename。

**writer**（`stage`／`recover_swaps`，對同一 ULID 持 swap lock）：

- `stage`：先 `_resolve_swap(自己)`，再寫；收不回前一版且 `F` 不在時丟 `StoreError`（C-4）。
- `recover_swaps`：對每個 `O` 取該 ULID 的 lock（NB；拿不到就跳過），再 `_resolve_swap`。
- `_resolve_swap`：`F` 在或 `D` 在 → 清 `O`；否則 `T/session.md` 是檔案 → `T.rename(F)`、清 `O`；否則 `O.rename(F)`。rename 失敗：`F` 已在 → 清 `O`；否則留著、警告一次。
- 呼叫點：`upload_batch` 開頭；`background.run` 在 `restore_done` 之後、`_waiting` 之前；`cache.push` 在取得 upload lock 之後、`staged` 之前。`stage` 自己第一步。
- 上傳器的 `_waiting` 與 `push` 的 `staged` 因此看到的是 `F`，不是 `.tmp-`。

### 2.4 完整改動清單（只在這裡寫一次；其他節只指回這張表）

行號以 `041280e` 為準。`store.py`：

| # | 位置 | 現在 | 改成 | 影響 |
|---|---|---|---|---|
| 1 | `stage`（`:1014-1135`） | 直接寫、直接 swap | 在 `ulid` 算好之後取該 ULID 的 swap lock（blocking；`OSError` → 不鎖），先 `_resolve_swap`，`F` 不在而 `O` 仍在時丟 `StoreError`，再跑原流程；`finally` 關鎖檔 | 下一步寫回不會先刪掉前一版；live stage 與修復互斥 |
| 2 | `stage` 的 swap（`:1094-1101`） | 直接 rename | `folder.rename(old)` 之後加 `_fault("between-swap-renames")`（只在 `AGORA_TEST_FAULT` 等於該字串時 `os._exit(137)`） | 測試可以在兩個 rename 之間真的被殺 |
| 3 | `_restorable_old`（`:1194-1205`） | 判別＋被 `outbox_ulids` 拿來 rename | 刪除；換成 `_remnants`（唯讀，回報 `{ULID: T 或 O}`）與 `_resolve_swap`（writer 的單一決定） | 判斷只有一處；讀者不再 rename |
| 4 | `outbox_ulids`（`:1208-1214`） | 先 rename `.old-` 再列 | 只列 `F`（非 dot 的目錄），不 rename；docstring 說「要 waiting 用 `waiting_ulids`，要送出先 `recover_swaps`」 | 讀者純；上傳器在 lock 下先修復 |
| 5 | `outbox_folders`（`:1217-1233`） | 列 `F`＋`_restorable_old`＋`_set_aside` | 列 `F`＋`_remnants`（`T`／`O`）＋`_set_aside`（`D` 覆蓋殘骸） | 唯讀清單看到最新版 |
| 6 | `waiting_ulids`（`:1250-1263`） | `outbox_ulids ∪ _set_aside` | `outbox_ulids ∪ _set_aside ∪ _remnants` | F1／legacy 殘骸都算未上傳 |
| 7 | 新 `_stage_lock`（模組私有） | 無 | `state/stage-locks/<ULID>` 的 `flock(LOCK_EX)`；`blocking` 或 `NB`；`open`／`flock` 的 `OSError` 回 `None` | 每 ULID 的 writer 序列化點；不建在 `.tmp-/session.md`（S3） |
| 8 | 新 `_resolve_swap`（模組私有） | 無 | 見 2.3；呼叫者持鎖 | 放回／往前補完／清舊版的唯一決定 |
| 9 | 新 `recover_swaps`（公開，store） | 無 | 對每個 `O` 取 NB lock，`_resolve_swap`；拿不到鎖就跳過 | 上傳器與 `stage` 之外的 writer 的入口 |
| 10 | `_index_outbox`（`:1351-1362`） | `{ulid: outbox/ulid}`＋`_set_aside` | `outbox_folders(paths).items()`；`remember(..., ulid)` | 殘骸的最新版進 mirror／索引 |
| 11 | `upload_batch`（`:2271`、`:2290`） | 直接列 `outbox_ulids` | 開頭 `recover_swaps(paths)` | 上傳前先補完／放回 |
| 12 | `stage`／`outbox_ulids`／`outbox_folders`／`waiting_ulids` 的 docstring（`:1029-1035`、`:1209`、`:1218-1220`、`:1250-1255`；`_restorable_old` 已刪） | 說 `.tmp-` 一律代表進行中、`outbox_ulids` 會放回 | 說「讀者只回報；放回／補完由持 swap lock 的 writer 做」 | 只改文字；不列入契約 |

`background.py`：

| # | 位置 | 改成 |
|---|---|---|
| 13 | `run`（`:94`，`restore_done` 之後） | `store.recover_swaps(paths)`：取得 upload lock 後、`_waiting` 之前把殘骸補完或放回 |

`cache.py`：

| # | 位置 | 改成 |
|---|---|---|
| 14 | `push`（`:308-309`，取得 upload lock 之後） | `store.recover_swaps(paths)`，再 `staged = store.outbox_ulids(paths)` |

`cli.py`：

| # | 位置 | 改成 |
|---|---|---|
| 15 | `_uploaded`（`:288`） | `ulid not in store.waiting_ulids(paths)`（殘骸與 `.done-` 都算還沒上傳） |
| 16 | `_staged_as`（`:1345-1352`） | 用 `store.outbox_folders(paths).items()` 找 folder，不再自己拼 `outbox/ulid`／`.done-` |
| 17 | 週期寫回（`:1864`） | `store.waiting_ulids(run.paths)` 取代 `store.outbox_ulids(run.paths)` |

**同一個判斷只有一處**：讀者側是 `_remnants`（`outbox_folders`／`waiting_ulids` 共用）；writer 側是 `_resolve_swap`（`stage`／`recover_swaps` 共用）。`outbox_ulids` 只回答「有沒有一個名字恰為 ULID 的 entry」，不再摻判斷。

**不做的事**（不在這張）：

- 不改 `cache.py` 的 `_waiting` 與 pull 的三處（它們讀 `waiting_ulids`，形狀自動涵蓋）。
- 不改 `store.mirror_one`、`store.sync` 的演算法、`_local_ahead`、`_set_aside`、`never_confirmed`、push 的三處 outbox 判斷（除了 #14 的 `staged` 前先修復）。
- 不改 `outbox/.bad`（F4）與 `_waiting` 到 `mirror_one` 之間（F2）。
- 不改交換的 rename 順序或 layout；不做 `renameat2(RENAME_EXCHANGE)`、symlink 版本目錄（只有 Linux／介面層級改動）。
- 不加新設定；不新增跨模組私有名（`_remnants`、`_resolve_swap`、`_stage_lock` 都是 `store` 模組私有；`recover_swaps` 是新的公開名，三個呼叫端）。
- 不在 `delete`／`migrate` 清 `state/stage-locks`（一個 ULID 一個空檔，大小可忽略；要清另開 d，R-8）。

## 3. F2、F4 的結論

### 3.1 F2：不改

**理由**：這是「檢查之後、下載之前」的競態；要消除得讓 pull 與寫回共用一把跨行程鎖（或下載到暫存檔、套用前再驗一次，仍然有同樣的窗）。後果是**暫時的**：v1 還在 outbox，上傳確認後下一次 sync 把 mirror／索引補回（P640-7；審查 P6b）。沒有資料遺失；與 D-43 R-1、D-49 R-1 同一個取捨。若之後要修，改的是「用舊列表判 raw／套用」的整個問題，不是 #640 的 waiting 定義，另開單。

**後果（照實）**：在上傳與下一次 sync 之前，mirror／索引是 Drive 舊版；`continue` 的 `_write_target` 若在這段期間讀索引 header，可能用舊 header 判 raw（審查的推論，**未驗**）。`pull` 的統計仍是 `(1, 0)`（它下載了東西）。

### 3.2 F4：不改

**理由**：`.bad` 是「讀不懂、不能送」的隔離區，不是「還沒確認上傳的可送版本」。把它計入 `waiting_ulids` 會：(1) 讓 sync 的 guard 一直跳過這個 id，Drive 之後有好的新版本也收不到；(2) 讓每個指令都說「1 筆未上傳」、每次 kick 一個不能處理它的上傳器；(3) 讓 TUI 一直顯示「未上傳」。這些比「pull 裝入 Drive 舊版」更糟。隔離版本沒有消失（`.bad/<ULID>`），`bad_count` 每個指令都提醒（`cli.py:3390`）；要救的人可以從 `.bad` 取回。

**後果（照實）**：pull 會把 Drive 舊版裝進 mirror／索引；本機的壞版本仍在 `.bad`，不再待上傳。若 PM 要「pull 遇到 `.bad` 要拒絕並說明」（L5），那是一條新規則與新訊息，另開 d；本設計不做。

## 4. 契約

用語同 2.3（F／O／T／D；F1 殘骸、legacy 殘骸、live swap）。「等待中」＝`ulid in store.waiting_ulids(paths)`，仍是唯一定義。

| # | 契約 |
|---|---|
| C-1 | **讀者看得到 F1 殘骸**：`F` 不在、`O` 在、`T/session.md` 是檔案時，`waiting_ulids` 含 ULID、`outbox_folders[ULID]` 指到 `T`、`outbox_ulids` 不含。這三個函式呼叫前後，`outbox/` 的檔名與內容不變（沒有 rename／rmtree／lock）。**拒絕情境**：`F` 在 → 不是殘骸；`O` 不在 → 不是殘骸。 |
| C-2 | **legacy 殘骸**：`F` 不在、`O` 在、`T/session.md` 不是檔案時，`waiting_ulids` 含 ULID、`outbox_folders[ULID]` 指到 `O`；讀者不改名（C-1 的「不動」同樣適用）。**拒絕情境**：`T/session.md` 是檔案但不完整（例如被截斷）——判別只看是不是檔案，不看 header（`O` 在時它一定是完整版，2.1）；沒有 `O` 的 `T` 不在此條（R-10）。 |
| C-3 | **`stage` 往前補完**：F1 殘骸存在時，同 ULID 的 `stage` 在寫任何新檔、刪任何舊檔之前，先把 `T` 改名成 `F`、清掉 `O`；它自己被替換的 entry 是 **T 的內容**。完成後 `F` 是新版、`O`／`T` 不在。**拒絕情境**：往前補完的 rename 失敗且 `F` 仍不在 → `stage` 丟 `StoreError`，`O`／`T` 原樣留著（C-4 的第二段）。 |
| C-4 | **`stage` legacy 放回與失敗**：legacy 殘骸存在時，同 ULID 的 `stage` 先把 `O` 放回 `F`，再寫新版本；`O` 的內容不變。若放回失敗而 `F` 仍不在 → `stage` 在刪任何東西之前丟 `StoreError`，`O`／`T` 原樣留著；若放回後 `F` 已在，照常寫。**拒絕情境**：`flock` 不可用而無法取鎖——照 C-11 降級，仍做自己的放回／補完（單一 writer 的前題）。 |
| C-5 | **上傳器修復**：`upload_batch` 在列 entry 之前呼叫 `recover_swaps`。F1 殘骸 → `T` 改名 `F`、`O` 清掉，這一輪送 **T** 的 `session.md` 與 raw；legacy → `O` 放回 `F` 並送 `O`；F＋O → 清 `O` 後送 `F`；D＋O → 清 `O`、`D` 不動（`restore_done` 決定）。**拒絕情境**：該 ULID 的 swap lock 拿不到（live stage 或檔案系統不支援）→ 跳過該 ULID，其他 entry 照送；該殘骸留在原地，下一個持有 upload lock 的回合再試。 |
| C-6 | **live swap 不被修復打斷**：`stage` 持有該 ULID 的 swap lock 期間，`recover_swaps` 對同 ULID 的 `flock(LOCK_EX`／`LOCK_NB)` 失敗並跳過，不得 rename／rmtree `F`／`O`／`T`；另一個同 ULID 的 `stage` 等第一個完成。第一個 stage 的 `tmp.rename(folder)` 成功、返回的 folder 是它寫的版本。**拒絕情境**：不持鎖的舊版行程（升級中的另一個 binary）——不在本設計的保證內（R-7）。 |
| C-7 | **讀者只讀**：`waiting_ulids`、`outbox_folders`、`outbox_ulids` 不呼叫 `Path.rename`、`shutil.rmtree`、`_stage_lock`，也不呼叫 `fcntl.flock`；它們只 `stat`／`glob`／讀檔名。測試 T-13 用 spy 斷言。 |
| C-8 | **pull**：F1／legacy 殘骸存在、Drive 列表有這個 id 而且 `session.md` 與本機索引列不同 → `pull` 不呼叫 `mirror_one`／`ensure_raw_file`／`index_file`、不呼叫 `Drive.download`、不寫索引列、不刪 mirror；mirror 與索引列保持呼叫前的前一版；stderr 恰一行 `<ULID> 還沒上傳，不覆蓋本機這一份`（`pull k/N` 照舊）；回傳 `(1, 0)`；結束碼 0。殘骸存在、Drive 列表沒有這個 id、`pull --not-exist-delete` → 不呼叫 `forget_local`、不呼叫 `really_gone`；索引列與 mirror 都在；stderr 恰一行 `<ULID> 還沒上傳，不能刪`；結束碼 0。**拒絕情境**：`_waiting` 回答 false 之後才形成殘骸（F2 類）、或列表是舊的（D-49 R-2）——這一條看不到。 |
| C-9 | **sync**：F1／legacy 殘骸存在 → `sync` 的 `guard` 含這個 id（`waiting_ulids`）；這一輪不比對、不下載、不說「還沒寫完」、不把它當「雲端沒有」的候選；`_index_outbox` 用 `outbox_folders` 的 folder `remember`：F1 是 `T`（最新版）、legacy 是 `O`；結束時 mirror 的 `session.md` 與索引列同版。若殘骸在 guard 之後才形成：`_local_ahead` 的當下 `waiting_ulids` 會含它；`_index_outbox` 在迴圈之後把最新版寫回。**拒絕情境**：`remember` 讀不到殘骸的 `session.md`（不是這個形狀的預期；既有 `_index_outbox` 的 `except` 會跳過，mirror／索引可能停在 Drive 版）。 |
| C-10 | **唯讀清單**：F1／legacy 殘骸存在 → `outbox_folders` 回這個 ULID（C-1／C-2 的 folder），**不 rename**、不改任何檔名；`migrate inventory` 的 `outbox_legacy` 讀到那份 header。`outbox_folders` 的集合與 `waiting_ulids` 相同（`D` 在時兩者都含、folder 指 `D`）。**拒絕情境**：`T`／`O` 的 `session.md` 讀不到 → `migrate` 的既有 `except` 跳過這一筆。 |
| C-11 | **`flock` 不可用**：`_stage_lock` 的 `open` 或 `flock` 丟 `OSError` → 回 `None`；`stage` 不鎖照常寫、不丟例外；`recover_swaps` 對該 ULID 不做修復、不丟例外；`waiting_ulids`／`outbox_folders` 照 C-1／C-2 回報。**拒絕情境**：不適用（這是降級路徑；F1 形狀仍看得見，但上傳器不修復，要等下一次同 ULID 的 `stage` 補完，R-1）。 |
| C-12 | **舊版 `.old-` 不復活**：`F` 在、`O` 在時，`recover_swaps` 在取得該 ULID 的 lock 後清掉 `O`；之後上傳器把 `F` 送上去、改名 `.done-`、確認、刪掉，`waiting_ulids` 不含這個 id，`outbox_ulids` 也不含；再跑一次 `upload_batch` 不會把舊版送上 Drive。**拒絕情境**：`O` 的 `rmtree` 失敗（權限）→ `O` 留著，下一次修復再試；在那之前 `F` 仍在時 `_remnants` 不報 `O`（C-1 的 F 在情境）。 |
| C-13 | **`.done-` 優先**：`F` 不在、`D` 在、`O` 在時，`outbox_folders[ULID]` 指到 `D`、`waiting_ulids` 含 ULID；`recover_swaps` 清掉 `O`、不動 `D`；`restore_done` 之後 `D` 回 `F`。**拒絕情境**：`D` 與 `O` 同時在、而 `D` 的 `session.md` 讀不到——`outbox_folders` 仍指 `D`，`migrate` 的 `except` 跳過。 |
| C-14 | **範圍**：只動 `src/agora/store.py`、`src/agora/background.py`、`src/agora/cache.py`、`src/agora/cli.py` 與新測試檔；不改 `mirror_one`、`sync` 的演算法、`_local_ahead`、`never_confirmed`、`outbox/.bad`、F2 的窗口；沒有新設定；新狀態目錄 `state/stage-locks/`；新的公開名只有 `store.recover_swaps`。由 `git diff` 與第 5、6 節驗。 |
| C-15 | **測試與既有行為**：第 5 節的新測試全綠；第 6 節的既有測試除 5.2 列出的兩個斷言外原樣綠（實作 PR 重跑整個 `tests/unit`，integration 依 6 節的說明跑）。**拒絕情境**：若有其他既有測試依賴「讀者會 rename `.old-`」——那正是本設計要改的舊行為；實作 PR 必須在報告列出每一個改動的斷言與理由。 |

## 5. 測試策略

層級：單元（`tests/unit/`）。新檔 `tests/unit/test_stage_crash_640.py`，第一行照既有寫法 `import _guard`；假 rclone（`tests/fakes/fake_rclone.py`）；真實中斷用子行程＋`AGORA_TEST_FAULT=between-swap-renames`（2.4 #2 的新故障點），子行程 `os._exit(137)`。不連真的 Drive。驗收門檻由 PM 定。

### 5.1 新測試（契約 → 測試）

| 契約 | 測試 |
|---|---|
| C-1 | **T-1（真殺與回報）**：v0 在 Drive 並 pull；`stage`＋`remember` 寫 v1；子行程 `stage` v2、`AGORA_TEST_FAULT=between-swap-renames` → exit 137。先斷言磁碟形狀（`F` 不在、`O`／`T` 在、`T/session.md` 是 v2）；再呼叫 `waiting_ulids`（含 ULID）與 `outbox_folders`（指 `T`），並斷言呼叫前後檔名與 `session.md` 內容不變（C-7 的同一形狀）。**改壞驗證**：把 `_remnants` 的 `T/session.md` 條件拿掉（一律回 `O`）→ folder 斷言紅；把 `_remnants` 刪掉 → waiting 斷言紅。 |
| C-2 | **T-11（legacy／空 `.tmp-` 保守）**：`O`（v1）＋一個空的 `.tmp-`，`F` 不在 → `waiting_ulids` 含 ULID、`outbox_folders` 指 `O`、`outbox_ulids` 不含、檔名不變；`pull` 拒絕。**改壞驗證**：把 `T/session.md` 的判斷改成「`T` 在就算 F1」→ folder 斷言紅（空 `T` 被當最新）。 |
| C-3 | **T-3（下一次寫回先補完）**：承 T-1（真殺）；直接呼叫 `store.stage`（不先跑任何 waiting），在 `folder→.old-` 的 rename 時讀 `O/session.md`，斷言是 **v2**（不是 v1）；同時斷言 hook **至少觸發一次**（`seen` 非空，否則改壞驗證會空過——L3）；stage 成功後 `F` 是 v3、`O`／`T` 不在。**改壞驗證**：拿掉 `stage` 開頭的 `_resolve_swap` → `folder.rename(old)` 不發生，hook 不觸發，`seen` 非空的斷言紅。 |
| C-4 | **T-4b（legacy 放回）**：`O`（v1）、無 `T`；`stage` v3，在 `folder→.old-` 的 rename 時讀 `O/session.md`，斷言是 v1；完成後 `F` 是 v3。**T-15（放回失敗不動檔）**：monkeypatch `Path.rename`，讓 `O→F` 丟 `PermissionError`；`stage` 丟 `StoreError`；`O`／`T` 原樣、`F` 不在、`session.md` 內容不變。 |
| C-5 | **T-8（上傳器補完）**：承 T-1；`upload_batch` → Drive 的 `session.md` 是 v2、outbox 沒有 ULID、`O`／`T` 不在。**T-8b（legacy）**：`O`（v1）、無 `T`；`upload_batch` → Drive 是 v1、`O` 不在。**T-9（背景先修復）**：F1 殘骸；`background.run`（或 `AGORA_UPLOAD=inline` 的 `background.start`）→ 先 `recover_swaps`，`_waiting` 看到並送最新版；Drive 是 v2。**T-9b（push 的 `staged`）**：F1 殘骸；`cache.push(paths, [id], {})` → `staged` 含補完後的 entry，`_arrived_late` 不重送；Drive 是 v2。 |
| C-6 | **T-12（stale 讀者與 live swap）**：F1 殘骸；先呼叫 `waiting_ulids`／`outbox_folders` 記下結果（stale 讀者）；再跑真的 `stage` v3，在 `folder→.old-` 的 hook 裡再呼叫一次兩者並記下；斷言 hook 至少觸發一次、期間回報 waiting／`T`、檔名不變，stage 的 `tmp→folder` 成功、最後 `F` 是 v3。**T-12b（修復撞 live swap）**：F1 殘骸；`stage` 的 `folder→.old-` hook 裡呼叫 `recover_swaps`；斷言它跳過（`O`／`T` 不變），stage 完成後 `F` 是 v3。**T-12c（兩個 stage）**：兩個子行程同 ULID，第一個在 `folder→.old-` 前 sleep；斷言第二個等第一個（時間順序）且最後 `F` 是其中一版、沒有 `O`／`T`（blocking 的驗證；可選，若 CI 時間不穩就只做單元 spy）。 |
| C-7 | **T-13（讀者只讀）**：F1 殘骸；spy `Path.rename`、`shutil.rmtree`、`store._stage_lock`、`store.fcntl.flock`；呼叫 `waiting_ulids`、`outbox_folders`、`outbox_ulids`；斷言四個 spy 都是 0 次，回報如 C-1／C-2。**改壞驗證**：把 `outbox_ulids` 的舊 rename 放回 → rename spy 紅。 |
| C-8 | **T-4（pull 覆蓋）**：承 T-1；`cache.pull` → `(1, 0)`；stderr 恰一次 `<ULID> 還沒上傳，不覆蓋本機這一份`；mirror 與索引是 v1；`O`／`T` 仍在（沒有 rename）。**T-5（`--not-exist-delete`）**：新 session 第一次寫回 v1、`remember`、真殺（Drive 沒有它、`sessions/` 因為另一個 session 而存在）；`pull --not-exist-delete` → `<ULID> 還沒上傳，不能刪`；mirror／索引在；可選：`store.really_gone` spy 斷言沒被呼叫。 |
| C-9 | **T-6（sync）**：承 T-1；`store.sync(throttle=False)`；斷言 mirror／索引的 `session.md` 是 **v2**、stderr 沒有這個 ULID 的「還沒寫完」。**T-6b（中途）**：monkeypatch `Drive.download`，在真的下載之前把殘骸造出來（`F→O`、`T/session.md` 存在），下載之後讓 `_local_ahead` 看到；斷言結束時 mirror／索引是 v2（`_index_outbox` 用 `outbox_folders` 補回）。 |
| C-10 | **T-7（唯讀）**：承 T-1；`names_before`；`outbox_folders` 含 ULID、指 `T`；`waiting_ulids` 的集合相同；`outbox/` 的檔名不變（沒有 rename）；`migrate inventory` 不失敗（可選）。 |
| C-11 | **T-14（`flock` OSError）**：monkeypatch `store.fcntl.flock` 丟 `OSError`；`stage` 仍成功（`F` 是新版）；另造 F1 殘骸後 `recover_swaps` 不丟例外、形狀不變；`waiting_ulids` 仍含 ULID；`pull` 仍拒絕。**改壞驗證**：把 `_stage_lock` 的 `except OSError` 拿掉 → stage 測試紅。 |
| C-12 | **T-16（F＋O 不復活）**：v1 在 `F`、copy 一份 `O`（模擬 swap 後被殺）；`upload_batch` → `O` 不在、Drive 是 `F` 的內容；再跑一次 `upload_batch` → 沒有 `O` 被放回、Drive 不變。**改壞驗證**：拿掉 `_resolve_swap` 的「`F` 在就清 `O`」→ 第二次 `upload_batch` 後 Drive 變成舊版（或 `waiting_ulids` 復活），斷言紅。 |
| C-13 | **T-17（`.done-` 優先）**：`D`（v2）＋`O`（v1）、`F` 不在；`outbox_folders` 指 `D`、`waiting_ulids` 含 ULID；`recover_swaps` 清 `O`、`D` 仍在；`restore_done` 後 `F` 是 v2。**改壞驗證**：拿掉 `_resolve_swap` 的 `done.exists()` 分支 → `O` 被放回、`F` 是 v1，斷言紅。 |
| C-14 | `git diff --stat` 只有四個程式檔與新測試檔；`grep` 沒有第二個 waiting 判斷、沒有把 `.tmp-` 的 flock probe 加回來。 |
| C-15 | 第 6 節的既有測試（扣除 5.2 的兩個斷言）原樣綠；實作報告逐條列出改動的斷言。 |

**改壞驗證（實作者至少跑上表標「改壞驗證」的前五項）**。

### 5.2 既有測試要改的兩個斷言（本設計改變的舊行為）

1. `tests/unit/test_pull_done_window_613.py::test_pull_counts_a_crashed_stage_old_entry_as_waiting`：`waiting_ulids` 不再把 `.old-` 放回；把最後兩行改成「`outbox/<ULID>` 不存在、`.old-` 仍在（pull 沒有 rename）」，其餘（拒絕訊息、mirror 不變）照留。檔名與 docstring 的「put back by waiting_ulids」一起改。
2. `tests/unit/test_migrate_inventory.py::test_inventory_names_the_same_entries_as_the_commands_that_repair_and_repairs_nothing`：U(5)（`.old-`＋空 `.tmp-`）在 v2 是 legacy 殘骸，`outbox_folders`／`waiting_ulids` 都含它；期望集合加上 U(5)，並把「`(ob / U(3)).is_dir()` 且 `.old-` 不在」改成「`.old-` 仍在、沒有 rename」；docstring 的「會放回」改成「只回報」。

這兩個是**行為改變**，不是測試讓步：讀者改名正是 H1 的根；改完之後 `waiting_ulids` 與 `outbox_folders` 仍然一致。

## 6. 受影響的既有測試

在 `041280e` 上**原樣**跑過（沒有改任何程式；暫存探針不在這些檔案裡）。v2 的副本原型上重跑：**415 passed、2 failed**，失敗的就是 5.2 的兩個；其餘 9 個檔的 417 個測試中，415 個綠。

| 檔案 | 為什麼相關 | 結果 |
|---|---|---|
| `tests/unit/test_store.py`（33） | `stage` 的 swap、SIGTERM 在兩個 rename 之間／之後、fsync 的檔案集合 | 33 passed |
| `tests/unit/test_migrate_inventory.py`（36） | `outbox_folders` 與 `waiting_ulids` 的形狀一致；**U(5) 的空 `.tmp-`** | 1 failed（5.2）、35 passed |
| `tests/unit/test_writes_final.py`（17） | `never_confirmed` 在 swap 窗口；`.old-` 當 entry | 17 passed |
| `tests/unit/test_store_raw_copy.py`（26） | stage 中途失敗要清 `.tmp-`；不影響 `.old-` | 26 passed |
| `tests/unit/test_pull_done_window_613.py`（4） | #613 的 `.old-`／`.done-` 拒絕 | 1 failed（5.2）、3 passed |
| `tests/unit/test_cache.py`（62） | pull／push 的全部案例 | 62 passed |
| `tests/unit/test_cli_sync.py`（74） | `.done-`／`.old-` 的上傳與同步、rescue | 74 passed |
| `tests/unit/test_continue_directed_look.py`（96） | `outbox_folders` 的三種形狀、`seen_current` | 96 passed |
| `tests/unit/test_segment_write.py`（69） | stage 的 manifest／崩潰點、上傳 | 69 passed |

L1 漏列的十個單元檔，在副本原型上**全部綠**（432 passed）：`test_cli.py`、`test_cli_fork.py`、`test_background.py`、`test_upload_batch.py`、`test_recall_miss_610.py`、`test_role_recall.py`、`test_search_strict.py`、`test_store_more.py`、`test_sync_child.py`、`test_continue_round_child.py`。加上 `cli.py` 的三處改動（2.4 #15～#17）後，`test_cli.py`／`test_cli_fork.py`／`test_cli_sync.py`／`test_continue_directed_look.py` 再跑一次：**354 passed**。

**integration 沒跑**（`tests/integration/test_background_writes.py`、`test_e2e_sync.py`、`test_import_batch.py`；L1）：它們會碰背景行程與時序，實作 PR 必須跑，並在報告寫結果。

實作 PR 必須**原樣重跑**第 6 節全部與 5.2 改過的兩個檔；若紅，先確認是不是測試在編碼舊的「讀者放回」規則（5.2 的兩個），其他紅了就是判別做錯，不是測試要改。`test_store.py` 的 fsync 測試會數 `os.fsync` 的檔案；新的鎖檔不 fsync，不應該影響它。

## 7. PR 切分

**一個實作 PR**：

- `src/agora/store.py`：2.4 #1～#12（`stage` 的鎖與第一步、故障點、`_remnants`／`_resolve_swap`／`_stage_lock`／`recover_swaps`、`outbox_ulids`／`outbox_folders`／`waiting_ulids`、`_index_outbox`、`upload_batch`、docstring）。
- `src/agora/background.py`、`src/agora/cache.py`、`src/agora/cli.py`：2.4 #13～#17。
- 新測試檔（第 5 節）與 5.2 的兩個既有測試斷言。
- 不含主 spec（第 11 節的字樣由實作 PR 一起改；主 spec 是實作者的，設計只列條文）。

**為什麼不切**：讀者的純化（#3～#6）與 writer 的修復（#1、#7～#9）互相牽制——只改讀者會讓殘骸在下一次寫回前不能上傳（liveness）；只改 writer 而讀者仍 rename 會留著 H1；#10～#17 是同一份定義的呼叫端，分開合會有一段時間同一個形狀在兩個地方有不同答案。docs（本設計、D-51、總圖）在設計 PR；F2／F4 不改（3.1、3.2）。

## 8. 風險、殘留與未決

| # | 內容 | 誰決定 |
|---|---|---|
| R-1 | 狀態目錄所在的檔案系統不支援 `flock` 時，`stage` 不鎖照寫、`recover_swaps` 不修復：F1 形狀仍看得見（pull／sync 拒絕），但要等下一次同 ULID 的 `stage` 才補完／放回上傳。這是降級，不是新的失敗；既有的 upload／pending 鎖也依賴 `flock`（C-11、T-14）。 | 架構師：記錄 |
| R-2 | 同一個 ULID 的並行 `stage`：v2 用 blocking swap lock 讓第二個等第一個，但**不比較內容新舊**（後寫的贏）；`flock` 不可用時退回今天的交錯。今天兩個 stage 共用 `.tmp-<ULID>`、可以互刪 staging；v2 在可鎖時至少不交錯。 | 架構師：記錄（另案決定要不要 per-ULID writer mutex／內容比較） |
| R-3 | F1 的 `.old-` 在往前補完時清掉：它是被 `.tmp-` 取代的舊版，和下一次 `stage` 的 `rmtree(old)` 同一個結果；若 `.tmp-` 本身有問題（不是完整版），v2 只看 `T/session.md` 是不是檔案（C-2 的判別），不驗 header。 | 架構師：記錄；實作者在 T-1／T-3 驗 |
| R-4 | F2 的 `_waiting`→`mirror_one` 競態留下：暫時舊版，上傳＋下一次 sync 補回；`_write_target` 讀舊 header 的影響**未驗**。 | 架構師：不做；要修另開單 |
| R-5 | F4 的 `.bad` 不看：隔離版本不是可送版本；pull 會裝入 Drive 舊版，`.bad` 的內容還在、`bad_count` 會提醒。L5 的「pull 印一行」不在本單（3.2）。 | 架構師：不做；PM 決定是否另開 d |
| R-6 | 修復可能發生在 `pull` 之外的指令（`upload_batch`／背景／`push`）：`pull` 本身不取 upload lock、不修復；只跑 `pull` 的使用者會一直被拒絕，直到下一個會 sync／起上傳器的指令。提醒（`main` 的 `outbox 有 N 筆`）會說；要不要讓 `pull` 也 `kick_uploader` 由 PM 決定（會改 pull 的既有行為）。 | PM（要不要 pull 起上傳器）；架構師：記錄 |
| R-7 | 升級中的另一個舊版 binary 仍會用 v1 的讀者 rename；兩個版本同時跑時，H1 的機制在舊版那一側仍然存在。本設計只保證同一版本內的行程（C-6 的拒絕情境）。 | 架構師：記錄；部署時一起換 |
| R-8 | `state/stage-locks/<ULID>` 一個 session 一個空檔，永不刪；檔案數隨 stage 過的 session 成長（每個約 0 byte）。要清（例如 `delete` 時）另開 d；不在本單。 | 架構師：記錄；PM 決定是否另開 |
| R-9 | macOS 的 `flock` 與目錄 rename 只在 Linux 驗過（原型；`rename` 到非空目錄失敗是 POSIX）。真機 macOS 未驗；CI 也沒有 macOS job（現況）。 | 實作／審查：在 CI／真機確認 |
| R-10 | 只有 `.tmp-`、沒有 `.old-` 的形狀（第一次 stage、還沒有前一版，在 `tmp.rename(folder)` 之前被殺）不在本設計：今天的規則就是 `.tmp-` 不當 entry（`tests/unit/test_cli_sync.py:909` 的「known, unhandled sliver」）。同一把 swap lock 可以判別它是不是殘骸，但要另一條「把完整的 `.tmp-` 當新 entry」的規則與測試（`session.md` 不是原子寫入，不能只憑存在判斷完整）；PM 可另開 d。 | 架構師：記錄；PM 決定要不要另開 |
| R-11 | F1 的 `.old-` 與 `.tmp-` 的 `.update` 同值：`update` 在 `stage` 前由呼叫端算好（`cli.py:265`），寫進 `.tmp-`；前一版是上一次同一個 session 的寫回，`.update` 的來源相同。本席沒有逐案跑 `never_confirmed` 的 F1 形狀（推論）；實作 PR 要在 T-4 或 `_lost_in_cloud` 的測試裡斷言 F1 形狀不會被判成「雲端沒有」。 | 架構師：記錄；實作驗 |
| R-12 | forward completion 的版本沒有寫 cursor（`stage` 的 cursor 在 swap 之後才寫，`:1116-1123`）；下一次 `plan` 的 `_plan_mode` 會因 `previous_raw.md5 != stored.base_md5` 落到 `sealed`／`plain`，整份重切（`:955-960`）。本席**未**用 append 案例實測（推論）；實作 PR 的 T-18（可選）要驗「不會把錯的增量和上一版接起來」。 | 架構師：記錄；實作驗 |
| R-13 | `background.run` 在放掉 upload lock 之後的 `_waiting`（`background.py:102-106`）看不到這一輪之後才形成的殘骸；迴圈會結束，下一個指令的 `kick_uploader` 再接。這是既有的「再看一次」設計，不是資料遺失。 | 架構師：記錄 |
| R-14 | 本席的副本原型不是實作：它沒有跑 integration、沒有跑真的 `continue` agent、沒有 macOS；行號與函式名以 `041280e` 為準，實作 PR 要重新對行。 | 架構師：記錄 |

## 9. 架構清單（給非作者審查者）

1. **模組切割**：`store.py` 增加「每 ULID 的 swap lock」與「殘骸的讀／寫兩個決定」；`background.py`、`cache.py`、`cli.py` 只加呼叫與改用新的 folder 來源。沒有新模組、新設定；新狀態目錄 `state/stage-locks/`（2.4 #7、C-14）。
2. **介面**：`stage`、`outbox_ulids`、`outbox_folders`、`waiting_ulids` 的簽名與回傳不變；`store.recover_swaps(paths) -> None` 是新公開名（三個呼叫端）；`_stage_lock`、`_resolve_swap`、`_remnants` 是模組私有；`cache.pull`、`_pull_agora`、`_waiting` 的介面不變；既有的三種 pull 訊息逐字不變（C-8）。
3. **依賴方向**：`store → stdlib`（`fcntl` 已在用）；`cache → store`；`background → store`；`cli → store`；沒有新邊、沒有環。`recover_swaps` 不 import `background`／`cache`。
4. **SOLID**：S——讀者只回答「有哪些沒確認」、writer 只回答「這個殘骸怎麼收」，兩者不互相寫；O——新的形狀由 `_remnants`／`_resolve_swap` 各一處決定，pull／sync／TUI／上傳不必跟著改；L 不適用；I——不新增讀者介面，`waiting_ulids` 已是既有入口；D——`cache`／`background`／`cli` 依賴 `store` 的公開名，沒有反向依賴。
5. **一致性**：`waiting_ulids` 仍是「還沒被 Drive 確認」的唯一定義；`.old-` 的放回從讀者移到 writer（第 2.2 節的理由、第 11 節的 spec 字樣）；`.done-` 的 `_set_aside` 不動；`never_confirmed` 自己看 `.old-` 的既有規則不動（R-11）。`outbox_ulids` 的語意縮成「只有 `F`」，其三個呼叫端已改（2.4 #14～#17）。
6. **契約**：C-1～C-15 逐條對到第 5 節；沒有消除的窗寫在 3.1、3.2、R-1～R-14。
7. **不重做 #610／#613**：`sync` 的 `guard`／`_local_ahead` 與 pull 的 `_waiting` 都不改一行；本設計只讓它們共用的 `waiting_ulids` 認得新形狀，並把 `_index_outbox` 的 folder 來源改成 `outbox_folders`（同一份 `_remnants`）。
8. **範圍**：一個實作 PR（7）；主 spec 三處字樣（11）；F2／F4 不改（3.1、3.2）。
9. **落點**：D-51 與總圖（`docs/architecture/overview.md` 的 #613 節與 #640 節）隨本設計在同一個 commit 更新。

## 10. 決策 D-51（提案，v2）

完整的一列在 `docs/architecture/decisions.md` 的 D-51（與本文件同一個 PR）。摘要：

- 讀者（`waiting_ulids`／`outbox_folders`／`outbox_ulids`）只回報，不 rename、不 rmtree、不取鎖；F1 形狀（`F` 不在、`O` 在、`T/session.md` 是檔案）以 `T` 為最新版，legacy 以 `O` 為最新版。
- writer 在該 ULID 的 swap lock（`state/stage-locks/<ULID>` 的 `flock(LOCK_EX)`）下修復：F1 往前補完（`T→F`）並清 `O`；legacy 放回（`O→F`）；`F` 或 `D` 在時清 `O`。`stage` 第一步、`upload_batch`、`background`、`push` 是入口。
- `flock` 的 `OSError` 一律降級（stage 不鎖照寫、修復跳過、讀者照回報），不丟例外。
- 判斷只有一處（讀者 `_remnants`、writer `_resolve_swap`）；pull、sync、TUI、提醒、上傳都跟著。
- F2 不改（暫時舊版，上傳＋sync 補回）；F4 不改（`.bad` 不是可送版本，隔離版本仍在）。
- 主 spec 三處字樣（第 11 節）；一個實作 PR。

完整改動見 2.4，契約見第 4 節，測試見第 5 節。

## 11. 主 spec 的字樣（實作 PR 一起改）

設計只列條文，主 spec 由實作者改。三處都在 `openspec/specs/session-sync/spec.md`：

1. **`:357`**（搬遷盤點只讀 metadata）：「以及下次指令會放回的 `.old-<ULID>`」→「以及 `.old-`／`.tmp-` 的 stage swap 殘骸（放回或往前補完由持有該 ULID 交換鎖的 writer 做）」。
2. **`:364`**（`outbox_legacy`）：「含 `.done-` 與可放回的 `.old-<ULID>`」→「含 `.done-` 與 `.old-`／`.tmp-` 殘骸」。
3. **`:463`**（同步不得丟掉或覆蓋本機尚未確認上傳的版本，第一類）：「或被暫存為 `.old-`／`.done-`」→「或被暫存為 `.old-`／`.tmp-`／`.done-`（stage swap 的殘骸）」。

不改的：`:78` 的 pull 條文說「在 outbox」，D-49 已經把它定義成 `waiting_ulids`；本設計只是讓 `waiting_ulids` 多認 `.tmp-`，不新增第二個定義。`:32`（push 先送 outbox）不受影響；`.old-`／`.tmp-` 是 dot 名，既有「以 `.` 開頭的檔不上傳」已涵蓋（`session-sync:32`）。
