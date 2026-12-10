"""Backups of a store: whole copies of chronicle.db, each one file, in the backups folder beside it.

    chronicle backup              make a copy now, and say where it is

A copy is made through SQLite's own backup, so it is whole and consistent even while the service is writing. It
is checked before it counts, made under another name and only then given its own, and readable only by its owner.
It holds the store and nothing else: no token and no settings.

A local service (local.py) also makes copies by itself, as the person chose at setup:

    rolling   a copy a day; the 7 newest are kept, and one a week for the 4 weeks before them
    all       a copy a day; every copy is kept
    manual    no copy unless one is asked for

A service anywhere else makes the same copies when it is told to: CHRONICLE_BACKUPS names one of the three, and
unset it makes none, as before. The container for a person's own cloud account names rolling (cloud.py).

Only the copies the service made by itself are ever removed, and only under rolling, which is the choice that
says so. A copy a person asked for is theirs: nothing here removes it. The store itself is never touched.

Three more things, wherever the service runs:

    a copy before a layout change   When newer code is about to change the store's layout, a copy is made and
                                    checked first, before the store is opened. It is kept: rolling never removes it.
    chronicle restore               Names a copy to put back. The service puts it back the next time it starts: the
                                    present store is set aside first, in the set-aside folder, and nothing is
                                    deleted. A store is never swapped under a running service. A restore puts back
                                    the journal and the memories, and not the keys that ChatGPT and Claude hold:
                                    those carry over from the store being replaced (_carry_keys). Where they
                                    cannot, every key ends, and the command says so first, with the reason.
    going back a version            An older version that finds a store of a newer layout, and the copy the update
                                    made first, puts that copy back by itself as it starts (go_back). The newer
                                    store is set aside whole and nothing is deleted. When the newer version starts
                                    again it says, at every start, where that store is and how to get it back.
                                    Which copy an update made is written down as it is made (updates.log), and it
                                    is that copy an older version goes back to, and no other.
    a start that was cut off        While a copy takes the store's place, a note of the move stands in the store
                                    folder (restore-moving.json). A start that finds one puts things right before
                                    anything else (put_right): the folder is never left without its store. Where
                                    another store was put in the folder meanwhile, nothing is moved, it is said at
                                    every start, and no other copy is put back until the first store is.
    a copy to download              The service hands a fresh, checked copy to a caller who sends the token in a
                                    header (app.py, GET /backup). Each one is written down, with when and how big.

No copy is made where it would not fit: one that would fill the disk is refused, and the reason is said.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Mapping, Sequence

from . import private, settings
from .extras import program, quoted

log = logging.getLogger("parsica_chronicle.backup")

FOLDER = "backups"
STORE_FILE = "chronicle.db"
POLICIES = settings.LOCAL_BACKUPS    # rolling, all, manual
DEFAULT_POLICY = "rolling"          # what setup offers first, and uses when no one is there to ask
DAYS_KEPT = 7
WEEKS_KEPT = 4
CHECK_EVERY = 3600.0                # seconds between a local service's looks at whether today's copy is there


def policy_in_words(policy: str) -> str:
    """How a local service backs its store up, as setup and status say it. What it does not know reads as manual."""
    if policy == "rolling":
        return f"a copy a day; the {DAYS_KEPT} newest are kept, and one a week for the {WEEKS_KEPT} weeks before them"
    if policy == "all":
        return "a copy a day; every copy is kept"
    return f"only when you ask: {program()} backup"


_DAILY = re.compile(r"chronicle-(\d{4})-(\d{2})-(\d{2})\.db")
_ASKED = re.compile(r"chronicle-\d{4}-\d{2}-\d{2}T\d{6}Z-asked\.db")
_BEFORE = re.compile(r"chronicle-\d{4}-\d{2}-\d{2}T\d{6}Z-before-layout-(\d+)\.db")

SET_ASIDE = "set-aside"                 # in the store folder: where a restore puts the store it replaces
PENDING = "restore-pending.json"        # in the store folder: the copy a person asked to have put back
REFUSED = "restore-refused.json"        # the last restore that was asked for and not done, with the reason
RESTORES = "restores.log"               # one line for each restore that was done
MOVING = "restore-moving.json"          # there only while a copy takes the store's place: what is being done
UPDATES = "updates.log"                 # one line for each move to a newer layout: from, to, and the copy made first
DOWNLOADS = "downloads.log"             # one line for each copy handed to a caller: when, and how big
ROOM_TO_SPARE = 16 << 20                # what a copy has to leave free on its disk, beside its own size
WENT_BACK = "went_back_from"            # in a line of restores.log: the newer layout an older version went back from
BY_RESTORE = "restore"                  # a grant's revoked_by (oauth.py), when a copy of the store was put back
# What a connector's key is kept in, in the order one row leans on another (oauth.py owns them), and what the service
# keeps beside them in the meta table: its record of its tokens, and its rule for idle keys (oauth.TOKEN_MARKS and
# oauth.IDLE_RULE, by their values: this module does not import that one). A restore carries all five over.
KEY_TABLES = ("oauth_clients", "oauth_grants", "oauth_tokens")
KEY_RECORDS = ("oauth_token_marks", "oauth_idle_rule")
# Why a restore cannot keep the keys, each said after "The keys cannot be kept: ".
NO_STORE = "there is no store here to take them from"
STORE_NOT_READ = "the store this copy replaces could not be read"
STORE_BEFORE_KEYS = "the store this copy replaces is from before Chronicle kept keys in its store"
COPY_BEFORE_KEYS = "the copy is from before Chronicle kept keys in its store"
ANOTHER_FORM = "the copy keeps its keys in another form than the store it replaces"
NOT_WRITTEN = "the keys could not be written into the copy"
STALE_DOWNLOAD_SECONDS = 3600.0         # a download's working file this old was left behind, and is removed


class BackupError(Exception):
    """A copy could not be made. The message says why."""


def folder(store: Path) -> Path:
    return Path(store) / FOLDER


def daily_name(day: date) -> str:
    return f"chronicle-{day.isoformat()}.db"


def asked_name(now: datetime) -> str:
    return f"chronicle-{now.strftime('%Y-%m-%dT%H%M%SZ')}-asked.db"


def store_size(store: Path) -> int:
    """How much room the store takes: its file, and the two that sometimes sit beside it."""
    return sum(path.stat().st_size for path in Path(store).glob(f"{STORE_FILE}*") if path.is_file())


def free_room(where: Path) -> int:
    """How much room is left on the disk that holds *where*. Tests put a stand-in here."""
    return shutil.disk_usage(where).free


def _room_for_a_copy(store: Path, where: Path) -> None:
    """Refuse a copy that would not fit on the disk that holds *where*. A copy is at most the size of the store,
    and it has to leave ROOM_TO_SPARE free: a disk that a copy filled would stop the store itself from writing."""
    needed, free = store_size(store) + ROOM_TO_SPARE, free_room(where)
    if free < needed:
        raise BackupError(f"there is not room on the disk for a copy: the store takes {_size(store_size(store))} "
                          f"and {_size(free)} is free")


def _copy_checked(store: Path, temporary: Path) -> None:
    """Copy the store into *temporary*, a new file only its owner can read, as one plain file, and check it.
    Raises BackupError when it cannot be made or does not pass SQLite's own check; the caller removes the file."""
    # mode=rw: the store as it is, and never a new, empty one made by opening it.
    _write_checked(Path(store) / STORE_FILE, "rw", temporary,
                   "the copy did not pass SQLite's own check, so it was not kept")


def _write_checked(source: Path, mode: str, temporary: Path, failed: str) -> None:
    """Write the database at *source*, as SQLite reads it, into *temporary*: a new file only its owner can read,
    one plain file, checked. As SQLite reads it means with what its write-ahead log holds as well, which a copy of
    the file alone would leave behind. Raises BackupError saying *failed* when the result does not pass SQLite's
    own check; the caller removes the file."""
    temporary.unlink(missing_ok=True)
    os.close(private.create(temporary))                     # its owner's from the start, on every system
    with closing(sqlite3.connect(f"{Path(source).resolve().as_uri()}?mode={mode}", uri=True, timeout=30.0)) as src, \
            closing(sqlite3.connect(temporary)) as copy:
        src.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")              # one plain file, with nothing beside it
        verdict = copy.execute("PRAGMA quick_check").fetchone()
    if not verdict or verdict[0] != "ok":
        raise BackupError(failed)


def _leftovers(temporary: Path) -> None:
    """Take away a working file and whatever SQLite left beside it."""
    for name in (temporary.name, f"{temporary.name}-journal", f"{temporary.name}-wal", f"{temporary.name}-shm"):
        (temporary.parent / name).unlink(missing_ok=True)


def make(store: Path, name: str, same_as: Sequence[Path] = ()) -> Path:
    """Copy the store to backups/*name*. The copy is made under a temporary name, turned into one plain file,
    checked, and only then given its name, so a file with a backup's name is always a whole backup. A copy that
    would not fit on the disk is not begun, and a new copy never takes the place of one already there by its name.
    When one of *same_as* holds the new copy byte for byte and passes SQLite's own check, that one is returned and
    the new copy is not kept."""
    source_path = Path(store) / STORE_FILE
    if not source_path.exists():
        raise BackupError(f"there is no store to copy at {source_path}")
    target_dir = folder(store)
    final = target_dir / name
    temporary = target_dir / f".{name}.tmp"
    try:
        target_dir.mkdir(mode=0o700, exist_ok=True)
        _room_for_a_copy(store, target_dir)
        _copy_checked(store, temporary)
        for earlier in same_as:
            if _same_and_sound(earlier, temporary):
                return earlier
        if final.exists():
            raise BackupError(f"a copy named {name} is there already, and a new copy never takes its place")
        os.replace(temporary, final)
    except (OSError, sqlite3.Error) as exc:
        raise BackupError(f"the store could not be copied: {type(exc).__name__}") from None
    finally:
        _leftovers(temporary)
    return final


def _same_bytes(one: Path, other: Path) -> bool:
    """Whether two files hold the same bytes, read whole each time."""
    if one.stat().st_size != other.stat().st_size:
        return False
    with open(one, "rb") as first, open(other, "rb") as second:
        while True:
            left, right = first.read(1 << 20), second.read(1 << 20)
            if left != right:
                return False
            if not left:
                return True


def _same_and_sound(earlier: Path, fresh: Path) -> bool:
    """Whether an earlier copy holds, byte for byte, what a fresh and checked copy of the store holds, and passes
    SQLite's own check itself."""
    try:
        if not _same_bytes(earlier, fresh):
            return False
        with closing(_read_only(earlier)) as conn:
            verdict = conn.execute("PRAGMA quick_check").fetchone()
    except (OSError, sqlite3.Error):
        return False
    return bool(verdict) and verdict[0] == "ok"


def own_copies(store: Path) -> list[tuple[date, Path]]:
    """The copies a service made by itself, the newest first. A file with any other name is not one of them."""
    found = []
    for path in folder(store).glob("chronicle-*.db") if folder(store).is_dir() else ():
        match = _DAILY.fullmatch(path.name)
        if match:
            try:
                found.append((date(int(match[1]), int(match[2]), int(match[3])), path))
            except ValueError:
                continue
    return sorted(found, reverse=True)


def asked_copies(store: Path) -> list[Path]:
    """The copies a person asked for, the newest first."""
    if not folder(store).is_dir():
        return []
    return sorted((path for path in folder(store).glob("chronicle-*.db") if _ASKED.fullmatch(path.name)), reverse=True)


def before_copies(store: Path) -> list[Path]:
    """The copies made before a layout change, the newest first. Nothing removes them."""
    if not folder(store).is_dir():
        return []
    return sorted((path for path in folder(store).glob("chronicle-*.db") if _BEFORE.fullmatch(path.name)), reverse=True)


def to_remove(copies: list[tuple[date, Path]]) -> list[Path]:
    """Under rolling, which of a service's own copies are no longer kept. The newest DAYS_KEPT stay. Of the older
    ones, the newest of each week stays, for the WEEKS_KEPT most recent weeks that the newest copies do not
    already reach into. Every other one goes. Weeks run Monday to Sunday."""
    def week(day: date) -> tuple[int, int]:
        return tuple(day.isocalendar()[:2])

    reached = {week(day) for day, _path in copies[:DAYS_KEPT]}
    kept_weeks: list[tuple[int, int]] = []
    removed = []
    for day, path in copies[DAYS_KEPT:]:        # newest first, so the first copy seen of a week is its newest
        if week(day) in reached or week(day) in kept_weeks:
            removed.append(path)
        elif len(kept_weeks) < WEEKS_KEPT:
            kept_weeks.append(week(day))
        else:
            removed.append(path)
    return removed


def keep_up(store: Path, policy: str, now: datetime | None = None) -> Path | None:
    """What a local service does on its own: make today's copy when there is none yet, and under rolling remove
    its own copies that are no longer kept. Returns the copy it made, or None. Days are UTC's, as the store's
    times are."""
    if policy not in ("rolling", "all"):
        return None
    today = (now or datetime.now(timezone.utc)).date()
    made = None
    if not (folder(store) / daily_name(today)).exists():
        made = make(store, daily_name(today))
        log.info("backup made: %s", made.name)
    if policy == "rolling":
        for path in to_remove(own_copies(store)):
            try:
                path.unlink()
                log.info("backup removed, as rolling says: %s", path.name)
            except OSError as exc:
                log.warning("backup %s could not be removed: %s", path.name, type(exc).__name__)
    return made


def summary(store: Path) -> dict[str, Any]:
    """How many copies there are, how much room they take, and the newest one's day or time."""
    own, asked, before = own_copies(store), asked_copies(store), before_copies(store)
    paths = [path for _day, path in own] + asked + before
    newest = max(paths, key=lambda path: path.stat().st_mtime, default=None)
    return {"own": len(own), "asked": len(asked), "before": len(before),
            "bytes": sum(path.stat().st_size for path in paths), "newest": newest.name if newest else None}


class Keeper:
    """A local service's own backups: a look at start, and one every CHECK_EVERY seconds after. A copy that
    cannot be made is logged and tried again at the next look; it never stops the service."""

    def __init__(self, store: Path, policy: str):
        self.store, self.policy = Path(store), policy
        self.failed: str | None = None      # why the last look made no copy, when it should have; None when it went well
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def look(self) -> None:
        try:
            keep_up(self.store, self.policy)
            self.failed = None
        except BackupError as exc:
            self.failed = str(exc)
            log.error("backup failed: %s", exc)
        except Exception as exc:  # noqa: BLE001 - a backup never takes the service down
            self.failed = type(exc).__name__
            log.error("backup failed: %s", type(exc).__name__)

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.look()
            self._stop.wait(CHECK_EVERY)

    def start(self) -> None:
        if self.policy in ("rolling", "all") and self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="chronicle-backups", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)


# ---------------------------------------------------------------------- a store's layout, read and not changed

def _read_only(database: Path, immutable: bool = False) -> sqlite3.Connection:
    """A connection that can only read *database*, and never makes one that is not there. *immutable* is for a file
    no program writes, such as a copy just downloaded: SQLite then reads that file alone, whatever its format, and
    makes no -wal or -shm file beside it. A store in use is never read so, since its newest pages may be in its log."""
    query = "?mode=ro&immutable=1" if immutable else "?mode=ro"
    return sqlite3.connect(f"{Path(database).resolve().as_uri()}{query}", uri=True, timeout=30.0)


def layout_of(database: Path, *, immutable: bool = False) -> int | None:
    """The layout number a store file holds, read without changing the file. None when the file holds none: an
    empty database, or one that is not a Chronicle store. Raises BackupError when it cannot be read at all.
    *immutable* as for _read_only."""
    try:
        with closing(_read_only(database, immutable)) as conn:
            known = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
            row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() if known else None
        return int(row[0]) if row is not None else None
    except (OSError, sqlite3.Error, ValueError) as exc:
        raise BackupError(f"{Path(database).name} could not be read as a store: {type(exc).__name__}") from None


def _stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H%M%SZ")


def _when(now: datetime) -> str:
    return now.strftime("%Y-%m-%dT%H:%M:%SZ")


def before_name(now: datetime, layout: int) -> str:
    return f"chronicle-{_stamp(now)}-before-layout-{layout}.db"


def copy_before_layout_change(store: Path, layout: int, now: datetime | None = None) -> Path | None:
    """What a service does before it opens its store: when the store holds an older layout than *layout*, the
    one this code would move it to, a copy is made and checked first. Returns that copy; None when no layout
    change is ahead. A copy an earlier start made for the same move is returned in its place, and the new one not
    kept, only when it holds this store as it is now, byte for byte, and passes SQLite's own check. So a start
    that got no further leaves no second copy, and a copy of another store, of this one before a copy was put back
    in its place, or one that has gone bad is never taken for this store's. Raises BackupError when the copy is
    due and cannot be made: the caller then leaves the store unopened."""
    held = _layout_behind(store, layout)
    if held is None:
        return None
    now = now or datetime.now(timezone.utc)
    earlier = [made for made in before_copies(store) if int(_BEFORE.fullmatch(made.name)[1]) == layout]
    made = make(store, before_name(now, layout), same_as=earlier)
    if made in earlier:
        log.info("the store holds layout %d and this version moves it to layout %d: the copy made first is %s, "
                 "which an earlier start made of the store as it is now", held, layout, made.name)
    else:
        log.info("the store holds layout %d and this version moves it to layout %d: a copy was made first, %s",
                 held, layout, made.name)
    _note_update(Path(store), held, layout, made.name, now)
    return made


def _layout_behind(store: Path, layout: int) -> int | None:
    """The layout the store holds, where it is an older one than *layout* and so a move to it is ahead; None where
    there is no store, it cannot be read, or no move is ahead."""
    database = Path(store) / STORE_FILE
    if not database.exists():
        return None
    try:
        held = layout_of(database)
    except BackupError:
        return None                         # a store that cannot be read is the store's own to refuse, as before
    return held if held is not None and held < layout else None


def _note_update(store: Path, held: int, layout: int, copy: str | None, now: datetime) -> None:
    """Write down, in updates.log, that this start moves the store from layout *held* to *layout*, and the copy
    that was made first, or that none was. An older version that later finds the newer layout reads it to know
    which copy that update made (_copy_to_go_back_to): it goes back to that one and to no other, and where the
    update made none, it does not go back by itself. A start that begins the same move again with the same copy
    adds no second line. A line that cannot be written is said in the log, and costs only this: going back takes
    the hand steps it always took."""
    entry = {"at": _when(now), "from": held, "to": layout, "copy": copy}
    done = _lines(store / UPDATES)
    if done and all(done[-1].get(name) == entry[name] for name in ("from", "to", "copy")):
        return
    try:
        _add_line(store / UPDATES, entry)
    except OSError as exc:
        log.error("the move from layout %d to layout %d could not be written down in %s (%s). An older version "
                  "then does not go back by itself from this store: it takes the copy named by hand.", held, layout,
                  store / UPDATES, type(exc).__name__)


def note_update_without_copy(store: Path, layout: int, now: datetime | None = None) -> None:
    """What a service does in the place of the copy before a layout change, where it was told to make none
    (CHRONICLE_COPY_BEFORE_UPDATE=off): it writes down that this update made no copy. So an older version never
    takes a copy an earlier update left for this one's."""
    held = _layout_behind(store, layout)
    if held is not None:
        _note_update(Path(store), held, layout, None, now or datetime.now(timezone.utc))


# ---------------------------------------------------------------------- putting a copy back

def _write_private(where: Path, text: str) -> None:
    """Write *where* whole, through a file beside it that only its owner can read from the start, on every system
    (private.replace)."""
    private.replace(where, text.encode("utf-8"))


_LINES = threading.Lock()                   # one line at a time: a line taken off again never takes another's with it


def _add_line(where: Path, entry: Mapping[str, Any]) -> None:
    """Add one line to a file only its owner can read. One not there yet is made its owner's alone from the start,
    on every system (private.create). The line goes in whole or not at all: where only part of it can be written,
    as on a full disk, that part is taken off again before the error is raised. A line an earlier start left
    without its end, killed while it wrote, is ended first. So a new line is never joined to another, and it is
    read as written (_lines). Each line ends in a newline alone, on every system. Lines are added one at a time,
    as the downloads' log has them from more than one thread."""
    data = (json.dumps(dict(entry), sort_keys=True) + "\n").encode("utf-8")
    with _LINES:
        try:
            fd = private.create(where)
        except FileExistsError:
            fd = os.open(where, os.O_RDWR | os.O_APPEND | getattr(os, "O_BINARY", 0))
        try:
            size = os.fstat(fd).st_size
            if size:
                os.lseek(fd, size - 1, os.SEEK_SET)
                if os.read(fd, 1) != b"\n":
                    data = b"\n" + data
            try:
                view = memoryview(data)
                while view:
                    written = os.write(fd, view)
                    if not written:
                        raise OSError(f"{where} took none of the line")
                    view = view[written:]
            except OSError:
                try:
                    os.ftruncate(fd, size)  # what went in of the line comes out again
                except OSError:
                    pass
                raise
        finally:
            os.close(fd)


def _lines(where: Path) -> list[dict[str, Any]]:
    """The lines of such a file, oldest first. A line that cannot be read is left out."""
    try:
        raw = where.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in raw:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def _one(where: Path) -> dict[str, Any] | None:
    """A file that holds one JSON object, or None when it is not there or cannot be read."""
    try:
        entry = json.loads(where.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return entry if isinstance(entry, dict) else None


def copies(store: Path) -> list[dict[str, Any]]:
    """Every copy in the backups folder, the newest first, each with its kind and how big it is."""
    found = [(path, "daily") for _day, path in own_copies(store)]
    found += [(path, "asked for") for path in asked_copies(store)]
    found += [(path, "before a layout change") for path in before_copies(store)]
    found.sort(key=lambda item: (item[0].stat().st_mtime, item[0].name), reverse=True)
    return [{"name": item.name, "kind": kind, "bytes": item.stat().st_size, "path": item} for item, kind in found]


def find_copy(store: Path, named: str) -> Path:
    """The copy a person named: a file's name in the backups folder, or a path to a file anywhere."""
    given = Path(named).expanduser()
    if given.is_absolute() or len(given.parts) > 1:
        return given.resolve()
    return folder(store) / given.name


# The tables a Chronicle store has held in every layout, each with columns it has had from the first. A database
# without them belongs to some other program, whatever layout number a meta table in it claims.
_STORE_TABLES = {"meta": {"key", "value"}, "records": {"id", "kind", "text"}, "journal": {"id", "kind", "text"},
                 "sessions": {"id"}}


def _holds_store_tables(database: Path, *, immutable: bool = False) -> bool:
    """Whether *database* holds the tables every layout of a Chronicle store has held, read without changing it.
    *immutable* as for _read_only."""
    try:
        with closing(_read_only(database, immutable)) as conn:
            for table, columns in _STORE_TABLES.items():
                if not columns <= {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
                    return False
    except (OSError, sqlite3.Error) as exc:
        raise BackupError(f"{Path(database).name} could not be read as a store: {type(exc).__name__}") from None
    return True


def check_copy(copy: Path, layout: int) -> int:
    """Whether *copy* can be put back under code that knows layouts up to *layout*: it is there, it passes SQLite's
    own check, and it is a Chronicle store of that layout or an older one. Returns the layout it holds. Raises
    BackupError that says why not."""
    copy = Path(copy)
    if not copy.is_file():
        raise BackupError(f"there is no copy at {copy}")
    try:
        with closing(_read_only(copy)) as conn:
            verdict = conn.execute("PRAGMA quick_check").fetchone()
    except (OSError, sqlite3.Error) as exc:
        raise BackupError(f"{copy.name} could not be read as a store: {type(exc).__name__}") from None
    if not verdict or verdict[0] != "ok":
        raise BackupError(f"{copy.name} does not pass SQLite's own check, so it is not put back")
    held = layout_of(copy)
    if held is None or not _holds_store_tables(copy):
        raise BackupError(f"{copy.name} is not a Chronicle store")
    if held > layout:
        raise BackupError(f"{copy.name} holds store layout {held}, and this version of Chronicle knows layouts up "
                          f"to {layout}. A newer store is not put under older code: update Chronicle first")
    return held


def ask_restore(store: Path, named: str, layout: int, now: datetime | None = None) -> Path:
    """Write down which copy to put back. Nothing is moved here: the service puts it back the next time it
    starts (apply_pending_restore). The copy is checked now as well, so a person hears at once of one that cannot
    be used. Each ask gets an id no other ask has, kept in the note and then in the receipt, so a fresh ask is never
    taken for one already done. Returns the copy's path."""
    store = Path(store)
    if not store.is_dir():
        raise BackupError(f"there is no store folder at {store}")
    copy = find_copy(store, named)
    check_copy(copy, layout)
    try:
        _write_private(store / PENDING, json.dumps({"ask": secrets.token_hex(8), "copy": str(copy), "asked_at": _when(
            now or datetime.now(timezone.utc))}, sort_keys=True) + "\n")
        (store / REFUSED).unlink(missing_ok=True)
    except OSError as exc:
        raise BackupError(f"the restore could not be written down: {type(exc).__name__}") from None
    return copy


def cancel_restore(store: Path) -> bool:
    """Take back a restore that was asked for and not done yet. False when none was waiting, as where the note that
    asked for one is left by a start that put its copy back and could not take the note away (_already_done): that
    note is left for the next start to take away."""
    marker = Path(store) / PENDING
    if not marker.exists() or _already_done(Path(store), _one(marker) or {}):
        return False
    marker.unlink()
    return True


def restore_state(store: Path) -> dict[str, Any]:
    """Where restores stand: the copy waiting to be put back, the last one that was refused, and the last done.
    A note that asks for a copy already put back, left by a start that could not take it away, is not waiting
    (_already_done). While the copy put back last is not yet written down in restores.log (_cut_off, "line"), the
    last done is read from the note of its move, as its line is to say it, with written_down false. Otherwise it is
    the last line in restores.log, with written_down true."""
    store = Path(store)
    pending = _one(store / PENDING)
    if pending is not None and _already_done(store, pending):
        pending = None
    state, _aside, moving = _cut_off(store)
    if state == "line" and moving is not None:
        last: dict[str, Any] | None = {**moving, "written_down": False}
    else:
        done = _lines(store / RESTORES)
        last = {**done[-1], "written_down": True} if done else None
    return {"pending": pending, "refused": _one(store / REFUSED), "last": last}


def _new_folder(parent: Path, name: str) -> Path:
    """A folder made new under *parent*, never one that is there already: *name*, or name-2, name-3 and on when a
    restore in the same second has taken it."""
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    number = 1
    while True:
        made = parent / (name if number == 1 else f"{name}-{number}")
        try:
            made.mkdir(mode=0o700)
            return made
        except FileExistsError:
            number += 1


def _remove_if_empty(where: Path | None) -> None:
    """Take away a set-aside folder that everything was put back from."""
    if where is not None:
        try:
            where.rmdir()
        except OSError:
            pass


def _set_aside(store: Path, name: str, doing: Mapping[str, Any] | None = None) -> tuple[Path | None, list[str]]:
    """Move the present store, its file and the two that sometimes sit beside it, into a folder of its own in the
    set-aside folder, made new for it (_new_folder). All of them or none: what was moved goes back when one cannot
    be. Returns the folder and the names moved; no folder when there was nothing to move.

    Before the first file moves, a note of the move is written in the store folder (MOVING): the folder the store
    goes to, *doing*, what the line in restores.log will say, and how many lines that file holds now. It stands
    until that line is written (_written_down). A start that finds it was cut off in between, and puts things right
    first (put_right). The store's own file moves first and goes back last, so the folder holds it exactly when
    nothing is half done."""
    database = store / STORE_FILE
    if database.exists():
        try:                                # fold what is still in the log into the file, so that it stands alone
            with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=rw", uri=True, timeout=30.0)) as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass                            # a store too damaged for that is set aside as it lies
    present = sorted(path for path in store.glob(f"{STORE_FILE}*") if path.is_file())
    if not present:
        return None, []
    aside = _new_folder(store / SET_ASIDE, name)
    try:
        _write_private(store / MOVING, json.dumps({"aside": aside.name, "lines": len(_lines(store / RESTORES)),
                                                   "done": {**dict(doing or {}), "set_aside": str(aside)}},
                                                  sort_keys=True) + "\n")
    except OSError:
        _remove_if_empty(aside)
        raise
    moved: list[Path] = []
    try:
        for item in present:
            os.replace(item, aside / item.name)
            moved.append(item)
    except OSError:
        _back_from(aside, store)
        raise
    return aside, [item.name for item in moved]


def _back_from(aside: Path, store: Path) -> None:
    """Put a store that was set aside back where it was, whole: what sits beside its file first and the file
    itself last, then the folder it was in and the note of the move are taken away."""
    for item in sorted((path for path in aside.glob(f"{STORE_FILE}*") if path.is_file()), reverse=True):
        os.replace(item, store / item.name)
    _remove_if_empty(aside)
    (store / MOVING).unlink(missing_ok=True)


def _written_down(store: Path, done: Mapping[str, Any]) -> None:
    """Add what was done to restores.log, and then take the note of the move away: the copy is in the store's
    place and it is written down, so nothing is left to put right. Where the line cannot be written, that is said
    (_not_written_down). Where a store was set aside, the note of the move stays, and a later start writes the line
    from it (put_right). Where none was, there is no note, and the line is not written."""
    try:
        _add_line(store / RESTORES, done)
    except OSError as exc:
        _not_written_down(store, done, exc)
        return
    try:
        (store / MOVING).unlink(missing_ok=True)
    except OSError:
        pass


def _not_written_down(store: Path, done: Mapping[str, Any], exc: OSError) -> None:
    """Say that the line of a copy put back could not be written in restores.log: at the start that put it back,
    and at each start after while the note of the move stands (put_right). That note is then the only record of
    where the store it replaced is, so until the line is written no other copy is put back (_put_back)."""
    where = Path(store) / RESTORES
    if not done.get("set_aside"):           # no store was set aside, so no note of this move stands
        log.warning("%s could not be written (%s), so the copy put back, %s, is not written down there.", where,
                    type(exc).__name__, done.get("copy"))
        return
    log.warning("%s could not be written (%s), so the copy put back, %s, is not written down there yet. The store "
                "it replaced is in %s. Until it can be written, this is said at each start, and no other copy is put "
                "back: a restore asked for is refused, and no start goes back by itself.", where,
                type(exc).__name__, done.get("copy"), done["set_aside"])


def _cut_off(store: Path) -> tuple[str, Path | None, dict[str, Any] | None]:
    """How an earlier start left the folder, read from the note of its move (MOVING) and touching nothing: a word
    for it, the folder the store was set aside in, and what the line in restores.log was to say.

    ""          there is no note: nothing was cut off.
    "back"      the store is in its set-aside folder and nothing is in its place: it goes back.
    "gone"      nothing is in the store's place, and the store is not in its set-aside folder either.
    "two"       the store is in its set-aside folder, and what stands in its place is not what this move was
                putting there: a store made since by a command or by another version, or a copy another version
                put back. The working file is still there, or restores.log holds a line since that is not this
                move's own.
    "line"      the copy is in the store's place, and only its line in restores.log is missing.
    "written"   the copy is in place and written down: only the note is left.
    "unmoved"   the store is in its place and no store is in the set-aside folder: nothing moved, or the folder
                was moved away since."""
    store = Path(store)
    marker = store / MOVING
    if not marker.exists():
        return "", None, None
    note = _one(marker) or {}
    name = Path(str(note.get("aside") or "")).name
    aside = store / SET_ASIDE / name if name else None
    kept = aside is not None and (aside / STORE_FILE).is_file()
    done = {**note["done"], "set_aside": str(aside)} if kept and isinstance(note.get("done"), dict) else None
    if not (store / STORE_FILE).exists():
        return ("back" if kept else "gone"), aside, done
    if not kept:
        return "unmoved", aside, done
    logged, before = _lines(store / RESTORES), note.get("lines")
    counted = type(before) is int and 0 <= before <= len(logged)
    since = logged[before:] if counted else logged[-1:]
    own = [line for line in since if done is not None and (line.get("at"), line.get("copy"), Path(str(
        line.get("set_aside") or "")).name) == (done.get("at"), done.get("copy"), name)]
    if own:
        return "written", aside, done
    if done is None or (store / ".restore.tmp").exists() or (counted and since):
        return "two", aside, done
    return "line", aside, done


def about_the_store_from_before(store: Path, layout: int) -> list[str]:
    """What is said, as lines for a person, where an earlier start was cut off and two stores stand (_cut_off):
    where the store from before is, how it is put back, and what waits meanwhile. Nothing where that is not so."""
    state, aside, _done = _cut_off(store)
    if state != "two" or aside is None:
        return []
    database = aside / STORE_FILE
    try:
        held = layout_of(database)
    except BackupError:
        held = None
    how = f"{program()} restore {quoted([str(database)])}, then restart the service"
    return ["An earlier start was cut off while it put a copy back, after it had set the store aside, and a store was "
            "put in this folder since, by a command or by another version of Chronicle. The store from before is "
            f"whole in {aside}.",
            (f"It holds layout {held}, from a newer version of Chronicle than this one, which is the one that can put "
             f"it back: with that version, {how}." if held is not None and held > layout else f"To put it back: {how}."),
            "The store in use is set aside first and nothing is deleted. This is said at each start until that is "
            "done, or that folder is moved away. Until then no other copy is put back, and no start goes back to an "
            "update's copy by itself."]


def about_the_copy_not_written_down(store: Path) -> list[str]:
    """What is said, as lines for a person, while a copy put back is not yet written down in restores.log, because
    the start that put it back was cut off or could not write that file (_cut_off, "line"): which copy is in the
    store's place, where the store it replaced is, and what waits meanwhile, as each start says it
    (_not_written_down). Nothing where that is not so."""
    state, aside, done = _cut_off(store)
    if state != "line" or done is None:
        return []
    return [f"The copy in the store's place, {done.get('copy')}, was put back at an earlier start and is not written "
            f"down in {Path(store) / RESTORES} yet: that start was cut off, or could not write that file. The store "
            f"it replaced is in {aside}.",
            "Each start writes that line if it can, and until it is written, no other copy is put back and no start "
            "goes back by itself. A copy asked for meanwhile is put back at the next start only if that start can "
            "write the line first, and is refused otherwise."]


def put_right(store: Path, layout: int) -> Path | None:
    """What a start does before anything else, where an earlier start was cut off while a copy took the store's
    place, by the process being killed or the power going: the note of that move is still there (MOVING), and
    _cut_off reads from it how the folder was left.

    Cut off before the copy was in the store's place, the store that was set aside goes back where it was, whole,
    and this start does the restore, or the going back, again from the beginning, keys and all. Cut off after, the
    copy is in place and only its line in restores.log is missing: it is written from the note, and where it cannot
    be, that is said and the note stays until a start can write it (_not_written_down). So the folder is not left
    without its store, and a start does not make a new, empty one in its place and run on it.

    One case is left to the person. Where the store was set aside and what stands in its place now is not what
    this move was putting there, there are two stores and no telling which is wanted. Nothing is moved, and it is
    said at every start, with where the first one is and how to put it back, until it is put back or its folder is
    moved away. Returns that folder then, and None otherwise: while it stands, no other copy is put back and no
    start goes back by itself (prepare), so the note is written over only by putting that store back, and is put
    back as it was where that fails, but where the store in use could not be moved back either (_two_again).

    Raises OSError where a store that was set aside cannot be moved back: the service then does not start on an
    empty folder. Where it has gone from its set-aside folder, the note stays for prepare to stop on."""
    store = Path(store)
    state, aside, done = _cut_off(store)
    if not state:
        return None
    marker, working = store / MOVING, store / ".restore.tmp"
    if state == "two":
        log.error("%s", " ".join(about_the_store_from_before(store, layout)))
        return aside
    if state == "gone":
        _leftovers(working)
        return None                         # the note stays: only a copy that is waiting can take the store's place
    if state == "back":
        try:
            _back_from(aside, store)
        except OSError as exc:
            log.error("an earlier start was cut off after it set the store aside, and the store could not be "
                      "moved back from %s (%s). Nothing was deleted: it is whole in that folder.", aside,
                      type(exc).__name__)
            raise
        log.warning("an earlier start was cut off while it put a copy back, after it had set the store aside. "
                    "The store is back in its place as it was, and this start begins again.")
        _leftovers(working)
    elif state == "line":
        try:
            _add_line(store / RESTORES, done)
        except OSError as exc:
            _not_written_down(store, done, exc)
            return None                     # the note stays, and the next start tries again
        log.warning("an earlier start put a copy back, %s, and was cut off, or could not write restores.log, "
                    "before it wrote that down. It is written down now. The store it replaced is in %s",
                    done.get("copy"), aside)
    elif state == "unmoved":
        _remove_if_empty(aside)             # cut off before anything moved: the store is as it was
        _leftovers(working)
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass
    return None


def _not_without_its_store(store: Path) -> None:
    """Stop a start in a folder whose store an earlier start set aside and was cut off, where that store has gone
    from its set-aside folder since and no copy has taken its place (_cut_off, "gone"). There was a store here a
    moment ago, so a new, empty one is not made in its place without a person saying so. Raises FileNotFoundError."""
    state, aside, _done = _cut_off(store)
    if state != "gone":
        return
    log.error("an earlier start was cut off after it set the store aside%s, and that store is not there now, so "
              "this folder has no store. This start does not make a new, empty one in its place. Put that folder "
              "back as it was and start again. To start on a new, empty store all the same, take the note of that "
              "move away first: %s", f" in {aside}" if aside is not None else "", Path(store) / MOVING)
    raise FileNotFoundError(str((aside or Path(store) / SET_ASIDE) / STORE_FILE))


def _same_file(one: Path, other: Path) -> bool:
    """Whether two paths name one file. False where either is not there."""
    try:
        return os.path.samefile(one, other)
    except (OSError, ValueError):
        return False


def _with_its_wal(database: Path) -> int:
    """How much room a database takes with the write-ahead log that sometimes sits beside it."""
    wal = database.with_name(f"{database.name}-wal")
    return database.stat().st_size + (wal.stat().st_size if wal.is_file() else 0)


def _already_done(store: Path, asked: Mapping[str, Any]) -> bool:
    """Whether the restore a note asks for was done already: a start put the copy back and could not take the note
    away, or was cut off before it could. restores.log says so in the restore's own line, wherever it is: a later
    start may have written another since, as for a going back. While that line cannot be written, the note of the
    move says so, with the copy in the store's place (_cut_off, "line"). Done again, the copy in place would be set
    aside in a second folder, and the note of the move written over with that one, so nothing would say any more
    where the store from before is. Known only by the ask's own id, which no other ask has, never by when it was
    asked for or the copy's name: two asks can share both. A note without an id is never taken for done."""
    ask = asked.get("ask")
    if not isinstance(ask, str) or not ask:
        return False
    if any(line.get("ask") == ask for line in _lines(store / RESTORES)):
        return True
    state, _aside, moving = _cut_off(store)
    return state == "line" and moving is not None and moving.get("ask") == ask


def _drop_note(marker: Path) -> None:
    """Take away the note that asked for a restore, once the restore is done. One that cannot be taken away is said
    in the log, and the next start knows from restores.log, or from the note of the move while that line cannot be
    written, that the restore was done and does not do it twice (_already_done)."""
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        log.error("the copy was put back, and the note that asked for it could not be removed (%s): the next start "
                  "sees that it was done and does not put it back twice. The note: %s", type(exc).__name__, marker)


def _open_grants(database: Path) -> set[str]:
    """The keys that ChatGPT and Claude connected with and that are still open in *database*, a store or a copy of
    one: its grants not revoked (oauth.py), by id. None in a file that cannot be read so, or in a layout from
    before there were any."""
    try:
        with closing(_read_only(database)) as conn:
            return {row[0] for row in conn.execute("SELECT id FROM oauth_grants WHERE revoked_at IS NULL")}
    except (sqlite3.Error, OSError, ValueError):
        return set()


def open_grants(database: Path) -> int:
    """How many keys of ChatGPT and Claude are still open in *database* (_open_grants)."""
    return len(_open_grants(database))


class _NotCarried(Exception):
    """The keys could not be carried into a copy. Its one argument is why, in the words above."""


def _key_columns(conn: sqlite3.Connection) -> dict[str, list[str]] | None:
    """Each key table's columns in a database, by name; None where one of the tables is not there."""
    found = {}
    for table in KEY_TABLES:
        columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
        if not columns:
            return None
        found[table] = columns
    return found


def keys_kept(present: Path, copy: Path) -> str | None:
    """Whether putting *copy* in the place of the store *present* can keep the keys: None when it can, and else
    why not, in words. Read and nothing more, so the command can say it before anything is done, and the start
    that puts the copy back asks the same thing the same way (_carry_keys). The keys can be kept where there is a
    store to take them from, it can be read, and it and the copy keep keys in the same tables with the same
    columns."""
    present, copy = Path(present), Path(copy)
    if not present.is_file():
        return NO_STORE
    try:
        with closing(_read_only(present)) as conn:
            mine = _key_columns(conn)
            if mine is not None:
                for table in KEY_TABLES:
                    conn.execute(f"SELECT count(*) FROM {table}").fetchone()
                conn.execute("SELECT count(*) FROM meta").fetchone()
    except (sqlite3.Error, OSError, ValueError):
        return STORE_NOT_READ
    if mine is None:
        return STORE_BEFORE_KEYS
    try:
        with closing(_read_only(copy)) as conn:
            theirs = _key_columns(conn)
    except (sqlite3.Error, OSError, ValueError):
        return ANOTHER_FORM                 # a copy that cannot be read is refused before this is asked
    if theirs is None:
        return COPY_BEFORE_KEYS
    same = all(sorted(theirs[table]) == sorted(mine[table]) for table in KEY_TABLES)
    if not same or any(not set(needed) <= set(mine[table]) for table, needed in _KEY_COLUMNS.items()):
        return ANOTHER_FORM
    return None


# What carrying the keys reads by name in each key table: the column a row is known by, and how a grant ends.
_KEY_COLUMNS = {"oauth_clients": ("id",), "oauth_grants": ("id", "revoked_at", "revoked_by"),
                "oauth_tokens": ("hash", "grant_id")}
# What carrying the keys takes out of the working file first, so that the keys of the store being replaced go in
# whole: the copy's own keys, and its two records of KEY_RECORDS. These are the only rows a restore removes. They
# go from the working file of a copy and never from a store in use, the copy itself keeps them, and nothing a
# person wrote is among them. Written out in full so that the test that lists every row Chronicle deletes
# (tests/test_nokeep.py) reads them here.
_COPYS_KEYS_OUT = ("DELETE FROM oauth_tokens", "DELETE FROM oauth_grants", "DELETE FROM oauth_clients",
                   "DELETE FROM meta WHERE key IN ('oauth_token_marks', 'oauth_idle_rule')")


def _only_in_copy(present: Path, copy: Path) -> int:
    """How many keys are open in *copy* that the store *present* holds nothing of, open or ended. None in a file
    that cannot be read so."""
    try:
        with closing(_read_only(present)) as conn:
            known = {row[0] for row in conn.execute("SELECT id FROM oauth_grants")}
    except (sqlite3.Error, OSError, ValueError):
        return 0
    return len(_open_grants(copy) - known)


def _carry_keys(present: Path, working: Path, now: datetime) -> tuple[int, int]:
    """Put the keys of the store *present* into *working*, the working file of a copy about to take its place, in
    the place of the copy's own. Returns how many of them are open, and how many keys only the copy held and were
    ended.

    Keys are not part of what a restore puts back. A copy holds them as they stood when it was made: one ended since
    would be open again, one approved since would be gone, and a refresh token used since would work a second time.
    So the three key tables come from the store being replaced, whole, with what the service keeps of its tokens
    and of its idle rule. Ended keys stay ended, working keys keep working, and the check of the tokens at the next
    start still runs against the record of this store, never against the copy's.

    A key that only the copy holds cannot be carried: the store being replaced knows nothing of it, as when that
    store was started fresh after the one the copy came from was lost. Such a key ends, as one a restore cannot keep
    (BY_RESTORE), and stays in the store with its connector's registration, so the connector is told why and asks
    to connect again. It opened nothing before the restore either.

    All of it is one transaction in the working file: the copy itself stays as it was made. Raises _NotCarried,
    with the working file as it was."""
    from .store import iso

    why = keys_kept(present, working)
    if why is not None:
        raise _NotCarried(why)
    try:
        with closing(_read_only(present)) as source:
            columns = _key_columns(source) or {}
            rows = {table: source.execute(f"SELECT {', '.join(columns[table])} FROM {table}").fetchall()
                    for table in KEY_TABLES}
            records = source.execute(
                f"SELECT key, value FROM meta WHERE key IN ({', '.join('?' * len(KEY_RECORDS))})",
                KEY_RECORDS).fetchall()
    except (sqlite3.Error, OSError, ValueError, KeyError):
        raise _NotCarried(STORE_NOT_READ) from None
    at = {table: {name: columns[table].index(name) for name in names} for table, names in _KEY_COLUMNS.items()}
    known = {table: {row[at[table][_KEY_COLUMNS[table][0]]] for row in rows[table]} for table in KEY_TABLES}
    try:
        with closing(sqlite3.connect(f"{Path(working).resolve().as_uri()}?mode=rw", uri=True, timeout=30.0)) as conn:
            with conn:
                theirs = {table: conn.execute(f"SELECT {', '.join(columns[table])} FROM {table}").fetchall()
                          for table in KEY_TABLES}
                grant = at["oauth_grants"]
                only, ended = [], 0
                for row in theirs["oauth_grants"]:
                    if row[grant["id"]] in known["oauth_grants"]:
                        continue
                    row = list(row)
                    if row[grant["revoked_at"]] is None:
                        row[grant["revoked_at"]], row[grant["revoked_by"]] = iso(now), BY_RESTORE
                        ended += 1
                    only.append(tuple(row))
                theirs_only = {row[grant["id"]] for row in only}
                token = at["oauth_tokens"]
                rows["oauth_clients"] += [row for row in theirs["oauth_clients"]
                                          if row[at["oauth_clients"]["id"]] not in known["oauth_clients"]]
                rows["oauth_grants"] += only
                rows["oauth_tokens"] += [row for row in theirs["oauth_tokens"] if row[token["grant_id"]] in theirs_only
                                         and row[token["hash"]] not in known["oauth_tokens"]]
                for statement in _COPYS_KEYS_OUT:
                    conn.execute(statement)
                for table in KEY_TABLES:
                    names = columns[table]
                    conn.executemany(f"INSERT INTO {table} ({', '.join(names)}) VALUES "
                                     f"({', '.join('?' * len(names))})", rows[table])
                conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)", records)
            kept = conn.execute("SELECT count(*) FROM oauth_grants WHERE revoked_at IS NULL").fetchone()[0]
            return kept, ended
    except (sqlite3.Error, OSError, ValueError):
        raise _NotCarried(NOT_WRITTEN) from None


def _end_grants(database: Path, now: datetime) -> int:
    """Revoke every grant still open in *database*, the working file of a copy about to be put back, and return
    how many. The mark is the one oauth.py's own revocations leave, with restore for who did it. This is what a
    restore does where it cannot carry the keys over from the store it replaces (_carry_keys).

    A copy holds the grants as they stood when it was made. One revoked since would be open again, and so would the
    key of a connector a changed token had shut out, where the copy is from before the change and keeps no marks of
    the tokens to tell by. So such a restore ends them all, in the working file, before it takes the store's place:
    the store never stands there with one open. Each connector then asks to connect again, and the person pastes the
    token once in each. The static tokens are the service's settings, not the store's, and a restore leaves them
    as they are. A layout from before there were grants has none to end. Raises sqlite3.Error."""
    from .store import iso

    with closing(sqlite3.connect(f"{Path(database).resolve().as_uri()}?mode=rw", uri=True, timeout=30.0)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'oauth_grants'").fetchone() is None:
            return 0
        with conn:
            return conn.execute("UPDATE oauth_grants SET revoked_at = ?, revoked_by = ? WHERE revoked_at IS NULL",
                                (iso(now), BY_RESTORE)).rowcount


def apply_pending_restore(store: Path, layout: int, now: datetime | None = None, *,
                          only: Path | None = None) -> dict[str, Any] | None:
    """What a service does first of all when it starts, before it opens its store: put back the copy a person
    asked for with chronicle restore, if one is waiting. The copy is read through SQLite, so what it holds in a
    write-ahead log beside it comes too, and checked again. The keys that ChatGPT and Claude hold are carried over
    from the present store before the copy takes its place (_carry_keys); where they cannot be, every key the copy
    holds is ended there (_end_grants), and the reason is kept. The present store is set aside in a folder of its own,
    never deleted. A copy that cannot be used is refused, the reason is written down, and the store stays exactly
    as it is. Every copy is refused so while the one put back before is not yet written down (_put_back). Once
    the copy is in the store's place the restore is done, and said to be, even when the note that asked for it
    cannot be taken away: a later start knows it from restores.log, or from the note of the move
    while that line cannot be written, and does not do it twice. Returns what was done, or None when nothing was
    waiting, the restore was refused, or it was done before.

    *only* is the folder of a store from before, where an earlier start was cut off and two stores stand
    (put_right). Then the one copy that is put back is that store itself. Any other waits, and it is said: put
    back now, it would write over the note that says where that store is. Where putting that store back fails,
    that note is put back as it was, but where the store in use could not be moved back either (_two_again)."""
    store = Path(store)
    marker = store / PENDING
    if not marker.exists():
        return None
    now = now or datetime.now(timezone.utc)
    asked = _one(marker) or {}
    if _already_done(store, asked):
        _drop_note(marker)                  # put back at an earlier start, which could not take the note away
        return None
    if only is not None and not _same_file(Path(str(asked.get("copy") or "")), only / STORE_FILE):
        log.error("a copy is waiting to be put back, %s. It waits while the store from before is in %s: it is put "
                  "back at the first start after that store is put back, or its folder is moved away.",
                  Path(str(asked.get("copy") or "")).name, only)
        return None
    try:
        named = asked.get("copy")
        if not isinstance(named, str) or not named:
            raise BackupError("the note that asked for a restore names no copy")
        copy = Path(named)
        done, keys = _put_back(store, copy, layout, now, {"ask": asked.get("ask"), "asked_at": asked.get("asked_at")})
    except (BackupError, OSError) as exc:
        why = str(exc) if isinstance(exc, BackupError) else f"the files could not be moved: {type(exc).__name__}"
        try:
            _write_private(store / REFUSED, json.dumps({"copy": str(asked.get("copy") or ""), "refused_at": _when(now),
                                                         "why": why}, sort_keys=True) + "\n")
            marker.unlink(missing_ok=True)
        except OSError:
            pass
        log.error("the restore that was asked for was not done, and the store is as it was: %s", why)
        return None
    # The copy is in the store's place: that is what was done, whatever becomes of the note that asked for it.
    _written_down(store, done)
    _drop_note(marker)
    log.info("a copy was put back: %s. The store it replaced is in %s", copy.name, done["set_aside"] or "no folder: "
             "there was none")
    _say_keys(*keys)
    return done


def _put_back(store: Path, copy: Path, layout: int, now: datetime,
              about: Mapping[str, Any] | None = None) -> tuple[dict[str, Any], tuple[int | str, int, int]]:
    """Put *copy* in the place of the store in the folder *store*: checked, read through SQLite into a working
    file, the keys settled in that file (_keys_into), the present store set aside whole, and then the one move.
    Returns what was done, as its line in restores.log has it, with *about* in it, what the caller knows of why;
    and what became of the keys (for _say_keys). Raises BackupError or OSError with the store as it was and no
    working file left, but where two stores stood, below, and where the store could not be moved back from its
    set-aside folder: the note of the move then stays, and says where it is. Between the store's move and the
    copy's, the note of the move says what is being done, so a start cut off there is put right by the next
    (put_right); the caller takes it away (_written_down).

    Refused before anything is done where the note of an earlier move still stands with its copy in place and its
    line in restores.log not written (_cut_off, "line"): that note is then the only record of where the store from
    before is, and putting this copy back would write this one's note over it. A restore is then refused with that
    reason, and a going back does not go back.

    Where two stores stand (_cut_off, "two"), the copy is the store from before (apply_pending_restore), and this
    move's note takes the place of the earlier one, the only record of where that store is, until it is back.
    Where it fails, the earlier note is put back, and the folder is left with two stores as it was, so each start
    still says so, but where the store in use could not be moved back either (_two_again)."""
    state, earlier, standing = _cut_off(store)
    if state == "line":
        raise BackupError(f"the copy put back before, {(standing or {}).get('copy')}, is not yet written down in "
                          f"{Path(store) / RESTORES}, which could not be written. The store it replaced is in "
                          f"{earlier}, and no other copy is put back until that line is written")
    marker, temporary = store / MOVING, store / ".restore.tmp"
    before = marker.read_bytes() if state == "two" and earlier is not None else None
    marked = before is not None and temporary.exists()     # the working file a cut-off start left: it shows the two
    try:
        held = check_copy(copy, layout)
        if free_room(store) < _with_its_wal(copy) + ROOM_TO_SPARE:
            raise BackupError(f"there is not room on the disk to put {copy.name} back beside the store it replaces")
        try:                                # through SQLite: what the copy holds in its write-ahead log comes too
            _write_checked(copy, "ro", temporary, f"{copy.name} did not come through whole, so it is not put back")
        except sqlite3.Error as exc:
            raise BackupError(f"{copy.name} could not be read as a store: {type(exc).__name__}") from None
        keys = _keys_into(store / STORE_FILE, temporary, copy.name, now)
        done = {**dict(about or {}), "at": _when(now), "copy": copy.name, "layout": held, **_keys_done(*keys)}
        aside, moved = _set_aside(store, _stamp(now), done)
        try:
            os.replace(temporary, store / STORE_FILE)
        except OSError:
            if aside is not None:           # the store goes back where it was: never left without one
                _back_from(aside, store)
            raise
    except (BackupError, OSError):
        if before is not None and earlier is not None:
            _two_again(store, before, marked, earlier)
        if not marked:
            _leftovers(temporary)
        raise
    return {**done, "set_aside": str(aside) if moved else None}, keys


def _two_again(store: Path, note: bytes, marked: bool, aside: Path) -> None:
    """Leave the folder with two stores as it was (_cut_off, "two") where putting the store from before back, from
    *aside*, failed. *note*, the note of the earlier move as it was read, is put back wherever the store in use is
    back in its place, whether this move's own note went with it (_back_from) or still stands. Where *marked*, the
    working file the cut-off start left, which is what shows the two, stays, or is made again, empty, where this
    attempt took it away. So each start still says where that store is, and no other copy is put back meanwhile
    (put_right). Where the store in use could not be moved back, this move's own note stays, as it says where that
    store is, and the log says where the store from before is, as nothing else says so from then on. Where the note
    or the working file cannot be put back, that is said too, with where the store from before is and how to put it
    back."""
    store = Path(store)
    marker, temporary = store / MOVING, store / ".restore.tmp"
    how = (f"It is whole in {aside}. To put it back: {program()} restore {quoted([str(aside / STORE_FILE)])}, then "
           "restart the service.")
    try:
        current = marker.read_bytes() if marker.exists() else None
        if current != note and (current is None or (store / STORE_FILE).exists()):
            private.replace(marker, note)   # the store in use is back in its place: this move's note is spent
        elif current != note:
            log.error("the store from before was not put back, and the store in use could not be moved back from its "
                      "set-aside folder either. The note of this move says where that is, and nothing else will say "
                      "where the store from before is. %s", how)
    except OSError as exc:
        log.error("the store from before was not put back, and the note that says where it is could not be put back "
                  "as it was (%s), so no later start says where it is. %s", type(exc).__name__, how)
        return
    if marked and not os.path.exists(temporary):
        try:
            private.replace(temporary, b"")     # with private's waits, where another program holds that name a moment
        except OSError as exc:
            log.error("the store from before was not put back, and the file that shows two stores stand could not be "
                      "made again (%s), so the next start may write down the restore that was cut off as if it were "
                      "done, and stop saying where the store from before is. %s", type(exc).__name__, how)


def _keys_into(present: Path, working: Path, name: str, now: datetime) -> tuple[int | str, int, int]:
    """Settle the keys in *working*, the working file of the copy *name*, before it takes the place of the store
    *present*: carried over from that store, or, where they cannot be, every one the copy holds ended. Returns
    how many open keys were kept, or else why none could be, in words; how many the copy held open and were
    ended; and, where none could be kept, how many the present store holds open that the copy does not. Those last
    go with the store that is set aside and open nothing afterwards either, so they are counted, and said. Raises
    BackupError where the keys could be neither carried nor ended: the copy is then not put back."""
    try:
        return (*_carry_keys(present, working, now), 0)
    except _NotCarried as exc:
        why = str(exc)
    in_copy = _open_grants(working)
    try:                                    # in the working file: the copy itself stays as it was made
        ended = _end_grants(working, now)
    except sqlite3.Error as exc:
        raise BackupError(f"the keys that ChatGPT and Claude hold in {name} could not be ended "
                          f"({type(exc).__name__}), so it is not put back") from None
    return why, ended, len(_open_grants(present) - in_copy)


def _keys_done(kept: int | str, ended: int, gone: int) -> dict[str, Any]:
    """What a restore did with the keys, for its line in restores.log."""
    if isinstance(kept, int):
        return {"keys": "kept", "grants_kept": kept, "grants_ended": ended, "grants_set_aside": 0}
    return {"keys": "ended", "keys_why": kept, "grants_kept": 0, "grants_ended": ended, "grants_set_aside": gone}


def _say_keys(kept: int | str, ended: int, gone: int) -> None:
    """The same, in the log. Where the keys were kept: quietly, with a warning for any that only the copy held,
    which end. Where they could not be kept: a warning where any ended, or where the store the copy replaced could
    not be read, since nobody can say that store held no key, with what to do about a connector added after the copy
    was made (ADDED_AFTER)."""
    if isinstance(kept, int):
        if kept:
            log.info("the keys that ChatGPT and Claude hold were kept: %d open. A restore puts back the journal and "
                     "the memories, not the keys.", kept)
        if ended:
            log.warning("the copy held %d key(s) that the store it replaced does not know. They could not be kept, so "
                        "they are ended. Each of their connectors asks to connect again, with the token.", ended)
        return
    if ended or gone:
        log.warning("the keys could not be kept: %s. Putting the copy back ended %d key(s) that ChatGPT or Claude "
                    "held: %d open in the copy, and %d in the store it replaced that the copy does not hold. Each "
                    "connector asks to connect again, with the token. %s", kept, ended + gone, ended, gone, ADDED_AFTER)
    elif kept == STORE_NOT_READ:            # none was ended, but the keys of the store it replaced open nothing now
        log.warning("the keys could not be kept: %s. Each connector asks to connect again, with the token. %s", kept,
                    ADDED_AFTER)


NOT_WRITTEN_DOWN = "nothing here says which copy that update made first"
NO_COPY_MADE = "that update made no copy first"


def _copy_to_go_back_to(store: Path, layout: int) -> tuple[Path | None, str]:
    """The copy an older version goes back to, or else why there is none, in words: the copy made first by the
    update that last took this store past *layout*, the newest layout this code knows. Which copy that is, the
    update wrote down as it made it (_note_update). It is that copy or none: not a copy an earlier update left,
    which holds less, not one the update never made, and not one that has gone or cannot be read."""
    for entry in reversed(_lines(store / UPDATES)):
        start, end = entry.get("from"), entry.get("to")
        if type(start) is not int or type(end) is not int or not start <= layout < end:
            continue
        named = entry.get("copy")
        if named is None:
            return None, NO_COPY_MADE
        if not isinstance(named, str) or _BEFORE.fullmatch(named) is None:
            return None, NOT_WRITTEN_DOWN
        made = folder(store) / named
        if not made.is_file():
            return None, f"the copy that update made first, {named}, is not in {folder(store)}"
        try:
            check_copy(made, layout)
        except BackupError as exc:
            return None, f"the copy that update made first cannot be used: {exc}"
        return made, ""
    return None, NOT_WRITTEN_DOWN


def go_back(store: Path, layout: int, now: datetime | None = None) -> dict[str, Any] | None:
    """What a service does as it starts on a store of a newer layout than *layout*, the newest this code knows:
    it goes back by itself. The copy the update made before it changed the layout is put back (_put_back), and the
    newer store is set aside whole, so what was written since the update is in the set-aside folder and nothing
    is deleted. The keys carry over from the newer store where it keeps them as the copy does, and end where it
    does not (_keys_into). It is written down in restores.log, with the layout gone back from, and said loudly.

    Returns what was done. None where there is nothing to go back from, where the update made no copy or its copy
    cannot be used (_copy_to_go_back_to), or where it could not be put back, as while a copy put back before is not
    yet written down in restores.log (_put_back): the store is then as it was, and it is the store's own to refuse,
    as it always was. A second start finds the older layout and does nothing more."""
    store = Path(store)
    database = store / STORE_FILE
    if not database.exists():
        return None
    try:
        held = layout_of(database)
    except BackupError:
        return None                         # a store that cannot be read is the store's own to refuse, as before
    if held is None or held <= layout:
        return None
    copy, why = _copy_to_go_back_to(store, layout)
    if copy is None:
        log.error("this store holds layout %d, from a newer version of Chronicle: this version knows layouts up to %d. "
                  "It does not go back by itself: %s. The store is left as it is.", held, layout, why)
        return None
    now = now or datetime.now(timezone.utc)
    try:
        done, keys = _put_back(store, copy, layout, now, {WENT_BACK: held})
    except (BackupError, OSError) as exc:
        why = str(exc) if isinstance(exc, BackupError) else f"the files could not be moved: {type(exc).__name__}"
        log.error("this store holds layout %d, from a newer version of Chronicle, and the copy the update made, %s, "
                  "could not be put back: %s. The store is left as it is.", held, copy.name, why)
        return None
    _written_down(store, done)
    log.warning("This store is from a newer version of Chronicle: it holds layout %d, and this version knows layouts "
                "up to %d. The copy the update made, %s, is put back. The newer store is set aside in %s and nothing "
                "is deleted. What was written since the update is there, not here.", held, layout, copy.name,
                done["set_aside"])
    _say_keys(*keys)
    return done


def newer_store_set_aside(store: Path, layout: int) -> dict[str, Any] | None:
    """The store an older version set aside when it went back (go_back), for the version that can read it: its
    file, when it was set aside, and the copy that was put back in its place. None where the last thing written in
    restores.log is not a going back, where that store is no longer in its folder, or where this code cannot read
    its layout either. So it is found from the first start of the newer version until a copy is put back, or the
    folder is moved away."""
    store = Path(store)
    done = _lines(store / RESTORES)
    last = done[-1] if done else {}
    aside = last.get("set_aside")
    if not isinstance(last.get(WENT_BACK), int) or not isinstance(aside, str) or not aside:
        return None
    database = store / SET_ASIDE / Path(aside).name / STORE_FILE
    try:
        held = layout_of(database) if database.is_file() else None
    except BackupError:
        return None
    if held is None or held > layout:
        return None
    return {"store": database, "at": last.get("at"), "copy": last.get("copy"), "layout": held}


def about_the_newer_store(store: Path, layout: int) -> list[str]:
    """What is said, as lines for a person, of a store an older version set aside (newer_store_set_aside): where
    it is, what it holds, and how to get it back. Nothing where there is none."""
    found = newer_store_set_aside(store, layout)
    if found is None:
        return []
    return [f"An older version of Chronicle was started on this store on {found['at']}. It put back the copy the "
            f"update had made, {found['copy']}, and set the store aside as it was. What was written between the "
            f"update and that start is in {found['store']}, and not in the store in use.",
            f"To get it back: {program()} restore {quoted([str(found['store'])])}, then restart the service. The "
            "store in use is set aside first and nothing is deleted. The two are not joined: what was written since "
            "the older version started stays in the set-aside folder."]


SAID_AT_EACH_START = "This is said at each start until a copy is put back, or that folder is moved away."


def prepare(store: Path, layout: int, *, copy_first: bool = True) -> None:
    """Everything a service does before it opens its store, however it was started: put right a start that was
    cut off while a copy took the store's place, put back a copy a person asked for, go back to the copy an update
    made where the store is of a newer layout than this code knows, then make the copy that goes before a layout
    change, or write down that none is made, and say it where an older version set a store aside. Where the cut off
    left two stores, the only copy put back is the store from before, and nothing goes back by itself, and while
    the note of a copy put back stands because its line could not be written in restores.log, no copy is put back
    at all (_put_back). Raises
    BackupError when the copy before a layout change is due and cannot be made, and OSError where a store that
    was set aside cannot be moved back, or has gone and left the folder without one (put_right)."""
    store = Path(store)
    if not store.is_dir():
        return
    from_before = put_right(store, layout)
    apply_pending_restore(store, layout, only=from_before)
    if from_before is None:
        _not_without_its_store(store)
        go_back(store, layout)
    if copy_first:
        copy_before_layout_change(store, layout)
    else:
        note_update_without_copy(store, layout)
    said = about_the_newer_store(store, layout)
    if said:
        log.warning("%s", " ".join([*said, SAID_AT_EACH_START]))


# ---------------------------------------------------------------------- a copy to hand to a caller

_WORKING = ".chronicle-download-"


def _sweep_downloads(store: Path, now: float | None = None) -> None:
    """Take away the working files of downloads that ended without being cleared up."""
    import time

    cutoff = (time.time() if now is None else now) - STALE_DOWNLOAD_SECONDS
    for where in (folder(store), Path(tempfile.gettempdir())):
        if not where.is_dir():
            continue
        for left in where.glob(f"{_WORKING}*"):
            try:
                if left.stat().st_mtime < cutoff:
                    left.unlink()
            except OSError:
                continue


def make_download(store: Path) -> Path:
    """A fresh, checked copy of the store in a working file, to hand to a caller and then take away with
    drop_download. It is made on the store's own disk, or where the system keeps temporary files when there is
    no room there. Raises BackupError when it cannot be made anywhere."""
    store = Path(store)
    if not (store / STORE_FILE).exists():
        raise BackupError(f"there is no store to copy at {store / STORE_FILE}")
    _sweep_downloads(store)
    refused: BackupError | None = None
    for where in (folder(store), Path(tempfile.gettempdir())):
        temporary = where / f"{_WORKING}{secrets.token_hex(8)}.tmp"
        try:
            where.mkdir(mode=0o700, exist_ok=True)
            _room_for_a_copy(store, where)
            _copy_checked(store, temporary)
            return temporary
        except BackupError as exc:
            _leftovers(temporary)
            refused = exc
        except (OSError, sqlite3.Error) as exc:
            _leftovers(temporary)
            refused = BackupError(f"the store could not be copied: {type(exc).__name__}")
    raise refused or BackupError("the store could not be copied")


def drop_download(working: Path) -> None:
    """Take a download's working file away, when it is still there. Never raises."""
    try:
        _leftovers(Path(working))
    except OSError:
        pass                                # a file still open on Windows: the next download sweeps it away


def open_download(store: Path) -> tuple[BinaryIO, int, Path]:
    """A fresh, checked copy of the store, open for reading, with its size and its working file. Where the system
    allows it, the working file is taken out of its folder at once: the open copy is read all the same, and its room
    comes back when it is closed, however the download ends. Raises BackupError."""
    working = make_download(store)
    try:
        handle = open(working, "rb")
    except OSError as exc:
        drop_download(working)
        raise BackupError(f"the copy could not be opened: {type(exc).__name__}") from None
    size = os.fstat(handle.fileno()).st_size
    try:
        working.unlink()
    except OSError:
        pass                                # Windows keeps an open file in its folder: close_download takes it away
    return handle, size, working


def close_download(handle: BinaryIO, working: Path) -> None:
    """Close a download's copy and take its working file away. Safe to call more than once."""
    handle.close()
    drop_download(working)


def note_download(store: Path, size: int, now: datetime | None = None) -> dict[str, Any]:
    """Write down that a copy was handed to a caller: when, and how big. Nothing else is kept: behind a hosting
    service, the address a request seems to come from is that service's own front door."""
    entry = {"at": _when(now or datetime.now(timezone.utc)), "bytes": int(size)}
    _add_line(Path(store) / DOWNLOADS, entry)
    log.info("a copy of the store was handed to a caller: %d bytes", entry["bytes"])
    return entry


def downloads(store: Path) -> dict[str, Any]:
    """How many copies were handed out, and the last one."""
    found = _lines(Path(store) / DOWNLOADS)
    return {"count": len(found), "last": found[-1] if found else None}


def health(store: Path, policy: str | None = None, keeper: "Keeper | None" = None) -> dict[str, Any]:
    """What /health says about the copies: how many there are of each kind, how they are made when the service
    was told, why the last one was not made when it was not, how full the disk is, and where restores stand."""
    store = Path(store)
    found = summary(store)
    out: dict[str, Any] = {"daily": found["own"], "asked": found["asked"], "before_layout_change": found["before"],
                           "bytes": found["bytes"], "newest": found["newest"]}
    if policy is not None:
        out["policy"] = policy
    if keeper is not None:
        out["failed"] = keeper.failed
    try:
        disk = shutil.disk_usage(store)
        out["disk"] = {"total_bytes": disk.total, "free_bytes": disk.free,
                       "percent_used": round(100 * (disk.total - disk.free) / disk.total) if disk.total else 0}
    except OSError:
        out["disk"] = None
    out["restore"] = restore_state(store)
    return out


def _size(count: int) -> str:
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if count >= step:
            return f"{count / step:.1f} {unit}"
    return f"{count} bytes"


def in_words(store: Path, policy: str) -> str:
    """One line for a person: how backups are made here, and what there is."""
    found = summary(store)
    total = found["own"] + found["asked"] + found["before"]
    have = (f"{total} {'copy' if total == 1 else 'copies'}, {_size(found['bytes'])}, the newest {found['newest']}"
            if total else "none yet")
    return f"{policy_in_words(policy)} ({have})"


def cmd_backup(args: argparse.Namespace) -> int:
    from . import local

    store = local.store_folder(args)
    try:
        made = make(store, asked_name(datetime.now(timezone.utc)))
    except BackupError as exc:
        raise local.LocalError(str(exc)) from None
    print(f"A copy of the store was made: {made} ({_size(made.stat().st_size)}).")
    print("It is yours to keep: Chronicle never removes a copy you asked for.")
    return 0


def _waiting(state: Mapping[str, Any]) -> list[str]:
    """Where restores stand, as lines for a person."""
    said = []
    pending, refused, last = state.get("pending"), state.get("refused"), state.get("last")
    if pending:
        said.append(f"Waiting to be put back at the next start: {Path(str(pending.get('copy') or '')).name}")
    if refused:
        said.append(f"The last restore asked for was not done ({refused.get('refused_at')}): {refused.get('why')}")
    if last:
        said.append(f"The last copy put back: {last.get('copy')}, on {last.get('at')}"
                    + (f". The store it replaced is in {last['set_aside']}" if last.get("set_aside") else ""))
        if isinstance(last.get(WENT_BACK), int):
            said.append(f"That was a start that found a store of a newer layout, {last[WENT_BACK]}, and went back "
                        "by itself to the copy the update had made.")
        ended = sum(n for n in (last.get("grants_ended"), last.get("grants_set_aside")) if isinstance(n, int))
        kept, why = last.get("grants_kept"), last.get("keys_why")
        if last.get("keys") == "kept":
            if isinstance(kept, int) and kept > 0:
                said.append(f"The {kept} key(s) that ChatGPT or Claude held were kept.")
            if ended > 0:
                said.append(f"It ended {ended} key(s) that only the copy held: each asks to connect again, with the "
                            "token.")
        elif ended > 0:
            said.append((f"The keys could not be kept: {why}. " if isinstance(why, str) and why else "")
                        + f"It ended {ended} key(s) that ChatGPT or Claude held: each asks to connect again, with the "
                        f"token. {ADDED_AFTER}")
        elif why == STORE_NOT_READ:         # none was ended, but the keys of the store it replaced open nothing now
            said.append(f"The keys could not be kept: {why}. Each connector asks to connect again, with the token. "
                        f"{ADDED_AFTER}")
    return said


KEYS_KEPT = ("The keys that ChatGPT and Claude hold are kept. A restore puts back the journal and the memories, not "
             "the keys.")
# Where the keys cannot be kept, the store that goes in holds the copy's connectors and no other. One added since the
# copy was made is unknown to it, so the token cannot connect it: Chronicle's page answers it with unknown client_id.
ADDED_AFTER = ("If Chronicle's page says \"unknown client_id\" instead of asking for the token, the copy does not know "
               "that connector, since it was added after the copy was made: remove it in ChatGPT or Claude and add it "
               "again.")
KEYS_END = ("Putting this copy back ends every key that ChatGPT or Claude holds. Each connector asks to connect again, "
            f"and you paste the token once in each. {ADDED_AFTER}")
ONLY_THE_COPYS = ("The copy holds {count} key(s) that the store it replaces does not know. Those cannot be kept, so "
                  "they end. Each of their connectors asks to connect again, and you paste the token once in each.")


def about_the_keys(store: Path, copy: Path) -> str | None:
    """What chronicle restore says of the keys before the copy is put back: that they are kept, with how many
    only the copy holds and so end; or that they cannot be kept, why, that every one ends, and that a connector
    added after the copy was made is removed and added again. None where no connector holds a key, here or in the
    copy, and the store could be read to know it."""
    present = Path(store) / STORE_FILE
    why = keys_kept(present, copy)
    if why is None:
        only = _only_in_copy(present, copy)
        said = ([KEYS_KEPT] if open_grants(present) else []) + ([ONLY_THE_COPYS.format(count=only)] if only else [])
        return " ".join(said) or None
    if why == STORE_NOT_READ or open_grants(copy) or open_grants(present):
        return f"The keys cannot be kept: {why}. {KEYS_END}"
    return None


def how_to_restart(env: Mapping[str, str]) -> str:
    """How the service is restarted, for where this command runs. Inside a Fly.io machine it is Fly.io's own tool,
    on the person's own computer, with the app's name: Fly.io has no page with a restart on it. The
    name is the one Fly.io gave the machine, and is printed only when it has an app name's shape."""
    from . import cloud
    from .place import FLY_APP

    if cloud.hosting_service(env) == "fly":
        app = (env.get("FLY_APP_NAME") or "").strip()
        return ("This is a Fly.io machine, so on your own computer: fly apps restart "
                + (app if FLY_APP.fullmatch(app) else "NAME, with your app's name for NAME"))
    return (f"On your own computer: {program()} local stop, then {program()} local start. In a cloud account: restart "
            "the service from the hosting service's own page.")


def _to_finish(env: Mapping[str, str]) -> str:
    """What a restore says last: that a restart finishes it, and how (how_to_restart)."""
    return "To finish, restart the service. " + how_to_restart(env)


def cmd_restore(args: argparse.Namespace) -> int:
    from . import local
    from .store import SCHEMA_VERSION

    store = local.store_folder(args)
    if args.cancel:
        print("The restore was called off: the store stays as it is." if cancel_restore(store)
              else "No restore was waiting.")
        return 0
    if args.list or not args.copy:
        found = copies(store)
        if not found:
            print(f"There are no copies in {folder(store)} yet. To make one now: {program()} backup")
        else:
            print(f"The copies in {folder(store)}, the newest first:")
            for item in found:
                print(f"  {item['name']:<54}{item['kind']:<26}{_size(item['bytes'])}")
            print(f"To put one back, name it: {program()} restore NAME")
        for line in [*_waiting(restore_state(store)), *about_the_newer_store(store, SCHEMA_VERSION),
                     *about_the_store_from_before(store, SCHEMA_VERSION), *about_the_copy_not_written_down(store)]:
            print(line)
        return 0
    try:
        copy = ask_restore(store, args.copy, SCHEMA_VERSION)
    except BackupError as exc:
        raise local.LocalError(str(exc)) from None
    print(f"The copy to put back: {copy} ({_size(copy.stat().st_size)}).")
    state, from_before, _done = _cut_off(store)
    if state == "two" and from_before is not None and not _same_file(copy, from_before / STORE_FILE):
        for line in about_the_store_from_before(store, SCHEMA_VERSION):
            print(line)
        print(f"So the copy you named waits. To call it off: {program()} restore --cancel")
        return 0
    if state == "line":                     # it goes in only at a start that can write down the copy before
        for line in about_the_copy_not_written_down(store):
            print(line)
        print(f"If the copy you named is put back, the store as it is then is set aside first, in {store / SET_ASIDE}, "
              "and nothing is deleted.")
    else:
        print(f"The service puts it back the next time it starts. The store as it is now is set aside first, in "
              f"{store / SET_ASIDE}, and nothing is deleted.")
    keys = about_the_keys(store, copy)      # said only where a connector holds a key, and before anything is done
    if keys:
        print(keys)
    print(_to_finish(os.environ))
    print(f"To call it off before then: {program()} restore --cancel")
    return 0


def add_parsers(sub: Any) -> None:
    """chronicle backup and chronicle restore, on the command line's subparsers."""
    where = "the store folder; default CHRONICLE_STORE_PATH, else .chronicle in your home folder"
    p = sub.add_parser("backup", help="make a copy of the store now, in the backups folder beside it",
                       description="Make a whole, checked copy of the store now, in the backups folder beside it. "
                                   "It works while the service is running.")
    p.add_argument("--store", help=where)
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("restore", help="name a copy of the store to put back the next time the service starts",
                       description="Name a copy to put back. The service puts it back the next time it starts: the "
                                   "present store is set aside first, and nothing is deleted. With no copy named, "
                                   "it lists the copies there are.")
    p.add_argument("copy", nargs="?", help="a copy's name in the backups folder, or the path of a copy anywhere")
    p.add_argument("--list", action="store_true", help="list the copies there are, and where restores stand")
    p.add_argument("--cancel", action="store_true", help="call off a restore that was asked for and not done yet")
    p.add_argument("--store", help=where)
    p.set_defaults(func=cmd_restore)
