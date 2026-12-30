"""Best-effort observations of unfinished continue write-backs."""

import datetime as dt
import errno
import fcntl
import json
import os
import re
import tempfile
import time

_ULID = re.compile("[0-7][0-9A-HJKMNP-TV-Z]{25}\\Z")
_KINDS = {"timeout", "child_died", "export_failed", "target_unavailable", "write_failed", "other"}
_EMPTY = {"failing_since": None, "failures": 0, "error_kind": None}


def _valid_id(value):
    return isinstance(value, str) and _ULID.fullmatch(value) is not None


def _stamp(value):
    try:
        if not isinstance(value, str):
            return None
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError):
        return None


def _from_time(value):
    try:
        return dt.datetime.fromtimestamp(value, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError, OSError):
        return None


def _path(paths, ident):
    return paths.state / "pending-observations" / (ident + ".json")


def _read(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or type(data.get("v")) is not int or data.get("v") != 1
            or not isinstance(data.get("failures"), int) or isinstance(data.get("failures"), bool)
            or data["failures"] < 1 or data.get("error_kind") not in _KINDS
            or not isinstance(data.get("failing_since"), str)
            or _stamp(data.get("failing_since")) != data.get("failing_since")):
        raise ValueError("invalid observation")
    return {key: data[key] for key in _EMPTY}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".observation-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def failure(paths, ident, kind, *, now=None):
    try:
        if not _valid_id(ident) or kind not in _KINDS:
            return
        path = _path(paths, ident)
        try:
            previous = _read(path)
        except (OSError, ValueError, TypeError):
            previous = None
        stamp = previous["failing_since"] if previous else _from_time(time.time() if now is None else now)
        if stamp is None:
            return
        _write(path, {"v": 1, "failing_since": stamp, "failures": previous["failures"] + 1 if previous else 1, "error_kind": kind})
    except Exception:
        pass


def clear(paths, ident):
    try:
        if _valid_id(ident):
            _path(paths, ident).unlink(missing_ok=True)
    except Exception:
        pass


def snapshot(paths):
    status, rows, seen = "ok", [], set()
    try:
        candidates = sorted(paths.pending.iterdir())
    except FileNotFoundError:
        return "ok", []
    except OSError:
        return "unreadable", []
    for path in candidates:
        if path.suffix != ".json":
            continue
        if not _valid_id(path.stem):
            status = "unreadable"
            continue
        try:
            with path.open(encoding="utf-8") as f:
                st = os.fstat(f.fileno())
                key = (st.st_dev, st.st_ino)
                if key in seen:
                    continue
                live = None
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    try:
                        fcntl.flock(f, fcntl.LOCK_UN)
                        live = False
                    except OSError:
                        pass
                except OSError as e:
                    if e.errno in (errno.EACCES, errno.EAGAIN):
                        live = True
                data = json.load(f)
            if not isinstance(data, dict) or any(not isinstance(data.get(k), str) for k in ("agora_id", "agent", "dir")) or not isinstance(data.get("parent"), dict):
                raise ValueError("invalid pending")
            if not data["agora_id"].startswith("agora:") or not _valid_id(data["agora_id"][6:]):
                raise ValueError("invalid id")
            observation = _EMPTY.copy()
            ident = data.get("continue_id")
            if _valid_id(ident):
                try:
                    observation = _read(_path(paths, ident))
                except FileNotFoundError:
                    pass
                except (OSError, ValueError, TypeError):
                    status = "unreadable"
            current = path.stat()
            if (current.st_dev, current.st_ino) != key:
                continue
            seen.add(key)
            rows.append({"id": "agora:" + path.stem, "live": live, "since": _stamp(data.get("started_at")) or _from_time(st.st_mtime), **observation})
        except FileNotFoundError:
            continue
        except (OSError, ValueError, UnicodeError, TypeError):
            status = "unreadable"
    return status, rows


def apply(run, outcome):
    try:
        ident = run.record.get("continue_id")
        if outcome == "clear":
            clear(run.paths, ident)
        elif outcome in _KINDS:
            failure(run.paths, ident, outcome)
    except Exception:
        pass


def result(run):
    return run.observation_result or "unchanged"


def apply_exception(run):
    apply(run, "clear" if run.observation_result == "clear" else run.observation_phase)
