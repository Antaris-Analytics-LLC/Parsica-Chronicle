"""The SQLite store: system of record for records, journal, sessions, pages and turns.

One file. Every operation opens its own connection and closes it when done, so
no write-ahead-log handle outlives the call that made it. FTS5 external-content tables shadow records, journal and
turns through triggers; the engine queries them, the store owns them.

Nothing here deletes a record or a journal entry. Supersession is a tag on the
new record; the demotion is computed at read time from that tag.

Every record and journal entry carries its category tags (categories.py), made
from its own text when it is written, with the version of the rules beside them;
opening the store tags whatever the current rules have not tagged yet.

Every record and journal entry over 1,500 characters is cut into passages
(passages.py) when it is written: the passages table keeps each one's span of the
entry's text, with the entry's id and the version of the rules that cut it.
Opening the store cuts whatever long entry the current rules have not cut yet.

Every text that enters turns passes the credential gate here, masked
(gates.mask_credentials), so neither turns_archive nor a backup ever holds one.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
import threading
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from . import board, catalog, categories, colors, marks, passages, private
from .config import DEFAULT_STRETCH_CHARS
from .gates import first_credential, mask_credentials, normalize

log = logging.getLogger("parsica_chronicle.store")

SCHEMA_VERSION = 26

# The two further readings of a turn (turn_readings): middle, the re-read of what older readings left out, and late,
# a Codex message that came after its turn was read. Both are built and NOT switched on: known problems
# stand against them, and they are switched on in a later change with those fixed. While one is off
# nothing queues a reading of that kind (Store._queue_reading), so no reading is ever due and the code that reads one
# (worker._read_again) cannot run. This is not a setting. Nothing in the configuration, the environment or the
# command line changes it, and no code assigns to it: only a test switches one on, for its own run.
READINGS_ON: Mapping[str, bool] = {"middle": False, "late": False}
BY_SESSION = "session"      # the "by" of search metadata a session wrote for its own entry; a model's has none

# plan joined in layout 16: what is to be done, with when and by whom when known.
RECORD_KINDS = ("fact", "decision", "anchor", "preference", "reference", "plan")
SOURCES = ("stated", "verified", "inferred")
JOURNAL_KINDS = ("checkpoint", "handoff", "note")
LINK_KINDS = ("updates", "challenges", "related", "supports", "summarizes")
LINK_HANDS = ("writer", "rule", "model")    # who proposed a link, confirmed one or undid one
LINK_BASIS_MAX = 500                        # characters of a link's reason, and of the reason it was undone
# A record's id as another entry names it: a use of that record, counted on the record.
RECORD_ID_IN_TEXT = re.compile(r"\br_[0-9a-f]{10}\b")
ENTRY_ID = re.compile(r"[rj]_[0-9a-f]{10}")          # a record's id or a journal entry's, whole
# Provenance (store layout 10): how the model that wrote an entry is known. "write": named on that write; "open":
# named by its session at memory_open; "client": reported by the client itself, Claude Code or Codex, in a hook;
# "background": the model that answered the background work, with the version of the prompt it was given.
MODEL_FROM = ("write", "open", "client", "background")
SESSION_MODEL_FROM = ("open", "client")
# A model's name as the store keeps it: a run of the characters model names use (an id, a Bedrock profile's ARN, a
# local model's name and tag) and nothing else, no spaces among them, since it is shown in every session's opening.
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\[\]-]{0,199}")


def model_name(raw: Any) -> str | None:
    """*raw* as a model's name the store keeps, or None when it is not one: empty, over 200 characters, or holding
    a character no model name has. The caller still holds it to the credential gate."""
    if not isinstance(raw, str):
        return None
    name = raw.strip()
    return name if MODEL_NAME.fullmatch(name) else None

_SESSION_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS records (
    rid            INTEGER PRIMARY KEY,
    id             TEXT NOT NULL UNIQUE,
    kind           TEXT NOT NULL CHECK (kind IN ('fact','decision','anchor','preference','reference','plan')),
    text           TEXT NOT NULL,
    text_norm      TEXT NOT NULL,
    source         TEXT NOT NULL CHECK (source IN ('stated','verified','inferred')),
    subject        TEXT,
    tags           TEXT NOT NULL DEFAULT '[]',
    pinned         INTEGER NOT NULL DEFAULT 0,
    session        TEXT,
    surface        TEXT,
    seat           TEXT,
    created_at     TEXT NOT NULL,
    supersedes     TEXT,
    refs           TEXT NOT NULL DEFAULT '[]',
    sighting_count INTEGER NOT NULL DEFAULT 1,
    last_sighted   TEXT,
    origin_file    TEXT,
    origin_line    INTEGER,
    system         TEXT,
    gist           TEXT NOT NULL DEFAULT '',
    keywords       TEXT NOT NULL DEFAULT '',
    search_queries TEXT NOT NULL DEFAULT '',
    enrichment     TEXT,
    enriched_at    TEXT,
    categories         TEXT NOT NULL DEFAULT '[]',
    categories_version TEXT,
    use_count      INTEGER NOT NULL DEFAULT 0,
    last_used      TEXT,
    model          TEXT,
    model_from     TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background')),
    prompt_version TEXT
);
-- Each text once per project (store layout 18): the same words can be a record of two projects, never twice in one,
-- and the records with no project count as one project. Text first, so a search of every project uses it too.
CREATE UNIQUE INDEX IF NOT EXISTS records_text_project ON records(text_norm, COALESCE(subject, ''));
CREATE INDEX IF NOT EXISTS records_created ON records(created_at);
CREATE INDEX IF NOT EXISTS records_supersedes ON records(supersedes);
CREATE INDEX IF NOT EXISTS records_subject ON records(subject);
CREATE INDEX IF NOT EXISTS records_session ON records(session, created_at);
CREATE INDEX IF NOT EXISTS records_origin ON records(origin_file, origin_line);

CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(
    text, gist, keywords, search_queries, tags, subject,
    content='records', content_rowid='rid', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS records_ai AFTER INSERT ON records BEGIN
    INSERT INTO records_fts(rowid, text, gist, keywords, search_queries, tags, subject)
    VALUES (new.rid, new.text, new.gist, new.keywords, new.search_queries, new.tags, coalesce(new.subject, ''));
END;
CREATE TRIGGER IF NOT EXISTS records_ad AFTER DELETE ON records BEGIN
    INSERT INTO records_fts(records_fts, rowid, text, gist, keywords, search_queries, tags, subject)
    VALUES ('delete', old.rid, old.text, old.gist, old.keywords, old.search_queries, old.tags, coalesce(old.subject, ''));
END;
CREATE TRIGGER IF NOT EXISTS records_au AFTER UPDATE ON records BEGIN
    INSERT INTO records_fts(records_fts, rowid, text, gist, keywords, search_queries, tags, subject)
    VALUES ('delete', old.rid, old.text, old.gist, old.keywords, old.search_queries, old.tags, coalesce(old.subject, ''));
    INSERT INTO records_fts(rowid, text, gist, keywords, search_queries, tags, subject)
    VALUES (new.rid, new.text, new.gist, new.keywords, new.search_queries, new.tags, coalesce(new.subject, ''));
END;

CREATE TABLE IF NOT EXISTS journal (
    jid            INTEGER PRIMARY KEY,
    id             TEXT NOT NULL UNIQUE,
    kind           TEXT NOT NULL CHECK (kind IN ('checkpoint','handoff','note')),
    text           TEXT NOT NULL,
    tags           TEXT NOT NULL DEFAULT '[]',
    for_           TEXT,
    subject        TEXT,
    session        TEXT,
    surface        TEXT,
    seat           TEXT,
    created_at     TEXT NOT NULL,
    turns_from     INTEGER,
    turns_to       INTEGER,
    gist           TEXT NOT NULL DEFAULT '',
    keywords       TEXT NOT NULL DEFAULT '',
    search_queries TEXT NOT NULL DEFAULT '',
    enrichment     TEXT,
    enriched_at    TEXT,
    categories         TEXT NOT NULL DEFAULT '[]',
    categories_version TEXT,
    model          TEXT,
    model_from     TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background')),
    prompt_version TEXT
);
CREATE INDEX IF NOT EXISTS journal_created ON journal(created_at);
CREATE INDEX IF NOT EXISTS journal_kind_created ON journal(kind, created_at);
CREATE INDEX IF NOT EXISTS journal_session ON journal(session, created_at);

CREATE VIRTUAL TABLE IF NOT EXISTS journal_fts USING fts5(
    text, gist, keywords, search_queries, tags,
    content='journal', content_rowid='jid', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS journal_ai AFTER INSERT ON journal BEGIN
    INSERT INTO journal_fts(rowid, text, gist, keywords, search_queries, tags)
    VALUES (new.jid, new.text, new.gist, new.keywords, new.search_queries, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS journal_ad AFTER DELETE ON journal BEGIN
    INSERT INTO journal_fts(journal_fts, rowid, text, gist, keywords, search_queries, tags)
    VALUES ('delete', old.jid, old.text, old.gist, old.keywords, old.search_queries, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS journal_au AFTER UPDATE ON journal BEGIN
    INSERT INTO journal_fts(journal_fts, rowid, text, gist, keywords, search_queries, tags)
    VALUES ('delete', old.jid, old.text, old.gist, old.keywords, old.search_queries, old.tags);
    INSERT INTO journal_fts(rowid, text, gist, keywords, search_queries, tags)
    VALUES (new.jid, new.text, new.gist, new.keywords, new.search_queries, new.tags);
END;

-- A long record's or journal entry's passages (passages.py): each one's span of the entry's own text, [span_start,
-- span_end) in characters, numbered from 1 in order, with the version of the rules that cut it. The text is not
-- copied: an entry's text never changes. Passages cut by an older version of the rules stay.
CREATE TABLE IF NOT EXISTS passages (
    pid        INTEGER PRIMARY KEY,
    parent     TEXT NOT NULL,
    version    TEXT NOT NULL,
    n          INTEGER NOT NULL,
    span_start INTEGER NOT NULL,
    span_end   INTEGER NOT NULL,
    UNIQUE (parent, version, n)
);

CREATE TABLE IF NOT EXISTS sessions (
    id                   TEXT PRIMARY KEY,
    surface              TEXT NOT NULL DEFAULT 'unknown',
    seat                 TEXT,
    started_at           TEXT NOT NULL,
    last_seen            TEXT NOT NULL,
    turn_count           INTEGER NOT NULL DEFAULT 0,
    last_checkpoint_turn INTEGER NOT NULL DEFAULT 0,
    last_read_at         TEXT,
    ingest_on            INTEGER NOT NULL DEFAULT 1,
    subject              TEXT,
    ended_at             TEXT,
    model                TEXT,
    model_from           TEXT CHECK (model_from IS NULL OR model_from IN ('open','client')),
    model_at             TEXT,
    nokeep_at            TEXT,     -- when a prompt marked the whole session not to keep (#no-session, marks.py)
    focus_on             INTEGER NOT NULL DEFAULT 0   -- focus mode (layout 24): 1 while the session reads its own project
);

-- The working page, retired in store layout 15: nothing writes here since, and the rows stay as history beside the
-- page snapshot records (records with system = 'page').
CREATE TABLE IF NOT EXISTS pages (
    session    TEXT PRIMARY KEY,
    text       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS turns (
    tid        INTEGER PRIMARY KEY,
    session    TEXT NOT NULL,
    n          INTEGER NOT NULL,
    prompt     TEXT NOT NULL DEFAULT '',
    reply      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    model      TEXT,
    nokeep     INTEGER NOT NULL DEFAULT 0,   -- 1: marked not to keep (marks.py); its prompt and reply stay empty
    UNIQUE (session, n)
);
CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5(
    prompt, reply, content='turns', content_rowid='tid', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS turns_ai AFTER INSERT ON turns BEGIN
    INSERT INTO turns_fts(rowid, prompt, reply) VALUES (new.tid, new.prompt, new.reply);
END;
CREATE TRIGGER IF NOT EXISTS turns_ad AFTER DELETE ON turns BEGIN
    INSERT INTO turns_fts(turns_fts, rowid, prompt, reply) VALUES ('delete', old.tid, old.prompt, old.reply);
END;
CREATE TRIGGER IF NOT EXISTS turns_au AFTER UPDATE ON turns BEGIN
    INSERT INTO turns_fts(turns_fts, rowid, prompt, reply) VALUES ('delete', old.tid, old.prompt, old.reply);
    INSERT INTO turns_fts(rowid, prompt, reply) VALUES (new.tid, new.prompt, new.reply);
END;

CREATE TABLE IF NOT EXISTS turns_archive (
    aid         INTEGER PRIMARY KEY,
    session     TEXT NOT NULL,
    n           INTEGER NOT NULL,
    prompt      TEXT NOT NULL DEFAULT '',
    reply       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    archived_at TEXT NOT NULL,
    model       TEXT,
    nokeep      INTEGER NOT NULL DEFAULT 0,
    UNIQUE (session, n)
);
CREATE VIRTUAL TABLE IF NOT EXISTS turns_archive_fts USING fts5(
    prompt, reply, content='turns_archive', content_rowid='aid', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS turns_archive_ai AFTER INSERT ON turns_archive BEGIN
    INSERT INTO turns_archive_fts(rowid, prompt, reply) VALUES (new.aid, new.prompt, new.reply);
END;
CREATE TRIGGER IF NOT EXISTS turns_archive_ad AFTER DELETE ON turns_archive BEGIN
    INSERT INTO turns_archive_fts(turns_archive_fts, rowid, prompt, reply) VALUES ('delete', old.aid, old.prompt, old.reply);
END;
CREATE TRIGGER IF NOT EXISTS turns_archive_au AFTER UPDATE ON turns_archive BEGIN
    INSERT INTO turns_archive_fts(turns_archive_fts, rowid, prompt, reply)
    VALUES ('delete', old.aid, old.prompt, old.reply);
    INSERT INTO turns_archive_fts(rowid, prompt, reply) VALUES (new.aid, new.prompt, new.reply);
END;

CREATE TABLE IF NOT EXISTS import_seen (
    origin_file TEXT NOT NULL,
    origin_line INTEGER NOT NULL,
    record_id   TEXT NOT NULL,
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (origin_file, origin_line)
);

-- Codex identity survives archival of the text. Claude's counter path is unchanged.
CREATE TABLE IF NOT EXISTS codex_turns (
    session       TEXT NOT NULL,
    turn_id       TEXT NOT NULL,
    n             INTEGER NOT NULL,
    prompt_hash   TEXT,
    reply_hash    TEXT,
    interrupted   INTEGER NOT NULL DEFAULT 0,
    completion_noted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (session, turn_id),
    UNIQUE (session, n)
);
CREATE TABLE IF NOT EXISTS codex_events (
    session       TEXT NOT NULL,
    event_id      TEXT NOT NULL,
    turn_id       TEXT NOT NULL,
    event         TEXT NOT NULL,
    payload_hash  TEXT NOT NULL,
    n             INTEGER NOT NULL,
    stored        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    PRIMARY KEY (session, event_id)
);

-- A failed job stays a row for good. Since layout 15 it carries its clear mark, cleared_at and cleared_by: set by a
-- later job of the same kind and target that finishes ("job N"), or by hand ("by hand: reason").
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('enrich','checkpoint','ingest','archive','link_check')),
    target        TEXT NOT NULL,
    state         TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','done','failed')),
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    created_at    TEXT NOT NULL,
    done_at       TEXT,
    priority      INTEGER NOT NULL DEFAULT 0,
    run_after     TEXT,
    started_at    TEXT,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cleared_at    TEXT,
    cleared_by    TEXT
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, created_at);

CREATE TABLE IF NOT EXISTS calls (
    id            INTEGER PRIMARY KEY,
    job_id        INTEGER,
    purpose       TEXT NOT NULL,
    model         TEXT NOT NULL,
    effort        TEXT,
    key_label     TEXT,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd      REAL,
    outcome       TEXT NOT NULL,
    detail        TEXT,
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS calls_created ON calls(created_at);

-- Every time a write turned out to be a record already stored: who wrote it again, when,
-- from which turns, and its wording when that differs. Append only; the count on the record
-- is the total, this is where each one came from.
CREATE TABLE IF NOT EXISTS sightings (
    id          INTEGER PRIMARY KEY,
    record_id   TEXT NOT NULL,
    how         TEXT,
    similarity  REAL,
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    source      TEXT,
    refs        TEXT NOT NULL DEFAULT '[]',
    text        TEXT,
    created_at  TEXT NOT NULL,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE INDEX IF NOT EXISTS sightings_record ON sightings(record_id, created_at);

-- The receipt of one stretch's ingest (schema 17): written in the same transaction as the stretch's records,
-- sightings, links and counts, also when the reply held nothing to keep. It is the only thing that says a stretch
-- was read. A record that names the same turns says nothing about that: a session can write one by hand.
-- outcome: written (a record or a sighting came of it), empty (the reply held nothing to keep), earlier (the
-- stretch was read before receipts were kept), split (its reply ran out of room: its two halves were queued in the
-- same transaction, and each leaves a receipt of its own), open (its records are in, and the judge's comparisons of
-- them are still owed: its job is not done, and settle_ingest makes it written). records: the ids of the records it
-- wrote, for the follow-up work.
CREATE TABLE IF NOT EXISTS ingest_receipts (
    session        TEXT NOT NULL,
    turns_from     INTEGER NOT NULL,
    turns_to       INTEGER NOT NULL,
    outcome        TEXT NOT NULL,
    records        TEXT NOT NULL DEFAULT '[]',
    sightings      INTEGER NOT NULL DEFAULT 0,
    at             TEXT NOT NULL,
    job            INTEGER,
    model          TEXT,
    prompt_version TEXT,
    PRIMARY KEY (session, turns_from, turns_to)
);

-- Links between entries (schema 8). One row per link, from the entry that makes the claim to the entry it is
-- about: a newer record updates an older one, an entry challenges or supports another, a summary summarizes
-- each of its sources, and two entries may be related. Who proposed it (the writer, a rule or the model), how
-- sure (its source), why (basis), when, and the session and client when a session made it go with it. Nothing
-- here is deleted: undoing a link marks it reversed, with who undid it, when and why, and the row stays. At most
-- one live link of a kind joins two entries. A live update or challenge sets where the two sit in search (the
-- ranker's link order, engine/ranker.py); no other kind of link changes how search ranks.
CREATE TABLE IF NOT EXISTS links (
    lid              INTEGER PRIMARY KEY,
    id               TEXT NOT NULL UNIQUE,
    kind             TEXT NOT NULL CHECK (kind IN ('updates','challenges','related','supports','summarizes')),
    from_id          TEXT NOT NULL,
    to_id            TEXT NOT NULL,
    proposed_by      TEXT NOT NULL CHECK (proposed_by IN ('writer','rule','model')),
    source           TEXT NOT NULL CHECK (source IN ('stated','verified','inferred')),
    basis            TEXT NOT NULL DEFAULT '',
    session          TEXT,
    surface          TEXT,
    created_at       TEXT NOT NULL,
    confirmed_by     TEXT CHECK (confirmed_by IS NULL OR confirmed_by IN ('writer','rule','model')),
    confirmed_at     TEXT,
    reversed_by      TEXT CHECK (reversed_by IS NULL OR reversed_by IN ('writer','rule','model')),
    reversed_at      TEXT,
    reversed_session TEXT,
    reversed_basis   TEXT NOT NULL DEFAULT '',
    model            TEXT,
    model_from       TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background')),
    reversed_model   TEXT,
    confirmed_model  TEXT,
    confirmed_basis  TEXT NOT NULL DEFAULT '',
    checked_prompt   TEXT,
    CHECK (from_id != to_id)
);
CREATE INDEX IF NOT EXISTS links_from ON links(from_id, kind);
CREATE INDEX IF NOT EXISTS links_to ON links(to_id, kind);
CREATE UNIQUE INDEX IF NOT EXISTS links_live ON links(kind, from_id, to_id) WHERE reversed_at IS NULL;

-- The OAuth door (schema 7): the ChatGPT connector's clients, each approval as a grant, and every
-- code and token as a hash. Nothing here is deleted: a used code, a rotated refresh token and a revoked grant
-- stay as rows. oauth.py owns these tables.
CREATE TABLE IF NOT EXISTS oauth_clients (
    id            TEXT PRIMARY KEY,
    name          TEXT,
    redirect_uris TEXT NOT NULL,
    auth_method   TEXT NOT NULL CHECK (auth_method IN ('none','client_secret_post','client_secret_basic')),
    secret_hash   TEXT,
    created_at    TEXT NOT NULL,
    last_seen     TEXT
);
CREATE TABLE IF NOT EXISTS oauth_grants (
    id          TEXT PRIMARY KEY,
    client_id   TEXT NOT NULL REFERENCES oauth_clients(id),
    scope       TEXT NOT NULL,
    resource    TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    revoked_at  TEXT,
    revoked_by  TEXT
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
    hash         TEXT PRIMARY KEY,
    grant_id     TEXT NOT NULL REFERENCES oauth_grants(id),
    kind         TEXT NOT NULL CHECK (kind IN ('code','access','refresh')),
    redirect_uri TEXT,
    challenge    TEXT,
    expires_at   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    used_at      TEXT,
    replaced_at  TEXT,
    last_used_at TEXT,
    uses         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS oauth_tokens_grant ON oauth_tokens(grant_id, kind);

-- The bulletin board (board.py, store layout 13): the user's decisions, tasks, projects and, from layout 19, posts.
-- closed_at is set while the item's status is a closed one; it leaves the board and stays here. Nothing is deleted.
CREATE TABLE IF NOT EXISTS board_items (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL CHECK (type IN ('decision','task','project','post')),
    name        TEXT NOT NULL,
    status      TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    subject     TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    closed_at   TEXT
);
-- Every change to an item, with the user's words that asked for it and whether they were found among the
-- session's own prompts (1 found, 0 not found, NULL when the session keeps none to check), and the model that wrote
-- it with how that is known.
CREATE TABLE IF NOT EXISTS board_changes (
    cid         INTEGER PRIMARY KEY,
    item        TEXT NOT NULL REFERENCES board_items(id),
    at          TEXT NOT NULL,
    what        TEXT NOT NULL CHECK (what IN ('added','status','name','description','subject')),
    before      TEXT,
    after       TEXT,
    quote       TEXT NOT NULL,
    quote_found INTEGER,
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE INDEX IF NOT EXISTS board_changes_item ON board_changes(item, cid);
-- An item's links (store layout 19): each one of board.LINK_KINDS with a title and an address, in the order given when
-- the item was made, and never changed after.
CREATE TABLE IF NOT EXISTS board_links (
    item        TEXT NOT NULL REFERENCES board_items(id),
    n           INTEGER NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('document','repo','pr','page','issue','commit','branch','file','release',
                                              'site','dataset','entry','record','item','session','chat','meeting',
                                              'other')),
    title       TEXT NOT NULL,
    address     TEXT NOT NULL,
    PRIMARY KEY (item, n)
);
-- A journal note's status (store layout 20): open until a change says otherwise, every change a row here and
-- nothing overwritten. how is stamped (seen, by the server, when a session the note is for is shown it) or set (by a
-- session, through note_status).
CREATE TABLE IF NOT EXISTS note_status (
    nid         INTEGER PRIMARY KEY,
    entry       TEXT NOT NULL REFERENCES journal(id),
    at          TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('open','in progress','on hold','seen','answered','closed')),
    how         TEXT NOT NULL CHECK (how IN ('stamped','set')),
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE INDEX IF NOT EXISTS note_status_entry ON note_status(entry, nid);
-- Further readings of a turn (store layout 21). A stretch's receipt says its turns were read; this says one of them
-- is read again, and why: middle, the middle of a long prompt or reply that readings before ingest-5 left out
-- (chronicle reread queues it); late, a Codex message that arrived after the turn was read. A row is due until its
-- reading is written, in the transaction that writes its records, so each is read once. chars is how much text the
-- reading holds that no model had been given.
CREATE TABLE IF NOT EXISTS turn_readings (
    session        TEXT NOT NULL,
    n              INTEGER NOT NULL,
    reading        TEXT NOT NULL CHECK (reading IN ('middle','late')),
    state          TEXT NOT NULL CHECK (state IN ('due','written','empty')),
    chars          INTEGER NOT NULL DEFAULT 0,
    records        TEXT NOT NULL DEFAULT '[]',
    sightings      INTEGER NOT NULL DEFAULT 0,
    queued_at      TEXT NOT NULL,
    at             TEXT,
    job            INTEGER,
    model          TEXT,
    prompt_version TEXT,
    PRIMARY KEY (session, n, reading)
);
CREATE INDEX IF NOT EXISTS turn_readings_state ON turn_readings(state, session, n);
-- Pins (store layout 22): every pin and unpin of a record or a journal entry, with the user's words that asked for it:
-- the quote, which the server held against the pin rule (pinrule.py) before it allowed it, the turn of the session
-- those words were typed in and the sentence that holds them; the project the pin names if any; and who wrote it.
-- moved names the other record when a pin moved from a pinned record to the one that replaced it: the old record's
-- unpin names the new record, and the new record's pin the old. A record's pinned column holds its state; a journal
-- entry's state is its latest event here.
CREATE TABLE IF NOT EXISTS pin_events (
    pid         INTEGER PRIMARY KEY,
    entry       TEXT NOT NULL,
    action      TEXT NOT NULL CHECK (action IN ('pin','unpin')),
    project     TEXT,
    quote       TEXT NOT NULL,
    at          TEXT NOT NULL,
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background')),
    turn        INTEGER,
    sentence    TEXT,
    moved       TEXT
);
CREATE INDEX IF NOT EXISTS pin_events_entry ON pin_events(entry, pid);
CREATE INDEX IF NOT EXISTS pin_events_words ON pin_events(session, turn);
-- Refused pins (store layout 23): every pin or unpin a seat asked for that the server refused (the pin rule), so
-- that the user can see what was tried. entry is what it was for: the entry named, or the record a write stored
-- unpinned. surface is the named session's, caller the surface the caller's client name gave.
CREATE TABLE IF NOT EXISTS pin_refusals (
    fid         INTEGER PRIMARY KEY,
    entry       TEXT,
    action      TEXT NOT NULL CHECK (action IN ('pin','unpin')),
    tool        TEXT NOT NULL,
    quote       TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL,
    at          TEXT NOT NULL,
    session     TEXT,
    surface     TEXT,
    caller      TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE INDEX IF NOT EXISTS pin_refusals_at ON pin_refusals(at, fid);
-- A subject's color on the pages (store layout 25): one row per change, on the user's words, with who made it. The
-- newest row of a subject is its color; nothing is written over or deleted, and gray, a row like any other, takes a
-- subject back. color is a name of colors.CHOICES when it is written; a page shows any name outside the list gray.
CREATE TABLE IF NOT EXISTS subject_colors (
    cid         INTEGER PRIMARY KEY,
    subject     TEXT NOT NULL,
    color       TEXT NOT NULL,
    at          TEXT NOT NULL,
    quote       TEXT NOT NULL,
    quote_found INTEGER,
    session     TEXT,
    surface     TEXT,
    seat        TEXT,
    model       TEXT,
    model_from  TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))
);
CREATE INDEX IF NOT EXISTS subject_colors_subject ON subject_colors(subject, cid);
-- Transport sessions (store layout 26): one row for each Mcp-Session-Id the server gave at an MCP initialize, with the
-- name and version the client gave there and the protocol the server answered, so that a restart or an update
-- forgets none of them: a client that keeps its id through one still tells the server which client it is
-- (mcp_http.surface_from_client, the surface hint). A name or a version is kept only past the credential gate, to
-- its first 200 characters, made visible (store.visible: each character a person cannot see, a line break among
-- them, as an escape). last_seen moves at most once a minute. Nothing is deleted: DELETE /mcp sets ended_at,
-- and an ended id is served as one the server never gave.
CREATE TABLE IF NOT EXISTS transport_sessions (
    tid            INTEGER PRIMARY KEY,
    id             TEXT NOT NULL UNIQUE,
    client_name    TEXT,
    client_version TEXT,
    protocol       TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    ended_at       TEXT
);
"""


# Indexes on columns that a migration adds: created after the migrations have run.
POST_MIGRATION_SCHEMA = """
CREATE INDEX IF NOT EXISTS journal_subject ON journal(subject, kind, created_at);
CREATE INDEX IF NOT EXISTS jobs_claim ON jobs(state, priority, id);
"""

# The columns store layout 10 adds to a store made before it, each as SCHEMA above defines it for a new store.
_ENTRY_MODEL_FROM = "TEXT CHECK (model_from IS NULL OR model_from IN ('write','open','client','background'))"
_PROVENANCE_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    "records": (("model", "TEXT"), ("model_from", _ENTRY_MODEL_FROM), ("prompt_version", "TEXT")),
    "journal": (("model", "TEXT"), ("model_from", _ENTRY_MODEL_FROM), ("prompt_version", "TEXT")),
    "sessions": (("model", "TEXT"),
                 ("model_from", "TEXT CHECK (model_from IS NULL OR model_from IN ('open','client'))"),
                 ("model_at", "TEXT")),
    "turns": (("model", "TEXT"),),
    "turns_archive": (("model", "TEXT"),),
    "sightings": (("model", "TEXT"), ("model_from", _ENTRY_MODEL_FROM)),
    "links": (("model", "TEXT"), ("model_from", _ENTRY_MODEL_FROM), ("reversed_model", "TEXT")),
}


class StoreError(Exception):
    """A store operation could not be completed. The message says why."""


class IngestDone(StoreError):
    """A stretch's ingest was asked to write turns that hold a receipt already: another run wrote them first, and
    this one wrote nothing."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class PinTaken(StoreError):
    """The user's sentence names no id, so it covers one entry, and it already pinned or unpinned another: *entry*.
    A second entry needs its own instruction."""

    def __init__(self, entry: str):
        super().__init__(f"the user's words already cover {entry}, and one instruction covers one entry")
        self.entry = entry


class PinStale(StoreError):
    """The user's words were read in a prompt that is no longer the session's newest, or whose text is no longer
    what it was: the user has written since. An instruction counts in the turn it is given, so nothing is pinned,
    unpinned or replaced on them."""

    def __init__(self) -> None:
        super().__init__("the user has written since these words were read: they are no longer in this session's "
                         "newest prompt, and an instruction counts in the turn it is given")


def words_held(prompt: str) -> str:
    """What a prompt's text is known by, for PinWords.held: the store compares it inside the write."""
    return hashlib.sha256(prompt.encode("utf-8", "surrogatepass")).hexdigest()


@dataclass(frozen=True)
class PinWords:
    """The user's words a pin or an unpin was allowed on (pinrule.py), as its event keeps them: the *quote* the
    session gave, the *turn* of the session they were typed in and the *sentence* that holds them. *single*: that
    sentence names no id, so it covers one entry, and the store refuses a second entry on it (PinTaken).

    *replace*: the sentence says to replace a pinned record, not only to pin: the store moves a pin from a pinned
    record to the one that replaces it on such words alone. *held*: what the prompt the words were read in is known
    by (words_held). With it the store holds the words again inside its write, against the prompt that is newest
    then (PinStale). Every pin a tool makes carries it; words with none are taken as given, which is for a caller
    that holds no prompt, such as a test of the store."""
    quote: str
    turn: int | None = None
    sentence: str | None = None
    single: bool = False
    replace: bool = False
    held: str | None = None


def iso(dt: datetime | None = None) -> str:
    """ISO 8601 in UTC with microseconds and a Z suffix, so two writes in one
    second still order, and "since the last read" never misses a same-second write."""
    dt = dt or utcnow()
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(5)}"


def _json_list(value: Any) -> str:
    if value is None:
        return "[]"
    if isinstance(value, str):
        value = [value]
    return json.dumps([str(v) for v in value], ensure_ascii=False)


def _json_object(value: Any) -> dict[str, Any] | None:
    if not value:
        return None
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _enrichment_columns(enrichment: Mapping[str, Any] | None) -> tuple[str, str, str, str | None, str | None]:
    """What an entry's INSERT gives gist, keywords, search_queries, enrichment and enriched_at: the metadata
    that came with the entry (a session's own, enrich.from_session), or nothing."""
    if not enrichment:
        return "", "", "", None, None
    return (str(enrichment.get("gist") or ""), "\n".join(enrichment.get("keywords") or ()),
            "\n".join(enrichment.get("search_queries") or ()), json.dumps(enrichment, ensure_ascii=False), iso())


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    for key in ("tags", "refs", "categories"):
        if key in out and isinstance(out[key], str):
            try:
                out[key] = json.loads(out[key])
            except ValueError:
                out[key] = []
    return out


# What visible() shows as an escape besides a backslash and each character Python does not count as printable: each
# character Unicode calls default ignorable that Python counts as printable, the five blank symbols, and each mark
# that draws nothing of its own and only changes the letters beside it. Each of them shows nothing on
# its own. The marks are a list by name: Python carries no property that picks them out, so one a later Unicode adds
# is added here.
_UNSEEN_PRINTABLE = frozenset(chr(code) for first, last in (
    (0x034F, 0x034F),           # combining grapheme joiner
    (0x115F, 0x1160),           # Hangul choseong and jungseong fillers
    (0x17B4, 0x17B5),           # Khmer inherent vowels aq and aa
    (0x180B, 0x180D),           # Mongolian free variation selectors one to three
    (0x180F, 0x180F),           # Mongolian free variation selector four
    (0x3164, 0x3164),           # Hangul filler
    (0xFE00, 0xFE0F),           # variation selectors 1 to 16
    (0xFFA0, 0xFFA0),           # halfwidth Hangul filler
    (0xE0100, 0xE01EF),         # variation selectors 17 to 256
    (0x2800, 0x2800),           # Braille pattern blank, a blank symbol
    (0x1D159, 0x1D159),         # musical symbol null notehead, a blank symbol
    (0x13441, 0x13442),         # Egyptian hieroglyph full blank and half blank, blank symbols
    (0x16FE4, 0x16FE4),         # Khitan small script filler, a blank symbol
    # The marks Unicode calls invisible stackers (Indic_Syllabic_Category=Invisible_Stacker): the 13 of Unicode
    # 15.1, and the one Unicode 16 adds, which a Python with an earlier Unicode counts as unassigned.
    (0x1039, 0x1039),           # Myanmar sign virama
    (0x17D2, 0x17D2),           # Khmer sign coeng
    (0x1A60, 0x1A60),           # Tai Tham sign sakot
    (0x1BAB, 0x1BAB),           # Sundanese sign virama
    (0xAAF6, 0xAAF6),           # Meetei Mayek virama
    (0x10A3F, 0x10A3F),         # Kharoshthi virama
    (0x11133, 0x11133),         # Chakma virama
    (0x113D0, 0x113D0),         # Tulu-Tigalari conjoiner, from Unicode 16
    (0x1193E, 0x1193E),         # Dives Akuru virama
    (0x11A47, 0x11A47),         # Zanabazar Square subjoiner
    (0x11A99, 0x11A99),         # Soyombo subjoiner
    (0x11D45, 0x11D45),         # Masaram Gondi virama
    (0x11D97, 0x11D97),         # Gunjala Gondi virama
    (0x11F42, 0x11F42),         # Kawi conjoiner
    # Two more that draw nothing of their own and change the character before them.
    (0x1107F, 0x1107F),         # Brahmi number joiner
    (0x1BC9D, 0x1BC9D),         # Duployan thick letter selector
) for code in range(first, last + 1))
_SHORT_ESCAPES = {"\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _escape(char: str) -> str:
    if char != "\\" and char.isprintable() and char not in _UNSEEN_PRINTABLE:
        return char
    code = ord(char)
    return _SHORT_ESCAPES.get(char) or (f"\\x{code:02x}" if code < 0x100 else
                                        f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}")


def visible(text: str) -> str:
    """*text* as one line with nothing in it a person cannot see: a client's name or version as the store keeps it,
    and each piece of text a client sent as a log line writes it.
    Shown as an escape:

    - each character Python does not count as printable (str.isprintable): Unicode's Other categories, which are the
      control characters (C0, DEL and C1, line breaks among them), the format characters (the zero width space,
      joiner and non-joiner, the direction marks, embeddings, overrides and isolates, the byte order mark, the soft
      hyphen, the tags and the like), lone surrogates, private use characters and unassigned code points; and its
      Separators but the plain space (the line and paragraph separators, and every other space, the no-break space
      among them);
    - each character Unicode calls default ignorable that Python counts as printable: the combining grapheme joiner
      (U+034F), the Hangul fillers (U+115F, U+1160, U+3164 and U+FFA0), the Khmer inherent vowels (U+17B4 and
      U+17B5), the Mongolian free variation selectors (U+180B to U+180D and U+180F) and the variation selectors
      (U+FE00 to U+FE0F and U+E0100 to U+E01EF);
    - the five blank symbols: Braille pattern blank (U+2800), musical symbol null notehead (U+1D159), Egyptian
      hieroglyph full blank (U+13441), Egyptian hieroglyph half blank (U+13442) and Khitan small script filler
      (U+16FE4), which only sets how the signs beside it are laid out;
    - each mark that draws nothing of its own and only changes the letters beside it, as the zero width joiner and
      non-joiner do. Those are the marks Unicode calls invisible stackers, which stack or join the letters beside
      them: Myanmar sign virama (U+1039), Khmer sign coeng (U+17D2), Tai Tham sign sakot (U+1A60), Sundanese sign
      virama (U+1BAB), Meetei Mayek virama (U+AAF6), Kharoshthi virama (U+10A3F), Chakma virama (U+11133),
      Tulu-Tigalari conjoiner (U+113D0), Dives Akuru virama (U+1193E), Zanabazar Square subjoiner (U+11A47), Soyombo
      subjoiner (U+11A99), Masaram Gondi virama (U+11D45), Gunjala Gondi virama (U+11D97) and Kawi conjoiner
      (U+11F42); and two more, Brahmi number joiner (U+1107F) and Duployan thick letter selector (U+1BC9D). Everyday
      Khmer and Burmese words hold such a mark, so a name written in either shows an escape where the mark stands;
    - and each backslash, as two.

    The escapes are \\n, \\r and \\t; \\x and two hex digits below U+0100; \\u and four up to U+FFFF; and \\U and
    eight past it. Every other character, the plain space among them, is kept as given, so the escapes read back to
    exactly the text given and nothing is dropped."""
    if text.isprintable() and "\\" not in text and _UNSEEN_PRINTABLE.isdisjoint(text):
        return text
    return "".join(map(_escape, text))


_ESCAPE = re.compile(r"\\(\\|[nrt]|x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8})")
_ESCAPED_SHORT = {shown[1:]: char for char, shown in _SHORT_ESCAPES.items()}


def _unescape(match: re.Match[str]) -> str:
    body = match.group(1)
    if body in _ESCAPED_SHORT:
        return _ESCAPED_SHORT[body]
    code = int(body[1:], 16)
    return chr(code) if code < 0x110000 else match.group(0)       # no character has that number: left as it is


def as_given(shown: str) -> str:
    """What visible() was given, read back from what it showed: each escape as the one character it stands for.
    The surface hint reads a kept client's name through this (mcp_http.TransportSession.surface), so the letters and
    digits of an escape are never read as part of a client's word: the zero width non-joiner before "laude-code" is kept
    as \\u200claude-code, which would otherwise read as Claude Code."""
    return _ESCAPE.sub(_unescape, shown)


def short_id(value: Any) -> str:
    """The first 8 characters of an id, as a log line names it, made visible (visible()). A session's id is the one
    its client gave at a hook or a call, kept as given, so a line break in it would otherwise split the line."""
    return visible(str(value)[:8])


def _week_rows(records: Mapping[str, int], journal: Mapping[str, int], weeks: int,
               now: datetime) -> list[tuple[str, int, int]]:
    """(the Monday a week starts, records, journal entries) for each of the last *weeks* weeks up to *now*'s,
    oldest first, a week with nothing in it included. *records* and *journal* are counts by Monday, as
    YYYY-MM-DD; a count dated after *now*'s week is left out."""
    this_week = now.date() - timedelta(days=now.weekday())
    first = this_week - timedelta(weeks=max(weeks, 1) - 1)
    rows = []
    week = first
    while week <= this_week:
        key = week.isoformat()
        rows.append((key, int(records.get(key, 0)), int(journal.get(key, 0))))
        week += timedelta(weeks=1)
    return rows


_ADDRESS_EVERYONE = frozenset({"", "all", "all sessions", "everyone"})
_ADDRESS_NOISE = frozenset({"the", "for", "a", "session", "sessions", "seat", "seats", "all", "to"})
_ADDRESS_WORD = re.compile(r"[a-z0-9][a-z0-9_-]*")
# Words that never name a project: the Claude surfaces' own, which "the Claude Code session" carries.
_NOT_A_PROJECT = frozenset({"code", "chat", "claude"})
# A word of a label or of a project's name, as the project rule reads it: letters, digits, underscores, dots and dashes.
_NAME_WORD = re.compile(r"[\w.-]+")

# The five surfaces a session is opened from, in a fixed order: the word each is stored as, and the
# name the journal page and the tools give it. Three OpenAI surfaces, then the two Claude ones.
SEATS = {"codex": "Codex", "chatgpt": "GPT Chat", "work": "GPT Work", "chat": "Claude Chat", "code": "Claude Code"}
# Every spelling of one of them a caller may give, compared lowercased with its words joined by single spaces: the
# word, the name, and an older spelling of GPT Work.
_SEAT_SPELLINGS = {**{word: word for word in SEATS}, **{name.lower(): word for word, name in SEATS.items()},
                   "chatgpt work": "work"}
_SEAT_SPLIT = re.compile(r"[\s_-]+")


def seat_word(value: str | None) -> str:
    """The word a surface is stored as: one of the five from its word or its name ("GPT Work", "gpt-work" and
    "work" are all work); any other value as letters, digits and dashes, 20 at most, the shape a hook's surface
    label has; "unknown" for nothing."""
    text = " ".join(part for part in _SEAT_SPLIT.split(str(value or "").strip().lower()) if part)
    if text in _SEAT_SPELLINGS:
        return _SEAT_SPELLINGS[text]
    word = re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:20].strip("-")
    return word or "unknown"


def for_label(for_: str | None) -> str:
    """The human form of a journal entry's addressee."""
    label = (for_ or "").strip()
    low = label.lower()
    if low in _ADDRESS_EVERYONE:
        return "all sessions"
    seat = _SEAT_SPELLINGS.get(" ".join(part for part in _SEAT_SPLIT.split(low) if part))
    if seat:
        return f"{SEATS[seat]} sessions"
    if re.fullmatch(r"s_[a-z0-9]{4}", low) or re.fullmatch(r"[0-9a-f-]{32,36}", low):
        return f"session {short_session(label)}"
    return label


def short_session(session_id: str | None) -> str:
    """A session id as the trailer shows it: short ids whole, long ids by their first eight characters."""
    if not session_id:
        return "none"
    return session_id if len(session_id) <= 12 else session_id[:8]


def _surface_named(low: str) -> str:
    """What a whole label names as a surface: the label without a for or the in front, or a session(s) or seat(s)
    behind ("for the GPT Work sessions" is gpt work)."""
    return re.sub(r"\s+(?:sessions?|seats?)$", "", re.sub(r"^(?:for\s+)?(?:the\s+)?", "", low))


def names_session(for_: str | None, session: Mapping[str, Any] | None) -> bool:
    """Whether *for_* names *session* by its id: the whole label, or one word of it, is the session's id or the eight
    characters a listing prints for it (short_session). "5a4b3c2d", "session 5a4b3c2d" and "port 5a4b3c2d, setup
    9e8d7c6b" each name the session whose long id begins 5a4b3c2d, and the last names 9e8d7c6b's too. Capitals count
    on neither side."""
    sid = str((session or {}).get("id") or "").strip().lower()
    if not sid:
        return False
    low = (for_ or "").strip().lower()
    named = {low, *_ADDRESS_WORD.findall(low)}
    return sid in named or short_session(sid) in named


def _name_text(value: str | None) -> str:
    """A label or a project's name as the project rule reads it: lowercased, its words joined by single spaces, each
    without the dots, dashes and underscores at its ends. "For the Lantern-Guard seat." reads for the lantern-guard
    seat."""
    words = (word.strip("._-") for word in _NAME_WORD.findall(str(value or "").lower()))
    return " ".join(word for word in words if word)


def _names_project(label: str, project: str | None) -> bool:
    """Whether *label*, as _name_text reads it, names *project*: the project's whole name is in it, as a word of its
    own or as a hyphen-joined part of a longer word. "almanac-review" and "dev-harbor-almanac" each name almanac, and
    "the lantern-guard session" names lantern-guard, but "the Guard session" names no project: a part of a name is
    not the name. Nor is a piece of a word (the s of "the team's", the "it" inside website), or a part joined by a
    dot or an underscore ("lantern_guard" names neither lantern nor guard, nor lantern-guard). A name made only of
    words that never name a project, such as the, session or code, is never named."""
    name = _name_text(project)
    if not name or all(word in _ADDRESS_NOISE or word in _NOT_A_PROJECT for word in name.split(" ")):
        return False
    return re.search(r"(?:^|[ -])" + re.escape(name) + r"(?=$|[ -])", label) is not None


def addressed_to(for_: str | None, session: Mapping[str, Any] | None) -> bool:
    """Whether an entry addressed with *for_* is for *session*: everyone; the session by its id or the eight
    characters a listing prints for it, alone, after the word session or among other names (names_session); its
    surface by word or name ("the GPT Work session" reaches a session opened as work); or its project by its whole
    name, as a word of its own or as a hyphen-joined part of a longer word (_names_project): "the lantern-guard
    session" and "lantern-guard-review" reach a session on lantern-guard, and "the Guard session" reaches none."""
    low = (for_ or "").strip().lower()
    if low in _ADDRESS_EVERYONE:
        return True
    if session is None:
        return False
    if names_session(low, session):
        return True
    surface = str(session.get("surface") or "").lower()
    if surface and seat_word(_surface_named(low)) == seat_word(surface):
        return True
    subject = str(session.get("subject") or "")
    return bool(subject) and _names_project(_name_text(low), subject)


# The stretch rule. A stretch of a session's mirrored turns closes at *every* turns or when the clipped text of its
# turns reaches *limit*, whichever comes first: each prompt and each reply counts at most the clip the checkpoint
# prompt renders them at (mirror.TURN_CHARS). The hooks, the idle sweep and the redo plan with it from turn_sizes;
# the Codex queue plans inside its own transaction.
def plan_stretches(turns: Sequence[tuple[int, int]], every: int, limit: int, *, closed: bool) -> list[tuple[int, int]]:
    """Cut *turns*, (number, size) in order, into stretches, (from, to). With *closed* the turns left after the
    last full stretch make a stretch too (the end hook, the idle sweep); without it only full stretches count (the
    Stop hook, the Codex hooks), and the rest wait for more turns."""
    out: list[tuple[int, int]] = []
    start: int | None = None
    count = size = 0
    for n, chars in turns:
        if start is None:
            start, count, size = int(n), 0, 0
        count += 1
        size += int(chars)
        if count >= every or size >= limit:
            out.append((start, int(n)))
            start = None
    if start is not None and closed:
        out.append((start, int(turns[-1][0])))
    return out


def fts_quote(term: str) -> str:
    """Quote one term for an FTS5 MATCH expression."""
    return '"' + term.replace('"', '""') + '"'


def fts_or_query(terms: Iterable[str], column: str | None = None) -> str:
    """An FTS5 MATCH expression that matches any of *terms*, optionally in one column."""
    quoted = [fts_quote(t) for t in terms if t]
    if not quoted:
        return ""
    body = " OR ".join(quoted)
    return f"{column} : ({body})" if column else f"({body})"


def _tag_filter_sql(column: str, tags: Sequence[str]) -> tuple[str, list[str]]:
    """Any-of match on a JSON array column."""
    marks = ",".join("?" for _ in tags)
    return (
        f"EXISTS (SELECT 1 FROM json_each({column}) WHERE lower(json_each.value) IN ({marks}))",
        [t.lower() for t in tags],
    )


# 1 for an entry the server wrote from the mirror (tagged auto), else 0.
_AUTO_SQL = "EXISTS (SELECT 1 FROM json_each({tags}) WHERE json_each.value = 'auto')"

# Journal entries after a place in newest-first order (created_at DESC, jid DESC); params: created_at,
# created_at, jid. The jid settles two entries written in the same instant, so a page never skips one.
_BEFORE_SQL = "(created_at < ? OR (created_at = ? AND jid < ?))"


POSTED_TAG = "posted"      # not a stored tag: the entries filed (item:<id>) under an item still on the board
EXACT_MARK = "="           # in front of a tag in a filter: the tag as it was stored, whatever else the word means
TAG_MAX = 80               # the characters of a tag a write keeps (tools._list)


def tag_filter(raw: str | None) -> str | None:
    """A tag to filter the journal by, read the way a write keeps a tag: no # in front, lowercase, TAG_MAX
    characters at most. So every tag a session can write can be asked for, c++ and café among them. An = in front
    asks for the tag exactly as it was stored (EXACT_MARK), which is how an entry that carries the word posted as
    a plain tag is still reached. None for an empty one. Raises ValueError for one that is too long, or that holds
    a line break or another control character, which no tag is asked for with."""
    text = str(raw or "").strip()
    exact = text.startswith(EXACT_MARK)
    word = (text[len(EXACT_MARK):] if exact else text).strip().lstrip("#").lower()
    if not word:
        return None
    if len(word) > TAG_MAX:
        raise ValueError(f"a tag is {TAG_MAX} characters at most")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in word):
        raise ValueError("a tag holds no line break or control character")
    return (EXACT_MARK if exact else "") + word


def _tag_clause(tag: str | None) -> tuple[str, list[str]] | None:
    """Entries that carry *tag*, as it was stored (tags are kept lowercase); or, for POSTED_TAG, the entries filed
    under a board item that is not closed. With EXACT_MARK in front, always the tag as it was stored."""
    if not tag:
        return None
    if tag.startswith(EXACT_MARK):
        return "EXISTS (SELECT 1 FROM json_each(journal.tags) t WHERE t.value = ?)", [tag[len(EXACT_MARK):]]
    if tag == POSTED_TAG:
        return ("EXISTS (SELECT 1 FROM json_each(journal.tags) t JOIN board_items b ON t.value = 'item:' || b.id"
                " WHERE b.closed_at IS NULL)", [])
    return "EXISTS (SELECT 1 FROM json_each(journal.tags) t WHERE t.value = ?)", [tag]


def _surface_clause(surface: str | Sequence[str] | None) -> tuple[str, list[str]] | None:
    """Entries from one surface word, or from any of several (the journal page passes every word stored for one
    surface). An entry whose session never said is 'unknown', as the page shows it."""
    words = [surface] if isinstance(surface, str) else list(surface or ())
    if not words:
        return None
    return "COALESCE(surface, 'unknown') IN (%s)" % ",".join("?" for _ in words), words


# A checkpoint or ingest job's target is <session>:<from>-<to>. Trimming the digits and the dash off its
# end leaves "<session>:", whatever the session id holds, and what follows it starts with the stretch's first turn.
# This matches a job of job j's session that is not finished yet and comes before j: one whose turns start earlier,
# or that starts at the same turn and was queued first (a stretch's checkpoint, then its ingest). So a session's
# stretches are read in the order of their turns, whenever each was queued: the two halves of a stretch that was
# split are queued last and still run before the stretch that follows them.
_FIRST_TURN = "CAST(substr({j}.target, length(rtrim({j}.target, '0123456789-')) + 1) AS INTEGER)"
_EARLIER_IN_SESSION = (
    "SELECT 1 FROM jobs k WHERE k.kind IN ('checkpoint', 'ingest') AND k.state IN ('queued', 'running')"
    " AND k.id != j.id AND rtrim(k.target, '0123456789-') = rtrim(j.target, '0123456789-')"
    f" AND ({_FIRST_TURN.format(j='k')} < {_FIRST_TURN.format(j='j')}"
    f" OR ({_FIRST_TURN.format(j='k')} = {_FIRST_TURN.format(j='j')} AND k.id < j.id))"
)

_RECORD_SELECT = """
SELECT r.*,
       (SELECT s.id FROM records s WHERE s.supersedes = r.id ORDER BY s.created_at DESC LIMIT 1) AS superseded_by
FROM records r
"""


class Writing:
    """The store as one open write transaction sees it (Store.writing): the reads the duplicate check makes, and the
    writes that follow from them, on the transaction's own connection. SQLite lets one writer in at a time, so
    nothing another writer does can come between what was found and what is written. Two writes of one text at the
    same moment land as a record and a sighting of it, or as two projects' records with their link, whichever of
    them comes first; neither fails, and no link is missed."""

    def __init__(self, conn: sqlite3.Connection):
        self._conn = conn
        self.queued: list[str] = []         # the kinds of the jobs queued here: the listeners hear after the commit

    def get_record(self, record_id: str) -> dict[str, Any] | None:
        return row_dict(self._conn.execute(_RECORD_SELECT + " WHERE r.id = ?", (record_id,)).fetchone())

    def find_record_by_norm(self, text_norm: str, subject: str | None | bool = False) -> dict[str, Any] | None:
        return Store._find_record_by_norm(self._conn, text_norm, subject)

    def fuzzy_candidates(self, word_set: Iterable[str], limit: int = 100, *,
                         subject: str | None | bool = False) -> list[dict[str, Any]]:
        return Store._fuzzy_candidates(self._conn, word_set, limit, subject)

    def insert_record(self, *, enrich: bool = False, links: Sequence[Mapping[str, Any]] = (),
                      pin_words: PinWords | None = None, pin_project: str | None = None, **fields: Any) -> str:
        """Store.insert_record, in this transaction: the record, the links from it, its pin on record when it is
        written pinned (with *pin_words*, the user's words the caller checked, and *pin_project*), and its
        enrichment job."""
        written_id = Store._write_record(self._conn, links=links, pin_words=pin_words, pin_project=pin_project,
                                         **fields)
        if enrich and Store._queue_job(self._conn, "enrich", f"record:{written_id}") is not None:
            self.queued.append("enrich")
        return written_id

    def pin_taken(self, session: str | None, words: PinWords | None, action: str = "pin",
                  entry_id: str | None = None) -> str | None:
        """The other entry the user's sentence already pinned or unpinned, when it covers one entry only."""
        return Store._pin_taken(self._conn, entry_id, action, words, session)

    def words_current(self, session: str | None, words: PinWords | None) -> bool:
        """Whether the user's words are still in the session's newest prompt, as it reads now."""
        return Store._words_current(self._conn, session, words)

    def set_supersedes(self, record_id: str, supersedes: str, *, session: str | None,
                       pin_words: PinWords | None = None, fields: Mapping[str, Any] | None = None) -> str:
        """Store.set_supersedes, in this transaction."""
        return Store._set_supersedes(self._conn, record_id, supersedes, session, pin_words, fields)

    def bump_sighting(self, record_id: str, **details: Any) -> int:
        """Store.bump_sighting, in this transaction. Returns the record's count."""
        return Store._bump_sighting(self._conn, record_id, **details)

    def mark_origin_seen(self, origin_file: str, origin_line: int, record_id: str) -> None:
        """Store.mark_origin_seen, in this transaction: an imported line is marked with what became of it."""
        self._conn.execute(
            "INSERT OR IGNORE INTO import_seen (origin_file, origin_line, record_id, seen_at) VALUES (?, ?, ?, ?)",
            (origin_file, origin_line, record_id, iso()),
        )


# The two files SQLite keeps beside a store in write-ahead mode while it is open.
BESIDE = ("-wal", "-shm")


def owners_alone(db_path: Path) -> None:
    """Make the store its owner's alone. A new one is made here, empty, its owner's from
    the moment it exists, on every system (private.create), and SQLite makes the store in it; the two files it
    keeps beside it take its mode on a Mac or Linux, and the folder's protection on Windows. A store that cannot be
    made so (in a folder this account cannot write in, say) is not made at all, and the error says why. One an
    earlier version made is closed to every other account on a Mac or Linux, with the two beside it; on Windows it
    keeps what it has, its folder's protection. On a Mac or Linux a store reached through a link is the file the
    link points to, made or closed there, where SQLite keeps the two beside it. A file whose mode cannot be changed
    (another account's, say) is left as it is, and the store opens all the same."""
    if os.name != "nt":
        db_path = Path(os.path.realpath(db_path))
    try:
        os.close(private.create(db_path))
        return
    except FileExistsError:
        pass
    if os.name == "nt":
        return
    for path in (db_path, *(db_path.with_name(db_path.name + end) for end in BESIDE)):
        try:
            mode = stat.S_IMODE(path.stat().st_mode)
            if mode & 0o077:
                os.chmod(path, mode & ~0o077)
        except OSError:                 # not there, or not this account's to change
            continue


class Store:
    """All reads and writes go through here. Methods are synchronous and short."""

    def __init__(self, db_path: str | Path, *, secrets: Iterable[str] = ()):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        owners_alone(self.db_path)
        self.secrets: tuple[str, ...] = ()
        self.use_secrets(secrets)
        self._job_listeners: list[Callable[[str], None]] = []
        self._reading = threading.local()       # this thread's one connection while it is inside reading()
        # Transport sessions given, and ends of them, while another writer held the store: written by the next
        # transport session call that finds it free (_write_transports).
        self._transports_lock = threading.Lock()
        self._transports_unwritten: dict[str, dict[str, Any]] = {}
        self._transport_ends_unwritten: dict[str, str] = {}
        self.init_schema()

    def use_secrets(self, secrets: Iterable[str]) -> None:
        """The server's own tokens, from its configuration: masked by exact value in every turn written."""
        self.secrets = tuple(dict.fromkeys(s for s in secrets if s))

    # ------------------------------------------------------------------ connections

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        held = getattr(self._reading, "conn", None)
        if held is not None:                    # inside reading(): every read of this thread is of its one snapshot
            yield held
            return
        conn = sqlite3.connect(self.db_path, timeout=5.0, isolation_level=None, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA secure_delete=ON")     # what is removed is overwritten in the file, not left in it
            yield conn
        finally:
            conn.close()

    @staticmethod
    @contextmanager
    def transaction(conn: sqlite3.Connection, *, durable: bool = False) -> Iterator[sqlite3.Connection]:
        if durable:
            conn.execute("PRAGMA synchronous=FULL")
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            if conn.in_transaction:             # SQLite rolls one back by itself after some errors, a full disk
                conn.execute("ROLLBACK")        # among them; the error that stopped it is the one raised
            raise
        conn.execute("COMMIT")

    @contextmanager
    def reading(self) -> Iterator[None]:
        """One snapshot of the store for everything this thread reads inside it: a page built from several reads
        (which entries, how many, in what order) sees them all as of one moment, whatever is written meanwhile.
        For reading only. A write begun inside it fails, since its connection is in the middle of the read."""
        if getattr(self._reading, "conn", None) is not None:
            yield                                # inside one already: the same snapshot
            return
        with self.connect() as conn:
            conn.execute("BEGIN")                # the snapshot is taken at the first read and held to the end
            self._reading.conn = conn
            try:
                yield
            finally:
                self._reading.conn = None
                conn.execute("ROLLBACK")         # nothing was written: this only lets the snapshot go

    @contextmanager
    def writing(self) -> Iterator["Writing"]:
        """One write transaction with its reads inside it (Writing): for a write that first has to look, as the
        duplicate check does. The listeners hear of the jobs it queued once it has committed."""
        with self.connect() as conn:
            with self.transaction(conn):
                now = Writing(conn)
                yield now
        for kind in dict.fromkeys(now.queued):
            self._wake(kind)

    def init_schema(self) -> None:
        self._refuse_before_writing()
        with self.connect() as conn:
            # The whole start is one transaction, a new store's and a move's alike: cut short
            # anywhere, by an error or by the process killed, it leaves the store exactly as it was, and the next
            # start does all of it again. A store half made or half moved would hold what its layout does not, and
            # be refused at its next start (_refuse_before_writing). Two settings come first, while no transaction is
            # open. Autocommit mode, so that a script runs inside the transaction: in the default mode executescript
            # commits a transaction it finds open before it runs. And foreign keys off, since SQLite ignores the
            # switch inside a transaction: the move to layout 19 makes the board's items table again by SQLite's own
            # procedure, which needs them off, and checks the rows that point at those items before the start
            # commits. No other part of the start writes a row that points at another. The connection ends with
            # the start.
            conn.autocommit = True
            conn.execute("PRAGMA foreign_keys=OFF")
            with self.transaction(conn):
                self._start(conn)

    def _start(self, conn: sqlite3.Connection) -> None:
        """Everything the start writes, inside its one transaction: this build's SCHEMA, the moves from the store's
        layout to this build's, one at a time, and what every start fills in after them."""
        # The version first, before anything is written: a store from a newer build is refused as it stands,
        # with nothing of this build's SCHEMA made in it.
        known = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone()
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() if known else None
        if row is not None and int(row["value"]) > SCHEMA_VERSION:
            raise StoreError(
                f"the database is schema version {row['value']} and this build knows "
                f"version {SCHEMA_VERSION}; refusing to open it"
            )
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
            )
            conn.executescript(POST_MIGRATION_SCHEMA)
            self._secure_turn_index(conn)
            return
        version = int(row["value"])
        if version < 2:
            self._migrate_1_to_2(conn)
            conn.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
        if version < 3:
            self._migrate_2_to_3(conn)
            conn.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")
        if version < 4:
            # Schema 4: the sightings table, which SCHEMA (run first) creates. Nothing to move.
            conn.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")
        if version < 5:
            self._migrate_4_to_5(conn)
            conn.execute("UPDATE meta SET value = '5' WHERE key = 'schema_version'")
        if version < 6:
            # Schema 6 adds only Codex identity tables, created by SCHEMA above.
            # Existing Claude turns and counters need no rewrite.
            conn.execute("UPDATE meta SET value = '6' WHERE key = 'schema_version'")
        if version < 7:
            # Schema 7: the OAuth door's three tables, created by SCHEMA above. Nothing to move.
            conn.execute("UPDATE meta SET value = '7' WHERE key = 'schema_version'")
        if version < 8:
            # Schema 8: the links table, created by SCHEMA above. Nothing to move: no entry is linked yet.
            conn.execute("UPDATE meta SET value = '8' WHERE key = 'schema_version'")
        if version < 9:
            self._migrate_8_to_9(conn)
            conn.execute("UPDATE meta SET value = '9' WHERE key = 'schema_version'")
        if version < 10:
            self._migrate_9_to_10(conn)
            conn.execute("UPDATE meta SET value = '10' WHERE key = 'schema_version'")
        if version < 11:
            self._migrate_10_to_11(conn)
            conn.execute("UPDATE meta SET value = '11' WHERE key = 'schema_version'")
        if version < 12:
            # Schema 12: the passages table, created by SCHEMA above. _fill_passages below cuts every long entry.
            conn.execute("UPDATE meta SET value = '12' WHERE key = 'schema_version'")
        if version < 13:
            # Schema 13: the bulletin board's two tables, created by SCHEMA above. Nothing to move: no item yet.
            conn.execute("UPDATE meta SET value = '13' WHERE key = 'schema_version'")
        if version < 14:
            self._migrate_13_to_14(conn)
            conn.execute("UPDATE meta SET value = '14' WHERE key = 'schema_version'")
        if version < 15:
            self._migrate_14_to_15(conn)
            conn.execute("UPDATE meta SET value = '15' WHERE key = 'schema_version'")
        if version < 16:
            self._migrate_15_to_16(conn)
            conn.execute("UPDATE meta SET value = '16' WHERE key = 'schema_version'")
        if version < 17:
            self._migrate_16_to_17(conn)
            conn.execute("UPDATE meta SET value = '17' WHERE key = 'schema_version'")
        if version < 18:
            # Schema 18, each text once per project: SCHEMA, run above, made the new index, whose rule is looser
            # than the old one's, so every store already keeps it. The old index goes just below, at every start.
            conn.execute("UPDATE meta SET value = '18' WHERE key = 'schema_version'")
        if version < 19:
            self._migrate_18_to_19(conn)
            conn.execute("UPDATE meta SET value = '19' WHERE key = 'schema_version'")
        if version < 20:
            # Schema 20: the note_status table, created by SCHEMA above. Nothing to move: every note is open.
            conn.execute("UPDATE meta SET value = '20' WHERE key = 'schema_version'")
        if version < 21:
            # Schema 21: the turn_readings table, created by SCHEMA above. Nothing to move: no reading is due,
            # and nothing queues one yet (READINGS_ON): the re-read and the late readings are not switched on.
            conn.execute("UPDATE meta SET value = '21' WHERE key = 'schema_version'")
        if version < 22:
            self._migrate_21_to_22(conn)
            conn.execute("UPDATE meta SET value = '22' WHERE key = 'schema_version'")
        if version < 23:
            # Schema 23: the pin_refusals table, created by SCHEMA above. Nothing to move: no refusal was kept
            # before it.
            conn.execute("UPDATE meta SET value = '23' WHERE key = 'schema_version'")
        if version < 24:
            self._migrate_23_to_24(conn)
            conn.execute("UPDATE meta SET value = '24' WHERE key = 'schema_version'")
        if version < 25:
            # Schema 25: the subject_colors table, created by SCHEMA above. Nothing to move: every subject is gray
            # until a session colors it on the user's words.
            conn.execute("UPDATE meta SET value = '25' WHERE key = 'schema_version'")
        if version < 26:
            # Schema 26: the transport_sessions table, created by SCHEMA above. Nothing to move: the transport
            # sessions given out before it were kept in memory only, and went with the process that gave them.
            conn.execute("UPDATE meta SET value = '26' WHERE key = 'schema_version'")
        # The index of the rule before layout 18, one text once in the whole store. It is dropped at every
        # start, not only by the move: a build from before layout 18 that is pointed at a moved store runs its
        # own SCHEMA, which makes this index again, before it refuses the store. Left in place it would refuse
        # a second project's record of the same text.
        conn.execute("DROP INDEX IF EXISTS records_text_norm")
        self._secure_turn_index(conn)
        # Schema 6 is unreleased. Also accept temporary stores made by the earlier
        # onboarding build, which did not yet preserve terminal interruption gaps.
        columns = self._columns(conn, "codex_turns")
        for column in ("interrupted", "completion_noted"):
            if column not in columns:
                conn.execute(f"ALTER TABLE codex_turns ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        conn.executescript(POST_MIGRATION_SCHEMA)
        self._tag_categories(conn)
        self._fill_projects(conn)
        self._fill_passages(conn)

    _catalog_now: dict[catalog.Key, catalog.Entry] | None = None

    @classmethod
    def catalog_now(cls) -> dict[catalog.Key, catalog.Entry]:
        """This build's own catalog: what its start makes in a new store, read once from a store made in memory."""
        if cls._catalog_now is None:
            with closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
                conn.executescript(SCHEMA)
                conn.executescript(POST_MIGRATION_SCHEMA)
                cls._catalog_now = catalog.read(conn)
        return cls._catalog_now

    def _refuse_before_writing(self) -> None:
        """The whole-catalog check, before anything at all is written in the store. A store
        opens only if every table, index, trigger and view is one its layout has, and nothing else (catalog.py). It
        is held to the catalog of the layout its meta table names, main's own, or to this build's own when it names
        none, and refused at the first difference: an object that layout does not have, one it has that is missing,
        one of another shape or on another table.

        It reads the store on a read-only connection of its own (mode=ro) that sets nothing, not even the journal
        mode, never folds a write-ahead log into the file on closing, and never rolls back a hot journal on opening,
        so a refused store and its log stay byte for byte as they were. A store a writer left with a hot rollback
        journal cannot be read that way, and is refused, untouched. A store that is new, no file yet or a catalog with
        nothing in it, passes: the start makes it from nothing."""
        if not self.db_path.exists():
            return
        try:
            with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0,
                                         isolation_level=None)) as conn:
                conn.row_factory = sqlite3.Row
                found = catalog.read(conn)
                if not found:
                    return
                now = self.catalog_now()
                if found.get(("table", "meta")) != now[("table", "meta")]:
                    raise StoreError("the store's meta table is missing, or not one this build knows; refusing to "
                                     "open it")
                row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
                layout = None
                if row is not None:
                    if not re.fullmatch(r"[0-9]{1,4}", str(row["value"])) or int(row["value"]) < catalog.OLDEST:
                        raise StoreError("the store's layout line holds no layout; refusing to open it")
                    layout = int(row["value"])
                if layout is not None and layout > SCHEMA_VERSION:
                    raise StoreError(f"the database is schema version {layout} and this build knows "
                                     f"version {SCHEMA_VERSION}; refusing to open it")
                problem = catalog.difference(found, now if layout is None else catalog.at(layout, now), layout)
                if problem:
                    raise StoreError(f"{problem}; refusing to open it")
        except sqlite3.OperationalError as exc:
            # SQLite's own word for a hot journal on a connection that cannot write. A writer still at work, its
            # journal live, is not one: SQLite says the store is locked, and that is what is raised.
            if getattr(exc, "sqlite_errorname", "") == "SQLITE_READONLY_ROLLBACK":
                raise StoreError("a writer left the store's rollback journal unfinished (a hot journal), and this "
                                 "build does not roll it back; refusing to open it") from None
            raise
        except sqlite3.DatabaseError as exc:
            # SQLite will not read the catalog: a row put in it by hand that SQLite itself finds malformed, among
            # others. Said in Chronicle's words, by SQLite's name for the error alone, since SQLite's message quotes
            # names from the store. From None, as the hot journal's above: a start that stops here shows Chronicle's
            # words alone, never SQLite's message printed above them.
            named = getattr(exc, "sqlite_errorname", "") or "an error"
            raise StoreError(f"SQLite cannot read the store's catalog ({named}); refusing to open it") from None

    @staticmethod
    def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _migrate_1_to_2(self, conn: sqlite3.Connection) -> None:
        """Schema 2: a subject on journal entries and sessions, an end time on sessions.
        Existing handoffs and notes take their first tag as their subject."""
        if "subject" not in self._columns(conn, "journal"):
            conn.execute("ALTER TABLE journal ADD COLUMN subject TEXT")
        if "subject" not in self._columns(conn, "sessions"):
            conn.execute("ALTER TABLE sessions ADD COLUMN subject TEXT")
        if "ended_at" not in self._columns(conn, "sessions"):
            conn.execute("ALTER TABLE sessions ADD COLUMN ended_at TEXT")
        conn.execute(
            "UPDATE journal SET subject = lower(json_extract(tags, '$[0]'))"
            " WHERE subject IS NULL AND json_valid(tags) AND json_array_length(tags) > 0"
        )

    def _migrate_2_to_3(self, conn: sqlite3.Connection) -> None:
        """Schema 3: the worker's columns on jobs (priority, run_after, started_at, tokens).
        The calls table comes from SCHEMA, which runs first."""
        have = self._columns(conn, "jobs")
        for column, ddl in (
            ("priority", "INTEGER NOT NULL DEFAULT 0"),
            ("run_after", "TEXT"),
            ("started_at", "TEXT"),
            ("input_tokens", "INTEGER NOT NULL DEFAULT 0"),
            ("output_tokens", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if column not in have:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} {ddl}")

    def _migrate_4_to_5(self, conn: sqlite3.Connection) -> None:
        """Schema 5: category tags on records and journal entries, with the rules version that made them.
        The rows are tagged right after, by _tag_categories."""
        for table in ("records", "journal"):
            have = self._columns(conn, table)
            if "categories" not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN categories TEXT NOT NULL DEFAULT '[]'")
            if "categories_version" not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN categories_version TEXT")

    def _migrate_8_to_9(self, conn: sqlite3.Connection) -> None:
        """Schema 9: a use count and a last-used time on records, counted once from every entry already
        stored that names a record written before it."""
        have = self._columns(conn, "records")
        if "use_count" not in have:
            conn.execute("ALTER TABLE records ADD COLUMN use_count INTEGER NOT NULL DEFAULT 0")
        if "last_used" not in have:
            conn.execute("ALTER TABLE records ADD COLUMN last_used TEXT")
        for table in ("records", "journal"):
            for row in conn.execute(f"SELECT id, text, created_at FROM {table}").fetchall():
                self._note_uses(conn, row["text"], row["created_at"])

    def _migrate_9_to_10(self, conn: sqlite3.Connection) -> None:
        """Schema 10, provenance: the model that wrote an entry and how that is known, on records,
        journal entries, sightings and links; the version of the prompt on what the background work wrote; the
        model a session or its client named; and the model of a conversation copy's turn when its client named it.
        Entries written before have none, and none is guessed for them."""
        for table, columns in _PROVENANCE_COLUMNS.items():
            have = self._columns(conn, table)
            for column, ddl in columns:
                if column not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def _migrate_13_to_14(self, conn: sqlite3.Connection) -> None:
        """Schema 14, not keeping a turn (marks.py): a mark on each conversation copy's turn, live and
        archived, and the time a session was marked whole. Every turn already stored is kept, as it was."""
        for table, column, ddl in (("turns", "nokeep", "INTEGER NOT NULL DEFAULT 0"),
                                   ("turns_archive", "nokeep", "INTEGER NOT NULL DEFAULT 0"),
                                   ("sessions", "nokeep_at", "TEXT")):
            if column not in self._columns(conn, table):
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def _migrate_14_to_15(self, conn: sqlite3.Connection) -> None:
        """Schema 15, failures you cannot miss: a failed job's clear mark, cleared_at and cleared_by. Nothing moves,
        and every failed job already stored stays open until a later job of its kind and target finishes or it is
        cleared by hand."""
        have = self._columns(conn, "jobs")
        for column in ("cleared_at", "cleared_by"):
            if column not in have:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")

    _KINDS_BEFORE_16 = "CHECK (kind IN ('fact','decision','anchor','preference','reference'))"
    _KINDS = "CHECK (kind IN ('fact','decision','anchor','preference','reference','plan'))"

    def _migrate_15_to_16(self, conn: sqlite3.Connection) -> None:
        """Schema 16, the plan kind: the records table is made again with plan among the kinds it takes,
        every record kept as it was, its rid included, so the search index (a table of its own, keyed by rid) stays
        as it is. SQLite cannot change a check on a table in place, so the table is copied under the new definition,
        as _migrate_10_to_11 does for jobs: the store's own definition of the table, with only its list of kinds
        changed. The indexes and triggers that go with the old table are made again by SCHEMA, which makes only what
        is missing. All of it is inside the start's one transaction, so a start cut short between the two keeps
        neither.

        Two stores were called 15 before this one: main's, with the clear marks on jobs and no plan kind, and the
        draft of this change, with the plan kind and no clear marks. Both end here the same: the clear marks are
        added where they are missing (_migrate_14_to_15 adds only what is not there), and the plan kind where it
        is."""
        self._migrate_14_to_15(conn)
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'records'").fetchone()[0]
        if "'plan'" in sql:
            return
        if self._KINDS_BEFORE_16 not in sql:
            raise StoreError("the records table is not one this build knows how to change; refusing to open it")
        rebuilt, named = re.subn(r"\ACREATE TABLE\s+(?:\"records\"|'records'|\[records\]|`records`|records)\s*\(",
                                 "CREATE TABLE records_rebuilt (", sql.replace(self._KINDS_BEFORE_16, self._KINDS),
                                 count=1)
        if not named:
            raise StoreError("the records table is not one this build knows how to change; refusing to open it")
        columns = ", ".join(row["name"] for row in conn.execute("PRAGMA table_info(records)").fetchall())
        conn.execute(rebuilt)
        conn.execute(f"INSERT INTO records_rebuilt ({columns}) SELECT {columns} FROM records")
        conn.execute("DROP TABLE records")
        conn.execute("ALTER TABLE records_rebuilt RENAME TO records")
        conn.executescript(SCHEMA)          # the records table's indexes and triggers, made again

    _BOARD_TYPES_BEFORE_19 = "CHECK (type IN ('decision','task','project'))"
    _BOARD_TYPES = "CHECK (type IN ('decision','task','project','post'))"

    def _migrate_18_to_19(self, conn: sqlite3.Connection) -> None:
        """Schema 19, the board's new shape. The post type: SQLite cannot change a check in place, so
        the board_items table is made again under the new one, every item kept as it was, by SQLite's own procedure
        for it: foreign keys off (the board's changes and links point at its items), one transaction, and the keys
        checked before it commits. The start sees to the first two (init_schema): it switches the keys off before
        its one transaction opens, since SQLite ignores the switch inside one. This move checks the keys after the
        last row it writes, before the start commits. The links table, which SCHEMA made. And a decision stored as
        interim, the word before in progress, moves to in progress with a change on record that quotes the user
        choosing the word; its earlier changes keep interim as they were written."""
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'board_items'").fetchone()[0]
        if self._BOARD_TYPES not in sql:
            if self._BOARD_TYPES_BEFORE_19 not in sql:
                raise StoreError("the board_items table is not one this build knows how to change; refusing to open it")
            rebuilt = sql.replace(self._BOARD_TYPES_BEFORE_19, self._BOARD_TYPES)
            rebuilt, named = re.subn(r"\ACREATE TABLE\s+(?:\"board_items\"|'board_items'|\[board_items\]|`board_items`"
                                     r"|board_items)\s*\(", "CREATE TABLE board_items_rebuilt (", rebuilt, count=1)
            if not named:
                raise StoreError("the board_items table is not one this build knows how to change; refusing to open it")
            columns = ", ".join(row["name"] for row in conn.execute("PRAGMA table_info(board_items)").fetchall())
            conn.execute(rebuilt)
            conn.execute(f"INSERT INTO board_items_rebuilt ({columns}) SELECT {columns} FROM board_items")
            conn.execute("DROP TABLE board_items")
            conn.execute("ALTER TABLE board_items_rebuilt RENAME TO board_items")
        stamp = iso()
        for row in conn.execute("SELECT id FROM board_items WHERE type = 'decision' AND status = 'interim'"
                                ).fetchall():
            conn.execute("UPDATE board_items SET status = 'in progress', updated_at = ? WHERE id = ?",
                         (stamp, row["id"]))
            self._board_change(conn, row["id"], "status", "interim", "in progress", stamp,
                               {"quote": board.INTERIM_QUOTE, "surface": "the move to store layout 19"})
        # Only the board's own two tables are checked: a row out of place in some other table is not this move's
        # to judge, and would make the message below untrue. The start's transaction is still open: an error here
        # undoes the whole start.
        if any(conn.execute(f"PRAGMA foreign_key_check({table})").fetchall()
               for table in ("board_changes", "board_links")):
            raise StoreError("the board's changes or links no longer match its items; nothing was changed")

    def _migrate_21_to_22(self, conn: sqlite3.Connection) -> None:
        """Schema 22, pins on record: the pin_events table, which SCHEMA made, and an event for each
        record pinned before it, so every pin is on record. Those carry no quote, since none was asked for then;
        their surface says they came with the move. A record's pinned flag stays as it was."""
        conn.execute("INSERT INTO pin_events (entry, action, project, quote, at, surface)"
                     " SELECT id, 'pin', NULL, '', created_at, 'the move to store layout 22' FROM records r"
                     " WHERE r.pinned = 1 AND NOT EXISTS (SELECT 1 FROM pin_events e WHERE e.entry = r.id)"
                     " ORDER BY r.rid")

    def _migrate_23_to_24(self, conn: sqlite3.Connection) -> None:
        """Schema 24, focus mode (render.narrowed): a switch on each session, off for every session already stored."""
        if "focus_on" not in self._columns(conn, "sessions"):
            conn.execute("ALTER TABLE sessions ADD COLUMN focus_on INTEGER NOT NULL DEFAULT 0")

    _TURN_INDEXES = ("turns_fts", "turns_archive_fts")

    def _secure_turn_index(self, conn: sqlite3.Connection) -> None:
        """Turn on the search index's own secure delete for the conversation copies (SQLite 3.42 and later), so
        that a turn's text removed from the store also leaves the index rather than waiting there to be merged
        away. On an older SQLite it cannot; self.index_secure says so, and a removal then rebuilds the index."""
        self.index_secure = True
        for index in self._TURN_INDEXES:
            # Set once: writing the setting again would change the index's file at every start for nothing.
            row = conn.execute(f"SELECT v FROM {index}_config WHERE k = 'secure-delete'").fetchone()
            if row is not None and str(row[0]) == "1":
                continue
            try:
                conn.execute(f"INSERT INTO {index}({index}, rank) VALUES ('secure-delete', 1)")
            except sqlite3.OperationalError:
                # An older SQLite refuses the setting and the start goes on. An error that also ended the start's
                # transaction (SQLite rolls one back by itself on some, such as a full disk) is the start's error:
                # going on would write the rest outside any transaction.
                if not conn.in_transaction:
                    raise
                self.index_secure = False

    _JOB_KINDS_BEFORE_11 = "CHECK (kind IN ('enrich','checkpoint','ingest','archive'))"
    _JOB_KINDS = "CHECK (kind IN ('enrich','checkpoint','ingest','archive','link_check'))"

    def _migrate_16_to_17(self, conn: sqlite3.Connection) -> None:
        """Schema 17, the ingest receipts (the table is SCHEMA's): a receipt for each stretch read before receipts
        were kept, outcome earlier, so a job that runs again after the move does not read its turns a second time.
        A finished ingest job is one. So is a job not finished whose stretch is in the store all the same, which is
        how the service stopping between a stretch's write and its job's end left it: records or sightings of that
        session naming those turns that the background work wrote, as the store kept it when they were written
        (model_from). A record a session wrote by hand that names the turns is no such sign and gives no receipt,
        whatever its tags: the tag auto is one any session can set."""
        stamp = iso()
        jobs = conn.execute("SELECT id, target, state, done_at FROM jobs WHERE kind = 'ingest' ORDER BY id").fetchall()
        for job in jobs:
            session_id, sep, span = str(job["target"]).rpartition(":")
            start, dash, end = span.partition("-")
            if not (sep and session_id and dash and start.isdigit() and end.isdigit()):
                continue
            ref = f"turns:{session_id}#{start}-{end}"
            written = [row["id"] for row in conn.execute(
                "SELECT r.id FROM records r, json_each(r.refs) WHERE r.session = ? AND json_each.value = ?"
                " AND r.model_from = 'background' ORDER BY r.rid", (session_id, ref)).fetchall()]
            sighted = conn.execute(
                "SELECT count(*) FROM sightings s, json_each(s.refs) WHERE s.session = ? AND json_each.value = ?"
                " AND s.model_from = 'background'", (session_id, ref)).fetchone()[0]
            if job["state"] != "done" and not written and not sighted:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO ingest_receipts (session, turns_from, turns_to, outcome, records, sightings,"
                " at, job) VALUES (?, ?, ?, 'earlier', ?, ?, ?, ?)",
                (session_id, int(start), int(end), _json_list(written), int(sighted), job["done_at"] or stamp,
                 job["id"]))

    def _migrate_10_to_11(self, conn: sqlite3.Connection) -> None:
        """Schema 11, the model's check of a link the rule proposed: a job of its own, link_check, which
        the jobs table's list of kinds is rebuilt to take, every job kept as it was; and on links, the model that
        confirmed one and why, and the version of the prompt that checked it, whether it confirmed or undid it."""
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'jobs'").fetchone()[0]
        if "'link_check'" not in sql:
            if self._JOB_KINDS_BEFORE_11 not in sql:
                raise StoreError("the jobs table is not one this build knows how to change; refusing to open it")
            # The name as SQLite kept it: bare as it was made, or quoted after a rename.
            rebuilt, named = re.subn(r"\ACREATE TABLE\s+(?:\"jobs\"|'jobs'|\[jobs\]|`jobs`|jobs)\s*\(",
                                     "CREATE TABLE jobs_rebuilt (", sql.replace(self._JOB_KINDS_BEFORE_11,
                                                                                self._JOB_KINDS), count=1)
            if not named:
                raise StoreError("the jobs table is not one this build knows how to change; refusing to open it")
            columns = ", ".join(row["name"] for row in conn.execute("PRAGMA table_info(jobs)").fetchall())
            conn.execute(rebuilt)
            conn.execute(f"INSERT INTO jobs_rebuilt ({columns}) SELECT {columns} FROM jobs")
            conn.execute("DROP TABLE jobs")
            conn.execute("ALTER TABLE jobs_rebuilt RENAME TO jobs")
            conn.execute("CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, created_at)")
        have = self._columns(conn, "links")
        for column, ddl in (("confirmed_model", "TEXT"), ("confirmed_basis", "TEXT NOT NULL DEFAULT ''"),
                            ("checked_prompt", "TEXT")):
            if column not in have:
                conn.execute(f"ALTER TABLE links ADD COLUMN {column} {ddl}")

    @staticmethod
    def _note_uses(conn: sqlite3.Connection, text: str, at: str) -> int:
        """Count a use on each record *text* names, once each, when the record was written before *at*: a later
        entry naming it. A record naming itself is no use of it, since it was not written before itself. Returns
        how many records were used."""
        named = set(RECORD_ID_IN_TEXT.findall(text or ""))
        used = 0
        for record_id in sorted(named):
            used += conn.execute(
                "UPDATE records SET use_count = use_count + 1,"
                " last_used = CASE WHEN last_used IS NULL OR last_used < ? THEN ? ELSE last_used END"
                " WHERE id = ? AND created_at < ?", (at, at, record_id, at)).rowcount
        return used

    def note_lookup(self, record_id: str) -> bool:
        """A session asked for a record by its id (memory_search with the id): a use of it. Returns whether the
        record is in the store. The use is a counter and a time on the record; no search is logged."""
        with self.connect() as conn, self.transaction(conn):
            return conn.execute("UPDATE records SET use_count = use_count + 1, last_used = ? WHERE id = ?",
                                (iso(), record_id)).rowcount > 0

    def _tag_categories(self, conn: sqlite3.Connection) -> int:
        """Tag every record and journal entry the current category rules have not tagged yet: once after
        the migration, and again for every entry after the rules change version. Returns how many."""
        tagged = 0
        for table, key in (("records", "rid"), ("journal", "jid")):
            rows = conn.execute(
                f"SELECT {key} AS key, text FROM {table} WHERE categories_version IS NOT ?", (categories.VERSION,)
            ).fetchall()
            if not rows:
                continue
            for row in rows:
                conn.execute(
                    f"UPDATE {table} SET categories = ?, categories_version = ? WHERE {key} = ?",
                    (_json_list(categories.tag(row["text"])), categories.VERSION, row["key"]),
                )
            tagged += len(rows)
        if tagged:
            log.info("category tags (%s) written on %d entries", categories.VERSION, tagged)
        return tagged

    def _fill_projects(self, conn: sqlite3.Connection) -> int:
        """Give every record and journal entry that has no subject its session's, when its session has one: an
        entry written before its session was given a subject. Nothing else is filled: an entry whose session has
        none keeps none, and no name is made up for it; nor does a record whose words are a record of that project
        already, since a text is in a project once. Runs when the store opens, before search counts its words, so
        the counts never hold an older subject. Returns how many entries were given one."""
        filled = 0
        taken = {"records": " AND NOT EXISTS (SELECT 1 FROM records o JOIN sessions s ON s.id = records.session"
                            " WHERE o.text_norm = records.text_norm AND COALESCE(o.subject, '') = s.subject)",
                 "journal": ""}
        for table in ("records", "journal"):
            filled += conn.execute(
                f"UPDATE {table} SET subject = (SELECT s.subject FROM sessions s WHERE s.id = {table}.session)"
                " WHERE COALESCE(subject, '') = '' AND EXISTS (SELECT 1 FROM sessions s"
                f" WHERE s.id = {table}.session AND COALESCE(s.subject, '') != ''){taken[table]}"
            ).rowcount
        if filled:
            log.info("projects filled from their sessions on %d entries", filled)
        return filled

    # ------------------------------------------------------------------ passages

    @staticmethod
    def _cut_passages(conn: sqlite3.Connection, parent: str, text: str) -> int:
        """Keep the passages of an entry's *text* under the current rules (passages.py), on a connection inside the
        transaction that writes the entry. An entry of 1,500 characters or fewer has none. Returns how many."""
        spans = passages.cut(text or "")
        for n, (start, end) in enumerate(spans, 1):
            conn.execute("INSERT OR IGNORE INTO passages (parent, version, n, span_start, span_end)"
                         " VALUES (?, ?, ?, ?, ?)", (parent, passages.VERSION, n, start, end))
        return len(spans)

    def _fill_passages(self, conn: sqlite3.Connection) -> int:
        """Cut every record and journal entry over 1,500 characters that the current rules have not cut yet: once
        after the store moves to layout 12, and again for every long entry after the rules change version. Returns
        how many entries were cut."""
        cut = 0
        for table in ("records", "journal"):
            rows = conn.execute(
                f"SELECT id, text FROM {table} WHERE length(text) > ? AND NOT EXISTS (SELECT 1 FROM passages p"
                f" WHERE p.parent = {table}.id AND p.version = ?)", (passages.OVER, passages.VERSION)).fetchall()
            if not rows:
                continue
            for row in rows:
                self._cut_passages(conn, row["id"], row["text"])
            cut += len(rows)
        if cut:
            log.info("long entries cut into passages (%s): %d", passages.VERSION, cut)
        return cut

    def passages_of(self, parents: Iterable[str], conn: sqlite3.Connection | None = None
                    ) -> dict[str, list[tuple[int, int, int]]]:
        """The passages of each entry named, under the current rules: {id: [(n, start, end), ...]} in order. An entry
        that has none (one of 1,500 characters or fewer) is left out."""
        wanted = list(dict.fromkeys(str(p) for p in parents))
        out: dict[str, list[tuple[int, int, int]]] = {}
        if not wanted:
            return out
        if conn is None:
            with self.connect() as own:
                return self.passages_of(wanted, own)
        for i in range(0, len(wanted), 500):
            chunk = wanted[i:i + 500]
            rows = conn.execute(
                "SELECT parent, n, span_start, span_end FROM passages WHERE version = ? AND parent IN"
                f" ({', '.join('?' for _ in chunk)}) ORDER BY parent, n", [passages.VERSION, *chunk]).fetchall()
            for row in rows:
                out.setdefault(row["parent"], []).append((row["n"], row["span_start"], row["span_end"]))
        return out

    def passage_counts(self) -> dict[str, int]:
        """How many entries the current rules cut into passages, and how many passages they make."""
        with self.connect() as conn:
            entries, total = conn.execute("SELECT COUNT(DISTINCT parent), COUNT(*) FROM passages WHERE version = ?",
                                          (passages.VERSION,)).fetchone()
        return {"entries": int(entries or 0), "passages": int(total or 0)}

    # ------------------------------------------------------------------ meta

    def meta_get(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def meta_set(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def meta_increment(self, key: str, by: int = 1) -> int:
        with self.connect() as conn, self.transaction(conn):
            return self._meta_increment(conn, key, by)

    @staticmethod
    def _meta_increment(conn: sqlite3.Connection, key: str, by: int = 1) -> int:
        """meta_increment on a connection already inside a transaction."""
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        value = (int(row["value"]) if row else 0) + by
        conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, str(value)),
        )
        return value

    # ------------------------------------------------------------------ records

    def insert_record(
        self,
        *,
        kind: str,
        text: str,
        text_norm: str,
        source: str,
        subject: str | None = None,
        tags: Iterable[str] | None = None,
        pinned: bool = False,
        session: str | None = None,
        surface: str | None = None,
        seat: str | None = None,
        created_at: str | None = None,
        supersedes: str | None = None,
        refs: Iterable[str] | None = None,
        origin_file: str | None = None,
        origin_line: int | None = None,
        system: str | None = None,
        record_id: str | None = None,
        enrichment: Mapping[str, Any] | None = None,
        model: str | None = None,
        model_from: str | None = None,
        prompt_version: str | None = None,
        enrich: bool = False,
        links: Sequence[Mapping[str, Any]] = (),
        pin_words: PinWords | None = None,
        pin_project: str | None = None,
    ) -> str:
        """*enrichment* is the search metadata that comes with the record, when its writer gave some
        (enrich.from_session). *model* is the model that wrote it and *model_from* how that is known (MODEL_FROM);
        *prompt_version* the version of the prompt, when the background work wrote it. With *enrich*, the record's
        enrichment job is queued in the same transaction, so the record is never in the store without it; *links*
        are add_link's fields but from_id, links from the new record made in it too. A record written pinned gets its
        pin on record in the same transaction, with *pin_words*, the user's words the caller checked, and
        *pin_project*, the project the pin names. A record that supersedes a pinned one is written only pinned and
        with those words: the pin then moves to it, on record on both (_write_record). The caller has passed every
        field through the credential gate."""
        with self.connect() as conn, self.transaction(conn):
            written_id = self._write_record(
                conn, links=links, pin_words=pin_words, pin_project=pin_project,
                kind=kind, text=text, text_norm=text_norm, source=source, subject=subject, tags=tags,
                pinned=pinned, session=session, surface=surface, seat=seat, created_at=created_at,
                supersedes=supersedes, refs=refs, origin_file=origin_file, origin_line=origin_line, system=system,
                record_id=record_id, enrichment=enrichment, model=model, model_from=model_from,
                prompt_version=prompt_version,
            )
            queued = self._queue_job(conn, "enrich", f"record:{written_id}") if enrich else None
        if queued is not None:
            self._wake("enrich")
        return written_id

    @staticmethod
    def _write_record(conn: sqlite3.Connection, *, links: Sequence[Mapping[str, Any]] = (),
                      pin_words: PinWords | None = None, pin_project: str | None = None, **fields: Any) -> str:
        """A record, the links from it and its pin, on a connection already inside a transaction.

        A record written pinned gets its pin on record, with *pin_words*. One that supersedes a pinned record takes
        that record's pin, and is written only when it is pinned on the user's words: the old record's unpin and the
        new record's pin are both on record, each naming the other, and the pin keeps its project unless
        *pin_project* names another. Raises StoreError when a pinned record would be superseded without words that
        say to replace it, PinTaken when the words already cover another entry, and PinStale when the user has
        written since the words were read."""
        old_id = fields.get("supersedes")
        worded = bool(fields.get("pinned") and pin_words is not None and pin_words.quote)
        if worded and not Store._words_current(conn, fields.get("session"), pin_words):
            raise PinStale()
        # To pin and to replace a pinned record are two instructions: the pin moves only on words that say replace.
        moving = worded and pin_words.replace and old_id is not None and Store._is_pinned(conn, old_id)
        who = {"session": fields.get("session"), "surface": fields.get("surface"), "seat": fields.get("seat"),
               "model": fields.get("model"), "model_from": fields.get("model_from") if fields.get("model") else None}
        if fields.get("pinned"):
            taken = Store._pin_taken(conn, None, "pin", pin_words, who["session"])
            if taken:
                raise PinTaken(taken)
        written_id = Store._insert_record(conn, replace_pinned=moving, **fields)    # it refuses every other writer
        for link in links:
            Store._add_link(conn, from_id=written_id, **link)
        if moving:
            Store._move_pin(conn, old_id, written_id, pin_words, who, pin_project)
        elif fields.get("pinned"):
            Store._pin_event(conn, written_id, "pin", pin_project, iso(), who, words=pin_words)
        return written_id

    @staticmethod
    def _provenance(model: str | None, model_from: str | None) -> tuple[str | None, str | None]:
        """The model and how it is known, as a row keeps them: both or neither."""
        if model is None:
            return None, None
        if model_name(model) != model:
            raise StoreError(f"{model!r} is not a model's name")
        if model_from not in MODEL_FROM:
            raise StoreError(f"how the model is known must be one of {', '.join(MODEL_FROM)}, got {model_from!r}")
        return model, model_from

    @staticmethod
    def _insert_record(conn: sqlite3.Connection, *, kind: str, text: str, text_norm: str, source: str,
                       subject: str | None = None, tags: Iterable[str] | None = None, pinned: bool = False,
                       session: str | None = None, surface: str | None = None, seat: str | None = None,
                       created_at: str | None = None, supersedes: str | None = None,
                       refs: Iterable[str] | None = None, origin_file: str | None = None,
                       origin_line: int | None = None, system: str | None = None,
                       record_id: str | None = None, enrichment: Mapping[str, Any] | None = None,
                       model: str | None = None, model_from: str | None = None,
                       prompt_version: str | None = None, replace_pinned: bool = False) -> str:
        """insert_record on a connection already inside a transaction. A record_id given is used as it is (an
        importer may derive one from its source, so the same source gives the same ids); else a fresh one. A pinned
        record is superseded only with *replace_pinned*, which _write_record gives when the pin moves on the user's
        words: every other writer is refused."""
        if kind not in RECORD_KINDS:
            raise StoreError(f"unknown record kind {kind!r}")
        if source not in SOURCES:
            raise StoreError(f"unknown source {source!r}")
        model, model_from = Store._provenance(model, model_from)
        record_id = record_id or new_id("r")
        stamp = created_at or iso()
        if supersedes is not None:
            exists = conn.execute("SELECT 1 FROM records WHERE id = ?", (supersedes,)).fetchone()
            if exists is None:
                raise StoreError(f"supersedes names {supersedes}, which is not in the store")
            if not replace_pinned and Store._is_pinned(conn, supersedes):
                raise StoreError(f"{supersedes} is pinned, and a pinned record is replaced only on the user's own "
                                 "words")
        conn.execute(
            """
            INSERT INTO records (id, kind, text, text_norm, source, subject, tags, pinned, session, surface,
                                 seat, created_at, supersedes, refs, origin_file, origin_line, system,
                                 categories, categories_version,
                                 gist, keywords, search_queries, enrichment, enriched_at,
                                 model, model_from, prompt_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record_id, kind, text, text_norm, source, subject, _json_list(list(tags or [])),
                1 if pinned else 0, session, surface, seat, stamp, supersedes,
                _json_list(list(refs or [])), origin_file, origin_line, system,
                _json_list(categories.tag(text)), categories.VERSION, *_enrichment_columns(enrichment),
                model, model_from, prompt_version if model_from == "background" else None,
            ),
        )
        Store._cut_passages(conn, record_id, text)
        Store._note_uses(conn, text, stamp)
        return record_id

    def get_record(self, record_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(_RECORD_SELECT + " WHERE r.id = ?", (record_id,)).fetchone()
            return row_dict(row)

    def find_record_by_norm(self, text_norm: str, subject: str | None | bool = False) -> dict[str, Any] | None:
        """The record with this text in *subject*, a project (None for the records with no project); or, when
        *subject* is False, the first one written in any project."""
        with self.connect() as conn:
            return self._find_record_by_norm(conn, text_norm, subject)

    @staticmethod
    def _find_record_by_norm(conn: sqlite3.Connection, text_norm: str,
                             subject: str | None | bool = False) -> dict[str, Any] | None:
        """find_record_by_norm on a connection, which may be inside a transaction (Writing)."""
        where, params = " WHERE r.text_norm = ?", [text_norm]
        if subject is not False:
            where += " AND COALESCE(r.subject, '') = ?"
            params.append(subject or "")
        row = conn.execute(_RECORD_SELECT + where + " ORDER BY r.created_at, r.rid LIMIT 1", params).fetchone()
        return row_dict(row)

    def text_taken(self, record_id: str, subject: str | None) -> bool:
        """Whether another record of *subject* (None for no project) has this record's text, so this one cannot move
        there: each text once per project."""
        with self.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM records r JOIN records o ON o.text_norm = r.text_norm AND o.id != r.id"
                " WHERE r.id = ? AND COALESCE(o.subject, '') = ? LIMIT 1", (record_id, subject or ""),
            ).fetchone() is not None

    def origin_seen(self, origin_file: str, origin_line: int) -> bool:
        """True when an import already handled this line, whether it wrote a record or counted a sighting."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM import_seen WHERE origin_file = ? AND origin_line = ?", (origin_file, origin_line)
            ).fetchone()
            return row is not None

    def mark_origin_seen(self, origin_file: str, origin_line: int, record_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO import_seen (origin_file, origin_line, record_id, seen_at) VALUES (?, ?, ?, ?)",
                (origin_file, origin_line, record_id, iso()),
            )

    def bump_sighting(
        self,
        record_id: str,
        *,
        how: str | None = None,
        similarity: float | None = None,
        session: str | None = None,
        surface: str | None = None,
        seat: str | None = None,
        source: str | None = None,
        refs: Iterable[str] = (),
        text: str | None = None,
        model: str | None = None,
        model_from: str | None = None,
    ) -> int:
        """Count one more sighting of a record already stored, and log where it came from in sightings,
        in one transaction. The wording is kept only when it differs from the record's. Returns the count.
        The caller has passed every field through the credential gate."""
        with self.connect() as conn, self.transaction(conn):
            return self._bump_sighting(conn, record_id, how=how, similarity=similarity, session=session,
                                       surface=surface, seat=seat, source=source, refs=refs, text=text,
                                       model=model, model_from=model_from)

    @staticmethod
    def _bump_sighting(conn: sqlite3.Connection, record_id: str, *, how: str | None = None,
                       similarity: float | None = None, session: str | None = None, surface: str | None = None,
                       seat: str | None = None, source: str | None = None, refs: Iterable[str] = (),
                       text: str | None = None, model: str | None = None, model_from: str | None = None) -> int:
        """bump_sighting on a connection already inside a transaction."""
        row = conn.execute("SELECT text_norm FROM records WHERE id = ?", (record_id,)).fetchone()
        if row is None:
            return 0
        model, model_from = Store._provenance(model, model_from)
        stamp = iso()
        conn.execute(
            "UPDATE records SET sighting_count = sighting_count + 1, last_sighted = ? WHERE id = ?",
            (stamp, record_id),
        )
        wording = text if text is not None and normalize(text) != row["text_norm"] else None
        conn.execute(
            "INSERT INTO sightings (record_id, how, similarity, session, surface, seat, source, refs, text,"
            " created_at, model, model_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (record_id, how, None if similarity is None else round(float(similarity), 4), session, surface,
             seat, source, _json_list(list(refs)), wording, stamp, model, model_from),
        )
        count = conn.execute("SELECT sighting_count FROM records WHERE id = ?", (record_id,)).fetchone()
        return int(count["sighting_count"])

    def write_ingest(self, new_records: Sequence[Mapping[str, Any]],
                     sightings: Sequence[tuple[str, Mapping[str, Any]]],
                     links: Sequence[Mapping[str, Any]] = (), *, enrich: bool = False,
                     counts: Mapping[str, int] | None = None,
                     receipt: Mapping[str, Any] | None = None,
                     recheck: Callable[["Writing", Mapping[str, Any]], tuple[Any, Sequence[Mapping[str, Any]]]]
                     | None = None, reading: Mapping[str, Any] | None = None) -> tuple[list[str], int, int]:
        """One stretch's ingest in one transaction, so a stretch is in the store whole or not at all.

        *new_records* are insert_record's fields; *sightings* are (record id, bump_sighting's details); *links* are
        add_link's fields, each from a new record by the id its fields gave it (the judge's updates links, and the
        links to another project's record with the same text). A new record whose text another write stored in its
        project in the meantime becomes a sighting of that record, and its links are left out. With *enrich*, each
        new record's enrichment job is queued in the same transaction, so a stretch is never in the store without
        them; *counts* are the meta counters to add to, the /health figures, counted with the stretch and never
        twice. *receipt* names the stretch (session, turns_from, turns_to, and the job, model and prompt_version
        when known): its receipt is written in the same transaction, also when nothing else is, and turns that hold
        one already are not written again. Then IngestDone is raised and nothing of this call is kept. *recheck*
        looks again for each new record inside the transaction (the caller's duplicate check, given this
        transaction's own view of the store): it returns the record another write stored in the meantime that this
        one repeats, which then takes a sighting in its place, and the links to add from the new record when it is
        written (to another project's record with its words). *reading* names a further reading of one turn
        (session, n, reading, and the job, model and prompt_version when known) in place of a receipt: it must be
        due, and it is settled in the same transaction, so a turn's reading is written once. One that is not due
        raises IngestDone and nothing of this call is kept. Returns the new record ids, the number of sightings
        logged and the number of links added."""
        written: list[str] = []
        sighted = linked = 0
        with self.connect() as conn, self.transaction(conn):
            if receipt is not None:
                span = self._open_receipt(conn, receipt, "empty")
            if reading is not None:
                which = (reading["session"], int(reading["n"]), reading["reading"])
                if conn.execute("SELECT 1 FROM turn_readings WHERE session = ? AND n = ? AND reading = ?"
                                " AND state = 'due'", which).fetchone() is None:
                    raise IngestDone(f"the {which[2]} reading of turn {which[1]} of {which[0]} is not due; "
                                     "nothing was written a second time")
            now = Writing(conn)
            for fields in new_records:
                found, more = recheck(now, fields) if recheck is not None else (None, ())
                if found is not None:              # another write stored these words since the stretch was read
                    self._bump_sighting(conn, found.record_id, how=found.how, similarity=found.similarity,
                                        session=fields.get("session"), surface=fields.get("surface"),
                                        seat=fields.get("seat"), source=fields.get("source"),
                                        refs=fields.get("refs") or (), text=fields.get("text"),
                                        model=fields.get("model"), model_from=fields.get("model_from"))
                    sighted += 1
                    continue
                if fields.get("supersedes") and self._is_pinned(conn, fields["supersedes"]):
                    # Pinned since the judge was asked: the background work never replaces a pinned record. The
                    # record is written, and its updates link stands.
                    fields = {**fields, "supersedes": None}
                conn.execute("SAVEPOINT ingest_record")
                try:
                    written.append(self._insert_record(conn, **fields))
                    for link in more:
                        if self._add_link(conn, from_id=written[-1], **link)[1] == "added":
                            linked += 1
                except sqlite3.IntegrityError:
                    conn.execute("ROLLBACK TO ingest_record")
                    row = conn.execute("SELECT id FROM records WHERE text_norm = ? AND COALESCE(subject, '') = ?",
                                       (fields["text_norm"], fields.get("subject") or "")).fetchone()
                    if row is None:
                        raise
                    self._bump_sighting(conn, row["id"], how="exact", similarity=1.0, session=fields.get("session"),
                                        surface=fields.get("surface"), seat=fields.get("seat"),
                                        source=fields.get("source"), refs=fields.get("refs") or (),
                                        text=fields.get("text"), model=fields.get("model"),
                                        model_from=fields.get("model_from"))
                    sighted += 1
                conn.execute("RELEASE ingest_record")
            for record_id, details in sightings:
                if self._bump_sighting(conn, record_id, **details):
                    sighted += 1
            for fields in links:               # from a new record, or to one (an update the other way round)
                if (fields.get("from_id") in written or fields.get("to_id") in written) \
                        and self._add_link(conn, **fields)[1] == "added":
                    linked += 1
            queued = [self._queue_job(conn, "enrich", f"record:{record_id}") for record_id in written] if enrich else []
            for key, by in (counts or {}).items():
                self._meta_increment(conn, key, by)
            if receipt is not None and (written or sighted):
                # open: the records are in, and the judge's comparisons of them are still owed (settle_ingest).
                conn.execute("UPDATE ingest_receipts SET outcome = ?, records = ?, sightings = ?"
                             " WHERE session = ? AND turns_from = ? AND turns_to = ?",
                             ("open" if receipt.get("open") and written else "written", _json_list(written),
                              sighted, *span))
            if reading is not None:
                conn.execute("UPDATE turn_readings SET state = ?, records = ?, sightings = ?, at = ?, job = ?,"
                             " model = ?, prompt_version = ? WHERE session = ? AND n = ? AND reading = ?",
                             ("written" if written or sighted else "empty", _json_list(written), sighted, iso(),
                              reading.get("job"), reading.get("model"), reading.get("prompt_version"), *which))
        if any(job is not None for job in queued):
            self._wake("enrich")
        return written, sighted, linked

    def settle_ingest(self, session_id: str, start: int, end: int, *,
                      refs: Mapping[str, Sequence[str]] | None = None,
                      sightings: Sequence[tuple[str, Mapping[str, Any]]] = (),
                      links: Sequence[Mapping[str, Any]] = (),
                      supersedes: Mapping[str, str] | None = None) -> tuple[int, int, int]:
        """For a stretch whose records are in the store with the judge's comparisons still owed (its receipt's
        outcome is open): what the judge has now said, in one transaction with the receipt's outcome becoming
        written, so it is applied once. *refs* are refs to add to a record of the stretch (repeats:<id>);
        *sightings* and *links* are write_ingest's; *supersedes* names, for a record of the stretch, the record it
        replaces, and a pinned record is never replaced here: its link stands and it stays as it is. Raises
        IngestDone when the stretch's comparisons are not owed: another run settled them, and
        nothing is applied twice. Returns the sightings logged, the links added and the records superseded.

        A record counts one sighting a stretch, across both of the stretch's writes: one the first write counted
        already, for the very same words or nearly, is not counted again when the judge names it for another
        wording. Only the background work's own sightings say that: inferred, and with no model a session named
        (background, or none when the name the background work answered by is one the store cannot keep). One
        the session made by hand is its own and stops nothing, but for one case, whose fix waits for a change to
        what the store keeps: a session that named no model keeps its sightings with no model too, so one it made
        by hand, inferred and citing the stretch's turns, reads here as the background work's, and the judge's
        sighting of that record is not logged. The record then counts one sighting fewer than it should and the
        receipt none, where the judge's answer in the first write counts one. The sightings logged here are added
        to the receipt's count, which stays the stretch's whole."""
        sighted = linked = replaced = 0
        with self.connect() as conn, self.transaction(conn):
            settled = conn.execute(
                "UPDATE ingest_receipts SET outcome = 'written' WHERE session = ? AND turns_from = ? AND turns_to = ?"
                " AND outcome = 'open'", (session_id, start, end)).rowcount
            if not settled:
                raise IngestDone(f"the comparisons of turns {start} to {end} of {session_id} are not owed; "
                                 "nothing was applied a second time")
            for record_id, more in (refs or {}).items():
                row = conn.execute("SELECT refs FROM records WHERE id = ?", (record_id,)).fetchone()
                if row is None:
                    continue
                have = json.loads(row["refs"] or "[]")
                conn.execute("UPDATE records SET refs = ? WHERE id = ?",
                             (_json_list(have + [ref for ref in more if ref not in have]), record_id))
            for record_id, details in sightings:
                named = [str(ref) for ref in details.get("refs") or ()]
                counted = named and conn.execute(
                    "SELECT 1 FROM sightings s, json_each(s.refs) WHERE s.record_id = ? AND s.session IS ?"
                    " AND s.source = 'inferred' AND (s.model_from IS NULL OR s.model_from = 'background')"
                    f" AND json_each.value IN ({', '.join('?' * len(named))}) LIMIT 1",
                    (record_id, details.get("session"), *named)).fetchone()
                if not counted and self._bump_sighting(conn, record_id, **details):
                    sighted += 1
            if sighted:
                conn.execute("UPDATE ingest_receipts SET sightings = sightings + ? WHERE session = ?"
                             " AND turns_from = ? AND turns_to = ?", (sighted, session_id, start, end))
            for fields in links:
                if self._add_link(conn, **fields)[1] == "added":
                    linked += 1
            for record_id, other in (supersedes or {}).items():
                replaced += conn.execute("UPDATE records SET supersedes = ? WHERE id = ? AND supersedes IS NULL"
                                         " AND id != ? AND NOT EXISTS (SELECT 1 FROM records p WHERE p.id = ?"
                                         " AND p.pinned = 1)", (other, record_id, other, other)).rowcount
        return sighted, linked, replaced

    @staticmethod
    def _open_receipt(conn: sqlite3.Connection, receipt: Mapping[str, Any], outcome: str) -> tuple[str, int, int]:
        """Write a stretch's receipt inside the transaction that reads or splits it, first of all, so turns that
        hold one are never taken a second time: then IngestDone is raised and the transaction keeps nothing.
        Returns the stretch, as (session, first turn, last turn)."""
        span = (receipt["session"], int(receipt["turns_from"]), int(receipt["turns_to"]))
        try:
            conn.execute(
                "INSERT INTO ingest_receipts (session, turns_from, turns_to, outcome, at, job, model,"
                " prompt_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (*span, outcome, iso(), receipt.get("job"), receipt.get("model"), receipt.get("prompt_version")))
        except sqlite3.IntegrityError:
            raise IngestDone(f"turns {span[1]} to {span[2]} of {span[0]} hold an ingest receipt already; "
                             "nothing was written a second time") from None
        return span

    # ------------------------------------------------------------------ further readings of a turn (layout 21)

    @staticmethod
    def _covering_receipt(conn: sqlite3.Connection, session_id: str, n: int) -> sqlite3.Row | None:
        """The receipt of the stretch that read turn *n*: the smallest one over it whose turns were given to a
        model. A stretch that was split was read as its halves, so its own receipt does not count; one read before
        receipts were kept (outcome earlier, from the move to layout 17) does."""
        return conn.execute(
            "SELECT * FROM ingest_receipts WHERE session = ? AND turns_from <= ? AND turns_to >= ?"
            " AND outcome != 'split' ORDER BY turns_to - turns_from, turns_from LIMIT 1",
            (session_id, n, n)).fetchone()

    def covering_receipt(self, session_id: str, n: int) -> dict[str, Any] | None:
        """The receipt of the stretch that read turn *n* of a session, or None when no stretch over it was read."""
        with self.connect() as conn:
            row = self._covering_receipt(conn, session_id, n)
        return dict(row) if row is not None else None

    @staticmethod
    def _queue_reading(conn: sqlite3.Connection, session_id: str, n: int, reading: str, chars: int) -> bool:
        """queue_reading on a connection already inside a transaction. Nothing is queued, and nothing written,
        for a reading that is not switched on (READINGS_ON)."""
        if not READINGS_ON.get(reading):
            return False
        row = conn.execute("SELECT state FROM turn_readings WHERE session = ? AND n = ? AND reading = ?",
                           (session_id, n, reading)).fetchone()
        if row is None:
            conn.execute("INSERT INTO turn_readings (session, n, reading, state, chars, queued_at)"
                         " VALUES (?, ?, ?, 'due', ?, ?)", (session_id, n, reading, chars, iso()))
        elif row["state"] != "due":
            if reading != "late":
                return False                           # a middle is read once
            conn.execute("UPDATE turn_readings SET state = 'due', chars = ?, queued_at = ? WHERE session = ?"
                         " AND n = ? AND reading = ?", (chars, iso(), session_id, n, reading))
        Store._queue_job(conn, "ingest", f"{session_id}:{n}-{n}")
        return True

    def queue_reading(self, session_id: str, n: int, reading: str, chars: int = 0) -> bool:
        """Mark one turn to be read again and queue the ingest job that reads it, <session>:<n>-<n>, in one
        transaction. *reading* is middle or late (turn_readings). A middle is read once: one already read, or
        already due, is not queued again. A late reading that was done is due again when more text arrives. Returns
        whether the reading is newly due: never, while that reading is not switched on (READINGS_ON)."""
        with self.connect() as conn, self.transaction(conn):
            fresh = conn.execute("SELECT 1 FROM turn_readings WHERE session = ? AND n = ? AND reading = ?"
                                 " AND state = 'due'", (session_id, n, reading)).fetchone() is None
            queued = self._queue_reading(conn, session_id, n, reading, chars) and fresh
        if queued:
            self._wake("ingest")
        return queued

    def readings(self, session_id: str, n: int, *, due: bool = False) -> list[dict[str, Any]]:
        """The further readings of one turn, late before middle; with *due*, only those still to be read."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM turn_readings WHERE session = ? AND n = ?" + (" AND state = 'due'" if due else "")
                + " ORDER BY reading", (session_id, n)).fetchall()
        out = [dict(row) for row in rows]
        for row in out:
            row["records"] = json.loads(row["records"] or "[]")
        return out

    def readings_due(self) -> int:
        """How many further readings wait to be read, for /health."""
        with self.connect() as conn:
            return int(conn.execute("SELECT count(*) FROM turn_readings WHERE state = 'due'").fetchone()[0])

    def long_turns(self, limit: int) -> list[dict[str, Any]]:
        """Every turn, live or archived, with a prompt or a reply longer than *limit* characters and not marked not
        to keep, oldest first: its session, number, time and the two lengths. No text is read out."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT session, n, created_at, length(trim(prompt)) AS prompt_chars, length(trim(reply)) AS"
                " reply_chars, 0 AS archived FROM turns WHERE nokeep = 0 AND (length(trim(prompt)) > ? OR"
                " length(trim(reply)) > ?)"
                " UNION ALL SELECT session, n, created_at, length(trim(prompt)), length(trim(reply)), 1"
                " FROM turns_archive a WHERE nokeep = 0 AND (length(trim(prompt)) > ? OR length(trim(reply)) > ?)"
                " AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.session = a.session AND t.n = a.n)"
                " ORDER BY created_at, session, n", (limit, limit, limit, limit)).fetchall()
        return [dict(row) for row in rows]

    def stretch_records(self, session_id: str, ref: str) -> list[str]:
        """The ids of the records of a session that name *ref*, a stretch's turns: what its ingest wrote, oldest
        first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT r.id FROM records r, json_each(r.refs) WHERE r.session = ? AND json_each.value = ?"
                " ORDER BY r.rid", (session_id, ref),
            ).fetchall()
            return [row["id"] for row in rows]

    def ingest_receipt(self, session_id: str, start: int, end: int) -> dict[str, Any] | None:
        """The receipt of the ingest of exactly these turns of a session, or None when they were never read: the one
        thing that says a stretch's ingest is in the store. records is the list of the ids it wrote."""
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM ingest_receipts WHERE session = ? AND turns_from = ? AND turns_to = ?",
                               (session_id, start, end)).fetchone()
        if row is None:
            return None
        receipt = dict(row)
        receipt["records"] = json.loads(receipt["records"] or "[]")
        return receipt

    def sightings(self, record_id: str) -> list[dict[str, Any]]:
        """Where each repeat of a record came from, oldest first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sightings WHERE record_id = ? ORDER BY created_at, id", (record_id,)
            ).fetchall()
            return [row_dict(r) for r in rows]

    def records_recent(
        self,
        *,
        limit: int = 20,
        kinds: Sequence[str] | None = None,
        subject: str | None = None,
        since: str | None = None,
        pinned_only: bool = False,
        exclude_ids: Iterable[str] = (),
        auto_last: bool = False,
    ) -> list[dict[str, Any]]:
        """Newest records first. Superseded records and page snapshots are left out. With auto_last,
        records ingest wrote (tagged auto) come after the deliberate ones, each group newest first."""
        where = ["r.system IS NULL", "NOT EXISTS (SELECT 1 FROM records s WHERE s.supersedes = r.id)"]
        params: list[Any] = []
        if kinds:
            where.append("r.kind IN (%s)" % ",".join("?" for _ in kinds))
            params.extend(kinds)
        if subject:
            where.append("r.subject = ?")
            params.append(subject)
        if since:
            where.append("r.created_at >= ?")
            params.append(since)
        if pinned_only:
            where.append("r.pinned = 1")
        exclude = list(exclude_ids)
        if exclude:
            where.append("r.id NOT IN (%s)" % ",".join("?" for _ in exclude))
            params.extend(exclude)
        order = "r.created_at DESC, r.rid DESC"
        if auto_last:
            order = f"{_AUTO_SQL.format(tags='r.tags')}, " + order
        sql = _RECORD_SELECT + " WHERE " + " AND ".join(where) + f" ORDER BY {order} LIMIT ?"
        params.append(limit)
        with self.connect() as conn:
            return [row_dict(r) for r in conn.execute(sql, params).fetchall()]

    def pinned_records(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                _RECORD_SELECT
                + " WHERE r.pinned = 1 AND r.system IS NULL"
                + " AND NOT EXISTS (SELECT 1 FROM records s WHERE s.supersedes = r.id)"
                + " ORDER BY r.created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [row_dict(r) for r in rows]

    def records_by_ids(self, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        with self.connect() as conn:
            rows = conn.execute(_RECORD_SELECT + f" WHERE r.id IN ({marks})", list(ids)).fetchall()
            return {r["id"]: row_dict(r) for r in rows}

    def record_neighbors(self, record: Mapping[str, Any], span: int = 1) -> list[dict[str, Any]]:
        """The lines around a record: same imported file, adjacent lines; else the
        same session's records written just before and after it."""
        with self.connect() as conn:
            if record.get("origin_file") and record.get("origin_line") is not None:
                rows = conn.execute(
                    _RECORD_SELECT
                    + " WHERE r.origin_file = ? AND r.origin_line BETWEEN ? AND ? AND r.id != ?"
                    + " ORDER BY r.origin_line",
                    (
                        record["origin_file"],
                        int(record["origin_line"]) - span,
                        int(record["origin_line"]) + span,
                        record["id"],
                    ),
                ).fetchall()
                return [row_dict(r) for r in rows]
            if record.get("session") and record.get("rid") is not None:
                before = conn.execute(
                    _RECORD_SELECT
                    + " WHERE r.session = ? AND r.system IS NULL AND r.rid < ? ORDER BY r.rid DESC LIMIT ?",
                    (record["session"], record["rid"], span),
                ).fetchall()
                after = conn.execute(
                    _RECORD_SELECT
                    + " WHERE r.session = ? AND r.system IS NULL AND r.rid > ? ORDER BY r.rid ASC LIMIT ?",
                    (record["session"], record["rid"], span),
                ).fetchall()
                seen: set[str] = set()
                out: list[dict[str, Any]] = []
                for r in list(reversed(before)) + list(after):
                    if r["id"] not in seen:
                        seen.add(r["id"])
                        out.append(row_dict(r))
                return out
        return []

    def fuzzy_candidates(self, word_set: Iterable[str], limit: int = 100, *,
                         subject: str | None | bool = False) -> list[dict[str, Any]]:
        """Records sharing at least one word with *word_set*, best lexical overlap first. With *subject* given (None
        for the records with no subject), only the records of that subject: the duplicates report's pairs."""
        with self.connect() as conn:
            return self._fuzzy_candidates(conn, word_set, limit, subject)

    @staticmethod
    def _fuzzy_candidates(conn: sqlite3.Connection, word_set: Iterable[str], limit: int = 100,
                          subject: str | None | bool = False) -> list[dict[str, Any]]:
        """fuzzy_candidates on a connection, which may be inside a transaction (Writing)."""
        match = fts_or_query(sorted(word_set), column="text")
        if not match:
            return []
        where, params = "records_fts MATCH ? AND r.system IS NULL", [match]
        if subject is not False:
            where += " AND coalesce(r.subject, '') = ?"
            params.append(subject or "")
        rows = conn.execute(
            "SELECT r.id, r.text FROM records_fts f JOIN records r ON r.rid = f.rowid"
            f" WHERE {where} ORDER BY bm25(records_fts) LIMIT ?",
            (*params, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def records_for_dedup(self) -> list[dict[str, Any]]:
        """Every record the duplicates report compares (dedup.py), oldest first, with what the report shows of each:
        page snapshots and superseded records left out."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, kind, text, source, subject, tags, session, created_at FROM records r"
                " WHERE r.system IS NULL AND NOT EXISTS (SELECT 1 FROM records s WHERE s.supersedes = r.id)"
                " ORDER BY created_at, rid"
            ).fetchall()
            return [row_dict(r) for r in rows]

    def set_supersedes(self, record_id: str, supersedes: str, *, session: str | None,
                       pin_words: PinWords | None = None, fields: Mapping[str, Any] | None = None) -> str:
        """The link set after the fact: a session that writes a record again with supersedes sets the link on its
        own earlier record, once, when that record has none. One field, set once; the text, the record and the one
        it replaces all stay. Returns what happened, a word that is true only when the link was set: "set"; "moved"
        when the record it now replaces was pinned and the pin moved to this one, which takes *pin_words*, the
        user's words the caller checked, and *fields*, who writes; and "" when it was not set: for another session's
        record, on a record that has one, a record on itself, a loop of two, or a pinned record with no words that
        say to replace it (is_pinned tells that one apart). Raises PinStale when the user has written since the
        words were read, and PinTaken when the words cover one entry and already pinned another."""
        with self.connect() as conn, self.transaction(conn):
            return self._set_supersedes(conn, record_id, supersedes, session, pin_words, fields)

    @staticmethod
    def _set_supersedes(conn: sqlite3.Connection, record_id: str, supersedes: str, session: str | None,
                        pin_words: PinWords | None, fields: Mapping[str, Any] | None) -> str:
        if not session or record_id == supersedes:
            return ""
        old = conn.execute("SELECT supersedes, pinned FROM records WHERE id = ?", (supersedes,)).fetchone()
        if old is None or old["supersedes"] == record_id:                # unknown, or a loop of two
            return ""
        moving = bool(old["pinned"])
        if moving and not (pin_words is not None and pin_words.quote and pin_words.replace):
            return ""                                   # no words, or words that pin and do not say replace
        if moving:
            if not Store._words_current(conn, session, pin_words):
                raise PinStale()
            taken = Store._pin_taken(conn, record_id, "pin", pin_words, session)
            if taken:
                raise PinTaken(taken)
        changed = conn.execute(
            "UPDATE records SET supersedes = ? WHERE id = ? AND supersedes IS NULL AND session = ?",
            (supersedes, record_id, session),
        ).rowcount
        if not changed:
            return ""
        if moving:
            Store._move_pin(conn, supersedes, record_id, pin_words, fields or {"session": session}, None)
            return "moved"
        return "set"

    def is_pinned(self, entry_id: str) -> bool:
        """Whether a record or a journal entry is pinned now."""
        with self.connect() as conn:
            return self._is_pinned(conn, entry_id)

    def subjects_top(self, limit: int = 12) -> list[tuple[str, int]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT subject, COUNT(*) AS n FROM records WHERE subject IS NOT NULL AND subject != ''"
                " GROUP BY subject ORDER BY n DESC, subject LIMIT ?",
                (limit,),
            ).fetchall()
            return [(r["subject"], int(r["n"])) for r in rows]

    def tags_top(self, limit: int = 20) -> list[tuple[str, int]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT lower(json_each.value) AS tag, COUNT(*) AS n FROM records, json_each(records.tags)"
                " GROUP BY tag ORDER BY n DESC, tag LIMIT ?",
                (limit,),
            ).fetchall()
            return [(r["tag"], int(r["n"])) for r in rows]

    # ------------------------------------------------------------------ journal

    def insert_journal(
        self,
        *,
        kind: str,
        text: str,
        tags: Iterable[str] | None = None,
        for_: str | None = None,
        session: str | None = None,
        surface: str | None = None,
        seat: str | None = None,
        created_at: str | None = None,
        turns_from: int | None = None,
        turns_to: int | None = None,
        subject: str | None = None,
        infer_subject: bool = True,
        enrichment: Mapping[str, Any] | None = None,
        model: str | None = None,
        model_from: str | None = None,
        prompt_version: str | None = None,
        enrich: bool = False,
    ) -> tuple[str, str]:
        """With infer_subject (the default) an entry given no subject takes its first tag as one; the
        checkpoint job turns it off, since its one tag (auto) is no subject. *enrichment* is the search
        metadata that comes with the entry, when its writer gave some (enrich.from_session). *model*,
        *model_from*, *prompt_version* and *enrich* are as for insert_record. The caller has passed every field
        through the credential gate."""
        if kind not in JOURNAL_KINDS:
            raise StoreError(f"unknown journal kind {kind!r}")
        model, model_from = self._provenance(model, model_from)
        entry_id = new_id("j")
        stamp = created_at or iso()
        tag_list = list(tags or [])
        if infer_subject and not subject and tag_list:
            subject = str(tag_list[0]).lower()
        with self.connect() as conn, self.transaction(conn):
            conn.execute(
                """
                INSERT INTO journal (id, kind, text, tags, for_, subject, session, surface, seat, created_at,
                                     turns_from, turns_to, categories, categories_version,
                                     gist, keywords, search_queries, enrichment, enriched_at,
                                     model, model_from, prompt_version)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (entry_id, kind, text, _json_list(tag_list), for_, subject, session, surface, seat, stamp,
                 turns_from, turns_to, _json_list(categories.tag(text)), categories.VERSION,
                 *_enrichment_columns(enrichment),
                 model, model_from, prompt_version if model_from == "background" else None),
            )
            self._cut_passages(conn, entry_id, text)
            self._note_uses(conn, text, stamp)
            queued = self._queue_job(conn, "enrich", f"journal:{entry_id}") if enrich else None
        if queued is not None:
            self._wake("enrich")
        return entry_id, stamp

    def get_journal(self, entry_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return row_dict(conn.execute("SELECT * FROM journal WHERE id = ?", (entry_id,)).fetchone())

    def journal_latest_handoff(self, subject: str | None = None) -> dict[str, Any] | None:
        """The newest handoff, for one subject when given, else across all subjects."""
        with self.connect() as conn:
            if subject:
                row = conn.execute(
                    "SELECT * FROM journal WHERE kind = 'handoff' AND subject = ?"
                    " ORDER BY created_at DESC, jid DESC LIMIT 1",
                    (subject,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM journal WHERE kind = 'handoff' ORDER BY created_at DESC, jid DESC LIMIT 1"
                ).fetchone()
            return row_dict(row)

    def journal_latest_handoffs_by_subject(self, limit: int = 4, exclude_subject: str | None = None
                                           ) -> list[dict[str, Any]]:
        """The newest handoff of each subject, newest first. Untagged handoffs count as one subject."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT j.* FROM journal j WHERE j.kind = 'handoff' AND j.jid = ("
                "  SELECT k.jid FROM journal k WHERE k.kind = 'handoff'"
                "   AND coalesce(k.subject, '') = coalesce(j.subject, '')"
                "   ORDER BY k.created_at DESC, k.jid DESC LIMIT 1)"
                " ORDER BY j.created_at DESC, j.jid DESC LIMIT ?",
                (limit + 1,),
            ).fetchall()
            out = [row_dict(r) for r in rows]
            if exclude_subject is not None:
                out = [r for r in out if (r.get("subject") or "") != exclude_subject]
            return out[:limit]

    def journal_notes_for(
        self, session: Mapping[str, Any] | None, since: str | None, limit: int = 8, *, subject: str | None = None
    ) -> list[dict[str, Any]]:
        """Notes addressed to this session: by its id, its surface, its subject, or to everyone. With *subject*, the
        notes of that project only, and a note from any project that names this session by its id or the eight
        characters a listing prints for it, alone or among other names (focus mode, render.narrowed). A *limit* under
        1 asks for none."""
        if limit < 1:
            return []
        where = ["kind = 'note'"]
        params: list[Any] = []
        if since:
            where.append("created_at > ?")
            params.append(since)
        if session:
            where.append("(session IS NULL OR session != ?)")
            params.append(session["id"])
        notes: list[dict[str, Any]] = []
        with self.connect() as conn:
            # Every note in the window is looked at, newest first, until *limit* of them are for this session: the
            # addressee is tested before the limit, so newer notes for other seats never hide one that is for it.
            for row in conn.execute("SELECT * FROM journal WHERE " + " AND ".join(where)
                                    + " ORDER BY created_at DESC, jid DESC", params):
                if subject is not None and row["subject"] != subject and not names_session(row["for_"], session):
                    continue                    # focus mode: another project's note crosses only by this session's id
                if addressed_to(row["for_"], session):
                    notes.append(row_dict(row))
                    if len(notes) >= limit:
                        break
            return self._with_note_status(conn, notes)

    def note_reach(self, for_: str | None) -> dict[str, Any]:
        """Who a note addressed with *for_* reaches, by addressed_to's own rules and what the store knows now: everyone;
        a surface, one of the five or one a session was opened as; each session the label names by id (names_session);
        and each project it names by its whole name (_names_project), among the projects of sessions, records and
        journal entries. A project with no session yet is reached by the sessions that open on it later.
        journal_write's reply says it."""
        low = (for_ or "").strip().lower()
        reach: dict[str, Any] = {"everyone": low in _ADDRESS_EVERYONE, "surface": None, "sessions": [], "projects": []}
        if reach["everyone"]:
            return reach
        with self.connect() as conn:
            sessions = [row_dict(row) for row in conn.execute(
                "SELECT id, surface, subject FROM sessions ORDER BY started_at, id")]
            projects = [row["subject"] for row in conn.execute(
                "SELECT subject FROM sessions WHERE subject IS NOT NULL AND subject != ''"
                " UNION SELECT subject FROM records WHERE subject IS NOT NULL AND subject != ''"
                " UNION SELECT subject FROM journal WHERE subject IS NOT NULL AND subject != ''"
                " ORDER BY subject")]
        surface = seat_word(_surface_named(low))
        if surface in SEATS or any(seat_word(s["surface"]) == surface for s in sessions if s.get("surface")):
            reach["surface"] = surface
        reach["sessions"] = [s for s in sessions if names_session(low, s)]
        label = _name_text(low)
        reach["projects"] = [project for project in projects if _names_project(label, project)]
        return reach

    def journal_entries(
        self,
        *,
        kinds: Sequence[str] | None = None,
        session: str | None = None,
        since: str | None = None,
        limit: int = 12,
        subject: str | None = None,
        surface: str | Sequence[str] | None = None,
        before: tuple[str, int] | None = None,
        tag: str | None = None,
    ) -> list[dict[str, Any]]:
        """Newest first. *before* is a place in that order, (created_at, jid): only the entries after it. *tag*: only
        the entries that carry it, as it was stored (tags are kept lowercase); "posted", the entries filed under a
        board item still on the board."""
        where = ["1 = 1"]
        params: list[Any] = []
        tagged = _tag_clause(tag)
        if tagged:
            where.append(tagged[0])
            params.extend(tagged[1])
        if kinds:
            where.append("kind IN (%s)" % ",".join("?" for _ in kinds))
            params.extend(kinds)
        if session:
            where.append("session = ?")
            params.append(session)
        if subject:
            where.append("subject = ?")
            params.append(subject)
        clause = _surface_clause(surface)
        if clause:
            where.append(clause[0])
            params.extend(clause[1])
        if since:
            where.append("created_at >= ?")
            params.append(since)
        if before:
            where.append(_BEFORE_SQL)
            params.extend((before[0], before[0], before[1]))
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM journal WHERE " + " AND ".join(where) + " ORDER BY created_at DESC, jid DESC LIMIT ?",
                params,
            ).fetchall()
            return self._with_note_status(conn, [row_dict(r) for r in rows])

    # ------------------------------------------------------------------ pins (layout 22)

    @staticmethod
    def _pin_event(conn: sqlite3.Connection, entry_id: str, action: str, project: str | None, stamp: str,
                   fields: Mapping[str, Any], *, words: PinWords | None = None, moved: str | None = None) -> None:
        """One pin or unpin on record: *words* are the user's (none for a pin that came with a move of layout),
        *fields* who wrote it, *moved* the other record when a pin moves between two."""
        conn.execute("INSERT INTO pin_events (entry, action, project, quote, at, session, surface, seat, model,"
                     " model_from, turn, sentence, moved) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (entry_id, action, project, words.quote if words else "", stamp, fields.get("session"),
                      fields.get("surface"), fields.get("seat"), fields.get("model"), fields.get("model_from"),
                      words.turn if words else None, words.sentence if words else None, moved))

    @staticmethod
    def _is_pinned(conn: sqlite3.Connection, entry_id: str) -> bool:
        return Store._pin_now(conn, entry_id)[0]

    @staticmethod
    def _pin_now(conn: sqlite3.Connection, entry_id: str) -> tuple[bool, str | None]:
        """Whether an entry is pinned, and the project its pin names. A record by its flag, which every pin and
        unpin sets with its event; a journal entry, which has no flag, by its latest event."""
        row = conn.execute("SELECT action, project FROM pin_events WHERE entry = ? ORDER BY pid DESC LIMIT 1",
                           (entry_id,)).fetchone()
        flag = conn.execute("SELECT pinned FROM records WHERE id = ?", (entry_id,)).fetchone()
        if flag is not None:
            pinned = bool(flag["pinned"])
            return pinned, (row["project"] if pinned and row is not None and row["action"] == "pin" else None)
        return (row is not None and row["action"] == "pin"), (row["project"] if row is not None else None)

    @staticmethod
    def _words_current(conn: sqlite3.Connection, session: str | None, words: PinWords | None) -> bool:
        """Whether the user's words still stand, inside the write that acts on them: their turn is the session's
        newest, and its prompt reads as it did when the rule read it. The words were held against the rule before
        the write waited its turn, and the user may have written since. Words bound to no prompt (PinWords.held)
        are taken as given."""
        if words is None or words.held is None:
            return True
        if not session or words.turn is None:
            return False
        row = conn.execute("SELECT n, prompt FROM turns WHERE session = ? UNION ALL"
                           " SELECT n, prompt FROM turns_archive WHERE session = ? ORDER BY n DESC LIMIT 1",
                           (session, session)).fetchone()
        return row is not None and int(row[0]) == words.turn and words_held(str(row[1] or "")) == words.held

    @staticmethod
    def _pin_taken(conn: sqlite3.Connection, entry_id: str | None, action: str, words: PinWords | None,
                   session: str | None) -> str | None:
        """One instruction covers one entry: the other entry these words already pinned (or unpinned), when their
        sentence names no id. None when the words are free, name ids, or are not a sentence of a session's turn.
        The unpin a moved pin leaves on the record it moved from is part of that move, and is no use of the words."""
        if words is None or not words.single or words.turn is None or not words.sentence or not session:
            return None
        row = conn.execute(
            "SELECT entry FROM pin_events WHERE session = ? AND turn = ? AND sentence = ? AND action = ?"
            " AND entry != ? AND NOT (action = 'unpin' AND moved IS NOT NULL) ORDER BY pid LIMIT 1",
            (session, words.turn, words.sentence, action, entry_id or "")).fetchone()
        return row["entry"] if row is not None else None

    @staticmethod
    def _move_pin(conn: sqlite3.Connection, old_id: str, new_id: str, words: PinWords | None,
                  fields: Mapping[str, Any], project: str | None) -> None:
        """A pinned record was replaced on the user's words: its pin moves to the record that replaces it. Two
        events with the same words, each naming the other record: the old record's unpin and the new record's pin,
        which keeps the pin's project unless *project* names another."""
        stamp = iso()
        _was, at_project = Store._pin_now(conn, old_id)
        Store._pin_event(conn, old_id, "unpin", None, stamp, fields, words=words, moved=new_id)
        conn.execute("UPDATE records SET pinned = 0 WHERE id = ?", (old_id,))
        Store._pin_event(conn, new_id, "pin", project or at_project, stamp, fields, words=words, moved=old_id)
        conn.execute("UPDATE records SET pinned = 1 WHERE id = ?", (new_id,))

    def pin(self, entry_id: str, *, pinned: bool, project: str | None, words: PinWords,
            fields: Mapping[str, Any]) -> tuple[bool, str]:
        """Pin or unpin a record or a journal entry, on record with *words*, the user's words the caller held
        against the pin rule, and *fields* (session, surface, seat, model and model_from). A pin may name a project;
        pinning a pinned entry again with another project moves its pin there. Returns whether it was pinned before,
        and what happened: "pinned", "unpinned", "moved" (to another project), "worded" (it was pinned with no words
        on record, a pin from before pins were kept, and now has the user's), or "" when nothing changed. Raises
        StoreError for an id not in the store, PinTaken when the words cover one entry and already covered
        another, and PinStale when the user has written since the words were read."""
        with self.connect() as conn, self.transaction(conn):
            is_record = conn.execute("SELECT 1 FROM records WHERE id = ?", (entry_id,)).fetchone() is not None
            if not is_record and conn.execute("SELECT 1 FROM journal WHERE id = ?", (entry_id,)).fetchone() is None:
                raise StoreError(f"no record or journal entry has the id {entry_id}")
            was, at_project = self._pin_now(conn, entry_id)
            outcome = ("pinned" if pinned else "unpinned") if pinned != was else ""
            if pinned and was:
                last = conn.execute("SELECT quote FROM pin_events WHERE entry = ? AND action = 'pin'"
                                    " ORDER BY pid DESC LIMIT 1", (entry_id,)).fetchone()
                if project != at_project and project is not None:
                    outcome = "moved"
                elif words.quote and not (last and last["quote"]):
                    outcome, project = "worded", at_project
            if not outcome:
                return was, ""
            if not self._words_current(conn, fields.get("session"), words):
                raise PinStale()
            taken = self._pin_taken(conn, entry_id, "pin" if pinned else "unpin", words, fields.get("session"))
            if taken:
                raise PinTaken(taken)
            self._pin_event(conn, entry_id, "pin" if pinned else "unpin", project if pinned else None, iso(),
                            fields, words=words)
            if is_record:
                conn.execute("UPDATE records SET pinned = ? WHERE id = ?", (1 if pinned else 0, entry_id))
        return was, outcome

    PIN_LOG_KINDS = ("pin", "unpin", "moved", "refused")

    def log_pin_refusal(self, *, action: str, tool: str, quote: str, reason: str, fields: Mapping[str, Any],
                        entry: str | None = None, caller: str | None = None) -> None:
        """Keep one refused pin or unpin (store layout 23): what was asked, with which words, why the server
        refused it, and who asked. A refusal is shown to every session, so it keeps nothing a seat could have put
        there for another to read: *entry* is kept only when it has the shape of an id, and the quote and the
        reason pass the credential gate here too, whatever the caller checked. Raises StoreError for a credential,
        and nothing is kept."""
        entry = entry if entry and ENTRY_ID.fullmatch(entry) else None
        found = first_credential([("quote", quote), ("reason", reason)], self.secrets)
        if found:
            raise StoreError(f"the {found[0]} of a refused pin holds what looks like {found[1]}, a credential; "
                             "nothing was kept")
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO pin_refusals (entry, action, tool, quote, reason, at, session, surface, caller, seat,"
                " model, model_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (entry, action, tool, quote, reason, iso(), fields.get("session"), fields.get("surface"), caller,
                 fields.get("seat"), fields.get("model"), fields.get("model_from")))

    def pin_log(self, *, kind: str | None = None, entry: str | None = None, session: str | None = None,
                surface: str | None = None, model: str | None = None, since: str | None = None,
                limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        """Everything done with pins, newest first: every pin, unpin, moved pin and refused try, each with its
        words, session, surface, model and time. *kind* is one of PIN_LOG_KINDS: moved are the two events of a pin
        that moved with a correction, pin and unpin the rest of those. Returns the page asked for and how many
        match in all."""
        def clauses(names: Mapping[str, str | None]) -> tuple[str, list[Any]]:
            where, params = [], []
            for column, value in names.items():
                if value:
                    where.append(f"{column} = ?")
                    params.append(value)
            if since:
                where.append("at >= ?")
                params.append(since)
            return (" WHERE " + " AND ".join(where) if where else ""), params

        rows: list[dict[str, Any]] = []
        with self.connect() as conn:
            if kind != "refused":
                where, params = clauses({"entry": entry, "session": session, "surface": surface, "model": model})
                extra = {"pin": "action = 'pin' AND moved IS NULL", "unpin": "action = 'unpin' AND moved IS NULL",
                         "moved": "moved IS NOT NULL"}.get(kind or "")
                if extra:
                    where = (where + " AND " if where else " WHERE ") + extra
                for row in conn.execute("SELECT * FROM pin_events" + where, params).fetchall():
                    item = dict(row)
                    item.update(kind="moved" if item["moved"] else item["action"], refused=False, order=item["pid"])
                    rows.append(item)
            if kind in (None, "refused"):
                where, params = clauses({"entry": entry, "session": session, "surface": surface, "model": model})
                for row in conn.execute("SELECT * FROM pin_refusals" + where, params).fetchall():
                    item = dict(row)
                    item.update(kind="refused", refused=True, order=item["fid"])
                    rows.append(item)
        rows.sort(key=lambda item: (str(item["at"]), item["refused"], item["order"]), reverse=True)
        return rows[offset:offset + limit], len(rows)

    def pins_now(self) -> list[dict[str, Any]]:
        """Every entry pinned now, records and journal entries, the latest pin first, each with the pin on its
        record: "pin" holds the latest pin event (its words, turn, sentence, session, surface, model, time and
        project), and "table" says record or journal. A pinned record that another record has replaced is still
        here, with superseded_by: no opening shows it, and it stays pinned until it is unpinned."""
        with self.connect() as conn:
            latest = {row["entry"]: dict(row) for row in conn.execute(
                "SELECT e.* FROM pin_events e WHERE e.pid = (SELECT max(pid) FROM pin_events x WHERE"
                " x.entry = e.entry AND x.action = 'pin')").fetchall()}
            records = [row_dict(row) for row in conn.execute(
                _RECORD_SELECT + " WHERE r.pinned = 1 AND r.system IS NULL").fetchall()]
            journal = self._with_note_status(conn, [row_dict(row) for row in conn.execute(
                "SELECT j.* FROM journal j WHERE (SELECT e.action FROM pin_events e WHERE e.entry = j.id"
                " ORDER BY e.pid DESC LIMIT 1) = 'pin'").fetchall()])
        out = [{**row, "table": "record", "pin": latest.get(row["id"])} for row in records]
        out += [{**row, "table": "journal", "pin": latest.get(row["id"])} for row in journal]
        out.sort(key=lambda row: ((row["pin"] or {}).get("pid") or 0, str(row.get("created_at") or "")), reverse=True)
        return out

    def tagged(self, tag: str, *, limit: int = 50, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        """Every record and journal entry that carries exactly *tag*, as it was stored, newest first: each with
        "table" (record or journal). Returns the page asked for and how many carry it in all."""
        with self.connect() as conn:
            rows = [{**row_dict(row), "table": "record"} for row in conn.execute(
                _RECORD_SELECT + " WHERE r.system IS NULL AND EXISTS (SELECT 1 FROM json_each(r.tags)"
                " WHERE json_each.value = ?)", (tag,)).fetchall()]
            rows += [{**row_dict(row), "table": "journal"} for row in conn.execute(
                "SELECT j.* FROM journal j WHERE EXISTS (SELECT 1 FROM json_each(j.tags) WHERE json_each.value = ?)",
                (tag,)).fetchall()]
        rows.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
        return rows[offset:offset + limit], len(rows)

    def tags_in_use(self) -> list[dict[str, Any]]:
        """Every tag on a record or a journal entry, with how many of each carry it, the most used first."""
        counts: dict[str, dict[str, int]] = {}
        with self.connect() as conn:
            for table, key in (("records", "records"), ("journal", "journal")):
                where = " WHERE records.system IS NULL" if table == "records" else ""
                for row in conn.execute(f"SELECT json_each.value AS tag, COUNT(*) AS n FROM {table},"
                                        f" json_each({table}.tags){where} GROUP BY tag").fetchall():
                    counts.setdefault(str(row["tag"]), {"records": 0, "journal": 0})[key] = int(row["n"])
        return sorted(({"tag": tag, **found} for tag, found in counts.items()),
                      key=lambda item: (-(item["records"] + item["journal"]), item["tag"]))

    def pin_events(self, entry_id: str) -> list[dict[str, Any]]:
        """An entry's pins and unpins, newest first."""
        with self.connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM pin_events WHERE entry = ? ORDER BY pid DESC",
                                                  (entry_id,)).fetchall()]

    def pins_by_project(self) -> dict[str, list[dict[str, Any]]]:
        """Every entry pinned now whose pin names a project, by that project, the latest pin first: records with
        "table" record, journal entries with "table" journal."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT e.entry, e.project FROM pin_events e WHERE e.action = 'pin' AND e.project IS NOT NULL"
                " AND e.pid = (SELECT max(pid) FROM pin_events x WHERE x.entry = e.entry) ORDER BY e.pid DESC"
            ).fetchall()
            out: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                record = conn.execute(_RECORD_SELECT + " WHERE r.id = ?", (row["entry"],)).fetchone()
                entry = (dict(row_dict(record), table="record") if record is not None else
                         dict(row_dict(conn.execute("SELECT * FROM journal WHERE id = ?", (row["entry"],)).fetchone())
                              or {}, table="journal"))
                if entry.get("id"):
                    out.setdefault(row["project"], []).append(entry)
            return out

    def pinned_journal(self, limit: int = 50, subject: str | None = None) -> list[dict[str, Any]]:
        """The journal entries pinned now, the latest pin first, each with "pin_project", the project its pin names."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT j.*, e.project AS pin_project FROM pin_events e JOIN journal j ON j.id = e.entry"
                " WHERE e.pid = (SELECT max(pid) FROM pin_events x WHERE x.entry = e.entry) AND e.action = 'pin'"
                + (" AND j.subject = ?" if subject else "") + " ORDER BY e.pid DESC LIMIT ?",
                ([subject] if subject else []) + [limit]).fetchall()
            return self._with_note_status(conn, [row_dict(r) for r in rows])

    # ------------------------------------------------------------------ a note's status (layout 20)

    NOTE_STATUSES = ("open", "in progress", "on hold", "seen", "answered", "closed")
    NOTE_SET = ("open", "in progress", "on hold", "answered", "closed")      # a session sets these; seen is stamped

    @staticmethod
    def _with_note_status(conn: sqlite3.Connection, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Each note with "note_status", its latest status, open when it has none; other entries as they are."""
        notes = [entry["id"] for entry in entries if entry.get("kind") == "note"]
        latest: dict[str, str] = {}
        if notes:
            marks = ", ".join("?" for _ in notes)
            latest = {row["entry"]: row["status"] for row in conn.execute(
                f"SELECT entry, status FROM note_status WHERE nid IN (SELECT max(nid) FROM note_status"
                f" WHERE entry IN ({marks}) GROUP BY entry)", notes).fetchall()}
        for entry in entries:
            if entry.get("kind") == "note":
                entry["note_status"] = latest.get(entry["id"], "open")
        return entries

    def note_status_now(self, entry_id: str) -> str:
        """A note's status now: its latest change, open when it has none."""
        with self.connect() as conn:
            return self._note_now(conn, entry_id)

    def note_changes(self, entry_id: str) -> list[dict[str, Any]]:
        """A note's record: every change to its status, newest first."""
        with self.connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM note_status WHERE entry = ? ORDER BY nid DESC",
                                                  (entry_id,)).fetchall()]

    @staticmethod
    def _note_now(conn: sqlite3.Connection, entry_id: str) -> str:
        row = conn.execute("SELECT status FROM note_status WHERE entry = ? ORDER BY nid DESC LIMIT 1",
                           (entry_id,)).fetchone()
        return row["status"] if row else "open"

    def _seen_due(self, conn: sqlite3.Connection, entry_id: str, session_id: str) -> bool:
        """Whether a note shown to a session still needs its seen stamp from it: a note, not that session's own,
        open or seen, and not stamped by that session before."""
        row = conn.execute("SELECT kind, session FROM journal WHERE id = ?", (entry_id,)).fetchone()
        if row is None or row["kind"] != "note" or row["session"] == session_id:
            return False
        if self._note_now(conn, entry_id) not in ("open", "seen"):
            return False
        return conn.execute("SELECT 1 FROM note_status WHERE entry = ? AND status = 'seen' AND session = ?",
                            (entry_id, session_id)).fetchone() is None

    SEEN_WAIT_MS = 250          # how long a seen stamp waits for another writer before it is left for the next read

    def stamp_seen(self, note_ids: Sequence[str], session: Mapping[str, Any] | None) -> list[str]:
        """The server's seen: each of these notes, put whole into a response for *session*, is stamped seen by it,
        once per session, while the note is open or seen; a note a session has moved on (in progress, on hold,
        answered, closed) is left as it is, and so is a note the session wrote. Returns the ids stamped.

        It first looks, without writing, at which of them still need a stamp: when none does, nothing is written and
        no writer is waited for. When some do and another writer holds the store, it waits SEEN_WAIT_MS and then
        leaves the stamp for the next response that shows the note: a response is never held up or lost over it."""
        if not session or not note_ids:
            return []
        stamped: list[str] = []
        stamp = iso()
        with self.connect() as conn:
            due = [entry_id for entry_id in dict.fromkeys(note_ids) if self._seen_due(conn, entry_id, session["id"])]
            if not due:
                return []
            conn.execute(f"PRAGMA busy_timeout={self.SEEN_WAIT_MS}")
            try:
                with self.transaction(conn):
                    for entry_id in due:
                        if not self._seen_due(conn, entry_id, session["id"]):      # stamped in the meantime
                            continue
                        conn.execute("INSERT INTO note_status (entry, at, status, how, session, surface, seat, model,"
                                     " model_from) VALUES (?, ?, 'seen', 'stamped', ?, ?, ?, ?, ?)",
                                     (entry_id, stamp, session["id"], session.get("surface"), session.get("seat"),
                                      session.get("model"), session.get("model_from")))
                        stamped.append(entry_id)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                log.info("seen not stamped for %d note(s) shown to %s: another writer holds the store; the next "
                         "response that shows them stamps them", len(due), short_id(session["id"]))
                return []
        return stamped

    def set_note_status(self, entry_id: str, status: str, fields: Mapping[str, Any]) -> tuple[str, str]:
        """A session sets a note's status, one of NOTE_SET, on record with *fields* (session, surface, seat, model and
        model_from). Returns (before, after); a status the note holds already changes nothing. Raises StoreError for
        an entry that is no note, or a status a session may not set."""
        if status not in self.NOTE_SET:
            raise StoreError(f"a session sets a note's status to one of {', '.join(self.NOTE_SET)}; seen is stamped "
                             "by the server")
        with self.connect() as conn, self.transaction(conn):
            row = conn.execute("SELECT kind FROM journal WHERE id = ?", (entry_id,)).fetchone()
            if row is None:
                raise StoreError(f"no journal entry has the id {entry_id}")
            if row["kind"] != "note":
                raise StoreError(f"{entry_id} is a {row['kind']}; only a note has a status")
            before = self._note_now(conn, entry_id)
            if before != status:
                conn.execute("INSERT INTO note_status (entry, at, status, how, session, surface, seat, model,"
                             " model_from) VALUES (?, ?, ?, 'set', ?, ?, ?, ?, ?)",
                             (entry_id, iso(), status, fields.get("session"), fields.get("surface"),
                              fields.get("seat"), fields.get("model"), fields.get("model_from")))
        return before, status

    # ------------------------------------------------------------------ the bulletin board (board.py, layout 13)

    _BOARD_ORDER = "CASE type WHEN 'project' THEN 0 WHEN 'decision' THEN 1 ELSE 2 END, updated_at DESC, id"

    def board_items(self, *, open_only: bool = True, subject: str | None = None) -> list[dict[str, Any]]:
        """The board: projects, then decisions, then tasks, each newest change first. With *open_only* (the default),
        only the items not closed; with *subject*, only that project's."""
        where, params = ["1 = 1"], []
        if open_only:
            where.append("closed_at IS NULL")
        if subject:
            where.append("subject = ?")
            params.append(subject)
        with self.connect() as conn:
            rows = conn.execute(f"SELECT * FROM board_items WHERE {' AND '.join(where)} ORDER BY {self._BOARD_ORDER}",
                                params).fetchall()
            return self._with_links(conn, [dict(r) for r in rows])

    def board_item(self, item_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM board_items WHERE id = ?", (item_id,)).fetchone()
            return self._with_links(conn, [dict(row)])[0] if row else None

    @staticmethod
    def _with_links(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Each item with its links, in the order they were given: "links", a list of kind, title and address."""
        by_item: dict[str, list[dict[str, Any]]] = {item["id"]: [] for item in items}
        if by_item:
            marks = ", ".join("?" for _ in by_item)
            for row in conn.execute(f"SELECT item, kind, title, address FROM board_links WHERE item IN ({marks})"
                                    " ORDER BY item, n", list(by_item)).fetchall():
                by_item[row["item"]].append({"kind": row["kind"], "title": row["title"], "address": row["address"]})
        for item in items:
            item["links"] = by_item[item["id"]]
        return items

    def board_changes(self, item_id: str) -> list[dict[str, Any]]:
        """An item's record: every change to it, newest first."""
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM board_changes WHERE item = ? ORDER BY cid DESC", (item_id,)).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------ transport sessions

    CLIENT_FIELD_MAX = 200                          # characters kept of a client's name, and of its version
    TRANSPORT_SEEN_EVERY = timedelta(minutes=1)     # how often, at most, a transport session's last_seen moves

    def _client_field(self, value: str | None) -> str | None:
        """A client's name or version as a transport session keeps it: its first CLIENT_FIELD_MAX characters, made
        visible (visible(): each character a person cannot see, a line break among them, as an escape, and each
        backslash as two), and not at all when it holds what looks like a credential, raw, cut or made visible (the
        credential gate)."""
        if not value:
            return None
        cut = value[:self.CLIENT_FIELD_MAX]
        kept = visible(cut)
        return None if first_credential([("client", [value, cut, kept])], self.secrets) else kept

    def open_transport(self, client_name: str | None, client_version: str | None, protocol: str) -> dict[str, Any]:
        """Keep a new transport session (store layout 26): a new id for an MCP initialize, with the name and version
        its client gave there and the protocol the server answered. Each of the two passes the credential gate on its
        own: one that does not is left out, and the transport session is kept without it.

        Writing it is the server's own note, held to the rule of a seen stamp: when another
        writer holds the store it waits SEEN_WAIT_MS and is then kept in memory, given and known all the same, and
        the next transport session call that finds the store free writes it (_write_transports)."""
        stamp = iso()
        row = {"id": "t_" + secrets.token_hex(12), "client_name": self._client_field(client_name),
               "client_version": self._client_field(client_version), "protocol": protocol, "created_at": stamp,
               "last_seen": stamp, "ended_at": None}
        with self._transports_lock:
            self._transports_unwritten[row["id"]] = row
        self._write_transports()
        return dict(row)

    def _write_transports(self) -> bool:
        """Write what waits in memory: transport sessions given, and ends of them, while another writer held the
        store. When nothing waits, nothing is written and no writer is waited for. When another writer still holds
        the store, this waits SEEN_WAIT_MS and leaves all of it for the next call: nothing waiting is dropped while
        the service runs, and one still waiting when it stops is forgotten, as every transport session was before
        layout 26. What is written leaves memory, so a later call opens no write for it.

        True when nothing waited, so no writer was waited for. False when it opened a write, which may have waited
        for another writer, whether the write then got through or not: a caller that would write next does not
        wait again."""
        with self._transports_lock:
            rows = list(self._transports_unwritten.values())
            ends = list(self._transport_ends_unwritten.items())
        if not rows and not ends:
            return True
        with self.connect() as conn:
            conn.execute(f"PRAGMA busy_timeout={self.SEEN_WAIT_MS}")
            try:
                with self.transaction(conn):
                    for row in rows:
                        conn.execute(
                            "INSERT OR IGNORE INTO transport_sessions (id, client_name, client_version, protocol,"
                            " created_at, last_seen) VALUES (?, ?, ?, ?, ?, ?)",
                            (row["id"], row["client_name"], row["client_version"], row["protocol"],
                             row["created_at"], row["last_seen"]))
                    for transport_id, ended in ends:
                        conn.execute("UPDATE transport_sessions SET ended_at = ? WHERE id = ? AND ended_at IS NULL",
                                     (ended, transport_id))
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc) and "busy" not in str(exc):
                    raise
                log.info("%d transport session(s) and %d end(s) wait in memory: another writer holds the store; the "
                         "next call that finds it free writes them", len(rows), len(ends))
                return False
        with self._transports_lock:
            for row in rows:
                self._transports_unwritten.pop(row["id"], None)
            for transport_id, ended in ends:
                if self._transport_ends_unwritten.get(transport_id) == ended:
                    del self._transport_ends_unwritten[transport_id]
        return False

    def transport(self, transport_id: str) -> dict[str, Any] | None:
        """The transport session the server gave as *transport_id*, else None: an id it never gave, or one ended
        (DELETE /mcp). Nothing runs out: one unused for days is the same. Its last_seen moves to now when it is
        TRANSPORT_SEEN_EVERY old or more, so a busy client is not a write on every request.

        Moving last_seen is the server's own note, not the call's, so it is held to the rule of a seen stamp: when
        another writer holds the store it waits SEEN_WAIT_MS and is then left for a later call. A call is never held
        up or lost over it, and the transport session comes back all the same. One given or ended while another
        writer held the store is known from memory until it is written, which this tries first.

        A call waits for another writer once at most: when it has just tried to write what waited in memory, which may
        have waited for one, last_seen moves only if no writer holds the store at that moment, and is otherwise left for
        a later call with no second wait."""
        may_wait = self._write_transports()
        with self._transports_lock:
            if transport_id in self._transport_ends_unwritten:
                return None
            unwritten = self._transports_unwritten.get(transport_id)
        if unwritten is not None:
            return dict(unwritten)
        now = utcnow()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM transport_sessions WHERE id = ? AND ended_at IS NULL",
                               (transport_id,)).fetchone()
            if row is None:
                return None
            if row["last_seen"] <= iso(now - self.TRANSPORT_SEEN_EVERY):
                # No wait when this call may have waited for another writer already: it tries the store once.
                conn.execute(f"PRAGMA busy_timeout={self.SEEN_WAIT_MS if may_wait else 0}")
                try:
                    conn.execute("UPDATE transport_sessions SET last_seen = ? WHERE tid = ? AND ended_at IS NULL",
                                 (iso(now), row["tid"]))
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc) and "busy" not in str(exc):
                        raise
                    log.info("a transport session's last use was not moved: another writer holds the store; a "
                             "later call moves it")
                    return row_dict(row)
                row = conn.execute("SELECT * FROM transport_sessions WHERE tid = ?", (row["tid"],)).fetchone()
            return row_dict(row)

    def end_transport(self, transport_id: str) -> None:
        """DELETE /mcp: the transport session is marked ended, and kept. An id the server never gave, or one ended
        already, is left as it is, and nothing is written for it.

        The end is held to the rule of a seen stamp, as a new transport session is: when another
        writer holds the store it waits SEEN_WAIT_MS and is then kept in memory, the id served as ended at once,
        and the next call that finds the store free writes it."""
        with self._transports_lock:
            unwritten = transport_id in self._transports_unwritten
        if not unwritten:
            with self.connect() as conn:
                if conn.execute("SELECT 1 FROM transport_sessions WHERE id = ? AND ended_at IS NULL",
                                (transport_id,)).fetchone() is None:
                    return
        with self._transports_lock:
            self._transport_ends_unwritten.setdefault(transport_id, iso())
        self._write_transports()

    def subject_colors(self) -> dict[str, str]:
        """Each colored subject's color now: the newest row of subject_colors for it (store layout 25). A subject
        with no row has none, and the pages show it gray, as they do one whose newest row is gray or a name
        colors.CHOICES does not hold."""
        with self.connect() as conn:
            rows = conn.execute("SELECT subject, color FROM subject_colors AS c WHERE cid = "
                                "(SELECT max(cid) FROM subject_colors WHERE subject = c.subject)").fetchall()
        return {row["subject"]: row["color"] for row in rows}

    def set_subject_color(self, subject: str, color: str, change: Mapping[str, Any]) -> tuple[str, str]:
        """Color *subject* on the pages, on the user's words: *change* holds them (quote, quote_found) and who asks
        (session, surface, seat, model, model_from), as a board change does. One new row, the newest of its
        subject; nothing is written over or deleted, and gray takes a subject back. A subject already that color
        gets no row. Returns its color before and now, gray for none. Raises StoreError for a color outside
        colors.CHOICES, or no subject."""
        if color not in colors.CHOICES:
            raise StoreError(f"a subject's color is one of {colors.said()}, not {color!r}")
        if not subject:
            raise StoreError("a color needs the subject it colors")
        with self.connect() as conn, self.transaction(conn):
            row = conn.execute("SELECT color FROM subject_colors WHERE subject = ? ORDER BY cid DESC LIMIT 1",
                               (subject,)).fetchone()
            before = row["color"] if row is not None else colors.GRAY
            if before != color:
                conn.execute(
                    "INSERT INTO subject_colors (subject, color, at, quote, quote_found, session, surface, seat, model,"
                    " model_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (subject, color, iso(), str(change.get("quote") or ""), change.get("quote_found"),
                     change.get("session"), change.get("surface"), change.get("seat"), change.get("model"),
                     change.get("model_from") if change.get("model") else None))
        return before, color

    def subject_color_changes(self, subject: str) -> list[dict[str, Any]]:
        """Every change of *subject*'s color, newest first, each with the user's words and who made it."""
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM subject_colors WHERE subject = ? ORDER BY cid DESC",
                                (subject,)).fetchall()
        return [row_dict(row) for row in rows]

    def board_counts(self) -> dict[str, int]:
        with self.connect() as conn:
            open_, closed = conn.execute("SELECT count(*) - count(closed_at), count(closed_at) FROM board_items"
                                         ).fetchone()
        return {"open": int(open_ or 0), "closed": int(closed or 0)}

    @staticmethod
    def _board_change(conn: sqlite3.Connection, item_id: str, what: str, before: str | None, after: str | None,
                      stamp: str, change: Mapping[str, Any]) -> None:
        conn.execute(
            "INSERT INTO board_changes (item, at, what, before, after, quote, quote_found, session, surface, seat, model,"
            " model_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (item_id, stamp, what, before, after, change["quote"], change.get("quote_found"), change.get("session"),
             change.get("surface"), change.get("seat"), change.get("model"), change.get("model_from")))

    def board_add(self, *, item_type: str, name: str, status: str, description: str, subject: str | None,
                  change: Mapping[str, Any], links: Sequence[Mapping[str, str]] = ()) -> dict[str, Any]:
        """A new item, with the next id of its type (d-1, t-1, p-1, b-1): ids are never reused, since nothing is
        deleted. *change* is who asked: the quote, what the check of it found, and the session, surface, seat and
        model. *links* are its links, each a kind, a title and an address, made with it and never changed."""
        stamp = iso()
        prefix = board.PREFIX[item_type]
        with self.connect() as conn, self.transaction(conn):
            top = conn.execute("SELECT max(CAST(substr(id, 3) AS INTEGER)) FROM board_items WHERE type = ?",
                               (item_type,)).fetchone()[0]
            item_id = f"{prefix}-{int(top or 0) + 1}"
            closed = stamp if board.is_closed(item_type, status) else None
            conn.execute("INSERT INTO board_items (id, type, name, status, description, subject, created_at, updated_at,"
                         " closed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (item_id, item_type, name, status, description, subject, stamp, stamp, closed))
            self._board_change(conn, item_id, "added", None, f"{item_type}, {status}: {name}", stamp, change)
            for n, link in enumerate(links, 1):
                conn.execute("INSERT INTO board_links (item, n, kind, title, address) VALUES (?, ?, ?, ?, ?)",
                             (item_id, n, link["kind"], link["title"], link["address"]))
        return self.board_item(item_id) or {}

    def board_update(self, item_id: str, fields: Mapping[str, str | None],
                     change: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
        """Change an item's status, a change on record. Returns the item and the fields that changed; a status given
        that it already holds changes nothing. Once an item is made only its status changes (store layout 19): any
        other field is refused, and nothing is changed."""
        others = sorted(set(fields) - {"status"})
        if others:
            raise StoreError(f"only a board item's status changes once it is made, not its {', '.join(others)}")
        stamp = iso()
        changed: list[str] = []
        with self.connect() as conn, self.transaction(conn):
            row = conn.execute("SELECT * FROM board_items WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                raise StoreError(f"no board item has the id {item_id}")
            item = dict(row)
            for field in ("status",):
                if field not in fields or fields[field] == item[field]:
                    continue
                conn.execute(f"UPDATE board_items SET {field} = ?, updated_at = ? WHERE id = ?",
                             (fields[field], stamp, item_id))
                self._board_change(conn, item_id, field, item[field], fields[field], stamp, change)
                changed.append(field)
            if "status" in changed:
                closed = board.is_closed(item["type"], str(fields["status"]))
                conn.execute("UPDATE board_items SET closed_at = ? WHERE id = ?", (stamp if closed else None, item_id))
        return self.board_item(item_id) or {}, changed

    def session_prompts(self, session_id: str) -> list[str]:
        """The prompts the store keeps from a session, live and archived: what board_write checks a quote against.
        Empty for a session that keeps none (a chat seat, or with the conversation copies off)."""
        with self.connect() as conn:
            rows = conn.execute("SELECT prompt FROM turns WHERE session = ? UNION ALL"
                                " SELECT prompt FROM turns_archive WHERE session = ?", (session_id, session_id)).fetchall()
            return [str(r[0]) for r in rows if r[0]]

    def newest_prompt(self, session_id: str) -> tuple[int, str] | None:
        """A session's newest turn as the pin rule reads it: its number and the prompt the store keeps for it, which
        is empty for a turn marked not to keep or one whose prompt never arrived. None for a session that keeps no
        turns (a chat seat, or with the conversation copies off)."""
        with self.connect() as conn:
            row = conn.execute("SELECT n, prompt FROM turns WHERE session = ? UNION ALL"
                               " SELECT n, prompt FROM turns_archive WHERE session = ? ORDER BY n DESC LIMIT 1",
                               (session_id, session_id)).fetchone()
        return (int(row[0]), str(row[1] or "")) if row is not None else None

    def checkpoint_entry(self, session: str, turns_from: int, turns_to: int) -> dict[str, Any] | None:
        """The checkpoint the server already wrote for exactly these turns of this session, if any."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM journal WHERE kind = 'checkpoint' AND session = ? AND turns_from = ? AND turns_to = ?"
                f" AND {_AUTO_SQL.format(tags='journal.tags')} ORDER BY jid LIMIT 1",
                (session, turns_from, turns_to),
            ).fetchone()
            return row_dict(row)

    def checkpoint_before(self, session: str, before: str) -> dict[str, Any] | None:
        """The session's newest checkpoint, written by the server or the session itself, dated before *before*."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM journal WHERE kind = 'checkpoint' AND session = ? AND created_at < ?"
                " ORDER BY created_at DESC, jid DESC LIMIT 1",
                (session, before),
            ).fetchone()
            return row_dict(row)

    def session_tags(self, session: str, limit: int = 20) -> list[str]:
        """The tags on a session's records and journal entries, most used first; auto left out."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT tag, COUNT(*) AS n FROM ("
                " SELECT lower(json_each.value) AS tag FROM records, json_each(records.tags) WHERE records.session = ?"
                " UNION ALL"
                " SELECT lower(json_each.value) AS tag FROM journal, json_each(journal.tags) WHERE journal.session = ?"
                ") WHERE tag != 'auto' GROUP BY tag ORDER BY n DESC, tag LIMIT ?",
                (session, session, limit),
            ).fetchall()
            return [r["tag"] for r in rows]

    def journal_last_by_session(self, session: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM journal WHERE session = ? ORDER BY created_at DESC, jid DESC LIMIT 1", (session,)
            ).fetchone()
            return row_dict(row)

    def journal_count_since(self, since: str | None, exclude_session: str | None = None) -> int:
        where = ["1 = 1"]
        params: list[Any] = []
        if since:
            where.append("created_at > ?")
            params.append(since)
        if exclude_session:
            where.append("(session IS NULL OR session != ?)")
            params.append(exclude_session)
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM journal WHERE " + " AND ".join(where), params).fetchone()
            return int(row["n"])

    def journal_count(self, *, subject: str | None = None, surface: str | Sequence[str] | None = None,
                      before: tuple[str, int] | None = None, tag: str | None = None) -> int:
        """How many journal entries: on one subject, from one surface, or carrying one tag (as journal_entries reads
        it), when given; with *before*, only those journal_entries lists after that place."""
        where = ["1 = 1"]
        params: list[Any] = []
        tagged = _tag_clause(tag)
        if tagged:
            where.append(tagged[0])
            params.extend(tagged[1])
        if subject:
            where.append("subject = ?")
            params.append(subject)
        clause = _surface_clause(surface)
        if clause:
            where.append(clause[0])
            params.extend(clause[1])
        if before:
            where.append(_BEFORE_SQL)
            params.extend((before[0], before[0], before[1]))
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM journal WHERE " + " AND ".join(where), params).fetchone()
            return int(row["n"])

    def journal_order(self, subject: str | None = None,
                      surface: str | Sequence[str] | None = None, tag: str | None = None) -> list[tuple[str, str]]:
        """Every journal entry's id and time, newest first, the order journal_entries pages in; one subject's, one
        surface's, or those carrying one tag (as journal_entries reads it), when given."""
        where: list[str] = ["1 = 1"]
        params: list[Any] = []
        tagged = _tag_clause(tag)
        if tagged:
            where.append(tagged[0])
            params.extend(tagged[1])
        if subject:
            where.append("subject = ?")
            params.append(subject)
        clause = _surface_clause(surface)
        if clause:
            where.append(clause[0])
            params.extend(clause[1])
        with self.connect() as conn:
            rows = conn.execute("SELECT id, created_at FROM journal WHERE " + " AND ".join(where)
                                + " ORDER BY created_at DESC, jid DESC", params).fetchall()
            return [(r["id"], r["created_at"]) for r in rows]

    def journal_subjects(self) -> list[tuple[str, int]]:
        """The subjects journal entries carry, each with how many entries, most first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT subject, COUNT(*) AS n FROM journal WHERE subject IS NOT NULL AND subject != ''"
                " GROUP BY subject ORDER BY n DESC, subject"
            ).fetchall()
            return [(r["subject"], int(r["n"])) for r in rows]

    def journal_surfaces(self) -> list[tuple[str, int]]:
        """The surface words journal entries were written from (the five in SEATS; unknown for an entry whose
        session never said; any other word as stored), each with how many entries, most first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT COALESCE(surface, 'unknown') AS surface, COUNT(*) AS n FROM journal"
                " GROUP BY COALESCE(surface, 'unknown') ORDER BY n DESC, surface"
            ).fetchall()
            return [(r["surface"], int(r["n"])) for r in rows]

    # ------------------------------------------------------------------ sessions

    def mint_session(self, surface: str = "unknown", seat: str | None = None) -> dict[str, Any]:
        stamp = iso()
        with self.connect() as conn, self.transaction(conn):
            for _ in range(20):
                candidate = "s_" + "".join(secrets.choice(_SESSION_ALPHABET) for _ in range(4))
                if conn.execute("SELECT 1 FROM sessions WHERE id = ?", (candidate,)).fetchone() is None:
                    conn.execute(
                        "INSERT INTO sessions (id, surface, seat, started_at, last_seen) VALUES (?, ?, ?, ?, ?)",
                        (candidate, surface or "unknown", seat, stamp, stamp),
                    )
                    return row_dict(conn.execute("SELECT * FROM sessions WHERE id = ?", (candidate,)).fetchone())
        raise StoreError("could not mint a session id after 20 attempts")

    def register_session(self, session_id: str, surface: str, seat: str | None = None,
                         subject: str | None = None, *, started_at: str | None = None,
                         last_seen: str | None = None) -> dict[str, Any]:
        """Create a session with a caller-chosen id (Claude Code hooks carry their own).
        A second registration touches it and fills in a subject it did not have. The times are now, unless
        given (an importer may give a session the times of its first and last entry)."""
        stamp = iso()
        with self.connect() as conn, self.transaction(conn):
            conn.execute(
                "INSERT INTO sessions (id, surface, seat, started_at, last_seen, subject) VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(id) DO UPDATE SET last_seen = excluded.last_seen, ended_at = NULL,"
                " subject = coalesce(sessions.subject, excluded.subject)",
                (session_id, surface or "unknown", seat, started_at or stamp, last_seen or stamp, subject),
            )
            return row_dict(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())

    def set_session_subject(self, session_id: str, subject: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET subject = ? WHERE id = ? AND subject IS NULL", (subject, session_id))

    def set_session_model(self, session_id: str, model: str, via: str) -> dict[str, Any] | None:
        """The model a session's entries carry when a write names none. *via* is "client" (Claude Code or Codex
        named it in a hook; the client knows, so it stands and is updated whenever the client names another) or
        "open" (the session named itself at memory_open; kept unless its client named one). Returns the session
        as it stands after, or None when the store has no such session."""
        if via not in SESSION_MODEL_FROM:
            raise StoreError(f"how a session's model is known must be open or client, got {via!r}")
        if model_name(model) != model:
            raise StoreError(f"{model!r} is not a model's name")
        with self.connect() as conn, self.transaction(conn):
            if via == "client":
                conn.execute("UPDATE sessions SET model = ?, model_from = 'client', model_at = ?"
                             " WHERE id = ? AND (model IS NOT ? OR model_from IS NOT 'client')",
                             (model, iso(), session_id, model))
            else:
                conn.execute("UPDATE sessions SET model = ?, model_from = 'open', model_at = ?"
                             " WHERE id = ? AND model_from IS NOT 'client' AND model IS NOT ?",
                             (model, iso(), session_id, model))
            return row_dict(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())

    def set_session_surface(self, session_id: str, surface: str) -> None:
        """A session opened as unknown takes the first surface named later; a known surface never changes."""
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET surface = ? WHERE id = ? AND (surface IS NULL OR surface = 'unknown')",
                         (surface, session_id))

    def end_session(self, session_id: str) -> None:
        stamp = iso()
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET ended_at = ?, last_seen = ? WHERE id = ?", (stamp, stamp, session_id))

    def get_session(self, session_id: str | None) -> dict[str, Any] | None:
        if not session_id:
            return None
        with self.connect() as conn:
            return row_dict(conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())

    def touch_session(self, session_id: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET last_seen = ? WHERE id = ?", (iso(), session_id))

    def mark_session_read(self, session_id: str) -> None:
        stamp = iso()
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET last_read_at = ?, last_seen = ? WHERE id = ?", (stamp, stamp, session_id))

    def set_ingest(self, session_id: str, on: bool) -> None:
        """The per-session ingest switch."""
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET ingest_on = ? WHERE id = ?", (1 if on else 0, session_id))

    def set_focus(self, session_id: str, on: bool) -> None:
        """Focus mode's switch, one session's own (render.narrowed): per session, never across all of them. Every
        session starts with it off."""
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET focus_on = ? WHERE id = ?", (1 if on else 0, session_id))

    def idle_sessions(self, before: str) -> list[dict[str, Any]]:
        """Sessions not ended and not seen since *before* that have turns past their last checkpoint."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sessions WHERE ended_at IS NULL AND last_seen < ? AND turn_count > last_checkpoint_turn"
                " ORDER BY last_seen",
                (before,),
            ).fetchall()
            return [row_dict(r) for r in rows]

    # ------------------------------------------------------------------ turns (the Claude Code mirror)

    @staticmethod
    def _advance_codex(conn: sqlite3.Connection, session_id: str) -> None:
        """Advance through paired turns and explicitly interrupted terminal gaps only."""
        closed = conn.execute("SELECT turn_count FROM sessions WHERE id = ?", (session_id,)).fetchone()[0]
        while conn.execute(
            "SELECT 1 FROM codex_turns WHERE session = ? AND n = ?"
            " AND ((prompt_hash IS NOT NULL AND reply_hash IS NOT NULL) OR interrupted = 1)",
            (session_id, closed + 1),
        ).fetchone() is not None:
            closed += 1
        conn.execute("UPDATE sessions SET turn_count = ?, last_seen = ? WHERE id = ?", (closed, iso(), session_id))

    @staticmethod
    def _codex_out_of_scope(session: Mapping[str, Any] | None, subject: str | None) -> bool:
        """Whether a Codex event is not its session's: a session of another surface, or another project than the
        session's. An event names its folder's project, or none when the folder gives none (a cloud /workspace): one
        that names none fits its session whatever its project, so a project memory_open gives a session later never
        refuses its next turn. A session with none is not refused an event that names one: its start fills it in, as a
        Claude Code session's start does (register_session)."""
        if session is None or session["surface"] != "codex":
            return True
        return bool(session["subject"]) and bool(subject) and session["subject"] != subject

    def record_codex_lifecycle(self, session_id: str, subject: str | None, event_id: str,
                               event: str, payload_hash: str, turn_id: str = "", *,
                               older: bool = False) -> dict[str, Any]:
        """A durable lifecycle receipt. A replay does not reopen or re-end the session, and says what was stored the
        first time. A start that names a project gives it to a session with none; one that names none leaves the
        session's as it is. An end *older* than a start or resume of the session that came before it is stored as
        received, as an older end, and does not close the session."""
        stored = {"SessionStart": "start", "SessionEnd": "end", "Interrupt": "interrupted"}[event]
        if event == "SessionEnd" and older:
            stored = "older end"
        stamp = iso()
        with self.connect() as conn, self.transaction(conn, durable=True):
            session = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if session is None and event != "SessionStart":
                raise StoreError("session scope is not registered")
            if session is not None and self._codex_out_of_scope(session, subject):
                raise StoreError("session scope conflict")
            prior = conn.execute("SELECT * FROM codex_events WHERE session = ? AND event_id = ?",
                                 (session_id, event_id)).fetchone()
            if prior is not None:
                if prior["payload_hash"] != payload_hash:
                    raise StoreError("event_id payload conflict")
                return {"session": session_id, "event_id": event_id, "turn": prior["n"],
                        "stored": prior["stored"], "repeat": True}
            if event == "SessionStart":
                conn.execute(
                    "INSERT INTO sessions (id, surface, subject, started_at, last_seen) VALUES (?, 'codex', ?, ?, ?)"
                    " ON CONFLICT(id) DO UPDATE SET last_seen = excluded.last_seen, ended_at = NULL,"
                    " subject = coalesce(sessions.subject, excluded.subject)",
                    (session_id, subject, stamp, stamp),
                )
            elif event == "SessionEnd" and not older:
                conn.execute("UPDATE sessions SET ended_at = coalesce(ended_at, ?), last_seen = ? WHERE id = ?",
                             (stamp, stamp, session_id))
            elif event == "SessionEnd":
                pass                        # an older end: the session goes on as its later start left it
            else:
                conn.execute("UPDATE sessions SET last_seen = ? WHERE id = ?", (stamp, session_id))
            n = int(session["turn_count"]) if session is not None else 0
            if turn_id:
                turn = conn.execute("SELECT * FROM codex_turns WHERE session = ? AND turn_id = ?",
                                    (session_id, turn_id)).fetchone()
                if turn is not None:
                    n = turn["n"]
                if event == "Interrupt":
                    if turn is None:
                        n = conn.execute("SELECT coalesce(max(n), 0) + 1 FROM codex_turns WHERE session = ?",
                                         (session_id,)).fetchone()[0]
                        conn.execute("INSERT INTO codex_turns (session, turn_id, n, interrupted) VALUES (?, ?, ?, 1)",
                                     (session_id, turn_id, n))
                        conn.execute("INSERT INTO turns (session, n, created_at) VALUES (?, ?, ?)",
                                     (session_id, n, stamp))
                    elif turn["prompt_hash"] is None or turn["reply_hash"] is None:
                        conn.execute("UPDATE codex_turns SET interrupted = 1 WHERE session = ? AND turn_id = ?",
                                     (session_id, turn_id))
                    self._advance_codex(conn, session_id)
            conn.execute(
                "INSERT INTO codex_events (session, event_id, turn_id, event, payload_hash, n, stored, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, event_id, turn_id, event, payload_hash, n, stored, stamp),
            )
        return {"session": session_id, "event_id": event_id, "turn": n, "stored": stored, "repeat": False}

    def queue_codex_checkpoints(self, session_id: str, every: int, *, limit: int = DEFAULT_STRETCH_CHARS,
                                clip: int = 6000) -> None:
        """Queue terminal prefixes, including explicit gaps; include a final stretch after SessionEnd.

        Coverage calculation and queue insertion share a transaction, including done jobs, so a
        retry cannot enqueue a completed stretch again. A late reply after end gets its final job.
        A stretch closes at *every* turns or at *limit* characters of clipped text (plan_stretches),
        and each one is queued with its ingest right after it when the session has ingest on, so a
        failed checkpoint holds no ingest back.
        """
        kinds: list[str] = []
        with self.connect() as conn, self.transaction(conn, durable=True):
            session = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            if session is None or session["surface"] != "codex":
                raise StoreError("session scope is not registered")
            covered = int(session["last_checkpoint_turn"])
            prefix = session_id + ":"
            for row in conn.execute("SELECT target FROM jobs WHERE kind = 'checkpoint' AND substr(target, 1, ?) = ?",
                                    (len(prefix), prefix)).fetchall():
                end = row["target"].rpartition(":")[2].partition("-")[2]
                if end.isdigit():
                    covered = max(covered, int(end))
            completed = int(session["turn_count"])
            if completed > covered:
                sizes = self._turn_sizes(conn, session_id, covered + 1, completed, clip)
                if not sizes:
                    sizes = [(n, 0) for n in range(covered + 1, completed + 1)]
                for start, end in plan_stretches(sizes, every, limit, closed=bool(session["ended_at"])):
                    target = f"{session_id}:{start}-{end}"
                    conn.execute("INSERT INTO jobs (kind, target, state, created_at) VALUES ('checkpoint', ?, 'queued', ?)",
                                 (target, iso()))
                    kinds.append("checkpoint")
                    if session["ingest_on"] and conn.execute(
                        "SELECT 1 FROM jobs WHERE kind = 'ingest' AND target = ? AND state IN ('queued', 'running')",
                        (target,),
                    ).fetchone() is None:
                        conn.execute("INSERT INTO jobs (kind, target, state, created_at) VALUES ('ingest', ?, 'queued', ?)",
                                     (target, iso()))
                        kinds.append("ingest")
        for kind in dict.fromkeys(kinds):
            for listener in self._job_listeners:
                listener(kind)

    def codex_scope(self, session_id: str, subject: str | None) -> None:
        """Raise StoreError unless *session_id* is a registered Codex session that *subject* fits (_codex_out_of_scope):
        the check every Codex turn event passes. It is here for a service that keeps no conversation copies, which
        stores no turn event and still refuses one from a session it does not know."""
        if self._codex_out_of_scope(self.get_session(session_id), subject):
            raise StoreError("session scope is not registered")

    def record_codex_event(self, session_id: str, subject: str | None, turn_id: str, event_id: str,
                           event: str, text: str, payload_hash: str, text_hash: str) -> dict[str, Any]:
        """Atomically acknowledge one Codex occurrence. Native identity is retained after archive.

        The integer turn is allocated on first observation; pairing uses turn_id, never arrival
        adjacency. Paired turns and explicit interruption gaps advance the worker's counter.
        Caller validates identifiers; turn text passes the same masking gate as Claude's mirror.

        A prompt that marks its turn or its session not to keep (marks.py), and every message of a turn or a
        session already marked, stores no text, whichever of the turn's two messages arrives first. The fingerprint
        (text_hash) is kept as for every message, so that a repeat is still known; it is not the text.
        """
        field = "prompt" if event == "UserPromptSubmit" else "reply"
        hash_field = field + "_hash"
        removed = 0
        with self.connect() as conn:
            with self.transaction(conn, durable=True):
                receipt, removed = self._codex_event(conn, session_id, subject, turn_id, event_id, event, text,
                                                     payload_hash, text_hash, field, hash_field)
            if removed:
                self._flush_removed(conn)
        if receipt.get("read_again"):
            self._wake("ingest")
        return receipt

    def _codex_event(self, conn: sqlite3.Connection, session_id: str, subject: str | None, turn_id: str,
                     event_id: str, event: str, text: str, payload_hash: str, text_hash: str, field: str,
                     hash_field: str) -> tuple[dict[str, Any], int]:
        """record_codex_event's work, inside its transaction. Returns the receipt and how many turns held text that
        a mark removed."""
        removed = 0
        session = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if self._codex_out_of_scope(session, subject):
            raise StoreError("session scope is not registered")
        prior = conn.execute("SELECT * FROM codex_events WHERE session = ? AND event_id = ?",
                             (session_id, event_id)).fetchone()
        if prior is not None:
            if prior["payload_hash"] != payload_hash:
                raise StoreError("event_id payload conflict")
            return {"session": session_id, "event_id": event_id, "turn": prior["n"],
                    "stored": "nothing", "repeat": True}, 0
        turn = conn.execute("SELECT * FROM codex_turns WHERE session = ? AND turn_id = ?",
                            (session_id, turn_id)).fetchone()
        if turn is None:
            n = conn.execute("SELECT coalesce(max(n), 0) + 1 FROM codex_turns WHERE session = ?",
                             (session_id,)).fetchone()[0]
            conn.execute("INSERT INTO codex_turns (session, turn_id, n) VALUES (?, ?, ?)",
                         (session_id, turn_id, n))
            existing_hash = None
        else:
            n, existing_hash = turn["n"], turn[hash_field]
        if existing_hash is not None and existing_hash != text_hash:
            raise StoreError("turn payload conflict")
        repeat = existing_hash is not None
        kept = True
        read_again = False
        if not repeat:
            nokeep_session = bool(session["nokeep_at"])
            if field == "prompt" and marks.session_marked(text):
                conn.execute("UPDATE sessions SET nokeep_at = coalesce(nokeep_at, ?) WHERE id = ?",
                             (iso(), session_id))
                removed += self._blank_session_turns(conn, session_id)
                nokeep_session = True
            archived = conn.execute("SELECT 1 FROM turns_archive WHERE session = ? AND n = ?",
                                    (session_id, n)).fetchone()
            table = "turns_archive" if archived is not None else "turns"
            row = conn.execute(f"SELECT nokeep, prompt != '' OR reply != '' AS held FROM {table}"
                               " WHERE session = ? AND n = ?", (session_id, n)).fetchone()
            marked_turn = field == "prompt" and marks.turn_marked(text)
            kept = not (nokeep_session or marked_turn or (row is not None and row["nokeep"]))
            if not kept:
                if row is not None and row["held"]:
                    removed += 1                   # the other message of this turn arrived first
                if archived is not None:
                    conn.execute("UPDATE turns_archive SET prompt = '', reply = '', nokeep = 1"
                                 " WHERE session = ? AND n = ?", (session_id, n))
                else:
                    conn.execute("INSERT INTO turns (session, n, created_at, nokeep) VALUES (?, ?, ?, 1)"
                                 " ON CONFLICT(session, n) DO UPDATE SET prompt = '', reply = '', nokeep = 1",
                                 (session_id, n, iso()))
                if removed and not self.index_secure:
                    for index in self._TURN_INDEXES:
                        conn.execute(f"INSERT INTO {index}({index}) VALUES ('optimize')")
            elif archived is not None:
                conn.execute(f"UPDATE turns_archive SET {field} = ? WHERE session = ? AND n = ?",
                             (self._gate_turn_text(text, field, session_id, n), session_id, n))
            else:
                conn.execute(
                    f"INSERT INTO turns (session, n, {field}, created_at) VALUES (?, ?, ?, ?)"
                    f" ON CONFLICT(session, n) DO UPDATE SET {field} = excluded.{field}",
                    (session_id, n, self._gate_turn_text(text, field, session_id, n), iso()),
                )
            conn.execute(f"UPDATE codex_turns SET {hash_field} = ? WHERE session = ? AND turn_id = ?",
                         (text_hash, session_id, turn_id))
            if kept and session["ingest_on"] and self._covering_receipt(conn, session_id, n) is not None:
                # The turn's stretch was read before this message came, so the writer never saw it: the turn is
                # read again, whole (the late reading), by an ingest job of its own.
                read_again = self._queue_reading(conn, session_id, n, "late", len(text))
            updated = conn.execute("SELECT * FROM codex_turns WHERE session = ? AND turn_id = ?",
                                   (session_id, turn_id)).fetchone()
            if (kept and updated["interrupted"] and not updated["completion_noted"]
                    and updated["prompt_hash"] is not None and updated["reply_hash"] is not None):
                notice = (f"Capture update: previously interrupted turn {session_id}#{n} now has both real messages. "
                          "Earlier checkpoints may describe an interruption gap. Read the raw turn with "
                          f"memory_search(query=\"{session_id}#{n}\", include_turns=true). "
                          "Complete capture does not establish task completion.")
                notice_id = new_id("j")
                conn.execute(
                    "INSERT INTO journal (id, kind, text, tags, for_, subject, session, surface, created_at,"
                    " categories, categories_version) VALUES (?, 'note', ?, ?, 'all', ?, ?, 'codex', ?, ?, ?)",
                    (notice_id, notice, _json_list(["auto", "capture"]), subject, session_id, iso(),
                     _json_list(categories.tag(notice)), categories.VERSION),
                )
                self._cut_passages(conn, notice_id, notice)
                conn.execute("UPDATE codex_turns SET completion_noted = 1 WHERE session = ? AND turn_id = ?",
                             (session_id, turn_id))
        stored = field if kept and not repeat else "nothing"
        conn.execute(
            "INSERT INTO codex_events (session, event_id, turn_id, event, payload_hash, n, stored, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (session_id, event_id, turn_id, event, payload_hash, n, stored, iso()),
        )
        self._advance_codex(conn, session_id)
        receipt = {"session": session_id, "event_id": event_id, "turn": n, "stored": stored, "repeat": repeat}
        if not kept:
            receipt["marked"] = True
        if read_again:
            receipt["read_again"] = True             # its turn was read before: an ingest job reads it again
        return receipt, removed

    def _gate_turn_text(self, text: str, what: str, session: str, n: int) -> str:
        """The credential gate for the mirror: every match masked, the rest kept as it came."""
        masked, labels = mask_credentials(text, self.secrets)
        if labels:
            log.info("masked %d credential(s) in the %s of turn %d, session %s: %s",
                     len(labels), what, n, short_id(session), ", ".join(labels))
        return masked

    def insert_turn(self, session: str, n: int, prompt: str, reply: str, created_at: str | None = None) -> None:
        """Upsert one mirrored turn. A second prompt for the same turn is appended, unless it repeats the
        prompt stored last (one hook delivered twice: two settings sources, or a retry); a reply replaces. A turn
        marked not to keep (marks.py) keeps nothing that arrives for it."""
        prompt = self._gate_turn_text(prompt, "prompt", session, n)
        reply = self._gate_turn_text(reply, "reply", session, n)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO turns (session, n, prompt, reply, created_at) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(session, n) DO UPDATE SET"
                " prompt = CASE WHEN turns.nokeep = 1 THEN ''"
                "                WHEN excluded.prompt = '' THEN turns.prompt"
                "                WHEN turns.prompt = '' THEN excluded.prompt"
                "                WHEN turns.prompt = excluded.prompt"
                "                  OR substr(turns.prompt, -length(excluded.prompt) - 1) = char(10) || excluded.prompt"
                "                  THEN turns.prompt"
                "                ELSE turns.prompt || char(10) || excluded.prompt END,"
                " reply = CASE WHEN turns.nokeep = 1 THEN ''"
                "               WHEN excluded.reply != '' THEN excluded.reply ELSE turns.reply END",
                (session, n, prompt, reply, created_at or iso()),
            )

    # ------------------------------------------------------------------ not keeping a turn (marks.py, layout 14)

    def _blank_session_turns(self, conn: sqlite3.Connection, session_id: str) -> int:
        """Inside a transaction: mark every turn of a session not to keep and empty its text, live and archived.
        Returns how many turns held text."""
        held = 0
        for table in ("turns", "turns_archive"):
            held += conn.execute(f"SELECT count(*) FROM {table} WHERE session = ? AND (prompt != '' OR reply != '')",
                                 (session_id,)).fetchone()[0]
            conn.execute(f"UPDATE {table} SET prompt = '', reply = '', nokeep = 1 WHERE session = ?", (session_id,))
        if held and not self.index_secure:          # an older SQLite: rebuild the index without the removed text
            for index in self._TURN_INDEXES:
                conn.execute(f"INSERT INTO {index}({index}) VALUES ('optimize')")
        return held

    @staticmethod
    def _flush_removed(conn: sqlite3.Connection) -> None:
        """After text was removed: copy the write-ahead log into the store and empty it, so the removed text is
        left in neither file. Best effort: a reader still open elsewhere can hold part of the log until it closes,
        and the next checkpoint then finishes the job."""
        busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if busy and busy[0]:
            log.info("the write-ahead log could not be emptied at once after a removal; the next checkpoint will")

    def mark_session_nokeep(self, session_id: str) -> int:
        """#no-session (marks.py): the session keeps nothing from now on, and the text of every turn it already has,
        live or archived, is removed from the store. Returns how many turns held text. What was written from those
        turns before (checkpoints, records) stays: it is durable memory, which Chronicle never deletes, and the
        store viewer's pages only read."""
        with self.connect() as conn:
            with self.transaction(conn):
                conn.execute("UPDATE sessions SET nokeep_at = coalesce(nokeep_at, ?) WHERE id = ?", (iso(), session_id))
                held = self._blank_session_turns(conn, session_id)
            if held:
                self._flush_removed(conn)
        return held

    def _keep_nothing(self, session_id: str, n: int) -> None:
        """Turn *n* of a session is marked not to keep: a row with its number and time and no text. Text a turn
        already held (an earlier prompt for the same turn) is removed."""
        with self.connect() as conn:
            with self.transaction(conn):
                held = conn.execute("SELECT count(*) FROM turns WHERE session = ? AND n = ? AND (prompt != '' OR reply != '')",
                                    (session_id, n)).fetchone()[0]
                conn.execute("INSERT INTO turns (session, n, prompt, reply, created_at, nokeep) VALUES (?, ?, '', '', ?, 1)"
                             " ON CONFLICT(session, n) DO UPDATE SET prompt = '', reply = '', nokeep = 1",
                             (session_id, n, iso()))
                if held and not self.index_secure:
                    conn.execute("INSERT INTO turns_fts(turns_fts) VALUES ('optimize')")
            if held:
                self._flush_removed(conn)

    def turn_kept(self, session_id: str, n: int) -> bool:
        """Whether turn *n* of a session keeps its text: False once it is marked not to keep."""
        with self.connect() as conn:
            row = conn.execute("SELECT nokeep FROM turns WHERE session = ? AND n = ? UNION ALL"
                               " SELECT nokeep FROM turns_archive WHERE session = ? AND n = ?",
                               (session_id, n, session_id, n)).fetchone()
        return not (row and row[0])

    def nokeep_counts(self) -> dict[str, int]:
        """For the store viewer: the turns marked not to keep, live and archived, and the sessions marked whole."""
        with self.connect() as conn:
            turns = sum(conn.execute(f"SELECT count(*) FROM {table} WHERE nokeep = 1").fetchone()[0]
                        for table in ("turns", "turns_archive"))
            sessions = conn.execute("SELECT count(*) FROM sessions WHERE nokeep_at IS NOT NULL").fetchone()[0]
        return {"turns": int(turns), "sessions": int(sessions)}

    def set_turn_model(self, session_id: str, n: int, model: str, *, answers: bool = True) -> bool:
        """The model a turn's client named with it, on the turn, live or archived. Codex names it with the prompt
        and again with the reply, and the reply's stands: it is the model that answered. *answers* says the model
        came with the reply. One that came with the prompt is kept until the reply's comes, whichever of the two
        messages arrives first: a prompt that arrives after its turn's reply never replaces the model on the turn,
        and gives its own only when the turn has none. Returns False for such a late prompt, so its caller leaves
        the session's model alone too; True otherwise."""
        if model_name(model) != model:
            raise StoreError(f"{model!r} is not a model's name")
        with self.connect() as conn, self.transaction(conn):
            late = False
            if not answers:
                late = conn.execute(
                    "SELECT 1 FROM codex_turns WHERE session = ? AND n = ? AND reply_hash IS NOT NULL"
                    " UNION ALL SELECT 1 FROM turns WHERE session = ? AND n = ? AND reply != ''"
                    " UNION ALL SELECT 1 FROM turns_archive WHERE session = ? AND n = ? AND reply != '' LIMIT 1",
                    (session_id, n) * 3).fetchone() is not None
            keep = " AND model IS NULL" if late else ""
            for table in ("turns", "turns_archive"):
                conn.execute(f"UPDATE {table} SET model = ? WHERE session = ? AND n = ?" + keep,
                             (model, session_id, n))
            return not late

    def record_prompt(self, session_id: str, prompt: str) -> int:
        """Store the prompt of the turn in progress (turn_count + 1). Returns that turn number. A prompt that marks
        its turn or its whole session not to keep (marks.py), or any prompt of a session already marked, stores
        no text: the turn keeps its number and time, and its mark."""
        session = self.get_session(session_id)
        n = int((session or {}).get("turn_count") or 0) + 1
        if marks.session_marked(prompt):
            self.mark_session_nokeep(session_id)
            self._keep_nothing(session_id, n)
        elif marks.turn_marked(prompt) or (session or {}).get("nokeep_at"):
            self._keep_nothing(session_id, n)
        else:
            self.insert_turn(session_id, n, prompt, "")
        return n

    def record_reply(self, session_id: str, reply: str) -> int:
        """Store the reply, close the turn, advance the counter. Returns the closed turn number."""
        return self.close_turn(session_id, reply)[0]

    def close_turn(self, session_id: str, reply: str) -> tuple[int, bool]:
        """record_reply, saying whether a turn closed. The same reply again with no new prompt since (one
        Stop delivered twice) closes nothing: it returns the turn it already closed, and False. The reply to a
        turn marked not to keep, or to any turn of a session marked whole, is not stored (marks.py); and after a
        marked turn, a reply with no new prompt since is taken as that turn's again, never stored as another's."""
        masked, _ = mask_credentials(reply, self.secrets)    # compared as it would be stored
        with self.connect() as conn, self.transaction(conn):
            row = conn.execute("SELECT turn_count, nokeep_at FROM sessions WHERE id = ?", (session_id,)).fetchone()
            closed = int(row["turn_count"] if row else 0)
            n = closed + 1
            pending = conn.execute("SELECT prompt, nokeep FROM turns WHERE session = ? AND n = ?",
                                   (session_id, n)).fetchone()
            if closed:
                last = conn.execute("SELECT reply, nokeep FROM turns WHERE session = ? AND n = ?",
                                    (session_id, closed)).fetchone()
                new_prompt = bool(pending and (pending["prompt"] or pending["nokeep"]))
                if last is not None and not new_prompt and (last["nokeep"] or last["reply"] == masked):
                    return closed, False
            keep = not (row and row["nokeep_at"]) and not (pending and pending["nokeep"])
            conn.execute(
                "INSERT INTO turns (session, n, prompt, reply, created_at, nokeep) VALUES (?, ?, '', ?, ?, ?)"
                " ON CONFLICT(session, n) DO UPDATE SET reply = CASE WHEN turns.nokeep = 1 THEN '' ELSE excluded.reply END,"
                " nokeep = max(turns.nokeep, excluded.nokeep)",
                (session_id, n, self._gate_turn_text(reply, "reply", session_id, n) if keep else "", iso(),
                 0 if keep else 1),
            )
            conn.execute("UPDATE sessions SET turn_count = ?, last_seen = ? WHERE id = ?", (n, iso(), session_id))
        return n, True

    def mark_checkpoint_turn(self, session_id: str, n: int) -> None:
        """The last turn a checkpoint covers. It only moves forward."""
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET last_checkpoint_turn = max(last_checkpoint_turn, ?) WHERE id = ?",
                         (n, session_id))

    def settle_checkpoints(self, session_id: str) -> None:
        """With the background work off, no checkpoint is owed for the turns closed so far: move the
        session's mark to its last closed turn. A worker switched on later starts after it, and never
        goes back over what was mirrored while it was off."""
        with self.connect() as conn:
            conn.execute("UPDATE sessions SET last_checkpoint_turn = max(last_checkpoint_turn, turn_count)"
                         " WHERE id = ?", (session_id,))

    def checkpoint_covered(self, session_id: str) -> int:
        """The last turn of this session a checkpoint covers or a checkpoint job already holds, whatever
        the job's state: a final checkpoint starts after it, so no stretch is queued twice."""
        session = self.get_session(session_id)
        covered = int((session or {}).get("last_checkpoint_turn") or 0)
        prefix = session_id + ":"
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT target FROM jobs WHERE kind = 'checkpoint' AND substr(target, 1, ?) = ?",
                (len(prefix), prefix),
            ).fetchall()
        for row in rows:
            _, _, span = str(row["target"]).rpartition(":")
            _, _, end = span.partition("-")
            if end.isdigit():
                covered = max(covered, int(end))
        return covered

    def turns_for(self, session_id: str, start: int, end: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT t.*, c.turn_id AS native_turn_id, coalesce(c.interrupted, 0) AS interrupted"
                " FROM turns t LEFT JOIN codex_turns c ON c.session = t.session AND c.n = t.n"
                " WHERE t.session = ? AND t.n BETWEEN ? AND ? ORDER BY t.n", (session_id, start, end)
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def _turn_sizes(conn: sqlite3.Connection, session_id: str, start: int, end: int,
                    clip: int) -> list[tuple[int, int]]:
        rows = conn.execute(
            "SELECT n, min(length(prompt), ?) + min(length(reply), ?) AS size FROM ("
            " SELECT n, prompt, reply FROM turns WHERE session = ? AND n BETWEEN ? AND ?"
            " UNION ALL"
            " SELECT n, prompt, reply FROM turns_archive a WHERE a.session = ? AND a.n BETWEEN ? AND ?"
            " AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.session = a.session AND t.n = a.n)"
            ") ORDER BY n",
            (clip, clip, session_id, start, end, session_id, start, end),
        ).fetchall()
        return [(int(r["n"]), int(r["size"])) for r in rows]

    def turn_sizes(self, session_id: str, start: int, end: int, *, clip: int) -> list[tuple[int, int]]:
        """Each turn of the span, live or archived, with the size the checkpoint prompt gives it: its prompt and
        its reply, each counted at most *clip* characters (the stretch rule)."""
        with self.connect() as conn:
            return self._turn_sizes(conn, session_id, start, end, clip)

    def turns_between(self, session_id: str, start: int, end: int) -> list[dict[str, Any]]:
        """Turns start to end of a session, live or archived, in order."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT u.*, c.turn_id AS native_turn_id, coalesce(c.interrupted, 0) AS interrupted FROM ("
                "SELECT session, n, prompt, reply, created_at, model, nokeep, 0 AS archived FROM turns"
                " WHERE session = ? AND n BETWEEN ? AND ?"
                " UNION ALL"
                " SELECT session, n, prompt, reply, created_at, model, nokeep, 1 AS archived FROM turns_archive a"
                " WHERE a.session = ? AND a.n BETWEEN ? AND ?"
                " AND NOT EXISTS (SELECT 1 FROM turns t WHERE t.session = a.session AND t.n = a.n)"
                ") u LEFT JOIN codex_turns c ON c.session = u.session AND c.n = u.n ORDER BY u.n",
                (session_id, start, end, session_id, start, end),
            ).fetchall()
            return [dict(r) for r in rows]

    def archive_turns(self, days: int = 14, now: datetime | None = None) -> int:
        """Move turns older than *days* to turns_archive, in one transaction. Returns how many moved."""
        from datetime import timedelta

        cutoff = iso((now or utcnow()) - timedelta(days=days))
        stamp = iso(now)
        eligible = ("created_at < ? AND NOT EXISTS (SELECT 1 FROM codex_turns c"
                    " WHERE c.session = turns.session AND c.n = turns.n"
                    " AND c.interrupted = 0"
                    " AND (c.prompt_hash IS NULL OR c.reply_hash IS NULL))")
        with self.connect() as conn, self.transaction(conn):
            moved = conn.execute(
                "INSERT INTO turns_archive (session, n, prompt, reply, created_at, archived_at, model, nokeep)"
                " SELECT session, n, prompt, reply, created_at, ?, model, nokeep FROM turns WHERE " + eligible +
                " ON CONFLICT(session, n) DO NOTHING",
                (stamp, cutoff),
            ).rowcount
            conn.execute("DELETE FROM turns WHERE " + eligible, (cutoff,))
            conn.execute(
                "INSERT INTO jobs (kind, target, state, attempts, created_at, done_at)"
                " VALUES ('archive', ?, 'done', 1, ?, ?)",
                (f"before {cutoff[:10]}: {moved} turns", stamp, stamp),
            )
        return int(moved)

    # ------------------------------------------------------------------ jobs

    def add_job_listener(self, listener: Callable[[str], None]) -> None:
        """Called with the job's kind after a job is queued (the worker uses it to wake at once)."""
        self._job_listeners.append(listener)

    def queue_job(self, kind: str, target: str, *, priority: int = 0) -> int | None:
        """Queue a job unless the same kind and target is already waiting. Returns the job id, or None.
        Higher priority runs first; the backfill queues below live work."""
        with self.connect() as conn, self.transaction(conn):
            job_id = self._queue_job(conn, kind, target, priority)
        if job_id is not None:
            self._wake(kind)
        return job_id

    def queue_jobs(self, kind: str, targets: Sequence[str], *, counts: Mapping[str, int] | None = None,
                   receipt: Mapping[str, Any] | None = None) -> list[int | None]:
        """queue_job for several targets in one transaction, with *counts* added to the meta counters in it too: an
        ingest split in two queues both halves, or neither. With *receipt* (write_ingest's, and an outcome), the
        receipt of the stretch that was split goes in with the halves, so that stretch is never read again; when
        its turns hold one already, IngestDone is raised and nothing is queued. Returns each job's id, or None
        where that target was already waiting."""
        with self.connect() as conn, self.transaction(conn):
            if receipt is not None:
                self._open_receipt(conn, receipt, str(receipt.get("outcome") or "split"))
            ids = [self._queue_job(conn, kind, target) for target in targets]
            for key, by in (counts or {}).items():
                self._meta_increment(conn, key, by)
        if any(job_id is not None for job_id in ids):
            self._wake(kind)
        return ids

    def _wake(self, kind: str) -> None:
        """Tell the listeners a job of *kind* was queued, once the transaction that queued it has committed."""
        for listener in self._job_listeners:
            listener(kind)

    @staticmethod
    def _queue_job(conn: sqlite3.Connection, kind: str, target: str, priority: int = 0) -> int | None:
        """queue_job on a connection already inside a transaction (an ingest queues its records' enrichment with
        them); the caller tells the listeners once the transaction has committed."""
        existing = conn.execute(
            "SELECT id FROM jobs WHERE kind = ? AND target = ? AND state IN ('queued', 'running')", (kind, target)
        ).fetchone()
        if existing:
            return None
        cur = conn.execute(
            "INSERT INTO jobs (kind, target, state, attempts, created_at, priority) VALUES (?, ?, 'queued', 0, ?, ?)",
            (kind, target, iso(), priority),
        )
        return int(cur.lastrowid)

    def jobs(self, kind: str | None = None, state: str | None = None) -> list[dict[str, Any]]:
        where, params = ["1 = 1"], []
        if kind:
            where.append("kind = ?"); params.append(kind)
        if state:
            where.append("state = ?"); params.append(state)
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM jobs WHERE " + " AND ".join(where) + " ORDER BY id", params).fetchall()
            return [dict(r) for r in rows]

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None

    def claim_job(self, kinds: Sequence[str], now: str | None = None) -> dict[str, Any] | None:
        """Take the next queued job of these kinds whose run_after has passed: highest priority, then oldest.
        One transaction, so two worker threads never take the same job.

        Checkpoint and ingest jobs of one session run one at a time, in the order of their turns: such a job
        waits while one of the same session whose turns come before its own is queued or running (and, for the
        same turns, one queued before it), so each checkpoint reads the one before it, no two take the same
        turns, and the halves of a split stretch are read before the stretch after them."""
        if not kinds:
            return None
        now = now or iso()
        marks = ",".join("?" for _ in kinds)
        with self.connect() as conn, self.transaction(conn):
            row = conn.execute(
                f"SELECT j.id FROM jobs j WHERE j.state = 'queued' AND j.kind IN ({marks})"
                " AND (j.run_after IS NULL OR j.run_after <= ?)"
                f" AND NOT (j.kind IN ('checkpoint', 'ingest') AND EXISTS ({_EARLIER_IN_SESSION}))"
                " ORDER BY j.priority DESC, j.id LIMIT 1",
                (*kinds, now),
            ).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE jobs SET state = 'running', attempts = attempts + 1, started_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            return dict(conn.execute("SELECT * FROM jobs WHERE id = ?", (row["id"],)).fetchone())

    def finish_job(self, job_id: int) -> int:
        """Mark a job done. A done job addresses every earlier failed job of the same kind and target: each is
        marked cleared by it and stays in the table. Returns how many it cleared."""
        stamp = iso()
        with self.connect() as conn, self.transaction(conn):
            conn.execute("UPDATE jobs SET state = 'done', done_at = ?, run_after = NULL WHERE id = ?", (stamp, job_id))
            cleared = conn.execute(
                "UPDATE jobs SET cleared_at = ?, cleared_by = ? WHERE state = 'failed' AND cleared_at IS NULL"
                " AND id != ? AND kind = (SELECT k.kind FROM jobs k WHERE k.id = ?)"
                " AND target = (SELECT k.target FROM jobs k WHERE k.id = ?)",
                (stamp, f"job {job_id}", job_id, job_id, job_id),
            ).rowcount
        return int(cleared)

    def retry_job(self, job_id: int, error: str, run_after: str) -> None:
        """Back to the queue, not before *run_after*."""
        with self.connect() as conn:
            conn.execute(
                "UPDATE jobs SET state = 'queued', last_error = ?, run_after = ? WHERE id = ?",
                (error[:500], run_after, job_id),
            )

    def fail_job(self, job_id: int, error: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE jobs SET state = 'failed', last_error = ?, done_at = ?, run_after = NULL WHERE id = ?",
                (error[:1000], iso(), job_id),
            )

    def requeue_running(self) -> int:
        """At start: a job left running by a stop or a crash goes back to the queue. Returns how many."""
        with self.connect() as conn:
            return conn.execute("UPDATE jobs SET state = 'queued' WHERE state = 'running'").rowcount

    def add_job_tokens(self, job_id: int, input_tokens: int, output_tokens: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE jobs SET input_tokens = input_tokens + ?, output_tokens = output_tokens + ? WHERE id = ?",
                (int(input_tokens), int(output_tokens), job_id),
            )

    def latest_job(self, kind: str, target: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE kind = ? AND target = ? ORDER BY id DESC LIMIT 1", (kind, target)
            ).fetchone()
            return dict(row) if row else None

    def failed_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, kind, target, attempts, last_error, done_at, cleared_at, cleared_by FROM jobs"
                " WHERE state = 'failed' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def failed_mirror_jobs(self) -> list[dict[str, Any]]:
        """Failed checkpoint and ingest jobs not cleared, oldest first: what the redo looks at."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE state = 'failed' AND cleared_at IS NULL"
                " AND kind IN ('checkpoint', 'ingest') ORDER BY id"
            ).fetchall()
            return [dict(r) for r in rows]

    def failed_open(self) -> dict[str, Any]:
        """The failures still open: failed jobs not cleared, how many by kind, and the newest one."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT kind, COUNT(*) AS n FROM jobs WHERE state = 'failed' AND cleared_at IS NULL"
                " GROUP BY kind ORDER BY n DESC, kind"
            ).fetchall()
            newest = conn.execute(
                "SELECT id, kind, target, attempts, last_error, done_at FROM jobs"
                " WHERE state = 'failed' AND cleared_at IS NULL ORDER BY done_at DESC, id DESC LIMIT 1"
            ).fetchone()
        by_kind = {r["kind"]: int(r["n"]) for r in rows}
        return {"count": sum(by_kind.values()), "by_kind": by_kind, "newest": dict(newest) if newest else None}

    def clear_failed(self, ids: Sequence[int] | None = None, *, reason: str | None = None) -> list[int]:
        """The explicit clear, by hand on the machine that runs the service: the failed jobs named, or every open
        one when *ids* is None, marked cleared by hand with the reason. A job already cleared is left as it is, and
        nothing is deleted. Returns the ids cleared."""
        by = "by hand" + (f": {reason.strip()}" if reason and reason.strip() else "")
        where = "state = 'failed' AND cleared_at IS NULL"
        params: list[Any] = []
        if ids is not None:
            if not ids:
                return []
            where += " AND id IN (%s)" % ",".join("?" for _ in ids)
            params.extend(int(i) for i in ids)
        with self.connect() as conn, self.transaction(conn):
            rows = conn.execute(f"SELECT id FROM jobs WHERE {where} ORDER BY id", params).fetchall()
            conn.execute(f"UPDATE jobs SET cleared_at = ?, cleared_by = ? WHERE {where}", [iso(), by] + params)
        return [int(r["id"]) for r in rows]

    def job_counts(self) -> dict[str, dict[str, int]]:
        """{kind: {state: n}}"""
        out: dict[str, dict[str, int]] = {}
        with self.connect() as conn:
            for row in conn.execute("SELECT kind, state, COUNT(*) AS n FROM jobs GROUP BY kind, state").fetchall():
                out.setdefault(row["kind"], {})[row["state"]] = int(row["n"])
        return out

    # ------------------------------------------------------------------ calls (API usage)

    def record_call(
        self,
        *,
        purpose: str,
        model: str,
        outcome: str,
        job_id: int | None = None,
        effort: str | None = None,
        key_label: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float | None = None,
        detail: str | None = None,
    ) -> None:
        """One row per API call the worker makes, whatever its outcome."""
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO calls (job_id, purpose, model, effort, key_label, input_tokens, output_tokens, cost_usd,"
                " outcome, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, purpose, model, effort, key_label, int(input_tokens), int(output_tokens), cost_usd,
                 outcome, (detail or "")[:500] or None, iso()),
            )

    def usage_by_day(self, days: int = 7, now: datetime | None = None) -> list[dict[str, Any]]:
        """Calls, tokens and dollars per model per UTC day, newest day first."""
        from datetime import timedelta

        since = ((now or utcnow()) - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT substr(created_at, 1, 10) AS day, model, COUNT(*) AS calls,"
                " SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,"
                " ROUND(SUM(COALESCE(cost_usd, 0)), 4) AS cost_usd,"
                " SUM(cost_usd IS NULL) AS calls_without_price,"
                " SUM(outcome = 'refused') AS refused, SUM(outcome = 'error') AS errors"
                " FROM calls WHERE substr(created_at, 1, 10) >= ? GROUP BY day, model ORDER BY day DESC, model",
                (since,),
            ).fetchall()
            return [dict(r) for r in rows]

    def average_call_tokens(self, purpose: str, model: str, limit: int = 200) -> tuple[float, float, int] | None:
        """Mean input and output tokens of the last *limit* answered calls for this purpose and model."""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT AVG(input_tokens) AS i, AVG(output_tokens) AS o, COUNT(*) AS n FROM ("
                " SELECT input_tokens, output_tokens FROM calls WHERE purpose = ? AND model = ? AND outcome = 'ok'"
                " ORDER BY id DESC LIMIT ?)",
                (purpose, model, limit),
            ).fetchone()
        if not row or not row["n"]:
            return None
        return float(row["i"]), float(row["o"]), int(row["n"])

    # ------------------------------------------------------------------ enrichment

    _ENTRY_TABLES = {"record": "records", "journal": "journal"}

    def _entry_table(self, table: str) -> str:
        try:
            return self._ENTRY_TABLES[table]
        except KeyError:
            raise StoreError(f"unknown entry table {table!r}") from None

    def entry_for_enrich(self, table: str, entry_id: str) -> dict[str, Any] | None:
        """The fields enrichment reads and rewrites, for a record or a journal entry."""
        name = self._entry_table(table)
        system = "system" if table == "record" else "NULL AS system"
        with self.connect() as conn:
            row = conn.execute(
                f"SELECT id, kind, text, subject, tags, created_at, enrichment, enriched_at, {system}"
                f" FROM {name} WHERE id = ?",
                (entry_id,),
            ).fetchone()
        entry = row_dict(row)
        if entry is not None:
            entry["table"] = table
            entry["enrichment"] = _json_object(entry.get("enrichment"))
        return entry

    def write_enrichment(
        self,
        table: str,
        entry_id: str,
        *,
        gist: str,
        keywords: str,
        search_queries: str,
        enrichment: Mapping[str, Any],
        tags: Sequence[str],
        subject: str | None,
    ) -> dict[str, Any]:
        """Store an enrichment beside its entry. A redo replaces the one before it. Returns the enrichment as it
        was stored.

        A record's project is checked here, inside the write, whichever way it would change: into a named project,
        or back to no project when an earlier enrichment's project is not given again. When another record there
        has its words already (each text once per project), the record stays in the project it has, the
        enrichment's filled_subject says what the record keeps, and every other field is written all the same."""
        name = self._entry_table(table)
        stamp = iso()
        with self.connect() as conn, self.transaction(conn):
            row = conn.execute(f"SELECT * FROM {name} WHERE id = ?", (entry_id,)).fetchone()
            if row is None:
                raise StoreError(f"{entry_id} is not in the store")
            if name == "records" and (subject or "") != (row["subject"] or "") and conn.execute(
                    "SELECT 1 FROM records WHERE text_norm = ? AND COALESCE(subject, '') = ? AND id != ? LIMIT 1",
                    (row["text_norm"], subject or "", entry_id)).fetchone() is not None:
                subject = row["subject"]                # its words are that project's record already: it stays put
                try:
                    before = json.loads(row["enrichment"] or "{}")
                except ValueError:
                    before = {}
                filled = before.get("filled_subject") if isinstance(before, dict) else None
                enrichment = {**enrichment, "filled_subject": filled if filled and filled == subject else None}
            conn.execute(
                f"UPDATE {name} SET gist = ?, keywords = ?, search_queries = ?, enrichment = ?, enriched_at = ?,"
                " tags = ?, subject = ? WHERE id = ?",
                (gist, keywords, search_queries, json.dumps(enrichment, ensure_ascii=False), stamp,
                 _json_list(list(tags)), subject, entry_id),
            )
        return dict(enrichment)

    def known_subjects(self, limit: int = 40) -> list[str]:
        """Subjects in use on records and journal entries, most used first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT subject, SUM(n) AS n FROM ("
                " SELECT subject, COUNT(*) AS n FROM records WHERE subject IS NOT NULL AND subject != '' GROUP BY subject"
                " UNION ALL"
                " SELECT subject, COUNT(*) AS n FROM journal WHERE subject IS NOT NULL AND subject != '' GROUP BY subject"
                ") GROUP BY subject ORDER BY n DESC, subject LIMIT ?",
                (limit,),
            ).fetchall()
            return [r["subject"] for r in rows]

    @staticmethod
    def _by_session_sql(alias: str) -> str:
        return f"(json_valid({alias}.enrichment) AND json_extract({alias}.enrichment, '$.by') IS '{BY_SESSION}')"

    def _stale_sql(self, alias: str) -> str:
        return (f"({alias}.enriched_at IS NULL OR NOT json_valid({alias}.enrichment)"
                f" OR json_extract({alias}.enrichment, '$.requested_model') IS NOT ?"
                f" OR json_extract({alias}.enrichment, '$.prompt_version') IS NOT ?)")

    def entries_to_enrich(self, model: str, prompt_version: str, *,
                          include_failed: bool = False) -> list[tuple[str, str, bool]]:
        """Every record and journal entry with no enrichment, or one made with another model or prompt
        version, or written by the entry's own session: (table, id, whether its session wrote what it
        has), oldest first. Page snapshots are left out; so are entries whose last enrich job failed,
        unless *include_failed*."""
        out: list[tuple[str, str, str, bool]] = []
        with self.connect() as conn:
            for table, name, extra in (("record", "records", " AND e.system IS NULL"), ("journal", "journal", "")):
                failed = "" if include_failed else (
                    " AND NOT EXISTS (SELECT 1 FROM jobs WHERE jobs.kind = 'enrich'"
                    f" AND jobs.target = '{table}:' || e.id AND jobs.state = 'failed'"
                    " AND jobs.id = (SELECT MAX(j2.id) FROM jobs j2 WHERE j2.kind = 'enrich'"
                    f" AND j2.target = '{table}:' || e.id))")
                rows = conn.execute(
                    f"SELECT e.id, e.created_at, (e.enriched_at IS NOT NULL AND {self._by_session_sql('e')})"
                    f" AS by_session FROM {name} e WHERE {self._stale_sql('e')}{extra}{failed}",
                    (model, prompt_version),
                ).fetchall()
                out.extend((r["created_at"], table, r["id"], bool(r["by_session"])) for r in rows)
        out.sort()
        return [(table, entry_id, by_session) for _created, table, entry_id, by_session in out]

    def enrichment_backlog(self, model: str, prompt_version: str) -> dict[str, dict[str, int]]:
        """Per table: entries, enriched, enriched by the session that wrote them, never enriched, and
        enriched by a model other than this one or with another prompt version."""
        out: dict[str, dict[str, int]] = {}
        with self.connect() as conn:
            for table, name, extra in (("records", "records", " WHERE system IS NULL"), ("journal", "journal", "")):
                session = self._by_session_sql(name)
                row = conn.execute(
                    f"SELECT COUNT(*) AS total, SUM(enriched_at IS NOT NULL) AS enriched,"
                    f" SUM(enriched_at IS NOT NULL AND {session}) AS by_session,"
                    f" SUM(enriched_at IS NULL) AS unenriched,"
                    f" SUM(enriched_at IS NOT NULL AND NOT {session} AND {self._stale_sql(name)})"
                    f" AS other_model_or_prompt"
                    f" FROM {name}{extra}",
                    (model, prompt_version),
                ).fetchone()
                out[table] = {k: int(row[k] or 0)
                              for k in ("total", "enriched", "by_session", "unenriched", "other_model_or_prompt")}
        return out

    def enrich_pool(self) -> list[dict[str, Any]]:
        """Every record (page snapshots aside) and journal entry, for sampling: table, id, kind, subject, tags, text."""
        out: list[dict[str, Any]] = []
        with self.connect() as conn:
            for table, sql in (
                ("record", "SELECT id, kind, subject, tags, text, created_at FROM records WHERE system IS NULL"),
                ("journal", "SELECT id, kind, subject, tags, text, created_at FROM journal"),
            ):
                for row in conn.execute(sql + " ORDER BY created_at").fetchall():
                    entry = row_dict(row)
                    entry["table"] = table
                    out.append(entry)
        return out

    def entries_for_chunking(self) -> list[dict[str, Any]]:
        """Every record (page snapshots included) and every journal entry, in the order written:
        table, id, kind, created_at and the text exactly as stored."""
        out: list[dict[str, Any]] = []
        with self.connect() as conn:
            for table, sql in (
                ("record", "SELECT id, kind, created_at, text FROM records ORDER BY rid"),
                ("journal", "SELECT id, kind, created_at, text FROM journal ORDER BY jid"),
            ):
                for row in conn.execute(sql).fetchall():
                    out.append({"table": table, **dict(row)})
        return out

    # ------------------------------------------------------------------ links (schema 8)

    @staticmethod
    def _entry_exists(conn: sqlite3.Connection, entry_id: str) -> bool:
        return conn.execute("SELECT 1 FROM records WHERE id = ? UNION ALL SELECT 1 FROM journal WHERE id = ?",
                            (entry_id, entry_id)).fetchone() is not None

    @staticmethod
    def _check_hand(value: str, what: str) -> None:
        if value not in LINK_HANDS:
            raise StoreError(f"{what} must be one of {', '.join(LINK_HANDS)}, not {value!r}")

    @staticmethod
    def _check_basis(value: str, what: str) -> str:
        value = str(value or "").strip()
        if len(value) > LINK_BASIS_MAX:
            raise StoreError(f"{what} is longer than {LINK_BASIS_MAX} characters")
        return value

    def add_link(self, *, kind: str, from_id: str, to_id: str, proposed_by: str, source: str, basis: str = "",
                 session: str | None = None, surface: str | None = None,
                 created_at: str | None = None, model: str | None = None,
                 model_from: str | None = None) -> tuple[dict[str, Any], str]:
        """Link two entries, records or journal entries: *from_id* makes the claim and *to_id* is what it is about;
        for related, the order makes no difference. Returns the link and what happened: "added"; "exists", when
        the same link is live already, which is returned as it is; or "undone before", when a rule or the model
        proposes a link that was undone, which they never make again, and the undone link is returned. A writer
        may make an undone link again, as a new row. The caller has passed *basis* through the credential gate.
        Raises StoreError for an unknown kind, hand or source, an entry not in the store, an entry linked to
        itself, or a reason longer than LINK_BASIS_MAX."""
        with self.connect() as conn, self.transaction(conn):
            return self._add_link(conn, kind=kind, from_id=from_id, to_id=to_id, proposed_by=proposed_by,
                                  source=source, basis=basis, session=session, surface=surface,
                                  created_at=created_at, model=model, model_from=model_from)

    @staticmethod
    def _add_link(conn: sqlite3.Connection, *, kind: str, from_id: str, to_id: str, proposed_by: str, source: str,
                  basis: str = "", session: str | None = None, surface: str | None = None,
                  created_at: str | None = None, model: str | None = None,
                  model_from: str | None = None) -> tuple[dict[str, Any], str]:
        """add_link on a connection already inside a transaction (an ingest writes its judge's links with its
        records)."""
        if kind not in LINK_KINDS:
            raise StoreError(f"unknown link kind {kind!r}")
        Store._check_hand(proposed_by, "proposed_by")
        if source not in SOURCES:
            raise StoreError(f"unknown source {source!r}")
        basis = Store._check_basis(basis, "a link's reason")
        model, model_from = Store._provenance(model, model_from)
        if from_id == to_id:
            raise StoreError("an entry cannot be linked to itself")
        pairs = [(from_id, to_id), (to_id, from_id)] if kind == "related" else [(from_id, to_id)]
        same = "kind = ? AND (" + " OR ".join("(from_id = ? AND to_id = ?)" for _ in pairs) + ")"
        params = [kind] + [entry for pair in pairs for entry in pair]
        for entry_id in (from_id, to_id):
            if not Store._entry_exists(conn, entry_id):
                raise StoreError(f"{entry_id} is not in the store")
        live = conn.execute(f"SELECT * FROM links WHERE {same} AND reversed_at IS NULL", params).fetchone()
        if live is not None:
            return row_dict(live), "exists"
        if proposed_by != "writer":
            undone = conn.execute(f"SELECT * FROM links WHERE {same} AND reversed_at IS NOT NULL"
                                  " ORDER BY lid DESC LIMIT 1", params).fetchone()
            if undone is not None:
                return row_dict(undone), "undone before"
        link_id = new_id("l")
        conn.execute(
            "INSERT INTO links (id, kind, from_id, to_id, proposed_by, source, basis, session, surface, created_at,"
            " model, model_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (link_id, kind, from_id, to_id, proposed_by, source, basis, session, surface, created_at or iso(),
             model, model_from),
        )
        return row_dict(conn.execute("SELECT * FROM links WHERE id = ?", (link_id,)).fetchone()), "added"

    def confirm_link(self, link_id: str, *, by: str, basis: str = "", model: str | None = None,
                     prompt_version: str | None = None) -> dict[str, Any]:
        """Confirm a link: who confirmed it (the writer, a rule or the model), the model and the version of the
        prompt when the model's check did, when and why. Raises StoreError when the link is not in the store, was
        undone, or was confirmed already."""
        self._check_hand(by, "by")
        basis = self._check_basis(basis, "the reason a link was confirmed")
        if model is not None and model_name(model) != model:
            raise StoreError(f"{model!r} is not a model's name")
        with self.connect() as conn, self.transaction(conn):
            row = conn.execute("SELECT reversed_at, confirmed_at FROM links WHERE id = ?", (link_id,)).fetchone()
            if row is None:
                raise StoreError(f"{link_id} is not a link in the store")
            if row["reversed_at"] is not None:
                raise StoreError(f"{link_id} was undone, {row['reversed_at']}")
            if row["confirmed_at"] is not None:
                raise StoreError(f"{link_id} was confirmed already, {row['confirmed_at']}")
            conn.execute("UPDATE links SET confirmed_by = ?, confirmed_at = ?, confirmed_model = ?,"
                         " confirmed_basis = ?, checked_prompt = ? WHERE id = ?",
                         (by, iso(), model, basis, prompt_version, link_id))
            return row_dict(conn.execute("SELECT * FROM links WHERE id = ?", (link_id,)).fetchone())

    def links_awaiting_check(self, kinds: Sequence[str]) -> list[dict[str, Any]]:
        """Live links the rule proposed, of these kinds, that nothing has confirmed: what the model's check is for,
        oldest first."""
        marks = ", ".join("?" for _ in kinds)
        with self.connect() as conn:
            rows = conn.execute(f"SELECT * FROM links WHERE proposed_by = 'rule' AND kind IN ({marks})"
                                " AND reversed_at IS NULL AND confirmed_at IS NULL ORDER BY lid",
                                list(kinds)).fetchall()
            return [dict(row) for row in rows]

    def reverse_link(self, link_id: str, *, by: str, session: str | None = None, basis: str = "",
                     model: str | None = None, prompt_version: str | None = None) -> dict[str, Any]:
        """Undo a link: it is marked reversed, with who undid it (the writer, a rule or the model), the session when
        a session did, the model when it is known and the version of its prompt when the model's check undid it,
        when and why, and the row stays. Raises StoreError when the link is not in the store or was undone
        already."""
        self._check_hand(by, "by")
        basis = self._check_basis(basis, "the reason a link was undone")
        if model is not None and model_name(model) != model:
            raise StoreError(f"{model!r} is not a model's name")
        with self.connect() as conn, self.transaction(conn):
            row = conn.execute("SELECT reversed_at FROM links WHERE id = ?", (link_id,)).fetchone()
            if row is None:
                raise StoreError(f"{link_id} is not a link in the store")
            if row["reversed_at"] is not None:
                raise StoreError(f"{link_id} was undone already, {row['reversed_at']}")
            conn.execute("UPDATE links SET reversed_by = ?, reversed_at = ?, reversed_session = ?, reversed_basis = ?,"
                         " reversed_model = ?, checked_prompt = coalesce(?, checked_prompt) WHERE id = ?",
                         (by, iso(), session, basis, model, prompt_version, link_id))
            return row_dict(conn.execute("SELECT * FROM links WHERE id = ?", (link_id,)).fetchone())

    def get_link(self, link_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            return row_dict(conn.execute("SELECT * FROM links WHERE id = ?", (link_id,)).fetchone())

    def links_for(self, entry_id: str) -> list[dict[str, Any]]:
        """Every link from or to an entry: the live ones first, newest first, then the undone ones, the most
        recently undone first. Each carries "direction", "from" when the entry makes the claim and "to" when the
        claim is about it, and "other", the other entry's id."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT *, CASE WHEN from_id = ? THEN 'from' ELSE 'to' END AS direction,"
                " CASE WHEN from_id = ? THEN to_id ELSE from_id END AS other"
                " FROM links WHERE from_id = ? OR to_id = ?"
                " ORDER BY reversed_at IS NOT NULL, COALESCE(reversed_at, created_at) DESC, lid DESC",
                (entry_id, entry_id, entry_id, entry_id),
            ).fetchall()
        return [row_dict(row) for row in rows]

    def has_link(self, kind: str, from_id: str, to_id: str) -> bool:
        """Whether a link of *kind* from one entry to the other was ever made: live, or undone and on record."""
        with self.connect() as conn:
            return conn.execute("SELECT 1 FROM links WHERE kind = ? AND from_id = ? AND to_id = ? LIMIT 1",
                                (kind, from_id, to_id)).fetchone() is not None

    def strength_rows(self) -> list[dict[str, Any]]:
        """What strength reads of every record but the page snapshots (engine/ranker.py), for the viewer's count of
        the records dormancy would leave out."""
        with self.connect() as conn:
            rows = conn.execute("SELECT id, kind, source, tags, pinned, created_at, sighting_count, last_sighted,"
                                " use_count, last_used FROM records WHERE system IS NULL").fetchall()
        return [row_dict(row) for row in rows]

    def live_links_among(self, ids: Sequence[str], kinds: Sequence[str]) -> list[dict[str, Any]]:
        """The live links of *kinds* with both ends among *ids*, newest first: what the ranker's link order reads."""
        ids = list(dict.fromkeys(ids))
        if len(ids) < 2 or not kinds:
            return []
        marks, kind_marks = ",".join("?" for _ in ids), ",".join("?" for _ in kinds)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT kind, from_id, to_id, created_at FROM links WHERE reversed_at IS NULL AND kind IN ({kind_marks})"
                f" AND from_id IN ({marks}) AND to_id IN ({marks}) ORDER BY created_at DESC, lid DESC",
                [*kinds, *ids, *ids],
            ).fetchall()
        return [dict(row) for row in rows]

    def link_candidates(self, record: Mapping[str, Any], word_set: Iterable[str], *,
                        limit: int = 200) -> list[dict[str, Any]]:
        """The records of *record*'s project written before it that share a word with *word_set*, best lexical
        overlap first: what the link rule holds a record to (linkrules.py). A record with no project is held to
        the others with none. Page snapshots are left out."""
        match = fts_or_query(sorted(word_set), column="text")
        if not match:
            return []
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT r.id, r.rid, r.text, r.created_at FROM records_fts f JOIN records r ON r.rid = f.rowid"
                " WHERE records_fts MATCH ? AND r.system IS NULL AND COALESCE(r.subject, '') = ?"
                " AND (r.created_at < ? OR (r.created_at = ? AND r.rid < ?))"
                " ORDER BY bm25(records_fts) LIMIT ?",
                (match, str(record.get("subject") or ""), record["created_at"], record["created_at"], record["rid"],
                 limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def record_ids_in_order(self) -> list[str]:
        """Every record but the page snapshots, oldest first: the order the link rule's backfill takes them in."""
        with self.connect() as conn:
            return [row[0] for row in conn.execute(
                "SELECT id FROM records WHERE system IS NULL ORDER BY created_at, rid").fetchall()]

    def model_counts(self) -> list[dict[str, Any]]:
        """Records (page snapshots aside) and journal entries by the model that wrote them and how that is known,
        the most first; those with no model recorded are one row, model None."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT model, model_from, SUM(r) AS records, SUM(j) AS journal FROM ("
                " SELECT model, model_from, 1 AS r, 0 AS j FROM records WHERE system IS NULL"
                " UNION ALL SELECT model, model_from, 0, 1 FROM journal)"
                " GROUP BY model, model_from ORDER BY records + journal DESC, model, model_from").fetchall()
            return [dict(row) for row in rows]

    def link_counts(self) -> dict[str, Any]:
        """How many links the store holds: the live ones by kind, every kind named, and how many were undone."""
        with self.connect() as conn:
            live = {row["kind"]: int(row["n"]) for row in conn.execute(
                "SELECT kind, COUNT(*) AS n FROM links WHERE reversed_at IS NULL GROUP BY kind")}
            undone = int(conn.execute("SELECT COUNT(*) FROM links WHERE reversed_at IS NOT NULL").fetchone()[0])
        return {"live": {kind: live.get(kind, 0) for kind in LINK_KINDS}, "undone": undone}

    # ------------------------------------------------------------------ stats

    def stats(self) -> dict[str, Any]:
        with self.connect() as conn:
            counts = {}
            for table in ("records", "journal", "sessions", "pages", "turns", "turns_archive", "jobs", "sightings",
                          "links"):
                counts[table] = int(conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
            superseded = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM records r WHERE EXISTS (SELECT 1 FROM records s WHERE s.supersedes = r.id)"
                ).fetchone()["n"]
            )
            pinned = int(conn.execute("SELECT COUNT(*) AS n FROM records WHERE pinned = 1").fetchone()["n"])
            verified_without_refs = int(
                conn.execute(
                    "SELECT COUNT(*) AS n FROM records WHERE source = 'verified' AND (refs = '[]' OR refs = '')"
                ).fetchone()["n"]
            )
            version = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()["value"]
            jobs_by_state = {
                r["state"]: int(r["n"])
                for r in conn.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state").fetchall()
            }
            by_category = {
                r["name"]: int(r["n"])
                for r in conn.execute(
                    "SELECT name, SUM(n) AS n FROM ("
                    " SELECT json_each.value AS name, COUNT(*) AS n FROM records, json_each(records.categories)"
                    " GROUP BY name UNION ALL"
                    " SELECT json_each.value AS name, COUNT(*) AS n FROM journal, json_each(journal.categories)"
                    " GROUP BY name) GROUP BY name ORDER BY n DESC, name"
                ).fetchall()
            }
        size = self.db_path.stat().st_size if self.db_path.exists() else 0
        return {
            "schema_version": int(version),
            "counts": counts,
            "jobs": jobs_by_state,
            "pinned": pinned,
            "superseded": superseded,
            "verified_without_refs": verified_without_refs,
            "categories": {"version": categories.VERSION, "entries": by_category},
            "db_bytes": size,
        }

    # ------------------------------------------------------------------ the store viewer (viewer.py): reads only

    def overview(self, *, weeks: int = 26, now: datetime | None = None) -> dict[str, Any]:
        """What the store holds, for the viewer's first page: records and journal entries by project, kind and
        source, written against auto (an auto record is one the background work wrote from a conversation, tagged
        auto), and how many arrived each week, Monday to Sunday in UTC, for the last *weeks* weeks up to *now*'s.
        A project is an entry's subject; '' is the entries that have none. A page snapshot (a record kept from the
        retired working page) is counted on its own and nowhere else."""
        auto = "EXISTS (SELECT 1 FROM json_each({0}.tags) WHERE lower(json_each.value) = 'auto')"
        week = "date(substr(created_at, 1, 10), '-6 days', 'weekday 1')"
        with self.connect() as conn:
            def count(sql: str, *params: Any) -> int:
                return int(conn.execute(sql, params).fetchone()[0])

            def grouped(sql: str) -> dict[str, int]:
                return {str(row[0] if row[0] is not None else ""): int(row[1]) for row in conn.execute(sql)}

            records = {
                "all": count("SELECT COUNT(*) FROM records WHERE system IS NULL"),
                "auto": count("SELECT COUNT(*) FROM records r WHERE system IS NULL AND " + auto.format("r")),
                "pinned": count("SELECT COUNT(*) FROM records WHERE system IS NULL AND pinned = 1"),
                "superseded": count("SELECT COUNT(*) FROM records r WHERE system IS NULL"
                                    " AND EXISTS (SELECT 1 FROM records s WHERE s.supersedes = r.id)"),
                "repeated": count("SELECT COUNT(*) FROM records WHERE system IS NULL AND sighting_count > 1"),
                "kinds": grouped("SELECT kind, COUNT(*) FROM records WHERE system IS NULL GROUP BY kind"),
                "sources": grouped("SELECT source, COUNT(*) FROM records WHERE system IS NULL GROUP BY source"),
                "projects": grouped("SELECT COALESCE(subject, ''), COUNT(*) FROM records WHERE system IS NULL"
                                    " GROUP BY COALESCE(subject, '')"),
                "weeks": grouped(f"SELECT {week}, COUNT(*) FROM records WHERE system IS NULL GROUP BY 1"),
            }
            journal = {
                "all": count("SELECT COUNT(*) FROM journal"),
                "auto": count("SELECT COUNT(*) FROM journal j WHERE " + auto.format("j")),
                "kinds": grouped("SELECT kind, COUNT(*) FROM journal GROUP BY kind"),
                "projects": grouped("SELECT COALESCE(subject, ''), COUNT(*) FROM journal GROUP BY COALESCE(subject, '')"),
                "weeks": grouped(f"SELECT {week}, COUNT(*) FROM journal GROUP BY 1"),
            }
            other = {
                "pages": count("SELECT COUNT(*) FROM records WHERE system IS NOT NULL"),
                "sessions": count("SELECT COUNT(*) FROM sessions"),
                "sightings": count("SELECT COUNT(*) FROM sightings"),
                "turns": count("SELECT COUNT(*) FROM turns"),
                "turns_archived": count("SELECT COUNT(*) FROM turns_archive"),
                "codex_turns": count("SELECT COUNT(*) FROM codex_turns"),
                "first": conn.execute("SELECT MIN(created_at) FROM (SELECT created_at FROM records WHERE system IS NULL"
                                      " UNION ALL SELECT created_at FROM journal)").fetchone()[0],
            }
        projects = sorted(set(records["projects"]) | set(journal["projects"]),
                          key=lambda name: (-(records["projects"].get(name, 0) + journal["projects"].get(name, 0)),
                                            name == "", name))
        return {
            "records": records,
            "journal": journal,
            **other,
            "projects": [(name, records["projects"].get(name, 0), journal["projects"].get(name, 0))
                         for name in projects],
            "weeks": _week_rows(records["weeks"], journal["weeks"], weeks, now or utcnow()),
            "links": self.link_counts(),
            "models": self.model_counts(),
            "passages": self.passage_counts(),
        }

    def project_entries(self, project: str, *, before: str | None = None, limit: int = 50
                        ) -> tuple[list[dict[str, Any]], bool]:
        """One project's records and journal entries together, newest first: the page after the entry *before*
        names when it names one, and whether older entries follow. *project* '' is the entries with no subject.
        Raises KeyError when *before* names no entry in the store."""
        older = ""
        params: list[Any] = [project, project]
        with self.connect() as conn:
            if before:
                row = conn.execute("SELECT created_at FROM records WHERE id = ? UNION ALL"
                                   " SELECT created_at FROM journal WHERE id = ?", (before, before)).fetchone()
                if row is None:
                    raise KeyError(before)
                older = " WHERE created_at < ? OR (created_at = ? AND id < ?)"
                params += [row[0], row[0], before]
            rows = conn.execute(
                "SELECT * FROM ("
                " SELECT 'record' AS tbl, id, kind, text, source, tags, pinned, created_at, session, surface"
                " FROM records WHERE system IS NULL AND COALESCE(subject, '') = ?"
                " UNION ALL"
                " SELECT 'journal', id, kind, text, NULL, tags, 0, created_at, session, surface"
                " FROM journal WHERE COALESCE(subject, '') = ?"
                ")" + older + " ORDER BY created_at DESC, id DESC LIMIT ?",
                params + [limit + 1],
            ).fetchall()
        entries = [row_dict(row) for row in rows]
        return entries[:limit], len(entries) > limit

    def revision_chain(self, record_id: str, *, longest: int = 50) -> list[dict[str, Any]]:
        """Every version of a record, in the order each replaced the one before: the records it supersedes, then
        itself, then the records that superseded it, the current one last. At most *longest* each way, so a loop
        ends."""
        here = self.get_record(record_id)
        if here is None:
            return []
        older: list[dict[str, Any]] = []
        seen = {here["id"]}
        step = here
        while step.get("supersedes") and len(older) < longest:
            step = self.get_record(step["supersedes"])
            if step is None or step["id"] in seen:
                break
            seen.add(step["id"])
            older.append(step)
        newer: list[dict[str, Any]] = []
        step = here
        while step.get("superseded_by") and len(newer) < longest:
            step = self.get_record(step["superseded_by"])
            if step is None or step["id"] in seen:
                break
            seen.add(step["id"])
            newer.append(step)
        return list(reversed(older)) + [here] + newer
