"""#835 M-2: `search --strict --json` lists the remote once (C-5～C-7).

The strict round's own recursive listing is the one this search reads its leases from:
a second `lsjson gdrive:sessions -R` used to follow it. The lease's `checked_at` is when
that listing was taken, not when the row was printed. The non-strict path and `--strict`
without `--json` keep the listing arguments they had.

Nothing here reaches Drive: the fake rclone over a temporary folder, as in test_search_strict.py.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: refuse to run outside an isolated pytest)

import json
from pathlib import Path
import sys

import pytest

from agora import cli, lease, store
from agora import header as h

FAKE_RCLONE = Path(__file__).resolve().parent.parent / "fakes" / "fake_rclone.py"
LISTING = ["lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash", "--files-only"]
LISTING_WITH_IDS = ["lsjson", "gdrive:sessions", "-R", "--fast-list", "--hash"]   # the strict --json one


@pytest.fixture
def remote(tmp_path, monkeypatch):
    remote = tmp_path / "remote"
    remote.mkdir()
    wrapper = tmp_path / "rclone"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE_RCLONE} \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("FAKE_REMOTE", str(remote))
    monkeypatch.setenv("AGORA_RCLONE", str(wrapper))
    return remote


def _on_drive(title):
    """One session in the local index and uploaded to the fake Drive."""
    ulid = h.new_ulid()
    hdr = {"type": "Session", "title": title, "description": "d", "tags": ["role:r"],
           "id": f"agora:{ulid}", "refs": [], "case": None,
           "agora": {"header": 2, "created_at": "2026-10-01T09:00:00Z",
                     "updated_at": "2026-10-20T09:00:00Z", "relation": "import", "parents": [],
                     "source": {"agent": "opencode", "session_id": f"ses_{ulid}",
                                "created_at": "2026-10-01T09:00:00Z"}}}
    paths = store.Paths.from_env()
    folder = store.stage(paths, hdr, "## user\nhello\n", b'{"x": 1}')
    store.remember(paths, folder)
    store.upload_batch(store.Drive(paths), paths)
    return hdr["id"]


def _listings(remote) -> list[list[str]]:
    """The recursive-listing commands this run made, from `lsjson` on (global flags cut off)."""
    log = remote.parent / "calls.log"
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [r[r.index("lsjson"):] for r in rows if "lsjson" in r and "-R" in r and "gdrive:sessions" in r]


def _run(capsys, *argv):
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out.strip(), out.err


def test_C5_strict_json_lists_the_remote_once(remote, capsys):
    _on_drive("一")
    _on_drive("二")

    code, out, err = _run(capsys, "search", "session", "--strict", "--json")

    assert code == 0, err
    assert len(json.loads(out)) == 2
    assert _listings(remote) == [LISTING_WITH_IDS], "one recursive listing, shared by the sync and the leases"


def test_C6_checked_at_is_when_the_listing_was_taken_not_when_the_row_was_printed(remote, capsys, monkeypatch):
    clock = {"t": 1000.0}
    monkeypatch.setattr(store, "now", lambda: clock["t"])
    real_listing = store.Drive.list_sessions_with_ids

    def listing_at_1000_then_time_passes(self):
        clock["t"] = 1000.0
        out = real_listing(self)
        clock["t"] = 2000.0               # the rest of the round, and the printing, come later
        return out

    monkeypatch.setattr(store.Drive, "list_sessions_with_ids", listing_at_1000_then_time_passes)
    _on_drive("時間")

    code, out, err = _run(capsys, "search", "session", "--strict", "--json")

    assert code == 0, err
    row = json.loads(out)[0]
    assert row["lock_authority"] == "strict"
    assert row["checked_at"] == lease.timestamp(1000.0)
    assert row["checked_at"] != lease.timestamp(2000.0)


def test_C7_the_non_strict_and_the_no_json_strict_listings_keep_their_arguments(remote, capsys, monkeypatch):
    _on_drive("非嚴格")
    monkeypatch.setenv("AGORA_SYNC", "inline")
    _run(capsys, "search", "session")
    assert _listings(remote) and all(c == LISTING for c in _listings(remote))

    mark = len(_listings(remote))
    code, out, err = _run(capsys, "search", "session", "--strict")
    assert code == 0, err
    assert _listings(remote)[mark:] == [LISTING], "--strict without --json: one listing, as before"
