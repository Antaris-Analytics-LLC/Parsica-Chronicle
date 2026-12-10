"""Files only their owner can read, from the moment they exist, on every system (private.py): one made new, one
written whole over the one before it, and someone else's file rewritten keeping who could read it. Temporary folders
only."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from parsica_chronicle import local, private, settings
from parsica_chronicle.store import Store

from helpers import TOKEN, WINDOWS_PATH_MOST, as_its_folder, long_folder, owner_only, windows_path_limit


class ReplaceTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="chronicle-private-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_a_file_written_whole_is_its_owners_alone_and_leaves_nothing_beside_it(self):
        where = self.base / "settings.json"
        where.write_text("before", encoding="utf-8")
        private.replace(where, b"after")
        self.assertEqual(where.read_bytes(), b"after")
        self.assertTrue(owner_only(where))
        if os.name == "nt":                                 # a list of its own, protected: the check tells the two
            self.assertFalse(as_its_folder(where))
        self.assertEqual(sorted(found.name for found in self.base.iterdir()), ["settings.json"])

    def test_a_file_rewritten_keeps_who_could_read_it(self):
        """replace_keeping, for a file that is someone else's to protect: on a Mac or Linux it keeps its mode, and on
        Windows its own access list, which a plain move would lose (shown first, on a file beside it)."""
        where = self.base / "config.toml"
        if os.name == "nt":
            with os.fdopen(private.create(where), "wb") as out:          # an access list of its own, its owner's
                out.write(b"before")
            plain = self.base / "plain.toml"
            with os.fdopen(private.create(plain), "wb") as out:
                out.write(b"before")
            other = self.base / "other.toml"
            other.write_bytes(b"after")
            os.replace(other, plain)                                    # a plain move: the new file's list
            self.assertFalse(owner_only(plain))
            plain.unlink()
            private.replace_keeping(where, b"after")
            self.assertTrue(owner_only(where))                          # ReplaceFileW: the old file's list
        else:
            where.write_bytes(b"before")
            os.chmod(where, 0o640)
            private.replace_keeping(where, b"after")
            self.assertEqual(stat.S_IMODE(where.stat().st_mode), 0o640)
        self.assertEqual(where.read_bytes(), b"after")
        self.assertEqual(sorted(found.name for found in self.base.iterdir()), ["config.toml"])


    def test_its_working_file_is_never_longer_than_the_file_it_replaces(self):
        """A file whose path just fits the 259 characters Windows takes without long paths is written there too:
        every file operation here refuses a longer path, on every system, as Windows does."""
        for name in ("local-token", "settings.json"):
            with self.subTest(name=name):
                folder = long_folder(self.base / name.split(".")[0], WINDOWS_PATH_MOST - len(name) - 1)
                with windows_path_limit() as seen:
                    private.replace(folder / name, b"whole")
                self.assertEqual((folder / name).read_bytes(), b"whole")
                self.assertLessEqual(seen["longest"], WINDOWS_PATH_MOST)

    def test_a_move_refused_for_a_moment_is_tried_again(self):
        """On Windows a file another program holds for a moment, a virus scan or an indexer, refuses the move over
        it (WinError 5): it is tried again for a short while. One refused every time fails, and leaves nothing."""
        where = self.base / "settings.json"
        real, refusals = os.replace, []

        def refused_twice(source, target):
            if len(refusals) < 2:
                refusals.append(target)
                raise PermissionError(13, "Access is denied", str(target))
            return real(source, target)

        with mock.patch("parsica_chronicle.private.os.replace", refused_twice):
            private.replace(where, b"third time")
        self.assertEqual((where.read_bytes(), len(refusals)), (b"third time", 2))
        with mock.patch("parsica_chronicle.private.os.replace", side_effect=PermissionError(13, "Access is denied")), \
                mock.patch("parsica_chronicle.private.time.sleep"):
            with self.assertRaises(PermissionError):
                private.replace(where, b"never")
        self.assertEqual((where.read_bytes(), sorted(f.name for f in self.base.iterdir())),
                         (b"third time", ["settings.json"]))




class WindowsReplaceTests(unittest.TestCase):
    """How replace_keeping puts a file in place on Windows, with a stand-in for ReplaceFileW that does what Windows
    does, so that these run on every system: the old file goes to the backup name and the new one takes its place."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="chronicle-private-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.where = self.base / "config.toml"
        self.where.write_bytes(b"before")
        self.calls = []
        sleep = mock.patch.object(private.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def replaced(self, target, source, backup):
        self.calls.append("replaced")
        os.replace(target, backup)
        os.replace(source, target)
        return 0

    def beside(self):
        return sorted(found.name for found in self.base.iterdir())

    def test_the_new_file_takes_the_old_ones_place_and_nothing_is_left_beside_it(self):
        private.replace_keeping(self.where, b"after", call=self.replaced)
        self.assertEqual((self.where.read_bytes(), self.beside()), (b"after", ["config.toml"]))

    def test_a_replace_cut_short_puts_the_old_file_back(self):
        """Windows' ERROR_UNABLE_TO_MOVE_REPLACEMENT_2: the old file was moved to the backup name and the new one
        did not take its place. The old file goes back, the error is raised, and nothing is left beside it."""
        def cut_short(target, source, backup):
            os.replace(target, backup)
            return 1177

        with self.assertRaises(OSError):
            private.replace_keeping(self.where, b"after", call=cut_short)
        self.assertEqual((self.where.read_bytes(), self.beside()), (b"before", ["config.toml"]))

    def test_a_replace_held_for_a_moment_is_tried_again(self):
        """Another program holding the file for a moment (access denied, a sharing violation): tried again."""
        answers = [32, 5]

        def held_then_replaced(target, source, backup):
            return answers.pop(0) if answers else self.replaced(target, source, backup)

        private.replace_keeping(self.where, b"after", call=held_then_replaced)
        self.assertEqual((self.where.read_bytes(), self.beside(), self.calls), (b"after", ["config.toml"], ["replaced"]))

    def test_any_other_refusal_is_raised_at_once_and_the_old_file_stays(self):
        """Only a file held for a moment (HELD) is tried again. Any other refusal is raised at its first answer, with
        no wait: one retried as if held fails here."""
        tries = []

        def refused(target, source, backup):
            tries.append(backup.name)
            return 1175

        with self.assertRaises(OSError) as raised:
            private.replace_keeping(self.where, b"after", call=refused)
        self.assertEqual((raised.exception.errno, len(tries), private.time.sleep.call_count), (1175, 1, 0))
        self.assertEqual((self.where.read_bytes(), self.beside()), (b"before", ["config.toml"]))

    def test_a_replace_held_every_time_gives_up_and_says_so(self):
        """The stand-in answers a sharing violation (32) at every try. After the last of MOVE_WAITS the replace gives
        up and raises, with the old file where it was and nothing beside it. One that gave up and said nothing, so
        that connect said it was done with the file unchanged, fails here."""
        tries = []

        def always_held(target, source, backup):
            tries.append(backup.name)
            return 32

        with self.assertRaises(OSError) as raised:
            private.replace_keeping(self.where, b"after", call=always_held)
        self.assertEqual(raised.exception.errno, 32)
        self.assertEqual(len(tries), len(private.MOVE_WAITS) + 1)
        self.assertEqual([call.args[0] for call in private.time.sleep.call_args_list], list(private.MOVE_WAITS))
        self.assertEqual((self.where.read_bytes(), self.beside()), (b"before", ["config.toml"]))

    def held(self, times):
        """Removing a file at a backup name, as when a virus scan or an indexer holds the old file there a moment
        after the replace: refused *times* times (WinError 32, a PermissionError), then done."""
        unlink, refusals = Path.unlink, [times]

        def held_unlink(path, missing_ok=False):
            if path.name.startswith(".~") and path.exists() and refusals[0] > 0:
                refusals[0] -= 1
                raise PermissionError(13, "The process cannot access the file: another process holds it", str(path))
            return unlink(path, missing_ok=missing_ok)

        return mock.patch.object(Path, "unlink", held_unlink)

    def test_the_old_file_held_a_moment_after_a_replace_that_worked_is_still_taken_away(self):
        """ReplaceFileW worked, and a scan holds the old file at its backup name for a moment. Its removal is tried
        again, as a move is: the replace is not said to have failed when it worked, and nothing is left beside it."""
        with self.held(2):
            left = private.replace_keeping(self.where, b"after", call=self.replaced)
        self.assertEqual(left, [])
        self.assertEqual((self.where.read_bytes(), self.beside(), self.calls), (b"after", ["config.toml"], ["replaced"]))

    def test_the_removals_waits_are_the_moves_waits(self):
        """Between one try to take the old file away and the next, the waits of a move (MOVE_WAITS), in order, and
        none after the last: one tried again with no wait, or past the last, fails here."""
        every = len(private.MOVE_WAITS) + 1
        for refusals, waits in ((2, list(private.MOVE_WAITS[:2])), (every, list(private.MOVE_WAITS))):
            with self.subTest(refusals=refusals):
                self.where.write_bytes(b"before")
                for found in self.base.glob(".~*"):
                    found.unlink()
                private.time.sleep.reset_mock()
                with self.held(refusals):
                    private.replace_keeping(self.where, b"after", call=self.replaced)
                self.assertEqual([call.args[0] for call in private.time.sleep.call_args_list], waits)

    def test_the_old_file_held_past_the_last_try_is_left_and_named_and_the_replace_stands(self):
        with self.held(len(private.MOVE_WAITS) + 1):
            [left] = private.replace_keeping(self.where, b"after", call=self.replaced)
        self.assertEqual(self.where.read_bytes(), b"after")
        self.assertEqual(self.beside(), sorted(["config.toml", left.name]))
        self.assertEqual(left.read_bytes(), b"before")          # the file as it was, which Windows still held

    def test_a_replace_cut_short_puts_the_old_file_back_when_it_is_held_a_moment_too(self):
        def cut_short(target, source, backup):
            os.replace(target, backup)
            return 1177

        replace, refusals = os.replace, [2]

        def held_replace(source, target):
            if Path(source).name.startswith(".~") and Path(target) == self.where and refusals[0] > 0:
                refusals[0] -= 1
                raise PermissionError(13, "The process cannot access the file: another process holds it", str(source))
            return replace(source, target)

        with mock.patch.object(private.os, "replace", held_replace), self.assertRaises(OSError) as raised:
            private.replace_keeping(self.where, b"after", call=cut_short)
        self.assertEqual(raised.exception.errno, 1177)
        self.assertEqual((self.where.read_bytes(), self.beside()), (b"before", ["config.toml"]))
        self.assertEqual((raised.exception.left, raised.exception.missing), ([], False))

    def test_a_put_back_refused_past_the_last_try_says_where_the_file_is(self):
        """A replace cut short with the old file moved to its backup name, and the move back refused past the last
        try: the file as it was is only there. What is raised names it, and says the file is not at its own name."""
        def cut_short(target, source, backup):
            os.replace(target, backup)
            return 1177

        replace = os.replace

        def put_back_refused(source, target):
            if Path(source).name.startswith(".~") and Path(target) == self.where:
                raise PermissionError(13, "The process cannot access the file: another process holds it", str(source))
            return replace(source, target)

        with mock.patch.object(private.os, "replace", put_back_refused), self.assertRaises(OSError) as raised:
            private.replace_keeping(self.where, b"after", call=cut_short)
        [left] = raised.exception.left
        self.assertIs(raised.exception.missing, True)
        self.assertFalse(self.where.exists())
        self.assertEqual((self.beside(), left.read_bytes()), ([left.name], b"before"))

    def test_a_replace_that_stops_with_a_file_left_beside_it_names_the_file(self):
        """A refusal with a file Windows made at the backup name, held past the last try to take it away: the old file
        stays in its place, and what is raised names the one left beside it."""
        def refused_with_a_copy(target, source, backup):
            backup.write_bytes(target.read_bytes())
            return 1176

        with self.held(len(private.MOVE_WAITS) + 1), self.assertRaises(OSError) as raised:
            private.replace_keeping(self.where, b"after", call=refused_with_a_copy)
        [left] = raised.exception.left
        self.assertEqual((raised.exception.errno, raised.exception.missing), (1176, False))
        self.assertEqual((self.where.read_bytes(), self.beside()), (b"before", sorted(["config.toml", left.name])))


class StoreFolderFileTests(unittest.TestCase):
    """The token file and the settings file are written through private.replace."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="chronicle-private-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_the_token_file_is_written_in_a_store_folder_whose_path_just_fits(self):
        """A store folder as long as can be: its longest file, settings.json, just fits."""
        store = long_folder(self.base / "t", WINDOWS_PATH_MOST - len(settings.FILE) - 1)
        with windows_path_limit():
            local.keep_token(store, "file", given=TOKEN)
        self.assertEqual((store / local.TOKEN_FILE).read_text(encoding="utf-8"), TOKEN + "\n")
        self.assertTrue(owner_only(store / local.TOKEN_FILE))

    def test_the_settings_file_is_its_owners_alone_and_written_where_its_path_just_fits(self):
        store = long_folder(self.base / "s", WINDOWS_PATH_MOST - len(settings.FILE) - 1)
        with windows_path_limit():
            settings.write(store, {settings.LOCAL: {"token": "file", "port": 24766}})
        self.assertEqual(settings.read(store)[settings.LOCAL]["port"], 24766)
        self.assertTrue(owner_only(store / settings.FILE))

    def test_what_is_safe_to_skip_goes_in_the_settings_file_where_the_longer_name_does_not_fit(self):
        """settings-optional.json is nine letters longer than settings.json. In a folder where only settings.json
        fits, what would go to it is kept in settings.json, as before there were two files, and nothing is lost."""
        store = long_folder(self.base / "o", WINDOWS_PATH_MOST - len(settings.FILE) - 1)
        saved = {"CHRONICLE_PROVIDER": "none", "CHRONICLE_MODEL": "m", settings.SAVED_FOR: "openai",
                 settings.KEYCHAIN: ["AWS_BEARER_TOKEN_BEDROCK"]}
        with windows_path_limit():
            settings.write(store, saved)
            self.assertEqual(settings.read(store), saved)
            settings.write(store, {"CHRONICLE_PROVIDER": "openai"})                 # and taken out again
            self.assertEqual(settings.read(store), {"CHRONICLE_PROVIDER": "openai"})
        self.assertFalse((store / settings.OPTIONAL_FILE).exists())
        roomy = long_folder(self.base / "r", WINDOWS_PATH_MOST - len(settings.OPTIONAL_FILE) - 1)
        with windows_path_limit():                                  # where the longer name just fits, it is used
            settings.write(roomy, saved)
            self.assertEqual(settings.read(roomy), saved)
        self.assertNotIn("saved_for", (roomy / settings.FILE).read_text(encoding="utf-8"))
        self.assertIn("saved_for", (roomy / settings.OPTIONAL_FILE).read_text(encoding="utf-8"))

    def test_a_settings_file_held_for_a_moment_is_written_all_the_same(self):
        store = self.base / "store"
        store.mkdir()
        real, refusals = os.replace, []

        def refused_once(source, target):
            if not refusals:
                refusals.append(target)
                raise PermissionError(13, "Access is denied", str(target))
            return real(source, target)

        with mock.patch("parsica_chronicle.private.os.replace", refused_once):
            settings.write(store, {settings.LOCAL: {"token": "file", "port": 24766}})
        self.assertEqual(settings.read(store)[settings.LOCAL]["port"], 24766)


if __name__ == "__main__":
    unittest.main()


class TheStoreTests(unittest.TestCase):
    """The store itself, chronicle.db, joins the files only their owner can read. A new one is its owner's alone from
    the moment it exists, on every system, and the two files SQLite keeps beside it while it is open take its mode on a
    Mac or Linux. One an earlier version made is closed to every other account the next time it opens, on a Mac or
    Linux, with the two beside it; on Windows it keeps the protection it has, its folder's."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="chronicle-private-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.db = self.base / "store" / "chronicle.db"
        self.beside = [self.db.with_name(self.db.name + end) for end in ("-wal", "-shm")]
        if os.name != "nt":
            was = os.umask(0o022)           # as most accounts have it: what is made, every account can read
            self.addCleanup(os.umask, was)

    def held(self) -> None:
        """The store open on a connection of its own, written to and read, as the running service holds it: the two
        files beside it are there while it is, and what was written waits in the first. Neither is empty, as in use;
        SQLite itself sets an empty one's mode to the store's when it opens it, which would hide a file passed by."""
        conn = sqlite3.connect(self.db)
        self.addCleanup(conn.close)
        with conn:
            conn.execute("CREATE TABLE held (x)")
            conn.execute("DROP TABLE held")         # written, and the store's layout as it was
        conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        for each in self.beside_it(Path(os.path.realpath(self.db))):
            self.assertGreater(each.stat().st_size, 0, each.name)

    def test_a_new_store_is_its_owners_alone_from_the_start(self):
        Store(self.db)
        self.assertTrue(owner_only(self.db))
        self.held()
        if os.name != "nt":                 # on Windows the two take the store folder's protection
            for each in self.beside:
                self.assertEqual(stat.S_IMODE(each.stat().st_mode), 0o600, each.name)

    def test_a_store_an_earlier_version_made_is_closed_to_other_accounts_when_it_opens(self):
        Store(self.db)
        self.held()
        if os.name != "nt":
            for each in (self.db, *self.beside):
                os.chmod(each, 0o644)       # as an earlier version made them
        Store(self.db)                      # on Windows it keeps what it has, and opens all the same
        if os.name != "nt":
            for each in (self.db, *self.beside):
                self.assertEqual(stat.S_IMODE(each.stat().st_mode), 0o600, each.name)

    def test_a_store_that_cannot_be_made_its_owners_alone_is_not_made(self):
        """A folder this account cannot write in, say: the error says why, and SQLite does not make the store as it
        would, with its folder's defaults."""
        with mock.patch.object(private, "create", side_effect=PermissionError(13, "Permission denied")):
            with self.assertRaises(PermissionError):
                Store(self.db)
        self.assertFalse(self.db.exists())

    @unittest.skipIf(os.name == "nt", "on Windows a store keeps its folder's protection; nothing is changed there")
    def test_a_new_store_reached_through_a_link_is_the_file_it_points_to(self):
        """On a Mac or Linux: the store is made where the link points, its owner's alone, and SQLite keeps the two
        beside that file, not beside the link."""
        real = self.links()
        Store(self.db)
        self.held()
        for each in (real, *self.beside_it(real)):
            self.assertEqual(stat.S_IMODE(each.stat().st_mode), 0o600, each.name)

    @unittest.skipIf(os.name == "nt", "on Windows a store keeps its folder's protection; nothing is changed there")
    def test_a_store_reached_through_a_link_is_closed_with_the_two_beside_it(self):
        real = self.links()
        Store(self.db)
        self.held()
        for each in (real, *self.beside_it(real)):
            os.chmod(each, 0o644)           # as an earlier version made them
        Store(self.db)
        for each in (real, *self.beside_it(real)):
            self.assertEqual(stat.S_IMODE(each.stat().st_mode), 0o600, each.name)

    def links(self) -> Path:
        """The store's place a link to a file in another folder, not made yet: the file it points to."""
        real = self.base / "elsewhere" / "kept.db"
        real.parent.mkdir()
        self.db.parent.mkdir()
        self.db.symlink_to(real)
        return real

    @staticmethod
    def beside_it(real: Path) -> list[Path]:
        return [real.with_name(real.name + end) for end in ("-wal", "-shm")]

    def test_a_store_whose_mode_cannot_be_changed_opens_all_the_same(self):
        """Another account's store, say: it is left as it is."""
        Store(self.db)
        if os.name != "nt":
            os.chmod(self.db, 0o644)
        with mock.patch("os.chmod", side_effect=PermissionError(1, "Operation not permitted")):
            store = Store(self.db)
        with store.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM sqlite_master WHERE name = 'records'").fetchone()[0],
                             1)

    def test_local_md_says_so(self):
        text = " ".join((Path(__file__).resolve().parent.parent / "docs" / "local-details.md").read_text(
            encoding="utf-8").split())
        self.assertIn("with an access list of its own: the store itself, `chronicle.db`, the token, the settings,",
                      text)
        self.assertIn("A store an earlier version made is closed to every other account the next time it opens, on "
                      "macOS and Linux, with the two beside it; on Windows it keeps the protection it has, its "
                      "folder's.", text)
