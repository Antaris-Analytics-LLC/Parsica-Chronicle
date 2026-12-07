"""The ranker's words: split, folded and stemmed exactly as the store's FTS5 index does it, checked against SQLite."""

import random
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from parsica_chronicle.engine import words
from parsica_chronicle.store import Store

import helpers  # noqa: F401 (every folder a test makes goes when the test ends, as helpers.py has it)

ROOT = Path(__file__).resolve().parent.parent

# Text that has tripped tokenizers: identifiers, contractions, numbers, accents precomposed and combining,
# letters whose lowercase or fold is special, scripts beyond Latin, emoji old and new, and the stemmer's
# edges, SQLite's departures among them.
TRICKY = [
    "memory_search r_0a1b2c3d4e j_5f6a7b8c9d session#12 PR #13 fts5 bm25 BM25F v1.2.3 x86_64 api/v2/items",
    "don't can't it's O'Brien rock'n'roll e-mail co-operate state-of-the-art",
    "Caf\u00e9 na\u00efve\u0301 r\u00e9sum\u00e9s fa\u00e7ades \u00c6r\u00f8sk\u00f8bing \u0153uvres se\u00f1oritas co\u00f6peration",
    "e\u0301tude cafe\u0301s \u0301leading the mark \u0301 alone",
    "Stra\u00dfe gr\u00f6\u00dfer STRASSE \u1e9e \u0130stanbul \u00b5s \u017figns \u039f\u0394\u039f\u03a3 \u03bb\u03cc\u03b3\u03bf\u03c2",
    "\u01d5ber \u1ed9ng Vi\u1ec7t \u043f\u0440\u0438\u0432\u0435\u0442\u0441\u0442\u0432\u0438\u044f \u4eba\u4eec \u0939\u093f\u0928\u094d\u0926\u0940",
    "ship \U0001F680 it, done\u2705ok, hmm\U0001F914 then \U0001F972 and ok\U0001F972done \ue000private\ue001",
    "caresses ponies ties sses ies eed eeds agreed feed bled sing hopping falling filing happy sky skies",
    "ayying sayyed relational generalizations electrical adjustment controlling roll possibly archaeology",
    "a" * 60 + "ness " + "b" * 61 + "ing " + "\u00e9" * 31 + "s " + "\u00e9" * 32 + "s",
    "\u2014 em dash \u2013 en dash \u2026 ellipsis \u201cquoted\u201d \u2192 arrow \u00a0nbsp\u200bzero-width",
]

# Porter's own examples and SQLite's departures, as both SQLite and this module give them.
KNOWN_STEMS = [
    ("caresses", "caress"), ("ponies", "poni"), ("caress", "caress"), ("cats", "cat"), ("feed", "feed"),
    ("agreed", "agre"), ("plastered", "plaster"), ("motoring", "motor"), ("sing", "sing"),
    ("conflated", "conflat"), ("troubled", "troubl"), ("sized", "size"), ("hopping", "hop"),
    ("falling", "fall"), ("filing", "file"), ("happy", "happi"), ("relational", "relat"),
    ("generalizations", "gener"), ("electrical", "electr"), ("adjustment", "adjust"),
    ("controlling", "control"), ("roll", "roll"),
    ("sses", "sse"), ("ies", "ie"), ("eed", "e"), ("eeds", "e"), ("ayying", "ai"),   # SQLite's departures
    ("stra\u00dfe", "stra\u00df"),                                                    # stemmed as UTF-8 bytes
]


def sqlite_terms(texts: list[str]) -> list[list[str]]:
    """Each text's terms in order, as an FTS5 table with the store's tokenizer holds them."""
    conn = sqlite3.connect(":memory:")
    conn.execute(f"CREATE VIRTUAL TABLE t USING fts5(x, tokenize='{words.TOKENIZE}')")
    conn.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, 'instance')")
    conn.executemany("INSERT INTO t(rowid, x) VALUES (?, ?)", list(enumerate(texts, 1)))
    found: dict[int, list[str]] = {i: [] for i in range(1, len(texts) + 1)}
    for doc, term in conn.execute("SELECT doc, term FROM v ORDER BY doc, offset"):
        found[doc].append(term)
    conn.close()
    return [found[i] for i in range(1, len(texts) + 1)]


def first_difference(mine: list[str], theirs: list[str]) -> str:
    for i, (a, b) in enumerate(zip(mine, theirs)):
        if a != b:
            return f"term {i}: ours {a!r}, SQLite {b!r}; around {theirs[max(0, i - 3): i + 3]}"
    return f"lengths differ: ours {len(mine)}, SQLite {len(theirs)}"


def generated_words() -> list[str]:
    """Every suffix the stemmer knows after stems that test each condition, plus seeded random words."""
    suffixes = ["", "s", "es", "ies", "sses", "ss", "ed", "eed", "ing", "eeds", "ying", "yed", "yy", "yying",
                "at", "bl", "iz", "ated", "bled", "izing", "ational", "tional", "enci", "anci", "izer", "bli",
                "alli", "entli", "eli", "ousli", "ization", "ation", "ator", "alism", "iveness", "fulness",
                "ousness", "aliti", "iviti", "biliti", "logi", "icate", "ative", "alize", "iciti", "ical", "ful",
                "ness", "al", "ance", "ence", "er", "ic", "able", "ible", "ant", "ement", "ment", "ent", "ion",
                "sion", "tion", "ou", "ism", "ate", "iti", "ous", "ive", "ize", "e", "ll", "lle", "y", "ly"]
    stems = ["", "b", "a", "ab", "ba", "bab", "y", "ay", "by", "aby", "tr", "tra", "con", "e", "ee", "x", "ss",
             "i", "o", "yo", "oy", "hop", "hope", "relat", "condit", "valen", "generali", "electri", "adjust",
             "homolog", "communic", "rat", "ziz", "cry", "sky", "w"]
    found = {s + x + tail for s in stems for x in suffixes for tail in ("", "s")}
    rng = random.Random(1980)
    alphabet = "aeiouybcdglmnrstvwxz"
    found.update("".join(rng.choice(alphabet) for _ in range(rng.randint(3, 14))) for _ in range(20000))
    return sorted(w for w in found if len(w) >= 3)


class SameTokenizerTests(unittest.TestCase):
    def test_every_fts_table_in_the_store_uses_the_tokenizer_this_module_matches(self):
        store = Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")
        with store.connect() as conn:
            ddl = [row[0] for row in conn.execute("SELECT sql FROM sqlite_master WHERE sql LIKE '%USING fts5(%'")]
        self.assertEqual(len(ddl), 4)
        for sql in ddl:
            self.assertEqual(re.findall(r"tokenize='([^']*)'", sql), [words.TOKENIZE], sql)


class TermsMatchSqliteTests(unittest.TestCase):
    def test_the_readme_its_documents_and_the_package_source(self):
        texts = [(ROOT / "README.md").read_text(encoding="utf-8")]
        texts += [path.read_text(encoding="utf-8") for path in sorted((ROOT / "docs").glob("*.md"))]
        texts += [path.read_text(encoding="utf-8") for path in sorted((ROOT / "src" / "parsica_chronicle").rglob("*.py"))]
        for text, theirs in zip(texts, sqlite_terms(texts)):
            mine = words.terms(text)
            self.assertEqual(mine, theirs, first_difference(mine, theirs))

    def test_tricky_text(self):
        for text, theirs in zip(TRICKY, sqlite_terms(TRICKY)):
            with self.subTest(text=text[:40]):
                mine = words.terms(text)
                self.assertEqual(mine, theirs, first_difference(mine, theirs))

    def test_the_stemmer_on_every_suffix_and_twenty_thousand_random_words(self):
        generated = generated_words()
        theirs = sqlite_terms(generated)
        wrong = [(w, words.stem(w), t) for w, t in zip(generated, theirs) if [words.stem(w)] != t]
        self.assertEqual(wrong[:10], [], f"{len(wrong)} of {len(generated)} words stem differently")

    def test_known_stems_and_sqlites_departures(self):
        theirs = sqlite_terms([w for w, _ in KNOWN_STEMS])
        for (word, expected), sqlite_term in zip(KNOWN_STEMS, theirs):
            with self.subTest(word=word):
                self.assertEqual(sqlite_term, [expected])
                self.assertEqual(words.stem(word), expected)


class TokenTests(unittest.TestCase):
    def test_offsets_point_at_each_word_in_the_original_text(self):
        for text in ("Read docs/GUIDE.md, then memory_search r_0a1b2c3d4e.", "Stra\u00dfe, e\u0301tude; caf\u00e9!"):
            for token, start, end in words.tokens(text):
                with self.subTest(text=text, token=token):
                    self.assertEqual(words.tokens(text[start:end]).__next__()[0], token)
                    self.assertTrue(text[start].isalnum() or text[start] == "\u0301")

    def test_underscores_dots_and_hyphens_split_words(self):
        self.assertEqual([t for t, _, _ in words.tokens("memory_search v1.2 co-op it's")],
                         ["memory", "search", "v1", "2", "co", "op", "it", "s"])

    def test_a_combining_accent_stays_inside_the_word_and_is_dropped(self):
        self.assertEqual([t for t, _, _ in words.tokens("e\u0301tude cafe\u0301")], ["etude", "cafe"])

    def test_each_non_ascii_character_is_asked_of_sqlite_once(self):
        words._inside.cache_clear()
        list(words.tokens("caf\u00e9 caf\u00e9 \u00e9t\u00e9"))
        self.assertEqual(words._inside.cache_info().misses, 1)


if __name__ == "__main__":
    unittest.main()
