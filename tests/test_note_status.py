"""A journal note's status (store layout 20). Open until a change says otherwise; seen stamped by the server when the
whole note is put into a response for a session it is for, once a session and only while the note is open or seen; the
rest set by any session with note_status, every change on record. Temporary stores only; no network."""

import re
import sqlite3
import time
import unittest
from unittest import mock

from parsica_chronicle import render
from parsica_chronicle.hooks import SECTION_MOST, start_context
from parsica_chronicle.store import Store

from helpers import db_path_of, fail, make_ctx, ok, open_session, rewind


class NoteCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        self.writer = open_session(self.ctx)
        self.reader = open_session(self.ctx, surface="code")

    def note(self, text="Review the board PR when you can.", to="all"):
        reply = ok(self.ctx, "journal_write", session=self.writer, kind="note", text=text, **{"for": to})
        return re.search(r"note (j_[0-9a-f]{10}) written", reply).group(1)

    def status(self, note_id):
        return next(e for e in self.store.journal_entries(kinds=["note"], limit=50) if e["id"] == note_id)["note_status"]

    def seen_by(self, note_id):
        return [c["session"] for c in self.store.note_changes(note_id) if c["status"] == "seen"]


class SeenTests(NoteCase):
    def test_a_note_starts_open_and_each_session_it_is_for_marks_it_seen_once(self):
        third = open_session(self.ctx)                                       # opened before the note was written
        note = self.note()
        self.assertEqual(self.status(note), "open")
        ok(self.ctx, "memory_open", session=self.reader)
        self.assertEqual((self.status(note), self.seen_by(note)), ("seen", [self.reader]))
        [change] = self.store.note_changes(note)
        self.assertEqual((change["how"], change["surface"]), ("stamped", "code"))
        ok(self.ctx, "memory_open", session=self.reader)                     # once a session
        ok(self.ctx, "journal_read", session=third)                          # journal_read stamps it too
        self.assertEqual(sorted(self.seen_by(note)), sorted([self.reader, third]))
        ok(self.ctx, "memory_open", session=self.writer)                     # never its own writer
        self.assertNotIn(self.writer, self.seen_by(note))

    def test_a_note_for_another_seat_is_not_stamped_by_this_one(self):
        note = self.note(to="code")
        ok(self.ctx, "memory_open", session=open_session(self.ctx))          # a chat session: not for it
        self.assertEqual((self.status(note), self.seen_by(note)), ("open", []))
        ok(self.ctx, "memory_open", session=self.reader)
        self.assertEqual(self.seen_by(note), [self.reader])

    def test_a_note_moved_on_is_not_stamped_seen_again(self):
        note = self.note()
        ok(self.ctx, "note_status", session=self.reader, id=note, status="answered")
        ok(self.ctx, "memory_open", session=open_session(self.ctx))
        self.assertEqual((self.status(note), self.seen_by(note)), ("answered", []))

    def test_only_the_notes_an_opening_shows_are_stamped(self):
        notes = [self.note(text=f"Note {n}: a short one, shown whole.", to="code") for n in range(5)]
        opening = start_context(self.store, self.store.get_session(self.reader))
        shown = [n for n in notes if n in opening]
        self.assertEqual(len(shown), SECTION_MOST)
        self.assertEqual(sorted(n for n in notes if self.seen_by(n)), sorted(shown))

    def test_a_note_the_opening_cut_short_is_not_seen_until_it_is_given_whole(self):
        """Seen means the whole note was put in a response. The opening shows a long note's first words only."""
        ask = "Please confirm the layout numbers before you merge."
        long = self.note(text="Background first. " + "More of the same, at length. " * 12 + ask, to="code")
        short = self.note(text="A short note, under the opening's cut.", to="code")
        opening = start_context(self.store, self.store.get_session(self.reader))
        self.assertIn(long, opening)
        self.assertNotIn(ask, opening)                                       # its ask was not shown
        self.assertEqual((self.seen_by(long), self.seen_by(short)), ([], [self.reader]))
        self.assertEqual(self.status(long), "open")
        self.assertIn(ask, ok(self.ctx, "memory_open", session=self.reader))    # given whole
        self.assertEqual(self.seen_by(long), [self.reader])

    def test_a_note_a_crowded_reply_gives_in_brief_is_not_seen(self):
        """The same in the tools: a reply past its budget gives a note's first 400 characters. That is not the note."""
        ok(self.ctx, "journal_write", session=self.writer, kind="handoff", **{"for": "all"},
           text="Where things stand. " + "A long account of the work so far. " * 215)      # most of the reply's room
        ask = "Please confirm the layout numbers before you merge."
        long = self.note(text="Background first. " + "More of the same, at length. " * 40 + ask, to="code")
        short = self.note(text="A short note, whole even in brief.", to="code")
        reply = ok(self.ctx, "journal_read", session=self.reader)
        self.assertIn(long, reply)
        self.assertNotIn(ask, reply)                                         # given in brief: its ask was not shown
        self.assertEqual((self.seen_by(long), self.seen_by(short)), ([], [self.reader]))
        self.assertIn(ask, ok(self.ctx, "journal_read", session=self.reader, kinds=["note"]))    # room for it whole
        self.assertEqual(self.seen_by(long), [self.reader])

    def test_a_read_by_kind_gives_each_note_once_with_one_status(self):
        """The note is not listed a second time under the entries, with a status the reply itself made."""
        note = self.note(to="code")
        reply = ok(self.ctx, "journal_read", session=self.reader, kinds=["note"])
        self.assertEqual(reply.count(f"{note}  note"), 1)
        self.assertRegex(reply, rf"{note}  note · .* · status open")
        self.assertNotIn("status seen", reply)
        self.assertEqual(self.seen_by(note), [self.reader])                 # one receipt
        again = ok(self.ctx, "journal_read", session=self.reader, kinds=["note"])
        self.assertEqual(again.count(f"{note}  note"), 1)
        self.assertRegex(again, rf"{note}  note · .* · status seen")
        self.assertEqual(self.seen_by(note), [self.reader])

    def test_a_read_by_kind_stamps_only_the_notes_that_are_for_the_reader(self):
        mine, other = self.note(to="code"), self.note(to="the Guard session")
        reply = ok(self.ctx, "journal_read", session=self.reader, kinds=["note"], for_me=False)
        self.assertIn(mine, reply)
        self.assertIn(other, reply)                                         # listed, as any entry of its kind
        self.assertEqual((self.seen_by(mine), self.seen_by(other)), ([self.reader], []))

    def test_a_note_its_own_writer_reads_by_kind_is_never_seen_by_it(self):
        """A note's writer never stamps it seen, not even where a read by kind lists it among the notes for everyone,
        the writer included. A writer's "Notes for you" never holds its own notes, so there the server's own check
        (Store._seen_due) is all that stands between a writer and its note, and no test reached it until a run that
        planted breaks found it. Another session's read by kind still stamps it, so the test cannot pass on a read by
        kind that stamps nothing. That read keeps for_me off: with it on, its "Notes for you" stamps the note too, and
        the test passed with the read by kind's own stamp taken out."""
        note = self.note()                                                   # for all, its writer among them
        for for_me in (True, False):
            with self.subTest(for_me=for_me):
                reply = ok(self.ctx, "journal_read", session=self.writer, kinds=["note"], for_me=for_me)
                self.assertRegex(reply, rf"{note}  note · .* · status open")
                self.assertEqual((self.status(note), self.seen_by(note)), ("open", []))
        ok(self.ctx, "journal_read", session=self.reader, kinds=["note"], for_me=False)
        self.assertEqual((self.status(note), self.seen_by(note)), ("seen", [self.reader]))

    def test_a_note_asked_for_by_its_id_is_seen_by_a_session_it_is_for_never_by_its_writer(self):
        """memory_search by an id, the read every cut line names, gives a note whole. It shows the note's status and
        stamps it seen, as any read that gives a note whole does: by a session the note is for, once, and never by its
        writer."""
        chat = open_session(self.ctx)                    # a chat session, not the writer, opened before the notes
        everyone, coded = self.note(), self.note(text="For the code seat: the layout numbers.", to="code")
        for sid, note in ((self.writer, everyone), (chat, coded)):          # its writer; a session it is not for
            with self.subTest(note=note):
                reply = ok(self.ctx, "memory_search", session=sid, query=note)
                self.assertRegex(reply, rf"{note}  note · .* · status open")
                self.assertEqual((self.status(note), self.seen_by(note)), ("open", []))
        for note in (everyone, coded):
            with self.subTest(note=note, reader=True):
                text = "Review the board PR when you can." if note == everyone else "the layout numbers."
                reply = ok(self.ctx, "memory_search", session=self.reader, query=note)
                self.assertIn(text, reply)                                   # given whole
                self.assertRegex(reply, rf"{note}  note · .* · status open")     # the status before this reply
                self.assertEqual((self.status(note), self.seen_by(note)), ("seen", [self.reader]))
                again = ok(self.ctx, "memory_search", session=self.reader, query=note)
                self.assertRegex(again, rf"{note}  note · .* · status seen")
                self.assertEqual(self.seen_by(note), [self.reader])          # once a session

    def test_a_note_read_by_tag_is_seen_by_a_session_it_is_for_never_by_its_writer(self):
        """journal_read by a tag gives each entry that carries it, notes among them. A note given whole is stamped seen,
        as a read by kind stamps it: by a session the note is for, never by its writer; a note for another seat is
        listed and left as it is."""
        mine, other, everyone = (self.tagged(f"Tagged note {n}.", to) for n, to in
                                 enumerate(("code", "the Guard session", "all")))
        ok(self.ctx, "journal_read", session=self.writer, tag="lantern")    # its writer: none of the three
        self.assertEqual([self.seen_by(n) for n in (mine, other, everyone)], [[], [], []])
        reply = ok(self.ctx, "journal_read", session=self.reader, tag="lantern")
        for note in (mine, other, everyone):
            self.assertRegex(reply, rf"{note}  note · .* · status open")
        self.assertEqual([self.seen_by(n) for n in (mine, other, everyone)], [[self.reader], [], [self.reader]])

    def test_a_note_a_crowded_read_by_tag_gives_in_brief_is_not_seen(self):
        """The same for a read by tag: a note given in its first 400 characters is not the note, and is not stamped; a
        short note whose brief is the whole of it is."""
        ask = "Please confirm the layout numbers before you merge."
        short = self.tagged("A short note, whole even in brief.", "code")
        long = self.tagged("Background first. " + "More of the same, at length. " * 40 + ask, "code")
        ok(self.ctx, "journal_write", session=self.writer, kind="handoff", tags=["lantern"], **{"for": "all"},
           text="Where things stand. " + "A long account of the work so far. " * 140)   # most of the reply's room
        reply = ok(self.ctx, "journal_read", session=self.reader, tag="lantern")
        self.assertIn(long, reply)
        self.assertNotIn(ask, reply)                                         # given in brief: its ask was not shown
        self.assertEqual((self.seen_by(long), self.seen_by(short)), ([], [self.reader]))
        self.assertIn(ask, ok(self.ctx, "journal_read", session=self.reader, tag="lantern", kinds=["note"]))
        self.assertEqual(self.seen_by(long), [self.reader])                 # room for it whole

    def tagged(self, text, to):
        reply = ok(self.ctx, "journal_write", session=self.writer, kind="note", text=text, tags=["lantern"],
                   **{"for": to})
        return re.search(r"note (j_[0-9a-f]{10}) written", reply).group(1)

    def test_newer_notes_for_other_seats_never_hide_a_note_for_this_one(self):
        """The addressee is tested before the limit."""
        note = self.note(to="code")
        for n in range(80):
            self.note(text=f"For another seat, number {n}.", to="the Guard session")
        found = self.store.journal_notes_for(self.store.get_session(self.reader), None, limit=6)
        self.assertEqual([n["id"] for n in found], [note])
        self.assertIn(note, ok(self.ctx, "memory_open", session=self.reader))
        self.assertEqual(self.seen_by(note), [self.reader])

    def test_a_limit_of_none_finds_no_note(self):
        """A limit of 0 asks for no note, and gets none: each note is counted against the limit before it is
        taken, not after."""
        note = self.note(to="code")
        reader = self.store.get_session(self.reader)
        for limit in (0, -1):
            with self.subTest(limit=limit):
                self.assertEqual(self.store.journal_notes_for(reader, None, limit=limit), [])
        self.assertEqual([n["id"] for n in self.store.journal_notes_for(reader, None, limit=1)], [note])


class LockTests(NoteCase):
    """A response is never held up or lost over a seen stamp."""

    def held(self):
        """Another writer in the middle of a write: the store's write lock, held."""
        conn = sqlite3.connect(db_path_of(self.ctx), isolation_level=None)
        conn.execute("BEGIN IMMEDIATE")
        return conn

    def test_an_opening_with_nothing_to_stamp_waits_for_no_writer(self):
        note = self.note(text="A short note, shown whole.", to="code")
        session = self.store.get_session(self.reader)
        start_context(self.store, session)
        self.assertEqual(self.seen_by(note), [self.reader])
        writer = self.held()
        try:
            with mock.patch.object(Store, "transaction", side_effect=AssertionError("a write was begun")):
                opening = start_context(self.store, session)                 # every note shown is stamped already
        finally:
            writer.execute("ROLLBACK")
            writer.close()
        self.assertIn(note, opening)

    def test_an_opening_is_shown_when_its_stamp_has_to_wait(self):
        note = self.note(text="A short note, shown whole.", to="code")
        session = self.store.get_session(self.reader)
        writer = self.held()
        try:
            began = time.monotonic()
            opening = start_context(self.store, session)
            waited = time.monotonic() - began
        finally:
            writer.execute("ROLLBACK")
            writer.close()
        self.assertIn(note, opening)                                         # shown, though not stamped
        self.assertLess(waited, 2.0)                                         # and not held for the full timeout
        self.assertEqual(self.seen_by(note), [])
        start_context(self.store, session)                                   # the next opening stamps it
        self.assertEqual(self.seen_by(note), [self.reader])

    def test_a_stamp_waits_a_quarter_second_for_another_writer_and_no_longer(self):
        """Before this test, nothing held the quarter second a stamp waits for another writer (Store.SEEN_WAIT_MS); with
        it at a second and a half every test passed, the bound above being two seconds. A stamp that has to wait gives
        up after a quarter second, no sooner and not much later, and stamps nothing; the next response that shows the
        note stamps it."""
        self.assertEqual(Store.SEEN_WAIT_MS, 250)
        note = self.note(text="A short note, shown whole.", to="code")
        session = self.store.get_session(self.reader)
        writer = self.held()
        try:
            began = time.monotonic()
            stamped = self.store.stamp_seen([note], session)
            waited = time.monotonic() - began
        finally:
            writer.execute("ROLLBACK")
            writer.close()
        self.assertEqual((stamped, self.seen_by(note)), ([], []))
        self.assertGreaterEqual(waited, 0.2)                                 # it waited for the writer
        self.assertLess(waited, 0.6)                                         # a quarter second, not much more
        self.assertEqual(self.store.stamp_seen([note], session), [note])

    def test_two_replies_at_once_stamp_a_note_seen_once(self):
        """Before this test, nothing held the look again inside the stamp's write; without it, two replies at once each
        found the stamp due and each wrote it. Here the second reply's whole stamp goes in between the first reply's
        look and its write. The first looks again inside its write, finds the stamp there and writes nothing: the
        session's seen is on record once."""
        note = self.note(text="A short note, shown whole.", to="code")
        session = self.store.get_session(self.reader)
        real = Store._seen_due
        looks = []

        def seen_due(store, conn, entry_id, session_id):
            due = real(store, conn, entry_id, session_id)
            looks.append(due)
            if len(looks) == 1:                         # the first reply has looked, and found its stamp due
                self.assertEqual(self.store.stamp_seen([note], session), [note])    # the second reply, whole
            return due

        with mock.patch.object(Store, "_seen_due", seen_due):
            first = self.store.stamp_seen([note], session)
        self.assertEqual(first, [])
        self.assertEqual(self.seen_by(note), [self.reader])
        self.assertEqual(looks, [True, True, True, False])  # the first's look, the second's two, the first's again


class SetTests(NoteCase):
    def test_a_status_is_never_set_without_the_session_that_sets_it(self):
        """The change is on record with who made it, so no one means no change."""
        note = self.note()
        self.assertIn("note_status needs the session that sets it: call memory_open and pass its session id; "
                      "nothing was changed", fail(self.ctx, "note_status", id=note, status="closed"))
        self.assertIn("no session has the id s_nobody: call memory_open and pass its session id; nothing was changed",
                      fail(self.ctx, "note_status", session="s_nobody", id=note, status="closed"))
        self.assertEqual((self.status(note), self.store.note_changes(note)), ("open", []))

    def test_any_session_sets_the_rest_on_record_and_seen_stays_the_servers(self):
        note = self.note()
        reply = ok(self.ctx, "note_status", session=self.reader, id=note, status="in-progress")
        self.assertIn(f"{note}: status open to in progress, kept on record with this session and its model", reply)
        self.assertIn(f"{note} is in progress already; nothing was changed",
                      ok(self.ctx, "note_status", session=self.reader, id=note, status="in progress"))
        ok(self.ctx, "note_status", session=self.writer, id=note, status="answered")
        self.assertEqual([(c["status"], c["how"], c["session"]) for c in self.store.note_changes(note)],
                         [("answered", "set", self.writer), ("in progress", "set", self.reader)])
        self.assertIn("seen is stamped by the server; nothing was changed",
                      fail(self.ctx, "note_status", session=self.reader, id=note, status="seen"))
        self.assertIn("a session sets a note's status to one of open, in progress, on hold, answered, closed",
                      fail(self.ctx, "note_status", session=self.reader, id=note, status="done"))
        checkpoint = re.search(r"(j_[0-9a-f]{10})", ok(self.ctx, "journal_write", session=self.writer,
                                                        kind="checkpoint", text="Done: the notes.")).group(1)
        self.assertIn(f"{checkpoint} is a checkpoint; only a note has a status",
                      fail(self.ctx, "note_status", session=self.reader, id=checkpoint, status="closed"))
        self.assertIn("no journal entry has the id j_0000000000",
                      fail(self.ctx, "note_status", session=self.reader, id="j_0000000000", status="closed"))
        self.assertEqual(self.status(note), "answered")

    def test_the_status_shows_with_the_note(self):
        note = self.note()
        ok(self.ctx, "note_status", session=self.reader, id=note, status="on hold")
        shown = ok(self.ctx, "journal_read", session=self.reader, kinds=["note"])
        self.assertRegex(shown, rf"{note}  note · .* · status on hold")
        self.assertIn("status on hold", render.journal_page(self.store))
        self.assertIn("status on hold", render.journal_page_html(self.store))
        self.assertEqual(self.seen_by(note), [])                            # a note moved on is never stamped


class LayoutTests(unittest.TestCase):
    def test_a_layout_18_store_gains_note_statuses_and_every_note_starts_open(self):
        ctx = make_ctx()
        sid = open_session(ctx)
        ok(ctx, "journal_write", session=sid, kind="note", text="Kept as it was.", **{"for": "all"})
        rewind(db_path_of(ctx), 19)
        conn = sqlite3.connect(db_path_of(ctx))
        before = conn.execute("SELECT * FROM journal ORDER BY jid").fetchall()
        conn.close()
        moved = Store(db_path_of(ctx))
        self.assertEqual(moved.meta_get("schema_version"), "26")
        conn = sqlite3.connect(db_path_of(ctx))
        self.assertEqual(conn.execute("SELECT * FROM journal ORDER BY jid").fetchall(), before)
        conn.close()
        self.assertEqual([e["note_status"] for e in moved.journal_entries(kinds=["note"])], ["open"])


if __name__ == "__main__":
    unittest.main()
