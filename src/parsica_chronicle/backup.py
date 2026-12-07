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
                                    deleted. A store is never swapped under a running service.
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

log = logging.getLogger("parsica_chronicle.backup")

FOLDER = "backups"
STORE_FILE = "chronicle.db"
POLICIES = settings.LOCAL_BACKUPS    # rolling, all, manual
DEFAULT_POLICY = "rolling"          # what setup offers first, and uses when no one is there to ask
DAYS_KEPT = 7
WEEKS_KEPT = 4
CHECK_EVERY = 3600.0                # seconds between a local service's looks at whether today's copy is there
IN_WORDS = {
    "rolling": f"a copy a day; the {DAYS_KEPT} newest are kept, and one a week for the {WEEKS_KEPT} weeks before them",
    "all": "a copy a day; every copy is kept",
    "manual": "only when you ask: chronicle backup",
}

_DAILY = re.compile(r"chronicle-(\d{4})-(\d{2})-(\d{2})\.db")
_ASKED = re.compile(r"chronicle-\d{4}-\d{2}-\d{2}T\d{6}Z-asked\.db")
_BEFORE = re.compile(r"chronicle-\d{4}-\d{2}-\d{2}T\d{6}Z-before-layout-(\d+)\.db")

SET_ASIDE = "set-aside"                 # in the store folder: where a restore puts the store it replaces
PENDING = "restore-pending.json"        # in the store folder: the copy a person asked to have put back
REFUSED = "restore-refused.json"        # the last restore that was asked for and not done, with the reason
RESTORES = "restores.log"               # one line for each restore that was done
DOWNLOADS = "downloads.log"             # one line for each copy handed to a caller: when, and how big
ROOM_TO_SPARE = 16 << 20                # what a copy has to leave free on its disk, beside its own size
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
    database = Path(store) / STORE_FILE
    if not database.exists():
        return None
    try:
        held = layout_of(database)
    except BackupError:
        return None                         # a store that cannot be read is the store's own to refuse, as before
    if held is None or held >= layout:
        return None
    earlier = [made for made in before_copies(store) if int(_BEFORE.fullmatch(made.name)[1]) == layout]
    made = make(store, before_name(now or datetime.now(timezone.utc), layout), same_as=earlier)
    if made in earlier:
        log.info("the store holds layout %d and this version moves it to layout %d: the copy made first is %s, "
                 "which an earlier start made of the store as it is now", held, layout, made.name)
    else:
        log.info("the store holds layout %d and this version moves it to layout %d: a copy was made first, %s",
                 held, layout, made.name)
    return made


# ---------------------------------------------------------------------- putting a copy back

def _write_private(where: Path, text: str) -> None:
    """Write *where* whole, through a file beside it that only its owner can read from the start, on every system
    (private.replace)."""
    private.replace(where, text.encode("utf-8"))


def _add_line(where: Path, entry: Mapping[str, Any]) -> None:
    """Add one line to a file only its owner can read. One not there yet is made its owner's alone from the start,
    on every system (private.create)."""
    try:
        fd = private.create(where)
    except FileExistsError:
        fd = os.open(where, os.O_APPEND | os.O_WRONLY)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(entry), sort_keys=True) + "\n")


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
    """Take back a restore that was asked for and not done yet. False when none was waiting."""
    marker = Path(store) / PENDING
    if not marker.exists():
        return False
    marker.unlink()
    return True


def restore_state(store: Path) -> dict[str, Any]:
    """Where restores stand: the copy waiting to be put back, the last one that was refused, and the last done."""
    store = Path(store)
    done = _lines(store / RESTORES)
    return {"pending": _one(store / PENDING), "refused": _one(store / REFUSED), "last": done[-1] if done else None}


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


def _set_aside(store: Path, name: str) -> tuple[Path | None, list[str]]:
    """Move the present store, its file and the two that sometimes sit beside it, into a folder of its own in the
    set-aside folder, made new for it (_new_folder). All of them or none: what was moved goes back when one cannot
    be. Returns the folder and the names moved; no folder when there was nothing to move."""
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
    moved: list[Path] = []
    try:
        for item in present:
            os.replace(item, aside / item.name)
            moved.append(item)
    except OSError:
        for item in moved:
            os.replace(aside / item.name, item)
        _remove_if_empty(aside)
        raise
    return aside, [item.name for item in moved]


def _with_its_wal(database: Path) -> int:
    """How much room a database takes with the write-ahead log that sometimes sits beside it."""
    wal = database.with_name(f"{database.name}-wal")
    return database.stat().st_size + (wal.stat().st_size if wal.is_file() else 0)


def _already_done(store: Path, asked: Mapping[str, Any]) -> bool:
    """Whether the restore a note asks for is the last one done: a start put the copy back and could not take the
    note away. Known only by the ask's own id, never by when it was asked for or the copy's name: two asks can share
    both. A note without an id is never taken for done."""
    ask = asked.get("ask")
    if not isinstance(ask, str) or not ask:
        return False
    done = _lines(store / RESTORES)
    return bool(done) and done[-1].get("ask") == ask


def _drop_note(marker: Path) -> None:
    """Take away the note that asked for a restore, once the restore is done. One that cannot be taken away is said
    in the log, and the next start knows from restores.log that the restore was done and does not do it twice."""
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        log.error("the copy was put back, and the note that asked for it could not be removed (%s): the next start "
                  "sees that it was done and does not put it back twice. The note: %s", type(exc).__name__, marker)


def apply_pending_restore(store: Path, layout: int, now: datetime | None = None) -> dict[str, Any] | None:
    """What a service does first of all when it starts, before it opens its store: put back the copy a person
    asked for with chronicle restore, if one is waiting. The copy is read through SQLite, so what it holds in a
    write-ahead log beside it comes too, and checked again. The present store is set aside in a folder of its own,
    never deleted. A copy that cannot be used is refused, the reason is written down, and the store stays exactly
    as it is. Once the copy is in the store's place the restore is done, and said to be, even when the note that
    asked for it cannot be taken away: a later start knows it from restores.log and does not do it twice. Returns
    what was done, or None when nothing was waiting, the restore was refused, or it was done before."""
    store = Path(store)
    marker = store / PENDING
    if not marker.exists():
        return None
    now = now or datetime.now(timezone.utc)
    asked = _one(marker) or {}
    if _already_done(store, asked):
        _drop_note(marker)                  # put back at an earlier start, which could not take the note away
        return None
    temporary = store / ".restore.tmp"
    try:
        named = asked.get("copy")
        if not isinstance(named, str) or not named:
            raise BackupError("the note that asked for a restore names no copy")
        copy = Path(named)
        held = check_copy(copy, layout)
        if free_room(store) < _with_its_wal(copy) + ROOM_TO_SPARE:
            raise BackupError(f"there is not room on the disk to put {copy.name} back beside the store it replaces")
        try:                                # through SQLite: what the copy holds in its write-ahead log comes too
            _write_checked(copy, "ro", temporary, f"{copy.name} did not come through whole, so it is not put back")
        except sqlite3.Error as exc:
            raise BackupError(f"{copy.name} could not be read as a store: {type(exc).__name__}") from None
        aside, moved = _set_aside(store, _stamp(now))
        try:
            os.replace(temporary, store / STORE_FILE)
        except OSError:
            for name in moved:              # the store goes back where it was: never left without one
                os.replace(aside / name, store / name)
            _remove_if_empty(aside)
            raise
    except (BackupError, OSError) as exc:
        _leftovers(temporary)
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
    done = {"ask": asked.get("ask"), "at": _when(now), "asked_at": asked.get("asked_at"), "copy": copy.name,
            "layout": held, "set_aside": str(aside) if moved else None}
    try:
        _add_line(store / RESTORES, done)
    except OSError:
        pass
    _drop_note(marker)
    log.info("a copy was put back: %s. The store it replaced is in %s", copy.name, aside if moved else "no folder: "
             "there was none")
    return done


def prepare(store: Path, layout: int, *, copy_first: bool = True) -> None:
    """Everything a service does before it opens its store, however it was started: put back a copy a person
    asked for, then make the copy that goes before a layout change. Raises BackupError when that copy is due and
    cannot be made."""
    store = Path(store)
    if not store.is_dir():
        return
    apply_pending_restore(store, layout)
    if copy_first:
        copy_before_layout_change(store, layout)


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
    return f"{IN_WORDS.get(policy, IN_WORDS['manual'])} ({have})"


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
    return said


def _to_finish(env: Mapping[str, str]) -> str:
    """How the service is restarted, for where this command runs. Inside a Fly.io machine it is Fly.io's own tool,
    on the person's own computer, with the app's name: Fly.io has no page with a restart on it. The
    name is the one Fly.io gave the machine, and is printed only when it has an app name's shape."""
    from . import cloud
    from .place import FLY_APP

    if cloud.hosting_service(env) == "fly":
        app = (env.get("FLY_APP_NAME") or "").strip()
        return ("To finish, restart the service. This is a Fly.io machine, so on your own computer: fly apps restart "
                + (app if FLY_APP.fullmatch(app) else "NAME, with your app's name for NAME"))
    return ("To finish, restart the service. On your own computer: chronicle local stop, then chronicle local start. "
            "In a cloud account: restart the service from the hosting service's own page.")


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
            print(f"There are no copies in {folder(store)} yet. To make one now: chronicle backup")
        else:
            print(f"The copies in {folder(store)}, the newest first:")
            for item in found:
                print(f"  {item['name']:<54}{item['kind']:<26}{_size(item['bytes'])}")
            print("To put one back, name it: chronicle restore NAME")
        for line in _waiting(restore_state(store)):
            print(line)
        return 0
    try:
        copy = ask_restore(store, args.copy, SCHEMA_VERSION)
    except BackupError as exc:
        raise local.LocalError(str(exc)) from None
    print(f"The copy to put back: {copy} ({_size(copy.stat().st_size)}).")
    print(f"The service puts it back the next time it starts. The store as it is now is set aside first, in "
          f"{store / SET_ASIDE}, and nothing is deleted.")
    print(_to_finish(os.environ))
    print("To call it off before then: chronicle restore --cancel")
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
