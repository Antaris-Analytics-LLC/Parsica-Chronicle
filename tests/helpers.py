"""Shared test scaffolding: a store in a temporary directory, never anywhere real."""

from __future__ import annotations

import atexit
import contextlib
import dataclasses
import errno
import os
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from parsica_chronicle import autostart, bridge, extras, keychain, local, quick
from parsica_chronicle.config import load
from parsica_chronicle.engine.ranker import RankerEngine
from parsica_chronicle.store import Store
from parsica_chronicle.tools import ToolContext, call_tool

TOKEN = "test-token-" + "0123456789abcdef" * 2   # 43 characters, assembled, not a real secret
HOST = "chronicle.example.com"                    # the public hostname the tests give the service
# For a test of the background work, which is off by default: the API, and a chain of three models to walk. The
# chain is named here, so a test of the worker does not change when the product's default models do.
BACKGROUND = {"CHRONICLE_PROVIDER": "anthropic", "CHRONICLE_MODEL": "claude-sonnet-5",
              "CHRONICLE_FALLBACK_MODELS": "claude-haiku-5-5,claude-sonnet-4-6"}


class MemoryKeychain:
    """A stand-in for the keyring package: keys in a dict. It records every read, so a test can show that the
    keychain was not opened."""

    def __init__(self, fail: Exception | None = None):
        self.saved: dict[tuple[str, str], str] = {}
        self.reads: list[str] = []
        self.fail = fail

    def get_password(self, service: str, name: str) -> str | None:
        self.reads.append(name)
        if self.fail:
            raise self.fail
        return self.saved.get((service, name))

    def set_password(self, service: str, name: str, value: str) -> None:
        if self.fail:
            raise self.fail
        self.saved[(service, name)] = value

    def delete_password(self, service: str, name: str) -> None:
        if self.fail:
            raise self.fail
        del self.saved[(service, name)]


# No test may reach a real keychain: every one sees this stand-in unless it puts its own in place.
keychain.BACKEND = MemoryKeychain()


def no_install(argv, timeout):
    """No test may install a package: picking a provider installs what reaches it (extras.py), and every test sees
    this in pip's place unless it puts its own stand-in there."""
    raise AssertionError(f"a test tried to install a package: {argv}")


extras.PIP = no_install
# A message names the program by the bare word chronicle where this computer's PATH finds it, and by its full path
# where it does not (extras.program). A test's sentences must not hang on where the tests are run, so every test
# sees the bare word unless it puts its own answer in place.
extras.BARE = lambda: True


class MemoryRegistry:
    """A stand-in for the Windows registry's Run key: values in a dict."""

    def __init__(self):
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def set(self, name: str, value: str) -> None:
        self.values[name] = value

    def delete(self, name: str) -> None:
        del self.values[name]


def no_system_command(argv):
    """What every system command answers in a test: it is not on this computer."""
    return 127, "no system command runs in a test"


# No test may write a real login entry or run a system command for one: every one sees these stand-ins unless it
# puts its own in place.
autostart.RUN = no_system_command
autostart.REGISTRY = MemoryRegistry()
# Nor may a test open a real browser.
local.BROWSER = lambda link, store: False


# Every folder a test makes goes when the test ends, its cleanups and all: one run of the suite left a folder behind
# for every store it made, and two suites' runs filled a disk. The tests make their folders with tempfile.mkdtemp,
# directly or through temp_store_path. While a test runs, each folder made is noted; when the test ends, they are
# removed. A test run inside another keeps its own. A folder made while no test runs, such as the store a class of tests
# shares, goes when the run ends.
_MADE: list[list[str]] = []
_OUTSIDE: list[str] = []


def _noted(mkdtemp):
    def noted_mkdtemp(*args, **kwargs):
        path = mkdtemp(*args, **kwargs)
        (_MADE[-1] if _MADE else _OUTSIDE).append(path)
        return path
    return noted_mkdtemp


def _remove_outside() -> None:
    for path in reversed(_OUTSIDE):
        shutil.rmtree(path, ignore_errors=True)


def _removing(run):
    def run_then_remove(self, result=None):
        _MADE.append([])
        try:
            return run(self, result)
        finally:
            for path in reversed(_MADE.pop()):
                shutil.rmtree(path, ignore_errors=True)
    run_then_remove.removes_its_folders = True
    return run_then_remove


if not getattr(unittest.TestCase.run, "removes_its_folders", False):
    tempfile.mkdtemp = _noted(tempfile.mkdtemp)
    unittest.TestCase.run = _removing(unittest.TestCase.run)
    atexit.register(_remove_outside)


# No test writes under a real home folder, a long temporary folder or not. What the code keeps in the home folder,
# such as the outbox of a store folder whose path is too long for one of its own, goes where Path.home() says, and a
# command a test starts finds its home in the environment it is given: one run of the suite with a temporary folder
# of 113 characters left 308 entries in the home folder it was given. So the run has a home folder of its own, a
# temporary folder made before any test runs and gone when the run ends: HOME and USERPROFILE (where Windows looks)
# name it, for the tests and for every command they start, with this environment or with bare_env. A command that
# loads this module has one of its own, whatever home folder it was given.
RUN_HOME = tempfile.mkdtemp(prefix="chronicle-run-home-")
os.environ["HOME"] = os.environ["USERPROFILE"] = RUN_HOME


def temp_store_path() -> str:
    return tempfile.mkdtemp(prefix="chronicle-test-")


def make_config(path: str | None = None, **extra: str):
    env = {"CHRONICLE_STORE_PATH": path or temp_store_path(), "CHRONICLE_TOKENS": TOKEN, "CHRONICLE_HOST": HOST}
    env.update(extra)
    return load(env)


def make_ctx(path: str | None = None, surface: str | None = "chat", **extra: str) -> ToolContext:
    config = make_config(path, **extra)
    store = Store(config.db_path)
    return ToolContext(store=store, engine=RankerEngine(store), config=config, surface_hint=surface)


def as_surface(ctx: ToolContext, surface: str | None) -> ToolContext:
    """The same service as another client reaches it: one store, and the surface that client's name gives."""
    return dataclasses.replace(ctx, surface_hint=surface)


def call(ctx: ToolContext, name: str, **args):
    """Run a tool and return (text, is_error)."""
    return call_tool(name, args, ctx)


def ok(ctx: ToolContext, name: str, **args) -> str:
    text, is_error = call(ctx, name, **args)
    assert not is_error, f"{name} failed: {text}"
    return text


def fail(ctx: ToolContext, name: str, **args) -> str:
    text, is_error = call(ctx, name, **args)
    assert is_error, f"{name} was expected to refuse but returned: {text}"
    return text


def open_session(ctx: ToolContext, surface: str | None = None) -> str:
    text = ok(ctx, "memory_open", **({"surface": surface} if surface else {}))
    match = re.search(r"Session (s_[a-z0-9]+)", text)
    assert match, text
    return match.group(1)


def record_id(text: str) -> str:
    match = re.search(r"\b(r_[0-9a-f]{10})\b", text)
    assert match, text
    return match.group(1)


def strip_trailer(text: str) -> str:
    return text.rsplit("\n\njournal: ", 1)[0]


def db_path_of(ctx: ToolContext) -> Path:
    return ctx.config.db_path


# ------------------------------------------------------------------ stores at main's past layouts (catalog.py)

_CREATE_TABLE = re.compile(r"""\ACREATE\s+TABLE\s+(?:"[^"]+"|'[^']+'|\[[^\]]+\]|`[^`]+`|\w+)""", re.IGNORECASE)
_ORDER = {"table": 0, "index": 1, "trigger": 2, "view": 3}


def _wanted(layout: int) -> list[tuple[str, str, str, str]]:
    """Main's catalog at *layout*, as main's own code made it (catalog_history), SQLite's own objects left out. This
    build's own layout, while main has not made it yet, is this build's catalog, as a new store has it."""
    import catalog_history
    from parsica_chronicle import catalog
    from parsica_chronicle import store as store_module
    if layout not in catalog_history.LAYOUTS and layout == store_module.SCHEMA_VERSION:
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(store_module.SCHEMA)
            conn.executescript(store_module.POST_MIGRATION_SCHEMA)
            return [(kind, name, table, sql) for kind, name, table, sql in
                    conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY rowid")
                    if sql is not None and not catalog.sqlites_own(kind, name, sql)]
        finally:
            conn.close()
    return [(kind, name, table, catalog_history.STATEMENTS[index])
            for kind, name, table, index in catalog_history.LAYOUTS[layout]
            if index is not None and not catalog.sqlites_own(kind, name, catalog_history.STATEMENTS[index])]


def _make(conn, rows) -> None:
    """Each object of *rows* not in the store yet, made from its SQL: tables first, the full-text ones before the rest
    (a full-text index makes its own tables), then indexes, triggers and views."""
    for kind, name, _table, sql in sorted(rows, key=lambda r: (_ORDER[r[0]], 0 if "VIRTUAL" in r[3][:30].upper() else 1)):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = ? AND lower(name) = lower(?)", (kind, name)).fetchone():
            continue
        conn.execute(sql)


def store_at(path, layout: int) -> None:
    """A new, empty store at *path*, exactly main's at *layout*: its catalog and its layout line."""
    conn = sqlite3.connect(str(path), isolation_level=None)
    try:
        conn.execute("BEGIN")
        _make(conn, _wanted(layout))
        conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (str(layout),))
        conn.execute("COMMIT")
    finally:
        conn.close()


def rewind(path, layout: int) -> None:
    """The store at *path*, made exactly main's catalog at *layout*, an older one, and its layout line set to it: a
    store as main's code at that layout left one, for a test of the moves from there. Every row is kept that the
    older tables have room for: a table that differs is made again from main's SQL and given the columns both have, so
    its rows must fit the older checks; a table the older layout lacks goes, with its rows."""
    from parsica_chronicle import catalog
    want = _wanted(layout)
    wanted = {(kind, name.lower()): (kind, name, table, sql) for kind, name, table, sql in want}
    conn = sqlite3.connect(str(path), isolation_level=None)
    try:
        conn.execute("PRAGMA foreign_keys=OFF")
        have = {(kind, name.lower()): (kind, name, table, sql) for kind, name, table, sql in
                conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master")
                if sql is not None and not catalog.sqlites_own(kind, name, sql)}

        def same(key) -> bool:
            return (key in wanted and have[key][2].lower() == wanted[key][2].lower()
                    and catalog.shape(key[0], have[key][3]) == catalog.shape(key[0], wanted[key][3]))

        conn.execute("BEGIN")
        for key, (kind, name, _table, _sql) in have.items():
            if kind in ("trigger", "view", "index") and not same(key):
                conn.execute(f'DROP {kind.upper()} IF EXISTS "{name}"')
        for key, (kind, name, _table, sql) in sorted(have.items(), key=lambda kv: 0 if "VIRTUAL" in kv[1][3][:30].upper() else 1):
            if kind == "table" and key not in wanted and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone():
                conn.execute(f'DROP TABLE "{name}"')
        for key, (kind, name, _table, sql) in wanted.items():
            if kind == "table" and key in have and not same(key):
                before = [row[1] for row in conn.execute(f'PRAGMA table_info("{name}")')]
                conn.execute(_CREATE_TABLE.sub("CREATE TABLE _rewound", sql, count=1))
                after = {row[1] for row in conn.execute("PRAGMA table_info(_rewound)")}
                columns = ", ".join(f'"{column}"' for column in before if column in after)
                conn.execute(f'INSERT INTO _rewound ({columns}) SELECT {columns} FROM "{name}"')
                conn.execute(f'DROP TABLE "{name}"')
                conn.execute(f'ALTER TABLE _rewound RENAME TO "{name}"')
        _make(conn, want)
        conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(layout),))
        conn.execute("COMMIT")
    finally:
        conn.close()


# Windows without long paths takes a path of 259 characters at most: 260 with the null that ends it.
WINDOWS_PATH_MOST = 259
# Codex gives an Interrupt or a SessionEnd 3 seconds for the whole command, from its launch to its exit, Windows'
# PowerShell and Python's start among them. The hook's own part, from its start to its end, is held to HOOK_BUDGET at
# the worst, whatever happens (quick.py), so that the launch has the rest, and room to spare.
CODEX_SECONDS = 3.0
HOOK_BUDGET = 1.25
# Python's audit events for the file operations that take a path, and how many of their first arguments are paths.
_PATH_EVENTS = {"open": 1, "os.mkdir": 1, "os.rename": 2, "os.remove": 1, "os.rmdir": 1, "os.scandir": 1,
                "os.listdir": 1, "os.utime": 1, "os.chmod": 1, "os.link": 2, "os.symlink": 2, "os.truncate": 1}
_LIMIT = {"on": False, "longest": 0, "installed": False}


def windows_length(path: str) -> int:
    """A path's length as Windows counts it, in UTF-16's units: a letter past the basic plane, such as an emoji,
    counts as two. Counted here on its own, not by the outbox's count, so that a mistake there is not made here."""
    return len(path) + sum(ord(letter) > 0xFFFF for letter in path)


def _windows_limit(event: str, args: tuple) -> None:
    if not _LIMIT["on"] or event not in _PATH_EVENTS:
        return
    for arg in args[:_PATH_EVENTS[event]]:
        if isinstance(arg, (str, bytes, os.PathLike)):
            path = os.path.abspath(os.fsdecode(arg))
            length = windows_length(path)
            _LIMIT["longest"] = max(_LIMIT["longest"], length)
            if length > WINDOWS_PATH_MOST:
                raise OSError(errno.ENAMETOOLONG, "refused, as Windows without long paths refuses a path of 260 "
                                                  "characters or more", path)


@contextlib.contextmanager
def windows_path_limit():
    """While it lasts, every file operation in this process refuses a path of 260 characters or more, counted as
    Windows counts them (windows_length), on every system, as Windows does without long paths: Python's audit hooks
    see each one before it reaches the system. What it gives says the longest path seen, so counted, as "longest".
    An audit hook stays for the life of the process, so this one does nothing outside the block."""
    if not _LIMIT["installed"]:
        sys.addaudithook(_windows_limit)
        _LIMIT["installed"] = True
    _LIMIT.update(on=True, longest=0)
    try:
        yield _LIMIT
    finally:
        _LIMIT["on"] = False


def long_folder(base: Path, length: int) -> Path:
    """A folder under *base* whose path is exactly *length* characters, made on disk, in parts of at most 51."""
    left = length - len(str(base))
    if left < 2:
        raise ValueError(f"{base} leaves no room for a folder of {length} characters")
    path = base
    while left > 52:
        path, left = path / ("d" * 50), left - 51
    path = path / ("d" * (left - 1))
    path.mkdir(parents=True)
    assert len(str(path)) == length, (len(str(path)), length)
    return path


def owner_only(path: Path) -> bool:
    """Whether only the file's owner can read it. On a Mac or Linux, by its mode. On Windows, by its access list:
    one entry, for its owner, and none taken from its folder, as Windows' own icacls reads it."""
    if os.name != "nt":
        return stat.S_IMODE(Path(path).stat().st_mode) & 0o077 == 0
    said = subprocess.run(["icacls", str(path)], capture_output=True, text=True, check=True).stdout
    entries = [line for line in said.splitlines() if ":(" in line]
    return len(entries) == 1 and "(I)" not in said


def _protected(path: Path) -> bool:
    """On Windows, whether the access list of *path* is protected from its folder's: a list of its own, as
    private.create gives a file (private.OWNER_ALONE, "D:P"), or as Python 3.12.4 and later give a folder made with
    mode 0o700. Read from Windows itself, GetNamedSecurityInfoW."""
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    read = advapi32.GetNamedSecurityInfoW
    read.argtypes = [wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD] + [ctypes.POINTER(ctypes.c_void_p)] * 5
    read.restype = wintypes.DWORD
    control_of = advapi32.GetSecurityDescriptorControl
    control_of.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD)]
    control_of.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    descriptor = ctypes.c_void_p()
    failed = read(str(path), 1, 4, None, None, None, None, ctypes.byref(descriptor))  # a file; its access list
    if failed:
        raise ctypes.WinError(failed)
    try:
        control, revision = wintypes.WORD(), wintypes.DWORD()
        if not control_of(descriptor, ctypes.byref(control), ctypes.byref(revision)):
            raise ctypes.WinError(ctypes.get_last_error())
        return bool(control.value & 0x1000)                                       # SE_DACL_PROTECTED
    finally:
        kernel32.LocalFree(descriptor)


def as_its_folder(path: Path) -> bool:
    """On Windows, whether Chronicle left the file's protection to its place: its access list is not protected from
    its folder's, as a list of Chronicle's own always is. Such a file has what Windows gives any new file there: what
    its folder passes down, or, where the folder passes nothing down, the default for the account that made it."""
    return not _protected(path)


def like_a_private_folder(folder: Path) -> bool:
    """On Windows, whether *folder* is protected as this Python protects a folder made its owner's (os.mkdir with
    mode 0o700, as Chronicle makes its folders): from Python 3.12.4 on, with a list of its own for its owner, the
    system and the administrators; before that, not at all. Told by a folder made that way, beside the test's own."""
    probe = Path(tempfile.mkdtemp(prefix="chronicle-probe-"))                      # made with mode 0o700
    try:
        return _protected(Path(folder)) == _protected(probe)
    finally:
        probe.rmdir()


# What every Windows program is started with, whatever else a test leaves out: without SYSTEMROOT a Python there
# cannot open a socket (WinError 10106), so a service started from a cleared environment would never answer.
WINDOWS_ESSENTIALS = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP")


def make_link(case, link: Path, target) -> None:
    """A link at *link* to *target*, as a dotfiles folder makes one. Where this computer does not let a test make a
    link (Windows, without the right to), the test is skipped and says so."""
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError) as exc:
        case.skipTest(f"this computer makes no link for a test: {type(exc).__name__}")


def bare_env(**values: str) -> dict[str, str]:
    """An environment that holds only *values*, for a command or a child process a test starts in a clean
    environment, and the run's own home folder, RUN_HOME, as HOME and USERPROFILE where *values* gives none: without
    HOME, a command on a POSIX system finds its account's home folder. On Windows it also holds WINDOWS_ESSENTIALS,
    as a person's own environment there always does."""
    kept = {name: os.environ[name] for name in WINDOWS_ESSENTIALS if name in os.environ} if os.name == "nt" else {}
    return {**kept, "HOME": RUN_HOME, "USERPROFILE": RUN_HOME, **values}


@contextlib.contextmanager
def at_a_terminal(present: bool = True):
    """A person at a terminal, or no one, as the commands tell it (local.someone_to_ask): standard input says it is
    a terminal, and on Windows it is a real console as well, which a test's own input never is."""
    with mock.patch("sys.stdin.isatty", return_value=present), \
            mock.patch.object(local, "_a_console_on_windows", return_value=present):
        yield


@contextlib.contextmanager
def settings_held(store):
    """While it runs, the store folder's settings cannot be read: a folder is where the file was, which no system
    reads as a file, as a file held by another program for a moment cannot be read on Windows. After it, the file is
    back as it was."""
    where = Path(store) / "settings.json"
    kept = where.read_bytes()
    where.unlink()
    where.mkdir()
    try:
        yield where
    finally:
        where.rmdir()
        where.write_bytes(kept)


@contextlib.contextmanager
def aside_held(store):
    """While it runs, no event kept aside in the store folder's outbox can be moved out of its folder, as on Windows
    while a scan holds the file: os.replace refuses it, and every other move goes as ever."""
    from parsica_chronicle import outbox
    aside, real = outbox.folder(Path(store), outbox.ASIDE), os.replace

    def held(source, target, **given):
        if Path(source).parent == aside:
            raise PermissionError(13, "held by another program")
        return real(source, target, **given)
    with mock.patch("os.replace", held):
        yield


@contextlib.contextmanager
def unhurried():
    """However slow this computer: a Codex hook's own request has ten seconds to go out and ten more for its answer
    (quick.py), and what a hook sends from the outbox has ten seconds in all (bridge.FLUSH_SECONDS). For a test of
    what a hook does with an event, not of when it gives up: those set the times themselves. On a busy computer an
    event that misses its time is kept and goes later, as it should, and a test of what was sent would fail."""
    with mock.patch.multiple(quick, QUICK_HOOK_SECONDS=10.0, QUICK_ANSWER_SECONDS=10.0), \
            mock.patch.object(bridge, "FLUSH_SECONDS", 10.0):
        yield


def joined(words) -> str:
    """A command line as a person types it on this computer: quoted for a POSIX shell, or on Windows as Windows
    programs read their command line (subprocess.list2cmdline)."""
    words = [str(word) for word in words]
    return subprocess.list2cmdline(words) if os.name == "nt" else shlex.join(words)
