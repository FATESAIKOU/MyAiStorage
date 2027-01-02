"""`agora import session --session <S>` (#826): what is checked before E is written back into S.

Judgement only, and nothing is written here: no stage, no upload, no print, no write lock, no
lease taken or taken over. The command (`cli`) exports E once, takes S's write lock, writes and
prints; this module answers four questions (design `docs/design-notes/826-import-session-writeback.md`):

- `check_target`  (steps 2-4) the local preconditions, the base snapshot and the Drive side;
- `check_lineage` (step 5)    E's relation to S, and that E is not less conversation than S;
- `recheck`       (step 7)    inside S's write lock, local files only, whether the snapshot held.
- `continue_verdict` decides whether a continuation can write, must recollect, or conflicts.

A refusal is a `Refusal`, never an exception, so a caller cannot mistake one for a failure.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import Literal

from agora import header as h
from agora import lease, publish, store
from agora.agents.base import Agent, AgentError, Exported, content_turn_count, turns_of
from agora.exit_codes import (EXIT_INPUT, EXIT_LEASE_CONFLICT, EXIT_LEASE_UNVERIFIED, EXIT_LOCKED,  # noqa: F401
                              EXIT_REMOTE_MISS)

#: The marker line of the refusals that are not a lease answer (the lease ones use `agora-lease-*`).
REFUSED_MARKER = "agora-writeback-refused"


@dataclass(frozen=True)
class Refusal:
    """Nothing was written. `code` is the JSON code (None: no JSON line); `kind` says which marker.

    kind: "writeback" (`agora-writeback-refused`), "lease" (`agora-lease-conflict|unverified` by
    exit), "remote-miss" (`agora-remote-miss`), "locked" (`agora-locked`, the caller words it).
    `offline_rc` set means `agora-remote-offline` goes first; `stop` set (a deadline or a rate limit),
    its marker line (`agora-deadline` / `agora-rate-limited`, `remote_exit`'s).
    """
    exit: int
    kind: Literal["writeback", "lease", "remote-miss", "locked"]
    code: str | None
    message: str
    offline_rc: int | None = None
    stop: store.RemoteStop | None = None


@dataclass(frozen=True)
class Target:
    """What the checks established about S. `base` is the Drive version this write is over."""
    ulid: str
    header: dict
    snapshot: tuple[str | None, str | None]      # (B, O_md5) as `publish.base_snapshot` said
    base: str
    remote_md5: str


def _refused(code: str, message: str, exit_code: int = EXIT_INPUT) -> Refusal:
    return Refusal(exit_code, "writeback", code, message)


def _locked(message: str = "") -> Refusal:
    return Refusal(EXIT_LOCKED, "locked", None, message)


def _unverified(message: str, **kw) -> Refusal:
    return Refusal(EXIT_LEASE_UNVERIFIED, "lease", "unverified", message, **kw)


def _offline(err: BaseException | None) -> int:
    """The rclone exit status of a failed Drive call (-1 when it never got one)."""
    returncode = getattr(err, "returncode", None)
    if returncode is None:
        returncode = getattr(err, "rclone_returncode", None)
    return returncode if returncode is not None else -1


def from_stop(e: store.RemoteStop, what: str | None = None) -> Refusal:
    """The refusal of a check that a deadline or a rate limit ended: unverified (8), nothing written (C-33 (W))."""
    word = "遠端限流中" if isinstance(e, store.RateLimited) else "遠端期限用完"
    return _unverified(f"{word}（{what}），沒有寫入" if what else f"{word}，沒有寫入", stop=e)


def check_target(paths: store.Paths, index: store.Index, ulid: str, drive: store.Drive, *,
                 require_own_publish: bool = False) -> Target | Refusal:
    """Steps 2-4 of the flow: the pending record, the local preconditions, the snapshot, Drive."""
    # 2. a continue is running here, or an interrupted one nobody finishes (M-5)
    if store.continuing(paths, ulid):
        return _locked()
    if (paths.pending / f"{ulid}.json").exists():
        return _refused("pending", f"agora:{ulid} 有一筆中斷的接續紀錄還沒補存；先跑一次會補存的指令"
                        "（例如 agora push session）再重試", EXIT_LEASE_UNVERIFIED)
    # 3. local preconditions, before anything is synced (J-2)
    header = index.header(ulid)
    if header is None:
        return _refused("not-local", f"本機沒有 agora:{ulid}（本指令不同步）")
    if ulid in store.queued_for_trash(paths):
        return _refused("deleted", f"agora:{ulid} 已在本機刪除、等著移到垃圾桶")
    if store.raw_kind(h.agora_of(header).get("raw")) != "chunks":
        return _refused("old-format", f"agora:{ulid} 是這個版本讀不了 raw 的舊格式，不寫回")
    snapshot = publish.base_snapshot(paths, ulid)
    base_md5, outbox_md5 = snapshot
    # 4. Drive: one directed look, one lease download
    held = lease.Leases(drive).held(ulid)
    if held["stop"] is not None:
        return from_stop(held["stop"], "查 Drive")
    folder, mine = held["folder"], held["lease"]
    if folder == "failed":
        return _unverified("查不到 Drive 上的 session，沒有寫入", offline_rc=_offline(held["error"]))
    if folder == "gone" or (folder == "orphans" and mine == "none"):
        return Refusal(EXIT_REMOTE_MISS, "remote-miss", None, f"Drive 上沒有 agora:{ulid}")
    if folder == "empty":
        return _unverified("Drive 上的資料夾是空的，不當作沒有（空資料夾不是證據）")
    if mine == "unreadable":
        err = held["error"]
        return _unverified("租約讀不懂或沒有身分，沒有寫入",
                           offline_rc=None if err is None else _offline(err))
    if folder == "orphans":
        return _unverified("Drive 上有租約卻沒有 session.md，沒有寫入")
    if mine == "none":
        return Refusal(EXIT_LEASE_CONFLICT, "lease", "lost", "Drive 上沒有租約（不受管），不寫回")
    if mine == "other":
        return Refusal(EXIT_LEASE_CONFLICT, "lease", "occupied", "租約在別的 owner 或別台手上，不寫回")
    if mine == "mine-expired":
        return Refusal(EXIT_LEASE_CONFLICT, "lease", "lost", "自己的租約已過期，不寫回")
    remote = held["remote_md5"]
    if remote is None:
        return _unverified("Drive 的列表沒有 session.md 的 md5，沒有寫入")
    # The base, in this order (N-1): an entry that already is on Drive, then an unknown base, then B.
    # "On Drive" is the entry's own md5 or the md5 an uploader put on Drive for it (#946), since
    # an uploader that has sent the entry and not yet confirmed it leaves the entry in place.
    found = store.outbox_folders(paths).get(ulid)
    sent_md5 = None if found is None else store.update_sent(found)
    if remote in (outbox_md5, sent_md5):
        base = remote
    elif base_md5 is None:
        return _unverified("不知道這份本機版本是依據 Drive 的哪一版，沒有寫入")
    elif remote == base_md5:
        base = base_md5
    else:
        return Refusal(EXIT_LEASE_CONFLICT, "lease", "stale-base",
                       "Drive 上的版本不是本機這一版所依據的（他機已前進），不覆寫")
    if require_own_publish:
        record = store.read_own_publish(paths, ulid)
        if remote not in (outbox_md5, sent_md5, record):
            if record is None:
                return _refused("no-publish-record", "沒有本機發佈紀錄，不寫回", EXIT_LEASE_UNVERIFIED)
            return Refusal(EXIT_LEASE_CONFLICT, "lease", "stale-base", "Drive 版本不是本機發佈的版本，不寫回")
    return Target(ulid, header, snapshot, base, remote)


def is_noop(old_header: dict, exported: Exported, updates: dict, add_tags: list[str]) -> bool:
    """Step 6: the same raw, the source already E, and nothing the user asked to change."""
    agora = h.agora_of(old_header)
    if (agora.get("raw") or {}).get("md5") != exported.raw_digest():
        return False
    if (agora.get("source") or {}).get("session_id") != exported.session_id or updates:
        return False
    tagged = dict(old_header)
    h.add_tags_to_header(tagged, add_tags)
    return tagged == old_header


def check_lineage(paths: store.Paths, index: store.Index, target: Target, agent: Agent,
                  exported: Exported, drive: store.Drive) -> Refusal | None:
    """Step 5: is E an agent session that may be written into S, and is it not less than S?"""
    ulid = target.ulid
    if any(u != ulid for u in index.by_source(agent.name, exported.session_id)):
        return _refused("source-elsewhere", f"{agent.name}:{exported.session_id} 已經是別的 session 的來源")
    agora = h.agora_of(target.header)
    if f"{agent.name}:{exported.session_id}" in (agora.get("previous_sources") or []):
        return Refusal(EXIT_LEASE_CONFLICT, "lease", "stale-base",
                       f"{agent.name}:{exported.session_id} 已是 agora:{ulid} 的舊來源，不寫回")
    if (agora.get("raw") or {}).get("md5") == exported.raw_digest():
        return None                     # the same bytes: not less, and the old raw need not be read (L-3)
    new_content = content_turn_count(turns_of(agent, exported))
    try:
        old_content = content_turn_count(agent.turns(store.read_raw_readonly(paths, drive, ulid, target.header)))
    except store.RemoteStop as e:
        return from_stop(e, "讀舊 raw")
    except AgentError as e:
        return _refused("old-format", f"agora:{ulid} 的舊 raw 解析失敗：{e}")
    except store.StoreError as e:
        if getattr(e, "segments_gone", False):      # Drive answered and lacks them: not offline
            return _unverified(f"agora:{ulid} 的舊 raw 段已不在 Drive 上（被清掉了），沒做「變少不覆蓋」比對，"
                               "沒有寫入")
        failed_rc = _offline(e)
        return _unverified(f"agora:{ulid} 的舊 raw 讀不到，沒做「變少不覆蓋」比對，沒有寫入",
                           offline_rc=None if failed_rc == -1 else failed_rc)
    if new_content < old_content:
        return _refused("less-content", f"{agent.name}:{exported.session_id} 的內容比 agora:{ulid} 少"
                        f"（原本 {old_content} 則有內容的對話，新的 {new_content} 則），不覆蓋")
    return None


def recheck(paths: store.Paths, target: Target) -> Target | Refusal:
    """Step 7, inside S's write lock and without any network: did the local snapshot hold?

    The same snapshot passes. An entry that was there and is gone with the mirror now being it
    (`B2 == O_md5`) is "just sent": the uploader has confirmed Drive has it, and the write is
    over that version. Anything else is a refusal to retry (8), not a 7: local state moving
    does not mean Drive went ahead.
    """
    if store.continuing(paths, target.ulid):
        return _locked()
    now = publish.base_snapshot(paths, target.ulid)
    if now == target.snapshot:
        return target
    outbox_md5 = target.snapshot[1]
    if outbox_md5 is not None and now[1] is None and now[0] == outbox_md5:
        return dataclasses.replace(target, base=outbox_md5)
    return _unverified(f"agora:{target.ulid} 在檢查之後被別的寫入改過，沒有寫入（重試會重新檢查）")


def version_accepted(header: object, accepted_raw_md5: set[str | None]) -> bool:
    """Whether a valid raw digest in a header is one of this write's known versions."""
    if not isinstance(header, dict):
        return False
    agora = header.get("agora")
    if not isinstance(agora, dict):
        return False
    raw = agora.get("raw")
    if store.raw_kind(raw) != "chunks":
        return False
    digest = raw.get("md5")
    if not isinstance(digest, str) or len(digest) != 32:
        return False
    if any(c not in "0123456789abcdef" for c in digest):
        return False
    return digest in accepted_raw_md5


def continue_verdict(valid: bool, digest: str | None, checked: str | None,
                      candidate: bool, retries: int) -> Literal["ok", "recollect", "conflict"]:
    """Decide how to handle the current target version under the write lock."""
    if not (valid or candidate):
        return "conflict"
    if digest == checked or (valid and checked is None):
        return "ok"
    return "recollect" if retries < 2 and digest is not None else "conflict"
