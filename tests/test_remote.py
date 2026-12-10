"""This computer's side of a Chronicle in the cloud (remote.py): chronicle cloud setup, status, backup and remove,
and the bridge and the hooks sending there.

A stand-in for the cloud runs on this computer's loopback address, 127.0.0.1, over plain http, which remote.py takes
for this computer's own address and no other. The last class runs the real service, in its cloud form, there too.
Home folders and stores are temporary folders only, and nothing leaves the computer.
"""

import contextlib
import getpass
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import warnings
from contextlib import closing, contextmanager, redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from parsica_chronicle import bridge, codex, extras, keychain, local, outbox, place, quick, remote, settings, web
from parsica_chronicle.__main__ import main
from parsica_chronicle.store import Store

from helpers import (CODEX_SECONDS, HOOK_BUDGET, TOKEN, MemoryKeychain, aside_held, long_folder, make_config,
                     owner_only, settings_held, unhurried, windows_path_limit)

LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code", "version": "2"}}}
START = {"session_id": "s-1", "hook_event_name": "SessionStart", "source": "startup", "cwd": "/work/chronicle"}


def line(message) -> bytes:
    return json.dumps(message).encode("utf-8")


@contextmanager
def early_wait(module, seconds: float):
    """The first of *module*'s timed waits on a thread that runs out ends *seconds* before its time, as a timed wait
    can end by time.monotonic() on Windows, where it is counted in the system's timer ticks. A wait whose thread
    ends sooner is left as it is. What it yields lists the time the wait cut short was given."""
    cut: list[float] = []

    class Early(threading.Thread):
        def join(self, timeout=None):
            if timeout is None or cut:
                return super().join(timeout)
            super().join(max(0.0, timeout - seconds))
            if self.is_alive():
                cut.append(timeout)
    with mock.patch.object(module, "threading", types.SimpleNamespace(Thread=Early)):
        yield cut


class FakeCloud:
    """A stand-in for a Chronicle in the cloud on 127.0.0.1: what it was asked, and answers that can be changed."""

    def __init__(self, token: str = TOKEN):
        self.token = token
        self.asked: list[dict] = []
        self.service = "chronicle"
        self.local = False
        self.needs_token = True
        self.redirect_to: str | None = None
        self.copy = b""
        self.length: int | None = None
        self.length_header: str | None = None       # "absent", or a value to send in place of the true length
        self.challenge: str | None = "chronicle's"  # what a 401 carries; "chronicle's" is the service's own
        self.stall = 0.0                            # seconds to wait before answering anything
        self.hook_stall = 0.0                       # and before answering a hook other than a start
        self.hook_status = 200                      # how the hooks other than a start are answered
        self.start_status = 200                     # how a session start is answered: the journal, or this
        self.end_status: int | None = None          # how a session end is answered, when not as the other hooks
        self.counts = {"records": 3, "journal": 2}  # what its store holds, as /health says it
        self.copies = {"daily": 4, "asked": 1, "newest": "chronicle-2026-11-30.db"}   # its copies, as /health says
        self.heard = threading.Condition()          # told each time it is asked something
        cloud = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):          # quiet
                pass

            def _answer(self, status, body=b"", headers=None):
                self.send_response(status)
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                if "Content-Length" not in (headers or {}):
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _handle(self, method):
                size = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(size) if size else b""
                with cloud.heard:
                    cloud.asked.append({"method": method, "path": self.path, "body": body,
                                        "authorization": self.headers.get("Authorization")})
                    cloud.heard.notify_all()
                if cloud.stall:
                    time.sleep(cloud.stall)
                if cloud.hook_stall and self.path.startswith("/hooks/") and not self.path.startswith("/hooks/start"):
                    time.sleep(cloud.hook_stall)
                if cloud.redirect_to:
                    return self._answer(302, headers={"Location": cloud.redirect_to + self.path})
                if cloud.needs_token and self.headers.get("Authorization") != f"Bearer {cloud.token}":
                    challenge = cloud.challenge
                    if challenge == "chronicle's":
                        challenge = (f'Bearer resource_metadata="https://127.0.0.1:{cloud.server.server_address[1]}'
                                     '/.well-known/oauth-protected-resource"')
                    return self._answer(401, headers={"WWW-Authenticate": challenge} if challenge else None)
                if self.path == "/health":
                    said = {"ok": True, "service": cloud.service, "version": "1.0.0", "local": cloud.local,
                            "stats": {"counts": cloud.counts}, "conversation_copies": True,
                            "backups": {**cloud.copies, "disk": {"percent_used": 7}}}
                    return self._answer(200, json.dumps(said).encode(), {"Content-Type": "application/json"})
                if self.path == "/mcp":
                    message = json.loads(body)
                    if "id" not in message:
                        return self._answer(202)
                    if message["method"] == "initialize":
                        answer = {"jsonrpc": "2.0", "id": message["id"], "result": {"serverInfo": {"name": "chronicle"}}}
                        return self._answer(200, json.dumps(answer, indent=2).encode(),
                                            {"Content-Type": "application/json", "Mcp-Session-Id": "t_1"})
                    answer = {"jsonrpc": "2.0", "id": message["id"], "result": {"tools": [{"name": "memory_open"}]}}
                    return self._answer(200, json.dumps(answer).encode(), {"Content-Type": "application/json"})
                if self.path.startswith("/hooks/start") and cloud.start_status != 200:
                    return self._answer(cloud.start_status, b"{}", {"Content-Type": "application/json"})
                if self.path.startswith("/hooks/start"):
                    answer = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "The journal"}}
                    return self._answer(200, json.dumps(answer).encode(), {"Content-Type": "application/json"})
                if self.path.startswith("/hooks/end") and cloud.end_status is not None:
                    return self._answer(cloud.end_status, b"{}", {"Content-Type": "application/json"})
                if self.path.startswith("/hooks/"):
                    return self._answer(cloud.hook_status, b"{}", {"Content-Type": "application/json"})
                if self.path == "/backup":
                    length = cloud.length if cloud.length is not None else len(cloud.copy)
                    headers = {"Content-Type": "application/octet-stream", "Content-Length": str(length)}
                    if cloud.length_header == "absent":         # the body ends when the connection closes
                        self.send_response(200)
                        self.send_header("Content-Type", "application/octet-stream")
                        self.end_headers()
                        self.wfile.write(cloud.copy)
                        return None
                    if cloud.length_header is not None:
                        headers["Content-Length"] = cloud.length_header
                    return self._answer(200, cloud.copy, headers)
                return self._answer(404)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True                   # a stalled answer never holds the tests up
        self.server.block_on_close = False
        self.server.handle_error = lambda request, address: None    # a client that gave up is no error here
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def wait_for(self, count: int, seconds: float = 10.0) -> list[dict]:
        """What it was asked, once it has been asked *count* things, or after *seconds*. Each request is heard on a
        thread of its own, so a client that does not wait for the answer can be done before it is written down."""
        with self.heard:
            self.heard.wait_for(lambda: len(self.asked) >= count, timeout=seconds)
            return list(self.asked)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


SEEN = "2026-12-01T12:00:00.000000Z"     # the time the hook saw a Codex end, fixed for the tests that work out its id


def a_closed_address() -> str:
    """A loopback address where nothing listens."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}"


class RemoteCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.store = self.home / ".chronicle"
        self.cloud = FakeCloud()
        self.addCleanup(self.cloud.close)
        self.pasted: list[str] = []
        self.terminal = True
        for target, name, value in (
                (local, "someone_to_ask", lambda: self.terminal),
                (remote.getpass, "getpass", self.paste),
                (local, "_bring_up", self.nothing_may_start), (local, "_start_service", self.nothing_may_start),
                (local, "_login_entry", lambda: None), (local, "_answer", self.no_question)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.token_to_paste = TOKEN

    def paste(self, prompt=""):
        self.pasted.append(prompt)
        return self.token_to_paste

    def no_question(self, prompt):
        raise AssertionError(f"a question was asked where none was expected: {prompt}")

    def nothing_may_start(self, *args, **kwargs):
        raise AssertionError("nothing may be started on this computer for a Chronicle in the cloud")

    def command(self, *words, store: Path | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(words) + ["--store", str(store or self.store)])
        return code, out.getvalue(), err.getvalue()

    def set_up(self, address=None, *, store: Path | None = None) -> tuple[int, str, str]:
        return self.command("cloud", "setup", "--address", address or self.cloud.address, "--token-store", "file",
                            store=store)


class AddressTests(unittest.TestCase):
    def test_the_address_is_the_services_own_and_https_on_the_internet(self):
        self.assertEqual(remote.web_address(" https://Chronicle-ABCD.onrender.com/ "),
                         "https://chronicle-abcd.onrender.com")
        self.assertEqual(remote.web_address("https://chronicle-abcd.onrender.com/mcp/"),
                         "https://chronicle-abcd.onrender.com")                    # as the connector has it
        self.assertEqual(remote.web_address("http://127.0.0.1:8000"), "http://127.0.0.1:8000")
        for refused in ("http://chronicle-abcd.onrender.com", "https://chronicle-abcd.onrender.com/journal.md",
                        "https://chronicle-abcd.onrender.com/?token=x", "https://me:pw@chronicle-abcd.onrender.com",
                        "chronicle-abcd.onrender.com", "ftp://chronicle-abcd.onrender.com", "https://bad_name.com",
                        "https://chronicle-abcd.onrender.com:99999", ""):
            with self.subTest(refused=refused), self.assertRaises(remote.RemoteError):
                remote.web_address(refused)

    def test_the_settings_file_holds_a_cloud_address_and_nothing_else_there(self):
        folder = Path(tempfile.mkdtemp(prefix="chronicle-store-"))
        settings.write(folder, {settings.LOCAL: {"cloud": "https://chronicle-abcd.onrender.com", "token": "file"}})
        for bad in ("https://chronicle-abcd.onrender.com/mcp", "http://chronicle-abcd.onrender.com", TOKEN, 7):
            with self.subTest(bad=bad), self.assertRaises(settings.SettingsError):
                settings.write(folder, {settings.LOCAL: {"cloud": bad}})


class SetupTests(RemoteCase):
    def test_setup_checks_the_address_and_the_token_then_keeps_both_and_says_what_comes_next(self):
        code, out, err = self.set_up()
        self.assertEqual(code, 0, err)
        kept = self.store / local.TOKEN_FILE
        self.assertEqual(kept.read_text(encoding="utf-8").strip(), TOKEN)
        self.assertTrue(owner_only(kept))
        self.assertEqual(local.chosen(self.store), {"token": "file", "cloud": self.cloud.address})
        self.assertEqual(len(self.pasted), 1)                                   # pasted once, at the hidden prompt
        self.assertNotIn(TOKEN, out + err)                                      # and never shown
        first, second = self.cloud.asked[0], self.cloud.asked[1]
        self.assertEqual((first["path"], first["authorization"]), ("/health", None))    # a look before any token
        self.assertEqual((second["path"], second["authorization"]), ("/health", f"Bearer {TOKEN}"))
        self.assertIn(f"{self.cloud.address}/mcp", out)                         # for Claude chat and ChatGPT
        self.assertIn("claude mcp add --scope user chronicle -- ", out)
        self.assertIn("3 records and 2 journal entries", out)
        self.assertNotIn("The token was made on this computer", out)               # pasted here: said at Fly.io alone

    def test_the_end_of_setup_says_a_count_of_one_in_the_singular(self):
        self.cloud.counts = {"records": 1, "journal": 1}
        code, out, err = self.set_up()
        self.assertEqual(code, 0, err)
        self.assertRegex(out, r"(?m)^  Holds +1 record and 1 journal entry$")

    def test_a_terminal_that_cannot_hide_what_is_typed_is_refused_and_nothing_is_read(self):
        read = []

        def falls_back(prompt=""):                   # what getpass does where it cannot turn echo off
            warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
            read.append("in plain sight")
            return TOKEN
        with mock.patch.object(remote.getpass, "getpass", falls_back):
            code, out, err = self.set_up()
        self.assertEqual(code, 2)
        self.assertIn("cannot hide what is typed", err)
        self.assertEqual(read, [])
        self.assertFalse((self.store / local.TOKEN_FILE).exists())

    def test_a_new_address_never_sits_beside_another_token(self):
        self.assertEqual(self.set_up()[0], 0)
        other = FakeCloud(token="other-" + TOKEN)
        self.addCleanup(other.close)
        self.token_to_paste = "other-" + TOKEN
        seen, keep, save = [], local.keep_token, local.save_choices

        def keeping(store, where, given=None):
            seen.append(("token kept", local.cloud_address(store), local.read_token(store)))
            return keep(store, where, given=given)

        def saving(store, **changes):
            if "cloud" in changes:
                seen.append(("address kept", changes["cloud"], local.read_token(store)))
            return save(store, **changes)
        with mock.patch.object(local, "keep_token", keeping), mock.patch.object(local, "save_choices", saving):
            code, out, err = self.set_up(other.address)
        self.assertEqual(code, 0, err)
        self.assertEqual(seen[:2], [("address kept", other.address, None),       # the address first, no token
                                    ("token kept", other.address, None)])        # then its own token
        self.assertEqual(local.read_token(self.store), "other-" + TOKEN)

    def no_keyring(self, pip):
        """A Chronicle that lacks the keyring package, with *pip* standing in for the install. Nothing is installed."""
        stack = contextlib.ExitStack()
        for patcher in (mock.patch.object(keychain, "BACKEND", None), mock.patch.dict("sys.modules", {"keyring": None}),
                        mock.patch.object(extras, "PIP", pip),
                        mock.patch.object(extras, "missing",
                                          lambda extra: ["keyring>=25,<26"] if extra == "keychain" else [])):
            stack.enter_context(patcher)
        return stack

    CANNOT = ("the token was not put in this computer's keychain: the keyring package, which reaches it, could not "
              "be installed. To keep the token in a file instead, run this again with --token-store file")

    def test_the_keychain_installs_what_reaches_it_before_the_token_is_pasted(self):
        """--token-store keychain at Render, on a Chronicle that lacks the keyring package: it is installed first,
        the way chronicle key installs it, before the address is looked at or the token is asked for."""
        chain, before = MemoryKeychain(), []

        def pip(argv, timeout):
            before.append((list(self.pasted), list(self.cloud.asked)))
            sys.modules["keyring"] = chain                      # an install that works leaves a keyring to import
            return 0, "Successfully installed\n"

        with self.no_keyring(pip):
            code, out, err = self.command("cloud", "setup", "--address", self.cloud.address,
                                          "--token-store", "keychain")
            self.assertEqual((code, err), (0, ""), out)
            self.assertEqual(before, [([], [])])                # once, with nothing pasted and nothing asked yet
            self.assertIn("Installing what reaches this computer's keychain: keyring>=25,<26", out)
            self.assertEqual(chain.saved, {(keychain.SERVICE, local.token_name(self.store)): TOKEN})
        self.assertFalse((self.store / local.TOKEN_FILE).exists())

    def test_a_keyring_that_cannot_be_installed_stops_it_before_the_token_is_pasted(self):
        with self.no_keyring(lambda argv, timeout: (1, "ERROR: no network\n")):
            code, _out, err = self.command("cloud", "setup", "--address", self.cloud.address,
                                           "--token-store", "keychain")
        self.assertEqual(code, 2)
        self.assertIn(self.CANNOT, err)
        self.assertEqual((self.pasted, self.cloud.asked), ([], []))             # nobody pasted, nothing was looked at
        self.assertIsNone(local.cloud_address(self.store))
        self.assertEqual(local.chosen(self.store), {})

    def test_a_keyring_that_cannot_be_installed_leaves_a_connection_as_it_was(self):
        """A computer connected already, its token in a file: another address with the keychain named, and no
        install. The connection it had is still whole."""
        self.assertEqual(self.set_up()[0], 0)
        other = FakeCloud(token="other-" + TOKEN)
        self.addCleanup(other.close)
        self.token_to_paste, self.pasted = "other-" + TOKEN, []
        with self.no_keyring(lambda argv, timeout: (1, "ERROR: no network\n")):
            code, _out, err = self.command("cloud", "setup", "--address", other.address, "--token-store", "keychain")
        self.assertEqual(code, 2)
        self.assertIn(self.CANNOT, err)
        self.assertEqual((self.pasted, other.asked), ([], []))
        self.assertEqual(local.chosen(self.store), {"token": "file", "cloud": self.cloud.address})
        self.assertEqual(local.read_token(self.store), TOKEN)

    def test_the_keychain_chosen_at_the_question_is_made_ready_before_anything_is_kept(self):
        """With nothing named, where the token goes is asked after it is pasted and checked. A keychain that cannot
        be reached is said then, before the address or the token is kept."""
        with self.no_keyring(lambda argv, timeout: (1, "ERROR: no network\n")), \
                mock.patch.object(local, "_answer", lambda prompt: "2"):
            code, _out, err = self.command("cloud", "setup", "--address", self.cloud.address)
        self.assertEqual(code, 2)
        self.assertIn(self.CANNOT, err)
        self.assertEqual(len(self.pasted), 1)
        self.assertIsNone(local.cloud_address(self.store))
        self.assertEqual(local.chosen(self.store), {})
        self.assertFalse((self.store / local.TOKEN_FILE).exists())

    def test_the_token_is_asked_for_only_after_chronicles_own_challenge(self):
        for challenge in (None, 'Basic realm="chronicle"', "Bearer",
                          'Bearer resource_metadata="https://elsewhere.example/.well-known/oauth-protected-resource"'):
            with self.subTest(challenge=challenge):
                self.cloud.challenge = challenge
                code, out, err = self.set_up()
                self.assertEqual(code, 2)
                self.assertIn("not with Chronicle's own", err)
                self.assertEqual(self.pasted, [])
                self.assertFalse((self.store / local.TOKEN_FILE).exists())

    def test_a_local_folder_that_lost_its_token_file_is_still_local(self):
        self.store.mkdir(mode=0o700)
        settings.write(self.store, {settings.LOCAL: {"port": 31999, "token": "file", "backups": "manual"}})
        code, out, err = self.set_up()                   # no local-token file, and still a local folder
        self.assertEqual(code, 2)
        self.assertIn("first run chronicle local remove", err)
        self.assertIsNone(local.cloud_address(self.store))

    def test_every_printed_command_names_a_store_with_spaces_whole(self):
        self.store = self.home / "my store" / ".chronicle"
        code, out, err = self.set_up()
        self.assertEqual(code, 0, err)
        lines = [line for line in out.splitlines() if "--store" in line]
        self.assertEqual(len(lines), 3)                  # Claude Code's line, Codex's, and the copy's
        for line in lines:
            command = line.split(":", 1)[1]
            if os.name == "nt":
                self.assertIn(f'--store "{self.store}"', command)
            else:
                words = shlex.split(command)
                self.assertEqual(words[words.index("--store") + 1], str(self.store))

    def test_with_no_one_at_a_terminal_nothing_is_asked_and_nothing_kept(self):
        self.terminal = False
        code, out, err = self.set_up()
        self.assertEqual(code, 2)
        self.assertIn("Run this in your own terminal, not in a Claude Code session: chronicle cloud setup", err)
        self.assertEqual(self.pasted, [])
        self.assertEqual(self.cloud.asked, [])
        self.assertFalse((self.store / local.TOKEN_FILE).exists())

    def test_a_token_that_is_not_taken_is_not_kept(self):
        self.token_to_paste = "not-" + TOKEN
        code, out, err = self.set_up()
        self.assertEqual(code, 2)
        self.assertIn("did not take that token", err)
        self.assertIn("CHRONICLE_TOKENS", err)
        self.assertFalse((self.store / local.TOKEN_FILE).exists())
        self.assertIsNone(local.cloud_address(self.store))

    def test_an_address_where_chronicle_does_not_answer_is_refused_before_any_token(self):
        code, out, err = self.set_up(a_closed_address())
        self.assertEqual(code, 2)
        self.assertIn("nothing answers at", err)
        self.cloud.needs_token = False                       # it answers, and not with Chronicle's 401
        code, out, err = self.set_up()
        self.assertEqual(code, 2)
        self.assertIn("not with Chronicle's own sign-in challenge (status 200)", err)
        self.assertEqual(self.pasted, [])                    # no token was asked for, at either
        self.assertFalse(self.store.joinpath(local.TOKEN_FILE).exists())

    def test_something_that_is_not_chronicle_is_refused(self):
        self.cloud.service = "something else"
        code, out, err = self.set_up()
        self.assertEqual(code, 2)
        self.assertIn("not as Chronicle does", err)
        self.assertFalse((self.store / local.TOKEN_FILE).exists())

    def test_a_local_chronicle_here_is_left_alone(self):
        self.store.mkdir(mode=0o700)
        (self.store / local.TOKEN_FILE).write_text("local-" + TOKEN + "\n", encoding="utf-8")
        settings.write(self.store, {settings.LOCAL: {"port": 31999, "token": "file"}})
        code, out, err = self.set_up()
        self.assertEqual(code, 2)
        self.assertIn("first run chronicle local remove", err)
        self.assertEqual((self.store / local.TOKEN_FILE).read_text(encoding="utf-8").strip(), "local-" + TOKEN)

    def test_a_removed_local_chronicle_gives_its_folder_over_and_its_store_is_kept(self):
        self.store.mkdir(mode=0o700)
        (self.store / "chronicle.db").write_bytes(b"the local store")
        (self.store / local.TOKEN_FILE).write_text("local-" + TOKEN + "\n", encoding="utf-8")
        settings.write(self.store, {settings.LOCAL: {"port": 31999, "token": "file", "backups": "rolling",
                                                     "removed": True}})
        code, out, err = self.set_up()
        self.assertEqual(code, 0, err)
        self.assertEqual(local.chosen(self.store), {"token": "file", "cloud": self.cloud.address})
        self.assertEqual((self.store / local.TOKEN_FILE).read_text(encoding="utf-8").strip(), TOKEN)
        self.assertEqual((self.store / "chronicle.db").read_bytes(), b"the local store")     # never deleted

    def test_after_remove_setup_again_asks_nothing_and_new_token_asks_again(self):
        self.assertEqual(self.set_up()[0], 0)
        self.assertEqual(self.command("cloud", "remove")[0], 0)
        self.assertTrue(local.is_removed(self.store))
        code, out, err = self.command("cloud", "setup")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.pasted), 1)                                   # nothing asked the second time
        self.assertFalse(local.is_removed(self.store))
        self.cloud.token = self.token_to_paste = "changed-" + TOKEN
        code, out, err = self.command("cloud", "setup", "--new-token")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.pasted), 2)
        self.assertIn("Token                changed, and kept in a file only you can read", out)


class BridgeAndHookTests(RemoteCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.set_up()[0], 0)
        self.cloud.asked.clear()
        seen = mock.patch("parsica_chronicle.events.now", return_value=SEEN)   # when the hook saw an end (events.py)
        seen.start()
        self.addCleanup(seen.stop)

    def test_a_tool_call_goes_to_the_cloud_with_the_token_and_nothing_starts_here(self):
        talk = bridge.Bridge(self.store)
        self.assertIn(b'"serverInfo"', talk.handle(line(INIT)))
        answer = json.loads(talk.handle(line(LIST)))
        self.assertEqual(answer["result"]["tools"], [{"name": "memory_open"}])
        self.assertEqual([(a["path"], a["authorization"]) for a in self.cloud.asked],
                         [("/mcp", f"Bearer {TOKEN}")] * 2)
        self.assertEqual(talk.session, "t_1")

    def test_a_cloud_that_does_not_answer_is_said_and_nothing_starts_here(self):
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": a_closed_address()}})
        answer = json.loads(bridge.Bridge(self.store).handle(line(LIST)))
        self.assertIn("does not answer at", answer["error"]["message"])
        self.assertIn("chronicle cloud status", answer["error"]["message"])

    def test_a_token_the_cloud_does_not_take_is_said(self):
        self.cloud.token = "changed-" + TOKEN
        answer = json.loads(bridge.Bridge(self.store).handle(line(LIST)))
        self.assertIn("chronicle cloud setup --new-token", answer["error"]["message"])

    def test_a_redirect_is_never_followed_so_the_token_goes_nowhere_else(self):
        elsewhere = FakeCloud(token="anything")
        self.addCleanup(elsewhere.close)
        self.cloud.redirect_to = elsewhere.address
        answer = json.loads(bridge.Bridge(self.store).handle(line(LIST)))
        self.assertIn("status 302", answer["error"]["message"])
        self.assertEqual(elsewhere.asked, [])                                   # it never heard of the token
        code, printed = self.hook("start")
        self.assertEqual((code, printed), (0, b""))
        self.assertEqual(elsewhere.asked, [])

    def hook(self, route, event=START) -> tuple[int, bytes]:
        out = io.BytesIO()
        code = bridge.hook(self.store, route, "code", io.BytesIO(json.dumps(event).encode()), out)
        return code, out.getvalue()

    def test_a_session_start_gets_the_journal_from_the_cloud(self):
        code, printed = self.hook("start")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
        self.assertEqual([(a["path"], a["authorization"]) for a in self.cloud.asked],
                         [("/hooks/start", f"Bearer {TOKEN}")])

    def test_a_session_start_waits_ten_seconds_for_the_cloud_and_any_other_hook_five(self):
        """A Chronicle in the cloud keeps a limit of its own for a session start, bridge.HOOK_START_SECONDS. Nothing
        is started on this computer for it, so the 25 seconds a start has here (bridge.START_SECONDS) are not its."""
        self.assertEqual((bridge.HOOK_START_SECONDS, bridge.HOOK_SECONDS), (10.0, 5.0))
        self.assertLess(bridge.HOOK_START_SECONDS, bridge.START_SECONDS)
        waits = []
        request = remote.request

        def noted(address, token, method, path, body=None, **given):
            waits.append((path, given.get("timeout")))
            return request(address, token, method, path, body, **given)
        with mock.patch.object(remote, "request", noted):
            for route in ("start", "turn", "end"):
                self.assertEqual(self.hook(route)[0], 0)
        self.assertEqual(waits, [("/hooks/start", 10.0), ("/hooks/turn", 5.0), ("/hooks/end", 5.0)])

    def test_a_cloud_slow_to_answer_a_session_start_holds_it_no_longer_than_that_limit(self):
        """The limit is for the whole of the answer, not each step of it: a cloud that takes the request and answers
        too late holds a session start bridge.HOOK_START_SECONDS, never the longer time a start has on this
        computer."""
        over = threading.Event()
        self.addCleanup(over.set)

        def late(address, token, method, path, body=None, **given):     # answers 3 seconds on, whatever its timeout
            over.wait(3.0)
            return 200, json.dumps({"hookSpecificOutput": {"additionalContext": "The journal"}}).encode(), {}
        with mock.patch.object(bridge, "HOOK_START_SECONDS", 0.4), mock.patch.object(remote, "request", late):
            began = time.monotonic()
            self.assertEqual(self.hook("start"), (0, b""))
            spent = time.monotonic() - began
        self.assertGreater(spent, 0.3)                          # it had the limit
        self.assertLess(spent, 2.0)                             # and not the 3 seconds the answer took

    def test_a_hook_never_fails_a_session_when_the_cloud_does_not_answer(self):
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": a_closed_address()}})
        for route in ("start", "turn", "end"):
            with self.subTest(route=route):
                self.assertEqual(self.hook(route), (0, b""))

    def test_a_codex_interrupt_or_session_end_gives_up_inside_codexs_three_seconds(self):
        self.cloud.stall = 8.0
        for route, event in (("turn", "Interrupt"), ("end", "SessionEnd")):
            with self.subTest(event=event):
                raw = {"session_id": "s-1", "hook_event_name": event, "cwd": "/work/chronicle", "turn_id": "t-1"}
                printed, began = io.BytesIO(), time.monotonic()
                code = bridge.hook(self.store, route, "codex", io.BytesIO(json.dumps(raw).encode()), printed)
                spent = time.monotonic() - began
                self.assertEqual((code, printed.getvalue()), (0, b"{}\n"))
                self.assertLess(spent, 2.5)               # Codex waits 3 seconds, and the program has to start too

    def quick(self, route, event, session="s-1", **fields) -> tuple[int, bytes, float, str]:
        """A Codex Interrupt or SessionEnd through the hook: its status, what it printed, how long it took, and the
        event's id."""
        raw = {"session_id": session, "hook_event_name": event, "cwd": "/work/chronicle", "turn_id": "t-1", **fields}
        printed, began = io.BytesIO(), time.monotonic()
        code = bridge.hook(self.store, route, "codex", io.BytesIO(json.dumps(raw).encode()), printed)
        return code, printed.getvalue(), time.monotonic() - began, bridge.codex_event(raw)["event_id"]

    def codex_start(self, session="s-1", source="startup") -> tuple[int, bytes, str]:
        """A Codex session's start through the hook: its status, what it printed, and the event's id."""
        raw = {"session_id": session, "hook_event_name": "SessionStart", "cwd": "/work/chronicle", "source": source}
        printed = io.BytesIO()
        code = bridge.hook(self.store, "start", "codex", io.BytesIO(json.dumps(raw).encode()), printed)
        return code, printed.getvalue(), bridge.codex_event(raw)["event_id"]

    def kept(self, service=None) -> list[str]:
        """The ids of the events the outbox keeps, oldest first: for one service (a cloud's address, or "this
        computer"), or for every one. Each service has a folder of its own, named by a digest of its address, and
        each event a file named by when it was kept, a digest of its session, and its id."""
        own = hashlib.sha256(service.encode("utf-8")).hexdigest()[:16] if service else None
        names = [found.name for root in self.outbox_roots() if root.is_dir() for folder in root.iterdir()
                 if folder.is_dir() and own in (None, folder.name) for found in folder.glob("*.json")]
        return [name.rsplit("-", 1)[1].split(".", 1)[0] for name in sorted(names)]

    def outbox_roots(self) -> list[Path]:
        """Where the outbox may be: in the store folder, or, for a store folder whose path is too long for it, in
        .chronicle-outbox in the home folder, in a folder named by a digest of the store folder's path."""
        digest = hashlib.sha256(str(self.store).encode("utf-8")).hexdigest()[:16]
        return [self.store / "outbox", self.home / ".chronicle-outbox" / digest]

    def kept_file(self, event_id) -> Path:
        [found] = [found for root in self.outbox_roots() for found in root.glob(f"*/*-{event_id}*.json")]
        return found

    def long_store(self, length: int) -> Path:
        """A store folder whose path is *length* characters, set up as the usual one is, the home folder this
        test's own (where an outbox goes when the store folder's path is too long for it)."""
        store = long_folder(self.home / "long", length)
        settings.write(store, {settings.LOCAL: {"token": "file", "cloud": self.cloud.address}})
        local.keep_token(store, "file", given=TOKEN)
        home = mock.patch("pathlib.Path.home", return_value=self.home)
        home.start()
        self.addCleanup(home.stop)
        return store

    def block_the_outbox(self, store: Path | None = None) -> None:
        """A file where the outbox folder would be, so that no event can be kept."""
        ((store or self.store) / "outbox").write_text("not a folder", encoding="utf-8")

    def age(self, event_id, seconds) -> None:
        """Make a kept event look as if it was kept *seconds* ago: its name and its file's time."""
        found = self.kept_file(event_id)
        when, rest = found.name.split("-", 1)
        then = int(when) - int(seconds * 1e9)
        older = found.with_name(f"{then:020d}-{rest}")
        found.rename(older)
        os.utime(older, ns=(then, then))

    def sent(self) -> list[str]:
        """The ids of the Codex events the stand-in was asked to take, other than session starts, in order."""
        return [json.loads(a["body"])["event_id"] for a in self.cloud.asked
                if a["path"].startswith("/hooks/") and not a["path"].startswith("/hooks/start")]

    def test_a_codex_interrupt_or_session_end_ends_once_its_request_is_out(self):
        """It waits for no answer once the whole request is out, beyond QUICK_ANSWER_SECONDS: here none at all, and
        six seconds for the request to go out to a service that never answers. The hook ends as soon as the service
        has the event, however fast the computer is."""
        self.cloud.stall = 8.0
        with mock.patch("parsica_chronicle.quick.QUICK_HOOK_SECONDS", 6.0), \
                mock.patch("parsica_chronicle.quick.QUICK_ANSWER_SECONDS", 0.0):
            for route, event, session in (("turn", "Interrupt", "s-1"), ("end", "SessionEnd", "s-2")):
                with self.subTest(event=event):
                    before = len(self.cloud.asked)
                    code, printed, spent, _event_id = self.quick(route, event, session=session)
                    self.assertEqual((code, printed), (0, b"{}\n"))
                    self.assertLess(spent, 3.0)
                    asked = self.cloud.wait_for(before + 1)         # it has the event, though it never answered
                    self.assertEqual(asked[-1]["path"], f"/hooks/{route}?surface=codex")

    def test_an_event_the_service_does_not_answer_is_kept_in_the_outbox_its_owners_alone(self):
        self.cloud.stall = 8.0
        with mock.patch("parsica_chronicle.quick.QUICK_ANSWER_SECONDS", 0.0):
            code, printed, _spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (0, b"{}\n"))
        kept = self.kept_file(event_id)
        self.assertEqual(kept.parent.name, hashlib.sha256(self.cloud.address.encode()).hexdigest()[:16])
        self.assertTrue(owner_only(kept))
        entry = json.loads(kept.read_text(encoding="utf-8"))
        self.assertEqual((entry["for"], entry["path"]), (self.cloud.address, "/hooks/end?surface=codex"))
        self.assertEqual(entry["body"]["event_id"], event_id)

    def test_an_event_the_service_answers_is_not_kept(self):
        with unhurried():
            code, printed, _spent, _event_id = self.quick("turn", "Interrupt")
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertEqual(self.cloud.asked[-1]["path"], "/hooks/turn?surface=codex")
        self.assertEqual(self.kept(), [])

    def test_an_event_that_cannot_be_sent_at_all_is_kept(self):
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": a_closed_address()}})
        code, printed, _spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertEqual(self.kept(), [event_id])

    def test_the_next_hook_with_time_sends_what_was_kept_and_takes_out_what_the_service_answers(self):
        self.cloud.stall = 8.0
        before = len(self.cloud.asked)
        with mock.patch("parsica_chronicle.quick.QUICK_ANSWER_SECONDS", 0.0):
            *_, ended = self.quick("end", "SessionEnd", session="s-1")
            *_, interrupted = self.quick("turn", "Interrupt", session="s-2", turn_id="t-2")
        self.assertEqual(len(self.kept()), 2)
        self.cloud.wait_for(before + 2)                             # both heard, before what follows is counted
        self.cloud.stall = 0.0
        self.cloud.asked.clear()
        with unhurried():
            code, printed = self.hook("start")                      # any session's start has time to spare
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
        sent = [json.loads(a["body"])["event_id"] for a in self.cloud.asked if a["path"].startswith("/hooks/end")
                or a["path"].startswith("/hooks/turn")]
        self.assertEqual(sorted(sent), sorted([ended, interrupted]))   # the service keeps each once, by its id
        self.assertEqual(self.kept(), [])

    def test_a_kept_event_goes_only_to_the_service_it_was_for(self):
        elsewhere = a_closed_address()
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": elsewhere}})
        *_, event_id = self.quick("end", "SessionEnd")
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": self.cloud.address}})
        self.cloud.asked.clear()
        self.assertEqual(self.hook("start")[0], 0)
        self.assertEqual([a["path"] for a in self.cloud.asked], ["/hooks/start"])     # not to another service
        self.assertEqual(self.kept(elsewhere), [event_id])                           # kept for its own

    def test_only_an_answer_that_the_service_took_it_takes_an_event_out(self):
        for status, stays in ((200, False), (201, False), (202, False), (400, True), (404, True), (409, True),
                              (401, True), (403, True), (429, True), (500, True), (503, True)):
            with self.subTest(status=status):
                shutil.rmtree(self.store / "outbox", ignore_errors=True)
                self.cloud.hook_status = status
                with unhurried():
                    *_, event_id = self.quick("end", "SessionEnd", reason=f"r{status}")
                self.assertEqual(self.kept(), [event_id] if stays else [])

    def test_after_remove_nothing_kept_is_sent_and_it_stays(self):
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": a_closed_address()}})
        *_, event_id = self.quick("end", "SessionEnd")
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": self.cloud.address}})
        self.assertEqual(self.command("cloud", "remove")[0], 0)
        self.cloud.asked.clear()
        self.hook("start")
        self.assertEqual(self.cloud.asked, [])
        self.assertEqual(self.kept(), [event_id])

    def test_an_outbox_that_cannot_be_written_still_lets_the_event_go(self):
        """The event goes all the same, and the hook says it could not be kept (never silent): with quick.NOT_KEPT,
        a status Codex reports and no session stops for."""
        (self.store / "outbox").write_text("not a folder", encoding="utf-8")
        before = len(self.cloud.asked)
        with redirect_stderr(io.StringIO()) as err:
            code, printed, _spent, _event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn("could not be kept", err.getvalue())
        self.assertEqual(self.cloud.wait_for(before + 1)[-1]["path"], "/hooks/end?surface=codex")

    def test_a_400_for_a_session_the_service_does_not_know_yet_keeps_the_event(self):
        """The service refuses an Interrupt or a SessionEnd of a session it does not know yet, since its start did
        not get through: the event stays, for when it does, and another session's start does not take it out."""
        self.cloud.hook_status = 400
        with unhurried():
            *_, event_id = self.quick("end", "SessionEnd")
        self.assertEqual(self.kept(), [event_id])
        self.cloud.asked.clear()
        self.codex_start(session="s-2")                             # another session's start sends it again
        self.assertIn("/hooks/end?surface=codex", [a["path"] for a in self.cloud.asked])
        self.assertEqual(self.kept(), [event_id])                   # refused again, and kept again

    def test_a_start_that_did_not_get_through_goes_before_its_sessions_end(self):
        """A Codex session's start the service did not take is kept too, and the outbox sends a session's events in
        the order they were kept: its start, which makes the session known, before its end."""
        self.cloud.start_status = 503
        _code, _printed, started = self.codex_start()
        self.assertEqual(self.kept(), [started])
        self.cloud.start_status = 200
        self.cloud.asked.clear()
        *_, ended = self.quick("end", "SessionEnd")                 # it waits behind its session's start
        self.assertEqual(self.cloud.asked, [])
        self.assertEqual(self.kept(), [started, ended])
        with unhurried():
            self.codex_start(session="s-2")                         # the next hook with time
        order = [json.loads(a["body"]).get("event_id") for a in self.cloud.asked]
        self.assertEqual(order[:2], [started, ended])               # in the order they were kept, then its own
        self.assertEqual(self.kept(), [])

    def test_an_end_kept_while_the_service_was_down_lands_before_the_sessions_resume(self):
        self.cloud.hook_status = 503
        with unhurried():
            *_, ended = self.quick("end", "SessionEnd")
        self.cloud.hook_status = 200
        self.cloud.asked.clear()
        _code, printed, resumed = self.codex_start(source="resume")
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
        order = [json.loads(a["body"]).get("event_id") for a in self.cloud.asked]
        self.assertEqual(order, [ended, resumed])                    # the end it missed, then the resume
        self.assertEqual(self.cloud.asked[0]["path"], "/hooks/end?surface=codex")      # not older than any start
        self.assertEqual(self.kept(), [])

    def test_an_end_still_waiting_when_its_session_resumes_is_sent_marked_older(self):
        """An end the service had not taken when its session's resume was taken reaches the service after it. It
        goes marked older than that resume (older=1), and the service keeps it without closing the session. An end
        of another session waiting beside it is not marked."""
        self.cloud.hook_status = 503
        with unhurried():
            *_, ended = self.quick("end", "SessionEnd")                         # kept: the service was busy
            *_, other = self.quick("end", "SessionEnd", session="s-9")
        with unhurried():
            _code, printed, _resumed = self.codex_start(source="resume")    # the end goes first, refused again;
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")   # then the
        self.assertEqual(self.kept(), [ended, other])                                                    # resume
        self.cloud.hook_status = 200
        self.cloud.asked.clear()
        with unhurried():
            self.codex_start(session="s-2")
        paths = {json.loads(a["body"])["event_id"]: a["path"] for a in self.cloud.asked
                 if a["path"].startswith("/hooks/end")}
        self.assertEqual(paths, {ended: "/hooks/end?surface=codex&older=1", other: "/hooks/end?surface=codex"})
        self.assertEqual(self.kept(), [])

    def test_an_end_marked_older_holds_none_of_its_sessions_later_events_back(self):
        """Marked older, an end closes nothing wherever it lands, so the resumed session's events need not wait
        behind it: one the service keeps refusing holds up nothing of its session, its own end among them."""
        self.cloud.hook_status = 503
        with unhurried():
            *_, ended = self.quick("end", "SessionEnd")
            self.codex_start(source="resume")                                 # refused again, and marked older
        self.cloud.hook_status = 200
        self.cloud.end_status = 400                                           # and the service keeps refusing it
        with unhurried():
            *_, interrupted = self.quick("turn", "Interrupt", turn_id="t-2")  # sent at once, and taken
        self.assertEqual(self.kept(), [ended])
        self.age(ended, 600)                              # kept ten minutes ago: refused again, it waits ten minutes
        self.cloud.hook_status = 503
        with unhurried():
            *_, later = self.quick("turn", "Interrupt", turn_id="t-3")        # kept: the service was busy
        self.cloud.hook_status = 200
        self.cloud.asked.clear()
        with unhurried():
            self.codex_start(session="s-2")               # the older end refused again; the interrupt goes all the same
        self.assertEqual(self.sent(), [ended, later])
        self.assertEqual(self.kept(), [ended])
        self.cloud.hook_status = 503
        with unhurried():
            *_, last = self.quick("turn", "Interrupt", turn_id="t-4")
        self.cloud.hook_status = 200
        self.cloud.asked.clear()
        with unhurried():
            self.codex_start(session="s-3")               # the older end waits; the interrupt goes all the same
        self.assertEqual(self.sent(), [last])
        self.assertEqual(self.kept(), [ended])

    def test_an_end_kept_after_its_sessions_resume_is_not_marked(self):
        self.codex_start(source="resume")                                      # taken, with nothing waiting
        self.cloud.hook_status = 503
        with unhurried():
            *_, ended = self.quick("end", "SessionEnd")
        self.cloud.hook_status = 200
        self.cloud.asked.clear()
        self.codex_start(session="s-2")
        self.assertEqual([(json.loads(a["body"])["event_id"], a["path"]) for a in self.cloud.asked
                          if a["path"].startswith("/hooks/end")], [(ended, "/hooks/end?surface=codex")])

    def test_twenty_at_a_time_are_chosen_from_this_services_own_events(self):
        elsewhere = a_closed_address()
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": elsewhere}})
        for n in range(22):
            self.quick("end", "SessionEnd", session=f"old-{n}")
        self.assertEqual(len(self.kept(elsewhere)), 22)
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": self.cloud.address}})
        self.cloud.hook_status = 503
        with unhurried():
            *_, own = self.quick("end", "SessionEnd", session="mine")
        self.assertEqual(self.kept(self.cloud.address), [own])
        self.cloud.hook_status = 200
        self.codex_start(session="s-2")
        self.assertEqual(self.kept(self.cloud.address), [])          # its own, whatever another service holds
        self.assertEqual(len(self.kept(elsewhere)), 22)              # and those wait for theirs

    def test_one_event_kept_for_two_services_is_two_files(self):
        elsewhere = a_closed_address()
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": elsewhere}})
        *_, event_id = self.quick("turn", "Interrupt", turn_id="t-1")
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": self.cloud.address}})
        self.cloud.hook_status = 503
        with unhurried():
            *_, again = self.quick("turn", "Interrupt", turn_id="t-1")
        self.assertEqual(again, event_id)                            # the same event, word for word
        self.assertEqual((self.kept(elsewhere), self.kept(self.cloud.address)), ([event_id], [event_id]))
        self.cloud.hook_status = 200
        self.codex_start(session="s-2")
        self.assertEqual((self.kept(elsewhere), self.kept(self.cloud.address)), ([event_id], []))

    def test_once_a_sessions_event_is_not_taken_its_later_events_wait_behind_it(self):
        self.cloud.start_status = 503
        _code, _printed, started = self.codex_start()               # kept: not taken
        *_, ended = self.quick("end", "SessionEnd")                 # it waits behind its session's start
        self.cloud.asked.clear()
        self.codex_start(session="s-2")                             # the start refused again: the end is not sent
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.kept()[:2], [started, ended])

    def test_at_most_twenty_kept_events_go_with_one_hook(self):
        self.cloud.hook_status = 503
        with unhurried():
            ids = [self.quick("end", "SessionEnd", session=f"s-{n}")[-1] for n in range(bridge.FLUSH_MOST + 1)]
        self.cloud.hook_status = 200
        self.cloud.asked.clear()
        with mock.patch.object(bridge, "FLUSH_SECONDS", 60.0):     # time enough, however slow the computer
            self.codex_start(session="other")
        self.assertEqual(self.sent(), ids[:bridge.FLUSH_MOST])     # the oldest twenty, the oldest first
        self.assertEqual(self.kept(), ids[bridge.FLUSH_MOST:])     # the newest waits for the next hook

    def test_what_the_outbox_sends_takes_its_time_at_most_all_of_it_not_each(self):
        """A service that takes a request and never answers holds the hook FLUSH_SECONDS once, not once an event:
        the first kept event has the whole of the time, and the rest wait for the next hook."""
        self.cloud.hook_status = 503
        with unhurried():
            for n in range(3):
                self.quick("end", "SessionEnd", session=f"s-{n}")
        self.cloud.hook_status = 200
        self.cloud.hook_stall = 30.0
        self.cloud.asked.clear()
        with mock.patch.object(bridge, "FLUSH_SECONDS", 2.0):
            _code, printed, _started = self.codex_start(session="other")
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(len(self.kept()), 3)

    def test_a_wait_that_ends_before_its_time_sends_no_more(self):
        """A timed wait can end a little before its time by time.monotonic(): on Windows it is counted in the
        system's timer ticks, and one run of the suite there sent two kept events where one had the time. Here the
        first kept event's wait ends 250 ms early, more than one can there, so the wait is cut while the request still
        runs even when the cut wait wakes a timer tick late. The hook still sends one: it waits until the clock has
        passed the deadline, and then finds no time left for the next."""
        self.cloud.hook_status = 503
        with unhurried():
            for n in range(3):
                self.quick("end", "SessionEnd", session=f"s-{n}")
        self.cloud.hook_status = 200
        self.cloud.hook_stall = 30.0
        self.cloud.asked.clear()
        with mock.patch.object(bridge, "FLUSH_SECONDS", 2.0), early_wait(bridge, 0.25) as cut:
            _code, printed, _started = self.codex_start(session="other")
        self.assertEqual(len(cut), 1)                       # the first kept event's wait, cut short
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(len(self.kept()), 3)

    def test_a_kept_file_that_names_another_service_is_not_sent(self):
        elsewhere = a_closed_address()
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": elsewhere}})
        *_, event_id = self.quick("end", "SessionEnd")
        found = self.kept_file(event_id)
        own = self.store / "outbox" / hashlib.sha256(self.cloud.address.encode()).hexdigest()[:16]
        own.mkdir(mode=0o700)
        shutil.copy2(found, own / found.name)                       # in this service's folder, still for the other
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": self.cloud.address}})
        self.cloud.asked.clear()
        self.codex_start(session="s-2")
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.kept(self.cloud.address), [event_id])

    def test_a_keychain_that_cannot_be_read_now_keeps_the_event(self):
        settings.write(self.store, {settings.LOCAL: {"token": "keychain", "cloud": self.cloud.address}})
        self.cloud.asked.clear()
        with redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(keychain, "get", side_effect=RuntimeError("the keychain is locked")):
            code, printed, _spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (0, b"{}\n"))                  # nothing lost: said, with status 0
        self.assertIn("could not be read just now (the keychain cannot be read: RuntimeError); it waits in the "
                      "outbox for a later hook.", err.getvalue())
        self.assertEqual(self.cloud.asked, [])
        self.assertEqual(self.kept(), [event_id])

    def test_a_token_file_that_cannot_be_read_now_keeps_the_event_and_says_so(self):
        """There, and not to be read just then (here a folder in its place, which no system reads as a file): the
        event is kept, said on stderr, and goes with a later hook that can read the token. Status 0, since nothing
        is lost. With no copy kept either, it may be lost, and the hook ends with quick.NOT_KEPT."""
        token_file = self.store / local.TOKEN_FILE
        token_file.unlink()
        token_file.mkdir()
        with redirect_stderr(io.StringIO()) as err:
            code, printed, _spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertIn(f"this Codex SessionEnd was not sent, since the token could not be read just now ({token_file} "
                      "cannot be read: ", err.getvalue())
        self.assertIn("it waits in the outbox for a later hook.", err.getvalue())
        self.assertEqual((self.cloud.asked, self.kept()), ([], [event_id]))
        token_file.rmdir()
        token_file.write_text(TOKEN + "\n", encoding="utf-8")
        with unhurried():
            self.codex_start(session="s-2")                                     # a later hook that can read it
        self.assertEqual((self.sent(), self.kept()), ([event_id], []))
        token_file.unlink()
        token_file.mkdir()
        shutil.rmtree(self.store / "outbox")
        self.block_the_outbox()
        with redirect_stderr(io.StringIO()) as err:
            code, printed, _spent, _event_id = self.quick("end", "SessionEnd", session="s-3")
        self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn("could not be kept in the outbox", err.getvalue())
        self.assertIn("so it may be lost.", err.getvalue())

    def test_a_codex_start_whose_token_cannot_be_read_now_is_kept_and_every_hook_says_so(self):
        """Through the hook with time too: a Codex start is kept for a later hook, in its session's order; any
        other event, kept by no one, as when the service is down, is said not sent. Status 0 for both."""
        token_file = self.store / local.TOKEN_FILE
        token_file.unlink()
        token_file.mkdir()
        with redirect_stderr(io.StringIO()) as err:
            code, printed, started = self.codex_start()
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertIn("this Codex SessionStart was not sent, since the token could not be read just now",
                      err.getvalue())
        self.assertEqual((self.cloud.asked, self.kept()), ([], [started]))
        with redirect_stderr(io.StringIO()) as err:
            code, printed = self.hook("turn", {"session_id": "s-1", "hook_event_name": "Stop", "cwd": "/w"})
        self.assertEqual((code, printed), (0, b""))
        self.assertIn("this hook's event was not sent, since the token could not be read just now", err.getvalue())
        self.assertEqual(self.cloud.asked, [])

    # Settings that cannot be read just then: the read is tried again for up to a quarter second. If it still fails, the
    # event is kept aside, the hook says so with status 0, and the event is filed under the Chronicle named when the
    # settings read again, in order. After a remove, nothing is sent.

    def aside(self) -> list[str]:
        """The ids of the events kept aside, for no Chronicle yet, the oldest first."""
        return self.kept(outbox.ASIDE)

    def ids(self, cloud) -> list[str]:
        """The ids of the events a stand-in was asked to take, in the order it was asked."""
        return [json.loads(a["body"])["event_id"] for a in cloud.asked if a["path"].startswith("/hooks/")]

    def test_an_event_kept_aside_while_chronicles_are_switched_goes_to_the_one_switched_to_and_nowhere_else(self):
        """The case that matters most. This computer sends to one Chronicle. A Codex session ends at the moment the
        settings are being replaced to name another, and the hook cannot read them: the end is kept aside. The next
        hook reads the settings, which name the second Chronicle. The end is filed for that one, the hook's line
        says which, and the first never hears of it: not then, not while the second does not take it, and not after
        a switch back."""
        first, second = self.cloud, FakeCloud()
        self.addCleanup(second.close)
        with settings_held(self.store), redirect_stderr(io.StringIO()):
            *_, ended = self.quick("end", "SessionEnd")                         # while the settings are replaced
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": second.address}})     # the switch
        self.assertEqual((first.asked, second.asked, self.aside()), ([], [], [ended]))
        second.end_status = 503                                                 # the second is busy just now
        with unhurried(), redirect_stderr(io.StringIO()) as err:
            code, _printed, started = self.codex_start(session="s-2")           # the next hook reads them
        self.assertEqual(code, 0)
        self.assertEqual(err.getvalue(), "chronicle: 1 Codex event kept aside while the settings could not be read "
                         f"is now filed for the Chronicle at {second.address}, and goes to it in its session's "
                         "order.\n")
        self.assertEqual(self.ids(second), [ended, started])                    # sent there, ahead of the hook's own
        self.assertEqual((self.aside(), self.kept(second.address), self.kept(first.address)), ([], [ended], []))
        self.assertEqual(first.asked, [])
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": first.address}})      # a switch back
        with unhurried(), redirect_stderr(io.StringIO()) as err:
            _code, _printed, back = self.codex_start(session="s-3")
        self.assertEqual((self.ids(first), err.getvalue()), ([back], ""))       # its own start, and nothing else
        self.assertEqual((self.kept(second.address), self.kept(first.address)), ([ended], []))
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": second.address}})
        second.end_status = None
        second.asked.clear()
        with unhurried():
            _code, _printed, again = self.codex_start(session="s-4")
        self.assertEqual(self.ids(second), [ended, again])                      # the second takes it, late at worst
        self.assertEqual((self.kept(), self.ids(first)), ([], [back]))

    def test_settings_that_read_a_moment_later_are_read_again_and_the_event_goes_as_ever(self):
        reads, real = [], place.read_choices

        def held(store):
            reads.append(store)
            return (None, "held just now") if len(reads) < 3 else real(store)
        with mock.patch.object(place, "read_choices", held), unhurried(), redirect_stderr(io.StringIO()) as err:
            code, printed, _spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed, err.getvalue()), (0, b"{}\n", ""))
        self.assertEqual(len(reads), 3)
        self.assertEqual((self.sent(), self.kept()), ([event_id], []))

    def test_settings_that_stay_unreadable_keep_the_event_aside_and_the_hook_says_so(self):
        """Read again for a quarter of a second, and no longer. Then the event is kept aside, its owner's alone, the
        hook says so on stderr, and ends with status 0, since nothing is lost. With no copy kept either, it may be
        lost, and the hook ends with quick.NOT_KEPT."""
        self.assertEqual(place.SETTINGS_SECONDS, 0.25)
        with settings_held(self.store) as where, redirect_stderr(io.StringIO()) as err:
            code, printed, spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertIn("chronicle: this Codex SessionEnd was not sent, since the store folder's settings could not be "
                      f"read just now ({where} cannot be read: ", err.getvalue())
        self.assertTrue(err.getvalue().endswith("); it is kept aside in the outbox, and goes to the Chronicle the "
                                                "settings name once a later hook can read them.\n"), err.getvalue())
        self.assertGreaterEqual(spent, place.SETTINGS_SECONDS)
        self.assertLess(spent, HOOK_BUDGET)
        self.assertEqual((self.cloud.asked, self.aside(), self.kept()), ([], [event_id], [event_id]))
        kept = self.kept_file(event_id)
        entry = json.loads(kept.read_text(encoding="utf-8"))
        self.assertEqual((entry["for"], entry["path"]), ("not known yet", "/hooks/end?surface=codex"))
        self.assertTrue(owner_only(kept))
        shutil.rmtree(self.store / "outbox")
        self.block_the_outbox()
        with settings_held(self.store), redirect_stderr(io.StringIO()) as err:
            code, printed, _spent, _event_id = self.quick("end", "SessionEnd", session="s-3")
        self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn("could not be read just now (", err.getvalue())
        self.assertIn("), and it could not be kept in the outbox (", err.getvalue())
        self.assertTrue(err.getvalue().endswith("so it may be lost.\n"), err.getvalue())

    def test_settings_that_read_and_cannot_be_used_keep_the_event_aside_too(self):
        """A file that is not JSON, not an object, or holds a choice out of shape names no Chronicle either. The
        reason said holds no value from the file."""
        where = self.store / place.SETTINGS_FILE
        good = where.read_bytes()
        for n, (text, why) in enumerate((("{not json", f"{where} is not valid JSON"),
                                         ('["a list"]', f"{where} is not a JSON object of settings"),
                                         (json.dumps({"local": {"token": "s3cret-value"}}),
                                          "local token must be one of file, keychain: where the token is kept, never "
                                          "the token"))):
            with self.subTest(why=why), redirect_stderr(io.StringIO()) as err:
                where.write_text(text, encoding="utf-8")
                code, printed, _spent, event_id = self.quick("end", "SessionEnd", session=f"s-{n}")
                self.assertEqual((code, printed), (0, b"{}\n"))
                self.assertIn(f"could not be read just now ({why}); it is kept aside", err.getvalue())
                self.assertNotIn("s3cret-value", err.getvalue())
                self.assertIn(event_id, self.aside())
        where.write_bytes(good)
        self.assertEqual(self.cloud.asked, [])
        with unhurried(), redirect_stderr(io.StringIO()) as err:
            self.codex_start(session="s-9")
        self.assertIn("chronicle: 3 Codex events kept aside while the settings could not be read are now filed for the "
                      f"Chronicle at {self.cloud.address}, and go to it in their sessions' order.\n", err.getvalue())
        self.assertEqual((len(self.sent()), self.kept()), (3, []))

    def test_a_codex_start_and_an_end_kept_aside_go_in_the_order_they_were_kept(self):
        """Through the hook with time too: a Codex start is kept aside, in its session's order, and any other event,
        kept by no one, as when the service is down, is said not sent. Status 0 for each. The next hook that reads
        the settings files both and sends them, the start first, ahead of its own event."""
        with settings_held(self.store), redirect_stderr(io.StringIO()) as err:
            code, printed, started = self.codex_start()
            self.assertEqual((code, printed), (0, b"{}\n"))
            self.assertIn("chronicle: this Codex SessionStart was not sent, since the store folder's settings could "
                          "not be read just now (", err.getvalue())
            self.assertIn("; it is kept aside in the outbox", err.getvalue())
            *_, ended = self.quick("end", "SessionEnd")
            said = len(err.getvalue())
            code, printed = self.hook("turn", {"session_id": "s-9", "hook_event_name": "Stop", "cwd": "/w"})
            self.assertEqual((code, printed), (0, b""))
            self.assertIn("chronicle: this hook's event was not sent, since the store folder's settings could not be "
                          "read just now (", err.getvalue()[said:])
        self.assertEqual((self.cloud.asked, self.aside()), ([], [started, ended]))
        with unhurried(), redirect_stderr(io.StringIO()) as err:
            _code, _printed, other = self.codex_start(session="s-2")
        self.assertEqual(err.getvalue(), "chronicle: 2 Codex events kept aside while the settings could not be read "
                         f"are now filed for the Chronicle at {self.cloud.address}, and go to it in their sessions' "
                         "order.\n")
        self.assertEqual(self.ids(self.cloud), [started, ended, other])
        self.assertEqual(self.kept(), [])

    def test_a_quick_hook_files_what_was_kept_aside_says_which_and_sends_only_its_own(self):
        """An Interrupt or a SessionEnd that reads the settings files what was kept aside too, and says which
        Chronicle. It has no time to send it: the next hook with time does. An event of the same session waits behind
        the one filed, and goes after it."""
        with settings_held(self.store), redirect_stderr(io.StringIO()):
            *_, ended = self.quick("end", "SessionEnd", session="s-1")
        with unhurried(), redirect_stderr(io.StringIO()) as err:
            code, _printed, _spent, other = self.quick("turn", "Interrupt", session="s-2", turn_id="t-2")
        self.assertEqual((code, err.getvalue()), (0, "chronicle: 1 Codex event kept aside while the settings could "
                                                  f"not be read is now filed for the Chronicle at "
                                                  f"{self.cloud.address}, and goes to it in its session's order.\n"))
        self.assertEqual((self.sent(), self.aside(), self.kept(self.cloud.address)), ([other], [], [ended]))
        with unhurried(), redirect_stderr(io.StringIO()) as err:
            *_, same = self.quick("turn", "Interrupt", session="s-1", turn_id="t-3")
        self.assertEqual((self.sent(), err.getvalue()), ([other], ""))          # behind its session's end
        with unhurried():
            self.codex_start(session="s-4")
        self.assertEqual((self.sent(), self.kept()), ([other, ended, same], []))

    def test_a_quick_hook_that_files_says_so_first_and_then_what_it_says_of_its_own_event(self):
        """Which Chronicle the events kept aside went to is said whatever the hook says of its own event, and before
        it. Here the token cannot be read just then: the hook's own event is kept and said not sent, with status 0.
        Both go once a later hook can read the token, in the order they were kept."""
        with settings_held(self.store), redirect_stderr(io.StringIO()):
            *_, ended = self.quick("end", "SessionEnd", session="s-1")
        token_file = self.store / local.TOKEN_FILE
        token_file.unlink()
        token_file.mkdir()
        with redirect_stderr(io.StringIO()) as err:
            code, _printed, _spent, other = self.quick("turn", "Interrupt", session="s-2", turn_id="t-2")
        filed, own, end = err.getvalue().split("\n")
        self.assertEqual((code, end), (0, ""))
        self.assertEqual(filed, quick.filed_message(1, self.cloud.address))
        self.assertIn(f"the Chronicle at {self.cloud.address}", filed)
        self.assertTrue(own.startswith("chronicle: this Codex Interrupt was not sent, since the token could not be "
                                       f"read just now ({token_file} cannot be read: "), own)
        self.assertEqual((self.cloud.asked, self.aside(), self.kept(self.cloud.address)), ([], [], [ended, other]))
        token_file.rmdir()
        token_file.write_text(TOKEN + "\n", encoding="utf-8")
        with unhurried():
            self.codex_start(session="s-4")
        self.assertEqual((self.sent(), self.kept()), ([ended, other], []))

    def test_a_quick_hook_that_files_and_cannot_keep_its_own_event_says_both_and_ends_with_not_kept(self):
        """The filed line does not change how the hook ends: an event of its own that could not be kept is said after
        it, and the hook ends with quick.NOT_KEPT as it would with nothing filed."""
        with settings_held(self.store), redirect_stderr(io.StringIO()):
            *_, ended = self.quick("end", "SessionEnd", session="s-1")
        with mock.patch.object(outbox, "keep", side_effect=outbox.NotKept("no room on the disk")), unhurried(), \
                redirect_stderr(io.StringIO()) as err:
            code, _printed, _spent, other = self.quick("turn", "Interrupt", session="s-2", turn_id="t-2")
        filed, own, end = err.getvalue().split("\n")
        self.assertEqual((code, end), (quick.NOT_KEPT, ""))
        self.assertEqual(filed, quick.filed_message(1, self.cloud.address))
        self.assertIn("could not be kept in the outbox (no room on the disk)", own)
        self.assertEqual((self.sent(), self.aside(), self.kept(self.cloud.address)), ([other], [], [ended]))

    def test_after_a_remove_nothing_kept_aside_is_filed_or_sent_and_it_stays(self):
        with settings_held(self.store), redirect_stderr(io.StringIO()):
            *_, ended = self.quick("end", "SessionEnd")
        self.assertEqual(self.command("cloud", "remove")[0], 0)
        with redirect_stderr(io.StringIO()) as err:
            self.hook("start")
            self.codex_start(session="s-2")
            self.quick("turn", "Interrupt", session="s-3")
        self.assertEqual((self.cloud.asked, self.aside(), self.kept(), err.getvalue()), ([], [ended], [ended], ""))
        self.assertEqual(self.set_up()[0], 0)                                   # set up again: named again
        self.cloud.asked.clear()
        with unhurried(), redirect_stderr(io.StringIO()) as err:
            self.codex_start(session="s-4")
        self.assertIn(f"is now filed for the Chronicle at {self.cloud.address}", err.getvalue())
        self.assertEqual((self.sent(), self.kept()), ([ended], []))

    def test_an_event_still_kept_aside_holds_its_sessions_later_events_behind_it(self):
        """One that cannot be moved just now stays aside for the next hook, nothing is said of it, and none of its
        session's later events goes ahead of it, from a quick hook or from one with time. Another session's goes."""
        with settings_held(self.store), redirect_stderr(io.StringIO()):
            *_, ended = self.quick("end", "SessionEnd", session="s-1")
        with aside_held(self.store), unhurried(), redirect_stderr(io.StringIO()) as err:
            *_, same = self.quick("turn", "Interrupt", session="s-1", turn_id="t-2")
            *_, other = self.quick("turn", "Interrupt", session="s-2", turn_id="t-3")
            self.codex_start(session="s-3")
        self.assertEqual((err.getvalue(), self.sent()), ("", [other]))
        self.assertEqual((self.aside(), self.kept(self.cloud.address)), ([ended], [same]))
        with unhurried():
            self.codex_start(session="s-4")                                     # it can be moved now
        self.assertEqual((self.sent(), self.kept()), ([other, ended, same], []))

    def test_an_end_still_kept_aside_when_its_session_resumes_is_marked_older(self):
        """A resume goes at once all the same. An end of its session that is still kept aside is older than it, as
        one waiting in the Chronicle's own folder is: marked so, it closes nothing when it lands, and holds none of
        its session's later events back."""
        with settings_held(self.store), redirect_stderr(io.StringIO()):
            *_, ended = self.quick("end", "SessionEnd", session="s-1")
        with aside_held(self.store), unhurried():
            _code, printed, resumed = self.codex_start(session="s-1", source="resume")
            self.assertIn("The journal", printed.decode())
            self.assertTrue(self.kept_file(ended).name.endswith(".older.json"))
            *_, later = self.quick("turn", "Interrupt", session="s-1", turn_id="t-2")
        self.assertEqual((self.ids(self.cloud), self.aside()), ([resumed, later], [ended]))
        self.cloud.asked.clear()
        with unhurried():
            self.codex_start(session="s-2")
        self.assertEqual([a["path"] for a in self.cloud.asked][0], "/hooks/end?surface=codex&older=1")
        self.assertEqual(self.kept(), [])

    def test_a_hook_reads_its_settings_once(self):
        """What a hook does with its event rests on one reading of the settings: the token's place, whether Chronicle
        was removed, and where it sends are never read a second time, a moment later, from a file that may have
        changed."""
        reads, real = [], local.chosen

        def counted(store):
            reads.append(store)
            return real(store)
        with mock.patch.object(local, "chosen", counted), unhurried():
            self.assertEqual(self.hook("start")[0], 0)
            self.assertEqual(self.codex_start(session="s-2")[0], 0)
            self.assertEqual(self.hook("turn", {"session_id": "s-1", "hook_event_name": "Stop", "cwd": "/w"})[0], 0)
        self.assertEqual(len(reads), 3)
        self.assertEqual(len(self.cloud.asked), 3)

    def test_connect_md_says_what_a_hook_does_when_the_settings_cannot_be_read(self):
        text = " ".join((Path(__file__).resolve().parent.parent / "docs" / "connect-details.md").read_text("utf-8").split())
        for said in ("**Settings that cannot be read just then.**", "reads them again for a quarter of a second",
                     "kept aside", "the Chronicle the settings name then", "says which Chronicle",
                     "After `chronicle local remove` or `chronicle cloud remove`, nothing kept aside is filed or sent",
                     "ends with status 0"):
            self.assertIn(said, text)

    def test_with_no_home_folder_the_keychain_entry_cannot_be_named_and_that_is_said(self):
        """Which store folder is the usual one, whose token keeps the name it always had, takes the home folder to
        tell. With none to be found that is said, by a command as by a hook, and a hook's event is kept for later."""
        settings.write(self.store, {settings.LOCAL: {"token": "keychain", "cloud": self.cloud.address}})
        with mock.patch("pathlib.Path.home", side_effect=RuntimeError("Could not determine home directory.")):
            with self.assertRaises(place.NoHome):
                place.token_name(self.store)
            with self.assertRaises(local.LocalError) as caught:
                local.read_token(self.store)
            with redirect_stderr(io.StringIO()) as err:
                code, printed, _spent, event_id = self.quick("end", "SessionEnd")
        self.assertIn("no home folder can be found", str(caught.exception))
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertIn("could not be read just now (no home folder can be found", err.getvalue())
        self.assertEqual(self.kept(), [event_id])

    def test_a_keychain_that_does_not_answer_holds_the_hook_no_longer_than_its_time(self):
        """The keychain's answer has only as long as the request may wait to go out: then the hook ends, says so,
        and the event waits in the outbox."""
        settings.write(self.store, {settings.LOCAL: {"token": "keychain", "cloud": self.cloud.address}})

        def never_answers(name):
            time.sleep(10)
            return TOKEN

        with redirect_stderr(io.StringIO()) as err, mock.patch.object(keychain, "get", never_answers):
            code, printed, spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertLessEqual(spent, HOOK_BUDGET)
        self.assertIn("(the keychain did not answer in time); it waits in the outbox", err.getvalue())
        self.assertEqual(self.kept(), [event_id])

    def test_an_event_not_kept_has_the_hooks_whole_time_for_its_request_to_go_out(self):
        """With no copy kept, its request may go out as late as QUICK_HOOK_SECONDS and QUICK_ANSWER_SECONDS in all
        from the hook's start, and the hook waits for it and for the answer; a kept event's request has
        QUICK_HOOK_SECONDS alone (the test before). The times are made long here, so that only that rule tells."""
        self.block_the_outbox()
        real = web.request

        def late(*args, **kwargs):
            time.sleep(2.5)                         # out after QUICK_HOOK_SECONDS, well before the two in all
            return real(*args, **kwargs)

        with redirect_stderr(io.StringIO()) as err, mock.patch("parsica_chronicle.web.request", late), \
                mock.patch.multiple(quick, QUICK_HOOK_SECONDS=1.0, QUICK_ANSWER_SECONDS=5.0):
            code, printed, spent, _event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn("the service took it", err.getvalue())                # waited for, and answered
        self.assertGreaterEqual(spent, 2.5)

    def test_an_event_the_service_refuses_waits_before_it_is_sent_again(self):
        """An answer that refuses the event itself, a 4xx other than 401, 403, 408 and 429, leaves it kept, and it
        waits before it is sent again: as long again as it had waited when it was refused, an hour at most. Its
        session's later events wait behind it."""
        self.cloud.hook_status = 400
        with unhurried():
            *_, refused = self.quick("turn", "Interrupt", session="old", turn_id="t-1")
        self.age(refused, 600)                                      # kept ten minutes ago
        self.cloud.asked.clear()
        self.codex_start(session="s-2")                             # sent again, refused again: it waits ten minutes
        self.assertEqual(self.sent(), [refused])
        self.cloud.hook_status = 200
        with unhurried():
            *_, ended = self.quick("end", "SessionEnd", session="old")   # it waits behind the Interrupt
        self.cloud.asked.clear()
        self.codex_start(session="s-3")
        self.assertEqual(self.sent(), [])                           # within the ten minutes neither is sent
        self.assertEqual(self.kept(), [refused, ended])             # and both are kept
        waits_until = self.kept_file(refused).stat().st_mtime
        self.assertAlmostEqual(waits_until - time.time(), 600, delta=120)

    def test_an_event_that_waits_is_not_sent_when_codex_sends_it_again(self):
        self.cloud.hook_status = 400
        with unhurried():
            *_, refused = self.quick("turn", "Interrupt", turn_id="t-1")
        self.age(refused, 600)
        self.codex_start(session="s-2")                             # refused again: it waits ten minutes
        self.cloud.asked.clear()
        with unhurried():
            self.quick("turn", "Interrupt", turn_id="t-1")          # the same event, word for word
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.kept(), [refused])

    def test_a_busy_or_unreachable_service_does_not_make_an_event_wait(self):
        """A token not taken (401, 403), a service busy or down (408, 429, a 5xx) or no answer says nothing about the
        event: it is sent again by the very next hook with time."""
        for status in (401, 403, 408, 429, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.cloud.hook_status = status
                with unhurried():
                    *_, event_id = self.quick("end", "SessionEnd", session=f"s-{status}")
                self.age(event_id, 600)
                self.codex_start(session="other")                   # the same answer again
                self.cloud.hook_status = 200
                self.cloud.asked.clear()
                self.codex_start(session="other")
                self.assertEqual(self.sent(), [event_id])
                self.assertEqual(self.kept(), [])

    def test_events_that_wait_do_not_crowd_out_the_ones_behind_them(self):
        """At most twenty events go with one hook, and one that waits is not among them: refused events at the head
        of the outbox never keep newer ones from being sent."""
        self.cloud.hook_status = 400
        with unhurried():
            refused = [self.quick("end", "SessionEnd", session=f"old-{n}")[-1] for n in range(bridge.FLUSH_MOST)]
        for event_id in refused:
            self.age(event_id, 600)
        with mock.patch.object(bridge, "FLUSH_SECONDS", 60.0):
            self.codex_start(session="s-2")                         # each refused again: each waits ten minutes
        self.cloud.hook_status = 503
        with unhurried():
            *_, fresh = self.quick("end", "SessionEnd", session="new")
        self.cloud.hook_status = 200
        self.cloud.asked.clear()
        with mock.patch.object(bridge, "FLUSH_SECONDS", 60.0):
            self.codex_start(session="s-3")
        self.assertEqual(self.sent(), [fresh])
        self.assertEqual(self.kept(), refused)

    def test_what_waits_never_keeps_a_hook_from_its_own_request(self):
        self.cloud.hook_status = 503
        with unhurried():
            *_, event_id = self.quick("end", "SessionEnd")
        self.cloud.hook_status = 200
        with mock.patch("parsica_chronicle.outbox.read", side_effect=RuntimeError("a file that cannot be read")):
            _code, printed, _started = self.codex_start(session="s-2")
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
        self.assertEqual(self.kept(), [event_id])

    def test_a_store_folder_of_any_length_keeps_its_events_inside_windows_260_characters(self):
        """The Windows check's case, on every system: a store folder too long for its outbox's paths, where every
        file operation here refuses a path of 260 characters or more, as Windows does without long paths. The end is
        kept all the same, marked older when its session resumes, then sent and taken out."""
        self.store = self.long_store(200)
        self.cloud.hook_status = 503
        with windows_path_limit() as seen:
            with unhurried():
                *_, ended = self.quick("end", "SessionEnd")                    # kept: the service was busy
            self.assertEqual(self.kept(), [ended])
            self.codex_start(source="resume")                                 # refused again, and marked older
            self.cloud.hook_status = 200
            self.cloud.asked.clear()
            self.codex_start(session="s-2")
            self.assertEqual([a["path"] for a in self.cloud.asked if a["path"].startswith("/hooks/end")],
                             ["/hooks/end?surface=codex&older=1"])
            self.assertEqual(self.kept(), [])
        self.assertLess(seen["longest"], 260)

    def test_with_no_home_folder_a_long_store_folders_events_are_said_and_still_sent(self):
        """A store folder too long for its own outbox, and no home folder to be found: nowhere to keep an event. The
        end and the start are sent all the same, each said on stderr; the end ends with quick.NOT_KEPT, and the start,
        which the service took, prints its journal."""
        self.store = self.long_store(200)
        self.cloud.asked.clear()
        with mock.patch("pathlib.Path.home", side_effect=RuntimeError("Could not determine home directory.")):
            with redirect_stderr(io.StringIO()) as err:
                code, printed, _spent, ended = self.quick("end", "SessionEnd")
            self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
            self.assertIn("could not be kept", err.getvalue())
            self.assertIn("home folder", err.getvalue())
            with redirect_stderr(io.StringIO()) as err:
                code, printed, started = self.codex_start(session="s-2")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
            self.assertIn("could not be kept", err.getvalue())
        sent = [json.loads(a["body"])["event_id"] for a in self.cloud.wait_for(2)]
        self.assertEqual(sent, [ended, started])

    def test_the_hook_ends_within_its_budget_at_the_worst(self):
        """At the worst, an event the hook cannot keep, to a service that takes the request and never answers, with
        the hook's own times as they ship, nothing patched: it ends within HOOK_BUDGET of its start, and says so."""
        self.block_the_outbox()
        self.cloud.stall = 30.0
        with redirect_stderr(io.StringIO()) as err:
            code, printed, spent, _event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn("it may be lost", err.getvalue())
        self.assertLessEqual(spent, HOOK_BUDGET + 0.2)

        def slow_disk(*args, **kwargs):                 # keeping takes half a second, and fails: counted all the same
            time.sleep(0.5)
            raise quick.outbox.NotKept("a slow disk")

        with redirect_stderr(io.StringIO()), mock.patch("parsica_chronicle.outbox.keep", slow_disk):
            _code, _printed, spent, _event_id = self.quick("end", "SessionEnd", session="s-2")
        self.assertLessEqual(spent, HOOK_BUDGET + 0.2)

    def test_a_kept_event_whose_request_is_not_out_in_time_waits_for_the_next_hook(self):
        """The request of a kept event has until QUICK_HOOK_SECONDS from the hook's start to go out: one that has not
        by then is left to finish on its own, and the event waits in the outbox for the next hook with time."""
        def never_out(address, token, method, path, body=None, *, session=None, timeout=60.0, sent=None):
            time.sleep(10)                              # the request never says it is out

        with mock.patch("parsica_chronicle.web.request", never_out):
            code, printed, spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertLessEqual(spent, HOOK_BUDGET - 0.1)                   # given up when the request had to be out
        self.assertEqual(self.kept(), [event_id])

    def test_the_whole_hook_command_leaves_room_in_codexs_3_seconds(self):
        """The command Codex runs, as it runs it on this system (codex.hook_command: PowerShell on Windows), timed
        from its launch to its exit at the worst: an event it cannot keep, to a service that never answers. It ends
        at least half a second inside Codex's 3, and no more than HOOK_BUDGET, and a little, after the same command
        on this machine when it has nothing to wait for.

        A launch's time on a shared machine varies, and only upward: a slow start adds to it, and nothing takes from
        it. So the hook's share is the quickest of three launches at the worst less the quickest of three with
        nothing to wait for, and one slow start cannot move it. Codex's limit holds the first launch at the worst,
        as it always has.

        Each launch at the worst is the first on a store of its own, set up as this case's is, so what only a
        store's first hook pays is in all three, and in the hook's share. What one launch pays once on a machine,
        whatever its store, looks from outside like a slow start: only Codex's limit holds that."""
        stores = [self.store] + [self.home / f"store-{n}" for n in (2, 3)]
        for store in stores[1:]:
            self.assertEqual(self.set_up(store=store)[0], 0)
        for store in stores:
            self.block_the_outbox(store)
        self.cloud.stall = 30.0
        raw = {"session_id": "s-1", "hook_event_name": "SessionEnd", "cwd": "/work/chronicle", "reason": "exit"}
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parent.parent / "src"),
               "HOME": str(self.home), "USERPROFILE": str(self.home)}           # this test's own home folder

        def whole(store: Path) -> tuple[float, int]:
            began = time.monotonic()
            done = subprocess.run(codex.hook_command("end", store), shell=True, input=json.dumps(raw).encode(),
                                  capture_output=True, env=env, timeout=60)
            return time.monotonic() - began, done.returncode

        idle = self.home / "not-set-up"                          # nothing to send there: the launch alone
        idle.mkdir()
        quickest = min(whole(idle)[0] for _ in range(3))
        worst, code = whole(self.store)
        self.assertEqual(code, quick.NOT_KEPT)
        self.assertLessEqual(worst, CODEX_SECONDS - 0.5)
        again = [whole(store) for store in stores[1:]]                   # the first hook on each other store
        self.assertEqual([ended for _spent, ended in again], [quick.NOT_KEPT] * 2)
        steadiest = min([worst] + [spent for spent, _ended in again])
        self.assertLessEqual(steadiest - quickest, HOOK_BUDGET + 0.3)

    def test_a_keep_that_fails_is_said_and_the_hook_waits_for_the_answer(self):
        """With no copy kept, the hook waits for the service's answer as long as it has, and says what happened
        on stderr, ending with a status Codex reports and no session stops for (quick.NOT_KEPT)."""
        self.block_the_outbox()
        for stall, seconds, says in ((1.0, 10.0, "the service took it"), (30.0, 0.5, "it may be lost")):
            with self.subTest(says=says):
                self.cloud.stall = stall
                before = len(self.cloud.asked)
                err = io.StringIO()
                with redirect_stderr(err), mock.patch("parsica_chronicle.quick.QUICK_HOOK_SECONDS", seconds), \
                        mock.patch("parsica_chronicle.quick.QUICK_ANSWER_SECONDS", 0.0):
                    code, printed, _spent, _event_id = self.quick("end", "SessionEnd", session=f"s-{stall}")
                self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
                self.assertIn("could not be kept", err.getvalue())
                self.assertIn(says, err.getvalue())
                self.cloud.wait_for(before + 1)                                 # it was sent all the same

    def test_the_hook_command_says_so_when_it_cannot_keep_an_event(self):
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": a_closed_address()}})
        self.block_the_outbox()
        raw = {"session_id": "s-1", "hook_event_name": "Interrupt", "cwd": "/work/chronicle", "turn_id": "t-1"}
        source = Path(__file__).resolve().parent.parent / "src"
        done = subprocess.run([sys.executable, "-m", "parsica_chronicle", "hook", "turn", "--surface", "codex",
                               "--store", str(self.store)], input=json.dumps(raw).encode(), capture_output=True,
                              env={**os.environ, "PYTHONPATH": str(source), "HOME": str(self.home),
                                   "USERPROFILE": str(self.home)}, timeout=120)
        self.assertEqual((done.returncode, done.stdout), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn(b"could not be kept", done.stderr)
        self.assertIn(b"it may be lost", done.stderr)

    def test_an_event_neither_kept_nor_sent_is_said(self):
        """Not kept, and not sent either, since the code that sends it cannot load, or the keychain cannot be read
        now: lost, and said so, never silent."""
        self.block_the_outbox()
        with redirect_stderr(io.StringIO()) as err, mock.patch.dict(sys.modules, {"parsica_chronicle.web": None}):
            code, printed, _spent, _event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn("it may be lost", err.getvalue())
        settings.write(self.store, {settings.LOCAL: {"token": "keychain", "cloud": self.cloud.address}})
        with redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(keychain, "get", side_effect=RuntimeError("the keychain is locked")):
            code, printed, _spent, _event_id = self.quick("end", "SessionEnd", session="s-2")
        self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn("it may be lost", err.getvalue())

    def test_a_start_that_cannot_be_kept_is_said(self):
        """A start goes on with its journal when the service takes it, and says on stderr that it was not kept; one
        the service did not take ends with quick.NOT_KEPT, since it has no copy to send again."""
        self.block_the_outbox()
        err = io.StringIO()
        with redirect_stderr(err):
            code, printed, _started = self.codex_start()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
        self.assertIn("could not be kept", err.getvalue())
        self.assertIn("the service took it", err.getvalue())
        self.cloud.start_status = 503
        err = io.StringIO()
        with redirect_stderr(err):
            code, printed, _started = self.codex_start(session="s-2")
        self.assertEqual((code, printed), (quick.NOT_KEPT, b"{}\n"))
        self.assertIn("it may be lost", err.getvalue())

    def test_an_end_that_cannot_be_marked_older_is_said(self):
        self.cloud.hook_status = 503
        with unhurried():
            self.quick("end", "SessionEnd")
        err = io.StringIO()
        with redirect_stderr(err), mock.patch("parsica_chronicle.outbox.mark_older", return_value=None):
            code, printed, _resumed = self.codex_start(source="resume")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal")
        self.assertIn("could not be marked older", err.getvalue())

    def test_a_quick_event_is_kept_before_the_code_that_sends_it_is_loaded(self):
        """The hook keeps the event before it loads anything heavy, the code that sends it among them: with that
        code unable to load, the event is kept all the same, for the next hook."""
        with mock.patch.dict(sys.modules, {"parsica_chronicle.web": None}):
            code, printed, _spent, event_id = self.quick("end", "SessionEnd")
        self.assertEqual((code, printed), (0, b"{}\n"))
        self.assertEqual(self.kept(), [event_id])

    def test_the_hook_command_loads_none_of_the_programs_heavy_parts_for_a_quick_event(self):
        """python -m parsica_chronicle hook, as Codex runs it for an Interrupt or a SessionEnd, keeps and sends the
        event with the standard library and the hook's own small modules: Codex counts the program's start in the
        3 seconds it gives these, so nothing else of the program is loaded."""
        settings.write(self.store, {settings.LOCAL: {"token": "file", "cloud": a_closed_address()}})
        raw = {"session_id": "s-1", "hook_event_name": "SessionEnd", "cwd": "/work/chronicle", "reason": "exit"}
        source = Path(__file__).resolve().parent.parent / "src"
        # python -v names each module as it loads, however it is loaded: -X importtime misses the ones loaded through
        # importlib, as the hook loads the code that sends
        done = subprocess.run([sys.executable, "-v", "-m", "parsica_chronicle", "hook", "end",
                               "--surface", "codex", "--store", str(self.store)], input=json.dumps(raw).encode(),
                              capture_output=True, timeout=120,
                              env={**os.environ, "PYTHONPATH": str(source), "HOME": str(self.home),
                                   "USERPROFILE": str(self.home)})
        self.assertEqual((done.returncode, done.stdout), (0, b"{}\n"))
        loaded = set(re.findall(r"^import '([\w.]+)'", done.stderr.decode(errors="replace"), re.MULTILINE))
        heavy = {f"parsica_chronicle.{name}" for name in ("bridge", "local", "remote", "settings", "providers",
                                                          "config", "backup", "store", "llm", "keychain", "codex")}
        self.assertEqual(loaded & heavy, set())
        self.assertIn("parsica_chronicle.web", loaded)          # it did send, and the list holds what importlib loads
        [kept] = self.kept()
        body = json.loads(self.kept_file(kept).read_text(encoding="utf-8"))["body"]
        self.assertEqual({k: v for k, v in body.items() if k not in ("at", "event_id")},
                         {k: v for k, v in bridge.codex_event(raw).items() if k not in ("at", "event_id")})

    def test_after_remove_nothing_is_sent_and_a_session_is_told_why(self):
        self.assertEqual(self.command("cloud", "remove")[0], 0)
        answer = json.loads(bridge.Bridge(self.store).handle(line(LIST)))
        self.assertEqual(answer["error"]["message"], bridge.removed_cloud_tools())
        code, printed = self.hook("start")
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], bridge.REMOVED_NOTE)
        self.assertEqual(self.cloud.asked, [])

    def test_local_modes_commands_point_to_the_cloud_ones(self):
        for words, says in ((("local", "start"), "chronicle cloud status"), (("local", "status"), "chronicle cloud status"),
                            (("local", "remove"), "chronicle cloud remove"), (("local", "open"), "/journal.md"),
                            (("local", "setup"), "first run chronicle cloud remove")):
            with self.subTest(words=words):
                code, out, err = self.command(*words)
                self.assertEqual(code, 2)
                self.assertIn(says, err)
        self.assertEqual(local.chosen(self.store)["cloud"], self.cloud.address)

    def test_local_setup_takes_a_removed_cloud_folder_over_and_forgets_its_token(self):
        self.assertEqual(self.command("cloud", "remove")[0], 0)
        with mock.patch.object(local, "_bring_up", lambda store, entry: True), \
                mock.patch.object(local, "port_is_free", lambda port: True), \
                mock.patch.object(local, "ask", lambda *a, **k: ("down", {})):
            code, out, err = self.command("local", "setup", "--token-store", "file", "--backups", "manual",
                                          "--no-login-start")
        self.assertEqual(code, 0, err)
        self.assertIsNone(local.cloud_address(self.store))
        self.assertNotEqual(local.read_token(self.store), TOKEN)                # its own token, not the cloud's
        self.assertIn("no longer connects to the Chronicle in the cloud", out)


class StatusBackupRemoveTests(RemoteCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.set_up()[0], 0)

    def test_status_says_a_count_of_one_in_the_singular(self):
        """A real run on Fly.io read "0 records and 1 journal entries"."""
        for counts, holds in (({"records": 1, "journal": 1}, "1 record and 1 journal entry"),
                              ({"records": 0, "journal": 1}, "0 records and 1 journal entry"),
                              ({"records": 1, "journal": 0}, "1 record and 0 journal entries"),
                              ({"records": 12, "journal": 2}, "12 records and 2 journal entries")):
            with self.subTest(counts=counts):
                self.cloud.counts = counts
                code, out, err = self.command("cloud", "status")
                self.assertEqual(code, 0, err)
                self.assertRegex(out, rf"(?m)^  Holds +{holds}$")

    def test_status_says_whether_it_answers_takes_the_token_and_what_it_holds(self):
        code, out, err = self.command("cloud", "status")
        self.assertEqual(code, 0, err)
        self.assertIn("yes, Chronicle 1.0.0, and it takes this computer's token", out)
        self.assertIn("3 records and 2 journal entries", out)
        self.assertIn("4 daily and 1 asked for", out)
        self.cloud.token = "changed-" + TOKEN
        code, out, err = self.command("cloud", "status")
        self.assertEqual(code, 1)
        self.assertIn("chronicle cloud setup --new-token", out)

    def test_status_counts_the_copies_made_before_a_layout_change_too(self):
        """A real run on Fly.io: the copies line read "2 daily and 0 asked for; the newest
        chronicle-2026-12-03T221610Z-before-layout-25.db", naming as the newest a copy of a kind it did not count.
        /health has counted that kind all along (before_layout_change); the line now says it, and each count of one in
        the singular. A service from before the count was sent says the line as it did."""
        before = "chronicle-2026-12-03T221610Z-before-layout-25.db"
        for copies, said in (
                ({"daily": 2, "asked": 0, "before_layout_change": 1, "newest": before},
                 f"2 daily, 0 asked for and 1 made before a layout change; the newest {before}"),
                ({"daily": 1, "asked": 1, "before_layout_change": 3, "newest": before},
                 f"1 daily, 1 asked for and 3 made before a layout change; the newest {before}"),
                ({"daily": 4, "asked": 1, "before_layout_change": 0, "newest": "chronicle-2026-11-30.db"},
                 "4 daily, 1 asked for and 0 made before a layout change; the newest chronicle-2026-11-30.db"),
                ({"daily": 0, "asked": 0, "before_layout_change": 0, "newest": None},
                 "0 daily, 0 asked for and 0 made before a layout change"),
                ({"daily": 4, "asked": 1, "newest": "chronicle-2026-11-30.db"},          # an older service
                 "4 daily and 1 asked for; the newest chronicle-2026-11-30.db")):
            with self.subTest(copies=copies):
                self.cloud.copies = copies
                code, out, err = self.command("cloud", "status")
                self.assertEqual(code, 0, err)
                self.assertRegex(out, rf"(?m)^  Copies in the cloud +{re.escape(said)}$")

    def a_store_file(self) -> bytes:
        """A whole Chronicle store, as the cloud's GET /backup hands one out: one file, nothing left in a log."""
        folder = Path(tempfile.mkdtemp(prefix="chronicle-cloud-store-"))
        Store(folder / "chronicle.db")
        with closing(sqlite3.connect(folder / "chronicle.db")) as db:
            db.execute("VACUUM INTO ?", (str(folder / "whole.db"),))
        return (folder / "whole.db").read_bytes()

    def test_a_copy_is_saved_here_checked_and_owned_by_this_account_alone(self):
        self.cloud.copy = self.a_store_file()
        code, out, err = self.command("cloud", "backup")
        self.assertEqual(code, 0, err)
        [made] = (self.store / "backups").glob("chronicle-*-cloud.db")
        self.assertEqual(made.read_bytes(), self.cloud.copy)
        self.assertTrue(owner_only(made))
        self.assertIn(str(made), out)
        code, out, err = self.command("cloud", "backup")                       # the same second: its own name
        self.assertEqual(code, 0, err)
        self.assertEqual(len(list((self.store / "backups").glob("chronicle-*-cloud.db"))), 2)

    def a_foreign_file(self) -> bytes:
        """Some other program's SQLite file, with a layout number where Chronicle keeps its own."""
        folder = Path(tempfile.mkdtemp(prefix="chronicle-foreign-"))
        with closing(sqlite3.connect(folder / "other.db")) as db:
            db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("INSERT INTO meta VALUES ('schema_version', '21')")
            db.commit()
        return (folder / "other.db").read_bytes()

    def test_every_sqlite_handle_on_the_copy_is_closed_before_it_takes_its_name(self):
        opened, connect, replace = [], sqlite3.connect, os.replace

        def connecting(*args, **kwargs):
            conn = connect(*args, **kwargs)
            opened.append(conn)
            return conn

        def replacing(source, target):
            for conn in opened:                          # Windows renames no file a handle still holds
                with self.assertRaises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")
            return replace(source, target)
        self.cloud.copy = self.a_store_file()
        with mock.patch("sqlite3.connect", connecting), mock.patch.object(remote.os, "replace", replacing):
            code, out, err = self.command("cloud", "backup")
        self.assertEqual(code, 0, err)
        self.assertTrue(opened)

    def test_two_copies_at_once_never_share_a_name(self):
        folder = Path(tempfile.mkdtemp(prefix="chronicle-names-"))
        names = [remote._claim_name(folder) for _ in range(3)]
        self.assertEqual(len(set(names)), 3)
        self.assertTrue(all(name.exists() for name in names))     # each taken as it was given

    def test_the_working_file_is_removed_however_the_command_ends(self):
        self.cloud.copy = self.a_store_file()
        with mock.patch.object(remote, "_quick_check", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.command("cloud", "backup")
        self.assertEqual([p.name for p in (self.store / "backups").iterdir()], [])

    def test_a_copy_that_is_not_a_whole_chronicle_store_is_not_kept(self):
        for copy, length, header, says in (
                (b"these are not the pages of a database" * 100, None, None, "cannot be read as a database"),
                (self.a_store_file(), 10 ** 7, None, "did not come through whole"),
                (self.a_foreign_file(), None, None, "not a Chronicle store"),
                (self.a_store_file(), None, "absent", "did not say how long"),
                (self.a_store_file(), None, "many", "did not say how long")):
            with self.subTest(says=says, header=header):
                self.cloud.copy, self.cloud.length, self.cloud.length_header = copy, length, header
                code, out, err = self.command("cloud", "backup")
                self.assertEqual(code, 2)
                self.assertIn(says, err)
                self.assertEqual([p.name for p in (self.store / "backups").iterdir()], [])   # nothing left behind

    def in_the_write_ahead_format(self, copy: bytes) -> bytes:
        """The same database with its file marked for SQLite's write-ahead format and closed, nothing left in a log:
        a copy as some other service, or another way of making it, might hand one out."""
        folder = Path(tempfile.mkdtemp(prefix="chronicle-wal-"))
        (folder / "copy.db").write_bytes(copy)
        with closing(sqlite3.connect(folder / "copy.db")) as db:
            db.execute("PRAGMA journal_mode=WAL")
        made = (folder / "copy.db").read_bytes()
        self.assertEqual(made[18:20], b"\x02\x02")                  # the file's own mark of the write-ahead format
        return made

    def test_a_copy_in_the_write_ahead_format_leaves_nothing_beside_it(self):
        """Kept or refused, a copy in SQLite's write-ahead format leaves nothing in the folder but the copy kept: no
        -wal or -shm file of its working name, on any system."""
        folder = self.store / "backups"
        for kind, copy, wanted in (("a Chronicle store", self.a_store_file(), 0),
                                   ("another program's file", self.a_foreign_file(), 2)):
            with self.subTest(kind=kind):
                self.cloud.copy = self.in_the_write_ahead_format(copy)
                before = {p.name for p in folder.iterdir()} if folder.is_dir() else set()
                code, out, err = self.command("cloud", "backup")
                self.assertEqual(code, wanted, err)
                made = sorted({p.name for p in folder.iterdir()} - before)
                if wanted == 0:
                    self.assertEqual(len(made), 1, made)
                    self.assertRegex(made[0], r"^chronicle-.*-cloud\.db$")
                else:
                    self.assertEqual(made, [])

    def test_the_checks_read_the_copy_alone_and_make_nothing_beside_it(self):
        replace, beside = os.replace, []

        def replacing(source, target):
            working = Path(source)
            beside.extend(p.name for p in working.parent.iterdir() if p.name.startswith(working.name + "-"))
            return replace(source, target)
        self.cloud.copy = self.in_the_write_ahead_format(self.a_store_file())
        with mock.patch.object(remote.os, "replace", replacing):
            code, out, err = self.command("cloud", "backup")
        self.assertEqual(code, 0, err)
        self.assertEqual(beside, [])                    # as the copy takes its name, nothing of SQLite's is beside it

    def test_whatever_sqlite_leaves_beside_the_working_file_is_taken_away_however_the_command_ends(self):
        def leaving_some(path):
            for end in ("-wal", "-shm", "-journal"):
                Path(f"{path}{end}").write_bytes(b"left by a reader")
            return verdict
        for verdict, wanted in (("ok", 0), ("it is not a Chronicle store", 2)):
            with self.subTest(verdict=verdict):
                self.cloud.copy = self.a_store_file()
                with mock.patch.object(remote, "_quick_check", leaving_some):
                    code, out, err = self.command("cloud", "backup")
                self.assertEqual(code, wanted, err)
                left = [p.name for p in (self.store / "backups").iterdir() if not p.name.endswith(remote.COPY_SUFFIX)]
                self.assertEqual(left, [])

    def test_remove_switches_it_off_here_and_keeps_everything(self):
        code, out, err = self.command("cloud", "remove")
        self.assertEqual(code, 0, err)
        self.assertTrue(local.is_removed(self.store))
        self.assertEqual(local.read_token(self.store), TOKEN)
        self.assertEqual(local.cloud_address(self.store), self.cloud.address)
        self.assertIn("is untouched", out)


class PrivateFileTests(unittest.TestCase):
    """A file only its owner can read, from the moment it exists, on every system: the copy's working file and the
    token file, by the same rule (private.py)."""

    def test_a_private_file_is_its_owners_alone_before_anything_is_written(self):
        from parsica_chronicle import private
        path = Path(tempfile.mkdtemp(prefix="chronicle-private-")) / "copy.part"
        fd = private.create(path)
        try:
            self.assertTrue(owner_only(path))
            with self.assertRaises(FileExistsError):    # never one that is there already
                private.create(path)
        finally:
            os.close(fd)

    def test_the_token_file_is_its_owners_alone(self):
        folder = Path(tempfile.mkdtemp(prefix="chronicle-store-"))
        local.keep_token(folder, "file", given=TOKEN)
        self.assertTrue(owner_only(folder / local.TOKEN_FILE))


class KeychainSlotTests(unittest.TestCase):
    def test_each_store_folder_has_its_own_keychain_slot_and_the_usual_one_keeps_its_name(self):
        chain = MemoryKeychain()
        home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        with mock.patch.object(keychain, "BACKEND", chain), \
                mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
            usual, other = home / local.FOLDER, home / "work" / "chronicle-store"
            for folder, token in ((usual, "usual-" + TOKEN), (other, "other-" + TOKEN)):
                folder.mkdir(parents=True)
                local.keep_token(folder, "keychain", given=token)
            self.assertEqual(local.read_token(usual), "usual-" + TOKEN)
            self.assertEqual(local.read_token(other), "other-" + TOKEN)
            self.assertEqual(chain.saved[(keychain.SERVICE, local.TOKEN_NAME)], "usual-" + TOKEN)   # as before
            self.assertEqual(len(chain.saved), 2)


class RealServiceTests(unittest.TestCase):
    """The real service in its cloud form on 127.0.0.1, and this computer's side against it: setup, a tool call
    through the bridge, a session start through the hook, and a copy downloaded."""

    def setUp(self):
        import uvicorn

        from parsica_chronicle.app import create_app

        self.cloud_store = Path(tempfile.mkdtemp(prefix="chronicle-cloud-"))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        app = create_app(make_config(str(self.cloud_store), CHRONICLE_HOST=f"127.0.0.1:{port}"), token_in_address=False)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=self.server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 15)
        self.addCleanup(setattr, self.server, "should_exit", True)
        for _ in range(200):
            if self.server.started:
                break
            time.sleep(0.05)
        self.address = f"http://127.0.0.1:{port}"
        self.store = Path(tempfile.mkdtemp(prefix="chronicle-home-")) / ".chronicle"
        for target, name, value in ((local, "someone_to_ask", lambda: True),
                                    (remote.getpass, "getpass", lambda prompt="": TOKEN)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_setup_then_the_bridge_the_hook_and_a_copy_against_the_real_service(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["cloud", "setup", "--address", self.address, "--token-store", "file", "--store", str(self.store)])
        self.assertEqual(code, 0, err.getvalue())
        talk = bridge.Bridge(self.store)
        talk.handle(line(INIT))
        tools = json.loads(talk.handle(line(LIST)))["result"]["tools"]
        self.assertIn("journal_write", {tool["name"] for tool in tools})
        printed = io.BytesIO()
        self.assertEqual(bridge.hook(self.store, "start", "code", io.BytesIO(json.dumps(START).encode()), printed), 0)
        self.assertIn("Chronicle session", json.loads(printed.getvalue())["hookSpecificOutput"]["additionalContext"])
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            self.assertEqual(main(["cloud", "backup", "--store", str(self.store)]), 0, err.getvalue())
        [made] = (self.store / "backups").glob("chronicle-*-cloud.db")
        with closing(sqlite3.connect(made)) as db:                  # closed when read, not only committed
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertGreaterEqual(db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1)  # the hook's session


if __name__ == "__main__":
    unittest.main()
