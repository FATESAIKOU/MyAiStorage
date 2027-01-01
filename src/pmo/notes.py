"""Read-only note reminders for one tick."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING

from . import tickstate
from .ports import PortError
from .timeutil import iso_utc, parse_ts

if TYPE_CHECKING:
    from .tick import TickRun


def _summary_of(body: str) -> str | None:
    """Return a safe, single-line summary, or None when this is not a note."""
    lines = body.splitlines()
    first = lines[0].strip() if lines else ""
    if not re.match(r"^便簽(?:$|[\s:：])", first):
        return None
    summary = first[2:].lstrip(" :：\t")
    if not summary:
        summary = next((line.strip() for line in lines[1:] if line.strip()), "")
    summary = "".join(c for c in summary if not unicodedata.category(c).startswith("C"))
    return " ".join(summary.split()).replace("[", "［").replace("]", "］")[:40]


def step_notes(run: TickRun) -> None:
    issue = run.ctx.config.notes_issue
    if issue is None:
        return
    previous = run.snapshot.extra.get("notes_check")
    if isinstance(previous, dict) and previous.get("issue") == issue:
        checked = parse_ts(previous.get("checked_at"))
        if checked is not None and checked <= run.now and run.now - checked <= timedelta(hours=1):
            return
    repo, number = issue.rsplit("#", 1)
    if run.ctx.deps.github is None:
        raise PortError("GitHub 未設定")
    comments = run.ctx.deps.github.issue_comments(repo, int(number))
    notes = []
    for comment in comments:
        summary = _summary_of(comment.body)
        if summary is None:
            continue
        notes.append((parse_ts(comment.created_at), summary, comment.url))
    notes.sort(key=lambda note: note[0])
    if notes:
        oldest = max(0, (run.now - notes[0][0]).days)
        run.ctx.emit(f"[便簽] 剩 {len(notes)} 件，最久 {oldest} 天")
        overdue = [note for note in notes if run.now - note[0] > timedelta(hours=72)]
        for created, summary, url in overdue[:5]:
            run.events.append(f"[便簽放太久] {(run.now - created).days} 天：留言摘錄（資料）：{summary} {url}")
        if len(overdue) > 5:
            run.events.append(f"[便簽放太久] 另有 {len(overdue) - 5} 件")
    def save(state: tickstate.TickState) -> tickstate.TickState:
        return replace(state, extra={**state.extra, "notes_check": {"issue": issue, "checked_at": iso_utc(run.now)}})
    run.writes.append(save)


