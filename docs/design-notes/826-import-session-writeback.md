# #826 `agora import --session`：把對話補寫回既有 session（設計 v1）

- 工單：MyAiStorage#826（c）。需求來源：MyLinuxPool#2703 的 w2 留言 7774111894（PR-2 阻塞於此）。
- 寫法：作者模式（架構師親寫）。設計核准要非作者審查（照本文 §9 的架構清單）。
- 範圍：`agora import session --external-session-id <E> --agent <a> --session <S>` 的語意、拒絕與結束碼、寫回前的「他機已前進」檢查、capabilities 欄位，以及租約 host 來源（另一個 PR）。
- **不做**：`session_md5`／`base_md5` 由呼叫方傳入的縱深防禦（MLP 的 PR-2b）；#800 的修補本身（只檢討本路徑會不會踩到它，§5）。
- 本文的名詞：**S** 是目標 session（ULID）；**E** 是要寫回的 agent session id（`--external-session-id`）；**R** 是 Drive 上 `sessions/S/session.md` 現在的 md5；**B** 是本機這一版所依據的 Drive 版本（`publish.stage_base` 的答案）。

## 0. 判斷點（作者提議、PM 未指示的項目；請 PM 逐條決定）

| # | 問題 | 建議 | 另一個選項 |
|---|---|---|---|
| J-1 | 帶 `--session` 時，S 在 Drive 上**沒有租約**（不受管，例如 sidecar `mode=off`）怎麼辦 | **A：拒絕，exit 7 `lost`**（「不是同一 owner 有效持有」照工單字面；與 `renew` 遇到無租約回 `lost` 同義，`docs/design-notes/695-cross-machine-lease.md` C-4） | B：不受管時只做基底比對（R＝B）就寫。缺點見 §4.3：另一台正在接續、還沒寫回時，它之後的寫回會照不受管的 last-writer-wins 蓋掉這次寫回，內容等於靜默消失；A 則是分叉保留，什麼都不丟 |
| J-2 | 帶 `--session` 時要不要跑寫回前置同步（`_presync`） | **不跑**：只用本機索引＋S 的一次定向查 | 照跑：同步可能把他機的新版拉進 mirror，使基底比對失效（§4.2） |
| J-3 | E 在 S 的 `previous_sources` 裡（S 已經從 E 接到別的對話） | **exit 7 `stale-base`**（寫回會把 S 退回舊線） | exit 1 |
| J-4 | 租約 host 的環境變數 | **新變數 `AGORA_LEASE_HOST`**，MAS 不讀 `POOL_NODE_NAME`（§7） | MAS 先讀 `POOL_NODE_NAME` 再退回 hostname（不必等 MLP 改，但把池的變數名綁進 agora） |

## 1. 現況（先重現，再讀碼）

### 1.1 重現（假 rclone＋隔離暫存目錄，2026-12-16）

探針放在 repo 外（`MyAiStorage-team/probe-826/test_zz_probe826_tmp.py`，執行時暫放 `tests/unit/` 以吃 `isolated_home`，跑完已刪），用 codex 的假 rollout 當 agent、`tests/fakes/fake_rclone.py` 當 Drive、`AGORA_NOW` 固定、`AGORA_LEASE_SETTLE=0`；同一行程內先 assert config／cache／state 與 `HOME` 都在暫存目錄。原樣輸出在 `probe-826/probe.log`，節錄：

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

（P9 的 ULID 與前面不同是因為那是另一次執行；每次執行 S 都是新的。）

從重現得到的事實：

1. **同一個 external id 再 import＝原地更新同一個 ULID**（P2）；**不同的 external id＝新 ULID**（P4）。sidecar 的 crash write-back 拿的是 continue 時 agent 新開的 session id E，agora 還沒把 E 記到 S 上時，就是 P4 的形狀。
2. **今天的 agora 不認得 `--session`，回 exit 2（argparse 用法錯），不會新建**（P3）。舊版 agora 收到新參數不會靜默分叉。
3. **租約拒絕只在 inline 上傳時反映到結束碼**（P5：7，P7：8）；**預設的背景上傳回 0**，拒絕之後才寫進 `publish-results.jsonl`（P9，`"mode": "background"`）。而且拒絕時**本機 mirror 已經改了、outbox 留著**（P5）。
4. **租約的 host 不是 `socket.gethostname()` 就不算自己的**（P6b：同一個 owner、host 換成節點名，回 7 `occupied`）。
5. **內容沒變的 re-import 是 no-op、回 0，即使 S 的上一版還卡在 outbox 沒上 Drive**（P6）。
6. **S 的接續紀錄被鎖著（agent 還活著）時，import 它的 agent session 會新建 ULID**（P8）。

沒驗：真 Drive、真 sidecar 的 kill -9 端到端（MLP#2703 也標未驗）、claude／opencode 真 agent 的 E 與 S 的對應。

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
  已分支（有非 fork 的子 session）則另存新 ULID（`cli.py:942-945`，S7）；找不到來源就新建（`cli.py:946-947`）。「變少不覆蓋」在 `cli.py:913-933`，舊 raw 讀不到時 fail-open（`cli.py:926-927` `沒做「變少不覆蓋」比對就更新`）。
- continue 的寫回也是「取代」，而且會把舊來源記進 `previous_sources`：`src/agora/cli.py:1985-1995`
  ```
              if old.get("session_id") and old.get("session_id") != exported.session_id:
                  ...
                  agora["previous_sources"] = [*previous, f"{old.get('agent')}:{old['session_id']}"]
              if agora.get("relation") == "merge":   # a continued merge is that conversation now, not its summary
              ...
              agora["source"] = _source(agent, exported)
  ```
  所以 continue 寫過一輪之後 `by_source(E)` 就是 S，之後的 import E 會原地更新 S；分叉只發生在 **E 還沒被寫進 S** 時（崩在第一輪寫回前、或紀錄被鎖住，見 P8）。
- 每個指令開頭都先補存沒人持鎖的接續紀錄：`src/agora/cli.py:4182` `args.unsaved_reason = recover_pending(paths, notice_only=args.no_sync, only=only, report=report,`（import 時 `only=None`，全部補）。被鎖住的紀錄會跳過：`cli.py:2491-2493` `fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)` / `except BlockingIOError:` / `continue`。
- 租約身分：`src/agora/lease.py:272-273`
  ```
      def _who(self) -> tuple[str, str]:
          return owner_id(), identity(socket.gethostname())
  ```
  owner 的來源：`lease.py:66` `return identity(os.environ.get(OWNER_ENV) or os.environ.get("ANGAREION_IDENTITY"))`。`renew` 的前提（同 owner＋host 且未過期，否則 lost）：`lease.py:350-352`
  ```
          if action == "renew":
              if not same or current >= parse_time(old["expires_at"]):
                  raise LeaseError("lost")
  ```
- 發佈前檢查（v5）只管受管 session：`src/agora/publish.py:3-6` `Only a **managed** session is checked (J-695-24): one with a lease.json on Drive or a lease-seen mark here (C-7). Every other session takes the existing path unchanged`；受管時比租約與基底：`publish.py:72-78`
  ```
          elif code is None and managed:
              if remote is not None and remote == store._outbox_session_md5(paths.outbox / ulid):
                  continue
              try:
                  lease.base_check(store.update_base(paths.outbox / ulid), remote)
  ```
  基底是 stage 當下 mirror 的 md5（或繼承 outbox 裡未發佈那筆的基底）：`publish.py:40-45`；`store.py:1343` `base = publish.stage_base(paths, ulid) if update else None`。
- 結束碼：`src/agora/cli.py:63-76`（`EXIT_LOCKED = 4`、`EXIT_LEASE_CONFLICT = 7`、`EXIT_LEASE_UNVERIFIED = 8`、`EXIT_REMOTE_OFFLINE = 13`、`EXIT_REMOTE_MISS = 14` 等）；README 的表 `README.md:204-216`。背景上傳時 7／8 不能追溯：695 設計 C-8「detached 啟動只表排隊，之後透過 notice／upload.log 回報且保留 outbox，不能追溯改退出碼」。
- capabilities：`src/agora/fingerprint.py:19` `"version": 12,                      # #792 push machine-readable offline/upload-failed stderr`；CLI 旗標類放 `cli` 段（`fingerprint.py:37-49`，例如 `"show_local_only_flag": True`）。
- MLP 端（MyLinuxPool main，12-16 以 `gh api` 讀）：crash write-back 只傳 external id，`modules/sidecar/src/sidecar/core/core.py:9715-9717` `agora_id = self._store_import(` / `agent,` / `external_id=agent_session_id,`；host 取 `modules/sidecar/src/sidecar/utils/machine_name.py` 的 `name = os.environ.get("POOL_NODE_NAME") or socket.gethostname()`；租約經 agora CLI 取得，`modules/sidecar/src/sidecar/adapters/session/agora/agora_lease.py` 的註解 `# Identity: agora reads the owner from ANGAREION_IDENTITY and the host from the machine.`；能力判斷 `modules/sidecar/src/sidecar/model/session_lease.py` 的 `_capability_holds` 只看欄位，`"the version number alone never grants anything (C-27)"`。

## 2. 模組切割

| 模組 | 新增／改動 | 職責 | 不做 |
|---|---|---|---|
| `session_writeback.py`（新） | 新增，估 200～300 行 | `--session` 的前置判斷：本機前提、來源關係、遠端一次定向查（存在、租約、基底），回傳「可以寫」或一個 `Refusal(code, exit, marker)`；寫回本身的 header 組法（與 continue 共用的那幾行抽成函式） | 不 stage、不上傳、不印、不讀環境變數以外的設定；不取得或接手租約 |
| `cli.py` | 改 | 解析 `--session`、在 `cmd_import` 分派到 `_import_into`；印 marker 與 JSON；取 session 寫鎖後 stage；交給上傳器 | 判斷邏輯不放這裡（`cli.py` 已 4249 行） |
| `lease.py` | 改（PR-H） | `host_id()`：host 的唯一讀取點 | — |
| `background.py` | 改（PR-H） | uploader 鎖檔記錄 owner＋host | — |
| `fingerprint.py` | 改 | 新 capability 欄位與版本號 | — |

依賴方向（不得成環）：`cli → session_writeback → {lease, publish, store, header, errors}`；`session_writeback` 不 import `cli`。與總圖一致（同 `fork_ops`／`cas_edit` 的位置：`cli → {新模組} → {store, header, errors}`，D-61）。

## 3. 介面

### 3.1 指令

```
agora import session --external-session-id <E> --agent opencode|claude|agy|codex --session <S>
                     [--header-file F] [--header K=V]... [--add-tag T]...
```

- `<S>` 接 `agora:<ULID>` 或裸 ULID（`lease.session_id` 的同一個解析）。
- 帶 `--session` 時：`--external-session-id` 必須恰好一個（不接逗號分隔的多個）；不能同時帶 `--as-new`；其他指令收到 `--session` → exit 1（同 `--add-tag` 的既有做法）。
- 不帶 `--session`：行為逐位元組不變（C-12）。

### 3.2 語意：「取代」，與既有 re-import 同一種寫法

寫回＝S 原地換成 E 的匯出，ULID 不變。和 continue 的寫回一致（`cli.py:1985-1995`）：

- body、raw：E 的匯出整份取代（與 import 的原地更新、continue 的寫回相同；不是追加。claude 的增量 raw 照既有 `plan` 機制，`cursor_ulid` 是 S）。
- header：在 S 的**最新** header（取 S 的寫鎖後重讀，#684 C-12）上疊 `--header-file`／`--header`／`--add-tag`；`agora.source`＝E；舊來源不同時追加進 `previous_sources`；`relation` 是 `merge` 時改 `continue` 並拿掉 `merge` 與 `status`；`updated_at`＝現在。
- 與既有「同一 external id 再 import」的關係：`--session` **只指定目標並加上檢查，不改寫入方式**。差別只有三點：目標由呼叫方指定（不用 `by_source`）、**不套分支規則 S7**（S 有非 fork 子 session 也原地寫，與 continue 的寫回一致；理由：呼叫方要的就是「寫回這一個」，分支等於另存新 ULID，正是要禁止的）、任何拒絕都不寫任何東西。
- 一定以 update 寫入（`_save(..., update=True, kind="continue")`）：kind 用 `continue`，因為內容就是 S 的接續；若上傳時 S 已被刪，既有救援會以 continue 的關係另存（§6 R-3）。

### 3.3 結束碼與輸出

**前置檢查被拒（什麼都沒寫）時 stdout 是空的**；只有通過檢查之後 stdout 才印 `agora:<S>`。呼叫方以「stdout 有沒有 id」分辨「沒寫」與「已寫進本機、上傳被拒」。

| exit | 何時 | stderr 機器行（之後一行 JSON `{"id": "agora:<S>", "code": "<code>"}`） |
|---|---|---|
| 0 | 已寫進 S 並交給上傳器（背景）或已上 Drive（inline）；或內容沒變且 S 沒有待送的版本 | 無 |
| 1 | 確定做不到、重試沒用：參數不對、`not-local`、`deleted`、`old-format`、`source-elsewhere`、`less-content`、E 沒有訊息 | `agora-writeback-refused agora:<S>`（參數錯誤與「E 沒有訊息」沿用既有訊息，不印這行） |
| 2 | 錯誤：agent 匯出失敗、S 的舊 raw 讀不到（不 fail-open）、非預期錯誤；argparse 用法錯 | 無 |
| 3 | 已寫進本機，上傳器起不來或 inline 沒送完 | 既有 |
| 4 | S 正在這台機器上被接續（接續紀錄的鎖有人持有） | `agora-locked agora:<S>`（既有，不帶 JSON） |
| 7 | 租約不是自己有效持有（`occupied`／`lost`），或 Drive 上的版本不是這次寫回所依據的版本（`stale-base`）；inline 上傳時的同類拒絕 | `agora-lease-conflict agora:<S>`（既有） |
| 8 | 無法確認：離線、查詢失敗、期限用完、租約讀不懂、沒有身分、基底未知 | `agora-lease-unverified agora:<S>`（既有）；離線另印 `agora-remote-offline agora:<S> rc=<n>`，期限另印 `agora-deadline import-session agora:<S> budget_seconds=<N> elapsed_seconds=<N>`（都不改結束碼） |
| 14 | Drive 明確沒有 S（資料夾不在，或只剩沒有 `session.md` 的檔） | `agora-remote-miss agora:<S>`（既有 marker，不帶 JSON） |

`code` 的值：exit 1 是 `not-local`／`deleted`／`old-format`／`source-elsewhere`／`less-content`；exit 7 是 `occupied`／`lost`／`stale-base`；exit 8 是 `unverified`。7／8 的 marker 與 JSON 與 push／發佈的完全相同（MLP 的 `_failure_code` 不必改讀法）。

需求列的六種失敗對照：目標不存在→14（Drive 沒有）或 1 `not-local`（本機沒有）；已刪除→1 `deleted`（本機刪了、待 purge）或 14（他機刪了）；被他機持有租約→7 `occupied`；離線→8；external id 與目標不屬同一來源→1 `source-elsewhere`，或 7 `stale-base`（E 已是 S 的舊來源，J-3）；雲端較新→7 `stale-base`。

### 3.4 capabilities

- `cli.import_session_flag: true`（boolean；沒有這個鍵或不是 `true` 就是不支援）。放 `cli` 段，與 `show_local_only_flag`、`show_remote_flag` 同類。
- `capabilities.version` 12 → **13**。版本號不授予能力（MLP 的 C-27），sidecar 只看欄位；升版是照本 repo 慣例（每次能力變動加一，#792 是 12），讓人與盤點工具一眼看出不同。
- PR-H 另加 `capabilities.lease_host_env: true`、`capabilities.lease_host_env_name: "AGORA_LEASE_HOST"`（與 `lease_owner_env`／`lease_owner_env_name` 同形），版本再加一（合併順序決定是 13 或 14；契約只認欄位）。

## 4. 判斷流程與「他機已前進不覆寫」

### 4.1 順序（全部在寫任何東西之前；任一步被拒就結束）

1. 參數（C-1）。
2. 本機前提（C-3）：S 不在本機索引→1 `not-local`；S 在本機刪除佇列（`store.queued_for_trash`）→1 `deleted`；S 的 raw 不是本版能讀的格式→1 `old-format`；`store.continuing(paths, S)`→4。
3. **記下基底 B**＝`publish.stage_base(paths, S)`（未發佈的 outbox 那筆的基底，否則 mirror 的 md5），以及 outbox 裡 S 那筆的 `session.md` md5（可能沒有）。這一步在任何同步之前（J-2）。
4. 匯出 E；來源關係（C-4）：`index.by_source(agent, E)` 含 S 以外的 ULID→1 `source-elsewhere`；`f"{agent}:{E}"` 在 S 的 `previous_sources`→7 `stale-base`；內容變少（只數有內容的輪，同 `_content_turn_count`）→1 `less-content`；S 的舊 raw 讀不到→2（不 fail-open）。
5. 遠端（C-5～C-8），**一次**定向查 `store._directed_look(drive, S)`，期限 `AGORA_REMOTE_DEADLINE_SECONDS`：
   - 查詢失敗→8（＋`agora-remote-offline`）；期限用完→8（＋`agora-deadline`；同 #744 C-17「寫入路徑的租約檢查逾時＝unverified」）。
   - 資料夾不在、或沒有 `session.md` 且沒有 `lease.json`→14。有 `lease.json` 沒有 `session.md`→8（同 `lease._look`）。
   - 租約（J-1＝A）：沒有 `lease.json`→7 `lost`；讀不懂→8；看到租約先建 `lease-seen` 記號（C-7，建不起來→8）；身分取不到→8；`(owner_id, host)` 不是 `Leases._who()`→7 `occupied`（不論是否過期；前景**不接手**）；是自己但 `now >= expires_at`→7 `lost`；是自己且未過期→通過。
   - 基底：R＝查到的 `session.md` md5。R 或 B 未知→8；R 等於 B 或等於 outbox 那筆的 md5（崩潰那輪其實已送上去，J-695-28）→通過；否則→7 `stale-base`。
6. 內容沒變且沒有 header 變動：不 stage；印 `agora:<S>`；S 在 outbox 有待送的版本就交給上傳器，結束碼照 `_emit`（0／3／7／8），沒有就 0（C-10；修掉 P6 的「卡著也回 0」）。
7. 取 S 的寫鎖（`cas_edit.session_write_lock`），鎖內重讀最新 header，照 §3.2 組 header，`_save(update=True, kind="continue", upload=False)`；放鎖後交給上傳器，結束碼照 `_emit`（C-9、C-11）。

### 4.2 為什麼「不比 mirror」就不夠：與 #800 一起看

#800 的洞是「mirror 比雲端舊、outbox 空，mirror push 把舊內容推上去」，而且只在**不受管**的 session（沒有租約、沒有記號）成立，因為 `publish.refuse_mirror` 對不受管的放行（`publish.py:88-89`）。

本設計的寫回路徑：

- **不走 mirror push**：寫回一律是 outbox 的 update（stage→uploader），上傳時再過一次 `publish.refuse`（受管：租約＋基底）。
- **不寫不受管的 session**（J-1＝A）：沒有租約就 7，所以 #800 的前提（不受管、沒有任何檢查）在這條路徑上不存在。
- **mirror 比雲端舊** 時：B（舊）≠ R（新）→7 `stale-base`，不寫。這是 #800 的反方向——本路徑拒絕，不覆寫。
- **mirror 被同步更新成雲端新版** 時：B＝R，基底比對會放行。這是比對 mirror 的盲點。本設計用兩件事關掉它：(a) 帶 `--session` 不跑寫回前置同步，B 在任何同步之前讀（J-2），本指令自己不會把他機新版拉進 mirror；(b) 要求自己**有效**持有租約——他機要推進 S，必須先拿到租約，而守租約的寫者在我方租約有效期間發佈會被 `occupied` 擋下。剩下的缺口是「我方租約過期→他機接手、發佈、釋放→我方重新取得租約→其他指令的同步更新了 mirror→才寫回」，見 R-1；agora 在不知道「這段對話何時開始」的情況下無法自己關掉，要呼叫方配合（§8 M-3）或等 PR-2b 的 `base_md5`。
- **outbox 檢查之後才有人 stage**（#800 的第二個形狀）：本路徑在 S 的寫鎖內 stage，基底由 `stage_base` 在鎖內、mirror 改動前讀；與同機的 continue 寫回互斥（#684 C-12）。同機正在接續時本來就 4。

結論：本路徑**不新增**會覆寫雲端新版的路徑；#800 本身（既有 mirror push 的不受管覆寫）不在本單修。

### 4.3 J-1 選 B 的反例（為什麼建議 A）

不受管的 S；機器 N 正在 `continue` S（還沒寫回）；機器 M 的 sidecar 以 `--session S` 寫回崩潰的對話，R＝B 通過、上了 Drive；N 稍後寫回：N 的基底 ≠ R，但不受管不比基底，照 last-writer-wins 覆寫——M 寫回的內容從 S 上消失，而且沒有任何人收到拒絕。A 在同樣情境回 7，sidecar 保留分叉，內容都在。

## 5. 對 MLP 的影響（sidecar 怎麼用）

- `mode=off`（沒有租約）時，J-1＝A 讓 `--session` 一律 7 `lost`：sidecar 應照今天的做法（不帶 `--session` 的 import＝分叉＋`crash-fork:` tag＋ledger）。`--session` 只在 sidecar 持有 S 的租約（enforce／best_effort）時有用。
- `--session` 被拒**絕不建立任何 session**；要保留分叉的是 sidecar：收到拒絕後自己再跑一次不帶 `--session` 的 import。

## 6. 契約（給實作；每條一個轉紅測試）

測試一律在 `tests/unit/`（`import _guard`），用 `tests/fakes/fake_rclone.py`、`AGORA_UPLOAD=inline`（另標 detached 的除外）、`AGORA_NOW`、`AGORA_LEASE_SETTLE=0`；租約直接寫進假 Drive 的 `agora/sessions/<S>/lease.json`（同 `test_lease_publish_695.py`）。agent 用 codex 的假 rollout（`test_agent_codex.py` 的 `rollout`／`lab`）。「什麼都沒寫」一律斷言：本機索引的 ULID 集合、`mirror/`、`outbox/` 的內容與假 Drive 的檔案都和呼叫前相同，且假 Drive 的 calls.log 沒有寫入子命令（`copy`／`copyto`／`deletefile`／`delete`／`purge`／`mkdir`／`move`）。

| # | 契約（輸入→輸出或錯誤） | 轉紅測試 |
|---|---|---|
| C-1 | `--session` 只給 import：`--external-session-id a,b --session S`、`--as-new --session S`、S 不是 ULID、別的指令帶 `--session` → exit 1，什麼都沒寫 | 四個參數化案例；拿掉任一檢查即紅 |
| C-2 | **拒絕時不新建**：`--session` 的任何結果（0／1／2／3／4／7／8／14）都不會讓本機索引、mirror、outbox 或 Drive 多出 S 以外的 ULID；被拒時 stdout 為空 | 參數化本表所有拒絕原因＋成功案例，比對呼叫前後的 ULID 集合；把任一拒絕改成落回 `by_source`／新建即紅 |
| C-3 | 本機前提：S 不在索引→1 `not-local`；S 在刪除佇列→1 `deleted`；舊格式 raw→1 `old-format`；S 的接續紀錄被他人持鎖（測試裡自己 `flock` 住 `pending/<S>.json`）→4 且 stderr 有 `agora-locked agora:<S>`；都什麼都沒寫 | 各一案；P8 的反例（今天會新建）是第 4 案的轉紅依據 |
| C-4 | 來源關係：E 已是另一個 ULID T 的來源→1 `source-elsewhere`；`<agent>:<E>` 在 S 的 `previous_sources`→7 `stale-base`；E 的有內容輪數少於 S→1 `less-content`；S 的舊 raw 讀不到→2；都什麼都沒寫 | 各一案；把 `less-content` 改回 fail-open 即紅 |
| C-5 | 遠端存在：假 Drive 上沒有 `sessions/S/`→14 且 stderr 有 `agora-remote-miss agora:<S>`；只剩 `lease.json`→8 | 兩案 |
| C-6 | 租約（J-1＝A）：無 `lease.json`→7 `lost`；他人（owner 或 host 不同，含已過期）→7 `occupied`；自己但已過期→7 `lost`；壞的 `lease.json`→8；無身分（清掉 `AGORA_LEASE_OWNER`／`ANGAREION_IDENTITY`）→8；自己有效→通過。看到租約後 `state/lease-seen/<S>` 存在。前景不寫、不刪 `lease.json` | 六案＋斷言 calls.log 沒有對 `lease.json` 的寫入；拿掉 host 比對（P6b 形狀）即紅 |
| C-7 | **他機已前進不覆寫**：自己有效租約下，(a) 假 Drive 的 `session.md` 改成另一個版本（R≠B，outbox 空）→7 `stale-base`，Drive 的 `session.md` 位元組不變；(b) 先讓 mirror 與 Drive 一致再改 Drive，並讓一個「同步」在本指令內跑（monkeypatch `store.sync` 若被呼叫就 fail）→本指令不呼叫 sync；(c) R＝outbox 那筆的 md5→通過；(d) R 讀不到（`session.md` 不在列表 md5）→8 | 四案；把 B 的讀取移到同步之後、或把比對拿掉，(a)／(b) 即紅 |
| C-8 | 離線與期限：`FAKE_RCLONE_FAIL=<S>`→8，stderr 有 `agora-lease-unverified agora:<S>` 與 `agora-remote-offline agora:<S> rc=1`；`AGORA_REMOTE_DEADLINE_SECONDS` 設小＋`FAKE_RCLONE_DELAY`→8＋`agora-deadline import-session agora:<S>`；什麼都沒寫 | 兩案 |
| C-9 | 寫入語意：通過後 S 的 ULID 不變；body／raw＝E 的匯出；`agora.source.session_id`＝E；原來源進 `previous_sources`；`--add-tag` 只加不減；S 是 merge 時 `relation` 變 `continue`；S 有非 fork 子 session 時**仍原地寫**（不分支）；Drive 上的 `session.md`＝本機 mirror | 一案驗欄位＋一案帶子 session；拿掉 `previous_sources` 或改回 S7 分支即紅 |
| C-10 | no-op：內容與 header 都沒變→不 stage；S 沒有待送版本→0；S 有待送版本（先用他人租約讓它卡住，再換成自己的租約）→交給上傳器，結束碼反映上傳結果，且 Drive＝mirror（修 P6） | 兩案 |
| C-11 | 上傳結果：inline 下上傳時被拒（前景檢查後、上傳前把租約換成他人的：monkeypatch 一個在 `stage` 之後執行的 hook）→7，stdout 有 `agora:<S>`，outbox 留著；detached（不設 `AGORA_UPLOAD`）→0，之後 `publish-results.jsonl` 出現 S 的一行（`sent` 或 `refused`） | 兩案；detached 案等上傳器結束（有界，不靠 sleep 猜） |
| C-12 | 不帶 `--session` 完全不變：同一 external id 再 import 原地更新、不同 id 新建、他人租約下 inline 回 7（P2／P4／P5 的形狀） | 既有 `test_import_*`、`test_lease_publish_695.py` 必跑＋三個斷言 |
| C-13 | capabilities：`cli.import_session_flag is True`、`capabilities.version == 13`（PR-1 時），其他鍵不變；離線、無副作用 | 改 `test_fingerprint_683.py` 的精確比對 |
| C-14 | 機器行格式：exit 1 的拒絕 stderr 有獨立一行 `agora-writeback-refused agora:<S>`，下一行是 `{"id": "agora:<S>", "code": "<code>"}`；7／8 用既有 marker 與 JSON | 逐一比對；改 marker 字樣即紅 |
| C-H1 | （PR-H）`AGORA_LEASE_HOST` 非空即為租約 host（驗證同 `identity`，不合法不退回 hostname），未設或空字串用 `socket.gethostname()`；`lease.host_id()` 是唯一讀取點，`Leases._who()` 用它 | 設 `AGORA_LEASE_HOST=pool-node-x` 後 acquire 寫出的 `host` 是它、`--session` 對 P6b 的租約通過；設成含空白的值→`agora lease acquire` exit 2、發佈 8 |
| C-H2 | （PR-H）uploader 鎖檔記 `agora-uploader-owner/2 <owner> <host>`；owner 或 host 不同都算 #728 的 owner-mismatch（7）；讀到 `/1` 的舊格式只比 owner | 兩案 |
| C-H3 | （PR-H）capabilities 加 `lease_host_env: true`、`lease_host_env_name: "AGORA_LEASE_HOST"`，版本加一 | 精確比對 |

測試策略：C-1～C-14 都是單元測試（假 rclone、假 agent、隔離目錄），不連真 Drive、不跑真 agent。claude／opencode 的增量 `plan` 只驗 `cursor_ulid` 是 S（一案，用既有的假 claude）。驗收門檻由 PM 定。

## 7. 租約 host 來源一致（PR-H；跨 repo，待與 mylinuxpool-pm-w2 對）

現況：MAS 寫租約與判斷「自己的」都用 `socket.gethostname()`（`lease.py:272-273`）；sidecar 判斷 `_own` 用 `machine_name()`＝`POOL_NODE_NAME` 優先。容器裡兩者不同時，enforce 下 sidecar 永遠認為租約不是自己的（全 409）；反過來，若 host 是節點名而 MAS 用 hostname，MAS 會回 `occupied`（P6b）。

建議（J-4）：

- MAS 新增 `AGORA_LEASE_HOST`，規則與 `AGORA_LEASE_OWNER`（#728 C-3）相同：非空就用、不合法就錯（不悄悄退回）、未設或空字串用 hostname。只在 `lease.host_id()` 讀。MAS **不讀** `POOL_NODE_NAME`：agora 不綁池的變數名；對應關係放在 MLP 已有的那一處（`lease_owner_env.py` 的 `merge_lease_owner_env`，同時設 `AGORA_LEASE_OWNER` 與 `AGORA_LEASE_HOST`）。
- MLP：capabilities 有 `lease_host_env` 才設；值取 `machine_name()`，它回 `""`（名字不是單純名稱或是 IP）時**不設**——此時 MAS 用 hostname，仍不一致，enforce 照舊 409（fail-closed，不猜）。
- 一致之後 `_own` 成立，409 消失。切換前已寫下的租約 host 是 hostname：兩邊都會當成別人的，直到過期＋slack（TTL 600 時 690 秒，TTL 3600 時 3690 秒）。建議在 `mode=off` 時切換，或接受一個 TTL 的拒絕。
- 不動：session header 的 `agora.source.host`（`cli.py:265`，資訊欄位）與 sidecar 的 `host:` tag；要不要統一另開單。

待與 w2 對的項目：(1) 變數名與優先序（J-4 的兩個選項）；(2) sidecar 設值的地方與 `""` 的處理；(3) 切換時機與既有租約的過渡；(4) §8 的 M-1～M-4。

## 8. 與 MLP 的介面（待與 w2 對）

- **M-1 偵測**：`agora capabilities --json` 的 `cli.import_session_flag` 為 `true` 才帶 `--session`；否則照今天不帶。舊 agora 收到 `--session` 回 2（P3），不會分叉，但也不是拒絕語意，sidecar 不要依賴它。
- **M-2 結束碼的處置**（建議）：0＝已寫回 S（背景時最終結果看 `publish-results.jsonl` 的 `sent`／`refused`／`rescued`，`rescued_as` 是另存的新 ULID）；3＝在本機 outbox；1、14、7＝確定拒絕→保留分叉（自己再跑不帶 `--session` 的 import）；4＝S 還在這台被接續→稍後再試或分叉；8＝不明→稍後再試，重試上限後分叉；2＝錯誤→照今天的 retry。stdout 空＝什麼都沒寫。
- **M-3 租約連續**：sidecar 不要在崩潰與寫回之間重新取得 S 的租約；寫回前 `agora lease inspect` 看到的 `started_at` 晚於崩潰那段對話的開始時刻，就不要帶 `--session`（R-1）。
- **M-4 host**：§7。

## 9. 架構清單（非作者審查照這份審）

- 模組切割：判斷在 `session_writeback.py`，`cli.py` 只解析、印、寫；寫入沿用 `_save`／`stage`／上傳器，沒有第二條寫入路徑。
- 介面：一個新旗標、沿用既有結束碼（只新增 marker `agora-writeback-refused` 與 exit 1 的五個 code）、一個 capability 欄位。
- 依賴方向：`cli → session_writeback → {lease, publish, store, header, errors}`，無環。
- SOLID：
  - 單一職責：前置判斷（純讀＋一次定向查）與寫入分開；符合。
  - 開放封閉：不改 `publish.refuse`、`lease.gate` 的既有語意，前景檢查是新的呼叫方；符合。
  - 里氏替換：不適用（沒有子類）。
  - 介面隔離：`Refusal` 只帶 code／exit／marker；符合。
  - 依賴反轉：`session_writeback` 經 `store.Drive` 與 `lease.Leases` 的既有介面查遠端，測試用假 rclone；符合（沒有另立抽象，理由：沿用 #695 的做法，假 rclone 已足夠）。
- 契約編號 C-1～C-14、C-H1～C-H3，與 §6 的測試一一對應。

## 10. 被捨棄的方案

- **把 `--session` 做成「確定目標後交給背景上傳器判斷」**（不做前景檢查）：背景下 7／8 不能反映到結束碼（P9），而且拒絕時 mirror 已改、outbox 卡住（P5），sidecar 無從決定保留分叉。
- **前景直接 inline 上傳**（強制 `AGORA_UPLOAD=inline`）：結束碼最準，但指令時間由 Drive 決定（push 期限預設 240 秒），超過 sidecar 的 import 逾時；前景檢查＋背景上傳＋上傳時再檢查一次，已足夠，最終結果有 `publish-results.jsonl`。
- **前景接手過期的他人租約**（同上傳器的 C-4 接手）：寫回是補救，不是搶 session；接手應由 sidecar 明確 acquire。
- **以內容前綴證明 E 接自 S**（E 的輪是否以 S 的輪開頭）：跨 agent 接續會轉換內容，前綴不穩；改用租約有效持有＋基底比對＋`previous_sources`。
- **以 E 的 `created_at` 證明租約連續**：claude 的 `created_at` 是 jsonl 第一個 timestamp（`agents/claude.py:399-400`），接續時是舊歷史的時間；agy 沒有（`agents/agy.py:191`）。不可靠。
- **新增結束碼**：既有 1／4／7／8／14 的語意已涵蓋；新碼會讓 MLP 的分類多一處。

## 11. 風險與未決

- **R-1（剩餘缺口）**：我方租約過期→他機接手、發佈、釋放→我方重新取得租約→其他指令的同步把他機新版拉進 mirror→才寫回：租約有效、R＝B，會覆寫他機的新版。agora 不知道這段對話的開始時刻，自己關不掉。緩解：M-3；根治：PR-2b 的 `base_md5`（不在本單）。由誰決定：PM（是否接受）、w2（M-3）。
- **R-2**：前景檢查到上傳之間的空檔（秒級）。上傳時 `publish.refuse` 再檢查租約與基底；上傳器確認後到 copy `session.md` 之間的 TOCTOU 是 #695 已記錄的既有限制。
- **R-3**：上傳時 S 剛被刪，既有救援會另存新 ULID（`_rescue_deleted`）。這不是靜默：`publish-results.jsonl` 記 `rescued` 與 `rescued_as`。要不要對 `--session` 的寫回關掉救援（改成卡在 outbox），交 PM；本設計建議保留救援（不丟內容）。
- **R-4**：不守租約的寫者（舊版 agora、未設 owner 的機器）仍可能覆寫；同 #695 的限制。
- **R-5**：J-1＝A 時，`mode=off` 下 `--session` 沒有用處；要等 #2244 的 enforce 決定（本人）。
- **R-6**：`cli.py` 4249 行；判斷放新模組，`cli.py` 估增 40～80 行。實作者跑 qmetrics。
- 未決：J-1～J-4（PM）；§8 的 M-1～M-4 與 §7 的四項（w2，經 PM）；R-3（PM）。
- 沒驗：真 Drive、真 sidecar kill -9 端到端、claude／opencode／agy 真 agent 的 E 與 S 對應、`AGORA_LEASE_HOST` 在真容器的值。

## 12. PR 切分（每個合了 main 都不會更糟）

- **PR-1**：`session_writeback.py`＋`cli.py` 的 `--session`、`fingerprint.py`（`cli.import_session_flag`、version 13）、README 的結束碼表加 `--session` 一段、C-1～C-14。不帶 `--session` 的行為不變（C-12）；capability 與功能同一個 PR，不會宣稱沒有的能力。
- **PR-H**：`lease.host_id()`、`background` 的 owner/2、capabilities 的 `lease_host_env*`、C-H1～C-H3。未設 `AGORA_LEASE_HOST` 時行為不變。與 PR-1 互不依賴，順序由 PM 排；建議等 w2 對完 J-4 再開工。
- 排序由 PM 定。#701 部署之後（工單）。

## 13. 架構文件

同一個 commit 更新：`docs/architecture/decisions.md` 加 D-69（設計提案，待非作者審查）；`docs/architecture/overview.md` 模組地圖加 `session_writeback.py`（設計中）、公開介面加 `--session` 與 capability。
