"""Write gates: what a text has to pass before it becomes a record or a journal entry.

Three gates, in this order, on every write:

1. The credential pattern. API keys, tokens, JWTs, AWS secret access keys,
   private-key markers and the server's own tokens (by exact value) never
   enter the store, whoever wrote them. A record or journal entry that carries
   one is refused; a mirrored Claude Code turn is stored with each one masked
   (mask_credentials), since the turn happened either way.
2. Exact dedup. The same text, after whitespace and case normalization, is one
   record; a second write bumps its sighting count.
3. Fuzzy dedup (records only). A text whose significant terms are almost all
   an existing record's, and the other way round, is the same memory written
   differently; it bumps the sighting count of the record already there.

The credential patterns start from the set Parsica Spirit's engine publishes
(src/parsica_spirit/engine/core.py) and add more; see PROVENANCE.md.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable

from .engine import words as index_words

if TYPE_CHECKING:  # pragma: no cover
    from .store import Store

# The server's own tokens are caught by exact value, wherever they appear: inside
# the path door's /t/<token>/, on a CHRONICLE_TOKENS= line, or bare. They are
# random strings with no prefix, so no pattern can find them; the server knows
# them from its configuration and passes them in as *secrets*.
SERVER_TOKEN_LABEL = "a Chronicle token"

CREDENTIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("an Anthropic API key", re.compile(r"sk-ant-api\d{2}-[\w-]{20,}")),
    ("an OpenAI project key", re.compile(r"sk-proj-[\w-]{20,}")),
    ("an sk- API key", re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    ("a Hugging Face token", re.compile(r"hf_\w{20,}")),
    ("a JWT", re.compile(r"eyJ[A-Za-z0-9_-]{50,}")),
    ("a GitHub token", re.compile(r"gh[pousr]_\w{20,}")),
    ("a GitHub fine-grained token", re.compile(r"github_pat_\w{20,}")),
    ("a Discord bot token", re.compile(r"MT[A-Za-z0-9]{20,}\.[\w-]{5,}\.[\w-]{20,}")),
    ("an AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    # Only with its name (any case), then =, : or whitespace, then exactly 40 key characters ending at a
    # boundary. Whitespace catches `aws configure set aws_secret_access_key <value>`; a sentence that only
    # names the variable passes. No bare 40-character rule: every git commit hash is 40 characters.
    ("an AWS secret access key", re.compile(
        r"(?i:aws_secret_access_key)[\"']?(?:\s*[=:]\s*|\s+)[\"']?[A-Za-z0-9/+]{40}(?![A-Za-z0-9/+])")),
    ("a Slack token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
    ("a bearer token", re.compile(r"Bearer\s+[A-Za-z0-9._~+/-]{20,}=*")),
    ("a token assignment", re.compile(r"token[=:]\s*[A-Za-z0-9._-]{30,}", re.IGNORECASE)),
    ("a password assignment", re.compile(r"password[=:]\s*\S{8,}", re.IGNORECASE)),
    ("a private key", re.compile(r"PRIVATE.KEY")),
)

# Fuzzy dedup merges a record into one already stored when their significant terms overlap at or above this
# share of all the terms the two hold (the Jaccard index). The bar is high on purpose: the same sentence with a
# word or two changed meets it, and two different facts about one subject do not.
JACCARD_THRESHOLD = 0.85

# Function words, which say nothing about what a record is about. Negations are deliberately not here (no, not,
# nor, never, none, cannot, without), and neither is "can", since "can't" splits into it: "the service works"
# and "the service does not work" are two records.
STOPWORDS: frozenset[str] = frozenset(
    "a an the and or but so yet if then than as while because "
    "of in on at to for with by from into onto over under about between through after before "
    "is are was were be been being am has have had do does did will would could should may might must shall "
    "it its this that these those there here he she they we you i his her their our your my "
    "which who whom what when where".split()
)

_WS = re.compile(r"\s+")
# Words that turn a statement around, and the contracted not. Two texts that differ in these are never one memory.
_NEGATION = re.compile(r"\b(?:no|not|nor|never|none|neither|cannot|without)\b|n['\u2019]t\b", re.IGNORECASE)


def looks_like_credential(text: str, secrets: Iterable[str] = ()) -> str | None:
    """Return a label for the first credential in *text*, else None.

    *secrets* are exact values the server knows to be its own (its accepted
    tokens); one anywhere in the text counts, inside a URL or not.
    """
    if any(secret and secret in text for secret in secrets):
        return SERVER_TOKEN_LABEL
    for label, pattern in CREDENTIAL_PATTERNS:
        if pattern.search(text):
            return label
    return None


def first_credential(fields: Iterable[tuple[str, Any]], secrets: Iterable[str] = ()) -> tuple[str, str] | None:
    """The gate for every field a write stores: the first (field, label) that carries a credential, else None.

    A field's value may be a string, None, or a list of them (nested lists are
    walked). Callers pass a field's raw value as well as the form it is stored
    in, since storing lowercases and trims, and the gate must see what came in.
    """
    secrets = tuple(secrets)

    def items(value: Any) -> Iterable[str]:
        if value is None:
            return
        if isinstance(value, (list, tuple, set)):
            for item in value:
                yield from items(item)
        else:
            yield str(value)

    for field, value in fields:
        for item in items(value):
            label = looks_like_credential(item, secrets)
            if label:
                return field, label
    return None


# Masking, for the Claude Code mirror. Records and journal entries are refused
# when they carry a credential; a mirrored turn is kept with the credential
# masked, because the turn happened either way. A mask covers the whole
# credential, not only the part a pattern matched: a match runs on to the end of
# the credential-shaped run it starts (so a JWT loses its payload and signature,
# and NAME_PRIVATE_KEY=value loses its value), and a private key is masked from
# its BEGIN line to its END line, or to the end of the text when the END line
# is missing.
_PEM_BLOCK = re.compile(r"-----BEGIN[A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END[A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.DOTALL)
_MASK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (("a private key", _PEM_BLOCK),) + CREDENTIAL_PATTERNS
_CREDENTIAL_TAIL = re.compile(r"[A-Za-z0-9._~+/=-]*")
_ARTICLE = re.compile(r"^(?:an?|the)\s+")


def mask_label(label: str) -> str:
    """What replaces a credential: `[credential removed: GitHub token]`."""
    return f"[credential removed: {_ARTICLE.sub('', label)}]"


def mask_credentials(text: str, secrets: Iterable[str] = ()) -> tuple[str, list[str]]:
    """Replace every credential in *text* with its mask. Returns the text and the labels masked, in order.

    *secrets* are the server's own tokens, masked by exact value as
    `[credential removed: Chronicle token]`. Overlapping matches become one
    mask, so no part of a credential is left between two masks; a mask that
    holds one of the server's tokens is labelled as that. Text without a
    credential comes back unchanged.
    """
    spans: list[tuple[int, int, int, str]] = []
    for secret in dict.fromkeys(s for s in secrets if s):
        start = text.find(secret)
        while start != -1:
            spans.append((start, start + len(secret), -1, SERVER_TOKEN_LABEL))
            start = text.find(secret, start + 1)
    for order, (label, pattern) in enumerate(_MASK_PATTERNS):
        for match in pattern.finditer(text):
            end = _CREDENTIAL_TAIL.match(text, match.end()).end()
            while end > match.end() and text[end - 1] == ".":     # a sentence's full stop is not part of the key
                end -= 1
            if end > match.start():
                spans.append((match.start(), end, order, label))
    if not spans:
        return text, []
    spans.sort(key=lambda s: (s[0], s[0] - s[1], s[2]))     # by start, longest first, then pattern order
    regions: list[list[Any]] = []
    for start, end, order, label in spans:
        if regions and start < regions[-1][1]:
            regions[-1][1] = max(regions[-1][1], end)
            if order < 0:                                       # the server's own token names the mask
                regions[-1][2] = label
        else:
            regions.append([start, end, label])
    out: list[str] = []
    pos = 0
    for start, end, label in regions:
        out.append(text[pos:start])
        out.append(mask_label(label))
        pos = end
    out.append(text[pos:])
    return "".join(out), [label for _start, _end, label in regions]


def flatten(text: str) -> str:
    """One line: every run of whitespace, newlines included, becomes one space."""
    return _WS.sub(" ", text).strip()


def normalize(text: str) -> str:
    """The exact-dedup key: flattened, lowercased, trailing period dropped."""
    norm = flatten(text).lower()
    return norm[:-1] if norm.endswith(".") else norm


def _significant(text: str) -> list[str]:
    """The tokens of *text* that say what it is about, folded as the search index folds them. Function words are
    left out, and so are one- and two-letter words. A token with a digit in it always counts, however short:
    "retry after 3 minutes" and "retry after 5 minutes" are two facts."""
    kept: list[str] = []
    for token, _start, _end in index_words.tokens(text):
        if token in STOPWORDS:
            continue
        if len(token) < 3 and not any(ch.isdigit() for ch in token):
            continue
        kept.append(token)
    return kept


def search_tokens(text: str) -> set[str]:
    """The tokens the fuzzy check searches the store for: *text*'s significant tokens, as the index holds them."""
    return set(_significant(text))


def words(text: str) -> set[str]:
    """The fuzzy-dedup term set of *text*: its significant tokens, stemmed as the search index stems them, so
    "deploys" and "deployed" are one term."""
    return {index_words.stem(token) for token in _significant(text)}


def jaccard(a: set[str], b: set[str]) -> float:
    """The Jaccard index of two term sets: the share of all their terms that both hold."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _negations(text: str) -> list[str]:
    """The words in *text* that turn a statement around, sorted. A contracted not ("isn't") counts as not."""
    found = (m.group().lower() for m in _NEGATION.finditer(text))
    return sorted("not" if word in ("n't", "n\u2019t") else word for word in found)


def _figures(text: str) -> frozenset[str]:
    """Every token of *text* with a digit in it: counts, versions, dates, ids."""
    return frozenset(token for token, _start, _end in index_words.tokens(text) if any(ch.isdigit() for ch in token))


def _term_run(text: str) -> list[str]:
    """The fuzzy-dedup terms of *text* (words), in the order they stand, each as often as it stands."""
    return [index_words.stem(token) for token in _significant(text)]


def same_order(a: str, b: str) -> bool:
    """Whether the terms two texts share stand in the same order in both, each as often as in the other: a yes or
    a no, at any length. "Cedar sends the backups to Juniper" and "Juniper sends the backups to Cedar" share every
    term and not their order. One pair of terms changing places is enough, however long the text around them: a
    share of the pairs that kept their order grows toward 1.0 with the length, and from seven terms up it let a
    reversal through. A term said once in one text and twice in the other is another order too: "Cedar pays
    Juniper" is not "Cedar pays Juniper, and Juniper pays Cedar"."""
    first, second = _term_run(a), _term_run(b)
    shared = set(first) & set(second)
    return [term for term in first if term in shared] == [term for term in second if term in shared]


def alike(a: str, b: str) -> float:
    """How alike two texts are for fuzzy dedup, from 0.0 to 1.0: the Jaccard index of their term sets, and 0.0
    outright when they differ in a negating word or in a figure. Then they are two facts, however alike the rest
    is: "the restore test passed" and "the restore test did not pass"; "the cap is 10" and "the cap is 20". So are
    two texts whose terms are shared but do not stand in the same order (same_order): who did what to whom is
    part of the fact."""
    if _negations(a) != _negations(b) or _figures(a) != _figures(b):
        return 0.0
    share = jaccard(words(a), words(b))
    if share >= JACCARD_THRESHOLD and not same_order(a, b):
        return 0.0
    return share


@dataclass(frozen=True)
class Duplicate:
    how: str            # "exact" or "fuzzy"
    record_id: str
    similarity: float


def find_duplicate(store: "Store", text: str, *, fuzzy: bool = True, subject: str | None | bool = False
                   ) -> Duplicate | None:
    """The record *text* repeats, if there is one: among the records of *subject*, a project (None for the records
    with no project), or of every project when *subject* is False. An exact match (after normalize) wins, the first
    one written. Otherwise, with fuzzy, it is the closest record at or above JACCARD_THRESHOLD among those that share
    a word with the text. A write that names the record it supersedes asks without fuzzy (tools.memory_record): it
    is a correction, and however alike it reads it is never one more sighting, of the record it names or of any
    other."""
    exact = store.find_record_by_norm(normalize(text), subject)
    if exact is not None:
        return Duplicate("exact", exact["id"], 1.0)
    if not fuzzy:
        return None
    tokens = set(_significant(text))
    if not tokens:
        return None
    closest: Duplicate | None = None
    for candidate in store.fuzzy_candidates(tokens, subject=subject):
        similarity = alike(text, candidate["text"])
        if similarity >= JACCARD_THRESHOLD and (closest is None or similarity > closest.similarity):
            closest = Duplicate("fuzzy", candidate["id"], similarity)
    return closest


def find_repeat(store: "Store", text: str, subject: str | None, *, fuzzy: bool = True
                ) -> tuple[Duplicate | None, Duplicate | None]:
    """What a record with *text*, about to be written in *subject*, repeats: each text once per project (store
    layout 18). First, the record of its own project it repeats, exact or fuzzy: that record takes a sighting and
    nothing new is written. A write with no project counts every project's records here, as it always has. Second,
    only when there is no first and the write has a project: the record of another project, or with no project, that
    it repeats. The new record is written in its own project all the same, so a search there finds it, and is linked
    to that one. Without *fuzzy* only the very same text is a repeat, here or elsewhere (find_duplicate): a write
    that names the record it supersedes."""
    if not subject:
        return find_duplicate(store, text, fuzzy=fuzzy), None
    here = find_duplicate(store, text, fuzzy=fuzzy, subject=subject)
    if here is not None:
        return here, None
    return None, find_duplicate(store, text, fuzzy=fuzzy)


NEAR_FLOOR = 0.5           # the duplicates report's floor (dedup.py): half the distinct terms shared


def nearest_below_bar(store: "Store", text: str, *, floor: float = NEAR_FLOOR, exclude: Iterable[str] = ()
                      ) -> Duplicate | None:
    """The closest record that is not a duplicate, for memory_record's reply: the best share of terms at or above
    *floor* and below the duplicate bar, among the records that share a word with *text*, superseded records and
    the ids in *exclude* left out. The plain share of terms, figures and negating words counted as terms, so a
    record that differs from this one only in a value still shows."""
    own = words(text)
    tokens = set(_significant(text))
    if not own or not tokens:
        return None
    skip = set(exclude)
    best: Duplicate | None = None
    for candidate in store.fuzzy_candidates(tokens):
        if candidate["id"] in skip:
            continue
        similarity = jaccard(own, words(candidate["text"]))
        if floor <= similarity < JACCARD_THRESHOLD and (best is None or similarity > best.similarity):
            record = store.get_record(candidate["id"])
            if record is not None and not record.get("superseded_by"):
                best = Duplicate("near", candidate["id"], similarity)
    return best
