"""dedup --report: the close pairs within a subject below the duplicate bar, their bands and counts, the labeled
sample, the files, and a store that does not change. A temporary store, a fake transport, no network."""

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from parsica_chronicle import dedup
from parsica_chronicle.__main__ import main
from parsica_chronicle.gates import jaccard, normalize, words
from parsica_chronicle.worker import chain_links

from fakes import KEY_A, FakeTransport, key_error, ok_reply
from helpers import BACKGROUND, make_config, make_ctx, temp_store_path

A1 = "The staging site runs on one virtual machine behind one static address with Caddy ending TLS"
A2 = A1 + " and the service on port 8000"            # a figure more: two facts to the duplicate check, close here
A3 = "The staging site moved to a virtual machine this spring, behind Caddy"
B1 = A1 + " for the gateway"


class DedupCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        self.a1 = self.write(A1, subject="a", source="stated", created_at="2026-10-18T10:00:00.000000Z")
        self.a2 = self.write(A2, subject="a", source="inferred", created_at="2026-10-20T10:00:00.000000Z")
        self.a3 = self.write(A3, subject="a", created_at="2026-10-21T10:00:00.000000Z")
        self.b1 = self.write(B1, subject="b", created_at="2026-10-19T10:00:00.000000Z")

    def write(self, text, **fields):
        fields.setdefault("source", "stated")
        return self.store.insert_record(kind="fact", text=text, text_norm=normalize(text), **fields)

    def first_link(self, transport, **env):
        config = make_config(str(self.ctx.config.store_path), **BACKGROUND, **env)
        return chain_links(config, transport)[:1]


class PairTests(DedupCase):
    def test_pairs_within_a_subject_between_the_floor_and_the_bar(self):
        found = dedup.pairs(self.store)
        self.assertEqual([(p["a"]["id"], p["b"]["id"], p["band"], p["subject"]) for p in found],
                         [(self.a1, self.a2, "0.70 to 0.85", "a")])
        self.assertAlmostEqual(found[0]["jaccard"], round(jaccard(words(A1), words(A2)), 4))
        self.assertLess(jaccard(words(A1), words(A3)), 0.5)                 # below the floor: not a pair
        self.assertGreater(jaccard(words(A1), words(B1)), 0.85)             # above the bar, and another subject
        self.assertEqual(len(dedup.pairs(self.store, floor=0.3)), 3)        # a lower floor takes A3's two pairs in

    def test_superseded_records_and_page_snapshots_are_left_out(self):
        self.write("Zanzibar is the codename of the backup unit", subject="a", supersedes=self.a2)
        self.store.insert_record(kind="reference", text=A1, text_norm="page:x:1", source="inferred", system="page",
                                 subject="a", tags=["page"])
        found = dedup.pairs(self.store)
        self.assertEqual([(p["a"]["id"], p["b"]["id"]) for p in found], [])      # a2 is superseded now

    def test_counts_and_the_sample(self):
        found = dedup.pairs(self.store, floor=0.3)
        c = dedup.counts(found, len(self.store.records_for_dedup()))
        self.assertEqual((c["records"], c["pairs"]), (4, 3))
        self.assertEqual(c["by_band"], {"0.30 to 0.85": 2, "0.70 to 0.85": 1})      # below the bands: the floor's own
        self.assertEqual(c["by_subject"], {"a": {"0.30 to 0.85": 2, "0.70 to 0.85": 1}})
        self.assertEqual(c["by_kinds"], {"fact + fact": 3})
        self.assertEqual(c["by_sources"], {"inferred + stated": 2, "stated + stated": 1})
        self.assertEqual(len(dedup.sample(found, 1)), 1)
        self.assertEqual({p["band"] for p in dedup.sample(found, 2)}, {"0.30 to 0.85", "0.70 to 0.85"})  # both bands
        self.assertEqual(len(dedup.sample(found, 10)), 3)
        self.assertEqual(dedup.sample(found, 2, seed=7), dedup.sample(found, 2, seed=7))      # the same seed


class ReportTests(DedupCase):
    def test_the_report_labels_the_sample_and_writes_two_files_without_touching_the_store(self):
        before = self.store.stats()
        transport = FakeTransport(default=lambda model, user: ok_reply(model, {"label": "update",
                                                                              "reason": "B adds the port"}))
        data = dedup.report(self.store, links=self.first_link(transport, ANTHROPIC_API_KEY=KEY_A))
        self.assertEqual(data["counts"]["pairs"], 1)
        [item] = data["sample"]
        self.assertEqual((item["label"], item["reason"], item["a"]["id"], item["b"]["id"]),
                         ("update", "B adds the port", self.a1, self.a2))
        self.assertEqual((data["model"], data["note"], data["prompt_version"]), ("claude-sonnet-5", None, "dedup-label-1"))
        self.assertEqual(data["sample_by_label"], {"update": 1})
        self.assertEqual(data["sample_by_band_and_label"], {"0.70 to 0.85": {"update": 1}})
        self.assertEqual(data["tokens"], [800, 400])
        [call] = transport.calls                                             # one model, one call a pair
        self.assertIn("Subject: a\nA (fact, 2026-10-18, stated): " + A1, call["user"])
        self.assertEqual((call["model"], call["system"]), ("claude-sonnet-5", dedup.LABEL_SYSTEM))
        out = tempfile.mkdtemp(prefix="chronicle-test-")
        md_path, json_path = dedup.write_report(data, out, "20261105T000000Z", "2026-11-05 00:00 UTC")
        text = md_path.read_text(encoding="utf-8")
        for needle in ("# Duplicates report", "## By band", "| 0.70 to 0.85 | 1 |", "## The labeled sample",
                       "1 pairs labeled by claude-sonnet-5, prompt dedup-label-1: update 1", "### 1. update · 0.",
                       "- B adds the port", "## Every pair"):
            self.assertIn(needle, text)
        self.assertNotIn(chr(0x2014), text)
        self.assertEqual(json.loads(json_path.read_text(encoding="utf-8"))["counts"]["pairs"], 1)
        self.assertEqual(self.store.stats(), before)                         # nothing written, no job queued

    def test_with_the_background_work_off_or_no_key_the_sample_goes_unlabeled(self):
        data = dedup.report(self.store)
        self.assertEqual(data["note"], dedup.BACKGROUND_OFF)
        self.assertEqual((data["sample"][0]["label"], data["model"]), ("unlabeled", None))
        transport = FakeTransport(default=lambda model, user: ok_reply(model, {"label": "repeat", "reason": "x"}))
        data = dedup.report(self.store, links=self.first_link(transport))
        self.assertEqual(data["note"], dedup.NO_KEY)
        self.assertEqual(transport.calls, [])

    def test_a_key_that_fails_leaves_every_pair_in_the_sample_unlabeled(self):
        transport = FakeTransport(default=lambda model, user: key_error())
        data = dedup.report(self.store, floor=0.3, links=self.first_link(transport, ANTHROPIC_API_KEY=KEY_A))
        self.assertEqual([item["label"] for item in data["sample"]], ["unlabeled"] * 3)
        self.assertEqual(len(transport.calls), 1)                            # the key went, so no more calls

    def test_the_command(self):
        out = tempfile.mkdtemp(prefix="chronicle-test-")
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ):
            os.environ.pop("CHRONICLE_PROVIDER", None)
            with redirect_stdout(stdout), redirect_stderr(stderr):
                code = main(["dedup", "--report", "--out", out, "--store", str(self.ctx.config.store_path)])
                bad = main(["dedup", "--report", "--floor", "1.5", "--store", str(self.ctx.config.store_path)])
                missing = main(["dedup", "--report", "--store", temp_store_path()])
        self.assertEqual(code, 0)
        self.assertIn("4 records; 1 close pairs within a subject at or above 0.50 and below 0.85: 0.70 to 0.85 1",
                      stdout.getvalue())
        self.assertIn("Sample of 1: " + dedup.BACKGROUND_OFF, stdout.getvalue())
        self.assertIn("To read: ", stdout.getvalue())
        self.assertTrue(any(name.startswith("dedup-") and name.endswith(".md") for name in os.listdir(out)))
        self.assertEqual((bad, missing), (2, 2))
        self.assertIn("--floor is a share between 0 and 1", stderr.getvalue())
        self.assertIn("no store at", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
