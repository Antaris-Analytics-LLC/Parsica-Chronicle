"""The bulletin board (board.py, store layout 13): the user's open decisions, tasks, projects and posts, pinned at
the top of the journal and of every session's opening. Changed only through board_write, with the user's words
quoted, every change on record; once an item is made only its status changes (layout 19); reserved tags on journal
entries, checked by the server; journal_read by tag.

Stores are temporary folders only.
"""

import re
import sqlite3
import tempfile
import unittest

from parsica_chronicle import board, render, viewer
from parsica_chronicle.hooks import start_context
from parsica_chronicle.store import SCHEMA_VERSION, Store, StoreError
from parsica_chronicle.tools import call_tool, instructions

from helpers import db_path_of, make_ctx, ok, open_session, rewind

ASK = "put the board port on the board as a task"


def board_ok(ctx, **args) -> str:
    """board_write, which takes a name of its own, so not through helpers.ok."""
    text, is_error = call_tool("board_write", args, ctx)
    assert not is_error, f"board_write failed: {text}"
    return text


def board_fail(ctx, **args) -> str:
    text, is_error = call_tool("board_write", args, ctx)
    assert is_error, f"board_write was expected to refuse but returned: {text}"
    return text


class BoardCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        self.sid = open_session(self.ctx)

    def write(self, **args):
        args.setdefault("session", self.sid)
        args.setdefault("quote", ASK)
        return board_ok(self.ctx, **args)

    def add(self, item_type="task", name="Port the board to Chronicle", **args):
        reply = self.write(type=item_type, name=name, **args)
        return reply.split("added ", 1)[1].split(" ", 1)[0]


class RulesTests(unittest.TestCase):
    def test_types_statuses_and_which_close(self):
        self.assertEqual(board.STATUSES, {
            "decision": ("open", "in progress", "settled", "superseded"),
            "task": ("open", "in progress", "blocked", "done"),
            "project": ("active", "paused", "done", "retired"),
            "post": ("open", "in progress", "on hold", "seen", "answered", "closed"),
        })
        self.assertEqual({t: board.CLOSED[t] for t in board.TYPES},
                         {"decision": ("settled", "superseded"), "task": ("done",), "project": ("done", "retired"),
                          "post": ("closed",)})
        self.assertEqual(board.status_word(" In_Progress "), "in progress")
        self.assertEqual(board.status_word("in-progress"), "in progress")

    def test_a_quote_is_found_as_written_whatever_its_case_spaces_or_curly_quotes(self):
        prompts = ["Okay, put the board port   on the board as a task, thanks", "something else"]
        self.assertTrue(board.quote_held("Put the board port on the board as a task", prompts))
        self.assertTrue(board.quote_held("“put the board port on the board as a task”", prompts))
        self.assertFalse(board.quote_held("put the release on the board", prompts))
        self.assertFalse(board.quote_held("", prompts))

    def test_every_client_is_told_the_board_changes_only_when_the_user_asks(self):
        for background in (False, True):
            self.assertIn("change it with board_write only when the user asks, quoting their words",
                          instructions(background))


class WriteTests(BoardCase):
    def test_an_item_gets_a_typed_id_that_is_never_reused(self):
        first, second = self.add(), self.add(name="Second task")
        decision = self.add("decision", "Where the board lives")
        project = self.add("project", "Chronicle v1")
        self.assertEqual((first, second, decision, project), ("t-1", "t-2", "d-1", "p-1"))
        self.write(id="t-2", status="done")                     # closed, still on record
        self.assertEqual(self.add(name="Third task"), "t-3")

    def test_a_new_item_starts_at_its_types_first_status_and_takes_the_sessions_subject(self):
        ok(self.ctx, "memory_open", session=self.sid, subject="chronicle")
        item_id = self.add("project", "Chronicle v1", description="Ship the overhaul and the board.")
        item = self.store.board_item(item_id)
        self.assertEqual((item["status"], item["subject"], item["description"]),
                         ("active", "chronicle", "Ship the overhaul and the board."))

    def test_every_change_needs_the_users_words_and_keeps_them_with_the_model_and_how_it_is_known(self):
        self.assertIn("quote is required", board_fail(self.ctx, session=self.sid, type="task", name="x"))
        self.assertEqual(self.store.board_items(), [])
        item_id = self.add(model="claude-opus-5-5")
        reply = self.write(id=item_id, status="in progress", quote="start the port now")
        self.assertIn(f"{item_id}: changed status", reply)
        self.assertIn('The user\'s words, kept with the change: "start the port now"', reply)
        changes = self.store.board_changes(item_id)
        self.assertEqual([(c["what"], c["before"], c["after"], c["quote"]) for c in changes], [
            ("status", "open", "in progress", "start the port now"),
            ("added", None, "task, open: Port the board to Chronicle", ASK)])
        self.assertEqual((changes[1]["model"], changes[1]["model_from"], changes[1]["session"]),
                         ("claude-opus-5-5", "write", self.sid))
        self.assertEqual((changes[0]["model"], changes[0]["model_from"]), (None, None))     # none named, none known
        self.assertIn("claude-opus-5-5 by its own word", board.change_line(changes[1]))

    def test_the_server_checks_the_quote_against_the_sessions_own_prompts_and_never_refuses_on_it(self):
        self.store.insert_turn(self.sid, 1, f"Okay, {ASK} please", "Done.")
        found = self.write(type="task", name="Found")
        self.assertIn("(found in this session's own prompts)", found)
        missing = self.write(type="task", name="Missing", quote="words the user never typed")
        self.assertIn("(not found in this session's own prompts)", missing)
        self.assertEqual(len(self.store.board_items()), 2)                       # both written
        other = make_ctx(path=str(db_path_of(self.ctx).parent))
        chat_sid = open_session(other, surface="chat")
        reply = board_ok(other, session=chat_sid, type="task", name="From chat", quote=ASK)
        self.assertIn("(this session keeps no prompts to check it against)", reply)
        self.assertEqual([c["quote_found"] for c in self.store.board_changes("t-3")], [None])
        self.assertEqual([c["quote_found"] for c in self.store.board_changes("t-1")], [1])
        self.assertEqual([c["quote_found"] for c in self.store.board_changes("t-2")], [0])

    def test_a_status_must_be_one_of_its_types(self):
        item_id = self.add()
        reply = board_fail(self.ctx, session=self.sid, id=item_id, status="settled", quote=ASK)
        self.assertIn("a task's status is one of open, in progress, blocked, done; nothing was changed", reply)
        self.assertIn("a decision's status is one of open, in progress, settled, superseded",
                      board_fail(self.ctx, session=self.sid, type="decision", name="x", status="done", quote=ASK))
        self.assertIn("no board item has the id t-9", board_fail(self.ctx, session=self.sid, id="t-9",
                                                                 status="done", quote=ASK))

    def test_a_closed_item_leaves_the_board_stays_on_record_and_can_come_back(self):
        item_id = self.add()
        reply = self.write(id=item_id, status="done")
        self.assertIn("It is closed, so it leaves the board and stays on record", reply)
        self.assertEqual(self.store.board_items(), [])
        self.assertEqual(self.store.board_item(item_id)["status"], "done")
        self.write(id=item_id, status="open")
        self.assertEqual([i["id"] for i in self.store.board_items()], [item_id])
        self.assertIn("already holds those values; nothing was changed", self.write(id=item_id, status="open"))

    def test_the_gate_and_the_caps(self):
        token = "sk-ant-" + "api03-" + "A" * 40
        self.assertIn("refused", board_fail(self.ctx, session=self.sid, type="task", name=f"use {token}", quote=ASK))
        self.assertIn("refused", board_fail(self.ctx, session=self.sid, type="task", name="x",
                                            quote=f"here is {token}"))
        self.assertIn("name is 81 characters", board_fail(self.ctx, session=self.sid, type="task",
                                                          name="n" * 81, quote=ASK))
        self.assertEqual(self.store.board_items(), [])
        self.assertEqual(self.store.board_counts(), {"open": 0, "closed": 0})


class ShownTests(BoardCase):
    def setUp(self):
        super().setUp()
        self.task = self.add(description="Carry the board over before release.", subject="chronicle")
        self.decision = self.add("decision", "Search by status", subject="website")
        self.closed = self.add(name="Old task")
        self.write(id=self.closed, status="done")

    def test_memory_open_pins_the_open_items_first(self):
        out = ok(self.ctx, "memory_open", session=self.sid)
        self.assertIn("Board: open decisions, tasks, projects and posts (2 open)", out)
        self.assertIn(f"{self.task}  task, open (chronicle): Port the board to Chronicle. Carry the board over "
                      "before release.", out)
        self.assertLess(out.index("Board: "), out.index("Recent checkpoints"))
        self.assertNotIn("Old task", out)

    def test_journal_read_shows_the_board_and_the_claude_code_opening_lists_it_by_name(self):
        self.assertIn("Board: open decisions, tasks, projects and posts (2 open)",
                      ok(self.ctx, "journal_read", session=self.sid))
        session = self.store.register_session("cc-board", "code", subject="chronicle")
        opening = start_context(self.store, session)
        self.assertIn(f"  {self.decision}  decision, open (website): Search by status", opening)
        self.assertNotIn("Carry the board over", opening)                        # names only, where room is short
        self.assertLess(opening.index("Board: "), opening.index("Recent checkpoints"))

    def test_a_codex_session_sees_the_whole_board_as_a_claude_code_one_does(self):
        """Every project's items, for a Codex session as for a Claude Code one, in the opening, journal_read and
        memory_open alike."""
        session = self.store.register_session("codex-board", "codex", subject="chronicle")
        opening = start_context(self.store, session)
        self.assertIn("Board: open decisions, tasks, projects and posts (2 open)", opening)
        self.assertIn(f"{self.decision}  decision, open (website): Search by status", opening)
        for tool in ("journal_read", "memory_open"):
            self.assertIn("Search by status", ok(self.ctx, tool, session="codex-board"), tool)

    def test_an_empty_board_shows_nothing(self):
        empty = make_ctx()
        out = ok(empty, "memory_open", session=open_session(empty))
        self.assertNotIn("Board:", out)
        self.assertNotIn("Board:", start_context(empty.store, empty.store.register_session("cc-empty", "code")))

    def test_the_journal_page_pins_it_on_the_newest_page_escaped(self):
        text = render.journal_page(self.store)
        self.assertIn("Board: open decisions, tasks, projects and posts (2 open)", text)
        page = render.journal_page_html(self.store)
        self.assertIn(f'<span class="caps gold">task</span><a class="btitle" href="/journal.md?tag=item%3A{self.task}">'
                      'Port the board to Chronicle</a><span class="caps dim">open</span>'
                      f'<span class="say dim">{self.task}</span>', page)
        hostile = self.add(name='<script>alert(1)</script>')
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", render.journal_page_html(self.store))
        self.assertNotIn("<script>alert(1)", render.journal_page_html(self.store))
        self.assertTrue(hostile)

    def test_the_store_viewer_counts_open_and_closed_items(self):
        page = viewer.overview_page(self.store, base="")
        self.assertIn("board items open, on the journal's board", page)
        self.assertEqual(self.store.board_counts(), {"open": 2, "closed": 1})


class TagTests(BoardCase):
    def test_reserved_tags_are_checked_and_the_entry_is_written_either_way(self):
        item_id = self.add()
        reply = ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="Done: the port's first half.",
                   tags=[f"item:{item_id}", "status:in-progress", "type:task", "item:t-99", "status:settled",
                         "chronicle"])
        entry = self.store.journal_entries(limit=1)[0]
        self.assertEqual(entry["tags"], [f"item:{item_id}", "status:in progress", "type:task", "chronicle"])
        self.assertEqual(entry["subject"], "chronicle")                          # a reserved tag is never one
        self.assertIn("Reserved tags left off: item:t-99: no board item has that id; status:settled: a status is "
                      "one of open, in progress, blocked, done", reply)
        self.assertEqual(self.store.board_item(item_id)["status"], "open")       # a tag never moves the board

    def test_an_entry_with_only_reserved_tags_takes_no_subject_from_them(self):
        item_id = self.add()
        ok(self.ctx, "journal_write", session=self.sid, kind="note", text="Filed under the item alone.",
           tags=[f"item:{item_id}", "type:task"])
        entry = self.store.journal_entries(limit=1)[0]
        self.assertEqual((entry["tags"], entry["subject"]), ([f"item:{item_id}", "type:task"], None))

    def test_journal_read_by_tag_reads_an_items_record_and_its_entries(self):
        item_id = self.add()
        self.write(id=item_id, status="blocked", quote="block it until the tests are in")
        ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="Blocked on the store tests.",
           tags=[f"item:{item_id}"])
        ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text="Something else entirely.")
        out = ok(self.ctx, "journal_read", session=self.sid, tag=f"item:{item_id}")
        self.assertIn(f"Board item {item_id}", out)
        self.assertIn("status: open to blocked", out)
        self.assertIn('Quoted: "block it until the tests are in"', out)
        self.assertIn(f"Entries tagged item:{item_id}, newest first", out)
        self.assertIn("Blocked on the store tests.", out)
        self.assertNotIn("Something else entirely.", out)


PR_LINK = {"kind": "PR", "title": "Writer fix 4", "address": "https://github.com/example/chronicle/pull/42"}
PLAN_LINK = {"kind": "entry", "title": "The part 3 plan", "address": "j_5f6a7b8c9d"}


class ShapeTests(BoardCase):
    """Store layout 19: posts, a decision's in progress, links, and once made only the status."""

    def test_a_post_gets_a_b_id_and_takes_the_six_statuses(self):
        post = self.add("post", "Is the front page dark by default?")
        self.assertEqual(post, "b-1")
        for status in ("in progress", "on hold", "seen", "answered"):
            self.assertIn(f"{post}: changed status", self.write(id=post, status=status))
        self.assertIn("a post's status is one of open, in progress, on hold, seen, answered, closed; nothing was "
                      "changed", board_fail(self.ctx, session=self.sid, id=post, status="done", quote=ASK))
        self.assertIn("It is closed, so it leaves the board", self.write(id=post, status="closed"))
        self.assertEqual(self.store.board_items(), [])
        self.assertEqual(self.add("post", "A second question"), "b-2")              # never reused

    def test_a_decision_is_in_progress_and_no_longer_interim(self):
        decision = self.add("decision", "Where categories-2 lives")
        self.assertIn("changed status", self.write(id=decision, status="in progress"))
        self.assertIn("a decision's status is one of open, in progress, settled, superseded",
                      board_fail(self.ctx, session=self.sid, id=decision, status="interim", quote=ASK))

    def test_links_are_given_when_an_item_is_made_and_shown_with_it(self):
        item = self.add("task", "Review the writer fixes", links=[PR_LINK, PLAN_LINK])
        self.assertEqual(self.store.board_item(item)["links"], [
            {"kind": "pr", "title": "Writer fix 4", "address": "https://github.com/example/chronicle/pull/42"},
            {"kind": "entry", "title": "The part 3 plan", "address": "j_5f6a7b8c9d"}])
        shown = ok(self.ctx, "journal_read", session=self.sid)
        self.assertIn("Links: PR Writer fix 4: https://github.com/example/chronicle/pull/42; entry The part 3 plan: "
                      "j_5f6a7b8c9d", shown)
        self.assertNotIn("Writer fix 4", board.line(self.store.board_item(item), brief=True))   # openings stay short

    def test_a_link_must_be_whole_and_of_a_known_kind(self):
        def refused(links):
            return board_fail(self.ctx, session=self.sid, type="task", name="Linked", quote=ASK, links=links)
        self.assertIn("link 1's kind is one of document, repo, pr, page, issue, commit, branch, file, release, site, "
                      "dataset, entry, record, item, session, chat, meeting, other",
                      refused([{"kind": "ticket", "title": "x", "address": "y"}]))
        self.assertIn("link 2 needs a title", refused([PR_LINK, {"kind": "repo", "title": "", "address": "y"}]))
        self.assertIn("link 1 needs an address of 300 characters at most",
                      refused([{"kind": "site", "title": "x", "address": "y" * 301}]))
        self.assertIn("links is a list of at most 8", refused([PR_LINK] * 9))
        token = "sk-ant-" + "api03-" + "A" * 40                                   # assembled, not a real key
        self.assertIn("refused", refused([{"kind": "other", "title": "the key", "address": f"see {token}"}]))
        self.assertIn("refused", refused([{"kind": "other", "title": f"use {token}", "address": "x"}]))
        self.assertEqual(self.store.board_items(), [])                               # nothing was added

    def test_a_links_title_is_80_characters_at_most(self):
        """No test held a link title's 80 characters before this one. A title of 80 is taken whole; one of 81 is
        refused, and nothing is added."""
        item = self.add("task", "Linked at the edge",
                        links=[{"kind": "pr", "title": "t" * 80, "address": "https://example.com/pull/1"}])
        self.assertEqual(self.store.board_item(item)["links"][0]["title"], "t" * 80)
        self.assertIn("link 1 needs a title of 80 characters at most; nothing was added",
                      board_fail(self.ctx, session=self.sid, type="task", name="Linked past it", quote=ASK,
                                 links=[{"kind": "pr", "title": "t" * 81, "address": "https://example.com/pull/2"}]))
        self.assertEqual([i["id"] for i in self.store.board_items()], [item])     # nothing was added

    def test_the_links_table_takes_every_kind_the_board_names_and_no_other(self):
        """Before this test, nothing held the links table's kinds, in the store's own schema, to board.LINK_KINDS, the
        kinds board_write takes. A kind added to one and not the other would be taken by the tool and refused by the
        table, or the other way round. The two lists are the same, and the table takes a link of every kind on them."""
        with self.store.connect() as conn:
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
                               ("board_links",)).fetchone()[0]
        listed = re.findall(r"'([^']*)'", re.search(r"CHECK \(kind IN \(([^)]*)\)\)", sql).group(1))
        self.assertEqual(sorted(listed), sorted(board.LINK_KINDS))
        self.assertEqual(len(set(listed)), len(listed))
        links = [{"kind": kind, "title": kind, "address": f"https://example.com/{kind}"} for kind in board.LINK_KINDS]
        item = self.store.board_add(item_type="task", name="Every kind", status="open", description="", subject=None,
                                    change={"quote": ASK, "session": self.sid, "surface": "chat"}, links=links)
        self.assertEqual([link["kind"] for link in item["links"]], list(board.LINK_KINDS))

    def test_once_made_only_the_status_changes(self):
        item = self.add(description="Carry the board over before release.", links=[PLAN_LINK])
        before = self.store.board_item(item)
        changes = len(self.store.board_changes(item))
        for field, value in (("name", "Another name"), ("description", "Another line"), ("subject", "website"),
                             ("type", "decision"), ("links", [PR_LINK])):
            reply = board_fail(self.ctx, session=self.sid, id=item, quote=ASK, **{field: value})
            self.assertIn(f"only an item's status changes once it is made, so {field} cannot; nothing was changed",
                          reply)
        self.assertEqual(self.store.board_item(item), before)
        self.assertEqual(len(self.store.board_changes(item)), changes)
        with self.assertRaisesRegex(Exception, "only a board item's status changes once it is made, not its name"):
            self.store.board_update(item, {"name": "Another name"}, {"quote": ASK})
        self.assertIn(f"{item}: changed status", self.write(id=item, status="blocked"))

    def test_reserved_tags_know_posts(self):
        post = self.add("post", "Is the front page dark by default?")
        reply = ok(self.ctx, "journal_write", session=self.sid, kind="note", text="Asked about the dark default.",
                   tags=[f"item:{post}", "type:post", "status:on-hold", "status:done"])
        entry = self.store.journal_entries(limit=1)[0]
        self.assertEqual(entry["tags"], [f"item:{post}", "type:post", "status:on hold"])
        self.assertIn("status:done: a status is one of open, in progress, on hold, seen, answered, closed", reply)


def rewind_board_to_18(path):
    """A layout 18 store, exactly as main's code made one (helpers.rewind), from a store at the current layout: no
    post type, no links table. The connection it returns has foreign keys off."""
    rewind(path, 18)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


class LayoutTests(unittest.TestCase):
    def test_a_layout_18_store_takes_posts_and_its_interim_decision_moves_to_in_progress(self):
        ctx = make_ctx()
        store = ctx.store
        asked = {"quote": ASK, "session": "s_before", "surface": "chat"}
        decision = store.board_add(item_type="decision", name="Where categories-2 lives", status="open",
                                   description="", subject="storefront", change=asked)["id"]
        task = store.board_add(item_type="task", name="Port the board", status="open", description="",
                               subject="chronicle", change=asked)["id"]
        store.board_update(decision, {"status": "settled"}, asked)
        conn = rewind_board_to_18(db_path_of(ctx))
        conn.execute("BEGIN")
        conn.execute("UPDATE board_items SET status = 'interim', closed_at = NULL WHERE id = ?", (decision,))
        conn.execute("INSERT INTO board_changes (item, at, what, before, after, quote, session, surface)"
                     " VALUES (?, '2026-11-25T10:00:00Z', 'status', 'settled', 'interim', 'make it interim',"
                     " 's_before', 'chat')", (decision,))
        conn.execute("COMMIT")
        with self.assertRaises(sqlite3.IntegrityError):                          # layout 18: no post type
            conn.execute("INSERT INTO board_items (id, type, name, status, created_at, updated_at)"
                         " VALUES ('b-1', 'post', 'x', 'open', 'now', 'now')")
        items_before = conn.execute("SELECT id, type, name, description, subject, created_at FROM board_items"
                                    " ORDER BY id").fetchall()
        changes_before = conn.execute("SELECT * FROM board_changes ORDER BY cid").fetchall()
        conn.close()

        moved = Store(db_path_of(ctx))
        conn = sqlite3.connect(db_path_of(ctx))
        try:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0], "26")
            self.assertEqual(conn.execute("SELECT id, type, name, description, subject, created_at FROM board_items"
                                          " ORDER BY id").fetchall(), items_before)
            changes = conn.execute("SELECT * FROM board_changes ORDER BY cid").fetchall()
            self.assertEqual(changes[:len(changes_before)], changes_before)            # the record as written
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            conn.close()
        self.assertEqual((moved.board_item(decision)["status"], moved.board_item(task)["status"]),
                         ("in progress", "open"))
        [latest, *_] = moved.board_changes(decision)
        self.assertEqual((latest["what"], latest["before"], latest["after"], latest["quote"], latest["session"]),
                         ("status", "interim", "in progress", board.INTERIM_QUOTE, None))
        self.assertIn('the move to store layout 19', board.change_line(latest))
        self.assertIn("no session's prompts to check it against", board.change_line(latest))
        post = moved.board_add(item_type="post", name="Asked and answered", status="open", description="",
                               subject=None, change=asked, links=[{"kind": "pr", "title": "t", "address": "a"}])
        self.assertEqual((post["id"], post["links"][0]["kind"]), ("b-1", "pr"))

    def test_a_row_out_of_place_in_another_table_does_not_stop_the_boards_move(self):
        """The move checks the board's own two tables, so what it says when it stops is true."""
        ctx = make_ctx()
        asked = {"quote": ASK, "session": "s_before", "surface": "chat"}
        task = ctx.store.board_add(item_type="task", name="Port the board", status="open", description="",
                                   subject="chronicle", change=asked)["id"]
        conn = rewind_board_to_18(db_path_of(ctx))                # foreign keys are off on this connection
        conn.execute("INSERT INTO oauth_grants (id, client_id, scope, resource, approved_at)"
                     " VALUES ('g_stray', 'c_gone', 'chronicle', 'https://journal.example', '2026-11-25T10:00:00Z')")
        self.assertEqual(len(conn.execute("PRAGMA foreign_key_check").fetchall()), 1)     # a grant with no client
        conn.close()
        moved = Store(db_path_of(ctx))
        self.assertEqual(moved.stats()["schema_version"], SCHEMA_VERSION)
        self.assertEqual(moved.board_item(task)["status"], "open")
        post = moved.board_add(item_type="post", name="Asked and answered", status="open", description="",
                               subject=None, change=asked)
        self.assertEqual(post["type"], "post")

    def test_a_board_change_with_no_item_still_stops_the_move(self):
        ctx = make_ctx()
        asked = {"quote": ASK, "session": "s_before", "surface": "chat"}
        ctx.store.board_add(item_type="task", name="Port the board", status="open", description="",
                            subject="chronicle", change=asked)
        conn = rewind_board_to_18(db_path_of(ctx))
        conn.execute("INSERT INTO board_changes (item, at, what, before, after, quote, session, surface)"
                     " VALUES ('t-99', '2026-11-25T10:00:00Z', 'status', 'open', 'done', 'close it', 's_before',"
                     " 'chat')")
        conn.close()
        with self.assertRaises(StoreError) as stopped:
            Store(db_path_of(ctx))
        self.assertIn("the board's changes or links no longer match its items; nothing was changed",
                      str(stopped.exception))

    def test_a_layout_12_store_gets_the_board_and_keeps_everything_else(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(path)
        entry, _ = store.insert_journal(kind="note", text="Kept as it was.")
        rewind(path, 12)
        conn = sqlite3.connect(path)
        before = conn.execute("SELECT * FROM journal").fetchall()
        conn.close()
        upgraded = Store(path)
        self.assertEqual((upgraded.meta_get("schema_version"), SCHEMA_VERSION), ("26", 26))
        self.assertEqual(upgraded.board_items(), [])
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("SELECT * FROM journal").fetchall(), before)
        conn.close()
        self.assertEqual(upgraded.get_journal(entry)["text"], "Kept as it was.")


if __name__ == "__main__":
    unittest.main()
