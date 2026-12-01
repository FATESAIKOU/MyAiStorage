# #634：rclone 的輸出不是可解碼的文字時，`Drive._run` 丟 `StoreError`（設計 v3）

- 單：#634（d，架構師必經）。設計由架構師寫（**作者模式**）：架構師不審自己的設計，要由另一位模型照第 7 節的架構清單審過才算核准。
- 依據的程式現況：main **`249bfad`**（#633 的實作已合）。**行號以這個 commit 為準**；引用的程式原樣照抄，省略處用 `…`。
- 版本：**v3**（2026-12-01）。狀態：設計提案，等非作者**限縮確認**（只驗已修＋diff；RULINGS-634 的 J-634-5）。
- 寫法：讀碼（`grep src/agora`，`_run` 的 15 個呼叫點與 `StoreError` 的接手處全部列出）＋**副本原型**（`/tmp/opencode/rev634-v2`；第 3.1 節的 `_run` 與 1.2 第 2 點的刪除都套進副本，13 個探針 passed；既有測試的結果見 6.3）。沒有連真的 Drive，沒有 macOS，沒有跑完整 `tests/unit`（第 11 節）。**v3 只改文字**（J-634-5 的七條），沒有重跑原型；6.3 的結果是 v2 的程式形狀，v3 沒有動任何程式段落。
- 結論先講：
  1. **轉**。邊界在 `Drive._run`（`store.py:597`）：它是唯一的 rclone 轉接層，已經把逾時、叫不起 rclone、rc≠0 轉成 `StoreError`；「輸出解不出文字」是同一類。→ `StoreError`（`returncode=None`、固定訊息、不含輸出）。這是 #607 撤掉的 C-3（J-10）接回來，並補完當時缺的呼叫端表（v2 補了 M-1 漏的三處：16 個接手處）。
  2. **兩個流嚴格度不同（J-634-4）**：**stdout 一律嚴格**（不可解碼＝`StoreError(None)`，rc 是 0 或不是 0 都一樣）；**rc=0 時 stderr 不嚴格**（不讀它，所以成功的讀取與 copy 不會因為 stderr 一行壞字被當失敗）；**rc≠0 時 stderr 也要嚴格**（解不開＝`StoreError(None)`，不是 `gone`）。理由：stdout 是「答案」的通道，stderr 是「原因」的通道；rc 只說「rclone 不是回 0」，沒說原因，把讀不懂的回應當成「不在」是對讀不懂的答案下不可逆的結論（V6）。
  3. **這個非對稱規則需要 bytes 模式**：`subprocess.run(..., capture_output=True)` 不帶 `text`，兩個流各自 `decode("utf-8")`。`text=True` 只有一組 `encoding`／`errors`，兩個流只能同一個嚴格度，做不到 J-634-4 的規則。v1 排除 bytes 模式的三個理由，在 J-634-4 把「先解碼 stdout、再看 rc、rc≠0 才嚴格解碼 stderr」定下來之後都不再成立（3.2 逐條重評）。順序也因此固定：**先解碼 stdout，再看 rc，rc≠0 才解碼 stderr**。
  4. **解碼明示 UTF-8**（`.decode("utf-8")`）：不依行程的 locale（#607 第五輪審查的低-4 已指出 `text=True` 不寫 `encoding` 時用 locale、測試不能靠 `LC_ALL` 固定）；rclone 的 `lsjson` 是 UTF-8 JSON，`tui.py:2281`／`tui_sync.py:84` 已有同樣寫法。
  5. **不採** `text=True, encoding="utf-8"`（v1 的做法：兩個流同一個嚴格度，做不到第 2 點）、**不採** `errors="replace"`（垃圾會變文字：`lsjson` 從「讀不懂」變成「JSON 壞掉」，rc=3＋壞 stderr 會變成 gone——就是 C-3 縫）、**不採** 每個呼叫端自己接（下一個又漏）。
  6. **死碼**：`seen_current` 的 `except (ValueError, TypeError, KeyError, AttributeError)` 在 #634 之後是死碼（`known_root()` 回非 `None` 時 bootstrap 不會走（`:1813-1814`）；`_directed_look`／`list_one`／`_run` 的解碼都已是 `StoreError`）→ **刪**（#607 J-11 明寫刪死碼留給這張單），docstring（`:1783-1786`）同步。`cli._lost_in_cloud` 與 `cache._fresh_drive` 的 `except ValueError` **保留**（它們還接 `folder_id()` bootstrap 的 JSON 讀不懂與根目錄列表的 JSON 讀不懂，#607 C-5／J-6）；`cli._lost_in_cloud` 的 docstring／註解要拿掉「非 UTF-8 輸出」這個來源；`cache._fresh_drive` 那一段沒有這樣的註解（只剩程式），`cache.py` 本單不動（第 9 節）。
  7. **所有呼叫端都不改程式**：轉成 `StoreError` 之後，每一個 `_run` 呼叫點後面的既有 `except StoreError` 分支都正好是「沒有定論」的語意（#607／#633 已定）；15 個呼叫點與它們背後的 16 個接手處在第 2 節各有結論。
  8. **主 spec 不必改**：`local-first-writes:65` 已寫「退出碼 0 但輸出讀不懂…MUST 當成不確定」與「listing 的退出碼是 0 但輸出讀不懂…整批不做刪除判定」，rc≠0 本來就是「不確定」；解碼失敗兩者都涵蓋（J-634-1 已裁：主 spec 不改，10.2）。
  9. **一個實作 PR**：`store.py`（`_run`、`seen_current`、三處 docstring）、`cli.py`（只有 docstring／註解）、新測試檔、三處既有測試換接縫（第 9 節）。

## 0. v2 改了什麼（相對 v1；給限縮確認用）

| 來源 | 處置 | 在哪裡 |
|---|---|---|
| **J-634-4（M-2）** | 改成 J-634-4 的非對稱規則：stdout 一律嚴格、rc=0 的 stderr 不讀、rc≠0 的 stderr 嚴格。做法是 **bytes 模式**（3.2 重寫取捨，v1 排除 bytes 的理由逐條重評）。新增 **C-18**、改寫 **C-1／C-3**、翻轉 **T-2**、新增 **T-16／T-17／T-12b**；**R-2 重寫**成「可重現的壞位元組會不會永久停滯」的分析（分成 rc=0 的 stderr／rc=0 的 stdout／rc≠0 三種）；新增 **R-7**（bytes 模式帶來的兩個可觀察差異；v3 補到三個，見 0.1） | 1.2、2.4、3.1、3.2、3.4、5（C-1～C-3、C-18）、6.1（T-2、T-9、T-12b、T-16、T-17）、7、8（R-2、R-7）、9、10、11 |
| **M-1（呼叫端表漏列）** | §2.2 第 8 列點名 `ensure_raw_file` 的呼叫端；§2.3 新增 **(O)**（`store.py:1586` `mirror_one` → pull 的 per-id「拉不到」）與 **(P)**（`store.py:3807` `fetch_raw` → `ensure_raw_file` 的六個呼叫端，含 `cli.py:730` 的 fail-open）；**(N)** 補 `_push_session_md_only`（`store.py:1493`）的傳後驗證。接手處由 14 個變 **16 個**（A～P） | 2.2、2.3、4、5（C-12）、7、9、10 |
| **M-3（J-634-3）** | `tui.py:754-755` 的 `rclone config create` 明列進 R-4 與 2.5：不經 `_run`、不是 Drive 轉接層、解碼失敗會穿出 TUI 授權的 `for` 迴圈；**不納入本單、不開單**（互動授權流程，失敗後使用者重試即可；J-634-3 未見資料風險） | 2.5、7、8（R-4） |
| **L-1** | §6.2 第 2、3 條明列 `tests/unit/test_continue_directed_look.py:7` 的 `from test_list_one_607 import NON_UTF8, UNREADABLE` 要同時改（否則整個檔案 ImportError） | 6.2 |
| **L-2** | `overview.md` 的 #634 節改成設計提案的語氣（「設計上…」），#607 那條的「`seen_current` 的 `except` 已刪」改成「設計上刪除、未實作」；`decisions.md` 的 D-53 改 v2，D-48／D-52 的交叉註記同步（D-52 的「現在也是」改成「D-53 的設計」） | `docs/architecture/overview.md`、`docs/architecture/decisions.md` |
| **L-3** | `seen_current` 的 docstring（`store.py:1783-1786`）明列進改動清單（1.2 第 2 點、C-7、第 9 節） | 1.2、5、9 |
| **L-4** | T-9 的 fake 規格寫進 6.1：包裝腳本用 argv 子字串分派（`purge` 回壞位元組、`lsjson` 照常給 fake 的答案），新檔自帶寫 bytes 的 helper | 6.1、6.2 |

**沒有改的**（v1 已成立，限縮確認不必重審）：§2.1 的 `_run` 原樣引用與行號、§2.2 的 15 個呼叫點、§2.3 的 (A)～(M) 與 (N) 的 `_push_chunked` 部分、§3.3 的死碼判斷、§5 的 C-4～C-17（C-12 只加 `_push_session_md_only` 與 (c)）、§6.1 的 T-1／T-3～T-8／T-10／T-11／T-13～T-15、§8 的 R-1／R-3／R-5／R-6（R-4 只加 `tui.py:754-755`）。

### 0.1 v3 改了什麼（相對 v2；依 RULINGS-634 的 J-634-5，只有文字）

| 編號 | 處置 | 在哪裡 |
|---|---|---|
| **N-1** | 拿掉「`cache._fresh_drive` 的註解要拿掉『非 UTF-8 的輸出』」這一句：`cache.py` 那一段沒有這樣的註解（只剩程式），§9「不改 `cache.py`」維持；`cli._lost_in_cloud` 的 docstring／註解照舊要改（它真的有那一句）。J-634-5 點名四處（§3.3、C-17、D-53、overview），同一句另在 1.1 第 6 點與第 7 節第 8 點，一併改 | 1.1、3.3、5（C-17）、7、`decisions.md` D-53、`overview.md` |
| **L-a** | 四處行號更正（都先讀 `src` 確認）：`cache.py:392`→`:394`（`except store.StoreError`；`:392` 是 `raise`；2.2 第 14 列與 C-15 兩處）；`store.py:3510`→`:3511`（`sync` 的 per-id `except`，兩處）；`tests/unit/test_unreadable_listing_633.py:33-56`→`:27-48`（`_reply` 本體）；2.3 (N) 補 `_push_chunked` 前置檢查的 `list_one`（`store.py:1516`） | 2.2 第 8、14 列；2.3 (M)、(N)；5（C-15）；6.1 |
| **L-b** | R-2(b) 的「T-9 的再確認路徑」改成「由 `delete_session` 的列表＋定向查詢路徑（§2.3 (H)）收斂，未單獨測」（T-9 是 rc=3＋壞 stderr，沒有測 rc=0＋壞 stdout 的 purge 收斂） | 8（R-2） |
| **L-c** | R-7 補第三個可觀察差異：解碼不再依行程 locale（`text=True` 不寫 `encoding` 時用行程 locale，改後固定 UTF-8；非 UTF-8 locale 下原本不丟例外、可能解成亂碼，改後是正確解碼或 `StoreError`）；§3.2 的「兩個可觀察差異」同步改成「三個」 | 3.2、8（R-7） |
| **L-d** | 2.3 表後補一行，點名 `really_gone` 的五個呼叫端（`store.py:1929`、`:2416`、`:2469`、`cache.py:254`、`cli.py:347`）與它們各自的既有結論 | 2.3 |
| **L-e** | 「兩個既有測試換接縫」改成「三處」（`test_t4b`、`test_c7`＋`test_continue_directed_look.py:7` 的 import、`test_list_one_607.py:52-54` 的常數）；J-634-5 點名 D-53 一處，同一句另在開頭第 9 點、10.1、overview，一併改 | 開頭、10.1、`decisions.md` D-53、`overview.md` |

範圍、契約編號（C-1～C-18）、測試策略（T-1～T-17）都沒有動。

## 1. 問題與範圍

### 1.1 今天的行為

`Drive._run` 用 `subprocess.run(..., text=True)`（`store.py:606-607`）。rclone 的 stdout 或 stderr 不是行程 locale 可解碼的位元組時，`subprocess.run` 在讀管線時就丟 `UnicodeDecodeError`（`ValueError` 的子類）——**在 `if proc.returncode != 0`（`:612`）之前**，所以 `proc` 還沒拿到、`returncode` 也就不存在。這個例外不是 `StoreError`，所以會穿過所有只接 `StoreError` 的呼叫端。

- 誰接得住：`store.seen_current`（`:1817` 的 `except (ValueError, TypeError, KeyError, AttributeError)`）、`cli._lost_in_cloud`（`cli.py:349`）、`cache._fresh_drive`（`cache.py:396` 的 `except ValueError`）。
- 誰接不住（整輪中斷）：`sync`（`store.py:3439` 只接 `StoreError`）、`delete_session`＋`process_trash_queue`（`background.py:73`）、`upload_batch`（`store.py:2399`／`2449`／`2597`）、`migrate`（`migrate.py:476`）、`pull`／`push` 的批次列表（`cache.py:167`／`318`）、以及 `_directed_look`／`really_gone` 的其他呼叫端（第 2 節）。

### 1.2 範圍

**要改的**（與第 5 節的契約逐條對應；第 9 節的 PR 切分逐字相同）：

1. `src/agora/store.py` 的 `Drive._run`：`subprocess.run` 改成抓 bytes（`capture_output=True`，不帶 `text`／`encoding`）；stdout 一律 `decode("utf-8")`，`UnicodeDecodeError` → `StoreError(_UNREADABLE_REPLY)`；`returncode != 0` 時 stderr 也 `decode("utf-8")`，`UnicodeDecodeError` → 同一個 `StoreError`（`returncode=None`）；`returncode == 0` 時不讀 stderr。新增模組私有常數 `_UNREADABLE_REPLY`（C-1～C-3、C-18）。
2. `src/agora/store.py` 的 `seen_current`：刪掉只包 `_directed_look` 的 `except (ValueError, TypeError, KeyError, AttributeError)`，改成直接呼叫；docstring（`:1783-1786`，含「The `except` below still catches…」那句）同步（C-7）。
3. `src/agora/store.py` 的 `really_gone`（`:1860-1868` 的 Raises）與 `_directed_look`（`:1742-1757`）docstring：拿掉「解碼失敗」這個例外來源，寫明 `_run` 的解碼失敗是 `StoreError`＝`failed`（C-4、C-8）。
4. `src/agora/cli.py` 的 `_lost_in_cloud` docstring 與 `:349-353` 的 `except`／註解：`except` **保留**（bootstrap 的 JSON 讀不懂），刪掉「非 UTF-8 輸出」這個來源（C-10）。
5. 測試：新檔 `tests/unit/test_undecodable_reply_634.py`（6.1）；改 `tests/unit/test_unreadable_listing_633.py::test_t4b_a_run_that_cannot_be_decoded_is_not_this_tickets_error`；改 `tests/unit/test_continue_directed_look.py::test_c7_unreadable_response` 的 `NON_UTF8` 參數、它的 import（`:7`）與 `tests/unit/test_list_one_607.py:52-54` 的 `NON_UTF8` 常數／註解（6.2）。

**不動的**（每一項都對到第 7 節架構清單的檢查點）：

- `_run` 的簽名、`capture_output`／`stdin=subprocess.DEVNULL`／`timeout`、`TimeoutExpired` 與 `OSError` 兩條分支、`if proc.returncode != 0` 那一條的訊息與 `returncode`（C-2、C-16）。
- `folder_id()` 對設定檔的讀取與 bootstrap 的 **JSON** 讀不懂路線（`store.py:617-654`；#607 C-5／J-6）。`cli._lost_in_cloud` 與 `cache._fresh_drive` 的 `except ValueError` 因此保留（C-4、C-10）。
- `list_one`／`list_sessions`／`list_sessions_with_ids`／`folder_ids` 的 reader、訊息與 `try` 的範圍（#607 C-2、#633 C-1～C-6）：解碼失敗是 `_run` 的事，不是「讀不懂 JSON」。
- 所有呼叫端的程式（第 2.3 節的既有 `StoreError` 分支）與 `background.py`／`migrate.py`／`cache.py` 的程式（`cache.py` 只有 `_fresh_drive` 的兩條 `_run` 走到新的錯誤型別，與 (O)／(P) 的既有 handler，程式不動）。
- 其他子行程：`tui.py:2281`、`tui_sync.py:84`（已用 `encoding="utf-8", errors="replace"`）、`agents/opencode.py:898`（bytes 模式，自己 decode）、`agents/claude.py:1152`、`orphan_guard.py:85`／`:103`、**`tui.py:754-755`（rclone 授權，不經 `_run`；R-4、J-634-3）**。它們不是 `Drive._run`。
- 設定檔本身的解碼失敗：`Drive.__init__`（`:585`）與 `folder_id()`（`:635`）的 `read_text` 不經 `_run`，本單不改（C-16）；#607 的 C-2 邊界測試 `test_list_one_unreadable_keeps_config_errors_apart` 仍然釘住它。
- 主 spec（10.2；J-634-1）。

## 2. 現況（讀碼；行號是 `249bfad`）

### 2.1 `Drive._run`（`:597-615`，原樣）

```python
    def _run(self, *args: str, root: bool = True, timeout: float | None = None) -> str:
        cmd = [self.rclone, "--config", str(self.conf), "--ask-password=false"]
        if root:
            cmd += ["--drive-root-folder-id", self.folder_id()]
        try:
            # DEVNULL, and never a prompt: …
            proc = subprocess.run(cmd + list(args), capture_output=True, text=True,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
        except subprocess.TimeoutExpired:   # a look that took too long says nothing either way (#600)
            raise StoreError(f"rclone {args[0]} 超過 {timeout} 秒沒有回應") from None
        except OSError as e:   # rclone missing or not executable: a Drive problem, not a bad file (R1)
            raise StoreError(f"叫不起 rclone（{self.rclone}）：{e}") from None
        if proc.returncode != 0:
            raise StoreError(f"rclone {args[0]} 失敗（rc={proc.returncode}）：{proc.stderr.strip()[-300:]}",
                             returncode=proc.returncode)
        return proc.stdout
```

**解碼在 `:612` 的 rc 檢查之前**（`subprocess.run` 內，兩個流都解碼），所以 rc≠0 也一樣：rc=3＋非法 stderr 今天丟的是 `UnicodeDecodeError`，不是帶 `returncode=3` 的 `StoreError`。`folder_id()` 在 `:600`（`try` 之前）呼叫，所以 bootstrap 的例外也走同一條「不是 `StoreError`」的路。

### 2.2 15 個 `_run` 呼叫點（唯一一份完整清單）

「今天」欄是 `UnicodeDecodeError` 的去向（不是「壞 JSON」的去向）；「轉成 `StoreError` 後」欄是它會走到的既有分支（2.3 節逐條列）。

| # | 呼叫點（檔案:行） | 原樣 | 今天：`UnicodeDecodeError` 到哪裡 | 轉成 `StoreError` 後 |
|---|---|---|---|---|
| 1 | `store.py:646` `folder_id()` 的 `mkdir` | `self._run("mkdir", f"gdrive:{name}", root=False)` | 穿出 `folder_id`（`_run` 的 `try` 之前），再穿出呼叫它的那個 `_run` | 同一條路，型別換成 `StoreError`：走外層呼叫的 2.3 那一列（bootstrap 只在根 ID 未設定時發生） |
| 2 | `store.py:647` `folder_id()` 的 bootstrap 列表 | `entries = json.loads(self._run("lsjson", "gdrive:", "--dirs-only", root=False))` | 同上；JSON 讀不懂（`ValueError`／`KeyError`／`TypeError`）是另一條，照舊 | 解碼 → `StoreError`（同上）；JSON 讀不懂的路線不變（C-4） |
| 3 | `store.py:659` `list_sessions` | `out = self._run("lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash", "--files-only")` | 穿過 `:660` 的 `except StoreError`（型別不匹配）→ 呼叫端 | (C)、(G)、(J)、(K) |
| 4 | `store.py:680` `list_sessions_with_ids` | `out = self._run("lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash")` | 穿過 `:681` 的 `except StoreError` → 呼叫端 | (F)，再往下是 (I) 與 C-13 |
| 5 | `store.py:701` `folder_ids` | `out = self._run("lsjson", "gdrive:sessions", "--dirs-only")` | 穿過 `_ids_of`（`:1680`）的 `except StoreError` → `upload_batch` | (I) |
| 6 | `store.py:715` `list_one` | `out = self._run("lsjson", f"gdrive:sessions/{ulid}", "--hash", "--files-only", timeout=timeout)` | 穿過 `_directed_look`（`:1753`）的 `except StoreError` 與 `_segments_gone`（`:3764`）→ 呼叫端 | (A)～(E)、(H)、(M)、(N) |
| 7 | `store.py:741` `upload` | `self._run("copyto", str(local), f"gdrive:sessions/{ulid}/{name}")` | 穿出 `push_mirror`／`_push_session_md_only`／`_push_chunked`（都沒有 handler） | (L)、(N) |
| 8 | `store.py:746` `download` | `self._run("copyto", f"gdrive:sessions/{ulid}/{name}", str(local))` | `sync` 的 per-id `except (StoreError, HeaderError, UnicodeDecodeError)`（`:3511`）接；`_fresh_raw`（`:3772`）那條在 `_ensure_segmented` 內沒有 handler，往 `ensure_raw_file` 的呼叫端（`cache.py:278`、`cli.py:730`／`910`／`2344`／`3040`／`3072`）去 | (M)、(O)、(P) |
| 9 | `store.py:780` `download_many` 的批次 `copy` | `self._run("copy", "gdrive:sessions", str(self.paths.staging), …)` | 穿過 `:3500` 的 `except StoreError` → 穿出 `sync` | (M) |
| 10 | `store.py:2049` `_with_files_from`（`copy`／`delete --files-from`） | `drive._run(*args, "--files-from", str(listing))` | 4 個呼叫點各自：`download_many` 的少檔路徑（`:774`，無 handler）、`download_segments`（`:799`，由 `_ensure_segmented` 的 `except StoreError` 接）、`_copy_batch`（`upload_batch` 的 `:2574`／`:2586` 各接、`_push_chunked` 的 `:1542`／`:1544` 不接）、`_delete_batch`（`:2070` 接） | 同左欄的既有分支（(I)、(M)、(N)、(P)） |
| 11 | `store.py:2520` `upload_batch` 跨輪的 `purge` | `drive._run("purge", f"gdrive:sessions/{ulid}")` | 穿過 `:2521` 的 `except StoreError` → 穿出 `upload_batch` | (I) 的 purge 分支：「清掉剛寫回去的資料夾失敗…留在 outbox 下一輪再判斷」 |
| 12 | `store.py:2655` 確認時的 `purge` | 同上 | 穿過 `:2656` 的 `except StoreError` → 穿出 `upload_batch` | (I) 的確認分支：「清掉剛寫回去的資料夾失敗，不另存…」 |
| 13 | `store.py:3648` `delete_session` 的 `purge` | 同上 | 穿過 `:3649` 的 `except StoreError` → 穿出 `delete_session`；`process_trash_queue` 只接 `StoreError` → `for` 中斷 | (H)：當成 purge 失敗，列表＋定向查詢再確認 |
| 14 | `cache.py:389` `_fresh_drive` 的根目錄列表 | `mine = json.loads(drive._run("lsjson", "gdrive:", "--dirs-only", root=False) or "[]")` | `:396` 的 `except ValueError` 接（`UnicodeDecodeError` 是子類）→ 拒絕，句子「Drive 的回應讀不懂：…」 | `:394` 的 `except store.StoreError` 接 → 拒絕，句子「這次查不出來（rclone 的輸出不是…）」 |
| 15 | `cache.py:393` 根目錄的 `--dirs-only` | `children = json.loads(drive._run("lsjson", "gdrive:", "--dirs-only") or "[]")` | 同上 | 同上 |

### 2.3 這 15 個點後面的接手處（每一處都有結論）

（A）～（P）是 2.2 右欄的指標。每一列都是**既有的程式**，本單不改；這張表是「解碼失敗換成 `StoreError` 之後會走哪一條」的唯一清單。

| # | 接手處 | 餵進來的 `_run` 點 | 轉成 `StoreError` 後 |
|---|---|---|---|
| (A) | `store.py:1753` `_directed_look` → `failed` | 1、2、6 | `_folder_state` 是 `failed`（不是 `gone`）；`_Look(None, {}, e)`（C-8） |
| (B) | `store.py:1840` `really_gone` | 經 (A) | `False`＋`say` 一行「直接查也失敗（…）」；不丟（C-8） |
| (C) | `cli.py:328` `_lost_in_cloud` | 經 (A)（`really_gone`）與 `:356` 的列表（3） | `False`＝不知道不等於刪除；單查 1 次＋列表 1 次（C-10） |
| (D) | `cache.py:228` `_pull_agora` 的 `--not-exist-delete` | 經 (B) | 「確認不了雲端真的沒有它，本機的副本不動；下一次再試」；`forget_local` 不被呼叫（C-13） |
| (E) | `cache.py:435` `_push_back`（`--not-exist-upload`）與 `cache.py:404` 的 `_directed_look(drive, "")` | 經 (A)、(14)、(15) | 兩個既有句子：`_push_back` 的「Drive 上查不動 … 這次不傳」、`_fresh_drive` 的「直接查 sessions/ 也失敗」（C-13、C-15） |
| (F) | `store.py:1687` `_listing_with_md5`（`StoreError` 當值回傳） | 4 | 呼叫端看型別：`pull`／`push` 每個 id「連不上 Drive」（C-13）、`upload_batch` 留在 outbox（C-11） |
| (G) | `store.py:3439` `sync` 的 `except StoreError` | 3 | `OFFLINE_NOTE`＋本機索引；`strict=True` 拋；標記／游標／staging／`unfinished.json`／`last-sync` 不動（C-6） |
| (H) | `store.py:3649` `delete_session` → `background.py:73` `process_trash_queue` | 13、3 | 當成 purge 失敗：列表沒有它→定向查詢；查不了→`StoreError`；佇列接住、下一筆照做（C-9） |
| (I) | `store.py:2399`／`2449`／`2597` `upload_batch` | 4（經 (F)）、5、10、11、12 | 更新留 outbox、新 id 照送；確認不了留在 outbox；清理失敗只警告（C-11） |
| (J) | `store.py:3620` `delete_session` 的列表（`:3651`） | 3 | 既有 nested `except StoreError: raise`（purge 的錯誤照舊成立）（C-9） |
| (K) | `migrate.py:476` | 3 | `MigrateError("列不出 Drive 的檔案：…")`（C-14） |
| (L) | `cache.py:354`／`:446` `_push_mirrored` 的 per-id `except Exception` | 7、10 | 「{id} 傳不上去：…」；其他 id 照走（C-12） |
| (M) | `store.py:3500`／`:3511` `sync` 的下載；`store.py:3727` `_ensure_segmented` | 6（`_segments_gone`）、8、9、10 | 批次：「批次下載失敗，改成逐一下載」；per-id：「{ulid} 讀不到，先跳過」；段：`failure` 傳給 `_segments_gone`，自己的下載錯誤照舊（C-12） |
| (N) | `store.py:1542`／`1544` `_push_chunked`；`store.py:1493` `_push_session_md_only` | 6、7、10 | `_push_chunked`：前置檢查 `list_one`（`store.py:1516`）解碼失敗 → **一個 copy 都不做**，`StoreError` 往上；傳後驗證（`:1548`）解碼失敗 → `StoreError`（不是 md5 不符、不是成功）。`_push_session_md_only`：`upload` 或傳後驗證（`:1493` 的 `list_one`）解碼失敗 → `StoreError`（不是 md5 不符、不是成功）→ (L) 的 per-id「傳不上去」（C-12） |
| (O) | `store.py:1586` `mirror_one` 的 `drive.download` → `cache.py:270` `_pull_agora` | 8 | pull 的 per-id `except Exception`（`cache.py:187`）→「{id} 拉不到：…」、`failed` +1；`index.put` 沒走到，索引列與本機副本不動。`mirror_one` 唯一的呼叫端是 `_pull_agora`（`sync` 走自己的下載迴圈） |
| (P) | `store.py:3807` `fetch_raw` → `store.py:3809` `ensure_raw_file`（經 `_ensure_segmented` 的段下載 `:3726` 與 `_fresh_raw` `:3744`） | 8、10 | 段下載解碼失敗先走 `_ensure_segmented` 既有的 `failure` 路徑（`_segments_gone` 再確認、可能換新版 manifest；最後是 `StoreError`「raw 段下載失敗」）；`_fresh_raw` 的解碼失敗直接是 C-1 的 `StoreError`。呼叫端各走既有 handler：`cache.py:278`（pull）算該 id「拉不到」；`cli.py:730`（重新匯入）印「舊 raw 讀不到，沒做「變少不覆蓋」比對就更新」後 fail-open；`cli.py:910`（merge 的來源 sections）、`cli.py:2344`（`_load_for_launch`：`continue` 要載入的 raw）、`cli.py:3040`（`edit` 重寫回）、`cli.py:3072`（`show --raw`）到 `main` 的 `except (HeaderError, StoreError, AgentError)`（`cli.py:3406`）→ 印 C-1 的訊息、EXIT_ERROR（2） |

**`really_gone` 的呼叫端（一行點名；解碼失敗一律回 `False`，C-8）**：`store.py:1929`（`_confirm_missing`，經 (B)；見 2.4 的缺失確認列）、`store.py:2416`／`:2469`（`upload_batch`，兩處都在 (I)）、`cache.py:254`（`_pull_agora` 的 `--not-exist-delete`，(D)）、`cli.py:347`（`_lost_in_cloud`，(C)）。五處都走「不知道不等於刪除」：不標記、不刪本機、不清佇列，下一輪再問。

### 2.4 今天接不住的後果（改前／改後；對到的契約與測試見第 5、6 節）

| 情境 | 今天 | 改後 |
|---|---|---|
| `sync` 的整份列表解碼失敗 | `UnicodeDecodeError` 穿出 `sync` → CLI「非預期的錯誤」exit 2；`search --strict` 同 | 離線分支（(G)）＋`strict=True` 拋 `StoreError` → CLI 印 C-1 的訊息、exit 2、stdout 沒有結果 |
| 缺失確認的單查解碼失敗 | `_confirm_missing`（`:1929` 的 `really_gone`）→ 例外穿出 `sync`；`write_atomic(cursor, ulid)`（`:1933`）沒寫到，下一輪同一筆再丟 | (B)：不標記、游標前進、後面照問 |
| 垃圾桶佇列（purge 或列表解碼失敗） | `for` 迴圈中斷，後面的 ULID 全卡住 | (H)：一筆失敗、下一筆照做 |
| `upload_batch`（列表／`folder_ids`／copy／purge 解碼失敗） | 整輪中斷（上傳程序死掉，下一個指令再起、再死） | (I)：留在 outbox、其他照送／只警告 |
| `pull`／`push` 的批次列表 | `pull`：第一個「拉不到：'utf-8' codec can't decode…」、第二個被誤讀成「雲端沒有」（(1,1)）；`push`：整條指令非預期錯誤 | (F)：每個 id「連不上 Drive」，不刪本機、不送 |
| `migrate` | 「非預期的錯誤」 | (K)：`MigrateError` |
| `continue` 的開啟單查 | `seen_current` 的 `except` 接住 → 警告「回應讀不懂」＋完整同步 | (A)＋`failed` → 警告「查詢失敗或逾時」＋完整同步（**字樣變的是這一句**） |
| **rc=0 但 stderr 有非法位元組** | 例外（讀取與成功寫入都可能整輪中斷） | **成功**：不讀 stderr，答案照用、copy／purge 照算成功（C-18，J-634-4） |
| **rc≠0 但 stdout 或 stderr 有非法位元組** | 例外（`UnicodeDecodeError`，rc 不存在） | `StoreError`（`returncode=None`）＝沒有定論：不是 `gone`、不刪、標記不動、重試（C-1、C-3；R-1、R-2） |

### 2.5 沒有直接 `_run` 的模組（為什麼不在 2.2）

- `src/agora/cli.py`：`grep -n "rclone" src/agora/cli.py` 沒有命中；唯一的 Drive 讀取是 `_lost_in_cloud`（`:328-358`，經 `really_gone` 與 `:356` 的 `list_sessions`）——在 2.3 (C)。
- `src/agora/migrate.py`：`grep -n "rclone"` 沒有命中；`_listing`（`:466-479`）只呼叫 `drive.list_sessions()`——在 2.3 (K)。
- `src/agora/background.py`：沒有直接 `_run`；`process_trash_queue`（`:58-77`）經 `store.delete_session`——在 2.3 (H)。
- `src/agora/agents/`：`OpencodeAgent._run`（`opencode.py:898-916`）用 `capture_output=True`（**bytes**，`:172`／`:1041` 自己 `.decode`），沒有 `text=True`，所以沒有這個解碼問題；`claude.py:1152` 的 `text=True` 是 Claude CLI 的要約呼叫（不是 rclone），它的 `except (OSError, subprocess.SubprocessError)` 不接 `UnicodeDecodeError`——範圍外（R-4）。
- `src/agora/tui.py`／`tui_sync.py`：不直接呼叫 `Drive`；`tui.py:2281`／`tui_sync.py:84` 的 `text=True` 是顯示用的子行程，而且已 `encoding="utf-8", errors="replace"`。
- **`src/agora/tui.py:754-755`（rclone，但不在 2.2）**：`authorize`（`:745-760`）用 `subprocess.Popen(authorize_argv(...), stdout=PIPE, stderr=STDOUT, text=True)`，`authorize_argv`（`:727-740`）是 `rclone config create gdrive drive …`——這是 rclone，但不經 `_run`、不是 Drive 轉接層；解碼失敗會在 `for line in proc.stdout`（`:756`）穿出授權流程（那個迴圈沒有接 `UnicodeDecodeError`），也就是整個 `agora tui` 的授權步驟以例外結束。**不納入本單、不開單**（J-634-3 裁 (b)：互動授權流程、失敗後使用者重試即可；R-4 有原樣的理由）。
- 其他 `text=True`：`orphan_guard.py:85`／`:103`（`ps`，不是 rclone；`except (OSError, subprocess.SubprocessError)` 不接 `UnicodeDecodeError`，R-4）。

## 3. 決定

### 3.1 邊界與規則

在 `Drive._run` 用 **bytes 模式**，兩個流各自解碼（示意，不是要照抄的實作；規則以第 5 節為準）：

```python
#: #634: rclone's reply is not decodable text - no answer, never "not there".
_UNREADABLE_REPLY = "rclone 的輸出不是可解碼的 UTF-8 文字（讀不懂，沒有定論）"
...
            proc = subprocess.run(cmd + list(args), capture_output=True,
                                  stdin=subprocess.DEVNULL, timeout=timeout)
        except subprocess.TimeoutExpired:   # …
            raise StoreError(f"rclone {args[0]} 超過 {timeout} 秒沒有回應") from None
        except OSError as e:   # …
            raise StoreError(f"叫不起 rclone（{self.rclone}）：{e}") from None
        try:
            out = proc.stdout.decode("utf-8")       # C-1: the answer, always decoded strictly
        except UnicodeDecodeError:
            raise StoreError(_UNREADABLE_REPLY) from None
        if proc.returncode != 0:
            try:
                err = proc.stderr.decode("utf-8")   # C-3: a failed run must be readable too
            except UnicodeDecodeError:
                raise StoreError(_UNREADABLE_REPLY) from None
            raise StoreError(f"rclone {args[0]} 失敗（rc={proc.returncode}）：{err.strip()[-300:]}",
                             returncode=proc.returncode)
        return out
```

**順序**（J-634-4 定下、本設計固定成契約）：先解碼 stdout → 再看 rc → rc≠0 才嚴格解碼 stderr。這個順序有兩個作用：

- rc=3＋非法 stderr：stderr 解不開 → `StoreError(None)`，**不會**帶 `returncode=3`——`_directed_look` 的 `e.returncode == 3`（`:1755`）讀不到 3，`"directory not found" in str(e)` 也不會命中（訊息是固定字串、不含那個詞），所以是 `failed`，不是 `gone`（C-3）。這是 #607 第五輪審查指出的 C-3 縫。
- rc=0＋非法 stderr：stderr 沒有讀者，不影響答案（C-18）。今天是例外，改後是成功（2.4 的倒數第二列）。

**代價（列出來，不假裝沒有）**：真正不在的資料夾若 rc=3 而 stderr 恰有非法位元組，會一直是 `failed`／`False`，直到 rclone 的回應恢復可讀；垃圾桶佇列的那一筆會留著（R-1、R-2）。方向安全：不對讀不懂的回應下不可逆的結論（V6）。

### 3.2 為什麼是 bytes 模式（v1 的三個理由逐條重評）

v1 排除 bytes 模式的三個理由，現在逐條回答：

1. **「要決定先看 rc 還是先 decode」**：J-634-4 已經定了——stdout 先嚴格解碼，再看 rc，rc≠0 才嚴格解碼 stderr。這個順序只寫一次、在 `_run` 裡；不用每個呼叫端記。v1 擔心的「順序容易寫錯」由 C-1／C-3 與 T-1／T-3 釘住，而不是靠 `subprocess.run` 的內部順序剛好對。
2. **「stderr 用不用 `errors="replace"`，用了就回到 rc=3 縫」**：非對稱規則讓它不出現：rc≠0 時 stderr **不用** replace（解不開就是沒有答案，C-3）；rc=0 時不讀 stderr（C-18），所以「replace 的 stderr 被拿來判斷」這個組合不會發生。J-634-4 說的「用 `errors="replace"` 解碼 stderr 只供診斷」在本設計是更嚴的版本：**rc=0 時連解碼都不做**（沒有讀者）；日後若要顯示，才用 replace，且不得改變成功／失敗的判斷（C-18）。
3. **「兩處 decode、兩個錯誤出口」**：是兩處，但都收在同一個函式、同一個常數／同一個 `returncode=None` 的 `StoreError`；出口對呼叫端仍只有一種型別（C-16）。v1 的 `text=True, encoding="utf-8"` 只有一處 decode，代價是做不到第 1、2 點——J-634-4 的規則優先。

**bytes 模式帶來的三個可觀察差異**（不是「行為不變」，是已知、可驗的）：

- **換行不轉換**：`text=True` 會做 universal newlines（`\r\n`→`\n`）；`.decode("utf-8")` 不會。stdout 的讀者只有 `json.loads`（`\r` 是 JSON 的空白字元）與丟棄輸出的指令（2.2 的 1、7～13），所以判斷不受影響；唯一會到使用者眼前的是失敗訊息裡的 stderr 尾 300 字元——若 rclone 寫 `\r\n`，今天會是 `\n`、改後保留 `\r`（訊息外觀，不是判斷）。探針 P10 釘住這個差異。
- **解碼移到子行程結束之後**：今天解碼發生在讀管的當下；一個先吐壞位元組、之後卡住的子行程，今天丟 `UnicodeDecodeError`、改後丟逾時的 `StoreError`（「rclone … 超過 N 秒沒有回應」）。兩者都是「沒有答案」（`returncode=None`），差別只在訊息；探針 P9 釘住。
- **不再依行程 locale**：`text=True` 不寫 `encoding` 時用**行程 locale**，改後固定 `.decode("utf-8")`（開頭第 4 點）。在非 UTF-8 的 locale 下，原本不丟例外、可能把 UTF-8 的名稱解成亂碼；改後是正確解碼或 `StoreError`。方向是改善，但它是可觀察的差異；沒有在非 UTF-8 locale 下實測（第 11 節）。

**不採 `text=True, encoding="utf-8"`**（v1 的寫法）：兩個流只能同一個嚴格度；rc=0＋壞 stderr 會把成功的讀取與 copy 當失敗（這正是 M-2 指出的後果）。

**不採 `errors="replace"`**：它讓垃圾變成文字。`lsjson` 會從「輸出不是可解碼的文字」變成「JSON 壞掉」（訊息錯位，且與 #607／#633 的兩句契約打架）；rc=3＋壞 stderr 會變成 `returncode=3` → `gone`。`tui.py:2281` 的 replace 是對的，因為那裡只是顯示（壞位元組不能卡住視窗）；這裡是判斷。

**不採「只包 stdout」**：`capture_output=True` 兩個流一起讀；只包 stdout 要改成兩個 `PIPE` 自己讀，超出這張 d 的範圍，而且 rc≠0 那條仍然要回答（C-3 需要 stderr 的嚴格度）。

### 3.3 為什麼死碼只刪 `seen_current` 那一個

`seen_current`（`:1780-1837`）在單查前先 `if drive.known_root() is None: return None`（`:1813-1814`），所以 `folder_id()` 的 bootstrap 那個「JSON 讀不懂」來源到不了這個 `except`（`known_root()` 回非 `None` 時 `folder_id()` 直接回設定值，見 `:1813-1814` 與 `:630-631`）；剩下的唯一來源是 `_run` 的解碼，而它現在是 `StoreError`（`_directed_look` 自己接住、回 `failed`）。`_directed_look` 的其他例外只有 `look_timeout()` 的 `StoreError`（不在 tuple 裡，照舊往上）。所以那個 `except` 是死碼 → **刪**（#607 J-11 明寫「刪死碼留給編碼那張 d 單」），`:1783-1786` 的 docstring 一起改（它現在寫「The `except` below still catches a non-UTF-8 output…」，刪掉 `except` 後那句會變錯）。刪掉後壞 timeout 的 `StoreError` 照舊往上：`test_really_gone_public_624.py::test_t2_a_bad_look_timeout_is_a_StoreError` 與 `test_lost_in_cloud_608.py` 的 `_bad_timeout` 釘住它，副本的 377 passed 涵蓋 `continue` 走到的六個檔。

`cli._lost_in_cloud`（`cli.py:328-358`）與 `cache._fresh_drive`（`cache.py:394-397`）的 `except ValueError` **不刪**：`_lost_in_cloud` 沒有 `known_root()` 的前置檢查，`folder_id()` 的 bootstrap **JSON** 讀不懂仍會是 `ValueError`／`KeyError`／`TypeError`（#607 C-5、J-6；`test_lost_in_cloud_608.py:138` 釘住它）；`_fresh_drive` 的 `json.loads(... or "[]")` 也還是 `ValueError`。`cli._lost_in_cloud` 的 docstring 與 `cli.py:349-353` 的註解只把「非 UTF-8 輸出」這個來源拿掉；`cache._fresh_drive` 沒有對應的註解（只剩程式），`cache.py` 本單不動（第 9 節）。

### 3.4 被捨棄的方案

- **A. 每個呼叫端自己接 `UnicodeDecodeError`**：15 個點各接一次，下一個新呼叫端又會漏；而且 `TypeError`／`AttributeError` 在呼叫端會吞程式錯誤。與 #607 否決 B 的理由相同。
- **B. 只改 `list_one`／`_directed_look`**：只修「還在不在」的判斷；`sync` 的整份列表、`upload_batch`、`delete_session`、`pull`／`push`、`migrate` 仍中斷。
- **C. 讀不懂當成空字串／空輸出**：`list_sessions` 會把它讀成空列表（`_lost_in_cloud` 說已刪、`pull --not-exist-delete` 刪本機）；`list_one` 會讀成空資料夾（`empty`，方向安全但 `_push_chunked` 會整份重傳）。否決。
- **D. 解碼失敗時回傳原始 bytes 的 repr**：訊息會帶輸出（C-1 的負面條件），而且可能很長。否決。
- **E. 在 `_run` 用 `errors="replace"`**：見 3.2。否決。
- **F. 把 `store.py` 之外的 `text=True` 子行程一起改**（`agents/claude.py:1152`、`orphan_guard.py:85`／`:103`、`tui.py:754-755`）：不是 `Drive._run`，錯誤型別與接手處都不同（`AgentError`／`None`／TUI 授權的 `for` 迴圈）。另案（R-4）；`tui.py:754-755` 依 J-634-3 不開單。
- **G. `text=True, encoding="utf-8"` 對兩個流都嚴格**（v1）：rc=0＋壞 stderr 會把成功的讀取與 copy 當失敗（M-2）。否決。
- **H. 只對 stdout 嚴格、rc≠0 時 stderr 用 `errors="replace"` 解碼**：rc=3＋壞 stderr 會得到 `returncode=3` → `gone`（C-3 縫）；而且訊息會帶 U+FFFD。否決。
- **I. 依子指令決定嚴格度**（例如寫入指令不嚴格）：嚴格度變成每個呼叫點要記的規則，下一個新呼叫端又會漏；`lsjson` 與 `copy` 的 stdout 都是「答案」通道。否決。

## 4. 結構（模組、介面、依賴、SOLID）

- **模組切割**：只動 `store.Drive._run` 的錯誤轉換、`seen_current` 的死碼，以及三處 docstring／註解。新增一個模組私有常數 `_UNREADABLE_REPLY`。沒有新模組、沒有新公開名、沒有新跨模組私有名、沒有新設定、沒有新狀態檔。
- **介面**：`_run(*args, root=True, timeout=None) -> str` 的簽名與成功時的回傳不變；失敗集合多一個成員，但它本來就會丟 `StoreError`（逾時、叫不起 rclone、rc≠0）。`StoreError.returncode` 的語意不變：「rclone 有回答時就是它的退出碼；沒有答案時是 `None`」（`:61-71` 的 docstring）。解碼失敗屬於後者。
- **依賴方向**：不變（`cli`／`cache`／`background`／`migrate` → `store` → stdlib）。沒有新 import。
- **S（單一職責）**：符合——「把 rclone 的一次呼叫變成文字或 `StoreError`」在 `_run`；「這個失敗算不算不在」仍在 `_directed_look`／`_folder_state`；「算不算刪除」仍在各呼叫端。
- **O（開放封閉）**：新呼叫端不必知道解碼，只要沿用 `StoreError` 的既有語意。
- **L（Liskov）／I（介面隔離）**：沒有繼承或新介面；`Drive` 仍是具體類別，測試用假 rclone。
- **D（依賴反轉）**：不適用。
- **一致性**：`_run` 四種失敗（逾時、叫不起、rc≠0、解不出文字）現在都是 `StoreError`，差別只在 `returncode` 與訊息；「不在」仍只有 rc=3／`directory not found` 一個來源（`:1753-1757`）。`seen_current` 刪掉的那個 `except` 與 `cli._lost_in_cloud` 保留的那個 `except` 分別對到「沒有 bootstrap」與「有 bootstrap」的實際情形（3.3）。

## 5. 契約（給實作；每條可由測試驗證）

「解碼失敗」＝ `proc.stdout.decode("utf-8")` 或（rc≠0 時）`proc.stderr.decode("utf-8")` 丟 `UnicodeDecodeError`。**非 rclone 的子行程、設定檔本身的解碼、`json` 讀不懂都不在此條**（1.2 的「不動的」）。

`_run` 的判定是這張表（C-1、C-2、C-3、C-18 的合併視角；7 種組合都有結論）：

| stdout | stderr | rc | 結果 |
|---|---|---|---|
| 可解碼 | 可解碼 | 0 | 成功，回 stdout |
| 不可解碼 | 任何 | 0 | `StoreError(None)`（C-1） |
| 可解碼 | 不可解碼 | 0 | **成功**（C-18） |
| 可解碼 | 可解碼 | ≠0 | 既有的 `StoreError`、`returncode=rc`（C-2） |
| 不可解碼 | 可解碼 | ≠0 | `StoreError(None)`（C-1 先命中） |
| 可解碼 | 不可解碼 | ≠0 | `StoreError(None)`（C-3） |
| 不可解碼 | 不可解碼 | ≠0 | `StoreError(None)`（C-1 先命中） |

- **C-1（stdout 的解碼失敗 → `StoreError`）** `proc.stdout` 解不成 UTF-8 文字時（rc 是 0 或不是 0 都一樣）→ `StoreError`，`returncode is None`，訊息**逐字等於** `_UNREADABLE_REPLY = "rclone 的輸出不是可解碼的 UTF-8 文字（讀不懂，沒有定論）"`；`__cause__` 是 `None`（`from None`）。訊息**不含** rclone 的 stdout／stderr 內容、**不含** `directory not found`、不以 `rc=` 開頭。
- **C-2（rc≠0 且兩個流都解碼成功：不改）** `returncode != 0` 且 stdout、stderr 都解碼得出來 → 既有的訊息（`rclone <sub> 失敗（rc=<rc>）：<stderr 尾 300 字元>`）、`returncode` 等於真正的 rc；rc=3 仍讓 `_directed_look` 回 `gone`。這是「不在」唯一的來源，本單不動。
- **C-3（rc≠0 且 stderr 解碼失敗：沒有答案，不是 `gone`）** stderr 解不成 UTF-8（stdout 可解碼）且 rc≠0 → `StoreError(returncode=None)`；`_directed_look` → `_Look(None, {}, e)`、`_folder_state == "failed"`；`really_gone` → `False`；`_push_chunked` 的前置檢查 → `raise`（不是「資料夾不在，全部重傳」）；`delete_session` → 當成 purge 失敗（C-9）。**任何訊息子字串都不得讓它變成 `gone`**（C-1 的負面條件）。
- **C-18（rc=0 時 stderr 不參與判斷）** `returncode == 0` 時 stderr **不解碼、不看**：`proc.stderr` 有非法位元組不影響結果，成功就是成功（回 stdout）。所以成功的 `lsjson`（讀取）與成功的 `copy`／`copyto`／`purge`（寫入）不因為 stderr 的一行壞字被當失敗。日後若要顯示 stderr 的內容，用 `decode("utf-8", "replace")` 只供診斷，不得改變這條判定。
- **C-4（`folder_id()` 的 bootstrap）** 解碼失敗經 `_run` → `StoreError`（C-1），不是 `UnicodeDecodeError`。**JSON 讀不懂**（`:647` 的 `json.loads` 丟 `ValueError`、`e["Name"]` 丟 `KeyError`／`TypeError`）**照舊**是那些例外，經 `_run` 的 `try` 之前穿出；#607 C-5／J-6 的路線照舊（`tests/unit/test_lost_in_cloud_608.py::test_lost_in_cloud_bootstrap_unreadable_is_false` 釘住），`cli._lost_in_cloud` 的 `except` 因此保留。
- **C-5（四個讀方法）** `list_sessions`／`list_sessions_with_ids`／`folder_ids`／`list_one` 的解碼失敗是 `_run` 的 `StoreError`（C-1）——不是它們自己的 `StoreError`（#607 C-2／#633 C-1～C-3 的訊息），也不是「讀不懂 JSON」。它們的 `try` 與 reader 不動；`directory not found → None` 的分支不動（C-1 的訊息不含那幾個字，所以不會誤轉成 `None`）。
- **C-6（`sync`）** 列表解碼失敗 → 既有 `except StoreError`：`say` 一行 `OFFLINE_NOTE`（含 C-1 的訊息）、回本機 `Index`；`strict=True` 時拋該 `StoreError`。在 `remote = remote or {}`、`missing`、`_confirm_missing`、`_trim_staging`、`unmark_missing`、`_write_unfinished`、`last-sync` **之前**返回；標記、`missing-look` 游標、staging、`unfinished.json`、`last-sync` 都不動；這一輪不呼叫 `list_one`。
- **C-7（`seen_current`）** 單查解碼失敗 → `None`、**恰好一個**警告（「直接查 <ulid> 沒有定論（查詢失敗或逾時），改走完整同步」）、**恰好一次**單查；那個 `except (ValueError, TypeError, KeyError, AttributeError)` **刪除**、`:1783-1786` 的 docstring 同步；`AGORA_LOOK_TIMEOUT_SECONDS` 不合法仍拋 `StoreError`（不變）。
- **C-8（`really_gone`／`_directed_look`／`_folder_state`）** 讀不懂 → `failed`；`really_gone` 回 `False`＋`say` 一行含「直接查也失敗」與 C-1 的訊息；`_folder_state` 不是 `gone`／`empty`／`orphans`。docstring 的 Raises 只剩「壞 timeout」與 bootstrap 的那四種。
- **C-9（`delete_session`／`process_trash_queue`）** `purge` 解碼失敗（只可能發生在 rc≠0，C-3）→ 當成 purge 失敗：列表（C-6 的 StoreError）與定向查詢再確認；`_folder_state` 不是 `gone` 就丟 `StoreError`（本機與 outbox 不動、佇列檔不刪）；`process_trash_queue` 接住、印一行、**繼續處理下一個 ULID**。列表解碼失敗同 #633 C-10（nested `except StoreError: raise`）。`purge` 本身成功（rc=0）而 stderr 有非法位元組 → 照 C-18 是成功，佇列檔刪除、本機忘了它（T-17）。
- **C-10（`cli._lost_in_cloud`）** 單查或整份列表解碼失敗 → `False`（不知道不等於刪除）；bootstrap 的 JSON 讀不懂 → `False`（來自**保留的** `except`）。不丟、不刪。
- **C-11（`upload_batch`）** 任一列表（`list_sessions_with_ids`、`folder_ids`、前兩次與確認）或 `_copy_batch`／`purge` 解碼失敗 → 走既有的 `StoreError` 分支：更新留在 outbox（`left` 含它）、新 id 照送、確認不了留在 outbox、清理失敗只警告；**不得**當成「資料夾不在」（不 `purge`、不 `_rescue_deleted`）。
- **C-12（推送與下載）** (a) `_push_chunked` 的前置檢查解碼失敗 → `StoreError`、**一個 copy 都不做**；`_push_chunked`（`:1548`）與 `_push_session_md_only`（`:1493`）的傳後驗證解碼失敗 → `StoreError`（不是 md5 不符、不是成功）；`push`／`_push_mirrored` 把該 id 算失敗、其他 id 繼續。(b) `download_many` 解碼失敗 → 「批次下載失敗，改成逐一下載」後逐一下載；`download_segments` 解碼失敗 → `failure` 傳給 `_segments_gone`，自己的下載錯誤照舊；sync 的 per-id `download` 解碼失敗 → 「{ulid} 讀不到，先跳過」。(c) `fetch_raw`／`ensure_raw_file` 的解碼失敗走既有的 `StoreError` 語意：段下載是 `_ensure_segmented` 的 `failure` 路徑（最後是「raw 段下載失敗」）、`_fresh_raw` 是 C-1；呼叫端 `cache.py:278` 算該 id「拉不到」、`cli.py:730` 印「舊 raw 讀不到…」後 fail-open、`cli.py:910`／`2344`／`3040`／`3072` 到 `main` 的 `except (HeaderError, StoreError, AgentError)` → EXIT_ERROR（2）。
- **C-13（`pull`／`push`）** 批次列表（`_listing_with_md5`）解碼失敗 → 對該批次**每一個** agora id 都是 `StoreError`「連不上 Drive：<C-1>」；`pull` 不呼叫 `_absent`／`really_gone`／`forget_local`；`push` 不送任何東西；`_push_back`／`_fresh_drive` 的單查解碼失敗 → 兩個既有的拒絕句（E 列）；`mirror_one` 的 `session.md` 下載解碼失敗 → pull 的 per-id「拉不到」（(O)）。
- **C-14（`migrate`）** 列表解碼失敗 → `MigrateError`，訊息含「列不出 Drive 的檔案」。
- **C-15（`_fresh_drive`／`push --not-exist-upload`）** 根目錄列表解碼失敗 → `StoreError`（C-1）走 `:394` 的 `except store.StoreError` → 既有的拒絕句「…這次查不出來（…），分不出是新的 Drive 還是 root／token 設定有問題，所以不傳」；沒有任何寫入。
- **C-16（不變的介面）** `_run` 的簽名與 `root`／`timeout` 參數、`StoreError` 的型別與 `returncode` 語意、`Drive` 的公開方法簽名都不變；沒有新公開名；`store.py` 之外的 `text=True` 子行程、設定檔讀取、`json` 讀不懂的路線都不改。
- **C-17（死碼與文件）** `seen_current` 的上述 `except` 刪除（C-7）與 docstring；`cli._lost_in_cloud` 的 `except ValueError` 保留，但它的 docstring 與 `cli.py:349-353` 的註解不再說它接「非 UTF-8 的輸出」（只剩 bootstrap 的 JSON 讀不懂）；`cache._fresh_drive` 的 `except ValueError` 保留、該處沒有對應的註解，`cache.py` 不動（第 9 節）；`really_gone`／`_directed_look` 的 docstring 同步（C-4、C-8）。

## 6. 測試

### 6.1 新測試（`tests/unit/test_undecodable_reply_634.py`；第一行 `import _guard`；假 rclone 包裝腳本，沿用 `test_segment_write.env` 與 `test_continue_directed_look.ready`（後者要一起 import `test_store.remote`））

**接縫**：把非法位元組寫進檔案，包裝腳本用 `cat "<body>"` 原樣輸出（`body.write_bytes(b"\xff\xfe\x00")`）——**真的經過 `_run` 的解碼**，不靠 locale、不替換 `_run` 丟例外（那是 #634 之後不存在的路；#607 的教訓）。替換 `subprocess.run` 可以當第二層，但正式測試走上面這條。

**分派（L-4）**：`_run` 一次只跑一個子指令，但一個測試裡會有好幾個呼叫（T-9 的 `purge` 與確認用的 `lsjson`、T-13 的列表與單查）。包裝腳本用 **argv 的子字串**分派：`case "$*" in *"purge "*` 回壞位元組、`*"gdrive:sessions -R "*)` 交給真 fake；新檔自己帶一個 `_reply_bytes(body: bytes, *, match: str, err: bytes = b"", rc: int = 0, nth=None)`——與 `tests/unit/test_unreadable_listing_633.py:27-48` 的 `_reply` 同一個形狀，差別只在 `write_bytes` 與 stderr 也吃 bytes。`nth` 給「只有第 2 次這個呼叫壞」用（T-9 的第二段、T-11 的第二份列表）。

「重現」欄寫今天（`249bfad`）會不會失敗：是＝修好後才綠；否＝釘住既有行為，防止有人把它改壞。

| # | 測什麼 | 輸入 → 期望 | 重現 |
|---|---|---|---|
| T-1 | C-1：rc=0、stdout 解不開 | `Drive._run("lsjson", "gdrive:sessions", root=False)`＋位元組 `b"\xff"`（另加 `b'[{"Name": "\xff"}]'`：看起來像 JSON、壞在字串裡）→ `StoreError`、`returncode is None`、訊息逐字等於 `store._UNREADABLE_REPLY`、不含 `directory not found`、`__cause__` is None | 是（今天 `UnicodeDecodeError`） |
| T-2 | C-18：rc=0、stderr 解不開 → 讀取成功 | stdout `b"[]"`、stderr `b"\xff"`、rc=0 → `Drive._run` 回 `"[]"`；`list_one` 回 `{}`、`list_sessions` 回 `{}`；沒有警告 | 是（今天 `UnicodeDecodeError`） |
| T-3 | C-3：rc=3＋非法 stderr 不是 gone | 包裝腳本對 `sessions/<ULID>` 輸出 `b"\xff"` 到 stderr、exit 3 → `Drive.list_one`／`_directed_look` → `StoreError(returncode=None)`、`_folder_state == "failed"`、訊息不含 `directory not found` | 是（今天 `UnicodeDecodeError`；若有人讓 rc 跟著進去會變 `gone`，這一格會紅） |
| T-4 | C-2：rc=3＋可讀的 stderr 仍是 gone | 同一個包裝腳本輸出 `directory not found`、exit 3 → `_folder_state == "gone"`、`look.error.returncode == 3`；另加 rc=1＋可讀 stderr → `returncode == 1` | 否（釘住 C-2；今天也是 gone／1） |
| T-5 | C-4：bootstrap 的解碼失敗是 `StoreError` | `AGORA_FOLDER_NAME` 沒有根 ID、包裝腳本對 `lsjson gdrive: --dirs-only` 回 `b"\xff"` → `Drive.list_sessions()` 丟 `StoreError`（不是 `UnicodeDecodeError`）、`returncode is None`。JSON 讀不懂那一半**不重寫**，指回 `tests/unit/test_lost_in_cloud_608.py::test_lost_in_cloud_bootstrap_unreadable_is_false`（`:138`） | 是（今天 `UnicodeDecodeError`） |
| T-6 | C-6：`sync` 讀不懂＝離線、什麼都不動 | 有已上傳的 session＋植入的標記／游標／`unfinished.json`／`last-sync`；整份遞迴列表回 `b"\xff"` → 回 `Index`、stderr 有 `OFFLINE_NOTE` 與 C-1 的訊息、四樣狀態與呼叫前相同、`list_one` 0 次；`strict=True` → `StoreError` 逐字等於 C-1 | 是 |
| T-7 | C-7：`seen_current` 的單查讀不懂 | `ready`＋包裝腳本對 `sessions/<ULID>` 回 `b"\xff"` → `None`、恰好一個警告「沒有定論（查詢失敗或逾時）」、不含「回應讀不懂」、恰好一次單查 | 是（真的位元組今天走 `seen_current` 的 `except`，警告是「回應讀不懂」，所以斷言會紅；替身接縫則是改之前才真實） |
| T-8 | C-8：`really_gone` | 已上傳的 session＋單查回 `b"\xff"` → `False`、`say` 恰好一行含「直接查也失敗」與 C-1 的訊息 | 是（今天例外穿出） |
| T-9 | C-9：垃圾桶佇列不被擋（rc≠0 的解碼失敗） | 兩個 ULID 入佇列、`purge` 回 **rc=3＋`b"\xff"` 到 stderr**（`match="purge "`，`lsjson` 照常）→ `process_trash_queue` 正常返回；2 次 purge、兩個佇列檔都還在（Drive 上兩個資料夾也都還在）、兩行「移到 Drive 垃圾桶失敗」 | 是（今天只處理 1 個就穿出） |
| T-10 | C-10：`_lost_in_cloud` | 已上傳的 session、整份列表回 `b"\xff"` → `False`；單查 1 次、列表 1 次 | 是（今天列表例外穿出 `_lost_in_cloud`） |
| T-11 | C-11：`upload_batch` | 一筆 update＋一筆新 id、整份列表回 `b"\xff"` → 回傳含兩個 ULID（update 沒送、新 id 送了但確認不了）、兩個都在 outbox、Drive 上新 id 的資料夾在、沒有 purge | 是（今天穿出） |
| T-12 | C-12(a)：`_push_chunked` 前置檢查讀不懂時一個 copy 都不做 | 已上傳的 session、單查回 `b"\xff"` → `push_mirror` 丟 `StoreError`、`calls.log` 沒有新的 `copy`／`copyto`；`_push_session_md_only`（merge，沒有 raw）的傳後驗證回 `b"\xff"` → `StoreError`（不是 md5 不符） | 是（今天 `UnicodeDecodeError` 穿出） |
| T-12b | C-12(c)：`fetch_raw` 的段下載讀不懂 | 已上傳的 session、**先刪掉本機 mirror 的 raw**（否則 `ensure_raw_file` 不會去打 Drive）、`copy --files-from` 的段下載回 `b"\xff"`、單查列表正常（段還在 Drive 上）→ `store.fetch_raw` 丟 `StoreError`（「raw 段下載失敗」，包著 C-1 的訊息）、本機 mirror 沒有半份 raw | 是（今天 `UnicodeDecodeError` 穿出） |
| T-13 | C-13：`pull`／`push` 的批次列表 | 兩個 id、整份列表回 `b"\xff"` → `pull` `(0, 2)`、兩行「連不上 Drive」、沒有「雲端沒有」；`push` `(0, 2)`、Drive 沒有新寫入 | 是（今天 `(1, 1)`／整條失敗） |
| T-14 | C-14：`migrate` | 已有 folder id、整份列表回 `b"\xff"` → `MigrateError` 含「列不出 Drive 的檔案」 | 是（今天「非預期的錯誤」） |
| T-15 | C-15：`--not-exist-upload` 的根目錄列表 | Drive 沒有 `sessions/`、根目錄列表回 `b"\xff"` → `cache.push(..., not_exist_upload=True)` 回 `(0, …)`、訊息含 C-1 的字樣（`_fresh_drive` 的拒絕樣板把 `why` 嵌進去）、不含「Drive 的回應讀不懂」、沒有「Drive 上沒有 sessions/，將建立」那行、Drive 沒被寫 | 是（今天拒絕的句子是「Drive 的回應讀不懂：'utf-8'…」，不含 C-1；只驗「有拒絕」的話今天也會綠） |
| T-16 | C-18：rc=0、stderr 解不開 → copy 成功 | 已上傳的 session（拿它的 mirror `session.md` 再 `Drive.upload` 一次）、`copyto` 回 rc=0＋`b"\xff"` 到 stderr（包裝腳本把其餘參數照舊交給真 fake，檔案才會真的落地）→ `Drive.upload` 正常返回、假 Drive 上有那個檔、`push_mirror` 不丟 | 是（今天 `UnicodeDecodeError`） |
| T-17 | C-9／C-18：rc=0、stderr 解不開 → purge 成功 | 兩個 ULID 入佇列、`purge` 回 rc=0＋`b"\xff"` 到 stderr → `process_trash_queue` 正常返回；2 次 purge、兩個佇列檔都不在了、Drive 上兩個資料夾都不在、沒有「移到 Drive 垃圾桶失敗」（v1 的 T-9 在 v2 翻轉成這一格） | 是（今天 `UnicodeDecodeError`） |

**不另外重寫的**：`tests/unit/test_bulk_download.py::test_a_failed_bulk_download_falls_back_to_one_copyto_per_session`（`download_many` 的 `except StoreError` 已經釘住；C-12(b) 只換了例外來源）、`tests/unit/test_segment_write.py:1168` 的三個 `_push_*` unreadable 測試（壞 JSON 的接縫仍真實，C-12(a) 的 StoreError 語意相同）、`tests/unit/test_unreadable_listing_633.py` 的 T-5～T-17（#633 的邊界與呼叫端，本單不改）。

### 6.2 會受影響的既有測試（要改的；「不會失敗但接縫已不真實」的也要改）

1. `tests/unit/test_unreadable_listing_633.py::test_t4b_a_run_that_cannot_be_decoded_is_not_this_tickets_error`（`:147-153`）：**改**。它替換 `_run` 丟 `UnicodeDecodeError` 並斷言 `list_sessions` 也丟——#634 之後那條路不存在（`_run` 自己轉）。改成真的位元組（`cat b"\xff"`）→ `StoreError`，並把 docstring 指向 #634（C-1／C-4）。它在今天會**繼續綠**（替身讓 `_run` 的整個方法被換掉），所以不能靠它發現退回。
2. `tests/unit/test_continue_directed_look.py::test_c7_unreadable_response`（`:230-250`）的 `NON_UTF8` 參數：**改**。替身丟 `UnicodeDecodeError` 是 #607 的接縫；#634 之後 `seen_current` 的 `except` 已刪，這一格會讓 `UnicodeDecodeError` 直接穿出（紅）。改成真的位元組（走 T-7，放在新檔），期望與其他壞輸出同一個警告；`if output is NON_UTF8` 的分支（`:248-249`）刪掉。
3. `tests/unit/test_list_one_607.py:52-54` 的 `NON_UTF8` 常數與註解（「`_run` raises UnicodeDecodeError, which list_one does not turn into StoreError」）：**改**。常數只被上一條用到，跟著刪；註解改成指 C-1。**同一件事：`tests/unit/test_continue_directed_look.py:7` 的 `from test_list_one_607 import NON_UTF8, UNREADABLE` 要同時改成只 import `UNREADABLE`**——不改這行，刪常數會讓整個檔案 ImportError（L-1）。
4. `tests/unit/test_lost_in_cloud_608.py::test_lost_in_cloud_bootstrap_unreadable_is_false`（`:138`）：**不動**（JSON 讀不懂，C-4 保留這個答案；原型裡仍綠）。
5. `tests/unit/test_really_gone_public_624.py`、`tests/unit/test_list_one_607.py` 的其他測試、`tests/unit/test_segment_write.py` 的三個 `_push_*` 測試、`tests/unit/test_bulk_download.py`：**不動**（原型裡仍綠；6.3）。
6. 全樹沒有其他測試餵非 UTF-8 的 rclone 輸出（`grep -rn UnicodeDecode tests/` 的其餘命中都是本機檔案的讀取：`test_store_raw_copy.py`、`test_store.py:585`、`test_store_more.py:85`、`test_agent_claude_stream.py`、`test_tui.py:2911`、`test_continue_start_child.py`）。

### 6.3 副本原型的結果（形狀驗證，不是實作 PR 的測試）

- 副本 `/tmp/opencode/rev634-v2`（`rsync` 整個 repo、不含 `.git`／`.venv`；`agora.__file__` 指向副本）。
  - **套了什麼**：3.1 的 `_run`（bytes 模式，含 `_UNREADABLE_REPLY`）＋1.2 第 2 點的 `seen_current` 刪 `except`；其餘一個字都沒改。
  - **13 個探針 passed**（探針檔在 `/tmp/opencode/probe-634-v2/`，不進 repo；每個探針都先 assert `Paths.from_env()`、`HOME`、`TMPDIR` 在暫存目錄底下）：P1 rc=0 壞 stdout → `StoreError(None)`、訊息逐字、`__cause__` None；P2 壞在 JSON 字串裡 → 同上；P3／P3b rc=0 壞 stderr → 成功（`_run` 回 `"[]"`、`list_sessions()` 回 `{}`）；P4（三格）rc=3 壞 stderr → `StoreError(None)`、`failed`、`really_gone` False；P5 rc=3 可讀 → `gone`、`returncode=3`；P6 rc=1 可讀 → `returncode=1`；P7 rc=1 壞 stdout → `StoreError(None)`；P8 rc=0 壞 stderr 的 `copyto` → 成功、假 Drive 上有檔；P9 先吐壞位元組再卡住 → 逾時的 `StoreError`（不是 C-1）；P10 失敗訊息的 stderr 尾段保留 `\r`。
  - **既有測試**：`test_unreadable_listing_633.py`／`test_continue_directed_look.py`／`test_list_one_607.py`／`test_lost_in_cloud_608.py`／`test_really_gone_public_624.py` **223 passed、1 failed**——唯一紅的是 `test_c7_unreadable_response[NON_UTF8]`（6.2 第 2 條要換的那一格）；`test_store.py`／`test_store_more.py`／`test_cache.py`／`test_upload_batch.py` **208 passed**；`test_directed_confirm.py`／`test_sync_missing_looks.py`／`test_background.py`／`test_migrate_inventory.py`／`test_bulk_download.py`／`test_segment_write.py` **197 passed**；`test_continue_harness.py`／`test_continue_headless.py`／`test_continue_start_child.py`／`test_continue_round_child.py`／`test_cli.py`／`test_cli_sync.py` **377 passed**。合計 **1005 passed、1 failed（預期）**。
- **沒跑**：完整 `tests/unit`、integration、真 Drive、macOS（第 11 節）。

### 6.4 驗收

實作 PR 跑：新的 `tests/unit/test_undecodable_reply_634.py`（T-1～T-17，含 T-12b）、改過的 6.2 第 1～3 條、再跑**完整** `tests/unit`（不只相關檔）。驗收門檻（哪些必過、integration 要不要）由 PM 定；integration 與真 Drive 沒有在本設計驗。

## 7. 架構清單（給非作者審查者）

1. **模組切割**：`store.Drive._run` 的錯誤轉換（bytes 模式＋兩個流各自的嚴格度）＋`seen_current` 死碼刪除＋三處 docstring／註解；新增一個模組私有常數。沒有新模組、新設定、新狀態檔、新公開名（對照第 1.2 節的範圍句）。
2. **介面**：`_run` 的簽名與成功回傳不變；`StoreError` 的型別與 `returncode` 語意不變（沒有答案＝`None`）；「不在」仍只有 rc=3／`directory not found`（C-2）；`list_one`／三個列表方法的訊息與 `try` 範圍不動（C-5）。
3. **依賴方向**：不變；沒有新 import；沒有環。
4. **SOLID**：S——讀取失敗的轉換在 `_run`、刪除判定在呼叫端；O——新呼叫端只知道 `StoreError`；L／I——沒有新介面；D——不適用。
5. **順序與 C-3 縫**：先解碼 stdout、再看 rc、rc≠0 才嚴格解碼 stderr（3.1）；C-1／C-3 把「解不開＝沒有答案」寫成契約，訊息不含輸出與 `directory not found`；一般 rc≠0 的 `returncode` 不動（C-2）。三格測試：T-1～T-4。
6. **非對稱嚴格度**：stdout 一律嚴格、rc=0 的 stderr 不讀、rc≠0 的 stderr 嚴格（C-1、C-3、C-18）；這是 J-634-4 的形狀，7 種 stdout／stderr／rc 的組合在 §5 的表都有結論。
7. **編碼**：`.decode("utf-8")` 明示（3.2）；測試用真的位元組，不靠 locale（6.1 的接縫）。
8. **死碼**：`seen_current` 的 `except` 與 docstring 刪（3.3、C-7、C-17；#607 J-11 的兌現）；`cli._lost_in_cloud`／`cache._fresh_drive` 的 `except ValueError` 留（bootstrap 的 JSON，C-4／C-10）；只有 `cli._lost_in_cloud` 的 docstring／註解不再提解碼（C-17；`cache._fresh_drive` 沒有那樣的註解，`cache.py` 不動）。
9. **範圍外的子行程**：`tui.py:2281`、`tui_sync.py:84`、`agents/opencode.py:898`、`agents/claude.py:1152`、`orphan_guard.py:85`／`:103`、**`tui.py:754-755`**（R-4；最後一個是 rclone 但不經 `_run`，J-634-3 不開單）。
10. **呼叫端**：第 2.2 節 15 列與 2.3 節 (A)～(P) 共 16 列，每列都有結論；沒有一個呼叫端要改程式（C-5～C-15）。
11. **不重做已定的行為**：#607 的 `list_one`（C-2 的訊息與嚴格度）、#633 的三個列表方法（含 0 位元組）、#610／#613／#640 的 `_local_ahead`／`waiting_ulids`／`.tmp-` 都沒有改。
12. **主 spec**：10.1 的判斷（不改；J-634-1）與 10.2 的說明。

## 8. 風險與未決

| # | 風險 | 處置／誰決定 |
|---|---|---|
| R-1 | 真正不在的資料夾（rc=3）若 stderr 恰有非法位元組，會一直是 `failed`／`False`：缺失標記不動、`--not-exist-delete` 不刪、垃圾桶佇列的該筆留著，直到回應恢復可讀 | 這是「讀不懂＝沒有定論」的代價；方向安全（不對讀不懂的回應下不可逆的結論）。T-3、T-9 釘住；不是資料遺失，是延後。 |
| R-2 | **可重現的壞位元組會不會永久停滯？** 分三種：<br>(a) **rc=0＋壞 stderr**：不會。C-18 不讀 stderr，所以成功的讀取與 copy／purge 照算成功（T-2、T-16、T-17）；v1 的「成功被當失敗、每輪重試」在 v2 不存在。<br>(b) **rc=0＋壞 stdout**：會，而且是無條件的（stdout 是答案通道）。讀取本來就該失敗（沒有答案）；寫入（`copyto`／`copy`／`purge`／`mkdir`）會一直重試：`purge` 會收斂——下一次由 `delete_session` 的列表＋定向查詢路徑（§2.3 (H)）看到資料夾不在 → 「當成刪掉」、佇列清掉（**未單獨測**；T-9 是 rc=3＋壞 stderr，不是這一格），`copy` 會留在 outbox（本機資料不動、每輪重試、stderr 有「session.md 沒傳好」），沒有資料遺失、但那一筆上不去。<br>(c) **rc≠0＋壞 stderr（或壞 stdout）**：會停在那一個判斷上（R-1）：`sync` 離線、`pull`／`push` 該批次失敗、垃圾桶那一筆留著、缺失標記不動。 | 接受，這是 PM J-634-4 的「stdout 嚴格、rc≠0 保守」的直接代價；(b) 的寫入停滯與 (c) 都由「rclone 的輸出恢復可解碼」解除，且都不刪資料。若要把 (b) 的寫入也放寬（例如寫入指令不看 stdout），那就要引入 C-18 的鏡像規則並逐指令挑——本設計不採（3.4 的 I）。 |
| R-3 | 真的 rclone 何時會輸出非 UTF-8 位元組沒有資料（只有推論：檔名或錯誤訊息帶了非 UTF-8 的位元組；`lsjson` 是 JSON，理論上一定是 UTF-8） | 未驗（第 11 節）；本單的規則在「發生時」把整輪中斷變成既有失敗語意，不依賴它常不常發生。 |
| R-4 | 其他 `text=True` 的子行程（`agents/claude.py:1152`、`orphan_guard.py:85`／`:103`）有同樣的例外型別問題；**`tui.py:754-755` 的 `rclone config create` 是 rclone 但不經 `_run`**（不是 Drive 轉接層），解碼失敗會在 `for line in proc.stdout`（`:756`）穿出授權流程 | 不在本單（錯誤型別與接手處不同；J-634-2 已裁：不另開 d）。`tui.py:754-755` 依 J-634-3 裁 (b)：不納入本單、**不開單**——互動授權流程、失敗後使用者重試即可；J-634-3 未見資料風險。要處理時另案。 |
| R-5 | `seen_current` 刪掉 `except` 之後，若未來有人在 `_directed_look` 裡引入 `ValueError`，`continue` 會直接失敗而不是完整同步 | 有意的（失敗要響）；`_directed_look` 的例外集合由 C-8 的 docstring 寫明；T-7 釘住現在的行為。 |
| R-6 | 主 spec 要不要補「解碼」字樣 | J-634-1 已裁：不改（10.2）。 |
| R-7 | bytes 模式帶來的三個可觀察差異：失敗訊息裡的 stderr 尾段不再做 universal-newline 轉換（`\r` 可能留在訊息裡）；「先吐壞位元組再卡住」的子行程從 `UnicodeDecodeError` 變成逾時的 `StoreError`；**解碼不再依行程 locale**（`text=True` 不寫 `encoding` 時用行程 locale，改後固定 `.decode("utf-8")`）——非 UTF-8 的 locale 下，原本不丟例外、可能把 UTF-8 的名稱解成亂碼，改後是正確解碼或 `StoreError` | 三者都不是判斷的改變（訊息外觀／同一個 `returncode=None` 的失敗／locale 一項方向是改善）；探針 P9、P10 釘住前兩者；locale 一項沒有在非 UTF-8 locale 下實測（第 11 節），由明示 `.decode("utf-8")` 的程式與開頭第 4 點釘住；3.2 寫明。 |

沒有其他未決。

## 9. 範圍與 PR 切分

**一個實作 PR**（改動小、各處互相依賴：`_run` 轉了之後 `seen_current` 的 `except` 才死、測試接縫才要換）。

要改的（**與 1.2 逐字相同**）：

1. `src/agora/store.py` 的 `Drive._run`：`subprocess.run` 改成抓 bytes（`capture_output=True`，不帶 `text`／`encoding`）；stdout 一律 `decode("utf-8")`，`UnicodeDecodeError` → `StoreError(_UNREADABLE_REPLY)`；`returncode != 0` 時 stderr 也 `decode("utf-8")`，`UnicodeDecodeError` → 同一個 `StoreError`（`returncode=None`）；`returncode == 0` 時不讀 stderr。新增模組私有常數 `_UNREADABLE_REPLY`（C-1～C-3、C-18）。
2. `src/agora/store.py` 的 `seen_current`：刪掉只包 `_directed_look` 的 `except (ValueError, TypeError, KeyError, AttributeError)`，改成直接呼叫；docstring（`:1783-1786`，含「The `except` below still catches…」那句）同步（C-7）。
3. `src/agora/store.py` 的 `really_gone`（`:1860-1868` 的 Raises）與 `_directed_look`（`:1742-1757`）docstring：拿掉「解碼失敗」這個例外來源，寫明 `_run` 的解碼失敗是 `StoreError`＝`failed`（C-4、C-8）。
4. `src/agora/cli.py` 的 `_lost_in_cloud` docstring 與 `:349-353` 的 `except`／註解：`except` **保留**（bootstrap 的 JSON 讀不懂），刪掉「非 UTF-8 輸出」這個來源（C-10）。
5. 測試：新檔 `tests/unit/test_undecodable_reply_634.py`（6.1）；改 `tests/unit/test_unreadable_listing_633.py::test_t4b_a_run_that_cannot_be_decoded_is_not_this_tickets_error`；改 `tests/unit/test_continue_directed_look.py::test_c7_unreadable_response` 的 `NON_UTF8` 參數、它的 import（`:7`）與 `tests/unit/test_list_one_607.py:52-54` 的 `NON_UTF8` 常數／註解（6.2）。

- **不改**：`cache.py`、`background.py`、`migrate.py`、`agents/`、`tui.py`、`openspec/`、主 spec。
- **不切**：轉換與死碼刪除在同一個 PR；分開會留一段「`_run` 已經丟 `StoreError`、`seen_current` 的 `except` 還在」的中間狀態，那不會比現況糟，但只會讓兩個 PR 都要重跑同一組測試。

實作 PR 的結構審（本席）對照：C-1～C-18、`_run` 的例外順序與兩個流的嚴格度、訊息逐字、`seen_current` 的 `except` 真的沒有了、`cli.py` 只有 docstring／註解、沒有新公開名、6.2 的三條測試真的換成真的位元組（不是替身丟例外）。

## 10. 決策與主 spec

### 10.1 D-53（提案，隨本設計）

完整的一列在 `docs/architecture/decisions.md` 的 D-53（v3）。摘要：

- `Drive._run` 是解碼的邊界，**bytes 模式**：stdout 一律 `decode("utf-8")`，解不開 → `StoreError`（`returncode=None`、固定訊息、不含輸出與 `directory not found`、`from None`）。
- **兩個流的嚴格度不同**：rc=0 時 stderr 不讀（成功的讀取與 copy／purge 不因 stderr 壞字失敗）；rc≠0 時 stderr 也要嚴格，解不開＝`StoreError(None)`＝沒有答案（rc=3＋非法 stderr 不是 `gone`）。一般 rc≠0 的 `returncode` 照舊（C-2）。
- `folder_id()` 的 bootstrap 解碼失敗走 `StoreError`；bootstrap 的 **JSON** 讀不懂照舊（#607 C-5）。
- `seen_current` 的 `except (ValueError, TypeError, KeyError, AttributeError)` **刪除**（#607 J-11 的兌現）與 docstring 同步；`cli._lost_in_cloud` 與 `cache._fresh_drive` 的 `except ValueError` **保留**（JSON）。
- 呼叫端都不改程式（15 個 `_run` 點、16 個接手處）；`tui.py:754-755` 的 rclone 授權依 J-634-3 不納入、不開單。
- 主 spec 不改（J-634-1）。
- 一個實作 PR（`store.py`＋`cli.py` 註解＋新測試＋三處既有測試換接縫）。

### 10.2 主 spec（J-634-1：不改）

`openspec/specs/local-first-writes/spec.md:65` 已經有兩句涵蓋解碼失敗：

> **逾時／其他錯誤／權限／空結果／退出碼非 0／退出碼 0 但輸出讀不懂（不是檔案清單）** MUST 當成「不確定」…
>
> **listing 的退出碼是 0 但輸出讀不懂（不是一整個 `sessions/` 的清單）的，同樣 MUST 整批不做刪除判定**（全部留在 outbox）。

- rc=0 的解碼失敗是「輸出讀不懂」；rc≠0 的解碼失敗是「退出碼非 0」——兩句都落在「不確定」。rc=0 的壞 stderr 在 v2 不算失敗，所以也沒有「不確定」要寫。
- J-634-1 已裁不改；若日後要更明確，最小的一句是在「退出碼 0 但輸出讀不懂（不是檔案清單）」的括號裡加「（含不是可解碼的文字）」，同一句也加在 listing 那句——由 PM 另案決定，不在本單。

## 11. 沒驗到的

- 真的 rclone 會不會、什麼時候輸出非 UTF-8 的位元組（R-3）：本設計只用假 rclone 的包裝腳本與副本原型；真 Drive 沒有重現。
- `seen_current` 的 `except` 刪除：副本刪了，6.3 列出的單元檔有跑，但**完整** `tests/unit` 沒跑。
- 完整 `tests/unit`、integration、真的 `continue`／`delete`／`push` 流程、macOS。
- 實作後的測試（設計沒有改 repo 的程式；T-1～T-17 的「重現」是讀碼＋原型的推論，不是修好後的測試；6.3 的 13 個探針是形狀驗證）。
- bytes 模式在 macOS 上的行為（沒有 macOS 可驗；`subprocess` 與 `bytes.decode` 都是 stdlib 的跨平台路徑，但沒有實測）。
- 非 UTF-8 的行程 locale（R-7 的第三個差異）：沒有實測；程式改成明示 `.decode("utf-8")` 之後，這一項不再取決於環境。

## 12. 版本

| 版本 | 內容 |
|---|---|
| v1 | 初稿：`_run` 為邊界（`text=True, encoding="utf-8"`、解碼失敗→`StoreError(None)`）、15 個呼叫點與 14 個接手處的完整表、C-1～C-17、T-1～T-15、`seen_current` 死碼刪除、D-53、一個 PR |
| v2 | 依 RULINGS-634 與 REPORT-634-design-review：J-634-4（M-2）改成非對稱嚴格度的 bytes 模式（3.1／3.2 重寫、C-1／C-3 改寫、新增 C-18、T-2 翻轉、新增 T-16／T-17／T-12b、R-2 重寫、新增 R-7）；M-1 補 (O)／(P) 與 (N) 的 `_push_session_md_only`（接手處 14→16）；M-3／J-634-3 把 `tui.py:754-755` 寫進 R-4 與 2.5；L-1（`:7` 的 import）、L-2（overview 的提案語氣）、L-3（`seen_current` docstring）、L-4（T-9 的 fake 分派）全修。原型改在 `/tmp/opencode/rev634-v2`（13 個探針；既有測試 1005 passed、1 failed＝預期的那一格） |
| v3 | 依 RULINGS-634 的 J-634-5（第 2 輪限縮確認：無高、中 1、低 5）：N-1（`cache._fresh_drive` 的註解要求拿掉；它只剩程式）、L-a（四處行號，先讀 `src` 確認）、L-b（R-2(b) 的交叉引用改成 §2.3 (H)）、L-c（R-7 補 locale 差異，3.2 同步「三個」）、L-d（`really_gone` 的五個呼叫端一行）、L-e（「兩個既有測試」改「三處」）全修（0.1）。**只有文字**：範圍、契約編號（C-1～C-18）、測試策略（T-1～T-17）都沒有動；沒有重跑原型（6.3 是 v2 的程式形狀） |
