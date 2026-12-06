"""Backups of a store: whole copies in the backups folder beside it, made on demand by chronicle backup and, on a
person's own computer, by the local service as the person chose at setup.

Stores and home folders are temporary folders only. Nothing here reaches the network.
"""

import hashlib
import io
import logging
import os
import shutil
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from parsica_chronicle import backup, local, settings
from parsica_chronicle.__main__ import main
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import Store

from helpers import like_a_private_folder, owner_only
from test_local import FakeEntry, LocalCase

logging.getLogger("parsica_chronicle.backup").addHandler(logging.NullHandler())
logging.getLogger("parsica_chronicle.backup").propagate = False

NOON = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


def a_store() -> tuple[Path, Store]:
    folder = Path(tempfile.mkdtemp(prefix="chronicle-test-"))
    store = Store(folder / "chronicle.db")
    for text in ("The cart totals in cents", "Billing retries twice"):
        store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated")
    return folder, store


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def texts(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as conn:
        return [text for (text,) in conn.execute("SELECT text FROM records ORDER BY rowid")]


def lay_out(folder: Path, days) -> None:
    """Empty files with a service's own backup names, one for each day."""
    backup.folder(folder).mkdir(mode=0o700, exist_ok=True)
    for day in days:
        (backup.folder(folder) / backup.daily_name(day)).write_bytes(b"")


class MakeTests(unittest.TestCase):
    def setUp(self):
        self.folder, self.store = a_store()

    def test_a_copy_is_the_whole_store_in_one_plain_file(self):
        made = backup.make(self.folder, "chronicle-2026-11-23.db")
        self.assertEqual(made, self.folder / "backups" / "chronicle-2026-11-23.db")
        self.assertEqual(texts(made), ["The cart totals in cents", "Billing retries twice"])
        with closing(sqlite3.connect(made)) as conn:
            self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
        self.assertEqual(sorted(path.name for path in made.parent.iterdir()), ["chronicle-2026-11-23.db"])  # nothing beside it

    def test_only_its_owner_can_read_it(self):
        """On a Mac or Linux, by its mode and its folder's. On Windows the copy has an access list of its own, its
        owner's alone, and its folder is made as Python makes a folder its owner's."""
        made = backup.make(self.folder, "chronicle-2026-11-23.db")
        if os.name == "nt":
            self.assertTrue(owner_only(made) and like_a_private_folder(made.parent))
            return
        self.assertEqual(stat.S_IMODE(made.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(made.parent.stat().st_mode), 0o700)

    def test_it_is_made_while_the_store_is_being_written(self):
        with self.store.connect() as writer:                              # a connection the service holds open
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("INSERT INTO meta(key, value) VALUES ('half-written', 'x')")
            made = backup.make(self.folder, "chronicle-2026-11-23.db")    # it does not wait for the writer
            writer.execute("ROLLBACK")
        self.assertEqual(texts(made), ["The cart totals in cents", "Billing retries twice"])
        with closing(sqlite3.connect(made)) as conn:                      # and holds only what was committed
            self.assertIsNone(conn.execute("SELECT 1 FROM meta WHERE key = 'half-written'").fetchone())

    def test_it_never_changes_the_store(self):
        with self.store.connect() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = digest(self.folder / "chronicle.db")
        backup.make(self.folder, "chronicle-2026-11-23.db")
        self.assertEqual(digest(self.folder / "chronicle.db"), before)

    def test_a_copy_opens_as_a_store(self):
        made = backup.make(self.folder, "chronicle-2026-11-23.db")
        restored = Path(tempfile.mkdtemp(prefix="chronicle-test-")) / "chronicle.db"
        shutil.copy(made, restored)                                       # what restoring is: the copy, in the store's place
        again = Store(restored)
        self.assertEqual([record["text"] for record in again.records_recent(limit=10)][::-1],
                         ["The cart totals in cents", "Billing retries twice"])

    def test_where_there_is_no_store_none_is_made_by_asking(self):
        empty = Path(tempfile.mkdtemp(prefix="chronicle-test-"))
        with self.assertRaises(backup.BackupError) as caught:
            backup.make(empty, "chronicle-2026-11-23.db")
        self.assertIn("there is no store to copy", str(caught.exception))
        self.assertEqual(list(empty.iterdir()), [])

    def test_a_copy_that_fails_its_check_is_not_kept(self):
        real = sqlite3.connect

        class Failing(sqlite3.Connection):
            def execute(self, sql, *rest):
                if sql == "PRAGMA quick_check":
                    return super().execute("SELECT 'page 3 is damaged'")
                return super().execute(sql, *rest)

        def connect(target, *rest, **more):
            return real(target, *rest, factory=Failing, **more) if str(target).endswith(".tmp") else real(target, *rest, **more)

        with mock.patch("sqlite3.connect", connect), self.assertRaises(backup.BackupError) as caught:
            backup.make(self.folder, "chronicle-2026-11-23.db")
        self.assertIn("did not pass SQLite's own check", str(caught.exception))
        self.assertEqual(list(backup.folder(self.folder).iterdir()), [])  # no file with a backup's name, and no leftover

    def test_a_new_copy_never_takes_the_place_of_one_by_its_name(self):
        first = backup.make(self.folder, "chronicle-2026-11-23T120000Z-asked.db")
        before = digest(first)
        self.store.insert_record(kind="fact", text="Refunds wait a week", text_norm=normalize("Refunds wait a week"),
                                 source="stated")
        with self.assertRaises(backup.BackupError) as caught:
            backup.make(self.folder, first.name)
        self.assertIn("is there already", str(caught.exception))
        self.assertEqual(digest(first), before)
        self.assertEqual(sorted(path.name for path in backup.folder(self.folder).iterdir()), [first.name])


class KeepTests(unittest.TestCase):
    def setUp(self):
        self.folder, self.store = a_store()

    def names(self):
        return sorted(path.name for path in backup.folder(self.folder).iterdir())

    def test_what_rolling_keeps(self):
        today = date(2026, 11, 23)                                        # a Monday
        days = [today - timedelta(days=n) for n in range(60)]
        copies = [(day, Path(backup.daily_name(day))) for day in days]
        kept = [day for day, path in copies if path not in backup.to_remove(copies)]
        self.assertEqual(kept[:7], days[:7])                              # the 7 newest, whole
        self.assertEqual(kept[7:], [date(2026, 11, 15), date(2026, 11, 8), date(2026, 11, 1), date(2026, 10, 25)])
        self.assertEqual({day.isoweekday() for day in kept[7:]}, {7})     # each the newest of its week: its Sunday
        self.assertEqual(len(kept), backup.DAYS_KEPT + backup.WEEKS_KEPT)

    def test_few_copies_are_all_kept_and_days_with_none_change_nothing(self):
        today = date(2026, 11, 23)
        self.assertEqual(backup.to_remove([(today - timedelta(days=n), Path(str(n))) for n in range(7)]), [])
        # A computer that was often off: the 7 newest reach back months, then five more weeks have copies.
        days = [date(2026, 11, 23), date(2026, 11, 20), date(2026, 10, 2), date(2026, 9, 1), date(2026, 7, 4),
                date(2026, 5, 5), date(2026, 3, 3),
                date(2026, 2, 12), date(2026, 2, 10), date(2026, 1, 20), date(2025, 12, 30), date(2025, 11, 4),
                date(2025, 6, 6)]
        removed = backup.to_remove([(day, Path(day.isoformat())) for day in days])
        self.assertEqual([path.name for path in removed], ["2026-02-10",      # the same week as the 12th, and older
                                                           "2025-06-06"])     # a fifth week

    def test_rolling_makes_todays_copy_once_and_removes_only_its_own_old_ones(self):
        today = NOON.date()
        lay_out(self.folder, [today - timedelta(days=n) for n in range(1, 40)])
        asked = backup.folder(self.folder) / "chronicle-2026-01-02T030405Z-asked.db"
        other = backup.folder(self.folder) / "notes.txt"
        asked.write_bytes(b"a copy a person asked for")
        other.write_bytes(b"someone's own file")
        made = backup.keep_up(self.folder, "rolling", NOON)
        self.assertEqual(made.name, "chronicle-2026-11-23.db")
        self.assertEqual(texts(made), ["The cart totals in cents", "Billing retries twice"])
        own = [name for name in self.names() if backup._DAILY.fullmatch(name)]
        self.assertEqual(len(own), backup.DAYS_KEPT + backup.WEEKS_KEPT)
        self.assertEqual(asked.read_bytes(), b"a copy a person asked for")            # never one a person asked for
        self.assertEqual(other.read_bytes(), b"someone's own file")                   # nor any other file
        self.assertIsNone(backup.keep_up(self.folder, "rolling", NOON))               # one a day
        self.assertEqual([name for name in self.names() if backup._DAILY.fullmatch(name)], own)

    def test_all_makes_a_copy_and_removes_none(self):
        lay_out(self.folder, [NOON.date() - timedelta(days=n) for n in range(1, 40)])
        self.assertIsNotNone(backup.keep_up(self.folder, "all", NOON))
        self.assertEqual(len(self.names()), 40)
        self.assertIsNone(backup.keep_up(self.folder, "all", NOON))

    def test_manual_makes_none_and_removes_none(self):
        lay_out(self.folder, [NOON.date() - timedelta(days=n) for n in range(1, 40)])
        self.assertIsNone(backup.keep_up(self.folder, "manual", NOON))
        self.assertEqual(len(self.names()), 39)
        empty, _store = a_store()
        backup.keep_up(empty, "manual", NOON)
        self.assertFalse(backup.folder(empty).exists())

    def test_a_copy_that_could_not_be_made_is_tried_again_and_removes_nothing_new(self):
        today = datetime.now(timezone.utc).date()                         # the keeper reads the clock itself
        lay_out(self.folder, [today - timedelta(days=n) for n in range(1, 7)])
        keeper = backup.Keeper(self.folder, "rolling")
        with mock.patch.object(backup, "make", side_effect=backup.BackupError("the disk is full")), \
                self.assertLogs("parsica_chronicle.backup", level="ERROR") as logged:
            keeper.look()                                                 # logged, and the service goes on
        self.assertIn("backup failed: the disk is full", "\n".join(logged.output))
        self.assertEqual(len(self.names()), 6)                            # nothing was removed for a copy never made
        keeper.look()                                                     # the next look makes it
        self.assertEqual(len(self.names()), 7)
        self.assertIn(backup.daily_name(today), self.names())

    def test_the_keeper_runs_only_where_backups_were_chosen(self):
        for policy, runs in (("rolling", True), ("all", True), ("manual", False)):
            folder, _store = a_store()
            keeper = backup.Keeper(folder, policy)
            keeper.start()
            self.assertEqual(keeper._thread is not None, runs, policy)    # nothing even waits where none was chosen
            keeper.stop()                                                 # its first look is done by the time it stops
            self.assertEqual(backup.folder(folder).is_dir(), runs, policy)
            self.assertEqual(len(backup.own_copies(folder)), 1 if runs else 0, policy)

    def test_what_there_is_said_in_words(self):
        self.assertEqual(backup.in_words(self.folder, "manual"), "only when you ask: chronicle backup (none yet)")
        backup.keep_up(self.folder, "rolling", NOON)
        said = backup.in_words(self.folder, "rolling")
        self.assertTrue(said.startswith("a copy a day; the 7 newest are kept, and one a week for the 4 weeks before "
                                        "them (1 copy, "), said)
        self.assertTrue(said.endswith("the newest chronicle-2026-11-23.db)"), said)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.folder, self.store = a_store()

    def run_command(self, *argv):
        with mock.patch.dict(os.environ, {"HOME": str(self.folder)}, clear=True), \
                redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_backup_makes_a_copy_now_and_says_where(self):
        code, out, _err = self.run_command("backup", "--store", str(self.folder))
        self.assertEqual(code, 0)
        [made] = backup.asked_copies(self.folder)
        self.assertRegex(made.name, r"^chronicle-\d{4}-\d{2}-\d{2}T\d{6}Z-asked\.db$")
        self.assertIn(f"A copy of the store was made: {made} (", out)
        self.assertIn("Chronicle never removes a copy you asked for.", out)
        self.assertEqual(texts(made), ["The cart totals in cents", "Billing retries twice"])
        self.assertEqual(backup.own_copies(self.folder), [])              # not one of the service's own

    def test_backup_where_there_is_no_store_says_so(self):
        empty = Path(tempfile.mkdtemp(prefix="chronicle-test-"))
        code, _out, err = self.run_command("backup", "--store", str(empty))
        self.assertEqual(code, 2)
        self.assertIn("there is no store to copy", err)

    def test_the_settings_file_takes_only_the_three_choices(self):
        for good in backup.POLICIES:
            settings.write(self.folder, {settings.LOCAL: {"backups": good}})
        with self.assertRaises(settings.SettingsError):
            settings.write(self.folder, {settings.LOCAL: {"backups": "sometimes"}})


class SetupTests(LocalCase):
    def backups(self):
        return self.saved()[settings.LOCAL]["backups"]

    def test_with_no_one_to_ask_the_first_choice_is_taken(self):
        _code, out, _err = self.run_local("setup")
        self.assertEqual(self.backups(), "rolling")
        self.assertRegex(out, r"Backups +a copy a day; the 7 newest are kept, and one a week for the 4 weeks before them")
        self.assertEqual(self.asked, 0)

    def test_a_person_is_asked_and_enter_takes_the_first_choice(self):
        _code, out, _err = self.run_local("setup", "--token-store", "file", tty=True, typed=[""])
        self.assertEqual(self.asked, 1)
        self.assertIn("How should Chronicle back up its store on this computer?", out)
        self.assertIn("1. A copy a day; the 7 newest are kept, and one a week for the 4 weeks before them (press Enter "
                      "for this)", out)
        self.assertIn("2. A copy a day; every copy is kept", out)
        self.assertIn("3. Only when you ask: chronicle backup", out)
        self.assertEqual(self.backups(), "rolling")

    def test_a_person_can_pick_each_of_the_three(self):
        for typed, chosen in ((["2"], "all"), (["3"], "manual"), (["often", "1"], "rolling")):
            with self.subTest(typed=typed):
                self.setUp()
                _code, out, _err = self.run_local("setup", "--token-store", "file", tty=True, typed=typed)
                self.assertEqual(self.backups(), chosen)
                self.assertEqual(self.asked, len(typed))
        self.assertIn("Type 1, 2 or 3, or press Enter for 1.", out)

    def test_the_option_picks_without_asking_and_what_was_chosen_is_kept(self):
        self.run_local("setup", "--token-store", "file", "--backups", "all", tty=True)
        self.assertEqual(self.asked, 0)
        self.run_local("setup", tty=True)                                 # the choice stands; no question again
        self.assertEqual((self.asked, self.backups()), (0, "all"))

    def test_both_questions_are_asked_of_a_person_who_named_neither(self):
        self.run_local("setup", tty=True, typed=["", "3"])                # the token's place, then the backups
        self.assertEqual(self.asked, 2)
        self.assertEqual((self.saved()[settings.LOCAL]["token"], self.backups()), ("file", "manual"))

    def test_a_new_choice_restarts_a_running_service_so_that_it_takes_effect(self):
        self.run_local("setup", "--backups", "manual")
        self.assertTrue(self.service.up)
        self.run_local("setup", "--backups", "rolling")
        self.assertEqual(self.service.stops, 1)
        self.assertEqual(len(self.service.spawned), 2)
        self.run_local("setup", "--backups", "rolling")                   # the same choice again restarts nothing
        self.assertEqual(self.service.stops, 1)

    def test_status_says_how_and_what_there_is(self):
        self.run_local("setup", "--backups", "all")
        _code, out, _err = self.run_local("status")
        self.assertRegex(out, r"Backups +a copy a day; every copy is kept \(none yet\)")

    def test_a_store_set_up_before_backups_were_asked_about_gets_none_until_setup_is_run_again(self):
        self.run_local("setup")
        saved = self.saved()
        del saved[settings.LOCAL]["backups"]                              # as an earlier setup left it
        settings.write(self.store, saved)
        self.assertEqual(local.backups_of(self.store), "manual")
        _code, out, _err = self.run_local("status")
        self.assertRegex(out, r"Backups +only when you ask: chronicle backup")
        self.run_local("setup")                                           # with no one to ask: the first choice
        self.assertEqual(self.backups(), "rolling")

    def test_the_service_keeps_its_backups_as_chosen_and_stops_keeping_them_when_it_ends(self):
        self.run_local("setup", "--backups", "all")
        self.service.up = False
        with mock.patch("uvicorn.Server"), mock.patch.object(local, "_log_to"), \
                mock.patch.object(backup, "Keeper") as keeper:
            code, _out, _err = self.run_local("run")
        self.assertEqual(code, 0)
        keeper.assert_called_once_with(self.store, "all")
        keeper.return_value.start.assert_called_once_with()
        keeper.return_value.stop.assert_called_once_with()

    def test_remove_never_touches_the_backups(self):
        self.entry = FakeEntry(self.service)
        self.run_local("setup")
        Store(self.store / "chronicle.db")
        made = backup.keep_up(self.store, "rolling", NOON)
        self.run_local("remove")
        self.assertTrue(made.exists())


if __name__ == "__main__":
    unittest.main()
