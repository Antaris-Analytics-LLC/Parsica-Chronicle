"""A Codex session connected with Chronicle's hooks pins and unpins on the owner's command as a Claude Code session
does, with the same refusals.

Each session is driven as its own client drives it. Its hooks post each prompt and reply to /hooks/start and
/hooks/turn: a Claude Code session's as Claude Code sends them, and a Codex session's with ?surface=codex, as
`chronicle codex connect` writes them. Its own MCP connection, initialized under its client's name, calls the tools
over /mcp. The two sessions say the same words, turn by turn, and every reply is compared with each session's own ids
taken out: what one is told, the other is told. Temporary stores only; no network."""

import hashlib
import json
import pathlib
import re
import unittest

from starlette.testclient import TestClient

from parsica_chronicle.app import create_app
from parsica_chronicle.store import Store

from helpers import TOKEN, make_config
from test_pins import ACCEPTED, REFUSED

CODE_SESSION = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
CODEX_SESSION = "codex-pin-session"
SUBJECT = "website"
# The names the two clients give at initialize. Codex's is the one a real Codex session's log showed.
CLIENTS = {"code": ("claude-code", "2.1.0"), "codex": ("openai-mcp (Codex)", "0.63.0")}
RECORD_ID = re.compile(r"\b(r_[0-9a-f]{10})\b")


class Seat:
    """One session as its client drives it: its hooks, and its own MCP connection under its client's name."""

    def __init__(self, case, client, surface, session):
        self.case, self.client, self.surface, self.session = case, client, surface, session
        self.auth = {"Authorization": f"Bearer {TOKEN}"}
        self.turn = 0
        self.open_turn = False
        self.entries = []                                    # every record this seat wrote, in order
        name, version = CLIENTS[surface]
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                           "clientInfo": {"name": name, "version": version}}}
        response = client.post("/mcp", json=body, headers=self.auth)
        case.assertEqual(response.status_code, 200, response.text)
        self.transport = response.headers["mcp-session-id"]
        self.calls = 1

    # ---------------------------------------------------------------- the hooks, as each client sends them

    def _payload(self, event, **fields):
        if self.surface == "code":
            return {"session_id": self.session, "transcript_path": "/home/user/.claude/projects/x/transcript.jsonl",
                    "cwd": f"/home/user/{SUBJECT}", "hook_event_name": event, **fields}
        body = {"session_id": self.session, "subject": SUBJECT, "cwd": f"/home/user/{SUBJECT}",
                "hook_event_name": event, **fields}
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        body["event_id"] = hashlib.sha256(encoded).hexdigest()
        return body

    def hook(self, route, event, **fields):
        path = f"/hooks/{route}" + ("?surface=codex" if self.surface == "codex" else "")
        response = self.client.post(path, json=self._payload(event, **fields), headers=self.auth)
        self.case.assertIn(response.status_code, (200, 204), response.text)
        return response

    def start(self):
        self.hook("start", "SessionStart", source="startup")

    def say(self, prompt):
        """The user's next prompt, as the session's hooks send it: the turn before ends with the reply's Stop."""
        if self.open_turn:
            self.hook("turn", "Stop", turn_id=f"turn-{self.turn}", last_assistant_message="Done.",
                      stop_hook_active=False)
        self.turn += 1
        self.hook("turn", "UserPromptSubmit", turn_id=f"turn-{self.turn}", prompt=prompt)
        self.open_turn = True

    # ---------------------------------------------------------------- the tools, over this seat's connection

    def call(self, tool, **arguments):
        """A tool call over /mcp on this seat's connection: (its text, whether it is an error)."""
        self.calls += 1
        body = {"jsonrpc": "2.0", "id": self.calls, "method": "tools/call",
                "params": {"name": tool, "arguments": arguments}}
        response = self.client.post("/mcp", json=body, headers={**self.auth, "Mcp-Session-Id": self.transport})
        self.case.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        return result["content"][0]["text"], bool(result.get("isError"))

    def write(self, text):
        reply, error = self.call("memory_record", session=self.session, kind="fact", source="stated", subject=SUBJECT,
                                 text=text)
        self.case.assertFalse(error, reply)
        entry = RECORD_ID.search(reply).group(1)
        self.entries.append(entry)
        return entry

    def plain(self, text):
        """A reply with this seat's own ids and words taken out, so that the two seats' replies can be compared."""
        text = text.split("\n\njournal:", 1)[0]
        for n, entry in enumerate(self.entries):
            text = text.replace(entry, f"<entry {n}>")
        for own in (self.session, self.session[:8]):
            text = text.replace(own, "<session>")
        for entry in RECORD_ID.findall(text):              # a record this seat's call wrote just now
            text = text.replace(entry, "<new entry>")
        return text


class CodexPinCase(unittest.TestCase):
    """A Claude Code session and a Codex session, each on a service of its own with the same settings, so that what
    one writes is never the other's near twin, and the two hear the same words turn by turn."""

    COPIES = "on"

    def setUp(self):
        self.services = {}
        self.code, self.codex = self.seats = self.fresh(0)

    def service(self):
        config = make_config(CHRONICLE_CONVERSATION_COPIES=self.COPIES)
        store = Store(config.db_path)
        return store, TestClient(create_app(config, store))

    def fresh(self, n):
        """A new Claude Code session and a new Codex session, the n-th of the test, each on a new service of its own
        and started by its hook: a row of a table is as a test of its own."""
        made = {surface: self.service() for surface in ("code", "codex")}
        if n == 0:
            self.services = made
        seats = (Seat(self, made["code"][1], "code", CODE_SESSION[:-12] + f"{n:012x}"),
                 Seat(self, made["codex"][1], "codex", f"{CODEX_SESSION}-{n}"))
        for seat in seats:
            seat.store = made[seat.surface][0]
            seat.start()
        return seats

    def both(self, act, seats=None):
        """Run *act* on each seat, and hold that the two replies are the same, each seat's own ids taken out. Returns
        the Claude Code seat's (text, error) and the Codex seat's."""
        code, codex = seats or self.seats
        (code_text, code_error), (codex_text, codex_error) = results = [act(code), act(codex)]
        self.assertEqual((codex.plain(codex_text), codex_error), (code.plain(code_text), code_error))
        return results

    def say(self, prompt, seats=None):
        for seat in seats or self.seats:
            seat.say(prompt)

    def write(self, text, seats=None):
        return [seat.write(text) for seat in seats or self.seats]

    def pinned(self, seats=None, at=-1):
        return [bool(seat.store.get_record(seat.entries[at])["pinned"]) for seat in seats or self.seats]


class CommandTests(CodexPinCase):
    def test_the_session_each_hook_made_is_its_clients(self):
        self.assertEqual(self.code.store.get_session(self.code.session)["surface"], "code")
        self.assertEqual(self.codex.store.get_session(self.codex.session)["surface"], "codex")

    def test_every_command_the_rule_takes_pins_and_unpins_in_both(self):
        """Every sentence of the pin tests' ACCEPTED table, said in a new session of each kind. A pin's sentence is
        asked for through memory_pin, an unpin's after a pin of its own, and a replace's through memory_record, which
        writes a correction of a pinned record. A sentence that names made-up ids covers those ids and not this
        record, so both seats are refused, alike."""
        for n, (prompt, quote, action) in enumerate(ACCEPTED, start=1):
            with self.subTest(prompt=prompt):
                seats = self.fresh(n)
                self.write("Website deploys run at 03:00 UTC.", seats)
                names_ids = re.search(r"\b[rj]_[0-9a-f]{10}\b", prompt) is not None
                if action in ("unpin", "replace"):
                    self.say("Pin it.", seats)
                    self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[-1],
                                                     quote="Pin it"), seats)
                self.say(prompt, seats)
                if action == "replace":
                    results = self.both(lambda seat: seat.call(
                        "memory_record", session=seat.session, kind="fact", source="stated", subject=SUBJECT,
                        text="Website deploys run at 05:00 UTC since the move.", supersedes=seat.entries[-1],
                        pinned=True, quote=quote), seats)
                    for seat, (text, error) in zip(seats, results):
                        self.assertFalse(error, text)
                        new = RECORD_ID.search(text).group(1)
                        self.assertEqual(bool(seat.store.get_record(new)["pinned"]), not names_ids, text)
                    continue
                [(text, error), _] = self.both(lambda seat: seat.call(
                    "memory_pin", session=seat.session, id=seat.entries[-1], quote=quote, unpin=action == "unpin"),
                    seats)
                if names_ids:
                    self.assertTrue(error, text)
                    self.assertIn("covers exactly what it names", text)
                    continue
                self.assertFalse(error, text)
                self.assertEqual(self.pinned(seats), [action != "unpin"] * 2)

    def test_every_sentence_the_rule_refuses_is_refused_in_both_with_the_same_words(self):
        """Every sentence of the pin tests' REFUSED table, said in a new session of each kind and asked for as the
        table asks: a replace through memory_record, after a pin of its own."""
        for n, (prompt, quote, action, why) in enumerate(REFUSED, start=1):
            with self.subTest(prompt=prompt, quote=quote, action=action):
                seats = self.fresh(n)
                self.write("Website deploys run at 03:00 UTC.", seats)
                if action == "replace":
                    self.say("Pin it.", seats)
                    self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[-1],
                                                     quote="Pin it"), seats)
                    self.say(prompt, seats)
                    [(text, error), _] = self.both(lambda seat: seat.call(
                        "memory_record", session=seat.session, kind="fact", source="stated", subject=SUBJECT,
                        text="Website deploys run at 05:00 UTC since the move.", supersedes=seat.entries[-1],
                        pinned=True, quote=quote), seats)
                    self.assertFalse(error, text)
                    self.assertIn("Written, not pinned: ", text)
                    self.assertIn(why, text)
                    self.assertEqual(self.pinned(seats, at=0), [True, True])        # the pinned one stays
                    continue
                self.say(prompt, seats)
                [(text, error), _] = self.both(lambda seat: seat.call(
                    "memory_pin", session=seat.session, id=seat.entries[-1], quote=quote, unpin=action == "unpin"),
                    seats)
                self.assertTrue(error, text)
                self.assertIn(why, text)
                self.assertEqual(self.pinned(seats), [False, False])

    def test_a_pin_made_in_each_is_kept_with_its_own_session_surface_and_words(self):
        self.write("Website deploys run at 03:00 UTC.")
        self.say("Yes, pin it.")
        self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[-1], quote="pin it"))
        for seat in self.seats:
            [event] = seat.store.pin_events(seat.entries[-1])
            self.assertEqual((event["action"], event["quote"], event["turn"], event["sentence"], event["session"],
                              event["surface"]), ("pin", "pin it", 1, "Yes, pin it.", seat.session, seat.surface))

    def test_a_sentence_that_names_the_records_own_id_pins_exactly_that_one(self):
        self.write("Invoices are numbered by year.")
        self.write("Refunds post each night.")
        for seat in self.seats:                      # each seat names its own record
            seat.say(f"Pin {seat.entries[1]}.")
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[1],
                                                              quote=f"Pin {seat.entries[1]}"))
        self.assertFalse(error, text)
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[0],
                                                              quote=f"Pin {seat.entries[1]}"))
        self.assertTrue(error, text)
        self.assertIn("is not among them", text)
        self.assertEqual(self.pinned(at=0) + self.pinned(at=1), [False, False, True, True])


class TurnTests(CodexPinCase):
    def test_the_words_must_be_in_the_newest_prompt(self):
        self.write("Website deploys run at 03:00 UTC.")
        self.say("Yes, pin it.")
        self.say("Thanks, that works.")
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session,
                                                              id=seat.entries[-1], quote="pin it"))
        self.assertTrue(error)
        self.assertIn("the quoted words are in an older prompt of this session, not its newest", text)

    def test_words_only_the_newest_prompt_holds_are_never_said_to_be_in_an_older_one(self):
        """Found by these tests: a quote the rule does not find in the newest prompt as whole words, such as "pin" in
        "spinning" or "pin that" in "un-pin that", was refused as words "in an older prompt of this session", in a
        session that had no older prompt. The prompts are now read for whole words, as the rule reads them."""
        self.write("Website deploys run at 03:00 UTC.")
        for prompt, quote in (("I was spinning my wheels on this all day.", "pin"), ("Please un-pin that.", "pin that"),
                              ("Un_pin it.", "pin it")):
            with self.subTest(prompt=prompt):
                self.say(prompt)
                [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session,
                                                                      id=seat.entries[-1], quote=quote))
                self.assertTrue(error)
                self.assertIn("are not in this session's newest prompt", text)
                self.assertNotIn("older prompt", text)
        self.say("Pin it.")                                  # words an older prompt does hold are still said to be
        self.say("Thanks.")
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[-1],
                                                              quote="Pin it"))
        self.assertIn("the quoted words are in an older prompt of this session, not its newest", text)

    def test_a_turn_marked_not_to_keep_holds_no_words(self):
        self.write("Website deploys run at 03:00 UTC.")
        self.say("Yes, pin it.")
        self.say("pin it #nokeep")
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session,
                                                              id=seat.entries[-1], quote="pin it"))
        self.assertTrue(error)
        self.assertIn("the server keeps no words for turn 2, this session's newest: it is marked not to keep", text)

    def test_before_any_prompt_there_is_nothing_to_pin_on(self):
        self.write("Website deploys run at 03:00 UTC.")
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session,
                                                              id=seat.entries[-1], quote="pin it"))
        self.assertTrue(error)
        self.assertIn("this session keeps no prompts to find the user's words in", text)

    def test_one_instruction_covers_one_entry(self):
        self.write("Website deploys run at 03:00 UTC.")
        self.write("The staging box never gets real data.")
        self.say("Pin it.")
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[0],
                                                              quote="Pin it"))
        self.assertFalse(error, text)
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[1],
                                                              quote="Pin it"))
        self.assertTrue(error, text)
        self.assertEqual(self.pinned(at=0) + self.pinned(at=1), [True, True, False, False])

    def test_a_record_written_pinned_on_the_users_words_is_pinned_in_both(self):
        self.say("Pin this: the staging box never gets real customer data.")
        results = self.both(lambda seat: seat.call(
            "memory_record", session=seat.session, kind="decision", source="stated", subject=SUBJECT,
            text="The staging box never gets real customer data.", pinned=True, quote="Pin this"))
        for seat, (text, error) in zip(self.seats, results):
            self.assertFalse(error, text)
            entry = RECORD_ID.search(text).group(1)
            self.assertTrue(seat.store.get_record(entry)["pinned"])
            self.assertEqual(seat.store.pin_events(entry)[0]["surface"], seat.surface)

    def test_a_pinned_record_is_replaced_on_the_users_words_in_both(self):
        self.write("Website deploys run at 03:00 UTC.")
        self.say("Pin it.")
        self.both(lambda seat: seat.call("memory_pin", session=seat.session, id=seat.entries[-1], quote="Pin it"))
        self.say("Yes, replace it and pin it.")
        results = self.both(lambda seat: seat.call(
            "memory_record", session=seat.session, kind="decision", source="stated", subject=SUBJECT,
            text="Website deploys run at 05:00 UTC since the move.", supersedes=seat.entries[-1], pinned=True,
            quote="replace it and pin it"))
        for seat, (text, error) in zip(self.seats, results):
            self.assertFalse(error, text)
            new = RECORD_ID.findall(text)[0]
            self.assertNotEqual(new, seat.entries[-1])
            self.assertEqual((seat.store.get_record(seat.entries[-1])["superseded_by"],
                              seat.store.get_record(new)["pinned"]), (new, 1))


class CrossingTests(CodexPinCase):
    """The two sessions on one service, as a person who uses both clients runs them."""

    def setUp(self):
        super().setUp()
        store, client = self.services["code"]
        self.codex = Seat(self, client, "codex", CODEX_SESSION)
        self.codex.store = store
        self.codex.start()
        self.seats = (self.code, self.codex)

    def test_neither_seat_pins_on_the_others_session(self):
        self.code.write("Website deploys run at 03:00 UTC.")
        self.codex.write("The kiosk firmware ships on Tuesdays.")
        self.say("Yes, pin it.")
        for seat, other, why in ((self.codex, self.code, "this call comes from Codex, by its client's name, and the "
                                                         "session it names is a Claude Code session"),
                                 (self.code, self.codex, "this call comes from Claude Code, by its client's name, and "
                                                         "the session it names is a Codex session")):
            text, error = seat.call("memory_pin", session=other.session, id=other.entries[-1], quote="pin it")
            self.assertTrue(error, text)
            self.assertIn(why, text)
        self.assertEqual(self.pinned(), [False, False])


class CopiesOffTests(CodexPinCase):
    COPIES = "off"

    def test_with_the_copies_off_neither_seat_can_pin_and_both_are_told_why(self):
        self.write("Website deploys run at 03:00 UTC.")
        self.say("Yes, pin it.")
        [(text, error), _] = self.both(lambda seat: seat.call("memory_pin", session=seat.session,
                                                              id=seat.entries[-1], quote="pin it"))
        self.assertTrue(error)
        self.assertIn("this session keeps no prompts to find the user's words in", text)
        self.assertIn("suggest the pin to the user instead", text)


class NoHooksTests(unittest.TestCase):
    """A session with none of Chronicle's hooks, such as a Codex session on the plugin alone: its prompts never reach
    the service, so it can only suggest a pin, as a chat seat does."""

    def test_a_session_with_no_hooks_can_only_suggest_a_pin(self):
        config = make_config()
        store = Store(config.db_path)
        client = TestClient(create_app(config, store))
        for surface in ("codex", "code"):
            with self.subTest(surface=surface):
                seat = Seat(self, client, surface, "")
                text, error = seat.call("memory_open", subject=SUBJECT)
                self.assertFalse(error, text)
                seat.session = re.search(r"Session (s_[a-z0-9]+)", text).group(1)
                self.assertEqual(store.get_session(seat.session)["surface"], surface)
                entry = seat.write("Website deploys run at 03:00 UTC.")
                text, error = seat.call("memory_pin", session=seat.session, id=entry, quote="pin it")
                self.assertTrue(error, text)
                self.assertIn("this session keeps no prompts to find the user's words in (a chat seat, a session "
                              "with none of Chronicle's hooks, or one with the conversation copies off)", text)
                self.assertIn("suggest the pin to the user instead; nothing was pinned", text)
                self.assertFalse(store.get_record(entry)["pinned"])

    def test_the_pins_document_says_which_sessions_pin_and_which_can_only_suggest(self):
        docs = pathlib.Path(__file__).resolve().parent.parent / "docs"     # the page, and its details beside it
        page = " ".join("\n".join((docs / name).read_text(encoding="utf-8")
                                  for name in ("pins.md", "pins-details.md")).split())
        for words in ("A Codex session connected with Chronicle's hooks pins and unpins as a Claude Code session "
                      "does: on the same words, with the same refusals.",
                      "A session with none of Chronicle's hooks, such as a Codex session on the plugin alone, keeps "
                      "no prompts, so it can only suggest a pin, as Claude Chat and ChatGPT do.",
                      "| A session that keeps no prompts | Claude Chat, ChatGPT, a session with none of Chronicle's "
                      "hooks, such as a Codex session on the plugin alone, or any session with the conversation "
                      "copies off | It can only suggest the pin to you. |"):
            self.assertIn(words, page)


if __name__ == "__main__":
    unittest.main()
