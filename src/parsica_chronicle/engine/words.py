"""Words as the search index sees them, for the ranker.

The FTS5 tables tokenize with `porter unicode61`. The ranker counts words itself, so it must
split, fold and stem exactly as the index does, or a candidate FTS5 found would score zero on
the word it was found by. tests/test_words.py holds this module to SQLite's own output.

Splitting and folding. ASCII letters and digits make words and are lowercased; every other
ASCII character separates, the underscore included. Any other character is put to the
server's own SQLite once, between two letters in a small in-memory FTS5 table, and the answer
is kept: the character separates words, or it stays inside one as SQLite folds it (lowercase,
the accent of a Latin letter removed, a combining accent dropped). Asking SQLite is the only
way to match it everywhere: its Unicode tables are older than Python's, so it keeps characters
Unicode added later, newer emoji among them, inside words, where Python's tables would split.

Stemming. The Porter stemmer is written here from the published algorithm: M. F. Porter, "An
algorithm for suffix stripping", Program 14(3), 1980, with the two departures of Porter's own
reference implementation ("bli" to "ble" in place of "abli" to "able", and "logi" to "log").
SQLite's porter tokenizer makes four more, and so does this one, since the index is what the
ranker must match: "sses" and "ies" lose two letters only in a word longer than the suffix,
otherwise just the final s; "eed" counts only in a word longer than three letters, so "eed"
itself loses "ed"; and after "ed" or "ing" goes, a doubled "y" counts as a doubled consonant.
SQLite stems the UTF-8 bytes of a word: tokens shorter than 3 bytes or longer than 64 pass
through, and a byte that is not an ASCII letter counts as a consonant. So does this module.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from functools import lru_cache
from typing import Iterator

TOKENIZE = "porter unicode61"            # the store's FTS5 tables; a test keeps the two in step
MAX_STEMMED = 64                         # bytes, as SQLite's FTS5_PORTER_MAX_TOKEN

_ASCII_WORD = re.compile(r"[A-Za-z0-9]+")
_PIECE = re.compile(r"[A-Za-z0-9]+|[^\x00-\x7f]")   # a run of ASCII letters and digits, or one other character


def tokens(text: str) -> Iterator[tuple[str, int, int]]:
    """Each token of *text*, folded but not stemmed, with its start and end in *text*."""
    if text.isascii():
        for match in _ASCII_WORD.finditer(text):
            yield match.group().lower(), match.start(), match.end()
        return
    parts: list[str] = []
    start = end = -1
    for match in _PIECE.finditer(text):
        piece = match.group()
        part = piece.lower() if piece.isascii() else _inside(piece)
        if part is None or match.start() != end:           # a separator, or a gap the regex skipped
            word = "".join(parts)
            if word:
                yield word, start, end
            parts = []
            if part is None:
                end = -1
                continue
            start = match.start()
        parts.append(part)
        end = match.end()
    word = "".join(parts)
    if word:
        yield word, start, end


def terms(text: str) -> list[str]:
    """The index terms of *text*, in order: each token folded and stemmed."""
    return [stem(token) for token, _start, _end in tokens(text)]


# ---------------------------------------------------------------------- one character, asked of SQLite

_probe_lock = threading.Lock()
_probe_db: sqlite3.Connection | None = None


@lru_cache(maxsize=None)
def _inside(ch: str) -> str | None:
    """What one non-ASCII character becomes inside a word, as SQLite folds it, or None if it separates."""
    global _probe_db
    with _probe_lock:
        if _probe_db is None:
            db = sqlite3.connect(":memory:", check_same_thread=False)
            db.execute(f"CREATE VIRTUAL TABLE probe USING fts5(x, tokenize='{TOKENIZE.split()[-1]}')")
            db.execute("CREATE VIRTUAL TABLE probe_terms USING fts5vocab(probe, 'instance')")
            _probe_db = db
        try:
            _probe_db.execute("INSERT INTO probe(rowid, x) VALUES (1, ?)", ("q" + ch + "q",))
        except (UnicodeEncodeError, sqlite3.Error):      # a lone surrogate never reaches the index
            return None
        found = [term for (term,) in _probe_db.execute("SELECT term FROM probe_terms ORDER BY offset")]
        _probe_db.execute("DELETE FROM probe WHERE rowid = 1")
    return found[0][1:-1] if len(found) == 1 else None


# ---------------------------------------------------------------------- the Porter stemmer

@lru_cache(maxsize=65536)
def stem(token: str) -> str:
    """The Porter stem of one folded token, as SQLite's porter tokenizer gives it."""
    if token.isascii():
        return _stem(token)
    raw = token.encode("utf-8").decode("latin-1")         # one character per byte, as SQLite sees it
    return _stem(raw).encode("latin-1").decode("utf-8", "surrogateescape")


def _cons(w: str, i: int) -> bool:
    ch = w[i]
    if ch in "aeiou":
        return False
    if ch == "y":
        return i == 0 or not _cons(w, i - 1)
    return True


def _m(w: str) -> int:
    """The measure of *w*: how many vowel-consonant sequences it holds, [C](VC){m}[V]."""
    n, i, size = 0, 0, len(w)
    while i < size and _cons(w, i):
        i += 1
    while i < size:
        while i < size and not _cons(w, i):
            i += 1
        if i >= size:
            break
        while i < size and _cons(w, i):
            i += 1
        n += 1
    return n


def _has_vowel(w: str) -> bool:
    return any(not _cons(w, i) for i in range(len(w)))


def _cvc(w: str) -> bool:
    """Ends consonant, vowel, consonant, the last not w, x or y (the algorithm's *o)."""
    i = len(w) - 1
    return (i >= 2 and _cons(w, i) and not _cons(w, i - 1) and _cons(w, i - 2)
            and w[i] not in "wxy")


# Steps 2 to 4, in the reference implementation's order. In each step the first suffix the word
# ends with decides the step: when its condition fails, no later suffix is tried.
_STEP2 = (
    ("ational", "ate"), ("tional", "tion"), ("enci", "ence"), ("anci", "ance"), ("izer", "ize"),
    ("bli", "ble"), ("alli", "al"), ("entli", "ent"), ("eli", "e"), ("ousli", "ous"),
    ("ization", "ize"), ("ation", "ate"), ("ator", "ate"), ("alism", "al"), ("iveness", "ive"),
    ("fulness", "ful"), ("ousness", "ous"), ("aliti", "al"), ("iviti", "ive"), ("biliti", "ble"),
    ("logi", "log"),
)
_STEP3 = (
    ("icate", "ic"), ("ative", ""), ("alize", "al"), ("iciti", "ic"), ("ical", "ic"), ("ful", ""),
    ("ness", ""),
)
_STEP4 = (
    "al", "ance", "ence", "er", "ic", "able", "ible", "ant", "ement", "ment", "ent", "ion", "ou",
    "ism", "ate", "iti", "ous", "ive", "ize",
)


def _replace(w: str, rules: tuple[tuple[str, str], ...]) -> str:
    """The first rule whose suffix *w* ends with: replaced when the stem before it has m > 0."""
    for suffix, replacement in rules:
        if w.endswith(suffix):
            stem_part = w[: len(w) - len(suffix)]
            return stem_part + replacement if _m(stem_part) > 0 else w
    return w


def _step4(w: str) -> str:
    for suffix in _STEP4:
        if w.endswith(suffix):
            stem_part = w[: len(w) - len(suffix)]
            if suffix == "ion" and not stem_part.endswith(("s", "t")):
                continue                       # -ion only after s or t; -ou may still match
            return stem_part if _m(stem_part) > 1 else w
    return w


def _stem(w: str) -> str:
    if len(w) < 3 or len(w) > MAX_STEMMED:
        return w
    # Step 1a
    if w.endswith("s"):
        if (w.endswith("sses") and len(w) > 4) or (w.endswith("ies") and len(w) > 3):
            w = w[:-2]
        elif not w.endswith("ss"):
            w = w[:-1]
    # Step 1b
    if w.endswith("eed") and len(w) > 3:
        if _m(w[:-3]) > 0:
            w = w[:-1]
    else:
        removed = False
        for suffix in ("ed", "ing"):
            if w.endswith(suffix):
                if _has_vowel(w[: -len(suffix)]):
                    w = w[: -len(suffix)]
                    removed = True
                break
        if removed:
            if w.endswith(("at", "bl", "iz")) and len(w) > 2:
                w += "e"
            elif len(w) >= 2 and w[-1] == w[-2] and w[-1] not in "aeioulsz":
                w = w[:-1]
            elif _m(w) == 1 and _cvc(w):
                w += "e"
    # Step 1c
    if w.endswith("y") and _has_vowel(w[:-1]):
        w = w[:-1] + "i"
    # Steps 2, 3 and 4
    w = _replace(w, _STEP2)
    w = _replace(w, _STEP3)
    w = _step4(w)
    # Step 5a
    if w.endswith("e"):
        measure = _m(w[:-1])
        if measure > 1 or (measure == 1 and not _cvc(w[:-1])):
            w = w[:-1]
    # Step 5b
    if w.endswith("ll") and _m(w) > 1:
        w = w[:-1]
    return w
