# 886：`Index()` 在多行程同時開啟／重建時偶發 `disk I/O error`——IOERR 改走持鎖路徑再看一次

狀態：設計 v1（作者模式，架構師親寫；PMO 12-20 裁定要處理、出最小做法；非作者審查通過後直接實作，不再交 PMO）。基於 main bd5162a2 的讀碼與 #885 的實驗（`/home/worker/work/MyAiStorage-team/REPORT-885-arch.md`、`m885/`）。**本設計不靠負載、不靠牆鐘**：契約都是確定性測試（fake 在指定呼叫丟 IOERR、`fcntl.flock` 包裝器放在固定交錯點）。

## 0. 結論

1. **改什麼**：`Index.__init__` 對 SQLite 的 **I/O 錯誤（`SQLITE_IOERR` 與其擴充碼）**不再原樣丟出，而是**走持鎖路徑再看一次**：(a) 無鎖快路徑遇 IOERR → 關連線、落到既有的持鎖段（`store.py:4044` 起）；(b) 持鎖段的 `_setup` 遇 IOERR → 在**同一把鎖內**關掉連線、用新連線**重做一次 `_setup`**；第二次仍 IOERR 就**原樣丟出**（exit 1，與今天相同）。
2. **不改什麼**：**不**改成一律持鎖（常見路徑仍無鎖、不寫）；IOERR **仍不是損壞**——不刪檔、不重建、不印「索引檔損壞」；#872 的「只在確認 `CORRUPT`／`NOTADB` 才刪」一字不動；無新環境變數、無新旗標、無新檔案、無新的等待或 sleep。
3. **大小**：`store.py` 約 +13 行程式（含 docstring／註解約 +25）、測試約 150 行；單一 PR。
4. **誠實的限制**：我**沒有**證據證明這個最小改動能把 c11 的偶發失敗降到 0（§2.3）；它處理的是**可以推論、可以確定性測試**的情形（IOERR 發生在無鎖快路徑，或發生在持鎖段但換新連線再試即可）。若上線後 c11 仍在高負載下偶發，下一步是 J-886-2（有界重試迴圈），**不是現在做**。

## 1. 現況（`src/agora/store.py`，bd5162a2）

```
4026  def __init__(self, paths):
4029      if path.exists():
4030          try:
4031              self._connect(path)
4032              if self._ready():       # the common case writes nothing: no DDL, no lock
4033                  return
4034          except sqlite3.DatabaseError as e:
4035              if not _is_corrupt(e):
4036                  raise                       ← IOERR 在這裡原樣丟出（無鎖快路徑）
4037              ... 關連線，落到持鎖段
4044      with open(paths.cache / "index.lock", "a") as lock:
4045          fcntl.flock(lock, fcntl.LOCK_EX)   ← 無期限阻塞（既有，#872 沒改）
4046          existed = path.exists()
4047          try:
4048              bumped = self._setup(path)
4049          except sqlite3.DatabaseError as e:
4054              if not (existed and _is_corrupt(e)):
4055                  raise                       ← IOERR 在這裡原樣丟出（持鎖段）
4059              path.unlink() ...               ← 只有確認損壞才刪（#872）
4061              bumped = self._setup(path)      ← 刪了之後的唯一一次重試
```
`_is_corrupt`（`store.py:4016`）只認 `SQLITE_CORRUPT`、`SQLITE_NOTADB`；其餘（含 IOERR）註解寫「about the situation, not the file, so nothing is deleted (#872)」。

## 2. 為什麼 IOERR 值得再看一次、證據是什麼

### 2.1 失敗現場（#885 的原樣簽名）
c11（4 個子行程同時開一個壞掉的索引）在 12 個並行加壓時偶發子行程 exit 1，簽名都是 `sqlite3.OperationalError: disk I/O error`。把 9 份失敗 log 的 store.py 堆疊歸類（`m885/c11-fail-logs/`）：

| 失敗位置 | 次數 | 在哪個階段 |
|---|---|---|
| `__init__:4031 → _connect:4098`（`PRAGMA synchronous`） | 5 | **無鎖快路徑** |
| `__init__:4048 → _setup:4079 → _ready:4125`（`PRAGMA user_version`） | 4（一份 log 內有重複堆疊） | **持鎖段** |
| `__init__:4048 → _setup:4078 → _to_wal:4115` | 1（同一份 log） | **持鎖段** |

兩個 SQLite 版本（3.45.1、3.53.1）都有同樣簽名，相同人造負載下機率相同（#885）。**所以快路徑與持鎖段兩處都要處理**，只改快路徑會留下近一半的失敗點。

### 2.2 為什麼「換到持鎖路徑／換新連線再看一次」合理（推論，未用 strace／gdb 證實）
- SQLite 的 WAL 檔（`-wal`、`-shm`）是跨行程共享狀態；持鎖的勝者在重建時會 `unlink` 損壞的 `index.sqlite` 並清掉殘留的 `-wal`／`-shm`（`_setup` 與 #872 的刪除，`store.py:4059`、`4071` 起）。無鎖快路徑的行程在這個窗口內開著連線，可能讀到「檔案被換掉」的瞬間，得到 `SQLITE_IOERR`（含擴充碼，如 `SHMOPEN`／`SHORT_READ`）。這個錯誤**描述的是那一刻的狀態，不是檔案內容壞了**。
- 持鎖之後，勝者已經做完（鎖由它釋放），再看一次看到的是**穩定的檔案**——這正是 `index.lock` 存在的目的（`store.py:4041-4043` 的註解）。
- 持鎖段的 IOERR（`_ready`／`_to_wal`／`_connect`）可能來自**手上那條連線是在檔案被換之前開的**（快路徑留下的、或剛開就撞上的）；關掉它、開新連線再做一次 `_setup`，是對「連線過期」的標準處理。

### 2.3 我量到了什麼、沒量到什麼（不誇大）
用原型（副本，已還原）在 12 並行＋人造 CPU 負載下重跑 c11：**快路徑那一類失敗（`__init__:4031`）在原型的失敗堆疊裡沒有再出現**（基準 5/9 份 log 是這一類；原型失敗的堆疊都在持鎖段）；但整體失敗率**沒有可靠的下降證據**（基準 2/36＋2/36；原型各批 1/36、1/48、4/36、0/36、0/36——樣本小、機器上有他人負載，變異比差異大）。持鎖段「第一次 IOERR 後立刻重試」是否常成功，我**沒有足夠事件數**判斷。PMO 指示不要再用負載重現（只准 `nice -n 19 taskset -c 0,1`＋帶 timeout），本設計因此**只靠確定性測試**，不宣稱量過成效。

## 3. 設計

### 3.1 精確改動（行數估計）

| 位置 | 改動 | 行 |
|---|---|---|
| `store.py`（`_is_corrupt` 旁） | 新 `_is_ioerr(e) -> bool`：`code = getattr(e, "sqlite_errorcode", None)`；`return code is not None and code & 0xFF == sqlite3.SQLITE_IOERR`（含擴充碼；`None`、非 IOERR 一律 False） | +6（含 docstring） |
| `Index.__init__` 快路徑（`:4035`） | `if not (_is_corrupt(e) or _is_ioerr(e)): raise`；註解一句說明「I/O 錯誤也只是去持鎖段再看一次」 | +2 |
| `Index.__init__` 持鎖段（`:4048`、`:4061` 兩處 `self._setup(path)`） | 都改呼叫新方法 `self._setup_again_on_ioerr(path)` | 0（換名） |
| 新方法 `Index._setup_again_on_ioerr(self, path)`（`_setup` 旁） | `try: return self._setup(path)`；`except sqlite3.DatabaseError as e:` 非 IOERR → `raise`；IOERR → 若有 `self.db` 就 `close()` 並 `del`，然後 `return self._setup(path)`（**第二次的任何錯誤原樣丟出**） | +11（含 docstring） |
| 合計 | | **約 +13 行程式、含註解約 +25** |

重點語意：
- **IOERR 不進損壞分支**：`__init__` 持鎖段 `except sqlite3.DatabaseError as e: if not (existed and _is_corrupt(e)): raise` 原樣保留；第二次 IOERR 仍由它判為「不是損壞」並丟出——**不刪、不重建**。
- 第一次 IOERR、重試時才暴露**真的損壞**（CORRUPT／NOTADB）→ 例外照既有路徑進入 `except`，走 #872 的刪除重建（一次刪、一行說明）。**IOERR 只是「再看一次」的理由，判斷損壞仍只看 CORRUPT／NOTADB。**
- #872 的「刪除之後只重試一次」（`:4061`）：刪除後的 `_setup` 若遇 IOERR 也用同一個方法再看一次（共多一次嘗試）；若遇 CORRUPT／NOTADB（新檔又壞）仍原樣丟出，與 C-872-14 一致。

### 3.2 重試時等多久；與 #872 的 lock／deadline 怎麼對
- **不新增任何等待**：快路徑→持鎖段那一步用的是**既有的** `fcntl.flock(lock, LOCK_EX)`（`:4045`，**無期限阻塞，#872 以前就是這樣，不改**）。鎖的持有者正是正在重建／換檔的行程，等它放鎖＝等窗口關閉，這個等待本身就是退讓；不另加 `sleep`。
- 持鎖段的「重做一次」**沒有 sleep**（不重複 `_to_wal` 的 0.02 s 迴圈）：兩次嘗試之間沒有其他持鎖者會動檔案，另一種競爭者（無鎖讀者）不會刪檔。若 PM 想要有界重試迴圈＝J-886-2，不在本設計。
- **SQLite 自己的等待上限不變**：每條連線 `busy_timeout = INDEX_BUSY_MS`（30 s，`:4009`、`_connect`）、`_to_wal` 迴圈 ≤ `INDEX_BUSY_MS`。最壞多出的時間＝**多一次 `_connect`＋`_setup`**，各自仍受同一組上限。
- **與 #744 deadline 無關**：`Index()` 是本機操作，不在任何 Drive 期限內（#872 同）；本改動不引入遠端呼叫。
- **與 #872 的 lock**：同一把 `index.lock`，同一段 `with open(...)`；重試發生在**持鎖期間**，不放鎖再搶（沒有新的鎖順序、沒有死結面）。

### 3.3 不採用的做法
- **一律持鎖**：每次開索引都序列化，常見讀路徑變慢；brief 明確不要。
- **把 IOERR 當損壞（刪檔重建）**：IOERR 也可能是真的磁碟／權限問題，誤刪可用索引——違反 #872 的資料安全原則。
- **加 sleep／有界重試迴圈**：沒有證據需要（§2.3），列為 J-886-2。
- **只改快路徑**：§2.1 的表顯示近一半失敗在持鎖段。

## 4. 契約（C-886-n）：全部確定性，沿用 `tests/unit/test_index_autorebuild_872.py` 的夾具（`world`、`unlinks`、`rebuilds`、`fake_error`、`image`、`opened`、`check_ok`）

共同做法：**fake 在指定呼叫丟 `fake_error(sqlite3.OperationalError, <code>, "SQLITE_IOERR…", "disk I/O error")`**；沒有執行緒競賽、沒有牆鐘、沒有外部負載；`fcntl.flock` 以包裝器計數或放在固定交錯點（仿 `test_c11_a_winner_that_finished_while_we_waited_is_not_deleted`，`:682`）。IOERR 碼用 `10`（plain）與擴充碼（`10 | 1<<8`＝266 READ、`10 | 2<<8`＝522 SHORT_READ、`10 | 18<<8`＝4618 SHMOPEN）參數化。

| # | 契約（輸入 → 輸出） | 轉紅點（改壞什麼會紅） |
|---|---|---|
| C-886-1 | **快路徑 IOERR 一次、健康索引**：`Index._ready`（或 `_connect`）第一次呼叫丟 IOERR、之後走真的實作 → `Index(paths)` **成功**；`fcntl.flock(…, LOCK_EX)` 在第一次失敗**之後**恰被呼叫一次（持鎖路徑被走到）；`rebuilds == []`、`unlinks` 無 `index.sqlite` 刪除、stderr 沒有「索引檔損壞」、`opened(paths) == world.ulids`、檔案映像（`image`）不變 | 快路徑仍 `raise`→`pytest.raises` 外洩（紅）；沒走持鎖路徑→flock 計數格紅；把 IOERR 當損壞→出現刪除或損壞行（紅） |
| C-886-2 | **持鎖段 IOERR 一次**（以 v1 索引讓流程進入持鎖段，`make_v1(world.db)`）：`_to_wal`、`_ready`（第二次呼叫）、DDL（`_tx`）各丟一次 IOERR → **成功**，`_connect` 被呼叫**兩次**（舊連線關掉、新連線），結果是升版後的完整索引（`check_ok`）、無損壞行、無刪除 | `_setup_again_on_ioerr` 不重做→外洩（紅）；重試沿用舊連線→`_connect` 計數格紅 |
| C-886-3 | **IOERR 持續**（對照）：同一個 hook **每次**都丟 IOERR → `Index(paths)` 丟出**同一個例外物件**（`raised.value is exc`）；**檔案映像不變、`rebuilds == []`、無刪除、stderr 空**（即既有 C-872-9 的 ioerr 參數，**一字不改仍綠**）；另加：hook 被呼叫**恰兩次**（一次重試，不是迴圈）；CLI 層：`cli.main(["search","session","--no-sync"])` 在持續 IOERR 下 **exit 1**、stderr 含 `disk I/O error`、索引檔位元組不變 | 改成迴圈→計數格紅；重試後把 IOERR 吞掉→外洩格紅；持續 IOERR 時刪檔→映像格紅 |
| C-886-4 | **IOERR 從不引發刪除**：(a) 快路徑 IOERR＋持鎖段第二次仍 IOERR→`unlinks` 為空；(b) 先 IOERR 再真的 CORRUPT（`garbage(world.db)` 之後第一次呼叫注入 IOERR）→**一次**刪除、**一行**損壞說明、結果完整（IOERR 只是再看一次的理由，判斷損壞仍只看 CORRUPT／NOTADB）；(c) 損壞→刪除→重建的第二個 `_setup` 丟一次 IOERR→再看一次成功，**刪除仍只有一次**、損壞行仍只有一行 | IOERR 進損壞分支→(a) 紅；重試吃掉真損壞→(b) 紅；(c) 刪兩次→紅 |
| C-886-5 | **其他錯誤不重試**：C-872-9 的其餘參數（busy、locked、readonly、perm、cantopen、full、schema、extended CORRUPT_VTAB、無碼、非 sqlite）在快路徑與持鎖段 hook **只被呼叫一次**、原樣丟出（`_is_ioerr` 只認 `code & 0xFF == 10`） | `_is_ioerr` 過寬（例如把 BUSY 當 IOERR）→計數格紅 |
| C-886-6 | **固定交錯點的「勝者剛換檔」（取代負載）**：快路徑 `_ready` 第一次丟 IOERR；`fcntl.flock` 包裝器在第一次 `LOCK_EX` 之前把**勝者的好索引**（含只有勝者才有的 sentinel，仿 `put_sentinel`）換進來 → `Index(paths)` 看到勝者的索引（`opened == ulids | {sentinel}`、`st_ino` 等於勝者的）、**沒有刪除、沒有重建、沒有損壞行** | 快路徑不走持鎖路徑→看不到 sentinel（紅）；重試前自己刪檔→inode 格紅 |
| C-886-7 | **c11 不改**（§5） | — |

測試檔：`tests/unit/test_index_ioerr_886.py`（新；第一行 `import _guard`）。既有 `test_c9_errors_that_are_not_damage_are_raised_as_they_are` 的 `ioerr` 參數與 `test_c11_*` **不改**。

## 5. c11 本身要不要調整
**不調整，也不弱化。** c11 是「4 個真行程同時開壞索引、都要成功、只有一行損壞說明」的整體性契約，仍是正確的目標；它的偶發失敗是**症狀**。本設計之後：確定性契約（C-886-1～6）釘住**邏輯**；c11 仍可能在極高負載下偶發（§0-4、§2.3），若上線後仍有，處理方式是 J-886-2，而不是放寬 c11（例如降低並行數或加 retry decorator）。

## 6. 風險
- **R-1 遮蓋真的 I/O 故障**：只多一次嘗試，持續錯誤仍 exit 1、訊息原樣；磁碟真的壞時多花一次 `_connect`＋`_setup`。
- **R-2 更多行程進持鎖段**：只在 IOERR 時；鎖本來就是為了這個窗口（沒有新鎖）。
- **R-3 效益未量化**（§2.3）：這是依邏輯與確定性測試的修補，不是量過的修補；J-886-2 保留後路。
- **R-4（未驗）**：持鎖段 IOERR 的真正根因（nobody `strace`）；快路徑那一類的失敗堆疊在原型裡沒再出現，是「樣本很小的觀察」。

## 7. PM 要定的點（可直接由審查者與 PM 定，不再交 PMO）

| # | 問題 | 建議 |
|---|---|---|
| J-886-1 | 範圍：快路徑**加**持鎖段兩個 `_setup` 呼叫點（共用一個方法），還是只改快路徑？ | **三處都改**（§2.1：近一半失敗在持鎖段；只改快路徑會留下它們） |
| J-886-2 | 重試要不要有 sleep／有界迴圈（沿用 `_to_wal` 的 0.02 s、受 `INDEX_BUSY_MS` 約束）？ | **先不要**（沒有證據需要；真的上線後仍偶發再加；這是已有先例的小改動，不是新機制） |
| J-886-3 | c11 保持原樣？ | 是（§5） |
| J-886-4 | 把 D-872-1 的「IOERR 原樣丟出」改寫為「IOERR 再看一次（持鎖段）、第二次仍 IOERR 才丟出；從不刪檔」，寫進 D-886-1 | 是 |

## 8. PR 切分與文件
單一 PR：`store.py`（約 +13 行程式）、`tests/unit/test_index_ioerr_886.py`（約 150 行）。同一個 commit 在 `docs/architecture/decisions.md` 加 D-886-1（修訂 D-872-1 的 IOERR 一項）；`overview.md` 不改（無新模組、介面、依賴方向）。
