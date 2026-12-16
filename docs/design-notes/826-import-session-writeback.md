# #826 `agora import --session`：把對話補寫回既有 session（設計 v3，D-1 對齊 PR-1 實作）

- 工單：MyAiStorage#826（c）。需求來源：MyLinuxPool#2703 的 w2 留言 7774111894（PR-2 阻塞於此）。
- 寫法：作者模式（架構師親寫）。v1（ba25bf0a）經非作者審查（`REVIEW-826-design.md`，rev-45）要修，v2（c74e3bad）逐條處理；v2 經複審（`REVIEW-826-design-2.md`，rev-46）要修，v3 處理 N-1～N-14，對照表在 §14（v2 的 H／M／L）與 §15（v3 的 N）。
- 範圍：`agora import session --external-session-id <E> --agent <a> --session <S>` 的語意、拒絕與結束碼、寫回前的「他機已前進」檢查、capabilities 欄位，以及租約 host 來源（另一個 PR）。
- **不做**：`session_md5`／`base_md5` 由呼叫方傳入的縱深防禦（MLP 的 PR-2b，後續單 MyAiStorage#828）；#800 的修補本身（只檢討本路徑會不會踩到它，§4.2）；撤回 outbox 條目的指令（§5.2，不需要也不新增）。
- 名詞：**S** 是目標 session（ULID）；**E** 是要寫回的 agent session id；**R** 是 Drive 上 `sessions/S/session.md` 現在的 md5；**B** 是本機這一版所依據的 Drive 版本（`publish.stage_base` 的答案）；**O** 是 S 在 outbox 裡尚未確認的那一筆（可能沒有）。
- 「寫前」＝什麼都還沒寫（S 的 mirror、outbox、索引都沒動）；「寫後」＝S 的新版本已 stage 進本機 mirror＋outbox。兩者以 **stdout 有沒有 `agora:<S>`** 分辨（§3.3）。

## 0. 判斷點（PM 已決，照架構師建議）

| # | 問題 | 決定 |
|---|---|---|
| J-1 | S 在 Drive 上**沒有租約**（不受管，例如 sidecar `mode=off`） | 拒絕，exit 7 `lost`（「不是同一 owner 有效持有」；與 `renew` 遇到無租約回 `lost` 同義，`docs/design-notes/695-cross-machine-lease.md` C-4）。反例見 §4.3 |
| J-2 | 帶 `--session` 要不要跑寫回前置同步（`_presync`） | 不跑：只用本機索引＋S 的一次定向查 |
| J-3 | E 在 S 的 `previous_sources` 裡 | exit 7 `stale-base` |
| J-4 | 租約 host 的環境變數 | 新變數 `AGORA_LEASE_HOST`，MAS 不讀 `POOL_NODE_NAME`（§7；w2 已接受） |

PMO 12-16 裁定：R-1 以 MLP 的 M-3 緩解，根治留 PR-2b（MyAiStorage#828、MyLinuxPool#2786）；本文把 R-1 寫成已知限制（§11）。

## 1. 現況（先重現，再讀碼）

### 1.1 重現（假 rclone＋隔離暫存目錄，2026-12-16）

探針放在 repo 外（`MyAiStorage-team/probe-826/test_zz_probe826_tmp.py`，執行時暫放 `tests/unit/` 以吃 `isolated_home`，跑完已刪），codex 的假 rollout 當 agent、`tests/fakes/fake_rclone.py` 當 Drive、`AGORA_NOW` 固定、`AGORA_LEASE_SETTLE=0`；同一行程內先 assert config／cache／state 與 `HOME` 都在暫存目錄。原樣輸出在 `probe-826/probe.log`（審查者另行重跑，P1～P9 全部再現），節錄：

```
===== P2 re-import of the same E0 after it grew: exit=0
agora:01MCC5RM00KE50GYTNB206M51S                      ← 同一個 ULID，原地更新
===== P3 --session today: exit=2
agora: error: unrecognized arguments: --session
===== P4 import of E (a different external id) : exit=0
agora:01MCC5RM00Y5YW6F7B78Y1C0V8
P4 new ULID differs from S: True                     ← 不同的 external id＝新 ULID（MLP 看到的分叉）
===== P5 re-import of E0, lease held by another owner (AGORA_UPLOAD=inline): exit=7
agora:01MCC5RM00KE50GYTNB206M51S
[agora] agora-lease-conflict agora:01MCC5RM00KE50GYTNB206M51S occupied：另一台持有租約，這筆留在 outbox
agora-lease-conflict agora:01MCC5RM00KE50GYTNB206M51S
{"id": "agora:01MCC5RM00KE50GYTNB206M51S", "code": "occupied"}
P5 remote session.md unchanged: True | outbox keeps S: True | mirror changed: True
===== P6 same, lease now ours (owner+gethostname): exit=0
P6 remote == mirror: False | outbox keeps S: True     ← 內容沒變的 no-op 回 0，但上一筆還卡在 outbox
===== P6b same owner, host = a node name not equal to gethostname: exit=7
{"id": "agora:01MCC5RM00KE50GYTNB206M51S", "code": "occupied"}
===== P7 Drive look for S fails (offline), seen mark present: exit=8
agora-lease-unverified agora:01MCC5RM00KE50GYTNB206M51S
===== P8 pending/<S>.json locked; import of its agent session id E3: exit=0
agora:01MCC5RM00FD4288MFWYEPWCS9
P8 new ULID differs from S: True
===== P9 detached uploader, lease held by another owner: exit=0
agora:01MCC5RM004N2VBRVC9C0J6FEH
P9 exit was 0 ; new publish-results.jsonl lines for S after it:
{"v": 1, ..., "id": "agora:01MCC5RM004N2VBRVC9C0J6FEH", "result": "refused", "code": "occupied", ..., "mode": "background"}
```

（P9 的 ULID 與前面不同是因為那是另一次執行。）

事實：

1. 同一個 external id 再 import＝原地更新同一個 ULID（P2）；不同的 external id＝新 ULID（P4）。
2. 今天的 agora 不認得 `--session`，回 exit 2（argparse 用法錯），不會新建（P3）。
3. 租約拒絕只在 inline 上傳時反映到結束碼（P5：7，P7：8）；預設的背景上傳回 0，拒絕之後才寫進 `publish-results.jsonl`（P9）。拒絕時本機 mirror 已經改了、outbox 留著（P5）。
4. 租約的 host 不是 `socket.gethostname()` 就不算自己的（P6b）。
5. 內容沒變的 re-import 回 0，即使 S 的上一版還卡在 outbox（P6）。
6. S 的接續紀錄被鎖著時，import 它的 agent session 會新建 ULID（P8）。

審查者另外重現（`REVIEW-826-design.md` §2）：v1 的 C-7(c) 放行後上傳被 `stale-base` 擋（B1，→H-1）；`stage` 自己重讀基底、與前景驗過的 B 脫鉤（D1～D3，→H-2）；mirror 沒有 raw 時讀舊 raw 會連網、離線得 `StoreError`（C2，→M-4）。

沒驗：真 Drive、真 sidecar 的 kill -9 端到端、claude／opencode 真 agent 的 E 與 S 的對應。

### 1.2 讀碼（原樣引用）

- 介面只接 external id：`src/agora/cli.py:6` `agora import   session --external-session-id <id> --agent opencode|claude [--header-file F] [--header K=V]...`；`src/agora/cli.py:817-820`：
  ```
      if args.ids:
          raise InputError("import 不接 session id；用 --external-session-id 給 agent 自己的 id")
      if not args.external_session_id or not args.agent:
          raise InputError("import 要給 --external-session-id 與 --agent")
  ```
- 「同一來源再 import」由來源索引決定目標：`src/agora/cli.py:891` `existing = [] if as_new else index.by_source(agent.name, exported.session_id)`；沒變就 no-op：`cli.py:911-912` `if unchanged and not updates and tagged == old:` / `print(f"agora:{existing[0]}")`；有變且沒分支就**原地取代**：`cli.py:938-940`
  ```
              hdr = h.apply_user_overlay(old, updates, add_tags=add_tags)
              hdr["agora"]["source"] = _source(agent, exported)
              hdr["agora"]["updated_at"] = h.now_iso()
  ```
  已分支則另存新 ULID（`cli.py:942-945`，S7）；找不到來源就新建（`cli.py:946-947`）。「變少不覆蓋」在 `cli.py:913-933`，舊 raw 讀不到時 fail-open（`cli.py:926-927`）。
- continue 的寫回也是「取代」，並更新來源相關的 header：`src/agora/cli.py:1985-2003`
  ```
              if old.get("session_id") and old.get("session_id") != exported.session_id:
                  ...
                  agora["previous_sources"] = [*previous, f"{old.get('agent')}:{old['session_id']}"]
              if agora.get("relation") == "merge":   # a continued merge is that conversation now, not its summary
              ...
              agora["source"] = _source(agent, exported)
              agora["updated_at"] = h.now_iso()
              actor = _actor(agent.name, exported.model)
              hdr["generated"] = {"by": actor, "at": exported.created_at or h.now_iso()}
              sources = [s for s in hdr.get("sources") or [] if not str(s.get("id", "")).startswith(f"{agent.name}:")]
              hdr["sources"] = [{"id": f"{agent.name}:{exported.session_id}", ...}, *sources]
              if not hdr.get("description"):
                  hdr["description"] = _description(body)
  ```
  所以 continue 寫過一輪之後 `by_source(E)` 就是 S；分叉只發生在 **E 還沒被寫進 S** 時（崩在第一輪寫回前、或紀錄被鎖住，P8）。
- 每個指令開頭都先補存沒人持鎖的接續紀錄：`src/agora/cli.py:4182` `args.unsaved_reason = recover_pending(paths, notice_only=args.no_sync, only=only, report=report,`（import 時 `only=None`，全部補）；被鎖住的跳過：`cli.py:2491-2493` `fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)` / `except BlockingIOError:` / `continue`。
- 租約身分：`src/agora/lease.py:272-273`
  ```
      def _who(self) -> tuple[str, str]:
          return owner_id(), identity(socket.gethostname())
  ```
  owner 的來源：`lease.py:66`。`renew` 的前提（同 owner＋host 且未過期，否則 lost）：`lease.py:350-352`。不受管的判定在 `lease._look`：`lease.py:193-194` `if listed is not None and not seen and LEASE_FILE not in listed:` / `return False, listed.get("session.md"), False`，以及 `lease.py:207-210`（沒有 `lease.json` 時回 `managed=seen`）。
- 發佈前檢查（v5）只管受管 session：`src/agora/publish.py:3-6`；受管時比租約與基底：`publish.py:72-78`
  ```
          elif code is None and managed:
              if remote is not None and remote == store._outbox_session_md5(paths.outbox / ulid):
                  continue
              try:
                  lease.base_check(store.update_base(paths.outbox / ulid), remote)
  ```
  mirror push 只對受管的比基底：`publish.py:97` `if code is None and managed and remote is not None and mirror_md5 != remote:`。基底在 stage 時讀（`store.py:1343` `base = publish.stage_base(paths, ulid) if update else None`），有未發佈的 outbox 條目就繼承它的基底（`publish.py:40-43`）。
- 結束碼：`src/agora/cli.py:63-76`；README 的表 `README.md:206-218`。背景上傳時 7／8 不能追溯（695 設計 C-8）。寫後換成別 owner 的上傳器：`cli.py:329-333`（`publish.OWNER_MISMATCH`）與 `cli.py:3979-3996`（`agora-uploader-owner agora:<ULID>`＋`{"id": …, "code": "owner-mismatch"}`，0 變 7）。
- 逾時：`cli.py:4002-4003` `_FAIL_CLOSED_ACTIONS = ("continue", "delete", "edit")` 才讀 `AGORA_REMOTE_DEADLINE_SECONDS`；README `:216` 的 11＝「逾時不寫入的命令（fail-closed）回 11」。
- 寫鎖：`src/agora/cas_edit.py:32` `class EditLockTimeout(store.StoreError):`（預設 10 秒，`cas_edit.py:26`）；今天落到 `main` 的 `StoreError`→2，`--session` 要自己 catch 轉成 `LockedError`（`cli.py:92-113`）。
- 上傳器鎖：`background.uploader_owner`（`src/agora/background.py:61-76`）只讀 `upload.lock` 的內容，不管有沒有人持鎖；`store.hold_upload_lock` 取到鎖時才 `lock.truncate(0)`（`src/agora/store.py:1553` `# #728 C-5: whatever the previous holder (a crash too) left is not ours`）。所以沒人持鎖時，被 kill -9 的上傳器留下的 owner 行還讀得到（審查探針 D）。
- capabilities：`src/agora/fingerprint.py:19` `"version": 12,`；CLI 旗標放 `cli` 段（`fingerprint.py:37-49`）。釘版本號的既有測試有三個：`tests/unit/test_claude_fingerprint_779.py:115`、`tests/unit/test_push_directed_list_789.py:494`、`tests/unit/test_push_stderr_792.py:126`（都是 `== 12`；在提到 capabilities 的測試檔裡，符合 `\[['"]version['"]\] *== *[0-9]` 的就這三行）。
- MLP 端（MyLinuxPool main，12-16 以 `gh api` 唯讀）：crash write-back 只傳 external id，`modules/sidecar/src/sidecar/core/core.py:9715-9717`；host 取 `modules/sidecar/src/sidecar/utils/machine_name.py` 的 `name = os.environ.get("POOL_NODE_NAME") or socket.gethostname()`，在 `modules/sidecar/src/sidecar/entry/wiring.py:124` `host = machine_name()` 算一次、傳進 `_build_session_lease(config, host=host)`；`_own` 在 `modules/sidecar/src/sidecar/services/session_lease/supervisor.py:77-78` `return lease is not None and (lease.owner_id, lease.host) == (self.owner_id, self.host)`；租約經 agora CLI 取得，`adapters/session/agora/agora_lease.py` 的註解 `# Identity: agora reads the owner from ANGAREION_IDENTITY and the host from the machine.`；能力判斷 `model/session_lease.py` 的 `_capability_holds` 只看欄位（C-27）。

## 2. 模組切割

| 模組 | 新增／改動 | 職責 | 不做 |
|---|---|---|---|
| `session_writeback.py`（新） | 估 250～400 行 | `--session` 的寫前判斷，三個函式（流程見下）：`check_target(...) -> Target | Refusal`（第 2～4 步：接續紀錄、本機前提、基底快照、遠端）；`check_lineage(...) -> Refusal | None`（第 5 步：來源關係、變少）；`recheck(paths, target) -> Target | Refusal`（第 7 步，鎖內、純本機，可能回傳改過基底的 `Target`）。`Target` 帶 `ulid`、檢查時的 `header`、快照 `(B, O_md5)`、`base`、`remote_md5`；`Refusal` 帶 code／exit／marker | 不匯出 E、不 stage、不上傳、不印、不取寫鎖、不取得或接手租約、不組 header |
| `lease.py` | 加公開的唯讀方法 `Leases.held(value) -> dict`（回傳形狀見下） | 一次一層定向列表（＋有租約時一次 `lease.json` 下載）；看到租約時建 `lease-seen` 記號（建不起來回 `lease: "unreadable"`）。與 `inspect` 共用的只有「從一次 look 下載並驗證 `lease.json`」那一段（抽成內部 `_read_holder(drive, ulid, look)`）；`_look`／`gate`（發佈熱路徑）**不動** | 不寫、不刪、不接手租約 |
| `publish.py` | 加公開的 `base_snapshot(paths, ulid) -> (base, outbox_md5)` | 包 `stage_base` 與 `store._outbox_session_md5`，讓新模組不碰私有名稱 | — |
| `agents/base.py` | 搬入 `content_turn_count`（原 `cli._content_turn_count`，cli 改 import 它） | 有內容的輪數 | — |
| `store.py` | `stage(..., base=_UNSET)`（關鍵字，預設照舊） | 呼叫方指定寫進 `.update` 的基底；不給時照今天 `stage_base` | — |
| `store.py` | 加 `read_raw_readonly(paths, drive, ulid, header) -> bytes`（PR-1 審查 H-1） | 讀 header 指名的 raw 並驗證：mirror 有完整的就讀本機；否則段下載到 `state/read-segments/` 的暫存目錄、段名先過 `_safe_basename`／`_is_segment_name`、逐段驗 md5、在記憶體接起來；段已被 Drive 清掉時丟 `StoreError` 並標 `segments_gone` | 不寫 mirror（不快取、不覆寫 `session.md`）、不追新的 manifest |
| `cli.py` | 改 | 解析 `--session`；`--session` 時 `recover_pending(notice_only=True)`、讀 `AGORA_REMOTE_DEADLINE_SECONDS`；`_import_into`：`check_target`→匯出 E（一次）→`check_lineage`→no-op 判斷→取寫鎖→`recheck`→組 header→`_save(update=True, kind="continue", base=target.base)`；印 marker；continue 寫回與 `--session` 共用的 header 欄位抽成 `_apply_writeback_fields` | 判斷不放這裡（`cli.py` 已 4249 行） |
| `lease.py`／`background.py`（PR-H） | 改 | `host_id()`；上傳器鎖記 owner＋host | — |
| `fingerprint.py` | 改 | capability 欄位與版本號 | — |

依賴方向（不得成環）：`cli → {session_writeback, cas_edit}`（`cli → background` 是既有的 lazy）；`session_writeback → {lease, publish, store, header, errors, agents.base}`；`session_writeback` 不 import `cli`、`cas_edit`、`background`（v3 拿掉了寫前的上傳器 owner 檢查，N-2）。私有名稱只留在既有的模組內部（`lease` 本來就用 `store._directed_look`，`publish` 本來就用 `store._outbox_session_md5`）。與總圖一致（同 `fork_ops`／`cas_edit` 的位置，D-61）。

`Leases.held(S)` 的回傳（N-11）：

```
{"folder": "alive" | "gone" | "orphans" | "empty" | "failed",   # store._folder_state 的五種
 "remote_md5": str | None,          # 列表裡 session.md 的 md5
 "lease": "none" | "mine" | "mine-expired" | "other" | "unreadable",
 "holder": dict | None,             # 驗證過的 lease.json
 "error": StoreError | None,        # folder == "failed" 或下載失敗時；rclone 失敗帶 returncode
 "deadline": DeadlineExceeded | None}
```

`mine`／`other` 以 `Leases._who()` 比 `(owner_id, host)`；`mine-expired` 是自己但 `now >= expires_at`。「不接手」與「無租約＝`lost`」是 `session_writeback` 把這個回傳對應到結束碼的規則（§4.1 第 4 步），租約內容的驗證只有 `lease.validate` 一份（M-7）。PR-1 的驗收要跑全部 `tests/unit/test_lease_*.py`（`_read_holder` 從 `inspect` 抽出）。

**E 只匯出一次**（N-5）：`cli._import_into` 的順序是 `check_target` → **cli 匯出 E 一次**（與今天的 import 同一段：有 `export_increment` 的 agent 用 S 的 cursor，`store.read_cursor(paths, S)`；`_cursor_ok(...) and cursor["agent_session_id"] == session_id`（`agents/claude.py:877`）保證 cursor 不屬於 E 時退回整份切）→ `check_lineage(paths, index, target, agent, exported, drive)` → no-op 判斷 → 取寫鎖 → `recheck` → 組 header → `_save(..., plan=…, base=target.base)`。`exported`／`increment` 留在 cli，不進 `Target`；比對「變少」用的與寫進 S 的是同一份匯出。

## 3. 介面

### 3.1 指令

```
agora import session --external-session-id <E> --agent opencode|claude|agy|codex --session <S>
                     [--header-file F] [--header K=V]... [--add-tag T]...
```

- `<S>` 接 `agora:<ULID>` 或裸 ULID（`lease.session_id` 的同一個解析）。
- 帶 `--session` 時：`--external-session-id` 恰好一個（不接逗號分隔的多個）；不能同時帶 `--as-new`；其他指令收到 `--session` → exit 1（同 `--add-tag` 的既有做法）。
- 帶 `--session` 時讀並驗 `AGORA_REMOTE_DEADLINE_SECONDS`（預設 60），在任何 IO 之前（`_prepare_deadlines` 的 C-2 規則，無效值 exit 1）；不帶時不讀（照今天）。
- 不帶 `--session`：行為逐位元組不變（C-12）。

### 3.2 語意：「取代」，header 與 continue 寫回同一個配方

寫回＝S 原地換成 E 的匯出，ULID 不變：

- body、raw：E 的匯出整份取代（不是追加；claude 的增量 raw 照既有 `plan` 機制，`cursor_ulid` 是 S）。
- header：在 S 的**最新** header（取 S 的寫鎖後重讀，#684 C-12）上，套用與 continue 寫回**相同**的欄位（`cli.py:1985-2003` 抽成 `_apply_writeback_fields`，兩邊共用）：`agora.source`＝E；舊來源不同時追加進 `previous_sources`；`relation` 是 `merge` 時改 `continue` 並拿掉 `merge` 與 `status`；`updated_at`、`generated`（actor＝E 的 agent／model）；`sources` 把 `<agent>:<E>` 放第一個並去掉同 agent 的舊項；缺 `description` 時補。最後疊 `--header-file`／`--header`／`--add-tag`。理由：內容就是 S 的接續，header 該說的事與 continue 寫回相同；既有 import 原地更新只改 `source`／`updated_at` 是 import 自己的事，不改（L-13）。
- 與既有「同一 external id 再 import」的關係：`--session` 只指定目標並加上檢查。差別：目標由呼叫方指定（不用 `by_source`）；**不套分支規則 S7**（S 有非 fork 子 session 也原地寫，與 continue 寫回一致；分支等於另存新 ULID，正是要禁止的）；任何寫前拒絕都不寫任何東西。
- 以 update 寫入：`_save(update=True, kind="continue", base=target.base)`。`base` 是寫前驗過的基底（§4.1），不讓 `stage` 重讀（H-2）。kind 用 `continue`，若上傳時 S 已被刪，既有救援以 continue 的關係另存（R-3）。

### 3.3 結束碼與輸出

兩類結果以 stdout 分辨：**寫前（stdout 空，什麼都沒寫）**與**寫後（stdout 是 `agora:<S>`，S 的新版本已在本機 mirror＋outbox）**。7／8 兩類都可能出現，意思不同（H-3）。

**寫前**

| exit | code（JSON `{"id": "agora:<S>", "code": …}`） | stderr 機器行 | 何時 |
|---|---|---|---|
| 1 | — | 無（中文說明） | 參數錯；E 沒有訊息 |
| 1 | `not-local`、`deleted`、`old-format`（含 S 的舊 raw 交給 agent 解析失敗，N-12）、`source-elsewhere`、`less-content` | `agora-writeback-refused agora:<S>` | 確定做不到；本指令不同步，所以重試同一個指令沒有用（`not-local` 在同步之後可能會變，見 §8 M-2） |
| 2 | — | 無 | agent 匯出失敗、非預期錯誤 |
| 4 | — | `agora-locked agora:<S>`（既有，不帶 JSON；之後的中文說明分「正在接續」與「寫鎖逾時」兩種，N-13） | S 正在這台機器上被接續（鎖外、鎖內各查一次）；或 S 的寫鎖等了 `AGORA_EDIT_LOCK_TIMEOUT` 仍被占（L-10） |
| 7 | `occupied`、`lost`、`stale-base` | `agora-lease-conflict agora:<S>`（既有） | 租約不是自己有效持有；或 Drive 的版本不是這次寫回所依據的；或 E 已是 S 的舊來源（J-3） |
| 8 | `unverified` | `agora-lease-unverified agora:<S>`（既有）；離線時先印 `agora-remote-offline agora:<S> rc=<n>`，逾時先印 `agora-deadline import-session agora:<S> budget_seconds=<N> elapsed_seconds=<N>` | 離線、查詢失敗、逾時、租約讀不懂、沒有身分、基底未知、資料夾是空的、需要下載舊 raw 卻下載失敗；舊 raw 的段已被 Drive 清掉（Drive 有回答、列表裡沒有那些段：**不印** `agora-remote-offline`，不是離線；重試時從頭再檢查）；或鎖內快照變了、且不是「O 剛送完」（N-3，重試時從頭再檢查） |
| 8 | `pending` | `agora-writeback-refused agora:<S>` | S 有一筆沒人持鎖、還沒補存的接續紀錄（M-5） |
| 14 | — | `agora-remote-miss agora:<S>`（既有，不帶 JSON） | Drive 明確沒有 S：資料夾不在（`gone`），或只剩沒有 `session.md` 也沒有 `lease.json` 的檔（`orphans`） |

**寫後**（stdout `agora:<S>`）

| exit | 何時 |
|---|---|
| 0 | 已交給背景上傳器，或 inline 已上 Drive；或內容沒變且 S 沒有待送的版本 |
| 3 | 上傳器起不來，或 inline 沒送完（既有） |
| 7 | inline 上傳被拒（`occupied`／`lost`／`stale-base`，`agora-lease-conflict`）；或正在跑的上傳器屬於別的 owner（`owner-mismatch`，`agora-uploader-owner`，既有 `_save`→`publish.OWNER_MISMATCH`→`_owner_mismatch_exit`，marker 只印一次）。條目在 outbox 等同 owner 的上傳器，沒有被拒 |
| 8 | inline 上傳時 `unverified` |

寫後的 7／8 沿用既有 `_emit`／`_owner_mismatch_exit`，marker 與 JSON 與 push／發佈相同。背景上傳（預設）的寫後拒絕不會反映到結束碼（仍是 0），結果在 `publish-results.jsonl`。

需求列的六種失敗對照：目標不存在→14（Drive 沒有）或 1 `not-local`（本機沒有）；已刪除→1 `deleted`（本機刪了、待 purge）或 14（他機刪了）；被他機持有租約→7 `occupied`；離線→8；external id 與目標不屬同一來源→1 `source-elsewhere`，或 7 `stale-base`（J-3）；雲端較新→7 `stale-base`。

`owner-mismatch` 只在寫後出現（N-2）：寫前要判斷「上傳器屬於別的 owner」必須先證明有人持有 `upload.lock`，而今天唯一的探測 `uploader_is_running` 會取鎖並 `truncate`、寫 `upload.lock.info`，違反「寫前不寫」；只讀內容又會被 kill -9 留下的殘留行騙成假 8（崩潰後寫回正是本指令的情境）。寫後的 `owner-mismatch` 不是拒絕：條目已在 outbox，等同 owner 的上傳器送出（#728 C-5），sidecar 照「寫後」處理。

不用 11／13 的理由（M-6）：工單要求「離線或不明→8」；11／13 是讀取指令與 fail-closed 編輯的分類，`import --session` 是寫入路徑，沿用寫入路徑租約檢查的語意（#744 C-17：逾時＝`unverified`）。sidecar 處理 `import --session` 時只需要 8＝稍後再試。14 沿用，因為「Drive 明確沒有」是確定的答案，寫入路徑的碼裡沒有對應的。README 的 11 列加一句「`import --session` 例外：逾時回 8，`agora-deadline` 行照印」。`capabilities.cli.deadline_exit_code` 仍是 11（`fingerprint.py:46`），它說的是其他指令；呼叫方要**以結束碼分類、機器行只當資訊**（§8 M-2，N-9）。

### 3.4 capabilities

- `cli.import_session_flag: true`（boolean；沒有這個鍵或不是 `true` 就是不支援）。放 `cli` 段，與 `show_local_only_flag`、`show_remote_flag` 同類。
- `capabilities.version` 加一（PR-1 單獨合入時 12→13）。版本號不授予能力（MLP 的 C-27），sidecar 只看欄位。
- PR-H 加 `capabilities.lease_host_env: true`、`capabilities.lease_host_env_name: "AGORA_LEASE_HOST"`（與 `lease_owner_env`／`lease_owner_env_name` 同形），版本再加一。兩個 PR 的順序不定，所以**測試只對欄位精確比對，版本號只斷言 `>=`**；今天釘 `== 12` 的三個測試（§1.2）改成 `>=`，並加一個守門測試，擋住之後又有人釘版本號（C-13、C-H3，N-4）。

## 4. 判斷流程與「他機已前進不覆寫」

### 4.1 順序（第 1～6 步不寫任何東西；任一步被拒就結束）

1. **參數**（C-1）；讀 `AGORA_REMOTE_DEADLINE_SECONDS`，建一個期限 D，第 4、5 步的 Drive 呼叫都用 `store.Drive(paths, deadline=D)`。
2. **接續紀錄**（M-5）：帶 `--session` 時 `main` 的 `recover_pending` 只發通知（`notice_only=True`），不補存任何紀錄。`store.continuing(paths, S)`→4；`pending/<S>.json` 存在但沒人持鎖→8 `pending`。
3. **本機前提與基底快照**（C-3）：S 不在本機索引→1 `not-local`；S 在本機刪除佇列（`store.queued_for_trash`）→1 `deleted`；S 的 raw 不是本版能讀的格式→1 `old-format`。（不在寫前判斷上傳器的 owner，見 §3.3 末，N-2。）記下快照 `(B, O_md5) = publish.base_snapshot(paths, S)`。這一步在任何同步之前（J-2）。
4. **遠端**（C-5～C-8），`Leases.held(S)`（一次一層定向列表；有 `lease.json` 時再下載一次）：
   - 查詢失敗→8（＋`agora-remote-offline`）；期限用完→8（＋`agora-deadline`）。
   - `gone`，或 `orphans` 且沒有 `lease.json`→14；`empty`→8（空資料夾不是證據，`store._folder_state` 的 #152 B1）；有 `lease.json` 沒有 `session.md`→8。
   - 租約（J-1）：沒有→7 `lost`；讀不懂→8；身分取不到→8；`(owner_id, host)` 不是自己→7 `occupied`（不論是否過期；前景**不接手**）；自己但 `now >= expires_at`→7 `lost`；自己且未過期→通過。
   - 基底，**依序**判斷（N-1）：R 未知（列表沒有 md5）→8；O 存在且 **R＝O_md5**（O 其實已上 Drive，崩在確認之前，J-695-28）→`base = R`（把這次寫入的基底改成 Drive 現有的 O，與上傳器的 `publish.rebase_waiting` 同義；H-1）——O 是沒有 `.update` 的新建條目、B 因此未知時也走這一條；B 未知→8；**R＝B**→`base = B`；其他→7 `stale-base`。
5. **E 與來源關係**（C-4）：cli 匯出 E（只此一次）；`index.by_source(agent, E)` 含 S 以外的 ULID→1 `source-elsewhere`；`f"{agent}:{E}"` 在 S 的 `previous_sources`→7 `stale-base`；內容變少（`agents.base.content_turn_count`）→1 `less-content`。比對要讀 S 的舊 raw：mirror 有就讀本機；沒有就經 `store.read_raw_readonly` 下載（同一個期限 D）：段下載到 `state/read-segments/` 底下的暫存目錄、逐段驗 md5 後在記憶體接起來、用完即刪，**不快取進 mirror、不改 mirror 的 `session.md`、段不在時不追新的 manifest**。不用 `store.fetch_raw` 的理由（PR-1 審查 H-1）：它在段被清掉時會下載新的 `session.md` 蓋掉 mirror，被拒的寫回因此改了 mirror，重試時就拿他機的新版當基底而覆寫。下載失敗→8（rclone 失敗另印 `agora-remote-offline`）；段已被 Drive 清掉→8（不印 `agora-remote-offline`）；逾時→8（＋`agora-deadline`）；讀到了但 agent 解析失敗（`AgentError`）→1 `old-format`（重試不會變）；不 fail-open（M-4、N-12）。這一步排在遠端檢查之後：離線時第 4 步先回 8，不會落到這裡變成 2。
6. **no-op**（N-10）：E 的 raw md5 等於 S 的 `agora.raw.md5`、S 的 `agora.source.session_id` 已是 E、而且沒有 `--header-file`／`--header`、`--add-tag` 也不會加出新 tag（與今天 `cli.py:908-911` 的判準同形，只多一條 source）→不 stage（`_apply_writeback_fields` 一定會動 `updated_at`／`generated.at`，所以不拿組好的 header 比）；印 `agora:<S>`；O 存在就交給上傳器，結束碼照 `_emit`（0／3／7／8），沒有 O 就 0（C-10；修掉 P6 的「卡著也回 0」）。
7. **寫入**（C-9、C-11）：取 S 的寫鎖（`cas_edit.session_write_lock`，逾時→4）。鎖內 `recheck`：再查一次 `store.continuing(paths, S)`→4；再取一次快照 `(B2, O2) = publish.base_snapshot(paths, S)`（零網路），與第 3 步的 `(B, O_md5)` 比（N-3）：
   - 相同→照第 4 步的 `base`。
   - **O 剛送完**：第 3 步有 O、現在沒有，且 `B2＝O_md5`（O 確認後 mirror 就是 O）→上傳器已確認 Drive 是 O，`base = O_md5`（第 4 步若是 `R＝B` 而得 `base = B`，這裡要改成 O_md5，否則上傳時 `stale-base`）。
   - 其他變化（例如別的行程在這之間 stage 了 S、或同步改了 mirror）→8 `unverified`（寫前，什麼都沒寫；sidecar 稍後重試時從第 1 步重新檢查）。不回 7：本機狀態變了不代表 Drive 前進，確定拒絕會造成不必要的分叉。

   通過後重讀最新 header、`_apply_writeback_fields`、疊使用者欄位，`_save(update=True, kind="continue", base=target.base, upload=False)`；`base` 有給時 `_save` 不套 `never_confirmed` 的降級（`cli.py:294` `update = update and not store.never_confirmed(...)`）：第 4 步已確認 Drive 有 S，O 即使是沒有 `.update` 的新建條目（崩在確認前），這筆也必須是帶基底的 update，否則上傳時不比基底；放鎖後交給上傳器，結束碼照 `_emit`／`_owner_mismatch_exit`。上傳時 `publish.refuse` 照常再檢查租約與基底（`base_check(target.base, R_now)`）。`--session` 路徑在第 4 步之後、取鎖之前呼叫 `fork_ops.hit_test_hook("import_session_before_lock")`（新 hook 名，給 C-7(e)～(h)、C-15 用；正式執行時是空操作）。

### 4.2 為什麼不能只比 mirror：與 #800 一起看

#800 的洞是「mirror 比雲端舊、outbox 空，mirror push 把舊內容推上去」，只在**不受管**的 session 成立：`publish.refuse_mirror` 只對受管的比基底（`publish.py:97`，受管與否由 `lease._look` 判定，`lease.py:193-194`、`:207-210`）。

本設計的寫回路徑：

- **不走 mirror push**：寫回一律是 outbox 的 update（stage→上傳器），上傳時再過一次 `publish.refuse`（受管：租約＋基底）。
- **不寫不受管的 session**（J-1）：沒有租約就 7，所以 #800 的前提在這條路徑上不存在。
- **mirror 比雲端舊**：B（舊）≠ R（新）→7 `stale-base`，不寫。與 #800 方向相反——拒絕，不覆寫。
- **mirror 被同步更新成雲端新版**（比 mirror 的盲點）：
  - 本指令自己不同步（J-2），B 在任何同步之前讀。
  - **寫進條目的基底就是驗過的那個**（`stage(base=target.base)`），不是 stage 當下重讀的 mirror md5。第 4 步之後、第 7 步之前即使同機別的行程把他機新版 R2 拉進 mirror：鎖內快照不符→8（寫前，什麼都沒寫；重試時第 4 步會看到 R2≠B 而 7）；就算漏過鎖內比對（同步不取 session 寫鎖，比對與 stage 之間仍有極小空檔），條目的基底仍是 B，上傳時 `base_check(B, R2)`→`stale-base`，不覆寫（H-2）。
  - 要求自己**有效**持有租約：守租約的寫者在我方租約有效期間發佈會被 `occupied` 擋下。
  - 剩下的缺口是 R-1（我方租約過期→他機接手、發佈、釋放→我方重新取得租約→**在第 3 步之前**同步更新了 mirror→寫回）。這時 B＝R2 是被騙過的基底，agora 不知道這段對話何時開始，自己關不掉；已知限制，緩解靠 MLP 的 M-3，根治在 #828（§11）。
- **outbox 檢查之後才有人 stage**（#800 的第二個形狀）：本路徑在 S 的寫鎖內 stage，與同機的 continue 寫回、`edit` 互斥（#684 C-12），並在鎖內重查快照。

結論：本路徑**不新增**會覆寫雲端新版的路徑；#800 本身（既有 mirror push 的不受管覆寫）不在本單修。

### 4.3 J-1 選「只比基底」的反例

不受管的 S；機器 N 正在 `continue` S（還沒寫回）；機器 M 的 sidecar 以 `--session S` 寫回崩潰的對話，R＝B 通過、上了 Drive；N 稍後寫回：N 的基底 ≠ R，但不受管不比基底，照 last-writer-wins 覆寫——M 寫回的內容從 S 上消失，沒有任何人收到拒絕。J-1 的做法在同樣情境回 7，sidecar 保留分叉，內容都在。

## 5. 對 MLP 的影響

### 5.1 一般

- `mode=off`（沒有租約）時，`--session` 一律 7 `lost`：sidecar 照今天的做法分叉。`--session` 只在 sidecar 持有 S 的租約（enforce／best_effort）時有用。
- 寫前拒絕**絕不建立任何 session**；要分叉的是 sidecar：收到寫前的確定拒絕後自己再跑一次不帶 `--session` 的 import。

### 5.2 寫後被拒（H-3）

寫後被拒時，E 的內容已經是 S 的本機版本（mirror＋outbox），而且本機索引裡 S 的來源已是 E。這時：

- **不要分叉**。內容不會丟（在 S 的 outbox），分叉只會讓 E 的內容出現兩份（N-7：此時不帶 `--session` 的 import E 多半以 `by_source(E)` 找到 S 而原地更新；S 有非 fork 子 session（S7）或被標成雲端沒有（`store.py:4013-4016`）時才會另存，所以不是「做不到」，而是不該做）。
- **晚到的上傳是安全的**：條目的基底固定是寫入時的 `base`。`occupied`／`lost`／`unverified` 之後由上傳器自動重試，只有在租約回到自己手上、且 Drive 仍等於基底時才會送上去，所以不會蓋掉別處的新進度。`stale-base` 是確定的：Drive 只會往前走，基底不會再相等，這筆永遠不會上傳（不覆寫，但卡在 outbox）。
- **卡住的 `stale-base` 怎麼辦**：agora 今天沒有撤回 outbox 條目的指令；照 #695 設計 C-6 的「人工 pull 重做」程序處理（停 uploader、把 `outbox/<S>` 等搬到保全位置、pull、重做）。**本設計不新增指令、不新增結束碼**，理由：`stale-base` 的寫後被拒只在 (a) inline 上傳、(b) 寫前檢查後的空檔裡他機發佈時出現；sidecar 用背景上傳，(b) 是秒到分鐘級的空檔（含匯出 E 的時間），(a) 不會用到。`owner-mismatch` 不是拒絕，條目會等同 owner 的上傳器送出。要不要做「撤回 outbox 條目」的指令（例如 `agora outbox withdraw session <S>`：把條目移到 `.bad`、從 Drive 重新 pull S）交 PM 另開單；做的話它是獨立的新指令與新 PR，不改本單的 PR 切分。
- 卡住之後的後果（複審記下）：之後每次 `--session S` 都會在第 4 步得 7 `stale-base`，sidecar 每次都分叉；同機對 S 的 continue／edit 寫回也會一直被擋。這是 #695 既有的「卡住的 outbox 條目」性質（R-6）；sidecar 只能從 `publish-results.jsonl` 看到。
- sidecar 該做的：stdout 有 id＝已寫進 S，不分叉；最終結果讀 `publish-results.jsonl` 裡 S 的行：`sent`＝完成；`refused` 且 code 是 `occupied`／`lost`／`unverified`＝等上傳器重試；`refused` 且 `stale-base`＝卡住，記 ledger 並交人處理；`rescued`＝S 在上傳時被刪，內容另存成 `rescued_as`。

## 6. 契約（給實作；每條一個轉紅測試）

測試一律在 `tests/unit/`（`import _guard`），用 `tests/fakes/fake_rclone.py`、`AGORA_UPLOAD=inline`（另標 detached 的除外）、`AGORA_NOW`、`AGORA_LEASE_SETTLE=0`；租約直接寫進假 Drive 的 `agora/sessions/<S>/lease.json`（同 `test_lease_publish_695.py`）。agent 用 codex 的假 rollout（`test_agent_codex.py` 的 `rollout`／`lab`）。「寫前，什麼都沒寫」一律斷言：S 的 mirror（`session.md` 與 raw 快取）與 outbox 位元組不變、`pending/` 不變（含舊的 `*.json.tmp`）、本機索引的 ULID 集合不變、假 Drive 上 S 的檔案不變，且 calls.log 沒有寫入子命令（`copy`／`copyto`／`deletefile`／`delete`／`purge`／`mkdir`／`move`）；測試前確保 outbox 只有本案要的條目（指令開頭會啟動上傳器送其他待送的東西，那不屬於本案）。寫前允許的本機寫入只有兩處：看到租約時的 `state/lease-seen/<S>` 記號，以及 `read_raw_readonly` 的暫存目錄 `state/read-segments/`（用完即刪；被殺而殘留的，一天後由下一次讀取清掉）。

| # | 契約（輸入→輸出或錯誤） | 轉紅測試 |
|---|---|---|
| C-1 | `--session` 只給 import：`--external-session-id a,b --session S`、`--as-new --session S`、S 不是 ULID、別的指令帶 `--session`、`AGORA_REMOTE_DEADLINE_SECONDS=abc` → exit 1，什麼都沒寫 | 五個參數化案例；拿掉任一檢查即紅 |
| C-2 | **寫前拒絕不新建、不寫**：§3.3「寫前」表的每一列，都不會讓本機索引、mirror、outbox 或 Drive 多出 ULID，stdout 為空；S 的 mirror（含 `session.md`）位元組不變（PR-1 審查 H-1）。唯一會在之後出現新 ULID 的是上傳時 S 剛被刪的救援（R-3，記在 `rescued_as`），不屬於本條 | 參數化寫前表所有原因，比對呼叫前後的 ULID 集合與 stdout；把任一拒絕改成落回 `by_source`／新建即紅 |
| C-3 | 本機前提：不在索引→1 `not-local`；在刪除佇列→1 `deleted`；舊格式 raw→1 `old-format`；`pending/<S>.json` 被他人 `flock` 住→4（P8 是今天的反例）；`pending/<S>.json` 存在沒人持鎖→8 `pending`，且該紀錄、以及另一個 session 的未持鎖紀錄都原封不動（`--session` 不補存）；`upload.lock` 裡有別 owner 的殘留行、**沒人持鎖**→不因此拒絕（照常通過，`--session` 寫前不讀、不 truncate `upload.lock`，檔案位元組不變；N-2） | 六案；把 `recover_pending` 改回補存、或在寫前讀 `uploader_owner` 判 8 即紅 |
| C-4 | 來源關係：E 已是另一個 ULID T 的來源→1 `source-elsewhere`；`<agent>:<E>` 在 S 的 `previous_sources`→7 `stale-base`；E 的有內容輪數少於 S→1 `less-content`；S 的舊 raw 交給 agent 解析丟 `AgentError`（monkeypatch `agent.turns`）→1 `old-format`；E 只被匯出一次（計數 `agent.export`／`export_increment` 的呼叫）；都什麼都沒寫 | 五案；把 `less-content` 改回 fail-open、或匯出兩次即紅 |
| C-5 | 遠端存在：假 Drive 沒有 `sessions/S/`→14＋`agora-remote-miss agora:<S>`；只剩一個 `seg-*`→14；空資料夾→8；只剩 `lease.json`→8 | 四案；把 `empty` 當 14 即紅（L-9） |
| C-6 | 租約（J-1）：無 `lease.json`→7 `lost`；他人（owner 或 host 不同，含已過期）→7 `occupied`；自己但已過期→7 `lost`；壞的 `lease.json`→8；無身分→8；自己有效→通過。看到租約後 `state/lease-seen/<S>` 存在；前景不寫、不刪 `lease.json` | 六案＋斷言 calls.log 沒有對 `lease.json` 的寫入；拿掉 host 比對（P6b）即紅 |
| C-7 | **他機已前進不覆寫**，自己有效租約下：(a) Drive 的 `session.md` 是另一版（R≠B，沒有 O）→7 `stale-base`，Drive 不變；(b) 本指令不呼叫 `store.sync`（monkeypatch 成被呼叫就失敗）；(c) O 已在 Drive（把 O 的 `session.md` 放上假 Drive，R＝O_md5≠B）→通過，新條目 `.update` 的基底＝R，inline 上傳 exit 0、Drive＝mirror（審查者 B1 的反例：基底若繼承 O 的舊基底即 7 而轉紅）；(c2) 同 (c) 但 O 是沒有 `.update` 的新建條目（B 未知）→同樣通過並寫出基底＝R 的 `.update`（N-1：把「B 未知→8」排在前面即紅）；(d) 列表沒有 `session.md` 的 md5→8；(e) 在 hook `import_session_before_lock` 把 mirror 的 `session.md` 換成 R2 的內容→8，什麼都沒寫；(f) 他機發佈 R2、同機同步進 mirror：hook 裡**同時**把假 Drive 的 `session.md` 與 mirror 換成 R2，並 monkeypatch `recheck` 原樣回傳 target（拿掉鎖內比對）→寫入的條目基底仍是 B，inline 上傳 7 `stale-base`，Drive 仍是 R2（N-6：只換 mirror 不換 Drive 時，正確實作會上傳成功，不能拿來測）；(g) O 存在、R＝B（O 還沒上 Drive），hook 裡跑一次 `store.upload_batch` 把 O 送完→鎖內判定「O 剛送完」，新條目基底＝O_md5，inline 上傳 exit 0（N-3：鎖內一律回 7／8 或不改基底即紅）；(h) hook 裡用 `agora edit` 對 S 加一個 tag（別的寫入在中間 stage）→8，E 沒寫進去 | 九案；(c)(c2) 對 H-1／N-1、(e)(f) 對 H-2，把 `base=` 改回讓 `stage` 重讀即 (f) 紅 |
| C-8 | 離線與期限：`FAKE_RCLONE_FAIL=<S>`→8，stderr 有 `agora-remote-offline agora:<S> rc=1` 與 `agora-lease-unverified agora:<S>`；`AGORA_REMOTE_DEADLINE_SECONDS` 設小＋`FAKE_RCLONE_DELAY`→8＋`agora-deadline import-session agora:<S>`；**mirror 沒有 S 的 raw**、列表與租約都通過、raw 段下載失敗（`FAKE_RCLONE_FAIL=seg-`）→8＋`agora-remote-offline`；mirror 沒有 raw、段已從 Drive 清掉（404）且 Drive 的 `session.md` 在檢查之後換成 R2→8、**不印** `agora-remote-offline`、mirror 的 `session.md` 位元組不變，段回來之後重試→7 `stale-base`、Drive 仍是 R2（H-1）；`read_raw_readonly` 讀過之後 mirror 底下沒有新檔（L-1）；五案都什麼都沒寫 | 五案；第三案把下載失敗分類成 2、第四案改回 `fetch_raw` 即紅 |
| C-9 | 寫入語意：通過後 S 的 ULID 不變；body／raw＝E 的匯出；`agora.source.session_id`＝E；原來源進 `previous_sources`；`generated.by` 是 E 的 actor；`sources[0].id`＝`<agent>:<E>`；`--add-tag` 只加不減；S 是 merge 時 `relation` 變 `continue`；S 有非 fork 子 session 時仍原地寫；Drive 的 `session.md`＝mirror；continue 寫回的既有測試照過（共用 `_apply_writeback_fields`） | 一案驗欄位＋一案帶子 session；拿掉任一欄位或改回 S7 分支即紅 |
| C-10 | no-op（§4.1 第 6 步的定義）：raw md5 相同、source 已是 E、沒有使用者欄位變動→不 stage；raw 相同但 source 不是 E→照常寫（source 改成 E）；沒有 O→0；有 O（先用他人租約讓它卡住，再換成自己的）→交給上傳器，結束碼反映上傳結果，且 Drive＝mirror（修 P6） | 三案 |
| C-11 | 寫後：inline 下前景檢查之後、上傳之前把租約換成他人的（`fork_ops.hit_test_hook("save_continue_after_stage")`）→7，stdout 有 `agora:<S>`，outbox 留著，Drive 不變；另一個行程**真的持有** `upload.lock` 的 flock 並記錄別 owner（同 `tests/unit/test_lease_owner_728.py` 的做法）→7＋`agora-uploader-owner`（只一行，N-8）、stdout 有 id、條目在 outbox；detached→0，之後 `publish-results.jsonl` 出現 S 的一行 | 三案；detached 案等上傳器結束（有界輪詢，不靠 sleep 猜） |
| C-12 | 不帶 `--session` 完全不變：同一 external id 再 import 原地更新、不同 id 新建、他人租約下 inline 回 7（P2／P4／P5 的形狀）；import 仍補存全部未持鎖的接續紀錄 | 既有 `test_import_*`、`test_lease_publish_695.py` 必跑＋四個斷言 |
| C-13 | capabilities：`cli.import_session_flag is True`；`capabilities.version >= 13`；其他欄位精確不變；離線、無副作用。把 `test_claude_fingerprint_779.py:115`、`test_push_directed_list_789.py:494`、`test_push_stderr_792.py:126` 的 `== 12` 改成 `>= 12`（它們不是在測版本號）；加守門測試：`tests/` 底下提到 `capabilities` 的檔案，沒有任何一行符合 `\[['"]version['"]\]\s*==\s*\d`（N-4） | 新測試斷言欄位；拿掉欄位即紅；守門測試在今天的 main 上會紅（三行），改完才綠 |
| C-14 | 機器行格式：`agora-writeback-refused agora:<S>` 是獨立一行，下一行是 `{"id": "agora:<S>", "code": "<code>"}`；7／8 用既有 marker 與 JSON；`agora-deadline`、`agora-remote-offline` 在租約 marker 之前 | 逐一比對；改 marker 字樣即紅 |
| C-15 | 寫鎖：另一個行程握著 S 的寫鎖超過 `AGORA_EDIT_LOCK_TIMEOUT`（測試設 0.1）→4，什麼都沒寫；鎖外檢查之後、鎖內之前開始接續（在 hook `import_session_before_lock` 裡 `flock` 住 `pending/<S>.json`）→4；兩案的中文說明分別是「寫鎖逾時」與「正在接續」 | 兩案（L-10、N-13） |
| C-H1 | （PR-H）`AGORA_LEASE_HOST` 非空即為租約 host（驗證同 `identity`，不合法不退回 hostname），未設或空字串用 `socket.gethostname()`；`lease.host_id()` 是唯一讀取點，`Leases._who()` 用它 | 設 `AGORA_LEASE_HOST=pool-node-x` 後 acquire 寫出的 `host` 是它、`--session` 對 P6b 的租約通過；設成含空白的值→`agora lease acquire` exit 2、發佈 8 |
| C-H2 | （PR-H）上傳器鎖檔記 `agora-uploader-owner/2 <owner> <host>`；owner 或 host 不同都算 #728 的 owner-mismatch；讀到 `/1` 的舊格式只比 owner | 兩案 |
| C-H3 | （PR-H）capabilities 加 `lease_host_env: true`、`lease_host_env_name: "AGORA_LEASE_HOST"`；`version` 只斷言 `>=`；C-13 的守門測試照過 | 欄位精確比對 |

測試策略：都是單元測試（假 rclone、假 agent、隔離目錄），不連真 Drive、不跑真 agent。claude 的增量 `plan` 只驗 `cursor_ulid` 是 S（一案，用既有的假 claude）。驗收門檻由 PM 定。

## 7. 租約 host 來源一致（PR-H；跨 repo）

現況：MAS 寫租約與判斷「自己的」都用 `socket.gethostname()`（`lease.py:272-273`）；sidecar 在 `entry/wiring.py:124` 算一次 `host = machine_name()`（`POOL_NODE_NAME` 優先），`_own` 比 `(owner_id, host)`（`services/session_lease/supervisor.py:77-78`）。租約由 agora 寫，host 是容器的 hostname；容器裡兩者不同時，enforce 下 sidecar 永遠認為租約不是自己的（全 409，工單原文；本環境未驗）。反過來，host 是節點名而 MAS 用 hostname 時，MAS 回 `occupied`（P6b）。

做法（J-4，w2 已接受變數名與優先序）：

- MAS 新增 `AGORA_LEASE_HOST`，規則與 `AGORA_LEASE_OWNER`（#728 C-3）相同：非空就用、不合法就錯（不悄悄退回）、未設或空字串用 hostname。只在 `lease.host_id()` 讀。MAS 不讀 `POOL_NODE_NAME`。
- MLP：capabilities 有 `lease_host_env` 才設；值取 wiring 時算好的那個 `host`（與 `_own` 用的同一個值），在 `lease_owner_env.py` 的 `merge_lease_owner_env` 同處設；`machine_name()` 回 `""` 時**不設**——此時 MAS 用 hostname，仍不一致，enforce 照舊 409（fail-closed，不猜）。
- 一致之後 `_own` 成立。切換前已寫下的租約 host 是 hostname：兩邊都會當成別人的，直到過期＋slack（TTL 600 時 690 秒，TTL 3600 時 3690 秒）。建議在 `mode=off` 時切換，或接受一個 TTL 的拒絕。
- 不動：session header 的 `agora.source.host`（`cli.py:266`，資訊欄位）與 sidecar 的 `host:` tag。

## 8. 與 MLP 的介面（w2 回覆已併入）

- **M-1 偵測**：`agora capabilities --json` 的 `cli.import_session_flag` 為 `true` 才帶 `--session`。**enforce／best_effort 下另要求 `capabilities.lease_host_env` 為 `true` 且 sidecar 已設 `AGORA_LEASE_HOST`**（L-12）：沒有 PR-H 時池裡的 host 不一致，`--session` 一律 7 `occupied`——不會更糟（sidecar 照舊分叉），但白跑一次 Drive 查詢。部署順序建議 PR-H 先於或與 PR-1 同時。舊 agora 收到 `--session` 回 2（P3），不會分叉。
- **M-2 結束碼的處置**（w2 已接受前三點）：
  - stdout 空（寫前）：1、7、14＝確定拒絕→sidecar 自己跑不帶 `--session` 的 import 分叉；4、8＝稍後再試（重試上限後分叉）；2＝照現行 retry。`1 not-local` 是「本指令不同步」下的確定拒絕：S 若只是還沒同步到這台（容器重建、cache 清過），之後的同步可能讓它出現；crash write-back 跑在原本那台機器，S 應該在本機，所以照確定拒絕分叉（L-11）。
  - 8 `pending` 的補救（N-14）：sidecar 跑一次會補存的一般指令（建議 `agora push session agora:<S>`：`main` 開頭的 `recover_pending` 會補存沒人持鎖的紀錄，`cli.py:4182`；推論，未實測），再重試 `--session`。
  - **以結束碼分類，機器行只當資訊**（N-9）：`agora-deadline` 行在 `import --session` 會配 8，不要看到這一行就當 11。請 w2 確認 sidecar 的分類不是靠 `agora-deadline` 行（待確認）。
  - stdout 有 `agora:<S>`（寫後）：**不分叉**；照 §5.2 讀 `publish-results.jsonl` 決定（`sent` 完成；`occupied`／`lost`／`unverified` 等重試；`stale-base` 卡住、記 ledger 交人；`rescued` 看 `rescued_as`）。寫後的 7（含 `owner-mismatch`：條目在等同 owner 的上傳器）與 8 同樣不分叉。
- **M-3 租約連續**（w2：可行）：寫回在 sidecar 啟動的 `reclaim_orphans` 進行，早於同一個 id 的下一次 open；sidecar 不在崩潰與寫回之間重新取得 S 的租約；sidecar 補唯讀的 `agora lease inspect`（MLP#2783），看到 `started_at` 晚於崩潰那段對話的開始就不帶 `--session`。依據：`acquire` 遇到自己的有效租約時原樣交回、不延長（`lease.py:354-355`），重新取得才會換 `started_at`。
- **M-4 host**：§7。

## 9. 架構清單（非作者審查照這份審）

- 模組切割：寫前判斷在 `session_writeback.py`；租約內容的驗證只有 `lease.validate` 一份，`Leases.held` 與 `inspect` 共用下載與驗證（`_read_holder`），`_look`／`gate` 不動；基底快照在 `publish.py`；`cli.py` 只解析、匯出 E（一次）、取鎖、組 header、寫、印。寫入沿用 `_save`／`stage`／上傳器，沒有第二條寫入路徑。
- 介面：一個新旗標；`stage` 多一個關鍵字參數（預設照舊）；一個測試 hook 名 `import_session_before_lock`；沿用既有結束碼，只新增 marker `agora-writeback-refused`（code：`not-local`／`deleted`／`old-format`／`source-elsewhere`／`less-content`／`pending`）；一個 capability 欄位。不新增指令。
- 依賴方向：`cli → {session_writeback, cas_edit}`，`session_writeback → {lease, publish, store, header, errors, agents.base}`，無環；新模組不用其他模組的私有名稱。
- SOLID：
  - 單一職責：判斷（純讀＋遠端讀）與寫入分開；租約判讀、基底快照各歸原模組。符合。
  - 開放封閉：`publish.refuse`、`lease.gate` 的語意不改；`stage` 只加預設照舊的參數。符合。
  - 里氏替換：不適用（沒有子類）。
  - 介面隔離：`Target` 只帶 `ulid`、檢查時的 header、快照、`base`、`remote_md5`（不帶 `exported`），`Refusal` 只帶 code／exit／marker。符合。
  - 依賴反轉：經 `store.Drive` 與 `lease.Leases` 的公開介面查遠端，測試用假 rclone；沒有另立抽象（沿用 #695 的做法，假 rclone 已足夠）。符合。
- 契約編號 C-1～C-15、C-H1～C-H3，與 §6 一一對應。
- 總圖：`overview.md` 的依賴方向表本來就沒收 `lease`／`publish`／`cas_edit`／`fork_ops`；v3 在表上補 `session_writeback` 一列（設計中），其他沒收的模組不在本單補（另記）。

## 10. 被捨棄的方案

- **確定目標後交給背景上傳器判斷**（不做前景檢查）：背景下 7／8 不能反映到結束碼（P9），拒絕時 mirror 已改、outbox 卡住（P5）。
- **強制 inline 上傳**：結束碼最準，但指令時間由 Drive 決定（push 期限預設 240 秒），超過 sidecar 的 import 逾時；寫後被拒也就變多（§5.2 的 (a)）。
- **前景接手過期的他人租約**：寫回是補救，不是搶 session；接手應由 sidecar 明確 acquire。
- **C-7(c) 改成拒絕**（H-1 的另一個解）：O 已上 Drive 的情形之後由上傳器自然收尾，重試可通過；但要等下一輪上傳器、sidecar 多一次 8。改基底與上傳器的 `rebase_waiting` 同義、條件嚴格（R 必須正是本機 O 的 md5），選它。
- **鎖內比對但不指定基底**（H-2 的半個解）：同步不取 session 寫鎖，比對與 `stage` 重讀之間仍有空檔；指定基底後，漏過比對也只會在上傳時被 `stale-base` 擋下。
- **以內容前綴或 E 的 `created_at` 證明 E 接自 S**：跨 agent 接續會轉換內容；claude 的 `created_at` 是 jsonl 第一個 timestamp（`agents/claude.py:399-400`），agy 沒有（`agents/agy.py:191`）。
- **逾時回 11、離線回 13**（M-6）：見 §3.3 末段。
- **撤回 outbox 條目的指令**：§5.2；需要時另開單。
- **寫前判斷上傳器 owner**（v2 的做法，N-2）：要不取鎖地證明鎖被持有，需要新的探測（例如讀 `/proc/locks`，#744 PR-D 的做法，跨 namespace 可見性未驗）；拿到的好處只是把「寫後、條目等同 owner 上傳器」提前成「寫前 8」，不值得。
- **鎖內快照不符一律 7**（v2 的做法，N-3）：會把「O 剛送完」判成確定拒絕而多一次分叉。

## 11. 風險、已知限制與未決

- **已知限制 R-1**（PMO 12-16 裁定接受緩解）：我方租約過期→他機接手、發佈、釋放→我方重新取得租約→同步把他機新版拉進 mirror→才寫回：租約有效、R＝B，會覆寫他機的新版。agora 不知道這段對話何時開始，自己關不掉。緩解：MLP 的 M-3（寫回早於重取租約、`lease inspect` 檢查 `started_at`，MLP#2783）。根治：PR-2b 的 `session_md5`／`base_md5`，後續單 **MyAiStorage#828** 與 **MyLinuxPool#2786**。
- **R-2**：寫前檢查到上傳之間的空檔（秒級）。上傳時 `publish.refuse` 以寫入時固定的基底再檢查，不會覆寫；代價是可能成為寫後被拒（§5.2）。上傳器確認後到 copy `session.md` 之間的 TOCTOU 是 #695 已記錄的既有限制。
- **R-3**：上傳時 S 剛被刪，既有救援另存新 ULID（`_rescue_deleted`），記在 `publish-results.jsonl` 的 `rescued` 與 `rescued_as`，不是靜默；保留救援（不丟內容）。
- **R-4**：不守租約的寫者（舊版 agora、未設 owner 的機器）仍可能覆寫；同 #695。
- **R-5**：`mode=off` 下 `--session` 沒有用處；要等 #2244 的 enforce 決定（本人）。
- **L-1（PR-1 審查）結論**：舊 raw 的段在 Drive 上已被清掉時，`--session` 回 8 `unverified`、不印 `agora-remote-offline`（Drive 有回答，不是離線），也不追新的 manifest。理由：追新 manifest 就要讀新的 `session.md`，那正是他機前進的跡象；拒絕並讓重試從第 1 步重新檢查（多半會在第 4 步得 7 `stale-base`），比在寫前改 mirror 安全。
- **R-6**：寫後被拒的 `stale-base` 會卡在 outbox，要人工處理（§5.2）；發生條件是秒級空檔或 inline。
- **R-7**：`--session` 不補存接續紀錄；別的 session 的紀錄要等下一個一般指令。S 自己的紀錄造成 8 `pending` 時，補救見 §8 M-2（N-14；「sidecar 本來就頻繁跑 agora」是推論，未驗，所以給了明確的補救而不是靠它）。`recover_pending(notice_only=True)` 印的通知「下一個不帶 --no-sync 的指令會補存」（`cli.py:2497`）對 `--session` 仍然成立，不改字（N-13）。
- **R-8**：鎖內快照變化回 8 時，sidecar 重試；若同機一直有寫入 S 的行程（不應該，S 是崩潰的那個 agent 的），會重試到上限後分叉。
- 未決：撤回 outbox 條目要不要另開單（PM）；w2 確認 N-9（以結束碼分類）。
- 沒驗：真 Drive、真 sidecar kill -9 端到端、claude／opencode／agy 真 agent 的 E 與 S 對應、`AGORA_LEASE_HOST` 在真容器的值、MLP 對 `host=""` 的處理。

## 12. PR 切分（每個合了 main 都不會更糟）

- **PR-1**：`session_writeback.py`、`lease.Leases.held`（與 `inspect` 共用判讀）、`publish.base_snapshot`、`agents.base.content_turn_count`（搬移）、`store.stage(base=)`、`cli.py` 的 `--session`／`_apply_writeback_fields`／`notice_only`／期限、`fingerprint.py`（`cli.import_session_flag`、version 加一）、README（結束碼表加 `--session` 一段、11 列的例外句）、三個版本測試改 `>=` 加守門測試、`fork_ops` 的新 hook 名、C-1～C-15；驗收要跑全部 `tests/unit/test_lease_*.py`。不帶 `--session` 的行為不變（C-12）；capability 與功能同一個 PR。估：新模組 250～400 行，`cli.py` 增 60～120 行，`lease.py`／`publish.py`／`store.py` 各 10～40 行。實作者跑 qmetrics。
- **PR-H**：`lease.host_id()`、`background` 的 owner/2、capabilities 的 `lease_host_env*`、C-H1～C-H3。未設 `AGORA_LEASE_HOST` 時行為不變。與 PR-1 互不依賴；部署上建議 PR-H 先於或與 PR-1 同時（M-1）。
- H-3 與 N-1～N-14 的處置都沒有新增指令或結束碼，PR 切分不變。排序由 PM 定；#701 部署之後（工單）。

## 13. 架構文件

同一個 commit 更新：`docs/architecture/decisions.md` 的 D-69（v3）；`docs/architecture/overview.md` 模組地圖的 `session_writeback.py` 一列、依賴方向表一列、公開介面一條。

## 14. v2 修訂對照（REVIEW-826-design.md；保留作紀錄，v3 的改動見 §15）

| 項 | 處理 | 位置 |
|---|---|---|
| H-1 | (c) 保留放行，但把寫入基底改成 R（O 的 md5）；C-7(c) 斷言新條目基底＝R、上傳 exit 0 | §4.1 第 4 步、§3.2、C-7(c)、§10 |
| H-2 | `stage(base=…)` 寫入驗過的基底；鎖內重取快照比對（v2 不符 7，v3 改見 N-3）；C-7 加 (e)(f) 兩案 | §2、§4.1 第 7 步、§4.2、C-7(e)(f) |
| H-3 | 結束碼表拆成寫前／寫後；`owner-mismatch` 列入（v2 寫前 8、寫後 7；v3 只留寫後，見 N-2）；M-2 對寫後給處置（不分叉、讀 `publish-results.jsonl`）；說明晚到上傳為何安全、`stale-base` 會卡住；不新增撤回指令（交 PM 另開單），PR 切分不變 | §3.3、§5.2、§8 M-2、C-11、§12 |
| M-4 | 遠端檢查移到讀舊 raw 之前；舊 raw 下載走同一期限、失敗分類成 8；C-8 加 mirror 沒 raw 一案 | §4.1 第 4、5 步、C-8 |
| M-5 | `--session` 時 `recover_pending(notice_only=True)`；S 有未持鎖紀錄→8 `pending`；C-3 加兩案 | §4.1 第 2 步、§3.3、C-3、R-7 |
| M-6 | 選 8 並寫明不用 11／13 的理由；`--session` 讀並驗 `AGORA_REMOTE_DEADLINE_SECONDS`、無效值 exit 1；README 11 列加例外句，列入 PR-1 | §3.1、§3.3、C-1、C-8、§12 |
| M-7 | 租約判讀只留 `lease.py` 一份（`Leases.held` 與 `inspect` 共用）；`publish.base_snapshot`、`agents.base.content_turn_count` 公開化／搬移；依賴清單補 `agents.base`，`cas_edit` 由 `cli` 用 | §2、§9 |
| M-8 | C-13 改成欄位精確、版本 `>=`；列出要改的兩個 `== 12` 測試 | §3.4、C-13、C-H3 |
| L-9 | 14 只給 `gone` 與 `orphans`；`empty`→8 | §4.1 第 4 步、C-5 |
| L-10 | 寫鎖逾時→4；鎖內再查 `continuing`；新增 C-15 | §3.3、§4.1 第 7 步、C-15 |
| L-11 | `not-local` 的說明改成「本指令不同步下的確定拒絕」，寫進 M-2 | §3.3、§8 M-2 |
| L-12 | M-1 在 enforce 下同時要求 `lease_host_env`；部署建議 PR-H 先 | §8 M-1、§12 |
| L-13 | header 與 continue 寫回完全同一配方（含 `generated`、`sources`、`description`），C-9 釘住 | §3.2、C-9 |
| L-14 | 補 `wiring.py:124`、`supervisor.py:77-78` | §1.2、§7 |
| L-15 | C-2 限定為寫前拒絕，救援另述 | C-2、R-3 |
| nit | README 行號改 `206-218`；`publish.py:88-89` 改引 `publish.py:97` 與 `lease.py:193-194`／`:207-210`；「一次定向查」改寫成「一層列表＋有租約時一次下載」；行數估計改 250～400 | §1.2、§4.1、§2 |
| R-1 | PMO 裁定：寫成已知限制，引 #828 | §0、§11 |

## 15. v3 修訂對照（REVIEW-826-design-2.md）

| 項 | 處理 | 位置 |
|---|---|---|
| N-1 | 第 4 步基底改成依序判斷：R 未知→8；R＝O_md5→base＝R（B 未知也走這條）；B 未知→8；R＝B；其他 7。C-7 加 (c2) | §4.1 第 4 步、C-7(c2) |
| N-2 | 拿掉寫前的上傳器 owner 檢查（證明持鎖要取鎖並 truncate；只讀內容會被殘留行騙）；`owner-mismatch` 只在寫後，是「等同 owner 的上傳器」，不是拒絕。C-3 加「殘留行、沒人持鎖→不拒絕、`upload.lock` 不變」；C-11 的持鎖案改成真持 flock | §1.2、§3.3、§4.1 第 3 步、C-3、C-11、§10 |
| N-3 | 鎖內快照：相同→照舊；O 剛送完（O 消失且 B2＝O_md5）→base 改成 O_md5；其他→8（不回 7）。C-7 加 (g)(h) | §4.1 第 7 步、§3.3、§4.2、C-7(g)(h)、R-8 |
| N-4 | 三個釘版本的測試都列出（含 `test_push_stderr_792.py:126`），加守門測試 | §1.2、§3.4、C-13、C-H3、§12 |
| N-5 | E 由 cli 匯出一次；`session_writeback` 拆成 `check_target`／`check_lineage`／`recheck`，`Target` 不帶 `exported`；依賴不含 `background`（N-2 之後不需要）；C-4 斷言只匯出一次 | §2、§9、C-4 |
| N-6 | C-7(f) 改成 Drive 與 mirror 同時換成 R2；新 hook 名 `import_session_before_lock` | §4.1 第 7 步、C-7(e)(f)、C-15 |
| N-7 | §5.2 改說法：不是「做不到」，是「不該做」（S7 與雲端沒有的例外列出） | §5.2 |
| N-8 | 寫前不再有 `owner-mismatch`，沒有重複 marker 的路徑；C-11 斷言 marker 只一行 | §3.3、C-11 |
| N-9 | 寫明以結束碼分類、機器行只當資訊；列為待 w2 確認 | §3.3、§8 M-2、§11 |
| N-10 | no-op 定義：raw md5 相同、source 已是 E、沒有使用者欄位變動；C-10 加一案 | §4.1 第 6 步、C-10 |
| N-11 | 定下 `Leases.held` 的回傳（含 error／deadline）；只共用下載與驗證那段，`_look`／`gate` 不動；驗收跑全部 `test_lease_*` | §2、§9、§12 |
| N-12 | 舊 raw 解析失敗→1 `old-format`；C-4 加一案 | §3.3、§4.1 第 5 步、C-4 |
| N-13 | 寫鎖逾時的中文說明與「正在接續」分開（C-15）；`recover_pending` 的通知文字仍正確，不改 | §3.3、C-15、R-7 |
| N-14 | 8 `pending` 的補救：sidecar 跑 `agora push session agora:<S>` 讓 `recover_pending` 補存再重試（推論，未實測） | §8 M-2、R-7 |
| 引用 nit | `cli.py:293`→`:294`；`cli.py:265`→`:266` | §4.1 第 7 步、§7 |
| 總圖 nit | overview 依賴方向表補 `session_writeback` 一列；D-69 依賴寫完整 | §9、§13 |
| R-1 | 同時引用 MyAiStorage#828 與 MyLinuxPool#2786 | §0、§11 |
