"""Local mode: one service for one computer. Its store folder, its token, the login entry on each system, the
commands, and what the service refuses when it runs this way.

Home folders and stores are temporary folders only. The keychain, the registry and every system command are the
stand-ins tests/helpers.py puts in place, so no test writes a real login entry. One class at the end starts the real
service on this computer's own loopback address, 127.0.0.1, and stops it again; nothing leaves the computer.
"""

import base64
import ctypes
import http.client
import io
import json
import logging
import os
import plistlib
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import autostart, bridge, config, extras, keychain, local, look, settings, signin
from parsica_chronicle.__main__ import main
from parsica_chronicle.app import LocalMode, create_app

from helpers import (TOKEN, MemoryKeychain, MemoryRegistry, as_its_folder, at_a_terminal, bare_env, joined,
                     like_a_private_folder, make_config, owner_only)

UP = {"service": "chronicle", "local": True, "conversation_copies": True,
      "stats": {"counts": {"records": 3, "journal": 5}},
      "worker": {"state": "off", "provider": "none", "reason": "the background work is off"}}


class FakeService:
    """Stands in for the running service: local.spawn starts it and local.ask reaches it."""

    def __init__(self, up=False, comes_up=True, other=False):
        self.up, self.comes_up, self.other = up, comes_up, other
        self.spawned: list[Path] = []
        self.asked: list[tuple[int, str]] = []
        self.stops = 0
        self.signs_in = True                             # False for a service from before sign-in links
        self.links = 0
        self.browsers = 0

    def spawn(self, store):
        self.spawned.append(Path(store))
        self.up = self.comes_up

    def ask(self, port, token, path="/health", *, post=False, timeout=2.0):
        self.asked.append((port, path))
        if self.other:
            return "other", {}
        if not self.up:
            return "down", {}
        if path == "/local/stop":
            self.up = False
            self.stops += 1
            return "up", {"stopping": True}
        if path.startswith("/local/sign-in"):
            if not (self.signs_in and post):             # a route it does not have, or asked the wrong way
                return "other", {}
            self.links += 1
            page = path.partition("?page=")[2]
            return "up", {"path": f"/local/enter?code=one-time-code-{self.links}-for-{page}", "seconds": 60}
        return "up", {**UP, "sign_ins": {"links_waiting": 0, "browsers": self.browsers}}


class FakeEntry:
    """Stands in for a login entry that the system keeps up."""

    kind = "a made-up login entry"
    keeps_it_up = True

    def __init__(self, service, why_not=None, fails=None, installed=False):
        self.service, self.why_not, self.fails = service, why_not, fails
        self.is_installed = installed
        self.commands: list[list[str]] = []
        self.starts = 0

    def unavailable(self):
        return self.why_not

    def installed(self):
        return self.is_installed

    def install(self, command):
        if self.fails:
            raise autostart.AutostartError(self.fails)
        self.commands.append(list(command))
        self.is_installed = True
        self.service.up = self.service.comes_up          # the system starts it when the entry is loaded

    def start(self):
        self.starts += 1
        self.service.up = self.service.comes_up
        return True

    def remove(self):
        was = self.is_installed
        self.is_installed = False
        if was:
            self.service.up = False                      # taking the entry away stops what it kept up
        return was


class LocalCase(unittest.TestCase):
    """A temporary home folder, a stand-in service, and the command line run in a clean environment."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.store = self.home / ".chronicle"
        self.service = FakeService()
        self.entry = None                                # no login entry is known unless a test gives one
        self.addCleanup(self.quiet_logging, logging.getLogger().level)
        self.chain = MemoryKeychain()
        for target, value in ((local, "spawn"), (local, "ask")):
            patcher = mock.patch.object(target, value, getattr(self.service, value))
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (mock.patch.object(local, "port_is_free", lambda port: True),
                        mock.patch.object(local, "START_SECONDS", 0.3),
                        mock.patch.object(local, "STOP_SECONDS", 0.3),
                        mock.patch.object(local, "_login_entry", lambda: self.entry),
                        mock.patch.object(keychain, "BACKEND", self.chain)):
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def quiet_logging(level):
        """A test that runs the service's own start sets up its log. Take that down again, so that no later test
        writes into a temporary store's log."""
        root = logging.getLogger()
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
        root.setLevel(level)

    def run_local(self, *argv, tty=False, typed=(), **env):
        answers = iter(typed)

        def line(prompt=""):
            """The next line a person typed. When there are no more, the input has ended, as it does for real."""
            try:
                return next(answers)
            except StopIteration:
                raise EOFError("EOF when reading a line") from None

        with mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home), **env}, clear=True), \
                redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                at_a_terminal(tty), mock.patch("builtins.input", side_effect=line) as asked:
            code = main(["local", *argv])
        self.asked = asked.call_count
        return code, out.getvalue(), err.getvalue()

    def token(self):
        return (self.store / local.TOKEN_FILE).read_text(encoding="utf-8").strip()

    def saved(self):
        return settings.read(self.store)


class FolderTests(LocalCase):
    def test_the_store_is_dot_chronicle_in_the_home_folder(self):
        code, out, _err = self.run_local("setup")
        self.assertEqual(code, 0, out)
        self.assertTrue(self.store.is_dir())
        self.assertIn(f"{self.store} (only you can read it)", out)
        self.assertEqual(self.service.spawned, [self.store])

    def test_only_its_owner_can_read_it(self):
        """On a Mac or Linux, the folder and both files by their modes. On Windows the folder is made as Python makes
        a folder its owner's, and both files have an access list of their own, their owner's alone
        (docs/local-details.md, "Who can read the store")."""
        self.run_local("setup")
        if os.name == "nt":
            self.assertTrue(like_a_private_folder(self.store))
            self.assertTrue(owner_only(self.store / local.TOKEN_FILE) and owner_only(self.store / settings.FILE))
            return
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.store / local.TOKEN_FILE).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.store / settings.FILE).stat().st_mode), 0o600)

    def test_a_folder_others_could_read_is_closed_and_that_is_said(self):
        """On Windows the folder's place decides who can read it, so nothing is changed and nothing is said."""
        self.store.mkdir(mode=0o755)
        os.chmod(self.store, 0o755)
        _code, out, _err = self.run_local("setup")
        if os.name == "nt":
            self.assertTrue(as_its_folder(self.store))
            self.assertNotIn("could be read by other accounts", out)
            return
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o700)
        self.assertIn("could be read by other accounts on this computer; now only you can read it.", out)
        _code, out, _err = self.run_local("setup")
        self.assertNotIn("could be read by other accounts", out)          # nothing to say the second time

    def test_the_environment_names_another_folder_and_the_option_wins_over_both(self):
        elsewhere = self.home / "elsewhere"
        self.run_local("setup", CHRONICLE_STORE_PATH=str(elsewhere))
        self.assertTrue((elsewhere / local.TOKEN_FILE).exists())
        self.assertFalse(self.store.exists())
        third = self.home / "third"
        self.run_local("setup", "--store", str(third), CHRONICLE_STORE_PATH=str(elsewhere))
        self.assertTrue((third / local.TOKEN_FILE).exists())

    def test_a_relative_folder_is_refused(self):
        code, _out, err = self.run_local("setup", "--store", "somewhere/near")
        self.assertEqual(code, 2)
        self.assertIn("the store folder must be an absolute path", err)


class TokenTests(LocalCase):
    def test_setup_makes_one_token_and_never_shows_it(self):
        code, out, err = self.run_local("setup")
        token = self.token()
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(token), 40)
        self.assertIn("made, and kept in a file only you can read", out)
        self.assertNotIn(token, out + err)
        self.assertNotIn(token, (self.store / settings.FILE).read_text(encoding="utf-8"))
        self.assertEqual(self.saved()[settings.LOCAL]["token"], "file")
        self.assertEqual(local.read_token(self.store), token)

    def test_a_second_setup_keeps_the_token(self):
        self.run_local("setup")
        first = self.token()
        _code, out, _err = self.run_local("setup")
        self.assertEqual(self.token(), first)
        self.assertIn("kept as it was, in a file only you can read", out)

    def test_with_no_one_to_ask_the_file_is_used_and_nothing_is_asked(self):
        self.run_local("setup", tty=False)
        self.assertEqual(self.asked, 0)
        self.assertEqual(self.saved()[settings.LOCAL]["token"], "file")

    def test_a_person_is_asked_and_enter_takes_the_file(self):
        _code, out, _err = self.run_local("setup", "--backups", "manual", tty=True, typed=[""])
        self.assertEqual(self.asked, 1)
        self.assertIn("Where should Chronicle keep its token on this computer?", out)
        self.assertIn("1. In a file only you can read, in the store folder (press Enter for this)", out)
        self.assertIn("2. In this computer's keychain", out)
        self.assertEqual(self.saved()[settings.LOCAL]["token"], "file")
        self.assertEqual(self.chain.saved, {})

    def test_a_person_can_pick_the_keychain(self):
        _code, out, _err = self.run_local("setup", "--backups", "manual", tty=True, typed=["maybe", "2"])
        self.assertEqual(self.asked, 2)                                   # asked again after an answer it cannot use
        self.assertIn("Type 1 or 2, or press Enter for 1.", out)
        self.assertIn("made, and kept in this computer's keychain", out)
        self.assertEqual(self.saved()[settings.LOCAL]["token"], "keychain")
        token = self.chain.saved[(keychain.SERVICE, local.TOKEN_NAME)]
        self.assertFalse((self.store / local.TOKEN_FILE).exists())        # in the keychain, and in no file
        self.assertNotIn(token, out)
        with mock.patch.dict(os.environ, {"HOME": str(self.home), "USERPROFILE": str(self.home)}):
            self.assertEqual(local.read_token(self.store), token)          # the usual folder, under the same home

    def test_a_question_no_one_answers_takes_the_first_choice(self):
        code, out, err = self.run_local("setup", tty=True, typed=[])      # the input ends before any line comes
        self.assertEqual(code, 0, err)
        self.assertEqual(self.saved()[settings.LOCAL], {"port": local.DEFAULT_PORT, "token": "file", "backups": "rolling"})
        self.assertNotIn("Traceback", out + err)

    def test_the_option_picks_without_asking_and_what_was_chosen_is_kept(self):
        self.run_local("setup", "--token-store", "keychain", "--backups", "manual", tty=True)
        self.assertEqual(self.asked, 0)
        self.run_local("setup", tty=True)                                 # the choices stand; no question again
        self.assertEqual(self.asked, 0)
        self.assertEqual(self.saved()[settings.LOCAL]["token"], "keychain")

    def test_moving_the_token_keeps_it_and_leaves_no_copy_behind(self):
        self.run_local("setup")
        token = self.token()
        _code, out, _err = self.run_local("setup", "--token-store", "keychain")
        self.assertIn("moved to this computer's keychain", out)
        self.assertEqual(self.chain.saved, {(keychain.SERVICE, local.TOKEN_NAME): token})
        self.assertFalse((self.store / local.TOKEN_FILE).exists())
        _code, out, _err = self.run_local("setup", "--token-store", "file")
        self.assertIn("moved to a file only you can read", out)
        self.assertEqual(self.token(), token)
        self.assertEqual(self.chain.saved, {})

    def test_a_computer_with_no_keychain_refuses_the_keychain_and_changes_nothing(self):
        self.run_local("setup")
        token = self.token()
        with mock.patch.object(keychain, "BACKEND", MemoryKeychain(fail=RuntimeError("no keychain here"))), \
                mock.patch.object(keychain, "ready", side_effect=keychain.KeychainError(
                    "this computer has no keychain the keyring package can reach")):
            code, _out, err = self.run_local("setup", "--token-store", "keychain")
        self.assertEqual(code, 2)
        self.assertIn("this computer has no keychain the keyring package can reach", err)
        self.assertEqual(self.token(), token)                             # the file and the choice stand
        self.assertEqual(self.saved()[settings.LOCAL]["token"], "file")

    def test_the_keychain_installs_what_reaches_it_first_the_way_chronicle_key_does(self):
        """--token-store keychain on a Chronicle that lacks the keyring package: it is installed before the token is
        touched, and the token then goes into the keychain. Nothing here installs anything."""
        self.run_local("setup")
        token = self.token()
        python = "/home/you/.chronicle/program/bin/python"
        asked = []

        def pip(argv, timeout):
            asked.append(argv[argv.index("--no-input") + 1:])
            sys.modules["keyring"] = self.chain                 # an install that works leaves a keyring to import
            return 0, "Successfully installed\n"

        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}), \
                mock.patch.object(extras, "PIP", pip), mock.patch.object(extras, "python", lambda: python), \
                mock.patch.object(extras, "missing", lambda extra: ["keyring>=25,<26"] if extra == "keychain" else []):
            self.assertFalse(keychain.installed())
            code, out, err = self.run_local("setup", "--token-store", "keychain")
            self.assertEqual((code, err, asked), (0, "", [["keyring>=25,<26"]]))
            self.assertTrue(out.startswith(
                "Installing what reaches this computer's keychain: keyring>=25,<26, from the Python Package Index, "
                f"into the Python that runs Chronicle ({python}). This can take a minute.\nInstalled.\n"), out)
            self.assertIn("moved to this computer's keychain", out)
            self.assertEqual(self.chain.saved, {(keychain.SERVICE, local.TOKEN_NAME): token})
            self.assertFalse((self.store / local.TOKEN_FILE).exists())
            self.assertEqual(self.run_local("setup")[0], 0)     # there now: not installed again
            self.assertEqual(asked, [["keyring>=25,<26"]])

    def test_a_keyring_that_cannot_be_installed_leaves_the_token_where_it_was(self):
        self.run_local("setup")
        token = self.token()
        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}), \
                mock.patch.object(extras, "PIP", lambda argv, timeout: (1, "ERROR: no network\n")), \
                mock.patch.object(extras, "missing", lambda extra: ["keyring>=25,<26"] if extra == "keychain" else []):
            code, out, err = self.run_local("setup", "--token-store", "keychain")
        self.assertEqual(code, 2)
        self.assertIn("It could not be installed. The end of what pip said:\n  ERROR: no network\n", out)
        self.assertEqual(err, "chronicle: the token was not put in this computer's keychain: the keyring package, "
                              "which reaches it, could not be installed. To keep the token in a file instead, run "
                              "this again with --token-store file\n")
        self.assertEqual(self.token(), token)                             # the file and the choice stand
        self.assertEqual(self.saved()[settings.LOCAL]["token"], "file")
        self.assertEqual(self.chain.saved, {})

    def test_a_keyring_that_cannot_be_installed_stops_setup_before_it_stops_or_asks_anything(self):
        """The service runs, and setup is asked for another port and the keychain. With no install, the service is
        still up on its old port, and the question about copies was never asked."""
        self.run_local("setup")
        self.assertTrue(self.service.up)
        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}), \
                mock.patch.object(extras, "PIP", lambda argv, timeout: (1, "ERROR: no network\n")), \
                mock.patch.object(extras, "missing", lambda extra: ["keyring>=25,<26"] if extra == "keychain" else []):
            code, _out, err = self.run_local("setup", "--port", "31999", "--token-store", "keychain", tty=True)
        self.assertEqual(code, 2)
        self.assertIn("the keyring package, which reaches it, could not be installed", err)
        self.assertEqual((self.service.stops, self.service.up, self.asked), (0, True, 0))
        self.assertEqual(self.saved()[settings.LOCAL], {"backups": "rolling", "port": 24766, "token": "file"})

    def test_a_port_that_cannot_be_used_is_said_before_anything_is_installed(self):
        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}), \
                mock.patch.object(extras, "missing", lambda extra: ["keyring>=25,<26"]):
            code, out, err = self.run_local("setup", "--port", "80", "--token-store", "keychain")
        self.assertEqual((code, out), (2, ""))                              # helpers' pip refuses any install
        self.assertEqual(err, "chronicle: the port must be a number from 1024 to 65535\n")

    def test_the_keychain_chosen_at_the_question_is_made_ready_before_the_next_question(self):
        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}), \
                mock.patch.object(extras, "PIP", lambda argv, timeout: (1, "ERROR: no network\n")), \
                mock.patch.object(extras, "missing", lambda extra: ["keyring>=25,<26"] if extra == "keychain" else []):
            code, out, err = self.run_local("setup", tty=True, typed=["2", "1"])
        self.assertEqual(code, 2)
        self.assertIn("the keyring package, which reaches it, could not be installed", err)
        self.assertEqual(self.asked, 1)                                     # where the token goes, and no more
        self.assertNotIn("back it up", out.lower())
        self.assertFalse((self.store / local.TOKEN_FILE).exists())
        self.assertEqual(self.service.spawned, [])

    def test_a_token_kept_in_a_file_installs_nothing(self):
        with mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}), \
                mock.patch.object(extras, "missing", lambda extra: ["keyring>=25,<26"]):
            code, _out, err = self.run_local("setup", "--token-store", "file")      # helpers' pip refuses any install
        self.assertEqual((code, err), (0, ""))

    def test_the_settings_file_can_never_hold_the_token(self):
        self.run_local("setup")
        for bad in ({"port": 24766, "token": self.token()}, {"secret": "x"}, {"port": "24766"}, {"port": 80},
                    {"removed": "yes"}, {"removed": 1}):
            with self.subTest(bad=sorted(bad)), self.assertRaises(settings.SettingsError):
                settings.write(self.store, {settings.LOCAL: bad})


class SomeoneToAskTests(unittest.TestCase):
    def asked(self, *, tty, name="posix", console=False, stdin=True):
        with mock.patch("sys.stdin.isatty", return_value=tty), mock.patch("os.name", name), \
                mock.patch.object(local, "_a_console_on_windows", return_value=console), \
                (mock.patch("sys.stdin", None) if not stdin else mock.patch("os.sep", os.sep)):
            return local.someone_to_ask()

    def test_a_terminal_is_someone_and_anything_else_is_no_one(self):
        self.assertTrue(self.asked(tty=True))
        self.assertFalse(self.asked(tty=False))
        self.assertFalse(self.asked(tty=True, stdin=False))               # no standard input at all

    def test_on_windows_the_null_device_says_it_is_a_terminal_and_is_not_believed(self):
        self.assertFalse(self.asked(tty=True, name="nt", console=False))  # what a command run with no one at it sees
        self.assertTrue(self.asked(tty=True, name="nt", console=True))    # a real console
        self.assertFalse(self.asked(tty=False, name="nt", console=True))

    def test_where_it_cannot_be_told_no_one_is_there(self):
        self.assertFalse(local._a_console_on_windows())                   # this is not Windows: there is nothing to ask

    def test_the_key_command_asks_no_one_either(self):
        store = tempfile.mkdtemp(prefix="chronicle-test-")
        with mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch.object(local, "someone_to_ask", return_value=False), \
                mock.patch("getpass.getpass", side_effect=AssertionError("nothing may be asked")), \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, redirect_stdout(io.StringIO()):
            code = main(["key", "openai", "--store", store])
        self.assertEqual(code, 2)
        self.assertIn("run it in your own terminal", err.getvalue())

    def test_setup_on_windows_with_no_one_there_asks_nothing(self):
        home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        service = FakeService()
        with mock.patch.object(local, "spawn", service.spawn), mock.patch.object(local, "ask", service.ask), \
                mock.patch.object(local, "port_is_free", lambda port: True), \
                mock.patch.object(local, "_login_entry", lambda: None), \
                mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch.object(local, "someone_to_ask", return_value=False), \
                mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}, clear=True), \
                mock.patch("builtins.input", side_effect=AssertionError("nothing may be asked")), \
                redirect_stdout(io.StringIO()) as out:
            code = main(["local", "setup"])
        self.assertEqual(code, 0)
        self.assertNotIn("Your choice", out.getvalue())
        self.assertEqual(settings.local(settings.read(home / ".chronicle")),
                         {"port": local.DEFAULT_PORT, "token": "file", "backups": "rolling"})


class PortTests(LocalCase):
    def test_the_port_has_a_default_and_can_be_chosen(self):
        _code, out, _err = self.run_local("setup")
        self.assertIn(f"http://127.0.0.1:{local.DEFAULT_PORT} (this computer only)", out)
        self.assertEqual(self.saved()[settings.LOCAL]["port"], local.DEFAULT_PORT)
        self.service.up = False
        _code, out, _err = self.run_local("setup", "--port", "31999")
        self.assertIn("http://127.0.0.1:31999 (this computer only)", out)
        self.assertEqual(local.port_of(self.store), 31999)
        self.run_local("setup")                                           # the chosen port stands
        self.assertEqual(local.port_of(self.store), 31999)

    def test_a_port_outside_the_range_is_refused(self):
        for port in ("80", "70000"):
            code, _out, err = self.run_local("setup", "--port", port)
            self.assertEqual(code, 2)
            self.assertIn("the port must be a number from 1024 to 65535", err)

    def test_a_port_something_else_uses_is_refused_with_what_to_do(self):
        with mock.patch.object(local, "port_is_free", lambda port: False):
            code, _out, err = self.run_local("setup")
        self.assertEqual(code, 2)
        self.assertIn(f"port {local.DEFAULT_PORT} on this computer is in use by something else", err)
        self.assertIn("chronicle local setup --port NUMBER", err)
        self.assertEqual(self.service.spawned, [])

    def test_a_new_port_stops_the_service_on_the_old_one_first(self):
        self.run_local("setup")
        self.assertTrue(self.service.up)
        self.run_local("setup", "--port", "31999")
        self.assertEqual(self.service.stops, 1)
        self.assertIn((local.DEFAULT_PORT, "/local/stop"), self.service.asked)
        self.assertEqual(len(self.service.spawned), 2)                    # and it came up again, on the new one


class SetupTests(LocalCase):
    def test_a_login_entry_is_written_with_the_command_that_runs_the_service(self):
        self.entry = FakeEntry(self.service)
        code, out, _err = self.run_local("setup")
        self.assertEqual(code, 0)
        python = Path(sys.executable)                                     # on Windows the windowless one, if there
        if os.name == "nt" and python.with_name("pythonw.exe").exists():
            python = python.with_name("pythonw.exe")
        self.assertEqual(self.entry.commands, [[str(python), "-m", "parsica_chronicle", "local", "run", "--store",
                                                str(self.store)]])
        self.assertNotIn(self.token(), " ".join(self.entry.commands[0]))  # no token in the entry
        self.assertRegex(out, r"Starts at login +yes: a made-up login entry")
        self.assertRegex(out, r"Running +yes")
        self.assertEqual(self.service.spawned, [])                        # the system started it; nothing else did

    def test_where_no_login_entry_can_be_used_it_says_why_and_starts_the_service_itself(self):
        self.entry = FakeEntry(self.service, why_not="this computer has no systemd user session")
        code, out, _err = self.run_local("setup")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"Starts at login +no: this computer has no systemd user session")
        self.assertIn("Without a login entry the service starts when you ask, and when a tool connected to it needs "
                      "it: chronicle local start.", out)
        self.assertEqual(self.entry.commands, [])
        self.assertEqual(self.service.spawned, [self.store])

    def test_an_entry_that_cannot_be_written_is_said_and_the_service_still_starts(self):
        self.entry = FakeEntry(self.service, fails="launchctl could not load the entry (5)")
        code, out, _err = self.run_local("setup")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"Starts at login +no: launchctl could not load the entry \(5\)")
        self.assertEqual(self.service.spawned, [self.store])

    def test_no_login_start_writes_no_entry(self):
        self.entry = FakeEntry(self.service)
        _code, out, _err = self.run_local("setup", "--no-login-start")
        self.assertEqual(self.entry.commands, [])
        self.assertRegex(out, r"Starts at login +no: you asked for none")
        self.assertEqual(self.service.spawned, [self.store])

    def test_a_kind_of_computer_chronicle_does_not_know(self):
        self.entry = None
        _code, out, _err = self.run_local("setup")
        self.assertRegex(out, r"Starts at login +no: Chronicle does not know how on this kind of computer")
        self.assertEqual(self.service.spawned, [self.store])

    def test_setup_ends_with_the_command_that_connects_claude_code(self):
        _code, out, _err = self.run_local("setup")
        line = joined([sys.executable, "-m", "parsica_chronicle", "mcp"])               # as this computer quotes it
        self.assertIn(f"  claude mcp add --scope user chronicle -- {line}\n", out)
        elsewhere = self.home / "my store"
        _code, out, _err = self.run_local("setup", "--store", str(elsewhere))
        self.assertIn(f"-m parsica_chronicle mcp {joined(['--store', elsewhere])}\n", out)  # quoted, named when unusual
        self.assertIn(('"' if os.name == "nt" else "'") + str(elsewhere), out)
        self.assertNotIn(self.token(), out)

    def test_a_service_that_never_answers_is_said_with_where_its_log_is(self):
        self.service.comes_up = False
        code, out, _err = self.run_local("setup")
        self.assertEqual(code, 1)
        self.assertIn("but the service did not answer yet", out)
        self.assertIn(f"no; its log is {self.store / local.LOG_FILE}", out)

    def test_setup_again_on_a_running_service_starts_nothing(self):
        self.run_local("setup")
        self.run_local("setup")
        self.assertEqual(len(self.service.spawned), 1)


class CommandTests(LocalCase):
    def test_status_before_setup_says_how_to_set_up(self):
        code, out, _err = self.run_local("status")
        self.assertEqual(code, 1)
        self.assertIn("Chronicle is not set up on this computer", out)
        self.assertIn("chronicle local setup", out)
        self.assertFalse(self.store.exists())                             # looking makes nothing

    def test_status_says_what_runs_and_how_it_is_set_up(self):
        self.entry = FakeEntry(self.service)
        self.run_local("setup")
        code, out, _err = self.run_local("status")
        self.assertEqual(code, 0)
        for line in (r"Running +yes", rf"Address +http://127\.0\.0\.1:{local.DEFAULT_PORT} \(this computer only\)",
                     r"Token +kept in a file only you can read", r"Starts at login +yes: a made-up login entry",
                     r"Holds +3 records and 5 journal entries", r"Conversation copies +on",
                     r"Browsers signed in +none$", r"Background work +off$"):
            self.assertRegex(out, f"(?m){line}")
        self.assertNotIn(self.token(), out)
        self.service.browsers = 2
        _code, out, _err = self.run_local("status")
        self.assertIn("  Browsers signed in   2 (chronicle local stop signs them out)\n", out)

    def test_status_says_a_count_of_one_in_the_singular(self):
        self.entry = FakeEntry(self.service)
        self.run_local("setup")
        with mock.patch.dict(UP["stats"]["counts"], {"records": 1, "journal": 1}):
            code, out, _err = self.run_local("status")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"(?m)^  Holds +1 record and 1 journal entry$")

    def test_status_of_a_stopped_service(self):
        self.run_local("setup")
        self.service.up = False
        code, out, _err = self.run_local("status")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"Running +no\n")
        self.assertNotIn("Holds", out)

    def test_start_and_stop(self):
        self.run_local("setup")
        code, out, _err = self.run_local("start")
        self.assertEqual((code, out), (0, f"Chronicle is already running, at http://127.0.0.1:{local.DEFAULT_PORT}.\n"))
        code, out, _err = self.run_local("stop")
        self.assertEqual(code, 0)
        self.assertEqual(out, "Chronicle has stopped. It starts again with: chronicle local start.\n")
        self.assertFalse(self.service.up)
        self.assertEqual(self.run_local("stop")[1], "Chronicle was not running.\n")
        code, out, _err = self.run_local("start")
        self.assertEqual((code, out), (0, f"Chronicle is running, at http://127.0.0.1:{local.DEFAULT_PORT}.\n"))
        self.assertEqual(len(self.service.spawned), 2)

    def test_with_a_login_entry_the_system_starts_it_and_stop_says_it_comes_back_at_login(self):
        self.entry = FakeEntry(self.service)
        self.run_local("setup")
        _code, out, _err = self.run_local("stop")
        self.assertIn("It starts again at your next login, or with: chronicle local start.", out)
        self.run_local("start")
        self.assertEqual(self.entry.starts, 1)
        self.assertEqual(self.service.spawned, [])

    def test_start_before_setup_and_start_on_a_taken_port_are_refused(self):
        code, _out, err = self.run_local("start")
        self.assertEqual(code, 2)
        self.assertIn("this computer is not set up yet: run chronicle local setup", err)
        self.run_local("setup")
        self.service.other = True
        code, _out, err = self.run_local("start")
        self.assertEqual(code, 2)
        self.assertIn(f"something else answers on port {local.DEFAULT_PORT} of this computer", err)

    def test_a_start_that_never_answers_names_the_log(self):
        self.run_local("setup")
        self.service.up, self.service.comes_up = False, False
        code, _out, err = self.run_local("start")
        self.assertEqual(code, 2)
        self.assertIn(f"Its log is {self.store / local.LOG_FILE}", err)

    def test_remove_takes_the_entry_away_stops_the_service_and_never_touches_the_store(self):
        self.entry = FakeEntry(self.service)
        self.run_local("setup")
        (self.store / "chronicle.db").write_bytes(b"the store")
        before = {path.name: path.read_bytes() for path in self.store.iterdir() if path.name != settings.FILE}
        chosen = self.saved()
        code, out, _err = self.run_local("remove")
        self.assertEqual(code, 0)
        self.assertIn("The login entry was removed.", out)
        self.assertIn("The service was stopped.", out)
        self.assertIn(f"Your store was not touched: {self.store} still holds", out)
        self.assertIn("Chronicle never deletes a store.", out)
        self.assertFalse(self.entry.installed())
        self.assertFalse(self.service.up)
        self.assertEqual({path.name: path.read_bytes() for path in self.store.iterdir() if path.name != settings.FILE},
                         before)
        # The settings keep every choice, and gain the mark that switches the hooks and tools off (RemovedTests).
        self.assertEqual(self.saved(), {**chosen, settings.LOCAL: {**chosen[settings.LOCAL], "removed": True}})

    def test_remove_stops_a_service_that_no_login_entry_keeps(self):
        self.run_local("setup")                                           # no login entry: started as its own process
        self.assertTrue(self.service.up)
        _code, out, _err = self.run_local("remove")
        self.assertIn("There was no login entry to remove.", out)
        self.assertIn("The service was stopped.", out)
        self.assertFalse(self.service.up)
        self.assertEqual(self.service.stops, 1)

    def test_remove_with_nothing_there_says_so(self):
        code, out, _err = self.run_local("remove")
        self.assertEqual(code, 0)
        self.assertIn("There was no login entry to remove.", out)
        self.assertIn("The service was not running.", out)
        self.assertNotIn("switched off", out)                              # there was nothing to switch off
        self.assertFalse(self.store.exists())


class ProgramPathTests(LocalCase):
    """Where this computer's PATH does not find chronicle, as after the setup tool's install, which keeps Chronicle
    in a program folder of its own, a message names the program by its full path, so the line works as it is
    pasted. Where the PATH finds it, the line stays short (extras.program)."""

    PROGRAM = str(Path("/home/you/.chronicle/program/bin/chronicle"))

    def not_on_the_path(self, program=None):
        return mock.patch.multiple(extras, BARE=lambda: False, _own_command=lambda: Path(program or self.PROGRAM))

    def test_what_a_command_prints_and_what_it_refuses_with(self):
        with self.not_on_the_path():
            _code, out, _err = self.run_local("status")
            self.assertIn(f"To set it up: {self.PROGRAM} local setup\n", out)
            code, _out, err = self.run_local("start")
            self.assertEqual((code, err), (2, f"chronicle: this computer is not set up yet: run {self.PROGRAM} "
                                              "local setup\n"))
            _code, out, _err = self.run_local("setup", "--no-login-start")
            self.assertIn(f"when a tool connected to it needs it: {self.PROGRAM} local start.\n", out)
            _code, out, _err = self.run_local("stop")
            self.assertIn(f"It starts again with: {self.PROGRAM} local start.\n", out)
        self.run_local("start")                                             # and short where the PATH finds it
        _code, out, _err = self.run_local("stop")
        self.assertIn("It starts again with: chronicle local start.\n", out)

    def test_the_lines_cloud_setup_gives_name_it_too(self):
        elsewhere = self.home / "another store"
        with self.not_on_the_path():
            self.assertEqual(local.command_line(elsewhere, "cloud", "setup", "--host", "fly"),
                             extras.typed([self.PROGRAM, "cloud", "setup", "--host", "fly", "--store", str(elsewhere)]))
        self.assertEqual(local.command_line(elsewhere, "cloud", "setup"),
                         extras.typed(["chronicle", "cloud", "setup", "--store", str(elsewhere)]))

    def test_a_path_with_a_space_in_it_stays_one_word(self):
        program = str(Path("/Users/First Last/.chronicle/program/bin/chronicle"))
        with self.not_on_the_path(program):
            self.assertEqual(extras.program(), extras.typed([program]))
            self.assertNotEqual(extras.program(), program)                  # quoted for this computer's shell
            code, _out, err = self.run_local("start")
        self.assertIn(f"run {extras.typed([program])} local setup\n", err)

    def test_what_a_tool_and_a_hook_are_told(self):
        with self.not_on_the_path():
            self.assertEqual(bridge.not_set_up(),
                             f"Chronicle is not set up on this computer yet. Run: {self.PROGRAM} local setup, or "
                             f"{self.PROGRAM} cloud setup to connect to your Chronicle in the cloud")
            self.assertTrue(bridge.removed_tools().endswith(f"set it up again: {self.PROGRAM} local setup"))
            self.assertTrue(bridge.removed_cloud_tools().endswith(
                f"run this in your own terminal: {self.PROGRAM} cloud setup"))
        self.assertTrue(bridge.removed_tools().endswith("set it up again: chronicle local setup"))

    def test_the_page_for_a_link_that_does_not_work(self):
        with self.not_on_the_path():
            page = signin.refused_page()
        self.assertIn(f"<p>For a new one, run: <code>{self.PROGRAM} local open</code></p>", page)
        self.assertIn(f"run <code>{self.PROGRAM} local stop</code> and then <code>{self.PROGRAM} local start</code>.",
                      page)
        with mock.patch.object(signin, "program", lambda: '& "C:\\Users\\First Last\\chronicle.exe"'):
            page = signin.refused_page()                                    # PowerShell's line, safe in a page
        self.assertIn("<code>&amp; &quot;C:\\Users\\First Last\\chronicle.exe&quot; local open</code>", page)
        self.assertIn("<code>chronicle local open</code>", signin.refused_page())

    def test_what_the_settings_say(self):
        with self.not_on_the_path():
            self.assertEqual(config.switched_off_words(), f"switched off with {self.PROGRAM} provider none, which "
                             "wins over the CHRONICLE_PROVIDER the environment sets")
            with self.assertRaises(config.ConfigError) as refused:
                config.load({"CHRONICLE_STORE_PATH": str(self.store)})
            self.assertTrue(str(refused.exception).endswith(f"generate one with: {self.PROGRAM} token"))
        with self.assertRaises(config.ConfigError) as refused:
            config.load({"CHRONICLE_STORE_PATH": str(self.store)})
        self.assertTrue(str(refused.exception).endswith("generate one with: chronicle token"))


class RemovedTests(LocalCase):
    """remove leaves a mark in the store folder's settings. Until setup is run again, Chronicle's hooks and tools do
    nothing and never start the service (test_bridge.py has that side). start and open still run it."""

    def test_remove_leaves_the_mark_says_so_and_keeps_every_choice(self):
        self.run_local("setup", "--port", "24800", "--backups", "manual")
        chosen = self.saved()[settings.LOCAL]
        self.assertFalse(local.is_removed(self.store))
        code, out, _err = self.run_local("remove")
        self.assertEqual(code, 0)
        self.assertTrue(local.is_removed(self.store))
        self.assertEqual(self.saved()[settings.LOCAL], {**chosen, "removed": True})
        self.assertIn("Chronicle is switched off on this computer until it is set up again (chronicle local setup): "
                      "its hooks and tools do nothing and never start it, even where they are still connected.", out)
        self.assertIn("chronicle local start and chronicle local open still run it, to look at the journal.", out)

    def test_the_mark_is_there_before_anything_is_stopped(self):
        self.entry = FakeEntry(self.service)
        self.run_local("setup")
        seen = []
        taken_away, stop = self.entry.remove, local._stop

        def remove():
            seen.append(("entry", local.is_removed(self.store)))
            return taken_away()

        def stopping(store):
            seen.append(("service", local.is_removed(self.store)))
            return stop(store)

        self.entry.remove = remove
        with mock.patch.object(local, "_stop", stopping):
            self.run_local("remove")
        self.assertEqual(seen[0], ("entry", True))                         # a hook in between starts nothing again
        self.assertTrue(all(marked for _what, marked in seen))

    def test_status_says_so_and_setup_again_takes_the_mark_away(self):
        self.run_local("setup")
        self.run_local("remove")
        code, out, _err = self.run_local("status")
        self.assertEqual(code, 1)                                         # and it is not running
        self.assertRegex(out, r"(?m)^  Removed +yes: its hooks and tools do nothing until it is set up again$")
        code, out, _err = self.run_local("setup")
        self.assertEqual(code, 0)
        self.assertFalse(local.is_removed(self.store))
        self.assertNotIn("removed", self.saved()[settings.LOCAL])
        self.assertNotIn("Removed", out)
        self.assertNotIn("Removed", self.run_local("status")[1])

    def test_start_and_open_run_it_and_leave_the_mark(self):
        self.run_local("setup")
        self.run_local("remove")
        self.assertEqual(self.run_local("start")[0], 0)
        self.assertTrue(self.service.up)
        self.assertTrue(local.is_removed(self.store))
        self.run_local("stop")
        with mock.patch.object(local, "BROWSER", lambda link, store: True):
            self.assertEqual(self.run_local("open")[0], 0)
        self.assertTrue(self.service.up)                                   # open started it, to show the journal
        self.assertTrue(local.is_removed(self.store))

    def test_remove_again_keeps_the_mark(self):
        self.run_local("setup")
        self.run_local("remove")
        code, out, _err = self.run_local("remove")
        self.assertEqual(code, 0)
        self.assertTrue(local.is_removed(self.store))
        self.assertIn("switched off", out)


class OpenTests(LocalCase):
    def setUp(self):
        super().setUp()
        self.handed: list[tuple[str, Path]] = []
        self.tries = 0
        self.browser_works = True
        patcher = mock.patch.object(local, "BROWSER", self.browse)
        patcher.start()
        self.addCleanup(patcher.stop)

    def browse(self, link, store):
        self.tries += 1
        if self.browser_works:
            self.handed.append((link, Path(store)))
        return self.browser_works

    def link(self, number=1, page="journal"):
        return f"http://127.0.0.1:{local.DEFAULT_PORT}/local/enter?code=one-time-code-{number}-for-{page}"

    def test_it_opens_the_journal_signed_in_and_the_token_goes_nowhere(self):
        self.run_local("setup")
        code, out, err = self.run_local("open")
        self.assertEqual(code, 0)
        self.assertEqual(self.handed, [(self.link(), self.store)])        # the browser gets the link, and only it does
        self.assertEqual(out, f"Opening the journal in your browser, signed in: http://127.0.0.1:{local.DEFAULT_PORT}"
                              "/journal.md\n"
                              "That browser stays signed in for 12 hours, or until the service stops, and only for "
                              "the pages that read: the journal and the store. It was never given the token.\n")
        self.assertNotIn("one-time-code", out + err)                      # the link is not put on the screen
        self.assertNotIn(self.token(), out + err + self.handed[0][0])     # and the token is in neither
        self.assertIn((local.DEFAULT_PORT, "/local/sign-in?page=journal"), self.service.asked)

    def test_the_store_pages(self):
        self.run_local("setup")
        _code, out, _err = self.run_local("open", "store")
        self.assertEqual(self.handed, [(self.link(page="store"), self.store)])
        self.assertIn(f"Opening the store pages in your browser, signed in: http://127.0.0.1:{local.DEFAULT_PORT}"
                      "/store\n", out)

    def test_the_board_is_called_the_board_and_front_still_opens_it(self):
        """The open front command once said it was opening the store pages. The board is its name now; front, its older
        name, still opens it."""
        self.run_local("setup")
        _code, out, _err = self.run_local("open", "board")
        _code, older, _err = self.run_local("open", "front")
        self.assertEqual(self.handed, [(self.link(1, page="board"), self.store), (self.link(2, page="front"), self.store)])
        for said in (out, older):
            self.assertIn(f"Opening the board in your browser, signed in: http://127.0.0.1:{local.DEFAULT_PORT}/\n", said)
            self.assertNotIn("the store pages", said)

    def test_each_open_gets_a_link_of_its_own(self):
        self.run_local("setup")
        self.run_local("open")
        self.run_local("open")
        self.assertEqual([link for link, _store in self.handed], [self.link(1), self.link(2)])

    def test_without_a_browser_it_gives_the_link_to_paste(self):
        self.run_local("setup")
        code, out, err = self.run_local("open", "--no-browser")
        self.assertEqual((code, self.tries), (0, 0))                      # no browser was even tried
        self.assertEqual(out, "To open the journal signed in, open this link in a browser on this computer. It works "
                              f"once, and for 60 seconds:\n{self.link()}\n"
                              "That browser then stays signed in for 12 hours, or until the service stops, and only "
                              "for the pages that read. The token is not in the link.\n")
        self.assertNotIn(self.token(), out + err)

    def test_where_no_browser_could_be_opened_it_says_so_and_gives_the_link(self):
        self.run_local("setup")
        self.browser_works = False
        code, out, _err = self.run_local("open", "store")
        self.assertEqual((code, self.tries), (0, 1))
        self.assertTrue(out.startswith("No browser could be opened from here.\nTo open the store pages signed in, "),
                        out)
        self.assertIn(f"\n{self.link(page='store')}\n", out)

    def test_a_token_in_the_keychain_signs_in_the_same_way(self):
        self.run_local("setup", "--token-store", "keychain")
        token = self.chain.saved[(keychain.SERVICE, local.TOKEN_NAME)]
        code, out, err = self.run_local("open")
        self.assertEqual((code, self.handed), (0, [(self.link(), self.store)]))
        self.assertNotIn(token, out + err)

    def test_a_service_from_before_sign_in_links_is_said_with_what_to_do(self):
        self.run_local("setup")
        self.service.signs_in = False
        code, out, err = self.run_local("open")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("the running service made no sign-in link. It was most likely started by an older Chronicle "
                      "than this one. Run chronicle local stop, then chronicle local start, and try again", err)
        self.assertEqual(self.tries, 0)

    def test_a_service_that_is_down_is_started_first(self):
        self.run_local("setup")
        self.service.up = False
        code, _out, _err = self.run_local("open")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.service.spawned), 2)
        self.assertTrue(self.service.up)
        self.assertEqual(len(self.handed), 1)

    def test_nothing_is_asked_for_or_opened_when_the_page_cannot_be_served(self):
        code, _out, err = self.run_local("open")
        self.assertEqual(code, 2)
        self.assertIn("this computer is not set up yet: run chronicle local setup", err)
        self.run_local("setup")
        self.service.up, self.service.comes_up = False, False
        code, _out, err = self.run_local("open")
        self.assertEqual(code, 2)
        self.assertIn("the service is not running and did not start", err)
        self.service.other = True
        code, _out, err = self.run_local("open")
        self.assertEqual(code, 2)
        self.assertIn(f"something else answers on port {local.DEFAULT_PORT}", err)
        self.assertEqual((self.tries, self.service.links), (0, 0))        # no link was made, and no browser tried

    def test_the_token_can_no_longer_be_put_on_the_clipboard(self):
        self.run_local("setup")
        with self.assertRaises(SystemExit):                               # the option went with the need for it
            self.run_local("open", "--no-clipboard")
        self.assertFalse(hasattr(local, "CLIPBOARD"))


class FakeShlwapi:
    """Stands in for the part of Windows that says which program opens web addresses."""

    def __init__(self, program):
        self.program = program
        self.asked: list[tuple] = []

    def AssocQueryStringW(self, flags, what, of, verb, found, size):       # noqa: N802 - the name Windows gives it
        self.asked.append((flags, what, of, verb))
        if self.program is None:
            return -2147023741                                             # nothing is set to open them
        found.value = self.program
        return 0


class HandOverTests(unittest.TestCase):
    """How a sign-in link reaches the browser on each kind of computer. Every program a real hand-over would run
    is a stand-in here: nothing opens, and the only file written is in a temporary store folder."""

    LINK = "http://127.0.0.1:24766/local/enter?code=" + "c0de" * 10 + "&made=up"

    def setUp(self):
        self.store = Path(tempfile.mkdtemp(prefix="chronicle-store-"))
        self.file = self.store / local.SIGN_IN_FILE
        self.ran: list[list[str]] = []                   # every command line anything was run with
        self.mac_browser = "/Applications/Some Browser.app"      # None: the Mac cannot tell
        self.failing: list[list[str]] = []               # the command lines that fail on the Mac
        self.windows_browser = r"C:\Program Files\Some Browser\browser.exe"
        self.starts = True                               # whether Windows can start that program
        self.started: list[str] = []                     # what Windows was asked to open by itself
        self.startfile_works = True
        self.web: list[str] = []                         # what Python's own browser opener was given
        self.web_answer: object = True

    def run_command(self, argv, **options):
        self.ran.append(list(argv))
        if argv[0].endswith("osascript"):
            return mock.Mock(returncode=0 if self.mac_browser else 1, stdout=f"{self.mac_browser or ''}\n")
        return mock.Mock(returncode=1 if list(argv) in self.failing else 0)

    def start_program(self, argv, **options):
        self.ran.append(list(argv))
        if not self.starts:
            raise OSError("cannot be started")
        return mock.Mock()

    def startfile(self, path):
        if not self.startfile_works:
            raise OSError("nothing opens this")
        self.started.append(path)

    def web_open(self, url):
        self.web.append(url)
        if isinstance(self.web_answer, Exception):
            raise self.web_answer
        return self.web_answer

    def hand_over(self, kind, link=LINK):
        shlwapi = FakeShlwapi(self.windows_browser)
        with mock.patch.object(local, "_kind_of_computer", lambda: kind), \
                mock.patch.object(subprocess, "run", self.run_command), \
                mock.patch.object(subprocess, "Popen", self.start_program), \
                mock.patch.object(os, "startfile", self.startfile, create=True), \
                mock.patch.object(ctypes, "windll", types.SimpleNamespace(shlwapi=shlwapi), create=True), \
                mock.patch("webbrowser.open", self.web_open):
            return local._in_browser(link, self.store)

    def assert_the_link_is_on_no_command_line(self):
        for argv in self.ran:
            self.assertNotIn("code=", " ".join(argv))
        for path in self.started:
            self.assertNotIn("code=", path)

    def test_on_a_mac_the_link_goes_in_a_file_only_its_owner_can_read(self):
        self.assertIs(self.hand_over("mac"), True)
        self.assertTrue(owner_only(self.file))                            # by its mode, or on Windows its own list
        page = self.file.read_text(encoding="utf-8")
        there = self.LINK.replace("&", "&amp;")                           # written as a page writes an address
        self.assertIn(f'<meta http-equiv="refresh" content="0; url={there}">', page)
        self.assertIn(f'<a href="{there}">Continue</a>', page)            # for a browser that does not go on by itself
        self.assertEqual(self.ran[-1], ["/usr/bin/open", "-a", "/Applications/Some Browser.app", str(self.file)])
        self.assertEqual(self.ran[0][:3], ["/usr/bin/osascript", "-l", "JavaScript"])
        self.assert_the_link_is_on_no_command_line()
        self.assertEqual(self.web, [])                                    # the address was handed to nothing
        self.assertEqual(sorted(path.name for path in self.store.iterdir()), [local.SIGN_IN_FILE])   # no stray file

    def test_the_file_has_the_look_of_every_page_before_sign_in(self):
        """The file is a page like the service's own sign-in pages: the one style sheet, a policy, the wordmark and
        the foot. A file opened in a browser is no page of the service, so its pictures are carried in it, and its
        policy, in the page itself, lets in that style sheet and those pictures and nothing else."""
        self.assertIs(self.hand_over("windows"), True)
        page = self.file.read_text(encoding="utf-8")
        found = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', page)
        self.assertIsNotNone(found, "no policy in the page")
        rules = dict(rule.strip().split(" ", 1) for rule in found.group(1).replace("&#x27;", "'").split(";"))
        self.assertEqual(rules, {"default-src": "'none'", "style-src": look.STYLE_SRC, "img-src": "data:",
                                 "base-uri": "'none'", "form-action": "'none'"})          # no font, no script, no fetch
        self.assertLess(found.start(), page.index("<style>"))            # in force before the style sheet is read
        self.assertIn(f"<style>{look.STYLE}</style>", page)              # the very style sheet its hash names
        pictures = dict(re.findall(r'<img src="data:image/svg\+xml;base64,([^"]+)" alt="([^"]*)"', page))
        wordmark = (look.STATIC_DIR / "brand" / "chronicle-wordmark.svg").read_bytes()
        self.assertIn(base64.b64encode(wordmark).decode(), pictures)                 # the wordmark, whole
        self.assertEqual(pictures[base64.b64encode(wordmark).decode()], "Chronicle")
        self.assertIn('<header class="site"><span class="brand">', page)
        self.assertIn('<footer class="site-foot">', page)
        there = self.LINK.replace("&", "&amp;")
        for address in re.findall(r'(?:src|href)="([^"]+)"', page):       # nothing a browser would fetch
            self.assertTrue(address.startswith("data:image/svg+xml;base64,") or address in (there, look.PARSICA),
                            address[:40])
        self.assertIn(f'<a href="{there}">Continue</a>', page)
        self.assertTrue(owner_only(self.file))                            # still its owner's alone

    def test_a_mac_that_cannot_name_its_browser_opens_the_file_its_own_way(self):
        self.mac_browser = None
        self.assertIs(self.hand_over("mac"), True)
        self.assertEqual(self.ran[-1], ["/usr/bin/open", str(self.file)])
        for answer in ("not a program", "relative/Browser.app"):          # an answer that is no program's path
            with self.subTest(answer=answer):
                self.mac_browser = answer
                self.ran.clear()
                self.assertIs(self.hand_over("mac"), True)
                self.assertEqual(self.ran[1:], [["/usr/bin/open", str(self.file)]])

    def test_a_named_browser_that_does_not_open_it_gives_way_to_the_macs_own_way(self):
        self.failing = [["/usr/bin/open", "-a", self.mac_browser, str(self.file)]]
        self.assertIs(self.hand_over("mac"), True)
        self.assertEqual(self.ran[-2:], [["/usr/bin/open", "-a", self.mac_browser, str(self.file)],
                                         ["/usr/bin/open", str(self.file)]])

    def test_where_nothing_opens_the_file_it_is_not_left_behind(self):
        self.failing = [["/usr/bin/open", "-a", self.mac_browser, str(self.file)], ["/usr/bin/open", str(self.file)]]
        self.assertIs(self.hand_over("mac"), False)
        self.assertFalse(self.file.exists())
        self.startfile_works, self.windows_browser = False, None
        self.assertIs(self.hand_over("windows"), False)
        self.assertFalse(self.file.exists())

    def test_on_windows_the_browser_is_given_the_files_place(self):
        self.assertIs(self.hand_over("windows"), True)
        self.assertIn(self.LINK.replace("&", "&amp;"), self.file.read_text(encoding="utf-8"))
        self.assertEqual(self.ran, [[self.windows_browser, self.file.as_uri()]])
        self.assertEqual(self.started, [])
        self.assert_the_link_is_on_no_command_line()
        self.assertEqual(self.web, [])

    def test_windows_opens_the_file_its_own_way_when_the_browser_cannot_be_named_or_started(self):
        self.windows_browser = None
        self.assertIs(self.hand_over("windows"), True)
        self.assertEqual((self.ran, self.started), ([], [str(self.file)]))
        self.windows_browser, self.starts = r"C:\Apps\browser.exe", False
        self.assertIs(self.hand_over("windows"), True)
        self.assertEqual(self.started, [str(self.file)] * 2)
        self.windows_browser, self.starts = r"C:\Apps\not-a-program.txt", True        # an answer that is no program
        self.ran.clear()
        self.assertIs(self.hand_over("windows"), True)
        self.assertEqual((self.ran, len(self.started)), ([], 3))
        self.assert_the_link_is_on_no_command_line()

    def test_windows_is_asked_what_opens_web_addresses(self):
        shlwapi = FakeShlwapi(r"C:\Apps\browser.exe")
        with mock.patch.object(ctypes, "windll", types.SimpleNamespace(shlwapi=shlwapi), create=True):
            self.assertEqual(local._windows_browser(), r"C:\Apps\browser.exe")
        self.assertEqual(shlwapi.asked, [(0, 2, "http", "open")])
        found = local._windows_browser()                                  # this computer's own answer
        if os.name == "nt":
            self.assertTrue(found is None or found.lower().endswith(".exe"), found)
        else:
            self.assertIsNone(found)                                      # no Windows here: it cannot be told

    def test_elsewhere_the_link_is_the_address_and_no_file_is_written(self):
        self.assertIs(self.hand_over("other"), True)
        self.assertEqual(self.web, [self.LINK])
        self.assertEqual((self.ran, list(self.store.iterdir())), ([], []))
        self.web_answer = False                                           # no browser could be opened
        self.assertIs(self.hand_over("other"), False)
        self.web_answer = RuntimeError("no browser")
        self.assertIs(self.hand_over("other"), False)

    def test_a_new_link_takes_the_place_of_the_one_before(self):
        self.hand_over("mac", "http://127.0.0.1:24766/local/enter?code=the-first")
        self.hand_over("mac", "http://127.0.0.1:24766/local/enter?code=the-second")
        page = self.file.read_text(encoding="utf-8")
        self.assertIn("code=the-second", page)
        self.assertNotIn("the-first", page)

    def test_a_file_that_cannot_be_written_is_said_and_no_browser_is_asked(self):
        self.store = self.store / "not-there"
        with self.assertRaises(local.LocalError) as refused:
            self.hand_over("mac")
        self.assertIn(f"{self.store / local.SIGN_IN_FILE} cannot be written", str(refused.exception))
        self.assertNotIn("code=", str(refused.exception))
        self.assertEqual((self.ran, self.web), ([], []))

    def test_each_kind_of_computer(self):
        for platform, name, kind in (("darwin", "posix", "mac"), ("win32", "nt", "windows"), ("linux", "posix", "other"),
                                     ("freebsd14", "posix", "other")):
            with self.subTest(platform=platform), mock.patch("sys.platform", platform), mock.patch("os.name", name):
                self.assertEqual(local._kind_of_computer(), kind)

    def test_a_test_opens_no_browser(self):
        self.assertIs(local.BROWSER(self.LINK, self.store), False)        # the stand-in tests/helpers.py puts in place
        self.assertEqual(list(self.store.iterdir()), [])


class RunTests(LocalCase):
    def test_a_service_that_cannot_start_says_why_in_its_log(self):
        self.run_local("setup")
        self.service.up = False
        with mock.patch("uvicorn.Server") as server:
            code, _out, err = self.run_local("run", CHRONICLE_TIMEZONE="Mars/Olympus")
        self.assertEqual(code, 2)
        self.assertIn("CHRONICLE_TIMEZONE must be an IANA time zone", err)            # on the screen, in the foreground
        server.assert_not_called()
        said = local.last_log_line(self.store)                                        # and in the log, for the rest
        self.assertIn("the service could not start: CHRONICLE_TIMEZONE must be an IANA time zone", said)
        self.assertNotIn(self.token(), (self.store / local.LOG_FILE).read_text(encoding="utf-8"))

    def test_a_failure_nobody_foresaw_is_in_the_log_too(self):
        self.run_local("setup")
        self.service.up = False
        with mock.patch("uvicorn.Server", side_effect=RuntimeError("something nobody foresaw")):
            with self.assertRaises(RuntimeError):
                self.run_local("run")
        log = (self.store / local.LOG_FILE).read_text(encoding="utf-8")
        self.assertIn("the service could not start", log)
        self.assertIn("RuntimeError: something nobody foresaw", log)

    def test_setup_and_start_pass_on_what_the_log_says(self):
        self.run_local("setup")
        (self.store / local.LOG_FILE).write_text("an earlier line\n2027-03-09 ERROR the service could not start: the "
                                                 f"reason, with {self.token()} in it\n\n", encoding="utf-8")
        self.service.up, self.service.comes_up = False, False
        code, out, _err = self.run_local("setup")
        self.assertEqual(code, 1)
        self.assertIn("The log ends: 2027-03-09 ERROR the service could not start: the reason, with [the token] in it", out)
        code, _out, err = self.run_local("start")
        self.assertEqual(code, 2)
        self.assertIn("The log ends: 2027-03-09 ERROR the service could not start: the reason", err)
        self.assertNotIn(self.token(), out + err)                                     # never the token, whatever the log held

    def test_a_service_that_ended_at_once_is_not_waited_for(self):
        self.run_local("setup")
        self.service.up, self.service.comes_up = False, False
        ended = mock.Mock()
        ended.poll.return_value = 2                                                   # the process has already ended
        began = time.monotonic()
        with mock.patch.object(local, "spawn", return_value=ended), mock.patch.object(local, "START_SECONDS", 60.0):
            code, _out, err = self.run_local("start")                                 # would take a minute otherwise
        self.assertEqual(code, 2)
        self.assertIn("did not answer", err)
        self.assertLess(time.monotonic() - began, 10)

    def test_a_sign_in_file_left_from_before_is_gone_when_the_service_starts(self):
        self.run_local("setup")
        self.service.up = False
        left = self.store / local.SIGN_IN_FILE
        left.write_text("a link an ended service made", encoding="utf-8")
        with mock.patch("uvicorn.Server"), mock.patch.object(local, "_log_to"):
            code, _out, _err = self.run_local("run")
        self.assertEqual(code, 0)
        self.assertFalse(left.exists())

    def test_before_setup_it_refuses(self):
        code, _out, err = self.run_local("run")
        self.assertEqual(code, 2)
        self.assertIn("this computer is not set up yet: run chronicle local setup", err)

    def test_a_second_copy_ends_at_once_with_status_zero(self):
        self.run_local("setup")
        with mock.patch("uvicorn.Server") as server:
            code, out, _err = self.run_local("run")
        self.assertEqual(code, 0)                                         # so the system does not start it again
        self.assertIn("already running on this computer", out)
        server.assert_not_called()

    def test_it_serves_this_computer_only_with_the_one_token(self):
        self.run_local("setup")
        self.service.up = False
        with mock.patch("uvicorn.Server") as server, mock.patch.object(local, "_log_to"):
            code, _out, _err = self.run_local("run", CHRONICLE_TOKENS="another-token-" + "z" * 30,
                                              CHRONICLE_HOST="chronicle.example.com")
        self.assertEqual(code, 0)
        [call] = server.call_args_list
        uvicorn_config = call.args[0]
        self.assertEqual((uvicorn_config.host, uvicorn_config.port), ("127.0.0.1", local.DEFAULT_PORT))
        config = uvicorn_config.app.state.config
        self.assertEqual(config.tokens, (self.token(),))                  # the local token, and no other
        self.assertIsNone(config.host)                                    # no public name, so no OAuth door
        self.assertEqual(config.store_path, self.store)
        server.return_value.run.assert_called_once_with()
        client = TestClient(uvicorn_config.app, base_url=f"http://127.0.0.1:{local.DEFAULT_PORT}")
        made = client.post("/local/sign-in", headers={"Authorization": f"Bearer {self.token()}"}).json()
        entered = client.get(made["path"])                                # the cookie is named after this port
        self.assertIn(f"chronicle_local_{local.DEFAULT_PORT}=", entered.headers["set-cookie"])


class LaunchAgentTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.ran: list[list[str]] = []
        self.answers: dict[str, tuple[int, str]] = {"print": (113, "Could not find service")}
        self.still_loaded = 0
        for patcher in (mock.patch.object(autostart, "RUN", self.system), mock.patch.object(autostart, "UNLOAD_WAIT", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.entry = autostart.LaunchAgent(self.home, 501)
        self.command = ["/opt/py thon/bin/python3", "-m", "parsica_chronicle", "local", "run", "--store", "/Users/sam/.chronicle"]

    def system(self, argv):
        self.ran.append(list(argv))
        if argv[1] == "print" and self.still_loaded:                     # the system has not let go yet
            self.still_loaded -= 1
            return 0, "state = running"
        return self.answers.get(argv[1], (0, ""))

    def test_the_agent_is_written_and_loaded(self):
        with mock.patch("shutil.which", return_value="/bin/launchctl"):
            self.assertIsNone(self.entry.unavailable())
        self.assertFalse(self.entry.installed())
        self.entry.install(self.command)
        path = self.home / "Library" / "LaunchAgents" / "parsica.chronicle.plist"
        written = plistlib.loads(path.read_bytes())
        self.assertEqual(written, {"Label": "parsica.chronicle", "ProgramArguments": self.command, "RunAtLoad": True,
                                   "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30,
                                   "ProcessType": "Background"})
        self.assertEqual(self.ran, [["launchctl", "bootout", "gui/501/parsica.chronicle"],
                                    ["launchctl", "bootstrap", "gui/501", str(path)]])
        self.assertTrue(self.entry.installed())

    def test_a_load_that_fails_is_tried_again_and_then_said(self):
        self.answers["bootstrap"] = (5, "Bootstrap failed: 5: Input/output error")
        with mock.patch.object(autostart, "LOAD_WAIT", 0), self.assertRaises(autostart.AutostartError) as caught:
            self.entry.install(self.command)
        self.assertIn("launchctl could not load", str(caught.exception))
        self.assertIn("Input/output error", str(caught.exception))
        self.assertEqual([argv[1] for argv in self.ran].count("bootstrap"), autostart.LOAD_TRIES)

    def test_a_load_that_works_the_second_time_is_enough(self):
        tries = iter([(5, "Bootstrap failed: 5: Input/output error"), (0, "")])

        def system(argv):
            self.ran.append(list(argv))
            return next(tries) if argv[1] == "bootstrap" else (0, "")

        with mock.patch.object(autostart, "RUN", system), mock.patch.object(autostart, "LOAD_WAIT", 0):
            self.entry.install(self.command)
        self.assertEqual([argv[1] for argv in self.ran], ["bootout", "bootstrap", "bootstrap"])

    def test_start_and_remove(self):
        self.entry.install(self.command)
        self.ran.clear()
        self.assertTrue(self.entry.start())
        self.assertTrue(self.entry.remove())
        self.assertEqual(self.ran, [["launchctl", "kickstart", "gui/501/parsica.chronicle"],
                                    ["launchctl", "bootout", "gui/501/parsica.chronicle"],
                                    ["launchctl", "print", "gui/501/parsica.chronicle"]])
        self.assertFalse(self.entry.installed())
        self.assertFalse(self.entry.remove())                             # nothing left to take away

    def test_remove_waits_until_the_system_has_let_the_agent_go(self):
        self.entry.install(self.command)
        self.ran.clear()
        self.still_loaded = 3                                             # launchctl answers before it has finished
        self.assertTrue(self.entry.remove())
        self.assertEqual([argv[1] for argv in self.ran], ["bootout", "print", "print", "print", "print"])
        self.assertFalse(self.entry.loaded())
        self.assertFalse(self.entry.installed())

    def test_remove_does_not_wait_for_ever(self):
        self.entry.install(self.command)
        self.still_loaded = 10 ** 9
        with mock.patch.object(autostart, "UNLOAD_SECONDS", 0.05):
            self.assertTrue(self.entry.remove())                          # the entry is taken away all the same
        self.assertFalse(self.entry.installed())

    def test_without_launchctl_it_cannot_be_used(self):
        with mock.patch("shutil.which", return_value=None):
            self.assertEqual(self.entry.unavailable(), "launchctl is not on this computer")


class SystemdTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.ran: list[list[str]] = []
        self.status = 0
        patcher = mock.patch.object(autostart, "RUN", self.system)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.entry = autostart.SystemdUser(self.home)

    def system(self, argv):
        self.ran.append(list(argv))
        return self.status, ""

    def test_with_no_user_session_it_cannot_be_used(self):
        self.status = 1
        self.assertEqual(self.entry.unavailable(), "this computer has no systemd user session")
        self.assertEqual(self.ran, [["systemctl", "--user", "show-environment"]])
        self.status = 0
        self.assertIsNone(self.entry.unavailable())

    def test_the_unit_is_written_and_enabled(self):
        self.entry.install(["/home/sam/my venv/bin/python", "-m", "parsica_chronicle", "local", "run", "--store",
                            '/home/sam/100% "mine" $HOME/.chronicle'])
        path = self.home / ".config" / "systemd" / "user" / "parsica-chronicle.service"
        unit = path.read_text(encoding="utf-8")
        self.assertIn('ExecStart="/home/sam/my venv/bin/python" "-m" "parsica_chronicle" "local" "run" "--store" '
                      '"/home/sam/100%% \\"mine\\" $$HOME/.chronicle"\n', unit)       # each word whole, as typed
        self.assertIn("Restart=on-failure\n", unit)                       # not started again after a stop it was asked for
        self.assertIn("RestartSec=30\n", unit)
        self.assertIn("WantedBy=default.target\n", unit)
        self.assertEqual(self.ran, [["systemctl", "--user", "daemon-reload"],
                                    ["systemctl", "--user", "enable", "--now", "parsica-chronicle.service"]])

    def test_the_config_folder_can_be_elsewhere(self):
        elsewhere = self.home / "xdg"
        entry = autostart.SystemdUser(self.home, str(elsewhere))
        entry.install(["python", "-m", "parsica_chronicle"])
        self.assertTrue((elsewhere / "systemd" / "user" / "parsica-chronicle.service").exists())

    def test_an_enable_that_fails_is_said(self):
        self.status = 1
        with self.assertRaises(autostart.AutostartError) as caught:
            self.entry.install(["python"])
        self.assertIn("systemctl could not enable parsica-chronicle.service", str(caught.exception))

    def test_start_and_remove(self):
        self.entry.install(["python"])
        self.ran.clear()
        self.assertTrue(self.entry.start())
        self.assertTrue(self.entry.remove())
        self.assertEqual(self.ran, [["systemctl", "--user", "start", "parsica-chronicle.service"],
                                    ["systemctl", "--user", "disable", "--now", "parsica-chronicle.service"],
                                    ["systemctl", "--user", "daemon-reload"]])
        self.assertFalse(self.entry.installed())
        self.assertFalse(self.entry.remove())


class WindowsTests(unittest.TestCase):
    def setUp(self):
        self.registry = MemoryRegistry()
        patcher = mock.patch.object(autostart, "REGISTRY", self.registry)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.entry = autostart.WindowsRun()

    def test_the_startup_entry_is_one_value_holding_the_command(self):
        self.assertIsNone(self.entry.unavailable())
        self.assertFalse(self.entry.installed())
        self.entry.install([r"C:\Program Files\Python313\pythonw.exe", "-m", "parsica_chronicle", "local", "run",
                            "--store", r"C:\Users\sam\.chronicle"])
        self.assertEqual(self.registry.values, {"ParsicaChronicle": r'"C:\Program Files\Python313\pythonw.exe" -m '
                                                                    r"parsica_chronicle local run --store "
                                                                    r"C:\Users\sam\.chronicle"})
        self.assertTrue(self.entry.installed())
        self.assertFalse(self.entry.keeps_it_up)                          # Windows starts it at login and no more
        self.assertFalse(self.entry.start())

    def test_remove(self):
        self.entry.install(["pythonw.exe"])
        self.assertTrue(self.entry.remove())
        self.assertEqual(self.registry.values, {})
        self.assertFalse(self.entry.remove())


class FakeWinreg:
    """Stands in for Windows' winreg module: keys by path, each a dict of values. A key that is not there cannot
    be opened, as on Windows; it has to be created."""

    HKEY_CURRENT_USER, KEY_SET_VALUE, KEY_QUERY_VALUE, REG_SZ = "HKCU", 2, 1, 1

    class Key:
        def __init__(self, values):
            self.values = values

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def __init__(self):
        self.keys: dict[str, dict[str, str]] = {}

    def OpenKey(self, root, path, reserved, access):      # noqa: N802 - the names are winreg's own
        if path not in self.keys:
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return self.Key(self.keys[path])

    def CreateKeyEx(self, root, path, reserved, access):  # noqa: N802
        return self.Key(self.keys.setdefault(path, {}))

    def SetValueEx(self, key, name, reserved, kind, value):   # noqa: N802
        key.values[name] = value

    def QueryValueEx(self, key, name):                    # noqa: N802
        if name not in key.values:
            raise FileNotFoundError(2, "The system cannot find the file specified")
        return key.values[name], self.REG_SZ

    def DeleteValue(self, key, name):                     # noqa: N802
        del key.values[name]


class WindowsRegistryTests(unittest.TestCase):
    """The real registry code, over a stand-in for winreg."""

    def setUp(self):
        self.winreg = FakeWinreg()
        for patcher in (mock.patch.dict(sys.modules, {"winreg": self.winreg}),
                        mock.patch.object(autostart, "REGISTRY", None)):          # the real class, not the dict
            patcher.start()
            self.addCleanup(patcher.stop)
        self.entry = autostart.WindowsRun()

    def test_an_account_that_never_had_a_startup_entry_gets_its_key_made(self):
        self.assertEqual(self.winreg.keys, {})                            # no Run key at all, as on a new account
        self.assertFalse(self.entry.installed())                          # asking is not an error
        self.entry.install(["pythonw.exe", "-m", "parsica_chronicle", "local", "run"])
        self.assertEqual(self.winreg.keys, {autostart.RUN_KEY: {"ParsicaChronicle": "pythonw.exe -m parsica_chronicle "
                                                                                    "local run"}})
        self.assertTrue(self.entry.installed())

    def test_other_startup_entries_are_left_alone(self):
        self.winreg.keys[autostart.RUN_KEY] = {"SomethingElse": "its own command"}
        self.entry.install(["pythonw.exe"])
        self.assertTrue(self.entry.remove())
        self.assertEqual(self.winreg.keys, {autostart.RUN_KEY: {"SomethingElse": "its own command"}})
        self.assertFalse(self.entry.remove())


class EntryTests(unittest.TestCase):
    def test_each_kind_of_computer_gets_its_own(self):
        home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        with mock.patch("os.getuid", return_value=501, create=True):        # a Mac's, which Windows has none of
            self.assertIsInstance(autostart.entry("darwin", home), autostart.LaunchAgent)
        self.assertIsInstance(autostart.entry("linux", home), autostart.SystemdUser)
        self.assertIsInstance(autostart.entry("win32", home), autostart.WindowsRun)
        self.assertIsNone(autostart.entry("sunos5", home))

    def test_a_test_runs_no_system_command(self):
        self.assertEqual(autostart.RUN(["systemctl", "--user", "show-environment"])[0], 127)
        self.assertIsInstance(autostart.REGISTRY, MemoryRegistry)


class LogTests(unittest.TestCase):
    def test_the_log_is_its_owners_alone_and_so_is_each_one_a_rollover_starts(self):
        """The service's log can be read by its owner alone from its first moment, on every system, and so can
        each new one after a rollover (local.private_log): logging's own would make that one as any file is made."""
        folder = Path(tempfile.mkdtemp(prefix="chronicle-log-"))
        path = folder / local.LOG_FILE
        handler = local.private_log(path, most=200)
        self.addCleanup(handler.close)
        for n in range(30):
            handler.emit(logging.LogRecord("chronicle", logging.INFO, __file__, 1, f"line {n} of the log", None, None))
        before = path.with_name(local.LOG_FILE + ".1")
        self.assertTrue(before.exists())                                   # it has rolled over
        for each in (path, before):
            self.assertTrue(owner_only(each), each)


class ServiceTests(unittest.TestCase):
    """What the service itself does when local.py runs it: create_app with a LocalMode."""

    def setUp(self):
        self.stops = 0
        self.config = make_config()
        mode = LocalMode(hosts=local.HOSTS, stop=self.stop, port=24766)
        self.local = TestClient(create_app(self.config, local=mode), base_url="http://127.0.0.1:24766")
        self.server = TestClient(create_app(make_config()))
        self.auth = {"Authorization": f"Bearer {TOKEN}"}

    def stop(self):
        self.stops += 1

    def test_it_answers_to_this_computers_names_only(self):
        for host in ("127.0.0.1:24766", "localhost:24766", "LOCALHOST", "127.0.0.1"):
            with self.subTest(host=host):
                self.assertEqual(self.local.get("/health", headers={**self.auth, "Host": host}).status_code, 200)
        for host in ("evil.example:24766", "evil.example", "127.0.0.1.evil.example", "[::1]:24766", "0.0.0.0:24766",
                     ""):
            with self.subTest(host=host):
                refused = self.local.get("/health", headers={**self.auth, "Host": host})
                self.assertEqual((refused.status_code, refused.content), (403, b""))   # even with the token

    def test_every_route_refuses_another_name(self):
        for method, path in (("POST", "/mcp"), ("POST", "/hooks/start"), ("POST", "/hooks/turn"), ("POST", "/hooks/end"),
                             ("GET", "/journal.md"), ("GET", "/store"), ("POST", "/local/stop"),
                             ("POST", "/local/sign-in"), ("GET", "/local/enter?code=anything")):
            with self.subTest(path=path):
                refused = self.local.request(method, path, headers={**self.auth, "Host": "evil.example"})
                self.assertEqual(refused.status_code, 403)
        self.assertEqual(self.stops, 0)

    def test_a_service_that_is_not_local_takes_any_name_as_before(self):
        self.assertEqual(self.server.get("/health", headers={**self.auth, "Host": "chronicle.example.com"}).status_code, 200)

    def test_the_token_in_the_address_door_is_left_out(self):
        for path in (f"/t/{TOKEN}/health", f"/t/{TOKEN}/mcp", f"/t/{TOKEN}/hooks/turn"):
            with self.subTest(path=path):
                self.assertEqual(self.local.request("GET" if path.endswith("health") else "POST", path).status_code, 404)
        self.assertEqual(self.server.get(f"/t/{TOKEN}/health").status_code, 200)       # elsewhere it stays

    def test_stop_needs_the_token_in_a_header(self):
        self.assertEqual(self.local.post("/local/stop").status_code, 401)
        basic = base64.b64encode(f"anyone:{TOKEN}".encode()).decode()
        self.assertEqual(self.local.post("/local/stop", headers={"Authorization": f"Basic {basic}"}).status_code, 401)
        self.assertEqual(self.local.get("/local/stop", headers=self.auth).status_code, 405)
        self.assertEqual(self.stops, 0)
        stopped = self.local.post("/local/stop", headers=self.auth)
        self.assertEqual((stopped.status_code, stopped.json()), (202, {"stopping": True}))
        self.assertEqual(self.stops, 1)

    def test_only_a_local_service_can_be_stopped_this_way(self):
        self.assertEqual(self.server.post("/local/stop", headers=self.auth).status_code, 404)

    def test_health_says_which_it_is(self):
        here = self.local.get("/health", headers=self.auth).json()
        self.assertIs(here["local"], True)
        self.assertEqual(here["pid"], os.getpid())                        # which process, on one's own computer
        elsewhere = self.server.get("/health", headers=self.auth).json()
        self.assertIs(elsewhere["local"], False)
        self.assertNotIn("pid", elsewhere)

    def test_the_tools_work_the_same(self):
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
        self.assertEqual(self.local.post("/mcp", json=init, headers=self.auth).json()["result"]["serverInfo"]["name"],
                         "chronicle")
        listed = self.local.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=self.auth)
        self.assertEqual(len(listed.json()["result"]["tools"]), 11)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class RealServiceTests(unittest.TestCase):
    """The real commands and the real service, on this computer's loopback address. The service is a child process
    in a temporary store; no login entry is written, and the test stops it whatever happens."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.store = self.home / ".chronicle"
        self.port = free_port()
        self.children: list[subprocess.Popen] = []
        real_spawn = local.spawn

        def spawn(store):
            child = real_spawn(store)
            self.children.append(child)
            return child

        patcher = mock.patch.object(local, "spawn", spawn)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.end_children)

    def end_children(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()
            child.wait(10)

    def run_local(self, *argv):
        env = bare_env(HOME=str(self.home), USERPROFILE=str(self.home), PATH=os.environ.get("PATH", ""),
                       PYTHONPATH=os.environ.get("PYTHONPATH", ""))
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                mock.patch("sys.stdin.isatty", return_value=False):
            code = main(["local", *argv])
        return code, out.getvalue(), err.getvalue()

    def call(self, method, path, *, host=None, token=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if host:
            headers["Host"] = host
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
            reply = conn.getresponse()
            return reply.status, reply.read()
        finally:
            conn.close()

    def browse(self, path, cookie=None):
        """One request as a browser makes it: no token, and the cookie when there is one. Returns the status, the
        cookie the answer set, and the body."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path, headers={"Accept": "text/html", **({"Cookie": cookie} if cookie else {})})
            reply = conn.getresponse()
            return reply.status, reply.getheader("Set-Cookie") or "", reply.read().decode("utf-8")
        finally:
            conn.close()

    def test_a_browser_is_signed_in_with_a_link_that_works_once(self):
        code, out, err = self.run_local("setup", "--no-login-start", "--port", str(self.port))
        self.assertEqual(code, 0, out + err)
        token = (self.store / local.TOKEN_FILE).read_text(encoding="utf-8").strip()

        code, out, err = self.run_local("open", "--no-browser")
        self.assertEqual(code, 0, out + err)
        [path] = re.findall(rf"(?m)^http://127\.0\.0\.1:{self.port}(/local/enter\?code=[\w-]{{43}})$", out)
        self.assertNotIn(token, out + err)

        status, given, page = self.browse(path)
        self.assertEqual(status, 200)
        self.assertIn('content="0; url=/journal.md"', page)
        name, _, value = given.split(";")[0].partition("=")
        self.assertEqual(name, f"chronicle_local_{self.port}")            # named after the port this service is on
        self.assertIn("HttpOnly", given)
        self.assertIn("SameSite=strict", given)
        cookie = f"{name}={value}"

        status, _given, page = self.browse("/journal.md", cookie)
        self.assertEqual(status, 200)
        self.assertTrue(page.lstrip().lower().startswith("<!doctype html"))
        self.assertEqual(self.browse("/store", cookie)[0], 200)
        self.assertEqual(self.browse("/health", cookie)[0], 401)          # the cookie opens the pages that read, only
        self.assertEqual(self.browse("/journal.md")[0], 401)              # and nothing opens without it
        self.assertEqual(self.browse(path)[0], 403)                       # the link has been used

        code, out, _err = self.run_local("status")
        self.assertIn("  Browsers signed in   1 (chronicle local stop signs them out)\n", out)

        self.assertEqual(self.run_local("stop")[0], 0)
        self.assertEqual(self.run_local("start")[0], 0)
        self.assertEqual(self.browse("/journal.md", cookie)[0], 401)      # a stop signed that browser out
        self.assertRegex(self.run_local("status")[1], r"Browsers signed in +none\n")

        log = (self.store / local.LOG_FILE).read_text(encoding="utf-8")
        self.assertIn("a browser was signed in with a one-time link", log)
        for secret in (token, value, path.partition("code=")[2], "code="):
            self.assertNotIn(secret, log)                                 # the log holds none of them
        self.assertFalse((self.store / local.SIGN_IN_FILE).exists())      # and with no browser asked, no file was written

    def test_setup_serve_stop_start_and_remove(self):
        code, out, err = self.run_local("setup", "--no-login-start", "--port", str(self.port))
        self.assertEqual(code, 0, out + err)
        self.assertRegex(out, r"Running +yes")
        token = (self.store / local.TOKEN_FILE).read_text(encoding="utf-8").strip()
        self.assertNotIn(token, out + err)

        status, body = self.call("GET", "/health", token=token)
        self.assertEqual(status, 200)
        self.assertIs(json.loads(body)["local"], True)
        self.assertEqual(self.call("GET", "/health")[0], 401)                         # no token, no answer
        self.assertEqual(self.call("GET", "/health", token=token, host="evil.example")[0], 403)
        self.assertEqual(self.call("GET", f"/t/{token}/health")[0], 404)
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
        status, body = self.call("POST", "/mcp", token=token, body=init)
        self.assertEqual((status, json.loads(body)["result"]["serverInfo"]["name"]), (200, "chronicle"))

        code, out, _err = self.run_local("status")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"Running +yes")

        code, out, _err = self.run_local("stop")
        self.assertEqual((code, out), (0, "Chronicle has stopped. It starts again with: chronicle local start.\n"))
        self.assertEqual(self.children[0].wait(15), 0)                                # a clean end: status 0
        self.assertEqual(self.run_local("status")[0], 1)

        code, out, _err = self.run_local("start")
        self.assertEqual((code, out), (0, f"Chronicle is running, at http://127.0.0.1:{self.port}.\n"))
        self.assertEqual(self.call("GET", "/health", token=token)[0], 200)            # the same token still opens it

        log = (self.store / local.LOG_FILE).read_text(encoding="utf-8")
        self.assertNotIn(token, log)                                                  # the log never holds the token
        if os.name == "nt":                                               # a list of its own, its owner's
            self.assertTrue(owner_only(self.store / local.LOG_FILE))
        else:
            self.assertEqual(stat.S_IMODE((self.store / local.LOG_FILE).stat().st_mode), 0o600)

        code, out, _err = self.run_local("remove")
        self.assertEqual(code, 0)
        self.assertIn("The service was stopped.", out)
        self.assertEqual(self.children[1].wait(15), 0)
        self.assertTrue((self.store / "chronicle.db").exists())                       # the store is still there
        self.assertTrue((self.store / local.TOKEN_FILE).exists())


if __name__ == "__main__":
    unittest.main()
