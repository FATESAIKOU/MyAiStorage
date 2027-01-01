"""Local cache for `angareion log` (D3): per identity, per channel."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

from datetime import datetime, timedelta

from angareion.backend import (
    RETIRED_READ_GRACE,
    EnumerableBackend,
    PageUnavailableError,
    format_backend_time,
    page_entity,
    parse_backend_time,
    skipped_page_warning,
)
from angareion.config import channel_slug, identity_slug
from angareion.messages import DEFAULT_DATATYPE, Message, message_to_dict


# 2: messages carry `datatype` (#468). 3: one mirror per channel over all its
# pages (design 542 §2.2): `pages` holds each page's own last time and etag,
# and every message names its page. An older file is rebuilt whole.
# 4: each page also names `covered_since` (#1090): the earliest time its
# listing reaches, null for all of it. A 3 file has no such field, so it is
# read as complete (it was listed whole) and rewritten as 4.
LOG_CACHE_VERSION = 4
READABLE_VERSIONS = (3, LOG_CACHE_VERSION)


def log_cache_dir(state_dir, identity):
    return Path(state_dir) / f"log-{identity_slug(identity)}"


def log_cache_path(state_dir, identity, channel):
    return log_cache_dir(state_dir, identity) / f"{channel_slug(channel)}.json"


def _warn_to_stderr(message):
    sys.stderr.write(f"Warning: {message}\n")


def _same_repo(cached, repo):
    """Whether a cached file was written for this repo (the entity's issue may have moved, the repo may not)."""
    cached_entity = cached.get("entity")
    return isinstance(cached_entity, dict) and cached_entity.get("repo") == repo


def _etag_to_dict(record):
    if record is None:
        return None
    if isinstance(record, dict):
        url = record.get("url")
        etag = record.get("etag")
        if not isinstance(url, str) or not url or not isinstance(etag, str) or not etag:
            return None
        return {"url": url, "etag": etag}
    url = getattr(record, "url", None)
    etag = getattr(record, "etag", None)
    if not isinstance(url, str) or not url or not isinstance(etag, str) or not etag:
        return None
    return {"url": url, "etag": etag}


def _time_or_none_ok(value):
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    try:
        parse_backend_time(value)
    except ValueError:
        return False
    return True


def _page_state_ok(state):
    """Whether one entry of `pages` has the shape `sync` writes (a dict; a str-or-None time; an etag in `_etag_to_dict`'s shape or None; a time-or-None `covered_since`)."""
    if not isinstance(state, dict):
        return False
    last_created = state.get("last_created_at")
    if last_created is not None and not isinstance(last_created, str):
        return False
    if not _time_or_none_ok(state.get("covered_since")):
        return False
    etag = state.get("etag")
    return etag is None or _etag_to_dict(etag) == etag


def _covers(state, since: datetime | None) -> bool:
    """Whether a page's cached listing already reaches back to `since` (None: everything)."""
    covered = state.get("covered_since")
    if covered is None:
        return True
    return since is not None and since >= parse_backend_time(covered)


def _later_time(*values):
    """The latest of the given backend times (None entries ignored); None if all are None."""
    times = [value for value in values if value is not None]
    return max(times, key=parse_backend_time) if times else None


class LogCache:
    def __init__(self, state_dir=None, identity=None, path=None, warn=None, state=None):
        if state_dir is None and state is not None:
            state_dir = state
        if path is not None and state_dir is None and identity is None:
            self._single_path = Path(path)
            self.state_dir = None
            self.identity = None
        else:
            self._single_path = None
            if state_dir is None or identity is None:
                raise ValueError("LogCache needs state_dir and identity, or path")
            self.state_dir = Path(state_dir)
            self.identity = identity
        self._warn = warn or _warn_to_stderr
        self._warned_write_failure = False

    def _dir(self):
        if self.state_dir is None or self.identity is None:
            return None
        return log_cache_dir(self.state_dir, self.identity)

    def path_for(self, channel=None):
        if self._single_path is not None:
            return self._single_path
        return log_cache_path(self.state_dir, self.identity, channel)

    def load(self, channel=None, entity=None):
        if channel is None and self._single_path is not None:
            channel = self._single_path.stem
        path = self.path_for(channel) if channel is not None else self._single_path
        if path is None or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict) or data.get("version") not in READABLE_VERSIONS:
            return None
        if data.get("channel") != channel:
            return None
        cached_entity = data.get("entity")
        if entity is not None and cached_entity != entity:
            return None
        # required fields
        if "last_comment_id" not in data or "last_created_at" not in data or "messages" not in data or "entity" not in data or "channel" not in data:
            return None
        if not isinstance(data.get("messages"), list):
            return None
        if not isinstance(data.get("pages"), dict):
            return None
        if not all(_page_state_ok(state) for state in data["pages"].values()):
            return None
        for _m in data.get("messages"):
            if not isinstance(_m, dict):
                return None
            try:
                int(_m.get("comment_id"))
            except (TypeError, ValueError):
                return None
            if not isinstance(_m.get("page"), int) or isinstance(_m.get("page"), bool):
                return None
            if not isinstance(_m.get("created_at"), str):
                return None
            _msg = _m.get("message")
            if not isinstance(_msg, dict):
                return None
            for _k in ("id", "at", "from", "to", "channel", "urgency", "content"):
                if _k not in _msg:
                    return None
            if not isinstance(_msg.get("id"), str):
                return None
            if not isinstance(_msg.get("at"), str):
                return None
            if _msg.get("from") is not None and not isinstance(_msg.get("from"), str):
                return None
            if _msg.get("to") is not None and not isinstance(_msg.get("to"), str):
                return None
            if not isinstance(_msg.get("channel"), str):
                return None
            if not isinstance(_msg.get("urgency"), int) or isinstance(_msg.get("urgency"), bool):
                return None
            if not isinstance(_msg.get("content"), str):
                return None
        last_cid = data.get("last_comment_id")
        if last_cid is not None and not isinstance(last_cid, str):
            return None
        last_created = data.get("last_created_at")
        if last_created is not None and not isinstance(last_created, str):
            return None
        return data

    def sync(self, backend: EnumerableBackend, entity, since: datetime | None = None):
        """Bring the mirror up to date from the pages of the channel, then return its messages.

        `since` is the lower bound of the read (#1090; None reads everything).
        A page keeps `covered_since`: the earliest time its listing is known to
        reach. A page is listed incrementally when it already covers `since`,
        and re-listed from `since` otherwise (GitHub has no `until`, so that
        part is fetched again). Retired pages whose grace period ended before
        `since` are not read and keep their state (C-12). Messages older than
        `since` are left out of the result (the mirror keeps them). A current
        page or a retired page that cannot be listed is handled as in design
        542 §2.2 (C-22); every listed page is written at once, so a refusal on
        a later page keeps the progress (C-11).
        """
        ch = entity.channel
        cached = self.load(ch)
        if cached is not None and not _same_repo(cached, entity.repo):
            cached = None  # another repo: the mirror is rebuilt whole
        pages_state = dict(cached.get("pages", {})) if cached else {}
        pages = [(retired.issue, retired.until) for retired in entity.retired] + [(entity.issue, None)]
        numbers = [number for number, _ in pages]
        by_id: dict[int, dict] = {}
        for m in cached.get("messages", []) if cached else []:
            if int(m["page"]) in numbers:
                by_id[int(m["comment_id"])] = m
        new_pages: dict[str, dict] = {
            str(number): pages_state[str(number)] for number in numbers if str(number) in pages_state
        }
        since_text = format_backend_time(since) if since is not None else None

        listed = False
        for number, until in pages:
            if until is not None and since is not None and since >= parse_backend_time(until) + RETIRED_READ_GRACE:
                continue  # retired past the grace period for this read: not listed, state kept
            state = pages_state.get(str(number)) or {}
            if state and _covers(state, since):
                base = _later_time(state.get("last_created_at"), state.get("covered_since"))
                request_since = None if base is None else format_backend_time(parse_backend_time(base) - timedelta(seconds=60))
                etag = state.get("etag")
                covered_since = state.get("covered_since")
            else:
                request_since = None if since is None else format_backend_time(since - timedelta(seconds=60))
                etag = None
                covered_since = since_text
            try:
                enumerated, new_etag, not_modified = backend.enumerate_conditional(
                    page_entity(entity, number), since=request_since, etag=etag
                )
            except PageUnavailableError as error:
                if number == entity.issue:
                    raise
                self._warn(skipped_page_warning(ch, error.status))
                continue
            if not_modified:
                continue

            listed = True
            page_had_new = False
            for cid, created_at, parsed in enumerated:
                if parsed is None:
                    continue
                cid_int = int(cid)
                msg_dict = {
                    "comment_id": str(cid_int),
                    "created_at": created_at,
                    "comment_url": getattr(parsed, "comment_url", "") or "",
                    "message": message_to_dict(parsed),
                    "page": number,
                }
                existing = by_id.get(cid_int)
                is_new = existing is None or existing.get("message") != msg_dict["message"] or existing.get("created_at") != created_at
                if is_new:
                    page_had_new = True
                    by_id[cid_int] = msg_dict
            page_times = [m["created_at"] for m in by_id.values() if m["page"] == number]
            page_last = max(page_times, key=parse_backend_time) if page_times else state.get("last_created_at")
            new_pages[str(number)] = {
                "last_created_at": page_last,
                "etag": _etag_to_dict(None if page_had_new else new_etag),
                "covered_since": covered_since,
            }
            self._write_mirror(ch, entity, by_id, new_pages)

        messages_list = sorted(by_id.values(), key=lambda m: int(m["comment_id"]))
        msgs_for_query = []
        for m in messages_list:
            if since is not None and parse_backend_time(m["created_at"]) < since:
                continue
            d = m["message"]
            msg = Message(
                id=d["id"],
                at=d["at"],
                from_=d["from"],
                to=d["to"],
                channel=d["channel"],
                urgency=d["urgency"],
                content=d["content"],
                attachments=d.get("attachments", []),
                mentions=d.get("mentions", []),
                in_reply_to=d.get("in_reply_to"),
                datatype=d.get("datatype", DEFAULT_DATATYPE),
            )
            setattr(msg, "received_at", m["created_at"])
            setattr(msg, "comment_id", int(m["comment_id"]))
            setattr(msg, "comment_url", m.get("comment_url", ""))
            msgs_for_query.append(msg)
        return msgs_for_query

    def _write_mirror(self, ch, entity, by_id, new_pages):
        messages_list = sorted(by_id.values(), key=lambda m: int(m["comment_id"]))
        max_cid = max(by_id) if by_id else None
        max_created = (
            max((m["created_at"] for m in by_id.values()), key=parse_backend_time) if by_id else None
        )
        current = new_pages.get(str(entity.issue)) or {}
        self.save(
            ch,
            {"repo": entity.repo, "issue": entity.issue},
            str(max_cid) if max_cid is not None else None,
            max_created,
            current.get("etag"),
            messages_list,
            pages=new_pages,
        )

    def save(self, channel, entity, last_comment_id, last_created_at, etag, messages, pages=None):
        path = self.path_for(channel)
        payload = {
            "version": LOG_CACHE_VERSION,
            "channel": channel,
            "entity": entity,
            "last_comment_id": last_comment_id,
            "last_created_at": last_created_at,
            "etag": _etag_to_dict(etag),
            "messages": messages if messages is not None else [],
            "pages": pages if pages is not None else {},
        }
        try:
            parent = path.parent
            parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(parent, 0o700)
            except OSError:
                pass
            fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
                os.chmod(tmp_name, 0o600)
                os.replace(tmp_name, path)
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except OSError as e:
            self._report_write_failure(e)
            return False
        return True

    def _report_write_failure(self, error):
        if self._warned_write_failure:
            return
        self._warned_write_failure = True
        self._warn(
            "could not write the log cache file ({}); ".format(error)
            + "log will use an in-memory mirror this run. Messages are not affected."
        )
