"""The worker and enrichment, end to end on a temporary store with a fake transport. No network."""

import logging
import time
import unittest
from datetime import datetime, timezone

from starlette.testclient import TestClient

from parsica_chronicle import enrich
from parsica_chronicle.app import create_app
from parsica_chronicle.store import parse_iso
from parsica_chronicle.worker import BACKOFF_SECONDS, MAX_ATTEMPTS, Worker

from fakes import KEY_A, KEY_B, FakeTransport, good_output, key_error, ok_reply, refusal, transient
from helpers import BACKGROUND, TOKEN, make_ctx, ok, open_session, record_id

GITHUB_UPPER = "GH" + "P_" + "F" * 36           # passes as it came; lowercased, as a tag is stored, it is a GitHub token
GITHUB = "gh" + "p_" + "F" * 36

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())   # the failures below are on purpose
logging.getLogger("parsica_chronicle.worker").propagate = False


class WorkerCase(unittest.TestCase):
    keys = {"ANTHROPIC_API_KEY": KEY_A, **BACKGROUND}

    def setUp(self):
        self.ctx = make_ctx(**self.keys)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        self.sid = open_session(self.ctx)
        self.transport = FakeTransport()
        self.worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05)

    def tearDown(self):
        self.worker.stop(timeout=2)

    def record(self, text, **args):
        reply = ok(self.ctx, "memory_record", session=self.sid, kind="fact", text=text, source="stated", **args)
        return record_id(reply)

    def drain(self):
        n = 0
        while self.worker.run_once():
            n += 1
        return n

    def job(self, target):
        return self.store.latest_job("enrich", target)


class EnrichTests(WorkerCase):
    def test_a_record_is_queued_and_enriched(self):
        self.record("Chronicle keeps its memory on one server", subject="chronicle")
        rid = self.record("The worker writes gist and keywords for each memory", tags=["r3"])
        self.assertEqual(self.job(f"record:{rid}")["state"], "queued")
        self.assertEqual(self.drain(), 2)

        job = self.job(f"record:{rid}")
        self.assertEqual((job["state"], job["input_tokens"], job["output_tokens"]), ("done", 800, 400))
        rec = self.store.get_record(rid)
        self.assertTrue(rec["gist"].startswith("The server fills search metadata"))
        self.assertIn("background jobs", rec["keywords"].split("\n"))
        self.assertEqual(len(rec["search_queries"].split("\n")), 3)
        self.assertEqual(rec["tags"], ["r3", "enrichment", "worker_pool", "background_jobs"])   # the writer's first
        self.assertEqual(rec["subject"], "chronicle")              # filled, and only from a subject in use
        meta = self.store.entry_for_enrich("record", rid)["enrichment"]
        self.assertEqual((meta["model"], meta["requested_model"], meta["effort"], meta["prompt_version"], meta["job"]),
                         ("claude-sonnet-5", "claude-sonnet-5", "low", enrich.PROMPT_VERSION, job["id"]))
        self.assertEqual(meta["added_tags"], ["enrichment", "worker_pool", "background_jobs"])
        self.assertEqual(meta["filled_subject"], "chronicle")

        # The keywords are in the index: a word only they carry finds the record.
        text = ok(self.ctx, "memory_search", session=self.sid, query="background")
        self.assertIn(rid, text)

        usage = self.store.usage_by_day(1)
        self.assertEqual([(u["model"], u["calls"], u["input_tokens"], u["output_tokens"]) for u in usage],
                         [("claude-sonnet-5", 2, 1600, 800)])
        self.assertAlmostEqual(usage[0]["cost_usd"], 0.0112, places=4)

    def test_a_journal_entry_is_enriched(self):
        ok(self.ctx, "journal_write", session=self.sid, kind="note", text="worker notes", subject="chronicle")
        entry = self.store.journal_entries(kinds=["note"], limit=1)[0]
        self.assertEqual(self.drain(), 1)
        enriched = self.store.entry_for_enrich("journal", entry["id"])
        self.assertTrue(enriched["enriched_at"])
        self.assertEqual(enriched["subject"], "chronicle")

    def test_the_writer_subject_is_kept(self):
        self.record("Chronicle keeps its memory on one server", subject="chronicle")
        rid = self.record("Storefront lens sets split into products", subject="storefront")
        self.drain()
        self.assertEqual(self.store.get_record(rid)["subject"], "storefront")
        self.assertIsNone(self.store.entry_for_enrich("record", rid)["enrichment"]["filled_subject"])

    def test_a_refusal_falls_back_and_both_calls_are_kept(self):
        self.transport.script["claude-sonnet-5"] = [refusal("claude-sonnet-5", "cyber")]
        rid = self.record("How the credential gate masks a JWT")
        self.drain()
        meta = self.store.entry_for_enrich("record", rid)["enrichment"]
        self.assertEqual((meta["model"], meta["requested_model"]), ("claude-haiku-5-5", "claude-sonnet-5"))
        usage = {u["model"]: u for u in self.store.usage_by_day(1)}
        self.assertEqual((usage["claude-sonnet-5"]["refused"], usage["claude-haiku-5-5"]["calls"]), (1, 1))

    def test_every_model_refusing_fails_once_and_is_listed(self):
        for model in self.ctx.config.models:
            self.transport.script[model] = [refusal(model, "cyber")]
        rid = self.record("A note about exploit mitigations")
        self.assertEqual(self.drain(), 1)                            # no retry
        job = self.job(f"record:{rid}")
        self.assertEqual(job["state"], "failed")
        self.assertIn("claude-sonnet-4-6 refused (cyber)", job["last_error"])
        self.assertEqual(self.store.failed_jobs()[0]["target"], f"record:{rid}")
        self.assertIsNone(self.store.get_record(rid)["enriched_at"])

    def test_a_transient_error_moves_down_the_chain(self):
        self.transport.script["claude-sonnet-5"] = [transient(529)]
        rid = self.record("Overloaded on the primary only")
        self.assertEqual(self.drain(), 1)
        self.assertEqual(self.store.entry_for_enrich("record", rid)["enrichment"]["model"], "claude-haiku-5-5")
        self.assertEqual(self.job(f"record:{rid}")["state"], "done")

    def test_a_spent_chain_retries_at_1_3_and_5_minutes_then_fails(self):
        """The worker's clock held still, so each wait measured from the attempt's start is the wait the worker set:
        exactly 60, 180 and 300 seconds, however long each attempt's model calls take on the machine."""
        held = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        self.worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05, clock=lambda: held)
        self.assertEqual((BACKOFF_SECONDS, MAX_ATTEMPTS), ((60, 180, 300), 4))
        for model in self.ctx.config.models:
            self.transport.script[model] = [transient(529) for _ in range(MAX_ATTEMPTS)]
        rid = self.record("Overloaded everywhere today")
        waits = []
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self.assertTrue(self.worker.run_once())
            job = self.job(f"record:{rid}")
            self.assertEqual(job["attempts"], attempt)
            if attempt < MAX_ATTEMPTS:
                self.assertEqual(job["state"], "queued")
                waits.append(round((parse_iso(job["run_after"]) - parse_iso(job["started_at"])).total_seconds()))
                self.assertFalse(self.worker.run_once())             # not due yet
                with self.store.connect() as conn:
                    conn.execute("UPDATE jobs SET run_after = NULL WHERE id = ?", (job["id"],))
        self.assertEqual(waits, [60, 180, 300])
        job = self.job(f"record:{rid}")
        self.assertEqual(job["state"], "failed")
        self.assertIn(f"gave up after {MAX_ATTEMPTS} attempts", job["last_error"])
        self.assertEqual(len(self.transport.calls), 3 * MAX_ATTEMPTS)  # each try walked the whole chain

    def test_already_current_entries_cost_nothing(self):
        rid = self.record("Enriched once is enough")
        self.drain()
        self.store.queue_job("enrich", f"record:{rid}")
        calls = len(self.transport.calls)
        self.assertEqual(self.drain(), 1)
        self.assertEqual(len(self.transport.calls), calls)

    def test_page_snapshots_are_not_enriched(self):
        rid = self.store.insert_record(kind="fact", text="old page text", text_norm="old page text", source="stated",
                                       system="page")
        self.store.queue_job("enrich", f"record:{rid}")
        self.assertEqual(self.drain(), 1)
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.job(f"record:{rid}")["state"], "done")

    def test_live_work_runs_before_the_backfill(self):
        first = self.store.insert_record(kind="fact", text="old import line", text_norm="old import line", source="stated")
        self.store.queue_job("enrich", f"record:{first}", priority=enrich.BACKFILL_PRIORITY)
        live = self.record("A record written just now")
        self.worker.run_once()
        self.assertEqual(self.job(f"record:{live}")["state"], "done")
        self.assertEqual(self.job(f"record:{first}")["state"], "queued")


class GateTests(WorkerCase):
    def assert_refused(self, field, label, output):
        self.transport.default = ok_reply("claude-sonnet-5", good_output(**output))
        rid = self.record("A record whose enrichment carries a credential")
        self.assertEqual(self.drain(), 1)
        job = self.job(f"record:{rid}")
        self.assertEqual(job["state"], "failed")
        self.assertIn(f"refused: the {field} field from claude-sonnet-5 contains what looks like {label}",
                      job["last_error"])
        for secret in (GITHUB, GITHUB.lower(), TOKEN):
            self.assertNotIn(secret, job["last_error"])
        rec = self.store.get_record(rid)
        self.assertIsNone(rec["enriched_at"])
        self.assertEqual(rec["gist"], "")

    def test_a_credential_in_keywords(self):
        self.assert_refused("keywords", "a GitHub token", {"keywords": ["fine", "key " + GITHUB]})

    def test_the_server_token_in_the_gist(self):
        self.assert_refused("gist", "a Chronicle token", {"gist": "Connect with " + TOKEN})

    def test_a_tag_is_checked_as_stored(self):
        self.assert_refused("tags", "a GitHub token", {"tags": ["fine", GITHUB_UPPER]})


class RedoTests(WorkerCase):
    def test_a_new_primary_redoes_and_replaces_the_enrichment(self):
        self.record("Chronicle keeps its memory on one server", subject="chronicle")
        rid = self.record("Bench each model in turn", tags=["r3"])
        self.drain()

        config = self.ctx.config.__class__(**{**self.ctx.config.__dict__, "model": "claude-haiku-5-5",
                                              "fallback_models": ()})
        worker = Worker(self.store, config, FakeTransport(default=ok_reply(
            "claude-haiku-5-5", good_output(tags=["benchmark", "r3"], subject="chronicle"))))
        result = enrich.queue_backfill(self.store, config.model)
        self.assertEqual(result["queued"], 2)
        while worker.run_once():
            pass

        rec = self.store.get_record(rid)
        self.assertEqual(rec["tags"], ["r3", "benchmark"])           # the first model's tags are gone, the writer's stay
        meta = self.store.entry_for_enrich("record", rid)["enrichment"]
        self.assertEqual((meta["model"], meta["requested_model"]), ("claude-haiku-5-5", "claude-haiku-5-5"))
        self.assertEqual(rec["subject"], "chronicle")
        with self.store.connect() as conn:
            tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertNotIn("enrichment_history", tables)               # a redo replaces; no history is kept


class KeyTests(WorkerCase):
    keys = {"ANTHROPIC_API_KEY": KEY_A, "ANTHROPIC_API_KEY_SECOND": KEY_B, **BACKGROUND}

    def test_a_rejected_key_is_skipped_and_named(self):
        self.transport.script["claude-sonnet-5"] = [key_error(401)]
        rid = self.record("Two keys, one revoked")
        self.drain()
        self.assertTrue(self.store.get_record(rid)["enriched_at"])
        self.assertEqual(self.worker.status()["keys"],
                         [{"label": "default", "state": "disabled", "reason": "401 invalid x-api-key"},
                          {"label": "second", "state": "ok"}])

    def test_every_key_rejected_stops_the_worker(self):
        self.transport.script["claude-sonnet-5"] = [key_error(401), key_error(403)]
        rid = self.record("Both keys revoked")
        self.worker.run_once()
        self.assertEqual(self.worker.status()["state"], "stopped")
        self.assertIn("every API key is disabled", self.worker.status()["reason"])
        self.assertEqual(self.job(f"record:{rid}")["state"], "queued")   # waits for a restart with good keys


class LifecycleTests(WorkerCase):
    def test_threads_drain_the_queue(self):
        self.worker.start()
        words = ["apple orchard harvest", "granite quarry blasting", "violin concerto premiere",
                 "glacier melt survey", "lighthouse keeper rota", "saffron spice market"]
        ids = [self.record(f"The {w} notes") for w in words]       # distinct, so fuzzy dedup keeps six records
        self.assertEqual(len(set(ids)), 6)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(self.job(f"record:{r}")["state"] != "done" for r in ids):
            time.sleep(0.05)
        self.assertEqual([self.job(f"record:{r}")["state"] for r in ids], ["done"] * 6)
        self.assertEqual(len(self.transport.calls), 6)                # each job taken once
        self.worker.stop()

    def test_running_jobs_go_back_to_the_queue_at_start(self):
        rid = self.store.insert_record(kind="fact", text="left running", text_norm="left running", source="stated")
        job_id = self.store.queue_job("enrich", f"record:{rid}")
        self.store.claim_job(["enrich"])
        self.assertEqual(self.store.get_job(job_id)["state"], "running")
        self.assertEqual(self.store.requeue_running(), 1)
        self.assertEqual(self.store.get_job(job_id)["state"], "queued")


class NoKeyTests(unittest.TestCase):
    def test_no_key_worker_off_jobs_queue_health_says_so(self):
        ctx = make_ctx(**BACKGROUND)
        app = create_app(ctx.config, ctx.store, FakeTransport())
        with TestClient(app) as client:
            sid = open_session(ctx)
            ok(ctx, "memory_record", session=sid, kind="fact", text="Waiting for a key", source="stated")
            health = client.get("/health", headers={"Authorization": f"Bearer {TOKEN}"}).json()
        self.assertEqual(health["worker"]["state"], "off")
        self.assertIn("no API key is configured", health["worker"]["reason"])
        self.assertEqual(health["worker"]["models"], ["claude-sonnet-5", "claude-haiku-5-5", "claude-sonnet-4-6"])
        self.assertEqual(health["jobs_by_kind"]["enrich"]["queued"], 1)
        self.assertEqual(health["enrichment"]["records"]["unenriched"], 1)
        self.assertEqual(health["failed_jobs"], [])
        self.assertEqual(health["usage"], [])
        self.assertNotIn(TOKEN, str(health))


if __name__ == "__main__":
    unittest.main()


class OutputTests(unittest.TestCase):
    def test_clean_output_cuts_to_the_ranges(self):
        data = good_output(tags=["Cost Tracking", "#deploy-ment", "cost_tracking"] + [f"t{n}" for n in range(20)],
                           keywords=[f"k{n}" for n in range(30)], search_queries=["a?", "b?", "c?", "d?"],
                           subject="Unknown-Project", gist="  one  line\nonly  ")
        clean = enrich.clean_output(data, ["chronicle"], "a memory that names no project")
        self.assertEqual(clean["tags"][:2], ["cost_tracking", "deploy_ment"])
        self.assertEqual(len(clean["tags"]), 10)
        self.assertEqual(len(clean["keywords"]), 15)
        self.assertEqual(clean["search_queries"], ["a?", "b?", "c?"])
        self.assertEqual(clean["subject"], "")                        # not in use, and the memory never names it
        self.assertEqual(clean["gist"], "one line only")

    def test_output_without_what_search_needs_is_unusable(self):
        for broken in ({"gist": ""}, {"keywords": []}, {"search_queries": []}):
            with self.subTest(broken=broken), self.assertRaises(enrich.InvalidOutput):
                enrich.clean_output(good_output(**broken), [])
        with self.assertRaises(enrich.InvalidOutput):
            enrich.clean_output(["not", "an", "object"], [])

    def test_the_prompt_names_the_subjects_and_cuts_long_text(self):
        entry = {"table": "journal", "kind": "handoff", "created_at": "2026-10-18T21:46:00Z", "subject": None,
                 "tags": ["r2"], "text": "x" * 9000}
        prompt = enrich.user_prompt(entry, ["storefront", "chronicle"])
        self.assertIn("Known subjects: storefront, chronicle", prompt)
        self.assertIn("Kind: handoff (journal entry)", prompt)
        self.assertIn("Tags given by the writer: r2", prompt)
        self.assertEqual(prompt.count("x"), enrich.MAX_INPUT_CHARS)


class SubjectTests(WorkerCase):
    def test_a_subject_in_use_or_named_by_the_memory(self):
        in_use = ["chronicle", "lantern-guard"]
        self.assertEqual(enrich.clean_output(good_output(subject="Lantern-Guard"), in_use, "")["subject"], "lantern-guard")
        named = enrich.clean_output(good_output(subject="Parsica Weave"), in_use, "Weave flipped public; Parsica owns it")
        self.assertEqual(named["subject"], "parsica-weave")           # a new subject the memory itself names
        invented = enrich.clean_output(good_output(subject="memory-platform"), in_use, "Weave flipped public")
        self.assertEqual(invented["subject"], "")                     # never invented

    def test_the_worker_fills_a_new_subject_the_memory_names(self):
        self.transport.default = ok_reply("claude-sonnet-5", good_output(subject="weave"))
        rid = self.record("Weave flipped public on July 23 under Apache 2.0")
        self.drain()
        self.assertEqual(self.store.get_record(rid)["subject"], "weave")
        self.assertEqual(self.store.entry_for_enrich("record", rid)["enrichment"]["filled_subject"], "weave")
