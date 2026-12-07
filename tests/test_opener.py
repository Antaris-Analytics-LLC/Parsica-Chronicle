"""What the readers show when the budget is spent: the subject's handoff whole, then at least three entries
in every section, in brief, so nothing is hidden behind a count. And a session with no subject says so.

The Claude Code opening is the exception: Claude Code saved an 11 KB opening to a file and
showed the session 2 KB of it, so the opening never goes past START_BUDGET. Its handoff comes cut, and
every entry points at the memory_search call that returns it whole."""

import re
import unittest
from unittest import mock

from parsica_chronicle import hooks
from parsica_chronicle.hooks import START_BUDGET, START_CUT, hook_start
from parsica_chronicle.render import SECTION_FLOOR, Budget

from helpers import make_ctx, ok, open_session, record_id

UUID = "5e4d3c2b-1a09-4f8e-8d7c-6b5a4f3e2d1c"
TAIL = "LAST LINE: do not merge before the restore drill."
LONG_HANDOFF = " ".join(f"Line {i}: the handoff keeps every word, down to its last instruction." for i in range(105)) \
    + " " + TAIL


class BudgetFloorTests(unittest.TestCase):
    def test_a_spent_budget_still_shows_the_floor_in_brief(self):
        budget = Budget(100)
        budget.add("x" * 200, force=True)
        left = budget.section("Notes", [f"whole {i} " + "y" * 300 for i in range(5)], more_hint="journal_read",
                              floor=SECTION_FLOOR, briefs=[f"brief {i}" for i in range(5)])
        out = budget.render()
        self.assertEqual(left, 2)
        self.assertEqual(re.findall(r"brief \d", out), ["brief 0", "brief 1", "brief 2"])
        self.assertNotIn("whole", out)
        self.assertTrue(out.endswith("  (+2 more (journal_read))"))

    def test_entries_that_fit_come_whole_and_no_floor_means_the_old_cut(self):
        budget = Budget(10_000)
        self.assertEqual(budget.section("Notes", ["a", "b"], floor=SECTION_FLOOR, briefs=["A", "B"]), 0)
        self.assertEqual(budget.render(), "Notes\n\na\n\nb")
        spent = Budget(10)
        spent.add("x" * 20, force=True)
        self.assertEqual(spent.section("Records", ["r1", "r2"]), 2)
        self.assertNotIn("r1", spent.render())


class ReaderCase(unittest.TestCase):
    """A long chronicle handoff, then more notes, checkpoints and records than fit after it."""

    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        writer = open_session(self.ctx)
        self.store.insert_journal(kind="handoff", text=LONG_HANDOFF, subject="chronicle", session=writer,
                                  surface="chat", for_="all")
        for i in range(8):
            self.store.insert_journal(kind="note", text=f"Note {i}: " + "a detail worth reading " * 25, for_="all",
                                      subject="chronicle", session=writer, surface="chat")
        for i in range(6):
            self.store.insert_journal(kind="checkpoint", text=f"Checkpoint {i}: " + "done a thing " * 45,
                                      subject="chronicle", session=writer, surface="chat")
        for i in range(5):
            text = f"Pinned fact {i}: " + "pinned words " * 30
            self.store.insert_record(kind="fact", text=text, text_norm=text.lower(), source="stated", pinned=True,
                                     session=writer)
        for i in range(12):
            text = f"Recent fact {i}: " + "recent words " * 30
            self.store.insert_record(kind="fact", text=text, text_norm=text.lower(), source="stated", session=writer)

    def shown(self, text, label):
        return len(re.findall(rf"{label} \d+:", text))


class OpenerTests(ReaderCase):
    def test_the_handoff_stays_whole_and_every_section_shows_three(self):
        text = ok(self.ctx, "memory_open", subject="chronicle")
        self.assertIn(TAIL, text)                                   # the whole handoff, to its last line
        self.assertEqual(self.shown(text, "Note"), 3)
        self.assertIn("(+3 more (journal_read))", text)             # memory_open reads six notes
        self.assertEqual(self.shown(text, "Checkpoint"), 3)
        self.assertIn("(+2 more (journal_read))", text)
        self.assertEqual(self.shown(text, "Pinned fact"), 5)        # every pin, one line each
        self.assertIn("Pinned: 5, every one of them, one line each", text)
        self.assertEqual(self.shown(text, "Recent fact"), 3)        # and they take no room from the rest
        self.assertIn("(+7 more (memory_recent))", text)
        self.assertNotIn("journal_read with subject", text)
        pointers = re.findall(r"more characters; memory_search ([rj]_[0-9a-f]{10}) for the whole (entry|record)\)", text)
        self.assertEqual({kind for _id, kind in pointers}, {"entry", "record"})
        for entry_id, _kind in pointers:                             # every pointer leads to the entry whole
            whole = self.store.get_journal(entry_id) or self.store.get_record(entry_id)
            self.assertIn(whole["text"], ok(self.ctx, "memory_search", query=entry_id))

    def test_journal_read_shows_three_notes_and_three_checkpoints_after_the_handoff(self):
        sid = open_session(self.ctx)
        text = ok(self.ctx, "journal_read", session=sid, subject="chronicle")
        self.assertIn(TAIL, text)
        self.assertEqual(self.shown(text, "Note"), 3)
        self.assertIn('(+5 more (journal_read with kinds ["note"]))', text)
        self.assertEqual(self.shown(text, "Checkpoint"), 3)
        self.assertIn("(+3 more (raise limit or narrow with since))", text)

    def test_the_code_opening_stays_under_its_ceiling_and_points_at_the_rest(self):
        out = hook_start(self.store, {"session_id": UUID, "cwd": "/home/user/Chronicle",
                                      "hook_event_name": "SessionStart", "source": "startup"})
        context = out["hookSpecificOutput"]["additionalContext"]
        self.assertLessEqual(len(context), START_BUDGET)
        self.assertTrue(context.startswith(f"Chronicle session for this Claude Code session: {UUID}, subject chronicle."))
        handoff = self.store.journal_latest_handoff("chronicle")
        self.assertNotIn(TAIL, context)                             # the long handoff is cut ...
        self.assertIn(f"memory_search {handoff['id']} for the whole entry", context)    # ... with where it is whole
        self.assertEqual(self.shown(context, "Note"), 3)
        self.assertIn("(+3 more (journal_read))", context)
        self.assertEqual(self.shown(context, "Checkpoint"), 3)
        self.assertIn("(+1 more (journal_read))", context)
        self.assertEqual(self.shown(context, "Pinned fact"), 5)     # every pin, one line each
        self.assertIn("Pinned: 5, every one of them, one line each", context)
        self.assertLess(context.index("Pinned: 5"), context.index("Latest handoff"))    # before what can be left out
        for entry_id in re.findall(r"memory_search ([rj]_[0-9a-f]{10}) for the whole", context):
            self.assertTrue(self.store.get_journal(entry_id) or self.store.get_record(entry_id), entry_id)

    def test_with_room_to_spare_entries_come_whole(self):
        ctx = make_ctx()
        writer = open_session(ctx)
        ctx.store.insert_journal(kind="handoff", text="A short handoff.", subject="storefront", session=writer,
                                 surface="chat")
        for i in range(4):
            ctx.store.insert_journal(kind="note", text=f"Note {i}: short.", for_="all", session=writer, surface="chat")
        text = ok(ctx, "memory_open", subject="storefront")
        self.assertEqual(self.shown(text, "Note"), 4)
        self.assertNotIn("more characters", text)
        self.assertNotIn("more (", text)


class CodeOpeningTests(unittest.TestCase):
    """A crowded journal: five subjects with long handoffs and long tags, and more of everything else."""

    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        writer = open_session(self.ctx)
        tags = [f"a_long_tag_number_{i}" for i in range(6)]
        for subject in ("chronicle", "storefront", "lantern-guard", "website", "billing"):
            self.store.insert_journal(kind="handoff", text=f"{subject} handoff: " + "where it stands " * 320,
                                      subject=subject, tags=tags, session=writer, surface="chat", for_="all")
        for i in range(6):
            self.store.insert_journal(kind="note", text=f"Note {i}: " + "a long note " * 90, tags=tags, for_="all",
                                      subject="chronicle", session=writer, surface="chat")
            self.store.insert_journal(kind="checkpoint", text=f"Checkpoint {i}: " + "a long checkpoint " * 60,
                                      tags=tags, subject="chronicle", session=writer, surface="chat")
        for i in range(15):
            text = f"Pinned fact {i}: " + "a long pinned record " * 50
            self.store.insert_record(kind="fact", text=text, text_norm=text.lower(), source="stated", pinned=True,
                                     session=writer)

    def opening(self, session_id, cwd):
        out = hook_start(self.store, {"session_id": session_id, "cwd": cwd, "hook_event_name": "SessionStart"})
        return out["hookSpecificOutput"]["additionalContext"]

    def test_a_crowded_journal_opens_under_the_ceiling_with_every_section(self):
        cases = ((UUID, "/workspace/Chronicle", "subject chronicle."),
                 ("7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d", "/workspace", "no subject."))
        for session_id, cwd, head in cases:
            context = self.opening(session_id, cwd)
            self.assertLessEqual(len(context), START_BUDGET, cwd)
            self.assertTrue(context.startswith(f"Chronicle session for this Claude Code session: {session_id}, {head}"),
                            cwd)
            for section in ("Notes for this session", "Recent checkpoints", "Pinned: 15, every one of them"):
                self.assertIn(section, context, cwd)
            self.assertEqual(len(re.findall(r"Pinned fact \d+:", context)), 15)     # all fifteen, one line each
            self.assertNotIn("more pinned", context)
            self.assertNotIn("tags:", context)                         # headers stay short in the opening
            for entry_id in re.findall(r"memory_search ([rj]_[0-9a-f]{10}) for the whole", context):
                self.assertTrue(self.store.get_journal(entry_id) or self.store.get_record(entry_id), entry_id)

    def test_what_does_not_fit_is_left_out_and_the_last_line_says_where(self):
        with mock.patch.object(hooks, "START_BUDGET", 4500):
            context = self.opening(UUID, "/workspace/Chronicle")
        self.assertLessEqual(len(context), 4500)
        self.assertIn("Latest handoff for chronicle", context)
        self.assertTrue(context.endswith("\n\n" + START_CUT))
        pinned = [r["id"] for r in self.store.pinned_records()]
        self.assertEqual(len(pinned), 15)
        self.assertTrue(all(entry_id in context for entry_id in pinned))            # no pin is what was left out

    def test_memory_open_keeps_the_whole_handoff(self):
        text = ok(self.ctx, "memory_open", subject="chronicle")
        self.assertIn("where it stands " * 320, text)
        self.assertGreater(len(text), START_BUDGET)


class HardBudgetTests(unittest.TestCase):
    def test_a_hard_budget_refuses_forced_parts_past_its_limit_but_never_the_first(self):
        budget = Budget(50, hard=True)
        self.assertTrue(budget.add("h" * 80, force=True))              # the first part always goes in
        self.assertFalse(budget.add("x", force=True))
        self.assertTrue(budget.trimmed)
        self.assertEqual(budget.render(), "h" * 80)

    def test_a_hard_section_takes_its_title_with_its_first_entry_or_not_at_all(self):
        budget = Budget(40, hard=True)
        budget.add("head")
        self.assertEqual(budget.section("A title", ["e" * 60, "f"], floor=SECTION_FLOOR), 2)
        self.assertEqual(budget.render(), "head")
        self.assertTrue(budget.trimmed)

    def test_most_caps_a_section_and_counts_the_rest(self):
        budget = Budget(10_000, hard=True)
        self.assertEqual(budget.section("Notes", ["a", "b", "c", "d"], more_hint="journal_read", most=2), 2)
        self.assertEqual(budget.render(), "Notes\n\na\n\nb\n\n  (+2 more (journal_read))")
        self.assertFalse(budget.trimmed)

    def test_a_soft_budget_still_forces(self):
        budget = Budget(10)
        budget.add("x" * 20, force=True)
        self.assertTrue(budget.add("y" * 20, force=True))
        self.assertEqual(budget.render(), "x" * 20 + "\n\n" + "y" * 20)


class PointerTests(unittest.TestCase):
    def test_a_long_neighbor_and_a_page_snapshot_point_at_memory_search_too(self):
        ctx = make_ctx()
        sid = open_session(ctx)
        long = "The backup unit copies the database to S3 every night " + "with its own words " * 30
        near = record_id(ok(ctx, "memory_record", session=sid, kind="fact", source="stated", text=long))
        ok(ctx, "memory_record", session=sid, kind="fact", source="stated", text="Zanzibar is the unit's codename.")
        text = ok(ctx, "memory_search", session=sid, query="zanzibar")
        self.assertIn(f"near {near}: The backup unit copies", text)
        self.assertIn(f"more characters; memory_search {near} for the whole record)", text)
        self.assertIn(long.strip(), ok(ctx, "memory_search", query=near))

        # A page snapshot from before layout 15 retired the working page: history, found by search, read whole by
        # its id.
        page = "Live work: the restore drill. " + "Step by step notes for the drill. " * 40
        snapshot = ctx.store.insert_record(kind="reference", text=page, text_norm=f"page:{sid}:snapshot",
                                           source="inferred", tags=["page", sid], session=sid, surface="chat",
                                           system="page")
        self.assertEqual(record_id(ok(ctx, "memory_search", session=sid, query="restore drill")), snapshot)
        text = ok(ctx, "memory_search", session=sid, query="restore drill")
        self.assertIn(f"more characters; memory_search {snapshot} for the whole page)", text)
        self.assertIn(page.strip(), ok(ctx, "memory_search", query=snapshot))


class NoSubjectTests(unittest.TestCase):
    def test_a_session_says_no_subject_until_one_is_given(self):
        ctx = make_ctx()
        text = ok(ctx, "memory_open")
        sid = re.search(r"Session (s_[a-z0-9]+)", text).group(1)
        self.assertIn(f"Session {sid} (chat, no subject), new.", text)
        self.assertRegex(text, rf"· no subject · session {sid}$")
        reply = ok(ctx, "journal_write", session=sid, kind="note", text="written before the subject")
        self.assertRegex(reply, rf"· no subject · session {sid}$")

        text = ok(ctx, "memory_open", session=sid, subject="storefront")
        self.assertIn(f"Session {sid} (chat, subject storefront), resumed.", text)
        self.assertRegex(text, rf"· subject storefront · session {sid}$")
        self.assertIsNone(ctx.store.journal_entries(kinds=["note"], limit=1)[0]["subject"])   # earlier entries keep theirs
        self.assertNotIn("no subject", [s for s, _n in ctx.store.subjects_top(20)])

    def test_a_code_session_without_a_folder_says_so_at_start(self):
        store = make_ctx().store
        out = hook_start(store, {"session_id": UUID, "hook_event_name": "SessionStart"})
        self.assertIn(f"Claude Code session: {UUID}, no subject.", out["hookSpecificOutput"]["additionalContext"])


if __name__ == "__main__":
    unittest.main()
