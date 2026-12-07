import _guard  # noqa: F401

import ast
import os
import stat
from pathlib import Path

from aicomm import direct, exit_codes
from test_aicomm_direct import (RECIPIENT, FIXED_ID, argv_for, fixed_id, local_agent,
                                outbox, posts, records, run, world)  # noqa: F401


def test_local_exited_refuses_without_post_and_prints_id(world, outbox, monkeypatch, capsys):
    fixed_id(monkeypatch)
    local_agent(world, state="exited")
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    assert result.out == FIXED_ID + "\n"
    assert records(outbox)[0]["status"] == "refused"
    assert posts(world) == []


def test_peer_exited_refuses_without_post(world, outbox, monkeypatch, capsys):
    peer = world.add_peer(state="exited")
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    assert records(outbox)[0]["status"] == "refused"
    assert not posts(world)
    assert not [r for r in peer.requests if r["method"] == "POST"]


def test_peer_get_500_is_lookup_incomplete(world, outbox, monkeypatch, capsys):
    peer = world.add_peer()
    peer.raw[RECIPIENT] = (500, b"error")
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    record = records(outbox)[0]
    assert record["status"] == "refused"
    assert record["reason"] == "lookup-incomplete"
    assert not [r for r in peer.requests if r["method"] == "POST"]


def test_existing_outbox_permissions_are_tightened(world, outbox, monkeypatch, capsys):
    outbox.mkdir(mode=0o755)
    outbox.chmod(0o755)
    local_agent(world)
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK
    assert stat.S_IMODE(outbox.stat().st_mode) == 0o700


def test_default_outbox_is_under_isolated_home(world, monkeypatch, capsys):
    monkeypatch.delenv("AICOMM_DIRECT_OUTBOX", raising=False)
    expected = Path(os.environ["HOME"]) / ".local/state/aicomm/direct"
    local_agent(world)
    assert run(world, monkeypatch, capsys, argv_for()).code == exit_codes.EXIT_OK
    assert records(expected)[0]["status"] == "delivered"


def test_c8_direct_uses_shared_exit_codes():
    assert (exit_codes.EXIT_REFUSED, exit_codes.EXIT_UNKNOWN) == (5, 6)
    tree = ast.parse(Path(direct.__file__).read_text())
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and (n.level == 1 or n.module == "aicomm")]
    assert any(a.name == "exit_codes" for n in imports for a in n.names)
    assert any(a.name == "sidecar_api" for n in imports for a in n.names)
    assert not any(a.name == "cli" for n in imports for a in n.names)
    used = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name) and n.value.id == "exit_codes"}
    assert {"EXIT_REFUSED", "EXIT_UNKNOWN"} <= used
    mapping = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "_EXIT_OF" for t in n.targets))
    assert all(isinstance(value, ast.Attribute) for value in mapping.values)
