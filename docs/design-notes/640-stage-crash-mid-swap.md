# #640：`stage` 中途被殺（`.old-`＋`.tmp-`）時，「還沒上傳」要看得到（設計 v5）

- 單：#640（d，架構師必經）。設計由架構師寫（**作者模式**）：架構師不審自己的設計，要由非作者照第 9 節的架構清單審過才算核准。
- 依據的程式現況：main `041280e`。**行號以這個 commit 為準**；引用的程式原樣照抄，省略處用 `…`。
- 版本：**v5**（2026-11-30）。狀態：設計提案（第 4 次退回後照 J-640-5 做四件文字修正：中 1 (b)、低 1～低 3；範圍、契約編號與測試不動），等非作者審查（rev-42 只驗這四條）。
- 寫法：讀碼＋本席在副本的暫存原型（`/tmp/opencode/rev640-v4`，`agora.__file__` 指到副本；跑完不進 repo）＋既有測試在副本跑（第 6 節）。v5 只改文字，沒有重跑探針與測試（第 1.3、6 節沿用 v4 的結果）。假 rclone；沒有連真的 Drive；沒有跑真的 `continue` agent；integration 的 `test_pull_push.py` 在此環境跳過；macOS 未驗。
- 結論先講：
  1. **F1 成立**（1.1、1.2）：`stage` 在 `folder.rename(old)` 與 `tmp.rename(folder)` 之間被殺，`outbox/<ULID>` 不在、`.old-` 與 `.tmp-` 都在；`waiting_ulids` 看不到這個 id，`pull` 與 `sync` 會把 Drive 的舊版裝進 mirror／索引，下一次 `stage` 再刪掉 `.old-` 與 `.tmp-`。
  2. **範圍照 J-640-3 的 (1)～(4)**：讀者看得到 F1（不改名）、`stage` 第一步往前補完、`delete` 清 `.old-`／`.tmp-`、`background._waiting` 改用 `store.waiting_ulids`。其餘（v2 的鎖、上傳器修復、新狀態目錄、新公開名）整段拿掉，改列在第 8 節「已知限制與後續（另開 d）」。
  3. **plain `.old-` 的放回不動**：沒有 `.tmp-` 的 `.old-` 仍由既有的 `outbox_ulids` 放回；v2 的兩個既有測試改動因此撤回（5.2）。
  4. **修復只有一個 writer**：同 ULID 的 `stage` 第一步；沒有鎖，沒有上傳器修復，沒有新的跨模組名。補完的完成判斷照 J-640-4 的 M-1：只有 `T` 已不存在且 `F` 是目錄才算完成；`F` 是目錄、`T` 還在 → `StoreError`（2.3、C-6／C-7、T-5b；這個保護只對那一次呼叫，見 C-7、L-2）。
  5. 範圍：`src/agora/store.py`、`src/agora/background.py`、`src/agora/cli.py` 的 `delete`，加新測試檔；一個實作 PR。
  6. 已知限制（J-640-3 (5)、J-640-4 的 M-2／M-3、J-640-5）：沒有下一次寫回的 session 停在 waiting，最新版留在 `.tmp-`，上傳延後到下一次同 ULID 的 `stage` 或 `delete`；非節流的本機 `sync` 會把 `.tmp-` 索引起來，`search`／`continue` 看得到它；`restore_done` 把舊 `.done-` 放回 `F` 會遮住 F1（M-2）；`cloud_missing` 的 rescue 會刪掉 `O`／`T`（M-3）；M-1 的 `StoreError` 只保護那一次呼叫，`F` 被佔住時下一次 `stage` 會刪 `O`／`T`（後果與 M-2 同型）。都在第 8 節。

## 修訂紀錄

| 版本 | 內容 |
|---|---|
| v1 | 初版：F1 的重現、呼叫端清單、修法選項 (a)(b)(c)、F2／F4 結論、C-1～C-11、測試清單、PR 切分、D-51 |
| v2 | 回應 `REPORT-640-design-review.md`（H1、M1、M2、M3、L1～L6、S1～S3）與 J-640-1：讀者只回報（不 rename、不 probe）；修復移到 `stage` 第一步與上傳器（upload lock 下），用每 ULID 的鎖互斥；F1 往前補完、plain `.old-` 放回、`.old-`＋`outbox/<ULID>` 清掉舊版；契約、測試、風險全部重編；新增 spec 字樣三處（第 11 節）。 |
| v3 | 回應 `REPORT-640-design-review2.md`（高 H-1、中 M-1～M-3、低 D-1／D-2、S-1～S-3）與 **J-640-3**：只留 (1)～(4)——讀者看得到 F1、`stage` 第一步往前補完、`delete` 清殘骸、`background._waiting` 改用 `store.waiting_ulids`；**拿掉** v2 的鎖、上傳器修復、新狀態目錄與新公開名，改列第 8 節。契約、測試、PR 切分重寫；plain `.old-` 的行為不動，v2 的兩個既有斷言改動撤回。 |
| v4 | 回應 `REPORT-640-design-review3.md`（中 M-1～M-3、低 L-1～L-4）與 **J-640-4**：M-1 的完成判斷改成「只有 `T` 已不存在且 `F` 是目錄才算完成；`F` 是目錄、`T` 還在 → `StoreError`」，加 T-5b（L-3 一併關掉）；M-2 的 `restore_done` 遮蔽序列寫進 L-2；M-3 的 rescue `rmtree` 列進 1.4／2.4、C-9 旁註明「rescue 不保留 T」、加 T-9，後果列 L-8；L-1 補 7 個既有測試（含 integration 的跳過原因）；L-2 補 4 個呼叫端；L-4 已由 PM 還原，未列入。 |
| v5 | 回應 `REPORT-640-design-review4.md`（中 1、低 1～低 3）與 **J-640-5**：中 1 選 (b)——不改程式、不加新格；C-7 與 L-2 明寫「M-1 的 `StoreError` 只保護那一次呼叫；`F` 被別的版本佔住時，下一次 `stage` 會刪 `O`／`T`，後果與 M-2 同型（資料遺失），列入後續 d」，T-5b 註明只是第一次呼叫的保護。低 1：完成判斷全文（含 v4 列的同一句）與 D-51、總圖統一成「`F` 是目錄」。低 2：F2 的拒絕理由改成「要消除需要寫入者互斥，另案」。低 3：T-9 標明是「既有損失的釘子」。只改文字，範圍、契約編號與測試不動；第 1.3、6 節的探針與測試結果沿用 v4（未重跑）。 |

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

所以在這個形狀，`waiting_ulids` 回空集合；`.old-` 裡那一版與 `.tmp-` 裡的最新版對所有讀者都不存在。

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

**sync**：`_local_ahead`（`store.py:3297-3307`，原樣）：

```python
    if ulid in guard or index.md5(ulid) != before.get(ulid):
        return True
    return ulid in waiting_ulids(paths)
```

`sync` 的 guard 也是 `waiting_ulids`（`:3348`），changed 迴圈在下載之後問 `_local_ahead`（`:3426-3433`）。這個形狀不在 guard、也不在 `_local_ahead` 的當下判斷，sync 就下載 Drive 舊版並 `index.put`；`_index_outbox`（`:1351-1362`）用的 `outbox_ulids` 也不認 `.old-`／`.tmp-`，所以沒有把本機版本補回 mirror／索引。

**下一次寫回**：`stage` 一開始 `shutil.rmtree(tmp)`（`:1042`），swap 前 `shutil.rmtree(old)`（`:1097`），swap 後再 `rmtree(old)`（`:1101`）。`.old-` 與 `.tmp-` 都會被刪掉；如果 mirror／索引已被 pull 或 sync 換成 Drive 舊版，那一版就沒有任何地方留著。

### 1.3 探針（本席自己跑）

在副本 `/tmp/opencode/rev640-v4`（`agora.__file__` 指到副本；假 rclone；`tests/conftest.py` 的 `isolated_home`）跑：

- **新行為探針**：`tests/unit/test_probe_640v4.py`（副本，12 個 pytest 測試，跑完不進 repo）——F1 的回報與唯讀、pull 拒絕、`--not-exist-delete` 拒絕、sync 跳過並索引 `.tmp-`、下一次 `stage` 把 `.tmp-` 當被替換的版本、補完後又失敗時保留補完版、補完失敗不動 `.old-`／`.tmp-`、`F` 是目錄且 `T` 還在時補完丟錯（T-5b）、`delete` 後不復活、背景不把 F1 當完成、`seen_current` 不走快路徑、F1＋`cloud_missing` 的 rescue 不保留 `T`（T-9）。全部 12 passed。
- **既有測試**：第 6 節的 27 個單元檔 **1229 passed**，沒有改任何斷言（v2 的兩個改動撤回）；integration 的 `test_pull_push.py` 1 skipped（opencode 2.x 的整合指令）。

### 1.4 所有讀 `waiting_ulids`／`outbox_ulids`／`outbox_folders`／`_index_outbox` 的呼叫端，與其他會碰到 F1 的既有路徑

「F1」＝`outbox/<ULID>` 不在、`.old-`（前一版）與 `.tmp-`（這次 stage 的新版，`session.md` 已在）都在。行號以 `041280e` 為準；「驗」欄：**原型**＝本席在副本跑過；**設計**＝第 5 節有測試；**推論**＝只讀碼、沒有跑。

**(A) 直接讀 `waiting_ulids`**

| 呼叫端 | 它問什麼 | v5 下（F1） | 驗 |
|---|---|---|---|
| `store.outbox_count`（`store.py:1136-1137`）→ `main` 的提醒（`cli.py:3383`）、`cmd_delete` 收尾要不要起上傳器（`cli.py:2973`） | 有幾筆未上傳 | 1：印 `outbox 有 1 筆未上傳`；`delete` 收尾可能起一個送不出去的上傳器（既有行為；後果見第 8 節 L-1） | 推論（`outbox_count` 是一行） |
| `store.kick_uploader`（`store.py:3188`） | 要不要起背景 | 啟動；背景送不出去，會留下來（第 8 節 L-1） | 推論 |
| `store._local_ahead`（`store.py:3297-3307`） | sync 這一輪可不可以動這個 id | true：sync 不丟、不蓋索引列 | 原型（T-3） |
| `store.sync` 的 guard（`:3348`）、中途的 `staged`（`:3459`）、`unlink` 條件（`:3430`） | 這一輪開始／當下在不在等待 | 在：這一輪不比對、不下載；`_index_outbox` 用 `outbox_folders` 把 `.tmp-` 的最新版寫回 mirror／索引 | 原型（T-3） |
| `tui.agora_rows`（`tui.py:106`） | 雲端欄 | 顯示「未上傳」 | 推論 |
| `cli._lost_in_cloud`（`cli.py:343`） | 是不是本機還沒上傳的（不是別台刪的） | waiting true；`never_confirmed` 看 `.old-`（`F` 不在時的既有規則；`T` 不參與）→ 未確認的新 session 回 `False`（ours）、不單查；本來就是更新則照原本路徑 | 推論 |
| `cli.cmd_search`（`cli.py:498`） | 列的「未上傳」標記 | 加標記 | 推論 |
| `cli._staged_as`（`cli.py:1345-1352`） | 有沒有只 staged 的 rescue | `waiting_ulids` 含 F1，但這支只看 `outbox/<ULID>`／`.done-`，讀不到 `.tmp-` → 跳過；rescue 的行為與今天相同（L-5） | 推論 |
| `cli._wait_target_settled`（`cli.py:2129`、`:2139`） | 目標的上傳還在不在跑 | 等上傳／收尾；F1 沒有上傳者能送，最多等到 15 秒的逾時再走（`cli.py:2120`） | 推論 |
| `cli` 的週期寫回（`cli.py:1864`） | `saved is None` 時怎麼說 | 用 `outbox_ulids`，不含 F1 → 不主動起上傳器；下一次週期寫回自己的 `stage` 會補完 | 推論 |
| `cache._waiting`（`cache.py:216-225`）→ pull 的三處（`cache.py:173`、`:239`、`:260`） | pull 可不可以動這個 id | true：拒絕覆蓋、拒絕 `--not-exist-delete`、統計算 pulled | 原型（T-2、T-2b） |

**(B) 經 `outbox_ulids`／`outbox_folders`／`_index_outbox`**

| 呼叫端 | v5 下（F1） | 驗 |
|---|---|---|
| `store.upload_batch`（`store.py:2290`） | `outbox_ulids` 不含，`.tmp-` 也不送；殘骸留在原地（L-1） | 原型（T-7） |
| `store._index_outbox`（`:1351-1362`） | 改用 `outbox_folders`；F1 指到 `.tmp-`，`remember` 最新版 | 原型（T-3） |
| `store.outbox_folders`（`:1217-1233`）→ `migrate.outbox_legacy`（`migrate.py:248`）、`store.seen_current`（`:1707`） | 含 F1（唯讀、不 rename）；`seen_current` 的 `local()` 因此回 `None`，走完整同步；`migrate` 把它算成 outbox 的 entry | 原型（T-8）；`migrate` 推論 |
| `cli._uploaded`（`cli.py:288`） | inline 背景對 F1 回 `FAILED`（T-7），所以不會被當成已上傳；走「上傳失敗，已存入 outbox」 | 推論 |
| `background._waiting`（`background.py:38-52`） | 改用 `waiting_ulids`：含 F1，版本是 `(ulid, None)`；`run` 不會說「結束、剩下 0」，inline `start` 回 `FAILED` | 原型（T-7） |
| `cache.push` 的 `staged`（`cache.py:309`）→ `_arrived_late`（`cache.py:95-105`） | 仍用 `outbox_ulids`，不含 F1；`push` 不補完 F1（L-1） | 推論 |

`store.never_confirmed`（`:1551-1573`）不經 `_restorable_old`，它自己已經把 `.old-` 當成 entry（`if not folder.is_dir(): folder = paths.outbox / f".old-{ulid}"`）；F1 形狀它回答的是前一版有沒有 `.update`。本設計不動它；實作 PR 要用既有測試或 T-2 的形狀斷言它不會把 F1 判成「雲端沒有」（推論）。

**(C) 不經這四個函式、但會讀或動 F1 的既有路徑**（J-640-4 的 L-2／M-3）

| 呼叫端 | 它做什麼 | v5 下（F1） | 驗 |
|---|---|---|---|
| `cli._save`（`cli.py:265`） | 寫回前問 `store.never_confirmed`，決定 `stage` 的 `update` | 讀 `O`（`F` 不在時的既有規則）；`O` 沒有 `.update` → `update=False`，有 → 照呼叫端；`T` 的 `.update` 不參與這一行 | 推論（讀碼） |
| `cli.cmd_delete`（`cli.py:2943`） | 刪除前問 `never_confirmed`，決定垃圾桶佇列的 never_confirmed 標記 | 讀 `O`（`F` 不在時的既有規則）；只影響佇列標記（Drive 可能收過哪一版），不影響本設計的 waiting | 推論（讀碼） |
| `store.sync` 的 kick 訊息（`store.py:3356`） | `if kick and (waiting := waiting_ulids(paths))` | F1 計入，會印「背景上傳中，1 筆」或「outbox 還有 1 筆沒上傳成功」；這一輪仍照 guard 跳過下載 | 原型（T-3 的同一輪） |
| `background.process_trash_queue`（`background.py:69`） | `never_confirmed=store.queue_never_confirmed(...)` | 讀 delete 寫的佇列標記，不讀 outbox；F1 不影響 | 推論（讀碼） |
| `cli` rescue 收尾（`cli.py:1721-1723`） | `is_new` 的 rescue 在 mint 後把 `("", ".old-", ".tmp-")` 都 `rmtree` | F1＋`cloud_missing` 的接續會刪掉 `O` 與 `T`（`T` 是最新完整版）；這是既有行為，T-9 釘住結果，後果與後續見 L-8 | 原型（T-9） |

## 2. 修法：J-640-3 的範圍（v5）

### 2.1 J-640-3 逐項處置

| J-640-3 | 處置 | 落在 |
|---|---|---|
| (1) 讀者只回報、不改名；`waiting_ulids` 在 F1 形狀算「還沒上傳」，pull／sync／TUI／提醒因此拒絕或跳過；既有 plain `.old-` 放回不動；不加鎖、不改上傳器 | **採用**。新增唯讀的 `_swap_remnants`（F1 → `.tmp-`）；`waiting_ulids` 與 `outbox_folders` 用它；`outbox_folders` 也讓 `seen_current` 走完整同步、`_index_outbox` 把最新版寫回；`outbox_ulids` 與 `_restorable_old` 的 plain `.old-` 放回照舊 | 2.3、2.4 #3～#7、C-1～C-5 |
| (2) `stage` 第一步遇到 F1 往前補完（`tmp→folder`，輸的 `FileNotFoundError` 視為對方已完成），之後照常；補不起來丟 `StoreError`、不動 `.old-`／`.tmp-` | **採用**，完成判斷照 J-640-4 的 M-1 收緊：只有 `T` 已不存在且 `F` 是目錄才算完成；`F` 是目錄、`T` 還在 → `StoreError`。只在 `stage` 自己、在任何刪除之前；共用 `_swap_remnants` 的形狀判斷 | 2.3、2.4 #1～#2、#4、C-6～C-8、T-5b |
| (3) `delete` 一併清 `.old-`／`.tmp-`（高 H-1） | **採用**。`cmd_delete` 的 `rmtree` 加兩行 | 2.4 #10、C-9 |
| (4) `background._waiting` 改用 `store.waiting_ulids`（中 M-1） | **採用**。一行；版本是 `(ulid, None)` 也表示「還沒完成」 | 2.4 #9、C-10 |
| (5) 範圍外、另開 d：沒有下一次寫回的修復（上傳器端補完＋每 ULID 的鎖，含 v2 審查的 M-2／M-3） | **不做**，寫成第 8 節 L-1／L-2；第 3 輪審查 M-2 的遮蔽序列在 L-2，M-3 的 rescue 在 L-8；由 PM 在本單收尾時開 d | 第 8 節 |

上一輪（v2）的三個新問題：**H-1**（delete 後 F1 殘骸被上傳器復活）由 (3) 關掉；**M-1**（`background._waiting` 仍 F-only，recover 被跳過時回報 `FINISHED`）由 (4) 關掉；**M-2**（其他 F／O／T 寫入者不在同一把鎖下）與 **M-3**（blocking 沒有逾時）隨 v2 的鎖整段拿掉，列為第 8 節的已知限制，不在本單。**D-1**（`overview.md:269` 把未實作寫成現在式）與 D-51 的版本字樣在同一輪修；**D-2**（缺 H-1／M-1／M-2 的測試）由 T-6、T-7、T-4／T-4b／T-5 補（M-2 的交錯本身不在本單，見 L-2）。第 3 輪審查（`REPORT-640-design-review3.md`）的 M-1～M-3 是另一組編號：M-1 由本版的完成判斷與 T-5b 關掉；M-2 寫進 L-2；M-3 寫進 L-8、由 T-9 釘住。

### 2.2 選了什麼、為什麼

**選 J-640-3 的 (1)～(4) 為全部範圍；v2 的鎖與上傳器修復整段不採。** 理由：

1. **v2 的修復把寫入者擴到 7 個以上、波及四個檔**（`restore_done`、`_put_back`、上傳器的 set-aside、`_claim_rescue_entry`、rescue 的 `rmtree`、`delete`、`stage`），每輪審查都長出新縫；PM 在 J-640-3 判斷設計成本已超過「兩個 rename 之間被殺」這個窄窗的價值。v5 只修「不再丟資料」的最小路徑。
2. **讀者只回報、writer 只補完**：F1 的最新完整版是 `.tmp-`（1.1 的寫入順序：`session.md` 在 `:1091` 寫入、`:1094` fsync 之後才進 swap）；`stage` 第一步把它改名 `outbox/<ULID>`，之後照常換成這一輪的新版。這樣「被這一輪替換的版本」是 `.tmp-` 的內容，不是 `.old-` 的舊版；T-4 斷言 `folder→.old-` 時讀到的是補完版。
3. **為什麼不做上傳器端的修復**：J-640-3 (1) 明示不改上傳器；沒有下一次寫回時，殘骸停在 waiting（L-1）。非節流的 `sync` 會把 `.tmp-` 寫進 mirror／索引（`_index_outbox` 改用 `outbox_folders`），所以下一次完整同步之後 `search` 看得到最新版；只有「送上 Drive」延後。
4. **為什麼保留 `outbox_folders` 與 `_index_outbox` 的改動**：只改 `waiting_ulids` 時，sync 會跳過下載，但 mirror／索引停在崩潰前的版本；`search`／TUI 看到的是那一版，`seen_current` 也可能走快路徑。`outbox_folders` 指到 `.tmp-` 讓 `seen_current` 回 `None`、`_index_outbox` 在非節流的 sync 把最新版補進 mirror／索引（T-3 斷言 mirror／索引是 v3），讀者看到的是最新版。這兩個仍是讀者／索引，沒有鎖；它們不是「下一次寫回的內容從哪裡來」的保證——寫回的內容是 agent 的 export，不是 mirror 的 `session.md`。
5. **不採 v1 的「讀者放回」**：H1 的執行者是「讀者記下 `.old-` 後再 rename」；v5 對 F1 不讓讀者 rename（T-1 斷言），放回只保留既有的 plain `.old-` 路徑（C-2）。
6. **不採「只計入、不補完」**：下一次 `stage` 的 `rmtree(tmp)`（`:1042`）會先刪掉 `.tmp-`；不在那之前把它改名，`T` 的內容就不會被當成這一輪替換的版本。T-4 斷言 `folder→.old-` 時讀到的是 `T`。

### 2.3 F1 的完整規則（定義）

以 `<ULID>` 為單位，`F`＝`outbox/<ULID>`、`O`＝`outbox/.old-<ULID>`、`T`＝`outbox/.tmp-<ULID>`、`D`＝`outbox/.done-<ULID>`：

- **F1**：`F` 不在、`O` 是目錄、`T/session.md` 是檔案。最新完整版是 `T`；`O` 是被 `T` 取代的舊版。
- **plain `.old-`**：`F` 不在、`O` 是目錄、`.tmp-<ULID>` 不存在。唯一完整版是 `O`；既有 `outbox_ulids` 會把它放回（C-2）。
- **partial `.tmp-`**：`F` 不在、`O` 在、`T` 在但 `T/session.md` 不是檔案（空目錄或寫到一半）。不是 F1；維持現況（不放回、不計 waiting；L-4）。
- **T-only**：`F`、`O` 都不在、只有 `T`。不是 entry（第一次 stage 在 swap 前被殺；既有 `tests/unit/test_cli_sync.py:909` 的 known sliver；L-4）。
- **live swap**：`stage` 正在寫 `T` 或已到兩個 rename 之間。讀者分不出它與 F1，也不需要分：讀者只回報（T-1）；`stage` 的第一步對同 ULID 的殘骸做補完（T-4／T-5）。

**讀者**（對 F1 不 rename、不 rmtree、不取鎖）：

- `_swap_remnants(paths)`：`{ULID: T}`，只收 2.3 的 F1；`F` 在、`O` 不在、或 `T/session.md` 不是檔案時不收。
- `waiting_ulids`＝`outbox_ulids`（只有 `F`）∪ `_set_aside`（`D`）∪ `_swap_remnants`（`T`）。
- `outbox_folders`：`F` 優先，`O`（plain）次之，`D` 再次，最後 `T`（F1）；唯讀。
- `outbox_ulids`：只有 `F`；plain `.old-` 的放回照舊（C-2）。
- `_index_outbox`：用 `outbox_folders`，把 F1 的 `T` 寫進 mirror／索引。

**writer**（只有 `stage` 的第一步）：

- `_finish_crashed_swap`：F1 存在時，在任何刪除之前 `T.rename(F)`，成功後 `rmtree(O)`；之後照常寫新的 `T`、swap。rename 失敗時，**只有 `T` 已不存在且 `F` 是目錄**才算另一個 finisher 已完成（它把 `T` 改名成 `F`），完成後同樣清 `O`；`F` 是目錄、`T` 還在（`F` 被別的寫入者放回，不是這份 `T`）或其他任何情形 → `StoreError`，`O`／`T` 不動（C-7、T-5b）。

### 2.4 完整改動清單（只在這裡寫一次；其他節只指回這張表）

行號以 `041280e` 為準。`store.py`：

| # | 位置 | 現在 | 改成 | 影響 |
|---|---|---|---|---|
| 1 | `stage`（`:1037-1043`） | `shutil.rmtree(tmp)` 前沒有修復 | 路徑算好、`outbox.mkdir` 之後，先 `_finish_crashed_swap(paths, ulid, folder, tmp, old)`，再 `rmtree(tmp)` | 下一次寫回不會先刪掉 `.tmp-` 的最新版 |
| 2 | `stage` 的 swap（`:1099-1100`） | 直接 rename | `folder.rename(old)` 之後加 `_fault("between-swap-renames")`（只在 `AGORA_TEST_FAULT` 等於該字串時 `os._exit(137)`） | 測試可以在兩個 rename 之間真的被殺 |
| 3 | 新 `_swap_remnants`（模組私有；放在 `_restorable_old` 之後 `:1205`） | 無 | 唯讀回報 F1（2.3）；`F` 在、`O` 不在、`T/session.md` 不是檔案時不回報 | 讀者的同一個形狀判斷 |
| 4 | 新 `_finish_crashed_swap`（模組私有） | 無 | 用 `_swap_remnants` 判斷；`T→F`、清 `O`；失敗後只有 `T` 已不存在且 `F` 是目錄才算完成，否則 `StoreError`、不動 `O`／`T` | writer 的唯一補完點；完成判斷見 C-6、T-5b |
| 5 | `outbox_folders`（`:1217-1233`） | `F`＋`_restorable_old`＋`_set_aside` | 再加 `_swap_remnants`（`setdefault`，`F`／plain `O`／`D` 優先） | 唯讀清單看得到 F1 的最新版 |
| 6 | `waiting_ulids`（`:1250-1263`） | `outbox_ulids ∪ _set_aside` | 再 `∪ _swap_remnants` | F1 算「還沒上傳」 |
| 7 | `_index_outbox`（`:1351-1362`） | `outbox_ulids`＋`_set_aside` | `outbox_folders(paths)` | F1 的最新版進 mirror／索引 |
| 8 | `_restorable_old`／`outbox_ulids`／`outbox_folders`／`waiting_ulids` 的 docstring（`:1194-1205`、`:1208-1209`、`:1217-1222`、`:1250-1256`） | 說 `.tmp-` 一律代表進行中、`outbox_ulids` 會放回 | 說「plain `.old-` 由 `outbox_ulids` 放回；F1 由 `_swap_remnants` 回報、由 `stage` 第一步補完」 | 只改文字；不列入契約 |

`background.py`：

| # | 位置 | 改成 |
|---|---|---|
| 9 | `_waiting`（`:47`） | `store.outbox_ulids(paths)` → `store.waiting_ulids(paths)`；F1 的 md5 讀不到時是 `(ulid, None)`，仍是「還沒完成」 |

`cli.py`：

| # | 位置 | 改成 |
|---|---|---|
| 10 | `cmd_delete`（`:2945-2947`） | `rmtree(outbox/<ULID>)`、`rmtree(.done-<ULID>)` 之後，再 `rmtree(.old-<ULID>)`、`rmtree(.tmp-<ULID>)`（已刪的 session 不得被上傳器復活） |
| 11 | **既有，不改**：`continue` 的 rescue 收尾（`:1721-1723`） | `is_new` 的 rescue 在 mint 後 `rmtree` 的 `prefixes` 含 `""`、`.old-`、`.tmp-`（沒有自己認領 `.done-` 時）；F1＋`cloud_missing` 的接續會把 `O`／`T` 刪掉，`T` 的最新版不保留。由 T-9 釘住；後果與後續見 L-8 |

**同一個判斷只有一處**：讀者是 `_swap_remnants`（`waiting_ulids`、`outbox_folders`、`_index_outbox` 共用）；writer 是 `_finish_crashed_swap`，它也用 `_swap_remnants` 判形狀。`outbox_ulids` 只回答「有沒有一個名字恰為 ULID 的 entry」，plain `.old-` 的放回照舊。

**不做的事**（不在這張表）：

- 不改 `cache.py`（pull 讀 `waiting_ulids`，形狀自動涵蓋）。
- 不改 `store.upload_batch`／`store.push_outbox`／`cache.push` 的送出流程；`upload_batch` 不送 F1（T-7），`push` 也不補完（推論；L-1、C-11）。
- 不改 `store.mirror_one`、`store.sync` 的演算法、`_local_ahead`、`_set_aside`、`never_confirmed`、`outbox/.bad`（F4）、`_waiting` 到 `mirror_one` 之間（F2）。
- 不改 `_restorable_old` 與 `outbox_ulids` 對 plain `.old-` 的放回；不改 `outbox_ulids` 的「只有 `F`」語意。
- 不加鎖、不改上傳器、不加新狀態目錄、不新增公開名；不新增設定。
- 不改 `continue` 的 rescue 收尾 `rmtree`（`cli.py:1721-1723`；既有行為，2.4 #11、T-9、L-8）。
- 不在 `delete`／`migrate` 之外**新增**清殘骸；`cli.py:1721-1723` 的既有 `rmtree` 不動；不改 swap 的 rename 順序或 layout；不做 `renameat2(RENAME_EXCHANGE)`、symlink 版本目錄。

## 3. F2、F4 的結論（不改；理由只在這裡）

**F2 不改**：`_waiting` 回答之後、`mirror_one` 下載之前有競態。要消除需要寫入者互斥，另案（或下載到暫存檔、套用前再驗一次，仍有同樣的窗）。後果是暫時的：上傳確認後下一次 sync 把 mirror／索引補回。`_write_target` 讀舊 header 的影響是推論、未驗。要修的是「用舊列表判 raw／套用」的整個問題，不是 #640 的 waiting 定義，另開單。`pull` 的統計仍是 `(1, 0)`。

**F4 不改**：`outbox/.bad` 是「讀不懂、不能送」的隔離區，不是「還沒確認上傳的可送版本」。計入 `waiting_ulids` 會讓 sync 的 guard 一直跳過這個 id、Drive 之後有好的新版本也收不到；每個指令都說「1 筆未上傳」、每次 kick 一個不能處理它的上傳器。隔離版本仍在 `.bad/<ULID>`，`bad_count` 每個指令都提醒（`cli.py:3390`）。`pull` 會把 Drive 舊版裝進 mirror／索引；本機的壞版本仍在 `.bad`。L5 的「pull 印一行」由 J-640-2 裁定不做。

## 4. 契約

用語同 2.3（F／O／T／D；F1、plain `.old-`、partial `.tmp-`、T-only）。「等待中」＝`ulid in store.waiting_ulids(paths)`，仍是唯一定義。

| # | 契約 |
|---|---|
| C-1 | **讀者看得到 F1、不動它**：F1 存在時，`waiting_ulids` 含 ULID、`outbox_folders[ULID]` 指到 `T`、`outbox_ulids` 不含。這三個函式呼叫前後，這一個 ULID 在 `outbox/` 的檔名，以及 `O/session.md`、`T/session.md` 的內容不變（T-1 用 rename／rmtree spy 與前後 md5 斷言）。**拒絕情境**：`F` 在 → 不是 F1（plain entry）；`O` 不在 → 不是 F1；`T/session.md` 不是檔案 → 不是 F1（partial `.tmp-`，L-4）。 |
| C-2 | **plain `.old-` 照舊**：`F` 不在、`O` 在、`.tmp-<ULID>` 不存在時，`outbox_folders` 在 `outbox_ulids` 之前呼叫回 `O`（唯讀）；`outbox_ulids` 仍把 `O` 改名成 `F`；之後 `outbox_folders` 回 `F`；`waiting_ulids` 兩次都含 ULID。既有測試 `test_pull_counts_a_crashed_stage_old_entry_as_waiting` 與 `test_inventory_names_the_same_entries_as_the_commands_that_repair_and_repairs_nothing` 原樣綠（第 6 節）。**不含**：partial `.tmp-`（L-4）。 |
| C-3 | **pull**：F1 存在、Drive 列表有這個 id 而且 `session.md` 與本機索引列不同 → `pull` 不呼叫 `mirror_one`／`ensure_raw_file`／`index_file`、不呼叫 `Drive.download`、不寫索引列、不刪 mirror；mirror 與索引列保持呼叫前的前一版；stderr 恰一行 `<ULID> 還沒上傳，不覆蓋本機這一份`（`pull k/N` 照舊）；回傳 `(1, 0)`；結束碼 0。F1 存在、Drive 列表沒有這個 id、`pull --not-exist-delete` → 不呼叫 `forget_local`、不呼叫 `really_gone`；索引列與 mirror 都在；stderr 恰一行 `<ULID> 還沒上傳，不能刪`；結束碼 0。**拒絕情境**：`_waiting` 回答 false 之後才形成 F1（F2 類）、或列表是舊的（D-49 R-2）——這一條看不到。 |
| C-4 | **sync**：F1 存在、一次非節流的 `sync`（`throttle=False`）→ `guard` 含這個 id；這一輪不比對、不下載、不說「還沒寫完」、不把它當「雲端沒有」的候選；`_index_outbox` 用 `outbox_folders` 的 `T` `remember`；結束時 mirror 的 `session.md` 與索引列同版（T-3）。節流中的 sync 可能在 `_index_outbox` 之前返回（不改變 guard 的判斷）。若 F1 在 guard 之後才形成：`_local_ahead` 的當下 `waiting_ulids` 會含它；`_index_outbox` 在迴圈之後把最新版寫回（未單獨測）。**拒絕情境**：`remember` 讀不到 `T/session.md` → 既有 `_index_outbox` 的 `except` 跳過，mirror／索引可能停在 Drive 版。 |
| C-5 | **唯讀清單與快路徑**：F1 存在時，`outbox_folders` 回這個 ULID 且指到 `T`，不 rename、不改任何檔名；`seen_current(paths, index, ULID)` 在 `local()` 因 `ulid in outbox_folders` 回 `None`（T-8）。`migrate.outbox_legacy` 讀 `T` 的 header（唯讀；推論，沒有 F1 的 migrate 測試）。**拒絕情境**：`T/session.md` 讀不到 → `migrate` 的既有 `except` 跳過這一筆。 |
| C-6 | **`stage` 往前補完**：F1 存在時，同 ULID 的 `stage` 在寫任何新檔、刪任何舊檔之前，先把 `T` 改名成 `F`、清掉 `O`；它自己被替換的 entry 是 **T 的內容**（T-4 在 `folder→.old-` 的 rename 讀 `O/session.md`）；完成後 `F` 是新版、`O`／`T` 不在。**完成判斷**：rename 成功，或 rename 失敗但 `T` 已不存在且 `F` 是目錄（另一個 finisher 把 `T` 改名成 `F`）；只有這兩種算完成。`F` 是目錄、`T` 還在 → `StoreError`，`O`／`T` 不動（C-7、T-5b）。**拒絕情境**：其他任何 `OSError` 且不滿足完成條件 → `stage` 丟 `StoreError`，`O`／`T` 原樣留著（C-7）。 |
| C-7 | **補完失敗不動檔**：F1 存在、`T→F` 的 rename 丟 `PermissionError`（`T` 仍在、`F` 不在），或 `F` 是目錄、`T` 還在（別的寫入者放回了 `F`，不是這份 `T`）→ `stage` 丟 `StoreError`；`F` 的內容、`O` 與 `T/session.md` 不變（T-5、T-5b）。**只保護那一次呼叫**：這個 `StoreError` 只保住這一次的 `O`／`T`；`F` 被別的版本佔住（不是這份 `T`）之後，下一次同 ULID 的 `stage` 不把它當 F1（`F` 在），會先 `rmtree` `T`（`store.py:1042`）再 `rmtree` `O`（`:1097`），後果與 M-2 同型（資料遺失：本機版本未送就丟、Drive 收到舊版），列入後續 d（L-2）。 |
| C-8 | **補完後再失敗保留補完版**：F1 存在、`T→F` 成功之後，`stage` 在寫新 `T` 的途中失敗（例如 `session.md` 寫入 `OSError`）→ `F` 仍是補完的 `T` 內容、`O`／`T` 不在、`stage` 把原本的例外丟出（T-4b）。 |
| C-9 | **`delete` 清殘骸**：F1 存在、`agora delete session <id> --yes` 成功 → `outbox/<ULID>`、`.done-`、`.old-`、`.tmp-` 都不在，`waiting_ulids` 不含這個 id；之後 `upload_batch` 沒有東西可送，Drive 的 `sessions/<ULID>` 不存在（T-6）。**拒絕情境**：`delete` 期間另一個 writer 重建了其中一個名字 → 不在本條（沒有刪除與 stage 的鎖；L-2）。**旁（既有，不在本條）**：`continue` 接續一個 `cloud_missing` 的 session 時，`cli.py:1721-1723` 的 rescue 收尾會 `rmtree` `O`／`T`，**rescue 不保留 `T`**（2.4 #11、T-9、L-8）。 |
| C-10 | **背景的判斷一致**：F1 存在 → `background._waiting` 含這個 ULID（版本 `(ulid, None)`）；`background.run` 不會說「結束、剩下 0」；inline `background.start` 回 `FAILED`（T-7）。**拒絕情境**：F1 在 `run` 放掉 upload lock 之後才形成 → 這一輪看不到，下一個指令再處理（既有「放掉鎖之後再看一次」的設計）。 |
| C-11 | **上傳器與 `push` 不補完**：F1 存在時，`upload_batch` 回空清單、Drive 的 `session.md` 不變、`O`／`T` 仍在；`push` 的 `staged` 不含 F1（T-7 驗 `upload_batch`；`push` 推論）。**拒絕情境**：不適用（這是「不做」的契約，第 8 節 L-1）。 |
| C-12 | **範圍與測試**：實作 PR 的 `git diff --stat` 只有 `src/agora/store.py`、`src/agora/background.py`、`src/agora/cli.py` 與新測試檔；`grep` 沒有新的鎖（`flock` 的呼叫點不變）、沒有新的補完入口、沒有新狀態目錄、沒有新公開名；第 5 節的新測試全綠；第 6 節的既有測試原樣綠（沒有改斷言）。 |

## 5. 測試策略

層級：單元（`tests/unit/`）。新檔 `tests/unit/test_stage_crash_640.py`，第一行照既有寫法 `import _guard`；假 rclone（`tests/fakes/fake_rclone.py`）；真實中斷用子行程＋`AGORA_TEST_FAULT=between-swap-renames`（2.4 #2 的新故障點），子行程 `os._exit(137)`。不連真的 Drive。驗收門檻由 PM 定。

### 5.1 新測試（契約 → 測試）

| 契約 | 測試 |
|---|---|
| C-1 | **T-1（真殺與回報）**：v1 在 Drive 並 pull；`stage`＋`remember` 寫 v2；子行程 `stage` v3、`AGORA_TEST_FAULT=between-swap-renames` → exit 137。先斷言磁碟形狀（`F` 不在、`O`／`T` 在、`T/session.md` 是 v3）；再呼叫 `waiting_ulids`（含 ULID）與 `outbox_folders`（指 `T`）、`outbox_ulids`（不含），並斷言這一個 ULID 的檔名與兩份 `session.md` 內容不變。**改壞驗證**：把 `_swap_remnants` 的 `T/session.md` 條件拿掉（只看 `.tmp-` 存在）→ 補一個空 `.tmp-` 的案例會紅；把 `_swap_remnants` 刪掉 → waiting 斷言紅。 |
| C-2 | 既有 `test_pull_counts_a_crashed_stage_old_entry_as_waiting`（`.old-` 被放回、pull 拒絕）與 `test_inventory_names_the_same_entries_as_the_commands_that_repair_and_repairs_nothing`（U(5) 的空 `.tmp-` 不進集合）原樣綠；不新增測試。 |
| C-3 | **T-2（pull 覆蓋）**：承 T-1；`cache.pull` → `(1, 0)`；stderr 恰一次 `<ULID> 還沒上傳，不覆蓋本機這一份`；mirror 是 v2、索引仍是 `remember` 之後的 v2；`O`／`T` 仍在（沒有 rename）。**T-2b（`--not-exist-delete`）**：沿用 #613 的形狀（新 session 第一次寫回、真殺、Drive 沒有它），斷言 `<ULID> 還沒上傳，不能刪`、`really_gone` 沒被呼叫、mirror／索引與 `O`／`T` 都在。 |
| C-4 | **T-3（sync）**：承 T-1；`store.sync(throttle=False)`；斷言 mirror／索引的 `session.md` 是 **v3**（`_index_outbox` 用 `outbox_folders` 的 `T`）、Drive 的 `session.md` 沒變、`O`／`T` 仍在。**改壞驗證**：把 `_index_outbox` 改回 `outbox_ulids` → mirror 停在 v2，斷言紅。 |
| C-5 | **T-8（`seen_current` 不走快路徑）**：承 T-1；`store.seen_current(paths, store.Index(paths), ULID)` 回 `None`。**改壞驗證**：把 `outbox_folders` 的 `_swap_remnants` 拿掉 → 快路徑可能命中，斷言紅或走 Drive（以 spy 斷言 Drive 沒被呼叫）。 |
| C-6 | **T-4（下一次寫回先補完）**：承 T-1；直接呼叫 `store.stage` v4，在 `folder→.old-` 的 rename 時讀 `O/session.md`，斷言是 **v3**（不是 v2）；同時斷言 hook 至少觸發一次（`seen` 非空）；stage 成功後 `F` 是 v4、`O`／`T` 不在。**改壞驗證**：拿掉 `stage` 開頭的 `_finish_crashed_swap` → `folder.rename(old)` 讀到的是 v2，斷言紅。 |
| C-7 | **T-5（補完失敗）**：monkeypatch `Path.rename`，讓 `T→F` 丟 `PermissionError`；`stage` 丟 `StoreError`；`F` 不在、`O`／`T` 原樣、`session.md` 內容不變。**T-5b（`F` 是目錄、`T` 還在）**：承 T-1；monkeypatch `Path.rename`，在 `T→F` 之前把另一個目錄放到 `F`（`session.md` 寫上別的內容），再讓原 rename 丟 `ENOTEMPTY`；`stage` 丟 `StoreError`；`T/session.md` 仍是 v3、`O/session.md` 仍是 v2、`F/session.md` 是那個別的內容。**改壞驗證**：把 `_finish_crashed_swap` 的 `StoreError` 改成吞掉 → `stage` 會刪掉 `O`／`T`，斷言紅；把完成判斷改成「只要 `F` 在就完成」→ T-5b 會刪掉 `T`，斷言紅。**這只是第一次呼叫的保護**：`F` 被佔住後，下一次 `stage` 會刪 `O`／`T`，後果見 C-7、L-2（不在這條測試的保證內）。 |
| C-8 | **T-4b（補完後再失敗）**：承 T-1；monkeypatch `_write_file` 讓新 `T/session.md` 寫入丟 `OSError`；`stage` 丟 `OSError`；`F` 是 v3、`O`／`T` 不在。**改壞驗證**：把補完移到 `rmtree(tmp)` 之後 → 補完版已被刪，斷言紅。 |
| C-9 | **T-6（delete 後不復活）**：承 T-1；`agora delete session <id> --yes` → `O`／`T`／`F`／`D` 都不在、`waiting_ulids` 不含 ULID；再跑 `upload_batch` → Drive 的 `sessions/<ULID>` 不存在。**T-9（旁，既有 rescue；既有損失的釘子）**：承 T-1；把索引標成 `cloud_missing`，用 `cli._write_one(..., check_drive=False)`（continue 的週期寫回）接續這個 id → 新 session 被 mint（`target != 原 id`）；`O`／`T` 都被 rescue 的 `rmtree` 刪掉、`outbox/<ULID>` 不在；這是既有行為，斷言釘住的是「rescue 不保留 `T`」（L-8）。**改壞驗證**：拿掉 `cmd_delete` 的兩行 `rmtree` → `O`／`T` 仍在、`waiting_ulids` 仍含 ULID（每個指令說未上傳；本版的上傳器不會送它，但殘骸留著，L-1／L-2），斷言紅。T-9 沒有改壞驗證：它是既有損失的釘子，不是本設計的保證（修 L-8 時這條會紅，照 J-640-5 保留）。 |
| C-10 | **T-7（背景判斷一致）**：承 T-1；`background._waiting` 含 ULID；inline `background.start` 回 `FAILED`；Drive 的 `session.md` 不變、`O`／`T` 仍在。**改壞驗證**：把 `_waiting` 改回 `outbox_ulids` → `start` 回 `FINISHED`，斷言紅。 |
| C-11 | 同 T-7 的第二段：`upload_batch` 回空清單、Drive 不變、`O`／`T` 仍在。 |
| C-12 | `git diff --stat` 只有三個程式檔與新測試檔；`grep` 沒有第二個 waiting 判斷、沒有新的 `flock` 呼叫、沒有新的補完入口、沒有新狀態目錄、沒有新公開名；第 6 節的 27 個單元檔與 integration 的跳過原樣綠。 |

**改壞驗證（實作者至少跑 T-1、T-3、T-5、T-5b、T-6 的改壞驗證）**。

### 5.2 既有測試（v2 的兩個改動撤回）

v2 說 `test_pull_done_window_613.py::test_pull_counts_a_crashed_stage_old_entry_as_waiting` 與 `test_migrate_inventory.py::test_inventory_names_the_same_entries_as_the_commands_that_repair_and_repairs_nothing` 要改；**本版不改**。原因：本版保留 plain `.old-` 的既有放回（C-2），那兩個測試的 `.old-` 都沒有 `.tmp-`；第 6 節在原型上原樣跑過、綠。

## 6. 受影響的既有測試

在副本原型（`/tmp/opencode/rev640-v4`；`PYTHONPATH` 指到副本的 `src`）上跑，**沒有改任何斷言**；27 個單元檔 **1229 passed**，integration 的 `test_pull_push.py` **1 skipped**（opencode 2.x 的整合指令還沒更新）：

| 檔案 | 數量 | 為什麼相關 |
|---|---|---|
| `tests/unit/test_store.py` | 33 | `stage` 的 swap、SIGTERM 在兩個 rename 之間／之後、fsync 的檔案集合 |
| `tests/unit/test_background.py` | 19 | `_waiting`、inline 的 `FINISHED`／`FAILED`、背景的迴圈 |
| `tests/unit/test_migrate_inventory.py` | 36 | `outbox_folders` 與 `waiting_ulids` 的形狀一致；U(5) 的空 `.tmp-` |
| `tests/unit/test_pull_done_window_613.py` | 4 | #613 的 `.old-`／`.done-` 拒絕 |
| `tests/unit/test_cache.py` | 62 | pull／push 的全部案例 |
| `tests/unit/test_store_raw_copy.py` | 26 | stage 中途失敗要清 `.tmp-`；不影響 `.old-` |
| `tests/unit/test_writes_final.py` | 17 | `never_confirmed` 在 swap 窗口 |
| `tests/unit/test_cli.py` | 136 | `delete`、週期寫回、提醒、`_uploaded` |
| `tests/unit/test_cli_fork.py` | 48 | fork 的寫回與 outbox |
| `tests/unit/test_upload_batch.py` | 78 | 上傳器對 outbox 形狀的假設 |
| `tests/unit/test_store_more.py` | 35 | `outbox_ulids` 的其他呼叫端 |
| `tests/unit/test_cli_sync.py` | 74 | `.done-`／`.old-` 的上傳與同步、rescue |
| `tests/unit/test_continue_directed_look.py` | 96 | `outbox_folders` 的三種形狀、`seen_current` |
| `tests/unit/test_sync_child.py` | 11 | 子行程同步 |
| `tests/unit/test_continue_round_child.py` | 41 | 子行程的寫回 |
| `tests/unit/test_recall_miss_610.py` | 28 | `sync` 的 guard／`_local_ahead`／`_index_outbox` |
| `tests/unit/test_role_recall.py` | 18 | 召回與 waiting |
| `tests/unit/test_search_strict.py` | 18 | `search` 的 waiting 標記 |
| `tests/unit/test_sync_missing_looks.py` | 29 | `sync` 的缺失確認與 `_index_outbox` 的順序 |
| `tests/unit/test_segment_write.py` | 69 | stage 的 manifest／崩潰點、上傳 |
| `tests/unit/test_segment_incremental.py` | 46 | 增量 stage 的 swap |
| `tests/unit/test_tui.py` | 192 | `waiting_ulids` 的「未上傳」顯示 |
| `tests/unit/test_recover_pending_608.py` | 8 | `seen_current` 快路徑；C-5 改了 `outbox_folders` |
| `tests/unit/test_lost_in_cloud_608.py` | 16 | `never_confirmed`＋waiting |
| `tests/unit/test_cli_more.py` | 45 | `outbox_count`，且用 `AGORA_TEST_FAULT` |
| `tests/unit/test_search_json.py` | 13 | `kick_uploader`＋`outbox_count` |
| `tests/unit/test_orphan_guard.py` | 31 | `AGORA_TEST_FAULT` |
| `tests/integration/test_pull_push.py` | 0（1 skipped） | 整合；此環境因 opencode 2.x 的整合指令跳過 |

**沒跑**：完整的 `tests/unit`（本輪跑上表 27 個單元檔）；integration 的其他檔（`tests/integration/test_background_writes.py`、`test_e2e_sync.py`、`test_import_batch.py`）；`tests/unit/test_directed_confirm.py`（它測 `store.delete_session`，本設計沒改；未列進上表、未跑）；真的 `continue` agent；真 Drive；macOS 的目錄 rename。實作 PR 必須跑整個 `tests/unit` 與 integration，並在報告寫結果。

## 7. PR 切分

**一個實作 PR**：

- `src/agora/store.py`：2.4 #1～#8（`stage` 的第一步與故障點、`_swap_remnants`、`_finish_crashed_swap`、`outbox_folders`、`waiting_ulids`、`_index_outbox`、docstring）。
- `src/agora/background.py`：2.4 #9（一行）。
- `src/agora/cli.py`：2.4 #10（`delete` 的兩行 `rmtree`）。
- 新測試檔（第 5 節）；沒有既有測試要改（5.2）。
- 不含主 spec：v2 的三處字樣改動撤回（`:357`／`:364` 的「下次指令會放回的 `.old-`」在本版仍成立；`:463` 的列舉少 `.tmp-`，但條文第一句「本機還沒確認上傳的版本」已涵蓋）。要不要在 `:463` 補 `.tmp-` 的例子由 PM 決定；那是文件列舉，T-3 才是行為的斷言。

**為什麼不切**：讀者（#3、#5～#7）、`stage` 的第一步（#1、#4）與 `delete`（#10）共用同一個 F1 形狀與同一個「還沒上傳」定義；只合一部分會讓同一個形狀在 `waiting_ulids`、`outbox_folders`、`_index_outbox` 之間有不同的答案，#9 也會前後不一致。docs（本設計、D-51、總圖）在設計 PR；F2／F4 不改（第 3 節）。

## 8. 已知限制與後續（另開 d）

這一節是 J-640-3 (5)、J-640-4 的 M-2／M-3 與 v2 被拿掉的部分；不在本單的實作範圍。每條寫後果與證據，未驗的標明。

| # | 限制 | 後果 | 後續 |
|---|---|---|---|
| L-1 | **沒有下一次寫回的修復**：F1 的 `.tmp-` 只由同 ULID 的下一次 `stage`（或 `delete`）處理；上傳器、`push`、`recover_swaps` 都不補完 | 最新版留在 `.tmp-`、前一版留在 `.old-`；`waiting_ulids` 一直回報，每個指令說「outbox 有 1 筆未上傳」，detached 上傳器跑一輪送不出去；`continue` 可能在 `_wait_target_settled` 等最多 15 秒（`cli.py:2120`）。非節流的 sync 會把 `.tmp-` 寫進 mirror／索引（T-3），所以下一次完整同步之後 `search` 看得到最新版；節流中的 sync 不跑 `_index_outbox`。只有「送上 Drive」延後 | 另開 d：上傳器端補完＋每 ULID 的 swap lock（v2 的 2.4 #1、#7～#9、#13～#16 與 C-6／C-11；含 v2 審查 M-3 的等待訊息／逾時） |
| L-2 | **沒有 writer 鎖**：其他會動 F／O／T 的寫入者不在同一把鎖下（`restore_done`、`_put_back`、上傳器的 `folder.rename(done)`、`_claim_rescue_entry`、rescue 的 `rmtree`、`delete`）；兩個同 ULID 的 `stage` 仍共用 `.tmp-`。**三個交錯**：(a) `stage` 的 `tmp.rename(folder)` 撞到剛放回的 `F`，`except` 刪掉自己的 `T`，那一輪的版本由 `stage` 報錯（v2 審查的 P2 在副本重現過；v3／v4 沒有改這個窗口）。(b) **審查 M-2 的遮蔽序列（推論，未重現）**：上傳者 U1 把 `F=v1` 改名 `D=v1` 後死掉 → stage A 寫 v2（`F` 不在，走 `T→F`，`F=v2`）→ stage B 寫 v3、`F.rename(O)` 後在 `T→F` 前死掉（`F` 不在、`O=v2`、`T=v3`、`D=v1`）→ 下一個 `background.run` 的 `restore_done`／`_put_back` 把 `D→F`（`F=v1`）；此後 `F` 在、`O`／`T` 也在，不是 F1，讀者看 `F=v1`，上傳器把 v1 送上 Drive；下一次 stage 的 `rmtree(O)`／`rmtree(T)` 刪掉 v2／v3。(c) **M-1 的 `StoreError` 只保護那一次呼叫**：`F` 被別的版本佔住（`F` 是目錄、`T` 還在，不是這份 `T`；例如 (b) 的 `restore_done` 把舊版放回）時，`stage` 這一次丟 `StoreError`；下一次同 ULID 的 `stage` 不把它當 F1（`F` 在），先 `rmtree` `T`（`store.py:1042`）再 `rmtree` `O`（`:1097`），後果與 (b) 的 M-2 同型（資料遺失：本機版本未送就丟、Drive 收到舊版）。 | **後果**：本機 v2 沒送過就丟、Drive 收到 v1（M-2）；同一 ULID 的並行 `stage` 沒有保證（v2 R-2）；M-1 的單次保護不改變這個後果 | 另開 d（與 L-1 同一張）：所有 F／O／T 的寫入者進 swap lock、blocking 的等待訊息／逾時（v2 審查的 M-2／M-3）；M-1 的單次保護與 M-2 同型，列入後續 d、一併評估 |
| L-3 | **plain `.old-` 的既有復活路徑**：`F`＋`O` 同時在（swap 後、`rmtree(old)` 前被殺），之後 `F` 被上傳器搬成 `.done-`、確認、刪掉，`.old-` 就變成「沒有 `F` 的 `.old-`」，下一次被 `outbox_ulids` 放回；`.done-`＋`.old-` 同時在時，`_restorable_old` 也可能先放回 `O` | 舊版可能被再送一次（今天就有；不是本設計新增） | 另開 d（v2 的 C-12／C-13：`F` 或 `D` 在時清 `O`）；`delete` 現在會清 `O`／`T`，已刪的不會復活（C-9） |
| L-4 | **T-only 與 partial `.tmp-`**：第一次 stage 在 swap 前被殺（沒有 `.old-`），或 `.tmp-` 寫到一半（有 `.old-` 但沒有 `session.md`） | 不是 entry：不計 waiting、不放回；今天的 `tests/unit/test_cli_sync.py:909` 的 known sliver 與 `_restorable_old` 的 `.tmp-` 判斷都是既有行為 | 另開 d（「把完整的 `.tmp-` 當新 entry」需要另一條規則與測試；`session.md` 不是原子寫入，不能只憑存在判斷完整） |
| L-5 | **`_staged_as` 不認 F1**：`cli._staged_as` 只看 `outbox/<ULID>`／`.done-`，`waiting_ulids` 含 F1 也讀不到 `.tmp-` | rescue 的 adoption 與今天相同（F1 的 rescue 不會被下一輪採用；T-only 也不會） | 另開 d 或隨 L-1 一起評估 |
| L-6 | **F2／F4 不改** | 第 3 節：F2 的暫時舊版由 upload＋下一次 sync 補回；F4 的 `.bad` 不是可送版本，`pull` 會裝入 Drive 舊版、隔離版本仍在 `.bad` | 另開 d（要修 F2 得改「用舊列表判 raw／套用」的整個問題；F4 的 pull 拒絕是一條新規則） |
| L-7 | **未驗**：macOS 的目錄 rename、真 Drive、整合測試（`test_pull_push.py` 在此環境因 opencode 2.x 的整合指令而跳過）、完整 `tests/unit`、`never_confirmed` 在 F1 的逐案、`_write_target` 讀舊 header（F2 的推論） | 只在 Linux 的副本原型與假 rclone 上驗過；行號與函式名以 `041280e` 為準，實作 PR 要重新對行 | 實作／審查：實作 PR 跑完整 `tests/unit` 與 integration；macOS／真 Drive 照 CI／真機的現況 |
| L-8 | **rescue 不保留 `T`**：`continue` 接續 `cloud_missing` 的 session（`is_new` 的 rescue）時，`cli.py:1721-1723` 的收尾 `rmtree` 會清 `("", ".old-", ".tmp-")`（沒有自己認領 `.done-` 時）；`T` 的最新版不進新 session，也不留在 outbox | F1 的 `T` 在 rescue 之後消失，Drive 也沒有它；新 session 的內容來自 agent 的 export 與 index header（既有行為，T-9 釘住） | 另開 d（可與 L-1／L-2 一起評估 rescue 是否改成先 adopt `T`；M-3） |

**本單收尾時由 PM 開的 d**（J-640-2／J-640-3／J-640-4）：L-1／L-2 一張（含 M-2 的遮蔽序列）、L-4 一張、L-3 的 F／O 與 D／O 一張（可與 L-1 合併評估）、L-8 一張（可與 L-1／L-2 一起評估）；L-5、L-6 由 PM 決定要不要開。

## 9. 架構清單（給非作者審查者）

1. **模組切割**：`store.py` 增加一個唯讀的 F1 判斷（`_swap_remnants`）與一個 writer 的補完點（`_finish_crashed_swap`；完成判斷是「只有 `T` 不在且 `F` 是目錄」）；`background.py` 只改用既有的 `waiting_ulids`；`cli.py` 的 `delete` 多清兩個殘骸。沒有新模組、新設定、新狀態目錄。
2. **介面**：`stage`、`outbox_ulids`、`outbox_folders`、`waiting_ulids`、`outbox_count` 的簽名與回傳不變；`_swap_remnants`、`_finish_crashed_swap` 是 `store` 模組私有；沒有新的公開名；`cache.pull`、`_pull_agora`、`_waiting` 的介面不變；pull 的三種訊息逐字不變（C-3）。
3. **依賴方向**：`store → stdlib`（沒有新的 import 類別）；`cache → store`；`background → store`；`cli → store`；沒有新邊、沒有環。
4. **SOLID**：S——讀者只回答「有哪些還沒確認」、writer 只回答「這個 F1 怎麼補完」，兩者不互相寫；O——F1 的形狀由 `_swap_remnants` 一處判斷，pull／sync／TUI／提醒／上傳不必跟著改；L 不適用；I——不新增讀者介面，`waiting_ulids` 已是既有入口；D——`cache`／`background`／`cli` 依賴 `store` 的公開名，沒有反向依賴。
5. **一致性**：`waiting_ulids` 仍是「還沒被 Drive 確認」的唯一定義；plain `.old-` 的放回留在 `outbox_ulids`（C-2）；`_index_outbox` 與 `outbox_folders` 同一份 `_swap_remnants`；`never_confirmed` 自己看 `.old-` 的既有規則不動（1.4 (C)）；`cli.py:1721-1723` 的 rescue `rmtree` 是既有行為，不在本設計（2.4 #11、L-8）。
6. **契約**：C-1～C-12 逐條對到第 5 節；沒有消除的窗寫在第 3 節與第 8 節。
7. **不重做 #610／#613**：`sync` 的 `guard`／`_local_ahead` 與 pull 的 `_waiting` 都不改一行；本設計只讓它們共用的 `waiting_ulids` 認得 F1，並把 `_index_outbox` 的 folder 來源改成 `outbox_folders`（同一份 `_swap_remnants`）。
8. **範圍**：一個實作 PR（7）；主 spec 不改（v2 的三處撤回，7）；F2／F4 不改（3）；L-1～L-8 是另開 d。
9. **落點**：D-51 與總圖（`docs/architecture/overview.md` 的 #613 節與 #640 節）隨本設計在同一個 commit 更新；`:269` 與 `:271` 的「現在式」改成與 v5 一致（未實作／設計處理中）。

## 10. 決策 D-51（提案，v5）

完整的一列在 `docs/architecture/decisions.md` 的 D-51（與本文件同一個 PR）。摘要：

- 讀者（`waiting_ulids`／`outbox_folders`／`_index_outbox`）看得到 F1：最新版是 `.tmp-`；`outbox_ulids` 只回 `outbox/<ULID>`；plain `.old-` 的放回照舊（既有行為）。
- writer 只有 `stage` 的第一步：F1 → `.tmp-` 改名 `outbox/<ULID>`、清 `.old-`，之後照常；完成判斷是「只有 `T` 不在且 `F` 是目錄」，`F` 是目錄、`T` 還在 → `StoreError`，不動 `.old-`／`.tmp-`（J-640-4 的 M-1；只保護那一次呼叫，見 C-7、L-2）。
- `delete` 清 `.old-`／`.tmp-`；`background._waiting` 用 `store.waiting_ulids`。
- 沒有鎖、上傳器修復、新狀態目錄、新公開名（J-640-3 的範圍）。
- 已知限制：沒有下一次寫回時，F1 停在 waiting；上傳器／`push` 不送它；其他 F／O／T 寫入者不在鎖下，含 `restore_done` 遮住 F1 的 M-2（第 8 節 L-2）；`cloud_missing` 的 rescue 不保留 `T`（L-8、M-3）。
- F2／F4 不改；一個實作 PR（`store.py`、`background.py`、`cli.py` 的 `delete`、新測試）。

完整改動見 2.4，契約見第 4 節，測試見第 5 節。

## 11. 主 spec 的字樣（不改）

v2 的三處改動（`openspec/specs/session-sync/spec.md:357`、`:364`、`:463`）**撤回**：

1. `:357`（搬遷盤點只讀 metadata）與 `:364`（`outbox_legacy`）說「下次指令會放回的 `.old-<ULID>`」——v5 的 plain `.old-` 仍由 `outbox_ulids` 放回，這兩句仍然成立；`outbox_folders` 現在也會列 F1 的 `.tmp-`，是列舉的補充（C-5／T-8 斷言 `outbox_folders` 的實際回報）。
2. `:463`（同步不得丟掉或覆蓋本機尚未確認上傳的版本，第一類）的列舉是「`.old-`／`.done-`」；F1 的 `.tmp-` 由條文第一句「本機還沒確認上傳的版本」涵蓋。要不要在列舉補 `.tmp-` 是文字補充，由 PM 決定。

不改的：`:78` 的 pull 條文說「在 outbox」，D-49 已經把它定義成 `waiting_ulids`；本設計只是讓 `waiting_ulids` 多認 F1，不新增第二個定義。`:32`（push 先送 outbox）不受影響；`.old-`／`.tmp-` 是 dot 名，既有「以 `.` 開頭的檔不上傳」已涵蓋（`session-sync:32`）。
