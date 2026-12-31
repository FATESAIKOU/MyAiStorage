import _guard

from datetime import datetime, timezone
from http.client import IncompleteRead
import json
from pathlib import Path
import re
import subprocess
from typing import Any

import pytest

from angareion.backend import (
    BackendError,
    BackendRef,
    ChannelFullError,
    Entity,
    PAGE_COMMENT_LIMIT,
    PAGE_ROLLOVER_AT,
    RetiredPage,
)
from angareion.cli import main
from angareion.config import Config

DEFAULT_BASE_URL = "https://api.github.com"
from angareion.github import GitHubIssuesBackend
from angareion.images import MAX_IMAGE_BYTES, append_image_lines, has_unclosed_fence
from angareion.messages import Message, parse_message, serialize_message

MAX_MESSAGE_CHARS = 65536
from angareion.rollover import MemoryPendingPages, PageWriter
from angareion.transport import HttpResponse

CONTRACT_IMAGE_LINE_RE = re.compile(
    r"^!\[圖片 \d+\]\(https://github\.com/user-attachments/assets/"
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\)$"
)
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG_BYTES = b"\xff\xd8\xff" + b"\x00" * 16
FAKE_TOKEN = "fak" + "e_tok" + "_1033_" + "9876543210"
SIGNED_URL = "https://private-user-images.githubusercontent.com/1/abc?jwt=secret_sig_value_xyz"
UUID_1 = "11111111-1111-1111-1111-111111111111"
UUID_2 = "22222222-2222-2222-2222-222222222222"
ASSET_1 = f"https://github.com/user-attachments/assets/{UUID_1}"
ASSET_2 = f"https://github.com/user-attachments/assets/{UUID_2}"
IDENTITY = "myaistorage-impl-w1-1"
REPO = "owner/priv-repo"
OTHER_REPO = "owner/other"


class FakeTransport:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float | None = None,
    ) -> HttpResponse:
        call = {
            "method": method,
            "url": url,
            "headers": dict(headers or {}),
            "body": body,
            "timeout": timeout,
        }
        self.calls.append(call)
        return self.handler(call)

    def uploads(self) -> list[dict[str, Any]]:
        return [c for c in self.calls if "uploads.github.com/user-attachments/assets" in c["url"]]

    def comment_posts(self) -> list[dict[str, Any]]:
        return [
            c
            for c in self.calls
            if c["method"] == "POST" and "/issues/" in c["url"] and c["url"].endswith("/comments")
        ]


def _json_resp(status: int, payload: Any, headers: dict[str, str] | None = None) -> HttpResponse:
    return HttpResponse(
        status=status,
        headers={"content-type": "application/json", **(headers or {})},
        body=json.dumps(payload).encode("utf-8"),
    )


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, repo: str = REPO, issue: int = 10) -> tuple[Config, Path]:
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(exist_ok=True)
    token_file = cfg_dir / "token"
    token_file.write_text(FAKE_TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    cfg_file = cfg_dir / "config.json"
    clone_dir = tmp_path / "clone"
    channels_dir = clone_dir / "config" / "angareion"
    channels_dir.mkdir(parents=True, exist_ok=True)
    (channels_dir / "channels.json").write_text(
        json.dumps({"version": 1, "channels": {"general": {"backend": "default", "issue": issue}}}),
        encoding="utf-8",
    )
    (channels_dir / "backends.json").write_text(
        json.dumps({"version": 1, "backends": {"default": {"type": "github", "repo": repo}}}),
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(clone_dir)], check=True)
    subprocess.run(["git", "-C", str(clone_dir), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(clone_dir), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"],
        check=True,
    )
    subprocess.run(["git", "-C", str(clone_dir), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    cfg_file.write_text(
        json.dumps(
            {
                "identity": IDENTITY,
                "token_file": str(token_file),
                "config_dir": str(clone_dir),
                "registry_repo": repo,
                "registry_issue": 1,
                "config_pull_interval": 0,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ANGAREION_CONFIG", str(cfg_file))
    monkeypatch.setenv("ANGAREION_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ANGAREION_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("ANGAREION_IDENTITY", IDENTITY)
    return tmp_path


def _make_png(tmp_path: Path, name: str = "a.png", data: bytes = PNG_BYTES) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def _no_sleep(seconds: float) -> None:
    """Fake sleeper for the CLI: the send path must never really sleep in tests (#1074)."""


def _run_cli(argv: list[str], transport: FakeTransport, monkeypatch: pytest.MonkeyPatch, capsys):
    def _fake_transport_factory(*args, **kwargs):
        return transport

    monkeypatch.setattr("angareion.cli.DefaultHttpTransport", _fake_transport_factory)
    code = main(argv, sleeper=_no_sleep)
    out = capsys.readouterr()
    return code, out.out, out.err


def _default_handler(
    *,
    repo_resp: Any = None,
    upload_resps: list[Any] | None = None,
    comment_resps: list[Any] | None = None,
    page_size_resp: Any = None,
):
    u_iter = iter(upload_resps or [_json_resp(201, {"url": ASSET_1})])
    c_iter = iter(comment_resps or [_json_resp(201, {"id": 99})])

    def handler(call: dict[str, Any]) -> HttpResponse:
        url = call["url"]
        method = call["method"]
        if method == "GET" and url.endswith(f"/repos/{REPO}"):
            if callable(repo_resp):
                return repo_resp(call)
            if isinstance(repo_resp, Exception):
                raise repo_resp
            return repo_resp or _json_resp(200, {"private": True, "id": 12345})
        if method == "POST" and "uploads.github.com/user-attachments/assets" in url:
            item = next(u_iter)
            if isinstance(item, Exception):
                raise item
            return item
        if method == "GET" and "/issues/" in url and "/comments" not in url:
            if page_size_resp is not None:
                return page_size_resp
            return _json_resp(200, {"comments": 0})
        if method == "POST" and url.endswith("/comments"):
            item = next(c_iter)
            if isinstance(item, Exception):
                raise item
            return item
        return _json_resp(200, [])

    return handler


@pytest.mark.parametrize(
    "repo_resp",
    [
        _json_resp(200, {"private": False, "id": 123}),
        _json_resp(401, {"message": "bad creds"}),
        _json_resp(403, {"message": "forbidden"}),
        _json_resp(404, {"message": "not found"}),
        _json_resp(200, {"private": True, "id": 0}),
        _json_resp(200, {"private": True, "id": -1}),
        _json_resp(200, {"private": True, "id": True}),
    ],
)
def test_repo_check_non_private_or_auth_exits_5_no_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, repo_resp
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(_default_handler(repo_resp=repo_resp))
    code, _, _ = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 5
    assert tr.uploads() == []
    assert tr.comment_posts() == []


@pytest.mark.parametrize(
    "repo_resp",
    [
        _json_resp(500, {"message": "boom"}),
        _json_resp(429, {"message": "rate limit"}),
        _json_resp(403, {"message": "secondary rate limit"}, headers={"retry-after": "10"}),
        ConnectionError("network down"),
    ],
)
def test_repo_check_5xx_ratelimit_network_exits_2_no_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, repo_resp
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(_default_handler(repo_resp=repo_resp))
    code, _, _ = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert tr.uploads() == []
    assert tr.comment_posts() == []


def test_image_validation_rejects_bad_magic_size_count_nonregular(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler())

    # 1. Fake text renamed to .png
    bad = _make_png(tmp_path, "fake.png", b"not a real png")
    code, _, _ = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(bad)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 1
    assert tr.calls == []

    # 2. Size > 10 MiB
    big = _make_png(tmp_path, "big.png", PNG_BYTES + b"\x00" * (MAX_IMAGE_BYTES - len(PNG_BYTES) + 1))
    code, _, _ = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(big)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 1
    assert tr.calls == []

    # 3. 101 images (the cap is 100 since #1074)
    imgs = [str(_make_png(tmp_path, f"i{i}.png")) for i in range(101)]
    argv = ["send", "--channel", "general", "--body", "hi"]
    for i in imgs:
        argv.extend(["--image", i])
    code, _, _ = _run_cli(argv, tr, monkeypatch, capsys)
    assert code == 1
    assert tr.calls == []

    # 4. Directory (non-regular file)
    d = tmp_path / "subdir"
    d.mkdir()
    code, _, _ = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(d)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 1
    assert tr.calls == []


def test_preupload_rejects_unclosed_fence_and_too_long_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(_default_handler())

    for fence_body in ["```python\nprint(1)", "~~~\ncode"]:
        assert has_unclosed_fence(fence_body) is True
        code, _, _ = _run_cli(
            ["send", "--channel", "general", "--body", fence_body, "--image", str(img)],
            tr,
            monkeypatch,
            capsys,
        )
        assert code == 1
        assert tr.uploads() == []

    # Compute exact body length so message with 1 image line is 65537 chars
    sample = Message(from_=IDENTITY, to=None, channel="general", urgency=5, content="x")
    base_len = len(serialize_message(sample)) - 1  # without "x"
    img_suffix_len = len(append_image_lines("", [ASSET_1]))
    body_len = MAX_MESSAGE_CHARS + 1 - base_len - img_suffix_len
    long_body = "x" * body_len
    code, _, _ = _run_cli(
        ["send", "--channel", "general", "--body", long_body, "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 1
    assert tr.uploads() == []


@pytest.mark.parametrize(
    "upload_resp",
    [
        TimeoutError("timed out"),
        ConnectionError("reset"),
        _json_resp(500, {"message": "server error"}),
        IncompleteRead(b"partial"),
    ],
)
def test_upload_timeout_or_5xx_exits_6_after_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, upload_resp
):
    """#1074 C-8: timeout, transport error, IncompleteRead or 5xx is sent 3 times, sleeps [2, 8], exit 6, no comment."""
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(_default_handler(upload_resps=[upload_resp, upload_resp, upload_resp]))
    sleeps: list[float] = []
    monkeypatch.setattr("angareion.cli.DefaultHttpTransport", lambda *a, **k: tr)
    code = main(["send", "--channel", "general", "--body", "hi", "--image", str(img)], sleeper=sleeps.append)
    assert code == 6
    assert len(tr.uploads()) == 3
    assert sleeps == [2.0, 8.0]
    assert tr.comment_posts() == []


@pytest.mark.parametrize("status", [401, 403, 404])
def test_upload_auth_error_exits_2_no_post(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, status
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(_default_handler(upload_resps=[_json_resp(status, {"message": "denied"})]))
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert "權限問題" in err
    assert tr.comment_posts() == []


def test_upload_second_422_or_bad_url_exits_2_no_post_reports_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    img1 = _make_png(tmp_path, "1.png")
    img2 = _make_png(tmp_path, "2.png")

    tr1 = FakeTransport(
        _default_handler(
            upload_resps=[
                _json_resp(201, {"url": ASSET_1}),
                _json_resp(422, {"message": "unprocessable"}),
            ]
        )
    )
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img1), "--image", str(img2)],
        tr1,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert tr1.comment_posts() == []
    assert "已上傳 1 張" in err

    tr2 = FakeTransport(
        _default_handler(
            upload_resps=[
                _json_resp(201, {"url": "https://evil.example/not-an-asset"}),
            ]
        )
    )
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img1)],
        tr2,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert tr2.comment_posts() == []
    assert "已上傳 1 張" in err


@pytest.mark.parametrize(
    "comment_resp",
    [
        TimeoutError("timed out"),
        _json_resp(502, {"message": "bad gateway"}),
        IncompleteRead(b"partial"),
    ],
)
def test_comment_post_uncertain_exits_6_no_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, comment_resp
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(
        _default_handler(
            upload_resps=[_json_resp(201, {"url": ASSET_1})],
            comment_resps=[comment_resp],
        )
    )
    code, _, _ = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 6
    assert len(tr.uploads()) == 1
    assert len(tr.comment_posts()) == 1


def test_post_page_full_cannot_rollover_exits_2_reports_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(
        _default_handler(
            upload_resps=[_json_resp(201, {"url": ASSET_1})],
            page_size_resp=_json_resp(200, {"comments": PAGE_COMMENT_LIMIT}),
        )
    )
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert "已上傳 1 張" in err


def test_posted_body_image_lines_match_contract_regex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    img1 = _make_png(tmp_path, "1.png", PNG_BYTES)
    img2 = _make_png(tmp_path, "2.jpg", JPEG_BYTES)
    tr = FakeTransport(
        _default_handler(
            upload_resps=[
                _json_resp(201, {"url": ASSET_1}),
                _json_resp(201, {"url": ASSET_2}),
            ],
            comment_resps=[_json_resp(201, {"id": 99})],
        )
    )
    code, out, _ = _run_cli(
        ["send", "--channel", "general", "--body", "hello\n\n", "--image", str(img1), "--image", str(img2)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 0
    assert out.strip() != ""
    posts = tr.comment_posts()
    assert len(posts) == 1
    posted_body = json.loads(posts[0]["body"].decode("utf-8"))["body"]
    parsed = parse_message(posted_body)
    assert parsed is not None
    assert parsed.content.startswith("hello\n\n")
    tail_lines = parsed.content.split("\n\n", 1)[1].splitlines()
    assert len(tail_lines) == 2
    for line in tail_lines:
        assert CONTRACT_IMAGE_LINE_RE.fullmatch(line), line


def test_errors_never_leak_token_or_signed_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(
        _default_handler(
            upload_resps=[RuntimeError(f"boom token={FAKE_TOKEN} url={SIGNED_URL}")] * 3,
        )
    )
    code, out, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 6
    for text in (out, err):
        assert FAKE_TOKEN not in text
        assert f"token {FAKE_TOKEN}" not in text
        assert SIGNED_URL not in text


def test_rollover_reuses_same_urls_without_reupload():
    now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
    recent = "2026-12-28T11:55:00Z"
    backend_now = "2026-12-28T11:59:00Z"
    entity = Entity(
        channel="general",
        backend="default",
        repo=REPO,
        issue=20,
        retired=(RetiredPage(issue=10, until=recent, side=False),),
    )
    sent_bodies: list[tuple[int, str]] = []

    class FakePageBackend:
        def page_size(self, e: Entity) -> int:
            return 100 if e.issue == 10 else 10

        def page_size_at(self, e: Entity):
            if e.issue == 10:
                return (100, backend_now)
            return (10, backend_now)

        def open_page(self, e: Entity) -> int:
            return 99

        def verify_channel(self, name: str, backend: BackendRef, entity: int) -> bool:
            return True

        def send(self, e: Entity, message: Message) -> str:
            sent_bodies.append((e.issue, message.content))
            if e.issue == 10:
                raise ChannelFullError(e.channel, PAGE_ROLLOVER_AT, presumed=True, status=403)
            return message.id

    writer = PageWriter(
        FakePageBackend(),
        registry=object(),
        pending=MemoryPendingPages(),
        backends=lambda: {"default": BackendRef(name="default", type="github", repo=REPO)},
        refresh=lambda ch: entity,
        now=lambda: now,
    )
    msg = Message(
        from_=IDENTITY,
        to=None,
        channel="general",
        urgency=5,
        content=append_image_lines("hello", [ASSET_1]),
    )
    mid = writer.write(entity, msg, expected_repo=REPO)
    assert mid == msg.id
    assert [issue for issue, _ in sent_bodies] == [10, 20]
    assert sent_bodies[0][1] == sent_bodies[1][1]


def test_rollover_refresh_to_other_repo_refuses_post():
    entity = Entity(channel="general", backend="default", repo=REPO, issue=10)
    other = Entity(channel="general", backend="default", repo=OTHER_REPO, issue=30)
    posts: list[Entity] = []

    class FakePageBackend:
        def page_size(self, e: Entity) -> int:
            return PAGE_COMMENT_LIMIT

        def page_size_at(self, e: Entity):
            return (PAGE_COMMENT_LIMIT, None)

        def open_page(self, e: Entity) -> int:
            return 99

        def verify_channel(self, name: str, backend: BackendRef, entity: int) -> bool:
            return True

        def send(self, e: Entity, message: Message) -> str:
            posts.append(e)
            return message.id

    class FakeRegistry:
        def all_comments(self):
            return []

    writer = PageWriter(
        FakePageBackend(),
        registry=FakeRegistry(),
        pending=MemoryPendingPages(),
        backends=lambda: {"default": BackendRef(name="default", type="github", repo=REPO)},
        refresh=lambda ch: other,
    )
    msg = Message(
        from_=IDENTITY,
        to=None,
        channel="general",
        urgency=5,
        content=append_image_lines("hello", [ASSET_1]),
    )
    with pytest.raises(BackendError, match="different repo"):
        writer.write(entity, msg, expected_repo=REPO)
    assert posts == []


def test_post_ratelimit_403_not_labeled_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(
        _default_handler(
            upload_resps=[_json_resp(201, {"url": ASSET_1})],
            comment_resps=[
                _json_resp(
                    403,
                    {"message": "secondary rate limit"},
                    headers={"retry-after": "10"},
                )
            ],
        )
    )
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert "已上傳 1 張" in err
    assert "權限問題" not in err


def test_non_github_backend_exits_2_no_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    tr = FakeTransport(_default_handler())

    class FakeNonGitHub:
        pass

    orig_init = __import__("angareion.cli", fromlist=["Angareion"]).Angareion.__init__

    def _patched_init(self, *args, **kwargs):
        orig_init(self, *args, **kwargs)
        self.backend = FakeNonGitHub()

    monkeypatch.setattr("angareion.cli.Angareion.__init__", _patched_init)
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert "只有 GitHub 後端支援 --image" in err
    assert tr.uploads() == []
    assert tr.comment_posts() == []


def test_secondary_ratelimit_body_only_exits_2_no_permission_label(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    img = _make_png(tmp_path)
    body_only_403 = _json_resp(403, {"message": "You have exceeded a secondary rate limit."})

    tr_repo = FakeTransport(_default_handler(repo_resp=body_only_403))
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr_repo,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert "權限問題" not in err
    assert "Unexpected error" not in err
    assert "限流" in err
    assert tr_repo.uploads() == []

    tr_up = FakeTransport(_default_handler(upload_resps=[body_only_403] * 4))
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(img)],
        tr_up,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert "權限問題" not in err
    assert tr_up.comment_posts() == []


def test_image_boundary_8_images_and_10_mib_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    imgs = [str(_make_png(tmp_path, f"b{i}.png")) for i in range(8)]
    tr8 = FakeTransport(
        _default_handler(
            upload_resps=[_json_resp(201, {"url": ASSET_1}) for _ in range(8)],
            comment_resps=[_json_resp(201, {"id": 99})],
        )
    )
    argv = ["send", "--channel", "general", "--body", "hi"]
    for i in imgs:
        argv.extend(["--image", i])
    code, _, _ = _run_cli(argv, tr8, monkeypatch, capsys)
    assert code == 0
    assert len(tr8.uploads()) == 8

    exact = _make_png(tmp_path, "exact10m.png", PNG_BYTES + b"\x00" * (MAX_IMAGE_BYTES - len(PNG_BYTES)))
    tr_big = FakeTransport(
        _default_handler(
            upload_resps=[_json_resp(201, {"url": ASSET_1})],
            comment_resps=[_json_resp(201, {"id": 100})],
        )
    )
    code, _, _ = _run_cli(
        ["send", "--channel", "general", "--body", "hi", "--image", str(exact)],
        tr_big,
        monkeypatch,
        capsys,
    )
    assert code == 0
    assert len(tr_big.uploads()) == 1


def test_plain_text_send_5xx_still_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(comment_resps=[_json_resp(500, {"message": "boom"})]))
    code, _, err = _run_cli(
        ["send", "--channel", "general", "--body", "hello"],
        tr,
        monkeypatch,
        capsys,
    )
    assert code == 2
    assert err == "Error: Failed to send to channel 'general': HTTP 500\n"
