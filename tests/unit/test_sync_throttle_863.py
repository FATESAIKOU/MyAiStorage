"""#863: `AGORA_SYNC_THROTTLE_SECONDS` sets how old last-sync must be for `sync_due`."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import pytest

from agora import store

NOW = 1000000


def _due(age: int) -> bool:
    paths = store.Paths.from_env()
    paths.state.mkdir(parents=True, exist_ok=True)
    (paths.state / "last-sync").write_text(str(NOW - age))
    return store.sync_due(paths)


@pytest.fixture(autouse=True)
def _pin(monkeypatch):
    monkeypatch.setenv("AGORA_NOW", str(NOW))
    monkeypatch.delenv("AGORA_SYNC_THROTTLE_SECONDS", raising=False)


def test_default_boundary_is_300(capsys):
    assert _due(299) is False
    assert _due(300) is True
    assert capsys.readouterr().err == ""


def test_env_600_takes_effect(monkeypatch, capsys):
    monkeypatch.setenv("AGORA_SYNC_THROTTLE_SECONDS", "600")
    assert _due(300) is False
    assert _due(599) is False
    assert _due(600) is True
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("bad", ["0", "-5", "abc"])
def test_bad_value_falls_back_to_300_with_a_line(monkeypatch, capsys, bad):
    monkeypatch.setenv("AGORA_SYNC_THROTTLE_SECONDS", bad)
    assert _due(299) is False
    assert _due(300) is True
    err = capsys.readouterr().err
    assert f"[agora] AGORA_SYNC_THROTTLE_SECONDS={bad!r} 不是正整數，改用預設 300" in err


def test_empty_value_is_unset_silently(monkeypatch, capsys):
    monkeypatch.setenv("AGORA_SYNC_THROTTLE_SECONDS", "")
    assert _due(299) is False
    assert _due(300) is True
    assert capsys.readouterr().err == ""
