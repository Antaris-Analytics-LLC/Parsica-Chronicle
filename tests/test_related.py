"""Related links, for browsing: a record is linked to the three earlier records of its project that share 60 to 85
percent of its words, the most alike first, proposed by rule and marked inferred. Search's own list of a hit's links
leaves them out, and no ranking reads them; the store viewer shows them.

Stores are temporary folders only.
"""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone

from starlette.testclient import TestClient

from parsica_chronicle import linkrules
from parsica_chronicle.__main__ import main
from parsica_chronicle.app import create_app
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import Store, iso

from helpers import TOKEN, make_config, make_ctx, ok, open_session, record_id

START = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)
OLD = "The nightly backup job copies the store to the bucket."


class RelatedCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")
        self.minutes = 0

    def record(self, text, subject="chronicle", **fields):
        self.minutes += 1
        fields.setdefault("kind", "fact")
        fields.setdefault("source", "stated")
        return self.store.insert_record(text=text, text_norm=normalize(text), subject=subject,
                                        created_at=iso(START + timedelta(minutes=self.minutes)), **fields)

    def related(self, record_id):
        return [(link["other"], link["basis"]) for link in self.store.links_for(record_id)
                if link["kind"] == "related" and not link["reversed_at"]]


class ProposeTests(RelatedCase):
    def test_a_record_sharing_60_to_85_percent_of_the_words_is_related(self):
        old = self.record(OLD)
        new = self.record("The nightly backup job copies the journal to the bucket.")
        [link] = linkrules.propose(self.store, new)
        self.assertEqual((link["kind"], link["from_id"], link["to_id"], link["proposed_by"], link["source"]),
                         ("related", new, old, "rule", "inferred"))
        self.assertEqual(link["basis"], "71% of the words shared, for browsing")

    def test_at_60_percent_exactly_it_is_related(self):
        old = self.record(OLD)
        new = self.record("The nightly backup job copies the whole store to the cold bucket in the east region.")
        self.assertEqual([(link["kind"], link["to_id"], link["basis"]) for link in linkrules.propose(self.store, new)],
                         [("related", old, "60% of the words shared, for browsing")])          # 6 words of 10

    def test_at_85_percent_it_is_the_same_thing_not_related(self):
        things = "the main store, journal, pages, settings, keys, logs, indexes, reports"
        older = self.record(f"The nightly backup job copies {things} and images to the cold bucket in 10 minutes.")
        newer = self.record(f"The nightly backup job copies {things}, images, notes, drafts and maps to the cold "
                            "bucket in 12 minutes.")                                           # 17 words of 20
        self.assertEqual([(link["kind"], link["to_id"]) for link in linkrules.propose(self.store, newer)],
                         [("updates", older)])

    def test_outside_the_band_nothing_is_related(self):
        self.record(OLD)
        for text in ("The nightly backup job copies the journal and the pages to the cold bucket.",    # 56%
                     "The weekly report job copies the journal to the bucket.",                         # 33%
                     "The nightly backup job copies the store to the bucket on Fridays."):              # 86%
            with self.subTest(text=text):
                self.assertEqual([l["kind"] for l in linkrules.propose(self.store, self.record(text))], [])

    def test_three_at_most_the_most_alike_first(self):
        journal = self.record("The nightly backup job copies the journal to the bucket.")                 # 71%
        both = self.record("The nightly backup job copies the store and the journal to the cold bucket.")  # 75%
        pages = self.record("The nightly backup job copies the pages to the bucket.")                     # 71%
        moves = self.record("The nightly backup job moves the store to the cold bucket.")                 # 62%
        new = self.record(OLD)
        added = linkrules.propose(self.store, new)
        self.assertEqual([link["to_id"] for link in added], [both, pages, journal])     # equal shares: newer first
        self.assertEqual(added[0]["basis"], "75% of the words shared, for browsing")
        self.assertNotIn(moves, [other for other, _basis in self.related(new)])

    def test_a_record_its_writer_said_it_supersedes_is_not_related_either(self):
        old = self.record(OLD)
        new = self.record("The nightly backup job copies the journal to the bucket.", supersedes=old)
        self.assertEqual(linkrules.propose(self.store, new), [])

    def test_only_records_of_the_same_project(self):
        self.record(OLD, subject="storefront")
        new = self.record("The nightly backup job copies the journal to the bucket.")
        self.assertEqual(linkrules.propose(self.store, new), [])

    def test_an_undone_related_link_is_not_proposed_again(self):
        self.record(OLD)
        new = self.record("The nightly backup job copies the journal to the bucket.")
        [link] = linkrules.propose(self.store, new)
        self.store.reverse_link(link["id"], by="writer", basis="not related")
        self.assertEqual(linkrules.propose(self.store, new), [])
        self.assertEqual(linkrules.backfill(self.store)["related"], 0)


class ShowTests(unittest.TestCase):
    def test_the_reply_names_them_search_leaves_them_out_and_the_viewer_shows_them(self):
        config = make_config()
        ctx = make_ctx(path=str(config.db_path.parent))
        session = open_session(ctx)
        old = record_id(ok(ctx, "memory_record", session=session, kind="fact", source="stated", text=OLD,
                           subject="chronicle"))
        reply = ok(ctx, "memory_record", session=session, kind="fact", source="stated",
                   text="The nightly backup job copies the journal to the bucket.", subject="chronicle")
        new = record_id(reply)
        self.assertIn(f"\nrelated, for browsing: {old} (proposed by rule, inferred)", reply)
        self.assertNotIn(f"{new} related {old}", reply)                     # one line, not a line per link
        found = ok(ctx, "memory_search", session=session, query="nightly backup job bucket")
        self.assertIn(new, found)
        self.assertNotIn("links:", found)
        client = TestClient(create_app(config, ctx.store))
        signed_in = {"Authorization": "Bearer " + TOKEN}
        page = client.get(f"/store/entry/{new}", headers=signed_in).text
        self.assertRegex(page, rf'this entry is related to <a href="[^"]+/store/entry/{old}">')
        searched = client.get("/store/search?q=nightly+backup+job+bucket", headers=signed_in).text
        self.assertIn(new, searched)
        self.assertNotIn("links:", searched)


class BackfillTests(RelatedCase):
    def test_the_backfill_counts_and_proposes_them_once(self):
        self.record(OLD)
        self.record("The nightly backup job copies the journal to the bucket.")
        self.record("The nightly backup job copies the pages to the bucket.")
        self.assertEqual(linkrules.backfill(self.store, dry_run=True),
                         {"records": 3, "updates": 0, "challenges": 0, "related": 3})
        self.assertEqual(linkrules.backfill(self.store), {"records": 3, "updates": 0, "challenges": 0, "related": 3})
        self.assertEqual(linkrules.backfill(self.store), {"records": 3, "updates": 0, "challenges": 0, "related": 0})

    def test_the_command_counts_them(self):
        self.record(OLD)
        self.record("The nightly backup job copies the journal to the bucket.")
        with redirect_stdout(io.StringIO()) as out:
            code = main(["links", "backfill", "--store", str(self.store.db_path.parent), "--dry-run"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), "Would propose 0 updates, 0 challenges and 1 related links among 2 records. "
                                         "Nothing was written.\n")

    def test_a_related_link_the_other_way_round_is_the_same_link(self):
        old = self.record(OLD)
        new = self.record("The nightly backup job copies the journal to the bucket.")
        self.store.add_link(kind="related", from_id=old, to_id=new, proposed_by="writer", source="stated",
                            basis="the same backup job")
        nothing = {"records": 2, "updates": 0, "challenges": 0, "related": 0}
        self.assertEqual(linkrules.backfill(self.store, dry_run=True), nothing)
        self.assertEqual(linkrules.backfill(self.store), nothing)
        self.assertEqual(self.related(new), [(old, "the same backup job")])


if __name__ == "__main__":
    unittest.main()
