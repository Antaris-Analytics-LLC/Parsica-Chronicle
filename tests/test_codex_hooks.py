"""Codex hook receipts, native identity and attribution, using synthetic temporary stores only."""

import hashlib
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from datetime import timedelta

from starlette.testclient import TestClient

from parsica_chronicle import events
from parsica_chronicle.app import create_app
from parsica_chronicle.hooks import hook_turn, start_context
from parsica_chronicle.mcp_http import surface_from_client
from parsica_chronicle.store import SCHEMA_VERSION, Store, utcnow
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, by_job
from helpers import BACKGROUND, TOKEN, fail, make_config, make_ctx, ok, rewind


SESSION = "codex-mvp-session"
SUBJECT = "codex-claude-mvp"


def payload(event, **fields):
    body = {"session_id": SESSION, "subject": SUBJECT, "cwd": "/workspace/mvp",
            "hook_event_name": event, **fields}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body["event_id"] = hashlib.sha256(encoded).hexdigest()
    return body


class CodexHookTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.auth = {"Authorization": "Bearer " + TOKEN}

    def post(self, route, body, **query):
        extra = "".join(f"&{name}={value}" for name, value in query.items())
        return self.client.post("/hooks/" + route + "?surface=codex" + extra, json=body, headers=self.auth)

    def start(self, **fields):
        response = self.post("start", payload("SessionStart", source="startup", **fields))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def turn(self, event, turn_id="turn-1", **fields):
        body = payload(event, turn_id=turn_id, **fields)
        response = self.post("turn", body)
        self.assertEqual(response.status_code, 200, response.text)
        receipt = response.json()
        self.assertEqual(receipt["session"], SESSION)
        self.assertEqual(receipt["event_id"], body["event_id"])
        self.assertIsInstance(receipt["turn"], int)
        return receipt

    def complete(self, n, prompt=None, reply=None):
        self.turn("UserPromptSubmit", f"turn-{n}", prompt=prompt or f"Synthetic prompt {n}")
        return self.turn("Stop", f"turn-{n}", last_assistant_message=reply or f"Synthetic reply {n}")

    def test_start_binds_native_session_and_memory_open_reuses_it(self):
        receipt = self.start()
        self.assertEqual((receipt["stored"], receipt["turn"], receipt["repeat"]), ("start", 0, False))
        context = receipt["hookSpecificOutput"]["additionalContext"]
        self.assertIn("this Codex session: " + SESSION, context)
        self.assertIn('session="' + SESSION + '"', context)
        ctx = make_ctx(str(self.config.store_path), surface="codex")
        text = ok(ctx, "memory_open", session=SESSION, subject=SUBJECT, ingest=True)
        self.assertIn("resumed", text)
        self.assertNotIn("the switch changes nothing", text)
        self.assertEqual(self.store.get_session(SESSION)["surface"], "codex")
        self.assertEqual(self.store.stats()["counts"]["sessions"], 1)
        ok(ctx, "journal_write", session=SESSION, kind="note", subject=SUBJECT, text="Synthetic manual note")
        self.assertEqual(self.store.journal_entries(session=SESSION)[0]["surface"], "codex")

    def test_compaction_start_returns_fresh_context_in_same_session(self):
        first = self.start()
        self.store.insert_journal(kind="handoff", text="Synthetic new decision after startup", subject=SUBJECT,
                                  session="synthetic-claude", surface="code")
        response = self.post("start", payload("SessionStart", source="compact"))
        self.assertEqual(response.status_code, 200)
        current = response.json()
        self.assertEqual(current["session"], first["session"])
        self.assertIn("new decision after startup", current["hookSpecificOutput"]["additionalContext"])
        self.assertFalse(current["repeat"])

    def test_two_sets_of_hooks_for_one_start_give_the_journal_once(self):
        """Each hook sees the start at its own moment, so the two events differ by their time and are each kept. The
        session reads the journal once; after its end, a resume reads it again."""
        def start(source, at):
            response = self.post("start", payload("SessionStart", source=source, at=at))
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        def journal(answer):
            return answer["hookSpecificOutput"]["additionalContext"]

        first, second = start("startup", "2026-12-02T06:00:00.100000Z"), start("startup", "2026-12-02T06:00:00.300000Z")
        self.assertIn("this Codex session: " + SESSION, journal(first))
        self.assertEqual(second["hookSpecificOutput"], {"hookEventName": "SessionStart", "additionalContext": ""})
        self.assertEqual((second["stored"], second["repeat"]), ("start", False))     # kept as it came
        self.assertIn("this Codex session: " + SESSION, journal(start("resume", "2026-12-02T06:01:00.000000Z")))
        self.assertEqual(journal(start("resume", "2026-12-02T06:01:00.200000Z")), "")
        self.assertEqual(self.post("end", payload("SessionEnd", reason="exit", at="2026-12-02T06:01:05.000000Z"))
                         .status_code, 200)
        self.assertIn("this Codex session: " + SESSION, journal(start("resume", "2026-12-02T06:01:09.000000Z")))
        # An end older than that resume closes nothing (hooks.hook_end), so a second set of hooks for the resume is
        # still the same resume.
        self.assertEqual(self.post("end", payload("SessionEnd", reason="exit", at="2026-12-02T06:01:08.000000Z"),
                                   older=1).status_code, 200)
        self.assertEqual(journal(start("resume", "2026-12-02T06:01:09.300000Z")), "")

    def test_duplicate_and_identical_text_turns_have_distinct_identity(self):
        self.start()
        self.complete(1, prompt="same prompt", reply="same reply")
        self.complete(2, prompt="same prompt", reply="same reply")
        repeated = self.turn("Stop", "turn-1", last_assistant_message="same reply")
        self.assertEqual((repeated["turn"], repeated["stored"], repeated["repeat"]), (1, "nothing", True))
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 2)
        self.assertEqual(len(self.store.turns_for(SESSION, 1, 9)), 2)

    def test_out_of_order_halves_only_advance_contiguous_completed_prefix(self):
        self.start()
        self.turn("Stop", "turn-1", last_assistant_message="reply arrived first")
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 0)
        self.complete(2)
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 0)
        self.turn("UserPromptSubmit", "turn-1", prompt="delayed prompt")
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 2)
        turns = self.store.turns_for(SESSION, 1, 2)
        self.assertEqual((turns[0]["prompt"], turns[0]["reply"]), ("delayed prompt", "reply arrived first"))

    def test_same_event_id_different_payload_is_refused_without_values(self):
        self.start()
        body = payload("UserPromptSubmit", turn_id="turn-1", prompt="original value")
        self.assertEqual(self.post("turn", body).status_code, 200)
        body["prompt"] = "must not appear in the error"
        response = self.post("turn", body)
        self.assertEqual(response.status_code, 400)
        self.assertIn("conflict", response.json()["error"])
        self.assertNotIn(body["prompt"], response.text)
        self.assertEqual(self.store.turns_for(SESSION, 1, 1)[0]["prompt"], "original value")

    def test_changed_payload_for_existing_turn_cannot_replace_original(self):
        self.start()
        self.complete(1)
        response = self.post("turn", payload("Stop", turn_id="turn-1", last_assistant_message="replacement"))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.store.turns_for(SESSION, 1, 1)[0]["reply"], "Synthetic reply 1")

    def test_stable_replay_survives_archive_and_restart(self):
        self.start()
        self.complete(1)
        self.complete(2)
        self.assertEqual(self.store.archive_turns(now=utcnow() + timedelta(days=15)), 2)
        self.store = Store(self.config.db_path, secrets=self.config.tokens)
        self.client = TestClient(create_app(self.config, self.store))
        receipt = self.turn("Stop", "turn-1", last_assistant_message="Synthetic reply 1")
        self.assertEqual((receipt["turn"], receipt["repeat"]), (1, True))
        self.assertEqual(self.store.turns_for(SESSION, 1, 2), [])
        self.assertEqual(len(self.store.turns_between(SESSION, 1, 2)), 2)
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 2)

    def test_incomplete_turn_stays_live_until_delayed_half_arrives(self):
        self.start()
        self.turn("UserPromptSubmit", prompt="pending turn")
        self.assertEqual(self.store.archive_turns(now=utcnow() + timedelta(days=15)), 0)
        self.turn("Stop", last_assistant_message="real late reply")
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 1)

    def test_concurrent_retries_store_one_occurrence(self):
        self.start()
        body = payload("UserPromptSubmit", turn_id="turn-1", prompt="concurrent occurrence")
        with ThreadPoolExecutor(max_workers=5) as pool:
            receipts = list(pool.map(lambda _: hook_turn(self.store, body, surface="codex"), range(10)))
        self.assertEqual(sum(not receipt["repeat"] for receipt in receipts), 1)
        self.assertEqual(len(self.store.turns_for(SESSION, 1, 3)), 1)

    def test_interrupted_turn_is_terminal_gap_without_reply_or_session_end(self):
        self.start()
        self.turn("UserPromptSubmit", prompt="unfinished")
        response = self.post("turn", payload("Interrupt", turn_id="turn-1"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["stored"], "interrupted")
        session = self.store.get_session(SESSION)
        self.assertEqual(session["turn_count"], 1)
        self.assertIsNone(session["ended_at"])
        self.assertEqual(self.store.turns_for(SESSION, 1, 1)[0]["reply"], "")
        self.assertEqual(self.store.turns_for(SESSION, 1, 1)[0]["interrupted"], 1)

    def test_interruption_gap_does_not_block_eleven_later_complete_turns(self):
        self.start()
        self.turn("UserPromptSubmit", "turn-1", prompt="Interrupted synthetic request")
        response = self.post("turn", payload("Interrupt", turn_id="turn-1"))
        self.assertEqual(response.status_code, 200)
        for n in range(2, 13):
            self.complete(n)
        self.assertEqual(self.post("end", payload("SessionEnd")).status_code, 200)
        self.assertEqual(len(self.store.turns_for(SESSION, 1, 12)), 12)
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 12)
        self.assertEqual({job["target"] for job in self.store.jobs(kind="checkpoint")},
                         {SESSION + ":1-10", SESSION + ":11-12"})
        transport = FakeTransport(default=by_job())
        worker = Worker(self.store, self.config, transport)
        while worker.run_once():
            pass
        entries = self.store.journal_entries(kinds=["checkpoint"], session=SESSION)
        self.assertEqual(len(entries), 2)
        first = next(entry for entry in entries if entry["turns_from"] == 1)
        self.assertIn("Capture: turn 1 interrupted, no reply: gap, not completed work.", first["text"])
        self.assertTrue(any("Status: interrupted, no assistant reply captured" in call["user"]
                            for call in transport.calls))
        self.assertEqual(self.store.turns_for(SESSION, 1, 1)[0]["reply"], "")
        self.assertEqual(self.store.get_session(SESSION)["last_checkpoint_turn"], 12)

    def test_missing_turn_interrupt_warns_and_does_not_guess(self):
        self.start()
        self.turn("UserPromptSubmit", prompt="Unknown interruption target")
        body = payload("Interrupt")
        for _ in range(2):
            receipt = self.post("turn", body).json()
            self.assertEqual(receipt["warning"], "interrupt_missing_turn_id")
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 0)
        self.assertEqual(self.store.turns_for(SESSION, 1, 1)[0]["interrupted"], 0)

    def test_late_real_reply_after_archived_gap_writes_one_capture_update(self):
        self.start()
        self.turn("UserPromptSubmit", prompt="Originally interrupted request")
        interruption = payload("Interrupt", turn_id="turn-1")
        self.assertEqual(self.post("turn", interruption).status_code, 200)
        self.complete(2)
        self.assertEqual(self.post("end", payload("SessionEnd")).status_code, 200)
        self.assertEqual(self.store.archive_turns(now=utcnow() + timedelta(days=15)), 2)
        first = self.turn("Stop", last_assistant_message="Actual late reply")
        self.assertFalse(first["repeat"])
        self.assertTrue(self.turn("Stop", last_assistant_message="Actual late reply")["repeat"])
        self.assertTrue(self.post("turn", interruption).json()["repeat"])
        [turn] = self.store.turns_between(SESSION, 1, 1)
        self.assertEqual((turn["reply"], turn["interrupted"], turn["archived"]), ("Actual late reply", 1, 1))
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 2)
        notes = self.store.journal_entries(kinds=["note"], session=SESSION)
        self.assertEqual(len(notes), 1)
        self.assertIn("Complete capture does not establish task completion", notes[0]["text"])
        with self.store.connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM turns_archive_fts WHERE turns_archive_fts MATCH 'late'").fetchone()[0], 1)

    def test_end_is_idempotent_and_checkpoints_only_complete_turns(self):
        self.start()
        self.complete(1)
        self.turn("UserPromptSubmit", "turn-2", prompt="still incomplete")
        body = payload("SessionEnd", reason="test")
        response = self.post("end", body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["stored"], "end")
        ended = self.store.get_session(SESSION)["ended_at"]
        repeated = self.post("end", body).json()
        self.assertTrue(repeated["repeat"])
        self.assertEqual(self.store.get_session(SESSION)["ended_at"], ended)
        self.assertEqual([j["target"] for j in self.store.jobs(kind="checkpoint")], [SESSION + ":1-1"])
        self.turn("Stop", "turn-2", last_assistant_message="real delayed final reply")
        targets = {j["target"] for j in self.store.jobs(kind="checkpoint")}
        self.assertEqual(targets, {SESSION + ":1-1", SESSION + ":2-2"})

    def test_old_start_replay_does_not_reopen_but_new_resume_does(self):
        start = payload("SessionStart", source="startup")
        self.assertEqual(self.post("start", start).status_code, 200)
        self.assertEqual(self.post("end", payload("SessionEnd")).status_code, 200)
        self.assertTrue(self.post("start", start).json()["repeat"])
        self.assertIsNotNone(self.store.get_session(SESSION)["ended_at"])
        response = self.post("start", payload("SessionStart", source="resume"))
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(self.store.get_session(SESSION)["ended_at"])

    def test_an_end_older_than_the_sessions_latest_start_is_kept_and_closes_nothing(self):
        """An end older than its session's latest start or resume is stored as received, and does not close the
        session. The hook that saw both says which it is, with older=1 (bridge.py)."""
        self.start()
        self.complete(1)
        self.assertEqual(self.post("start", payload("SessionStart", source="resume")).status_code, 200)
        older = payload("SessionEnd", reason="exit", at="2026-12-01T10:00:00.000000Z")
        receipt = self.post("end", older, older=1).json()
        self.assertEqual((receipt["stored"], receipt["repeat"]), ("older end", False))
        self.assertIsNone(self.store.get_session(SESSION)["ended_at"])
        self.assertEqual(self.store.jobs(kind="checkpoint"), [])          # no final stretch: the session is open
        for query in ({"older": 1}, {}):                                   # sent again, marked or not: the same end
            with self.subTest(query=query):
                again = self.post("end", older, **query).json()
                self.assertEqual((again["stored"], again["repeat"]), ("older end", True))
                self.assertIsNone(self.store.get_session(SESSION)["ended_at"])
        with self.store.connect() as conn:
            [row] = conn.execute("SELECT event, stored FROM codex_events WHERE session = ? AND event_id = ?",
                                 (SESSION, older["event_id"])).fetchall()
        self.assertEqual((row["event"], row["stored"]), ("SessionEnd", "older end"))      # kept, as received
        own = payload("SessionEnd", reason="exit", at="2026-12-01T10:05:00.000000Z")      # the session's own end
        self.assertEqual(self.post("end", own).json()["stored"], "end")
        self.assertIsNotNone(self.store.get_session(SESSION)["ended_at"])
        self.assertEqual([job["target"] for job in self.store.jobs(kind="checkpoint")], [SESSION + ":1-1"])

    def test_a_second_resume_in_the_same_words_opens_the_session_again(self):
        """A Codex start or resume carries the time the hook saw it, as an end does (events.py): a session resumed,
        ended and resumed again in the same words is open again, its second resume not the first sent twice."""
        raw = {"session_id": SESSION, "cwd": "/workspace/" + SUBJECT}

        def sent(route, minute, **fields):
            with mock.patch("parsica_chronicle.events.now", return_value=f"2026-12-01T10:{minute:02d}:00.000000Z"):
                event = events.codex_event({**raw, **fields})
            response = self.post(route, event)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        sent("start", 0, hook_event_name="SessionStart", source="startup")
        sent("end", 1, hook_event_name="SessionEnd", reason="exit")
        sent("start", 2, hook_event_name="SessionStart", source="resume")
        sent("end", 3, hook_event_name="SessionEnd", reason="exit")
        self.assertIsNotNone(self.store.get_session(SESSION)["ended_at"])
        again = sent("start", 4, hook_event_name="SessionStart", source="resume")
        self.assertEqual((again["stored"], again["repeat"]), ("start", False))
        self.assertIsNone(self.store.get_session(SESSION)["ended_at"])

    def test_lifecycle_generation_distinguishes_end_after_resume(self):
        for generation in (0, 1):
            start = payload("SessionStart", source="resume", lifecycle_generation=generation)
            end = payload("SessionEnd", reason="test", lifecycle_generation=generation)
            self.assertEqual(self.post("start", start).status_code, 200)
            self.assertIsNone(self.store.get_session(SESSION)["ended_at"])
            receipt = self.post("end", end).json()
            self.assertFalse(receipt["repeat"])
            self.assertIsNotNone(self.store.get_session(SESSION)["ended_at"])

    def test_multiline_unicode_is_preserved(self):
        self.start()
        prompt = "Synthetic prompt\nsecond line: caf\u00e9"
        reply = "First line\n\nSecond line: \u03bb"
        self.complete(1, prompt=prompt, reply=reply)
        turn = self.store.turns_for(SESSION, 1, 1)[0]
        self.assertEqual((turn["prompt"], turn["reply"]), (prompt, reply))

    def test_unknown_scope_missing_ids_and_empty_halves_are_refused(self):
        response = self.post("turn", payload("UserPromptSubmit", turn_id="turn-1", prompt="not opened"))
        self.assertEqual(response.status_code, 400)
        self.assertIsNone(self.store.get_session(SESSION))
        self.start()
        cases = [{"subject": "other"}, {"turn_id": None}, {"event_id": "bad"},
                 {"session_id": []}, {"prompt": ""}, {"hook_event_name": "unknown"}]
        for changes in cases:
            body = payload("UserPromptSubmit", turn_id="turn-1", prompt="synthetic")
            body.update(changes)
            with self.subTest(changes=changes):
                self.assertEqual(self.post("turn", body).status_code, 400)
        self.assertEqual(self.store.turns_for(SESSION, 1, 9), [])

    def test_identifier_credentials_refused_and_turn_credentials_masked(self):
        for field in ("session_id", "subject", "event_id"):
            body = payload("SessionStart", **{field: TOKEN})
            body[field] = TOKEN
            response = self.post("start", body)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn(TOKEN, response.text)
        self.assertIsNone(self.store.get_session(SESSION))
        self.start()
        response = self.post("turn", payload("UserPromptSubmit", turn_id=TOKEN, prompt="safe"))
        self.assertEqual(response.status_code, 400)
        self.turn("UserPromptSubmit", prompt="value " + TOKEN)
        self.turn("Stop", last_assistant_message="value " + TOKEN)
        turn = self.store.turns_for(SESSION, 1, 1)[0]
        self.assertNotIn(TOKEN, turn["prompt"] + turn["reply"])
        self.assertIn("[", turn["prompt"])

    def test_legacy_surface_conflict_is_rejected(self):
        self.store.register_session(SESSION, "code", subject=SUBJECT)
        response = self.post("start", payload("SessionStart"))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.store.get_session(SESSION)["surface"], "code")

    def test_legacy_routes_keep_empty_204_and_codex_needs_auth(self):
        body = {"session_id": "legacy", "hook_event_name": "UserPromptSubmit", "prompt": "unchanged"}
        response = self.client.post("/hooks/turn", json=body, headers=self.auth)
        self.assertEqual((response.status_code, response.content), (204, b""))
        self.assertEqual(self.store.get_session("legacy")["surface"], "code")
        self.assertEqual(self.client.post("/hooks/start?surface=codex", json=payload("SessionStart")).status_code, 401)
        response = self.client.post("/hooks/start?surface=invalid", json=payload("SessionStart"), headers=self.auth)
        self.assertEqual(response.status_code, 400)

    def test_legacy_counter_path_cannot_mutate_codex_session(self):
        self.start()
        for route, event in (("start", "SessionStart"), ("turn", "Stop"), ("end", "SessionEnd")):
            body = payload(event, last_assistant_message="must not use the legacy counter")
            response = self.client.post("/hooks/" + route, json=body, headers=self.auth)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 0)
        self.assertEqual(self.store.turns_for(SESSION, 1, 9), [])

    def test_schema_five_upgrade_preserves_legacy_turns(self):
        self.store.register_session("legacy", "code", subject="legacy")
        self.store.record_prompt("legacy", "legacy prompt")
        self.store.close_turn("legacy", "legacy reply")
        rewind(self.config.db_path, 5)
        self.store = Store(self.config.db_path)
        self.assertEqual(self.store.meta_get("schema_version"), str(SCHEMA_VERSION))
        with self.store.connect() as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(codex_turns)")}
        self.assertTrue({"interrupted", "completion_noted"}.issubset(columns))
        self.assertEqual(self.store.turns_for("legacy", 1, 1)[0]["reply"], "legacy reply")
        self.assertEqual(self.store.get_session("legacy")["turn_count"], 1)
        self.client = TestClient(create_app(self.config, self.store))
        self.start()
        self.complete(1)

    def test_worker_checkpoint_and_ingest_keep_codex_attribution(self):
        self.start()
        for n in range(1, 11):
            self.complete(n)
        transport = FakeTransport(default=by_job())
        worker = Worker(self.store, self.config, transport)
        while worker.run_once():
            pass
        entries = self.store.journal_entries(kinds=["checkpoint"], session=SESSION)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["surface"], "codex")
        auto = [r for r in self.store.records_recent(limit=50) if "auto" in r["tags"]]
        self.assertTrue(auto)
        self.assertTrue(all(r["surface"] == "codex" for r in auto))
        self.assertTrue(any("(Codex)" in call["user"] for call in transport.calls))
        before = len(self.store.jobs(kind="checkpoint"))
        self.turn("Stop", "turn-10", last_assistant_message="Synthetic reply 10")
        self.assertEqual(len(self.store.jobs(kind="checkpoint")), before)

    def test_codex_mcp_client_hint(self):
        self.assertEqual(surface_from_client("chronicle-codex"), "codex")
        self.assertEqual(surface_from_client("Codex CLI"), "codex")
        self.assertEqual(surface_from_client("Claude Code"), "code")

    # Every canary the parity tests write: three projects (this session's, another, none), six kinds of entry.
    MARKERS = tuple(f"{marker} {what}" for marker in ("MVPONLY", "OUTOFSCOPE", "UNSCOPED")
                    for what in ("handoff", "checkpoint", "note", "pinned", "recent", "board"))
    PINS = {"MVPONLY pinned", "OUTOFSCOPE pinned", "UNSCOPED pinned"}

    def canaries(self):
        for subject, marker in ((SUBJECT, "MVPONLY"), ("unrelated-project", "OUTOFSCOPE"), (None, "UNSCOPED")):
            for kind in ("handoff", "checkpoint", "note"):
                self.store.insert_journal(kind=kind, text=marker + " " + kind, subject=subject,
                                          session="other-synthetic-session", surface="code", for_="all")
            for pinned, label in ((True, "pinned"), (False, "recent")):
                text = marker + " " + label
                self.store.insert_record(kind="fact", text=text, text_norm=text.lower(), source="stated",
                                         subject=subject, pinned=pinned, surface="code")
            self.store.board_add(item_type="task", name=marker + " board", status="open", description="Synthetic.",
                                 subject=subject, change={"quote": "Synthetic."})

    def start_in(self, cwd="/workspace", session_id=SESSION, subject=None, source="startup"):
        """A Codex session start from *cwd*, with the subject its hooks send there: none for a cloud /workspace."""
        body = payload("SessionStart", source=source, session_id=session_id, subject=subject, cwd=cwd)
        response = self.post("start", body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["hookSpecificOutput"]["additionalContext"]

    def turn_in(self, n, cwd="/workspace", subject=None):
        """One whole turn of the session, its hooks sending *subject* (none from a cloud /workspace)."""
        self.turn("UserPromptSubmit", f"turn-{n}", prompt=f"Synthetic prompt {n}", subject=subject, cwd=cwd)
        return self.turn("Stop", f"turn-{n}", last_assistant_message=f"Synthetic reply {n}", subject=subject, cwd=cwd)

    def three_reads(self, session_id, surface):
        """A session's memory_open and journal_read, as its client sends them."""
        ctx = make_ctx(str(self.config.store_path), surface=surface)
        return ok(ctx, "memory_open", session=session_id), ok(ctx, "journal_read", session=session_id)

    def shown(self, text):
        return {marker for marker in self.MARKERS if marker in text}

    def claude_code(self, session_id, subject):
        """A Claude Code session's opening and memory_open on *subject*, to hold a Codex session's against."""
        session = self.store.register_session(session_id, "code", subject=subject)
        ctx = make_ctx(str(self.config.store_path), surface="code")
        return start_context(self.store, session), ok(ctx, "memory_open", session=session_id, subject=subject)

    def test_a_codex_session_reads_what_a_claude_code_session_reads(self):
        """In its opening and memory_open a Codex session gets what a Claude Code session on the same project gets: the
        whole board, every pin, its project's latest handoff and the other projects' latest ones, the notes for it from
        every project, and checkpoints from other projects too."""
        self.canaries()
        hook_text = self.start()["hookSpecificOutput"]["additionalContext"]
        tool_text = ok(make_ctx(str(self.config.store_path), surface="codex"), "memory_open", session=SESSION,
                       subject=SUBJECT)
        claude_hook, claude_tool = self.claude_code("claude-same-project", SUBJECT)
        self.assertEqual(self.shown(hook_text), self.shown(claude_hook))
        self.assertEqual(self.shown(tool_text), self.shown(claude_tool))
        for text in (hook_text, tool_text):
            for marker in ("MVPONLY handoff", "OUTOFSCOPE handoff", "OUTOFSCOPE note", "UNSCOPED note",
                           "OUTOFSCOPE checkpoint", "UNSCOPED pinned", "OUTOFSCOPE board", "UNSCOPED board"):
                self.assertIn(marker, text)
            self.assertNotIn("automatic project context is empty", text)

    def test_journal_read_shows_both_clients_the_same_its_own_projects_handoff_and_checkpoints(self):
        """What journal_read shows, the same for both clients and as on main: the whole board and the notes for the
        session from every project, and the latest handoff and the checkpoints of its own project only, or of the
        project named with subject. Its text once promised more; the text changed."""
        self.canaries()
        self.start()
        ctx = make_ctx(str(self.config.store_path), surface="codex")
        codex_read = ok(ctx, "journal_read", session=SESSION)
        self.store.register_session("claude-same-project", "code", subject=SUBJECT)
        claude_read = ok(make_ctx(str(self.config.store_path), surface="code"), "journal_read",
                         session="claude-same-project")
        self.assertEqual(self.shown(codex_read), self.shown(claude_read))
        self.assertEqual(self.shown(codex_read), {"MVPONLY board", "OUTOFSCOPE board", "UNSCOPED board", "MVPONLY note",
                                                  "OUTOFSCOPE note", "UNSCOPED note", "MVPONLY handoff",
                                                  "MVPONLY checkpoint"})
        other = ok(ctx, "journal_read", session=SESSION, subject="unrelated-project")
        self.assertIn("OUTOFSCOPE handoff", other)
        self.assertIn("OUTOFSCOPE checkpoint", other)

    def test_a_codex_session_with_no_subject_reads_what_a_claude_code_one_with_none_reads(self):
        self.canaries()
        ctx = make_ctx(str(self.config.store_path), surface="codex")
        text = ok(ctx, "memory_open", surface="codex")
        _hook, claude_tool = self.claude_code("claude-no-project", None)
        self.assertEqual(self.shown(text), self.shown(claude_tool))
        self.assertIn("OUTOFSCOPE handoff", text)
        self.assertNotIn("automatic project context is empty", text)

    def test_a_codex_session_whose_folder_gives_no_project_has_none_as_a_claude_code_one_does(self):
        """No automatic label, so that a project can be given later. A Codex session in a cloud /workspace has no
        project: its hooks send none, the service and the store take a session with none, its turns land, and it reads
        as a Claude Code session there."""
        self.canaries()
        hook_text = self.start_in("/workspace")
        self.assertIsNone(self.store.get_session(SESSION)["subject"])
        self.assertIn(f"{SESSION}, no subject.", hook_text)
        tool_text, read_text = self.three_reads(SESSION, "codex")
        claude_hook, claude_tool = self.claude_code("claude-no-project", None)
        claude_read = ok(make_ctx(str(self.config.store_path), surface="code"), "journal_read",
                         session="claude-no-project")
        self.assertEqual(self.shown(hook_text), self.shown(claude_hook))
        self.assertEqual(self.shown(tool_text), self.shown(claude_tool))
        self.assertEqual(self.shown(read_text), self.shown(claude_read))
        self.turn_in(1)
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 1)
        body = {k: v for k, v in payload("SessionEnd", reason="session_end", cwd="/workspace").items()
                if k not in ("subject", "event_id")}                    # a hook that leaves the field out altogether
        body["event_id"] = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                                     ensure_ascii=False).encode("utf-8")).hexdigest()
        response = self.post("end", body)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(self.store.get_session(SESSION)["subject"])

    def test_a_note_for_the_general_session_reaches_no_codex_session_in_workspace(self):
        """With the automatic general, a note for "the general session" reached a Codex session
        in /workspace in all three reads. With no project it reaches none of them, as for a Claude Code session there,
        while a session whose folder is named general, Codex or Claude Code, is that session and gets it."""
        self.store.insert_journal(kind="note", text="GENERALNOTE for it", subject="unrelated-project",
                                  session="other-synthetic-session", surface="code", for_="the general session")
        hook_text = self.start_in("/workspace")
        tool_text, read_text = self.three_reads(SESSION, "codex")
        for text in (hook_text, tool_text, read_text):
            self.assertNotIn("GENERALNOTE", text)
        named = self.start_in("/home/me/general", session_id="codex-in-general", subject="general")
        named_tool, named_read = self.three_reads("codex-in-general", "codex")
        claude_hook, claude_tool = self.claude_code("claude-in-general", "general")
        claude_read = ok(make_ctx(str(self.config.store_path), surface="code"), "journal_read",
                         session="claude-in-general")
        for text in (named, named_tool, named_read, claude_hook, claude_tool, claude_read):
            self.assertIn("GENERALNOTE", text)

    def test_a_claude_code_session_in_a_folder_named_general_keeps_it_as_its_project(self):
        """General is a folder's own name, for Claude Code as for Codex: nothing gives it to a session automatically."""
        self.store.insert_journal(kind="handoff", text="GENERALONLY handoff", subject="general",
                                  session="other-synthetic-session", surface="code", for_="all")
        hook_text, tool_text = self.claude_code("claude-in-general", "general")
        for text in (hook_text, tool_text):
            self.assertIn("Latest handoff for general", text)
            self.assertIn("GENERALONLY handoff", text)

    def test_memory_open_changes_a_codex_sessions_project_as_it_does_a_claude_code_ones(self):
        """Not refused any more: the opening is about the project named, as for Claude Code. The session keeps the
        subject its hooks were registered with, so its next turn still lands."""
        self.start()
        self.store.insert_journal(kind="handoff", text="OUTOFSCOPE handoff", subject="unrelated-project")
        ctx = make_ctx(str(self.config.store_path), surface="codex")
        text = ok(ctx, "memory_open", session=SESSION, subject="unrelated-project")
        self.assertIn("Latest handoff for unrelated-project", text)
        self.assertIn("OUTOFSCOPE handoff", text)
        self.assertEqual(self.store.get_session(SESSION)["subject"], SUBJECT)
        self.complete(1)                                      # the hooks' next turn, on the session's own subject

    def test_memory_open_gives_a_codex_session_with_no_project_one_and_its_turns_still_land(self):
        """A project can be given later: memory_open gives a session with none the project it names, as for Claude Code,
        and the session keeps it. Its hooks go on sending none from the same folder, and its turns go on landing."""
        self.start_in("/workspace")
        self.store.insert_journal(kind="handoff", text="OUTOFSCOPE handoff", subject="unrelated-project")
        text = ok(make_ctx(str(self.config.store_path), surface="codex"), "memory_open", session=SESSION,
                  subject="unrelated-project")
        self.assertIn("subject unrelated-project", text)
        self.assertEqual(self.store.get_session(SESSION)["subject"], "unrelated-project")
        self.turn_in(1)
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 1)
        again = self.start_in("/workspace", source="resume")
        self.assertIn(f"{SESSION}, subject unrelated-project.", again)
        self.assertIn("OUTOFSCOPE handoff", again)

    def test_a_codex_session_with_no_project_takes_the_one_its_folder_gives_at_a_later_start(self):
        """As a Claude Code session's start fills in a project it did not have. From then on its project is held as any
        Codex session's is: an event from another project's folder is refused, and one that names none still lands."""
        self.start_in("/workspace")
        self.start_in("/workspace/mvp", subject=SUBJECT, source="resume")
        self.assertEqual(self.store.get_session(SESSION)["subject"], SUBJECT)
        self.complete(1)
        self.turn_in(2)
        body = payload("UserPromptSubmit", turn_id="turn-3", prompt="Synthetic.", subject="other")
        self.assertEqual(self.post("turn", body).status_code, 400)
        self.assertEqual(self.store.get_session(SESSION)["turn_count"], 2)

    def test_journal_read_gives_a_codex_session_its_notes_from_every_project(self):
        self.start()
        for subject, marker in ((SUBJECT, "MVPONLY"), ("unrelated-project", "OUTOFSCOPE")):
            self.store.insert_journal(kind="note", text=marker + " note", subject=subject,
                                      session="synthetic-other", surface="code", for_="all")
        ctx = make_ctx(str(self.config.store_path), surface="codex")
        text = ok(ctx, "journal_read", session=SESSION, subject=SUBJECT)
        self.assertIn("MVPONLY note", text)
        self.assertIn("OUTOFSCOPE note", text)

    def test_focus_mode_keeps_a_codex_session_to_its_project_as_it_does_a_claude_code_one(self):
        """Focus mode: the narrowing that kept a Codex session to its own project, switched on
        by memory_open for the session that asks, Codex or Claude Code alike. Only pins cross, and a note addressed to
        the session by its id. Naming another project answers about that one, kept to it, and the session keeps its
        own. A session with no project cannot turn it on."""
        self.canaries()
        self.start()
        ctx = make_ctx(str(self.config.store_path), surface="codex")
        tool_text = ok(ctx, "memory_open", session=SESSION, subject=SUBJECT, focus=True)
        hook_text = self.start_in(cwd="/workspace/mvp", subject=SUBJECT, source="resume")
        other = ok(ctx, "memory_open", session=SESSION, subject="unrelated-project")
        read = ok(ctx, "journal_read", session=SESSION, subject=SUBJECT)
        refused = fail(ctx, "memory_open", surface="codex", focus=True)
        self.assertEqual(self.shown(read), {"MVPONLY board", "MVPONLY note", "MVPONLY handoff", "MVPONLY checkpoint"})
        for text in (hook_text, tool_text):
            self.assertIn(f"Focus mode is on for this session: what it reads keeps to {SUBJECT}", text)
            self.assertIn("MVPONLY handoff", text)
            self.assertIn("MVPONLY board", text)
            for marker in ("MVPONLY", "OUTOFSCOPE", "UNSCOPED"):
                self.assertIn(marker + " pinned", text)
            for marker in ("OUTOFSCOPE", "UNSCOPED"):
                for what in ("handoff", "checkpoint", "note", "recent", "board"):
                    self.assertNotIn(f"{marker} {what}", text)
        self.assertEqual(self.shown(other) - self.PINS,
                         {"OUTOFSCOPE handoff", "OUTOFSCOPE checkpoint", "OUTOFSCOPE note", "OUTOFSCOPE recent",
                          "OUTOFSCOPE board"})
        self.assertEqual(self.store.get_session(SESSION)["subject"], SUBJECT)
        self.assertIn(f"Focus mode is on for this session: what it reads keeps to {SUBJECT}", other)   # its own
        self.assertIn("focus mode keeps a session to its own project, and this session has none", refused)

    def test_switched_on_the_narrowing_keeps_a_session_with_no_project_to_every_pin_as_main_did(self):
        """Focus mode will switch the narrowing on, so switched on it has to keep a session apart exactly as main kept a
        Codex one. In an earlier build, with it switched on, a Codex session in /workspace saw another project's board
        in all three reads, and its handoff and checkpoint in journal_read. On main that session had the project
        general, and narrowed, its reads showed every pin and nothing else of this store, which holds nothing in
        general. Held here against such a session, read the same way on the same store: a session with no project,
        Claude Code or Codex, reads exactly what it read."""
        self.canaries()
        with mock.patch("parsica_chronicle.hooks.narrowed", return_value=True), \
                mock.patch("parsica_chronicle.tools.narrowed", return_value=True):
            main = [self.start_in("/workspace", session_id="codex-as-on-main", subject="general"),
                    *self.three_reads("codex-as-on-main", "codex")]
            self.assertEqual([self.shown(text) for text in main], [self.PINS, self.PINS, set()])
            claude_session = self.store.register_session("claude-no-project", "code")
            claude = [start_context(self.store, claude_session), *self.three_reads("claude-no-project", "code")]
            self.assertEqual([self.shown(text) for text in claude], [self.shown(text) for text in main])
            codex = [self.start_in("/workspace"), *self.three_reads(SESSION, "codex")]
            self.assertEqual([self.shown(text) for text in codex], [self.shown(text) for text in main])
        for text in claude[1:] + codex[1:]:
            self.assertIn("automatic project context is empty", text)

if __name__ == "__main__":
    unittest.main()
