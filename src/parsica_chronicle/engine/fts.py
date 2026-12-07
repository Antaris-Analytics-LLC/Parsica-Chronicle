"""The FTS5 engine: SQLite's own bm25 over the shadow tables.

Candidates match any query term (OR), ranked by bm25 with the enrichment
columns weighted above the text: gist 2x, keywords 2x, search_queries 3x.
Filters run in SQL before ranking, never in the engine's hands, so a source
filter can never leak a record of another source. The service runs the ranker
(engine/ranker.py); this engine is the baseline to compare it with, and the
ranker builds its candidates with the same filter clauses.

The three weights are the ones Parsica Spirit's engine gives the same
enrichment fields (PROVENANCE.md).
"""

from __future__ import annotations

from typing import Any

from .. import store as _store
from ..store import Store, _tag_filter_sql, fts_or_query, row_dict
from . import Filters, Hit, query_terms

_RECORD_WEIGHTS = "1.0, 2.0, 2.0, 3.0, 1.0, 1.0"   # text, gist, keywords, search_queries, tags, subject
_JOURNAL_WEIGHTS = "1.0, 2.0, 2.0, 3.0, 1.0"       # text, gist, keywords, search_queries, tags

RECORD_KINDS = set(_store.RECORD_KINDS)           # the store's own lists, so a new kind reaches search too
JOURNAL_KINDS = set(_store.JOURNAL_KINDS)


def wanted(filters: Filters) -> tuple[bool, bool, bool]:
    """Which tables a search reads: records, journal entries, turns."""
    record_kinds = [k for k in filters.kinds if k in RECORD_KINDS]
    journal_kinds = [k for k in filters.kinds if k in JOURNAL_KINDS]
    records = not filters.kinds or bool(record_kinds)
    journal = filters.include_journal and (not filters.kinds or bool(journal_kinds))
    turns = (filters.include_turns and not filters.kinds and not filters.source and not filters.categories
             and not filters.pinned)
    return records, journal, turns


def record_where(filters: Filters, match: str) -> tuple[str, list[Any]]:
    """The MATCH and every filter on records, in SQL: filters are never left to the engine."""
    where = ["records_fts MATCH ?"]   # page snapshots stay searchable: they are history
    params: list[Any] = [match]
    record_kinds = tuple(k for k in filters.kinds if k in RECORD_KINDS)
    if record_kinds:
        where.append("r.kind IN (%s)" % ",".join("?" for _ in record_kinds))
        params.extend(record_kinds)
    if filters.subject:
        where.append("r.subject = ?")
        params.append(filters.subject)
    if filters.source:
        where.append("r.source = ?")
        params.append(filters.source)
    if filters.since:
        where.append("r.created_at >= ?")
        params.append(filters.since)
    if filters.tags:
        sql, tag_params = _tag_filter_sql("r.tags", filters.tags)
        where.append(sql)
        params.extend(tag_params)
    if filters.categories:
        sql, category_params = _tag_filter_sql("r.categories", filters.categories)
        where.append(sql)
        params.extend(category_params)
    if filters.pinned:
        where.append("r.pinned = 1")
    return " AND ".join(where), params


def journal_where(filters: Filters, match: str) -> tuple[str, list[Any]]:
    """The MATCH and every filter on journal entries, in SQL."""
    where = ["journal_fts MATCH ?"]
    params: list[Any] = [match]
    journal_kinds = tuple(k for k in filters.kinds if k in JOURNAL_KINDS)
    if journal_kinds:
        where.append("j.kind IN (%s)" % ",".join("?" for _ in journal_kinds))
        params.extend(journal_kinds)
    if filters.since:
        where.append("j.created_at >= ?")
        params.append(filters.since)
    if filters.tags:
        sql, tag_params = _tag_filter_sql("j.tags", filters.tags)
        where.append(sql)
        params.extend(tag_params)
    if filters.categories:
        sql, category_params = _tag_filter_sql("j.categories", filters.categories)
        where.append(sql)
        params.extend(category_params)
    if filters.subject:
        # The subject column (schema 2), as journal_read filters it.
        where.append("j.subject = ?")
        params.append(filters.subject)
    if filters.source:
        # Journal entries have no provenance label; a source filter means records only.
        where.append("0 = 1")
    if filters.pinned:
        # A journal entry has no flag: its latest pin event says whether it is pinned now.
        where.append("(SELECT e.action FROM pin_events e WHERE e.entry = j.id ORDER BY e.pid DESC LIMIT 1) = 'pin'")
    return " AND ".join(where), params


def turn_where(filters: Filters, fts: str, match: str) -> tuple[str, list[Any]]:
    """The MATCH and the date filter on one turns table; turns have no kind, subject, tags, categories or
    source, so any of those filters leaves turns out (wanted)."""
    where = [f"{fts} MATCH ?"]
    params: list[Any] = [match]
    if filters.since:
        where.append("t.created_at >= ?")
        params.append(filters.since)
    return " AND ".join(where), params


TURN_TABLES = (("turns", "turns_fts", "tid"), ("turns_archive", "turns_archive_fts", "aid"))


class FtsEngine:
    def __init__(self, store: Store, *, text_only: bool = False):
        """text_only matches records and journal entries on their own text alone, leaving out the tags,
        the subject and the enrichment columns: a baseline for comparisons. The service never sets it."""
        self.store = store
        self.text_only = text_only

    # ------------------------------------------------------------------ search

    def search(self, query: str, filters: Filters, limit: int, explain: bool = False) -> list[Hit]:
        """explain is the ranker's; this engine is the baseline and explains nothing."""
        terms = query_terms(query)
        match = fts_or_query(terms)
        if not match:
            return []
        entry_match = fts_or_query(terms, "text") if self.text_only else match   # turns have no text column
        fetch = max(limit * 4, 40)
        hits: list[Hit] = []
        records_wanted, journal_wanted, turns_wanted = wanted(filters)

        with self.store.connect() as conn:
            if records_wanted:
                where, params = record_where(filters, entry_match)
                rows = conn.execute(
                    "SELECT r.*, "
                    "(SELECT s.id FROM records s WHERE s.supersedes = r.id ORDER BY s.created_at DESC LIMIT 1)"
                    " AS superseded_by, "
                    f"bm25(records_fts, {_RECORD_WEIGHTS}) AS rank "
                    "FROM records_fts JOIN records r ON r.rid = records_fts.rowid "
                    "WHERE " + where + " ORDER BY rank LIMIT ?",
                    params + [fetch],
                ).fetchall()
                for row in rows:
                    data = row_dict(row)
                    hits.append(Hit("record", data["id"], -float(data.pop("rank")), data))

            if journal_wanted:
                where, params = journal_where(filters, entry_match)
                rows = conn.execute(
                    f"SELECT j.*, bm25(journal_fts, {_JOURNAL_WEIGHTS}) AS rank "
                    "FROM journal_fts JOIN journal j ON j.jid = journal_fts.rowid "
                    "WHERE " + where + " ORDER BY rank LIMIT ?",
                    params + [fetch],
                ).fetchall()
                for row in rows:
                    data = row_dict(row)
                    hits.append(Hit("journal", data["id"], -float(data.pop("rank")), data))

            if turns_wanted:
                for table, fts, key in TURN_TABLES:
                    where, params = turn_where(filters, fts, match)
                    rows = conn.execute(
                        f"SELECT t.*, bm25({fts}) AS rank FROM {fts} JOIN {table} t ON t.{key} = {fts}.rowid "
                        "WHERE " + where + " ORDER BY rank LIMIT ?",
                        params + [fetch],
                    ).fetchall()
                    for row in rows:
                        data = dict(row)
                        data["archived"] = table == "turns_archive"
                        hits.append(Hit("turn", f"{data['session']}#{data['n']}", -float(data.pop("rank")), data))

        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]

    # ------------------------------------------------------------------ recent

    def recent(self, filters: Filters, limit: int) -> list[Hit]:
        rows = self.store.records_recent(
            limit=limit, kinds=list(filters.kinds) or None, subject=filters.subject, since=filters.since
        )
        return [Hit("record", r["id"], 0.0, r) for r in rows]

    # ------------------------------------------------------------------ zero hits

    def nearest(self, query: str) -> tuple[list[tuple[str, int]], list[tuple[str, int]]]:
        """Subjects and tags that share a term with the query; the most used ones if none do."""
        terms = query_terms(query)
        subjects = self.store.subjects_top(60)
        tags = self.store.tags_top(120)

        def related(items: list[tuple[str, int]], limit: int) -> list[tuple[str, int]]:
            out = [(name, n) for name, n in items if any(t in name or name in t for t in terms if len(t) >= 3)]
            return out[:limit]

        near_subjects = related(subjects, 6) or subjects[:5]
        near_tags = related(tags, 10) or [t for t in tags if t[0] not in {"import", "areas", "topics", "people"}][:8]
        return near_subjects, near_tags

    # ------------------------------------------------------------------ maintenance

    def rebuild(self) -> None:
        with self.store.connect() as conn:
            for fts in ("records_fts", "journal_fts", "turns_fts", "turns_archive_fts"):
                conn.execute(f"INSERT INTO {fts}({fts}) VALUES ('rebuild')")
