"""The sidecar reading `aicomm` shares: what an answer is, and which class it is (#704).

`aicomm.cli` (every poke it sends) and `aicomm.direct` (`send --direct`) talk to the same two
sidecar endpoints - look one agent up, poke one agent - and each used to read the answers its
own way. This module is that reading, once: the JSON object, `error.code`, `state`, the
`state-<state>` token rule, the poke payload's fields, and the skeleton that sorts a status
into the class a caller names.

What it does not do is the callers' part: no connection, no timeout, no exit code, no
`wake:` line, no outbox, and no reading of the sidecar-link files. The two classification
tables stay apart on purpose (#701 D4): `PokePolicy` and `classify_lookup(unreadable=...)`
carry each caller's meanings in, so a new caller adds a policy, not a branch here.
Standard library only; nothing here imports another `aicomm` module.
"""

from __future__ import annotations

import json
import re
from typing import NamedTuple

# The two endpoints' shared vocabulary: the same `via` values every poke path uses, and the
# one `poke_outcome` value that says the poke waits for the recipient's next turn.
VIA_LOCAL = "aicomm"
VIA_PEER = "aicomm-peer"
QUEUED = "queued"

# Reason codes that cross this module's boundary; a code only one caller uses stays there.
REASON_NOT_FOUND = "not-found"
REASON_PEER_UNAVAILABLE = "peer-unavailable"
REASON_LOOKUP_INCOMPLETE = "lookup-incomplete"
REASON_BAD_ANSWER = "bad-answer"
REASON_AGENT_NOT_RUNNING = "agent-not-running"
REASON_AWAITING_ANSWER = "awaiting-answer"
REASON_STATE = "state-"      # prefix: `state-<state>`
REASON_HTTP = "http-"        # prefix: `http-<code>`
REASON_POKE_TIMEOUT = "poke-timeout"

# What a lookup found on one port. A 200 that cannot be read is the caller's own class
# (`UNREADABLE` for the cross-machine path, `UNREACHABLE` for `--direct`), passed in.
FOUND = "found"
ABSENT = "absent"
UNREADABLE = "unreadable"
UNREACHABLE = "unreachable"

# One recipient gets one line, so `state-<state>` must stay one token.
STATE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+")


class Lookup(NamedTuple):
    """One lookup's class and, when found, the state it read."""

    kind: str            # FOUND / ABSENT / UNREADABLE / UNREACHABLE / the caller's unreadable
    state: str | None


class PokePolicy(NamedTuple):
    """Where each status class lands, in the caller's own names (the tables differ, #701 D4)."""

    accepted: str        # 200
    refused: str         # 409 with a known refusal code
    ambiguous_409: str   # 409 that cannot be read or carries no known code
    client_error: str    # any other 4xx
    other: str           # 5xx, another 2xx, 3xx, a bad status


class PokeVerdict(NamedTuple):
    """A poke's class, its reason code (`""` when accepted), and whether it was queued."""

    kind: str
    reason: str
    queued: bool = False


def answer_fields(body: bytes) -> dict | None:
    """The top-level JSON object of an answer, or None when the body cannot be read.

    A body nested too deeply is as unreadable as one that is not JSON: the decoder gives up
    with `RecursionError` instead of `ValueError` (#412 / #420).
    """
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return answer if isinstance(answer, dict) else None


def error_code(answer: dict | None) -> str | None:
    """The first error code an answer spells: nested `error.code`, then `code`, then `error`.

    One body is one error, so the first of those that is a string settles it - a code we do
    not know does not fall through to a second shape (design D-7 / L-4).
    """
    if answer is None:
        return None
    nested = answer.get("error")
    if isinstance(nested, dict) and isinstance(nested.get("code"), str):
        return nested["code"]
    for field in ("code", "error"):
        value = answer.get(field)
        if isinstance(value, str):
            return value
    return None


def agent_state(answer: dict | None) -> str | None:
    """The `state` of a lookup answer when it is a string, else None."""
    state = answer.get("state") if answer is not None else None
    return state if isinstance(state, str) else None


def state_reason(state: str, *, malformed: str) -> str:
    """`state-<state>` when the state is one token, else the caller's `malformed` code."""
    return f"{REASON_STATE}{state}" if STATE_TOKEN_RE.fullmatch(state) else malformed


def poke_payload(text: str, *, interrupt: bool, via: str, ref: str | None) -> dict:
    """The poke body: `text`, `interrupt`, `via`, and `ref` only when there is an id.

    Nothing is validated or rewritten here; the caller guarantees the shapes (`direct`
    always has an id, `cli` only passes one it has already checked).
    """
    payload: dict = {"text": text, "interrupt": interrupt, "via": via}
    if ref is not None:
        payload["ref"] = ref
    return payload


def classify_lookup(status: int, answer: dict | None, *, unreadable: str) -> Lookup:
    """Sort a lookup's status and answer: found, absent, or this caller's unreadable class."""
    if status == 404:
        return Lookup(ABSENT, None)
    if status != 200:
        return Lookup(UNREACHABLE, None)
    state = agent_state(answer)
    if state is None:
        return Lookup(unreadable, None)
    return Lookup(FOUND, state)


def classify_poke(status: int, answer: dict | None, policy: PokePolicy) -> PokeVerdict:
    """Sort a poke's status and answer into the caller's slots (design §3.1).

    Only a known 409 refusal is unambiguously unsent; every other 409 (`poke_timeout`, a
    code we do not know, a body we cannot read) stays ambiguous, because the poke may have
    gone out (design D6).
    """
    if status == 200:
        queued = answer is not None and answer.get("poke_outcome") == QUEUED
        return PokeVerdict(policy.accepted, "", queued)
    code = error_code(answer)
    if status == 409:
        if code == "agent_not_running":
            return PokeVerdict(policy.refused, REASON_AGENT_NOT_RUNNING)
        if code == "agent_awaiting_answer":
            return PokeVerdict(policy.refused, REASON_AWAITING_ANSWER)
        return PokeVerdict(policy.ambiguous_409, f"{REASON_HTTP}409")
    if 400 <= status < 500:
        return PokeVerdict(policy.client_error, f"{REASON_HTTP}{status}")
    return PokeVerdict(policy.other, f"{REASON_HTTP}{status}")
