"""Image validation, private-repo check, and upload for `angareion send --image` (#1033, #1074)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import hashlib
import math
from pathlib import Path
import re
import time
from typing import NamedTuple

from angareion.backend import BackendError
from angareion.config import mask_token
from angareion.messages import MessageValidationError
from angareion.transport import HttpResponse, HttpTransport, whole_seconds

MAX_IMAGES = 100
MAX_IMAGE_BYTES = 10 * 1024 * 1024
UPLOAD_TIMEOUT_SECONDS = 120.0
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_BACKOFF_SECONDS = 60.0  # when no usable header: 60, 120, 240
TRANSIENT_RETRY_DELAYS = (2.0, 8.0)  # its length is the retry count for timeouts, transport errors, 5xx
MAX_TOTAL_WAIT_SECONDS = 900.0  # retry waits only, summed over the whole batch
UPLOAD_SPACING_SECONDS = 1.0  # between two consecutive images; not counted in the 900 s
ASSET_URL_RE = re.compile(
    r"https://github\.com/user-attachments/assets/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
PLACEHOLDER_ASSET_URL = (
    "https://github.com/user-attachments/assets/00000000-0000-0000-0000-000000000000"
)
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_USER_AGENT = "Angareion/0.2.0"
_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")


class CheckedImage(NamedTuple):
    """One image that passed the checks: its path, extension, and sha256 (the bytes are not kept)."""

    path: str
    ext: str  # "png" or "jpg"
    sha256: str


class ImageSendError(BackendError):
    """Failure in the `--image` path carrying the contract exit code (2, 5, or 6)."""

    def __init__(self, message: str, *, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _read_image(raw: str) -> tuple[bytes, str]:
    """Read one image once: regular file, <= 10 MiB, PNG or JPEG magic bytes. Returns (bytes, ext)."""
    p = Path(raw)
    if not p.is_file():
        raise MessageValidationError(f"不是一般檔案或不存在: {raw}")
    try:
        with p.open("rb") as f:
            data = f.read(MAX_IMAGE_BYTES + 1)
    except OSError as e:
        raise MessageValidationError(f"讀取圖片失敗 ({raw}): {type(e).__name__}") from e
    if len(data) > MAX_IMAGE_BYTES:
        raise MessageValidationError(f"圖片超過 10 MiB 上限: {raw}")
    if data.startswith(_PNG_MAGIC):
        return data, "png"
    if data.startswith(_JPEG_MAGIC):
        return data, "jpg"
    raise MessageValidationError(f"不支援的圖片格式（只收 PNG／JPEG）: {raw}")


def _check_one(raw: str) -> CheckedImage:
    # The bytes live only in this frame: they are released before the next image is read.
    data, ext = _read_image(raw)
    return CheckedImage(path=raw, ext=ext, sha256=hashlib.sha256(data).hexdigest())


def check_images(paths: Sequence[str]) -> list[CheckedImage]:
    """Check the count first (no file is read if it is too large), then every image; keep (path, ext, sha256) only.

    Nothing is uploaded here, so a bad image anywhere means no network call at all (#1074 C-1, C-2).
    """
    if len(paths) > MAX_IMAGES:
        raise MessageValidationError(f"最多 {MAX_IMAGES} 張圖片，收到 {len(paths)} 張")
    return [_check_one(raw) for raw in paths]


def has_unclosed_fence(body: str) -> bool:
    """Return True if `body` ends inside an unclosed ``` or ~~~ fenced code block."""
    fence_char: str | None = None
    fence_len = 0
    for line in body.splitlines():
        if fence_char is None:
            m = _FENCE_OPEN_RE.match(line)
            if m:
                marker = m.group(1)
                fence_char = marker[0]
                fence_len = len(marker)
        else:
            m = re.match(rf"^[ ]{{0,3}}({re.escape(fence_char)}{{{fence_len},}})[ \t]*$", line)
            if m:
                fence_char = None
                fence_len = 0
    return fence_char is not None


def append_image_lines(body: str, urls: Sequence[str]) -> str:
    """Append contract-formatted image markdown lines after stripping trailing CR/LF."""
    lines = "\n".join(f"![圖片 {i}]({u})" for i, u in enumerate(urls, 1))
    return body.rstrip("\r\n") + "\n\n" + lines


def _is_rate_limit(resp: HttpResponse) -> bool:
    if resp.status == 429:
        return True
    if resp.status != 403:
        return False
    remaining = resp.headers.get("x-ratelimit-remaining")
    if remaining is not None and remaining.strip() == "0":
        return True
    if resp.headers.get("retry-after") is not None:
        return True
    text = resp.body.decode("utf-8", "replace").lower()
    return "secondary rate limit" in text


def verify_private_repo(
    transport: HttpTransport, base_url: str, repo: str, token: str
) -> int:
    """Confirm `GET {base_url}/repos/{repo}` is 200, `private is True`, and return positive `id`."""
    url = f"{base_url.rstrip('/')}/repos/{repo}"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"token {token}",
        "User-Agent": _USER_AGENT,
    }
    try:
        resp = transport.request("GET", url, headers=headers)
    except Exception as e:
        raise ImageSendError(
            mask_token(f"檢查 repo 權限失敗: {type(e).__name__}", token), exit_code=2
        ) from e
    if _is_rate_limit(resp):
        raise ImageSendError(f"檢查 repo 遇限流 (HTTP {resp.status})", exit_code=2)
    if resp.status in (401, 403, 404):
        raise ImageSendError(
            f"無法存取或確認 repo 為私有 (HTTP {resp.status})；請檢查 repo 權限或設定",
            exit_code=5,
        )
    if resp.status != 200:
        raise ImageSendError(f"檢查 repo 失敗 (HTTP {resp.status})", exit_code=2)
    try:
        data = resp.json()
    except ValueError as e:
        raise ImageSendError("檢查 repo 回傳非 JSON", exit_code=2) from e
    if not isinstance(data, dict) or data.get("private") is not True:
        raise ImageSendError("目標 repo 不是私有，已取消上傳", exit_code=5)
    repo_id = data.get("id")
    if not isinstance(repo_id, int) or isinstance(repo_id, bool) or repo_id <= 0:
        raise ImageSendError("目標 repo 的 id 非正整數，已取消上傳", exit_code=5)
    return repo_id


class _RetryBudget:
    """Retry waiting spent across one upload batch; the 1 s spacing between images is not counted."""

    def __init__(self) -> None:
        self.spent = 0.0


def _give_up(index: int, total: int, uploaded: int, text: str, code: int) -> ImageSendError:
    """The upload-phase failure text: every one says the comment was not posted and how far the batch got."""
    return ImageSendError(
        f"第 {index} 張{text}；留言沒有貼出；已上傳 {uploaded} 張（共 {total} 張）",
        exit_code=code,
    )


def _rate_wait(resp: HttpResponse, now_s: float, retry_no: int) -> int:
    """Seconds to wait before a rate-limit retry: retry-after; else reset - now + 1 when remaining is 0; else 60/120/240."""
    retry_after = whole_seconds(resp.headers.get("retry-after"))
    if retry_after is not None:
        return retry_after
    reset = whole_seconds(resp.headers.get("x-ratelimit-reset"))
    remaining = resp.headers.get("x-ratelimit-remaining")
    if reset is not None and remaining is not None and remaining.strip() == "0":
        return max(1, math.ceil(reset - now_s + 1))
    return int(RATE_LIMIT_BACKOFF_SECONDS * 2 ** (retry_no - 1))


def _upload_one(
    transport: HttpTransport,
    repo_id: int,
    img: CheckedImage,
    token: str,
    *,
    index: int,
    total: int,
    report: Callable[[str], None],
    sleeper: Callable[[float], None],
    now: Callable[[], float],
    budget: _RetryBudget,
) -> str:
    """Re-read one image, check its sha256, POST it, and retry per the contract; return its asset URL.

    The same bytes are reused for every retry, and they are released when this returns.
    """
    done = index - 1
    try:
        data, _ = _read_image(img.path)
    except MessageValidationError as e:
        # Exit 1 (input validation), not a network failure; the path is not echoed here.
        raise MessageValidationError(
            f"第 {index} 張重讀失敗（檔案可能已被刪除、改名或換成其他內容）；"
            f"留言沒有貼出；已上傳 {done} 張（共 {total} 張）"
        ) from e
    if hashlib.sha256(data).hexdigest() != img.sha256:
        raise MessageValidationError(
            f"第 {index} 張圖片內容與檢查時不同（檔案已被改動）；留言沒有貼出；已上傳 {done} 張（共 {total} 張）"
        )

    mime = "image/png" if img.ext == "png" else "image/jpeg"
    url = (
        f"https://uploads.github.com/user-attachments/assets"
        f"?name=image-{index}.{img.ext}&content_type={mime}&repository_id={repo_id}"
    )
    headers = {
        "Content-Type": "application/octet-stream",
        "Accept": "application/vnd.github+json",
        "Authorization": f"token {token}",
        "User-Agent": _USER_AGENT,
    }
    rate_retries = 0
    transient_retries = 0
    while True:
        resp: HttpResponse | None = None
        exc_name: str | None = None
        try:
            resp = transport.request(
                "POST",
                url,
                headers=headers,
                body=data,
                timeout=UPLOAD_TIMEOUT_SECONDS,
            )
        except Exception as e:
            exc_name = type(e).__name__
        if resp is not None and 200 <= resp.status < 300:
            break

        if resp is None or 500 <= resp.status < 600:
            what = (
                f"上傳結果不確定 ({exc_name})" if resp is None
                else f"上傳結果不確定 (HTTP {resp.status})"
            )
            limit = len(TRANSIENT_RETRY_DELAYS)
            if transient_retries == limit:
                raise _give_up(
                    index, total, done,
                    f"{what}；重傳 {limit} 次仍失敗；請勿自動重送", 6,
                )
            wait = TRANSIENT_RETRY_DELAYS[transient_retries]
            transient_retries += 1
            retry_no, label, code = transient_retries, "uncertain", 6
            failure_text = f"{what}；請勿自動重送"
        elif _is_rate_limit(resp):
            if rate_retries == RATE_LIMIT_RETRIES:
                raise _give_up(
                    index, total, done,
                    f"上傳遇限流 (HTTP {resp.status})；重傳 {RATE_LIMIT_RETRIES} 次仍失敗", 2,
                )
            rate_retries += 1
            wait = _rate_wait(resp, now(), rate_retries)
            retry_no, label, code = rate_retries, "rate-limit", 2
            failure_text = f"上傳遇限流 (HTTP {resp.status})"
            limit = RATE_LIMIT_RETRIES
        else:
            if resp.status in (401, 403, 404):
                reason = "被拒（權限問題）"
            else:
                reason = "失敗"
            raise _give_up(index, total, done, f"上傳{reason} (HTTP {resp.status})", 2)

        if budget.spent + wait > MAX_TOTAL_WAIT_SECONDS:
            raise _give_up(
                index, total, done,
                f"{failure_text}；需再等 {math.ceil(wait)} 秒，超過整批上限 900 秒",
                code,
            )
        budget.spent += wait
        report(f"progress: image {index}/{total} retry {retry_no}/{limit} in {math.ceil(wait)}s ({label})")
        sleeper(wait)

    # A 2xx answer counts as uploaded even when its body is bad (as before #1074).
    uploaded = index
    try:
        payload = resp.json()
    except ValueError as e:
        raise _give_up(index, total, uploaded, "上傳回傳非 JSON", 2) from e
    asset_url = payload.get("url") if isinstance(payload, dict) else None
    if not isinstance(asset_url, str) or not ASSET_URL_RE.fullmatch(asset_url):
        raise _give_up(index, total, uploaded, "上傳回傳的附件網址不合格式", 2)
    report(f"progress: image {index}/{total} uploaded")
    return asset_url


def upload_images(
    transport: HttpTransport,
    repo_id: int,
    images: Sequence[CheckedImage],
    token: str,
    *,
    report: Callable[[str], None],
    sleeper: Callable[[float], None] = time.sleep,
    now: Callable[[], float] = time.time,
) -> list[str]:
    """Upload the checked images in order and return their asset URLs; the caller posts only if this returns.

    Each image is read, verified and POSTed inside `_upload_one`, so one image's bytes exist at a time.
    Before every image after the first, `sleeper(UPLOAD_SPACING_SECONDS)` is called. Rate limits and
    transient failures are retried within the per-image counts and the batch-wide 900 s of retry waiting.
    """
    urls: list[str] = []
    budget = _RetryBudget()
    for index, img in enumerate(images, 1):
        if index > 1:
            sleeper(UPLOAD_SPACING_SECONDS)
        urls.append(
            _upload_one(
                transport,
                repo_id,
                img,
                token,
                index=index,
                total=len(images),
                report=report,
                sleeper=sleeper,
                now=now,
                budget=budget,
            )
        )
    return urls
