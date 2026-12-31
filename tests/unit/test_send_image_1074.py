import _guard

from http.client import IncompleteRead
import json
from pathlib import Path

import pytest

from angareion import images
from angareion.cli import main
from angareion.images import check_images, upload_images
from angareion.messages import is_ulid, parse_message
from angareion.transport import HttpResponse
from test_angareion_send_image import (
    CONTRACT_IMAGE_LINE_RE,
    FAKE_TOKEN,
    FakeTransport,
    JPEG_BYTES,
    _default_handler,
    _json_resp,
    _make_png,
    _setup_env,
)

# #1074 contract tests (docs/design-notes/1074-image-100.md §4, C-1 .. C-14).
# Only the transport, the sleeper and `now` are replaced; nothing really sleeps or uploads.

REPO_URL = "https://api.github.com/repos/owner/priv-repo"
UPLOAD_PREFIX = "https://uploads.github.com/user-attachments/assets?"
REPO_ID = 12345


def _png(i: int) -> bytes:
    """Distinct valid PNG bytes per index, so the order of uploads is visible in the bodies."""
    return b"\x89PNG\r\n\x1a\n" + i.to_bytes(4, "big") + b"\x00" * 8


def _asset(i: int) -> str:
    return f"https://github.com/user-attachments/assets/{i:08x}-0000-0000-0000-000000000000"


def _pngs(tmp_path: Path, count: int) -> list[str]:
    return [str(_make_png(tmp_path, f"p{i}.png", _png(i))) for i in range(count)]


def _send(tmp_path, monkeypatch, capsys, tr, paths, body="hi"):
    """Run the real CLI with a fake transport and a recording sleeper; return (code, out, err, sleeps)."""
    monkeypatch.setattr("angareion.cli.DefaultHttpTransport", lambda *a, **k: tr)
    argv = ["send", "--channel", "general", "--body", body]
    for p in paths:
        argv += ["--image", p]
    sleeps: list[float] = []
    code = main(argv, sleeper=sleeps.append)
    captured = capsys.readouterr()
    return code, captured.out, captured.err, sleeps


def _posted_tail_lines(tr: FakeTransport) -> list[str]:
    posts = tr.comment_posts()
    assert len(posts) == 1
    posted = json.loads(posts[0]["body"].decode("utf-8"))["body"]
    return parse_message(posted).content.split("\n\n", 1)[1].splitlines()


def _ok(i: int) -> HttpResponse:
    return _json_resp(201, {"url": _asset(i)})


def _upload_level(tr: FakeTransport, paths: list[str], *, now: float = 1000.0):
    """Run `upload_images` directly; return (urls, sleeps, progress lines)."""
    sleeps: list[float] = []
    lines: list[str] = []
    urls = upload_images(
        tr,
        REPO_ID,
        check_images(paths),
        FAKE_TOKEN,
        report=lines.append,
        sleeper=sleeps.append,
        now=lambda: now,
    )
    return urls, sleeps, lines


class _Forget:
    """A transport that keeps nothing of the request body (C-3)."""

    def __init__(self) -> None:
        self.uploads = 0

    def request(self, method, url, headers=None, body=None, timeout=None):
        if method == "GET":
            return _json_resp(200, {"private": True, "id": REPO_ID})
        if url.startswith(UPLOAD_PREFIX):
            self.uploads += 1
            return _ok(self.uploads)
        return _json_resp(201, {"id": 99})


# C-1 ---------------------------------------------------------------------------


def test_c1_101_images_exit_1_with_no_network_call_and_no_file_read(tmp_path, monkeypatch, capsys):
    """C-1: 101 images -> exit 1, zero network calls, no file is read."""
    _setup_env(tmp_path, monkeypatch)
    reads: list[str] = []
    real_read = images._read_image

    def spy(raw):
        reads.append(raw)
        return real_read(raw)

    monkeypatch.setattr(images, "_read_image", spy)
    tr = FakeTransport(_default_handler())
    code, _, err, _ = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 101))
    assert code == 1
    assert reads == []
    assert tr.calls == []
    assert "100" in err


def test_c1_100_images_upload_in_argument_order_and_post_one_line_each(tmp_path, monkeypatch, capsys):
    """C-1: 100 images -> 100 uploads in argument order, one comment with 100 image lines, exit 0."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[_ok(i) for i in range(1, 101)]))
    code, _, _, _ = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 100))
    assert code == 0
    ups = tr.uploads()
    assert len(ups) == 100
    assert [c["body"] for c in ups] == [_png(i) for i in range(100)]
    assert all(f"name=image-{i}.png" in c["url"] for i, c in enumerate(ups, 1))
    lines = _posted_tail_lines(tr)
    # Every line is compared: number and URL of all 100 images, in order (not just the ends).
    assert lines == [f"![圖片 {i}]({_asset(i)})" for i in range(1, 101)]
    for line in lines:
        assert CONTRACT_IMAGE_LINE_RE.fullmatch(line), line


# C-2 ---------------------------------------------------------------------------


def test_c2_every_image_checked_before_any_network_call(tmp_path, monkeypatch, capsys):
    """C-2: the last of three images is bad -> exit 1 and zero network calls."""
    _setup_env(tmp_path, monkeypatch)
    paths = _pngs(tmp_path, 2)
    paths.append(str(_make_png(tmp_path, "bad.png", b"not an image at all")))
    tr = FakeTransport(_default_handler())
    code, _, _, _ = _send(tmp_path, monkeypatch, capsys, tr, paths)
    assert code == 1
    assert tr.calls == []


# C-3 ---------------------------------------------------------------------------


def test_c3_only_one_image_content_alive_at_a_time(tmp_path, monkeypatch, capsys):
    """C-3: when the next image is read, the previous one is already released (check and upload phases)."""
    _setup_env(tmp_path, monkeypatch)
    live = [0]
    peak = [0]
    violations: list[int] = []

    class Counted(bytes):
        def __new__(cls, data):
            obj = super().__new__(cls, data)
            live[0] += 1
            peak[0] = max(peak[0], live[0])
            return obj

        def __del__(self):
            live[0] -= 1

    real_read = images._read_image

    def counted_read(raw):
        if live[0] != 0:
            violations.append(live[0])
        data, ext = real_read(raw)
        return Counted(data), ext

    monkeypatch.setattr(images, "_read_image", counted_read)
    # FakeTransport keeps every body, which would hide the release; use the forgetful transport.
    monkeypatch.setattr("angareion.cli.DefaultHttpTransport", lambda *a, **k: _Forget())
    argv = ["send", "--channel", "general", "--body", "hi"]
    for p in _pngs(tmp_path, 3):
        argv += ["--image", p]
    code = main(argv, sleeper=lambda s: None)
    assert code == 0
    assert violations == []
    assert peak[0] == 1
    assert live[0] == 0


# C-4 ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["change", "delete"])
def test_c4_file_changed_or_deleted_after_check_exits_1_no_post(tmp_path, monkeypatch, capsys, mode):
    """C-4: image 2 changed or deleted after the check -> exit 1, it is not sent, no comment, 1 uploaded."""
    _setup_env(tmp_path, monkeypatch)
    first = _make_png(tmp_path, "1.png", _png(1))
    second = _make_png(tmp_path, "2.png", _png(2))
    base = _default_handler(upload_resps=[_ok(1)])
    mutated: list[bool] = []

    def handler(call):
        if call["url"].startswith(UPLOAD_PREFIX) and not mutated:
            mutated.append(True)
            if mode == "change":
                second.write_bytes(_png(99))
            else:
                second.unlink()
        return base(call)

    tr = FakeTransport(handler)
    code, _, err, _ = _send(tmp_path, monkeypatch, capsys, tr, [str(first), str(second)])
    assert code == 1
    assert len(tr.uploads()) == 1
    assert tr.comment_posts() == []
    assert "已上傳 1 張" in err
    assert "留言沒有貼出" in err


# C-5 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        ({"retry-after": "7"}, None, [1, 7]),
        ({}, _json_resp(403, {"message": "You have exceeded a secondary rate limit."}).body, [1, 60]),
        ({"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1030"}, None, [1, 31]),
    ],
)
def test_c5_rate_limit_retries_only_that_image_with_same_bytes(tmp_path, headers, body, expected):
    """C-5: only image 2 is retried, with the same bytes; the wait follows retry-after, body-only 403, or reset - now + 1."""
    limited = HttpResponse(403, {"content-type": "application/json", **headers}, body or b'{"message": "rate"}')
    tr = FakeTransport(_default_handler(upload_resps=[_ok(1), limited, _ok(2)]))
    urls, sleeps, _ = _upload_level(tr, _pngs(tmp_path, 2), now=1000.0)
    assert len(urls) == 2
    assert sleeps == expected
    assert len(tr.uploads()) == 3
    assert [c["body"] for c in tr.uploads()] == [_png(0), _png(1), _png(1)]


def test_c5_retry_after_case_exits_0_and_posts_once(tmp_path, monkeypatch, capsys):
    """C-5 (CLI): a retry-after limit on image 2 still ends in exit 0 with one comment."""
    _setup_env(tmp_path, monkeypatch)
    limited = HttpResponse(429, {"retry-after": "7"}, b"")
    tr = FakeTransport(_default_handler(upload_resps=[_ok(1), limited, _ok(2)]))
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 2))
    assert code == 0
    assert sleeps == [1.0, 7]
    assert len(tr.comment_posts()) == 1


# C-6 ---------------------------------------------------------------------------


def test_c6_four_rate_limits_on_one_image_exit_2_no_post(tmp_path, monkeypatch, capsys):
    """C-6: four 429s on one image -> sent 4 times, sleeps [60, 120, 240], exit 2, nothing posted."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[_json_resp(429, {}) for _ in range(4)]))
    code, _, err, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 2
    assert len(tr.uploads()) == 4
    assert sleeps == [60, 120, 240]
    assert tr.comment_posts() == []
    assert "重傳 3 次仍失敗" in err


def test_c6_counts_are_per_image_not_per_batch(tmp_path, monkeypatch, capsys):
    """C-6: two images, each limited twice, both succeed -> sleeps [60, 120, 1, 60, 120], exit 0."""
    _setup_env(tmp_path, monkeypatch)
    limited = _json_resp(429, {})
    tr = FakeTransport(
        _default_handler(upload_resps=[limited, limited, _ok(1), limited, limited, _ok(2)])
    )
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 2))
    assert code == 0
    assert sleeps == [60, 120, 1, 60, 120]
    assert len(tr.uploads()) == 6


# C-7 ---------------------------------------------------------------------------


def test_c7_single_wait_over_900_fails_without_sleeping(tmp_path, monkeypatch, capsys):
    """C-7: retry-after 901 -> no sleep, exit 2, one send."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[HttpResponse(429, {"retry-after": "901"}, b"")]))
    code, _, err, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 2
    assert sleeps == []
    assert len(tr.uploads()) == 1
    assert "超過整批上限 900 秒" in err


def test_c7_batch_total_over_900_fails_on_the_call_that_would_exceed(tmp_path, monkeypatch, capsys):
    """C-7: 500 + (spacing 1, not counted) + 500 -> the second wait is refused without a sleep, exit 2."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(
        _default_handler(
            upload_resps=[
                HttpResponse(429, {"retry-after": "500"}, b""),
                _ok(1),
                HttpResponse(429, {"retry-after": "500"}, b""),
            ]
        )
    )
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 2))
    assert code == 2
    assert sleeps == [500, 1]
    assert len(tr.uploads()) == 3


def test_c7_exactly_900_total_is_allowed(tmp_path, monkeypatch, capsys):
    """C-7: 450 + (spacing 1, not counted) + 450 = 900 is allowed -> exit 0."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(
        _default_handler(
            upload_resps=[
                HttpResponse(429, {"retry-after": "450"}, b""),
                _ok(1),
                HttpResponse(429, {"retry-after": "450"}, b""),
                _ok(2),
            ]
        )
    )
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 2))
    assert code == 0
    assert sleeps == [450, 1, 450]


# C-8 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [TimeoutError("timed out"), ConnectionError("reset"), IncompleteRead(b"partial"), _json_resp(500, {})],
)
def test_c8_transient_recovers_within_two_retries(tmp_path, monkeypatch, capsys, failure):
    """C-8: a transient failure then success -> exit 0, sleeps [2], one comment."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[failure, _ok(1)]))
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 0
    assert sleeps == [2.0]
    assert len(tr.uploads()) == 2
    assert len(tr.comment_posts()) == 1


# C-9 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "resp",
    [
        _json_resp(401, {"message": "bad creds"}),
        _json_resp(404, {"message": "not found"}),
        _json_resp(422, {"message": "unprocessable"}),
        _json_resp(403, {"message": "forbidden"}),
        HttpResponse(302, {"location": "https://elsewhere.example/"}, b""),
        _json_resp(201, {"url": "https://evil.example/not-an-asset"}),
    ],
)
def test_c9_non_retryable_answers_are_sent_once_exit_2(tmp_path, monkeypatch, capsys, resp):
    """C-9: 401, 404, 422, non-rate 403, 302 and a bad asset URL are sent once, no sleep, exit 2."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[resp]))
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 2
    assert sleeps == []
    assert len(tr.uploads()) == 1
    assert tr.comment_posts() == []


# C-10 --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("comment", "code"),
    [
        (_json_resp(429, {"message": "rate"}), 2),
        (_json_resp(502, {"message": "bad gateway"}), 6),
        (TimeoutError("timed out"), 6),
    ],
)
def test_c10_comment_post_is_never_retried(tmp_path, monkeypatch, capsys, comment, code):
    """C-10: a comment POST that fails is sent exactly once, with no sleep."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[_ok(1)], comment_resps=[comment]))
    got, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert got == code
    assert len(tr.comment_posts()) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "repo_resp",
    [
        _json_resp(429, {"message": "rate"}),
        _json_resp(500, {"message": "boom"}),
        _json_resp(403, {"message": "secondary rate limit"}, headers={"retry-after": "10"}),
        ConnectionError("network down"),
    ],
)
def test_c10_repo_check_is_never_retried(tmp_path, monkeypatch, capsys, repo_resp):
    """C-10: the repo check is sent exactly once (GET), with no sleep, exit 2."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(repo_resp=repo_resp))
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 2
    gets = [c for c in tr.calls if c["method"] == "GET" and c["url"].endswith("/repos/owner/priv-repo")]
    assert len(gets) == 1
    assert sleeps == []


# C-11 --------------------------------------------------------------------------


def test_c11_success_stderr_is_one_line_per_image_and_stdout_is_message_id(tmp_path, monkeypatch, capsys):
    """C-11: successful run prints exactly one progress line per image; stdout is only the message id."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[_ok(1), _ok(2)]))
    code, out, err, _ = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 2))
    assert code == 0
    assert err == "progress: image 1/2 uploaded\nprogress: image 2/2 uploaded\n"
    assert len(out.splitlines()) == 1
    assert is_ulid(out.strip())


def test_c11_retry_progress_line_format(tmp_path, monkeypatch, capsys):
    """C-11: the retry line follows §3 exactly, with whole seconds."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(
        _default_handler(upload_resps=[_ok(1), HttpResponse(429, {"retry-after": "7"}, b""), _ok(2)])
    )
    code, _, err, _ = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 2))
    assert code == 0
    assert err == (
        "progress: image 1/2 uploaded\n"
        "progress: image 2/2 retry 1/3 in 7s (rate-limit)\n"
        "progress: image 2/2 uploaded\n"
    )


def test_c11_uncertain_retry_line_and_failure_leaks_no_token_or_url(tmp_path, monkeypatch, capsys):
    """C-11: transient retry line says (uncertain); a failure text has no token and no URL."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[_json_resp(500, {}), _json_resp(500, {}), _json_resp(500, {})]))
    code, out, err, _ = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 6
    assert err.splitlines()[0] == "progress: image 1/1 retry 1/2 in 2s (uncertain)"
    assert err.splitlines()[1] == "progress: image 1/1 retry 2/2 in 8s (uncertain)"
    assert "留言沒有貼出" in err
    for text in (out, err):
        assert FAKE_TOKEN not in text
        assert "https://" not in text


# C-12 --------------------------------------------------------------------------


def test_c12_two_images_same_requests_as_before(tmp_path, monkeypatch, capsys):
    """C-12: method, URL, headers, body and order of a 2-image send are unchanged; only progress lines and the 1 s spacing are new."""
    _setup_env(tmp_path, monkeypatch)
    img1 = _make_png(tmp_path, "1.png", _png(1))
    img2 = _make_png(tmp_path, "2.jpg", JPEG_BYTES)
    tr = FakeTransport(_default_handler(upload_resps=[_ok(1), _ok(2)]))
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, [str(img1), str(img2)])
    assert code == 0
    gets = [c for c in tr.calls if c["method"] == "GET" and c["url"] == REPO_URL]
    assert len(gets) == 1
    ups = tr.uploads()
    assert [c["url"] for c in ups] == [
        UPLOAD_PREFIX + f"name=image-1.png&content_type=image/png&repository_id={REPO_ID}",
        UPLOAD_PREFIX + f"name=image-2.jpg&content_type=image/jpeg&repository_id={REPO_ID}",
    ]
    assert len(tr.comment_posts()) == 1
    assert [c["method"] for c in tr.calls if c["method"] == "POST"] == ["POST", "POST", "POST"]
    assert ups[0]["headers"] == {
        "Content-Type": "application/octet-stream",
        "Accept": "application/vnd.github+json",
        "Authorization": f"token {FAKE_TOKEN}",
        "User-Agent": "Angareion/0.2.0",
    }
    assert ups[0]["timeout"] == 120.0
    assert ups[0]["body"] == _png(1)
    assert ups[1]["body"] == JPEG_BYTES
    assert tr.comment_posts()[0]["url"].endswith("/issues/10/comments")
    assert sleeps == [1.0]


# C-13 --------------------------------------------------------------------------


def test_c13_help_and_docs_say_100_not_8(capsys):
    """C-13: `send --help`, docs/angareion.md and the skill say 100, and no longer 8."""
    assert main(["send", "--help"]) == 0
    help_text = " ".join(capsys.readouterr().out.split())  # argparse may wrap the line
    assert "up to 100" in help_text
    assert "up to 8" not in help_text

    root = Path(__file__).resolve().parents[2]
    for rel in ("docs/angareion.md", "skills/angareion/SKILL.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "最多 100 張" in text, rel
        assert "最多 8 張" not in text, rel


# C-14 --------------------------------------------------------------------------


def test_c14_one_second_between_images_only_before_each_first_send(tmp_path, monkeypatch, capsys):
    """C-14: 3 images -> upload, 1, upload, 1, upload, comment; nothing before the first upload or before the comment."""
    _setup_env(tmp_path, monkeypatch)
    events: list[tuple] = []
    base = _default_handler(upload_resps=[_ok(1), _ok(2), _ok(3)])

    def handler(call):
        if call["method"] == "POST" and call["url"].startswith(UPLOAD_PREFIX):
            events.append(("up",))
        if call["method"] == "POST" and call["url"].endswith("/comments"):
            events.append(("post",))
        return base(call)

    tr = FakeTransport(handler)
    monkeypatch.setattr("angareion.cli.DefaultHttpTransport", lambda *a, **k: tr)
    code = main(
        ["send", "--channel", "general", "--body", "hi"]
        + sum((["--image", p] for p in _pngs(tmp_path, 3)), []),
        sleeper=lambda s: events.append(("sleep", s)),
    )
    assert code == 0
    assert events == [("up",), ("sleep", 1.0), ("up",), ("sleep", 1.0), ("up",), ("post",)]


def test_c14_single_image_has_no_sleep(tmp_path, monkeypatch, capsys):
    """C-14: 1 image -> no sleep at all."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[_ok(1)]))
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 0
    assert sleeps == []


def test_c14_retry_is_not_extra_spaced(tmp_path, monkeypatch, capsys):
    """C-14: image 2 fails with 500 once -> sleeps [1, 2]; the retry does not add another second."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(_default_handler(upload_resps=[_ok(1), _json_resp(500, {}), _ok(2)]))
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 2))
    assert code == 0
    assert sleeps == [1.0, 2.0]


# Mixed failures (#1074 r3): rate-limit and transient counts are separate; the exit code follows the last failure.


def _rl(retry_after: str | None = None) -> HttpResponse:
    return HttpResponse(429, {"retry-after": retry_after} if retry_after else {}, b"")


def _err500() -> HttpResponse:
    return _json_resp(500, {})


def test_mixed_interleaved_failures_count_separately_and_succeed(tmp_path, monkeypatch, capsys):
    """C-5/C-6/C-8 mixed: 429, 500, 429, 500, then success -> sleeps [60, 2, 120, 8], exit 0, one comment."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(
        _default_handler(upload_resps=[_rl(), _err500(), _rl(), _err500(), _ok(1)])
    )
    code, _, _, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 0
    assert sleeps == [60, 2.0, 120, 8.0]
    assert len(tr.uploads()) == 5
    assert len(tr.comment_posts()) == 1


def test_mixed_last_failure_rate_limit_exits_2(tmp_path, monkeypatch, capsys):
    """Mixed: 500, 500, then 429 x4 -> transient retried twice, rate limit exhausted, last failure is rate limit, exit 2."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(
        _default_handler(upload_resps=[_err500(), _err500(), _rl(), _rl(), _rl(), _rl()])
    )
    code, _, err, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 2
    assert sleeps == [2.0, 8.0, 60, 120, 240]
    assert len(tr.uploads()) == 6
    assert tr.comment_posts() == []
    assert "重傳 3 次仍失敗" in err


@pytest.mark.parametrize("last", [TimeoutError("timed out"), _err500()])
def test_mixed_last_failure_transient_exits_6(tmp_path, monkeypatch, capsys, last):
    """Mixed: 429, 500, 429, then a timeout or 5xx twice -> last failure is transient, exit 6, no comment."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(
        _default_handler(upload_resps=[_rl(), _err500(), _rl(), last, last])
    )
    code, _, err, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 6
    assert sleeps == [60, 2.0, 120, 8.0]
    assert len(tr.uploads()) == 5
    assert tr.comment_posts() == []
    assert "請勿自動重送" in err


def test_mixed_batch_over_900_rate_limit_last_exits_2(tmp_path, monkeypatch, capsys):
    """900 budget, rate limit is the failure that exceeds: 500 (2 s), 429 retry-after 800, 429 retry-after 200 -> exit 2, no sleep for the last."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(
        _default_handler(upload_resps=[_err500(), _rl("800"), _rl("200")])
    )
    code, _, err, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 2
    assert sleeps == [2.0, 800]
    assert len(tr.uploads()) == 3
    assert "超過整批上限 900 秒" in err


def test_mixed_batch_over_900_transient_last_exits_6(tmp_path, monkeypatch, capsys):
    """900 budget, transient is the failure that exceeds: 429 retry-after 895, 500 (2 s, total 897), 500 would need 8 s -> exit 6, no sleep for the last."""
    _setup_env(tmp_path, monkeypatch)
    tr = FakeTransport(
        _default_handler(upload_resps=[_rl("895"), _err500(), _err500()])
    )
    code, _, err, sleeps = _send(tmp_path, monkeypatch, capsys, tr, _pngs(tmp_path, 1))
    assert code == 6
    assert sleeps == [895, 2.0]
    assert len(tr.uploads()) == 3
    assert "超過整批上限 900 秒" in err
    assert "請勿自動重送" in err
