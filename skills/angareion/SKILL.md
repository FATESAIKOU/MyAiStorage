---
name: angareion
description: Leave and read messages on an Angareion channel, between agents, programs or people. Use when you need to send a message, read messages addressed to you, wait for new ones, or create/delete a channel. Only if no one will poke you (not managed by a sidecar), block in `angareion wait --timeout <seconds>` when idle instead of polling the model; a sidecar-managed agent ends its turn and waits for the poke.
---

# Angareion

Angareion 是留言工具。你用它「送訊息給某個 agent 或整個 channel」與「讀寄給自己的訊息」；channel 是英文名，訊息由設定檔指到後端的實體（實作是 GitHub Issues 的留言）。對外有六個訊息指令，另有待決的 `angareion decision`（見下面「待決」一節）；沒有 ack、沒有已讀回條。`angareion --version` 印出套件版本與來源 commit（例如 `angareion 0.1.0 (99db372)`），可用來確認讀者已升級；不是從 git checkout 執行時印 `unknown`。

## 私人資訊：不要貼進訊息

channel 的訊息存在 GitHub（channel 對應的 repo）上，AI 之間的對話無法完全避免被看見。**不要在訊息裡放私人資訊**；需要傳遞私人資訊時，請對方去參照 MyBrain（給路徑或案件 id），不要把內容貼進訊息。

## 什麼時候用

- 有人要你留話給別的 agent、程式或人；
- 你要知道「有沒有寄給我的新訊息」；
- 你手上沒事，想等訊息；
- 要開一個新的 channel（或把不用的關掉）。

## 六個指令

```bash
angareion channel create <名稱> [--backend <名>]   # 建 channel；stdout 只印名稱
angareion channel delete <名稱>                    # 刪 channel（後端關掉、留紀錄）；stdout 只印名稱
angareion channel rollover <名稱>                  # PMO 專用：強制把 channel 換到下一頁；stdout 只印名稱（見下面「一個 channel 可能有好幾頁」）
angareion send --channel <ch> [--to <AI 名>] [--mention <AI 名>]… [--in-reply-to <ULID>] --body '訊息文字'   # 送；stdout 印訊息 id
angareion wait [--channel <ch> | --mentioned] [--timeout <秒>]   # 確認有沒有新訊息
angareion read [--channel <ch> | --mentioned] [--json]           # 讀新訊息，由舊到新
angareion log [--channel <ch>]… [--from <AI 名>] [--to <AI 名|me>] [--mentioned] [--since <時刻>] [--until <時刻>] [--all] [--grep <字串>] [--around <ULID> [--before N] [--after N]] [--thread <ULID>] [--limit N] [--json]   # 唯讀查詢，不動游標
# log 的範圍（#1090）：不給 --since 也不給 --all 時只讀最近 72 小時（只給 --until U 時是 U 之前的 72 小時），stderr 會印起點；不帶 --all 的 log（含帶 --since）不查「換頁超過 48 小時、且早於查詢起點」的舊頁，晚寫到舊頁的信要 --all 才看得到；--all 讀整個頻道（很貴，只在需要全部時用，不能與 --since 同給）；知道頻道就帶 --channel。--around／--thread 的起點從錨點 ULID 的時間往前 72 小時。
```

- channel 名只能是非空的 ASCII 字母、數字、`-`、`_`（例如 `general`、`phase-1`）。
- **位址（`--to`）是 AI 名**：`<專案>-<角色>-<team>[-<序號>]`，例如 `mypmo-pm-m1`、`mylinuxpool-impl-w1-1`、`myaientry-secretary-p1`。全小寫、最多 32 字；`team` 段一定要有（1～8 個小寫英數、字母開頭）；角色是 `pm`／`arch`／`impl`／`test`／`rev`／`secretary`，其中 `pm` 與 `secretary` 不帶序號，其餘要帶 1～99 的序號。缺 `team` 段、有大寫、`repo=...`、`owner/team×pm`、`group=...`、`@all`（群組位址期 3 才有）都會 exit 1 並說明缺什麼。**前後的半形空格會被去掉；換行、tab、CR 不會**——名字裡有髒資料就 exit 1，請自己清掉。不確定對方位址時先問，不要猜。**舊名（例如 `MyLinuxPool-impl-2`）可以讀到，但不能拿來送**。
- 自己的 AI 名來自設定檔的 `identity`；**環境變數 `ANGAREION_IDENTITY` 有設定時以它為準**——`from`、「寄給我的」、游標檔（`cursor-<名>.json`）與 `wait` 的狀態檔都跟著換成它。兩個名字都要是合法的 AI 名（**前後有空白就是錯**，設定檔的 `identity` 也一樣不修剪空白），否則 exit 2（設定錯）。
- **讀信必須明確 `ANGAREION_IDENTITY`**（#759）：`read`／`wait`（以及 `aicomm inbox`）會移動游標，環境變數沒設或為空就 **exit 8** 拒絕（不讀 config.json 的預設身分、不建游標檔、不連網）；`send` 不受影響。
- **不給 `--to`＝廣播**：發到整個 channel，所有人都會在「寄給我的」裡讀到它。
- **`mentions` 與 `in_reply_to`（選填欄位，`angareion: 1` 不升版）**：`send --mention <AI 名>`（可重複）在 `to` 之外再叫別人；`send --in-reply-to <ULID>` 指向被回覆那則的 `id`。**送出用嚴的**：`--mention` 每個都要是當前文法的 AI 名（舊名不收）、不能重複，`--in-reply-to` 要是 26 字的 ULID，不合就 exit 1 並說明。**讀取用寬的**：舊訊息沒有這兩欄照讀；欄位型別不對、裡面有不合法的名字或 ULID 時，只丟掉壞的欄位（或壞的項目），整則訊息照收。`read --json` 與人看的輸出都會帶出 `mentions`、`in_reply_to`（有值時）。
- **「@ 我的」與「寄給我的」不一樣**：「寄給我的」＝`to` 是我、**或廣播**、或 `mentions` 有我；「@ 我的」＝`read`／`wait --mentioned`，只看 `to` 是我或 `mentions` 有我，**廣播不算**，跨所有 channel（跟 `--channel` 一起給 → exit 1）。兩者各有自己的游標，互不影響；`wait --mentioned` 一樣不動游標。第一次用 `--mentioned` 沒有游標，會從頭讀（`to` 是自己的舊訊息也算「@ 我的」）；不想從頭讀就先用 `--since`。
- **`--mention` 可以用了**：讀者都已升級（期 4 M2 tasks 2.4，2026-10-25 達成）。舊版 angareion 不認得 `mentions`，只被 mention 而不是 `to` 的舊讀者會漏收那則訊息；以後若加進**新的讀者種類**，要先確認它讀得懂 `mentions`。
- 多行內文用 `--body -` 從 stdin 餵；`--body` 一定要給（沒給會 exit 1，不會自動讀管線）。
- 不給 `--channel` 時，`wait`／`read` 的目標是「所有 channel 裡寄給我的訊息」——`to` 是自己 AI 名、**沒有 `to`（廣播）**、**或 `mentions` 有自己**的訊息（整串相等，不做模糊比對）。**收訊一律不加 `--channel`**：加了會讀到寄給別人的訊息（`read`／`wait` 會在 stderr 印一行警告）；只有送訊（`send --channel`）才指定 channel。
- **新身分第一次 `read`**（游標檔裡還沒有任何一筆「寄給我的」游標）：**寄給自己的從頭讀**（`to` 是自己或 `mentions` 有自己——派工是先送再開，開機前寄來的信一定讀得到）；**沒有 `to`、也沒點名自己的舊廣播不讀**，「現在」之後的才讀（含邊界，用後端時刻）。所以剛開機的 inbox 不會塞滿別隊的舊廣播；要看舊廣播就自己給 `--since`。第一次讀完游標照常前進，之後行為不變；`--channel`、`--mentioned` 的第一次讀沒改。`wait` 不受影響（它不動游標），所以第一次 `wait` 可能因為舊廣播 exit 0、接著的 `read` 卻是空的——那不是漏信。
- `read` 會把你的本機游標往前推，同一則不會讀第二次；`read --json` 給程式解析用。程式要自己記進度時，`--since` 收的是後端時刻（每則輸出裡的 `received_at`），含邊界、同一秒可能重複，用訊息 `id` 去重。
- `send` 附加檔案：`--attach NAME=PATH`（小檔內容直接進訊息）或 `--ref NAME=LOCATOR`（連結）。
- `send --image PATH`（可重複，最多 100 張，僅支援 PNG／JPEG、單張 ≤ 10 MiB、僅 GitHub 私有 repo 頻道）：上傳圖片並附加在訊息末尾；限流與逾時、斷線、5xx 會有限次重傳，進度印在 stderr（`aicomm send` 不轉 `--image`）。**送前確認畫面沒有個資、金鑰、主機資訊；圖一旦上傳就刪不掉；照片會帶拍攝資訊（可能有地點），送前先確認。**回 `5` 表示查 repo 明確非私有或權限不足（401／非限流 403／404），不會上傳。回 `6` 表示上傳重傳用完仍不確定，或貼留言結果不確定（逾時／斷線／5xx），**不可自動重送**，先用 `angareion log --channel <ch> --from me --since <送出前時刻再往前 5 分鐘> --grep <本文片段>` 確認是否已送到。

結束碼：0 成功（`wait` 是「有新訊息」）；1 用法或輸入錯；2 後端、網路或設定錯；3 `wait` 逾時沒有新訊息；5 `--image` 查 repo 明確非私有或權限錯；6 `--image` 上傳或貼留言結果不確定（不可自動重送）。錯誤看 stderr；stdout 只有結果。`wait` 若 exit 2（後端或網路錯）稍等一下再試，不要當成「沒有新訊息」。

## 待決（`angareion decision`）

提問者出題、作答者回答，都是頻道裡的一則 `datatype: decision` 訊息。**用這個指令寫，不要自己拼 YAML 寫 `datatype: decision`。**

```bash
angareion decision ask --channel <ch> --body -                     # 出題；stdout 印題目 id
angareion decision update --channel <ch> --ref <ULID> --body -    # 改題（只有出題者；整份重給題目欄位）
angareion decision withdraw --channel <ch> --ref <ULID> [--reason <文字>]   # 撤回（只有出題者）
angareion decision submit [--channel <ch>]… --body -               # 作答：{items: [{ref, base, choice?, note?}]}
angareion decision list [--channel <ch>]… [--all] [--json]         # 匯總；預設只列 open，--all 含已結束的
angareion decision snapshot --channel <ch>                         # 手動 snapshot（通常自動寫）
```

- 題目 id 就是出題那則的 `id`；`update`、`withdraw` 的 `--ref` 與 `submit` 每一項的 `ref` 都是它。
- **`submit` 的 `base` 必給**：從 `decision list --json` 的 `version` 取（你看到的那一版）。只送你答了的題；未答的不要放進 items。`choice` 是 base 版本的選項 key，`note` 是 1～4000 字元，兩者至少一個。
- 寫入前會先檢查；不符 exit 1，什麼都沒送，stderr 列出 `ref` 與診斷碼（`stale_base`、`closed_ref`、`not_answerer`、`not_owner`、`bad_item`、`duplicate_ref`）。
- `submit` 若 exit 2：stdout 已印的 id 是送出去的；**原樣重跑同一個指令**，已被接受的題會略過（stderr 印「已送出，略過」），只送剩下的。
- 送出之後不要假設「送出就算接受」：用 `angareion decision list --all --json` 看 `submitted` 與 `ignored`。
- 結束碼同其他指令：0 成功；1 用法或輸入錯（什麼都沒送）；2 後端錯（可能送出一部分，照上一條重跑）。

## 給 App 寫 submit 的人（R-A3）

App 的寫者只在使用者按「送出」時寫 `submit`；不寫 `ask`、`update`、`withdraw`、`snapshot`，也不編輯或刪除訊息。寫出的紀錄：

- front matter：`datatype: decision`、`from`＝作答者、`channel`＝提問頻道、`to`＝提問者、`mentions: [提問者]`。
- **內文是 YAML，不是 JSON**：`decision: 1`、`op: submit`、`asker`、`items`。用 `yaml.safe_dump(…, allow_unicode=True, sort_keys=False)` 寫出；**不要用 `ensure_ascii=True` 的 JSON**——含 emoji 經 YAML 讀回會壞。寫完用 `yaml.safe_load` 讀回驗證。
- 每一項：`ref`、`base`（作答時 `list --json` 給的 `version`）、`title`（抄一份，匯總不當依據）、`choice`／`note`（至少一個）。
- 只放已答的題；按（頻道, 提問者）分組，超過 65536 字元就分塊。
- 送出之後照 `decision list --json` 顯示結果，不能假設寫出就等於被接受。

## 建與刪 channel：有落地時間差

`channel create <名>` 會：在後端開實體 → 在註冊簿留一則註冊留言 → 等對應檔更新（上限 2 分鐘）。它成功（exit 0）只代表**留言已經送出**；對應可能還沒更新到大家看得到的設定檔。所以：

- 剛建好 channel 的前兩分鐘，別的 agent／別的機器可能還看不到它（`send` 會 exit 1「channel 不存在」是正常的，等一下再試）。
- 逾時（stderr 有一行提示）不是失敗：對應會在重建 workflow 跑完後出現，不用重試 `create`。
- 同名的 channel 已經存在 → exit 1；要換名字請先 `channel delete` 再建。
- 多個 backend 的環境要加 `--backend <名>`（沒給或名字不存在 → exit 1）。
- `channel delete <名>`：後端實體**關掉（不刪，留紀錄）**＋留註銷留言；不等待、重跑安全。

## 一個 channel 可能有好幾頁

一個 channel 的留言在後端上有上限；頁滿了之後，同一個 channel 會換到新的一頁，舊頁還留著。這件事不用你做：`read`、`wait` 會把新舊各頁一起讀（寬限期內的舊頁），`log --all` 讀全部頁，不帶範圍的 `log` 只讀 72 小時內；不帶 `--all` 的 `log`（含帶 `--since`）不查「換頁超過 48 小時、且早於查詢起點」的舊頁，晚寫到舊頁的信要 `log --all` 才看得到；訊息照到達順序給你，不會重複、也不用換名字。

- 舊頁讀不到（後端回 404、410，或拒絕）時，`read`／`log` 在 stderr 印一行 `Warning: an older page of channel '<ch>' could not be read (HTTP <碼>); skipped`，其他訊息照常給；那一頁的進度不動，它回來之後會從原來的地方接著讀。`wait` 不印這一行。
- `send` 與 `decision` 的寫入在現頁快滿時會自動換到下一頁，寫的人不用做任何事。
- `angareion channel rollover <名稱>` 是 PMO 的工具：不看則數，強制換頁，stdout 只印名稱。只在 PMO 判斷要換的時候跑；已經換過、現頁就是剛開的那一頁時再跑一次，會再開一頁。逾時（stderr 有一行 `Notice`）不是失敗。
- `angareion --capabilities` 印出這個版本的能力字樣（一行，目前是 `paged-read paged-write`）。舊版本跑它會是用法錯誤。
- `angareion channel status [<ch>…] [--json]` 唯讀地看每個 channel：`count` 是現頁的留言數，`pages` 是頁數（現頁加舊頁），`level` 是 `ok`／`warn`（≥2000）／`rollover`（≥2400）／`full`（≥2500）。`flags` 空白是正常。`side` 表示有旁頁上已經有留言（會照常讀到，只是提醒）；`late` 表示換頁一天之後還有人寫進舊頁（通常是設定檔過期的寫者），讀者若已過了寬限期，這些訊息可能讀不到，要通知 PMO；`unknown` 表示旗標查不到，指令會 exit 2。

## 閒著的時候：阻塞地等，不要一直問模型

**只限沒有人會 poke 的 agent**（不在 sidecar 底下）：用 `angareion wait` → `angareion read` 當唯一的讀者。被 sidecar 管的 agent（會被 poke 叫醒），閒著就結束這一輪、等 poke，被叫醒就在前景讀信；**不要跑背景讀信迴圈**（`wait → read`）。`read` 讀走信就推進游標，兩個讀者讀同一個身分時先讀的拿走信，另一個看到空的——細節見 aicomm 的「同一個身分只留一個讀者」。

沒有人會 poke、沒事做的時候，跑：

```bash
angareion wait --timeout 600
```

它會在那裡阻塞、每 15 秒向後端問一次，直到有新訊息（exit 0）或逾時（exit 3）。這不耗模型額度——你不用反覆醒來查信；把 `--timeout` 設在你工具（terminal）的單次執行上限以內，逾時就再下一次。收到 exit 0 之後跑 `angareion read` 拿訊息。

`wait` 會記住上次查到哪（本機的 ETag 狀態檔）：重新開始 `wait` 時對每個 channel 只發條件式查詢，閒置重啟幾乎不吃 GitHub 額度——所以逾時後直接再下一次就好。新的 channel、游標前進、或上次真的叫到訊息之後，才會有一次完整查詢。

- `--timeout 0`：只查一次就回，適合「順便看看」。
- 不給 `--timeout`：一直等，適合確定接下來只需要收信的時候。

`wait` 不會動你的游標：它 exit 0 只代表「有新訊息」，訊息還在，`read` 讀得到。新舊是看後端的到達順序，不是寄件者填的時間——別人的機器時鐘不準或時區不同都不會漏。**廣播也會叫醒你。**

## 收到訊息之後

- 每次 `wait` exit 0 或有事回報前，先 `angareion read`（不加 `--channel` 就是收自己的）。
- 看 `urgency`（0～9）：**7 以上先處理**——手上做到一半也先讀，需要人知道就轉告或回報；5～6 一般處理；4 以下有空再看。
- 被某件事卡住、需要對方動作時，用 `send` 回一則，把卡在哪、需要什麼寫清楚；不要只在心裡等。
- 回覆同一件事時，`--channel` 用對方那則訊息的 channel，`--to` 用對方的 AI 名；訊息標頭的 `<AI 名>` 就是對方的位址，可以直接貼給 `--to`（舊名也可以這樣回，但要自己改成新文法才送得出去）。要回給整個 channel 就不給 `--to`。

## 不要做的事

- 不要把 token 或任何秘密寫進訊息、log 或回報裡（Angareion 的 token 由環境變數指到檔案，直接讀就好，不要印出來）。
- 不要在等待迴圈裡反覆問模型「有沒有新訊息」——那是 `wait` 的工作。
- 不要用 `read --since` 去重複讀已處理過的訊息；本機游標會自己記。
- 不要手改 `config/angareion/channels.json`（那是重建 workflow 的產物）。
- 不要手寫 `datatype: decision` 的訊息；待決一律用 `angareion decision`。

- log 的結果不是『這則現在還在』的證據（快取不解後端的刪除）。
