"""The outbox: Codex events a hook could not see their service take, kept in the store folder until it does, so that
none is ever lost, late at worst (quick.py, bridge.py). On Python's standard library alone, so that a hook keeps its
event before anything heavy loads.

    outbox/<service>/<when>-<session>-<event id>.json

No path it makes reaches the 260 characters Windows refuses without long paths, counted as Windows counts them, a
letter past the basic plane, such as an emoji, as two (windows_length), whatever the store folder (root): the outbox
is in the store folder while the longest path it can make there fits, an older mark included, and else in
.chronicle-outbox in the home folder, a folder for each store folder. An event it cannot keep says why (NotKept), and
the hook that sent it says so: never silent.

One folder for each service the store folder has sent to, named by a digest of its address, or of "this computer":
one service's events are never sent to another, never counted against another's, and never taken out by another's
answer. And one for the events kept while the store folder's settings could not be read, so that no one could tell
which service they were for (ASIDE): the next hook that can read the settings moves each to the folder of the
service they name then, its name as it was, so that it keeps its place among that service's events (file_aside).

In a folder, one file an event, its owner's alone from the moment it exists (private.py). Its name gives when it was
kept, in nanoseconds so that names sort in that order, a digest of its session, and its id; inside are the service
it is for, the route, and the event as sent. An event kept twice for one service is one file.

An event is taken out only when its service took it: a 2xx. Any other answer, or none, leaves it. A service that does
not know a session yet refuses its events until that session's start arrives, and the start may be waiting here too.
An answer that refuses the event itself makes it wait before it is sent again, longer each time, so that one the
service will never take does not crowd out the rest; the file's time says until when. A session's events are sent in
the order they were kept, and none of them goes ahead of an older one of the same session that is still waiting.

A session's start or resume goes at once all the same, since it brings the session its journal. An end of the same
session still waiting when the service took it is older than it, and its name says so from then on (mark_older): it
goes marked, and the service keeps it without closing the session (hooks.hook_end). Since it closes nothing wherever
it lands, it holds none of its session's later events back.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from . import private

FOLDER = "outbox"
HOME_FOLDER = ".chronicle-outbox"   # in the home folder: the outbox of a store folder too long for its own
MOST = 259                          # the longest path Windows takes without long paths: 260 with the null that ends it
THIS_COMPUTER = "this computer"     # what an event kept for the service on this computer says it is for
ASIDE = "not known yet"             # and one kept while the settings could not be read: no address has this shape
WAIT_MOST = 3600.0                  # the longest a refused event waits before it is sent again, in seconds
# How far ahead of time.time() a kept event's file time may read and still mean now, in seconds. Windows stamps a new
# file more finely than Python 3.12 reads the clock there, in steps of 15.6 ms, so an event kept a moment ago can read
# a little ahead: it is not waiting for anything. A refused event waits as long again as it has waited since it was
# kept, so a wait this short only follows a refusal within a second of keeping, and the next hook would try it anyway.
STAMP_SLACK = 1.0
_NOT_THE_EVENT = (401, 403, 408, 429)   # 4xx answers about the token or the moment, not about the event
_ID = re.compile(r"[0-9a-f]{64}")
_NAME = re.compile(r"(\d{20})-([0-9a-f]{12})-([0-9a-f]{64})(\.older)?\.json")
OLDER = ".older"                    # in a kept end's name: older than a start of its session that the service took
_LONGEST_NAME = 20 + 1 + 12 + 1 + 64 + len(OLDER) + len(".json")       # a kept event's name, marked older


class NotKept(Exception):
    """An event the outbox could not keep, and why, in a few words."""


def service_of(address: str | None) -> str:
    """The service an event goes to: a Chronicle in the cloud's address, or this computer's own."""
    return address if address is not None else THIS_COMPUTER


def windows_length(path: Path | str) -> int:
    """A path's length as Windows counts it, in UTF-16's units: a letter past the basic plane, such as an emoji,
    counts as two."""
    text = str(path)
    return len(text) + sum(ord(letter) > 0xFFFF for letter in text)


def root(store: Path) -> Path:
    """Where a store folder's outbox is: in it, as outbox, while the longest path the outbox can make there, an older
    mark included, stays within MOST characters as Windows counts them; else in HOME_FOLDER in the home folder, in a
    folder named by a digest of the store folder's path, so that two store folders never share one. Raises NotKept
    when it needs the home folder and none can be found: nowhere to keep an event."""
    store = Path(store).absolute()
    inside = store / FOLDER
    if windows_length(inside) + 1 + 16 + 1 + _LONGEST_NAME <= MOST:
        return inside
    try:
        home = Path.home()
    except (RuntimeError, KeyError, OSError):   # no HOME and no account entry; on Windows no USERPROFILE or HOMEPATH
        raise NotKept("the store folder's path is too long for an outbox in it, and no home folder can be found "
                      "to keep it in") from None
    return home / HOME_FOLDER / hashlib.sha256(str(store).encode("utf-8")).hexdigest()[:16]


def folder(store: Path, service: str) -> Path:
    """The service's own folder in the store folder's outbox."""
    return root(store) / hashlib.sha256(service.encode("utf-8")).hexdigest()[:16]


def _folders(store: Path, here: Path) -> list[Path]:
    """The folders to make, each its owner's alone, from the first under one that is there down to *here*."""
    top = root(store)
    if top.parent == Path(store).absolute():
        return [top, here]
    return [top.parent, top, here]


def _why(exc: OSError) -> str:
    return exc.strerror or type(exc).__name__


def session_of(session_id: Any) -> str:
    """The digest of a session that its kept events' names carry."""
    return hashlib.sha256(str(session_id).encode("utf-8")).hexdigest()[:12]


def keep(store: Path, service: str, path: str, event: dict[str, Any]) -> Path:
    """Keep one event for *service* before it is sent, and return its file, or the file that keeps it already.
    Raises NotKept, saying why, when it cannot be kept: nothing is made at a path longer than MOST characters, as
    Windows counts them. The event is sent all the same, and the hook says it was not kept."""
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not _ID.fullmatch(event_id):
        raise NotKept("it has no event id")
    here = folder(store, service)
    longest = windows_length(here) + 1 + _LONGEST_NAME
    if longest > MOST:
        raise NotKept(f"its path would be {longest} characters, and Windows takes {MOST} at most")
    try:
        for each in _folders(store, here):
            each.mkdir(mode=0o700, exist_ok=True)
        for found in here.glob(f"*-{event_id}.json"):
            return found
        text = json.dumps({"for": service, "path": path, "body": event}, ensure_ascii=False, sort_keys=True)
        for _try in range(5):
            where = here / f"{time.time_ns():020d}-{session_of(event.get('session_id'))}-{event_id}.json"
            try:
                handle = private.create(where)
            except FileExistsError:
                continue
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                out.write(text)
            return where
    except OSError as exc:
        raise NotKept(_why(exc)) from None
    raise NotKept("no name was free for it")


def drop(where: Path) -> None:
    """Take one event out; one that cannot be taken out is sent again, and the service keeps it once."""
    try:
        Path(where).unlink(missing_ok=True)
    except OSError:
        pass


def kept(store: Path, service: str) -> list[Path]:
    """The events kept for *service*, the oldest first: none when there is nowhere to keep them (root)."""
    try:
        return sorted((found for found in folder(store, service).iterdir() if _NAME.fullmatch(found.name)),
                      key=lambda found: found.name)
    except (OSError, NotKept):
        return []


def aside(store: Path) -> list[Path]:
    """The events kept aside, for no service yet, the oldest first (ASIDE)."""
    return kept(store, ASIDE)


def aside_sessions(store: Path) -> set[str]:
    """The digests of the sessions with an event still kept aside: none of their later events goes ahead of it. An
    end marked older (mark_older) holds nothing back, here as in a service's own folder."""
    return {session(found) for found in aside(store) if not older(found)}


def file_aside(store: Path, service: str, by: float | None = None) -> int:
    """Move each event kept aside to *service*'s folder, the oldest first, and say how many were moved: the service
    the settings name now is the one they go to, and no other. A move is one rename, so an event is never in two
    places, and its name stays as it was, so it keeps its place among that service's events. One the service's folder
    keeps already, by its id, is taken out instead. One that cannot be moved now stays aside for the next hook, and
    so does the rest once *by* has passed, on time.monotonic's clock. Never raises."""
    moved = 0
    try:
        waiting = aside(store)
        if not waiting:
            return 0
        here = folder(store, service)
        for each in _folders(store, here):
            each.mkdir(mode=0o700, exist_ok=True)
        for where in waiting:
            if by is not None and time.monotonic() >= by:
                break
            named = _NAME.fullmatch(where.name)
            if named is None:
                continue
            if any(here.glob(f"*-{named.group(3)}*.json")):
                drop(where)                 # kept for this service already: one file an event
                continue
            try:
                os.replace(where, here / where.name)
                moved += 1
            except OSError:
                continue
    except (OSError, NotKept):
        pass
    return moved


def session(where: Path) -> str:
    """The digest of the session a kept event belongs to, from its name."""
    named = _NAME.fullmatch(Path(where).name)
    return named.group(2) if named else ""


def waits_behind(where: Path) -> bool:
    """Whether an older event of the same session is still waiting beside this one: if so, this one goes after it,
    by the next hook that sends what is kept, and not now. An end marked older (mark_older) holds nothing back: it
    closes nothing, wherever it lands."""
    mine = session(where)
    return any(other.name < Path(where).name and session(other) == mine and not older(other)
               for other in kept_beside(where))


def older(where: Path) -> bool:
    """Whether a kept end is marked older than a start of its session that the service took (mark_older)."""
    named = _NAME.fullmatch(Path(where).name)
    return bool(named and named.group(4))


def mark_older(where: Path) -> Path | None:
    """Mark a kept end older than a start of its session that the service took: its name says so, and it keeps its
    place among the rest. Returns its new name, or None when it could not be renamed now (on Windows, while another
    hook reads it), and the mark is tried a few times before that."""
    where = Path(where)
    named = _NAME.fullmatch(where.name)
    if named is None:
        return None
    if named.group(4):
        return where
    marked = where.with_name(where.name[:-len(".json")] + OLDER + ".json")       # room for it was made sure of
    for attempt in range(3):                                                    # when it was kept (keep)
        try:
            where.rename(marked)
            return marked
        except FileNotFoundError:
            return None                     # taken out meanwhile: the service has it
        except OSError:
            time.sleep(0.05 * (attempt + 1))
    return None


def kept_beside(where: Path) -> list[Path]:
    """Every event kept in the same service's folder as this one."""
    try:
        return [found for found in Path(where).parent.iterdir() if _NAME.fullmatch(found.name)]
    except OSError:
        return []


def read(where: Path) -> dict[str, Any] | None:
    """What one file keeps: the service it is for, the route and the event; None when it cannot be read."""
    try:
        entry = json.loads(Path(where).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(entry, dict) or not isinstance(entry.get("for"), str) or not isinstance(entry.get("body"), dict)
            or not isinstance(entry.get("path"), str) or not entry["path"].startswith("/hooks/")):
        return None
    return entry


def taken(status: int) -> bool:
    """Whether an answer says the service took the event: a 2xx, and nothing else."""
    return 200 <= status < 300


def refused(status: int) -> bool:
    """Whether an answer refuses the event itself: a 4xx other than 401, 403, 408 and 429, which say no to the token
    or to the moment. The event is kept all the same, and waits before it is sent again (wait)."""
    return 400 <= status < 500 and status not in _NOT_THE_EVENT


def wait(where: Path, now: float | None = None) -> None:
    """Make a kept event the service refused wait before it is sent again: as long again as it has waited since it
    was kept, WAIT_MOST at most, so that its waits grow as it is refused again. Its file's time says until when."""
    named = _NAME.fullmatch(Path(where).name)
    if named is None:
        return
    now = time.time() if now is None else now
    until = now + min(max(now - int(named.group(1)) / 1e9, 0.0), WAIT_MOST)
    try:
        os.utime(where, (until, until))
    except OSError:
        pass


def ready(where: Path, now: float | None = None) -> bool:
    """Whether a kept event may be sent now: its file's time is not still ahead (wait), by more than STAMP_SLACK. A
    time further ahead than WAIT_MOST, as a clock set back leaves it, does not hold it."""
    now = time.time() if now is None else now
    try:
        until = Path(where).stat().st_mtime
    except OSError:
        return False
    return until <= now + STAMP_SLACK or until > now + WAIT_MOST
