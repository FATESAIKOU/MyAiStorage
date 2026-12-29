"""The graph index: one SQLite file of derived data (rebuildable from agora).

Location and permission rules live here (C-14): a state directory outside /tmp,
the file 0600. No other module opens the database file itself.
"""

from __future__ import annotations

import fcntl
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Mapping

STATE_DIR_ENV = "MEMRECALL_STATE_DIR"
DB_NAME = "index.sqlite3"
NEW_NAME = DB_NAME + ".new"      # a rebuild is written here and swapped in whole (C-26)
LOCK_NAME = "index.lock"
SCRUB_META = "fts_scrub_pending"   # #833: set with every delete that leaves FTS5 segments to merge away
SCHEMA_VERSION = 3   # 3: node_roles, edges, refs, dropped (#738 PR-2)
SCOPE_META, SCOPE_RULE_META = "index_scope", "index_scope_rule"   # #833; a file without them is `all`, `-`
SCOPE_ALL, SCOPE_NO_RULE = "all", "-"
DEFERRED_NOTE = "deferred"   # unindexed only because the round's show budget ran out (C-22)
INDEX_INCOMPLETE = "索引不完整"
INDEX_COMPLETE = "索引完整"
# Tests replace this to move the rule off the real /tmp (pytest's own directories live there).
FORBIDDEN_ROOTS: tuple[str, ...] = ("/tmp",)

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    ulid TEXT PRIMARY KEY,
    relation TEXT, role TEXT,     -- `role`: display only (smallest of node_roles); never a graph input
    tags TEXT NOT NULL DEFAULT '[]',
    created_at TEXT, updated_at TEXT, title TEXT,
    body_sha256 TEXT, list_fp TEXT,
    state TEXT NOT NULL,          -- active | unindexed | deleted
    note TEXT,                    -- why unindexed (a short code)
    block_reason TEXT,            -- credential pattern names and counts, never content
    deleted_at INTEGER, indexed_at INTEGER,
    last_try_round INTEGER        -- round number of the last show attempt (C-22 rotation)
);
CREATE TABLE IF NOT EXISTS chunks (ulid TEXT NOT NULL, seq INTEGER NOT NULL, text TEXT NOT NULL,
                                   PRIMARY KEY (ulid, seq));
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(ulid UNINDEXED, seq UNINDEXED, text,
                                                         tokenize='trigram');
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS node_roles (ulid TEXT NOT NULL, role TEXT NOT NULL, PRIMARY KEY (ulid, role));
CREATE TABLE IF NOT EXISTS edges (src TEXT NOT NULL, dst TEXT NOT NULL, kind TEXT NOT NULL,
                                  evidence TEXT, derived_at INTEGER, PRIMARY KEY (src, dst, kind));
CREATE INDEX IF NOT EXISTS edges_dst ON edges (dst);
-- what E3/E4 found in a node's title or body, kept even when the target is not (yet) a node
CREATE TABLE IF NOT EXISTS refs (src TEXT NOT NULL, part TEXT NOT NULL, kind TEXT NOT NULL,
                                 target TEXT NOT NULL, evidence TEXT,
                                 PRIMARY KEY (src, part, kind, target));
CREATE TABLE IF NOT EXISTS dropped (role TEXT NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL,
                                    reason TEXT NOT NULL, PRIMARY KEY (role, src, dst));
"""


class StateDirError(Exception):
    """The state directory cannot be used (C-14); the CLI turns this into exit 3."""


def _under_forbidden(path: Path) -> bool:
    for root in FORBIDDEN_ROOTS:
        r = Path(os.path.realpath(root))
        if path == r or r in path.parents:
            return True
    return False


def resolve_state_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get(STATE_DIR_ENV):
        base = Path(env[STATE_DIR_ENV])
    elif env.get("XDG_STATE_HOME"):
        base = Path(env["XDG_STATE_HOME"]) / "memrecall"
    elif env.get("HOME"):
        base = Path(env["HOME"]) / ".local" / "state" / "memrecall"
    else:
        raise StateDirError("no state directory: set MEMRECALL_STATE_DIR or HOME")
    if not base.is_absolute():
        raise StateDirError(f"state directory must be absolute: {base}")
    real = Path(os.path.realpath(base))
    if _under_forbidden(real):
        raise StateDirError(f"state directory must not be under /tmp: {base}")
    return real


class IndexLock:
    """`index.lock` in the state directory: one `index` run at a time (C-28). A non-blocking
    flock, so a second run learns at once that it must not start; the OS drops it with the process."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self._fd: int | None = None

    def acquire(self, wait_s: float = 0) -> bool:
        try:
            self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.state_dir / LOCK_NAME, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError as exc:
            raise StateDirError(f"cannot open the index lock: {type(exc).__name__}") from None
        try:
            os.fchmod(fd, 0o600)
        except OSError as exc:
            os.close(fd)
            raise StateDirError(f"cannot take the index lock: {type(exc).__name__}") from None
        deadline = time.monotonic() + max(0.0, wait_s)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    os.close(fd)
                    return False
                time.sleep(min(0.2, remaining))
                continue
            except OSError as exc:
                os.close(fd)
                raise StateDirError(f"cannot take the index lock: {type(exc).__name__}") from None
            self._fd = fd
            return True

    def mark_open(self) -> None:
        if self._fd is None:
            raise StateDirError("cannot mark the index lock: not held")
        try:
            os.ftruncate(self._fd, 0)
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.write(self._fd, b"open\n")
        except OSError as exc:
            raise StateDirError(f"cannot write the index lock: {type(exc).__name__}") from None

    def mark_done(self) -> None:
        if self._fd is None:
            raise StateDirError("cannot clear the index lock: not held")
        try:
            os.ftruncate(self._fd, 0)
            os.lseek(self._fd, 0, os.SEEK_SET)
        except OSError as exc:
            raise StateDirError(f"cannot clear the index lock: {type(exc).__name__}") from None

    @staticmethod
    def unfinished(state_dir: Path) -> bool:
        try:
            st = os.stat(Path(state_dir) / LOCK_NAME)
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return st.st_size > 0

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


class Store:
    def __init__(self, state_dir: Path, *, create: bool = True, readonly: bool = False,
                 scope: tuple[str, str] | None = None):
        """`readonly=True` (the query side, PR-3): the file must exist and carry the current
        schema; it is opened `mode=ro` and `query_only`, never created, tightened, rebuilt or written.

        `scope=(canonical, rule)` (#833, the writing side): the file records what it covers; a file
        that covers something else is rebuilt beside (C-26). The rule only counts for a scope with
        `role:` items (rule != `-`). Without `scope` an existing file is taken as it is and a new one
        is `all`."""
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / DB_NAME
        if _under_forbidden(Path(os.path.realpath(self.state_dir))):
            raise StateDirError(f"state directory must not be under /tmp: {self.state_dir}")
        if _under_forbidden(Path(os.path.realpath(self.path))):   # an index symlinked into /tmp
            raise StateDirError(f"index file must not resolve under /tmp: {self.path}")
        self._pending: Path | None = None   # a rebuild in progress: the `.new` file not yet swapped in
        new = not self.path.exists()
        if readonly:
            self._open_readonly(new)
            return
        if new:
            if not create:
                raise StateDirError("no index yet: run `memrecall index`")
            self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        try:
            os.chmod(self.state_dir, 0o700)
            os.chmod(self.path, 0o600)
        except OSError as exc:
            raise StateDirError(f"cannot tighten permissions: {type(exc).__name__}") from None
        try:
            self.db = self._connect_rw(self.path)
            if not new:
                try:
                    row = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                except sqlite3.Error:
                    row = None
                if row is None or row[0] != str(SCHEMA_VERSION) or self._scope_differs(scope):
                    self.db.close()
                    if not create:
                        raise StateDirError("index version mismatch: rerun memrecall index")
                    # build the replacement beside the old file; `commit_rebuild` swaps it in (C-26)
                    fresh = self.state_dir / NEW_NAME
                    for stale in (fresh, fresh.with_name(NEW_NAME + "-journal")):
                        stale.unlink(missing_ok=True)
                    os.close(os.open(fresh, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                    self._pending = fresh
                    self.db = self._connect_rw(fresh)
                    new = True
            self.db.executescript(SCHEMA)
            if new:
                canonical, rule = scope or (SCOPE_ALL, SCOPE_NO_RULE)
                self.db.execute("BEGIN")      # the schema version and what the file covers go in together
                try:
                    self.set_meta("schema_version", str(SCHEMA_VERSION))
                    self.set_meta(SCOPE_META, canonical)
                    self.set_meta(SCOPE_RULE_META, rule)
                    self.db.execute("COMMIT")
                except BaseException:
                    self.db.execute("ROLLBACK")
                    raise
            self.scrub_fts()      # a run that stopped after its deletes and before the scrub finishes it now
        except sqlite3.Error as exc:
            raise StateDirError(f"index unusable: {type(exc).__name__}") from None

    @staticmethod
    def _connect_rw(path: Path) -> sqlite3.Connection:
        """A writing connection. `secure_delete` makes SQLite overwrite what a DELETE frees, so a
        node that left the scope (`descope`) leaves no text in the file's bytes (#833)."""
        db = sqlite3.connect(path, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete=ON")
        return db

    def scrub_fts(self) -> None:
        """FTS5 keeps a deleted row's trigrams in its index segments until they are merged away, and
        `PRAGMA secure_delete` does not reach them. `descope` and `hard_delete` leave `SCRUB_META` in
        the same transaction as their deletes; this merges all segments into one (`optimize`, which
        drops the deleted entries; `secure_delete` then overwrites the pages it frees) and clears the
        flag in the same transaction, so a stop at any point is redone by the next call (#833).
        No flag, nothing to do: a round without deletes costs nothing."""
        if self.get_meta(SCRUB_META) is None:
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")
            self.db.execute("DELETE FROM meta WHERE key=?", (SCRUB_META,))
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def _scope_differs(self, scope: tuple[str, str] | None) -> bool:
        if scope is None:
            return False
        have, have_rule = self.index_scope()
        return have != scope[0] or (scope[1] != SCOPE_NO_RULE and have_rule != scope[1])

    def index_scope(self) -> tuple[str, str]:
        """(canonical scope, rule) this file covers; a file from before #833 covers `all`."""
        return (self.get_meta(SCOPE_META) or SCOPE_ALL, self.get_meta(SCOPE_RULE_META) or SCOPE_NO_RULE)

    def _open_readonly(self, missing: bool) -> None:
        if missing:
            raise StateDirError("no index yet: run `memrecall index`")
        try:
            self.db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, isolation_level=None)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA query_only=ON")
            row = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        except sqlite3.Error as exc:
            raise StateDirError(f"index unusable: {type(exc).__name__}: rerun memrecall index") from None
        if row is None or row[0] != str(SCHEMA_VERSION):
            self.db.close()
            raise StateDirError("index version mismatch: rerun memrecall index")

    def commit_rebuild(self) -> None:
        """Swap a finished rebuild in (`os.replace`, atomic); until then the old file is untouched.
        Nothing to do when this store was not a rebuild."""
        if self._pending is None:
            return
        try:
            os.replace(self._pending, self.path)
        except OSError as exc:
            raise StateDirError(f"cannot swap in the rebuilt index: {type(exc).__name__}") from None
        self._pending = None

    def close(self) -> None:
        self.db.close()
        if self._pending is not None:                  # an unfinished rebuild is thrown away
            for part in (self._pending, self._pending.with_name(NEW_NAME + "-journal")):
                part.unlink(missing_ok=True)
            self._pending = None

    @contextmanager
    def read_txn(self):
        """One read transaction: every read inside sees the same committed state (C-29)."""
        self.db.execute("BEGIN")
        try:
            yield
        finally:
            self.db.execute("ROLLBACK")

    # --- meta -------------------------------------------------------------
    def set_meta(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

    def get_meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    # --- nodes ------------------------------------------------------------
    def node(self, ulid: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM nodes WHERE ulid=?", (ulid,)).fetchone()

    def all_ulids(self) -> set[str]:
        return {r["ulid"] for r in self.db.execute("SELECT ulid FROM nodes")}

    def upsert_node(self, ulid: str, **fields) -> None:
        """`roles=[...]` replaces the node's rows in `node_roles` (and the display `role`)."""
        cur = self.node(ulid)
        if cur is None:
            self.db.execute("INSERT INTO nodes (ulid, state) VALUES (?, 'unindexed')", (ulid,))
        if "roles" in fields:
            roles = sorted(set(fields.pop("roles")))
            if cur is None or self.roles_of(ulid) != set(roles):
                self.db.execute("DELETE FROM node_roles WHERE ulid=?", (ulid,))
                self.db.executemany("INSERT INTO node_roles VALUES (?, ?)", [(ulid, r) for r in roles])
            fields["role"] = roles[0] if roles else None
        if cur is not None:
            fields = {k: v for k, v in fields.items() if cur[k] != v}
        if fields:
            cols = ", ".join(f"{k}=?" for k in fields)
            self.db.execute(f"UPDATE nodes SET {cols} WHERE ulid=?", (*fields.values(), ulid))

    def replace_chunks(self, ulid: str, texts: list[str]) -> None:
        self.drop_chunks(ulid)
        for seq, text in enumerate(texts):
            self.db.execute("INSERT INTO chunks VALUES (?, ?, ?)", (ulid, seq, text))
            self.db.execute("INSERT INTO chunks_fts (ulid, seq, text) VALUES (?, ?, ?)",
                            (ulid, seq, text))

    def drop_chunks(self, ulid: str) -> None:
        self.db.execute("DELETE FROM chunks WHERE ulid=?", (ulid,))
        self.db.execute("DELETE FROM chunks_fts WHERE ulid=?", (ulid,))

    def hard_delete(self, ulid: str) -> None:
        self.db.execute("BEGIN IMMEDIATE")     # the deletes and the scrub flag go in together
        try:
            self.drop_chunks(ulid)
            self.db.execute("DELETE FROM node_roles WHERE ulid=?", (ulid,))
            self.db.execute("DELETE FROM refs WHERE src=?", (ulid,))
            self.db.execute("DELETE FROM edges WHERE src=? OR dst=?", (ulid, ulid))
            self.db.execute("DELETE FROM nodes WHERE ulid=?", (ulid,))
            self.set_meta(SCRUB_META, "1")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def descope(self, ulid: str) -> None:
        """A node that left the scope (#833): only its own data goes. Edges that start at it go; so do
        derived edges that point at it (they are recomputed every round). A child's E1 edge into it
        stays, as its child's own edge, but loses the evidence: the parent is outside now."""
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.drop_chunks(ulid)
            self.db.execute("DELETE FROM node_roles WHERE ulid=?", (ulid,))
            self.db.execute("DELETE FROM refs WHERE src=?", (ulid,))
            self.db.execute("DELETE FROM edges WHERE src=? OR (dst=? AND kind != 'derive')", (ulid, ulid))
            self.db.execute("UPDATE edges SET evidence=NULL WHERE dst=? AND kind='derive'", (ulid,))
            self.db.execute("DELETE FROM nodes WHERE ulid=?", (ulid,))
            self.set_meta(SCRUB_META, "1")
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def forget_evidence_outside(self, inside: set[str]) -> None:
        """E1 edges whose parent is not in `inside` keep no `raw_md5` of it (#833)."""
        rows = self.db.execute("SELECT src, dst FROM edges WHERE kind='derive' AND evidence IS NOT NULL").fetchall()
        self.db.executemany("UPDATE edges SET evidence=NULL WHERE src=? AND dst=? AND kind='derive'",
                            [(r["src"], r["dst"]) for r in rows if r["dst"] not in inside])

    def derive_edges_of(self, ulid: str) -> list[tuple[str, str | None]]:
        """E1 of one node as stored: (parent ulid, evidence)."""
        return [(r["dst"], r["evidence"]) for r in self.db.execute(
            "SELECT dst, evidence FROM edges WHERE src=? AND kind='derive' ORDER BY dst", (ulid,))]

    def chunk_texts(self, ulid: str) -> list[str]:
        return [r["text"] for r in self.db.execute(
            "SELECT text FROM chunks WHERE ulid=? ORDER BY seq", (ulid,))]

    def fts_hits(self, query: str) -> list[str]:
        """ULIDs whose chunks match (trigram: query of 3+ characters); for tests and PR-3."""
        phrase = '"' + query.replace('"', '""') + '"'
        return [r["ulid"] for r in self.db.execute(
            "SELECT DISTINCT ulid FROM chunks_fts WHERE chunks_fts MATCH ?", (phrase,))]

    # --- reading for queries (PR-3) --------------------------------------------
    def fts_scored(self, match: str) -> dict[str, tuple[float, str]]:
        """{ulid: (bm25 score, best chunk text)} for an FTS5 MATCH expression; the score is
        bm25's own (lower is better). Only chunks are searched: a title is not in the FTS (3.3)."""
        out: dict[str, tuple[float, str]] = {}
        for r in self.db.execute("SELECT ulid, text, bm25(chunks_fts) AS s FROM chunks_fts "
                                 "WHERE chunks_fts MATCH ? ORDER BY s, ulid, seq", (match,)):
            out.setdefault(r["ulid"], (r["s"], r["text"]))
        return out

    def fts_candidates(self, match: str, cap: int) -> list[tuple[str, int, str, float]]:
        """(ulid, seq, text, bm25) of the best `cap` chunks for an FTS5 MATCH expression."""
        return [(r["ulid"], r["seq"], r["text"], r["s"]) for r in self.db.execute(
            "SELECT ulid, seq, text, bm25(chunks_fts) AS s FROM chunks_fts WHERE chunks_fts MATCH ? "
            "ORDER BY s, ulid, seq LIMIT ?", (match, cap))]

    def like_candidates(self, terms: tuple[str, ...], cap: int, need: int = 1) -> list[tuple[str, int, str]]:
        """(ulid, seq, text) of chunks holding at least `need` of `terms` as substrings (no FTS: for
        terms under 3 characters); newest first (ULIDs sort by time), at most `cap`."""
        hit = " + ".join("(instr(lower(text), lower(?)) > 0)" for _ in terms)
        return [(r["ulid"], r["seq"], r["text"]) for r in self.db.execute(
            f"SELECT ulid, seq, text FROM chunks WHERE {hit} >= ? ORDER BY ulid DESC, seq LIMIT ?",
            (*terms, need, cap))]

    def title_matches(self, needle: str) -> list[str]:
        """Non-deleted nodes whose `nodes.title` contains `needle` (case-folded, ASCII)."""
        return [r["ulid"] for r in self.db.execute(
            "SELECT ulid FROM nodes WHERE state != 'deleted' AND title IS NOT NULL "
            "AND instr(lower(title), lower(?)) > 0 ORDER BY ulid", (needle,))]

    def live_nodes(self) -> dict[str, sqlite3.Row]:
        """Every node that is not soft-deleted (the only ones a query may return or walk through)."""
        return {r["ulid"]: r for r in self.db.execute("SELECT * FROM nodes WHERE state != 'deleted'")}

    def all_edges(self) -> list[tuple[str, str, str]]:
        """Every edge as (src, dst, kind); endpoints are not checked (an E1 dst may not be a node)."""
        return [tuple(r) for r in self.db.execute("SELECT src, dst, kind FROM edges ORDER BY kind, src, dst")]

    # --- graph (PR-2) -------------------------------------------------------
    def roles_of(self, ulid: str) -> set[str]:
        return {r["role"] for r in self.db.execute("SELECT role FROM node_roles WHERE ulid=?", (ulid,))}

    def set_derive_edges(self, ulid: str, edges: list[tuple[str, str | None]], now: int) -> None:
        """E1 of one node: (parent ulid, raw_md5) pairs; replaces what was stored for it."""
        self.db.execute("DELETE FROM edges WHERE src=? AND kind='derive'", (ulid,))
        self.db.executemany("INSERT OR REPLACE INTO edges VALUES (?, ?, 'derive', ?, ?)",
                            [(ulid, dst, md5, now) for dst, md5 in edges])

    def set_refs(self, ulid: str, part: str, refs: list[tuple[str, str, str]]) -> None:
        """(kind, target, evidence) found in `part` ('title' or 'body') of a node."""
        want = {(k, t): e for k, t, e in refs}
        have = {(r["kind"], r["target"]): r["evidence"] for r in self.db.execute(
            "SELECT kind, target, evidence FROM refs WHERE src=? AND part=?", (ulid, part))}
        if have == want:
            return
        self.db.execute("DELETE FROM refs WHERE src=? AND part=?", (ulid, part))
        self.db.executemany("INSERT OR REPLACE INTO refs VALUES (?, ?, ?, ?, ?)",
                            [(ulid, part, k, t, e) for k, t, e in refs])

    def drop_refs(self, ulid: str) -> None:
        self.db.execute("DELETE FROM refs WHERE src=?", (ulid,))

    def graph_input(self):
        """Plain data for `graph.derive_all`: nodes that are not deleted as
        {ulid: (roles, created_at)} (roles from `node_roles` only), the E1 edges, and the refs."""
        roles: dict[str, list[str]] = {}
        for r in self.db.execute("SELECT ulid, role FROM node_roles ORDER BY ulid, role"):
            roles.setdefault(r["ulid"], []).append(r["role"])
        nodes = {r["ulid"]: (tuple(roles.get(r["ulid"], ())), r["created_at"]) for r in
                 self.db.execute("SELECT ulid, created_at FROM nodes WHERE state != 'deleted'")}
        e1 = [(r["src"], r["dst"], r["evidence"]) for r in self.db.execute(
            "SELECT src, dst, evidence FROM edges WHERE kind='derive' ORDER BY src, dst")]
        refs = [(r["src"], r["kind"], r["target"], r["evidence"]) for r in self.db.execute(
            "SELECT src, kind, target, evidence FROM refs ORDER BY src, kind, target, part")]
        return nodes, e1, refs

    def apply_derived(self, edges: list[tuple[str, str, str, str | None]],
                      dropped: list[tuple[str, str, str, str]], now: int) -> None:
        """Make the derived edges (succeeds, cites, ticket) and the drop log exactly `edges` and
        `dropped`; rows that are already right keep their `derived_at`. Not E1."""
        self.db.execute("BEGIN IMMEDIATE")   # one transaction: a half-applied set is never visible (C-29)
        try:
            want = {(s, d, k): e for s, d, k, e in edges}
            have = {(r["src"], r["dst"], r["kind"]): r["evidence"] for r in self.db.execute(
                "SELECT src, dst, kind, evidence FROM edges WHERE kind != 'derive'")}
            for key in have.keys() - want.keys():
                self.db.execute("DELETE FROM edges WHERE src=? AND dst=? AND kind=?", key)
            for key, evidence in want.items():
                if key not in have or have[key] != evidence:
                    self.db.execute("INSERT OR REPLACE INTO edges VALUES (?, ?, ?, ?, ?)", (*key, evidence, now))
            self.db.execute("DELETE FROM dropped")
            self.db.executemany("INSERT INTO dropped VALUES (?, ?, ?, ?)", dropped)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def edge_rows(self, kind: str | None = None) -> list[tuple[str, str, str, str | None]]:
        q = "SELECT src, dst, kind, evidence FROM edges" + (" WHERE kind=?" if kind else "") + " ORDER BY kind, src, dst"
        return [tuple(r) for r in self.db.execute(q, (kind,) if kind else ())]

    def dropped_rows(self) -> list[tuple[str, str, str, str]]:
        return [tuple(r) for r in self.db.execute(
            "SELECT role, src, dst, reason FROM dropped ORDER BY role, src, dst")]

    def counts(self) -> dict[str, int]:
        q = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "nodes": q("SELECT COUNT(*) FROM nodes"),
            "unindexed": q("SELECT COUNT(*) FROM nodes WHERE state='unindexed'"),
            "blocked": q("SELECT COUNT(*) FROM nodes WHERE block_reason IS NOT NULL AND state='active'"),
            "deleted": q("SELECT COUNT(*) FROM nodes WHERE state='deleted'"),
        }
