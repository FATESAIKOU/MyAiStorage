# #1033 `angareion send --image` 實作設計

介面、檢查、結束碼與契約 C-880-1～6 依 #880 定稿（不重設計）。本設計走最簡版：不加用量上限、記帳、停用開關或新相依套件，只用標準庫與既有 `angareion` 模組。請求形狀照 worker 實測通過的 `scripts/probe_image_upload.py`（上傳 201；標頭 `Authorization: token`；不跟重導向）。

## 1. 檔案、函式與依賴方向

- **新增 `src/angareion/images.py`**（只放圖片驗證、格式檢查、上傳、組裝圖片行；不碰 `cli`、`client`、`rollover`）：
  - 常數：`MAX_IMAGES = 8`、`MAX_IMAGE_BYTES = 10 * 1024 * 1024`、`UPLOAD_TIMEOUT_SECONDS = 120.0`、`ASSET_URL_RE`（`^https://github\.com/user-attachments/assets/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`）、`PLACEHOLDER_ASSET_URL`（全 `0` UUID）。
  - 資料結構：`PreparedImage(bytes: bytes, ext: str, content_type: str)`（`ext` 為 `"png"` 或 `"jpg"`）；`ImageSendError(BackendError)`，帶 `exit_code: int`（`2`／`5`／`6`），只放分類與原因（含已上傳幾張），不含 token、簽章網址或圖片位元組。
  - `load_images(paths: Sequence[str]) -> list[PreparedImage]`：檢查張數 ≤ 8；對每個路徑以 `os.open(..., O_RDONLY | O_NOFOLLOW)`（或 `lstat` 確認 `S_ISREG` 後 `open`）只讀一次（讀 `MAX_IMAGE_BYTES + 1` bytes 判斷超限）；依 magic bytes 辨識 PNG（`89 50 4E 47 0D 0A 1A 0A`）或 JPEG（`FF D8 FF`）；不合回 `MessageValidationError`（exit `1`）。
  - `has_unclosed_fence(body: str) -> bool`：依 CommonMark 規則掃描 ```` ``` ```` 與 `~~~`（行首 ≤ 3 空白、≥ 3 個相同字元；閉合行需同字元且長度 ≥ 開啟長度、之後僅允許空白），判斷本文結尾是否仍在未閉合 fence 內。
  - `append_image_lines(body: str, urls: Sequence[str]) -> str`：`body.rstrip("\r\n") + "\n\n" + "\n".join(f"![圖片 {i}]({u})" for i, u in enumerate(urls, 1))`。
  - `verify_private_repo(transport: HttpTransport, base_url: str, repo: str, token: str) -> int`：`GET {base_url}/repos/{repo}`（標頭 `Accept: application/vnd.github+json`、`Authorization: token {token}`、`User-Agent`；不跟重導向）。回正整數 `repo_id`。分類：連線／逾時／`5xx`／限流（`429` 或帶 `x-ratelimit-remaining: 0`／`retry-after`／`secondary rate limit` 的 `403`）／非 JSON → `ImageSendError(exit_code=2)`；`401`／非限流 `403`／`404`／`private is not True`／`id` 非正整數 → `ImageSendError(exit_code=5)`。
  - `upload_images(transport: HttpTransport, repo_id: int, images: Sequence[PreparedImage], token: str) -> list[str]`：逐張 `POST https://uploads.github.com/user-attachments/assets?name=image-{n}.{ext}&content_type={content_type}&repository_id={repo_id}`，body 為原始位元組，標頭 `Content-Type: application/octet-stream`、`Accept: application/vnd.github+json`、`Authorization: token {token}`、`User-Agent`，`timeout=UPLOAD_TIMEOUT_SECONDS`。**絕不重試**。追蹤 `uploaded`（含「回 `2xx` 但 `url` 缺漏或不符 `ASSET_URL_RE`」那一張）。傳輸例外或 `5xx` → `ImageSendError(exit_code=6)`（訊息註明不確定，勿自動重送）；限流／`4xx`／`3xx`／非 JSON／`url` 不合格式 → `ImageSendError(exit_code=2)`（訊息寫「已上傳 N 張」）。
  - 既有重用：沿用 `transport.HttpTransport` / `DefaultHttpTransport`（已內建 `_NoRedirectHandler`，見 `src/angareion/transport.py:44-62`）、`config.mask_token`、`messages.serialize_message`、`backend.BackendError`、`cli._rate_limit` 等既有邏輯。建議將 `github.py:209-227` 的限流判斷抽成小 helper（或保留在 `images.py` 以 6 行判定 header，避免讓 `images` 依賴 `GitHubIssuesBackend` 實例）。
- **改 `src/angareion/cli.py`**：
  - 常數：新增 `EXIT_REPO_ACCESS = 5`、`EXIT_UNCERTAIN = 6`（`cli.py:67-73` 旁；`3` 已給 `EXIT_TIMEOUT`）。
  - `build_parser()`（`cli.py:607-626`）：`p_send` 加 `--image`（`action="append"`, `default=[]`, `metavar="PATH"`），更新 help 提示隱私／EXIF／不可刪除。
  - `cmd_send()`（`cli.py:248-284`）：接上帶圖流程（見 §2）；純文字路徑（`not args.image`）一行不改。
  - `main()`（`cli.py:880-881`、`907-909`）：將 `active_backend` 使用的 `transport`（或 `getattr(active_backend, "transport", None)`）與 `base_url` 傳進 `cmd_send`；在 `except BackendError` 前捕捉 `ImageSendError`，印 `mask_token(str(e), token)` 並回 `e.exit_code`。
- **改 `src/angareion/github.py`（最小改動）**：
  - 僅需讓帶 `--image` 貼留言的呼叫能把傳輸例外或 `5xx` 標成 `exit_code=6`（見 §2）。
- **改 `src/angareion/rollover.py`（最小改動）**：
  - `PageWriter.write` 加選用參數 `expected_repo: str | None = None`（預設 `None`，不影響既有呼叫）：僅在 W-9 `MISMATCH` 觸發 `self._refresh(e.channel)`（`rollover.py:265-269`）後檢查 `e.repo != expected_repo`，不符則拋 `ImageSendError(exit_code=2)` 拒絕貼到未查過私有的 repo。
- **依賴方向**：`images → {backend, config, messages, transport}`（無環）；`cli → {images, ...}`；`rollover` 若不想依賴 `images`，可在 `rollover.py:267` 直接拋 `BackendError`（`cmd_send` 僅在帶 `--image` 時轉成明確訊息）。

## 2. `send` 完整路徑與帶圖接法

### 既有純文字路徑（不變）
1. `cmd_send`（`src/angareion/cli.py:248-284`）：驗 `--to`、`--urgency`、`--channel`、`--attach`/`--ref`、`--body`；組 `Message`；呼叫 `serialize_message(message)`（`src/angareion/messages.py:399-424`）檢查總長 ≤ `65536` 並 round-trip 讀回。
2. `app.store.ensure_fresh()`（`cli.py:281`）→ `app.send(args.channel, message)`（`cli.py:282`）→ `Angareion.write(self.store.entity_for(channel), message)`（`src/angareion/client.py:95-102`）。
3. `PageWriter.write(entity, message)`（`src/angareion/rollover.py:212-272`）：
   - 非 `PageBackend`：直接 `self._backend.send(entity, message)`。
   - **A 舊頁補寫窗口**（`rollover.py:219-231`）：`page_size_at` 失敗忽略（W-3）；在窗口內呼叫 `send(page, message)`，只抓 `(ChannelFullError, WriteRefusedError)`（W-4，兩者皆確定未寫入）改寫現頁；**其他 `BackendError` 直接向上拋（W-5）**。
   - **B 現頁**（`rollover.py:234-255`）：`page_size_at` 失敗視 `n=None`（W-7）；達 `PAGE_ROLLOVER_AT` 先 `ensure_successor` 重開迴圈（W-8）；呼叫 `send(current, message)`，只抓 `ChannelFullError`（W-10，確定未寫入）改走換頁；**其他 `BackendError` 直接向上拋（W-11）**。
   - **W-9／W-10 換頁**（`rollover.py:258-272`）：`ensure_successor` 用 `_entity_from_mapping` 保留 `local.repo`（`rollover.py:170-181`）；`MISMATCH` 會呼叫一次 `self._refresh(e.channel)`（`rollover.py:265-269`）。最多 `MAX_RESTARTS = 3`（`rollover.py:47`）。
4. `GitHubIssuesBackend.send`（`src/angareion/github.py:374-394`）：
   - `_request("POST", ...)`（`github.py:247-285`）：傳輸例外包成 `BackendError`（`270-271`）；`401` → `AuthenticationError`；`403`/`429` 限流 → `RateLimitError`；`3xx` → `BackendError`。
   - `200`/`201` 回 `message.id`；`403`/`422` 呼叫 `_refused_send`（`396-421`）回 `ChannelFullError` 或 `WriteRefusedError`（皆確定未寫入）；其他狀態碼（含 `5xx`、其他 `4xx`）拋 `BackendError`（`394`）。
5. 例外在 `cli.py:892-924` 轉成結束碼：`ChannelNotFoundError`／`BackendChoiceError`／`MessageValidationError` → `1`；`ChannelConfigError`／`RegistryError`／`BackendError`／其他未預期例外 → `2`。

### 帶 `--image` 怎麼接（`if args.image:`）
1. **上傳前本地驗證**（失敗回 `1`，零網路呼叫）：
   - `load_images(args.image)`：只讀一次、驗一般檔、magic bytes、≤ 10 MiB、≤ 8 張。
   - `has_unclosed_fence(body)`：未閉合 fence 立刻拒絕。
   - 用 `append_image_lines(body, [PLACEHOLDER_ASSET_URL] * len(images))` 建佔位 `Message`，跑既有 `serialize_message()`（同時驗總長 ≤ 65536 與 front matter round-trip）。
2. **確認後端與 repo**（零上傳）：
   - `app.store.ensure_fresh()` 後解析 `entity = app.store.entity_for(args.channel)`。
   - 檢查後端型別必須為 GitHub：對 `ChannelStore` 檢查 `store.backend(entity.backend).type == "github"`，且 `isinstance(app.backend, GitHubIssuesBackend)`（測試注入非 GitHub fake 時回 `ImageSendError(exit_code=2)`，什麼都不送）。
   - `repo_id = verify_private_repo(app.backend.transport, app.backend.base_url, entity.repo, token)`；不通過回 `5`（或連線／`5xx`／限流回 `2`），不上傳。
3. **上傳圖片**：`urls = upload_images(app.backend.transport, repo_id, images, token)`；任一張失敗都不貼留言（`2` 或 `6`）。
4. **組正式訊息並貼出**：用 `append_image_lines(body, urls)` 替換 `message.content`；呼叫 `app.write(entity, message)`（換頁重試時沿用同一個 `message` 物件與同一批 `urls`，**不重傳**；並帶 `expected_repo=entity.repo` 防止 W-9 `_refresh` 換 repo）。
5. **貼留言 POST 不確定時回 `6` 且不自動重送**：
   - 既有 `PageWriter.write` 只在 `ChannelFullError` / `WriteRefusedError`（403/422 明確拒絕）重試，**不會**在傳輸例外或 `5xx` 重試。
   - 只需區分「貼留言 POST 的傳輸例外 / `5xx`」與其他錯誤：在 `GitHubIssuesBackend.send`（可加選用參數 `uncertain_on_post: bool = False`，或僅由 `cmd_send` 用 `try/except` 判斷——因 `PageWriter.write` 的 W-5／W-11 會把 `BackendError` 原樣拋出，且我們不需改 `ChannelBackend` 協定）：
     - 若在 `GitHubIssuesBackend._request` 的傳輸例外與 `send` 的 `500 <= resp.status < 600` 分支拋出 `UncertainPostError(BackendError)`（或帶屬性 `uncertain = True`），`PageWriter.write` **不捕捉它**，直接拋到 `cmd_send`；純文字 `cmd_send` 不接它，當一般 `BackendError` 回 `2`（**純文字行為零變化**）；帶 `--image` 的 `cmd_send` 接住後印分類／原因並回 `6`（提醒勿自動重送、用 `angareion log` 查）。
     - 註：`_refused_send`（`github.py:396-421`）是 GET `page_size`，不是 POST，就算 GET 失敗也會降級回 `WriteRefusedError`（確定未寫入），不會誤報 `6`。

## 3. 上傳前算訊息總長

每條圖片行固定形狀為 `![圖片 <n>](https://github.com/user-attachments/assets/<36字小寫UUID>)`：
- URL 長度固定 `43 + 36 = 79` 字元。
- 單行固定 `8 + 79 + 1 = 88` 字元（`1 <= n <= 8`）。
- 附加區段對 `k` 張圖固定為 `1 + 89 * k` 字元（`\n\n` + `k` 行 + `k - 1` 個換行）。
- 實作直接用 `append_image_lines(body, [PLACEHOLDER_ASSET_URL] * len(images))` 交給既有 `serialize_message()` 計算與驗證（包含 `body.rstrip("\r\n")` 變化、YAML front matter 與 `MAX_MESSAGE_LENGTH = 65536`），不另寫一套長度公式。

## 4. 上傳逾時

- 既有 `transport.HTTP_TIMEOUT_SECONDS = 30.0`（`src/angareion/transport.py:15`）；10 MiB 在 30 秒內需 ≥ 350 KB/s，慢網路易誤逾時並留下刪不掉的孤兒附件且回 `6`。
- 建議 `UPLOAD_TIMEOUT_SECONDS = 120.0`（10 MiB 下限約 87 KB/s），**只套在上傳 POST**；`GET /repos/{owner}/{repo}` 與貼留言 POST 維持預設 `30.0` 秒。

## 5. 契約測試對應

新增 `tests/unit/test_angareion_send_image.py`（開頭 `import _guard`，使用假 `transport`，不連網、不讀憑證）：

| 契約 | 測試名（斷言） | 怎麼改壞會轉紅 |
|---|---|---|
| C-880-1 | `test_repo_check_non_private_or_auth_exits_5_no_upload`（`private: false`、`401`、非限流 `403`、`404`、`id` 非正整數皆 exit `5` 且上傳呼叫 0 次） | 拿掉 `private is not True` 或把 `404` 歸成 `2` |
| C-880-1 | `test_repo_check_5xx_ratelimit_network_exits_2_no_upload`（`500`、`429`、限流 `403`、連線例外皆 exit `2` 且上傳 0 次） | 把 repo 檢查錯誤全回 `5` 或繼續上傳 |
| C-880-2 | `test_image_validation_rejects_bad_magic_size_count_nonregular`（假文字改名 `.png`、`10 MiB + 1`、9 張、symlink／目錄皆 exit `1` 且零網路呼叫） | 改看副檔名、放寬上限、未用 `O_NOFOLLOW` |
| C-880-3 | `test_preupload_rejects_unclosed_fence_and_too_long_message`（未閉合 ```` ``` ````／`~~~`、以及加上圖片行後恰 `65537` 字皆 exit `1` 且上傳 0 次） | 略過 `has_unclosed_fence` 或上傳前未計入圖片行 |
| C-880-4 | `test_upload_timeout_or_5xx_exits_6_no_retry`（逾時、斷線、`500` 各斷言上傳只呼叫 1 次、exit `6`、未貼留言） | 加自動重試、或把 `5xx`／例外回 `2` |
| C-880-4 | `test_upload_second_422_or_bad_url_exits_2_no_post_reports_count`（第 2 張 `422` → 未貼留言、exit `2`、stderr 含「已上傳 1 張」；第 1 張 `201` 但 `url` 不合格式 → 未貼留言、exit `2`、stderr 含「已上傳 1 張」） | 部分失敗仍貼留言、或未把 bad URL 計入已上傳 |
| C-880-4 | `test_comment_post_uncertain_exits_6_no_retry`（貼留言 POST 遇逾時或 `502` → 只 POST 留言 1 次、上傳不重傳、exit `6`） | 重試貼留言或回 `2` |
| C-880-5 | `test_posted_body_image_lines_match_contract_regex`（以定稿正則 `fullmatch` 驗證送出 body 末尾每一張圖片行，且本文結尾換行已被去掉、隔 `\n\n`） | 圖片行格式／編號／換行改壞 |
| C-880-6 | `test_errors_never_leak_token_or_signed_url`（組字產生假 token，走 `401`、上傳失敗、貼留言例外，斷言 stdout/stderr 皆不含 token） | 拿掉 `mask_token` 或把完整例外訊息印出 |
| 換頁沿用 | `test_rollover_reuses_same_urls_without_reupload`（舊頁補寫回 `422` 換現頁重送：上傳仍只 N 次、兩次留言 POST 含完全相同 URLs） | 換頁重送時重新呼叫上傳 |
| 非 GitHub | `test_non_github_backend_exits_2_no_upload`（非 GitHub 後端 → exit `2`、零上傳、零貼留言） | 未檢查後端型別就上傳 |
| 純文字不變 | `test_plain_text_send_5xx_still_exits_2`（不帶 `--image` 時，貼留言 `500`／逾時仍 exit `2`、不回 `6`） | 誤把純文字 `5xx` 也改成 exit `6` |

## 6. 使用說明更新

- `src/angareion/cli.py`：`p_send` 的 `--image` help 說明「PNG/JPEG、≤10 MiB、最多 8 張、圖刪不掉、送前確認無個資/金鑰/主機資訊、照片可能含拍攝資訊（EXIF 地點）」。
- `skills/angareion/SKILL.md`：補充 `angareion send --image <PATH>` 用法、結束碼 `5`／`6`、回 `6` 後用 `angareion log` 確認、以及上述隱私／不可刪／EXIF 提醒。
- `docs/angareion.md`：同步指令表格與結束碼表，補 `--image` 行為與隱私／不可刪／EXIF 提醒。
- `aicomm send` **不轉** `--image`，不用改 `src/aicomm/` 與 `skills/aicomm/`。
- 注意：`tests/unit/test_angareion_docs.py` 與 `tests/unit/test_angareion_skill.py` 鎖住既有段落關鍵字，改文件時只新增、不刪改既有提醒字句。

## 7. PR 切分與 `scripts/probe_image_upload.py` 處置

- **建議 1 個 PR**（分支 `feat-1033-send-image`）：涵蓋 `src/angareion/images.py`、最小修改 `cli.py`／`github.py`／`rollover.py`、單元測試 `tests/unit/test_angareion_send_image.py`、以及 `--help`／`SKILL.md`／`docs/angareion.md` 更新。量小且邊界單一，不拆多 PR。
- **`scripts/probe_image_upload.py` 應刪除**（#880 定稿寫「探針不保留長期入口」）：連同只測它的 `tests/unit/test_probe_image_upload_1030.py` 一併刪除。可在同一個 PR（確認驗收改用正式指令即可）刪除，免得留死檔。
- **驗收最省做法**：直接在測試頻道用正式指令 `angareion send --image <png>` 與 `--image <jpg>` 各送 1 則（或同一則帶兩張）；再用一支不進 repo 的一次性讀回檢查腳本（取留言 `body_html` 抽 `<img src>`、不帶 `Authorization` 不跟重導向抓圖並比對 sha256），同時驗端點、留言格式與下載位元組一致性，不再保留 repo 內探針腳本。
