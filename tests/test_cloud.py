"""Chronicle in a person's own cloud account: the container's start (cloud.py), the copies a service makes and puts
back wherever it runs (backup.py), the copy it hands to a caller over the network (GET /backup), and the deploy
files a hosting service reads (Dockerfile, render.yaml, deploy/requirements.txt, .dockerignore).

Stores are temporary folders only, and nothing here reaches the network: the service is asked in memory, and the
container's account and hosting service are stand-ins. One class runs the real server in child processes on this
computer's own loopback address, 127.0.0.1, to see how it ends when it is asked to stop; nothing leaves the computer.
The container itself is built and run by tools/container_check.py, in the "container" workflow.
"""

import base64
import errno
import hashlib
import io
import json
import logging
import os
import re
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import app as app_module
from parsica_chronicle import backup, bridge, cloud, extras, local, oauth
from parsica_chronicle.__main__ import main
from parsica_chronicle.app import LocalMode, create_app
from parsica_chronicle.config import ConfigError, load
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import SCHEMA_VERSION, Store

from helpers import TOKEN, bare_env, make_config, owner_only, rewind, temp_store_path

try:
    import resource                         # POSIX only: the limit on a file's size that stands in for a full disk
except ImportError:
    resource = None

ROOT = Path(__file__).resolve().parent.parent
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RENDER_HOST = "chronicle-x1y2.onrender.com"
NOON = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)

logging.getLogger("parsica_chronicle.cloud").addHandler(logging.NullHandler())
logging.getLogger("parsica_chronicle.cloud").propagate = False
logging.getLogger("parsica_chronicle.app").addHandler(logging.NullHandler())


def a_store(*texts: str) -> Path:
    """A store in a temporary folder, holding a record for each text. Returns the folder."""
    folder = Path(temp_store_path())
    store = Store(folder / backup.STORE_FILE)
    for text in texts:
        store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated")
    return folder


def texts(database: Path) -> list[str]:
    with closing(sqlite3.connect(database)) as conn:
        return [text for (text,) in conn.execute("SELECT text FROM records ORDER BY rowid")]


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def to_layout_22(folder: Path) -> None:
    """Make a store as layout 22 left it, main's own, exactly (helpers.rewind). Its next start moves it."""
    rewind(folder / backup.STORE_FILE, 22)


def set_layout(database: Path, layout: int) -> None:
    with closing(sqlite3.connect(database)) as conn:
        conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(layout),))
        conn.commit()


def working_files(folder: Path) -> list[str]:
    where = backup.folder(folder)
    return sorted(path.name for path in where.iterdir() if path.name.startswith(".")) if where.is_dir() else []


def quick_check(database: Path) -> str:
    """SQLite's own check of a file: "ok", or what is wrong with it."""
    try:
        with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            return "\n".join(str(row[0]) for row in conn.execute("PRAGMA quick_check"))
    except sqlite3.DatabaseError as exc:
        return str(exc)


def damage(database: Path) -> None:
    """Break the first page of the records table and nothing else: the layout number still reads, and SQLite's
    own check fails."""
    with closing(sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        page = conn.execute("PRAGMA page_size").fetchone()[0]
        root = conn.execute("SELECT rootpage FROM sqlite_master WHERE type = 'table' AND name = 'records'").fetchone()[0]
    with open(database, "r+b") as handle:
        handle.seek((root - 1) * page)
        handle.write(b"\xff" * 16)


# ---------------------------------------------------------------------- the two settings

class SettingsTests(unittest.TestCase):
    def test_a_service_makes_no_copies_by_itself_unless_it_is_told_to(self):
        self.assertEqual(make_config().backups, "manual")
        for value in ("rolling", "all", "manual", " Rolling "):
            self.assertEqual(make_config(CHRONICLE_BACKUPS=value).backups, value.strip().lower())
        with self.assertRaises(ConfigError) as caught:
            make_config(CHRONICLE_BACKUPS="hourly")
        self.assertIn("CHRONICLE_BACKUPS must be one of rolling, all, manual", str(caught.exception))

    def test_the_copy_before_an_update_is_on_unless_it_is_switched_off(self):
        self.assertTrue(make_config().copy_before_update)
        self.assertTrue(make_config(CHRONICLE_COPY_BEFORE_UPDATE="").copy_before_update)
        self.assertTrue(make_config(CHRONICLE_COPY_BEFORE_UPDATE="on").copy_before_update)
        self.assertFalse(make_config(CHRONICLE_COPY_BEFORE_UPDATE="off").copy_before_update)
        with self.assertRaises(ConfigError):
            make_config(CHRONICLE_COPY_BEFORE_UPDATE="later")


# ---------------------------------------------------------------------- a copy before a layout change

class CopyBeforeLayoutChangeTests(unittest.TestCase):
    def test_a_store_written_by_the_service_tells_its_layout_without_being_changed(self):
        folder = a_store("The cart totals in cents")
        database = folder / backup.STORE_FILE
        before = digest(database)
        self.assertEqual(backup.layout_of(database), SCHEMA_VERSION)
        self.assertEqual(digest(database), before)

    def test_the_next_start_of_newer_code_copies_the_store_first_then_moves_it(self):
        folder = a_store("The cart totals in cents", "Billing retries twice")
        to_layout_22(folder)
        app = create_app(make_config(str(folder)))
        [made] = backup.before_copies(folder)
        self.assertRegex(made.name, rf"^chronicle-\d{{4}}-\d{{2}}-\d{{2}}T\d{{6}}Z-before-layout-{SCHEMA_VERSION}\.db$")
        self.assertEqual(backup.layout_of(made), 22)                           # the store as it was
        self.assertEqual(texts(made), ["The cart totals in cents", "Billing retries twice"])
        if os.name == "nt":                                                    # a list of its own, its owner's
            self.assertTrue(owner_only(made))
        else:
            self.assertEqual(stat.S_IMODE(made.stat().st_mode), 0o600)
        self.assertEqual(app.state.store.meta_get("schema_version"), str(SCHEMA_VERSION))   # and then it moved
        create_app(make_config(str(folder)))                                   # nothing more to move: no copy
        self.assertEqual(backup.before_copies(folder), [made])

    def test_a_start_that_got_no_further_does_not_copy_the_same_store_twice(self):
        folder = a_store("The cart totals in cents")
        to_layout_22(folder)
        first = backup.copy_before_layout_change(folder, 23, NOON)
        again = backup.copy_before_layout_change(folder, 23, NOON.replace(hour=13))
        self.assertEqual(again, first)
        self.assertEqual(backup.before_copies(folder), [first])
        self.assertEqual(working_files(folder), [])

    def test_a_copy_made_of_another_store_is_never_used_for_this_one(self):
        folder = a_store("The cart totals in cents")
        to_layout_22(folder)
        first = backup.copy_before_layout_change(folder, SCHEMA_VERSION, NOON)
        other = a_store("Billing retries twice")                               # another store, the same layout
        to_layout_22(other)
        backup.ask_restore(folder, str(backup.make(other, backup.asked_name(NOON))), SCHEMA_VERSION, NOON)
        self.assertIsNotNone(backup.apply_pending_restore(folder, SCHEMA_VERSION, NOON))   # put in this one's place
        made = backup.copy_before_layout_change(folder, SCHEMA_VERSION, NOON.replace(hour=13))
        self.assertNotEqual(made, first)
        self.assertEqual(texts(made), ["Billing retries twice"])               # the store that is about to move
        self.assertEqual(texts(first), ["The cart totals in cents"])           # and the first one's copy, kept
        self.assertEqual(sorted(backup.before_copies(folder)), sorted([first, made]))

    def test_an_earlier_copy_that_fails_sqlites_own_check_is_not_used_again(self):
        folder = a_store("The cart totals in cents")
        to_layout_22(folder)
        first = backup.copy_before_layout_change(folder, SCHEMA_VERSION, NOON)
        damage(first)
        self.assertNotEqual(quick_check(first), "ok")
        self.assertEqual(backup.layout_of(first), 22)                          # its layout number still reads
        made = backup.copy_before_layout_change(folder, SCHEMA_VERSION, NOON.replace(hour=13))
        self.assertNotEqual(made, first)
        self.assertEqual(quick_check(made), "ok")
        self.assertEqual(texts(made), ["The cart totals in cents"])

    def test_where_the_copy_cannot_be_made_the_store_is_left_unopened_and_unchanged(self):
        folder = a_store("The cart totals in cents")
        to_layout_22(folder)
        before = digest(folder / backup.STORE_FILE)
        with mock.patch.object(backup, "free_room", lambda where: 0), \
                self.assertRaises(backup.BackupError) as caught:
            create_app(make_config(str(folder)))
        self.assertIn("the copy that is made first could not be made", str(caught.exception))
        self.assertIn("there is not room on the disk for a copy", str(caught.exception))
        self.assertIn("CHRONICLE_COPY_BEFORE_UPDATE=off", str(caught.exception))
        self.assertEqual(digest(folder / backup.STORE_FILE), before)
        self.assertEqual(backup.layout_of(folder / backup.STORE_FILE), 22)
        self.assertEqual(backup.before_copies(folder), [])

    def test_switched_off_the_store_moves_without_a_copy(self):
        folder = a_store("The cart totals in cents")
        to_layout_22(folder)
        app = create_app(make_config(str(folder), CHRONICLE_COPY_BEFORE_UPDATE="off"))
        self.assertEqual(backup.before_copies(folder), [])
        self.assertEqual(app.state.store.meta_get("schema_version"), str(SCHEMA_VERSION))

    def test_no_copy_where_there_is_no_store_or_no_move(self):
        empty = Path(temp_store_path())
        self.assertIsNone(backup.copy_before_layout_change(empty, SCHEMA_VERSION + 1))
        self.assertFalse(backup.folder(empty).exists())
        current = a_store("The cart totals in cents")
        self.assertIsNone(backup.copy_before_layout_change(current, SCHEMA_VERSION))

    def test_rolling_never_removes_it(self):
        folder = a_store("The cart totals in cents")
        made = backup.copy_before_layout_change(folder, SCHEMA_VERSION + 1, NOON - timedelta(days=60))
        for days in range(1, 60):                                              # a service's own daily copies
            (backup.folder(folder) / backup.daily_name(NOON.date() - timedelta(days=days))).write_bytes(b"")
        backup.keep_up(folder, "rolling", NOON)
        self.assertEqual(len(backup.own_copies(folder)), backup.DAYS_KEPT + backup.WEEKS_KEPT)   # thinned out
        self.assertTrue(made.exists())
        self.assertEqual(backup.summary(folder)["before"], 1)


# ---------------------------------------------------------------------- putting a copy back

class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.folder = a_store("The cart totals in cents", "Billing retries twice")
        self.copy = backup.make(self.folder, backup.asked_name(NOON))
        Store(self.folder / backup.STORE_FILE).insert_record(kind="fact", text="Refunds wait a week",
                                                             text_norm=normalize("Refunds wait a week"),
                                                             source="stated")

    def command(self, *argv):
        with redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main([*argv, "--store", str(self.folder)])
        return code, out.getvalue(), err.getvalue()

    def test_the_next_start_puts_the_copy_back_and_sets_the_store_aside(self):
        code, out, _err = self.command("restore", self.copy.name)
        self.assertEqual(code, 0)
        self.assertIn(f"The copy to put back: {self.copy}", out)
        self.assertIn("The service puts it back the next time it starts", out)
        self.assertIn("nothing is deleted", out)
        self.assertEqual(texts(self.folder / backup.STORE_FILE)[-1], "Refunds wait a week")    # nothing moved yet

        app = create_app(make_config(str(self.folder)))
        self.assertEqual([r["text"] for r in app.state.store.records_recent(limit=10)][::-1],
                         ["The cart totals in cents", "Billing retries twice"])
        [aside] = (self.folder / backup.SET_ASIDE).iterdir()
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Refunds wait a week")         # set aside, whole
        self.assertFalse((self.folder / backup.PENDING).exists())
        state = backup.restore_state(self.folder)
        self.assertIsNone(state["pending"])
        self.assertEqual((state["last"]["copy"], state["last"]["set_aside"]), (self.copy.name, str(aside)))
        health = TestClient(app).get("/health", headers=AUTH).json()["backups"]["restore"]
        self.assertEqual(health["last"]["copy"], self.copy.name)

    def test_how_to_finish_is_said_for_where_the_command_runs(self):
        """Inside a Fly.io machine the restart is fly apps restart with the app's own name, typed on the person's own
        computer: Fly.io has no page with a restart on it, which is where the line sent a person before. Anywhere else
        the line is as it was. A name that is no app's name is never printed."""
        as_it_was = ("To finish, restart the service. On your own computer: chronicle local stop, then chronicle "
                     "local start. In a cloud account: restart the service from the hosting service's own page.")
        at_fly = "To finish, restart the service. This is a Fly.io machine, so on your own computer: fly apps restart "
        cases = (({}, as_it_was),
                 (render_env(str(self.folder)), as_it_was),
                 ({"FLY_APP_NAME": "chronicle-bb55c5", "FLY_REGION": "sjc"}, at_fly + "chronicle-bb55c5"),
                 ({"FLY_APP_NAME": " chronicle-bb55c5 "}, at_fly + "chronicle-bb55c5"),
                 ({"FLY_APP_NAME": "chronicle" + chr(27) + "[2J"}, at_fly + "NAME, with your app's name for NAME"),
                 ({"FLY_APP_NAME": "Chronicle-Test1"}, at_fly + "NAME, with your app's name for NAME"),
                 # Render's own variable beside Fly.io's: the container is Render's (cloud.hosting_service).
                 ({**render_env(str(self.folder)), "FLY_APP_NAME": "chronicle-bb55c5"}, as_it_was))
        for env, line in cases:
            with self.subTest(env=env.get("FLY_APP_NAME"), render=env.get("RENDER")):
                with mock.patch.dict(os.environ, env, clear=True):
                    code, out, _err = self.command("restore", self.copy.name)
                self.assertEqual(code, 0)
                self.assertEqual([said for said in out.splitlines() if said.startswith("To finish")], [line])
                self.assertEqual(out.splitlines()[-1], "To call it off before then: chronicle restore --cancel")

    def test_a_copy_that_cannot_be_used_is_refused_when_it_is_named(self):
        not_sqlite = self.folder / "notes.db"
        not_sqlite.write_bytes(b"these are not the pages of a database" * 100)
        not_ours = self.folder / "other.db"
        with closing(sqlite3.connect(not_ours)) as conn:
            conn.execute("CREATE TABLE things (name TEXT)")
            conn.commit()
        newer = backup.make(self.folder, "chronicle-2026-11-23T120001Z-asked.db")
        set_layout(newer, SCHEMA_VERSION + 1)
        for named, said in ((str(self.folder / "missing.db"), "there is no copy at"),
                            (str(not_sqlite), "could not be read as a store"),
                            (str(not_ours), "is not a Chronicle store"),
                            (newer.name, f"holds store layout {SCHEMA_VERSION + 1}")):
            with self.subTest(named=named):
                code, _out, err = self.command("restore", named)
                self.assertEqual(code, 2)
                self.assertIn(said, err)
                self.assertFalse((self.folder / backup.PENDING).exists())

    def test_a_restore_that_cannot_be_done_at_the_start_leaves_the_store_as_it_was(self):
        self.command("restore", self.copy.name)
        self.copy.unlink()                                                     # gone before the next start
        before = digest(self.folder / backup.STORE_FILE)
        with self.assertLogs("parsica_chronicle.backup", level="ERROR") as logged:
            self.assertIsNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION))
        self.assertIn("the store is as it was", "\n".join(logged.output))
        self.assertEqual(digest(self.folder / backup.STORE_FILE), before)
        self.assertFalse((self.folder / backup.SET_ASIDE).exists())
        refused = backup.restore_state(self.folder)["refused"]
        self.assertIn("there is no copy at", refused["why"])
        self.assertFalse((self.folder / backup.PENDING).exists())             # asked once, refused once
        _code, out, _err = self.command("restore", "--list")
        self.assertIn("The last restore asked for was not done", out)

    def test_without_room_beside_the_store_nothing_is_moved(self):
        self.command("restore", self.copy.name)
        before = digest(self.folder / backup.STORE_FILE)
        with mock.patch.object(backup, "free_room", lambda where: 0), self.assertLogs("parsica_chronicle.backup"):
            self.assertIsNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION))
        self.assertEqual(digest(self.folder / backup.STORE_FILE), before)
        self.assertIn("there is not room on the disk", backup.restore_state(self.folder)["refused"]["why"])

    def test_when_the_copy_cannot_take_the_stores_place_the_store_goes_back(self):
        self.command("restore", self.copy.name)
        before = digest(self.folder / backup.STORE_FILE)
        real = os.replace

        def replace(source, target):
            if str(source).endswith(".restore.tmp"):
                raise OSError("the disk went away")
            return real(source, target)

        with mock.patch("os.replace", replace), self.assertLogs("parsica_chronicle.backup"):
            self.assertIsNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION))
        self.assertEqual(digest(self.folder / backup.STORE_FILE), before)
        self.assertEqual(list((self.folder / backup.SET_ASIDE).rglob(backup.STORE_FILE)), [])
        self.assertFalse((self.folder / ".restore.tmp").exists())

    def test_what_a_copy_holds_in_its_write_ahead_log_comes_back_with_it(self):
        source = a_store("The cart totals in cents")
        pair = Path(temp_store_path())
        held = sqlite3.connect(source / backup.STORE_FILE)                    # open, as a live store's is: its log stays
        try:
            held.execute("PRAGMA wal_checkpoint(TRUNCATE)")                    # the first record into the file itself
            Store(source / backup.STORE_FILE).insert_record(kind="fact", text="Billing retries twice",
                                                            text_norm=normalize("Billing retries twice"),
                                                            source="stated")
            for name in (backup.STORE_FILE, f"{backup.STORE_FILE}-wal"):        # the newest record only in the log
                shutil.copyfile(source / name, pair / name)
        finally:
            held.close()
        self.assertGreater((pair / f"{backup.STORE_FILE}-wal").stat().st_size, 0)
        backup.ask_restore(self.folder, str(pair / backup.STORE_FILE), SCHEMA_VERSION, NOON)
        self.assertIsNotNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION, NOON))
        self.assertEqual(texts(self.folder / backup.STORE_FILE), ["The cart totals in cents", "Billing retries twice"])

    def test_two_restores_in_the_same_second_each_keep_the_store_they_set_aside(self):
        as_it_is = backup.make(self.folder, "chronicle-2026-11-23T120001Z-asked.db")    # three records
        for copy in (self.copy, as_it_is):
            backup.ask_restore(self.folder, copy.name, SCHEMA_VERSION, NOON)
            self.assertIsNotNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION, NOON))
        asides = sorted((self.folder / backup.SET_ASIDE).iterdir())
        self.assertEqual(len(asides), 2)
        self.assertEqual(sorted(len(texts(aside / backup.STORE_FILE)) for aside in asides), [2, 3])
        self.assertEqual(len(texts(self.folder / backup.STORE_FILE)), 3)
        self.assertEqual([line["set_aside"] for line in backup._lines(self.folder / backup.RESTORES)],
                         [str(aside) for aside in asides])

    def test_two_asks_in_one_second_for_copies_of_one_name_are_two_restores(self):
        """The same second, the same file name, two folders: the second ask is a restore of its own, never taken
        for the first one done again."""
        one, two = a_store("From the first copy"), a_store("From the second copy")
        for asked in (one, two):                                               # B/chronicle.db, then C/chronicle.db
            backup.ask_restore(self.folder, str(asked / backup.STORE_FILE), SCHEMA_VERSION, NOON)
            self.assertIsNotNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION, NOON))
        self.assertEqual(texts(self.folder / backup.STORE_FILE), ["From the second copy"])
        receipts = backup._lines(self.folder / backup.RESTORES)
        self.assertEqual([receipt["copy"] for receipt in receipts], [backup.STORE_FILE, backup.STORE_FILE])
        self.assertEqual(len({receipt["ask"] for receipt in receipts}), 2)    # each ask known by an id of its own
        self.assertEqual(len(list((self.folder / backup.SET_ASIDE).iterdir())), 2)

    def test_a_database_that_is_not_a_chronicle_store_is_refused_whatever_layout_it_claims(self):
        inventory = self.folder / "inventory.db"
        with closing(sqlite3.connect(inventory)) as conn:
            conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            conn.execute("CREATE TABLE items (sku TEXT PRIMARY KEY, count INTEGER NOT NULL)")
            conn.commit()
        code, _out, err = self.command("restore", str(inventory))
        self.assertEqual(code, 2)
        self.assertIn("inventory.db is not a Chronicle store", err)
        self.assertFalse((self.folder / backup.PENDING).exists())
        # Asked for some other way, it is refused at the start as well, and the store stays as it is.
        (self.folder / backup.PENDING).write_text(json.dumps({"copy": str(inventory)}), encoding="utf-8")
        before = digest(self.folder / backup.STORE_FILE)
        with self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            self.assertIsNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION, NOON))
        self.assertEqual(digest(self.folder / backup.STORE_FILE), before)
        self.assertIn("is not a Chronicle store", backup.restore_state(self.folder)["refused"]["why"])

    def test_once_the_copy_is_in_place_the_restore_is_done_even_when_its_note_cannot_be_removed(self):
        self.command("restore", self.copy.name)
        real = Path.unlink

        def unlink(path, missing_ok=False):
            if path.name == backup.PENDING:
                raise PermissionError("the note is held")
            return real(path, missing_ok=missing_ok)

        with mock.patch.object(Path, "unlink", unlink), \
                self.assertLogs("parsica_chronicle.backup", level="WARNING") as logged:
            done = backup.apply_pending_restore(self.folder, SCHEMA_VERSION, NOON)
        self.assertEqual(done["copy"], self.copy.name)                         # done, and said to be
        self.assertEqual(texts(self.folder / backup.STORE_FILE), ["The cart totals in cents", "Billing retries twice"])
        self.assertIsNone(backup.restore_state(self.folder)["refused"])
        self.assertIn("could not be removed", "\n".join(logged.output))
        # The note is still there. The next start sees that this restore was done, and does not do it twice.
        self.assertTrue((self.folder / backup.PENDING).exists())
        self.assertIsNone(backup.restore_state(self.folder)["pending"])     # meanwhile it is not said to be waiting
        self.assertEqual(self.command("restore", "--cancel")[1], "No restore was waiting.\n")
        self.assertTrue((self.folder / backup.PENDING).exists())
        Store(self.folder / backup.STORE_FILE).insert_record(kind="fact", text="Written after the restore",
                                                             text_norm=normalize("Written after the restore"),
                                                             source="stated")
        self.assertIsNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION, NOON + timedelta(minutes=5)))
        self.assertEqual(texts(self.folder / backup.STORE_FILE)[-1], "Written after the restore")
        self.assertFalse((self.folder / backup.PENDING).exists())
        self.assertEqual(len(list((self.folder / backup.SET_ASIDE).iterdir())), 1)

    def test_the_restore_is_done_once_where_neither_its_line_can_be_written_nor_its_note_removed(self):
        """The same, where restores.log cannot be written either. The note of the move stays, and shows the copy in
        the store's place, so each start after counts the restore as done. It used to be done again at every start,
        each time with the copy in place set aside in a new folder and the note of the move written over."""
        self.command("restore", self.copy.name)
        real = Path.unlink

        def unlink(path, missing_ok=False):
            if path.name == backup.PENDING:
                raise PermissionError("the note is held")
            return real(path, missing_ok=missing_ok)

        first = None
        for _start in range(3):                                     # each start reads the note that asked
            with mock.patch.object(Path, "unlink", unlink), cannot_be_written_down(), \
                    self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
                backup.prepare(self.folder, SCHEMA_VERSION)
            folders = sorted((self.folder / backup.SET_ASIDE).iterdir())
            first = first or folders[0]
            self.assertEqual(len(logs.output), 2)
            self.assertEqual(logs.output[0], not_written_down(self.folder, self.copy.name, first))   # at each start
            self.assertIn("could not be removed", logs.output[1])
            moving = json.loads((self.folder / backup.MOVING).read_text(encoding="utf-8"))
            self.assertEqual((folders, moving["done"]["set_aside"], (self.folder / backup.PENDING).exists()),
                             ([first], str(first), True))
            self.assertEqual((backup._lines(self.folder / backup.RESTORES), texts(self.folder / backup.STORE_FILE)),
                             ([], ["The cart totals in cents", "Billing retries twice"]))
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)             # and once both can be, the line names that folder
        self.assertEqual(logs.output, [written_down_now(self.copy.name, first)])
        [line] = backup._lines(self.folder / backup.RESTORES)
        self.assertEqual((line["copy"], line["set_aside"]), (self.copy.name, str(first)))
        self.assertEqual([(self.folder / backup.PENDING).exists(), (self.folder / backup.MOVING).exists()],
                         [False, False])
        self.assertEqual(texts(first / backup.STORE_FILE)[-1], "Refunds wait a week")

    def test_a_restore_into_a_folder_with_no_store_says_so_where_its_line_cannot_be_written(self):
        """No store was in the copy's way, so none was set aside and no note of the move stands to keep. The start
        says that the line could not be written, and the restore is done as usual."""
        backup.ask_restore(self.folder, self.copy.name, SCHEMA_VERSION, NOON)
        for item in self.folder.glob(f"{backup.STORE_FILE}*"):
            item.unlink()
        with cannot_be_written_down(), self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            done = backup.apply_pending_restore(self.folder, SCHEMA_VERSION, NOON)
        self.assertEqual(logs.output, [f"WARNING:parsica_chronicle.backup:{self.folder / backup.RESTORES} could not "
                                       f"be written (PermissionError), so the copy put back, {self.copy.name}, is not "
                                       "written down there."])
        self.assertEqual((done["copy"], done["set_aside"]), (self.copy.name, None))
        self.assertEqual([(self.folder / name).exists() for name in (backup.MOVING, backup.PENDING, backup.SET_ASIDE)],
                         [False, False, False])
        self.assertEqual(texts(self.folder / backup.STORE_FILE), ["The cart totals in cents", "Billing retries twice"])

    def test_a_restore_can_be_called_off_before_the_start(self):
        self.command("restore", self.copy.name)
        code, out, _err = self.command("restore", "--cancel")
        self.assertEqual((code, out.strip()), (0, "The restore was called off: the store stays as it is."))
        self.assertIsNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION))
        _code, out, _err = self.command("restore", "--cancel")
        self.assertEqual(out.strip(), "No restore was waiting.")

    def test_with_no_copy_named_it_lists_the_copies(self):
        made = backup.copy_before_layout_change(self.folder, SCHEMA_VERSION + 1, NOON)
        code, out, _err = self.command("restore")
        self.assertEqual(code, 0)
        self.assertIn(f"The copies in {backup.folder(self.folder)}, the newest first:", out)
        self.assertRegex(out, re.escape(self.copy.name) + r" +asked for +\d")
        self.assertRegex(out, re.escape(made.name) + r" +before a layout change +\d")
        self.assertIn("To put one back, name it: chronicle restore NAME", out)
        empty = Path(temp_store_path())
        with redirect_stdout(io.StringIO()) as nothing:
            main(["restore", "--store", str(empty)])
        self.assertIn("There are no copies in", nothing.getvalue())


# ---------------------------------------------------------------------- going back a version

def add_text(database: Path, text: str) -> None:
    Store(database).insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated")


class GoingBackTests(unittest.TestCase):
    """An older version that finds a store of a newer layout, and the copy the update made first, puts that copy
    back by itself, and sets the newer store aside whole. The next layout is made up here: a store of this
    version's layout with the next number written in it, as the next version's update would leave it."""

    NEXT = SCHEMA_VERSION + 1

    def setUp(self):
        self.folder = a_store("The cart totals in cents")
        self.database = self.folder / backup.STORE_FILE
        self.copy = backup.copy_before_layout_change(self.folder, self.NEXT, NOON)     # what the update does first
        add_text(self.database, "Written since the update")
        set_layout(self.database, self.NEXT)                                           # and then the update itself

    def command(self, *argv):
        with redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main([*argv, "--store", str(self.folder)])
        return code, out.getvalue(), err.getvalue()

    def set_aside(self) -> list[Path]:
        where = self.folder / backup.SET_ASIDE
        return sorted(where.iterdir()) if where.is_dir() else []

    def refused(self):
        """A start of this version that the store refuses, as it always did a newer layout."""
        from parsica_chronicle.store import StoreError

        with self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs, self.assertRaises(StoreError) as caught:
            create_app(make_config(str(self.folder)))
        self.assertIn(f"the database is schema version {self.NEXT} and this build knows version {SCHEMA_VERSION}",
                      str(caught.exception))
        self.assertEqual(texts(self.database), ["The cart totals in cents", "Written since the update"])
        self.assertEqual(backup.layout_of(self.database), self.NEXT)
        self.assertEqual((self.set_aside(), working_files(self.folder)), ([], []))
        self.assertFalse((self.folder / ".restore.tmp").exists())
        self.assertFalse((self.folder / backup.RESTORES).exists())
        return "\n".join(logs.output)

    def test_an_older_version_puts_the_copy_the_update_made_back_and_sets_the_newer_store_aside(self):
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            app = create_app(make_config(str(self.folder)))
        [aside] = self.set_aside()
        self.assertEqual(logs.output, [
            f"WARNING:parsica_chronicle.backup:This store is from a newer version of Chronicle: it holds layout "
            f"{self.NEXT}, and this version knows layouts up to {SCHEMA_VERSION}. The copy the update made, "
            f"{self.copy.name}, is put back. The newer store is set aside in {aside} and nothing is deleted. What was "
            "written since the update is there, not here."])
        self.assertEqual([r["text"] for r in app.state.store.records_recent(limit=10)], ["The cart totals in cents"])
        self.assertEqual(texts(aside / backup.STORE_FILE), ["The cart totals in cents", "Written since the update"])
        self.assertEqual(backup.layout_of(aside / backup.STORE_FILE), self.NEXT)       # set aside whole, as it was
        self.assertEqual(texts(self.copy), ["The cart totals in cents"])               # and the copy is still there
        last = backup.restore_state(self.folder)["last"]
        self.assertEqual((last["copy"], last["set_aside"], last["layout"], last["went_back_from"], last["keys"]),
                         (self.copy.name, str(aside), SCHEMA_VERSION, self.NEXT, "kept"))
        self.assertNotIn("ask", last)                                                  # nobody asked for this one
        health = TestClient(app).get("/health", headers=AUTH).json()["backups"]["restore"]
        self.assertEqual(health["last"]["went_back_from"], self.NEXT)
        out = self.command("restore")[1]
        self.assertIn(f"The last copy put back: {self.copy.name}, on 20", out)
        self.assertIn(f"That was a start that found a store of a newer layout, {self.NEXT}, and went back by itself "
                      "to the copy the update had made.\n", out)
        self.assertNotIn("An older version of Chronicle was started", out)             # this is the older version

        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):           # a second start: nothing more
            again = create_app(make_config(str(self.folder)))
        self.assertEqual([r["text"] for r in again.state.store.records_recent(limit=10)], ["The cart totals in cents"])
        self.assertEqual((self.set_aside(), len(backup._lines(self.folder / backup.RESTORES))), ([aside], 1))

    def not_gone_back(self, why: str) -> None:
        self.assertEqual(backup._copy_to_go_back_to(self.folder, SCHEMA_VERSION), (None, why))
        self.assertIn(f"this store holds layout {self.NEXT}, from a newer version of Chronicle: this version knows "
                      f"layouts up to {SCHEMA_VERSION}. It does not go back by itself: {why}. The store is left as "
                      "it is.", self.refused())

    def test_the_update_wrote_down_which_copy_it_made_and_a_second_start_of_it_wrote_nothing_more(self):
        wrote = backup._lines(self.folder / backup.UPDATES)
        self.assertEqual(wrote, [{"at": "2026-11-23T12:00:00Z", "from": SCHEMA_VERSION, "to": self.NEXT,
                                  "copy": self.copy.name}])
        self.assertTrue(owner_only(self.folder / backup.UPDATES))
        set_layout(self.database, SCHEMA_VERSION)                   # the update's start got no further, and it
        self.assertEqual(backup.copy_before_layout_change(self.folder, self.NEXT, NOON + timedelta(hours=1)),
                         backup.copy_before_layout_change(self.folder, self.NEXT, NOON + timedelta(hours=2)))
        self.assertEqual(len(backup._lines(self.folder / backup.UPDATES)), 2)  # starts twice more: one more copy

    def test_with_the_updates_copy_gone_the_store_is_refused_as_it_always_was(self):
        self.copy.unlink()
        self.not_gone_back(f"the copy that update made first, {self.copy.name}, is not in {backup.folder(self.folder)}")

    def test_an_update_that_made_no_copy_is_not_gone_back_from_with_a_copy_an_earlier_update_left(self):
        """The store went back once and was updated again, with the copy switched off this time
        (CHRONICLE_COPY_BEFORE_UPDATE=off). The first update's copy is still there, and holds less than the store
        did. It is not the copy this update made, so it is not put back: the store is refused, as it was before
        going back took no steps."""
        set_layout(self.database, SCHEMA_VERSION)
        backup.prepare(self.folder, self.NEXT, copy_first=False)    # what the service does with the copy off
        set_layout(self.database, self.NEXT)
        self.assertEqual(backup._lines(self.folder / backup.UPDATES)[-1]["copy"], None)
        self.not_gone_back("that update made no copy first")
        self.assertEqual(backup.before_copies(self.folder), [self.copy])               # and it was not touched

    def test_with_nothing_written_down_of_the_update_no_copy_there_is_taken_for_its(self):
        (self.folder / backup.UPDATES).unlink()
        self.not_gone_back("nothing here says which copy that update made first")
        (self.folder / backup.UPDATES).write_text(
            json.dumps({"from": SCHEMA_VERSION, "to": self.NEXT, "copy": "../" + self.copy.name}) + "\n"
            + "not a line\n" + json.dumps({"from": True, "to": self.NEXT + 5, "copy": self.copy.name}) + "\n",
            encoding="utf-8")                                       # a name that is no copy's, and a line that is none
        self.not_gone_back("nothing here says which copy that update made first")

    def test_a_copy_that_has_gone_bad_is_not_gone_back_to(self):
        damage(self.copy)
        self.assertEqual(backup._copy_to_go_back_to(self.folder, SCHEMA_VERSION)[0], None)
        self.assertIn(f"It does not go back by itself: the copy that update made first cannot be used: {self.copy.name} "
                      "does not pass SQLite's own check", self.refused())

    def test_two_updates_on_it_goes_back_to_the_copy_made_when_the_store_left_this_versions_layout(self):
        later = backup.copy_before_layout_change(self.folder, self.NEXT + 1, NOON + timedelta(hours=1))
        self.assertEqual(backup.layout_of(later), self.NEXT)        # this version cannot read that one
        set_layout(self.database, self.NEXT + 1)
        self.assertEqual(backup._copy_to_go_back_to(self.folder, SCHEMA_VERSION), (self.copy, ""))
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            create_app(make_config(str(self.folder)))
        last = backup.restore_state(self.folder)["last"]
        self.assertEqual((last["copy"], last["went_back_from"]), (self.copy.name, self.NEXT + 1))
        self.assertTrue(later.is_file())

    def test_it_goes_back_to_the_copy_the_last_update_made_and_not_an_earlier_one(self):
        set_layout(self.database, SCHEMA_VERSION)                   # the store went back once, was written to,
        add_text(self.database, "Written between the two updates")  # and was updated a second time
        second = backup.copy_before_layout_change(self.folder, self.NEXT, NOON + timedelta(hours=1))
        self.assertNotEqual(second, self.copy)
        set_layout(self.database, self.NEXT)
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            create_app(make_config(str(self.folder)))
        self.assertEqual(texts(self.database), ["The cart totals in cents", "Written since the update",
                                                "Written between the two updates"])
        self.assertEqual(backup.restore_state(self.folder)["last"]["copy"], second.name)

    def test_a_copy_that_cannot_be_put_back_leaves_the_store_as_it_is(self):
        with mock.patch.object(backup, "_set_aside", side_effect=PermissionError("not allowed")):
            said = self.refused()
        self.assertIn(f"this store holds layout {self.NEXT}, from a newer version of Chronicle, and the copy the "
                      f"update made, {self.copy.name}, could not be put back: the files could not be moved: "
                      "PermissionError. The store is left as it is.", said)
        with mock.patch.object(backup, "free_room", return_value=0):
            self.assertIn(f"could not be put back: there is not room on the disk to put {self.copy.name} back beside "
                          "the store it replaces. The store is left as it is.", self.refused())

    def test_a_store_of_this_layout_or_an_older_one_and_a_folder_with_no_store_go_back_to_nothing(self):
        self.assertIsNone(backup.go_back(self.folder, self.NEXT))                      # the version that wrote it
        self.assertIsNone(backup.go_back(self.folder, self.NEXT + 1))                  # and a newer one still
        self.assertIsNone(backup.go_back(Path(temp_store_path()), SCHEMA_VERSION))
        self.assertEqual((self.set_aside(), texts(self.database)[-1]), ([], "Written since the update"))

    def test_a_restore_a_person_asked_for_is_done_first_and_then_there_is_nothing_to_go_back_from(self):
        asked = backup.folder(self.folder) / backup.asked_name(NOON)
        shutil.copyfile(self.copy, asked)
        backup.ask_restore(self.folder, asked.name, SCHEMA_VERSION)
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            create_app(make_config(str(self.folder)))
        last = backup.restore_state(self.folder)["last"]
        self.assertEqual((last["copy"], "went_back_from" in last), (asked.name, False))
        self.assertEqual(len(self.set_aside()), 1)

    def test_the_newer_version_says_at_each_start_where_the_set_aside_store_is_and_how_to_get_it_back(self):
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            self.assertIsNotNone(backup.go_back(self.folder, SCHEMA_VERSION, NOON))    # the older version started
        [aside] = self.set_aside()
        newer = aside / backup.STORE_FILE
        add_text(self.database, "Written under the older version")
        self.assertEqual(backup.about_the_newer_store(self.folder, SCHEMA_VERSION), [])   # it cannot read that store
        where = (f"An older version of Chronicle was started on this store on 2026-11-23T12:00:00Z. It put back the "
                 f"copy the update had made, {self.copy.name}, and set the store aside as it was. What was written "
                 f"between the update and that start is in {newer}, and not in the store in use.")
        how = (f"To get it back: chronicle restore {newer}, then restart the service. The store in use is set aside "
               "first and nothing is deleted. The two are not joined: what was written since the older version "
               "started stays in the set-aside folder.")
        spaced = Path("/srv/my chronicle/set-aside/x/chronicle.db")
        with mock.patch.object(backup, "newer_store_set_aside", return_value={
                "store": spaced, "at": "", "copy": "", "layout": 1}):
            typed = backup.about_the_newer_store(self.folder, self.NEXT)[1]             # a line to type, so quoted
        # A POSIX shell takes it in single quotes. PowerShell, on Windows, takes a path with a space in double ones.
        self.assertIn(f"chronicle restore '{spaced}', then" if os.name != "nt" else
                      f'chronicle restore "{spaced}", then', typed)
        for windows, mark in ((False, "'"), (True, '"')):          # and both rules hold wherever the suite runs
            self.assertEqual(extras.quoted([str(spaced)], windows), f"{mark}{spaced}{mark}")
        each = "This is said at each start until a copy is put back, or that folder is moved away."
        for _start in range(2):                                     # the newer version, at each of its starts
            with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
                backup.prepare(self.folder, self.NEXT)
            self.assertEqual(logs.output, [f"WARNING:parsica_chronicle.backup:{where} {how} {each}"])
        self.assertEqual(backup.about_the_newer_store(self.folder, self.NEXT), [where, how])
        with mock.patch("parsica_chronicle.store.SCHEMA_VERSION", self.NEXT):          # its command line says it too
            out = self.command("restore")[1]
        self.assertIn(f"{where}\n{how}\n", out)
        self.assertNotIn(each, out)
        self.assertEqual(backup.newer_store_set_aside(self.folder, self.NEXT),
                         {"store": newer, "at": "2026-11-23T12:00:00Z", "copy": self.copy.name, "layout": self.NEXT})

        backup.ask_restore(self.folder, str(newer), self.NEXT)                         # the way back it names
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, self.NEXT)
        self.assertEqual(texts(self.database), ["The cart totals in cents", "Written since the update"])
        self.assertEqual(backup.layout_of(self.database), self.NEXT)
        self.assertEqual(backup.about_the_newer_store(self.folder, self.NEXT), [])     # and it is said no more
        [_first, second] = self.set_aside()                                            # nothing was deleted
        self.assertEqual(texts(second / backup.STORE_FILE),
                         ["The cart totals in cents", "Written under the older version"])
        self.assertTrue(newer.is_file())

    def test_it_is_said_no_more_once_the_set_aside_folder_is_moved_away(self):
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.go_back(self.folder, SCHEMA_VERSION, NOON)
        [aside] = self.set_aside()
        self.assertEqual(len(backup.about_the_newer_store(self.folder, self.NEXT)), 2)
        elsewhere = Path(temp_store_path()) / "kept"
        elsewhere.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(aside), str(elsewhere))
        self.assertEqual(backup.about_the_newer_store(self.folder, self.NEXT), [])
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, self.NEXT, copy_first=False)

    def test_a_store_folder_that_was_moved_still_finds_the_store_it_set_aside(self):
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.go_back(self.folder, SCHEMA_VERSION, NOON)
        moved = Path(temp_store_path()) / "moved"
        moved.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(self.folder), str(moved))
        found = backup.newer_store_set_aside(moved, self.NEXT)
        self.assertEqual(found["store"].parent.parent, moved / backup.SET_ASIDE)
        self.assertTrue(found["store"].is_file())


# ---------------------------------------------------------------------- a start that was cut off

class Killed(BaseException):
    """What stands in for the process being killed, or the power going: nothing in the program catches it."""


def killed_when(moving: str):
    """os.replace, but for the one move named: "the store" on its way to the set-aside folder, or "the copy" on its
    way into the store's place. That one never happens: the process is gone."""
    real = os.replace

    def replace(source, target):
        source, target = Path(source), Path(target)
        if moving == "the store" and source.name == backup.STORE_FILE and target.parent.parent.name == backup.SET_ASIDE:
            raise Killed()
        if moving == "the copy" and source.name == ".restore.tmp":
            raise Killed()
        return real(source, target)
    return mock.patch.object(backup.os, "replace", replace)


def fails_when(moving: str):
    """killed_when, but the move named fails with an error the program catches, as where another program holds a
    file open on Windows, and the start goes on."""
    real = os.replace

    def replace(source, target):
        source, target = Path(source), Path(target)
        if moving == "the store" and source.name == backup.STORE_FILE and target.parent.parent.name == backup.SET_ASIDE:
            raise PermissionError(13, "Permission denied", str(source))
        if moving == "the copy" and source.name == ".restore.tmp":
            raise PermissionError(13, "Permission denied", str(source))
        return real(source, target)
    return mock.patch.object(backup.os, "replace", replace)


def killed_before_it_was_written_down():
    """backup._add_line, but for the line in restores.log: the copy is in the store's place, and the process is
    gone before that is written."""
    real = backup._add_line

    def add_line(where, entry):
        if Path(where).name == backup.RESTORES:
            raise Killed()
        return real(where, entry)
    return mock.patch.object(backup, "_add_line", add_line)


def cannot_be_written_down():
    """backup._add_line, acting out a restores.log that cannot be written while the rest of the folder can, as where
    that file is read-only: a PermissionError, which the program catches, where killed_before_it_was_written_down's
    is not."""
    real = backup._add_line

    def add_line(where, entry):
        if Path(where).name == backup.RESTORES:
            raise PermissionError(13, "Permission denied", str(where))
        return real(where, entry)
    return mock.patch.object(backup, "_add_line", add_line)


def room_for(extra: int):
    """backup._add_line, with restores.log able to grow by *extra* bytes and no more, as on a disk that fills partway
    through a line: a real limit on the size of a file (RLIMIT_FSIZE), set for that one call. POSIX only. The signal
    a write past it sends is ignored meanwhile, so the write fails with an error, as on a full disk."""
    real = backup._add_line

    def add_line(where, entry):
        if Path(where).name != backup.RESTORES:
            return real(where, entry)
        size = Path(where).stat().st_size if Path(where).exists() else 0
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        handler = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        try:
            resource.setrlimit(resource.RLIMIT_FSIZE, (size + extra, hard))
            return real(where, entry)
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
            signal.signal(signal.SIGXFSZ, handler)
    return mock.patch.object(backup, "_add_line", add_line)


def not_written_down(folder: Path, copy: str, aside: Path, error: str = "PermissionError") -> str:
    """What the start that put a copy back, and each start after, says while its line cannot be written."""
    return (f"WARNING:parsica_chronicle.backup:{folder / backup.RESTORES} could not be written ({error}), so the copy "
            f"put back, {copy}, is not written down there yet. The store it replaced is in {aside}. Until it can be "
            "written, this is said at each start, and no other copy is put back: a restore asked for is refused, and "
            "no start goes back by itself.")


def held(folder: Path, copy: str, aside: Path) -> str:
    """What chronicle restore says meanwhile, when a copy is named and in its list."""
    return (f"The copy in the store's place, {copy}, was put back at an earlier start and is not written down in "
            f"{folder / backup.RESTORES} yet: that start was cut off, or could not write that file. The store it "
            f"replaced is in {aside}.\n"
            "Each start writes that line if it can, and until it is written, no other copy is put back and no start "
            "goes back by itself. A copy asked for meanwhile is put back at the next start only if that start can "
            "write the line first, and is refused otherwise.\n")


def written_down_now(copy: str, aside: Path) -> str:
    """What the first start that can write that line says."""
    return (f"WARNING:parsica_chronicle.backup:an earlier start put a copy back, {copy}, and was cut off, or could not "
            "write restores.log, before it wrote that down. It is written down now. The store it replaced is in "
            f"{aside}")


def not_yet_written_down(folder: Path, copy: str, aside: Path) -> str:
    """Why no other copy is put back meanwhile, for a restore or a going back (backup._put_back)."""
    return (f"the copy put back before, {copy}, is not yet written down in {folder / backup.RESTORES}, which could "
            f"not be written. The store it replaced is in {aside}, and no other copy is put back until that line is "
            "written")


class LineTests(unittest.TestCase):
    """A line added to restores.log, updates.log or the downloads' log goes in whole, and on a line of its own."""

    def setUp(self):
        self.where = Path(temp_store_path()) / backup.RESTORES

    def test_a_line_only_part_of_which_could_be_written_is_taken_off_again(self):
        backup._add_line(self.where, {"n": 1})
        before = self.where.read_bytes()
        real, calls = os.write, []

        def write(fd, data):                                        # the disk takes seven bytes, then is full
            calls.append(len(data))
            if len(calls) == 1:
                return real(fd, bytes(data[:7]))
            raise OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(backup.os, "write", write), self.assertRaises(OSError):
            backup._add_line(self.where, {"n": 2})
        self.assertEqual((self.where.read_bytes(), len(calls)), (before, 2))
        backup._add_line(self.where, {"n": 3})
        self.assertEqual(backup._lines(self.where), [{"n": 1}, {"n": 3}])

    def test_a_line_left_without_its_end_is_ended_before_the_next_one(self):
        self.where.write_bytes(b'{"n": 1}\n{"n": 2, "cut sho')         # a start killed while it wrote
        backup._add_line(self.where, {"n": 3})
        self.assertEqual(backup._lines(self.where), [{"n": 1}, {"n": 3}])
        self.assertEqual(self.where.read_bytes().splitlines()[-1], b'{"n": 3}')

    def test_a_line_taken_off_again_never_takes_one_another_thread_added_with_it(self):
        """The downloads' log has lines from more than one thread. Here the disk fills partway through one line, and
        another thread adds its own meanwhile: that one goes in after the first is taken off, and stays."""
        backup._add_line(self.where, {"n": 1})
        real, first = os.write, threading.current_thread()
        other = threading.Thread(target=backup._add_line, args=(self.where, {"n": 3}))

        def write(fd, data):
            if threading.current_thread() is not first:
                return real(fd, data)
            real(fd, bytes(data[:7]))                               # part of the line goes in
            other.start()
            other.join(0.5)                                         # the other thread's line, while it is there
            raise OSError(errno.ENOSPC, "No space left on device")
        with mock.patch.object(backup.os, "write", write), self.assertRaises(OSError):
            backup._add_line(self.where, {"n": 2})
        other.join()
        self.assertEqual(backup._lines(self.where), [{"n": 1}, {"n": 3}])


class CutOffTests(unittest.TestCase):
    """A start killed while a copy takes the store's place. There is a moment when the store is set aside and the
    copy is not in yet. A start that found the folder like that used to make a new, empty store and run on it.
    Now a note of the move stands in the folder for as long as it lasts, and the next start puts things right
    before anything else."""

    NEXT = SCHEMA_VERSION + 1

    def setUp(self):
        self.folder = a_store("The cart totals in cents")
        self.database = self.folder / backup.STORE_FILE
        self.asked = backup.make(self.folder, backup.asked_name(NOON))
        add_text(self.database, "Written since the copy")
        self.note = self.folder / backup.MOVING

    def updated(self) -> Path:
        """The store as the next version's update leaves it, and the copy that update made first."""
        made = backup.copy_before_layout_change(self.folder, self.NEXT, NOON)
        add_text(self.database, "Written since the update")
        set_layout(self.database, self.NEXT)
        return made

    def set_aside(self) -> list[Path]:
        where = self.folder / backup.SET_ASIDE
        return sorted(where.iterdir()) if where.is_dir() else []

    def lines(self) -> list[dict]:
        return backup._lines(self.folder / backup.RESTORES)

    def test_nothing_stands_in_the_folder_once_a_copy_is_put_back(self):
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        seen = []
        real = os.replace

        def replace(source, target):
            if Path(source).name == ".restore.tmp":                 # the moment between the two moves
                seen.append((json.loads(self.note.read_text(encoding="utf-8")), owner_only(self.note)))
            return real(source, target)
        with mock.patch.object(backup.os, "replace", replace):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        [(note, private)] = seen
        self.assertEqual((note["aside"], note["done"]["set_aside"], note["done"]["copy"], private),
                         (aside.name, str(aside), self.asked.name, True))
        self.assertEqual(note["done"], self.lines()[-1])            # what the line would say, written first
        self.assertFalse(self.note.exists())
        self.assertFalse((self.folder / ".restore.tmp").exists())
        self.note.write_text(json.dumps(note), encoding="utf-8")    # killed with the line written, the note not gone
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((len(self.lines()), self.note.exists(), self.set_aside()), (1, False, [aside]))

    def test_the_stores_own_file_moves_first_and_goes_back_last(self):
        """So the folder holds the store's file exactly when nothing is half done, and a start that was cut off at
        any point of either move reads rightly which it was."""
        folder = Path(temp_store_path())
        folder.mkdir(parents=True, exist_ok=True)
        names = [backup.STORE_FILE, backup.STORE_FILE + "-shm", backup.STORE_FILE + "-wal"]
        for name in names:
            (folder / name).write_bytes(b"too damaged to read, and set aside as it lies")
        order = []
        real = os.replace

        def replace(source, target):
            if Path(source).name in names:
                order.append(Path(source).name)
            return real(source, target)
        with mock.patch.object(backup.os, "replace", replace), \
                mock.patch.object(backup.sqlite3, "connect", side_effect=sqlite3.OperationalError("unable to open")):
            aside, moved = backup._set_aside(folder, "aside", {})
            self.assertEqual((order, moved, sorted(p.name for p in aside.iterdir())), (names, names, names))
            self.assertTrue((folder / backup.MOVING).exists())
            del order[:]
            backup._back_from(aside, folder)
        self.assertEqual(order, names[::-1])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [*names, backup.SET_ASIDE])  # all back, the note
        self.assertEqual(list((folder / backup.SET_ASIDE).iterdir()), [])              # gone, and its folder too

    def test_a_restore_cut_off_between_the_two_moves_is_done_whole_by_the_next_start(self):
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertFalse(self.database.exists())                    # as the kill left it: no store in its place,
        [aside] = self.set_aside()
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the copy")
        self.assertTrue(self.note.exists())                         # and the note of the move
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            app = create_app(make_config(str(self.folder)))
        self.assertIn("WARNING:parsica_chronicle.backup:an earlier start was cut off while it put a copy back, after "
                      "it had set the store aside. The store is back in its place as it was, and this start begins "
                      "again.", logs.output)
        self.assertEqual([r["text"] for r in app.state.store.records_recent(limit=10)], ["The cart totals in cents"])
        [aside] = self.set_aside()                                  # one folder, with the store that was replaced
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the copy")
        [line] = self.lines()
        self.assertEqual((line["copy"], line["set_aside"], line["keys"]), (self.asked.name, str(aside), "kept"))
        self.assertEqual([self.note.exists(), (self.folder / backup.PENDING).exists(),
                          (self.folder / ".restore.tmp").exists()], [False, False, False])

    def test_a_going_back_cut_off_between_the_two_moves_is_done_whole_by_the_next_start(self):
        made = self.updated()
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertFalse(self.database.exists())
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            app = create_app(make_config(str(self.folder)))         # it made a new, empty store here before
        self.assertIn("The store is back in its place as it was, and this start begins again.", logs.output[0])
        self.assertEqual([r["text"] for r in app.state.store.records_recent(limit=10)][::-1],
                         ["The cart totals in cents", "Written since the copy"])
        [aside] = self.set_aside()
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the update")
        [line] = self.lines()
        self.assertEqual((line["copy"], line["set_aside"], line["went_back_from"], line["keys"]),
                         (made.name, str(aside), self.NEXT, "kept"))
        self.assertFalse(self.note.exists())
        self.assertEqual(len(backup.about_the_newer_store(self.folder, self.NEXT)), 2)  # the newer version finds it

    def test_cut_off_before_the_store_moved_the_next_start_begins_again(self):
        made = self.updated()
        with killed_when("the store"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((backup.layout_of(self.database), self.note.exists()), (self.NEXT, True))
        [empty] = self.set_aside()
        self.assertEqual(list(empty.iterdir()), [])
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(len(logs.output), 1)                       # the going back, and nothing about a cut off
        self.assertIn(f"The copy the update made, {made.name}, is put back.", logs.output[0])
        [aside] = self.set_aside()                                  # the empty folder is gone
        self.assertEqual((self.lines()[-1]["set_aside"], self.note.exists()), (str(aside), False))

    def test_cut_off_once_the_copy_was_in_place_the_next_start_writes_it_down_and_does_it_no_second_time(self):
        made = self.updated()
        with killed_before_it_was_written_down(), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((backup.layout_of(self.database), self.lines(), self.note.exists()),
                         (SCHEMA_VERSION, [], True))
        [aside] = self.set_aside()
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(logs.output, [written_down_now(made.name, aside)])
        [line] = self.lines()
        self.assertEqual((line["copy"], line["set_aside"], line["went_back_from"], line["at"]),
                         (made.name, str(aside), self.NEXT, line["at"]))
        self.assertEqual((self.set_aside(), self.note.exists()), ([aside], False))
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)             # and a third start has nothing to do
        self.assertEqual(len(self.lines()), 1)
        self.assertEqual(len(backup.about_the_newer_store(self.folder, self.NEXT)), 2)

    def test_a_restore_cut_off_once_the_copy_was_in_place_is_not_put_back_twice(self):
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_before_it_was_written_down(), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertTrue((self.folder / backup.PENDING).exists())    # the note that asked is still there
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((len(self.lines()), len(self.set_aside())), (1, 1))
        self.assertEqual([(self.folder / backup.PENDING).exists(), self.note.exists()], [False, False])
        self.assertEqual(texts(self.database), ["The cart totals in cents"])

    def test_a_restore_whose_copy_is_in_place_is_not_done_again_while_restores_log_cannot_be_written(self):
        """The same, where the next start cannot write to restores.log either. The note of the move shows the copy in
        the store's place, so the restore counts as done. It used to be done again: the copy in place was set aside
        in a second folder and the note of the move written over with that one, so the log came to name it, and not
        the folder the store from before was in."""
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_before_it_was_written_down(), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        for _start in range(2):                     # the first counts it done, and a second finds nothing more to do
            with cannot_be_written_down(), self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
                backup.prepare(self.folder, SCHEMA_VERSION)
            self.assertEqual(logs.output, [not_written_down(self.folder, self.asked.name, aside)])     # at each start
            self.assertEqual((self.set_aside(), self.lines(), (self.folder / backup.PENDING).exists()),
                             ([aside], [], False))
            self.assertEqual(json.loads(self.note.read_text(encoding="utf-8"))["done"]["set_aside"], str(aside))
            self.assertEqual(texts(self.database), ["The cart totals in cents"])
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)             # and once it can be, it is written down
        self.assertEqual(logs.output, [written_down_now(self.asked.name, aside)])
        [line] = self.lines()
        self.assertEqual((line["copy"], line["set_aside"], self.note.exists()), (self.asked.name, str(aside), False))
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the copy")

    def test_only_the_restore_the_note_of_the_move_put_in_place_counts_as_done(self):
        """Known by the ask's own id, as from restores.log: another ask, or a note with no id, is not taken for done,
        and nothing is where the note of the move is a going back's, which has no id. And only where the note shows
        its copy in the store's place: where two stores stand, or the store set aside has gone, the restore that note
        is of waits, or takes the store's place, as before (their tests are below)."""
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_before_it_was_written_down(), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        asked = json.loads((self.folder / backup.PENDING).read_text(encoding="utf-8"))
        self.assertEqual(backup._cut_off(self.folder)[0], "line")
        no_id = {"copy": asked["copy"], "asked_at": asked["asked_at"]}
        self.assertEqual([backup._already_done(self.folder, asked),
                          backup._already_done(self.folder, {**asked, "ask": "0123456789abcdef"}),
                          backup._already_done(self.folder, no_id)],
                         [True, False, False])
        moving = json.loads(self.note.read_text(encoding="utf-8"))
        del moving["done"]["ask"]                                   # a going back's note of the move has no ask
        self.note.write_text(json.dumps(moving), encoding="utf-8")
        self.assertEqual(backup._cut_off(self.folder)[0], "line")
        self.assertEqual([backup._already_done(self.folder, asked), backup._already_done(self.folder, no_id)],
                         [False, False])

    def test_a_restore_asked_for_while_the_copy_before_is_not_written_down_is_refused(self):
        """Until the copy put back before is written down in restores.log, the note of its move is the only record of
        where the store from before is. Every restore asked for meanwhile, of another copy or of the same one again,
        is refused with that reason, and the note stands. chronicle restore says so when the copy is named, with what
        becomes of the keys and how to finish as ever, and in its list, where the copy in place is the last one put
        back and the restore that put it there is not waiting any more. Once the line can be written it names the
        right folder, and a restore is done again as usual."""
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_before_it_was_written_down(), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        _code, out = self.command("restore", "--list")             # the note that asked is still there, and done
        self.assertIn(f"The last copy put back: {self.asked.name}, on ", out)
        self.assertIn(f". The store it replaced is in {aside}\n" + held(self.folder, self.asked.name, aside), out)
        self.assertNotIn("Waiting to be put back", out)
        self.assertEqual(self.command("restore", "--cancel")[1], "No restore was waiting.\n")
        with cannot_be_written_down(), self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)             # it counts as done
        self.assertFalse((self.folder / backup.PENDING).exists())
        other = backup.make(self.folder, "chronicle-2026-11-23T120001Z-asked.db")
        why = not_yet_written_down(self.folder, self.asked.name, aside)
        for named in (other.name, self.asked.name):
            with self.subTest(named=named):
                with mock.patch.object(backup, "about_the_keys", return_value="What becomes of the keys."):
                    _code, out = self.command("restore", named)
                self.assertIn(held(self.folder, self.asked.name, aside) + "If the copy you named is put back, the "
                              f"store as it is then is set aside first, in {self.folder / backup.SET_ASIDE}, and "
                              "nothing is deleted.\nWhat becomes of the keys.\nTo finish, restart the service. ", out)
                self.assertIn("\nTo call it off before then: ", out)
                self.assertNotIn("The service puts it back the next time it starts", out)
                _code, out = self.command("restore", "--list")
                self.assertIn(f"Waiting to be put back at the next start: {named}\n", out)
                self.assertIn(held(self.folder, self.asked.name, aside), out)
                with cannot_be_written_down(), self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
                    backup.prepare(self.folder, SCHEMA_VERSION)
                self.assertEqual(logs.output, [
                    not_written_down(self.folder, self.asked.name, aside),
                    "ERROR:parsica_chronicle.backup:the restore that was asked for was not done, and the store is as "
                    "it was: " + why])
                state = backup.restore_state(self.folder)
                self.assertEqual((state["pending"], state["refused"]["why"]), (None, why))
                self.assertEqual((state["last"]["copy"], state["last"]["set_aside"], state["last"]["written_down"]),
                                 (self.asked.name, str(aside), False))
                self.assertEqual((self.set_aside(), texts(self.database)), ([aside], ["The cart totals in cents"]))
                self.assertEqual(json.loads(self.note.read_text(encoding="utf-8"))["done"]["set_aside"], str(aside))
        _code, out = self.command("restore", "--list")
        self.assertIn(held(self.folder, self.asked.name, aside), out)
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)             # once it can be written
        self.assertEqual(logs.output, [written_down_now(self.asked.name, aside)])
        self.assertEqual([line["set_aside"] for line in self.lines()], [str(aside)])
        self.assertEqual(backup.restore_state(self.folder)["last"], {**self.lines()[-1], "written_down": True})
        _code, out = self.command("restore", "--list")
        self.assertNotIn("is not written down in", out)
        backup.ask_restore(self.folder, other.name, SCHEMA_VERSION)
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((len(self.lines()), len(self.set_aside()), self.note.exists()), (2, 2, False))

    def test_a_restore_goes_ahead_where_the_line_is_written_and_only_the_note_of_the_move_is_left(self):
        """The hold is for a note of a move whose line is not written. Where the line is written and only the note
        could not be taken away (_cut_off, "written"), chronicle restore says nothing of a hold, and a restore asked
        for is done as usual."""
        real = Path.unlink

        def unlink(path, missing_ok=False):
            if path.name == backup.MOVING:
                raise PermissionError("the note is held")
            return real(path, missing_ok=missing_ok)
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with mock.patch.object(Path, "unlink", unlink):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((backup._cut_off(self.folder)[0], len(self.lines())), ("written", 1))
        _code, listed = self.command("restore", "--list")
        _code, asked = self.command("restore", self.asked.name)
        self.assertNotIn("is not written down in", listed + asked)
        self.assertIn(f"The last copy put back: {self.asked.name}, on ", listed)
        self.assertIn("The service puts it back the next time it starts.", asked)
        last = backup.restore_state(self.folder)["last"]
        self.assertEqual((last["copy"], last["written_down"]), (self.asked.name, True))
        with mock.patch.object(Path, "unlink", unlink), \
                self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((len(self.lines()), len(self.set_aside()), backup.restore_state(self.folder)["refused"]),
                         (2, 2, None))

    @unittest.skipIf(resource is None or not hasattr(signal, "SIGXFSZ"), "a limit on a file's size is POSIX's")
    def test_a_line_the_disk_took_only_part_of_is_written_whole_at_the_next_start(self):
        """A disk that fills partway through the line: what went in of it is taken off again, the note of the move
        stays, and the next start with room writes the whole line, which reads as written and names the folder the
        store from before is in. It used to be joined to the part left behind, and could not be read, and the note
        was taken away all the same. A real limit on the file's size stands in for the full disk."""
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with room_for(40), self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        self.assertEqual(logs.output, [not_written_down(self.folder, self.asked.name, aside, "OSError")])
        self.assertEqual(((self.folder / backup.RESTORES).read_bytes(), self.note.exists()), (b"", True))
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)             # with room again
        self.assertEqual(logs.output, [written_down_now(self.asked.name, aside)])
        self.assertEqual([(line["copy"], line["set_aside"]) for line in self.lines()], [(self.asked.name, str(aside))])
        self.assertEqual((self.note.exists(), self.set_aside()), (False, [aside]))

    def test_a_going_back_stops_while_the_copy_put_back_before_is_not_written_down(self):
        """A newer version's update on the copy put back, and then this version again, while restores.log cannot be
        written: going back would write its note of the move over the one that says where the store from before the
        restore is. It stops and says why, and the store is left as it is. Once the line can be written, it goes back
        as usual."""
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_before_it_was_written_down(), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        made = self.updated()
        with cannot_be_written_down(), self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        why = not_yet_written_down(self.folder, self.asked.name, aside)
        self.assertEqual(logs.output, [
            not_written_down(self.folder, self.asked.name, aside),
            f"ERROR:parsica_chronicle.backup:this store holds layout {self.NEXT}, from a newer version of Chronicle, "
            f"and the copy the update made, {made.name}, could not be put back: {why}. The store is left as it is."])
        self.assertEqual((backup.layout_of(self.database), self.set_aside(), self.lines()), (self.NEXT, [aside], []))
        self.assertEqual(json.loads(self.note.read_text(encoding="utf-8"))["done"]["set_aside"], str(aside))
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)             # once it can be written
        self.assertEqual(logs.output[0], written_down_now(self.asked.name, aside))
        self.assertIn("This store is from a newer version of Chronicle", "\n".join(logs.output[1:]))
        restored, went_back = self.lines()
        self.assertEqual((restored["set_aside"], went_back["copy"], went_back["went_back_from"]),
                         (str(aside), made.name, self.NEXT))
        self.assertEqual((backup.layout_of(self.database), len(self.set_aside()), self.note.exists()),
                         (SCHEMA_VERSION, 2, False))

    def test_a_restore_done_before_is_not_done_again_once_a_later_line_is_written(self):
        """A note that asked for a restore and could not be taken away is known as done from the restore's own line
        in restores.log, wherever it is. It used to be known from the last line alone: once a going back was written
        down after it, the next start put the same copy back again, over the store the going back had put in
        place. Meanwhile chronicle restore does not list it as waiting, and calling it off says none was."""
        real = Path.unlink

        def unlink(path, missing_ok=False):
            if path.name == backup.PENDING:
                raise PermissionError("the note is held")
            return real(path, missing_ok=missing_ok)
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with mock.patch.object(Path, "unlink", unlink), self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)             # done and written down, and its note held
        made = self.updated()
        with mock.patch.object(Path, "unlink", unlink), cannot_be_written_down(), \
                self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)             # it goes back, and that line waits
        _code, out = self.command("restore", "--list")
        self.assertNotIn("Waiting to be put back", out)
        self.assertEqual(self.command("restore", "--cancel")[1], "No restore was waiting.\n")
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)             # the going back is written down
        restored, went_back = self.lines()
        self.assertEqual((restored["copy"], went_back["copy"], went_back["went_back_from"]),
                         (self.asked.name, made.name, self.NEXT))
        self.assertEqual((len(self.set_aside()), (self.folder / backup.PENDING).exists()), (2, False))
        self.assertEqual(backup.layout_of(self.database), SCHEMA_VERSION)

    def command(self, *argv):
        with redirect_stdout(io.StringIO()) as out:
            code = main([*argv, "--store", str(self.folder)])
        return code, out.getvalue()

    def two_stores(self, aside: Path, how: str) -> str:
        """What is said where a cut off left two stores, with how the first is put back."""
        return ("An earlier start was cut off while it put a copy back, after it had set the store aside, and a store "
                "was put in this folder since, by a command or by another version of Chronicle. The store from before "
                f"is whole in {aside}. {how} The store in use is set aside first and nothing is deleted. This is said "
                "at each start until that is done, or that folder is moved away. Until then no other copy is put back, "
                "and no start goes back to an update's copy by itself.")

    def test_a_store_made_in_the_folder_since_is_left_alone_and_the_one_set_aside_is_said_at_each_start(self):
        self.updated()
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        add_text(self.database, "Written to a store made since")    # a command, or a version from before this
        said = "ERROR:parsica_chronicle.backup:" + self.two_stores(
            aside, f"It holds layout {self.NEXT}, from a newer version of Chronicle than this one, which is the one "
                   f"that can put it back: with that version, chronicle restore {aside / backup.STORE_FILE}, then "
                   "restart the service.")
        for _start in range(2):
            with self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
                backup.prepare(self.folder, SCHEMA_VERSION)
            self.assertEqual(logs.output, [said])
        self.assertEqual((texts(self.database), self.set_aside(), self.lines()),
                         (["Written to a store made since"], [aside], []))
        backup.ask_restore(self.folder, str(aside / backup.STORE_FILE), self.NEXT)      # the way it names
        with self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            backup.prepare(self.folder, self.NEXT)
        self.assertEqual((texts(self.database)[-1], self.note.exists()), ("Written since the update", False))
        with self.assertNoLogs("parsica_chronicle.backup", level="ERROR"):
            backup.prepare(self.folder, self.NEXT)

    def test_a_copy_that_was_waiting_waits_on_while_two_stores_stand_so_the_first_is_never_lost_sight_of(self):
        """The second look of the review: the restore that was cut off was still waiting, and the start that found
        two stores put it back in the same breath. The note of the first move was written over, and after that
        nothing said where the store from before was."""
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        add_text(self.database, "Written to a store made since")    # a command opened the store before the next start
        how = f"To put it back: chronicle restore {aside / backup.STORE_FILE}, then restart the service."
        for _start in range(3):                                     # at each start, and not at the first alone
            with self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
                backup.prepare(self.folder, SCHEMA_VERSION)
            self.assertEqual(logs.output, [
                "ERROR:parsica_chronicle.backup:" + self.two_stores(aside, how),
                f"ERROR:parsica_chronicle.backup:a copy is waiting to be put back, {self.asked.name}. It waits while "
                f"the store from before is in {aside}: it is put back at the first start after that store is put "
                "back, or its folder is moved away."])
            self.assertEqual((texts(self.database), self.set_aside(), self.lines()),
                             (["Written to a store made since"], [aside], []))
            self.assertEqual([self.note.exists(), (self.folder / backup.PENDING).exists()], [True, True])
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the copy")
        _code, out = self.command("restore", "--list")              # the command says it as well
        self.assertIn(self.two_stores(aside, how), out.replace("\n", " "))
        _code, out = self.command("restore", self.asked.name)       # and that another copy named now waits
        self.assertIn("So the copy you named waits. To call it off: chronicle restore --cancel", out)
        self.assertNotIn("The service puts it back the next time it starts", out)
        _code, out = self.command("restore", str(aside / backup.STORE_FILE))            # the way it names
        self.assertIn("The service puts it back the next time it starts", out)
        with self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(len(logs.output), 1)                       # said once more, and then it is put back
        self.assertEqual(texts(self.database), ["The cart totals in cents", "Written since the copy"])
        made_since = [folder for folder in self.set_aside() if folder != aside]
        self.assertEqual([texts(folder / backup.STORE_FILE) for folder in made_since],
                         [["Written to a store made since"]])       # set aside, never deleted
        [line] = self.lines()
        self.assertEqual((line["copy"], line["set_aside"]), (backup.STORE_FILE, str(made_since[0])))
        self.assertEqual([self.note.exists(), (self.folder / backup.PENDING).exists()], [False, False])
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)

    def test_while_two_stores_stand_no_start_goes_back_by_itself(self):
        made = self.updated()
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        add_text(self.database, "Written to a store made since")
        set_layout(self.database, self.NEXT)                        # made by the newer version's own command
        with self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn(f"The copy the update made, {made.name}, is put back.", " ".join(logs.output))
        self.assertEqual((backup.layout_of(self.database), self.set_aside(), self.lines(), self.note.exists()),
                         (self.NEXT, [aside], [], True))

    def test_a_restore_that_another_version_finished_is_not_written_down_a_second_time_as_this_ones(self):
        """The second look of the review: a start of this version was cut off between the two moves, and then the
        last release started on the folder and put the copy back itself, ending every key. This version then took
        the copy for its own, and wrote a second line that said the keys were kept."""
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        shutil.copyfile(self.asked, self.database)                  # what a version without the note of the move does:
        (self.folder / ".restore.tmp").unlink()                     # the copy in, its own working file gone,
        (self.folder / backup.PENDING).unlink()                     # the ask taken away, and its own line written
        theirs = {"at": "2026-11-23T12:30:00Z", "copy": self.asked.name, "layout": SCHEMA_VERSION,
                  "grants_ended": 2, "set_aside": None}
        backup._add_line(self.folder / backup.RESTORES, theirs)
        how = f"To put it back: chronicle restore {aside / backup.STORE_FILE}, then restart the service."
        for _start in range(2):
            with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
                backup.prepare(self.folder, SCHEMA_VERSION)
            self.assertEqual(logs.output, ["ERROR:parsica_chronicle.backup:" + self.two_stores(aside, how)])
            self.assertEqual((self.lines(), self.note.exists(), self.set_aside()), ([theirs], True, [aside]))
        self.assertNotIn("were kept", self.command("restore")[1])
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the copy")

    def store_from_before_asked_for(self, shown_by: str) -> tuple[Path, bytes]:
        """Two stores, and the store from before asked for: a start was cut off between the two moves, and a store
        was put in the folder since. What shows the two is "the working file" that start left, or else "a line"
        another version wrote in restores.log since. Returns the folder of the store from before, and the note of
        the move as it stands."""
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        add_text(self.database, "Written to a store made since")
        if shown_by == "a line":
            (self.folder / ".restore.tmp").unlink()
            backup._add_line(self.folder / backup.RESTORES, {"at": "2026-11-23T12:30:00Z", "copy": self.asked.name,
                                                             "layout": SCHEMA_VERSION, "set_aside": None})
        backup.ask_restore(self.folder, str(aside / backup.STORE_FILE), SCHEMA_VERSION)
        return aside, self.note.read_bytes()

    def still_two(self, aside: Path, note: bytes, lines: int = 0) -> None:
        """What the next start finds where the two stores were left as they were: the same note, said again."""
        how = f"To put it back: chronicle restore {aside / backup.STORE_FILE}, then restart the service."
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(logs.output, ["ERROR:parsica_chronicle.backup:" + self.two_stores(aside, how)])
        self.assertEqual((self.note.read_bytes(), len(self.lines()), texts(self.database)),
                         (note, lines, ["Written to a store made since"]))
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the copy")

    def test_putting_the_store_from_before_back_that_fails_at_the_last_move_leaves_the_two_stores_as_they_were(self):
        """The first look of the review in the round before: the move that puts the store from before in its place
        failed, and the store in use went back, and with it the note of this move, which had taken the place of
        the earlier one, and the working file that showed the two. Nothing was deleted, but no start said any more
        where the store from before was, and another copy could be put back over it."""
        aside, note = self.store_from_before_asked_for("the working file")
        how = f"To put it back: chronicle restore {aside / backup.STORE_FILE}, then restart the service."
        with fails_when("the copy"), self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(logs.output, [
            "ERROR:parsica_chronicle.backup:" + self.two_stores(aside, how),
            "ERROR:parsica_chronicle.backup:the restore that was asked for was not done, and the store is as it was: "
            "the files could not be moved: PermissionError"])
        self.assertEqual((self.note.read_bytes(), (self.folder / ".restore.tmp").exists(), self.set_aside()),
                         (note, True, [aside]))
        for _start in range(2):                                     # said at each start, as before
            self.still_two(aside, note)
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)            # another copy still waits
        with self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((texts(self.database), self.lines(), self.note.read_bytes()),
                         (["Written to a store made since"], [], note))
        backup.ask_restore(self.folder, str(aside / backup.STORE_FILE), SCHEMA_VERSION)     # asked again, it is back
        with self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(texts(self.database), ["The cart totals in cents", "Written since the copy"])
        [made_since] = [folder for folder in self.set_aside() if folder != aside]
        self.assertEqual(texts(made_since / backup.STORE_FILE), ["Written to a store made since"])
        [line] = self.lines()
        self.assertEqual((line["copy"], line["set_aside"]), (backup.STORE_FILE, str(made_since)))
        self.assertEqual([self.note.exists(), (self.folder / ".restore.tmp").exists(),
                          (self.folder / backup.PENDING).exists()], [False, False, False])
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)

    def test_putting_the_store_from_before_back_that_fails_as_the_store_in_use_moves_leaves_the_two_stores(self):
        aside, note = self.store_from_before_asked_for("the working file")
        with fails_when("the store"), self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((self.note.read_bytes(), (self.folder / ".restore.tmp").exists(), self.set_aside()),
                         (note, True, [aside]))
        self.still_two(aside, note)

    def test_where_the_store_in_use_cannot_be_moved_back_either_its_note_stays_and_the_next_start_moves_it(self):
        """Two failures in a row. The note of the earlier move is not put back over this move's own, which says
        where the store in use is: put back, it would have the next start move the store from before into the
        store's place, and leave the store in use in a folder nothing names. The log names the store from before.
        This is the start's first steps alone (prepare): a whole start then opens a new, empty store, as after the
        same two failures in any restore."""
        aside, note = self.store_from_before_asked_for("the working file")
        how = f"To put it back: chronicle restore {aside / backup.STORE_FILE}, then restart the service."
        real = os.replace

        def replace(source, target):
            source, target = Path(source), Path(target)
            if source.name == ".restore.tmp" or (source.name == backup.STORE_FILE and target.parent == self.folder):
                raise PermissionError(13, "Permission denied", str(source))
            return real(source, target)
        with mock.patch.object(backup.os, "replace", replace), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertIn("ERROR:parsica_chronicle.backup:the store from before was not put back, and the store in use "
                      "could not be moved back from its set-aside folder either. The note of this move says where that "
                      f"is, and nothing else will say where the store from before is. It is whole in {aside}. {how}",
                      logs.output)
        [in_use] = [folder for folder in self.set_aside() if folder != aside]
        self.assertEqual((json.loads(self.note.read_text(encoding="utf-8"))["aside"], self.database.exists()),
                         (in_use.name, False))
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((texts(self.database), self.set_aside(), self.note.exists()),
                         (["Written to a store made since"], [aside], False))
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the copy")

    def test_where_a_line_written_since_shows_the_two_stores_a_put_back_that_fails_leaves_them_so(self):
        aside, note = self.store_from_before_asked_for("a line")
        with fails_when("the copy"), self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual((self.note.read_bytes(), (self.folder / ".restore.tmp").exists(), self.set_aside()),
                         (note, False, [aside]))                    # its own working file gone, as always
        self.still_two(aside, note, lines=1)

    def test_putting_the_store_from_before_back_refused_before_anything_moves_keeps_what_shows_the_two(self):
        """Taken away with the refusal, the working file was what showed two stores: the next start took the store
        in use for the copy the cut-off start was putting back, wrote that down in restores.log, and took the note
        away."""
        aside, note = self.store_from_before_asked_for("the working file")
        working = (self.folder / ".restore.tmp").read_bytes()
        with mock.patch.object(backup, "free_room", lambda where: 0), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(logs.output[-1], "ERROR:parsica_chronicle.backup:the restore that was asked for was not "
                         f"done, and the store is as it was: there is not room on the disk to put {backup.STORE_FILE} "
                         "back beside the store it replaces")
        self.assertEqual(((self.folder / ".restore.tmp").read_bytes(), self.note.read_bytes()), (working, note))
        self.still_two(aside, note)

    def test_a_working_file_that_shows_the_two_stores_and_could_not_be_written_is_made_again_empty(self):
        """The fourth look of the review: made again by its own name, it was refused just as the working file was,
        and the next start took the store in use for the copy the cut-off start was putting back."""
        aside, note = self.store_from_before_asked_for("the working file")
        real = backup.private.create

        def create(path):
            if Path(path).name == ".restore.tmp":
                raise PermissionError(13, "Permission denied", str(path))
            return real(path)
        with mock.patch.object(backup.private, "create", create), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(((self.folder / ".restore.tmp").read_bytes(), self.note.read_bytes()), (b"", note))
        self.still_two(aside, note)

    def test_where_the_working_file_that_shows_the_two_cannot_be_made_again_the_start_says_so(self):
        aside, note = self.store_from_before_asked_for("the working file")
        how = f"To put it back: chronicle restore {aside / backup.STORE_FILE}, then restart the service."
        real_create, real_replace = backup.private.create, backup.private.replace

        def create(path):                                           # refused by its name, as where another program
            if Path(path).name == ".restore.tmp":                   # holds that name on Windows, however it is made
                raise PermissionError(13, "Permission denied", str(path))
            return real_create(path)

        def replace(where, data):
            if Path(where).name == ".restore.tmp":
                raise PermissionError(13, "Permission denied", str(where))
            return real_replace(where, data)
        with mock.patch.object(backup.private, "create", create), \
                mock.patch.object(backup.private, "replace", replace), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertIn("ERROR:parsica_chronicle.backup:the store from before was not put back, and the file that "
                      "shows two stores stand could not be made again (PermissionError), so the next start may write "
                      "down the restore that was cut off as if it were done, and stop saying where the store from "
                      f"before is. It is whole in {aside}. {how}", logs.output)
        self.assertEqual(((self.folder / ".restore.tmp").exists(), self.note.read_bytes()), (False, note))

    def test_where_the_note_cannot_be_written_again_the_start_says_where_the_store_from_before_is(self):
        aside, note = self.store_from_before_asked_for("the working file")
        how = f"To put it back: chronicle restore {aside / backup.STORE_FILE}, then restart the service."
        real = backup.private.replace

        def replace(where, data):
            if Path(where).name == backup.MOVING and data == note:
                raise PermissionError(13, "Permission denied", str(where))
            return real(where, data)
        with fails_when("the copy"), mock.patch.object(backup.private, "replace", replace), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(logs.output, [
            "ERROR:parsica_chronicle.backup:" + self.two_stores(aside, how),
            "ERROR:parsica_chronicle.backup:the store from before was not put back, and the note that says where it is "
            f"could not be put back as it was (PermissionError), so no later start says where it is. It is whole in "
            f"{aside}. {how}",
            "ERROR:parsica_chronicle.backup:the restore that was asked for was not done, and the store is as it was: "
            "the files could not be moved: PermissionError"])
        self.assertEqual((self.note.exists(), texts(self.database), self.set_aside()),
                         (False, ["Written to a store made since"], [aside]))
        self.assertEqual(texts(aside / backup.STORE_FILE)[-1], "Written since the copy")

    def test_where_this_moves_note_alone_cannot_be_taken_away_the_earlier_note_is_put_back_all_the_same(self):
        """The fourth look of the review: the store in use was back in its place, and only the note of this move
        could not be taken away. Taken for a store not moved back, that note stayed, and the next start, finding
        the store in its place, took it away and said nothing."""
        aside, note = self.store_from_before_asked_for("the working file")
        real = Path.unlink

        def unlink(path, missing_ok=False):
            if path.name == backup.MOVING:
                raise PermissionError(13, "Permission denied", str(path))
            return real(path, missing_ok=missing_ok)
        for moving in ("the copy", "the store"):
            with self.subTest(failed=moving):
                with fails_when(moving), mock.patch.object(Path, "unlink", unlink), \
                        self.assertLogs("parsica_chronicle.backup", level="ERROR"):
                    backup.prepare(self.folder, SCHEMA_VERSION)
                self.assertEqual((self.note.read_bytes(), self.set_aside()), (note, [aside]))
                self.still_two(aside, note)
                backup.ask_restore(self.folder, str(aside / backup.STORE_FILE), SCHEMA_VERSION)

    def test_a_start_killed_while_it_puts_the_store_from_before_back_leaves_the_next_start_to_finish_it(self):
        """The note of the earlier move is gone with this move's own, but the ask still waits."""
        aside, _note = self.store_from_before_asked_for("the working file")
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(texts(self.database), ["The cart totals in cents", "Written since the copy"])
        [made_since] = [folder for folder in self.set_aside() if folder != aside]
        self.assertEqual(texts(made_since / backup.STORE_FILE), ["Written to a store made since"])
        [line] = self.lines()
        self.assertEqual((line["copy"], line["set_aside"]), (backup.STORE_FILE, str(made_since)))
        self.assertEqual([self.note.exists(), (self.folder / backup.PENDING).exists()], [False, False])

    def fails_before_the_store_in_use_moves(self, failing) -> None:
        aside, note = self.store_from_before_asked_for("the working file")
        with failing, self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(((self.folder / ".restore.tmp").exists(), self.note.read_bytes(), self.set_aside()),
                         (True, note, [aside]))
        self.still_two(aside, note)

    def test_where_the_keys_cannot_be_settled_in_the_store_from_before_the_two_stores_stay(self):
        self.fails_before_the_store_in_use_moves(mock.patch.object(
            backup, "_keys_into", side_effect=backup.BackupError("the keys could not be ended")))

    def test_where_the_note_of_this_move_cannot_be_written_the_two_stores_stay(self):
        real = backup._write_private

        def write(where, text):
            if Path(where).name == backup.MOVING:
                raise PermissionError(13, "Permission denied", str(where))
            return real(where, text)
        self.fails_before_the_store_in_use_moves(mock.patch.object(backup, "_write_private", write))

    def test_a_line_written_before_the_move_is_never_taken_for_one_written_since(self):
        earlier = {"at": "2026-11-20T09:00:00Z", "copy": "chronicle-2026-11-19.db", "layout": SCHEMA_VERSION,
                   "set_aside": None}
        backup._add_line(self.folder / backup.RESTORES, earlier)
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_before_it_was_written_down(), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(json.loads(self.note.read_text(encoding="utf-8"))["lines"], 1)
        with self.assertLogs("parsica_chronicle.backup", level="WARNING") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertIn("It is written down now.", logs.output[0])
        self.assertEqual(([line["copy"] for line in self.lines()], self.note.exists()),
                         (["chronicle-2026-11-19.db", self.asked.name], False))

    def test_a_store_that_cannot_be_moved_back_stops_the_start_and_is_tried_again_at_the_next(self):
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        with mock.patch.object(backup.os, "replace", side_effect=PermissionError("not allowed")), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs, self.assertRaises(PermissionError):
            create_app(make_config(str(self.folder)))
        self.assertEqual(logs.output, [
            "ERROR:parsica_chronicle.backup:an earlier start was cut off after it set the store aside, and the store "
            f"could not be moved back from {aside} (PermissionError). Nothing was deleted: it is whole in that folder."])
        self.assertEqual((self.database.exists(), self.note.exists()), (False, True))   # no empty store was made
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual(texts(self.database), ["The cart totals in cents"])

    def test_with_the_set_aside_store_gone_and_none_in_its_place_the_start_stops_and_makes_no_empty_one(self):
        """The second look of the review: the going back was cut off between the two moves, the set-aside folder
        was moved away, and the next start took the note away, made a new, empty store and ran on it."""
        self.updated()
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        [aside] = self.set_aside()
        holder = Path(temp_store_path())                            # its own folder, so two runs at once never share it
        self.addCleanup(shutil.rmtree, holder, True)
        elsewhere = holder / f"kept-elsewhere-{aside.name}"
        shutil.move(str(aside), str(elsewhere))
        for _start in range(2):
            with self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs, \
                    self.assertRaises(FileNotFoundError):
                create_app(make_config(str(self.folder)))
            self.assertEqual(logs.output, [
                f"ERROR:parsica_chronicle.backup:an earlier start was cut off after it set the store aside in {aside}, "
                "and that store is not there now, so this folder has no store. This start does not make a new, empty "
                "one in its place. Put that folder back as it was and start again. To start on a new, empty store all "
                f"the same, take the note of that move away first: {self.note}"])
            self.assertEqual([self.note.exists(), self.database.exists(), (self.folder / ".restore.tmp").exists()],
                             [True, False, False])
        shutil.move(str(elsewhere), str(aside))                     # put back as it was, the next start is whole
        with self.assertLogs("parsica_chronicle.backup", level="WARNING"):
            app = create_app(make_config(str(self.folder)))
        self.assertEqual(len(app.state.store.records_recent(limit=10)), 2)
        self.assertEqual((len(self.lines()), self.note.exists()), (1, False))

    def test_with_the_set_aside_store_gone_a_person_who_takes_the_note_away_starts_on_an_empty_store(self):
        self.updated()
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        shutil.rmtree(self.folder / backup.SET_ASIDE)
        self.note.unlink()
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            app = create_app(make_config(str(self.folder)))
        self.assertEqual(app.state.store.records_recent(limit=10), [])

    def test_with_the_set_aside_store_gone_a_copy_that_is_waiting_takes_the_stores_place(self):
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        shutil.rmtree(self.folder / backup.SET_ASIDE)
        app = create_app(make_config(str(self.folder)))
        self.assertEqual([r["text"] for r in app.state.store.records_recent(limit=10)], ["The cart totals in cents"])
        [line] = self.lines()
        self.assertEqual((line["copy"], line["set_aside"], self.note.exists()), (self.asked.name, None, False))

    def test_with_the_set_aside_folder_moved_away_and_a_store_in_its_place_the_note_is_taken_away(self):
        """The other way out of two stores: the folder of the first is moved away, and the store in use stays."""
        self.updated()
        with killed_when("the copy"), self.assertRaises(Killed):
            backup.prepare(self.folder, SCHEMA_VERSION)
        add_text(self.database, "Written to a store made since")
        shutil.rmtree(self.folder / backup.SET_ASIDE)
        with self.assertNoLogs("parsica_chronicle.backup", level="WARNING"):
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertEqual([self.note.exists(), texts(self.database), (self.folder / ".restore.tmp").exists()],
                         [False, ["Written to a store made since"], False])

    def test_a_note_of_the_move_that_cannot_be_written_stops_the_move_before_anything_moves(self):
        backup.ask_restore(self.folder, self.asked.name, SCHEMA_VERSION)
        real = backup._write_private

        def write(where, text):
            if Path(where).name == backup.MOVING:
                raise PermissionError("not allowed")
            return real(where, text)
        with mock.patch.object(backup, "_write_private", write), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR") as logs:
            backup.prepare(self.folder, SCHEMA_VERSION)
        self.assertIn("the restore that was asked for was not done, and the store is as it was: the files could not "
                      "be moved: PermissionError", logs.output[0])
        self.assertEqual((texts(self.database)[-1], self.set_aside(), self.note.exists()),
                         ("Written since the copy", [], False))
        self.assertFalse((self.folder / ".restore.tmp").exists())


# ---------------------------------------------------------------------- room on the disk, and what /health says

class RoomTests(unittest.TestCase):
    def test_a_copy_that_would_not_fit_is_not_begun(self):
        folder = a_store("The cart totals in cents")
        with mock.patch.object(backup, "free_room", lambda where: backup.store_size(folder)), \
                self.assertRaises(backup.BackupError) as caught:
            backup.make(folder, "chronicle-2026-11-23.db")
        self.assertIn("there is not room on the disk for a copy", str(caught.exception))
        self.assertEqual(list(backup.folder(folder).iterdir()), [])

    def test_health_says_how_copies_are_made_how_full_the_disk_is_and_why_a_copy_failed(self):
        folder = a_store("The cart totals in cents")
        keeper = backup.Keeper(folder, "rolling")
        with mock.patch.object(backup, "make", side_effect=backup.BackupError("the disk is full")), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR"):
            keeper.look()
        said = backup.health(folder, "rolling", keeper)
        self.assertEqual((said["policy"], said["failed"]), ("rolling", "the disk is full"))
        self.assertGreater(said["disk"]["total_bytes"], 0)
        self.assertIn("percent_used", said["disk"])
        keeper.look()
        said = backup.health(folder, "rolling", keeper)
        self.assertEqual((said["failed"], said["daily"]), (None, 1))

    def test_health_carries_the_copies_on_every_service(self):
        health = TestClient(create_app(make_config())).get("/health", headers=AUTH).json()
        self.assertEqual(health["backups"]["policy"], "manual")
        self.assertEqual(health["downloads"], {"count": 0, "last": None})
        here = create_app(make_config(), local=LocalMode(hosts=local.HOSTS, stop=lambda: None, port=24766))
        health = TestClient(here, base_url="http://127.0.0.1:24766").get("/health", headers=AUTH).json()
        self.assertIn("restore", health["backups"])
        self.assertNotIn("downloads", health)                                  # a local service hands none out


# ---------------------------------------------------------------------- a copy to download

def an_issued_token(app) -> str:
    """An access token from the OAuth door, as ChatGPT or Claude would hold one."""
    store, config = app.state.store, app.state.config
    redirect = "https://claude.ai/api/mcp/auth_callback"
    client = oauth.get_client(store, oauth.register_client(store, {"redirect_uris": [redirect],
                                                                   "client_name": "Claude"})["client_id"])
    verifier = "v" * 50
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    code = oauth.issue_code(store, client, redirect, challenge, oauth.SCOPE, oauth.resource_id(config))
    return oauth.exchange_code(store, client, code, verifier, redirect)["access_token"]


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.folder = a_store("The cart totals in cents", "Billing retries twice")
        self.app = create_app(make_config(str(self.folder)))
        self.client = TestClient(self.app)

    def test_the_token_in_a_header_gets_a_whole_checked_copy_to_save(self):
        for headers in (AUTH, {"X-Auth-Token": TOKEN}):
            with self.subTest(headers=list(headers)):
                answer = self.client.get("/backup", headers=headers)
                self.assertEqual(answer.status_code, 200)
                self.assertEqual(answer.headers["content-type"], "application/vnd.sqlite3")
                self.assertEqual(answer.headers["cache-control"], "no-store")
                self.assertRegex(answer.headers["content-disposition"],
                                 r'^attachment; filename="chronicle-\d{4}-\d{2}-\d{2}T\d{6}Z\.db"$')
                self.assertEqual(int(answer.headers["content-length"]), len(answer.content))
                saved = Path(temp_store_path()) / "saved.db"
                saved.write_bytes(answer.content)
                with closing(sqlite3.connect(saved)) as conn:
                    self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
                self.assertEqual(texts(saved), ["The cart totals in cents", "Billing retries twice"])
                self.assertEqual(backup.layout_of(saved), SCHEMA_VERSION)

    def test_every_copy_handed_out_is_written_down_with_when_and_how_big_and_nothing_else(self):
        sizes = [len(self.client.get("/backup", headers=AUTH).content) for _ in range(2)]
        lines = [json.loads(line) for line in (self.folder / backup.DOWNLOADS).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([sorted(line) for line in lines], [["at", "bytes"], ["at", "bytes"]])
        self.assertEqual([line["bytes"] for line in lines], sizes)
        self.assertRegex(lines[0]["at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        if os.name == "nt":                                                    # a list of its own, its owner's
            self.assertTrue(owner_only(self.folder / backup.DOWNLOADS))
        else:
            self.assertEqual(stat.S_IMODE((self.folder / backup.DOWNLOADS).stat().st_mode), 0o600)
        downloads = self.client.get("/health", headers=AUTH).json()["downloads"]
        self.assertEqual((downloads["count"], downloads["last"]["bytes"]), (2, sizes[1]))

    def test_nothing_is_left_behind(self):
        self.client.get("/backup", headers=AUTH)
        self.assertEqual(working_files(self.folder), [])
        self.assertEqual(backup.summary(self.folder)["own"] + backup.summary(self.folder)["asked"], 0)

    def test_the_copy_leaves_its_folder_as_soon_as_it_is_open(self):
        # However a download ends, a caller that goes away or a service that stops, the copy leaves nothing behind:
        # its file is out of the folder from the start, and its room comes back when it is closed.
        handle, size, working = backup.open_download(self.folder)
        try:
            if os.name == "posix":
                self.assertFalse(working.exists())
                self.assertEqual(working_files(self.folder), [])
            self.assertEqual(len(handle.read()), size)                         # and it is read all the same
        finally:
            backup.close_download(handle, working)
            backup.close_download(handle, working)                             # safe twice
        self.assertFalse(working.exists())

    def test_no_other_door_opens_it(self):
        basic = base64.b64encode(f"anyone:{TOKEN}".encode()).decode()
        issued = an_issued_token(self.app)
        self.assertEqual(self.client.get("/health", headers={"Authorization": f"Bearer {issued}"}).status_code, 200)
        for name, call in (("no token", lambda: self.client.get("/backup")),
                           ("a wrong token", lambda: self.client.get("/backup", headers={
                               "Authorization": "Bearer " + "x" * 43})),
                           ("the browser's login", lambda: self.client.get("/backup", headers={
                               "Authorization": f"Basic {basic}"})),
                           ("a token the OAuth door issued", lambda: self.client.get("/backup", headers={
                               "Authorization": f"Bearer {issued}"}))):
            with self.subTest(name=name):
                self.assertEqual(call().status_code, 401)
        self.assertEqual(self.client.get(f"/t/{TOKEN}/backup").status_code, 404)    # never the token in the path
        self.assertEqual(self.client.post("/backup", headers=AUTH).status_code, 405)
        self.assertFalse((self.folder / backup.DOWNLOADS).exists())

    def test_a_copy_that_would_not_fit_anywhere_is_refused(self):
        with mock.patch.object(backup, "free_room", lambda where: 0):
            answer = self.client.get("/backup", headers=AUTH)
        self.assertEqual(answer.status_code, 507)
        self.assertIn("there is not room on the disk for a copy", answer.text)
        self.assertFalse((self.folder / backup.DOWNLOADS).exists())
        self.assertEqual(working_files(self.folder), [])

    def test_a_copy_that_cannot_be_written_down_is_not_handed_out(self):
        with mock.patch.object(backup, "note_download", side_effect=OSError("read-only")):
            answer = self.client.get("/backup", headers=AUTH)
        self.assertEqual(answer.status_code, 507)
        self.assertIn("could not be written down", answer.text)
        self.assertNotIn(b"SQLite format 3", answer.content)
        self.assertEqual(working_files(self.folder), [])

    def test_a_local_service_has_no_such_door(self):
        here = create_app(make_config(), local=LocalMode(hosts=local.HOSTS, stop=lambda: None, port=24766))
        answer = TestClient(here, base_url="http://127.0.0.1:24766").get("/backup", headers=AUTH)
        self.assertEqual(answer.status_code, 404)

    def test_the_token_never_reaches_the_log(self):
        with self.assertLogs("parsica_chronicle.access", level="INFO") as captured:
            self.client.get("/backup", headers=AUTH)
            self.client.get("/backup", headers={"X-Auth-Token": TOKEN})
        joined = "\n".join(captured.output)
        self.assertNotIn(TOKEN, joined)
        self.assertIn("GET /backup 200", joined)


# ---------------------------------------------------------------------- the container's start

def render_env(store: str, **extra: str) -> dict[str, str]:
    """What Render hands the container: its own variables, the port, the token, and the Dockerfile's settings."""
    return {"RENDER": "true", "RENDER_EXTERNAL_HOSTNAME": RENDER_HOST, "PORT": "10000",
            "CHRONICLE_STORE_PATH": store, "CHRONICLE_TOKENS": TOKEN, **extra}


class HostingServiceTests(unittest.TestCase):
    def test_on_render_the_hostname_and_the_daily_copies_are_settled(self):
        env = render_env("/data")
        self.assertEqual(cloud.hosting_service(env), "render")
        settled = cloud.settled(env)
        self.assertEqual((settled["CHRONICLE_HOST"], settled["CHRONICLE_BACKUPS"]), (RENDER_HOST, "rolling"))
        self.assertEqual(env.get("CHRONICLE_HOST"), None)                    # the container's own is not changed

    def test_what_a_person_set_stands(self):
        settled = cloud.settled(render_env("/data", CHRONICLE_HOST="journal.example.com", CHRONICLE_BACKUPS="all"))
        self.assertEqual((settled["CHRONICLE_HOST"], settled["CHRONICLE_BACKUPS"]), ("journal.example.com", "all"))

    def test_anywhere_else_the_hostname_is_the_persons_to_set(self):
        env = {"CHRONICLE_STORE_PATH": "/data", "RENDER_EXTERNAL_HOSTNAME": RENDER_HOST}   # no RENDER=true
        self.assertIsNone(cloud.hosting_service(env))
        self.assertNotIn("CHRONICLE_HOST", cloud.settled(env))
        self.assertEqual(cloud.settled(env)["CHRONICLE_BACKUPS"], "rolling")

    def test_the_port_is_the_one_the_hosting_service_names(self):
        self.assertEqual(cloud.port({}), cloud.DEFAULT_PORT)
        self.assertEqual(cloud.port({"PORT": "10000"}), 10000)
        for wrong in ("ten", "0", "70000"):
            with self.subTest(wrong=wrong), self.assertRaises(cloud.CloudError):
                cloud.port({"PORT": wrong})


class CloudRunTests(unittest.TestCase):
    def setUp(self):
        self.served = []
        for patcher in (mock.patch.object(cloud, "SERVE", lambda app, port: self.served.append((app, port))),
                        mock.patch("logging.basicConfig")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_it_serves_on_the_hosting_services_port_with_its_hostname_and_daily_copies(self):
        store = temp_store_path()
        with self.assertLogs("parsica_chronicle.cloud", level="INFO") as logged:
            self.assertEqual(cloud.run(render_env(store)), 0)
        [(app, port)] = self.served
        self.assertEqual(port, 10000)
        self.assertEqual((app.state.config.host, app.state.config.backups), (RENDER_HOST, "rolling"))
        self.assertEqual(app.state.keeper.policy, "rolling")
        found = TestClient(app).get("/.well-known/oauth-authorization-server").json()
        self.assertEqual(found["issuer"], f"https://{RENDER_HOST}")            # the sign-in page for ChatGPT and Claude
        said = "\n".join(logged.output)
        self.assertIn("starting in a container at render: port 10000", said)
        self.assertNotIn(TOKEN, said)

    def test_the_token_is_never_taken_in_an_address(self):
        with self.assertLogs("parsica_chronicle.cloud", level="INFO"):
            cloud.run(render_env(temp_store_path()))
        [(app, _port)] = self.served
        client = TestClient(app)
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        for method, route in (("POST", "mcp"), ("GET", "health"), ("POST", "hooks/start"), ("POST", "hooks/turn"),
                              ("POST", "hooks/end")):
            with self.subTest(route=route):
                self.assertEqual(client.request(method, f"/t/{TOKEN}/{route}", json=ping).status_code, 404)
        self.assertEqual(client.post("/mcp", json=ping, headers=AUTH).status_code, 200)    # a header still opens it
        self.assertEqual(client.get("/health", headers=AUTH).status_code, 200)

    def test_without_a_token_it_does_not_start_and_says_why(self):
        env = render_env(temp_store_path())
        del env["CHRONICLE_TOKENS"]
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(main(["cloud", "run"]), 2)
        self.assertIn("CHRONICLE_TOKENS is not set", err.getvalue())
        self.assertEqual(self.served, [])


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class StopTests(unittest.TestCase):
    """How chronicle cloud run ends when the hosting service asks it to stop: Fly.io with SIGINT, Render and Docker
    with SIGTERM. Each case is a child process running the real command and the real server on 127.0.0.1, with a
    stand-in in Chronicle's app's place that has its lifespan alone; once started, the process raises the signal on
    itself, as one from outside arrives (os.kill could not send SIGINT to a child on Windows). The five run at once.

    uvicorn takes the signal, shuts down, then raises it again: under Python's own handlers a KeyboardInterrupt and
    its traceback for SIGINT, and an end by the signal for SIGTERM (as a real run on Fly.io showed)."""

    CHILD = """if True:
        import asyncio, signal, sys
        import uvicorn
        from parsica_chronicle import app as app_module, cloud
        from parsica_chronicle.__main__ import main

        number, times, end, early = getattr(signal, sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4] == "early"

        async def stand_in(scope, receive, send):
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    raise_it = lambda: [signal.raise_signal(number) for _ in range(times)]
                    asyncio.get_running_loop().call_later(0.2, raise_it)
                    await send({"type": "lifespan.startup.complete"})
                elif message["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown." + end})
                    return

        if early:                                  # the stop comes before uvicorn has taken the signals
            serve = uvicorn.Server.serve
            async def serve_after_a_stop(self, sockets=None):
                signal.raise_signal(number)
                await serve(self, sockets)
            uvicorn.Server.serve = serve_after_a_stop
        app_module.create_app = lambda *args, **kwargs: stand_in
        cloud.ADDRESS = "127.0.0.1"
        status = main(["cloud", "run"])
        print("the handlers as before:", signal.getsignal(signal.SIGINT) is signal.default_int_handler
              and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL)
        sys.exit(status)
    """
    CASES = {"SIGINT": ("SIGINT", 1, "complete", "late"), "SIGTERM": ("SIGTERM", 1, "complete", "late"),
             "a second SIGINT": ("SIGINT", 2, "complete", "late"),
             "a shutdown that fails": ("SIGTERM", 1, "failed", "late"),
             "a stop before uvicorn has the signals": ("SIGTERM", 0, "complete", "early")}

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix="chronicle-stop-"))
        children = {}
        for case, (name, times, end, when) in cls.CASES.items():
            env = bare_env(PATH=os.environ.get("PATH", ""), PYTHONPATH=os.environ.get("PYTHONPATH", ""),
                           PORT=str(free_port()), CHRONICLE_STORE_PATH=str(cls.folder / str(len(children))),
                           CHRONICLE_TOKENS=TOKEN)
            children[case] = subprocess.Popen([sys.executable, "-c", cls.CHILD, name, str(times), end, when], env=env,
                                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                                              errors="replace")
        cls.ended = {}
        for case, child in children.items():
            try:
                said, _ = child.communicate(timeout=120)
            except subprocess.TimeoutExpired:
                child.kill()
                said = child.communicate()[0] + "\n(still running after 120 seconds, so ended by the test)"
            cls.ended[case] = (child.returncode, said)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def test_a_stop_asked_with_either_signal_ends_with_0_and_no_traceback(self):
        for case in ("SIGINT", "SIGTERM"):
            with self.subTest(case=case):
                code, said = self.ended[case]
                self.assertEqual(code, 0, said)
                self.assertIn("Application shutdown complete.", said)     # the app's own shutdown ran
                self.assertIn(f"stopped cleanly, as the hosting service asked ({case})", said)
                self.assertNotIn("Traceback", said)
                self.assertNotIn("KeyboardInterrupt", said)
                self.assertIn("the handlers as before: True", said)       # the process's own, put back

    def test_a_stop_that_comes_before_the_server_has_the_signals_stops_it_as_it_starts(self):
        code, said = self.ended["a stop before uvicorn has the signals"]
        self.assertEqual(code, 0, said)
        self.assertIn("Application shutdown complete.", said)
        self.assertIn("stopped cleanly, as the hosting service asked (SIGTERM)", said)
        self.assertNotIn("Traceback", said)

    def test_a_second_sigint_stops_it_at_once_and_it_says_it_was_not_in_order(self):
        """uvicorn takes a second SIGINT as "stop at once", and skips the app's own shutdown."""
        code, said = self.ended["a second SIGINT"]
        self.assertEqual(code, 2, said)
        self.assertIn("chronicle: it was stopped at once, by a second stop signal, before it had shut down in order",
                      said)
        self.assertNotIn("Application shutdown complete.", said)
        self.assertNotIn("stopped cleanly", said)
        self.assertNotIn("Traceback", said)

    def test_a_shutdown_that_fails_is_no_clean_stop(self):
        code, said = self.ended["a shutdown that fails"]
        self.assertEqual(code, 2, said)
        self.assertIn("Application shutdown failed.", said)
        self.assertIn("chronicle: its own shutdown failed, so it did not stop in order: the lines above say why", said)
        self.assertNotIn("stopped cleanly", said)
        self.assertNotIn("Traceback", said)


class RunAsTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(temp_store_path())
        self.given, self.became = [], []
        for name, value in (("IS_ROOT", lambda: True),
                            ("ACCOUNT", lambda name: {"chronicle": (10001, 10001, "/nonexistent"),
                                                      "root": (0, 0, "/root")}[name]),
                            ("GIVE", lambda folder, uid, gid: self.given.append((folder, uid, gid))),
                            ("BECOME", lambda uid, gid, home: self.became.append((uid, gid, home)))):
            patcher = mock.patch.object(cloud, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def env(self, **extra):
        return {"CHRONICLE_STORE_PATH": str(self.store), "CHRONICLE_RUN_AS": "chronicle", **extra}

    def test_root_gives_the_store_folder_away_and_becomes_the_account(self):
        self.assertEqual(cloud.run_as(self.env()), "chronicle")
        self.assertEqual(self.given, [(self.store, 10001, 10001)])
        self.assertEqual(self.became, [(10001, 10001, "/nonexistent")])

    def test_nothing_is_done_unless_root_is_asked_to(self):
        self.assertIsNone(cloud.run_as({"CHRONICLE_STORE_PATH": str(self.store)}))
        with mock.patch.object(cloud, "IS_ROOT", lambda: False):
            self.assertIsNone(cloud.run_as(self.env()))
        self.assertEqual((self.given, self.became), ([], []))

    def test_an_account_that_cannot_be_used_is_refused_before_anything_changes(self):
        for named, said in (("root", "which is root"), ("nobody-here", "has no such account"),
                            ("Robert'); --", "must be an account's name")):
            with self.subTest(named=named), self.assertRaises(cloud.CloudError) as caught:
                cloud.run_as(self.env(CHRONICLE_RUN_AS=named))
            self.assertIn(said, str(caught.exception))
        self.assertEqual((self.given, self.became), ([], []))

    def test_every_command_stops_being_root_before_it_reads_a_setting(self):
        order = []
        with mock.patch.object(cloud, "run_as", lambda env: order.append("run_as")), \
                mock.patch.object(backup, "cmd_backup", lambda args: order.append("backup") or 0):
            self.assertEqual(main(["backup", "--store", str(self.store)]), 0)
        self.assertEqual(order, ["run_as", "backup"])

    def test_a_command_that_cannot_stop_being_root_does_not_run(self):
        with mock.patch.object(cloud, "run_as", side_effect=cloud.CloudError("no such account")), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(main(["token"]), 2)
            self.assertEqual(main(["hook", "start"]), bridge.HOOK_MISTAKE)
        self.assertIn("chronicle: no such account", err.getvalue())

    def test_the_store_folder_is_given_away_whole_once(self):
        (self.store / "backups").mkdir()
        (self.store / "chronicle.db").write_bytes(b"")
        (self.store / "backups" / "chronicle-2026-11-23.db").write_bytes(b"")
        mine = os.stat(self.store).st_uid
        with mock.patch("os.chown", create=True) as chown:                    # a container's; Windows has none
            cloud._give(self.store, mine, os.stat(self.store).st_gid)          # already the account's: nothing
            self.assertEqual(chown.call_count, 0)
            cloud._give(self.store, mine + 1, 4242)
        given = sorted(str(call.args[0]) for call in chown.call_args_list)
        self.assertEqual(given, sorted([str(self.store), str(self.store / "backups"), str(self.store / "chronicle.db"),
                                        str(self.store / "backups" / "chronicle-2026-11-23.db")]))
        self.assertTrue(all(call.args[1:3] == (mine + 1, 4242) for call in chown.call_args_list))


# ---------------------------------------------------------------------- the files a hosting service reads

def lines_of(name: str) -> list[str]:
    return [line.strip() for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")]


def version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text))


def within(pinned: str, bounds: str) -> bool:
    """Whether a pinned version is inside bounds written as pyproject.toml writes them: >=1.15,<2 and the like."""
    for bound in filter(None, (part.strip() for part in bounds.split(","))):
        op, wanted = re.fullmatch(r"(>=|<|<=|>|==)\s*(\S+)", bound).groups()
        have, want = version(pinned), version(wanted)
        if not {">=": have >= want, "<": have < want, "<=": have <= want, ">": have > want, "==": have == want}[op]:
            return False
    return True


class DeployFileTests(unittest.TestCase):
    def setUp(self):
        self.dockerfile = lines_of("Dockerfile")
        self.render = (ROOT / "render.yaml").read_text(encoding="utf-8")

    def store_path(self) -> str:
        env = " ".join(line for line in self.dockerfile if line.startswith(("ENV", "CHRONICLE_", "PYTHONPATH")))
        return re.search(r"CHRONICLE_STORE_PATH=(\S+)", env).group(1)

    def test_the_container_runs_the_cloud_form_of_the_service_as_an_account_that_is_not_root(self):
        self.assertEqual(self.dockerfile[0], "FROM python:3.13-slim")
        self.assertEqual(self.dockerfile[-1], 'CMD ["python", "-m", "parsica_chronicle", "cloud", "run"]')
        self.assertEqual(self.store_path(), "/data")
        joined = "\n".join(self.dockerfile)
        self.assertIn("CHRONICLE_RUN_AS=chronicle", joined)
        self.assertRegex(joined, r"useradd .*--shell /usr/sbin/nologin chronicle")
        self.assertNotRegex(joined, r"(?m)^USER\s+(root|0)\b")

    def test_the_container_installs_only_pinned_checked_packages_and_holds_no_secret(self):
        joined = "\n".join(self.dockerfile)
        self.assertIn("python -m pip install --require-hashes -r deploy/requirements.txt", joined)
        copied = [line.split()[1:-1] for line in self.dockerfile if line.startswith("COPY")]
        self.assertEqual(copied, [["deploy/requirements.txt"], ["LICENSE", "NOTICE"], ["src"]])
        self.assertNotRegex(joined, r"CHRONICLE_TOKENS|API_KEY|SECRET|PASSWORD")

    def test_every_package_is_pinned_with_its_hashes_inside_the_bounds_pyproject_gives(self):
        pins, hashes, name = {}, {}, None
        for line in lines_of("deploy/requirements.txt"):
            found = re.match(r"^([a-z0-9_.-]+)==(\S+)", line)
            if found:
                name = found.group(1)
                pins[name], hashes[name] = found.group(2), 0
            else:
                self.assertTrue(line.startswith("--hash=sha256:"), line)
                hashes[name] += 1
        self.assertTrue(all(count > 0 for count in hashes.values()), hashes)
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        wanted = list(project["dependencies"]) + project["optional-dependencies"]["anthropic"] \
            + project["optional-dependencies"]["openai"]
        for requirement in wanted:
            package, bounds = re.fullmatch(r"([A-Za-z0-9_.-]+)\s*(.*)", requirement).groups()
            with self.subTest(package=package):
                self.assertIn(package.lower(), pins)
                self.assertTrue(within(pins[package.lower()], bounds), (pins[package.lower()], bounds))

    def test_only_what_the_container_needs_goes_to_its_builder(self):
        ignored = lines_of(".dockerignore")
        self.assertEqual(ignored[0], "*")
        self.assertEqual([line for line in ignored if line.startswith("!")],
                         ["!LICENSE", "!NOTICE", "!deploy/", "!deploy/requirements.txt", "!src/", "!src/**"])
        for kept_out in ("**/*.db", "**/*.db-wal", "**/.env", "**/*.env"):
            self.assertIn(kept_out, ignored)

    def test_render_makes_one_service_on_a_disk_with_a_token_it_makes_itself(self):
        render = self.render
        self.assertEqual(len(re.findall(r"(?m)^\s*- type:", render)), 1)
        self.assertRegex(render, r"(?m)^\s*- type: web$")
        self.assertRegex(render, r"(?m)^\s*runtime: docker$")
        plan = re.search(r"(?m)^\s*plan: (\S+)$", render).group(1)
        self.assertNotEqual(plan, "free")                                      # Render's free machine holds no disk
        self.assertEqual(re.search(r"(?m)^\s*mountPath: (\S+)$", render).group(1), self.store_path())
        self.assertRegex(render, r"- key: CHRONICLE_TOKENS\n\s*generateValue: true")
        self.assertRegex(render, r"(?m)^\s*autoDeployTrigger: 'off'$")         # nothing updates by itself
        self.assertNotRegex(render, r"(?m)^\s*value:")                         # no value written into the file
        self.assertNotIn("healthCheckPath", render)                            # /health needs the token

    def test_the_deploy_button_points_at_the_repository_the_package_names(self):
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        repository = project["urls"]["Repository"]
        readme = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
        named = [line for line in readme if repository in line]
        self.assertEqual(len(named), 1, named)                                 # one line names it: the button
        self.assertIn(f"https://render.com/deploy?repo={repository})", named[0])


if __name__ == "__main__":
    unittest.main()
