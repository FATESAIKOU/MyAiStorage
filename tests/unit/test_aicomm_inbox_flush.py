import _guard  # noqa: F401  (T8: these helpers need isolation)

"""C-5: a failed flush means nothing was delivered, so nothing is marked read (#663).

`_emit` writes the messages and flushes; only after that does `_mark` record them. When
the flush fails (a closed pipe), the ids must not reach `read.json`, because the reader
never saw the messages: the next normal `inbox` has to deliver them again. Both routes
that deliver local mail are covered - the merged remote answer and the `--wait` round
that hands over the spool while `angareion wait` is still running.
"""

import json
import sys
from pathlib import Path

import pytest

from _aicomm_fakes import FAKE_ID, SENDER, make_message, put_local
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)
from aicomm import cli, inbox, protocol

OPTIONS = inbox.InboxOptions(wait=None, mentioned=False, json=False)


class _FlushFails:
    """A stdout that takes the bytes but cannot flush them: the pipe is gone."""

    def __init__(self):
        self.written = []

    def write(self, text):
        self.written.append(text)
        return len(text)

    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")


def _local(world, content="本機信", message_id="01AAAAAAAAAAAAAAAAAAAAAAAA",
           at="2026-12-01T10:00:00+00:00"):
    message = make_message(identity="demo-pm-t1", to=SENDER, content=content,
                           message_id=message_id, at=at)
    put_local(world.spool_root, SENDER, message)
    return message


def _remote_json(message):
    return json.dumps([{**{key: message.get(key) for key in protocol.MESSAGE_KEYS},
                        "received_at": None}], indent=2, ensure_ascii=False) + "\n"


def _read_state(world):
    path = Path(world.spool_root) / SENDER / "read.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))["read"]


def _ports(angareion):
    return inbox.InboxPorts(angareion=angareion, relay=cli._relay)


def test_a_flush_failure_before_marking_leaves_the_merged_local_mail_unread(
        world, monkeypatch, capsys):
    message = _local(world)
    remote = make_message(identity="demo-pm-t1", to=SENDER, content="遠端信",
                          message_id=FAKE_ID, at="2026-12-01T10:00:00.500000+00:00")
    answer = _remote_json(remote)

    def angareion(argv, input_text=None):
        return 0, answer, ""

    failing = _FlushFails()
    with monkeypatch.context() as patched:
        patched.setattr(sys, "stdout", failing)
        with pytest.raises(BrokenPipeError):
            inbox.run(OPTIONS, ports=_ports(angareion))
    assert failing.written, "the messages were written before the flush failed"
    assert message["id"] not in _read_state(world)

    # The next reader, with a working stdout, gets it again (the documented replay).
    assert inbox.run(OPTIONS, ports=_ports(angareion)) == 0
    assert message["content"] in capsys.readouterr().out


def test_a_flush_failure_in_the_wait_round_leaves_the_local_mail_unread(
        world, monkeypatch, capsys):
    """The `--wait` delivery flushes before marking too; a broken pipe does not consume it."""
    message = _local(world, content="等到的本機信")
    world.setenv("FAKE_ANG_WAIT_EXIT", "3")  # the child says "nothing", but the spool has mail
    monkeypatch.setattr(inbox, "WAIT_POLL_INTERVAL", 0.02)

    failing = _FlushFails()
    with monkeypatch.context() as patched:
        patched.setattr(sys, "stdout", failing)
        with pytest.raises(BrokenPipeError):
            inbox.run(inbox.InboxOptions(wait=5.0, mentioned=False, json=False),
                      ports=_ports(lambda argv, input_text=None: (0, "", "")))
    assert failing.written, "the messages were written before the flush failed"
    assert message["id"] not in _read_state(world)

    assert inbox.run(OPTIONS, ports=_ports(lambda argv, input_text=None: (0, "", ""))) == 0
    assert message["content"] in capsys.readouterr().out
