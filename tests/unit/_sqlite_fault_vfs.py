import _guard

"""Test-only pass-through SQLite VFS that can fail a selected xSync call."""
import ctypes as c
import ctypes.util

lib = c.CDLL(ctypes.util.find_library('sqlite3'))
lib.sqlite3_vfs_find.argtypes = [c.c_char_p]
lib.sqlite3_vfs_find.restype = c.c_void_p
lib.sqlite3_vfs_register.argtypes = [c.c_void_p, c.c_int]
lib.sqlite3_vfs_register.restype = c.c_int

class Vfs(c.Structure):
    _fields_ = [('iVersion', c.c_int), ('szOsFile', c.c_int), ('mxPathname', c.c_int)] + [
        (name, c.c_void_p) for name in ('pNext', 'zName', 'pAppData', 'xOpen', 'xDelete', 'xAccess',
        'xFullPathname', 'xDlOpen', 'xDlError', 'xDlSym', 'xDlClose', 'xRandomness', 'xSleep',
        'xCurrentTime', 'xGetLastError', 'xCurrentTimeInt64', 'xSetSystemCall', 'xGetSystemCall',
        'xNextSystemCall')]

class IoMethods(c.Structure):
    _fields_ = [('iVersion', c.c_int)] + [(name, c.c_void_p) for name in (
        'xClose', 'xRead', 'xWrite', 'xTruncate', 'xSync', 'xFileSize', 'xLock', 'xUnlock',
        'xCheckReservedLock', 'xFileControl', 'xSectorSize', 'xDeviceCharacteristics',
        'xShmMap', 'xShmLock', 'xShmBarrier', 'xShmUnmap', 'xFetch', 'xUnfetch')]

class File(c.Structure):
    _fields_ = [('pMethods', c.POINTER(IoMethods))]

_OPEN = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p, c.c_void_p, c.c_int, c.POINTER(c.c_int))
_SYNC = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_int)
_WRITE = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_void_p, c.c_int, c.c_longlong)

class SyncFaultVfs:
    def __init__(self):
        self.original_ptr = lib.sqlite3_vfs_find(None)
        original = c.cast(self.original_ptr, c.POINTER(Vfs)).contents
        self.vfs = Vfs.from_buffer_copy(original)
        self.name = b'pmo_test_sync_fault'
        self.vfs.zName = c.cast(c.c_char_p(self.name), c.c_void_p).value
        self._original_open = _OPEN(original.xOpen)
        self._open = _OPEN(self._open_file)
        self._sync = _SYNC(self._sync_file)
        self._write = _WRITE(self._write_file)
        self.vfs.xOpen = c.cast(self._open, c.c_void_p).value
        self.methods = {}
        self.original_sync = {}
        self.original_write = {}
        self.fail_write_at = 0
        self.write_count = 0
        self.count_writes = False
        self.fail_at = 0
        self.sync_count = 0
        assert lib.sqlite3_vfs_register(c.byref(self.vfs), 0) == 0

    def _open_file(self, _vfs, name, file_ptr, flags, out_flags):
        result = self._original_open(self.original_ptr, name, file_ptr, flags, out_flags)
        if result == 0:
            file = c.cast(file_ptr, c.POINTER(File)).contents
            original = file.pMethods.contents
            original_ptr = c.addressof(original)
            if original_ptr not in self.methods:
                copied = IoMethods.from_buffer_copy(original)
                self.original_sync[original_ptr] = _SYNC(original.xSync)
                self.original_write[original_ptr] = _WRITE(original.xWrite)
                copied.xSync = c.cast(self._sync, c.c_void_p).value
                copied.xWrite = c.cast(self._write, c.c_void_p).value
                self.methods[original_ptr] = copied
            self.original_sync[file_ptr] = self.original_sync[original_ptr]
            self.original_write[file_ptr] = self.original_write[original_ptr]
            file.pMethods = c.pointer(self.methods[original_ptr])
        return result

    def _sync_file(self, file_ptr, flags):
        if self.fail_at:
            self.sync_count += 1
            if self.sync_count == self.fail_at:
                return 10 | (4 << 8)  # SQLITE_IOERR_FSYNC
        return self.original_sync[file_ptr](file_ptr, flags)

    def _write_file(self, file_ptr, buffer, amount, offset):
        if self.count_writes:
            self.write_count += 1
            if self.write_count == self.fail_write_at:
                return 10 | (3 << 8)  # SQLITE_IOERR_WRITE
        return self.original_write[file_ptr](file_ptr, buffer, amount, offset)
