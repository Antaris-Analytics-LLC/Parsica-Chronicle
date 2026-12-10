"""The look every page in a browser shares (look.py): one style sheet, the way around on every page, the board on the
journal even when nothing is posted, the store's numbers at a glance, and the fonts and brand art /static/ serves.

Stores are temporary folders only, and nothing here reaches the network: the service is asked in memory.
"""

import base64
import hashlib
import html
import importlib.util
import io
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from starlette.testclient import TestClient

from parsica_chronicle import local, look, oauth, render, signin, viewer
from parsica_chronicle.app import LocalMode, create_app
from parsica_chronicle.store import Store

from helpers import HOST, TOKEN, fail, make_config, make_ctx, ok, record_id, temp_store_path

BASE = f"https://{HOST}"
ROOT = Path(__file__).resolve().parent.parent
LOGIN = {"Accept": "text/html", "Authorization": "Basic " + base64.b64encode(f"me:{TOKEN}".encode()).decode()}

# The headers every file /static/ serves, written out here so the route is held to them and not to look.STATIC_HEADERS
# itself, which a change would carry along.
STATIC_HEADERS = {"Cache-Control": "public, max-age=604800", "X-Content-Type-Options": "nosniff",
                  "Cross-Origin-Resource-Policy": "same-origin",
                  "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'"}

# Every page a signed-in browser reads, and the place in the way around it is.
PAGES = {"/": "board", "/journal.md": "journal", "/journal.md?subject=chronicle": "journal", "/store": "store",
         "/store/pins": "store", "/store/tags": "store", "/store/search": "search", "/store/search?q=cart": "search"}


def a_store() -> Store:
    return Store(Path(temp_store_path()) / "chronicle.db")


class EveryPageTests(unittest.TestCase):
    def setUp(self):
        self.store = a_store()
        self.client = TestClient(create_app(make_config(), self.store))

    def test_every_page_a_signed_in_browser_reads_has_the_way_around_with_its_own_place_marked(self):
        for path, here in PAGES.items():
            with self.subTest(path=path):
                page = self.client.get(path, headers=LOGIN)
                self.assertEqual(page.status_code, 200)
                text = page.text
                self.assertIn(f'<a class="brand" href="{BASE}/" aria-label="Chronicle, the board">'
                              f'<img src="{look.WORDMARK}" alt="Chronicle" width="600" height="132"></a>', text)
                for key, label, target in look.NAV:
                    mark = ' class="here" aria-current="page"' if key == here else ""
                    self.assertIn(f'<a{mark} href="{BASE}{target}">{label}</a>', text)
                way = re.search(r'<nav class="site-nav".*?</nav>', text).group(0)
                self.assertEqual(way.count('aria-current="page"'), 1)          # one place marked in the way around
                self.assertIn(f'<link rel="icon" href="{look.ICON}" type="image/svg+xml">', text)
                self.assertIn(look.footer(), text)

    def test_one_style_sheet_and_one_kind_of_policy_for_every_page(self):
        for sheet in (render.JOURNAL_CSS, render.FRONT_STYLE, viewer.VIEWER_CSS, oauth.CONSENT_CSS):
            self.assertIs(sheet, look.STYLE)
        for policy in (render.JOURNAL_CSP, render.FRONT_CSP, viewer.VIEWER_CSP, signin.PAGE_HEADERS["Content-Security-Policy"],
                       oauth._csp("'self'")):
            self.assertTrue(policy.startswith(f"default-src 'none'; style-src {look.STYLE_SRC}; font-src 'self'; "
                                              "img-src 'self'; base-uri 'none'; form-action "), policy)
            self.assertTrue(policy.endswith("; frame-ancestors 'none'"), policy)
        digest = base64.b64encode(__import__("hashlib").sha256(look.STYLE.encode()).digest()).decode()
        self.assertEqual(look.STYLE_SRC, f"'sha256-{digest}'")

    def test_an_items_name_breaks_a_long_word_rather_than_push_the_page_sideways(self):
        """On a phone, an item's name with one unbroken run, a long test name or a full hash, pushed the page sideways:
        the journal page 656 wide at 390 and 320, the board 724 and 589, and the board 1,510 wide at 1,280 with a long
        test name (measured in Chromium). The name breaks a long word anywhere it has to, as the entries' own text does
        (.text), on both pages and at every width. The suite has no browser, so this holds the rule itself; the pull
        request has the measures."""
        style = look.STYLE.replace("\n", "")
        for rule in (r"\.btitle", r"\.item \.title"):
            with self.subTest(rule=rule):
                body = re.search(r"\}" + rule + r"\{([^}]*)\}", style).group(1)
                self.assertIn("overflow-wrap:anywhere", body.split(";"))
        self.assertIn(".text{white-space:pre-wrap;overflow-wrap:anywhere;", style)

    def test_an_items_description_on_the_board_breaks_a_long_word_rather_than_push_the_page_sideways(self):
        """On a phone, an item's description on the board page with one unbroken run, a full hash, pushed the page
        sideways: 651 wide at 390 and at 320 (measured in Chromium). The description breaks a long word anywhere it has
        to, as the item's name now does and the entries' own text does (.text), at every width. The suite has no
        browser, so this holds the rule itself; the pull request has the measures."""
        style = look.STYLE.replace("\n", "")
        body = re.search(r"\}\.item \.desc\{([^}]*)\}", style).group(1)
        self.assertIn("overflow-wrap:anywhere", body.split(";"))

    def test_every_page_breaks_a_long_word_it_must_wherever_it_sits(self):
        """A long unbroken word (a 60-letter project, a 64-letter hash, a long test name, an address) pushed a page
        sideways wherever the sheet had no rule for its slot: the subject chips and each entry's project on the journal
        page (582 wide at 390 and 320), an item's links and project on the board page (1,368 at 1,280, 730 at 390), the
        client's name and address on the approval page (1,166 at 390), a project's or a tag's name as a store page's
        heading (1,512 and 1,649 at 1,280), a search hit (799 at 390); measured in Chromium. Every element now breaks a
        long word where it must, from the page's own body, so a slot the sheet never names holds one too. The suite has
        no browser, so this holds the rule itself; the pull request has the measures."""
        style = look.STYLE.replace("\n", "")
        body = re.search(r"\}body\{([^}]*)\}", style).group(1)
        self.assertIn("overflow-wrap:anywhere", body.split(";"))

    def test_a_tables_cells_keep_their_words_whole_and_only_a_word_marked_long_breaks(self):
        """A table sizes its columns by their words, and a cell that may break any word lets its column narrow to one
        letter. With that rule on every cell, an id, a date or a kind broke in the middle at 1,280 wide; with it on the
        columns that hold names or free text (class w), ordinary words broke there: memory_p/in in the pin log at 1,366,
        1,280 and 1,024, a 7-letter hash used as a tag, releas/e at 390 (measured in Chromium). Only a word longer than
        20 letters may break. So every cell keeps its words whole, a word column's too, and so does a heading; in a word
        column the server marks each word longer than 20 letters (class long, viewer.LONG_WORD), and the sheet breaks
        that word alone, where it must."""
        rules: dict[str, list[str]] = {}
        for rule in look.STYLE.replace("\n", "").split("}"):
            if "{" in rule:
                selector, body = rule.rsplit("{", 1)
                rules[selector.rsplit("{", 1)[-1].strip()] = body.split(";")
        self.assertIn("overflow-wrap:normal", rules["td"])
        self.assertIn("overflow-wrap:normal", rules["th"])
        self.assertNotIn("overflow-wrap:anywhere", rules.get("td.w", []))
        self.assertIn("overflow-wrap:anywhere", rules.get(".long", []))

    def test_markup_in_the_asked_for_subject_reaches_the_tab_and_the_empty_board_escaped(self):
        """The subject a page is asked for is words from the address, anyone's. It stands in the tab's title and in the
        empty board's line, escaped in both, as everywhere else on the page."""
        planted = '"><img src=x onerror=alert(1)><b>bold</b>'
        page = self.client.get("/journal.md", params={"subject": planted}, headers=LOGIN)
        self.assertEqual(page.status_code, 200)
        safe = html.escape(planted)
        self.assertIn(f"<title>Chronicle journal: {safe}</title>", page.text)
        self.assertIn(f"<p>Nothing is posted for {safe}. To put something here, tell any session", page.text)
        for raw in ("<img src=x", "<b>bold</b>"):
            self.assertNotIn(raw, page.text)

    def test_markup_in_a_board_items_project_reaches_the_board_page_escaped(self):
        """A board item's project is words any session gives (board_write takes up to 60 letters and lowercases them).
        On the board page it stands on the item's card as a link to the project's journal: escaped in the link's words,
        and written into the link's address as an address's words, so nothing in it is read as markup and the link leads
        to that project's own journal page, where the item is listed."""
        planted = '"><img src=x onerror=alert(1)><b>bold</b>'
        self.store.board_add(item_type="task", name="Port the board", status="open", description="", subject=planted,
                             change={"quote": "Put the port on the board.", "session": "s_board", "surface": "chat"})
        page = self.client.get("/", headers=LOGIN)
        self.assertEqual(page.status_code, 200)
        address = f"{BASE}/journal.md?subject=%22%3E%3Cimg+src%3Dx+onerror%3Dalert%281%29%3E%3Cb%3Ebold%3C%2Fb%3E"
        self.assertIn(f'<a class="subject c-gray" href="{address}">{html.escape(planted)}</a>', page.text)
        for raw in ("<img src=x", "<b>bold</b>"):
            self.assertNotIn(raw, page.text)
        journal = self.client.get(address.removeprefix(BASE), headers=LOGIN)
        self.assertEqual(journal.status_code, 200)
        self.assertIn(f"<title>Chronicle journal: {html.escape(planted)}</title>", journal.text)
        self.assertIn(">Port the board</a>", journal.text)                  # the item, on its project's page

    def test_the_pages_before_sign_in_carry_the_wordmark_and_nowhere_to_go(self):
        consent = oauth._page("Chronicle: allow access?", "<p>A connector asks.</p>").body.decode()
        for page in (signin.refused_page(), signin.entered_page("/journal.md"), consent):
            with self.subTest(page=page[:200]):
                self.assertIn(look.brand_only(), page)
                self.assertNotIn('class="site-nav"', page)                 # nothing to open before signing in
                self.assertIn(look.footer(read_only=False), page)
                self.assertNotIn("Read only.", page)
        self.assertIn("This sign-in link does not work.", signin.refused_page())
        self.assertIn('<meta http-equiv="refresh" content="0; url=/journal.md">', signin.entered_page("/journal.md"))


class WordmarkTests(unittest.TestCase):
    """The wordmark's lettering stands at least as tall as a page's title, at every width. A title's height is its
    letters on the line: from the top of its tallest letter down to the line the letters stand on, the tails of g, y and
    p not counted."""

    # How tall a title's letters stand in Cormorant Garamond 500, in ems, measured in Chromium over every printable
    # ASCII character: the slash 0.74, the tallest letters (h, l, d, f, T and others) 0.73. The rule holds for
    # titles in the pages' own fonts; letters they do not carry are drawn in a font of the computer's own. It
    # compares the letters themselves: a mark above one (the circumflex in ĥ) is not counted, as tails below are
    # not. So taken, every common letter of the shipped cuts, plain or accented, stands within this; some rare old and
    # phonetic letters stand taller by their own shape.
    TITLE_LETTERS = 0.74

    @staticmethod
    def lettering() -> tuple[float, float]:
        """The lettering's height and the file's width, in the file's own units. The lettering is the last path
        (HRONICLE: the C is the mark), and its first shape, the H, stands from the top of the capitals to the line."""
        svg = (look.STATIC_DIR / "brand" / "chronicle-wordmark.svg").read_text(encoding="utf-8")
        width = float(re.search(r'viewBox="[\d.]+ [\d.]+ ([\d.]+) [\d.]+"', svg).group(1))
        h = re.findall(r'<path d="([^"]+)"', svg)[-1].split("M")[1]
        ys, at, words = [], None, re.findall(r"[LQZ]|-?[\d.]+", "M" + h)
        numbers = [float(w) for w in words if w not in "LQZ"]
        ops = re.findall(r"[MLQZ]", "M" + h)
        it = iter(numbers)
        for op in ops:
            if op in "ML":
                x, y = next(it), next(it)
            elif op == "Q":
                cx, cy, x, y = next(it), next(it), next(it), next(it)
                bend = at[1] - 2 * cy + y                  # a curve's own top or bottom, where it has one
                if bend and 0 < (at[1] - cy) / bend < 1:
                    s = (at[1] - cy) / bend
                    ys.append((1 - s) ** 2 * at[1] + 2 * (1 - s) * s * cy + s * s * y)
            else:
                continue
            ys.append(y)
            at = (x, y)
        return max(ys) - min(ys), width

    def test_the_lettering_is_at_least_a_titles_height_at_every_width(self):
        style = look.STYLE.replace("\n", "")
        tall, span = self.lettering()
        self.assertAlmostEqual(tall, 46.0, places=1)                   # 57 to 103 in the file's units
        wide = float(re.search(r"\.brand img\{[^}]*?width:(\d+)px", style).group(1))
        title = float(re.search(r"(?:^|\})h1\{[^}]*?font-size:(\d+)px", style).group(1))
        for width in (1600, 1280, 1024, 761):                           # the page's title at its full size
            with self.subTest(width=width):
                content = min(width, 1120) - 64
                self.assertGreaterEqual(min(wide, content) * tall / span, title * self.TITLE_LETTERS + 1)
        self.assertTrue(".wrap{max-width:1120px;margin:0 auto;padding:0 32px 80px;container-type:inline-size}" in style,
                        "a narrow title is not sized by the page's own column")
        narrow = re.search(r"@media \(max-width:760px\)\{\.wrap\{padding:0 16px 56px\}.*?h1\{font-size:min\("
                           r"(\d+)px,calc\(100cqi\*([\d.]+)\)\)\}", style)
        self.assertIsNotNone(narrow, "no title sized to a narrow screen")
        most, share = float(narrow.group(1)), float(narrow.group(2))
        for width in range(320, 761):                                   # a pixel to spare at every width
            with self.subTest(width=width):
                content = width - 32
                size = min(most, content * share)
                self.assertGreaterEqual(min(wide, content) * tall / span, size * self.TITLE_LETTERS + 1)

    def test_the_features_document_says_which_titles_the_rule_holds_for(self):
        """The rule holds for titles drawn in the pages' own fonts, which carry the Latin and Latin Extended
        letters. A title in letters they do not carry, such as a tag in Hindi or in Vietnamese, is drawn in a font
        of the computer's own and may stand a little taller. The features document says so, so a person measures it
        that way."""
        text = " ".join((ROOT / "docs" / "features-details.md").read_text(encoding="utf-8").split())
        self.assertIn("That holds for a title drawn in the pages' own fonts, which carry the Latin and Latin Extended "
                      "letters.", text)
        self.assertIn("is drawn in a font of your computer's own, and may stand a little taller.", text)
        self.assertIn("The rule compares the letters themselves: a mark above a letter, such as the circumflex in "
                      "ĥ, the accent in É or the dots in Ü, is not counted, as the tails below are not.", text)

    def test_every_title_chronicle_writes_is_in_the_letters_the_rule_is_measured_on(self):
        """Every title of Chronicle's own pages, the signed-in ones and those before sign-in, is plain printable
        ASCII, the letters TITLE_LETTERS was measured over: so each stands within it, and the wordmark's rule holds
        for each at every width. Titles a person's own words make, a project's or a tag's name, are the features
        document's to speak for."""
        client = TestClient(create_app(make_config(), a_store()))
        pages = [client.get(path, headers=LOGIN).text for path in PAGES]
        back = "https://example.com/back"
        reg = client.post("/oauth/register", json={"client_name": "A connector", "redirect_uris": [back],
                                                   "token_endpoint_auth_method": "none"})
        self.assertEqual(reg.status_code, 201, reg.text)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(b"a verifier").digest()).rstrip(b"=").decode()
        ask = {"response_type": "code", "redirect_uri": back, "code_challenge": challenge,
               "code_challenge_method": "S256", "state": "s", "scope": "journal"}
        for client_id, status in ((reg.json()["client_id"], 200), ("c_nobody", 400)):  # the approval page; a refusal
            page = client.get("/oauth/authorize", params={**ask, "client_id": client_id})
            self.assertEqual(page.status_code, status, page.text)
            pages.append(page.text)
        pages += [signin.refused_page(), signin.entered_page("/journal.md"), signin.file_page("http://127.0.0.1:1/x")]
        titles = {html.unescape(re.search(r"<h1>(.*?)</h1>", page, re.S).group(1)) for page in pages}
        self.assertGreaterEqual(len(titles), 11)
        for title in titles:
            with self.subTest(title=title):
                self.assertTrue(title.isascii() and title.isprintable(), title)

    def test_on_a_narrow_screen_no_heading_outgrows_the_title(self):
        style = look.STYLE.replace("\n", "")
        phone = style[style.index("@media (max-width:760px)"):]
        sizes = dict(re.findall(r"(h1|h2|\.big|\.item \.title|\.consent \.who)\{font-size:min\(\d+px,calc\(100cqi\*"
                                r"([\d.]+)\)\)", phone))
        self.assertEqual(set(sizes), {"h1", "h2", ".big", ".item .title", ".consent .who"})
        for name, share in sizes.items():
            self.assertLessEqual(float(share), float(sizes["h1"]), name)

    def test_the_wordmark_says_the_size_it_is_drawn_at(self):
        tall, span = 140, 637                                           # the file's viewBox
        found = re.search(r'<img src="[^"]+chronicle-wordmark.svg" alt="Chronicle" width="(\d+)" height="(\d+)">',
                          look.brand_only())
        wide = int(re.search(r"\.brand img\{[^}]*?width:(\d+)px", look.STYLE).group(1))
        self.assertEqual(int(found.group(1)), wide)
        self.assertEqual(int(found.group(2)), round(wide * tall / span))


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.store = a_store()

    def test_the_journal_shows_the_board_on_its_newest_page_even_when_nothing_is_posted(self):
        older = self.store.insert_journal(kind="note", text="The first entry", session=None, subject="chronicle")
        self.store.insert_journal(kind="note", text="The second entry", session=None, subject="chronicle")
        page = render.journal_page_html(self.store, base=BASE)
        self.assertIn('<section class="panel" aria-label="The board">', page)
        self.assertIn(f'<a href="{BASE}/">Open the board</a>', page)
        self.assertIn("Nothing is posted. To put something here, tell any session, in your own words, for example: "
                      f'<span class="say">{html.escape(render.BOARD_SAY)}</span>', page)
        mine = render.journal_page_html(self.store, subject="chronicle", base=BASE)
        self.assertIn("Nothing is posted for chronicle.", mine)
        back = render.journal_page_html(self.store, before=self.store.journal_entries(limit=1)[0]["id"], base=BASE)
        self.assertIn("The first entry", back)
        self.assertNotIn('aria-label="The board"', back)                    # the newest page alone carries it
        self.assertTrue(older)

    def test_the_board_page_says_how_to_post_when_nothing_is_posted(self):
        page = render.front_page_html(self.store, base=BASE)
        self.assertIn('<span class="caps gold">Posted</span><span class="dim">0 open</span>', page)
        self.assertIn('<p class="big">Nothing Is Posted Yet</p>', page)
        self.assertIn(f'<img src="{look.MARK}" alt="" width="115" height="156">', page)
        self.assertIn(f'<p class="say">{html.escape(render.BOARD_SAY)}</p>', page)
        self.assertIn("None yet. When a session hands its work on", page)
        self.assertIn("None yet. A note one session leaves for another", page)


class StoreLookTests(unittest.TestCase):
    # Every table the store's pages draw, by its headings, and the columns that hold names or free text: those break
    # a long word (class w), and every other column keeps its words whole. A model's name is one: a client names it,
    # 200 characters at most, with no break it must have. A new table has to say which it has.
    WORD_COLUMNS = {
        ("week from Monday (UTC)", "records", "journal entries"): set(),
        ("", "written by a session", "auto", "all"): set(),
        ("project", "records", "journal entries", "all"): {"project"},
        ("kind", "entries"): set(),
        ("source", "records"): set(),
        ("", "records"): set(),
        ("link", "live"): set(),
        ("model", "known how", "records", "journal entries"): {"model"},
        ("", "count"): set(),
        ("written", "id", "what", "text"): {"text"},
        ("link", "proposed by", "why", "now"): {"why", "now"},
        ("passage", "characters", "length", "starts after", "opens with"): {"opens with"},
        ("when", "what", "entry", "the user's words", "turn", "session", "model", "why refused"):
            {"what", "the user's words", "model", "why refused"},
        ("when", "how", "alike", "session", "source", "wording"): {"session", "wording"},     # session, with its model
        ("entry", "kind", "project", "written", "text", "pinned", "the user's words", "turn", "session", "model"):
            {"project", "text", "the user's words", "model"},
        ("tag", "records", "journal entries"): {"tag"},
        ("entry", "kind", "project", "written", "text", "tags"): {"project", "text", "tags"},
    }

    PROJECT = "storefront" * 6                                       # a 60-letter project
    DIGEST = "3f9a1c0e5b7d2a8f" * 4                                  # a 64-letter hash
    SHORT = DIGEST[:7]                                               # a 7-letter hash, used as a tag
    TEST = "test_a_spent_chain_retries_at_1_3_and_5_minutes_then_fails"

    def filled(self) -> tuple[TestClient, tuple[str, ...]]:
        """A store whose pages draw every table, filled with long words and with short ones: the project, the hashes
        and the test's name above; a refused pin try, whose line in the pin log reads "refused pin, by memory_pin";
        and a pinned record another has replaced since, as a store from before pins moved with the link holds one.
        Returns a client signed in as a browser is, and every page to read."""
        project, digest, short, test = self.PROJECT, self.DIGEST, self.SHORT, self.TEST
        ctx = make_ctx(surface="code")
        store = ctx.store
        code = re.search(r"Session (s_[a-z0-9]+)",
                         ok(ctx, "memory_open", subject=project, model="claude-opus-5-5")).group(1)

        def say(prompt):
            if store.newest_prompt(code) is not None:
                store.close_turn(code, "Done.")
            store.record_prompt(code, prompt)

        long_text = f"The release {digest} ships. " + " ".join(f"Step {n} of the release runs." for n in range(60))
        first = record_id(ok(ctx, "memory_record", session=code, kind="fact", source="stated", text=long_text,
                             subject=project, tags=[test, digest]))
        second = record_id(ok(ctx, "memory_record", session=code, kind="fact", source="stated", subject=project,
                              text=f"{test} fails until {digest} lands.", tags=[test, short]))
        ok(ctx, "memory_record", session=code, kind="fact", source="stated", subject=project,   # a sighting of it
           text=long_text)
        store.add_link(kind="related", from_id=second, to_id=first, proposed_by="writer", source="stated",
                       basis=f"Both name {digest}")
        ok(ctx, "journal_write", session=code, kind="note", subject=project, tags=[test, digest],
           text=f"The note names {digest}.", **{"for": "all"})
        say("Pin it.")
        ok(ctx, "memory_pin", session=code, id=first, quote="Pin it", project=project)
        say("I said pin it yesterday.")
        fail(ctx, "memory_pin", session=code, id=second, quote="pin it")
        say("Pin it.")
        ok(ctx, "memory_pin", session=code, id=second, quote="Pin it", project=project)
        newer = record_id(ok(ctx, "memory_record", session=code, kind="fact", source="stated", subject=project,
                             text=f"The chain retries three times now that {digest} has landed.", tags=[short]))
        with store.connect() as conn:
            conn.execute("UPDATE records SET supersedes = ? WHERE id = ?", (second, newer))
        client = TestClient(create_app(ctx.config, store), base_url=BASE)
        return client, ("/store", f"/store/project?name={project}", f"/store/entry/{first}",
                        f"/store/entry/{second}", "/store/pins", "/store/tags", f"/store/tag?name={digest}",
                        f"/store/tag?name={short}")

    @staticmethod
    def tables(text: str):
        """Each table in a page's text: its headings, and each of its rows as (class, cell) pairs."""
        for table in re.findall(r"<table>(.*?)</table>", text, re.S):
            heads = tuple(html.unescape(h) for h in re.findall(r"<th[^>]*>(.*?)</th>", table))
            rows = [re.findall(r"<td( class=\"[^\"]*\")?>(.*?)</td>", row, re.S)
                    for row in re.findall(r"<tr>((?:(?!</tr>).)*?<td.*?)</tr>", table, re.S)]
            yield heads, rows

    def test_each_table_names_the_columns_that_hold_names_and_free_text(self):
        """Every table on every store page, filled with long words: a column that holds a project, a tag, an entry's
        text, the user's words or a reason is a word column (class w) in every row, and no other column is. The pages
        are read as a signed-in browser reads them. "Pinned, and replaced since" has the headings of "Pinned now", so it
        is looked for by its own heading too."""
        client, paths = self.filled()
        seen: set[tuple[str, ...]] = set()
        for path in paths:
            page = client.get(path, headers=LOGIN)
            self.assertEqual(page.status_code, 200, path)
            for heads, rows in self.tables(page.text):
                self.assertIn(heads, self.WORD_COLUMNS, f"{path}: a table that says nothing of its word columns")
                seen.add(heads)
                for row in rows:
                    found = {heads[i] for i, (cls, _cell) in enumerate(row) if cls == ' class="w"'}
                    self.assertEqual(found, self.WORD_COLUMNS[heads], f"{path}: {heads}")
        self.assertEqual(seen, set(self.WORD_COLUMNS))                 # every table, each of them seen
        pins = client.get("/store/pins", headers=LOGIN).text
        replaced = list(self.tables(pins.split("<h2>Pinned, and replaced since</h2>")[1].split('<h2 id="log">')[0]))
        self.assertEqual(len(replaced), 1)
        heads, rows = replaced[0]
        self.assertEqual(heads, ("entry", "kind", "project", "written", "text", "pinned", "the user's words", "turn",
                                 "session", "model"))
        self.assertEqual(len(rows), 1)
        self.assertEqual({heads[i] for i, (cls, _cell) in enumerate(rows[0]) if cls == ' class="w"'},
                         {"project", "text", "the user's words", "model"})

    def test_in_a_table_only_a_word_longer_than_20_letters_is_marked_to_break(self):
        """In a table only a word longer than 20 letters may break. On every store page, each word in a word column's
        text that is longer than 20 letters as the page shows them is marked long, and nothing else is: no shorter word,
        no other column, no link's address and, outside a table, nothing but a project's name in its chip (the test
        below holds where). The words once seen broken at 1,024 wide and up, memory_pin in the pin log and a 7-letter
        hash used as a tag, are whole."""
        client, paths = self.filled()
        for path in paths:
            text = client.get(path, headers=LOGIN).text
            inside = 0
            for heads, rows in self.tables(text):
                for row in rows:
                    for i, (cls, cell) in enumerate(row):
                        with self.subTest(path=path, column=heads[i]):
                            marked, plain = words_in(cell)
                            if cls != ' class="w"':
                                self.assertEqual(marked, [])
                            self.assertTrue(all(len(word) > viewer.LONG_WORD for word in marked), marked)
                            self.assertEqual([word for word in plain if len(word) > viewer.LONG_WORD], [])
                            inside += cell.count('<span class="long">')
            chips = re.findall(r'<a class="subject c-[a-z]+" href="[^"<]*"><span class="long">([^<]*)</span></a>',
                               re.sub(r"<table>.*?</table>", "", text, flags=re.S))
            self.assertEqual(set(chips) - {self.PROJECT}, set(), path)
            self.assertEqual(text.count('class="long"'), inside + len(chips), path)    # and nothing else outside one
            self.assertEqual(re.findall(r'="[^"]*<', text), [], path)          # and nothing in an attribute
        pins = client.get("/store/pins", headers=LOGIN).text
        self.assertIn('<td class="w">refused pin, by memory_pin</td>', pins)
        tag = client.get(f"/store/tag?name={self.SHORT}", headers=LOGIN).text
        self.assertIn(f'<span class="tag">{self.SHORT}</span>', tag.split("<table>")[1])
        self.assertIn(f'<span class="tag"><span class="long">{self.DIGEST}</span></span>',
                      client.get(f"/store/tag?name={self.DIGEST}", headers=LOGIN).text.split("<table>")[1])
        tags = client.get("/store/tags", headers=LOGIN).text
        self.assertIn(f'">{self.SHORT}</a>', tags)
        self.assertIn(f'"><span class="long">{self.DIGEST}</span></a>', tags)
        overview = client.get("/store", headers=LOGIN).text
        self.assertRegex(overview, rf'<td class="w"><a class="subject c-gray" href="[^"<]*name={self.PROJECT}">'
                                   rf'<span class="long">{self.PROJECT}</span></a></td>')   # gray: no color set

    def test_outside_a_table_a_long_project_name_is_marked_in_its_chip(self):
        """A project name over 20 letters stands in a chip outside a table in three places: an entry's own page, each of
        search's hits, and the nearest projects a search with no hits names. There the chip kept its own type and the
        room at its sides, so at 320 wide the 60-letter name took 3 lines where a plain link took 2. The server marks
        the name there as it does in a table (class long), and the sheet lays such a chip out as it does in a table
        (test_colors holds the rule). A name of 20 letters or fewer is left as it was, and so is everything else outside
        a table."""
        client, paths = self.filled()
        chip = (rf'<a class="subject c-gray" href="[^"<]*name={self.PROJECT}"><span class="long">{self.PROJECT}</span>'
                r"</a>")
        for path in paths[2:4]:                                         # the two entries' own pages
            page = client.get(path, headers=LOGIN).text
            self.assertRegex(page, r"<dt>project</dt><dd>" + chip + r"</dd>", path)
        hits = client.get(f"/store/search?q={self.DIGEST}", headers=LOGIN).text
        found = re.findall(r" in " + chip + r", ", hits.split('<ol class="hits">')[1])
        self.assertGreaterEqual(len(found), 2)
        self.assertEqual(len(found), hits.count('<span class="long">' + self.PROJECT))    # every hit's, and no other
        none = client.get("/store/search?q=zebracrossing", headers=LOGIN).text
        self.assertIn("<p>No hits.</p>", none)
        self.assertRegex(none, r"<p>Nearest projects: " + chip + r" \(\d+\)</p>")
        self.assertEqual(re.findall(r'="[^"]*<', hits + none), [])                 # nothing in an attribute

        ctx = make_ctx(surface="code")                                   # 20 letters keep whole; 21 are marked
        for name in ("a" * 20, "b" * 21, "website"):
            code = re.search(r"Session (s_[a-z0-9]+)", ok(ctx, "memory_open", subject=name)).group(1)
            record = record_id(ok(ctx, "memory_record", session=code, kind="fact", source="stated", subject=name,
                                  text=f"Quokkas are counted for {name} alone."))
            pages = TestClient(create_app(ctx.config, ctx.store), base_url=BASE)
            entry = pages.get(f"/store/entry/{record}", headers=LOGIN).text
            hit = pages.get(f"/store/search?q=quokkas%20{name}", headers=LOGIN).text
            shown = f'<span class="long">{name}</span>' if len(name) > viewer.LONG_WORD else name
            link = f'<a class="subject c-gray" href="{BASE}/store/project?name={name}">{shown}</a>'
            with self.subTest(name=name):
                self.assertIn(f"<dt>project</dt><dd>{link}</dd>", entry)
                self.assertIn(f" in {link}, ", hit)
                self.assertEqual((entry + hit).count(f'class="long">{name}<'),      # its own name, each place once
                                 2 if len(name) > viewer.LONG_WORD else 0)

    def test_the_overview_shows_its_numbers_at_a_glance(self):
        store = a_store()
        page = viewer.overview_page(store, base=BASE)
        self.assertIn("<h1>Everything Chronicle Keeps</h1>", page)
        self.assertIn('<nav class="tabs" aria-label="The store"><a class="here" aria-current="page" '
                      f'href="{BASE}/store">Overview</a>', page)
        for label in ("Records", "Journal entries", "Pinned", "Sessions"):
            self.assertIn(f'<div class="num">0</div><p class="caps dim">{label}</p>', page)

    def test_the_weeks_are_bars_the_busiest_full_height_and_this_week_lighter(self):
        weeks = [("2026-11-02", 3, 1), ("2026-11-09", 0, 0), ("2026-11-16", 10, 2), ("2026-11-23", 1, 0)]
        chart, names = viewer._weeks_chart(weeks)
        bars = re.findall(r'<div class="b (h\d+)( part)?"></div>', chart)
        self.assertEqual(bars, [("h15", ""), ("h0", ""), (f"h{look.BAR_STEPS}", ""), ("h4", " part")])
        self.assertIn('title="Week from 16 Nov: 12 entries, 10 records and 2 journal entries"', chart)
        self.assertIn('title="Week from 23 Nov, so far: 1 entry, 1 record and 0 journal entries"', chart)
        self.assertEqual(re.findall(r'<span class="val">([^<]*)</span>', chart), ["12", "1"])   # two labeled
        self.assertIn('aria-label="Entries written each week for the last 4 weeks, the most 12 in the week from 16 Nov,'
                      ' and 1 so far this week"', chart)
        self.assertIn("<span>23 Nov</span>", names)                         # this week is always named
        for step in range(look.BAR_STEPS + 1):                              # every height a bar can take is a class
            self.assertIn(f".h{step}{{height:{step * 2}%}}", look.STYLE)
        quiet, _names = viewer._weeks_chart([("2026-11-16", 0, 0), ("2026-11-23", 0, 0)])
        self.assertEqual(re.findall(r'class="b (h\d+)', quiet), ["h0", "h0"])     # no week with anything: no bar
        self.assertEqual(viewer._weeks_chart([]), [])


    def test_no_label_of_the_weeks_reaches_past_the_chart(self):
        """On a phone a week's column is narrower than its label. A label is centred on its week and spills both
        ways, and the first and last, under the bars and over them, are held to the chart's own edges, so none
        reaches past the page and makes it scroll sideways."""
        rules: dict[str, str] = {}                       # every declaration a selector has, wide screens and narrow
        for rule in look.STYLE.replace("\n", "").split("}"):
            if "{" in rule:
                selector, body = rule.rsplit("{", 1)
                key = selector.rsplit("{", 1)[-1].strip()
                rules[key] = rules.get(key, "") + body + ";"
        self.assertIn("display:flex;justify-content:center;", rules[".xl span"])      # centred, spilling both ways
        self.assertIn("justify-content:flex-start;", rules.get(".xl span:first-child", ""))
        self.assertIn("justify-content:flex-end;", rules.get(".xl span:last-child", ""))
        self.assertIn("align-items:center;", rules[".col"])                            # the numbers over the bars
        self.assertIn("align-self:flex-start;", rules.get(".col:first-child .val", ""))
        self.assertIn("align-self:flex-end;", rules.get(".col:last-child .val", ""))
        self.assertIn("visibility:hidden;", rules.get(".xl .minor", ""))                 # on a phone, half the names
        self.assertIn("@media (max-width:600px){.xl .minor{visibility:hidden}}", look.STYLE.replace("\n", ""))
        weeks = [(f"2026-{1 + k // 4:02d}-{1 + 7 * (k % 4):02d}", k, 0) for k in range(26)]
        _chart, names = viewer._weeks_chart(weeks)
        labels = re.findall(r'<span( class="minor")?>([^<]*)</span>', names)
        named = [k for k, (_minor, text) in enumerate(labels) if text]
        kept = [k for k, (minor, text) in enumerate(labels) if text and not minor]
        self.assertEqual(len(labels), 26)
        self.assertEqual(kept, named[::-1][::2][::-1])                 # every other name, counted from this week
        self.assertEqual(kept[-1], 25)                                 # this week's name always stays
        self.assertTrue(all(not minor for minor, text in labels if not text))


VOID = {"br", "hr", "img", "input", "wbr"}


def words_in(cell: str) -> tuple[list[str], list[str]]:
    """The words of a table cell's text as the page shows them, a word being what stands between spaces or tags:
    those inside a mark of class long, and the rest."""
    marked: list[str] = []
    plain: list[str] = []
    open_marks: list[bool] = []                  # each element open here, and whether it is a mark of class long
    for part in re.split(r"(<[^>]*>)", cell):
        if part.startswith("</"):
            if open_marks:
                open_marks.pop()
        elif part.startswith("<"):
            if re.match(r"<([a-z0-9]+)", part).group(1) not in VOID:
                open_marks.append(part == '<span class="long">')
        else:
            words = [html.unescape(word) for word in re.split(r"[ \t\n\r]+", part) if word]
            (marked if any(open_marks) else plain).extend(words)
    return marked, plain


class LongWordTests(unittest.TestCase):
    """In a table only a word longer than 20 letters may break, and the server marks each such word in a word column
    (viewer._breakable). It marks words in the text only, never inside a tag or an attribute (a link's address, a
    title), and never splits an escaped letter such as &amp;, which counts as the one letter the page shows."""

    def test_a_word_longer_than_20_letters_is_marked_and_one_of_20_is_left_whole(self):
        self.assertEqual(viewer.LONG_WORD, 20)
        twenty, longer = "a" * 20, "b" * 21
        self.assertEqual(viewer._breakable(twenty), twenty)
        self.assertEqual(viewer._breakable(longer), f'<span class="long">{longer}</span>')
        self.assertEqual(viewer._breakable("refused pin, by memory_pin"), "refused pin, by memory_pin")
        self.assertEqual(viewer._breakable(f"one {longer}\n{twenty}  two"),
                         f'one <span class="long">{longer}</span>\n{twenty}  two')       # the spaces as they were

    def test_a_word_is_counted_with_what_it_carries_as_the_page_shows_it(self):
        quoted = "“" + "c" * 19 + "”"                                      # the user's words in their quotes: 21
        self.assertEqual(viewer._breakable(quoted), f'<span class="long">{quoted}</span>')
        path = "/" + "d" * 9 + "/" + "e" * 9                                # a path of 20 is one word, left whole
        self.assertEqual(viewer._breakable(path), path)

    def test_nothing_inside_a_tag_or_an_attribute_is_marked(self):
        word = "f" * 30
        cell = (f'<a href="/store/project?name={word}" title="{word}">{word}</a> '
                f'<span class="tag">{word}</span><span class="tag">3f9a1c0</span>')
        self.assertEqual(viewer._breakable(cell),
                         f'<a href="/store/project?name={word}" title="{word}"><span class="long">{word}</span></a> '
                         f'<span class="tag"><span class="long">{word}</span></span><span class="tag">3f9a1c0</span>')

    def test_an_escaped_letter_counts_as_one_and_is_never_split(self):
        twenty = html.escape("Q&A" + "g" * 17)                              # 20 as the page shows it, 24 as written
        self.assertEqual(viewer._breakable(twenty), twenty)
        longer = html.escape("Q&A" + "g" * 18)
        self.assertEqual(viewer._breakable(longer), f'<span class="long">{longer}</span>')
        ampersands = html.escape("&" * 20)                                  # 100 as written, 20 shown
        self.assertEqual(viewer._breakable(ampersands), ampersands)
        self.assertEqual(viewer._breakable(ampersands + "&amp;"), f'<span class="long">{ampersands}&amp;</span>')

    def test_a_table_marks_long_words_in_its_word_columns_and_nowhere_else(self):
        word = "h" * 25
        table = viewer._table(("id", "text", "count"), [(word, f"{word} memory_pin", "3")], numbers=(2,), words=(1,))
        self.assertIn(f"<td>{word}</td>", table)
        self.assertIn(f'<td class="w"><span class="long">{word}</span> memory_pin</td>', table)
        self.assertIn('<td class="n">3</td>', table)
        self.assertIn("<th>id</th>", table)


class StaticTests(unittest.TestCase):
    def test_static_serves_the_fonts_and_brand_art_to_anyone_and_nothing_else(self):
        client = TestClient(create_app(make_config()))
        self.assertEqual(len(look.STATIC_FILES), 11)                        # six fonts, five pieces of brand art
        for name, media in look.STATIC_FILES.items():
            with self.subTest(name=name):
                served = client.get(f"/static/{name}")                    # no token, no login
                self.assertEqual(served.status_code, 200)
                self.assertEqual(served.headers["content-type"], media)
                self.assertEqual(served.content, (look.STATIC_DIR / name).read_bytes())
                for header, value in STATIC_HEADERS.items():             # their exact values, not look's own
                    self.assertEqual(served.headers[header], value)
                if name.endswith(".woff2"):
                    self.assertEqual(served.content[:4], b"wOF2")
                else:
                    self.assertNotIn(b"<script", served.content.lower())
        for name in ("fonts/jost-OFL.txt", "brand/missing.svg", "fonts/look.py", "other/chronicle-icon.svg",
                     "brand/..%2f..%2flook.py"):
            with self.subTest(name=name):
                self.assertEqual(client.get(f"/static/{name}").status_code, 404)
        named = set(re.findall(r"url\(/static/([^)]*)\)", look.STYLE))
        named |= {address.removeprefix("/static/") for address in (look.WORDMARK, look.MARK, look.MARK_SMALL, look.ICON)}
        named.add("brand/chronicle-banner.svg")                             # the README's banner, served, shown by no page
        self.assertEqual(named, set(look.STATIC_FILES))                     # every file named is served, and no other

    def test_every_other_address_under_static_is_a_404_and_never_a_redirect(self):
        """A slash at the end, a slash too many, a folder, or the route's own root: each is a 404 by itself, with no
        redirect to follow to one."""
        client = TestClient(create_app(make_config()), follow_redirects=False)
        for name in look.STATIC_FILES:
            with self.subTest(name=name):
                self.assertEqual(client.get(f"/static/{name}").status_code, 200)
                for address in (f"/static/{name}/", f"/static/{name}//", f"/static//{name}", f"/static/{name}/more",
                                "/static/" + name.replace("/", "//")):
                    self.assertEqual(client.get(address).status_code, 404, address)
        for address in ("/static", "/static/", "/static//", "/static/brand", "/static/brand/", "/static/fonts/",
                        "/static/brand/missing.svg", "/static/brand/missing.svg/", "/staticky"):
            with self.subTest(address=address):
                self.assertEqual(client.get(address).status_code, 404)
        # A file's address with the slash after /static left out is no file's either: the route takes it, since it takes
        # every address that begins /static, and it is a 404.
        for name in look.STATIC_FILES:
            with self.subTest(address=f"/static{name}"):
                self.assertEqual(client.get(f"/static{name}").status_code, 404)

    def test_a_files_address_with_any_letter_encoded_is_no_files(self):
        """The address /static/fonts%2fjost-latin.woff2 was once answered with that font: the server decodes the address
        before the route reads it. Every file's address is plain letters, so one with anything encoded in it, the slash
        or a letter, is a 404."""
        client = TestClient(create_app(make_config()), follow_redirects=False)
        for name in look.STATIC_FILES:
            kind, _slash, file = name.partition("/")
            for address in (f"/static/{kind}%2f{file}", f"/static/{kind}%2F{file}", f"/static%2f{name}",
                            f"/static/%{ord(kind[0]):02x}{kind[1:]}/{file}",
                            f"/static/{kind}/%{ord(file[0]):02X}{file[1:]}"):
                with self.subTest(address=address):
                    self.assertEqual(client.get(address).status_code, 404)
            self.assertEqual(client.get(f"/static/{name}").status_code, 200)          # the plain address still serves

    def test_a_service_on_ones_own_computer_serves_them_only_to_its_own_name(self):
        app = create_app(make_config(), local=LocalMode(hosts=local.HOSTS, stop=lambda: None, port=8126))
        client = TestClient(app, base_url="http://127.0.0.1:8126")
        self.assertEqual(client.get("/static/brand/chronicle-icon.svg").status_code, 200)
        refused = client.get("/static/brand/chronicle-icon.svg", headers={"Host": "evil.example:8126"})
        self.assertEqual((refused.status_code, refused.content), (403, b""))

    def test_the_check_of_the_tree_knows_a_font_by_its_first_bytes(self):
        spec = importlib.util.spec_from_file_location("check_tree", ROOT / "tools" / "check_tree.py")
        check_tree = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(check_tree)
        for name in look.STATIC_FILES:
            path = f"src/parsica_chronicle/static/{name}"
            self.assertTrue(check_tree.allowed(path), path)
            self.assertEqual(check_tree.binary_start(path), b"wOF2" if name.endswith(".woff2") else None)
        self.assertTrue(check_tree.allowed("src/parsica_chronicle/static/fonts/jost-OFL.txt"))
        self.assertFalse(check_tree.allowed("src/parsica_chronicle/static/fonts/notes.txt"))
        self.assertFalse(check_tree.allowed("src/parsica_chronicle/static/page.html"))



class ChecksumTests(unittest.TestCase):
    """The tree check holds every file the package ships under static/ to the SHA-256 that PROVENANCE.md records
    for it. Each test runs the check on a copy of those files and of PROVENANCE.md in a temporary folder."""

    SHIPPED = "src/parsica_chronicle/static"

    def setUp(self):
        spec = importlib.util.spec_from_file_location("check_tree_on_a_copy", ROOT / "tools" / "check_tree.py")
        self.check_tree = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.check_tree)
        self.root = Path(tempfile.mkdtemp(prefix="chronicle-tree-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        shutil.copy(ROOT / "PROVENANCE.md", self.root / "PROVENANCE.md")
        shutil.copytree(look.STATIC_DIR, self.root / self.SHIPPED)
        self.check_tree.ROOT = self.root                    # the copy, and never the tree itself

    def check(self) -> tuple[int, str]:
        said = io.StringIO()
        with redirect_stdout(said):
            code = self.check_tree.main()
        return code, said.getvalue()

    def test_provenance_records_each_shipped_file_with_its_source_and_version(self):
        rows = {}
        for line in (ROOT / "PROVENANCE.md").read_text(encoding="utf-8").split("\n"):
            found = re.match(r"\| `([a-z]+/[^`]+)` \| `([0-9a-f]{64})` \| ([^|]+) \| ([^|]+) \|$", line)
            if found:
                rows[found.group(1)] = found.groups()[1:]
        shipped = sorted(path.relative_to(look.STATIC_DIR).as_posix() for path in look.STATIC_DIR.glob("*/*"))
        self.assertEqual(sorted(rows), shipped)                  # 6 fonts, their 3 licenses, 5 pieces of brand art
        self.assertEqual(len(shipped), 14)
        for name, (digest, source, version) in rows.items():
            with self.subTest(name=name):
                self.assertEqual(digest, hashlib.sha256((look.STATIC_DIR / name).read_bytes()).hexdigest())
                self.assertTrue(source.strip() and version.strip())

    def test_a_checkout_that_changes_line_endings_gives_every_shipped_file_back_as_it_is(self):
        """Git on Windows usually turns a text file's line endings into CR LF as it checks a repository out
        (core.autocrlf). Every file under static/ is held to its checksum, so Git may turn none of them. A
        repository made here of those files and .gitattributes, then cloned with the turning on, gives each one
        back byte for byte."""
        git = shutil.which("git")
        if git is None:
            self.skipTest("git is not on this computer")
        made = Path(tempfile.mkdtemp(prefix="chronicle-git-"))
        self.addCleanup(shutil.rmtree, made, True)
        origin, copy = made / "origin", made / "copy"
        shutil.copytree(look.STATIC_DIR, origin / self.SHIPPED)
        shutil.copy(ROOT / ".gitattributes", origin / ".gitattributes")
        alone = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}   # no one's own settings
        for words in (["init", "-q", str(origin)], ["-C", str(origin), "add", "-A"],
                      ["-C", str(origin), "-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit",
                       "-q", "-m", "the shipped files"],
                      ["clone", "-q", "--config", "core.autocrlf=true", str(origin), str(copy)]):
            subprocess.run([git, *words], capture_output=True, check=True, env=alone)
        for path in sorted(look.STATIC_DIR.glob("*/*")):
            name = path.relative_to(look.STATIC_DIR).as_posix()
            with self.subTest(name=name):
                self.assertEqual((copy / self.SHIPPED / name).read_bytes(), path.read_bytes())

    def test_the_check_passes_the_files_as_shipped(self):
        code, said = self.check()
        self.assertEqual(code, 0, said)

    def test_an_empty_or_changed_file_fails_the_check(self):
        for name, change, why in (("fonts/jost-latin.woff2", b"", "empty"),          # empty, at an approved name
                                  ("fonts/jost-latin.woff2", b"wOF2" + bytes(60), "SHA-256 differs"),  # first bytes alone
                                  ("brand/chronicle-wordmark.svg", None, "SHA-256 differs"),          # one byte changed
                                  ("fonts/jost-OFL.txt", b"", "empty")):
            with self.subTest(name=name, change=change):
                path = self.root / self.SHIPPED / name
                kept = path.read_bytes()
                path.write_bytes(change if change is not None else kept.replace(b"#C9B06C", b"#C9B06D", 1))
                try:
                    code, said = self.check()
                finally:
                    path.write_bytes(kept)
                self.assertEqual(code, 1)
                self.assertRegex(said, rf"{re.escape(self.SHIPPED)}/{re.escape(name)}: [^\n]*{why}")

    def test_a_file_with_no_line_or_a_line_with_no_file_fails_the_check(self):
        extra = self.root / self.SHIPPED / "brand" / "chronicle-extra.svg"
        extra.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>")
        code, said = self.check()
        self.assertEqual(code, 1)
        self.assertIn(f"{self.SHIPPED}/brand/chronicle-extra.svg: no SHA-256 for it in PROVENANCE.md", said)
        extra.unlink()
        (self.root / self.SHIPPED / "brand" / "chronicle-icon.svg").unlink()
        code, said = self.check()
        self.assertEqual(code, 1)
        self.assertIn(f"{self.SHIPPED}/brand/chronicle-icon.svg: in PROVENANCE.md and not in the tree", said)


if __name__ == "__main__":
    unittest.main()
