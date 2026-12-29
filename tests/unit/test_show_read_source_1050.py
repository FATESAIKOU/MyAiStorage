import _guard  # noqa: F401

import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agora import cli, fingerprint, header as h, read_source, store
from agora.exit_codes import EXIT_DEADLINE, EXIT_RATE_LIMITED, EXIT_REMOTE_OFFLINE

ULID = "01J00000000000000000000001"
AGORA_ID = f"agora:{ULID}"
VECTORS_PATH = Path(__file__).resolve().parent.parent / "fixtures" / "read_source_vectors.json"
STRICT_RE = re.compile(
    r"^agora-read-source agora:[0-9A-HJKMNP-TV-Z]{26} "
    r"source=(cloud|local|none) "
    r"reason=(current|updated|throttled|local_write|offline|unreadable|empty|unfinished|gone|no_sessions|orphans|deadline|rate_limited)$"
)
EXPECTED_EXIT_CODES: dict[tuple[str, str], int] = {
    ("cloud", "current"): 0,
    ("cloud", "updated"): 0,
    ("local", "throttled"): 0,
    ("local", "local_write"): 0,
    ("local", "offline"): 0,
    ("local", "unreadable"): 0,
    ("local", "empty"): 0,
    ("local", "unfinished"): 0,
    ("local", "gone"): 0,
    ("local", "no_sessions"): 0,
    ("local", "orphans"): 0,
    ("local", "deadline"): 0,
    ("local", "rate_limited"): 0,
    ("none", "offline"): 13,
    ("none", "unreadable"): 2,
    ("none", "empty"): 2,
    ("none", "unfinished"): 1,
    ("none", "gone"): 1,
    ("none", "no_sessions"): 1,
    ("none", "orphans"): 1,
    ("none", "deadline"): 11,
    ("none", "rate_limited"): 12,
}


def _parse_line(line: str) -> tuple[str, str] | None:
    m = STRICT_RE.match(line)
    if m is None:
        return None
    pair = (m.group(1), m.group(2))
    return pair if pair in read_source.VALID_PAIRS else None


def _marker_lines(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("agora-read-source")]


def _write_local_session(paths: store.Paths, ulid: str = ULID, body: str = "hello\n", *,
                         title: str = "probe", cloud: bool = True) -> str:
    hdr = {
        "id": f"agora:{ulid}",
        "title": title,
        "tags": [],
        "agora": {
            "header": h.HEADER_VERSION,
            "source": {"agent": "claude", "session_id": "s1"},
            "updated_at": "2026-12-29T00:00:00Z",
            "relation": None,
            "parents": [],
        },
    }
    text = h.dump_document(hdr, body)
    folder = paths.mirror / ulid
    folder.mkdir(parents=True, exist_ok=True)
    md = folder / "session.md"
    md.write_text(text, encoding="utf-8")
    md5 = store.md5_file(md)
    idx = store.Index(paths)
    idx.put(ulid, md5, hdr, body)
    return md5


def _set_last_sync(paths: store.Paths, age_seconds: float) -> None:
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(time.time() - age_seconds), encoding="utf-8")


def _show_args(agora_id: str = AGORA_ID, *, fingerprint_flag: bool = False,
               raw: bool = False, no_sync: bool = False, local_only: bool = False,
               remote: bool = False, deadline=None):
    return SimpleNamespace(
        action="show",
        type="session",
        ids=[agora_id],
        fingerprint=fingerprint_flag,
        raw=raw,
        no_sync=no_sync,
        local_only=local_only,
        remote=remote,
        json=False,
        strict=False,
        deadline=deadline,
    )


# --- C-1050-10: Shared vector file ---

def _load_vectors():
    return json.loads(VECTORS_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("vec", _load_vectors())
def test_c1050_10_read_source_vectors(vec):
    line = vec["line"]
    parsed = _parse_line(line)
    if vec["valid"]:
        assert STRICT_RE.match(line) is not None
        assert parsed == (vec["source"], vec["reason"])
        assert EXPECTED_EXIT_CODES[parsed] == vec["exit_code"]
    else:
        assert parsed is None


def test_c1050_10_vectors_cover_all_valid_pairs():
    vectors = _load_vectors()
    valid_pairs = {(v["source"], v["reason"]) for v in vectors if v["valid"]}
    assert valid_pairs == set(read_source.VALID_PAIRS)
    assert valid_pairs == set(EXPECTED_EXIT_CODES.keys())
    assert len(valid_pairs) == 22


# --- C-1050-8: capabilities --json ---

def test_c1050_8_capabilities_version_and_flag(capsys):
    rc = cli.cmd_capabilities(["--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == 1
    assert payload["capabilities"]["version"] >= 22
    assert payload["cli"]["show_read_source_line"] is True


# --- C-1050-1 & C-1050-2: throttled, cloud, flags ---

def test_c1050_2_show_throttled_emits_local_throttled(capsys):
    paths = store.Paths.from_env()
    _write_local_session(paths)
    _set_last_sync(paths, 5)
    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    lines = _marker_lines(capsys.readouterr().err)
    assert lines == [f"agora-read-source {AGORA_ID} source=local reason=throttled"]


@pytest.mark.parametrize("flag", ["default", "fingerprint", "no_sync"])
def test_c1050_1_show_variants_emit_exactly_one_marker(monkeypatch, capsys, flag):
    paths = store.Paths.from_env()
    _write_local_session(paths)
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "current")
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    args = _show_args(
        fingerprint_flag=(flag == "fingerprint"),
        no_sync=(flag == "no_sync"),
    )
    rc = cli.cmd_show(args, paths)
    assert rc == 0
    lines = _marker_lines(capsys.readouterr().err)
    assert len(lines) == 1
    assert STRICT_RE.match(lines[0])
    assert lines[0] == f"agora-read-source {AGORA_ID} source=cloud reason=current"


# --- C-1050-3 & C-1050-5: all local / none reasons and old stderr prefixes ---

@pytest.mark.parametrize(
    "state,err,root_exists,expected_reason,expected_prefix",
    [
        ("current", None, True, "current", None),
        ("updated", None, True, "updated", None),
        ("local", None, True, "local_write", None),
        ("failed", store.StoreError("network down", returncode=1), True, "offline",
         "[agora] 連不上 Drive，改查本機索引："),
        ("failed", store.StoreError("permission denied", returncode=1), True, "unreadable",
         f"[agora] {ULID} 讀不到，先跳過："),
        ("empty", None, True, "empty", f"[agora] {ULID} 讀不到，先跳過："),
        ("unfinished", None, True, "unfinished", None),
        ("gone", None, True, "gone", None),
        ("gone", None, False, "no_sessions", "[agora] Drive 上找不到 sessions/，"),
        ("orphans", None, True, "orphans", None),
    ],
)
def test_c1050_3_and_5_local_reasons_and_prefixes(
    monkeypatch, capsys, state, err, root_exists, expected_reason, expected_prefix
):
    paths = store.Paths.from_env()
    _write_local_session(paths)
    _set_last_sync(paths, 3600)

    def fake_refresh(p, idx, u, *, deadline=None, on_failed=None):
        if state == "failed" and on_failed is not None and err is not None:
            on_failed(err)
        return state

    monkeypatch.setattr(store, "refresh_one", fake_refresh)
    monkeypatch.setattr(store, "check_pending_for_show", lambda *a, **k: "local")
    monkeypatch.setattr(store, "sessions_root_exists", lambda *a, **k: root_exists)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    if state == "failed" and expected_reason == "offline":
        monkeypatch.setattr(store, "classify", lambda e: "offline")
    elif state == "failed":
        monkeypatch.setattr(store, "classify", lambda e: "other")

    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    stderr = capsys.readouterr().err
    expected_src = "cloud" if expected_reason in ("current", "updated") else "local"
    assert _marker_lines(stderr) == [
        f"agora-read-source {AGORA_ID} source={expected_src} reason={expected_reason}"
    ]
    if expected_prefix is not None:
        assert any(line.startswith(expected_prefix) for line in stderr.splitlines())


def test_c1050_3_local_deadline_and_rate_limited(monkeypatch, capsys):
    paths = store.Paths.from_env()
    _write_local_session(paths)
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)

    def raise_dl(*a, **k):
        raise store.DeadlineExceeded("boom", op="look", budget=5.0, elapsed=6.0)

    monkeypatch.setattr(store, "refresh_one", raise_dl)
    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=local reason=deadline"]
    assert "agora-deadline" in err

    hold = SimpleNamespace(until=time.time() + 60, retry_after=60)

    def raise_rl(*a, **k):
        raise store.RateLimited(hold)

    monkeypatch.setattr(store, "refresh_one", raise_rl)
    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=local reason=rate_limited"]
    assert "agora-rate-limited" in err


def test_c1050_3_none_reasons_offline_unreadable_empty_gone_nosessions_orphans_unfinished(
    monkeypatch, capsys
):
    paths = store.Paths.from_env()
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)

    # offline -> exit 13
    def fake_offline(p, idx, u, *, deadline=None, on_failed=None):
        on_failed(store.StoreError("offline", returncode=1))
        return "failed"

    monkeypatch.setattr(store, "refresh_one", fake_offline)
    monkeypatch.setattr(store, "classify", lambda e: "offline")
    assert cli.cmd_show(_show_args(), paths) == EXIT_REMOTE_OFFLINE
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=none reason=offline"]
    assert "agora-remote-offline" in err

    # unreadable -> StoreError (exit 2)
    def fake_unreadable(p, idx, u, *, deadline=None, on_failed=None):
        on_failed(store.StoreError("bad", returncode=1))
        return "failed"

    monkeypatch.setattr(store, "refresh_one", fake_unreadable)
    monkeypatch.setattr(store, "classify", lambda e: "other")
    with pytest.raises(store.StoreError):
        cli.cmd_show(_show_args(), paths)
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=none reason=unreadable"]

    # empty -> StoreError (exit 2)
    monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "empty")
    with pytest.raises(store.StoreError):
        cli.cmd_show(_show_args(), paths)
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=none reason=empty"]

    # gone / no_sessions / orphans / unfinished -> InputError (exit 1)
    for st, root_ok, expected_reason in [
        ("gone", True, "gone"),
        ("gone", False, "no_sessions"),
        ("orphans", True, "orphans"),
        ("unfinished", True, "unfinished"),
    ]:
        monkeypatch.setattr(store, "refresh_one", lambda *a, _st=st, **k: _st)
        monkeypatch.setattr(store, "sessions_root_exists", lambda *a, _ok=root_ok, **k: _ok)
        with pytest.raises(cli.InputError):
            cli.cmd_show(_show_args(), paths)
        err = capsys.readouterr().err
        assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=none reason={expected_reason}"]


# --- C-1050-4: real cmd_show + fake_rclone for sessions/ missing, folder ID wrong, single gone, probe fail, call count ---

def _setup_fake_rclone(tmp_path: Path, monkeypatch, *, remote_root: Path, log_file: Path,
                       extra_env: dict[str, str] | None = None) -> None:
    wrapper = tmp_path / "rclone-wrap.sh"
    fake_script = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
    wrapper.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$@" >> "{log_file}"\n'
        f'exec python3 "{fake_script}" "$@"\n',
        encoding="utf-8",
    )
    os.chmod(wrapper, 0o755)
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("FAKE_REMOTE", str(remote_root))
    monkeypatch.setenv("FAKE_RCLONE_NOT_FOUND_RC", "3")
    if extra_env:
        for k, v in extra_env.items():
            monkeypatch.setenv(k, v)


def test_c1050_4_real_cmd_show_sessions_missing_vs_single_gone_vs_current(tmp_path, monkeypatch, capsys):
    paths = store.Paths.from_env()
    md5 = _write_local_session(paths)
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)

    remote_root = tmp_path / "drive"
    remote_root.mkdir()
    log_file = tmp_path / "rclone.log"
    _setup_fake_rclone(tmp_path, monkeypatch, remote_root=remote_root, log_file=log_file)

    # Discover the real fake_rclone folder ID for `agora/`
    paths.config.mkdir(parents=True, exist_ok=True)
    agora_root = remote_root / "agora"
    agora_root.mkdir()
    store.Drive(paths).folder_id()

    # 1. sessions/ does NOT exist -> no_sessions + old prefix
    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=local reason=no_sessions"]
    assert any(line.startswith("[agora] Drive 上找不到 sessions/，") for line in err.splitlines())

    # 2. sessions/ exists, single session missing -> gone
    (agora_root / "sessions").mkdir()
    log_file.write_text("", encoding="utf-8")
    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=local reason=gone"]

    # 3. Normal current path: exactly 1 rclone lsjson call (zero extra calls)
    session_dir = agora_root / "sessions" / ULID
    session_dir.mkdir(parents=True)
    (session_dir / "session.md").write_bytes((paths.mirror / ULID / "session.md").read_bytes())
    log_file.write_text("", encoding="utf-8")
    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=cloud reason=current"]
    calls = [line for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(calls) == 1

    # 4. Wrong folder ID (root folder points to an empty Drive dir) -> no_sessions + old prefix
    wrong_root = tmp_path / "wrong_drive"
    (wrong_root / "agora").mkdir(parents=True)
    monkeypatch.setenv("FAKE_REMOTE", str(wrong_root))
    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=local reason=no_sessions"]
    assert any(line.startswith("[agora] Drive 上找不到 sessions/，") for line in err.splitlines())


def test_c1050_4_probe_failure_does_not_misreport_as_gone(monkeypatch, capsys):
    paths = store.Paths.from_env()
    _write_local_session(paths)
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "gone")

    # offline probe failure
    def probe_offline(*a, **k):
        raise store.StoreError("network down", returncode=1)

    monkeypatch.setattr(store, "sessions_root_exists", probe_offline)
    monkeypatch.setattr(store, "classify", lambda e: "offline")
    assert cli.cmd_show(_show_args(), paths) == 0
    assert _marker_lines(capsys.readouterr().err) == [
        f"agora-read-source {AGORA_ID} source=local reason=offline"
    ]

    # unreadable probe failure
    monkeypatch.setattr(store, "classify", lambda e: "other")
    assert cli.cmd_show(_show_args(), paths) == 0
    assert _marker_lines(capsys.readouterr().err) == [
        f"agora-read-source {AGORA_ID} source=local reason=unreadable"
    ]

    # deadline probe failure
    def probe_deadline(*a, **k):
        raise store.DeadlineExceeded("t", op="lsjson", budget=5.0, elapsed=6.0)

    monkeypatch.setattr(store, "sessions_root_exists", probe_deadline)
    assert cli.cmd_show(_show_args(), paths) == 0
    assert _marker_lines(capsys.readouterr().err) == [
        f"agora-read-source {AGORA_ID} source=local reason=deadline"
    ]


# --- C-1050-6: --local-only and --remote do NOT emit agora-read-source ---

def test_c1050_6_local_only_and_remote_do_not_emit_marker(monkeypatch, capsys):
    paths = store.Paths.from_env()
    _write_local_session(paths)
    _set_last_sync(paths, 5)
    cli.cmd_show_local_only(_show_args(local_only=True))
    assert "agora-read-source" not in capsys.readouterr().err

    monkeypatch.setattr(cli.show_remote, "cmd_show_remote", lambda args: 0)
    cli.cmd_show_remote(_show_args(remote=True))
    assert "agora-read-source" not in capsys.readouterr().err


# --- C-1050-7: search --json omits bg_sync_error_note; search (text) and show keep it ---

def test_c1050_7_search_json_omits_bg_sync_error_note(monkeypatch, capsys):
    paths = store.Paths.from_env()
    _write_local_session(paths)
    _set_last_sync(paths, store.BACKGROUND_MAX_AGE_S + 600)
    (paths.state / "stale-attempt").write_text((paths.state / "last-sync").read_text(encoding="utf-8"), encoding="utf-8")
    sentinel = "BG_ERR_SENTINEL_1050"
    monkeypatch.setattr(store, "bg_sync_error_note", lambda p: f"（{sentinel}）")
    monkeypatch.setattr(store, "_sync_or_defer", lambda p, say=store.warn: store.Index(p))
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)

    # search --json omits bg_sync_error_note
    search_json_args = SimpleNamespace(
        ids=[], filter=[], json=True, strict=False, no_sync=False,
        limit=None, sort="date", fingerprint=False, deadline=None,
    )
    assert cli.cmd_search(search_json_args, paths) == 0
    assert sentinel not in capsys.readouterr().err

    # search (non-json) keeps bg_sync_error_note
    search_text_args = SimpleNamespace(
        ids=[], filter=[], json=False, strict=False, no_sync=False,
        limit=None, sort="date", fingerprint=False, deadline=None,
    )
    assert cli.cmd_search(search_text_args, paths) == 0
    assert sentinel in capsys.readouterr().err

    # show keeps bg_sync_error_note
    monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "current")
    assert cli.cmd_show(_show_args(), paths) == 0
    assert sentinel in capsys.readouterr().err


# --- C-1050-9: marker never leaks body or exception text ---

def test_c1050_9_marker_contains_no_body_or_error_sentinel(monkeypatch, capsys):
    paths = store.Paths.from_env()
    body_sentinel = "SECRET_BODY_SENTINEL_1050"
    err_sentinel = "SECRET_ERR_SENTINEL_1050"
    _write_local_session(paths, body=body_sentinel + "\n")
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)

    def fake_fail(p, idx, u, *, deadline=None, on_failed=None):
        on_failed(store.StoreError(err_sentinel, returncode=1))
        return "failed"

    monkeypatch.setattr(store, "refresh_one", fake_fail)
    monkeypatch.setattr(store, "classify", lambda e: "other")
    assert cli.cmd_show(_show_args(), paths) == 0
    lines = _marker_lines(capsys.readouterr().err)
    assert len(lines) == 1
    assert STRICT_RE.match(lines[0])
    assert body_sentinel not in lines[0]
    assert err_sentinel not in lines[0]


# --- C-1050-11: pending() (outbox / continue lock) still performs directed look on show ---

@pytest.mark.parametrize("kind", ["outbox", "continue"])
@pytest.mark.parametrize("drive_ok", [True, False])
def test_c1050_11_pending_due_still_looks_without_overwriting_local(monkeypatch, capsys, kind, drive_ok):
    paths = store.Paths.from_env()
    _write_local_session(paths, body="local-v1\n")
    _set_last_sync(paths, 3600)
    mirror_file = paths.mirror / ULID / "session.md"
    before_bytes = mirror_file.read_bytes()
    before_md5 = store.Index(paths).md5(ULID)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    monkeypatch.setattr(store, "local_write_pending", lambda p, u: kind == "outbox")
    monkeypatch.setattr(store, "continuing", lambda p, u: kind == "continue")

    look_calls = []

    def fake_look(drive, ulid, *a, **k):
        look_calls.append(ulid)
        if drive_ok:
            return store._Look(True, {"session.md": "deadbeef" * 4}, None)
        return store._Look(None, {}, store.StoreError("network down", returncode=1))

    monkeypatch.setattr(store, "_directed_look", fake_look)
    monkeypatch.setattr(store, "Drive", lambda *a, **k: SimpleNamespace(download=lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not download"))))
    if not drive_ok:
        monkeypatch.setattr(store, "classify", lambda e: "offline")

    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    assert look_calls == [ULID]
    err = capsys.readouterr().err
    if drive_ok:
        assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=local reason=local_write"]
    else:
        assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=local reason=offline"]
        assert any(line.startswith("[agora] 連不上 Drive，改查本機索引：") for line in err.splitlines())
    # Local mirror and index bytes unchanged
    assert mirror_file.read_bytes() == before_bytes
    assert store.Index(paths).md5(ULID) == before_md5


def test_c1050_11_throttled_with_outbox_is_throttled(monkeypatch, capsys):
    paths = store.Paths.from_env()
    _write_local_session(paths, body="local-v1\n")
    _set_last_sync(paths, 5)
    monkeypatch.setattr(store, "local_write_pending", lambda p, u: True)
    monkeypatch.setattr(store, "_directed_look", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not look")))
    rc = cli.cmd_show(_show_args(), paths)
    assert rc == 0
    assert _marker_lines(capsys.readouterr().err) == [f"agora-read-source {AGORA_ID} source=local reason=throttled"]


def test_c1050_11_has_local_false_with_pending_never_emits_local_write(monkeypatch, capsys):
    paths = store.Paths.from_env()
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    monkeypatch.setattr(store, "local_write_pending", lambda p, u: True)
    monkeypatch.setattr(store, "Drive", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(store, "_directed_look", lambda *a, **k: store._Look(True, {"session.md": "a" * 32}, None))
    with pytest.raises(cli.InputError):
        cli.cmd_show(_show_args(), paths)
    lines = _marker_lines(capsys.readouterr().err)
    assert lines == [f"agora-read-source {AGORA_ID} source=none reason=unfinished"]


def test_c1050_11_default_refresh_one_keeps_zero_drive_calls_when_pending(monkeypatch):
    paths = store.Paths.from_env()
    _write_local_session(paths, body="local-v1\n")
    idx = store.Index(paths)
    monkeypatch.setattr(store, "local_write_pending", lambda p, u: True)
    monkeypatch.setattr(store, "Drive", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not construct Drive")))
    assert store.refresh_one(paths, idx, ULID) == "local"


# --- FIX-1050-r1: items 1, 2, 3, 4, 5, 6 ---

def test_r1_item2_local_state_race_still_calls_check_pending_for_show(monkeypatch, capsys):
    """When refresh_one returns 'local' and pending clears before the second check,
    show still checks Drive and reports offline if Drive is down."""
    paths = store.Paths.from_env()
    _write_local_session(paths, body="local-v1\n")
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "local")
    monkeypatch.setattr(store, "local_write_pending", lambda p, u: False)
    monkeypatch.setattr(store, "continuing", lambda p, u: False)
    monkeypatch.setattr(store, "Drive", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(
        store, "_directed_look",
        lambda *a, **k: store._Look(None, {}, store.StoreError("network down", returncode=1)),
    )
    monkeypatch.setattr(store, "classify", lambda e: "offline")
    assert cli.cmd_show(_show_args(), paths) == 0
    err = capsys.readouterr().err
    assert _marker_lines(err) == [f"agora-read-source {AGORA_ID} source=local reason=offline"]
    assert any(line.startswith("[agora] 連不上 Drive，改查本機索引：") for line in err.splitlines())


def test_r1_item3_has_local_false_real_trash_queue_is_gone(monkeypatch, capsys):
    """Real trash-queue file + Drive answered -> none/gone (exit 1)."""
    paths = store.Paths.from_env()
    _set_last_sync(paths, 3600)
    paths.trash_queue.mkdir(parents=True, exist_ok=True)
    (paths.trash_queue / ULID).write_text("{}", encoding="utf-8")
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    monkeypatch.setattr(store, "Drive", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(store, "_directed_look", lambda *a, **k: store._Look(True, {"session.md": "a" * 32}, None))
    code = cli.main(["show", "session", AGORA_ID])
    assert code == 1
    assert _marker_lines(capsys.readouterr().err) == [f"agora-read-source {AGORA_ID} source=none reason=gone"]


def test_r1_item3_has_local_false_real_outbox_with_drive_gone_is_unfinished(monkeypatch, capsys):
    """Real outbox file + Drive returns gone (sessions/ exists) -> none/unfinished (exit 1)."""
    paths = store.Paths.from_env()
    _set_last_sync(paths, 3600)
    outbox_dir = paths.outbox / ULID
    outbox_dir.mkdir(parents=True, exist_ok=True)
    (outbox_dir / "session.md").write_text("pending", encoding="utf-8")
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    monkeypatch.setattr(store, "Drive", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(store, "_directed_look", lambda *a, **k: store._Look(False, {}, None))
    monkeypatch.setattr(store, "sessions_root_exists", lambda *a, **k: True)
    code = cli.main(["show", "session", AGORA_ID])
    assert code == 1
    assert _marker_lines(capsys.readouterr().err) == [f"agora-read-source {AGORA_ID} source=none reason=unfinished"]


def test_r1_item4_sessions_root_exists_invalid_json_raises_store_error(monkeypatch):
    paths = store.Paths.from_env()
    monkeypatch.setattr(store, "Drive", lambda *a, **k: SimpleNamespace(_run=lambda *a, **k: "not-json"))
    with pytest.raises(store.StoreError):
        store.sessions_root_exists(paths)


def test_r1_item5_raw_failure_after_source_determined_emits_marker(monkeypatch, capsys):
    paths = store.Paths.from_env()
    _write_local_session(paths, body="hello\n")
    _set_last_sync(paths, 5)  # throttled -> source=local reason=throttled
    code = cli.main(["show", "session", AGORA_ID, "--raw"])
    assert code == 1
    assert _marker_lines(capsys.readouterr().err) == [f"agora-read-source {AGORA_ID} source=local reason=throttled"]


@pytest.mark.parametrize(
    "reason,expected_exit",
    [
        ("offline", 13),
        ("unreadable", 2),
        ("empty", 2),
        ("unfinished", 1),
        ("gone", 1),
        ("no_sessions", 1),
        ("orphans", 1),
        ("deadline", 11),
        ("rate_limited", 12),
    ],
)
def test_r1_item6_cli_main_none_exit_codes_match_vectors(monkeypatch, capsys, reason, expected_exit):
    paths = store.Paths.from_env()
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    if reason == "offline":
        def _ref(p, idx, u, *, deadline=None, on_failed=None):
            on_failed(store.StoreError("offline", returncode=1))
            return "failed"
        monkeypatch.setattr(store, "refresh_one", _ref)
        monkeypatch.setattr(store, "classify", lambda e: "offline")
    elif reason == "unreadable":
        def _ref(p, idx, u, *, deadline=None, on_failed=None):
            on_failed(store.StoreError("bad", returncode=1))
            return "failed"
        monkeypatch.setattr(store, "refresh_one", _ref)
        monkeypatch.setattr(store, "classify", lambda e: "other")
    elif reason == "empty":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "empty")
    elif reason == "unfinished":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "unfinished")
    elif reason == "gone":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "gone")
        monkeypatch.setattr(store, "sessions_root_exists", lambda *a, **k: True)
    elif reason == "no_sessions":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "gone")
        monkeypatch.setattr(store, "sessions_root_exists", lambda *a, **k: False)
    elif reason == "orphans":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "orphans")
    elif reason == "deadline":
        def _dl(*a, **k):
            raise store.DeadlineExceeded("t", op="look", budget=5.0, elapsed=6.0)
        monkeypatch.setattr(store, "refresh_one", _dl)
    elif reason == "rate_limited":
        hold = SimpleNamespace(until=time.time() + 60, retry_after=60)
        def _rl(*a, **k):
            raise store.RateLimited(hold)
        monkeypatch.setattr(store, "refresh_one", _rl)

    code = cli.main(["show", "session", AGORA_ID])
    assert code == expected_exit
    assert _marker_lines(capsys.readouterr().err) == [f"agora-read-source {AGORA_ID} source=none reason={reason}"]


@pytest.mark.parametrize(
    "reason",
    [
        "throttled",
        "local_write",
        "offline",
        "unreadable",
        "empty",
        "unfinished",
        "gone",
        "no_sessions",
        "orphans",
        "deadline",
        "rate_limited",
    ],
)
def test_r1_item6_cli_main_local_exit_codes_match_vectors(monkeypatch, capsys, reason):
    paths = store.Paths.from_env()
    _write_local_session(paths, body="local-v1\n")
    _set_last_sync(paths, 5 if reason == "throttled" else 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    if reason == "local_write":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "local")
        monkeypatch.setattr(store, "check_pending_for_show", lambda *a, **k: "local")
    elif reason == "offline":
        def _ref(p, idx, u, *, deadline=None, on_failed=None):
            on_failed(store.StoreError("offline", returncode=1))
            return "failed"
        monkeypatch.setattr(store, "refresh_one", _ref)
        monkeypatch.setattr(store, "classify", lambda e: "offline")
    elif reason == "unreadable":
        def _ref(p, idx, u, *, deadline=None, on_failed=None):
            on_failed(store.StoreError("bad", returncode=1))
            return "failed"
        monkeypatch.setattr(store, "refresh_one", _ref)
        monkeypatch.setattr(store, "classify", lambda e: "other")
    elif reason == "empty":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "empty")
    elif reason == "unfinished":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "unfinished")
    elif reason == "gone":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "gone")
        monkeypatch.setattr(store, "sessions_root_exists", lambda *a, **k: True)
    elif reason == "no_sessions":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "gone")
        monkeypatch.setattr(store, "sessions_root_exists", lambda *a, **k: False)
    elif reason == "orphans":
        monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "orphans")
    elif reason == "deadline":
        def _dl(*a, **k):
            raise store.DeadlineExceeded("t", op="look", budget=5.0, elapsed=6.0)
        monkeypatch.setattr(store, "refresh_one", _dl)
    elif reason == "rate_limited":
        hold = SimpleNamespace(until=time.time() + 60, retry_after=60)
        def _rl(*a, **k):
            raise store.RateLimited(hold)
        monkeypatch.setattr(store, "refresh_one", _rl)

    code = cli.main(["show", "session", AGORA_ID])
    assert code == 0
    assert _marker_lines(capsys.readouterr().err) == [f"agora-read-source {AGORA_ID} source=local reason={reason}"]


# --- FIX-1050-r2: items 1, 2, 3 ---

@pytest.mark.parametrize("has_local,expected_src,expected_reason,expected_exit", [
    (True, "local", "local_write", 0),
    (False, "none", "unfinished", 1),
])
def test_r2_item1_local_race_drive_gone_sessions_exist(
    monkeypatch, capsys, has_local, expected_src, expected_reason, expected_exit
):
    """refresh_one returns 'local', pending immediately becomes False, Drive returns 'gone',
    sessions/ exists -> local_write (with local) or unfinished (without local)."""
    paths = store.Paths.from_env()
    if has_local:
        _write_local_session(paths, body="local-v1\n")
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    monkeypatch.setattr(store, "refresh_one", lambda *a, **k: "local")
    monkeypatch.setattr(store, "check_pending_for_show", lambda *a, **k: "gone")
    monkeypatch.setattr(store, "sessions_root_exists", lambda *a, **k: True)
    monkeypatch.setattr(store, "local_write_pending", lambda p, u: False)
    monkeypatch.setattr(store, "continuing", lambda p, u: False)
    code = cli.main(["show", "session", AGORA_ID])
    assert code == expected_exit
    assert _marker_lines(capsys.readouterr().err) == [
        f"agora-read-source {AGORA_ID} source={expected_src} reason={expected_reason}"
    ]


def test_r2_item2_fingerprint_and_body_failure_emit_marker_once(monkeypatch, capsys):
    paths = store.Paths.from_env()
    _write_local_session(paths, body="hello\n")
    _set_last_sync(paths, 5)  # throttled -> source=local reason=throttled

    # --fingerprint failure
    monkeypatch.setattr(
        fingerprint, "session_fingerprint",
        lambda *a, **k: (_ for _ in ()).throw(store.StoreError("fp boom")),
    )
    code = cli.main(["show", "session", AGORA_ID, "--fingerprint"])
    assert code == 2
    assert _marker_lines(capsys.readouterr().err) == [
        f"agora-read-source {AGORA_ID} source=local reason=throttled"
    ]

    # default body failure
    monkeypatch.setattr(
        cli, "_body_for",
        lambda *a, **k: (_ for _ in ()).throw(store.StoreError("body boom")),
    )
    code = cli.main(["show", "session", AGORA_ID])
    assert code == 2
    assert _marker_lines(capsys.readouterr().err) == [
        f"agora-read-source {AGORA_ID} source=local reason=throttled"
    ]


@pytest.mark.parametrize("kind,expected_none_exit", [
    ("offline", 13),
    ("unreadable", 2),
    ("deadline", 11),
    ("rate_limited", 12),
])
@pytest.mark.parametrize("has_local", [True, False])
def test_r2_item3_probe_sessions_root_failure_matrix(
    monkeypatch, capsys, kind, expected_none_exit, has_local
):
    """Real cmd_show -> refresh_one -> _directed_look -> sessions_root_exists call chain;
    only Drive._run is replaced so single-item lsjson returns rc=3 (gone) and the root probe fails."""
    paths = store.Paths.from_env()
    if has_local:
        _write_local_session(paths, body="local-v1\n")
    _set_last_sync(paths, 3600)
    monkeypatch.setattr(store, "offer_background_sync", lambda *a, **k: False)
    hold = SimpleNamespace(until=time.time() + 60, retry_after=60)

    def fake_run(self, *cmd, **kw):
        if cmd[:2] == ("lsjson", f"gdrive:sessions/{ULID}"):
            raise store.StoreError("directory not found", returncode=3)
        if cmd[:3] == ("lsjson", "gdrive:", "--dirs-only"):
            if kind == "offline":
                raise store.StoreError("dial tcp: lookup www.googleapis.com: no such host", returncode=1)
            if kind == "unreadable":
                raise store.StoreError("500 internal error", returncode=1)
            if kind == "deadline":
                raise store.DeadlineExceeded("timeout", op="lsjson", budget=5.0, elapsed=6.0)
            if kind == "rate_limited":
                raise store.RateLimited(hold)
        raise AssertionError(f"unexpected Drive._run call: {cmd}")

    monkeypatch.setattr(store.Drive, "_run", fake_run)
    code = cli.main(["show", "session", AGORA_ID])
    expected_src = "local" if has_local else "none"
    expected_exit = 0 if has_local else expected_none_exit
    assert code == expected_exit
    lines = _marker_lines(capsys.readouterr().err)
    assert lines == [f"agora-read-source {AGORA_ID} source={expected_src} reason={kind}"]
    assert "reason=gone" not in lines[0]
    assert "reason=no_sessions" not in lines[0]
