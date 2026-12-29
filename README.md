# Agora lite

找、合、接 coding agent 的 Session。Session 以一般檔案存在 Google Drive，opencode 與 Claude Code 都能接著做。設計見 [docs/design.md](docs/design.md)。

## 安裝

```bash
uv tool install --editable .     # 之後就有 agora 指令
```

需要：
- `rclone`；
- `~/.config/agora/rclone.conf`：remote 名稱是 `gdrive`，scope 是 `drive.file`。第一次打 `agora`（互動模式）時會引導你用瀏覽器授權；也可以自己跑 `rclone config create gdrive drive scope=drive.file --config ~/.config/agora/rclone.conf`；
- **選填**自己的 OAuth client（Google Cloud 的 **Desktop** client）。rclone 內建的 client 配額是所有 rclone 使用者共用的，被限流時一次 rclone 約 50 秒，用自己的約 0.6～0.8 秒。

  怎麼給：**在首次設定選第二個項，給它一個 client 設定檔的路徑**——把 Google 下載的 JSON 存成檔案、把路徑給它；或給一個兩行 `Client-ID=`／`SECRET=` 的文字檔。值由 agora 讀出來直接交給 rclone，不會印出來、不寫進 log、也不經過 shell。讀不到（檔案不在、不是 UTF-8、裡面沒有 `client_id`／`client_secret`）時會問你要不要重來一次，還是改用內建的 client。`web` 類型的 client 不收：rclone 對它用 `http://127.0.0.1:53682/` 當回呼，那種 client 授權一定會失敗。

  **不要把 secret 打在命令列上**（會留在 shell 的歷史紀錄裡）。真的要自己跑 `rclone config create`，就讓值從檔案來：

  ```bash
  CONF=~/.config/agora/rclone.conf
  JSON=~/Downloads/client_secret_xxx.json      # Google 下載的那個
  ID=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["installed"]["client_id"])' "$JSON")
  SECRET=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["installed"]["client_secret"])' "$JSON")
  rclone config create gdrive drive scope=drive.file client_id="$ID" client_secret="$SECRET" --config "$CONF"
  unset ID SECRET
  ```

  設完就把那個 JSON 移走或刪掉：值已經在 `rclone.conf`（權限 600）裡了。授權時同意畫面**要選正式版**：testing 模式的 refresh token 只有 7 天。換 client 之後以前建的檔案要自己搬（見 design D5）；換機器只要複製 `rclone.conf` 與 `config.json`。

- `opencode`、`claude`、`agy`（Antigravity CLI；用到哪個裝哪個）。

- **指定 agent 執行檔**（#77）：預設就是 PATH 上的 `opencode`／`claude`／`agy`。`AGORA_OPENCODE_CMD`／`AGORA_CLAUDE_CMD`／`AGORA_AGY_CMD` 可以把它們換成指定的執行檔（值是執行檔路徑或 PATH 上的名稱，例如包裝過、或繞過包裝的 `claude-real`）。所有要跑 agent CLI 的呼叫都經過它：continue 開 agent（互動與 `--headless` 的 `serve`／stream-json）、opencode 的 `session export`／`session import`／`session delete`、merge 的要約（summarize）；沒設定就是用預設名。claude 的 import／export 直接讀寫 `~/.claude` 的檔案，不叫 CLI；agy 的 import／export 直接讀它的 db，也不叫 CLI；agora 也不會為了版本去跑 `--version`（版本從 jsonl／匯出檔讀）。這是正式介面（MyLinuxPool 的 sidecar 用它指定 worker 上的執行檔），不是測試專用的旋鈕；細節見 [docs/design.md](docs/design.md)。

- **agy 的目錄**（#26）：`AGORA_AGY_HOME` 換 agy 的資料目錄，預設 `~/.gemini/antigravity-cli`；測試與隔離用。agora 的 agy 轉接器在 agy 的目錄裡只讀寫 `conversations/` 與 `conversation_summaries.db`（覆蓋對話前會另備份到 agora 自己的 `~/.local/state/agora/agy-backups/`），**不讀 agy 的憑證檔**。同 agent 的接續可用，會寫入你真的 `~/.gemini/antigravity-cli`；**建議使用前先備份**。範圍見下面「agy 的範圍與限制」。

- **同步時的「存在檢查」有上限**（#600）：列表裡沒有、但本機有的 session（可能是別台刪的），每一筆都要單獨問 Drive 一次才標成「雲端沒有」。每輪 `sync` 最多問 `AGORA_MISSING_LOOKS` 筆（預設 30），或用滿 `AGORA_MISSING_LOOK_SECONDS` 秒（預設 20）就停；每問完一筆就存起來，被中斷也不會白做；沒問到的下一輪接著問（游標在 state 目錄的 `missing-look`），在那之前它們不算被刪。單筆查詢超過 10 秒（`AGORA_LOOK_TIMEOUT_SECONDS` 可調，慢網路可調大）算「查不到」，留到下一輪，不算被刪。同時只有一個 agora 在問，其他的這一輪略過。有留到下一輪時，stderr 會多一行 `存在檢查：這次問了 N 筆，確認不在 M 筆，還有 K 筆留到下一輪`（不進 stdout，`--json` 不受影響）；有留到下一輪的才會印。第一次遇到上千筆、想一次排空時：`AGORA_MISSING_LOOKS=100000 AGORA_MISSING_LOOK_SECONDS=36000 agora search session --strict --limit 1`（`--strict` 不受 5 分鐘節流；中斷了下次接著問）。這三個變數要給大於 0 的整數，不然出錯。

第一次執行時，agora 會在 Drive 建一個 `agora/` 資料夾，並把它的 folder ID 記到 `~/.config/agora/config.json`。

- **同步節流秒數**（#863）：`sync`、`search` 等經節流的指令，距上次同步（`<state>/last-sync`）不到這麼多秒就不重新列 Drive。預設 300 秒，`AGORA_SYNC_THROTTLE_SECONDS` 可調（worker 由部署端設 600）；空字串視為未設（用 300）；要給正整數，不是的（0、負數、非數字）退回 300，並在 stderr 印一行 `[agora] AGORA_SYNC_THROTTLE_SECONDS='<值>' 不是正整數，改用預設 300`。`search --no-sync` 的過舊門檻另由 `AGORA_STALE_SYNC_MINUTES`（預設 15 分鐘）決定，節流調到 900 秒以上時要一併調大；`search --strict` 不受節流。同一台機器上另一個 agora 正在列 Drive 時（`search --strict`、`pull`、`show --remote`、背景暖機都算），到期的節流指令不另外再列一輪，stderr 印 `[agora] 另一個 agora 正在列 Drive，這次用本機索引` 並用本機索引回結果（exit 0）；非節流的指令（`search --strict` 等）照樣連 Drive、不等待（#873）。一般 `search`（非 `--strict`、非 `--no-sync`）到期、本機索引有資料且上次同步不到 3600 秒前時，同步改由分離的背景行程做（期限 900 秒），這次先用本機索引回結果，stderr 印一行 `[agora] 到期的同步改在背景進行，這次先用本機索引（上次同步在 N 分鐘前）`；從未同步或索引是空的仍在前景同步；超過 3600 秒時先嘗試前景同步，若該輪未完成，後續一般搜尋改嘗試背景同步並警告結果可能落後；設 `AGORA_SYNC=inline` 要求前景同步（#870）。`show` 不做整輪同步：節流窗內不碰 Drive，但本機沒有這個 id、或它上次被跳過時仍會查這一個 session（`lsjson sessions/<ulid>`，需要時下載它）。只有到期才把整輪交給背景行程（`sync_child --background`，期限 900 秒，間隔至少一個節流秒數）；離線、限流、`AGORA_SYNC=inline`、`--no-sync`、重試間隔內都不啟動。所以 `show` 不再順帶更新別的 session、不推進同步時鐘、也不叫起上傳器。背景那一輪分批下載：一批的大小跟剩餘期限算（上限 200 筆、下限 10 筆），新的 session 先落地；被期限切斷時已下載的會留在本機，下一輪只補剩下的。背景那一輪沒跑完時，`search` 與 `show` 的過舊警告句尾會多一句「上次背景同步沒完成（類別，時刻）」；完整跑完一輪就清掉。
- **上傳後的確認查詢有自己的上限**（#787、#817）：`push`／背景上傳把一份版本送上去之後，會直接問 Drive「那個資料夾裡的 `session.md` 是不是剛送的那一份」——同一輪要確認的版本不超過 16 筆時逐筆問，超過 16 筆時改成一次列出 `sessions/` 整庫（一批只問一次）。逐筆那一問超過 60 秒（`AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS` 可調，慢網路可調大）就算「查不到」，整份版本留在 outbox 下一輪重送；這個上限只管 outbox 的確認，跟上面 sync 存在檢查的 10 秒（`AGORA_LOOK_TIMEOUT_SECONDS`）分開，也跟 `--not-exist-upload` 復活前那個存在查詢（走 `AGORA_RCLONE_CALL_TIMEOUT_SECONDS`，預設 300 秒）分開。要給大於 0 的整數，不然出錯。
- **outbox 最舊一筆積壓過久告警**（#973）：`AGORA_OUTBOX_STALE_SECONDS` 設定告警門檻秒數，預設 `3600` 秒（只收正整數；空字串、0、負數、非數字等其他值一律退回 `3600`，不多印行、不影響退出碼）。前景指令走到 outbox 提示路徑時，若最舊一筆的年齡（`now - since`）嚴格大於門檻，會在 `stderr` 印 `agora-outbox-stale count=<N> oldest_id=agora:<ULID> age_seconds=<INT> threshold_seconds=<INT>` 與 `[agora] 告警：outbox 最舊一筆（agora:<ULID>）已積壓 <INT> 秒（門檻 <INT> 秒，共 <N> 筆）`。`agora outbox status --json` 頂層末尾新增 `stale` 欄位（`null` 或 `{"oldest_id", "age_seconds", "threshold_seconds", "count"}`），`v` 維持 `1`、`stderr` 維持恰一行 `agora-outbox-status`。

## 指令

```
agora <動作> <型態> [session_id] [選項]
```

動作是 `search`、`import`、`merge`、`continue`、`delete`、`edit`、`show`、`pull`、`push`；
型態目前只有 `session`。另有 `agora migrate inventory`（搬遷盤點，唯讀；見 [docs/migration.md](docs/migration.md)），它不在這個 `<動作> <型態>` 的格式裡。

不帶參數執行 `agora` 進入互動模式。關掉 kitty 鍵盤協定是為了讓輸入法能選字：沒有設定時 agora 會自己設成 1（關掉）；自己設了就照你的設定：只有 1 會關掉，其他任何值（包括空字串）都會打開。

**互動模式的鍵分兩邊**，看焦點在清單還是預覽區；只有 `Tab`、`shift+tab`、`q` 共用。底部按鍵列只印**目前焦點那一邊**能用的鍵，焦點換了就跟著換。

⚠️ **`Tab` 不再換頁**：換頁改成 `[`、`]`，只在清單有焦點時有效；`Tab`／`shift+tab` 現在都是在清單與預覽區之間切換焦點，頁面不會變。習慣用 `shift+tab` 切焦點的人照舊——`Tab` 現在也一樣是切焦點。

**焦點在清單**（清單本身，或篩選框；篩選框裡的字母鍵都是打字）

| 鍵 | 動作 |
|---|---|
| `↑` `↓` | 移動游標 |
| `[` `]` | 換頁（Agora／未匯入） |
| `空白` | 勾選／取消這一列 |
| `a` | 全選切換 |
| `/` | 篩選（id、agent、標題、目錄） |
| `ctrl+t` | 篩選切換「標題／內文」 |
| `Enter` | 接續（Agora 頁：可選 agent 與是否 fork，顯示工作目錄，確認同步間隔）／匯入（未匯入頁）。篩選框裡的 Enter 只收掉篩選框 |
| `m` `e` `d` `p` `P` | 合併／改標頭／刪除／pull／push |
| `Esc` | 篩選框開著時：清掉篩選、收起篩選框 |
| `Tab` `shift+tab` | 切到另一邊（清單 ⇄ 預覽區；兩個鍵都一樣）。從篩選框切出去等同按 `Enter`：篩選框收起來，篩選照樣生效 |
| `q` | 離開 |

**焦點在預覽區**（預覽區本身，或它的搜尋框；搜尋框裡的字母鍵都是打字）

| 鍵 | 動作 |
|---|---|
| `j` `↓`／`k` `↑` | 游標往下／往上移一列（游標那一行整行高亮） |
| `PgUp` `PgDn`／`←` `→` `Home` `End` | 翻一頁／在行內移動 |
| `g` | 到最前面（**先把還沒載入的內容全部載入**） |
| `G` | 到最後一行 |
| `/` | 搜尋**整份** Session：不分大小寫、不含檔頭，顯示「第 k 個／共 N 個」，符合會標亮 |
| `n` `N` | 下一個／上一個符合，到頭時繞回另一端 |
| `Esc` | 搜尋框開著時關掉它；沒開時清掉標亮與計數 |
| `Tab` `shift+tab` | 切到另一邊（清單 ⇄ 預覽區；兩個鍵都一樣）。從搜尋框切出去會關掉搜尋框、還沒送出的字丟掉，已有的標亮留著 |
| `q` | 離開 |

預覽區是唯讀的 Markdown 原文（有語法上色）。為了順，平常只讀檔案**尾端**一段，游標往上（`k`、`↑`、PgUp，或滑鼠滾輪捲到頂）才補前面的內容，而且畫面不會跳；`g` 一次全部載入。清單的 `/`（篩選）與預覽區的 `/`（搜尋整份對話）是兩個不同的搜尋。

`import`、`delete`、`merge`、`pull`、`push` 一次可以處理多個，處理時在 stderr 逐行印
`k/N` 進度，stdout 只印 agora id（所以可以直接接管線）。被 Ctrl-C 中斷後，重跑同一個
指令會接著做：import 略過已匯入的、delete 略過自己刪過的、merge 沿用已寫好的要約、
pull 略過已經是新的。

```bash
# 初次引入（只上傳指定的那一個 Session）；--external-session-id 可以給多次或用逗號分隔
agora import session --external-session-id ses_xxxx --agent opencode --header 'title=CSV 規劃'
agora import session --external-session-id 0f1e…-uuid --agent claude
agora import session --external-session-id 0f1e…-uuid --agent agy   # agy 的 id 是 conversations/<id>.db 的檔名
agora import session --external-session-id ses_a,ses_b --external-session-id ses_c --agent opencode
agora import session --external-session-id 0f1e…-uuid --agent claude --as-new   # 搬遷：忽略同來源的舊格式 Session，重匯成新的
agora import session --external-session-id 0f1e…-uuid --agent claude --session agora:<ULID>   # #826：把這段對話寫回既有的 Session（原地取代，不新建；結束碼見下）
agora import session --external-session-id 0f1e…-uuid --agent claude --session agora:<ULID> --require-own-publish
agora import session --external-session-id 0f1e…-uuid --agent claude --exclude-session agora:<ULID>
agora migrate inventory --json --must-keep ~/keep.txt   # 搬遷盤點（唯讀）：哪些舊格式 Session 可以丟；流程見 docs/migration.md
agora outbox status [--json]   # outbox 狀態快照（唯讀、不連網、不取鎖）：每筆在等什麼、上傳器有沒有在跑、限流窗；見「Drive 限流時的退避」

# 找：--filter KEY=VALUE 是全等，KEY~=TEXT 是包含；text 是全文
agora search session --filter text~=表格
agora search session --filter agent=claude --filter tags=csv
agora search session --filter generated.by~=opencode
agora search session                          # 沒有 filter＝列出全部；到期時同步改在背景進行、這次先用本機索引（stderr 一行說明；要新鮮就加 --strict，或設 AGORA_SYNC=inline 在前景同步；#870）
agora search session --filter text~=CSV --no-sync   # 不連 Drive，只查本機索引
agora search session --strict                  # 一定連 Drive；連不上或找不到 sessions/ 就 exit 2，不退回本機索引；只有 exit 0 且 stdout 是 JSON 陣列（空結果 []）才算「沒有候選」；期限用完（exit 11）或限流（exit 12）時 stderr 第一行仍是 marker，之後多一行提示改用 `--no-sync`（#873）
agora search session --filter tags=ai:claude-work --json   # 機器可讀：一個 JSON 陣列（欄位見 docs/design.md 5.1）
agora search session --sort updated --limit 10   # 依標頭最後被動過的時間（edit --add-tag 會刷新），只取前 10 筆
# 每行：agora id、對話日期、agent、標題或摘要；最後更新日與對話日期不同時補
# 「（更新：YYYY-MM-DD）」。清單順序預設仍是對話日期（新到舊）；--sort updated 改依標頭最後更新時間。
# --limit N 取排序與去重之後的前 N 筆（整數 ≥ 1）；--sort／--limit 只有 search 吃。
# 本機正在接續的標 (使用中)；只看得到這台機器的鎖，別台機器上的接續看不到。

# 合併成一個新的 Session（空白或逗號分隔都可以）
agora merge session agora:01K6…, agora:01K7…, agora:01K8…

# 接著做（agent 結束時自動存回，印出新的 agora id）
agora continue session agora:01K6… --agent opencode
agora continue session agora:01K8… --agent claude --dir ~/proj

# 接續期間每幾分鐘自動寫回（預設 5 分鐘；0 ＝ 只在結束時寫回；小數可）
agora continue session agora:01K6… --agent opencode --sync-period 1

# 從同一點分岔：先複製出新 Session 再開 agent，原本那個不動，寫回都寫到新的那個
agora continue session agora:01K6… --agent opencode --fork

# 啟動方交付 harness（單一 agent 生效，不改使用者層級檔案）
agora continue session agora:01K6… --agent opencode --harness-file /path/to/harness.md

# 把自己的參數原樣轉給 claude（只有 claude 吃；opencode／agy 收到會報錯）
# --agent-arg 只收 = 形式；-- 之後的一整串原樣接在 agora 自己的旗標後面（-- 放最後）
# 短旗標分開寫（-cp、-r<id> 這種合併／黏值會被拒）；多值旗標用 --flag=值，每個值一個
agora continue session agora:01K8… --agent claude --agent-arg=--effort --agent-arg=medium
agora continue session agora:01K8… --agent claude -- --permission-mode bypassPermissions --effort medium

# 改標頭：給 --header／--header-file／--add-tag 就直接疊加；都不給就用 $EDITOR 打開
# --add-tag 附加 tag（不覆蓋原有的、不重複，可重複給）；和 --header 併用時先套 --header 再附加
# 新附加有效 role:（後綴非空白）時 title 取最後一個去重後新增 role 的完整後綴；同次明給 title 優先
# 只改 header tags、用 editor 或重加既有 role 不推導 title；不回填歷史 Session
# --add-tag 只有 import、continue、edit 吃，其他指令收到會報錯（exit 1）
# --add-tag 的值不能是空字串或只有空白，否則 exit 1，什麼都不做（不會開 $EDITOR）
agora edit session agora:01K6… --header 'tags=[csv, 表格]' --header 'status=stable'
agora edit session agora:01K6… --add-tag csv --add-tag 表格
agora edit session agora:01K6…

# 刪除：本機立刻不見（鏡像、索引、outbox 那一筆），Drive 那份由背景移到垃圾桶
# （30 天內可以在 Drive 網頁還原）。指令不等背景。一定要加 --yes
# 有找不到的 id 時整批都不刪（exit 1）；自己刪過的 id 重跑時會略過
# 正在接續的（本機有人在寫回它）跳過不刪，並寫出是誰在用（agent、目錄、開始時間）；
# 其他照刪，exit 1；全部都被鎖住時什麼都不刪並明說。等它結束再重跑就會刪掉
# 要連使用中的一起刪：加 --force（--force 也要 --yes）。刪掉之後那個 agent 的寫回
# 會另存成新的 Session（原本那個 id 不會再有更新），刪之前會逐個警告
agora delete session agora:01K6… --yes
agora delete session agora:01K6…, agora:01K7… --yes
agora delete session agora:01K6… --force --yes    # 連正在接續的一起刪（會先警告）

# pull／push 只吃給的 id（pull 沒有 --all；push 另有 --all，見下面「push session --all」；id 的前綴決定意思，不從形狀猜）
# agora:X → agora 的 Session；opencode:<id>／claude:<id>／agy:<id> → 這台機器上的 agent session
agora pull session agora:01K6…                    # 拿下 session.md 與它指到的原始檔
agora pull session claude:0f1e…-uuid              # 把那個 session 的全文寫進本機快取
agora pull session agy:0f1e…-uuid                 # 把那個 agy 對話的閱讀版寫進本機快取

# 把給的 agora Session 寫回 Drive：只傳 session.md 與它標頭指到的那一個原始檔
agora push session agora:01K6… agora:01K7…

# 雲端沒有的 Session（被另一台機器刪掉的）：本機的副本與索引都留著，標成「雲端沒有」，
# 同步**不會**自己清掉——要不要刪、要不要傳回去，是你的決定，要明確說。
agora search session --filter cloud=no        # 只列出雲端沒有的（每行最後標「(雲端沒有)」）
agora search session --filter cloud=yes       # 列出雲端還有的
agora pull session agora:01K6… --not-exist-delete   # 雲端沒有 → 刪掉本機這份
agora push session agora:01K6… --not-exist-upload   # 雲端沒有 → 把它傳回去（撤銷刪除）
# 兩個 flag 都不加時只印一行提醒、不動。還在 outbox（未上傳）或正在接續的不算「雲端沒有」，
# 也不會被 --not-exist-delete 刪掉。continue／edit 遇到雲端沒有的會拒絕（exit 1），
# delete 雲端沒有的只刪本機這份。對 agent 的 id，--not-exist-delete 是「agent 那邊已經沒有了，
# 就刪掉它的全文快取」；對 agora 的 id，Drive 上沒有 sessions/（資料夾 id 或 token 的問題）
# 時會拒絕那一個，不會當成刪除。

# 看標頭＋閱讀版／原始匯出
agora show session agora:01K6…
agora show session agora:01K6… --raw
agora show session agora:01K6… --remote    # 只向 Drive 取這一個 session.md（不同步、不寫本機；逾時 11、連不上 13、遠端沒有 14）
```

**內容指紋：** `agora show session <id> --fingerprint` 與 `agora search session --json --fingerprint` 對已持久化閱讀版 body 的原始 UTF-8 位元組計算 `sha256:`；換行字元也會影響結果。這不是完整上下文的完整性證明：閱讀版不含 tool result 或 thinking，未知事件仍可能產生 `[skip …]` 並改變指紋。Claude 的 `pr-link` 與 #918 的 6 個中繼型別（`file-history-snapshot`、`file-history-delta`、`custom-title`、`agent-name`、`permission-mode`、`progress`）保留在 raw，新的閱讀版不包含它們；使用者真正輸入的 `[skip pr-link]`（或這些型別名的 `[skip …]`）仍是內容。

#948 起，Claude 頂層行的型別不認得、且沒有對話訊息（`message.role` 不是 user／assistant，而且 `message` 讀不出文字）時，閱讀版與指紋都不含它，匯出時 stderr 印一行型別名與次數；`api-request`、`api-request-shape` 也是中繼型別，即使帶訊息也不輸出。帶對話訊息的不認得型別仍輸出 `[skip …]` 並改變指紋。`api-request-blob` 不在靜默名單內，所以 #948 不保證解掉它造成的指紋變動（見 docs/design-notes/948-claude-unknown-types.md）。指紋的 `fingerprint_reading_rev` 由 2 升到 3。

升版不會自動改寫現存檔。含 `pr-link` 的舊對話首次以新版重新匯出時，閱讀版與先前保存的指紋可能改變一次，且相鄰訊息可能合併。twin 換版時，請在安全點以同一新版先正常重新匯出並確認已持久化，再重新取得準備指紋和 fork；準備、關閉與驗證期間都用同版，並停止舊版寫者寫入同一 session。若有未完成的寫入或同步狀態不明，應中止並重新準備，保留既有比較與租約檢查。

冷機器的 `search --strict` 若期限用完，可執行 `AGORA_REMOTE_DEADLINE_SECONDS=1800 agora search session --strict --limit 1`，沒做完就再跑一次。

`push session` 只傳指定 ID，不順帶排空其他 outbox；背景 uploader 仍處理全部。push 共用總期限，預設 240 秒，可用 `AGORA_PUSH_DEADLINE_SECONDS` 設定有限正秒數（最多 86400）；到期回 exit 11 並輸出階段及積壓。已確認的項目可能已完成，未經 md5 確認的保留待重試。對 unmanaged 的 mirror push，會先比對雲端 `session.md` md5 與本機索引：版本不同時 exit 7 並先備份到 `<state>/push-rejected/`（注意這不是 compare-and-swap，仍受 TOCTOU 與無序 md5 限制）；雲端 md5 不可用時 exit 8，只有已列在列表的項目可加 `--not-exist-upload` 略過檢查直接覆蓋（這是 #800 新增的覆寫用法；若本機索引缺列，覆寫後下一次不帶旗標的編輯仍會 exit 7，需備份＋pull）。

### push session --all（#874）

```bash
agora push session --all    # 把這台機器還沒送到 Drive 的全部推完；不給 id
```

給「要丟掉這台機器的 state 之前，先確定沒有東西只存在這裡」的呼叫方（例如重建容器前）。能力偵測看 `agora capabilities --json` 的 `cli.push_all_flag`（`true`），不要比對 `capabilities.version`。

- **做什麼**：在總期限內等上傳鎖（等法和 `push <id>` 相同），拿到鎖後跑背景上傳器那一套：先送 outbox（`.done-` 與只剩 `.old-` 的條目會先放回去），再處理待移垃圾桶的佇列，反覆到送完或沒有進展為止。前置沿用 push 的：補存中斷的接續、`AGORA_PUSH_DEADLINE_SECONDS`（預設 240）、SIGTERM。不做鏡像 push、不起脫離的上傳器、不放租約。
- **stdout 恰好一行** `{"remaining": <n>}`，`_begin_drain` 標記之後的任何結束（含 SIGTERM、輸入錯）。兩個例外：argparse 用法錯（stdout 空）、`_begin_drain` 標記之前到達的 SIGTERM（沒有那一行）；MLP 對 stdout 空要當 null。物件目前只有 `remaining` 一個鍵，以後只會往後加鍵。`n` 是這些名字的聯集：outbox（含 `.old-`／`.done-`／`.tmp-` 殘骸）、待移垃圾桶的佇列（只算 ULID 形狀的名字）、中斷的接續（`pending/*.json`）、`outbox/.bad`、`pending/.bad`。數不出來時 `n` 是 `null`（state 目錄不存在或讀不了）。其他訊息一律走 stderr。
- **`exit 0` ⇔ `remaining == 0`**（唯一例外是 exit 1 的輸入錯）。所以 exit 0 時不必看 stderr：補存時若碰到別的 owner 的背景上傳器，`agora-uploader-owner` marker 與 JSON `owner-mismatch` 仍會印，但全部送完就回 0，不是 7。
- **輸入錯 exit 1**（沒有跑 drain，stdout 照樣一行）：帶了 id、`--not-exist-upload`、`--local-only`、`--remote`、`--json`，型態不是 `session`，或 `AGORA_PUSH_DEADLINE_SECONDS` 不合法。其他動作帶 `--all`（例如 `search session --all`）也是 exit 1，但那不是 drain，stdout 是空的。**id 寫在 `--all` 後面**（`push session --all agora:X`）是 argparse 自己判的：在 CPython 3.12.3 是 exit 2、stdout 空，較新的修補版可能走 exit 1 加一行；呼叫方把「stdout 空、非 0」當成沒有 drain、數不出來。state 目錄不存在：exit 2、`{"remaining": null}`，不建立任何目錄（指錯的 state 目錄若存在而且是空的，會回 0：呼叫方要確認 `AGORA_STATE_DIR` 指到對的 state）。

| exit | 何時 | stderr |
|---|---|---|
| 0 | 全部送完，`remaining` 是 0 | — |
| 1 | 輸入錯 | `[agora] …` |
| 2 | state 不存在或讀不了、上傳路徑的其他錯誤、非預期例外 | `[agora] …` |
| 3 | 還有剩：推不動、有接續還在跑、`.bad` 裡有東西、舊格式條目、F1 殘骸（`.old-` 加 `.tmp-/session.md`，要等下一次存入才收尾） | `[agora] …` |
| 7／8 | 剩下的 id 被租約拒絕，8 優先。**7 要讀 JSON 的 `code`**：`occupied`（別人持有，也可能是身分變數設錯）、`lost`、`stale-base`（別台已改過，要人處理） | `agora-lease-conflict`／`agora-lease-unverified agora:<ULID>` 加 JSON 行 |
| 11 | 期限用完（等鎖、補存、單次呼叫逾時被吞掉但總期限已過也算） | `agora-deadline push budget_seconds=<N> elapsed_seconds=<N>` |
| 12 | 限流窗擋下 | `agora-rate-limited push next=<時刻> retry_after_seconds=<N>`（每個行程一行） |
| 13 | 這次 drain 有剩下的 id 是因為離線（列 Drive、查單一 session、上傳或上傳後確認連不上），租約託管的也算 | 不印 `agora-remote-offline`，也不印 7／8 的租約行：13 排在 7／8 之前；`push <id>` 的離線仍是 exit 2 |
| 143 | 被 SIGTERM，而且還有剩 | — |

- **11／12 不代表重試一定會好**：分類先看期限與限流，所以 `remaining` 裡可能還有 `.bad`、F1 殘骸這類不會自己變好的項目。重試後若變成 3，就交給人處理。
- **`.bad` 會算進 `remaining`**：裡面可能是唯一的一份。`.bad` 非空時 drain 不會回 0；把內容取出、確認之後刪掉 `.bad` 裡那一份，再 drain 一次。
- **舊格式條目與 F1 殘骸**（`.old-` 加 `.tmp-/session.md`）drain 送不出去，會一直回 3；用 `agora outbox status --json` 查（`form=partial`）。
- **租約與身分**：條目不記錄 owner／host，送出時用的是 drain 這個行程的身分。Drive 上沒有租約的 session 一定送得對；別人持有的有效租約會回 7，條目留在原處；別人的租約已過期時，drain 會用錯的身分接管它。所以 `docker exec` 要用跑 agent 的使用者，帶同樣的 `HOME`／`AGORA_STATE_DIR`／`AGORA_CACHE_DIR`／`AGORA_CONFIG`，以及和 sidecar 相同的 `AGORA_LEASE_OWNER`／`AGORA_LEASE_HOST`（同一個 state 目錄的寫者都要用同一組）。
- **呼叫順序**：先關掉所有 agent，再 `push session --all`，回 0 之後才搬 cache、停舊容器；非 0 就不要刪舊容器（cache 裡 Drive 上已有的 session 的未送更新，會在新容器第一次完整同步時被雲端的舊版蓋掉）。

每次 rclone 呼叫都有上限：列表等操作預設 300 秒，copy／move 預設 1800 秒（可容許約 40 KB/s 的 70 MB 傳輸）。可用 `AGORA_RCLONE_CALL_TIMEOUT_SECONDS` 設定有限正秒數覆寫；逾時後未確認的 outbox 項目保留，下一輪可重試。慢速網路可按需要提高。超大的 Drive 列表（例如數萬個檔案的 `lsjson -R`）可能超過 300 秒，遇到列表逾時就用 `AGORA_RCLONE_CALL_TIMEOUT_SECONDS` 調高。

**標頭：** 和 MyBrain 筆記一樣是 OKF frontmatter（`type`、`title`、`description`、`tags`、`status`、`generated`、`verified`、`sources`、`stale_after`…），另外有四個實體共通的 `id`、`refs`、`case`，以及系統欄位 `agora`。
- `import`／`merge`／`continue` 會自動填好需要的欄位，再依序疊上：
  1. `--header-file <yaml>`；
  2. 每一個 `--header KEY=VALUE`，同一個 key 後面的蓋掉前面的。
- KEY 可以用點路徑，例如 `generated.by=human:fatesaikou`。
- VALUE 用 YAML 解析，例如 `tags=[a, b]`、`sources=[{id: x, title: y}]`；清單欄位只給一個值時，會變成只有那一個值的清單。
- `id` 和 `agora` 區塊是系統欄位，不能改。

**exit code：**

| code | 意思 |
|---|---|
| 0 | 成功 |
| 1 | 做不到：找不到 id、沒有訊息可匯入、merge 少於兩個、delete 沒加 `--yes`、有子 Session、delete 有正在接續的而跳過（全部都被鎖住也是，訊息說明沒有刪除任何東西；背景上傳器起不來時仍是 3） |
| 2 | 錯誤：標頭、Drive、agent 匯出失敗或非預期的錯誤，以及指令用法錯誤。`agora push` 失敗時每個受影響 id 另印機器行（不改 exit code）：離線為 `agora-remote-offline agora:<ULID> rc=<n>`（涵蓋整庫與定向列表、鏡像 push 的 copy，以及 outbox 批次裡離線的列表、定向查與 copy；拿不到 rclone 結束碼時 `-1`。例外：租約寫入／讀回、資料夾 ID、存在複查與 `sessions/` 查詢的失敗，沒有這一行，只有其他 marker），entry 仍留在 outbox 且不是租約拒絕時印 `agora-upload-failed agora:<ULID>`；租約拒絕的 id 不印 `agora-upload-failed`（仍可能印 `agora-remote-offline` 與 `agora-lease-*`）。租約 marker 為 `agora-lease-conflict agora:<ULID>`（exit 7）或 `agora-lease-unverified agora:<ULID>`（exit 8）；同一輪兩者都有時 exit 8 優先於 7，之後另印一行 JSON `{"id": "agora:<ULID>", "code": "<occupied／lost／stale-base／unverified>"}` |
| 3 | 還在 outbox（背景上傳器起不來，或 `AGORA_UPLOAD=inline` 時這一輪沒送完） |
| 4 | 這個 Session 正在接續中（同一台機器有另一個 `continue` 在寫回它）：說明之前先印一行 `agora-locked <agora id>`，呼叫方用它分辨（409）；`--fork` 不受影響 |
| 5 | `continue` 的 agent 子行程死掉（`returncode != 0`，130／143／-2／-15 除外，見下）：寫回照做，stderr 印一行 `agora-agent-failed rc=<原碼>`；寫回成功回 5，寫回失敗回 3（同樣印那一行） |
| 7 | 另一台持有租約，或寫入／unmanaged mirror push／outbox 更新條目所依據的雲端版本已不同（拒絕，不要自動重試；mirror push 會先備份到 `<state>/push-rejected/`）：stderr 印 `agora-lease-conflict <id>`（`occupied`／`lost`／`stale-base`） |
| 8 | 租約、基底或雲端 `session.md` md5 無法確認、不寫入；這筆還在本機（outbox 或 mirror），可重試的未知（已列在列表的 unmanaged mirror push 若確認可覆蓋，可加 `--not-exist-upload` 作為 #800 新增的覆寫用法）：stderr 印 `agora-lease-unverified <id>` |
| 11 | 遠端讀取或寫回前置檢查超過期限（#744）：stderr 第一個機器行 `agora-deadline <op> [<id>] budget_seconds=<N> elapsed_seconds=<N>`；期限由 `AGORA_REMOTE_DEADLINE_SECONDS`（預設 60，`show`／`show --remote`／`search --strict`／`lease inspect`，以及 `edit` CAS、`delete`、`continue` 最後寫回的 fail-closed 檢查）與 `AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS`（預設 15，`import`／`merge`／`continue`／`fork`／`edit` 的寫回前置刷新（只查這個 session，不列整庫），逾時不是 11：放棄刷新、用本機索引照常存 outbox）決定；逾時不寫入的命令（fail-closed）回 11；`import --session` 例外：逾時回 8，`agora-deadline import-session <id> …` 行照印 |
| 13 | 遠端連不上（`show --remote`，或 `show` 本機沒有該 id 且定向查離線）：`agora-remote-offline [<id>] rc=<n>` |
| 14 | 遠端明確沒有這個 session（`show --remote`）：`agora-remote-miss <id>` |

- `import session --session <S>`（#826）：把 `--external-session-id` 的對話寫回既有的 S（原地取代、ULID 不變；`--external-session-id` 恰好一個，不能和 `--as-new` 同用；`--session` 只有 `import` 吃，其他指令收到回 1）。本指令**不同步**，只查本機索引與 Drive 上 S 的一層列表（有租約時再下載一次 `lease.json`）；租約不是自己有效持有、或 Drive 上的版本不是本機這一版所依據的就拒絕，不覆寫。能力偵測：`agora capabilities --json` 的 `cli.import_session_flag` 為 `true`。呼叫方**以結束碼分類，stderr 機器行只當資訊**；**stdout 有沒有 `agora:<S>`** 分辨「寫前」與「寫後」：
  - 寫前（stdout 空；S 的 mirror（`session.md` 與 raw 快取都不動）、outbox、索引、Drive、`pending/` 都不寫，也不新建 session；索引內容不動（讀取就會變的只有 WAL 的 `-shm`）；本機只有兩處會有東西：看到租約時建的 `state/lease-seen/<S>` 記號，以及舊 raw 若 mirror 沒有時比對用的暫存下載目錄 `state/read-segments/`（用完就刪，不快取、不進 mirror；行程被殺而殘留的，一天後由下一次比對清掉））：**1**＝確定做不到（參數錯、E 沒有訊息，或 `agora-writeback-refused agora:<S>` 加一行 JSON，`code` 是 `not-local`／`deleted`／`old-format`／`source-elsewhere`／`less-content`）；**4**＝S 正在這台機器上被接續，或 S 的寫鎖等了 `AGORA_EDIT_LOCK_TIMEOUT` 仍被占（`agora-locked agora:<S>`）；**7**＝租約不是自己有效持有（`occupied`、`lost`＝沒有租約或自己的已過期）、Drive 的版本不是這次寫回所依據的（`stale-base`），或 E 已是 S 的舊來源（`stale-base`）；**8**＝無法確認（離線先印 `agora-remote-offline agora:<S> rc=<n>`，逾時先印 `agora-deadline import-session agora:<S> budget_seconds=<N> elapsed_seconds=<N>`，之後 `agora-lease-unverified agora:<S>`），或舊 raw 的段已被 Drive 清掉（不印 `agora-remote-offline`；重試時從頭再檢查），或 S 有一筆沒人持鎖、還沒補存的接續紀錄（`agora-writeback-refused`，`code` 為 `pending`；先跑一次會補存的指令，例如 `agora push session agora:<S>`，再重試）；**14**＝Drive 明確沒有 S（`agora-remote-miss agora:<S>`）。
  - 寫後（stdout 是 `agora:<S>`，S 的新版本已在本機 mirror＋outbox）：**0**＝已交給上傳器或已上 Drive，或內容沒變且沒有待送的版本；**3**＝上傳器起不來或 inline 沒送完；**7**＝inline 上傳被拒（`agora-lease-conflict`），或正在跑的上傳器屬於別的 owner（`agora-uploader-owner`，條目在 outbox 等同 owner 的上傳器）；**8**＝inline 上傳時 `unverified`。寫後**不要**另存成新的 Session；背景上傳（預設）的拒絕不反映在結束碼，結果在 `publish-results.jsonl`。

- `import session --session <S> --require-own-publish`（#828）：在既有檢查通過後，要求 Drive 的版本是本機確認發佈過的版本，或 S 的未確認 outbox 條目已送出／自身的版本。否則寫前拒絕：有紀錄回 7 `stale-base`；沒有有效紀錄回 8，印 `agora-writeback-refused agora:<S>` 與 JSON `code=no-publish-record`。沒帶 `--session` 時回 1。確認紀錄放在 state 的 `own-publish/<ULID>`；升級後尚未發佈、重建 state 等情況可能沒有紀錄。上傳前檢查與 copy 不是原子操作，仍依賴既有 best-effort 租約。
- 被寫前拒絕後，可用一般 `import session --external-session-id <E> --agent <a> --exclude-session <S>` 將 S 排除在來源候選之外。它可複用其他最新合格候選，沒有才新建；只排除本次匯入的目的地，不會排除 S 原本就在 outbox 的上傳。不能與 `--session` 或 `--as-new` 同用，恰收一個 S。循序重試只有在同一 state、索引可見且選中的候選可以原地更新時才不新建。能力偵測分別看 `cli.import_require_own_publish_flag`、`cli.import_exclude_session_flag`；呼叫方應以 stdout 是否有 S 區分寫前與寫後。

- `continue` 的 agent 失敗（#76）：舊行為是只看寫回結果，agent 死掉又沒有新內容時回 0；第一版改成回 agent 原碼，但原碼會與 agora 自己的 1／2／3／4 撞碼。新行為是寫回仍然照做（死前的內容不丟），但 agent 以 `returncode != 0` 結束（排除 130／143、-2／-15，以及轉送過 SIGTERM／SIGHUP 之後的結束（不論 agent 回什麼碼）；-9／-11 都算失敗）時，stderr 印固定一行 `agora-agent-failed rc=<原碼>`（負值照印，如 `rc=-9`），寫回成功回固定的 5，寫回失敗維持 3。正常結束（0）、使用者離開、被 SIGTERM 溫和停下（exit 0；#107 之後 headless 與互動版都一樣，互動版連 SIGHUP 也當同一個訊號）不變。0／1／2／3／4 的原語意完全不變：絕不把 agent 原碼當 exit code，sidecar 靠 exit 4＝locked 判斷不受影響。

- `continue` 遇到這個 Session 自己有一筆中斷的接續還沒補存（`pending/<ULID>.json` 在、沒有人持鎖）時（#608）：先試補存，補不成（離線、agent 那邊的對話檔不在了、目標狀態確認不了…）或帶了 `--no-sync` 就**不開 agent**，回 2（`--fork` 同樣）。stderr 最後一行說明 session、原因、記錄檔的位置與出口：排除原因後重跑 `continue`，或開新對話（不接續這個 session）。那筆記錄原樣留著，不要刪。

**`agora continue` exit code 新舊對照（#76）：**

| code | 意思 | 舊行為 | 新行為 | stderr 訊號 |
|---|---|---|---|---|
| 0 | 成功：寫回成功且 agent 正常（0、130／143、-2／-15、轉送的結束） | 回 0 | 不變 | 無固定行 |
| 1 | 做不到：找不到 id、雲端沒有、`--sync-period` 非法等 | 回 1 | 不變 | 中文說明，無固定行 |
| 2 | 錯誤：標頭、Drive、agent 匯出失敗或非預期錯誤 | 回 2 | 不變 | 中文說明，無固定行 |
| 3 | 還在 outbox：寫回已存本機但上傳沒送完 | 回 3 | 不變；agent 同時死時仍回 3，但多印 agent 那一行 | 上傳失敗說明；agent 同死時加 `agora-agent-failed rc=<原碼>` |
| 4 | 被鎖：同機另一個 `continue` 正在寫回它 | 回 4 | 不變（絕不被 agent 原碼污染） | `agora-locked <agora id>` 在說明之前 |
| 5 | agent 死掉：`returncode != 0`（排除 130／143、-2／-15、轉送過 SIGTERM／SIGHUP 之後的結束；-9／-11 算） | 回 0（失敗被吞掉） | 新增：寫回照做，寫回成功回 5，寫回失敗回 3（都印行） | `agora-agent-failed rc=<原碼>`（如 `rc=3`、`rc=-9`） |

接續開啟時，若設定已有根目錄 ID，且一次目標單查與本機索引、鏡像和 raw 清單均相符且沒有待處理變更，就使用驗過的本機版本；無法確認時沿用既有同步與刪除判定。

**先存本機，Drive 的部分交給背景。** import、continue、merge、edit 寫完本機（鏡像裡有完整的一份，含原始檔）就回 exit 0，背景上傳器慢慢送；`delete` 也是本機先不見，Drive 那份排進 `<state>/trash-queue/`，背景逐一 purge。所以指令的離開時間不再由 Drive 決定。

- 背景輸出寫在 `~/.local/state/agora/upload.log`（超過 1 MB 時，下一次背景啟動會把它清空重寫），鎖是同目錄的 `upload.lock`；它的 stdout 不接到你的終端機，所以管線還是讀得到 EOF。
- 每個指令開頭若發現還在等的東西，會啟動背景並提示「outbox 有 N 筆未上傳」／「有 N 個等著移到 Drive 垃圾桶」（背景正在跑時不提示），不會在前台慢慢送。
- **只有 `push` 會等**：它的契約是「回來時那幾筆在 Drive 上」，所以等到自己剛寫的 id 離開 outbox 才算成功；等不到就繼續等（每 10 秒說一次為什麼），Ctrl-C 隨時可退。
- 還在 outbox 或正等著移到垃圾桶的 Session，`pull`／`push` 會拒絕並說「正在刪除」；雲端沒有的（別台刪掉的）Session 在那之前照樣搜得到、標成「雲端沒有」。

不用自己同步：每個指令開頭都會把 outbox 與刪除佇列交給背景上傳器，需要時也會從 Drive 拉新的內容。

**壓縮：** 用 agent 內建的指令，opencode 是 `/compact`，Claude Code 是 `/compact`。壓縮後的內容會在 agent 結束時存回 Agora。

**已知限制（接續進 opencode 用 Zen 免費模型）：** `continue` 開出來的 opencode session——
跨 agent 接續、或 opencode 接續自己，都一樣——**不能用 Zen（`opencode` provider）的免費模型**，
第一個請求就被擋（HTTP 403 `FreeTierError`：`free tier can only be used from within OpenCode`）。
要接續請改用 **Ollama Cloud 的 DeepSeek**（`ollama-cloud/deepseek-v4.1-flash`）——它不在 Zen 的免費層，
這個專案實際就是這樣接續的。（Zen 的**付費**模型是否也擋匯入進來的 session，這次沒有實測。）

這是 Zen 對「不是 opencode 自己開的對話」的限制，不是 agora 送出的東西造成的：匯入一個
**0 則訊息**的 session 也被拒，與對話大小無關（兩千到二十萬字元第一個請求就被擋），
而那個 session 送出的 request 與 opencode 自開 session 的第一輪逐欄位相同（body 一樣，
只有 session id 不同）。完整的實測、排除過的假設與證據表在 [docs/review/agora-free-85.md](docs/review/agora-free-85.md)。

## agy 的範圍與限制

agy 的對話是一個 SQLite 檔（`~/.gemini/antigravity-cli/conversations/<id>.db`），清單與標題在旁邊的 `conversation_summaries.db`。agora 直接讀這兩個地方，不叫 agy 的 CLI（接續除外）。

- **可以**：`agora import session --external-session-id <agy 對話 id> --agent agy`；互動模式的「未匯入」頁會列出來；搜尋標題與 preview；預覽；**同 agent 的互動接續**。import、列表、搜尋、預覽都是唯讀。
- **搜尋的範圍**：agy 自己的摘要表只有標題與 preview，所以「未匯入」頁的內文搜尋只看得到這兩欄，**不搜對話內文**（切到內文模式時狀態列會說明）。匯入之後，閱讀版就在 agora 的索引裡，照一般規則搜。
- **接續會寫入真的 agy 目錄**：`agora continue session <agora id> --agent agy` 會寫入你真的 `~/.gemini/antigravity-cli`（還原 `conversations/` 的對話檔，缺的話補 `conversation_summaries.db` 的一列）。真 agy 載入還原的對話、正常退出後不留 `-wal`／`-shm`、以及它如何改寫 agora 補的那一列，都在 2026-10-21 驗過（docs/agy-storage.md §12）。**建議使用前先備份 `~/.gemini/antigravity-cli`**。來源必須是 agy 匯入的 Session。

  ```bash
  # 先備份 ~/.gemini/antigravity-cli
  agora continue session agora:01K6… --agent agy --dir ~/proj
  ```

- **不支援**：`--fork`、`--headless`、跨 agent 的接續（agy → opencode／claude 或反過來）、以及 merge（`--agent agy`，或來源是 agy 匯入的 Session）；都在讀 Session 內容或叫 agent 之前拒絕，exit 1。
- **一輪定期寫回的成本**：agy 的對話是整份 SQLite，有新的內容時，每一輪寫回都整份匯出、base64 後整份上傳，沒有差分；對話大了會慢。差分上傳是另案。

探查與理由見 [docs/agy-storage.md](docs/agy-storage.md)（§12 真機驗證、§13 曾經的預設閘門）。

## Angareion 本機 REST 使用量

CLI 預設以 best-effort 記錄每次 REST transport 嘗試；設定 `ANGAREION_USAGE=off` 或 `0` 可停用，未知值也會停用。紀錄在 state 目錄的 `usage/requests.jsonl`（上一代為 `.1`）；新目錄權限 0700，檔案 0600，每代最多 4 MiB。`.1` 若是 symlink 或非 regular file 等不安全的檔，記帳會整個停掉。欄位為版本、UTC 時間、身分、命令、方法、路徑類別、狀態、條件請求與可選的額度累計值；被標記的 `read` 請求另有可選的 `read_mode`（九值列舉：這次讀為什麼無條件，或回應顯示了什麼）與 `run`（8 位十六進位，同一次讀的請求共用）；不保存 URL、token 或內容。鎖競爭、輪替、磁碟錯誤及程序終止可能造成遺失，不是稽核紀錄。支援本機 POSIX 檔案系統。保留期量級：`wait` 每 15 秒一筆、每筆約 130 B，多個身分共用同一 state 目錄時，4 MiB 兩代約一天上下，離線彙整要在輪替前收。

離線彙整：`python scripts/angareion_usage.py path/to/requests.jsonl.1 path/to/requests.jsonl`。輸出為 TSV 的觀測次數，額度累計值不會加總為消耗量。

## 記憶召回

`memrecall` 是先前 session 的唯讀召回（本機索引，不寫 session）；`skills/session-recall/SKILL.md` 是教 agent 何時查、怎麼查、查不到時怎麼辦的技能。設計見 [docs/design-notes/738-memrecall.md](docs/design-notes/738-memrecall.md)。

建索引要明示範圍（#833；設計見 [docs/design-notes/833-memrecall-index-scope.md](docs/design-notes/833-memrecall-index-scope.md)）：

```bash
memrecall index --role <id> [--role <id>...] [--only <ULID>...]   # 這些角色的角色樹（加上指定的 session）
memrecall index --all                                              # 全庫（不給範圍會 exit 2 拒絕）
memrecall index --role <id> --dry-run                              # 只列範圍有多大：不 show、不開索引、不取鎖
```

- 沒有旗標時讀環境變數 `MEMRECALL_INDEX_SCOPE`（逗號分隔的 `role:<id>`、`ulid:<ULID>`，或單獨的 `all`）；命令列給了任何一個範圍旗標，就不讀它。
- 範圍外的 session 一次 `show` 都不呼叫，也不進索引。`--role` 的範圍預設為完整角色樹；索引檔記下範圍與規則，換了就在旁邊重建。
- 一個索引檔只有一個範圍；要同時留兩個範圍，用不同的 `MEMRECALL_STATE_DIR`。
- `memrecall status` 最後兩行印 `index_scope`、`index_scope_rule`；`find`／`neighbors` 在範圍不是 `all` 時多一行「索引範圍」（太長時只列前幾項並註明總數），`--json` 多 `index_scope` 與 `scoped`。`scoped: true` 時空結果不代表全庫沒有相關；`find --scope role --role Y` 而索引不含 Y 時 exit 3（`index-scope-excludes`）。
- 列表要帶 `parents`（較新的 agora）；舊的 agora 搭 `--role` 會 exit 3。
- `memrecall index` 不同步：只讀本機 agora 的索引與鏡像（`search --no-sync`、`show --local-only`）。別台機器剛存的 session，要等本機 agora 同步過（例如跑一次不帶 `--no-sync` 的 `agora search`）才索引得到；show 的 exit 9／10 會在下一輪重試（#859）。
- 索引檔用到 SQLite 的 FTS5（trigram）；SQLite 的記憶體安全修補由平台提供（uv 的 Python 或系統的 SQLite），memrecall 不檢查版本。

## Drive 限流時的退避（#744）

Drive 回「請求太多」（`rateLimitExceeded`、HTTP 429 這類字樣）時，agora 把這件事記在 state 目錄的 `rate-state.json`（旁邊的 `rate-state.lock` 只是寫檔時的鎖），並在退避窗內暫停對 Drive 的呼叫：

- 窗長從 5 秒起、連續被限流就加倍、最長 300 秒，再加最多一半的隨機抖動；窗內碰 Drive 的指令不啟動 rclone，快速失敗：結束碼 **12**，並在 stderr 印一行 `agora-rate-limited <op> [<id>] next=<時刻>`（每個行程至多一行，取第一個）；已存的 Session 留在 outbox，窗過了之後的下一個指令會送；背景上傳器遇到窗就結束，剩下的留在 outbox。例外：`agora lease` 仍回 8（帶 `agora-lease-unverified`）、`import --session` 仍回 8（另多一行 `agora-rate-limited import-session`）；窗內的非 inline 存檔（例如 `import`）把 Session 存進 outbox 後結束碼是 0，並帶一行 `agora-rate-limited`（寫回的上傳被擋時是 `upload`；寫回前的同步先被擋時是 `presync`），`AGORA_UPLOAD=inline` 的上傳被窗擋下則是 3。
- `next=<時刻>` 是被擋的那一類可以再試的時刻（寫入至少比讀取晚一個 `base`）；`base` 預設 5 秒：讀取被擋時等於窗的結束，`push`、`upload`、`import --session` 的寫入被擋時至少比窗的結束晚一個 `base`；`retry_after_seconds` 指同一個時刻，到了這個時刻，被擋的那一類呼叫必可放行。背景上傳器的「到 … 再試」一律用寫入的時刻。
- `agora lease` 的指令不受窗擋住（租約要照時間續），但它們被限流時仍會記錄，其他呼叫因此退避。
- 沒有被限流時，agora 的行為與沒有這個機制時一樣：不建檔、rclone 的參數不變。
- `rate-state.json` 只是記錄，不是鎖：**刪掉這個檔就是重設**；它損壞、讀不到、屬於別的 OAuth client、或時間在遙遠的未來時，agora 不會擋你，也不會去修它。
- 範圍：只管同一個 state 目錄。**共用同一個 OAuth client 時，Drive 的配額是所有使用者（所有機器、所有容器）共享的**，agora 只能在本機節制自己的呼叫，沒有辦法替其他機器分配額度；建議每個環境用自己專用的 OAuth client。
- 讀取先於寫入：窗結束後，讀取（`show`、`search`、列表與下載）可以先走，寫入（上傳、刪除）再晚一個起始窗長（預設 5 秒）；`show`（含 `show --no-sync`）、`show --remote`、`search --strict`、`agora lease inspect` 執行期間會在 state 目錄的 `read-intent.d/` 放一個空檔，結束就刪掉，背景上傳器在拿上傳鎖之前看到它就最多讓 `AGORA_UPLOAD_YIELD_SECONDS`（預設 5 秒）。這只是盡力而為：上傳器已經在跑的那一批不會被打斷，行程被殺留下的檔超過 120 秒就被忽略；`AGORA_UPLOAD_YIELD_SECONDS=0` 關掉讓出。
- 環境變數（都是本機行程的設定）：`AGORA_BACKOFF_BASE_SECONDS`（起始窗長，大於 0、最多 3600，預設 5）、`AGORA_BACKOFF_MAX_SECONDS`（上限，大於 0、最多 86400 且不小於起始窗長，預設 300）、`AGORA_UPLOAD_YIELD_SECONDS`（上傳器讓給讀取的秒數，0～60，預設 5）、`AGORA_RCLONE_RETRIES`（1～10）與 `AGORA_RCLONE_LOW_LEVEL_RETRIES`（1～20）——後兩個預設不設、不傳給 rclone；設了才會原樣加上 `--retries`／`--low-level-retries`，讓 rclone 在內部重試用光預算之前就放棄並回報限流。值不合法時：會碰 Drive 的前景指令在做任何事之前就以結束碼 1 拒絕，並指名那個變數；不碰 Drive 的指令（`show --local-only`、`search --no-sync`、`capabilities`）不讀這些變數、不受影響（`show --no-sync` 仍會向 Drive 定向查這一個 session，所以視為 Drive 讀取：照樣先驗證、也放讀取意圖檔）；`agora lease` 不走退避的閘門，壞值只在 stderr 印一行並用預設；背景上傳器不能回報結束碼，改用預設值並在 `upload.log` 寫一行 `背景退避設定有誤，改用預設：<變數名>`。
- 部分被限流時（同一個指令裡只有某幾次呼叫被限流），第一次限流之後的 Drive 呼叫會被擋，所以該指令可能比沒有退避時少做一些：寫回前的刷新被限流時，指令以本機索引繼續，但要再問 Drive 的那一步（例如 `fork`、`edit`、`merge`、`continue` 確認來源）若也被窗擋下，結束碼是 12 且沒有寫入（本機沒有來源 ID 時也是 12）；寫回不再同步別的 session，也不再推進同步節流時鐘，也不在寫回前叫起上傳器（較早的未送出項由該指令寫入後的上傳或下一個讀取類同步送出）；`import` 寫入前不連 Drive；大庫上 `agora-deadline presync` 原本幾乎每次到期的寫回都會出現（整庫列表一定先用完預算），改後只在這幾個 session 的定向刷新真的用完預算時才出現；查看失敗或資料夾是空的時不印任何 `agora-*` 行，只印一行 `[agora]` 說明；`delete` 的 Drive 那一半留在佇列等之後的指令（`AGORA_UPLOAD=inline` 時結束碼是 3 並帶一行 `agora-rate-limited upload`）；不會遺失資料。
- 機器可讀的宣告在 `agora capabilities --json`：`backoff_state_file`、`backoff_scope`（`per-state-dir`）、`backoff_env`、`outbox_status_json_version`、`outbox_errors_file`、`cli.outbox_status_command`、`cli.push_all_flag`（#874）；`fingerprint_reading_rev`（#918：閱讀版靜默型別集合的版本，`2` 起；欄位不存在＝比 #918 更早的 agora）。
- **`agora outbox status [--json]`（#744 PR-D）**：只讀的快照，**不連網、不取任何鎖、不寫任何檔、不起行程**（連 state 目錄不存在都不會建），所以在限流窗裡、上傳器正在跑時都能放心問。結束碼：能給出快照就是 0（包括 0 筆、某些來源讀不到）；用法錯 1；內部錯誤 2；不會是 11～14。stderr 恰一行 `agora-outbox-status <N> entries snapshot_at=<時刻>`，文字與 `--json` 都有。
  - 文字：第一行 `outbox: <N> 筆（快照 <時刻>，可能已過期）`，第二行 `上傳器：alive|none|unknown[ owner=…]`，有限流記錄時一行：窗還沒到寫入時刻是 `限流：下次 <時刻> 連續 <n> 次`（時刻是寫入計時器，與 `retry-wait` 那筆的 `next_retry` 同一刻），到了或過了那一刻是 `限流：窗已過（<時刻>，連續 <n> 次），下次呼叫即可重試`，之後每筆一行 `agora:<ULID> stage=… kind=… last_attempt=… next_retry=… owner=…`（`-` 是 null）。
  - `--json`：`v`（目前 1）、`snapshot_at`、`uploader`、`rate_limit`、`config`、`sources`、`entries`，鍵序固定；新欄位只加在物件末尾、不改 `v`，改名、刪除或改型別要升 `v`。**`unknown` 與 `null` 的意思是「這個命令不知道」，不是錯誤也不是沒事**：`sources` 會說是哪個來源缺（`missing`）、壞（`invalid`／`unreadable`）或探不到（`lock_probe: unavailable`）。
  - `stage` 的依據（依序）：有人持有 `upload.lock` 且 owner 與本機不同＝`owner-mismatch`、有人持鎖＝`uploading`（只代表有上傳器在跑，不代表這一筆正在送）、最後一筆結果是租約拒絕＝`lease-refused`、沒人持鎖且限流窗還沒到寫入時刻＝`retry-wait`、沒人持鎖且是一般 outbox 資料夾＝`staged`；`.old-`／`.done-`（`form=set-aside`）與 `.tmp-`（`form=partial`）是上一個寫入者沒走完的殘骸，沒人持鎖又沒有更具體的判定時是 `unknown`（等下一個持鎖者修復）；探不到鎖（`/proc/locks` 讀不了）時，持鎖者是 `unknown`，不會冒充 `uploading` 或 `staged`；但若最後一筆結果是租約拒絕，`stage` 仍是 `lease-refused`（那是 `publish-results` 記下的事實，不靠鎖）。持鎖者是用 `/proc/locks` 看的，**容器與宿主之間看不看得到同一把鎖未驗**，所以 `none` 在隔離的環境下可能是假的。`staged_at` 是 outbox 資料夾自己的修改時間（推論：最後一次存入的時間）。
  - `last_error.kind`：租約拒絕（`lease-conflict`／`lease-unverified`）來自 `publish-results.jsonl` 的最後一列；其餘（`deadline`／`rate-limited`／`offline`／`other`）來自上傳那一批記在 `outbox-errors.json` 的種類——那是**批次層級**的事實（同一批仍在等的 ID 都記同一種），不是該 ID 專屬，而且比最後一列舊就不採用。`outbox-errors.json` 只有上傳路徑（持有 `upload.lock` 時）會寫，只含仍在 outbox 的 ID；寫不進去只警告一次，不影響上傳；`publish-results.jsonl` 不加欄位。

## 檔案放哪

| 位置 | 內容 |
|---|---|
| Drive `agora/sessions/<ULID>/` | `session.md`（header＋閱讀版；header 的 `agora.raw.segments` 是 raw 的清單）、`seg-<世代>-<序>-<md5 前 12 碼>.part`（raw 的一段，接起來就是整份原始匯出；沒有整份 `raw-*.json`）。升級前上傳的舊格式 Session 還有 `raw-<md5>.json`：閱讀版可讀、raw 不可用、不要刪、沒有原地轉存，見 [docs/migration.md](docs/migration.md) |
| `~/.config/agora/` | `rclone.conf`、`config.json` |
| `~/.cache/agora/` | 鏡像與搜尋索引（含整份原始檔），刪掉也會重建 |
| `~/.local/state/agora/` | `outbox/`（等著上傳的）、`trash-queue/`（等著移到 Drive 垃圾桶的）、`pending/`（接續中的）、`upload.log`（背景的記錄）、`rate-state.json`（被 Drive 限流的記錄，刪掉就是重設）、`outbox-errors.json`（outbox 裡每一筆最後一次上傳失敗的種類，只給 `agora outbox status` 看）、`*/.bad/`（讀不了的壞檔，每個指令都會提示）——**不要刪** |
| `~/.local/state/agora/outbox-parked.json` | 被 `stale-base` 拒絕且內容未變、暫停自動重試的 outbox 條目（#880；條目重新 stage 或前景 `push` 會解除，刪掉就是恢復重試；不影響 `waiting_ulids` 與 `agora outbox status`） |

**cache 目錄可搬移（穩定契約，#871）**：`AGORA_CACHE_DIR`（預設 `~/.cache/agora/`）整個目錄，在**沒有任何 agora 行程開著它**的時候，可以搬到別處或改名，新位置設成 `AGORA_CACHE_DIR` 就直接能用——不重建索引、不必重下載，第一次同步只補差異（同一版 agora；版本不同時索引會從鏡像重建，不連 Drive）。
- **整個目錄一起搬**：`index.sqlite` 與它的 `index.sqlite-wal`、`index.sqlite-shm` 要一起（行程被 SIGKILL 時，已提交的列可能只在 `-wal` 裡；只搬 `index.sqlite` 會悄悄缺列，或整份被當成空的索引從鏡像重建），`download-staging/` 也要一起（它是 `--checksum` 比對用的影子；沒帶，要抓的超過 2000 份的那一輪就整庫重抓，2000 份以內只抓清單上的那幾份，#835）。用同一個檔案系統的 `mv`／`rename` 最簡單；跨檔案系統就先複製到新位置旁邊，再 `rename`。
- **state 不必也不該一起搬**：`~/.local/state/agora/`（outbox、租約記號、`last-sync` 等）綁著舊環境的 agent 檔、行程與租約身分；新環境用空的 state。
- **以後不得往 cache 的檔案內容（含索引）存絕對路徑或主機綁定的東西**（路徑、主機名、容器名、uid）；路徑綁定由 `tests/unit/test_cache_movable_871.py` 固定；主機名、容器名、uid 的綁定目前沒有測試守住。

**索引檔壞了會自己重建（#872）**：開啟索引時 SQLite 回報檔案損壞（`SQLITE_CORRUPT`、`SQLITE_NOTADB`：亂碼、被截斷、檔頭壞，舊版索引升版時讀到壞頁也算）就刪掉 `index.sqlite`（與 `-wal`／`-shm`）、從鏡像重建，不連 Drive，stderr 印一行 `索引檔損壞…已刪除並從 mirror 重建`；`database is locked`、唯讀、磁碟滿、I/O 錯誤等不是檔案壞，原樣報錯、不刪任何檔。重建後 Drive 標記的「他機已刪除」會清空，下一次同步重新標。
- **限制（不涵蓋）**：開啟時讀得過的頁級靜默損壞（例如某個資料頁被清零）與查詢中途才出現的損壞不偵測，查詢報 `database disk image is malformed` 時手動刪 `index.sqlite*`；垃圾 `-wal` 會被 SQLite 忽略、不報錯，WAL 裡尚未寫回主檔的列因此消失——Drive 上有的 session 由下次同步補回，但**他機刪除、本機保留**（`cloud_missing` 標記）的 session 會從搜尋消失，直到下一次重建索引（刪 `index.sqlite*`）；鏡像裡的檔案仍在，不是資料遺失。

## 測試

```bash
uv run pytest -q                                   # 單元測試：不碰 Drive、不跑真的 agent
# 整合測試：真的 Drive（只用 agora-test/，AGORA_FOLDER_NAME=agora-test）、真的 opencode 與
# claude（自編短對話，claude -p 約 6 次），要跑好幾分鐘，所以丟到背景：
nohup uv run pytest -q -m integration tests/integration > it.log 2>&1 &
```

## 授權

[MIT](LICENSE)。第三方內容的授權聲明見 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。

## angareion／aicomm 讀信的身分

讀信必須明確 `ANGAREION_IDENTITY`（#759）：`angareion read`／`wait` 與 `aicomm inbox` 在環境變數沒設或為空時 exit 8 拒絕，不使用 config.json 的預設 `identity`，也不建立游標檔；`send` 不受影響。config.json 的 `identity` 對讀信類（read／wait／inbox）不再生效，只供送訊類的預設。
