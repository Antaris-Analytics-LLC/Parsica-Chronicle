"""The conversation copies setting: whether the Claude Code and Codex hooks keep each prompt and reply. It is on by
default and stands apart from the background work. Off, a turn leaves nothing in the store: no prompt, no reply, no
count of turns, no job, and for Codex not even the event's id or a hash of its text.

Stores are temporary folders only, and nothing here reaches the network.
"""

import hashlib
import io
import json
import os
import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import settings
from parsica_chronicle.__main__ import main
from parsica_chronicle.app import create_app
from parsica_chronicle.config import ConfigError
from parsica_chronicle.hooks import CHECKPOINT_EVERY
from parsica_chronicle.store import Store
from parsica_chronicle.tools import tool_specs

from fakes import KEY_A
from helpers import BACKGROUND, TOKEN, make_config, make_ctx, ok, temp_store_path

OFF = {"CHRONICLE_CONVERSATION_COPIES": "off"}
UUID = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
CODEX_SESSION = "codex-copies-session"
CODEX_SUBJECT = "codex-copies"
PROMPT = "A prompt that must leave no trace: lighthouse"
REPLY = "A reply that must leave no trace: foghorn"
# Every table a turn could reach, and what it holds of one.
TURN_TABLES = ("turns", "turns_archive", "codex_turns", "codex_events", "jobs")


def code_payload(event, **fields):
    return {"session_id": UUID, "cwd": "/home/user/Storefront", "hook_event_name": event, **fields}


def codex_payload(event, **fields):
    body = {"session_id": CODEX_SESSION, "subject": CODEX_SUBJECT, "cwd": "/workspace/copies",
            "hook_event_name": event, **fields}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body["event_id"] = hashlib.sha256(encoded).hexdigest()
    return body


def turn(store: Store, session: str, n: int) -> dict:
    [found] = store.turns_for(session, n, n)
    return found


def rows(store: Store, table: str) -> int:
    with store.connect() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def whole_store(store: Store) -> str:
    """Every value in every table of the store file, as one text: for a test that a word is nowhere in it."""
    found = []
    with closing(sqlite3.connect(store.db_path)) as conn:
        tables = [name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        for table in tables:
            for row in conn.execute(f'SELECT * FROM "{table}"'):
                found.extend(str(value) for value in row if value is not None)
    return "\n".join(found)


class SettingTests(unittest.TestCase):
    def test_the_copies_are_on_by_default(self):
        self.assertTrue(make_config().conversation_copies)
        self.assertTrue(make_config(**BACKGROUND).conversation_copies)

    def test_off_and_on_in_the_words_a_setting_takes(self):
        for value in ("off", "OFF", "0", "false", "no"):
            with self.subTest(value=value):
                self.assertFalse(make_config(CHRONICLE_CONVERSATION_COPIES=value).conversation_copies)
        for value in ("on", "On", "1", "true", "yes"):
            with self.subTest(value=value):
                self.assertTrue(make_config(CHRONICLE_CONVERSATION_COPIES=value).conversation_copies)

    def test_an_empty_value_is_not_off(self):
        for value in ("", "   "):
            self.assertTrue(make_config(CHRONICLE_CONVERSATION_COPIES=value).conversation_copies)

    def test_any_other_word_is_refused(self):
        with self.assertRaises(ConfigError) as caught:
            make_config(CHRONICLE_CONVERSATION_COPIES="sometimes")
        self.assertIn("CHRONICLE_CONVERSATION_COPIES must be on or off", str(caught.exception))

    def test_it_is_apart_from_the_background_work(self):
        both = make_config(**BACKGROUND, **OFF)
        self.assertTrue(both.background)                         # the background work stays on
        self.assertFalse(both.conversation_copies)
        neither = make_config(**OFF)
        self.assertFalse(neither.background)
        self.assertFalse(neither.conversation_copies)

    def test_a_saved_setting_is_read_and_the_environment_wins(self):
        store = temp_store_path()
        settings.write(store, {"CHRONICLE_CONVERSATION_COPIES": "off"})
        self.assertFalse(make_config(store).conversation_copies)
        self.assertTrue(make_config(store, CHRONICLE_CONVERSATION_COPIES="on").conversation_copies)


class ClaudeCodeTests(unittest.TestCase):
    def service(self, path=None, **extra):
        self.config = make_config(path, **extra)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.auth = {"Authorization": f"Bearer {TOKEN}"}

    def post(self, route, body):
        return self.client.post(route, json=body, headers=self.auth)

    def conversation(self, turns=1):
        self.assertEqual(self.post("/hooks/start", code_payload("SessionStart", source="startup")).status_code, 200)
        for _ in range(turns):
            self.assertEqual(self.post("/hooks/turn", code_payload("UserPromptSubmit", prompt=PROMPT)).status_code, 204)
            self.assertEqual(self.post("/hooks/turn", code_payload("Stop", last_assistant_message=REPLY)).status_code, 204)

    def test_on_a_turn_is_kept(self):
        self.service()
        self.conversation()
        self.assertEqual(turn(self.store, UUID, 1)["prompt"], PROMPT)
        self.assertEqual(turn(self.store, UUID, 1)["reply"], REPLY)
        self.assertEqual(self.store.get_session(UUID)["turn_count"], 1)

    def test_off_nothing_of_a_turn_is_kept(self):
        self.service(**OFF)
        self.conversation(turns=3)
        for table in TURN_TABLES:
            with self.subTest(table=table):
                self.assertEqual(rows(self.store, table), 0)
        self.assertEqual(self.store.get_session(UUID)["turn_count"], 0)
        everything = whole_store(self.store)
        self.assertNotIn("lighthouse", everything)               # the prompt's word is nowhere in the file
        self.assertNotIn("foghorn", everything)                  # nor the reply's

    def test_off_the_session_still_starts_with_the_journal_and_still_ends(self):
        self.service(**OFF)
        other = make_ctx(str(self.config.store_path))
        ok(other, "journal_write", kind="handoff", subject="storefront", text="Storefront: the cart is next", **{"for": "all"})
        opening = self.post("/hooks/start", code_payload("SessionStart", source="startup")).json()
        context = opening["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"Chronicle session for this Claude Code session: {UUID}, subject storefront", context)
        self.assertIn("the cart is next", context)
        session = self.store.get_session(UUID)
        self.assertEqual((session["surface"], session["subject"]), ("code", "storefront"))
        self.assertEqual(self.post("/hooks/end", code_payload("SessionEnd", reason="exit")).status_code, 204)
        self.assertIsNotNone(self.store.get_session(UUID)["ended_at"])

    def test_off_a_turn_from_a_session_that_never_started_registers_it_and_keeps_nothing(self):
        self.service(**OFF)
        self.assertEqual(self.post("/hooks/turn", code_payload("UserPromptSubmit", prompt=PROMPT)).status_code, 204)
        self.assertEqual(self.store.get_session(UUID)["subject"], "storefront")
        self.assertEqual(rows(self.store, "turns"), 0)

    def test_off_with_the_background_work_on_no_job_is_queued_from_turns(self):
        self.service(**BACKGROUND, **OFF, ANTHROPIC_API_KEY=KEY_A)
        self.conversation(turns=CHECKPOINT_EVERY + 2)            # past the count that queues a checkpoint
        self.assertEqual(self.post("/hooks/end", code_payload("SessionEnd", reason="exit")).status_code, 204)
        self.assertEqual(self.store.jobs(kind="checkpoint"), [])
        self.assertEqual(self.store.jobs(kind="ingest"), [])

    def test_off_what_was_kept_before_stays(self):
        path = temp_store_path()
        self.service(path)
        self.conversation(turns=2)
        self.service(path, **OFF)                                # the same store, restarted with the copies off
        self.conversation(turns=2)
        self.assertEqual(rows(self.store, "turns"), 2)           # the two from before, and none after
        self.assertEqual(turn(self.store, UUID, 2)["reply"], REPLY)
        self.assertEqual(self.store.get_session(UUID)["turn_count"], 2)

    def test_health_says_which_it_is(self):
        self.service()
        self.assertIs(self.client.get("/health", headers=self.auth).json()["conversation_copies"], True)
        self.service(**OFF)
        self.assertIs(self.client.get("/health", headers=self.auth).json()["conversation_copies"], False)


class CodexTests(unittest.TestCase):
    def service(self, **extra):
        self.config = make_config(**extra)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.auth = {"Authorization": f"Bearer {TOKEN}"}

    def post(self, route, body):
        return self.client.post(f"/hooks/{route}?surface=codex", json=body, headers=self.auth)

    def test_off_a_turn_is_acknowledged_and_nothing_is_kept(self):
        self.service(**OFF)
        self.assertEqual(self.post("start", codex_payload("SessionStart", source="startup")).status_code, 200)
        events_at_start = rows(self.store, "codex_events")       # the start's own receipt, which holds no turn
        sent = [codex_payload("UserPromptSubmit", turn_id="turn-1", prompt=PROMPT),
                codex_payload("Stop", turn_id="turn-1", last_assistant_message=REPLY),
                codex_payload("Interrupt", turn_id="turn-2")]
        for body in sent:
            with self.subTest(event=body["hook_event_name"]):
                response = self.post("turn", body)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), {"session": CODEX_SESSION, "event_id": body["event_id"], "turn": 0,
                                                   "stored": "nothing", "repeat": False, "copies": "off"})
        for table in ("turns", "turns_archive", "codex_turns", "jobs"):
            with self.subTest(table=table):
                self.assertEqual(rows(self.store, table), 0)
        self.assertEqual(rows(self.store, "codex_events"), events_at_start)      # no turn event was recorded
        self.assertEqual(self.store.get_session(CODEX_SESSION)["turn_count"], 0)
        everything = whole_store(self.store)
        for body in sent:
            self.assertNotIn(body["event_id"], everything)       # not even the event's id
        self.assertNotIn(hashlib.sha256(PROMPT.encode()).hexdigest(), everything)   # nor a hash of the text
        self.assertNotIn("lighthouse", everything)
        self.assertNotIn("foghorn", everything)

    def test_off_a_turn_is_still_checked_as_it_always_was(self):
        self.service(**OFF)
        unknown = self.post("turn", codex_payload("UserPromptSubmit", turn_id="turn-1", prompt=PROMPT))
        self.assertEqual((unknown.status_code, unknown.json()), (400, {"error": "session scope is not registered"}))
        self.assertEqual(self.post("start", codex_payload("SessionStart", source="startup")).status_code, 200)
        for body, said in ((codex_payload("UserPromptSubmit", turn_id="turn-1"), "invalid or missing prompt"),
                           (codex_payload("Stop", turn_id="turn-1", last_assistant_message=""),
                            "invalid or missing last_assistant_message"),
                           (codex_payload("UserPromptSubmit", prompt=PROMPT), "invalid or missing turn_id"),
                           (codex_payload("SomethingElse", turn_id="turn-1"), "invalid hook_event_name"),
                           ({**codex_payload("Stop", turn_id="turn-1", last_assistant_message=REPLY),
                             "subject": "another-subject"}, "session scope is not registered")):
            with self.subTest(said=said):
                response = self.post("turn", body)
                self.assertEqual((response.status_code, response.json()), (400, {"error": said}))

    def test_off_the_session_still_starts_and_ends(self):
        self.service(**OFF)
        opening = self.post("start", codex_payload("SessionStart", source="startup")).json()
        self.assertIn(f"Chronicle session for this Codex session: {CODEX_SESSION}",
                      opening["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.post("end", codex_payload("SessionEnd")).status_code, 200)
        self.assertIsNotNone(self.store.get_session(CODEX_SESSION)["ended_at"])

    def test_off_a_session_with_no_project_is_checked_as_any_session_is(self):
        """A Codex session in a cloud /workspace has no project (no automatic label). With the copies off its turns
        pass the same check as any session's: one that names no project fits it,
        and so does one after memory_open has given it a project; one that names another project does not."""
        self.service(**OFF)
        started = self.post("start", codex_payload("SessionStart", source="startup", subject=None, cwd="/workspace"))
        self.assertEqual(started.status_code, 200, started.text)
        self.assertIsNone(self.store.get_session(CODEX_SESSION)["subject"])
        first = self.post("turn", codex_payload("UserPromptSubmit", turn_id="turn-1", prompt=PROMPT, subject=None,
                                                cwd="/workspace"))
        self.assertEqual(first.status_code, 200, first.text)
        self.store.set_session_subject(CODEX_SESSION, "named-later")            # what memory_open does
        later = self.post("turn", codex_payload("Stop", turn_id="turn-1", last_assistant_message=REPLY, subject=None,
                                                cwd="/workspace"))
        self.assertEqual(later.status_code, 200, later.text)
        other = self.post("turn", codex_payload("UserPromptSubmit", turn_id="turn-2", prompt=PROMPT,
                                                subject="another-subject"))
        self.assertEqual((other.status_code, other.json()), (400, {"error": "session scope is not registered"}))

    def test_on_a_turn_is_kept_as_before(self):
        self.service()
        self.post("start", codex_payload("SessionStart", source="startup"))
        receipt = self.post("turn", codex_payload("UserPromptSubmit", turn_id="turn-1", prompt=PROMPT)).json()
        self.assertEqual((receipt["turn"], receipt["stored"]), (1, "prompt"))
        self.assertNotIn("copies", receipt)
        self.assertEqual(turn(self.store, CODEX_SESSION, 1)["prompt"], PROMPT)


class ToldTests(unittest.TestCase):
    """What a session is told about ingest, which is written from the copies."""

    def names(self, **switches):
        [opener] = [spec for spec in tool_specs(**switches) if spec["name"] == "memory_open"]
        return set(opener["inputSchema"]["properties"])

    def test_the_ingest_switch_is_offered_only_where_there_are_turns_to_write_from(self):
        self.assertIn("ingest", self.names(background=True, copies=True))
        self.assertNotIn("ingest", self.names(background=True, copies=False))
        self.assertNotIn("ingest", self.names(background=False, copies=True))
        self.assertNotIn("ingest", self.names(background=False, copies=False))

    def test_the_other_tools_are_told_the_same_with_the_copies_off(self):
        for background in (True, False):
            with self.subTest(background=background):
                on = {spec["name"]: spec for spec in tool_specs(background, True) if spec["name"] != "memory_open"}
                off = {spec["name"]: spec for spec in tool_specs(background, False) if spec["name"] != "memory_open"}
                self.assertEqual(on, off)

    def test_the_opener_says_why_ingest_does_nothing(self):
        ctx = make_ctx(**BACKGROUND, **OFF)
        said = ok(ctx, "memory_open", ingest=False)
        self.assertIn("Ingest is off for this session, and kept for later: this server keeps no conversation copies",
                      said)
        self.assertNotIn("its mirrored turns still feed checkpoints", said)
        later = ok(ctx, "memory_open", session=said.split("Session ")[1].split(" ")[0])
        self.assertNotIn("Ingest is off for this session; memory_open with ingest=true", later)


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.store = temp_store_path()

    def run_command(self, *argv, **env):
        with mock.patch.dict(os.environ, {"CHRONICLE_STORE_PATH": self.store, **env}, clear=True), \
                redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_it_shows_on_by_default(self):
        code, out, _err = self.run_command("copies")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("copies: on (the default)\n"), out)

    def test_off_is_saved_and_said_and_read_by_the_service(self):
        code, out, _err = self.run_command("copies", "off")
        self.assertEqual(code, 0)
        self.assertIn("Saved CHRONICLE_CONVERSATION_COPIES: off\n", out)
        self.assertIn("The hooks keep no prompt and no reply: conversation copies are off. What was already kept "
                      "stays in the store.\n", out)
        self.assertEqual(settings.read(self.store), {"CHRONICLE_CONVERSATION_COPIES": "off"})
        self.assertFalse(make_config(self.store).conversation_copies)
        self.assertTrue(self.run_command("copies")[1].startswith("copies: off (saved)\n"))

    def test_on_and_clear_bring_them_back(self):
        self.run_command("copies", "off")
        _code, out, _err = self.run_command("copies", "ON")
        self.assertIn("Saved CHRONICLE_CONVERSATION_COPIES: on\n", out)
        self.assertTrue(make_config(self.store).conversation_copies)
        self.run_command("copies", "off")
        _code, out, _err = self.run_command("copies", "--clear")
        self.assertIn("Cleared CHRONICLE_CONVERSATION_COPIES\n", out)
        self.assertEqual(settings.read(self.store), {})
        self.assertTrue(make_config(self.store).conversation_copies)

    def test_any_other_word_saves_nothing(self):
        code, _out, err = self.run_command("copies", "sometimes")
        self.assertEqual(code, 2)
        self.assertIn("nothing was saved. Say on or off", err)
        self.assertEqual(settings.read(self.store), {})

    def test_the_environment_wins_and_the_command_says_so(self):
        code, out, _err = self.run_command("copies", "on", CHRONICLE_CONVERSATION_COPIES="off")
        self.assertEqual(code, 0)
        self.assertIn("CHRONICLE_CONVERSATION_COPIES is also set in the environment, and the environment wins", out)
        self.assertIn("The hooks keep no prompt and no reply", out)          # what the service will do, as told
        self.assertNotIn("The hooks keep each prompt and reply", out)
        self.assertTrue(self.run_command("copies", CHRONICLE_CONVERSATION_COPIES="off")[1]
                        .startswith("copies: off (from the environment)\n"))

    def test_settings_shows_it_and_what_follows_from_it(self):
        _code, out, _err = self.run_command("settings")
        self.assertRegex(out, r"(?m)^  copies +on +the default$")
        self.assertNotIn("conversation copies are off", out)
        self.run_command("copies", "off")
        _code, out, _err = self.run_command("settings")
        self.assertRegex(out, r"(?m)^  copies +off +saved$")
        self.assertIn("The hooks keep no prompt and no reply: conversation copies are off.\n", out)
        self.assertNotIn("no turns to read", out)                # that part is for a service with the background work on
        code, out, _err = self.run_command("settings", CHRONICLE_PROVIDER="anthropic", ANTHROPIC_API_KEY=KEY_A)
        self.assertEqual(code, 0)
        self.assertIn("The background work has no turns to read, so it writes no checkpoints and no records from "
                      "conversations; it still describes what sessions write.\n", out)

    def test_changing_the_provider_leaves_it_alone(self):
        self.run_command("copies", "off")
        self.run_command("provider", "openai", "--model", "some-model")
        self.run_command("provider", "anthropic")
        self.assertEqual(settings.read(self.store).get("CHRONICLE_CONVERSATION_COPIES"), "off")


if __name__ == "__main__":
    unittest.main()
