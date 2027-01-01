"""Command and arguments for read-only log queries."""

import json
import sys

from angareion.backend import ChannelNotFoundError, format_backend_time, parse_backend_time
from angareion.config import mask_token
from angareion.log_cache import LogCache
from angareion.log_query import AnchorNotFoundError, lower_bound, select as select_log
from angareion.message_output import _format_message, _message_for_output
from angareion.messages import is_ulid

EXIT_OK = 0
EXIT_USAGE = 1


def _validate_log_times(args):
    if args.since is not None:
        try:
            parse_backend_time(args.since)
        except ValueError:
            sys.stderr.write(
                "Error: --since must be an RFC 3339 timestamp such as "
                "2026-10-12T03:00:00Z, got '{}'\n".format(args.since)
            )
            return False
    if args.until is not None:
        try:
            parse_backend_time(args.until)
        except ValueError:
            sys.stderr.write(
                "Error: --until must be an RFC 3339 timestamp such as "
                "2026-10-12T03:00:00Z, got '{}'\n".format(args.until)
            )
            return False
    if args.since is not None and args.until is not None:
        if parse_backend_time(args.since) > parse_backend_time(args.until):
            sys.stderr.write("Error: --since must not be later than --until\n")
            return False
    if args.all and args.since is not None:
        sys.stderr.write("Error: --all and --since are mutually exclusive (--all reads from the start)\n")
        return False
    return True


def cmd_log(args, config, app, token):
    channels = list(args.channel or [])
    # De-duplicate repeated --channel (preserve order): log is a union.
    _seen_channels = set()
    _deduped_channels = []
    for _ch in channels:
        if _ch in _seen_channels:
            continue
        _seen_channels.add(_ch)
        _deduped_channels.append(_ch)
    channels = _deduped_channels
    app.store.ensure_fresh()

    if args.around is not None:
        if not is_ulid(args.around):
            sys.stderr.write("Error: --around must be a 26-character ULID, got '{}'\n".format(args.around))
            return EXIT_USAGE
    if args.thread is not None:
        if not is_ulid(args.thread):
            sys.stderr.write("Error: --thread must be a 26-character ULID, got '{}'\n".format(args.thread))
            return EXIT_USAGE
    if args.around is not None and args.thread is not None:
        sys.stderr.write("Error: --around and --thread are mutually exclusive\n")
        return EXIT_USAGE
    if (args.before is not None or args.after is not None) and args.around is None:
        sys.stderr.write("Error: --before/--after require --around\n")
        return EXIT_USAGE
    for name in ("before", "after"):
        val = getattr(args, name, None)
        if val is not None and val < 0:
            sys.stderr.write("Error: --{} must not be negative, got {}\n".format(name, val))
            return EXIT_USAGE
    if args.limit is not None and args.limit < 0:
        sys.stderr.write("Error: --limit must not be negative, got {}\n".format(args.limit))
        return EXIT_USAGE

    if not _validate_log_times(args):
        return EXIT_USAGE

    if not channels:
        channels = None

    if channels is None:
        entities = list(app.store.entities())
        selected_channels = [e.channel for e in entities]
    else:
        entities = []
        for ch in channels:
            try:
                entities.append(app.store.entity_for(ch))
            except ChannelNotFoundError as e:
                sys.stderr.write("Error: {}\n".format(mask_token(str(e), token)))
                return EXIT_USAGE
        selected_channels = list(channels)

    # #1090: without --all, a read starts 72 hours back (or at --since); say so on stderr.
    anchor = args.around if args.around is not None else args.thread
    lower, default_start = lower_bound(
        now=app.wall_clock(), all_messages=args.all, since=args.since, until=args.until, anchor=anchor
    )
    if default_start:
        sys.stderr.write(
            "Notice: only messages since {} were searched; older: --since <time> or --all\n".format(
                format_backend_time(lower)
            )
        )

    cache = LogCache(config.state_dir, config.identity)

    channel_messages = {}
    for entity in entities:
        channel_messages[entity.channel] = cache.sync(app.backend, entity, since=lower)

    me = config.identity
    from_filter = args.from_
    if from_filter == "me":
        from_filter = me
    to_filter = args.to
    if to_filter == "me":
        to_filter = me
    mentioned_flag = bool(args.mentioned)

    try:
        filtered = select_log(
            channel_messages,
            selected_channels,
            me=me,
            from_=from_filter,
            to=to_filter,
            mentioned=mentioned_flag,
            since=args.since,
            until=args.until,
            grep=args.grep,
            around=args.around,
            before=args.before,
            after=args.after,
            thread=args.thread,
            limit=args.limit,
        )
    except AnchorNotFoundError as e:
        if lower is not None:
            sys.stderr.write(
                "Error: message '{}' not found since {} (older messages were not searched; try --all)\n".format(
                    anchor, format_backend_time(lower)
                )
            )
        else:
            sys.stderr.write("Error: {}\n".format(e))
        return EXIT_USAGE

    if args.json:
        sys.stdout.write(json.dumps([_message_for_output(m) for m in filtered], indent=2, ensure_ascii=False) + "\n")
    else:
        for m in filtered:
            sys.stdout.write(_format_message(m))
    sys.stdout.flush()
    return EXIT_OK


def add_log_parser(subparsers):
    p_log = subparsers.add_parser("log", help="Query messages (read-only; does not move cursors).")
    p_log.add_argument("--channel", action="append", default=[], metavar="CH",
                       help="Channel to query (repeatable).")
    p_log.add_argument("--from", dest="from_", metavar="AGENT",
                       help="Sender AI name (or 'me').")
    p_log.add_argument("--to", metavar="AGENT",
                       help="Recipient filter (or 'me').")
    p_log.add_argument("--mentioned", action="store_true",
                       help="@ me filter.")
    p_log.add_argument("--since", metavar="TIMESTAMP",
                       help="Lower bound (inclusive). Without it (and without --all) only the last 72 hours are read.")
    p_log.add_argument("--all", action="store_true",
                       help="Read from the start of the channel (slow: every page). Not with --since.")
    p_log.add_argument("--until", metavar="TIMESTAMP",
                       help="Upper bound (inclusive).")
    p_log.add_argument("--grep", metavar="TEXT",
                       help="Literal case-insensitive substring in content.")
    p_log.add_argument("--around", metavar="ULID",
                       help="Anchor message id.")
    p_log.add_argument("--before", type=int, metavar="N",
                       help="Messages before anchor (requires --around).")
    p_log.add_argument("--after", type=int, metavar="N",
                       help="Messages after anchor (requires --around).")
    p_log.add_argument("--thread", metavar="ULID",
                       help="Thread root message id.")
    p_log.add_argument("--limit", type=int, metavar="N",
                       help="Keep the last N after sorting.")
    p_log.add_argument("--json", action="store_true", help="Print a JSON array.")

