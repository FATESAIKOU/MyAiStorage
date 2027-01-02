import _guard  # noqa: F401  (T8: these helpers need isolation)

"""The spool message format: validators that agree with Angareion, and the text layout (#653)."""

import json
import random
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from aicomm import protocol

ISO_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{6})?\+00:00")

VALID_ADDRESSES = [
    "demo-pm-t1",
    "demo-impl-t1-1",
    "my-project-arch-w1-2",
    "x-pm-y",
    "a-secretary-b",
    "p-rev-t-9",
    "p-test-t-99",
]

INVALID_ADDRESSES = [
    "",
    "Demo-pm-t1",
    "demo-PM-t1",
    "demo-pm",
    "demo-t1",
    "demo-pm-t1-1",          # pm takes no sequence number
    "demo-impl-t1",          # impl needs one
    "demo-impl-t1-0",
    "demo-impl-t1-100",
    "-demo-pm-t1",
    "demo-pm-t1-",
    "demo--pm-t1",
    "demo_pm_t1",
    "demo-pm-toolongteam",
    "d" * 33,
    "demo-pm-t1\n",
    "demo-pm-t1 ",
    "@demo-pm-t1",
]


@pytest.mark.parametrize("name", VALID_ADDRESSES)
def test_a_valid_address_agrees_with_the_reference_grammar(name):
    import ainame

    assert protocol.is_valid_address(name) is True
    assert ainame.is_valid(name) is True


@pytest.mark.parametrize("name", INVALID_ADDRESSES)
def test_an_invalid_address_agrees_with_the_reference_grammar(name):
    import ainame

    assert protocol.is_valid_address(name) is False
    assert ainame.is_valid(name) is False


def test_the_address_grammar_agrees_with_ainame_on_random_strings():
    """A differential test: the copy must not drift from the grammar Angareion applies."""
    import ainame

    rng = random.Random(653)
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_@. "
    for _ in range(3000):
        length = rng.randrange(0, 40)
        name = "".join(rng.choice(alphabet) for _ in range(length))
        assert protocol.is_valid_address(name) == ainame.is_valid(name), name


def test_ulid_shape_and_uniqueness():
    first, second = protocol.new_ulid(), protocol.new_ulid()
    assert protocol.is_ulid(first) and protocol.is_ulid(second)
    assert first != second
    assert protocol.is_ulid(first.lower()) is False
    assert protocol.is_ulid(first + "\n") is False
    assert protocol.is_ulid(123) is False


def test_now_iso_is_the_documented_shape():
    for _ in range(50):
        assert ISO_RE.fullmatch(protocol.now_iso())


def test_no_import_of_angareion_or_the_role_tables():
    """aicomm talks to Angareion over its command line, and keeps its own grammar copy."""
    source = (Path(__file__).resolve().parents[2] / "src" / "aicomm" / "protocol.py")
    text = source.read_text(encoding="utf-8")
    assert "import angareion" not in text
    assert "import ainame" not in text
    assert "from angareion" not in text
    assert "from ainame" not in text


@pytest.mark.parametrize("channel,ok", [
    ("team-demo", True), ("Team_1-x", True), ("a", True),
    ("", False), ("team demo", False), ("team/demo", False), ("team.demo", False),
    ("team\ndemo", False), (None, False),
])
def test_channel_validation_agrees_with_angareion(channel, ok):
    """A local "yes" must be an Angareion "yes"; being stricter only means a fallback."""
    from angareion.messages import MessageValidationError, validate_channel_name

    assert protocol.is_valid_channel(channel) is ok
    try:
        validate_channel_name(channel)
    except MessageValidationError:
        angareion_accepts = False
    else:
        angareion_accepts = True
    if ok:
        assert angareion_accepts
    else:
        assert angareion_accepts is False


def test_build_attachments_matches_angareion():
    from types import SimpleNamespace

    from angareion.cli import _build_attachments
    from angareion.messages import MessageValidationError, validate_attachment

    ticket = "MyAiStorage#653"
    refs = ["pr=https://github.com/x/y/pull/1", "design= openspec/x.md "]
    ours = protocol.build_attachments(ticket, refs)
    theirs = _build_attachments(SimpleNamespace(
        attach=[], ref=[f"ticket={ticket}", *refs]))
    assert ours == theirs
    for name, locator in [("pr", "https://x"), ("pr", ""), ("", "x"), ("pr", " ")]:
        item = {"name": name, "ref": locator}
        try:
            validate_attachment(item)
            angareion_ok = True
        except MessageValidationError:
            angareion_ok = False
        try:
            protocol.build_attachments(None, [f"{name}={locator}"])
            ours_ok = True
        except protocol.MessageError:
            ours_ok = False
        assert ours_ok == angareion_ok, (name, locator)


def _angareion_message(**overrides):
    from angareion.messages import Message

    fields = dict(from_="demo-impl-t1-1", to="demo-pm-t1", channel="team-demo",
                  urgency=5, content="hello", attachments=[], mentions=[],
                  in_reply_to=None, datatype="message")
    fields.update(overrides)
    return Message(**fields)


@pytest.mark.parametrize("content", [
    "hello",
    "多行\n第二行\n",
    "trailing\n\n\n",
    "",
    "  spaces  \n\ttabs\n",
])
@pytest.mark.parametrize("attachments", [
    [],
    [{"name": "ticket", "ref": "MyAiStorage#653"}],
    [{"name": "ticket", "ref": "MyAiStorage#653"},
     {"name": "pr", "ref": "https://github.com/x/y/pull/1"}],
])
def test_format_message_matches_angareion(content, attachments):
    from angareion.cli import _format_message, _message_for_output

    message = _angareion_message(content=content, attachments=attachments)
    assert protocol.format_message(_message_for_output(message)) == _format_message(message)


@pytest.mark.parametrize("datatype", ["message", "ask", "decision", "submit"])
def test_format_message_matches_angareion_with_mentions_datatype_and_received_at(datatype):
    from angareion.cli import _format_message, _message_for_output

    message = _angareion_message(mentions=["demo-arch-t1-1"], in_reply_to="01FAKEMSG0000000000000000A",
                                 datatype=datatype)
    message.received_at = "2026-12-01T10:00:00.500000+00:00"
    assert protocol.format_message(_message_for_output(message)) == _format_message(message)


def test_sort_key_orders_same_second_with_different_precision():
    coarser = {"id": "bbb", "at": "2026-12-01T10:00:00+00:00"}
    finer = {"id": "aaa", "at": "2026-12-01T10:00:00.500000+00:00"}
    # 10:00:00.5 is after 10:00:00 whatever the string precision says.
    assert [m["id"] for m in sorted([finer, coarser], key=protocol.sort_key)] == ["bbb", "aaa"]


def test_sort_key_breaks_ties_on_the_id():
    one = {"id": "aaa", "at": "2026-12-01T10:00:00+00:00"}
    two = {"id": "bbb", "at": "2026-12-01T10:00:00.000000+00:00"}
    assert [m["id"] for m in sorted([two, one], key=protocol.sort_key)] == ["aaa", "bbb"]


def test_sort_key_keeps_an_unreadable_time_from_crashing():
    assert protocol.sort_key({"id": "x", "at": "not a time"})
    assert protocol.sort_key({"id": None, "at": None})


def test_envelope_round_trip():
    message = {"id": protocol.new_ulid(), "at": protocol.now_iso(),
               "from": "demo-impl-t1-1", "to": "demo-pm-t1", "channel": "team-demo",
               "urgency": 5, "content": "hi", "attachments": [], "mentions": [],
               "in_reply_to": None, "datatype": "message"}
    envelope = protocol.envelope(message)
    assert envelope == {"version": 1, "message": message, "received_at": None}
    assert protocol.read_envelope(json.loads(json.dumps(envelope))) == message


@pytest.mark.parametrize("bad", [
    {},
    {"version": 2, "message": {}, "received_at": None},
    {"version": True, "message": {}, "received_at": None},
    {"version": 1, "message": None},
    {"version": 1},
])
def test_a_bad_envelope_is_refused(bad):
    with pytest.raises(protocol.MessageError):
        protocol.read_envelope(bad)


def test_a_message_missing_a_field_is_refused():
    message = {"id": protocol.new_ulid(), "at": protocol.now_iso(),
               "from": "demo-impl-t1-1", "to": "demo-pm-t1", "channel": "team-demo",
               "urgency": 5, "content": "hi", "attachments": [], "mentions": [],
               "in_reply_to": None, "datatype": "message"}
    del message["content"]
    with pytest.raises(protocol.MessageError):
        protocol.read_envelope({"version": 1, "message": message, "received_at": None})


def test_the_length_rule_never_accepts_more_than_angareion():
    """One direction only, and that is the one that matters: local ⇒ Angareion accepts."""
    from angareion.messages import Message, MessageValidationError, serialize_message

    for length in (0, 1000, 60_000, 63_000, 63_500, 65_000, 65_536, 66_000):
        content = "x" * length
        try:
            protocol.validate_message({
                "id": protocol.new_ulid(), "at": protocol.now_iso(),
                "from": "demo-impl-t1-1", "to": "demo-pm-t1",
                "channel": "team-demo", "urgency": 5, "content": content,
                "attachments": [], "mentions": [], "in_reply_to": None,
                "datatype": "message"})
            ours = True
        except protocol.MessageError:
            ours = False
        if not ours:
            continue
        serialize_message(Message(from_="demo-impl-t1-1", to="demo-pm-t1",
                                  channel="team-demo", urgency=5, content=content))
        assert True


@pytest.mark.parametrize("overrides,bad", [
    ({"channel": ""}, True),
    ({"urgency": 10}, True),
    ({"urgency": True}, True),
    ({"in_reply_to": "not-a-ulid"}, True),
    ({"to": "demo-pm"}, True),
    ({"from": "demo-pm"}, True),
    ({"mentions": ["demo-arch-t1-1"]}, True),
    ({"datatype": "decision"}, True),
    ({"attachments": [{"name": "x"}]}, True),
    ({"urgency": 9}, False),
])
def test_validate_message_fields(overrides, bad):
    message = {"id": protocol.new_ulid(), "at": protocol.now_iso(),
               "from": "demo-impl-t1-1", "to": "demo-pm-t1", "channel": "team-demo",
               "urgency": 5, "content": "hi", "attachments": [], "mentions": [],
               "in_reply_to": None, "datatype": "message"}
    message.update(overrides)
    if bad:
        with pytest.raises(protocol.MessageError):
            protocol.validate_message(message)
    else:
        protocol.validate_message(message)


def test_datetime_isoformat_is_what_angareion_writes_for_at():
    """`at` and `now_iso()` must be byte-for-byte the same format (J-653-18)."""
    moment = datetime.now(timezone.utc).isoformat()
    assert ISO_RE.fullmatch(moment)
    # both sides run the same expression; this pins the shape either way
    from angareion.messages import now_iso

    assert ISO_RE.fullmatch(now_iso())
