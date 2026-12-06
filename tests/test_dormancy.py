"""Strength and dormancy, off by default: a record's strength by what it is, its sightings and its uses, halving over
its half-life since it was last seen or used; below 0.1 it is dormant, left out of a search unless the filters ask for
it, still stored and in the viewer, and woken by a sighting or a use. Journal entries, pinned records and preferences
never are. Strength never scales a score.

Stores are temporary folders only.
"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from starlette.testclient import TestClient

from parsica_chronicle.app import create_app
from parsica_chronicle.engine import Filters
from parsica_chronicle.engine.ranker import DORMANT_BELOW, RankerEngine, is_dormant, strength
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import Store, iso

from helpers import TOKEN, make_config, make_ctx, ok, open_session

ALL = Filters()
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def ago(days: float) -> str:
    return iso(NOW - timedelta(days=days))


def row(days: float, **fields) -> dict:
    return {"kind": "fact", "source": "stated", "created_at": ago(days), **fields}


class StrengthTests(unittest.TestCase):
    def test_where_it_starts_and_what_adds_to_it(self):
        for fields, value in (({}, 1.0), ({"source": "verified"}, 1.0), ({"source": "inferred"}, 0.6),
                              ({"source": "inferred", "tags": ["auto"]}, 0.4),
                              ({"sighting_count": 3}, 1.2), ({"use_count": 1}, 1.2),
                              ({"source": "inferred", "sighting_count": 2, "use_count": 2}, 1.1),
                              ({"sighting_count": 9, "use_count": 9}, 1.5)):
            with self.subTest(fields=fields):
                self.assertAlmostEqual(strength(row(0, **fields), NOW)[0], value, places=9)

    def test_it_halves_over_the_half_life_since_last_seen_or_used(self):
        self.assertAlmostEqual(strength(row(365), NOW)[0], 0.5, places=9)
        self.assertAlmostEqual(strength(row(30, source="inferred", tags=["auto"]), NOW)[0], 0.2, places=9)
        self.assertAlmostEqual(strength(row(180, source="inferred"), NOW)[0], 0.15, places=9)
        seen = row(730, sighting_count=2, last_sighted=ago(365))                 # 1.1, halved once
        self.assertAlmostEqual(strength(seen, NOW)[0], 0.55, places=9)
        used = row(730, use_count=1, last_used=ago(0))                            # 1.2, not halved
        self.assertAlmostEqual(strength(used, NOW)[0], 1.2, places=9)

    def test_when_each_kind_falls_dormant_left_alone(self):
        auto = {"source": "inferred", "tags": ["auto"]}
        self.assertFalse(is_dormant("record", row(59, **auto), NOW))
        self.assertTrue(is_dormant("record", row(61, **auto), NOW))               # about two months
        self.assertFalse(is_dormant("record", row(230, source="inferred"), NOW))
        self.assertTrue(is_dormant("record", row(236, source="inferred"), NOW))   # about eight months
        self.assertFalse(is_dormant("record", row(1210), NOW))
        self.assertTrue(is_dormant("record", row(1215), NOW))                     # about three years and four months
        self.assertEqual(DORMANT_BELOW, 0.1)

    def test_journal_entries_turns_pinned_records_and_preferences_never_fall_dormant(self):
        self.assertEqual(strength(row(5000, pinned=1), NOW), (None, "pinned"))
        self.assertEqual(strength(row(5000, kind="preference"), NOW), (None, "a preference"))
        for table in ("journal", "turn"):
            self.assertFalse(is_dormant(table, row(5000), NOW))
        self.assertFalse(is_dormant("record", row(5000, pinned=1), NOW))


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")
        self.old_auto = self.record("The staging cache was flushed by the nightly job.", 120, source="inferred",
                                    tags=["auto"])
        self.fresh = self.record("The staging cache holds two gigabytes.", 3)
        self.entry, _ = self.store.insert_journal(kind="note", text="Staging cache notes, from a long time ago.",
                                                  created_at=ago(4000))

    def record(self, text, days, **fields):
        fields.setdefault("kind", "fact")
        fields.setdefault("source", "stated")
        return self.store.insert_record(text=text, text_norm=normalize(text), created_at=ago(days), **fields)

    def found(self, engine, filters=ALL):
        return {hit.id for hit in engine.search("staging cache", filters, 10)}

    def test_on_in_the_service_and_off_nothing_is_left_out(self):
        self.assertTrue(RankerEngine(self.store).dormancy)
        self.assertEqual(self.found(RankerEngine(self.store, now=NOW)), {self.fresh, self.entry})
        self.assertEqual(self.found(RankerEngine(self.store, dormancy=False)), {self.old_auto, self.fresh, self.entry})

    def test_on_a_dormant_record_is_left_out_unless_asked_for(self):
        engine = RankerEngine(self.store, dormancy=True, now=NOW)
        self.assertEqual(self.found(engine), {self.fresh, self.entry})           # an old journal entry stays in
        asked = engine.search("staging cache", Filters(include_dormant=True), 10, explain=True)
        why = {hit.id: hit.why for hit in asked}
        self.assertIn(self.old_auto, why)
        self.assertIn("dormant, strength 0.025", why[self.old_auto])
        self.assertIn("found because the search asked for dormant records too", why[self.old_auto])
        self.assertIsNotNone(self.store.get_record(self.old_auto))                # still stored

    def test_a_sighting_or_a_use_wakes_it(self):
        engine = RankerEngine(self.store, dormancy=True)                          # the clock's now
        self.assertNotIn(self.old_auto, self.found(engine))
        self.store.note_lookup(self.old_auto)
        self.assertIn(self.old_auto, self.found(engine))
        other = self.record("The staging cache was warmed before the demo.", 200, source="inferred", tags=["auto"])
        self.assertNotIn(other, self.found(engine))
        self.store.bump_sighting(other, how="exact", similarity=1.0, session="s-1", surface="code",
                                 source="inferred", text=None)
        self.assertIn(other, self.found(engine))

    def test_strength_never_scales_a_score(self):
        off = {hit.id: hit.score for hit in RankerEngine(self.store, now=NOW).search("staging cache", ALL, 10)}
        on = {hit.id: hit.score for hit in RankerEngine(self.store, dormancy=True, now=NOW).search(
            "staging cache", ALL, 10)}
        self.assertEqual(on, {key: score for key, score in off.items() if key != self.old_auto})


class ViewerTests(unittest.TestCase):
    def test_the_viewer_shows_strength_and_counts_what_dormancy_would_leave_out(self):
        config = make_config()
        store = Store(config.db_path)
        old = store.insert_record(kind="fact", text="The cache was flushed.", text_norm="the cache was flushed",
                                  source="inferred", tags=["auto"], created_at=iso(datetime.now(timezone.utc)
                                                                                   - timedelta(days=400)))
        pinned = store.insert_record(kind="fact", text="The cache owner is Dana.", text_norm="the cache owner is dana",
                                     source="stated", pinned=True)
        client = TestClient(create_app(config, store))
        auth = {"Authorization": "Bearer " + TOKEN}
        page = client.get(f"/store/entry/{old}", headers=auth).text
        self.assertIn("<dt>strength</dt><dd>strength 0.000", page)
        self.assertIn("(dormant below 0.1: left out of search until it is seen or used again)</span> "
                      "<strong>dormant</strong>", page)
        self.assertIn("<dt>strength</dt><dd>never dormant: pinned</dd>",
                      client.get(f"/store/entry/{pinned}", headers=auth).text)
        self.assertRegex(client.get("/store", headers=auth).text,
                         r'dormant: strength below 0\.1, so left out of search until seen or used again</td>'
                         r'<td class="n">1</td>')

    def test_the_viewers_search_finds_dormant_records_when_its_box_is_ticked(self):
        config = make_config()
        store = Store(config.db_path)
        old = store.insert_record(kind="fact", text="The cache was flushed.", text_norm="the cache was flushed",
                                  source="inferred", tags=["auto"], created_at=ago_now(400))
        client = TestClient(create_app(config, store))
        auth = {"Authorization": "Bearer " + TOKEN}
        plain = client.get("/store/search?q=cache+flushed", headers=auth).text
        ticked = client.get("/store/search?q=cache+flushed&dormant=1", headers=auth).text
        self.assertNotIn(old, plain)
        self.assertIn(old, ticked)
        self.assertIn("record: fact, inferred, auto, dormant", ticked)
        self.assertIn('name="dormant" value="1" checked', ticked)


def ago_now(days: float) -> str:
    return iso(datetime.now(timezone.utc) - timedelta(days=days))


class ToolTests(unittest.TestCase):
    """memory_search with the service's engine, where dormancy is on."""

    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)
        self.old = self.ctx.store.insert_record(kind="fact", text="The cache was flushed on the replica.",
                                                text_norm="the cache was flushed on the replica", source="inferred",
                                                tags=["auto"], created_at=ago_now(400))
        self.fresh = self.ctx.store.insert_record(kind="fact", text="The cache holds the session tokens.",
                                                  text_norm="the cache holds the session tokens", source="stated")

    def test_a_dormant_record_is_left_out_unless_the_search_asks_for_it(self):
        plain = ok(self.ctx, "memory_search", session=self.sid, query="cache replica")
        self.assertNotIn(self.old, plain)
        self.assertIn(self.fresh, plain)
        asked = ok(self.ctx, "memory_search", session=self.sid, query="cache replica", include_dormant=True)
        self.assertIn(self.old, asked)
        self.assertIn("dormant: left out of search since it went unused; asking for it by its id wakes it", asked)
        self.assertEqual(asked.count("dormant: left out of search"), 1)          # the fresh record is not dormant

    def test_asking_for_it_by_its_id_wakes_it(self):
        ok(self.ctx, "memory_search", session=self.sid, query=self.old)
        self.assertIn(self.old, ok(self.ctx, "memory_search", session=self.sid, query="cache replica"))


if __name__ == "__main__":
    unittest.main()
