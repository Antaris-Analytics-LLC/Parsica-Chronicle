"""The start is one transaction: cut short anywhere, by an error or by the process killed, it
leaves the store exactly as it was, and the next start finishes it. Each test cuts a start at a statement it sends
(cut_short.py): by an error raised in its place, or by the process killed there. The store's file must then be byte
for byte as it was, and what SQLite reads in it the same: a killed start leaves a write-ahead log holding only what it
never committed, which SQLite throws away. And the next start must end exactly where a start never cut short ends,
on the same clock. The stores are main's own at their layout (helpers.rewind), each holding something for every move
from there to do. Temporary folders only; no model is called.
"""

import hashlib
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import cut_short
from cut_short import CutShort, cutting, frozen
from parsica_chronicle import catalog
from parsica_chronicle.store import SCHEMA_VERSION, Store, StoreError

from helpers import make_ctx, db_path_of, open_session, rewind

TESTS = Path(__file__).resolve().parent
LONG = "Long enough to be cut into passages. " * 50                          # over 1,500 characters


def made(layout: int, *, board: bool = False) -> Path:
    """A store at main's *layout* with something for every move from there to do: records and entries that name a
    record written before them (uses, layout 9), a pinned record (pins on record, 22), entries over 1,500 characters
    (passages), ingest jobs, one finished and one whose stretch the background work wrote (receipts, 17), a turn, and
    every entry still to be tagged and given its session's project. With *board*, the board too: a decision stored as
    interim, the word before in progress, and a task with a change on record (the board's new shape, 19). The search
    index's secure delete is not set yet, as in a store from before it was."""
    ctx = make_ctx()
    store = ctx.store
    sid = open_session(ctx)
    first = store.insert_record(kind="fact", text="The retry cap is 10.", text_norm="the retry cap is 10",
                                source="stated", session=sid, created_at="2026-01-05T09:00:00.000000Z")
    store.insert_record(kind="decision", text=f"Raised from {first} once.", text_norm=f"raised from {first} once.",
                        source="stated", session=sid, pinned=True, created_at="2026-01-05T09:05:00.000000Z")
    store.insert_record(kind="fact", text=LONG, text_norm=LONG.lower(), source="inferred", session=sid,
                        tags=["auto"], refs=[f"turns:{sid}#5-8"], model="claude-haiku-4-5", model_from="background",
                        created_at="2026-01-05T09:06:00.000000Z")
    store.insert_journal(kind="note", text=f"See {first}. " + LONG, session=sid,
                         created_at="2026-01-05T09:09:00.000000Z")
    store.insert_journal(kind="checkpoint", text="Done: the retry cap.", session=sid, tags=["chronicle"],
                         created_at="2026-01-05T09:10:00.000000Z")
    store.insert_turn(sid, 1, "What is the retry cap?", "Ten.", created_at="2026-01-05T09:01:00.000000Z")
    if board:
        asked = {"quote": "Track the retry cap.", "session": sid, "surface": "chat"}
        decision = store.board_add(item_type="decision", name="The retry cap", status="open", description="",
                                   subject="chronicle", change=asked)["id"]
        store.board_add(item_type="task", name="Raise the cap", status="open", description="", subject="chronicle",
                        change=asked)
    path = db_path_of(ctx)
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("INSERT INTO jobs (kind, target, state, created_at, done_at) VALUES"
                     f" ('ingest', '{sid}:1-4', 'done', '2026-01-05T09:02:00.000000Z', '2026-01-05T09:03:00.000000Z'),"
                     f" ('ingest', '{sid}:5-8', 'running', '2026-01-05T09:04:00.000000Z', NULL)")
    rewind(path, layout)
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        for index in ("turns_fts", "turns_archive_fts"):
            conn.execute(f"DELETE FROM {index}_config WHERE k = 'secure-delete'")
        if board:
            conn.execute("UPDATE board_items SET status = 'interim' WHERE id = ?", (decision,))
    return path


def copy_of(path: Path | None) -> Path:
    """A copy of the store at *path* in a folder of its own; with None, a store not made yet."""
    fresh = Path(tempfile.mkdtemp(prefix="chronicle-test-")) / "chronicle.db"
    if path is not None:
        shutil.copyfile(path, fresh)
    return fresh


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def content(path: Path) -> list[str]:
    """Everything SQLite reads in the store, objects and rows, on a read-only connection that writes nothing."""
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None)) as conn:
        return list(conn.iterdump())


def started(path: Path) -> list[str]:
    """The store after a start never cut short, on the stopped clock."""
    with frozen():
        Store(path)
    return content(path)


def short(sql: str) -> str:
    return " ".join(sql.split())[:90]


class Case(unittest.TestCase):
    """A store at main's *layout*, as it was, and as a start never cut short leaves it: what every start cut short
    must end as once the next start has run. With no layout, a store not made yet."""

    layout: int | None = 1
    board = False
    _made: dict = {}

    @classmethod
    def setUpClass(cls):
        key = (cls.layout, cls.board)
        if key not in Case._made:
            Case._made[key] = None if cls.layout is None else made(cls.layout, board=cls.board)
        cls.before = Case._made[key]
        cls.before_hash = None if cls.before is None else file_hash(cls.before)
        cls.before_content = None if cls.before is None else content(cls.before)
        sample = copy_of(cls.before)
        with frozen(), cutting(sample) as sent:
            Store(sample)
        cls.sent = list(sent)
        cls.after_content = content(sample)
        # The end of every move: each layout line (its move's own work done, the line not yet written), and the
        # commit, where the start ends. A new store's start has no moves: each of its statements is one.
        cls.moves = [at for at, sql in enumerate(cls.sent, 1)
                     if cls.before is None or sql.startswith("UPDATE meta SET value = ") or sql == "COMMIT"]

    def assert_as_it_was(self, path: Path) -> None:
        """Byte for byte as it was, and the same as SQLite reads it; a store not made yet is still new: nothing in
        its catalog, so the next start makes it from nothing."""
        if self.before is None:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                self.assertEqual(catalog.read(conn), {})
            return
        self.assertEqual(file_hash(path), self.before_hash)
        self.assertEqual(content(path), self.before_content)

    def assert_next_start_finishes(self, path: Path) -> None:
        self.assertEqual(started(path), self.after_content)
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            self.assertEqual(catalog.read(conn), Store.catalog_now())
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0],
                             str(SCHEMA_VERSION))

    def cut_by_an_error(self, at: int, how: str = "error", raised=CutShort) -> Path:
        path = copy_of(self.before)
        with frozen(), cutting(path, at, how):
            with self.assertRaises(raised) as cut:
                Store(path)
        self.last_error = cut.exception
        return path

    def cut_by_kills(self, points) -> list[tuple[int, Path, int, str]]:
        """The start cut short by its process killed at each of *points*, four processes at a time: each point with
        the store its start left, and how the process ended."""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(TESTS.parent / "src"), str(TESTS)])}
        points, ended = list(points), []
        for first in range(0, len(points), 4):
            running = []
            for at in points[first:first + 4]:
                path = copy_of(self.before)
                running.append((at, path, subprocess.Popen(
                    [sys.executable, "-B", str(TESTS / "cut_short.py"), str(path), str(at)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)))
            for at, path, child in running:
                _out, err = child.communicate(timeout=120)
                ended.append((at, path, child.returncode, err))
        return ended

    def assert_killed(self, returncode: int, err: str) -> None:
        if hasattr(cut_short.signal, "SIGKILL"):
            self.assertEqual(returncode, -cut_short.KILL, err)
        else:                                               # TerminateProcess: any code but a Python ending's
            self.assertNotIn(returncode, (0, 1, cut_short.NOT_REACHED), err)


class Sweeps:
    """Every cut, for the store a case gives."""

    def test_cut_short_by_an_error_at_every_statement_leaves_the_store_as_it_was(self):
        for at, sql in enumerate(self.sent, 1):
            with self.subTest(at=at, statement=short(sql)):
                path = self.cut_by_an_error(at)
                self.assert_as_it_was(path)
                if at in self.moves:
                    self.assert_next_start_finishes(path)

    def test_cut_short_by_a_kill_at_every_move_leaves_the_store_as_it_was_and_the_next_start_finishes(self):
        for at, path, returncode, err in self.cut_by_kills(self.moves):
            with self.subTest(at=at, statement=short(self.sent[at - 1])):
                self.assert_killed(returncode, err)
                self.assert_as_it_was(path)
                self.assert_next_start_finishes(path)


class FromLayout1Tests(Sweeps, Case):
    """The oldest store there is, layout 1, through every move to this build's: the six moves that opened
    transactions of their own (9, 11, 16, 17, 19 and 22) among them, and all the start does after them."""

    layout = 1

    def test_the_start_sends_one_transaction_with_foreign_keys_off_before_it(self):
        begin = self.sent.index("BEGIN IMMEDIATE")
        self.assertEqual(self.sent[begin - 1], "PRAGMA foreign_keys=OFF")
        self.assertEqual(self.sent[-1], "COMMIT")
        self.assertEqual([sql for sql in self.sent if sql in ("BEGIN IMMEDIATE", "COMMIT", "ROLLBACK")],
                         ["BEGIN IMMEDIATE", "COMMIT"])
        self.assertEqual(len(self.moves), SCHEMA_VERSION - self.layout + 1)

    def test_an_error_sqlite_rolls_the_start_back_on_is_the_error_raised(self):
        """SQLite rolls a transaction back by itself after some errors, a full disk or an I/O error among them. The
        start then raises that error, not the failed rollback's, and leaves the store as it was. At the end of each
        move that opened a transaction of its own before, the cut does what SQLite does on a full disk."""
        own = [f"UPDATE meta SET value = '{layout}' WHERE key = 'schema_version'" for layout in (9, 11, 16, 17, 19, 22)]
        for at in [at for at, sql in enumerate(self.sent, 1) if sql in own]:
            with self.subTest(at=at, statement=short(self.sent[at - 1])):
                path = self.cut_by_an_error(at, "full", sqlite3.OperationalError)
                self.assertEqual(str(self.last_error), cut_short.FULL)
                self.assert_as_it_was(path)
                self.assert_next_start_finishes(path)

    def test_the_search_indexs_setting_never_lets_the_start_go_on_outside_its_transaction(self):
        """An older SQLite refuses the secure delete setting, and the start goes on without it. An error that also
        rolled the start's transaction back, a full disk here, is the start's: going on would write the rest of it
        on its own."""
        [at] = [at for at, sql in enumerate(self.sent, 1) if sql.startswith("INSERT INTO turns_fts(")]
        path = self.cut_by_an_error(at, "full", sqlite3.OperationalError)
        self.assertEqual(str(self.last_error), cut_short.FULL)
        self.assert_as_it_was(path)
        self.assert_next_start_finishes(path)


class FromLayout18Tests(Sweeps, Case):
    """Layout 18 with items on the board: the move that makes the board's items table again (19), with foreign
    keys off and the keys checked before the start commits."""

    layout = 18
    board = True

    def test_a_board_move_stopped_by_a_change_with_no_item_leaves_the_store_as_it_was(self):
        path = copy_of(self.before)
        with closing(sqlite3.connect(path, isolation_level=None)) as conn:
            conn.execute("INSERT INTO board_changes (item, at, what, before, after, quote, session, surface)"
                         " VALUES ('t-99', '2026-11-25T10:00:00Z', 'status', 'open', 'done', 'close it', 's_before',"
                         " 'chat')")
        stray = file_hash(path), content(path)
        with self.assertRaises(StoreError) as stopped:
            Store(path)
        self.assertIn("the board's changes or links no longer match its items; nothing was changed",
                      str(stopped.exception))
        self.assertEqual((file_hash(path), content(path)), stray)


class NewStoreTests(Sweeps, Case):
    """A store's first start: cut short anywhere, the store is new again, and the next start makes it whole."""

    layout = None


if __name__ == "__main__":
    unittest.main()
