"""The message format aicomm writes into the local spool, and the checks it owes Angareion.

The local-delivery path (#653 design §2/§3) publishes a message without `angareion send`,
so it has to write, by itself, the message Angareion would have written, and refuse the
same inputs Angareion would have refused. Everything in this module is standard library
only: `aicomm` never imports `angareion` (it runs the command) and must not depend on the
role/kind tables either. The routing decision lives in `cli` and looks only at
communication facts (does the sidecar know the recipient? is a ready marker there?); this
module only answers "is this value well formed".

The file format is frozen by the design (§2, version 1):

    spool/<identity>/messages/<ULID>.json =
        {"version": 1, "message": {...}, "received_at": null}

`message` has exactly the keys `angareion.messages.message_to_dict` writes, and `at` is
`datetime.now(timezone.utc).isoformat()` - byte for byte what `angareion`'s `now_iso()`
produces, which is why the two sources sort together.
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone

#: The spool file-format version this module writes and accepts (design §2).
SPOOL_VERSION = 1

#: `angareion`'s `MAX_MESSAGE_LENGTH`: the rendered message (front matter + content).
MAX_MESSAGE_LENGTH = 65536

#: A generous upper bound for the front matter aicomm writes. Anything whose content plus
#: this margin would cross the limit is left to Angareion, which measures the rendered
#: text exactly - the local path stays on the safe side of the limit (#653 design §3).
FRONT_MATTER_MARGIN = 2048

#: `angareion send`'s default when `--urgency` is omitted.
DEFAULT_URGENCY = 5

#: The only datatype aicomm sends; `angareion`'s default.
DEFAULT_DATATYPE = "message"

#: `send --ack` (#1087): the attachment that marks a message as "needs no action". It is one
#: ordinary `--ref` (name, locator), so every existing reader shows it by name; the name is
#: the one spelling, and #1088 reads the same marker.
ACK_NAME = "aicomm-ack"
#: The `--ref` form `send --ack` appends (`build_attachments` and `angareion send` both split
#: it at the first `=`): the name, then the locator `no-action`.
ACK_REF = f"{ACK_NAME}=no-action"

#: The keys of one message, in `angareion.messages.message_to_dict`'s order.
MESSAGE_KEYS = (
    "id", "at", "from", "to", "channel", "urgency", "content", "attachments",
    "mentions", "in_reply_to", "datatype",
)

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ULID_RE = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
_CHANNEL_RE = re.compile(r"[A-Za-z0-9_-]+")

# The AI-name grammar (`ainame`, MyPMO#80), copied here as data rather than imported: the
# spool contract needs to say "legal address" and `aicomm` depends on the standard library
# only. These words are a grammar, never a routing rule - `cli` does not branch on them.
ROLES = ("pm", "arch", "impl", "test", "rev", "secretary")
SINGLE_ROLES = ("pm", "secretary")
MAX_NAME_LEN = 32
TEAM_MAX_LEN = 8
_NAME_CHARS_RE = re.compile(r"[a-z0-9-]+")
_NAME_FIRST_RE = re.compile(r"[a-z]")
_TEAM_RE = re.compile(r"[a-z][a-z0-9]{0,%d}" % (TEAM_MAX_LEN - 1))
_SEQ_RE = re.compile(r"[1-9][0-9]?")


class MessageError(ValueError):
    """A value Angareion would refuse; the caller falls back to Angareion."""


def new_ulid(now_ms: int | None = None) -> str:
    """A 26-character Crockford-base32 ULID (same shape `angareion.messages.new_ulid`)."""
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    value = (ms << 80) | int.from_bytes(os.urandom(10), "big")
    return "".join(_CROCKFORD[(value >> (5 * i)) & 31] for i in range(25, -1, -1))


def now_iso() -> str:
    """`datetime.now(timezone.utc).isoformat()` - byte for byte `angareion`'s `now_iso()`."""
    return datetime.now(timezone.utc).isoformat()


def ulid_time(value: object) -> datetime | None:
    """The time a ULID's first 10 characters encode (the sender's clock), or None (#1090)."""
    if not is_ulid(value):
        return None
    ms = 0
    for ch in value[:10]:
        ms = ms * 32 + _CROCKFORD.index(ch)
    try:
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)
    except OverflowError:
        return None


def is_ulid(value: object) -> bool:
    """Whether the value is a 26-character Crockford base32 ULID (`fullmatch`)."""
    return isinstance(value, str) and _ULID_RE.fullmatch(value) is not None


def is_valid_address(name: object) -> bool:
    """Whether the value is a legal AI name (`<project>-<role>-<team>[-<seq>]`).

    The same five steps `ainame.parse` applies, spelled out here so the local path can
    refuse what `angareion send` would refuse: characters and length, a role segment that
    is not the first one, a project, a team, and the sequence a role takes or does not.
    """
    if not isinstance(name, str) or not name or len(name) > MAX_NAME_LEN:
        return False
    if not _NAME_CHARS_RE.fullmatch(name):
        return False
    if not _NAME_FIRST_RE.match(name[0]) or name.endswith("-") or "--" in name:
        return False
    segments = name.split("-")
    role_index = None
    for index in range(len(segments) - 1, 0, -1):
        if segments[index] in ROLES:
            role_index = index
            break
    if role_index is None:
        return False
    if not "-".join(segments[:role_index]):
        return False
    if len(segments) <= role_index + 1:
        return False
    if not _TEAM_RE.fullmatch(segments[role_index + 1]):
        return False
    role = segments[role_index]
    tail = segments[role_index + 2:]
    if role in SINGLE_ROLES:
        return not tail
    return len(tail) == 1 and _SEQ_RE.fullmatch(tail[0]) is not None


def is_valid_channel(name: object) -> bool:
    return isinstance(name, str) and _CHANNEL_RE.fullmatch(name) is not None


def build_attachments(ticket: str | None, refs: list[str]) -> list[dict]:
    """The attachments Angareion builds for `--ticket` then `--ref`, in that order.

    `angareion` turns every `--ref name=locator` into `{"name": name.strip(), "ref":
    locator.strip()}` and requires both halves to be non-empty; aicomm passes the ticket
    the same way (`--ref=ticket=<ticket>`).
    """
    attachments: list[dict] = []
    if ticket is not None:
        attachments.append({"name": "ticket", "ref": ticket})
    for item in refs:
        name, locator = item.split("=", 1)
        name, locator = name.strip(), locator.strip()
        if not name or not locator:
            raise MessageError(f"--ref 要是 <name>=<locator>：{item!r}")
        attachments.append({"name": name, "ref": locator})
    return attachments


def validate_message(message: dict) -> None:
    """Refuse what `angareion send` would refuse, before anything is published."""
    if not is_valid_address(message.get("from")):
        raise MessageError("寄件者不是合法的 AI 名")
    if not is_valid_address(message.get("to")):
        raise MessageError("--to 不是合法的 AI 名")
    if not is_valid_channel(message.get("channel")):
        raise MessageError("channel 名不合法")
    urgency = message.get("urgency")
    if not isinstance(urgency, int) or isinstance(urgency, bool) or not 0 <= urgency <= 9:
        raise MessageError("urgency 要是 0-9")
    content = message.get("content")
    if not isinstance(content, str):
        raise MessageError("內文要是字串")
    if len(content) + FRONT_MATTER_MARGIN > MAX_MESSAGE_LENGTH:
        # Angareion measures the rendered text; the margin keeps us on its safe side, and
        # anything closer to the limit goes to Angareion, which can measure it exactly.
        raise MessageError("內文太長")
    in_reply_to = message.get("in_reply_to")
    if in_reply_to is not None and not is_ulid(in_reply_to):
        raise MessageError("--in-reply-to 要是 26 字元的 ULID")
    if not isinstance(message.get("attachments"), list):
        raise MessageError("attachments 要是清單")
    for attachment in message["attachments"]:
        if not isinstance(attachment, dict):
            raise MessageError("attachment 要是物件")
        if set(attachment) - {"name", "ref", "inline"}:
            raise MessageError("attachment 有不認得的鍵")
        if not isinstance(attachment.get("name"), str) or not attachment["name"].strip():
            raise MessageError("attachment 的 name 不能是空的")
        if "ref" in attachment:
            if not isinstance(attachment["ref"], str) or not attachment["ref"].strip():
                raise MessageError("attachment 的 ref 不能是空的")
        elif "inline" in attachment:
            if not isinstance(attachment["inline"], str):
                raise MessageError("attachment 的 inline 要是字串")
        else:
            raise MessageError("attachment 少了 ref 或 inline")
    mentions = message.get("mentions")
    if not isinstance(mentions, list) or mentions:
        raise MessageError("本機直送不帶 --mention")
    if message.get("datatype") != DEFAULT_DATATYPE:
        raise MessageError("datatype 不合法")
    if not is_ulid(message.get("id")):
        raise MessageError("訊息 id 要是 ULID")
    at = message.get("at")
    if not isinstance(at, str) or not at.strip():
        raise MessageError("at 要是時間字串")


def build_message(*, identity: str, to: str, channel: str, content: str,
                  urgency: int, attachments: list[dict], in_reply_to: str | None) -> dict:
    """One message dict, exactly the keys `angareion` writes, validated before returning."""
    message = {
        "id": new_ulid(),
        "at": now_iso(),
        "from": identity,
        "to": to,
        "channel": channel,
        "urgency": urgency,
        "content": content,
        "attachments": list(attachments),
        "mentions": [],
        "in_reply_to": in_reply_to,
        "datatype": DEFAULT_DATATYPE,
    }
    validate_message(message)
    return message


def envelope(message: dict) -> dict:
    """The spool file body for one message (design §2: `received_at` is always null)."""
    return {"version": SPOOL_VERSION, "message": message, "received_at": None}


def read_envelope(data: object) -> dict:
    """The message a spool file carries; `MessageError` when the file is not a valid v1 one.

    A file this refuses is kept and reported, never marked read or deleted (design §2).
    """
    if not isinstance(data, dict):
        raise MessageError("信封不是物件")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != SPOOL_VERSION:
        raise MessageError("信封版本不支援")
    message = data.get("message")
    if not isinstance(message, dict):
        raise MessageError("信封沒有 message")
    missing = [key for key in MESSAGE_KEYS if key not in message]
    if missing:
        raise MessageError(f"message 少了鍵：{','.join(missing)}")
    validate_message(message)
    return message


def sort_key(message: dict) -> tuple:
    """`(at, id)` with `at` read as a UTC instant, so different precisions still order."""
    text = message.get("at")
    moment = None
    if isinstance(text, str):
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            moment = None
        if moment is not None and moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
    if moment is None:
        moment = datetime.min.replace(tzinfo=timezone.utc)
    message_id = message.get("id")
    return (moment, message_id if isinstance(message_id, str) else "")


def format_message(message: dict) -> str:
    """The text layout of `angareion`'s `_format_message`, for a message dict.

    Copied rather than imported (aicomm never imports the package); a test feeds the same
    vectors to both functions and compares the strings.
    """
    header = f"[{message.get('urgency')}] {message.get('id')} {message.get('at')}"
    received_at = message.get("received_at")
    if received_at:
        header += f" (received {received_at})"
    header += f" <{message.get('from')}> channel: {message.get('channel')}"
    lines = [header]
    if message.get("datatype") != DEFAULT_DATATYPE:
        lines.append(f"  datatype: {message['datatype']}")
    mentions = message.get("mentions") or []
    if mentions:
        lines.append("  mentions: " + ", ".join(mentions))
    if message.get("in_reply_to"):
        lines.append(f"  in_reply_to: {message['in_reply_to']}")
    body = (message.get("content") or "").rstrip("\n")
    if body:
        lines.extend("  " + line for line in body.splitlines())
    attachments = message.get("attachments") or []
    if attachments:
        kinds = [f"{att.get('name')} ({'ref' if 'ref' in att else 'inline'})" for att in attachments]
        lines.append("  attachments: " + ", ".join(kinds))
    return "\n".join(lines) + "\n"
