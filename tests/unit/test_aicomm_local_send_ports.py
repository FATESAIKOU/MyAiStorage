import _guard  # noqa: F401  (T8: these helpers need isolation)

"""`aicomm.local_send.try_send`: the route conditions and the ports it is handed (#663).

`test_aicomm_local_route.py` runs the whole command against a fake sidecar; this module
pins the seam the split introduced: which port is asked, in which order, with which value,
and what each publish outcome becomes. The spool itself is the real one (`_aicomm_fakes`
gives every test its own), so a publish here really writes the frozen envelope; only the
sidecar and the shared wake helpers are stand-ins. The wake line is the port's, never
spelled here: the tests check that the port's line is what reaches stderr (C-7).
"""

import json
from pathlib import Path
from typing import NamedTuple

import pytest

from _aicomm_fakes import SENDER, make_ready
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)
from aicomm import exit_codes, local_send, spool

TARGET = "demo-pm-t1"


class Line(NamedTuple):
    """What a `WakeResult` must offer: the one stderr line, read-only."""

    line: str


class FakePorts:
    """The narrow ports as callables that record every call and answer as told."""

    def __init__(self, *, base: str = "http://127.0.0.1:9", base_error: Exception | None = None,
                 status: int = 200, body: bytes = b'{"state": "idle"}', state: str | None = "idle",
                 wakeable_states: tuple[str, ...] = ("idle", "running"),
                 get_timeout: float = 3.0, poke_error: Exception | None = None) -> None:
        self.base = base
        self.base_error = base_error
        self.status = status
        self.body = body
        self.state = state
        self.wakeable_states = wakeable_states
        self.get_timeout = get_timeout
        self.poke_error = poke_error
        self.calls: list[tuple[str, tuple]] = []

    def ports(self) -> local_send.LocalSendPorts:
        return local_send.LocalSendPorts(
            sidecar_base=self.sidecar_base, request=self.request,
            agent_state=self.agent_state, poke_local=self.poke_local,
            unknown_wake=self.unknown_wake, get_timeout=self.get_timeout,
            wakeable_states=self.wakeable_states)

    def sidecar_base(self) -> str:
        self.calls.append(("sidecar_base", ()))
        if self.base_error is not None:
            raise self.base_error
        return self.base

    def request(self, method: str, url: str, payload: dict | None,
                timeout: float) -> tuple[int, bytes]:
        self.calls.append(("request", (method, url, payload, timeout)))
        return self.status, self.body

    def agent_state(self, body: bytes) -> str | None:
        self.calls.append(("agent_state", (body,)))
        return self.state

    def poke_local(self, base: str, name: str, state: str, interrupt: bool,
                   message_id: str) -> Line:
        self.calls.append(("poke_local", (base, name, state, interrupt, message_id)))
        if self.poke_error is not None:
            raise self.poke_error
        return Line(f"wake: {name} woken local")

    def unknown_wake(self, name: str) -> Line:
        self.calls.append(("unknown_wake", (name,)))
        return Line(f"wake: {name} unknown internal-error")

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def options(**overrides) -> local_send.LocalSendOptions:
    values = dict(to=TARGET, mention=[], channel="team-demo", body="hi", urgency=None,
                  ticket=None, ref=[], in_reply_to=None, no_wake=False, interrupt=False)
    values.update(overrides)
    return local_send.LocalSendOptions(**values)


def stored(world) -> list[dict]:
    base = Path(world.spool_root) / TARGET / "messages"
    if not base.is_dir():
        return []
    return [json.loads(path.read_text(encoding="utf-8"))["message"]
            for path in sorted(base.glob("*.json"))]


# --- the eligible path, port by port ---------------------------------------------------


def test_the_eligible_path_goes_base_lookup_state_poke_and_publishes_the_message(
        world, capsys):
    make_ready(world.spool_root, TARGET)
    ports = FakePorts(state="running", get_timeout=0.25, wakeable_states=("running",))
    result = local_send.try_send(options(body="本機直送"), SENDER, None, ports=ports.ports())
    out, err = capsys.readouterr()

    assert (result.handled, result.code, result.skip_wake) == (True, exit_codes.EXIT_OK, False)
    assert ports.names == ["sidecar_base", "request", "agent_state", "poke_local"]
    assert ports.calls[1][1] == ("GET", "http://127.0.0.1:9/agents/demo-pm-t1", None, 0.25)
    assert ports.calls[2][1] == (b'{"state": "idle"}',)   # the lookup's body, as given
    message = stored(world)
    assert len(message) == 1 and message[0]["content"] == "本機直送"
    assert out == message[0]["id"] + "\n"
    assert err == "wake: demo-pm-t1 woken local\n"     # the port's line, not this module's
    assert ports.calls[3][1] == ("http://127.0.0.1:9", TARGET, "running", False, message[0]["id"])


def test_the_body_on_stdin_is_what_the_message_carries(world, capsys):
    """The CLI reads stdin once; the local route must not read it again."""
    make_ready(world.spool_root, TARGET)
    local_send.try_send(options(body="-"), SENDER, "第一行\n第二行\n", ports=FakePorts().ports())
    assert stored(world)[0]["content"] == "第一行\n第二行\n"


def test_the_ready_marker_is_checked_before_any_port(world, capsys):
    """No ready marker: the recipient never opted in, so nothing is asked and nothing is written."""
    ports = FakePorts()
    result = local_send.try_send(options(), SENDER, None, ports=ports.ports())
    out, err = capsys.readouterr()
    assert result.handled is False
    assert ports.calls == []
    assert (out, err) == ("", "")
    assert stored(world) == []


@pytest.mark.parametrize("case,overrides,identity", [
    ("broadcast", {"to": None}, SENDER),
    ("mention", {"mention": ["demo-arch-t1-1"]}, SENDER),
    ("no-identity", {}, None),
    ("bad-identity", {}, "Not-An-Address"),
    ("bad-recipient", {"to": "demo-pm-t1-1"}, SENDER),
    ("bad-urgency", {"urgency": 10}, SENDER),
])
def test_a_route_condition_that_fails_touches_no_port(world, capsys, case, overrides, identity):
    make_ready(world.spool_root, TARGET)
    ports = FakePorts()
    result = local_send.try_send(options(**overrides), identity, None, ports=ports.ports())
    assert result.handled is False, case
    assert ports.calls == [], case
    assert stored(world) == [], case


# --- the sidecar hook and the state ----------------------------------------------------


def test_a_hook_that_is_not_loopback_falls_back_and_skips_the_wake(world, capsys):
    make_ready(world.spool_root, TARGET)
    error = ValueError("AICOMM_SIDECAR 必須是 loopback 位址：'http://192.0.2.1:8471'")
    ports = FakePorts(base_error=error)
    result = local_send.try_send(options(), SENDER, None, ports=ports.ports())
    out, err = capsys.readouterr()
    assert (result.handled, result.skip_wake) == (False, True)
    assert ports.names == ["sidecar_base"]
    assert "改走 Angareion，本次不叫醒" in err
    assert out == "" and stored(world) == []


@pytest.mark.parametrize("status", [404, 500, 409])
def test_a_lookup_that_is_not_200_never_publishes(world, capsys, status):
    make_ready(world.spool_root, TARGET)
    ports = FakePorts(status=status)
    result = local_send.try_send(options(), SENDER, None, ports=ports.ports())
    assert result.handled is False
    assert ports.names == ["sidecar_base", "request"]     # no state read, no poke
    assert stored(world) == []


def test_a_state_outside_the_ported_list_does_not_take_the_route(world, capsys):
    make_ready(world.spool_root, TARGET)
    ports = FakePorts(state="waiting-quota")
    result = local_send.try_send(options(), SENDER, None, ports=ports.ports())
    assert result.handled is False
    assert ports.names == ["sidecar_base", "request", "agent_state"]
    assert stored(world) == []


def test_a_state_inside_the_ported_list_takes_the_route(world, capsys):
    """The list is the port's: an unusual state in it is accepted, not a module constant."""
    make_ready(world.spool_root, TARGET)
    ports = FakePorts(state="waiting-quota", wakeable_states=("waiting-quota",))
    result = local_send.try_send(options(), SENDER, None, ports=ports.ports())
    assert result.handled is True
    assert len(stored(world)) == 1
    assert ports.calls[3][1][2] == "waiting-quota"     # the poke is told the state it saw


# --- publish outcomes ------------------------------------------------------------------


@pytest.mark.parametrize("case,overrides,identity", [
    ("no-wake", {"no_wake": True}, SENDER),
    ("self", {"to": SENDER}, SENDER),
])
def test_no_wake_and_a_self_send_publish_without_poking(world, capsys, case, overrides, identity):
    recipient = overrides.get("to", TARGET)
    make_ready(world.spool_root, recipient)
    ports = FakePorts()
    result = local_send.try_send(options(**overrides), identity, None, ports=ports.ports())
    assert result.handled is True, case
    assert "poke_local" not in ports.names, case
    published = list((Path(world.spool_root) / recipient / "messages").glob("*.json"))
    assert len(published) == 1, case


def test_a_poke_that_raises_becomes_the_unknown_line_and_still_exits_ok(world, capsys):
    make_ready(world.spool_root, TARGET)
    ports = FakePorts(poke_error=ConnectionResetError("reset by peer"))
    result = local_send.try_send(options(), SENDER, None, ports=ports.ports())
    out, err = capsys.readouterr()
    assert (result.handled, result.code) == (True, exit_codes.EXIT_OK)
    assert ports.names[-1] == "unknown_wake" and ports.calls[-1][1] == (TARGET,)
    assert err == f"wake: {TARGET} unknown internal-error\n"
    assert out == stored(world)[0]["id"] + "\n"       # never a second delivery


def test_an_unknown_publish_says_do_not_resend_and_is_handled(world, monkeypatch, capsys):
    make_ready(world.spool_root, TARGET)
    monkeypatch.setattr(local_send.spool, "publish",
                        lambda *a, **k: spool.Publish(spool.PUBLISH_UNKNOWN, ()))
    ports = FakePorts()
    result = local_send.try_send(options(), SENDER, None, ports=ports.ports())
    out, err = capsys.readouterr()
    assert (result.handled, result.code) == (True, exit_codes.EXIT_OK)
    assert "勿重送" in err and "未知" in err
    assert "poke_local" not in ports.names             # delivered: never poke, never resend
    assert len(out.splitlines()) == 1                  # the id is still printed


def test_a_failed_publish_is_not_handled_and_writes_nothing(world, monkeypatch, capsys):
    make_ready(world.spool_root, TARGET)
    monkeypatch.setattr(local_send.spool, "publish",
                        lambda *a, **k: spool.Publish(spool.PUBLISH_FAILED, ("disk full",)))
    ports = FakePorts()
    result = local_send.try_send(options(), SENDER, None, ports=ports.ports())
    out, err = capsys.readouterr()
    assert result.handled is False
    assert "poke_local" not in ports.names
    assert (out, err) == ("", "")                      # the caller falls back silently


def test_a_publish_warning_is_written_before_the_wake_line(world, monkeypatch, capsys):
    make_ready(world.spool_root, TARGET)
    monkeypatch.setattr(local_send.spool, "publish",
                        lambda *a, **k: spool.Publish(spool.PUBLISHED, ("持久性未確認",)))
    local_send.try_send(options(), SENDER, None, ports=FakePorts().ports())
    out, err = capsys.readouterr()
    assert err.splitlines()[0] == "aicomm: 持久性未確認"
    assert err.splitlines()[1] == f"wake: {TARGET} woken local"
    assert out                                    # the id, between the two streams as before
