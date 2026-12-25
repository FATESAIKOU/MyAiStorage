"""#729 per-ID publish results: one JSON line per ID per batch, appended to `<state>/publish-results.jsonl`.

The recorder is a pure side channel: `store._upload_batch` registers the three events that
decide an ID's fate (quarantined, rescued, sent) and `upload_batch` flushes once in a
`finally`, so every return and every exception leaves its lines. It reads `publish.REFUSED`
and changes nothing in it. Nothing here judges a lease.

The file is append-only and the reader never locks anything: `read_new` is the executable
definition of the contract (design docs/design-notes/729-publish-results-jsonl.md, C-6).

The same `finally` also keeps `<state>/outbox-errors.json` (#744 PR-D, C-49; `outbox_errors`): the kind of
the failure that stopped this batch, for each ID still waiting. `publish-results.jsonl` gets no new field.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
from pathlib import Path

from agora import outbox_errors

RESULTS_FILE = "publish-results.jsonl"       # relative to the state directory (capabilities names it too)
ROLLED_FILE = RESULTS_FILE + ".1"
MAX_BYTES = 1 << 20                          # above this the background uploader rolls the file over
OWNER_MAX_BYTES = 256                        # a longer owner is recorded as null, so a line stays < 4096 B
VERSION = 1

_warned = False                              # one write-failure warning per process (C-4)
_warned_errors = False                       # the same for `outbox-errors.json` (#744 C-49)


def _warn_once(why: object) -> None:
    global _warned
    if not _warned:
        _warned = True
        from agora import store
        store.warn(f"發佈結果寫不進 {RESULTS_FILE}（不影響發佈）：{why}")


def _owner() -> str | None:
    """The lease owner this batch runs as: `lease.owner_id()` (#728), so it follows whatever names the owner."""
    from agora import lease
    try:
        owner = lease.owner_id()
    except ValueError:
        return None
    return owner if len(owner.encode("utf-8")) <= OWNER_MAX_BYTES else None


def _stamp() -> str:
    from agora import store
    return dt.datetime.fromtimestamp(store.now(), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _last_g(path: Path) -> int | None:
    """The `g` of the last complete line of `path`, read from the tail; None when there is none."""
    try:
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            f.seek(max(0, size - 16384))
            tail = f.read()
    except OSError:
        return None
    for line in reversed(tail.split(b"\n")):
        try:
            g = json.loads(line)["g"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(g, int) and not isinstance(g, bool):
            return g
    return None


def current_generation(state: Path) -> int:
    """The `g` a line appended now carries.

    The main file's own last `g`; with no main file (the first line ever, or just after a
    roll-over) the rolled file's last `g` plus one; with neither, 1. Never taken from the
    clock: `g` must only grow. When no `g` can be read at all the answer may repeat an older
    one - the reader treats a `g` that goes backwards as `lost` (see `read_new`).
    """
    g = _last_g(state / RESULTS_FILE)
    if g is not None:
        return g
    return (_last_g(state / ROLLED_FILE) or 0) + 1


def append_line(path: Path, line: bytes) -> None:
    """One `os.write` to an `O_APPEND` fd: lines of concurrent writers never interleave or overwrite."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def roll_if_large(paths) -> None:
    """Background uploader only, right after it took `upload.lock`: past 1 MiB the file becomes `.1`.

    Checked once per lock acquisition (each turn of `background.run`'s outer loop), not per batch,
    so a run with many batches may pass the limit a little. Only one generation is kept; the
    next line appended starts the new file with `g` + 1 (`current_generation`). Never truncates.
    """
    main = paths.state / RESULTS_FILE
    try:
        if main.stat().st_size > MAX_BYTES:
            os.replace(main, paths.state / ROLLED_FILE)
    except OSError:
        pass


class ResultRecorder:
    """Collects the events of one `_upload_batch` and writes one line per ID at `flush`."""

    def __init__(self, paths, *, background: bool):
        self.paths = paths
        self.mode = "background" if background else "foreground"
        self.batch = secrets.token_hex(4)
        self._ids: list[str] = []
        self._events: dict[str, tuple[str, str | None]] = {}      # ulid -> (result, rescued_as)
        self._failure: str | None = None                          # #744 C-49: kind of the last failure of this batch

    def begin(self, ulids) -> None:
        """The IDs in the outbox when the batch started: the lines this batch owes."""
        self._ids = sorted(ulids)

    def quarantined(self, ulid: str) -> None:
        self._events.setdefault(ulid, ("quarantined", None))

    def rescued(self, old: str, new: str | None) -> None:
        if new:                       # None: not rescued, the entry stays and is `waiting`
            self._events[old] = ("rescued", new)

    def sent(self, ulid: str) -> None:
        self._events[ulid] = ("sent", None)           # sent wins over anything else registered

    def terminal(self) -> set[str]:
        """IDs that reached a terminal state (`sent`, `quarantined`, `rescued`) in this batch (#880)."""
        return {u for u, (result, _) in self._events.items() if result in ("sent", "quarantined", "rescued")}

    def failed(self, err: object) -> None:
        """#744 C-49: the batch was stopped or held back by `err`; anything but a `StoreError` (or None) is ignored.

        A batch-level fact: it is recorded for every ID of the batch that is still waiting. `not-found` is `other`."""
        from agora import store
        if isinstance(err, store.StoreError):
            kind = store.classify(err)
            self._failure = "other" if kind == "not-found" else kind

    def rows(self, g: int, refused: dict) -> list[dict]:
        owner = _owner()
        ts = _stamp()
        out = []
        for ulid in self._ids:
            result, rescued_as = self._events.get(ulid) or (None, None)
            code = None
            if result is None:
                code = refused.get(ulid)
                result = "refused" if code else "waiting"
            row = {"v": VERSION, "ts": ts, "batch": self.batch, "id": f"agora:{ulid}", "result": result,
                   "code": code, "g": g, "owner": owner, "mode": self.mode}
            if result == "rescued":
                row["rescued_as"] = rescued_as            # `_rescue_deleted`'s return value, as is
            out.append(row)
        return out

    def flush(self) -> None:
        """Write the lines. Never raises: a failure is one warning, the publish result stays as it is."""
        if not self._ids:
            return
        try:
            from agora import publish
            self.paths.state.mkdir(parents=True, exist_ok=True)
            rows = self.rows(current_generation(self.paths.state), dict(publish.REFUSED))
            for row in rows:
                append_line(self.paths.state / RESULTS_FILE, (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
        except Exception as e:                                        # noqa: BLE001 - a side channel must not break a publish
            _warn_once(e)
        finally:
            self._flush_errors()
            self._ids = []

    def _flush_errors(self) -> None:
        """#744 C-49: `outbox-errors.json` holds only IDs still waiting. Never raises: a failure is one warning."""
        global _warned_errors
        try:
            from agora import publish, store
            state = self.paths.state
            status, old = outbox_errors.read(state)
            left = self.terminal()
            refused = set(publish.REFUSED)                  # C-49: a lease refusal is said by the `refused` row, never by this file
            keep = {u: e for u, e in old.items() if u not in left and store._outbox_pending(self.paths, u)}
            if self._failure:
                at = int(store.now())
                keep.update({u: {"kind": self._failure, "at": at}
                             for u in self._ids if u not in left and u not in refused and store._outbox_pending(self.paths, u)})
            if keep != old or status == "invalid":          # a broken file is replaced, a missing one stays missing
                outbox_errors.write(state, keep)
        except Exception as e:                                        # noqa: BLE001 - a side channel must not break a publish
            if not _warned_errors:
                _warned_errors = True
                from agora import store
                store.warn(f"outbox 錯誤種類寫不進 {outbox_errors.FILE}（不影響上傳）：{e}")


# --- reader (reference implementation of the contract; never locks, renames or stats a path) ---

def _scan(fd: int, start: int) -> tuple[list[dict], int]:
    """(rows, offset after the last complete line) of one open fd, from `start`; a half line waits."""
    size = os.fstat(fd).st_size
    data = os.pread(fd, max(0, size - start), start) if size > start else b""
    end = data.rfind(b"\n") + 1
    rows = []
    for line in data[:end].split(b"\n"):
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows, start + end


def _generation(fd: int) -> int | None:
    """The `g` the file's content says (its first complete line); never the inode."""
    head = os.pread(fd, 8192, 0)
    for line in head.split(b"\n")[:-1]:
        try:
            g = json.loads(line)["g"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(g, int) and not isinstance(g, bool):
            return g
    return None


def _open(path: Path) -> int | None:
    try:
        return os.open(path, os.O_RDONLY)
    except OSError:
        return None


def read_new(state_dir, cursor):
    """New rows since `cursor` -> (rows, cursor, lost).

    `cursor` is None the first time, else the `(g, offset)` this returned last. `lost` is True when
    rows may be missing (rolled over twice since the last read, an offset past the end of its file,
    or a `g` that went backwards); the caller then fills in from the outbox and the remote and never
    reads a missing line as "no result". Rows are appended order, `.1` before the main file; take the
    last row of each `id` as its result (`latest`). All reading is from file descriptors opened up
    front - the main file first, so a roll-over in between leaves both descriptors on the same content.
    """
    state = Path(state_dir)
    fd_main = _open(state / RESULTS_FILE)
    fd_old = _open(state / ROLLED_FILE)
    try:
        g_main = _generation(fd_main) if fd_main is not None else None
        g_old = _generation(fd_old) if fd_old is not None else None
        if fd_old is not None and g_old is not None and g_old == g_main:
            os.close(fd_old)                                  # the same file seen under both names
            fd_old, g_old = None, None
        tg, toff = cursor if cursor else (None, 0)
        rows: list[dict] = []
        lost = False
        out = cursor

        def take(fd, start):
            got, off = _scan(fd, start)
            rows.extend(got)
            return off

        if tg is None:
            sources = [(fd_old, g_old), (fd_main, g_main)]
            start_at = {}
        elif g_old == tg:
            sources = [(fd_old, g_old), (fd_main, g_main)]
            start_at = {0: toff}
        elif g_main == tg:
            sources = [(None, None), (fd_main, g_main)]
            start_at = {1: toff}
        else:
            lost = True                                       # neither file is the generation we followed
            sources = [(fd_old, g_old), (fd_main, g_main)]
            start_at = {}
        for idx, (fd, g) in enumerate(sources):
            if fd is None or g is None:
                continue
            start = start_at.get(idx, 0)
            if start and start > os.fstat(fd).st_size:
                lost, start = True, 0                         # offset past the end: not the file we followed
            if tg is not None and g_old == tg and idx == 1 and g != tg + 1:
                lost = True                                   # a generation went by between .1 and main
            off = take(fd, start)
            out = (g, off)
        return rows, out, lost
    finally:
        for fd in (fd_main, fd_old):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass


def latest(rows) -> dict:
    """The result of each ID: the last row that names it."""
    return {row["id"]: row for row in rows if isinstance(row, dict) and "id" in row}
