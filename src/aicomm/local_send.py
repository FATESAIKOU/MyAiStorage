"""aicomm send, the local route: publish into the recipient's spool, then poke it (#653).

`aicomm.cli` parses the command line and assembles the ports; this module owns what the
local route does: check every condition the route needs (one `--to`, no `--mention`, a
legal identity and message, the recipient's ready marker, the local sidecar saying the
recipient can take it), publish the message and - unless this is a no-wake or self send -
poke the recipient on the local sidecar. Nothing here looks at a peer sidecar, and nothing
here calls Angareion: anything short of every condition falls back to the caller.

The shared wake machinery (`_poke_body`, `_request`, `_Wake`, the poke answer's table and
its reason codes) stays in `cli`: it is one implementation the local and the cross-machine
paths share, so it arrives here through narrow ports. Standard output and standard error
are read when they are used; nothing here imports `cli`.
"""

from __future__ import annotations

import http.client
import sys
import urllib.error
import urllib.parse
from dataclasses import dataclass
from typing import Callable, NamedTuple, Protocol

from aicomm import exit_codes, protocol, spool

# What the local path says when the spool cannot tell whether the message was written:
# never resend (the message may already be there).
PUBLISH_UNKNOWN_LINE = "aicomm: 本機 spool 的發布結果未知，勿重送（訊息可能已寫入）。"


class WakeResult(Protocol):
    """One recipient's wake result, as far as this module reads it: the one `wake:` line.

    The real `cli._Wake` satisfies this; the line is spelled in one place, so a reason code
    or a record id here would be a second spelling to keep in step.
    """

    @property
    def line(self) -> str: ...


@dataclass(frozen=True)
class LocalSendOptions:
    to: str | None
    mention: list[str]
    channel: str
    body: str
    urgency: int | None
    ticket: str | None
    ref: list[str]
    in_reply_to: str | None
    no_wake: bool
    interrupt: bool


class LocalSendResult(NamedTuple):
    """What the local path did: delivered (with its exit code), or fall back to Angareion."""

    handled: bool
    code: int = exit_codes.EXIT_OK
    skip_wake: bool = False


@dataclass(frozen=True)
class LocalSendPorts:
    """What the CLI hands in, assembled on every run so a patched helper is the one used."""

    sidecar_base: Callable[[], str]  # may raise ValueError; reads the environment override
    request: Callable[[str, str, dict | None, float], tuple[int, bytes]]
    agent_state: Callable[[bytes], str | None]
    poke_local: Callable[[str, str, str, bool, str], WakeResult]
    unknown_wake: Callable[[str], WakeResult]
    get_timeout: float
    wakeable_states: tuple[str, ...]


def try_send(options: LocalSendOptions, identity: str | None,
             stdin_text: str | None, *, ports: LocalSendPorts) -> LocalSendResult:
    """Publish locally when every route condition holds; never raises.

    The conditions (design §3): one `--to` and no `--mention`; a legal identity and
    message; a valid ready marker for the recipient; the local sidecar answering that
    the recipient is `idle`/`running`; and a spool that takes the message. The `ready`
    marker is checked before the lookup, so a recipient that never opted in costs no
    request at all.
    """
    if options.to is None or options.mention:
        return LocalSendResult(False)
    if not protocol.is_valid_address(identity) or not protocol.is_valid_address(options.to):
        return LocalSendResult(False)
    try:
        message = _local_message(options, identity, stdin_text)
    except protocol.MessageError:
        return LocalSendResult(False)  # Angareion refuses it, with its own message and exit code
    root = spool.spool_root()
    if root is None or not spool.ready_is_valid(root, options.to):
        return LocalSendResult(False)

    try:
        base = ports.sidecar_base()
    except ValueError as e:
        # The local route is available and the hook is broken: deliver through Angareion
        # and poke nobody, instead of refusing a message the local path could have carried.
        sys.stderr.write(f"aicomm: {e}；改走 Angareion，本次不叫醒\n")
        return LocalSendResult(False, skip_wake=True)

    quoted = urllib.parse.quote(options.to, safe="")
    try:
        status, body = ports.request("GET", f"{base}/agents/{quoted}", None, ports.get_timeout)
    except (http.client.HTTPException, OSError, urllib.error.URLError):
        return LocalSendResult(False)
    if status != 200:
        return LocalSendResult(False)
    state = ports.agent_state(body)
    if state not in ports.wakeable_states:
        return LocalSendResult(False)

    try:
        published = spool.publish(root, options.to, message)
    except (spool.SpoolError, OSError):
        return LocalSendResult(False)  # nothing was delivered; Angareion takes the message
    if published.kind == spool.PUBLISH_FAILED:
        return LocalSendResult(False)
    for warning in published.warnings:
        sys.stderr.write(f"aicomm: {warning}\n")

    sys.stdout.write(message["id"] + "\n")
    sys.stdout.flush()
    if published.kind == spool.PUBLISH_UNKNOWN:
        sys.stderr.write(PUBLISH_UNKNOWN_LINE + "\n")
        return LocalSendResult(True, exit_codes.EXIT_OK)
    if options.no_wake or options.to == identity:
        return LocalSendResult(True, exit_codes.EXIT_OK)
    try:
        result = ports.poke_local(base, options.to, state, options.interrupt, message["id"])
    except Exception:  # noqa: BLE001 - the message is already delivered; only waking may fail
        result = ports.unknown_wake(options.to)
    sys.stderr.write(result.line + "\n")
    # The message is in the spool: waking cannot fail the send, and `--require-wake` does
    # not turn this into exit 4 (J-653-13) - a local message is never resent either way.
    return LocalSendResult(True, exit_codes.EXIT_OK)


def _local_message(options: LocalSendOptions, identity: str, stdin_text: str | None) -> dict:
    """The message the local path would publish; `protocol.MessageError` when it would not."""
    attachments = protocol.build_attachments(options.ticket, options.ref)
    return protocol.build_message(
        identity=identity,
        to=options.to,
        channel=options.channel,
        content=stdin_text if stdin_text is not None else options.body,
        urgency=protocol.DEFAULT_URGENCY if options.urgency is None else options.urgency,
        attachments=attachments,
        in_reply_to=options.in_reply_to,
    )
