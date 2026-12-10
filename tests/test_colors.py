"""Subject colors (store layout 25). Eight colors in the watercolor manner of the Parsica site, and gray, which every
subject has until a session colors it, only on the user's own words, with the subject_color tool. Each change is a row
of its own, the newest a subject's color; a page shows it as one of the sheet's own classes, from a fixed list, never
from stored text. Temporary stores only; no network."""

import base64
import re
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import colors, look, render, store as store_module
from parsica_chronicle.app import create_app
from parsica_chronicle.store import SCHEMA_VERSION, Store, StoreError
from parsica_chronicle.tools import HANDLERS, TOOL_SPECS, call_tool, instructions

from helpers import HOST, TOKEN, db_path_of, fail, make_ctx, ok, record_id, rewind

ROOT = Path(__file__).resolve().parent.parent
BASE = f"https://{HOST}"
LOGIN = {"Accept": "text/html", "Authorization": "Basic " + base64.b64encode(f"me:{TOKEN}".encode()).decode()}
EIGHT = ("ochre", "sienna", "rose", "wine", "violet", "ultramarine", "sea", "verdigris")
PLAIN = {"ochre": "yellow", "sienna": "orange", "rose": "pink", "wine": "plum", "violet": "purple",
         "ultramarine": "blue", "sea": "teal", "verdigris": "green"}


def rules() -> dict[str, list[str]]:
    """The sheet's rules, by selector, each a list of its declarations."""
    found: dict[str, list[str]] = {}
    for rule in look.STYLE.replace("\n", "").split("}"):
        if "{" in rule:
            selector, body = rule.rsplit("{", 1)
            found[selector.rsplit("{", 1)[-1].strip()] = body.split(";")
    return found


class ColorCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(surface="code")
        self.store = self.ctx.store
        self.code = re.search(r"Session (s_[a-z0-9]+)",
                              ok(self.ctx, "memory_open", subject="website", model="claude-opus-5-5")).group(1)
        for subject in ("website", "billing"):
            ok(self.ctx, "journal_write", session=self.code, kind="checkpoint", subject=subject,
               text=f"The work on {subject} goes on.")
        self.web = TestClient(create_app(self.ctx.config, self.store), base_url=BASE)

    def say(self, words):
        """The user's next prompt in the session, as the hook keeps it."""
        if self.store.newest_prompt(self.code) is not None:
            self.store.close_turn(self.code, "Done.")
        self.store.record_prompt(self.code, words)

    def color(self, subject, color, quote):
        return ok(self.ctx, "subject_color", session=self.code, subject=subject, color=color, quote=quote)

    def page(self, path="/journal.md"):
        reply = self.web.get(path, headers=LOGIN)
        self.assertEqual(reply.status_code, 200, path)
        return reply.text


class SheetTests(unittest.TestCase):
    def test_the_eight_and_gray_are_in_the_sheet_each_a_wash(self):
        """The eight, each with the plain color a user may say, and gray, each a class of the sheet with its words'
        light value and its pigment's body. They share one wash: two soft layers laid a little apart, a rim that
        pools, an edge not quite even."""
        self.assertEqual(colors.COLORS, EIGHT)
        self.assertEqual({name: plain for name, (plain, _ink, _body) in colors.PALETTE.items()}, PLAIN)
        self.assertEqual(colors.CHOICES, EIGHT + ("gray",))
        found = rules()
        for name in colors.CHOICES:
            with self.subTest(color=name):
                self.assertRegex(";".join(found[f".c-{name}"]), r"^--ink:#[0-9a-f]{6};--body:\d{1,3},\d{1,3},\d{1,3}$")
        wash = ";".join(found[",".join(f".c-{name}" for name in colors.CHOICES)])
        self.assertEqual(wash.count("radial-gradient("), 2)
        self.assertIn("box-shadow:inset", wash)
        self.assertRegex(wash, r"border-radius:(\d+px ){3}\d+px/(\d+px ){3}\d+px")
        self.assertIn("color:var(--ink)", wash)

    def test_each_colors_words_read_on_its_own_wash(self):
        """The words are in each color's light value. Where its wash is strongest, both layers at their fullest over
        the page's ground, the words still read: a contrast of 4.5 or more, as plain text asks."""
        def luminance(rgb):
            def one(c):
                c = c / 255
                return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            r, g, b = (one(c) for c in rgb)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b
        ground = (4, 6, 11)                                                  # --void
        for name, (_plain, ink, body) in {**colors.PALETTE, "gray": colors.GRAY_VALUES}.items():
            with self.subTest(color=name):
                pigment = tuple(int(v) for v in body.split(","))
                under = tuple(g * (1 - .30) + p * .30 for g, p in zip(ground, pigment))
                under = tuple(u * (1 - .26) + p * .26 for u, p in zip(under, pigment))
                words = tuple(int(ink[i:i + 2], 16) for i in (1, 3, 5))
                self.assertGreaterEqual((luminance(words) + .05) / (luminance(under) + .05), 4.5)
        wash = ";".join(rules()[",".join(f".c-{name}" for name in colors.CHOICES)])
        self.assertIn("rgba(var(--body),.3)", wash)                         # the strengths that sum holds
        self.assertIn("rgba(var(--body),.26)", wash)

    def test_the_subject_a_page_is_on_keeps_its_gold_with_a_ring_on_every_color(self):
        found = rules()
        ring = ",".join(f".chip.here.c-{name}" for name in colors.CHOICES)
        self.assertEqual(found[ring], ["outline:2px solid var(--gold)", "outline-offset:2px"])
        self.assertIn("border-color:var(--gold)", found[".chip.here"])

    def test_a_chip_holding_a_long_word_wraps_as_a_plain_link_does(self):
        """A project name over 20 letters in a colored chip inside a table wrapped far narrower than main's plain link,
        as the chip's room at its sides took half a narrow column. At 390 wide the entry's pin log showed the 60-letter
        name 2 letters a line, 30 lines, where main's link took 9 (measured in Chromium). In a table such a chip now
        lays out inline, in the table's own type, with no room at its sides, so its letters wrap across the whole cell
        as the link's did: at five widths no table shows the name in more lines than main. Its wash follows the lines.
        The server marks only a word that long (class long; test_look holds the mark inside the chip), and every other
        chip keeps its own box, type and room.

        The same outside a table, where the server marks a project's name on an entry's page and in search. There the
        chip took 3 lines at 320 wide where the plain link took 2. The one rule now reads a chip holding a marked word
        wherever it stands, so the name is laid out there as it is in a table."""
        found = rules()
        self.assertEqual(found[".subject:has(.long)"], ["display:inline", "font:inherit", "padding:1px 0"])
        self.assertNotIn("td .subject:has(.long)", found)                   # one rule, not one for each place
        self.assertEqual([selector for selector in found if ":has(.long)" in selector], [".subject:has(.long)"])
        self.assertIn("display:inline-block", found[".subject"])
        self.assertIn("padding:1px 12px", found[".subject"])
        self.assertIn("font:15px/1.5 var(--mono)", found[".subject"])

    def test_the_six_alphabetical_tints_are_gone(self):
        self.assertFalse(hasattr(render, "_subject_tints"))
        for n in range(6):
            self.assertNotIn(f".s{n}{{", look.STYLE)


class PageTests(ColorCase):
    def test_a_page_shows_a_stored_color_as_its_class_wherever_the_subject_shows(self):
        """The journal page's subject row and its entries, the board page's cards, and the store's links to a
        project: the same color everywhere."""
        self.say("Color website green.")
        self.color("website", "verdigris", "Color website green")
        self.say("Track the deploy on the board.")
        text, error = call_tool("board_write", {"session": self.code, "quote": "Track the deploy on the board",
                                                "type": "task", "name": "Move the deploys", "subject": "website"},
                                self.ctx)
        self.assertFalse(error, text)
        journal = self.page()
        self.assertRegex(journal, r'<a class="chip c-verdigris" href="[^"]*subject=website[^"]*">website<span')
        self.assertRegex(journal, r'<a class="subject c-verdigris" href="[^"]*subject=website[^"]*">website</a>')
        self.assertRegex(self.page("/journal.md?subject=website"), r'<a class="chip c-verdigris here" href=')
        self.assertRegex(self.page("/"), r'<a class="subject c-verdigris" href="[^"]*subject=website[^"]*">website</a>')
        store = self.page("/store")
        self.assertRegex(store, r'<a class="subject c-verdigris" href="[^"]*/store/project\?name=website">website</a>')
        self.assertRegex(self.page("/store/project?name=website"), r"<h1>")

    def test_a_subject_with_no_row_is_gray(self):
        self.assertEqual(self.store.subject_colors(), {})
        journal = self.page()
        self.assertRegex(journal, r'<a class="chip c-gray" href="[^"]*subject=billing[^"]*">billing<span')
        self.assertRegex(journal, r'<a class="subject c-gray" href="[^"]*subject=billing[^"]*">billing</a>')
        self.assertRegex(self.page("/store"), r'<a class="subject c-gray" href="[^"]*name=billing">billing</a>')

    def test_a_stored_name_outside_the_list_shows_gray_and_never_reaches_the_page(self):
        """A row put in by hand, or by a later build with a color this one does not know, shows gray: a page takes a
        color only from the sheet's fixed list."""
        with closing(sqlite3.connect(db_path_of(self.ctx))) as conn, conn:
            conn.executemany("INSERT INTO subject_colors (subject, color, at, quote) VALUES (?, ?, ?, ?)",
                             [("website", "magenta", "2026-12-02T00:00:00Z", "q"),
                              ("billing", 'ochre" onmouseover="alert(1)', "2026-12-02T00:00:00Z", "q")])
        self.assertEqual(self.store.subject_colors()["website"], "magenta")
        for path in ("/journal.md", "/store"):
            page = self.page(path)
            self.assertNotIn("magenta", page)
            self.assertNotIn("onmouseover", page)
            self.assertRegex(page, r'class="(chip|subject) c-gray"[^>]*>website')
            self.assertRegex(page, r'class="(chip|subject) c-gray"[^>]*>billing')

    def test_the_hint_is_under_the_subject_row(self):
        journal = self.page()
        self.assertIn('</nav>\n<p class="hint">To color a subject, ask your session.</p>\n<nav class="chips seats">',
                      journal)

    def test_the_pages_policy_is_unchanged_and_they_run_nothing(self):
        """Colors come as the sheet's own classes: the policy lets in that one sheet and nothing else, as before,
        and no page carries a style or a script of its own."""
        self.say("Color website ochre.")
        self.color("website", "ochre", "Color website ochre")
        for path in ("/journal.md", "/", "/store"):
            reply = self.web.get(path, headers=LOGIN)
            self.assertRegex(reply.headers["Content-Security-Policy"],
                             r"^default-src 'none'; style-src 'sha256-[A-Za-z0-9+/]+=*'; font-src 'self'; "
                             r"img-src 'self'; base-uri 'none'; form-action [^;]+; frame-ancestors 'none'$")
            self.assertIn(look.STYLE_SRC, reply.headers["Content-Security-Policy"])
            self.assertNotIn(" style=", reply.text)
            self.assertNotIn("<script", reply.text)

    def test_the_store_viewer_colors_a_project_wherever_it_names_one(self):
        """The pinned list, the pin log, an entry's page and its pins, a tag's page, search's hits and, when search
        finds nothing, its nearest projects each name a project as a link in its subject's color. No test held them
        before this one."""
        record = record_id(ok(self.ctx, "memory_record", session=self.code, kind="fact", source="stated",
                              subject="website", tags=["deploy"], text="Deploys run at 03:00 UTC on the new host."))
        self.say("Pin it.")
        self.assertIn("is pinned for project website",
                      ok(self.ctx, "memory_pin", session=self.code, id=record, quote="Pin it", project="website"))
        self.say("Color website green.")
        self.color("website", "verdigris", "Color website green")
        link = r'<a class="subject c-verdigris" href="[^"]*/store/project\?name=website">website</a>'
        pins = self.page("/store/pins")
        pinned, log = pins.split("<h2>Pinned now</h2>", 1)[1].split('<h2 id="log">The pin log</h2>', 1)
        self.assertRegex(pinned, link)                                      # the pinned list's project
        self.assertRegex(log, r"pinned for " + link)                        # the pin log's what
        entry = self.page(f"/store/entry/{record}")
        self.assertRegex(entry, r"<dt>project</dt><dd>" + link)            # the entry's project
        self.assertRegex(entry.split("<h2>Pins</h2>", 1)[1], r"pinned for " + link)
        self.assertRegex(self.page("/store/tag?name=deploy"), link)
        self.assertRegex(self.page("/store/search?q=deploys%20host"), r" in " + link + ", ")
        nothing = self.page("/store/search?q=zebracrossing")             # no hits: the nearest projects
        self.assertIn("<p>No hits.</p>", nothing)
        self.assertRegex(nothing.split("<p>Nearest projects: ", 1)[1].split("</p>", 1)[0], link + r" \(\d+\)")
        self.assertNotRegex(pins + entry, r'class="subject c-gray"[^>]*>website<')

    def test_an_entry_that_is_not_there_reads_no_colors(self):
        """The entry page reads the subjects' colors only once it knows the entry is there: an address that names
        nothing is a 404 and reads nothing more."""
        with mock.patch.object(Store, "subject_colors", side_effect=AssertionError("the colors were read")):
            reply = self.web.get("/store/entry/r_0000000000", headers=LOGIN)
        self.assertEqual(reply.status_code, 404)
        self.assertEqual(reply.text, "No such entry in the store.\n")

    def test_a_request_a_page_refuses_reads_no_colors(self):
        """The pins page, a tag's page and the search page read the subjects' colors only after every check of the
        request, as the entry page does, so a request a page refuses reads nothing more. The colors were read first,
        before the checks."""
        refused = ("/store/pins?project=a%20b", "/store/pins?kind=nothing", "/store/pins?what=nothing",
                   "/store/pins?session=" + "x" * 201, "/store/pins?model=" + "x" * 201, "/store/pins?surface=a%09b",
                   "/store/pins?since=yesterday", "/store/pins?page=0",
                   "/store/tag", "/store/tag?name=" + "x" * 500, "/store/tag?name=a%0Ab",
                   "/store/tag?name=deploy&page=0",
                   "/store/search?q=" + "x" * 501, "/store/search?q=deploy&project=a%20b",
                   "/store/search?q=deploy&kind=nothing", "/store/search?q=deploy&journal=maybe",
                   "/store/search?q=deploy&turns=maybe", "/store/search?q=deploy&dormant=maybe",
                   "/store/search?q=deploy&pinned=maybe", "/store/search?q=deploy&limit=0")
        with mock.patch.object(Store, "subject_colors", side_effect=AssertionError("the colors were read")):
            for path in refused:
                with self.subTest(path=path[:60]):
                    reply = self.web.get(path, headers=LOGIN)
                    self.assertEqual(reply.status_code, 400)
                    self.assertNotIn("<html", reply.text)

    def test_the_search_page_with_no_words_reads_no_colors(self):
        """The form alone shows no project, so it reads no colors; a search does, hits or none."""
        with mock.patch.object(Store, "subject_colors", side_effect=AssertionError("the colors were read")):
            reply = self.web.get("/store/search", headers=LOGIN)
        self.assertEqual(reply.status_code, 200)
        self.assertIn("Search ranks entries as memory_search does", reply.text)
        for path in ("/store/search?q=deploys%20host", "/store/search?q=zebracrossing", "/store/pins",
                     "/store/tag?name=deploy"):
            with mock.patch.object(Store, "subject_colors", return_value={}) as read:
                self.assertEqual(self.web.get(path, headers=LOGIN).status_code, 200, path)
            self.assertEqual(read.call_count, 1, path)                      # once a page, and only once


class ToolTests(ColorCase):
    def test_the_newest_row_wins_gray_goes_back_and_every_change_is_kept(self):
        self.say("Color website yellow.")
        first = self.color("website", "ochre", "Color website yellow")
        self.assertIn("website is ochre (yellow) on the pages now, where it was gray", first)
        self.say("Make website green instead.")
        self.color("website", "verdigris", "Make website green instead")
        self.assertEqual(self.store.subject_colors(), {"website": "verdigris"})
        self.assertIn('class="chip c-verdigris"', self.page())
        self.say("Make website gray again.")
        back = self.color("website", "gray", "Make website gray again")
        self.assertIn("website is gray again on the pages, where it was verdigris (green)", back)
        self.assertRegex(self.page(), r'<a class="chip c-gray" href="[^"]*subject=website')
        self.assertIn("is gray already; nothing was changed", self.color("website", "gray", "Make website gray again"))
        kept = self.store.subject_color_changes("website")
        self.assertEqual([(row["color"], row["quote"], row["session"], row["surface"], row["model"]) for row in kept],
                         [("gray", "Make website gray again", self.code, "code", "claude-opus-5-5"),
                          ("verdigris", "Make website green instead", self.code, "code", "claude-opus-5-5"),
                          ("ochre", "Color website yellow", self.code, "code", "claude-opus-5-5")])
        self.assertEqual([row["quote_found"] for row in kept], [1, 1, 1])

    def test_the_tool_refuses_an_unknown_color_a_call_with_no_quote_and_a_secret(self):
        reply = fail(self.ctx, "subject_color", session=self.code, subject="website", color="magenta",
                     quote="Color website magenta")
        self.assertIn("color is one of ochre (yellow), sienna (orange), rose (pink), wine (plum), violet (purple), "
                      "ultramarine (blue), sea (teal), verdigris (green), or gray; magenta is not one, so nothing was "
                      "changed", reply)
        self.assertIn("quote is required: the user's own words that ask for this color",
                      fail(self.ctx, "subject_color", session=self.code, subject="website", color="ochre"))
        secret = "pass" + "word=" + "Tr0ub4dor9x"                           # made up, assembled from parts
        self.assertIn("refused: the quote field contains what looks like a password assignment",
                      fail(self.ctx, "subject_color", session=self.code, subject="website", color="ochre",
                           quote=secret))
        self.assertIn("refused: the subject field contains what looks like a password assignment",
                      fail(self.ctx, "subject_color", session=self.code, subject=secret, color="ochre",
                           quote="Color it ochre"))
        self.assertIn("subject is required", fail(self.ctx, "subject_color", session=self.code, color="ochre",
                                                  quote="Color it ochre"))
        with closing(sqlite3.connect(db_path_of(self.ctx))) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM subject_colors").fetchone()[0], 0)

    def kept(self, subject="website"):
        return [(row["color"], row["quote"], row["quote_found"]) for row in self.store.subject_color_changes(subject)]

    def test_the_reply_says_the_users_words_back_and_where_they_were_found(self):
        """The reply's last line repeats the words kept with the change and says how they were checked; found in the
        session's own prompts, they are kept as found."""
        self.say("Color website green, please.")
        reply = self.color("website", "verdigris", "Color website green")
        self.assertIn('\nThe user\'s words, kept with the change: "Color website green" (found in this session\'s '
                      "own prompts).", reply)
        self.assertEqual(self.kept(), [("verdigris", "Color website green", 1)])

    def test_words_the_user_never_wrote_are_kept_as_not_found_and_said_so(self):
        """Words the session's own prompts do not hold change the color, as board_write's do, and are kept with
        quote_found 0; the reply says they were not found."""
        self.say("Color website green.")
        reply = self.color("website", "ochre", "Make website yellow")
        self.assertIn("website is ochre (yellow) on the pages now, where it was gray", reply)
        self.assertIn('\nThe user\'s words, kept with the change: "Make website yellow" (not found in this '
                      "session's own prompts).", reply)
        self.assertEqual(self.kept(), [("ochre", "Make website yellow", 0)])

    def test_a_session_that_keeps_no_prompts_says_so_and_keeps_no_finding(self):
        """A session with no prompts to check the words against changes the color too, and the words are kept with
        quote_found empty, neither found nor not found; the reply says why."""
        self.assertIsNone(self.store.newest_prompt(self.code))
        reply = self.color("website", "sea", "Color website teal")
        self.assertIn('\nThe user\'s words, kept with the change: "Color website teal" (this session keeps no '
                      "prompts to check it against).", reply)
        self.assertEqual(self.kept(), [("sea", "Color website teal", None)])

    def test_a_subject_and_a_color_in_any_case_are_kept_in_lower_case(self):
        """The journal page names a subject in lower case, as every subject is kept: a subject or a color given with
        capitals is the same one."""
        self.say("Color Website green.")
        reply = self.color("Website", "Verdigris", "Color Website green")
        self.assertIn("website is verdigris (green) on the pages now, where it was gray", reply)
        self.assertEqual(self.store.subject_colors(), {"website": "verdigris"})
        self.assertRegex(self.page(), r'<a class="chip c-verdigris" href="[^"]*subject=website[^"]*">website<span')
        self.assertIn("website is verdigris (green) already; nothing was changed",
                      self.color("WEBSITE", "verdigris", "Color Website green"))

    def test_a_secret_given_as_the_color_is_refused_and_never_said_back(self):
        """The color passes the credential gate, as every other argument does: a secret-shaped color is refused
        before the list of colors is looked at, so the refusal never says it back, as the list's own refusal would
        ("... is not one"). One too long for a color is refused by its length, and never said back either. Both
        are made up, assembled from parts."""
        secret = "pass" + "word=" + "Tr0ub4dor9x"
        reply = fail(self.ctx, "subject_color", session=self.code, subject="website", color=secret,
                     quote="Color website ochre")
        self.assertIn("refused: the color field contains what looks like a password assignment; nothing was "
                      "written", reply)
        self.assertNotIn("tr0ub4dor9x", reply.lower())
        long_one = "sk-" + "ant-" + "api03-" + "Zq7Lp2Xv9Kd4Tr8Wm1Yc6Bn3"
        reply = fail(self.ctx, "subject_color", session=self.code, subject="website", color=long_one,
                     quote="Color website ochre")
        self.assertIn(f"color is {len(long_one)} characters; the limit is 30", reply)
        self.assertNotIn("zq7lp2xv9kd4", reply.lower())
        with closing(sqlite3.connect(db_path_of(self.ctx))) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM subject_colors").fetchone()[0], 0)
            kept = "\n".join(conn.iterdump()).lower()
        self.assertNotIn("tr0ub4dor9x", kept)
        self.assertNotIn("zq7lp2xv9kd4", kept)

    def test_the_tools_schema_offers_the_eight_and_gray_and_nothing_else(self):
        [spec] = [spec for spec in TOOL_SPECS if spec["name"] == "subject_color"]
        self.assertEqual(spec["inputSchema"]["properties"]["color"]["enum"], list(colors.CHOICES))
        self.assertEqual(spec["inputSchema"]["required"], ["subject", "color", "quote"])

    def test_the_store_keeps_only_the_eight_and_gray(self):
        with self.assertRaises(StoreError):
            self.store.set_subject_color("website", "magenta", {"quote": "q"})
        self.assertEqual(self.store.subject_colors(), {})

    def test_a_stored_name_outside_the_list_is_gray_in_the_reply_too(self):
        """A row put in by hand, or by a later build with a color this one does not know, shows gray on the pages
        (PageTests). The reply to a change from it says gray too, for a color or for gray: it never says the stored name
        back, and a change that was kept is never answered with an error."""
        with closing(sqlite3.connect(db_path_of(self.ctx))) as conn, conn:
            conn.executemany("INSERT INTO subject_colors (subject, color, at, quote) VALUES (?, ?, ?, ?)",
                             [("website", "magenta", "2026-12-02T00:00:00Z", "q"),
                              ("billing", "magenta", "2026-12-02T00:00:00Z", "q")])
        self.say("Color website yellow.")
        colored = self.color("website", "ochre", "Color website yellow")
        self.assertIn("website is ochre (yellow) on the pages now, where it was gray", colored)
        self.say("Make billing gray.")
        back = self.color("billing", "gray", "Make billing gray")
        self.assertIn("billing is gray again on the pages, where it was gray", back)
        self.assertNotIn("magenta", colored + back)
        self.assertEqual(self.store.subject_colors(), {"website": "ochre", "billing": "gray"})

    def test_no_other_tools_reply_changes(self):
        """Colors are for the pages alone: the journal's own reply reads the same before and after a color."""
        before = ok(self.ctx, "journal_read", session=self.code)
        self.say("Color website ochre.")
        self.color("website", "ochre", "Color website ochre")
        after = ok(self.ctx, "journal_read", session=self.code)
        self.assertEqual(re.sub(r"\d+ (s|min|h) ago|just now", "", before),
                         re.sub(r"\d+ (s|min|h) ago|just now", "", after))
        self.assertNotIn("ochre", after)

    def test_every_list_of_the_tools_names_the_new_one(self):
        self.assertIn("subject_color", [spec["name"] for spec in TOOL_SPECS])
        self.assertIs(HANDLERS["subject_color"], __import__("parsica_chronicle.tools", fromlist=["x"]).subject_color)
        for background in (False, True):
            self.assertIn("subject_color", instructions(background))
        readme = (ROOT / "docs" / "features-details.md").read_text(encoding="utf-8")
        table = readme.split("## The eleven tools", 1)[1].split("\n\n", 2)[1]
        self.assertEqual(re.findall(r"^\| `([a-z_]+)` \|", table, re.M), [spec["name"] for spec in TOOL_SPECS])


class UnheldLineTests(ColorCase):
    """Three lines no test held: a run that planted a break in each found none of them held. Each test goes red against
    its own break."""

    def test_a_subject_never_colored_is_gray_already_and_asking_for_gray_writes_nothing(self):
        # The store gives gray as the color before when a subject has no row.
        self.say("Make billing gray.")
        reply = self.color("billing", "gray", "Make billing gray")
        self.assertIn("billing is gray already; nothing was changed", reply)
        self.assertEqual(self.store.subject_color_changes("billing"), [])
        self.assertEqual(self.store.set_subject_color("taxes", "ochre", {"quote": "Color taxes yellow"}),
                         ("gray", "ochre"))

    def test_the_store_itself_refuses_a_color_with_no_subject(self):
        # The tool refuses first, so only a call to the store reaches the store's own guard.
        with self.assertRaisesRegex(StoreError, "a color needs the subject it colors"):
            self.store.set_subject_color("", "ochre", {"quote": "Color it yellow"})
        with closing(sqlite3.connect(db_path_of(self.ctx))) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM subject_colors").fetchone()[0], 0)

    def test_how_the_model_is_known_is_kept_only_with_a_model(self):
        # The tool never sends one without the other, so only a call to the store can.
        self.store.set_subject_color("website", "sea", {"quote": "Color website teal", "model_from": "write"})
        self.store.set_subject_color("billing", "sea", {"quote": "Color billing teal", "model": "some-model",
                                                        "model_from": "write"})
        self.assertEqual([(row["model"], row["model_from"]) for row in self.store.subject_color_changes("website")],
                         [(None, None)])
        self.assertEqual([(row["model"], row["model_from"]) for row in self.store.subject_color_changes("billing")],
                         [("some-model", "write")])


class DocsTests(unittest.TestCase):
    def test_the_readme_and_the_document_name_the_colors_and_how_to_ask(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn('"Color website green."', readme)
        features = (ROOT / "docs" / "features-details.md").read_text(encoding="utf-8")
        section = features.split("## Subject colors", 1)[1].split("\n## ", 1)[0]
        for name, plain in PLAIN.items():
            self.assertIn(f"| `{name}` | {plain} |", section)
        self.assertIn("| `gray` | gray", section)
        for words in ("Nothing is lost.", "No picker on the page.", "Store layout 25."):
            self.assertIn(words, section)


class LayoutTests(unittest.TestCase):
    def test_a_layout_24_store_moves_to_25_keeping_every_row_and_every_subject_gray(self):
        ctx = make_ctx(surface="code")
        code = re.search(r"Session (s_[a-z0-9]+)", ok(ctx, "memory_open", subject="website")).group(1)
        record_id(ok(ctx, "memory_record", session=code, kind="fact", source="stated", text="Deploys run at 03:00."))
        ok(ctx, "journal_write", session=code, kind="note", text="Check the deploy.", **{"for": "all"})
        path = db_path_of(ctx)
        rewind(path, 24)                                   # main's layout 24, exactly: no subject_colors
        with closing(sqlite3.connect(path)) as conn:
            tables = [name for (name,) in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            self.assertNotIn("subject_colors", tables)
            before = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in tables
                      if not name.endswith(("_data", "_idx", "_docsize", "_config", "_content")) and name != "meta"}
            meta = conn.execute("SELECT * FROM meta WHERE key != 'schema_version' ORDER BY key").fetchall()
        moved = Store(path)
        self.assertEqual((moved.meta_get("schema_version"), SCHEMA_VERSION), ("26", 26))
        with closing(sqlite3.connect(path)) as conn:
            after = {name: conn.execute(f'SELECT * FROM "{name}"').fetchall() for name in before}
            self.assertEqual(conn.execute("SELECT * FROM meta WHERE key != 'schema_version' ORDER BY key").fetchall(),
                             meta)
            self.assertEqual(conn.execute("SELECT count(*) FROM subject_colors").fetchone()[0], 0)
        self.assertEqual(after, before)                    # every row of every table kept, the layout line aside
        self.assertTrue(any(before.values()))
        self.assertEqual(moved.subject_colors(), {})

    def test_a_subjects_color_is_looked_up_by_its_own_index(self):
        """The newest row of a subject is its color: the table has an index on subject and change, so that look, made
        for every page, reads the subject's own rows only."""
        path = db_path_of(make_ctx())
        with closing(sqlite3.connect(path)) as conn:
            [(table,)] = conn.execute("SELECT tbl_name FROM sqlite_master WHERE type = 'index' "
                                      "AND name = 'subject_colors_subject'").fetchall()
            columns = [row[2] for row in conn.execute("PRAGMA index_info('subject_colors_subject')")]
            plan = " ".join(str(row[-1]) for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT color FROM subject_colors WHERE subject = ? ORDER BY cid DESC LIMIT 1",
                ("website",)))
        self.assertEqual((table, columns), ("subject_colors", ["subject", "cid"]))
        self.assertIn("USING INDEX subject_colors_subject", plan)

    def test_an_older_build_refuses_the_moved_store_as_it_stands(self):
        path = db_path_of(make_ctx())
        with closing(sqlite3.connect(path)) as conn:
            before = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        with mock.patch.object(store_module, "SCHEMA_VERSION", 24):            # a build that knows layout 24
            with self.assertRaises(StoreError) as refused:
                Store(path)
        self.assertIn(f"the database is schema version {SCHEMA_VERSION} and this build knows version 24; refusing to "
                      "open it", str(refused.exception))
        with closing(sqlite3.connect(path)) as conn:
            self.assertEqual(conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall(), before)


if __name__ == "__main__":
    unittest.main()
