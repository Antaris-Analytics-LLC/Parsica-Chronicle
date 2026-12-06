"""Per-subject handoffs, addressee labels, and the schema 1 to 2 migration."""

import sqlite3
import unittest

from parsica_chronicle.store import SCHEMA_VERSION, Store, addressed_to, for_label, seat_word, short_session

from helpers import fail, make_config, make_ctx, ok, open_session, strip_trailer, rewind


class LabelTests(unittest.TestCase):
    def test_for_label(self):
        self.assertEqual(for_label(None), "all sessions")
        self.assertEqual(for_label("all"), "all sessions")
        self.assertEqual(for_label("chat"), "Claude Chat sessions")
        self.assertEqual(for_label("code"), "Claude Code sessions")
        self.assertEqual(for_label("codex"), "Codex sessions")                   # the five by name
        self.assertEqual(for_label("chatgpt"), "GPT Chat sessions")
        self.assertEqual(for_label("work"), "GPT Work sessions")
        self.assertEqual(for_label("GPT Work"), "GPT Work sessions")
        self.assertEqual(for_label("s_7f3k"), "session s_7f3k")
        self.assertEqual(for_label("0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"), "session 0f1e2d3c")
        self.assertEqual(for_label("the Guard session"), "the Guard session")

    def test_seat_word(self):
        for given, word in (("GPT Work", "work"), ("gpt-work", "work"), ("chatgpt-work", "work"), ("ChatGPT Work", "work"),
                            ("Claude Code", "code"), ("claude-code", "code"), ("CODEX", "codex"), ("chat", "chat"),
                            ("GPT Chat", "chatgpt"), ("claude.ai", "claude-ai"), ("x" * 30, "x" * 20), ("", "unknown"),
                            (None, "unknown"), ("--", "unknown"), ("unknown", "unknown")):
            self.assertEqual(seat_word(given), word, given)

    def test_short_session(self):
        self.assertEqual(short_session("s_7f3k"), "s_7f3k")
        self.assertEqual(short_session("0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"), "0f1e2d3c")
        self.assertEqual(short_session(None), "none")

    def test_addressed_to(self):
        guard = {"id": "s_g1", "surface": "chat", "subject": "lantern-guard"}
        code = {"id": "abcd-1234", "surface": "code", "subject": "storefront"}
        plain = {"id": "s_p1", "surface": "chat", "subject": None}
        for label in (None, "", "all", "All sessions"):
            self.assertTrue(addressed_to(label, guard))
            self.assertTrue(addressed_to(label, None))
        self.assertTrue(addressed_to("s_g1", guard))
        self.assertFalse(addressed_to("s_g1", code))
        self.assertTrue(addressed_to("code", code))
        self.assertTrue(addressed_to("Claude Code sessions", code))
        self.assertFalse(addressed_to("code", guard))
        self.assertTrue(addressed_to("the Lantern-Guard session", guard))
        self.assertTrue(addressed_to("for the lantern-guard seat", guard))
        self.assertFalse(addressed_to("the Guard session", guard))          # a part of the name is not the name
        self.assertFalse(addressed_to("the Guard session", code))
        self.assertTrue(addressed_to("the Storefront session", code))
        self.assertFalse(addressed_to("the Storefront session", plain))
        self.assertFalse(addressed_to("the Guard session", None))

    def test_a_surface_is_reached_by_its_word_or_its_name(self):
        work = {"id": "s_w1", "surface": "work", "subject": None}
        gpt = {"id": "s_c1", "surface": "chatgpt", "subject": None}
        codex = {"id": "s_x1", "surface": "codex", "subject": "chronicle"}
        chat = {"id": "s_h1", "surface": "chat", "subject": None}
        for label in ("work", "GPT Work", "the GPT Work session", "GPT Work sessions", "chatgpt-work"):
            self.assertTrue(addressed_to(label, work), label)
            self.assertFalse(addressed_to(label, gpt), label)
        self.assertTrue(addressed_to("GPT Chat", gpt))
        self.assertFalse(addressed_to("GPT Chat", chat))
        self.assertTrue(addressed_to("the Codex session", codex))
        self.assertTrue(addressed_to("for Claude Chat sessions", chat))
        self.assertFalse(addressed_to("Claude Chat", gpt))
        self.assertFalse(addressed_to("chat", gpt))                              # chat is Claude Chat, not GPT Chat


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        self.guard = open_session(self.ctx)
        self.inv = open_session(self.ctx)
        ok(self.ctx, "journal_write", session=self.guard, kind="handoff", text="Guard: phase 3 decision log is next",
           subject="lantern-guard", **{"for": "the Guard session"})
        ok(self.ctx, "journal_write", session=self.inv, kind="handoff", text="Storefront: 12c logo commits first",
           tags=["storefront", "12c"])
        ok(self.ctx, "journal_write", session=self.inv, kind="handoff", text="General: seats rotate at usage limits")

    def test_write_reports_subject_and_addressee(self):
        text = ok(self.ctx, "journal_write", session=self.guard, kind="handoff", text="again", subject="lantern-guard",
                  **{"for": "all"})
        self.assertIn("subject lantern-guard, for all sessions", text)
        text = ok(self.ctx, "journal_write", session=self.guard, kind="note", text="a note", **{"for": "the Storefront session"})
        self.assertIn("for the Storefront session", text)
        text = ok(self.ctx, "journal_write", session=self.guard, kind="handoff", text="no subject at all")
        self.assertIn("It has no subject", text)

    def test_subject_defaults_to_the_first_tag(self):
        entry = self.store.journal_entries(kinds=["handoff"], subject="storefront", limit=1)[0]
        self.assertEqual(entry["subject"], "storefront")
        self.assertEqual(entry["tags"], ["storefront", "12c"])

    def test_open_without_subject_shows_one_handoff_per_subject(self):
        text = strip_trailer(ok(self.ctx, "memory_open"))
        self.assertIn("Latest handoffs, one per subject, newest first", text)
        for needle in ("Guard: phase 3 decision log is next", "Storefront: 12c logo commits first", "General: seats rotate"):
            self.assertIn(needle, text)
        self.assertLess(text.index("General: seats rotate"), text.index("Storefront: 12c"))
        self.assertIn("subject lantern-guard", text)
        self.assertIn("for the Guard session", text)
        self.assertIn("for all sessions", text)

    def test_open_with_subject_leads_with_that_handoff(self):
        text = strip_trailer(ok(self.ctx, "memory_open", subject="lantern-guard"))
        self.assertIn("subject lantern-guard), new", text)
        self.assertIn("Latest handoff for lantern-guard", text)
        self.assertLess(text.index("Guard: phase 3 decision log"), text.index("Latest handoffs on other subjects"))
        self.assertIn("Storefront: 12c", text)
        text = strip_trailer(ok(self.ctx, "memory_open", subject="chronicle"))
        self.assertIn("none for chronicle yet", text)

    def test_session_keeps_its_subject(self):
        sid = open_session(self.ctx)
        ok(self.ctx, "memory_open", session=sid, subject="storefront")
        self.assertEqual(self.store.get_session(sid)["subject"], "storefront")
        text = ok(self.ctx, "memory_open", session=sid)
        self.assertIn("Latest handoff for storefront", text)
        text = ok(self.ctx, "journal_write", session=sid, kind="checkpoint", text="done: tagged by the session")
        self.assertIn("subject storefront", text)

    def test_journal_read_by_subject(self):
        ok(self.ctx, "journal_write", session=self.guard, kind="checkpoint", text="guard checkpoint", subject="lantern-guard")
        ok(self.ctx, "journal_write", session=self.inv, kind="checkpoint", text="storefront checkpoint", subject="storefront")
        text = ok(self.ctx, "journal_read", session=self.guard, subject="storefront")
        self.assertIn("Latest handoff for storefront", text)
        self.assertIn("storefront checkpoint", text)
        self.assertNotIn("guard checkpoint", text)

    def test_search_filters_journal_by_its_subject_column(self):
        # An entry with no tags carries its subject only in the column; one tagged with another
        # project's name is not about that project. The tag-based filter got both wrong.
        ok(self.ctx, "journal_write", session=self.inv, kind="checkpoint", text="zebracrossing done, no tags",
           subject="storefront")
        ok(self.ctx, "journal_write", session=self.inv, kind="checkpoint", text="zebracrossing noted, tagged guard",
           subject="storefront", tags=["lantern-guard"])
        text = ok(self.ctx, "memory_search", session=self.inv, query="zebracrossing", subject="storefront")
        self.assertIn("no tags", text)
        self.assertIn("tagged guard", text)
        text = ok(self.ctx, "memory_search", session=self.inv, query="zebracrossing", subject="lantern-guard")
        self.assertNotIn("no tags", text)
        self.assertNotIn("tagged guard", text)

    def test_notes_reach_the_subject_they_name(self):
        ok(self.ctx, "memory_open", session=self.guard, subject="lantern-guard")
        ok(self.ctx, "memory_open", session=self.inv, subject="storefront")
        ok(self.ctx, "journal_write", session=self.inv, kind="note", text="guard, mind the hook",
           **{"for": "the Lantern-Guard session"})
        ok(self.ctx, "journal_write", session=self.inv, kind="note", text="everyone, read this", **{"for": "all"})
        text = ok(self.ctx, "journal_read", session=self.guard)
        self.assertIn("guard, mind the hook", text)
        self.assertIn("everyone, read this", text)
        third = open_session(self.ctx)
        text = ok(self.ctx, "journal_read", session=third)
        self.assertNotIn("guard, mind the hook", text)
        self.assertIn("everyone, read this", text)
        text = ok(self.ctx, "journal_read", session=third, since="1m")
        self.assertIn("everyone, read this", text)
        text = ok(self.ctx, "journal_read", session=third, for_me=False)
        self.assertNotIn("everyone, read this", text)

    def test_brief_handoffs_point_at_the_rest(self):
        long = "Storefront long handoff. " * 40
        ok(self.ctx, "journal_write", session=self.inv, kind="handoff", text=long, subject="storefront")
        text = strip_trailer(ok(self.ctx, "memory_open", subject="lantern-guard"))
        handoff = self.store.journal_latest_handoff("storefront")["id"]
        self.assertIn(f"more characters; memory_search {handoff} for the whole entry)", text)
        self.assertNotIn(long, text)
        self.assertIn(long.strip(), ok(self.ctx, "memory_search", query=handoff))     # the pointer leads to it whole


class MigrationTests(unittest.TestCase):
    def test_schema_1_database_is_upgraded_in_place(self):
        config = make_config()
        store = Store(config.db_path)
        rewind(config.db_path, 1)            # the store exactly as the schema 1 build made it
        with store.connect() as conn:
            conn.execute(
                "INSERT INTO journal (id, kind, text, tags, session, surface, created_at)"
                " VALUES ('j_0000000001', 'handoff', 'old guard handoff', '[\"lantern-guard\", \"r2\"]', 's_old', 'chat',"
                " '2026-10-18T11:06:00.000000Z')"
            )
            conn.execute(
                "INSERT INTO journal (id, kind, text, tags, session, surface, created_at)"
                " VALUES ('j_0000000002', 'note', 'untagged', '[]', 's_old', 'chat', '2026-10-18T11:07:00.000000Z')"
            )
        upgraded = Store(config.db_path)
        self.assertEqual(upgraded.meta_get("schema_version"), str(SCHEMA_VERSION))
        self.assertEqual(upgraded.get_journal("j_0000000001")["subject"], "lantern-guard")
        self.assertIsNone(upgraded.get_journal("j_0000000002")["subject"])
        session = upgraded.mint_session("chat")
        self.assertIn("subject", session)
        Store(config.db_path)   # a third open changes nothing
        self.assertEqual(upgraded.journal_latest_handoff("lantern-guard")["id"], "j_0000000001")


if __name__ == "__main__":
    unittest.main()
