"""Pure query helpers for `angareion log`: anchor/thread assembly, filtering, sorting, limit.

This module holds the read-only selection logic so it can be tested without a
backend or a cache. ``select`` never touches I/O; ``cmd_log`` does the sync and
then calls ``select`` to turn the cached messages into the final list.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from angareion.backend import parse_backend_time
from angareion.messages import received_at_key, ulid_time

# How far back a `log` without `--all` reads (#1090): the same 72 hours as a
# first read. An anchor needs its own hour in front of it (see `lower_bound`).
LOG_DEFAULT_WINDOW = timedelta(hours=72)
ANCHOR_LEAD = timedelta(hours=1)


class AnchorNotFoundError(Exception):
    """Raised when the anchor message id cannot be found in the selected channels."""


def lower_bound(*, now: datetime, all_messages: bool, since=None, until=None, anchor=None):
    """Where a `log` read starts, and whether the caller must say so (#1090).

    Returns ``(lower, notice)``: ``lower`` is a UTC datetime, or None for
    ``--all`` (no lower bound); ``notice`` is True when the start was chosen by
    default, so stderr must say where reading begins. ``anchor`` is the
    `--around`/`--thread` ULID; its time (the sender's clock) sets the start,
    and an explicit ``since`` may reach further back, but never leaves the
    anchor without an hour of lead. The ULID time is only used for the range.

    A start that falls before 1970-01-01, or that overflows while computed,
    means no lower bound (None, no notice): the whole channel is read instead.
    """
    if all_messages:
        return None, False
    try:
        lower, notice = _window(now=now, since=since, until=until, anchor=anchor)
    except OverflowError:
        return None, False
    if lower < EPOCH:
        return None, False
    return lower, notice


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _window(*, now, since, until, anchor):
    if anchor is not None:
        moment = ulid_time(anchor) or now
        if since is not None:
            return min(parse_backend_time(since), moment - ANCHOR_LEAD), True
        return moment - LOG_DEFAULT_WINDOW, True
    if since is not None:
        return parse_backend_time(since), False
    if until is not None:
        return parse_backend_time(until) - LOG_DEFAULT_WINDOW, True
    return now - LOG_DEFAULT_WINDOW, True


def select(
    messages_by_channel,
    selected_channels,
    *,
    me,
    from_=None,
    to=None,
    mentioned=False,
    since=None,
    until=None,
    grep=None,
    around=None,
    before=None,
    after=None,
    thread=None,
    limit=None,
) -> list:
    """Select the messages ``cmd_log`` should print.

    ``messages_by_channel`` maps channel name -> list of ``Message`` objects
    carrying ``received_at`` / ``comment_id`` (set by the cache sync). The
    messages are not mutated except for an in-place sort of each channel's list.
    """
    messages_by_channel = messages_by_channel or {}
    selected_channels = list(selected_channels or [])

    mentioned_flag = bool(mentioned)

    anchor_id = around if around is not None else thread
    is_thread = thread is not None

    for ch in list(messages_by_channel.keys()):
        messages_by_channel[ch].sort(key=lambda m: m.comment_id)

    candidates = []
    anchor_channel = None
    if anchor_id is not None:
        anchor_msg = None
        for ch in selected_channels:
            for m in messages_by_channel.get(ch, []):
                if m.id == anchor_id:
                    anchor_msg = m
                    anchor_channel = ch
                    break
            if anchor_msg is not None:
                break
        if anchor_msg is None:
            raise AnchorNotFoundError("message '{}' not found".format(anchor_id))
        if is_thread:
            msgs = messages_by_channel.get(anchor_channel, [])
            by_id_msg = {m.id: m for m in msgs}
            current = anchor_msg
            visited = set()
            while True:
                irt = current.in_reply_to
                if irt is None or irt not in by_id_msg or irt in visited:
                    break
                visited.add(current.id)
                current = by_id_msg[irt]
            root = current
            closure_ids = {root.id}
            changed = True
            while changed:
                changed = False
                for m in msgs:
                    irt = m.in_reply_to
                    if irt in closure_ids and m.id not in closure_ids:
                        closure_ids.add(m.id)
                        changed = True
            collected = [m for m in msgs if m.id in closure_ids]
            collected.sort(key=lambda m: m.comment_id)
            candidates = collected
        else:
            msgs = messages_by_channel.get(anchor_channel, [])
            sorted_msgs = sorted(msgs, key=lambda m: m.comment_id)
            idx = next(i for i, m in enumerate(sorted_msgs) if m.id == anchor_id)
            before_n = before if before is not None else 0
            after_n = after if after is not None else 0
            start = max(0, idx - before_n)
            end = min(len(sorted_msgs), idx + after_n + 1)
            candidates = list(sorted_msgs[start:end])
    else:
        for ch in selected_channels:
            candidates.extend(messages_by_channel.get(ch, []))

    def keep(m):
        if from_ is not None and m.from_ != from_:
            return False
        if to is not None:
            if not (m.to is None or m.to == to or to in (m.mentions or [])):
                return False
        if mentioned_flag:
            if not (m.to == me or me in (m.mentions or [])):
                return False
        if since is not None:
            if parse_backend_time(m.received_at) < parse_backend_time(since):
                return False
        if until is not None:
            if parse_backend_time(m.received_at) > parse_backend_time(until):
                return False
        if grep:
            if grep.lower() not in (m.content or "").lower():
                return False
        return True

    filtered = [m for m in candidates if keep(m)]

    if len(selected_channels) == 1:
        filtered.sort(key=lambda m: m.comment_id)
    else:
        filtered.sort(key=lambda m: (received_at_key(m.received_at), m.channel, m.id))

    if limit is not None:
        n = limit
        if n == 0:
            filtered = []
        else:
            filtered = filtered[-n:]
    return filtered