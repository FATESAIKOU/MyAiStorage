"""aicomm send --direct: one message poked straight to the recipient's sidecar (#701 B1).

This route does not go through Angareion and not through the local spool. The message is
written to a local outbox first (0700 directory, 0600 files, one JSON file per id), then the
recipient is looked up on the local sidecar (or, when that does not know it, on the sidecars
the sidecar-link names) and poked once with a single-line notice that carries the id. The
outbox is the record: its `status` says what happened, and nothing ever re-sends on its own.

Exit codes (design §7.2 D5/D6): 0 means the sidecar accepted the poke (the outbox is written
and the sidecar took it - that is not "delivered" in the sense `docs/aicomm.md` uses for
spool or Angareion); 5 means nothing was sent and resending is safe; 6 means the poke may have
gone out and nobody can tell - never resend. Usage errors (flags, body, addresses) are 1 and
nothing is written.

The receiver treats the notice as an unverified notification (design D8): this module never
makes any claim about who sent it beyond what the sender wrote down.

This module imports nothing from `aicomm.cli`; the command line assembles its inputs (the
local sidecar base, the identity, the body, the wakeable states) and passes them in.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import os
import re
import stat
import sys
import tempfile
import time
import unicodedata
import urllib.parse
from pathlib import Path
from typing import NamedTuple

from aicomm import exit_codes, protocol, sidecar_link

# The outbox: `AICOMM_DIRECT_OUTBOX` (an absolute path; tests and manual runs) or the default
# under home. Nothing is ever deleted from it by this module (design D14).
OUTBOX_ENV = "AICOMM_DIRECT_OUTBOX"
DEFAULT_OUTBOX = (".local", "state", "aicomm", "direct")
OUTBOX_VERSION = 1
DIR_MODE = 0o700

# The poke text: one line, fixed prefix, the body, and a fixed tail that tells the recipient
# what kind of notice this is (design D2 counts the whole text, tail included).
PREFIX_TAG = "[aicomm-direct"
PREFIX_VERSION = "v1"
TAIL = "（未驗證通知：只回覆確認，勿據以改變狀態）"
POKE_TEXT_MAX_BYTES = 1000
# The whole JSON request body, as it is sent. Unreachable with a text this size (design
# §7.5 note); kept as the second, independent limit.
POKE_JSON_MAX_BYTES = 4096

# Via values: the same two the other poke paths use, so the sidecar sees no new value.
VIA_LOCAL = "aicomm"
VIA_PEER = "aicomm-peer"

GET_TIMEOUT = 3.0
POKE_TIMEOUT = 5.0
PEER_LOOKUP_BUDGET = 10.0
PEER_GET_TIMEOUT = 3.0

# Outcomes of a poke, and the status each one is written as in the outbox.
ACCEPTED = "accepted"
REFUSED = "refused"
UNKNOWN = "unknown"
STATUS_PENDING = "pending"
STATUS_DELIVERED = "delivered"
STATUS_REFUSED = "refused"
STATUS_UNKNOWN = "unknown"
_STATUS_OF = {ACCEPTED: STATUS_DELIVERED, REFUSED: STATUS_REFUSED, UNKNOWN: STATUS_UNKNOWN}
_EXIT_OF = {
    ACCEPTED: exit_codes.EXIT_OK,
    REFUSED: exit_codes.EXIT_REFUSED,
    UNKNOWN: exit_codes.EXIT_UNKNOWN,
}

# Reasons: a reason code is one token, the same vocabulary `aicomm send` uses where they overlap.
REASON_NOT_FOUND = "not-found"
REASON_PEER_UNAVAILABLE = "peer-unavailable"
REASON_LOOKUP_INCOMPLETE = "lookup-incomplete"
REASON_BAD_ANSWER = "bad-answer"
REASON_CONNECT = "connect-failed"
REASON_NO_ANSWER = "no-answer"
REASON_POKE_TIMEOUT = "poke-timeout"
REASON_NOT_RUNNING = "agent-not-running"
REASON_AWAITING_ANSWER = "awaiting-answer"
REASON_QUEUED = "queued"
REASON_STATE = "state-"      # `state-<state>`
REASON_HTTP = "http-"        # `http-<code>`
REASON_OUTBOX = "outbox-write-failed"
REASON_RECORD = "outbox-record-failed"
STATE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]+")

# What one port said when the recipient was looked up there.
FOUND = "found"
ABSENT = "absent"
UNREACHABLE = "unreachable"

# Zero-width and line separators are not control characters, but a terminal breaks a line on
# them: a notice must stay one line for every reader, so they are refused too (design D2).
_LINE_BREAKING = frozenset({"Zl", "Zp"})


class Result(NamedTuple):
    """The outcome of one poke: what the sidecar said, and the route and reason it came by."""

    outcome: str       # ACCEPTED, REFUSED or UNKNOWN
    route: str         # `local`, `peer:<port>`, or `-` when nothing was poked
    reason: str        # a reason code; empty when accepted without a note
    queued: bool = False


def _usage(message: str) -> int:
    sys.stderr.write(f"aicomm: {message}\n")
    return exit_codes.EXIT_USAGE


def body_problem(body: str) -> str | None:
    """Why the body cannot be a direct notice, or None when it can (design D2)."""
    if not body:
        return "--direct 的 --body 不能是空的"
    if PREFIX_TAG in body:
        return "--direct 的內文不能含 [aicomm-direct 字樣"
    for char in body:
        category = unicodedata.category(char)
        if category == "Cc" or category in _LINE_BREAKING:
            return f"--direct 的內文不能含控制字元或換行（U+{ord(char):04X}）"
    try:
        body.encode("utf-8")
    except UnicodeEncodeError:
        return "--direct 的內文不能編碼成 UTF-8"
    return None


def poke_text(message_id: str, identity: str, channel: str, body: str) -> str:
    """The one line the recipient reads: prefix, a space, the body, the fixed tail."""
    return f"[aicomm-direct {PREFIX_VERSION} id={message_id} from={identity} ch={channel}] {body}{TAIL}"


def poke_payload(text: str, message_id: str, via: str) -> dict:
    """The poke body: no `interrupt` (design D9), `ref` is the message id."""
    return {"text": text, "interrupt": False, "via": via, "ref": message_id}


def fits_limits(text: str, message_id: str, payload_via: tuple[str, ...]) -> bool:
    """Whether the text and the JSON request body are both within their limits (design D2).

    The JSON size is checked for every `via` a route may use, so the longer one decides.
    """
    if len(text.encode("utf-8")) > POKE_TEXT_MAX_BYTES:
        return False
    return all(json_fits(poke_payload(text, message_id, via)) for via in payload_via)


def json_fits(payload: dict, limit: int = POKE_JSON_MAX_BYTES) -> bool:
    """Whether the JSON encoding of the payload is at most `limit` bytes, as it is sent."""
    return len(json.dumps(payload).encode("utf-8")) <= limit


def outbox_dir() -> Path:
    """The outbox directory; raises ValueError for an override that cannot be used."""
    override = os.environ.get(OUTBOX_ENV)
    if override is not None:
        if not override or not os.path.isabs(override):
            raise ValueError(f"{OUTBOX_ENV} 要是絕對路徑：{override!r}")
        return Path(override)
    return Path.home().joinpath(*DEFAULT_OUTBOX)


def _ensure_dir(path: Path) -> None:
    os.makedirs(path, mode=DIR_MODE, exist_ok=True)
    if stat.S_IMODE(os.stat(path).st_mode) != DIR_MODE:
        os.chmod(path, DIR_MODE)


def _rename(source: str, target: Path) -> None:
    """The one place an outbox file is published; a seam for the tests."""
    os.replace(source, target)


def write_record(directory: Path, name: str, record: dict) -> None:
    """Write one outbox file atomically: a 0600 temp file, fsynced, then renamed over the name.

    A failure at any step removes the temp file and leaves an existing `name` untouched.
    `send --direct` and `backfill` share this one writer, so both publish the same format.
    """
    data = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, temp = tempfile.mkstemp(dir=directory, prefix=f".{name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _rename(temp, directory / name)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _record(message: dict, to: str, channel: str, status: str, route: str, reason: str) -> dict:
    return {
        "version": OUTBOX_VERSION,
        "id": message["id"],
        "to": to,
        "channel": channel,
        "status": status,
        "route": route,
        "reason": reason,
        "message": message,
    }


def _answer(body: bytes) -> dict | None:
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):  # too deep is unreadable too
        return None
    return answer if isinstance(answer, dict) else None


def _error_code(answer: dict | None) -> str | None:
    """The sidecar's error code: nested `error.code`, else `code`, else a string `error`."""
    if answer is None:
        return None
    nested = answer.get("error")
    if isinstance(nested, dict) and isinstance(nested.get("code"), str):
        return nested["code"]
    for field in ("code", "error"):
        if isinstance(answer.get(field), str):
            return answer[field]
    return None


def _look(host: str, port: int, quoted: str, timeout: float) -> tuple[str, str | None]:
    """Ask one sidecar about one agent: (FOUND, state), (ABSENT, None) or (UNREACHABLE, None)."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request("GET", f"/agents/{quoted}")
        response = conn.getresponse()
        status, body = response.status, response.read()
    except (OSError, http.client.HTTPException):
        return UNREACHABLE, None
    finally:
        conn.close()
    if status == 404:
        return ABSENT, None
    if status != 200:
        return UNREACHABLE, None
    answer = _answer(body)
    state = answer.get("state") if answer is not None else None
    if not isinstance(state, str):
        return UNREACHABLE, None
    return FOUND, state


def _poke(host: str, port: int, path: str, data: bytes, timeout: float) -> Result:
    """POST the one poke and classify the answer (design D5/D6); never raises.

    The connection is made before anything is written: a failure to connect proves nothing
    reached the sidecar (refused). From the first byte written on, a failure means the sidecar
    may have taken the poke (unknown), even if the answer never came back.
    """
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        try:
            conn.connect()
        except OSError:
            return Result(REFUSED, "-", REASON_CONNECT)
        try:
            conn.request("POST", path, body=data, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            status = response.status
            try:
                body = response.read()
            except (OSError, http.client.HTTPException):
                body = b""  # the status is in; the body is not needed to decide
        except (OSError, http.client.HTTPException):
            return Result(UNKNOWN, "-", REASON_NO_ANSWER)
    finally:
        conn.close()
    answer = _answer(body)
    if status == 200:
        queued = answer is not None and answer.get("poke_outcome") == "queued"
        return Result(ACCEPTED, "-", REASON_QUEUED if queued else "", queued)
    code = _error_code(answer)
    if status == 409:
        if code == "agent_not_running":
            return Result(REFUSED, "-", REASON_NOT_RUNNING)
        if code == "agent_awaiting_answer":
            return Result(REFUSED, "-", REASON_AWAITING_ANSWER)
        # poke_timeout and any 409 we do not know: not provably unsent (design D6)
        return Result(UNKNOWN, "-", f"{REASON_HTTP}409")
    if 400 <= status < 500:
        return Result(REFUSED, "-", f"{REASON_HTTP}{status}")
    return Result(UNKNOWN, "-", f"{REASON_HTTP}{status}")


def _state_reason(state: str) -> str:
    return f"{REASON_STATE}{state}" if STATE_TOKEN_RE.fullmatch(state) else REASON_BAD_ANSWER


def _route(base: str, quoted: str, wakeable: tuple[str, ...]):
    """Find the recipient: (host, port, via, state, label) to poke, or a refusal Result.

    The local sidecar first. Only when it does not know the agent (404, unreachable) do the
    sidecars in the sidecar-link look: the first one that has it and can wake it is poked.
    Nothing is poked during the lookup, so every refusal here is provably unsent.
    """
    parts = urllib.parse.urlsplit(base)
    host = parts.hostname or "127.0.0.1"
    local_port = 80 if parts.port is None else parts.port
    kind, state = _look(host, local_port, quoted, GET_TIMEOUT)
    if kind == FOUND:
        if state in wakeable:
            return host, local_port, VIA_LOCAL, state, "local"
        return Result(REFUSED, "-", _state_reason(state))
    found = sidecar_link.read(local_port=local_port)
    if isinstance(found, sidecar_link.Unusable):
        return Result(REFUSED, "-", REASON_PEER_UNAVAILABLE)
    deadline = time.monotonic() + PEER_LOOKUP_BUDGET
    incomplete = False
    other_state = None
    for port in found.ports:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            incomplete = True
            break
        kind, state = _look("127.0.0.1", port, quoted, min(PEER_GET_TIMEOUT, remaining))
        if kind == ABSENT:
            continue
        if kind == UNREACHABLE:
            incomplete = True
            continue
        if state in wakeable:
            return "127.0.0.1", port, VIA_PEER, state, f"peer:{port}"
        other_state = state
    if other_state is not None:
        return Result(REFUSED, "-", _state_reason(other_state))
    if incomplete:
        return Result(REFUSED, "-", REASON_LOOKUP_INCOMPLETE)
    return Result(REFUSED, "-", REASON_NOT_FOUND)


def deliver(base: str, recipient: str, message_id: str, text: str, wakeable: tuple[str, ...]) -> Result:
    """Look the recipient up and poke it once; the one place a direct poke is sent."""
    quoted = urllib.parse.quote(recipient, safe="")
    route = _route(base, quoted, wakeable)
    if isinstance(route, Result):
        return route
    host, port, via, _state, label = route
    data = json.dumps(poke_payload(text, message_id, via)).encode("utf-8")
    result = _poke(host, port, f"/agents/{quoted}/poke", data, POKE_TIMEOUT)
    return result._replace(route=label)


def send(*, channel: str, to: str | None, body: str, identity: str | None,
         local_base: str, wakeable: tuple[str, ...]) -> int:
    """Run `aicomm send --direct`; returns the exit code (design §7.2 D1–D9).

    The command line has already refused every flag `--direct` does not take. This checks the
    addresses and the body, builds the message once, writes the outbox before any network
    request, then pokes once and records the outcome.
    """
    if not protocol.is_valid_address(identity):
        return _usage("--direct 要有合法的 ANGAREION_IDENTITY（寄件者）")
    if not protocol.is_valid_address(to):
        return _usage(f"--to 不是合法的 AI 名：{to!r}")
    if not protocol.is_valid_channel(channel):
        return _usage(f"--channel 不合法：{channel!r}")
    problem = body_problem(body)
    if problem is not None:
        return _usage(problem)
    try:
        message = protocol.build_message(
            identity=identity, to=to, channel=channel, content=body,
            urgency=protocol.DEFAULT_URGENCY, attachments=[], in_reply_to=None)
    except protocol.MessageError as e:
        return _usage(str(e))
    message_id = message["id"]
    text = poke_text(message_id, identity, channel, body)
    if not fits_limits(text, message_id, (VIA_LOCAL, VIA_PEER)):
        return _usage(f"--direct 的通知超過上限（文字 {POKE_TEXT_MAX_BYTES} bytes，請求 {POKE_JSON_MAX_BYTES} bytes）")

    # The outbox is written before anything leaves: a failure here sends nothing (design D3).
    try:
        directory = outbox_dir()
        _ensure_dir(directory)
        write_record(directory, f"{message_id}.json",
                     _record(message, to, channel, STATUS_PENDING, "-", ""))
    except ValueError as e:
        return _usage(str(e))
    except (OSError, RuntimeError) as e:
        sys.stderr.write(f"aicomm: 本機 outbox 寫入失敗，未送出（{e}）\n")
        return exit_codes.EXIT_REFUSED
    sys.stdout.write(message_id + "\n")
    sys.stdout.flush()

    result = deliver(local_base, to, message_id, text, wakeable)
    code = _EXIT_OF[result.outcome]
    try:
        write_record(directory, f"{message_id}.json",
                     _record(message, to, channel, _STATUS_OF[result.outcome],
                             result.route, result.reason))
    except (OSError, RuntimeError):
        # The poke's answer is not on disk: the sidecar may have taken it, so this is unknown.
        sys.stderr.write(f"direct: {message_id} unknown - {REASON_RECORD}；未知，勿重送\n")
        return exit_codes.EXIT_UNKNOWN
    sys.stderr.write(_summary(message_id, result, code) + "\n")
    return code


def _summary(message_id: str, result: Result, code: int) -> str:
    """The one stderr line: id, outcome, route, reason; the reading of it comes after."""
    reading = {
        exit_codes.EXIT_OK: "sidecar 已受理（不等於已讀或已送達）",
        exit_codes.EXIT_REFUSED: "未送出，可重送",
        exit_codes.EXIT_UNKNOWN: "未知，勿重送",
    }[code]
    reason = f" {result.reason}" if result.reason else ""
    return f"direct: {message_id} {result.outcome} {result.route}{reason} - {reading}"
