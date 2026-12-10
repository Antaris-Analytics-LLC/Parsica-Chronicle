"""The whole-catalog start check (catalog.py): a store opens only if every table, index, trigger and view is one
its layout has, and nothing else. Each layout's catalog is main's own, as main's code made it (catalog_history). A
store that is not is refused before anything is written: the file byte for byte as it was. Temporary folders only;
no model is called.
"""

import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import catalog_history
from parsica_chronicle import catalog
from parsica_chronicle import store as store_module
from parsica_chronicle.store import SCHEMA_VERSION, Store, StoreError

from helpers import HOST, TOKEN, bare_env, db_path_of, make_ctx, ok, open_session, rewind, store_at


def new_path() -> Path:
    return Path(tempfile.mkdtemp(prefix="chronicle-test-")) / "chronicle.db"


def history_at(layout):
    """Main's catalog at *layout* as catalog.read gives a store's: by type and name, its table and its shape."""
    return {(kind, name.lower()): (table.lower(), catalog.shape(kind, None if index is None else
                                                                  catalog_history.STATEMENTS[index]))
            for kind, name, table, index in catalog_history.LAYOUTS[layout]
            if not catalog.sqlites_own(kind, name, None if index is None else catalog_history.STATEMENTS[index])}


def catalog_of(path):
    conn = sqlite3.connect(path)
    try:
        return catalog.read(conn), conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    finally:
        conn.close()


def says_nothing_of_sqlites(test, error):
    """A refusal prints Chronicle's words alone: no error of SQLite's chained to it, which Python would print above
    them, with names SQLite quotes from the store."""
    test.assertIsNone(error.__cause__)
    test.assertTrue(error.__context__ is None or error.__suppress_context__, repr(error.__context__))


class AccountTests(unittest.TestCase):
    def test_every_layouts_catalog_is_mains_own(self):
        """catalog.py's account of the layouts (this build's catalog, its history undone) is the catalog main's own
        code made at each of them, from the first to the newest main has made, every one. A layout this build adds is
        this build's own catalog until it is on main and written down in catalog_history: one layout at most."""
        now = Store.catalog_now()
        newest = max(catalog_history.LAYOUTS)
        self.assertEqual(sorted(catalog_history.LAYOUTS), list(range(1, newest + 1)))
        self.assertIn(newest, (SCHEMA_VERSION - 1, SCHEMA_VERSION))
        for layout in catalog_history.LAYOUTS:
            with self.subTest(layout=layout):
                self.assertEqual(catalog.at(layout, now), history_at(layout))
        self.assertEqual(catalog.at(SCHEMA_VERSION, now), now)

    def test_a_shape_sets_comments_spacing_and_the_order_of_columns_aside(self):
        added = catalog.shape("table", "CREATE TABLE t (a INTEGER, b TEXT -- a note, with (a comma)\n)")
        made = catalog.shape("table", 'CREATE TABLE "t"(b TEXT,\n  a   INTEGER)')
        self.assertEqual(added, made)
        self.assertNotEqual(catalog.shape("table", "CREATE TABLE t (a INTEGER, b TEXT CHECK (b IN ('x','y')))"),
                            catalog.shape("table", "CREATE TABLE t (a INTEGER, b TEXT CHECK (b IN ('x')))"))
        self.assertEqual(catalog.shape("trigger", "CREATE TRIGGER t AFTER INSERT ON r BEGIN\n  SELECT 1; END"),
                         catalog.shape("trigger", "CREATE TRIGGER t AFTER INSERT ON r BEGIN SELECT 1; END"))


class OpenTests(unittest.TestCase):
    def test_a_store_main_made_at_each_layout_opens_and_ends_at_this_builds_catalog(self):
        now = Store.catalog_now()
        for layout in range(1, SCHEMA_VERSION + 1):
            with self.subTest(layout=layout):
                path = new_path()
                store_at(path, layout)
                Store(path)
                self.assertEqual(catalog_of(path), (now, (str(SCHEMA_VERSION),)))

    def test_a_new_store_is_made_in_one_transaction(self):
        """A first start cut short leaves the store empty, and new again, never half made: a store half made
        would hold less than its layout has, and be refused."""
        path = new_path()
        with mock.patch.object(store_module, "POST_MIGRATION_SCHEMA", store_module.POST_MIGRATION_SCHEMA
                               + "\nINSERT INTO no_such_table VALUES (1);\n"):
            with self.assertRaises(sqlite3.OperationalError):
                Store(path)
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0], 0)
        conn.close()
        Store(path)
        self.assertEqual(catalog_of(path), (Store.catalog_now(), (str(SCHEMA_VERSION),)))

    def test_a_store_with_no_layout_line_and_this_builds_whole_catalog_opens(self):
        path = new_path()
        Store(path)
        conn = sqlite3.connect(path)
        conn.execute("DELETE FROM meta WHERE key = 'schema_version'")
        conn.commit()
        conn.close()
        Store(path)
        self.assertEqual(catalog_of(path)[1], (str(SCHEMA_VERSION),))

    def test_the_index_builds_before_18_make_again_is_let_through_and_dropped(self):
        """A build from before layout 18 pointed at a newer store makes records_text_norm again before it refuses the
        store, and every start since 18 drops it: exactly as those builds make it, it may be there at any layout."""
        path = new_path()
        Store(path)
        conn = sqlite3.connect(path)
        conn.execute("CREATE UNIQUE INDEX records_text_norm ON records(text_norm)")
        conn.commit()
        conn.close()
        Store(path)
        self.assertNotIn(("index", "records_text_norm"), catalog_of(path)[0])


class RefusalTests(unittest.TestCase):
    def store(self, layout=SCHEMA_VERSION):
        """A store with a record and a note in it, at *layout* exactly as main's code made it."""
        ctx = make_ctx()
        sid = open_session(ctx)
        ok(ctx, "memory_record", session=sid, kind="fact", source="stated", text="The harbor lantern is lit at dusk.")
        ok(ctx, "journal_write", session=sid, kind="note", text="A note kept as it was.", **{"for": "all"})
        path = db_path_of(ctx)
        if layout != SCHEMA_VERSION:
            rewind(path, layout)
        return path

    def change(self, path, *statements):
        conn = sqlite3.connect(path)
        try:
            for statement in statements:
                conn.execute(statement)
            conn.commit()
        finally:
            conn.close()

    def assert_refused_untouched(self, path, words):
        before = Path(path).read_bytes()
        with self.assertRaises(StoreError) as caught:
            Store(path)
        self.assertIn(words, str(caught.exception))
        self.assertIn("refusing to open it", str(caught.exception))
        says_nothing_of_sqlites(self, caught.exception)
        self.assertEqual(Path(path).read_bytes(), before)
        log = Path(str(path) + "-wal")
        self.assertEqual(log.stat().st_size if log.exists() else 0, 0)

    # Three stray triggers that checking the records table alone let through: each opened, and did its harm at
    # the first write.
    def test_a_stray_trigger_with_a_records_name_that_deletes_the_records_is_refused(self):
        path = self.store()
        self.change(path, "CREATE TRIGGER records_created AFTER INSERT ON journal BEGIN DELETE FROM records; END")
        self.assert_refused_untouched(
            path, f"the store holds the trigger records_created, which layout {SCHEMA_VERSION} does not have")

    def test_a_stray_trigger_that_empties_the_search_index_is_refused(self):
        path = self.store()
        self.change(path, "CREATE TRIGGER journal_tidy AFTER INSERT ON journal BEGIN "
                          "INSERT INTO records_fts(records_fts) VALUES ('delete-all'); END")
        self.assert_refused_untouched(
            path, f"the store holds the trigger journal_tidy, which layout {SCHEMA_VERSION} does not have")

    def test_a_stray_trigger_that_deletes_older_journal_entries_is_refused(self):
        path = self.store()
        self.change(path, "CREATE TRIGGER journal_trim AFTER INSERT ON journal BEGIN "
                          "DELETE FROM journal WHERE jid < new.jid; END")
        self.assert_refused_untouched(
            path, f"the store holds the trigger journal_trim, which layout {SCHEMA_VERSION} does not have")

    def test_a_table_an_index_or_a_view_its_layout_does_not_have_is_refused(self):
        for statement, words in (
                ("CREATE TABLE extra (x TEXT)", "the store holds the table extra"),
                ("CREATE INDEX journal_extra ON journal(text)", "the store holds the index journal_extra"),
                ("CREATE VIEW everything AS SELECT * FROM records", "the store holds the view everything")):
            with self.subTest(statement=statement):
                path = self.store()
                self.change(path, statement)
                self.assert_refused_untouched(path, words)

    def test_a_trigger_changed_or_on_another_table_is_refused(self):
        path = self.store()
        self.change(path, "DROP TRIGGER records_ai",
                    "CREATE TRIGGER records_ai AFTER INSERT ON records BEGIN DELETE FROM journal; END")
        self.assert_refused_untouched(path, f"the trigger records_ai is not as layout {SCHEMA_VERSION} has it")
        path = self.store()
        self.change(path, "DROP TRIGGER records_ai",
                    "CREATE TRIGGER records_ai AFTER INSERT ON journal BEGIN SELECT 1; END")
        self.assert_refused_untouched(
            path, f"the trigger records_ai is on journal, where layout {SCHEMA_VERSION} has it on records")

    def test_an_object_its_layout_has_that_is_missing_is_refused_at_every_layout(self):
        path = self.store()
        self.change(path, "DROP TRIGGER journal_ai")
        self.assert_refused_untouched(
            path, f"the store lacks the trigger journal_ai, which layout {SCHEMA_VERSION} has")
        path = self.store(10)
        self.change(path, "DROP INDEX journal_kind_created")
        self.assert_refused_untouched(path, "the store lacks the index journal_kind_created, which layout 10 has")

    def test_a_table_of_another_shape_is_refused(self):
        path = self.store(15)
        self.change(path, "ALTER TABLE records ADD COLUMN extra TEXT")
        self.assert_refused_untouched(path, "the table records is not as layout 15 has it")

    def test_an_object_of_a_later_layout_at_an_older_one_is_refused(self):
        path = self.store(20)
        sql = next(catalog_history.STATEMENTS[index] for kind, name, _table, index in catalog_history.LAYOUTS[21]
                   if (kind, name) == ("table", "turn_readings"))
        self.change(path, sql)
        self.assert_refused_untouched(path, "the store holds the table turn_readings, which layout 20 does not have")

    def test_another_products_store_is_refused_whatever_its_layout_line_says(self):
        """Another product's layout numbers part from Chronicle's after 7: a fresh store of its main names a layout
        whose catalog in Chronicle is another. Refused, where Chronicle used to move such a store on to its newest
        layout without the records' use_count and last_used."""
        layout, rows = catalog_history.OTHER_PRODUCT
        path = new_path()
        conn = sqlite3.connect(path)
        for kind, name, _table, index in sorted(rows, key=lambda row: ({"table": 0, "index": 1, "trigger": 2,
                                                                         "view": 3}[row[0]],
                                                                        0 if row[3] is not None and "VIRTUAL" in
                                                                        catalog_history.STATEMENTS[row[3]][:30] else 1)):
            if index is None or catalog.sqlites_own(kind, name, catalog_history.STATEMENTS[index]):
                continue
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone():
                conn.execute(catalog_history.STATEMENTS[index])
        conn.execute("INSERT INTO meta(key, value) VALUES ('schema_version', ?)", (str(layout),))
        conn.commit()
        conn.close()
        self.assert_refused_untouched(path, f"which layout {layout} does not have")

    def test_a_layout_line_that_holds_no_layout_is_refused(self):
        for value in ("0", "twenty", "-3"):
            with self.subTest(value=value):
                path = self.store()
                self.change(path, f"UPDATE meta SET value = '{value}' WHERE key = 'schema_version'")
                self.assert_refused_untouched(path, "the store's layout line holds no layout")

    def test_a_store_with_no_meta_table_or_no_layout_line_and_part_of_a_catalog_is_refused(self):
        path = self.store()
        self.change(path, "DROP TABLE meta")
        self.assert_refused_untouched(path, "the store's meta table is missing")
        path = self.store()
        self.change(path, "DELETE FROM meta WHERE key = 'schema_version'", "DROP TABLE pin_refusals")
        # the table's index went with it, and is named first
        self.assert_refused_untouched(path, "the store lacks the index pin_refusals_at, which this build's layout has")

    def test_the_old_index_as_anything_else_is_refused(self):
        path = self.store()
        self.change(path, "CREATE INDEX records_text_norm ON records(text)")
        self.assert_refused_untouched(
            path, f"the store holds the index records_text_norm, which layout {SCHEMA_VERSION} does not have")

    def test_a_trigger_or_a_view_put_in_by_hand_under_a_name_sqlite_keeps_is_refused(self):
        """Every object whose name started with sqlite_ was once left out of the check, so
        a trigger put in by hand under such a name (SQLite refuses the name unless writable_schema is on) passed, the
        store opened, and the trigger ran at the next write. A view too. Only SQLite's own are left out now."""
        for kind, name, sql in (
                ("trigger", "sqlite_stat9",
                 "CREATE TRIGGER sqlite_stat9 AFTER INSERT ON meta BEGIN DELETE FROM journal; END"),
                ("view", "sqlite_records", "CREATE VIEW sqlite_records AS SELECT * FROM records"),
                ("table", "sqlite_stat5", "CREATE TABLE sqlite_stat5 (tbl TEXT)"),
                ("index", "sqlite_autoindex_journal_9", "CREATE INDEX sqlite_autoindex_journal_9 ON journal(kind)")):
            with self.subTest(kind=kind):
                path = self.store()
                self.change(path, "PRAGMA writable_schema=ON", sql)
                self.assert_refused_untouched(
                    path, f"the store holds the {kind} {name}, which layout {SCHEMA_VERSION} does not have")

    def test_a_trigger_or_a_view_under_a_name_sqlite_keeps_for_a_table_of_its_own_is_refused(self):
        """The five names SQLite keeps for tables of its own (sqlite_sequence, sqlite_stat1 to sqlite_stat4) are left to
        it as tables only. A trigger or a view under one, put in by hand, is refused: with "a table" taken out of that
        rule, every test passed."""
        for name in ("sqlite_sequence", "sqlite_stat1", "sqlite_stat2", "sqlite_stat3", "sqlite_stat4"):
            for kind, sql in (("trigger", f"CREATE TRIGGER {name} AFTER INSERT ON meta BEGIN DELETE FROM journal; END"),
                              ("view", f"CREATE VIEW {name} AS SELECT * FROM journal")):
                with self.subTest(kind=kind, name=name):
                    path = self.store()
                    self.change(path, "PRAGMA writable_schema=ON", sql)
                    self.assert_refused_untouched(path, f"the store holds the {kind} {name}, which layout "
                                                        f"{SCHEMA_VERSION} does not have")

    def test_a_catalog_sqlite_itself_cannot_read_is_refused_in_chronicles_words(self):
        """A catalog row put in by hand that calls itself a table under one of SQLite's own names, with a trigger or a
        view for its SQL. SQLite will not read such a catalog ("malformed database schema"), and that reached the caller
        as SQLite's own error. The start says it in its own words, without the name SQLite quotes from the store, and
        the file stays as it was."""
        for sql in ("CREATE TRIGGER sqlite_stat2 AFTER INSERT ON journal BEGIN DELETE FROM journal; END",
                    "CREATE VIEW sqlite_stat2 AS SELECT 1"):
            with self.subTest(sql=sql.split(" sqlite_stat2")[0]):
                path = self.store()
                self.change(path, "PRAGMA writable_schema=ON",
                            "INSERT INTO sqlite_master (type, name, tbl_name, rootpage, sql) "
                            f"VALUES ('table', 'sqlite_stat2', 'sqlite_stat2', 0, '{sql}')")
                self.assert_refused_untouched(path, "SQLite cannot read the store's catalog (SQLITE_CORRUPT)")

    def test_a_start_the_check_stops_shows_chronicles_words_and_nothing_of_sqlites(self):
        """Nothing in the service's start catches the StoreError, so Python printed what it was raised from above it,
        SQLite's own message with the name it quotes from the store. Raised from None, a start that stops shows
        Chronicle's words alone. Here the service's start as uvicorn makes it, importing parsica_chronicle.asgi, on a
        store whose catalog SQLite will not read."""
        path = self.store()
        self.change(path, "PRAGMA writable_schema=ON",
                    "INSERT INTO sqlite_master (type, name, tbl_name, rootpage, sql) "
                    "VALUES ('table', 'sqlite_stat2', 'sqlite_stat2', 0, 'CREATE VIEW sqlite_stat2 AS SELECT 1')")
        home = tempfile.mkdtemp(prefix="chronicle-test-home-")
        # A clean environment, with what every program on Windows starts with (bare_env): without SYSTEMROOT,
        # Python 3.12 there cannot import asyncio (WinError 10106), and the start failed before the check ran.
        env = bare_env(CHRONICLE_STORE_PATH=str(Path(path).parent), CHRONICLE_TOKENS=TOKEN, CHRONICLE_HOST=HOST,
                       HOME=home, USERPROFILE=home, PATH=os.environ.get("PATH", ""),
                       PYTHONPATH=os.pathsep.join(p for p in sys.path if p))
        start = subprocess.run([sys.executable, "-c", "import parsica_chronicle.asgi"], env=env, capture_output=True,
                               text=True, timeout=120)
        self.assertNotEqual(start.returncode, 0)
        self.assertIn("StoreError: SQLite cannot read the store's catalog (SQLITE_CORRUPT); refusing to open it",
                      start.stderr)
        for sqlites in ("malformed database schema", "sqlite_stat2", "DatabaseError", "direct cause",
                        "During handling"):
            self.assertNotIn(sqlites, start.stderr)

    def test_sqlites_own_tables_and_indexes_are_left_to_sqlite(self):
        """What SQLite makes by itself is SQLite's: the statistics ANALYZE keeps, and the indexes a UNIQUE or PRIMARY KEY
        makes, which have no SQL. A store holding them opens."""
        path = self.store()
        self.change(path, "ANALYZE")
        conn = sqlite3.connect(path)
        made = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'sqlite_%'")}
        conn.close()
        self.assertIn("sqlite_stat1", made)
        self.assertTrue(any(name.startswith("sqlite_autoindex_") for name in made))
        self.assertEqual(catalog_of(Store(path).db_path), (Store.catalog_now(), (str(SCHEMA_VERSION),)))

    def test_a_tables_tail_and_a_full_text_tables_options_are_held_too(self):
        """What follows a table's closing parenthesis (WITHOUT ROWID, STRICT) and a full-text
        table's options, not only its columns, are part of what it is known by."""
        # Each the same as the store's own but for that one thing: its columns and constraints, or its columns.
        cases = (("a table's tail", ("DROP TABLE import_seen", "CREATE TABLE import_seen (origin_file TEXT NOT NULL, "
                                     "origin_line INTEGER NOT NULL, record_id TEXT NOT NULL, seen_at TEXT NOT NULL, "
                                     "PRIMARY KEY (origin_file, origin_line)) WITHOUT ROWID"),
                  f"the table import_seen is not as layout {SCHEMA_VERSION} has it"),
                 ("a full-text table's options", ("DROP TABLE records_fts",
                                                  "CREATE VIRTUAL TABLE records_fts USING fts5(\n"
                                                  "    text, gist, keywords, search_queries, tags, subject,\n"
                                                  "    content='records', content_rowid='rid', tokenize='unicode61'\n)"),
                  f"the table records_fts is not as layout {SCHEMA_VERSION} has it"))
        for name, statements, words in cases:
            with self.subTest(name):
                path = self.store()
                self.change(path, *statements)
                self.assert_refused_untouched(path, words)


# A writer that dies at once, before it closes: what it committed stays in the write-ahead log alone (no checkpoint
# folds it into the file), and a transaction too big for its cache, cut short, leaves a hot rollback journal beside a
# file it had begun to write. Plain SQLite, in a process of its own, ended by its own os._exit.
DIES_AFTER_ITS_COMMIT = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1], isolation_level=None)
conn.execute("PRAGMA wal_autocheckpoint=0")
conn.execute("CREATE TRIGGER journal_tidy AFTER INSERT ON journal BEGIN DELETE FROM journal; END")
os._exit(0)
"""
DIES_IN_ITS_TRANSACTION = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1], isolation_level=None)
assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
conn.execute("PRAGMA cache_size=2")              # a small cache spills: the journal is synced, the file written
conn.execute("BEGIN IMMEDIATE")
conn.execute("CREATE TABLE half_made (x)")
conn.executemany("INSERT INTO half_made VALUES (?)", [("x" * 200,)] * 2000)
os._exit(0)
"""


# A writer still at work: its transaction too big for its cache, so the file is written and the store held, its
# journal beside it, live. It says "holding", then holds until the test is done with it, and rolls back.
WRITES_AND_HOLDS = """
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1], isolation_level=None)
assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
conn.execute("PRAGMA cache_size=2")
conn.execute("BEGIN IMMEDIATE")
conn.execute("CREATE TABLE half_made (x)")
conn.executemany("INSERT INTO half_made VALUES (?)", [("x" * 200,)] * 2000)
print("holding", flush=True)
sys.stdin.read()
conn.execute("ROLLBACK")
conn.close()
"""


class UntouchedTests(unittest.TestCase):
    """The check reads on a connection that cannot write. Taken out, the suite stayed
    green; these hold it. A refused store and the files beside it stay byte for byte as they were."""

    def store(self):
        ctx = make_ctx()
        ok(ctx, "memory_record", session=open_session(ctx), kind="fact", source="stated",
           text="The harbor lantern is lit at dusk.")
        return db_path_of(ctx)

    def die(self, script, path):
        run = subprocess.run([sys.executable, "-c", script, str(path)], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_a_trigger_only_in_the_write_ahead_log_is_refused_and_neither_file_changes(self):
        path = self.store()
        self.die(DIES_AFTER_ITS_COMMIT, path)
        log = Path(str(path) + "-wal")
        before = (Path(path).read_bytes(), log.read_bytes())
        self.assertNotIn(b"journal_tidy", before[0])               # in the log alone
        self.assertIn(b"journal_tidy", before[1])
        with self.assertRaises(StoreError) as caught:
            Store(path)
        self.assertIn("the store holds the trigger journal_tidy", str(caught.exception))
        self.assertEqual((Path(path).read_bytes(), log.read_bytes()), before)   # nothing folded in, nothing rolled

    def test_a_store_a_writer_still_holds_is_said_locked_not_hot(self):
        """A writer still at work has its journal beside the store, live, not hot. The start says what SQLite says, that
        the store is locked, and never takes the live journal for a hot one: with "a journal file beside the store" put
        back as a sign of one, every test passed. The check waits for the writer as long as it always has, five seconds,
        before it says so."""
        path = self.store()
        writer = subprocess.Popen([sys.executable, "-c", WRITES_AND_HOLDS, str(path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertEqual(writer.stdout.readline().strip(), "holding")
            self.assertTrue(Path(str(path) + "-journal").exists())
            started = time.monotonic()
            with self.assertRaises(sqlite3.OperationalError) as caught:
                Store(path)
            waited = time.monotonic() - started
            self.assertIn("locked", str(caught.exception))
            self.assertGreaterEqual(waited, 4.5)                    # docs/local-details.md's five seconds, no fewer
            self.assertLess(waited, 15)                             # nor many more
        finally:
            _out, err = writer.communicate(input="", timeout=60)
        self.assertEqual(writer.returncode, 0, err)

    def test_a_writer_that_lets_go_within_five_seconds_is_waited_for_and_the_store_opens(self):
        """No test held the five seconds docs/local-details.md gives before this one: with the check's wait at
        nothing, every test passed. A writer still at work that lets go a second and a half on is waited for, and the
        store opens; the test above holds the other side, a writer that never does."""
        path = self.store()
        writer = subprocess.Popen([sys.executable, "-c", WRITES_AND_HOLDS, str(path)], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        letting_go = threading.Timer(1.5, writer.stdin.close)       # its write rolled back, its lock let go
        try:
            self.assertEqual(writer.stdout.readline().strip(), "holding")
            started = time.monotonic()
            letting_go.start()
            store = Store(path)
            waited = time.monotonic() - started
        finally:
            letting_go.cancel()
            if not writer.stdin.closed:
                writer.stdin.close()
            writer.wait(timeout=60)
            err = writer.stderr.read()
            writer.stdout.close()
            writer.stderr.close()
        self.assertEqual(writer.returncode, 0, err)
        self.assertGreaterEqual(waited, 1.4)
        self.assertEqual(catalog_of(store.db_path)[0], Store.catalog_now())    # opened, the writer's table gone

    def test_a_hot_journal_is_refused_and_neither_the_file_nor_the_journal_changes(self):
        path = self.store()
        self.die(DIES_IN_ITS_TRANSACTION, path)
        journal = Path(str(path) + "-journal")
        self.assertTrue(journal.exists())
        before = (Path(path).read_bytes(), journal.read_bytes())
        with self.assertRaises(StoreError) as caught:
            Store(path)
        self.assertIn("a hot journal", str(caught.exception))
        says_nothing_of_sqlites(self, caught.exception)
        self.assertEqual((Path(path).read_bytes(), journal.read_bytes()), before)   # not rolled back, not opened


if __name__ == "__main__":
    unittest.main()
