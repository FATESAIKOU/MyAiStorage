import _guard  # noqa: F401  (T8: these helpers need isolation)

"""C-6: the wait's child and its timing, with a fake child and no real clock (#663).

Today's `inbox --wait` looks at the local spool first every round, waits at most
`WAIT_POLL_INTERVAL` for the `angareion wait` child, looks once more after the child ends,
and only reads Angareion when the child's own code is 0. The real-subprocess and signal
tests stay where they were (`test_aicomm_inbox_local.py`); these tests pin the order, the
exit codes and the number of reads by driving a fake child whose `wait()` the test ends on
demand, and the reap order `terminate → wait → kill → wait → communicate` directly.
"""

import subprocess

import pytest

from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)
from aicomm import cli, inbox


class FakeChild:
    """The wait child, with its end under the test's control.

    `poll_waits` is how many poll-sized `wait(timeout=WAIT_POLL_INTERVAL)` calls expire
    before the child ends; `reaps` is what each five-second `wait` in `_terminate` does
    ("ok" ends it, "timeout" raises). Every call is recorded in `calls` as
    `(name, timeout)`, so both the order and the timeout argument are assertions.
    """

    def __init__(self, *, poll_waits=0, code=0, out="", err="", reap=("ok",), running=True):
        self.poll_waits = poll_waits
        self.code = code
        self.out = out
        self.err = err
        self.reaps = list(reap)
        self.returncode = None if running else code
        self.running = running
        self.calls = []

    def poll(self):
        self.calls.append(("poll", None))
        return None if self.running else self.returncode

    def wait(self, timeout=None):
        self.calls.append(("wait", timeout))
        if timeout == 5:  # the reap in `_terminate`, not a poll round
            step = self.reaps.pop(0) if self.reaps else "ok"
            if step == "timeout":
                raise subprocess.TimeoutExpired("angareion", timeout)
        elif self.poll_waits:
            self.poll_waits -= 1
            raise subprocess.TimeoutExpired("angareion", timeout)
        self.running = False
        self.returncode = self.code
        return self.returncode

    def terminate(self):
        self.calls.append(("terminate", None))

    def kill(self):
        self.calls.append(("kill", None))
        self.running = False
        self.returncode = -9

    def communicate(self, timeout=None):
        self.calls.append(("communicate", timeout))
        self.running = False
        if self.returncode is None:
            self.returncode = self.code
        return self.out, self.err


def run_wait(monkeypatch, capsys, child):
    """One `inbox --wait` over the fake child; returns (code, read argvs, captured)."""
    reads = []

    def angareion(argv, input_text=None):
        reads.append(list(argv))
        return 0, "remote\n", ""

    monkeypatch.setattr(inbox, "_spawn_wait", lambda options: child)
    code = inbox.run(inbox.InboxOptions(wait=5.0, mentioned=False, json=False),
                     ports=inbox.InboxPorts(angareion=angareion, relay=cli._relay))
    return code, reads, capsys.readouterr()


def test_fake_child_timeouts_keep_the_rounds_local_first_until_it_ends(world, monkeypatch, capsys):
    child = FakeChild(poll_waits=3, code=0, out="wait-out\n")

    code, reads, captured = run_wait(monkeypatch, capsys, child)

    assert code == 0
    assert reads == [["read", "--json"]]  # one read, only after the child said 0
    poll_waits = [timeout for name, timeout in child.calls
                  if name == "wait" and timeout == inbox.WAIT_POLL_INTERVAL]
    assert len(poll_waits) == 4  # three expiries and the round that saw the child end
    assert inbox.WAIT_POLL_INTERVAL <= 1.0
    assert captured.out == "wait-out\nremote\n"


def test_local_mail_in_a_later_round_ends_the_wait_without_a_remote_read(
        world, monkeypatch, capsys):
    child = FakeChild(poll_waits=5, code=3)
    answers = iter([False, True])  # the first look, then the round after one expiry
    monkeypatch.setattr(inbox, "_deliver_local_if_any",
                        lambda options, reader: next(answers, False))

    code, reads, captured = run_wait(monkeypatch, capsys, child)

    assert code == 0
    assert reads == []
    assert ("terminate", None) in child.calls  # the still-running child was stopped


def test_local_mail_just_after_the_child_ends_is_delivered_before_the_read(
        world, monkeypatch, capsys):
    child = FakeChild(poll_waits=0, code=3)  # the child ends at once, with its own "no mail"
    answers = iter([False, True])  # the first look, then the one after the child ended
    monkeypatch.setattr(inbox, "_deliver_local_if_any",
                        lambda options, reader: next(answers, False))

    code, reads, captured = run_wait(monkeypatch, capsys, child)

    assert code == 0
    assert reads == []  # the local message won; the child's 3 is not the answer
    assert ("terminate", None) not in child.calls  # it had already ended


@pytest.mark.parametrize(("code", "expected_reads"), [(0, 1), (3, 0), (2, 0), (5, 0)])
def test_only_a_zero_child_is_followed_by_one_read(world, monkeypatch, capsys, code, expected_reads):
    child = FakeChild(poll_waits=0, code=code, out="wait-out\n", err="child-stderr\n")

    result, reads, captured = run_wait(monkeypatch, capsys, child)

    assert result == code  # 3 and every other non-zero code are the child's own answer
    assert len(reads) == expected_reads
    assert captured.out.startswith("wait-out\n")
    assert "child-stderr" in captured.err


def test_a_child_that_cannot_be_spawned_is_a_backend_error(world, monkeypatch, capsys):
    def refuse(*args, **kwargs):
        raise FileNotFoundError(2, "no such angareion")

    monkeypatch.setattr(inbox.subprocess, "Popen", refuse)
    reads = []

    code = inbox.run(inbox.InboxOptions(wait=5.0, mentioned=False, json=False),
                     ports=inbox.InboxPorts(
                         angareion=lambda argv, input_text=None: reads.append(argv) or (0, "", ""),
                         relay=cli._relay))

    captured = capsys.readouterr()
    assert code == 2
    assert reads == []
    assert "無法執行 angareion" in captured.err


def test_terminate_terminates_waits_then_kills_waits_then_communicates():
    child = FakeChild(reap=("timeout", "ok"))

    inbox._terminate(child)

    assert child.calls == [
        ("poll", None), ("terminate", None), ("wait", 5), ("kill", None),
        ("wait", 5), ("communicate", 5)]


def test_terminate_stops_after_a_graceful_wait():
    child = FakeChild(reap=("ok",))

    inbox._terminate(child)

    assert child.calls == [
        ("poll", None), ("terminate", None), ("wait", 5), ("communicate", 5)]


def test_terminate_only_communicates_when_the_child_already_ended():
    child = FakeChild(running=False, code=0)

    inbox._terminate(child)

    assert child.calls == [("poll", None), ("communicate", 5)]
