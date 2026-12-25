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
    "MEMRECALL_AGORA_CMD": "/outer-shell/bin/agora",
    "MEMRECALL_CREDSCAN_CMD": "/outer-shell/bin/credscan",
    "MEMRECALL_MAX_SHOW_PER_RUN": "1",
    "MEMRECALL_STATE_DIR": "/outer-shell/memrecall/state",
    "MEMRECALL_INDEX_SCOPE": "bogus",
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
    "MEMRECALL_AGORA_CMD": "/nonexistent/agora",
}


@pytest.mark.parametrize("var", sorted(CMD_VARS))
def test_external_command_is_the_nonexistent_stand_in(var):
    assert os.environ.get(var) == CMD_VARS[var], f"{var} is not the nonexistent stand-in"
    assert os.environ.get(var) != OUTER[var]


def test_memrecall_credscan_cmd_is_cleared():
    """#956: MEMRECALL_CREDSCAN_CMD is unset in unit tests so it uses the in-repo default,
    never an outer shell override."""
    assert "MEMRECALL_CREDSCAN_CMD" not in os.environ
    assert os.environ.get("MEMRECALL_CREDSCAN_CMD") != OUTER["MEMRECALL_CREDSCAN_CMD"]


MEMRECALL_KNOBS = (
    "MEMRECALL_MAX_SHOW_PER_RUN",
    "MEMRECALL_STATE_DIR",
    "MEMRECALL_INDEX_SCOPE",
)


@pytest.mark.parametrize("var", MEMRECALL_KNOBS)
def test_memrecall_knob_is_cleared(var):
    """#961: memrecall's other environment knobs are unset in unit tests, never inherited."""
    assert var not in os.environ
    assert os.environ.get(var) != OUTER[var]


def test_claude_projects_folder_is_inside_the_test_directory(tmp_path):
    value = os.environ.get("AGORA_CLAUDE_PROJECTS")
    assert value, "AGORA_CLAUDE_PROJECTS is unset; credscan would fall back to ~/.claude/projects"
    assert value != OUTER["AGORA_CLAUDE_PROJECTS"]
    assert value == str(tmp_path / "claude-projects")


INTEGRATION_KEPT = (
    "AGORA_OPENCODE_CMD",
    "AGORA_CLAUDE_CMD",
    "AGORA_AGY_CMD",
    "AGORA_RCLONE",
    "MEMRECALL_AGORA_CMD",
    "MEMRECALL_CREDSCAN_CMD",
    "MEMRECALL_MAX_SHOW_PER_RUN",
    "MEMRECALL_STATE_DIR",
    "MEMRECALL_INDEX_SCOPE",
    "AGORA_CLAUDE_PROJECTS",
)


def test_integration_keeps_outer_commands_and_claude_projects(tmp_path):
    """#956, #961: with the `integration` marker in request.keywords, isolated_home leaves
    all external command variables and AGORA_CLAUDE_PROJECTS as the outer environment set them."""
    import types
    import conftest

    fake_request = types.SimpleNamespace(keywords={"integration"})
    inner_home = tmp_path / "int"
    inner_home.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        for var in INTEGRATION_KEPT:
            mp.setenv(var, OUTER[var])
        fn = getattr(conftest.isolated_home, "_fixture_function", None) or getattr(
            conftest.isolated_home, "__wrapped__", conftest.isolated_home
        )
        fn(inner_home, mp, fake_request)
        for var in INTEGRATION_KEPT:
            assert os.environ.get(var) == OUTER[var], f"{var} was overwritten in integration mode"
