"""The bridge (chronicle mcp) and the hook commands (chronicle hook): how a client on one computer reaches the local
service without holding its token.

Home folders and stores are temporary folders only. Most tests give the bridge a stand-in for the service. One
class at the end runs the real bridge as a child process against the real service on this computer's loopback
address, 127.0.0.1, and stops both again; nothing leaves the computer.
"""

import hashlib
import importlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import __version__, bridge, local, outbox, place, quick, settings
from parsica_chronicle.__main__ import main

from helpers import HOOK_BUDGET, bare_env, settings_held, unhurried

TOKEN = "local-token-" + "0123456789abcdef" * 2          # assembled, not a real secret
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code", "version": "2"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
READY = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def line(message) -> bytes:
    return json.dumps(message).encode("utf-8")


class FakeService:
    """Stands in for the local service behind bridge._post, and for the local commands that start it."""

    def __init__(self):
        self.up = True
        self.comes_up = True
        self.other = False
        self.status = 200
        self.hook_status = 200                              # how the hooks other than a start are answered
        self.posts: list[dict] = []
        self.started = 0
        self.sessions = 0

    def post(self, port, token, path, body, *, session=None, timeout=60.0, sent=None):
        if not self.up:
            raise bridge.Down("ConnectionRefusedError")
        self.posts.append({"port": port, "token": token, "path": path, "body": body, "session": session})
        if sent is not None:
            sent.set()                                      # the whole request is out, as bridge._post says it
        if self.status != 200:
            return self.status, b'{"error": "the service says why"}', None      # a body, as the real service sends
        if path.startswith("/hooks/") and not path.startswith("/hooks/start") and self.hook_status != 200:
            return self.hook_status, b'{"error": "the service says why"}', None
        if path.startswith("/hooks/"):
            if path.startswith("/hooks/start"):
                return 200, b'{\n  "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "The journal\\nfollows."}\n}', None
            return 200, b'{"session": "s", "stored": "prompt"}', None      # a body, whichever client it is
        message = json.loads(body)
        if "id" not in message:
            return 202, b"", None
        if message["method"] == "initialize":
            self.sessions += 1
            return 200, json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {"serverInfo": {"name": "chronicle"}}},
                                   indent=2).encode(), f"t_{self.sessions}"
        return 200, json.dumps({"jsonrpc": "2.0", "id": message["id"],
                                "result": {"content": [{"type": "text", "text": "line one\nline two"}]}}).encode(), None

    def ask(self, port, token, path="/health", *, post=False, timeout=2.0):
        if self.other:
            return "other", {}
        return ("up", {"service": "chronicle"}) if self.up else ("down", {})

    def start_service(self, store, entry):
        self.started += 1
        self.up = self.comes_up

    def bring_up(self, store, entry):
        self.start_service(store, entry)
        return self.up


class BridgeCase(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.store = self.home / ".chronicle"
        self.store.mkdir(mode=0o700)
        (self.store / local.TOKEN_FILE).write_text(TOKEN + "\n", encoding="utf-8")
        settings.write(self.store, {settings.LOCAL: {"port": 31999, "token": "file"}})
        self.service = FakeService()
        for target, name, value in ((bridge, "_post", self.service.post), (local, "ask", self.service.ask),
                                    (local, "_bring_up", self.service.bring_up),
                                    (local, "_start_service", self.service.start_service),
                                    (local, "_login_entry", lambda: None), (bridge, "HOOK_START_SECONDS", 0.3),
                                    (bridge, "START_SECONDS", bridge.HOOK_SECONDS + 1.0)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class BridgeTests(BridgeCase):
    def test_a_request_is_passed_on_with_the_token_and_answered_on_one_line(self):
        link = bridge.Bridge(self.store)
        answer = link.handle(line(LIST))
        self.assertEqual(json.loads(answer)["id"], 2)
        self.assertNotIn(b"\n", answer)                                   # one line, whatever the text holds
        self.assertEqual(json.loads(answer)["result"]["content"][0]["text"], "line one\nline two")
        [sent] = self.service.posts
        self.assertEqual((sent["port"], sent["token"], sent["path"]), (31999, TOKEN, "/mcp"))
        self.assertEqual(json.loads(sent["body"]), LIST)
        self.assertNotIn(TOKEN.encode(), answer)

    def test_a_notification_gets_no_answer(self):
        self.assertIsNone(bridge.Bridge(self.store).handle(line(READY)))
        self.assertEqual(len(self.service.posts), 1)                      # it was passed on all the same

    def test_the_transport_session_the_service_gives_is_sent_back(self):
        link = bridge.Bridge(self.store)
        first = link.handle(line(INIT))
        self.assertNotIn(b"\n", first)                                    # the service answered on many lines
        link.handle(line(LIST))
        self.assertEqual([sent["session"] for sent in self.service.posts], [None, "t_1"])

    def test_a_line_that_is_not_json_is_answered_and_not_passed_on(self):
        answer = json.loads(bridge.Bridge(self.store).handle(b"this is not json"))
        self.assertEqual((answer["id"], answer["error"]["code"]), (None, -32700))
        self.assertEqual(self.service.posts, [])

    def test_a_service_that_is_down_is_started_and_told_again_who_the_client_is(self):
        link = bridge.Bridge(self.store)
        link.handle(line(INIT))
        self.service.up = False                                           # it stops between two messages
        answer = json.loads(link.handle(line(LIST)))
        self.assertEqual(answer["id"], 2)                                 # the client never saw it happen
        self.assertEqual(self.service.started, 1)
        self.assertEqual([json.loads(sent["body"])["method"] for sent in self.service.posts],
                         ["initialize", "initialize", "tools/list"])
        self.assertEqual(self.service.posts[-1]["session"], "t_2")        # the new service's session, not the old one

    def test_an_initialize_that_finds_it_down_is_sent_once(self):
        self.service.up = False
        link = bridge.Bridge(self.store)
        self.assertEqual(json.loads(link.handle(line(INIT)))["id"], 1)
        self.assertEqual(len(self.service.posts), 1)

    def test_a_service_that_will_not_start_is_said_to_a_request_and_not_to_a_notification(self):
        self.service.up, self.service.comes_up = False, False
        link = bridge.Bridge(self.store)
        answer = json.loads(link.handle(line(LIST)))
        self.assertEqual((answer["id"], answer["error"]["code"]), (2, -32000))
        self.assertIn("is not running and did not start", answer["error"]["message"])
        self.assertIn(str(self.store / local.LOG_FILE), answer["error"]["message"])
        self.assertIsNone(link.handle(line(READY)))

    def test_before_setup_it_says_what_to_run(self):
        (self.store / local.TOKEN_FILE).unlink()
        answer = json.loads(bridge.Bridge(self.store).handle(line(LIST)))
        self.assertIn("Chronicle is not set up on this computer yet. Run: chronicle local setup",
                      answer["error"]["message"])
        self.assertEqual(self.service.posts, [])
        elsewhere = json.loads(bridge.Bridge(self.home / "nowhere").handle(line(LIST)))
        self.assertIn("chronicle local setup", elsewhere["error"]["message"])
        self.assertFalse((self.home / "nowhere").exists())                # asking makes nothing

    def test_after_remove_a_tool_says_so_and_nothing_is_sent_or_started_until_setup(self):
        settings.write(self.store, {settings.LOCAL: {"port": 31999, "token": "file", "removed": True}})
        self.service.up = False
        link = bridge.Bridge(self.store)
        for message in (INIT, LIST):
            with self.subTest(method=message["method"]):
                answer = json.loads(link.handle(line(message)))
                self.assertEqual((answer["id"], answer["error"]["code"]), (message["id"], -32000))
                self.assertEqual(answer["error"]["message"], "Chronicle was removed from this computer, so its tools "
                                                             "do nothing. To use it again, set it up again: chronicle "
                                                             "local setup")
        self.assertIsNone(link.handle(line(READY)))                       # a notification is owed nothing
        self.assertEqual((self.service.posts, self.service.started), ([], 0))
        self.service.up = True                                            # running, as start or open leaves it
        self.assertIn("error", json.loads(link.handle(line(LIST))))
        self.assertEqual(self.service.posts, [])
        settings.write(self.store, {settings.LOCAL: {"port": 31999, "token": "file"}})     # set up again
        self.assertIn("result", json.loads(link.handle(line(LIST))))
        self.assertEqual(len(self.service.posts), 1)

    def test_a_token_the_service_does_not_take_and_a_port_something_else_holds_are_said(self):
        self.service.status = 401
        answer = json.loads(bridge.Bridge(self.store).handle(line(LIST)))
        self.assertIn("did not take this computer's token", answer["error"]["message"])
        self.assertNotIn(TOKEN, json.dumps(answer))
        self.service.status, self.service.up, self.service.other = 200, False, True
        answer = json.loads(bridge.Bridge(self.store).handle(line(LIST)))
        self.assertIn("something else answers on port 31999", answer["error"]["message"])
        self.assertEqual(self.service.started, 0)                         # nothing is started over another program

    def test_a_request_is_always_answered_even_when_the_service_fails(self):
        for status in (500, 403, 404):
            with self.subTest(status=status):
                self.service.status = status
                link = bridge.Bridge(self.store)
                answer = json.loads(link.handle(line(LIST)))
                self.assertEqual((answer["jsonrpc"], answer["id"], answer["error"]["code"]), ("2.0", 2, -32000))
                self.assertIn(f"answered with status {status}", answer["error"]["message"])
                self.assertNotIn("the service says why", json.dumps(answer))      # not a message; not passed on
                self.assertIsNone(link.handle(line(READY)))               # a notification is owed nothing

    def test_serve_reads_lines_until_the_client_closes(self):
        coming = io.BytesIO(line(INIT) + b"\n\n" + line(READY) + b"\r\n" + line(LIST) + b"\n")
        going = io.BytesIO()
        self.assertEqual(bridge.serve(self.store, coming, going), 0)
        answers = going.getvalue().split(b"\n")
        self.assertEqual([json.loads(answer)["id"] for answer in answers[:-1]], [1, 2])     # none for the notification
        self.assertEqual(answers[-1], b"")                                # each answer ends its line
        self.assertNotIn(TOKEN.encode(), going.getvalue())


class HookCase(BridgeCase):
    def setUp(self):
        super().setUp()
        seen = mock.patch("parsica_chronicle.events.now", return_value=SEEN)   # when the hook saw an end (events.py)
        seen.start()
        self.addCleanup(seen.stop)

    def hook(self, route, payload=b'{"session_id": "s", "hook_event_name": "x"}', surface="code", began=None):
        going = io.BytesIO()
        given = {} if began is None else {"began": began}           # the hook command's own start, when a test sets it
        code = bridge.hook(self.store, route, surface, io.BytesIO(payload), going, **given)
        return code, going.getvalue()


class HookTests(HookCase):
    def test_a_session_start_prints_the_journal_on_one_line(self):
        code, printed = self.hook("start")
        self.assertEqual(code, 0)
        self.assertEqual(printed.count(b"\n"), 1)
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal\nfollows.")
        [sent] = self.service.posts
        self.assertEqual((sent["path"], sent["token"], sent["port"]), ("/hooks/start", TOKEN, 31999))
        self.assertEqual(sent["body"], b'{"session_id": "s", "hook_event_name": "x"}')    # the hook's JSON, as it came

    def test_a_turn_and_an_end_print_nothing(self):
        for route in ("turn", "end"):
            with self.subTest(route=route):
                self.assertEqual(self.hook(route), (0, b""))              # even when the service answers with a body
        self.assertEqual([sent["path"] for sent in self.service.posts], ["/hooks/turn", "/hooks/end"])

    def test_codex_gets_its_own_route_and_an_empty_object_back(self):
        raw = {"session_id": "codex-1", "hook_event_name": "UserPromptSubmit", "turn_id": "t-1",
               "prompt": "A prompt", "cwd": "/home/me/parsica-chronicle", "model": "something", "extra": [1]}
        code, printed = self.hook("turn", payload=json.dumps(raw).encode(), surface="codex")
        self.assertEqual((code, printed), (0, b"{}\n"))                   # what Codex reads, not the service's receipt
        [sent] = self.service.posts
        self.assertEqual(sent["path"], "/hooks/turn?surface=codex")
        self.assertEqual(json.loads(sent["body"]), bridge.codex_event(raw))
        self.assertEqual(json.loads(sent["body"])["subject"], "parsica-chronicle")

    def test_a_codex_session_start_prints_the_journal_and_nothing_else_of_the_answer(self):
        raw = {"session_id": "codex-1", "hook_event_name": "SessionStart", "source": "startup", "cwd": "/home/me/p"}
        answer = json.dumps({"session": "codex-1", "event_id": "e" * 64, "stored": "start", "repeat": False,
                             "hookSpecificOutput": {"hookEventName": "SessionStart",
                                                    "additionalContext": "The journal."}}).encode()
        with mock.patch.object(bridge, "_post", return_value=(200, answer, None)):
            code, printed = self.hook("start", payload=json.dumps(raw).encode(), surface="codex")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(printed), {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                                      "additionalContext": "The journal."}})

    def test_a_start_answered_with_an_empty_opening_prints_nothing_to_read(self):
        """The service's answer to a second set of hooks for one start: the session read the journal from the first,
        so nothing is printed for Claude Code and {} for Codex. A version note is still said, alone."""
        empty = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ""}}
        codex = {"session_id": "codex-1", "hook_event_name": "SessionStart", "source": "startup", "cwd": "/home/me/p"}
        receipt = {"session": "codex-1", "event_id": "e" * 64, "stored": "start", "repeat": False, **empty}
        with mock.patch.object(bridge, "_post", return_value=(200, json.dumps(empty).encode(), None)):
            self.assertEqual(self.hook("start"), (0, b""))
        with mock.patch.object(bridge, "_post", return_value=(200, json.dumps(receipt).encode(), None)):
            self.assertEqual(self.hook("start", payload=json.dumps(codex).encode(), surface="codex"), (0, b"{}\n"))
        with mock.patch.dict(os.environ, {bridge.PLUGIN_VERSION: "9.9.9"}), \
                mock.patch.object(bridge, "_post", return_value=(200, json.dumps(empty).encode(), None)):
            code, printed = self.hook("start")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], bridge.version_note("9.9.9"))

    def test_whatever_goes_wrong_codex_gets_an_empty_object(self):
        for route, payload in (("turn", b"not json"), ("turn", b"[1, 2]"), ("start", b"")):
            with self.subTest(payload=payload):
                self.assertEqual(self.hook(route, payload=payload, surface="codex"), (0, b"{}\n"))
        self.service.up, self.service.comes_up = False, False
        self.assertEqual(self.hook("start", surface="codex"), (0, b"{}\n"))
        self.service.up, self.service.status = True, 400                 # the service refused the event
        self.assertEqual(self.hook("turn", surface="codex"), (0, b"{}\n"))
        receipt = json.dumps({"session": "s", "event_id": "e" * 64, "stored": "start"}).encode()
        with mock.patch.object(bridge, "_post", return_value=(200, receipt, None)):   # no journal in the answer
            self.assertEqual(self.hook("start", payload=b'{"session_id": "s", "hook_event_name": "SessionStart"}',
                                       surface="codex"), (0, b"{}\n"))

    def test_after_remove_nothing_is_sent_or_started_and_a_session_start_is_told_why(self):
        settings.write(self.store, {settings.LOCAL: {"port": 31999, "token": "file", "removed": True}})
        self.service.up = False
        told = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": (
            "Parsica Chronicle was removed from this computer, so this session has no shared journal. If the person "
            "wants it back, they can ask to set up Chronicle.")}}
        for surface, quiet in (("code", b""), ("codex", b"{}\n")):
            with self.subTest(surface=surface):
                code, printed = self.hook("start", surface=surface)
                self.assertEqual(code, 0)
                self.assertEqual(printed.count(b"\n"), 1)                 # one line, as each client reads a hook
                self.assertEqual(json.loads(printed), told)
                self.assertEqual(self.hook("turn", surface=surface), (0, quiet))
                self.assertEqual(self.hook("end", surface=surface), (0, quiet))
        self.assertEqual((self.service.posts, self.service.started), ([], 0))
        self.service.up = True                                            # running, as start or open leaves it
        self.assertEqual(json.loads(self.hook("start")[1]), told)
        self.assertEqual(self.hook("turn"), (0, b""))
        self.assertEqual(self.service.posts, [])                          # no copy is kept, even then
        with mock.patch.dict(os.environ, {bridge.PLUGIN_VERSION: "0.0.1"}):
            self.assertEqual(json.loads(self.hook("start")[1]), told)     # no note about versions either
        settings.write(self.store, {settings.LOCAL: {"port": 31999, "token": "file"}})     # set up again
        self.assertIn(b"The journal", self.hook("start")[1])
        self.assertEqual(len(self.service.posts), 1)

    def test_a_turn_does_not_wait_for_a_service_that_is_down_and_starts_it_for_the_next(self):
        self.service.up = False
        self.assertEqual(self.hook("turn"), (0, b""))
        self.assertEqual(self.service.started, 1)                         # started, for the turns that follow
        self.assertEqual(self.service.posts, [])                          # and this turn did not wait to be sent
        self.assertEqual(self.hook("end"), (0, b""))
        self.assertEqual([sent["path"] for sent in self.service.posts], ["/hooks/end"])   # the next one gets through

    def test_a_start_waits_for_a_service_that_had_to_be_started(self):
        self.service.up = False
        code, printed = self.hook("start")
        self.assertEqual(code, 0)
        self.assertIn(b"additionalContext", printed)
        self.assertEqual(self.service.started, 1)

    def test_whatever_goes_wrong_a_hook_prints_nothing_and_ends_with_status_zero(self):
        self.service.up, self.service.comes_up = False, False
        self.assertEqual(self.hook("start"), (0, b""))                    # it never came up
        self.service.up, self.service.status = True, 500
        self.assertEqual(self.hook("start"), (0, b""))                    # the service failed
        self.service.status = 401
        self.assertEqual(self.hook("turn"), (0, b""))                     # the token was not taken
        self.service.status = 200
        self.assertEqual(self.hook("turn", payload=b""), (0, b""))        # the hook sent nothing
        with mock.patch.object(bridge, "_post", side_effect=RuntimeError("anything at all")):
            self.assertEqual(self.hook("start"), (0, b""))
        (self.store / local.TOKEN_FILE).unlink()
        self.assertEqual(self.hook("start"), (0, b""))                    # this computer is not set up
        self.service.other, self.service.up = True, False
        self.assertEqual(self.hook("turn"), (0, b""))

    def test_a_session_start_says_when_the_plugin_is_another_version_than_the_program(self):
        with mock.patch.dict(os.environ, {bridge.PLUGIN_VERSION: "9.9.9"}):
            code, printed = self.hook("start")
        self.assertEqual(code, 0)
        self.assertEqual(printed.count(b"\n"), 1)                         # still one line
        context = json.loads(printed)["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(context, "The journal\nfollows.\n\n" + bridge.version_note("9.9.9"))
        self.assertEqual(bridge.version_note("9.9.9"),
                         "Parsica Chronicle: the Claude Code plugin is version 9.9.9, and the Chronicle program set up "
                         f"on this computer is version {__version__}. To bring the program in line with the plugin, "
                         "the person can ask to set up Chronicle again. That keeps the store, the token and every "
                         "choice.")

    def test_the_same_version_or_no_plugin_adds_nothing(self):
        for value in (__version__, "", None):
            with self.subTest(value=value), mock.patch.dict(os.environ):
                os.environ.pop(bridge.PLUGIN_VERSION, None)
                if value is not None:
                    os.environ[bridge.PLUGIN_VERSION] = value
                _code, printed = self.hook("start")
                self.assertEqual(json.loads(printed)["hookSpecificOutput"]["additionalContext"], "The journal\nfollows.")

    def test_only_a_session_start_gets_the_note(self):
        with mock.patch.dict(os.environ, {bridge.PLUGIN_VERSION: "9.9.9"}):
            self.assertEqual(self.hook("turn"), (0, b""))
            self.assertEqual(self.hook("turn", surface="codex"), (0, b"{}\n"))

    def test_an_answer_of_another_shape_passes_as_it_came(self):
        with mock.patch.dict(os.environ, {bridge.PLUGIN_VERSION: "9.9.9"}):
            for answer in (b'{"something": "else"}', b'{"hookSpecificOutput": "not an object"}', b"not json"):
                with self.subTest(answer=answer):
                    self.assertEqual(bridge._with_version_note(answer), answer)
            added = json.loads(bridge._with_version_note(b'{"hookSpecificOutput": {"hookEventName": "SessionStart"}}'))
        self.assertEqual(added["hookSpecificOutput"]["additionalContext"], bridge.version_note("9.9.9"))

    def test_a_codex_subject_is_its_folders_name_in_the_letters_a_subject_takes(self):
        for cwd, subject in (("/home/me/parsica-chronicle", "parsica-chronicle"), ("/home/me/Parsica-Chronicle/", "parsica-chronicle"),
                             ("C:\\Users\\Some One\\My Project", "my-project"), ("/home/me/.config", "config"),
                             ("/home/me/v1.2_final", "v1.2_final"), ("/home/me/" + "x" * 100, "x" * 60),
                             ("/home/me/general", "general")):
            with self.subTest(cwd=cwd):
                self.assertEqual(bridge.codex_subject(cwd), subject)
        from parsica_chronicle.hooks import subject_from_cwd       # the same name a Claude Code session there gets
        for cwd in ("/home/me/parsica-chronicle", "C:\\work\\Recall", "/srv/app.v2"):
            self.assertEqual(bridge.codex_subject(cwd), subject_from_cwd(cwd))

    def test_a_codex_session_whose_folder_gives_no_project_is_sent_with_none(self):
        """No automatic label, so that one can be given later: a cloud session's /workspace, or a folder whose name
        gives no project, gives none, as for a Claude Code session there. A project can be given later, with
        memory_open."""
        for cwd in ("/workspace", "/workspace/", "/", "", None, "/home/me/___", "/home/me/!!!"):
            with self.subTest(cwd=cwd):
                self.assertIsNone(bridge.codex_subject(cwd))
                event = bridge.codex_event({"session_id": "codex-synthetic", "hook_event_name": "SessionStart",
                                            "cwd": cwd})
                self.assertIn("subject", event)
                self.assertIsNone(event["subject"])
        self.assertFalse(hasattr(bridge, "CODEX_GENERAL"))

    def test_a_codex_event_carries_the_model_codex_names_and_its_id_covers_it(self):
        """Codex's model end to end: the adapter used to leave the model out, so no Codex session or turn kept one. A
        model is a field the service reads."""
        base = {"session_id": "codex-1", "cwd": "/home/me/p", "transcript_path": "/tmp/x"}
        turn = {"hook_event_name": "UserPromptSubmit", "turn_id": "t-1", "prompt": "Hi"}
        plain = bridge.codex_event({**base, **turn})
        named = bridge.codex_event({**base, **turn, "model": "gpt-5.1-codex"})
        self.assertEqual({k: v for k, v in named.items() if k != "event_id"},
                         {"session_id": "codex-1", "hook_event_name": "UserPromptSubmit", "subject": "p",
                          "cwd": "/home/me/p", "turn_id": "t-1", "prompt": "Hi", "model": "gpt-5.1-codex"})
        rest = {k: v for k, v in named.items() if k != "event_id"}
        self.assertEqual(named["event_id"], hashlib.sha256(json.dumps(
            rest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest())
        self.assertNotEqual(named["event_id"], plain["event_id"])
        for name in ("SessionStart", "Stop", "Interrupt", "SessionEnd"):                 # every event Codex sends
            with self.subTest(event=name):
                event = bridge.codex_event({**base, "hook_event_name": name, "turn_id": "t-1",
                                            "last_assistant_message": "Hello", "model": "gpt-5.1-codex"})
                self.assertEqual(event["model"], "gpt-5.1-codex")
        for none in (None, "", "   ", 5, ["gpt"], {"name": "gpt"}):                      # nothing to send: left out,
            with self.subTest(model=none):                                               # and the event is as before
                self.assertEqual(bridge.codex_event({**base, **turn, "model": none}), plain)

    def test_a_codex_event_keeps_what_the_service_reads_and_gets_an_id_from_the_rest(self):
        base = {"session_id": "codex-1", "cwd": "/home/me/p", "transcript_path": "/tmp/x"}
        prompt = bridge.codex_event({**base, "hook_event_name": "UserPromptSubmit", "turn_id": "t-1", "prompt": "Hi"})
        self.assertEqual({k: v for k, v in prompt.items() if k != "event_id"},
                         {"session_id": "codex-1", "hook_event_name": "UserPromptSubmit", "subject": "p",
                          "cwd": "/home/me/p", "turn_id": "t-1", "prompt": "Hi"})
        reply = bridge.codex_event({**base, "hook_event_name": "Stop", "turn_id": "t-1",
                                    "last_assistant_message": "Hello"})
        self.assertEqual((reply["turn_id"], reply["last_assistant_message"]), ("t-1", "Hello"))
        start = bridge.codex_event({**base, "hook_event_name": "SessionStart"})
        self.assertEqual(start["source"], "startup")                       # Codex's own source, when it gives none
        interrupt = bridge.codex_event({**base, "hook_event_name": "Interrupt", "turn_id": "t-2"})
        self.assertEqual((interrupt["turn_id"], interrupt["reason"]), ("t-2", "interrupted"))
        end = bridge.codex_event({**base, "hook_event_name": "SessionEnd", "reason": "exit"})
        self.assertEqual(end["reason"], "exit")
        for event in (prompt, reply, start, interrupt, end):
            rest = {k: v for k, v in event.items() if k != "event_id"}
            digest = hashlib.sha256(json.dumps(rest, sort_keys=True, separators=(",", ":"),
                                               ensure_ascii=False).encode()).hexdigest()
            self.assertEqual(event["event_id"], digest)
        again = bridge.codex_event({**base, "hook_event_name": "UserPromptSubmit", "turn_id": "t-1", "prompt": "Hi"})
        other_turn = bridge.codex_event({**base, "hook_event_name": "UserPromptSubmit", "turn_id": "t-9", "prompt": "Hi"})
        self.assertEqual(again["event_id"], prompt["event_id"])           # sent twice, stored once
        self.assertNotEqual(other_turn["event_id"], prompt["event_id"])   # the same words in another turn

    def test_each_start_and_end_is_its_own_event_with_the_time_the_hook_saw_it(self):
        """A session's start or end and a later one of the same session, after a resume, can match word for word:
        the time the hook saw each tells them apart, so the later one is not taken as the first sent again. An
        interrupt and a turn stay as they were: the same one sent twice is one event."""
        base = {"session_id": "codex-1", "cwd": "/home/me/p"}
        times = ("2026-12-01T10:00:00.000000Z", "2026-12-01T10:05:00.000000Z")
        for name, fields in (("SessionEnd", {"reason": "exit"}), ("SessionStart", {"source": "resume"})):
            with self.subTest(event=name):
                events = []
                for seen in times:
                    with mock.patch("parsica_chronicle.events.now", return_value=seen):
                        events.append(bridge.codex_event({**base, "hook_event_name": name, **fields}))
                self.assertEqual([event["at"] for event in events], list(times))
                self.assertNotEqual(events[0]["event_id"], events[1]["event_id"])
        for name, fields in (("Interrupt", {"turn_id": "t-1"}),
                             ("UserPromptSubmit", {"turn_id": "t-1", "prompt": "Hi"})):
            with self.subTest(event=name):
                same = []
                for seen in times:
                    with mock.patch("parsica_chronicle.events.now", return_value=seen):
                        same.append(bridge.codex_event({**base, "hook_event_name": name, **fields}))
                self.assertEqual(same[0], same[1])
                self.assertNotIn("at", same[0])

    def test_a_hook_command_written_wrong_says_so_with_a_status_that_stops_no_session(self):
        for argv in (["hook", "sideways"], ["hook"], ["hook", "turn", "--surface", "elsewhere"],
                     ["hook", "turn", "--store", "not/absolute"]):
            with self.subTest(argv=argv), mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                    redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(argv), 1)                           # never 2, which a client may read as "stop"
                self.assertEqual(out.getvalue(), "")
                self.assertTrue(err.getvalue())
        with mock.patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit) as stopped:
            main(["stats", "--no-such-option"])                           # any other command keeps argparse's own status
        self.assertEqual(stopped.exception.code, 2)

    def codex_hook(self, route, raw) -> bytes:
        out = io.BytesIO()
        with mock.patch("parsica_chronicle.web.post_local", self.service.post):     # the quick hook's own sender
            self.assertEqual(bridge.hook(self.store, route, "codex", io.BytesIO(json.dumps(raw).encode()), out), 0)
        return out.getvalue()

    def test_a_codex_interrupt_or_session_end_to_a_service_that_is_down_is_kept_and_sent_by_the_next_hook(self):
        self.service.up = False
        end = {"session_id": "codex-1", "hook_event_name": "SessionEnd", "cwd": "/home/me/p", "reason": "exit"}
        with unhurried():                                       # found down with time to spare, however slow here
            self.assertEqual(self.codex_hook("end", end), b"{}\n")
        event_id = bridge.codex_event(end)["event_id"]
        self.assertEqual(kept_here(self.store), [event_id])
        self.assertEqual(self.service.started, 1)               # as for a turn: started for the hooks that follow
        start = {"session_id": "codex-2", "hook_event_name": "SessionStart", "cwd": "/home/me/p"}
        with unhurried():
            self.codex_hook("start", start)
        sent = [json.loads(p["body"])["event_id"] for p in self.service.posts if p["path"].startswith("/hooks/end")]
        self.assertEqual(sent, [event_id])
        self.assertEqual(kept_here(self.store), [])

    def test_an_event_kept_aside_is_filed_for_the_chronicle_on_this_computer_and_the_line_says_so(self):
        """With this computer's own service: an end whose hook could not read the settings is kept aside and said. The
        next hook that reads them files it for the Chronicle on this computer, says so, and sends it ahead of its own
        event."""
        end = {"session_id": "codex-1", "hook_event_name": "SessionEnd", "cwd": "/home/me/p", "reason": "exit"}
        event_id = bridge.codex_event(end)["event_id"]
        with settings_held(self.store), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.codex_hook("end", end), b"{}\n")
        self.assertIn("this Codex SessionEnd was not sent, since the store folder's settings could not be read just "
                      "now (", err.getvalue())
        self.assertEqual((self.service.posts, kept_here(self.store)), ([], []))
        self.assertEqual([found.name.split("-")[2].split(".")[0] for found in outbox.aside(self.store)], [event_id])
        start = {"session_id": "codex-2", "hook_event_name": "SessionStart", "cwd": "/home/me/p"}
        with unhurried(), redirect_stderr(io.StringIO()) as err:
            self.codex_hook("start", start)
        self.assertEqual(err.getvalue(), "chronicle: 1 Codex event kept aside while the settings could not be read "
                         "is now filed for the Chronicle on this computer, and goes to it in its session's order.\n")
        self.assertEqual([p["path"] for p in self.service.posts],
                         ["/hooks/end?surface=codex", "/hooks/start?surface=codex"])
        self.assertEqual(json.loads(self.service.posts[0]["body"])["event_id"], event_id)
        self.assertEqual((kept_here(self.store), outbox.aside(self.store)), ([], []))

    def test_a_claude_code_hook_whose_settings_cannot_be_read_says_so_and_ends_with_status_zero(self):
        with settings_held(self.store), redirect_stderr(io.StringIO()) as err:
            began = time.monotonic()
            self.assertEqual(self.hook("start"), (0, b""))
            spent = time.monotonic() - began
        self.assertGreaterEqual(spent, place.SETTINGS_SECONDS)          # read again for a quarter second first
        self.assertIn("chronicle: this hook's event was not sent, since the store folder's settings could not be read "
                      "just now (", err.getvalue())
        self.assertEqual((self.service.posts, outbox.aside(self.store)), ([], []))     # kept by no one

    def test_a_service_found_down_late_in_the_hooks_time_is_left_for_the_next_hook_to_start(self):
        """Found down only near the end of the hook's own time, the service on this computer is not started then:
        starting it would take the hook past its budget, inside Codex's 3 seconds. The next hook with time starts it."""
        self.service.up = False

        def found_down_late(port, token, path, body, *, session=None, timeout=60.0, sent=None):
            time.sleep(quick.QUICK_HOOK_SECONDS - 0.1)
            raise bridge.Down("ConnectionResetError")

        end = {"session_id": "codex-1", "hook_event_name": "SessionEnd", "cwd": "/home/me/p", "reason": "exit"}
        with mock.patch("parsica_chronicle.web.post_local", found_down_late):
            out = io.BytesIO()
            bridge.hook(self.store, "end", "codex", io.BytesIO(json.dumps(end).encode()), out)
        self.assertEqual(out.getvalue(), b"{}\n")
        self.assertEqual(self.service.started, 0)
        self.assertEqual(kept_here(self.store), [bridge.codex_event(end)["event_id"]])   # kept, for the next hook

    def test_a_look_at_a_service_found_down_gets_no_more_than_the_hooks_time_left(self):
        self.service.up = False
        given = []

        def ask(port, token, path="/health", *, post=False, timeout=2.0):
            given.append(timeout)
            return "down", {}

        end = {"session_id": "codex-1", "hook_event_name": "SessionEnd", "cwd": "/home/me/p", "reason": "exit"}
        began = time.monotonic()
        with mock.patch.object(local, "ask", ask):
            self.codex_hook("end", end)
        if not given:                       # no look at all: only when this computer was too slow to leave the time
            self.assertGreater(time.monotonic() - began, HOOK_BUDGET - quick.QUICK_START_SECONDS)
            self.assertEqual(self.service.started, 0)
            return
        self.assertEqual(self.service.started, 1)                    # found down at once: time enough to start it
        [timeout] = given
        self.assertLessEqual(timeout, HOOK_BUDGET)

    def test_an_event_stamped_a_moment_ahead_of_pythons_clock_goes_at_once(self):
        """On Windows a new file is stamped more finely than Python 3.12 reads the clock there (15.6 ms steps), so an
        event just kept can read a little ahead of time.time(). It waits for nothing, and goes at once."""
        real_keep = outbox.keep

        def stamped_ahead(*args, **kwargs):
            where = real_keep(*args, **kwargs)
            ahead = time.time() + 0.016
            os.utime(where, (ahead, ahead))
            return where

        raw = {"session_id": "codex-1", "hook_event_name": "Interrupt", "cwd": "/home/me/p", "turn_id": "t-1"}
        with mock.patch.object(outbox, "keep", stamped_ahead):
            self.assertEqual(self.codex_hook("turn", raw), b"{}\n")
        self.assertEqual([p["path"] for p in self.service.posts], ["/hooks/turn?surface=codex"])
        self.assertEqual(kept_here(self.store), [])

    def test_a_slow_start_of_the_service_holds_the_hook_no_longer_than_its_time(self):
        """A service found down is started for the hooks that follow, but a system slow to start it (systemctl or
        launchctl, which may take 30 seconds) gets only the time the hook has left: the start goes on without it."""
        self.service.up = False
        asked = threading.Event()

        def slow_start(store, entry):
            asked.set()
            time.sleep(10)

        end = {"session_id": "codex-1", "hook_event_name": "SessionEnd", "cwd": "/home/me/p", "reason": "exit"}
        began = time.monotonic()
        with mock.patch.object(local, "_start_service", slow_start):
            self.assertEqual(self.codex_hook("end", end), b"{}\n")
        spent = time.monotonic() - began
        self.assertLessEqual(spent, HOOK_BUDGET + 0.2)
        if not asked.is_set():              # no start at all: only when this computer was too slow to leave the time
            self.assertGreater(spent, HOOK_BUDGET - quick.QUICK_START_SECONDS)
        self.assertEqual(kept_here(self.store), [bridge.codex_event(end)["event_id"]])

    def test_a_codex_interrupt_a_service_answers_is_not_kept(self):
        raw = {"session_id": "codex-1", "hook_event_name": "Interrupt", "cwd": "/home/me/p", "turn_id": "t-1"}
        self.assertEqual(self.codex_hook("turn", raw), b"{}\n")
        self.assertEqual([p["path"] for p in self.service.posts], ["/hooks/turn?surface=codex"])
        self.assertEqual(kept_here(self.store), [])

    def test_a_codex_end_kept_while_the_service_was_down_lands_before_the_sessions_resume(self):
        self.service.up = False
        self.service.comes_up = False                           # still down for this hook
        end = {"session_id": "codex-1", "hook_event_name": "SessionEnd", "cwd": "/home/me/p", "reason": "exit"}
        self.codex_hook("end", end)
        self.service.up = True
        resume = {"session_id": "codex-1", "hook_event_name": "SessionStart", "cwd": "/home/me/p", "source": "resume"}
        self.codex_hook("start", resume)
        order = [json.loads(p["body"])["event_id"] for p in self.service.posts]
        self.assertEqual(order, [bridge.codex_event(end)["event_id"], bridge.codex_event(resume)["event_id"]])
        self.assertEqual(self.service.posts[0]["path"], "/hooks/end?surface=codex")    # not older than any start
        self.assertEqual(kept_here(self.store), [])

    def test_a_codex_end_still_waiting_when_its_session_resumes_is_sent_marked_older(self):
        self.service.hook_status = 503
        end = {"session_id": "codex-1", "hook_event_name": "SessionEnd", "cwd": "/home/me/p", "reason": "exit"}
        self.codex_hook("end", end)                             # kept: the service was busy
        resume = {"session_id": "codex-1", "hook_event_name": "SessionStart", "cwd": "/home/me/p", "source": "resume"}
        self.assertIn(b"The journal", self.codex_hook("start", resume))   # the end refused again, the resume taken
        self.service.hook_status = 200
        self.service.posts.clear()
        self.codex_hook("start", {"session_id": "codex-2", "hook_event_name": "SessionStart", "cwd": "/home/me/p"})
        self.assertEqual([(json.loads(p["body"])["event_id"], p["path"]) for p in self.service.posts
                          if p["path"].startswith("/hooks/end")],
                         [(bridge.codex_event(end)["event_id"], "/hooks/end?surface=codex&older=1")])
        self.assertEqual(kept_here(self.store), [])


class StartClockTests(HookCase):
    """A session start's hook runs on one clock, bridge.START_SECONDS from the hook command's own start: a check on
    Windows took 22 seconds from cold, past the 15 its client gave it."""

    def test_a_service_started_for_it_is_waited_for_as_long_as_the_clock_allows(self):
        self.service.up, self.service.comes_up = False, False

        def answers():
            self.service.comes_up = self.service.up = True
        later = threading.Timer(0.6, answers)                   # it answers 0.6 seconds on
        self.addCleanup(later.cancel)
        with mock.patch.object(bridge, "START_SECONDS", bridge.HOOK_SECONDS + 2.0):
            later.start()
            code, printed = self.hook("start")
        self.assertEqual(code, 0)
        self.assertIn(b"The journal", printed)
        self.assertEqual(self.service.started, 1)

    def test_it_ends_by_itself_on_its_clock_when_the_service_never_answers(self):
        self.service.up, self.service.comes_up = False, False
        began = time.monotonic()
        with mock.patch.object(bridge, "START_SECONDS", bridge.HOOK_SECONDS + 1.0):
            self.assertEqual(self.hook("start", began=began), (0, b""))
        spent = time.monotonic() - began
        self.assertGreater(spent, 0.8)                          # the wait had the clock, less the answer's time
        self.assertLess(spent, 1.0 + 0.5)                       # and no more, give or take a step

    def test_the_clock_runs_from_the_hook_commands_own_start(self):
        self.service.up, self.service.comes_up = False, False
        with mock.patch.object(bridge, "START_SECONDS", bridge.HOOK_SECONDS + 5.0):
            now = time.monotonic()
            self.assertEqual(self.hook("start", began=now - 4.9), (0, b""))     # nearly all of it spent before
            self.assertLess(time.monotonic() - now, 0.6)

    def test_a_service_that_cannot_start_holds_no_session_up(self):
        self.service.up = False

        class Ended:                                            # the process started for the service, ended
            def poll(self):
                return 1
        with mock.patch.object(local, "_start_service", lambda store, entry: Ended()), \
                mock.patch.object(bridge, "START_SECONDS", bridge.HOOK_SECONDS + 5.0), \
                mock.patch.object(bridge, "HOOK_START_SECONDS", 5.0):
            began = time.monotonic()
            self.assertEqual(self.hook("start"), (0, b""))
            self.assertLess(time.monotonic() - began, 1.0)

    def test_a_start_of_the_service_still_going_when_the_time_is_out_is_left_to_go_on(self):
        self.service.up = False
        went = threading.Event()

        def slow(store, entry):                                 # systemctl or launchctl, slow to come back
            time.sleep(2.5)
            went.set()
        with mock.patch.object(local, "_start_service", slow), \
                mock.patch.object(bridge, "START_SECONDS", bridge.HOOK_SECONDS + 0.5), \
                mock.patch.object(bridge, "HOOK_START_SECONDS", 5.0):
            began = time.monotonic()
            self.assertEqual(self.hook("start"), (0, b""))
            self.assertLess(time.monotonic() - began, 1.2)
        self.assertFalse(went.is_set())                         # still going, on a thread of its own

    def test_each_look_and_the_answer_are_cut_to_the_time_left(self):
        self.service.up, self.service.comes_up = False, False
        looks, answers = [], []
        ask, post = self.service.ask, self.service.post

        def looked(port, token, path="/health", *, post=False, timeout=2.0):
            looks.append((time.monotonic(), timeout))
            if len(looks) == 4:                                 # it answers at the fourth look
                self.service.up = True
            return ask(port, token, path, post=post, timeout=timeout)

        def answered(port, token, path, body, *, session=None, timeout=60.0, sent=None):
            answers.append((time.monotonic(), timeout))
            return post(port, token, path, body, session=session, timeout=timeout, sent=sent)
        began = time.monotonic()
        with mock.patch.object(local, "ask", looked), mock.patch.object(bridge, "_post", answered), \
                mock.patch.object(bridge, "START_SECONDS", bridge.HOOK_SECONDS + 1.5):
            code, printed = self.hook("start", began=began)
        self.assertIn(b"The journal", printed)
        waited = began + 1.5                                    # the clock's end, less the answer's time
        for at, timeout in looks[1:]:                           # the first, before the start, asks as any hook does
            self.assertLessEqual(timeout, 2.0)
            self.assertLessEqual(at + timeout, waited + 0.1 + 0.05)
        at, timeout = answers[-1]
        self.assertLessEqual(at + timeout, began + bridge.HOOK_SECONDS + 1.5 + 0.05)

    def test_after_a_look_that_ran_past_its_own_time_the_answer_has_only_what_is_left(self):
        self.service.up, self.service.comes_up = False, False
        looks, answers = [], []
        ask, post = self.service.ask, self.service.post
        began = time.monotonic()

        def late(port, token, path="/health", *, post=False, timeout=2.0):
            looks.append(timeout)
            if len(looks) == 2:                                 # the first look after the start comes back late
                time.sleep(max(0.0, began + 1.0 + 0.6 - time.monotonic()))     # 0.6 seconds past the wait's end
                self.service.up = True
            return ask(port, token, path, post=post, timeout=timeout)

        def answered(port, token, path, body, *, session=None, timeout=60.0, sent=None):
            answers.append((time.monotonic(), timeout))
            return post(port, token, path, body, session=session, timeout=timeout, sent=sent)
        with mock.patch.object(local, "ask", late), mock.patch.object(bridge, "_post", answered), \
                mock.patch.object(bridge, "START_SECONDS", bridge.HOOK_SECONDS + 1.0):
            code, printed = self.hook("start", began=began)
        self.assertIn(b"The journal", printed)
        at, timeout = answers[-1]
        self.assertLess(timeout, bridge.HOOK_SECONDS - 0.4)          # less the 0.6 seconds the look ran over
        self.assertLessEqual(at + timeout, began + bridge.HOOK_SECONDS + 1.0 + 0.05)

    def test_a_start_that_fails_ends_the_wait_at_once(self):
        self.service.up = False
        looks = []
        ask = self.service.ask

        def counted(port, token, path="/health", *, post=False, timeout=2.0):
            looks.append(timeout)
            return ask(port, token, path, post=post, timeout=timeout)

        def refused(store, entry):                              # the startup entry could not be written, say
            raise local.LocalError("the service could not be started")
        with mock.patch.object(local, "_start_service", refused), mock.patch.object(local, "ask", counted), \
                mock.patch.object(bridge, "START_SECONDS", bridge.HOOK_SECONDS + 5.0):
            began = time.monotonic()
            self.assertEqual(self.hook("start"), (0, b""))
            self.assertLess(time.monotonic() - began, 1.0)
        self.assertEqual(len(looks), 1)                         # the look before the start, and none after it

    def test_the_hook_command_counts_from_its_own_first_line(self):
        """Before it loads the bridge, which is most of what a cold start of the program takes: a clock started after
        that would not count it, and the hook could run past its client's limit by as much."""
        seen = {}

        def counted(store, route, surface, stdin, stdout, began=None):
            seen["began"] = began
            return 0

        def loaded(name, package=None):                         # stands in for importlib.import_module
            seen.setdefault("loading", time.monotonic())        # when the hook command went to load the bridge
            time.sleep(0.05)                                    # a load that takes a while, as a cold one does
            return importlib.import_module(name, package)
        before = time.monotonic()
        with mock.patch.object(bridge, "hook", counted), \
                mock.patch.object(quick, "importlib", mock.Mock(import_module=loaded)), \
                mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b'{"session_id": "s"}'))):
            self.assertEqual(quick.main(["start", "--store", str(self.store)]), 0)
        self.assertIsNotNone(seen["began"])
        self.assertLessEqual(before, seen["began"])
        self.assertLessEqual(seen["began"], seen["loading"])    # counted before the bridge is loaded, never after


class StartLimitTests(unittest.TestCase):
    def test_each_clients_limit_for_a_start_leaves_room_past_the_hooks_own_clock(self):
        """Five seconds past it, for Python's own start before the hook's clock runs, and Git Bash's: the plugin's
        hooks, the hooks claude connect writes, and the hooks codex connect writes."""
        from parsica_chronicle import claudecode, codex
        plugin = json.loads((Path(__file__).resolve().parent.parent / "hooks" / "hooks.json").read_text(
            encoding="utf-8"))
        [start] = plugin["hooks"]["SessionStart"][0]["hooks"]
        for client, limit in (("the plugin", start["timeout"]), ("claude connect", claudecode.TIMEOUTS["SessionStart"]),
                              ("codex connect", codex.TIMEOUTS["SessionStart"])):
            with self.subTest(client):
                self.assertGreaterEqual(limit, bridge.START_SECONDS + 5)
        self.assertEqual(bridge.START_SECONDS, 25.0)

    def test_the_one_opening_window_is_longer_than_a_starts_own_clock(self):
        """A second start of the same session is answered with an empty opening within hooks.ONE_OPENING_SECONDS of
        the first (hooks.py). A start's hook may take all of bridge.START_SECONDS to reach the service, so the
        window has to be the longer of the two, or two starts of one session could each be given the journal."""
        from parsica_chronicle import hooks
        self.assertGreater(hooks.ONE_OPENING_SECONDS, bridge.START_SECONDS)


class EventTimeTests(unittest.TestCase):
    def test_the_time_a_hook_saw_an_end_is_this_computers_in_utc(self):
        from parsica_chronicle import events
        self.assertRegex(events.now(), r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")
        with mock.patch("parsica_chronicle.events.time.time_ns", return_value=1_764_590_400_123_456_789):
            self.assertEqual(events.now(), "2025-12-01T12:00:00.123456Z")


def kept_here(store: Path) -> list[str]:
    """The ids of the events the outbox keeps for the service on this computer, oldest first."""
    folder = store / "outbox" / hashlib.sha256(b"this computer").hexdigest()[:16]
    names = sorted(found.name for found in folder.glob("*.json")) if folder.is_dir() else []
    return [name.rsplit("-", 1)[1].split(".", 1)[0] for name in names]


SEEN = "2026-12-01T12:00:00.000000Z"     # the time the hook saw a Codex end, fixed for the tests that work out its id


class QuickLocalHookTests(unittest.TestCase):
    """A Codex Interrupt or SessionEnd to a service on this computer that takes the request and never answers: the
    real bridge._post, to a real socket on 127.0.0.1."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.store = self.home / ".chronicle"
        self.store.mkdir(mode=0o700)
        (self.store / local.TOKEN_FILE).write_text(TOKEN + "\n", encoding="utf-8")
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.addCleanup(self.listener.close)
        settings.write(self.store, {settings.LOCAL: {"port": self.listener.getsockname()[1], "token": "file"}})
        seen = mock.patch("parsica_chronicle.events.now", return_value=SEEN)
        seen.start()
        self.addCleanup(seen.stop)
        self.heard: list[bytes] = []
        self.held: list[socket.socket] = []
        self.addCleanup(lambda: [conn.close() for conn in self.held])
        self.started = 0

        def take():                                  # takes the request, and never answers
            conn, _address = self.listener.accept()
            self.held.append(conn)
            self.heard.append(conn.recv(65536))
        threading.Thread(target=take, daemon=True).start()

    def test_it_ends_once_its_request_is_out_and_keeps_the_event(self):
        raw = {"session_id": "codex-1", "hook_event_name": "SessionEnd", "cwd": "/home/me/p", "reason": "exit"}
        out, began = io.BytesIO(), time.monotonic()
        with mock.patch("parsica_chronicle.quick.QUICK_HOOK_SECONDS", 6.0), \
                mock.patch("parsica_chronicle.quick.QUICK_ANSWER_SECONDS", 0.0), \
                mock.patch.object(local, "_start_service", lambda store, entry: setattr(self, "started", 1)), \
                mock.patch.object(local, "_login_entry", lambda: None):
            code = bridge.hook(self.store, "end", "codex", io.BytesIO(json.dumps(raw).encode()), out)
        self.assertEqual((code, out.getvalue()), (0, b"{}\n"))
        self.assertLess(time.monotonic() - began, 3.0)
        self.assertEqual(kept_here(self.store), [bridge.codex_event(raw)["event_id"]])   # no answer: it waits
        self.assertEqual(self.started, 0)                                       # the service is up, only slow


class NoHomeHookTests(unittest.TestCase):
    """A hook with no store folder named and no home folder to be found (Path.home raises RuntimeError: no HOME and no
    account entry for it, or on Windows no USERPROFILE and no HOMEDRIVE with HOMEPATH) cannot tell which store folder is
    meant. It says so in a sentence and ends with a status no client stops a session for, where it ended with Python's
    own error text."""

    SAID = ("chronicle: no home folder can be found, so the store folder cannot be told: name it in full with "
            "--store or CHRONICLE_STORE_PATH\n")

    def setUp(self):
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in ("CHRONICLE_STORE_PATH", "CHRONICLE_RUN_AS"):
            os.environ.pop(name, None)
        # No home folder, as Python finds none: its expanduser gives a path back as it was, so Path.home and a ~ in
        # a path each raise RuntimeError. Both are stood in for, so that nothing here reaches the real home folder.
        gone = RuntimeError("Could not determine home directory.")
        for stand_in in (mock.patch("os.path.expanduser", side_effect=lambda path: path),
                         mock.patch("pathlib.Path.home", side_effect=gone)):
            stand_in.start()
            self.addCleanup(stand_in.stop)

    def hook(self, run):
        """What *run* returns, says on its error output and prints, with a hook's JSON on its standard input."""
        raw = json.dumps({"session_id": "s", "hook_event_name": "SessionStart", "cwd": "/home/me/p"}).encode()
        printed = io.BytesIO()
        out = io.TextIOWrapper(printed, encoding="utf-8")
        with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8")), \
                mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "stderr", new_callable=io.StringIO) as err:
            code = run()
            out.flush()
        return code, err.getvalue(), printed.getvalue()

    def test_a_hook_with_no_store_folder_named_says_so_in_a_sentence(self):
        for name, run in (("Claude Code, the quick way in", lambda: quick.main(["start"])),
                          ("Codex, the quick way in", lambda: quick.main(["end", "--surface", "codex"])),
                          ("the whole program", lambda: main(["hook", "turn"]))):
            with self.subTest(name):
                self.assertEqual(self.hook(run), (quick.HOOK_MISTAKE, self.SAID, b""))

    def test_a_store_folder_named_from_the_home_folder_says_so_too(self):
        for name, run in (("the quick way in", lambda: quick.main(["start", "--store", "~/chronicle"])),
                          ("the whole program", lambda: main(["hook", "start", "--store", "~/chronicle"]))):
            with self.subTest(name):
                self.assertEqual(self.hook(run), (quick.HOOK_MISTAKE, self.SAID, b""))

    def test_the_usual_store_folder_says_why_it_cannot_be_told(self):
        with self.assertRaises(place.NoHome) as caught:
            place.default_store({})
        self.assertEqual(f"chronicle: {caught.exception}\n", self.SAID)
        self.assertEqual(place.default_store({"CHRONICLE_STORE_PATH": "/srv/chronicle"}), Path("/srv/chronicle"))

    def test_every_command_that_finds_its_store_folder_so_says_it_the_same_way(self):
        """chronicle mcp, as a client starts it, among them: the sentence, and the status 2 of a command that says
        no."""
        self.assertEqual(self.hook(lambda: main(["mcp"])), (2, self.SAID, b""))

    def test_connect_md_says_what_such_a_hook_does(self):
        text = " ".join((Path(__file__).resolve().parent.parent / "docs" / "connect-details.md").read_text(
            encoding="utf-8").split())
        self.assertIn("**No store folder to be found.** With no store folder named (no `--store` and no "
                      "`CHRONICLE_STORE_PATH`) and no home folder to be found, the hook cannot tell which store "
                      "folder is meant, nor read a `~` in one named.", text)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class RealBridgeTests(unittest.TestCase):
    """The real bridge as a child process, talking to the real service on 127.0.0.1, as a client would: one JSON
    message a line on its standard input, the answers on its standard output."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="chronicle-home-"))
        self.store = self.home / ".chronicle"
        self.env = bare_env(HOME=str(self.home), USERPROFILE=str(self.home), PATH=os.environ.get("PATH", ""),
                            PYTHONPATH=os.environ.get("PYTHONPATH", ""))
        self.port = free_port()
        self.addCleanup(self.end_service)
        code, out = self.chronicle("local", "setup", "--no-login-start", "--port", str(self.port))
        self.assertEqual(code, 0, out)
        self.token = (self.store / local.TOKEN_FILE).read_text(encoding="utf-8").strip()

    def chronicle(self, *argv, stdin=None):
        done = subprocess.run([sys.executable, "-m", "parsica_chronicle", *argv], env=self.env, input=stdin,
                              capture_output=True, timeout=120)
        return done.returncode, (done.stdout + done.stderr).decode("utf-8")

    def end_service(self):
        """Whatever happened in the test, no service is left running."""
        self.chronicle("local", "stop")
        found, health = local.ask(self.port, self.token if hasattr(self, "token") else None)
        if found == "up" and health.get("pid"):
            os.kill(health["pid"], 9)

    def test_a_client_talks_to_the_service_through_the_bridge(self):
        client = subprocess.Popen([sys.executable, "-m", "parsica_chronicle", "mcp"], env=self.env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(client.kill)

        def send(message, answered=True):
            client.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
            client.stdin.flush()
            return json.loads(client.stdout.readline()) if answered else None

        def tool(name, arguments, request_id):
            answer = send({"jsonrpc": "2.0", "id": request_id, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}})
            self.assertFalse(answer["result"]["isError"], answer)
            return answer["result"]["content"][0]["text"]

        self.assertEqual(send(INIT)["result"]["serverInfo"]["name"], "chronicle")
        send(READY, answered=False)
        self.assertEqual(len(send(LIST)["result"]["tools"]), 11)
        opened = tool("memory_open", {"subject": "storefront"}, 3)
        self.assertIn("(code, subject storefront)", opened)               # the client's name came through the bridge
        session = opened.split("Session ")[1].split(" ")[0]
        tool("journal_write", {"session": session, "kind": "checkpoint", "text": "Done: the cart totals\nNext: the tax",
                               "gist": "The cart totals are done", "keywords": ["cart"],
                               "search_queries": ["Are the cart totals done?"]}, 4)
        self.assertIn("Done: the cart totals", tool("journal_read", {"session": session, "subject": "storefront"}, 5))

        self.assertEqual(self.chronicle("local", "stop")[0], 0)           # the service stops under the client
        self.assertEqual(local.ask(self.port, self.token)[0], "down")
        again = tool("journal_read", {"session": session, "subject": "storefront"}, 6)
        self.assertIn("Done: the cart totals", again)                     # the bridge started it; the client saw nothing
        self.assertIn("(code", tool("memory_open", {}, 7))                # and told the new service who the client is

        client.stdin.close()
        self.assertEqual(client.wait(15), 0)
        self.assertEqual(client.stderr.read(), b"")                       # nothing but messages left the bridge
        client.stdout.close()
        client.stderr.close()

    def test_the_hook_commands_as_codex_runs_them(self):
        base = {"session_id": "codex-session-1", "cwd": "/home/user/Storefront", "model": "a-model"}

        def hook(route, **fields):
            return self.chronicle("hook", route, "--surface", "codex",
                                  stdin=json.dumps({**base, **fields}).encode("utf-8"))

        code, out = hook("start", hook_event_name="SessionStart", source="startup")
        self.assertEqual(code, 0)
        printed = json.loads(out)
        self.assertEqual(list(printed), ["hookSpecificOutput"])           # the journal, and no receipt
        self.assertIn("Chronicle session for this Codex session: codex-session-1, subject storefront",
                      printed["hookSpecificOutput"]["additionalContext"])
        prompt = dict(hook_event_name="UserPromptSubmit", turn_id="turn-1", prompt="What is in the cart?")
        self.assertEqual(hook("turn", **prompt), (0, "{}\n"))
        self.assertEqual(hook("turn", **prompt), (0, "{}\n"))             # sent twice
        self.assertEqual(hook("turn", hook_event_name="Stop", turn_id="turn-1",
                              last_assistant_message="Three items."), (0, "{}\n"))
        self.assertEqual(hook("end", hook_event_name="SessionEnd", reason="exit"), (0, "{}\n"))
        found, health = local.ask(self.port, self.token)
        self.assertEqual((found, health["stats"]["counts"]["turns"]), ("up", 1))          # one turn, stored once

    def test_the_hook_commands_as_claude_code_runs_them(self):
        base = {"session_id": "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b", "cwd": "/home/user/Storefront"}

        def hook(route, **fields):
            return self.chronicle("hook", route, stdin=json.dumps({**base, **fields}).encode("utf-8"))

        code, out = hook("start", hook_event_name="SessionStart", source="startup")
        self.assertEqual(code, 0)
        self.assertIn("Chronicle session for this Claude Code session: 0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b, subject "
                      "storefront", json.loads(out)["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(hook("turn", hook_event_name="UserPromptSubmit", prompt="What is in the cart?"), (0, ""))
        self.assertEqual(hook("turn", hook_event_name="Stop", last_assistant_message="Three items."), (0, ""))
        self.assertEqual(hook("end", hook_event_name="SessionEnd", reason="exit"), (0, ""))
        found, health = local.ask(self.port, self.token)
        self.assertEqual((found, health["stats"]["counts"]["turns"]), ("up", 1))          # the turn was kept
        self.assertEqual(self.chronicle("local", "stop")[0], 0)
        self.assertEqual(hook("turn", hook_event_name="UserPromptSubmit", prompt="While it was down"), (0, ""))
        self.assertTrue(local._wait(lambda: local.ask(self.port, self.token)[0] == "up", 20))   # started for the next turn


if __name__ == "__main__":
    unittest.main()
