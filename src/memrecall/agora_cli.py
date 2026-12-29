"""The only door to agora: read-only subprocess calls to its command line (C-12, C-13).

Two listing forms exist: `search session --json [--fingerprint] --no-sync`
(never `--strict`, never without `--no-sync`) and `show session <id> --local-only`
(#859: reads the local mirror, never syncs). Neither reaches the network. `_run` refuses any
other argv before a child starts. A failure of either is `Unavailable`; the caller decides
what that means.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from typing import Sequence

import yaml

AGORA_CMD_ENV = "MEMRECALL_AGORA_CMD"
LIST_ARGS = ("search", "session", "--json", "--fingerprint", "--no-sync")
LIST_PLAIN_ARGS = ("search", "session", "--json", "--no-sync")
LIST_IDS_ARGS = ("search", "session", "--json", "--fingerprint", "--no-sync", "--ids-file", "-")
TIMEOUT_S = 120
CREDSCAN_CMD_ENV = "MEMRECALL_CREDSCAN_CMD"
_REV = re.compile(r"^[0-9a-f]{12}$")
_ULID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")
_HIT_LINE = re.compile(r"^  ([a-z0-9-]+): (\d+)$")
_ISO_STAMP = re.compile(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:?\d\d)?$")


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


def _utc_text(value: datetime) -> str:
    value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")   # fractions are dropped


def _normalize_datetimes(value, strings: bool = False):
    """Every YAML datetime becomes UTC `YYYY-MM-DDTHH:MM:SSZ` (C-24). With `strings`, a quoted
    string that is a whole ISO timestamp is turned the same way, so quoting does not matter."""
    if isinstance(value, datetime):
        return _utc_text(value)
    if strings and isinstance(value, str) and _ISO_STAMP.match(value):
        try:
            return _utc_text(datetime.fromisoformat(value))
        except ValueError:
            return value
    if isinstance(value, dict):
        return {k: _normalize_datetimes(v, strings) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_datetimes(v, strings) for v in value]
    return value


def _split_cmd(text: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        raise Unavailable("command from the environment has unbalanced quotes") from None


def _is_allowed(args: tuple[str, ...]) -> bool:
    """C-859-3: only the allowed listings or `show session <id> --local-only` with a real id."""
    if args in (LIST_ARGS, LIST_PLAIN_ARGS, LIST_IDS_ARGS):
        return True
    return (len(args) == 4 and args[:2] == ("show", "session") and args[3] == "--local-only"
            and bool(args[2]) and not args[2].startswith("-"))


class AgoraCli:
    def __init__(self, cmd: Sequence[str] | None = None, timeout: float = TIMEOUT_S):
        if cmd is None:
            cmd = _split_cmd(os.environ.get(AGORA_CMD_ENV, "")) or ["agora"]
        self.cmd = list(cmd)
        self.timeout = timeout

    def _run(self, args: Sequence[str], *, timeout: float | None = None,
             input_text: str | None = None) -> str:
        args = tuple(args)
        if not _is_allowed(args):
            raise ValueError(f"memrecall only sends the listing and `show --local-only`: {list(args)!r}")
        effective = self.timeout if timeout is None else timeout
        if effective <= 0:
            raise Unavailable("agora timeout budget exhausted")
        try:
            proc = subprocess.run(
                [*self.cmd, *args],
                input=input_text.encode("utf-8") if input_text is not None else None,
                capture_output=True,
                timeout=effective,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise Unavailable(f"cannot run agora: {type(exc).__name__}") from None
        if proc.returncode != 0:
            raise Unavailable(f"agora {args[0]} exited {proc.returncode}")
        try:
            return proc.stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise Unavailable("agora output is not UTF-8") from None

    def list_sessions(self, *, fingerprint: bool = True, timeout: float | None = None) -> list[dict]:
        out = self._run(LIST_ARGS if fingerprint else LIST_PLAIN_ARGS, timeout=timeout)
        try:
            rows = json.loads(out)
        except ValueError:
            raise Unavailable("agora search output is not JSON") from None
        if not isinstance(rows, list) or not all(
                isinstance(r, dict) and isinstance(r.get("id"), str) for r in rows):
            raise Unavailable("agora search output is not a list of sessions")
        return rows

    def list_fingerprints(self, ulids: Sequence[str], *, timeout: float | None = None) -> dict[str, str | None]:
        """#1045 4.1b: ask agora for content_fingerprint of the given ULIDs via stdin."""
        cleaned = []
        for u in ulids:
            parsed = ulid_of(u)
            if not _ULID.fullmatch(parsed):
                raise ValueError(f"invalid ULID for list_fingerprints: {u!r}")
            cleaned.append(parsed)
        if not cleaned:
            return {}
        out = self._run(LIST_IDS_ARGS, timeout=timeout, input_text="\n".join(cleaned) + "\n")
        try:
            rows = json.loads(out)
        except ValueError:
            raise Unavailable("agora fingerprint output is not JSON") from None
        if not isinstance(rows, list):
            raise Unavailable("agora fingerprint output is not a list of sessions")
        result: dict[str, str | None] = {}
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                result[ulid_of(row["id"])] = row.get("content_fingerprint")
        return result

    def show_session(self, agora_id: str, *, timeout: float | None = None) -> tuple[dict, str]:
        """(header, body) of one session; body as plain `show` prints it (line ends already LF).

        `--local-only` keeps the stored CR, so CRLF and lone CR are turned into LF here (C-859-4).
        """
        if not agora_id or agora_id.startswith("-"):   # the guard in `_run` would raise ValueError
            raise ShowFailed(f"listing gave an id that cannot be shown: {agora_id!r}")
        try:
            text = self._run(("show", "session", agora_id, "--local-only"), timeout=timeout)
            head, body = split_document(text)
            header = yaml.safe_load(head)
        except ShowFailed:
            raise
        except (Unavailable, yaml.YAMLError) as exc:
            raise ShowFailed(str(exc) or "bad show output") from None
        if not isinstance(header, dict):
            raise ShowFailed("show header is not a mapping")
        header = _normalize_datetimes(header)
        if isinstance(header.get("agora"), dict):     # created_at / updated_at live here
            header["agora"] = _normalize_datetimes(header["agora"], strings=True)
        return header, body.replace("\r\n", "\n").replace("\r", "\n")


class CredScan:
    """Runs `python -m agora.credscan FILE` in a subprocess (no import of agora, C-17).

    The text goes through a file in the index's own 0600 scratch directory, never /tmp.
    """

    def __init__(self, scratch_dir, cmd: Sequence[str] | None = None):
        self.scratch = scratch_dir
        if cmd is None:
            env = os.environ.get(CREDSCAN_CMD_ENV)
            cmd = _split_cmd(env) if env else [sys.executable, "-m", "agora.credscan"]
        self.cmd = list(cmd)

    def rules_rev(self) -> str | None:
        """The scanner's rule-set hash (`--rules-rev`); None when it cannot be had (= treat as unchanged)."""
        try:
            proc = subprocess.run([*self.cmd, "--rules-rev"], capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            return None
        out = proc.stdout.decode("utf-8", "replace").strip() if proc.returncode == 0 else ""
        return out if _REV.match(out) else None

    def scan(self, text: str) -> dict[str, int]:
        """{pattern name: count}; empty = clean. Anything unusable raises Unavailable."""
        self.scratch.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, name = _private_file(self.scratch)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            try:
                proc = subprocess.run([*self.cmd, name], capture_output=True, timeout=120)
            except (OSError, subprocess.SubprocessError) as exc:
                raise Unavailable(f"credscan failed: {type(exc).__name__}") from None
        finally:
            try:
                os.unlink(name)
            except FileNotFoundError:
                pass
        if proc.returncode == 0:
            return {}
        if proc.returncode != 1:
            raise Unavailable(f"credscan exited {proc.returncode}")
        hits: dict[str, int] = {}
        for line in proc.stdout.decode("utf-8", "replace").splitlines():
            m = _HIT_LINE.match(line)
            if m:
                hits[m.group(1)] = int(m.group(2))
        if not hits:
            raise Unavailable("credscan reported hits it could not read")
        return hits


def _private_file(directory) -> tuple[int, str]:
    import tempfile
    return tempfile.mkstemp(prefix="scan-", dir=str(directory))   # mkstemp opens 0600
