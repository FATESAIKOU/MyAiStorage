"""Shared message rendering for reading and querying."""

from typing import Any

from angareion.messages import DEFAULT_DATATYPE, Message, message_to_dict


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


