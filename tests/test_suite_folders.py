"""The suite's own temporary folders (helpers.py): every folder a test makes goes when the test ends, so a run of the
suite leaves nothing behind it. One run used to leave a folder for every store it made, and two suites' runs filled a
disk. And the run's home folder is a temporary folder of its own, so that no test writes under a real one.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import helpers
from parsica_chronicle.store import Store


class FolderTests(unittest.TestCase):
    def test_every_folder_a_test_makes_goes_when_the_test_ends(self):
        """A test inside this one makes three folders: the helpers' store folder, a store in it; one of its own, a
        file in it; and one through make_ctx. They are there while it runs and gone once it ends. A folder this test
        made before it is still here: each test removes its own."""
        outer = tempfile.mkdtemp(prefix="chronicle-test-")
        made = []

        class Inner(unittest.TestCase):
            def test_it(inner):
                store = helpers.temp_store_path()
                Store(Path(store) / "chronicle.db")
                own = tempfile.mkdtemp(prefix="chronicle-test-")
                Path(own, "a.txt").write_text("kept for the test alone", encoding="utf-8")
                made.extend([store, own, str(helpers.db_path_of(helpers.make_ctx()).parent)])
                for path in made:
                    inner.assertTrue(os.path.isdir(path), path)

        result = unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromTestCase(Inner).run(result)
        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual(len(made), 3)
        self.assertEqual([path for path in made if os.path.exists(path)], [])     # gone once the test ended
        self.assertTrue(os.path.isdir(outer))                                       # this test's own, still here

    def test_a_folder_made_while_no_test_runs_goes_when_the_run_ends(self):
        """A folder made outside any test, such as the store a class of tests shares from setUpClass, goes when the
        run ends. A run of its own, in a process of its own: it makes one, with a file in it, and ends."""
        script = ("import tempfile, pathlib, helpers\n"
                  "made = tempfile.mkdtemp(prefix='chronicle-test-')\n"
                  "pathlib.Path(made, 'shared.txt').write_text('shared by a class of tests')\n"
                  "print(made)\n")
        run = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120,
                             env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})
        self.assertEqual(run.returncode, 0, run.stderr)
        made = run.stdout.strip()
        self.assertTrue(made.startswith(tempfile.gettempdir()), made)
        self.assertFalse(os.path.exists(made))


class HomeTests(unittest.TestCase):
    CHILD = """if True:
        import json, os, subprocess, sys
        from pathlib import Path
        import helpers
        from parsica_chronicle import outbox
        ask = [sys.executable, "-c", "import pathlib; print(pathlib.Path.home())"]
        started = subprocess.run(ask, capture_output=True, text=True, timeout=60)
        clean = subprocess.run(ask, capture_output=True, text=True, timeout=60,
                               env=helpers.bare_env(PATH=os.environ.get("PATH", "")))
        base = Path(sys.argv[1])
        store = helpers.long_folder(base, max(130, len(str(base)) + 2))     # too long for an outbox of its own
        try:
            kept = str(outbox.keep(store, "cloud", "/hooks/end", {"event_id": "ab" * 32}))
        except outbox.NotKept as exc:
            kept = f"not kept: {exc}"
        print(json.dumps({"home": str(Path.home()), "started": started.stdout.strip(), "clean": clean.stdout.strip(),
                          "env": [helpers.bare_env().get(name) for name in ("HOME", "USERPROFILE")], "kept": kept}))
    """

    def test_no_test_writes_under_the_home_folder_the_run_was_given(self):
        """A run of its own, in a process of its own, given a home folder (as a person's own) and a temporary folder
        as it is or of 113 characters, as the run that left 308 entries in the home folder it was given had, or
        longer where this run's own is longer. It keeps an event for a store folder too long for an outbox of its
        own, which goes to the home folder, and asks a command started with its environment, and one started with
        bare_env, where their home is. Its home folder, theirs and bare_env's are one temporary folder of its own,
        gone when it ends; the event is kept there or not at all; and the home folder it was given is left empty."""
        for length in (None, 113):
            with self.subTest(temporary=length or "as it is"):
                temporary = Path(tempfile.gettempdir())
                if length is not None:
                    room = Path(tempfile.mkdtemp(prefix="chronicle-tmp-"))
                    temporary = helpers.long_folder(room, max(length, len(str(room)) + 2))
                given = Path(tempfile.mkdtemp(prefix="chronicle-given-home-"))
                base = Path(tempfile.mkdtemp(prefix="chronicle-test-"))
                env = {**os.environ, "HOME": str(given), "USERPROFILE": str(given), "TMPDIR": str(temporary),
                       "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
                run = subprocess.run([sys.executable, "-c", self.CHILD, str(base)], capture_output=True, text=True,
                                     timeout=120, env=env)
                self.assertEqual(run.returncode, 0, run.stderr)
                seen = json.loads(run.stdout.strip().splitlines()[-1])
                self.assertEqual(os.listdir(given), [])
                home = Path(seen["home"])
                self.assertTrue(home != temporary and home.is_relative_to(temporary), seen)
                self.assertEqual([seen["started"], seen["clean"], *seen["env"]], [str(home)] * 4)
                if not seen["kept"].startswith("not kept: "):
                    self.assertTrue(Path(seen["kept"]).is_relative_to(home / ".chronicle-outbox"), seen)
                self.assertFalse(home.exists())                                 # gone when its run ended


if __name__ == "__main__":
    unittest.main()
