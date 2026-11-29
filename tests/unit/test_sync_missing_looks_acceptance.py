"""#600 acceptance: a library with 1,200 sessions Drive no longer has syncs in bounded rounds.

The Drive is the fake rclone (tests/fakes/fake_rclone.py), so it needs nothing from the machine.
It runs the whole command (`agora search session --strict --limit 1 --json`) the way the person
who reported #600 did, and counts the directed looks from the fake's call log.

Run: uv run pytest -q tests/unit/test_sync_missing_looks_acceptance.py
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import json

import pytest

from agora import cli, store
from test_segment_write import _header, _stage, data_of, env  # noqa: F401

GHOSTS = 1200


def _looks(env) -> int:
    """Directed looks the fake has seen: a `lsjson` of one `sessions/<ulid>`, not the recursive listing."""
    log = env.parent / "calls.log"
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return sum(1 for a in rows if "lsjson" in a and "-R" not in a and any(x.startswith("gdrive:sessions/") for x in a))


@pytest.fixture
def library(env, monkeypatch):
    monkeypatch.setenv("AGORA_MISSING_LOOK_SECONDS", "3600")      # the count limit is what is measured, not this machine's speed
    paths = store.Paths.from_env()
    _stage(paths, data_of(1, tag=5))
    store.upload_batch(store.Drive(paths), paths)            # `sessions/` exists on the fake Drive
    index = store.Index(paths)
    ghosts = [f"01GXX{i:021d}" for i in range(GHOSTS)]
    for u in ghosts:                                          # the machine has them, Drive does not
        hdr = _header(f"ghost {u}", ulid=u)
        hdr["agora"]["source"]["session_id"] = f"ses_{u}"
        index.put(u, "0" * 32, hdr, "## user\nx\n")
    return paths, ghosts


def test_c20_each_command_asks_at_most_30_and_the_rounds_end_with_exactly_the_missing_ones(library, env, capsys):
    paths, ghosts = library
    rounds = 0
    while True:
        before = _looks(env)
        capsys.readouterr()
        assert cli.main(["search", "session", "--strict", "--limit", "1", "--json"]) == 0
        out = capsys.readouterr().out
        asked = _looks(env) - before
        json.loads(out)                                       # C-14: stdout is still one JSON document
        assert asked <= 30
        rounds += 1
        if asked == 0:
            break
        assert rounds <= GHOSTS // 30 + 3, "it does not converge"
    assert rounds >= GHOSTS // 30, "1,200 sessions cannot be settled in fewer rounds than the limit allows"
    assert store.Index(paths).missing_in_cloud() == ghosts


def test_c14_the_deferral_line_goes_to_stderr_and_stdout_stays_json(library, env, capsys):
    paths, ghosts = library
    capsys.readouterr()
    assert cli.main(["search", "session", "--strict", "--limit", "1", "--json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) is not None
    assert "存在檢查：這次問了 30 筆，確認不在 30 筆，還有 1170 筆留到下一輪" in captured.err
    assert "存在檢查：這次問了" not in captured.out
