import _guard  # noqa: F401  (T8: these helpers need isolation)

"""#706: a typo is「找不到」in fork／edit／continue too, the same line `show` prints.

MLP tells not-found by exit 1, an empty stdout and the whole line
``[agora] 找不到 <agora id>`` in stderr. Before this, the three write-side commands
took a never-indexed id for a session another machine deleted and said so, which
pointed the caller at `push --not-exist-upload` for an id that never existed. A
session that *is* here and was deleted elsewhere keeps that wording: only the
never-existed case moves.
"""

import pytest

from agora import cli
from test_cli import _import, _lost_in_the_cloud, env, run  # noqa: F401

NEVER_EXISTED = "agora:01K6NOSUCH0000000000000000"


@pytest.fixture
def one_on_drive(env, capsys):
    """A Drive that already has `sessions/`: the state where the old wording showed.

    With an empty Drive, "no sessions/ to list" is F2 (unknown, not a deletion) and
    even the old code fell through to `_header_for` - so a typo has to be tried
    against a Drive that is in use, as MLP's is.
    """
    _, a, _ = _import(capsys)
    return a


def _lines(err: str) -> list[str]:
    return [line for line in err.strip().splitlines() if line]


def _not_found(agora_id: str) -> str:
    return f"[agora] 找不到 {agora_id}"


def test_fork_of_an_id_that_never_existed_says_not_found(one_on_drive, env, capsys):
    code, out, err = run(capsys, "fork", "session", NEVER_EXISTED)
    assert code == cli.EXIT_INPUT
    assert out == ""
    assert _not_found(NEVER_EXISTED) in _lines(err)
    assert "雲端沒有" not in err, "an id we never had was not deleted by another machine"


def test_edit_of_an_id_that_never_existed_says_not_found(one_on_drive, env, capsys):
    code, out, err = run(capsys, "edit", "session", NEVER_EXISTED, "--header", "title=改了")
    assert code == cli.EXIT_INPUT
    assert out == ""
    assert _not_found(NEVER_EXISTED) in _lines(err)
    assert "雲端沒有" not in err


def test_continue_of_an_id_that_never_existed_says_not_found(one_on_drive, env, capsys):
    code, out, err = run(capsys, "continue", "session", NEVER_EXISTED, "--agent", "opencode")
    assert code == cli.EXIT_INPUT
    assert out == ""
    assert _not_found(NEVER_EXISTED) in _lines(err)
    assert "雲端沒有" not in err
    assert not env.launched, "no agent half starts for an id that is not there"


def test_the_line_is_verbatim_the_one_show_gives(one_on_drive, env, capsys):
    """The caller compares the whole line: fork／edit／continue must not reword it."""
    code, out, err = run(capsys, "show", "session", NEVER_EXISTED)
    assert code == cli.EXIT_INPUT and out == ""
    show_lines = [line for line in _lines(err) if line.startswith("[agora]")]
    assert show_lines == [_not_found(NEVER_EXISTED)]

    for argv in (("fork", "session", NEVER_EXISTED),
                 ("edit", "session", NEVER_EXISTED, "--header", "title=改了"),
                 ("continue", "session", NEVER_EXISTED, "--agent", "opencode")):
        code, out, err = run(capsys, *argv)
        assert code == cli.EXIT_INPUT and out == "", argv
        assert [line for line in _lines(err) if line.startswith("[agora]")] == show_lines, argv


def test_a_bare_ulid_gets_the_agora_prefix_like_show(one_on_drive, env, capsys):
    """`show` normalises a bare ULID; the three commands must print the same id."""
    bare = NEVER_EXISTED.split(":", 1)[1]
    code, out, err = run(capsys, "fork", "session", bare)
    assert code == cli.EXIT_INPUT and out == ""
    assert _not_found(NEVER_EXISTED) in _lines(err)


def test_fork_of_a_session_the_cloud_lost_keeps_its_wording(env, capsys):
    """The unchanged case: it is here, another machine deleted it (F14)."""
    a, _ = _lost_in_the_cloud(capsys)
    code, out, err = run(capsys, "fork", "session", a)
    assert code == cli.EXIT_INPUT and out == ""
    assert "雲端沒有（別台機器刪掉了）" in err and "--not-exist-upload" in err
    assert "找不到" not in err


def test_edit_of_a_session_the_cloud_lost_keeps_its_wording(env, capsys):
    a, _ = _lost_in_the_cloud(capsys)
    code, out, err = run(capsys, "edit", "session", a, "--header", "title=改了")
    assert code == cli.EXIT_INPUT and out == ""
    assert "雲端沒有（別台機器刪掉了）" in err and "--not-exist-upload" in err
    assert "找不到" not in err


def test_continue_of_a_session_the_cloud_lost_keeps_its_wording(env, capsys):
    a, _ = _lost_in_the_cloud(capsys)
    code, out, err = run(capsys, "continue", "session", a, "--agent", "opencode")
    assert code == cli.EXIT_INPUT and out == ""
    assert "雲端沒有（別台機器刪掉了）" in err and "--not-exist-upload" in err
    assert "找不到" not in err
    assert not env.launched
