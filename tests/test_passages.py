"""Passages (store layout 12). A record or journal entry over 1,500 characters is cut into passages of about 1,000 at
paragraph, line, sentence or word breaks; the store keeps each one's exact span of the entry's text with the entry's id
and the version of the rules. With the ranker's passages switch on (off by default), a long entry scores by its best
passage and comes back with that passage's span, which memory_search and the store viewer show.

Stores are temporary folders only.
"""

import math
import re
import tempfile
import unittest
from collections import Counter
from unittest import mock

from parsica_chronicle import passages, render, viewer
from parsica_chronicle.engine import Filters, words
from parsica_chronicle.engine.ranker import RankerEngine
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import SCHEMA_VERSION, Store
from parsica_chronicle.tools import ToolContext

from helpers import make_ctx, ok, open_session, rewind

ALL = Filters()
BASE = "https://chronicle.example.com"
FILLER = ("The nightly backup ran at two and copied the store to the bucket. The worker queue stayed short all week. "
          "Nothing in the logs asked for a person. ")


def new_store() -> Store:
    return Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")


def rec(store: Store, text: str, **fields) -> str:
    fields.setdefault("kind", "fact")
    fields.setdefault("source", "stated")
    return store.insert_record(text=text, text_norm=normalize(text), **fields)


def filler(length: int) -> str:
    """Plain sentences, about *length* characters of them, none of the words the tests search for."""
    return (FILLER * (length // len(FILLER) + 1))[:length].rsplit(" ", 1)[0] + "."


def long_text(*middles: str, each: int = 900) -> str:
    """Paragraphs of filler, each opening with its number, with *middles* placed one to a paragraph, so each lands in
    its own passage."""
    return "\n\n".join(f"Part {i}. " + filler(each - 8) + (" " + m if m else "") for i, m in enumerate(middles, 1))


def all_records(store: Store) -> list[dict]:
    with store.connect() as conn:
        return [dict(r) for r in conn.execute("SELECT text, gist, keywords, search_queries FROM records")]


class CutTests(unittest.TestCase):
    def test_an_entry_of_1500_characters_or_fewer_is_not_cut(self):
        self.assertEqual(passages.cut(""), [])
        self.assertEqual(passages.cut("x " * 750), [])                 # 1,500 exactly
        self.assertEqual(len(passages.cut("x " * 750 + "y")), 2)       # 1,501
        self.assertEqual((passages.OVER, passages.TARGET, passages.REACH), (1500, 1000, 250))
        self.assertEqual(passages.VERSION, "passages-1")

    def test_how_many_passages(self):
        for length, count in ((1500, 0), (1501, 2), (2499, 2), (2500, 3), (3499, 3), (3500, 4), (10_000, 10)):
            with self.subTest(length=length):
                self.assertEqual(passages.count_for(length), count)

    def test_the_spans_cover_the_text_exactly_and_each_is_about_a_thousand(self):
        texts = [filler(1700), filler(2600), filler(9000), long_text("a", "b", "c", "d"),
                 "\n".join(filler(150) for _ in range(30)), "a" * 4000]
        for text in texts:
            spans = passages.cut(text)
            with self.subTest(length=len(text)):
                self.assertEqual(spans[0][0], 0)
                self.assertEqual(spans[-1][1], len(text))
                self.assertEqual([s[1] for s in spans[:-1]], [s[0] for s in spans[1:]])
                self.assertEqual(len(spans), passages.count_for(len(text)))
                for start, end in spans:
                    self.assertTrue(500 <= end - start <= 1500, (start, end))

    def test_a_cut_falls_after_the_spaces_so_a_passage_starts_at_a_word_and_no_word_is_split(self):
        for text in (filler(5000), long_text("x", "y", "z"), "\n".join(filler(200) for _ in range(20))):
            spans = passages.cut(text)
            for start, _end in spans[1:]:
                self.assertFalse(text[start].isspace())
                self.assertTrue(text[start - 1].isspace())
            self.assertEqual(words.terms(text), [t for start, end in spans for t in words.terms(text[start:end])])

    def test_a_paragraph_end_beats_a_line_end_beats_a_sentence_end_beats_a_space(self):
        sentence = "One short sentence here. "
        # Each text is 2,000 characters, so one cut, ideally at 1,000; every break sits within reach of it.
        para = ("w " * 400) + "end of a paragraph.\n\n" + ("w " * 100) + "a line ends\n" + ("w " * 400)
        self.assertEqual(passages.kind_at(para, passages.cut(para)[1][0]), "paragraph")
        line = ("w " * 400) + "a line ends here\n" + ("w " * 80) + sentence + ("w " * 400)
        self.assertEqual(passages.kind_at(line, passages.cut(line)[1][0]), "line")
        sent = ("w " * 450) + sentence + ("w " * 450)
        self.assertEqual(passages.kind_at(sent, passages.cut(sent)[1][0]), "sentence")
        plain = "w " * 1000
        self.assertEqual(passages.kind_at(plain, passages.cut(plain)[1][0]), "word")
        self.assertEqual(passages.cut(plain), [(0, 1000), (1000, 2000)])

    def test_of_two_breaks_of_the_same_kind_the_nearer_one_wins(self):
        text = ("w " * 380) + "first.\n\n" + ("w " * 60) + "second.\n\n" + ("w " * 500)
        near, far = text.index("first.\n\n") + 8, text.index("second.\n\n") + 9
        spans = passages.cut(text)
        expected = min((near, far), key=lambda at: abs(at - round(len(text) / 2)))
        self.assertEqual(spans[1][0], expected)

    def test_a_break_out_of_reach_does_not_count_and_a_run_with_no_break_is_cut_where_an_even_share_falls(self):
        text = "a" * 1990 + "\n\nb"                      # the only break is far past the even share
        self.assertEqual(passages.cut(text), [(0, 996), (996, 1993)])
        self.assertEqual(passages.kind_at(text, 996), "none")
        self.assertEqual(passages.cut("a" * 4000), [(0, 1000), (1000, 2000), (2000, 3000), (3000, 4000)])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.store = new_store()

    def test_a_long_record_and_a_long_journal_entry_are_cut_when_written_and_a_short_one_is_not(self):
        long_record = rec(self.store, filler(2600))
        entry, _ = self.store.insert_journal(kind="handoff", text=long_text("one", "two", "three", "four"))
        short = rec(self.store, "A short record.")
        cut = self.store.passages_of([long_record, entry, short, "r_0000000000"])
        self.assertEqual(set(cut), {long_record, entry})
        for entry_id, text in ((long_record, self.store.get_record(long_record)["text"]),
                               (entry, self.store.get_journal(entry)["text"])):
            self.assertEqual([(s, e) for _n, s, e in cut[entry_id]], passages.cut(text))
            self.assertEqual([n for n, _s, _e in cut[entry_id]], list(range(1, len(cut[entry_id]) + 1)))

    def test_a_page_snapshot_is_cut_too(self):
        sid = self.store.mint_session("code")["id"]
        snapshot = self.store.insert_record(kind="reference", text=filler(3000), text_norm=f"page:{sid}:x",
                                            source="inferred", tags=["page", sid], session=sid, surface="code",
                                            system="page")       # a page snapshot, as layouts before 15 wrote them
        self.assertEqual(len(self.store.passages_of([snapshot])[snapshot]), 3)

    def test_the_overview_counts_them(self):
        rec(self.store, filler(2600))
        self.store.insert_journal(kind="note", text=filler(1700))
        rec(self.store, "A short one.")
        self.assertEqual(self.store.overview()["passages"], {"entries": 2, "passages": 5})
        self.assertEqual(self.store.passage_counts(), {"entries": 2, "passages": 5})

    def test_a_layout_11_store_is_cut_when_it_opens_and_nothing_else_changes(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(path)
        long_record = rec(store, filler(2600))
        entry, _ = store.insert_journal(kind="checkpoint", text=filler(4100))
        short = rec(store, "A short record.")
        rewind(path, 11)
        with store.connect() as conn:
            before = {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("records", "journal")}
        upgraded = Store(path)
        self.assertEqual(upgraded.meta_get("schema_version"), str(SCHEMA_VERSION))
        self.assertEqual(SCHEMA_VERSION, 26)
        with upgraded.connect() as conn:
            after = {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("records", "journal")}
            rows = conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
        self.assertEqual([[tuple(r) for r in before[t]] for t in before], [[tuple(r) for r in after[t]] for t in after])
        cut = upgraded.passages_of([long_record, entry, short])
        self.assertEqual({k: len(v) for k, v in cut.items()}, {long_record: 3, entry: 4})
        self.assertEqual(rows, 7)
        Store(path)                                                       # opening again cuts nothing twice
        with upgraded.connect() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM passages").fetchone()[0], 7)

    def test_new_rules_cut_every_long_entry_again_and_the_old_passages_stay(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(path)
        long_record = rec(store, filler(2600))
        with mock.patch.object(passages, "VERSION", "passages-2"), mock.patch.object(passages, "TARGET", 600):
            again = Store(path)
            self.assertEqual(len(again.passages_of([long_record])[long_record]), 4)
            self.assertEqual(again.passage_counts(), {"entries": 1, "passages": 4})
        with store.connect() as conn:
            versions = dict(conn.execute("SELECT version, COUNT(*) FROM passages GROUP BY version").fetchall())
        self.assertEqual(versions, {"passages-1": 3, "passages-2": 4})
        self.assertEqual(len(store.passages_of([long_record])[long_record]), 3)
        self.assertEqual(store.passage_counts(), {"entries": 1, "passages": 3})


def bm25f_by_hand(entries: list[dict], scored: dict, query: str) -> float:
    """BM25F (Robertson, Zaragoza and Taylor 2004) for *scored*, its fields as given, with the counts and average
    lengths taken over *entries*, each whole: computed here from the published formula, apart from the ranker."""
    weights = {"text": 1.0, "gist": 2.0, "keywords": 2.0, "search_queries": 3.0}
    counted = [{f: Counter(words.terms(e.get(f, ""))) for f in weights} for e in entries]
    n = len(entries)
    average = {f: sum(sum(c[f].values()) for c in counted) / n for f in weights}
    mine = {f: Counter(words.terms(scored.get(f, ""))) for f in weights}
    score = 0.0
    for term in dict.fromkeys(words.stem(t) for t, _s, _e in words.tokens(query) if len(t) >= 2):
        holding = sum(1 for c in counted if any(c[f][term] for f in weights))
        idf = max(math.log((n - holding + 0.5) / (holding + 0.5)), 1e-6)
        tf = sum(w * mine[f][term] / ((1 - 0.75) + 0.75 * sum(mine[f].values()) / average[f])
                 for f, w in weights.items() if mine[f][term] and average[f])
        score += idf * tf * 2.2 / (tf + 1.2) if tf else 0.0
    return score


class RankerTests(unittest.TestCase):
    def setUp(self):
        self.store = new_store()
        self.text = long_text("", "the zebra crossing", "", each=900)
        self.long = rec(self.store, self.text)
        self.short = rec(self.store, "A zebra was seen near the crossing once.")
        for i in range(12):
            rec(self.store, f"Other record {i} about the weather and the harbour.")

    def search(self, query, **switches):
        # Passages alone: the other switches the service turns on are held off, so each score is BM25F's own.
        switches = {"recency": False, "dormancy": False, "link_order": False, **switches}
        return {h.id: h for h in RankerEngine(self.store, **switches).search(query, ALL, 20, explain=True)}

    def test_on_in_the_service_and_off_every_entry_is_scored_whole(self):
        self.assertTrue(RankerEngine(self.store).passages)
        self.assertEqual(self.search("zebra crossing")[self.long].passage, (2, 3))
        off = self.search("zebra crossing", passages=False)
        self.assertEqual({(h.span, h.passage) for h in off.values()}, {(None, None)})
        self.assertNotIn("best passage", off[self.long].why)

    def test_on_a_long_entry_scores_by_its_best_passage_and_carries_its_span(self):
        on = self.search("zebra crossing", passages=True)
        cut = passages.cut(self.text)
        hit = on[self.long]
        self.assertEqual(hit.span, cut[1])
        self.assertEqual(hit.passage, (2, 3))
        entries = [{"text": r["text"]} for r in all_records(self.store)]
        expected = bm25f_by_hand(entries, {"text": self.text[cut[1][0]:cut[1][1]]}, "zebra crossing")
        self.assertAlmostEqual(hit.score, expected, places=9)
        whole = self.search("zebra crossing", passages=False)[self.long].score
        self.assertAlmostEqual(whole, bm25f_by_hand(entries, {"text": self.text}, "zebra crossing"), places=9)
        self.assertGreater(hit.score, whole)               # its words, in a third of the length
        self.assertIsNone(on[self.short].span)              # a short entry is scored whole, as before
        self.assertEqual(on[self.short].score, self.search("zebra crossing", passages=False)[self.short].score)

    def test_the_passage_keeps_the_entrys_enrichment(self):
        self.store.write_enrichment("record", self.long, gist="a note on the zebra", keywords="zebra",
                                    search_queries="", enrichment={}, tags=[], subject=None)
        hit = self.search("zebra", passages=True)[self.long]
        entries = [{"text": r["text"], "gist": r["gist"], "keywords": r["keywords"]} for r in all_records(self.store)]
        cut = passages.cut(self.text)
        expected = bm25f_by_hand(entries, {"text": self.text[cut[1][0]:cut[1][1]], "gist": "a note on the zebra",
                                           "keywords": "zebra"}, "zebra")
        self.assertAlmostEqual(hit.score, expected, places=9)

    def test_explain_names_the_passage_and_its_parts_add_up(self):
        hit = self.search("zebra crossing", passages=True)[self.long]
        start, end = hit.span
        self.assertIn(f"its text scored is its best passage, 2 of 3: characters {start:,} to {end:,} of "
                      f"{len(self.text):,}", hit.why)
        parts = re.findall(r"([a-z]+) (\d+\.\d+) \(text (\d+)\)", hit.why)
        self.assertEqual([(w, c) for w, _p, c in parts], [("zebra", "1"), ("crossing", "1")])
        self.assertAlmostEqual(sum(float(p) for _w, p, _c in parts), hit.score, delta=0.01)

    def test_the_earlier_of_two_passages_that_score_the_same_wins(self):
        text = long_text("the zebra crossing", "the zebra crossing", each=900)
        twin = rec(self.store, text)
        self.assertEqual(self.search("zebra", passages=True)[twin].passage, (1, 2))

    def test_the_spans_the_store_keeps_are_the_ones_scored(self):
        with self.store.connect() as conn:
            conn.execute("DELETE FROM passages WHERE parent = ?", (self.long,))
            conn.execute("INSERT INTO passages (parent, version, n, span_start, span_end) VALUES (?, ?, 1, 0, 1200),"
                         " (?, ?, 2, 1200, ?)", (self.long, passages.VERSION, self.long, passages.VERSION,
                                                  len(self.text)))
        hit = self.search("zebra crossing", passages=True)[self.long]
        self.assertEqual((hit.span, hit.passage), ((1200, len(self.text)), (2, 2)))

    def test_an_entry_the_store_has_not_cut_is_cut_by_the_same_rules_on_the_spot(self):
        with self.store.connect() as conn:
            conn.execute("DELETE FROM passages WHERE parent = ?", (self.long,))   # a store missing them
        hit = self.search("zebra crossing", passages=True)[self.long]
        self.assertEqual(hit.span, passages.cut(self.text)[1])

    def test_a_journal_entry_is_scored_the_same_way(self):
        entry, _ = self.store.insert_journal(kind="handoff", text=long_text("", "", "the zebra crossing", each=900))
        hit = self.search("zebra crossing", passages=True)[entry]
        self.assertEqual(hit.passage, (3, 3))

    def test_a_turn_is_not_cut(self):
        self.store.insert_turn("s_turn", 1, "where is the zebra crossing", filler(3000))
        hits = RankerEngine(self.store, passages=True).search("zebra crossing", Filters(include_turns=True), 20)
        turn = next(h for h in hits if h.table == "turn")
        self.assertEqual((turn.span, turn.passage), (None, None))


class ReplyTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)
        self.text = long_text("", "the zebra crossing", "", each=900)
        self.long = rec(self.ctx.store, self.text)
        self.on = self.ctx                                   # the service's engine scores by passages
        self.off = ToolContext(store=self.ctx.store, engine=RankerEngine(self.ctx.store, passages=False),
                               config=self.ctx.config, surface_hint="chat")

    def test_with_passages_on_a_long_hit_shows_its_best_passage_and_where_to_read_the_rest(self):
        out = ok(self.on, "memory_search", session=self.sid, query="zebra crossing")
        start, end = passages.cut(self.text)[1]
        shown = self.text[start:end].strip()
        self.assertIn("... " + shown + " ... (passage 2 of 3, "
                      f"{len(self.text) - len(shown):,} more characters; memory_search {self.long} for the whole "
                      "record)", out)
        self.assertNotIn(self.text[:200], out)

    def test_with_passages_off_the_whole_text_is_shown_as_before(self):
        out = ok(self.off, "memory_search", session=self.sid, query="zebra crossing")
        self.assertIn(self.text.splitlines()[0], out)
        self.assertNotIn("passage 2 of 3", out)

    def test_a_long_journal_entry_shows_its_passage_too(self):
        entry, _ = self.ctx.store.insert_journal(kind="handoff", text=long_text("the zebra crossing", "", each=900))
        out = ok(self.on, "memory_search", session=self.sid, query="zebra crossing", kinds=["handoff"])
        self.assertIn(f"(passage 1 of 2, ", out)
        self.assertIn(f"memory_search {entry} for the whole entry)", out)

    def test_an_id_still_returns_the_whole_entry(self):
        out = ok(self.on, "memory_search", session=self.sid, query=self.long)
        self.assertIn(self.text.splitlines()[0], out)
        self.assertNotIn("passage 2 of 3", out)

    def test_how_a_passage_is_shown(self):
        text = "First words here. Then the middle part. And the last words."
        self.assertEqual(render.best_passage(text, (18, 40), (2, 3), "r_0123456789", "record"),
                         f"... Then the middle part. ... (passage 2 of 3, {len(text) - 21} more characters; "
                         "memory_search r_0123456789 for the whole record)")
        self.assertTrue(render.best_passage(text, (0, 18), (1, 3), "j_0000000000", "entry").startswith(
            "First words here. ... (passage 1 of 3, "))
        for span in (None, (40, 18), (0, len(text) + 1), (-1, 5)):
            with self.subTest(span=span):
                self.assertIsNone(render.best_passage(text, span, (1, 2), "r_0123456789", "record"))


class ViewerTests(unittest.TestCase):
    def setUp(self):
        self.store = new_store()
        self.text = long_text("", "the zebra crossing", "", each=900)
        self.long = rec(self.store, self.text)
        self.short = rec(self.store, "A short record about a zebra.")

    def test_an_entry_page_lists_its_passages(self):
        page = viewer.entry_page(self.store, self.long, base=BASE)
        self.assertIn("<h2>Passages</h2>", page)
        for start, end in passages.cut(self.text):
            self.assertIn(f"<td>{start:,} to {end:,}</td>", page)
        self.assertIn("a paragraph&#x27;s end", page)
        self.assertIn("the start", page)
        self.assertIn("passages-1", page)
        self.assertNotIn("<h2>Passages</h2>", viewer.entry_page(self.store, self.short, base=BASE))

    def test_the_overview_counts_them(self):
        page = viewer.overview_page(self.store, base=BASE)
        self.assertRegex(page, r"passages, cut from the 1 entry over 1,500 characters \(passages-1\)</td>"
                               r"<td class=\"n\">3</td>")

    def test_search_shows_the_best_passage_when_the_engine_scores_by_it(self):
        engine = RankerEngine(self.store, passages=True)
        page = viewer.search_page(self.store, engine, {"q": ["zebra crossing"]}, base=BASE)
        self.assertIn("passage 2 of 3", page)
        self.assertIn("<div>Part 2. The nightly backup", page)
        self.assertNotIn("Part 1.", page)
        plain = viewer.search_page(self.store, RankerEngine(self.store, passages=False), {"q": ["zebra crossing"]},
                                   base=BASE)
        self.assertNotIn("passage 2 of 3", plain)
        self.assertIn("<div>Part 1. The nightly backup", plain)


if __name__ == "__main__":
    unittest.main()
