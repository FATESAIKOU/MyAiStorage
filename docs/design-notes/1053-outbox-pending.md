# 草稿，未定案：#1053 outbox pending

本文件是重建前的工作交接，不是經審查的設計。尚未完成逐行讀碼、失敗點盤點、競態分析及對方格式確認，不能直接作為實作規格。

## 目前已確認

- 已讀 GitHub issue #1053 的本文和留言：目的是讓 sidecar 看見進 outbox 前持續寫回失敗、以及 agora 被殺後留下的 pending；不改寫回與重試行為，不輸出對話、憑證或含個資的路徑。
- 對方提案維持 `v: 1`，增加 `sources.pending`、`pending`，並要求 capability 區分舊版；希望列正常進行中的 pending，`live` 不明時為 null，以 `since` 或 `failing_since` 計時。
- 已用文字搜尋確認以下名稱及位置存在，**尚未讀取函式內容，不能據此推斷實際行為**：`src/agora/cli.py:1489` `_write_pending`、`:1629` `_Run`、`:2052` `_keep_pending`、`:2893` `recover_pending`；相關既有測試包括 `tests/unit/test_outbox_status_744.py`、`tests/unit/test_continue_round_child.py`。
- 發給 mylinuxpool-pm-w5 的草案訊息尚未送出：第一次命令因 `--ticket` 格式錯誤而被本機 CLI 拒絕；對方尚未確認。

## 欄位草案（未與對方談定）

```json
{
  "v": 1,
  "sources": {"outbox": "ok", "pending": "ok"},
  "pending": [
    {"id": "agora:<ULID>", "live": true, "since": "2026-01-01T00:00:00Z", "failing_since": null, "failures": 0, "error_kind": null}
  ]
}
```

- 保留既有欄位；`sources.pending` 提議 `ok`／`error`，讀壞檔或無法讀取時不能假裝來源完整。可辨識的有效筆仍列出；錯誤訊息不含路徑或原文。確切錯誤語義待讀碼與討論。
- 提議列所有有效 pending，包括正常進行中及同時在 entries 的記錄；每筆 `id` 為字串，`live` 為布林或 null；`since` 為 UTC RFC 3339 時間字串；`failing_since` 同格式或 null；`failures` 為非負整數；`error_kind` 為固定代號或 null；依 id 排序。範例時間只是格式示意。
- 舊檔欄位、錯誤種類集合、記錄位置與失敗計數者、成功時清除者、寫入記錄失敗的處理均尚未設計；上述欄位的來源與能否正確取得尚未驗證。
- 提議能力宣告 `cli.outbox_status_pending: true`，不改一般文字輸出；尚未檢查現有 capability 格式。

## 需 PM 裁定／對方確認

issue 驗收說「沒有失敗時，既有輸出除了多一個空清單外不變」；對方要求列出未失敗的進行中 pending，並新增 `sources.pending`。這兩項可能與字面驗收衝突，應先由 PM 確認驗收與範圍，並與 mylinuxpool-pm-w5 確認格式，不要自行視為已定案。

## 尚未完成

- 逐點檢查寫回子行程死亡、逾時、匯出／讀檔錯誤、agora 被殺、定期與收尾寫回失敗的紀錄，逐點附檔案與行號；continue 狀態檔與 backoff 同樣未檢查。
- 不干擾寫回的活性判斷及被殺競態、壞檔與舊新版相容性、固定錯誤代號、個資界線、唯讀效能、契約 C-1053-1 起的測試與反例、最小方案與取捨、PR 切分均未完成。
- 未跑測試或探針；未改 decisions.md、未 commit、未 push。
