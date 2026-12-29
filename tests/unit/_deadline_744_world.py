"""Shared fixtures for the #744 PR-B command tests: a fake Drive that "another machine" filled,
and a way to run `agora` in-process and read its exit code, stdout and stderr."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import hashlib
import json
import re
from pathlib import Path

import pytest

from agora import cli, store
from test_segment_write import _stage, data_of, env  # noqa: F401

DEADLINE_RE = re.compile(r"^agora-deadline (show|show-remote|sync|presync|presync-strict|search-strict|lease|upload|push) "
                         r"(agora:[0-9A-Z]{26} )?budget_seconds=\d+ elapsed_seconds=\d+$")
OFFLINE_RE = re.compile(r"^agora-remote-offline (agora:[0-9A-Z]{26} )?rc=-?\d+$")
MISS_RE = re.compile(r"^agora-remote-miss agora:[0-9A-Z]{26}$")
ERROR_RE = re.compile(r"^agora-remote-error agora:[0-9A-Z]{26} reason=(unfinished|md5-mismatch|unreadable|no-root)$")
STATUS_RE = re.compile(r"^agora-remote-status agora:[0-9A-Z]{26} remote_md5=[0-9a-f]{32} in_outbox=(yes|no|unknown)$")


def calls(env: Path) -> list[list[str]]:
    log = env.parent / "calls.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def tree(root: Path) -> dict:
    return ({str(p.relative_to(root)): hashlib.md5(p.read_bytes()).hexdigest()
             for p in sorted(root.rglob("*")) if p.is_file()} if root.exists() else {})


def machine_state(paths: store.Paths) -> dict:
    """Everything this machine keeps, hashed - `last-sync` aside (a sync moves it)."""
    state = {k: v for k, v in tree(paths.state).items() if k != "last-sync"}
    return {"mirror": tree(paths.mirror), "outbox": tree(paths.outbox), "state": state,
            "index": store.Index(paths).known()}


def marker_lines(err: str, prefix: str = "agora-") -> list[str]:
    return [l for l in err.splitlines()
            if l.startswith(prefix) and not (prefix == "agora-" and l.startswith("agora-read-source "))]


@pytest.fixture
def run(capsys):
    def go(*argv):
        code = cli.main(list(argv))
        out = capsys.readouterr()
        return code, out.out, out.err
    return go


@pytest.fixture
def world(env, monkeypatch, tmp_path):
    """`make(n, local=False)`: n sessions uploaded by "another machine". With `local=True` this
    machine has synced them (mirror, index) and its `last-sync` is removed, so the next command
    really asks Drive. `AGORA_UPLOAD=inline`: the upload runs in front, where a test can see it."""
    monkeypatch.setenv("AGORA_UPLOAD", "inline")

    def make(n: int = 1, *, local: bool = False) -> list[str]:
        other = tmp_path / "other"
        with monkeypatch.context() as m:
            m.setenv("AGORA_CACHE_DIR", str(other / "cache"))
            m.setenv("AGORA_STATE_DIR", str(other / "state"))
            paths = store.Paths.from_env()
            ulids = [_stage(paths, data_of(1, tag=i), title=f"s{i}")[0] for i in range(n)]
            store.upload_batch(store.Drive(paths), paths)
        if local:
            store.sync(store.Paths.from_env(), kick=False)
            (store.Paths.from_env().state / "last-sync").unlink(missing_ok=True)
        (env.parent / "calls.log").unlink(missing_ok=True)
        return sorted(ulids)
    return make


def slow(monkeypatch, match: str, seconds: float = 8, *, after: int = 0, count: int = 0) -> None:
    """The fake rclone sleeps on the calls whose arguments contain `match`."""
    monkeypatch.setenv("FAKE_RCLONE_DELAY_MATCH", match)
    monkeypatch.setenv("FAKE_RCLONE_DELAY_SECONDS", str(seconds))
    if after:
        monkeypatch.setenv("FAKE_RCLONE_DELAY_AFTER", str(after))
    if count:
        monkeypatch.setenv("FAKE_RCLONE_DELAY_COUNT", str(count))


def budget(monkeypatch, seconds: float = 1, name: str = "AGORA_REMOTE_DEADLINE_SECONDS") -> None:
    monkeypatch.setenv(name, str(seconds))
