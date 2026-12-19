"""#852: memrecall <-> agora contract, against the REAL `agora` command line.

Every other memrecall test talks to `tests/fakes/fake_agora_cli.py`; if agora changed the
`search --json` row or the `show` header, those stay green. Here `memrecall.agora_cli.AgoraCli`
runs `python -m agora.cli` as a child, in the isolated home of `isolated_home`, over a fake
Drive (`fake_rclone`, `AGORA_UPLOAD=inline`), and `CredScan` runs `python -m agora.credscan`.

Since #859 `show_session` runs `show session <id> --local-only`: it never reaches Drive, an id the
mirror lacks is exit 9 and an unreadable document exit 10, both `ShowFailed` like any non-zero exit
(C-859-4..10 of docs/design-notes/859-memrecall-show-local.md). If agora or memrecall changes on
purpose, change the assertion with it.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import json
import random
import string
import subprocess
import sys
from pathlib import Path

import pytest

from agora import store
from agora import header as h
from memrecall.agora_cli import AgoraCli, CredScan, ShowFailed, Unavailable, split_document

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
LIMIT = "googleapi: Error 429: Rate Limit Exceeded, rateLimitExceeded"
OFFLINE = "dial tcp 1.2.3.4:443: connect: network is unreachable"
UNKNOWN = "agora:01ARZ3NDEKTSV4RRFFQ69G5FAV"        # a well-formed id nobody ever made
AGORA = [sys.executable, "-m", "agora.cli"]


@pytest.fixture
def drive(tmp_path, monkeypatch):
    """A fake Drive with a known root; the child inherits the isolated environment of the test."""
    remote = tmp_path / "remote"
    (remote / "root" / "sessions").mkdir(parents=True)
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    paths = store.Paths.from_env()
    paths.config.mkdir(parents=True, exist_ok=True)
    (paths.config / "config.json").write_text(json.dumps({"folders": {"agora": "root"}}), encoding="utf-8")
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    monkeypatch.setenv("AGORA_UPLOAD", "inline")
    return paths


def _header(title, *, relation="import", parents=(), tags=(), agent="opencode",
            created_at="2026-10-01T09:00:00Z", updated_at="2026-10-20T09:00:00Z"):
    ulid = h.new_ulid()
    agora = {"header": 2, "created_at": created_at, "updated_at": updated_at,
             "relation": relation, "parents": list(parents)}
    if agent is not None:
        agora["source"] = {"agent": agent, "session_id": f"ses_{title}", "created_at": created_at}
    return {"type": "Session", "title": title, "description": f"about {title}", "tags": list(tags),
            "id": f"agora:{ulid}", "refs": [], "case": None, "agora": agora}


def _stage(paths, hdr, body="## user\nhello\n\n## assistant\nhi\n", *, rewrite=None) -> str:
    """Stage one session in the real store; `rewrite(text)` may change session.md before it is remembered."""
    folder = store.stage(paths, hdr, body, b'{"x": 1}')
    if rewrite is not None:
        doc = folder / "session.md"
        doc.write_text(rewrite(doc.read_text(encoding="utf-8")), encoding="utf-8")
    store.remember(paths, folder)
    return hdr["id"]


@pytest.fixture
def world(drive):
    """Four sessions, uploaded: a plain import, one with unquoted offset stamps, a continue, a merge."""
    paths = drive
    base = _stage(paths, _header("base", tags=["role:impl", "topic:x"]))

    def unquote(text: str) -> str:      # YAML timestamps without quotes, one of them with a +08:00 offset
        text = text.replace("created_at: '2026-10-02T09:00:00Z'", "created_at: 2026-10-02T09:00:00Z")
        return text.replace("updated_at: '2026-10-21T17:00:00+08:00'", "updated_at: 2026-10-21 17:00:00+08:00")

    other = _stage(paths, _header("offset", tags=["role:pm"], created_at="2026-10-02T09:00:00Z",
                                  updated_at="2026-10-21T17:00:00+08:00"), rewrite=unquote)
    child = _stage(paths, _header("child", relation="continue", parents=[base], tags=["role:impl"],
                                  created_at="2026-10-22T10:30:00+08:00", updated_at="2026-10-22T11:00:00Z"))
    merged = _stage(paths, _header("merged", relation="merge", parents=[base, other], agent=None,
                                   tags=["role:pm"], created_at="2026-10-23T00:00:00Z",
                                   updated_at="2026-10-23T00:00:00Z"))
    assert store.upload_batch(store.Drive(paths), paths) == []         # nothing left in the outbox
    return {"base": base, "offset": other, "child": child, "merged": merged}


def _cli() -> AgoraCli:
    return AgoraCli(AGORA, timeout=60)


def _rows(cli: AgoraCli) -> dict:
    return {r["title"]: r for r in cli.list_sessions()}


# ---------------------------------------------------------------- list_sessions

def test_list_sessions_row_shape_is_what_the_indexer_reads(world):
    """The keys memrecall's indexer reads (id, tags, parents, created_at, updated_at, in_outbox,
    content_fingerprint, agent, relation, title) are all in the real row, with their types."""
    rows = _rows(_cli())
    assert set(rows) == {"base", "offset", "child", "merged"}
    for title, row in rows.items():
        assert row["id"] == world[title]
        assert isinstance(row["tags"], list) and isinstance(row["parents"], list)
        assert isinstance(row["updated_at"], str) and isinstance(row["created_at"], str)
        assert row["in_outbox"] is False and row["missing_in_cloud"] is False
        assert row["content_fingerprint"].startswith("sha256:") and len(row["content_fingerprint"]) == len("sha256:") + 64
    assert rows["base"]["tags"] == ["role:impl", "topic:x"] and rows["base"]["agent"] == "opencode"
    assert rows["merged"]["relation"] == "merge" and rows["merged"]["agent"] is None


def test_list_sessions_parents_and_created_at(world):
    """C-1 (E1 edges) and C-21 (created_at) need `parents` and a UTC `created_at` in the listing."""
    rows = _rows(_cli())
    assert rows["base"]["parents"] == []
    assert rows["child"]["parents"] == [world["base"]]
    assert rows["merged"]["parents"] == [world["base"], world["offset"]]
    assert rows["base"]["created_at"] == "2026-10-01T09:00:00Z"
    assert rows["offset"]["created_at"] == "2026-10-02T09:00:00Z"      # written unquoted
    assert rows["child"]["created_at"] == "2026-10-22T02:30:00Z"       # +08:00 in the file, UTC in the row


def test_list_sessions_updated_at_is_passed_through_as_agora_gives_it(world):
    """Current behaviour: AgoraCli.list_sessions does not normalize rows; `updated_at` is the header's own
    text (the indexer only compares it for equality). A +08:00 stamp therefore stays a +08:00 stamp."""
    rows = _rows(_cli())
    assert rows["base"]["updated_at"] == "2026-10-20T09:00:00Z"
    assert rows["child"]["updated_at"] == "2026-10-22T11:00:00Z"
    assert rows["offset"]["updated_at"] in ("2026-10-21T17:00:00+08:00", "2026-10-21 17:00:00+08:00")


def test_list_sessions_empty_index_is_an_empty_list(drive):
    assert _cli().list_sessions() == []


def test_list_never_calls_rclone(world, tmp_path):
    """`--no-sync` is in LIST_ARGS for a reason: the listing does not touch Drive (the fake logs every call)."""
    calls = tmp_path / "calls.log"
    assert calls.exists()                       # the upload in the `world` fixture made calls
    before = calls.read_text(encoding="utf-8")
    _cli().list_sessions()
    assert calls.read_text(encoding="utf-8") == before


# ---------------------------------------------------------------- show_session

def test_show_session_header_and_body(world):
    header, body = _cli().show_session(world["base"])
    assert header["id"] == world["base"] and header["title"] == "base"
    assert header["tags"] == ["role:impl", "topic:x"]
    assert header["agora"]["relation"] == "import" and header["agora"]["parents"] == []
    assert header["agora"]["created_at"] == "2026-10-01T09:00:00Z"
    assert header["agora"]["updated_at"] == "2026-10-20T09:00:00Z"
    assert header["agora"]["source"]["agent"] == "opencode"
    assert body == "## user\nhello\n\n## assistant\nhi\n"


def test_show_session_utc_normalization_of_quoted_and_unquoted_stamps(world):
    """Quoted, unquoted and offset stamps all come out as `YYYY-MM-DDTHH:MM:SSZ` in UTC (C-24)."""
    cli = _cli()
    off = cli.show_session(world["offset"])[0]["agora"]
    assert off["created_at"] == "2026-10-02T09:00:00Z"                 # unquoted in the file
    assert off["updated_at"] == "2026-10-21T09:00:00Z"                 # 17:00+08:00 -> 09:00Z
    assert off["source"]["created_at"] == "2026-10-02T09:00:00Z"
    child = cli.show_session(world["child"])[0]["agora"]
    assert child["created_at"] == "2026-10-22T02:30:00Z"               # quoted, with an offset
    assert child["updated_at"] == "2026-10-22T11:00:00Z"


def test_show_session_parents_of_continue_and_merge(world):
    cli = _cli()
    child = cli.show_session(world["child"])[0]["agora"]
    assert child["relation"] == "continue" and child["parents"] == [world["base"]]
    merged = cli.show_session(world["merged"])[0]["agora"]
    assert merged["relation"] == "merge" and merged["parents"] == [world["base"], world["offset"]]
    assert "source" not in merged


def test_show_session_matches_the_listing(world):
    """The two doors agree about what a session is: same id, tags, parents, UTC created_at."""
    cli = _cli()
    rows = _rows(cli)
    for title, agora_id in world.items():
        header, _ = cli.show_session(agora_id)
        assert header["id"] == rows[title]["id"] and header["tags"] == rows[title]["tags"]
        assert header["agora"]["parents"] == rows[title]["parents"]
        assert header["agora"]["created_at"] == rows[title]["created_at"]


# ---------------------------------------------------------------- show_session never leaves the machine (#859)

def test_show_unknown_session_is_exit_9_local_miss(world):
    """C-859-6: `show --local-only` of an id the mirror lacks -> agora exit 9; `ShowFailed`, like any other failure."""
    with pytest.raises(ShowFailed, match="exited 9"):
        _cli().show_session(UNKNOWN)


@pytest.mark.parametrize("fail", [(LIMIT, None), (OFFLINE, "7")], ids=["rate-limited", "offline"])
def test_show_unknown_session_with_a_broken_drive_is_still_exit_9_and_no_rclone(world, tmp_path, monkeypatch, fail):
    """C-859-6/-7: a limited or unreachable Drive (was exit 12 / 13 with plain `show`) changes nothing:
    the answer is the local miss, and the fake rclone is not called at all."""
    message, rc = fail
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", message)
    if rc:
        monkeypatch.setenv("FAKE_RCLONE_FAIL_RC", rc)
    calls = tmp_path / "calls.log"
    before = calls.read_text(encoding="utf-8")
    with pytest.raises(ShowFailed, match="exited 9"):
        _cli().show_session(UNKNOWN)
    assert calls.read_text(encoding="utf-8") == before


def test_show_of_a_mirrored_session_survives_a_rate_limit(world, monkeypatch):
    """With a local copy agora answers from it (exit 0) even when Drive is limited; it never asks Drive."""
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    header, body = _cli().show_session(world["base"])
    assert header["title"] == "base" and body.startswith("## user")


def test_show_session_never_calls_rclone(world, tmp_path):
    """C-859-7: neither a mirrored session nor an unknown id touches Drive (the fake logs every call)."""
    calls = tmp_path / "calls.log"
    before = calls.read_text(encoding="utf-8")
    cli = _cli()
    cli.show_session(world["base"])
    cli.show_session(world["merged"])
    with pytest.raises(ShowFailed):
        cli.show_session(UNKNOWN)
    assert calls.read_text(encoding="utf-8") == before


def test_agora_cli_refuses_show_remote_and_plain_show(world):
    """C-859-3: `show --remote` (agora exit 14 on a miss) and plain `show` are not sent; the guard raises first."""
    with pytest.raises(ValueError):
        _cli()._run(("show", "session", UNKNOWN, "--remote"))
    with pytest.raises(ValueError):
        _cli()._run(("show", "session", world["base"]))


def test_show_local_only_unreadable_is_exit_10_show_failed(world, drive):
    """C-859-6: a mirror document that cannot be read as a session -> exit 10; `ShowFailed`, same handling as 9."""
    doc = drive.mirror / world["base"].split(":", 1)[1] / "session.md"
    doc.write_text("not a session document\n", encoding="utf-8")
    with pytest.raises(ShowFailed, match="exited 10"):
        _cli().show_session(world["base"])


def _plain_show_body(agora_id: str) -> str:
    """The body of `agora show session <id>` (no `--local-only`), cut from its output."""
    out = subprocess.run([*AGORA, "show", "session", agora_id], capture_output=True, check=True).stdout
    return split_document(out.decode("utf-8"))[1]


def test_show_session_body_line_ends_equal_plain_show(drive):
    """C-859-4(2): CRLF and a lone CR in the stored body come out as LF, equal to what plain `show` prints."""
    raw = "## user\r\nhello\rthere\r\n\r\n## assistant\nhi\r"
    paths = drive
    agora_id = _stage(paths, _header("crlf"), raw)
    assert b"\r" in (paths.mirror / agora_id.split(":", 1)[1] / "session.md").read_bytes()    # the fixture really kept CR
    _, body = _cli().show_session(agora_id)
    assert "\r" not in body
    assert body == _plain_show_body(agora_id) == "## user\nhello\nthere\n\n## assistant\nhi\n"


def test_outbox_window_listing_says_in_outbox_and_show_returns_the_mirror_version(world, drive):
    """C-859-10: a rewrite staged but not yet remembered. The listing flags `in_outbox` with the new
    content_fingerprint; `--local-only` answers from the mirror (the old body, exit 0, not a miss).
    A new session only staged is not in the listing at all."""
    cli = _cli()
    base = world["base"]
    old_fp = _rows(cli)["base"]["content_fingerprint"]
    hdr, old_body = cli.show_session(base)
    new_body = "## user\nrewritten\n"
    store.stage(drive, hdr, new_body, b'{"x": 2}', update=True)       # no remember: the crash window
    store.stage(drive, _header("brand-new"), "## user\nnew\n", b'{"x": 3}')
    rows = _rows(cli)
    assert set(rows) == {"base", "offset", "child", "merged"}          # the new session is not listed
    assert rows["base"]["in_outbox"] is True
    assert rows["base"]["content_fingerprint"] != old_fp
    assert cli.show_session(base)[1] == old_body != new_body


def test_exit_codes_that_cannot_happen_from_list(world, monkeypatch):
    """`search --no-sync` never reaches Drive, so 12/13/14 do not apply to `list_sessions`: even with every
    rclone call failing, the listing is answered from the local index."""
    monkeypatch.setenv("FAKE_RCLONE_FAIL", "--config")
    monkeypatch.setenv("FAKE_RCLONE_FAIL_MESSAGE", LIMIT)
    assert len(_cli().list_sessions()) == 4


def test_unreadable_agora_is_unavailable(tmp_path):
    with pytest.raises(Unavailable, match="cannot run agora"):
        AgoraCli([str(tmp_path / "no-such-agora")]).list_sessions()


# ---------------------------------------------------------------- credscan

def _rnd(n: int) -> str:
    return "".join(random.SystemRandom().choice(string.ascii_letters + string.digits) for _ in range(n))


def test_credscan_hit_and_clean(tmp_path):
    """The real `python -m agora.credscan`: exit 1 + `  <rule>: <n>` lines -> {rule: n}; exit 0 -> {}.
    The secret is assembled at run time so this file holds nothing a scanner would flag."""
    scan = CredScan(tmp_path / "scratch")
    secret = "gh" + "p_" + _rnd(36)
    assert scan.scan(f"hello\n{secret}\nbye\n") == {"github-token": 1}
    assert scan.scan(f"{secret} and again {'gh' + 'o_' + _rnd(36)}") == {"github-token": 2}
    assert scan.scan("nothing secret here, just words and a ULID 01ARZ3NDEKTSV4RRFFQ69G5FAV\n") == {}
    assert list((tmp_path / "scratch").iterdir()) == []          # the scratch file is always removed


def test_credscan_command_is_python_dash_m_agora_credscan(tmp_path):
    assert CredScan(tmp_path).cmd == [sys.executable, "-m", "agora.credscan"]
