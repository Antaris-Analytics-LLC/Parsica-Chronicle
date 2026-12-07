"""Chronicle in a person's own cloud account: the container's start (cloud.py), the copies a service makes and puts
back wherever it runs (backup.py), the copy it hands to a caller over the network (GET /backup), and the deploy
files a hosting service reads (Dockerfile, render.yaml, deploy/requirements.txt, .dockerignore).

Stores are temporary folders only, and nothing here reaches the network: the service is asked in memory, and the
container's account and hosting service are stand-ins. One class runs the real server in child processes on this
computer's own loopback address, 127.0.0.1, to see how it ends when it is asked to stop; nothing leaves the computer.
The container itself is built and run by tools/container_check.py, in the "container" workflow.
"""

import base64
import hashlib
import io
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import app as app_module
from parsica_chronicle import backup, bridge, cloud, local, oauth
from parsica_chronicle.__main__ import main
from parsica_chronicle.app import LocalMode, create_app
from parsica_chronicle.config import ConfigError, load
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import SCHEMA_VERSION, Store

from helpers import TOKEN, bare_env, make_config, owner_only, rewind, temp_store_path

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
        Store(self.folder / backup.STORE_FILE).insert_record(kind="fact", text="Written after the restore",
                                                             text_norm=normalize("Written after the restore"),
                                                             source="stated")
        self.assertIsNone(backup.apply_pending_restore(self.folder, SCHEMA_VERSION, NOON + timedelta(minutes=5)))
        self.assertEqual(texts(self.folder / backup.STORE_FILE)[-1], "Written after the restore")
        self.assertFalse((self.folder / backup.PENDING).exists())
        self.assertEqual(len(list((self.folder / backup.SET_ASIDE).iterdir())), 1)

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
