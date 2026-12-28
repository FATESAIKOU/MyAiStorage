"""Standalone probe script for MyAiStorage#1030 (GitHub user-attachments image upload).

Stdlib + angareion.config only. Do NOT run with real credentials without approval.
"""

from __future__ import annotations

import argparse
from html.parser import HTMLParser
import json
import re
import struct
import sys
from typing import Any
import urllib.error
from urllib.parse import urlparse
import urllib.request
import zlib

from angareion.config import load_config, load_token, mask_token

HTTP_TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 1024 * 1024
USER_AGENT = "MyAiStorage-Probe-1030/0.1"

ASSET_URL_RE = re.compile(
    r"https://github\.com/user-attachments/assets/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
COMMENT_LAST_LINE_RE = re.compile(
    r"!\[圖片 \d+\]\(https://github\.com/user-attachments/assets/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\)"
)
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
ORPHAN_NOTE = "可能已留下 1 個刪不掉的附件"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Never follow redirects so credentials cannot travel to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _ImgSrcParser(HTMLParser):
    """Extract all <img src=...> attributes from body_html."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.srcs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "img":
            for k, v in attrs:
                if k.lower() == "src" and v:
                    self.srcs.append(v)


def make_solid_png(width: int = 2, height: int = 2, rgb: tuple[int, int, int] = (255, 0, 0)) -> bytes:
    """Create a minimal solid-color RGB PNG in memory with no text or metadata."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    row = b"\x00" + bytes(rgb) * width
    raw = row * height
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _format_exc(exc: BaseException) -> str:
    code = getattr(exc, "code", None)
    name = type(exc).__name__
    if code is not None:
        return f"{name}(code={code})"
    return name


def _read_limited(resp: Any, limit: int = MAX_RESPONSE_BYTES) -> bytes:
    data = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError("response too large")
    return data


def _http_request(
    opener: Any,
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    body: bytes | None = None,
    timeout: float = HTTP_TIMEOUT_SECONDS,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None)
            if status is None:
                status = resp.getcode()
            return int(status), _read_limited(resp)
    except urllib.error.HTTPError as e:
        e.close()
        return int(e.code), b""


def _is_pos_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _validate_repo(repo: str) -> bool:
    return REPO_RE.fullmatch(repo) is not None


def _log(msg: str, token: str = "") -> None:
    print(mask_token(msg, token) if token else msg)


def _stop(step: str, status: int | None, reason: str, *, after_upload: bool, token: str = "") -> int:
    st = str(status) if status is not None else "-"
    suffix = f"；{ORPHAN_NOTE}" if after_upload else ""
    _log(f"[{step}] status={st} 停止: {reason}{suffix}", token)
    return 2


def run_probe(repo: str, issue: int, opener: Any | None = None) -> int:
    if opener is None:
        opener = urllib.request.build_opener(_NoRedirectHandler())

    token = ""
    try:
        cfg = load_config()
        token = load_token(cfg)
    except Exception as exc:
        return _stop("0-auth", None, _format_exc(exc), after_upload=False)

    api_headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"token {token}",
        "User-Agent": USER_AGENT,
    }

    # 1. Generate small solid PNG in memory
    png = make_solid_png()
    _log(f"[1-png] status=- ok ({len(png)} bytes)", token)

    # 2. Verify repository is private and get numeric id
    try:
        st, body = _http_request(
            opener, "GET", f"https://api.github.com/repos/{repo}", headers=api_headers
        )
    except Exception as exc:
        return _stop("2-repo", None, _format_exc(exc), after_upload=False, token=token)
    if st != 200:
        return _stop("2-repo", st, "非 200", after_upload=False, token=token)
    try:
        repo_data = json.loads(body.decode("utf-8"))
    except Exception as exc:
        return _stop("2-repo", st, _format_exc(exc), after_upload=False, token=token)
    if not isinstance(repo_data, dict) or repo_data.get("private") is not True:
        return _stop("2-repo", st, "非私有 repo", after_upload=False, token=token)
    repo_id = repo_data.get("id")
    if not _is_pos_int(repo_id):
        return _stop("2-repo", st, "repo id 非正整數", after_upload=False, token=token)
    _log(f"[2-repo] status={st} ok", token)

    # 3. Upload PNG to user-attachments/assets
    upload_url = (
        f"https://uploads.github.com/user-attachments/assets"
        f"?name=probe.png&content_type=image/png&repository_id={repo_id}"
    )
    upload_headers = {
        "Content-Type": "application/octet-stream",
        "Accept": "application/vnd.github+json",
        "Authorization": f"token {token}",
        "User-Agent": USER_AGENT,
    }
    try:
        st, body = _http_request(opener, "POST", upload_url, headers=upload_headers, body=png)
    except Exception as exc:
        return _stop("3-upload", None, _format_exc(exc), after_upload=True, token=token)
    if not (200 <= st < 300):
        return _stop("3-upload", st, "上傳非 2xx", after_upload=True, token=token)
    try:
        upload_data = json.loads(body.decode("utf-8"))
    except Exception as exc:
        return _stop("3-upload", st, _format_exc(exc), after_upload=True, token=token)
    asset_url = upload_data.get("url") if isinstance(upload_data, dict) else None
    if not isinstance(asset_url, str) or not ASSET_URL_RE.fullmatch(asset_url):
        return _stop("3-upload", st, "附件網址不合格式", after_upload=True, token=token)
    _log(f"[3-upload] status={st} ok", token)

    # 4. Post comment and read it back
    comment_body = f"上傳測試，可忽略\n\n![圖片 1]({asset_url})"
    post_headers = dict(api_headers)
    post_headers["Content-Type"] = "application/json"
    try:
        st, body = _http_request(
            opener,
            "POST",
            f"https://api.github.com/repos/{repo}/issues/{issue}/comments",
            headers=post_headers,
            body=json.dumps({"body": comment_body}, ensure_ascii=False).encode("utf-8"),
        )
    except Exception as exc:
        return _stop("4-comment-post", None, _format_exc(exc), after_upload=True, token=token)
    if not (200 <= st < 300):
        return _stop("4-comment-post", st, "留言非 2xx", after_upload=True, token=token)
    try:
        comment_data = json.loads(body.decode("utf-8"))
    except Exception as exc:
        return _stop("4-comment-post", st, _format_exc(exc), after_upload=True, token=token)
    comment_id = comment_data.get("id") if isinstance(comment_data, dict) else None
    if not _is_pos_int(comment_id):
        return _stop("4-comment-post", st, "comment id 非正整數", after_upload=True, token=token)
    _log(f"[4-comment-post] status={st} ok", token)

    comment_api_url = f"https://api.github.com/repos/{repo}/issues/comments/{comment_id}"
    try:
        st, body = _http_request(opener, "GET", comment_api_url, headers=api_headers)
    except Exception as exc:
        return _stop("4-comment-read", None, _format_exc(exc), after_upload=True, token=token)
    if st != 200:
        return _stop("4-comment-read", st, "讀回留言非 200", after_upload=True, token=token)
    try:
        readback = json.loads(body.decode("utf-8"))
    except Exception as exc:
        return _stop("4-comment-read", st, _format_exc(exc), after_upload=True, token=token)
    rb_body = readback.get("body") if isinstance(readback, dict) else None
    if not isinstance(rb_body, str) or not rb_body.splitlines():
        return _stop("4-comment-read", st, "讀回 body 非預期", after_upload=True, token=token)
    if not COMMENT_LAST_LINE_RE.fullmatch(rb_body.splitlines()[-1]):
        return _stop("4-comment-read", st, "讀回 body 最後一行不合格式", after_upload=True, token=token)
    _log(f"[4-comment-read] status={st} ok", token)

    # 5a. Unauthenticated GET on asset URL must return 404
    no_auth_headers = {"User-Agent": USER_AGENT}
    try:
        st, _ = _http_request(opener, "GET", asset_url, headers=no_auth_headers)
    except Exception as exc:
        return _stop("5a-asset-unauth", None, _format_exc(exc), after_upload=True, token=token)
    if st != 404:
        return _stop("5a-asset-unauth", st, "預期 404", after_upload=True, token=token)
    _log(f"[5a-asset-unauth] status={st} ok (404)", token)

    # 5b. Fetch comment body_html and download signed image without Authorization
    html_headers = {
        "Accept": "application/vnd.github.html+json",
        "Authorization": f"token {token}",
        "User-Agent": USER_AGENT,
    }
    try:
        st, body = _http_request(opener, "GET", comment_api_url, headers=html_headers)
    except Exception as exc:
        return _stop("5b-comment-html", None, _format_exc(exc), after_upload=True, token=token)
    if st != 200:
        return _stop("5b-comment-html", st, "讀取 body_html 非 200", after_upload=True, token=token)
    try:
        html_data = json.loads(body.decode("utf-8"))
    except Exception as exc:
        return _stop("5b-comment-html", st, _format_exc(exc), after_upload=True, token=token)
    body_html = html_data.get("body_html") if isinstance(html_data, dict) else None
    if not isinstance(body_html, str):
        return _stop("5b-comment-html", st, "沒找到 body_html", after_upload=True, token=token)
    try:
        parser = _ImgSrcParser()
        parser.feed(body_html)
    except Exception as exc:
        return _stop("5b-comment-html", st, _format_exc(exc), after_upload=True, token=token)
    if not parser.srcs:
        return _stop("5b-comment-html", st, "沒找到", after_upload=True, token=token)
    img_src = parser.srcs[0]
    try:
        parsed = urlparse(img_src)
        host = (parsed.hostname or "").lower()
    except Exception as exc:
        return _stop("5b-image-fetch", None, _format_exc(exc), after_upload=True, token=token)
    if parsed.scheme != "https" or not host.endswith(".githubusercontent.com"):
        return _stop("5b-image-fetch", None, "簽章主機不符", after_upload=True, token=token)
    _log(f"[5b-comment-html] status={st} ok (found img src)", token)

    try:
        st, img_bytes = _http_request(opener, "GET", img_src, headers=no_auth_headers)
    except Exception as exc:
        return _stop("5b-image-fetch", None, _format_exc(exc), after_upload=True, token=token)
    if not (200 <= st < 300):
        return _stop("5b-image-fetch", st, "抓圖非 2xx", after_upload=True, token=token)
    same = img_bytes == png
    if not same:
        return _stop("5b-image-fetch", st, "位元組不相同", after_upload=True, token=token)
    _log(f"[5b-image-fetch] status={st} ok (bytes_match=True)", token)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe GitHub user-attachments image upload (#1030)")
    parser.add_argument("--repo", required=True, help="OWNER/REPO")
    parser.add_argument("--issue", required=True, type=int, help="Positive issue number")
    parser.add_argument("--execute", action="store_true", help="Actually execute requests")
    args = parser.parse_args(argv)

    if not _validate_repo(args.repo) or not _is_pos_int(args.issue):
        print("[args] status=- 參數錯誤: --repo 需為 OWNER/REPO 且 --issue 需為正整數", file=sys.stderr)
        return 1

    if not args.execute:
        print("DRY-RUN（未帶 --execute，不會讀 token、不會連網）將執行：")
        print("1. 記憶體內產生純色小 PNG（無文字、無中繼資料）")
        print("2. GET repos/{repo} 確認 200、private 為 true、id 為正整數")
        print("3. POST uploads.github.com/user-attachments/assets 上傳 PNG（不重試、不跟重導向）")
        print("4. POST 測試留言到指定 issue 並讀回檢查最後一行格式")
        print("5a. 不帶 Authorization GET 附件網址，預期 404")
        print("5b. 讀取留言 body_html 取 <img src>，僅在 https 且 *.githubusercontent.com 時不帶 Authorization 抓取並比對位元組")
        return 0

    return run_probe(args.repo, args.issue)


if __name__ == "__main__":
    raise SystemExit(main())
