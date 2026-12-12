"""The only door to agora: read-only subprocess calls to its command line (C-12, C-13).

Two calls exist and nothing else: the listing (`search session --json --fingerprint
--no-sync`, never `--strict`, never without `--no-sync`) and `show session <id>`.
A failure of either is `Unavailable`; the caller decides what that means.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from typing import Sequence

import yaml

AGORA_CMD_ENV = "MEMRECALL_AGORA_CMD"
LIST_ARGS = ("search", "session", "--json", "--fingerprint", "--no-sync")
READ_ONLY_SUBCOMMANDS = frozenset({"search", "show"})
TIMEOUT_S = 120


class Unavailable(Exception):
    """agora could not be asked, or its answer cannot be used."""


class ShowFailed(Unavailable):
    """`show` of one session failed; the listing may still be fine."""


def ulid_of(agora_id: str) -> str:
    return agora_id[len("agora:"):] if agora_id.startswith("agora:") else agora_id


def split_document(text: str) -> tuple[str, str]:
    """(header yaml text, body), the same rule as agora's header.split_document."""
    if not text.startswith("---\n"):
        raise Unavailable("show output does not start with a header")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise Unavailable("show output has no header end")
    return text[4:end], text[end + 5:]


class AgoraCli:
    def __init__(self, cmd: Sequence[str] | None = None, timeout: float = TIMEOUT_S):
        if cmd is None:
            cmd = shlex.split(os.environ.get(AGORA_CMD_ENV, "")) or ["agora"]
        self.cmd = list(cmd)
        self.timeout = timeout

    def _run(self, args: Sequence[str]) -> str:
        if args[0] not in READ_ONLY_SUBCOMMANDS:
            raise ValueError(f"memrecall only reads agora: {args[0]!r}")
        try:
            proc = subprocess.run([*self.cmd, *args], capture_output=True, timeout=self.timeout)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unavailable(f"cannot run agora: {type(exc).__name__}") from None
        if proc.returncode != 0:
            raise Unavailable(f"agora {args[0]} exited {proc.returncode}")
        try:
            return proc.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise Unavailable("agora output is not UTF-8") from None

    def list_sessions(self) -> list[dict]:
        out = self._run(LIST_ARGS)
        try:
            rows = json.loads(out)
        except ValueError:
            raise Unavailable("agora search output is not JSON") from None
        if not isinstance(rows, list) or not all(
                isinstance(r, dict) and isinstance(r.get("id"), str) for r in rows):
            raise Unavailable("agora search output is not a list of sessions")
        return rows

    def show_session(self, agora_id: str) -> tuple[dict, str]:
        """(header, body) of one session; body as `show` prints it (line ends already LF)."""
        try:
            text = self._run(("show", "session", agora_id))
            head, body = split_document(text)
            header = yaml.safe_load(head)
        except ShowFailed:
            raise
        except (Unavailable, yaml.YAMLError) as exc:
            raise ShowFailed(str(exc) or "bad show output") from None
        if not isinstance(header, dict):
            raise ShowFailed("show header is not a mapping")
        return header, body
