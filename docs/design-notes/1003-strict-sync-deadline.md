# #1003：`search --strict` 在冷機器上超過 60 秒期限

- 工單：#1003（層級 d）。基準：`a841bdcb`。
- 狀態：**設計，未實作**。
- 作者：anthropic/claude-sonnet-5-6（架構師親寫）。需非作者審查。
- 這份只讀程式與既有筆記，沒有連真的 Drive。標「推論」「未驗」的沒有實測。

## 0. 判斷點

| 編號 | 內容 | 建議 | 決定者 |
|---|---|---|---|
| J-1003-1 | 完成判準兩支取哪一支 | **只改逾時訊息**（第二支），期限行為不變；見 §3 | PM |
| J-1003-2 | 訊息建議的期限值 | **1800**；不建議更大，見 §2 | PM |
| J-1003-3 | 冷機器上的 `show`、寫回前置同步同樣會逾時 | 不在本單；要處理另開單 | PM |
| J-1003-4 | 真 Drive 量測（§5）是否擋本單 | 不擋；裝上後由 PM 在授權下量 | PM（真機需本人授權） |

## 1. 問題與原因

讀碼確定：

- `search --strict` 走一輪完整的 `store.sync(strict=True)`，期限是 `AGORA_REMOTE_DEADLINE_SECONDS`（預設 60）。
- 冷機器上 `need` 超過 `BULK_FILES_FROM_MAX`（2000），`download_many` 跑整庫 `copy --include */session.md --checksum` 進 staging。
- 期限用完時 rclone 被中止；staging 裡 md5 正確的檔仍發布到 mirror 並進 index，staging 保留。下一輪只需要剩下的。
- 逾時訊息只有「遠端期限用完（copy，預算 60 秒）」與 `--no-sync` 提示。沒說還差多少、怎麼補齊。

推論（未驗）：

- 約 13,900 個 session 時，整庫列表約 25～30 秒（#835，Mac）。整庫 `copy` 自己還要再列一次。所以 60 秒的一輪可能只抓到很少、甚至抓不到檔，**單純重跑不一定收斂**。
- 全部下載以 #364 的量測（1,372 份 142 秒）外推約 23 分鐘。

因此訊息不能只說「重跑」，要給加大期限的指令。

## 2. 輸出與介面

`search --strict` 因期限用完（exit 11）時，在既有各行**之後**多一行：

```
[agora] 這一輪還有 <N> 個 session 沒抓到（已抓到的保留）。加大期限跑一次：AGORA_REMOTE_DEADLINE_SECONDS=1800 agora search session --strict --limit 1（沒做完就再跑一次）
```

- `<N>` 不知道時（列表階段、租約查看等），開頭改成 `[agora] 要更長的時間時，加大期限跑一次：…`，指令與後段相同。
- 標記行、exit code、stdout、#873 的提示行不變。

為什麼是 1800：rclone 單次 `copy` 的上限就是 1800 秒（`RCLONE_COPY_TIMEOUT`）。預算不超過它時，切斷一定算「期限用完」（exit 11、下次續抓）。預算更大時，單次 `copy` 可能先撞上限，變成一般錯誤並退回逐筆下載。

## 3. 候選作法

| 案 | 做法 | 取捨 | 結論 |
|---|---|---|---|
| A | 只改訊息 | 約十幾行；期限保證不變。仍要人或 agent 多下一個指令 | **建議** |
| B | 積欠大時自動把期限放大到 1800 | 不用設變數。但 `--strict` 會靜默跑二十多分鐘；呼叫端多半有自己更短的上限，先被砍；要改 #744 C-2／C-17 | 不建議 |
| C | `search --strict` 另設較長的預設期限 | 同 B，而且溫機器上網路卡住也要等那麼久 | 捨棄 |
| D | 期限改成只限「沒有進展」的時間 | 要解析 rclone 進度或盯 staging；沒有總上限，破壞 #744「預算加寬限內返回」 | 捨棄 |
| E | 逾時後自動起背景同步（複用 #870） | 不用設變數也會收斂。但違反 C-870-10（`--strict` 不起行程），讀取指令多一個副作用 | 之後有需要再開單 |

## 4. 模組切割與介面

| 模組 | 改動 | 不做 |
|---|---|---|
| `store.py` | `DeadlineExceeded` 加屬性 `unfetched: int \| None = None`。`_sync_round` 在批次下載被 `RemoteStop` 中止後，逐筆迴圈裡計算跳過的筆數，丟出前寫到例外上（只有 `DeadlineExceeded`） | 不改期限、下載方式、mirror／index／標記的寫法 |
| `cli.py` | 既有 `if args.action == "search" and args.strict` 區塊，在 #873 提示行後印上面那一行（只有 `DeadlineExceeded`） | 不動 `remote_exit`、`deadline.py`、`show_remote` |
| README | exit 11／`--strict` 說明補一句冷機器做法 | — |

依賴方向不變：`cli → store`，`store` 只帶數字、不組字串。SOLID：單一職責（計數在知道的地方、用字在命令層）；沒有新介面或新抽象。

精簡：不新增環境變數、指令、行程。重用 #873 的位置與 staging 續抓。估計實作約 15 行、測試約 80 行。

## 5. 風險、限制與量測

- 限制：`<N>` 只在批次下載被中止時給。批次失敗後退回逐筆、逐筆途中逾時時，用沒有 `<N>` 的版本。
- 限制：60 秒的一輪能不能累積進度未驗；本設計不依賴它。
- 未驗：1800 秒內能否一次抓完。抓不完也只是要再跑一次（每輪固定成本遠小於 1800，推論）。
- 裝上後量測（不擋本單；真 Drive，需本人單次授權；只記數字）：拋棄式快取與狀態目錄上量 M-1 列表秒數、M-2 預設 60 秒一輪後的 `<N>`（跑兩次看有沒有下降）、M-3 以 1800 跑完的秒數與輪數。若 M-2 顯示重跑會穩定下降，訊息仍然正確；若 M-3 要很多輪，再考慮 E。

## 6. 給實作的契約

測試用假 rclone 與小預算；訊息中的 `1800` 是固定字串。

| 編號 | 輸入 → 輸出 | 今天 |
|---|---|---|
| C-1003-1 | 空 mirror、列出 K≥10 個 session；整庫或 files-from 批次只抓完 n 個後卡住，期限用完 → exit 11、stdout 空、第一行仍是 `agora-deadline search-strict …`；#873 提示行之後恰有一行含 `還有 <K−n> 個 session 沒抓到` 與 `AGORA_REMOTE_DEADLINE_SECONDS=1800 agora search session --strict --limit 1` | 紅（沒有該行） |
| C-1003-2 | 接 C-1003-1，拿掉卡住、用同一指令再跑 → exit 0；這一次下載的 session.md 不含前面已發布的 n 個 | 綠（續抓回歸） |
| C-1003-3 | 列表階段期限用完 → exit 11；那一行不含「沒抓到」，仍含同一指令 | 紅 |
| C-1003-4 | 限流（exit 12）、離線或其他錯誤、`--strict` 成功 → 都沒有這一行 | 綠 |
| C-1003-5 | `show --remote`、`show`、非 `--strict` 的 `search`、寫回指令期限用完 → stderr 與今天相同 | 綠 |
| C-1003-6 | 既有 #744、#800、#835、#873 測試不改、全綠 | 綠 |

## 7. 測試策略

在 `cli` 層跑命令、用 `fake_rclone` 的 `FAKE_RCLONE_BULK_PARTIAL(_HANG)`、`FAKE_RCLONE_FILES_FROM_PARTIAL(_HANG)`、`FAKE_RCLONE_DELAY_MATCH`。整庫那條路要超過 2000 筆，測試把 `BULK_FILES_FROM_MAX` 調小即可。改壞驗證：`_sync_round` 不設 `unfetched` → C-1003-1 紅；`cli` 對所有 `RemoteStop` 都印 → C-1003-4 紅。
