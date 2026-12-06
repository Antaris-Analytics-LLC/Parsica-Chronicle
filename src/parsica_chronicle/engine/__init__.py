"""The engine boundary.

The store is the system of record; the engine is the retrieval layer over it.
The service runs the ranker (engine/ranker.py), which re-scores the candidates
SQLite's FTS5 finds. The FTS5 engine (engine/fts.py: candidates ranked by
SQLite's bm25 alone) sits behind the same interface as the baseline to compare
the ranker with. Nothing above this boundary knows which one is running.

The engine never writes a row and never changes one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, Sequence


@dataclass(frozen=True)
class Filters:
    kinds: tuple[str, ...] = ()
    subject: str | None = None
    tags: tuple[str, ...] = ()
    source: str | None = None
    since: str | None = None
    include_journal: bool = True
    include_turns: bool = False
    categories: tuple[str, ...] = ()         # any of these category tags (categories.py); turns have none
    include_dormant: bool = False            # with the ranker's dormancy on, the dormant records too
    pinned: bool = False                     # only what is pinned now, records and journal entries; no turns


@dataclass
class Hit:
    table: str                 # "record", "journal" or "turn"
    id: str
    score: float
    row: dict[str, Any] = field(default_factory=dict)
    why: str | None = None     # with explain: what scored the hit and every rule that moved it
    # With the ranker's passages switch on, a long entry's best passage (passages.py): its span of the entry's text,
    # [start, end) in characters, and which passage it is, (n, of how many). None for every other hit.
    span: tuple[int, int] | None = None
    passage: tuple[int, int] | None = None


class Engine(Protocol):
    def search(self, query: str, filters: Filters, limit: int, explain: bool = False) -> list[Hit]: ...
    def recent(self, filters: Filters, limit: int) -> list[Hit]: ...
    def nearest(self, query: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]: ...
    def rebuild(self) -> None: ...


def query_terms(query: str) -> list[str]:
    """Lowercase word-like terms of a query, in order, without duplicates."""
    import re

    seen: list[str] = []
    for term in re.findall(r"[0-9a-z][0-9a-z'._/-]*", query.lower()):
        term = term.strip("'._/-")
        if len(term) >= 2 and term not in seen:
            seen.append(term)
    return seen


__all__ = ["Engine", "Filters", "Hit", "query_terms", "Sequence"]
