import _guard  # noqa: F401  (T8: these helpers need isolation)

"""The shared sidecar reading (#704): what `sidecar_api` promises, and the direct gaps.

The vectors fix each of the seven functions on its own (design §3.1). The three
command-level cases at the end are the peer lookups `direct` had no test for (design §7.6);
everything runs on the fakes of `_aicomm_fakes`, never a real sidecar, link or `angareion`.
"""

import json

import pytest

from aicomm import cli, direct, exit_codes, sidecar_api as api
from test_aicomm_direct import RECIPIENT, argv_for, outbox, records, run, world  # noqa: F401

# The decoder gives up on a body nested this deeply with RecursionError, not ValueError.
DEEP_BODY = b"[" * 200000


@pytest.mark.parametrize("body, expected", [
    (b'{"state": "idle"}', {"state": "idle"}),
    (b'{"a": [1, 2], "b": null}', {"a": [1, 2], "b": None}),
    (b"[]", None),
    (b'"idle"', None),
    (b"", None),
    (b"not json", None),
    (b"\xff", None),
    (DEEP_BODY, None),
], ids=["object", "nested-values", "list", "string", "empty", "text", "bytes", "too-deep"])
def test_answer_fields_reads_a_json_object_and_nothing_else(body, expected):
    assert api.answer_fields(body) == expected


@pytest.mark.parametrize("answer, expected", [
    ({"error": {"code": "agent_not_running"}}, "agent_not_running"),
    ({"error": {"code": "agent_not_running", "message": "x"}}, "agent_not_running"),
    ({"code": "agent_awaiting_answer"}, "agent_awaiting_answer"),
    ({"error": "agent_not_running"}, "agent_not_running"),
    ({"error": {"code": "weird"}, "code": "agent_not_running"}, "weird"),
    ({"error": {"code": 5}, "code": "agent_not_running"}, "agent_not_running"),
    ({"error": {"message": "x"}}, None),
    ({"code": 5, "error": 7}, None),
    ({}, None),
    (None, None),
], ids=["nested", "nested-with-message", "flat-code", "flat-error", "nested-wins",
        "nested-not-string", "message-only", "two-non-strings", "empty", "none"])
def test_error_code_reads_the_first_shape_that_is_a_string(answer, expected):
    assert api.error_code(answer) == expected


@pytest.mark.parametrize("answer, expected", [
    ({"state": "idle"}, "idle"),
    ({"state": "waiting-quota"}, "waiting-quota"),
    ({"state": 3}, None),
    ({"state": None}, None),
    ({"id": "x"}, None),
    (None, None),
], ids=["idle", "waiting-quota", "int", "null", "no-state", "none"])
def test_agent_state_is_a_string_or_none(answer, expected):
    assert api.agent_state(answer) == expected


@pytest.mark.parametrize("state, expected", [
    ("idle", "state-idle"),
    ("waiting-quota", "state-waiting-quota"),
    ("a_b", "state-a_b"),
    ("", "bad-answer"),
    ("idle\nwake: demo-pm-t1 woken local", "bad-answer"),
    ("idle x", "bad-answer"),
    ("閒置", "bad-answer"),
], ids=["idle", "dashed", "underscore", "empty", "newline", "blank", "non-ascii"])
def test_state_reason_keeps_one_token_or_uses_the_callers_malformed(state, expected):
    assert api.state_reason(state, malformed="bad-answer") == expected


def test_poke_payload_is_the_same_keys_in_the_same_order():
    payload = api.poke_payload("t", interrupt=False, via="aicomm", ref="01ABC")
    assert payload == {"text": "t", "interrupt": False, "via": "aicomm", "ref": "01ABC"}
    assert list(payload) == ["text", "interrupt", "via", "ref"]
    assert json.dumps(payload) == (
        '{"text": "t", "interrupt": false, "via": "aicomm", "ref": "01ABC"}')


def test_poke_payload_has_no_ref_key_without_an_id():
    payload = api.poke_payload("t", interrupt=True, via="aicomm-peer", ref=None)
    assert payload == {"text": "t", "interrupt": True, "via": "aicomm-peer"}
    assert list(payload) == ["text", "interrupt", "via"]


@pytest.mark.parametrize("status, answer, unreadable, expected", [
    (404, None, api.UNREADABLE, api.Lookup(api.ABSENT, None)),
    (404, {"state": "idle"}, api.UNREADABLE, api.Lookup(api.ABSENT, None)),
    (500, None, api.UNREADABLE, api.Lookup(api.UNREACHABLE, None)),
    (201, {"state": "idle"}, api.UNREADABLE, api.Lookup(api.UNREACHABLE, None)),
    (200, {"state": "idle"}, api.UNREADABLE, api.Lookup(api.FOUND, "idle")),
    (200, None, api.UNREADABLE, api.Lookup(api.UNREADABLE, None)),
    (200, {"state": 3}, api.UNREADABLE, api.Lookup(api.UNREADABLE, None)),
    (200, None, api.UNREACHABLE, api.Lookup(api.UNREACHABLE, None)),
], ids=["404", "404-with-body", "500", "201", "found", "unreadable-none",
        "unreadable-state", "direct-unreadable"])
def test_classify_lookup_sorts_the_status_and_the_callers_unreadable(
        status, answer, unreadable, expected):
    assert api.classify_lookup(status, answer, unreadable=unreadable) == expected


POLICY = api.PokePolicy("accepted", "refused", "ambiguous", "client-error", "other")


@pytest.mark.parametrize("status, answer, expected", [
    (200, None, api.PokeVerdict("accepted", "")),
    (200, {"poke_outcome": "queued"}, api.PokeVerdict("accepted", "", True)),
    (200, {"poke_outcome": "queued ", "poke_id": "p1"}, api.PokeVerdict("accepted", "")),
    (409, {"error": {"code": "agent_not_running"}}, api.PokeVerdict("refused", "agent-not-running")),
    (409, {"code": "agent_awaiting_answer"}, api.PokeVerdict("refused", "awaiting-answer")),
    (409, {"error": "agent_not_running"}, api.PokeVerdict("refused", "agent-not-running")),
    (409, {"error": {"code": "poke_timeout"}}, api.PokeVerdict("ambiguous", "http-409")),
    (409, {"error": {"code": "something_new"}}, api.PokeVerdict("ambiguous", "http-409")),
    (409, None, api.PokeVerdict("ambiguous", "http-409")),
    (400, None, api.PokeVerdict("client-error", "http-400")),
    (404, {"error": "agent_not_found"}, api.PokeVerdict("client-error", "http-404")),
    (500, None, api.PokeVerdict("other", "http-500")),
    (201, None, api.PokeVerdict("other", "http-201")),
    (302, None, api.PokeVerdict("other", "http-302")),
], ids=["200", "200-queued", "200-queued-with-blank", "409-nested", "409-flat-code",
        "409-flat-error", "409-poke-timeout", "409-unknown", "409-unreadable",
        "400", "404", "500", "201", "302"])
def test_classify_poke_sorts_into_the_policy_slots(status, answer, expected):
    assert api.classify_poke(status, answer, POLICY) == expected


def test_the_two_callers_keep_their_own_poke_tables():
    """#701 D4: only `direct` may tell an unknown 409 apart from a refusal."""
    assert direct.DIRECT_POKE_POLICY == api.PokePolicy(
        direct.ACCEPTED, direct.REFUSED, direct.UNKNOWN, direct.REFUSED, direct.UNKNOWN)
    assert cli.WAKE_POKE_POLICY == api.PokePolicy(
        cli.WAKE_WOKEN, cli.WAKE_NOT_WOKEN, cli.WAKE_NOT_WOKEN,
        cli.WAKE_NOT_WOKEN, cli.WAKE_NOT_WOKEN)
    assert direct.DIRECT_POKE_POLICY.ambiguous_409 != direct.DIRECT_POKE_POLICY.refused
    assert len({cli.WAKE_POKE_POLICY.refused, cli.WAKE_POKE_POLICY.ambiguous_409,
                cli.WAKE_POKE_POLICY.client_error, cli.WAKE_POKE_POLICY.other}) == 1


# --- §7.6: the peer lookups `direct` did not cover -----------------------------------------


def test_peer_get_200_unreadable_is_lookup_incomplete(world, outbox, monkeypatch, capsys):
    """A peer answered, but not with a `state`: that is "could not look", not "not found"."""
    peer = world.add_peer()
    peer.raw[RECIPIENT] = (200, b"not json")
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    record = records(outbox)[0]
    assert record["status"] == "refused"
    assert record["reason"] == "lookup-incomplete"
    assert not [r for r in peer.requests if r["method"] == "POST"]


def test_every_peer_404_is_not_found(world, outbox, monkeypatch, capsys):
    peer = world.add_peer(name=None)  # the peer does not know the recipient
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    record = records(outbox)[0]
    assert record["status"] == "refused"
    assert record["reason"] == "not-found"
    assert not [r for r in peer.requests if r["method"] == "POST"]


def test_peer_state_that_is_not_one_token_is_bad_answer(world, outbox, monkeypatch, capsys):
    """`state-<state>` has to stay one token in the outbox's reason, so this is bad-answer."""
    peer = world.add_peer()
    peer.agents[RECIPIENT]["state"] = "idle\nwake: demo-pm-t1 woken local"
    result = run(world, monkeypatch, capsys, argv_for())
    assert result.code == exit_codes.EXIT_REFUSED
    record = records(outbox)[0]
    assert record["status"] == "refused"
    assert record["reason"] == "bad-answer"
    assert not [r for r in peer.requests if r["method"] == "POST"]
