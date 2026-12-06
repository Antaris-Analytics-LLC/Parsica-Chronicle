"""Recency, off by default: an entry keeps 75 to 100 percent of its score by its age, with a half-life by what it is;
pinned records, preferences and turns keep their whole score; ages count to a fixed now when the engine is given one;
explain says what age took.

Stores are temporary folders only.
"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from parsica_chronicle.engine import Filters
from parsica_chronicle.engine import ranker
from parsica_chronicle.engine.ranker import HALF_LIFE_DAYS, RECENCY_FLOOR, RankerEngine, half_life, recency
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import Store, iso

import helpers  # noqa: F401 (every folder a test makes goes when the test ends, as helpers.py has it)

ALL = Filters()
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def ago(days: float) -> str:
    return iso(NOW - timedelta(days=days))


class HalfLifeTests(unittest.TestCase):
    def test_what_an_entry_is_decides_its_half_life(self):
        cases = (
            ("journal", {"kind": "note"}, 30, "a journal entry"),
            ("record", {"kind": "fact", "source": "stated", "tags": ["auto"]}, 30, "auto"),
            ("record", {"kind": "fact", "source": "inferred"}, 90, "inferred"),
            ("record", {"kind": "fact", "source": "stated"}, 365, "stated"),
            ("record", {"kind": "decision", "source": "verified"}, 365, "verified"),
            ("record", {"kind": "fact", "source": "inferred", "pinned": 1}, None, "pinned"),
            ("record", {"kind": "preference", "source": "stated"}, None, "a preference"),
            ("turn", {}, None, "a conversation copy"),
        )
        for table, row, days, why in cases:
            with self.subTest(why=why):
                self.assertEqual(half_life(table, row), (days, why))
        self.assertEqual(HALF_LIFE_DAYS, {"journal": 30, "auto": 30, "inferred": 90, "stated": 365, "verified": 365})

    def test_the_factor_halves_its_distance_to_the_floor_every_half_life(self):
        row = {"kind": "fact", "source": "inferred"}
        for days, factor in ((0, 1.0), (90, 0.875), (180, 0.8125), (900, 0.75 + 0.25 / 1024)):
            with self.subTest(days=days):
                got, age, half, _why = recency("record", {**row, "created_at": ago(days)}, NOW)
                self.assertAlmostEqual(got, factor, places=9)
                self.assertAlmostEqual(age, days, places=6)
                self.assertEqual(half, 90)
        self.assertEqual(RECENCY_FLOOR, 0.75)
        self.assertEqual(recency("record", {**row, "created_at": iso(NOW + timedelta(days=3))}, NOW)[0], 1.0)
        self.assertEqual(recency("record", {**row, "pinned": 1, "created_at": ago(5000)}, NOW)[0], 1.0)


class EngineCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")

    def record(self, text, days, **fields):
        fields.setdefault("kind", "fact")
        fields.setdefault("source", "stated")
        return self.store.insert_record(text=text, text_norm=normalize(text), created_at=ago(days), **fields)

    def scores(self, engine, query, filters=ALL):
        return {hit.id: hit.score for hit in engine.search(query, filters, 20)}


class EngineTests(EngineCase):
    def test_on_in_the_service_and_off_age_moves_nothing(self):
        old = self.record("The staging deploy reads its key from the vault.", 700)
        new = self.record("The staging deploy reads its key from the vault store.", 1)
        self.assertTrue(RankerEngine(self.store).recency)
        off = self.scores(RankerEngine(self.store, recency=False, now=NOW), "staging deploy key vault")
        on = self.scores(RankerEngine(self.store, now=NOW), "staging deploy key vault")
        self.assertAlmostEqual(on[old], off[old] * recency("record", self.store.get_record(old), NOW)[0], places=9)
        self.assertLess(on[old] / off[old], on[new] / off[new])          # the old one kept less of its score

    def test_on_an_old_entry_can_fall_below_a_newer_one_that_scored_a_little_less(self):
        old = self.record("Backup backup restore: the nightly backup runs at two.", 1500, source="inferred")
        new = self.record("Backup restore: the nightly backup runs at four.", 2, source="inferred")
        # Dormancy is held off: an inferred record unused for 1,500 days is dormant, and this is about its score.
        off = [hit.id for hit in RankerEngine(self.store, recency=False, dormancy=False).search("backup", ALL, 5)]
        on = [hit.id for hit in RankerEngine(self.store, dormancy=False, now=NOW).search("backup", ALL, 5)]
        self.assertEqual(off, [old, new])
        self.assertEqual(on, [new, old])

    def test_pinned_records_preferences_and_turns_keep_their_whole_score(self):
        pinned = self.record("The release checklist lives in the wiki.", 2000, pinned=True)
        liked = self.record("Release notes in plain words.", 2000, kind="preference")
        self.store.insert_turn("s-1", 1, "Where is the release checklist?", "In the wiki.", created_at=ago(2000))
        with_turns = Filters(include_turns=True)
        off = self.scores(RankerEngine(self.store), "release checklist notes", with_turns)
        on = self.scores(RankerEngine(self.store, recency=True, now=NOW), "release checklist notes", with_turns)
        self.assertEqual(on, off)
        self.assertTrue({pinned, liked} <= set(on))
        self.assertTrue(any(key.startswith("s-1#") for key in on))

    def test_a_fixed_now_makes_a_search_repeat_whatever_the_clock_says(self):
        self.record("The quarterly audit is due in March.", 200)
        later = NOW + timedelta(days=400)
        with mock.patch.object(ranker, "utcnow", return_value=later):
            fixed = self.scores(RankerEngine(self.store, recency=True, now=NOW), "quarterly audit")
            clock = self.scores(RankerEngine(self.store, recency=True), "quarterly audit")
        with mock.patch.object(ranker, "utcnow", return_value=NOW):
            now = self.scores(RankerEngine(self.store, recency=True), "quarterly audit")
        self.assertEqual(fixed, now)
        self.assertNotEqual(clock, now)                                   # without one, the clock's time counts

    def test_explain_says_what_age_took_or_that_it_took_nothing(self):
        old = self.record("The quarterly audit is due in March.", 365)
        pinned = self.record("The quarterly audit owner is Dana.", 365, pinned=True)
        hits = {hit.id: hit.why for hit in RankerEngine(self.store, recency=True, now=NOW).search(
            "quarterly audit", ALL, 5, explain=True)}
        self.assertIn("x0.875 for its age, 365 days at a half-life of 365 days (stated)", hits[old])
        self.assertIn("keeps its whole score at any age (pinned)", hits[pinned])
        off = {hit.id: hit.why for hit in RankerEngine(self.store, recency=False).search("quarterly audit", ALL, 5,
                                                                                         explain=True)}
        self.assertNotIn("for its age", off[old])


if __name__ == "__main__":
    unittest.main()
