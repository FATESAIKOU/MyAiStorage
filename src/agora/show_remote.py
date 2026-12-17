"""`agora show session <id> --remote` (#744 PR-B C-8..C-10), moved out of `cli` in C1b (C-25 (c)).

Behaviour is the one `cli.cmd_show_remote` had: exactly two rclone calls, nothing written here.
`local_outbox_state` is shared with `cli`'s `--local-only` status line. This module does not
import `cli`; `cli.cmd_show_remote` is a one-line call to it.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

from agora import backoff
from agora import deadline as dl
from agora import header as h
from agora import remote_exit, store
from agora.errors import InputError
from agora.exit_codes import (EXIT_ERROR, EXIT_INPUT, EXIT_REMOTE_MISS, EXIT_REMOTE_OFFLINE)


def cmd_show_remote(args) -> int:
    """`agora show session <id> --remote` (#744 C-8..C-10): the remote's own session.md, nothing else.

    Exactly two rclone calls - the folder's file list and one download - against the configured
    root; no sync, no uploader, no recovery, no index or mirror write. A remote that cannot give a
    sound answer is a coded exit, never a quiet fallback to the local copy."""
    conflicts = [flag for flag, on in (("--local-only", args.local_only), ("--raw", args.raw),
                                       ("--fingerprint", args.fingerprint), ("--json", args.json),
                                       ("--strict", args.strict), ("--no-sync", args.no_sync)) if on]
    if args.action != "show" or args.type != "session":
        print("[agora] --remote 只和 show session 一起用", file=sys.stderr)
        return EXIT_INPUT
    if conflicts:
        print(f"[agora] --remote 不能和 {'、'.join(conflicts)} 同用", file=sys.stderr)
        return EXIT_INPUT
    if len(args.ids) != 1:
        print("[agora] show session --remote 要給恰好一個 session id", file=sys.stderr)
        return EXIT_INPUT
    raw_id = args.ids[0]
    ulid = raw_id[len("agora:"):] if raw_id.startswith("agora:") else raw_id
    if not store._ULID_NAME.fullmatch(ulid):
        print("[agora] session id 格式不對（要 26 字元的 ULID，可加 agora: 前綴）", file=sys.stderr)
        return EXIT_INPUT
    agora_id = f"agora:{ulid}"
    try:
        d = dl.remote_from_env()
        backoff.validate_env()                 # C-38: before the first call, like the deadline setting
    except (InputError, ValueError) as e:
        print(f"[agora] {e}", file=sys.stderr)
        return EXIT_INPUT

    def failed(code: int, marker: str, why: str) -> int:
        print(marker, file=sys.stderr)
        print(f"[agora] {why}", file=sys.stderr)
        return code

    def classified(e: store.StoreError) -> int:
        kind = store.classify(e)
        if kind == "deadline":
            code = remote_exit.emit(e, "show-remote", agora_id)
            print(f"[agora] 遠端取得超過期限：{e}", file=sys.stderr)
            return code
        if kind == "rate-limited":          # C-33 (R): 12, and not the local copy: this mode never falls back
            code = remote_exit.emit(e, "show-remote", agora_id)
            print(f"[agora] {e}", file=sys.stderr)
            return code
        if kind == "offline":
            return failed(EXIT_REMOTE_OFFLINE,
                          f"agora-remote-offline {agora_id} rc={e.returncode if e.returncode is not None else -1}",
                          f"連不上 Drive：{e}")
        if kind == "not-found":
            return failed(EXIT_REMOTE_MISS, f"agora-remote-miss {agora_id}", "Drive 上沒有這個 session")
        print(f"[agora] {e}", file=sys.stderr)
        return EXIT_ERROR

    try:
        with store.backoff_for(store.Paths.from_env()).read_intent():      # C-36: the uploader gives way while this reads
            return _show_remote(args, agora_id, ulid, d, failed, classified)
    except Exception as e:      # this mode maps its own errors: nothing falls through to `_main`'s catch-all
        if os.environ.get("AGORA_DEBUG"):
            raise
        print(f"[agora] 非預期的錯誤：{type(e).__name__}: {e}（AGORA_DEBUG=1 看細節）", file=sys.stderr)
        return EXIT_ERROR


def _show_remote(args, agora_id: str, ulid: str, d: dl.Deadline, failed, classified) -> int:
    paths = store.Paths.from_env()
    drive = store.Drive(paths, deadline=d)
    if drive.known_root() is None:
        return failed(EXIT_ERROR, f"agora-remote-error {agora_id} reason=no-root",
                      "這台機器還沒有 Drive 根目錄的設定（沒同步過）；--remote 不建立也不探索根目錄")

    def unusable(reason: str, why: str) -> int:
        return failed(EXIT_ERROR, f"agora-remote-error {agora_id} reason={reason}", why)

    try:
        files = drive.list_one(ulid)
        if "session.md" not in files:
            return unusable("unfinished", "遠端的資料夾裡沒有 session.md（還沒寫完或已不完整）")
        with tempfile.TemporaryDirectory(prefix="agora-remote-") as tmp:    # mkdtemp: 0700, ours alone
            local = Path(tmp) / "session.md"
            drive.download(ulid, "session.md", local)
            data = local.read_bytes()
    except store.StoreError as e:
        return classified(e)
    except OSError as e:
        print(f"[agora] 暫存檔錯誤：{e}", file=sys.stderr)
        return EXIT_ERROR
    remote_md5 = hashlib.md5(data).hexdigest()
    if remote_md5 != files["session.md"]:
        return unusable("md5-mismatch", "下載的 session.md 與遠端列表的 md5 不符")
    try:
        hdr, body = h.split_document(data.decode("utf-8"))
        if hdr.get("id") != agora_id:
            raise h.HeaderError("id mismatch")
        h.validate(hdr, strict_refs=False)
    except Exception:         # UnicodeDecodeError, HeaderError, a YAML error: all "unreadable"
        return unusable("unreadable", "遠端的 session.md 讀不懂或 id 不符")
    if store.raw_state(h.agora_of(hdr).get("raw"), files) is False:     # the very test `sync` uses (unfinished)
        return unusable("unfinished", "遠端的 raw 不在或 md5 不符（還沒寫完）")
    text = h.dump_document(hdr, body)
    print(f"agora-remote-status {agora_id} remote_md5={remote_md5} in_outbox={local_outbox_state(paths, ulid)}",
          file=sys.stderr)
    sys.stdout.write(text)
    return 0


def local_outbox_state(paths: store.Paths, ulid: str) -> str:
    """#744 C-7: yes|no|unknown for this ULID in the outbox. No rename, no lock."""
    try:
        # Read-only by construction (`outbox_folders` never renames or repairs): glob/iterdir/exists only.
        if ulid in store.outbox_folders(paths):
            return "yes"
        # Conservative (C-7): any recognisable entry/staging/restore/send shape of this ULID counts.
        if not paths.outbox.exists():
            return "no"
        names = {ulid, f".tmp-{ulid}", f".old-{ulid}", f".done-{ulid}"}
        return "yes" if any(p.name in names for p in paths.outbox.iterdir()) else "no"
    except OSError:
        return "unknown"
