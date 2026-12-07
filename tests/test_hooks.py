import json
import threading
import time
import unittest
from datetime import timedelta
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import hooks
from parsica_chronicle.app import create_app
from parsica_chronicle.hooks import CHECKPOINT_EVERY, subject_from_cwd
from parsica_chronicle.store import Store, iso, utcnow

from helpers import BACKGROUND, TOKEN, make_config, make_ctx, ok, open_session

UUID = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"


def payload(event, **fields):
    base = {
        "session_id": UUID,
        "transcript_path": "/home/user/.claude/projects/x/transcript.jsonl",
        "cwd": "/home/user/Chronicle",
        "hook_event_name": event,
    }
    base.update(fields)
    return base


class HookRouteTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config(**BACKGROUND)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.auth = {"Authorization": f"Bearer {TOKEN}"}

    def post(self, route, body, headers=None):
        return self.client.post(route, json=body, headers={**self.auth, **(headers or {})})

    def test_hooks_need_the_token(self):
        for route in ("/hooks/start", "/hooks/turn", "/hooks/end"):
            self.assertEqual(self.client.post(route, json=payload("SessionStart")).status_code, 401, route)
        self.assertEqual(self.client.post(f"/t/{TOKEN}/hooks/turn", json=payload("UserPromptSubmit", prompt="hi")).status_code, 204)
        self.assertEqual(self.client.post("/hooks/turn", json=payload("UserPromptSubmit", prompt="hi"),
                                          headers={"X-Auth-Token": TOKEN}).status_code, 204)

    def test_bad_bodies(self):
        self.assertEqual(self.client.post("/hooks/start", content=b"{nope", headers=self.auth).status_code, 400)
        self.assertEqual(self.post("/hooks/start", ["not", "an", "object"]).status_code, 400)
        response = self.post("/hooks/start", {"hook_event_name": "SessionStart"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("session_id", response.json()["error"])

    def test_a_compactions_start_keeps_the_session_and_registers_nothing_new(self):
        """The plugin's start hook runs after a compaction too, as Codex's does. The session is the one it was: the
        same id, its subject and start kept, nothing new registered."""
        first = self.post("/hooks/start", payload("SessionStart", source="startup"))
        self.assertEqual(first.status_code, 200)
        before = self.store.get_session(UUID)
        self.store.insert_journal(kind="checkpoint", text="Written while the session ran, before it was compacted.",
                                  subject="chronicle", session="another-session", surface="code")
        again = self.post("/hooks/start", payload("SessionStart", source="compact"))
        self.assertEqual(again.status_code, 200)
        self.assertIn(f"session: {UUID}", again.json()["hookSpecificOutput"]["additionalContext"])
        self.assertIn("before it was compacted", again.json()["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.store.stats()["counts"]["sessions"], 1)
        after = self.store.get_session(UUID)
        self.assertEqual((after["surface"], after["subject"], after["started_at"]),
                         (before["surface"], before["subject"], before["started_at"]))

    def test_a_forks_start_registers_the_new_session_and_gives_it_the_journal(self):
        """A fork is a new session forked from an existing one, with an id of its own (Claude Code's hooks reference,
        under "SessionStart"), as a Codex fork is. It is registered as any new session is, with its folder's
        subject, and reads the journal; the session it came from goes on as it was."""
        self.post("/hooks/start", payload("SessionStart", source="startup"))
        fork = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
        response = self.post("/hooks/start", payload("SessionStart", source="fork", session_id=fork))
        self.assertEqual(response.status_code, 200)
        self.assertIn(f"Chronicle session for this Claude Code session: {fork}, subject chronicle",
                      response.json()["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.store.stats()["counts"]["sessions"], 2)
        self.assertEqual((self.store.get_session(fork)["surface"], self.store.get_session(fork)["subject"]),
                         ("code", "chronicle"))
        self.assertIsNone(self.store.get_session(UUID)["ended_at"])

    def test_start_registers_and_returns_the_journal_as_context(self):
        other = open_session(make_ctx(str(self.config.store_path)))
        self.store.insert_journal(kind="handoff", text="Guard: phase 3 is next", subject="lantern-guard", session=other,
                                  surface="chat", for_="the Guard session")
        self.store.insert_journal(kind="handoff", text="Chronicle: phase 2 in progress, hooks next", subject="chronicle",
                                  session=other, surface="chat", for_="all")
        self.store.insert_journal(kind="note", text="watch the token", for_="code", session=other, surface="chat")
        self.store.insert_journal(kind="note", text="guard only", for_="the Guard session", session=other, surface="chat")
        self.store.insert_journal(kind="checkpoint", text="done: a thing", subject="chronicle", session=other, surface="chat")

        response = self.post("/hooks/start", payload("SessionStart", source="startup"))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["hookSpecificOutput"]["hookEventName"], "SessionStart")
        context = body["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"Chronicle session for this Claude Code session: {UUID}, subject chronicle", context)
        self.assertIn(f'session="{UUID}"', context)
        self.assertIn("Latest handoff for chronicle", context)
        self.assertIn("phase 2 in progress, hooks next", context)
        self.assertIn("Latest handoffs on other subjects", context)
        self.assertIn("Guard: phase 3 is next", context)
        self.assertIn("watch the token", context)       # addressed to code
        self.assertNotIn("guard only", context)         # addressed to the Guard session, this one is chronicle
        self.assertIn("done: a thing", context)
        self.assertIn("for all sessions", context)
        self.assertIn("for the Guard session", context)
        self.assertNotIn(TOKEN, context)

        session = self.store.get_session(UUID)
        self.assertEqual(session["surface"], "code")
        self.assertEqual(session["subject"], "chronicle")
        self.assertIsNotNone(session["last_read_at"])

        # A resume registers nothing new and keeps the subject.
        response = self.post("/hooks/start", payload("SessionStart", source="resume", cwd="/elsewhere/Other"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.get_session(UUID)["subject"], "chronicle")
        self.assertEqual(self.store.stats()["counts"]["sessions"], 2)

    def test_turns_are_mirrored_and_the_tenth_queues_a_checkpoint(self):
        self.post("/hooks/start", payload("SessionStart"))
        for i in range(1, CHECKPOINT_EVERY + 2):
            r = self.post("/hooks/turn", payload("UserPromptSubmit", prompt=f"prompt {i}"))
            self.assertEqual(r.status_code, 204)
            self.assertEqual(r.content, b"")
            r = self.post("/hooks/turn", payload("Stop", last_assistant_message=f"reply {i}", stop_hook_active=False))
            self.assertEqual(r.status_code, 204)
        session = self.store.get_session(UUID)
        self.assertEqual(session["turn_count"], CHECKPOINT_EVERY + 1)
        turns = self.store.turns_for(UUID, 1, CHECKPOINT_EVERY + 1)
        self.assertEqual(len(turns), CHECKPOINT_EVERY + 1)
        self.assertEqual((turns[0]["prompt"], turns[0]["reply"]), ("prompt 1", "reply 1"))
        self.assertEqual((turns[-1]["prompt"], turns[-1]["reply"]), (f"prompt {CHECKPOINT_EVERY + 1}", f"reply {CHECKPOINT_EVERY + 1}"))
        jobs = self.store.jobs(kind="checkpoint")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["target"], f"{UUID}:1-{CHECKPOINT_EVERY}")
        self.assertEqual(jobs[0]["state"], "queued")

    def test_turn_hooks_for_an_unknown_session_register_it(self):
        r = self.post("/hooks/turn", payload("UserPromptSubmit", prompt="first words", cwd="/work/Lantern-Guard"))
        self.assertEqual(r.status_code, 204)
        session = self.store.get_session(UUID)
        self.assertEqual((session["surface"], session["subject"]), ("code", "lantern-guard"))
        self.post("/hooks/turn", payload("Stop", last_assistant_message="an answer"))
        self.assertEqual(self.store.turns_for(UUID, 1, 1)[0]["reply"], "an answer")

    def test_two_prompts_before_a_stop_are_kept_together(self):
        self.post("/hooks/turn", payload("UserPromptSubmit", prompt="one"))
        self.post("/hooks/turn", payload("UserPromptSubmit", prompt="two"))
        self.post("/hooks/turn", payload("Stop", last_assistant_message="both"))
        turn = self.store.turns_for(UUID, 1, 1)[0]
        self.assertEqual(turn["prompt"], "one\ntwo")
        self.assertEqual(turn["reply"], "both")

    def test_a_session_with_several_repositories_has_no_subject_until_it_names_one(self):
        # A cloud session with several repositories starts in /workspace, above its clones.
        r = self.post("/hooks/start", payload("SessionStart", source="startup", cwd="/workspace"))
        self.assertEqual(r.status_code, 200)
        context = r.json()["hookSpecificOutput"]["additionalContext"]
        self.assertIn(f"Chronicle session for this Claude Code session: {UUID}, no subject", context)
        self.assertIn("Latest handoffs, one per subject", context)
        self.assertNotIn("workspace", context)
        self.assertIsNone(self.store.get_session(UUID)["subject"])
        text = ok(make_ctx(str(self.config.store_path)), "memory_open", session=UUID, subject="storefront")
        self.assertIn(f"Session {UUID} (code, subject storefront), resumed", text)
        self.assertEqual(self.store.get_session(UUID)["subject"], "storefront")

    def test_a_turn_hook_from_the_cloud_root_registers_without_a_subject(self):
        self.post("/hooks/turn", payload("UserPromptSubmit", prompt="hello", cwd="/workspace/"))
        self.assertIsNone(self.store.get_session(UUID)["subject"])

    def test_hooks_delivered_twice_store_each_turn_once(self):
        # The org settings and a repository's own settings both carrying the hooks, or a retry.
        for i in (1, 2):
            for _ in range(2):
                self.post("/hooks/turn", payload("UserPromptSubmit", prompt=f"prompt {i}"))
            for _ in range(2):
                self.post("/hooks/turn", payload("Stop", last_assistant_message=f"reply {i}"))
        self.assertEqual(self.store.get_session(UUID)["turn_count"], 2)
        turns = self.store.turns_for(UUID, 1, 3)
        self.assertEqual([(t["prompt"], t["reply"]) for t in turns], [("prompt 1", "reply 1"), ("prompt 2", "reply 2")])

    def test_a_repeated_prompt_after_a_second_one_is_not_appended(self):
        for prompt in ("one", "two", "two", "one\ntwo"):
            self.post("/hooks/turn", payload("UserPromptSubmit", prompt=prompt))
        self.post("/hooks/turn", payload("Stop", last_assistant_message="both"))
        self.assertEqual(self.store.turns_for(UUID, 1, 1)[0]["prompt"], "one\ntwo")

    def test_the_same_reply_to_a_new_prompt_is_a_new_turn(self):
        for prompt in ("deploy it", "and the docs"):
            self.post("/hooks/turn", payload("UserPromptSubmit", prompt=prompt))
            self.post("/hooks/turn", payload("Stop", last_assistant_message="Done."))
        self.assertEqual(self.store.get_session(UUID)["turn_count"], 2)

    def test_a_repeated_tenth_reply_queues_no_second_checkpoint_even_after_the_first_ran(self):
        for i in range(1, CHECKPOINT_EVERY + 1):
            self.post("/hooks/turn", payload("UserPromptSubmit", prompt=f"prompt {i}"))
            self.post("/hooks/turn", payload("Stop", last_assistant_message=f"reply {i}"))
        [job] = self.store.jobs(kind="checkpoint")
        self.store.finish_job(job["id"])
        self.post("/hooks/turn", payload("Stop", last_assistant_message=f"reply {CHECKPOINT_EVERY}"))
        self.assertEqual(len(self.store.jobs(kind="checkpoint")), 1)
        self.assertEqual(self.store.get_session(UUID)["turn_count"], CHECKPOINT_EVERY)

    def test_end_queues_the_final_checkpoint_only_for_uncovered_turns(self):
        self.post("/hooks/start", payload("SessionStart"))
        r = self.post("/hooks/end", payload("SessionEnd", reason="other"))
        self.assertEqual(r.status_code, 204)
        self.assertEqual(self.store.jobs(kind="checkpoint"), [])       # no turns, no job
        for i in range(3):
            self.post("/hooks/turn", payload("UserPromptSubmit", prompt=f"p{i}"))
            self.post("/hooks/turn", payload("Stop", last_assistant_message=f"r{i}"))
        self.post("/hooks/end", payload("SessionEnd", reason="prompt_input_exit"))
        jobs = self.store.jobs(kind="checkpoint")
        self.assertEqual([j["target"] for j in jobs], [f"{UUID}:1-3"])
        self.assertIsNotNone(self.store.get_session(UUID)["ended_at"])
        # Ending again queues nothing new (same target still queued).
        self.post("/hooks/end", payload("SessionEnd", reason="other"))
        self.assertEqual(len(self.store.jobs(kind="checkpoint")), 1)

    def test_unknown_fields_are_tolerated(self):
        r = self.post("/hooks/turn", payload("UserPromptSubmit", unexpected={"deep": [1, 2]}))
        self.assertEqual(r.status_code, 204)
        r = self.post("/hooks/turn", payload("SomethingNew"))
        self.assertEqual(r.status_code, 204)

    def test_the_code_session_resumes_through_memory_open(self):
        self.post("/hooks/start", payload("SessionStart"))
        ctx = make_ctx(str(self.config.store_path))
        text = ok(ctx, "memory_open", session=UUID)
        self.assertIn(f"Session {UUID} (code, subject chronicle), resumed", text)
        self.assertRegex(text, rf"· session {UUID[:8]}$")
        text = ok(ctx, "journal_write", session=UUID, kind="checkpoint", text="from the code session")
        entry = self.store.journal_entries(kinds=["checkpoint"], limit=1)[0]
        self.assertEqual((entry["session"], entry["surface"], entry["subject"]), (UUID, "code", "chronicle"))
        self.assertIn(f"by session {UUID[:8]}, subject chronicle", text)


class OneOpeningTests(unittest.TestCase):
    """Two sets of hooks for one session start, as when a client's own Chronicle plugin and the hooks setup wrote both
    run, give the session the journal once. The second start of the same session and the same kind, with no end of
    it between, within hooks.ONE_OPENING_SECONDS of the first, is answered with an empty opening, and registered as
    any start is."""

    def setUp(self):
        self.config = make_config(**BACKGROUND)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.auth = {"Authorization": f"Bearer {TOKEN}"}

    def opening(self, event="SessionStart", **fields):
        response = self.client.post(f"/hooks/{'end' if event == 'SessionEnd' else 'start'}",
                                    json=payload(event, **fields), headers=self.auth)
        self.assertIn(response.status_code, (200, 204), response.text)
        return response.json()["hookSpecificOutput"]["additionalContext"] if response.status_code == 200 else None

    def test_the_same_start_twice_gives_the_journal_once(self):
        self.assertIn(f"Chronicle session for this Claude Code session: {UUID}", self.opening(source="startup"))
        self.assertEqual(self.opening(source="startup"), "")
        self.assertEqual(self.store.stats()["counts"]["sessions"], 1)
        self.assertEqual(self.opening(source="startup", session_id="another-session-of-its-own")[:9], "Chronicle")

    def test_another_kind_of_start_an_end_between_or_time_gone_by_gives_it_again(self):
        self.opening(source="startup")
        self.assertIn(f"session: {UUID}", self.opening(source="compact"))     # a start of another kind
        self.assertEqual(self.opening(source="compact"), "")
        self.assertIn(f"session: {UUID}", self.opening(source="resume"))
        self.assertEqual(self.opening(source="resume"), "")
        self.opening("SessionEnd", reason="other")
        self.assertIn(f"session: {UUID}", self.opening(source="resume"))      # the same kind, its end between
        later = time.monotonic() + hooks.ONE_OPENING_SECONDS
        with mock.patch.object(hooks, "_clock", return_value=later):
            self.assertIn(f"session: {UUID}", self.opening(source="resume"))  # the same kind, long enough after
            self.assertEqual(self.opening(source="resume"), "")

    def test_a_start_whose_opening_failed_leaves_the_next_one_its_journal(self):
        with mock.patch.object(hooks, "start_context", side_effect=RuntimeError("the store went away")):
            self.assertEqual(self.client.post("/hooks/start", json=payload("SessionStart", source="startup"),
                                              headers=self.auth).status_code, 500)
        self.assertIn(f"session: {UUID}", self.opening(source="startup"))


class SubjectTests(unittest.TestCase):
    def test_subject_from_cwd(self):
        self.assertEqual(subject_from_cwd("/home/user/Chronicle"), "chronicle")
        self.assertEqual(subject_from_cwd("/home/user/Lantern-Guard/"), "lantern-guard")
        self.assertEqual(subject_from_cwd("C:\\work\\Storefront"), "storefront")
        self.assertIsNone(subject_from_cwd(""))
        self.assertIsNone(subject_from_cwd(None))

    def test_the_cloud_root_has_no_subject(self):
        self.assertIsNone(subject_from_cwd("/workspace"))
        self.assertIsNone(subject_from_cwd("/workspace/"))
        self.assertEqual(subject_from_cwd("/workspace/Storefront"), "storefront")
        self.assertEqual(subject_from_cwd("/home/user/workspace"), "workspace")   # only the cloud root itself


class RepeatedReplyTests(unittest.TestCase):
    def test_the_same_stop_from_two_sources_at_once_closes_one_turn(self):
        store = Store(make_config().db_path)
        store.register_session(UUID, "code")     # the hooks register before they store anything
        for round_ in range(5):
            store.record_prompt(UUID, f"prompt {round_}")
            gate = threading.Barrier(2)
            results = []

            def stop():
                gate.wait()
                results.append(store.close_turn(UUID, f"reply {round_}"))

            threads = [threading.Thread(target=stop) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(sorted(closed for _, closed in results), [False, True], round_)
            self.assertEqual({n for n, _ in results}, {round_ + 1})
        self.assertEqual(store.get_session(UUID)["turn_count"], 5)

    def test_a_repeated_reply_is_compared_as_stored(self):
        store = Store(make_config().db_path)
        store.register_session(UUID, "code")
        store.record_prompt(UUID, "rotate it")
        secret = "gh" + "p_" + "F" * 36     # assembled from parts, as in test_turn_gate; not a real token
        self.assertEqual(store.close_turn(UUID, "the new one is " + secret), (1, True))
        self.assertEqual(store.close_turn(UUID, "the new one is " + secret), (1, False))
        self.assertNotIn(secret, store.turns_for(UUID, 1, 1)[0]["reply"])


class ArchiveTests(unittest.TestCase):
    def test_old_turns_move_to_the_archive_and_stay_searchable_on_request(self):
        ctx = make_ctx()
        store = ctx.store
        old_stamp = iso(utcnow() - timedelta(days=15))
        store.insert_turn("s-old", 1, "an old prompt about Caddy", "an old reply", created_at=old_stamp)
        store.insert_turn("s-new", 1, "a fresh prompt about Caddy", "a fresh reply")
        moved = store.archive_turns(days=14)
        self.assertEqual(moved, 1)
        counts = store.stats()["counts"]
        self.assertEqual((counts["turns"], counts["turns_archive"]), (1, 1))
        self.assertEqual(store.archive_turns(days=14), 0)      # nothing left to move
        sid = open_session(ctx)
        text = ok(ctx, "memory_search", session=sid, query="Caddy", include_turns=True)
        self.assertIn("s-old#1  archived turn", text)
        self.assertIn("s-new#1  turn", text)
        text = ok(ctx, "memory_search", session=sid, query="Caddy")
        self.assertNotIn("s-old#1", text)
        self.assertEqual(store.jobs(kind="archive")[0]["state"], "done")


if __name__ == "__main__":
    unittest.main()
