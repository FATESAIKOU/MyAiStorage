# #633：整份 `sessions/` 列表讀不懂時，一律是查詢失敗（設計 v2）

- 單：#633（d，架構師必經）。設計由架構師寫（**作者模式**）：架構師不審自己的設計，要由另一位模型照第 9 節的架構清單審過才算核准。
- 依據的程式現況：main `e002424`。**行號以這個 commit 為準**；引用的程式原樣照抄，省略處用 `…`。
- 版本：**v2**（2026-11-30）。狀態：設計提案，等非作者確認（只驗已修＋diff，不再整份重審）。
- 寫法：讀碼（`grep src/agora`，呼叫端全部列出）＋ v1 的探針（團隊目錄的 `EVIDENCE-633-probe.py`，假 rclone）＋ **v2 的副本原型**（`/tmp/opencode/rev633-v2`，照 3.1 的形狀改 `store.py`；11 個探針 passed，既有單元檔的結果見 6.4）。沒有連真的 Drive，沒有 macOS，沒有跑完整 `tests/unit`、integration。
- **v2 相對 v1**（對照 `REPORT-633-design-review.md`；逐條處置在 `REPORT-633-arch-fix.md`）：
  - **H-1**：0 位元組是讀不懂，不是空列表；`json.loads(out or "[]")` 改成 `json.loads(out)`；真的 `[]` 仍回空結果（3.1、3.2、C-1、C-6、T-1、T-1b）。
  - **M-1**：呼叫端表補 `search --strict`（2.2 第 2 列）；同步補 T-17（C-7）。
  - **M-2**：套用 J-633-1…4（主 spec 一句、T-16 列入驗收、R-4／R-5 不做、3.3 不收緊）；D-52 與 overview 同步（第 10 節、§8）。
  - **M-3**：三個列表方法與 `list_one` **不共用 reader、不共用訊息**，理由在 3.1；R-8 由同一個整份列表讀取入口處理（3.1、4、R-8）。
  - **L-1**：2.2 第 14 列改成「`StoreError`／`ValueError` 已接；`folder_id()` bootstrap 的 `KeyError`／`TypeError` 照舊」。
  - **L-2**：重複的鍵（同一路徑、同一 ULID、同一 `Name`）後者勝出，不算讀不懂；理由在 3.3。
  - **L-3**：真的 `[]` 的語意寫進 3.2／C-1／C-6，並加 T-1b。
  - **L-4**：C-5(b) 的界線加 T-4b（`_run` 的 `UnicodeDecodeError` 照舊穿出）。
  - **L-5**：R-7 改成 `_recreated_by_us` 只做一次定向查詢（不是兩次列表）。
  - **L-6**：6.2 改成「釘住行為的檔」並要求跑完整 `tests/unit`。
  - **L-7**：6.1 註明新測試檔第一行 `import _guard`。
  - **L-8**：C-2 的 `_Listing` 屬性寫法修正。
- 結論先講：
  1. **邊界放在三個列表方法的「讀回應」處**：`Drive.list_sessions`（`store.py:634-647`）、`Drive.list_sessions_with_ids`（`:649-672`）、`Drive.folder_ids`（`:674-678`）。這與 #607 的 `list_one` 是同一個**位置**；**不共用 reader、不共用訊息**（3.1）。rc=0 但回應不是它讀的形狀 → `StoreError`（`returncode is None`、固定訊息）。`_run` 與「`directory not found` → `None`」的既有分支不動。
  2. **只加一個明確的形狀檢查：解析結果必須是 JSON list。** 這是「內容壞、今天不丟例外、卻被讀成別的東西」的形狀：`{}` 迭代成空 → 被讀成「Drive 什麼都沒有」。**0 位元組同類**（H-1）：今天 `out or "[]"` 先把它變成 `"[]"`，也走成空列表；v2 讓 `json.loads("")` 自己丟 `JSONDecodeError`，同樣轉成 `StoreError`。真的 `[]` 才是空結果。探針顯示 `{}`／`""` 會讓 `sync` 把本機每一筆都當缺失候選、`_lost_in_cloud` 回 `True`（說已刪）、`pull --not-exist-delete` 在 root 設錯時刪掉本機副本（v1 探針；H-1 的 0 位元組版本由審查者的副本驗過，v2 原型也重跑）。這正是 V6「未查、逾時、查詢失敗不是刪除證據」要擋的。
  3. **其餘「讀不懂」的判定不擴大**：只收斂兩類：讀的動作丟 `ValueError`／`TypeError`／`KeyError`／`AttributeError`／`RecursionError` 這五種例外，或解析結果不是 JSON list（含 0 位元組、`{}`）；`_md5` 的寬鬆值域（#607 J-7／D-48）、`IsDir`／`ID`／`ModTime` 的型別、重複的鍵都不做新檢查（3.3）。要更嚴格是另一張 d（R-7、R-10），本單不開。
  4. **所有呼叫端都不改程式**：既有的 `except StoreError` 分支正好是「沒有定論」的語意。唯一要改的是 `upload_batch` 確認階段的一句話：現在 StoreError 會走到「`listed=False`」那條，句子卻說「Drive 上沒有 sessions/」——要分成 StoreError 與 `None` 兩句（C-14）。一個實作 PR：`store.py` ＋ 新測試檔 ＋ 主 spec 一句（J-633-1）。
  5. **同步不誤判（C-7）**：`sync` 在 `remote = remote or {}`、缺失確認、`_trim_staging`、`unfinished.json`、`last-sync` 之前就返回；標記、游標、staging 都不動。`{}`／`""` 的洞由第 2 點關掉。
  6. **垃圾桶佇列不再被擋（C-10）**：`delete_session` 既有的 nested `except StoreError: raise` 會把它變成 `StoreError`，`process_trash_queue` 的 per-ULID `except store.StoreError` 接住、印一行、下一筆照做。今天 `ValueError` 穿出，`for` 迴圈中斷（v1 探針：只 purge 1 個，兩個都留在佇列）。
  7. **#607／#610／#613／#640 已定的行為不重做**：`list_one`、`really_gone`、`_directed_look`、`waiting_ulids`、`_local_ahead`、`outbox_folders` 都沒有改；`list_one` 的 0 位元組是已知限制（3.1、R-9），本單不動。
  8. **主 spec 補一句（J-633-1）**：在 `local-first-writes` 的「listing 本身」那句後面，逐字見 10.2；由實作 PR 一起改。

## 1. 問題與範圍

### 1.1 issue 的前提與本樹的實際

issue 寫「`delete_session` 先呼叫整份列表」。在這個 commit，`delete_session` 只在 **purge 失敗之後**才呼叫 `list_sessions`（`store.py:3616-3622`，原樣）：

```python
    try:
        drive._run("purge", f"gdrive:sessions/{ulid}")
    except StoreError as purge_error:
        try:
            remote = drive.list_sessions()
        except StoreError:
            raise          # cannot tell what happened: the purge failure stands
```

所以「垃圾桶佇列一筆壞就擋後面全部」的觸發是：**這一筆 purge 失敗、接著整份列表讀不懂**。症狀與 issue 描述相同（`ValueError` 穿出 `delete_session`，`process_trash_queue` 的 `except store.StoreError` 接不到，`for` 迴圈中斷），只是觸發點是 purge 失敗的那一筆。v1 探針的 `PURGES: 1` 重現。

### 1.2 範圍

**要動的**：`store.py` 的三個列表方法（第 3 節）、`upload_batch` 確認階段的一句話（C-14）、新測試檔、`openspec/specs/local-first-writes/spec.md` 的一句（J-633-1，10.2）。

**不動的**：
- `Drive.list_one`／`_directed_look`／`really_gone`／`seen_current`（#607、#624）。`list_one` 的 `json.loads(out or "[]")`（`store.py:692`）與 0 位元組行為不在本單改（3.1、R-9）。
- `_run` 的解碼失敗（非 UTF-8 的 `UnicodeDecodeError`）：那是 #634，會擴到所有 rclone 呼叫（含 `folder_id()` 的 bootstrap）；本單的轉換只包「讀回應」，不包 `_run`（C-5）。
- `folder_id()` 的 bootstrap（設定檔與根目錄列表，`store.py:611-632`）：不是 `sessions/` 列表；#607 C-5／J-6 明確把它留給呼叫端的 `except`，`test_lost_in_cloud_608.py:139` 釘住這個答案（2.4）。
- `_fresh_drive` 的根目錄列表（`cache.py:388-397`）：它已經自己把 `StoreError`／`ValueError` 轉成拒絕（2.2 第 14 列）；`folder_id()` bootstrap 的 `KeyError`／`TypeError` 不在它的 `except` 裡，照舊穿出（L-1）。
- `_md5` 的寬鬆值域、`IsDir`／`ID`／`ModTime` 的型別、重複的鍵（第 3.3 節）。
- `agents/*.list_sessions`（agent adapter 的 API，不是 `Drive`）。

## 2. 現況（讀碼＋探針）

### 2.1 三個方法的讀法與今天會丟的例外

`list_sessions`（`store.py:634-647`，原樣）：

```python
    def list_sessions(self) -> dict[str, dict[str, str]] | None:
        """{ulid: {file name: md5}} in one recursive listing; None if sessions/ is missing."""
        try:
            out = self._run("lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash", "--files-only")
        except StoreError as e:
            if "directory not found" in str(e):
                return None
            raise
        found: dict[str, dict[str, str]] = {}
        for entry in json.loads(out or "[]"):
            parts = entry["Path"].split("/")
            if len(parts) == 2:
                found.setdefault(parts[0], {})[parts[1]] = _md5(entry)
        return found
```

`list_sessions_with_ids`（`:649-672`）多讀 `IsDir`／`ID`／`ModTime`；`folder_ids`（`:674-678`）是 `lsjson gdrive:sessions --dirs-only`，讀 `Name`／`ID`：

```python
        found = _Listing()
        for entry in json.loads(out or "[]"):
            parts = entry["Path"].split("/")
            if entry.get("IsDir"):
                if len(parts) == 1 and entry.get("ID"):
                    found.ids[parts[0]] = entry["ID"]
            elif len(parts) == 2:
                found.setdefault(parts[0], {})[parts[1]] = _md5(entry)
                if entry.get("ModTime"):
                    found.mtimes.setdefault(parts[0], {})[parts[1]] = entry["ModTime"]
        return found
```

```python
    def folder_ids(self) -> dict[str, str]:
        out = self._run("lsjson", "gdrive:sessions", "--dirs-only")
        return {e["Name"]: e["ID"] for e in json.loads(out or "[]") if e.get("ID")}
```

今天 rc=0 但內容壞時，三個方法丟的是：

| 回應形狀 | 今天的例外／結果 | 附註 |
|---|---|---|
| **0 位元組**（rc=0、stdout 恰為 `""`） | `out or "[]"` → `"[]"` → **正常回傳空結果**（`{}`／空 `_Listing`） | **H-1**：`isinstance(list)` 攔不到；完全空才會漏，只有空白字元已經是 `JSONDecodeError` |
| 不是 JSON（`<html>…`、空以外的垃圾） | `json.JSONDecodeError`（`ValueError`） | v1 探針 2.3 第 1 行 |
| JSON 不是 list（`{}`、字串、數字、`null`） | `{}` **不丟**，迭代成空 → `{}`／空 `_Listing`；其他形狀迭代後多半丟 `TypeError` | 探針 2.3 的 `GOT: {}`／`GOT: {} IDS: {}` |
| 元素不是 dict（`[1]`、`["x"]`） | `TypeError`（`entry["Path"]`） | |
| 元素缺 `Path`（`[{"Name":"x"}]`） | `KeyError` | |
| `Path` 不是字串 | `AttributeError`（`.split`） | |
| `Hashes` 是 **truthy** 但不是 dict（`"x"`、`[1]`、`5`） | `AttributeError`（`_md5` 的 `.get`） | `_md5` 用 `(entry.get("Hashes") or {})`；falsy 的 `[]`／`0`／`""`／`false` 被吞掉、回 `""`（與 `list_one` 不同；3.3 保留） |
| `folder_ids` 的元素有 `ID` 但缺 `Name` | `KeyError` | 探針 2.3 的 `TYPE: KeyError MSG: 'Name'` |
| 深巢狀 JSON | `RecursionError` | 與 `list_one` 相同 |
| 同一路徑出現兩次 | **後者覆蓋前者，不丟例外** | L-2；3.3 決定接受，不升級成讀不懂 |

這些例外（除了 0 位元組與 `{}`）都不是 `StoreError`，所以會穿過只接 `StoreError` 的呼叫端。

### 2.2 呼叫端逐一（`grep src/agora`；這是唯一一份完整清單）

「今天遇到壞列表」指 2.1 的例外與 0 位元組；表中寫「例外穿出」的是會丟例外的形狀。`{}`／`""` 不會丟例外，今天被讀成空列表（後果彙總在 2.3）；各列有 destructive 後果的地方另註。「結論」的「不改」＝程式不動、行為隨邊界改變。

| # | 呼叫端（檔案:行） | 今天遇到壞列表 | 後果（今天） | 結論 |
|---|---|---|---|---|
| 1 | `store.sync`（`store.py:3406-3413`） | 非 JSON 等例外穿出 `sync`；`{}`／`""` 不丟，被讀成空列表 | 例外：整條指令「非預期的錯誤」（`cli.py:3419-3423`）；`{}`／`""`：當成完整列表，本機每一筆都變缺失候選（v1 探針 `LOOKS: 2`） | **不改**（行為改變）：既有 `except StoreError` 走「離線，改查本機索引」；`strict=True` 依 D-3 變成 `StoreError`。標記、游標、staging、`unfinished.json`、`last-sync` 都不動（C-7） |
| 2 | `cli.cmd_search --strict`（`cli.py:487-488`，呼叫點在 `cmd_search`） | 非 JSON／0 位元組 → 例外穿出 `sync`；`{}` → 不丟，被讀成空雲端 | 非 JSON／0 位元組：`main` 的 `except Exception`（`cli.py:3419-3423`）→「非預期的錯誤」exit 2；`{}`：不報錯，`sync` 照常回索引（與 2.1 的洞同型） | **不改程式**（行為改變）：`strict=True` 讓 `sync` 拋 `StoreError`，`main` 的 `except (h.HeaderError, store.StoreError, AgentError)`（`cli.py:3406-3408`）→ C-4 訊息、exit 2、stdout 沒有結果（C-7、T-17） |
| 3 | `store.delete_session`（`store.py:3616-3622`） | 例外穿出 `delete_session` | `process_trash_queue` 的 `except store.StoreError`（`background.py:73`）接不到 → `for` 迴圈中斷，**排在後面的 ULID 全部卡住**；佇列檔都不刪 | **不改**：既有 nested `except StoreError: raise` 讓它變成 `StoreError`，佇列接住、下一筆照做（C-10） |
| 4 | `cli._lost_in_cloud`（`cli.py:351-358`） | 例外穿出 `_lost_in_cloud`；`{}`／`""` → 回 `True`（說已刪） | `_refuse_if_gone`（`continue`／`edit`）變「非預期的錯誤」；`_write_target`（最後寫回，`cli.py:1475`）的例外由 `_final_write` 的 `except Exception` 還原 pending 後重拋；`{}`／`""` 是 2.3 的 `ANSWER: True` | **不改**：既有 `except store.StoreError: return False`＝不知道≠刪除（C-9） |
| 5 | `migrate._listing`（`migrate.py:474-479`） | 例外穿出 `_listing` | `cmd_migrate` 接 `MigrateError`（`cli.py:3315`）與 `StoreError`（`cli.py:3318`）；今天只有非 `StoreError` 的例外是「非預期錯誤」 | **不改**：既有 `except store.StoreError` → `MigrateError("列不出 Drive 的檔案：…")`（C-13） |
| 6 | `store.upload_batch` 第一次列表（`store.py:2374-2381`） | 例外穿出 `upload_batch` | 上傳程序死；下一個指令再起、再死；一筆壞列表擋住 outbox 全部 | **不改**：`_listing_with_md5` 把 `StoreError` 當值回傳，既有 `isinstance(remote, StoreError)` 分支讓更新留在 outbox，新 id 照送（C-12） |
| 7 | `store.upload_batch` 第二次列表（`store.py:2424-2434`） | 同上（複製前） | 同上 | **不改**：同一個分支 |
| 8 | `store.upload_batch` 確認列表（`store.py:2572-2586`） | 例外穿出 `upload_batch` | 段與 `session.md` 已送出、outbox 沒清；下一輪同一筆再撞 | **改字樣**：`listed=False` 已讓全部留在 outbox；但句子說「Drive 上沒有 sessions/ 可以確認」，對 `StoreError` 是錯的；分開一句（C-14、T-10） |
| 9 | `store._ids_of` → `store.folder_ids`（`store.py:1645-1658`；呼叫點 `:2465`、`:2601`） | `KeyError`／`AttributeError` 穿出 `_ids_of` | `upload_batch` 可能在複製**之前**（`ids_before`）或**之後**（`ids_after`）才炸；之後的那次讓這一輪停在半路，下一輪又走到同一處，上傳卡住 | **不改**：既有 `except StoreError` 說「補查資料夾 ID 失敗」、`extra={}`；拿不到 ID 的更新走既有的 fail-closed（「拿不到資料夾 ID…留在 outbox」／「確認時拿不到資料夾 ID…」）（C-12） |
| 10 | `cache.pull` 批次列表（`cache.py:167-169`） | 非 JSON：第 1 個 agora id「拉不到：Expecting value…」；`remote` 停在 `None`（`:155`），**後面每個 id 被讀成「Drive 沒有 sessions/」**；`{}`／`""`：每個 id 被讀成「雲端沒有」 | v1 探針：兩個 id → `(1, 1)`，第 2 個印「雲端沒有，本機的不動」且算完成。沒有刪除（`remote is None` 時 `--not-exist-delete` 被拒），但**誤報**；`{}` 回覆時被讀成空列表（第 2 點的洞） | **不改**：`StoreError` 值走既有 `isinstance(remote, StoreError)`（`:168-169`）→ 每個 id「連不上 Drive」，不再讀成空（C-11） |
| 11 | `cache.push` 列表（`cache.py:318`） | 例外穿出 `push`（列表在 per-id 迴圈之前） | 整個指令非預期錯誤，一個 id 都沒處理 | **不改**：`StoreError` 值走既有 `isinstance(listing, StoreError)`（`:329-330`）→ 每個 id「連不上 Drive」（C-11） |
| 12 | `cli.cmd_delete` 開頭的 `store.sync`（`cli.py:2854`） | 非 JSON 等例外穿出 `cmd_delete`；`{}`／`""` 不丟，sync 回索引（空雲端）；錯 root 時缺失確認可能把本機列標成缺失，`cmd_delete` 的 `in_cloud` 跟著變 false | `delete` 整個失敗，本機也沒刪（例外）；`{}`／`""`＋錯 root：只刪本機、不入佇列 | **不改**（行為改變）：sync 走離線分支；本機刪除與入佇列不靠列表，之後背景再 purge（C-7、T-16） |
| 13 | `cli._write_target` 的最後寫回（`cli.py:1487-1492`） | `store.sync(strict=True)` 的例外穿出 `_final_write`；`{}`／`""` 不丟，`sync` 回索引，`_resolve` 依索引狀態決定（2.1 的洞） | `_final_write` 的 `except Exception` 還原 pending 後重拋 → 主程式「非預期的錯誤」 | **不改**：`StoreError` 進既有 `except store.StoreError` → 不確定時不寫、保留 pending（`return run.target, {}, False`）（C-8） |
| 14 | `cache._fresh_drive`（`cache.py:388-397`） | 它直接呼叫 `drive._run("lsjson", "gdrive:"…)`，自己的 `except ValueError` 已轉成拒絕；`folder_id()` 也在這個 try 裡 | 拒絕（`cache.py:394-397`），不會穿出；但 `folder_id()` bootstrap 的 `KeyError`／`TypeError` **不在** 這兩個 `except` 裡，會穿出 `_fresh_drive`（L-1） | **不改**（不在本單）：根目錄列表與 `folder_id()` 不是 `sessions/` 列表；`StoreError`／`ValueError` 已接，`KeyError`／`TypeError` 照舊（2.4） |
| 15 | `Drive._run` → `Drive.folder_id`（`store.py:578`、`:611-632`） | 設定檔或根目錄列表的 `ValueError`／`KeyError`／`TypeError` 穿出 `_run` | `_lost_in_cloud` 保留的 `except (ValueError, …)` 接住（#607 C-5／J-6）；其他呼叫端照舊受影響 | **不改**（範圍外）：#607 已裁定 bootstrap 壞回應維持既有；#634 負責解碼那一半（2.4） |

`sync` 的呼叫端（`cli` 各指令、`tui` 經 `tui_sync`／`sync_child`、`recover_pending`）不直接碰列表；它們經過的是第 1 列同一個 `except StoreError` 分支——**除了第 2 列的 `strict=True`**，那條會把 `StoreError` 拋到 `main`（M-1）。

**範圍外、但相鄰**：`_fresh_drive` 的兩個根目錄 `json.loads`（`:389`、`:393`）與 `folder_id()` 的根目錄列表、設定檔解析；`agents/*` 的 `list_sessions`；`store.folder_id()` 的 `mkdir`。

### 2.3 重現（v1 探針／審查者的 H-1 探針／v2 副本原型）

- **v1 探針**（團隊目錄的 `EVIDENCE-633-probe.py`；假 rclone 對整份列表回傳壞內容，單查照常）的關鍵行：`list_sessions` 非 JSON → `JSONDecodeError`；`{}` → **回 `{}` 不丟**；`folder_ids` 缺 `Name` → `KeyError`；`sync`／`_lost_in_cloud`／`upload_batch`／`migrate` 穿出；`process_trash_queue` 只 purge 1 個；`pull` 兩個 id 變成 `(1, 1)`、第 2 個誤讀成「雲端沒有」；`pull --not-exist-delete`＋錯 root＋`{}` 刪掉本機副本。
- **H-1**（審查者的副本；`REPORT-633-design-review.md` 第 3 節）：假 rclone 對 `lsjson gdrive:sessions -R` 回 `exit 0`、**無輸出** → `list_sessions()` 回 `{}`、`_lost_in_cloud` 回 `True`；把三處的 `or "[]"` 拿掉、加 `isinstance(list)` 後，`""` → `StoreError`、`_lost_in_cloud` → `False`。v2 的原型也重現了這個（T-1 的 `""` 參數）。
- **v2 副本原型**（`/tmp/opencode/rev633-v2`；照 3.1 的形狀改三個方法，`_run`／`list_one` 原樣）：11 個探針 passed（涵蓋 `""`、`{}`、非 JSON、元素形狀、`[]`、重複鍵、sync／`_lost_in_cloud`／pull／垃圾桶佇列／`search --strict`／`UnicodeDecodeError`／`delete` CLI）；既有的 11 個單元檔 352 passed。這是設計的形狀驗證，不是實作 PR 的測試（6.4）。

### 2.4 為什麼邊界不放在 `_run`、`folder_id`（與 #634 的界線）

- `_run` 的 `subprocess.run(..., text=True)` 在輸出不是 locale 可解碼時丟 `UnicodeDecodeError`（`ValueError` 子類）。把它一起轉 `StoreError` 會**擴到所有 rclone 呼叫**，包括 `folder_id()` 的 bootstrap——#607 的 J-1 就是因為這個撤回、另開 #634（issue 本文：「會擴到所有 rclone 呼叫，含 `folder_id()` 的 bootstrap」）。本單的轉換 **只包「`out` 已經拿到之後的讀取」**（C-5）。
- `folder_id()` 讀的是設定檔＋根目錄的 `--dirs-only` 列表，不是 `sessions/` 列表；#607 C-5 已定「根 ID 未設定時 bootstrap 的壞回應照舊丟，`_lost_in_cloud` 的 `except` 保留（J-6）」，`tests/unit/test_lost_in_cloud_608.py:139` 釘住它（包了一個只弄壞 `lsjson gdrive: --dirs-only` 的 wrapper）。把它拉進來會同時改掉那個答案與本機設定檔壞掉的語意，超出這張單。

## 3. 決定

### 3.1 邊界與規則

在三個列表方法各自的「讀回應」外圍加同一個轉換；**解析（`json.loads`）、形狀檢查與轉換都寫在同一個 context manager**，各方法只留自己的欄位讀取（示意，不是要照抄的實作；讀不懂的條件以第 5 節 C-1～C-4 為準）：

```python
#: #633: a whole `sessions/` listing whose reply is not the shape the reader reads.
_UNREADABLE_LISTING = "rclone lsjson 的回應讀不懂（sessions 列表不是預期的 JSON 形狀）"


@contextlib.contextmanager
def _reading_listing(out: str):
    """One whole `sessions/` reply, read: rc=0 but not a JSON list is unreadable (#633).

    `_run` is the caller's, outside this conversion: its StoreError keeps its returncode
    and text, and a non-UTF-8 reply is not this ticket's (#634, C-5). An empty reply is
    not an empty listing (H-1): `[]` is. The caller's field reads stay inside the with,
    so one entry of the wrong shape is one StoreError, never a partial list.
    """
    try:
        entries = json.loads(out)
        if not isinstance(entries, list):
            raise ValueError("not a list")
        yield entries
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise StoreError(_UNREADABLE_LISTING) from None
```

三個方法拿掉 `json.loads(out or "[]")`，改成：

```python
        out = self._run("lsjson", "gdrive:sessions", …)
        found: dict[str, dict[str, str]] = {}
        with _reading_listing(out) as entries:
            for entry in entries:
                parts = entry["Path"].split("/")
                …
        return found
```

`folder_ids` 的 dict comprehension 也放在 `with` 裡。`_run` 的 try 與「`directory not found` → `None`」留在外面、原樣不動。

**為什麼用一個 context manager 而不是三份 try**：轉換的例外集合、訊息與 `from None` 只寫一處；`json.loads` 與「必須是 list」也只在這裡寫一次（H-1 的 0 位元組不必三個方法各記得拿掉 `or "[]"`）。三個方法各自讀的欄位不同（`Path`／`Name`／`IsDir`／`ID`／`ModTime`），各自的讀取都要在同一個界線內，所以界線跟著方法走、轉換與解析共用。`contextlib` 已經是 `store.py` 的既有 import。

**與 `list_one`（#607）的關係（M-3）：不共用 reader、不共用訊息。** 理由：

1. **讀的東西不同形狀**：`list_one` 讀**單一 session 資料夾**的扁平檔案清單（`Name`、`Hashes`）；三個列表方法讀**整份 `sessions/`** 的遞迴樹（`Path`、`IsDir`、`ID`、`ModTime`）或頂層資料夾（`Name`、`ID`）。同一個 reader 要帶模式旗標與各模式不同的欄位規則，介面變大、套錯規則的空間也變大。
2. **兩句訊息各自有用**：`list_one` 的訊息說「不是檔案清單的 JSON」，列表的訊息說「sessions 列表不是預期的 JSON 形狀」；共用一句會讓使用者分不出壞的是哪一個查詢（單查 vs 整份列表）。
3. **`list_one` 是已合併的契約**：它的訊息與例外集合是 #607 的 C-2 契約，`tests/unit/test_list_one_607.py` 釘住；本單不改（J-633-5 明寫 `list_one` 的 0 位元組同寫法不在本單改）。共用訊息等於改 #607 的對外字樣，超出範圍。
4. **真正會漂移的定義只有一處**：「哪五種例外算讀不懂」與「`StoreError(returncode=None) from None`」寫在第 5 節 C-1／C-5；整份列表這一側在 `_reading_listing()` 實作一次，`list_one` 那一份由它自己的測試釘住。兩邊的形狀與訊息**故意不同**；要改任一邊，該邊的測試會紅。
5. **R-8（新增第四個列表方法）**：三個方法都經過 `_reading_listing(out)`，新增整份列表讀取時要用的也是它；`folder_ids` 的 `--dirs-only` 也一樣。**不加自動守門**：原始碼掃描只檢查字樣，不能證明新方法真的走同一個 reader；守門放在第 9 節的架構清單與審查。這是本單對 R-8 的處置，不再留給 PM。

**`list_one` 的 0 位元組是已知限制（J-633-5）**：`store.py:692` 仍是 `json.loads(out or "[]")`；0 位元組在單查被讀成 `{}`＝「資料夾在、沒有檔」＝空資料夾。`really_gone` 對空資料夾回 `False`（`_folder_state` 的 `empty`，V6：空資料夾不是刪除證據），這是本單要保住的方向。`list_one` 其他呼叫端的 0 位元組行為本單沒有逐一評估；要收緊時另開單，本單不開。

### 3.2 為什麼要加「必須是 list」，以及 `[]` 的語意

2.1 的洞：`json.loads` 回 `{}` 時，`for entry in {}` 迭代成空，方法是**正常回傳**空結果；0 位元組被 `out or "[]"` 先變成 `"[]"`，同樣正常回傳空結果。呼叫端把「空」當成一個答案：

- `sync`：`missing=False` → 進「列表完整」的分支，每一筆本機 session 都變缺失候選、`_trim_staging` 會清 staging、`unfinished.json`／標記可能跟著動（v1 探針 `LOOKS: 2`）。
- `_lost_in_cloud`：`remote is not None and ulid not in remote` → **`True`（說已刪）**（探針 `ANSWER: True`；0 位元組版本見 H-1）。
- `pull --not-exist-delete`：空列表不是 `None`，N12 的保護不觸發；root 設錯時單查對每一筆都說不在 → **刪掉本機副本**（探針最後一行；0 位元組同理）。

`None` 的語意是「沒有 `sessions/`」、有專門的保護（N12、`never_confirmed`）；壞回應不能借用它，也不能借用空列表。所以「解析結果必須是 list」是邊界的一部分，不是額外的嚴格度。

**真的 `[]`**（`sessions/` 在、裡面沒有 session）是**正常的空結果**：`list_sessions` 回 `{}`、`list_sessions_with_ids` 回空 `_Listing`、`folder_ids` 回 `{}`；不是 `StoreError`，也不是 `None`。後果交給既有的定向查詢（V6）：`sync` 的缺失確認會再單查；`delete_session` 的「列表沒有它」也要再單查；`pull --not-exist-delete` 的 `None` 保護不觸發，這是今天對「真的空雲端」的既有行為（T-1b 釘住）。真 rclone 對空的 `sessions/` 是否印 `[]`，本席沒有真 Drive 資料（第 11 節）；若不是，這個規則會把「空的 `sessions/`」讀成 `StoreError`（離線），**不會**讀成刪除證據——這是 H-1 接受的代價（R-9）。

### 3.3 為什麼不擴大嚴格度（`_md5`、`ID`、`ModTime`、重複的鍵）

#607 D-48 的 J-7 寫「兩套『可讀』定義並存：單查嚴格，整份列表沿用 `_md5` 的寬鬆規則，不隨本單改」。本單把它收斂一半：

- **讀不懂的形狀**（2.1 的表，含 0 位元組與 `{}`）→ `StoreError`。這是 issue 的症狀，也是唯一會中斷呼叫端的部分。
- **今天讀得過去、只是值不對的形狀**（`Hashes.md5` 是數字、`ID` 是數字、`ModTime` 非字串、`IsDir` 是字串、`Path` 是空字串或切不出兩段而靜默跳過）→ **不改**。理由：(a) 它們不丟例外，不中斷任何呼叫端；(b) 一個怪 entry 讓整份列表失敗，代價是所有 sync／pull／push 一起離線，這是新的可用性風險；(c) `_iso_epoch` 對非字串 `ModTime` 已經回 `None`（安全方向），`ID` 的假值最壞走 fail-closed（R-7），被靜默跳過的 entry 只會讓該 ULID 不在列表裡，所有會下不可逆結論的路徑（`sync` 的缺失確認、`upload_batch` 的存在檢查、`pull --not-exist-delete`、`delete_session`、`_lost_in_cloud`）都還會再做一次定向查詢。要把它們也關掉是另一張 d（R-7）；PM 已裁定不開（J-633-4）。
- **重複的鍵**（同一 `ULID/name`、同一 ULID 的 `.ids`、同一 `Name`）→ **後者勝出，不算讀不懂**（L-2）。理由：(a) 今天就是這樣，不丟例外、不中斷呼叫端；(b) 刪除判定只看「路徑在不在」，重複不影響在不在，會下不可逆結論的路徑仍會定向查詢；(c) 值（md5／ID／ModTime）以哪一筆為準，本設計不判定——真 Drive 是否會出現同路徑兩筆，本席沒有資料；把它升級成讀不懂會讓一份可用的列表整批離線，代價比「值可能取錯一筆」大。真要釘住值，另開 d（R-10，本單不開）。`list_one` 的 `files[name] = md5` 今天也是後者勝出，同樣不改（已知限制，3.1）。

這也讓「讀不懂」的定義可以一句話講完：**讀的動作本身丟了這五種例外，或解析結果不是 list**。0 位元組屬前者（`json.loads("")`）。

### 3.4 同步的三種答案（V6）

`sync` 只有三個答案，邊界不改其中任何一個：

| `list_sessions` 的回答 | `sync` 的路 | 標記／游標／staging／`unfinished.json`／`last-sync` |
|---|---|---|
| `StoreError`（查詢失敗：rc≠0、叫不起 rclone、bootstrap 的 `StoreError`、**讀不懂**（含 0 位元組與 `{}`）） | `OFFLINE_NOTE`＋改查本機索引；`strict=True` 再拋 | **都不動** |
| `None`（沒有 `sessions/`） | `missing=True`；不進「列表完整」的分支 | 都不動 |
| `dict`（完整列表；真的 `[]` 是空 dict） | 正常的分類、下載、缺失確認 | 照既有的規則動 |

今天的問題是第四種「壞內容」被塞進第三種（`{}`／`""`）或直接穿出（其他形狀）；本單把它歸到第一種。

### 3.5 被捨棄的方案

- **A. 每個呼叫端自己接五種例外**（`sync`、`delete_session`、`_lost_in_cloud`、`upload_batch` 三處、`folder_ids`、`cache` 兩處、`migrate`）：下一個新呼叫端又會漏；`TypeError`／`AttributeError` 在呼叫端會吞程式錯誤。與 #607 否決 B 的理由相同。
- **B. 在 `_listing_with_md5` 接**：只修經它的 5 處；`sync`、`delete_session`、`_lost_in_cloud`、`migrate`、`folder_ids` 不經過它。
- **C. 把讀不懂當成空列表 `{}`**：2.3 的探針直接否決：`_lost_in_cloud` 說已刪、`pull --not-exist-delete` 刪本機副本、`sync` 把全部本機 session 當缺失候選。
- **D. 讀不懂時跳過壞的 entry、回部分列表**：部分列表會被當成「完整列表」用於刪除判定（`sync` 的 `missing=False`、`delete_session` 的「列表沒有它」）；`_confirm_missing` 的定向查詢雖然會補一次，但 `delete_session` 的「列表沒有它＋單查說不在」就會成立，等於用一份已知壞掉的列表下不可逆的結論。否決。
- **E. 放在 `_run`**：會把 `UnicodeDecodeError`（#634）與 `folder_id()` 的 bootstrap 一起掃進來；否決（2.4）。
- **F. 改成嚴格解析（`list_one` 的完整型別檢查）**：否決（3.3）。
- **G. 與 `list_one` 共用 reader／訊息**：否決（3.1；形狀不同、訊息要指出哪個查詢、`list_one` 是已合併的 C-2 契約）。

## 4. 結構（模組、介面、依賴、SOLID）

- **模組切割**：只動 `store.Drive` 的三個列表方法；新增一個模組私有的常數 `_UNREADABLE_LISTING` 與一個模組私有的 context manager `_reading_listing(out)`。沒有新模組、沒有新公開名、沒有新跨模組私有名。`list_one` 不共用（3.1）。
- **介面**：`list_sessions()`、`list_sessions_with_ids()`、`folder_ids()` 的簽名與回傳型別不變（`dict | None`、`_Listing | None`、`dict`）；失敗的型別收斂到 `StoreError`（這三個方法本來就會因 `_run` 丟 `StoreError`）。`None` 仍然只代表「沒有 `sessions/`」。沒有相容性旗標。
- **依賴方向**：不變（`store → stdlib`；`cli`／`cache`／`background`／`migrate` → `store`）。沒有新 import 類別（`contextlib` 已在）。沒有環。
- **S（單一職責）**：符合，且更好——「把 rclone 的整份列表讀成 `{ulid: files}`、讀不了就是 `StoreError`」留在 `Drive`；「這個失敗算不算不在／要不要刪」留在各呼叫端既有的 `StoreError` 分支。
- **O（開放封閉）**：新增呼叫端不必知道五種例外；只要用既有的 `StoreError` 語意。
- **L（Liskov）／I（介面隔離）**：沒有繼承或新介面；`Drive` 仍是具體類別，測試用假 rclone／`monkeypatch`。
- **D（依賴反轉）**：不適用（沒有新的抽象）。
- **一致性**：`None` 的語意（N12）全專案只有一份；`StoreError` 的「查詢失敗」語意與 `_run` 的逾時／rc≠0／叫不起 rclone 一致；`_listing_with_md5` 的「錯誤當值」契約不變，只是現在多了一種來源（讀不懂）。`list_one` 的訊息與例外集合是另一份已合併契約（3.1），兩邊不互相借用。
- **R-8**：三個方法都經 `_reading_listing(out)`；新增第四個整份列表讀取時，入口就是它。沒有自動守門（3.1）。

## 5. 契約（給實作；每條可由測試驗證）

「讀不懂」＝ rclone rc=0，`_run` 成功回傳文字，但該文字不是這個方法讀的形狀：**0 位元組**、不是合法 JSON、JSON 不是 list、元素不是 dict、該方法要讀的欄位缺或不是它讀的型別，或讀取時丟 `RecursionError`。**非 UTF-8 的輸出不在本單**（C-5）。

- **C-1（`list_sessions` 的壞回應）** 任一「讀不懂」→ `StoreError`，`returncode is None`，訊息逐字等於 `_UNREADABLE_LISTING`；**不回傳部分結果**。**0 位元組是讀不懂**，不是空列表；`json.loads` 的結果不是 list（含 `{}`、字串、數字、`null`）一律是讀不懂；**真的 `[]` 回 `{}`**（空結果，不是 `StoreError`）。
- **C-2（`list_sessions_with_ids` 的壞回應）** 同 C-1；`_Listing` 的 dict 內容（`{ulid: {name: md5}}`）與 `.ids`／`.mtimes` 不會以部分內容回傳；真的 `[]` 回空 `_Listing`（dict、`.ids`、`.mtimes` 都空）。
- **C-3（`folder_ids` 的壞回應）** 同 C-1；不回 `{}` 或部分 dict；真的 `[]` 回 `{}`。
- **C-4（訊息規則）** 三個方法的訊息逐字相同：`rclone lsjson 的回應讀不懂（sessions 列表不是預期的 JSON 形狀）`；**不含 rclone 的輸出內容**、**不含 `directory not found`**（即使輸出本身含這幾個字）、不以 `rc=` 開頭（`returncode` 是 `None`，不是某個 rc）。
- **C-5（邊界）** 轉換只包住「`out` 已拿到之後的讀取」：(a) `_run` 的 `StoreError`（rc≠0、逾時、叫不起 rclone）保持原樣與 `returncode`；(b) `_run` 的 `UnicodeDecodeError` 照舊穿出，不轉（#634）；(c) `folder_id()` 的 bootstrap 與設定檔解析不轉；(d) `list_one` 的行為與訊息不改（#607）；它的 0 位元組是已知限制（3.1、R-9）。
- **C-6（缺 `sessions/`）** rc=3 或 stderr 含 `directory not found` 仍回 `None`（C-1／C-2）；這是 `None` 的唯一來源；C-1～C-3 的 `StoreError` **不得**被轉成 `None` 或空結果。真的 `[]` 不是 `None`，是空結果。
- **C-7（`sync`）** 列表讀不懂 → 與既有「列表失敗」同一條路：`say` 一行 `OFFLINE_NOTE`（含原因），回本機 `Index`；`strict=True` 時拋該 `StoreError`。在 `remote = remote or {}`、`missing`、`_confirm_missing`、`_trim_staging`、`unmark_missing`、`_write_unfinished`、`last-sync` **之前**返回；`cloud_missing` 的標記、`missing-look` 游標、staging、`unfinished.json`、`last-sync` 都不動。`{}`／`""` 回覆不再被當成完整列表（C-1）。`search --strict` 走本條的 `strict=True`，在 CLI 層是 C-4 訊息、exit 2、stdout 沒有結果（T-17）；`delete` 開頭的 `sync` 走離線分支，之後仍完成本機刪除與入佇列（T-16）。
- **C-8（最後寫回）** `_write_target` 的 `store.sync(strict=True)` 讀不懂 → 既有 `except store.StoreError`：`marked_gone` 為假時回 `(target, {}, False)`（不寫、保留 pending）；不會穿出 `_final_write`。
- **C-9（`cli._lost_in_cloud`）** 列表讀不懂 → `False`；`_lost_in_cloud` 的另外那個 `except (ValueError, TypeError, KeyError, AttributeError)` 保留（bootstrap／#634，J-6／J-11 不變）。`{}`／`""` 回覆同樣是 `False`，不再回 `True`。
- **C-10（垃圾桶佇列）** `delete_session` 的列表讀不懂 → `StoreError` 穿出 `delete_session`；`process_trash_queue` 接住、`warn` 一行、**繼續處理下一個 ULID**；該 ULID 的佇列檔不刪；本機 mirror／outbox 不動。
- **C-11（`pull`／`push`）** 批次列表讀不懂 → 對該批次**每一個** agora id 都是 `StoreError`「連不上 Drive：…」（不是「雲端沒有」、不是「拉不到：Expecting value」）；`pull` 不呼叫 `_absent`、`really_gone`、`forget_local`；`push` 不送任何東西。`{}`／`""` 回覆不再被讀成「空列表」。
- **C-12（`upload_batch`／`_ids_of`）** (a) 第一次／第二次列表讀不懂 → 該輪的更新留在 outbox（`left` 含它們），新 id 照送；(b) `folder_ids` 讀不懂 → `say` 一行含「補查資料夾 ID 失敗」，拿不到 ID 的更新留在 outbox、不送；(c) 任何分支都不得把讀不懂當成「資料夾不在」（不 `purge`、不 `_rescue_deleted`）。
- **C-13（`migrate`）** 列表讀不懂 → `MigrateError`，訊息含「列不出 Drive 的檔案」。
- **C-14（`upload_batch` 確認階段的字樣）** 確認列表是 `StoreError` 時，說「列不出 Drive 的檔案，…沒能確認，留在 outbox 下一輪再試」（逐字由實作定，但**不得**說「Drive 上沒有 sessions/」）；`None` 時維持現行的「Drive 上沒有 sessions/ 可以確認，…留在 outbox」。兩者都不讓任何 entry 離開 outbox。
- **C-15（不變的既有介面）** 三個方法的簽名、`_listing_with_md5` 的「`StoreError` 當值回傳」、`really_gone`／`_directed_look`／`waiting_ulids`／`_local_ahead` 的實作都不改；沒有新公開名。

## 6. 測試

### 6.1 新測試（`tests/unit/test_unreadable_listing_633.py`；第一行 `import _guard`，L-7；假 rclone，沿用 `test_segment_write.env`／`test_directed_confirm.world`）

「重現」＝在 `e002424` 上會失敗（今天的行為如 2.3），修好後通過。

| # | 測什麼 | 輸入 → 期望 | 重現 |
|---|---|---|---|
| T-1 | `list_sessions` 的壞回應 | 逐一參數化：**`""`（0 位元組）**、`not json`、`{}`、`{"Path":"x"}`、`[1]`、`[{"Name":"x"}]`、`[{"Path":1}]`、`[{"Path":"a/b","Hashes":"x"}]`、stdout 恰為 `directory not found`（rc=0，不是 JSON） → `StoreError`，`returncode is None`，訊息逐字等於 C-4，不含 `directory not found` | 是（今天是 `JSONDecodeError`／`TypeError`／`KeyError`／`AttributeError`；`""` 與 `{}` 是靜默空結果） |
| T-1b | 真的 `[]` 是空結果，不是讀不懂 | `list_sessions` → `{}`；`list_sessions_with_ids` → 空 `_Listing`（dict、`.ids`、`.mtimes` 空）；`folder_ids` → `{}`；都不丟 | 否（釘住 C-1～C-3／C-6；今天也是空） |
| T-2 | `list_sessions_with_ids` 的壞回應 | 同 T-1 的形狀（含 `""`、元素缺 `Path`、`{}`）→ `StoreError`；好的目錄 entry 仍進 `.ids`（正向案例） | 是 |
| T-3 | `folder_ids` 的壞回應 | **`""`**、`not json`、`{}`、`[{"ID":"x"}]`（缺 `Name`）、`[1]` → `StoreError`；正常的 `--dirs-only` 回 dict | 是（今天 `KeyError`／`JSONDecodeError`；`""`／`{}` 是靜默空結果） |
| T-4 | 缺 `sessions/` 不變 | rc=3／stderr `directory not found` → `list_sessions`／`list_sessions_with_ids` 回 `None`，不丟；訊息不含那幾個字 | 否（釘住既有） |
| T-4b | C-5(b)：`_run` 的 `UnicodeDecodeError` 照舊穿出 | monkeypatch `Drive._run` 丟 `UnicodeDecodeError` → `list_sessions()` 也丟 `UnicodeDecodeError`，**不是** `StoreError` | 否（釘住 C-5(b)；L-4） |
| T-5 | `sync` 讀不懂 | world＋整份列表非 JSON／0 位元組 → 回 `Index`；stderr 有 `OFFLINE_NOTE`；`missing_in_cloud()`、`MISSING_CURSOR`、`unfinished.json`、`last-sync` 與呼叫前相同；`list_one` 呼叫 0 次；`strict=True` → `StoreError` | 是（今天非 JSON 穿出 `JSONDecodeError`；0 位元組是靜默空結果） |
| T-6 | `sync` 的 `{}` 不是空雲端 | 回 `{}` → 同 T-5（`StoreError`、0 次 `list_one`） | 是（今天 `LOOKS: 2`） |
| T-7 | `_lost_in_cloud` 讀不懂 | 單查說不在＋整份列表壞 → `False`；`{}` → `False`；恰好 1 次單查、1 次列表 | 是（今天穿出或 `{}` 回 `True`） |
| T-8 | 垃圾桶佇列不被擋 | 兩個 ULID 入佇列、`FAKE_RCLONE_FAIL=purge`＋整份列表壞 → `process_trash_queue` 正常返回；2 次 purge、2 行警告、兩個佇列檔都還在 | 是（今天只 purge 1 個就穿出） |
| T-9 | `upload_batch` 第一／第二次列表壞 | 一筆 update；第一次列表壞 → 回傳含該 ULID、outbox 仍有它、訊息含「列不出 Drive 的檔案」（第二次列表壞的字樣是「上傳前再列一次 Drive 失敗」，期望要照第二次的字樣另寫）、沒有 purge／`存在檢查` | 是（今天穿出） |
| T-10 | `upload_batch` 確認階段列表壞 | 前兩次列表正常、第三次壞（wrapper 用計數檔） → 回傳含該 ULID、outbox 仍有它、訊息是 C-14 的 StoreError 句（不是「沒有 sessions/」） | 是（今天穿出） |
| T-11 | 資料夾 ID 補查壞（複製前） | update＋`FAKE_RCLONE_NO_DIR_ID=1`＋第一次 `--dirs-only` 回壞（`not json` 或 `[{"ID":"x"}]`） → 回傳含該 ULID、訊息含「補查資料夾 ID 失敗」與「拿不到資料夾 ID」、Drive 不變（沒有 copy） | 是（今天 `KeyError` 穿出） |
| T-11b | 資料夾 ID 補查壞（確認時） | update＋`FAKE_RCLONE_NO_DIR_ID=1`＋第一次 `--dirs-only` 正常、第二次回壞（wrapper 用計數檔） → copy 已完成、回傳含該 ULID、outbox 仍有它、訊息含「補查資料夾 ID 失敗」與「確認時拿不到資料夾 ID」、沒有 purge | 是（今天 `KeyError` 穿出，停在確認階段） |
| T-12 | `pull` 讀不懂 | 兩個 id＋列表壞 → `(0, 2)`、兩行「連不上 Drive」、沒有「雲端沒有」；`--not-exist-delete` 時 mirror 不動 | 是（今天 `(1, 1)`，第二個誤讀） |
| T-13 | `pull --not-exist-delete` 的 `{}` | 錯 root＋`{}` → mirror 還在、沒有「本機的副本已刪」 | 是（今天刪掉） |
| T-14 | `push` 讀不懂 | 兩個 id＋列表壞 → `(0, 2)`、兩行「連不上 Drive」、Drive 沒有新寫入 | 是（今天穿出 `push`） |
| T-15 | `migrate` 讀不懂 | 已有 folder id＋列表壞 → `MigrateError` 含「列不出 Drive 的檔案」 | 是（今天穿出） |
| T-16 | `delete`（CLI）在列表壞時仍完成本機刪除與入佇列（**J-633-2，列入驗收**） | world＋整份列表非 JSON（今天 `store.sync` 穿出）＋`background.start` 換成 no-op（或 `FAKE_RCLONE_FAIL=purge` 讓佇列檔留著） → `cli.main(["delete", "session", <id>, "--yes"])` 完成；本機 index／mirror／outbox 沒有該 id；`trash_queue/<ULID>` 在 | 是（今天 `store.sync` 穿出、exit 2） |
| T-17 | `search --strict`＋整份列表壞（**M-1**） | `{}` 與非 JSON 各一次 → exit 2、stdout 空、stderr 有 C-4 的句子 | 是（`{}` 今天不報錯，`sync` 照常回索引；非 JSON 今天是「非預期的錯誤」exit 2） |

### 6.2 釘住行為的既有測試（不是「所有經過列表的檔」）

在 `e002424` 原樣跑過這 17 個檔：**654 passed**（`uv run pytest … -q`；15 個檔 591 passed、8 分 46 秒＋`test_list_one_607.py`／`test_really_gone_public_624.py` 63 passed、9 秒）：

`test_store.py`、`test_store_more.py`、`test_sync_missing_looks.py`、`test_lost_in_cloud_608.py`、`test_continue_directed_look.py`、`test_directed_confirm.py`、`test_upload_batch.py`、`test_cache.py`、`test_cli_sync.py`、`test_migrate_inventory.py`、`test_bulk_download.py`、`test_recover_pending_608.py`、`test_recover_only_608.py`、`test_segment_incremental.py`、`test_background.py`、`test_list_one_607.py`、`test_really_gone_public_624.py`。

這 17 個是**釘住邊界附近行為**的檔，不是「所有會經過這三個方法的檔」。grep 到還有經過列表路徑（但多半用 monkeypatch 替換方法，不受影響）的檔：`test_recall_miss_610.py`、`test_pull_done_window_613.py`、`test_writes_final.py`、`test_index_concurrency.py`、`test_role_recall.py`、`test_probe_dry_run.py`、`test_search_strict.py`，以及 `tests/integration/` 的若干檔。**驗收要跑完整 `tests/unit`**（6.3），不要只看這 17 個（L-6）。

要特別看一下的：

- `test_lost_in_cloud_608.py:139`（bootstrap 的壞根目錄列表）——本單不動 `folder_id()`，必須保持綠（2.4）。
- `test_continue_directed_look.py` 的 `C14_BASELINE`——釘住 `show`／`edit`／`merge`／`search` 的 rclone 呼叫序列；本單不新增呼叫。
- `test_upload_batch.py::test_a_listing_that_exits_non_zero_makes_no_deletion_call`（`:1936`）——釘住「列表失敗 → 更新留在 outbox」的既有行為；C-12 讓「讀不懂」走同一條，兩者都要綠。
- `test_sync_missing_looks.py::test_c10_a_listing_that_failed_moves_nothing`（`:230`）——列表失敗或 `None` 時標記與游標不動；C-7 的鄰居。
- `test_cache.py` 的 `_unreadable_look`（`:972`）——只弄壞單查，不受影響；`test_cache.py:922` 把 `_listing_with_md5` 換成 `None`，不受影響。
- 全樹沒有任何測試餵壞的**整份遞迴列表**（grep 到的 wrapper 只匹配單一資料夾 `…/sessions/<ULID>`、`sessions/` 本身的單一查詢 `lsjson gdrive:sessions/ `、或根目錄的 `lsjson gdrive: --dirs-only`）；新測試檔是第一份。
- 沒有測試斷言 `upload_batch` 確認階段的「Drive 上沒有 sessions/ 可以確認」字樣（grep 無）；C-14 只影響 StoreError 分支。

### 6.3 驗收

實作 PR 跑：新的 `tests/unit/test_unreadable_listing_633.py`（T-1～T-17，含 T-1b／T-4b／T-11b）＋ 6.2 的 17 個檔；再跑一次**完整** `tests/unit`（6.2 只跑 17 個，不是完整套件）。驗收門檻（哪些必過、integration 要不要）由 PM 定；integration 與真 Drive 沒有在本設計驗。主 spec 的一句（J-633-1）由同一個實作 PR 改，並在 PR 說明貼出改動前後的句子。

### 6.4 v2 的形狀驗證（副本原型，不是實作 PR 的測試）

- 副本 `/tmp/opencode/rev633-v2`：把 3.1 的 `_UNREADABLE_LISTING`／`_reading_listing(out)` 與三個方法的 `with` 套進去，`_run`／`list_one` 原樣；`agora.__file__` 確認指向副本。探針與修改腳本的副本在團隊目錄的 `EVIDENCE-633-v2-probe.py`／`EVIDENCE-633-v2-patch.py`（不進 repo）。
- 11 個探針 passed：`""`／`{}`／非 JSON／元素形狀 → `StoreError`（訊息與 `returncode`）；真的 `[]` → 空結果；重複路徑後者勝出；`sync` 對 `{}` 走離線、`strict=True` 拋、0 次 `list_one`；`_lost_in_cloud` 對 `{}` 回 `False`；`pull --not-exist-delete` 錯 root＋`{}` 不刪 mirror；垃圾桶佇列兩筆都嘗試；`search --strict`＋`{}` → exit 2／stdout 空／C-4；`_run` 的 `UnicodeDecodeError` 穿出；`delete` CLI 在壞列表下完成本機刪除與入佇列。
- 既有測試：run A（11 個檔，含 6.2 的 8 個＋`test_recall_miss_610.py`／`test_pull_done_window_613.py`／`test_search_strict.py`）**352 passed**；run B（6.2 其餘 9 個檔）**352 passed**（`test_store_more`、`test_continue_directed_look`、`test_cli_sync`、`test_migrate_inventory`、`test_bulk_download`、`test_recover_pending_608`、`test_recover_only_608`、`test_segment_incremental`、`test_background`）。6.2 的 17 個檔都涵蓋在這兩次裡。這些是副本上的結果，實作 PR 仍要自己跑一次並寫出真正的測試。

## 7. 風險與未決

| # | 風險 | 處置／誰決定 |
|---|---|---|
| R-1 | 一筆壞 entry 讓整份列表 `StoreError` → 所有 sync／pull／push 一起離線，直到回應恢復 | 這是「沒有定論」的代價，比部分列表被當成完整列表安全（3.5 D）。只把今天會丟例外的形狀算進來（3.3）；不擴大。 |
| R-2 | `{}`／`""` 的洞由「必須是 list」＋`json.loads(out)` 關掉；其他「可迭代但內容怪」的 JSON（例如 list 裡全是 dict、欄位型別不對、重複的鍵）仍可能被讀成部分結果 | 3.3 的界線；要更嚴格另開 d（R-7、R-10）。 |
| R-3 | #634（`UnicodeDecodeError`）不在本單：非 UTF-8 的整份列表仍會穿出 `_run`，`sync`／`delete_session`／`upload_batch` 仍會中斷 | 既有問題，`#634` 已開；本單不假裝修好（C-5）。 |
| R-4 | `delete_session` 的 nested bare `raise` 重拋的是**列表**的 `StoreError`，不是 purge 的錯誤；佇列那行印的是列表訊息 | **PM 已定（J-633-3）：不改，另開一張低優先 d**；本單只記下，不改程式。 |
| R-5 | 最後寫回（`_write_target`）在讀不懂時從「穿出、還原 pending、印非預期錯誤」變成「保留 pending、印既有的不確定訊息」；CLI 層沒有新測試 | **PM 已定（J-633-3）：不加 CLI 層測試**；由 C-8／T-5／T-7 間接覆蓋。 |
| R-6 | `cmd_delete` 在列表讀不懂時仍前進（離線分支）：本機刪除與入佇列不靠列表 | 這是既有「離線可用」的延伸；purge 在背景還會再確認（C-10）。T-16 已列入驗收（J-633-2）。 |
| R-7 | 3.3 保留的寬鬆值域（`_md5`、`ID`、`ModTime`、`IsDir`）：其中 `ID` 的怪值最壞會讓送出前後的比較不相等，走到 `_recreated_by_us` 的**一次定向查詢**（`store.py:1913` 起；它只呼叫 `_directed_look(drive, ulid)`，沒有整份列表），確認不了就留到下一輪（fail-closed） | **PM 已定（J-633-4）：不收緊、不另開 d**；今天就有。 |
| R-8 | 三個方法各有一段 `with`，未來新增第四個列表方法時可能漏 | 3.1 的 M-3 決定：轉換與解析都在 `_reading_listing(out)`，三個方法都用它；**不加自動守門**（原始碼掃描只檢查字樣）；守門在 §9 的架構清單與審查。 |
| R-9 | `list_one` 的 0 位元組仍是 `json.loads(out or "[]")` → `{}`＝空資料夾；`really_gone` 回 `False`（empty 不是 gone），但 `list_one` 其他呼叫端的 0 位元組行為本單沒有逐一評估 | **J-633-5：本單不改、不開單，列已知限制**；要收緊時另開單。真 rclone 對空的 `sessions/` 是否印 `[]` 沒有資料（第 11 節），若不是，空的 `sessions/` 會走離線而不是刪除證據。 |
| R-10 | 重複的鍵（同一路徑／ULID／`Name`）後者勝出；值可能取到哪一筆本設計不判定 | **接受並寫明理由（L-2）**；不另開 d（沒有風險證據）。要釘住值時另開單。 |

沒有「未決」列：J-633-1…5 已套用（主 spec 一句、T-16 列入驗收、R-4 另開 d、R-5 不加測試、3.3 不收緊；M-3 由本設計決定）。

## 8. PR 切分

- **設計 PR（本分支 `arch/633-design`）**：`docs/design-notes/633-unreadable-listing-response.md`、`docs/architecture/decisions.md` 的 D-52（與 D-48 的交叉註記）、`docs/architecture/overview.md` 的 #607 一句與 #633 一節。只 commit 這三個路徑，不開 PR（PM 開）。
- **實作 PR（一個）**：`src/agora/store.py`（三個方法＋`_UNREADABLE_LISTING`＋`_reading_listing`＋確認階段的一句話）、`tests/unit/test_unreadable_listing_633.py`、`openspec/specs/local-first-writes/spec.md` 的一句（J-633-1，逐字見 10.2）。**不切**：所有呼叫端都不改程式（第 2.2 節），切開只會讓中間狀態多一段「有些呼叫端還丟 `ValueError`」，沒有好處。
- 主 spec 的一句**由實作 PR 改**（J-633-1）；`openspec/specs/` 不是架構師的 commit 路徑，本設計只給逐字。
- 實作 PR 的結構審（本席）對照：C-1～C-15、`_run`／`folder_id`／`list_one` 沒被動、沒有新公開名、`cli`／`cache`／`background`／`migrate` 沒有程式改動（除了 C-14 在 `store.py`）、主 spec 的那一句逐字一致。

## 9. 架構清單（給非作者審查者）

1. **模組切割**：`store.py` 的三個列表方法各自把「讀回應」放進同一個模組私有的 `_reading_listing(out)`；新增一個模組私有常數 `_UNREADABLE_LISTING`。沒有新模組、新設定、新狀態目錄、新公開名。`list_one` 不共用 reader／訊息（3.1）。
2. **介面**：三個方法的簽名與回傳型別不變；`StoreError`（`returncode=None`）是新的失敗出口，但這三個方法本來就會丟 `StoreError`；`None` 仍只代表沒有 `sessions/`；真的 `[]` 是空結果。呼叫端的 `except StoreError` 都保留（C-7～C-13）。
3. **依賴方向**：不變；沒有新 import 類別；沒有環。
4. **SOLID**：S——讀取失敗的轉換在 `Drive` 的列表方法，刪除判定留在呼叫端；O——新呼叫端不必知道五種例外；L／I——沒有新介面；D——不適用。**一致性**：`None`（N12）與 `StoreError`（查詢失敗）兩個語意不互相借用；`list_one` 的訊息與例外集合是另一份已合併契約（3.1）。
5. **範圍**：三個方法＋`upload_batch` 一句字樣＋新測試＋主 spec 一句；`_run`／`folder_id`／`list_one`／`really_gone`／`waiting_ulids`／`_local_ahead` 不動。
6. **不重做已定的行為**：#607 的 `list_one` 與 `_md5` 嚴格度（3.3 只收斂例外、不動 `list_one`）、#610 的 `_local_ahead`、#613 的 `waiting_ulids`、#640 的 `.tmp-`／`outbox_folders` 都沒有改。
7. **契約與測試**：C-1～C-15 對到 6.1 的 T-1～T-17（含 T-1b／T-4b／T-11b）；6.2 的 17 個檔是既有行為的釘子；重現清單在 6.1 的「重現」欄。T-16 是驗收（J-633-2），T-17 是 M-1 的補列。
8. **落點**：D-52、D-48 的交叉註記、總圖（#607 一句＋#633 一節）與本文件同一個設計 PR；實作一個 PR（第 8 節），主 spec 一句在同一個實作 PR（J-633-1）。
9. **R-8**：新增第四個整份列表讀取時，入口是 `_reading_listing(out)`；沒有自動守門（3.1）；審查時看新方法有沒有用它。
10. **M-3**：不與 `list_one` 共用 reader／訊息，理由在 3.1；不是漏掉的一致性工作。

## 10. 決策與主 spec

### 10.1 D-52（提案，隨本設計）

完整的一列在 `docs/architecture/decisions.md` 的 D-52。摘要：

- 整份 `sessions/` 列表（`list_sessions`／`list_sessions_with_ids`／`folder_ids`）的回應讀不懂 → `StoreError`（`returncode=None`、固定訊息、不含輸出與 `directory not found`）；解析結果必須是 list；**0 位元組是讀不懂**。
- `_run` 與 `directory not found → None` 不動；真的 `[]` 是空結果；`folder_id()` 的 bootstrap 與 #634 的解碼不在本單；`list_one` 不改（0 位元組是已知限制，3.1）。
- 只收斂兩類（讀的動作丟五種例外，或解析結果不是 JSON list，含 0 位元組）；`_md5` 的寬鬆值域、`IsDir`／`ID`／`ModTime` 的型別、重複的鍵不做新檢查（D-48 的 J-7 收斂一半）。
- 呼叫端的結論：`sync`／`delete_session`／`_lost_in_cloud`／`migrate`／`upload_batch`（三處）／`_ids_of`／`pull`／`push` 都不改程式，走既有的 `StoreError` 分支；`upload_batch` 確認階段多一句區分 StoreError 與 `None`。
- `search --strict` 走 `sync(strict=True)`，CLI 是 C-4 訊息、exit 2、stdout 沒有結果（M-1）。
- 同步：`StoreError` ＝ 列表失敗，標記／游標／staging／`unfinished.json`／`last-sync` 都不動（V6）。
- 一個實作 PR（`store.py`＋新測試＋主 spec 一句）；主 spec 的一句見 10.2（J-633-1）。

### 10.2 主 spec（補一句；J-633-1）

`openspec/specs/local-first-writes/spec.md:65` 現行句（在「**listing 本身的退出碼非 0 或重試過的，MUST 整批不做刪除判定**（全部留在 outbox）」之後）補一句，位置與寫法比照 #607 在同段「定向查詢」那句補的「退出碼 0 但輸出讀不懂（不是檔案清單）」：

> **listing 的退出碼是 0 但輸出讀不懂（不是一整個 `sessions/` 的清單）的，同樣 MUST 整批不做刪除判定**（全部留在 outbox）。

這一句由實作 PR 一起改（J-633-1）；`openspec/specs/session-sync/spec.md:55` 的「未查、逾時或查詢失敗、以及空資料夾均非刪除證據（V6）」已經涵蓋同步側，不重複補。`local-first-writes` 的行號以 `e002424` 為準，實作 rebase 後以實際位置為準。

## 11. 沒驗到的

- 真 Drive 的壞回應（本設計只用假 rclone、副本原型與探針）；真 Drive 的 `{}`／`""`／非 JSON 會不會出現、出現的頻率沒有資料。**真 rclone 對空的 `sessions/` 是否印 `[]` 沒有資料**：若不是，新的規則會把空的 `sessions/` 讀成 `StoreError`（離線），不會讀成刪除證據；這是 H-1 接受的代價（R-9），實作後在真機確認一次。
- macOS。
- 完整 `tests/unit`（6.2 的 17 個檔是基線，6.4 的副本跑的是其中 17 個＋3 個相鄰檔）；integration；真的 `continue`／`delete` agent 流程。
- 實作後的測試（本設計沒有改 repo 的程式；6.1 的「重現」是本席對今天行為的探針與讀碼，不是修好後的測試；6.4 的副本是形狀驗證，不是 PR 的測試）。
