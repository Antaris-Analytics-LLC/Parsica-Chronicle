"""Checkpoints and ingest from the Claude Code mirror, end to end on a temporary store with a fake transport.

The turns come in through the hook functions, as the routes would deliver them; the worker drains the
queue one job at a time. No network: every model reply is the fake transport's.
"""

import functools
import logging
import unittest
from datetime import timedelta

from starlette.testclient import TestClient

from parsica_chronicle import hooks, mirror
from parsica_chronicle.app import create_app
from parsica_chronicle.gates import normalize
from parsica_chronicle.hooks import hook_start
from parsica_chronicle.store import iso, utcnow
from parsica_chronicle.tools import INGEST_OFF, INGEST_ON
from parsica_chronicle.worker import THINKING_CUTS, Worker

from fakes import INGEST_RECORDS, KEY_A, FakeTransport, by_job, checkpoint_output, ingest_output
from helpers import BACKGROUND, TOKEN, fail, make_ctx, ok, open_session, record_id

UUID = "7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d"
GITHUB = "gh" + "p_" + "F" * 36          # assembled here, not a real token

# Everything here is the background work, so the hooks are called as a service with it on calls them.
hook_turn = functools.partial(hooks.hook_turn, background=True)
hook_end = functools.partial(hooks.hook_end, background=True)

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())   # the failures below are on purpose
logging.getLogger("parsica_chronicle.worker").propagate = False


def hook(event, session=UUID, **fields):
    return {"session_id": session, "cwd": "/home/user/Chronicle", "hook_event_name": event, **fields}


class MirrorCase(unittest.TestCase):
    env = {"ANTHROPIC_API_KEY": KEY_A, **BACKGROUND}

    def setUp(self):
        self.ctx = make_ctx(surface="chat", **self.env)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        self.transport = FakeTransport(default=by_job())
        self.worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05)
        hook_start(self.store, hook("SessionStart"))

    def tearDown(self):
        self.worker.stop(timeout=2)

    def turns(self, count, start=1, prompt="Build the sightings table, step {i}", reply="Step {i} is in."):
        for i in range(start, start + count):
            hook_turn(self.store, hook("UserPromptSubmit", prompt=prompt.format(i=i)))
            hook_turn(self.store, hook("Stop", last_assistant_message=reply.format(i=i)))

    def drain(self):
        n = 0
        while self.worker.run_once():
            n += 1
        return n

    def calls(self, kind):
        marker = {"checkpoint": "Previous checkpoint", "ingest": mirror.INGEST_MARK}[kind]
        return [c for c in self.transport.calls if marker in c["user"]]

    def checkpoints(self, session=UUID):
        return self.store.journal_entries(kinds=["checkpoint"], session=session, limit=50)[::-1]

    def auto_records(self):
        return [r for r in self.store.records_recent(limit=200) if "auto" in r["tags"]]

    def calls_by_purpose(self):
        with self.store.connect() as conn:
            rows = conn.execute("SELECT purpose, model, outcome, detail FROM calls ORDER BY id").fetchall()
        return [tuple(r) for r in rows]

    def last_turn(self, n):
        return self.store.turns_between(UUID, n, n)[0]


class CheckpointTests(MirrorCase):
    def test_the_tenth_turn_becomes_a_checkpoint_in_the_fixed_shape(self):
        self.turns(10)
        self.assertEqual([j["target"] for j in self.store.jobs(kind="checkpoint")], [f"{UUID}:1-10"])
        self.drain()

        [entry] = self.checkpoints()
        self.assertEqual(entry["text"],
                         "Done: Wrote the sightings table in parsica_chronicle/store.py.\n"
                         "Decided: The ingest cap is a setting, CHRONICLE_INGEST_CAP, 10 by default.\n"
                         "Ruled out: none.\n"
                         "Open: Whether 10 records per stretch is too few.\n"
                         "Next: Write the worker tests; Open the pull request.")
        self.assertEqual((entry["subject"], entry["surface"], entry["turns_from"], entry["turns_to"], entry["for_"]),
                         ("chronicle", "code", 1, 10, None))
        self.assertEqual(entry["created_at"], self.last_turn(10)["created_at"])     # dated at its last turn
        self.assertEqual(entry["tags"][0], "auto")
        self.assertEqual(self.store.get_session(UUID)["last_checkpoint_turn"], 10)

        [call] = self.calls("checkpoint")
        self.assertEqual(call["system"], mirror.CHECKPOINT_SYSTEM)
        self.assertIn(f"Session: {UUID} (Claude Code), subject chronicle", call["user"])
        self.assertIn("Stretch: turns 1 to 10", call["user"])
        self.assertIn("Previous checkpoint: none.", call["user"])
        self.assertIn("--- Turn 10 (", call["user"])
        self.assertIn("Prompt:\nBuild the sightings table, step 10\nReply:\nStep 10 is in.", call["user"])

        # The entry is enriched like any other, and each call is on record under its job's kind.
        self.assertEqual(self.store.latest_job("enrich", f"journal:{entry['id']}")["state"], "done")
        purposes = [p for p, _m, outcome, _d in self.calls_by_purpose() if outcome == "ok"]
        self.assertEqual(purposes.count("checkpoint"), 1)
        self.assertEqual(purposes.count("ingest"), 1)

    def test_the_next_checkpoint_reads_the_one_before_it(self):
        self.turns(20)
        self.drain()
        first, second = self.checkpoints()
        self.assertEqual((second["turns_from"], second["turns_to"]), (11, 20))
        user = self.calls("checkpoint")[1]["user"]
        self.assertIn(f", turns 1 to 10):\n{first['text']}\n", user)
        self.assertNotIn("step 10\n", user)                 # only the stretch's own turns
        self.assertIn("Build the sightings table, step 11", user)

    def test_a_long_prompt_or_reply_goes_in_trimmed_in_the_middle(self):
        text = "a" * 4000 + "MIDDLE" + "z" * 4000
        clipped = mirror.clip(text)
        self.assertEqual(clipped, "a" * 3000 + "\n[... 2,006 characters cut from the middle ...]\n" + "z" * 3000)
        self.assertEqual(mirror.clip("  short  "), "short")
        self.turns(10, reply="Reply {i}: " + "w" * 9000)
        # Ten such turns are 60,000 characters of clipped text, past the 48,000 default: the stretch closed at
        # the eighth turn (the size rule), and turns 9 and 10 wait for more.
        self.assertEqual([j["target"] for j in self.store.jobs(kind="checkpoint")], [f"{UUID}:1-8"])
        self.drain()
        user = self.calls("checkpoint")[0]["user"]
        self.assertEqual(user.count("characters cut from the middle"), 8)
        self.assertNotIn("w" * 6001, user)

    def test_a_checkpoint_over_a_limit_is_rejected_whole_and_the_same_model_rewrites_it_once(self):
        too_long = checkpoint_output(done=["x" * 2100])
        self.transport.script = {"claude-sonnet-5": [by_job(checkpoint=too_long)]}
        self.turns(10)
        self.drain()
        [entry] = self.checkpoints()
        self.assertTrue(entry["text"].startswith("Done: Wrote the sightings table"))
        first, second = self.calls_by_purpose()[:2]
        self.assertEqual(first[:3], ("checkpoint", "claude-sonnet-5", "error"))
        self.assertRegex(first[3], r"over the limits, one rewrite: the checkpoint is [\d,]+ characters; the cap is 2,000")
        self.assertEqual(second[:3], ("checkpoint", "claude-sonnet-5", "ok"))          # the same model, once more
        prompts = [c["user"] for c in self.calls("checkpoint")]
        self.assertEqual(len(prompts), 2)
        self.assertTrue(prompts[1].startswith(prompts[0] + "\n\nYour first reply was rejected whole"))
        self.assertRegex(prompts[1], r"the checkpoint is [\d,]+ characters; the cap is 2,000")
        self.assertIn("with lines Done 1 of 5, Decided 1 of 3, Ruled out 0 of 2, Open 1 of 3, Next 2 of 3", prompts[1])
        self.assertIn("x" * 2100, prompts[1])                                           # the first reply, as data

    def test_a_checkpoint_with_lines_past_110_characters_that_fits_is_written_from_the_first_reply(self):
        """Once, 44 of 55 checkpoint calls were rejected for lines of 111 to 137
        characters in checkpoints that fit the 2,000 cap, many of them after the one rewrite. About 110 characters a
        line is the target the prompt asks for: a reply that fits the cap and the lines in each list is written as
        the model gave it, with no rewrite."""
        long_lines = checkpoint_output(done=["Done line of one hundred and eleven characters " + "d" * 64],
                                       open=["Open line of one hundred and thirty-seven characters " + "o" * 84])
        self.assertEqual((len(long_lines["done"][0]), len(long_lines["open"][0])), (111, 137))
        self.transport.script = {"claude-sonnet-5": [by_job(checkpoint=long_lines)]}
        self.turns(10)
        self.drain()
        [entry] = self.checkpoints()
        self.assertIn(long_lines["done"][0], entry["text"])
        self.assertIn(long_lines["open"][0], entry["text"])
        self.assertEqual([row[:3] for row in self.calls_by_purpose() if row[0] == "checkpoint"],
                         [("checkpoint", "claude-sonnet-5", "ok")])                   # one call, no rewrite

    def test_a_second_break_moves_the_chain_to_the_next_model(self):
        too_many = checkpoint_output(done=[f"line {i}" for i in range(6)])
        self.transport.script = {"claude-sonnet-5": [by_job(checkpoint=too_many), by_job(checkpoint=too_many)]}
        self.turns(10)
        self.drain()
        [entry] = self.checkpoints()
        self.assertTrue(entry["text"].startswith("Done: Wrote the sightings table"))
        calls = self.calls_by_purpose()[:3]
        self.assertEqual([c[:3] for c in calls], [("checkpoint", "claude-sonnet-5", "error"),
                                                  ("checkpoint", "claude-sonnet-5", "error"),
                                                  ("checkpoint", "claude-haiku-5-5", "ok")])
        self.assertIn("over the limits, one rewrite: Done has 6 lines; the limit is 5", calls[0][3])
        self.assertIn("over the limits: Done has 6 lines; the limit is 5", calls[1][3])

    def test_a_stretch_with_nothing_to_record_writes_no_entry_but_counts_as_covered(self):
        empty = {name: [] for name, _label in mirror.SECTIONS}
        self.transport.default = by_job(checkpoint=empty, ingest={"records": []})
        self.turns(10)
        self.drain()
        self.assertEqual(self.checkpoints(), [])
        self.assertEqual(self.store.get_session(UUID)["last_checkpoint_turn"], 10)
        self.assertEqual(self.store.latest_job("ingest", f"{UUID}:1-10")["state"], "done")
        self.assertEqual(self.auto_records(), [])

    def test_a_credential_in_the_checkpoint_fails_the_job_and_writes_nothing(self):
        self.transport.default = by_job(checkpoint=checkpoint_output(done=[f"pushed with {GITHUB}"]))
        self.turns(10)
        self.drain()
        job = self.store.latest_job("checkpoint", f"{UUID}:1-10")
        self.assertEqual(job["state"], "failed")
        self.assertIn("the done field", job["last_error"])
        self.assertIn("GitHub token", job["last_error"])
        self.assertNotIn(GITHUB, job["last_error"])
        self.assertEqual(self.checkpoints(), [])
        self.assertEqual(self.store.get_session(UUID)["last_checkpoint_turn"], 0)
        # The ingest was queued with the checkpoint and runs on its own: the records land anyway.
        self.assertEqual(self.store.latest_job("ingest", f"{UUID}:1-10")["state"], "done")
        self.assertEqual(len(self.auto_records()), 2)

    def test_a_job_run_twice_writes_once_and_calls_the_model_once(self):
        self.turns(10)
        self.drain()
        calls = len(self.transport.calls)
        # As after a crash between the writes and the job's end: the turns not yet marked, the job queued again.
        with self.store.connect() as conn:
            conn.execute("UPDATE sessions SET last_checkpoint_turn = 0 WHERE id = ?", (UUID,))
        mirror.queue_stretch(self.store, self.store.get_session(UUID), 1, 10)    # the checkpoint and its ingest again
        self.drain()
        self.assertEqual(len(self.transport.calls), calls)
        self.assertEqual(len(self.checkpoints()), 1)
        self.assertEqual(len(self.auto_records()), 2)
        self.assertEqual([j["state"] for j in self.store.jobs(kind="ingest")], ["done", "done"])
        self.assertEqual(self.store.get_session(UUID)["last_checkpoint_turn"], 10)

    def test_turns_moved_to_the_archive_still_make_a_checkpoint(self):
        old = "11111111-2222-4333-8444-555555555555"
        self.store.register_session(old, "code", subject="storefront")
        stamp = utcnow() - timedelta(days=20)
        for n in range(1, 4):
            self.store.insert_turn(old, n, f"old prompt {n}", f"old reply {n}", created_at=iso(stamp + timedelta(minutes=n)))
        self.store.archive_turns(days=14)
        self.store.queue_job("checkpoint", f"{old}:1-3")
        self.drain()
        [entry] = self.checkpoints(old)
        self.assertEqual((entry["turns_from"], entry["turns_to"], entry["subject"]), (1, 3, "storefront"))
        self.assertEqual(entry["created_at"], iso(stamp + timedelta(minutes=3)))      # lands in history

    def test_a_target_that_names_no_stretch_or_no_session_fails(self):
        self.store.queue_job("checkpoint", "not-a-stretch")
        self.store.queue_job("ingest", "s_none:1-10")
        self.drain()
        bad = self.store.latest_job("checkpoint", "not-a-stretch")
        self.assertEqual(bad["state"], "failed")
        self.assertIn("is not <session>:<from>-<to>", bad["last_error"])
        missing = self.store.latest_job("ingest", "s_none:1-10")
        self.assertEqual(missing["state"], "failed")
        self.assertIn("the session s_none is not in the store", missing["last_error"])
        self.assertEqual(self.transport.calls, [])


class IdleTests(MirrorCase):
    def test_a_session_idle_two_hours_gets_its_final_checkpoint_and_the_next_starts_after_it(self):
        self.turns(13)
        self.drain()                                                   # the tenth-turn checkpoint and its ingest
        self.assertEqual(self.worker.sweep(), [])                      # seen just now
        later = utcnow() + timedelta(hours=2, minutes=1)
        self.assertEqual(self.worker.sweep(now=later), [f"{UUID}:11-13"])
        self.assertEqual(self.worker.sweep(now=later), [])             # queued once
        self.drain()
        self.assertEqual([(c["turns_from"], c["turns_to"]) for c in self.checkpoints()], [(1, 10), (11, 13)])
        self.assertEqual(self.worker.sweep(now=later + timedelta(hours=5)), [])     # nothing left to cover

        # It comes back: the next stretch is ten turns after the idle one, 14 to 23, not a multiple of ten.
        self.turns(7, start=14)
        self.assertEqual(self.store.jobs(kind="checkpoint")[-1]["target"], f"{UUID}:11-13")   # nothing yet at 20
        self.turns(3, start=21)
        self.assertEqual(self.store.jobs(kind="checkpoint")[-1]["target"], f"{UUID}:14-23")
        self.drain()
        self.assertEqual([(c["turns_from"], c["turns_to"]) for c in self.checkpoints()], [(1, 10), (11, 13), (14, 23)])
        self.assertEqual([j["target"] for j in self.store.jobs(kind="ingest")],
                         [f"{UUID}:1-10", f"{UUID}:11-13", f"{UUID}:14-23"])

    def test_an_ended_session_or_one_whose_last_job_failed_is_not_queued_again(self):
        self.turns(3)
        hook_end(self.store, hook("SessionEnd", reason="other"))
        self.assertEqual(self.worker.sweep(now=utcnow() + timedelta(hours=3)), [])  # the end hook queued 1-3

        other = "99999999-8888-4777-8666-555555555555"
        hook_start(self.store, hook("SessionStart", session=other))
        hook_turn(self.store, hook("UserPromptSubmit", session=other, prompt="one"))
        hook_turn(self.store, hook("Stop", session=other, last_assistant_message="done"))
        later = utcnow() + timedelta(hours=3)
        self.assertEqual(self.worker.sweep(now=later), [f"{other}:1-1"])
        job = self.store.latest_job("checkpoint", f"{other}:1-1")
        self.store.fail_job(job["id"], "refused on purpose")
        self.assertEqual(self.worker.sweep(now=later), [])            # a failed stretch is not retried by the sweep

    def test_the_end_hook_queues_only_turns_no_checkpoint_or_job_holds(self):
        self.turns(13)
        self.worker.sweep(now=utcnow() + timedelta(hours=3))          # 11 to 13, queued, not run
        hook_end(self.store, hook("SessionEnd", reason="other"))
        self.assertEqual([j["target"] for j in self.store.jobs(kind="checkpoint")], [f"{UUID}:1-10", f"{UUID}:11-13"])
        hook_start(self.store, hook("SessionStart", source="resume"))
        self.turns(2, start=14)
        hook_end(self.store, hook("SessionEnd", reason="other"))
        self.assertEqual(self.store.jobs(kind="checkpoint")[-1]["target"], f"{UUID}:14-15")


class OrderTests(unittest.TestCase):
    def test_one_session_runs_its_mirror_jobs_one_at_a_time_in_order(self):
        store = make_ctx().store
        kinds = ("enrich", "checkpoint", "ingest")
        a1 = store.queue_job("checkpoint", f"{UUID}:1-10")
        a2 = store.queue_job("checkpoint", f"{UUID}:11-20")
        b1 = store.queue_job("ingest", "s_b2c4:1-10")
        b2 = store.queue_job("checkpoint", "s_b2c4:11-20")
        e1 = store.queue_job("enrich", "record:r_0123456789")
        self.assertEqual(store.claim_job(kinds)["id"], a1)
        self.assertEqual(store.claim_job(kinds)["id"], b1)       # a2 waits: a1 of its session is running
        self.assertEqual(store.claim_job(kinds)["id"], e1)       # b2 waits for b1; enrich jobs never wait
        self.assertIsNone(store.claim_job(kinds))
        store.finish_job(a1)
        store.fail_job(b1, "on purpose")
        self.assertEqual(store.claim_job(kinds)["id"], a2)
        self.assertEqual(store.claim_job(kinds)["id"], b2)       # a failed job holds nothing up


class IngestTests(MirrorCase):
    def test_records_come_from_the_stretch_with_their_provenance(self):
        self.turns(10)
        self.drain()
        records = self.auto_records()
        self.assertEqual(sorted(r["text"] for r in records), sorted(text for _kind, text in INGEST_RECORDS))
        for rec in records:
            self.assertEqual((rec["source"], rec["subject"], rec["session"], rec["surface"], rec["refs"]),
                             ("inferred", "chronicle", UUID, "code", [f"turns:{UUID}#1-10"]))
            self.assertEqual(rec["created_at"], self.last_turn(10)["created_at"])
            self.assertEqual(rec["tags"][0], "auto")
            self.assertIsNone(rec["supersedes"])
            self.assertEqual(self.store.latest_job("enrich", f"record:{rec['id']}")["state"], "done")
        self.assertEqual({r["kind"] for r in records}, {"decision", "reference"})
        [call] = self.calls("ingest")
        self.assertEqual(call["system"], mirror.INGEST_SYSTEM)
        self.assertIn(mirror.INGEST_MARK, call["user"])
        self.assertNotIn("at most", call["user"])                       # no number asked for since ingest-4
        self.assertIn("Build the sightings table, step 7", call["user"])

    def test_an_auto_record_that_changes_a_value_is_linked_to_the_record_before(self):
        text = "The retry cap for the sightings table is 10."
        old = self.store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated",
                                       subject="chronicle")
        self.transport.default = by_job(ingest=ingest_output(
            ("fact", "The retry cap for the sightings table is 20.")))
        self.turns(10)
        self.drain()
        [auto] = [r for r in self.auto_records() if "is 20" in r["text"]]
        [link] = self.store.links_for(old)
        self.assertEqual((link["kind"], link["from_id"], link["to_id"], link["proposed_by"], link["source"]),
                         ("updates", auto["id"], old, "rule", "inferred"))

    def test_one_refused_record_writes_nothing_from_the_stretch(self):
        self.transport.default = by_job(ingest=ingest_output(
            ("fact", "The deploy reads its key from the environment file."), ("fact", f"The token is {GITHUB}.")))
        self.turns(10)
        self.drain()
        job = self.store.latest_job("ingest", f"{UUID}:1-10")
        self.assertEqual(job["state"], "failed")
        self.assertIn("GitHub token", job["last_error"])
        self.assertIn("nothing from turns 1 to 10 was written", job["last_error"])
        self.assertEqual(self.auto_records(), [])
        self.assertEqual(len(self.checkpoints()), 1)              # the checkpoint stands on its own

    def test_a_record_already_stored_gets_a_sighting_that_names_the_stretch(self):
        chat = open_session(self.ctx)
        same = record_id(ok(self.ctx, "memory_record", session=chat, kind="decision", source="stated",
                            text=INGEST_RECORDS[0][1]))
        near = record_id(ok(self.ctx, "memory_record", session=chat, kind="reference", source="verified",
                            refs=["parsica_chronicle/mirror.py"],
                            text="parsica_chronicle/mirror.py holds the checkpoint and ingest prompts and their JSON schemas."))
        self.turns(10)
        self.drain()
        self.assertEqual(self.auto_records(), [])                  # both were already there
        ref = f"turns:{UUID}#1-10"
        [exact] = self.store.sightings(same)
        self.assertEqual((exact["how"], exact["similarity"], exact["session"], exact["surface"], exact["source"],
                          exact["refs"], exact["text"]), ("exact", 1.0, UUID, "code", "inferred", [ref], None))
        [fuzzy] = self.store.sightings(near)
        self.assertEqual((fuzzy["how"], fuzzy["session"], fuzzy["refs"], fuzzy["text"]),
                         ("fuzzy", UUID, [ref], INGEST_RECORDS[1][1]))      # its own wording, since it differs
        self.assertGreaterEqual(fuzzy["similarity"], 0.85)
        self.assertEqual(self.store.get_record(same)["sighting_count"], 2)
        self.assertEqual(self.store.get_record(near)["source"], "verified")  # the record itself is unchanged

    def test_the_same_record_twice_in_one_reply_is_kept_once(self):
        line = "The worker runs a session's checkpoint and ingest jobs one at a time."
        self.transport.default = by_job(ingest=ingest_output(("fact", line), ("fact", line.upper()),
                                                             ("fact", line.replace("one at a time", "one at a time, in order"))))
        self.turns(10)
        self.drain()
        self.assertEqual([r["text"] for r in self.auto_records()], [line])

    def test_an_anchor_not_in_its_shape_is_unusable_and_the_next_model_answers(self):
        bad = ingest_output(("anchor", "The cap worked out fine."))
        self.transport.default = by_job(ingest=lambda model, user: bad if model == "claude-sonnet-5" else ingest_output())
        self.turns(10)
        self.drain()
        self.assertEqual(len(self.auto_records()), 2)
        errors = [c for c in self.calls_by_purpose() if c[0] == "ingest" and c[2] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIn("anchor not in the shape", errors[0][3])

    def test_ingest_off_keeps_checkpoints_and_writes_no_records(self):
        text = ok(self.ctx, "memory_open", session=UUID, ingest=False)
        self.assertIn(INGEST_OFF, text)
        self.assertNotIn("changes nothing", text)
        self.turns(10)
        self.drain()
        self.assertEqual(len(self.checkpoints()), 1)
        self.assertEqual(self.store.jobs(kind="ingest"), [])
        self.assertEqual(self.calls("ingest"), [])
        self.assertIn("Ingest is off for this session; memory_open with ingest=true turns it back on.",
                      ok(self.ctx, "memory_open", session=UUID))
        text = ok(self.ctx, "memory_open", session=UUID, ingest="true")
        self.assertIn(INGEST_ON, text)
        self.assertEqual(self.store.get_session(UUID)["ingest_on"], 1)

    def test_a_queued_ingest_is_skipped_once_the_switch_is_off(self):
        self.turns(10)
        self.assertTrue(self.worker.run_once())                    # the checkpoint, which queues the ingest
        self.store.set_ingest(UUID, False)
        self.drain()
        self.assertEqual(self.store.latest_job("ingest", f"{UUID}:1-10")["state"], "done")
        self.assertEqual(self.calls("ingest"), [])
        self.assertEqual(self.auto_records(), [])

    def test_the_switch_on_a_chat_session_says_it_changes_nothing(self):
        text = ok(self.ctx, "memory_open", surface="chat", ingest="false")
        self.assertIn(INGEST_OFF + " Only Claude Code and Codex hook sessions have mirrored turns", text)
        self.assertIn("ingest must be true or false", fail(self.ctx, "memory_open", ingest="maybe"))

    def test_memory_recent_and_the_opener_list_ingested_records_after_deliberate_ones(self):
        chat = open_session(self.ctx)
        deliberate = record_id(ok(self.ctx, "memory_record", session=chat, kind="fact", source="stated",
                                  text="A deliberate record, written before the stretch."))
        self.turns(10)
        self.drain()
        auto_ids = [r["id"] for r in self.auto_records()]
        self.assertEqual(len(auto_ids), 2)
        self.assertGreater(self.auto_records()[0]["created_at"], self.store.get_record(deliberate)["created_at"])
        for text in (ok(self.ctx, "memory_recent", session=chat), ok(self.ctx, "memory_open", session=chat)):
            self.assertLess(text.index(deliberate), min(text.index(i) for i in auto_ids))


class NoCapTests(MirrorCase):
    """Writer fix 4: no cap. A setting left from before (CHRONICLE_INGEST_CAP) is not read, and a note says so."""
    env = {"ANTHROPIC_API_KEY": KEY_A, "CHRONICLE_INGEST_CAP": "2", **BACKGROUND}

    def test_every_record_the_model_returns_is_written_and_health_counts_the_stretch(self):
        twelve = tuple(("fact", f"Service {name} listens on port {8000 + n}.")
                       for n, name in enumerate(("alder", "birch", "cedar", "dogwood", "elm", "fir", "ginkgo",
                                                 "hazel", "ironwood", "juniper", "kauri", "larch")))
        self.transport.default = by_job(ingest=ingest_output(*twelve))
        self.turns(10)
        self.drain()
        self.assertEqual(sorted(r["text"] for r in self.auto_records()), sorted(text for _kind, text in twelve))
        self.assertNotIn("at most", self.calls("ingest")[0]["user"])
        expected = {"stretches": 1, "split": 0, "turns_in_parts": 0, "turns_clipped": 0, "middles_read": 0,
                    "late_read": 0}
        self.assertEqual(mirror.ingest_stats(self.store), expected)
        client = TestClient(create_app(self.ctx.config, self.store, self.transport))
        health = client.get("/health", headers={"Authorization": f"Bearer {TOKEN}"}).json()
        self.assertEqual(health["ingest"], expected)
        self.assertEqual(health["thinking_cuts"], 0)                     # no reply was cut by the model's thinking
        self.store.meta_increment(THINKING_CUTS)
        health = client.get("/health", headers={"Authorization": f"Bearer {TOKEN}"}).json()
        self.assertEqual(health["thinking_cuts"], 1)
        self.assertIn("CHRONICLE_INGEST_CAP is set and no longer read: every record the model returns is written",
                      health["worker"]["notes"])
        self.assertEqual(health["worker"]["handles"], ["enrich", "checkpoint", "ingest", "link_check"])
        self.assertEqual(health["stats"]["counts"]["sightings"], 0)


class SightingTests(unittest.TestCase):
    def test_a_repeat_write_logs_who_wrote_it_and_how(self):
        ctx = make_ctx()
        sid = open_session(ctx)
        text = "The bench in Chronicle has thirty gold queries for the ranker."
        rid = record_id(ok(ctx, "memory_record", session=sid, kind="fact", source="stated", text=text))
        reply = ok(ctx, "memory_record", session=sid, kind="fact", source="verified", text=text.upper(),
                   refs=["notes/queries.json"])
        self.assertIn("its sighting count is now 2", reply)
        near = "The bench in Chronicle has thirty gold queries for the new ranker."
        ok(ctx, "memory_record", session=sid, kind="fact", source="inferred", text=near)
        first, second = ctx.store.sightings(rid)
        self.assertEqual((first["how"], first["similarity"], first["session"], first["surface"], first["source"],
                          first["refs"], first["text"]), ("exact", 1.0, sid, "chat", "verified", ["notes/queries.json"], None))
        self.assertEqual((second["how"], second["source"], second["text"]), ("fuzzy", "inferred", near))
        self.assertEqual(ctx.store.get_record(rid)["sighting_count"], 3)
        self.assertEqual(ctx.store.stats()["counts"]["sightings"], 2)

    def test_a_record_another_write_stored_first_becomes_a_sighting_in_the_same_transaction(self):
        store = make_ctx().store
        text = "Two writers raced to store this line."
        first = store.insert_record(kind="fact", text=text, text_norm=text.lower().rstrip("."), source="stated")
        ref = f"turns:{UUID}#1-10"
        fields = {"kind": "fact", "text": text, "text_norm": text.lower().rstrip("."), "source": "inferred",
                  "tags": ["auto"], "session": UUID, "surface": "code", "refs": [ref]}
        other = {"kind": "reference", "text": "deploy/backup.sh copies the database.",
                 "text_norm": "deploy/backup.sh copies the database", "source": "inferred", "tags": ["auto"],
                 "session": UUID, "surface": "code", "refs": [ref]}
        written, sighted, linked = store.write_ingest([fields, other], [], receipt={
            "session": UUID, "turns_from": 1, "turns_to": 10})
        self.assertEqual((len(written), sighted, linked), (1, 1, 0))
        self.assertEqual(store.get_record(written[0])["text"], other["text"])
        self.assertEqual([(s["how"], s["refs"]) for s in store.sightings(first)], [("exact", [ref])])
        receipt = store.ingest_receipt(UUID, 1, 10)             # the stretch's receipt, written with it
        self.assertEqual((receipt["outcome"], receipt["records"], receipt["sightings"]), ("written", written, 1))
        self.assertIsNone(store.ingest_receipt(UUID, 11, 20))
        self.assertIsNone(store.ingest_receipt("s_else", 1, 10))

    def test_session_tags_are_most_used_first_without_auto(self):
        store = make_ctx().store
        for tags in (["auto", "ranker"], ["ranker", "bench"], ["bench"], ["ranker"]):
            store.insert_record(kind="fact", text=f"a record tagged {tags}", text_norm=f"a record tagged {tags}",
                                source="inferred", session=UUID, tags=tags)
        store.insert_journal(kind="note", text="a note", tags=["auto", "journal"], session=UUID)
        self.assertEqual(store.session_tags(UUID), ["ranker", "bench", "journal"])


if __name__ == "__main__":
    unittest.main()
