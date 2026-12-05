"""No-spawn persistent fork (#682): consistent snapshot reading and shared header builder."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
from typing import Sequence

from agora import header as h
from agora import store
from agora.errors import InputError

FORK_DROP_KEYS: tuple[str, ...] = ()
FORK_DROP_KEYS_MERGE: tuple[str, ...] = ("status",)
_ROLE_TAG_PREFIX = "role:"
MAX_SNAPSHOT_RETRIES = 3


def now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format using store.now()."""
    return datetime.fromtimestamp(store.now(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hit_test_hook(name: str, attempt: int | None = None) -> None:
    """Optional named barrier hook gated by AGORA_TEST_HOOK_DIR (zero-cost when unset)."""
    hook_dir = os.environ.get("AGORA_TEST_HOOK_DIR")
    if not hook_dir:
        return
    base = Path(hook_dir)
    names = [name] if attempt is None else [f"{name}_{attempt}", name]
    for hook_name in names:
        ready = base / f"{hook_name}.ready"
        go = base / f"{hook_name}.go"
        if ready.exists():
            with open(ready, "w", encoding="utf-8") as f:
                f.write("1\n")
        if go.exists():
            with open(go, "r", encoding="utf-8") as f:
                f.read()


def check_add_tags(tags: Sequence[str]) -> None:
    """#303: an empty or whitespace-only --add-tag is a usage error (exit 1)."""
    for tag in tags:
        if not tag or tag.isspace():
            raise InputError("--add-tag 的值不能是空的")


def add_tags_to_header(hdr: dict, tags: Sequence[str]) -> None:
    """Append tags to `hdr['tags']`, keeping existing ones and dropping duplicates."""
    check_add_tags(tags)
    if not tags:
        return
    current = hdr.get("tags") or []
    if isinstance(current, str):
        current = [current]
    out = list(current)
    for tag in tags:
        if tag not in out:
            out.append(tag)
    hdr["tags"] = out


def apply_user_overlay(hdr: dict, updates: dict, *, add_tags: Sequence[str] = ()) -> dict:
    """Overlay user header updates and `--add-tag` while preserving system keys (#595)."""
    system = {k: hdr[k] for k in h.SYSTEM_KEYS if k in hdr}
    merged = h.overlay(hdr, updates)
    merged.update(system)
    current = merged.get("tags") or []
    if isinstance(current, str):
        current = [current]
    existing = {tag for tag in current if isinstance(tag, str) and tag.startswith(_ROLE_TAG_PREFIX)}
    add_tags_to_header(merged, add_tags)
    if "title" not in updates:
        for tag in merged.get("tags") or []:
            if (isinstance(tag, str) and tag.startswith(_ROLE_TAG_PREFIX)
                    and tag not in existing and tag[len(_ROLE_TAG_PREFIX):].strip()):
                merged["title"] = tag[len(_ROLE_TAG_PREFIX):]
    h.validate(merged)
    return merged


def fork_title(parent: dict, source_id: str) -> str:
    """Default fork title `<parent>-fork`."""
    return f"{parent.get('title') or parent.get('description') or source_id}-fork"


def build_fork_header(
    parent: dict,
    source_id: str,
    parent_md5: str | None,
    updates: dict,
    *,
    add_tags: Sequence[str] = (),
) -> dict:
    """Build the header for a forked session (shared by `agora fork` and `continue --fork`)."""
    drop = set(FORK_DROP_KEYS)
    parent_agora = h.agora_of(parent)
    if parent_agora.get("relation") == "merge":
        drop |= set(FORK_DROP_KEYS_MERGE)
    hdr = {k: v for k, v in parent.items() if k not in h.SYSTEM_KEYS and k not in drop}
    hdr["id"] = f"agora:{h.new_ulid(int(store.now() * 1000))}"
    hdr["title"] = fork_title(parent, source_id)
    stamp = now_iso()
    agora_block: dict = {
        "header": h.HEADER_VERSION,
        "created_at": stamp,
        "updated_at": stamp,
        "relation": "fork",
        "parents": [{"id": source_id, "raw_md5": parent_md5}],
    }
    parent_src = parent_agora.get("source")
    if isinstance(parent_src, dict) and parent_src.get("agent"):
        agora_block["source"] = {"agent": parent_src["agent"]}
    hdr["agora"] = agora_block
    hdr["sources"] = [{
        "id": source_id,
        "title": parent.get("title") or source_id,
        "last_modified": str(parent_agora.get("updated_at") or "")[:10],
    }]
    return apply_user_overlay(hdr, updates, add_tags=add_tags)


def _read_session_md(paths: store.Paths, ulid: str) -> tuple[dict, str]:
    """Atomically read (header, body) from outbox/<ulid>/session.md or mirror/<ulid>/session.md."""
    last_err: FileNotFoundError | None = None
    for path in (paths.outbox / ulid / "session.md", paths.mirror / ulid / "session.md"):
        try:
            raw_bytes = path.read_bytes()
        except FileNotFoundError as e:
            last_err = e
            continue
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as e:
            raise store.StoreError(f"agora:{ulid} 的 session.md 編碼損壞：{e}") from None
        return h.split_document(text)
    raise store.StoreError(f"找不到 agora:{ulid} 的 session.md") from last_err


def _read_matching_raw(
    paths: store.Paths,
    drive: store.Drive,
    ulid: str,
    hdr: dict,
    raw_meta: dict,
) -> bytes:
    """Fetch raw bytes in order outbox -> mirror -> ensure_raw_file and verify md5 and size."""
    name = store.raw_name(raw_meta)
    expected_md5 = raw_meta.get("md5")
    expected_size = raw_meta.get("size")
    if not name or not expected_md5 or expected_size is None:
        raise store.StoreError(f"agora:{ulid} 的 raw 詮釋資料不完整")

    raw_bytes: bytes | None = None
    for candidate in (paths.outbox / ulid / name, paths.mirror / ulid / name):
        try:
            raw_bytes = candidate.read_bytes()
            break
        except FileNotFoundError:
            continue
    if raw_bytes is None:
        raw_path = store.ensure_raw_file(paths, drive, ulid, hdr)
        raw_bytes = raw_path.read_bytes()

    actual_md5 = hashlib.md5(raw_bytes).hexdigest()
    if actual_md5 != expected_md5 or len(raw_bytes) != expected_size:
        raise store.StoreError(
            f"agora:{ulid} 的 raw 與 session.md 不符"
            f"（期望 md5={expected_md5} size={expected_size}，實際 md5={actual_md5} size={len(raw_bytes)}）"
        )
    return raw_bytes


def read_consistent_snapshot(
    paths: store.Paths,
    ulid: str,
    *,
    continuing: bool,
    drive: store.Drive | None = None,
    max_retries: int = MAX_SNAPSHOT_RETRIES,
) -> tuple[dict, str, bytes | None, str | None]:
    """Read (header, body, raw_bytes, raw_md5) consistently, retrying if continuing rotates raw."""
    drive_obj = drive or store.Drive(paths)
    attempts = (max_retries + 1) if continuing else 1
    last_err: Exception | None = None
    for attempt in range(attempts):
        hdr, body = _read_session_md(paths, ulid)
        raw_meta = h.agora_of(hdr).get("raw")
        if raw_meta is None:
            hit_test_hook("fork_after_session_md", attempt)
            return hdr, body, None, None
        try:
            store.require_usable_raw(hdr)
        except store.StoreError as e:
            raise InputError(str(e)) from None
        hit_test_hook("fork_after_session_md", attempt)
        try:
            raw_bytes = _read_matching_raw(paths, drive_obj, ulid, hdr, raw_meta)
            return hdr, body, raw_bytes, raw_meta.get("md5")
        except (FileNotFoundError, store.StoreError) as e:
            last_err = e
            if continuing and attempt + 1 < attempts:
                continue
            raise store.StoreError(str(e)) from None
    raise store.StoreError(str(last_err))
