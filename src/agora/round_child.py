"""One periodic write-back round, in a throwaway interpreter.

`agora continue` runs for a day at a time, and a round reads, parses and stages
the whole agent session - which peaks at several times the session file and, in
a long-lived process, leaves the allocator holding that peak for the rest of
the run. The round therefore runs HERE, in a child process that exits when the
round is done: whatever it allocated is memory the OS takes back. The outer
shell (`cli._round_child` calls us, `cli._periodic_write` owns the outcome)
keeps only the small state diff we send back on stdout.

Why a new interpreter and not `os.fork()`: on macOS, once the parent has used
`sqlite3` - which `cmd_continue` unavoidably does before the first round, and
the write-back keeps doing every round (`store.Index`) - a forked child that
touches `sqlite3` dies: SIGSEGV at `connect()` in almost every run, or a hang,
observed nondeterministically on two different interpreters. A fresh process
has no such inherited state. The probe that shows it lives outside the repo
(team `experiments/subproc/probe_fork_sqlite.py`, 2026-10-19).

Protocol: the outer shell writes the run's small state as one JSON document on
stdin; we rebuild a `_Run`, do exactly what the in-process round did
(`_collect_new` + `_write_one`, `check_drive=False`), and answer with one JSON
payload on fd 1. Everything the round PRINTS goes to continue.log, stamped and
tagged - the terminal belongs to the agent (design「不弄亂 agent 的畫面」). An
exception inside the round is the payload's `err` field, not our exit code;
only a death that prevents any answer leaves a nonzero exit, and the shell
counts that round failed and looks again next round.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import sys
from pathlib import Path

from agora import cli, pending_observations, private_tmp, store
from agora.continue_shell import decode_fingerprint, state_of


def decode_run(state: dict, paths: store.Paths) -> cli._Run:
    pending = Path(state["pending"]) if state["pending"] else None
    run = cli._Run(paths, state["record"], pending=pending, last_md5=state["last_md5"])
    run.fingerprint = decode_fingerprint(state["fingerprint"])
    run.collect_failed = state["collect_failed"]
    run.target = state["target"]
    run.wrote = state["wrote"]
    run.first_note = state["first_note"]
    return run


def run_round(run, agent) -> dict:
    """The round body, on a run we own: collect, write, and report the fields
    plus every mutation - the same six outcomes the in-process round produced,
    decided by the shell from this payload."""
    err = None
    saved, target = None, run.target
    try:
        exported = cli._collect_new(run, agent)
        saved, target, _note = cli._write_one(run.paths, run, exported, agent,
                                              check_drive=False)
    except Exception as e:                            # what the shell caught before
        run.fingerprint = None
        if run.observation_result != "clear":
            run.observation_result = run.observation_phase
        err = str(e) or type(e).__name__              # (it counted, never raised on)
        # SystemExit/KeyboardInterrupt are NOT caught (review #3): they take the
        # child down, and the shell reads that dead process as a failed round -
        # the same range the in-process round has always used.
    return {"observation": pending_observations.result(run),
            "err": err,
            "saved": list(saved) if saved else None,
            "target": target,
            "last_md5": run.last_md5,
            "fingerprint": run.fingerprint,
            "collect_failed": run.collect_failed,
            "wrote": run.wrote,
            "pending": str(run.pending) if run.pending else None,
            "first_note": run.first_note}


def _exit_on_sigterm() -> None:
    """Turn SIGTERM into a normal interpreter exit (review 中3).

    A round that times out or is cancelled gets SIGTERM from `_kill_child_group`; the
    default action kills the process at once and leaves the export's temp directory
    (the whole packed raw, private conversation bytes) behind in the temp dir. Raising
    SystemExit lets the finalizers run first; SIGKILL, the escalation after five
    seconds, still cannot be caught.
    """
    signal.signal(signal.SIGTERM, lambda _signum, _frame: sys.exit(143))


def main() -> int:
    _exit_on_sigterm()
    paths = store.Paths.from_env()
    private_tmp.sweep(paths.state)   # #116: an export SIGKILLed last round left its temp dir
    state = json.loads(sys.stdin.read())
    run = decode_run(state, paths)
    writer = cli._LogWriter(paths.state / cli.CONTINUE_LOG, run.target)
    try:
        with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
            run.logger = writer
            payload = run_round(run, cli.load_agent(state["record"]["agent"]))
    finally:
        writer.close()
    os.write(1, json.dumps(payload).encode())        # fd 1: the pipe, not the writer
    return 0


if __name__ == "__main__":
    sys.exit(main())
