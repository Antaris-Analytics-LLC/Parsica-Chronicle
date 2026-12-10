"""The outbox's own rules (outbox.py): where it lives, that none of its paths reaches Windows' 260 characters, that an
event it cannot keep says so, which answers make a kept event wait, for how long, and when it is ready to be sent
again. Temporary folders only; nothing is sent."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from parsica_chronicle import outbox, place

from helpers import WINDOWS_PATH_MOST, long_folder, windows_length, windows_path_limit

SERVICE = "https://chronicle.example"
EVENT = {"session_id": "s-1", "hook_event_name": "SessionEnd", "event_id": "ab" * 32}
# What the longest path the outbox makes adds after the folder it is in: in a store folder, outbox and its service's
# folder; in the home folder, .chronicle-outbox, the store folder's folder and its service's; then the longest name
# it gives, marked older.
LONGEST_NAME = "0" * 20 + "-" + "0" * 12 + "-" + "0" * 64 + ".older.json"
TAIL = len(str(Path("s") / "outbox" / ("0" * 16) / LONGEST_NAME)) - len("s")
HOME_TAIL = len(str(Path("h") / ".chronicle-outbox" / ("0" * 16) / ("0" * 16) / LONGEST_NAME)) - len("h")
WIDE = "\U0001F600"         # an emoji: one letter to Python, two to Windows, which counts in UTF-16's units


class PlaceTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="chronicle-outbox-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.home = self.base / "home"
        self.home.mkdir()
        home = mock.patch("pathlib.Path.home", return_value=self.home)        # never the real home folder
        home.start()
        self.addCleanup(home.stop)

    def test_the_outbox_stays_in_a_store_folder_where_every_path_it_makes_fits(self):
        """In the store folder while the longest path the outbox can make there, an older mark included, stays
        inside the 259 characters Windows takes without long paths. Else in .chronicle-outbox in the home folder, a
        folder for each store folder, named by a digest of its path, so that two never share one."""
        name = "0" * 20 + "-" + "0" * 12 + "-" + "0" * 64 + ".older.json"           # the longest name it gives
        tail = len(str(Path("s") / "outbox" / ("0" * 16) / name)) - len("s")        # after the store folder
        fits = long_folder(self.base / "a", WINDOWS_PATH_MOST - tail)
        self.assertEqual(outbox.root(fits), fits / "outbox")
        for other in ("b", "c"):
            with self.subTest(store=other):
                too_long = long_folder(self.base / other, WINDOWS_PATH_MOST - tail + 1)
                digest = hashlib.sha256(str(too_long).encode("utf-8")).hexdigest()[:16]
                self.assertEqual(outbox.root(too_long), self.home / ".chronicle-outbox" / digest)

    def test_no_outbox_path_reaches_260_characters_whatever_the_store_folder(self):
        """Every file operation here refuses a path of 260 characters or more, on every system, as Windows does
        without long paths. An event is kept, marked older, listed, read and taken out all the same, whatever the
        length of the store folder's path."""
        for length in (60, 125, 126, 200, 240):
            base = self.base / f"at-{length}"
            length = max(length, len(str(base)) + 2)    # a short one: as short as this computer's temporary folder lets
            with self.subTest(length=length):
                store = long_folder(base, length)
                with windows_path_limit() as seen:
                    where = outbox.keep(store, SERVICE, "/hooks/end?surface=codex", EVENT)
                    marked = outbox.mark_older(where)
                    self.assertEqual(outbox.kept(store, SERVICE), [marked])
                    self.assertEqual(outbox.read(marked)["body"], EVENT)
                    outbox.drop(marked)
                    self.assertEqual(outbox.kept(store, SERVICE), [])
                self.assertLessEqual(seen["longest"], WINDOWS_PATH_MOST)
                if os.name != "nt":                                 # each folder it made, its owner's alone
                    made = outbox.folder(store, SERVICE)
                    for each in [made, *made.parents][:3 if length > 125 else 2]:
                        self.assertEqual(each.stat().st_mode & 0o077, 0, each)

    def test_an_event_that_cannot_be_kept_says_why(self):
        store = self.base / "store"
        store.mkdir()
        (store / "outbox").write_text("a file where the outbox folder would be", encoding="utf-8")
        with self.assertRaises(outbox.NotKept) as failed:
            outbox.keep(store, SERVICE, "/hooks/end?surface=codex", EVENT)
        self.assertTrue(str(failed.exception))

    def test_an_outbox_that_fits_nowhere_is_not_kept_and_says_so(self):
        """A store folder too long for its own outbox, and a home folder too long to take it: nothing is made at a
        path Windows would refuse, and the keep says why."""
        with mock.patch("pathlib.Path.home", return_value=long_folder(self.base / "h", 200)):
            store = long_folder(self.base / "s", 200)
            with windows_path_limit():
                with self.assertRaises(outbox.NotKept) as failed:
                    outbox.keep(store, SERVICE, "/hooks/end?surface=codex", EVENT)
        self.assertIn(str(WINDOWS_PATH_MOST), str(failed.exception))


class NoHomeTests(unittest.TestCase):
    def test_a_long_store_folder_with_no_home_folder_to_be_found_is_not_kept_and_says_so(self):
        """A store folder too long for its own outbox, and no home folder to be found (no HOME, no account entry; on
        Windows no USERPROFILE or HOMEPATH), where Python's Path.home raises RuntimeError: nowhere to keep the event,
        said as such, and nothing kept to list."""
        base = Path(tempfile.mkdtemp(prefix="chronicle-outbox-"))
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        store = long_folder(base / "s", 200)
        with mock.patch("pathlib.Path.home", side_effect=RuntimeError("Could not determine home directory.")):
            with self.assertRaises(outbox.NotKept) as failed:
                outbox.keep(store, SERVICE, "/hooks/end?surface=codex", EVENT)
            self.assertEqual(outbox.kept(store, SERVICE), [])
        self.assertIn("home folder", str(failed.exception))


class WindowsCountTests(unittest.TestCase):
    """Windows counts a path in UTF-16's units, so a letter past the basic plane, such as an emoji, counts as two. The
    outbox counts it so wherever it measures a path: for its place in the store folder, and for one in the home folder.
    Each folder here has one emoji in its path, one letter more to Windows than to Python."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="chronicle-outbox-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.home = self.base / "home"
        self.home.mkdir()
        home = mock.patch("pathlib.Path.home", return_value=self.home)        # never the real home folder
        home.start()
        self.addCleanup(home.stop)

    def test_a_store_folder_with_an_emoji_in_its_path_has_one_letter_less_to_spare(self):
        """At WINDOWS_PATH_MOST - TAIL letters as Windows counts them, the outbox is in the store folder; at one more,
        which Python's own count does not see, it is in the home folder."""
        fits = long_folder(self.base / WIDE / "a", WINDOWS_PATH_MOST - TAIL - 1)
        self.assertEqual(windows_length(str(fits)), WINDOWS_PATH_MOST - TAIL)
        self.assertEqual(outbox.root(fits), fits / "outbox")
        too_long = long_folder(self.base / WIDE / "b", WINDOWS_PATH_MOST - TAIL)
        digest = hashlib.sha256(str(too_long).encode("utf-8")).hexdigest()[:16]
        self.assertEqual(outbox.root(too_long), self.home / ".chronicle-outbox" / digest)

    def test_no_outbox_path_reaches_260_characters_with_an_emoji_in_the_store_folder(self):
        """Either side of where the outbox leaves the store folder, an event is kept, marked older, listed, read and
        taken out, and no path reaches 260 as Windows counts it. In the store folder, the longest, the older mark's,
        is 259 exactly."""
        for length, longest in ((WINDOWS_PATH_MOST - TAIL - 1, WINDOWS_PATH_MOST), (WINDOWS_PATH_MOST - TAIL, None)):
            with self.subTest(length=length):
                store = long_folder(self.base / WIDE / str(length), length)
                with windows_path_limit() as seen:
                    where = outbox.keep(store, SERVICE, "/hooks/end?surface=codex", EVENT)
                    marked = outbox.mark_older(where)
                    self.assertEqual(outbox.kept(store, SERVICE), [marked])
                    self.assertEqual(outbox.read(marked)["body"], EVENT)
                    outbox.drop(marked)
                    self.assertEqual(outbox.kept(store, SERVICE), [])
                self.assertLessEqual(seen["longest"], WINDOWS_PATH_MOST)
                if longest is not None:
                    self.assertEqual(seen["longest"], longest)

    def test_an_outbox_in_the_home_folder_counts_an_emoji_as_two(self):
        """A store folder too long for its own outbox, and a home folder with an emoji in its path. At
        WINDOWS_PATH_MOST - HOME_TAIL letters as Windows counts them, the event is kept there, and its longest path is
        259 exactly; at one more, which Python's own count does not see, nothing is made there, and the keep says
        why."""
        store = long_folder(self.base / "s", 200)
        for length, fits in ((WINDOWS_PATH_MOST - HOME_TAIL - 1, True), (WINDOWS_PATH_MOST - HOME_TAIL, False)):
            with self.subTest(length=length):
                home = long_folder(self.base / WIDE / f"h{length}", length)
                with mock.patch("pathlib.Path.home", return_value=home), windows_path_limit() as seen:
                    if fits:
                        marked = outbox.mark_older(outbox.keep(store, SERVICE, "/hooks/end?surface=codex", EVENT))
                        self.assertEqual(outbox.kept(store, SERVICE), [marked])
                        outbox.drop(marked)
                    else:
                        with self.assertRaises(outbox.NotKept) as failed:
                            outbox.keep(store, SERVICE, "/hooks/end?surface=codex", EVENT)
                        self.assertIn(f"Windows takes {WINDOWS_PATH_MOST} at most", str(failed.exception))
                self.assertEqual(seen["longest"], WINDOWS_PATH_MOST if fits else 0)
                self.assertEqual((home / ".chronicle-outbox").exists(), fits)

    def test_the_count_is_utf16s(self):
        """The last letter of the basic plane counts as one and the first past it as two, and a lone surrogate, as
        Python reads a byte it cannot decode in a file's name on a Mac or Linux, as one: UTF-16's own count."""
        for text in ("", "store", "\uffff", "\U00010000", WIDE * 3, "\udc80", "a\U0010ffffb"):
            with self.subTest(text=ascii(text)):
                self.assertEqual(outbox.windows_length(text), len(text.encode("utf-16-le", "surrogatepass")) // 2)
        self.assertEqual(outbox.windows_length(Path(WIDE)), 2)

    def test_connect_md_says_how_windows_counts(self):
        text = " ".join((Path(__file__).resolve().parent.parent / "docs" / "connect-details.md").read_text(
            encoding="utf-8").split())
        self.assertIn("Windows takes a path of 259 characters at most, and it counts a letter past the basic plane, "
                      "such as an emoji, as two. No path the outbox makes is longer by that count, whatever the store "
                      "folder.", text)


class WaitTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(tempfile.mkdtemp(prefix="chronicle-outbox-"))
        self.addCleanup(shutil.rmtree, self.store, ignore_errors=True)

    def kept_ago(self, seconds: float) -> Path:
        """One event, kept *seconds* ago: its name and its file's time say so."""
        where = outbox.keep(self.store, SERVICE, "/hooks/end?surface=codex", EVENT)
        when, rest = where.name.split("-", 1)
        then = int(when) - int(seconds * 1e9)
        older = where.with_name(f"{then:020d}-{rest}")
        where.rename(older)
        os.utime(older, ns=(then, then))
        return older

    def test_an_event_never_refused_is_ready_at_once(self):
        for seconds in (0, 600, 7200):
            with self.subTest(seconds=seconds):
                where = self.kept_ago(seconds)
                self.assertTrue(outbox.ready(where))
                outbox.drop(where)

    def test_an_event_stamped_a_moment_ahead_of_pythons_clock_is_not_waiting(self):
        """Windows stamps a new file more finely than Python 3.12 reads the clock there (15.6 ms steps), so an event
        kept a moment ago can read a little ahead of time.time(): it is ready all the same."""
        where = self.kept_ago(0)
        stamped = where.stat().st_mtime
        for behind in (0.016, outbox.STAMP_SLACK - 0.05):
            with self.subTest(behind=behind):
                self.assertTrue(outbox.ready(where, now=stamped - behind))
        self.assertFalse(outbox.ready(where, now=stamped - outbox.STAMP_SLACK - 0.05))   # beyond it, a wait

    def test_a_refused_event_waits_as_long_again_as_it_had_waited(self):
        where = self.kept_ago(600)
        now = time.time()
        outbox.wait(where, now=now)
        self.assertFalse(outbox.ready(where, now=now + 590))
        self.assertTrue(outbox.ready(where, now=now + 610))

    def test_a_refused_event_waits_an_hour_at_most(self):
        where = self.kept_ago(7200)
        now = time.time()
        outbox.wait(where, now=now)
        self.assertFalse(outbox.ready(where, now=now + outbox.WAIT_MOST - 10))
        self.assertTrue(outbox.ready(where, now=now + outbox.WAIT_MOST + 10))

    def test_a_clock_set_back_does_not_hold_an_event(self):
        where = self.kept_ago(7200)
        now = time.time()
        outbox.wait(where, now=now)                                  # until an hour from now
        self.assertTrue(outbox.ready(where, now=now - 2 * outbox.WAIT_MOST))

    def test_only_a_refusal_of_the_event_itself_makes_it_wait(self):
        answers = (200, 201, 204, 400, 401, 403, 404, 408, 409, 413, 422, 429, 500, 502, 503, 504)
        self.assertEqual([status for status in answers if outbox.taken(status)], [200, 201, 204])
        self.assertEqual([status for status in answers if outbox.refused(status)], [400, 404, 409, 413, 422])


class AsideTests(unittest.TestCase):
    """Events kept while the store folder's settings could not be read are kept aside, for no service yet, and moved to
    the folder of the service the settings name once they read (outbox.file_aside)."""

    def setUp(self):
        self.store = Path(tempfile.mkdtemp(prefix="chronicle-outbox-"))
        self.addCleanup(shutil.rmtree, self.store, ignore_errors=True)

    def event(self, n: int, session: str = "s-1") -> dict:
        return {"session_id": session, "hook_event_name": "SessionEnd", "event_id": f"{n:02x}" * 32}

    def names(self, service: str) -> list[str]:
        return [found.name for found in outbox.kept(self.store, service)]

    def test_the_name_an_event_kept_aside_is_for_is_no_services(self):
        self.assertEqual(outbox.ASIDE, "not known yet")
        self.assertNotEqual(outbox.ASIDE, outbox.THIS_COMPUTER)
        self.assertIsNone(place.CLOUD_ADDRESS.fullmatch(outbox.ASIDE))          # nor any address the settings take
        self.assertNotEqual(outbox.folder(self.store, outbox.ASIDE), outbox.folder(self.store, outbox.THIS_COMPUTER))

    def test_what_was_kept_aside_moves_to_the_service_named_under_the_name_it_had(self):
        """One rename an event: its name, which says when it was kept, stays, so it keeps its place among the
        service's own, and it is never in two places."""
        first = outbox.keep(self.store, outbox.ASIDE, "/hooks/end?surface=codex", self.event(1))
        own = outbox.keep(self.store, SERVICE, "/hooks/end?surface=codex", self.event(2))
        second = outbox.keep(self.store, outbox.ASIDE, "/hooks/end?surface=codex", self.event(3))
        self.assertEqual(outbox.aside(self.store), [first, second])
        self.assertEqual(outbox.aside_sessions(self.store), {outbox.session_of("s-1")})
        self.assertEqual(outbox.file_aside(self.store, SERVICE), 2)
        self.assertEqual(self.names(SERVICE), [first.name, own.name, second.name])      # in the order they were kept
        self.assertEqual((outbox.aside(self.store), outbox.aside_sessions(self.store)), ([], set()))
        self.assertEqual(self.names("https://another.example"), [])
        self.assertEqual(outbox.read(outbox.kept(self.store, SERVICE)[0])["body"], self.event(1))
        self.assertEqual(outbox.file_aside(self.store, SERVICE), 0)                     # nothing left to move

    def test_with_nothing_kept_aside_nothing_is_made(self):
        self.assertEqual(outbox.file_aside(self.store, SERVICE), 0)
        self.assertEqual(list(self.store.iterdir()), [])

    def test_one_the_service_keeps_already_is_taken_out_not_kept_twice(self):
        """An event Codex sent twice, once while the settings could not be read: one file an event, by its id."""
        outbox.keep(self.store, outbox.ASIDE, "/hooks/end?surface=codex", self.event(1))
        own = outbox.keep(self.store, SERVICE, "/hooks/end?surface=codex", self.event(1))
        self.assertEqual(outbox.file_aside(self.store, SERVICE), 0)
        self.assertEqual((self.names(SERVICE), outbox.aside(self.store)), ([own.name], []))

    def test_past_its_time_the_rest_stay_aside_for_the_next_hook(self):
        kept = [outbox.keep(self.store, outbox.ASIDE, "/hooks/end?surface=codex", self.event(n)) for n in (1, 2, 3)]
        self.assertEqual(outbox.file_aside(self.store, SERVICE, by=time.monotonic() - 1.0), 0)
        self.assertEqual(outbox.aside(self.store), kept)
        clock = iter([0.0, 0.0, 9.0, 9.0, 9.0])                 # past its time after the second look at the clock
        with mock.patch("parsica_chronicle.outbox.time.monotonic", lambda: next(clock)):
            self.assertEqual(outbox.file_aside(self.store, SERVICE, by=5.0), 2)
        self.assertEqual((self.names(SERVICE), outbox.aside(self.store)), ([kept[0].name, kept[1].name], [kept[2]]))

    def test_one_that_cannot_be_moved_now_stays_aside_and_the_rest_move(self):
        held, moves = outbox.keep(self.store, outbox.ASIDE, "/hooks/end?surface=codex", self.event(1)), os.replace
        free = outbox.keep(self.store, outbox.ASIDE, "/hooks/end?surface=codex", self.event(2, session="s-2"))

        def replace(source, target):
            if Path(source) == held:
                raise PermissionError(13, "held by another program")
            return moves(source, target)
        with mock.patch("parsica_chronicle.outbox.os.replace", replace):
            self.assertEqual(outbox.file_aside(self.store, SERVICE), 1)
        self.assertEqual((outbox.aside(self.store), self.names(SERVICE)), ([held], [free.name]))
        self.assertEqual(outbox.aside_sessions(self.store), {outbox.session_of("s-1")})

    def test_an_end_marked_older_holds_nothing_of_its_session_back_while_aside(self):
        where = outbox.keep(self.store, outbox.ASIDE, "/hooks/end?surface=codex", self.event(1))
        marked = outbox.mark_older(where)
        self.assertEqual((outbox.aside(self.store), outbox.aside_sessions(self.store)), ([marked], set()))
        self.assertEqual(outbox.file_aside(self.store, SERVICE), 1)
        self.assertTrue(outbox.older(outbox.kept(self.store, SERVICE)[0]))      # moved with its mark

    def test_file_aside_never_raises(self):
        outbox.keep(self.store, outbox.ASIDE, "/hooks/end?surface=codex", self.event(1))
        with mock.patch("parsica_chronicle.outbox.folder", side_effect=outbox.NotKept("nowhere")):
            self.assertEqual(outbox.file_aside(self.store, SERVICE), 0)
        with mock.patch("parsica_chronicle.outbox._folders", side_effect=PermissionError(13, "no")):
            self.assertEqual(outbox.file_aside(self.store, SERVICE), 0)


class SettingsReadTests(unittest.TestCase):
    """A hook reads settings it cannot read again, for a quarter of a second at most (place.settled), and says why it
    could not, in words that hold no value from the file (place.read_choices)."""

    def setUp(self):
        self.store = Path(tempfile.mkdtemp(prefix="chronicle-settings-"))
        self.addCleanup(shutil.rmtree, self.store, ignore_errors=True)
        self.file = self.store / place.SETTINGS_FILE

    def test_what_is_read_and_why_not(self):
        self.assertEqual(place.read_choices(self.store), ({}, None))            # no settings yet: nothing chosen
        self.file.write_text('{"local": {"token": "file", "port": 31999}}', encoding="utf-8")
        self.assertEqual(place.read_choices(self.store), ({"token": "file", "port": 31999}, None))
        self.assertEqual(place.choices(self.store), {"token": "file", "port": 31999})
        for text, why in (("{", f"{self.file} is not valid JSON"),
                          ("[]", f"{self.file} is not a JSON object of settings"),
                          ('{"local": {"port": "s3cret-value"}}', "local port must be a number from 1024 to 65535")):
            with self.subTest(text=text):
                self.file.write_text(text, encoding="utf-8")
                self.assertEqual(place.read_choices(self.store), (None, why))
                self.assertIsNone(place.choices(self.store))
        self.file.write_bytes(b"\xff\xfe not utf-8")
        self.assertEqual(place.read_choices(self.store), (None, f"{self.file} cannot be read: UnicodeDecodeError"))
        self.file.unlink()
        self.file.mkdir()                                       # a folder, which no system reads as a file
        found, why = place.read_choices(self.store)
        self.assertIsNone(found)
        self.assertRegex(why, "^" + re.escape(f"{self.file} cannot be read: ") + r"[A-Za-z]+Error$")

    def test_it_is_read_again_until_it_reads(self):
        answers = iter([(None, "held"), (None, "held"), ({"token": "file"}, None)])
        began = time.monotonic()
        self.assertEqual(place.settled(lambda: next(answers)), ({"token": "file"}, None))
        self.assertLess(time.monotonic() - began, place.SETTINGS_SECONDS)       # two short waits, not the whole time
        self.assertEqual(list(answers), [])

    def test_one_that_reads_at_once_is_read_once_with_no_wait(self):
        reads = []
        with mock.patch("parsica_chronicle.place.time.sleep", side_effect=AssertionError("no wait")):
            self.assertEqual(place.settled(lambda: (reads.append(1) or {}, None)), ({}, None))
        self.assertEqual(reads, [1])

    def test_one_that_stays_unreadable_is_given_up_after_a_quarter_second(self):
        self.assertEqual((place.SETTINGS_SECONDS, place.SETTINGS_STEP), (0.25, 0.05))
        reads = []

        def held():
            reads.append(time.monotonic())
            return None, f"read {len(reads)}"
        began = time.monotonic()
        found, why = place.settled(held)
        spent = time.monotonic() - began
        self.assertEqual((found, why), (None, f"read {len(reads)}"))            # the last reason, not the first
        self.assertGreaterEqual(spent, place.SETTINGS_SECONDS)
        self.assertLess(spent, place.SETTINGS_SECONDS + 0.5)
        self.assertGreaterEqual(len(reads), 3)
        self.assertGreaterEqual(reads[-1] - began, place.SETTINGS_SECONDS)      # one last read once the time is up


if __name__ == "__main__":
    unittest.main()
