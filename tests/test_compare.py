"""enrich --compare, --check and --backfill. The compare reads the store and writes files; it never writes the store."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from parsica_chronicle import compare, enrich
from parsica_chronicle.__main__ import main
from parsica_chronicle.config import ApiKey

from fakes import KEY_A, FakeTransport, good_output, ok_reply, refusal
from helpers import BACKGROUND, make_ctx, ok, open_session

GITHUB = "gh" + "p_" + "F" * 36
MODELS = ["claude-sonnet-5", "claude-haiku-5-5"]


def pool():
    entries = []
    for n, (subject, text) in enumerate([
        ("storefront", "Lens sets split into one product per lens"),
        ("storefront", "Master Primes are sixteen lenses"),
        ("storefront", "Booking Agent suggests kits"),
        ("lantern-guard", "The guard blocks a pipe into node"),
        ("lantern-guard", "Guard phase 3 is the decision log"),
        ("chronicle", "The ranker re-scores FTS5 candidates with BM25"),
        ("chronicle", "Hooks post turns to the server"),
        ("willow-method", "Ablation showed layer 4 hurt recall@5"),
        (None, "Lunch moved to Thursday"),
        ("brand", "The house palette is gold and ink"),
    ]):
        entries.append({"table": "record", "id": f"r_{n:010d}", "kind": "fact", "subject": subject, "tags": [],
                        "text": text, "created_at": "2026-10-18"})
    return entries


class SampleTests(unittest.TestCase):
    def test_spread_quota_named_subjects_and_seed(self):
        picked = compare.sample(pool(), 6, seed=3, subjects=["brand"])
        self.assertEqual(len(picked), 6)
        self.assertEqual(len({p["id"] for p in picked}), 6)
        self.assertIn("brand", {p["subject"] for p in picked})
        sensitive = [p for p in picked if compare.SECURITY_OR_ML.search(p["text"])]
        self.assertGreaterEqual(len(sensitive), 2)                 # a quarter of six, rounded up
        self.assertGreaterEqual(len({p["subject"] for p in picked}), 4)
        self.assertEqual(compare.sample(pool(), 6, seed=3, subjects=["brand"]), picked)
        self.assertNotEqual([p["id"] for p in compare.sample(pool(), 6, seed=4)], [p["id"] for p in picked])

    def test_subjects_of_one_size_are_taken_in_the_order_of_their_names(self):
        """A bigger subject is taken first, and subjects with as many entries each are taken in the order of their
        names, whatever the seed: the seed shuffles the entries, not the order the subjects are taken in."""
        names = ["dogwood", "cedar", "birch", "aspen"] * 2 + ["elm"] * 3
        entries = [{"table": "record", "id": f"r_{n:010d}", "subject": name, "text": f"A note on the {name} trail"}
                   for n, name in enumerate(names)]
        for seed in range(1, 21):
            picked = compare.sample(entries, 3, seed=seed)
            self.assertEqual([p["subject"] for p in picked], ["elm", "aspen", "birch"], f"seed {seed}")

    def test_product_models_are_not_machine_learning(self):
        self.assertIsNone(compare.SECURITY_OR_ML.search("Model codes for the camera products; Booking Agent"))
        self.assertTrue(compare.SECURITY_OR_ML.search("the ranker and its benchmark"))
        self.assertTrue(compare.SECURITY_OR_ML.search("credential gate"))


class CompareTests(unittest.TestCase):
    def test_side_by_side_files(self):
        entries = compare.sample(pool(), 4, seed=1)
        transport = FakeTransport({"claude-sonnet-5": [refusal("claude-sonnet-5", "cyber")]},
                                  default=ok_reply("claude-haiku-5-5", good_output(keywords=["k1", "leak " + GITHUB])))
        report = compare.run_compare(entries, MODELS, transport=transport, keys=[ApiKey("default", KEY_A)],
                                     effort="low", known_subjects=["chronicle"], concurrency=2)
        self.assertEqual(len(transport.calls), 8)
        totals = report["totals"]
        self.assertEqual((totals["claude-sonnet-5"]["refused"], totals["claude-sonnet-5"]["refusal_categories"]),
                         (1, {"cyber": 1}))
        self.assertEqual(totals["claude-haiku-5-5"]["ok"], 4)
        self.assertEqual(totals["claude-haiku-5-5"]["cost_usd"], round(4 * 0.00028, 4))

        out = tempfile.mkdtemp(prefix="chronicle-test-")
        md_path, json_path = compare.write_report(report, out, "20261019T000000Z", "2026-10-19 00:00 UTC")
        text = md_path.read_text(encoding="utf-8")
        self.assertIn("| claude-sonnet-5 | 4 | 3 | 1 | 0 |", text)
        self.assertIn("Refusals by category: claude-sonnet-5 cyber x1.", text)
        self.assertIn("| gist |", text)
        self.assertIn("[credential removed: GitHub token]", text)
        self.assertNotIn(GITHUB, text)
        self.assertNotIn(GITHUB, json_path.read_text(encoding="utf-8"))
        self.assertNotIn(KEY_A, json_path.read_text(encoding="utf-8"))
        self.assertEqual(len(json.loads(json_path.read_text(encoding="utf-8"))["entries"]), 4)

    def test_the_compare_never_writes_the_store(self):
        ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A)
        sid = open_session(ctx)
        ok(ctx, "memory_record", session=sid, kind="fact", text="The guard blocks a pipe", source="stated")
        before = ctx.store.stats()["counts"], ctx.store.job_counts(), ctx.store.usage_by_day(1)
        entries = compare.sample(ctx.store.enrich_pool(), 3)
        compare.run_compare(entries, MODELS, transport=FakeTransport(), keys=ctx.config.api_keys, effort="low",
                            known_subjects=ctx.store.known_subjects())
        self.assertEqual((ctx.store.stats()["counts"], ctx.store.job_counts(), ctx.store.usage_by_day(1)), before)
        self.assertEqual(ctx.store.enrichment_backlog("claude-sonnet-5", enrich.PROMPT_VERSION)["records"]["enriched"], 0)

    def test_check(self):
        transport = FakeTransport({"claude-haiku-5-5": [refusal("claude-haiku-5-5", "bio")]})
        rows = compare.run_check(MODELS + ["claude-sonnet-4-6"], transport=transport,
                                 keys=[ApiKey("default", KEY_A)], effort="low")
        self.assertEqual([(r["model"], r["outcome"]) for r in rows],
                         [("claude-sonnet-5", "ok"), ("claude-haiku-5-5", "refused"), ("claude-sonnet-4-6", "ok")])
        self.assertIn(compare.CHECK_TEXT, transport.calls[0]["user"])


class BackfillTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        self.sid = open_session(self.ctx)

    def test_unenriched_and_stale_entries_are_queued_behind_live_work(self):
        r1 = self.store.insert_record(kind="fact", text="never enriched", text_norm="never enriched", source="stated")
        r2 = self.store.insert_record(kind="fact", text="enriched by another model", text_norm="x2", source="stated")
        r3 = self.store.insert_record(kind="fact", text="current", text_norm="x3", source="stated")
        r4 = self.store.insert_record(kind="fact", text="old prompt", text_norm="x4", source="stated")
        r5 = self.store.insert_record(kind="fact", text="a page", text_norm="x5", source="stated", system="page")
        r6 = self.store.insert_record(kind="fact", text="failed before", text_norm="x6", source="stated")
        fields = dict(gist="g", keywords="k", search_queries="q", tags=[], subject=None)
        self.store.write_enrichment("record", r2, enrichment={"requested_model": "claude-haiku-5-5",
                                                             "prompt_version": enrich.PROMPT_VERSION}, **fields)
        self.store.write_enrichment("record", r3, enrichment={"requested_model": "claude-sonnet-5",
                                                             "prompt_version": enrich.PROMPT_VERSION}, **fields)
        self.store.write_enrichment("record", r4, enrichment={"requested_model": "claude-sonnet-5",
                                                             "prompt_version": "enrich-0"}, **fields)
        failed = self.store.queue_job("enrich", f"record:{r6}")
        self.store.fail_job(failed, "every model failed")

        dry = enrich.queue_backfill(self.store, "claude-sonnet-5", dry_run=True)
        self.assertEqual((dry["entries"], dry["queued"]), (3, 0))
        self.assertEqual(self.store.jobs(state="queued"), [])

        done = enrich.queue_backfill(self.store, "claude-sonnet-5")
        self.assertEqual((done["entries"], done["queued"], done["already_queued"]), (3, 3, 0))
        queued = {j["target"]: j["priority"] for j in self.store.jobs(state="queued")}
        self.assertEqual(queued, {f"record:{r}": enrich.BACKFILL_PRIORITY for r in (r1, r2, r4)})
        self.assertNotIn(f"record:{r5}", queued)

        again = enrich.queue_backfill(self.store, "claude-sonnet-5", include_failed=True)
        self.assertEqual((again["entries"], again["queued"], again["already_queued"]), (4, 1, 3))

    def test_estimate_uses_calls_on_record(self):
        guess = enrich.estimate(self.store, "claude-haiku-5-5", 1000)
        self.assertEqual((guess["per_call_tokens"], guess["dollars"]), ([900, 600], 0.39))
        for calls in range(1, 4):
            self.store.record_call(purpose="enrich", model="claude-haiku-5-5", outcome="ok",
                                   input_tokens=1000, output_tokens=400)
            if calls == 1:           # a count of one in the singular
                self.assertEqual(enrich.estimate(self.store, "claude-haiku-5-5", 1000)["from"], "1 call on record")
        seen = enrich.estimate(self.store, "claude-haiku-5-5", 1000)
        self.assertEqual((seen["per_call_tokens"], seen["dollars"], seen["from"]), ([1000, 400], 0.3,
                                                                                    "3 calls on record"))
        self.assertIsNone(enrich.estimate(self.store, "claude-unknown-9", 10)["dollars"])

    def test_the_command(self):
        ok(self.ctx, "memory_record", session=self.sid, kind="fact", text="queued by the tool", source="stated")
        env = {"CHRONICLE_STORE_PATH": str(self.ctx.config.store_path), **BACKGROUND}
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["enrich", "--backfill", "--dry-run"]), 0)
        self.assertIn("1 entry needs enrichment with claude-sonnet-5", out.getvalue())
        self.assertIn("about $", out.getvalue())
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["enrich", "--backfill"]), 0)
        self.assertIn("queued 0; 1 was already queued.\n", out.getvalue())   # the tool's live job is already there
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["stats"]), 0)
        stats = json.loads(out.getvalue())
        self.assertEqual(stats["jobs_by_kind"]["enrich"]["queued"], 1)
        self.assertEqual(stats["usage"], [])

    def test_compare_and_check_need_a_key(self):
        env = {"CHRONICLE_STORE_PATH": str(self.ctx.config.store_path), **BACKGROUND}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(main(["enrich", "--check"]), 2)
        self.assertIn("no API key is configured", err.getvalue())


if __name__ == "__main__":
    unittest.main()
