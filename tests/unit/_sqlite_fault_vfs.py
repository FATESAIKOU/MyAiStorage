import _guard

"""Test-only pass-through SQLite VFS that can fail a selected xSync call.

The VFS must be registered into the SQLite that the ``sqlite3`` module really uses. That is the
system libsqlite3 for distro Pythons, but uv-managed CPython links SQLite statically into the
interpreter (``_sqlite3`` is a builtin), so a registration through ``find_library('sqlite3')``
lands in a different copy. We try each candidate library and keep the first one the ``sqlite3``
module can actually see (checked by opening a URI with ``vfs=<name>``).
"""
import ctypes as c
import ctypes.util
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile

_FUNCS = ('sqlite3_vfs_find', 'sqlite3_vfs_register')


class _Lib:
    def __init__(self, find, register):
        self.sqlite3_vfs_find = c.CFUNCTYPE(c.c_void_p, c.c_char_p)(find)
        self.sqlite3_vfs_register = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_int)(register)


def _from_cdll(handle):
    if not all(hasattr(handle, n) for n in _FUNCS):
        return None
    return _Lib(*(c.cast(getattr(handle, n), c.c_void_p).value for n in _FUNCS))


def _elf_symbols(path, want):
    """Read ``want`` symbol addresses from the .symtab/.dynsym of an ELF file (stripped files give {})."""
    with open(path, 'rb') as f:
        data = f.read()
    if data[:4] != b'\x7fELF' or data[4] != 2 or data[5] != 1:
        return None, {}  # only 64-bit little-endian ELF
    e_type, = struct.unpack_from('<H', data, 0x10)
    shoff, = struct.unpack_from('<Q', data, 0x28)
    shentsize, shnum, shstrndx = struct.unpack_from('<HHH', data, 0x3A)
    secs = [struct.unpack_from('<IIQQQQIIQQ', data, shoff + k * shentsize) for k in range(shnum)]
    shstr = secs[shstrndx][4]

    def cstr(off):
        return data[off:data.index(b'\0', off)]

    found = {}
    for name, typ, _flags, _addr, off, size, link, _info, _align, _ent in secs:
        if cstr(shstr + name) not in (b'.symtab', b'.dynsym'):
            continue
        strtab = secs[link][4]
        for k in range(size // 24):
            n, _i, _o, _shndx, value, _sz = struct.unpack_from('<IBBHQQ', data, off + k * 24)
            nm = cstr(strtab + n).decode(errors='replace')
            if nm in want:
                found[nm] = value
    return e_type, found


def _from_mapped_elf(path):
    """SQLite statically embedded in an ELF file the process has mapped: take its entry points from its symbols."""
    e_type, syms = _elf_symbols(path, set(_FUNCS))
    if e_type is None or len(syms) != len(_FUNCS):
        return None
    base = 0
    if e_type != 2:  # PIE / shared object: add the load base from /proc/self/maps
        for line in open('/proc/self/maps'):
            parts = line.split()
            if len(parts) >= 6 and os.path.realpath(parts[5]) == path and parts[2] == '00000000':
                base = int(parts[0].split('-')[0], 16)
                break
        else:
            return None
    return _Lib(*(base + syms[n] for n in _FUNCS))


def _mapped_elf_files():
    """The interpreter first, then every other file mapped executable (e.g. a shared libpython)."""
    exe = os.path.realpath(sys.executable)
    seen = [exe]
    for line in open('/proc/self/maps'):
        parts = line.split()
        if len(parts) >= 6 and parts[5].startswith('/') and 'x' in parts[1]:
            real = os.path.realpath(parts[5])
            if real not in seen and os.path.isfile(real):
                seen.append(real)
    return seen


def _candidates():
    found = ctypes.util.find_library('sqlite3')
    if found:
        yield lambda: _from_cdll(c.CDLL(found))
    yield lambda: _from_cdll(c.CDLL(None))
    for path in _mapped_elf_files():
        yield lambda path=path: _from_mapped_elf(path)


def diagnostics():
    """Where this interpreter's sqlite3 comes from, for skip reasons and failure messages."""
    import _sqlite3
    builtin = '_sqlite3' in sys.builtin_module_names
    return ('python=%s version=%s sqlite_version=%s _sqlite3=%s libsqlite3=%s'
            % (os.path.realpath(sys.executable), sys.version.split('\n')[0], sqlite3.sqlite_version,
               'built-in (statically embedded)' if builtin else getattr(_sqlite3, '__file__', '?'),
               ctypes.util.find_library('sqlite3')))


def unavailable_reason():
    """None when the fault VFS can be registered into this interpreter's SQLite, else why not (with diagnostics).

    Probed in a child process so a failed probe leaves nothing registered in the test process.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    probe = 'import _sqlite_fault_vfs as m; m.SyncFaultVfs()'
    # collection time is before the autouse isolation fixture; /tmp because _guard only accepts temp dirs there
    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith('XDG_') and k not in (
            'CLAUDE_CONFIG_DIR', 'OPENCODE_CONFIG_CONTENT', 'CODEX_HOME')}
        env.update(PYTHONPATH=os.pathsep.join([here, os.path.dirname(here)]), HOME=tmp, TMPDIR=tmp,
                   AGORA_CONFIG=tmp, AGORA_CACHE_DIR=tmp, AGORA_STATE_DIR=tmp, AGORA_CODEX_HOME=tmp)
        result = subprocess.run([sys.executable, '-c', probe], env=env, capture_output=True, text=True, timeout=60)
    if result.returncode == 0:
        return None
    if '[tests]' in result.stderr:  # _guard refused the probe: a harness problem, not a missing capability
        raise RuntimeError('SQLite probe refused by the test guard: ' + result.stderr.strip())
    return (result.stderr.strip().splitlines() or ['probe failed'])[-1] + ' | ' + diagnostics()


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
        self.name = b'pmo_test_sync_fault'
        self._open = _OPEN(self._open_file)
        self._sync = _SYNC(self._sync_file)
        self._write = _WRITE(self._write_file)
        self.methods = {}
        self.original_sync = {}
        self.original_write = {}
        self.fail_write_at = 0
        self.write_count = 0
        self.count_writes = False
        self.fail_at = 0
        self.sync_count = 0
        self._register()

    def _register(self):
        tried = []
        self._registered = []  # registered structs must outlive a rejected candidate's registry
        for load in _candidates():
            try:
                lib = load()
            except Exception as exc:  # unreadable/unsuitable candidate: try the next one
                tried.append(repr(exc))
                continue
            if lib is None:
                continue
            self.original_ptr = lib.sqlite3_vfs_find(None)
            original = c.cast(self.original_ptr, c.POINTER(Vfs)).contents
            self.vfs = Vfs.from_buffer_copy(original)
            self.vfs.zName = c.cast(c.c_char_p(self.name), c.c_void_p).value
            self._original_open = _OPEN(original.xOpen)
            self.vfs.xOpen = c.cast(self._open, c.c_void_p).value
            self._registered.append(self.vfs)
            assert lib.sqlite3_vfs_register(c.byref(self.vfs), 0) == 0
            try:  # is this the SQLite the sqlite3 module uses?
                sqlite3.connect('file::memory:?vfs=' + self.name.decode(), uri=True).close()
                return
            except sqlite3.OperationalError as exc:
                tried.append(str(exc))
        raise RuntimeError('cannot register the fault VFS into the SQLite used by the sqlite3 module: '
                           + '; '.join(tried))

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
