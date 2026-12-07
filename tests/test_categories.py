"""Category tags: the frozen rules, tags written with every entry, the backfill when a store opens, the
categories filter on memory_search and the tags shown with each hit."""

import sqlite3
import tempfile
import unittest

from parsica_chronicle import categories
from parsica_chronicle.engine import words
from parsica_chronicle.gates import normalize
from parsica_chronicle.store import SCHEMA_VERSION, Store

from helpers import call, make_ctx, ok, open_session, record_id, rewind


def new_store() -> Store:
    return Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")


def rec(store: Store, text: str, **fields) -> str:
    return store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated", **fields)


EVERYDAY = ("run", "plan", "change", "fit", "work", "note", "test", "set", "check", "build", "make", "good", "new",
            "use", "issue", "call", "eat", "food", "gym", "home", "money", "pay", "bill", "cost", "price", "rate",
            "deal", "order", "sign", "design", "model", "agent", "prompt", "token", "secret", "host", "port", "table",
            "index", "query", "branch", "merge", "function", "module", "library", "client", "user", "seat", "partner",
            "son", "time", "day", "plan", "team", "meeting", "health", "travel", "trip", "car", "phone", "email",
            # words a trigger used to stem to: hosting, pricing, container, dependency, inference, customer,
            # parents, documentation, retrieval, accessibility, authorization, wording, agentic, tokenizer,
            # animation, wedding, embedding, tls, manager, delegate
            "hosted", "priced", "contains", "depends", "inferred", "custom", "parent", "document", "retrieve",
            "access", "author", "words", "agent", "token", "animal", "wed", "embedded", "tl", "managed",
            "delegate")


class RuleTests(unittest.TestCase):
    def test_the_rules_are_twelve_categories_as_categories_2(self):
        self.assertEqual(categories.VERSION, "categories-2")
        self.assertEqual(categories.NAMES, ("code", "infrastructure", "data", "security", "ai", "product", "design",
                                            "writing", "business", "team", "incident", "personal"))
        self.assertEqual(set(categories.PHRASES), set(categories.NAMES))
        self.assertEqual((categories.MAX_TAGS, categories.WORDS_NEEDED), (3, 2))

    def test_every_trigger_belongs_to_one_category_and_every_phrase_has_two_words(self):
        owner: dict[str, str] = {}
        for name in categories.NAMES:
            for trigger in categories.RULES[name]:
                for form in trigger.split("/"):
                    terms = " ".join(words.terms(form))
                    self.assertTrue(terms, form)
                    self.assertEqual(owner.setdefault(terms, name), name, form)
            for phrase in categories.PHRASES[name]:
                self.assertGreaterEqual(len(words.terms(phrase)), 2, phrase)
                self.assertEqual(owner.setdefault(" ".join(words.terms(phrase)), name), name, phrase)

    def test_no_everyday_word_is_a_trigger(self):
        triggers = {" ".join(words.terms(form)) for rules in categories.RULES.values() for trigger in rules
                    for form in trigger.split("/")}
        for word in EVERYDAY:
            with self.subTest(word=word):
                self.assertNotIn(" ".join(words.terms(word)), triggers)

    def test_one_word_tags_nothing_and_two_different_ones_tag(self):
        for text, expected in (
            ("the deploy failed with an error", []),
            ("the nightly backup runs on the server at two", ["infrastructure"]),
            ("fixed a bug in the python cli", ["code"]),
            ("Sam's daughter has a birthday on Sunday", ["personal"]),
            ("AWS bill $4,300", []),                                         # one of infrastructure, one of business
            ("the invoice for $4,300 is paid", ["business"]),                # the dollar figure is a business trigger
            ("I like the plan, let's run with it and change the test", []),  # everyday words sort nothing
            ("", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(categories.tag(text), expected)

    def test_the_forms_of_one_trigger_count_once(self):
        self.assertEqual(categories.hits("the deploy and the deployment"), {"infrastructure": (1, 0)})
        self.assertEqual(categories.tag("we deployed, the deployment deploys"), [])

    def test_one_phrase_is_enough_and_its_words_count_in_order(self):
        self.assertEqual(categories.tag("Open a pull request"), ["code"])
        self.assertEqual(categories.tag("a request to pull"), [])
        self.assertEqual(categories.tag("Root cause: the disk filled up"), ["incident"])
        self.assertEqual(categories.hits("Root cause: the service went down"), {"incident": (0, 2)})

    def test_a_trigger_counts_only_as_a_whole_word(self):
        # Matching substrings would find ai in maintain and paid, api in rapid, ui in build, sql in squelch.
        self.assertEqual(categories.hits("maintain the rapid build, it is paid, squelch the noise"), {})
        self.assertEqual(categories.tag("he deploys to the servers"), ["infrastructure"])

    def test_the_dollar_sign_counts_before_a_figure(self):
        for text, counted in (("$4,300", True), ("costs $ 12", True), ("export PATH=$HOME/bin", False),
                              ("echo ${PATH}", False)):
            with self.subTest(text=text):
                self.assertEqual("business" in categories.hits(text), counted)

    def test_at_most_three_tags_the_most_triggers_first_then_by_name(self):
        text = ("the python repo has a bug; the server deploy and the docker container; the sqlite schema; "
                "the oauth credentials; the claude llm")
        self.assertEqual(categories.hits(text), {"code": (3, 0), "infrastructure": (3, 1), "data": (2, 0),
                                                 "security": (2, 0), "ai": (2, 0)})     # "docker container" is a phrase
        self.assertEqual(categories.tag(text), ["infrastructure", "code", "ai"])

    def test_unknown_names(self):
        self.assertEqual(categories.unknown(["code", "technical"]), ["technical"])


class StoreTests(unittest.TestCase):
    def test_every_write_is_tagged_with_the_rules_that_tagged_it(self):
        store = new_store()
        sid = store.mint_session("chat")["id"]
        rid = rec(store, "the deploy to the server goes out at noon", session=sid)
        jid, _stamp = store.insert_journal(kind="note", text="the invoice for $4,300 is paid", session=sid)
        snapshot = store.insert_record(kind="reference", text="the deploy reached the server", text_norm=f"page:{sid}:x",
                                       source="inferred", tags=["page", sid], session=sid, surface="chat",
                                       system="page")                     # a page snapshot, as layouts before 15 wrote them
        for entry, expected in ((store.get_record(rid), ["infrastructure"]),
                                (store.get_journal(jid), ["business"]),
                                (store.get_record(snapshot), ["infrastructure"])):
            with self.subTest(entry=entry["id"]):
                self.assertEqual((entry["categories"], entry["categories_version"]), (expected, "categories-2"))

    def test_a_schema_4_store_is_tagged_when_it_opens(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(path)
        rid = rec(store, "the deploy to the server goes out at noon")
        jid, _stamp = store.insert_journal(kind="note", text="the invoice for $4,300 is paid")
        rewind(path, 4)

        store = Store(path)
        self.assertEqual(store.stats()["schema_version"], SCHEMA_VERSION)
        self.assertEqual(SCHEMA_VERSION, 26)
        self.assertEqual(store.get_record(rid)["categories"], ["infrastructure"])
        self.assertEqual(store.get_journal(jid)["categories"], ["business"])
        self.assertEqual(store.get_record(rid)["categories_version"], "categories-2")
        self.assertEqual(store.get_record(rid)["text"], "the deploy to the server goes out at noon")      # nothing else moved

    def test_an_entry_tagged_by_other_rules_is_tagged_again(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(path)
        rid = rec(store, "the deploy to the server goes out at noon")
        conn = sqlite3.connect(path)
        conn.execute("UPDATE records SET categories = '[\"food\", \"fitness\"]', categories_version = 'categories-1'")
        conn.commit()
        conn.close()
        store = Store(path)
        record = store.get_record(rid)
        self.assertEqual((record["categories"], record["categories_version"]), (["infrastructure"], "categories-2"))

    def test_stats_count_the_entries_in_each_category(self):
        store = new_store()
        rec(store, "the deploy to the server goes out at noon")
        rec(store, "the docker container on the server crashed")
        store.insert_journal(kind="note", text="the invoice for $4,300 is paid")
        stats = store.stats()["categories"]
        self.assertEqual(stats["version"], "categories-2")
        self.assertEqual(stats["entries"]["infrastructure"], 2)
        self.assertEqual(stats["entries"]["business"], 1)


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)

    def write(self, text: str) -> str:
        return record_id(ok(self.ctx, "memory_record", session=self.sid, kind="fact", source="stated", text=text))

    def test_a_search_can_keep_to_categories(self):
        budget = self.write("deploy notes: the budget and the invoice for the new servers are approved")
        green = self.write("deploy notes: every check on the server is green")
        business = ok(self.ctx, "memory_search", session=self.sid, query="deploy notes", categories=["business"])
        self.assertIn(budget, business)
        self.assertNotIn(green, business)             # not as a hit, and not as the budget record's neighbor
        both = ok(self.ctx, "memory_search", session=self.sid, query="deploy notes",
                  categories=["infrastructure", "Business"])
        self.assertIn(budget, both)
        self.assertIn(green, both)

    def test_a_journal_entry_is_tagged_and_found_by_its_category(self):
        ok(self.ctx, "journal_write", session=self.sid, kind="note", text="the invoice for $4,300 is paid for October")
        text = ok(self.ctx, "memory_search", session=self.sid, query="october", categories=["business"])
        self.assertIn("the invoice for $4,300", text)

    def test_an_unknown_category_is_refused_with_the_list(self):
        text, is_error = call(self.ctx, "memory_search", session=self.sid, query="deploy", categories=["devops"])
        self.assertTrue(is_error)
        self.assertIn("unknown categories devops; the categories-2 categories are code, infrastructure, data", text)

    def test_turns_stay_out_of_a_search_kept_to_categories(self):
        self.ctx.store.insert_turn(self.sid, 1, "how does the deploy pipeline run", "the deploy pipeline runs at noon")
        self.write("deploy notes: the pipeline on the server is green")
        with_turns = ok(self.ctx, "memory_search", session=self.sid, query="deploy pipeline", include_turns=True)
        self.assertIn(f"{self.sid}#1", with_turns)
        kept = ok(self.ctx, "memory_search", session=self.sid, query="deploy pipeline", include_turns=True,
                  categories=["infrastructure"])
        self.assertNotIn(f"{self.sid}#1", kept)

    def test_each_hit_shows_its_categories(self):
        rid = self.write("the deploy to the server goes out at noon")
        text = ok(self.ctx, "memory_search", session=self.sid, query="deploy server")
        block = text[text.index(rid):]
        self.assertIn("\n  categories: infrastructure", block)


if __name__ == "__main__":
    unittest.main()
