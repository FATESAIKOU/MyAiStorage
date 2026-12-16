"""What every agent adapter provides (design.md 5.2 and 5.4).

`cli` only talks to this interface, so adding an agent is one new module.
An adapter knows only its own format: how to split its raw into shared
turns, and how to build its own raw from turns. Adapters never upload
anything; they read and write the agent's own files.
"""

from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Protocol

from agora.private_tmp import PrivateTmpDir

TOOL_SUMMARY_MAX = 200

#: summarize is one model round trip, not a CLI poke, so it gets its own budget: a
#: merge prompt is a whole session to read, and the 60 s a CLI poke gets is not
#: enough for a free model to answer one (was in opencode.py, review B1).
SUMMARIZE_TIMEOUT = 600

#: The stand-in answer an adapter puts in when the session it loads ends with a
#: question nobody answered (a user turn, or a tool_use whose result never came),
#: so the next thing that is said is not read as the answer to it (design 5.4 W1).
#: cli has the same string for the cross-agent path; this is the copy the adapters
#: may use, so `append_native` does not have to be told which text to write.
NO_REPLY = "（這一段在這裡結束，當時沒有回覆）"

Turns = list[tuple[str, list[str]]]   # [(role, lines)]; role is "user" or "assistant"


class _NoRaw:
    """Sentinel meaning `raw` was not passed; a raw_file may still supply it."""


@dataclass
class Exported:
    """One agent session read back from the agent's own storage.

    `raw_file` is the file-backed form (impl-mem B1b-2): the bytes are on disk,
    and the in-memory `raw` property reads them only when something still needs
    the whole bytes. Callers that only need the md5 or to stage the file should
    use `raw_file`/`raw_md5`/`raw_size` and never touch `.raw`.
    """

    session_id: str                 # the agent's id (ses_… / uuid)
    raw_file: Path | None = None      # file-backed export (B1b-2)
    raw_md5: str | None = None        # md5 of the bytes raw_file names
    raw_size: int | None = None       # size of those bytes
    dir: str | None = None            # project directory the session belongs to
    title: str | None = None
    created_at: str | None = None     # RFC 3339 UTC
    agent_version: str | None = None
    message_count: int = 0
    model: str | None = None          # the model used most recently
    # Contract on `turns` (review 低1): it caches what the adapter parsed from
    # `raw` at export time, so it must equal `agent.turns(raw)`. `raw` is read-only
    # (no setter): whoever builds an `Exported` with other bytes builds it with `turns=None`.
    turns: Turns | None = None        # shared turns carried from the parse (B1a)
    # Private carriers of `raw`: not part of equality or repr (review 低1) - two exports of
    # the same session are the same export whichever has read its file back yet.
    _raw: bytes | None = field(default=None, repr=False, compare=False, init=False)
    _raw_tmpdir: PrivateTmpDir | None = field(default=None, repr=False,
                                               compare=False, init=False)

    def __init__(self, session_id: str, *, raw: bytes = _NoRaw,
                 raw_file: Path | None = None, raw_md5: str | None = None,
                 raw_size: int | None = None, dir: str | None = None,
                 title: str | None = None, created_at: str | None = None,
                 agent_version: str | None = None, message_count: int = 0,
                 model: str | None = None, turns: Turns | None = None,
                 _raw_tmpdir: PrivateTmpDir | None = None) -> None:
        self.session_id = session_id
        self.raw_file = raw_file
        self.raw_md5 = raw_md5
        self.raw_size = raw_size
        self.dir = dir
        self.title = title
        self.created_at = created_at
        self.agent_version = agent_version
        self.message_count = message_count
        self.model = model
        self.turns = turns
        self._raw_tmpdir = _raw_tmpdir
        self._raw = None if raw is _NoRaw else raw

    @property
    def raw(self) -> bytes:
        """The original export bytes. First access from a file reads it once."""
        if self._raw is not None:
            return self._raw
        if self.raw_file is not None:
            self._raw = self.raw_file.read_bytes()
            return self._raw
        return b""

    def raw_digest(self) -> str:
        """MD5 hexdigest of the raw session content.

        Returns `raw_md5` if present without loading `self.raw`; otherwise
        computes the MD5 hexdigest of `self.raw`.
        """
        if self.raw_md5 is not None:
            return self.raw_md5
        return hashlib.md5(self.raw).hexdigest()

    def raw_source(self) -> Path | bytes:
        """Source of the raw session, preferring Path over in-memory bytes."""
        if self.raw_file is not None:
            return self.raw_file
        return self.raw


@dataclass
class Launch:
    """How to run the agent in the foreground, and how to find the result."""

    argv: list[str]
    cwd: str
    agent_session_id: str | None    # known before launch when the agent lets us pick it
    before_count: int = 0           # messages present before the user starts (S9)
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class Listed:
    """One agent session found on this machine, for the interactive mode's import tab."""

    session_id: str
    dir: str | None
    title: str | None
    updated_at: str | None          # RFC 3339 UTC, for sorting newest first


class Agent(Protocol):
    name: str                       # "opencode" | "claude"

    def export(self, session_id: str) -> Exported:
        """Read one session by the agent's id. Raise AgentError if it is missing or unreadable."""

    def turns(self, raw: bytes) -> Turns:
        """Split this agent's raw into shared turns: text plus one line per tool call (design 4.4)."""

    def native(self, turns: Turns) -> bytes:
        """Build this agent's raw from shared turns, so a merged or other-agent session loads natively."""

    def append_native(self, raw: bytes, turns: Turns) -> bytes:
        """`raw` (this agent's own format, unchanged) with `turns` hung off its end.

        The same-agent fork: A's raw loads as it is, tool calls and all (design
        5.4 point 2), so the two turns that say what the fork is cannot go through
        `native()` - that rebuilds the conversation and loses everything a rebuild
        cannot express. The contract:
          - `turns(result)` is `turns(raw)` plus, if A ended with a question
            nobody answered, one assistant `NO_REPLY`, plus `turns`;
          - nothing in `raw` is rewritten - not one line, not one byte - and the
            sidecar (claude's `aux`) is handed on untouched;
          - the new turns are chained to A's last real line, so the agent picks the
            whole conversation up again rather than only the tail.
        """

    def list_sessions(self) -> list[Listed]:
        """Every session of this agent on this machine, across all projects (design 5.9). Read only."""

    def last_message(self, session_id: str) -> tuple[str, str] | None:
        """(role, text) of the session's last user or assistant text, as stored; None if there is none."""

    def search_text(self, keyword: str, only: "set[str] | None" = None) -> "Iterator[str]":
        """Session ids, across all projects (or only those in `only`), whose text contains keyword; as found."""

    def summarize(self, prompt: str, workdir: Path) -> tuple[str, str | None]:
        """Run the agent once headless with no tools allowed; return (text, model).

        Leaves no session behind: deletes only the one session this run made (design 5.3).
        """

    def start_native(self, raw: bytes, workdir: Path, *, headless: bool = False,
                     headless_port: int | None = None,
                     harness_file: Path | None = None,
                     extra_args: list[str] | tuple[str, ...] = ()) -> Launch:
        """Load raw (this agent's format) as a brand-new session and return how to open it.

        `headless` (sidecar's `agora continue --headless`) asks for the agent's
        programmatic mode instead of the TUI (design D6): claude speaks
        stream-json on stdio, opencode listens on `headless_port` after
        `opencode serve`. The caller owns stdio and the port; agora stays off
        stdout while the agent runs.

        `extra_args` are the arguments the caller asked agora to hand the agent
        unchanged (`agora continue --agent-arg=…`／`-- …`, #204 PR1). They go
        after the adapter's own flags. Not every adapter has one: only claude
        does today, and `cli` refuses the arguments before this call for the
        others rather than passing a kwarg they do not take.
        """

    def collect(self, launch: Launch) -> Exported | None:
        """After the agent exits, read the session it used; None if nothing new was said."""


@dataclass
class Increment:
    """What one write-back round learned, for a storage layer that sends only what is new.

    `exported` is the whole session as before (a raw file). `append_from` says where the
    new bytes start - the byte after the last sealed prefix - or is None when this version has
    to be cut whole; `seal_upto` is where the main content ends (the tail starts there), None
    for an agent with no such notion (its raw is cut whole). `cursor` is the local state for
    the next round (design B.1). The adapter never makes segments: sizes, the tail and the
    generation are the store's decision.
    """

    exported: Exported
    append_from: int | None = None
    seal_upto: int | None = None
    cursor: dict | None = None


def collect_increment(agent, launch: Launch, cursor: dict | None) -> "Increment | None":
    """`agent.collect_increment` when the adapter has one; otherwise `collect()` wrapped as a
    whole-raw increment (opencode, agy and the test doubles never append)."""
    own = getattr(agent, "collect_increment", None)
    if own is not None:
        return own(launch, cursor)
    exported = agent.collect(launch)
    return None if exported is None else Increment(exported)


class AgentError(RuntimeError):
    """The agent's files or CLI did not behave as expected."""


def env_seconds(name: str, default: float) -> float:
    """A deadline from the environment; a value we cannot read leaves the default.

    Seconds, so a fraction is allowed - claude's `float()` read "1.5" and a test does
    too. The two adapters used to read this differently and claude's raised on
    "abc", which `summarize` does not catch, so a typo in the environment became the
    CLI's "unexpected error" instead of a fallback (review B1, K3).
    """
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def summarize_timeout() -> float:
    return env_seconds("AGORA_SUMMARIZE_TIMEOUT", SUMMARIZE_TIMEOUT)


def iso_utc(seconds: float) -> str:
    """RFC 3339 UTC to the second - the one shape three places used to write (B2)."""
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def warn(message: str) -> None:
    """One line on stderr, marked the way every agora message is (review B5)."""
    print(f"[agora] {message}", file=sys.stderr)


def agent_cmd(name: str) -> str:
    """The agent executable agora runs: `AGORA_<NAME>_CMD` overrides the name (#77).

    Every call that runs the agent's CLI goes through here, so the value may be
    an executable path or a name found on PATH - a wrapper executable can stand
    in for `opencode`/`claude` (MyLinuxPool's sidecar sets
    `AGORA_CLAUDE_CMD=claude-real`). Unset, the name itself is used.
    """
    return os.environ.get(f"AGORA_{name.upper()}_CMD", name)


def tool_line(name: str, args: object) -> str:
    text = str(args).replace("\n", " ")
    if len(text) > TOOL_SUMMARY_MAX:
        text = text[:TOOL_SUMMARY_MAX] + "…"
    return f"[tool] {name} {text}".rstrip()


def merge_turns(turns: Turns) -> Turns:
    """Drop empty lines and merge consecutive same-role entries into one turn (CL10)."""
    merged: Turns = []
    for role, lines in turns:
        lines = [line for line in lines if line.strip()]
        if not lines:
            continue
        if merged and merged[-1][0] == role:
            merged[-1][1].extend(lines)
        else:
            merged.append((role, list(lines)))
    return merged


def format_reading(turns: Turns) -> str:
    """The reading version (design.md 4.4).

    turns: [(role, lines)] where role is "user" or "assistant" and lines are
    already filtered: text, tool_line(...) results, or "[skip <type>]".
    Tool results and thinking must not be passed in.
    """
    return "\n".join(f"## {role}\n" + "\n".join(lines) + "\n" for role, lines in merge_turns(turns))


def reading(agent: "Agent", raw: bytes) -> str:
    """The reading version of a raw session, through the agent's own turns()."""
    return format_reading(agent.turns(raw))


def turns_of(agent: "Agent", exported: Exported) -> Turns:
    """The shared turns of an export, without parsing raw a second time.

    Uses `exported.turns` if present on the export; otherwise parses
    `agent.turns(exported.raw)`.
    """
    if exported.turns is not None:
        return exported.turns
    return agent.turns(exported.raw)


def content_turn_count(turns: Turns) -> int:
    """Turns with at least one line of content (N1).

    A legit undo/revert/rewind makes empty turns disappear - an assistant with
    only reasoning/step markers, a user row with empty text - and that must not
    count as "less conversation". Only turns that say something count.
    """
    return sum(1 for _, lines in turns if any(line.strip() for line in lines))


def reading_of(agent: "Agent", exported: Exported) -> str:
    """The reading version of an export, without parsing raw a second time (impl-mem 2a C1).

    The export already parsed the session when the adapter carried the turns
    over on it (`Exported.turns`); then the reading version is just those turns
    laid out. When it did not - the other adapters, fakes, or a caller-built
    Exported - raw is parsed here, exactly as `reading` always did. Both arms
    produce the same bytes for the same session; the flag only decides whether
    the parse happens twice.
    """
    return format_reading(turns_of(agent, exported))
