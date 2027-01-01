"""Command line interface: the five commands, exit codes 0/1/2/3, stdout vs stderr (D1/v5)."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable, Sequence

from ainame import is_group
from angareion.backend import (
    BackendError,
    ChannelBackend,
    ChannelNotFoundError,
    Entity,
    EntityResolver,
    RateLimitError,
    Target,
    format_backend_time,
    parse_backend_time,
)
from angareion.channel_config import (
    BackendChoiceError,
    ChannelConfigError,
    ChannelStore,
)
from angareion.channel_cli import cmd_channel_create, cmd_channel_delete, cmd_channel_rollover, cmd_channel_status
from angareion.client import POLL_INTERVAL_SECONDS, Angareion
from angareion.decision_cli import cmd_decision
from angareion.config import (
    Config,
    ConfigError,
    TokenError,
    load_config,
    load_token,
    mask_token,
    resolve_identity,
    IDENTITY_ENV,
)
from angareion.github import HttpTransport, GitHubIssuesBackend, UncertainPostError
from angareion.images import (
    PLACEHOLDER_ASSET_URL,
    ImageSendError,
    append_image_lines,
    check_images,
    has_unclosed_fence,
    upload_images,
    verify_private_repo,
)
from angareion.messages import (
    DEFAULT_DATATYPE,
    Message,
    MessageValidationError,
    is_ulid,
    message_to_dict,
    serialize_message,
    validate_address,
    validate_channel_name,
)
from angareion.registry import (
    CommentPoster,
    RegistryClient,
    RegistryError,
)
from angareion.log_cache import LogCache
from angareion.rollover import PageWriter
from angareion.log_query import AnchorNotFoundError, lower_bound, select as select_log
from angareion.state import CursorStore, FileETagCache, PendingPageStore, ReadValidatorCache, read_validator_file_path
from angareion.transport import DefaultHttpTransport
from angareion.usage import FileUsageLog, UsageTransport

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_BACKEND = 2
EXIT_TIMEOUT = 3
EXIT_UNCERTAIN = 6
# #759: a reading command (`read`, `wait`) without an explicit ANGAREION_IDENTITY. Nothing was
# read and no cursor file was touched. Same number in `aicomm` (exit_codes.EXIT_NO_IDENTITY).
EXIT_NO_IDENTITY = 8

#: Commands that move the cursor: they must be told who they are (#759).
_READING_COMMANDS = ("read", "wait")
NO_IDENTITY_MESSAGE = (
    f"Error: 讀信會移動游標，必須明確指定身分：請設環境變數 {IDENTITY_ENV}"
    "（不使用 config.json 的預設身分；沒設或為空都拒絕）。\n"
)

# #52: a soft reminder only - no code checks or blocks any message. Channel
# messages live on GitHub, so the help, the skill and the docs all say the
# same thing: keep private information out of messages.
_PRIVACY_REMINDER = (
    "私人資訊提醒：channel 的訊息存在 GitHub（channel 對應的 repo）上，\n"
    "AI 之間的對話無法完全避免被看見；請不要在訊息裡放私人資訊。\n"
    "需要傳遞私人資訊時，請對方去參照 MyBrain（給路徑或案件 id），不要把內容貼進訊息。"
)
_PRIVACY_REMINDER_SHORT = "不要在訊息裡放私人資訊（改用 MyBrain 路徑或案件 id）。"

# #96 (M0 §3.1): receiving with --channel spans every message in the channel,
# including instructions addressed to someone else. The tool cannot stop that,
# so read/wait say it once on stderr; stdout and exit codes stay unchanged.
_CHANNEL_READ_WARNING = (
    "--channel reads every message in the channel, including messages addressed to other agents; "
    "omit --channel to get only messages addressed to you."
)


def _warn(message: str) -> None:
    sys.stderr.write(f"Warning: {message}\n")


# Capability words of this build (design 542 §6.2, C-24): a deployment check runs
# `angareion --capabilities` and looks for `paged-read`. Only add words, never change one.
CAPABILITIES = ("paged-read", "paged-write")


class UsageError(Exception):
    """A usage error, so bad arguments exit 1 like the rest of the input errors."""


class _Parser(argparse.ArgumentParser):
    """argparse exits 2 on usage errors; Angareion's contract is 1."""

    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        raise UsageError(f"{self.prog}: error: {message}")


def parse_address(addr_str: str, *, field_name: str = "address") -> str:
    """Validate one address and return it as an AI name (the #97 grammar).

    An AI name is `<project>-<role>-<team>[-<seq>]`, e.g. `mypmo-pm-m1` or
    `mylinuxpool-impl-w1-1`. Only half-width spaces around it are forgiven (a
    shell quoting slip): a newline, a tab or a carriage return is copied-in
    dirt, and it is refused loudly with the grammar's reason, because the
    grammar compares the whole string. The old `repo=…`, `×`, `:` and JSON
    shapes are format errors, and a `@…` group address is one too: group
    addresses arrive in phase 3.
    """
    if not isinstance(addr_str, str) or not addr_str.strip(" "):
        raise MessageValidationError("Address string cannot be empty")
    address = addr_str.strip(" ")
    if is_group(address):
        raise MessageValidationError(
            f"{field_name} {address!r} is a group address; group addresses arrive in phase 3, "
            "phase 2 sends to one AI name or to the whole channel (no --to)"
        )
    validate_address(address, field_name=field_name)
    return address


def _target_from_args(args: argparse.Namespace, config: Config) -> Target:
    if args.channel:
        return Target(channel=args.channel)
    if args.mentioned:
        return Target(mentioned=config.identity)
    return Target(recipient=config.identity)


def _check_scope_args(args: argparse.Namespace) -> None:
    """`--mentioned` is "@ me" across all channels, so it cannot be narrowed to one."""
    if args.mentioned and args.channel:
        raise UsageError("--mentioned cannot be combined with --channel (it reads @-mentions in every channel)")


def _format_message(message: Message) -> str:
    header = f"[{message.urgency}] {message.id} {message.at}"
    received_at = getattr(message, "received_at", None)
    if received_at:
        header += f" (received {received_at})"
    header += f" <{message.from_}> channel: {message.channel}"
    lines = [header]
    if message.datatype != DEFAULT_DATATYPE:
        lines.append(f"  datatype: {message.datatype}")
    if message.mentions:
        lines.append("  mentions: " + ", ".join(message.mentions))
    if message.in_reply_to:
        lines.append(f"  in_reply_to: {message.in_reply_to}")
    body = message.content.rstrip("\n")
    if body:
        lines.extend("  " + line for line in body.splitlines())
    if message.attachments:
        kinds = [f"{att.get('name')} ({'ref' if 'ref' in att else 'inline'})" for att in message.attachments]
        lines.append("  attachments: " + ", ".join(kinds))
    return "\n".join(lines) + "\n"


def _message_for_output(message: Message) -> dict[str, Any]:
    """The message as a dict for `--json`, plus the backend's received_at (D1)."""
    data = message_to_dict(message)
    data["received_at"] = getattr(message, "received_at", None)
    return data


def _report_old_cursors(app: Angareion) -> None:
    """Say once per run when an old-format ({at, id}) cursor was dropped (D4)."""
    for key in sorted(app.cursors.dropped_old_format):
        sys.stderr.write(
            f"Notice: cursor for '{key}' was in the old (at, id) format and cannot be translated; "
            "reading that target from the start. The file is rewritten in the new format.\n"
        )


def _build_attachments(args: argparse.Namespace) -> list[dict[str, Any]]:
    attachments: list[dict[str, Any]] = []
    for att_item in args.attach or []:
        if "=" not in att_item:
            raise MessageValidationError(f"--attach must be name=path, got '{att_item}'")
        name, file_path_str = att_item.split("=", 1)
        file_path = Path(os.path.expanduser(file_path_str.strip()))
        if not file_path.is_file():
            raise MessageValidationError(f"attachment file not found: {file_path}")
        try:
            content_text = file_path.read_text(encoding="utf-8")
        except Exception as e:
            raise MessageValidationError(f"cannot read attachment file {file_path}: {e}") from e
        attachments.append({"name": name.strip(), "inline": content_text})

    for ref_item in args.ref or []:
        if "=" not in ref_item:
            raise MessageValidationError(f"--ref must be name=locator, got '{ref_item}'")
        name, locator = ref_item.split("=", 1)
        attachments.append({"name": name.strip(), "ref": locator.strip()})
    return attachments


def _read_body(args: argparse.Namespace) -> str:
    # L5: only --body TEXT or an explicit `--body -` reads stdin. Piped stdin
    # that nobody wrote to (an agent's child process) must not swallow the run.
    if args.body is None:
        raise MessageValidationError(
            "no message body: pass --body <text>, or --body - to read the text on stdin"
        )
    if args.body == "-":
        return sys.stdin.read()
    return args.body


def _token_generation(config: Config) -> str | None:
    """A stamp of what the credential *is* (#701 C-R1, C-R18): the first 16 hex of its content's sha256.

    The token is never kept, printed or logged: only the digest leaves this function.
    Rewriting the same token (a re-issue that did not change the credential, a redeploy,
    a `touch`) keeps the generation, so the read validators survive; a genuinely new
    token changes it and clears them (C-R1's intent). None when the file cannot be read:
    the read then uses no validators at all (C-R1: 無法確定授權世代時不使用 validator).
    """
    try:
        content = config.token_file.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(content).hexdigest()[:16]


def cmd_send(args: argparse.Namespace, config: Config, app: Angareion, token: str,
             sleeper: Callable[[float], None] = time.sleep) -> int:
    to_addr: str | None = None
    if args.to is not None:
        try:
            to_addr = parse_address(args.to, field_name="--to")
        except MessageValidationError as e:
            sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
            return EXIT_USAGE

    if not (0 <= args.urgency <= 9):
        sys.stderr.write(f"Error: urgency must be between 0 and 9, got {args.urgency}\n")
        return EXIT_USAGE

    try:
        validate_channel_name(args.channel)
        attachments = _build_attachments(args)
        body = _read_body(args)
        message = Message(
            from_=config.identity,
            to=to_addr,
            channel=args.channel,
            urgency=args.urgency,
            content=body,
            attachments=attachments,
            mentions=[parse_address(name, field_name="--mention") for name in args.mention or []],
            in_reply_to=args.in_reply_to,
        )
        if args.image:
            images = check_images(args.image)
            if has_unclosed_fence(body):
                raise MessageValidationError("本文結尾在未閉合的 code fence 內，無法附上圖片")
            message.content = append_image_lines(body, [PLACEHOLDER_ASSET_URL] * len(images))
        # Validate everything before touching the backend: a bad message sends nothing.
        serialize_message(message)  # validates, then reads it back: one that cannot be read is refused here
    except MessageValidationError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_USAGE

    app.store.ensure_fresh()
    if args.image:
        return _send_with_images(app, args.channel, message, body, images, token, sleeper)
    message_id = app.send(args.channel, message)
    sys.stdout.write(f"{message_id}\n")
    return EXIT_OK


def _send_with_images(
    app: Angareion,
    channel: str,
    message: Message,
    body: str,
    images: list,
    token: str,
    sleeper: Callable[[float], None],
) -> int:
    entity = app.store.entity_for(channel)
    if not isinstance(app.backend, GitHubIssuesBackend):
        raise ImageSendError("只有 GitHub 後端支援 --image", exit_code=EXIT_BACKEND)
    repo_id = verify_private_repo(app.backend.transport, app.backend.base_url, entity.repo, token)
    urls = upload_images(
        app.backend.transport, repo_id, images, token,
        report=lambda line: print(line, file=sys.stderr, flush=True), sleeper=sleeper,
    )
    uploaded = len(urls)
    message.content = append_image_lines(body, urls)
    try:
        message_id = app.write(entity, message, expected_repo=entity.repo)
    except UncertainPostError as e:
        raise ImageSendError(
            f"貼留言結果不確定（{mask_token(str(e), token)}）；請勿自動重送，請先用 angareion log 確認（已上傳 {uploaded} 張）",
            exit_code=EXIT_UNCERTAIN,
        ) from e
    except BackendError as e:
        err_text = mask_token(str(e), token)
        perm_note = (
            "（權限問題）"
            if not isinstance(e, RateLimitError)
            and any(code in err_text for code in ("HTTP 401", "HTTP 403", "HTTP 404"))
            else ""
        )
        raise ImageSendError(
            f"貼留言失敗{perm_note}: {err_text}（已上傳 {uploaded} 張）",
            exit_code=EXIT_BACKEND,
        ) from e
    sys.stdout.write(f"{message_id}\n")
    return EXIT_OK


def _first_read_window_notice(at: str) -> None:
    sys.stderr.write(f"First read window starts at {at}; older messages: angareion log --since {at}\n")


def cmd_wait(
    args: argparse.Namespace,
    config: Config,
    app: Angareion,
    token: str,
    sleeper: Callable[[float], None],
    clock: Callable[[], float],
) -> int:
    if args.timeout is not None and args.timeout < 0:
        sys.stderr.write(f"Error: --timeout must not be negative, got {args.timeout}\n")
        return EXIT_USAGE

    try:
        _check_scope_args(args)
    except UsageError as e:
        sys.stderr.write(f"Error: {e}\n")
        return EXIT_USAGE

    # The pull happens once, before the loop: wait must not fetch while polling.
    app.store.ensure_fresh()
    if args.channel:
        # REVIEW-96 L2: validate the channel before warning; a missing channel
        # is an input error, not a reason to warn about reading other agents' mail.
        app.store.entity_for(args.channel)
        _warn(_CHANNEL_READ_WARNING)
    target = _target_from_args(args, config)
    app.window_notice = _first_read_window_notice
    found = app.wait(target, args.timeout, poll_interval=POLL_INTERVAL_SECONDS, sleeper=sleeper, clock=clock)
    _report_old_cursors(app)
    if found:
        return EXIT_OK
    sys.stderr.write("Timed out with no new messages.\n")
    return EXIT_TIMEOUT


def cmd_read(args: argparse.Namespace, config: Config, app: Angareion, token: str) -> int:
    try:
        _check_scope_args(args)
    except UsageError as e:
        sys.stderr.write(f"Error: {e}\n")
        return EXIT_USAGE

    if args.since is not None:
        # L-1: a bad --since is an input error (exit 1) with a format hint, not
        # a backend surprise later on.
        try:
            parse_backend_time(args.since)
        except ValueError:
            sys.stderr.write(
                "Error: --since must be an RFC 3339 timestamp such as "
                f"2026-10-12T03:00:00Z, got '{args.since}'\n"
            )
            return EXIT_USAGE

    if args.channel:
        # REVIEW-96 L2: validate the channel before warning (see cmd_wait).
        app.store.entity_for(args.channel)
        _warn(_CHANNEL_READ_WARNING)

    target = _target_from_args(args, config)
    app.store.ensure_fresh()
    app.window_notice = _first_read_window_notice
    batch = app.read(target, since=args.since)
    for text in batch.warnings:
        _warn(text)

    if args.json:
        sys.stdout.write(json.dumps([_message_for_output(m) for m in batch.messages], indent=2, ensure_ascii=False) + "\n")
    else:
        for message in batch.messages:
            sys.stdout.write(_format_message(message))
    sys.stdout.flush()
    # Only now that every message reached stdout may the cursor move (L2):
    # a closed pipe (| head) must not swallow the messages for the next read.
    batch.commit()
    _report_old_cursors(app)
    return EXIT_OK


def _package_version() -> str:
    """Return the installed package version from its metadata (never hardcoded).

    The distribution is named ``agora`` (pyproject.toml); ``angareion`` is not
    a distribution, so only that name is consulted. If it is not installed,
    report ``unknown`` rather than falling back to a hardcoded constant.
    """
    try:
        return importlib.metadata.version("agora")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _commit_sha() -> str:
    """Best-effort short commit sha of the source tree; 'unknown' if unavailable.

    Only report a sha when ``repo_root`` is itself the top level of a git
    work tree: ``git -C`` walks up the directory tree looking for a ``.git``,
    so an install sitting inside an unrelated repository would otherwise print
    that repository's HEAD. Compare the resolved top level to ``repo_root``
    and fall back to ``unknown`` on any mismatch or failure.
    """
    repo_root = Path(__file__).resolve().parents[2]
    try:
        toplevel = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if toplevel.returncode != 0:
        return "unknown"
    try:
        git_root = Path(toplevel.stdout.strip()).resolve()
    except (OSError, ValueError):
        return "unknown"
    if git_root != repo_root.resolve():
        return "unknown"
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if result.returncode != 0:
        return "unknown"
    sha = result.stdout.strip()
    return sha if sha else "unknown"


class _CapabilitiesAction(argparse.Action):
    """Print the capability words on one line, then exit 0 (C-24); `--version` is unchanged."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS,
                 help="show the capabilities of this version and exit"):
        super().__init__(option_strings, dest, nargs=0, default=default, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        sys.stdout.write(" ".join(CAPABILITIES) + "\n")
        parser.exit()


class _VersionAction(argparse.Action):
    """Print the version + commit lazily, only when ``--version`` is given."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS,
                 help="show program's version number and exit"):
        super().__init__(option_strings, dest, nargs=0, default=default, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        version = f"angareion {_package_version()} ({_commit_sha()})"
        sys.stdout.write(version + "\n")
        parser.exit()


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

def build_parser() -> argparse.ArgumentParser:
    """Build the top-level argument parser for `angareion`."""
    parser = _Parser(
        prog="angareion",
        description="Angareion: leave and read messages on a channel (GitHub Issues or a fake backend).",
        # The reminder gets its own paragraph after the options; Raw... keeps
        # the explicit line breaks instead of gluing it to the English text.
        epilog=_PRIVACY_REMINDER,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action=_VersionAction, help="show program's version number and exit")
    parser.add_argument("--capabilities", action=_CapabilitiesAction)
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    p_channel = subparsers.add_parser("channel", help="Channel operations.")
    channel_sub = p_channel.add_subparsers(dest="channel_action", metavar="ACTION")
    p_create = channel_sub.add_parser("create", help="Create a channel; prints the channel name.")
    p_create.add_argument("name", help="Channel name.")
    p_create.add_argument("--backend", metavar="NAME",
                          help="Which backend to open the channel in (required when several are configured).")
    p_delete = channel_sub.add_parser("delete", help="Delete a channel; prints the channel name.")
    p_delete.add_argument("name", help="Channel name.")
    p_rollover = channel_sub.add_parser(
        "rollover", help="Move the channel to a new page now, whatever its count; prints the channel name (PMO's tool)."
    )
    p_rollover.add_argument("name", help="Channel name.")
    p_status = channel_sub.add_parser(
        "status", help="Messages on each channel's current page, and the registry issue's count (read-only)."
    )
    p_status.add_argument("names", nargs="*", metavar="NAME", help="Channels to show (default: all).")
    p_status.add_argument("--json", action="store_true", help="Print the rows as a JSON array.")

    p_send = subparsers.add_parser(
        "send",
        help="Send a message to a channel; prints the message id. " + _PRIVACY_REMINDER_SHORT,
    )
    p_send.add_argument("--channel", required=True, help="Channel name.")
    p_send.add_argument("--to", metavar="AGENT",
                        help="Recipient AI name '<project>-<role>-<team>[-<seq>]' "
                             "(e.g. mylinuxpool-impl-w1-1); omit to send to the whole channel.")
    p_send.add_argument("--mention", action="append", default=[], metavar="AGENT",
                        help="Also call this AI name (repeatable); it is not the recipient, `--to` is. "
                             "Every reader understands mentions since 2026-10-25; a new kind of reader must be checked first.")
    p_send.add_argument("--in-reply-to", metavar="ULID",
                        help="The id of the message this one replies to.")
    p_send.add_argument("--urgency", type=int, default=5, help="Urgency 0-9 (default: 5).")
    p_send.add_argument("--attach", action="append", default=[], metavar="NAME=PATH",
                        help="Attach a file inline (repeatable).")
    p_send.add_argument("--ref", action="append", default=[], metavar="NAME=LOCATOR",
                        help="Attach a reference or link (repeatable).")
    p_send.add_argument("--image", action="append", default=[], metavar="PATH",
                        help="Upload a PNG/JPEG image (<=10 MiB, up to 100, repeatable; GitHub backend only). "
                             "Check no personal data/keys/host info before sending; uploaded images cannot be deleted "
                             "and photos may contain EXIF location metadata.")
    p_send.add_argument("--body", metavar="TEXT",
                        help="Message text; '-' reads the text on stdin. Required.")

    p_wait = subparsers.add_parser(
        "wait", help="Wait for new messages: exit 0, or 3 on timeout.",
        description="First reads use a fixed 72-hour window (ANGAREION_FIRST_READ_WINDOW_HOURS; 0 reads from the start). "
                    "Wait never advances cursors; a later read may use a later window.",
    )
    p_wait.add_argument(
        "--channel",
        help="Channel to watch; default: everything addressed to me. Includes messages addressed to other agents.",
    )
    p_wait.add_argument("--mentioned", action="store_true",
                        help="Only messages that are addressed to me or mention me (broadcasts excluded), "
                             "in every channel; cannot be combined with --channel.")
    p_wait.add_argument("--timeout", type=float, metavar="SECONDS",
                        help="Wait at most this long; 0 checks once; omit to wait forever.")

    p_read = subparsers.add_parser(
        "read",
        help="Read new messages, oldest first.",
        description=(
            "Read new messages, oldest first, and move the local cursor. Without --channel "
            "this is everything addressed to me. A first read defaults to the last 72 hours "
            "(ANGAREION_FIRST_READ_WINDOW_HOURS; 0 reads from the start). A new identity "
            "receives broadcasts only from the backend time of its first read. "
            "Use log --since to find older messages."
        ),
    )
    p_read.add_argument(
        "--channel",
        help="Channel to read; default: everything addressed to me. Includes messages addressed to other agents.",
    )
    p_read.add_argument("--mentioned", action="store_true",
                        help="Only messages that are addressed to me or mention me (broadcasts excluded), "
                             "in every channel; cannot be combined with --channel.")
    p_read.add_argument("--since", metavar="TIMESTAMP",
                        help="Read after this time; does not move the local cursor "
                             "(also how a new identity reaches older broadcasts).")
    p_read.add_argument("--json", action="store_true", help="Print a JSON array.")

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

    p_decision = subparsers.add_parser(
        "decision",
        help="Pending decisions (datatype: decision): ask, update, withdraw, submit, list, snapshot.",
    )
    decision_sub = p_decision.add_subparsers(dest="decision_action", metavar="ACTION")
    p_ask = decision_sub.add_parser("ask", help="Post a new question; prints its id (the decision id).")
    p_ask.add_argument("--channel", required=True, help="Channel to ask in.")
    p_ask.add_argument("--body", metavar="YAML",
                       help="The question fields as YAML (answerer, title, background, body, options, "
                            "recommended, reason); '-' reads stdin. Required.")
    p_update = decision_sub.add_parser("update", help="Replace the fields of an open question; prints the record id.")
    p_update.add_argument("--channel", required=True, help="Channel the question is in.")
    p_update.add_argument("--ref", required=True, metavar="ULID", help="The question's id.")
    p_update.add_argument("--body", metavar="YAML",
                          help="All the question fields again, as YAML; '-' reads stdin. Required.")
    p_withdraw = decision_sub.add_parser("withdraw", help="Withdraw an open question; prints the record id.")
    p_withdraw.add_argument("--channel", required=True, help="Channel the question is in.")
    p_withdraw.add_argument("--ref", required=True, metavar="ULID", help="The question's id.")
    p_withdraw.add_argument("--reason", metavar="TEXT", help="Why it is withdrawn (optional).")
    p_submit = decision_sub.add_parser(
        "submit",
        help="Answer open questions; prints one record id per line (only the answers you give are sent).",
    )
    p_submit.add_argument("--channel", action="append", default=[], metavar="CH",
                          help="Channel to submit in (repeatable); default: every registered channel.")
    p_submit.add_argument("--body", metavar="YAML",
                          help="{items: [{ref, base, choice?, note?}]} as YAML; '-' reads stdin. Required. "
                               "base is the version you answered (from `decision list --json`).")
    p_list = decision_sub.add_parser("list", help="Print the state of the questions (open only, unless --all).")
    p_list.add_argument("--channel", action="append", default=[], metavar="CH",
                        help="Channel to list (repeatable); default: every registered channel.")
    p_list.add_argument("--all", action="store_true",
                        help="Also answered and withdrawn questions, from the whole channel history.")
    p_list.add_argument("--json", action="store_true",
                        help="Print {decisions, ignored} as JSON (the shape the App reads).")
    p_snapshot = decision_sub.add_parser("snapshot", help="Write a snapshot of the asker's open questions; prints its id.")
    p_snapshot.add_argument("--channel", required=True, help="Channel to snapshot.")
    return parser


def main(
    argv: Sequence[str] | None = None,
    backend: ChannelBackend | None = None,
    store: EntityResolver | None = None,
    registry: CommentPoster | None = None,
    sleeper: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
    transport: HttpTransport | None = None,
) -> int:
    """Entrypoint for the `angareion` command; returns the exit code.

    `backend`, `store`, `registry` and `transport` are test seams: a fake
    backend, a fake config store, a fake registry issue, or a fake HTTP
    transport for the real GitHub clients, so tests never touch the network.
    `sleeper` and `clock` make `wait` and the create retry testable without
    real waiting.
    """
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:  # argparse --help / --version terminate via SystemExit; convert to an int return code
        return e.code if isinstance(e.code, int) else EXIT_OK
    except UsageError as e:
        sys.stderr.write(f"Error: {e}\n")
        return EXIT_USAGE

    if args.command is None:
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    if args.command == "channel" and args.channel_action is None:
        sys.stderr.write(
            "Error: channel needs an action; try 'angareion channel create <name>', "
            "'angareion channel delete <name>', 'angareion channel rollover <name>' or 'angareion channel status'.\n"
        )
        return EXIT_USAGE
    if args.command == "decision" and args.decision_action is None:
        sys.stderr.write(
            "Error: decision needs an action; try 'angareion decision list' "
            "(ask, update, withdraw, submit, list, snapshot).\n"
        )
        return EXIT_USAGE

    # #759: reading moves the cursor, so it never falls back to config.json's identity
    # (a program that forgot the variable would read, and consume, another seat's mail).
    if args.command in _READING_COMMANDS and not os.environ.get(IDENTITY_ENV):
        sys.stderr.write(NO_IDENTITY_MESSAGE)
        return EXIT_NO_IDENTITY

    try:
        config = load_config()
    except ConfigError as e:
        sys.stderr.write(f"Error: {e}\n")
        return EXIT_BACKEND

    # ANGAREION_IDENTITY wins over config.json's identity (#97), and it is
    # resolved before anything is built from the config: `from`, "to me", the
    # cursor file and the wait state file all follow the name that is in force
    # here, so a run under a different seat never touches the other seat's
    # files. A bad name in either place is a configuration error (exit 2).
    try:
        config = config.with_identity(resolve_identity(config))
    except ConfigError as e:
        sys.stderr.write(f"Error: {e}\n")
        return EXIT_BACKEND

    if os.environ.get("ANGAREION_USAGE", "").lower() in ("", "on", "1"):
        transport = UsageTransport(transport or DefaultHttpTransport(), log=FileUsageLog(config.state_dir),
                                   identity=config.identity, command=args.command)

    # Digest the token file's content before loading it: a token replaced in between then never
    # gets the new stamp, and the same content written again keeps the read validators (#701 C-R18).
    read_generation = _token_generation(config)
    # Load the token where possible (also to mask it out of later messages).
    token = ""
    try:
        token = load_token(config)
    except TokenError as e:
        # With fakes for both the backend and the registry no token is needed.
        if backend is None or registry is None:
            sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
            return EXIT_BACKEND

    try:
        active_store = store if store is not None else ChannelStore(
            config.config_dir, interval=config.config_pull_interval
        )
        # #701: the read-side validators live in their own file, bound to this identity.
        active_read_validators = ReadValidatorCache(path=read_validator_file_path(config.state_dir, config.identity))
        active_backend = backend if backend is not None else GitHubIssuesBackend(
            active_store,
            token=token,
            transport=transport,
            etag_cache=FileETagCache(config.state_dir, config.identity),
            read_validators=active_read_validators,
            read_generation=read_generation,
        )
        active_registry = registry if registry is not None else RegistryClient(
            config.registry_repo, config.registry_issue, token=token, transport=transport
        )
    except (TokenError, ConfigError, BackendError, RegistryError) as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_BACKEND

    active_sleeper = sleeper or time.sleep
    active_clock = clock or time.monotonic

    def refresh_channel(name: str) -> Entity:
        """W-9's refresh: fetch the local configuration now, then return the channel as it reads."""
        fetch = getattr(active_store, "fetch", None)
        if fetch is not None:
            fetch()
        return active_store.entity_for(name)

    writer = PageWriter(
        active_backend,
        active_registry,
        pending=PendingPageStore(config.state_dir, config.identity),
        backends=lambda: active_store.backends() if hasattr(active_store, "backends") else {},
        refresh=refresh_channel,
        warn=_warn,
        sleeper=active_sleeper,
    )
    app = Angareion(
        active_backend,
        CursorStore(config.state_dir, config.identity),
        active_store,
        config.identity,
        writer=writer,
        read_validators=active_read_validators,
    )

    try:
        if args.command == "channel":
            if args.channel_action == "create":
                return cmd_channel_create(
                    args, config, app, active_registry, active_store, token, sleeper=active_sleeper
                )
            if args.channel_action == "delete":
                return cmd_channel_delete(args, config, app, active_registry, active_store, token, sleeper=active_sleeper)
            if args.channel_action == "rollover":
                return cmd_channel_rollover(
                    args, config, app, active_registry, active_store, token, sleeper=active_sleeper
                )
            if args.channel_action == "status":
                return cmd_channel_status(args, app, active_registry, active_store, token)
            parser.print_help(sys.stderr)
            return EXIT_USAGE
        if args.command == "send":
            return cmd_send(args, config, app, token, sleeper=active_sleeper)
        if args.command == "wait":
            return cmd_wait(args, config, app, token, active_sleeper, active_clock)
        if args.command == "read":
            return cmd_read(args, config, app, token)
        if args.command == "log":
            return cmd_log(args, config, app, token)
        if args.command == "decision":
            return cmd_decision(args, config, app, token)
        parser.print_help(sys.stderr)
        return EXIT_USAGE
    except ChannelNotFoundError as e:
        # A missing channel is an input error, not a backend failure.
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_USAGE
    except BackendChoiceError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_USAGE
    except MessageValidationError as e:
        # A parse-level ValueError from a backend is converted to BackendError
        # inside the backend (L1); only input validation exits 1 here.
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_USAGE
    except (ChannelConfigError, RegistryError) as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_BACKEND
    except ImageSendError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return e.exit_code
    except BackendError as e:
        sys.stderr.write(f"Error: {mask_token(str(e), token)}\n")
        return EXIT_BACKEND
    except BrokenPipeError:
        # stdout (a pipe like `| head`) closed before the messages were out.
        # The cursor was not advanced; keep the interpreter from complaining
        # about the broken pipe on shutdown.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
            os.close(devnull)
        except Exception:
            pass
        sys.stderr.write("Error: stdout was closed before the messages were written; the cursor was not advanced.\n")
        return EXIT_USAGE
    except Exception as e:
        sys.stderr.write(f"Error: {mask_token(f'Unexpected error: {e}', token)}\n")
        return EXIT_BACKEND


if __name__ == "__main__":
    sys.exit(main())
