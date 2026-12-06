"""chronicle clients: the answers setup keeps about Claude Code and Codex, in the store folder's settings under local,
checked by the rules the hooks read those settings by (place.py). Temporary folders only.

The setup tool runs it with the answers on its install line, and reads them back when the line is run again with
none of them (tests/test_plugin.py, KeptAnswersTests, runs it for real there too).
"""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import local, place, settings
from parsica_chronicle.__main__ import main

from helpers import temp_store_path


class ClientsCommandTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(temp_store_path())
        self.project = Path(tempfile.mkdtemp(prefix="chronicle-project-"))

    def clients(self, *words, store=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["clients", "--store", str(store or self.store), *words])
        return code, out.getvalue(), err.getvalue()

    def kept(self):
        return local.chosen(self.store)

    def test_with_nothing_kept_it_says_what_setup_does_and_writes_nothing(self):
        code, out, _err = self.clients()
        self.assertEqual(code, 0)
        self.assertIn("The answers setup keeps, in %s:\n" % (self.store / "settings.json"), out)
        self.assertIn("  Claude Code   not given: setup connects its tools, and its plugin brings the hooks\n", out)
        self.assertIn("  Codex         not given: setup leaves Codex out\n", out)
        self.assertIn("This command connects and disconnects nothing; setup does, each time it runs.\n", out)
        self.assertFalse((self.store / "settings.json").exists())

    def test_each_answer_is_kept_and_said(self):
        project = str(self.project)
        for words, kept, said in (
                (["--claude", "no"], {"claude": "no"}, "  Claude Code   no: setup leaves Claude Code out\n"),
                (["--claude", "yes", "--codex", "every"], {"claude": "yes", "codex": "every"},
                 "  Codex         every Codex session\n"),
                (["--codex", project], {"claude": "yes", "codex": project},
                 "  Codex         the Codex sessions in %s\n" % project),
                (["--codex", "no"], {"claude": "yes"}, "  Codex         not given: setup leaves Codex out\n")):
            with self.subTest(words=words):
                code, out, err = self.clients(*words)
                self.assertEqual(code, 0, err)
                self.assertEqual(self.kept(), kept)
                self.assertIn(said, out)
        _code, out, _err = self.clients()
        self.assertIn("  Claude Code   yes: its tools, and Chronicle's hooks in its own settings unless its plugin "
                      "brings them\n", out)

    def test_a_project_named_from_the_home_folder_is_kept_as_its_full_path(self):
        (self.project / "storefront").mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(self.project), "USERPROFILE": str(self.project)}):
            code, _out, err = self.clients("--codex", "~/storefront")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.kept(), {"codex": str(self.project / "storefront")})

    def test_what_it_refuses_changes_nothing(self):
        self.clients("--claude", "no")
        a_file = self.project / "notes.txt"
        a_file.write_text("someone's own file", encoding="utf-8")
        for words, said in ((["--codex", "storefront"], "the project folder must be an absolute path, got "
                                                        "'storefront'"),
                            (["--codex", str(self.project / "gone")], "%s is not a folder" % (self.project / "gone")),
                            (["--codex", str(a_file)], "%s is not a folder" % a_file),
                            (["--codex", str(self.project) + "\nmore"],
                             "the project folder must be a path on one line")):
            with self.subTest(words=words):
                code, out, err = self.clients(*words)
                self.assertEqual(code, 2)
                self.assertIn("chronicle: " + said, err)
                self.assertEqual(out, "")
                self.assertEqual(self.kept(), {"claude": "no"})
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            main(["clients", "--store", str(self.store), "--claude", "maybe"])

    def test_without_a_store_folder_it_keeps_nothing_and_says_so(self):
        gone = self.store / "not-there"
        code, _out, err = self.clients("--claude", "no", store=gone)
        self.assertEqual(code, 2)
        self.assertIn("chronicle: there is no store folder at %s yet; setup makes it" % gone, err)
        self.assertFalse(gone.exists())

    def test_the_answers_and_every_other_choice_keep_each_other(self):
        local.save_choices(self.store, port=25001, token="file", backups="rolling")
        self.assertEqual(self.clients("--claude", "no", "--codex", "every")[0], 0)
        local._mark_removed(self.store, True)                   # remove keeps them, for setup run again
        local.save_choices(self.store, port=25002)              # and so does setup
        local._forget(self.store, "backups")
        kept = {"port": 25002, "token": "file", "removed": True, "claude": "no", "codex": "every"}
        self.assertEqual(self.kept(), kept)
        self.assertEqual(place.choices(self.store), kept)       # as a hook reads them
        self.clients("--codex", "no")
        self.assertEqual(self.kept(), {"port": 25002, "token": "file", "removed": True, "claude": "no"})


class SettingsRuleTests(unittest.TestCase):
    """What the settings may hold for the answers, by the rules settings.py and the hooks read them by."""

    def test_the_answers_it_takes(self):
        folder = str(Path(tempfile.gettempdir()).resolve())
        for value in ({"claude": "yes"}, {"claude": "no"}, {"codex": "every"}, {"codex": folder},
                      {"port": 24766, "token": "file", "claude": "no", "codex": folder}):
            with self.subTest(value=value):
                self.assertIsNone(place.local_problem(value))

    def test_what_it_refuses(self):
        folder = str(Path(tempfile.gettempdir()).resolve())
        for value in ({"claude": "maybe"}, {"claude": True}, {"claude": ""}, {"codex": "some"}, {"codex": ""},
                      {"codex": "relative/folder"}, {"codex": 7}, {"codex": [folder]}, {"codex": folder + "\nmore"},
                      {"codex": folder + "\x00"}, {"codex": folder + "/" + "a" * 5000}, {"clients": "yes"}):
            with self.subTest(value=sorted(value)):
                self.assertIsNotNone(place.local_problem(value))
                store = Path(temp_store_path())
                with self.assertRaises(settings.SettingsError):
                    settings.write(store, {settings.LOCAL: value})
                (store / "settings.json").write_text(json.dumps({settings.LOCAL: value}), encoding="utf-8")
                self.assertIsNone(place.choices(store))         # a hook will not read a file holding it

    def test_the_rule_names_them(self):
        self.assertEqual(place.local_problem({"secret": "x"}),
                         "local may hold only port, token, backups, removed, cloud, fly, claude and codex")
        self.assertEqual(place.local_problem({"claude": "maybe"}), "local claude must be yes or no")
        self.assertEqual(place.local_problem({"codex": "some"}),
                         "local codex must be every, or the full path of one project's folder")


if __name__ == "__main__":
    unittest.main()
