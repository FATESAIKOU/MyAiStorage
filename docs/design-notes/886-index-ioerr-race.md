# 886：`Index()` 在多行程同時開啟／重建時偶發 `disk I/O error`——IOERR 改走持鎖路徑再看一次

狀態：設計 v2（作者模式，架構師親寫；依 REPORT-886-rev.md〔Haiku 5.5，結論「要修」〕修 H-1／H-2／M-1／M-2／M-3 與 L-1～L-4；PM 已定 J-886-1～4；非作者審查通過後直接實作，不再交 PMO）。基於 main bd5162a2 的讀碼與 #885 的實驗（`/home/worker/work/MyAiStorage-team/REPORT-885-arch.md`）。**本設計不靠負載、不靠牆鐘**：契約都是確定性測試，hook 固定在方法層（`_connect`／`_to_wal`／`_ready`／`_tx`），不注入 SQL 層。PMO 12-20 指示：任何重現加壓一律 `nice -n 19 taskset -c 0,1` 且帶 timeout；本版**沒有做任何加壓**。

## 0. 結論

1. **改什麼**：`Index.__init__` 對 SQLite 的 **I/O 錯誤（`SQLITE_IOERR` 與其擴充碼）**不再原樣丟出，而是**走持鎖路徑再看一次**：(a) 無鎖快路徑遇 IOERR → 關連線、落到既有持鎖段；(b) 持鎖段的 `_setup` 遇 IOERR → 在**同一把鎖內**關掉連線、用新連線**重做一次 `_setup`**；第二次仍 IOERR 就**原樣丟出**（exit 1，與今天相同）。
2. **IOERR 的重試只有一個負責層（M-2 的判斷，§3.2）**：由 `_setup_again_on_ioerr` **統一負責、一處、一次**；`_to_wal` 既有的重試迴圈**不再吸收 IOERR**（它原本是為「別的寫者握著」的 BUSY／LOCKED 設計的，§2.2）。理由：避免兩套預算疊加（30 s 迴圈＋單次重做＝持續 IOERR 時持鎖約 60 s）、且在**同一條連線**上空轉 30 s 對「檔案被換」類錯誤沒有意義。
3. **不改什麼**：**不**改成一律持鎖；IOERR **仍不是損壞**——不刪檔、不重建、不印「索引檔損壞」；#872 的「只在確認 `CORRUPT`／`NOTADB` 才重建」一字不動；無新環境變數、無新旗標、無新檔案、無新 sleep。
4. **大小**：`store.py` 約 **+14 行程式**（含 docstring／註解約 +28；抽出一個 `_drop_connection` 反而刪掉兩處重複，L-4）、測試約 **190 行**；單一 PR。
5. **誠實的限制**：我**沒有**證據證明這個最小改動能把 c11 的偶發失敗降到 0（§2.4）；它處理的是**可以推論、可以確定性測試**的情形。若上線後 c11 仍在高負載下偶發，下一步是有界重試迴圈（J-886-2），不是現在做。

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
4037-4040      ... hasattr(self,"db") → close → del，落到持鎖段
4044      with open(paths.cache / "index.lock", "a") as lock:
4045          fcntl.flock(lock, fcntl.LOCK_EX)   ← 無期限阻塞（既有，#872 沒改）
4046          existed = path.exists()
4047          try:
4048              bumped = self._setup(path)
4049          except sqlite3.DatabaseError as e:
4054              if not (existed and _is_corrupt(e)):
4055                  raise                       ← IOERR 在這裡原樣丟出（持鎖段）
4056-4058          hasattr(self,"db") → close → del
4059              path.unlink() ...               ← 只有確認損壞才刪（#872）
4061              bumped = self._setup(path)      ← 刪了之後的唯一一次重試
```
`_is_corrupt`（`store.py:4016-4019`）只認 `SQLITE_CORRUPT`、`SQLITE_NOTADB`；其餘（含 IOERR）註解寫「about the situation, not the file, so nothing is deleted (#872)」。

`_to_wal`（`store.py:4100-4121`）：`while True` 迴圈，`PRAGMA journal_mode = WAL` 丟 **`sqlite3.OperationalError`（任何一種）**時，**期限（`INDEX_BUSY_MS`＝30 s，`:4009`）未到就 `sleep(0.02)` 再試**，到了才 `raise`。docstring 寫的目的：「a writer holding the write lock (an older agora mid-write) makes the switch fail at once, so that case is retried here」。

## 2. 證據、以及 IOERR 在這些路徑上實際怎麼走

### 2.1 失敗現場（#885 的失敗堆疊歸類；**證據目錄未留存，見 §2.3**）
c11（4 個子行程同時開一個壞掉的索引）在 12 個並行加壓時偶發子行程 exit 1，簽名都是 `sqlite3.OperationalError: disk I/O error`。9 份失敗 log 的 store.py 堆疊（原樣，取自當時的終端輸出，行號是 #885 worktree〔同 bd5162a2〕的行號）：

```
managed-w2-k6  : __init__:4048 _setup:4079 _ready:4125        (兩份堆疊)
managed-w3-k11 : __init__:4031 _connect:4098
managed-w3-k3  : __init__:4048 _setup:4079 _ready:4125
managed-w3-k4  : __init__:4031 _connect:4098
managed-w3-k5  : __init__:4031 _connect:4098
managed-w4-k11 : __init__:4031 _connect:4098
managed-w4-k12 : __init__:4048 _setup:4078 _to_wal:4115 ; __init__:4048 _setup:4079 _ready:4125（多份堆疊）
managed-w4-k9  : __init__:4031 _connect:4098
sys(3.45.1)-w2-k7: __init__:4048 _setup:4079 _ready:4125
```
歸類：**無鎖快路徑 `_connect`（`PRAGMA synchronous`）5 份**；**持鎖段 `_setup→_ready`（`PRAGMA user_version`）4 份**；**持鎖段 `_setup→_to_wal` 1 份**（與 `_ready` 同一份 log）。兩個 SQLite 版本（3.45.1、3.53.1）都有同樣簽名，相同人造負載下機率相同（#885）。**所以快路徑與持鎖段都要處理**，只改快路徑會留下近一半的失敗點。

### 2.2 `_to_wal` 的迴圈**確實吸收 IOERR**（H-2 核對；審查者的指正成立）
- IOERR 在 CPython 的 `sqlite3` 是 **`sqlite3.OperationalError`**（repo 的 C-872-9 測試也這樣編碼：`pytest.param(sqlite3.OperationalError, 10, "SQLITE_IOERR", "disk I/O error", id="ioerr")`，`tests/unit/test_index_autorebuild_872.py:514`）。`_to_wal` 的 `except sqlite3.OperationalError:` 因此**把任何 IOERR 當成可重試**：期限未到就 `sleep(0.02)` 再試，直到 30 s 才 `raise`（`:4114-4120`）。v1 把 `_to_wal:4115` 歸為「持鎖段、立即失敗」是**錯的**：那個行號是**期限到了才**會執行的 `raise`。
- 後果：持續 IOERR 在 `_to_wal` 時，一次 `_setup` 就在持鎖狀態下耗約 30 s（約上千次嘗試，**同一條連線**）；v1 再加「重做一次」會使持鎖時間約 **60 s**，而 `flock` 的其他等待者**沒有上限**（`:4045`，既有）。這個迴圈對 IOERR **不是設計意圖**（目的見 §1），也對「檔案被換」這類錯誤沒有幫助：連線沒換，重試 1000 次都是同一個過期的檔案描述。

### 2.3 為什麼「換到持鎖路徑／換新連線再看一次」合理（推論，未用 strace／gdb 證實）
- WAL 的 `-wal`／`-shm` 是跨行程共享狀態；持鎖的勝者重建時會 `unlink` 損壞的 `index.sqlite` 並清殘留的 `-wal`／`-shm`（`store.py:4059`、`4071-4075`）。無鎖快路徑的行程在這個窗口內開著連線，可能得到 `SQLITE_IOERR`（含 `SHMOPEN`／`SHORT_READ` 等擴充碼）——它描述**那一刻的狀態**，不是檔案內容壞了。
- 持鎖之後，勝者已經做完（鎖由它釋放），再看一次看到的是穩定的檔案——這正是 `index.lock` 的目的（`store.py:4041-4043` 註解）。
- 持鎖段的 IOERR 可能來自**手上那條連線是在檔案被換之前開的**；關掉它、開新連線再做一次 `_setup`，是對「連線過期」的標準處理。

**證據目錄（M-3）**：#885 的證據目錄 `/home/worker/work/MyAiStorage-team/m885/` **已不存在**（2026-12-20 我寫 §2.1 時還在；審查時已被清除），**原檔未留存**。§2.1 的分類來源是：(1) `REPORT-885-arch.md` §二；(2) 我當時對 9 份 log 做堆疊歸類的終端輸出（上列「原樣」就是那份輸出的逐行轉錄）。**未驗**：此刻無法讓審查者重新核對那 9 份原檔；#886 的原型測量檔（`/home/worker/work/MyAiStorage-team/m886/`）仍在，但原型是 v1 之前的做法，**不是本版設計的驗證**。

### 2.4 我量到了什麼、沒量到什麼（不誇大）
用原型（副本，已還原）在 12 並行＋人造 CPU 負載下重跑 c11：快路徑那一類失敗（`__init__:4031`）在原型的失敗堆疊裡**沒有再出現**（基準 5/9 份 log 是這一類）；但整體失敗率**沒有可靠的下降證據**（基準 2/36＋2/36；原型各批 1/36、1/48、4/36、0/36、0/36——樣本小、機器上有他人負載，批間變異大於差異）；持鎖段重試後成功的事件數也沒有。PMO 指示**不要再用負載重現**，本設計**只靠確定性測試**，不宣稱量過成效。

## 3. 設計

### 3.1 精確改動（行數估計）

| 位置 | 改動 | 行 |
|---|---|---|
| `store.py`（`_is_corrupt` 旁） | 新 `_is_ioerr(e) -> bool`：`code = getattr(e, "sqlite_errorcode", None)`；`return code is not None and code & 0xFF == sqlite3.SQLITE_IOERR`（含擴充碼；`None`、非 IOERR 一律 False） | +6（含 docstring） |
| `Index`（`_setup` 旁） | 新 `_drop_connection(self)`：`if hasattr(self, "db"): self.db.close(); del self.db`；**取代**快路徑（`:4037-4040`）、持鎖刪除分支（`:4056-4058`）兩處既有的同三行（L-4） | +4／−6 |
| `Index.__init__` 快路徑（`:4035`） | `if not (_is_corrupt(e) or _is_ioerr(e)): raise`；改呼叫 `self._drop_connection()`；註解一句：I/O 錯誤也只是去持鎖段再看一次 | +2 |
| `Index.__init__` 持鎖段（`:4048`、`:4061` 兩處 `self._setup(path)`） | 都改呼叫新方法 `self._setup_again_on_ioerr(path)` | 0（換名） |
| 新方法 `Index._setup_again_on_ioerr(self, path)` | `try: return self._setup(path)`；`except sqlite3.DatabaseError as e:` 非 IOERR → `raise`；IOERR → `self._drop_connection()`，`return self._setup(path)`（**第二次的任何錯誤原樣丟出**） | +9（含 docstring） |
| `Index._to_wal`（`:4114`） | `except sqlite3.OperationalError as e:` 加條件：`if _is_ioerr(e) or time.monotonic() >= deadline: raise`（**IOERR 不再被迴圈吸收**，交給 `_setup_again_on_ioerr`；BUSY／LOCKED 等照舊重試）；docstring 補一句 | +2 |
| 合計 | | **約 +14 行程式、含註解約 +28** |

重點語意：
- **IOERR 不進損壞分支**：`__init__` 持鎖段 `except sqlite3.DatabaseError as e: if not (existed and _is_corrupt(e)): raise` 原樣保留；第二次 IOERR 仍由它判為「不是損壞」並丟出——**不刪、不重建**。
- 第一次 IOERR、重試時才暴露**真的損壞**（CORRUPT／NOTADB）→ 例外進既有 `except`，走 #872 的刪除重建（一次刪、一行說明）。**IOERR 只是「再看一次」的理由，判斷損壞仍只看 CORRUPT／NOTADB。**
- #872 的「刪除之後只重試一次」（`:4061`）：刪除後的 `_setup` 若遇 IOERR 也用同一個方法再看一次；若遇 CORRUPT／NOTADB（新檔又壞）仍原樣丟出，與 C-872-14 一致。
- **重做時 stale `-wal`／`-shm`（L-3）**：`_setup` 開頭「`if not path.exists()` 才刪 `-wal`／`-shm`」（`:4071-4075`）；第一次 `_setup` 在建檔前就丟 IOERR 時，重做會**再執行一次**這段刪除。它在鎖內、只刪「db 檔不存在時」殘留的檔，與第一次的語意相同，沒有安全問題（推論）；C-886-2 另加一條斷言釘住「重做不會刪掉存在的 db 的 `-wal`／`-shm`」。

### 3.2 IOERR 重試由哪一層負責（M-2 的判斷）
三個選項：

| | 選項 A：統一在 `_setup` 層（**採用**） | 選項 B：保留 `_to_wal` 迴圈吸收 IOERR，另在 `_setup` 層對其他步驟單次重做 | 選項 C：只靠 `_to_wal` 迴圈＋`_ready`／DDL 單次重做（不做 `_setup` 層統一） |
|---|---|---|---|
| IOERR 的處理 | **一處、一次**（`_setup_again_on_ioerr`）；`_to_wal` 不吸收 IOERR | `_to_wal` 步驟：30 s 迴圈；其他步驟：單次 | 同 B，但快路徑也要各自處理 |
| 持續 IOERR 的持鎖時間 | **兩次嘗試，各自立即浮出 IOERR，合計毫秒級**（fake 為 0 s；真實為兩次 `_connect`＋失敗語句） | `_to_wal` 步驟：30 s ＋（若再做統一重做）再 30 s＝約 **60 s** | 同 B |
| 一致性 | IOERR 的行為與在哪個步驟發生**無關** | 同一種錯誤在不同步驟有兩套預算（30 s vs 單次） | 同 B |
| 對既有行為的改動 | `_to_wal` 迴圈對 IOERR 的吸收被拿掉（+2 行）；BUSY／LOCKED 照舊 | 無 | 無 |
| 契約可測性 | 呼叫次數是**常數**（不靠牆鐘） | `_to_wal` hook 的次數依牆鐘變化（約上千次） | 同 B |

**理由**：(1) 迴圈對 IOERR 本來就是「碰巧」吸收的（`OperationalError` 太寬），不是設計意圖；(2) 同一條連線上重試對「檔案被換／連線過期」無用，**換新連線**才有用——這只有 `_setup` 層做得到；(3) 持續 IOERR 時，兩套預算疊加會讓 `index.lock` 的持有者耗約 60 s，而 `flock` 等待者無上限，這會把「偶發失敗」放大成「所有人卡一分鐘」；(4) 契約要求**不靠牆鐘**。**取捨**：拿掉迴圈對 IOERR 的吸收＝一個既有行為的改變（沒有已知依賴：C-872 的 busy 測試用的是 BUSY 碼 5，不是 IOERR）。若 PM 偏好零行為改變，退而選 B（持續 IOERR 時持鎖約 60 s，並在 R-1 寫明）＝J-886-5。

**最壞持鎖時間的數字（H-2 要求）**：
- **持續 IOERR（本設計）**：第一次 `_setup`：IOERR 在失敗的那條語句**立即**浮出（IOERR 不經 busy 等待）→ 關連線 → 第二次 `_setup` 同樣立即浮出 → 原樣丟出。持鎖時間＝**兩次 `_connect`＋失敗語句**（毫秒級；測試以 fake 計次）。
- **持續 IOERR（v1，保留 `_to_wal` 迴圈）**：`_to_wal` 步驟約 **30 s**（上限 `INDEX_BUSY_MS`）＋重做再約 30 s＝**約 60 s**（審查者在副本實測：`INDEX_BUSY_MS` 縮成 300 ms 時 16 次嘗試、0.31 s，換算真實 30 s 約上千次）。
- **非 IOERR 的既有上限不變**：每條連線 `busy_timeout = INDEX_BUSY_MS`（30 s，`_connect`／`_to_wal` 末尾設定），`_to_wal` 整個迴圈 ≤ `INDEX_BUSY_MS`。本改動最多把「嘗試」從 1 次變 2 次，所以**最壞上限最多加倍**，且只發生在「第一次嘗試先經過 BUSY 等待、之後才 IOERR」這種罕見組合。
- `flock` 等待者的等待**沒有上限**（既有，#872 以前就如此）；本改動**不新增**任何持鎖時間的上限依賴，只是在持續 IOERR 時**縮短**持鎖時間（選項 A 相對 v1）。

### 3.3 等待、鎖、deadline
- **不新增任何等待**：快路徑→持鎖段那一步用的是既有的 `fcntl.flock(lock, LOCK_EX)`；鎖的持有者正是正在重建／換檔的行程，等它放鎖＝等窗口關閉，這個等待本身就是退讓；**不另加 `sleep`**。
- 持鎖段的「重做一次」**沒有 sleep**。若 PM 想要有界重試迴圈＝J-886-2，不在本設計。
- **與 #744 deadline 無關**：`Index()` 是本機操作，不在任何 Drive 期限內；本改動不引入遠端呼叫。
- **與 #872 的 lock**：同一把 `index.lock`、同一段 `with open(...)`；重試發生在**持鎖期間**，不放鎖再搶（沒有新的鎖順序、沒有死結面：重做前舊連線已關閉，不會握著 SQLite 寫鎖去等 flock——推論，審查者亦同）。

### 3.4 不採用的做法
- **一律持鎖**：每次開索引都序列化，常見讀路徑變慢；PMO 明確不要。
- **把 IOERR 當損壞（刪檔重建）**：IOERR 也可能是真的磁碟／權限問題，誤刪可用索引——違反 #872 的資料安全原則。
- **加 sleep／有界重試迴圈**：沒有證據需要（§2.4），列為 J-886-2。
- **只改快路徑**：§2.1 顯示近一半失敗在持鎖段。

## 4. 契約（C-886-n）：全部確定性，hook 固定在**方法層**

共同做法：沿用 `tests/unit/test_index_autorebuild_872.py` 的夾具（`world`、`unlinks`、`rebuilds`、`fake_error`、`image`、`opened`、`check_ok`、`make_v1`、`garbage`）。**用 `monkeypatch.setattr(store.Index, "<方法>", wrapper)`，wrapper 在「第 N 次呼叫」丟 `fake_error(sqlite3.OperationalError, <code>, "SQLITE_IOERR…", "disk I/O error")`，其餘走真的實作；不在 SQL 層注入**（H-2 (c)：SQL 層注入的呼叫次數會依牆鐘變）。沒有執行緒競賽、沒有牆鐘、沒有外部負載；`fcntl.flock` 以包裝器計數或放在固定交錯點（仿 `test_c11_a_winner_that_finished_while_we_waited_is_not_deleted`，`:682`）。IOERR 碼用 `10`（plain）與擴充碼（266 READ、522 SHORT_READ、4618 SHMOPEN）參數化。

| # | 契約（輸入 → 輸出） | 轉紅點 |
|---|---|---|
| C-886-1 | **快路徑 IOERR 一次、健康索引**（`_ready` 第 1 次、或 `_connect` 第 1 次丟 IOERR，其餘走真實作）→ `Index(paths)` **成功**；`fcntl.flock(…, LOCK_EX)` 在第一次失敗**之後**被呼叫**恰一次**；`rebuilds == []`、`unlinks` 無 `index.sqlite` 刪除、stderr 無「索引檔損壞」、`opened(paths) == world.ulids`、檔案映像不變 | 快路徑仍 `raise`→外洩；沒走持鎖路徑→flock 計數格紅；把 IOERR 當損壞→出現刪除或損壞行 |
| C-886-2a | **持鎖段 `_ready` 只丟一次**（`make_v1(world.db)` 讓流程進持鎖段；`_ready` 的**第 2 次**呼叫〔持鎖段第一次嘗試〕丟 IOERR，其餘真實）→ **成功**；`_connect` 在持鎖段被呼叫**兩次**（舊連線關、新連線）；結果是升版後完整索引（`check_ok`）、無損壞行、無刪除 | `_setup_again_on_ioerr` 不重做→外洩；重做沿用舊連線→`_connect` 計數格紅 |
| C-886-2b | **持鎖段 DDL（`_tx`）只丟一次**（v1 索引；`_tx` 第 1 次呼叫丟 IOERR）→ **成功**、同 2a 的斷言 | 同上 |
| C-886-2c | **持鎖段 `_to_wal` 只丟一次**（v1 索引；`_to_wal` 第 1 次呼叫丟 IOERR）→ **成功**，`_to_wal` 被呼叫**恰兩次**（**不是迴圈**）；`_connect` 兩次；無損壞行、無刪除；**重做不刪存在的 db 的 `-wal`／`-shm`**（L-3：`image` 中 `-wal`／`-shm` 在重做前後不被刪除；只有 db 不存在時才清 stale） | `_to_wal` 迴圈仍吸收 IOERR→呼叫次數格紅（不是 2）；重做亂刪 `-wal`／`-shm`→映像格紅 |
| C-886-2d | **「第二次仍失敗即原樣丟出」對照**（每個 hook 各一格：`_ready`、`_tx`、`_to_wal`、`_connect`）：hook 在**持鎖段連續兩次**丟 IOERR → `Index(paths)` 丟出**第二次的那個例外物件**；**檔案映像不變、`rebuilds == []`、無刪除、stderr 空**；hook 持鎖段呼叫次數＝**2**（無第三次） | 重試變迴圈→次數格紅；吞掉第二次→外洩格紅；第二次 IOERR 時刪檔→映像格紅 |
| C-886-3 | **IOERR 持續**（hook **每次**都丟）：(a) **`_ready` hook**：快路徑 1 次＋持鎖段 2 次（第一次嘗試、重做）＝**共 3 次**；丟出**同一個例外物件**（`raised.value is exc`）；映像不變、`rebuilds == []`、無刪除、stderr 空（即既有 C-872-9 的 `ioerr`＋`ready` 參數，**一字不改仍綠**）；(b) **`_to_wal`／`_tx` hook**：持鎖段**共 2 次**（C-872-9 的 `to_wal`／`ddl` 參數同樣不改仍綠）；(c) CLI：`cli.main(["search","session","--no-sync"])` 在持續 IOERR 下 **exit 1**、stderr 含 `disk I/O error`、索引檔位元組不變 | 迴圈→次數格紅；重試後吞掉 IOERR→外洩格紅；持續 IOERR 時刪檔→映像格紅；次數寫錯→格紅（M-1） |
| C-886-4 | **IOERR 從不引發刪除**：(a) 快路徑 IOERR＋持鎖段兩次 IOERR→`unlinks` 為空；(b) 先 IOERR 再真的 CORRUPT（`garbage(world.db)` 之後第一次嘗試注入 IOERR，重做時暴露 NOTADB）→**一次**刪除、**一行**損壞說明、結果完整；(c) 損壞→刪除→重建的第二個 `_setup` 丟一次 IOERR→再看一次成功，**刪除仍只有一次**、損壞行仍只有一行 | IOERR 進損壞分支→(a) 紅；重試吃掉真損壞→(b) 紅；(c) 刪兩次→紅 |
| C-886-5 | **其他錯誤不重試**：C-872-9 的其餘參數（busy、locked、readonly、perm、cantopen、full、schema-error、schema-changed、extended CORRUPT_VTAB、無碼、非 sqlite）在快路徑與持鎖段 hook **只被呼叫一次**、原樣丟出；**`_to_wal` 的迴圈對 BUSY 仍重試**（對照：`_to_wal` hook 丟 BUSY 兩次再成功→成功，呼叫 3 次）——釘住 `_to_wal` 的改動只拿掉 IOERR | `_is_ioerr` 過寬（把 BUSY 算進去）→計數格紅；`_to_wal` 的 BUSY 重試被一併拿掉→對照格紅 |
| C-886-6 | **固定交錯點的「勝者剛換檔」（取代負載）**：快路徑 `_ready` 第 1 次丟 IOERR；`fcntl.flock` 包裝器在第一次 `LOCK_EX` 之前把**勝者的好索引**（含只有勝者才有的 sentinel，仿 `put_sentinel`）換進來 → `Index(paths)` 看到勝者的索引（`opened == ulids | {sentinel}`、`st_ino` 等於勝者的）、**沒有刪除、沒有重建、沒有損壞行** | 快路徑不走持鎖路徑→看不到 sentinel；重試前自己刪檔→inode 格紅 |
| C-886-7 | **c11 不改**（§5） | — |

測試檔：`tests/unit/test_index_ioerr_886.py`（新；第一行 `import _guard`）。既有 `test_c9_errors_that_are_not_damage_are_raised_as_they_are` 的全部參數與 `test_c11_*` **不改**。

## 5. c11 本身要不要調整
**不調整，也不弱化。** c11 是「4 個真行程同時開壞索引、都要成功、只有一行損壞說明」的整體性契約，仍是正確的目標；它的偶發失敗是**症狀**。本設計之後：確定性契約（C-886-1～6）釘住**邏輯**；c11 仍可能在極高負載下偶發（§0-5、§2.4），若上線後仍有，處理方式是 J-886-2，而不是放寬 c11（降低並行數或加 retry decorator）。

## 6. 風險
- **R-1 持續 IOERR 的持鎖時間**：本設計（選項 A）在持續 IOERR 時兩次嘗試都立即浮出，持鎖時間毫秒級（§3.2）；若採選項 B（保留 `_to_wal` 迴圈吸收 IOERR），`_to_wal` 步驟約 30 s、加重做約 60 s，且 `flock` 等待者無上限（既有）。**這是選項 A 相對 B 的主要理由。**
- **R-2 遮蓋真的 I/O 故障**：只多一次嘗試，持續錯誤仍 exit 1、訊息原樣；磁碟真的壞時多花一次 `_connect`＋`_setup`（毫秒級）。
- **R-3 更多行程進持鎖段**：只在 IOERR 時；鎖本來就為了這個窗口（沒有新鎖）。
- **R-4 效益未量化**（§2.4）：這是依邏輯與確定性測試的修補，不是量過的修補；J-886-2 保留後路。
- **R-5 `_to_wal` 行為改動**：IOERR 不再被迴圈吸收；沒有已知依賴（C-872 busy 測試用 BUSY 碼）；C-886-5 的 BUSY 對照釘住迴圈對 BUSY 仍重試。
- **R-6（未驗）**：持鎖段 IOERR 的真正根因（無 `strace`）；快路徑那類失敗在原型沒再出現，是「樣本很小的觀察」。

## 7. PM 要定的點

| # | 問題 | 狀態／建議 |
|---|---|---|
| J-886-1 | 範圍：快路徑加持鎖段兩個 `_setup` 呼叫點（共用一個方法） | **已定：三處都改** |
| J-886-2 | 重試要不要有 sleep／有界迴圈 | **已定：先不加** |
| J-886-3 | c11 與 C-872-9 保持原樣 | **已定：不動** |
| J-886-4 | D-886-1 修訂 D-872-1；D-872-1 文字改指向 D-886-1（L-1） | **已定；本版已改 `decisions.md`** |
| J-886-5 | **（新，M-2）IOERR 重試統一在 `_setup` 層、`_to_wal` 迴圈不再吸收 IOERR**（選項 A，+2 行、改既有迴圈對 IOERR 的行為）？或選項 B（零行為改變，但持續 IOERR 持鎖約 60 s）？ | **A**（§3.2）；PM 若要零行為改變則選 B，R-1 與 C-886-2c／2d／3(b) 的次數要跟著改 |

## 8. PR 切分與文件
單一 PR：`store.py`（約 +14 行程式）、`tests/unit/test_index_ioerr_886.py`（約 190 行）。同一個 commit 在 `docs/architecture/decisions.md`：新增 D-886-1，並把 D-872-1 的 IOERR 一項**改為指向 D-886-1**；`overview.md` 不改（無新模組、介面、依賴方向）。

## 9. 審查處理表（REPORT-886-rev.md，Haiku 5.5，對 c749e5f6）

| 項 | 核對 | 處理 |
|---|---|---|
| H-1 C-886-2 照字面會紅（一次重做最多吸收一個 IOERR） | **成立**（v1 C-886-2 要求 `_to_wal`、`_ready`、DDL 各一次；一次 `_setup` 重做吸收不了兩個） | C-886-2 拆成 **2a（`_ready` 一次）、2b（DDL 一次）、2c（`_to_wal` 一次）**，各只注入一次；新增 **2d「第二次仍失敗即原樣丟出」對照**（四個 hook 各一格）；hook 都在方法層（§4 共同做法） |
| H-2 `_to_wal` 迴圈吸收 IOERR，最壞持鎖時間被低估；SQL 層注入依賴牆鐘 | **成立**（`store.py:4114-4120` 的 `except sqlite3.OperationalError` 吸收 IOERR 直到 `INDEX_BUSY_MS`；C-872 測試把 IOERR 編成 `OperationalError`，`:514`） | §2.2 改寫（v1 的「`_to_wal:4115` 立即失敗」撤回）；§3.2 寫出最壞持鎖時間數字與選項 A／B／C 比較；§6 R-1 改寫；`_to_wal` 迴圈拿掉對 IOERR 的吸收（+2 行，J-886-5）；契約 hook 固定在方法層、次數為常數 |
| M-1 C-886-3 呼叫次數寫錯 | **成立**（`_ready` 持續失敗＝快路徑 1＋持鎖段 2＝**3**，審查者探針 P2 亦同） | C-886-3 (a) 寫 **3 次**（快路徑 1＋持鎖 2），(b) `_to_wal`／`_tx` 寫 **2 次**（只在持鎖段） |
| M-2 IOERR 重試由哪一層負責（兩層並存） | **成立，交架構師** | §3.2 **判斷：統一在 `_setup` 層（選項 A）**，`_to_wal` 迴圈不再吸收 IOERR；理由與取捨寫明；備選 B 列為 J-886-5 |
| M-3 `m885/` 證據目錄不存在 | **成立**（`ls` 確認已清除；原檔未留存） | §2.3 註明「證據目錄已不存在、原檔未留存」，並寫明 §2.1 分類來源＝`REPORT-885-arch.md` §二＋當時終端輸出；§2.1 把 9 份堆疊**逐行轉錄**進設計；標「無法讓審查者重核原檔」為未驗 |
| L-1 D-872-1 文字與 D-886-1 衝突 | **成立**（`decisions.md:150`） | `decisions.md`：D-872-1 的「IOERR 一律原樣丟出」改為「IOERR 見 D-886-1（持鎖段再看一次，仍錯才原樣丟出；從不刪檔）」；D-886-1 寫「取代 D-872-1 的 IOERR 一項」 |
| L-2 契約缺口（`_to_wal` 迴圈對 IOERR 的行為；重做次數上限） | **成立** | C-886-2c（`_to_wal` 方法層 IOERR 一次→成功、恰兩次呼叫）、C-886-2d（連續兩次失敗→次數＝2 的上限斷言）、C-886-5（`_to_wal` 對 BUSY 仍重試的對照） |
| L-3 重做時 stale `-wal`／`-shm` 刪除沒有契約 | **成立**（推論無安全問題） | §3.1 加一句說明；C-886-2c 加斷言：重做不刪存在的 db 的 `-wal`／`-shm` |
| L-4 連線收尾重複三處 | **採** | 抽出 `_drop_connection`，取代快路徑與刪除分支兩處既有重複，新方法也用它（行數估計已含：+4／−6） |
| 審查者實跑：副本套用 v1 最小改動 → #872 全部 66 passed | 採為正向證據 | 本版多了 `_to_wal` 的 +2 行；**未重跑**（設計階段）；實作 PR 必須重跑 #872 全檔並確認 C-872-9 的 `ioerr`＋`to_wal`／`ddl`／`ready` 參數仍綠 |
| 審查者未驗：真實 IOERR、3.45.1 以外版本、baseline #872、M-a～M-f 實跑 | — | 同列為未驗；實作審查要求實跑改壞轉紅（M-a～M-f 與本版 `_to_wal` 條件被拿掉→C-886-5 BUSY 對照紅） |
