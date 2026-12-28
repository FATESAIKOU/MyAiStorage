# #1033 `angareion send --image` 實作設計

介面、檢查、結束碼與契約 C-880-1～6 依 #880 定稿。最簡版：不加用量上限、記帳、停用開關、新相依套件或 `--capabilities`。請求形狀照 worker 實測通過的 `scripts/probe_image_upload.py`（本 PR 已刪除）（上傳 201、`Authorization: token`、不跟重導向）。

## 1. 檔案、函式與依賴方向

- **新增 `src/angareion/images.py`**（標準庫＋既有 `angareion` 模組）：
  - 常數：`MAX_IMAGES = 8`、`MAX_IMAGE_BYTES = 10 * 1024 * 1024`、`UPLOAD_TIMEOUT_SECONDS = 120.0`、`ASSET_URL_RE`（`^https://github\.com/user-attachments/assets/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`）、`PLACEHOLDER_ASSET_URL`（全 `0` UUID）。
  - 型別：`PreparedImage(data: bytes, ext: str)`（`ext` 為 `"png"` 或 `"jpg"`，組 query 時推得 `image/png`／`image/jpeg`）；`ImageSendError(BackendError)`（帶 `exit_code: int`：`2`／`5`／`6`，訊息不含 token、簽章網址或圖片位元組）。
  - `load_images(paths: Sequence[str]) -> list[PreparedImage]`：張數 ≤ 8；用 `Path(...).is_file()` 確認為一般檔（跟隨 symlink，擋目錄／FIFO／裝置檔），只讀一次（最多讀 `MAX_IMAGE_BYTES + 1` bytes 判超限）；依 magic bytes 辨識 PNG（`89 50 4E 47 0D 0A 1A 0A`）或 JPEG（`FF D8 FF`）；不合拋 `MessageValidationError`（exit `1`）。最多 8 × 10 MiB 同時在記憶體（峰值約 80 MiB），符合「上傳前驗完、只讀一次」。
  - `has_unclosed_fence(body: str) -> bool`：掃描 ```` ``` ```` 與 `~~~`，只保留四條規則：行首 ≤ 3 空白、同字元、閉合長度 ≥ 開啟長度、之後僅允許空白；回傳結尾是否仍在未閉合 fence 內。
  - `append_image_lines(body: str, urls: Sequence[str]) -> str`：`body.rstrip("\r\n") + "\n\n" + "\n".join(f"![圖片 {i}]({u})" for i, u in enumerate(urls, 1))`。
  - `verify_private_repo(transport: HttpTransport, base_url: str, repo: str, token: str) -> int`：`GET {base_url}/repos/{repo}`（`Accept: application/vnd.github+json`、`Authorization: token {token}`、`User-Agent`；`DefaultHttpTransport` 已禁重導向，見 `src/angareion/transport.py:44-62`）。回正整數 `repo_id`。
    - 連線／逾時／任何傳輸例外／`5xx`／限流（5 行判 `429`、`x-ratelimit-remaining: 0`、`retry-after` 或 `secondary rate limit` 的 `403`）／非 JSON → `ImageSendError(exit_code=2)`。
    - `401`／非限流 `403`／`404`／`private is not True`／`id` 非正整數 → `ImageSendError(exit_code=5)`。
  - `upload_images(transport: HttpTransport, repo_id: int, images: Sequence[PreparedImage], token: str) -> list[str]`：逐張 `POST https://uploads.github.com/user-attachments/assets?name=image-{n}.{ext}&content_type={mime}&repository_id={repo_id}`，body 為原始位元組，標頭 `Content-Type: application/octet-stream`、`Accept: application/vnd.github+json`、`Authorization: token {token}`、`User-Agent`，`timeout=UPLOAD_TIMEOUT_SECONDS`。**不重試**。
    - 所有傳輸例外（含 `IncompleteRead`、`TimeoutError`、`ConnectionError`，以 `except Exception` 接住）或 `5xx` → `ImageSendError(exit_code=6)`（提醒勿自動重送）。
    - 限流／`4xx`（含非限流 `401`／`403`／`404`，stderr 寫明權限問題）／`3xx`／非 JSON／`2xx` 但 `url` 缺漏或不符 `ASSET_URL_RE`（該張仍計入已上傳）→ `ImageSendError(exit_code=2)`（stderr 寫明「已上傳 N 張」）。
- **改 `src/angareion/github.py`**：
  - 新增 `UncertainPostError(BackendError)`。
  - `_request` 加 `uncertain: bool = False`（`github.py:247-271`）：`except Exception` 在 `uncertain=True` 時拋 `UncertainPostError`，否則維持原 `BackendError` 與原訊息。
  - `send`（`github.py:383-394`）：只在這一個 comment POST 傳 `uncertain=True`；`500 <= resp.status < 600` 分支拋 `UncertainPostError`（維持原訊息字串）。
- **改 `src/angareion/rollover.py`**：
  - `PageWriter.write` 加選用參數 `expected_repo: str | None = None`：僅在 W-9 `MISMATCH` 呼叫 `self._refresh(e.channel)`（`rollover.py:265-269`）後，若 `expected_repo is not None and e.repo != expected_repo` 則拋 `BackendError`（`rollover` 不 import `images`）。
- **改 `src/angareion/client.py`**：
  - `Angareion.write(self, entity: Entity, message: Message, *, expected_repo: str | None = None) -> str`（`client.py:95-99`）：將 `expected_repo=expected_repo` 轉傳給 `self.writer.write(...)`；`self.writer is None` 分支忽略它。
- **改 `src/angareion/cli.py`**：
  - 新增 `EXIT_REPO_ACCESS = 5`、`EXIT_UNCERTAIN = 6`（`cli.py:67-73` 旁）。
  - `p_send`（`cli.py:607-626`）加 `--image`（`action="append"`, `default=[]`, `metavar="PATH"`）及 help 提示。
  - `cmd_send`（`cli.py:248-284`）接帶圖流程（見 §2）；純文字路徑（`not args.image`）不變。
  - `main`（`cli.py:907-909`）在 `except BackendError` 前接 `ImageSendError`，印 `mask_token(str(e), token)` 並回 `e.exit_code`。
- **依賴方向**：`images → {backend, config, messages, transport}`；`cli → {images, ...}`；`github`／`client`／`rollover` 不依賴 `images`。

## 2. 帶 `--image` 流程（與純文字路徑差異）

1. **上傳前本地驗證**（失敗回 `1`，零網路呼叫）：`load_images(args.image)` → `has_unclosed_fence(body)` → 用 `append_image_lines(body, [PLACEHOLDER_ASSET_URL] * len(images))` 建佔位 `Message` 並跑 `serialize_message()`（驗總長 ≤ `65536` 與 round-trip）。
2. **確認後端與 repo**（零上傳）：`app.store.ensure_fresh()` → `entity = app.store.entity_for(args.channel)` → 檢查 `isinstance(app.backend, GitHubIssuesBackend)`（否則回 `2`、什麼都不送）→ `repo_id = verify_private_repo(app.backend.transport, app.backend.base_url, entity.repo, token)`。
3. **上傳圖片**：`urls = upload_images(app.backend.transport, repo_id, images, token)`；任一張失敗都不貼留言。
4. **組正式訊息並貼出**：`uploaded = len(urls)`；`message.content = append_image_lines(body, urls)`；包一層：
   ```python
   try:
       message_id = app.write(entity, message, expected_repo=entity.repo)
   except UncertainPostError as e:
       # exit 6；提醒勿自動重送、用 angareion log 確認
   except BackendError as e:
       # 含現頁滿換頁失敗(SuccessorError)、refresh 換 repo、POST 401/403/404 等
       # 全部 exit 2，stderr 附「已上傳 {uploaded} 張」；401/403/404 寫明權限問題
   ```
- **換頁沿用與不重送**：`PageWriter.write` 只在 `ChannelFullError` / `WriteRefusedError`（403/422 明確拒絕）重試，重試沿用同一個 `message` 物件與 `urls`，不重傳圖片；`UncertainPostError` 直接穿透回 `cmd_send`（exit `6`，不重送）。
- **純文字零變化**：`cmd_send` 不帶 `--image` 時不接 `UncertainPostError`，它照既有 `except BackendError` 回 `2` 且 stderr 文字不變；`_request` 預設 `uncertain=False`，GET 與其他呼叫型別不變。
- **註**：上傳／貼留言的 `401`／`403`／`404`（非限流）回 `2`（stderr 註明權限問題與已上傳幾張），已和 MyAiEntry 確認；`5` 只留給查 repo 那一步。

## 3. 上傳前長度計算與逾時

- 圖片行 `![圖片 n](https://github.com/user-attachments/assets/<36字小寫UUID>)` 長度固定 `88` 字元（URL 固定 `79` 字元），附加區段對 `k` 張圖固定 `1 + 89 * k` 字元。直接用 `PLACEHOLDER_ASSET_URL` 交給 `serialize_message()` 計算，不另寫公式。
- `UPLOAD_TIMEOUT_SECONDS = 120.0`，**只套在上傳 POST**；repo 檢查與貼留言維持 `transport.HTTP_TIMEOUT_SECONDS = 30.0`（`UsageTransport` 會原樣轉傳 `timeout`）。

## 4. 契約測試對應

新增 `tests/unit/test_angareion_send_image.py`（開頭 `import _guard`，假 `transport`，不連網、不讀憑證）：

| 契約 | 測試名（層級／斷言） | 怎麼改壞會轉紅 |
|---|---|---|
| C-880-1 | `test_repo_check_non_private_or_auth_exits_5_no_upload`（CLI 層：`private: false`、`401`、非限流 `403`、`404`、`id` 非正整數 → exit `5`、上傳 0 次） | 拿掉 `private is not True` 或把 `404` 歸成 `2` |
| C-880-1 | `test_repo_check_5xx_ratelimit_network_exits_2_no_upload`（CLI 層：`500`、`429`、限流 `403`、連線例外 → exit `2`、上傳 0 次） | 把 repo 檢查錯誤全回 `5` 或繼續上傳 |
| C-880-2 | `test_image_validation_rejects_bad_magic_size_count_nonregular`（CLI 層：假文字改名 `.png`、`10 MiB + 1`、9 張、目錄 → exit `1`、零網路呼叫） | 改看副檔名、放寬上限、未檢查一般檔 |
| C-880-3 | `test_preupload_rejects_unclosed_fence_and_too_long_message`（CLI 層：未閉合 ```` ``` ````／`~~~`、加圖片行後恰 `65537` 字 → exit `1`、上傳 0 次） | 略過 `has_unclosed_fence` 或上傳前未計圖片行 |
| C-880-4 | `test_upload_timeout_or_5xx_exits_6_no_retry`（CLI 層：逾時、斷線、`500`、非 `TimeoutError`／`ConnectionError` 例外如 `IncompleteRead` → 上傳只 1 次、exit `6`、未貼留言） | 自動重試、縮小例外型別、或回 `2` |
| C-880-4 | `test_upload_second_422_or_bad_url_exits_2_no_post_reports_count`（CLI 層：第 2 張 `422` 或第 1 張 `201` 但壞 `url` → 未貼留言、exit `2`、stderr 含「已上傳 1 張」） | 部分失敗仍貼留言、或未計入已上傳 |
| C-880-4 | `test_comment_post_uncertain_exits_6_no_retry`（CLI 層：貼留言 POST 遇逾時、`502`、`IncompleteRead` → 只 POST 留言 1 次、不重傳、exit `6`） | 重試貼留言、縮小例外型別、或回 `2` |
| C-880-4（H2） | `test_post_page_full_cannot_rollover_exits_2_reports_count`（CLI 層：上傳成功後現頁滿且換頁失敗 → `SuccessorError` 被接住、exit `2`、stderr 含「已上傳 N 張」） | 漏包上傳後 `except BackendError` |
| C-880-5 | `test_posted_body_image_lines_match_contract_regex`（CLI 層：以定稿正則 `fullmatch` 驗送出 body 末尾每行，本文去尾換行並隔 `\n\n`） | 圖片行格式／編號／換行改壞 |
| C-880-6 | `test_errors_never_leak_token_or_signed_url`（組字假 token 走失敗路徑 → stdout/stderr 不含 token、`Authorization` 值或簽章網址） | 拿掉 `mask_token` 或印出原始例外／header |
| 換頁沿用（L4） | `test_rollover_reuses_same_urls_without_reupload`（**page-writer 層**：自造 retired 頁＋`Date`，舊頁補寫被拒改寫現頁 → 不重傳、兩次 POST 含相同 URLs） | 換頁重送時重新上傳 |
| 契約第 6 點（M2） | `test_rollover_refresh_to_other_repo_refuses_post`（page-writer / CLI 層：現頁滿、registry 不一致、`refresh` 回 `owner/other` → 留言 POST 0 次、exit `2`、stderr 含「已上傳 N 張」） | 拿掉 `expected_repo` 守門 |
| 非 GitHub | `test_non_github_backend_exits_2_no_upload`（CLI 層：非 `GitHubIssuesBackend` → exit `2`、零上傳、零貼留言） | 未檢查 `isinstance(app.backend, GitHubIssuesBackend)` |
| 純文字不變（M1） | `test_plain_text_send_5xx_still_exits_2`（CLI 層：不帶 `--image` 遇 `500` → exit `2` **且** stderr 完全等於 `Error: Failed to send to channel 'general': HTTP 500` 加換行） | 誤改純文字 exit code 或 stderr 文字 |

## 5. 使用說明、PR 切分與探針處置

- **使用說明**：更新 `src/angareion/cli.py`（`--image` help）、`skills/angareion/SKILL.md`、`docs/angareion.md`（用法、結束碼 `5`／`6`、回 `6` 用 `angareion log` 查、隱私／不可刪除／EXIF 地點提醒）。只新增、不刪改 `test_angareion_docs.py`／`test_angareion_skill.py` 鎖住的既有字句。`aicomm send` **不轉** `--image`。
- **1 個 PR**（分支 `feat-1033-send-image`）：`src/angareion/images.py`、最小修改 `github.py`／`rollover.py`／`client.py`／`cli.py`、`tests/unit/test_angareion_send_image.py`、文件更新。
- **刪探針**：同 PR 刪除 `scripts/probe_image_upload.py` 與 `tests/unit/test_probe_image_upload_1030.py`（#880 定稿：探針不保留長期入口）。驗收改用正式 `angareion send --image` 送 PNG／JPEG，再用不進 repo 的一次性腳本讀回 `body_html` 下載比對 sha256。
