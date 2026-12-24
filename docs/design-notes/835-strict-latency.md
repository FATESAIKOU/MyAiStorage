# #835：大庫上 `search --strict` 超過 60 秒

## 原因
約 13,500 個 session 時，一次整庫列表要 25～30 秒（Mac 量測）。在這之上：

- 整批下載（需要 10 個以上）跑的是整庫 `copy --include */session.md`，拿遠端和 `download-staging` 比，不管這次需要哪些。小批、定向 refresh、本機寫回都不更新 staging，落後的檔下一次整批全部重抓。
- `--strict --json` 在同步之後又列了一次整庫，用來查租約。

## 修法
- M-1：`need` ≤ `BULK_FILES_FROM_MAX`（2000）時，用 `copy --files-from <need> --no-traverse --checksum` 抓進 staging，再發布到 mirror。超過才整庫 copy。
- M-2：`search --strict --json` 的同步那一輪改列帶 ID 的列表（`sync(keep_listing=True)`），租約直接讀它。

CLI 介面與輸出欄位不變。

## 契約
- C-1：`10 <= len(need) <= 2000` 時，下載的 session.md 只限 need。
- C-2：該路徑中途失敗或期限用完時，已完整抓到且 md5 相符的檔仍發布到 mirror；exit 11／12 行為不變；下一次只抓剩下的。
- C-3：`len(need) > 2000` 時行為與以前相同。
- C-4：列出但來源已不在的檔不使整輪失敗。
- C-5：`search --strict --json` 的搜尋同步與租約共用一次 `lsjson gdrive:sessions -R`；輸出欄位、exit code、stderr 文字不變。
- C-6：租約的 `checked_at` 是列表取得的時間。
- C-7：非 `--strict` 路徑與不帶 `--json` 的 `--strict`，列表參數不變。

## 取捨
- 租約列表取在下載之前，下載期間新拿的租約這次看不到。窗口受遠端期限限制；寫入安全仍由上傳端的租約閘門負責。
- 不能只把 `BULK_DOWNLOAD_MIN` 調大：小批路徑逾時會丟掉已下載的部分。

## 未驗
- Mac 上是否在 60 秒內做完（列表本身就佔 25～30 秒）。
- 逐名下載幾百到 2000 檔在 Drive 上的耗時；2000 這個門檻是估的。
- 帶 ID 的列表（含目錄項）是否比只列檔案慢。

裝上後先用 `AGORA_REMOTE_DEADLINE_SECONDS=600` 跑一次 `search session --strict --limit 1` 清積欠，再用預設期限連量 5 次（帶與不帶 `--json`）。
