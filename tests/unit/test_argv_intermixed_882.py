"""#882: a flag written before the ids must parse the same on Python 3.12 as on 3.13.

`ids` is `nargs="*"`, which 3.12's argparse closes with zero ids as soon as the flag
comes first (`push session --not-exist-upload ID` -> "unrecognized arguments: ID").
Every action shares the one parser, so the same shape is checked for each of them,
through `cli.main` with the action's handler swapped for one that records `args`.
"""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401

import pytest

from agora import cli

A = "01KAAAAAAAAAAAAAAAAAAAAAAA"
B = "01KBBBBBBBBBBBBBBBBBBBBBBB"

# action -> (flag groups - a group is one flag with its value -, attribute check)
FLAGS = {
    "pull": ([["--not-exist-delete"]], lambda a: a.not_exist_delete is True),
    "push": ([["--not-exist-upload"]], lambda a: a.not_exist_upload is True),
    "delete": ([["--yes"], ["--force"]], lambda a: a.yes is True and a.force is True),
    "show": ([["--raw"], ["--no-sync"]], lambda a: a.raw is True and a.no_sync is True),
    "edit": ([["--add-tag", "x"], ["--header", "title=t"]],
             lambda a: a.add_tag == ["x"] and a.header == ["title=t"]),
    "continue": ([["--agent", "claude"], ["--fork"]], lambda a: a.agent == "claude" and a.fork is True),
    "fork": ([["--agent", "claude"]], lambda a: a.agent == "claude"),
    "merge": ([["--agent", "claude"]], lambda a: a.agent == "claude"),
}


@pytest.fixture
def seen(monkeypatch):
    got = []

    def make(name):
        def handler(args, paths):
            got.append(args)
            return 0
        return handler

    for name in cli.ACTIONS:
        monkeypatch.setitem(cli.ACTIONS, name, make(name))
    return got


def _layouts(groups, ids):
    flags = [t for g in groups for t in g]
    return {
        "before": [*flags, *ids],
        "after": [*ids, *flags],
        "mixed": [*groups[0], ids[0], *[t for g in groups[1:] for t in g], *ids[1:]],
    }


@pytest.mark.parametrize("action", sorted(FLAGS))
@pytest.mark.parametrize("layout", ["before", "after", "mixed"])
@pytest.mark.parametrize("ids", [[A], [A, B]], ids=["one", "two"])
def test_flags_and_ids_in_any_order(seen, action, layout, ids):
    groups, check = FLAGS[action]
    argv = [action, "session", *_layouts(groups, ids)[layout]]
    assert cli.main(argv) == 0
    (args,) = seen
    assert args.action == action and args.type == "session"
    assert args.ids == ids
    assert check(args)


def test_import_flag_before_ids(seen):
    assert cli.main(["import", "session", "--external-session-id", "ses_1", A]) == 0
    assert seen[0].ids == [A]
    assert seen[0].external_session_id == ["ses_1"]


def test_local_only_before_id(monkeypatch):
    got = []
    monkeypatch.setattr(cli, "cmd_show_local_only", lambda args: got.append(args) or 0)
    assert cli.main(["show", "session", "--local-only", A]) == 0
    assert got[0].ids == [A] and got[0].local_only is True


def test_remote_before_id(monkeypatch):
    got = []
    monkeypatch.setattr(cli.show_remote, "cmd_show_remote", lambda args: got.append(args) or 0)
    assert cli.main(["show", "session", "--remote", A]) == 0
    assert got[0].ids == [A] and got[0].remote is True


def test_search_without_ids_unchanged(seen):
    assert cli.main(["search", "session", "--no-sync", "--json"]) == 0
    assert seen[0].ids == [] and seen[0].json is True


def test_unknown_flag_still_exit_2(seen, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["push", "session", "--no-such-flag", A])
    assert e.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err
    assert not seen


def test_bad_action_still_exit_2(seen, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["frobnicate", "session", A])
    assert e.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert not seen
