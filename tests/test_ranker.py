"""The ranker: BM25F on one scale for records and journal entries, the tags and subject rules, exact names,
superseded chains, ties, word counts kept up to date, filters, turn passages, the switches, the category
boost and explain."""

import math
import re
import tempfile
import unittest
from collections import Counter
from datetime import timedelta
from unittest import mock

from parsica_chronicle import categories
from parsica_chronicle.engine import Filters, words
from parsica_chronicle.engine.ranker import CATEGORY_BOOST, RankerEngine, names, scored_subject, scored_tags
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import Store, iso, utcnow

from starlette.testclient import TestClient

from parsica_chronicle.app import create_app

from helpers import call, make_config, make_ctx, ok, open_session, record_id

ALL = Filters()
RECORDS = Filters(include_journal=False)


def new_store() -> Store:
    return Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")


def rec(store: Store, text: str, *, kind: str = "fact", source: str = "stated", norm: str | None = None, **fields) -> str:
    return store.insert_record(kind=kind, text=text, text_norm=norm or normalize(text), source=source, **fields)


def enrich(store: Store, table: str, entry_id: str, *, gist: str = "", keywords=(), search_queries=(), tags=None,
           subject=None, added_tags=(), filled_subject=None) -> None:
    entry = store.get_record(entry_id) if table == "record" else store.get_journal(entry_id)
    store.write_enrichment(table, entry_id, gist=gist, keywords="\n".join(keywords),
                           search_queries="\n".join(search_queries),
                           enrichment={"added_tags": list(added_tags), "filled_subject": filled_subject},
                           tags=entry["tags"] if tags is None else tags,
                           subject=entry.get("subject") if subject is None else subject)


def ids(hits) -> list[str]:
    return [h.id for h in hits]


def by_hand(docs: list[dict], query: str, weights: dict, k1: float = 1.2, b: float = 0.75) -> dict:
    """BM25F as Robertson, Zaragoza and Taylor (2004) define it, with the published k1 and b, computed here from
    the fields' own words, independently of the ranker: every doc in *docs* is the whole collection."""
    stems = list(dict.fromkeys(words.stem(t) for t, _, _ in words.tokens(query) if len(t) >= 2))
    counted = [{f: Counter(words.terms(text)) for f, text in d["fields"].items()} for d in docs]
    n_docs = len(docs)
    average = {f: sum(sum(c[f].values()) for c in counted) / n_docs for f in weights}
    out = {}
    for d, c in zip(docs, counted):
        score = 0.0
        for t in stems:
            holding = sum(1 for other in counted if any(other[f][t] for f in weights))
            idf = max(math.log((n_docs - holding + 0.5) / (holding + 0.5)), 1e-6)
            tf = sum(weights[f] * c[f][t] / ((1 - b) + b * sum(c[f].values()) / average[f])
                     for f in weights if c[f][t])
            score += idf * tf * (k1 + 1) / (tf + k1) if tf else 0.0
        out[d["id"]] = score
    return out


class ScoreTests(unittest.TestCase):
    def test_the_score_is_bm25f_as_published(self):
        store = new_store()
        texts = ["the alpha release ships the ranker", "beta notes on the release", "gamma and delta, no release",
                 "alpha alpha alpha beta in a much longer line about many other things entirely"]
        made = [rec(store, t) for t in texts]
        enrich(store, "record", made[1], gist="the alpha gist", keywords=["alpha", "ranker release"],
               search_queries=["When does alpha ship?"])
        docs = []
        for rid, text in zip(made, texts):
            r = store.get_record(rid)
            docs.append({"id": rid, "fields": {"text": text, "gist": r["gist"], "keywords": r["keywords"],
                                               "search_queries": r["search_queries"], "tags": "", "subject": ""}})
        weights = {"text": 1.0, "gist": 2.0, "keywords": 2.0, "search_queries": 3.0, "tags": 1.0, "subject": 1.0}
        expected = by_hand(docs, "alpha ranker release", weights)
        # The formula alone: the category boost ("release" makes the query devops) is tested in CategoryBoostTests.
        hits = RankerEngine(store, category_boost=False).search("alpha ranker release", ALL, 10)
        self.assertEqual(len(hits), 4)
        for hit in hits:
            self.assertAlmostEqual(hit.score, expected[hit.id], places=9)
        self.assertEqual(ids(hits), sorted(expected, key=expected.get, reverse=True))

    def test_records_and_journal_entries_are_scored_on_one_scale(self):
        store = new_store()
        for text in ("the deploy runs on caddy", "the worker drains the queue", "nightly backups go to s3"):
            rec(store, text)
        rid = rec(store, "the hostname moved to the new instance")
        jid, _ = store.insert_journal(kind="note", text="the hostname moved to the new instance", infer_subject=False)
        engine = RankerEngine(store, recency=False)           # the scale itself: a journal entry fades faster by age
        hits = {h.id: h.score for h in engine.search("hostname instance", ALL, 10)}
        self.assertAlmostEqual(hits[rid], hits[jid], places=12)
        self.assertEqual(engine._counts.n, 5)                  # both tables in one collection

    def test_an_entry_found_only_through_words_that_do_not_score_ranks_last(self):
        store = new_store()
        then = iso(utcnow() - timedelta(days=30))
        stamped = rec(store, "notes from the planning file", surface="import", tags=["willow revival", "import"],
                      subject="willow revival")
        real = rec(store, "the willow revival starts in spring", tags=["auto"], created_at=then)
        marked = rec(store, "a line the server ingested", tags=["auto"])
        engine = RankerEngine(store)
        hits = engine.search("willow revival", ALL, 10)
        self.assertEqual([(h.id, h.score > 0) for h in hits], [(real, True), (stamped, False)])
        self.assertEqual(hits[1].score, 0.0)
        self.assertEqual(ids(engine.search("auto", ALL, 10)), [marked, real])    # both by a marker tag: kept, newer first

    def test_a_name_does_not_lift_an_entry_that_scored_nothing(self):
        store = new_store()
        stamped = rec(store, "set x_y before the launch", surface="import", tags=["willow revival", "import"])
        real = rec(store, "the willow revival launch plan")
        for order in (True, False):                         # with the superseded order switched off too
            with self.subTest(supersede_order=order):
                self.assertEqual(ids(RankerEngine(store, supersede_order=order).search("x_y willow", ALL, 10)),
                                 [real, stamped])

    def test_a_chain_does_not_lift_a_version_that_scored_nothing(self):
        store = new_store()
        old = rec(store, "the launch is in march", surface="import", tags=["willow revival", "import"],
                  subject="willow revival")
        new = rec(store, "willow revival moved to april", supersedes=old)
        other = rec(store, "budget notes for the willow revival team, drafted in the spring planning meeting")
        hits = RankerEngine(store).search("willow revival", ALL, 10)
        self.assertEqual(ids(hits), [new, other, old])
        self.assertEqual(hits[2].row["superseded_by"], new)


class CandidateTests(unittest.TestCase):
    def test_an_import_stamp_cannot_crowd_the_text_out_of_the_candidates(self):
        store = new_store()
        for i in range(3):
            rec(store, f"line {i} of the plan file", surface="import", tags=["ranker", "ranker notes", "ranker plan"])
        wanted = rec(store, "the ranker re-scores what FTS5 finds among the entries in the store, written fresh")
        with mock.patch("parsica_chronicle.engine.ranker.CANDIDATES", 2):
            hits = RankerEngine(store).search("ranker", ALL, 10)
        self.assertEqual(hits[0].id, wanted)
        self.assertEqual([h.score for h in hits[1:]], [0.0])                  # one import line, found by its tags


class TagsAndSubjectTests(unittest.TestCase):
    def test_which_tags_and_subject_describe_the_entry(self):
        imported = {"surface": "import", "tags": ["willow revival", "import", "Ranker"], "subject": "willow revival",
                    "enrichment": '{"added_tags": ["ranker"], "filled_subject": null}'}
        self.assertEqual(scored_tags("record", imported), ["Ranker"])
        self.assertEqual(scored_subject("record", imported), "")
        filled = dict(imported, subject="chronicle", enrichment='{"added_tags": [], "filled_subject": "chronicle"}')
        self.assertEqual(scored_subject("record", filled), "chronicle")
        written = {"surface": "chat", "tags": ["auto", "ranker", "people", "bm25"], "subject": "chronicle"}
        self.assertEqual(scored_tags("record", written), ["ranker", "bm25"])
        self.assertEqual(scored_subject("record", written), "chronicle")
        page = {"surface": "code", "system": "page", "tags": ["page", "s_abcd"], "subject": "chronicle"}
        self.assertEqual(scored_tags("record", page), [])
        self.assertEqual(scored_tags("journal", {"tags": ["auto", "handoff-notes"]}), ["handoff-notes"])

    def test_the_import_stamp_is_a_filter_and_not_a_score(self):
        store = new_store()
        stamped = rec(store, "the revival plan names three owners", surface="import",
                      tags=["willow revival", "import"], subject="willow revival")
        tagged = rec(store, "a line with its own tag", tags=["revival"])
        engine = RankerEngine(store)
        self.assertEqual([(h.id, h.score) for h in engine.search("willow", ALL, 10)], [(stamped, 0.0)])
        self.assertEqual(set(ids(engine.search("revival", ALL, 10))), {stamped, tagged})   # its own text still counts
        self.assertEqual(ids(engine.search("owners", Filters(tags=("willow revival",)), 10)), [stamped])

    def test_tags_enrichment_added_count_on_an_imported_record(self):
        store = new_store()
        rid = rec(store, "the plan names three owners", surface="import", tags=["willow revival", "import"],
                  subject="willow revival")
        engine = RankerEngine(store)
        self.assertEqual(engine.search("bm25f", ALL, 10), [])
        enrich(store, "record", rid, tags=["willow revival", "import", "bm25f"], added_tags=["bm25f"])
        self.assertEqual(ids(engine.search("bm25f", ALL, 10)), [rid])

    def test_a_subject_given_to_the_entry_scores(self):
        store = new_store()
        given = rec(store, "the opener floor is three", subject="chronicle")
        stamped = rec(store, "the other floor is two", surface="import", subject="chronicle", tags=["import"])
        filled = rec(store, "the last floor is one", surface="import", tags=["import"])
        enrich(store, "record", filled, subject="chronicle", filled_subject="chronicle")
        hits = RankerEngine(store).search("chronicle", ALL, 10)
        self.assertEqual(set(ids(hits)[:2]), {given, filled})
        self.assertEqual([(h.id, h.score) for h in hits[2:]], [(stamped, 0.0)])     # the import's stamp: last

    def test_a_journal_subject_adds_to_an_entry_a_query_word_found(self):
        # journal_fts has no subject column, so the subject alone cannot find a journal entry (see Suggestions)
        store = new_store()
        with_subject, _ = store.insert_journal(kind="note", text="the bench runs tonight", subject="chronicle")
        without, _ = store.insert_journal(kind="note", text="the bench runs tonight.", infer_subject=False)
        hits = RankerEngine(store).search("chronicle bench", ALL, 10)
        self.assertEqual(ids(hits), [with_subject, without])
        self.assertGreater(hits[0].score, hits[1].score)


class NameTests(unittest.TestCase):
    def test_names_in_a_query(self):
        self.assertEqual(names("PARSICA_IDENTITY_GATE_BYPASS"), ["PARSICA_IDENTITY_GATE_BYPASS"])
        self.assertEqual(names("read docs/GUIDE.md, then memory_search."), ["docs/GUIDE.md", "memory_search"])
        self.assertEqual(names("e.g. the RankerEngine at v1.2.3"), ["RankerEngine", "v1.2.3"])
        self.assertEqual(names("the gate bypass PR #13 session#12 x86"), [])
        self.assertEqual(names("memory_search MEMORY_SEARCH"), ["memory_search"])

    def test_an_entry_holding_the_whole_name_ranks_first(self):
        store = new_store()
        holder = rec(store, "Set PARSICA_IDENTITY_GATE_BYPASS=1 to turn it off")
        loose = rec(store, "parsica identity gate bypass: the identity gate bypass for parsica")
        rec(store, "the gate opens at nine")
        self.assertEqual(ids(RankerEngine(store, exact_names=False).search("PARSICA_IDENTITY_GATE_BYPASS", ALL, 10))[:2],
                         [loose, holder])
        self.assertEqual(ids(RankerEngine(store).search("PARSICA_IDENTITY_GATE_BYPASS", ALL, 10))[:2], [holder, loose])

    def test_a_name_matches_whole_and_in_any_case(self):
        store = new_store()
        upper = rec(store, "call MEMORY_SEARCH with the id")
        longer = rec(store, "memory_search_v2 memory search memory search, never shipped")
        hits = ids(RankerEngine(store).search("memory_search", ALL, 10))
        self.assertEqual(hits[0], upper)
        self.assertIn(longer, hits)


class SupersedeTests(unittest.TestCase):
    def test_a_superseded_record_ranks_right_below_its_replacement(self):
        store = new_store()
        old = rec(store, "the hostname is example.com, hostname hostname")
        other = rec(store, "hostname notes for the cluster")
        new = rec(store, "the hostname is chronicle.example.com", supersedes=old)
        self.assertEqual(ids(RankerEngine(store, supersede_order=False).search("hostname", ALL, 10))[0], old)
        hits = RankerEngine(store).search("hostname", ALL, 10)
        self.assertEqual(ids(hits), [new, old, other])
        self.assertEqual(hits[1].row["superseded_by"], new)

    def test_a_chain_ranks_newest_first_where_its_best_version_did(self):
        store = new_store()
        first = rec(store, "the queue limit is five queue queue queue")
        between = rec(store, "the queue limit is ten", supersedes=first)
        rec(store, "a queue for the archive job, one queue")
        last = rec(store, "the queue limit is twenty", supersedes=between)
        self.assertEqual(ids(RankerEngine(store).search("queue limit", ALL, 10))[:3], [last, between, first])

    def test_a_replacement_the_query_did_not_find_is_not_pulled_in(self):
        store = new_store()
        old = rec(store, "the hostname is example.com")
        rec(store, "moved to chronicle.example.com", supersedes=old)
        hits = RankerEngine(store).search("hostname", ALL, 10)
        self.assertEqual(ids(hits), [old])

    def test_a_filter_keeps_a_replacement_of_another_source_out(self):
        store = new_store()
        old = rec(store, "the deploy key lives in the vault", source="verified", refs=["vault"])
        new = rec(store, "the deploy key lives in the secrets manager", supersedes=old)
        self.assertEqual(ids(RankerEngine(store).search("deploy key", Filters(source="verified"), 10)), [old])
        self.assertEqual(ids(RankerEngine(store).search("deploy key", ALL, 10)), [new, old])


class TieTests(unittest.TestCase):
    def test_on_a_tie_the_entry_written_on_purpose_comes_before_the_ingested_one(self):
        store = new_store()
        then = iso(utcnow() - timedelta(days=3))
        deliberate = rec(store, "the worker runs two jobs at once", norm="a", created_at=then)
        ingested = rec(store, "the worker runs two jobs at once", norm="b", tags=["auto"])
        hits = RankerEngine(store, recency=False).search("worker jobs", ALL, 10)      # a tie, before age counts
        self.assertAlmostEqual(hits[0].score, hits[1].score, places=12)
        self.assertEqual(ids(hits), [deliberate, ingested])

    def test_the_same_search_gives_the_same_order(self):
        store = new_store()
        for i in range(12):
            rec(store, f"the same words in line {i}", norm=f"line {i}")
        engine = RankerEngine(store)
        self.assertEqual(ids(engine.search("same words", ALL, 20)), ids(engine.search("same words", ALL, 20)))


class WordCountTests(unittest.TestCase):
    def counts(self, engine):
        c = engine._counts
        return c.n, dict(+c.holding), list(c.total)

    def test_a_write_from_another_connection_counts_at_the_next_search(self):
        store = new_store()
        rec(store, "the first line")
        engine = RankerEngine(store)
        engine.warm()
        self.assertEqual(engine._counts.n, 1)
        rid = rec(Store(store.db_path), "a zanzibar line written elsewhere")
        self.assertEqual(ids(engine.search("zanzibar", ALL, 10)), [rid])
        self.assertEqual(engine._counts.n, 2)
        self.assertEqual(engine._counts.holding[words.stem("zanzibar")], 1)

    def test_a_redone_enrichment_replaces_the_old_words(self):
        store = new_store()
        rid = rec(store, "the plan for the week")
        engine = RankerEngine(store)
        enrich(store, "record", rid, keywords=["kumquat"])
        self.assertEqual(ids(engine.search("kumquat", ALL, 10)), [rid])
        enrich(store, "record", rid, keywords=["persimmon"])
        self.assertEqual(ids(engine.search("kumquat", ALL, 10)), [])
        self.assertEqual(ids(engine.search("persimmon", ALL, 10)), [rid])
        self.assertNotIn(words.stem("kumquat"), engine._counts.holding)

    def test_counts_kept_up_to_date_equal_counts_built_fresh(self):
        store = new_store()
        engine = RankerEngine(store)
        made = []
        for i in range(30):
            made.append(rec(store, f"line {i} about the ranker and word {i % 7}"))
            if i % 4 == 0:
                store.insert_journal(kind="note", text=f"note {i} on the word counts", tags=[f"t{i % 3}"])
            if i % 5 == 0:
                enrich(store, "record", made[i // 2], keywords=[f"kw{i}", "ranker"], tags=["x", f"y{i}"],
                       added_tags=[f"y{i}"])
            engine.search("ranker word", ALL, 5)
        self.assertEqual(self.counts(engine), self.counts(_fresh(store)))


def _fresh(store):
    engine = RankerEngine(store)
    engine.warm()
    return engine


class FilterTests(unittest.TestCase):
    def test_filters_hold_for_every_hit(self):
        store = new_store()
        then = iso(utcnow() - timedelta(days=30))
        a = rec(store, "the ranker plan", kind="decision", subject="chronicle", tags=["ranker"])
        b = rec(store, "the ranker plan, inferred", source="inferred", subject="storefront", created_at=then)
        jid, _ = store.insert_journal(kind="handoff", text="the ranker plan is approved", subject="chronicle")
        engine = RankerEngine(store)
        self.assertEqual(set(ids(engine.search("ranker plan", ALL, 10))), {a, b, jid})
        self.assertEqual(ids(engine.search("ranker plan", Filters(kinds=("decision",)), 10)), [a])
        self.assertEqual(set(ids(engine.search("ranker plan", Filters(subject="chronicle"), 10))), {a, jid})
        self.assertEqual(ids(engine.search("ranker plan", Filters(source="inferred"), 10)), [b])
        self.assertEqual(ids(engine.search("ranker plan", Filters(tags=("ranker",)), 10)), [a])
        since = iso(utcnow() - timedelta(days=1))
        self.assertEqual(set(ids(engine.search("ranker plan", Filters(since=since), 10))), {a, jid})
        self.assertEqual(set(ids(engine.search("ranker plan", RECORDS, 10))), {a, b})


class TurnTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)
        self.code = "4f1c2b7e-0000-4000-8000-00000000abcd"
        self.reply = ("word " * 400) + "the zanzibar setting lives in deploy/env " + ("more " * 300)
        self.ctx.store.insert_turn(self.code, 1, "where does the setting live?", self.reply)

    def test_a_turn_hit_shows_the_passage_that_matched(self):
        text = ok(self.ctx, "memory_search", session=self.sid, query="zanzibar", include_turns=True)
        self.assertIn(f"{self.code}#1  turn", text)
        reply_line = [line for line in text.splitlines() if line.strip().startswith("reply:")][0]
        self.assertIn("zanzibar setting lives in deploy/env", reply_line)
        self.assertIn("reply: ... word", reply_line)
        self.assertIn(f"more characters; memory_search {self.code}#1 for the whole turn)", reply_line)
        self.assertIn("prompt: where does the setting live?", text)

    def test_a_turns_id_returns_it_whole_live_or_archived(self):
        whole = ok(self.ctx, "memory_search", session=self.sid, query=f"{self.code}#1")
        self.assertIn(self.reply.strip(), whole)
        self.assertNotIn("more characters", whole)
        self.ctx.store.archive_turns(days=0, now=utcnow() + timedelta(seconds=1))
        archived = ok(self.ctx, "memory_search", session=self.sid, query=f"{self.code}#1")
        self.assertIn("archived turn", archived)
        self.assertIn(self.reply.strip(), archived)

    def test_a_turn_id_that_names_no_turn_is_searched_as_words(self):
        rid = record_id(ok(self.ctx, "memory_record", session=self.sid, kind="reference", text="PR#13 merged the ranker",
                           source="verified", refs=["github"]))
        self.assertIn(rid, ok(self.ctx, "memory_search", session=self.sid, query="PR#13"))

    def test_a_turn_and_a_record_with_the_same_words_score_alike(self):
        store = new_store()
        rec(store, "the worker drains the queue")
        rid = rec(store, "zanzibar moved to the new instance")
        store.insert_turn("sess", 1, "", "zanzibar moved to the new instance")
        hits = {h.id: h.score for h in RankerEngine(store).search("zanzibar instance", Filters(include_turns=True), 10)}
        self.assertAlmostEqual(hits[rid], hits["sess#1"], places=12)
        turn = [h for h in RankerEngine(store).search("zanzibar", Filters(include_turns=True), 10) if h.table == "turn"]
        self.assertEqual(turn[0].row["first_match"], {"prompt": None, "reply": 0})


class SwitchTests(unittest.TestCase):
    def test_each_switch_takes_its_part_out(self):
        store = new_store()
        by_keyword = rec(store, "first line")
        enrich(store, "record", by_keyword, keywords=["kumquat"])
        by_tag = rec(store, "second line", tags=["kumquat"])
        by_subject = rec(store, "third line", subject="kumquat")
        everything = set(ids(RankerEngine(store).search("kumquat", ALL, 10)))
        self.assertEqual(everything, {by_keyword, by_tag, by_subject})
        for switch, gone in (("enrichment", by_keyword), ("tags", by_tag), ("subject", by_subject)):
            with self.subTest(switch=switch):
                self.assertEqual(set(ids(RankerEngine(store, **{switch: False}).search("kumquat", ALL, 10))),
                                 everything - {gone})


FORMULA_TEXTS = ["the alpha release ships the ranker", "beta notes on the release", "gamma and delta, no release",
                 "alpha alpha alpha beta in a much longer line about many other things entirely"]


def formula_store(texts=FORMULA_TEXTS, query="alpha ranker release", keywords=("alpha", "ranker release")):
    """Four records, the second enriched, and what BM25F gives each for *query* by hand."""
    store = new_store()
    made = [rec(store, t) for t in texts]
    enrich(store, "record", made[1], gist="the alpha gist", keywords=list(keywords),
           search_queries=["When does alpha ship?"])
    docs = []
    for rid, text in zip(made, texts):
        r = store.get_record(rid)
        docs.append({"id": rid, "fields": {"text": text, "gist": r["gist"], "keywords": r["keywords"],
                                           "search_queries": r["search_queries"], "tags": "", "subject": ""}})
    weights = {"text": 1.0, "gist": 2.0, "keywords": 2.0, "search_queries": 3.0, "tags": 1.0, "subject": 1.0}
    return store, by_hand(docs, query, weights)


# The same shape for the category boost: the query and the first two records share infrastructure (a server and a
# deploy each, two triggers), the third has one trigger of it, which tags nothing, and the long line has none.
BOOST_TEXTS = ["the alpha deploy reached the server", "beta notes on the server deploy", "gamma and delta, one deploy",
               "alpha alpha alpha beta in a much longer line about many other things entirely"]
BOOST_QUERY = "alpha server deploy"


def boost_store():
    return formula_store(BOOST_TEXTS, BOOST_QUERY, ("alpha", "server deploy"))


class CategoryBoostTests(unittest.TestCase):
    def test_an_entry_sharing_the_querys_category_scores_one_point_three_times(self):
        store, expected = boost_store()
        self.assertEqual(categories.tag(BOOST_QUERY), ["infrastructure"])            # "server" and "deploy"
        hits = RankerEngine(store, category_boost=True).search(BOOST_QUERY, ALL, 10)
        boosted = 0
        for hit in hits:
            shares = "infrastructure" in store.get_record(hit.id)["categories"]
            boosted += shares
            self.assertAlmostEqual(hit.score, expected[hit.id] * (CATEGORY_BOOST if shares else 1.0), places=9)
        self.assertEqual((boosted, len(hits)), (2, 4))           # one deploy alone tags nothing; the long line has none
        self.assertEqual(CATEGORY_BOOST, 1.3)

    def test_the_boost_is_off_unless_asked_for(self):
        # Off in the service unless a caller turns it on.
        for store, expected, query in ((*formula_store(), "alpha ranker release"), (*boost_store(), BOOST_QUERY)):
            for hit in RankerEngine(store).search(query, ALL, 10):
                self.assertAlmostEqual(hit.score, expected[hit.id], places=9)

    def test_the_boost_never_lifts_an_entry_that_scored_nothing(self):
        store = new_store()
        stamped = rec(store, "invoice and revenue notes from the planning file", surface="import",
                      tags=["willow revival", "import"], subject="willow revival")
        real = rec(store, "the willow revival starts in spring")
        self.assertIn("business", store.get_record(stamped)["categories"])
        query = "willow revival budget payroll"                   # business too, in words the stamped line lacks
        self.assertEqual(categories.tag(query), ["business"])
        hits = RankerEngine(store, category_boost=True).search(query, ALL, 10)
        self.assertEqual([(h.id, h.score) for h in hits][1], (stamped, 0.0))
        self.assertEqual(hits[0].id, real)


class ExplainTests(unittest.TestCase):
    PART = re.compile(r"([a-z]+) (\d+\.\d+) \(([^)]*)\)")

    def test_the_parts_add_up_to_the_score(self):
        store, _expected = boost_store()
        for i in range(16):                          # enough other entries that every query word scores
            rec(store, f"filler record {i} about the weather in spring")
        hits = RankerEngine(store, category_boost=True).search(BOOST_QUERY, ALL, 10, explain=True)
        self.assertGreater(min(h.score for h in hits), 0.5)
        self.assertEqual(sum("x1.3 for the category" in h.why for h in hits), 2)
        for hit in hits:
            with self.subTest(hit=hit.id):
                self.assertTrue(hit.why.startswith(f"score {hit.score:.2f} from "), hit.why)
                parts = self.PART.findall(hit.why)
                shares = "infrastructure" in store.get_record(hit.id)["categories"]
                self.assertEqual("x1.3 for the category it shares with the query (infrastructure)" in hit.why, shares)
                total = sum(float(n) for _w, n, _fields in parts) * (CATEGORY_BOOST if shares else 1.0)
                self.assertAlmostEqual(total, hit.score, delta=0.01 * len(parts))
        second = next(h for h in hits if store.get_record(h.id)["gist"])
        self.assertRegex(second.why, r"alpha [0-9.]+ \(gist 1, keywords 1, search_queries 1\)")

    def test_without_explain_a_hit_carries_no_why(self):
        store, _expected = formula_store()
        self.assertEqual({h.why for h in RankerEngine(store).search("alpha ranker release", ALL, 10)}, {None})

    def test_the_rules_that_moved_a_hit_are_named(self):
        store = new_store()
        old = rec(store, "the queue limit is five, queue queue")
        new = rec(store, "the queue limit is ten", supersedes=old)
        auto = rec(store, "the queue was drained at noon", tags=["auto"])
        stamped = rec(store, "notes from the planning file", surface="import", tags=["queue limit", "import"],
                      subject="queue limit")
        named = rec(store, "set memory_search to return ten hits from the queue")
        why = {h.id: h.why for h in RankerEngine(store).search("queue limit memory_search", ALL, 10, explain=True)}
        self.assertIn(f"superseded by {new}, so it sits right below it", why[old])
        self.assertIn("written by the server (tagged auto)", why[auto])
        self.assertTrue(why[stamped].startswith("scored nothing"))
        self.assertIn("holds 1 of the query's exact names", why[named])

    def test_a_turn_is_explained_as_one_text(self):
        ctx = make_ctx()
        ctx.store.insert_turn("s_turn", 1, "where is the queue limit set", "the queue limit is in config.py")
        hits = ctx.engine.search("queue limit", Filters(include_turns=True), 10, explain=True)
        turn = next(h for h in hits if h.table == "turn")
        self.assertRegex(turn.why, r"^score [0-9.]+ from queue [0-9.]+ \(turn 2\); limit [0-9.]+ \(turn 2\)$")

    def test_memory_search_shows_why_only_when_asked(self):
        ctx = make_ctx()
        sid = open_session(ctx)
        ok(ctx, "memory_record", session=sid, kind="fact", source="stated", text="the release pipeline goes out at noon")
        plain = ok(ctx, "memory_search", session=sid, query="release pipeline")
        explained = ok(ctx, "memory_search", session=sid, query="release pipeline", explain=True)
        self.assertNotIn("why: ", plain)
        self.assertRegex(explained, r"\n  why: score [0-9.]+ from release [0-9.]+ \(text 1\); pipeline [0-9.]+ \(text 1\); "
                                    r"x1\.000 for its age, 0 days at a half-life of 365 days \(stated\)\n")
        self.assertNotIn("x1.3", explained)                     # the service leaves the category boost off


class ServiceTests(unittest.TestCase):
    def test_the_service_runs_the_ranker_with_its_counts_built_at_start(self):
        config = make_config()
        store = Store(config.db_path)
        rec(store, "the ranker counts words when the service starts")
        app = create_app(config, store)
        self.assertIsInstance(app.state.engine, RankerEngine)
        self.assertEqual(app.state.engine._counts.n, 0)
        with TestClient(app):                                  # runs the lifespan: the counts, then the worker
            self.assertEqual(app.state.engine._counts.n, 1)


class ToolTests(unittest.TestCase):
    def test_memory_search_uses_the_ranker(self):
        ctx = make_ctx()
        sid = open_session(ctx)
        old = record_id(ok(ctx, "memory_record", session=sid, kind="fact", source="stated",
                           text="the hostname is example.com, hostname hostname"))
        new = record_id(ok(ctx, "memory_record", session=sid, kind="fact", source="stated",
                           text="the hostname is chronicle.example.com", supersedes=old))
        text, is_error = call(ctx, "memory_search", session=sid, query="hostname")
        self.assertFalse(is_error)
        self.assertLess(text.index(f"{new}  fact"), text.index(f"{old}  fact"))


if __name__ == "__main__":
    unittest.main()
