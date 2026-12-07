import sqlite3
import unittest

from parsica_chronicle.gates import normalize
from parsica_chronicle.store import SCHEMA_VERSION, Store, StoreError, parse_iso

from helpers import make_config


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.store = Store(self.config.db_path)

    def write(self, text, **kw):
        kw.setdefault("kind", "fact")
        kw.setdefault("source", "stated")
        return self.store.insert_record(text=text, text_norm=normalize(text), **kw)

    def test_schema_is_idempotent_and_versioned(self):
        Store(self.config.db_path)
        Store(self.config.db_path)
        self.assertEqual(self.store.meta_get("schema_version"), str(SCHEMA_VERSION))

    def test_newer_schema_is_refused(self):
        self.store.meta_set("schema_version", str(SCHEMA_VERSION + 1))
        with self.assertRaises(StoreError):
            Store(self.config.db_path)

    def test_record_round_trip(self):
        rid = self.write("Caddy ends TLS", subject="chronicle", tags=["deploy", "tls"], refs=["deploy/Caddyfile"])
        rec = self.store.get_record(rid)
        self.assertEqual(rec["text"], "Caddy ends TLS")
        self.assertEqual(rec["tags"], ["deploy", "tls"])
        self.assertEqual(rec["refs"], ["deploy/Caddyfile"])
        self.assertIsNone(rec["superseded_by"])
        self.assertIsNotNone(parse_iso(rec["created_at"]))

    def test_unknown_kind_or_source_is_refused(self):
        with self.assertRaises(StoreError):
            self.write("x", kind="memory")
        with self.assertRaises(StoreError):
            self.write("x", source="guessed")

    def test_supersedes_must_exist_and_demotes(self):
        with self.assertRaises(StoreError):
            self.write("new", supersedes="r_0000000000")
        old = self.write("the host is example.com")
        new = self.write("the host is chronicle.example.com", supersedes=old)
        self.assertEqual(self.store.get_record(old)["superseded_by"], new)
        recent_ids = [r["id"] for r in self.store.records_recent(limit=10)]
        self.assertIn(new, recent_ids)
        self.assertNotIn(old, recent_ids)

    def test_exact_text_is_unique(self):
        self.write("one line")
        with self.assertRaises(sqlite3.IntegrityError):
            self.write("One line.")

    def test_pinned_first_and_page_snapshots_hidden(self):
        plain = self.write("plain record")
        pinned = self.write("pinned record", pinned=True)
        self.assertEqual([r["id"] for r in self.store.pinned_records()], [pinned])
        session = self.store.mint_session("chat")
        # A page snapshot from before layout 15 retired the working page (a record with system = 'page'): history,
        # hidden here.
        snap = self.store.insert_record(kind="reference", text="first page", text_norm=f"page:{session['id']}:x",
                                        source="inferred", tags=["page", session["id"]], session=session["id"],
                                        system="page")
        recent_ids = [r["id"] for r in self.store.records_recent(limit=10)]
        self.assertNotIn(snap, recent_ids)
        self.assertIn(plain, recent_ids)
        with self.store.connect() as conn:                       # the pages table stays, as history
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0], 0)
        self.assertEqual(self.store.get_record(snap)["system"], "page")

    def test_sessions_are_minted_and_marked_read(self):
        session = self.store.mint_session("code")
        self.assertTrue(session["id"].startswith("s_"))
        self.assertEqual(len(session["id"]), 6)
        self.assertIsNone(self.store.get_session(session["id"])["last_read_at"])
        self.store.mark_session_read(session["id"])
        self.assertIsNotNone(self.store.get_session(session["id"])["last_read_at"])
        self.assertIsNone(self.store.get_session("s_none"))

    def test_journal_reads(self):
        a = self.store.mint_session("chat")["id"]
        b = self.store.mint_session("code")["id"]
        self.store.insert_journal(kind="checkpoint", text="cp one", session=a, surface="chat")
        self.store.insert_journal(kind="handoff", text="hand one", session=a, surface="chat")
        self.store.insert_journal(kind="note", text="for b", for_=b, session=a, surface="chat")
        self.store.insert_journal(kind="note", text="for code", for_="code", session=a, surface="chat")
        self.store.insert_journal(kind="note", text="for chat", for_="chat", session=a, surface="chat")
        self.store.insert_journal(kind="handoff", text="hand two", session=b, surface="code")
        self.assertEqual(self.store.journal_latest_handoff()["text"], "hand two")
        session_b = self.store.get_session(b)
        notes = [n["text"] for n in self.store.journal_notes_for(session_b, None)]
        self.assertEqual(sorted(notes), ["for b", "for code"])
        self.assertEqual([e["text"] for e in self.store.journal_entries(kinds=["checkpoint"])], ["cp one"])
        self.assertEqual(self.store.journal_count_since(None, exclude_session=a), 1)
        self.assertEqual(self.store.journal_last_by_session(b)["text"], "hand two")

    def test_neighbors_by_import_line_and_by_session(self):
        f = "seat:/areas/x.md"
        ids = [self.write(f"line {i}", origin_file=f, origin_line=i) for i in (3, 4, 5, 9)]
        near = [r["id"] for r in self.store.record_neighbors(self.store.get_record(ids[1]))]
        self.assertEqual(near, [ids[0], ids[2]])
        s = self.store.mint_session("chat")["id"]
        a = self.write("first in session", session=s, created_at="2026-10-18T10:00:00Z")
        b = self.write("second in session", session=s, created_at="2026-10-18T10:01:00Z")
        c = self.write("third in session", session=s, created_at="2026-10-18T10:02:00Z")
        near = [r["id"] for r in self.store.record_neighbors(self.store.get_record(b))]
        self.assertEqual(near, [a, c])

    def test_stats_and_refs_metric(self):
        self.write("checked without refs", source="verified")
        self.write("checked with refs", source="verified", refs=["README.md"])
        stats = self.store.stats()
        self.assertEqual(stats["counts"]["records"], 2)
        self.assertEqual(stats["verified_without_refs"], 1)
        self.assertEqual(self.store.meta_increment("verified_without_refs"), 1)
        self.assertEqual(self.store.meta_increment("verified_without_refs"), 2)

    def test_fuzzy_candidates_use_the_index(self):
        rid = self.write("Caddy renews its own certificate")
        self.write("the import never writes to the journal")
        found = [c["id"] for c in self.store.fuzzy_candidates({"caddy", "certificate"})]
        self.assertEqual(found, [rid])


if __name__ == "__main__":
    unittest.main()
