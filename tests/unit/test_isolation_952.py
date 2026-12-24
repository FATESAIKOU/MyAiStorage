"""#952: an outer shell's knobs must not reach a unit test.

`isolated_home` clears the timing and tuning knobs before the test body runs, so a
shell that exports them (as `AGORA_SYNC_THROTTLE_SECONDS=600 uv run pytest` does) sees the
defaults. The list is written out here, not imported from conftest, so this check fails
if conftest stops clearing any of them.

The module fixture below stands in for that outer shell. It is module scoped, so pytest
runs it before the function-scoped `isolated_home`: whatever makes a name vanish is
conftest's clearing, not the environment CI happens to have.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import os

import pytest

from agora import store

KNOBS = (
    "AGORA_SYNC_THROTTLE_SECONDS", "AGORA_STALE_SYNC_MINUTES",
    "AGORA_BACKOFF_BASE_SECONDS", "AGORA_BACKOFF_MAX_SECONDS",
    "AGORA_RCLONE_RETRIES", "AGORA_RCLONE_LOW_LEVEL_RETRIES", "AGORA_RCLONE_CALL_TIMEOUT_SECONDS",
    "AGORA_LOOK_TIMEOUT_SECONDS", "AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS",
    "AGORA_MISSING_LOOKS", "AGORA_MISSING_LOOK_SECONDS", "AGORA_REMOTE_DEADLINE_SECONDS",
    "AGORA_RAW_CHUNK", "AGORA_RAW_ORPHAN_GRACE",
    "AGORA_WRITEBACK_SYNC_DEADLINE_SECONDS", "AGORA_PUSH_DEADLINE_SECONDS",
    "AGORA_EDIT_LOCK_TIMEOUT", "AGORA_LEASE_SETTLE",
    "AGORA_ORPHAN_GRACE", "AGORA_UPLOAD_YIELD_SECONDS",
    "AGORA_ROUND_TIMEOUT", "AGORA_SUMMARIZE_TIMEOUT", "AGORA_OPENCODE_TIMEOUT",
    "AGORA_FOLDER_NAME", "AGORA_NOW", "AGORA_OPENCODE_MODEL",
)


@pytest.fixture(scope="module", autouse=True)
def outer_shell_exports_every_knob():
    with pytest.MonkeyPatch.context() as mp:
        for var in KNOBS:
            mp.setenv(var, "600")
        yield


@pytest.mark.parametrize("var", KNOBS)
def test_outer_knob_is_cleared_by_isolated_home(var):
    assert var not in os.environ


def test_default_throttle_holds_when_the_outer_shell_sets_it():
    assert store.sync_throttle_seconds() == store.SYNC_THROTTLE_S == 300
