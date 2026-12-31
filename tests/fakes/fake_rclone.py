#!/usr/bin/env python3
"""A fake rclone for unit tests (test-plan 0.3).

The "remote" is the folder $FAKE_REMOTE. A top-level folder's ID is its name (the
agora root, `--drive-root-folder-id`, relies on it); every folder below it gets an
ID when it is *created* - `<name>#<serial>`, kept in $FAKE_REMOTE/../folder-ids.json -
so the same path purged and created again carries a new ID, as on the real Drive
(K.1 probe, #164).
Every call is appended to $FAKE_REMOTE/../calls.log. FAKE_RCLONE_FAIL=<text>
makes any call whose arguments contain <text> fail with rc=1. FAKE_RCLONE_FAIL_RC
and FAKE_RCLONE_FAIL_MESSAGE change that exit code and the message on stderr (a test
that needs rclone's own words, e.g. a 403/429, instead of "injected failure").

FAKE_RCLONE_RECORD_STDIN=1 also appends what stdin was to
$FAKE_REMOTE/../stdin.log: `/dev/null` when the caller opened it on the void,
`fifo` when it inherited one (a pipe the test is holding open, so a child that
tried to read would block), `closed`, or `other` (a terminal, a file).

FAKE_RCLONE_OMIT=<name>[,<name>]: the whole `lsjson -R` listing leaves those
folders (and everything under them) out, while a directed `lsjson` on the folder
still sees it - a Drive listing that silently lost a folder (#152).
FAKE_RCLONE_OMIT_FROM=<n> starts leaving them out at the Nth whole listing, so a
test can break the re-check and leave the first check intact (default 1).

FAKE_RCLONE_OMIT_FILES=<name>[,<name>]: the whole `lsjson -R` listing leaves those
files out, while a directed `lsjson` on the folder still sees them - a listing that
lost the files themselves, not the folder (#155). FAKE_RCLONE_OMIT_FILES_FROM=<n>
does the same from the Nth whole listing on, so a test can break only the
confirmation listing after the copies and leave the rounds before it intact.

Every `copy --files-from` is also written to $FAKE_REMOTE/../copies.log as one JSON
line `{"src": <source dir>, "files": [{"name", "size", "mtime"}...]}` - what was sent,
how big, and the mtime it carried (#169). `copy`/`copyto` keep the source file's mtime
(like rclone does), and `lsjson` reports it as `ModTime` (RFC 3339, UTC). A test sets a
file's age with `os.utime` on the remote file or on the source before the copy.

A `copy` whose *source* is the remote and has no `--files-from` is a download too: the
whole source tree's files are copied to the local destination, honouring `--include`
and `--exclude` (a `*` in a pattern does not cross `/`, as in rclone, so `*/session.md`
matches only `session.md` one folder down). `--fast-list` is accepted and ignored;
`--transfers N` / `--checkers N` are accepted and their values are not taken for
paths. `--checksum` skips a destination file whose md5 is already the source's; without
it the comparison is size and modtime, as rclone's default (#364). That download also
writes copies.log, with only the files it really copied.
FAKE_RCLONE_BULK_PARTIAL=<n> copies only the first n files and then exits 1, as a run
that was killed halfway would leave things; the next run's `--checksum` picks up the
rest (#364).

Every `copy` without `--files-from` whose source is the remote used to fall through to
the local->Drive branch below: nothing was copied and the call still exited 0. The
remote->local branch is checked first, so a bulk download really moves bytes.

FAKE_RCLONE_NO_DIR_ID=1: the recursive `lsjson` (the one without `--files-only`)
returns directory entries without an `ID`, as if the Drive did not send it;
FAKE_RCLONE_NO_DIR_ID=all drops the `ID` from `--dirs-only` listings too (#164).

#1069: every FILE has an ID too (`<name>#<serial>`, the same registry). It is given when the
file is first seen and kept by an overwrite (copy); a delete or a purge forgets it, so a file
written again later carries a new ID - the Drive behaviour the file-ID check relies on (V2/V3).
FAKE_RCLONE_NO_FILE_ID=1 drops the `ID` of every file entry, as if the Drive did not send it.

FAKE_RCLONE_NOT_FOUND_RC=3 makes an `lsjson` on a folder that is not there exit
with the status a real rclone uses for it. The message then carries no
"directory not found" (the default rc=1 keeps those words for older tests), so a
caller can only tell this apart from a failed look by the returncode.

FAKE_RCLONE_FILES_FROM_SILENT=1: a `copy --files-from` whose *source* is the remote
(a download) leaves out the listed names the source does not have, exits 0 and says
nothing - what rclone 1.69 does (#256). Off by default, and never for an upload: a
missing local file still fails, as it must.

FAKE_RCLONE_PURGE_AFTER=<file>: another machine deletes a folder *now*. The file
holds {"after": <needle>, "purge": <path under the folder id>}. The first call
matching the needle (matched the way FAKE_RCLONE_FAIL matches, listing included)
does its own work first, then that folder goes, and the file goes with it - one
shot. A test can put a deletion exactly between two of the uploader's calls, e.g.
right after the listing that decided an update's id was still there, without
racing a sleep.

FAKE_RCLONE_CLEAN_AFTER=<file>: another machine's ordinary cleanup of an old file
*now*. The file holds {"after": <needle>, "folder": <path under the folder id>,
"remove": [<name>...], "add": {<name>: <text>}}. The first call matching the
needle finishes its own work, then those files go and those appear - one shot.
A test can put「刪掉舊 raw、放上別台的新 raw」exactly between the raws copy and
the session.md copy (#155, 非阻擋 1).

FAKE_RCLONE_HOLD=<path>: the sync's listing (`lsjson -R`) waits at the gate. The call
first touches `<path>.waiting`, then polls every 0.02 s until `<path>` exists and only
then goes on (and is logged). Still missing after 30 s, it says so on stderr and exits 1.
Other calls are not held. A test that wants a sync to sit at its listing, and not
merely for a while, uses it (#491 PR-1).

FAKE_RCLONE_GATE=<dir>: every call waits for a release first (#695 C-4/T-4 conformance).
The call takes the next number from `<dir>/counter` (under flock), opens
`<dir>/NNNNNN-<cmd>.fifo` read/write so a release cannot be lost before the test opens
it, and writes `<dir>/NNNNNN-<cmd>.ready` holding
`{"argv": [...], "pid": ..., "now": ..., "identity": ...}` - the argv plus the parts of
the child environment a two-process test has to see inherited. It then waits with
`selectors` for up to 30 s for a release on the FIFO: `go` runs the call against the
shared remote, `refresh` first refreshes the view below, publishes
`<dir>/NNNNNN-<cmd>.refreshed` and then runs it. Both markers are renamed into place.
The test control directory is not snapshotted.

FAKE_RCLONE_DELAY_MATCH=<text> with FAKE_RCLONE_DELAY_SECONDS=<n> (#744 PR-B): only a call
whose arguments contain <text> (or any of several, comma-separated) sleeps <n> seconds (the whole word list is searched, like
FAKE_RCLONE_FAIL). FAKE_RCLONE_DELAY_AFTER=<k> lets the first k matching calls through
first (counted in $FAKE_REMOTE/../delay.count); FAKE_RCLONE_DELAY_COUNT=<n> delays only n calls. FAKE_RCLONE_SPAWN_CHILD=<path> starts a
grandchild that sleeps for minutes and writes both pids to <path> (`<pid> <child pid>`);
FAKE_RCLONE_DELAY_STDERR=<text> prints <text> on stderr (flushed) right before a matching call sleeps, so a
timeout has something partial to read (#744 C1e, C-56). FAKE_RCLONE_DELAY_PID=<path> writes the delayed call's
pid there before it sleeps. FAKE_RCLONE_IGNORE_TERM=1 makes the call ignore SIGTERM, so only KILL stops it.
FAKE_RCLONE_PARTIAL_HANG=<text>: a `copyto`/`copy` whose arguments contain <text> writes half
of the file to its destination and then hangs (what a killed transfer leaves behind).
FAKE_RCLONE_BULK_PARTIAL_HANG=1 makes FAKE_RCLONE_BULK_PARTIAL hang instead of exiting 1.
FAKE_RCLONE_FILES_FROM_PARTIAL=<n>: a `copy --files-from` whose *source* is the remote copies
only the first n listed names and then exits 1 (#835 C-2): a download killed halfway.
FAKE_RCLONE_FILES_FROM_PARTIAL_HANG=1 makes it hang instead of exiting 1 (#835 C-6), the
names-only bulk download's counterpart of FAKE_RCLONE_BULK_PARTIAL_HANG.
FAKE_RCLONE_FILES_FROM_PARTIAL_MESSAGE overrides the failure text after those files are copied.
FAKE_RCLONE_BULK_PARTIAL_HANG and FAKE_RCLONE_FILES_FROM_PARTIAL_HANG write the hung call's
pid to FAKE_RCLONE_DELAY_PID (if set) before they hang, so a test can check it was stopped.

FAKE_RCLONE_VIEW=<dir>: a per-client read view (#695). Reads (`lsjson`, and the source
of a `copyto`) come from the view instead of the shared remote, so one client keeps
seeing an old snapshot until a call is released with `refresh`; writes still go to the
shared remote. Only meaningful together with FAKE_RCLONE_GATE (the refresh point).
Combined with the gate this makes concurrent clients real: each write that completes
last wins (LWW), and the other client's next stale read cannot tell.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

remote = Path(os.environ["FAKE_REMOTE"])
log = remote.parent / "calls.log"


def fail(msg, rc=1):
    print(msg, file=sys.stderr)
    sys.exit(rc)


if os.environ.get("FAKE_RCLONE_DELAY"):     # let a test watch a slow upload happen
    import time
    # FAKE_RCLONE_DELAYED=<path>: touch it the moment an UPLOAD - a copy/copyto/move
    # whose destination is the remote (push_outbox batches `copy <outbox>
    # gdrive:sessions`, downloads run the other way and never mark) - starts
    # sleeping, so a caller can tell "an upload is verifiably in flight" without
    # racing a sleep.
    _marker = os.environ.get("FAKE_RCLONE_DELAYED")
    _a = sys.argv[1:]
    if _marker:
        for _i, _t in enumerate(_a[:-2]):
            if _t in ("copy", "copyto", "move") and _a[_i + 2].startswith("gdrive:"):
                try:
                    Path(_marker).touch()
                except OSError:
                    pass
                break
    time.sleep(float(os.environ["FAKE_RCLONE_DELAY"]))

def _pre_call_hooks(argv):
    """The #744 PR-B delay / grandchild / ignore-TERM switches; they act after the call is
    logged (below), so a test sees a call that never finishes."""
    import signal
    import subprocess
    import time
    if os.environ.get("FAKE_RCLONE_IGNORE_TERM"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    pid_file = os.environ.get("FAKE_RCLONE_SPAWN_CHILD")
    if pid_file:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        Path(pid_file).write_text(f"{os.getpid()} {child.pid}\n", encoding="utf-8")
    needle = os.environ.get("FAKE_RCLONE_DELAY_MATCH")
    if needle and any(part in " ".join(argv) for part in needle.split(",") if part):
        counter = Path(os.environ["FAKE_REMOTE"]).parent / "delay.count"
        seen = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(seen + 1))
        first = int(os.environ.get("FAKE_RCLONE_DELAY_AFTER", "0"))
        count = int(os.environ.get("FAKE_RCLONE_DELAY_COUNT", "0"))      # 0: every matching call from `first` on
        if seen >= first and (not count or seen < first + count):
            if os.environ.get("FAKE_RCLONE_DELAY_PID"):         # the delayed call's own pid, for a test to stop it
                Path(os.environ["FAKE_RCLONE_DELAY_PID"]).write_text(str(os.getpid()))
            ready = os.environ.get("FAKE_RCLONE_READY_FIFO")
            if ready:
                with open(ready, "w") as fifo:
                    fifo.write("ready\n")
            if os.environ.get("FAKE_RCLONE_DELAY_STDERR"):      # say it first, then hang (#744 C-56)
                print(os.environ["FAKE_RCLONE_DELAY_STDERR"], file=sys.stderr, flush=True)
            time.sleep(float(os.environ.get("FAKE_RCLONE_DELAY_SECONDS", "0")))

if os.environ.get("FAKE_RCLONE_HOLD") and "lsjson" in sys.argv[1:] and "-R" in sys.argv[1:]:
    import time
    _gate = Path(os.environ["FAKE_RCLONE_HOLD"])
    Path(f"{_gate}.waiting").touch()
    _deadline = time.monotonic() + 30
    while not _gate.exists():
        if time.monotonic() > _deadline:
            fail("FAKE_RCLONE_HOLD timed out")
        time.sleep(0.02)

args = sys.argv[1:]
with open(log, "a") as f:
    f.write(json.dumps(args) + "\n")
_pre_call_hooks(args)


def stdin_kind():
    """What fd 0 is, for FAKE_RCLONE_RECORD_STDIN: the point is that it is never the
    terminal the agent is using, and never something that could be read from."""
    try:
        if os.path.samefile(0, "/dev/null"):
            return "/dev/null"
        return "fifo" if stat.S_ISFIFO(os.fstat(0).st_mode) else "other"
    except OSError:
        return "closed"


if os.environ.get("FAKE_RCLONE_RECORD_STDIN"):
    with open(remote.parent / "stdin.log", "a") as f:
        f.write(json.dumps({"stdin": stdin_kind(), "args": args}) + "\n")


def _should_fail(needle: str) -> bool:
    if needle in " ".join(args):
        return True
    # The batch uploader sends with `copy --files-from`, where the names are in the
    # listing and not in the arguments. A test that breaks "session.md" or "raw-" means
    # the same thing here, so the listing is read before deciding - and a needle that
    # names the old per-file command still means "break this send".
    if "--files-from" in args:
        listing = Path(args[args.index("--files-from") + 1])
        try:
            if needle in listing.read_text(encoding="utf-8"):
                return True
        except OSError:
            pass
    return needle == "copyto" and "copy" in args


if os.environ.get("FAKE_RCLONE_FAIL") and _should_fail(os.environ["FAKE_RCLONE_FAIL"]):
    fail(os.environ.get("FAKE_RCLONE_FAIL_MESSAGE", "injected failure"),
         int(os.environ.get("FAKE_RCLONE_FAIL_RC", "1")))


ids_file = remote.parent / "folder-ids.json"


def _load_ids():
    try:
        return json.loads(ids_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"next": 1, "ids": {}}


def _new_id(reg, rel):
    n = reg["next"]
    reg["next"] = n + 1
    reg["ids"][rel] = f"{Path(rel).name}#{n}"


def make_dirs(path):
    """mkdir -p that gives every directory it really creates a fresh ID."""
    created = []
    p = path
    while not p.exists() and p != remote.parent and p != p.parent:
        created.append(p)
        p = p.parent
    path.mkdir(parents=True, exist_ok=True)
    if created:
        reg = _load_ids()
        for d in created:
            try:
                _new_id(reg, d.relative_to(remote).as_posix())
            except ValueError:
                continue
        ids_file.write_text(json.dumps(reg), encoding="utf-8")


def forget_ids(path):
    """A purged folder (and everything under it) loses its IDs."""
    try:
        rel = path.relative_to(remote).as_posix()
    except ValueError:
        return
    reg = _load_ids()
    reg["ids"] = {k: v for k, v in reg["ids"].items() if k != rel and not k.startswith(rel + "/")}
    ids_file.write_text(json.dumps(reg), encoding="utf-8")


def file_id_of(p):
    """The ID a file carries: given on first sight (or at creation), kept by an overwrite."""
    rel = p.relative_to(remote).as_posix()
    reg = _load_ids()
    if rel not in reg["ids"]:
        _new_id(reg, rel)
        ids_file.write_text(json.dumps(reg), encoding="utf-8")
    return reg["ids"][rel]


def _created(p):
    """A copy is about to create `p` (not overwrite it): a new file gets a new ID, as on Drive."""
    if not p.exists():
        forget_ids(p)


def folder_id_of(p):
    """The ID a folder carries: its name at the top, the creation serial below."""
    rel = p.relative_to(remote).as_posix()
    if "/" not in rel:
        return p.name
    reg = _load_ids()
    if rel not in reg["ids"]:           # made some other way (a test): first sight is creation
        _new_id(reg, rel)
        ids_file.write_text(json.dumps(reg), encoding="utf-8")
    return reg["ids"][rel]


def snapshot():
    """Copy the whole remote aside after every successful call (test-plan 0.3b)."""
    snaps = remote.parent / "snapshots"
    snaps.mkdir(exist_ok=True)
    n = len([p for p in snaps.iterdir() if p.is_dir()])
    while remote.exists():
        try:
            shutil.copytree(remote, snaps / f"{n:04d}")
            return
        except FileExistsError:         # another fake process took this number first (#730: concurrent writers)
            n += 1

root = remote
rest = []
i = 0
while i < len(args):
    if args[i] == "--config":
        i += 2
        continue
    if args[i] == "--drive-root-folder-id":
        root = remote / args[i + 1]
        i += 2
        continue
    if args[i].startswith("--ask-password="):     # a global flag the real rclone takes; not a command
        i += 1
        continue
    if args[i] in ("--retries", "--low-level-retries"):      # global flags with a value (#744 PR-C0 C-31); logged, not acted on
        i += 2
        continue
    rest.append(args[i])
    i += 1

cmd, params = rest[0], rest[1:]

# Each call has its own FIFO; opening it read/write prevents a release from being
# lost between publishing the ready marker and the controller opening the FIFO.
view_root = None
STAGING = ".gate-staging-"      # a gated upload's temp file
if os.environ.get("FAKE_RCLONE_GATE"):
    import fcntl
    import selectors
    gate = Path(os.environ["FAKE_RCLONE_GATE"])
    gate.mkdir(parents=True, exist_ok=True)
    with (gate / "counter").open("a+") as counter:
        fcntl.flock(counter, fcntl.LOCK_EX)
        counter.seek(0)
        number = int(counter.read() or "0") + 1
        counter.seek(0)
        counter.truncate()
        counter.write(str(number))
        counter.flush()
    stem = f"{number:06d}-{cmd}"
    fifo = gate / (stem + ".fifo")
    os.mkfifo(fifo)
    fd = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
    try:
        partial = gate / (stem + ".ready.tmp")    # outside the reader's `*.ready` glob (#794)
        partial.write_text(json.dumps({
            "argv": args,
            "pid": os.getpid(),
            "parent": os.getppid(),
            "now": os.environ.get("AGORA_NOW"),
            "identity": os.environ.get("ANGAREION_IDENTITY"),
        }), encoding="utf-8")
        os.replace(partial, gate / (stem + ".ready"))
        selector = selectors.DefaultSelector()
        selector.register(fd, selectors.EVENT_READ)
        if not selector.select(30):
            fail("FAKE_RCLONE_GATE timed out")
        release = os.read(fd, 1024).decode("utf-8").strip()
    finally:
        os.close(fd)
        fifo.unlink(missing_ok=True)
    if release not in ("go", "refresh"):
        fail("FAKE_RCLONE_GATE invalid release")
    view = os.environ.get("FAKE_RCLONE_VIEW")
    if view:
        view_root = Path(view)
        if release == "refresh":
            if view_root.exists():
                shutil.rmtree(view_root)
            # a gated write still staging its file must not break the snapshot (#794)
            shutil.copytree(remote, view_root,
                            ignore=shutil.ignore_patterns(STAGING + "*"))
    if release == "refresh":                        # the controller waits for this (#794)
        partial = gate / (stem + ".refreshed.tmp")
        partial.touch()
        os.replace(partial, gate / (stem + ".refreshed"))


def _hang_here():
    """A transfer that never ends: note this pid for the test (if it asked), then sleep."""
    import time
    if os.environ.get("FAKE_RCLONE_DELAY_PID"):
        Path(os.environ["FAKE_RCLONE_DELAY_PID"]).write_text(str(os.getpid()))
    time.sleep(600)


def resolve(target, *, read=False):
    if not target.startswith("gdrive:"):
        return None
    base = (view_root / root.relative_to(remote)) if read and view_root is not None else root
    return base / target[len("gdrive:"):]


#: Flags whose next word is a value, not a path (#364: `--transfers 16` must not be
#: read as a source named "16").
_VALUE_FLAGS = {
    "--files-from", "--include", "--exclude", "--include-from", "--exclude-from",
    "--filter", "--filter-from", "--transfers", "--checkers", "--max-size", "--min-size",
    "--max-age", "--min-age", "--bwlimit", "--log-level", "--log-file", "--stats",
    "--stats-unit", "--stats-file",
}


def positionals(params):
    """The words that are not options - the source and destination of a command."""
    out, i = [], 0
    while i < len(params):
        if params[i] in _VALUE_FLAGS:
            i += 2
            continue
        if params[i].startswith("--"):
            i += 1
            continue
        out.append(params[i])
        i += 1
    return out


def matches(rel: str, pattern: str) -> bool:
    """rclone's glob: `*` and `?` stay inside one path component (#364)."""
    out, i = "", 0
    while i < len(pattern):
        if pattern[i:i + 2] == "**":
            out += ".*"
            i += 2
            continue
        char = pattern[i]
        if char == "*":
            out += "[^/]*"
        elif char == "?":
            out += "[^/]"
        else:
            out += re.escape(char)
        i += 1
    return re.match("^" + out + "$", rel) is not None


def log_copies(src: Path, names: list[str]) -> None:
    """One copies.log row for what a download really moved (#364)."""
    with open(remote.parent / "copies.log", "a") as f:
        f.write(json.dumps({"src": str(src), "files": [
            {"name": rel, "size": (src / rel).stat().st_size,
             "mtime": (src / rel).stat().st_mtime} for rel in names]}) + "\n")


if cmd == "mkdir":
    make_dirs(resolve(params[0]))
elif cmd == "lsjson":
    base = resolve(params[0], read=True)
    if not base.exists():
        # #152: a real rclone exits 3 for a folder that is not there. The default
        # stays rc=1 + the words older tests match; with the switch the message says
        # "object not found", so only the returncode tells it from a failed look.
        if os.environ.get("FAKE_RCLONE_NOT_FOUND_RC") == "3":
            fail("error listing: object not found", rc=3)
        fail("error listing: directory not found")
    recursive = "-R" in params
    # #152: a whole listing that silently leaves a folder out, while the folder itself
    # is still there - the Drive error the directed look exists for. Comma-separated
    # names, and only in the recursive listing: `lsjson gdrive:sessions/<ulid>` still
    # sees the folder, which is what makes it a directed look.
    omit = {name for name in os.environ.get("FAKE_RCLONE_OMIT", "").split(",") if name}
    # #155: files the whole listing leaves out while the folder's own listing sees
    # them - a listing that lost a file, not a folder. Only recursive listings.
    omit_files = {name for name in os.environ.get("FAKE_RCLONE_OMIT_FILES", "").split(",") if name}
    if (omit or omit_files) and recursive:
        # FAKE_RCLONE_OMIT_FROM=N: leave them out only from the Nth whole listing on, so
        # a test can break the second (re-check) listing and leave the first intact.
        nth = int(os.environ.get("FAKE_RCLONE_OMIT_FROM", "1"))
        files_nth = int(os.environ.get("FAKE_RCLONE_OMIT_FILES_FROM", "1"))
        counter = remote.parent / "listings.count"
        calls = int(counter.read_text()) + 1 if counter.exists() else 1
        counter.write_text(str(calls))
        if calls < nth:
            omit = set()
        if calls < files_nth:
            omit_files = set()
    out = []
    items = base.rglob("*") if recursive else base.iterdir()
    for p in sorted(items):
        rel = p.relative_to(base)
        if omit and rel.parts[0] in omit:
            continue
        if recursive and omit_files and p.is_file() and rel.name in omit_files:
            continue
        if "--dirs-only" in params and not p.is_dir():
            continue
        if "--files-only" in params and not p.is_file():
            continue
        entry = {"Path": str(p.relative_to(base)), "Name": p.name, "IsDir": p.is_dir(), "ID": p.name}
        if p.is_file():
            import datetime as _dt
            entry["ModTime"] = _dt.datetime.fromtimestamp(
                p.stat().st_mtime, _dt.timezone.utc).isoformat().replace("+00:00", "Z")
            try:
                entry["ID"] = file_id_of(p)     # #1069: the file's own ID
            except ValueError:          # outside the remote (a local path)
                pass
            if os.environ.get("FAKE_RCLONE_NO_FILE_ID"):
                entry.pop("ID", None)
        if p.is_dir():
            try:
                entry["ID"] = folder_id_of(p)
            except ValueError:          # outside the remote (a local path)
                pass
            no_id = os.environ.get("FAKE_RCLONE_NO_DIR_ID")
            if no_id == "all" or (no_id and "--dirs-only" not in params and "--files-only" not in params):
                del entry["ID"]
        if p.is_file() and "--hash" in params:
            entry["Hashes"] = {"md5": hashlib.md5(p.read_bytes()).hexdigest()}
        out.append(entry)
    dup = os.environ.get("FAKE_RCLONE_DUP")
    if dup and "--dirs-only" in params and params[0] == "gdrive:":
        out.append({"Path": dup, "Name": dup, "IsDir": True, "ID": dup + "-dup"})
    print(json.dumps(out))
elif cmd == "copyto":
    src, dst = params[0], params[1]
    src_p = resolve(src, read=True) or Path(src)
    dst_p = resolve(dst) or Path(dst)
    if not src_p.exists():
        fail("source not found")
    make_dirs(dst_p.parent)
    if os.environ.get("FAKE_RCLONE_PARTIAL_HANG") and os.environ["FAKE_RCLONE_PARTIAL_HANG"] in " ".join(args):
        import time
        data = src_p.read_bytes()
        dst_p.write_bytes(data[: max(1, len(data) // 2)])     # half a file, then a transfer that never ends
        time.sleep(600)
    if resolve(dst) is not None and os.environ.get("FAKE_RCLONE_GATE"):
        import tempfile
        fd, tmp = tempfile.mkstemp(dir=dst_p.parent, prefix=STAGING)
        os.close(fd)
        try:
            shutil.copy2(src_p, tmp)
            _created(dst_p)
            os.replace(tmp, dst_p)
        finally:
            Path(tmp).unlink(missing_ok=True)
    else:
        _created(dst_p)
        shutil.copy2(src_p, dst_p)
elif cmd == "copy" and "--files-from" in params:
    # local -> Drive, one call for a whole batch (local-first-writes M4); the other
    # direction is several files down from the remote (#256)
    src = resolve(params[0]) or Path(params[0])
    dst = resolve(params[1]) or Path(params[1])
    listed = Path(params[params.index("--files-from") + 1]).read_text().split()
    # rclone 1.69 skips a listed name the remote source lacks and still exits 0 (#256)
    silent = bool(os.environ.get("FAKE_RCLONE_FILES_FROM_SILENT")) and resolve(params[0]) is not None
    with open(remote.parent / "copies.log", "a") as f:
        f.write(json.dumps({"src": str(src), "files": [
            {"name": rel, "size": (src / rel).stat().st_size if (src / rel).exists() else None,
             "mtime": (src / rel).stat().st_mtime if (src / rel).exists() else None}
            for rel in listed]}) + "\n")
    partial = int(os.environ.get("FAKE_RCLONE_FILES_FROM_PARTIAL") or 0)
    if partial and resolve(params[0]) is not None and len(listed) > partial:
        listed = listed[:partial]
        for rel in listed:
            make_dirs((dst / rel).parent)
            _created(dst / rel)
            shutil.copy2(src / rel, dst / rel)
        if os.environ.get("FAKE_RCLONE_FILES_FROM_PARTIAL_HANG"):      # #835 C-6: stops, but never exits
            _hang_here()
        fail(os.environ.get("FAKE_RCLONE_FILES_FROM_PARTIAL_MESSAGE",
                            f"files-from copy stopped after {partial} files"))
    for rel in listed:
        if not (src / rel).exists():
            if silent:
                continue
            fail(f"source not found: {rel}")
        make_dirs((dst / rel).parent)
        if os.environ.get("FAKE_RCLONE_PARTIAL_HANG") and os.environ["FAKE_RCLONE_PARTIAL_HANG"] in " ".join(args):
            import time
            data = (src / rel).read_bytes()
            (dst / rel).write_bytes(data[: max(1, len(data) // 2)])   # half a file, then never ends
            time.sleep(600)
        _created(dst / rel)
        shutil.copy2(src / rel, dst / rel)
elif cmd == "delete" and "--files-from" in params:
    # the superseded raws, gone in one call
    dst = resolve(params[0])
    listed = Path(params[params.index("--files-from") + 1]).read_text().split()
    for rel in listed:
        target = dst / rel
        if target.is_file():
            target.unlink()
            forget_ids(target)          # #1069: a deleted file's ID goes with it
        parent = target.parent
        while parent != dst and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
elif (cmd == "copy" and len(positionals(params)) >= 2
      and resolve(positionals(params)[0]) is not None):
    # remote -> local, list-style (#364): the whole source tree, filtered by --include.
    # Checked before the local -> remote branch: a download without --files-from used
    # to fall through to it, copy nothing and still exit 0 (a false green).
    pos = positionals(params)
    src, dst = resolve(pos[0]), Path(pos[1])
    included = [params[n + 1] for n, p in enumerate(params) if p == "--include"]
    excluded = [params[n + 1] for n, p in enumerate(params) if p == "--exclude"]
    checksum = "--checksum" in params
    limit = int(os.environ.get("FAKE_RCLONE_BULK_PARTIAL") or 0)
    copied = []
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src).as_posix()
        if included and not any(matches(rel, pat) for pat in included):
            continue
        if any(matches(rel, pat) for pat in excluded):
            continue
        target = dst / rel
        if target.is_file():
            if checksum and (hashlib.md5(target.read_bytes()).hexdigest()
                             == hashlib.md5(path.read_bytes()).hexdigest()):
                continue          # --checksum: the shadow already has these bytes (#364)
            if not checksum and (target.stat().st_size == path.stat().st_size
                                 and int(target.stat().st_mtime) == int(path.stat().st_mtime)):
                continue          # rclone's default comparison: size and modtime
        if limit and len(copied) >= limit:
            log_copies(src, copied)
            if os.environ.get("FAKE_RCLONE_BULK_PARTIAL_HANG"):    # #744: stops, but never exits
                _hang_here()
            fail(f"bulk copy stopped after {limit} files")
        make_dirs(target.parent)
        _created(target)
        shutil.copy2(path, target)
        copied.append(rel)
    log_copies(src, copied)
elif cmd == "copy":          # a local tree up to the remote, same names overwritten (agora sync)
    src, dst = Path(params[0]), resolve(params[1])
    excluded = [params[n + 1] for n, p in enumerate(params) if p == "--exclude"]
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src).as_posix()
        if path.is_file() and not any(rel == e or rel.startswith(e.rstrip("*")) for e in excluded):
            make_dirs((dst / rel).parent)
            _created(dst / rel)
            shutil.copy2(path, dst / rel)
elif cmd == "deletefile":
    target = resolve(params[0])
    if not target.is_file():
        fail("error: object not found")      # what rclone says, so callers can match on it
    target.unlink()
    forget_ids(target)
elif cmd == "purge":
    target = resolve(params[0])
    if not target.is_dir():
        fail("error: directory not found")   # ditto
    shutil.rmtree(target)
    forget_ids(target)
else:
    fail(f"fake rclone does not support {cmd}")


def clean_after():
    """Another machine's ordinary cleanup, placed exactly between two calls.

    It deletes the old raws it replaced and puts its own new raw in, while our
    uploader is between its raws copy and its session.md copy (#155, 非阻擋 1).
    """
    trigger = os.environ.get("FAKE_RCLONE_CLEAN_AFTER")
    if not trigger:
        return
    try:
        spec = json.loads(Path(trigger).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not _should_fail(spec["after"]):
        return
    Path(trigger).unlink(missing_ok=True)   # one shot, before the work below
    folder = root / spec["folder"]
    for name in spec.get("remove", []):
        (folder / name).unlink(missing_ok=True)
        forget_ids(folder / name)
    for name, text in spec.get("add", {}).items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")


def purge_after():
    """Another machine's delete, placed exactly between two calls (see the docstring)."""
    trigger = os.environ.get("FAKE_RCLONE_PURGE_AFTER")
    if not trigger:
        return
    try:
        spec = json.loads(Path(trigger).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not _should_fail(spec["after"]):
        return
    Path(trigger).unlink(missing_ok=True)   # one shot, before the work below
    shutil.rmtree(root / spec["purge"], ignore_errors=True)
    forget_ids(root / spec["purge"])


clean_after()
purge_after()
if not os.environ.get("FAKE_RCLONE_GATE"):
    snapshot()
