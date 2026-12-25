# #787：push 的兩條常用路徑也改走定向列表（outbox／staged 上傳、背景上傳的確認列表）

狀態：設計提案 **v7**，待（非作者）審查。架構師只讀程式碼、只跑假 rclone（本輪在副本重跑，§8.1）；未連線、未量測真 Drive，未改任何實作碼。
本檔回答 PMO 的四個問題（①兩條常用路徑能不能走定向列表、②不違反 #799 的條件、③等鎖／背景上傳持鎖、
④「追加 2 行重寫整份」是否在本單範圍）。

**行號基準（v6）**：`src/`、`tests/` 與 `docs/` 的行號一律以 **`d817-pr2`＝`df2d89ff`** 為準
（PR-1 `9549784c` 與 PR-2 `a0453903` 已落地，PR-3 尚未實作）。文中標成 **`main`** 的段落是 PR-1／PR-2 之前的形狀，
行號以本機 `main`（`fcc1d2db`）為準；`origin/main` 是 `9549784c`（PR-1 已合），只在引用它自己的確認段措辭時標明。
「現況」沒有標樹時，指 `d817-pr2`。

**v2 修訂（2026-12-15，回應 w4 的真 Drive 探針）**

w4 的唯讀探針證明 `rclone lsjson gdrive:sessions/<ULID> --stat` 回傳的資料夾項**沒有 `ID`**
（`MyAiStorage-team/W4-787-PROBE-MSG.txt:1`：只有 Path／Name／Size／MimeType／ModTime／IsDir），
所以 v1 §3.2(a) 的 `folder_id_of`（PR-2 的「單一資料夾 ID」查法）前提不成立，PR-2／PR-3 隨之修訂：
資料夾 ID 回到主 spec 已經規定的既有做法（一次一層 `--dirs-only`，`local-first-writes:132`），
**不新增 `folder_id_of`、不呼叫 `--stat`、不改假 rclone**。這也讓 PR-2 少一個檔案、少一個前提。

改到的段落（其餘不動）：開頭結論 ①③（不修就與 §3.2 矛盾）、§2 的 C／D／E 三列、§3.1 的 C／D、
§3.2（整節重寫，含各取法的成本與風險）、§4 的介面（拿掉 `folder_id_of`）、§5 的三句措辭、
§6 的 C-3／C-4、§7 的耗時句、§8 的 PR-2／PR-3 兩列與下方的前提句（另加一張「一層列表次數」表）、
§9（數字與結論）、§10 的風險 1 與新增第 8、9 條。**PR-1、PR-4 的範圍不動。**

**v3 修訂（2026-12-15，回應 PR-2 #820 的審查 `MyAiStorage-team/REVIEW-787-pr2.md` 中-1、中-2）**

兩條中都是**設計缺口**，不是實作寫錯：v2 §6 C-2 只寫「對每筆呼叫一次 `drive.list_one(ulid)`」，沒寫它的**上限**
（實作自然套了 sync 的 `LOOK_TIMEOUT_S`＝10 秒，`store.py:2185`／`:2205-2207`），也沒寫確認**要不要帶 ModTime**
（實作沒帶，於是不帶 update 的回合 `remote.mtimes == {}`，`_clean_segments` 因 `modified is None` 一律保留，
`store.py:2823`、`:2838`）。v3 的兩個決定：

- **中-1 ⇒ 確認的 look 用自己的上限**：`CONFIRM_LOOK_TIMEOUT_S`＝60 秒，環境變數
  `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`；**仍然有上限**，不是「不設上限」（值與理由見 §6 C-2(a)、§10 第 10 條）。
  sync／存在檢查／租約的 look 仍是 10 秒（`look_timeout()`），不動。
- **中-2 ⇒ 確認的 look 把 ModTime 帶回來**：`Drive.list_one` 的簽名與 `{檔名: md5}` 語意不變，改回一個帶 `.mtimes`
  的 `dict` 子類（`_Files`，與既有的 `_Listing(dict)` 同一個手法，`store.py:2122-2128`）；不新增 rclone 呼叫、
  不新增旗標、不改假 rclone。清理的時間來源從「這一輪的整庫列表」改成「這一輪的確認 look」。
  **不採**「接受清理只在 update 回合發生」：那會讓 #787 的主路徑（import ⇒ 新 session）永遠不清孤兒段，
  而且與主 spec `session-sync:263-265` 的孤兒段 scenario 相反（理由見 §6 C-2(b)、§10 第 11 條）。

改到的段落：開頭狀態、§2 的 D 列、§3.1 的 D、§4 的介面（新增一段 v3 介面）、§5（LSP／SRP／ISP 各一條）、
§6 的 C-2（拆成 C-2、C-2(a)～C-2(d)）、§7（一句）、§8 的 PR-2 列與 v3 追加清單、§9（加一句最壞情況）、
§10（新增第 10～12 條）、結尾「沒驗到的」。
**PR-1、PR-3、PR-4 的範圍與契約不動**（PR-3 的一條限制寫在 §10 第 10 條）。

**v4 修訂（2026-12-16，PMO 裁定「選 A，混合」，回應 PR-2 複審 `MyAiStorage-team/REVIEW-787-pr2b.md` 中-1）**

問題不是程式碼寫錯，是**設計與主 spec 的契約落差**：v3 把確認改成每筆一次定向 look，於是「匯入三個」由 3 次 rclone 變成 5 次，且隨筆數線性成長，與主 spec
`local-first-writes:126`（「不論幾個，MUST 只用固定幾次 rclone」）、`:132`（「一次列檔」）、`:137-139`（Scenario「不超過 4 次」）直接衝突
（複審的 `calls.log`：3 筆 3 次 → 5 次）。裁定：**混合**——

- **批次 ≤ K 筆**：確認逐筆定向查詢（＝v3 的 C-2，PR-2 已落地的 60 秒上限、ModTime 由 look 帶回、一筆失敗不擋其他筆都保留）。
- **批次 > K 筆**：確認維持**單次整庫列檔**（＝`main` 的形狀），主 spec 那句「固定幾次」對大批次原樣成立。
- **K 就是 `cache` 既有的 `DIRECTED_PUSH_MAX`（16，D-68）**，同一個數、同一個理由；v4 把它移到 `store`（`DIRECTED_BATCH_MAX`）當唯一來源，
  `cache.DIRECTED_PUSH_MAX` 只留成別名（依賴方向：`cache → store`，`store` 不 import `cache`）。**不新開環境變數**（D-68 已決）。
- **主 spec 只動小批次那一半**：`Requirement` 的 MUST 對 N ≥17 不變；N ≤16 的例外與 Scenario 重寫成可直接貼的 delta（**附錄 A**）。
  `session-sync` 不需改（C-11 讓 N ≥17 分支的清理仍有 ModTime 可用，孤兒段 Scenario 照舊成立）。

v4 的三個判斷點（細節在 §6 C-9～C-13 與 §10 第 13～16 條）：

1. **筆數怎麼算**：算「**這一階段要問 Drive 的那幾筆**」，不是 `selected`、也不是本輪開始時的筆數。確認段算 `len(entries)`
   （update 與新 session **合計**，不另設 quota；早退的壞 entry／舊格式／切段失敗不算；救援出來的 Y 算）。
   送出前的存在檢查與 copy 前狀態（PR-3）**只算 update**（新 session 不需要問），所以同一輪的兩段可以落在不同分支——這是刻意的，不是 bug（§6 C-13）。
   `--not-exist-upload` 的 id **不在這個計數裡**：它們不經確認段，走 `_push_back` → `_push_chunked`／`_push_session_md_only` 自己的確認（C-5 不動），帶旗標的 push 仍整庫列檔一次。
2. **N ≥17 的確認分支怎麼取資料**：一次 `_listing_with_md5`（＝`main`）。H1 的 md5 判準不變；**清理的 ModTime 由這個 listing 帶回**
   （`list_sessions_with_ids` 已經在填 `.mtimes`，`store.py:931-932`）；**`ids_after` 由 listing 的 `.ids` 來，只有 listing 沒帶目錄項時才補一次
   `--dirs-only`**（既有的 `_ids_of`，`store.py:2131-2148`）——這一條與 PR-2 的 `folder_ids()` 不同，因為這一支本來就有 listing，
   照主 spec `:132`「listing 有目錄 ID 就不算新呼叫」。
3. **PR-3 的同一條分岔**：U ≤16 則 copy 前那兩次整庫列檔改成逐筆 look（C-4），`ids_before` 用該回合一次 `folder_ids()`；U ≥17 則**兩次整庫列檔照舊**
   （`ids_before` 由 listing 的 `.ids` 來）。因此 **`_ids_of` 不能刪**——v3 §4／§8 說「PR-3 刪掉 `_ids_of`」是錯的，v4 更正（§6 C-13、§8）。

改到的段落：開頭狀態、本段、§2 的 D 列、§3.1 的 D、§4（新增常數／helper、更正 `_ids_of`）、§5（SRP／ISP 各一句）、
§6（C-2 與 C-2(a)～(d) 加上「只在該階段走逐筆那一支」、C-3／C-4 改成兩分支、新增 C-9～C-13）、§7（一句）、
§8（PR-2／PR-3 兩列與兩張表、v4 追加清單、既有測試影響）、§9（積壓 N 筆那句與邊界表）、§10（新增第 13～16 條）、
新增**附錄 A**（主 spec delta，可直接貼）與**附錄 B**（要同步的檔案清單，PM 收尾）。
**PR-1、PR-4 的範圍與契約不動。**

**v5 修訂（2026-12-16，回應 v4 的複審 `MyAiStorage-team/REVIEW-787-v4.md` 的 3 條中與 5 條低）**

v5 不改方向（N ≤16 逐筆、N ≥17 一次整庫），只把 v4 內部互相矛盾的「哪一段用哪個筆數」釘死、把次數上界算對、
把附錄 A 的語氣統一。三條中：

- **中-1 混合回合**：判準一律是「**那一段**要問的筆數」——送出前看這一輪的 update 筆數 U（C-13），
  確認看 `len(entries)` N（C-9(c)）。所以 U=1、N=17 的回合是「送出前 2 次 look、確認 1 次整庫」，
  不是「3 次整庫」。v4 的 C-11(e)／§8 表／§9／§10 第 14 條與 `ARCH-787-v4.md:73,81` 的「3 次整庫、≥900 秒」
  是錯的；v5 全部改成「PR-3 之後 W=1／F=1／L=2」（v6 更正：managed 的 update 多一次租約 look，是 **L=3**），
  秒數 v6 依 §8.1 的探針重算是約 **481～545 秒**（PR-3 的送出前分岔未實作，L=3 是推論）。v5 當時（`915e6055`）
  量到混合回合 W=2／F=1／L=17；
  **v6 在 `d817-pr2`（`df2d89ff`）重量**，同一輪（managed 的 update）是 W=3／F=0／L=1（§8.1）。
- **中-2 次數上界**：附錄 A-3 重算。PR-3 的逐筆送出前是每筆 update 2 次 look，managed 的 update 在
  `publish.refuse` 那道租約 gate 又各多 1 次（同一個 `_directed_look`，`lease.py:196`），所以 N ≤16 的回合上限是
  `3U＋N＋5`（managed；U ≤ N ≤ 16，最壞 U=N=16 的 **69** 次），不是 A-1／A-3 原本寫的 18／21；U=2、N=2 就已
  12～13 次（managed）／10～11 次（unmanaged），超過主 spec `local-first-writes:135` 現有的 9。
  A-3 老實寫成「小批次例外：N 與 U 的線性上界」，並在式子旁註明 managed／unmanaged。
- **中-3 語氣**：A-1 的 MAY 拿掉。N ≤16 **MUST** 逐筆定向、N ≥17 **MUST** 一次整庫，與 A-2／A-4 同一個語氣。

五條低：行號（v5 對的是 `915e6055`；**v6 起全文改以 `d817-pr2`＝`df2d89ff` 重對**，見開頭的「行號基準」；
複審說的 `2159-2160→2157-2159` 是誤報，2159-2160 正是 `_listing_with_md5` 的 `except DeadlineExceeded:`／
`raise`，v6 保留這個號並在 `ARCH-787-v6.md` 記明）、「既有 11 條」→12 條、§8 `--not-exist-upload` 那一列的 L 與備註（改成每個復活的 id
2～3 次）、D-68 的文字（原文是「`cache` 模組常數 16」，搬成 `store.DIRECTED_BATCH_MAX` 後要改字）、
「逐筆判讀迴圈不動」→「迴圈內不動，迴圈外多一個錯誤判讀」。另外核到複審沒列的兩處（v4 檔的 `:374`、`:399`），
一併更正（見 `ARCH-787-v5.md`）。

**v6 修訂（2026-12-16，回應 v5 的複審 `MyAiStorage-team/REVIEW-787-v5.md` 的 1 條中與 8 條低；只改字，不改行為、不改 PR 切分）**

- **中-1 次數上界**：v5 的 `2U＋N＋5` 只對 unmanaged 的回合成立。managed 的 update 在送出前那一段會經
  `publish.refuse` → `lease.gate` → `lease._look`，**每筆多 1 次同一個定向查詢**（`lease.py:193-196`）。
  本輪在假 rclone 上量到（§8.1）：單筆 update 的回合 managed 是 **2** 次 look、unmanaged 是 **1** 次。
  所以 A-3 的括號與 A-1 的同一句改成**同一個讀法**：上限是 `3U＋N＋5`（managed；U=N=16 是 **69** 次），
  unmanaged 是 `2U＋N＋5`（53 次）；混合回合的 `2U＋6` 同樣改成 `3U＋6`（managed，U=16 時最多 54 次）。
  租約 look **就是**定向查詢（同一個 `_directed_look`、同一種 `lsjson gdrive:sessions/<ULID>`），
  不能既說「不計入這個增量」又說「比的是定向查詢」。全文凡寫 `53`／`2U＋N＋5` 的地方都改成同一個讀法。
- **低 1（行號）**：全文以 `d817-pr2`（`df2d89ff`）重對，見開頭的「行號基準」；`main` 的段落另行標樹。
- **低 2（「現況」兩套樹）**：§1.1 的 S1～S4 標成 `main`（`fcc1d2db`）的形狀；§7 與 §8.1 標成 `d817-pr2`。
  §8.1 原本寫「分岔尚未實作」是 v5 當時的樹（`915e6055`）；**確認段的分岔已在 `a0453903` 落地**，
  §8.1 改成實測 `d817-pr2` 的形狀（PR-3 的送出前分岔仍未實作，那一格標「替身／推論」）。
- **低 3（A-2 貼上會掉尾段）**：A-2 的「改成」現在是**整行**、含原 `:132` 尾段那句 MUST（「判定『被別台刪掉』之前
  MUST 先對那個 ULID 做一次定向查詢…」）；說明改成「整行替換」。
- **低 4（A-1 的「唯一的例外」）**：改成點名**兩支**小批次例外（確認 ≤16 的逐筆支、送出前 ≤16 的混合支），
  上界統一指向 A-3。
- **低 5（C-9(d)／C-11(b) 沒點名測試）**：補上實作者已有的測試名
  （`test_c4_not_exist_upload_uses_whole_listing_and_fresh_drive`、
  `test_c9_over_k_listing_failure_leaves_every_entry`）。
- **低 6（`--not-exist-upload` 那一列）**：補上同一輪 outbox entries 自己的 U 段與租約 look。
- **低 7（C-3 配方）**：寫明先跑一輪 push 讓 root folder ID bootstrap，再設 `FAKE_RCLONE_NO_DIR_ID=all`。
- **低 8（>K 分支的誤導訊息）**：§10 第 13 條寫清楚「單一資料夾被別台刪掉」在 N ≥17 分支會落到哪一句。

本輪探針（§8.1）是自己在**副本**的假 rclone 上重跑的（不沿用 v5 或複審的數字），
完整輸出在 `MyAiStorage-team/ARCH-787-v6.md`；沒有跑整套 pytest（本單只有 docs），相關模組在副本跑過
（結果見 §8「既有測試影響」的最後一條）。

**v7 修訂（2026-12-16，回應 PR-2 第三輪複審 `MyAiStorage-team/REVIEW-787-pr2c.md` 的 1 條中與 5 條低；只改字，不改行為、不改 PR 切分）**

- **中-1（PR-3 的測試影響清單不完整）**：v6 說 `test_background_list_hang_785.py`「不受影響」是錯的——它今天
  是靠**送出前那次整庫列表**卡住的，C-13 會拿掉那個呼叫；本 PR 的幾條計數斷言也會在 PR-3 一起轉紅。
  §8 的「既有測試影響」已改成完整清單（必改的檔與測試名、`FAKE_RCLONE_OMIT` 那幾條前提消失、只需保綠的範圍），
  並寫明 #785 在 PR-3 要怎麼保持語意（兩條可行做法；本輪用臨時探針驗過 N ≥17 那一條）。
- **低 1（README 措辭）**：`README.md:41` 改成「≤16 筆逐筆問、>16 筆一次整庫」，60 秒限定在 outbox 的確認
  （`--not-exist-upload` 的復活查詢走 `AGORA_RCLONE_CALL_TIMEOUT_SECONDS` 的 300 秒，sync 的存在檢查是 10 秒）。
- **低 2（#166 那條測試守的對象變了）**：`test_segment_write.py::test_confirmation_listing_that_loses_the_folder_…`
  的 docstring 補上「哪一半沒有端到端測試」（「確認 look 說資料夾不在」目前只有 `test_c2_folder_absent_says_so` 的訊息
  與留在 outbox；「下一輪不復活」那半是靠資料夾 ID 查詢走到的），並寫明 §10 第 12 條的 fake 收斂後要重鋪。斷言不動。
- **低 3（`test_push_batch_788.py:74-75` 的歸因錯）**：那一輪的整庫列表是 `cache.push` 自己的
  （`store.stage` 沒寫 mirror 的 `session.md` ⇒ 走 C-1(c1)「沒有 mirror ⇒ 不略過」，`cache.py:319`），
  與 PR-1（#815，已落地）無關。只改註解，斷言不動。
- **低 4（≤K 分支的「補查」措辭）**：`store.py:3290` 的 `say` 改成「讀資料夾 ID 失敗」——那一支的 `folder_ids()`
  是 `ids_after` 的唯一來源，不是 `_ids_of` 的補查（`store.py:2144` 的「補查」不動）。釘住訊息的兩條測試跟著改字
  （`test_push_confirm_directed_817.py:154`、`test_unreadable_listing_633.py:361`），
  `test_t11…`（送出前那一支，走 `_ids_of`）仍斷言「補查資料夾 ID 失敗」——兩句現在分開，比改前更緊。
- **低 5（§8 的「41 passed／3 failed」重現不出來）**：作廢並更正成實測（§8 最後一條；本輪四個檔
  **44 passed／0 failed**，那三條 CLI 形式全綠）。「本機 `main` 也一樣紅」本輪沒有重驗，不再拿它當 PR-3 的紅燈基線。

改到的段落：開頭狀態、本段、§8（既有測試影響整段）。**§6、§9、§10 與附錄 A／B 不動**——C-13 的契約本來就寫對，
缺的是「C-13 落地時哪些測試會動、要怎麼保住 #785」。

**結論（先講判斷）**

- ① 可以。兩條常用路徑的整庫列表**全部**都有定向的等價查法；`cache.push` 那一處只要改「略過判斷讀哪個時間點的 outbox」，
  `upload_batch` 的三處則要換成逐筆定向查詢。**寫入本身不需要資料夾 ID**（`copy` 的目的地是路徑
  `gdrive:sessions` 加 `--files-from`，`store.py:2579-2588`）；唯一需要 ID 的是確認階段那條
  「送出前後同一個資料夾」的判斷，它用既有的 `drive.folder_ids()`（一層 `--dirs-only`，實測 53 秒），
  見 §3.2。
- ② 不新增覆寫路徑。所有新查法都走**同一條檢查鏈**（`publish.refuse_mirror` → `lease.gate` → `lease._look`），
  且一律 fail closed（看不到＝等下一輪）。
- ③ 定向化會把「持鎖者卡在 300 秒整庫列表」這個實測主因移除；剩下的等待是**持鎖者自己的 copy 時間**
  （43 MB 約 180 秒，推論）**加上 update 回合那兩次一層列表**（實測 53 秒／次，共約 106 秒）。
  per-session 鎖或把背景每輪切小仍是另一個單；update 能不能在 240 秒內成功，答案在 §9（**推論：不行**）。
- ④ 不屬 #787（屬 C 不做）。追加 2 行要重傳 39.5 MB 是 `session.md` 整份發布的**既有格式性質**，不是 #787 的退化；
  但有一個同屬本單、便宜且安全的修正：**Drive 上 md5 已相同時不要重傳 session.md**（C-8），它才是「確認已在雲端」
  那次 push 的主要成本（推論，見 §9）。

---

## 1. 現況：兩條常用路徑的整庫列表呼叫點

**這一節有兩棵樹，先寫清楚**：§1.1 的 S1～S4 是 **`main`（`fcc1d2db`，PR-1／PR-2 之前）**量到的形狀，
裡面的行號也是 `main` 的；**`d817-pr2`（`df2d89ff`，PR-1＋PR-2 已落地）**的同一批形狀在 §8.1。
沒有標樹的句子指 `d817-pr2`。

`cache.push`（`src/agora/cache.py:323-486`）的鎖內段先跑一輪 outbox（`store.push_outbox`，`cache.py:373`），
鎖外再決定要不要列整庫（`_can_skip_listing`，`cache.py:303-321`）。`store.upload_batch`
（`store.py:2889-2912` → `_upload_batch`，`store.py:2914-...`）在**有 `.update` 項目**時列兩次整庫
（L7 存在檢查、copy 前；`d817-pr2` 的確認是另一段：N ≤16 逐筆 look、N ≥17 一次整庫，`store.py:3205-3237`）。
整庫列表的 argv 是 `lsjson gdrive:sessions -R --fast-list --hash`（`store.py:917`），單次上限
`RCLONE_LIST_TIMEOUT = 300.0`（`store.py:44`，由 `rclone_call_limit`，`store.py:652-668` 決定）。

### 1.1 假 rclone 重現（`main`＝`fcc1d2db` 的形狀；`tests/fakes/fake_rclone.py`，原樣貼出）

隔離：`HOME`／`TMPDIR`／`AGORA_CONFIG`／`AGORA_CACHE_DIR`／`AGORA_STATE_DIR` 全在自己建的暫存目錄，
執行前斷言 `Paths.from_env()` 三者與 `HOME`、`TMPDIR` 都在其下（與 `tests/perf/measure_continue_mem.py` 同一寫法）。
探針不在 repo 內（`/tmp/opencode/probe787.py`），每次呼叫來自假 rclone 的 `calls.log`。
下列每行是 `calls.log` 的 argv 原樣，只有暫存目錄前綴縮成 `<cfg>`（`--config <cfg>/config/rclone.conf`）
與 `<cache>`（state 路徑）。

```
=== S1 剛 import（stage＋remember）後 push —— 6 次 rclone 呼叫 ===
 1. `<cfg> --ask-password=false mkdir gdrive:agora`          ← 空的假 Drive 第一次跑才有（root 資料夾 bootstrap）
 2. `<cfg> --ask-password=false lsjson gdrive: --dirs-only`  ← 同上
 3. `<cfg> --ask-password=false --drive-root-folder-id agora copy <cache>/state/batch-… gdrive:sessions --no-traverse --ignore-times --files-from <cache>/state/.files-from-….txt`
 4. 同 3（raw 那一趟）
 5. `<cfg> --ask-password=false --drive-root-folder-id agora lsjson gdrive:sessions -R --fast-list --hash`  ← 確認列（store.py:3107）
 6. 同 5                                                    ← cache.push 自己（cache.py:377）
  -> 整庫遞迴列表 2 次、定向列表 0 次（1、2 不是 push 的成本，第二次以後的 push 不會有）

=== S2 追加 2 行（stage update=True）後 push —— 5 次 rclone 呼叫 ===
 1. `… lsjson gdrive:sessions -R --fast-list --hash`      ← upload_batch 第一列（L7 存在檢查，store.py:2869）
 2. 同 1                                                  ← upload_batch 第二列（copy 前，store.py:2933）
 3. `… copy …batch-… gdrive:sessions --no-traverse --ignore-times --files-from …`
 4. 同 1                                                  ← upload_batch 確認列（store.py:3107）
 5. 同 1                                                  ← cache.push 自己（cache.py:377）
  -> 整庫遞迴列表 4 次、定向列表 0 次

=== S3 背景上傳器（upload_batch，無 selected）送一筆 update —— 4 次 rclone 呼叫 ===
 1、2. `… lsjson gdrive:sessions -R --fast-list --hash`（2869、2933）
 3.    copy
 4.    `… lsjson gdrive:sessions -R --fast-list --hash`（3107）
  -> 整庫遞迴列表 3 次、定向列表 0 次

=== S4 參考：#799 的略過路徑（outbox 空的、只有 mirror） —— 3 次 rclone 呼叫 ===
 1. `… lsjson gdrive:sessions/<ULID> --hash --files-only`   ← cache.push 的定向 look
 2.    `… copy <cache>/state/pushbatch-… gdrive:sessions --no-traverse --ignore-times --files-from …`
 3. `… lsjson gdrive:sessions/<ULID> --hash --files-only`   ← `_push_chunked` 的確認（store.py:1923-1924）
  -> 整庫遞迴列表 0 次、定向列表 2 次
```

與實測對照（`MyAiStorage-team/W4-787-MEASURE-MSG.txt:6-9`）：同一台 Drive 上整庫遞迴列表超過 300 秒、
同一 session 的定向列表 4.1 秒；只列第一層 53 秒。也就是說 S1 的 2 次、S2 的 4 次、S3 的 3 次，
在 9,701 個 session 的 Drive 上每一次都可能吃滿 300 秒（`RCLONE_LIST_TIMEOUT`，`store.py:44`），
而定向查詢是秒級。

### 1.2 一個必須先講的陷阱：naive 地放寬略過條件會**多傳一次 39.5 MB**

`_can_skip_listing`（`cache.py:303-321`）現在把「在 push 開始時的 outbox 快照裡」當成不能略過的理由
（`ulid in staged`）。若只把這個條件拿掉，略過分支（`cache.py:404-433`）會對「這一輪剛自己傳成功的 id」
再做一次定向 look（`cache.py:421-422`）與 `_push_mirrored`；mirror 是舊版時，`_push_chunked` 的 C-8
只在 md5 相同時省 copy（`store.py:1931`），所以那份 39.5 MB 的 session.md 會再送一次。
用假 rclone 實跑（把上述修改套在 `/tmp` 的副本上、以 `main` 為底，不動 repo）確實多出一次 copy：

```
S2 calls（只改 _can_skip_listing，沒改略過分支）：
    lsjson gdrive:sessions -R …   ×2
    copy …batch-…        ← outbox 那一趟
    lsjson gdrive:sessions -R …
    lsjson gdrive:sessions/<ULID>
    copy …pushbatch-…    ← 多出來的第二次 39.5 MB
    lsjson gdrive:sessions/<ULID>
```

所以 C-1 不是「改一個判斷」，是「改判斷＋在略過分支補上『這一輪已發布』那個結果」。
兩者一起做之後（同一份 `/tmp` 副本）：

```
S1：整庫 2 → 1、copy 不變、無多餘 copy
S2：整庫 4 → 3、copy 不變、無多餘 copy
S3：整庫 3 → 3（背景那三處還沒動）
S4：整庫 0（不變）
```

---

## 2. 每個整庫列表呼叫點：為了什麼判斷？定向列表答得出來嗎？

| # | 呼叫點 | 為了什麼判斷 | 定向查法 | 答得出同樣答案？ | 風險 |
|---|---|---|---|---|---|
| A | `cache.py:383-385`（`cache.push` 自己的整庫列表） | 每個指定 id「雲端有沒有它」（K1 不復活）、離線訊號、孤兒補完 | `store._directed_look(ulid)`（#799 已實作） | 是 | 無新增；見 §2.1 |
| B | `store.py:2956-2970`（update 第一列；L7 的存在檢查在 `:2960`） | ①資料夾還在、裡面還有 `session.md`（L7 防復活）②裡面有沒有 `lease.json` ③列不出來就讓 update 等下輪（V6） | `_directed_look(ulid)`；`sessions/` 整個不見的歧義用 `_directed_look(drive, "")`（`cache.py:541`） | 是（比整庫更準） | 需要新規則分辨「folder 不在」與「`sessions/` 不在」，見 C-4 |
| C | `store.py:3023-3032`（update 第二列；`again` 在 `:3024`） | ①貼著 copy 的防復活窗口 ②給 `publish.refuse` 的雲端 session.md md5（#695 C-6 租約／base）③`on_drive` 給段去重（`store.py:3133-3136`）④`ids_before`（#164 purge 偵測） | **U ≤16：**同一筆的 `_directed_look(ulid)`（md5／檔名）＋ 該回合一次共用的 `drive.folder_ids()`（資料夾 ID，C-3）；**U ≥17：**照舊整庫列檔（C-13） | 是 | 資料夾 ID 只能從父層列舉拿，實測 53 秒（C-3）；拿不到就等；U ≥17 的分支維持 300 秒級（C-13） |
| D | `store.py:3205-3237`（確認段；逐筆在 `:3212`、整庫在 `:3227`） | ①每筆 session.md 的 md5 是否就是剛送的那份（H1，決定它能不能離開 outbox）②每筆檔案的 `ModTime`（清理孤兒段的寬限期，C-2(b)）③update 的 `ids_after`（#164） | **N ≤16：**`store._confirmation_look(ulid)`（v3：md5＋ModTime，自己的上限 C-2(a)）＋ 該回合一次 `drive.folder_ids()`（ID，C-3）；**N ≥17：**一次 `_listing_with_md5`（md5＋ModTime＋`.ids`，C-11） | 是 | **N ≤16：**每筆 1 次定向查詢（上限 60 秒，C-2(a)）＋ 1 次一層列表（53 秒級，只有 update 回合）；呼叫數＝N＋1，有常數上界（N ≤16）。**N ≥17：**一次整庫列檔（≤`RCLONE_LIST_TIMEOUT`，300 秒，`store.py:44`）；沒有 ID 時最多再補一次 `--dirs-only`（C-11） |
| E | `store.py:2131-2148` 的 `_ids_of` → `drive.folder_ids()`（`store.py:935-940`，一層 `--dirs-only`） | 補齊整庫列表沒帶到的資料夾 ID | **U ≤16：**不需要（沒有整庫列表可補，直接就是那一次 `folder_ids()`，與 C／D 同一回合共用）；**U ≥17：**仍由它補（`store.py:2131-2148`，listing 沒帶目錄項時恰一次） | 是 | 一層列表實測 53 秒（`--fast-list` 版約 2 分鐘），不能留在「每個 update 回合兩次以上」之外的地方 |

不在本設計範圍（同樣會列整庫、但不在 push 路徑）：`cache.pull`（`cache.py:178`）、`store.sync`（`store.py:4079`）、
`delete_session` 的 purge 後確認（`store.py:4323-4381`；列表在 `:4357`、定向 look 在 `:4375`）、
`cli.py:441,604`、`migrate.py:475`。它們各有自己的期限與語意，
本單不動，也不因本設計變慢或變快。

### 2.1 呼叫點 A 的細節

`_can_skip_listing` 目前的三個排除理由各有來源：`in staged`＝push 送出前的 outbox 快照（這次要改的就是它）、
`(paths.outbox / ulid).is_dir()`＝決策當下去的、`queued_for_trash`、`沒有 mirror session.md`。
前兩者其實是同一個問題的兩個時間點：**「這一刻那一版是否還沒上雲端」**。這正是
`store.waiting_ulids`（`store.py:1705-1713`，含 `.old-`、`.done-`、F1）的定義。
所以呼叫點 A 的修法是：略過判斷只留「不是 `--not-exist-upload`、1～16 筆、每筆本機有 mirror session.md、
不在刪除佇列」；**逐筆**再分三種：

1. 在快照裡（`staged`）：這一輪 outbox 那一趟就是它。
   - 不在 `left`（`push_outbox` 回傳的仍待送集合）⇒ 它已由本輪發布、H1 已在離開 outbox 前驗過 md5 ⇒
     `done += 1`，**不做 look、不做 mirror push**（與整庫分支 `cache.py:439-445` 同一個答案）。
   - 在 `left` ⇒ 丟 `StoreError("還沒上傳成功，仍在 outbox")`（與 `cache.py:441` 同一句）。
2. 不在快照、但此刻 `ulid in store.waiting_ulids(paths)`（另一個行程剛 stage，或有人正在比對 `.done-`）
   ⇒ 同一句錯誤、不上傳（#799 C-1(h) 的守門，只是把判準從 `outbox/<ULID>` 目錄升級為 `waiting_ulids`）。
3. 其餘 ⇒ #799 的定向 look 與 `_push_mirrored`。

`waiting_ulids` 比 `(paths.outbox / ulid).is_dir()` 嚴：另一個行程在「push 放掉鎖之後、逐筆迴圈之前」
搶到鎖把同一筆改名成 `.done-` 時，單看 `outbox/<ULID>` 會看成「沒有這筆」而把 mirror 舊版推上去；
`waiting_ulids` 看得到 `.done-`（`store.py:1691-1702`）。這是 C-1(h) 的補強，不是新行為。

---

## 3. 方案

### 3.1 選定：逐點把整庫列表換成「同一位置、同一判斷」的定向查詢（fail closed）

- A：見 §2.1（C-1）。不動 `--not-exist-upload`（`cache.py:428-444`、`_fresh_drive`、`_push_back` 全部照舊，C-5）。
- B／C：**這一輪的 update 筆數 U ≤16 時**每個 update 一筆 `store._confirmation_look`（**U ≥17 時照舊用那兩次整庫列檔**，C-13）
  - `there is True and files` ⇒ 照現行流程（存在檢查、`lease.json` 判斷、`publish.refuse` 的 base／租約、段去重）。
  - `there is False`（rc=3／"directory not found"）⇒ 再問一次 `_directed_look(drive, "")`（就是
    `_fresh_drive` 用的同一招，`cache.py:541`）：
    - `sessions/` 也不在 ⇒ 這是 N12 的「Drive 上根本沒有 sessions/」，不是「這筆被刪」⇒ 不 rescue，
      照現行 `remote is None` 的行為繼續（`_forget_folder_record`，然後 copy 會建立它）。
    - `sessions/` 在 ⇒ 資料夾真的不見了 ⇒ 走現行 `really_gone` 的結論（`store.py:2355-2402`）：rescure 成新 id（Y）。
    - `sessions/` 的 look 失敗 ⇒ 這一筆等下一輪（fail closed）。
  - `there is True and not files`（空資料夾）⇒ V6：不是證據，這一筆等下一輪。
  - `there is None` ⇒ 等下一輪（現行 V6 的同一句話）。
- D：**依 C-9 分兩支（判的是 `len(entries)` 的 N，不是 update 的 U）**。N ≤16 時每筆 `store._confirmation_look(ulid)`（v3：與 `_directed_look` 同一套判讀，只換上限）取 md5
  （H1 的判準不變：只有 md5 相符才離開 outbox）**與 ModTime**（清理的寬限期要用，C-2(b)）；上限是
  `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`（預設 60 秒），不是 sync 的 `AGORA_LOOK_TIMEOUT_SECONDS`（10 秒，C-2(a)）。
  N ≤16 的 update 回合，`ids_after` 用該回合一次的 `drive.folder_ids()` 做 #164 的 ID 比較（C-3，v2 改）。
  N ≥17 時一支 `_listing_with_md5`（C-11）：H1 的 md5、清理用的 `.mtimes`、`ids_after` 的 `.ids` 都從這一份來（listing 沒帶目錄項時才 `_ids_of` 補一次 `--dirs-only`）；
  沒有 60 秒的 look，失敗語意與 `main` 相同（列不出來 ⇒ 每一筆都留著，說「列不出 Drive 的檔案…」）。
- E：`_ids_of` 在 update 路徑不再「先看 listing 再看缺多少」——**U ≤16 的分支**（PR-3 之後送出前沒有 listing）直接就是那一次 `drive.folder_ids()`
  （與 C／D 共用同一回合的那一次）；**U ≥17 的分支**仍由 listing 的 `.ids` 回答，缺的才由 `_ids_of` 補一次 `--dirs-only`（C-13）。

### 3.2 「單一資料夾的 ID」怎麼拿（v2：不新增 `folder_id_of`，回到主 spec 既有的那一次一層列表）

`#164` 的 purge 偵測需要同一個資料夾 **before／after copy 的 Drive 資料夾 ID**（`store.py:3273-3312`、
`_recreated_by_us`，`store.py:2461-2494`），定向 `list_one` 只列子項、看不到資料夾自己的 ID。

**先講一件 v1 沒講清楚的事：寫入不需要 ID。** `_copy_batch` 的目的地是路徑 `gdrive:sessions` 加
`--files-from`（`store.py:2579-2588`），送出的名字是 `<ULID>/session.md`、`<ULID>/seg-…`；假 rclone 的
`calls.log` 裡 update 回合的 copy argv 是
`copy gdrive:sessions --no-traverse --ignore-times --files-from …`，**整串沒有任何資料夾 ID**
（v1 探針，`/tmp/opencode/probe787b.py`，輸出見 §3.2.1；v6 在 `d817-pr2` 上重跑，copy 的 argv 一樣沒有 ID）。所以「update 要 copy 到既有資料夾」用路徑就夠；
真正需要 ID 的只有兩處：送出前記下「這一輪瞄準的資料夾 ID」（`_note_folder_record`，`store.py:3142-3144`）
與確認時「送出前後是同一個資料夾」的比較（主 spec `local-first-writes:55`）。

在**這個 rclone 版本**上，ID 的唯一來源是**父層（`sessions/`）的子項列舉**：本機 rclone 1.60.1-DEV 的
`--drive-*` 旗標清單裡沒有「用名字查單一子資料夾」的選項（只有 `--drive-root-folder-id` 這類），
`lsjson`／`lsf` 的 `--include` 是客戶端過濾（先列舉再篩），省不掉列舉。可用的取法與成本：

| 取法 | rclone 呼叫 | 實測／推論耗時 | 風險 | 判斷 |
|---|---|---|---|---|
| (a) `lsjson gdrive:sessions/<ULID> --stat` | 1 | 44～60 秒（第一次 60 秒逾時） | **回傳的資料夾項沒有 `ID`**（w4 實測）⇒ 拿不到東西 | **v1 的前提已否證，不採** |
| **(b) 既有的 `drive.folder_ids()`：`lsjson gdrive:sessions --dirs-only`** | 1，一次拿全部 ID | **53 秒**（w4：只列第一層 53 秒，單一取樣）；加 `--fast-list --max-depth 1` 反而約 **2 分鐘**（w4 另一支探針） | 隨 session 數線性成長；整個 Drive 很慢時會吃滿 `RCLONE_LIST_TIMEOUT=300`（`store.py:44`），該筆就等下一輪 | **建議**（主 spec 已經這樣規定，見下） |
| (c) 用定向列表裡的**檔案 ID** 當「同一個資料夾」的證據 | 0（look 已經要打） | 4.1 秒 | 未驗：假 rclone 的檔案 ID 是它自己編的 `p.name`（`tests/fakes/fake_rclone.py:471`），真 Drive 的檔案項帶不帶 `ID` 沒探過；而且別台正常清舊段（`_delete_batch`，`store.py:2591-2600`）時「送出前那個檔不見了」與 purge 在列舉上長得一樣，誤判會清掉別台正在寫的資料夾 | 不建議 |
| (d) 本機快取父資料夾 ID（`sync`／`pull` 的整庫列表順手記下） | 0 | 0 | 快取一過期，「ID 不同」就不再是 purge 的證據，`_recreated_by_us` 的整個論證失效；而這台 Drive 的整庫列表本身就 >300 秒，快取根本不會被更新 | 不建議 |
| (e) `--dump bodies` 解析 Drive 回應裡的 `id` | 1 | 同 (a) | 實作細節、版本相依；body 可能很大，也有把私人內容寫進 log 的風險 | 不建議 |
| (f) 用 `--stat` 的資料夾 `ModTime` 當「同一個資料夾」的證據（重建 ⇒ 建立時間較新） | 2 | 44～60 秒 ×2 | 比 (b) 更慢更不穩（有一支探針 60 秒逾時）；「重建的資料夾 ModTime 一定較新」未驗 | 不建議 |
| (g) `lsf gdrive:sessions --dirs-only --format i --max-depth 1` | 1 | 與 (b) 同一個父層列舉 | 沒有好處，只是輸出格式不同 | 不採 |

主 spec 早就規定了 (b)：`local-first-writes:132`——「送出前取 ID 與確認用的 listing 若都沒有目錄 ID，
MUST 各補一次 `lsjson gdrive:sessions --dirs-only`；送出前補不到 MUST NOT 送那一筆更新；確認時補不到
MUST NOT 當成成功（留在 outbox）」；`:135` 也把「更新路徑的 rclone 次數上限」寫成 7→9
（只有一邊缺是 8）。所以 v2 的修法不是新機制，**而是回到主 spec 既有的那一條**：
拿掉 `folder_id_of`，update 回合用既有的 `drive.folder_ids()`，一回合兩次（送出前一次、確認一次），
拿不到就等（fail closed）。

**不要**給 `folder_ids()` 加 `--fast-list`：w4 的兩支探針在 9,701 個 session 的 Drive 上分別量到
「一層 53 秒」與「`--fast-list --max-depth 1` 約 2 分鐘」——Drive 的 `--fast-list` 是整棵子樹的遞迴列舉
再過濾，這台 Drive 上反而貴兩倍以上（兩支探針不同時刻，這是推論，但方向明確）。

代價（詳見 §9）：update 回合多兩次一層列表 ≈106 秒。這是 #787 對 update 的一半答案，也是 §9 結論
（update 在這台 Drive 上仍過不了 240 秒）的主要成分之一。

#### 3.2.1 v1 當時的假 rclone 查證（`main` 的樹；`/tmp/opencode/probe787b.py`，輸出 `/tmp/opencode/probe787b.out`）

隔離：`HOME`／`TMPDIR`／`AGORA_CONFIG`／`AGORA_CACHE_DIR`／`AGORA_STATE_DIR`／`AGORA_CODEX_HOME` 全在
自己建的暫存目錄，執行前斷言 `Paths.from_env()` 三者與 `HOME`、`TMPDIR` 都在其下；`FAKE_REMOTE` 指到
同一個暫存目錄（不連真 Drive）。三件事：

```
--- drive.folder_ids() (1 calls)
    lsjson gdrive:sessions   | --dirs-only
    -> {'01M9X27R…': '01M9X27R…#2'}
--- update round (current code) (5 calls)
    lsjson gdrive:sessions  | -R           ← 送出前存在檢查（帶目錄 ID）
    lsjson gdrive:sessions  | -R           ← copy 前再看一次（帶目錄 ID）
    copy gdrive:sessions FILES-FROM        ← 段
    copy gdrive:sessions FILES-FROM        ← session.md
    lsjson gdrive:sessions  | -R           ← 確認（帶目錄 ID）
    copy argv（沒有 ID）：
      ['--ask-password=false', '--drive-root-folder-id', 'agora', 'copy', 'gdrive:sessions',
       '--no-traverse', '--ignore-times', '--files-from']
--- update round, no folder IDs (fail closed) (3 calls)
    lsjson gdrive:sessions  | -R
    lsjson gdrive:sessions  | -R
    lsjson gdrive:sessions   | --dirs-only
    left: ['01M9X27R…'] | outbox still has it: True
```

（那幾行是探針 `show()` 的精簡輸出，不是原樣 argv：`FILES-FROM`＝argv 裡有 `--files-from`，`|` 後面是旗標；
原樣的 copy argv 是下面第 2 點那串。）

1. `folder_ids()` 恰 **1** 次 rclone 呼叫、一層、回 `{ULID: ID}`。
2. update 回合的 **copy 不帶 ID**——寫入走的是路徑。
3. 把目錄 ID 整個拿掉（`FAKE_RCLONE_NO_DIR_ID=all`）時，`_ids_of` 會退回一次 `--dirs-only`，
   還是拿不到就印「拿不到資料夾 ID，沒辦法偵測 copy 期間被刪，這筆更新留在 outbox 等下一次」並留在
   outbox —— **C-3 的 fail-closed 用既有的假 rclone 就驗得到，假的不需要改**（v1 說要改假 rclone 支援
   `--stat`，那個「支援」等於自己編一個真 rclone 的行為，驗不到真的；而且假 rclone 的 `lsjson` 把
   `params[0]` 當路徑（`tests/fakes/fake_rclone.py:429-431`），`lsjson --stat <path>` 的旗標在路徑前面
   會直接壞掉）。


### 3.3 被捨棄的方案

- **分頁式列表**：rclone 不提供 `lsjson` 分頁（`--fast-list` 就是一次抓全部），Drive 的 pageToken 沒有暴露；
  而且「第 N 頁」與「某個 ULID 在不在」無關。做不到。
- **限時快取整庫列表（TTL）**：確認列表要的是 copy **之後**的 md5，任何快照都不行；
  當成「存在證據」用的舊列表正是 #152／#164 禁止的（Drive 壞天氣會漏資料夾）。
- **把 push 的期限調大**：#787 的驗收是「在期限內」，且 300 秒 × 4 次列表在任何合理期限下都不成立。
- **背景上傳不阻擋 push（只靠鎖策略）**：這是 ③ 的另一半（§7），不是列表問題的替代方案；
  單靠它，持鎖者自己還是每次卡 300 秒 × 3。
- **整個 `upload_batch` 改成「一輪只處理一筆」**：會讓 copy 次數變成 N 倍（`copy --files-from` 的批次優點消失，
  見 `store.py:2579-2589` 與 `_build_batch`），不在本設計。

**v4 新增的取捨**（都是這次裁定前後討論過、沒採的）：

- **一律逐筆（＝v3 的形狀）**：被複審中-1 否證——3 筆一輪由 3 次變 5 次、隨筆數線性成長，
  與主 spec `local-first-writes:126`「不論幾個，MUST 只用固定幾次」與 `:137-139` 的 Scenario 直接衝突。
  要維持一律逐筆，等於改主 spec 的 MUST／Scenario（b 級的保證變更，需本人），不是 d 級可以自己決定。
- **一律整庫（＝回到 `main`）**：那正是本單要修的（9,701 個 session 上每次整庫 >300 秒，`W4-787-MEASURE-MSG.txt:9`），
  且 #787 的主路徑（import ⇒ 新 session）每次都會吃到。
- **把 K 開成環境變數**：D-68 已決不開（上限是保證的一部分）。要調 K 就得同時改主 spec 的數字，
  那是一次有意識的保證變更，不是設定。
- **`count` 訂成 `len(selected)` 或本輪開始的筆數**：「這一階段要問幾筆」被換成「指令拿到幾個 id」，
  於是「3 筆 update ＋ 20 筆新 session」的回合會為了 3 筆 update 走整庫（300 秒級）；
  而且早退的壞 entry／舊格式會替別人的分支做決定。確認段的成本是逐筆 look，該算的就是它要問的筆數。
- **把 `_confirmation_look` 改名成 `_push_look`**：PR-2 已落地、複審已照這個名字對照過
  （`REVIEW-787-pr2b.md:38`），改名是純churn；PR-3 在 docstring 補一句「送出前的檢查也用它」就夠。

---

## 4. 模組切割與介面

- 依賴方向不變：`cache → store`、`cache → publish`、`store → publish`、`store → lease`；**不新增**反向依賴，
  `store` 不會 import `cache`（所以「`sessions/` 在不在」的查法放在 `store._directed_look(drive, "")`，
  而不是呼叫 `cache._fresh_drive`）。
- 新增模組級介面（皆向後相容）；**v2 拿掉 v1 的 `folder_id_of`**，資料夾 ID 回到既有的
  `drive.folder_ids()`（`store.py:935-940`）：

```python
# store.py
def _update_state(drive: Drive, ulid: str) -> "_Look | None":
    """update 的 copy 前狀態：定向 look 的結果，或 None（sessions/ 不在，N12）。"""

# store.py（v4：批次大小的分岔，回應 PR-2 複審中-1。值與理由沿用 D-68 的 DIRECTED_PUSH_MAX）
DIRECTED_BATCH_MAX = 16          # 這一階段要問 Drive 的筆數 ≤ 這個值 ⇒ 逐筆定向查詢（C-9）

def directed_batch(count: int) -> bool:
    """`count <= DIRECTED_BATCH_MAX`（C-9）：這一階段要問 Drive 的幾筆是否小到可以逐筆問。

    `count` 是**這一階段要問的筆數**：確認段是 `len(entries)`（update＋新 session 合計），
    送出前那兩段是那一輪的 update 筆數。不是 `selected`，也不是本輪開始時的筆數。
    讀模組常數（呼叫時讀），所以測試可以把它調小來驗邊界；不開環境變數（D-68 已決）。
    """

# store.py（v3：確認 look 的上限與 ModTime 的來源，回應 PR-2 #820 審查中-1、中-2）
CONFIRM_LOOK_TIMEOUT_S = 60      # 一筆確認 look 的上限（秒）；sync 的 LOOK_TIMEOUT_S＝10 不動

def confirm_look_timeout() -> int:
    """`AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`: 一筆確認 look 的上限（預設 60）。"""

def _look_at(drive: Drive, ulid: str, timeout: float | None) -> "_Look":
    """一次定向 look 的唯一判讀處（不在／還在／不確定，`store.py:2238-2259`）；
    `timeout` 由呼叫端決定，是「這一種 look 失敗一次要付多少代價」的函式。"""

def _directed_look(drive: Drive, ulid: str) -> "_Look":
    """投機性 look（#600 的缺失確認、#152／#155 的存在檢查、租約、`cache.push`）：
    上限 `look_timeout()`（`AGORA_LOOK_TIMEOUT_SECONDS`，10 秒）。行為與今天完全相同。"""

def _confirmation_look(drive: Drive, ulid: str) -> "_Look":
    """確認的 look（#787 C-2）：上限 `confirm_look_timeout()`（60 秒）。判讀與 `_directed_look` 同一份。"""

class _Look:                     # 既有 dataclass，v3 多一個欄位
    there: bool | None
    files: dict[str, str]
    error: StoreError | None
    mtimes: dict[str, str]       # {檔名: ModTime}；rclone 沒給時間的檔名不在裡面（v3）

class _Files(dict):              # `Drive.list_one` 的回傳型別：仍是 {檔名: md5}，多帶 .mtimes
    mtimes: dict[str, str]       # {檔名: ModTime}（v3）
```

- `_directed_look` 的簽名與預設行為**不動**：現有 9 個呼叫點（`cache.py:422`、`:541`、`:573`、
  `lease.py:196`、`:281`、`store.py:2334`、`:2386`、`:2476`、`:4375`）一個都不用改，測試裡
  `monkeypatch.setattr(store, "_directed_look", ...)`（`tests/unit/test_folder_id_edges.py:128`、
  `tests/unit/test_writeback_deadline_744.py:354`）也照舊有效。
- `_confirmation_look` 只被確認階段（`store.py:3212`）使用；它是 `_look_at` 的**薄包裝**，判讀只有一份
  （`store.py:2239` 的「the one place that tells『不存在』from a failed look」那句話仍然成立）。
  **v4**：PR-3 落地後它也被送出前的兩處檢查使用（那些 look 失敗的代價同樣是「下一輪重送整個版本」），
  名字沿用（PR-2 已落地、審查已對照過這個名字）；改名成 `_push_look` 是純churn，不做（§3.3）。
- `_clean_segments` 讀時間的方式不變（`getattr(remote, "mtimes", {})`，`store.py:2823`），變的只有
  `remote.mtimes` 的來源（確認的 look 帶回來的，C-2(b)）；`_Listing` 與它的 `.mtimes` 保留（sync 路徑仍用）。

- 資料夾 ID 的呼叫點（模組私有，不算新介面）：
  - **確認段 N ≤16**：PR-2 對「這一輪還有 entry 的 update」呼叫一次 `drive.folder_ids()`，結果就是 `ids_after`；
    PR-3 把送出前那一格（`_ids_of(drive, again, staying, say)`，`store.py:3078`）也改成同樣一次 `drive.folder_ids()`
    （送出前那一格只看 U；U ≤16 才走這條）。
  - **確認段 N ≥17**：`ids_after` 由那一份整庫 listing 的 `.ids` 來（`main` 的形狀），
    只有 listing 沒帶目錄項時才由 `_ids_of` 補一次 `--dirs-only`（`store.py:2131-2148`）。
    **送出前的 `ids_before` 不看 N、只看 U**（U ≤16 走上面那一次 `folder_ids()`；U ≥17 由送出前那份 listing 的 `.ids`）。
    因此 **`_ids_of` 不刪**：v3 §4／§8 的「PR-3 刪掉 `_ids_of`」在 v4 更正——它正是主 spec `:132`
    「listing 沒帶目錄 ID 時補一次」的那個函式，U ≥17 的送出前與 N ≥17 的確認仍需要它。
- 既有簽名不改：`store._listing_with_md5`、`drive.list_one`、`drive.folder_ids`、`_push_chunked`、
  `_push_session_md_only`、`publish.refuse`、`lease.gate` 全部照原樣；`upload_batch`／`push_outbox`
  的對外簽名不變。**v3**：`drive.list_one` 的**簽名與 `{檔名: md5}` 語意都不變**（`store.py:942`），只是回傳
  型別從 `dict` 換成它的子類 `_Files`，多一個 `.mtimes`；讀的一方一律用 `getattr(files, "mtimes", {})`，
  所以測試替身回普通 `dict`（例如 `monkeypatch.setattr(store.Drive, "list_one", lambda self, _u, **kw: {})`，
  `tests/unit/test_upload_batch.py:1523`）照舊成立、而且「沒有時間就保留」是安全的方向（C-2(b)）。
- `cache._can_skip_listing(paths, selected, staged, not_exist_upload)` 的**簽名不變**，語意改為 §2.1
  （`staged` 由「排除條件」變成「本輪已發布的候選」，逐筆在迴圈裡決定）；`cache.push` 的略過分支補上
  「在快照且不在 `left`」那一支。**v4**：`cache.DIRECTED_PUSH_MAX` 只剩別名（`= store.DIRECTED_BATCH_MAX`，
  值仍是 16）。**v5 更正**：D-68 的原文寫「`cache` 模組常數 16」（`decisions.md:131`），常數搬到 `store` 之後
  這句話就不再字面成立，要改成「`store.DIRECTED_BATCH_MAX`（`cache.DIRECTED_PUSH_MAX` 是別名）」——數字與理由
  不變，只是位置改名（附錄 B 的 D-68 那一列）。`_can_skip_listing` 判的是 `len(selected)`、讀的是 `store`
  那一個常數（單一來源；依賴方向 `cache → store`）。
- 模組各做什麼、不做什麼：
  - `cache.push`：決定「要不要整庫列表」與「這一筆要不要做 mirror push」；**不做**遠端狀態判讀（仍是 `store` 的）。
  - `store._upload_batch`：每一筆的遠端狀態由這一輪選定的來源取得（該階段 ≤16 逐筆定向、≥17 一次整庫，C-9）；**不做**「猜不到就上傳」的選擇（fail closed 不變）。
  - `store.Drive`：只負責把 rclone 的一種查法包成一個有意義的答案（`list_one`／`folder_ids`）。

---

## 5. SOLID 與該層級檢查

- **SRP**：`_update_state` 只回答「這一筆 update 的 copy 前狀態」；資料夾 ID 由既有的 `drive.folder_ids()`
  回答（一次問全部，不是每筆一個函式）；略過判斷仍在 `cache._can_skip_listing`＋逐筆守門，
  不擴張成「順便做遠端判讀」。**v3**：`_look_at` 只回答「這一次 look 看到什麼」，**上限由呼叫端決定**
  （`_directed_look`／`_confirmation_look` 各自一行），失敗的代價屬於呼叫端，不屬於 look 本身。
  **v4**：`directed_batch()` 只回答「這一階段要不要逐筆問」，不決定問什麼、也不碰 Drive；兩個分支的交會點是
  同一個 `_Listing`（`remote`，`store.py:3221-3224`）與同一個逐筆判讀迴圈（`store.py:3241-3384`），
  所以「選哪一支」不會各自長出一套 H1／#164／清理規則。**v5 措辭更正**：交會的是「**迴圈內**的判讀」不動；
  N ≥17 的 listing 失敗與 `sessions/` 不在要分成兩種判讀（`main` 的兩句話），那一段在迴圈**外**先寫進
  `unconfirmed`／一個同等的位置，迴圈本身不多一個 `if`（C-11(b)）。
- **OCP**：以新增函式與可選參數擴充，`upload_batch`／`push_outbox` 的呼叫端（`background.run`、`cache.push`、
  `remember`）不需修改。
- **LSP**：`_Look.files` 與 `drive.list_one(ulid)` 同為 `{檔名: md5}`（#799 §SOLID 的同一條）；
  **v3**：`list_one` 回 `_Files`（`dict` 子類）——`isinstance(x, dict)`、相等比較、`get`／`in` 全部照舊，
  讀時間的地方用 `getattr(..., "mtimes", {})`，所以任何「只保證 `dict`」的替身都仍然滿足這個介面
  （少了時間＝少刪，方向安全）；
  `drive.folder_ids()` 回的 `{ULID: ID}` 沿用現行語意：某一筆不在結果裡就是「拿不到 ID」，該筆 fail closed。
- **ISP**：`folder_ids()` 是既有函式，只有 update 回合呼叫；不需要 ID 的路徑（新 session 的確認、`--not-exist-upload`）
  不碰它。**v3**：只有確認階段呼叫 `confirm_look_timeout()`；sync 路徑讀不到這個變數、也不受它影響。
  **v4**：`confirm_look_timeout()` 只在確認段走逐筆那一支（N ≤16）被讀；確認段走整庫那一支（N ≥17）不看它，
  所以「確認 look 的上限」不會影響那一支的 300 秒整庫列表。**v5 更正**：混合回合（U ≤16、N ≥17）的
  送出前那 2U 次 look 仍是 `_confirmation_look`、仍會讀這個變數（租約那 U 次是 `_directed_look`，
  讀的是 10 秒那個）——「不看」只限確認段那一支（C-11(b)）。
  `DIRECTED_BATCH_MAX` 由兩個階段共用一個判斷函式，不是各自一個常數。
- **DIP**：`cache` 仍只透過 `store` 的函式談 Drive，不新增對 `Drive` 私有方法的依賴。
- 不符合處：`_upload_batch` 已經很長（`store.py:2914-...`），本設計會讓它在 update 前段多幾行分支。
  建議把「copy 前狀態」整段抽成 `_prepare_updates(...)`（C-4 的 PR 內完成），
  否則 SRP 會退步；這是實作時的必要條件，不是選項。

---

## 6. 給實作的可驗收介面契約

每條都以「輸入 → 輸出或錯誤」寫，且都能用假 rclone 的 `calls.log`／`copies.log` 驗（含呼叫次數）。
`整庫列表`＝argv 同時含 `lsjson` 與 `-R`；`定向查詢`＝`lsjson gdrive:sessions/<ULID> …`；
`一層列表`＝`lsjson gdrive:sessions --dirs-only`（沒有 `-R`；v2 起資料夾 ID 只從這裡拿）。

- **C-1（剛 import 與追加更新都不再列整庫；不多傳一次）**
  輸入：`store.stage`＋`store.remember` 一筆新 session（S1）或一筆 `update=True`（S2），接著 `cache.push(paths,[ulid],{})`。
  輸出：`(1, 0)`；`calls.log` 中 `cache.push` 自己**不再**產生整庫列表（S1、S2 都一樣）；
  `copies.log` 對該 ULID 只有**一**次 session.md 的 copy（不能像 §1.2 那樣出現第二次 39.5 MB）；
  雲端 session.md 的內容是剛送上去的那一版（不是 mirror 的舊版）。
  轉紅測試：`test_c1_import_path_no_whole_listing`、`test_c1_append_path_no_whole_listing_and_one_copy`。
- **C-1(h')（這一輪仍待送／有人正在比對 ⇒ 不上傳、同一句話）**
  輸入：`ulid` 在 `push_outbox` 的回傳集合裡，或逐筆判定時 `ulid in store.waiting_ulids(paths)`
  （含另一個行程剛把 `outbox/<ULID>` 改名成 `.done-`）。
  輸出：`push` 回 `(0, 1)`、stderr 有 `還沒上傳成功，仍在 outbox` 與 `agora-upload-failed agora:<ULID>`、
  Drive 的 session.md md5 不變、沒有 mirror push 的 copy。
  轉紅測試：`test_c1h_waiting_in_left_is_not_pushed`、`test_c1h_done_marker_is_not_pushed`。
- **C-1(b2)（沒有有效 id 的 push 不列整庫）**
  輸入：`cache.push(paths, ["bad-id"], {})`。輸出：不產生任何整庫列表（`listing` 沒有任何使用者），
  `(0, 1)` 與現行錯誤訊息不變。`_can_skip_listing` 本身仍回 `False`（#799 C-1(e) 的判斷契約不動）。
  轉紅測試：`test_c1b2_invalid_only_push_does_no_listing`。
- **C-2（N ≤16：確認改為逐筆定向，H1 判準不變；N ≥17 的形狀見 C-11）**
  輸入：一輪 copy 之後仍在 `entries` 的每一筆（新 session 與 update 都算），且 `len(entries) <= DIRECTED_BATCH_MAX`（C-9）。
  輸出：不再呼叫 `_listing_with_md5`；對每筆呼叫一次 `_confirmation_look(ulid)`（＝一次定向 look）；
  `session.md` 的 md5 與送出的快照相同才離開 outbox（不符則留在 outbox 並印現行那句話）；
  被別台改壞的檔案（假 rclone 在 copy 後竄改）仍留在 outbox。
  轉紅測試：`test_c2_confirmation_is_directed_and_keeps_md5_gate`（沿用
  `tests/unit/test_push_batch_788.py::test_push_selected_in_outbox_still_confirms_and_keeps_md5_mismatch` 的竄改手法）。
- **C-2(a)（N ≤16 的確認分支：確認 look 的上限是它自己的 60 秒，不是 sync 的 10 秒。v3 新增）**
  輸入：一筆新 session 的確認 look 花掉 3 秒才成功，且 `AGORA_LOOK_TIMEOUT_SECONDS=1`（sync 的上限故意調到很小）；
  另一組是 `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS=1` 配 3 秒的 look。
  輸出：前者**照樣確認成功**（離開 outbox、Drive 的 session.md 就是送上去的那一版、該回合
  `lsjson gdrive:sessions/<ULID>` 恰 **1** 次、沒有第二次 copy）；後者留在 outbox（`upload_batch` 回傳含它，
  對外的 failed 計數與 exit 碼走既有出口、不變）、印現行「…沒能確認，留在 outbox 下一輪再試…」那句（fail closed 不變）。
  `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS` 是壞值（`abc`／0／負數）時是**設定錯誤**：`StoreError` 往上拋
  （訊息指出變數名），**不是**「查不到」——與 `look_timeout()` 同一條規矩（D-41／J-2），而且它只在
  真的要做確認 look 時才讀（與 `AGORA_LOOK_TIMEOUT_SECONDS` 的「實際發出查詢時報錯」一致）。
  測試斷言 `pytest.raises(store.StoreError)`、訊息含變數名，而且 outbox 仍有那一筆（`upload_batch` 的 `finally`
  照樣寫完 `publish-results.jsonl`）。
  轉紅測試：`test_c2_slow_but_successful_look_still_confirms`、
  `test_c2_look_over_its_own_cap_waits`、`test_c2_bad_confirm_look_timeout_is_a_setting_error`。
  （3 秒的 look 用假 rclone 的 `FAKE_RCLONE_DELAY_MATCH=sessions/<ULID>` ＋ `FAKE_RCLONE_DELAY_SECONDS=3`，
  `tests/fakes/fake_rclone.py:98-101`；`FAKE_RCLONE_DELAY_COUNT=1` 只延遲那一次，不動 copy。）
- **C-2(b)（N ≤16 的確認分支：清理的時間來源是確認 look 帶回來的 ModTime；新 session 的回合也要清。v3 新增；N ≥17 見 C-11(c)）**
  輸入：不帶 `.update` 的一輪（新 session）在同一個 ULID 的 Drive 資料夾裡留著一個 7200 秒前的孤兒 `seg-0099-…`
  （`os.utime` 設舊，`tests/fakes/fake_rclone.py:33-35`），再跑一輪 `upload_batch`；以及同一個安排但孤兒只放了 1 秒。
  輸出：前者**在這一輪就被清掉**（`delete` 的 argv 含那個檔名，恰一次批次刪除），與 update 回合今天的行為相同；
  後者**不被刪**（在 `AGORA_RAW_ORPHAN_GRACE` 內）。`remote.mtimes` 來自這一輪的確認 look，
  **不再**來自 `again`（`store.py:3218-3221` 的註解要改成事實）；沒有時間的檔名一律保留（不猜）。
  新 session 的回合**沒有**前一版 manifest 的保護（`again` 是 `None`），與 `main` 相同——新 session 本來就沒有前一版。
  轉紅測試：`test_c2_new_session_round_cleans_an_old_orphan`、
  `test_c2_new_session_round_keeps_a_fresh_orphan`；既有的三條 update 回合清理測試
  （`test_cleanup_keeps_the_manifest_the_previous_one_and_anything_inside_the_grace_period`、
  `test_cleanup_does_not_trust_a_record_that_no_longer_matches_drive`、
  `test_upload_batch.py::test_obsolete_segments_are_cleaned_even_when_the_entry_still_holds_the_old_raw`）
  **不得修改**、必須保持綠。
- **C-2(c)（N ≤16 的確認分支：一筆的 look 失敗不擋其他筆。v3 補測試）**
  輸入：同一輪兩筆新 session，其中一筆的 `list_one` 拋 `StoreError`（替身只對那一個 ULID 失敗，另一筆走真的）。
  輸出：失敗那筆留在 outbox 並印「沒能確認」那句；**另一筆照常確認、離開 outbox**（不是整批 return、也不是中止迴圈）。
  轉紅測試：`test_c2_one_failed_look_does_not_stop_the_other_entry`（把失敗後 `break`、或整批
  `return sorted(set(left) | set(entries))` 都會紅）。
- **C-2(d)（N ≤16 的確認分支：資料夾不在與 md5 不符說不同的話。v3 新增，只改訊息）**
  輸入：確認 look 回「資料夾不在」（假 rclone 的 `FAKE_RCLONE_NOT_FOUND_RC=3`，`tests/fakes/fake_rclone.py:435-437`）。
  輸出：留在 outbox（fail closed，與今天相同），但訊息說明**資料夾不在 Drive 上**（可能是被刪、或整個
  `sessions/` 不在），不再借用「Drive 的 md5 與本機不符」那句（PR-2 引進的誤導；本條只改字，不改行為與 exit 碼）。
  轉紅測試：`test_c2_folder_absent_says_so`。
- **C-3（update 的資料夾 ID：U ≤16 用既有的 `drive.folder_ids()`，U ≥17 用整庫 listing 的 `.ids`；拿不到就等；不新增 `folder_id_of`）**
  輸入：一回合含 update（送出前一次、確認一次），假 rclone 分別回目錄 ID／完全不回
  （`FAKE_RCLONE_NO_DIR_ID=all`）。U＝這一輪的 update 筆數、N＝這一輪要確認的 `len(entries)`（U ≤ N）。
  **配方（低-7）**：先在**不設** `FAKE_RCLONE_NO_DIR_ID` 的情況下跑完一輪 push，讓 root folder ID bootstrap 好
  （第一次 push 的 `lsjson gdrive: --dirs-only` 要能回 `ID`；`store.py:884-888`）；之後才設變數。
  反過來（第一次 push 之前就設）會在 root bootstrap 撞 `KeyError: 'ID'`，整輪還沒開始。
  輸出：回 ID ⇒ 照 #164 做 before／after 比較（`I1 ≠ I2` 才進 `_recreated_by_us`）；**0** 次 `--stat`。
  分支與次數（C-9；PR-2＋PR-3 都落地之後；**送出前那一段看 U、確認那一段看 N**）：
  - **U ≤16、N ≤16**：一層列表恰 **2** 次（送出前 `ids_before`、確認 `ids_after` 各一次）、
    整庫列表 **0** 次；沒有 update 的回合（U=0）一層列表 0 次。
  - **U ≤16、N ≥17（混合）**：送出前 `ids_before` 那一次 `--dirs-only` 恰 **1** 次；確認的
    `ids_after` 由整庫 listing 的 `.ids` 來（listing 沒帶目錄項時補 **1** 次 `--dirs-only`）；整庫列表 **1** 次（確認）。
  - **U ≥17（此時 N ≥17）**：預設一層列表 **0** 次（ID 由整庫 listing 的 `.ids` 來）；listing 沒帶目錄項時，
    送出前與確認**各 1 次** `--dirs-only` 補查（`_ids_of`，`store.py:2131-2148`）；整庫列表 **3** 次（C-11、C-13）。
  送出前拿不到某筆 ID ⇒ 該筆留在 outbox、印現行「拿不到資料夾 ID，沒辦法偵測 copy 期間被刪，這筆更新留在
  outbox 等下一次」、**不上傳**；確認時拿不到 ⇒ 不當成功（留在 outbox，現行「確認時拿不到資料夾 ID…」那句）。
  `store.py` 不新增 `folder_id_of`；`tests/fakes/fake_rclone.py` 不改。
  轉紅測試：`test_c3_update_confirmation_uses_one_flat_listing`（PR-2 已落地，釘住確認那一次 `--dirs-only`；
  PR-3 之後同一條再釘住送出前那一次，整輪 2 次）、`test_c3_confirmation_without_ids_does_not_confirm`
  （N ≤16 fail closed；用既有的 `FAKE_RCLONE_NO_DIR_ID=all`，配方見上；§3.2.1 的探針已跑過這條路：
  拿不到 ID ⇒ 留在 outbox）、`test_c9_over_k_update_ids_come_from_the_listing`（U≥17：0 次一層、1 次補查）。
- **C-4（U ≤16 分支：copy 前的兩次整庫列表改為逐筆定向；`sessions/` 不在的歧義要分辨。U ≥17 見 C-13）**
  輸入：一筆 update，Drive 狀態分別是「資料夾在且有 session.md」「資料夾在但沒有 session.md」
  「資料夾不在、`sessions/` 在」「資料夾不在、`sessions/` 也不在」「look 失敗」。
  輸出（依序）：走原流程／走 `really_gone` 的孤兒結論（當成不在、rescue 成新 id）／rescue 成新 id／
  **不**rescue，照 N12 繼續（`_forget_folder_record`，copy 會建立 `sessions/` 與資料夾）／這一筆等下一輪；
  這一支全程**零**次整庫列表、恰 **1** 次一層列表（`ids_before`，與 C-3 的確認那一次合計 2 次）；
  `lease.json` 的存在判斷與現行一樣（有 `lease.json` 無 `session.md` ⇒ exit 8）。
  轉紅測試：`test_c4_update_states_without_whole_listing`（五種狀態各一）、`test_c4_no_sessions_root_is_not_a_delete`。
- **C-5（`--not-exist-upload` 與 K1 完全不動）**
  輸入：帶 `--not-exist-upload`（即使本機有 mirror session.md），或一個雲端沒有的 id（不帶旗標）。
  輸出：前者仍走整庫列表＋`_fresh_drive`／`_push_back`（與 `tests/unit/test_push_directed_list_789.py::test_c4_*` 同）；
  後者仍走 `_absent`（不復活、不計 failed）。本設計的 PR 不得改動 `cache.py:428-444` 與 `_push_back`。
  轉紅測試：沿用 #789 的 C-4／C-2 既有測試（不得修改其斷言）。
- **C-6（不新增「會覆寫雲端新版」的路徑，等價檢查鏈）**
  輸入：managed session（本機有 seen 標記）且雲端 session.md 比 outbox 的 base 新；
  以及 unmanaged 且雲端較新。輸出：managed ⇒ 不上傳、`exit 8`、`agora-lease-unverified`；
  unmanaged ⇒ 依現行 `lease._look` 的結論（`lease.py:193-194` 只用 `listed` 的 md5，不看它是整庫還是定向）；
  兩者在「整庫」與「定向」兩種來源下的 exit 碼、stderr 逐字相同。
  轉紅測試：`test_c6_cloud_newer_same_answer_directed_and_whole`（把同一情境分別用整庫與定向路徑跑，比對字串）。
- **C-7（對外介面與期限行為不變）**
  輸入：任意上述情境加上 `AGORA_PUSH_DEADLINE_SECONDS` 到期、或等鎖到期。
  輸出：exit 碼（0／2／7／8／11）、stderr marker（`agora-deadline push …`、`agora-remote-offline agora:<ULID> rc=<rc>`、
  `agora-upload-failed agora:<ULID>`、`agora-lease-unverified`）與 `README` 文字都不變；
  等鎖到期仍印持有者資訊（`upload_holder_snapshot`），**不**因為本設計而縮短或延長等待語意。
  轉紅測試：沿用 `test_push_directed_list_789.py::test_c6_external_interface_same_for_both_paths` 與
  `test_c7_*`，不得修改其斷言。
- **C-8（Drive 上 md5 已相同時不重傳 session.md）**
  輸入：mirror 一筆（無 outbox），Drive 的 session.md md5 與本機相同；與「不同」兩種。
  輸出：相同 ⇒ 沒有 copy（`copies.log` 對該 ULID 為空）、`push` 回 `(1, 0)`、結尾仍做一次定向確認；
  不同 ⇒ 仍 copy 一次並確認。段（`seg-*`）的去重行為不變。
  轉紅測試：`test_c8_same_md5_sends_no_bytes`、`test_c8_changed_md5_still_sends`。

### 6.1 v4 新增的契約：批次大小的分岔（C-9～C-13）

以下五條是 v4 的唯一新行為。C-9 是判準，C-10／C-11 是確認段的兩支，C-12 是這次複審低-1 的測試缺口（行為已對、沒有測試釘住），
C-13 是 PR-3 的同一條分岔。**C-2～C-4 的既有句子在 v4 只多一個前提「該階段走逐筆那一支」；v5 把「哪一段看哪個筆數」寫死在每一條**
（送出前看 update 筆數 U、確認看 `len(entries)` 的 N，C-9(c)、C-13）。

- **C-9（K 的來源與判準：單一常數、單一函式、算「這一階段要問的筆數」）**
  輸入：任意回合。
  輸出：
  (a) `store.DIRECTED_BATCH_MAX == 16`；`cache.DIRECTED_PUSH_MAX == store.DIRECTED_BATCH_MAX`（同一個值，`cache` 只留別名；
  `_can_skip_listing` 讀 `store` 的那一個）。不新增環境變數。
  (b) `store.directed_batch(n)` 就是 `n <= store.DIRECTED_BATCH_MAX`，**呼叫時**讀模組常數（測試可以把它調小驗邊界）：
  `directed_batch(0) is True`、`directed_batch(16) is True`、`directed_batch(17) is False`。
  (c) 確認段的 `count` 是那一輪**確認的 entries 數**：update 與新 session **合計**（不各給一個 quota），
  早退的不算（壞 entry、升級前舊格式、切段失敗），救援出來的 Y 算。**不是** `selected`，也不是本輪開始時的筆數。
  (d) `--not-exist-upload` 的 id **不進**這個計數：它們不經確認段（走 `_push_back` → `_push_chunked`／
  `_push_session_md_only` 自己的確認，C-5 不動）；帶旗標的 push 仍整庫列檔一次（`cache.py:383-385`），
  那一輪的 outbox entries 照 C-9(b) 決定自己的確認分支。
  轉紅測試：`test_c9_directed_batch_boundaries`、`test_c9_default_k_is_sixteen_and_shared_with_cache`、
  `test_c9_count_is_entries_not_selected`（一輪 3 筆 update ＋ 20 筆新 session：確認段走整庫，因為 N=23 > 16；
  同一輪送出前只問 U=3 筆 update ⇒ 走定向，C-13——整輪因此是 **W=1（確認）、L=2U=6（送出前；managed 的
  update 每筆再加 1 次租約 look，U=3 時共 9 次）、F=1（`ids_before`）**；這條同時釘住「兩段可以不同支」）。
  **這兩句各自被哪條測試釘住**：「旗標的 push 仍整庫列檔一次」是
  `tests/unit/test_push_directed_list_789.py::test_c4_not_exist_upload_uses_whole_listing_and_fresh_drive`
  （斷言恰 1 次整庫）；「旗標的 id 不進這個計數」是同一條 C-5 路徑的性質（它們根本不進 `entries`，
  走 `_push_back` 自己的確認），由 `test_c4_not_exist_upload_uses_whole_listing_and_fresh_drive` 守住。
  （同一個 C-5 路徑的 CLI 形式 `test_c4_directed_look_not_gone_still_refuses` 在 `main` 就因 argparse 的旗標位置
  而紅，見 §8「既有測試影響」最後一條；那不是行為的問題，但 PR-3 的驗收不要靠它。）
- **C-10（N ≤16 的確認分支＝PR-2 已落地的形狀，含等號邊界）**
  輸入：一輪恰好 `DIRECTED_BATCH_MAX` 筆新 session（16 筆；邊界用 `monkeypatch.setattr(store, "DIRECTED_BATCH_MAX", 2)`
  ＋ 2／3 筆做等價驗，不強迫每條測試都擺 17 個資料夾）。
  輸出：整庫列表 **0** 次、定向 look 恰 **N** 次、N 筆全部離開 outbox；`confirm_look_timeout()` 未設時回 **60**
  （不是 10）；清理的時間來源是 look 的 `.mtimes`（C-2(b) 的孤兒段測試）；一筆 look 失敗只留那一筆（C-2(c)）。
  **等號在這一支**：16 筆仍逐筆，17 筆才換支（C-11）。
  轉紅測試：`test_c9_at_k_entries_still_confirms_one_by_one`（把判準改成 `<` 就紅）、
  `test_c9_confirm_look_default_is_sixty`（把預設改成 5 就紅——複審低-5 的缺口）。
- **C-11（N ≥17 的確認分支：單次整庫列檔；ModTime 與 IDs 都由它來）**
  輸入：一輪 `DIRECTED_BATCH_MAX + 1` 筆（17 筆全為新 session）；另一輪 17 筆含 1 筆 update
  （做法：先把 1 筆上傳，再把它的新版與 16 筆新 session 一起放進 outbox——同一輪看到 17 筆 entry、U=1）。
  輸出：
  (a) **確認段**恰 **1** 次整庫列表（argv 同時含 `lsjson` 與 `-R`）、**0** 次定向 look；H1 判準不變
  （把其中一筆的 `session.md` 在 copy 後竄改 ⇒ 那一筆留在 outbox 並印現行那句，其餘 16 筆離開）。
  **整輪的定向 look 另計**：新 session 的回合（U=0）是 0 次，混合回合（U ≤16、N ≥17）是送出前的 **2U** 次
  （C-13；managed 的 update 每筆再加 1 次租約 look，共 **3U**）。
  (b) 失敗語意沿用 `main`：listing 失敗（rc≠0／輸出讀不懂）或 `sessions/` 不在 ⇒ **每一筆**都留在 outbox，
  措辭是 `main` 的兩句（「列不出 Drive 的檔案，…沒能確認，留在 outbox 下一輪再試：…」／
  「Drive 上沒有 sessions/ 可以確認，…留在 outbox」；`origin/main` 的 `src/agora/store.py:3146`／`:3150`，
  `d817-pr2` 的同一段在 `store.py:3257-3266`）。
  **確認段不看** `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`（設成壞值也不影響它）——60 秒是 look 的預算，不是 listing 的。
  **這三句都由 `test_c9_over_k_listing_failure_leaves_every_entry` 釘住**：同一條測資裡整庫失敗說第一句、
  `sessions/` 不在說第二句、`AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS=abc` 不被讀（斷言沒有任何訊息提到那個變數）。
  **但混合回合的送出前那 2U 次 look 是 `_confirmation_look`，仍會讀它**（C-13；租約那幾次是 `_directed_look`，
  讀的是 10 秒那個）：壞值在那裡照 C-2(a) 拋 `StoreError`。
  (c) 清理照常：`remote.mtimes` 由這份 listing 帶回（`list_sessions_with_ids` 已填 `.mtimes`，`store.py:931-932`），
  所以 **C-2(b)「每個確認成功的回合都清」不因分支改變**：N ≥17 的新 session 回合，7200 秒前的孤兒段在確認後被一次批次刪除，
  1 秒前的不刪。
  (d) update 的 `ids_after` 由 listing 的 `.ids`；`FAKE_RCLONE_NO_DIR_ID=1`（只讓整庫 listing 不帶目錄項）時恰
  **1** 次 `--dirs-only` 補查；補不到 ⇒ 那一筆留在 outbox、印現行那句（fail closed 不變）。
  (e) **整輪的整庫次數＝確認這 1 次 ＋ 送出前那一段自己的次數（C-13）**，不要再把兩段相加成一個常數：
  - 新 session 的回合（U=0）：整庫 **1** 次（確認）、定向 look **0** 次、一層列表 **0** 次。
  - 混合回合（U ≤16、N ≥17；上面「17 筆含 1 筆 update」就是）：整庫 **1** 次（確認）、定向 look **3U** 次
    （managed；存在檢查＋copy 前 2U，租約 U。unmanaged 是 2U，U=1 時 2／3 次）、一層列表 **1** 次
    （`ids_before`；listing 沒帶目錄項時 `ids_after` 再多 1 次補查）。
  - U ≥17 的回合（此時 N ≥17）：整庫 **3** 次（送出前 2 次＋確認 1 次）、定向 look **0** 次、一層列表 **0** 次
    （listing 沒帶目錄項時送出前與確認各 1 次補查）。
  轉紅測試：`test_c9_over_k_entries_uses_one_whole_listing`（拿掉分岔 ⇒ 17 次 look、0 次整庫 ⇒ 紅；U=0 的形狀）、
  混合回合（U=1、N=17）由 C-13 的 `test_c13_mixed_round_stages_differ` 釘住（PR-3 之後整輪 W=1／F=1／L=3，
  managed；§8.1 的 v6 探針量到的是 `d817-pr2` 的 W=3／F=0／L=1）、
  `test_c9_over_k_keeps_the_md5_gate`、`test_c9_over_k_listing_failure_leaves_every_entry`、
  `test_c9_over_k_round_cleans_an_old_orphan`（拿掉 `.mtimes` 的來源 ⇒ 不清 ⇒ 紅）、
  `test_c9_over_k_update_ids_come_from_the_listing`。
- **C-12（#744 C-5：`DeadlineExceeded` 必須穿過 look 與確認段；複審低-1 的缺口）**
  輸入：`drive.list_one` 拋 `store.DeadlineExceeded("…", op="確認列表")`（替身）；N ≥17 分支是 `list_sessions_with_ids` 拋。
  輸出：`_look_at` **原樣拋出**（不變成 `_Look(None, {}, e)`）；`_directed_look` 與 `_confirmation_look` 都一樣；
  `upload_batch` 原樣拋出 `DeadlineExceeded`（**不是**被當成 StoreError 的「連不上」），那一筆仍在 outbox，
  `publish-results.jsonl` 照 `finally` 寫完；N ≥17 分支的 `_listing_with_md5` 也原樣拋（`store.py:2159-2160`）。
  轉紅測試：`test_c12_look_at_lets_a_deadline_through`（parametrize 兩個 wrapper；把 `except DeadlineExceeded: raise`
  改成吞掉就紅）、`test_c12_deadline_in_confirmation_look_is_not_a_failed_look`（端到端；斷言型別與 `op`）。
- **C-13（PR-3 的同一條分岔：copy 前那兩次整庫列表）**
  輸入：一輪含 update 的回合，分別是「update 筆數 U ≤16」與「U ≥17」（等價驗可用 `monkeypatch` 把常數調成 2 ＋ 3 筆 update）。
  輸出：
  - **U ≤16**：copy 前那兩次整庫列表改成逐筆 look——每一筆 update 各 **2** 次 `_confirmation_look`（存在檢查、copy 前狀態），
    判讀與 C-4 的五種狀態完全相同；`ids_before` 用該回合**一次** `drive.folder_ids()`；送出前整庫 **0** 次。
    整輪的一層列表與 look 還要加確認段（C-2／C-11）：**N ≤16** 時是 look `2U＋N`、一層列表 **2**（送出前＋確認）；
    **N ≥17（混合）** 時是 look `2U`、一層列表 **1**（送出前）＋整庫 **1**（確認）。managed 的 update 每筆
    再加 1 次租約 look（送出前那一段的 `publish.refuse`）：所以 N ≤16 是 `3U＋N`、混合是 `3U`。一輪 1 筆
    update、N=1 ⇒ 定向 look 3 次（unmanaged；managed 4 次：2＋租約 1＋確認 1）。
  - **U ≥17**：兩次整庫列表**照舊**（L7 存在檢查、copy 前；`main` 的形狀），`ids_before` 由 listing 的 `.ids`
    （缺時 `_ids_of` 補一次 `--dirs-only`）；一層列表 **0** 次（上面的補查除外）；確認走 C-11（整庫 1 次）。
  - 判準與 C-9 同一個 `directed_batch()`；這一支的 `count` 是**這一輪的 update 筆數 U**（新 session 不需要問），
    與確認段看 N **互不相干**——同一輪可以送出前走定向、確認走整庫（C-9(c)、§10 第 15 條）。
  - `_ids_of` **保留**（U ≥17 與 C-11(d) 仍用它）；`store` 不新增 `folder_id_of`；假 rclone 不改。
  轉紅測試：`test_c13_updates_at_k_use_directed_looks`（U ≤16；N ≤16 時整輪一層列表 2 次）、
  `test_c13_updates_over_k_keep_the_two_whole_listings`、`test_c13_over_k_ids_fallback_is_one_flat_listing`
  （`FAKE_RCLONE_NO_DIR_ID=1`：整庫 listing 不帶目錄項 ⇒ 恰好 1 次補查，不是每筆一次）、
  `test_c13_mixed_round_stages_differ`（U=1、N=17：PR-3 之後送出前 2 次 look（managed 再加租約 1 次）、
  確認 1 次整庫、一層列表 1 次 ⇒ W=1／F=1／L=3；`d817-pr2` 的同一輪是 W=3／F=0／L=1，§8.1 的 v6 探針）。

---

## 7. ③ 等鎖與背景上傳持鎖：本設計解到哪裡、剩下的給誰

實測的持鎖者是 import 起的背景上傳（`background.run`，`src/agora/background.py:122-164`：拿鎖 → `store.push_outbox`
→ 收掉；`while` 迴圈在 outbox 還有東西時再來一輪）。一筆 update 的一輪在 **`main` 是 3 次整庫列表**（S3），
在 **`d817-pr2` 是 2 次整庫（送出前）＋1 次確認（N ≤16 逐筆 look）＋1 次一層列表**，managed 再加 1 次租約 look
（§8.1）。每次整庫上限 300 秒（`store.py:44`、`:652-668`）；實測「持鎖者存活 346 秒」正好是 `main` 的形狀。

- 定向化之後（C-2／C-3／C-4，**只在該階段筆數 ≤16 時**；否則見 C-11／C-13）：一筆 update 的回合（U=N=1）從 3 次整庫（最多 900 秒）降到
  3 次定向 look（unmanaged；managed 4 次，多一次租約 look。約 12～16 秒；每次的上限是 60 秒，
  最壞 3～4 × 60 秒，§9）**＋ 2 次一層列表**
  （送出前一次、確認一次；實測 53 秒／次 ⇒ 約 106 秒），合計**約 118～122 秒**（推論，未實測）。
  持鎖時間因此是「那 118～122 秒 ＋ copy 本身」（43 MB 約 180 秒，推論見 §9）。
  **大批次要分兩種**（v5 更正）：**U ≥17** 的 update 回合沒有這個改善，仍是 3 次整庫；**U ≤16、N ≥17 的混合回合**
  只改善送出前那兩次（2 次整庫 → 2U 次 look ＋ 1 次一層列表；managed 再加 U 次租約 look），
  確認仍是 1 次整庫 ⇒ 整輪 1 次整庫、約 **481～545 秒**（U=1、managed，推論；unmanaged 477～541），
  不是 3 次整庫、也不是「沒有改善」。兩者都是為了讓主 spec 的
  「固定幾次」對大批次原樣成立（v4 裁定），代價寫在 §10 第 14 條。
- 因此 `push` 的等待從「可能 900 秒以上」變成「約 118～122 秒 ＋ 持鎖者的 copy」。實測的 240 秒期限在
  「43 MB copy ≈180 秒 ＋ 118～122 秒」下**不會過**（推論），以 116 秒的 copy 算才剛好落在 234～238 秒的邊緣；
  這是 v1「會過」那句話被 w4 的探針推翻的部分（v1 假設目錄 ID 只要 4.1 秒級的 `--stat`，實際上是一層列表
  53 秒 ×2，而且 `--stat` 根本不回 ID）。細節與「誰該補」見 §9。
- 期限到了 `push` 仍照 C-7 回 exit 11 並印持有者——那是 #787 驗收第二句允許的「或在期限內明確回錯」，
  但 update 的「在期限內成功」這半邊本設計做不到（原因不是列表，是 39.5 MB 的整份重寫，§9、§10 第 8 條）。
- **不在本設計**：`push` 只等自己那一份（#787 工單「要做 3」的前半）。那要改鎖的粒度（per-session 鎖）
  或把背景每一輪切成小段並在段與段之間放鎖；前者牽動 `restore_done`／`.done-` 協定／`publish_results`，
  是 b 級設計，後者是 c 級，兩者都應另開單（建議 blocked-by 本設計的 PR-3）。
  本設計只提供一件事：讓持鎖者不再卡在 300 秒級的操作上。

---

## 8. PR 切分（每個都可獨立合、都是 d 級；順序＝價值／風險比）

| PR | 內容 | 契約 | 動到的檔案 | 預期整庫列表次數（S1／S2／S3） | 風險 |
|---|---|---|---|---|---|
| PR-1 | `cache.push` 略過判斷改讀「此刻的 outbox」，略過分支補「本輪已發布」；逐筆守門改用 `waiting_ulids`；無有效 id 不列 | C-1、C-1(h')、C-1(b2) | `cache.py`、`tests/unit/test_push_directed_list_789.py`（改 1 個既有測試） | 1／3／3 | 低（已用假 rclone 實跑驗證序列，§1.2） |
| PR-2 | 確認列依 C-9 分兩支：**N ≤16** 逐筆 `_confirmation_look`（md5＋ModTime，上限 60 秒，C-2(a)～(d)）；**N ≥17** 一次整庫列檔（md5＋`.mtimes`＋`.ids`，C-11）；update 的 `ids_after`：N ≤16 用 `drive.folder_ids()`（該回合一次）、N ≥17 用 listing 的 `.ids`（缺了才 `_ids_of` 補一次） | C-2、C-2(a)～(d)、C-3、C-6、**C-9、C-10、C-11、C-12** | `store.py`、`cache.py`（`DIRECTED_PUSH_MAX` 改成 `store.DIRECTED_BATCH_MAX` 的別名）、新測試檔、`README.md`（新變數一行；**不動假 rclone**） | N ≤16：0／2／2（整庫，PR-1 已在前面）＋ 0／1／1（一層）；N ≥17 見下方 v4 表 | 中（一層列表實測 53 秒／次，吃預算；確認 look 上限 60 秒見 §10 第 10 條；N ≥17 的 300 秒與邊界不對稱見 §10 第 13～14 條） |
| PR-3 | copy 前兩次整庫列表依 C-9 分兩支：**U ≤16** 改逐筆 look（每一筆 update 2 次 `_confirmation_look`）、`ids_before` 用一次 `drive.folder_ids()`；**U ≥17** 兩次整庫列檔照舊、`ids_before` 由 listing 的 `.ids`；`_prepare_updates` 抽出；`sessions/` 不在的歧義規則；**`_ids_of` 保留**（v4 更正：U ≥17 分支仍用它） | C-3、C-4、C-5、C-6、**C-9、C-13** | `store.py`、新測試檔 | U ≤16、N ≤16：0（整庫）＋ 0／2／2（一層）；U ≤16、N ≥17（混合）：1 次整庫（確認）＋1 次一層（送出前）＋3U 次 look（managed；2U＋租約 U）；U ≥17：0／3／3（整庫，含確認）＋0（一層） | 中高（`upload_batch` 最敏感的一段；U ≥17 分支等於不改行為，風險集中在 U ≤16） |
| PR-4 | 略過分支與 `_push_chunked`／`_push_session_md_only`：Drive md5 相同時不重傳 session.md | C-8 | `store.py`、新測試檔 | 0／0／0（只減 copy，不動列表） | 低 |

一層列表（`lsjson gdrive:sessions --dirs-only`）次數，只列有 update 的回合；沒有 update 的回合一律 0：

| 回合 | 現況 | PR-1 | ＋PR-2 | ＋PR-3 |
|---|---|---|---|---|
| S1 剛 import（無 update） | 0 | 0 | 0 | 0 |
| S2 追加（1 筆 update） | 0 | 0 | 1（確認） | 2（送出前＋確認） |
| S3 背景（1 筆 update） | 0 | 0 | 1（確認） | 2（送出前＋確認） |

**v4：批次大小的分岔（C-9）。** 上表是各階段 ≤16 筆的回合（S1～S3 都只有 1 筆，不受影響）；任一階段 ≥17 的回合走另一支，次數如下
（W＝整庫遞迴列表、L＝定向 look、F＝`--dirs-only` 一層列表；含 PR-2＋PR-3 都落地之後的形狀，U＝update 筆數、N＝確認筆數）：

| 回合 | W | L | F | 備註 |
|---|---|---|---|---|
| 新 session，N ≤16（S1） | 0 | 1 | 0 | `cache.push` 略過（PR-1）＋確認 1 次 look |
| 新 session，N ≥17 | 1 | 0 | 0 | 確認一次整庫（C-11）；**與 `main` 相同** |
| update，U ≤16、N ≤16（S2／S3） | 0 | 3U＋N（managed）／2U＋N（unmanaged） | 2（U>0） | 送出前 2U＋租約 U、確認 N；2 次一層列表 |
| update，U ≤16、N ≥17（混合） | 1 | 3U（managed）／2U（unmanaged） | 1 | 送出前 2U 次 look＋租約 U 次＋1 次一層列表（`ids_before`）；確認 1 次整庫；listing 沒帶目錄項時 `ids_after` 再多 1 次補查 |
| update，U ≥17（此時 N ≥17） | 3 | 0 | 0（listing 沒帶目錄項時最多 2） | 送出前 2 次＋確認 1 次整庫；**與 `main` 相同** |
| `--not-exist-upload` 的 push | 1（`cache.push` 自己）＋ 同一輪 outbox entries 自己的送出前段（有 update 時 W=2 或 2U 次 look，C-13） | N（確認）＋每個被復活的 id **2～3** 次＋同一輪 update 的租約 U 次 | 0＋同一輪有 update 時的 2（U ≤16） | 旗標的整庫列檔不動（C-5）。被復活的 id 走 `_push_back`（自己的 1 次 look）→ `_push_session_md_only`（用那份 look、再 1 次確認 look＝2 次）或 `_push_chunked`（自己 1 次 look ＋ 1 次確認 look＝3 次）；C-8 省 copy，**不省 look**。**這一列不含同一輪 outbox entries 自己的送出前段**：那些 entries 照 C-9(b)／C-13 走，有 update 時就是 2 次整庫（`d817-pr2`）或 2U 次 look＋1 次一層列表（PR-3 之後），managed 每筆再加 1 次租約 look——`W=1`、`F=0` 只在「同一輪沒有 outbox entry」時成立。 |

> 邊界不對稱（v6 重寫）：N=16、U=1 的 update 回合是「2 次一層列表（106 秒）＋18 次 look（≈74 秒；
> managed 19 次 ≈78 秒）＋copy ⇒ 約 296～360 秒（managed 300～364）」；N=17、U=1 的**混合**回合不是
> 「3 次整庫」，是「1 次整庫（≥300 秒）＋2 次 look（managed 3 次，≈12 秒）＋1 次一層列表（53 秒）＋copy
> ⇒ 約 **481～545 秒**（managed；unmanaged 477～541）」（§8.1 的 v6 探針＋§9 的推論）。只有 U ≥17 的回合才是
> 「3 次整庫（≥600～900 秒）」。次數是**保證**（主 spec 的「固定幾次」），秒數才是目的；這個不對稱是 v4
> 裁定的代價，寫在 §10 第 14 條，調 K 要一起改主 spec 的數字。

#### 8.1 v6 的本輪探針（假 rclone；`d817-pr2`＝`df2d89ff`：確認段的分岔已落地、PR-3 未實作）

隔離：`HOME`／`TMPDIR`／`AGORA_CONFIG`／`AGORA_CACHE_DIR`／`AGORA_STATE_DIR`／`AGORA_CODEX_HOME`／`AGORA_AGY_HOME`
都在自己建的暫存目錄，`FAKE_REMOTE` 指到同一個暫存目錄；執行前斷言 `Paths.from_env()` 的 config／cache／state 與
`HOME`、`TMPDIR` 都在其下（與 `tests/perf/measure_continue_mem.py` 同一寫法）。探針是**副本**
（`/tmp/opencode/787-v6-probe`，`rsync` 自 `df2d89ff`、不帶 `.git`／`.venv`）裡的一支 pytest 檔；計數是
`calls.log` 的 argv 原樣（`copy` 含段與 `session.md` 兩趟），原 worktree 沒改。完整輸出在
`MyAiStorage-team/ARCH-787-v6.md`。每一輪各自一個假 Drive：

```
d817-pr2（今天的程式；確認段已分岔）：
  16 筆新 session，同一輪：            whole(-R)=0  flat=0  looks=16  copies=2  total=20
  17 筆新 session，同一輪：            whole(-R)=1  flat=0  looks=0   copies=2  total=5
  1 筆 update（unmanaged）：           whole(-R)=2  flat=1  looks=1   copies=2  total=6
  1 筆 update（managed）：             whole(-R)=2  flat=1  looks=2   copies=2  total=7   ← 多的一次是租約 look
  U=1、N=17（混合，managed update）：  whole(-R)=3  flat=0  looks=1   copies=2  total=6
  U=N=16（managed）：                  whole(-R)=2  flat=1  looks=32  copies=2  total=37  （16 租約＋16 確認）

PR-3 的送出前那一段用「替身」量（PR-3 未實作；替身只在副本的探針裡）：把 `_listing_with_md5` 換成
「對每一筆 update 各做一次 `_confirmation_look`、回一個沒有 `.ids` 的 `_Listing`」，其餘全部走真的程式路徑
（`_ids_of` 因此真的打一次 `--dirs-only`）：
  U=N=16（managed）：                  whole(-R)=0  flat=2  looks=64  copies=2  total=68
      looks ＝ 送出前 2U=32 ＋ 租約 U=16 ＋ 確認 N=16；68 ＝ 3U＋N＋4，再加「最多 1 次批次刪除」＝ **69**
  U=N=2（managed，縮小版）：           whole(-R)=0  flat=2  looks=8   copies=2  total=12
      12 ＝ 3U＋N＋4（U=N=2），再加最多 1 次批次刪除 ＝ **13**
```

→ 兩個數字都對上 `3U＋N＋5`（managed）：U=N=16 ⇒ **69**、U=N=2 ⇒ 13；unmanaged 少掉租約那 U 次
（U=N=16 ⇒ 53）。`d817-pr2` 的混合回合是 **W=3／F=0／L=1**（managed；確認 1 次整庫、送出前 2 次整庫＋租約 1 次 look），
**PR-3 之後才是 W=1／F=1／L=3**（managed；2U＋租約＋確認）——後者是依 C-13／C-11 的推論，替身量的就是那一半。

同一支探針也確認了 C-11 資料來源的前提（假 rclone）：

- `list_sessions_with_ids()` 的 `.ids` 有 **17** 筆、`.mtimes` 有 17 個資料夾（N ≥17 分支的 ID 與時間**都**
  從這一份來，不需要新呼叫）；
- 它與 `folder_ids()` 對同一個 ULID 回**同一個** ID（`<名字>#<序號>`），所以「送出前從 listing 拿、確認從 listing 拿」與
  「兩邊都從 `--dirs-only` 拿」在 #164 的比較上等價（C-13 的跨支比較成立）；
- `FAKE_RCLONE_NO_DIR_ID=1`（只讓整庫 listing 不帶目錄項）的補查次數由
  `test_c9_over_k_update_ids_come_from_the_listing`（PR-2）與 `test_c13_over_k_ids_fallback_is_one_flat_listing`
  （PR-3）釘住，不必改假 rclone。

> 未量到（推論）：**U ≥17 的回合**（U=17、N=17）本輪沒跑（要先把 17 筆都上傳、再逐筆改）；它的 3 次整庫是
> `main` 的兩次＋確認一次，程式路徑與上面 U=N=16 的回合相同，差別只在筆數沒有觸發分岔。PR-3 落地時應補這個樣本。
> （U=1、N=17 的混合回合已在 v6 量到，見上面。）

- **已經落地的**：PR-1（`9549784c`）、PR-2（`a0453903`，含下面 v3／v4 的追加）、PR-4（`b3a01359`）都在
  `d817-pr2`；本設計剩下 **PR-3**（送出前那一段的分岔）。PR-1 單獨就把「剛 import」那條的 2 次整庫降到 1 次、
  把「追加」從 4 降到 3。
- **PR-2 的前提已經不需要探針**（v2）：真 Drive 探針由 w4 做完（唯讀），結論是 `--stat` 不回資料夾 ID
  （`MyAiStorage-team/W4-787-PROBE-MSG.txt:1`），所以 PR-2 改成用既有的 `drive.folder_ids()`，
  **不必等任何探針**、也不必改假 rclone。剩下的未驗只有「一層列表在 9,701 個 session 上是否穩定 53 秒級」
  （單一取樣），那是驗收門檻（PM 定），不是合併前提。
- PR-3 是本設計最大的一塊；若 PM 判它超出 d，切成 3a（存在／`lease.json`／`sessions/` 歧義）
  與 3b（`publish.refuse` 的 md5、段去重、`ids_before`）。
- **PR-2 的 v3 追加（已隨 `cf715e99` 落地；回應審查中-1、中-2 與低項）**：
  - `store.py`：`CONFIRM_LOOK_TIMEOUT_S`＋`confirm_look_timeout()`、`_look_at`／`_directed_look`／`_confirmation_look`
    三層、`_Files(dict)`＋`Drive.list_one` 多帶 `.mtimes`、`_Look.mtimes`、`remote.mtimes` 改讀確認的 look、
    確認階段的呼叫點改 `_confirmation_look`（C-2(a)(b)）。
  - `README.md`：設定段加一行 `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`（預設 60；新變數是公開介面，J-4 的先例）。
    這是設定說明，不是 C-7 說的 stderr marker／exit 碼，C-7 不變。
  - 測試：C-2(a) 三條、C-2(b) 兩條、C-2(c) 一條、C-2(d) 一條（名字見 §6）；
    另外把審查指出的三個測試缺口一起補掉（都是同一個 PR 的檔案）：
    `tests/unit/test_push_batch_788.py:77` 的 `<= 1` 改成 `== 1`（0 次也放行，釘不住 PR-2 的結論）；
    `tests/unit/test_push_confirm_directed_817.py:92` 的 `before = len(_calls(env))` 在那一輪**之前**，
    並有 `_confirm_stage` 把那一輪的呼叫計入（「0 次一層列表」不再只有註解）；
    `tests/unit/test_segment_write.py:886-895` 與 `tests/unit/test_deadline_review1_744.py:128-131` 的 docstring
    改成「這一輪停在資料夾 ID 的查詢」（假 rclone 的 `FAKE_RCLONE_OMIT` 連 `--dirs-only` 也濾，
    `tests/fakes/fake_rclone.py:443`、`:463`，與它自己的文件 `:19-23` 不一致——**fake 的行為不在本 PR 改**，
    見 §10 第 12 條）。
- **PR-2 的 v4 追加（已隨 `a0453903` 落地；回應複審中-1 與低-1～低-5）**：
  - `store.py`：新增 `DIRECTED_BATCH_MAX = 16` 與 `directed_batch(count)`（C-9）；確認段依它分兩支
    （N ≤16＝今天的逐筆 look；N ≥17＝一支 `_listing_with_md5`，C-11）；`remote` 仍是同一個 `_Listing`、
    **迴圈內**的逐筆判讀不動，N ≥17 的 listing 失敗／`sessions/` 不在另在**迴圈外**寫成 `main` 的兩種判讀
    （§5 SRP、C-11(b)）；N ≥17 的 `ids_after` 用 listing 的 `.ids`＋`_ids_of` 補查。
  - `cache.py`：`DIRECTED_PUSH_MAX = 16` 改成 `DIRECTED_PUSH_MAX = store.DIRECTED_BATCH_MAX`。**v5 更正**：
    D-68 的文字要跟著改（原文「`cache` 模組常數 16」→「`store.DIRECTED_BATCH_MAX`（`cache` 別名）」），
    數字與理由不變；不寫「照舊成立」。
  - 低-1（`_look_at` 的 `except DeadlineExceeded: raise`，`store.py:2253-2254` 沒有測試釘住）⇒ C-12 的兩條測試
    （`test_c12_look_at_lets_a_deadline_through`、`test_c12_deadline_in_confirmation_look_is_not_a_failed_look`）。
    這是**補測試、不改程式**；把它吞掉會讓 `cache.push` 把逾時當「連不上」（exit 2／7）而不是 exit 11。
  - 低-2（`tests/unit/test_push_directed_list_789.py:211-212` docstring 原本寫「3 次／0 次」）⇒ 已改成
    「整庫 2 次（送出前、copy 前）、定向 look 1 次（確認）」；斷言不動。
  - 低-3（`tests/unit/test_segment_write.py:912` 的失敗訊息說「停在 md5 檢查」）⇒ 改成「停在資料夾 ID 的查詢」；斷言不動。
  - 低-4（`tests/unit/test_push_confirm_directed_817.py:15-16` 的 module docstring 指向 v2）⇒ 指向 v4，並補上 C-9～C-13。
  - 低-5（沒有任何測試釘住預設 60）⇒ `test_c9_confirm_look_default_is_sixty`（未設變數時 `confirm_look_timeout() == 60`）。
  - **不併入 PR-2**：低-2／低-3／低-4 的假 rclone `FAKE_RCLONE_OMIT` 行為（只影響 `-R` 或也影響 `--dirs-only`）——
    那是另一組測試的語意變動，§10 第 12 條，另開 d 級單。
- 既有測試影響（PR-1／PR-2 已在 `d817-pr2` 處理；列在這裡是給 PR-3 對照，**PR-3 不得把它們改弱**）：
  - `tests/unit/test_push_directed_list_789.py::test_c1_staged_entry_is_published_once_and_not_pushed_again`
    （`:205-233`）——v4 寫的舊名 `test_c1_staged_entry_falls_back_to_whole_listing` 已隨 PR-1 改寫；現在斷言
    「整庫 2 次（`:229`；PR-3 之後是 0 次）、恰 1 次定向 look（確認，`:231`）、沒有第二次 copy、雲端是剛送上去的
    新版（`:233`）」。安全理由從「退回整庫才不會用舊版蓋掉新版」改成「本輪已發布 ⇒ 不做 mirror push」。
  - `tests/unit/test_push_directed_list_789.py::test_c1_mixed_fallback_conditions`（`:109-162`）的 (e)：
    C-1(b2) 之後 `cache.push(a, ["bad-id"], {})` 的整庫次數由 1 變 0（`:140-144`；`_can_skip_listing` 仍回 False）。
  - `tests/unit/test_push_batch_788.py::test_push_selected_in_outbox_still_confirms_and_keeps_md5_mismatch`
    （`:47-77`）：竄改手法沿用，確認已改為定向（C-2），斷言是 list_one 次數與 outbox 內容（`:76-77`）。
  - **v4**：`tests/unit/test_push_directed_list_789.py:153-162` 的 (f)（17 筆 mirror ⇒ `cache.push` 整庫 1 次）**不變**——
    那一輪的 17 筆全在 mirror、沒有 outbox entry，確認段不會跑。變的是「有 outbox entry、N ≥17 的 push 回合」：
    `cache.push` 的整庫 1 次 ＋ 確認的整庫 1 次 ＝ 2 次（v4 當時的樹；`d817-pr2` 的 `cache.push` 自己已是 0 次，
    §8.1。`main` 的 S1 也是 2 次），由
    `test_c9_count_is_entries_not_selected` 與 `test_c9_over_k_entries_uses_one_whole_listing` 的形狀釘住；
    不得把 (f) 的斷言改成 2（它沒有 entry）。
  - **v4**：`tests/unit/test_push_confirm_directed_817.py` 在 PR-2 之前的 **12 條**（複審低-2 核到 12 個 `def test_`；
    v4 寫 11 是錯的）**全部在 N ≤16**（1～2 筆），斷言沒改；`a0453903` 在**同一個檔**新增 C-9～C-12 的 12 條
    （C-13 留給 PR-3），現在共 **24 條**，`_whole`／`_looks`／`_flat`／`_confirm_stage` 四個 helper 沿用。
  - **v7（第三輪複審中-1）：`tests/unit/test_background_list_hang_785.py`（#785 的「列表卡住就終止並放鎖」）
    不是「不受影響」，C-13 落地後它一定紅**——v6 這一行寫錯，更正如下。它今天把卡住掛在**送出前那次存在檢查**的
    整庫列表上（`store.py:2960`）：本輪用一個只記 `store._listing_with_md5` 呼叫端行號的臨時探針跑整個檔，那一條的
    順序是 `_upload_batch:2960=error`（卡住、逾時、被殺）→ `_upload_batch:2960=ok`、`_upload_batch:3024=ok`（重送那一輪）。
    C-13 的 U ≤16 分支把送出前這兩次整庫列表整個拿掉 ⇒ 那一輪不再有 `-R` ⇒ `seen` 是空的 ⇒
    `assert seen and seen[0][1] == 300`（`:76`）必紅，而它守的是 #785 這個真實事故（列表卡住要終止、放鎖、下一輪重送成功）。
    **PR-3 要怎麼保持語意（建議採用第 2 條）**：
    1. 那一輪做成 **U ≥17**（17 筆 update）：送出前那兩次整庫列表在 U ≥17 照舊（C-13 的 U ≥17 分支），卡住點仍是 `2960`；
       代價是要鋪 17 筆 update。
    2. 那一輪做成 **N ≥17**（17 筆新 session，不需要 update）：卡住落在**確認那一次整庫列表**（C-11、`store.py:3227`），
       它一樣是 `_listing_with_md5`、上限一樣是 `RCLONE_LIST_TIMEOUT`（300 秒），而 >K 的確認在 PR-3 之後**仍然是整庫**。
       本輪用同一組替身（`ControlledPopen`＋`FAKE_RCLONE_DELAY_MATCH`／`FAKE_RCLONE_SPAWN_CHILD`）把這個形狀寫成
       臨時探針跑過：`1 passed in 2.08s`，探針顯示卡住的呼叫點是 `_upload_batch:3227`；#785 的三件事
       （子行程被殺、鎖放掉、下一輪重送成功）一條沒少。
    **不可以**把 `-R` 換成定向 look：那是一支 `lsjson`，但上限變成 `look_timeout()` 的 10 秒（確認 look 是 60 秒），
    `seen[0][1] == 300` 就不再是同一件事，等於把 #785 守的對象換掉。
  - **v7／中-1：PR-3（C-13）會連動的測試清單（`檔案::測試名`；數字是本輪在 `d817-pr2` 實跑的斷言值）**
    （**v8**：第四輪複審中-1／低-1／低-2 補列：兩條 `Counter` pin、`:1698` 的 `looks == [ulid]`、三條「第 1 次
    `list_one` 就是確認」的替身、`folder_ids` 替身掛錯測試的更正、`test_t11` 的訊息）。
    C-13 把 U ≤16 的「送出前那兩次整庫列表」換成逐筆 look、`ids_before` 換成該回合一次 `drive.folder_ids()`
    （§6 C-3／C-4／C-13），所以整庫次數、look 次數、`--dirs-only` 次數與「哪一個呼叫失敗」會一起變。
    **一律改數字或改注入點，不刪測試、不把 `==` 放寬成 `>=`**。
    **本清單是 PR-3 動工前的估計（部分為推論）；PR-3 實作者要在動工時對全 `tests/unit` 實跑一次整庫／`lsjson`
    計數斷言（grep＋整檔跑），以實跑為準回補本節。**
    - 整庫 `2` → `0`、定向 look `1` → `3`（U=1、N=1：存在檢查＋copy 前＋確認）：
      `tests/unit/test_push_directed_list_789.py::test_c1_staged_entry_is_published_once_and_not_pushed_again`（`:229`／`:231`）、
      `tests/unit/test_push_outbox_directed_787.py::test_c1_append_path_no_whole_listing_and_one_copy`（`:100`／`:102`）、
      `tests/unit/test_push_confirm_directed_817.py::test_c2_confirmation_is_directed_and_keeps_md5_gate`（`:99`／`:100`）、
      `::test_c3_confirmation_without_ids_does_not_confirm`（`:152`／`:153`；**先把它的 `folder_ids` 替身改成
      只在第二次失敗**才成立，見下面「`folder_ids` 替身」那一條）、
      `tests/unit/test_upload_batch.py::test_a_confirmation_that_loses_a_file_is_not_a_deletion`（`:1698`
      `looks == [ulid]`；與下面 `:1859` 是同一個斷言的同形測試，今天卻被 `:1009` 的保綠 blanket 蓋住——它的 spy
      套在 `Drive.list_one` 上，PR-3 的兩個送出前 look 也會被數到，所以這一條是必紅，不是「只需保綠」）。
    - 一層列表 `1` → `2`（送出前 `ids_before` 也改走 `folder_ids()`；與 C-3 的「整輪 2 次」一致）、同一條的整庫 `2` → `0`：
      `tests/unit/test_push_confirm_directed_817.py::test_c3_update_confirmation_uses_one_flat_listing`（`:126`／`:127`）。
    - **`folder_ids` 替身要改成「只在第二次失敗」**：今天「每次都失敗」的替身**不在**上一條（那一條用的是真的
      `folder_ids()` 加假 rclone），而在同一檔的 `test_c3_confirmation_without_ids_does_not_confirm`（`:141-144`：
      `def unreadable(self): raise store.StoreError("--dirs-only 讀不懂")` ＋
      `monkeypatch.setattr(store.Drive, "folder_ids", unreadable)`）。PR-3 之後送出前的 `ids_before` 也會呼叫
      `folder_ids()`，always-raise 會**停在送出前**（`store.py:3081`「拿不到資料夾 ID，沒辦法偵測 copy 期間被刪」，
      只會有 2 次 look、也不會出現它斷言的「確認時拿不到資料夾 ID」），根本到不了確認。要像
      `test_unreadable_listing_633.py::test_t11b…` 那樣把失敗限定在**第二次**（`nth=2`），`:152`／`:153` 的 3 次 look
      才成立。（推論；PR-3 未實作。）
    - **精確計數 pin（釘整個 `Counter`，四類一起變）**：兩條的註解自己就寫了那 2 次 `full` 是 PR-3 的
      （`test_recover_only_608.py:258-259`「2 full (the two pre-copy listings of the finished update, PR-3's)」、
      `test_recover_pending_608.py:110-113` 同義）。C-13 之後那幾輪每筆 U=1 ⇒ 送出前 0 次整庫、兩個送出前 look、
      `ids_before` 多一次一層列表：
      `tests/unit/test_recover_only_608.py::test_t10_search_with_other_pending_records`（`:261`
      `Counter({"full": 10, "directed": 10, "flat": 5, "other": 10})`；推論：每筆 `full` 2 → 0、定向 look 2 → 4、
      `flat` 1 → 2，整個 Counter 變成 `full 0／directed 20／flat 10／other 10`）、
      `tests/unit/test_recover_pending_608.py::test_b_target_has_its_own_pending_first_open`（`:114`
      `Counter({"full": 2, "directed": 3, "flat": 1, "other": 2})`；推論：那 2 次整庫（`store.py:2960`／`:3024`）
      換成 2 次 look ⇒ `full` 0、定向 look 5（`:111-113` 的那三次＋兩個送出前 look）、
      `flat` 2（`ids_before`＋確認）、`other` 2 不變）。
    - **以「第 1 次 `list_one` 就是確認」定位的三條替身**（依 C-4／C-13 與現行程式的**推論**，PR-3 未實作、沒有實跑紅燈）：
      C-13 之後 U ≤16 的回合會先有「存在檢查」與「copy 前」兩次 look，第 1 次不再是確認；這些替身會把空／失敗／rc=3
      注入到錯的呼叫，斷言（`left == [ulid]`、「直接查是空的」／「直接查也失敗」／「矛盾」）落到別的路徑——
      **要改 `nth=3` 或改注入點，不能只留在保綠 blanket**：
      `tests/unit/test_upload_batch.py::test_an_id_change_with_an_empty_directed_look_does_not_purge`
      （`:1732-1759`，替身在 `:1743-1747`「the confirmation is the round's first directed look」）、
      `::test_an_id_change_with_a_failed_directed_look_does_not_purge`（`:1762-1789`，`:1772-1778`「call 1 is the
      confirmation」）、`::test_an_id_change_with_a_not_found_look_waits_for_the_next_round`（`:1791-1817`，
      替身在 `:1801-1807`「call 1 is the confirmation」）。
    - `tests/unit/test_lease_publish_695.py::test_an_ordinary_update_round_looks_only_to_confirm`（`:410`）與
      `tests/unit/test_upload_batch.py::test_a_normal_update_round_confirms_with_one_directed_look`（`:1859`）的
      `looks == [ulid]` → 3 次（同樣是存在檢查＋copy 前＋確認）；要改的是「一輪有幾次 look」，不是把間諜只留在確認段。
    - **注入點消失（今天的紅燈靠送出前那兩張整庫列表失敗／讀不懂）**：`store.py:2960` 的 `FAKE_RCLONE_FAIL=lsjson`
      與 `_reply(..., match=…)` 要改成「這一輪的定向 look 失敗／說不在」的替身：
      `tests/unit/test_unreadable_listing_633.py::test_t9_first_listing_unreadable_keeps_the_update_and_sends_nothing`、
      `::test_t9_second_listing_unreadable_keeps_the_update`、
      `tests/unit/test_undecodable_reply_634.py::test_t11_c11_upload_batch_keeps_the_update_and_confirms_nothing`、
      `tests/unit/test_lease_publish_695.py::test_an_offline_round_with_a_mark_is_refused_and_without_one_only_waits`、
      `tests/unit/test_lease_exit_695.py::test_an_offline_save_with_a_mark_exits_8_and_says_so`、
      `::test_an_offline_save_without_a_mark_is_the_existing_wait_exit_3`、
      `::test_an_offline_push_of_a_staged_update_with_a_mark_exits_8_through_main`、
      `tests/unit/test_push_stderr_792.py::test_push_outbox_listing_failure_is_not_re_listed_and_prints_upload_failed`、
      `tests/unit/test_upload_batch.py::test_a_listing_that_exits_non_zero_makes_no_deletion_call`、
      `tests/unit/test_cli_sync.py::test_an_offline_deletion_is_adopted_once_the_uploader_frees_it`。
      它們守的判準（看不到 ≠ 不在、fail closed、exit 8／3、不 purge）**不變**，換的只是「哪一個呼叫失敗」；
      「列不出 Drive 的檔案，N 筆更新留在 outbox」那句今天是講整庫列表，改走 look 之後要有對應的說法（C-4 的五種狀態）。
    - **訊息本身會變**（低-2，推論；不是計數斷言，grep 抓不到）：
      `tests/unit/test_unreadable_listing_633.py::test_t11_folder_ids_unreadable_before_the_copies_fails_closed`
      （`:335-348`）的 `:347` 釘「補查資料夾 ID 失敗」，那是 `_ids_of` 的字（`store.py:2144`），靠 `:338` 的
      `_reply(..., match=DIRS_ONLY, nth=1)` 讓送出前那次 `--dirs-only` 失敗。C-13 把送出前的 `ids_before` 改成直接
      `drive.folder_ids()`（§6 C-13），這條路徑上就沒有 `_ids_of` 的「補查」那句（PR-2 的 ≤K 用字已經是
      「讀資料夾 ID 失敗」，`store.py:3290`），重鋪時要看它變成哪一句（大概是 `store.py:3081` 的「拿不到資料夾 ID」）。
      同檔的 `test_t11b_folder_ids_unreadable_at_confirmation_keeps_the_update`（`:354` 的 `nth=2`）在 PR-3 之後
      「送出前 1 次＋確認 1 次」剛好還是第二次，但要一起核它失敗的仍是確認那一次。
    - **前提消失、要重新表達（今天用 `FAKE_RCLONE_OMIT` 讓整庫列表漏掉活著的資料夾）**：C-13 之後送出前沒有整庫列表，
      「列表漏了它」不再是可能的形狀，必須改由 look 表達（`FAKE_RCLONE_FAIL=<ulid>`、rc=3、空回覆；同形狀的既有測試見
      `test_a_directed_look_that_comes_back_empty_waits`、`test_a_directed_look_that_says_rc3_is_a_deletion`）：
      `tests/unit/test_upload_batch.py::test_a_listing_that_misses_a_live_update_waits_instead_of_rescuing`、
      `::test_a_recheck_that_misses_a_live_update_waits_instead_of_rescuing`、
      `::test_a_listing_that_misses_a_deleted_update_still_rescues`、
      `::test_an_update_deleted_between_the_listing_and_the_copy_is_rescued_not_sent`、
      `::test_an_update_round_decides_from_a_late_listing`、
      `::test_an_update_someone_else_deleted_is_saved_as_a_new_session`、
      `::test_a_listing_that_hides_session_md_waits_when_the_look_sees_it`、
      `::test_an_unreadable_look_on_the_first_check_keeps_the_rest_going`、
      `::test_an_unreadable_look_on_the_second_check_keeps_the_rest_going`、
      `tests/unit/test_segment_write.py::test_confirmation_listing_that_loses_the_folder_does_not_revive_a_purged_session`
      （今天已經停在資料夾 ID 查詢，見低-2；PR-3 之後換成 look／`folder_ids` 的組合，重鋪時一起看「下一輪不復活」那半）、
      `::test_a_vanished_sessions_folder_must_not_make_the_recovery_look_like_a_purge`。
    - **只需保綠、不得改弱**（同一個探針量到：下列每一條的 update 迴圈都在 `2960`／`3024` 各走一次，但沒有斷言那兩次的次數）：
      `tests/unit/test_upload_batch.py`（其餘 update 迴圈；**不含** `:1698` 與 `:1732`／`:1762`／`:1791`——
      那四條有精確次數或不靠次數的注入點，見上）、`tests/unit/test_lease_publish_695.py`、
      `tests/unit/test_segment_write.py`、`tests/unit/test_segment_incremental.py`（全檔）、`tests/unit/test_cli_sync.py`、
      `tests/unit/test_folder_id_edges.py`（6 條）、`tests/unit/test_writes_final.py`（4 條）、
      `tests/unit/test_unmanaged_same_as_main_695.py`（4 條）、`tests/unit/test_push_stderr_792.py`（其餘）、
      `tests/unit/test_lease_exit_695.py`（其餘）、`tests/unit/test_push_confirm_directed_817.py` 的 C-6／C-9
      （`_confirm_stage` 只數確認段，不受影響）、
      `tests/unit/test_deadline_review1_744.py::test_purge_of_our_own_recreated_folder_lets_the_deadline_through`、
      `::test_purge_across_rounds_lets_the_deadline_through`、
      `tests/unit/test_push_deadline_777.py::test_selected_deleted_update_rescue_does_not_touch_other_entry`、
      `tests/unit/test_claude_fingerprint_779.py::test_c9_reexport_stale_base_rejected`、
      `tests/unit/test_store.py::test_the_marker_is_in_the_entry_before_it_is_swapped_in`（Drive 沒有 `sessions/`：C-4 的一種狀態）。
      `tests/unit/test_upload_batch.py::test_a_listing_without_directory_ids_falls_back_to_dirs_only` 的 `dirs_only == 2`
      在 PR-3 之後**剛好不變**（送出前 1 次 `folder_ids()`＋確認 1 次），但理由變了，要一起核。
  - **v7／低-5：上面那段「本輪在副本實跑（`d817-pr2`）…41 passed／3 failed」作廢**（第三輪複審重現不出來；
    本輪重跑也一樣）。`d817-pr2`（head `9db4b2e9`＋只改字的本 PR）原樣輸出：
    ```
    $ uv run pytest tests/unit/test_push_confirm_directed_817.py tests/unit/test_push_batch_788.py \
        tests/unit/test_background_list_hang_785.py tests/unit/test_push_directed_list_789.py
    44 passed in 22.41s
    ```
    也就是 **44 passed／0 failed**。其中 `test_push_directed_list_789.py` 的 CLI 形式
    （`cli.main(["push", "session", "--not-exist-upload", <id>])`，`:390`／`:403`／`:420`，同一個測試
    `test_c4_directed_look_not_gone_still_refuses`）在本輪**是綠的**（單跑 `-k c4_directed_look_not_gone`：`1 passed`），
    所以「3 條紅／本機 `main` 也一樣紅／另開 d 級單」這一段**不成立**，不再當 PR-3 的紅燈基線；
    「本機 `main`（`fcc1d2db`）也一樣紅」本輪沒有重驗（沒有 switch 到 `main`），不要沿用。
    `test_segment_write.py`＋`test_upload_batch.py` 的 **148 passed** 本輪重跑仍成立（C-2(b) 那三條清理測試在裡面）。

---

## 9. 預期成效（含推論標記）

基準數字取自既有量測，不是本次實測：

- 整庫遞迴列表：>300 秒（w4 實測，`W4-787-MEASURE-MSG.txt:9`，只知 >300）；單一 session 定向列表 4.1 秒（同處）；
  只列第一層 53 秒（同處）。**推論**：`RCLONE_LIST_TIMEOUT=300`（`store.py:44`）就是每次整庫列表的下限成本，
  所以 S2 的 4 次列表在該環境是「4 × 300 秒起」。
- **v2 新增**：一層 `--dirs-only`（就是 `folder_ids()`）53 秒（同上，單一取樣）；
  同一支一層列表加 `--fast-list --max-depth 1` 反而約 **2 分鐘**（`W4-787-PROBE-MSG.txt:1`）；
  `--stat` 44～60 秒**且資料夾項沒有 `ID`**（同檔）。
- 首次 push（43 MB）：修前 125.1 秒、修後 240.2 秒 rc=11（`W4-787-MEASURE-MSG.txt:6`）。追加 2 行：修前 140.0 秒、
  修後 240.1 秒 rc=11（:7）。
- **推論**：43 MB 從 125 秒（舊版）反推有效傳輸約 340 KB/s；所以 39.5 MB 的 session.md 一次重傳 ≈116 秒、
  43 MB ≈126 秒。「218.8 秒」（#787 本文）與「125 秒首次 push」的差，最可能是**同一份內容被送了兩次**
  （import 那一趟 ＋ push 的 mirror 那一趟，§1.1 S4）再加列表；這與 w4 觀察到的「同一份 43 MB 其實由
  import 起的背景上傳在約 180 秒後發布成功」一致。**這是推論，未實測**；PR-4（`b3a01359`）已落地但還沒量，
量測要直接比較
  「push 同一個已在雲端的 session」的秒數與 `copies.log`。
- 定向化後的呼叫數（推論，定向查詢以 4.1 秒／次、一層列表以 53 秒／次計）：
  - S1 剛 import（無 update）：整庫 0、一層 0；定向 look 1～2 次 ＋ 確認 1 次 ⇒ 約 8～12 秒 ＋ copy 43 MB
    ⇒ 以推論的 126 秒到 w4 看到的 180 秒估，**134～192 秒，240 秒內**（餘裕 48～106 秒）。
  - S2 追加 2 行（1 筆 update）：整庫 0、一層 **2**（送出前 53 ＋ 確認 53 = 106 秒）＋ 定向 look 3～4 次
    （12～16 秒）＋ copy 39.5 MB（推論 116～180 秒）⇒ **234～302 秒**。
    **推論結論：在這台 Drive 上過不了 240 秒**；只有「copy 剛好 116 秒」那一端才勉強在邊緣。
  - S3 背景上傳（1 筆 update）：同 S2 ⇒ 持鎖時間由「300 秒 ×3 起」降到「copy ＋ 約 118～122 秒」，
    前景 push 的等待因此仍可能回 exit 11（等待語意與 C-7 不變）。
  - 一個 update 積壓的回合（**v5／v6：送出前看 U、確認看 N，兩段可以不同支**）：
    - **U ≤16、N ≤16**：一層列表仍是 2 次（不分 N）；look 是 3U＋N 次（managed；U=N 時 4N。unmanaged 是
      2U＋N、U=N 時 3N；推論）；N=16 時 managed 64 次 × 4.1 秒 ≈ 262 秒（unmanaged 48 次 ≈ 197 秒）
      ＋ copy ⇒ 超過單次 push 期限但不影響其他命令的結果（每筆獨立、fail closed）；這是 §7 建議另開單的背景分段動機。
    - **U ≤16、N ≥17（混合）**：送出前 3U 次 look（managed；2U＋租約 U）＋ 1 次一層列表（53 秒）、
      確認 1 次整庫（≥300 秒）。U=1 時約 300＋12＋53＋copy（116～180）⇒ **481～545 秒**（managed；
      unmanaged 477～541）；U=16、N=17 時約 48 次 look（managed，≈197 秒；unmanaged 32 次 ≈131 秒）
      ＋53＋300＋copy ⇒ 約 666～730 秒（unmanaged 600～664）。**這一支不是「沒有改善」**：整庫由 `main` 的
      3 次降到 1 次（送出前那兩次換成 look）。
    - **U ≥17（此時 N ≥17）**：3 次整庫 ⇒ 與 `main` 同一個量級（≥600～900 秒），一層列表 0 次。
      **v4 沒有改善這一支**，這是「主 spec 的固定幾次對大批次不變」的代價（§10 第 14 條）；
      要改善只有兩條路：調大 K（改 code ＋改主 spec 的數字）或改格式（§9.1 第 1 條）。
- **v3：確認 look 的上限從 10 秒改成 60 秒（C-2(a)）**。正常情況的期望值不變（實測 4.1 秒，遠低於兩個上限），
  變的是**慢但成功**的那一端：4.1～60 秒之間成功的 look 現在會確認（舊上限下會判「沒能確認」而下一輪重送 39.5 MB）；
  **最壞**情況多花的是 60 秒 × 這一輪要確認的筆數（只有真的卡住時才發生；有期限的前景 push 仍被
  `AGORA_PUSH_DEADLINE_SECONDS` 與 `drive.check_deadline` 夾住，§9.1 的估計不受影響）。
  背景上傳器沒有期限（`background.py:132`），所以那 60 秒 × N 是它持鎖上限的一部分——這是刻意用
  「有上限但寬一點」換「不重送」。要誠實記下方向：**卡住的 look 在最壞情況下的持鎖時間是舊上限的 6 倍**
  （10 秒 × N → 60 秒 × N）；判準是「卡住的 look 是 Drive 壞天氣（少數），重送 39.5 MB 是每次慢一點就發生」，
  如果實測發現卡住的 look 比預期常見，先調 `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`，不改 code。

### 9.1 #787 在 9,701 個 session 的環境到底能不能在期限內成功（v2 的答案）

- **首次 push（S1，新 session）：可以。** PR-1＋PR-2＋PR-3 之後整庫 0 次、一層 0 次，只剩 1～2 次定向 look
  與 copy；推論 134～192 秒。這是本設計真正兌現的部分（`main` 在該環境是 2 次整庫 = 600 秒起，或卡在
  持鎖者的整庫列表；`d817-pr2` 的 S1 已經是 0 次整庫、1 次 look）。
- **update（S2／S3）：不行，而且卡住的不是列表，是 39.5 MB 的整份重寫。** 兩次**必要**的一層列表
  （主 spec `local-first-writes:132` 要的送出前／確認各一次）就已經 106 秒，加上推論 116～180 秒的 copy
  是 234～302 秒；就算把列表全部拿掉，180 秒的 copy 加起來也只到約 192 秒——剩不到 50 秒的餘裕，
  任何一次 Drive 慢下來就爆。**「只加幾行也要跟首次一樣久」的根因在格式（`session.md` 整份替換），
  不在列表**（#787 要做 3 的後半、本設計 §10 第 6 條）。
- 因此需要的後續（本設計不做，交 PM 排）：
  1. **（b 級，需本人同意）`session.md` 的增量／append-only 格式**：把 update 重送的位元組從 39.5 MB 降下來。
     這是唯一能讓 S2 穩進 240 秒的路；沒有它，PR-3 之後 update 仍會在期限邊緣徘徊。
  2. **（c 級，需改主 spec 與本人）把確認時的資料夾 ID 檢查移出 push 路徑**（例如延到下一次有 ID 的列檔再判），
     可再省 53 秒；但那是改 `local-first-writes:55`／`:132` 的**保證**，不是 d 級可以自行決定的事。
  3. **（d 級）`folder_ids()` 自己的 timeout，且不要加 `--fast-list`**（本機實測 fast-list 版約 2 分鐘），
     並在診斷裡寫明它隨 session 數線性成長；它現在吃的是 `RCLONE_LIST_TIMEOUT=300`（`store.py:44`）。
  4. **（PM 決定）240 秒期限與「update 也要在期限內成功」是否都要維持**：兩者同時要，只有第 1 條可行；
     若允許 update 走「在期限內明確回錯」，本設計的 PR-3 已經把它從 900 秒級降到 118～122 秒＋copy。

**v5／v6：上面全部是「各階段筆數 ≤16」的回合。** 超過 16 筆的回合要分兩種，不能一句話帶過：
- 首次 push 的 N ≥17（一次匯入 17 筆以上、U=0）⇒ 確認 1 次整庫（≥300 秒），240 秒內**不成立**；這是 `main` 的既成形狀，
  不是本設計的退化（`main` 對 17 筆也是 1 次整庫）。若 PM 要在期限內，只有「調大 K」或「把匯入分批」兩條路。
- update 的回合：**U ≤16、N ≥17（混合）**只改善送出前（2 次整庫 → 2U 次 look ＋ 1 次一層列表；managed 再加
  U 次租約 look），確認仍 1 次整庫，整輪 1 次整庫（U=1 約 481～545 秒，managed）；**U ≥17** 才是 3 次整庫、
  與 `main` 相同、**這一支沒有任何改善**。兩者的原因與代價見 §10 第 14 條。


---

## 10. 風險與未決（誰決定）

1. **`--stat` 不回資料夾 ID（v2 已驗，風險結案）**：w4 的唯讀探針證明 `rclone lsjson … --stat` 的資料夾項
   沒有 `ID`（`W4-787-PROBE-MSG.txt:1`）；同一支探針也量到它 44～60 秒（一次 60 秒逾時）。v1 的
   `folder_id_of` 因此拿掉，改用既有的 `drive.folder_ids()`（§3.2）。→ **不需要探針、不需要假 rclone 改動**；
   `--stat` 不再出現在任何 PR 裡。
2. **每筆 1～2 次定向查詢的成本**：真實 Drive 的定向查詢是否穩定在 4.1 秒級、極端負載下是否退化。
   w4 只有單次樣本（4.1 秒）。→ **PM 定驗收門檻；架構師不改契約**。
3. **`sessions/` 整個不見時的語意（C-4）**：本設計明定「不 rescue、照 N12 繼續」，與現行 `remote is None` 一致；
   但這是第一次有路徑能分辨它與「資料夾被刪」——需要 PM 確認這就是想要的（等同確認現行 N12 行為）。
   → **PM 確認；若 PM 要改成「refuse」，那是行為變更，另開單**。
4. **確認從「一整批一次」變成「逐筆」**：離線／失敗的粒度變細（一筆失敗不擋其他筆）。
   這與 #799 C-7 對 `cache.push` 的做法一致，但 `upload_batch` 是第一次這樣分。→ **PM 確認可接受**。
5. **背景上傳的持鎖時間**（§7）：本設計不解決「push 只等自己那一份」，也不解決 copy 時間。
   → **PM 決定是否開後續單（建議 c 級：背景分段放鎖；b 級：per-session 鎖）**。
6. **④ 追加 2 行重寫整份（不屬本單）**：`session.md` 是讀者的完成標記，整份替換才能發布；
   要省位元組得改成 append-only／分頁格式，牽動 `mirror_one`、索引、pull、`_push_chunked` 的完成判準，
   是格式級變更（b 級，需本人同意）。本設計只做 C-8（相同 md5 不重傳），不改格式。
   → **PM 決定是否另開 b 級；本單的驗收文字建議加註「幾行也要 39.5 MB 是既有格式性質」**。
7. **`decisions.md` 尚未更新**：本設計新增一條已決事項（「push 的遠端狀態一律用定向查詢，整庫列表只留給
   `--not-exist-upload`、sync、pull、delete」）。→ **PM 合併後由架構師在下一次交付一起寫進
   `docs/architecture/decisions.md`**（本單指示不動該檔）。
8. **（v2 新增）update 在這台 Drive 上仍過不了 240 秒**：兩次必要的一層列表 106 秒 ＋ copy 116～180 秒
   = 234～302 秒（§9.1，推論）。根因是 39.5 MB 的整份重寫，不是列表。→ **PM 決定：**
   (a) 開 b 級單做 `session.md` 的增量格式（**需本人同意**；這是唯一能讓 update 穩進期限的路）；
   (b) 接受 update 回 exit 11（#787 驗收第二句允許「在期限內明確回錯」），本設計的 PR-3 已把它從
   900 秒級降到 118～122 秒＋copy；
   (c) 若 PM 認為 53 秒的確認列表不值得，要把它移出 push 路徑，那是**改主 spec**
   （`local-first-writes:55`／`:132`）與**改保證**，需本人裁定，本設計不自行放寬。
9. **（v2 新增）一層列表本身也可能超時**：`folder_ids()` 在 9,701 個 session 上是 53 秒（單一取樣），
   在更慢的 Drive（或同一個 Drive 的壞天氣）可能吃滿 `RCLONE_LIST_TIMEOUT=300`；那時該筆 update 等下一輪
   （fail closed，主 spec 已這樣規定）。→ **PM 定驗收門檻**；`folder_ids()` 要不要有自己的 timeout 見 §9.1 第 3 條。
10. **（v3 新增）確認 look 的上限值 60 秒，以及它對 D-41 的局部修訂**。值與理由：
    (i) 實測單次定向查詢 4.1 秒（`W4-787-MEASURE-MSG.txt:9`；**單一取樣**），60 秒 ≈ 15 倍餘裕，也高於同一支探針
    量到的「同一個 Drive 上最慢的一次單一目錄 rclone 呼叫」44～60 秒（`W4-787-PROBE-MSG.txt:1`）；
    (ii) 確認的 look 失敗一次要付**整份 39.5 MB 重送 ＋ 一輪**（§9），sync 的投機性 look 失敗只是晚一輪發現，
    兩者不對稱，所以不吃 sync 的 10 秒；
    (iii) **不能無上限**：背景上傳器沒有期限（`background.py:132`），無上限時 N 筆卡住的 look 會吃
    N × `RCLONE_LIST_TIMEOUT`（300 秒，`store.py:44`）的持鎖時間，與 ③、§7 相反。
    這是對 **D-41（`decisions.md`：「timeout 給所有 directed look」、J-2）的局部修訂**：仍然每個 look 都有上限，
    只是確認路徑用自己的值；上限仍在 `_look_at`（模組層，不在 `list_one`），與 D-41「不放在 `list_one`」的理由一致。
    → **PM 確認 60 秒與新變數**（新變數是公開介面：README 一行，J-4 的先例）；PM 若要維持單一值，
    把 `CONFIRM_LOOK_TIMEOUT_S` 併回 `look_timeout()` 即可，但 C-2(a) 的「慢但成功仍確認」測試要一起改成
    「兩者都調大才確認」，而且 PR-2 的價值（不重送）在 10 秒下不成立。
    **PR-3 的限制**：PR-3 把 update 前段的存在檢查改成逐筆 look（C-4），那些 look 的失敗也是「等下一輪、下一輪重送」，
    同一個不對稱 ⇒ **PR-3 落地時要一起用 `_confirmation_look`（或同一個上限）**，否則 PR-3 會把「慢但成功」
    判成等待，重演中-1。PR-3 的 53 秒級一層列表與這件事無關。
11. **（v3 新增）清理的 ModTime 改成確認 look 帶回來的**（(a)＝確認 look 帶回 ModTime，**採**；
    (b)＝接受「清理只在 update 回合發生」，**不採**）：`Drive.list_one` 的回傳是 `dict` 子類 `_Files`，
    多帶 `{檔名: ModTime}`（同一支 `lsjson` 就有，不需要新旗標或第二次呼叫；假 rclone 也已經有，
    `tests/fakes/fake_rclone.py:472-475`；真 rclone 的 `--dirs-only` 資料夾項帶 `ModTime`（w4 探針），
    `list_sessions_with_ids` 也已經在讀檔案項的 `ModTime`，`store.py:917`——**推論**檔案項一樣有）。
    不採「接受清理只在 update 回合」的三個理由：(i) #787 的主路徑（import ⇒ 新 session）就永遠不清，
    「段傳完、session.md 沒傳完」留下的約 39.5 MB 孤兒（`store.py:3174` 的 `_fault("after-segment-upload")`）
    會在 Drive 上累積，而下一輪仍是非 update 回合；(ii) 主 spec `session-sync:263-265` 的孤兒段 scenario 說
    「之後任何一次成功的清理會刪掉它」，(b) 讓那一句永遠不成立，那是改主 spec 的保證（PM／本人），不是 d 級；
    (iii) PR-3 之後 update 路徑也沒有 `again`，(b) 等於**所有**回合都不清，這一條不能留給 PR-3。
    對主 spec `session-sync:245-251` 的影響：(a) 讓清理的範圍回到 `main` 的形狀（每個確認成功的回合都清），
    MUST／MAY 的字面不變，孤兒段 scenario 照舊成立。
    風險：新 session 的回合沒有「前一版 manifest」保護（`again is None`），與 `main` 相同（新 session 本來沒有前一版）；
    沒有 `ModTime` 的檔名一律保留（不猜，`store.py:2838` 的 `modified is None` 分支不動）。
    → **架構師定案（(a)）**；若 PM 要改回 (b)，必須先改主 spec 的孤兒段 scenario，並補一條
    「Drive 上的孤兒段累積風險」的評估。
12. **（v3 新增）假 rclone 的 `FAKE_RCLONE_OMIT` 對非 `-R` 的呼叫也生效**（`tests/fakes/fake_rclone.py:443`、`:463`），
    與它自己的文件「只影響遞迴列表，定向 `lsjson` 仍看得到」（`:19-23`）不一致。PR-2 之後
    `tests/unit/test_segment_write.py:885` 與 `tests/unit/test_deadline_review1_744.py:127-131`（docstring）／
    `:151-154`（斷言）是靠這個副作用停在「資料夾 ID 查詢」那一關（現有斷言仍成立）。**本 PR 只改 docstring 寫明現況，不動 fake**；
    要不要把 OMIT 收斂成只影響 `-R`（那兩條測試會變成第一輪就 purge＋另存）→ **另開 d 級單，PM 排**。
13. **（v4 新增；v6 補「單一資料夾」的情形）同一個 Drive 狀態、兩套說法，而判決相同**：
    - **`sessions/` 整個不在**：N ≤16 的確認逐筆說「…的資料夾不在 Drive 上，這一輪確認不了」
      （C-2(d)，`store.py:3250-3254`），N ≥17 的確認說「Drive 上沒有 sessions/ 可以確認，…留在 outbox」
      （`main` 的句子，`store.py:3265`）。
    - **單一資料夾被別台刪掉（`sessions/` 還在）**：N ≤16 的那一筆有 look，所以還是同一句「資料夾不在 Drive 上」
      （`:3250-3254`）；**N ≥17 的整庫 listing 沒有這一筆、`looked` 是空的，於是它落到
      `store.py:3267-3271`（那句在 `:3271`）的「…Drive 的 md5 與本機不符（session.md 或 raw），留在 outbox」**——那正是 PR-2 為
      N ≤16 引進 C-2(d) 要修掉的誤導，在 N ≥17 這一支還在。要讓它也說同一句，就得對 listing 缺的 update
      再補一次 look，那會破壞 N ≥17 的次數保證（本設計不做）。
    這些都為真、都 fail closed、exit 碼與 marker 不變（C-7），但同一個 Drive 狀態會因**筆數**（以及是不是
    單一資料夾）換一句話。**接受**（每句都說出它實際看到的東西）；若 PM 要統一措辭，那是兩支各改一次字、
    不動行為，另開 d 級或併 PR-3 的訊息整理。→ **PM 確認可接受（含「單一資料夾」這一種）**。
14. **（v4 新增；v5／v6 更正）邊界不對稱：確認 16 筆與 17 筆的回合成本差一個數量級，但「整輪幾次整庫」要分 U。**
    - **U ≤16、N ≤16**（S2／S3 的形狀）：2 次一層列表（106 秒）＋（3U＋N）次 look（managed；U=N=16 時 64 次
      ≈262 秒；U=1、N=16 是 19 次 ≈78 秒。unmanaged 是 2U＋N：48 次 ≈197 秒／18 次 ≈74 秒）＋copy
      ⇒ U=1 時約 300～364 秒（unmanaged 296～360）。
    - **U ≤16、N ≥17（混合）**：整庫只有確認那 **1** 次（≥300 秒）＋3U 次 look（managed；2U＋租約 U）＋
      1 次一層列表（53 秒）＋copy ⇒ U=1 時約 **481～545 秒**（unmanaged 477～541）。
      **不是 3 次整庫、也不是 ≥900 秒**（v4 的 C-11(e)／§8 表／本條原本寫錯）。
    - **U ≥17（此時 N ≥17）**：3 次整庫（每一次都可能吃滿 `RCLONE_LIST_TIMEOUT`＝300 秒，`store.py:44`）⇒ ≥600～900 秒；
      次數上固定 3 次。
    同一 U=1 的比較是 300～364 → 481～545 秒（managed），17 筆確實比 16 筆差；但只有 U ≥17 才是「3 次整庫、次數固定」。
    這是裁定「主 spec 對大批次不變」的直接後果，不是實作可以兩全的地方。
    **觸發條件很窄**：outbox 積壓 >16 筆（正常 import／edit 是 1～3 筆），主要出現在「離線很久之後一次補傳」。
    → **PM 決定**：(a) 接受（本設計的建議；理由：主路徑不受影響，且次數保證優先）；
    (b) 調大 K（同時改 `DIRECTED_BATCH_MAX` 與主 spec 的數字，是一次保證變更）；
    (c) 把「積壓 >16 筆」交給背景分批（另開 c 級，與 §7 的分段放鎖同一個方向）。
15. **（v4 新增）確認段的判準是「這一階段的筆數」，所以同一輪的兩段可以落在不同支**（C-9(c)、C-13）。
    形狀上的後果：一輪 3 筆 update ＋ 20 筆新 session = 送出前逐筆問 3 筆（＋1 次一層列表）、確認一次整庫。
    這不是不一致，是「只問需要問的」；但它讓「這一輪走哪一支」不能用一個布林描述。
    → **架構師定案**（成本的來源是「問幾筆」，不是「這一輪幾個 id」）；PM 若要求單一判斷，等於替 20 筆新 session
    付一次整庫，v4 不建議（§3.3）。
16. **（v4 新增）K 只在程式裡，主 spec 的數字要跟它一起改**：`DIRECTED_BATCH_MAX` 是保證的一部分（D-68 已決「不開環境變數」），
    所以調 K 必須同時改主 spec 附錄 A 的「16」與 `decisions.md` 的 D-68；兩邊漂掉時，Spec 的 Scenario 就與程式不符
    （這正是這次複審中-1 的形狀）。→ **PM 收尾時把三處（`store.py`、主 spec、D-68）當成同一次變更**。

**沒驗到的**：`--dirs-only` 在 9,701 個 session 環境的穩定耗時（只有 53 秒這一個樣本，另一次 fast-list
版本是約 2 分鐘）、定向查詢在該環境的穩定耗時（只有 4.1 秒一個樣本）、C-8 落地後「已在雲端的 push」的
實際秒數、PR-3 之後 `upload_batch` 在 update 積壓下的總時長、`--stat` 以外的資料夾 ID 來源
（§3.2 的 (c)～(e) 都沒探過，所以本設計不採用）、**v3**：確認 look 在真 Drive 的耗時分布（決定 60 秒夠不夠的唯一
資料仍是 4.1 秒一個樣本）、真 rclone 的 `lsjson … --files-only --hash` 檔案項帶 `ModTime`（推論，見第 11 條）、
壞天氣下確認階段的最壞總時長（60 秒 × 筆數）。**v4**：一次積壓 17 筆 update 的回合沒有實跑（§8.1 的推論）；
真 Drive 上「整庫 >300 秒」與「16 次定向查詢約 66 秒」在同一時刻的對比沒有量（兩者是不同時刻的樣本）；K=16 是否為
最佳邊界沒有量測依據（它是 D-68 為了 `cache.push` 選的數，本設計沿用，不是為 `upload_batch` 重新算的）——
若 PM 要為這個門檻找依據，那是驗收門檻（PM 定）而不是設計缺口。**v6**：`d817-pr2` 的混合回合
（U=1、N=17、managed）在假 rclone 上量到 W=3／F=0／L=1（§8.1）；PR-3 之後的 W=1／F=1／L=3 仍是**推論**
（送出前那一段用替身量到 `3U＋N＋5` 的次數：U=N=16 是 68＋最多 1 次批次刪除＝69、U=N=2 是 12＋1＝13）；
U ≥17 的回合仍未實跑；真 Drive 上沒有一個 17 筆 entry 的回合樣本（秒數 481～545 是拿 300／53／4.1 秒三個
既有樣本相加的推論）。

---

## 附錄 A：主 spec 的 delta（可直接貼進 openspec；PM 收尾）

> 只改 `openspec/specs/local-first-writes/spec.md` 的「一批只連固定幾次 Drive」一節。**`session-sync` 不改**：
> C-11(c) 讓 N ≥17 分支的清理仍有 listing 的 `ModTime` 可用，`:263-265` 的孤兒段 Scenario 在兩支都成立。

### A-1 `:126-128`（Requirement 的頭一句）

**原文**

```
### Requirement: 一批只連固定幾次 Drive

背景上傳一批 Session 時，不論幾個，MUST 只用固定幾次 rclone：
```

**改成**

```
### Requirement: 一批只連固定幾次 Drive

背景上傳一批 Session 時，MUST 只用固定幾次 rclone；**例外是「小批次」那兩支（任一階段要問 Drive 的筆數不超過 16）：確認 ≤16 筆時第 3 步 MUST 逐筆定向查詢；送出前（有更新時）≤16 筆時 MUST 逐筆定向查詢。這兩支的次數與筆數成線性，上界見下面「更新路徑」那一段（managed 的更新是 `3U＋N＋6`，U＝這一輪的更新筆數、N＝要確認的筆數、U ≤ N ≤ 16，最壞 70 次；unmanaged 是 `2U＋N＋6`，最壞 54 次）。這一輪要確認的 Session 不超過 16 筆時，第 3 步（確認）MUST 逐筆定向查詢；超過 16 筆時，MUST 一次整庫列檔**（2026-12-16 本人裁定：確認段的分岔）；送出前那一段只看這一輪的更新筆數：不超過 16 筆時 MUST 逐筆定向查詢（PR-3），超過 16 筆時 MUST 用 `main` 的兩次整庫列檔：
```

### A-2 `:132`（第 3 步的頭一句與 ID 補查那句）

**原文（整行；「改成」是整行替換，含原 `:132` 尾段那句 MUST——只換粗體會掉掉它）**

```
3. 一次列檔，驗 md5；分段的一併驗 manifest 裡的每一個段，並帶「這個 ULID 的資料夾 ID」，與送出前相同才算沒被刪（「被別台刪掉」的兩種證據）；**送出前取 ID 與確認用的 listing 若都沒有目錄 ID，MUST 各補一次 `lsjson gdrive:sessions --dirs-only`；送出前補不到 MUST NOT 送那一筆更新；確認時補不到 MUST NOT 當成成功（留在 outbox）**；判定「被別台刪掉」之前 MUST 先對那個 ULID 做一次定向查詢（只有明確的 directory-not-found 才算被刪；失敗或與 listing 矛盾 → 不確定，留在 outbox、不 purge、不另存，見上）；
```

**改成**

```
3. 確認並驗 md5：**這一輪要確認的 Session 不超過 16 筆時，MUST 逐筆定向查詢（`lsjson gdrive:sessions/<ULID>`，每筆一次）；超過 16 筆時，MUST 一次整庫列檔**；分段的一併驗 manifest 裡的每一個段，並帶「這個 ULID 的資料夾 ID」，與送出前相同才算沒被刪（「被別台刪掉」的兩種證據）；**送出前取 ID 只看這一輪的更新筆數、與第 3 步的確認筆數無關：更新不超過 16 筆時 MUST 用一次 `lsjson gdrive:sessions --dirs-only`；更新超過 16 筆時由送出前那兩次整庫列檔帶，沒有目錄 ID 時 MUST 補一次同樣的呼叫。確認時（有更新時）：逐筆那一支 MUST 用一次上述的 `--dirs-only` 取 `ids_after`；整庫那一支由那份 listing 帶，沒有目錄 ID 時 MUST 補一次同樣的呼叫。送出前補不到 MUST NOT 送那一筆更新；確認時補不到 MUST NOT 當成成功（留在 outbox）**；判定「被別台刪掉」之前 MUST 先對那個 ULID 做一次定向查詢（只有明確的 directory-not-found 才算被刪；失敗或與 listing 矛盾 → 不確定，留在 outbox、不 purge、不另存，見上）；
```

### A-3 `:135`（更新路徑的那一段後面加一句）

**在「只有 listing 沒帶目錄項時，送出前與確認各多一次 `--dirs-only`——更新路徑的 rclone 次數上限因此從 7 變 9，只有一邊缺是 8」之後加：**

```
**逐筆那一支（任一階段要問的 Session 不超過 16 筆）的次數上界另計，而且與筆數成線性（小批次例外）**：2 次 copy（段、`session.md`；沒有段要送時 1 次）＋ 送出前的定向查詢（每一筆**更新** 2 次：存在檢查與 copy 前狀態；managed 的更新在 `publish.refuse` 的租約 gate 再 1 次 ⇒ 每筆 3 次）＋ 這一輪要確認的筆數 N（每筆一次）＋ 有更新時 2 次一層列表 ＋ 最多 1 次 `sessions/` 確認（`_sessions_verdict`，整輪快取只問一次）＋ 最多 1 次批次刪除；整庫列檔 0 次。**上限分 managed 與 unmanaged 兩種寫**：managed 的回合（本機看過租約，或 Drive 上有租約）是 `3U＋N＋6`（U ≤ N ≤ 16），最壞是 16 筆更新同時確認（U=N=16）的 **70** 次；unmanaged 的回合（每一筆 update 都沒有租約、也沒有 seen 記號）是 `2U＋N＋6`，U=N=16 是 **54** 次。租約那一次 look **就是**同一種定向查詢（同一個 `_directed_look`、同一種 `lsjson gdrive:sessions/<ULID>`），算在「定向查詢」這一項裡，不能說「不計入這個增量」——它不因這一支而新增，但 managed 的回合每一筆更新都在付。沒有 update 的新 session 批次是 `N＋3`（N ≤ 16，最多 19 次）。U=2、N=2 就是 12～14 次（managed）／10～12 次（unmanaged），已經超過上面那組「7／8／9」——**這一支不套用那組固定值**，這是 2026-12-16 為了避開 300 秒級整庫列檔所接受的例外；那組值只適用整庫那一支。**混合回合（更新不超過 16 筆、要確認的超過 16 筆）**：送出前走逐筆、確認走整庫，上限是 `3U＋7`（managed；2 次 copy ＋ 3U 次定向查詢：送出前 2U ＋ 租約 U ＋ 1 次一層列表 ＋ 最多 1 次 `sessions/` 確認 ＋ 1 次整庫列檔 ＋ 最多 1 次補查 ＋ 最多 1 次批次刪除；U ≤ 16 時最多 55 次。unmanaged 是 `2U＋7`，最多 39 次）。`push --not-exist-upload` 的整庫列檔與逐筆定向查詢照舊，不受這一支影響。
```

### A-4 `:137-139`（Scenario 重寫）

**原文**

```
#### Scenario: 匯入三個
- **WHEN** 匯入三個 Session，背景上傳完成
- **THEN** 背景上傳用了不超過 4 次 rclone
```

**改成**

```
#### Scenario: 匯入三個（不超過 16 筆）
- **WHEN** 匯入三個 Session，背景上傳完成
- **THEN** 背景上傳用了 2 次 copy 與 3 次定向查詢（共 5 次 rclone），沒有整庫列檔；不得用一次整庫列檔代替（那正是這一支要避開的 300 秒級成本）

#### Scenario: 匯入十七個（超過 16 筆，全部是新 Session）
- **WHEN** 匯入十七個 Session（沒有更新既有的），背景上傳完成
- **THEN** 背景上傳用了 2 次 copy 與 1 次整庫列檔（共 3 次 rclone），沒有逐筆定向查詢
```

### A-5 不用改的相鄰條文（給審查對照）

- `:141-143`「其中一個沒傳好」：兩支都還是逐筆判 md5，只有那一筆留在 outbox，字面成立。
- `:55`／`:65`（「被別台刪掉」要先定向查詢、確認階段的 purge 判準）：兩支都做同一件事，字面成立；
  N ≥17 的整庫分支 `ids_after` 來源是 listing 的 `.ids`（原本就是這條的來源），沒有新語意。
- `session-sync:245-251`、`:263-265`：清理的範圍與孤兒段 Scenario 都不變（C-11(c)）。

---

## 附錄 B：要一起同步的檔案清單（PM 收尾）

| 檔案／位置 | 要改什麼 | 誰 |
|---|---|---|
| `openspec/specs/local-first-writes/spec.md:126-128`、`:132`、`:135`、`:137-139` | 附錄 A 的 delta（可直接貼） | PM（主 spec 不在架構師的 commit 清單） |
| `docs/design.md:161` | 「確認時再記一次——purge 後同名重建…」與「列表沒帶目錄 ID 時，送出前與確認各補一次 `lsjson gdrive:sessions --dirs-only`」改成兩段各自分岔：確認 N ≤16 逐筆定向查詢（ID 由確認那一次 `--dirs-only`）、N ≥17 一次整庫列檔（ID 由 listing 帶，缺了才補一次）；送出前只看 U：U ≤16 用一次 `--dirs-only`、U ≥17 由整庫 listing 帶（缺了才補一次） | PM（本單指示不動該檔） |
| `docs/architecture/decisions.md` D-68 | 改字＋補一句：原文「`cache` 模組常數 16」改成「`store.DIRECTED_BATCH_MAX`（`cache.DIRECTED_PUSH_MAX` 是別名）」；同一個 16 也是 `upload_batch` 確認段（N）與 PR-3 送出前檢查（U）的門檻，兩個階段各自看自己的筆數；`--not-exist-upload` 不在這個計數裡 | 架構師（下一次交付）／PM |
| `docs/architecture/decisions.md` D-41 | 記 v3 的局部修訂：確認 look 有自己的 60 秒上限（`AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS`），上限仍在 `_look_at`（模組層），`list_one` 不收 timeout 語意；並記 #744 C-5 的 `_look_at` 測試（C-12） | 架構師（下一次交付）／PM |
| `docs/architecture/overview.md:94` | `cache.push` 的定向列表那條後面補一句：`upload_batch` 的確認（看 N）與 PR-3 的送出前檢查（看 U）依同一個 16 分岔（該階段 ≤16 逐筆、≥17 一次整庫，兩段可以不同支） | 架構師（下一次交付）／PM |
| `README.md` | 已在 PR-2 的 `AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS` 一行（不變） | 實作（PR-2） |
| `openspec/specs/session-sync/spec.md` | **不改**（附錄 A-5 的理由） | — |
