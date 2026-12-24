"""#952: an outer AGORA_SYNC_THROTTLE_SECONDS must not reach a unit test.

`isolated_home` clears the throttle and stale-sync knobs before the test body runs, so a
shell that exports them (as `AGORA_SYNC_THROTTLE_SECONDS=600 uv run pytest` does) sees the
defaults. This file deliberately has no fixture of its own that clears them: the check has
to rely on conftest alone.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import os

import pytest

from agora import store


@pytest.mark.parametrize("var", [
    "AGORA_SYNC_THROTTLE_SECONDS", "AGORA_STALE_SYNC_MINUTES",
    "AGORA_BACKOFF_BASE_SECONDS", "AGORA_BACKOFF_MAX_SECONDS",
    "AGORA_RCLONE_RETRIES", "AGORA_RCLONE_LOW_LEVEL_RETRIES", "AGORA_RCLONE_CALL_TIMEOUT_SECONDS",
    "AGORA_LOOK_TIMEOUT_SECONDS", "AGORA_CONFIRM_LOOK_TIMEOUT_SECONDS",
    "AGORA_MISSING_LOOKS", "AGORA_MISSING_LOOK_SECONDS", "AGORA_REMOTE_DEADLINE_SECONDS",
    "AGORA_RAW_CHUNK",
])
def test_outer_knob_is_cleared_by_isolated_home(var):
    assert var not in os.environ


def test_default_throttle_holds_when_the_outer_shell_sets_it():
    assert store.sync_throttle_seconds() == store.SYNC_THROTTLE_S == 300
