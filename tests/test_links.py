"""Links between entries (schema 8): one table for updates, challenges, related, supports and summarizes; who
proposed each link, how sure, why and when; at most one live link of a kind between two entries; undoing a link
keeps it on record; a rule or the model never proposes an undone link again; and with link order off, links change
nothing about what search returns or why (link order, on in the service, is test_link_order.py).

Stores are temporary folders only.
"""

import sqlite3
import tempfile
import unittest

from parsica_chronicle.engine import Filters
from parsica_chronicle.engine.ranker import RankerEngine
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import LINK_BASIS_MAX, LINK_KINDS, SCHEMA_VERSION, Store, StoreError, parse_iso

from helpers import rewind

ALL = Filters()
NO_LINKS = {"live": {kind: 0 for kind in LINK_KINDS}, "undone": 0}


def new_path() -> str:
    return tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"


class LinkCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(new_path())
        self.sid = self.store.mint_session("code")["id"]
        self.old = self.record("The nightly backup runs at two in the morning.")
        self.new = self.record("The nightly backup runs at four in the morning.")
        self.other = self.record("The store lives in one SQLite file on the server.")
        self.entry, _stamp = self.store.insert_journal(kind="checkpoint", text="Done: the nightly backup check.",
                                                       subject="chronicle", session=self.sid, surface="code")

    def record(self, text, **fields):
        fields.setdefault("kind", "fact")
        fields.setdefault("source", "stated")
        return self.store.insert_record(text=text, text_norm=normalize(text), subject="chronicle", session=self.sid,
                                        surface="code", **fields)

    def link(self, kind="updates", from_id=None, to_id=None, proposed_by="rule", source="inferred", **fields):
        return self.store.add_link(kind=kind, from_id=from_id or self.new, to_id=to_id or self.old,
                                   proposed_by=proposed_by, source=source, **fields)

    def rows(self) -> int:
        return self.store.stats()["counts"]["links"]


class AddTests(LinkCase):
    def test_a_link_keeps_who_proposed_it_how_sure_why_and_when(self):
        link, what = self.link(basis="the same words, one figure changed: two to four", session=self.sid,
                               surface="code")
        self.assertEqual(what, "added")
        self.assertRegex(link["id"], r"^l_[0-9a-f]{10}$")
        self.assertEqual((link["kind"], link["from_id"], link["to_id"], link["proposed_by"], link["source"]),
                         ("updates", self.new, self.old, "rule", "inferred"))
        self.assertEqual(link["basis"], "the same words, one figure changed: two to four")
        self.assertEqual((link["session"], link["surface"]), (self.sid, "code"))
        self.assertIsNotNone(parse_iso(link["created_at"]))
        for field in ("reversed_at", "reversed_by", "confirmed_at", "confirmed_by"):
            self.assertIsNone(link[field])
        self.assertEqual(self.store.get_link(link["id"]), link)
        self.assertIsNone(self.store.get_link("l_0000000000"))

    def test_every_kind_can_join_records_and_journal_entries(self):
        for kind in LINK_KINDS:
            with self.subTest(kind=kind):
                _link, what = self.link(kind=kind, from_id=self.entry, to_id=self.other, proposed_by="writer",
                                        source="stated")
                self.assertEqual(what, "added")
        self.assertEqual(self.store.link_counts(), {"live": {kind: 1 for kind in LINK_KINDS}, "undone": 0})

    def test_the_same_live_link_is_kept_once(self):
        first, _ = self.link()
        again, what = self.link(proposed_by="writer", source="stated", basis="said again")
        self.assertEqual((what, again["id"]), ("exists", first["id"]))
        self.assertEqual((again["proposed_by"], again["basis"]), ("rule", ""))          # the first stands as it was
        _turned, what = self.link(from_id=self.old, to_id=self.new)
        self.assertEqual(what, "added")                     # the other way round is another claim
        _other_kind, what = self.link(kind="challenges")
        self.assertEqual(what, "added")                     # and so is another kind between the same two
        self.assertEqual(self.rows(), 3)

    def test_related_is_the_same_link_either_way_round(self):
        first, _ = self.link(kind="related")
        again, what = self.link(kind="related", from_id=self.old, to_id=self.new)
        self.assertEqual((what, again["id"]), ("exists", first["id"]))
        self.assertEqual(self.rows(), 1)

    def test_a_link_the_store_cannot_keep_is_refused_and_nothing_is_written(self):
        cases = {
            "an unknown kind": dict(kind="replaces"),
            "an unknown hand": dict(proposed_by="someone"),
            "an unknown source": dict(source="guessed"),
            "an entry linked to itself": dict(to_id=self.new),
            "an entry not in the store": dict(to_id="r_0000000000"),
            "a journal entry not in the store": dict(from_id="j_0000000000"),
            "a reason too long": dict(basis="x" * (LINK_BASIS_MAX + 1)),
        }
        for name, fields in cases.items():
            with self.subTest(name), self.assertRaises(StoreError):
                self.link(**fields)
        self.assertEqual(self.rows(), 0)
        _link, what = self.link(basis="x" * LINK_BASIS_MAX)
        self.assertEqual(what, "added")                     # the longest reason allowed is taken

    def test_the_store_itself_refuses_a_second_live_link_and_a_link_to_itself(self):
        self.link()
        insert = ("INSERT INTO links (id, kind, from_id, to_id, proposed_by, source, created_at)"
                  " VALUES (?, 'updates', ?, ?, 'writer', 'stated', '2026-11-24T00:00:00.000000Z')")
        for link_id, pair in (("l_1111111111", (self.new, self.old)), ("l_2222222222", (self.new, self.new))):
            with self.subTest(pair=pair), self.store.connect() as conn, self.assertRaises(sqlite3.IntegrityError):
                conn.execute(insert, (link_id, *pair))
        self.assertEqual(self.rows(), 1)


class UndoTests(LinkCase):
    def test_undoing_marks_the_link_and_keeps_it(self):
        link, _ = self.link(basis="one figure changed")
        undone = self.store.reverse_link(link["id"], by="writer", session=self.sid, basis="the backup did not move")
        self.assertEqual((undone["reversed_by"], undone["reversed_session"], undone["reversed_basis"]),
                         ("writer", self.sid, "the backup did not move"))
        self.assertIsNotNone(parse_iso(undone["reversed_at"]))
        kept = ("id", "kind", "from_id", "to_id", "proposed_by", "source", "basis", "session", "created_at")
        self.assertEqual({k: undone[k] for k in kept}, {k: link[k] for k in kept})      # the claim itself is as it was
        self.assertEqual(self.rows(), 1)
        self.assertEqual(self.store.link_counts(), {**NO_LINKS, "undone": 1})

    def test_a_link_undone_already_not_there_or_undone_by_no_one_known_is_refused(self):
        link, _ = self.link()
        with self.assertRaises(StoreError):
            self.store.reverse_link(link["id"], by="nobody")
        with self.assertRaises(StoreError):
            self.store.reverse_link(link["id"], by="writer", basis="x" * (LINK_BASIS_MAX + 1))
        self.assertIsNone(self.store.get_link(link["id"])["reversed_at"])                # neither changed it
        first = self.store.reverse_link(link["id"], by="model")
        with self.assertRaises(StoreError):
            self.store.reverse_link(link["id"], by="writer")
        self.assertEqual(self.store.get_link(link["id"]), first)                         # the first undo stands
        with self.assertRaises(StoreError):
            self.store.reverse_link("l_0000000000", by="writer")

    def test_a_rule_or_the_model_never_proposes_an_undone_link_again_but_a_writer_may(self):
        link, _ = self.link()
        self.store.reverse_link(link["id"], by="writer", basis="wrong")
        for hand in ("rule", "model"):
            with self.subTest(hand=hand):
                again, what = self.link(proposed_by=hand)
                self.assertEqual((what, again["id"]), ("undone before", link["id"]))
        self.assertEqual(self.rows(), 1)
        made, what = self.link(proposed_by="writer", source="stated")
        self.assertEqual(what, "added")
        self.assertNotEqual(made["id"], link["id"])
        self.assertEqual(self.rows(), 2)                    # both kept: the undone one and the new one
        self.assertEqual(self.store.link_counts()["live"]["updates"], 1)
        again, what = self.link(proposed_by="rule")
        self.assertEqual((what, again["id"]), ("exists", made["id"]))

    def test_related_undone_either_way_round_is_not_proposed_again(self):
        link, _ = self.link(kind="related")
        self.store.reverse_link(link["id"], by="writer")
        again, what = self.link(kind="related", from_id=self.old, to_id=self.new, proposed_by="rule")
        self.assertEqual((what, again["id"]), ("undone before", link["id"]))


class ReadTests(LinkCase):
    def test_an_entrys_links_both_ways_the_live_ones_first(self):
        updates, _ = self.link()
        challenge, _ = self.link(kind="challenges", from_id=self.other, to_id=self.new, proposed_by="writer",
                                 source="stated")
        summary, _ = self.link(kind="summarizes", from_id=self.entry, to_id=self.new, proposed_by="model")
        self.store.reverse_link(summary["id"], by="writer")
        found = self.store.links_for(self.new)
        self.assertEqual([link["id"] for link in found], [challenge["id"], updates["id"], summary["id"]])
        self.assertEqual([(link["direction"], link["other"]) for link in found],
                         [("to", self.other), ("from", self.old), ("to", self.entry)])
        self.assertEqual([(link["direction"], link["other"]) for link in self.store.links_for(self.old)],
                         [("to", self.new)])
        self.assertEqual([(link["direction"], link["other"]) for link in self.store.links_for(self.entry)],
                         [("from", self.new)])
        self.assertEqual(self.store.links_for("r_0000000000"), [])

    def test_the_counts_name_every_kind(self):
        self.assertEqual(self.store.link_counts(), NO_LINKS)
        self.link()
        self.link(kind="supports", from_id=self.other, to_id=self.old, proposed_by="writer", source="stated")
        self.assertEqual(self.store.link_counts(), {"live": {**NO_LINKS["live"], "updates": 1, "supports": 1},
                                                    "undone": 0})
        self.assertEqual(self.store.overview()["links"], self.store.link_counts())


class SchemaTests(unittest.TestCase):
    def test_a_new_store_has_the_links_table(self):
        store = Store(new_path())
        self.assertEqual(SCHEMA_VERSION, 26)
        self.assertEqual(store.stats()["schema_version"], 26)
        self.assertEqual(store.link_counts(), NO_LINKS)

    def test_a_schema_7_store_moves_up_keeps_everything_and_gets_the_table(self):
        path = new_path()
        store = Store(path)
        text = "The nightly backup runs at two in the morning."
        record = store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated")
        entry, _stamp = store.insert_journal(kind="note", text="A note from before links.")
        rewind(path, 7)
        reopened = Store(path)
        self.assertEqual(reopened.meta_get("schema_version"), str(SCHEMA_VERSION))
        self.assertEqual(reopened.get_record(record)["text"], text)
        self.assertEqual(reopened.get_journal(entry)["text"], "A note from before links.")
        with reopened.connect() as conn:
            indexes = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'links'")}
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertTrue({"links_from", "links_to", "links_live"} <= indexes)
        _link, what = reopened.add_link(kind="related", from_id=entry, to_id=record, proposed_by="writer",
                                        source="stated")
        self.assertEqual(what, "added")


class SearchTests(LinkCase):
    def test_with_link_order_off_links_change_nothing_about_what_search_returns_or_why(self):
        # Link order (test_link_order.py), on in the service, is the one rule that reads links. Recency is held off
        # so the two searches, a moment apart, score alike.
        queries = ("nightly backup", "backup in the morning", "sqlite file on the server", "backup check")

        def searched():
            engine = RankerEngine(self.store, link_order=False, recency=False)
            return {query: [(hit.id, round(hit.score, 9), hit.why) for hit in engine.search(query, ALL, 10, explain=True)]
                    for query in queries}

        before = searched()
        self.assertTrue(all(before.values()))               # every query finds something, so the comparison counts
        self.link(basis="one figure changed")
        self.link(kind="challenges", from_id=self.other, to_id=self.new, proposed_by="writer", source="stated")
        self.link(kind="summarizes", from_id=self.entry, to_id=self.old, proposed_by="model")
        related, _ = self.link(kind="related", from_id=self.other, to_id=self.old)
        self.store.reverse_link(related["id"], by="writer")
        self.assertEqual(searched(), before)


if __name__ == "__main__":
    unittest.main()
