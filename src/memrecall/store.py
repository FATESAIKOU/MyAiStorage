"""The graph index: one SQLite file of derived data (rebuildable from agora).

Location and permission rules live here (C-14): a state directory outside /tmp,
the file 0600. No other module opens the database file itself.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Mapping

STATE_DIR_ENV = "MEMRECALL_STATE_DIR"
DB_NAME = "index.sqlite3"
SCHEMA_VERSION = 2
DEFERRED_NOTE = "deferred"   # unindexed only because the round's show budget ran out (C-22)
INDEX_INCOMPLETE = "索引不完整"
INDEX_COMPLETE = "索引完整"
# Tests replace this to move the rule off the real /tmp (pytest's own directories live there).
FORBIDDEN_ROOTS: tuple[str, ...] = ("/tmp",)

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes (
    ulid TEXT PRIMARY KEY,
    relation TEXT, role TEXT, tags TEXT NOT NULL DEFAULT '[]',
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


class Store:
    def __init__(self, state_dir: Path, *, create: bool = True):
        self.state_dir = Path(state_dir)
        self.path = self.state_dir / DB_NAME
        if _under_forbidden(Path(os.path.realpath(self.state_dir))):
            raise StateDirError(f"state directory must not be under /tmp: {self.state_dir}")
        if _under_forbidden(Path(os.path.realpath(self.path))):   # an index symlinked into /tmp
            raise StateDirError(f"index file must not resolve under /tmp: {self.path}")
        new = not self.path.exists()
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
            self.db = sqlite3.connect(self.path, isolation_level=None)
            self.db.row_factory = sqlite3.Row
            if not new:
                try:
                    row = self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                except sqlite3.Error:
                    row = None
                if row is None or row[0] != str(SCHEMA_VERSION):
                    self.db.close()
                    if not create:
                        raise StateDirError("index version mismatch: rerun memrecall index")
                    for stale in (self.path, self.path.with_name(DB_NAME + "-journal")):
                        stale.unlink(missing_ok=True)
                    os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                    self.db = sqlite3.connect(self.path, isolation_level=None)
                    self.db.row_factory = sqlite3.Row
                    new = True
            self.db.executescript(SCHEMA)
            if new:
                self.set_meta("schema_version", str(SCHEMA_VERSION))
        except sqlite3.Error as exc:
            raise StateDirError(f"index unusable: {type(exc).__name__}") from None

    def close(self) -> None:
        self.db.close()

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
        if self.node(ulid) is None:
            self.db.execute("INSERT INTO nodes (ulid, state) VALUES (?, 'unindexed')", (ulid,))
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
        self.drop_chunks(ulid)
        self.db.execute("DELETE FROM nodes WHERE ulid=?", (ulid,))

    def chunk_texts(self, ulid: str) -> list[str]:
        return [r["text"] for r in self.db.execute(
            "SELECT text FROM chunks WHERE ulid=? ORDER BY seq", (ulid,))]

    def fts_hits(self, query: str) -> list[str]:
        """ULIDs whose chunks match (trigram: query of 3+ characters); for tests and PR-3."""
        phrase = '"' + query.replace('"', '""') + '"'
        return [r["ulid"] for r in self.db.execute(
            "SELECT DISTINCT ulid FROM chunks_fts WHERE chunks_fts MATCH ?", (phrase,))]

    def counts(self) -> dict[str, int]:
        q = lambda sql: self.db.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "nodes": q("SELECT COUNT(*) FROM nodes"),
            "unindexed": q("SELECT COUNT(*) FROM nodes WHERE state='unindexed'"),
            "blocked": q("SELECT COUNT(*) FROM nodes WHERE block_reason IS NOT NULL AND state='active'"),
            "deleted": q("SELECT COUNT(*) FROM nodes WHERE state='deleted'"),
        }
