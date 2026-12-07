"""Every entry gets its project where one is known: a record written with no subject takes its session's, as a
journal entry does, and when a store opens, an entry written before its session had a subject is given it. An
entry whose session has none keeps none: no name is made up. Stores are temporary folders only."""

import logging
import re
import tempfile
import unittest

from parsica_chronicle.engine import Filters
from parsica_chronicle.engine.ranker import RankerEngine
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import Store

from helpers import make_ctx, ok, open_session, record_id

logging.getLogger("parsica_chronicle.store").addHandler(logging.NullHandler())


def rec(store: Store, text: str, **fields) -> str:
    return store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated", **fields)


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()

    def test_a_record_with_no_subject_takes_its_sessions(self):
        sid = re.search(r"Session (s_[a-z0-9]+)", ok(self.ctx, "memory_open", subject="storefront")).group(1)
        reply = ok(self.ctx, "memory_record", session=sid, kind="fact", source="stated", text="The cart totals in cents")
        self.assertIn("subject storefront", reply)
        self.assertEqual(self.ctx.store.get_record(record_id(reply))["subject"], "storefront")

    def test_a_subject_given_is_kept(self):
        sid = re.search(r"Session (s_[a-z0-9]+)", ok(self.ctx, "memory_open", subject="storefront")).group(1)
        reply = ok(self.ctx, "memory_record", session=sid, kind="fact", source="stated", text="Billing retries twice",
                   subject="Billing-API")
        self.assertEqual(self.ctx.store.get_record(record_id(reply))["subject"], "billing-api")

    def test_a_session_with_no_subject_gives_none(self):
        sid = open_session(self.ctx)
        reply = ok(self.ctx, "memory_record", session=sid, kind="fact", source="stated", text="Plain words, always")
        self.assertNotIn("subject", reply.split("\n")[0])
        self.assertIsNone(self.ctx.store.get_record(record_id(reply))["subject"])


class OpenTests(unittest.TestCase):
    def setUp(self):
        self.path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(self.path)
        self.named = store.mint_session("code")["id"]
        self.unnamed = store.mint_session("chat")["id"]
        self.early_record = rec(store, "The cart totals in cents", session=self.named)
        self.early_entry, _stamp = store.insert_journal(kind="checkpoint", text="Done: the cart math", session=self.named)
        self.own = rec(store, "Billing retries twice", session=self.named, subject="billing-api")
        self.loose = rec(store, "Plain words, always", session=self.unnamed)
        self.orphan = rec(store, "A record with no session at all")
        store.set_session_subject(self.named, "storefront")         # the session is given a subject later

    def test_an_entry_written_before_its_session_had_a_subject_is_given_it_when_the_store_opens(self):
        with self.assertLogs("parsica_chronicle.store", level="INFO") as logged:
            store = Store(self.path)
        self.assertIn("projects filled from their sessions on 2 entries", "\n".join(logged.output))
        self.assertEqual(store.get_record(self.early_record)["subject"], "storefront")
        self.assertEqual(store.get_journal(self.early_entry)["subject"], "storefront")

    def test_nothing_else_is_filled_and_nothing_is_made_up(self):
        store = Store(self.path)
        self.assertEqual(store.get_record(self.own)["subject"], "billing-api")        # the writer's own stays
        self.assertIsNone(store.get_record(self.loose)["subject"])                    # its session has none
        self.assertIsNone(store.get_record(self.orphan)["subject"])                   # it has no session
        for table in ("records", "journal"):
            with store.connect() as conn:
                self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE subject = 'general'").fetchone()[0], 0)

    def test_a_second_open_fills_nothing(self):
        Store(self.path)
        store = Store(self.path)
        with store.connect() as conn:
            self.assertEqual(store._fill_projects(conn), 0)

    def test_search_finds_a_filled_entry_by_its_project_at_once(self):
        store = Store(self.path)
        engine = RankerEngine(store)
        engine.warm()
        hits = engine.search("cart totals", Filters(subject="storefront"), 10)
        self.assertIn(self.early_record, [hit.id for hit in hits])
        hits = engine.search("storefront", Filters(), 10)                  # the subject is a ranked field too
        self.assertIn(self.early_record, [hit.id for hit in hits])


if __name__ == "__main__":
    unittest.main()
