"""The front page and the journal page's tag filter. The front page, GET /, behind the journal page's login: the
board's posted items with status, project, links and approved tags, the pins under each posted project, the newest
handoffs and notes; read only, no form, no script, every word escaped, and only an http or https address a link. The
journal page and journal_read filter by tag, posted being every entry filed under an item on the board. Temporary
stores only; no network."""

import base64
import hashlib
import re
import sqlite3
import unittest
from contextlib import contextmanager
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import enrich, look, render
from parsica_chronicle.app import create_app
from parsica_chronicle.store import PinWords, Store, iso

from fakes import good_output
from helpers import TOKEN, fail, make_config, make_ctx, ok, open_session

ASKED = {"quote": "put it on the board", "session": "s_test", "surface": "code"}
BASE = "https://chronicle.example"


def basic(password):
    return {"Authorization": "Basic " + base64.b64encode(f"me:{password}".encode()).decode()}


class FrontCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        self.sid = open_session(self.ctx)
        add = self.store.board_add
        self.project = add(item_type="project", name="Website", status="active", description="The public site.",
                           subject="website", change=ASKED)["id"]
        self.task = add(item_type="task", name="Move the deploy window", status="open", description="",
                        subject="website", change=ASKED, links=[
                            {"kind": "pr", "title": "Deploy window", "address": "https://github.com/example/site/pull/7"},
                            {"kind": "other", "title": "A trap", "address": "javascript:alert(1)"}])["id"]
        self.done = add(item_type="task", name="Old and done", status="done", description="", subject="website",
                        change=ASKED)["id"]
        self.post = add(item_type="post", name="Is the front page dark by default?", status="open", description="",
                        subject=None, change=ASKED)["id"]
        self.pinned = self.store.insert_record(kind="preference", text="Website pages stay dark by default.",
                                               text_norm="website pages stay dark by default.", source="stated")
        self.store.pin(self.pinned, pinned=True, project="website", words=PinWords(quote="pin it"), fields={})
        self.elsewhere = self.store.insert_record(kind="fact", text="Billing closes on the fifth.",
                                                  text_norm="billing closes on the fifth.", source="stated")
        self.store.pin(self.elsewhere, pinned=True, project="billing", words=PinWords(quote="pin it"), fields={})
        self.handoff, _ = self.store.insert_journal(kind="handoff", text="Pick up the deploy window.",
                                                    subject="website", tags=["item:" + self.task])
        self.note, _ = self.store.insert_journal(kind="note", text="The invoice budget moved.", for_="all",
                                                 tags=["item:" + self.done], infer_subject=False)


class PageTests(FrontCase):
    def test_the_front_page_shows_what_is_posted_with_its_tags_links_and_pins(self):
        text = render.front_page(self.store, base=BASE)
        for item in (self.project, self.task, self.post):
            self.assertIn(f"  {item}  ", text)
        self.assertNotIn(f"  {self.done}  ", text)                                # closed: not posted
        self.assertIn("Tags: posted, type:task, status:open", text)
        self.assertIn(f"Filed under it: {BASE}/journal.md?tag=item%3A{self.task}", text)
        self.assertIn("Links: PR Deploy window: https://github.com/example/site/pull/7", text)
        under_project = text.split(f"  {self.project}  ", 1)[1].split(f"  {self.task}  ", 1)[0]
        self.assertIn(f"Pinned for it:\n      {self.pinned}  preference: Website pages stay dark", under_project)
        self.assertNotIn(self.elsewhere, text)                                    # its project is not posted
        self.assertIn(self.handoff, text.split("Latest handoffs, one per project", 1)[1])
        self.assertIn(self.note, text.split("Newest notes", 1)[1])

    def test_the_web_page_reads_only_escapes_everything_and_links_only_web_addresses(self):
        self.store.board_add(item_type="post", name="<script>alert(1)</script>", status="open", description="",
                             subject=None, change=ASKED)
        page = render.front_page_html(self.store, base=BASE)
        self.assertNotIn("<form", page)
        self.assertNotIn("<script", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertIn('<a href="https://github.com/example/site/pull/7" rel="noreferrer">', page)
        self.assertNotIn('href="javascript:', page)
        self.assertIn("A trap: javascript:alert(1)", page)                        # shown as words
        self.assertIn(f'href="{BASE}/journal.md?tag=item%3A{self.task}">Move the deploy window</a>', page)
        for tag in ("posted", "type%3Atask", "status%3Aopen"):
            self.assertIn(f'href="{BASE}/journal.md?tag={tag}"', page)
        self.assertIn(f'href="{BASE}/journal.md?subject=website"', page)
        self.assertNotIn("financial", page)                                       # no category on this page

    def test_each_card_says_how_many_entries_are_filed_under_it_and_opens_them(self):
        """The line the approved canvas ends a card with: how many journal entries are filed under the item, one,
        many or none, a link to the journal page that lists exactly those, in gold at the card's own text size.
        The plain-text page stays as it was."""
        self.store.insert_journal(kind="checkpoint", text="Moved the deploy window to Tuesdays.", subject="website",
                                  tags=["item:" + self.task])
        self.store.insert_journal(kind="note", text="The public site is up.", for_="all", subject="website",
                                  tags=["item:" + self.project])
        page = render.front_page_html(self.store, base=BASE)
        cards = {re.search(r'<span class="id">([^<]+)</span>', card).group(1): card
                 for card in page.split('<article class="item">')[1:]}
        said = {self.task: "2 entries filed under it", self.project: "1 entry filed under it",
                self.post: "0 entries filed under it"}
        self.assertEqual(set(cards), set(said))                                   # the closed task has no card
        for item, words in said.items():
            with self.subTest(item=item):
                self.assertIn(f'<a class="filed" href="{BASE}/journal.md?tag=item%3A{item}">{words}</a>', cards[item])
                self.assertEqual(self.store.journal_count(tag=f"item:{item}"), int(words.split()[0]))
                self.assertIn('<span class="kind">', cards[item])               # everything else stays
                self.assertIn(f'href="{BASE}/journal.md?tag=posted"', cards[item])
        rule = re.search(r"\.item \.filed\{([^}]*)\}", look.STYLE)
        self.assertIsNotNone(rule)
        self.assertIn("color:var(--gold)", rule.group(1))
        self.assertNotIn("font-size", rule.group(1))                               # the card's own text size
        text = render.front_page(self.store, base=BASE)
        self.assertNotIn("entries filed under it", text)
        self.assertNotIn("entry filed under it", text)

    def test_the_route_needs_the_login_and_answers_a_browser_with_the_page(self):
        client = TestClient(create_app(make_config(str(self.store.db_path.parent)), self.store))
        refused = client.get("/")
        self.assertEqual(refused.status_code, 401)
        self.assertIn("Basic", refused.headers["www-authenticate"])
        page = client.get("/", headers={**basic(TOKEN), "Accept": "text/html"})
        self.assertEqual(page.status_code, 200)
        policy = page.headers["content-security-policy"]
        self.assertTrue(policy.startswith("default-src 'none'; style-src 'sha256-"))          # no script, nothing loaded
        [style] = re.findall(r"<style>(.*?)</style>", page.text, re.S)
        mark = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
        self.assertIn(f"'sha256-{mark}'", policy)                              # the browser applies its style
        self.assertIn("form-action 'none'", policy)
        self.assertIn("<title>Chronicle board</title>", page.text)
        self.assertIn("<h1>What Every Session Sees First</h1>", page.text)
        words = client.get("/", headers=basic(TOKEN))
        self.assertTrue(words.headers["content-type"].startswith("text/plain"))
        self.assertIn("# Chronicle front page", words.text)


class FilterTests(FrontCase):
    def test_the_journal_page_keeps_to_a_tag_or_to_what_is_posted(self):
        other, _ = self.store.insert_journal(kind="checkpoint", text="Nothing filed.")
        one = render.journal_page(self.store, tag=f"item:{self.task}", base=BASE)
        self.assertIn(self.handoff, one)
        self.assertNotIn(self.note, one)
        self.assertNotIn(other, one)
        self.assertIn(f"tagged item:{self.task}", one)
        posted = render.journal_page(self.store, tag="posted", base=BASE)
        self.assertIn(self.handoff, posted)
        self.assertNotIn(self.note, posted)                                        # filed under a closed item
        self.assertIn("filed under items on the board", posted)
        later, _ = self.store.insert_journal(kind="checkpoint", text="Moved it.", tags=["item:" + self.task])
        paged = render.journal_page(self.store, tag="posted", limit=1, base=BASE)
        self.assertIn(later, paged)
        self.assertIn("Next page:\n" + BASE + "/journal.md?tag=posted&limit=1&before=", paged)   # it stays on
        self.assertIn(self.handoff, render.journal_page_html(self.store, tag="posted", base=BASE))

    def test_a_page_kept_to_a_tag_counts_only_the_entries_that_carry_it(self):
        """Before this test, nothing held the tag in journal_order, the order a page's count and its grid of pages come
        from. Without it, one tagged entry read "entry 1 of 5, page 1 of 3", the rest of the journal counted as older
        entries the page did not show."""
        for n in range(4):
            self.store.insert_journal(kind="checkpoint", text=f"Untagged, number {n}.")
        tagged, _ = self.store.insert_journal(kind="checkpoint", text="The one tagged.", tags=["lantern"])
        for page in (render.journal_page(self.store, tag="lantern", limit=2, base=BASE),
                     render.journal_page_html(self.store, tag="lantern", limit=2, base=BASE)):
            with self.subTest(page=page[:40]):
                self.assertIn(tagged, page)
                self.assertIn("Newest first: entry 1 of 1, tagged lantern, as of", page)
                self.assertNotIn("page 1 of", page)
                self.assertNotIn("before=", page)                        # no older page to go to

    def test_the_route_takes_a_tag_and_refuses_one_it_cannot_read(self):
        client = TestClient(create_app(make_config(str(self.store.db_path.parent)), self.store))
        shown = client.get("/journal.md", params={"tag": f"Item:{self.task}"}, headers=basic(TOKEN))
        self.assertIn(self.handoff, shown.text)
        self.assertNotIn(self.note, shown.text)
        for bad in ("x" * 81, "two\nlines"):                     # longer than a tag can be, or no tag at all
            with self.subTest(tag=bad[:12]):
                self.assertEqual(client.get("/journal.md", params={"tag": bad}, headers=basic(TOKEN)).status_code, 400)

    def test_every_tag_a_session_can_write_can_be_asked_for_on_the_page(self):
        """The page reads a tag the way a write keeps one, so no tag a tool takes is refused by it."""
        client = TestClient(create_app(make_config(str(self.store.db_path.parent)), self.store))
        for tag in ("c++", "café", "release notes", "q&a/2026", "#Mixed.Case"):
            with self.subTest(tag=tag):
                reply = ok(self.ctx, "journal_write", session=self.sid, kind="checkpoint", text=f"Tagged {tag}.",
                           tags=[tag])
                entry = re.search(r"(j_[0-9a-f]{10}) written", reply).group(1)
                self.assertIn(entry, ok(self.ctx, "journal_read", session=self.sid, tag=tag))
                words = client.get("/journal.md", params={"tag": tag}, headers=basic(TOKEN))
                self.assertEqual(words.status_code, 200)
                self.assertIn(entry, words.text)
                self.assertNotIn(self.handoff, words.text)
                page = client.get("/journal.md", params={"tag": tag}, headers={**basic(TOKEN), "Accept": "text/html"})
                self.assertEqual(page.status_code, 200)
                self.assertIn(entry, page.text)

    def close_the_board_before_the_entries_are_read(self):
        """Another writer, between two of the page's reads: every item on the board is closed."""
        read, done = Store.journal_entries, []

        def entries(store, **asked):
            if not done:
                done.append(True)
                other = sqlite3.connect(str(self.store.db_path))
                other.execute("UPDATE board_items SET closed_at = ? WHERE closed_at IS NULL", (iso(),))
                other.commit()
                other.close()
            return read(store, **asked)
        return mock.patch.object(Store, "journal_entries", entries)

    def test_a_page_is_built_from_one_moment_of_the_store(self):
        """The order and the entries are read as of the same moment."""
        with self.close_the_board_before_the_entries_are_read():
            page = render.journal_page(self.store, tag="posted", base=BASE)
        self.assertIn(self.handoff, page)                                   # as of the moment the page was begun
        after = render.journal_page(self.store, tag="posted", base=BASE)
        self.assertNotIn(self.handoff, after)
        self.assertIn("No journal entries, filed under items on the board", after)

    def test_a_page_with_nothing_on_it_has_no_next_page(self):
        """A second guard: even with its reads at two moments, a page never looks for the last of no entries."""
        @contextmanager
        def no_snapshot(store):
            yield

        for build in (render.journal_page, render.journal_page_html):
            with self.subTest(build=build.__name__):
                with self.store.connect() as conn:                          # the board open again
                    conn.execute("UPDATE board_items SET closed_at = NULL WHERE id IN (?, ?, ?)",
                                 (self.project, self.task, self.post))
                with mock.patch.object(Store, "reading", no_snapshot), \
                        self.close_the_board_before_the_entries_are_read():
                    page = build(self.store, tag="posted", base=BASE)
                self.assertNotIn(self.handoff, page)
                self.assertNotIn("Next page", page)

    def test_the_subject_and_seat_links_keep_the_tag(self):
        """Narrowing to a subject or a seat stays inside the tag; Every entry is the way out of it."""
        tag = f"item:{self.task}"
        kept = "tag=item%3A" + self.task
        words = render.journal_page(self.store, tag=tag, base=BASE)
        for start in ("Subjects:", "Seats:"):
            [line] = [line for line in words.splitlines() if line.startswith(start)]
            self.assertIn(kept, line)
        [every] = [line for line in words.splitlines() if line.startswith("Every entry:")]
        self.assertNotIn("tag=", every)
        page = render.journal_page_html(self.store, tag=tag, base=BASE)
        chips = re.findall(r'<a class="chip[^"]*" href="([^"]+)"', page)
        cards = re.findall(r'<a class="(?:seat|subject) [^"]*" href="([^"]+)"', page)
        self.assertTrue(chips and cards)
        self.assertEqual([href for href in chips + cards if kept not in href], [])
        [out] = re.findall(r'<a href="([^"]+)">Every entry</a>', page)
        self.assertNotIn("tag=", out)

    def test_the_word_posted_is_reserved_on_new_writes(self):
        before = self.store.stats()["counts"]
        self.assertIn('the tag "posted" is reserved', fail(self.ctx, "journal_write", session=self.sid, kind="note",
                                                             text="A note.", tags=["Posted"], **{"for": "all"}))
        self.assertIn('the tag "posted" is reserved', fail(self.ctx, "memory_record", session=self.sid, kind="fact",
                                                             source="stated", text="A fact.", tags=["#posted"]))
        after = self.store.stats()["counts"]
        self.assertEqual((after["journal"], after["records"]), (before["journal"], before["records"]))
        clean = enrich.clean_output(good_output(tags=["posted", "billing"]), [], "")
        self.assertEqual(clean["tags"], ["billing"])                        # a model's tag by that name is left off

    def test_an_entry_tagged_posted_before_is_reached_by_the_exact_spelling(self):
        old, _ = self.store.insert_journal(kind="note", text="Tagged before the word was reserved.", tags=["posted"])
        self.assertNotIn(old, ok(self.ctx, "journal_read", session=self.sid, tag="posted"))
        shown = ok(self.ctx, "journal_read", session=self.sid, tag="=posted")
        self.assertIn(old, shown)
        self.assertNotIn(self.handoff, shown)
        self.assertIn("Entries tagged posted (the tag itself), newest first", shown)
        words = render.journal_page(self.store, tag="=posted", base=BASE)
        self.assertIn(old, words)
        self.assertIn("tagged posted (the tag itself)", words)
        client = TestClient(create_app(make_config(str(self.store.db_path.parent)), self.store))
        self.assertIn(old, client.get("/journal.md", params={"tag": "=posted"}, headers=basic(TOKEN)).text)
        newer, _ = self.store.insert_journal(kind="note", text="A second one.", tags=["posted"])
        paged = render.journal_page(self.store, tag="=posted", limit=1, base=BASE)
        self.assertIn(newer, paged)
        self.assertIn("Next page:\n" + BASE + "/journal.md?tag=%3Dposted&limit=1&before=", paged)

    def test_journal_read_takes_posted(self):
        shown = ok(self.ctx, "journal_read", session=self.sid, tag="posted")
        self.assertIn(self.handoff, shown)
        self.assertNotIn(self.note, shown)


if __name__ == "__main__":
    unittest.main()
