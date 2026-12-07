"""The ranker: BM25F over FTS5's candidates, one scale for records and journal entries.

Every number in it is a published default, cited where it is set, or a field weight named below.

Candidates. FTS5 finds them, with every filter applied in SQL first (engine/fts.py builds the same
clauses for both engines): the records and journal entries holding any word of the query, up to 200
per table, in the order of SQLite's bm25() with the tags and subject weighted 0, so a file name the
import stamped on every line of a file cannot crowd the rest out of the 200. Turns join only with
include_turns.

The score. BM25F (S. Robertson, H. Zaragoza and M. Taylor, "Simple BM25 extension to multiple weighted
fields", CIKM 2004), in the form with a length normalization per field that S. Robertson and
H. Zaragoza give in "The Probabilistic Relevance Framework: BM25 and Beyond" (2009), scores an entry
with several fields as one document:

    tf(t, d)  = sum over fields f of  w_f * count(t, d, f) / ((1 - b) + b * length(d, f) / avglength(f))
    score(d)  = sum over query words t of  idf(t) * tf(t, d) * (k1 + 1) / (tf(t, d) + k1)
    idf(t)    = log((N - n(t) + 0.5) / (n(t) + 0.5)), never below 1e-6

k1 = 1.2 and b = 0.75 are the published defaults and the ones SQLite's bm25() uses; the idf, its floor
and the (k1 + 1), which scales every score alike, are SQLite's too (fts5_aux.c). The field weights are
the ones engine/fts.py gives bm25(): text 1, gist 2, keywords 2, search_queries 3, tags 1, subject 1.
The 2, 2 and 3 on the enrichment fields are the weights Parsica Spirit's engine gives the same fields
(PROVENANCE.md). N, n(t) and the average lengths count records and journal entries together, which is
what puts the two on one scale. Tags and subject count only where they describe the entry itself: an
imported record scores the tags enrichment added to it and no other, and its subject only when
enrichment filled it, never the file name the import stamped on every line; a page snapshot scores no
tags; and the tags that mark how an entry came to be (auto, import, page, areas, topics, people) never
count. The rest stay filters, and an entry found only through them ranks last (rule 1 below). The
journal's index has no subject column, so a journal entry's subject adds to its score once another
word has found it, but cannot find it alone.

Word counts. How many entries hold each word, and the total length of each field, over the whole store,
are held in memory: built when the service starts, marked stale by any write, brought up to date by
the next search, which re-reads only the entries added or re-enriched since.

The category boost. An entry that scored and shares a category tag with the query (categories.py tags
both with the same rules) scores 1.3 times as much, the factor Parsica Spirit's engine uses for the
same tags. It is off by default: the category lists are broad, so in a store of mostly technical notes
most entries share a category with most queries, and the boost stops telling them apart. The switch
stays for a store, or a later version of the lists, where it earns its place.

After the score, four rules, none with a number to tune:
1. An entry that scored nothing, found only through words that do not score (a file alias the import
   stamped, a marker tag), ranks after every entry that scored: a query that names a file alias is
   asking for exactly those records, and last keeps them reachable without putting them above a real
   match. The rules below apply within each of the two groups, so neither a name nor a chain lifts
   such an entry above a real match.
2. Exact names. A query word joined by an underscore, a slash or a dot (memory_search, docs/GUIDE.md),
   or written in camelCase, is a name; an entry whose own text holds the whole name, in any case, ranks
   ahead of one that does not, and two names ahead of one.
3. Ties go to the entry written on purpose before the one the server ingested (tagged auto), then newer.
4. A superseded record ranks right below the record that replaced it, and a chain of versions ranks
   where its best match did, newest first: a search that finds the old wording is asking about that fact.
5. Link order. An entry another entry updates (a live link, store.py) ranks right below
   it, as a superseded record does, and of a challenged pair the one that ranked lower sits right below
   the other, so the two are read together. A writer's supersedes comes first, then an update, then a
   challenge.

Turns. A turn is scored as one text, its prompt and its reply, against the same counts, so a turn hit
and a record hit compare. Each turn hit carries where its first matched word sits, so it can show the
passage that matched.

Explain. With explain, each hit carries what scored it: every query word that scored, its part of the
score and the fields it was found in, the category boost when it applied, and each rule that moved it.
The parts are the score's own arithmetic, so they add up to it.

Recency. An entry keeps 75 to 100 percent of its score by its age: the score is
multiplied by 0.75 + 0.25 * 0.5 ** (age / half-life). The half-life is 30 days for a journal entry and for a
record the server ingested (tagged auto), 90 for an inferred record and 365 for a stated or verified one; a pinned
record, a preference a session recorded and a turn keep their whole score (a preference the background work wrote
fades as its other records do). The age is counted from the entry's writing to the
engine's fixed now when it is given one, so that a measurement repeats, and to the clock's otherwise.

Dormancy. A record's strength starts at 1.0 when it is stated or verified, 0.6 inferred and 0.4
auto; each sighting after the first adds 0.1 and each use 0.2 (store.py), to 1.5 at most; and it halves over the
record's half-life, as recency's, since it was last written, seen or used. A record whose strength
fell below 0.1 is dormant: left out of a search unless the filters ask for dormant records too, and still stored,
and shown in the store viewer. A sighting or a use wakes it, since strength counts from the latest of them. A journal
entry, a pinned record and a preference a session recorded are never dormant. Strength decides dormancy and nothing else: it never
scales a score.

Passages. An entry over 1,500 characters is kept cut into passages of about 1,000 (passages.py,
store.py). Such an entry scores by its best passage: each passage is scored as the entry would be
with that passage in place of its whole text, its gist, keywords, search queries, tags and subject as they are, and
against the same counts and average lengths as every other entry; the entry takes the best passage's score, the
earlier of two that score the same. The hit carries that passage's span of the text and which passage it is. The
exact names rule still reads the whole text. A turn is not cut.

Switches. tags, subject, enrichment, exact_names, supersede_order, recency, link_order, dormancy and passages are
on in the service, and category_boost is off. Each can be flipped to measure what it earns: recency, link order,
dormancy and passages were measured off and on together before they were turned on.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Iterable, Mapping

from .. import categories as category_rules
from .. import passages as passage_rules
from ..store import Store, fts_or_query, parse_iso, row_dict, utcnow
from . import Filters, Hit, words
from .fts import TURN_TABLES, FtsEngine, journal_where, record_where, turn_where, wanted

log = logging.getLogger("parsica_chronicle.ranker")

K1 = 1.2
B = 0.75
IDF_FLOOR = 1e-6
CANDIDATES = 200            # per table
CATEGORY_BOOST = 1.3        # the factor Parsica Spirit's engine uses; see the module docstring
# Recency: the share of its score an entry keeps however old it is, and the half-life of the rest,
# in days, by what the entry is. Pinned records and preferences keep their whole score.
RECENCY_FLOOR = 0.75
HALF_LIFE_DAYS = {"journal": 30, "auto": 30, "inferred": 90, "stated": 365, "verified": 365}
# Strength (for dormancy only): where a record starts, what a sighting and a use add, the most it
# holds, and the strength below which a record is dormant.
STRENGTH_START = {"auto": 0.4, "inferred": 0.6, "stated": 1.0, "verified": 1.0}
STRENGTH_SIGHTING = 0.1
STRENGTH_USE = 0.2
STRENGTH_MOST = 1.5
DORMANT_BELOW = 0.1

FIELDS = ("text", "gist", "keywords", "search_queries", "tags", "subject")
WEIGHTS = (1.0, 2.0, 2.0, 3.0, 1.0, 1.0)
TEXT, GIST, KEYWORDS, SEARCH_QUERIES, TAGS, SUBJECT = range(len(FIELDS))
ENRICHMENT = (GIST, KEYWORDS, SEARCH_QUERIES)

# Tags that say how an entry came to be, never what it is about.
MARKER_TAGS = frozenset({"auto", "import", "page", "areas", "topics", "people"})

_ENTRY_SQL = {
    "record": "SELECT r.*, "
              "(SELECT s.id FROM records s WHERE s.supersedes = r.id ORDER BY s.created_at DESC LIMIT 1)"
              " AS superseded_by, bm25(records_fts, {weights}) AS rank "
              "FROM records_fts JOIN records r ON r.rid = records_fts.rowid "
              "WHERE {where} ORDER BY rank LIMIT ?",
    "journal": "SELECT j.*, bm25(journal_fts, {weights}) AS rank "
               "FROM journal_fts JOIN journal j ON j.jid = journal_fts.rowid "
               "WHERE {where} ORDER BY rank LIMIT ?",
}
_ENTRY_COLUMNS = {"record": FIELDS, "journal": FIELDS[:SUBJECT]}    # journal_fts has no subject column
_ENTRY_TABLES = (("record", "records", "rid"), ("journal", "journal", "jid"))
_COUNT_SQL = {
    "record": "SELECT rid AS key, text, gist, keywords, search_queries, tags, subject, surface, system, enrichment,"
              " enriched_at FROM records",
    "journal": "SELECT jid AS key, text, gist, keywords, search_queries, tags, subject, surface, NULL AS system,"
               " enrichment, enriched_at FROM journal",
}
# Changes on any insert and any enrichment, whatever order the writes commit in.
_FINGERPRINT_SQL = (
    "SELECT (SELECT count(*) FROM records), (SELECT max(rid) FROM records),"
    " (SELECT total(julianday(enriched_at)) FROM records),"
    " (SELECT count(*) FROM journal), (SELECT max(jid) FROM journal),"
    " (SELECT total(julianday(enriched_at)) FROM journal)"
)
_MISSING = object()
_NONE: Mapping[str, int] = MappingProxyType({})     # one shared empty field, so empty fields cost nothing


# ---------------------------------------------------------------------- what an entry scores

def _enrichment(row: Mapping[str, Any]) -> dict[str, Any]:
    value = row.get("enrichment")
    if isinstance(value, Mapping):
        return dict(value)
    try:
        parsed = json.loads(value) if value else {}
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _tag_list(row: Mapping[str, Any]) -> list[str]:
    tags = row.get("tags") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except ValueError:
            return []
    return [str(t) for t in tags] if isinstance(tags, list) else []


def scored_tags(table: str, row: Mapping[str, Any]) -> list[str]:
    """The tags that describe this entry itself."""
    tags = _tag_list(row)
    if table == "record":
        if row.get("system"):                                   # a page snapshot
            return []
        if row.get("surface") == "import":
            added = {str(t).lower() for t in _enrichment(row).get("added_tags") or []}
            tags = [t for t in tags if t.lower() in added]
    return [t for t in tags if t.lower() not in MARKER_TAGS]


def scored_subject(table: str, row: Mapping[str, Any]) -> str:
    """The subject when it was given to this entry, not stamped on every line of an imported file."""
    subject = str(row.get("subject") or "")
    if table == "record" and row.get("surface") == "import":
        return subject if subject and subject == _enrichment(row).get("filled_subject") else ""
    return subject


def is_auto(row: Mapping[str, Any]) -> bool:
    return "auto" in {t.lower() for t in _tag_list(row)}


def shared_categories(query_categories: frozenset[str], row: Mapping[str, Any]) -> list[str]:
    """The category tags an entry shares with the query, by name."""
    if not query_categories:
        return []
    return sorted(query_categories & {str(c) for c in row.get("categories") or []})


def half_life(table: str, row: Mapping[str, Any]) -> tuple[int | None, str]:
    """The half-life in days of what an entry's age takes from its score, and what decided it; None for an entry
    that keeps its whole score: a pinned record, a preference a session recorded, a turn. A preference the
    background work wrote (tagged auto) fades like its other records."""
    if table == "turn":
        return None, "a conversation copy"
    if table == "journal":
        return HALF_LIFE_DAYS["journal"], "a journal entry"
    if row.get("pinned"):
        return None, "pinned"
    if row.get("kind") == "preference" and not is_auto(row):
        return None, "a preference"
    if is_auto(row):
        return HALF_LIFE_DAYS["auto"], "auto"
    source = str(row.get("source") or "stated")
    return HALF_LIFE_DAYS.get(source, HALF_LIFE_DAYS["stated"]), source


def recency(table: str, row: Mapping[str, Any], now: datetime) -> tuple[float, float, int | None, str]:
    """What an entry's age leaves of its score: (factor, age in days, half-life, why). The factor runs from 1.0 for
    an entry written at *now* down toward RECENCY_FLOOR, halving the distance every half-life. An entry written after
    *now* counts as new."""
    days, why = half_life(table, row)
    written = parse_iso(row.get("created_at"))
    age = max(0.0, (now - written).total_seconds() / 86400) if written else 0.0
    if days is None:
        return 1.0, age, None, why
    return RECENCY_FLOOR + (1 - RECENCY_FLOOR) * 0.5 ** (age / days), age, days, why


def strength(row: Mapping[str, Any], now: datetime) -> tuple[float | None, str]:
    """A record's strength and how it was reached, for dormancy only: None for an entry that is never dormant (a
    pinned record, a preference a session recorded). It starts at 1.0 stated or verified, 0.6 inferred, 0.4 auto; each sighting after
    the first adds 0.1 and each use 0.2, to 1.5 at most; and it halves over the record's half-life (as recency's)
    since it was last written, seen or used. Below DORMANT_BELOW the record is dormant."""
    days, decided = half_life("record", row)
    if days is None:
        return None, decided
    start = STRENGTH_START["auto"] if decided == "auto" else STRENGTH_START.get(decided, STRENGTH_START["stated"])
    sightings = max(0, int(row.get("sighting_count") or 1) - 1)
    uses = int(row.get("use_count") or 0)
    full = min(STRENGTH_MOST, start + STRENGTH_SIGHTING * sightings + STRENGTH_USE * uses)
    stamps = [parse_iso(row.get(key)) for key in ("created_at", "last_sighted", "last_used")]
    latest = max((stamp for stamp in stamps if stamp), default=None)
    idle = max(0.0, (now - latest).total_seconds() / 86400) if latest else 0.0
    value = full * 0.5 ** (idle / days)
    return value, (f"strength {value:.3f}: {full:.1f} ({decided}, {sightings} more sighting"
                   f"{'' if sightings == 1 else 's'}, {uses} use{'' if uses == 1 else 's'}), halved over {days} days "
                   f"for {idle:.0f} days since last seen or used")


def is_dormant(table: str, row: Mapping[str, Any], now: datetime) -> bool:
    """Whether an entry is dormant: a record whose strength fell below DORMANT_BELOW. A journal entry, a turn, a pinned
    record and a preference a session recorded never are."""
    if table != "record":
        return False
    value, _why = strength(row, now)
    return value is not None and value < DORMANT_BELOW


def _is_long(row: Mapping[str, Any]) -> bool:
    """An entry the passage rules cut: one whose text runs over 1,500 characters."""
    return len(str(row.get("text") or "")) > passage_rules.OVER


def _hit_text(hit: Hit) -> str:
    if hit.table == "turn":
        return f"{hit.row.get('prompt') or ''}\n{hit.row.get('reply') or ''}"
    return str(hit.row.get("text") or "")


def _turn_counts(row: Mapping[str, Any], wanted_terms: set[str]) -> tuple[Counter[str], int, dict[str, int | None]]:
    """A turn as one text, its prompt and its reply: how often each wanted term occurs, how many terms it
    holds, and where the first match sits in each part."""
    counts: Counter[str] = Counter()
    length = 0
    first: dict[str, int | None] = {"prompt": None, "reply": None}
    for part in ("prompt", "reply"):
        for token, start, _end in words.tokens(str(row.get(part) or "")):
            length += 1
            term = words.stem(token)
            if term in wanted_terms:
                counts[term] += 1
                if first[part] is None:
                    first[part] = start
    return counts, length, first


# ---------------------------------------------------------------------- exact names

_RUN = re.compile(r"[A-Za-z0-9_./]+")
_CAMEL = re.compile(r"[a-z][A-Z]")


def names(query: str) -> list[str]:
    """The names in a query: words joined by an underscore, a slash or a dot, or written in camelCase.
    A dot counts only between parts one of which is longer than a letter, so "e.g." is not a name."""
    found: list[str] = []
    for match in _RUN.finditer(query):
        run = match.group().strip("./")
        parts = [p for p in re.split(r"[_./]+", run) if p]
        if not parts:
            continue
        dotted = "." in run and len(parts) > 1 and max(len(p) for p in parts) > 1
        if ("_" in run or "/" in run or dotted or _CAMEL.search(run)) and run.lower() not in {f.lower() for f in found}:
            found.append(run)
    return found


def _name_patterns(query: str) -> list[re.Pattern[str]]:
    return [re.compile(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", re.IGNORECASE)
            for name in names(query)]


# ---------------------------------------------------------------------- word counts

@dataclass(frozen=True)
class _Doc:
    version: Any                                   # enriched_at: a re-enrichment changes it
    counts: tuple[Mapping[str, int], ...]          # per field: term -> how often
    lengths: tuple[int, ...]                       # per field: how many terms
    terms: frozenset[str]                          # every term in a scored field


class _Counts:
    """How many entries hold each term, and the total length of each field, over every record and journal entry."""

    def __init__(self) -> None:
        self.docs: dict[tuple[str, int], _Doc] = {}
        self.holding: Counter[str] = Counter()
        self.total = [0] * len(FIELDS)
        self.fingerprint: tuple[Any, ...] | None = None

    @property
    def n(self) -> int:
        return len(self.docs)

    def put(self, key: tuple[str, int], doc: _Doc) -> None:
        if key in self.docs:
            self.drop(key)
        self.docs[key] = doc
        self.holding.update(doc.terms)
        for f, length in enumerate(doc.lengths):
            self.total[f] += length

    def drop(self, key: tuple[str, int]) -> None:
        doc = self.docs.pop(key)
        self.holding.subtract(doc.terms)
        for term in doc.terms:
            if self.holding[term] <= 0:
                del self.holding[term]
        for f, length in enumerate(doc.lengths):
            self.total[f] -= length

    def idf(self, term: str) -> float:
        n = self.holding.get(term, 0)
        return max(math.log((self.n - n + 0.5) / (n + 0.5)), IDF_FLOOR)

    def average(self, f: int) -> float:
        return self.total[f] / self.n if self.n else 0.0


# ---------------------------------------------------------------------- the engine

class RankerEngine:
    def __init__(self, store: Store, *, tags: bool = True, subject: bool = True, enrichment: bool = True,
                 exact_names: bool = True, supersede_order: bool = True, category_boost: bool = False,
                 recency: bool = True, now: datetime | None = None, link_order: bool = True,
                 dormancy: bool = True, passages: bool = True):
        self.store = store
        self.passages = passages
        # Each long entry's passages as the ranker counts them, by the entry's id and the version of the rules that
        # cut it: (n, span, how often each term occurs, how many terms). An entry's text never changes.
        self._passage_terms: dict[tuple[str, str], list[tuple[int, tuple[int, int], Mapping[str, int], int]]] = {}
        self.dormancy = dormancy
        self.recency = recency
        self.link_order = link_order
        self.now = now          # a fixed time to count ages from, so a measurement repeats; else the clock's
        self.fts = FtsEngine(store)
        self.tags = tags
        self.subject = subject
        self.enrichment = enrichment
        self.exact_names = exact_names
        self.supersede_order = supersede_order
        self.category_boost = category_boost
        self.fields = tuple(f for f in range(len(FIELDS))
                            if not ((f in ENRICHMENT and not enrichment) or (f == TAGS and not tags)
                                    or (f == SUBJECT and not subject)))
        self._counts = _Counts()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ word counts

    def warm(self) -> dict[str, Any]:
        """Build the word counts now rather than on the first search; returns what they hold."""
        started = time.monotonic()
        with self._lock, self.store.connect() as conn:
            self._refresh(conn)
            out = {"entries": self._counts.n, "terms": len(self._counts.holding),
                   "seconds": round(time.monotonic() - started, 3)}
        log.info("ranker word counts: %d entries, %d distinct terms, %.3fs", out["entries"], out["terms"], out["seconds"])
        return out

    def _doc(self, table: str, row: Mapping[str, Any]) -> _Doc:
        texts = [""] * len(FIELDS)
        texts[TEXT] = str(row.get("text") or "")
        if self.enrichment:
            for f in ENRICHMENT:
                texts[f] = str(row.get(FIELDS[f]) or "")
        if self.tags:
            texts[TAGS] = " ".join(scored_tags(table, row))
        if self.subject:
            texts[SUBJECT] = scored_subject(table, row)
        counts = tuple(dict(Counter(words.terms(text))) if text else _NONE for text in texts)
        return _Doc(row.get("enriched_at"), counts, tuple(sum(c.values()) for c in counts),
                    frozenset(term for c in counts for term in c))

    def _refresh(self, conn) -> None:
        """Bring the counts up to date with the store: re-read only the entries added or re-enriched."""
        fingerprint = tuple(conn.execute(_FINGERPRINT_SQL).fetchone())
        if fingerprint == self._counts.fingerprint:
            return
        for table, sql_table, key in _ENTRY_TABLES:
            current = {k: v for k, v in conn.execute(f"SELECT {key}, enriched_at FROM {sql_table}")}
            known = {k[1]: doc.version for k, doc in self._counts.docs.items() if k[0] == table}
            for gone in [k for k in known if k not in current]:
                self._counts.drop((table, gone))
            changed = [k for k, version in current.items() if known.get(k, _MISSING) != version]
            for i in range(0, len(changed), 500):
                chunk = changed[i:i + 500]
                sql = _COUNT_SQL[table] + f" WHERE {key} IN ({','.join('?' for _ in chunk)})"
                for row in conn.execute(sql, chunk):
                    data = row_dict(row)
                    self._counts.put((table, data["key"]), self._doc(table, data))
        self._counts.fingerprint = fingerprint

    # ------------------------------------------------------------------ search

    def search(self, query: str, filters: Filters, limit: int, explain: bool = False) -> list[Hit]:
        tokens = list(dict.fromkeys(token for token, _start, _end in words.tokens(query) if len(token) >= 2))
        if not tokens:
            return []
        stems = list(dict.fromkeys(words.stem(token) for token in tokens))
        query_categories = frozenset(category_rules.tag(query)) if self.category_boost else frozenset()
        records_wanted, journal_wanted, turns_wanted = wanted(filters)
        now = self.now or utcnow()
        hits: list[Hit] = []
        with self._lock, self.store.connect() as conn:
            self._refresh(conn)
            idf = {t: self._counts.idf(t) for t in stems}
            average = [self._counts.average(f) for f in range(len(FIELDS))]
            if records_wanted:
                hits += self._entries(conn, "record", filters, tokens, stems, idf, average, query_categories, now)
            if journal_wanted:
                hits += self._entries(conn, "journal", filters, tokens, stems, idf, average, query_categories, now)
            if turns_wanted:
                hits += self._turns(conn, filters, tokens, stems, idf, average)
        patterns = _name_patterns(query) if self.exact_names else []
        ordered, placed = self._order(hits, patterns)
        ordered = ordered[:limit]
        if explain:
            word_of: dict[str, str] = {}
            for token in tokens:
                word_of.setdefault(words.stem(token), token)
            for hit in ordered:
                hit.why = self._why(hit, stems, word_of, idf, average, query_categories, patterns, now, placed)
        return ordered

    def _match(self, table: str, tokens: list[str]) -> str:
        columns = [FIELDS[f] for f in self.fields if FIELDS[f] in _ENTRY_COLUMNS[table]]
        return fts_or_query(tokens, "{" + " ".join(columns) + "}")

    def _entries(self, conn, table: str, filters: Filters, tokens: list[str], stems: list[str],
                 idf: Mapping[str, float], average: list[float], query_categories: frozenset[str],
                 now: datetime) -> list[Hit]:
        # Candidates come in bm25() order with the tags and subject at 0 (and any field switched off).
        weights = ", ".join("0.0" if f in (TAGS, SUBJECT) or f not in self.fields else str(WEIGHTS[f])
                            for f in range(len(_ENTRY_COLUMNS[table])))
        where, params = (record_where if table == "record" else journal_where)(filters, self._match(table, tokens))
        rows = conn.execute(_ENTRY_SQL[table].format(weights=weights, where=where), params + [CANDIDATES]).fetchall()
        found = []
        for row in rows:
            data = row_dict(row)
            data.pop("rank", None)
            if self.dormancy and not filters.include_dormant and is_dormant(table, data, now):
                continue                                    # stored, in the viewer, found with include_dormant
            found.append(data)
        cut = (self.store.passages_of([d["id"] for d in found if _is_long(d)], conn) if self.passages else {})
        hits = []
        for data in found:
            key = (table, data["rid"] if table == "record" else data["jid"])
            doc = self._counts.docs.get(key)
            if doc is None or doc.version != data.get("enriched_at"):     # written since the counts were read
                doc = self._doc(table, data)
            span = passage = None
            if self.passages and _is_long(data):
                score, span, passage = self._best_passage(data, cut.get(data["id"]), doc, stems, idf, average)
            else:
                score = self._score(doc.counts, doc.lengths, stems, idf, average)
            if score > 0 and shared_categories(query_categories, data):
                score *= CATEGORY_BOOST
            if score > 0 and self.recency:
                score *= recency(table, data, now)[0]
            hits.append(Hit(table, data["id"], score, data, span=span, passage=passage))
        return hits

    # ------------------------------------------------------------------ passages

    def _passage_counts(self, data: Mapping[str, Any], spans: list[tuple[int, int, int]] | None
                        ) -> list[tuple[int, tuple[int, int], Mapping[str, int], int]]:
        """A long entry's passages as the ranker counts them: (n, span, how often each term occurs, how many terms).
        *spans* are the ones the store keeps; for an entry it has not cut yet, the rules cut it here the same way."""
        key = (str(data["id"]), passage_rules.VERSION)
        known = self._passage_terms.get(key)
        if known is None:
            text = str(data.get("text") or "")
            spans = spans or [(n, start, end) for n, (start, end) in enumerate(passage_rules.cut(text), 1)]
            known = []
            for n, start, end in spans:
                counts = dict(Counter(words.terms(text[start:end])))
                known.append((n, (start, end), counts or _NONE, sum(counts.values())))
            self._passage_terms[key] = known
        return known

    @staticmethod
    def _with_text(doc: _Doc, counts: Mapping[str, int], length: int
                   ) -> tuple[tuple[Mapping[str, int], ...], tuple[int, ...]]:
        """An entry's fields with *counts* in place of its whole text: a passage scored as the entry."""
        return (doc.counts[:TEXT] + (counts,) + doc.counts[TEXT + 1:],
                doc.lengths[:TEXT] + (length,) + doc.lengths[TEXT + 1:])

    def _best_passage(self, data: Mapping[str, Any], spans: list[tuple[int, int, int]] | None, doc: _Doc,
                      stems: list[str], idf: Mapping[str, float], average: list[float]
                      ) -> tuple[float, tuple[int, int] | None, tuple[int, int] | None]:
        """A long entry's score by its best passage, that passage's span and (n, of how many): the earlier of two
        passages that score the same."""
        known = self._passage_counts(data, spans)
        best: tuple[float, tuple[int, int] | None, tuple[int, int] | None] | None = None
        for n, span, counts, length in known:
            score = self._score(*self._with_text(doc, counts, length), stems, idf, average)
            if best is None or score > best[0]:
                best = (score, span, (n, len(known)))
        if best is None:                                    # never: a long entry has at least two passages
            return self._score(doc.counts, doc.lengths, stems, idf, average), None, None
        return best

    def _parts(self, counts: tuple[Mapping[str, int], ...], lengths: tuple[int, ...], stems: Iterable[str],
               idf: Mapping[str, float], average: list[float]) -> list[tuple[str, float, list[tuple[int, int]]]]:
        """Each query term that scored: its part of the score, and the fields it was found in with how often."""
        parts = []
        for term in stems:
            tf = 0.0
            found: list[tuple[int, int]] = []
            for f in self.fields:
                count = counts[f].get(term) if f < len(counts) else None
                if count:
                    norm = (1 - B) + B * lengths[f] / average[f] if average[f] else 1.0
                    tf += WEIGHTS[f] * count / norm
                    found.append((f, count))
            if tf:
                parts.append((term, idf[term] * tf * (K1 + 1) / (tf + K1), found))
        return parts

    def _score(self, counts: tuple[Mapping[str, int], ...], lengths: tuple[int, ...], stems: Iterable[str],
               idf: Mapping[str, float], average: list[float]) -> float:
        score = 0.0
        for _term, part, _found in self._parts(counts, lengths, stems, idf, average):
            score += part
        return score

    def _turns(self, conn, filters: Filters, tokens: list[str], stems: list[str],
               idf: Mapping[str, float], average: list[float]) -> list[Hit]:
        wanted_terms = set(stems)
        hits = []
        for table, fts, key in TURN_TABLES:
            where, params = turn_where(filters, fts, fts_or_query(tokens))
            rows = conn.execute(
                f"SELECT t.* FROM {fts} JOIN {table} t ON t.{key} = {fts}.rowid "
                f"WHERE {where} ORDER BY bm25({fts}) LIMIT ?", params + [CANDIDATES],
            ).fetchall()
            for row in rows:
                data = dict(row)
                data["archived"] = table == "turns_archive"
                counts, length, first = _turn_counts(data, wanted_terms)
                data["first_match"] = first
                score = self._score((counts,), (length,), stems, idf, average)   # one text, on the store's scale
                hits.append(Hit("turn", f"{data['session']}#{data['n']}", score, data))
        return hits

    # ------------------------------------------------------------------ explain

    def _why(self, hit: Hit, stems: list[str], word_of: Mapping[str, str], idf: Mapping[str, float],
             average: list[float], query_categories: frozenset[str], patterns: list[re.Pattern[str]],
             now: datetime, placed: Mapping[str, tuple[str, str]]) -> str:
        """What scored *hit* and every rule that moved it, in words, with the score's own arithmetic."""
        if hit.score <= 0:
            return ("scored nothing: found only through words that do not score (a file alias the import stamped, "
                    "a marker tag), so it ranks after every entry that scored")
        if hit.table == "turn":
            counts, length, _first = _turn_counts(hit.row, set(stems))
            parts = self._parts((counts,), (length,), stems, idf, average)
            field_name = lambda f: "turn"                                      # noqa: E731
        else:
            doc = self._doc(hit.table, hit.row)
            counts, lengths = doc.counts, doc.lengths
            if hit.span is not None:                        # scored by its best passage: that passage's words
                start, end = hit.span
                terms = dict(Counter(words.terms(str(hit.row.get("text") or "")[start:end])))
                counts, lengths = self._with_text(doc, terms or _NONE, sum(terms.values()))
            parts = self._parts(counts, lengths, stems, idf, average)
            field_name = lambda f: FIELDS[f]                                   # noqa: E731
        words_said = "; ".join(
            f"{word_of.get(term, term)} {part:.2f} (" + ", ".join(f"{field_name(f)} {n}" for f, n in found) + ")"
            for term, part, found in parts)
        out = [f"score {hit.score:.2f} from {words_said}"]
        if hit.span is not None:
            n, of = hit.passage or (0, 0)
            out.append(f"its text scored is its best passage, {n} of {of}: characters {hit.span[0]:,} to "
                       f"{hit.span[1]:,} of {len(str(hit.row.get('text') or '')):,}")
        shared = shared_categories(query_categories, hit.row) if hit.table != "turn" else []
        if shared:
            out.append(f"x{CATEGORY_BOOST} for the category it shares with the query ({', '.join(shared)})")
        if self.recency and hit.table != "turn":
            factor, age, days, decided = recency(hit.table, hit.row, now)
            out.append(f"x{factor:.3f} for its age, {age:.0f} days at a half-life of {days} days ({decided})"
                       if days is not None else f"keeps its whole score at any age ({decided})")
        if self.dormancy and is_dormant(hit.table, hit.row, now):
            out.append(f"dormant, {strength(hit.row, now)[1]}, below {DORMANT_BELOW}: found because the search "
                       "asked for dormant records too")
        named = sum(1 for p in patterns if p.search(_hit_text(hit)))
        if named:
            out.append(f"holds {named} of the query's exact names, so it ranks ahead of entries holding fewer")
        if self.supersede_order and hit.row.get("superseded_by"):
            out.append(f"superseded by {hit.row['superseded_by']}, so it sits right below it")
        elif hit.id in placed:
            out.append(placed[hit.id][1])
        if hit.table != "turn" and is_auto(hit.row):
            out.append("written by the server (tagged auto), so it ranks after an equal entry written on purpose")
        return "; ".join(out)

    # ------------------------------------------------------------------ order

    def _order(self, hits: list[Hit], patterns: list[re.Pattern[str]]) -> tuple[list[Hit], dict[str, tuple[str, str]]]:
        """The hits in their final order, and, with link_order, each hit a link placed right below another: {id:
        (the other's id, why)}."""
        named = {(h.table, h.id): sum(1 for p in patterns if p.search(_hit_text(h))) for h in hits}
        hits.sort(key=lambda h: (h.table, h.id))
        hits.sort(key=lambda h: str(h.row.get("created_at") or ""), reverse=True)
        hits.sort(key=lambda h: (h.score <= 0, -named[(h.table, h.id)], -h.score, is_auto(h.row)))
        placed = self._placed(hits) if self.link_order else {}
        if not self.supersede_order and not placed:
            return hits, placed
        # Chains form within each group: one that scored, then one that scored nothing, which stays last.
        return (_chains([h for h in hits if h.score > 0], self.supersede_order, placed)
                + _chains([h for h in hits if h.score <= 0], self.supersede_order, placed)), placed

    def _placed(self, hits: list[Hit]) -> dict[str, tuple[str, str]]:
        """Link order: each hit that sits right below another because of a live link between the two. An updated
        entry sits right below the entry that updates it, the newest one when more than one does. Of a challenged
        pair, the one that ranked lower sits right below the other. An update comes before a challenge."""
        rank = {h.id: i for i, h in enumerate(hits) if h.table != "turn"}
        links = self.store.live_links_among(list(rank), ("updates", "challenges"))
        placed: dict[str, tuple[str, str]] = {}
        for link in sorted(links, key=lambda l: l["kind"] != "updates"):      # updates first, each newest first
            if link["kind"] == "updates":
                if link["to_id"] not in placed:
                    placed[link["to_id"]] = (link["from_id"], f"updated by {link['from_id']}, so it sits right below it")
                continue
            higher, lower = sorted((link["from_id"], link["to_id"]), key=rank.__getitem__)
            if lower not in placed:
                how = "challenged by" if lower == link["to_id"] else "challenges"
                placed[lower] = (higher, f"{how} {higher}, so the two sit together")
        return placed

    # ------------------------------------------------------------------ the rest of the interface

    def recent(self, filters: Filters, limit: int) -> list[Hit]:
        return self.fts.recent(filters, limit)

    def nearest(self, query: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
        return self.fts.nearest(query)

    def rebuild(self) -> None:
        """Rebuild the FTS5 indexes from the tables, then the word counts from scratch."""
        self.fts.rebuild()
        with self._lock:
            self._counts = _Counts()
            self._passage_terms = {}
        self.warm()


def _chains(hits: list[Hit], supersede: bool = True,
            linked: Mapping[str, tuple[str, str]] = MappingProxyType({})) -> list[Hit]:
    """Each superseded record right below the record that replaced it, and each entry a link placed (*linked*) right
    below the other: a chain where its best member ranked. A writer's supersedes comes before a link."""
    present = {h.id: h for h in hits if h.table != "turn"}

    def replaced_by(hit: Hit) -> str | None:
        if hit.table == "turn":
            return None
        by = hit.row.get("superseded_by") if supersede and hit.table == "record" else None
        if by in present and by != hit.id:
            return by
        by = linked.get(hit.id, (None, ""))[0]
        return by if by in present and by != hit.id else None

    below: dict[str, list[Hit]] = {}
    for hit in hits:
        by = replaced_by(hit)
        if by is not None:
            below.setdefault(by, []).append(hit)

    out: list[Hit] = []
    placed: set[tuple[str, str]] = set()

    def place(hit: Hit) -> None:
        if (hit.table, hit.id) in placed:
            return
        placed.add((hit.table, hit.id))
        out.append(hit)
        for older in below.get(hit.id, []):
            place(older)

    for hit in hits:
        top, seen = hit, {hit.id}
        while (by := replaced_by(top)) is not None and by not in seen:
            seen.add(by)
            top = present[by]
        place(top)
    return out
