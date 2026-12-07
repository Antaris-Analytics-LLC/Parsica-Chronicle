"""Uses: a use of a record is a later entry naming its id, or a session asking for it by its id. It is a counter and a
last-used time on the record, nothing more: no search is logged. A store from before uses counts them once, from the
entries it holds. Uses change nothing about how search ranks.

Stores are temporary folders only.
"""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from starlette.testclient import TestClient

from parsica_chronicle.app import create_app
from parsica_chronicle.engine import Filters
from parsica_chronicle.engine.ranker import RankerEngine
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import SCHEMA_VERSION, Store, iso

from helpers import TOKEN, make_config, make_ctx, ok, open_session, record_id, rewind

ALL = Filters()
START = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)


def at(minutes: int) -> str:
    return iso(START + timedelta(minutes=minutes))


class UseCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")
        self.cap = self.record("The retry cap is 10.", 0)
        self.host = self.record("The hostname is chronicle.example.com.", 1)

    def record(self, text, minutes, **fields):
        fields.setdefault("kind", "fact")
        fields.setdefault("source", "stated")
        return self.store.insert_record(text=text, text_norm=normalize(text), created_at=at(minutes), **fields)

    def uses(self, record_id):
        found = self.store.get_record(record_id)
        return found["use_count"], found["last_used"]


class WriteTests(UseCase):
    def test_a_later_record_naming_an_id_is_a_use_of_it(self):
        self.record(f"The cap in {self.cap} was raised once already.", 10)
        self.assertEqual(self.uses(self.cap), (1, at(10)))
        self.assertEqual(self.uses(self.host), (0, None))

    def test_a_journal_entry_naming_ids_uses_each_once(self):
        self.store.insert_journal(kind="note", text=f"See {self.cap}, {self.host} and {self.cap} again.",
                                  created_at=at(20))
        self.assertEqual(self.uses(self.cap), (1, at(20)))
        self.assertEqual(self.uses(self.host), (1, at(20)))
        self.store.insert_journal(kind="checkpoint", text=f"Done: {self.cap}.", created_at=at(30))
        self.assertEqual(self.uses(self.cap), (2, at(30)))

    def test_what_is_not_a_use(self):
        self.record("A record naming r_0000000000, which is not in the store.", 5)
        own = self.store.insert_record(kind="fact", text="r_0123456789 names itself.", source="stated",
                                       text_norm="r_0123456789 names itself", record_id="r_0123456789",
                                       created_at=at(6))
        self.assertEqual(self.uses(own), (0, None))                       # its own id
        self.record(f"Imported from before: {self.host}.", -30)
        self.assertEqual(self.uses(self.host), (0, None))                 # written before the record it names
        self.assertEqual(self.uses(self.cap), (0, None))

    def test_the_background_works_records_count_their_uses_too(self):
        text = f"The cap in {self.cap} is checked nightly."
        self.store.write_ingest([{"kind": "fact", "text": text, "text_norm": normalize(text), "source": "inferred",
                                  "tags": ["auto"], "created_at": at(40)}], [])
        self.assertEqual(self.uses(self.cap), (1, at(40)))

    def test_the_last_use_never_moves_back(self):
        self.record(f"Late: {self.cap}.", 50)
        self.record(f"Imported, earlier than that: {self.cap}.", 45)
        self.assertEqual(self.uses(self.cap), (2, at(50)))


class LookupTests(unittest.TestCase):
    def test_a_session_asking_for_a_record_by_its_id_is_a_use(self):
        ctx = make_ctx(surface="code")
        session = open_session(ctx)
        rid = record_id(ok(ctx, "memory_record", session=session, kind="fact", source="stated",
                           text="The deploy reads its key from the environment file."))
        entry, _stamp = ctx.store.insert_journal(kind="note", text="A note.")
        ok(ctx, "memory_search", session=session, query=rid)
        used = ctx.store.get_record(rid)
        self.assertEqual(used["use_count"], 1)
        self.assertIsNotNone(used["last_used"])
        ok(ctx, "memory_search", session=session, query="deploy environment key")     # words are no use
        ok(ctx, "memory_search", session=session, query=entry)                         # nor is a journal id
        ok(ctx, "memory_search", session=session, query="r_0000000000")                # nor an id not stored
        self.assertEqual(ctx.store.get_record(rid)["use_count"], 1)


class UpgradeTests(unittest.TestCase):
    def test_a_schema_8_store_counts_the_uses_it_already_holds(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(path)
        first = store.insert_record(kind="fact", text="The retry cap is 10.", text_norm="the retry cap is 10",
                                    source="stated", created_at=at(0))
        store.insert_record(kind="fact", text=f"Raised from {first} once.", text_norm=f"raised from {first} once",
                            source="stated", created_at=at(5))
        store.insert_journal(kind="note", text=f"See {first}.", created_at=at(9))
        rewind(path, 8)
        upgraded = Store(path)
        self.assertEqual(upgraded.meta_get("schema_version"), str(SCHEMA_VERSION))
        self.assertEqual(SCHEMA_VERSION, 26)
        found = upgraded.get_record(first)
        self.assertEqual((found["use_count"], found["last_used"]), (2, at(9)))
        Store(path)                                                       # opening again counts nothing twice
        self.assertEqual(Store(path).get_record(first)["use_count"], 2)


class ShowTests(UseCase):
    def test_the_entry_page_shows_the_uses(self):
        config = make_config()
        store = Store(config.db_path)
        rid = store.insert_record(kind="fact", text="The retry cap is 10.", text_norm="the retry cap is 10",
                                  source="stated", created_at=at(0))
        client = TestClient(create_app(config, store))
        auth = {"Authorization": "Bearer " + TOKEN}
        self.assertIn("never: no later entry names it", client.get(f"/store/entry/{rid}", headers=auth).text)
        store.insert_journal(kind="note", text=f"See {rid}.", created_at=at(3))
        page = client.get(f"/store/entry/{rid}", headers=auth).text
        self.assertIn("<dt>used</dt><dd>1 time, last 2026-01-05 09:03 UTC</dd>", page)

    def test_uses_change_nothing_about_what_search_returns(self):
        for n in range(5):
            self.record(f"Note {n} on the retry cap and the hostname.", 100 + n)

        def searched():
            return [(hit.id, round(hit.score, 9)) for hit in RankerEngine(self.store).search("retry cap hostname",
                                                                                            ALL, 10)]

        before = searched()
        for _ in range(3):                         # uses alone, so the store's words and counts stay as they were
            self.store.note_lookup(self.cap)
            self.store.note_lookup(self.host)
        self.assertEqual(self.uses(self.cap)[0], 3)
        self.assertEqual(searched(), before)


if __name__ == "__main__":
    unittest.main()
