"""Credential scan before an import (#189): pattern names and counts, never the value.

`python -m agora.credscan FILE... [--claude-session ID]` reads jsonl or plain
text and reports which credential formats appear in it. The report holds the
pattern name, a count, and for each hit its length, how many character kinds
it uses and a short sha256 of the value (to tell "the same value again" from
"another value"). It never prints a value or any text around it.

Two things keep screenshots from raising false alarms: a jsonl line is parsed
and the image payloads (`source.data` of an `image` block, any `base64` field)
are skipped; and any hit with base64 characters touching it on both sides, the
two runs together `BASE64_RUN` or more, is dropped as letters the encoder
happened to produce. A real token has whitespace, a quote or a line end on at
least one side, so its own length never counts. A JSON key named password,
client_secret, refresh_token or access_token (any case) with a string value
of 8 or more characters is reported as `secret-field`. A line that is not
JSON, or nests too deeply to parse, is scanned as plain text.

Exit codes: 0 nothing found, 1 something found, 2 a file could not be read.
This is not wired into `agora import`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

BASE64_RUN = 200
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp"})
PROJECTS_ENV = "AGORA_CLAUDE_PROJECTS"

_TOKEN = r"[A-Za-z0-9_-]"
# #925: after a whole lowercase task/desk/disk/risk/mask (not glued to a letter, digit, combining
# mark or invisible format char) a `sk-` slug needs an upper+digit mix or a 20-char alphanumeric
# run to count; every other `sk-` is matched as before. `sk-lf-`+UUID (Langfuse) always counts.
# The {0,256} caps the lookaheads (no cap: quadratic on `task-`*N).
# _SK_MARKS: every code point of Unicode category Mn, Mc, Me or Cf, as a static class (not computed
# at import: a scan of all code points costs ~0.3 s per process, and the pattern text feeds
# --rules-rev). Generated with the newest Python in the CI matrix (3.14: Unicode 16.0.0, 334
# ranges, 2671 code points; a superset of the 3.12 / Unicode 15.0.0 class: 323 ranges, 2620).
# Regenerate when Python's unicodedata gains marks (test C-925-B2d turns red):
# (generator script: comment at the top of tests/unit/test_credscan_sk_marks_925.py).
_SK_MARKS = (
    r"\u00ad\u0300-\u036f\u0483-\u0489\u0591-\u05bd\u05bf\u05c1-\u05c2\u05c4-\u05c5\u05c7"
    r"\u0600-\u0605\u0610-\u061a\u061c\u064b-\u065f\u0670\u06d6-\u06dd\u06df-\u06e4\u06e7-"
    r"\u06e8\u06ea-\u06ed\u070f\u0711\u0730-\u074a\u07a6-\u07b0\u07eb-\u07f3\u07fd\u0816-"
    r"\u0819\u081b-\u0823\u0825-\u0827\u0829-\u082d\u0859-\u085b\u0890-\u0891\u0897-\u089f"
    r"\u08ca-\u0903\u093a-\u093c\u093e-\u094f\u0951-\u0957\u0962-\u0963\u0981-\u0983\u09bc"
    r"\u09be-\u09c4\u09c7-\u09c8\u09cb-\u09cd\u09d7\u09e2-\u09e3\u09fe\u0a01-\u0a03\u0a3c"
    r"\u0a3e-\u0a42\u0a47-\u0a48\u0a4b-\u0a4d\u0a51\u0a70-\u0a71\u0a75\u0a81-\u0a83\u0abc"
    r"\u0abe-\u0ac5\u0ac7-\u0ac9\u0acb-\u0acd\u0ae2-\u0ae3\u0afa-\u0aff\u0b01-\u0b03\u0b3c"
    r"\u0b3e-\u0b44\u0b47-\u0b48\u0b4b-\u0b4d\u0b55-\u0b57\u0b62-\u0b63\u0b82\u0bbe-\u0bc2"
    r"\u0bc6-\u0bc8\u0bca-\u0bcd\u0bd7\u0c00-\u0c04\u0c3c\u0c3e-\u0c44\u0c46-\u0c48\u0c4a-"
    r"\u0c4d\u0c55-\u0c56\u0c62-\u0c63\u0c81-\u0c83\u0cbc\u0cbe-\u0cc4\u0cc6-\u0cc8\u0cca-"
    r"\u0ccd\u0cd5-\u0cd6\u0ce2-\u0ce3\u0cf3\u0d00-\u0d03\u0d3b-\u0d3c\u0d3e-\u0d44\u0d46-"
    r"\u0d48\u0d4a-\u0d4d\u0d57\u0d62-\u0d63\u0d81-\u0d83\u0dca\u0dcf-\u0dd4\u0dd6\u0dd8-"
    r"\u0ddf\u0df2-\u0df3\u0e31\u0e34-\u0e3a\u0e47-\u0e4e\u0eb1\u0eb4-\u0ebc\u0ec8-\u0ece"
    r"\u0f18-\u0f19\u0f35\u0f37\u0f39\u0f3e-\u0f3f\u0f71-\u0f84\u0f86-\u0f87\u0f8d-\u0f97"
    r"\u0f99-\u0fbc\u0fc6\u102b-\u103e\u1056-\u1059\u105e-\u1060\u1062-\u1064\u1067-\u106d"
    r"\u1071-\u1074\u1082-\u108d\u108f\u109a-\u109d\u135d-\u135f\u1712-\u1715\u1732-\u1734"
    r"\u1752-\u1753\u1772-\u1773\u17b4-\u17d3\u17dd\u180b-\u180f\u1885-\u1886\u18a9\u1920-"
    r"\u192b\u1930-\u193b\u1a17-\u1a1b\u1a55-\u1a5e\u1a60-\u1a7c\u1a7f\u1ab0-\u1ace\u1b00-"
    r"\u1b04\u1b34-\u1b44\u1b6b-\u1b73\u1b80-\u1b82\u1ba1-\u1bad\u1be6-\u1bf3\u1c24-\u1c37"
    r"\u1cd0-\u1cd2\u1cd4-\u1ce8\u1ced\u1cf4\u1cf7-\u1cf9\u1dc0-\u1dff\u200b-\u200f\u202a-"
    r"\u202e\u2060-\u2064\u2066-\u206f\u20d0-\u20f0\u2cef-\u2cf1\u2d7f\u2de0-\u2dff\u302a-"
    r"\u302f\u3099-\u309a\ua66f-\ua672\ua674-\ua67d\ua69e-\ua69f\ua6f0-\ua6f1\ua802\ua806"
    r"\ua80b\ua823-\ua827\ua82c\ua880-\ua881\ua8b4-\ua8c5\ua8e0-\ua8f1\ua8ff\ua926-\ua92d"
    r"\ua947-\ua953\ua980-\ua983\ua9b3-\ua9c0\ua9e5\uaa29-\uaa36\uaa43\uaa4c-\uaa4d\uaa7b-"
    r"\uaa7d\uaab0\uaab2-\uaab4\uaab7-\uaab8\uaabe-\uaabf\uaac1\uaaeb-\uaaef\uaaf5-\uaaf6"
    r"\uabe3-\uabea\uabec-\uabed\ufb1e\ufe00-\ufe0f\ufe20-\ufe2f\ufeff\ufff9-\ufffb"
    r"\U000101fd\U000102e0\U00010376-\U0001037a\U00010a01-\U00010a03\U00010a05-\U00010a06"
    r"\U00010a0c-\U00010a0f\U00010a38-\U00010a3a\U00010a3f\U00010ae5-\U00010ae6\U00010d24-"
    r"\U00010d27\U00010d69-\U00010d6d\U00010eab-\U00010eac\U00010efc-\U00010eff\U00010f46-"
    r"\U00010f50\U00010f82-\U00010f85\U00011000-\U00011002\U00011038-\U00011046\U00011070"
    r"\U00011073-\U00011074\U0001107f-\U00011082\U000110b0-\U000110ba\U000110bd\U000110c2"
    r"\U000110cd\U00011100-\U00011102\U00011127-\U00011134\U00011145-\U00011146\U00011173"
    r"\U00011180-\U00011182\U000111b3-\U000111c0\U000111c9-\U000111cc\U000111ce-\U000111cf"
    r"\U0001122c-\U00011237\U0001123e\U00011241\U000112df-\U000112ea\U00011300-\U00011303"
    r"\U0001133b-\U0001133c\U0001133e-\U00011344\U00011347-\U00011348\U0001134b-\U0001134d"
    r"\U00011357\U00011362-\U00011363\U00011366-\U0001136c\U00011370-\U00011374\U000113b8-"
    r"\U000113c0\U000113c2\U000113c5\U000113c7-\U000113ca\U000113cc-\U000113d0\U000113d2"
    r"\U000113e1-\U000113e2\U00011435-\U00011446\U0001145e\U000114b0-\U000114c3\U000115af-"
    r"\U000115b5\U000115b8-\U000115c0\U000115dc-\U000115dd\U00011630-\U00011640\U000116ab-"
    r"\U000116b7\U0001171d-\U0001172b\U0001182c-\U0001183a\U00011930-\U00011935\U00011937-"
    r"\U00011938\U0001193b-\U0001193e\U00011940\U00011942-\U00011943\U000119d1-\U000119d7"
    r"\U000119da-\U000119e0\U000119e4\U00011a01-\U00011a0a\U00011a33-\U00011a39\U00011a3b-"
    r"\U00011a3e\U00011a47\U00011a51-\U00011a5b\U00011a8a-\U00011a99\U00011c2f-\U00011c36"
    r"\U00011c38-\U00011c3f\U00011c92-\U00011ca7\U00011ca9-\U00011cb6\U00011d31-\U00011d36"
    r"\U00011d3a\U00011d3c-\U00011d3d\U00011d3f-\U00011d45\U00011d47\U00011d8a-\U00011d8e"
    r"\U00011d90-\U00011d91\U00011d93-\U00011d97\U00011ef3-\U00011ef6\U00011f00-\U00011f01"
    r"\U00011f03\U00011f34-\U00011f3a\U00011f3e-\U00011f42\U00011f5a\U00013430-\U00013440"
    r"\U00013447-\U00013455\U0001611e-\U0001612f\U00016af0-\U00016af4\U00016b30-\U00016b36"
    r"\U00016f4f\U00016f51-\U00016f87\U00016f8f-\U00016f92\U00016fe4\U00016ff0-\U00016ff1"
    r"\U0001bc9d-\U0001bc9e\U0001bca0-\U0001bca3\U0001cf00-\U0001cf2d\U0001cf30-\U0001cf46"
    r"\U0001d165-\U0001d169\U0001d16d-\U0001d182\U0001d185-\U0001d18b\U0001d1aa-\U0001d1ad"
    r"\U0001d242-\U0001d244\U0001da00-\U0001da36\U0001da3b-\U0001da6c\U0001da75\U0001da84"
    r"\U0001da9b-\U0001da9f\U0001daa1-\U0001daaf\U0001e000-\U0001e006\U0001e008-\U0001e018"
    r"\U0001e01b-\U0001e021\U0001e023-\U0001e024\U0001e026-\U0001e02a\U0001e08f\U0001e130-"
    r"\U0001e136\U0001e2ae\U0001e2ec-\U0001e2ef\U0001e4ec-\U0001e4ef\U0001e5ee-\U0001e5ef"
    r"\U0001e8d0-\U0001e8d6\U0001e944-\U0001e94a\U000e0001\U000e0020-\U000e007f\U000e0100-"
    r"\U000e01ef"
)
_SK_W = rf"(?<![^\W_])(?<![{_SK_MARKS}])(?:ta|de|di|ri|ma)"
_SK_KEY = (
    rf"(?:(?<!{_SK_W})sk-{_TOKEN}{{20,}}"
    rf"|(?<={_SK_W})sk-(?:(?={_TOKEN}{{0,256}}?[A-Z])(?={_TOKEN}{{0,256}}?[0-9])"
    rf"|(?={_TOKEN}{{0,256}}?[A-Za-z0-9]{{20}})){_TOKEN}{{20,}}"
    r"|sk-lf-[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})"
)
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(rx))
    for name, rx in (
        ("google-access-token", rf"ya29\.{_TOKEN}{{20,}}"),
        ("google-refresh-token", rf"1//0{_TOKEN}{{20,}}"),
        ("google-client-secret", rf"GOCSPX-{_TOKEN}{{20,}}"),
        ("github-token", r"gh[pous]_[A-Za-z0-9]{30,}"),
        ("github-pat", r"github_pat_[A-Za-z0-9_]{30,}"),
        ("anthropic-key", rf"sk-ant-{_TOKEN}{{20,}}"),
        ("sk-key", _SK_KEY),
        ("aws-access-key", r"AKIA[0-9A-Z]{16}"),
        ("slack-token", r"xox[bap]-[A-Za-z0-9-]{10,}"),
        ("google-api-key", rf"AIza{_TOKEN}{{35}}"),
        ("private-key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    )
) + (
    (
        "secret-field",
        re.compile(
            r"""(?ix)(?<![A-Za-z0-9])(?:password|client_secret|refresh_token|access_token)(?![A-Za-z0-9_])
            \\?["']?\s*[:=]\s*\\?["']?([^\s"'\\,}{]{8,})"""
        ),
    ),
)
_B64 = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")


SECRET_KEY = re.compile(r"(?<![a-z0-9])(?:password|client_secret|refresh_token|access_token)$")
_B64_TEXT = _B64 | frozenset("=\r\n")


def _skip_key(parent: dict, key: str) -> bool:
    value = parent[key]
    if key == "data":
        return parent.get("type") == "base64"
    return key == "base64" and isinstance(value, str) and all(c in _B64_TEXT for c in value)


def _walk(node):
    """(string, is_secret_field_value) for every string worth scanning in a parsed line."""
    stack = [node]
    while stack:
        n = stack.pop()
        if isinstance(n, str):
            yield n, False
        elif isinstance(n, dict):
            for k, v in n.items():
                if _skip_key(n, k):
                    continue
                if isinstance(v, str) and len(v) >= 8 and SECRET_KEY.search(str(k).lower()):
                    yield v, True
                stack.append(v)
        elif isinstance(n, list):
            stack.extend(n)


def _in_base64_run(text: str, start: int, end: int) -> bool:
    left = start
    while left > 0 and text[left - 1] in _B64:
        left -= 1
    right = end
    while right < len(text) and text[right] in _B64:
        right += 1
    return left < start and right > end and (start - left) + (right - end) >= BASE64_RUN


def _kinds(value: str) -> int:
    return sum(
        (
            any(c.islower() for c in value),
            any(c.isupper() for c in value),
            any(c.isdigit() for c in value),
            any(not c.isalnum() for c in value),
        )
    )


def scan_text(text: str) -> list[tuple[str, int, int, str]]:
    """(pattern, length, char kinds, hash8) per hit; the value itself is not returned."""
    hits: list[tuple[str, int, int, str]] = []
    taken: list[tuple[int, int]] = []
    for name, rx in PATTERNS:
        for m in rx.finditer(text):
            gi = 1 if rx.groups else 0
            s, e = m.span(gi)
            if any(s < te and ts < e for ts, te in taken):
                continue
            if _in_base64_run(text, *m.span()):
                continue
            taken.append((s, e))
            value = m.group(gi)
            hits.append((name, len(value), _kinds(value), hashlib.sha256(value.encode()).hexdigest()[:8]))
    return hits


def scan_line(line: str) -> list[tuple[str, int, int, str]]:
    try:
        node = json.loads(line)
    except (ValueError, RecursionError):
        return scan_text(line)
    if not isinstance(node, (dict, list)):
        return scan_text(line)
    hits = []
    for s, is_field in _walk(node):
        if is_field:
            hits.append(("secret-field", len(s), _kinds(s), hashlib.sha256(s.encode()).hexdigest()[:8]))
        else:
            hits.extend(scan_text(s))
    return hits


def scan_file(path: Path) -> list[tuple[int, str, int, int, str]]:
    """(line number, pattern, length, char kinds, hash8) per hit. Raises OSError."""
    hits = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for n, line in enumerate(f, 1):
            hits.extend((n, *h) for h in scan_line(line.rstrip("\n")))
    return hits


def claude_session_paths(session_id: str, projects: Path) -> list[Path]:
    """`<projects>/*/<id>.jsonl` plus every file under the sidecar `<projects>/*/<id>/`."""
    found: list[Path] = []
    for proj in sorted(p for p in projects.glob("*") if p.is_dir()):
        jsonl = proj / f"{session_id}.jsonl"
        if jsonl.is_file():
            found.append(jsonl)
        side = proj / session_id
        if side.is_dir():
            found.extend(
                sorted(
                    p for p in side.rglob("*")
                    if p.is_file() and p.suffix.lower() not in IMAGE_SUFFIXES
                )
            )
    return found


def rules_rev() -> str:
    """12 hex chars of sha256 over every `name NUL pattern string`, in order (#925): changes with the rules."""
    h = hashlib.sha256()
    for name, pat in PATTERNS:
        h.update(name.encode("utf-8") + b"\0" + pat.pattern.encode("utf-8"))
    return h.hexdigest()[:12]


def main(argv: list[str] | None = None, out=None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(prog="agora.credscan", description=__doc__.split("\n")[0])
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--claude-session", metavar="ID")
    ap.add_argument("--claude-projects", type=Path, help=f"default: ${PROJECTS_ENV} or ~/.claude/projects")
    ap.add_argument("--rules-rev", action="store_true", help="print the rule-set hash and exit")
    args = ap.parse_args(argv)
    if args.rules_rev:
        print(rules_rev(), file=out)
        return 0

    paths = list(args.files)
    if args.claude_session:
        projects = args.claude_projects or Path(
            os.environ.get(PROJECTS_ENV) or Path.home() / ".claude" / "projects"
        )
        found = claude_session_paths(args.claude_session, projects)
        if not found:
            print(f"no session file for {args.claude_session}", file=sys.stderr)
            return 2
        paths.extend(found)
    if not paths:
        ap.error("give a file or --claude-session")

    status = 0
    for path in paths:
        try:
            hits = scan_file(path)
        except OSError as exc:
            print(f"{path}: cannot read ({exc.strerror or type(exc).__name__})", file=sys.stderr)
            status = 2
            continue
        if not hits:
            continue
        if status == 0:
            status = 1
        counts: dict[str, int] = {}
        for _, name, *_ in hits:
            counts[name] = counts.get(name, 0) + 1
        print(f"{path}: {len(hits)} hit(s)", file=out)
        for name, n in sorted(counts.items()):
            print(f"  {name}: {n}", file=out)
        for line_no, name, length, kinds, h in hits:
            print(f"    line {line_no} {name} len={length} kinds={kinds} sha256={h}", file=out)
    return status


if __name__ == "__main__":
    sys.exit(main())
