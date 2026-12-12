"""#683 PR 1 tests: `agora capabilities --json` (C-0) and stable content fingerprint (C-6, C-7, C-8, C-13)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import ast
import hashlib
import json
import multiprocessing
import os
import shutil
import sys
from pathlib import Path

import pytest

from agora import cli, fingerprint, store
from agora import header as h

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
SRC_FINGERPRINT = Path(__file__).resolve().parents[2] / "src" / "agora" / "fingerprint.py"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated fake Drive + inline upload + controllable clock."""
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    monkeypatch.setenv("AGORA_NOW", "1790000000")
    return remote


def _run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def _make_header(*, ulid=None, title="測試標題", description="說明", tags=None,
                 relation="import", agent="opencode", session_id="ses_1",
                 header_version=2, updated_at="2026-10-20T09:00:00Z",
                 created_at="2026-10-01T09:00:00Z"):
    ulid = ulid or h.new_ulid()
    agora: dict = {
        "header": header_version,
        "created_at": created_at,
        "updated_at": updated_at,
        "relation": relation,
        "parents": [],
    }
    if agent is not None:
        agora["source"] = {"agent": agent, "session_id": session_id, "created_at": created_at}
    return {
        "type": "Session",
        "title": title,
        "description": description,
        "tags": list(tags or []),
        "id": f"agora:{ulid}",
        "refs": [],
        "case": None,
        "agora": agora,
    }


def _stage_session(body="## user\n你好\n\n## assistant\n哈囉\n", raw=b'{"x": 1}', **kw) -> str:
    hdr = _make_header(**kw)
    paths = store.Paths.from_env()
    folder = store.stage(paths, hdr, body, raw)
    store.remember(paths, folder)
    return hdr["id"]


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _sha256(text: str) -> str:
    return f"sha256:{hashlib.sha256(text.encode('utf-8')).hexdigest()}"


# ---------------------------------------------------------------------------
# C-13: Module dependency boundary
# ---------------------------------------------------------------------------

def test_c13_fingerprint_does_not_import_cli():
    tree = ast.parse(SRC_FINGERPRINT.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            imported.append(mod)
            if mod == "agora":
                imported.extend(f"agora.{alias.name}" for alias in node.names)
    assert not any(name == "agora.cli" or name.startswith("agora.cli.") for name in imported)


# ---------------------------------------------------------------------------
# C-0: Read-only offline capabilities probe
# ---------------------------------------------------------------------------

def test_c0_capabilities_offline_no_side_effects(capsys, monkeypatch, tmp_path):
    """Dispatched before build_parser/recover_pending/notices/outbox; zero disk or network I/O."""
    paths = store.Paths.from_env()
    paths.pending.mkdir(parents=True, exist_ok=True)
    (paths.pending / "01ARZ3NDEKTSV4RRFFQ69G5FAV.json").write_text('{"agora_id": "agora:X"}', encoding="utf-8")
    (paths.outbox / "01ARZ3NDEKTSV4RRFFQ69G5FAV").mkdir(parents=True, exist_ok=True)
    (paths.outbox / "01ARZ3NDEKTSV4RRFFQ69G5FAV" / "session.md").write_text("dummy", encoding="utf-8")
    monkeypatch.setenv("AGORA_RCLONE", "/nonexistent/rclone")
    monkeypatch.setattr(cli, "build_parser", lambda: (_ for _ in ()).throw(AssertionError("must not call build_parser")))
    monkeypatch.setattr(store, "sync", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("must not call sync")))

    before_config = _snapshot_tree(paths.config)
    before_cache = _snapshot_tree(paths.cache)
    before_state = _snapshot_tree(paths.state)

    code, out, err = _run(capsys, "capabilities", "--json")

    assert code == 0
    assert err == ""
    data = json.loads(out)
    assert data["schema_version"] == 1
    caps = data["capabilities"]
    assert isinstance(caps["version"], int) and caps["version"] >= 5   # #695 PR 2 = 5; later PRs bump it
    for key, value in {
        "lease_v1": "best_effort",
        "pre_write_check": True,
        "min_ttl": 600,
        "max_ttl": 3600,
        "fingerprint_stable": True,
        "live_fork_no_spawn": True,
        "set_tags_atomic_cas": True,
    }.items():
        assert caps[key] == value, key
    cli_caps = data["cli"]
    for key, value in {
        "fork_command": True,
        "show_fingerprint_flag": True,
        "search_fingerprint_flag": True,
        "edit_expect_flags": True,
        "cas_conflict_exit_code": 6,
    }.items():
        assert cli_caps[key] == value, key
    assert _snapshot_tree(paths.config) == before_config
    assert _snapshot_tree(paths.cache) == before_cache
    assert _snapshot_tree(paths.state) == before_state


def test_c0_capabilities_requires_json_flag(capsys):
    code, out, err = _run(capsys, "capabilities")
    assert code == cli.EXIT_INPUT
    assert out == ""
    assert "--json" in err


def test_c0_capabilities_flags_match_live_behavior(env, capsys):
    """Behavior lock: true capability flags <=> corresponding CLI features actually work."""
    code, out, _ = _run(capsys, "capabilities", "--json")
    assert code == 0
    caps = json.loads(out)
    assert isinstance(caps["capabilities"]["version"], int) and caps["capabilities"]["version"] >= 5
    assert caps["capabilities"]["live_fork_no_spawn"] is True
    assert caps["cli"]["fork_command"] is True

    body = "## user\nhello\n"
    sid = _stage_session(body=body, agent="claude")

    if caps["capabilities"]["fingerprint_stable"] and caps["cli"]["show_fingerprint_flag"]:
        c_show, out_show, _ = _run(capsys, "show", "session", sid, "--fingerprint")
        assert c_show == 0
        assert out_show.strip() == _sha256(body)

    if caps["capabilities"]["fingerprint_stable"] and caps["cli"]["search_fingerprint_flag"]:
        c_search, out_search, _ = _run(capsys, "search", "session", "--json", "--fingerprint", "--no-sync")
        assert c_search == 0
        rows = json.loads(out_search)
        assert rows[0]["content_fingerprint"] == _sha256(body)

    if caps["capabilities"]["live_fork_no_spawn"] and caps["cli"]["fork_command"]:
        c_fork, out_fork, _ = _run(capsys, "fork", "session", sid, "--add-tag", "role:twin")
        assert c_fork == 0
        forked_id = out_fork.strip()
        assert forked_id.startswith("agora:") and forked_id != sid

    if caps["capabilities"]["set_tags_atomic_cas"] and caps["cli"]["edit_expect_flags"]:
        paths = store.Paths.from_env()
        current = store.Index(paths).header(sid.split(":", 1)[1])["tags"]
        c_cas, _, err_cas = _run(capsys, "edit", "session", sid, "--expect-tags", json.dumps(current),
                                 "--add-tag", "role:cas")
        assert c_cas == 0, err_cas


# ---------------------------------------------------------------------------
# C-6: Fingerprint stability & CRLF normalization behavior
# ---------------------------------------------------------------------------

def test_c6_fingerprint_stable_across_sync_pull_edit_and_mtime(env, capsys, monkeypatch):
    body = "## user\n第一句\n\n## assistant\n第二句\n"
    sid = _stage_session(body=body, agent="opencode", tags=["initial"])
    ulid = sid.split(":", 1)[1]
    expected = _sha256(body)

    # Initial show & search
    code, out, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out.strip() == expected

    # Sync + push + pull
    assert _run(capsys, "push", "session", sid)[0] == 0
    assert _run(capsys, "pull", "session", sid)[0] == 0
    code, out, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out.strip() == expected

    # Edit tags & title
    monkeypatch.setenv("AGORA_NOW", "1790000100")
    assert _run(capsys, "edit", "session", sid, "--add-tag", "role:coder")[0] == 0
    monkeypatch.setenv("AGORA_NOW", "1790000200")
    assert _run(capsys, "edit", "session", sid, "--header", "title=新標題")[0] == 0

    # Change filesystem mtime on mirror & outbox session.md
    paths = store.Paths.from_env()
    for p in (paths.mirror / ulid / "session.md", paths.outbox / ulid / "session.md"):
        if p.exists():
            os.utime(p, (1700000000, 1700000000))

    code, out, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out.strip() == expected
    code, out_s, _ = _run(capsys, "search", "session", "--json", "--fingerprint", "--no-sync")
    assert code == 0
    assert json.loads(out_s)[0]["content_fingerprint"] == expected


def test_c6_crlf_body_stable_until_first_edit_then_stable(env, capsys, monkeypatch):
    crlf_body = "## user\r\nhello\r\n\r\n## assistant\r\nworld\r\n"
    lf_body = "## user\nhello\n\n## assistant\nworld\n"
    sid = _stage_session(body=crlf_body, agent="claude")
    ulid = sid.split(":", 1)[1]
    paths = store.Paths.from_env()

    # Before edit: mtime change & sync keep exact CRLF bytes fingerprint
    os.utime(paths.mirror / ulid / "session.md", (1700000000, 1700000000))
    code, out, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out.strip() == _sha256(crlf_body)
    assert out.strip() != _sha256(lf_body)

    # First edit normalizes \r\n -> \n via _body_for (fail-closed fingerprint change)
    monkeypatch.setenv("AGORA_NOW", "1790000100")
    assert _run(capsys, "edit", "session", sid, "--add-tag", "tag1")[0] == 0
    code, out_after_first, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out_after_first.strip() == _sha256(lf_body)

    # Subsequent edit keeps the normalized fingerprint stable
    monkeypatch.setenv("AGORA_NOW", "1790000200")
    assert _run(capsys, "edit", "session", sid, "--add-tag", "tag2")[0] == 0
    code, out_after_second, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out_after_second.strip() == _sha256(lf_body)


def test_c6_fingerprint_changes_when_new_turn_persisted(env, capsys):
    body1 = "## user\n第一輪\n"
    sid = _stage_session(body=body1, agent="agy")
    ulid = sid.split(":", 1)[1]
    assert _run(capsys, "show", "session", sid, "--fingerprint")[1].strip() == _sha256(body1)

    paths = store.Paths.from_env()
    hdr, _ = fingerprint.read_session_document(paths, ulid)
    body2 = body1 + "\n## assistant\n第二輪\n"
    folder = store.stage(paths, hdr, body2, b'{"x": 2}')
    store.remember(paths, folder)

    code, out, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out.strip() == _sha256(body2)
    assert _sha256(body2) != _sha256(body1)


# ---------------------------------------------------------------------------
# C-7: Supported agents & fail-closed rejection for unknown / unsupported
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("agent,relation", [
    ("claude", "import"),
    ("opencode", "import"),
    ("agy", "import"),
    ("codex", "import"),
    (None, "merge"),
])
def test_c7_supported_agents_and_merge(env, capsys, agent, relation):
    body = f"## user\n{agent or relation}\n"
    sid = _stage_session(body=body, agent=agent, relation=relation)
    expected = _sha256(body)

    code, out, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out.strip() == expected

    code_s, out_s, _ = _run(capsys, "search", "session", "--json", "--fingerprint", "--no-sync")
    assert code_s == 0
    assert json.loads(out_s)[0]["content_fingerprint"] == expected


@pytest.mark.parametrize("bad_kw", [
    {"agent": "unknown_agent", "relation": "import"},
    {"agent": None, "relation": "fork"},   # e.g., fork of a merge without source.agent
    {"agent": "claude", "relation": "import", "header_version": 99},
    {"agent": "claude", "relation": "import", "header_version": 1},
])
def test_c7_unsupported_agent_or_header_fails_closed(env, capsys, bad_kw):
    bad_id = _stage_session(body="## user\nbad\n", **bad_kw)
    good_id = _stage_session(body="## user\ngood\n", agent="claude", session_id="ses_good")

    code, out, err = _run(capsys, "show", "session", bad_id, "--fingerprint")
    assert code == cli.EXIT_INPUT
    assert out == ""
    assert "不支援" in err

    code_s, out_s, _ = _run(capsys, "search", "session", "--json", "--fingerprint", "--no-sync")
    assert code_s == 0
    by_id = {row["id"]: row for row in json.loads(out_s)}
    assert by_id[bad_id]["content_fingerprint"] is None
    assert by_id[good_id]["content_fingerprint"] == _sha256("## user\ngood\n")


# ---------------------------------------------------------------------------
# C-8: CLI surface, outbox precedence, offline/cloud_missing, concurrency
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [
    ["edit", "session", "agora:X", "--add-tag", "t"],
    ["import", "session", "--agent", "opencode"],
    ["delete", "session", "agora:X", "--yes"],
    ["pull", "session", "agora:X"],
    ["push", "session", "agora:X"],
    ["continue", "session", "agora:X", "--agent", "opencode"],
    ["merge", "session", "agora:X", "agora:Y", "--agent", "opencode"],
])
def test_c8_fingerprint_refused_by_other_actions(env, capsys, monkeypatch, argv):
    ran = []
    monkeypatch.setitem(cli.ACTIONS, argv[0], lambda a, p: ran.append(argv[0]) or 0)
    code, out, err = _run(capsys, *argv, "--fingerprint")
    assert code == cli.EXIT_INPUT
    assert out == ""
    assert "不吃 --fingerprint" in err
    assert ran == []


def test_c8_search_fingerprint_requires_json_and_show_mutex_with_raw(env, capsys):
    sid = _stage_session(agent="claude")

    code, out, err = _run(capsys, "search", "session", "--fingerprint", "--no-sync")
    assert code == cli.EXIT_INPUT and out == "" and "--json" in err

    code2, out2, err2 = _run(capsys, "show", "session", sid, "--fingerprint", "--raw")
    assert code2 == cli.EXIT_INPUT and out2 == "" and "--raw" in err2


def test_c8_show_fingerprint_unknown_offline_cloud_missing_and_corrupt(env, capsys, monkeypatch):
    # Unknown id -> EXIT_INPUT
    code, out, _ = _run(capsys, "show", "session", "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV", "--fingerprint")
    assert code == cli.EXIT_INPUT and out == ""

    # Cloud missing + offline -> stderr warning, stdout fingerprint, exit 0
    body = "## user\noffline ok\n"
    sid = _stage_session(body=body, agent="opencode")
    ulid = sid.split(":", 1)[1]
    paths = store.Paths.from_env()
    store.kick_uploader(paths)
    assert store.outbox_count(paths) == 0
    shutil.rmtree(env / "agora" / "sessions" / ulid)
    assert ulid in store.sync(paths).missing_in_cloud()
    monkeypatch.setenv("AGORA_RCLONE", "/nonexistent/rclone")

    code, out, err = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0
    assert out.strip() == _sha256(body)
    assert "雲端" in err

    # Corrupt session.md -> EXIT_ERROR (2)
    (paths.mirror / ulid / "session.md").write_bytes(b"\xff\xfe\xfd")
    code_bad, out_bad, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code_bad == cli.EXIT_ERROR and out_bad == ""

    # Missing session.md -> EXIT_ERROR (2)
    (paths.mirror / ulid / "session.md").unlink()
    code_miss, out_miss, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code_miss == cli.EXIT_ERROR and out_miss == ""


def test_c8_outbox_preferred_over_mirror_and_no_flag_omits_key(env, capsys):
    mirror_body = "## user\nmirror version\n"
    outbox_body = "## user\noutbox version\n"
    sid = _stage_session(body=mirror_body, agent="claude")
    ulid = sid.split(":", 1)[1]
    paths = store.Paths.from_env()
    hdr, _ = fingerprint.read_session_document(paths, ulid)
    (paths.outbox / ulid / "session.md").write_bytes(h.dump_document(hdr, outbox_body).encode("utf-8"))

    # Direct read/fingerprint without sync must prefer outbox over mirror
    assert h.split_document((paths.mirror / ulid / "session.md").read_text(encoding="utf-8"))[1] == mirror_body
    _, direct_body = fingerprint.read_session_document(paths, ulid)
    assert direct_body == outbox_body
    assert fingerprint.session_fingerprint(paths, ulid) == _sha256(outbox_body)

    code, out, _ = _run(capsys, "show", "session", sid, "--fingerprint")
    assert code == 0 and out.strip() == _sha256(outbox_body)

    code_no_fp, out_no_fp, _ = _run(capsys, "search", "session", "--json", "--no-sync")
    assert code_no_fp == 0
    assert "content_fingerprint" not in json.loads(out_no_fp)[0]


def _concurrent_writer(env_vars: dict[str, str], ulid: str, hdr: dict, body_v2: str,
                       start_ev, swapped_ev, done_ev) -> None:
    os.environ.update(env_vars)
    paths = store.Paths.from_env()
    start_ev.wait(timeout=10)
    folder = store.stage(paths, hdr, body_v2, b'{"x": 2}')
    store.remember(paths, folder)
    swapped_ev.set()
    done_ev.wait(timeout=10)


def test_c8_continuing_atomic_write_concurrent_reads_never_corrupt(env):
    body_v1 = "## user\n" + ("A" * 4096) + "\n"
    body_v2 = "## user\n" + ("B" * 4096) + "\n"
    sid = _stage_session(body=body_v1, agent="claude")
    ulid = sid.split(":", 1)[1]
    paths = store.Paths.from_env()
    hdr, _ = fingerprint.read_session_document(paths, ulid)

    # Hold pending lock to simulate `continuing`
    record = {
        "agora_id": sid,
        "agent": "claude",
        "agent_session_id": "ses_1",
        "dir": str(Path.home() / "proj"),
        "before_count": 1,
        "started_at": "2026-10-18T05:01:00Z",
        "parent": {"id": sid, "raw_md5": None},
    }
    _, lock = cli._write_pending(paths, record)

    ctx = multiprocessing.get_context("spawn")
    start_ev = ctx.Event()
    swapped_ev = ctx.Event()
    done_ev = ctx.Event()
    env_vars = {k: v for k, v in os.environ.items()
                if k.startswith(("HOME", "AGORA_", "TMPDIR", "FAKE_", "PATH"))}
    proc = ctx.Process(
        target=_concurrent_writer,
        args=(env_vars, ulid, hdr, body_v2, start_ev, swapped_ev, done_ev),
    )
    try:
        proc.start()
        assert store.continuing(paths, ulid) is True
        fp1 = fingerprint.session_fingerprint(paths, ulid)
        assert fp1 == _sha256(body_v1)

        start_ev.set()
        seen = set()
        while not swapped_ev.is_set():
            seen.add(fingerprint.session_fingerprint(paths, ulid))
        seen.add(fingerprint.session_fingerprint(paths, ulid))
        done_ev.set()
        proc.join(timeout=10)
        assert proc.exitcode == 0
        assert seen <= {_sha256(body_v1), _sha256(body_v2)}
        assert _sha256(body_v2) in seen
    finally:
        lock.close()
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=2)
