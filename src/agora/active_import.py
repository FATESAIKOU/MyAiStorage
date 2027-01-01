"""Find and revalidate a live Claude continuation without waiting for its lock."""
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
        if (active and active.record.get('agent') == agent
                and active.record.get('agent_session_id') == session_id):
            found.append(active)
    return found[0] if len(found) == 1 else None


def valid(active):
    now = _read(active.path)
    return bool(now and now.inode == active.inode
                and now.record.get("agent") == active.record.get("agent")
                and now.record.get("agent_session_id") == active.record.get("agent_session_id")
                and now.record.get("dir") == active.record.get("dir"))


def same_file(record, session_id, cursor=None):
    """The hinted file—or the sole project glob match—is what collect and import opened."""
    from agora.agents import claude

    workdir = record.get("dir")
    if not isinstance(workdir, str):
        return False
    projects = claude.projects_dir()
    path = projects / claude.encode_project_dir(workdir) / f"{session_id}.jsonl"
    if not path.is_file():
        matches = [m for m in projects.glob(f"*/{session_id}.jsonl") if m.is_file()]
        if len(matches) != 1:
            return False
        path = matches[0]
    return cursor is None or cursor.get("path") == str(path)
