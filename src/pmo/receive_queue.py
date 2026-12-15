"""Durable receive state for #661. Callers serialize rounds and hold spool locks.

Spool marker writes happen only after the transaction accepting the message has
committed. A pending marker is retained until the caller confirms its fsync.
"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
from datetime import datetime, timezone
from pathlib import Path


def _canonical(message: dict) -> str:
    """The common stable fields, with timestamps compared as UTC instants."""
    fields = {key: message[key] for key in ('id', 'from', 'to', 'content', 'at')}
    moment = datetime.fromisoformat(fields['at'].replace('Z', '+00:00'))
    if moment.tzinfo is None:
        raise ValueError('message timestamp has no timezone')
    fields['at'] = moment.astimezone(timezone.utc).isoformat()
    return json.dumps(fields, sort_keys=True, ensure_ascii=False)


def validate_cursor(raw: bytes | None) -> None:
    """Reject formats CursorStore would silently drop or partially interpret."""
    if raw is None:
        return
    payload = json.loads(raw)
    if not isinstance(payload, dict):
        raise ValueError('cursor is not a JSON object')
    def entry(value):
        if not isinstance(value, dict) or 'position' not in value:
            raise ValueError('unsupported cursor entry')
        if value['position'] is not None and not isinstance(value['position'], str):
            raise ValueError('invalid cursor position')
        if value.get('at') is not None and not isinstance(value['at'], str):
            raise ValueError('invalid cursor time')
        seen = value.get('seen', [])
        if not isinstance(seen, list) or not all(isinstance(x, str) for x in seen):
            raise ValueError('invalid cursor seen')
    for key, value in payload.items():
        if not isinstance(key, str) or not key:
            raise ValueError('invalid cursor target')
        entry(value)
        if 'pages' in value:
            pages = value['pages']
            if not isinstance(pages, dict):
                raise ValueError('invalid cursor pages')
            for page, page_value in pages.items():
                if not isinstance(page, str) or not page.isascii() or not page.isdecimal() or page.startswith('0'):
                    raise ValueError('invalid cursor page')
                entry(page_value)


class ReceiveQueue:
    def __init__(self, path: Path, identity: str):
        self.duplicates = []
        self.db = sqlite3.connect(path)
        try:
            self.db.execute('PRAGMA synchronous=FULL')
            with self.db:
                self.db.execute('CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value BLOB)')
                self.db.execute('''CREATE TABLE IF NOT EXISTS messages (
                    id TEXT PRIMARY KEY, source TEXT NOT NULL, body TEXT NOT NULL,
                    observed_at TEXT NOT NULL, marker TEXT NOT NULL,
                    canonical TEXT NOT NULL, conflict INTEGER NOT NULL DEFAULT 0)''')
                self.db.execute('''CREATE TABLE IF NOT EXISTS evidence (
                    id TEXT NOT NULL, source TEXT NOT NULL, body TEXT NOT NULL,
                    observed_at TEXT NOT NULL, PRIMARY KEY(id, source))''')
                self.db.execute('''CREATE TABLE IF NOT EXISTS stages (
                    id TEXT NOT NULL, stage TEXT NOT NULL, status TEXT NOT NULL,
                    data TEXT, PRIMARY KEY(id, stage))''')
                row = self.db.execute("SELECT value FROM metadata WHERE key='identity'").fetchone()
                if row is None:
                    self.db.execute("INSERT INTO metadata VALUES ('identity', ?)", (identity,))
                elif row[0] != identity:
                    raise ValueError('receive queue identity mismatch')
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def _accept(self, message: dict, source: str, observed_at: str):
        message_id = message['id']
        body = json.dumps(message, ensure_ascii=False, sort_keys=True)
        canonical = _canonical(message)
        row = self.db.execute('SELECT canonical FROM messages WHERE id=?', (message_id,)).fetchone()
        if row is None:
            self.db.execute('INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, 0)',
                            (message_id, source, body, observed_at, 'needs_marker', canonical))
            self.db.execute('INSERT INTO evidence VALUES (?, ?, ?, ?)', (message_id, source, body, observed_at))
            return 'accepted'
        if row[0] != canonical:
            self.db.execute('INSERT OR IGNORE INTO evidence VALUES (?, ?, ?, ?)', (message_id, source, body, observed_at))
            self.db.execute('UPDATE messages SET conflict=1 WHERE id=?', (message_id,))
            return 'conflict'
        return 'duplicate'

    def accept_local(self, message: dict, observed_at: str):
        with self.db:
            return self._accept(message, 'local', observed_at)

    def accept_remote(self, messages: list[dict], cursor: bytes | None, observed_at: str):
        validate_cursor(cursor)
        with self.db:
            if not self.db.execute("SELECT 1 FROM metadata WHERE key='cursor_present'").fetchone():
                raise ValueError('cursor not initialized')
            results = [self._accept(message, 'remote', observed_at) for message in messages]
            self._save_cursor(cursor)
        self.duplicates.extend(message for message, result in zip(messages, results)
                               if result == 'duplicate')
        return results

    def accept_remote_output(self, output: bytes, cursor: bytes | None, observed_at: str):
        """Validate the complete read output before committing any cursor or message."""
        records = json.loads(output)
        if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
            raise ValueError('remote output is not a message array')
        return self.accept_remote(records, cursor, observed_at)

    def _save_cursor(self, cursor: bytes | None):
        self.db.execute("INSERT OR REPLACE INTO metadata VALUES ('cursor_present', ?)", ('1' if cursor is not None else '0',))
        self.db.execute("INSERT OR REPLACE INTO metadata VALUES ('cursor', ?)", (cursor,))

    def initialize_cursor(self, cursor: bytes | None):
        validate_cursor(cursor)
        with self.db:
            if self.db.execute("SELECT 1 FROM metadata WHERE key='cursor_present'").fetchone():
                raise ValueError('cursor already initialized')
            self._save_cursor(cursor)

    def initialize_from_file(self, source: Path, backup: Path):
        """Save original cursor bytes and an on-disk backup; caller holds round lock.

        Rename of the old live cursor belongs to the cutover stage, not here.
        Existing backups are never overwritten.
        """
        try:
            source_fd = os.open(source, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        except FileNotFoundError:
            raw = None
        else:
            try:
                info = os.fstat(source_fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                    raise ValueError('original cursor is not an owned regular file')
                with os.fdopen(source_fd, 'rb', closefd=False) as stream:
                    raw = stream.read()
            finally:
                os.close(source_fd)
        validate_cursor(raw)
        if self.db.execute("SELECT 1 FROM metadata WHERE key='cursor_present'").fetchone():
            raise ValueError('cursor already initialized')
        if raw is not None:
            try:
                fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                fd = os.open(backup, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o600):
                    os.close(fd)
                    raise ValueError('cursor backup is not a private owned file')
                with os.fdopen(fd, 'rb') as stream:
                    if stream.read() != raw:
                        raise ValueError('cursor backup differs from source') from None
                    os.fsync(stream.fileno())
            else:
                try:
                    with os.fdopen(fd, 'wb') as stream:
                        stream.write(raw)
                        stream.flush()
                        os.fsync(stream.fileno())
                except OSError:
                    # This call created the backup, so remove its incomplete
                    # contents while leaving the original cursor untouched.
                    backup.unlink(missing_ok=True)
                    raise
            directory = os.open(backup.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        self.initialize_cursor(raw)

    def cursor(self):
        present = self.db.execute("SELECT value FROM metadata WHERE key='cursor_present'").fetchone()
        if present is None:
            raise ValueError('cursor not initialized')
        if present[0] == '0':
            return None
        if present[0] != '1':
            raise ValueError('invalid cursor presence')
        row = self.db.execute("SELECT value FROM metadata WHERE key='cursor'").fetchone()
        if row is None or not isinstance(row[0], bytes):
            raise ValueError('invalid cursor snapshot')
        return row[0]

    def read_validator(self):
        """The `read-<identity>.json` bytes carried with the cursor (#701 C-R19).

        It is a cache, so an absent or malformed snapshot only costs one more
        200 on the next read; only a wrong presence flag or value is an error.
        """
        present = self.db.execute("SELECT value FROM metadata WHERE key='read_validator_present'").fetchone()
        if present is None or present[0] == '0':
            return None
        if present[0] != '1':
            raise ValueError('invalid read validator presence')
        row = self.db.execute("SELECT value FROM metadata WHERE key='read_validator'").fetchone()
        if row is None or not isinstance(row[0], bytes):
            raise ValueError('invalid read validator snapshot')
        return row[0]

    def save_read_validator(self, validator: bytes | None):
        """Persist the read validator separately from the cursor snapshot (C-R19).

        Callers degrade a failure to "no validator next round" (one extra 200);
        it must never fail the round that already committed its messages.
        """
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO metadata VALUES ('read_validator_present', ?)",
                            ('1' if validator is not None else '0',))
            self.db.execute("INSERT OR REPLACE INTO metadata VALUES ('read_validator', ?)", (validator,))

    def mark_recorded(self, message_id: str):
        with self.db:
            result = self.db.execute("UPDATE messages SET marker='marked' WHERE id=?", (message_id,))
            if result.rowcount != 1:
                raise KeyError(message_id)

    def pending_markers(self):
        return [row[0] for row in self.db.execute("SELECT id FROM messages WHERE marker='needs_marker' ORDER BY id")]

    def set_stage(self, message_id: str, stage: str, status: str, data: dict | None = None):
        with self.db:
            row = self.db.execute('SELECT conflict FROM messages WHERE id=?', (message_id,)).fetchone()
            if row is None:
                raise KeyError(message_id)
            if row[0]:
                raise ValueError('message has unresolved conflict')
            existing = self.get_stage(message_id, stage)
            if existing is not None and existing[0] in ('unknown', 'done') and existing[0] != status:
                raise ValueError('stage requires explicit resolution')
            self.db.execute('INSERT OR REPLACE INTO stages VALUES (?, ?, ?, ?)',
                            (message_id, stage, status, json.dumps(data) if data is not None else None))

    def get_stage(self, message_id: str, stage: str):
        row = self.db.execute('SELECT status, data FROM stages WHERE id=? AND stage=?', (message_id, stage)).fetchone()
        return None if row is None else (row[0], json.loads(row[1]) if row[1] is not None else None)
