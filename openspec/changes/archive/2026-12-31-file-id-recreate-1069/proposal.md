## Why

背景上傳握著上傳鎖時，為了判斷「資料夾有沒有被別台刪掉又重建」，每筆更新都要列兩次整層資料夾（各約 27 秒）。`docs/design-notes/1069-fewer-hold-calls.md` 核准的做法：Drive 覆寫保留檔案 ID、purge 後重建的資料夾裡全是新 ID（Mac、rclone v1.69.3 已驗，V1～V3）；copy 前後本來就有的兩次定向查詢已帶回檔案 ID，所以用它判斷，整層列表可以省掉，不新增任何呼叫。

## What Changes

- 更新既有 id 的「被別台刪掉」判定，從資料夾 ID 比較改為檔案 ID：送出前後的檔案 ID 一個都沒留下才算重建；拿不到檔案 ID 時退回原本的資料夾 ID（既有行為）。
- 跨輪記錄（`folder-ids/<ULID>.json`）可以保存檔案 ID 表（`files`）；舊格式（`folder_id`）照舊比對。
- 擋住等待的輪數以 `session.md` 的檔案 ID 計。
- 只改 `local-first-writes` 的兩個 Requirement 中列出的句子（「只有自己驗過的版本離開 outbox」、「一批只連固定幾次 Drive」）；其餘語意不變，定向查詢與 directory-not-found 規則不動。
- 刪除舊段（PR-1，#1070）不在這份 change 內。

## Capabilities

### Modified Capabilities

- `local-first-writes`：見 `specs/local-first-writes/spec.md`。

## Impact

- `src/agora/store.py`：`_Files`／`list_one`、`list_sessions_with_ids`、`_Look`、`_prepare_updates`、跨輪記錄與等待記錄的讀寫。
- `tests/fakes/fake_rclone.py`：檔案 ID（建立時給新號、覆寫保留、刪除與 purge 忘掉）；`FAKE_RCLONE_NO_FILE_ID=1`。
- 總圖與依賴不變；架構決策 D-1069-1 已記。
