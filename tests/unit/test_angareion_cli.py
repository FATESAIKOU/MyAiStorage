"""Unit tests for the angareion CLI: five commands, exit codes, stdout/stderr (D1/v5)."""

from __future__ import annotations

import sys as _s, pathlib as _p; _s.path.insert(0, str(_p.Path(__file__).resolve().parent.parent)); import _guard  # noqa: E402,F401  (T8: these helpers need isolation)

import io
import json
import os
import sys

import pytest

# These pre-window contracts exercise the documented from-start mode.


@pytest.fixture(autouse=True)
def _from_start(monkeypatch):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "0")


from _angareion_fakes import (
    FakeGit,
    FakeRegistryClient,
    backends_json,
    channels_json,
    entity,
)
from angareion.backend import BackendError, ChannelNotFoundError, Cursor, Target
from angareion.fake_backend import FakeBackend
from angareion.channel_config import BACKENDS_PATH, CHANNELS_PATH, ChannelStore
from angareion.cli import build_parser, main
from angareion.config import Config, save_config
from angareion.github import HttpResponse
from angareion.log_cache import log_cache_path
from angareion.messages import Message
from angareion.registry import Action, parse_comment
from angareion.state import CursorStore, FileETagCache, wait_state_file_path

TOKEN = "gh" + "p_FAKE_CLI_TOKEN_ABC123"
IDENTITY = "mylinuxpool-impl-w1-1"
PM = "mypmo-pm-m1"
# The fake backend's pinned clock (#281): earlier than every `created_at` the
# tests seed, so a message delivered without one is still inside the #224 floor.
BACKEND_NOW = "2026-10-10T09:00:00Z"
GENERAL = entity(channel="general", issue=10)
OTHER = entity(channel="other", backend="github-main", repo="owner/repo", issue=7)
CHANNEL_WARNING = (
    "Warning: --channel reads every message in the channel, including messages addressed to other agents; "
    "omit --channel to get only messages addressed to you.\n"
)


class FakeClock:
    def __init__(self, now: float = 0.0):
        self.now = now
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class ApplyingRegistry(FakeRegistryClient):
    """A registry whose comments land in the config copy, like the workflow would."""

    def __init__(self, git: FakeGit, **kwargs):
        super().__init__(**kwargs)
        self.git = git

    def post_comment(self, body: str) -> None:
        super().post_comment(body)
        parsed = parse_comment(body)
        if isinstance(parsed, Action):
            current = json.loads(self.git.files.get(f"origin/main:{CHANNELS_PATH}", '{"channels": {}}'))
            current.setdefault("channels", {})[parsed.channel] = {
                "backend": parsed.backend,
                "issue": parsed.issue,
            }
            self.git.set_file(CHANNELS_PATH, json.dumps(current, indent=2, sort_keys=True) + "\n")


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    """Isolated config/state/token, a fake config copy and a FakeBackend with two channels."""
    config_file = tmp_path / "config.json"
    state_dir = tmp_path / "state"
    clone = tmp_path / "clone"
    clone.mkdir()
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n", encoding="utf-8")
    token_file.chmod(0o600)

    config = Config(
        identity=IDENTITY,
        config_dir=clone,
        registry_repo="owner/MyAiStorage",
        registry_issue=77,
        token_file=token_file,
        state_dir=state_dir,
        config_file=config_file,
    )
    save_config(config, config_file)

    monkeypatch.setenv("ANGAREION_CONFIG", str(config_file))
    monkeypatch.setenv("ANGAREION_STATE_DIR", str(state_dir))
    monkeypatch.setenv("ANGAREION_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("ANGAREION_IDENTITY", IDENTITY)  # #759: reading needs an explicit identity

    git = FakeGit(
        {
            f"origin/main:{CHANNELS_PATH}": channels_json(
                {"general": ("github-main", 10), "other": ("github-main", 7)}
            ),
            f"origin/main:{BACKENDS_PATH}": backends_json({"github-main": ("github", "owner/repo")}),
        },
        fetch_head_mtime=1000.0,
    )
    clock = FakeClock()
    warnings: list[str] = []
    store = ChannelStore(
        clone,
        git=git,
        interval=0,
        warn=warnings.append,
        now=lambda: 1000.0,
        clock=lambda: clock.now,
        sleeper=clock.sleep,
        fetch_head_mtime=lambda: git.fetch_head_mtime,
    )
    # #281: pin the backend clock (like #224 done in test_angareion_mentions.py's
    # `_backend`), so `deliver`'s created_at and a new identity's first "to me"
    # read's floor come from the same fixed backend time: the #224 comparison is
    # inclusive, and the wall clock crossing a second boundary cannot eat a
    # broadcast delivered just before the first read. The value is earlier than
    # the times the tests seed below.
    backend = FakeBackend(store, clock=lambda: BACKEND_NOW)
    backend.add_entity("general", number=10)
    backend.add_entity("other", number=7, repo="owner/repo")
    registry = ApplyingRegistry(git)
    return {
        "config": config,
        "git": git,
        "store": store,
        "backend": backend,
        "registry": registry,
        "clock": clock,
        "warnings": warnings,
        "tmp_path": tmp_path,
        "state_dir": state_dir,
        "token_file": token_file,
        "clone": clone,
    }


def run(env, argv, **kwargs):
    return main(
        argv,
        backend=env["backend"],
        store=env["store"],
        registry=env["registry"],
        sleeper=env["clock"].sleep,
        clock=lambda: env["clock"].now,
        **kwargs,
    )


def _seed_message(
    env,
    *,
    channel: str = "general",
    entity_number: int = 10,
    msg_id: str = "01AAAA00000000000000000000",
    at: str = "2026-10-10T12:00:00+00:00",
    content: str = "Task for worker",
    to: str | None = IDENTITY,
    comment_id: int | None = None,
    created_at: str | None = None,
) -> Message:
    target = entity(channel=channel, issue=entity_number)
    message = Message(from_=PM, to=to, channel=channel, content=content, id=msg_id, at=at)
    env["backend"].deliver(target, message, comment_id=comment_id, created_at=created_at)
    return message


def test_help_exits_zero(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["--help"])
    assert excinfo.value.code == 0
    captured = capsys.readouterr()
    for command in ("channel", "send", "wait", "read"):
        assert command in captured.out

    for action in ("create", "delete"):
        with pytest.raises(SystemExit):
            parser.parse_args(["channel", action, "--help"])


def test_read_help_explains_a_new_identitys_first_read(capsys):
    """#224: the help says how a new identity reaches the older broadcasts."""
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["read", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "last 72 hours" in out
    assert "ANGAREION_FIRST_READ_WINDOW_HOURS" in out
    assert "log --since" in out


def test_send_help_says_mention_is_open(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["send", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--mention" in out
    assert "upgraded first" not in out
    assert "Every reader understands mentions" in out


def test_help_carries_the_private_info_reminder(capsys):
    """#52: the help's reminder paragraph says private info goes to MyBrain, not the message.

    The send help only repeats the short line; the middle assertion is unique to
    the full paragraph, so deleting the paragraph from the parser fails here.
    """
    parser = build_parser()
    with pytest.raises(SystemExit) as excinfo:
        parser.parse_args(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "不要在訊息裡放私人資訊" in out
    assert "AI 之間的對話無法完全避免被看見" in out
    assert "不要把內容貼進訊息" in out
    assert "MyBrain" in out


def test_no_subcommand_is_usage_error(capsys):
    assert main([]) == 1
    captured = capsys.readouterr()
    assert "usage:" in captured.err
    assert captured.out == ""


def test_channel_without_action_is_usage_error(capsys):
    assert main(["channel"]) == 1
    err = capsys.readouterr().err
    assert "channel" in err and "delete" in err


def test_bad_option_value_is_usage_error(cli_env, capsys):
    ret = run(cli_env, ["send", "--channel", "general", "--to", PM, "--urgency", "not-a-number", "--body", "x"])
    assert ret == 1
    assert capsys.readouterr().err != ""


def test_send_prints_only_the_message_id(cli_env, capsys):
    ret = run(cli_env, ["send", "--channel", "general", "--to", PM, "--urgency", "7", "--body", "Work request"])
    assert ret == 0
    captured = capsys.readouterr()
    message_id = captured.out.strip()
    assert len(message_id) == 26
    assert captured.err == ""

    messages = cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages
    assert len(messages) == 1
    assert messages[0].id == message_id
    assert messages[0].content == "Work request"
    assert messages[0].urgency == 7
    assert messages[0].from_ == IDENTITY
    assert messages[0].to == PM


def test_send_without_to_is_a_broadcast(cli_env, capsys):
    assert run(cli_env, ["send", "--channel", "general", "--body", "all hands"]) == 0
    capsys.readouterr()
    message = cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages[0]
    assert message.to is None


def test_send_without_body_is_usage_error(cli_env, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    ret = run(cli_env, ["send", "--channel", "general", "--to", PM])
    assert ret == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--body" in captured.err
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages == []


def test_send_body_dash_reads_stdin(cli_env, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("body from stdin"))
    assert run(cli_env, ["send", "--channel", "general", "--to", PM, "--body", "-"]) == 0
    capsys.readouterr()
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages[0].content == "body from stdin"


def test_send_urgency_out_of_range_sends_nothing(cli_env, capsys):
    ret = run(cli_env, ["send", "--channel", "general", "--to", PM, "--urgency", "12", "--body", "no"])
    assert ret == 1
    assert "urgency" in capsys.readouterr().err
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages == []


def test_send_refuses_a_message_that_cannot_be_read_back_and_sends_nothing(cli_env, capsys, monkeypatch):
    from angareion import messages

    monkeypatch.setattr(messages, "parse_message", lambda text, *, strict=False: None if not strict else (_ for _ in ()).throw(
        messages.MessageValidationError("cannot read")))
    ret = run(cli_env, ["send", "--channel", "general", "--to", PM, "--body", "no"])
    assert ret == 1
    assert "Refusing to send" in capsys.readouterr().err
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages == []


def test_send_group_address_rejected(cli_env, capsys):
    ret = run(cli_env, ["send", "--channel", "general", "--to", "group=全員", "--body", "hi"])
    assert ret == 1
    assert "AI name" in capsys.readouterr().err
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages == []


def test_send_at_address_rejected_as_a_phase_3_feature(cli_env, capsys):
    """`@…` is a group address: it exits 1 and says when it arrives."""
    ret = run(cli_env, ["send", "--channel", "general", "--to", "@all", "--body", "hi"])
    assert ret == 1
    err = capsys.readouterr().err
    assert "group address" in err and "phase 3" in err
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages == []


@pytest.mark.parametrize("to", ["mypmo-pm", "MyPMO-pm-m1", "mylinuxpool-impl-pm"])
def test_send_to_an_old_or_wrong_name_is_refused(cli_env, capsys, to):
    """#97: the send path is strict - old names are read, never sent."""
    ret = run(cli_env, ["send", "--channel", "general", "--to", to, "--body", "hi"])
    assert ret == 1
    assert capsys.readouterr().err
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages == []


@pytest.mark.parametrize("to", ["mypmo-pm-m1\n", "mypmo-pm-m1\t", "mypmo-pm-m1\r", "mypmo-pm-m1\n "])
def test_send_to_a_name_with_a_trailing_newline_is_refused(cli_env, capsys, to):
    """R3: `--to` forgives half-width spaces only; a pasted newline is refused."""
    ret = run(cli_env, ["send", "--channel", "general", "--to", to, "--body", "hi"])
    assert ret == 1
    err = capsys.readouterr().err
    assert "--to" in err and "step 1" in err
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages == []


def test_send_to_a_name_wrapped_in_spaces_is_still_sent(cli_env, capsys):
    """The one thing `parse_address` forgives: a shell quoting slip."""
    assert run(cli_env, ["send", "--channel", "general", "--to", " mypmo-pm-m1 ", "--body", "hi"]) == 0
    capsys.readouterr()
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages[0].to == "mypmo-pm-m1"


@pytest.mark.parametrize("value", [" mypmo-pm-m1", "mypmo-pm-m1 ", "\tmypmo-pm-m1", "mypmo-pm-m1\n", "  "])
def test_a_padded_environment_identity_is_a_configuration_error(cli_env, capsys, monkeypatch, value):
    """R4: the environment value is taken as it stands - padding is a typo."""
    monkeypatch.setenv("ANGAREION_IDENTITY", value)
    ret = run(cli_env, ["read", "--json"])
    assert ret == 2
    err = capsys.readouterr().err
    assert "ANGAREION_IDENTITY" in err


def test_send_non_ascii_channel_rejected(cli_env, capsys):
    ret = run(cli_env, ["send", "--channel", "小明", "--body", "hi"])
    assert ret == 1
    assert "channel" in capsys.readouterr().err


def test_send_unknown_channel_exits_1(cli_env, capsys):
    ret = run(cli_env, ["send", "--channel", "nowhere", "--to", PM, "--body", "hi"])
    assert ret == 1
    assert "does not exist" in capsys.readouterr().err


def test_send_with_attachments(cli_env, capsys):
    sample_file = cli_env["tmp_path"] / "sample.txt"
    sample_file.write_text("file content 123", encoding="utf-8")

    ret = run(
        cli_env,
        ["send", "--channel", "general", "--to", PM, "--attach", f"data={sample_file}",
         "--ref", "spec=https://example.com/spec", "--body", "attached text"],
    )
    assert ret == 0
    messages = cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages
    assert messages[0].attachments == [
        {"name": "data", "inline": "file content 123"},
        {"name": "spec", "ref": "https://example.com/spec"},
    ]


def test_read_prints_messages_and_advances_the_cursor(cli_env, capsys):
    _seed_message(cli_env, msg_id="01AAAA00000000000000000000", comment_id=1, created_at="2026-10-10T12:00:05Z")

    assert run(cli_env, ["read", "--channel", "general"]) == 0
    captured = capsys.readouterr()
    assert "01AAAA00000000000000000000" in captured.out
    assert "Task for worker" in captured.out
    assert "<mypmo-pm-m1>" in captured.out  # the sender is the agent name
    assert "channel: general" in captured.out
    assert "(received 2026-10-10T12:00:05Z)" in captured.out
    assert captured.err == CHANNEL_WARNING

    cursor_file = cli_env["state_dir"] / "cursor-mylinuxpool-impl-w1-1.json"
    stored = json.loads(cursor_file.read_text(encoding="utf-8"))
    # C-15: the per-page cursor is added; a single-page channel's page equals the main cursor (C-10)
    assert stored == {
        "channel:general": {
            "position": "1",
            "at": "2026-10-10T12:00:05Z",
            "seen": ["1"],
            "pages": {"10": {"position": "1", "at": "2026-10-10T12:00:05Z", "seen": ["1"]}},
        }
    }

    assert run(cli_env, ["read", "--channel", "general"]) == 0
    assert capsys.readouterr().out == ""


def test_read_json_output(cli_env, capsys):
    _seed_message(cli_env, msg_id="01AAAA00000000000000000000", comment_id=1, created_at="2026-10-10T12:00:05Z")

    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data) == 1
    assert data[0]["id"] == "01AAAA00000000000000000000"
    assert data[0]["content"] == "Task for worker"
    assert data[0]["from"] == PM
    assert data[0]["to"] == IDENTITY
    assert data[0]["received_at"] == "2026-10-10T12:00:05Z"


def test_read_to_me_includes_broadcasts_and_excludes_others(cli_env, capsys):
    """The scope rule: "to me" is my name, a broadcast, or a mention of me.

    The earlier messages are read first so the cursor exists: #224 takes a plain
    broadcast of a new identity's first read only from the backend's own time,
    and that rule is pinned in its own tests.
    """
    _seed_message(cli_env, channel="general", entity_number=10, msg_id="01AAAA00000000000000000000", to=IDENTITY, comment_id=1, created_at="2026-10-10T12:00:01Z")
    assert run(cli_env, ["read", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01AAAA00000000000000000000"]

    _seed_message(cli_env, channel="other", entity_number=7, msg_id="01BBBB00000000000000000000", to=None, comment_id=2, created_at="2026-10-10T12:00:02Z")
    _seed_message(cli_env, channel="general", entity_number=10, msg_id="01CCCC00000000000000000000", to="someone-pm-m1", comment_id=3, created_at="2026-10-10T12:00:03Z")

    assert run(cli_env, ["read", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [m["id"] for m in data] == ["01BBBB00000000000000000000"]


def test_wait_without_channel_sees_a_broadcast(cli_env, capsys):
    """A broadcast counts as "to me": wait without --channel must wake up on it."""
    _seed_message(cli_env, channel="other", entity_number=7, msg_id="01BBBB00000000000000000000", to=None)
    assert run(cli_env, ["wait", "--timeout", "0"]) == 0
    assert capsys.readouterr().out == ""


def test_read_json_marks_a_broadcast_with_a_null_to(cli_env, capsys):
    _seed_message(cli_env, msg_id="01AAAA00000000000000000000", to=None)
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["to"] is None


def test_send_without_to_over_the_github_backend_is_a_broadcast(cli_env, capsys):
    transport = MiniGitHub()
    assert main(["send", "--channel", "general", "--body", "all hands"], store=cli_env["store"], transport=transport) == 0
    capsys.readouterr()
    from angareion.messages import parse_message

    posted = transport.comments[-1]["body"]
    parsed = parse_message(posted, strict=True)
    assert parsed is not None
    assert parsed.to is None


def test_read_with_since_does_not_touch_the_cursor(cli_env, capsys):
    _seed_message(cli_env, comment_id=1, created_at="2026-10-10T12:00:00Z")
    _seed_message(cli_env, msg_id="01BBBB00000000000000000000", comment_id=2, created_at="2026-10-10T12:00:01Z")

    assert run(cli_env, ["read", "--channel", "general", "--since", "2026-10-10T12:00:01Z", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [m["id"] for m in data] == ["01BBBB00000000000000000000"]
    assert not (cli_env["state_dir"] / "cursor-mylinuxpool-impl-w1-1.json").exists()


def test_read_since_must_be_rfc3339(cli_env, capsys):
    ret = run(cli_env, ["read", "--channel", "general", "--since", "yesterday"])
    assert ret == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "RFC 3339" in captured.err


def test_read_unknown_channel_exits_1(cli_env, capsys):
    assert run(cli_env, ["read", "--channel", "nowhere"]) == 1
    assert "does not exist" in capsys.readouterr().err


def test_read_keeps_the_cursor_when_stdout_breaks(cli_env, capsys, monkeypatch):
    """`angareion read | head`: stdout closing early must not consume the messages (L2)."""
    _seed_message(cli_env)
    cursor_file = cli_env["state_dir"] / "cursor-mylinuxpool-impl-w1-1.json"
    real_stdout = sys.stdout

    class BrokenStdout:
        def write(self, text):
            raise BrokenPipeError()

        def flush(self):
            raise BrokenPipeError()

        def isatty(self):
            return False

        def fileno(self):
            raise OSError("no fileno under pytest capture")

    monkeypatch.setattr(sys, "stdout", BrokenStdout())
    assert run(cli_env, ["read", "--channel", "general"]) == 1
    assert "cursor was not advanced" in capsys.readouterr().err
    assert not cursor_file.exists()

    monkeypatch.setattr(sys, "stdout", real_stdout)
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01AAAA00000000000000000000"]


def test_wait_timeout_zero_without_new_messages_exits_3(cli_env, capsys):
    assert run(cli_env, ["wait", "--channel", "general", "--timeout", "0"]) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Timed out" in captured.err


def test_wait_timeout_zero_with_new_message_exits_0(cli_env, capsys):
    _seed_message(cli_env)
    assert run(cli_env, ["wait", "--channel", "general", "--timeout", "0"]) == 0
    assert capsys.readouterr().out == ""


def test_wait_blocks_until_a_message_arrives(cli_env, capsys):
    clock = cli_env["clock"]

    def sleeper(seconds: float) -> None:
        clock.sleep(seconds)
        if len(clock.sleeps) == 1:
            _seed_message(cli_env)

    env = dict(cli_env)
    ret = main(
        ["wait", "--channel", "general", "--timeout", "600"],
        backend=env["backend"],
        store=env["store"],
        registry=env["registry"],
        sleeper=sleeper,
        clock=lambda: clock.now,
    )
    assert ret == 0
    assert clock.sleeps == [15.0]
    assert not (cli_env["state_dir"] / "cursor-mylinuxpool-impl-w1-1.json").exists()


def test_wait_negative_timeout_is_usage_error(cli_env, capsys):
    assert run(cli_env, ["wait", "--channel", "general", "--timeout", "-1"]) == 1
    assert "--timeout" in capsys.readouterr().err


def test_wait_with_channel_prints_a_warning_and_keeps_stdout_and_exit(cli_env, capsys):
    """#96: --channel receives other agents' messages; the warning is stderr only."""
    assert run(cli_env, ["wait", "--channel", "general", "--timeout", "0"]) == 3
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith(CHANNEL_WARNING)
    assert "addressed to other agents" in captured.err
    assert "Timed out" in captured.err  # the normal timeout message is unchanged

    assert run(cli_env, ["wait", "--timeout", "0"]) == 3
    assert "Warning: --channel" not in capsys.readouterr().err


def test_read_with_channel_prints_a_warning_and_keeps_stdout_and_exit(cli_env, capsys):
    _seed_message(cli_env)
    assert run(cli_env, ["read", "--json"]) == 0
    captured = capsys.readouterr()
    assert "Warning:" not in captured.err
    assert [m["id"] for m in json.loads(captured.out)] == ["01AAAA00000000000000000000"]

    _seed_message(cli_env, msg_id="01BBBB00000000000000000000", comment_id=2, created_at="2026-10-10T12:00:01Z")
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    captured = capsys.readouterr()
    assert CHANNEL_WARNING in captured.err
    assert {m["id"] for m in json.loads(captured.out)} == {
        "01AAAA00000000000000000000",
        "01BBBB00000000000000000000",
    }


def test_wait_and_read_with_an_unknown_channel_do_not_print_the_warning(cli_env, capsys):
    """REVIEW-96 L2: the warning is about acting on a channel; a missing channel only errors."""
    assert run(cli_env, ["wait", "--channel", "nowhere", "--timeout", "0"]) == 1
    err = capsys.readouterr().err
    assert "does not exist" in err
    assert "Warning: --channel" not in err

    assert run(cli_env, ["read", "--channel", "nowhere"]) == 1
    err = capsys.readouterr().err
    assert "does not exist" in err
    assert "Warning: --channel" not in err


def test_wait_survives_an_unwritable_state_dir(cli_env, capsys):
    """The ETag state is an optimisation: a failed write warns once and wait still exits 3, not 2."""
    if getattr(os, "geteuid", lambda: -1)() == 0:
        pytest.skip("root can write into a read-only directory")
    state_dir = cli_env["state_dir"]
    state_dir.mkdir(parents=True, exist_ok=True)

    class CleanGitHub:
        def request(self, method, url, headers=None, body=None, timeout=None):
            return HttpResponse(200, {"etag": 'W/"clean"'}, b"[]")

    os.chmod(state_dir, 0o500)
    try:
        ret = main(
            ["wait", "--timeout", "0"],
            store=cli_env["store"],
            registry=cli_env["registry"],
            transport=CleanGitHub(),
        )
    finally:
        os.chmod(state_dir, 0o700)
    captured = capsys.readouterr()
    assert ret == 3
    assert "Warning: could not write the wait state file" in captured.err
    assert "Messages are not affected" in captured.err


def test_wait_polling_does_not_fetch(cli_env, capsys):
    """The pull happens once at the start; the polling loop must not fetch."""
    clock = cli_env["clock"]

    def sleeper(seconds: float) -> None:
        clock.sleep(seconds)
        if len(clock.sleeps) == 2:
            _seed_message(cli_env)

    fetches_before = cli_env["git"].fetch_calls
    ret = main(
        ["wait", "--channel", "general", "--timeout", "600"],
        backend=cli_env["backend"],
        store=cli_env["store"],
        registry=cli_env["registry"],
        sleeper=sleeper,
        clock=lambda: clock.now,
    )
    assert ret == 0
    assert cli_env["git"].fetch_calls == fetches_before


def test_missing_config_exits_2(cli_env, capsys, monkeypatch):
    monkeypatch.setenv("ANGAREION_CONFIG", str(cli_env["tmp_path"] / "nope.json"))
    ret = run(cli_env, ["send", "--channel", "general", "--body", "x"])
    assert ret == 2
    assert "not found" in capsys.readouterr().err


def test_missing_config_copy_exits_2(cli_env, capsys):
    import shutil

    shutil.rmtree(cli_env["clone"])
    ret = run(cli_env, ["send", "--channel", "general", "--body", "x"])
    assert ret == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert str(cli_env["clone"]) in captured.err


def test_broken_channels_json_exits_2(cli_env, capsys):
    cli_env["git"].set_file(CHANNELS_PATH, "{not json")
    ret = run(cli_env, ["send", "--channel", "general", "--body", "x"])
    assert ret == 2
    assert "not valid JSON" in capsys.readouterr().err


def test_token_permissions_too_open_exits_2_and_never_leaks(cli_env, capsys):
    cli_env["token_file"].chmod(0o644)
    ret = main(["send", "--channel", "general", "--body", "x"], store=cli_env["store"])
    assert ret == 2
    captured = capsys.readouterr()
    assert "owner-only" in captured.err
    assert TOKEN not in captured.err
    assert TOKEN not in captured.out


def test_backend_error_masks_the_token(cli_env, capsys):
    cli_env["backend"].next_error = BackendError(f"Secondary rate limit for {TOKEN}")
    ret = run(cli_env, ["wait", "--channel", "general", "--timeout", "0"])
    assert ret == 2
    captured = capsys.readouterr()
    assert TOKEN not in captured.err
    assert "***" in captured.err
    assert captured.out == ""


def test_unexpected_value_error_from_a_backend_is_exit_2(cli_env, capsys):
    cli_env["backend"].next_error = ValueError("boom from a backend")
    assert run(cli_env, ["read", "--channel", "general"]) == 2
    assert "boom from a backend" in capsys.readouterr().err


# -- channel create: the three steps (design section 6) ----------------------


def test_channel_create_opens_registers_and_lands(cli_env, capsys):
    ret = run(cli_env, ["channel", "create", "fresh"])
    assert ret == 0
    captured = capsys.readouterr()
    assert captured.out == "fresh\n"  # stdout only carries the channel name

    # Step 1: the backend entity exists with the channel name as its title.
    assert cli_env["backend"].entity_title(11) == "fresh"
    assert cli_env["backend"].entity_state(11) == "open"

    # Step 2: a register comment on the registry issue.
    assert len(cli_env["registry"].posted) == 1
    body = cli_env["registry"].posted[0]
    assert json.loads(body) == {
        "schema": 1,
        "action": "register",
        "channel": "fresh",
        "backend": "github-main",
        "issue": 11,
    }

    # Step 3: the mapping landed in the local copy (the fake registry applied it).
    assert "fresh" in cli_env["store"].channels()


def test_channel_create_waits_for_the_mapping_to_land(cli_env, capsys):
    """The registry does not apply immediately: create polls until it shows up."""
    registry = cli_env["registry"]
    applied: list[str] = []

    def record_only(body: str) -> None:
        registry.posted.append(body)  # the comment is posted, but the rebuild has not run
        applied.append(body)

    registry.post_comment = record_only  # type: ignore[assignment]

    # Nothing lands during the poll; the create gives up after 2 minutes and
    # still succeeds (with a notice).
    ret = run(cli_env, ["channel", "create", "fresh"])
    assert ret == 0
    captured = capsys.readouterr()
    assert captured.out == "fresh\n"
    assert "has not shown up" in captured.err
    assert cli_env["clock"].now == 120.0  # bounded by the 2-minute landing wait

    # The rebuild lands later; the next command sees the channel.
    ApplyingRegistry.post_comment(registry, applied[0])
    assert run(cli_env, ["send", "--channel", "fresh", "--body", "hi"]) == 0
    capsys.readouterr()


def test_channel_create_existing_name_exits_1(cli_env, capsys):
    ret = run(cli_env, ["channel", "create", "general"])
    assert ret == 1
    assert "already exists" in capsys.readouterr().err
    assert cli_env["registry"].posted == []


def test_channel_create_open_failure_exits_2_and_registers_nothing(cli_env, capsys):
    cli_env["backend"].next_create_error = BackendError("network down")
    ret = run(cli_env, ["channel", "create", "fresh"])
    assert ret == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "network down" not in captured.err  # the interface does not repeat backend detail
    assert cli_env["registry"].posted == []


def test_channel_create_verify_failure_exits_2_and_registers_nothing(cli_env, capsys):
    """Review H2: the entity must exist with exactly the channel name as title."""
    original = cli_env["backend"].create_channel

    def create_with_wrong_title(name, backend):
        number = original(name, backend)
        cli_env["backend"].set_entity_title(number, "something-else")
        return number

    cli_env["backend"].create_channel = create_with_wrong_title  # type: ignore[assignment]
    ret = run(cli_env, ["channel", "create", "fresh"])
    assert ret == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not be verified" in captured.err or "verified" in captured.err
    assert cli_env["registry"].posted == []


def test_channel_create_registration_retries_then_succeeds(cli_env, capsys):
    cli_env["registry"].fail_posts_times = 1
    assert run(cli_env, ["channel", "create", "fresh"]) == 0
    capsys.readouterr()
    assert cli_env["clock"].sleeps == [1.0]  # one short retry gap


def test_channel_create_registration_failure_exits_2(cli_env, capsys):
    cli_env["registry"].fail_posts_times = 3
    ret = run(cli_env, ["channel", "create", "fresh"])
    assert ret == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "was not created" in captured.err
    # The entity from step 1 may remain (an orphan); the interface does not mention it.
    assert cli_env["registry"].posted == []
    assert cli_env["clock"].sleeps == [1.0, 1.0]  # 3 attempts, 2 gaps


def test_channel_create_needs_backend_when_several_are_configured(cli_env, capsys):
    cli_env["git"].set_file(
        BACKENDS_PATH,
        backends_json({"github-main": ("github", "owner/repo"), "github-2": ("github", "owner/repo2")}),
    )
    ret = run(cli_env, ["channel", "create", "fresh"])
    assert ret == 1
    assert "--backend" in capsys.readouterr().err
    assert cli_env["registry"].posted == []

    assert run(cli_env, ["channel", "create", "fresh", "--backend", "github-2"]) == 0
    capsys.readouterr()
    assert json.loads(cli_env["registry"].posted[0])["backend"] == "github-2"


def test_channel_create_unknown_backend_exits_1(cli_env, capsys):
    ret = run(cli_env, ["channel", "create", "fresh", "--backend", "nosuch"])
    assert ret == 1
    assert "not configured" in capsys.readouterr().err
    assert cli_env["registry"].posted == []


def test_channel_create_unknown_backend_type_exits_2(cli_env, capsys):
    cli_env["git"].set_file(BACKENDS_PATH, backends_json({"other": ("matrix", "")}))
    ret = run(cli_env, ["channel", "create", "fresh", "--backend", "other"])
    assert ret == 2
    assert "unsupported backend type" in capsys.readouterr().err


# -- channel delete (design section 7) --------------------------------------


def test_channel_delete_closes_and_unregisters(cli_env, capsys):
    ret = run(cli_env, ["channel", "delete", "general"])
    assert ret == 0
    captured = capsys.readouterr()
    assert captured.out == "general\n"
    assert cli_env["backend"].entity_state(10) == "closed"
    assert json.loads(cli_env["registry"].posted[0]) == {
        "schema": 1,
        "action": "unregister",
        "channel": "general",
        "backend": "github-main",
        "issue": 10,
    }


def test_channel_delete_unknown_channel_exits_1(cli_env, capsys):
    ret = run(cli_env, ["channel", "delete", "nowhere"])
    assert ret == 1
    assert "does not exist" in capsys.readouterr().err
    assert cli_env["registry"].posted == []


def test_channel_delete_close_failure_exits_2_without_unregistering(cli_env, capsys):
    cli_env["backend"].next_close_error = BackendError("closing failed")
    ret = run(cli_env, ["channel", "delete", "general"])
    assert ret == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "closing failed" not in captured.err  # no backend detail in the interface
    assert cli_env["registry"].posted == []
    assert cli_env["backend"].entity_state(10) == "open"


def test_channel_delete_404_is_already_closed(cli_env, capsys):
    """The entity was deleted in the backend: closing it is a no-op, and the comment still goes out."""
    cli_env["git"].set_file(CHANNELS_PATH, channels_json({"general": ("github-main", 999)}))
    ret = run(cli_env, ["channel", "delete", "general"])
    assert ret == 0
    assert capsys.readouterr().out == "general\n"
    assert json.loads(cli_env["registry"].posted[0])["action"] == "unregister"


def test_channel_delete_unregister_retries_then_succeeds(cli_env, capsys):
    cli_env["registry"].fail_posts_times = 1
    assert run(cli_env, ["channel", "delete", "general"]) == 0
    capsys.readouterr()
    assert cli_env["clock"].sleeps == [1.0]  # one short retry gap, like create
    assert cli_env["backend"].entity_state(10) == "closed"


def test_channel_delete_unregister_failure_exits_2(cli_env, capsys):
    cli_env["registry"].fail_posts_times = 3  # all 3 attempts fail
    ret = run(cli_env, ["channel", "delete", "general"])
    assert ret == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "could not be posted" in captured.err
    assert cli_env["backend"].entity_state(10) == "closed"  # closed, mapping still there
    assert cli_env["clock"].sleeps == [1.0, 1.0]  # 3 attempts, 2 gaps


def test_channel_delete_is_safe_to_rerun_after_a_failed_unregister(cli_env, capsys):
    """Re-running closes an already-closed entity again (idempotent) and retries the comment."""
    cli_env["registry"].fail_posts_times = 3
    assert run(cli_env, ["channel", "delete", "general"]) == 2
    assert cli_env["backend"].entity_state(10) == "closed"

    assert run(cli_env, ["channel", "delete", "general"]) == 0
    assert capsys.readouterr().out == "general\n"
    assert json.loads(cli_env["registry"].posted[-1]) == {
        "schema": 1,
        "action": "unregister",
        "channel": "general",
        "backend": "github-main",
        "issue": 10,
    }


def test_channel_delete_over_the_github_backend_treats_404_as_closed(cli_env, capsys):
    transport = MiniGitHub()  # this backend never saw entity 10: PATCH will 404
    ret = main(
        ["channel", "delete", "general"],
        store=cli_env["store"],
        registry=cli_env["registry"],
        transport=transport,
    )
    assert ret == 0
    assert capsys.readouterr().out == "general\n"
    assert json.loads(cli_env["registry"].posted[-1])["action"] == "unregister"


# -- the pull policy at the CLI level ----------------------------------------


def test_send_pulls_once_when_the_local_copy_is_behind(cli_env, capsys):
    """A teammate just created X: a lookup miss fetches once and then finds it."""
    cli_env["git"].fetch_head_mtime = 0.0  # the copy is stale, so the miss may fetch
    cli_env["git"].on_fetch = lambda: cli_env["git"].set_file(
        CHANNELS_PATH, channels_json({"general": ("github-main", 10), "fresh": ("github-main", 11)})
    )
    cli_env["backend"].add_entity("fresh", number=11)
    ret = run(cli_env, ["send", "--channel", "fresh", "--to", PM, "--body", "hi"])
    assert ret == 0
    capsys.readouterr()
    assert cli_env["git"].fetch_calls >= 1


def test_fetch_failure_warns_and_the_command_continues(cli_env, capsys):
    from angareion.channel_config import GitError

    cli_env["store"].interval = 900  # periodic pull enabled
    cli_env["git"].raise_on_fetch = GitError("git fetch timed out after 20s")
    cli_env["git"].fetch_head_mtime = None
    assert run(cli_env, ["send", "--channel", "general", "--body", "hi"]) == 0
    captured = capsys.readouterr()
    assert len(captured.out.strip()) == 26
    assert any("could not refresh" in warning for warning in cli_env["warnings"])


# -- the GitHub backend end to end (fake transport, no network) --------------


class MiniGitHub:
    """A tiny stateful GitHub Issues + comments API for one repo; no network."""

    def __init__(self):
        self.issues: dict[int, dict] = {}
        self.comments: list[dict] = []
        self._next_issue = 1
        self._next_comment = 1
        self.requested_repos: list[str] = []

    def request(self, method, url, headers=None, body=None, timeout=None):
        import urllib.parse

        parsed = urllib.parse.urlparse(url)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)
        rest = path.split("/repos/", 1)[1] if "/repos/" in path else ""
        self.requested_repos.append("/".join(rest.split("/")[:2]))

        if method == "POST" and path.endswith("/issues"):
            payload = json.loads(body.decode("utf-8"))
            number = self._next_issue
            self._next_issue += 1
            issue = {"number": number, "title": payload["title"], "body": payload.get("body", ""), "state": "open"}
            self.issues[number] = issue
            return HttpResponse(201, {}, json.dumps(issue).encode("utf-8"))

        if method == "GET" and "/issues/" in path and path.endswith("/comments"):
            number = int(path.split("/issues/")[1].split("/")[0])
            comments = [c for c in self.comments if c["_issue_number"] == number]
            since = params.get("since")
            if since:
                comments = [c for c in comments if c["updated_at"] >= since[0]]
            return HttpResponse(200, {}, json.dumps(comments).encode("utf-8"))

        if method == "POST" and path.endswith("/comments"):
            number = int(path.split("/issues/")[1].split("/")[0])
            payload = json.loads(body.decode("utf-8"))
            created_at = f"2026-10-10T12:00:{self._next_comment:02d}Z"
            comment = {
                "id": self._next_comment,
                "body": payload["body"],
                "created_at": created_at,
                "updated_at": created_at,
                "html_url": f"https://github.com/owner/repo/issues/{number}#issuecomment-{self._next_comment}",
                "_issue_number": number,
            }
            self._next_comment += 1
            self.comments.append(comment)
            return HttpResponse(201, {}, json.dumps(comment).encode("utf-8"))

        if method == "GET" and path.endswith(tuple(f"/issues/{n}" for n in self.issues)):
            number = int(path.rsplit("/", 1)[1])
            return HttpResponse(200, {}, json.dumps(self.issues[number]).encode("utf-8"))

        if method == "PATCH" and path.endswith(tuple(f"/issues/{n}" for n in self.issues)):
            number = int(path.rsplit("/", 1)[1])
            self.issues[number]["state"] = "closed"
            return HttpResponse(200, {}, json.dumps(self.issues[number]).encode("utf-8"))

        return HttpResponse(404, {}, b'{"message": "Not Found"}')


def test_five_commands_over_the_github_backend_without_network(cli_env, capsys):
    transport = MiniGitHub()

    # create: opens the entity in the repo, verifies it, posts the register comment.
    assert main(["channel", "create", "fresh"], store=cli_env["store"], registry=cli_env["registry"], transport=transport) == 0
    assert capsys.readouterr().out == "fresh\n"
    assert transport.issues[1]["title"] == "fresh"
    assert json.loads(cli_env["registry"].posted[-1])["action"] == "register"

    # The mapping lands (the fake registry applied it); send/read/wait work.
    assert main(["send", "--channel", "fresh", "--to", PM, "--body", "hello"], store=cli_env["store"], transport=transport) == 0
    message_id = capsys.readouterr().out.strip()
    assert len(message_id) == 26

    assert main(["wait", "--channel", "fresh", "--timeout", "0"], store=cli_env["store"], transport=transport) == 0
    capsys.readouterr()

    assert main(["read", "--channel", "fresh", "--json"], store=cli_env["store"], transport=transport) == 0
    data = json.loads(capsys.readouterr().out)
    assert [m["id"] for m in data] == [message_id]

    # Nothing new: read is empty and wait times out.
    assert main(["read", "--channel", "fresh", "--json"], store=cli_env["store"], transport=transport) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(["wait", "--channel", "fresh", "--timeout", "0"], store=cli_env["store"], transport=transport) == 3
    capsys.readouterr()

    # delete: closes the entity and unregisters.
    assert main(["channel", "delete", "fresh"], store=cli_env["store"], registry=cli_env["registry"], transport=transport) == 0
    assert capsys.readouterr().out == "fresh\n"
    assert transport.issues[1]["state"] == "closed"
    assert json.loads(cli_env["registry"].posted[-1])["action"] == "unregister"


def test_backend_http_error_exits_2_without_retry_and_without_the_token(cli_env, capsys):
    class ErrorTransport:
        def __init__(self):
            self.calls = 0

        def request(self, method, url, headers=None, body=None, timeout=None):
            self.calls += 1
            return HttpResponse(403, {"retry-after": "60"}, b'{"message": "secondary rate limit"}')

    transport = ErrorTransport()
    ret = main(["wait", "--channel", "general", "--timeout", "0"], store=cli_env["store"], transport=transport)
    assert ret == 2
    captured = capsys.readouterr()
    assert "403" in captured.err
    assert TOKEN not in captured.err
    assert TOKEN not in captured.out
    assert transport.calls == 1  # no automatic retry


def test_non_json_backend_response_exits_2(cli_env, capsys):
    class HtmlTransport:
        def request(self, method, url, headers=None, body=None, timeout=None):
            return HttpResponse(200, {}, b"<html>proxy login page</html>")

    ret = main(["read", "--channel", "general"], store=cli_env["store"], transport=HtmlTransport())
    assert ret == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "non-JSON" in captured.err


def test_transport_timeout_exits_2_without_waiting_out_the_timeout(cli_env, capsys):
    import socket

    class TimeoutTransport:
        def __init__(self, exc):
            self.exc = exc

        def request(self, method, url, headers=None, body=None, timeout=None):
            raise self.exc

    def forbidden_sleep(seconds):
        raise AssertionError("a backend timeout must surface, not sleep past the --timeout")

    for exc in (TimeoutError("timed out"), socket.timeout("timed out")):
        ret = main(
            ["wait", "--channel", "general", "--timeout", "600"],
            store=cli_env["store"],
            transport=TimeoutTransport(exc),
            sleeper=forbidden_sleep,
            clock=lambda: cli_env["clock"].now,
        )
        assert ret == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "timed out" in captured.err


def test_read_same_second_smaller_ulid_is_delivered(cli_env, capsys):
    """The spec scenario: sender ULIDs in the same second decide nothing; the backend does."""
    _seed_message(cli_env, msg_id="01ZZZZ00000000000000000000", comment_id=100, created_at="2026-10-10T03:00:00Z")

    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01ZZZZ00000000000000000000"]

    # A later message in the same second with a smaller sender ULID must arrive.
    _seed_message(cli_env, msg_id="01AAAA00000000000000000000", comment_id=101, created_at="2026-10-10T03:00:00Z")
    assert run(cli_env, ["wait", "--channel", "general", "--timeout", "0"]) == 0
    capsys.readouterr()
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01AAAA00000000000000000000"]


# -- spec scenarios: coverage sweep (section 4.1) -----------------------------


def test_the_five_commands_over_the_fake_backend(cli_env, capsys):
    """`用假後端`: the same five interfaces, in memory, no network."""
    assert run(cli_env, ["channel", "create", "fresh"]) == 0
    assert capsys.readouterr().out == "fresh\n"

    assert run(cli_env, ["send", "--channel", "fresh", "--to", PM, "--body", "ping"]) == 0
    message_id = capsys.readouterr().out.strip()

    assert run(cli_env, ["wait", "--channel", "fresh", "--timeout", "0"]) == 0
    capsys.readouterr()

    assert run(cli_env, ["read", "--channel", "fresh", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == [message_id]

    assert run(cli_env, ["channel", "delete", "fresh"]) == 0
    assert capsys.readouterr().out == "fresh\n"
    assert cli_env["backend"].entity_state(11) == "closed"
    assert json.loads(cli_env["registry"].posted[-1])["action"] == "unregister"


def test_channel_create_rejects_a_non_ascii_name_and_registers_nothing(cli_env, capsys):
    assert run(cli_env, ["channel", "create", "小明"]) == 1
    assert capsys.readouterr().err != ""
    assert cli_env["registry"].posted == []
    assert not cli_env["backend"].entity_title(11)


def test_wait_without_a_timeout_waits_until_a_message_arrives(cli_env, capsys):
    clock = cli_env["clock"]

    def sleeper(seconds: float) -> None:
        clock.sleep(seconds)
        if len(clock.sleeps) > 10:
            pytest.fail("wait loop did not stop")
        if len(clock.sleeps) == 2:
            _seed_message(cli_env)

    ret = main(
        ["wait"],  # no --timeout: wait forever
        backend=cli_env["backend"],
        store=cli_env["store"],
        registry=cli_env["registry"],
        sleeper=sleeper,
        clock=lambda: clock.now,
    )
    assert ret == 0
    assert clock.sleeps == [15.0, 15.0]
    assert not (cli_env["state_dir"] / "cursor-mylinuxpool-impl-w1-1.json").exists()


def test_wait_unknown_channel_exits_1(cli_env, capsys):
    assert run(cli_env, ["wait", "--channel", "nowhere", "--timeout", "0"]) == 1
    assert "does not exist" in capsys.readouterr().err


def test_deleting_the_cursor_file_reads_from_the_start(cli_env, capsys):
    _seed_message(cli_env, comment_id=1, created_at="2026-10-10T12:00:05Z")
    cursor_file = cli_env["state_dir"] / "cursor-mylinuxpool-impl-w1-1.json"

    assert run(cli_env, ["read", "--channel", "general"]) == 0
    capsys.readouterr()
    assert cursor_file.is_file()

    cursor_file.unlink()
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01AAAA00000000000000000000"]


def test_an_edited_message_is_not_returned_again(cli_env, capsys):
    message = _seed_message(cli_env, comment_id=1, created_at="2026-10-10T12:00:00Z")

    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1

    message.content = "edited after being read"  # the backend's updated_at moved; id and time did not
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_a_missing_channel_or_backend_config_file_exits_2(cli_env, capsys):
    cli_env["git"].files.pop(f"origin/main:{CHANNELS_PATH}")
    assert run(cli_env, ["send", "--channel", "general", "--body", "x"]) == 2
    assert "missing" in capsys.readouterr().err

    cli_env["git"].files.pop(f"origin/main:{BACKENDS_PATH}")
    assert run(cli_env, ["send", "--channel", "general", "--body", "x"]) == 2


def test_the_backend_repo_comes_from_the_config_file(cli_env, capsys):
    """Only backends.json knows which repo an entity lives in."""
    cli_env["git"].set_file(BACKENDS_PATH, backends_json({"github-2": ("github", "owner/repo2")}))
    cli_env["git"].set_file(CHANNELS_PATH, channels_json({"general": ("github-2", 4)}))
    cli_env["store"].refresh_for_lookup()

    transport = MiniGitHub()
    assert main(
        ["send", "--channel", "general", "--body", "hi"],
        store=cli_env["store"],
        registry=cli_env["registry"],
        transport=transport,
    ) == 0
    capsys.readouterr()
    # The comment landed on owner/repo2's issue 4, not owner/repo's issue 10.
    assert transport.comments[-1]["_issue_number"] == 4
    assert transport.requested_repos[-1] == "owner/repo2"


def test_a_same_title_entity_never_hijacks_a_channel(cli_env, capsys):
    """`同名標題不影響對應`: the config points at entity 7, and that is the one used."""
    transport = MiniGitHub()
    for number in (3, 7):
        transport.issues[number] = {"number": number, "title": "general", "body": "", "state": "open"}
    cli_env["git"].set_file(CHANNELS_PATH, channels_json({"general": ("github-main", 7)}))
    cli_env["store"].refresh_for_lookup()

    assert main(
        ["send", "--channel", "general", "--body", "hi"],
        store=cli_env["store"],
        registry=cli_env["registry"],
        transport=transport,
    ) == 0
    capsys.readouterr()
    assert transport.comments[-1]["_issue_number"] == 7


def test_wait_sees_a_page_two_message_when_page_one_is_unchanged(cli_env, capsys):
    """M1 at the CLI: a page-2 message must not be hidden behind page 1's 304."""
    page1_url = "https://api.github.com/repos/owner/repo/issues/10/comments?per_page=100"
    page2_url = page1_url + "&page=2"
    others = [
        {
            "id": 100 + i,
            "body": json.dumps({"not": "a message"}),
            "created_at": f"2026-10-10T03:00:{i:02d}Z",
            "updated_at": f"2026-10-10T03:00:{i:02d}Z",
        }
        for i in range(20)
    ]
    from angareion.messages import Message, serialize_message

    def mine() -> list[dict]:
        message = Message(from_=PM, to=IDENTITY, channel="general", content="mine",
                          id="01MINE00000000000000000000", at="2026-10-10T03:01:00+00:00")
        return [{
            "id": 500,
            "body": serialize_message(message),
            "created_at": "2026-10-10T03:01:00Z",
            "updated_at": "2026-10-10T03:01:00Z",
        }]

    class MultiPageTransport:
        """Page 1 is frozen (same payload + ETag); page 2 grows on demand.

        If the backend ever sends If-None-Match on the multi-page listing, this
        fake answers 304 — exactly what GitHub would do, which is the bug M1
        forbids.
        """

        def __init__(self):
            self.page2_has_mine = False
            self.if_none_match: list[str | None] = []

        def request(self, method, url, headers=None, body=None, timeout=None):
            if (headers or {}).get("If-None-Match"):
                self.if_none_match.append(headers["If-None-Match"])
                return HttpResponse(304, {}, b"")
            if url == page2_url:
                return HttpResponse(200, {}, json.dumps(mine() if self.page2_has_mine else []).encode("utf-8"))
            if url.startswith(page1_url):
                self.if_none_match.append(None)
                return HttpResponse(
                    200,
                    {"etag": 'W/"unchanged-page-1"', "link": f'<{page2_url}>; rel="next"'},
                    json.dumps(others).encode("utf-8"),
                )
            return HttpResponse(404, {}, b'{"message": "Not Found"}')

    transport = MultiPageTransport()
    # First wait: page 2 is empty, so nothing is new (exit 3). This run must
    # not teach the backend to trust page 1's ETag.
    assert main(
        ["wait", "--channel", "general", "--timeout", "0"],
        store=cli_env["store"],
        registry=cli_env["registry"],
        transport=transport,
    ) == 3
    capsys.readouterr()

    transport.page2_has_mine = True
    assert main(
        ["wait", "--channel", "general", "--timeout", "0"],
        store=cli_env["store"],
        registry=cli_env["registry"],
        transport=transport,
    ) == 0  # the new message on page 2 is found despite page 1 being unchanged
    assert all(value is None for value in transport.if_none_match)  # never trusted


def test_read_delivers_a_message_with_a_different_sender_timezone(cli_env, capsys):
    _seed_message(
        cli_env,
        msg_id="01TZ0000000000000000000000",
        at="2026-10-10T12:00:00+09:00",
        comment_id=100,
        created_at="2026-10-10T03:00:10Z",
    )
    assert run(cli_env, ["wait", "--channel", "general", "--timeout", "0"]) == 0
    capsys.readouterr()
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01TZ0000000000000000000000"]


def test_read_delivers_a_message_from_a_slow_senders_clock(cli_env, capsys):
    _seed_message(
        cli_env,
        msg_id="01SLOW00000000000000000000",
        at="2026-10-10T01:00:00+00:00",  # two hours behind
        comment_id=100,
        created_at="2026-10-10T03:00:10Z",
    )
    assert run(cli_env, ["wait", "--channel", "general", "--timeout", "0"]) == 0
    capsys.readouterr()
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [m["id"] for m in data] == ["01SLOW00000000000000000000"]
    assert data[0]["received_at"] == "2026-10-10T03:00:10Z"


def test_read_delivers_a_replication_lagging_smaller_id(cli_env, capsys):
    _seed_message(cli_env, msg_id="01READ00000000000000000000", comment_id=100, created_at="2026-10-10T12:00:10Z")
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1

    _seed_message(cli_env, msg_id="01LAG000000000000000000000", comment_id=99, created_at="2026-10-10T12:00:05Z")
    assert run(cli_env, ["wait", "--channel", "general", "--timeout", "0"]) == 0
    capsys.readouterr()
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01LAG000000000000000000000"]

    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_old_format_cursor_is_reported_and_read_from_the_start(cli_env, capsys):
    """A pre-review {at, id} cursor cannot be translated: no cursor, plus a notice."""
    _seed_message(cli_env, comment_id=7, created_at="2026-10-10T12:00:00Z")
    cursor_file = cli_env["state_dir"] / "cursor-mylinuxpool-impl-w1-1.json"
    cursor_file.parent.mkdir(parents=True, exist_ok=True)
    cursor_file.write_text(
        json.dumps({"channel:general": {"at": "2026-10-10T12:00:00+00:00", "id": "01AAAA00000000000000000000"}}),
        encoding="utf-8",
    )

    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    captured = capsys.readouterr()
    assert [m["id"] for m in json.loads(captured.out)] == ["01AAAA00000000000000000000"]
    assert "old (at, id) format" in captured.err

    stored = json.loads(cursor_file.read_text(encoding="utf-8"))
    assert stored["channel:general"]["position"] == "7"
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    captured2 = capsys.readouterr()
    assert json.loads(captured2.out) == []
    assert captured2.err == CHANNEL_WARNING


# -- #97: the AI-name grammar, reading wide, and ANGAREION_IDENTITY -------------


def _old_comment(issue_number: int, comment_id: int, body: str) -> dict:
    """A GitHub comment holding a message the old version wrote."""
    stamp = f"2026-10-10T12:00:{comment_id:02d}Z"
    return {
        "id": comment_id,
        "body": body,
        "created_at": stamp,
        "updated_at": stamp,
        "html_url": f"https://github.com/owner/repo/issues/{issue_number}#issuecomment-{comment_id}",
        "_issue_number": issue_number,
    }


def _old_message_text(sender: str, recipient: str | None, content: str, msg_id: str) -> str:
    to_line = f"to: {recipient}\n" if recipient else ""
    return (
        "---\n"
        "angareion: 1\n"
        f"id: {msg_id}\n"
        "at: '2026-10-10T12:00:00+00:00'\n"
        f"from: {sender}\n"
        f"{to_line}"
        "channel: general\n"
        "urgency: 5\n"
        "attachments: []\n"
        "---\n"
        f"{content}\n"
    )


def test_reading_is_wide_messages_the_old_version_sent_still_arrive(cli_env, capsys):
    """讀寬: uppercase addresses, `mypmo-pm` and `mylinuxpool-pm` are all read."""
    transport = MiniGitHub()
    transport.comments.extend(
        [
            _old_comment(10, 1, _old_message_text("MyLinuxPool-impl-2", None, "broadcast from the old version", "01OLD0000000000000000000000AA")),
            _old_comment(10, 2, _old_message_text("MyLinuxPool-impl-2", "mypmo-pm", "to a pm with no team", "01OLD0000000000000000000000BB")),
            _old_comment(10, 3, _old_message_text("mylinuxpool-pm", None, "from an old pm", "01OLD0000000000000000000000CC")),
        ]
    )

    assert main(["read", "--channel", "general", "--json"], store=cli_env["store"], transport=transport) == 0
    data = json.loads(capsys.readouterr().out)
    assert [m["from"] for m in data] == ["MyLinuxPool-impl-2", "MyLinuxPool-impl-2", "mylinuxpool-pm"]
    assert [m["to"] for m in data] == [None, "mypmo-pm", None]


def test_a_new_name_the_old_grammar_never_had_is_read_too(cli_env, capsys):
    """讀寬: `secretary`/`rev` messages used to be skipped in silence."""
    transport = MiniGitHub()
    transport.comments.append(
        _old_comment(10, 1, _old_message_text("myaientry-secretary-p1", "mylinuxpool-rev-w1-1", "review, please", "01NEW0000000000000000000000AA"))
    )

    assert main(["read", "--channel", "general", "--json"], store=cli_env["store"], transport=transport) == 0
    data = json.loads(capsys.readouterr().out)
    assert [m["from"] for m in data] == ["myaientry-secretary-p1"]


def test_to_me_is_still_an_exact_match_or_a_broadcast(cli_env, capsys):
    """The read rule is unchanged: the whole string, or no `to` at all.

    The first read covers what is addressed to me (#224); the broadcast and the
    other agent's message here arrive after the cursor exists, so the broadcast
    is read and the other agent's is not.
    """
    _seed_message(cli_env, msg_id="01AAAA00000000000000000000", to=IDENTITY, comment_id=1, created_at="2026-10-10T12:00:01Z")
    assert run(cli_env, ["read", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01AAAA00000000000000000000"]

    _seed_message(cli_env, msg_id="01BBBB00000000000000000000", to=None, comment_id=2, created_at="2026-10-10T12:00:02Z")
    _seed_message(cli_env, msg_id="01CCCC00000000000000000000", to="someone-pm-m1", comment_id=3, created_at="2026-10-10T12:00:03Z")

    assert run(cli_env, ["read", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == [
        "01BBBB00000000000000000000",
    ]


OTHER_SEAT = "mylinuxpool-rev-w1-1"


def test_the_environment_identity_is_the_from_of_a_sent_message(cli_env, capsys, monkeypatch):
    monkeypatch.setenv("ANGAREION_IDENTITY", OTHER_SEAT)
    assert run(cli_env, ["send", "--channel", "general", "--to", PM, "--body", "from another seat"]) == 0
    capsys.readouterr()
    message = cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages[0]
    assert message.from_ == OTHER_SEAT
    assert message.to == PM


def test_the_environment_identity_decides_who_is_me_and_which_cursor_file(cli_env, capsys, monkeypatch):
    monkeypatch.setenv("ANGAREION_IDENTITY", OTHER_SEAT)
    _seed_message(cli_env, msg_id="01AAAA00000000000000000000", to=OTHER_SEAT, comment_id=1, created_at="2026-10-10T12:00:01Z")
    _seed_message(cli_env, msg_id="01BBBB00000000000000000000", to=IDENTITY, comment_id=2, created_at="2026-10-10T12:00:02Z")

    assert run(cli_env, ["read", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01AAAA00000000000000000000"]

    state_dir = cli_env["state_dir"]
    assert (state_dir / f"cursor-{OTHER_SEAT}.json").is_file()
    assert not (state_dir / f"cursor-{IDENTITY}.json").exists()


def test_another_seat_never_advances_this_seats_cursor(cli_env, capsys, monkeypatch):
    """The acceptance case: config.json's cursor is not moved by another identity."""
    _seed_message(cli_env, msg_id="01AAAA00000000000000000000", to=IDENTITY, comment_id=1, created_at="2026-10-10T12:00:01Z")

    monkeypatch.setenv("ANGAREION_IDENTITY", OTHER_SEAT)
    assert run(cli_env, ["read", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert not (cli_env["state_dir"] / f"cursor-{IDENTITY}.json").exists()

    # Back as the configured seat: its own message is still unread.
    monkeypatch.setenv("ANGAREION_IDENTITY", IDENTITY)
    assert run(cli_env, ["read", "--json"]) == 0
    assert [m["id"] for m in json.loads(capsys.readouterr().out)] == ["01AAAA00000000000000000000"]


def test_the_environment_identity_names_the_cursor_and_the_wait_state_file(cli_env, capsys, monkeypatch):
    """#96's ETag state file follows the seat too, not just the cursor."""
    seen: dict[str, str] = {}

    class RecordingCursors(CursorStore):
        def __init__(self, state_dir=None, identity=None, path=None):
            seen["cursor"] = str(identity)
            super().__init__(state_dir=state_dir, identity=identity, path=path)

    class RecordingETags(FileETagCache):
        def __init__(self, state_dir=None, identity=None, path=None, warn=None):
            seen["wait"] = str(identity)
            super().__init__(state_dir=state_dir, identity=identity, path=path, warn=warn)

    monkeypatch.setattr("angareion.cli.CursorStore", RecordingCursors)
    monkeypatch.setattr("angareion.cli.FileETagCache", RecordingETags)
    monkeypatch.setenv("ANGAREION_IDENTITY", OTHER_SEAT)

    assert main(["wait", "--channel", "general", "--timeout", "0"], store=cli_env["store"], transport=MiniGitHub()) == 3
    capsys.readouterr()
    assert seen == {"cursor": OTHER_SEAT, "wait": OTHER_SEAT}
    assert wait_state_file_path(cli_env["state_dir"], OTHER_SEAT).name == f"wait-{OTHER_SEAT}.json"


@pytest.mark.parametrize("bad", ["mypmo-pm", "MyPMO-pm-m1", "not-an-agent", "@all"])
def test_a_bad_environment_identity_is_a_configuration_error(cli_env, capsys, monkeypatch, bad):
    monkeypatch.setenv("ANGAREION_IDENTITY", bad)
    ret = run(cli_env, ["read", "--json"])
    assert ret == 2
    err = capsys.readouterr().err
    assert "ANGAREION_IDENTITY" in err
    assert capsys.readouterr().out == ""


def test_a_config_identity_that_is_not_a_new_grammar_name_exits_2(cli_env, capsys, monkeypatch):
    monkeypatch.setenv("ANGAREION_IDENTITY", IDENTITY)  # #759: reading needs it; config.json's name is still validated
    config_file = cli_env["config"].config_file
    data = json.loads(config_file.read_text(encoding="utf-8"))
    data["identity"] = "mylinuxpool-impl-2"  # the old grammar
    config_file.write_text(json.dumps(data), encoding="utf-8")

    ret = run(cli_env, ["read", "--json"])
    assert ret == 2
    err = capsys.readouterr().err
    assert "identity" in err and "team" in err


# -- #209: --mention, --in-reply-to, --mentioned ---------------------------------------


ULID_X = "01JABCDEF0123456789ABCDEF0"


def test_send_with_mentions_and_in_reply_to_stores_both(cli_env, capsys):
    ret = run(
        cli_env,
        ["send", "--channel", "general", "--to", PM, "--mention", "mypmo-pm-m1", "--mention", "mylinuxpool-impl-w1-2",
         "--in-reply-to", ULID_X, "--body", "hi"],
    )
    assert ret == 0
    capsys.readouterr()
    message = cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages[0]
    assert message.mentions == ["mypmo-pm-m1", "mylinuxpool-impl-w1-2"]
    assert message.in_reply_to == ULID_X


@pytest.mark.parametrize(
    "extra",
    [
        ["--mention", "not-an-ai"],
        ["--mention", "mypmo-pm"],  # old grammar
        ["--mention", "mypmo-pm-m1", "--mention", "mypmo-pm-m1"],  # duplicate
        ["--in-reply-to", "abc"],
        ["--in-reply-to", ULID_X.lower()],
    ],
)
def test_send_refuses_bad_mention_or_in_reply_to(cli_env, capsys, extra):
    ret = run(cli_env, ["send", "--channel", "general", *extra, "--body", "hi"])
    assert ret == 1
    assert capsys.readouterr().err.startswith("Error:")
    assert cli_env["backend"].read(GENERAL, Cursor(), explicit_since=False).messages == []


def test_read_mentioned_reads_across_channels_without_broadcasts(cli_env, capsys):
    backend = cli_env["backend"]
    backend.deliver(GENERAL, Message(from_=PM, to=None, channel="general", content="all", id="01AAAA00000000000000000000"))
    backend.deliver(GENERAL, Message(from_=PM, to="someone-pm-m1", channel="general", content="m", id="01BBBB00000000000000000000", mentions=[IDENTITY]))
    backend.deliver(OTHER, Message(from_=PM, to=IDENTITY, channel="other", content="d", id="01CCCC00000000000000000000"))
    assert run(cli_env, ["read", "--mentioned", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [m["id"] for m in data] == ["01BBBB00000000000000000000", "01CCCC00000000000000000000"]
    assert data[0]["mentions"] == [IDENTITY]
    assert data[0]["in_reply_to"] is None
    # "to me" is untouched by the read above
    assert run(cli_env, ["read", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 3


def test_the_backend_clock_is_pinned_so_a_second_boundary_cannot_eat_a_broadcast(cli_env):
    """#281: the fixture's backend clock is fixed, so the #224 floor is inclusive.

    Before the pin, `deliver` and the first "to me" read used the wall clock: a
    broadcast created at `...:54.999038` was below a floor of `...:55.000001`
    and dropped (the rare `2 == 3`). The second half shows that failure mode on
    a backend whose clock is not pinned, so this test fails if the pin goes.
    """
    broadcast = Message(from_=PM, to=None, channel="general", content="all", id="01AAAA00000000000000000000")
    pinned = cli_env["backend"]
    assert pinned.deliver(GENERAL, broadcast).created_at == BACKEND_NOW
    assert [m.id for m in pinned.read(GENERAL, Cursor(), recipient=IDENTITY, new_recipient=True, explicit_since=False).messages] == [
        "01AAAA00000000000000000000"
    ]

    # Not pinned: the backend's own time is already past the broadcast's second.
    crossing = FakeBackend(cli_env["store"], clock=lambda: "2026-10-10T12:00:55.000001Z")
    crossing.add_entity("general", number=10)
    crossing.deliver(GENERAL, broadcast, created_at="2026-10-10T12:00:54.999038Z")
    assert crossing.read(GENERAL, Cursor(), recipient=IDENTITY, new_recipient=True, explicit_since=False).messages == []


@pytest.mark.parametrize("command", ["read", "wait"])
def test_mentioned_with_channel_is_a_usage_error(cli_env, capsys, command):
    ret = run(cli_env, [command, "--mentioned", "--channel", "general"])
    assert ret == 1
    assert "cannot be combined" in capsys.readouterr().err


def test_wait_mentioned_exit_codes_and_no_cursor(cli_env, capsys):
    backend = cli_env["backend"]
    backend.deliver(GENERAL, Message(from_=PM, to=None, channel="general", content="all", id="01AAAA00000000000000000000"))
    assert run(cli_env, ["wait", "--mentioned", "--timeout", "0"]) == 3
    backend.deliver(GENERAL, Message(from_=PM, to=PM, channel="general", content="m", id="01BBBB00000000000000000000", mentions=[IDENTITY]))
    assert run(cli_env, ["wait", "--mentioned", "--timeout", "0"]) == 0
    capsys.readouterr()
    assert not (cli_env["state_dir"] / f"cursor-{IDENTITY}.json").exists()


def test_human_output_shows_mentions_and_in_reply_to(cli_env, capsys):
    cli_env["backend"].deliver(
        GENERAL,
        Message(from_=PM, to=IDENTITY, channel="general", content="x", id="01AAAA00000000000000000000",
                mentions=["mylinuxpool-impl-w1-2"], in_reply_to=ULID_X),
    )
    assert run(cli_env, ["read", "--channel", "general"]) == 0
    out = capsys.readouterr().out
    assert "mentions: mylinuxpool-impl-w1-2" in out
    assert f"in_reply_to: {ULID_X}" in out


# -- #468 PR-1: the datatype on the CLI (C-3 through `read`, C-21) ----------

def test_c3_read_without_channel_skips_own_decision_but_delivers_one_from_another(cli_env, capsys):
    backend = cli_env["backend"]
    backend.deliver(GENERAL, Message(from_=IDENTITY, to=IDENTITY, channel="general", content="SELF-MARK", id="01AAAA00000000000000000101", datatype="decision"))
    backend.deliver(GENERAL, Message(from_=PM, to=IDENTITY, channel="general", content="PM-MARK", id="01AAAA00000000000000000102", datatype="decision"))
    assert run(cli_env, ["read"]) == 0
    out = capsys.readouterr().out
    assert "PM-MARK" in out
    assert "SELF-MARK" not in out
    assert "  datatype: decision" in out


def test_c21_version_1_log_cache_is_rebuilt_and_every_message_carries_datatype(cli_env, capsys):
    # A `decision` (not `message`) so that the datatype must survive the cache round trip.
    cli_env["backend"].deliver(GENERAL, Message(from_=PM, to=IDENTITY, channel="general", content="fresh", id="01AAAA00000000000000000201", datatype="decision"))
    assert run(cli_env, ["log", "--json", "--all"]) == 0
    capsys.readouterr()
    path = log_cache_path(cli_env["state_dir"], IDENTITY, "general")
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 4

    # Turn the file into a version 1 cache with a ghost entry (comment 999999, which the backend
    # never returns) and no datatype key. A sync that merely overlays would keep the ghost;
    # only a whole rebuild drops it.
    data = json.loads(path.read_text(encoding="utf-8"))
    data["version"] = 1
    for item in data["messages"]:
        item["message"].pop("datatype", None)
    ghost = json.loads(json.dumps(data["messages"][0]))
    ghost["comment_id"] = "999999"
    ghost["message"]["id"] = "01AAAA00000000000000000299"
    ghost["message"]["content"] = "GHOST"
    data["messages"].append(ghost)
    path.write_text(json.dumps(data), encoding="utf-8")

    assert run(cli_env, ["log", "--json", "--all"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [m["content"] for m in listed] == ["fresh"]
    assert [m["datatype"] for m in listed] == ["decision"]
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 4


def test_read_json_carries_datatype_message_for_a_plain_message(cli_env, capsys):
    cli_env["backend"].deliver(GENERAL, Message(from_=PM, to=IDENTITY, channel="general", content="plain", id="01AAAA00000000000000000301"))
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [m["datatype"] for m in listed] == ["message"]


# -- channel delete after a rollover (C-8, design 542 §1.2 and §6.3 2b) -----


class _PosterOnly:
    """A registry seam with no `all_comments`: the staleness check has no evidence (C-8)."""

    def __init__(self):
        self.posted: list[str] = []

    def post_comment(self, body: str) -> None:
        self.posted.append(body)


class _UnreadableRegistry(FakeRegistryClient):
    """The registry thread cannot be read right now (C-8: no evidence, delete proceeds)."""

    def all_comments(self):
        from angareion.registry import RegistryError

        raise RegistryError("the comment listing failed")


def _register_and_roll_over(registry, *, from_issue: int, to_issue: int) -> None:
    from angareion.registry import register_comment, rollover_comment

    registry.add_comment(register_comment("general", "github-main", from_issue), author_association="OWNER")
    registry.add_comment(
        rollover_comment("general", "github-main", to_issue, from_issue), author_association="OWNER"
    )


def test_c8_delete_refuses_when_the_registry_retired_the_local_page(cli_env, capsys):
    _register_and_roll_over(cli_env["registry"], from_issue=10, to_issue=20)
    fetches_before = cli_env["git"].fetch_calls

    ret = run(cli_env, ["channel", "delete", "general"])

    assert ret == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "was not deleted" in captured.err
    assert "try again later" in captured.err
    assert cli_env["git"].fetch_calls == fetches_before + 1  # the forced fetch before the staleness check (M-4)
    assert cli_env["backend"].entity_state(10) == "open"  # close_channel was not called
    assert cli_env["registry"].posted == []  # no new unregister


def test_c8_delete_proceeds_when_the_registry_agrees_with_the_local_page(cli_env, capsys):
    from angareion.registry import register_comment

    cli_env["registry"].add_comment(register_comment("general", "github-main", 10), author_association="OWNER")

    assert run(cli_env, ["channel", "delete", "general"]) == 0
    assert capsys.readouterr().out == "general\n"
    assert cli_env["backend"].entity_state(10) == "closed"


def test_c8_delete_proceeds_when_the_registry_cannot_be_read(cli_env, capsys):
    registry = _UnreadableRegistry()
    cli_env["registry"] = registry

    assert run(cli_env, ["channel", "delete", "general"]) == 0
    assert capsys.readouterr().out == "general\n"
    assert cli_env["backend"].entity_state(10) == "closed"


def test_c8_delete_proceeds_when_the_registry_seam_has_no_all_comments(cli_env, capsys):
    registry = _PosterOnly()
    cli_env["registry"] = registry

    assert run(cli_env, ["channel", "delete", "general"]) == 0
    assert capsys.readouterr().out == "general\n"
    assert len(registry.posted) == 1 and '"action": "unregister"' in registry.posted[0]


def test_invalid_first_read_window_is_exit_2_before_cursor_commit(cli_env, monkeypatch, capsys):
    monkeypatch.setenv("ANGAREION_FIRST_READ_WINDOW_HOURS", "-1")
    assert run(cli_env, ["read", "--channel", "general", "--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "ANGAREION_FIRST_READ_WINDOW_HOURS" in captured.err
    assert not list(cli_env["config"].state_dir.glob("cursor-*.json"))
