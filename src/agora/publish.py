"""#695 publish side: which updates are managed, what they are checked against, what is refused.

A **managed** session has a `lease.json` on Drive or a `lease-seen` mark here (C-7), and is
checked for both lease ownership and base version. Under revised J-695-24 (#880), an **unmanaged**
`.update` entry in the outbox is also checked against its `base_md5` when both the entry's base
and the remote `session.md` md5 are usable (valid 32-char lowercase hex); an ordinary new publish,
an update with unknown base or unusable remote md5, and a mirror push of an edited mirror (which
#800 guards via the index) keep their own paths. `store.py` only calls in from here.
"""

from __future__ import annotations

from pathlib import Path
from collections.abc import Iterable

from agora import lease, store

#: Valid `override` modes for `refuse_mirror` / `push_mirror` (#800).
OVERWRITE = "overwrite"
REVIVE = "revive"

_UNKNOWN_MSG = (
    "雲端上沒有可用的 session.md md5（缺檔、缺 hash、列表不完整或查詢不到），"
    "為免蓋掉雲端上其實存在的版本，這次不傳。暫時性的列表問題請稍後重試。"
    "若你已自行確認雲端的版本可以被覆蓋、或願意承擔蓋掉雲端版本的風險，"
    "可加 --not-exist-upload：對這個指令它會「略過本檢查、直接以本機版本覆蓋」"
    "（這是 #800 新增的覆寫用法）。"
)


class _Refusal(lease.LeaseError):
    """LeaseError carrying a human message for `cache.push` without changing `lease.py`."""

    def __init__(self, code: str, message: str):
        self.code = code
        store.StoreError.__init__(self, message)

#: The C-8 code of each ID refused in this process; `cli` maps it to exit 7/8 (foreground and inline).
REFUSED: dict[str, str] = {}

OFFLINE: dict[str, int] = {}

def note_offline(ulids: Iterable[str], err: object) -> None:
    if isinstance(err, store.StoreError) and store.classify(err) == "offline":
        for ulid in ulids:
            OFFLINE[ulid] = err.returncode if err.returncode is not None else -1


#: #728 C-5: IDs whose uploader runs under another lease owner (not a refusal: no lease code, no
#: `REFUSED` entry). ID -> the uploader's owner as read once when that ID was recorded ("?" if unreadable;
#: for the human line only). Insertion-ordered, de-duplicated; `main()` clears it and
#: `cli._owner_mismatch_exit` reads it.
OWNER_MISMATCH: dict[str, str] = {}

#: #826 C-H2: the same IDs -> the uploader's host, when the lock line had one (`/2`); only for the
#: human line, so that an owner-equal, host-different mismatch can say which host.
OWNER_MISMATCH_HOST: dict[str, str] = {}

#: What a refused update says, by C-8's code (`{}` is the bare ULID). The marker is first (C-8),
#: and the ID is written `agora:<ULID>` as the foreground stderr writes it, so upload.log and the
#: foreground read the same way.
REFUSAL_WORDS = {
    "occupied": "agora-lease-conflict agora:{} occupied：另一台持有租約，這筆留在 outbox",
    "lost": "agora-lease-conflict agora:{} lost：自己的租約已過期，這筆留在 outbox",
    "stale-base": "agora-lease-conflict agora:{} stale-base：Drive 上的版本不是這筆寫回所依據的版本，這筆留在 outbox",
    "unverified": "agora-lease-unverified agora:{}：無法確認租約或基底，這筆留在 outbox",
}


def stage_base(paths: store.Paths, ulid: str) -> str | None:
    """The base md5 a new update entry is written over (#695 C-6).

    An unpublished entry - whatever `outbox_folders` reports as newest - already carries the
    base of the version it holds, so this stage inherits it. Otherwise the base is the md5 of
    the mirror's session.md as it is now, before this stage changes the mirror. None is unknown.
    """
    found = store.outbox_folders(paths).get(ulid)
    if found is not None:
        text = store._update_text(found)
        return None if text is None else store._parse_update(text)[1]
    try:
        return store.md5_file(paths.mirror / ulid / "session.md")
    except OSError:
        return None


def base_snapshot(paths: store.Paths, ulid: str) -> tuple[str | None, str | None]:
    """(base, outbox md5) as a new update of `ulid` would see them now (#826), reading only local files.

    `base` is `stage_base`'s answer; the second is the md5 of the unpublished entry's session.md
    (None: there is none, or it cannot be read). The entry is found with `outbox_folders`, so one
    an uploader has set aside as `.done-<ULID>` while it copies still counts (#826 L-2).
    """
    found = store.outbox_folders(paths).get(ulid)
    return stage_base(paths, ulid), None if found is None else store._outbox_session_md5(found)


def refuse(drive: store.Drive, paths: store.Paths, items: list[tuple[str, dict | None]],
           unpaired: set[str] = frozenset(), *,
           snapshot: dict[str, tuple[str | None, str | None, str | None]] | None = None,
           remotes: dict[str, str | None] | None = None) -> dict[str, str]:
    """{ULID: code} of the updates that may not go up now (C-6, #880). `items` are (ULID, listing).

    A managed session is refused when its lease is not ours to publish under (7/8, from
    `lease.gate`), or when the version Drive has is not the one it was written over (7
    `stale-base`, or 8 when either base is unknown). An unmanaged `.update` entry is refused
    with `unverified` (8) when `unpaired`, and checked via `version_verdict` when its `base_md5`
    is known and the remote `session.md` md5 is a valid 32-char lowercase hex (7 `stale-base`
    otherwise); unknown base or unusable remote md5 still passes (#880). On either side, when
    the remote `session.md` already is our own version (a crashed round's copy) it passes.

    #946: when the remote md5 is the entry's `sent_md5` (an upload put that version on Drive and
    has not confirmed it yet), it passes too, on both branches.

    When `snapshot` is given (`{ulid: (entry_md5, base_md5, sent_md5)}`), judgement uses it instead of
    re-reading disk (§2.6). When `remotes` is given, `remotes[ulid]` receives the `remote` md5
    returned by `lease.gate` for each item (the value actually judged against).
    """
    refused: dict[str, str] = {}
    if not items:
        return refused
    try:
        decided = lease.gate(drive, paths, items)
    except (OSError, ValueError):
        return {ulid: "unverified" for ulid, _ in items}
    for ulid, (managed, remote, refusal) in decided.items():
        if refusal is not None:
            note_offline([ulid], refusal.__cause__)
        code = None if refusal is None else refusal.code
        if remotes is not None:
            remotes[ulid] = remote
        if code is None and managed and ulid in unpaired:
            # C-6 (J-31): the entry changed while its documents were read; the base cannot be
            # trusted, so a managed update is not guessed at: unverified (8), outbox kept.
            code = "unverified"
        elif code is None and managed:
            if snapshot is not None and ulid in snapshot:
                entry_md5, recorded, sent = snapshot[ulid]
            else:
                entry_md5 = store._outbox_session_md5(paths.outbox / ulid)
                recorded = None
                sent = store.update_sent(paths.outbox / ulid)
            if remote is not None and remote in (entry_md5, sent):
                continue
            if snapshot is None or ulid not in snapshot:
                recorded = store.update_base(paths.outbox / ulid)
            try:
                lease.base_check(recorded, remote)
            except lease.LeaseError as e:
                code = e.code
        elif code is None and not managed:
            if not store._is_update(paths.outbox / ulid):
                continue
            if ulid in unpaired:
                code = "unverified"
            else:
                if snapshot is not None and ulid in snapshot:
                    entry_md5, recorded, sent = snapshot[ulid]
                else:
                    folder = paths.outbox / ulid
                    entry_md5 = store._outbox_session_md5(folder)
                    recorded = store.update_base(folder)
                    sent = store.update_sent(folder)
                if recorded is None:
                    continue
                if not (isinstance(remote, str) and store._HEX32.fullmatch(remote)):
                    continue
                if remote == sent:
                    continue
                code = version_verdict(entry_md5, remote, recorded)
        if code is not None:
            refused[ulid] = REFUSED[ulid] = code
    return refused


def version_verdict(local_md5: str | None, remote_md5: str, recorded: str | None) -> str | None:
    """Return None to allow overwriting `remote_md5`, or "stale-base" to refuse (#880).

    Shared by mirror push (#800) and outbox updates (#880). Callers must ensure `remote_md5` is
    a valid 32-char lowercase hex md5, and handle unknown/corrupt base rules themselves.
    """
    if local_md5 == remote_md5 or recorded == remote_md5:
        return None
    return "stale-base"


def refuse_mirror(drive: store.Drive, paths: store.Paths, ulid: str, mirror_md5: str,
                  listed: dict | None = None, *,
                  base: tuple | None = None,
                  snapshot: bytes | None = None,
                  override: str | None = None) -> None:
    """C-6 for a mirror push, plus #800 stale-base / UNKNOWN guard for unmanaged sessions."""
    if override not in (None, OVERWRITE, REVIVE):
        raise ValueError(f"unknown override: {override!r}")
    try:
        managed, remote, refusal = lease.gate(drive, paths, [(ulid, listed)])[ulid]
    except (OSError, ValueError):
        REFUSED[ulid] = "unverified"
        raise lease.LeaseError("unverified") from None
    if refusal is not None:
        REFUSED[ulid] = refusal.code
        raise refusal
    if managed and remote is not None and mirror_md5 != remote:
        REFUSED[ulid] = "unverified"
        raise lease.LeaseError("unverified")
    if managed or listed is None or override == OVERWRITE:
        return

    has_key = "session.md" in listed
    remote_md5 = listed.get("session.md")
    valid_hex = isinstance(remote_md5, str) and bool(store._HEX32.fullmatch(remote_md5))
    if override == REVIVE:
        if not has_key:
            return
        if not valid_hex:
            REFUSED[ulid] = "unverified"
            raise _Refusal("unverified", _UNKNOWN_MSG)
    elif not valid_hex:
        REFUSED[ulid] = "unverified"
        raise _Refusal("unverified", _UNKNOWN_MSG)

    recorded = base[1] if (base is not None and base[0] == "row") else None
    if version_verdict(mirror_md5, remote_md5, recorded) is None:
        return
    if base is not None and base[0] == "error":
        REFUSED[ulid] = "unverified"
        raise _Refusal("unverified", f"本機索引讀取失敗：{base[1]}") from (
            base[1] if isinstance(base[1], BaseException) else None
        )

    ok, info = (
        store._backup_rejected(paths, ulid, mirror_md5, snapshot)
        if snapshot is not None
        else (False, "沒有快照")
    )
    mirror_path = paths.mirror / ulid / "session.md"
    if ok:
        msg = (
            f"雲端版本與這台上次記錄的不同，不覆寫；已另存一份到 {info}；"
            f"pull／同步會用雲端版本覆蓋 {mirror_path}，請先確認備份再 agora pull session agora:{ulid}"
        )
    else:
        msg = (
            f"雲端版本與這台上次記錄的不同，不覆寫；沒有備份成功（原因：{info}）；"
            f"pull／同步會覆蓋 {mirror_path}，請在 pull 之前先自己複製它"
        )
    REFUSED[ulid] = "stale-base"
    raise _Refusal("stale-base", msg)


def _seen_here(paths: store.Paths, ulid: str) -> bool:
    """The C-7 mark is there, or cannot be read (then it is assumed there: unknown, not free)."""
    try:
        return lease.seen_path(paths, ulid).exists()
    except OSError:
        return True


def unverified_if_seen(paths: store.Paths, ulids: list[str]) -> None:
    """C-7: no listing and a lease seen here before: the update is unverified (8), not just
    waiting. Without a mark the existing wait is the answer and nothing new is said."""
    for u in ulids:
        if _seen_here(paths, u):
            REFUSED[u] = "unverified"


def mark_sending(folder: Path, read_base: str | None, sent_md5: str, remote: str | None) -> str | None:
    """#946 C-946-1: the entry says what the uploader is about to put on Drive, before it does.

    Called by the uploader under the session's write lock, after its checks and before
    `session.md` is copied. `sent_md5` is the md5 of the bytes being sent. `base_md5` becomes
    `remote`, the md5 this round judged Drive against (kept when that is not a valid md5), so
    that once the copy lands, Drive's version is the base of this entry. It is written only
    while the entry still carries `read_base` as its base: an entry staged over another base
    is left alone.

    Returns the base the entry carries after the call (None when it is not an update).
    """
    text = store._update_text(folder)
    if text is None:
        return None
    kind, base = store._parse_update(text)
    if read_base is None or base != read_base:
        return base
    new_base = remote if isinstance(remote, str) and store._HEX32.fullmatch(remote) else base
    store.write_atomic(folder / store.UPDATE_MARK, store.marker_text(kind, new_base, sent_md5))
    return new_base


def rebase_waiting(folder, sent_base: str | None, sent_md5: str) -> None:
    """C-6: a newer managed update staged over the version we sent is built on that version.

    It inherited the sent version's base, and the sent version is what Drive now has, so its
    base becomes `sent_md5`. Only when it inherited exactly the sent entry's base; anything
    else is left alone and refused as stale rather than rebased on a guess.
    """
    if not store._is_update(folder) or sent_base is None or store.update_base(folder) != sent_base:
        return
    store.mark_update(folder, store.update_kind(folder), sent_md5)
