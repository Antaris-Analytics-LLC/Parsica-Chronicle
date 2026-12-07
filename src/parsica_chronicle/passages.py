"""Passages: a long entry cut into parts of about a thousand characters.

An entry whose text runs over OVER characters (1,500) is cut into passages of about TARGET characters (1,000)
each. The number of passages is the text's length over TARGET, rounded, and at least two, so the parts come out
even rather than leaving a short one at the end. Each cut is made at the best break within REACH characters (250)
of where an even share would put it: the end of a paragraph, else of a line, else of a sentence, else a space
between two words, the one nearest the even share within the best kind found. Only where the text has no break of
any kind that near, a run of characters with no space, is it cut at the even share itself.

A passage is a span of the entry's own text, [start, end) in characters as Python counts them, and the spans cover
the text exactly: the first starts at 0, each starts where the one before it ended, and the last ends at the text's
end. A cut falls after the spaces of its break, so every passage after the first starts at a word, and, but for a
cut at the even share itself, no word is ever split: the words of an entry are then exactly the words of its
passages.

The store keeps each passage's span with its parent's id and VERSION, the version of these rules (store.py, store
layout 12); the text stays the entry's own, which is never changed. A change to these rules is a new VERSION: the
passages cut by the old one stay stored, and every long entry is cut again by the new one. The ranker can score a
long entry by its best passage (engine/ranker.py, the passages switch, on in the service).
"""

from __future__ import annotations

import re

VERSION = "passages-1"
OVER = 1500       # an entry longer than this many characters is cut into passages
TARGET = 1000     # the length a passage aims at
REACH = 250       # how far from an even share a break is looked for, either way

# The breaks a cut can fall on, best first. Each match ends after the spaces of its break, where the next passage
# starts. Only ASCII spaces count: every one of them separates two words in the search index (engine/words.py).
_SPACE = "[ \\t\\r\\n\\f\\v]"
BREAKS = (
    ("paragraph", re.compile(f"\\n[ \\t\\r\\f\\v]*\\n{_SPACE}*")),
    ("line", re.compile(f"\\n{_SPACE}*")),
    ("sentence", re.compile(f"[.!?]+[\"')\\]]*{_SPACE}+")),
    ("word", re.compile(f"{_SPACE}+")),
)


def count_for(length: int) -> int:
    """How many passages a text of *length* characters is cut into: 0 when it is not over OVER, else its length over
    TARGET rounded half up, and at least two."""
    if length <= OVER:
        return 0
    return max(2, int(length / TARGET + 0.5))


def cut(text: str) -> list[tuple[int, int]]:
    """The passages of *text*, as [start, end) spans that cover it exactly; [] for a text of OVER characters or
    fewer, which is not cut."""
    length = len(text)
    count = count_for(length)
    if not count:
        return []
    found = [sorted({m.end() for m in pattern.finditer(text) if 0 < m.end() < length}) for _kind, pattern in BREAKS]
    bounds = [0]
    for i in range(1, count):
        even = round(i * length / count)
        low, high = max(bounds[-1] + 1, even - REACH), min(length - 1, even + REACH)
        bounds.append(_best(found, even, low, high))
    bounds.append(length)
    return [(bounds[i], bounds[i + 1]) for i in range(count)]


def _best(found: list[list[int]], even: int, low: int, high: int) -> int:
    """The cut for one even share: of the best kind of break with one between *low* and *high*, the one nearest
    *even*, the earlier of two as near; with none, *even* itself, kept between *low* and *high*."""
    for places in found:
        near = [at for at in places if low <= at <= high]
        if near:
            return min(near, key=lambda at: (abs(at - even), at))
    return min(max(even, low), high)


def kind_at(text: str, at: int) -> str:
    """What kind of break the cut at *at* falls on: paragraph, line, sentence or word, or "none" for a cut at the
    even share itself. For the store viewer and the tests."""
    for kind, pattern in BREAKS:
        if any(m.end() == at for m in pattern.finditer(text)):
            return kind
    return "none"
