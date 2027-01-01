"""Message model (six fields plus `datatype`, #468), front matter serialization, parsing, and validation (D3/v5).

v5 speaks AI names, not GitHub shapes: `from`, `to` and the personal identity
are strings like `mylinuxpool-impl-w1-1` or `mypmo-pm-m1`. The grammar is
`ainame`'s (see `src/ainame`), and it is applied two ways:

- **sending is strict** (`validate_address`, the default): only an AI name of
  the current grammar may be sent, sent from, or used as the identity;
- **reading is lenient** (`validate_address(..., allow_legacy=True)`, what
  `parse_message` uses): a message is also accepted when its addresses follow
  the old grammar (`<repo>-(pm|arch|impl|test)[-<id>]`, case-sensitive), so
  messages written by older versions are still delivered instead of being
  silently skipped (#97).

`to` is optional: no `to` means the message went to the whole channel.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import os
import re
import time
from typing import Any

import yaml

from ainame import is_valid as is_ainame
from ainame import parse as parse_ainame

MAX_MESSAGE_LENGTH = 65536
ANGAREION_VERSION = 1

# What a message is for (design 468 §4.1). A message without the field, or with a
# value that is not a string or not in this grammar, reads as `message`; a legal
# value this reader does not know is kept as it is and delivered like any message.
DEFAULT_DATATYPE = "message"
DATATYPE_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
# Datatypes whose writer does not want them back: `read`/`wait` skip a message
# of one of these when its `from` is the reader (design 468 §13.1, C-3). The
# backend looks this table up on each call, so it names no datatype itself.
SELF_SILENT_DATATYPES = frozenset({"decision"})

# The old (pre-#97) address shape: `<repo name>-(pm|arch|impl|test)[-<id>]`,
# case-sensitive, with at most one optional id segment. It is only used on the
# read side; see the module docstring. It is matched whole (`fullmatch`), not
# with `^…$`: reading is wide, but a trailing newline is still not a name.
LEGACY_AGENT_NAME_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*-(pm|arch|impl|test)(-[A-Za-z0-9_.]+)?"
)
CHANNEL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ULID_RE = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")


def new_ulid(now_ms: int | None = None) -> str:
    """Generate a 26-character ULID using Crockford base32."""
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    value = (ms << 80) | int.from_bytes(os.urandom(10), "big")
    return "".join(_CROCKFORD[(value >> (5 * i)) & 31] for i in range(25, -1, -1))


def ulid_time(value: Any) -> datetime | None:
    """The time a ULID's first 10 characters encode (the sender's clock), or None.

    Only used to choose how far back `log` reads (#1090); None when the value
    is not a ULID or the time does not fit a datetime (the caller then uses now).
    """
    if not is_ulid(value):
        return None
    ms = 0
    for ch in value[:10]:
        ms = ms * 32 + _CROCKFORD.index(ch)
    try:
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=ms)
    except OverflowError:
        return None


def is_ulid(value: Any) -> bool:
    """Whether a value is a 26-character Crockford base32 ULID (`fullmatch`: no trailing newline)."""
    return isinstance(value, str) and ULID_RE.fullmatch(value) is not None


def now_iso() -> str:
    """Current UTC timestamp in ISO 8601 format with timezone offset."""
    return datetime.now(timezone.utc).isoformat()


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def parse_received_at(text: str) -> datetime | None:
    """An RFC 3339 time that carries a zone (`Z` is UTC), or None: a naive or unreadable time (#482)."""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def received_at_key(value: str | None) -> tuple:
    """Sort key for a `received_at`: no time first, then by instant, unreadable times last (#482, #510).

    Equal instants written differently compare equal; the caller breaks the tie.
    """
    if value is None:
        return (0, _EPOCH)
    moment = parse_received_at(value)
    if moment is None:
        return (2, _EPOCH, value)
    return (1, moment)  # aware datetimes compare by instant, whatever their zone


class MessageValidationError(ValueError):
    """Raised when message fields, address, attachments, or length are invalid."""


@dataclass(frozen=True)
class AgentAddress:
    """An AI name taken apart: `mylinuxpool-impl-w1-1` -> project, role, team, seq.

    The fields are `ainame.Name`'s; this alias keeps the old name of the type
    working for callers that imported it (#97 renamed `repo`/`agent_id` to the
    grammar's `project`/`team`/`seq`).
    """

    project: str
    role: str
    team: str
    seq: int | None = None

    def __str__(self) -> str:
        if self.seq is None:
            return f"{self.project}-{self.role}-{self.team}"
        return f"{self.project}-{self.role}-{self.team}-{self.seq}"


def validate_address(
    address: Any,
    *,
    field_name: str = "address",
    allow_legacy: bool = False,
) -> None:
    """Check that an address is an AI name of the current grammar (#97).

    With `allow_legacy=True` an address of the old grammar is accepted too;
    that is the read side (`parse_message`), never the send side.
    """
    if not isinstance(address, str):
        raise MessageValidationError(
            f"{field_name} must be an AI name string, got {type(address).__name__}"
        )
    if is_ainame(address):
        return
    if allow_legacy and LEGACY_AGENT_NAME_RE.fullmatch(address):
        return
    try:
        parse_ainame(address)
        reason = "it is not a legal AI name"
    except ValueError as e:
        reason = str(e)
    raise MessageValidationError(
        f"{field_name} must be an AI name '<project>-<role>-<team>[-<seq>]' such as "
        f"'mylinuxpool-impl-w1-1' or 'mypmo-pm-m1', got {address!r}: {reason}"
    )


def parse_identity(name: str) -> AgentAddress:
    """Take an AI name apart: project, role, team, and the sequence number (#97).

    Validation and parsing are two steps, still: the grammar is checked here,
    and the parts come from `ainame.parse`. `seq` is None for `pm` and
    `secretary`, which name one seat on their own.
    """
    validate_address(name, field_name="identity")
    parsed = parse_ainame(name)
    return AgentAddress(
        project=parsed.project,
        role=parsed.role,
        team=parsed.team,
        seq=parsed.seq,
    )


def validate_channel_name(name: Any, *, field_name: str = "channel") -> None:
    """Channel names are non-empty ASCII letters, digits, '-' and '_' (design section 4)."""
    if not isinstance(name, str) or not CHANNEL_NAME_RE.match(name):
        raise MessageValidationError(
            f"{field_name} must be a non-empty ASCII name (letters, digits, '-', '_'), got {name!r}"
        )


def validate_attachment(attachment: Any, index: int = 0) -> None:
    """Validate attachment item: name + exactly one of ref or inline."""
    if not isinstance(attachment, dict):
        raise MessageValidationError(f"Attachment [{index}] must be a dictionary")

    if "name" not in attachment or not isinstance(attachment["name"], str) or not attachment["name"].strip():
        raise MessageValidationError(f"Attachment [{index}] requires non-empty string 'name'")

    has_ref = "ref" in attachment
    has_inline = "inline" in attachment

    if has_ref and has_inline:
        raise MessageValidationError(f"Attachment [{index}] must have exactly one of 'ref' or 'inline', got both")
    if not has_ref and not has_inline:
        raise MessageValidationError(f"Attachment [{index}] must have exactly one of 'ref' or 'inline', got neither")

    if has_ref:
        if not isinstance(attachment["ref"], str) or not attachment["ref"].strip():
            raise MessageValidationError(f"Attachment [{index}].ref must be a non-empty string")
    if has_inline:
        if not isinstance(attachment["inline"], str):
            raise MessageValidationError(f"Attachment [{index}].inline must be a string")

    allowed = {"name", "ref", "inline"}
    extra = set(attachment.keys()) - allowed
    if extra:
        raise MessageValidationError(f"Attachment [{index}] has unknown keys: {sorted(extra)}")


@dataclass
class Message:
    from_: str
    to: str | None
    channel: str
    urgency: int = 5
    content: str = ""
    attachments: list[dict[str, Any]] = field(default_factory=list)
    id: str = field(default_factory=new_ulid)
    at: str = field(default_factory=now_iso)
    angareion: int = ANGAREION_VERSION
    mentions: list[str] = field(default_factory=list)
    in_reply_to: str | None = None
    datatype: str = DEFAULT_DATATYPE

    def validate(self, *, allow_legacy_addresses: bool = False) -> None:
        """Validate all fields and metadata.

        Addresses are held to the current grammar unless the caller is reading
        (`allow_legacy_addresses=True` from `parse_message`), which also accepts
        the old grammar so that messages written by older versions are still
        delivered (#97).
        """
        if self.angareion != ANGAREION_VERSION:
            raise MessageValidationError(
                f"Unsupported angareion version: {self.angareion} (expected {ANGAREION_VERSION})"
            )
        if not isinstance(self.id, str) or not self.id.strip():
            raise MessageValidationError("Message id must be a non-empty ULID string")
        if not isinstance(self.at, str) or not self.at.strip():
            raise MessageValidationError("Message at must be a non-empty ISO 8601 string")

        validate_address(self.from_, field_name="from", allow_legacy=allow_legacy_addresses)
        if self.to is not None:
            validate_address(self.to, field_name="to", allow_legacy=allow_legacy_addresses)

        if not isinstance(self.mentions, list):
            raise MessageValidationError("mentions must be a list of AI names")
        for i, name in enumerate(self.mentions):
            validate_address(name, field_name=f"mentions[{i}]", allow_legacy=allow_legacy_addresses)
        if len(set(self.mentions)) != len(self.mentions):
            raise MessageValidationError(f"mentions must not repeat a name, got {self.mentions!r}")
        if self.in_reply_to is not None and not is_ulid(self.in_reply_to):
            raise MessageValidationError(
                f"in_reply_to must be a 26-character ULID (the id of the message replied to), got {self.in_reply_to!r}"
            )

        if not isinstance(self.datatype, str) or DATATYPE_RE.fullmatch(self.datatype) is None:
            raise MessageValidationError(
                f"datatype must match {DATATYPE_RE.pattern} (lowercase, at most 32 characters), got {self.datatype!r}"
            )

        validate_channel_name(self.channel)

        if not isinstance(self.urgency, int) or isinstance(self.urgency, bool):
            raise MessageValidationError("urgency must be an integer between 0 and 9")
        if not (0 <= self.urgency <= 9):
            raise MessageValidationError(f"urgency must be between 0 and 9, got {self.urgency}")

        if not isinstance(self.content, str):
            raise MessageValidationError("content must be a string")

        if not isinstance(self.attachments, list):
            raise MessageValidationError("attachments must be a list")
        for i, att in enumerate(self.attachments):
            validate_attachment(att, index=i)


def message_to_dict(message: Message) -> dict[str, Any]:
    """The message as a plain dictionary (for `read --json`)."""
    return {
        "id": message.id,
        "at": message.at,
        "from": message.from_,
        "to": message.to,
        "channel": message.channel,
        "urgency": message.urgency,
        "content": message.content,
        "attachments": message.attachments,
        "mentions": message.mentions,
        "in_reply_to": message.in_reply_to,
        "datatype": message.datatype,
    }


def _is_delimiter(line: str) -> bool:
    """Whether a line is a front matter delimiter: `---` at column 0, then only blanks.

    Same rule as the TS side (`/^---[ \t\r]*$/`): no indent, but spaces, tabs
    and `\r` may follow. PyYAML writes a `---` line of an inline attachment as
    an indented continuation (`    ---`), which is not a boundary.
    """
    return line.rstrip("\r\n \t") == "---"


def split_front_matter(text: str) -> tuple[str, str]:
    """Split text into raw front matter YAML and content.

    The opening and closing delimiters are `---` lines (not indented: an
    indented `---` belongs to the YAML; trailing blanks are allowed). Only the first
    closing `---` line is considered the boundary. Any `---` in content is
    preserved.

    Like the TS side, `\r\n` is turned into `\n` in the whole text first (so
    the content reads with `\n`); a lone `\r` is left alone (#232).
    """
    text = text.replace("\r\n", "\n")
    if not text.startswith("---"):
        raise MessageValidationError("Message does not start with front matter delimiter '---'")

    # Split on "\n" only: str.splitlines() also breaks at U+2028, \x0b, \x1c...,
    # which would make a `---` after such a character look like its own line.
    lines = text.split("\n")
    lines = [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])
    if not lines or not _is_delimiter(lines[0]):
        raise MessageValidationError("Message first line is not '---'")

    closing_index = -1
    for idx in range(1, len(lines)):
        if _is_delimiter(lines[idx]):
            closing_index = idx
            break

    if closing_index == -1:
        raise MessageValidationError("Closing front matter delimiter '---' not found")

    raw_yaml = "".join(lines[1:closing_index])
    body = "".join(lines[closing_index + 1:])
    return raw_yaml, body


FLOW_DEPTH_MAX = 32  # legal records nest at most 5 (JSON-style); the cap leaves a wide margin (#482)


class FlowTooDeep(yaml.YAMLError):
    """A flow collection opened beyond `FLOW_DEPTH_MAX`; readers treat it as an unreadable record."""


class FlowDepthLoader(yaml.SafeLoader):
    """Refuse deep flow nesting in the scanner, before the parser can recurse (#482).

    Checking in the composer is too late: the scanner already looks ahead through the whole
    nest. Depends on PyYAML's scanner internals; `tests/unit/test_angareion_decision.py` pins them.
    """

    def fetch_flow_collection_start(self, TokenClass):
        if self.flow_level >= FLOW_DEPTH_MAX:
            raise FlowTooDeep(f"flow collections nested deeper than {FLOW_DEPTH_MAX}")
        super().fetch_flow_collection_start(TokenClass)


def serialize_message(msg: Message) -> str:
    """Serialize a message into YAML front matter + Markdown content.

    A broadcast (no `to`) omits the `to` field entirely. `mentions` is written
    as one flow-style line (`mentions: [a, b]`; the TS side's hand-written
    parser relies on it) and left out when empty; `in_reply_to` is left out
    when unset. `datatype` is written right after `angareion` (#468, design 4.1).
    """
    msg.validate()

    head: dict[str, Any] = {
        "angareion": msg.angareion,
        "datatype": msg.datatype,
        "id": msg.id,
        "at": msg.at,
        "from": msg.from_,
    }
    if msg.to is not None:
        head["to"] = msg.to
    tail: dict[str, Any] = {
        "channel": msg.channel,
        "urgency": msg.urgency,
        "attachments": msg.attachments,
    }

    # AI names and ULIDs are plain YAML scalars, so these two lines are written
    # by hand: safe_dump would turn the list into the block form.
    extra = ""
    if msg.mentions:
        extra += f"mentions: [{', '.join(msg.mentions)}]\n"
    if msg.in_reply_to is not None:
        extra += f"in_reply_to: {msg.in_reply_to}\n"

    fm_yaml = (
        yaml.safe_dump(head, sort_keys=False, allow_unicode=True)
        + extra
        + yaml.safe_dump(tail, sort_keys=False, allow_unicode=True)
    )
    text = f"---\n{fm_yaml}---\n{msg.content}"

    if len(text) > MAX_MESSAGE_LENGTH:
        raise MessageValidationError(
            f"Message length ({len(text)} chars) exceeds maximum limit of {MAX_MESSAGE_LENGTH} chars"
        )

    # Read it back before it leaves: a message this reader cannot read (or reads
    # differently) must not be sent. The TS side (MyAiEntry 801013c) only checks
    # field by field and does not read it back; this is one more step done here.
    try:
        back = parse_message(text, strict=True)
    except MessageValidationError as e:
        raise MessageValidationError(
            f"Refusing to send: the message cannot be read back from what would be sent ({e})"
        ) from e
    # `datatype` is written and read back, so a datatype this reader would not
    # keep (outside the grammar, or read as `message`) is refused here too. The
    # TS writer sends content as it is (`serialize`, messages.ts:208) and
    # every reader turns `\r\n` into `\n`, so that is what reads back (#232).
    before, after = message_to_dict(msg), message_to_dict(back)
    before["content"] = before["content"].replace("\r\n", "\n")
    if before != after:
        changed = ", ".join(key for key in before if before[key] != after.get(key))
        raise MessageValidationError(
            "Refusing to send: the message reads back with different fields "
            f"than it was written with ({changed})"
        )
    return text


def _read_mentions(value: Any) -> list[str]:
    """`mentions` on the read side: wide. A bad value is dropped, never the message.

    A value that is not a list reads as empty; inside a list, an item that is
    not an AI name (the old grammar counts, as for `from`/`to`) and a repeat
    are dropped one by one.
    """
    if not isinstance(value, list):
        return []
    names: list[str] = []
    for item in value:
        try:
            validate_address(item, allow_legacy=True)
        except MessageValidationError:
            continue
        if item not in names:
            names.append(item)
    return names


def _read_in_reply_to(value: Any) -> str | None:
    """`in_reply_to` on the read side: a value that is not a ULID reads as unset."""
    return value if is_ulid(value) else None


def _read_datatype(value: Any) -> str:
    """`datatype` on the read side: wide. Missing, not a string, or outside the grammar reads as `message`.

    A legal value this reader does not know (say `poll`) is kept as it is.
    """
    if isinstance(value, str) and DATATYPE_RE.fullmatch(value):
        return value
    return DEFAULT_DATATYPE


def parse_message(text: str, *, strict: bool = False) -> Message | None:
    """Parse a comment/text into a Message object.

    If strict is False, returns None when text is not a valid angareion message
    (ignoring non-messages as required by spec).
    If strict is True, raises MessageValidationError on errors.
    """
    try:
        raw_yaml, body = split_front_matter(text)
        try:
            # FlowTooDeep is a YAMLError: a flow nest past the cap reads as unreadable front matter (#509).
            data = yaml.load(raw_yaml, Loader=FlowDepthLoader)
        except Exception as e:
            raise MessageValidationError(f"Invalid YAML in front matter: {e}") from e

        if not isinstance(data, dict):
            raise MessageValidationError("Front matter is not a mapping")

        required = {"angareion", "id", "at", "from", "channel", "urgency", "attachments"}
        missing = required - set(data.keys())
        if missing:
            raise MessageValidationError(f"Missing required front matter fields: {sorted(missing)}")

        at = data["at"]
        # L7: YAML parses an unquoted timestamp into datetime/date; turn it
        # back into an ISO 8601 string instead of rejecting a valid message.
        if isinstance(at, datetime):
            at = at.isoformat()
        elif isinstance(at, date):
            at = at.isoformat()

        msg = Message(
            angareion=data["angareion"],
            id=data["id"],
            at=at,
            from_=data["from"],
            to=data.get("to"),
            channel=data["channel"],
            urgency=data["urgency"],
            attachments=data["attachments"],
            content=body,
            mentions=_read_mentions(data.get("mentions")),
            in_reply_to=_read_in_reply_to(data.get("in_reply_to")),
            datatype=_read_datatype(data.get("datatype")),
        )
        msg.validate(allow_legacy_addresses=True)
        return msg
    except MessageValidationError:
        if strict:
            raise
        return None
    except Exception as e:
        if strict:
            raise MessageValidationError(f"Failed to parse message: {e}") from e
        return None
