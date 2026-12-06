"""Who a note reaches. A session is named by its whole id or by the eight characters a listing prints for it, alone or
after the word session; a label that names several sessions reaches each one; a project is reached only when its whole
name is in the label, as a word of its own or as a hyphen-joined part of a longer word; and journal_write's reply says
who a note reaches, or says plainly that its label names no session, surface or project the server knows. What worked
before keeps working: all, a surface by word or name, a whole session id, a project by its whole name. Temporary
folders only; no model is called.
"""

import re
import unittest

from parsica_chronicle.hooks import hook_start
from parsica_chronicle.store import addressed_to, for_label, names_session, short_session

from helpers import make_ctx, ok, open_session, strip_trailer

LONG = "5a4b3c2d-1e0f-4a9b-8c7d-6e5f4a3b2c1d"          # a Claude Code session; a listing prints 5a4b3c2d
OTHER = "9e8d7c6b-0a1b-4c2d-8e3f-112233445566"         # another Claude Code session; printed 9e8d7c6b
THIRD = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"         # a session no label below names; printed 0f1e2d3c
FOURTH = "6d5c4b3a-1f2e-4a3b-9c8d-5e6f7a8b9c0d"        # on harbor-beacon, for the whole-name reads; printed 6d5c4b3a


def note_id(reply: str) -> str:
    return re.search(r"\bnote (j_[0-9a-f]{10}) written at ", reply).group(1)


class Reads(unittest.TestCase):
    """A store with three Claude Code sessions of long ids and a writer, and the reads that show a session its
    notes."""

    def setUp(self):
        self.ctx = make_ctx(surface="code")
        self.store = self.ctx.store
        self.writer = open_session(self.ctx)
        self.store.register_session(LONG, "code", subject="alpha")
        self.store.register_session(OTHER, "code", subject="beta")
        self.store.register_session(THIRD, "code", subject="website")
        self.starts: dict[str, int] = {}

    def write(self, label: str, text: str) -> str:
        return note_id(ok(self.ctx, "journal_write", session=self.writer, kind="note", text=text, **{"for": label}))

    def reads(self, sid: str) -> dict[str, str]:
        """What each read shows the session: memory_open, journal_read and the opening its hooks read. Each opening of
        one session is another kind of start: a second start of the same kind a moment later reads nothing."""
        kind = ("resume", "clear", "compact", "startup")[self.starts.get(sid, 0)]
        self.starts[sid] = self.starts.get(sid, 0) + 1
        opening = hook_start(self.store, {"session_id": sid, "hook_event_name": "SessionStart", "source": kind,
                                          "cwd": "/home/user/alpha"})["hookSpecificOutput"]["additionalContext"]
        return {"memory_open": ok(self.ctx, "memory_open", session=sid),
                "journal_read": ok(self.ctx, "journal_read", session=sid), "the opening": opening}

    def seen_by(self, note: str) -> list[str]:
        return sorted(change["session"] for change in self.store.note_changes(note) if change["status"] == "seen")

    def assert_shown(self, text: str, sids: list[str], hidden: list[str]):
        for sid in sids + hidden:
            for where, read in self.reads(sid).items():
                with self.subTest(session=sid, where=where):
                    (self.assertIn if sid in sids else self.assertNotIn)(text, read)


class EightCharactersTests(Reads):
    """The eight characters a listing prints for a session work as its address, alone or after the word session."""

    def test_the_printed_id_names_its_session_alone_or_after_the_word_session(self):
        port = {"id": LONG, "surface": "code", "subject": "alpha"}
        self.assertEqual(short_session(LONG), "5a4b3c2d")
        for label in ("5a4b3c2d", "session 5a4b3c2d", "Session 5A4B3C2D", "for session 5a4b3c2d", "the 5a4b3c2d seat",
                      "5a4b3c2d.", LONG, f"session {LONG}", LONG.upper()):
            with self.subTest(label=label):
                self.assertTrue(names_session(label, port))
                self.assertTrue(addressed_to(label, port))

    def test_no_other_piece_of_an_id_names_a_session_nor_does_one_sessions_printed_id_name_another(self):
        port = {"id": LONG, "surface": "code", "subject": "alpha"}
        for label in ("5a4b3c2", "5a4b3c2d1", "5a4b3c2d-1e0f", "4b3c2d", "1e0f-4a9b", "session"):
            with self.subTest(label=label):
                self.assertFalse(addressed_to(label, port))
        for label in ("5a4b3c2d", "session 5a4b3c2d"):
            self.assertFalse(addressed_to(label, {"id": OTHER, "surface": "code", "subject": "alpha"}))
        short = {"id": "abcdef-123", "surface": "chat", "subject": None}     # twelve or fewer: a listing prints it whole
        self.assertEqual(short_session("abcdef-123"), "abcdef-123")
        self.assertTrue(addressed_to("session abcdef-123", short))
        self.assertFalse(addressed_to("abcdef-1", short))                   # its first eight are not what is printed

    def test_a_note_for_the_printed_id_is_that_sessions_in_every_read_and_seen_by_it_alone(self):
        note = self.write("session 5a4b3c2d", "PORT: by the eight characters")
        self.assert_shown("PORT: by the eight characters", [LONG], [OTHER, THIRD])
        self.assertEqual(self.seen_by(note), [LONG])


class SeveralSessionsTests(Reads):
    """A label that names several sessions reaches each session it names, and no other."""

    def test_each_session_a_label_names_is_reached_and_no_other(self):
        port = {"id": LONG, "surface": "code", "subject": "alpha"}
        setup = {"id": OTHER, "surface": "codex", "subject": "beta"}
        third = {"id": THIRD, "surface": "chat", "subject": "gamma"}
        minted = {"id": "s_7f3k", "surface": "chat", "subject": None}
        for label in ("port 5a4b3c2d, setup 9e8d7c6b", "5a4b3c2d and 9e8d7c6b", "sessions 5a4b3c2d, 9e8d7c6b",
                      f"{LONG} and 9e8d7c6b"):
            with self.subTest(label=label):
                self.assertTrue(addressed_to(label, port))
                self.assertTrue(addressed_to(label, setup))
                self.assertFalse(addressed_to(label, third))
                self.assertFalse(addressed_to(label, minted))
        for label in ("s_7f3k and 5a4b3c2d", "s_7f3k, session 5a4b3c2d"):     # a minted id beside a printed one
            with self.subTest(label=label):
                self.assertTrue(addressed_to(label, minted))
                self.assertTrue(addressed_to(label, port))
                self.assertFalse(addressed_to(label, setup))

    def test_a_note_for_two_sessions_is_in_both_their_reads_and_seen_by_both_alone(self):
        note = self.write("port 5a4b3c2d, setup 9e8d7c6b", "BOTH: one note, two seats")
        self.assert_shown("BOTH: one note, two seats", [LONG, OTHER], [THIRD])
        self.assertEqual(self.seen_by(note), sorted([LONG, OTHER]))


class WholeNameTests(Reads):
    """A project is reached only when its whole name is in the label, as a word of its own or as a hyphen-joined part of
    a longer word: dev-harbor-almanac and almanac-review reach almanac, and the Guard session reaches no session on
    lantern-guard."""

    def test_a_projects_whole_name_reaches_it_as_a_word_or_a_hyphen_joined_part_of_one(self):
        for label, subject in (("the almanac session", "almanac"),
                               ("for Almanac.", "almanac"),                          # the stop is no part of the name
                               ("the almanac's review seat", "almanac"),
                               ("Dev-Harbor-Almanac", "almanac"),                    # the last part of a longer word
                               ("almanac-review", "almanac"),                        # the first part
                               ("the dev-harbor-almanac-review seat", "almanac"),    # a part in the middle
                               ("the lantern-guard session", "lantern-guard"),
                               ("Lantern-Guard: the port seat", "lantern-guard"),
                               ("north-lantern-guard-review", "lantern-guard"),      # a name of two parts, inside
                               ("the lantern-guard session", "guard"),               # guard, a whole name of its own
                               ("the website session", "website"),
                               ("the lantern guard session", "lantern guard"),       # a name with a space, word by word
                               ("for the almanac seat", "the almanac")):             # the among its words
            with self.subTest(label=label, subject=subject):
                self.assertTrue(addressed_to(label, {"id": "s_x1", "surface": "chat", "subject": subject}))

    def test_part_of_a_projects_name_reaches_nothing(self):
        for label, subject in (("the Guard session", "lantern-guard"),               # the last part alone
                               ("the lantern session", "lantern-guard"),             # the first part alone
                               ("Guard: the port seat", "lantern-guard"),
                               ("Harbor", "harbor-beacon"),
                               ("Beacon", "harbor-beacon"),
                               ("Beacon", "beacon-guard"),
                               ("the lantern-guard session", "north-lantern-guard"),  # all but its first part
                               ("the lantern guard session", "lantern-guard"),       # its parts, as two words
                               ("lantern_guard", "lantern-guard"),                   # joined by an underscore
                               ("lantern_guard", "guard"),
                               ("harbor.almanac", "almanac")):                       # joined by a dot
            with self.subTest(label=label, subject=subject):
                self.assertFalse(addressed_to(label, {"id": "s_x1", "surface": "chat", "subject": subject}))

    def test_a_piece_of_a_word_reaches_no_project(self):
        for label, subject in (("the team's planning session", "website"),       # the s of team's
                               ("the team's planning session", "storefront"),
                               ("review seat, when the owner sends it", "website"),   # it, inside website
                               ("the store session", "storefront"),                 # a piece of the name
                               ("the website session", "site"),                     # the name, a piece of the word
                               ("the lantern-guards session", "lantern-guard"),     # the name, and an s after it
                               ("the guard-lantern session", "north-lantern-guard")):   # its words, out of order
            with self.subTest(label=label, subject=subject):
                self.assertFalse(addressed_to(label, {"id": "s_x1", "surface": "code", "subject": subject}))

    def test_a_name_made_only_of_words_that_never_name_a_project_is_never_reached(self):
        for subject in ("code", "claude", "claude code", "session", "the seat", "!?"):     # !? has no word at all
            for label in ("the Claude Code session, for the seat", "the review seat--when it is ready"):
                with self.subTest(subject=subject, label=label):
                    self.assertFalse(addressed_to(label, {"id": "s_x1", "surface": "chat", "subject": subject}))

    def test_a_note_whose_words_hold_a_piece_of_a_project_name_is_in_no_read_of_it_and_not_seen(self):
        note = self.write("the team's planning session, when it is ready", "PIECE: no project")
        self.assert_shown("PIECE: no project", [], [LONG, OTHER, THIRD])          # THIRD is on website
        self.assertEqual(self.seen_by(note), [])
        note = self.write("the Website session", "WHOLE: the website")
        self.assert_shown("WHOLE: the website", [THIRD], [LONG, OTHER])
        self.assertEqual(self.seen_by(note), [THIRD])

    def test_a_note_for_part_of_a_name_is_in_no_read_and_one_for_the_whole_name_in_a_longer_word_is(self):
        self.store.register_session(FOURTH, "code", subject="harbor-beacon")
        note = self.write("Harbor", "PART: harbor alone")
        self.assert_shown("PART: harbor alone", [], [LONG, OTHER, THIRD, FOURTH])
        self.assertEqual(self.seen_by(note), [])
        note = self.write("the dev-harbor-beacon-review seat", "WHOLE: inside a longer word")
        self.assert_shown("WHOLE: inside a longer word", [FOURTH], [LONG, OTHER, THIRD])
        self.assertEqual(self.seen_by(note), [FOURTH])


class ReplyTests(Reads):
    """journal_write's reply says who a note reaches, or says plainly that its label names no session, surface or
    project the server knows."""

    def said(self, label: str, kind: str = "note") -> str:
        reply = strip_trailer(ok(self.ctx, "journal_write", session=self.writer, kind=kind, text="x", subject="alpha",
                                 **{"for": label}))
        return reply.splitlines()[0]

    def test_the_reply_says_who_a_note_reaches(self):
        self.store.insert_journal(kind="checkpoint", text="on record only", subject="lantern-guard", session="s_other")
        for label, reach in (
                ("all", "for all sessions. It reaches every session"),
                ("code", "for Claude Code sessions. It reaches every Claude Code session"),
                ("the GPT Work session", "It reaches every GPT Work session"),
                ("session 5a4b3c2d", "It reaches session 5a4b3c2d (Claude Code on alpha)"),
                (LONG, "for session 5a4b3c2d. It reaches session 5a4b3c2d (Claude Code on alpha)"),
                ("port 5a4b3c2d, setup 9e8d7c6b",
                 "It reaches session 5a4b3c2d (Claude Code on alpha); session 9e8d7c6b (Claude Code on beta)"),
                ("the Website session", "It reaches the sessions on website"),
                ("the website-review seat", "It reaches the sessions on website"),      # a hyphen-joined part
                ("Lantern-Guard, the port seat", "It reaches the sessions on lantern-guard"),  # known from the journal
                ("the Codex and website seats", "It reaches the sessions on website")):
            with self.subTest(label=label):
                self.assertTrue(self.said(label).endswith(reach), self.said(label))

    def test_the_reply_names_a_codex_session_with_no_project_and_counts_the_projects_past_ten(self):
        self.store.register_session("s_7f3k", "codex")
        self.assertTrue(self.said("s_7f3k").endswith("It reaches session s_7f3k (Codex with no project)"))
        names = ("bank", "cove", "dock", "ford", "glen", "hill", "isle", "knot", "lake", "moor", "reef", "vale")
        for name in names:
            self.store.insert_journal(kind="checkpoint", text="x", subject=name, session="s_other")
        line = self.said(" ".join(names))                                   # twelve whole names, in 59 characters
        self.assertTrue(line.endswith("It reaches the sessions on bank, cove, dock, ford, glen, hill, isle, knot, "
                                      "lake, moor and 2 more projects"), line)

    def test_the_reply_says_plainly_when_a_label_names_nothing_the_server_knows(self):
        for subject in ("harbor-beacon", "beacon-guard", "lantern-guard"):
            self.store.insert_journal(kind="checkpoint", text="x", subject=subject, session="s_other")
        for label in ("the sounding board", "the team's planning session", "session 7c6b5a4d",
                      "s_10ol",                                          # a shape no minted id can have
                      "review seat, when the owner sends it",
                      "Harbor", "Beacon", "the Guard session"):           # part of a project's name, alone
            with self.subTest(label=label):
                line = self.said(label)
                self.assertIn(f"for {for_label(label)}. The label names no session, surface or project the server "
                              "knows, so the note reaches no session now. The for field takes all, a surface, a "
                              "session id or the eight characters a listing prints for one, or a project by its "
                              "whole name", line)
                self.assertNotIn("It reaches", line)

    def test_a_handoffs_reply_says_nothing_of_who_it_reaches_since_only_notes_are_shown_by_for(self):
        line = self.said("the sounding board", kind="handoff")
        self.assertIn("for the sounding board", line)
        self.assertNotIn("reaches", line)


class StillWorksTests(unittest.TestCase):
    """What reached a session before still does: all, a surface by word or name, a whole id, a project by its whole
    name."""

    def test_all_a_surface_a_whole_id_and_a_project_by_its_whole_name_reach_as_before(self):
        guard = {"id": "s_g1", "surface": "chat", "subject": "lantern-guard"}
        work = {"id": "s_w1", "surface": "work", "subject": None}
        port = {"id": LONG, "surface": "code", "subject": "alpha"}
        for label in (None, "", "all", "All sessions", "everyone"):
            for session in (guard, work, port):
                self.assertTrue(addressed_to(label, session))
        for label in ("work", "GPT Work", "the GPT Work session", "GPT Work sessions", "chatgpt-work"):
            self.assertTrue(addressed_to(label, work), label)
            self.assertFalse(addressed_to(label, guard), label)
        for label in ("code", "Claude Code", "the Claude Code session", "for Claude Code sessions"):
            self.assertTrue(addressed_to(label, port), label)
        self.assertTrue(addressed_to("s_g1", guard))
        self.assertTrue(addressed_to(LONG, port))
        self.assertTrue(addressed_to("the Lantern-Guard session", guard))
        self.assertTrue(addressed_to("for the lantern-guard seat", guard))
        self.assertFalse(addressed_to("the Claude Code session", {"id": "s_c1", "surface": "chat",
                                                                  "subject": "claude-tools"}))


if __name__ == "__main__":
    unittest.main()
