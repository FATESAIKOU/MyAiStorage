import _guard  # noqa: F401

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "probe_image_upload.py"
SPEC = importlib.util.spec_from_file_location("probe_image_upload", SCRIPT_PATH)
assert SPEC and SPEC.loader
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)

FAKE_REPO = "example/private-sandbox"
FAKE_ISSUE = 42
FAKE_TOKEN = "fake" + "-token-for-unit-test-1030"
ASSET_UUID = "12345678-1234-5678-1234-567812345678"
ASSET_URL = f"https://github.com/user-attachments/assets/{ASSET_UUID}"
SIGNED_URL = "https://private-user-images.githubusercontent.com/1/2.png?jwt=secret-sig&a=1"
SIGNED_URL_HTML = SIGNED_URL.replace("&", "&amp;")
BODY_LEAK_MARKER = "secret-response-body-1030"


class _FakeResp:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def getcode(self) -> int:
        return self.status

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeOpener:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple[str, str, dict[str, str], bytes | None, float | None]] = []

    def open(self, req, timeout=None):
        headers = {k.lower(): v for k, v in req.header_items()}
        self.calls.append((req.get_method(), req.full_url, headers, req.data, timeout))
        result = self._handler(req.get_method(), req.full_url, headers, req.data)
        if isinstance(result, BaseException):
            raise result
        status, body = result
        return _FakeResp(status, body)


def _patch_auth(monkeypatch):
    monkeypatch.setattr(probe, "load_config", lambda: SimpleNamespace(token_file=Path("/nonexistent")))
    monkeypatch.setattr(probe, "load_token", lambda _cfg: FAKE_TOKEN)


def _assert_no_leaks(capsys):
    out = capsys.readouterr()
    combined = out.out + out.err
    for secret in (FAKE_TOKEN, ASSET_URL, ASSET_UUID, SIGNED_URL, "secret-sig", FAKE_REPO, BODY_LEAK_MARKER):
        assert secret not in combined, f"leaked {secret!r} in output: {combined!r}"
    return combined


def test_dry_run_no_network_no_token(monkeypatch, capsys):
    def fail(*_a, **_k):
        raise AssertionError("must not read config/token or hit network")

    monkeypatch.setattr(probe, "load_config", fail)
    monkeypatch.setattr(probe, "load_token", fail)
    rc = probe.main(["--repo", FAKE_REPO, "--issue", str(FAKE_ISSUE)])
    assert rc == 0
    _assert_no_leaks(capsys)


@pytest.mark.parametrize("argv", [
    ["--repo", "badrepo", "--issue", "1"],
    ["--repo", "a/b/c", "--issue", "1"],
    ["--repo", "a/b", "--issue", "0"],
    ["--repo", "a/b", "--issue", "-3"],
    ["--repo", "a/b?x=1", "--issue", "1"],
    ["--repo", "a/b#frag", "--issue", "1"],
    ["--repo", "a/ b", "--issue", "1"],
])
def test_bad_args_exit_1(argv):
    assert probe.main(argv) == 1


def test_happy_path(monkeypatch, capsys):
    _patch_auth(monkeypatch)
    png = probe.make_solid_png()

    def handler(method, url, headers, data):
        if method == "GET" and url == f"https://api.github.com/repos/{FAKE_REPO}":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        if method == "POST" and url.startswith("https://uploads.github.com/user-attachments/assets?"):
            return 201, json.dumps({"url": ASSET_URL}).encode()
        if method == "POST" and url == f"https://api.github.com/repos/{FAKE_REPO}/issues/{FAKE_ISSUE}/comments":
            return 201, json.dumps({"id": 777}).encode()
        if method == "GET" and url == f"https://api.github.com/repos/{FAKE_REPO}/issues/comments/777":
            if headers.get("accept") == "application/vnd.github.html+json":
                return 200, json.dumps({"body_html": f'<p><img src="{SIGNED_URL_HTML}"></p>'}).encode()
            return 200, json.dumps({"body": f"上傳測試，可忽略\n\n![圖片 1]({ASSET_URL})"}).encode()
        if method == "GET" and url == ASSET_URL:
            return 404, b"not found"
        if method == "GET" and url == SIGNED_URL:
            return 200, png
        raise AssertionError(f"unexpected request: {method} {url}")

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 0
    _assert_no_leaks(capsys)

    assert len(opener.calls) == 7
    # Check upload query, headers, body
    up_method, up_url, up_headers, up_body, up_timeout = opener.calls[1]
    assert up_method == "POST"
    assert parse_qs(urlparse(up_url).query) == {
        "name": ["probe.png"],
        "content_type": ["image/png"],
        "repository_id": ["99"],
    }
    assert up_headers["authorization"] == f"token {FAKE_TOKEN}"
    assert up_headers["content-type"] == "application/octet-stream"
    assert up_headers["accept"] == "application/vnd.github+json"
    assert up_body == png
    assert up_timeout is not None and up_timeout > 0

    # Check authorization on repo check, comment post, readback, and html fetch
    for idx in (0, 2, 3, 5):
        assert opener.calls[idx][2]["authorization"] == f"token {FAKE_TOKEN}"
    # Check posted comment body
    assert json.loads(opener.calls[2][3].decode("utf-8")) == {
        "body": f"上傳測試，可忽略\n\n![圖片 1]({ASSET_URL})"
    }
    # Check step 5a and 5b image fetch have NO Authorization
    assert "authorization" not in opener.calls[4][2]
    assert opener.calls[5][2]["accept"] == "application/vnd.github.html+json"
    assert "authorization" not in opener.calls[6][2]
    assert opener.calls[6][1] == SIGNED_URL


@pytest.mark.parametrize("result", [
    (200, json.dumps({"private": False, "id": 99, "note": BODY_LEAK_MARKER}).encode()),
    (200, json.dumps({"id": 99, "note": BODY_LEAK_MARKER}).encode()),
    (200, json.dumps({"private": "true", "id": 99, "note": BODY_LEAK_MARKER}).encode()),
    (404, BODY_LEAK_MARKER.encode()),
    (500, BODY_LEAK_MARKER.encode()),
    TimeoutError(f"timeout {FAKE_TOKEN} {SIGNED_URL}"),
])
def test_repo_check_stops_before_upload(monkeypatch, capsys, result):
    _patch_auth(monkeypatch)
    opener = _FakeOpener(lambda *_a: result)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    assert len(opener.calls) == 1
    out = _assert_no_leaks(capsys)
    assert "2-repo" in out
    assert probe.ORPHAN_NOTE not in out


@pytest.mark.parametrize("result", [
    (404, BODY_LEAK_MARKER.encode()),
    (422, BODY_LEAK_MARKER.encode()),
    (302, BODY_LEAK_MARKER.encode()),
    (500, BODY_LEAK_MARKER.encode()),
    TimeoutError(f"secret {FAKE_TOKEN} {SIGNED_URL}"),
    (201, json.dumps({"url": "https://github.com/user-attachments/assets/NOT-A-UUID", "note": BODY_LEAK_MARKER}).encode()),
    (201, json.dumps({"url": ASSET_URL + "\n", "note": BODY_LEAK_MARKER}).encode()),
])
def test_upload_failure_no_retry_no_comment(monkeypatch, capsys, result):
    _patch_auth(monkeypatch)

    def handler(method, url, _headers, _data):
        if method == "GET":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        return result

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    assert len(opener.calls) == 2
    out = _assert_no_leaks(capsys)
    assert "3-upload" in out
    assert probe.ORPHAN_NOTE in out


def test_comment_failure_no_retry_no_reupload(monkeypatch, capsys):
    _patch_auth(monkeypatch)

    def handler(method, url, _headers, _data):
        if method == "GET":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        if "uploads.github.com" in url:
            return 201, json.dumps({"url": ASSET_URL}).encode()
        return 500, BODY_LEAK_MARKER.encode()

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    assert len(opener.calls) == 3
    out = _assert_no_leaks(capsys)
    assert "4-comment-post" in out
    assert probe.ORPHAN_NOTE in out


@pytest.mark.parametrize("bad_src", [
    "https://evil.example.com/a.png?sig=secret-sig",
    "http://private-user-images.githubusercontent.com/a.png",
])
def test_bad_signed_host_not_fetched(monkeypatch, capsys, bad_src):
    _patch_auth(monkeypatch)

    def handler(method, url, headers, _data):
        if method == "GET" and url == f"https://api.github.com/repos/{FAKE_REPO}":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        if "uploads.github.com" in url:
            return 201, json.dumps({"url": ASSET_URL}).encode()
        if method == "POST":
            return 201, json.dumps({"id": 777}).encode()
        if method == "GET" and url == ASSET_URL:
            return 404, b""
        if method == "GET" and url.endswith("/comments/777"):
            if headers.get("accept") == "application/vnd.github.html+json":
                return 200, json.dumps({"body_html": f'<img src="{bad_src}">'}).encode()
            return 200, json.dumps({"body": f"上傳測試，可忽略\n\n![圖片 1]({ASSET_URL})"}).encode()
        raise AssertionError(f"must not fetch {url}")

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    assert len(opener.calls) == 6
    out = _assert_no_leaks(capsys)
    assert "5b-image-fetch" in out
    assert probe.ORPHAN_NOTE in out


def test_http_error_large_body_keeps_status(monkeypatch, capsys):
    import email.message
    import io
    import urllib.error

    _patch_auth(monkeypatch)
    big = b"x" * (probe.MAX_RESPONSE_BYTES + 1024)
    err = urllib.error.HTTPError(ASSET_URL, 404, "Not Found", email.message.Message(), io.BytesIO(big))
    opener = _FakeOpener(lambda *_a: err)
    st, body = probe._http_request(opener, "GET", ASSET_URL, headers={})
    assert st == 404
    assert body == b""


@pytest.mark.parametrize("status_5a", [200, 302])
def test_5a_non_404_stops_no_followup(monkeypatch, capsys, status_5a):
    _patch_auth(monkeypatch)

    def handler(method, url, _headers, _data):
        if method == "GET" and url == f"https://api.github.com/repos/{FAKE_REPO}":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        if "uploads.github.com" in url:
            return 201, json.dumps({"url": ASSET_URL}).encode()
        if method == "POST":
            return 201, json.dumps({"id": 777}).encode()
        if method == "GET" and url.endswith("/comments/777"):
            return 200, json.dumps({"body": f"上傳測試，可忽略\n\n![圖片 1]({ASSET_URL})"}).encode()
        if method == "GET" and url == ASSET_URL:
            return status_5a, BODY_LEAK_MARKER.encode()
        raise AssertionError(f"unexpected request: {method} {url}")

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    assert len(opener.calls) == 5
    out = _assert_no_leaks(capsys)
    assert "5a-asset-unauth" in out
    assert probe.ORPHAN_NOTE in out


def test_body_html_no_img_prints_not_found(monkeypatch, capsys):
    _patch_auth(monkeypatch)
    uploads = 0

    def handler(method, url, headers, _data):
        nonlocal uploads
        if method == "GET" and url == f"https://api.github.com/repos/{FAKE_REPO}":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        if "uploads.github.com" in url:
            uploads += 1
            return 201, json.dumps({"url": ASSET_URL}).encode()
        if method == "POST":
            return 201, json.dumps({"id": 777}).encode()
        if method == "GET" and url == ASSET_URL:
            return 404, b""
        if method == "GET" and url.endswith("/comments/777"):
            if headers.get("accept") == "application/vnd.github.html+json":
                return 200, json.dumps({"body_html": "<p>no image here</p>"}).encode()
            return 200, json.dumps({"body": f"上傳測試，可忽略\n\n![圖片 1]({ASSET_URL})"}).encode()
        raise AssertionError(f"unexpected request: {method} {url}")

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    assert uploads == 1
    out = _assert_no_leaks(capsys)
    assert "沒找到" in out


def test_readback_bad_last_line_stops(monkeypatch, capsys):
    _patch_auth(monkeypatch)

    def handler(method, url, _headers, _data):
        if method == "GET" and url == f"https://api.github.com/repos/{FAKE_REPO}":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        if "uploads.github.com" in url:
            return 201, json.dumps({"url": ASSET_URL}).encode()
        if method == "POST":
            return 201, json.dumps({"id": 777}).encode()
        if method == "GET" and url.endswith("/comments/777"):
            return 200, json.dumps({"body": "not matching last line"}).encode()
        raise AssertionError(f"unexpected request: {method} {url}")

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    assert len(opener.calls) == 4
    out = _assert_no_leaks(capsys)
    assert "4-comment-read" in out
    assert probe.ORPHAN_NOTE in out


def test_bad_img_src_urlparse_error_no_traceback(monkeypatch, capsys):
    _patch_auth(monkeypatch)
    bad_src = "https://[bad"

    def handler(method, url, headers, _data):
        if method == "GET" and url == f"https://api.github.com/repos/{FAKE_REPO}":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        if "uploads.github.com" in url:
            return 201, json.dumps({"url": ASSET_URL}).encode()
        if method == "POST":
            return 201, json.dumps({"id": 777}).encode()
        if method == "GET" and url == ASSET_URL:
            return 404, b""
        if method == "GET" and url.endswith("/comments/777"):
            if headers.get("accept") == "application/vnd.github.html+json":
                return 200, json.dumps({"body_html": f'<img src="{bad_src}">'}).encode()
            return 200, json.dumps({"body": f"上傳測試，可忽略\n\n![圖片 1]({ASSET_URL})"}).encode()
        raise AssertionError(f"unexpected request: {method} {url}")

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    out = _assert_no_leaks(capsys)
    assert "Traceback" not in out
    assert bad_src not in out


def test_image_bytes_mismatch_exit_2(monkeypatch, capsys):
    _patch_auth(monkeypatch)

    def handler(method, url, headers, _data):
        if method == "GET" and url == f"https://api.github.com/repos/{FAKE_REPO}":
            return 200, json.dumps({"private": True, "id": 99}).encode()
        if "uploads.github.com" in url:
            return 201, json.dumps({"url": ASSET_URL}).encode()
        if method == "POST":
            return 201, json.dumps({"id": 777}).encode()
        if method == "GET" and url == ASSET_URL:
            return 404, b""
        if method == "GET" and url.endswith("/comments/777"):
            if headers.get("accept") == "application/vnd.github.html+json":
                return 200, json.dumps({"body_html": f'<p><img src="{SIGNED_URL_HTML}"></p>'}).encode()
            return 200, json.dumps({"body": f"上傳測試，可忽略\n\n![圖片 1]({ASSET_URL})"}).encode()
        if method == "GET" and url == SIGNED_URL:
            return 200, b"different-bytes"
        raise AssertionError(f"unexpected request: {method} {url}")

    opener = _FakeOpener(handler)
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE, opener=opener)
    assert rc == 2
    out = _assert_no_leaks(capsys)
    assert "5b-image-fetch" in out


def test_default_opener_does_not_follow_redirects(monkeypatch, capsys):
    import email.message
    import io
    import urllib.request

    _patch_auth(monkeypatch)
    seen: list[str] = []

    class _FakeHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            seen.append(req.full_url)
            if req.full_url == f"https://api.github.com/repos/{FAKE_REPO}":
                return _FakeRespWithMeta(req.full_url, 200, json.dumps({"private": True, "id": 99}).encode())
            if "uploads.github.com" in req.full_url:
                return _FakeRespWithMeta(
                    req.full_url,
                    302,
                    b"",
                    {"Location": "https://evil.example.com/steal"},
                )
            raise AssertionError(f"unexpected redirect target: {req.full_url}")

    class _FakeRespWithMeta:
        def __init__(self, url, status, body, headers=None):
            self.url = url
            self.code = status
            self.status = status
            self.msg = "MSG"
            self._body = io.BytesIO(body)
            hdr = email.message.Message()
            for k, v in (headers or {}).items():
                hdr[k] = v
            self.headers = hdr

        def info(self):
            return self.headers

        def geturl(self):
            return self.url

        def getcode(self):
            return self.status

        def read(self, n=-1):
            return self._body.read(n)

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    orig_build = urllib.request.build_opener
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: orig_build(*handlers, _FakeHTTPSHandler()))
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE)
    assert rc == 2
    assert len(seen) == 2
    assert "uploads.github.com" in seen[1]
    out = _assert_no_leaks(capsys)
    assert "status=302" in out
    assert "3-upload" in out


def test_default_opener_5a_does_not_follow_redirects(monkeypatch, capsys):
    import email.message
    import io
    import urllib.request

    _patch_auth(monkeypatch)
    seen: list[str] = []

    class _FakeRespWithMeta:
        def __init__(self, url, status, body, headers=None):
            self.url = url
            self.code = status
            self.status = status
            self.msg = "MSG"
            self._body = io.BytesIO(body)
            hdr = email.message.Message()
            for k, v in (headers or {}).items():
                hdr[k] = v
            self.headers = hdr

        def info(self):
            return self.headers

        def geturl(self):
            return self.url

        def getcode(self):
            return self.status

        def read(self, n=-1):
            return self._body.read(n)

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeHTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            seen.append(req.full_url)
            if req.full_url == f"https://api.github.com/repos/{FAKE_REPO}":
                return _FakeRespWithMeta(req.full_url, 200, json.dumps({"private": True, "id": 99}).encode())
            if "uploads.github.com" in req.full_url:
                return _FakeRespWithMeta(req.full_url, 201, json.dumps({"url": ASSET_URL}).encode())
            if req.get_method() == "POST":
                return _FakeRespWithMeta(req.full_url, 201, json.dumps({"id": 777}).encode())
            if req.full_url.endswith("/comments/777"):
                return _FakeRespWithMeta(
                    req.full_url, 200, json.dumps({"body": f"上傳測試，可忽略\n\n![圖片 1]({ASSET_URL})"}).encode()
                )
            if req.full_url == ASSET_URL:
                return _FakeRespWithMeta(
                    req.full_url,
                    302,
                    BODY_LEAK_MARKER.encode(),
                    {"Location": "https://evil.example.com/steal"},
                )
            raise AssertionError(f"unexpected redirect target: {req.full_url}")

    orig_build = urllib.request.build_opener
    monkeypatch.setattr(urllib.request, "build_opener", lambda *handlers: orig_build(*handlers, _FakeHTTPSHandler()))
    rc = probe.run_probe(FAKE_REPO, FAKE_ISSUE)
    assert rc == 2
    assert seen.count(ASSET_URL) == 1
    assert len(seen) == 5
    out = _assert_no_leaks(capsys)
    assert "status=302" in out
    assert "5a-asset-unauth" in out

