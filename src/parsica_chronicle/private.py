"""A new file that only its owner can read or write, from the moment it exists, on every system.

On a Mac or Linux that is the file's mode, 0600, given as the file is made. On Windows a new file takes the access
list of its folder unless it is given one of its own as it is made, and a folder outside the home folder can let
other accounts read what is in it. So here a file on Windows is made with an access list of its own, protected from
its folder's, with one entry: the file's owner (the OWNER RIGHTS entry), with full control. Nothing else on the
computer can read it, from its first moment on.

Every file Chronicle keeps its owner's alone is made this way, the same on every system: the store itself,
chronicle.db, made empty here for SQLite to fill (store.owners_alone), the token file, the settings file, the
sign-in file, the outbox's events, backups and the other copies of the store, the downloads list
and the lists and notes beside it, the log, a copy downloaded from the cloud, and the files Codex's connect makes. A
file written whole over the one before it goes through replace: a new file beside it, made this way, then moved over
it. A file that is someone else's to protect, Codex's settings, keeps who could read it when it is rewritten
(replace_keeping): its mode on a Mac or Linux, and on Windows its own access list, which ReplaceFileW keeps.
"""

from __future__ import annotations

import os
import secrets
import stat
import time
from pathlib import Path
from typing import Callable

# Its owner, with full control, and nothing taken from the folder: the access list in Windows' own notation (SDDL).
OWNER_ALONE = "D:P(A;;FA;;;OW)"
# Between tries of a move Windows refused for a moment, in seconds: a virus scan, an indexer or another reader can
# hold a file briefly, and Windows then refuses to replace it (WinError 5). About a second in all.
MOVE_WAITS = (0.01, 0.03, 0.1, 0.3, 0.6)
# Windows' errors for a file another program holds for a moment (access denied, a sharing violation), tried again.
HELD = (5, 32)


def replace(where: Path, data: bytes) -> None:
    """Write *where* whole: through a new file beside it, made by create (its owner's alone from its first moment),
    then moved over it, so that no one ever reads half of it. For a name of six characters or more, every name
    written this way, the new file's name is no longer than the one it replaces: a path that fits the 259 characters
    Windows takes without long paths fits while it is written too. A move Windows refuses for a moment is tried
    again (MOVE_WAITS). Whatever happens, nothing is left beside it."""
    where = Path(where)
    temporary, handle = _beside(where)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        _move(temporary, where)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def replace_keeping(where: Path, data: bytes, call: Callable[[Path, Path, Path], int] | None = None) -> list[Path]:
    """Write *where*, a file that is there, whole, keeping who could read it: through a new file beside it, then put
    in its place. On a Mac or Linux the new file takes the old one's mode first. On Windows ReplaceFileW puts it in
    the old one's place and keeps the old one's access list (_replace_on_windows; *call* stands in for ReplaceFileW
    in a test). The old file is never lost, and nothing is left beside it, but on Windows: a file at a backup name
    ReplaceFileW used, held by another program past the last try to take it away. Returns those, so that the caller
    can say so: none, almost always. What is raised says them too (_replace_on_windows)."""
    where = Path(where)
    mode = stat.S_IMODE(where.stat().st_mode)
    temporary, handle = _beside(where)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        if os.name == "nt" or call is not None:
            return _replace_on_windows(where, temporary, call or _replace_file_w)
        os.chmod(temporary, mode)
        _move(temporary, where)
        return []
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _beside(where: Path) -> tuple[Path, int]:
    """A new file beside *where*, made by create, named no longer than *where* for a name of six characters or
    more: its path, and its descriptor."""
    digits = max(4, min(8, len(where.name) - 2))
    while True:
        temporary = where.with_name(".~" + secrets.token_hex(4)[:digits])
        try:
            return temporary, create(temporary)
        except FileExistsError:
            continue


def _move(source: Path, target: Path) -> None:
    for wait in (*MOVE_WAITS, None):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def _replace_on_windows(target: Path, source: Path, call: Callable[[Path, Path, Path], int]) -> list[Path]:
    """Put *source* in *target*'s place by *call*, ReplaceFileW, which keeps *target*'s access list and gives 0 or
    Windows' error. A backup name beside them takes the old file while it is replaced: if a replace is cut short with
    the old file moved there, it is put back in its place (a move, tried again as any is), and afterwards the backup
    is taken away either way (_take_away). A replace held for a moment (HELD) is tried again (MOVE_WAITS); after the
    last try, or at once for any other error, it is raised, with the old file where it was. A replace that worked
    returns the backups still held past the last try to take them away: none, almost always.

    What is raised says what was left: its left, those backups, and its missing, whether the old file could not be
    put back, so that it is only at the last of them. A caller then names them rather than leave them unsaid."""
    left: list[Path] = []
    for wait in (*MOVE_WAITS, None):
        backup = _free_name(target)
        error = call(target, source, backup)
        if not target.exists() and backup.exists():
            try:
                _move(backup, target)                       # cut short after the old file was moved aside
            except OSError as exc:
                raise _saying(exc, left + [backup], missing=True)
        if not _take_away(backup):
            left.append(backup)
        if error == 0:
            return left
        if error not in HELD or wait is None:
            raise _saying(OSError(error, f"Windows did not replace the file (error {error})", str(target)), left)
        time.sleep(wait)
    raise AssertionError("not reached: the last try returns or raises")


def _saying(error: OSError, left: list[Path], missing: bool = False) -> OSError:
    """*error*, carrying what a replace that stopped left beside its file (_replace_on_windows)."""
    error.left, error.missing = list(left), missing                 # type: ignore[attr-defined]
    return error


def _take_away(backup: Path) -> bool:
    """Remove a backup ReplaceFileW left. Another program (a virus scan, an indexer) can hold the old file there
    for a moment after the replace: tried again, as a move is (MOVE_WAITS). Whether it is gone."""
    for wait in (*MOVE_WAITS, None):
        try:
            backup.unlink(missing_ok=True)
            return True
        except PermissionError:
            if wait is None:
                return False
            time.sleep(wait)
    return False


def _free_name(where: Path) -> Path:
    """A name beside *where* that nothing has, no longer than *where*'s own for a name of six characters or more."""
    digits = max(4, min(8, len(where.name) - 2))
    while True:
        name = where.with_name(".~" + secrets.token_hex(4)[:digits])
        if not name.exists():
            return name


def _replace_file_w(target: Path, source: Path, backup: Path) -> int:
    """ReplaceFileW(target, source, backup), with no error ignored, so that the access list is kept or nothing is
    done: 0, or Windows' error."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    replace_file = kernel32.ReplaceFileW
    replace_file.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID,
                             wintypes.LPVOID]
    replace_file.restype = wintypes.BOOL
    if replace_file(str(target), str(source), str(backup), 0, None, None):
        return 0
    return ctypes.get_last_error() or 1


def create(path: Path) -> int:
    """Make a new file at *path*, its owner's alone from the start, and open it for writing in binary. Never a file
    that is there already: FileExistsError. Returns its descriptor, for os.fdopen."""
    path = Path(path)
    if os.name != "nt":
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    return _create_on_windows(path)


def _create_on_windows(path: Path) -> int:
    """CreateFileW with a security descriptor made from OWNER_ALONE, as a new file only (CREATE_NEW)."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID),
                    ("bInheritHandle", wintypes.BOOL)]

    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID),
                        ctypes.POINTER(wintypes.ULONG)]
    convert.restype = wintypes.BOOL
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                     ctypes.POINTER(SecurityAttributes), wintypes.DWORD, wintypes.DWORD,
                                     wintypes.HANDLE]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    generic_write, create_new, normal = 0x40000000, 1, 0x80
    invalid = wintypes.HANDLE(-1).value
    descriptor = wintypes.LPVOID()
    if not convert(OWNER_ALONE, 1, ctypes.byref(descriptor), None):         # 1: SDDL_REVISION_1
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        handle = kernel32.CreateFileW(str(path), generic_write, 0, ctypes.byref(attributes), create_new, normal,
                                      None)
        if handle is None or handle == invalid:
            raise ctypes.WinError(ctypes.get_last_error())          # a file there already: FileExistsError
    finally:
        kernel32.LocalFree(descriptor)
    try:
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except OSError:
        kernel32.CloseHandle(handle)
        raise
