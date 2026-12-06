"""Focus mode (store layout 24). A session turns it on and off for itself with memory_open's
focus, never for every session, and needs no quote to do it. On, its opening, memory_open and journal_read keep to its
own project: that project's board items, handoffs, notes, checkpoints and records, every pin, and any note addressed
to it by its id from another project. A board item with no project stays out. Search and journal_read with a subject
still reach every project. The Codex side is in test_codex_hooks. Temporary folders only; no model is called.
"""

import re
import sqlite3
import unittest
from contextlib import closing

from parsica_chronicle import catalog
from parsica_chronicle.hooks import hook_start
from parsica_chronicle.store import SCHEMA_VERSION, Store

from helpers import db_path_of, fail, make_ctx, ok, rewind

SID = "5a4b3c2d-1e0f-4a9b-8c7d-6e5f4a3b2c1d"           # a Claude Code session, its hooks' own id
ASKED = {"quote": "Track it.", "session": "s_board", "surface": "chat"}


def start(store, source="startup"):
    """The start hook for the session, in a folder named for its project, alpha."""
    out = hook_start(store, {"session_id": SID, "hook_event_name": "SessionStart", "source": source,
                             "cwd": "/home/user/alpha"})
    return out["hookSpecificOutput"]["additionalContext"]


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(surface="code")
        self.store = self.ctx.store
        start(self.store)
        for project in ("alpha", "beta"):
            for kind in ("handoff", "checkpoint", "note"):
                self.store.insert_journal(kind=kind, text=f"{project.upper()} {kind}", subject=project,
                                          session="s_other", surface="code", for_="all")
            self.store.insert_record(kind="fact", text=f"{project.upper()} recent", text_norm=f"{project} recent",
                                     source="stated", subject=project)
            self.store.insert_record(kind="fact", text=f"{project.upper()} pinned", text_norm=f"{project} pinned",
                                     source="stated", subject=project, pinned=True)
            self.store.board_add(item_type="task", name=f"{project.upper()} board", status="open", description="",
                                 subject=project, change=ASKED)
        self.store.board_add(item_type="task", name="NOPROJECT board", status="open", description="", subject=None,
                             change=ASKED)
        self.store.insert_journal(kind="note", text="BETA for this session", subject="beta", session="s_other",
                                  surface="code", for_=SID)

    def assert_focused(self, text, pins=True):
        for shown in ("ALPHA handoff", "ALPHA board", "BETA for this session") + (("ALPHA pinned", "BETA pinned")
                                                                                     if pins else ()):
            self.assertIn(shown, text)
        for hidden in ("BETA handoff", "BETA checkpoint", "BETA note", "BETA recent", "BETA board",
                       "NOPROJECT board"):
            self.assertNotIn(hidden, text)

    def test_focus_keeps_a_sessions_reads_to_its_project_with_every_pin_and_its_own_notes(self):
        full = ok(self.ctx, "memory_open", session=SID)
        self.assertIn("BETA handoff", full)                                   # off: every project, as before
        self.assertNotIn("Focus mode", full)
        opened = ok(self.ctx, "memory_open", session=SID, focus=True)
        self.assertIn("Focus mode is on for this session: what it reads keeps to alpha", opened)
        self.assert_focused(opened)
        self.assertIn("ALPHA checkpoint", opened)
        self.assert_focused(ok(self.ctx, "journal_read", session=SID), pins=False)       # journal_read shows no pins
        self.assertIn("BETA handoff", ok(self.ctx, "journal_read", session=SID, subject="beta"))   # named, it reaches
        for source in ("compact", "clear", "resume"):                       # the same session: focus holds
            with self.subTest(source=source):
                opening = start(self.store, source)
                self.assertIn("Focus mode is on for this session", opening)
                self.assert_focused(opening)
        self.assertEqual(self.store.get_session(SID)["focus_on"], 1)

    def test_a_note_for_the_sessions_id_in_other_capitals_still_crosses_the_focus(self):
        """A note from another project addressed to the session by its id crosses the focus however the id is
        capitalized. Before this test, with lower() taken out of the crossing, every test still passed. Both sides are
        held: a note that writes the id in capitals, and a session whose own id has capitals (kept as its client sent
        it) reached by a note that writes it in small letters."""
        self.store.insert_journal(kind="note", text="BETA in capitals for this session", subject="beta",
                                  session="s_other", surface="code", for_=SID.upper())
        upper = SID.upper()[:-1] + "E"                       # another session, its id sent in capitals
        hook_start(self.store, {"session_id": upper, "hook_event_name": "SessionStart", "source": "startup",
                                "cwd": "/home/user/alpha"})
        self.assertEqual(self.store.get_session(upper)["id"], upper)
        self.store.insert_journal(kind="note", text="BETA in small letters for that session", subject="beta",
                                  session="s_other", surface="code", for_=upper.lower())
        for sid, note in ((SID, "BETA in capitals for this session"), (upper, "BETA in small letters for that session")):
            opened = ok(self.ctx, "memory_open", session=sid, focus=True)
            for where, text in (("memory_open", opened), ("journal_read", ok(self.ctx, "journal_read", session=sid)),
                                ("the opening", hook_start(self.store, {
                                    "session_id": sid, "hook_event_name": "SessionStart", "source": "resume",
                                    "cwd": "/home/user/alpha"})["hookSpecificOutput"]["additionalContext"])):
                with self.subTest(session=sid, where=where):
                    self.assertIn(note, text)
                    self.assertNotIn("BETA note", text)                  # the project's other notes stay out

    def test_a_note_that_names_the_session_by_its_printed_id_crosses_the_focus_alone_or_among_others(self):
        """The eight characters a listing prints for a session are its address too, so a note from another project
        that names the session by them crosses the focus as one by its whole id does: alone, after the word session,
        or among other names. A note from another project that names another session that way, or names the
        session's project in words, stays out."""
        printed = SID[:8]
        for label, text in ((printed, "BETA by the eight"), (f"session {printed}", "BETA after session"),
                            (f"port {printed}, setup 9e8d7c6b", "BETA among others"),
                            ("session 9e8d7c6b", "BETA for another"), ("the Alpha session", "BETA for alpha in words")):
            self.store.insert_journal(kind="note", text=text, subject="beta", session="s_other", surface="code",
                                      for_=label)
        opened = ok(self.ctx, "memory_open", session=SID, focus=True)
        for where, text in (("memory_open", opened), ("journal_read", ok(self.ctx, "journal_read", session=SID)),
                            ("the opening", start(self.store, "resume"))):
            with self.subTest(where=where):
                for shown in ("BETA by the eight", "BETA after session", "BETA among others"):    # the opening has
                    self.assertIn(shown, text)                                                # room for three
                for hidden in ("BETA for another", "BETA for alpha in words", "BETA note"):
                    self.assertNotIn(hidden, text)
        unfocused = ok(self.ctx, "memory_open", session=SID, focus=False)
        self.assertIn("BETA for alpha in words", unfocused)              # off, the project in words reaches it again
        self.assertNotIn("BETA for another", unfocused)

    def test_focus_off_reads_every_project_again_and_no_other_session_is_narrowed(self):
        ok(self.ctx, "memory_open", session=SID, focus=True)
        other = make_ctx(str(self.ctx.config.store_path), surface="code")
        self.assertIn("BETA handoff", ok(other, "memory_open", subject="alpha"))           # another session, unfocused
        off = ok(self.ctx, "memory_open", session=SID, focus=False)
        self.assertIn("Focus mode is off: this session reads every project again.", off)
        for text in (off, start(self.store, "resume")):
            self.assertIn("BETA handoff", text)
            self.assertNotIn("Focus mode is on", text)

    def test_a_switch_changes_only_the_session_that_asks_whatever_was_open_before_it(self):
        """The test above opens its other session after the switch, so a switch set on
        every session at once passed it. Here the other session is open before each switch, on the same project."""
        other = make_ctx(str(self.ctx.config.store_path), surface="code")
        other_id = re.search(r"Session (s_[a-z0-9]+)", ok(other, "memory_open", subject="alpha")).group(1)
        ok(self.ctx, "memory_open", session=SID, focus=True)                 # on, for this session alone
        self.assertEqual(self.store.get_session(other_id)["focus_on"], 0)
        unfocused = ok(other, "memory_open", session=other_id)
        self.assertIn("BETA handoff", unfocused)
        self.assertNotIn("Focus mode is on", unfocused)
        ok(other, "memory_open", session=other_id, focus=True)               # both on, then off for this one alone
        ok(self.ctx, "memory_open", session=SID, focus=False)
        self.assertEqual(self.store.get_session(other_id)["focus_on"], 1)
        self.assertIn("Focus mode is on for this session: what it reads keeps to alpha",
                      ok(other, "memory_open", session=other_id))

    def test_the_focus_line_names_the_sessions_own_project_when_the_call_names_another(self):
        """A focused alpha session that named beta in memory_open was once told its reads keep
        to beta, though they keep to alpha. The line names the session's own project; the reply is about beta."""
        ok(self.ctx, "memory_open", session=SID, focus=True)
        named = ok(self.ctx, "memory_open", session=SID, subject="beta")
        self.assertIn("Focus mode is on for this session: what it reads keeps to alpha", named)
        self.assertNotIn("keeps to beta", named)
        self.assertIn("BETA handoff", named)                                 # about the project it names, kept to it
        self.assertNotIn("ALPHA handoff", named)
        self.assertEqual(self.store.get_session(SID)["subject"], "alpha")

    def test_focus_needs_a_project_and_naming_one_gives_it(self):
        self.assertIn("this session has none", fail(self.ctx, "memory_open", focus=True))
        opened = ok(self.ctx, "memory_open", focus=True, subject="beta")
        self.assertIn("what it reads keeps to beta", opened)
        self.assertIn("BETA handoff", opened)
        self.assertNotIn("ALPHA handoff", opened)


class LayoutTests(unittest.TestCase):
    def test_a_layout_23_store_moves_to_24_with_focus_off_for_every_session(self):
        ctx = make_ctx(surface="code")
        start(ctx.store)
        ok(ctx, "memory_open", subject="beta")
        path = db_path_of(ctx)
        rewind(path, 23)                                   # main's layout 23, exactly: no focus_on on sessions
        Store(path)
        with closing(sqlite3.connect(path)) as conn:
            conn.row_factory = sqlite3.Row
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0],
                             str(SCHEMA_VERSION))
            self.assertEqual(catalog.read(conn), Store.catalog_now())
            self.assertEqual([row["focus_on"] for row in conn.execute("SELECT focus_on FROM sessions")], [0, 0])


if __name__ == "__main__":
    unittest.main()
