"""#744 PR-B: `agora show session <id> --remote` (C-8, C-9, C-10, C-12)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import hashlib
import json
import time

import pytest

from agora import cli, deadline as dl, header as h, publish, store
from _deadline_744_world import (DEADLINE_RE, ERROR_RE, MISS_RE, OFFLINE_RE, STATUS_RE, budget, calls,  # noqa: F401
                                 machine_state, marker_lines, run, slow, world, env)

ULID_X = "01ARZ3NDEKTSV4RRFFQ69G5FAV"


def _id(ulid):
    return f"agora:{ulid}"


def _remote_dir(env, ulid):
    return env / "agora" / "sessions" / ulid


# ---- C-8 ---------------------------------------------------------------------------------

def test_c8_exactly_two_rclone_calls_with_the_right_shapes(world, env, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    before = machine_state(paths)
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == 0, err
    log = calls(env)
    assert len(log) == 2, log
    root = ["--drive-root-folder-id", "agora"]
    ls, cp = log
    assert ls[ls.index("lsjson"):] == ["lsjson", f"gdrive:sessions/{ulid}", "--hash", "--files-only"]
    assert cp[cp.index("copyto"):cp.index("copyto") + 2] == ["copyto", f"gdrive:sessions/{ulid}/session.md"]
    for c in log:
        assert "--drive-root-folder-id" in c
        assert not {"-R", "--fast-list", "--files-from"} & set(c)
        assert "copy" not in c
    assert not any(c[-1:] == ["gdrive:sessions"] for c in log)
    assert machine_state(paths) == before                # mirror, index, outbox, state: untouched


def test_c8_never_touches_sync_kick_recover_or_folder_id(world, env, monkeypatch, run):
    (ulid,) = world(1)
    def boom(name):
        return lambda *a, **k: pytest.fail(f"{name} must not run")

    for obj, name in ((store, "sync"), (store, "kick_uploader"), (cli, "recover_pending"), (store, "refresh_one"),
                      (store, "take_notices"), (store, "outbox_count")):
        monkeypatch.setattr(obj, name, boom(name))
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == 0, err
    # `folder_id()` only reads the configured root: nothing creates or looks up a folder
    assert len(calls(env)) == 2


def test_c8_document_has_the_shape_of_show(world, env, run):
    (ulid,) = world(1, local=True)
    code, remote_out, err = run("show", "session", _id(ulid), "--remote")
    code2, local_out, _ = run("show", "session", _id(ulid), "--no-sync")
    assert code == code2 == 0 and remote_out == local_out


@pytest.mark.parametrize("extra", [["--local-only"], ["--raw"], ["--fingerprint"], ["--json"], ["--strict"],
                                   ["--no-sync"]])
def test_c8_exclusive_flags(world, env, run, extra):
    (ulid,) = world(1)
    code, out, err = run("show", "session", _id(ulid), "--remote", *extra)
    assert code == cli.EXIT_INPUT and out == "" and "[agora]" in err
    assert calls(env) == []


@pytest.mark.parametrize("argv", [("search", "session", "--remote"), ("edit", "session", f"agora:{ULID_X}", "--remote"),
                                  ("show", "session", "--remote"),
                                  ("show", "session", f"agora:{ULID_X}", f"agora:{ULID_X}", "--remote"),
                                  ("show", "session", "not-a-ulid", "--remote"),
                                  ("show", "session", f"{ULID_X},", "--remote")])
def test_c8_only_show_session_one_strict_ulid(world, env, run, argv):
    world(1)
    code, out, err = run(*argv)
    assert code == cli.EXIT_INPUT and out == ""
    assert calls(env) == []


def test_c8_no_known_root_is_exit_2_and_creates_nothing(env, monkeypatch, run):
    paths = store.Paths.from_env()
    code, out, err = run("show", "session", _id(ULID_X), "--remote")
    assert code == cli.EXIT_ERROR and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and ERROR_RE.match(marks[0]) and marks[0].endswith("reason=no-root"), marks
    assert calls(env) == [] and not (paths.config / "config.json").exists()


# ---- C-9 ---------------------------------------------------------------------------------

def test_c9_success_prints_status_and_the_remote_version_even_with_a_newer_local_one(world, env, run):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    (paths.outbox / ulid).mkdir(parents=True, exist_ok=True)       # a not-yet-uploaded local version
    (paths.outbox / ulid / "session.md").write_text("newer local", encoding="utf-8")
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == 0 and "newer local" not in out
    status = marker_lines(err)
    assert len(status) == 1 and STATUS_RE.match(status[0]), status
    md5 = hashlib.md5((_remote_dir(env, ulid) / "session.md").read_bytes()).hexdigest()
    assert status[0] == f"agora-remote-status {_id(ulid)} remote_md5={md5} in_outbox=yes"
    assert (paths.outbox / ulid / "session.md").read_text(encoding="utf-8") == "newer local"


def test_c9_in_outbox_no_when_nothing_waits(world, env, run):
    (ulid,) = world(1)
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == 0 and marker_lines(err)[0].endswith("in_outbox=no")


def test_c9_reads_only_never_writes_the_machine(world, env, run):
    (ulid,) = world(1)
    paths = store.Paths.from_env()
    before = machine_state(paths)
    run("show", "session", _id(ulid), "--remote")
    assert machine_state(paths) == before
    assert not paths.mirror.exists() or list(paths.mirror.rglob("*")) == []


def _bad_remote(env, ulid, how):
    f = _remote_dir(env, ulid) / "session.md"
    text = f.read_bytes()
    if how == "id":                                        # another session's id: a mix-up on Drive
        f.write_bytes(text.replace(ulid.encode(), b"01ARZ3NDEKTSV4RRFFQ69G5FAV", 1))
    elif how == "utf8":
        f.write_bytes(b"\xff\xfe" + text)
    elif how == "raw":
        for p in _remote_dir(env, ulid).iterdir():
            if p.name != "session.md":
                p.unlink()
    elif how == "garbage":
        f.write_bytes(b"not a document at all")


@pytest.mark.parametrize("how,reason", [("id", "unreadable"), ("utf8", "unreadable"), ("garbage", "unreadable"),
                                        ("raw", "unfinished")])
def test_c9_unusable_remote_is_exit_2_with_a_reason(world, env, run, how, reason):
    (ulid,) = world(1, local=True)
    paths = store.Paths.from_env()
    before = machine_state(paths)
    _bad_remote(env, ulid, how)
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_ERROR and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and ERROR_RE.match(marks[0]) and marks[0].endswith(f"reason={reason}"), marks
    assert machine_state(paths) == before


def test_c9_md5_that_differs_from_the_listing_is_refused(world, env, monkeypatch, run):
    (ulid,) = world(1)
    real = store.Drive.list_one

    def lying(self, u, **kw):
        files = real(self, u, **kw)
        return {**files, "session.md": "0" * 32}

    monkeypatch.setattr(store.Drive, "list_one", lying)
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_ERROR and out == ""
    assert marker_lines(err)[0].endswith("reason=md5-mismatch")


def test_c9_temp_file_is_gone_afterwards(world, env, monkeypatch, run, tmp_path):
    (ulid,) = world(1)
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    monkeypatch.setenv("TMPDIR", str(tmpdir))
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", None)
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == 0 and list(tmpdir.iterdir()) == []


# ---- C-10 --------------------------------------------------------------------------------

def test_c10_deadline_is_exit_11_with_show_remote_marker(world, env, monkeypatch, run):
    (ulid,) = world(1)
    slow(monkeypatch, f"sessions/{ulid}", 8)
    budget(monkeypatch, 1)
    t0 = time.monotonic()
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert time.monotonic() - t0 < 6
    assert code == cli.EXIT_DEADLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and DEADLINE_RE.match(marks[0]), marks
    assert marks[0].startswith(f"agora-deadline show-remote {_id(ulid)} ")


def test_c10_deadline_during_the_download_is_also_11(world, env, monkeypatch, run):
    (ulid,) = world(1)
    slow(monkeypatch, "copyto", 8)
    budget(monkeypatch, 1)
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_DEADLINE and out == ""
    assert len(calls(env)) == 2


def test_c10_offline_is_exit_13(world, env, monkeypatch, run):
    (ulid,) = world(1)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "dial tcp 1.2.3.4:443: connect: network is unreachable")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_RC", "7")
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_REMOTE_OFFLINE and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and OFFLINE_RE.match(marks[0]) and marks[0].endswith(f"{_id(ulid)} rc=7"), marks
    assert "dial tcp" not in marks[0]


@pytest.mark.parametrize("rc_env", [{}, {"FAKE_RCLONE_NOT_FOUND_RC": "3"}])
def test_c10_remote_miss_is_exit_14(world, env, monkeypatch, run, rc_env):
    world(1)
    for k, v in rc_env.items():
        monkeypatch.setenv(k, v)
    code, out, err = run("show", "session", _id(ULID_X), "--remote")
    assert code == cli.EXIT_REMOTE_MISS == 14 and out == ""
    marks = marker_lines(err)
    assert len(marks) == 1 and MISS_RE.match(marks[0]) and marks[0] == f"agora-remote-miss {_id(ULID_X)}", marks


def test_c10_folder_without_session_md_is_unfinished_by_the_listing_not_the_copy_rc(world, env, run):
    (ulid,) = world(1)
    (_remote_dir(env, ulid) / "session.md").unlink()
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_ERROR and out == ""
    assert marker_lines(err)[0].endswith("reason=unfinished")
    assert len(calls(env)) == 1                          # no copyto at all


def test_c10_unreadable_listing_is_exit_2_not_miss(world, env, monkeypatch, run):
    (ulid,) = world(1)
    real = store.Drive._run

    def junk(self, *args, **kw):
        out = real(self, *args, **kw)
        return "not json" if args and args[0] == "lsjson" else out

    monkeypatch.setattr(store.Drive, "_run", junk)
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_ERROR and out == "" and marker_lines(err) == []


def test_c10_other_failure_is_exit_2(world, env, monkeypatch, run):
    (ulid,) = world(1)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "500 backend error")
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_ERROR and out == "" and marker_lines(err) == []


def test_c10_rate_limit_words_are_exit_12_with_one_marker_line(world, env, monkeypatch, run):
    """C1c (C-33 (R), C-23 v2): a rate limit is exit 12 and its own marker line; it was a plain 2 until C1c."""
    (ulid,) = world(1)
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "lsjson")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", "googleapi: Error 429: rateLimitExceeded")
    code, out, err = run("show", "session", _id(ulid), "--remote")
    assert code == cli.EXIT_RATE_LIMITED == 12 and out == ""
    assert len(marker_lines(err)) == 1 and marker_lines(err)[0].startswith(f"agora-rate-limited show-remote {_id(ulid)} next=")


# ---- C-19 --------------------------------------------------------------------------------

def test_c19_help_and_readme_name_the_flag(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "--remote" in capsys.readouterr().out
    readme = (__import__("pathlib").Path(cli.__file__).resolve().parents[2] / "README.md").read_text(encoding="utf-8")
    assert "show session agora:01K6… --remote" in readme


def test_c19_local_only_lists_remote_as_a_conflict(world, env, run):
    (ulid,) = world(1, local=True)
    code, out, err = run("show", "session", _id(ulid), "--local-only", "--remote")
    assert code == cli.EXIT_INPUT and out == "" and "--remote" in err and calls(env) == []
