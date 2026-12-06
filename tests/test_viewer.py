"""The store viewer: GET /store, /store/project, /store/entry/<id> and /store/search. Behind the journal page's
login (the browser's prompt with the token as the password, or either token header), never the path; pages that
run no script and load nothing beyond their own style; every piece of the store's text escaped; and read only.

Every token below is assembled from parts; none is real.
"""

import base64
import hashlib
import html
import re
import sqlite3
import unittest
from datetime import timedelta

from starlette.testclient import TestClient

from parsica_chronicle import render, viewer
from parsica_chronicle.app import BASIC_CHALLENGE, create_app
from parsica_chronicle.engine.ranker import RankerEngine
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import Store, iso, utcnow

from helpers import HOST, TOKEN, make_config

BASE = f"https://{HOST}"
PAGES = ("/store", "/store/project?name=chronicle", "/store/entry/{id}", "/store/search?q=nightly+backup")
HOSTILE = '"><script>alert(1)</script><b>'


def basic(name: str, password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()}


def monday(when) -> str:
    return (when.date() - timedelta(days=when.weekday())).isoformat()


def links(page: str) -> list[str]:
    """The entry ids a page links to, in the order it shows them."""
    return re.findall(r'href="https://[^"]+/store/entry/([rj]_[0-9a-f]{10})"', page)


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.sid = self.store.mint_session("code")["id"]
        self.now = utcnow()

        def record(kind, text, source, subject, days, **extra):
            return self.store.insert_record(kind=kind, text=text, text_norm=normalize(text), source=source,
                                            subject=subject, session=self.sid, surface="code",
                                            created_at=iso(self.now - timedelta(days=days)), **extra)

        def journal(kind, text, subject, days, **extra):
            entry_id, _stamp = self.store.insert_journal(kind=kind, text=text, subject=subject, session=self.sid,
                                                         surface="code", created_at=iso(self.now - timedelta(days=days)),
                                                         **extra)
            return entry_id

        self.old = record("fact", "The nightly backup runs at two in the morning.", "stated", "chronicle", 21)
        self.new = record("fact", "The nightly backup now runs at four in the morning.", "stated", "chronicle", 7,
                          supersedes=self.old,
                          enrichment={"by": "session", "gist": "Backup moved to 4am.",
                                      "keywords": ["backup", "schedule"],
                                      "search_queries": ["when does the nightly backup run"]})
        self.auto = record("decision", "Use one store for every seat.", "inferred", "chronicle", 2.05, tags=["auto"])
        self.loose = record("preference", "Plain words, and no dashes.", "verified", None, 0, pinned=True)
        self.odd = record("reference", "A note with <script>alert(1)</script> & \"quotes\" in it.", "stated",
                          "storefront", 10)
        self.page = record("reference", "A page snapshot.", "stated", "chronicle", 1, system="page")
        self.store.bump_sighting(self.old, how="fuzzy", similarity=0.9, session=self.sid, surface="code",
                                 source="stated", text="the nightly backup runs at 2am")
        self.checkpoint = journal("checkpoint", "Done: the backup check.", "chronicle", 2, tags=["auto"])
        self.handoff = journal("handoff", "WHERE THINGS ARE: the nightly backup moved.", "chronicle", 1, for_="all")
        self.note = journal("note", "Storefront priorities for the week.", "storefront", 35, for_="all")
        self.store.insert_turn(self.sid, 1, "When does the nightly backup run?", "At four now.",
                               created_at=iso(self.now - timedelta(days=1)))

    def get(self, path: str, headers=None):
        return self.client.get(path.replace("{id}", self.new), headers=headers if headers is not None
                               else basic("me", TOKEN))

    # ---------------------------------------------------------------- the doors

    def test_every_page_asks_for_the_token_and_takes_it_as_the_journal_page_does(self):
        for path in PAGES:
            with self.subTest(path=path):
                for headers in ({}, basic("me", "wrong-" + "x" * 30), {"Authorization": "Bearer " + "y" * 40}):
                    response = self.get(path, headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["www-authenticate"], BASIC_CHALLENGE)
                    self.assertEqual(response.text, "")
                for headers in (basic("me", TOKEN), basic("", TOKEN), {"Authorization": "Bearer " + TOKEN},
                                {"X-Auth-Token": TOKEN}):
                    self.assertEqual(self.get(path, headers).status_code, 200)

    def test_the_token_never_goes_in_the_address_and_nothing_but_get_is_taken(self):
        self.assertEqual(self.client.get(f"/t/{TOKEN}/store").status_code, 404)
        for path in ("/store", "/store/project?name=chronicle", f"/store/entry/{self.new}", "/store/search?q=x"):
            with self.subTest(path=path):
                self.assertEqual(self.client.post(path, headers=basic("me", TOKEN)).status_code, 405)

    def test_a_page_runs_no_script_loads_nothing_from_elsewhere_and_is_never_kept(self):
        for path in PAGES:
            with self.subTest(path=path):
                response = self.get(path)
                page = response.text
                self.assertTrue(response.headers["content-type"].startswith("text/html"))
                self.assertEqual(response.headers["cache-control"], "no-store")
                self.assertEqual(response.headers["x-content-type-options"], "nosniff")
                self.assertEqual(response.headers["referrer-policy"], "no-referrer")
                policy = response.headers["content-security-policy"]
                self.assertEqual(policy, viewer.VIEWER_CSP)
                for rule in ("default-src 'none'", "font-src 'self'", "img-src 'self'", "base-uri 'none'",
                             "form-action 'self'", "frame-ancestors 'none'"):
                    self.assertIn(rule, policy)
                style = re.search(r"<style>(.*?)</style>", page, flags=re.S).group(1)
                digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
                self.assertIn(f"style-src 'sha256-{digest}'", policy)      # the one style the page carries
                self.assertNotIn("<script", page.lower())
                for loads in ("@import", "<iframe", "<object", "<embed"):
                    self.assertNotIn(loads, page)
                loaded = (re.findall(r'\ssrc="([^"]*)"', page) + re.findall(r'<link [^>]*href="([^"]*)"', page)
                          + re.findall(r"url\(([^)]*)\)", style))
                self.assertTrue(loaded)
                self.assertEqual([a for a in loaded if not a.startswith("/static/")], [])   # its own, from here
                self.assertIn('lang="en"', page)

    # ---------------------------------------------------------------- the overview

    def test_the_overview_counts_by_project_kind_source_and_who_wrote_it(self):
        view = self.store.overview(now=self.now)
        records, journal = view["records"], view["journal"]
        self.assertEqual((records["all"], records["auto"], records["pinned"], records["superseded"],
                          records["repeated"]), (5, 1, 1, 1, 1))             # the page snapshot is not a record here
        self.assertEqual(records["kinds"], {"fact": 2, "decision": 1, "preference": 1, "reference": 1})
        self.assertEqual(records["sources"], {"stated": 3, "inferred": 1, "verified": 1})
        self.assertEqual((journal["all"], journal["auto"]), (3, 1))
        self.assertEqual(journal["kinds"], {"checkpoint": 1, "handoff": 1, "note": 1})
        self.assertEqual(view["projects"], [("chronicle", 3, 2), ("storefront", 1, 1), ("", 1, 0)])
        self.assertEqual((view["pages"], view["sessions"], view["sightings"], view["turns"]), (1, 1, 1, 1))
        page = self.get("/store").text
        self.assertIn("8 entries: 5 records and 3 journal entries", page)
        self.assertIn(f'href="{BASE}/store/project?name=chronicle">chronicle</a>', page)
        self.assertIn(f'href="{BASE}/store/project?name=">general (no project given)</a>', page)

    def test_week_by_week_counts_every_week_back_from_this_one(self):
        weeks = self.store.overview(weeks=8, now=self.now)["weeks"]
        self.assertEqual(len(weeks), 8)
        self.assertEqual(weeks[-1][0], monday(self.now))
        self.assertEqual([w for w, _r, _j in weeks], sorted(w for w, _r, _j in weeks))
        counts = {w: (r, j) for w, r, j in weeks}
        expected: dict[str, list[int]] = {}
        for days, table in ((21, 0), (7, 0), (2.05, 0), (0, 0), (10, 0), (2, 1), (1, 1), (35, 1)):
            key = monday(self.now - timedelta(days=days))
            expected.setdefault(key, [0, 0])[table] += 1
        for week, (r, j) in counts.items():
            self.assertEqual((r, j), tuple(expected.get(week, [0, 0])), week)
        self.assertEqual(sum(r for r, _j in counts.values()), 5)            # every record is in the last 8 weeks
        page = self.get("/store").text
        self.assertIn(monday(self.now), page)
        self.assertIn('<div class="chart" role="img"', page)                # the weeks as bars, the oldest first
        self.assertEqual(page.count('<div class="col" title="Week from '), viewer.WEEKS)
        self.assertIn("<summary>The numbers, week by week</summary>", page)

    # ---------------------------------------------------------------- a project

    def test_a_project_shows_its_records_and_journal_entries_newest_first(self):
        page = self.get("/store/project?name=chronicle").text
        self.assertEqual(links(page), [self.handoff, self.checkpoint, self.auto, self.new, self.old])
        self.assertNotIn(self.page, page)                                     # a page snapshot is not listed
        self.assertIn("record: decision, inferred, auto", page)
        self.assertEqual(links(self.get("/store/project?name=").text), [self.loose])
        self.assertIn("Project: general (no project given)", self.get("/store/project?name=").text)
        self.assertIn("No entries.", self.get("/store/project?name=nowhere").text)

    def test_a_project_comes_a_page_at_a_time(self):
        seen = []
        page = self.get("/store/project?name=chronicle&limit=2").text
        while True:
            seen += links(page)
            older = re.search(r'href="([^"]+)">Older entries</a>', page)
            if not older:
                break
            self.assertIn("limit=2", older.group(1))
            page = self.client.get(older.group(1).replace("&amp;", "&").replace(BASE, ""),
                                   headers=basic("me", TOKEN)).text
            self.assertIn("Back to the newest", page)
        self.assertEqual(seen, [self.handoff, self.checkpoint, self.auto, self.new, self.old])

    def test_a_project_address_it_cannot_answer_says_why(self):
        for query, why in (("name=chronicle&before=r_0000000000", "before names no entry"),
                           ("name=chronicle&before=not-an-id", "before must be an entry's id"),
                           ("name=chronicle&limit=0", "limit must be a whole number from 1 to 200"),
                           ("name=chronicle&limit=201", "limit must be a whole number"),
                           ("name=chronicle&limit=ten", "limit must be a whole number")):
            with self.subTest(query=query):
                response = self.get("/store/project?" + query)
                self.assertEqual(response.status_code, 400)
                self.assertIn(why, response.text)

    # ---------------------------------------------------------------- one entry

    def test_a_record_shows_everything_the_store_holds_about_it(self):
        page = self.get(f"/store/entry/{self.new}").text
        self.assertIn("The nightly backup now runs at four in the morning.", page)
        for shown in ("record: fact", "stated", f'href="{BASE}/store/project?name=chronicle"', "a session",
                      "Backup moved to 4am.", "when does the nightly backup run", "its own session"):
            self.assertIn(shown, page)
        self.assertEqual(links(page)[:2], [self.old, self.new])               # its versions, the current one last
        self.assertIn("(this one, current)", page)
        old = self.get(f"/store/entry/{self.old}").text
        self.assertIn("(this one)", old)
        for shown in ("Sightings", "fuzzy", "0.90", "the nightly backup runs at 2am", "seen</dt><dd>2 times"):
            self.assertIn(shown, old)
        self.assertIn("Never written again since it was stored.", page)
        self.assertIn("the background work, from a conversation (tagged auto)",
                      self.get(f"/store/entry/{self.auto}").text)
        self.assertIn("a page snapshot", self.get(f"/store/entry/{self.page}").text)
        self.assertIn("Not described yet.", old)

    def test_a_journal_entry_shows_its_fields_and_text(self):
        page = self.get(f"/store/entry/{self.note}").text
        for shown in ("Journal entry " + self.note, "journal: note", "<dt>for</dt><dd>all</dd>",
                      "Storefront priorities for the week."):
            self.assertIn(shown, page)
        self.assertNotIn("<h2>Versions</h2>", page)

    def test_an_entry_that_is_not_there_is_a_404(self):
        for entry_id in ("r_0000000000", "j_0000000001", "x_0000000000", "r_123", self.sid):
            with self.subTest(entry_id=entry_id):
                response = self.get(f"/store/entry/{entry_id}")
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(entry_id, response.text)

    # ---------------------------------------------------------------- search

    def test_search_ranks_as_memory_search_and_shows_what_scored_each_hit(self):
        page = self.get("/store/search?q=nightly+backup").text
        found = links(page)
        self.assertLess(found.index(self.new), found.index(self.old))         # the newer version first
        self.assertIn(self.handoff, found)                                    # journal entries are in by default
        self.assertGreaterEqual(page.count("<pre>"), len(set(found)))         # every hit has its why
        self.assertIn("score ", page)

    def test_search_can_be_narrowed_or_widened(self):
        self.assertNotIn(self.handoff, links(self.get("/store/search?q=nightly+backup&journal=0").text))
        self.assertNotIn(self.handoff, links(self.get("/store/search?q=nightly+backup&form=1").text))  # box unticked
        self.assertIn(self.handoff, links(self.get("/store/search?q=nightly+backup&form=1&journal=1").text))
        self.assertEqual(set(links(self.get("/store/search?q=nightly+backup&kind=fact&journal=0").text)),
                         {self.old, self.new})
        self.assertIn(f"{self.sid}#1", self.get("/store/search?q=nightly+backup&turns=1").text)
        self.assertNotIn(f"{self.sid}#1", self.get("/store/search?q=nightly+backup").text)
        page = self.get("/store/search?q=nightly+backup&project=storefront").text
        self.assertIn("No hits.", page)

    def test_search_with_no_words_shows_the_form_and_an_id_links_to_its_entry(self):
        page = self.get("/store/search").text
        self.assertIn('<form class="search"', page)
        self.assertNotIn("hits", page.split('<form class="search"')[1].split("</form>")[1])
        self.assertIn(f"That is an entry's id: <a href=\"{BASE}/store/entry/{self.new}\">",
                      self.get(f"/store/search?q={self.new}").text)

    def test_a_search_address_it_cannot_answer_says_why(self):
        for query, why in (("q=" + "x" * 501, "q is longer than 500"), ("q=x&kind=fact&kind=story", "kind must be"),
                           ("q=x&project=%3Cb%3E", "project must be"), ("q=x&journal=maybe", "journal must be 1 or 0"),
                           ("q=x&limit=51", "limit must be a whole number from 1 to 50")):
            with self.subTest(query=query[:30]):
                response = self.get("/store/search?" + query)
                self.assertEqual(response.status_code, 400)
                self.assertIn(why, response.text)

    # ---------------------------------------------------------------- the store's text, and only reading

    def test_every_piece_of_the_stores_text_is_escaped(self):
        hostile = self.store.insert_record(kind="fact", text=HOSTILE, text_norm=normalize(HOSTILE), source="stated",
                                           subject=HOSTILE, tags=[HOSTILE], session=self.sid)
        for path in ("/store", "/store/project?name=" + HOSTILE, f"/store/entry/{hostile}",
                     f"/store/entry/{self.odd}", "/store/search?q=alert+script&journal=0"):
            with self.subTest(path=path):
                page = self.get(path).text
                self.assertNotIn("<script", page.lower())
                self.assertNotIn("<b>", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", self.get(f"/store/entry/{self.odd}").text)

    def test_an_entry_shows_its_links_both_ways_and_the_undone_ones_on_record(self):
        self.assertIn("No entry is linked to another yet.", self.get("/store").text)
        self.assertIn("No link joins this entry to another.", self.get(f"/store/entry/{self.new}").text)
        self.store.add_link(kind="updates", from_id=self.new, to_id=self.old, proposed_by="rule", source="inferred",
                            basis="one figure changed: two to four")
        challenge, _ = self.store.add_link(kind="challenges", from_id=self.handoff, to_id=self.new,
                                           proposed_by="writer", source="stated", basis=HOSTILE, session=self.sid)
        self.store.reverse_link(challenge["id"], by="writer", basis="it was about another backup")

        watcher = sqlite3.connect(self.config.db_path)
        self.addCleanup(watcher.close)
        before = watcher.execute("PRAGMA data_version").fetchone()[0]
        page = self.get(f"/store/entry/{self.new}").text
        self.assertIn("<h2>Links</h2>", page)
        self.assertRegex(page, rf'this entry updates <a href="[^"]+/store/entry/{self.old}">{self.old}</a>')
        self.assertRegex(page, rf'this entry is challenged by <a href="[^"]+/store/entry/{self.handoff}">')
        self.assertIn("rule, inferred", page)
        self.assertIn("one figure changed: two to four", page)
        self.assertIn("undone by the writer", page)
        self.assertIn("it was about another backup", page)
        self.assertIn("An undone link is kept on record and changes nothing. A live update or challenge sets where "
                      "the two sit in search; no other kind of link changes how search ranks.", page)
        self.assertLess(page.index("this entry updates"), page.index("this entry is challenged by"))  # live first
        self.assertNotIn(HOSTILE, page)                                     # a writer's reason is escaped
        self.assertIn(html.escape(HOSTILE), page)
        self.assertRegex(self.get(f"/store/entry/{self.old}").text,
                         rf'this entry is updated by <a href="[^"]+/store/entry/{self.new}">')
        self.assertRegex(self.get(f"/store/entry/{self.handoff}").text,
                         rf'this entry challenges <a href="[^"]+/store/entry/{self.new}">')
        overview = self.get("/store").text
        self.assertIn("<h2>Links between entries</h2>", overview)
        found = self.get("/store/search?q=nightly+backup+morning").text
        self.assertRegex(found, rf'links: updates <a href="[^"]+/store/entry/{self.old}">')    # the live one only
        self.assertNotIn("challenged by", found)
        self.assertRegex(overview, r'<td>updates</td><td class="n">1</td>')
        self.assertRegex(overview, r'<td>challenges</td><td class="n">0</td>')
        self.assertRegex(overview, r'undone, kept on record</span></td><td class="n">1</td>')
        self.assertEqual(watcher.execute("PRAGMA data_version").fetchone()[0], before)   # looking wrote nothing

    def test_viewing_writes_nothing(self):
        watcher = sqlite3.connect(self.config.db_path)
        self.addCleanup(watcher.close)
        before = watcher.execute("PRAGMA data_version").fetchone()[0]
        jobs = watcher.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        for path in PAGES + ("/store/project?name=", f"/store/entry/{self.old}", f"/store/entry/{self.note}",
                             "/store/search?q=backup&turns=1", "/store/search?q=nothing+matches+these"):
            self.assertEqual(self.get(path).status_code, 200, path)
        self.assertEqual(watcher.execute("PRAGMA data_version").fetchone()[0], before)   # no write by anyone else
        self.assertEqual(watcher.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], jobs)


class CountOfOneTests(unittest.TestCase):
    """A count of one is said in the singular on the store's first page and in each week's bar, as chronicle cloud
    status says it: "1 entry", "1 record", "1 journal entry"."""

    def first_page(self, records: int, journal: int) -> str:
        store = Store(make_config().db_path)
        sid = store.mint_session("code")["id"]
        now = utcnow()
        for n in range(records):
            text = f"Fact number {n} of a small store."
            store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated",
                                subject="chronicle", session=sid, surface="code", created_at=iso(now))
        for n in range(journal):
            store.insert_journal(kind="checkpoint", text=f"Done: step {n} of a small store.", subject="chronicle",
                                 session=sid, surface="code", created_at=iso(now))
        return html.unescape(viewer.overview_page(store, base=BASE, now=now))

    def test_the_first_page_says_what_the_store_holds(self):
        for records, journal, says in ((1, 1, "2 entries: 1 record and 1 journal entry"),
                                       (1, 0, "1 entry: 1 record and 0 journal entries"),
                                       (0, 1, "1 entry: 0 records and 1 journal entry"),
                                       (2, 1, "3 entries: 2 records and 1 journal entry"),
                                       (1, 2, "3 entries: 1 record and 2 journal entries"),
                                       (0, 0, "0 entries: 0 records and 0 journal entries")):
            with self.subTest(records=records, journal=journal):
                page = self.first_page(records, journal)
                self.assertIn(f'<p class="summary">{says}', page)
                for wrong in ("1 records", "1 journal entries", "1 entries"):
                    self.assertNotIn(wrong, page)

    def test_a_weeks_bar_says_what_the_week_holds(self):
        for records, journal, says in ((1, 1, "2 entries, 1 record and 1 journal entry"),
                                       (1, 0, "1 entry, 1 record and 0 journal entries"),
                                       (0, 1, "1 entry, 0 records and 1 journal entry"),
                                       (1204, 1, "1,205 entries, 1,204 records and 1 journal entry"),
                                       (1, 1204, "1,205 entries, 1 record and 1,204 journal entries"),
                                       (0, 0, "0 entries, 0 records and 0 journal entries")):
            with self.subTest(records=records, journal=journal):
                chart = html.unescape("".join(viewer._weeks_chart([("2026-11-23", 3, 4),
                                                                   ("2026-11-30", records, journal)])))
                self.assertIn('title="Week from 23 Nov: 7 entries, 3 records and 4 journal entries"', chart)
                self.assertIn(f'title="Week from 30 Nov, so far: {says}"', chart)

    def small(self) -> tuple[Store, str]:
        store = Store(make_config().db_path)
        return store, store.mint_session("code")["id"]

    def fact(self, store: Store, sid: str, text: str, **fields) -> str:
        return store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated",
                                   subject="chronicle", session=sid, surface="code", **fields)

    def test_one_helper_says_a_count_for_every_page(self):
        """One helper for every page, a count of one in the singular."""
        for count, one, many, says in ((1, "entry", "entries", "1 entry"), (0, "entry", "entries", "0 entries"),
                                       (2, "entry", "entries", "2 entries"), (1, "tag", None, "1 tag"),
                                       (0, "tag", None, "0 tags"), (1204, "tag", None, "1,204 tags")):
            with self.subTest(count=count, one=one):
                self.assertEqual(render.counted(count, one, many), says)
        self.assertEqual(viewer._entries(1), "1 entry")
        self.assertEqual(viewer._holds(1, 1), "1 record and 1 journal entry")

    def test_the_pins_page_says_one_replaced_and_one_with_no_words_in_the_singular(self):
        store, sid = self.small()
        self.fact(store, sid, "Pinned from before.", pinned=True)
        gone = self.fact(store, sid, "An older pinned line.", pinned=True)
        newer = self.fact(store, sid, "The line that replaced it.")
        with store.connect() as conn:
            conn.execute("UPDATE records SET supersedes = ? WHERE id = ?", (gone, newer))
        page = html.unescape(viewer.pins_page(store, {}, base=BASE))
        self.assertIn("<p>1 pinned, and 1 more that was replaced. Every opening carries the pinned ones.</p>", page)
        self.assertIn("1 of them has no words on record: it was pinned before pins were kept on record, or by an "
                      "import. Pinning it again on your words puts your words on it.", page)
        self.fact(store, sid, "A second pinned from before.", pinned=True)
        gone = self.fact(store, sid, "A second older pinned line.", pinned=True)
        newer = self.fact(store, sid, "The line that replaced the second.")
        with store.connect() as conn:
            conn.execute("UPDATE records SET supersedes = ? WHERE id = ?", (gone, newer))
        page = html.unescape(viewer.pins_page(store, {}, base=BASE))
        self.assertIn("<p>2 pinned, and 2 more that were replaced. Every opening carries the pinned ones.</p>", page)
        self.assertIn("2 of them have no words on record: they were pinned before pins were kept on record, or by an "
                      "import. Pinning one again on your words puts your words on it.", page)
        for wrong in ("1 more that were", "1 of them have", "2 more that was", "2 of them has", "Pinning it again"):
            self.assertNotIn(wrong, page)

    def test_one_tag_and_one_entry_that_carries_it_are_said_in_the_singular(self):
        store, sid = self.small()
        self.fact(store, sid, "The nightly deploy runs at two.", tags=["deploy"])
        teaser = html.unescape(viewer.pins_page(store, {}, base=BASE)).split('<h2 id="tags">Tags</h2>')[1]
        self.assertIn(f'<p>1 tag is in use. It is here; <a href="{BASE}/store/tags">every tag</a> is on its own page, '
                      "where a tag can be looked for by its letters.</p>", teaser)
        self.assertIn("<p>1 tag is in use. It opens every record and journal entry that carries it.</p>",
                      html.unescape(viewer.tags_page(store, {}, base=BASE)))
        self.assertIn("<p>1 tag holds “dep”. It opens every record and journal entry that carries it.</p>",
                      html.unescape(viewer.tags_page(store, {"q": ["dep"]}, base=BASE)))
        self.assertIn('<p>1 entry carries the tag <span class="tag">deploy</span>, newest first. ',
                      viewer.tag_page(store, {"name": ["deploy"]}, base=BASE))
        self.fact(store, sid, "The deploy script retries three times.", tags=["deploy", "style"])
        teaser = html.unescape(viewer.pins_page(store, {}, base=BASE)).split('<h2 id="tags">Tags</h2>')[1]
        self.assertIn("<p>2 tags are in use. The 2 most used are here; ", teaser)
        self.assertIn("<p>2 tags are in use, the most used first. Each opens every record and journal entry that "
                      "carries it.</p>", html.unescape(viewer.tags_page(store, {}, base=BASE)))
        self.assertIn("<p>2 tags hold “e”, the most used first. Each opens every record and journal entry that "
                      "carries it.</p>", html.unescape(viewer.tags_page(store, {"q": ["e"]}, base=BASE)))
        self.assertIn("<p>0 tags hold “zzz”, the most used first.",
                      html.unescape(viewer.tags_page(store, {"q": ["zzz"]}, base=BASE)))
        self.assertIn('<p>2 entries carry the tag <span class="tag">deploy</span>, newest first. ',
                      viewer.tag_page(store, {"name": ["deploy"]}, base=BASE))
        self.assertIn('<p>0 entries carry the tag <span class="tag">nothing-here</span>, newest first. ',
                      viewer.tag_page(store, {"name": ["nothing-here"]}, base=BASE))

    def test_seen_once_used_once_and_one_hit_are_said_in_the_singular(self):
        """These three said one rightly before the helper; each is held here for one and for more."""
        store, sid = self.small()
        record = self.fact(store, sid, "The nightly deploy runs at two.")

        def counts(seen: int, used: int) -> str:
            with store.connect() as conn:
                conn.execute("UPDATE records SET sighting_count = ?, use_count = ? WHERE id = ?", (seen, used, record))
            return viewer.entry_page(store, record, base=BASE)
        page = counts(1, 1)
        self.assertIn("<dt>seen</dt><dd>1 time</dd>", page)
        self.assertIn("<dt>used</dt><dd>1 time</dd>", page)
        page = counts(2, 1204)
        self.assertIn("<dt>seen</dt><dd>2 times</dd>", page)
        self.assertIn("<dt>used</dt><dd>1,204 times</dd>", page)
        self.assertIn("<dt>used</dt><dd><span class=\"dim\">never: ", counts(1, 0))

        def search(words: str) -> str:
            return viewer.search_page(store, RankerEngine(store), {"q": [words]}, base=BASE)
        self.assertIn("<p>1 hit, best first.</p>", search("nightly deploy"))
        self.fact(store, sid, "The deploy script retries three times.")
        self.assertIn("<p>2 hits, best first.</p>", search("deploy"))

    def test_a_week_in_a_real_store_is_said_the_same_way(self):
        page = self.first_page(1, 1)
        self.assertEqual(page.count("so far: 2 entries, 1 record and 1 journal entry"), 1)      # this week's bar
        self.assertEqual(page.count(": 0 entries, 0 records and 0 journal entries"), viewer.WEEKS - 1)


if __name__ == "__main__":
    unittest.main()
