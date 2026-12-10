"""The store folder of a command that is given none: the usual one, .chronicle in the home folder.

Every command that takes --store used to need it, or CHRONICLE_STORE_PATH, and only chronicle local fell back to the
usual folder. Now each does, when a Chronicle is there. Nothing is made in a folder nobody named: a command that made
one would show an empty store as if it were the person's, or save a setting where no service reads it. The service
itself takes no --store, and for it the variable still has no default, on purpose.

Every home folder here is a temporary one.
"""

import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import config, settings
from parsica_chronicle.__main__ import main
from parsica_chronicle.config import ConfigError
from parsica_chronicle.store import Store

from helpers import bare_env

ROOT = Path(__file__).resolve().parent.parent
# The commands that read their configuration through config.for_command: one harmless way to run each. Those that
# work on a store, and those that show and save its settings.
ON_A_STORE = (["stats"], ["rebuild"], ["archive"], ["links", "check"], ["oauth", "list"], ["jobs", "failed"],
              ["redo", "--dry-run"], ["reread", "--dry-run"], ["dedup", "--report"],
              ["enrich", "--backfill", "--dry-run"], ["import", "nothing.json"])
SETTINGS = (["settings"], ["provider"], ["model"], ["fallbacks"], ["effort"], ["address"], ["price"], ["copies"],
            ["key", "anthropic", "--remove"])
COMMANDS = ON_A_STORE + SETTINGS


class UsualStoreCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-usual-home-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.usual = self.home / ".chronicle"

    def chronicle(self, *words, **env):
        """The command line, with this home folder and nothing else in the environment but what is given."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, bare_env(HOME=str(self.home), USERPROFILE=str(self.home), **env), clear=True), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(list(words))
            except SystemExit as stop:                  # argparse's own way out, for a command written wrong
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def set_up(self):
        """A Chronicle in the usual folder, as setup leaves one: its settings and its store."""
        self.usual.mkdir()
        settings.write(self.usual, {"CHRONICLE_MODEL": "the-usual-folders-model"})
        Store(self.usual / "chronicle.db")

    def refusal(self):
        return (f"chronicle: no store folder was named, and the usual one, {self.usual}, holds no Chronicle. Name the "
                "folder with --store, or set CHRONICLE_STORE_PATH\n")


class UsedTests(UsualStoreCase):
    def test_a_command_given_no_folder_uses_the_usual_one(self):
        self.set_up()
        code, out, err = self.chronicle("settings")
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"Store folder: {self.usual}\n", out)
        self.assertIn("the-usual-folders-model", out)
        self.assertEqual(self.chronicle("model")[1], "model: the-usual-folders-model (saved)\n")
        code, out, _err = self.chronicle("provider", "none")
        self.assertEqual(code, 0)
        self.assertIn(f"Settings file: {self.usual / 'settings.json'}.", out)
        self.assertEqual(settings.read(self.usual)["CHRONICLE_PROVIDER"], "none")
        code, out, _err = self.chronicle("oauth", "list")
        self.assertEqual((code, out), (0, "0 client(s), 0 grant(s)\n"))

    def test_its_store_alone_or_its_settings_alone_is_a_chronicle(self):
        self.usual.mkdir()
        Store(self.usual / "chronicle.db")
        self.assertEqual(self.chronicle("oauth", "list")[0], 0)
        (self.usual / "chronicle.db").unlink()
        for left in self.usual.iterdir():               # what SQLite keeps beside it
            left.unlink()
        settings.write(self.usual, {"CHRONICLE_MODEL": "a-model"})
        self.assertEqual(self.chronicle("model")[1], "model: a-model (saved)\n")

    def test_the_environment_names_another_folder_and_the_command_line_wins_over_both(self):
        self.set_up()
        named = self.home / "named in the environment"
        named.mkdir()
        settings.write(named, {"CHRONICLE_MODEL": "the-environments"})
        typed = self.home / "typed"
        typed.mkdir()
        settings.write(typed, {"CHRONICLE_MODEL": "the-command-lines"})
        env = {"CHRONICLE_STORE_PATH": str(named)}
        self.assertEqual(self.chronicle("model", **env)[1], "model: the-environments (saved)\n")
        self.assertEqual(self.chronicle("model", "--store", str(typed), **env)[1], "model: the-command-lines (saved)\n")
        self.assertEqual(self.chronicle("model", CHRONICLE_STORE_PATH="  ")[1],           # a blank is not a folder
                         "model: the-usual-folders-model (saved)\n")

    def test_a_tilde_typed_is_the_home_folder_whatever_the_shell_did_with_it(self):
        """PowerShell 5.1 hands ~ on as it was typed. chronicle local read it as the home folder; now each does."""
        self.set_up()
        for typed in ("~/.chronicle", "~"):
            with self.subTest(typed=typed):
                code, out, err = self.chronicle("settings", "--store", typed)
                self.assertEqual((code, err), (0, ""))
        self.assertIn(f"Store folder: {self.usual}\n", self.chronicle("settings", "--store", "~/.chronicle")[1])
        self.assertEqual(self.chronicle("oauth", "list", "--store", "~/.chronicle")[0], 0)


class CloudConnectedTests(UsualStoreCase):
    """chronicle cloud setup keeps this computer's connection in the usual folder's settings, and the store and its
    settings are in the cloud. A command given no folder used to stop there. Counting those settings as a
    Chronicle would have made an empty store in the folder and shown it as the person's."""
    ADDRESS = "https://chronicle-abcd.fly.dev"

    def connect(self, **more):
        self.usual.mkdir()
        settings.write(self.usual, {"local": {"cloud": self.ADDRESS, "token": "file", **more}})

    def cloud_refusal(self):
        return (f"chronicle: no store folder was named, and the usual one, {self.usual}, is not used here: this "
                f"computer connects to a Chronicle in the cloud, at {self.ADDRESS}, and its store and its settings "
                "are there. To work on a store on this computer, name its folder with --store\n")

    def settings_refusal(self, folder=None):
        """What a setting command says of a folder that is a connection to a Chronicle in the cloud."""
        return (f"chronicle: {folder or self.usual} is this computer's connection to a Chronicle in the cloud, at "
                f"{self.ADDRESS}. That Chronicle's settings are kept in the cloud, and no service reads a setting "
                "saved in this folder, so nothing is saved here. To change one, use the service's own page at Fly.io "
                "or Render, where its secrets or environment variables are kept, or run this command in the "
                "service's shell: at Fly.io, fly ssh console --app NAME, with your app's name, or the Shell page at "
                "Render\n")

    def test_on_a_computer_that_connects_to_the_cloud_the_usual_folder_is_never_used(self):
        self.connect()
        for left in ("no store", "a store left from before"):
            if left != "no store":
                Store(self.usual / "chronicle.db")
            before = sorted(path.name for path in self.home.rglob("*"))
            kept = (self.usual / "settings.json").read_bytes()
            for words in ON_A_STORE:
                with self.subTest(left=left, words=words):
                    self.assertEqual(self.chronicle(*words), (2, "", self.cloud_refusal()))
            for words in SETTINGS:                      # the same stop, and where the settings are changed
                with self.subTest(left=left, words=words):
                    self.assertEqual(self.chronicle(*words), (2, "", self.settings_refusal()))
            self.assertEqual(sorted(path.name for path in self.home.rglob("*")), before)     # nothing was made
            self.assertEqual((self.usual / "settings.json").read_bytes(), kept)              # and nothing saved

    # Every setting command, in a form that would save: none does, in a folder that is a connection to the cloud.
    SAVING = (["provider", "openai"], ["provider", "none"], ["model", "some-model"], ["model", "--clear"],
              ["fallbacks", "none"], ["effort", "high"], ["address", "https://proxy.example.test/v1"],
              ["price", "1", "2"], ["copies", "off"], ["key", "openai"], ["key", "openai", "--remove"])

    def test_a_setting_is_not_saved_where_no_service_reads_it_and_the_command_says_where_it_is_changed(self):
        """The folder was refused only when no folder was named. Named with --store, or by CHRONICLE_STORE_PATH, a
        setting command saved into the connection's own file, which no service reads, and said it was saved. Now
        each stops whichever way the folder is named, and says where that Chronicle's settings are changed."""
        self.connect()
        kept = (self.usual / "settings.json").read_bytes()
        named = ((), ("--store", str(self.usual)), ("--store", "~/.chronicle"))
        for words in list(SETTINGS) + list(self.SAVING):
            for folder in named:
                with self.subTest(words=words, folder=folder):
                    self.assertEqual(self.chronicle(*words, *folder), (2, "", self.settings_refusal()))
            with self.subTest(words=words, folder="CHRONICLE_STORE_PATH"):
                self.assertEqual(self.chronicle(*words, CHRONICLE_STORE_PATH=str(self.usual)),
                                 (2, "", self.settings_refusal()))
        self.assertEqual((self.usual / "settings.json").read_bytes(), kept)
        self.assertEqual(sorted(path.name for path in self.usual.iterdir()), ["settings.json"])

    def test_any_folder_that_is_a_connection_is_refused_not_the_usual_one_alone(self):
        other = self.home / "another connection"
        other.mkdir()
        settings.write(other, {"local": {"cloud": self.ADDRESS, "token": "file"}})
        self.assertEqual(self.chronicle("provider", "openai", "--store", str(other)),
                         (2, "", self.settings_refusal(other)))
        self.assertNotIn("CHRONICLE_PROVIDER", settings.read(other))

    def test_a_store_on_this_computer_named_beside_the_connection_still_takes_its_settings(self):
        self.connect()
        mine = self.home / "a store of my own"
        code, out, err = self.chronicle("provider", "none", "--store", str(mine))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(settings.read(mine)["CHRONICLE_PROVIDER"], "none")

    def test_named_on_the_command_line_a_command_that_works_on_a_store_reads_the_folder_as_it_was(self):
        self.connect()
        code, out, err = self.chronicle("oauth", "list", "--store", str(self.usual))
        self.assertEqual((code, out, err), (0, "0 client(s), 0 grant(s)\n", ""))

    def test_a_connection_removed_since_takes_settings_again(self):
        self.connect(removed=True)
        code, out, err = self.chronicle("provider", "none", "--store", str(self.usual))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(settings.read(self.usual)["CHRONICLE_PROVIDER"], "none")

    def test_a_connection_removed_since_is_no_sign_of_a_store_and_a_store_left_there_is(self):
        self.connect(removed=True)
        before = sorted(path.name for path in self.home.rglob("*"))
        self.assertEqual(self.chronicle("stats"), (2, "", self.refusal()))
        self.assertEqual(sorted(path.name for path in self.home.rglob("*")), before)
        Store(self.usual / "chronicle.db")
        self.assertEqual(self.chronicle("oauth", "list"), (0, "0 client(s), 0 grant(s)\n", ""))

    def test_settings_that_cannot_be_read_stop_the_command_with_the_reason(self):
        self.usual.mkdir()
        (self.usual / "settings.json").write_text("{not json", encoding="utf-8")
        code, out, err = self.chronicle("stats")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("settings.json", err)
        self.assertFalse((self.usual / "chronicle.db").exists())


class RunTests(UsualStoreCase):
    """redo --run and reread --run work a store's queue in this process, which is for a restored copy where no
    service runs. The usual folder is where a service on this computer runs, so --run is never given it."""
    NAMES = ("chronicle: --run works the queue in this process, for a restored copy where no service runs, so it is "
             "never given the usual folder, where a service may be running. Name the copy's folder with --store, or "
             "set CHRONICLE_STORE_PATH\n")

    def test_run_is_never_given_the_usual_folder(self):
        self.set_up()
        for command in ("redo", "reread"):
            with self.subTest(command=command):
                self.assertEqual(self.chronicle(command, "--run"), (2, "", self.NAMES))
                self.assertEqual(self.chronicle(command, "--run", CHRONICLE_STORE_PATH=" "), (2, "", self.NAMES))

    def test_with_its_folder_named_it_goes_on_as_before(self):
        self.set_up()
        for command in ("redo", "reread"):
            with self.subTest(command=command):
                self.assertEqual(self.chronicle(command, "--run", "--store", str(self.usual))[::2], (0, ""))
                self.assertEqual(self.chronicle(command, "--run", CHRONICLE_STORE_PATH=str(self.usual))[::2], (0, ""))

    def test_without_run_the_usual_folder_is_used(self):
        self.set_up()
        for command in ("redo", "reread"):
            with self.subTest(command=command):
                self.assertEqual(self.chronicle(command)[::2], (0, ""))
                self.assertEqual(self.chronicle(command, "--dry-run")[::2], (0, ""))


class NothingMadeTests(UsualStoreCase):
    def test_with_no_chronicle_in_the_usual_folder_every_command_stops_and_makes_nothing(self):
        for there in ("nothing", "an empty folder", "a folder of something else"):
            if there != "nothing":
                self.usual.mkdir(exist_ok=True)
            if there == "a folder of something else":
                (self.usual / "notes.txt").write_text("not Chronicle's\n", encoding="utf-8")
            before = sorted(path.name for path in self.home.rglob("*"))
            for words in COMMANDS:
                with self.subTest(there=there, words=words):
                    code, out, err = self.chronicle(*words)
                    self.assertEqual((code, out, err), (2, "", self.refusal()))
            self.assertEqual(sorted(path.name for path in self.home.rglob("*")), before)     # nothing was made

    def test_every_command_that_takes_a_store_folder_is_one_of_these_or_falls_back_by_chronicle_locals_rule(self):
        """A command added with --store and neither rule would bring the old need for it back."""
        source = (ROOT / "src" / "parsica_chronicle" / "__main__.py").read_text(encoding="utf-8")
        self.assertEqual(source.count('p.add_argument("--store", help=STORE_HELP)'), 11)
        self.assertEqual(source.count("overrides CHRONICLE_STORE_PATH"), 1)             # the service's own
        self.assertIn('"overrides CHRONICLE_STORE_PATH, which the service needs: it has no default"', source)
        names = sorted({words[0] for words in COMMANDS})
        self.assertEqual(len(names), 20)
        commands = (ROOT / "src" / "parsica_chronicle" / "commands.py").read_text(encoding="utf-8")
        self.assertIn('p.add_argument("--store", help=config.STORE_HELP)', commands)
        self.assertNotIn("os.environ", commands)                        # only through config.for_command
        self.assertEqual(config.STORE_HELP, "the store folder; default CHRONICLE_STORE_PATH, else .chronicle in your "
                                            "home folder, when a Chronicle is there")

    def test_with_no_home_folder_to_be_found_it_says_so(self):
        with mock.patch.object(Path, "home", side_effect=RuntimeError("no home")):
            code, out, err = self.chronicle("stats")
            self.assertEqual((code, out), (2, ""))
            self.assertEqual(err, "chronicle: no home folder can be found, so the store folder cannot be told: name it "
                                  "in full with --store or CHRONICLE_STORE_PATH\n")
            code, _out, err = self.chronicle("settings")
            self.assertEqual(code, 2)
            self.assertIn("no home folder can be found", err)


class ServiceTests(UsualStoreCase):
    """The service is never given the usual folder. Started with its variable lost, it would answer from whatever
    store the home folder happens to hold, so for the service the variable has no default, on purpose, as before."""

    def test_the_service_never_falls_back_to_the_usual_folder(self):
        self.set_up()
        with mock.patch("uvicorn.run") as run:
            code, _out, err = self.chronicle("serve", CHRONICLE_TOKENS="t" * 40)
        self.assertEqual(code, 2)
        self.assertIn("CHRONICLE_STORE_PATH is not set. It has no default on purpose", err)
        run.assert_not_called()

    def test_reading_the_configuration_itself_has_no_default(self):
        self.set_up()
        env = bare_env(HOME=str(self.home), USERPROFILE=str(self.home), CHRONICLE_TOKENS="t" * 40)
        with self.assertRaises(ConfigError) as caught:
            config.load(env)
        self.assertIn("It has no default on purpose", str(caught.exception))
        with self.assertRaises(ConfigError):
            config.store_path(env)

    def test_only_a_command_that_takes_the_folder_is_given_the_usual_one(self):
        self.set_up()
        env = bare_env(HOME=str(self.home), USERPROFILE=str(self.home))
        with mock.patch.dict(os.environ, env, clear=True):
            asked = mock.Mock(spec=["store"], store=None)
            self.assertNotIn("CHRONICLE_STORE_PATH", config.for_command(asked, usual=False))     # as the service asks
            self.assertNotIn("CHRONICLE_STORE_PATH", config.for_command(mock.Mock(spec=[])))     # no --store to take
            self.assertEqual(config.for_command(asked)["CHRONICLE_STORE_PATH"], str(self.usual))
            named = mock.Mock(spec=["store"], store="~/elsewhere")
            self.assertEqual(config.for_command(named, usual=False)["CHRONICLE_STORE_PATH"],
                             str(self.home / "elsewhere"))                                   # what it is told, it takes


if __name__ == "__main__":
    unittest.main()
