"""Find live continuations: continuing_details cannot revalidate the pending inode."""
import fcntl
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Active:
    path: Path
    inode: tuple[int, int]
    record: dict

    @property
    def ulid(self):
        return self.path.stem


def _read(path):
    try:
        with path.open() as file:
            stat = os.fstat(file.fileno())
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return None
            except BlockingIOError:
                record = json.load(file)
                named = path.stat()
                if not isinstance(record, dict) or (named.st_dev, named.st_ino) != (stat.st_dev, stat.st_ino):
                    return None
                return Active(path, (stat.st_dev, stat.st_ino), record)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None


def find(paths, agent, session_id):
    found = []
    for path in paths.pending.glob('*.json'):
        if not re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", path.stem):
            continue
        active = _read(path)
        if (active and isinstance(active.record.get('dir'), str)
                and active.record.get('agent') == agent
                and active.record.get('agent_session_id') == session_id):
            found.append(active)
    return found[0] if len(found) == 1 else None


def valid(active):
    now = _read(active.path)
    return bool(now and now.inode == active.inode
                and now.record.get("agent") == active.record.get("agent")
                and now.record.get("agent_session_id") == active.record.get("agent_session_id")
                and now.record.get("dir") == active.record.get("dir"))


def select(paths, agent, session_id, exclude_session):
    from agora import cas_edit
    active = find(paths, agent, session_id) if agent == "claude" else None
    if active and active.ulid == exclude_session:
        active = None
    return active, cas_edit.read_latest(paths, active.ulid) if active else None


def revalidate(active, latest, old):
    from agora import header as h
    return bool(latest and valid(active) and
                (h.agora_of(latest[0]).get("raw") or {}).get("md5") ==
                (h.agora_of(old).get("raw") or {}).get("md5"))
