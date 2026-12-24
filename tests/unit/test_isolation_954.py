"""#954: an outer shell's external-command and folder knobs must not reach a unit test.

`isolated_home` points the agent commands (AGORA_{OPENCODE,CLAUDE,AGY}_CMD), the rclone that
Drive calls run (AGORA_RCLONE) and the Claude projects folder the credscan reads
(AGORA_CLAUDE_PROJECTS) at things that cannot run or read anything real. Before #954 three of
them were inherited from the outer shell, and the fourth was not set at all.

The module fixture below is parametrized over two stand-ins for the environment a unit test
can run in: an outer shell that exports the variables (a developer's shell, a sidecar agent),
and a clean environment (CI), where they are unset. It is module scoped, so pytest runs it
before the function-scoped `isolated_home`: whatever the test sees is conftest's doing.
Nothing here runs an external program; the checks only read the environment.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import os

import pytest

OUTER = {
    "AGORA_OPENCODE_CMD": "/outer-shell/bin/opencode",
    "AGORA_CLAUDE_CMD": "/outer-shell/bin/claude",
    "AGORA_AGY_CMD": "/outer-shell/bin/agy",
    "AGORA_RCLONE": "/outer-shell/bin/rclone",
    "AGORA_CLAUDE_PROJECTS": "/outer-shell/claude/projects",
}


@pytest.fixture(scope="module", autouse=True, params=["outer-shell", "clean-ci"])
def outer_environment(request):
    with pytest.MonkeyPatch.context() as mp:
        for var, value in OUTER.items():
            if request.param == "outer-shell":
                mp.setenv(var, value)
            else:
                mp.delenv(var, raising=False)
        yield request.param


# Each entry: the variable, and what conftest must leave it as. The commands must name a path
# that does not exist; the projects folder must be inside this test's temporary directory.
CMD_VARS = {
    "AGORA_OPENCODE_CMD": "/nonexistent/opencode",
    "AGORA_CLAUDE_CMD": "/nonexistent/claude",
    "AGORA_AGY_CMD": "/nonexistent/agy",
    "AGORA_RCLONE": "/nonexistent/rclone",
}


@pytest.mark.parametrize("var", sorted(CMD_VARS))
def test_external_command_is_the_nonexistent_stand_in(var):
    assert os.environ.get(var) == CMD_VARS[var], f"{var} is not the nonexistent stand-in"
    assert os.environ.get(var) != OUTER[var]


def test_claude_projects_folder_is_inside_the_test_directory(tmp_path):
    value = os.environ.get("AGORA_CLAUDE_PROJECTS")
    assert value, "AGORA_CLAUDE_PROJECTS is unset; credscan would fall back to ~/.claude/projects"
    assert value != OUTER["AGORA_CLAUDE_PROJECTS"]
    assert value == str(tmp_path / "claude-projects")
