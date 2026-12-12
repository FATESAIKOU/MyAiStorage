"""#744 PR-A: `agora show session <id> --local-only` (C-1 .. C-10)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import os
import re
import sys
from pathlib import Path

import pytest

from agora import cli, fingerprint, publish, store
from agora import header as h

ULID = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
ID = f"agora:{ULID}"


def _boom(name):
    def f(*a, **kw):
        raise AssertionError(f"{name} must not be called")
    return f


@pytest.fixture
def guarded(tmp_path, monkeypatch):
    """Every way out of the machine fails and leaves a trace; the clock is fixed."""
    trace = tmp_path / "rclone-called"
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\necho called >> {trace}\nexit 99\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_NOW", "1790000100")
    for name in ("sync", "kick_uploader"):
        if hasattr(store, name):
            monkeypatch.setattr(store, name, _boom(f"store.{name}"))
    for mod, name in ((cli, "kick_uploader"), (cli, "recover_pending"), (cli, "_sync_for"),
                      (publish, "kick_uploader")):
        if hasattr(mod, name):
            monkeypatch.setattr(mod, name, _boom(name))
    monkeypatch.setattr(store, "take_notices", _boom("take_notices"))
    monkeypatch.setattr(store, "outbox_ulids", _boom("outbox_ulids"))
    monkeypatch.setattr(store, "outbox_count", _boom("outbox_count"))
    monkeypatch.setattr(store, "Index", _boom("Index"))
    yield trace
    assert not trace.exists(), "rclone was called"


def _run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _header(ulid=ULID, **extra):
    hdr = {"type": "Session", "title": "標題", "description": "說明\n多行", "tags": ["a", "b"],
           "id": f"agora:{ulid}", "refs": [], "case": None,
           "custom": {"nested": {"k": [1, 2]}},
           "agora": {"header": 2, "updated_at": "2026-10-20T09:00:00Z", "relation": "import", "parents": []}}
    hdr.update(extra)
    return hdr


def _put_mirror(body="## user\n你好\n", hdr=None, ulid=ULID):
    paths = store.Paths.from_env()
    d = paths.mirror / ulid
    d.mkdir(parents=True, exist_ok=True)
    hdr = hdr or _header(ulid)
    (d / "session.md").write_bytes(h.dump_document(hdr, body).encode("utf-8"))
    return paths, hdr, body


def _tree(root: Path):
    return {str(p.relative_to(root)): open(p, "rb").read() for p in sorted(root.rglob("*")) if p.is_file()} if root.exists() else {}


def _all_state(paths):
    return (_tree(paths.mirror), _tree(paths.outbox), _tree(paths.state), _tree(paths.cache))


def _status(err):
    lines = [l for l in err.splitlines() if l.startswith("agora-local-status ")]
    assert len(lines) == 1, err
    return lines[0]


# ---- C-1 ---------------------------------------------------------------------------------

@pytest.mark.parametrize("extra", [["--raw"], ["--fingerprint"], ["--json"], ["--strict"], ["--no-sync"]])
def test_c1_exclusive_flags(guarded, capsys, extra):
    _put_mirror()
    code, out, err = _run(capsys, "show", "session", ID, "--local-only", *extra)
    assert code == cli.EXIT_INPUT and out == "" and "[agora]" in err


@pytest.mark.parametrize("action", ["search", "edit", "delete", "pull"])
def test_c1_other_actions_refuse(guarded, capsys, action):
    code, out, err = _run(capsys, action, "session", ID, "--local-only")
    assert code == cli.EXIT_INPUT and out == "" and "[agora]" in err


def test_c1_validation_before_any_io(guarded, capsys):
    _put_mirror()
    paths = store.Paths.from_env()
    before = _all_state(paths)
    _run(capsys, "show", "session", ID, "--local-only", "--raw")
    assert _all_state(paths) == before


def test_c1_plain_show_unchanged_flag_absent(capsys, guarded):
    """Without the flag the normal path runs (and here reaches the guarded sync)."""
    _put_mirror()
    code, _, err = _run(capsys, "show", "session", ID)
    assert code == cli.EXIT_ERROR and "recover_pending must not be called" in err
    code, _, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 0


# ---- C-2 ---------------------------------------------------------------------------------

@pytest.mark.parametrize("arg", [ULID, ID])
def test_c2_both_forms_accepted(guarded, capsys, arg):
    _put_mirror()
    code, out, err = _run(capsys, "show", "session", arg, "--local-only")
    assert code == 0 and out


@pytest.mark.parametrize("bad", [
    "01ARZ3NDEKTSV4RRFFQ69G5FA", "01ARZ3NDEKTSV4RRFFQ69G5FAVV", "01arz3ndektsv4rrffq69g5fav",
    "01ARZ3NDEKTSV4RRFFQ69G5FAU", "../../etc/passwd",
    f"{ID},", f"{ULID},", f"{ULID}\n", f"{ID}\n", "agora:agora:" + ULID,
    "foo:01ARZ3NDEKTSV4RRFFQ69G5FAV", "a/b", "",
])
def test_c2_bad_ids_exit_1_not_miss(guarded, capsys, bad):
    code, out, err = _run(capsys, "show", "session", bad, "--local-only")
    assert code == cli.EXIT_INPUT and out == "" and "agora-local-miss" not in err


def test_c2_first_char_above_7_is_a_valid_ulid_name(guarded, capsys):
    ulid = "81ARZ3NDEKTSV4RRFFQ69G5FAV"        # store._ULID_NAME accepts it; no 0-7 limit
    _put_mirror(hdr=_header(ulid), ulid=ulid)
    code, out, err = _run(capsys, "show", "session", ulid, "--local-only")
    assert code == 0 and out


def test_c2_trailing_comma_touches_nothing(guarded, capsys, monkeypatch):
    paths, _, _ = _put_mirror()
    before = _all_state(paths)
    monkeypatch.setattr(store.Paths, "from_env", _boom("Paths.from_env"))
    code, out, err = _run(capsys, "show", "session", ID + ",", "--local-only")
    assert code == cli.EXIT_INPUT and out == "" and "agora-local-miss" not in err
    assert _all_state(paths) == before


def test_exit_codes_are_in_numeric_order():
    import inspect, re as _re
    src = inspect.getsource(cli).split("\n")
    nums = [int(m.group(1)) for l in src if (m := _re.match(r"EXIT_[A-Z_]+ = (\d+)\b", l))]
    assert nums == sorted(nums)


def test_c2_missing_and_multiple_ids(guarded, capsys):
    assert _run(capsys, "show", "session", "--local-only")[0] == cli.EXIT_INPUT
    other = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
    code, out, _ = _run(capsys, "show", "session", ULID, other, "--local-only")
    assert code == cli.EXIT_INPUT and out == ""


# ---- C-3 ---------------------------------------------------------------------------------

def test_c3_success_prints_dump_document(guarded, capsys):
    paths, hdr, body = _put_mirror(body="## user\n你好\n\n```\ncode\n```\n")
    code, out, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 0
    assert out == h.dump_document(hdr, body)
    parsed, pbody = h.split_document(out)
    assert parsed["custom"] == {"nested": {"k": [1, 2]}} and parsed["description"] == "說明\n多行"
    assert pbody == body


def test_c3_ignores_a_stale_index_and_reads_the_mirror_once(guarded, capsys, monkeypatch):
    paths, hdr, body = _put_mirror(body="NEW body\n")
    # a stale index row exists on disk; the mirror is the only source
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "index.db").write_bytes(b"not a database")
    code, out, _ = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 0 and out == h.dump_document(hdr, body)


# ---- C-4 ---------------------------------------------------------------------------------

def test_c4_miss(guarded, capsys):
    code, out, err = _run(capsys, "show", "session", ID, "--local-only")
    lines = err.splitlines()
    assert code == cli.EXIT_LOCAL_MISS == 9 and out == ""
    assert lines[0] == f"agora-local-miss {ID}"
    assert lines[1] == "[agora] 本機沒有此 session；未查詢雲端"


def test_c4_miss_same_with_cold_index_and_remote_data(guarded, capsys, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_REMOTE", str(tmp_path / "remote"))
    (tmp_path / "remote" / "sessions" / ULID).mkdir(parents=True)
    (tmp_path / "remote" / "sessions" / ULID / "session.md").write_text("x", encoding="utf-8")
    code, out, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 9 and err.splitlines()[0] == f"agora-local-miss {ID}"


# ---- C-5 ---------------------------------------------------------------------------------

def _assert_error(capsys, paths, before):
    code, out, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == cli.EXIT_LOCAL_ERROR == 10 and out == ""
    assert err.splitlines()[0] == f"agora-local-error {ID}"
    assert err.splitlines()[1] == "[agora] 本機 session 無法讀取或不一致"
    assert _all_state(paths) == before


def test_c5_bad_utf8(guarded, capsys):
    paths, _, _ = _put_mirror()
    (paths.mirror / ULID / "session.md").write_bytes(b"---\nid: \xff\xfe\n---\nbody")
    _assert_error(capsys, paths, _all_state(paths))


def test_c5_bad_yaml_header(guarded, capsys):
    paths, _, _ = _put_mirror()
    (paths.mirror / ULID / "session.md").write_text("---\n: : [unclosed\n---\nbody", encoding="utf-8")
    _assert_error(capsys, paths, _all_state(paths))


def test_c5_id_mismatch(guarded, capsys):
    paths, _, _ = _put_mirror(hdr=_header("01ARZ3NDEKTSV4RRFFQ69G5FAW"))
    _assert_error(capsys, paths, _all_state(paths))


def test_c5_unicode_error_injected_is_not_exit_2(guarded, capsys, monkeypatch):
    paths, _, _ = _put_mirror()
    def bad(text):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "injected")
    monkeypatch.setattr(h, "split_document", bad)
    _assert_error(capsys, paths, _all_state(paths))


def test_c5_oserror_on_read(guarded, capsys, monkeypatch):
    paths, _, _ = _put_mirror()
    before = _all_state(paths)
    real = Path.read_bytes
    def bad(self):
        if self.name == "session.md":
            raise PermissionError("denied")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", bad)
    _assert_error(capsys, paths, before)


@pytest.mark.parametrize("index_state", ["missing", "garbage"])
def test_c5_index_state_does_not_matter(guarded, capsys, index_state):
    paths, hdr, body = _put_mirror()
    if index_state == "garbage":
        paths.state.mkdir(parents=True, exist_ok=True)
        (paths.state / "index.db").write_bytes(b"garbage")
    code, out, _ = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 0 and out == h.dump_document(hdr, body)


# ---- C-6 / M1 / M3 -----------------------------------------------------------------------

def _stamp(paths, value):
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(value, encoding="utf-8")


@pytest.mark.parametrize("stamp,want", [
    ("1790000040.9", "59"), ("1790000100", "0"), ("1790009999", "future"),
    ("garbage", "unknown"), ("nan", "unknown"), (None, "unknown"),
])
def test_c6_sync_age(guarded, capsys, stamp, want):
    paths, _, _ = _put_mirror()
    if stamp is not None:
        _stamp(paths, stamp)
    code, out, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 0
    assert _status(err) == f"agora-local-status {ID} sync_age_seconds={want} in_outbox=no"
    assert "agora-local-status" not in out and "sync_age" not in out


def test_c6_miss_and_error_also_print_status(guarded, capsys):
    code, _, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 9 and re.fullmatch(rf"agora-local-status {ID} sync_age_seconds=unknown in_outbox=no", _status(err))
    paths, _, _ = _put_mirror(hdr=_header("01ARZ3NDEKTSV4RRFFQ69G5FAW"))
    code, _, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 10 and "agora-local-status" in err


# ---- C-7 / M1 ----------------------------------------------------------------------------

def test_c7_outbox_yes_with_mirror_missing_exit_9(guarded, capsys):
    paths = store.Paths.from_env()
    (paths.outbox / ULID).mkdir(parents=True)
    (paths.outbox / ULID / "session.md").write_text("x", encoding="utf-8")
    before = _all_state(paths)
    code, out, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 9 and "in_outbox=yes" in _status(err)
    assert _all_state(paths) == before and (paths.outbox / ULID).is_dir()


@pytest.mark.parametrize("name", [f".done-{ULID}"])
def test_c7_done_alone_mirror_missing_exit_9(guarded, capsys, name):
    paths = store.Paths.from_env()
    (paths.outbox / name).mkdir(parents=True)
    code, out, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 9 and "in_outbox=yes" in _status(err)
    assert [p.name for p in paths.outbox.iterdir()] == [name]


@pytest.mark.parametrize("name", [ULID, f".old-{ULID}", f".tmp-{ULID}", f".done-{ULID}"])
def test_c7_remnants_count_and_nothing_is_renamed(guarded, capsys, name):
    paths, hdr, body = _put_mirror()
    (paths.outbox / name).mkdir(parents=True)
    if name.startswith(".tmp-"):    # F1 shape (store.outbox_folders): .old- folder plus .tmp-/session.md
        (paths.outbox / name / "session.md").write_text("x", encoding="utf-8")
        (paths.outbox / f".old-{ULID}").mkdir()
        name = None
    code, out, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 0 and "in_outbox=yes" in _status(err) and "未上傳" in err
    assert sorted(p.name for p in paths.outbox.iterdir()) == ([f".old-{ULID}", f".tmp-{ULID}"] if name is None else [name])
    assert "未上傳" not in out


def test_c7_no_and_unknown(guarded, capsys, monkeypatch):
    paths, _, _ = _put_mirror()
    (paths.outbox).mkdir(parents=True)
    (paths.outbox / "01ARZ3NDEKTSV4RRFFQ69G5FAW").mkdir()
    assert "in_outbox=no" in _status(_run(capsys, "show", "session", ID, "--local-only")[2])
    def bad(p):
        raise PermissionError("denied")
    monkeypatch.setattr(store, "outbox_folders", bad)
    code, _, err = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 0 and "in_outbox=unknown" in _status(err) and "未上傳" in err


# ---- C-8 / C-9 ---------------------------------------------------------------------------

@pytest.mark.parametrize("case", ["success", "miss", "error"])
def test_c8_zero_calls_and_state_unchanged(guarded, capsys, case):
    paths = store.Paths.from_env()
    if case == "success":
        _put_mirror()
    elif case == "error":
        _put_mirror(hdr=_header("01ARZ3NDEKTSV4RRFFQ69G5FAW"))
    paths.pending.mkdir(parents=True, exist_ok=True)
    (paths.pending / f"{ULID}.json").write_text('{"agora_id": "%s"}' % ID, encoding="utf-8")
    (paths.outbox / ULID).mkdir(parents=True, exist_ok=True)
    before = _all_state(paths)
    code, _, _ = _run(capsys, "show", "session", ID, "--local-only")
    assert code == {"success": 0, "miss": 9, "error": 10}[case]
    assert _all_state(paths) == before
    assert not paths.state.joinpath("index.db").exists()


def test_c9_does_not_touch_locks(guarded, capsys, monkeypatch):
    import fcntl
    monkeypatch.setattr(fcntl, "flock", _boom("flock"))
    monkeypatch.setattr(fcntl, "lockf", _boom("lockf"))
    paths, hdr, body = _put_mirror()
    code, out, _ = _run(capsys, "show", "session", ID, "--local-only")
    assert code == 0 and out == h.dump_document(hdr, body)
    assert _run(capsys, "show", "session", "01ARZ3NDEKTSV4RRFFQ69G5FAW", "--local-only")[0] == 9


def test_c9_held_lock_files_do_not_block(guarded, capsys):
    import fcntl
    paths, hdr, body = _put_mirror()
    paths.state.mkdir(parents=True, exist_ok=True)
    fds = []
    for name in ("upload.lock", "index.lock", "index.db"):
        f = open(paths.state / name, "a+")
        fcntl.flock(f, fcntl.LOCK_EX)
        fds.append(f)
    try:
        code, out, _ = _run(capsys, "show", "session", ID, "--local-only")
    finally:
        for f in fds:
            f.close()
    assert code == 0 and out == h.dump_document(hdr, body)


# ---- C-10 --------------------------------------------------------------------------------

def test_c10_capabilities(capsys):
    code, out, _ = _run(capsys, "capabilities", "--json")
    data = json.loads(out)
    assert code == 0 and data["cli"]["show_local_only_flag"] is True
    assert data["capabilities"]["version"] >= 8 and data["schema_version"] == 1
    assert fingerprint.CAPABILITIES_PAYLOAD["capabilities"]["version"] > 7


@pytest.mark.parametrize("make", ["tmp_alone", "plain_file", "old_and_tmp", "none"])
def test_c7_uses_outbox_folders_shape(guarded, capsys, make):
    paths, _, _ = _put_mirror()
    paths.outbox.mkdir(parents=True)
    if make == "tmp_alone":
        (paths.outbox / f".tmp-{ULID}").mkdir()
    elif make == "plain_file":
        (paths.outbox / ULID).write_text("x", encoding="utf-8")
    elif make == "old_and_tmp":
        (paths.outbox / f".old-{ULID}").mkdir()
        (paths.outbox / f".tmp-{ULID}").mkdir()
    want = "no" if make == "none" else "yes"
    assert f"in_outbox={want}" in _status(_run(capsys, "show", "session", ID, "--local-only")[2])
