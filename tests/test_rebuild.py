"""The search indexes rebuild from the tables, and a backup restored into another folder serves what the store
it came from serves.

The FTS5 indexes live inside the database file, beside the tables they index, so "rebuilt from nothing" means
rebuilt from empty indexes: emptied in place, or dropped and made again, empty, when the store opens. A backup is
SQLite's online backup of the live file, gzipped, and restored by unzipping it into a folder of its own as
chronicle.db.
"""

import gzip
import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import timedelta
from pathlib import Path

from parsica_chronicle.__main__ import main
from parsica_chronicle.engine import Filters
from parsica_chronicle.engine.fts import FtsEngine
from parsica_chronicle.engine.ranker import RankerEngine
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import SCHEMA_VERSION, Store, StoreError, iso, utcnow
from parsica_chronicle.tools import ToolContext

from helpers import make_config, make_ctx, ok, open_session, record_id, strip_trailer, temp_store_path

INDEXES = {"records_fts": "records", "journal_fts": "journal", "turns_fts": "turns",
           "turns_archive_fts": "turns_archive"}

SEARCHES = (
    ("deploy pipeline", Filters()),
    ("budget for the new servers", Filters(include_journal=False)),
    ("colour scheme", Filters()),                           # found through the enrichment fields alone
    ("release at noon", Filters(include_turns=True)),       # live and archived turns
    ("pipeline", Filters(categories=("infrastructure",))),
)
NOW = utcnow()          # the ranker counts ages to one fixed time, so a search before a rebuild and one after compare
ENGINES = (("text alone", lambda store: FtsEngine(store, text_only=True)), ("bm25", FtsEngine),
           ("ranker", lambda store: RankerEngine(store, now=NOW)))


def build(folder: str) -> Store:
    """Records (one superseded, one enriched), journal entries, a live turn and an archived one."""
    store = Store(Path(folder) / "chronicle.db")
    sid = store.mint_session("code")["id"]

    def record(text: str, **fields) -> str:
        return store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated", session=sid,
                                   subject="chronicle", **fields)

    older = record("The deploy pipeline on the server goes out at noon on weekdays")
    record("The deploy pipeline on the server goes out at nine on weekdays", supersedes=older)
    record("The budget for the new servers is approved")
    palette = record("The brand palette is teal and sand")
    store.write_enrichment("record", palette, gist="The brand palette", keywords="brand palette\ncolour scheme",
                           search_queries="What colour scheme does the brand use?", enrichment={},
                           tags=["design"], subject="storefront")
    store.insert_journal(kind="checkpoint", text="Done: the deploy pipeline is green", session=sid)
    store.insert_journal(kind="note", text="Next: go over the budget for the new servers", session=sid)
    store.insert_turn(sid, 1, "when does the release go out", "the release goes out at noon")
    store.insert_turn("s-old", 1, "the release at noon slipped", "it moved to one", created_at=iso(utcnow() - timedelta(days=20)))
    store.archive_turns(days=14)
    return store


def results(store: Store) -> dict[tuple[str, str], list[tuple[str, str, float]]]:
    """Every search on every engine: the hits in order, with their scores."""
    out = {}
    for name, make in ENGINES:
        engine = make(store)
        for query, filters in SEARCHES:
            out[(name, query)] = [(hit.table, hit.id, hit.score) for hit in engine.search(query, filters, 10)]
    return out


def indexed(store: Store) -> dict[str, int]:
    """How many rows each index holds (FTS5 keeps one size row per indexed row)."""
    with store.connect() as conn:
        return {fts: conn.execute(f"SELECT count(*) FROM {fts}_docsize").fetchone()[0] for fts in INDEXES}


def stored(store: Store) -> dict[str, int]:
    with store.connect() as conn:
        return {fts: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for fts, table in INDEXES.items()}


def table_rows(store: Store) -> dict[str, list[tuple]]:
    with store.connect() as conn:
        return {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
                for table in INDEXES.values()}


def check_integrity(store: Store) -> None:
    """FTS5's own check, the index against the table it indexes; it raises when they differ."""
    with store.connect() as conn:
        for fts in INDEXES:
            conn.execute(f"INSERT INTO {fts}({fts}, rank) VALUES ('integrity-check', 1)")


def run_rebuild(folder: Path | str) -> tuple[int, str]:
    """The command an operator runs: python -m parsica_chronicle rebuild --store <folder>."""
    out = io.StringIO()
    with redirect_stdout(out):
        code = main(["rebuild", "--store", str(folder)])
    return code, out.getvalue()


class RebuildTests(unittest.TestCase):
    def setUp(self):
        self.store = build(temp_store_path())
        self.before = results(self.store)
        self.rows = table_rows(self.store)

    def rebuild_and_compare(self):
        self.assertEqual(run_rebuild(self.store.db_path.parent), (0, "indexes rebuilt\n"))
        self.assertEqual(indexed(self.store), stored(self.store))
        check_integrity(self.store)
        self.assertEqual(results(self.store), self.before)       # the same hits, in the same order, scored the same
        self.assertEqual(table_rows(self.store), self.rows)      # the rebuild writes the indexes and nothing else

    def test_every_index_holds_rows_and_every_search_finds_them(self):
        self.assertTrue(all(stored(self.store).values()), stored(self.store))
        self.assertEqual(indexed(self.store), stored(self.store))
        for query, _filters in SEARCHES:
            with self.subTest(query=query):
                self.assertTrue(self.before[("ranker", query)])
        hits = [(table, hit_id) for found in self.before.values() for table, hit_id, _score in found]
        self.assertEqual({table for table, _id in hits}, {"record", "journal", "turn"})
        self.assertIn(("turn", "s-old#1"), hits)                 # the archived turns' index is searched too

    def test_emptied_indexes_rebuild_to_the_same_results(self):
        with self.store.connect() as conn:
            for fts in INDEXES:
                conn.execute(f"INSERT INTO {fts}({fts}) VALUES ('delete-all')")
        self.assertEqual(indexed(self.store), dict.fromkeys(INDEXES, 0))
        self.assertFalse(any(results(self.store).values()))      # an empty index finds nothing
        self.rebuild_and_compare()

    def test_a_store_whose_indexes_were_dropped_is_refused_untouched(self):
        """The search indexes are part of every layout's catalog. A store whose indexes were dropped by hand is not
        one its layout has, so a start refuses it with nothing written (catalog.py), where it
        used to make them again, empty. Emptied in place, they rebuild to the same results (above)."""
        with self.store.connect() as conn:
            for fts in INDEXES:
                conn.execute(f"DROP TABLE {fts}")
        path = Path(self.store.db_path)
        before = path.read_bytes()
        with self.assertRaises(StoreError) as caught:
            Store(path)
        self.assertIn(f"the store lacks the table journal_fts, which layout {SCHEMA_VERSION} has",
                      str(caught.exception))
        self.assertEqual(path.read_bytes(), before)


def backup_and_restore(store: Store, folder: str) -> Path:
    """A backup, then the restore: SQLite's online backup of the live file (what sqlite3's .backup runs),
    gzipped, then unzipped into *folder* as chronicle.db."""
    staged = Path(tempfile.mkdtemp(prefix="chronicle-test-")) / "chronicle-backup.db"
    with closing(sqlite3.connect(store.db_path)) as source, closing(sqlite3.connect(staged)) as target:
        source.backup(target)
    packed = gzip.compress(staged.read_bytes())
    restored = Path(folder) / "chronicle.db"
    restored.write_bytes(gzip.decompress(packed))
    return restored


class RestoreTests(unittest.TestCase):
    def test_a_backup_restored_into_another_folder_serves_the_same_reads_before_and_after_a_rebuild(self):
        ctx = make_ctx()
        sid = open_session(ctx, surface="code")

        def write(text: str, **args) -> str:
            return record_id(ok(ctx, "memory_record", session=sid, kind="fact", source="stated", text=text, **args))

        older = write("The deploy pipeline goes out at noon on weekdays")
        write("The deploy pipeline goes out at nine on weekdays", supersedes=older)
        write("The budget for the new servers is approved")
        ok(ctx, "journal_write", session=sid, kind="checkpoint", text="Done: the deploy pipeline is green")
        ok(ctx, "journal_write", session=sid, kind="handoff", text="Next: go over the budget for the new servers",
           subject="chronicle", **{"for": "code"})

        folder = temp_store_path()
        copy = Store(backup_and_restore(ctx.store, folder))
        copy_ctx = ToolContext(store=copy, engine=RankerEngine(copy), config=make_config(folder), surface_hint="chat")
        for tool, args in (("memory_recent", {}),
                           ("memory_search", {"query": "deploy pipeline", "explain": True}),
                           ("memory_search", {"query": "budget servers", "include_turns": True}),
                           ("journal_read", {"subject": "chronicle", "kinds": ["checkpoint", "handoff"]})):
            with self.subTest(tool=tool, args=args):
                self.assertEqual(strip_trailer(ok(copy_ctx, tool, session=sid, **args)),
                                 strip_trailer(ok(ctx, tool, session=sid, **args)))

        self.assertEqual(run_rebuild(folder), (0, "indexes rebuilt\n"))
        rebuilt = Store(copy.db_path)
        rebuilt_ctx = ToolContext(store=rebuilt, engine=RankerEngine(rebuilt), config=make_config(folder),
                                  surface_hint="chat")
        for query in ("deploy pipeline", "money for hardware", "when does the deploy pipeline go out"):
            with self.subTest(query=query):
                self.assertEqual(strip_trailer(ok(rebuilt_ctx, "memory_search", session=sid, query=query, explain=True)),
                                 strip_trailer(ok(ctx, "memory_search", session=sid, query=query, explain=True)))


if __name__ == "__main__":
    unittest.main()
