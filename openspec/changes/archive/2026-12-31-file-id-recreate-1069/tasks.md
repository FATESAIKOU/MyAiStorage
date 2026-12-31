# Tasks：以檔案 ID 偵測重建（#1069，PR-2）

依 `docs/design-notes/1069-fewer-hold-calls.md`「PR-2」切分；PR-1（刪舊段與計時）另開單，不在這裡。勾選＝這個 PR 的內容已完成；合併由 PM 決定。

## 1. 實作（src/agora/store.py）

- [x] 1.1 `list_one` 與 `list_sessions_with_ids` 帶檔案 ID；任一檔缺 ID 就整個給空（C-6 的前提）
- [x] 1.2 `_Look` 同步帶 `file_ids`
- [x] 1.3 重建判斷收在純函式 `folder_rebuilt`（資料夾 ID 不同即重建；檔案 ID 前後沒有任何一個留下才重建；空表與不同種類為 None＝等）
- [x] 1.4 送出前身分：定向查詢的檔案 ID 優先；拿不到才退回 `folder_ids()` 兩次（C-7）；>16 筆的整庫列表照舊用資料夾 ID，除非記錄是檔案記錄
- [x] 1.5 跨輪記錄新增 `files`；舊格式只有 `folder_id` 時照舊比對（C-9）
- [x] 1.6 `_note_blocked_wait` 的 `wait_id` 用 `session.md` 的檔案 ID（C-10）

## 2. 測試

- [x] 2.1 `tests/fakes/fake_rclone.py`：檔案 ID（建立時給新號、覆寫保留、刪除／purge 忘掉）；`FAKE_RCLONE_NO_FILE_ID=1`
- [x] 2.2 `tests/unit/test_file_id_recreate_1069.py`：C-3～C-10 各一個以上、重建判斷純函式
- [x] 2.3 既有測試：只改呼叫次數與 `FAKE_RCLONE_NO_FILE_ID` 環境變數，見實作報告

## 3. 規格

- [x] 3.1 本 change 的 `specs/local-first-writes/spec.md`（MODIFIED，只改設計列出的句子）
- [x] 3.2 歸檔與同步主 spec：放在同一個 PR
