#!/usr/bin/env python3
"""A stand-in for the `agora` command line, for memrecall's tests (#738).

Answers only `search ...` and `show session <id> [--local-only]`, from the JSON scenario named by
FAKE_AGORA_SCENARIO (read on every call, so a test can change it between rounds), and
appends one JSON line with its argv to FAKE_AGORA_LOG. Any other subcommand is logged
and refused with exit 64. Nothing here touches Drive, a mirror or a real agora directory.

Scenario keys: search_exit (int), search_raw (string printed instead of the rows),
rows (list of listing rows), sessions ({ulid: {header: {...}, body_raw: str, show_exit: int}}).
Plain `show` prints `---\\n<yaml header>---\\n<body>` with CRLF and lone CR turned into LF, as the
real `show` does (it reads the file as text); a missing session is exit 1. `show ... --local-only`
(#859) prints the body as stored, CR kept, as the real one does (it reads bytes); a missing session
is exit 9 (agora's local-miss code), a `show_exit` in the scenario is returned as it is.
"""

import json
import os
import sys

import yaml


def main(argv):
    log = os.environ.get("FAKE_AGORA_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(argv) + "\n")
    with open(os.environ["FAKE_AGORA_SCENARIO"], encoding="utf-8") as f:
        sc = json.load(f)
    if argv[:1] == ["search"]:
        if sc.get("search_exit"):
            return sc["search_exit"]
        sys.stdout.write(sc["search_raw"] if "search_raw" in sc else json.dumps(sc.get("rows", [])))
        return 0
    if argv[:2] == ["show", "session"]:
        ulid = argv[2].removeprefix("agora:")
        local = argv[3:] == ["--local-only"]
        s = sc.get("sessions", {}).get(ulid)
        if s is None or s.get("show_exit"):
            return s.get("show_exit", 1) if s else (9 if local else 1)
        body = s["body_raw"] if local else s["body_raw"].replace("\r\n", "\n").replace("\r", "\n")
        sys.stdout.write("---\n" + yaml.safe_dump(s["header"], allow_unicode=True, sort_keys=False)
                         + "---\n" + body)
        return 0
    return 64


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
