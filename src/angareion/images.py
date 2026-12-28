"""Image validation, private-repo check, and upload for `angareion send --image` (#1033)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from typing import NamedTuple

from angareion.backend import BackendError
from angareion.config import mask_token
from angareion.messages import MessageValidationError
from angareion.transport import HttpResponse, HttpTransport

MAX_IMAGES = 8
MAX_IMAGE_BYTES = 10 * 1024 * 1024
UPLOAD_TIMEOUT_SECONDS = 120.0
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


class PreparedImage(NamedTuple):
    """One validated image held in memory so it is read only once."""

    data: bytes
    ext: str  # "png" or "jpg"


class ImageSendError(BackendError):
    """Failure in the `--image` path carrying the contract exit code (2, 5, or 6)."""

    def __init__(self, message: str, *, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def load_images(paths: Sequence[str]) -> list[PreparedImage]:
    """Validate count, regular file, size (<= 10 MiB), and PNG/JPEG magic bytes; read each once."""
    if len(paths) > MAX_IMAGES:
        raise MessageValidationError(f"最多 {MAX_IMAGES} 張圖片，收到 {len(paths)} 張")
    result: list[PreparedImage] = []
    for raw in paths:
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
            ext = "png"
        elif data.startswith(_JPEG_MAGIC):
            ext = "jpg"
        else:
            raise MessageValidationError(f"不支援的圖片格式（只收 PNG／JPEG）: {raw}")
        result.append(PreparedImage(data=data, ext=ext))
    return result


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
    try:
        text = resp.text().lower()
    except Exception:
        text = ""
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


def upload_images(
    transport: HttpTransport,
    repo_id: int,
    images: Sequence[PreparedImage],
    token: str,
) -> list[str]:
    """Upload each image once without retrying; return their validated asset URLs."""
    urls: list[str] = []
    uploaded = 0
    for i, img in enumerate(images, 1):
        mime = "image/png" if img.ext == "png" else "image/jpeg"
        url = (
            f"https://uploads.github.com/user-attachments/assets"
            f"?name=image-{i}.{img.ext}&content_type={mime}&repository_id={repo_id}"
        )
        headers = {
            "Content-Type": "application/octet-stream",
            "Accept": "application/vnd.github+json",
            "Authorization": f"token {token}",
            "User-Agent": _USER_AGENT,
        }
        try:
            resp = transport.request(
                "POST",
                url,
                headers=headers,
                body=img.data,
                timeout=UPLOAD_TIMEOUT_SECONDS,
            )
        except Exception as e:
            raise ImageSendError(
                mask_token(
                    f"第 {i} 張上傳結果不確定 ({type(e).__name__})；請勿自動重送，"
                    f"已上傳 {uploaded} 張",
                    token,
                ),
                exit_code=6,
            ) from e
        if 500 <= resp.status < 600:
            raise ImageSendError(
                f"第 {i} 張上傳結果不確定 (HTTP {resp.status})；請勿自動重送，已上傳 {uploaded} 張",
                exit_code=6,
            )
        if _is_rate_limit(resp):
            reason = f"遇限流 (HTTP {resp.status})"
        elif resp.status in (401, 403, 404):
            reason = f"被拒（權限問題，HTTP {resp.status}）"
        elif not (200 <= resp.status < 300):
            reason = f"失敗 (HTTP {resp.status})"
        else:
            reason = ""
        if reason:
            raise ImageSendError(f"第 {i} 張上傳{reason}；已上傳 {uploaded} 張", exit_code=2)
        uploaded += 1
        try:
            data = resp.json()
        except ValueError as e:
            raise ImageSendError(f"第 {i} 張上傳回傳非 JSON；已上傳 {uploaded} 張", exit_code=2) from e
        asset_url = data.get("url") if isinstance(data, dict) else None
        if not isinstance(asset_url, str) or not ASSET_URL_RE.fullmatch(asset_url):
            raise ImageSendError(
                f"第 {i} 張上傳回傳的附件網址不合格式；已上傳 {uploaded} 張",
                exit_code=2,
            )
        urls.append(asset_url)
    return urls
