"""Link order, on by default and so in the service: an updated entry ranks right below the entry that updates it, as a
superseded record does, and of a challenged pair the one that ranked lower sits right below the other. A writer's
supersedes comes first; an undone link moves nothing; no other kind of link moves a hit; a link never lifts an entry
that scored nothing; explain says which link moved a hit.

Stores are temporary folders only.
"""

import tempfile
import unittest

from parsica_chronicle.engine import Filters
from parsica_chronicle.engine.ranker import RankerEngine
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import Store

import helpers  # noqa: F401 (every folder a test makes goes when the test ends, as helpers.py has it)

ALL = Filters()


def new_store() -> Store:
    return Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")


def rec(store: Store, text: str, **fields) -> str:
    fields.setdefault("kind", "fact")
    fields.setdefault("source", "stated")
    return store.insert_record(text=text, text_norm=normalize(text), **fields)


def ids(hits) -> list[str]:
    return [hit.id for hit in hits]


def link(store: Store, kind: str, from_id: str, to_id: str) -> dict:
    made, _what = store.add_link(kind=kind, from_id=from_id, to_id=to_id, proposed_by="rule", source="inferred")
    return made


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.store = new_store()
        self.old = rec(self.store, "the hostname is example.com, hostname hostname")
        self.other = rec(self.store, "hostname notes for the cluster")
        self.new = rec(self.store, "the hostname is chronicle.example.com, set by the deploy script last week")
        link(self.store, "updates", self.new, self.old)

    def test_on_in_the_service_and_off_a_link_moves_nothing(self):
        self.assertTrue(RankerEngine(self.store).link_order)
        self.assertEqual(ids(RankerEngine(self.store).search("hostname", ALL, 10)), [self.new, self.old, self.other])
        off = RankerEngine(self.store, link_order=False)
        self.assertEqual(ids(off.search("hostname", ALL, 10)), [self.old, self.other, self.new])

    def test_on_the_updated_entry_sits_right_below_its_update_where_the_better_one_ranked(self):
        hits = RankerEngine(self.store, link_order=True).search("hostname", ALL, 10, explain=True)
        self.assertEqual(ids(hits), [self.new, self.old, self.other])
        self.assertIn(f"updated by {self.new}, so it sits right below it", hits[1].why)

    def test_a_chain_of_updates_reads_newest_first(self):
        newest = rec(self.store, "the hostname is now chronicle.internal, moved for the private network")
        link(self.store, "updates", newest, self.new)
        order = ids(RankerEngine(self.store, link_order=True).search("hostname", ALL, 10))
        self.assertEqual(order[:3], [newest, self.new, self.old])

    def test_an_entry_two_others_update_sits_below_the_newest_link(self):
        later = rec(self.store, "the hostname is chronicle.example.net, for the staging copy of the service")
        link(self.store, "updates", later, self.old)
        hits = RankerEngine(self.store, link_order=True).search("hostname", ALL, 10, explain=True)
        order = ids(hits)
        self.assertEqual(order[order.index(self.old) - 1], later)
        self.assertIn(f"updated by {later}, so it sits right below it", hits[order.index(self.old)].why)

    def test_an_undone_link_moves_nothing(self):
        [made] = [l for l in self.store.links_for(self.old) if l["kind"] == "updates"]
        self.store.reverse_link(made["id"], by="writer")
        self.assertEqual(ids(RankerEngine(self.store, link_order=True).search("hostname", ALL, 10)),
                         [self.old, self.other, self.new])

    def test_a_writers_supersedes_comes_before_a_link(self):
        replacement = rec(self.store, "the hostname is example.org, after the rename", supersedes=self.old)
        hits = RankerEngine(self.store, link_order=True).search("hostname", ALL, 10, explain=True)
        order = ids(hits)
        self.assertEqual(order[order.index(self.old) - 1], replacement)          # below its replacement, not the link
        self.assertIn(f"superseded by {replacement}", hits[order.index(self.old)].why)

    def test_an_update_the_query_did_not_find_is_not_pulled_in(self):
        store = new_store()
        old = rec(store, "the hostname is example.com")
        new = rec(store, "moved to chronicle.example.com")
        link(store, "updates", new, old)
        self.assertEqual(ids(RankerEngine(store, link_order=True).search("hostname", ALL, 10)), [old])


class ChallengeTests(unittest.TestCase):
    def test_a_challenged_pair_sits_together_where_the_better_one_ranked(self):
        store = new_store()
        passed = rec(store, "the restore test passed, restore restore restore")
        notes = [rec(store, f"restore notes, part {n}, for the drill") for n in range(3)]
        failed = rec(store, "the restore test did not pass on the replica after the disk change last month")
        link(store, "challenges", failed, passed)
        off = ids(RankerEngine(store, link_order=False).search("restore", ALL, 10))
        self.assertEqual((off[0], off[-1]), (passed, failed))
        hits = RankerEngine(store, link_order=True).search("restore", ALL, 10, explain=True)
        self.assertEqual(ids(hits)[:2], [passed, failed])
        self.assertIn(f"challenges {passed}, so the two sit together", hits[1].why)
        self.assertEqual(set(ids(hits)[2:]), set(notes))

    def test_the_challenger_can_be_the_one_above(self):
        store = new_store()
        claim = rec(store, "the cache is warm after a deploy, as the docs say")
        doubt = rec(store, "the cache is not warm after a deploy: cache cache cache misses")
        rec(store, "cache sizing notes for the deploy, written for the next quarter's planning")
        link(store, "challenges", doubt, claim)
        hits = RankerEngine(store, link_order=True).search("cache", ALL, 10, explain=True)
        self.assertEqual(ids(hits)[:2], [doubt, claim])
        self.assertIn(f"challenged by {doubt}, so the two sit together", hits[1].why)

    def test_journal_entries_can_be_a_challenged_pair(self):
        store = new_store()
        first, _ = store.insert_journal(kind="note", text="The deploy freeze holds until Friday, freeze freeze.")
        store.insert_journal(kind="note", text="Freeze calendar for the quarter, with the holidays marked.")
        second, _ = store.insert_journal(kind="note", text="The freeze was lifted on Wednesday after the fix landed.")
        store.add_link(kind="challenges", from_id=second, to_id=first, proposed_by="writer", source="stated")
        self.assertEqual(ids(RankerEngine(store, link_order=True).search("freeze", ALL, 10))[:2], [first, second])


class OtherKindTests(unittest.TestCase):
    def test_on_no_other_kind_of_link_moves_a_hit(self):
        # UpdateTests' three entries. An update from the newest to the oldest puts the newest first, and a challenge
        # between the two would put them together; a support, a summary and a related link move nothing.
        store = new_store()
        old = rec(store, "the hostname is example.com, hostname hostname")
        other = rec(store, "hostname notes for the cluster")
        new = rec(store, "the hostname is chronicle.example.com, set by the deploy script last week")
        for kind in ("supports", "summarizes", "related"):
            link(store, kind, new, old)
        hits = RankerEngine(store, link_order=True).search("hostname", ALL, 10, explain=True)
        self.assertEqual(ids(hits), [old, other, new])
        self.assertEqual([hit.why for hit in hits if "sits right below it" in hit.why or "sit together" in hit.why],
                         [])


class UnscoredTests(unittest.TestCase):
    def test_a_link_does_not_lift_an_entry_that_scored_nothing(self):
        store = new_store()
        old = rec(store, "the launch is in march", surface="import", tags=["willow revival", "import"],
                  subject="willow revival")
        new = rec(store, "willow revival moved to april")
        other = rec(store, "budget notes for the willow revival team, drafted in the spring planning meeting")
        link(store, "updates", new, old)
        self.assertEqual(ids(RankerEngine(store, link_order=True).search("willow revival", ALL, 10)),
                         [new, other, old])


if __name__ == "__main__":
    unittest.main()
