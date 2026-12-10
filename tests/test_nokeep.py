"""Not keeping a turn (marks.py, store layout 14): #nokeep marks one turn, #no-session a whole session. Nothing of a
marked turn is stored; a session mark removes the session's earlier text so that it leaves no trace in the store's file
or its write-ahead log; and the models see a marked turn only as its mark.

Stores are temporary folders only, and no model is called: the worker runs on the fake transport.
"""

import hashlib
import json
import re
import sqlite3
import unittest
from datetime import timedelta
from pathlib import Path

from starlette.testclient import TestClient

from parsica_chronicle import marks, mirror, viewer
from parsica_chronicle.app import create_app
from parsica_chronicle.hooks import hook_turn
from parsica_chronicle.render import turn_block
from parsica_chronicle.store import SCHEMA_VERSION, Store, utcnow
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport
from helpers import BACKGROUND, TOKEN, make_config, rewind

UUID = "5e0c1f2a-3b4d-4e5f-8a9b-0c1d2e3f4a5b"
# Two words that occur nowhere else, for looking through the store's raw bytes after a mark.
HIDDEN = "Xylophonequill Zanzibarflux"
TRACES = (b"lophonequi", b"nzibarflu", b"LOPHONEQUI", b"NZIBARFLU")


def payload(event, **fields):
    return {"session_id": UUID, "transcript_path": "/home/user/.claude/projects/x/transcript.jsonl",
            "cwd": "/home/user/website", "hook_event_name": event, **fields}


def file_holds(store: Store) -> bool:
    """Whether any trace of HIDDEN is in the store's file or its write-ahead log, as raw bytes."""
    data = b""
    for suffix in ("", "-wal"):
        path = Path(str(store.db_path) + suffix)
        if path.exists():
            data += path.read_bytes()
    return any(trace in data for trace in TRACES)


class MarkTests(unittest.TestCase):
    def test_a_mark_is_read_the_way_a_person_writes_it(self):
        for text in ("please #nokeep this", "#NoKeep", "(#nokeep)", "keep none of it. #nokeep.", "#nokeep\nmore"):
            self.assertTrue(marks.turn_marked(text), text)
        for text in ("#nokeeper", "x#nokeep", "##nokeep", "no keep", "", None):
            self.assertFalse(marks.turn_marked(text), text)
        for text in ("a #no-session b", "#No-Session", "#nokeep-session", "(#no-session)."):
            self.assertTrue(marks.session_marked(text), text)
            self.assertTrue(marks.turn_marked(text), text)                 # a session mark covers its own turn
        for text in ("#no-sessions", "#nokeep", "no session", "#no-session-x"):
            self.assertFalse(marks.session_marked(text), text)


class ClaudeCodeTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.store = Store(self.config.db_path)

    def prompt(self, text):
        return hook_turn(self.store, payload("UserPromptSubmit", prompt=text))

    def stop(self, text):
        return hook_turn(self.store, payload("Stop", last_assistant_message=text))

    def test_a_marked_turn_keeps_its_number_and_nothing_else(self):
        self.prompt("first, kept")
        self.stop("reply one")
        receipt = self.prompt(f"#nokeep {HIDDEN}")
        self.assertEqual((receipt["turn"], receipt["stored"], receipt.get("marked")), (2, "nothing", True))
        receipt = self.stop(f"a reply about {HIDDEN}")
        self.assertEqual((receipt["turn"], receipt["stored"], receipt.get("marked")), (2, "nothing", True))
        self.prompt("third")
        self.stop("reply three")
        turns = self.store.turns_between(UUID, 1, 3)
        self.assertEqual([(t["n"], t["nokeep"], t["prompt"], t["reply"]) for t in turns],
                         [(1, 0, "first, kept", "reply one"), (2, 1, "", ""), (3, 0, "third", "reply three")])
        self.assertFalse(file_holds(self.store))
        self.assertEqual(self.store.nokeep_counts(), {"turns": 1, "sessions": 0})

    def test_after_a_marked_turn_a_reply_with_no_new_prompt_is_never_stored_as_another_turn(self):
        self.prompt("#nokeep first")
        self.stop(HIDDEN)
        again = self.stop(HIDDEN)                              # the same Stop delivered twice
        self.assertEqual((again["stored"], again.get("repeat")), ("nothing", True))
        other = self.stop(f"another {HIDDEN}")                 # a reply with no prompt since: the marked turn's still
        self.assertEqual(other["stored"], "nothing")
        self.assertEqual(self.store.get_session(UUID)["turn_count"], 1)
        self.assertFalse(file_holds(self.store))

    def test_a_second_prompt_with_the_mark_removes_the_first_from_the_file(self):
        self.prompt(f"the first part {HIDDEN}")
        self.assertTrue(file_holds(self.store))
        self.prompt("#nokeep the second part")                 # the same turn: no reply came between
        turn = self.store.turns_between(UUID, 1, 1)[0]
        self.assertEqual((turn["nokeep"], turn["prompt"]), (1, ""))
        self.assertFalse(file_holds(self.store))

    def test_no_session_marks_every_turn_archived_ones_included_and_removes_their_text(self):
        self.prompt(f"{HIDDEN} one")
        self.stop("reply one")
        self.assertEqual(self.store.archive_turns(days=0, now=utcnow() + timedelta(days=1)), 1)
        self.prompt("two")
        self.stop(f"reply two {HIDDEN}")
        self.store.insert_journal(kind="checkpoint", text="Done: the first two turns.", session=UUID,
                                  surface="code", turns_from=1, turns_to=2)
        self.assertTrue(file_holds(self.store))
        receipt = self.prompt("#no-session from here on")
        self.assertEqual((receipt["turn"], receipt["stored"]), (3, "nothing"))
        self.stop("reply three")
        self.prompt("four")
        self.stop("reply four")
        turns = self.store.turns_between(UUID, 1, 4)
        self.assertEqual([(t["n"], t["archived"], t["nokeep"], t["prompt"], t["reply"]) for t in turns],
                         [(1, 1, 1, "", ""), (2, 0, 1, "", ""), (3, 0, 1, "", ""), (4, 0, 1, "", "")])
        self.assertIsNotNone(self.store.get_session(UUID)["nokeep_at"])
        self.assertFalse(file_holds(self.store))
        self.assertEqual(self.store.nokeep_counts(), {"turns": 4, "sessions": 1})
        page = viewer.overview_page(self.store, base="")
        self.assertIn("turns marked not to keep (#nokeep)", page)
        self.assertIn("sessions marked not to keep (#no-session)", page)
        # What was written from the earlier turns stays: it is durable memory, which Chronicle never deletes.
        self.assertEqual([e["text"] for e in self.store.journal_entries(session=UUID)], ["Done: the first two turns."])

    def test_an_older_sqlite_rebuilds_the_index_instead_and_still_leaves_no_trace(self):
        conn = sqlite3.connect(self.config.db_path)            # as on an SQLite older than 3.42: no secure delete
        for index in ("turns_fts", "turns_archive_fts"):       # in the search index itself
            conn.execute(f"INSERT INTO {index}({index}, rank) VALUES ('secure-delete', 0)")
        conn.commit()
        conn.close()
        self.store.index_secure = False
        self.prompt(f"{HIDDEN} one")
        self.stop(f"reply {HIDDEN}")
        self.prompt("#no-session")
        self.assertFalse(file_holds(self.store))

    def test_the_write_ahead_log_is_emptied_while_another_connection_is_open(self):
        reader = sqlite3.connect(self.config.db_path)          # the service holds connections of its own at once
        self.addCleanup(reader.close)
        reader.execute("SELECT count(*) FROM turns").fetchone()
        self.prompt(f"{HIDDEN} one")
        self.stop(f"reply {HIDDEN}")
        self.assertTrue(file_holds(self.store))
        self.prompt("#no-session")
        self.assertFalse(file_holds(self.store))

    def test_the_mark_is_read_only_in_what_the_person_types(self):
        self.prompt("an ordinary question")
        receipt = self.stop("I would mark it with #nokeep, or #no-session for all of it")
        self.assertEqual((receipt["stored"], receipt.get("marked")), ("reply", None))
        self.assertIsNone(self.store.get_session(UUID)["nokeep_at"])
        self.assertEqual(self.store.turns_between(UUID, 1, 1)[0]["reply"],
                         "I would mark it with #nokeep, or #no-session for all of it")

    def test_a_marked_turn_asked_for_by_its_id_says_it_was_not_kept(self):
        self.prompt(f"#nokeep {HIDDEN}")
        text = turn_block(self.store.turns_between(UUID, 1, 1)[0], full=True)
        self.assertIn("marked by the user not to keep", text)
        self.assertNotIn("Zanzibarflux", text)


SESSION = "codex-nokeep-session"
SUBJECT = "website"


class WhatStaysTests(unittest.TestCase):
    """What a mark does not touch is durable memory, and stays. The docstrings of marks.py and of the store once sent
    a person to the store viewer to delete it, where the viewer's pages only read and nothing in Chronicle deletes a
    record or a journal entry."""

    SOURCES = sorted((Path(__file__).resolve().parent.parent / "src" / "parsica_chronicle").rglob("*.py"))

    def test_the_only_rows_chronicle_deletes_are_old_conversation_copies(self):
        deleted: dict[str, set[str]] = {}
        for path in self.SOURCES:
            text = path.read_text(encoding="utf-8")
            for table in re.findall(r"DELETE\s+FROM\s+(\w+)", text, re.IGNORECASE):
                deleted.setdefault(table, set()).add(path.name)
            with self.subTest(file=path.name):                      # and none whose table this test cannot read
                self.assertNotRegex(text, r"(?i)DELETE\s+FROM\s+[^\w\s]")
        keys = {"oauth_clients", "oauth_grants", "oauth_tokens", "meta"}
        self.assertEqual(set(deleted) - keys, {"turns", "probe"})   # copies past their time; a row of an SQLite
                                                                    # probe's own table
        # A restore keeps the keys of the store it replaces. So it takes the copy's own keys out of its working
        # file, and the two records the service keeps of its tokens and of its rule for idle keys, before the
        # store's own go in (backup._carry_keys). Never from a store in use, and never anything a person wrote.
        self.assertEqual({table: deleted.get(table) for table in keys}, {table: {"backup.py"} for table in keys})
        source = (Path(__file__).resolve().parent.parent / "src" / "parsica_chronicle" / "backup.py").read_text(
            encoding="utf-8")
        self.assertEqual(re.findall(r'DELETE\s+FROM\s+\w+[^"]*', source),
                         ["DELETE FROM oauth_tokens", "DELETE FROM oauth_grants", "DELETE FROM oauth_clients",
                          "DELETE FROM meta WHERE key IN ('oauth_token_marks', 'oauth_idle_rule')"])

    def test_nothing_says_the_viewer_deletes(self):
        self.assertGreater(len(self.SOURCES), 50)
        for path in self.SOURCES:
            with self.subTest(file=path.name):
                self.assertNotRegex(" ".join(path.read_text(encoding="utf-8").split()),
                                    r"(?i)deletes? (it|them|one) in the (store )?viewer")
        self.assertIn("Chronicle deletes neither, and the store viewer's pages only read",
                      " ".join((marks.__doc__ or "").split()))
        self.assertIn("read-only pages", viewer.__doc__ or "")


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.auth = {"Authorization": "Bearer " + TOKEN}
        response = self.post("start", self.payload("SessionStart", source="startup"))
        self.assertEqual(response.status_code, 200, response.text)

    def payload(self, event, **fields):
        """A Codex event as its client sends it: the event id is the hash of the event's own content."""
        body = {"session_id": SESSION, "subject": SUBJECT, "cwd": "/workspace/website", "hook_event_name": event,
                **fields}
        encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        body["event_id"] = hashlib.sha256(encoded).hexdigest()
        return body

    def post(self, route, body):
        return self.client.post("/hooks/" + route + "?surface=codex", json=body, headers=self.auth)

    def turn(self, event, turn_id, **fields):
        response = self.post("turn", self.payload(event, turn_id=turn_id, **fields))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_a_marked_codex_turn_stores_no_text_whichever_message_comes_first(self):
        first = self.turn("Stop", "turn-1", last_assistant_message=f"a reply about {HIDDEN}")
        self.assertEqual(first["stored"], "reply")
        self.assertTrue(file_holds(self.store))
        receipt = self.turn("UserPromptSubmit", "turn-1", prompt="#nokeep that one")
        self.assertEqual((receipt["stored"], receipt.get("marked")), ("nothing", True))
        turn = self.store.turns_between(SESSION, 1, 1)[0]
        self.assertEqual((turn["nokeep"], turn["prompt"], turn["reply"]), (1, "", ""))
        self.assertFalse(file_holds(self.store))
        with self.store.connect() as conn:                     # the fingerprints stay, so a repeat is still known
            row = conn.execute("SELECT prompt_hash, reply_hash FROM codex_turns WHERE session = ?", (SESSION,)).fetchone()
        self.assertTrue(row["prompt_hash"] and row["reply_hash"])

    def test_no_session_from_codex_marks_the_session_and_removes_its_turns(self):
        self.turn("UserPromptSubmit", "turn-1", prompt=f"{HIDDEN} first")
        self.turn("Stop", "turn-1", last_assistant_message="the first reply")
        receipt = self.turn("UserPromptSubmit", "turn-2", prompt="#no-session")
        self.assertEqual(receipt["stored"], "nothing")
        later = self.turn("Stop", "turn-2", last_assistant_message=f"a later reply {HIDDEN}")
        self.assertEqual(later["stored"], "nothing")
        self.assertEqual([t["nokeep"] for t in self.store.turns_between(SESSION, 1, 2)], [1, 1])
        self.assertIsNotNone(self.store.get_session(SESSION)["nokeep_at"])
        self.assertFalse(file_holds(self.store))

    def test_an_interrupted_turn_that_was_marked_gets_no_capture_note(self):
        for turn_id, prompt in (("turn-1", "#nokeep unfinished"), ("turn-2", "an ordinary unfinished request")):
            self.turn("UserPromptSubmit", turn_id, prompt=prompt)
            self.assertEqual(self.post("turn", self.payload("Interrupt", turn_id=turn_id)).status_code, 200)
            self.turn("Stop", turn_id, last_assistant_message=f"the late reply {HIDDEN}" if turn_id == "turn-1"
                      else "a late reply")
        notes = [e["text"] for e in self.store.journal_entries(session=SESSION) if "Capture update" in e["text"]]
        self.assertEqual(len(notes), 1)                        # the ordinary turn's, as before
        self.assertIn(f"{SESSION}#2", notes[0])
        self.assertFalse(file_holds(self.store))


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = Store(self.config.db_path)
        self.transport = FakeTransport()
        self.worker = Worker(self.store, self.config, self.transport, poll_seconds=0.05)
        self.addCleanup(self.worker.stop, 2)

    def turns(self, *prompts):
        for text in prompts:
            hook_turn(self.store, payload("UserPromptSubmit", prompt=text), background=True)
            hook_turn(self.store, payload("Stop", last_assistant_message=f"reply to {text}"), background=True)

    def test_the_models_see_a_marked_turn_only_as_its_mark(self):
        self.turns("one", f"#nokeep {HIDDEN}", "three")
        turns = mirror.usable(self.store.turns_between(UUID, 1, 3))
        text = mirror.checkpoint_prompt(self.store.get_session(UUID), 1, 3, turns, None, [])
        self.assertIn("--- Turn 2", text)
        self.assertIn(marks.PLACEHOLDER, text)
        self.assertNotIn("Zanzibarflux", text)
        self.assertIn("reply to three", text)

    def test_a_stretch_of_marked_turns_makes_no_call_and_writes_nothing(self):
        self.turns("#no-session", "two", "three")
        self.store.queue_job("checkpoint", f"{UUID}:1-3")
        self.assertTrue(self.worker.run_once())
        self.store.queue_job("ingest", f"{UUID}:1-3")
        self.worker.run_once()
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.store.get_session(UUID)["last_checkpoint_turn"], 3)
        self.assertEqual(self.store.journal_entries(session=UUID), [])


class UpgradeTests(unittest.TestCase):
    def test_a_layout_13_store_gets_the_marks_and_keeps_its_turns(self):
        config = make_config()
        store = Store(config.db_path)
        hook_turn(store, payload("UserPromptSubmit", prompt="kept as it was"))
        rewind(config.db_path, 13)
        upgraded = Store(config.db_path)
        self.assertEqual((upgraded.meta_get("schema_version"), SCHEMA_VERSION), ("26", 26))
        turn = upgraded.turns_between(UUID, 1, 1)[0]
        self.assertEqual((turn["prompt"], turn["nokeep"]), ("kept as it was", 0))
        self.assertIsNone(upgraded.get_session(UUID)["nokeep_at"])


if __name__ == "__main__":
    unittest.main()
