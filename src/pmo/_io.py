"""One JSON file read/written the same way by every pmo state file.

Writes go through a same-directory temporary file and `os.replace` (design
§3.4: atomic write). The `tick.json.lock` flock orchestration of read-modify-
write rounds is tick's own machinery (§3.4, T-5) and is not here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .errors import SchemaError


def read_json(path: Path) -> object:
    """Read one JSON file; it not being readable or not being JSON is a SchemaError.

    A missing file, a directory in its place or a permission error is the same
    kind of bad state file as broken JSON (design §3.2: exit 2, 這一輪什麼都
    沒做). A caller that treats a missing file as the empty state checks
    `path.exists()` itself before calling here.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise SchemaError(f"{path}: cannot be read ({error.strerror or error})") from error
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise SchemaError(f"{path}: not valid JSON ({error.msg} at line {error.lineno})") from error
    if not isinstance(data, dict):
        raise SchemaError(f"{path}: the file does not hold one JSON object")
    return data


def write_json(path: Path, data: object, *, sort_keys: bool = False) -> None:
    """Write one JSON object atomically (temporary file in the same directory).

    The temporary name carries the pid, so two writers of the same file cannot
    write into one another's buffer; every pmo state file goes through this one
    function (design §3.4: 同目錄暫存檔＋`os.replace`).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=sort_keys) + "\n"
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except OSError as error:
        temporary.unlink(missing_ok=True)  # 失敗時不留半截的暫存檔
        raise SchemaError(f"state 檔寫不起來 {path}：{error}") from error
