"""`angareion channel <action>`: create, delete, status and rollover (design 542 §6.1, C-5, C-19).

`create` and `delete` moved here from cli.py unchanged; `status` is new and only
reads (fetch, no writes, no cursor); `rollover` forces the next page (PMO's tool). cli.py imports this module, so it is not
imported back: the exit codes and `mask_token` are repeated here, as
decision_cli.py does.
"""

from __future__ import annotations

import argparse
from datetime import timedelta
import json
import sys
import time
from typing import Any, Callable

from angareion.backend import (
    PAGE_COMMENT_LIMIT,
    PAGE_FILL_WINDOW,
    BackendError,
    Cursor,
    PageBackend,
    format_backend_time,
    page_entity,
    page_level,
    parse_backend_time,
)
from angareion.channel_config import (
    BackendChoiceError,
    ChannelConfigError,
    ChannelStore,
)
from angareion.client import Angareion
from angareion.config import Config, mask_token
from angareion.messages import MessageValidationError, validate_channel_name
from angareion.registry import (
    CommentPoster,
    RegistryComments,
    RegistryCounter,
    RegistryError,
    post_with_retries,
    register_comment,
    unregister_comment,
)
from angareion.registry_rules import rebuild_channels
from angareion.rollover import SuccessorError

# The same exit codes as cli.py (cli imports this module, so they are not imported back).
EXIT_OK = 0
EXIT_USAGE = 1
EXIT_BACKEND = 2

REGISTRY_ROW = "registry"
# Only retired pages this recent get the flags (design 542 C-26); older ones are not looked at.
FLAG_WINDOW = timedelta(days=7)


def cmd_channel_create(
    args: argparse.Namespace,
    config: Config,
    app: Angareion,
    registry: CommentPoster,
    store: ChannelStore,
    token: str,
    sleeper: Callable[[float], None] = time.sleep,
) -> int:
    """The three-step create (design section 6).

    1. open the backend entity; 2. verify it, then post a register comment on
    the registry issue; 3. wait (bounded) for the rebuild to land the mapping.
    """
    try:
        validate_channel_name(args.name)
    except MessageValidationError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_USAGE

    store.ensure_fresh()
    if args.name in store.channels():
        sys.stderr.write(
            f"Error: channel '{args.name}' already exists; use `angareion channel delete` first to replace it.\n"
        )
        return EXIT_USAGE

    try:
        backend_ref = store.choose_backend_for_create(args.backend)
    except BackendChoiceError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_USAGE
    except ChannelConfigError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_BACKEND

    # Step 1: open the entity in the backend.
    try:
        entity = app.create_channel(args.name, backend_ref)
    except BackendError:
        sys.stderr.write(f"Error: channel '{args.name}' was not created.\n")
        return EXIT_BACKEND

    # Step 2: the client verifies the entity (exists and its title is the
    # channel name) before anything is registered (review H2).
    if not app.verify_channel(args.name, backend_ref, entity):
        sys.stderr.write(
            f"Error: channel '{args.name}' could not be verified in the backend; nothing was registered.\n"
        )
        return EXIT_BACKEND

    body = register_comment(args.name, backend_ref.name, entity)
    try:
        post_with_retries(registry, body, sleeper=sleeper)
    except RegistryError:
        sys.stderr.write(
            f"Error: channel '{args.name}' was not created: the registration could not be posted.\n"
        )
        return EXIT_BACKEND

    # Step 3: wait for the mapping to land (bounded); a timeout is not an error.
    if not store.poll_for_channel(args.name):
        sys.stderr.write(
            f"Notice: channel '{args.name}' is registered but has not shown up in the local copy yet; "
            "it will be usable once the registry rebuild lands.\n"
        )
    sys.stdout.write(f"{args.name}\n")
    return EXIT_OK


def _current_page_moved(registry: Any, backend_names: set[str], name: str, local_issue: int) -> bool:
    """True only when the registry says the local current page of `name` has been retired (C-8).

    Reads the registry thread and recomputes the mapping. Anything it cannot
    establish (no registry read, a seam without `all_comments`, the name missing
    from the recomputed mapping, the same current page) is no evidence: False.
    """
    if not isinstance(registry, RegistryComments):
        return False
    try:
        comments = registry.all_comments()
    except RegistryError:
        return False
    channels, _ = rebuild_channels(comments, backend_names)
    entry = channels.get(name)
    if entry is None:
        return False
    return any(page["issue"] == local_issue for page in entry.get("retired", []))


def cmd_channel_delete(
    args: argparse.Namespace,
    config: Config,
    app: Angareion,
    registry: CommentPoster,
    store: ChannelStore,
    token: str,
    sleeper: Callable[[float], None] = time.sleep,
) -> int:
    """Delete a channel: close the entity (keep the record), then unregister (design section 7)."""
    try:
        validate_channel_name(args.name)
    except MessageValidationError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_USAGE

    store.ensure_fresh()
    store.fetch()  # the staleness check below needs the newest registry view, not the periodic one
    entity = store.entity_for(args.name)  # a missing channel raises ChannelNotFoundError

    if _current_page_moved(registry, set(store.backends()), args.name, entity.issue):
        sys.stderr.write(
            f"Error: channel '{args.name}' was not deleted: its current page changed and the local "
            "configuration has not caught up yet; try again later\n"
        )
        return EXIT_BACKEND

    try:
        app.close_channel(entity)
    except BackendError:
        sys.stderr.write(f"Error: channel '{args.name}' was not deleted: the backend entity could not be closed.\n")
        return EXIT_BACKEND

    body = unregister_comment(args.name, entity.backend, entity.issue)
    try:
        post_with_retries(registry, body, sleeper=sleeper)
    except RegistryError:
        sys.stderr.write(
            f"Error: channel '{args.name}' was closed but the unregistration could not be posted.\n"
        )
        return EXIT_BACKEND

    sys.stdout.write(f"{args.name}\n")
    return EXIT_OK


def cmd_channel_rollover(
    args: argparse.Namespace,
    config: Config,
    app: Angareion,
    registry: CommentPoster,
    store: ChannelStore,
    token: str,
    sleeper: Callable[[float], None] = time.sleep,
) -> int:
    """Force the channel onto a new page now, whatever the count says (design 542 C-19; PMO's tool).

    The writer does the work: `ensure_successor` with `repost=True`. Run it only when PMO has decided
    to move the channel; a second run on the page it just opened opens another page.
    """
    try:
        validate_channel_name(args.name)
    except MessageValidationError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_USAGE

    store.ensure_fresh()
    store.fetch()  # the forced move works from the newest registry view, not the periodic one
    entity = store.entity_for(args.name)  # a missing channel raises ChannelNotFoundError
    if app.writer is None:
        sys.stderr.write(f"Error: channel '{args.name}' cannot be rolled over by this command\n")
        return EXIT_BACKEND

    try:
        successor = app.writer.ensure_successor(args.name, entity.issue, entity, repost=True)
    except SuccessorError as e:
        sys.stderr.write(f"Error: channel '{args.name}' was not rolled over: {e.reason}\n")
        return EXIT_BACKEND

    if not store.poll_for_page(args.name, successor.issue):
        sys.stderr.write(
            f"Notice: channel '{args.name}' has a new page but the local copy has not caught up yet; "
            "it will be used once the registry rebuild lands.\n"
        )
    sys.stdout.write(f"{args.name}\n")
    return EXIT_OK


def _page_count(backend: Any, entity: Any, token: str) -> tuple[int | None, str | None, bool]:
    """(messages on the current page or None, the backend's time or None, ok). A backend without page sizes is a failed read (C-5)."""
    if not isinstance(backend, PageBackend):
        sys.stderr.write(f"Warning: channel '{entity.channel}': the page size is not available from this backend\n")
        return None, None, False
    try:
        count, now = backend.page_size_at(entity)
        return count, now, True
    except BackendError as e:
        sys.stderr.write(
            f"Warning: channel '{entity.channel}': the page size could not be read: {mask_token(str(e), token)}\n"
        )
        return None, None, False


def _page_flags(backend: Any, entity: Any, now: str | None, token: str) -> tuple[list[str], bool]:
    """(flags, ok) for a channel's older pages (design 542 C-26).

    `side`: a side page that holds messages. `late`: the last non-side retired
    page holds messages after its `until + PAGE_FILL_WINDOW`. Only retired
    pages retired within FLAG_WINDOW of `now` (the backend's own time) are read,
    one request each, from a cursor that is never saved. A read that fails gives
    `unknown` and ok False. `now` None (no backend time) gives no flags and no failure.
    """
    if now is None or not entity.retired:
        return [], True
    today = parse_backend_time(now)
    recent = [r for r in entity.retired if today - parse_backend_time(r.until) <= FLAG_WINDOW]
    flags: list[str] = []
    try:
        if any(r.side and backend.read(page_entity(entity, r.issue), Cursor(at=r.until), explicit_since=True).messages for r in recent):
            flags.append("side")
        non_side = [r for r in entity.retired if not r.side]
        if non_side and non_side[-1] in recent:
            last = non_side[-1]
            since = format_backend_time(parse_backend_time(last.until) + PAGE_FILL_WINDOW)
            if backend.read(page_entity(entity, last.issue), Cursor(at=since), explicit_since=True).messages:
                flags.append("late")
    except BackendError as e:
        sys.stderr.write(
            f"Warning: channel '{entity.channel}': the page flags could not be read: {mask_token(str(e), token)}\n"
        )
        return ["unknown"], False
    return flags, True


def _registry_count(registry: Any, token: str) -> tuple[int | None, bool]:
    """(comments on the registry issue or None, ok). A seam without comment_count is a failed read (C-5)."""
    if not isinstance(registry, RegistryCounter):
        sys.stderr.write("Warning: registry: the comment count is not available from this registry client\n")
        return None, False
    try:
        return registry.comment_count(), True
    except RegistryError as e:
        sys.stderr.write(f"Warning: registry: the comment count could not be read: {mask_token(str(e), token)}\n")
        return None, False


def _status_row(name: str, count: int | None, pages: int, flags: list[str]) -> dict[str, Any]:
    return {
        "name": name,
        "count": count,
        "limit": PAGE_COMMENT_LIMIT,
        "level": page_level(count),
        "pages": pages,
        "flags": flags,
    }


def _status_table(rows: list[dict[str, Any]]) -> str:
    """The rows as aligned text; an empty count or flag list is shown as `-`."""
    header = ["name", "count", "limit", "level", "pages", "flags"]
    cells = [
        [
            row["name"],
            "-" if row["count"] is None else str(row["count"]),
            str(row["limit"]),
            row["level"],
            str(row["pages"]),
            ",".join(row["flags"]) or "-",
        ]
        for row in rows
    ]
    widths = [max(len(line[i]) for line in [header, *cells]) for i in range(len(header))]
    lines = ["  ".join(text.ljust(widths[i]) for i, text in enumerate(line)).rstrip() for line in [header, *cells]]
    return "\n".join(lines) + "\n"


def cmd_channel_status(
    args: argparse.Namespace,
    app: Angareion,
    registry: CommentPoster | RegistryCounter,
    store: ChannelStore,
    token: str,
) -> int:
    """Each channel's page, then the registry issue. Read-only: fetch, no posts, no cursor (C-5).

    A name that is not registered is a usage error (exit 1) before anything is read.
    A failed read leaves that row at level `unknown`, says so on stderr, and the
    other rows still print; the run then exits 2.
    """
    store.ensure_fresh()
    entities = {entity.channel: entity for entity in store.entities()}
    names = list(dict.fromkeys(args.names or []))
    for name in names:
        if name not in entities:
            sys.stderr.write(f"Error: channel '{name}' is not registered\n")
            return EXIT_USAGE
    targets = [entities[name] for name in names] if names else list(entities.values())

    rows: list[dict[str, Any]] = []
    failed = False
    for entity in targets:
        count, now, ok = _page_count(app.backend, entity, token)
        failed = failed or not ok
        flags, flags_ok = _page_flags(app.backend, entity, now, token)
        failed = failed or not flags_ok
        rows.append(_status_row(entity.channel, count, 1 + len(entity.retired), flags))
    count, ok = _registry_count(registry, token)
    failed = failed or not ok
    rows.append(_status_row(REGISTRY_ROW, count, 1, []))  # the registry never rolls over

    if args.json:
        sys.stdout.write(json.dumps(rows, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(_status_table(rows))
    return EXIT_BACKEND if failed else EXIT_OK
