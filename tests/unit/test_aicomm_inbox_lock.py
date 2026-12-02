import _guard  # noqa: F401  (T8: these helpers need isolation)

"""C-4: the remote read stays outside the identity's spool lock (#663 design §3).

While `angareion read` is in flight, another reader of the same identity must be able
to take the real `read.lock`; if it delivers one of the messages our first scan saw,
the rescan after the network call must not deliver it again. The remote port is a
plain callable, so the second reader runs inside the call itself. It asks for the lock
without blocking, so a lock taken in the wrong place fails this test instead of
deadlocking it (a test that hangs is not a test that says no).
"""

import json
from pathlib import Path

from _aicomm_fakes import SENDER, make_message, put_local
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)
from aicomm import cli, inbox, spool

OPTIONS = inbox.InboxOptions(wait=None, mentioned=False, json=False)


def _local(world):
    message = make_message(identity="demo-pm-t1", to=SENDER, content="本機信",
                           message_id="01AAAAAAAAAAAAAAAAAAAAAAAA",
                           at="2026-12-01T10:00:00+00:00")
    put_local(world.spool_root, SENDER, message)
    return message


def _read_state(world):
    path = Path(world.spool_root) / SENDER / "read.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))["read"]


def _ports(angareion):
    return inbox.InboxPorts(angareion=angareion, relay=cli._relay)


def test_another_reader_takes_the_lock_and_marks_during_the_remote_read(world, capsys):
    """The lock is free during the network call, and the rescan honours what was marked."""
    message = _local(world)
    other = {}

    def angareion(argv, input_text=None):
        assert input_text is None
        reader = spool.Reader(str(world.spool_root), SENDER)
        with reader.open_lock(blocking=False):  # no lock of ours is held across the network
            other["locked"] = True
            read = reader.load_state()
            waiting, bad = reader.scan(read)
            assert [one["id"] for one in waiting] == [message["id"]]
            assert bad == []
            reader.mark_delivered(read, [message["id"]])
            other["marked"] = True
        return 0, "[]\n", ""

    code = inbox.run(OPTIONS, ports=_ports(angareion))
    captured = capsys.readouterr()

    assert other == {"locked": True, "marked": True}
    assert code == 0
    # The message the other reader took during the call is not printed again.
    assert message["content"] not in captured.out
    assert message["id"] in _read_state(world)
    # The rescan took and released the lock itself: the command holds nothing on return.
    with spool.Reader(str(world.spool_root), SENDER).open_lock(blocking=False):
        pass
