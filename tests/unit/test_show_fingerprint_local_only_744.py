"""#744 PR-A2: `agora show session <id> --fingerprint --local-only`."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import sys
from pathlib import Path

import pytest

from agora import cli, fingerprint, publish, store
from agora import header as h

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"


def _boom(name):
    def f(*a, **kw):
        raise AssertionError(f"{name} must not be called")
    return f


@pytest.fixture
def env(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_NOW", "1790000000")
    return tmp_path


def _guard_all(tmp_path, monkeypatch):
    """After setup: rclone leaves a trace and fails; sync/uploader/index are tripwires."""
    trace = tmp_path / "rclone-called"
    wrapper = tmp_path / "rclone-guard"
    wrapper.write_text(f"#!/bin/sh\necho called >> {trace}\nexit 99\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    for name in ("sync", "kick_uploader", "take_notices", "outbox_ulids", "outbox_count", "Index"):
        if hasattr(store, name):
            monkeypatch.setattr(store, name, _boom(f"store.{name}"))
    for mod, name in ((cli, "kick_uploader"), (cli, "recover_pending"), (store, "refresh_one"),
                      (publish, "kick_uploader")):
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, _boom(name))
    monkeypatch.setattr(fingerprint, "read_session_document", _boom("read_session_document"))
    return trace


def _run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _header(ulid=None, agent="claude"):
    ulid = ulid or h.new_ulid()
    return {"type": "Session", "title": "t", "description": "d", "tags": [], "id": f"agora:{ulid}",
            "refs": [], "case": None,
            "agora": {"header": 2, "created_at": "2026-10-01T09:00:00Z", "updated_at": "2026-10-20T09:00:00Z",
                      "relation": "import", "parents": [],
                      "source": {"agent": agent, "session_id": "ses_1", "created_at": "2026-10-01T09:00:00Z"}}}


def _remember(body, **kw):
    hdr = _header(**kw)
    paths = store.Paths.from_env()
    store.remember(paths, store.stage(paths, hdr, body, b'{"x": 1}'))
    return hdr["id"], hdr["id"].split(":", 1)[1], hdr, paths


def _status(err):
    lines = [l for l in err.splitlines() if l.startswith("agora-local-status ")]
    assert len(lines) == 1, err
    return lines[0]


def test_flags_allowed_and_exclusions(env, capsys, monkeypatch):
    sid, *_ = _remember("## user\nhi\n")
    trace = _guard_all(env, monkeypatch)
    code, out, err = _run(capsys, "show", "session", sid, "--fingerprint", "--local-only")
    assert code == 0 and out.startswith("sha256:")
    for extra in (["--raw"], ["--json"], ["--strict"], ["--no-sync"]):
        code, out, err = _run(capsys, "show", "session", sid, "--fingerprint", "--local-only", *extra)
        assert code == cli.EXIT_INPUT and out == "" and "[agora]" in err, extra
    assert not trace.exists()


def test_bad_id(env, capsys, monkeypatch):
    trace = _guard_all(env, monkeypatch)
    code, out, err = _run(capsys, "show", "session", "agora:nope", "--fingerprint", "--local-only")
    assert code == cli.EXIT_INPUT and out == "" and "[agora]" in err
    assert not trace.exists()


def test_stdout_byte_identical_to_plain_show_fingerprint(env, capsys, monkeypatch):
    sid, *_ = _remember("## user\n你好\n\n## assistant\n哈囉\n")
    code1, out1, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    trace = _guard_all(env, monkeypatch)
    code2, out2, err2 = _run(capsys, "show", "session", sid, "--fingerprint", "--local-only")
    assert code1 == code2 == 0 and out1 == out2 and out1.startswith("sha256:")
    assert _status(err2).startswith(f"agora-local-status {sid} sync_age_seconds=")
    assert not trace.exists()


def test_mirror_wins_over_outbox(env, capsys, monkeypatch):
    mirror_body, outbox_body = "## user\nmirror\n", "## user\noutbox\n"
    sid, ulid, hdr, paths = _remember(mirror_body)
    (paths.outbox / ulid).mkdir(parents=True, exist_ok=True)
    (paths.outbox / ulid / "session.md").write_bytes(h.dump_document(hdr, outbox_body).encode("utf-8"))
    old = fingerprint.session_fingerprint(paths, ulid)   # the outbox-first path (a plain show would sync it away)
    assert old == fingerprint.content_fingerprint(hdr, outbox_body)
    _guard_all(env, monkeypatch)
    code, out, err = _run(capsys, "show", "session", sid, "--fingerprint", "--local-only")
    assert code == 0 and out.strip() == fingerprint.content_fingerprint(hdr, mirror_body)
    assert out.strip() != old
    assert "in_outbox=yes" in _status(err)


def test_miss(env, capsys, monkeypatch):
    trace = _guard_all(env, monkeypatch)
    sid = f"agora:{h.new_ulid()}"
    code, out, err = _run(capsys, "show", "session", sid, "--fingerprint", "--local-only")
    assert code == cli.EXIT_LOCAL_MISS == 9 and out == ""
    assert f"agora-local-miss {sid}" in err and _status(err)
    assert not trace.exists()


def test_error_corrupt_and_unsupported(env, capsys, monkeypatch):
    sid, ulid, hdr, paths = _remember("## user\nx\n")
    (paths.mirror / ulid / "session.md").write_bytes(b"\xff\xfe not utf8")
    _guard_all(env, monkeypatch)
    code, out, err = _run(capsys, "show", "session", sid, "--fingerprint", "--local-only")
    assert code == cli.EXIT_LOCAL_ERROR == 10 and out == ""
    assert f"agora-local-error {sid}" in err and _status(err)


def test_unsupported_header_fails_closed(env, capsys, monkeypatch):
    sid, *_ = _remember("## user\nx\n", agent="someother")
    _guard_all(env, monkeypatch)
    code, out, err = _run(capsys, "show", "session", sid, "--fingerprint", "--local-only")
    assert code == cli.EXIT_INPUT and out == "" and "[agora]" in err


@pytest.mark.parametrize("body", ["## user\r\nhello\r\n\r\n## assistant\r\nworld\r\n", "## user\rlone\rcr\r"])
def test_crlf_and_lone_cr_match_search_content_fingerprint(env, capsys, monkeypatch, body):
    sid, *_ = _remember(body)
    code, search_out, _ = _run(capsys, "search", "session", "--json", "--fingerprint", "--no-sync")
    assert code == 0
    expected = json.loads(search_out)[0]["content_fingerprint"]
    _guard_all(env, monkeypatch)
    code, out, _ = _run(capsys, "show", "session", sid, "--fingerprint", "--local-only")
    assert code == 0 and out.strip() == expected


def test_capabilities_flag(env, capsys):
    code, out, _ = _run(capsys, "capabilities", "--json")
    data = json.loads(out)
    assert code == 0 and data["cli"]["show_fingerprint_local_only_flag"] is True
    assert data["capabilities"]["version"] >= 9
