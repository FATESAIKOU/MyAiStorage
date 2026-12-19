# #824 寫回前的 presync：整庫同步換成對目標 session 的定向刷新（設計 v1.2，架構師已核准）

- 工單：MyAiStorage#824（d；經 #835 r1 §4.4 改判為必經設計）。核准者模式：作者 anthropic/claude-sonnet-5-5（effort high），專案架構師 arch-w1-15 核准。
- 狀態：**v1.2：架構師核准（`ARCH-824-review2.md`），隨實作 PR 併入複核的低-A／B／C**（v1.1 是依 `ARCH-824-review.md` 修正一輪）。第 3 節的介面全部是「待架構師核准的提案」，不超出 #835 r1 §4.2 的 A-1～A-6；超出的地方都標在 §4.3。§9 的 Q-1～Q-12 已由架構師裁定（Q-2 的下游確認待 PM 詢問 MLP PM）。
- 依據：專案架構師 `ARCH-835-r1.md` §4（A-1～A-6、§4.3 互動風險）、`MEASURE-824-835.md`（worker 2301，真 Drive 唯讀，main 8a2ca907）、已核准設計 #744（`744-deadline-backoff.md` C-14、C-5）、#695（`695-cross-machine-lease.md` C-6）、#610（`610-recall-miss-after-writeback.md`）、#826（`import --session`）。讀碼以 main `8a2ca907`（本 worktree）為準。
- 契約編號 C-824-n 是本單自己的；引用別單的寫成「#744 C-14」。決定編號 D-824-n（§8）。
- 標示：「讀碼」附檔案與行號；「推論」是由讀碼推出、沒跑過；「未驗」是沒有證據。量測數字出自 MEASURE，**未獨立複驗**。

## v1→v1.1 修了什麼

依據 `ARCH-824-review.md`（架構師，結論「要修」：高 0、中 3、低 7；Q-1～Q-12 全採本文件的建議）。編號是審查報告的編號；「位置」是本文件的章節。

| 審查編號 | 修了什麼 | 位置 |
|---|---|---|
| 中-1 | `refresh_one(paths, index, ulid, *, deadline=None) -> RefreshState`；第 1 步判斷只寫在 `refresh_one` 裡，刪掉偽碼的 `holds_local`；`refresh_one` 第 1 步成立時回 `local` 且**不建 `Drive`**，不成立才建；C-824-1 補「`store.Drive` 建立次數為 0」一格 | §3.1、§4.1、§4.2、C-824-1 |
| 中-2 | 寫回前**不 kick 上傳器**；§2「不做」、§3.5 第 4 點、§7 R-9、D-824-6 補述；C-824-11 補「`AGORA_UPLOAD=inline`＋outbox 有別的 session 的未送項」一格 | §2、§3.5、§7、§8、C-824-11 |
| 中-3 | Q-1 (c) 的五點寫成契約文字：只用 `Drive.download`；暫存在 `paths.cache` 底下 mirror 之外的私有目錄、`finally` 清掉；完整與否只用 `raw_state`（`None` 照樣 replace＋`index.put`）；順序「下載→解析→**最後一次**第 1 步判斷→`os.replace`→`index.put`」，並核對暫存檔 md5；`mirror_one` 零變動 | §3.1 第 4 步 b、§4.1、C-824-5 |
| 低-1 | `REFRESH_STATES` 字串 tuple 改成 `RefreshState = Literal[...]` 型別別名 | §4.1 |
| 低-2 | 拿掉 `refresh_one` 的 `warn` 參數（也一併拿掉 `drive` 參數，見中-1） | §4.1 |
| 低-3 | docstring 的「只丟 `RemoteStop`、不丟 `StoreError`」與「壞值丟 `StoreError`」的矛盾改為單一說法 | §4.1 |
| 低-4 | C-824-4 (b) 改歸「守門」，並要求附「拿掉最後一次判斷就轉紅」的紅燈輸出；C-824-8 的 `FAKE_RCLONE_DELAY` 改成 `FAKE_RCLONE_DELAY_MATCH`＋`FAKE_RCLONE_DELAY_SECONDS` | §6.1、C-824-4、C-824-8 |
| 低-5 | 補兩格：(a) 本機沒有的 id、雲端 `unfinished`（C-824-6 第四格）；(b) `raw_state is None` 照樣 index（C-824-5 (b)） | C-824-5、C-824-6、§3.1 |
| 低-6 | C-824-6／§3.3 的「找不到 agora:<id>」字樣不得改，理由寫入（sidecar 以 `_NOT_FOUND_PREFIX` 比對前綴；引自審查報告，**作者未獨立查證**） | C-824-6 |
| 低-7 | README `:321` 的改寫一併寫出 marker 頻率變化 | §6.3 |
| Q-2 | 照架構師裁定：`failed`／`empty` 不印 `agora-*` marker；下游是否解析 `agora-deadline presync`「PM 已向 PMO 詢問，**未驗**」，寫上 (i)／(ii) 兩種結果各自怎麼走 | §9 Q-2、R-6 |
| Q-1～Q-12 | §9 改為「已裁定」並寫入裁定理由；D-824-1 理由欄補「取代 #744 C-14 (A) 的『整庫同步』部分」 | §8、§9 |

## 0. 一頁摘要

- 寫回指令（import、merge、continue、fork、非 CAS 的 edit）前面的 `_presync` 不再做整庫同步。對每個目標 id 只做**一次**定向查（`_directed_look`，`lsjson gdrive:sessions/<ulid>`）：md5 與本機相同用本機；不同才下載**那一個** session.md（`store.refresh_one` 的專用路徑：下載到私有暫存、檢查、再 `os.replace`；**不用**會刪本機檔的 `mirror_one`）。**不列整庫**，也不在寫回前 kick 上傳器（§3.5-4）。
- 本機已有未送出的寫入（outbox 含 `.done-`、pending-index、垃圾桶佇列、接續中）時，**以本機為準，連查都不查、連 `Drive` 都不建**，也**絕不覆蓋 mirror**（#695 的基底 `stage_base` 靠 mirror 不被雲端版本蓋掉；§4.3）。
- import（沒有 id）寫入前不呼叫 Drive（A-3）。
- exit 11／12 與 marker 字面不變（A-4）；`publish.refuse`、`lease.gate`、`base_check`、delete、CAS edit 不碰（A-5）。
- 為什麼要改（MEASURE）：整庫列表 22～26 s、11.6 MB，presync 預算 15 s，一定先用完；等於寫回前從來沒有確認過雲端。改後每次寫回**真的問一次**自己這個 session，所以對「自己這個 session 在雲端有沒有被改過」是**收緊**；對「別的 session」不再同步（§3.5 列出代價）。
- 讀碼時新發現的兩個必防點（r1 沒有寫到）：(1) `mirror_one` 在雲端版本不完整時會**刪掉本機的 session.md 與索引列**（`store.py:2099-2102`），照 r1 原樣重用會讓寫回目標憑空消失（C-824-5、Q-1 已裁定採 (c)）；(2) `_presync` 現在經 `store.sync` 順帶做的兩個純本機步驟（`Index(paths)` 重建、`index_pending`）不能跟著整庫同步一起消失（C-824-9）。
- 一個 PR（§7）。新增約 60～90 行 src（提議值，不是上限）：`store.refresh_one`＋一個抽出的本機判斷＋`cli._presync` 改寫。

## 1. 現況（讀碼）

### 1.1 `_presync` 與它的呼叫點

`src/agora/cli.py:206-225`：

```python
def _presync(paths: store.Paths, ids: list[str]) -> store.Index:
    ...
    try:
        return _sync_for(paths, ids, deadline=_writeback_deadline())          # :215
    except store.RemoteStop as e:
        index = store.Index(paths)
        absent = [i for i in ids if index.header(_ulid_of(i)) is None]
        if absent:
            e.tag("presync", absent[0])
            raise
        remote_exit.emit(e, "presync")
        why = "被限流" if isinstance(e, store.RateLimited) else "超過期限"
        print(f"[agora] 寫回前的同步{why}，沒有同步完；以本機索引繼續（…）", file=sys.stderr)
        return index
```

`_sync_for`（`cli.py:409-425`）：先 `store.sync(paths, throttle=True, …)`；有任何 id 本機沒有，且期限還沒用完，再做**第二次整庫** `store.sync(paths, …)`。期限 `WRITEBACK_SYNC_DEFAULT = 15.0`（`src/agora/deadline.py:21`），環境變數 `AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS`（`deadline.py:19`）。

呼叫點（讀碼，`grep -n "_presync" src/agora/cli.py`）：

| 指令 | 位置 | 傳入 ids |
|---|---|---|
| import（無 `--session`） | `cli.py:864` `index = _presync(paths, [])` | `[]` |
| merge | `cli.py:1197` `index = _presync(paths, ids)` | 全部來源 |
| continue | `cli.py:2903-2905`：先 `store.seen_current(...)`，`None` 才 `_presync(paths, [source_id])` | 一個 |
| edit（非 CAS，或 CAS 但 ID 在 `waiting_ulids`） | `cli.py:3445-3446` | 一個 |
| fork | `cli.py:3739` | 一個 |

指令集合與期限：`_WRITEBACK_ACTIONS = ("import", "merge", "continue", "fork", "edit")`（`cli.py:4056`）；`_prepare_deadlines` 在 `cli.py:4082-4083` 對它們驗證 `_writeback_deadline()`。`edit` 的 CAS 預檢（`cli.py:3435-3444`）與 `delete` 是另一類（#744 C-14 (B)，60 秒、fail-closed），**不經 `_presync`**。

### 1.2 為什麼一定逾時（MEASURE，未獨立複驗）

穩態一次同步：整庫 `lsjson gdrive:sessions -R --fast-list --hash --files-only` 22.2／21.7／26.2 s、輸出 11.6 MB；庫 10,982 個 session。presync 預算 15 s < 列表成本，列表先用完，丟 `RemoteStop`，指令走 `_presync` 的 except 分支「以本機索引繼續」。逾時時 `last-sync` 不前進（`store.py:4422`：「`last-sync` does not advance」），所以**下一次寫回又是 due、又白等 15 s**。

### 1.3 現成的定向構件

- `store._directed_look(drive, ulid) -> _Look`（`store.py:2349-2354`）：`_look_at(drive, ulid, look_timeout())`；單筆預設 10 s（`LOOK_TIMEOUT_S = 10`，`store.py:2272`）。`_look_at`（`store.py:2325-2346`）`except RemoteStop: raise`，rc=3 或 "directory not found" 才是「不在」，其他錯誤是 `_Look(None, …)`＝失敗的查看。
- `store._folder_state(look)`（`store.py:2367-2384`）：`failed／gone／empty／orphans／alive`。
- `store.seen_current(paths, index, ulid, drive=None, *, warn=warn)`（`store.py:2390-2443`）：本機判斷 `local()` 在 `store.py:2398-2408`：

  ```python
  if (ulid in queued_for_trash(paths) or ulid in outbox_folders(paths)
          or (paths.cache / PENDING_INDEX / ulid).exists()):
      return None
  ```

  之後一次 `_directed_look`，md5 與本機列相同、`raw_complete` 通過、再讀一次 `local()` 沒變，才回本機標頭。**注意**：r1 §4.1 寫「fork 已經在用 `seen_current`（cli.py:2903）」，實際 `cli.py:2903` 在 `cmd_continue`（`cli.py:2854`）裡；`cmd_fork`（`cli.py:3731`）沒有用它。
- `store.mirror_one(paths, drive, index, ulid, files) -> dict | None`（`store.py:2083-2104`）：`local.exists() and md5_file(local) == files.get("session.md")` 才略過下載，否則 `drive.download(...)`（寫 `.part-<pid>` 再 `os.replace`，`store.py:1065-1076`，中止不會留半個檔）；然後

  ```python
  if raw_state(h.agora_of(hdr).get("raw"), files) is False:
      local.unlink(missing_ok=True)      # store.py:2100
      index.drop(ulid)                   # store.py:2101
      return None                        # store.py:2102
  index.put(ulid, files.get("session.md"), hdr, body)
  ```

  `index.put` 內 `_delete` 會一併清掉 `cloud_missing` 標記（`store.py:4057-4060`）。
- `store.outbox_folders(paths)`（`store.py:1756-1775`）：plain、`.old-`、`.done-`、`.tmp-` 四種殘留都算（#826 L-2）；`waiting_ulids`（`store.py:1792-1800`）也含它們，但 `outbox_folders` 附資料夾路徑且「不修復、不改名」。`store.continuing(paths, ulid)`（`store.py:4227-4243`）：看接續紀錄的 flock，沒有副作用。
- `store.sync` 開頭兩個純本機步驟（`store.py:4434-4435`）：`index = Index(paths)`（「a bumped index is already back from the mirror」）與 `index_pending(paths, index, say)`（#222：補寫 `remember` 沒能寫進索引的 session），在節流與離線判斷**之前**執行。

### 1.4 衝突防護不在 presync

managed（有租約）的 session 在上傳前由 `publish.refuse` → `lease.gate`＋`lease.base_check` 擋（`publish.py:65-96`）；基底是 `stage_base`：「the md5 of the mirror's session.md as it is now, before this stage changes the mirror」，已有未送出的 entry 則繼承它的基底（`publish.py:37-50`）。所以**mirror 越新，基底越正確**；mirror 若被雲端版本蓋掉而 outbox 還有舊基底的未送出版本，新 stage 會繼承錯的基底（§4.3、C-824-4）。unmanaged 的以後寫者為準（現行規則）。

## 2. 目標與不做什麼

**目標**

1. 寫回前**真的確認**自己這個 session 在雲端沒被改過（PMO 條件），只查這一個、不列整庫。
2. 不再白等 15 s：典型情況（本機已是最新）一次 `lsjson` 單資料夾（量測 run3 的單檔 `copyto` 是 3.1 s；`list_one` 單次耗時**未驗**）。
3. exit／marker／期限的對外契約不變（#744 C-14 (A)）。

**不做**

- **delete、CAS edit 不碰**：它們是 fail-closed 的嚴格同步（`cli.py:3435-3444` 與 delete），本單不改一行。
- **上傳器的 `publish.refuse`、`lease.gate`、`base_check` 不碰**（A-5）；`session_writeback.check_target`／`check_lineage`（`import --session`，#826）不碰。
- 不改整庫同步本身（`store.sync`／`_sync_round`）、`last-sync` 與節流常數（那是 #835 的 B）。
- 不做「列表放背景」（A-6：非必要；讀取類指令的節流同步與 tui 的 `sync_child` 本來就會補上索引）。
- **寫回前不 kick 上傳器**（v1.1，審查中-2）：以前到期的同步一進 `_sync_round` 就 `kick_uploader`（`store.py:4460-4461`：`if kick: kick_uploader(paths)`；`_sync_for` 預設 `kick=True`，`cli.py:409-410`）。改寫後 `_presync` 不再 kick；較早的 outbox 項改由該指令 stage 後的 `_uploaded` 或下一個讀取類同步送出（§3.5-4）。理由：留著的話，`AGORA_UPLOAD=inline` 時 `background.start` 會在前景上傳別的 session（`kick_uploader` 在 `store.py:4264-4279`，有等待項才 start），違反「只查這一個」與「零 rclone」。
- 不新增環境變數、不改環境變數名稱（`AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS` 繼續當預算，語意見 C-824-10）。
- 不改 `_refuse_if_gone`／`_lost_in_cloud`／`really_gone`（含它們在「雲端說不在」時的整庫列表，§3.4 與 Q-4）。

## 3. 契約

### 3.1 判斷順序（A-1）

對每個 id（`ulid = _ulid_of(id)`），`store.refresh_one(paths, index, ulid, *, deadline=None)` 依序做下列步驟，**第一個成立的就停**。**「本機為準」的判斷只寫在 `refresh_one` 裡（第 1 步），cli 不再有第二份**（v1.1，審查中-1）：

1. **本機為準**：`local_write_pending(paths, ulid) or continuing(paths, ulid)` 成立——也就是 `ulid` 在 `outbox_folders`（含 `.done-`、`.old-`、`.tmp-`）、`queued_for_trash`、pending-index、或 `continuing` → 結果 `local`；**不建 `Drive`、不呼叫 rclone、不改 mirror 與索引**。
2. **建立 Drive（晚建）**：第 1 步不成立才建 `store.Drive(paths, deadline=deadline)`。`Drive.__init__` 只讀環境變數與 `config.json`、不呼叫 rclone（`store.py:810-822`）；所以「零 rclone」靠的是第 1 步先判斷，「不建 `Drive`」靠的是**晚建**，不靠 cli 預先判斷。建立失敗（`OSError`／`ValueError`，同 `seen_current` 的處理）→ 結果 `failed`。cli 對這次 presync 的**所有 id 傳同一個 `Deadline`**：期限的單位是 `Deadline`，不是 `Drive` 物件；限流狀態在磁碟上，每個 `Drive` 讀到的一樣。
3. **一次 `_directed_look`**（寫死用 `_directed_look`，不用 `_confirmation_look`：後者逾時 60 s，會超出 15 s 預算；r1 §4.3）。`RemoteStop`（期限／限流）**原樣向上丟**（`_look_at` 本來就 `except RemoteStop: raise`）。
4. 依 `_folder_state(look)`：
   - `failed` → 結果 `failed`。
   - `gone`／`orphans` → 結果 `gone`／`orphans`：**不動本機**，交給指令接下來既有的 `_refuse_if_gone`／`_lost_in_cloud`／`really_gone`（現行規則；「不在」仍要整庫列表佐證，S1-4b，只在這個少見的情況發生）。
   - `empty`（資料夾在、裡面沒有檔）→ 結果 `empty`：同 `failed` 處理（`really_gone` 也把它當「不能確認」，`store.py:2493`）。
   - `alive`：
     a. 本機有列、列的 md5 等於 `look.files["session.md"]`、mirror 檔存在且 `md5_file(mirror) == 列的 md5`（同 `seen_current` 的 `local()`）→ 結果 `current`，用本機。
     b. 否則走**專用刷新路徑**（Q-1 (c)，**契約文字**，不留給實作者猜）：
        1. **只用現有的 `Drive.download(ulid, "session.md", tmp)`**，不新增 rclone 呼叫形式。它本身就是寫 `.part-<pid>` 再 `os.replace`（`store.py:1065-1076`）。
        2. **`tmp` 在 `paths.cache` 底下、mirror 之外的私有目錄**，命名沿用 `download_many` 的 `.incoming-<pid>` 先例（`store.py:1112`；形式 `.<用途>-<pid>`，建議 `.refresh-<pid>`，避免與同行程的 `download_many` 共用目錄而互相 `rmtree`——此命名為作者的選擇，非審查指定）。mirror 與 cache 在同一個檔案系統（`store.py:159-161` 的註解），所以 `os.replace` 是原子的。**不放在 mirror 裡**：不讓 mirror 出現新的檔案種類（`rebuild_from_mirror` 掃 `*/session.md`，`store.py:4021`；`_stale_raw_files` 掃 `raw-*`，`store.py:1815`），對本機沒有的 id 也不會留下空的 `mirror/<ulid>/` 目錄。**任何結果都在 `finally` 裡清掉暫存檔**。
        3. **雲端版本完整與否只用 `raw_state(h.agora_of(hdr).get("raw"), look.files)`**（與 `mirror_one` 同一個函式，`store.py:2099`），不重寫第二套規則。`False` → 結果 `unfinished`，**本機原封不動**；`None`（舊格式或未知格式的 raw）→ 與 `mirror_one` 相同，照樣 replace 並 `index.put`，結果 `updated`（C-824-5 (b)）；`True` → 同樣往下。
        4. **順序**：下載到 `tmp` → 核對 `md5_file(tmp) == look.files["session.md"]`（不同 → 結果 `failed`：下載到的不是剛才看到的那一版）→ 解析 header 與 `raw_state` → **最後一次**第 1 步判斷（現在成立 → 結果 `local`，不 replace、mirror 不變；這是 C-824-4 (b) 的 TOCTOU 那條，**取代 v1 放在查看之後的「再讀一次」**：查看之後就判太早，下載還要約 3 s）→ **`mirror/<ulid>/` 在 `os.replace` 之前那一刻才 `mkdir`**（`unfinished`、`failed`、`local` 都不建，本機沒有的 id 才不留空目錄；低-C）→ `os.replace(tmp, mirror/<ulid>/session.md)` → `index.put(ulid, md5, hdr, body)`，md5 用 `look.files["session.md"]`。結果 `updated`。
        5. **`mirror_one` 的簽名與行為零變動**（sync／pull 的呼叫點不動；C-824-12 涵蓋既有測試）。

`_presync` 把這些結果轉成指令的行為（C-824-6～8）；`refresh_one` 本身只回結果，不印字。

### 3.2 契約表

| 編號 | 輸入 → 輸出／錯誤 | 可驗證（測試，假 rclone） | 改壞點（改了應轉紅） |
|---|---|---|---|
| C-824-1（A-1 第 1 步，本機為準） | 目標在 outbox（plain／`.done-`／`.old-`／`.tmp-` 任一種）、pending-index、垃圾桶佇列、或有人持有接續紀錄 → 寫回指令照常完成，`calls.log` **沒有任何 rclone 呼叫**；mirror、索引、outbox 的雜湊前後相同 | 每種情況一格，參數化：`fork`、`edit --add-tag`、`merge`（含單一來源）；雲端那邊另外被「別台」改過（md5 不同），仍不查。**另加一格（中-1）**：monkeypatch `store.Drive` 計數（spy），第 1 步成立時 `Drive` 建立次數為 **0**（含 merge 的每個來源都在第 1 步集合的情形） | 判斷改用 `waiting_ulids`（`.done-` 那一格轉紅，r1 §4.3「只用 waiting_ulids 不夠」）；拿掉 `continuing`／pending-index／trash 任一項（對應那一格轉紅）；把第 1 步放到查看之後；在 cli 或 `refresh_one` 開頭無條件建 `Drive`（「建立次數為 0」那格轉紅）；cli 自己另做一次第 1 步判斷而不經 `refresh_one`（C-824-1 的每一種情況各一格，改掉 `refresh_one` 內的條件而 cli 不變時，那一格轉紅） |
| C-824-2（md5 相同用本機） | 目標不在第 1 步集合，雲端 `session.md` md5 等於本機列 md5 且 mirror 檔 md5 相符 → 結果 `current`；`calls.log` 恰一次 `lsjson gdrive:sessions/<ulid>`（沒有 `-R`）、**沒有** copy／copyto、mirror 與索引不動 | 假 Drive 由「另一台」上傳；本機 `sync` 過；斷言 `calls.log` 的 rclone 子指令序列 | 改回呼叫 `store.sync`（出現 `-R`）；`current` 也下載 |
| C-824-3（md5 不同，只下載這一個） | 目標不在第 1 步集合，雲端 md5 ≠ 本機 → 恰一次 `lsjson …/<ulid>`＋一次 `copyto …/<ulid>/session.md`；mirror 檔 md5＝雲端、索引列更新（搜得到新標題）、`cloud_missing` 標記清掉；**同庫其他 session 的 mirror／索引不動**；`stage_base`（寫回後新 entry 的 `base_md5`）＝雲端 md5；寫回的內容疊在雲端版本上 | 「另一台」改了標籤與標題後，本機 `edit --add-tag` 一次；斷言上述每項與 `calls.log` 只出現這個 ulid | 不下載（`base_md5` 仍是舊 md5，轉紅）；下載整庫（出現其他 ulid 或 `-R`）；`os.replace` 後沒 `index.put` |
| C-824-4（絕不在有未送出項時覆蓋 mirror；#695 基底） | 本機 session 有未送出的 outbox 項（基底 B0），雲端已被別台改成 B1：寫回指令完成後 mirror 仍是 outbox 那版、新 entry 的 `base_md5` 仍是 B0、`calls.log` **沒有**對該 session 的 download；後續上傳是否被 `stale-base` 擋仍由 `publish.refuse`（本單不碰，既有 #695 測試保持綠）。**TOCTOU**：在**下載完成之後、`os.replace` 之前**（最後一次第 1 步判斷之前）由測試掛鉤 stage 一個 outbox 項 → 結果 `local`，mirror 不變（暫存檔已清掉） | 兩格：(a) 事先就有 outbox；(b) 下載期間才出現（monkeypatch `Drive.download` 的外包裝，在回傳前呼叫 `store.stage`；另可再加一格掛在 `_directed_look` 回傳前，同樣結果）。兩格都斷言 mirror md5、outbox `base_md5`、`calls.log`、`paths.cache` 下沒有殘留的暫存檔 | (a) 拿掉第 1 步；(b) 拿掉 §3.1 第 4 步 b-4 的**最後一次判斷**；任一個讓 mirror 變成 B1、`base_md5` 變 B1 而轉紅。**這一條是 r1 §4.3 與 PMO 條件指定要有的轉紅測試**。(b) 歸「守門」（§6.1）：對舊碼轉紅的原因是整庫同步下載了 B1，不是 TOCTOU 那條，所以它對舊碼的紅燈不算數；**實作報告必須附「拿掉最後一次判斷就轉紅」的紅燈輸出** |
| C-824-5（雲端版本不完整時本機原封不動；專用刷新路徑的契約，Q-1 (c)） | (a) 本機已有完整的 session（行與 mirror 檔都在）；雲端 `session.md` md5 不同，且它的 header 指到的 raw 在雲端還沒齊（`raw_state(...) is False`）→ 結果 `unfinished`：本機 mirror 檔、索引列、`cloud_missing` 標記**位元組不變**，暫存檔已清掉；指令用本機繼續、不報「找不到」；stderr 有「<ulid> 還沒寫完（raw 不在或 md5 不符），下次再試」那一句（低-A：本機有沒有這個 id 都印，由 `_presync` 經 `store.warn` 印，`refresh_one` 不印）。(b) **`raw_state is None`**（舊格式或未知格式的 raw）：與 `mirror_one` 相同，照樣 replace 並 `index.put`，結果 `updated`（中-3 第 3 點，低-5 (b)）。(c) 下載到的暫存檔 md5 ≠ 剛才查看到的 `look.files["session.md"]` → 結果 `failed`，本機不動。(d) 任何結果（含例外）後 `paths.cache` 底下沒有暫存檔；mirror 裡沒有新的檔案種類，本機沒有的 id 不留下空的 `mirror/<ulid>/` | (a) 假 Drive：另一台先傳新 `session.md`、raw 少一段；本機 `fork` 一次；斷言 mirror 雜湊、`index.known()`、指令 exit 0。(b) 造一個 raw 格式本版不讀的 session（`raw_state` 回 `None`）由「另一台」改過，本機 `fork`；斷言 mirror md5＝雲端、索引列更新。(c) 假 rclone 在查看與下載之間換掉 `session.md`（`FAKE_RCLONE_*` 沒有直接開關；用 monkeypatch `Drive.download` 外包裝改寫雲端檔，夾具未驗）。(d) 對每格掃 `paths.cache` 與 mirror 目錄樹 | (a) 直接用現行 `mirror_one`（`store.py:2100-2102` 會 unlink＋`index.drop`；mirror 檔消失、`fork` 報找不到而轉紅）；(b) 把 `None` 當 `False`；(c) 不核對 md5；(d) 少了 `finally` 清理、或暫存放進 mirror。**Q-1 (c) 已裁定採用，此格不再是「預期失敗的對照」**；(a) 對現行 `mirror_one` 的紅燈仍要附進實作報告 |
| C-824-6（A-2，本機沒有的 id） | id 本機沒有、雲端 `alive`：一次查看＋一次下載，索引收進它，指令照常往下走（`fork`／`merge` 讀得到來源）；`calls.log` 沒有 `-R`。id 本機沒有、雲端 `gone`：exit 1「找不到 agora:<id>」（#706 的字樣不變，理由見本列末），沒有整庫列表；`orphans`：同 `gone`。**id 本機沒有、雲端 `unfinished`（低-5 (a)）**：`_presync` 不動本機，印一行沿用 sync 的句子「<ulid> 還沒寫完（raw 不在或 md5 不符），下次再試」（`store.py:4569`），之後走現行的「找不到」（exit 1，字樣不變）；沒有整庫列表、本機沒有新檔 | 四格：alive／gone／orphans／unfinished；`machine_state` 前後只差索引收進的那一個（alive）或完全相同（gone、orphans、unfinished） | 不做 `mirror_one`（alive 那格 exit 1）；`gone` 時改去列整庫（出現 `-R`）；`gone` 時回 exit 11；`unfinished` 時把半成品留進 mirror 或索引。**「找不到 agora:<id>」字樣不得改（低-6）**：sidecar 以這個前綴比對（`_NOT_FOUND_PREFIX = '[agora] 找不到 '`，MyLinuxPool `modules/sidecar/src/sidecar/adapters/session/agora/session_admin.py`，本機 clone cfbd96185；引自審查報告 §3 低-6，**作者未獨立查證**），字樣一改，下游的「找不到」分派就失效 |
| C-824-7（本機有、雲端說不在 → 走現行路徑） | id 本機有列、查看說 `gone`／`orphans`：`_presync` 不改本機；指令接著的 `_refuse_if_gone` 照現行說「在別台被刪」並拒絕（exit 1，字樣不變）。整庫列表**只**出現在 `_lost_in_cloud` 裡（現行，一次，在 `really_gone` 再查一次確認後） | 沿用既有 `_lost_in_cloud` 的測試（`test_writeback_deadline_744.py:174-197` 一帶不改斷言）；新增一格：fork 一個雲端已被別台 purge 的 session，斷言 exit、字樣、`calls.log` 中 `-R` 恰一次且出現在兩次 `lsjson …/<ulid>` 之後 | 在 `_presync` 裡自己決定「被刪」並改標記；`gone` 時當成 `current` 繼續寫（`_refuse_if_gone` 沒機會擋） |
| C-824-8（`failed`／`empty` → 以本機繼續） | 查看失敗（rc≠0、≠3 的 `StoreError`，包含單筆 10 s 逾時；輸出讀不懂）或資料夾為空：本機有 → 指令用本機照常寫入、exit 0，stderr 一行 `[agora] …`（說明看不到雲端、以本機版本繼續）。**不印 `agora-*` marker**（它不是 `RemoteStop`；Q-2）；本機沒有 → 行為與現況相同（見 §3.3） | 假 rclone `FAKE_RCLONE_FAIL=sessions/<ulid>` 讓定向查失敗（rc=1，不含 "directory not found" 的訊息）；另測 `FAKE_RCLONE_DELAY_MATCH=sessions/<ulid>`＋`FAKE_RCLONE_DELAY_SECONDS=<n>`＋`AGORA_LOOK_TIMEOUT_SECONDS=1` 的單筆逾時（`fake_rclone.py:98-101`；`FAKE_RCLONE_DELAY` 是另一個開關，`fake_rclone.py:136`，用來看慢上傳，**不用**它） | 把 `failed` 當 `gone`（會走到 `_refuse_if_gone` 的整庫列表而轉紅：多一次 `-R`）；`failed` 時中止指令 |
| C-824-9（A-3：import 不呼叫 Drive；本機步驟保留） | `import`（無 `--session`，`ids=[]`）：stage 之前 `calls.log` 為空、沒有建立 `store.Drive`；仍先做 `store.Index(paths)` 與 `store.index_pending`：pending-index 有標記的 session（`remember` 當時寫不進索引）在 import 的 `index.by_source` 之前已進索引 | 兩格：(a) `store.Drive` 以 spy 取代，`import` 後被建立次數為 0（在 `AGORA_UPLOAD` 不是 inline 時，stage 之前不得有 rclone 呼叫；inline 上傳的呼叫發生在 stage 之後，測試以 `store.stage` 時點切開）；(b) 造一個 pending-index 標記與 mirror 檔、索引沒有它，import 同一個外部 id → 更新那個 session 而不是新建 | `import` 又呼叫 `store.sync`（(a) 轉紅）；`_presync` 對空 `ids` 直接 return 而漏掉 `index_pending`（(b) 轉紅） |
| C-824-10（A-4：期限與限流，marker 字面不變） | (a) 期限：以 `AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS` 為**這次所有 id 的定向刷新共用預算**；用完時本機有 → exit 0（照常寫入），stderr 恰一行 `agora-deadline presync budget_seconds=<N> elapsed_seconds=<N>`（`DEADLINE_RE`）與原本那句 `[agora]` 說明（字不改）；本機沒有 → exit 11、`presync <id>`、stdout 空、`machine_state` 不變。(b) 限流：同上，marker 是 `agora-rate-limited presync …`，exit 12，整個行程只印第一次（#744 C-73）。(c) merge 多個 id：已刷新完的留著（刷新對單一 id 是原子的：`os.replace`＋`index.put`），預算用完在中間：本機有的 id 以本機繼續，**第一個**本機沒有的 id 拿 exit 11／12 | 把 `test_writeback_deadline_744.py:49-91` 與 `test_rate_limited_exit_744.py` 內 presync 相關格的「慢」由整庫列表改成慢 `sessions/<ulid>` 的 `lsjson`（`slow(monkeypatch, "sessions/" + ulid, …)`）；斷言不變；另加 (c) 一格 | 預算改成每個 id 各一份（(c) 的總時間超出）；期限時丟別的例外或 exit 2；marker 的 op 不是 `presync`；期限／限流時印了第二行 |
| C-824-11（只查這一個） | 庫裡有多個 session；對其中一個寫回：`calls.log` 的 rclone 呼叫只提到這個 ulid（含 merge：只提到來源們），**沒有 `-R`、沒有 `gdrive:sessions` 單獨的列表**；`<state>/last-sync` 不被建立也不前進（寫回不再動節流時鐘）。**不 kick 上傳器（中-2）**：另加一格，outbox 有**別的** session 的未送項、`AGORA_UPLOAD=inline`，對目標寫回；**stage 之前**的 `calls.log` 不得提到那個 session（上傳器沒被叫起）；stage 之後（`_uploaded`）才可能出現對別的 session 的上傳，測試以 `store.stage` 時點切開（同 C-824-9 (a)） | `world(3, local=True)`；`last-sync` 先刪掉再跑，結束後仍不存在；inline 那格：先 stage 別的 session 一個 outbox 項再寫回目標，以 `store.stage` 的 spy 切開 `calls.log` | 呼叫 `store.sync`（出現 `-R`、`last-sync` 出現）；對所有本機 session 都查；在 `_presync` 開頭呼叫 `kick_uploader`（inline 那格在 stage 之前就出現別的 session 的呼叫而轉紅） |
| C-824-12（既有契約保持） | #744 C-14 (B)（CAS edit、delete、`_write_target` 的 fail-closed）、#744 C-2（不用到的環境變數不被讀、壞值照 exit 1 且零 IO）、#826 的 `import --session`、`seen_current` 在 continue 的行為，全部不變 | 既有測試不改斷言即綠：`test_writeback_deadline_744.py` 的 `test_c14_b_*`、`test_continue_directed_look.py`、`test_import_session_826.py`；`seen_current` 若依 §4 抽出共用判斷，其既有測試不改 | 抽出共用判斷時改到 `seen_current` 的條件（`test_continue_directed_look.py` 轉紅）；順手改了 `mirror_one` 的行為（sync／pull 既有測試轉紅） |

### 3.3 `failed`／本機沒有 id 的邊界（現況未驗，實作前先在舊碼量）

本機沒有這個 id、定向查又 `failed`（離線、單筆逾時、非 `RemoteStop`）時，今天（整庫同步）的行為：`store.sync` 列表失敗 → 印「連不上 Drive，改查本機索引」並回傳帶 `offline_error` 的索引（非 `RemoteStop`，不丟）→ `_sync_for` 再做第二次同步，同樣回退 → 指令走到 `_header_for`／`_refuse_if_gone` 的「找不到」（exit 1），**把離線說成找不到**（讀碼推論，**未在舊碼上跑過**）。契約：**本單維持現況**，不新增離線專用 exit code（那會動 `show` 那邊 exit 13 的對映，是另一單）；實作者先在舊碼上用 `FAKE_RCLONE_FAIL` 特徵化一格記下現行輸出，新碼的同一格要相同。若現況其實不是這樣，以特徵化的結果為準並回報（Q-2 附帶）。

### 3.4 PMO 條件的對照

| PMO 條件 | 滿足的方式 | 例外 |
|---|---|---|
| 寫回前仍確認自己這個 session 在雲端沒被改過 | §3.1 第 3～4 步：一次 `_directed_look`＋md5 比對；不同就更新本機再寫 | 第 1 步集合（本機有未送出的寫入）以本機為準：這時 mirror 已不是雲端版本，確認「是否被改過」由上傳器的 `base_check` 負責（#695，本單不碰） |
| 只查這一個 | C-824-11 | — |
| 不列整庫 | C-824-11 | **雲端說這個 session 不在**時，`_refuse_if_gone → _lost_in_cloud` 仍會列整庫一次（`cli.py:472`，S1-4b；該呼叫沒有期限，`cli.py:507` 不傳 deadline）。這是現行行為、只在「被別台刪掉」的少見情況發生；本單不改（Q-4） |

### 3.5 代價與已知退步（誠實列出）

1. **別的 session 不再在寫回前被同步。** 在整庫能 15 s 內完成的小庫，以前寫回前會順帶把雲端新 session 與刪除標記帶進索引；之後這件事只由讀取類指令的節流同步與 tui 的 `sync_child` 做（`sync_due`，`store.py` 的 `SYNC_THROTTLE_S`）。大庫（MEASURE 的 10,982）早就是這樣（presync 一定逾時），所以對它不是退步。
2. **import 的 `index.by_source` 去重**（`cli.py:1007`）看不到「別台剛匯入、同一個外部 session id」的結果：索引若還沒同步，會多建一個 session。這個情況需要兩台機器匯入同一個 agent 外部 id，罕見，但小庫是退步（推論，未驗）。r1 A-3 指定 import 不呼叫 Drive，本單照做並在 README 註記（Q-8）。
3. **merge 的來源在別台已被刪掉**時，merge 沒有 `_refuse_if_gone`（只有 `_need_in_cloud` 看本機標記，`cli.py:1211`）；以前靠整庫同步順帶標記，大庫早已失效。本單不補（Q-5）。
4. **寫回前不再 kick 上傳器**（v1.1，審查中-2）。以前到期的同步一進 `_sync_round` 就 `kick_uploader`（`store.py:4460-4461`），列表之前就先把 outbox 較早的項目送出去；改寫後這一步無聲消失（列表後那行「背景上傳中 N 筆／outbox 還有 N 筆沒上傳成功」，`store.py:4477-4483`，也一併消失；大庫本來就走不到那裡）。較早的 outbox 項改由**該指令 stage 後的 `_uploaded`**（寫回指令本來就會經它啟動上傳器，連同較早的項一起處理）或**下一個讀取類同步**（也會 kick）送出；continue 期間較早的項晚送，是可以接受的代價。**不在 `_presync` kick** 的理由：`AGORA_UPLOAD=inline` 時 `background.start` 會在前景上傳別的 session，使 C-824-11「`calls.log` 只提到這個 ulid」與 C-824-1「零 rclone」在 outbox 有別的項時轉紅（C-824-11 補一格釘住）。

## 4. 介面（待架構師核准的提案）

只動兩個模組，依賴方向不變（`cli → store`）；不新增模組、不新增環境變數、不新增 CLI 旗標。

### 4.1 `store.py`（擁有「問 Drive、改 mirror 與索引」）

```python
# 提案：對一個 session 做一次定向刷新（寫回前用）。回下列結果之一；不印字。
RefreshState = Literal["local", "current", "updated", "unfinished", "gone", "orphans", "empty", "failed"]

def refresh_one(paths: Paths, index: "Index", ulid: str, *, deadline: Deadline | None = None) -> RefreshState: ...
```

- **簽名**（v1.1，審查中-1、低-1、低-2）：`refresh_one(paths, index, ulid, *, deadline=None) -> RefreshState`。結果型別是 `Literal` 型別別名（不是字串 tuple），cli 的分支可以靜態檢查；**沒有 `drive` 參數、沒有 `warn` 參數**（它不印字，介面最小）。`Drive` 由 `refresh_one` 自己在第 1 步不成立之後才建（§3.1 第 2 步）；期限由 `deadline` 傳入，cli 對所有 id 傳同一個 `Deadline`。
- **錯誤契約**（低-3 的單一說法）：Drive 的**查看與下載失敗都不丟**（回 `failed`）；**`RemoteStop`（`DeadlineExceeded`、`RateLimited`）原樣向上丟**；**設定錯誤照 `look_timeout()` 丟 `StoreError`**（`AGORA_LOOK_TIMEOUT_SECONDS` 壞值，「a setting error: raise, never "not seen"」，`store.py:2354`）。**本機的 `OSError`（磁碟滿、權限）不當成 `failed` 吞掉**：照 `mirror_one` 的現況往上丟（fail loud），暫存目錄仍在 `finally` 清掉（低-C）。**行為變化**：`merge` 以前不會讀這個變數（`_lost_in_cloud` 只在 continue／fork／edit），改後 merge 在需要查看時也會因壞值失敗（exit 2，零寫入）；只在第 1 步不成立時才讀（Q-10，已裁定接受）。
- **store 的公開名稱只有兩個**：`refresh_one` 與 `local_write_pending`；沒有 `holds_local`。「本機為準」的完整判斷（`local_write_pending(...) or continuing(...)`）**只寫在 `refresh_one` 的第 1 步**。
- 抽出共用的本機判斷（**純重構**）：

  ```python
  def local_write_pending(paths: Paths, ulid: str) -> bool:
      """outbox_folders（含 .done-）｜queued_for_trash｜pending-index：這個 session 在本機有還沒被雲端確認的寫入。"""
  ```

  `seen_current` 的 `local()` 改呼叫它（條件與順序不變，C-824-12）；`refresh_one` 在它之外再加 `continuing(paths, ulid)`（`seen_current` 不含 `continuing`，本單不改它的語意；Q-9）。
- **`mirror_one` 不改**。第 4 步 b 的專用路徑（§3.1，Q-1 (c) 五點）寫在 `refresh_one` 內或它的私有輔助函式裡，不新增公開名稱。

### 4.2 `cli.py`（擁有「要不要查、印什麼、什麼時候是 11／12」）

`_presync(paths, ids) -> store.Index` **名稱與簽名不變**（既有測試以它為接縫：`test_writeback_deadline_744.py:92` 的 spy、`test_remote_stop_sites_744.py:690` 的 row），內容改為：

```python
def _presync(paths, ids):
    index = store.Index(paths)
    store.index_pending(paths, index, store.warn)           # 與 store.sync 開頭相同的兩個本機步驟（store.py:4434-4435）
    deadline = _writeback_deadline()                          # 一次，所有 id 共用
    try:
        for i in ids:
            state = store.refresh_one(paths, index, _ulid_of(i), deadline=deadline)
            …（failed／empty／unfinished：各印一行 [agora]；其餘不印；unfinished 本機有沒有這個 id 都印，經 `store.warn`）
    except store.RemoteStop as e:
        …（同現行：absent 的 id → e.tag("presync", absent[0]) 後 raise；否則 remote_exit.emit(e, "presync")＋原句 [agora]，回傳索引）
    return index
```

（偽碼只是說明責任歸屬。cli **不判斷**「本機有沒有未送出的寫入」、**不建 `Drive`**、**不呼叫 `kick_uploader`**；這三件事分別屬於 `refresh_one` 第 1／2 步與 §3.5-4。）

- `_sync_for` **保留**：`cmd_show` 與其他讀取類指令仍用它（`cli.py:3534`）；寫回類不再呼叫。
- `except RemoteStop` 區塊維持現狀：`absent` 的定義仍是「索引沒有該 id 的 header」，`e.tag("presync", absent[0])` 與 `remote_exit.emit(e, "presync")` 的字面與次序不變（A-4）。
- `_prepare_deadlines`（`cli.py:4082-4083`）與 inline 上傳的期限（`cli.py:4088-4089`）不動。

### 4.3 與 r1 §4.2 的對照

A-1～A-6 全部照 r1；本單新增的只有：`local_write_pending` 的抽出（純重構）、`refresh_one` 的結果型別 `RefreshState`、`unfinished` 的保護（Q-1 (c)，專用刷新路徑）、`index_pending` 的保留（C-824-9）、「最後一次本機判斷」放在 `os.replace` 之前（C-824-4 (b)）。與 r1 不同的一處：r1 A-1 寫「failed → 以本機繼續並印 marker」，本單改成不印 marker（D-824-5、Q-2）；**以本設計為準**（架構師審查 §1.2：marker 只為 `RemoteStop` 存在，`remote_exit.py:32-39`）。新增 `store` 公開函式 `refresh_one`、`local_write_pending` 兩個名稱，只進 `docs/architecture/overview.md` 的 store 說明、不進 README（它們不是 CLI 介面；Q-12 已裁定）。

## 5. 與 #744、#695、#610 的互動

- **#744**
  - C-14 (A) 的「放棄同步、不當成失敗、本機有就繼續」與 exit 11／12 的對映**逐字保留**；變的只有預算量的是什麼：由「一次整庫同步」變成「所有 id 的定向刷新」。環境變數名與預設 15 s 不動；README `:218` 的括號要改（§6）。
  - `RemoteStop` 在單筆內：`Drive._run` 先 `backoff.check`（`store.py:865-868`）→ `RateLimited`；期限用完 → `DeadlineExceeded`；兩者都穿過 `_look_at`（`store.py:2340-2341`）與 `refresh_one` 的 `except StoreError`（**必須先 `except RemoteStop: raise`**，同 #744 C-5 的規矩）。`test_remote_stop_sites_744.py` 有一張「每個 `except` 站點」的計數表（`:75-95` 一帶，含 `("cli.py", "_presync"): 1` 與 `("store.py", "_look_at"): 1`），`refresh_one` 新增一個站點 → 表要加一列，不加該測試轉紅（這是預期的守門）。
  - 單筆 10 s＋下載（約 3.1 s，MEASURE run3 `copyto`）理論上可在 15 s 內完成；`list_one` 實際耗時**未驗**。單筆查看超過 10 s 是 `failed`（`StoreError`），不是 `DeadlineExceeded`（除非剛好撞到預算）。
- **#695**：C-824-4。刷新讓 mirror 前進到雲端版本，之後 `stage_base` 等於雲端 md5，上傳時 `base_check` 通過：寫在最新版本之上，這是正確的；唯一要防的是「有未送出項還覆蓋 mirror」。判斷用 `outbox_folders`（含 `.done-`，上傳器 `restore_done` 前的暫時移開），不是 `waiting_ulids` 以外的第三個來源。
- **#610 local-ahead**：前景刷新改了索引列之後，同時進行的背景 `sync` 以 `index.md5(ulid) != before.get(ulid)` 看出本機較新而保留（`store.py:4386-4396`，`_local_ahead`），這是正確的；但**前景的刷新自己沒有 local-ahead 保護**，所以 §3.1 的判斷順序（第 1 步、第 4 步 b-4 的最後一次判斷）是它**唯一**的防線 → C-824-4、-5 釘住。
- **上傳器並行**：上傳器送同一個 ulid 時該 ulid 在 `.done-`，`outbox_folders` 看得到（#826 L-2）→ 第 1 步成立 → 不下載。
- **S1-4b／#152**：本單不用定向查的 `gone` 去做刪除判斷（不寫 `cloud_missing`、不整庫佐證），只把它轉給現行路徑。

## 6. 測試計畫、PR 切分、文件同步

### 6.1 測試（假 rclone，不連真 Drive）

- 新檔 `tests/unit/test_presync_targeted_824.py`，第一行 `import _guard`；用 `_deadline_744_world.py` 的 `world`、`run`、`slow`、`budget`、`calls`、`machine_state`（它們已經把 `HOME`、`AGORA_*`、`ANGAREION_*` 指到暫存目錄，照 `AGENTS.md`「測試隔離」）；`AGORA_RCLONE` 指到 `tests/fakes/fake_rclone.py`，`AGORA_UPLOAD=inline`。不碰真的家目錄、agora 目錄與 Drive。
- 每條契約至少一個**先對舊碼轉紅**的測試：C-824-1（舊碼會呼叫 `lsjson -R`）、-2、-3、-6、-9(a)、-10、-11（含 inline 那一格：舊碼在 stage 之前就 kick 上傳器）；**對新實作改壞才轉紅（守門）**：-4(a)、**-4(b)**、-5（(a) 另附對照：現行 `mirror_one` 轉紅）、-7、-8、-9(b)、-12，以及 C-824-1 的「`Drive` 建立 0 次」、C-824-6 的 `unfinished` 格。**-4(b) 歸守門**（低-4）：舊碼轉紅的原因是整庫同步下載了 B1、不是 TOCTOU 那條，所以實作報告必須附「**拿掉最後一次判斷就轉紅**」的紅燈輸出。實作報告附每個改壞點的紅燈輸出；**沒轉紅的要列出**。
- 既有測試要改（實作者逐一 `grep` 並把清單寫進 PR 說明）：`test_writeback_deadline_744.py` 的 `:49`、`:64`、`:76`（`slow(…, LIST, …)` 改成慢單一 session 的 `lsjson`；`:76` 的 exit 11 來源改成「本機沒有、定向查逾時」）、`:110`（它 monkeypatch `cli._sync_for`，`_presync` 不再呼叫它，改成斷言：同一次 `_presync` 呼叫傳給每次 `refresh_one` 的 `deadline` 是同一個物件、`budget()==7`，兩次 `_presync` 呼叫之間是不同物件；`ids=[]` 那次沒有 `refresh_one` 呼叫，不斷言 deadline）；`test_rate_limited_exit_744.py:400-423`、`:621-684` 一帶；`test_remote_stop_sites_744.py:690`（row 改 patch `store.refresh_one`）與站點計數表。其餘出現 `presync` 的檔（`test_continue_deadline_744.py`、`test_deadline_regression_744.py`、`test_deadline_744.py`、`test_import_session_826.py`）逐一確認，不確定的列入報告。
- 跑法：`uv run pytest tests/unit/test_presync_targeted_824.py tests/unit/test_writeback_deadline_744.py tests/unit/test_rate_limited_exit_744.py tests/unit/test_remote_stop_sites_744.py tests/unit/test_continue_directed_look.py tests/unit/test_import_session_826.py`；整套由 PM 跑。（pytest 輸出會被 hook 壓縮，照 memory：導向 log 檔再 grep。）
- 不在假 rclone 範圍、**未驗**：真 Drive 上 `list_one` 單次耗時、單筆查看逾時的實際分佈、真的 `rc=3` 以外的「資料夾不在」回應。合併前要不要在 worker 2301 做一次唯讀量測，列為 Q-11。

### 6.2 PR 切分

**預期一個 PR**（設計＋實作＋文件同步；src 約 60～90 行加上測試）。理由：`_presync` 的語意與 `refresh_one` 彼此沒有可獨立發佈的中間狀態（只改一半，presync 要嘛仍整庫、要嘛少了保護）。若架構師希望把 `local_write_pending` 的抽出獨立（純重構、`seen_current` 測試不改），可切成兩個 PR；本單不建議。

### 6.3 文件同步（同一個 PR）

| 檔案 | 位置 | 改成 |
|---|---|---|
| `README.md` | `:218`（結束碼 11 那列）括號「`AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS`（預設 15，… 的寫回前置同步，逾時不是 11：放棄同步、用本機索引照常存 outbox）」 | 「…的寫回前置刷新（只查這個 session，不列整庫）…」，其餘字不動 |
| `README.md` | `:321`「寫回前的同步被限流時，指令以本機索引繼續，但要再問 Drive 的那一步…」 | 「寫回前的刷新」；加一句「寫回不再同步別的 session，也不再推進同步節流時鐘，也不在寫回前叫起上傳器（較早的未送出項由該指令寫入後的上傳或下一個讀取類同步送出）；import 寫入前不連 Drive」；**一併寫出 marker 的頻率變化（低-7，下游看得到）**：大庫上 `agora-deadline presync` 原本幾乎每次到期的寫回都會出現（整庫列表一定先用完預算），改後只在**這幾個 session 的定向刷新真的用完預算**時才出現；查看失敗（`failed`／`empty`）不印任何 `agora-*` marker，只印一行 `[agora]` 說明（Q-2） |
| `docs/architecture/decisions.md` | 新列 D-824-1（理由欄寫 §8，**並註明「取代 #744 C-14 (A) 的『整庫同步』部分，exit／marker 契約不變」**；狀態「設計已核准、未實作」，merge 時改「已實作」） | 設計文件與總圖／決策清單同一個 PR（`AGENTS.md`「專案架構師可以 commit 的路徑」） |
| `docs/architecture/overview.md` | `store` 與 `cli` 的模組說明：`refresh_one`、`local_write_pending`、`_presync` 的新職責 | 同上 |
| `docs/design-notes/744-deadline-backoff.md` | **不改**（歷史設計）；C-14 (A) 的描述以本單 §5 為準 | 在 D-824-1 的理由欄註明「取代 #744 C-14 (A) 的『整庫同步』部分，exit／marker 契約不變」 |

## 7. 風險與未驗

| # | 內容 | 狀態 |
|---|---|---|
| R-1 | `mirror_one` 在雲端版本不完整時會刪掉本機檔與索引列（`store.py:2099-2102`）。照 r1 原樣重用，寫回目標會消失 | 讀碼確認；對策見 C-824-5、Q-1 |
| R-2 | 第 1 步到 `os.replace` 之間有窗（查看最長約 10 s、下載約 3 s）可能有別的行程 stage 同一個 session；`store` 不能 import `cas_edit.session_write_lock`（依賴方向），且 #695 C-5 規定寫鎖內不查網路 | 以「再讀一次＋暫存名下載後才 replace」縮窗，不消除；殘餘窗未驗（Q-7） |
| R-3 | `list_one` 單次耗時、單筆逾時分佈在真 Drive 上未驗 | 未驗（Q-11） |
| R-4 | §3.3 的舊碼行為（離線＋本機沒有 id）是讀碼推論 | 實作前特徵化 |
| R-5 | 假 rclone 的單一資料夾 `lsjson` 能否模擬「雲端版本不完整」（header 指到沒傳完的 raw）；`FAKE_RCLONE_*` 沒有直接開關，可能要由「另一台」的 `store.stage`＋少傳一段 raw 造出 | 未驗，實作時決定夾具；造不出來要在報告寫明 |
| R-6 | 失敗的查看不印 `agora-*` marker：期限以外的 `failed` 不會再出現 `agora-deadline presync`；且大庫上這個 marker 的出現頻率大幅降低（低-7，寫進 README）。**已查實，風險不成立**：MLP PM 與 PMO 確認 MLP master 沒有任何程式解析 `agora-deadline presync`（架構師讀 MLP 本機 clone cfbd96185 也一致：sidecar 依結束碼 11／12 分派，`agora-deadline` 只在一個 sidecar 測試裡當「不是狀態行」的樣本） | 已查實（Q-2；走 (i)） |
| R-7 | 寫回不再推進 `last-sync`：以前（小庫）寫回順帶把節流時鐘前進，之後的讀取指令會晚一點才同步 | 推論，影響上限是多一次讀取指令的同步，可接受 |
| R-8 | `continue` 在 `seen_current` 回 `None` 後才進 `_presync`（`cli.py:2903-2905`）：`seen_current` 因「md5 不同」或「查看失敗」回 `None` 時，`refresh_one` 會對同一個 session 再查一次（兩次 `list_one`） | 接受，罕見（Q-6） |
| R-9 | 寫回前不再 kick 上傳器（中-2，§3.5-4）：以前到期的同步一進 `_sync_round` 就 `kick_uploader`（`store.py:4460-4461`），大庫上即使 presync 逾時，較早的 outbox 項也會先被叫起來送；改後這些項要等該指令 stage 後的 `_uploaded` 或下一個讀取類同步。continue 期間（接續結束前）較早的項晚送。推論，未跑過 | 接受（架構師裁定：「寫回指令 stage 之後本來就會經 `_uploaded` 啟動上傳器」）；C-824-11 inline 那一格釘住「stage 之前不叫起」 |

## 8. 決定（架構師已核准；D-824-1～6 的細節已含 v1.1／v1.2 修正）

- **D-824-1**：寫回前置由整庫同步換成對每個目標 id 的一次定向刷新（A-1）；`_presync` 名稱與簽名不變，期限環境變數不改名；`refresh_one(paths, index, ulid, *, deadline=None) -> RefreshState`，第 1 步判斷只在 `refresh_one` 內、`Drive` 晚建。**取代 #744 C-14 (A) 的「整庫同步」部分，exit／marker 契約不變**（理由欄照此寫入 `decisions.md`）。
- **D-824-2**：本機有未送出寫入（`outbox_folders` 含 `.done-`、pending-index、垃圾桶佇列、接續中）時以本機為準、不查、不建 `Drive`、**絕不覆蓋 mirror**。
- **D-824-3**：雲端版本不完整時本機原封不動（`unfinished`）；不使用會刪本機檔的現行 `mirror_one` 路徑，改走「下載到 `paths.cache` 下的私有暫存 → `raw_state` → 最後一次本機判斷 → `os.replace`＋`index.put`」（Q-1 (c)，§3.1 第 4 步 b）；`mirror_one` 不改。
- **D-824-4**：import（無 id）寫入前不呼叫 Drive，但保留 `Index(paths)` 與 `index_pending` 兩個本機步驟。
- **D-824-5**（定案）：查看失敗（`failed`／`empty`）以本機繼續、只印 `[agora]` 說明、不新增 marker；marker 與 exit 11／12 只來自 `RemoteStop`（字面不變）。理由：MLP PM 與 PMO 已確認 MLP master 沒有任何程式解析 `agora-deadline presync`，所以不為 `failed` 假造 marker 沒有下游成本。`unfinished` 也印一行說明（本機有沒有都印，低-A）。
- **D-824-6**：不做背景列表（A-6）；delete、CAS edit、上傳器、`import --session` 不碰；**寫回前不 kick 上傳器**（較早的 outbox 項改由該指令 stage 後的 `_uploaded` 或下一個讀取類同步送出，§3.5-4、R-9）。

## 9. 已裁定的問題（Q-n）

架構師審查（`ARCH-824-review.md` §4）對 Q-1～Q-12 全採本設計 v1 的建議；Q-1 的形狀由審查中-3 寫死（已併入 §3.1 第 4 步 b 與 C-824-5）。

| # | 問題 | 裁定（理由一句） |
|---|---|---|
| Q-1 | `mirror_one` 在雲端版本不完整時刪本機檔與索引列（R-1）。(a) 照 r1 重用／(b) 給 `mirror_one` 加關閉刪除的參數／(c) `refresh_one` 另走「下載到暫存名 → 檢查 → `os.replace`」 | **採 (c)**，形狀照 §3.1 第 4 步 b 的五點：不改 sync／pull 共用的 `mirror_one`（零回歸），同時把 TOCTOU 的窗縮到 replace＋put，而且「是否完整」仍只有 `raw_state` 一套規則。(a) 不接受 |
| Q-2 | 查看 `failed`／`empty` 要不要有 marker？下游有沒有解析 `agora-deadline presync`？ | **`failed`／`empty` 只印 `[agora]` 說明，不印 marker**（marker 的格式只為 `RemoteStop` 定義，`remote_exit.py:32-39`；假造 `agora-deadline` 會讓 budget／elapsed 欄位說謊）。**下游查實：MLP PM 與 PMO 確認 MLP master 沒有解析 `agora-deadline presync`，走 (i)**；D-824-5 定案 |
| Q-3 | id 本機沒有、定向查 `gone`：直接「找不到」還是補整庫佐證？ | **直接「找不到」（exit 1），不做整庫佐證**：這一步不改任何本機狀態，整庫佐證只為「刪除標記」存在（S1-4b）；`_refuse_if_gone` 在標頭不存在時本來就直接丟「找不到」，不列整庫（`cli.py:503-506`） |
| Q-4 | 本機有、查看 `gone` 時 `_lost_in_cloud` 仍列整庫一次且沒有期限（`cli.py:472`、`:507`） | **本單不改**：整庫列表只在雲端說「不在」時發生，而且是刪除判斷的保護；沒有期限是既有問題，另開 d |
| Q-5 | merge 沒有 `_refuse_if_gone` | **另開 d**：merge 補 `_refuse_if_gone` 是行為變更（可能拒絕今天能完成的 merge），不屬於「換 presync 的實作」 |
| Q-6 | `_presync` 之後 `_refuse_if_gone` 又做一次定向查（兩次 `list_one`） | **第一版接受**；先量到單次耗時（Q-11）再決定要不要讓 `_refuse_if_gone` 吃刷新已有的查看結果（那會改 `_lost_in_cloud` 的介面，要另外審） |
| Q-7 | R-2 的殘餘窗要不要用 per-session 鎖補 | **不加鎖**：`store` 不能依賴 `cas_edit`（依賴方向），#695 C-5 也禁止鎖內查網路；第 4 步 b-4 已把窗縮到 replace＋put，README 不宣稱原子 |
| Q-8 | import 不呼叫 Drive 後小庫的 `by_source` 去重退步 | **接受，README 註記**：r1 A-3 指定 import 不呼叫 Drive；跨機重複匯入同一個外部 id 罕見，大庫本來就是這樣 |
| Q-9 | 第 1 步集合含 `continuing`，`seen_current` 的 `local()` 不含 | **含 `continuing`，`seen_current` 不改**：接續中的 session 會被那個接續寫回，刷新 mirror 會讓它的基底錯掉；不動 `seen_current`，continue 的既有行為不變 |
| Q-10 | `AGORA_LOOK_TIMEOUT_SECONDS` 壞值讓 merge 也失敗 | **接受**：與 continue／fork／edit 今天在途中讀它一致（fail-fast、零寫入）；改成在 `_prepare_deadlines` 預先驗證會把 continue 等指令的結束碼從 2 改成 1，不在本單做；C-824-12 加一格釘住 |
| Q-11 | 合併前要不要在 worker 2301 做唯讀量測 | **要做唯讀量測，但不擋合併**：量單一 session 的 `list_one` 與一次下載，決定 Q-6 與 15 s 預算夠不夠。真 Drive 的操作由 PM 決定授權與執行（比照 MEASURE），結果寫進 D-824-1；R-3 在量到之前標「未驗」 |
| Q-12 | `refresh_one`、`local_write_pending` 要不要進 `overview.md` 的公開介面清單 | **進 overview、不進 README**：它們是 store 的公開邊界、不是使用者介面；總圖的改動與設計同一個 PR |

**Q-2 的結果**（已查實，走 (i)；原本的 (ii)——有使用者把 `agora-deadline presync` 當訊號時另開 d 加獨立 marker——不成立，不做）：沒有任何使用者把 `agora-deadline presync`（exit 0 那一行）當訊號，照 D-824-5 實作；只需在 README 與 PR 說明寫出低-7 的頻率變化（§6.3）。

## 10. 被捨棄的方案

- **把整庫列表放背景、寫回只用本機索引**（MEASURE 的 A 原案）：看不到別台剛做的變動，不滿足「確認自己這個 session 沒被改過」。
- **加大預算（例如 15 s → 60 s）**：成本隨庫大小線性長，且每台每次寫回都列一次 11.6 MB。
- **`_presync` 改用 `seen_current`**：`seen_current` 在「md5 不同」時回 `None` 並要求呼叫端再做整庫同步（`store.py:2435-2437`「改走完整同步」），正是要去掉的那一步；它也不處理「本機沒有的 id」。
- **對雲端 `gone` 就地標 `cloud_missing`**：那是 `_confirm_missing`／`really_gone` 的整庫佐證職責（S1-4b、#600），寫回前置不該越權。
