"""The rule that proposes links as records are written.

A record just written is compared with the records of its own project written before it. Two kinds of pair are
proposed as links, by "rule" and marked inferred (store.add_link):

- updates: the two say the same thing, and a value in it changed. "The cap is 10" and, later, "the cap is 20":
  the newer one updates the older one, and is the current one.
- challenges: the two say the same thing, and one of them turns it around. "The restore test passed" and, later,
  "the restore test did not pass": the newer one challenges the older one. Both stay.

"The same thing" is the duplicate check's measure (gates.py), the share of terms the two texts hold in common, on
what is left of them once their figures, their negating words and the few words that only say when ("now",
"still") are set aside: at least 0.85, the duplicate check's own bar. The duplicate check stores both records in the
first place: two texts that differ in a figure or a negating word are never one memory.

A figure that names something, rather than measuring it, is a label: an issue or pull request number (written
with its # or after its word), a version (v2, 1.2.3, version 4), an id (a commit hash, an entry's id), or the
number of a part of something, after the noun that numbers it (chunk 2, step 3, round 4, layout 22). Two records
whose labels differ are about different things, and nothing is proposed between them. A value is a number, with
its unit if it has one (10,000; 3.90; $5; 4am; 75%; 10gb), a date, a time or a range. An update needs a value on
each side, one changed into another: a value only added ("runs nightly", then "runs nightly at 4am") is not a
value that changed.

A date that falls on the day its record was written, or on the day either side, is the day it was said, and
neither a value nor a label: "Owner, 2026-03-02: ..." said again the next day with that day in front is no update.
The day either side, because the store keeps the time a record was written in UTC, and its writer's own day can be
a day behind UTC's or ahead of it. A date in figures and one with a month's name, before or after the day, with
its year or without, are read so. A date with slashes is read as before: 3/2 is one day in one country and another
day elsewhere.

For each kind, only the newest earlier record that qualifies is linked, so a value changed three times makes a
chain in which each update points at the one before.

Related, for browsing: a record is also linked to the RELATED_MOST earlier records of its project that share at
least RELATED_LOW of its words but less than the bar above, the most alike first. A related link is for a person
looking around the store; search's own list of a hit's links leaves it out, and no ranking reads it.

A record its writer said it supersedes is not linked again: the writer said so already. A link someone undid is
never proposed again (store.add_link). Nothing here calls a model. Updates and challenges change how search ranks
only through the ranker's link order (engine/ranker.py), which is on in the service.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Any, Callable

from . import gates
from .engine import words as index_words
from .store import Store, StoreError, parse_iso

log = logging.getLogger("parsica_chronicle.linkrules")

THRESHOLD = gates.JACCARD_THRESHOLD     # the share of terms two records must hold in common: the duplicate bar
CANDIDATES = 200                        # earlier records of the project, sharing a word, that a record is held to
RELATED_LOW = 0.6                       # related, for browsing: from this share of words up to THRESHOLD
RELATED_MOST = 3                        # related links a record gets, the most alike first

# Words that only say when: "the backup now runs at 4am" updates "the backup runs at 2am".
_WHEN = ("now", "currently", "today", "still", "anymore", "longer", "again")
# Negating words, and what a contracted not leaves of its verb ("doesn't" is "doesn" and "t"). Whether two texts
# differ in negation is the duplicate check's own test (gates._negations); these only come out of the terms.
_NOT = ("not", "nor", "never", "none", "neither", "cannot", "without", "doesn", "isn", "wasn", "aren", "weren",
        "don", "didn", "won", "wouldn", "couldn", "shouldn", "hasn", "haven", "hadn", "mustn", "needn", "shan")
_SET_ASIDE = frozenset(index_words.stem(word) for word in _WHEN + _NOT)

# A figure as it stands in the text: a run of characters with no space in it and a digit in it.
_CHUNK = re.compile(r"\S*\d\S*")
_EDGES = ".,;:!?()[]{}<>\"'`"
# A value: a number with thousands separators, a decimal part, a currency sign or a short unit; a date; a time; a
# range of numbers.
_VALUE = re.compile(
    r"[$\u20ac\u00a3]?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:%|[a-z]{1,3})?"
    r"|[$\u20ac\u00a3]?\d+(?:\.\d+)?(?:%|[a-z]{1,3})?"
    r"|\d{4}-\d{2}-\d{2}(?:t\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?z?)?"
    r"|\d{1,2}:\d{2}(?::\d{2})?(?:am|pm)?"
    r"|\d{1,2}/\d{1,2}(?:/\d{2,4})?"
    r"|\d+(?:\.\d+)?[-\u2013]\d+(?:\.\d+)?(?:%|[a-z]{1,3})?"
)
# The word before a number that makes it a label: a word for what names a thing, or a noun that numbers the parts
# of a thing. No verb: "runs 3 times" is a value.
_LABEL_WORDS = frozenset((
    "pr", "prs", "request", "requests", "issue", "issues", "ticket", "tickets", "version", "versions", "release",
    "releases", "build", "builds", "commit", "commits", "id", "ids", "rfc", "cve", "patch", "number",
    "chunk", "chunks", "part", "parts", "step", "steps", "stage", "stages", "phase", "phases", "item", "items",
    "page", "pages", "batch", "batches", "section", "sections", "chapter", "chapters", "layout", "layouts",
    "group", "groups", "finding", "findings", "row", "rows", "question", "questions", "round", "rounds",
))
_WORD_BEFORE = re.compile(r"([a-z]+)[^a-z0-9\s]*\s*$")
_LOOK_BACK = 48                         # characters before a number in which its label word is looked for
_REMEMBERED = 65536                     # texts whose figures and terms are kept, for the backfill's repeats

# A date, read for the day a text was said: in figures, or with a month's name, whole or short, before or after
# the day, with its year or without. Each is read in the lowercased text.
_MONTHS = {name: number for number, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
_MONTH = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?"
          r"|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?(?![a-z])")
_YEAR = r"(?:,?\s+(\d{4})(?!\d))?"
_IN_FIGURES = re.compile(r"(?<![a-z0-9])(\d{4})-(\d{2})-(\d{2})(?!\d)")
_DAY_MONTH = re.compile(rf"(?<![a-z0-9])(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MONTH}{_YEAR}")
_MONTH_DAY = re.compile(rf"(?<![a-z]){_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![a-z0-9]){_YEAR}")


@dataclass(frozen=True)
class Figures:
    values: tuple[str, ...]     # what a text measures, sorted
    labels: tuple[str, ...]     # what it names, sorted


def said_days(created_at: str | None) -> tuple[date, ...]:
    """The days a record written at *created_at* can say it was said on: its own day, by the store's clock, which
    keeps UTC, and the day either side, since its writer's own day can be a day behind UTC's or ahead of it. No
    day for a record with no time it was written that can be read."""
    written = parse_iso(created_at)
    if written is None:
        return ()
    day = written.date()
    return (day - timedelta(days=1), day, day + timedelta(days=1))


def _day(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _said_at(lowered: str, said: tuple[date, ...]) -> frozenset[int]:
    """Where the figures of each date on one of the days in *said* begin in *lowered*: a date in figures is one
    figure, a date with a month's name has its day and its year if it gives one. A date with no year is on a day
    when its month and day are."""
    places: set[int] = set()
    for match in _IN_FIGURES.finditer(lowered):
        if _day(*map(int, match.groups())) in said:
            places.add(match.start())
    month_days = {(day.month, day.day) for day in said}
    for pattern, day_at, month_at in ((_DAY_MONTH, 1, 2), (_MONTH_DAY, 2, 1)):
        for match in pattern.finditer(lowered):
            month, day, year = _MONTHS[match.group(month_at)[:3]], int(match.group(day_at)), match.group(3)
            on_a_said_day = (_day(int(year), month, day) in said) if year else ((month, day) in month_days)
            if on_a_said_day:
                places.add(match.start(day_at))
                if year:
                    places.add(match.start(3))
    return frozenset(places)


@lru_cache(maxsize=_REMEMBERED)
def figures(text: str, said: tuple[date, ...] = ()) -> Figures:
    """The figures in *text*, each a value or a label, lowercased. A date on one of the days in *said* (said_days of
    the text's record) is the day the text was said, and neither."""
    values: list[str] = []
    labels: list[str] = []
    lowered = text.lower()
    aside = _said_at(lowered, said) if said else frozenset()
    for match in _CHUNK.finditer(lowered):
        whole = match.group()
        chunk = whole.strip(_EDGES)
        if not any(ch.isdigit() for ch in chunk):
            continue
        if match.start() + len(whole) - len(whole.lstrip(_EDGES)) in aside:
            continue                                        # the day it was said
        before = _WORD_BEFORE.search(lowered, max(0, match.start() - _LOOK_BACK), match.start())
        if (before and before.group(1) in _LABEL_WORDS) or not _VALUE.fullmatch(chunk):       # "#7" is one
            labels.append(chunk)
        else:
            values.append(chunk)
    return Figures(tuple(sorted(values)), tuple(sorted(labels)))


@lru_cache(maxsize=_REMEMBERED)
def terms(text: str) -> frozenset[str]:
    """What *text* is about, as the duplicate check counts it, without its figures, its negating words and the
    words that only say when."""
    return frozenset(term for term in gates.words(text)
                     if not any(ch.isdigit() for ch in term) and term not in _SET_ASIDE)


def compare(newer: str, older: str, newer_said: tuple[date, ...] = (),
            older_said: tuple[date, ...] = ()) -> tuple[str, str] | None:
    """Whether *newer* updates or challenges *older* by the rule, and why, in a line: (kind, basis), or None. Each
    text's said days (said_days of its record) say which of its dates is the day it was said; with none given, every
    date is a value."""
    share = gates.jaccard(set(terms(newer)), set(terms(older)))
    if share < THRESHOLD:
        return None
    figures_new, figures_old = figures(newer, newer_said), figures(older, older_said)
    if figures_new.labels != figures_old.labels:
        return None                                         # they name different things
    was = sorted(set(figures_old.values) - set(figures_new.values))
    now = sorted(set(figures_new.values) - set(figures_old.values))
    turned = gates._negations(newer) != gates._negations(older)
    if was and now and not turned:                          # a value on each side, one changed into another
        return "updates", f"{share:.0%} of the words shared, and a value changed: {', '.join(was)} to {', '.join(now)}"
    if turned and figures_new.values == figures_old.values:
        return "challenges", f"{share:.0%} of the words shared, and one turns the other around"
    return None


def _chosen(store: Store, record: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The links the rule makes for *record*, as (kind, the earlier record's id, why): for updates and for challenges,
    the newest earlier record of its project that qualifies; and related, for browsing, the RELATED_MOST earlier
    records that share RELATED_LOW to THRESHOLD of its words, the most alike first."""
    significant = set(gates._significant(record["text"]))
    if not significant:
        return []
    newest: dict[str, tuple[tuple[str, int], str, str]] = {}      # kind: ((created_at, rid), id, basis)
    alike: list[tuple[float, str, int, str]] = []                # (share, created_at, rid, id)
    said = said_days(record.get("created_at"))
    for candidate in store.link_candidates(record, significant, limit=CANDIDATES):
        if candidate["id"] == record.get("supersedes"):
            continue                                        # its writer said so already
        share = gates.jaccard(set(terms(record["text"])), set(terms(candidate["text"])))
        if RELATED_LOW <= share < THRESHOLD:
            alike.append((share, candidate["created_at"], candidate["rid"], candidate["id"]))
            continue
        verdict = compare(record["text"], candidate["text"], said, said_days(candidate["created_at"]))
        if verdict is None:
            continue
        kind, basis = verdict
        place = (candidate["created_at"], candidate["rid"])
        if kind not in newest or place > newest[kind][0]:
            newest[kind] = (place, candidate["id"], basis)
    chosen = [(kind, to_id, basis) for kind, (_place, to_id, basis) in sorted(newest.items())]
    for share, _created, _rid, to_id in sorted(alike, reverse=True)[:RELATED_MOST]:
        chosen.append(("related", to_id, f"{share:.0%} of the words shared, for browsing"))
    return chosen


def elsewhere(store: Store, repeat: gates.Duplicate) -> dict[str, Any]:
    """The link from a new record to the record of another project that has its words (gates.find_repeat), as
    add_link's fields but from_id: related, for browsing, proposed by the rule and inferred, with what was found as
    its reason. The rule's own links stay within a project; this is the one that crosses."""
    other = store.get_record(repeat.record_id) or {}
    where = f"a record of project {other['subject']}" if other.get("subject") else "a record with no project"
    how = "the same text" if repeat.how == "exact" else f"nearly the same text ({repeat.similarity:.0%} of the words)"
    return {"kind": "related", "to_id": repeat.record_id, "proposed_by": "rule", "source": "inferred",
            "basis": f"{how} as {repeat.record_id}, {where}"}


def propose(store: Store, record_id: str) -> list[dict[str, Any]]:
    """Propose the links the rule finds for one record against the earlier records of its project, and return the
    links added. A link that is live already, or was undone, is left as it is."""
    record = store.get_record(record_id)
    if record is None or record.get("system"):
        return []
    added = []
    for kind, to_id, basis in _chosen(store, record):
        link, what = store.add_link(kind=kind, from_id=record_id, to_id=to_id, proposed_by="rule",
                                    source="inferred", basis=basis)
        if what == "added":
            added.append(link)
    return added


def propose_quietly(store: Store, record_id: str) -> list[dict[str, Any]]:
    """propose, for a write that has happened already: whatever goes wrong is logged and the write stands."""
    try:
        return propose(store, record_id)
    except (StoreError, ValueError) as exc:
        log.warning("no links proposed for %s: %s", record_id, exc)
        return []


def backfill(store: Store, *, dry_run: bool = False,
             progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
    """Hold every record to the rule, oldest first, as if each were being written now, and propose its links.
    Free: no model is called. With dry_run, count what would be proposed and write nothing. A second run adds
    nothing the first did, and a link someone undid is not proposed again."""
    order = store.record_ids_in_order()
    counts = {"records": len(order), "updates": 0, "challenges": 0, "related": 0}
    for done, record_id in enumerate(order, start=1):
        if dry_run:
            record = store.get_record(record_id)
            for kind, to_id, _basis in _chosen(store, record):
                if not store.has_link(kind, record_id, to_id) and not (kind == "related"
                                                                       and store.has_link(kind, to_id, record_id)):
                    counts[kind] += 1
        else:
            for link in propose(store, record_id):
                counts[link["kind"]] += 1
        if progress is not None:
            progress(done, len(order))
    return counts
