"""GET /journal.md: the journal to read in a browser. Behind the browser's login prompt (HTTP Basic, any name, the
token as the password) or either token header, never the path; newest first, each entry whole, one subject's on
request, older pages through ?before=, never kept in a cache, and read only. A browser gets a web page that runs
no script and loads nothing beyond itself, with every piece of text escaped; anything that does not
ask for HTML gets plain text.

Every token below is assembled from parts; none is real.
"""

import base64
import hashlib
import html
import re
import unittest
from datetime import timedelta
from zoneinfo import ZoneInfo

from starlette.testclient import TestClient

from parsica_chronicle import look, render
from parsica_chronicle.app import BASIC_CHALLENGE, create_app
from parsica_chronicle.store import Store, iso, parse_iso, utcnow

from helpers import TOKEN, make_config

SECOND = "rotation-" + "fedcba9876543210" * 2 + "-x"      # a second accepted token, as during a rotation
BASE = "https://chronicle.example.com"                     # every link on the page: the tests' CHRONICLE_HOST
LONG = "Done: " + "the restore test passed on a fresh copy of the store; " * 12      # past every brief cut
BROWSER = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"     # what a browser asks for


def basic(name: str, password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()}


class PageTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config(CHRONICLE_TOKENS=TOKEN + "," + SECOND)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        self.sid = self.store.mint_session("code")["id"]
        now = utcnow()
        self.ids = {}
        for name, kind, subject, text, hours in (
            ("oldest", "checkpoint", "chronicle", LONG, 5),
            ("handoff", "handoff", "chronicle", "WHERE THINGS ARE\n- main is green\n\nNEXT\n- PR B", 3),
            ("note", "note", "storefront", "Sam's priorities: Storefront and the mobile app.", 1),
        ):
            self.ids[name], _stamp = self.store.insert_journal(
                kind=kind, text=text, subject=subject, session=self.sid, surface="code",
                for_="all" if kind != "checkpoint" else None, created_at=iso(now - timedelta(hours=hours)))

    def get(self, path: str = "/journal.md", headers=None):
        return self.client.get(path, headers=headers if headers is not None else basic("sam", TOKEN))

    # ---------------------------------------------------------------- the doors

    def test_without_the_token_it_is_401_with_no_body_and_the_login_prompt(self):
        for headers in ({}, basic("sam", "wrong-" + "x" * 30), basic("", ""), {"Authorization": "Basic " + TOKEN},
                        {"Authorization": "Basic %%%"}, {"Authorization": "Basic " + base64.b64encode(TOKEN.encode()).decode()},
                        {"Authorization": "Bearer wrong-" + "x" * 30}, {"X-Auth-Token": "wrong-" + "x" * 30},
                        basic("sam", "pässword"), {"X-Auth-Token": "pässword".encode("latin-1")}):
            with self.subTest(headers=headers):
                response = self.get(headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.content, b"")
                self.assertEqual(response.headers["www-authenticate"], BASIC_CHALLENGE)

    def test_the_login_prompt_takes_the_token_as_the_password_under_any_name(self):
        for headers in (basic("sam", TOKEN), basic("", TOKEN), basic("anyone at all", SECOND)):
            with self.subTest(headers=headers):
                response = self.get(headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertIn(self.ids["note"], response.text)

    def test_either_token_header_opens_it_too(self):
        for headers in ({"Authorization": f"Bearer {TOKEN}"}, {"X-Auth-Token": TOKEN}):
            with self.subTest(headers=headers):
                self.assertEqual(self.get(headers=headers).status_code, 200)

    def test_the_token_never_goes_in_the_address(self):
        self.assertEqual(self.client.get(f"/t/{TOKEN}/journal.md").status_code, 404)

    def test_the_login_prompt_opens_the_journal_page_and_nothing_else(self):
        # A browser sends the credential it remembers with requests other sites make it send, so a route that
        # writes must never take it.
        credential = basic("sam", TOKEN)
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        for method, path, body in (("GET", "/health", None), ("POST", "/mcp", ping), ("GET", "/mcp", None),
                                   ("POST", "/hooks/turn", {"session_id": "s", "hook_event_name": "Stop"})):
            with self.subTest(path=path, method=method):
                response = self.client.request(method, path, headers=credential, json=body)
                self.assertEqual(response.status_code, 401)
                # No Basic challenge anywhere else, so no browser prompt opens there. The Bearer challenge the
                # OAuth door puts on /mcp and /health opens no prompt: a browser ignores it.
                self.assertNotIn("Basic", response.headers.get("www-authenticate", ""))

    # ---------------------------------------------------------------- the page

    def test_plain_text_that_no_browser_keeps_or_reads_as_anything_else(self):
        self.store.insert_journal(kind="note", text="<script>alert(1)</script> stays text", session=self.sid)
        response = self.get()
        self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertIn("<script>alert(1)</script> stays text", response.text)

    def test_newest_first_each_entry_whole_under_its_header(self):
        text = self.get().text
        self.assertTrue(text.startswith("# Chronicle journal\n\nNewest first: entries 1 to 3 of 3, as of "))
        self.assertIn(f"Subjects: chronicle (2), storefront (1). One alone: {BASE}/journal.md?subject=chronicle\n",
                      text)
        order = [text.index(self.ids[name]) for name in ("note", "handoff", "oldest")]
        self.assertEqual(order, sorted(order))
        self.assertIn(render.indent(LONG.strip()), text)                     # whole, never cut
        handoff = self.store.get_journal(self.ids["handoff"])
        self.assertIn(render.journal_block(handoff).split(" (", 1)[0], text)  # the header journal_read gives it
        self.assertNotIn("older", text)
        self.assertNotIn("Pages of", text)                                    # one page: no list

    def test_one_subject_on_request(self):
        text = self.get("/journal.md?subject=Chronicle").text
        self.assertTrue(text.startswith("# Chronicle journal: chronicle\n\nNewest first: entries 1 to 2 of 2 on"
                                        " chronicle, as of "))
        self.assertIn(f". All of them: {BASE}/journal.md\n", text)
        self.assertIn(self.ids["handoff"], text)
        self.assertIn(self.ids["oldest"], text)
        self.assertNotIn(self.ids["note"], text)
        text = self.get("/journal.md?subject=nothing-here").text
        self.assertIn("No journal entries on nothing-here, as of ", text)
        self.assertNotIn("j_", text)

    def test_a_limit_shows_the_newest_and_a_whole_link_to_the_next_page_on_its_own_line(self):
        text = self.get("/journal.md?limit=2").text
        self.assertIn("Newest first: entries 1 to 2 of 3, page 1 of 2, as of ", text)
        self.assertNotIn(self.ids["oldest"], text)
        self.assertNotIn("Back to the newest", text)
        self.assertIn(f"\n\n1 older entry is not shown. Next page:\n{BASE}/journal.md?limit=2"
                      f"&before={self.ids['handoff']}\n\n", text)
        text = self.get("/journal.md?subject=chronicle&limit=1").text
        self.assertIn("Newest first: entry 1 of 2 on chronicle, page 1 of 2, as of ", text)
        self.assertIn(f"1 older entry is not shown. Next page:\n{BASE}/journal.md?subject=chronicle&limit=1"
                      f"&before={self.ids['handoff']}\n", text)
        self.assertIn("Newest first: entry 1 of 3, page 1 of 3,", self.get("/journal.md?limit=0").text)    # at least one
        self.assertIn("Newest first: entries 1 to 3 of 3, as of", self.get("/journal.md?limit=100000").text)  # at most 500

    def test_every_page_is_listed_with_the_times_it_spans_and_a_whole_link(self):
        times = {name: render.time_of(self.store.get_journal(entry)["created_at"]) for name, entry in self.ids.items()}
        text = self.get("/journal.md?limit=1").text
        self.assertTrue(text.endswith(
            "\n\nPages of 1, newest first:\n"
            f"  1  {times['note']} to {times['note']}  {BASE}/journal.md?limit=1  (this page)\n"
            f"  2  {times['handoff']} to {times['handoff']}  {BASE}/journal.md?limit=1&before={self.ids['note']}\n"
            f"  3  {times['oldest']} to {times['oldest']}  {BASE}/journal.md?limit=1&before={self.ids['handoff']}\n"))
        page_two = self.get(f"/journal.md?limit=1&before={self.ids['note']}").text
        self.assertIn("Newest first: entry 2 of 3, page 2 of 3, as of ", page_two)
        self.assertIn(f"/journal.md?limit=1&before={self.ids['note']}  (this page)\n", page_two)
        self.assertEqual(page_two.count("(this page)"), 1)
        text = self.get("/journal.md?limit=2").text
        self.assertIn("Pages of 2, newest first:\n"
                      f"  1  {times['note']} to {times['handoff']}  {BASE}/journal.md?limit=2  (this page)\n"
                      f"  2  {times['oldest']} to {times['oldest']}  {BASE}/journal.md?limit=2"
                      f"&before={self.ids['handoff']}\n", text)

    def test_a_page_that_starts_off_the_grid_has_no_number(self):
        two_hours_ago = (utcnow() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%MZ")
        text = self.get(f"/journal.md?limit=2&before={two_hours_ago}").text
        self.assertIn("Newest first: entries 2 to 3 of 3, as of ", text)     # a date jump, between pages 1 and 2
        self.assertIn("Pages of 2, newest first:", text)
        self.assertNotIn("(this page)", text)

    def test_the_links_use_the_configured_public_host(self):
        config = make_config(CHRONICLE_HOST="journal.example.test")
        store = Store(config.db_path)
        for n in range(2):
            store.insert_journal(kind="note", text=f"note {n}")
        text = TestClient(create_app(config, store)).get("/journal.md?limit=1", headers=basic("sam", TOKEN)).text
        self.assertIn("Next page:\nhttps://journal.example.test/journal.md?limit=1&before=j_", text)
        self.assertNotIn("chronicle.example.com", text)

    def test_a_limit_that_is_not_a_number_is_refused(self):
        response = self.get("/journal.md?limit=ten")
        self.assertEqual((response.status_code, response.text), (400, "limit must be a whole number from 1 to 500\n"))
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def walk(self, path: str) -> tuple[list[str], list[str]]:
        """Every page from *path*, following each page's next address: the entry ids shown, in order, and the
        span each page's header gives."""
        shown, spans = [], []
        while path:
            text = self.get(path).text
            shown += re.findall(r"^(j_[0-9a-f]{10})  ", text, re.M)
            spans.append(re.search(r"Newest first: (entr[^,]+),", text).group(1))
            found = re.search(r"Next page:\n(\S+)\n", text)
            path = found.group(1).removeprefix(BASE) if found else None
        return shown, spans

    def test_the_pages_walk_the_whole_journal_each_entry_once(self):
        shown, spans = self.walk("/journal.md?limit=1")
        self.assertEqual(shown, [self.ids["note"], self.ids["handoff"], self.ids["oldest"]])
        self.assertEqual(spans, ["entry 1 of 3", "entry 2 of 3", "entry 3 of 3"])
        shown, spans = self.walk("/journal.md?subject=chronicle&limit=1")
        self.assertEqual(shown, [self.ids["handoff"], self.ids["oldest"]])
        self.assertEqual(spans, ["entry 1 of 2 on chronicle", "entry 2 of 2 on chronicle"])

    def test_entries_written_in_the_same_instant_are_each_paged_once(self):
        stamp = iso(utcnow() - timedelta(hours=2))
        twins = [self.store.insert_journal(kind="note", text=f"twin {n}", session=self.sid, created_at=stamp)[0]
                 for n in range(3)]
        shown, spans = self.walk("/journal.md?limit=1")
        self.assertEqual(shown, [self.ids["note"], *reversed(twins), self.ids["handoff"], self.ids["oldest"]])
        self.assertEqual(spans[-1], "entry 6 of 6")

    def test_a_date_or_a_time_starts_the_page_before_it(self):
        two_hours_ago = (utcnow() - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%MZ")
        text = self.get(f"/journal.md?before={two_hours_ago}").text
        self.assertIn("Newest first: entries 2 to 3 of 3, as of ", text)
        self.assertIn(f"Back to the newest: {BASE}/journal.md\n", text)
        self.assertNotIn(self.ids["note"], text)
        self.assertIn(self.ids["handoff"], text)
        tomorrow = (utcnow() + timedelta(days=1)).strftime("%Y-%m-%d")
        self.assertIn("Newest first: entries 1 to 3 of 3,", self.get(f"/journal.md?before={tomorrow}").text)
        text = self.get("/journal.md?subject=chronicle&before=2000-01-01&limit=5").text
        self.assertIn("No journal entries on chronicle before 2000-01-01, as of ", text)
        self.assertIn(f"Back to the newest: {BASE}/journal.md?subject=chronicle&limit=5\n", text)

    def test_the_last_page_has_no_next(self):
        text = self.get(f"/journal.md?before={self.ids['handoff']}").text
        self.assertIn("Newest first: entry 3 of 3, as of ", text)
        self.assertNotIn("Next page", text)
        text = self.get(f"/journal.md?before={self.ids['oldest']}").text
        self.assertIn(f"No journal entries before {self.ids['oldest']}, as of ", text)

    def test_a_before_that_is_neither_an_entry_nor_a_time_is_refused(self):
        for value, reason in (("yesterday", "before must be a journal entry id (j_...) or a date or a time, such as"
                                            " 2026-01-20 or 2026-01-20T14:30Z\n"),
                              ("j_0000000000", "there is no journal entry j_0000000000\n")):
            with self.subTest(value=value):
                response = self.get(f"/journal.md?before={value}")
                self.assertEqual((response.status_code, response.text), (400, reason))
                self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    def test_an_empty_journal(self):
        config = make_config()
        client = TestClient(create_app(config, Store(config.db_path)))
        text = client.get("/journal.md", headers=basic("sam", TOKEN)).text
        self.assertTrue(text.startswith("# Chronicle journal\n\nNo journal entries, as of "))
        self.assertNotIn("Subjects", text)

    def test_reading_the_page_changes_nothing(self):
        def everything():
            with self.store.connect() as conn:
                return {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY 1")]
                        for table in ("journal", "sessions", "records", "jobs")}

        before = everything()
        for path in ("/journal.md", "/journal.md?subject=storefront", "/journal.md?limit=1",
                     f"/journal.md?before={self.ids['note']}", "/journal.md?before=2026-01-01"):
            self.assertEqual(self.get(path).status_code, 200)
            self.assertEqual(self.browse(path).status_code, 200)
        self.assertEqual(everything(), before)

    # ---------------------------------------------------------------- the page for a browser

    def browse(self, path: str = "/journal.md", headers=None):
        return self.client.get(path, headers={**(headers if headers is not None else basic("sam", TOKEN)),
                                              "Accept": BROWSER})

    def test_a_browser_gets_a_web_page_that_runs_nothing_and_loads_nothing_from_elsewhere(self):
        response = self.browse()
        self.assertEqual(response.headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["referrer-policy"], "no-referrer")
        self.assertEqual(response.headers["vary"], "Accept")
        policy = response.headers["content-security-policy"]
        self.assertEqual(policy, render.JOURNAL_CSP)
        for rule in ("default-src 'none'", "font-src 'self'", "img-src 'self'", "base-uri 'none'", "form-action 'none'",
                     "frame-ancestors 'none'"):
            self.assertIn(rule, policy)
        self.assertNotIn("script", policy)
        page = response.text
        for thing in ("<script", "<iframe", "<form", "<object", "<embed", "@import"):
            self.assertNotIn(thing, page.lower(), thing)
        for tag in re.findall(r"<[^>]+>", page):                       # text is escaped, so these are the tags
            self.assertNotRegex(tag.lower(), r"\son\w+\s*=", tag)      # no event handler on any of them
        style = re.search(r"<style>(.*?)</style>", page, re.S).group(1)       # the one style sheet, and its hash
        digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
        self.assertIn(f"style-src 'sha256-{digest}'", policy)
        # All it loads is its own, from /static/ on this service: the fonts, the wordmark, the small mark, the icon.
        loaded = (re.findall(r'\ssrc="([^"]*)"', page) + re.findall(r'<link [^>]*href="([^"]*)"', page)
                  + re.findall(r"url\(([^)]*)\)", style))
        self.assertGreater(len(loaded), 6)
        for address in loaded:
            self.assertTrue(address.startswith("/static/"), address)
            self.assertEqual(self.client.get(address).status_code, 200, address)
        for href in re.findall(r'<a [^>]*href="([^"]*)"', page):           # every link stays on this service, but one
            self.assertTrue(html.unescape(href).startswith(f"{BASE}/") or href == look.PARSICA, href)
        self.assertEqual(page.count(f'<a href="{look.PARSICA}" rel="noopener noreferrer" target="_blank">'), 1)

    def test_every_word_on_the_web_page_is_escaped(self):
        nasty = '<script>alert(1)</script> and "><img src=x onerror=alert(1)> & more'
        self.store.insert_journal(kind="note", text=nasty, tags=["<b>tag</b>"], session=self.sid)
        page = self.browse().text
        self.assertIn(html.escape(nasty), page)
        self.assertIn("&lt;b&gt;tag&lt;/b&gt;", page)
        self.assertNotIn("<script", page)
        self.assertNotIn("<img src=x", page)
        for picture in re.findall(r"<img [^>]*>", page):                    # the page's own pictures, and only those
            self.assertIn(' src="/static/brand/', picture)
        self.assertNotIn("<b>", page)

    def test_the_web_page_shows_what_the_text_page_shows(self):
        page = self.browse().text
        self.assertIn("<title>Chronicle journal</title>", page)
        self.assertIn("Newest first: entries 1 to 3 of 3, as of ", page)
        order = [page.index(self.ids[name]) for name in ("note", "handoff", "oldest")]
        self.assertEqual(order, sorted(order))
        self.assertIn(html.escape(LONG), page)                                 # whole, never cut
        for kind in ("note", "handoff", "checkpoint"):
            self.assertIn(f'<article class="entry kind-{kind}"><div class="top"><time datetime="', page)  # time first
        self.assertIn(f'href="{BASE}/journal.md?subject=chronicle">chronicle<span class="n">2</span></a>', page)
        self.assertIn(f'href="{BASE}/journal.md?subject=storefront">storefront<span class="n">1</span></a>', page)
        self.assertIn(f'<a class="chip here" href="{BASE}/journal.md">all subjects</a>', page)
        self.assertIn(f"session {self.sid} (code)", page)
        self.assertIn("for all sessions", page)
        page = self.browse("/journal.md?subject=chronicle").text
        self.assertIn("<title>Chronicle journal: chronicle</title>", page)
        self.assertIn("<h1>What Each Session Left for the Next</h1>", page)
        self.assertNotIn(self.ids["note"], page)
        self.assertIn('class="chip c-gray here"', page)    # chronicle, never colored: gray, chosen

    def test_the_page_is_dark_only_in_the_parsica_look_under_the_crux_glow(self):
        sheet = render.JOURNAL_CSS
        self.assertIs(sheet, look.STYLE)                                    # the one style sheet every page shares
        self.assertIn("color-scheme:dark;", sheet)
        self.assertNotIn("prefers-color-scheme", sheet)                     # dark, whatever the device asks for
        self.assertIn("radial-gradient(70vmax 56vmax at 50% 42%,#0a0a0e 0%,#04060b 52%,#010205 100%)", sheet)
        for gone in ("body::before", "@keyframes", "animation"):           # no sky, and nothing that moves
            self.assertNotIn(gone, sheet)
        self.assertEqual(sheet.count("{"), sheet.count("}"))
        for family in ("Cormorant Garamond", "Jost", "JetBrains Mono"):
            self.assertIn(f"@font-face{{font-family:'{family}'", sheet)

    def test_each_day_has_its_own_heading(self):
        when = utcnow() - timedelta(days=3)
        old = self.store.insert_journal(kind="note", text="from three days back", session=self.sid,
                                        created_at=iso(when))[0]
        self.store.insert_journal(kind="note", text="written just now", session=self.sid)   # today has one
        page = self.browse().text
        when = when.astimezone(ZoneInfo(render.PAGE_ZONE))                  # the day as it falls in the page's zone
        heading = f"<h2>{when:%A}, {when:%B} {when.day}</h2>"
        self.assertIn(heading, page)
        self.assertLess(page.index(heading), page.index(old))
        self.assertIn(" (today)</h2>", page)

    def test_times_on_the_web_page_are_in_its_zone_and_the_store_keeps_utc(self):
        evening = self.store.insert_journal(kind="note", text="an October evening", session=self.sid,
                                            created_at="2026-10-21T03:53:00.000000Z")[0]       # as iso() writes it
        self.store.insert_journal(kind="note", text="a December noon", session=self.sid,
                                  created_at="2026-12-15T20:00:00.000000Z")
        now = parse_iso("2026-12-16T18:00:00Z")
        page = render.journal_page_html(self.store, now=now, base=BASE, zone="America/Los_Angeles")
        self.assertIn('<time datetime="2026-10-21T03:53:00.000000Z">8:53 PM PDT</time>', page)   # daylight time
        self.assertIn('<time datetime="2026-12-15T20:00:00.000000Z">12:00 PM PST</time>', page)  # standard time
        self.assertIn("<h2>Tuesday, October 20</h2>", page)       # 03:53 UTC on the 21st is still the 20th there
        self.assertIn("<h2>Tuesday, December 15</h2>", page)
        self.assertIn(", as of Dec 16, 10:00 AM PST.", page)
        self.assertEqual(self.store.get_journal(evening)["created_at"], "2026-10-21T03:53:00.000000Z")
        self.assertIn("2026-10-21 03:53Z", render.journal_page(self.store, now=now, base=BASE))   # text stays UTC
        page = render.journal_page_html(self.store, now=now, base=BASE, zone="Nowhere/Atlantis")
        self.assertIn('<time datetime="2026-10-21T03:53:00.000000Z">3:53 AM UTC</time>', page)  # no such zone
        self.assertIn("<h2>Wednesday, October 21</h2>", page)
        page = render.journal_page_html(self.store, now=now, base=BASE)                           # no zone named: UTC
        self.assertIn('<time datetime="2026-10-21T03:53:00.000000Z">3:53 AM UTC</time>', page)

    def test_the_next_page_and_every_page_are_links(self):
        page = self.browse("/journal.md?limit=1").text
        self.assertIn("Newest first: entry 1 of 3, page 1 of 3, as of ", page)
        self.assertIn(f'2 older entries are not shown. <a href="{BASE}/journal.md?limit=1&amp;before={self.ids["note"]}">'
                      "Next page</a>", page)
        self.assertIn("<h2>Pages of 1, newest first</h2>", page)
        self.assertEqual(re.findall(r">Page (\d)</a>", page), ["1", "2", "3"])
        self.assertIn(f'<li class="here"><a href="{BASE}/journal.md?limit=1">Page 1</a>', page)
        self.assertEqual(page.count("(this page)"), 1)
        page = self.browse(f"/journal.md?limit=1&before={self.ids['note']}").text
        self.assertIn(f'<p class="back"><a href="{BASE}/journal.md?limit=1">Back to the newest</a></p>', page)

    def test_a_browser_without_the_token_gets_the_login_prompt_and_nothing_else(self):
        response = self.browse(headers={})
        self.assertEqual((response.status_code, response.content), (401, b""))
        self.assertEqual(response.headers["www-authenticate"], BASIC_CHALLENGE)

    def test_anything_that_does_not_ask_for_html_gets_plain_text(self):
        for accept in ("*/*", "text/plain", ""):
            with self.subTest(accept=accept):
                response = self.client.get("/journal.md", headers={**basic("sam", TOKEN), "Accept": accept})
                self.assertEqual(response.headers["content-type"], "text/plain; charset=utf-8")
                self.assertEqual(response.headers["vary"], "Accept")
                self.assertTrue(response.text.startswith("# Chronicle journal\n"))


class SeatTests(unittest.TestCase):
    """Each entry names the seat it was written from, by its session's surface: Claude Chat,
    Claude Code, GPT Chat, GPT Work and Codex, the two Claude seats in one color and the three OpenAI seats in
    another; the seats in use are chips that filter the page, alone or with a subject, in their fixed order,
    with an older spelling of a surface counted in with it; the plain-text page says and filters the same; and a
    surface that is not a word is refused."""

    def setUp(self):
        self.config = make_config(CHRONICLE_TOKENS=TOKEN)
        self.store = Store(self.config.db_path)
        self.client = TestClient(create_app(self.config, self.store))
        now = utcnow()
        self.ids = {}
        for k, (surface, subject) in enumerate((("code", "chronicle"), ("chat", "chronicle"), ("codex", "storefront"),
                                                 ("chatgpt", "chronicle"), (None, "storefront"))):
            sid = self.store.mint_session(surface or "unknown")["id"]
            self.ids[surface], _stamp = self.store.insert_journal(
                kind="note", text=f"from {surface}", subject=subject, session=sid, surface=surface, for_="all",
                created_at=iso(now - timedelta(hours=k)))

    def browse(self, path: str = "/journal.md"):
        return self.client.get(path, headers={**basic("sam", TOKEN), "Accept": BROWSER})

    def test_each_entry_names_its_seat_in_its_top_line_as_a_link_that_filters(self):
        page = self.browse().text
        for surface, label in (("code", "Claude Code"), ("chat", "Claude Chat"), ("codex", "Codex"), ("chatgpt", "GPT Chat")):
            self.assertIn(f'<span class="kind">note</span><a class="seat seat-{surface}" '
                          f'href="{BASE}/journal.md?surface={surface}">{label}</a>', page)
        self.assertIn(f'<a class="seat seat-other" href="{BASE}/journal.md?surface=unknown">unknown</a>', page)
        self.assertEqual(render.seat_label("chatgpt-work"), "GPT Work")
        self.assertEqual(render.seat_label("Weird"), "weird")        # an unknown surface word shows as itself
        self.assertEqual(render.seat_label(None), "unknown")

    def test_the_two_families_share_their_colors(self):
        css = render.JOURNAL_CSS
        for color in ("--claude:rgba(217,119,87,.75);", "--claude-text:#e08a6c;",       # Anthropic's clay, the Claude seats
                      "--openai:rgba(147,172,214,.6);", "--openai-text:#93acd6;"):     # Recall's blue, the OpenAI seats
            self.assertIn(color, css)
        self.assertIn(".seat-chat,.seat-code{border-color:var(--claude);color:var(--claude-text)}", css)
        self.assertIn(".seat-chatgpt,.seat-work,.seat-codex{border-color:var(--openai);color:var(--openai-text)}", css)
        self.assertIn(".seat{display:inline-block", css)                # anything else: the white outline

    def test_the_seats_in_use_are_chips_with_counts_that_filter_the_page(self):
        page = self.browse().text
        self.assertIn(f'<a class="chip here" href="{BASE}/journal.md">every seat</a>', page)
        self.assertIn(f'<a class="chip seat-code" href="{BASE}/journal.md?surface=code">Claude Code<span class="n">1</span></a>', page)
        self.assertIn(f'<a class="chip seat-other" href="{BASE}/journal.md?surface=unknown">unknown<span class="n">1</span></a>', page)
        page = self.browse("/journal.md?surface=Codex").text
        self.assertIn("<title>Chronicle journal: Codex</title>", page)
        self.assertIn("Newest first: entry 1 of 1 from Codex, as of ", page)
        self.assertIn(self.ids["codex"], page)
        for other in ("code", "chat", "chatgpt", None):
            self.assertNotIn(self.ids[other], page)
        self.assertIn(f'<a class="chip seat-codex here" href="{BASE}/journal.md?surface=codex">Codex', page)
        self.assertIn(f'<a class="chip" href="{BASE}/journal.md">every seat</a>', page)
        # the subject chips keep the seat, so a reader can narrow both ways
        self.assertIn(f'href="{BASE}/journal.md?subject=storefront&amp;surface=codex">storefront', page)

    def test_a_subject_and_a_seat_together_and_the_pages_carry_both(self):
        page = self.browse("/journal.md?subject=chronicle&surface=code&limit=1").text
        self.assertIn("<title>Chronicle journal: chronicle, Claude Code</title>", page)
        self.assertIn("Newest first: entry 1 of 1 on chronicle from Claude Code", page)
        self.assertIn(self.ids["code"], page)
        self.assertNotIn(self.ids["chat"], page)
        page = self.browse("/journal.md?subject=chronicle&limit=1").text
        self.assertIn("Newest first: entry 1 of 3 on chronicle, page 1 of 3", page)
        self.assertIn(f'href="{BASE}/journal.md?subject=chronicle&amp;limit=1&amp;before={self.ids["code"]}">Next page</a>', page)
        page = self.browse("/journal.md?subject=chronicle&surface=chat&limit=1").text
        self.assertNotIn("Next page", page)                             # the one chat entry on the subject
        text = self.client.get(f"/journal.md?surface=code&limit=1&before={self.ids['code']}",
                               headers=basic("sam", TOKEN)).text
        self.assertIn(f"Back to the newest: {BASE}/journal.md?surface=code&limit=1\n", text)
        self.assertIn("No journal entries from Claude Code before ", text)

    def test_the_plain_text_page_says_and_filters_the_same(self):
        text = self.client.get("/journal.md", headers=basic("sam", TOKEN)).text
        self.assertIn("Seats: Codex (1), GPT Chat (1), Claude Chat (1), Claude Code (1), unknown (1). One alone: "
                      f"{BASE}/journal.md?surface=codex\n", text)            # the fixed order, unknown last
        text = self.client.get("/journal.md?surface=chat", headers=basic("sam", TOKEN)).text
        self.assertTrue(text.startswith("# Chronicle journal: Claude Chat\n\nNewest first: entry 1 of 1 from Claude Chat, as of "))
        self.assertIn(f"Every seat: {BASE}/journal.md\n", text)
        self.assertIn(self.ids["chat"], text)
        self.assertNotIn(self.ids["code"], text)
        self.assertIn("(chat)", text)                                   # the header keeps the surface word as before

    def test_a_surface_that_is_not_a_word_is_refused(self):
        for bad in ("<b>", "a b", "x" * 21, "chat;drop"):
            with self.subTest(bad=bad):
                response = self.client.get("/journal.md", params={"surface": bad}, headers=basic("sam", TOKEN))
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.text, "surface must be letters, digits and dashes, 20 at most\n")
        response = self.browse("/journal.md?surface=nothing-here")
        self.assertEqual(response.status_code, 200)
        self.assertIn("No journal entries from nothing-here, as of ", response.text)

    def test_the_five_stand_in_their_order_and_work_is_gpt_work_with_older_spellings_counted_in(self):
        now = utcnow()
        for k, surface in enumerate(("work", "chatgpt-work", "work", "claude.ai")):   # two spellings of GPT Work
            sid = self.store.mint_session(surface)["id"]
            self.ids[f"{surface}{k}"], _stamp = self.store.insert_journal(
                kind="note", text=f"from {surface}", subject="chronicle", session=sid, surface=surface, for_="all",
                created_at=iso(now - timedelta(hours=10 + k)))
        page = self.browse().text
        row = re.search(r'<nav class="chips seats">(.*?)</nav>', page).group(1)
        self.assertEqual(re.findall(r">([^<>]+)<span", row), ["Codex", "GPT Chat", "GPT Work", "Claude Chat", "Claude Code",
                                                               "claude-ai", "unknown"])
        self.assertIn(f'<a class="chip seat-work" href="{BASE}/journal.md?surface=work">GPT Work<span class="n">3</span></a>', row)
        self.assertIn(f'<a class="seat seat-work" href="{BASE}/journal.md?surface=work">GPT Work</a>', page)
        page = self.browse("/journal.md?surface=work").text                     # every spelling of it, and only those
        self.assertIn("Newest first: entries 1 to 3 of 3 from GPT Work, as of ", page)
        for key in ("work0", "chatgpt-work1", "work2"):
            self.assertIn(self.ids[key], page)
        self.assertNotIn(self.ids["chatgpt"], page)
        page = self.browse("/journal.md?surface=chatgpt-work").text             # the older spelling asks for the same
        self.assertIn("<title>Chronicle journal: GPT Work</title>", page)
        page = self.browse("/journal.md?surface=claude-ai").text                # a word kept as stored still filters
        self.assertIn(self.ids["claude.ai3"], page)
        self.assertIn("entry 1 of 1 from claude-ai", page)

    def test_the_page_still_runs_nothing_and_every_link_stays_on_this_service(self):
        response = self.browse("/journal.md?surface=code")
        policy = response.headers["content-security-policy"]
        self.assertEqual(policy, render.JOURNAL_CSP)
        style = re.search(r"<style>(.*?)</style>", response.text, re.S).group(1)
        digest = base64.b64encode(hashlib.sha256(style.encode()).digest()).decode()
        self.assertIn(f"style-src 'sha256-{digest}'", policy)
        for href in re.findall(r'<a [^>]*href="([^"]*)"', response.text):
            self.assertTrue(html.unescape(href).startswith(f"{BASE}/") or href == look.PARSICA, href)


if __name__ == "__main__":
    unittest.main()
