# #729 T-5 golden（C-5：記錄器不改既有輸出）

`<case>.json` 是**尚未加入結果記錄器**的程式（本 PR 的父 commit `7b63277a`，其下是 `origin/main` `0a925922`）以 `generate.py --write` 產生的基準：八個案（對應設計 T-2）各自的 `upload_batch` 回傳／例外、stderr、`publish.REFUSED`、outbox 樹、state 樹（不含 `publish-results.jsonl*` 與 `upload.lock`）、遠端樹。

- 隨機來源已固定：`header.new_ulid`（固定序列）、`secrets.token_hex`（固定值）；時鐘用 `AGORA_NOW`。只正規化暫存目錄路徑。
- `generate.py` 只用父 commit 已有的模組；`tests/unit/test_publish_results_729.py` 的 C-5 測試在記錄器啟用下用同一個腳本重跑並逐位元比對。
- 重新產生（只在確定要改基準、且在沒有記錄器的 commit 上）：`uv run python tests/golden/publish_results_c5/generate.py --write`。
- 退出碼：本基準比的是 `upload_batch` 的回傳或例外（CLI 退出碼由它與 `publish.REFUSED` 決定，另由 #695 既有測試守住）。
- 寫入失敗的案例不在基準內（C-5 例外）。
