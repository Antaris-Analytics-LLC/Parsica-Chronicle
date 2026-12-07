"""Each line the service writes in its log is one line, whatever text a client sent. The protocol version a client asks
for, a tool's name, the session argument, a request id a client cancels, a hook's fields and the session id it names, an
address and an OAuth client's name are each written made visible (store.visible), so no line break in one starts a
second, forged line. A hook that fails on the /t/<token>/ door is written with the token masked, as the access log
writes it. Temporary folders only; no model is called."""

import ast
import asyncio
import json
import re
import sqlite3
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from starlette.datastructures import URL
from starlette.requests import HTTPConnection, Request
from starlette.testclient import TestClient

from parsica_chronicle import hooks, mirror
from parsica_chronicle import store as store_module
from parsica_chronicle.app import create_app
from parsica_chronicle.llm import Reply
from parsica_chronicle.mcp_http import LATEST_PROTOCOL
from parsica_chronicle.store import Store, normalize, utcnow
from parsica_chronicle.worker import MAX_ATTEMPTS, Worker

from fakes import KEY_A, FakeTransport, by_job, checkpoint_output, ingest_output, judge_output, refusal
from helpers import BACKGROUND, TOKEN, make_config

ROOT = Path(__file__).resolve().parent.parent
FORGED = "INFO:parsica_chronicle.mcp:tool memory_pin session=s_forged ok in 1 ms (client claude-code)"
# Each way to break a line in two, and how a log line shows it: a line feed, a carriage return, the C1 next line and
# the line separator.
BREAKS = {"\n": "\\n", "\r": "\\r", chr(0x85): "\\x85", chr(0x2028): "\\u2028"}
SID = "s\nINFO:x-0f1e2d3c-4b5a-6978"       # a session id a client gave, a line break in its first 8 characters
SHORT = "s\\nINFO:x"                        # and as a log line names it
WHOLE = "s\\nINFO:x-0f1e2d3c-4b5a-6978"       # the whole id, as an error that names the session shows it
STRETCH = WHOLE + ":1-2"                    # its turns 1 to 2, a job's target, as a log line names it
RLO = chr(0x202E)                           # a right-to-left override: no line break, and nothing a person can see
EMPTY = checkpoint_output(done=[], decided=[], ruled_out=[], open=[], next=[])


def messages(logs):
    return [record.getMessage() for record in logs.records]


class LogCase(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.auth = {"Authorization": f"Bearer {TOKEN}"}
        self.client = TestClient(create_app(self.config))

    def assertOneLineEach(self, logs):
        self.assertTrue(logs.records)
        for record in logs.records:
            message = record.getMessage()
            self.assertEqual(message.splitlines(), [message], message)


class McpLinesTests(LogCase):
    def rpc(self, method, params, transport=None, msg_id=1):
        headers = {**self.auth, "Mcp-Session-Id": transport} if transport else self.auth
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if msg_id is not None:
            body["id"] = msg_id
        return self.client.post("/mcp", headers=headers, json=body)

    def initialize(self, protocol="2025-06-18"):
        response = self.rpc("initialize", {"protocolVersion": protocol, "capabilities": {},
                                           "clientInfo": {"name": "claude-code", "version": "2.1.336"}})
        self.assertEqual(response.status_code, 200)
        return response.headers["mcp-session-id"]

    def test_the_protocol_version_a_client_asks_for_is_one_line(self):
        for brk, shown in BREAKS.items():
            with self.subTest(shown=shown), self.assertLogs("parsica_chronicle", "INFO") as logs:
                self.initialize("2025-06-18" + brk + FORGED)
            self.assertOneLineEach(logs)
            [line] = [m for m in messages(logs) if m.startswith("initialize from ")]
            self.assertIn(f"(protocol 2025-06-18{shown}{FORGED} -> {LATEST_PROTOCOL}, transport t_", line)

    def test_a_tools_name_and_its_session_argument_are_one_line(self):
        transport = self.initialize()
        for brk, shown in BREAKS.items():
            with self.subTest(shown=shown), self.assertLogs("parsica_chronicle", "INFO") as logs:
                self.rpc("tools/call", {"name": "memory_recent" + brk + FORGED, "arguments": {}}, transport)
                self.rpc("tools/call", {"name": "memory_recent", "arguments": {"session": "s_x" + brk + FORGED}},
                         transport)
            self.assertOneLineEach(logs)
            lines = [m for m in messages(logs) if m.startswith("tool ")]
            self.assertEqual(len(lines), 2, lines)
            self.assertTrue(lines[0].startswith(f"tool memory_recent{shown}{FORGED} session=- error in "), lines[0])
            self.assertTrue(lines[1].startswith(f"tool memory_recent session=s_x{shown}{FORGED} "), lines[1])

    def test_a_request_id_a_client_cancels_is_one_line(self):
        transport = self.initialize()
        for brk, shown in BREAKS.items():
            with self.subTest(shown=shown), self.assertLogs("parsica_chronicle", "INFO") as logs:
                response = self.rpc("notifications/cancelled", {"requestId": "7" + brk + FORGED}, transport, None)
                self.assertEqual(response.status_code, 202)
            self.assertOneLineEach(logs)
            self.assertIn(f"client cancelled request 7{shown}{FORGED}", messages(logs))
        with self.assertLogs("parsica_chronicle", "INFO") as logs:                 # a number, as before
            self.rpc("notifications/cancelled", {"requestId": 7}, transport, None)
        self.assertIn("client cancelled request 7", messages(logs))


class HookLinesTests(LogCase):
    def post(self, route, **fields):
        body = {"session_id": SID, "cwd": "/home/user/Website", **fields}
        response = self.client.post(f"/hooks/{route}", headers=self.auth, json=body)
        self.assertLess(response.status_code, 300, response.text)

    def test_a_hooks_fields_and_the_session_it_names_are_one_line(self):
        with self.assertLogs("parsica_chronicle", "INFO") as logs:
            self.post("start", hook_event_name="SessionStart\n" + FORGED, source="startup\n" + FORGED,
                      cwd="/home/user/Website\n" + FORGED, model="not a model\n" + FORGED)
            self.post("turn", hook_event_name="UserPromptSubmit")                  # no prompt field
            self.post("turn", hook_event_name="Stop")                              # no reply field
            self.post("turn", hook_event_name="Elsewhere\n" + FORGED, **{"key\n" + FORGED: 1})
            self.post("turn", hook_event_name="")                                  # no event at all
            self.post("end", hook_event_name="SessionEnd", reason="logout\n" + FORGED)
            # A session no start hook registered is registered by the first hook that names it.
            self.post("turn", session_id="t\nINFO:y-0f1e2d3c-4b5a-6978", hook_event_name="UserPromptSubmit\n" + FORGED,
                      prompt="Hi")
        self.assertOneLineEach(logs)
        said = messages(logs)
        for words in (f"session t\\nINFO:y registered by a UserPromptSubmit\\n{FORGED} hook",
                      f"turn hook for t\\nINFO:y with unexpected event UserPromptSubmit\\n{FORGED}; keys: cwd, "
                      f"hook_event_name, prompt, session_id",
                      f"turn hook for {SHORT} with no event; keys: cwd, hook_event_name, session_id",
                      f"a SessionStart\\n{FORGED} hook named a model that is not a model's name; not stored",
                      f"session {SHORT} start (startup\\n{FORGED}) subject=website\\n{FORGED.lower()}",
                      f"UserPromptSubmit for {SHORT} carried no prompt field; keys: cwd, hook_event_name, session_id",
                      f"Stop for {SHORT} carried no last_assistant_message; keys: cwd, hook_event_name, session_id",
                      f"turn hook for {SHORT} with unexpected event Elsewhere\\n{FORGED}; keys: cwd, "
                      f"hook_event_name, key\\n{FORGED}, session_id",
                      f"session {SHORT} ended (logout\\n{FORGED}) after 1 turns"):
            self.assertTrue(any(words in line for line in said), (words, said))

    def test_a_second_start_and_a_reply_that_comes_again_are_one_line_each(self):
        """Two more of the hooks' lines that name a session and write a client's own text: a start answered with
        an empty opening, since the session read the journal a moment ago, and a reply that came a second time."""
        with self.assertLogs("parsica_chronicle", "INFO") as logs:
            for _ in range(2):
                self.post("start", hook_event_name="SessionStart", source="startup\n" + FORGED)
            self.post("turn", hook_event_name="UserPromptSubmit", prompt="Hi")
            for _ in range(2):
                self.post("turn", hook_event_name="Stop", last_assistant_message="Hello.")
        self.assertOneLineEach(logs)
        said = messages(logs)
        for words in (f"session {SHORT} start (startup\\n{FORGED}) answered with an empty opening: it read the journal "
                      f"a moment ago",
                      f"session {SHORT}: the reply to turn 1 came again; nothing stored"):
            self.assertIn(words, said)

    def test_a_model_that_looks_like_a_credential_is_named_in_one_line(self):
        model = "sk-" + "ant-" + "api03-" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0U1v2W3x4Y5z6"
        with self.assertLogs("parsica_chronicle", "INFO") as logs:
            self.post("start", hook_event_name="SessionStart\n" + FORGED, model=model)
        self.assertOneLineEach(logs)
        self.assertIn(f"the model field of a SessionStart\\n{FORGED} hook looks like a credential; not stored",
                      messages(logs))
        self.assertFalse(any(model in line for line in logs.output))


class WorkerLinesTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = Store(self.config.db_path)
        self.store.use_secrets(self.config.tokens)
        self.worker = Worker(self.store, self.config, FakeTransport(default=by_job(checkpoint=EMPTY)),
                             poll_seconds=0.05)
        self.addCleanup(self.worker.stop, 2)
        hooks.hook_start(self.store, {"session_id": SID, "cwd": "/home/user/Website",
                                      "hook_event_name": "SessionStart"})
        for n in (1, 2):
            hooks.hook_turn(self.store, {"session_id": SID, "hook_event_name": "UserPromptSubmit",
                                         "prompt": f"Step {n}, please"}, background=True)
            hooks.hook_turn(self.store, {"session_id": SID, "hook_event_name": "Stop",
                                         "last_assistant_message": f"Step {n} is done."}, background=True)

    def run_job(self, kind, target):
        job = self.store.queue_job(kind, target, priority=100)
        self.assertIsNotNone(job)
        # The worker's own logger: other test modules stop it passing lines up (propagate = False) when they load,
        # and a whole run loads every module first.
        with self.assertLogs("parsica_chronicle.worker", "INFO") as logs:
            self.assertTrue(self.worker.run_once())
        for record in logs.records:
            message = record.getMessage()
            self.assertEqual(message.splitlines(), [message], message)
        return job, messages(logs)

    def test_a_checkpoint_names_its_session_in_one_line(self):
        _, said = self.run_job("checkpoint", f"{SID}:1-2")
        self.assertIn(f"checkpoint for {SHORT} turns 1 to 2: the model found nothing to record", said)

    def test_a_refused_job_names_its_target_and_its_cause_in_one_line(self):
        nobody = "t\n" + FORGED
        job, said = self.run_job("checkpoint", f"{nobody}:1-2")
        self.assertIn(f"job {job} (checkpoint t\\n{FORGED}:1-2) failed: the session t\\n{FORGED} is not in the store",
                      said)

    def test_a_job_that_raises_says_why_it_is_tried_again_in_one_line(self):
        raises = mock.Mock(side_effect=RuntimeError("boom\n" + FORGED))
        with mock.patch.dict(self.worker.handlers, {"checkpoint": raises}):
            job, said = self.run_job("checkpoint", f"{SID}:1-2")
        self.assertIn(f"job {job} (checkpoint s\\nINFO:x-0f1e2d3c-4b5a-6978:1-2) raised", said)
        self.assertTrue(any(line.startswith(f"job {job} (checkpoint s\\nINFO:x-0f1e2d3c-4b5a-6978:1-2) will retry in ")
                            and line.endswith(f": RuntimeError: boom {FORGED}") for line in said), said)

    # Four of the worker's lines write text from outside the service and had no test of their own before these. Each is
    # written made visible, one line: a session's id as its client gave it, and an error's text, which can hold what a
    # model's provider sent back.

    EARLIER = "The journal hostname is journal.example.com, chosen on October 18 because example.com stays."
    LATER = "The server hostname is journal.example.com; it was picked on October 18 since the apex stays."

    def worker_with(self, reply):
        self.worker = Worker(self.store, self.config, FakeTransport(default=reply), poll_seconds=0.05)
        self.addCleanup(self.worker.stop, 2)

    def reads(self, judge=None):
        """A model that reads one record out of a stretch; *judge* answers the judge, where one is asked."""
        return by_job(checkpoint=EMPTY, ingest=ingest_output(("fact", self.LATER)), judge=judge)

    @staticmethod
    def twice(real):
        """*real* called twice over: what a second run of the same turns meets once the first has written them.
        The store refuses the second (IngestDone) in its own words, which name the session whole."""
        def both(*args, **kwargs):
            real(*args, **kwargs)
            return real(*args, **kwargs)
        return both

    def test_an_idle_sessions_final_checkpoint_names_its_target_in_one_line(self):
        with self.assertLogs("parsica_chronicle.worker", "INFO") as logs:
            queued = self.worker.sweep(now=utcnow() + timedelta(hours=3))
        self.assertEqual(queued, [f"{SID}:1-2"])
        self.assertEqual(messages(logs), [f"idle session: final checkpoint queued for {STRETCH}"])

    def test_a_job_every_model_refused_says_why_in_one_line(self):
        self.worker_with(lambda model, user: refusal(model, "cyber\n" + FORGED))
        job, said = self.run_job("checkpoint", f"{SID}:1-2")
        self.assertTrue(any(line.startswith(f"job {job} (checkpoint {STRETCH}) failed: every model failed: "
                                            f"claude-sonnet-5 refused (cyber\\n{FORGED}); ") for line in said), said)

    def judged(self):
        """A stretch whose one record has a record near it in the store, so the judge is asked."""
        self.store.insert_record(kind="fact", text=self.EARLIER, text_norm=normalize(self.EARLIER), source="stated",
                                 subject="website")

    def test_a_stretch_whose_judge_every_model_refused_says_so_in_one_line(self):
        self.worker_with(self.reads(judge=lambda model, user: refusal(model, "cy" + RLO + "ber")))
        self.judged()
        job, said = self.run_job("ingest", f"{SID}:1-2")
        self.assertTrue(any(line.startswith(f"ingest for {SHORT} turns 1 to 2: returned 1, written 1, ")
                            for line in said), said)
        self.assertTrue(any(line.startswith(
            f"job {job} (ingest {STRETCH}) failed: the 1 record(s) of turns 1 to 2 are written, each as new; the "
            f"judge's comparisons of them are still owed: every model failed: claude-sonnet-5 refused "
            f"(cy\\u202eber); ") for line in said), said)

    def owed(self):
        """A stretch whose records are written with the judge's comparisons owed, and a judge that now answers."""
        answers = {"judge": lambda model, user: refusal(model, "cyber")}
        self.worker_with(self.reads(judge=lambda model, user: answers["judge"](model, user)))
        self.judged()
        self.run_job("ingest", f"{SID}:1-2")
        answers["judge"] = lambda model, user: judge_output()

    def test_comparisons_that_were_owed_are_said_in_one_line(self):
        self.owed()
        _, said = self.run_job("ingest", f"{SID}:1-2")
        self.assertTrue(any(line.startswith(f"ingest for {SHORT} turns 1 to 2, the judge's comparisons that were owed: "
                                            f"judged 1, ") for line in said), said)

    def test_comparisons_another_run_settled_first_are_said_in_one_line(self):
        self.owed()
        with mock.patch.object(mirror, "settle_ingest", self.twice(mirror.settle_ingest)):
            _, said = self.run_job("ingest", f"{SID}:1-2")
        self.assertIn(f"ingest for {SHORT}: the comparisons of turns 1 to 2 of {WHOLE} are not owed; nothing was "
                      f"applied a second time", said)

    def test_a_stretch_another_run_wrote_first_is_said_in_one_line(self):
        self.worker_with(self.reads())
        with mock.patch.object(mirror, "apply_ingest", self.twice(mirror.apply_ingest)):
            _, said = self.run_job("ingest", f"{SID}:1-2")
        self.assertIn(f"ingest for {SHORT}: turns 1 to 2 of {WHOLE} hold an ingest receipt already; nothing was "
                      f"written a second time", said)

    def test_a_stretch_split_in_two_is_said_in_one_line(self):
        with mock.patch.object(mirror, "INGEST_READ_CHARS", 1):               # more than one reply can carry
            _, said = self.run_job("ingest", f"{SID}:1-2")
        self.assertEqual(said, [f"ingest for {SHORT} turns 1 to 2: more than one reply can carry; split into turns "
                                f"1 to 1 and 2 to 2"])

    def test_a_stretch_another_run_split_first_is_said_in_one_line(self):
        with mock.patch.object(mirror, "INGEST_READ_CHARS", 1), \
                mock.patch.object(mirror, "split_stretch", self.twice(mirror.split_stretch)):
            _, said = self.run_job("ingest", f"{SID}:1-2")
        self.assertIn(f"ingest for {SHORT}: turns 1 to 2 of {WHOLE} hold an ingest receipt already; nothing was "
                      f"written a second time", said)

    def test_a_reading_that_is_not_due_is_said_in_one_line(self):
        """A further reading of a turn (store layout 21) that the store does not hold as due, as when another run
        read it first: the store's own error names the session whole."""
        self.worker_with(self.reads())
        due = [{"reading": "late", "state": "due", "records": []}]
        with mock.patch.dict(store_module.READINGS_ON, {"late": True}), \
                mock.patch.object(self.store, "readings", return_value=due):
            _, said = self.run_job("ingest", f"{SID}:1-1")
        self.assertIn(f"ingest for {SHORT}: the late reading of turn 1 of {WHOLE} is not due; nothing was written a "
                      f"second time", said)

    def test_a_reading_that_is_due_is_said_in_one_line(self):
        """A further reading of a turn that is due, switched on for this test alone: the turn's stretch is read,
        the reading is queued as a message that came late queues it, and the worker reads the turn again."""
        self.worker_with(self.reads())
        self.run_job("ingest", f"{SID}:1-2")
        patch = mock.patch.dict(store_module.READINGS_ON, {"late": True})
        patch.start()
        self.addCleanup(patch.stop)
        self.assertTrue(self.store.queue_reading(SID, 1, "late", 10))                # which queues its own job
        [job] = self.store.jobs(kind="ingest", state="queued")
        with self.store.connect() as conn:                                           # ahead of the first run's work
            conn.execute("UPDATE jobs SET priority = 100 WHERE id = ?", (job["id"],))
        [line] = [line for line in self.again(job["id"]) if ", the late reading: " in line]
        self.assertTrue(line.startswith(f"ingest for {SHORT} turn 1, the late reading: returned 1, "), line)
        self.assertEqual(self.store.readings(SID, 1)[0]["state"], "written")

    def again(self, job):
        """The job's next try, with no wait for it."""
        with self.store.connect() as conn:
            conn.execute("UPDATE jobs SET run_after = NULL WHERE id = ?", (job,))
        with self.assertLogs("parsica_chronicle.worker", "INFO") as logs:
            self.assertTrue(self.worker.run_once())
        for line in messages(logs):
            self.assertEqual(line.splitlines(), [line], line)
        return messages(logs)

    def enrichment_never_queued(self):
        """As a writer before the one that queues an entry's enrichment in the same write left the store."""
        with self.store.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE kind = 'enrich'")

    def test_a_checkpoint_written_before_is_said_in_one_line(self):
        """A run cut short after it wrote its checkpoint, whose entry has no enrichment queued: the next try finds
        the checkpoint written and queues what is missing."""
        self.worker_with(by_job())
        job = self.store.queue_job("checkpoint", f"{SID}:1-2", priority=100)
        with mock.patch.object(self.store, "mark_checkpoint_turn", side_effect=RuntimeError("cut short")), \
                self.assertLogs("parsica_chronicle.worker", "INFO"):
            self.assertTrue(self.worker.run_once())
        self.assertIsNotNone(self.store.checkpoint_entry(SID, 1, 2))
        self.enrichment_never_queued()
        self.assertIn(f"checkpoint for {SHORT} turns 1 to 2, written before: its enrichment queued", self.again(job))

    def test_a_stretch_read_before_is_said_in_one_line(self):
        """The same for an ingest: its records are written and the work that follows them is not done. The next
        try finds the stretch's receipt and does what is missing."""
        self.worker_with(self.reads())
        self.run_job("ingest", f"{SID}:1-2")
        self.enrichment_never_queued()
        _, said = self.run_job("ingest", f"{SID}:1-2")
        self.assertEqual(said, [f"ingest for {SHORT} turns 1 to 2, read before: enrich_queued 1, rule_links 0, "
                                f"checks_queued 0"])

    def test_a_judge_that_runs_out_of_room_is_said_in_one_line(self):
        """Two records with a record near each, and a judge whose first reply stops at its limit: it is asked
        again for each half."""
        cap = ("The ingest cap is a setting, CHRONICLE_INGEST_CAP, with 10 records per stretch by default.",
               "The ingest cap setting CHRONICLE_INGEST_CAP now allows 20 records per stretch by default.")
        asked = []

        def judge(model, user):
            asked.append(user)
            if len(asked) == 1:                                    # a reply that ran out of room
                return Reply(model=model, text='{"judgments": [{"n": 1, "label": "sto', stop_reason="max_tokens",
                             input_tokens=900, output_tokens=mirror.JUDGE_MAX_TOKENS)
            return judge_output()

        self.worker_with(by_job(checkpoint=EMPTY, ingest=ingest_output(("fact", self.LATER), ("fact", cap[1])),
                                judge=judge))
        self.judged()
        self.store.insert_record(kind="fact", text=cap[0], text_norm=normalize(cap[0]), source="stated",
                                 subject="website")
        _, said = self.run_job("ingest", f"{SID}:1-2")
        self.assertIn(f"ingest for {SHORT} turns 1 to 2: the judge's reply ran out of room for 2 records; asking for "
                      f"each half", said)
        self.assertEqual(len(asked), 3)

    def test_a_stretch_closed_at_a_hook_names_its_session_in_one_line(self):
        """The hook's line for a checkpoint it queues, when a turn closes a stretch."""
        with self.assertLogs("parsica_chronicle.hooks", "INFO") as logs:
            hooks.hook_turn(self.store, {"session_id": SID, "hook_event_name": "UserPromptSubmit",
                                         "prompt": "Step 3, please"}, background=True, stretch_chars=10)
            hooks.hook_turn(self.store, {"session_id": SID, "hook_event_name": "Stop",
                                         "last_assistant_message": "Step 3 is done."}, background=True,
                            stretch_chars=10)
        said = messages(logs)
        for line in said:
            self.assertEqual(line.splitlines(), [line], line)
        self.assertTrue(any(re.fullmatch(re.escape(f"session {SHORT} turn 3: checkpoint job ") + r"\d+"
                                         + re.escape(" queued for turns 1 to 1"), line) for line in said), said)

    def test_a_job_that_gives_up_says_why_in_one_line(self):
        raises = mock.Mock(side_effect=RuntimeError("boom" + RLO + FORGED))
        job = self.store.queue_job("checkpoint", f"{SID}:1-2", priority=100)
        with mock.patch.dict(self.worker.handlers, {"checkpoint": raises}), \
                self.assertLogs("parsica_chronicle.worker", "INFO") as logs:
            for _ in range(MAX_ATTEMPTS):
                self.assertTrue(self.worker.run_once())
                with self.store.connect() as conn:                         # the wait before the next try, skipped
                    conn.execute("UPDATE jobs SET run_after = NULL WHERE id = ?", (job,))
        said = messages(logs)
        for wait in (60, 180, 300):                                            # each try before the last
            self.assertIn(f"job {job} (checkpoint {STRETCH}) will retry in {wait}s: RuntimeError: "
                          f"boom\\u202e{FORGED}", said)
        self.assertIn(f"job {job} (checkpoint {STRETCH}) failed after {MAX_ATTEMPTS} attempts: RuntimeError: "
                      f"boom\\u202e{FORGED}", said)


class StoreLinesTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.store = Store(self.config.db_path)
        self.store.use_secrets(self.config.tokens)
        hooks.hook_start(self.store, {"session_id": SID, "cwd": "/home/user/Website",
                                      "hook_event_name": "SessionStart"})

    def test_a_masked_credential_names_its_session_in_one_line(self):
        with self.assertLogs("parsica_chronicle.store", "INFO") as logs:
            hooks.hook_turn(self.store, {"session_id": SID, "hook_event_name": "UserPromptSubmit",
                                         "prompt": f"the token is {TOKEN}"})
        [line] = messages(logs)
        self.assertTrue(line.startswith(f"masked 1 credential(s) in the prompt of turn 1, session {SHORT}: "), line)

    def test_a_seen_stamp_left_for_later_names_its_reader_in_one_line(self):
        writer = self.store.mint_session("chat")["id"]
        note, _ = self.store.insert_journal(kind="note", text="for you", for_=SID, session=writer, surface="chat")
        held = sqlite3.connect(self.config.db_path, isolation_level=None)
        held.execute("BEGIN IMMEDIATE")
        try:
            with self.assertLogs("parsica_chronicle.store", "INFO") as logs:
                self.assertEqual(self.store.stamp_seen([note], self.store.get_session(SID)), [])
        finally:
            held.execute("ROLLBACK")
            held.close()
        [line] = messages(logs)
        self.assertTrue(line.startswith(f"seen not stamped for 1 note(s) shown to {SHORT}: "), line)


class AccessLineTests(LogCase):
    def test_an_address_with_a_line_break_in_it_is_one_line(self):
        for encoded, shown in (("%0A", "\\n"), ("%0D", "\\r"), ("%C2%85", "\\x85"), ("%E2%80%A8", "\\u2028")):
            with self.subTest(shown=shown), self.assertLogs("parsica_chronicle.access", "INFO") as logs:
                self.client.get(f"/nothing{encoded}FORGED")
            self.assertOneLineEach(logs)
            [line] = messages(logs)
            self.assertRegex(line, r"^testclient GET /nothing" + re.escape(shown) + r"FORGED 404 \d+ms$")

    def test_the_address_a_request_came_from_is_one_line(self):
        """The access line's address had no test of its own before this one. The address is the client's own text where
        a proxy passes it on in a header, so a line break in it shows as an escape."""
        app = create_app(self.config)

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            pass

        for brk, shown in BREAKS.items():
            scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": "http",
                     "method": "GET", "path": "/nothing", "raw_path": b"/nothing", "query_string": b"",
                     "root_path": "", "headers": [(b"host", b"testserver")], "server": ("testserver", 80),
                     "client": ("203.0.113.9" + brk + FORGED, 50000)}      # as a server hands the service a request
            with self.subTest(shown=shown), self.assertLogs("parsica_chronicle.access", "INFO") as logs:
                asyncio.run(app(scope, receive, send))
            self.assertOneLineEach(logs)
            [line] = messages(logs)
            self.assertRegex(line, r"^203\.0\.113\.9" + re.escape(shown + FORGED) + r" GET /nothing 404 \d+ms$")

    def test_the_method_of_a_request_is_one_line(self):
        """The same for the method, which a server hands on as the client sent it."""
        for brk, shown in BREAKS.items():
            with self.subTest(shown=shown), self.assertLogs("parsica_chronicle.access", "INFO") as logs:
                self.client.request("GET" + brk + "FORGED", "/nothing")
            self.assertOneLineEach(logs)
            [line] = messages(logs)
            self.assertRegex(line, r"^testclient GET" + re.escape(shown) + r"FORGED /nothing 40[45] \d+ms$")


class OAuthLineTests(LogCase):
    def test_a_client_name_given_at_registration_is_one_line(self):
        with self.assertLogs("parsica_chronicle.oauth", "INFO") as logs:
            response = self.client.post("/oauth/register", json={"client_name": "Name\n" + FORGED,
                                                                 "redirect_uris": ["https://example.com/cb"]})
            self.assertEqual(response.status_code, 201)
        self.assertOneLineEach(logs)
        [line] = messages(logs)
        self.assertRegex(line, r"^oauth: client c_\S+ registered \(Name\\n" + re.escape(FORGED) + r", none\)$")


class TokenTests(unittest.TestCase):
    def test_a_hook_that_fails_on_the_door_writes_no_token_in_the_log(self):
        """A Claude Code hook that failed on the /t/<token>/ door wrote its whole address in the log, the token in
        it. It is written as the access log writes it, with the token masked, and a hook sent with the token in a
        header is written as before."""
        with mock.patch("parsica_chronicle.app.hook_start", side_effect=RuntimeError("boom")):
            client = TestClient(create_app(make_config()))
        body = {"session_id": "0f1e2d3c", "hook_event_name": "SessionStart"}
        with self.assertLogs("parsica_chronicle", "INFO") as logs:
            door = client.post(f"/t/{TOKEN}/hooks/start", json=body)
            header = client.post("/hooks/start", headers={"Authorization": f"Bearer {TOKEN}"}, json=body)
        self.assertEqual((door.status_code, header.status_code), (500, 500))
        self.assertEqual([m for m in messages(logs) if m.startswith("hook ")],
                         ["hook /t/***/hooks/start failed", "hook /hooks/start failed"])
        self.assertFalse([line for line in logs.output if TOKEN in line])           # nor in a traceback

    # A failed hook's line took its path from the request's URL, which Starlette builds from the Host header and the
    # path together; the access line takes the path the service routed. Now both read that one.

    BODY = {"session_id": "0f1e2d3c", "hook_event_name": "SessionStart"}

    def failing(self):
        with mock.patch("parsica_chronicle.app.hook_start", side_effect=RuntimeError("boom")):
            return create_app(make_config())

    def test_a_failed_hooks_line_writes_its_path_made_visible(self):
        """A path with a line feed at its very end is one Starlette's router takes as the hook's own (its pattern's $
        matches before a last line feed). Sent to each door, the hook fails, and its line shows the line feed as its
        escape, on one line, as the same request's access line does. Neither writes the token."""
        client = TestClient(self.failing())
        for sent, shown in (("/hooks/start%0A", "/hooks/start\\n"),
                            (f"/t/{TOKEN}/hooks/start%0A", "/t/***/hooks/start\\n")):
            with self.subTest(shown=shown), self.assertLogs("parsica_chronicle", "INFO") as logs:
                response = client.post(sent, headers={"Authorization": f"Bearer {TOKEN}"}, json=self.BODY)
            self.assertEqual(response.status_code, 500)
            said = messages(logs)
            for line in said:
                self.assertEqual(line.splitlines(), [line], line)
            self.assertFalse([line for line in logs.output if TOKEN in line])
            self.assertEqual([m for m in said if m.startswith("hook ")], [f"hook {shown} failed"])
            self.assertTrue(any(re.fullmatch(r"testclient POST " + re.escape(shown) + r" 500 \d+ms", m)
                                for m in said), said)

    def test_a_failed_hooks_line_shows_every_line_break_a_router_could_let_through(self):
        """A router lets no other line break into a hook's path today. The hook's own route is handed a request
        with each of the four in its path, as a router that let one through would hand it, and the line is one
        line with the break shown as its escape: the line feed and the carriage return too, which the request's
        URL left out when the line read its path there."""
        [route] = [r for r in self.failing().routes if getattr(r, "path", "") == "/hooks/start"]
        sent = json.dumps(self.BODY).encode()

        async def receive():
            return {"type": "http.request", "body": sent, "more_body": False}

        for brk, shown in BREAKS.items():
            scope = {"type": "http", "method": "POST", "path": "/hooks/start" + brk + FORGED, "query_string": b"",
                     "headers": [(b"authorization", f"Bearer {TOKEN}".encode())], "server": ("testserver", 80)}
            with self.subTest(shown=shown), self.assertLogs("parsica_chronicle", "INFO") as logs:
                response = asyncio.run(route.endpoint(Request(scope, receive)))
                self.assertEqual(response.status_code, 500)
                [line] = messages(logs)
                self.assertEqual(line.splitlines(), [line], line)
                self.assertEqual(line, f"hook /hooks/start{shown}{FORGED} failed")

    def test_no_host_header_moves_the_door_off_a_failed_hooks_line(self):
        """Starlette 0.40, the oldest this service runs on, builds a request's URL from its Host header and its
        path as they come, so a Host that holds a slash gave a URL whose path no longer began /t/, and the mask
        left the token, whole, in the line. The URL is set here to what that Starlette builds, so this holds on
        every version: the line reads the path the service routed, and writes no token."""
        client = TestClient(self.failing())
        as_it_built = URL(f"http://a/x/t/{TOKEN}/hooks/start")
        with mock.patch.object(HTTPConnection, "url", new_callable=mock.PropertyMock, return_value=as_it_built), \
                self.assertLogs("parsica_chronicle", "INFO") as logs:
            response = client.post(f"/t/{TOKEN}/hooks/start", headers={"Host": "a/x"}, json=self.BODY)
        self.assertEqual(response.status_code, 500)
        self.assertEqual([m for m in messages(logs) if m.startswith("hook ")], ["hook /t/***/hooks/start failed"])
        self.assertFalse([line for line in logs.output if TOKEN in line])

    def test_a_host_header_with_a_slash_writes_no_token_as_this_starlette_builds_the_url(self):
        """The same request with nothing set by hand: whatever URL the Starlette under test builds from such a
        Host, the failed hook's line is the door's, masked, and the token is in no line."""
        client = TestClient(self.failing())
        for host in ("a/x", "a/x/t", "a/t/x/..", "a?x=", "a#"):
            with self.subTest(host=host), self.assertLogs("parsica_chronicle", "INFO") as logs:
                response = client.post(f"/t/{TOKEN}/hooks/start", headers={"Host": host}, json=self.BODY)
            self.assertEqual(response.status_code, 500)
            self.assertEqual([m for m in messages(logs) if m.startswith("hook ")], ["hook /t/***/hooks/start failed"])
            self.assertFalse([line for line in logs.output if TOKEN in line])


class CutTests(unittest.TestCase):
    def test_an_id_in_a_log_line_is_cut_and_made_visible_by_short_id(self):
        self.assertEqual(store_module.short_id(SID), SHORT)
        self.assertEqual(store_module.short_id("0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"), "0f1e2d3c")
        self.assertEqual(store_module.short_id("s_ab12"), "s_ab12")

    def test_no_log_line_cuts_a_value_by_hand(self):
        """A session's id is the one its client gave, kept as given. Each log line names one through short_id(),
        which cuts it to its first 8 characters and makes those visible, and none cuts a value by hand."""
        levels = {"debug", "info", "warning", "error", "exception", "critical"}
        found = []
        for path in sorted((ROOT / "src" / "parsica_chronicle").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in levels
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "log"):
                    found += [f"{path.name}:{node.lineno}" for arg in node.args[1:] for sub in ast.walk(arg)
                              if isinstance(sub, ast.Subscript) and isinstance(sub.slice, ast.Slice)]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
