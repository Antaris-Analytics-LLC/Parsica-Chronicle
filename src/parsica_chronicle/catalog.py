"""The whole catalog a store may hold, layout by layout.

A store opens only if every table, index, trigger and view is one its layout has, and nothing else. A check that held
only the records table to what the build knows was not enough: a stray trigger on the journal could still empty the
search index or delete entries, and the store opened.

Store._refuse_before_writing holds a store to the catalog of the layout its meta table names (at), before anything is
written in it, and refuses it untouched at the first difference (difference): an object that layout does not have, an
object it has that is missing, or one of another shape or on another table. A store with no layout line is held to
this build's own catalog, the one its start makes in a new store (Store.catalog_now).

Every layout's catalog is main's own: made by main's code at that layout, on main's own line (first parent), each
layout one catalog only. Layouts 1 to 6 are those of the code Chronicle grew from, and 7 on are Chronicle's main's;
at 7 the two are the same. A store a branch made under a layout's number (a draft of that layout, say) is not that
layout's, and is refused like any other store that is not. An older layout's catalog is this build's with its history
undone, from the tables below: the objects each later layout added (SINCE), the ones a later layout dropped (GONE), and
each table's definitions as they changed (CHANGES). tests/catalog_history.py keeps each layout's catalog as main's
code made it, read from a fresh store made by the last commit at that layout, and the tests hold this account to it,
layout by layout.

One allowance: records_text_norm, exactly as GONE has it, at any layout after its own (STILL_MADE). A build from before
layout 18 makes it again before it refuses a newer store, and every start since 18 drops it (Store._start).

Shapes. A table is known by its definitions, each column and each table constraint, in any order, and by what follows
its closing parenthesis: a column a move adds by ALTER TABLE goes at the end, where a new store has it in its place.
Every other object, a full-text index included, is known by its SQL. Comments and spacing are set aside in both.
SQLite's own objects are SQLite's and are not compared: the tables it makes for AUTOINCREMENT and ANALYZE
(sqlite_sequence, sqlite_stat1 to sqlite_stat4) and the indexes a UNIQUE or PRIMARY KEY makes, which have no SQL; the
tables' own definitions hold what makes those. Anything else under a name that starts with sqlite_, a trigger or a view
put in by hand with writable_schema on, is compared like any other object, and refused.
"""

from __future__ import annotations

import re
import sqlite3
from typing import Mapping

Key = tuple[str, str]                    # (type, name), the name in lower case, as SQLite matches names
Entry = tuple[str, tuple]                # the table the object is on, in lower case, and its shape

OLDEST = 1                               # the oldest layout: main's own line starts there

# The layout each object of this build's catalog arrived in, when after the first. Every other object of this build's
# catalog is in every layout.
SINCE: dict[Key, int] = {
    ('index', 'journal_subject'): 2,
    ('index', 'calls_created'): 3,
    ('index', 'jobs_claim'): 3,
    ('table', 'calls'): 3,
    ('index', 'sightings_record'): 4,
    ('table', 'sightings'): 4,
    ('table', 'codex_events'): 6,
    ('table', 'codex_turns'): 6,
    ('trigger', 'turns_archive_au'): 6,
    ('index', 'oauth_tokens_grant'): 7,
    ('table', 'oauth_clients'): 7,
    ('table', 'oauth_grants'): 7,
    ('table', 'oauth_tokens'): 7,
    ('index', 'links_from'): 8,
    ('index', 'links_live'): 8,
    ('index', 'links_to'): 8,
    ('table', 'links'): 8,
    ('table', 'passages'): 12,
    ('index', 'board_changes_item'): 13,
    ('table', 'board_changes'): 13,
    ('table', 'board_items'): 13,
    ('table', 'ingest_receipts'): 17,
    ('index', 'records_text_project'): 18,
    ('table', 'board_links'): 19,
    ('index', 'note_status_entry'): 20,
    ('table', 'note_status'): 20,
    ('index', 'turn_readings_state'): 21,
    ('table', 'turn_readings'): 21,
    ('index', 'pin_events_entry'): 22,
    ('index', 'pin_events_words'): 22,
    ('table', 'pin_events'): 22,
    ('index', 'pin_refusals_at'): 23,
    ('table', 'pin_refusals'): 23,
    ('index', 'subject_colors_subject'): 25,
    ('table', 'subject_colors'): 25,
    ('table', 'transport_sessions'): 26,
}

# Objects an older layout had and this build's does not: the first and the last layout that had each, the table it is
# on, and its SQL.
GONE: dict[Key, tuple[int, int, str, str]] = {
    ("index", "records_text_norm"): (1, 17, "records", "CREATE UNIQUE INDEX records_text_norm ON records(text_norm)"),
}
STILL_MADE: tuple[Key, ...] = (("index", "records_text_norm"),)

# Each table's definitions as they changed, newest first: at the layout given, the table gained the first definitions
# and lost the second, each written as its shape gives it.
CHANGES: dict[str, tuple[tuple[int, tuple[str, ...], tuple[str, ...]], ...]] = {
    'board_items': (
        (19, ("type TEXT NOT NULL CHECK (type IN ('decision','task','project','post'))",),
         ("type TEXT NOT NULL CHECK (type IN ('decision','task','project'))",)),
    ),
    'jobs': (
        (15, ('cleared_at TEXT', 'cleared_by TEXT'),
         ()),
        (11, ("kind TEXT NOT NULL CHECK (kind IN ('enrich','checkpoint','ingest','archive','link_check'))",),
         ("kind TEXT NOT NULL CHECK (kind IN ('enrich','checkpoint','ingest','archive'))",)),
        (3, ('input_tokens INTEGER NOT NULL DEFAULT 0', 'output_tokens INTEGER NOT NULL DEFAULT 0', 'priority INTEGER NOT NULL DEFAULT 0', 'run_after TEXT', 'started_at TEXT'),
         ()),
    ),
    'journal': (
        (10, ('model TEXT', "model_from TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))", 'prompt_version TEXT'),
         ()),
        (5, ("categories TEXT NOT NULL DEFAULT '[]'", 'categories_version TEXT'),
         ()),
        (2, ('subject TEXT',),
         ()),
    ),
    'links': (
        (11, ('checked_prompt TEXT', "confirmed_basis TEXT NOT NULL DEFAULT ''", 'confirmed_model TEXT'),
         ()),
        (10, ('model TEXT', "model_from TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))", 'reversed_model TEXT'),
         ()),
    ),
    'records': (
        (16, ("kind TEXT NOT NULL CHECK (kind IN ('fact','decision','anchor','preference','reference','plan'))",),
         ("kind TEXT NOT NULL CHECK (kind IN ('fact','decision','anchor','preference','reference'))",)),
        (10, ('model TEXT', "model_from TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))", 'prompt_version TEXT'),
         ()),
        (9, ('last_used TEXT', 'use_count INTEGER NOT NULL DEFAULT 0'),
         ()),
        (5, ("categories TEXT NOT NULL DEFAULT '[]'", 'categories_version TEXT'),
         ()),
    ),
    'sessions': (
        (24, ('focus_on INTEGER NOT NULL DEFAULT 0',),
         ()),
        (14, ('nokeep_at TEXT',),
         ()),
        (10, ('model TEXT', 'model_at TEXT', "model_from TEXT CHECK (model_from IS NULL OR model_from IN ('open','client'))"),
         ()),
        (2, ('ended_at TEXT', 'subject TEXT'),
         ()),
    ),
    'sightings': (
        (10, ('model TEXT', "model_from TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))"),
         ()),
    ),
    'turns': (
        (14, ('nokeep INTEGER NOT NULL DEFAULT 0',),
         ()),
        (10, ('model TEXT',),
         ()),
    ),
    'turns_archive': (
        (14, ('nokeep INTEGER NOT NULL DEFAULT 0',),
         ()),
        (10, ('model TEXT',),
         ()),
    ),
}

_VIRTUAL = re.compile(r"\s*CREATE\s+VIRTUAL\s+TABLE\b", re.IGNORECASE)
_SQLITES_TABLES = frozenset({"sqlite_sequence", "sqlite_stat1", "sqlite_stat2", "sqlite_stat3", "sqlite_stat4"})
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_]{1,64}")


def strip_comments(sql: str) -> str:
    """The SQL without its comments, a quoted string or name kept whole whatever it holds."""
    out: list[str] = []
    i, n, quote = 0, len(sql), ""
    while i < n:
        ch = sql[i]
        if quote:
            out.append(ch)
            if ch == quote:
                quote = ""
            i += 1
        elif ch in "'\"`[":
            quote = "]" if ch == "[" else ch
            out.append(ch)
            i += 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end == -1 else end
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end == -1 else end + 2
            out.append(" ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def definitions(body: str) -> list[str]:
    """The definitions inside a CREATE TABLE statement's parentheses, split at the commas outside any parenthesis or
    quote, each with its spacing collapsed."""
    parts: list[str] = []
    depth = start = 0
    quote = ""
    for i, ch in enumerate(body):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"`[":
            quote = "]" if ch == "[" else ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(" ".join(body[start:i].split()))
            start = i + 1
    parts.append(" ".join(body[start:].split()))
    return parts


def shape(kind: str, sql: str | None) -> tuple:
    """What an object is known by: a table by its definitions, in any order, and what follows them; every other
    object by its SQL. Comments and spacing set aside."""
    text = strip_comments(sql or "")
    if kind == "table" and not _VIRTUAL.match(text):
        _head, _open, rest = text.partition("(")
        body, _close, tail = rest.rpartition(")")
        return ("definitions", tuple(sorted(definitions(body))), " ".join(tail.split()))
    return ("sql", " ".join(text.split()))


def sqlites_own(kind: str, name: str, sql: str | None) -> bool:
    """Whether an object is SQLite's own, left to SQLite: the tables it makes for AUTOINCREMENT and ANALYZE, and an
    index a UNIQUE or PRIMARY KEY makes, which has no SQL. A name that starts with sqlite_ is not enough."""
    low = str(name).lower()
    return ((kind == "table" and low in _SQLITES_TABLES)
            or (kind == "index" and low.startswith("sqlite_autoindex_") and sql is None))


def read(conn: sqlite3.Connection) -> dict[Key, Entry]:
    """A store's catalog: every table, index, trigger and view in it but SQLite's own (sqlites_own), by type and
    name, each with the table it is on and its shape."""
    found: dict[Key, Entry] = {}
    for kind, name, table, sql in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master"):
        if sqlites_own(str(kind), str(name), sql):
            continue
        found[(str(kind), str(name).lower())] = (str(table).lower(), shape(str(kind), sql))
    return found


def at(layout: int, now: Mapping[Key, Entry]) -> dict[Key, Entry]:
    """The catalog layout *layout* has: this build's own, *now*, with its history undone back to that layout."""
    if layout < OLDEST:
        raise ValueError(f"no layout before {OLDEST}")
    catalog = {key: entry for key, entry in now.items() if SINCE.get(key, OLDEST) <= layout}
    for key, (first, last, table, sql) in GONE.items():
        if first <= layout <= last:
            catalog[key] = (table, shape(key[0], sql))
    for table, steps in CHANGES.items():
        key = ("table", table)
        if key not in catalog:
            continue
        owner, (tag, defs, tail) = catalog[key]
        held = list(defs)
        for changed_at, gained, lost in steps:          # newest first
            if changed_at <= layout:
                break
            for definition in gained:
                held.remove(definition)
            held.extend(lost)
        catalog[key] = (owner, (tag, tuple(sorted(held)), tail))
    return catalog


def named(name: str) -> str:
    """A name from a store, safe to put in a message: as it is when plain, else quoted and cut short."""
    return name if _PLAIN_NAME.fullmatch(name) else repr(name[:64])


def difference(found: Mapping[Key, Entry], want: Mapping[Key, Entry], layout: int | None) -> str | None:
    """The first way *found* is not *want*, in words, or None when it is the same. *layout* names the layout in the
    words; None stands for this build's own, held to a store with no layout line."""
    which = f"layout {layout}" if layout is not None else "this build's layout"
    still = {key: (GONE[key][2], shape(key[0], GONE[key][3])) for key in STILL_MADE}
    for key in sorted(set(found) - set(want)):
        if key in still and found[key] == still[key] and (layout is None or layout > GONE[key][1]):
            continue
        return f"the store holds the {key[0]} {named(key[1])}, which {which} does not have"
    for key in sorted(set(found) & set(want)):
        if found[key][0] != want[key][0]:
            return (f"the {key[0]} {named(key[1])} is on {named(found[key][0])}, where {which} has it on "
                    f"{want[key][0]}")
        if found[key][1] != want[key][1]:
            return f"the {key[0]} {named(key[1])} is not as {which} has it"
    for key in sorted(set(want) - set(found)):
        return f"the store lacks the {key[0]} {named(key[1])}, which {which} has"
    return None
