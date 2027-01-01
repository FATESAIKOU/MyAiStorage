import _guard  # noqa: F401  (T8: these helpers need isolation)

"""aicomm send --ack (#1087): --no-wake plus the aicomm-ack attachment, on both routes.

Contracts (PM approval on #1087):
  C-1  both routes deliver and wake nobody (no POST poke), whatever the address shape
  C-2  --ack with --interrupt, --require-wake or --direct is refused before any write or poke
  C-3  the marker is visible: the angareion argv, the spool message (the pre-#1087 validator
       accepts it), and the inbox text and JSON of the local route
  C-4  without --ack nothing changes; --no-wake alone adds no marker; --ack = --no-wake + marker
"""

import json
from pathlib import Path

import pytest

from _aicomm_fakes import SENDER, make_ready, run_aicomm
from _aicomm_fakes import aicomm_world as world  # noqa: F401  (the fixture)
from aicomm import protocol, spool

TARGET = "demo-pm-t1"
OTHER = "demo-arch-t1"
ARG_BODY = "收到，謝謝 SECRET-BODY-TEXT"
ACK_ATTACHMENT = {"name": "aicomm-ack", "ref": "no-action"}
ACK_ARG = "--ref=aicomm-ack=no-action"


def send(world, monkeypatch, capsys, *extra, to=TARGET, body=ARG_BODY):
    argv = ["send", "--channel", "team-demo"]
    if to is not None:
        argv += ["--to", to]
    argv += list(extra)
    argv += ["--body", body]
    return run_aicomm(argv, monkeypatch, capsys)


def agent(world, name=TARGET, state="idle"):
    world.sidecar.agents[name] = {"id": name, "state": state}


def local_files(world, identity=TARGET) -> list[Path]:
    base = Path(world.spool_root) / identity / "messages"
    return sorted(base.glob("*.json")) if base.is_dir() else []


def local_messages(world, identity=TARGET) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8"))["message"] for p in local_files(world, identity)]


def posts(world) -> list[dict]:
    return [q for q in world.sidecar.requests if q["method"] == "POST"]


# --- C-1: both routes deliver, nobody is woken -----------------------------------------

SHAPES = [
    pytest.param(TARGET, (), id="to"),
    pytest.param(TARGET, ("--mention", OTHER), id="to-and-mention"),
    pytest.param(None, (), id="broadcast"),
    pytest.param(SENDER, (), id="self"),
    pytest.param(None, ("--mention", TARGET, "--mention", OTHER), id="mentions-only"),
]


@pytest.mark.parametrize("to,extra", SHAPES)
@pytest.mark.parametrize("route", ["remote", "local"])
def test_c1_ack_delivers_and_wakes_nobody_on_both_routes(world, monkeypatch, capsys, route, to, extra):
    agent(world, TARGET)
    agent(world, OTHER)
    if route == "local":
        make_ready(world.spool_root, TARGET)
    r = send(world, monkeypatch, capsys, "--ack", *extra, to=to)
    assert r.code == 0, r.err
    assert r.out.splitlines()[0]  # the id is still the first stdout line
    assert posts(world) == [] and world.sidecar.pokes() == []
    assert "wake:" not in r.err
    # delivered exactly once: into the local spool, or into Angareion (the shape decides which)
    assert len(local_messages(world)) + len(world.calls()) == 1


def test_c1_ack_local_route_does_one_lookup_and_no_poke(world, monkeypatch, capsys):
    agent(world)
    make_ready(world.spool_root, TARGET)
    r = send(world, monkeypatch, capsys, "--ack")
    assert r.code == 0
    assert [q["method"] for q in world.sidecar.requests] == ["GET"]
    assert len(local_messages(world)) == 1 and world.calls() == []
    assert r.err == ""


# --- C-2: the refused combinations exit 1 before any write or poke --------------------

@pytest.mark.parametrize("extra", [("--interrupt",), ("--require-wake",)])
@pytest.mark.parametrize("route", ["remote", "local"])
def test_c2_ack_with_interrupt_or_require_wake_is_refused_before_anything(world, monkeypatch, capsys, route, extra):
    agent(world)
    if route == "local":
        make_ready(world.spool_root, TARGET)
    r = send(world, monkeypatch, capsys, "--ack", *extra)
    assert r.code == 1
    assert "--ack" in r.err
    assert r.out == ""
    assert world.calls() == [] and world.sidecar.requests == []
    assert local_files(world) == []


@pytest.mark.parametrize("route", ["remote", "local"])
def test_c2_ack_with_direct_is_refused_before_anything(world, monkeypatch, capsys, route, tmp_path):
    outbox = tmp_path / "direct-outbox"
    world.setenv("AICOMM_DIRECT_OUTBOX", str(outbox))
    agent(world)
    if route == "local":
        make_ready(world.spool_root, TARGET)
    r = send(world, monkeypatch, capsys, "--direct", "--ack")
    assert r.code == 1
    assert "--ack" in r.err
    assert world.calls() == [] and world.sidecar.requests == []
    assert not outbox.exists() or list(outbox.iterdir()) == []
    assert local_files(world) == []


def test_c2_ack_with_no_wake_is_allowed(world, monkeypatch, capsys):
    agent(world)
    r = send(world, monkeypatch, capsys, "--ack", "--no-wake")
    assert r.code == 0
    assert world.sidecar.requests == []
    assert ACK_ARG in world.calls()[0]["argv"]


# --- C-1 (F2): a local candidate that falls back to Angareion carries the marker once ----

@pytest.mark.parametrize("fallback", ["bad-sidecar-address", "publish-failed", "to-and-mention"])
def test_c1_a_local_fallback_to_angareion_carries_the_marker_exactly_once(world, monkeypatch, capsys, fallback):
    agent(world, TARGET)
    agent(world, OTHER)
    make_ready(world.spool_root, TARGET)
    if fallback == "bad-sidecar-address":
        world.setenv("AICOMM_SIDECAR", "http://example.com:8471")  # not loopback: the hook is refused
        to, extra = TARGET, ()
    elif fallback == "publish-failed":
        monkeypatch.setattr(spool, "publish", lambda *a, **k: spool.Publish(spool.PUBLISH_FAILED, ("disk full",)))
        to, extra = TARGET, ()
    else:
        to, extra = TARGET, ("--mention", OTHER)
    r = send(world, monkeypatch, capsys, "--ack", *extra, to=to)
    assert r.code == 0, r.err
    (call,) = world.calls()  # exactly one Angareion send
    assert call["argv"].count(ACK_ARG) == 1
    assert posts(world) == [] and world.sidecar.pokes() == []
    assert local_files(world) == []  # nothing was published locally on the fallback paths


# --- C-3: the marker is visible to every reader ------------------------------------------

def test_c3_remote_route_hands_angareion_the_ack_ref_exactly_once(world, monkeypatch, capsys):
    agent(world)
    r = send(world, monkeypatch, capsys, "--ack")
    assert r.code == 0
    argv = world.calls()[0]["argv"]
    assert argv.count(ACK_ARG) == 1
    assert argv[-2:] == [ACK_ARG, f"--body={ARG_BODY}"]  # the ack ref, then the body as the last token


def test_c3_local_message_carries_the_attachment_and_the_old_validator_accepts_it(world, monkeypatch, capsys):
    agent(world)
    make_ready(world.spool_root, TARGET)
    r = send(world, monkeypatch, capsys, "--ack")
    assert r.code == 0
    (path,) = local_files(world)
    data = json.loads(path.read_text(encoding="utf-8"))
    message = protocol.read_envelope(data)  # the unchanged spool validator: a ref attachment is fine
    assert message["attachments"] == [ACK_ATTACHMENT]
    assert message["datatype"] == "message"
    assert message["content"] == ARG_BODY
    assert r.out.splitlines()[0] == message["id"]


def test_c3_ack_keeps_the_ticket_and_refs_and_puts_the_marker_last(world, monkeypatch, capsys):
    agent(world)
    make_ready(world.spool_root, TARGET)
    r = send(world, monkeypatch, capsys, "--ack", "--ticket", "MyAiStorage#1087",
             "--ref", "pr=https://github.com/x/y/pull/1")
    assert r.code == 0
    (message,) = local_messages(world)
    assert message["attachments"] == [
        {"name": "ticket", "ref": "MyAiStorage#1087"},
        {"name": "pr", "ref": "https://github.com/x/y/pull/1"},
        ACK_ATTACHMENT,
    ]


def test_c3_format_message_shows_the_marker_for_a_local_message(world, monkeypatch, capsys):
    agent(world)
    make_ready(world.spool_root, TARGET)
    send(world, monkeypatch, capsys, "--ack")
    (message,) = local_messages(world)
    assert "  attachments: aicomm-ack (ref)\n" in protocol.format_message(message)


def test_c3_inbox_text_and_json_show_the_marker_on_the_local_route(world, monkeypatch, capsys):
    # One message per reader: an `inbox` run marks what it printed as read, so the second
    # reader would get nothing from the same message.
    agent(world)
    make_ready(world.spool_root, TARGET)
    first = send(world, monkeypatch, capsys, "--ack", body="第一則 " + ARG_BODY)
    assert first.code == 0
    first_id = first.out.splitlines()[0]
    world.setenv("ANGAREION_IDENTITY", TARGET)
    js = run_aicomm(["inbox", "--json"], monkeypatch, capsys)
    assert js.code == 0
    items = [item for item in json.loads(js.out) if item.get("id") == first_id]
    assert len(items) == 1
    assert items[0]["attachments"] == [ACK_ATTACHMENT]

    world.setenv("ANGAREION_IDENTITY", SENDER)
    second = send(world, monkeypatch, capsys, "--ack", body="第二則 " + ARG_BODY)
    assert second.code == 0
    world.setenv("ANGAREION_IDENTITY", TARGET)
    text = run_aicomm(["inbox"], monkeypatch, capsys)
    assert text.code == 0
    assert "attachments: aicomm-ack (ref)" in text.out and "第二則 " + ARG_BODY in text.out


# --- C-4: without --ack nothing changes -----------------------------------------------------

def test_c4_without_ack_the_angareion_argv_is_the_same_as_before(world, monkeypatch, capsys):
    agent(world)
    r = send(world, monkeypatch, capsys)
    assert r.code == 0
    assert world.calls()[0]["argv"] == ["send", "--channel=team-demo", f"--to={TARGET}", f"--body={ARG_BODY}"]
    assert len(world.sidecar.pokes()) == 1  # and a plain send still wakes its recipient


@pytest.mark.parametrize("route", ["remote", "local"])
def test_c4_no_wake_alone_adds_no_marker(world, monkeypatch, capsys, route):
    agent(world)
    if route == "local":
        make_ready(world.spool_root, TARGET)
    r = send(world, monkeypatch, capsys, "--no-wake")
    assert r.code == 0
    assert all(ACK_ARG not in c["argv"] for c in world.calls())
    assert all(m["attachments"] == [] for m in local_messages(world))


@pytest.mark.parametrize("route", ["remote", "local"])
def test_c4_ack_is_no_wake_plus_the_marker_and_nothing_else(world, monkeypatch, capsys, route):
    agent(world)
    if route == "local":
        make_ready(world.spool_root, TARGET)
    send(world, monkeypatch, capsys, "--no-wake")
    send(world, monkeypatch, capsys, "--ack")
    if route == "local":
        plain, acked = local_messages(world)
        assert plain["attachments"] == [] and acked["attachments"] == [ACK_ATTACHMENT]
        strip = ("id", "at", "attachments")
        assert {k: v for k, v in acked.items() if k not in strip} == \
            {k: v for k, v in plain.items() if k not in strip}
    else:
        plain, acked = (c["argv"] for c in world.calls())
        assert ACK_ARG not in plain and acked.count(ACK_ARG) == 1
        assert acked == plain[:-1] + [ACK_ARG, plain[-1]]  # the marker goes before the body
    assert posts(world) == []
    assert all(q["method"] == "GET" for q in world.sidecar.requests)
