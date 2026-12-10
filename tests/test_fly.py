"""The guided command's road to Fly.io (fly.py), and fly.toml: what it asks Fly.io's own tool to do, in what order;
that the token goes to Fly.io on the tool's input alone, never on a command line or a screen; that a step that stops
is taken up again with nothing made twice; and that fly.toml agrees with the container it deploys.

A stand-in plays fly, and another the new machine's /health. Nothing reaches Fly.io or the network, nothing waits,
and the home and store folders are temporary folders.
"""

import argparse
import ast
import io
import os
import re
import shutil
import sys
import tempfile
import tomllib
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import cloud, extras, fly, keychain, local, remote
from parsica_chronicle.__main__ import main

from helpers import MemoryKeychain, owner_only

ROOT = Path(__file__).resolve().parent.parent
REPOSITORY_CONFIG = tomllib.loads((ROOT / "fly.toml").read_text(encoding="utf-8"))
TRIAL = "Without a card on it, a Fly.io account is on Fly.io's trial"      # setup's line, said before anything is made


class FakeFly:
    """Plays fly: writes down each command, without the program's own name, and what it was given on its input, and
    answers each step with its status."""

    def __init__(self):
        self.ran: list[list[str]] = []
        self.given: list[str | None] = []
        self.printed: list[str] = []               # what the command had printed when each fly command ran
        self.signed_in = True
        self.failing: set[str] = set()          # the first word of each command that fails, or "login"
        self.regions = {code for code, _place in fly.REGIONS}     # the regions it makes a volume in
        self.account = "owner@example.com"         # the email fly auth whoami prints for the account signed in to

    def __call__(self, argv, given=None):
        words = [str(word) for word in argv[1:]]
        self.ran.append(words)
        self.given.append(given)
        self.printed.append(getattr(sys.stdout, "getvalue", str)())
        if words[:2] == ["auth", "whoami"]:
            if self.signed_in:
                print(self.account)                # as fly does: the email alone, on a line of its own
            return 0 if self.signed_in else 1
        if words[:2] == ["auth", "login"]:
            self.signed_in = "login" not in self.failing
            return 0 if self.signed_in else 1
        if words[:2] == ["volumes", "create"] and words[words.index("--region") + 1] not in self.regions:
            return 1
        return 1 if words[0] in self.failing else 0

    def steps(self):
        """The commands, by their first two words."""
        return [" ".join(words[:2]) for words in self.ran]

    def forget(self):
        """Start the record again: the commands, what each was given and what was printed before it."""
        self.ran, self.given, self.printed = [], [], []


class FlyCase(unittest.TestCase):
    APP = "chronicle-test1"

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.store = self.home / ".chronicle"
        self.fly = FakeFly()
        self.found = "/usr/local/bin/fly"
        self.answers: list[str] = []
        self.terminal = True
        self.health = (200, {"service": "chronicle", "version": "1.0.0", "local": False,
                             "stats": {"counts": {"records": 3, "journal": 4}}})
        self.looked: list[tuple[str, str]] = []
        self.waits: list[float] = []
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CHRONICLE_STORE_PATH", None)
        os.environ.pop("FLYCTL_INSTALL", None)                  # Fly.io's folders are the home folder's alone here
        for target, name, value in (
                (fly, "FIND", lambda: self.found), (fly, "RUN", self.fly), (fly, "SLEEP", self.waits.append),
                (local, "someone_to_ask", lambda: self.terminal), (local, "_answer", self.type),
                (remote, "ask_health", self.look), (local, "_bring_up", self.nothing_starts),
                (local, "_start_service", self.nothing_starts), (local, "_login_entry", lambda: None)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def type(self, prompt):
        if not self.answers:
            raise AssertionError(f"a question was asked where none was expected: {prompt}")
        return self.answers.pop(0)

    def look(self, address, token):
        self.looked.append((address, token))
        return self.health

    def nothing_starts(self, *args, **kwargs):
        raise AssertionError("nothing may be started on this computer for a Chronicle in the cloud")

    def setup(self, *extra, code=None, host=True):
        words = ["cloud", "setup"] + (["--host", "fly"] if host else []) + ["--token-store", "file", "--store",
                                                                           str(self.store)]
        if code is not False:
            words += ["--code", str(code or ROOT)]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = main(words + list(extra))
        return status, out.getvalue(), err.getvalue()

    def first(self, *extra):
        self.answers += ["y", self.APP, "fra"]              # yes, make a new one; its name; its region
        return self.setup(*extra)

    def token(self):
        return local.read_token(self.store)

    def made(self):
        return local.chosen(self.store).get("fly")


class FirstSetupTests(FlyCase):
    def test_it_makes_the_app_its_volume_and_its_token_deploys_and_connects(self):
        code, out, err = self.first()
        self.assertEqual((code, err), (0, ""), out)
        address = f"https://{self.APP}.fly.dev"
        self.assertEqual(self.fly.ran, [
            ["auth", "whoami"],
            ["apps", "create", self.APP],
            ["volumes", "create", "chronicle_store", "--app", self.APP, "--region", "fra", "--size", "2",
             "--snapshot-retention", "7", "--yes"],
            ["secrets", "import", "--app", self.APP, "--stage"],
            ["deploy", str(ROOT), "--config", str(self.store / "fly.toml"), "--dockerfile", str(ROOT / "Dockerfile"),
             "--app", self.APP, "--ha=false", "--yes"]])
        token = self.token()
        self.assertEqual(self.fly.given[3], f"CHRONICLE_TOKENS={token}\n")                # on its input alone
        self.assertEqual(self.fly.given[:3] + self.fly.given[4:], [None] * 4)
        self.assertFalse(any(token in word for words in self.fly.ran for word in words))  # on no command line
        self.assertGreaterEqual(len(token), 32)
        self.assertNotIn(token, out + err)                                                 # and never shown
        self.assertEqual(local.cloud_address(self.store), address)
        self.assertEqual(self.looked, [(address, token)])
        self.assertIn("This computer is connected to your Chronicle in the cloud.", out)
        self.assertIn("made on this computer, given to Fly.io as the app's secret, and kept in a file only you can "
                      "read", out)
        self.assertIn(f"{address}/mcp", out)
        self.assertIn("\nThe token was made on this computer and is shown nowhere. To paste it, copy it from "
                      f"{self.store / 'local-token'}, a file only you can read, in your own terminal or editor. "
                      "docs/cloud.md, under \"Copying the token\", gives every way to copy it.\n", out)
        self.assertEqual(self.made(), {"app": self.APP, "region": "fra",
                                       "done": ["app", "deployed", "token", "volume"]})

    def test_a_token_kept_in_the_keychain_is_said_to_be_there(self):
        with mock.patch.object(keychain, "BACKEND", MemoryKeychain()):
            code, out, err = self.first("--token-store", "keychain")
            token = self.token()
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("copy it from this computer's keychain, the password saved for parsica-chronicle as "
                      f"{local.token_name(self.store)}, in your own terminal or editor.", out)
        self.assertIsNotNone(token)
        self.assertNotIn(token, out)
        self.assertFalse((self.store / "local-token").exists())

    def test_the_keychain_installs_what_reaches_it_before_anything_is_made(self):
        """--token-store keychain on a Chronicle that lacks the keyring package: it is installed first, the way
        chronicle key installs it, and only then is anything made at Fly.io. Nothing here installs anything."""
        chain, asked, ran_before = MemoryKeychain(), [], []

        def pip(argv, timeout):
            asked.append(argv[argv.index("--no-input") + 1:])
            ran_before.append(list(self.fly.ran))
            sys.modules["keyring"] = chain                      # an install that works leaves a keyring to import
            return 0, "Successfully installed\n"

        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}), \
                mock.patch.object(extras, "PIP", pip), \
                mock.patch.object(extras, "missing", lambda extra: ["keyring>=25,<26"] if extra == "keychain" else []):
            code, out, err = self.first("--token-store", "keychain")
            self.assertEqual((code, err), (0, ""), out)
            self.assertEqual((asked, ran_before), ([["keyring>=25,<26"]], [[]]))       # before fly ran at all
            self.assertIn("Installing what reaches this computer's keychain: keyring>=25,<26", out)
            self.assertEqual(list(chain.saved), [(keychain.SERVICE, local.token_name(self.store))])
        self.assertFalse((self.store / "local-token").exists())

    def test_a_keyring_that_cannot_be_installed_stops_it_before_anything_is_made(self):
        self.answers += ["y", self.APP, "fra"]
        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}), \
                mock.patch.object(extras, "PIP", lambda argv, timeout: (1, "ERROR: no network\n")), \
                mock.patch.object(extras, "missing", lambda extra: ["keyring>=25,<26"] if extra == "keychain" else []):
            code, _out, err = self.setup("--token-store", "keychain")
        self.assertEqual(code, 2)
        self.assertIn("the token was not put in this computer's keychain: the keyring package, which reaches it, "
                      "could not be installed. To keep the token in a file instead, run this again with "
                      "--token-store file", err)
        self.assertEqual(self.fly.ran, [])
        self.assertIsNone(self.made())

    def test_a_keychain_that_cannot_be_used_stops_it_before_anything_is_made(self):
        self.answers += ["y", self.APP, "fra"]
        with mock.patch.object(keychain, "ready", side_effect=keychain.KeychainError(
                "this computer has no keychain the keyring package can reach")):
            code, _out, err = self.setup("--token-store", "keychain")
        self.assertEqual(code, 2)
        self.assertIn("this computer has no keychain the keyring package can reach", err)
        self.assertEqual(self.fly.ran, [])                     # Fly.io was given nothing, least of all a token
        self.assertIsNone(self.made())

    def test_the_apps_own_fly_toml_is_the_repositorys_with_its_name_and_region(self):
        self.first()
        mine = self.store / "fly.toml"
        text = mine.read_text(encoding="utf-8")
        written = tomllib.loads(text)
        self.assertEqual((written.pop("app"), written.pop("primary_region")), (self.APP, "fra"))
        self.assertEqual(written["build"], {})                 # no Dockerfile named: the deploy names it
        self.assertNotIn(str(ROOT), "".join(line for line in text.splitlines() if not line.startswith("#")))
        expected = tomllib.loads((ROOT / "fly.toml").read_text(encoding="utf-8"))
        expected["build"].pop("dockerfile")
        self.assertEqual(written, expected)                    # everything else as the repository has it
        self.assertTrue(owner_only(mine))

    def test_the_apps_own_fly_toml_keeps_every_other_line_blank_ones_too(self):
        """Line for line the repository's, but the Dockerfile's, which becomes a comment: the blank line after it stays
        (a real run found it gone)."""
        self.first()
        lines = (ROOT / "fly.toml").read_text(encoding="utf-8").splitlines()
        [at] = [n for n, line in enumerate(lines) if line.strip() == 'dockerfile = "Dockerfile"']
        self.assertEqual(lines[at + 1], "")                    # the repository's has a blank line after it
        lines[at] = lines[at][:len(lines[at]) - len(lines[at].lstrip())] + \
            "# the Dockerfile: named to fly deploy with --dockerfile"
        mine = (self.store / "fly.toml").read_text(encoding="utf-8").splitlines()
        self.assertEqual(mine[-len(lines):], lines)

    WHOAMI = "Checking which Fly.io account this computer is signed in to:"

    def test_the_email_fly_auth_whoami_prints_comes_after_a_line_saying_what_it_is(self):
        """fly auth whoami prints the account's email alone, so a line before it says what it is."""
        code, out, _err = self.first()
        self.assertEqual(code, 0, out)
        self.assertIn(f"\n{self.WHOAMI}\n{self.fly.account}\n", "\n" + out)

    def test_each_time_fly_is_asked_for_the_account_the_line_comes_first(self):
        self.fly.signed_in = False
        code, out, _err = self.first()
        self.assertEqual(code, 0, out)
        lines = out.splitlines()
        self.assertEqual(lines[lines.index(self.fly.account) - 1], self.WHOAMI)
        self.assertEqual(lines.count(self.WHOAMI), self.fly.steps().count("auth whoami"))   # before and after sign-in
        self.assertEqual(lines.count(self.WHOAMI), 2)

    def test_before_it_makes_anything_it_says_the_account_needs_a_card(self):
        """fly cannot tell whether an account has a card on it, and without one Fly.io's trial stops every machine 5
        minutes after it starts (as a real run showed): setup says so once, after the account it is about and before the
        first thing it makes."""
        code, out, _err = self.first()
        self.assertEqual(code, 0, out)
        [at] = [n for n, words in enumerate(self.fly.ran) if words[:2] == ["apps", "create"]]
        before = self.fly.printed[at]
        self.assertEqual(before.count(TRIAL), 1)
        self.assertLess(before.index(self.WHOAMI), before.index(TRIAL))
        for said in ("every machine is stopped 5 minutes after it starts, and the trial ends after 7 days at most",
                     "Chronicle's machine is meant to be always on, so it needs a card there",
                     "with one, Fly.io's Free plan gives $5 of use a month",
                     "fly cannot tell whether this account has a card: Billing, in Fly.io's dashboard, shows it."):
            with self.subTest(said=said):
                self.assertIn(said, before)
        self.assertEqual(out.count(TRIAL), 1)

    def test_sign_in_is_asked_for_when_this_computer_is_not_signed_in(self):
        self.fly.signed_in = False
        self.assertEqual(self.first()[0], 0)
        self.assertEqual(self.fly.steps()[:4], ["auth whoami", "auth login", "auth whoami", "apps create"])

    def test_a_sign_in_that_fails_makes_nothing(self):
        self.fly.signed_in, self.fly.failing = False, {"login"}
        self.answers += ["y"]
        code, _out, err = self.setup()
        self.assertEqual(code, 2)
        self.assertIn("not signed in to Fly.io, so nothing was made", err)
        self.assertEqual(self.fly.steps(), ["auth whoami", "auth login"])
        self.assertIsNone(self.made())

    def test_without_fly_it_says_how_to_install_it_and_runs_nothing(self):
        self.found = None
        self.answers += ["y", "y"]                              # a new one, said on each of the two runs below
        code, _out, err = self.setup()
        self.assertEqual(code, 2)
        self.assertIn("Fly.io's own tool, fly, is not on this computer: not on the PATH, nor in %s, where Fly.io's "
                      "installer puts it. Install it with:\n  %s\nthen run this again: " % (self.home / ".fly" / "bin",
                                                                                         fly.install_line()), err)
        os.environ["FLYCTL_INSTALL"] = str(self.home / "flyio")
        both = (self.home / "flyio" / "bin", self.home / ".fly" / "bin")
        self.assertIn("not on the PATH, nor in %s or %s, where" % both, self.setup()[2])
        self.assertNotIn("new terminal", err)                   # setup finds it there in the same window (FindTests)
        self.assertEqual(self.fly.ran, [])

    def test_without_a_terminal_it_says_where_to_run_it(self):
        self.terminal = False
        code, _out, err = self.setup()
        self.assertEqual(code, 2)
        self.assertIn("Run this in your own terminal, not in a Claude Code session", err)
        self.assertIn("cloud setup --host fly --code", err)
        self.assertEqual(self.fly.ran, [])

    def test_the_code_folder_has_to_be_a_copy_of_chronicles_code(self):
        empty = Path(tempfile.mkdtemp(prefix="chronicle-not-code-"))
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        self.answers += ["y"]
        status, _out, err = self.setup(code=empty)
        self.assertEqual(status, 2)
        self.assertIn("is not a copy of Chronicle's code: it has no Dockerfile and no fly.toml", err)
        self.assertEqual(self.fly.ran, [])

    def test_with_no_code_named_it_builds_from_the_copy_chronicle_was_installed_from_and_says_which(self):
        """A run by hand with no --code stopped and asked for one, though pip had recorded the copy this Chronicle
        was installed from. Now that copy is used, and the folder is said, since it is what goes to Fly.io."""
        self.answers += ["y", self.APP, "fra"]              # yes, make a new one; its name; its region
        with mock.patch.object(extras, "code_folder", return_value=(ROOT, False)):
            code, out, err = self.setup(code=False)
        self.assertEqual((code, err), (0, ""))
        self.assertIn(f"No --code was given, so Fly.io builds from the copy this Chronicle was installed from: {ROOT}. "
                      "To build from another copy, name its folder with --code.\n", out)
        [deploy] = [words for words in self.fly.ran if words[0] == "deploy"]
        self.assertEqual((deploy[1], deploy[deploy.index("--dockerfile") + 1]),     # built from that folder
                         (str(ROOT), str(ROOT / "Dockerfile")))

    def test_with_no_code_named_and_no_copy_recorded_it_asks_for_one(self):
        empty = Path(tempfile.mkdtemp(prefix="chronicle-not-code-"))
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        for recorded, said in (((None, False), "and none is recorded for it, or the copy has gone. Name a copy's "
                                               "folder with --code."),
                               ((empty, False), "is not a copy of Chronicle's code: it has no Dockerfile and no "
                                                "fly.toml")):
            with self.subTest(recorded=recorded), mock.patch.object(extras, "code_folder", return_value=recorded):
                self.answers += ["y"]
                status, _out, err = self.setup(code=False)
                self.assertEqual(status, 2)
                self.assertIn(said, err)
        self.assertEqual(self.fly.ran, [])

    def test_the_line_to_run_again_names_the_copy_that_was_used(self):
        self.terminal = False
        with mock.patch.object(extras, "code_folder", return_value=(ROOT, False)):
            code, _out, err = self.setup(code=False)
        self.assertEqual(code, 2)
        self.assertIn(local.command_line(self.store, "cloud", "setup", "--host", "fly", "--code", str(ROOT)), err)

    def test_a_name_and_a_region_are_asked_again_until_they_read_right(self):
        self.answers += ["y", "Not_A_Name", "", "", "europe", "fra"]     # the region has no default: asked again
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["cloud", "setup", "--host", "fly", "--code", str(ROOT), "--token-store", "file",
                                   "--store", str(self.store)]), 0)
        [create] = [words for words in self.fly.ran if words[:2] == ["apps", "create"]]
        self.assertRegex(create[2], r"^chronicle-[0-9a-f]{6}$")              # Enter took the name offered
        self.assertIn("A name is 3 to 63 lowercase letters", out.getvalue())
        self.assertIn("A region is three letters, such as iad or fra.", out.getvalue())
        self.assertEqual(self.made()["region"], "fra")

    def test_the_host_is_asked_when_nothing_runs_yet(self):
        self.answers += ["n", "", "y", self.APP, "fra"]         # Enter at the menu takes its first choice, Fly.io
        code, out, _err = self.setup(host=False)
        self.assertEqual(code, 0, out)
        self.assertIn("Where should it run?", out)
        self.assertEqual(self.fly.steps()[1], "apps create")

    def test_the_line_for_fly_asks_neither_whether_it_runs_nor_where(self):
        """The line the setup tool hands over when the person named Fly.io carries --host fly. The two questions the
        bare line opens with are never asked then: only Fly.io's own, whether to make a new one, then the name and
        the region."""
        asked, answers = [], ["y", self.APP, "fra"]

        def typed(prompt):
            asked.append(prompt)
            return answers.pop(0)

        with mock.patch.object(local, "_answer", typed):
            code, out, err = self.setup()
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual([prompt.split(",")[0].split(":")[0] for prompt in asked],
                         ["Make a new one? [y/N]", "A name for it", "Its region"])
        for question in ("Is your Chronicle already running?", "Where should it run?"):
            with self.subTest(question=question):
                self.assertNotIn(question, out + "".join(asked))

    def test_the_bare_line_asks_both_before_fly_ios_own(self):
        """With no --host, as a person runs it by hand: whether it runs already, then where it should run, and then,
        for Fly.io, whether to make a new one."""
        asked, answers = [], ["n", "1", "y", self.APP, "fra"]

        def typed(prompt):
            asked.append(prompt)
            return answers.pop(0)

        with mock.patch.object(local, "_answer", typed):
            code, out, _err = self.setup(host=False)
        self.assertEqual(code, 0, out)
        self.assertEqual(asked[:3], ["Is your Chronicle already running? [y/N]: ", "Your choice [1]: ",
                                     "Make a new one? [y/N]: "])
        self.assertEqual(len(asked), 5)

    def test_a_new_chronicle_is_asked_for_before_anything_else(self):
        """The line for Fly.io never asks whether a Chronicle already runs, and a second one is the person's money.
        So its first question of all says what is about to be made and how to connect to one that already runs
        instead. Enter is no, and so is an input that ends: nothing is made, run, or kept."""
        instead = local.command_line(self.store, "cloud", "setup", "--address", "https://NAME.fly.dev",
                                     "--token-store", "file")
        for answer in ("", "n", "no", None):
            with self.subTest(answer=answer):
                self.answers += [answer]
                code, out, err = self.setup()
                self.assertEqual(code, 2, out)
                self.assertIn("This is about to make a new Chronicle at Fly.io: a paid machine, with a volume for its "
                              "store, on your Fly.io account.\n", out)
                self.assertIn("If your Chronicle already runs at Fly.io, made from another computer, do not make "
                              "another. Connect this computer to it instead, with its own name in place of NAME:\n"
                              f"  {instead}\n", out)
                self.assertIn(f"no new Chronicle was made. To connect this computer to one that already runs: {instead}",
                              err)
                self.assertEqual((self.fly.ran, self.answers), ([], []))
                self.assertEqual((self.made(), local.chosen(self.store).get("token")), (None, None))
        self.assertNotIn("--host", instead)                     # the line for one that runs is not Fly.io's road

    def test_the_line_for_one_that_runs_keeps_the_place_for_the_token(self):
        self.answers += [""]
        code, _out, err = self.setup("--token-store", "keychain")
        instead = local.command_line(self.store, "cloud", "setup", "--address", "https://NAME.fly.dev",
                                     "--token-store", "keychain")
        self.assertEqual(code, 2)
        self.assertIn(f"To connect this computer to one that already runs: {instead}", err)

    def test_a_run_taken_up_again_is_not_asked_whether_to_make_a_new_one(self):
        """This folder's app is made: the run carries on with it, and makes no other."""
        self.fly.failing = {"volumes"}
        self.assertEqual(self.first()[0], 2)
        self.fly.failing = set()
        self.answers += ["fra"]                                 # the region alone
        code, out, err = self.setup()
        self.assertEqual((code, err, self.answers), (0, "", []), out)
        self.assertNotIn("Make a new one?", out)
        self.assertNotIn(fly.NEW_ONE, out)

    def test_enter_at_every_question_makes_nothing(self):
        """Fly.io's road is the one that makes something in a paid account, and Enter at the menu now leads to it.
        Enter at the next question, whether to make a new one, is no: nothing is made, asked for or signed in to."""
        self.answers += ["", "", ""]                            # not running; Fly.io; a new one? no
        code, out, err = self.setup(host=False)
        self.assertEqual(code, 2, out)
        self.assertIn("no new Chronicle was made", err)
        self.assertEqual(self.fly.ran, [])
        self.assertIsNone(self.made())

    def test_after_a_yes_enter_at_every_question_still_makes_nothing(self):
        """A name is offered, and a region never is: it has to be typed."""
        self.answers += ["y", "", "", "", None]                 # a new one; the name offered; no region
        code, out, err = self.setup()
        self.assertEqual(code, 2, out)
        self.assertIn("A region is three letters, such as iad or fra.", out)
        self.assertIn("no region was given, so nothing was made", err)
        self.assertEqual(self.fly.steps(), ["auth whoami"])
        self.assertIsNone(self.made())

    def test_an_input_that_ends_at_the_menu_never_reaches_fly(self):
        self.answers += ["", None]                              # not running; then the input ends at the menu
        code, out, err = self.setup(host=False)
        self.assertEqual(code, 2, out)
        self.assertIn("no choice was made, so nothing was made", err)
        self.assertEqual(self.fly.ran, [])                      # not even asked whether it is signed in
        self.assertIsNone(self.made())

    def render(self, *answers):
        """The line for Render, typed at with *answers*; nothing answers at the address it is given."""
        asked = []

        def typed(prompt):
            asked.append(prompt)
            return self.type(prompt)

        self.answers += answers
        with mock.patch.object(remote, "release_repository", lambda: None), \
                mock.patch.object(local, "_answer", typed), \
                mock.patch.object(remote, "request", side_effect=remote.Unreachable("no answer")):
            code, out, err = self.setup("--host", "render", host=False, code=False)
        self.assertEqual((self.fly.ran, self.answers), ([], []))
        return code, out, err, asked

    def test_the_line_for_render_asks_for_the_address_at_once(self):
        """--host render: the person said where it runs, so neither whether it runs already nor where is asked. The
        address is, at once, and one typed there is taken with Render's steps never shown."""
        code, out, err, asked = self.render("https://chronicle-abcd.onrender.com")
        self.assertEqual(code, 2, out)
        self.assertEqual(asked, ["The service's web address (press Enter if it is not made yet): "])
        for never in ("Is your Chronicle already running?", "Where should it run?", "To make one at Render"):
            with self.subTest(never=never):
                self.assertNotIn(never, out)
        self.assertIn("nothing answers at https://chronicle-abcd.onrender.com", err)

    def test_enter_at_renders_address_says_it_is_not_made_yet(self):
        """Enter alone gives Render's steps, once, and the address is asked for again; Enter after that is no
        address, and it is asked for until one is typed."""
        code, out, err, asked = self.render("", "", "https://chronicle-abcd.onrender.com")
        self.assertEqual(code, 2, out)
        self.assertEqual(out.count("To make one at Render"), 1)
        self.assertIn("Come back here when the service's page says Live.", out)
        self.assertEqual(asked, ["The service's web address (press Enter if it is not made yet): ",
                                 "The service's web address: ", "The service's web address: "])
        self.assertIn("Give its address, such as https://chronicle-abcd.onrender.com", out)
        self.assertIn("nothing answers at https://chronicle-abcd.onrender.com", err)

    def test_an_input_that_ends_at_renders_address_changes_nothing(self):
        code, _out, err, _asked = self.render(None)
        self.assertEqual(code, 2)
        self.assertIn("no address was given, so nothing was changed", err)

    def test_an_address_that_does_not_answer_is_said_with_where_to_look(self):
        self.health = (503, {})
        code, _out, err = self.first()
        self.assertEqual(code, 2)
        self.assertIn(f"https://{self.APP}.fly.dev is not answering as Chronicle yet: it answered with status 503", err)
        self.assertIn(f"fly status --app {self.APP} and fly logs --app {self.APP} say why", err)
        self.assertEqual(self.waits, [2, 4, 8, 15, 30])       # about a minute in all, then it says so
        self.assertEqual(len(self.looked), 6)
        self.assertIsNotNone(self.token())                    # kept: the next run goes on without a new one

    def test_an_address_that_refuses_the_token_ends_the_looking_at_once(self):
        self.health = (401, {})
        code, _out, err = self.first()
        self.assertEqual(code, 2)
        self.assertIn(f"https://{self.APP}.fly.dev is not answering as Chronicle yet: it answered with status 401",
                      err)
        self.assertEqual((len(self.looked), self.waits), (1, []))   # waiting would not help

    def test_something_else_that_answers_is_not_taken_for_chronicle(self):
        self.health = (200, {"service": "something-else", "version": "1.0.0"})
        code, out, err = self.first()
        self.assertEqual(code, 2)
        self.assertIn("is not answering as Chronicle yet: it answered with status 200", err)
        self.assertEqual(self.waits, [2, 4, 8, 15, 30])
        self.assertNotIn("This computer is connected", out)


class AgainTests(FlyCase):
    def test_a_region_fly_refuses_is_not_kept_and_the_next_run_asks_for_one_again(self):
        self.answers += ["y", self.APP, "fre"]                 # a slip for fra: Fly.io has no fre
        code, _out, err = self.setup()
        self.assertEqual(code, 2)
        self.assertIn(f"Fly.io did not make the volume in fre: what fly said is above. The app {self.APP} is made, "
                      "and the region is not kept, so the next run asks for one again (fly platform regions lists "
                      "every one). Run this again: ", err)
        self.assertEqual(self.made(), {"app": self.APP, "done": ["app"]})
        self.fly.forget()
        self.answers += ["fra"]                                # the region alone is asked again, not the name
        code, out, err = self.setup()
        self.assertEqual((code, err, self.answers), (0, "", []), out)
        self.assertIn(f"The app {self.APP} is made, and its volume is not yet, so its region is asked for again.",
                      out)
        self.assertEqual(self.fly.steps(), ["auth whoami", "volumes create", "secrets import", "deploy " + str(ROOT)])
        self.assertEqual(self.fly.printed[1].count(TRIAL), 1)   # a run taken up again says it before the volume
        volume = self.fly.ran[1]
        self.assertEqual(volume[volume.index("--region") + 1], "fra")
        self.assertEqual(self.made(), {"app": self.APP, "region": "fra",
                                       "done": ["app", "deployed", "token", "volume"]})
        mine = tomllib.loads((self.store / "fly.toml").read_text(encoding="utf-8"))
        self.assertEqual(mine["primary_region"], "fra")

    def test_a_volume_that_is_not_made_is_taken_up_again_and_the_app_is_not_made_twice(self):
        self.fly.failing = {"volumes"}
        self.assertEqual(self.first()[0], 2)
        self.fly.failing = set()
        self.fly.forget()
        self.answers += ["fra"]
        self.assertEqual(self.setup()[0], 0)
        self.assertEqual(self.answers, [])
        self.assertEqual(self.fly.steps(), ["auth whoami", "volumes create", "secrets import", "deploy " + str(ROOT)])

    def test_a_run_stopped_before_its_volume_is_made_keeps_no_region(self):
        def stopped(argv, given=None):
            if list(argv[1:3]) == ["volumes", "create"]:
                raise KeyboardInterrupt                        # Ctrl-C while fly makes the volume
            return FakeFly.__call__(self.fly, argv, given)

        self.answers += ["y", self.APP, "fra"]
        with mock.patch.object(fly, "RUN", stopped), self.assertRaises(KeyboardInterrupt):
            self.setup()
        self.assertEqual(self.made(), {"app": self.APP, "done": ["app"]})
        self.answers += ["ams"]                                # asked again: another may be chosen
        self.assertEqual(self.setup()[0], 0)
        self.assertEqual(self.made()["region"], "ams")

    def test_a_region_kept_before_its_volume_was_made_is_tried_then_let_go(self):
        self.store.mkdir()
        local.save_choices(self.store, fly={"app": self.APP, "region": "fre", "done": ["app"]})
        code, _out, err = self.setup()
        self.assertEqual(code, 2)
        self.assertIn("Fly.io did not make the volume in fre", err)
        self.assertEqual(self.made(), {"app": self.APP, "done": ["app"]})

    def test_a_token_fly_does_not_take_is_not_kept_here(self):
        self.fly.failing = {"secrets"}
        code, _out, err = self.first()
        self.assertEqual(code, 2)
        self.assertIn("Fly.io did not take the token: what fly said is above. Nothing was kept here.", err)
        self.assertIsNone(self.token())
        self.assertIsNone(local.cloud_address(self.store))
        self.assertEqual(self.made()["done"], ["app", "volume"])
        self.fly.failing = set()
        self.fly.forget()
        self.assertEqual(self.setup()[0], 0)
        self.assertEqual(self.fly.steps(), ["auth whoami", "secrets import", "deploy " + str(ROOT)])
        self.assertEqual(self.fly.given[1], f"CHRONICLE_TOKENS={self.token()}\n")

    def test_a_deploy_that_stops_keeps_the_token_and_the_next_run_goes_on(self):
        self.fly.failing = {"deploy"}
        code, _out, err = self.first()
        self.assertEqual(code, 2)
        self.assertIn("Fly.io did not deploy it", err)
        token = self.token()
        self.assertIsNotNone(token)
        self.fly.failing = set()
        self.fly.forget()
        self.assertEqual(self.setup()[0], 0)
        self.assertEqual(self.fly.steps(), ["auth whoami", "deploy " + str(ROOT)])
        self.assertEqual(self.token(), token)

    def test_once_deployed_it_connects_again_and_deploys_only_when_asked(self):
        self.first()
        token = self.token()
        self.fly.forget()
        self.answers += ["n"]                                  # deploy this copy now? no
        self.assertEqual(self.setup()[0], 0)
        self.assertEqual(self.fly.ran, [])                     # fly not even run
        self.answers += [""]                                   # Enter: no, so nothing changes there unasked
        self.assertEqual(self.setup()[0], 0)
        self.assertEqual(self.fly.ran, [])
        self.assertEqual(self.setup(code=False)[0], 0)        # no copy named, as the setup tool reconnects: no ask
        self.assertEqual(self.fly.ran, [])
        self.answers += ["y"]
        code, out, _err = self.setup()
        self.assertEqual(code, 0)
        self.assertEqual(self.fly.steps(), ["auth whoami", "deploy " + str(ROOT)])
        self.assertEqual(self.token(), token)
        self.assertIn("kept as it was, in a file only you can read", out)

    def test_a_new_token_whose_deploy_stops_is_deployed_by_the_next_run_unasked(self):
        self.first()
        before = self.token()
        self.fly.failing = {"deploy"}
        self.fly.forget()
        code, _out, err = self.setup("--new-token")
        self.assertEqual(code, 2)
        self.assertIn("Fly.io did not deploy it", err)
        new = self.token()
        self.assertNotEqual(new, before)                       # kept here, and only staged at Fly.io
        self.assertEqual(self.made()["done"], ["app", "token", "volume"])
        self.fly.failing = set()
        self.fly.forget()
        self.looked.clear()
        code, out, err = self.setup()                          # no question: a deploy is what puts it in use
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(self.fly.steps(), ["auth whoami", "deploy " + str(ROOT)])
        self.assertEqual(self.looked, [(f"https://{self.APP}.fly.dev", new)])
        self.assertIn("deployed", self.made()["done"])

    def test_once_deployed_a_run_looks_once_more_and_says_so(self):
        self.first()
        self.fly.forget()
        self.looked.clear()
        self.health = (503, {})
        self.answers += ["n"]
        code, _out, err = self.setup()
        self.assertEqual(code, 2)
        self.assertIn("is not answering as Chronicle yet: it answered with status 503", err)
        self.assertEqual((len(self.looked), self.waits, self.fly.ran), (2, [2], []))

    def test_a_token_kept_for_another_address_is_never_sent_to_the_app(self):
        self.first()
        other = "https://chronicle-abcd.onrender.com"
        local.forget_token(self.store)
        local.save_choices(self.store, cloud=other)
        local.keep_token(self.store, "file", given="another-" + "chronicles-" * 4)
        self.fly.forget()
        self.looked.clear()
        code, _out, err = self.setup()
        self.assertEqual(code, 2)
        self.assertIn("no longer has the token it gave Fly.io", err)
        self.assertEqual((self.looked, self.fly.steps()), ([], ["auth whoami"]))
        self.assertEqual(local.cloud_address(self.store), other)

    def test_a_new_token_is_made_and_given_when_asked_for(self):
        self.first()
        token = self.token()
        self.fly.forget()
        self.assertEqual(self.setup("--new-token")[0], 0)
        self.assertEqual(self.fly.steps(), ["auth whoami", "secrets import", "deploy " + str(ROOT)])
        self.assertNotEqual(self.token(), token)
        self.assertEqual(self.fly.given[1], f"CHRONICLE_TOKENS={self.token()}\n")

    def test_a_new_token_says_first_that_every_connectors_key_ends_with_the_old_one(self):
        code, out, _err = self.first()
        self.assertEqual(code, 0)
        self.assertNotIn(fly.NEW_TOKEN_ENDS_KEYS, out)              # a first token ends nothing
        self.fly.forget()
        code, out, _err = self.setup("--new-token")
        self.assertEqual(code, 0)
        self.assertEqual(fly.NEW_TOKEN_ENDS_KEYS,
                         "This changes the token. Every key that ChatGPT or Claude holds ends when the service takes "
                         "it, and each asks to connect again, with the new token.")
        self.assertEqual(out.count(fly.NEW_TOKEN_ENDS_KEYS), 1)
        handed = self.fly.steps().index("secrets import")
        self.assertIn(fly.NEW_TOKEN_ENDS_KEYS, self.fly.printed[handed])            # before fly is given the new one

    def test_a_chronicle_that_is_deployed_is_never_given_a_copy_nobody_named(self):
        """With no --code, a new Chronicle is built from the copy this one was installed from. One that is deployed
        already is not: a deploy there replaces the code that runs, so --new-token still needs the copy named, and
        says so before a token is made or anything is changed at Fly.io."""
        self.first()
        token = self.token()
        self.fly.forget()
        with mock.patch.object(extras, "code_folder", return_value=(ROOT, False)) as recorded:
            code, out, err = self.setup("--new-token", code=False)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("This Chronicle is already deployed, and a deploy puts the copy it is given in the place of the "
                      "code that runs there, so the copy is not chosen for you: name its folder with --code", err)
        self.assertEqual((self.fly.ran, self.token(), recorded.call_count), ([], token, 0))
        self.assertIn("deployed", self.made()["done"])

    def test_a_first_setup_that_stopped_is_taken_up_again_with_no_code_named(self):
        self.fly.failing = {"deploy"}
        with mock.patch.object(extras, "code_folder", return_value=(ROOT, False)):
            self.answers += ["y", self.APP, "fra"]
            code, _out, err = self.setup(code=False)
            self.assertEqual(code, 2)
            self.assertIn(f"run this again to try once more: "
                          f"{local.command_line(self.store, 'cloud', 'setup', '--host', 'fly', '--code', str(ROOT))}", err)
            self.fly.failing = set()
            self.fly.forget()
            code, out, err = self.setup(code=False)             # typed again as it was, with no --code
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn(f"Fly.io builds from the copy this Chronicle was installed from: {ROOT}.", out)
        self.assertEqual(self.fly.steps(), ["auth whoami", "deploy " + str(ROOT)])

    def test_a_token_this_computer_lost_is_said_with_the_way_to_a_new_one(self):
        self.first()
        local.forget_token(self.store)
        code, _out, err = self.setup()
        self.assertEqual(code, 2)
        self.assertIn("no longer has the token it gave Fly.io, and Fly.io never shows one again", err)
        self.assertIn("--new-token", err)


class TokenPlaceTests(FlyCase):
    """Where the token is kept is asked once: the answer is kept as soon as it is given and the keychain, when chosen,
    is known to work, before anything is made at Fly.io. A run that stops before the token is made used to forget it, so
    the next run asked again, and a person who had chosen the keychain and pressed Enter got the file."""

    ASKED = "Where should Chronicle keep its token on this computer?"

    def asked(self, *extra):
        """A run with no --token-store on its line, so the place is asked when none is kept."""
        words = ["cloud", "setup", "--host", "fly", "--store", str(self.store), "--code", str(ROOT)]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = main(words + list(extra))
        return status, out.getvalue(), err.getvalue()

    def place(self):
        return local.chosen(self.store).get("token") if self.store.is_dir() else None

    def test_a_run_that_stops_before_the_token_is_made_asks_where_to_keep_it_once(self):
        def no_fly():
            self.found = None

        def no_sign_in():
            self.fly.signed_in, self.fly.failing = False, {"login"}

        def no_app():
            self.fly.failing = {"apps"}

        def no_volume():
            self.fly.failing = {"volumes"}

        def no_region():
            self.fly.regions = set()                           # Fly.io refuses the region typed

        new = ["y", self.APP, "fra"]                           # no app made yet: a new one is asked for again
        for stop, first, second in ((no_fly, ["y", "2"], new), (no_sign_in, ["y", "2"], new),
                                    (no_app, ["y", "2", self.APP, "fra"], new),
                                    (no_volume, ["y", "2", self.APP, "fra"], ["fra"]),
                                    (no_region, ["y", "2", self.APP, "fre"], ["fra"])):
            with self.subTest(stop=stop.__name__), mock.patch.object(keychain, "BACKEND", MemoryKeychain()) as kept:
                shutil.rmtree(self.store, ignore_errors=True)
                self.fly, self.found = FakeFly(), "/usr/local/bin/fly"
                with mock.patch.object(fly, "RUN", self.fly):
                    stop()
                    self.answers += first                      # 2 is the keychain
                    code, out, _err = self.asked()
                    self.assertEqual((code, self.answers, out.count(self.ASKED)), (2, [], 1))
                    self.assertEqual(self.place(), "keychain")                 # kept, though no token is made yet
                    self.assertEqual((kept.saved, self.token()), ({}, None))
                    self.assertFalse((self.store / "local-token").exists())
                    self.fly = FakeFly()
                with mock.patch.object(fly, "RUN", self.fly):
                    self.found = "/usr/local/bin/fly"
                    self.answers += second                     # the place is not asked again: Enter would be the file
                    code, out, err = self.asked()
                    self.assertEqual((code, err, self.answers, out.count(self.ASKED)), (0, "", [], 0), out)
                    self.assertEqual(self.place(), "keychain")
                    self.assertEqual(list(kept.saved.values()), [self.token()])
                    self.assertIn("kept in this computer's keychain", out)
                    self.assertFalse((self.store / "local-token").exists())

    def test_the_file_chosen_by_enter_is_kept_as_soon_too(self):
        self.fly.failing = {"volumes"}
        self.answers += ["y", "", self.APP, "fra"]
        code, out, _err = self.asked()
        self.assertEqual((code, out.count(self.ASKED), self.place()), (2, 1, "file"))
        self.assertFalse((self.store / "local-token").exists())                # the place, and no token yet
        self.assertTrue(owner_only(self.store / "settings.json"))
        self.fly.failing = set()
        self.answers += ["fra"]
        code, out, err = self.asked()
        self.assertEqual((code, err, self.answers, out.count(self.ASKED)), (0, "", [], 0), out)
        self.assertEqual((self.store / "local-token").read_text(encoding="utf-8").strip(), self.token())

    def test_a_place_named_on_the_command_line_is_kept_for_a_run_again_without_it(self):
        """Each "Run this again" line names no --token-store, so the place named on the first line is kept for it."""
        self.fly.failing = {"volumes"}
        self.answers += ["y", self.APP, "fra"]
        with mock.patch.object(keychain, "BACKEND", MemoryKeychain()) as kept:
            code, out, err = self.asked("--token-store", "keychain")
            self.assertEqual((code, out.count(self.ASKED), self.place()), (2, 0, "keychain"))
            self.assertNotIn("--token-store", err)
            self.fly.failing = set()
            self.answers += ["fra"]
            code, out, err = self.asked()
            self.assertEqual((code, err, self.answers, out.count(self.ASKED)), (0, "", [], 0), out)
            self.assertEqual(list(kept.saved.values()), [self.token()])

    def test_a_new_one_is_asked_for_before_the_place_for_the_token(self):
        self.answers += [""]                                    # Enter: no new one
        code, out, err = self.asked()
        self.assertEqual((code, out.count(self.ASKED), self.place()), (2, 0, None))
        self.assertIn("no new Chronicle was made", err)

    def test_a_keychain_that_cannot_be_used_is_not_kept_as_the_place(self):
        self.answers += ["y", "2"]
        with mock.patch.object(keychain, "ready", side_effect=keychain.KeychainError(
                "this computer has no keychain the keyring package can reach")):
            code, out, err = self.asked()
        self.assertEqual((code, out.count(self.ASKED), self.place()), (2, 1, None))
        self.assertIn("this computer has no keychain the keyring package can reach", err)
        self.answers += ["y", "1", self.APP, "fra"]            # asked again, so the file can be chosen
        code, out, err = self.asked()
        self.assertEqual((code, err, self.answers, out.count(self.ASKED), self.place()), (0, "", [], 1, "file"), out)

    def test_where_no_one_can_be_asked_no_place_is_kept(self):
        self.terminal = False
        code, out, _err = self.asked()
        self.assertEqual((code, out.count(self.ASKED), self.place()), (2, 0, None))
        self.terminal = True
        self.answers += ["y", "2", self.APP, "fra"]            # so a person at a terminal is asked
        with mock.patch.object(keychain, "BACKEND", MemoryKeychain()):
            code, out, err = self.asked()
            self.assertEqual((code, err, out.count(self.ASKED), self.place()), (0, "", 1, "keychain"), out)

    def test_a_place_kept_with_its_token_is_not_changed_before_the_new_token_is_kept(self):
        """A folder that keeps a token already, in the keychain, set up again with the file named: until the new
        token is made the settings name the keychain, where the token still is, and once it is made the old one is
        gone from the keychain. Had the new place been written down early, the old token would stay in the keychain
        with nothing naming it."""
        self.store.mkdir()
        with mock.patch.object(keychain, "BACKEND", MemoryKeychain()) as kept:
            local.keep_token(self.store, "keychain")
            before = self.token()
            self.fly.failing = {"volumes"}
            self.assertEqual(self.first()[0], 2)               # FlyCase's line names --token-store file
            self.assertEqual((self.place(), self.token(), list(kept.saved.values())), ("keychain", before, [before]))
            self.fly.failing = set()
            self.answers += ["fra"]
            self.assertEqual(self.setup()[0], 0)
            self.assertEqual((self.place(), kept.saved), ("file", {}))
            self.assertNotEqual(self.token(), before)
            self.assertEqual((self.store / "local-token").read_text(encoding="utf-8").strip(), self.token())


class SettingsTests(unittest.TestCase):
    """What the guided command writes down of the Fly.io app in the store folder's settings (place.local_problem):
    its name, its region and the steps done, each in a shape a token cannot take, and nothing else."""

    def test_the_record_of_the_app_is_held_to_its_shape(self):
        from parsica_chronicle.place import local_problem

        good = {"app": "chronicle-test1", "region": "fra", "done": ["app", "volume"]}
        self.assertIsNone(local_problem({"cloud": "https://chronicle-test1.fly.dev", "fly": good}))
        self.assertIsNone(local_problem({"fly": {"app": "chronicle-test1", "region": "fra"}}))
        self.assertIsNone(local_problem({"fly": {"app": "chronicle-test1", "done": ["app"]}}))   # no volume: asked
        for bad in ({**good, "token": "x" * 48}, {**good, "app": "Has_Capitals"}, {**good, "app": "-dash-first"},
                    {**good, "region": "frankfurt"}, {**good, "done": ["app", "anything"]}, {**good, "done": "app"},
                    {"region": "fra"}, "chronicle-test1", ["chronicle-test1"],
                    {"app": "chronicle-test1", "done": ["app", "volume"]},           # a volume has its region
                    {**good, "region": None}, {**good, "region": 3}, {**good, "done": [["app"]]},
                    {"app": "chronicle-test1", "region": "fr", "done": ["app"]},     # kept, it has its shape
                    {**good, "done": [{"app": 1}]}, {**good, "done": [None]}):
            with self.subTest(bad=bad):
                self.assertIn("fly must be the app made at Fly.io", local_problem({"fly": bad}))
        self.assertEqual(local_problem({"fly": {"app": "chronicle-test1", "done": ["volume"]}}),
                         "local fly must be the app made at Fly.io: its name, its region by its three letters once "
                         "its volume is made, and the steps done, of app, volume, token, deployed")


class RunTests(unittest.TestCase):
    """How fly itself is run (fly._run): what it prints shows in the terminal, and a secret goes on its input alone."""

    def test_a_secret_goes_to_fly_on_its_input_and_nowhere_else(self):
        given = "CHRONICLE_TOKENS=" + "made-" * 8 + "\n"
        ran = []

        def recorder(argv, **kwargs):
            ran.append((argv, kwargs))
            return mock.Mock(returncode=0)

        with mock.patch.object(fly.subprocess, "run", recorder):
            self.assertEqual(fly._run(["fly", "secrets", "import", "--app", "chronicle-test1", "--stage"], given), 0)
            self.assertEqual(fly._run(["fly", "auth", "whoami"]), 0)
        [(argv, kwargs), (argv_after, kwargs_after)] = ran
        self.assertEqual(argv, ["fly", "secrets", "import", "--app", "chronicle-test1", "--stage"])
        self.assertEqual(kwargs, {"input": given.encode("utf-8"), "check": False})
        self.assertEqual((argv_after, kwargs_after), (["fly", "auth", "whoami"], {"input": None, "check": False}))
        self.assertNotIn("capture_output", kwargs)            # what fly prints is shown, as it prints it

    def test_what_this_command_printed_shows_before_what_fly_prints(self):
        """Its own lines are flushed before fly starts, so a line that says what fly prints next comes before it,
        where the output is a pipe as in a terminal."""
        order = []

        def recorder(argv, **kwargs):
            order.append("fly")
            return mock.Mock(returncode=0)

        with mock.patch.object(fly.sys, "stdout") as stdout, mock.patch.object(fly.subprocess, "run", recorder):
            stdout.flush.side_effect = lambda: order.append("flushed")
            self.assertEqual(fly._run(["fly", "auth", "whoami"]), 0)
        self.assertEqual(order, ["flushed", "fly"])
        with mock.patch.object(fly.sys, "stdout", None), mock.patch.object(fly.subprocess, "run", recorder):
            self.assertEqual(fly._run(["fly", "auth", "whoami"]), 0)       # no output to flush is no error

    def test_a_fly_that_cannot_be_started_is_a_status_and_not_an_error(self):
        with mock.patch.object(fly.subprocess, "run", side_effect=FileNotFoundError("fly")):
            self.assertEqual(fly._run(["fly", "auth", "whoami"]), 127)


class FindTests(unittest.TestCase):
    """Where setup finds Fly.io's tool (fly._find): fly, or flyctl, on the PATH, or else in the folder Fly.io's own
    installer puts it in, which the window it was installed from does not have on its PATH (as a real run on Windows
    showed)."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.on_path = Path(tempfile.mkdtemp(prefix="chronicle-path-"))
        self.installed = self.home / ".fly" / "bin"
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home),
                                               "PATH": str(self.on_path)})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("FLYCTL_INSTALL", None)                  # put back as it was when the test ends

    @staticmethod
    def put(folder, name):
        """A program named *name* in *folder*, as this system names one: flyctl.exe on Windows."""
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name + ".exe" if os.name == "nt" else name)
        path.write_bytes(b"")
        path.chmod(0o755)
        return path

    def assertFound(self, path):
        found = fly._find()
        self.assertIsNotNone(found)
        self.assertEqual(os.path.normcase(found), os.path.normcase(str(path)))

    def test_with_neither_on_the_path_it_is_found_where_fly_io_installed_it(self):
        flyctl = self.put(self.installed, "flyctl")            # all Windows' installer is sure to leave there
        self.assertFound(flyctl)
        self.assertFound(self.put(self.installed, "fly"))       # fly before flyctl, as on the PATH

    def test_the_path_comes_first_by_either_name(self):
        self.put(self.installed, "fly")
        self.assertFound(self.put(self.on_path, "flyctl"))
        self.assertFound(self.put(self.on_path, "fly"))

    def test_nowhere_it_is_none(self):
        self.installed.mkdir(parents=True)
        self.assertIsNone(fly._find())
        self.assertEqual(fly.fly_folders(), [self.installed])

    def test_where_flyctl_install_is_set_its_bin_folder_comes_first(self):
        # Both of Fly.io's installers put fly in $FLYCTL_INSTALL/bin when it is set (install.ps1: "$FlyInstall\bin";
        # install.sh: "${FLYCTL_INSTALL:-$HOME/.fly}/bin"), and in .fly/bin in the home folder when it is not.
        chosen = self.home / "tools" / "flyio"
        os.environ["FLYCTL_INSTALL"] = str(chosen)
        self.assertEqual(fly.fly_folders(), [chosen / "bin", self.installed])
        self.put(self.installed, "fly")
        self.assertFound(self.put(chosen / "bin", "flyctl"))

    def test_where_flyctl_install_is_set_the_home_folder_is_still_looked_in(self):
        os.environ["FLYCTL_INSTALL"] = str(self.home / "tools" / "flyio")         # set since the install, say
        self.assertFound(self.put(self.installed, "flyctl"))
        os.environ["FLYCTL_INSTALL"] = str(self.home / ".fly")                   # the installers' own choice
        self.assertEqual(fly.fly_folders(), [self.installed])
        os.environ["FLYCTL_INSTALL"] = "  "
        self.assertEqual(fly.fly_folders(), [self.installed])


class InstallLineTests(unittest.TestCase):
    """The line that installs fly, as Fly.io's documentation gives it for each system (fly.install_line): Homebrew's
    on a Mac that has Homebrew, the install script on one that has not."""

    def line(self, platform, brew):
        with mock.patch.object(fly.sys, "platform", platform), \
                mock.patch.object(fly.shutil, "which", lambda name, **_: "/opt/homebrew/bin/brew" if brew else None):
            return fly.install_line()

    def test_each_system_gets_the_line_fly_ios_documentation_gives_it(self):
        script = "curl -L https://fly.io/install.sh | sh"
        windows = 'powershell -Command "iwr https://fly.io/install.ps1 -useb | iex"'
        for platform, brew, line in (("darwin", True, "brew install flyctl"), ("darwin", False, script),
                                     ("linux", True, script), ("linux", False, script),
                                     ("win32", False, windows), ("freebsd14", False, script)):
            with self.subTest(platform=platform, brew=brew):
                self.assertEqual(self.line(platform, brew), line)


class RoadTests(unittest.TestCase):
    """Which road chronicle cloud setup takes: Fly.io's, or Render's (remote._on_fly, remote._which_host)."""

    def test_where_it_runs_is_fly_on_enter_and_render_on_2(self):
        for typed, road in (([""], "fly"), (["1"], "fly"), (["fly"], "fly"), (["fly.io"], "fly"),
                            (["2"], "render"), (["render"], "render"), (["3", "2"], "render")):
            with self.subTest(typed=typed), mock.patch.object(local, "_answer", side_effect=typed), \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(remote._which_host(), road)
            self.assertIn("Where should it run?", out.getvalue())
        with mock.patch.object(local, "_answer", side_effect=["3", ""]), redirect_stdout(io.StringIO()) as out:
            remote._which_host()
        self.assertIn("Type 1 or 2, or press Enter for the first choice.", out.getvalue())

    def test_an_input_that_ends_at_the_menu_is_no_choice(self):
        """Enter takes Fly.io. An input that ends there took nothing, and Fly.io's road, which opens the browser to
        sign in, is never started for it."""
        with mock.patch.object(local, "_answer", side_effect=[None]), redirect_stdout(io.StringIO()), \
                self.assertRaises(remote.RemoteError) as stopped:
            remote._which_host()
        self.assertEqual(str(stopped.exception), "no choice was made, so nothing was made")

    def test_fly_io_is_the_first_choice_and_takes_enter(self):
        with mock.patch.object(local, "_answer", side_effect=[""]), redirect_stdout(io.StringIO()) as out:
            remote._which_host()
        first, second = out.getvalue().splitlines()[1:3]
        self.assertEqual(first, "  1. Fly.io: made for you from this terminal, by Fly.io's own tool, fly (press Enter "
                                "for this)")
        self.assertEqual(second, "  2. Render: all in your browser, with the Deploy to Render button")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err), self.assertRaises(SystemExit):
            main(["cloud", "setup", "--help"])
        said = " ".join(out.getvalue().split())
        self.assertIn("--host {fly,render}", said)
        self.assertLess(said.index("fly, made and deployed from here"), said.index("render, set up in your browser"))

    def test_fly_is_the_road_when_asked_for_or_when_this_folders_app_is_there(self):
        made = {"fly": {"app": "chronicle-test1", "region": "fra", "done": ["app"]}}
        mine, other = "https://chronicle-test1.fly.dev", "https://chronicle-abcd.onrender.com"
        for host, address, before, saved, road in (
                ("fly", None, {}, None, True),
                ("fly", None, made, other, True),
                ("render", None, made, None, False),               # Render's, though an app was made at Fly.io
                ("render", None, made, mine, False),
                (None, other, made, None, False),                  # an address given: that one's
                (None, None, made, None, True),                    # the app made before: taken up again
                (None, None, made, mine, True),
                (None, None, made, other, False),                  # this folder connects to another Chronicle
                (None, None, {}, None, False),
                (None, None, {"fly": "chronicle-test1"}, None, False)):
            with self.subTest(host=host, address=address, before=before, saved=saved):
                args = argparse.Namespace(host=host, address=address)
                self.assertIs(remote._on_fly(args, before, saved), road)


class HostOrderTests(unittest.TestCase):
    """Fly.io comes first wherever the program, the setup tool or the setup skill names both hosts: in what they
    print, their help, their docstrings and the skill's steps."""

    @staticmethod
    def texts(path):
        if path.suffix == ".md":
            return re.split(r"\n\s*\n|\n(?=\d+\. |- )", path.read_text(encoding="utf-8"))     # a paragraph, a step
        found = []
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.append(node.value)
            elif isinstance(node, ast.JoinedStr):
                found.append("".join(part.value for part in node.values if isinstance(part, ast.Constant)))
        return found

    def test_every_text_that_names_both_names_fly_io_first(self):
        files = (sorted((ROOT / "src" / "parsica_chronicle").glob("*.py")) + sorted((ROOT / "skills").glob("*/*.py"))
                 + sorted((ROOT / "skills").glob("*/SKILL.md")))
        both = 0
        for path in files:
            for text in self.texts(path):
                if "Fly.io" in text and "Render" in text:
                    both += 1
                    with self.subTest(file=path.name, text=" ".join(text.split())[:80]):
                        self.assertLess(text.index("Fly.io"), text.index("Render"))
        self.assertGreater(both, 4)             # 7 today: the menu's docstring, each tool's help, the skill's steps


class DocsTests(unittest.TestCase):
    """What the documents say of Fly.io's commands, beside the end of the guided command, and of what a real run on
    Fly.io found: docs/cloud.md, the Fly.io page docs/testers-fly.md and docs/cloud-details.md."""

    def test_the_token_has_a_section_with_every_way_to_copy_it(self):
        text = (ROOT / "docs" / "cloud.md").read_text(encoding="utf-8")
        self.assertIn("\n#### Copying the token\n", text)
        section = text.split("\n#### Copying the token\n", 1)[1].split("\n#", 1)[0]
        for said in ("`local-token`", "`parsica-chronicle`",
                     'fly ssh console --app NAME -C "printenv CHRONICLE_TOKENS"', "your own terminal"):
            with self.subTest(said=said):
                self.assertIn(said, section)

    def test_snapshots_are_listed_by_the_volumes_id(self):
        text = " ".join((ROOT / "docs" / "cloud.md").read_text(encoding="utf-8").split())
        self.assertIn("`fly volumes list --app NAME`", text)
        self.assertIn("`fly volumes snapshots list` with that ID", text)

    def test_the_steps_say_fly_io_can_move_the_machine_and_what_changes_when_it_does(self):
        """A real run found it: Fly.io moved the machine twice in its first hour, the volume had a new ID each time, and
        two checks had been asked of an ID that was the store's no longer."""
        text = " ".join((ROOT / "docs" / "cloud.md").read_text(encoding="utf-8").split())
        for said in ("- **Fly.io can move the machine** to another of its hosts, when it chooses and without asking.",
                     "The machine keeps its ID. The volume does not: Fly.io copies it to the new host, and the copy "
                     "has a new ID.",
                     "The copy holds the store, and keeps the volume's settings, a snapshot a day kept for seven days.",
                     "So a volume's ID is never one to write down. Look it up each time you need it, with "
                     "`fly volumes list --app NAME`.",
                     "`fly volumes list` shows it no longer (`fly volumes list --app NAME --all` does, as "
                     "`pending_destroy`)",
                     "Fly.io's dashboard may go on counting it for a while, so the dashboard can show more storage "
                     "than your one 2 GB volume.",
                     # and where the snapshots are listed by the volume's ID, the same again
                     "Look the ID up each time: it changes when Fly.io moves the machine, and the snapshots are "
                     "listed under the new one"):
            self.assertIn(said, text)

    def test_the_steps_say_what_three_small_fixes_of_the_owners_run_changed(self):
        text = " ".join((ROOT / "docs" / "cloud.md").read_text(encoding="utf-8").split())
        for said in ("Where the token is kept is asked once: the answer is kept as soon as it is given, before "
                     "anything is made, so a run taken up again does not ask for it. `--token-store` on the line "
                     "names another place.",
                     "At Fly.io: `fly apps restart NAME`, on your own computer. In a Fly.io machine, the command's "
                     "own line says so, with your app's name in it.",
                     "Its \"Copies in the cloud\" line counts the copies on the service's disk by kind, each day's, "
                     "those you asked for and those made before a layout change, and names the newest."):
            self.assertIn(said, text)

    def test_windows_gets_fly_on_the_path_of_the_window_it_was_installed_from(self):
        """Fly.io's installer adds its folder to the PATH of new windows only (as a real run on Windows showed): step
        1 of "Set it up on Fly.io" in docs/testers-fly.md, the step that installs fly, says what to do. The README is
        not read here, so it can leave those lines to that page."""
        text = (ROOT / "docs" / "testers-fly.md").read_text(encoding="utf-8")
        step = text.split("\n### Set it up on Fly.io\n", 1)[1].split("\n1. ", 1)[1].split("\n2. ", 1)[0]
        step = " ".join(step.split())
        for said in ('$env:Path += ";$HOME\\.fly\\bin"', "`flyctl version`", "PATH of new windows only",
                     "`fly` or `flyctl`, whichever is there",
                     # With a virtual environment, after activating it: Activate.ps1 run again in the window puts
                     # back the PATH of its first activation, which drops the folder (the same real run showed it).
                     "run that line after activating it", "after each later `Activate.ps1`"):
            with self.subTest(said=said):
                self.assertIn(said, step)

    def test_fly_ios_launch_from_github_is_not_how_chronicle_is_set_up(self):
        """Fly.io's dashboard offers "Launch from GitHub", with the person's own repositories listed. Chronicle is not
        set up that way: setup makes the app, its volume and its token."""
        section = (ROOT / "docs" / "testers-fly.md").read_text(encoding="utf-8").split("\n### Set it up on Fly.io\n", 1)[1]
        intro = " ".join(section.split("\n1. ", 1)[0].split())
        self.assertIn('"Launch from GitHub": that is not how Chronicle is set up, so close it.', intro)
        self.assertIn("`fly`: the app, its volume and its token.", intro)
        self.assertIn("Fly.io needs no access to your GitHub repositories for it.", intro)

    def test_the_steps_say_the_account_is_shown_by_its_email(self):
        section = (ROOT / "docs" / "testers-fly.md").read_text(encoding="utf-8").split("\n### Set it up on Fly.io\n", 1)[1]
        step = " ".join(section.split("\n3. ", 1)[1].split("\n4. ", 1)[0].split())
        self.assertIn("It shows which Fly.io account this computer is signed in to, by its email", step)

    def test_the_fly_io_account_needs_a_card_said_plainly(self):
        """Without a card, Fly.io's trial stops every machine 5 minutes after it starts (a real run, and Fly.io's
        support) and ends after 7 days at most; a card brings the Free plan's $5 a month (docs.fly.io/about/free-plan,
        December 2026). The section on the Fly.io page says so. The README is not read here, so it can leave that line
        to that page."""
        section = (ROOT / "docs" / "testers-fly.md").read_text(encoding="utf-8").split("\n### Set it up on Fly.io\n", 1)[1]
        intro = " ".join(section.split("\n1. ", 1)[0].split())
        for said in ("You need a Fly.io account with a card on it,",
                     'every machine is stopped 5 minutes after it starts (`fly logs` shows "Trial machine stopping")',
                     "the trial ends after 7 days, or sooner once its one-time $1 of credit is used",
                     "Chronicle's machine is meant to be always on, so it needs the card.",
                     "With a card, Fly.io's Free plan gives $5 of use a month",
                     "`fly` cannot tell whether an account has a card, so setup says this before it makes anything"):
            with self.subTest(said=said):
                self.assertIn(said, intro)
        self.assertNotIn("past a first trial credit", section)
        always_on = " ".join(section.split("- **One machine, always on.**", 1)[1].split("\n- **", 1)[0].split())
        self.assertIn("Fly.io's trial stops it all the same, 5 minutes after each start", always_on)

    def test_where_claude_could_not_check_the_server_the_steps_say_what_to_choose(self):
        """With the machine stopped, Claude's check of the address stopped at "Couldn't check" and fell back to its own
        settings, with Claude's published identity picked (as a real run showed). Chronicle registers Claude's client
        itself, so Claude registers automatically."""
        text = (ROOT / "docs" / "cloud.md").read_text(encoding="utf-8")
        step = " ".join(text.split("\n### Connect Claude\n", 1)[1].split("\n4. ", 1)[0].split())
        self.assertIn("If Claude says it **Couldn't check** the server, choose **Continue anyway**, then **Sign in now** "
                      "and **Register automatically**.", step)
        self.assertIn("Chronicle registers Claude's client itself, and does not read Claude's published identity, which "
                      "that screen has picked for you.", step)

    def test_deploying_by_hand_names_the_dockerfile(self):
        text = " ".join((ROOT / "docs" / "cloud-details.md").read_text(encoding="utf-8").split())
        self.assertIn("`--dockerfile` with the `Dockerfile` in that folder", text)


class ContainerTests(unittest.TestCase):
    def test_fly_is_known_by_its_own_variables(self):
        env = {"FLY_APP_NAME": "Chronicle-Test1", "FLY_REGION": "fra"}
        self.assertEqual((cloud.hosting_service(env), cloud.hostname(env)), ("fly", "chronicle-test1.fly.dev"))
        self.assertEqual(cloud.settled(env)["CHRONICLE_HOST"], "chronicle-test1.fly.dev")
        self.assertEqual(cloud.settled({**env, "CHRONICLE_HOST": "journal.example.com"})["CHRONICLE_HOST"],
                         "journal.example.com")                # what a person set stands
        self.assertEqual(cloud.hosting_service({}), None)


class ConfigTests(unittest.TestCase):
    """fly.toml agrees with the container it deploys, and says nothing that belongs to one person."""

    def test_it_agrees_with_the_container(self):
        dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        store = re.search(r"CHRONICLE_STORE_PATH=(\S+)", dockerfile).group(1)
        service = REPOSITORY_CONFIG["http_service"]
        self.assertEqual(REPOSITORY_CONFIG["build"]["dockerfile"], "Dockerfile")
        self.assertEqual(service["internal_port"], cloud.DEFAULT_PORT)        # the container's port, PORT unset
        self.assertNotIn("PORT", REPOSITORY_CONFIG.get("env", {}))
        self.assertEqual(REPOSITORY_CONFIG["mounts"]["destination"], store)    # where the container keeps its store
        self.assertEqual(REPOSITORY_CONFIG["checks"]["listening"]["port"], cloud.DEFAULT_PORT)
        self.assertEqual(REPOSITORY_CONFIG["checks"]["listening"]["type"], "tcp")   # /health takes the token

    def test_one_machine_always_on_with_its_volume_and_a_weeks_snapshots(self):
        service = REPOSITORY_CONFIG["http_service"]
        self.assertEqual((service["auto_stop_machines"], service["min_machines_running"]), ("off", 1))
        self.assertIs(service["force_https"], True)
        [machine] = REPOSITORY_CONFIG["vm"]
        self.assertEqual((machine["size"], machine["memory"]), ("shared-cpu-1x", "256mb"))
        self.assertEqual(fly.settings_of(ROOT), {"volume": "chronicle_store", "size": 2, "retention": 7})

    def test_nothing_in_it_belongs_to_one_person(self):
        self.assertNotIn("app", REPOSITORY_CONFIG)                 # the guided command fills these in, in its own copy
        self.assertNotIn("primary_region", REPOSITORY_CONFIG)
        self.assertNotIn("env", REPOSITORY_CONFIG)                 # no setting, and no secret, written here


if __name__ == "__main__":
    unittest.main()
