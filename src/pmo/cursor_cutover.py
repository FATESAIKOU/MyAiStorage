"""Explicit, serialized cursor cutover and rollback for the PMO reader."""
from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
from pathlib import Path

from .errors import PMOError, SchemaError, UsageError
from .receive_queue import ReceiveQueue, validate_cursor
from .receive_round import guarded_round


def add_parsers(sub):
    sub.add_parser('cursor-cutover', help='停用舊讀者後切換游標')
    sub.add_parser('cursor-rollback', help='清空佇列後回退游標至舊讀者')


def _paths(ctx):
    configured = os.environ.get('ANGAREION_STATE_DIR')
    root = Path(configured).expanduser() if configured else Path.home() / '.local/state/angareion'
    identity = ctx.config.pmo_identity
    return root, root / f'cursor-{identity}.json', root / '.pmo-cursor-retired' / f'cursor-{identity}.json'


def _sync(directory: Path):
    fd = os.open(directory, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _state_root(path: Path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise SchemaError('Angareion state 目錄不安全')


def _private_dir(path: Path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise SchemaError('游標備份目錄不安全')


def _read_file(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
            raise SchemaError('游標檔案不安全')
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            return stream.read()
    finally:
        os.close(fd)


def _queue(ctx):
    return ReceiveQueue(ctx.state_dir / 'receive-queue.sqlite', ctx.config.pmo_identity)


def cutover(ctx):
    """Caller must stop other identity readers; no ready is created here."""
    def run():
        root, original, retired = _paths(ctx)
        _state_root(root)
        queue = _queue(ctx)
        try:
            if queue.db.execute("SELECT value FROM metadata WHERE key='cursor_mode'").fetchone() == ('legacy',):
                raise UsageError('已回退；須先按部署程序重新初始化，不能直接重啟切換')
            if not queue.db.execute("SELECT 1 FROM metadata WHERE key='cursor_present'").fetchone():
                queue.initialize_from_file(original, ctx.state_dir / f'cursor-{ctx.config.pmo_identity}.backup')
            snapshot = queue.cursor()
            validate_cursor(snapshot)
            _private_dir(retired.parent)
            if original.is_symlink() or retired.is_symlink():
                raise SchemaError('游標路徑不可為 symlink')
            if original.exists():
                if retired.exists():
                    raise UsageError('舊游標備份已存在，需人工檢查')
                if snapshot is None or _read_file(original) != snapshot:
                    raise UsageError('原始游標與已提交快照不一致')
                os.rename(original, retired)
            elif retired.exists():
                if snapshot is None or _read_file(retired) != snapshot:
                    raise UsageError('備份與已提交快照不一致')
            elif snapshot is not None:
                raise UsageError('既有游標與切換備份均不存在')
            _sync(retired.parent)
            _sync(root)
            if original.exists() or original.is_symlink():
                raise UsageError('原始游標仍存在')
            with queue.db:
                queue.db.execute("INSERT OR REPLACE INTO metadata VALUES ('cursor_mode','active')")
        finally:
            queue.close()
    return guarded_round(ctx, run)


def _remove_ready_after_unread_check(ctx, stop):
    from . import spool_reader
    root = spool_reader.spool_root()
    if root is None:
        raise UsageError('spool 路徑不可用，無法確認未讀或移除 ready')
    base = Path(root) / ctx.config.pmo_identity
    if not base.exists() and not base.is_symlink():
        stop()
        return
    reader = spool_reader.Reader(str(root), ctx.config.pmo_identity)
    with reader.open_lock(blocking=True, timeout=1.0):
        state = reader.load_state()
        messages, bad = reader.scan(state)
        if bad or any(message['id'] not in state for message in messages):
            raise UsageError('本機 spool 仍有未讀或壞信，不能回退')
        stop()
        fd = spool_reader._open_base(str(root), ctx.config.pmo_identity, create=False)
        try:
            try:
                os.unlink(spool_reader.READY, dir_fd=fd)
            except FileNotFoundError:
                pass
            os.fsync(fd)
        finally:
            os.close(fd)


def rollback(ctx):
    """Stop new readers, remove ready, restore committed cursor, then allow legacy."""
    def run():
        root, original, _ = _paths(ctx)
        _state_root(root)
        queue = _queue(ctx)
        try:
            pending = queue.db.execute("""SELECT 1 FROM messages m WHERE m.conflict != 0 OR m.marker != 'marked'
                OR NOT EXISTS (SELECT 1 FROM stages s WHERE s.id=m.id AND s.stage='done' AND s.status='done') LIMIT 1""").fetchone()
            unknown = queue.db.execute("SELECT 1 FROM stages WHERE status IN ('unknown','sending') LIMIT 1").fetchone()
            if pending or unknown:
                raise UsageError('佇列或 unknown 尚未處理完，不能回退')
            snapshot = queue.cursor()
            validate_cursor(snapshot)
            mode = queue.db.execute("SELECT value FROM metadata WHERE key='cursor_mode'").fetchone()
            if original.is_symlink():
                raise UsageError('原始游標路徑不可為 symlink')
            if original.exists() and (mode != ('legacy',) or snapshot is None or _read_file(original) != snapshot):
                raise UsageError('原始游標路徑已存在，不能覆寫')
            # Hold the spool lock from the unread check through the stop flag
            # and ready removal; no local arrival can race the decision.
            def stop():
                with queue.db:
                    queue.db.execute("INSERT OR REPLACE INTO metadata VALUES ('cursor_mode','legacy')")
            _remove_ready_after_unread_check(ctx, stop)
            if snapshot is not None and not original.exists():
                fd, name = tempfile.mkstemp(prefix='.pmo-restore-', dir=root)
                try:
                    with os.fdopen(fd, 'wb') as stream:
                        os.fchmod(stream.fileno(), 0o600)
                        stream.write(snapshot)
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.replace(name, original)
                finally:
                    if os.path.exists(name):
                        os.unlink(name)
            _sync(root)
        finally:
            queue.close()
    return guarded_round(ctx, run)


def dispatch(ctx, args):
    from ._lock import LockTimeout
    from .spool_reader import SpoolError
    try:
        if args.inbox_cmd == 'cursor-cutover':
            cutover(ctx)
        else:
            rollback(ctx)
    except (OSError, sqlite3.Error, LockTimeout, SpoolError) as error:
        raise SchemaError(f'游標操作未完成：{type(error).__name__}') from error
    except ValueError as error:
        if isinstance(error, PMOError):
            raise
        raise SchemaError('游標資料損壞') from error
    ctx.emit(f'[inbox] {args.inbox_cmd} 已完成')
    return 0
