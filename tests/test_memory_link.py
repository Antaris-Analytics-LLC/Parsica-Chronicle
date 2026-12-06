"""memory_link, the ninth tool: a session says that one entry supports or challenges another, or undoes a link, the
rule's among them; and the links line search shows under each hit. A live challenge also sets where the two sit in
search (test_link_order.py); a support changes nothing about how search ranks.

Stores are temporary folders only. The fake key below is assembled from parts; it is not a real one.
"""

import re
import unittest

from parsica_chronicle import linkrules
from parsica_chronicle.store import LINK_BASIS_MAX
from parsica_chronicle.tools import TOOL_SPECS

from helpers import fail, make_ctx, ok, open_session, record_id

FAKE_KEY = "sk-" + "ant-" + "api03-" + "Q" * 40          # assembled, not a real key


def link_id(text: str) -> str:
    match = re.search(r"\b(l_[0-9a-f]{10})\b", text)
    assert match, text
    return match.group(1)


class LinkCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(surface="code")
        self.store = self.ctx.store
        self.session = open_session(self.ctx)
        self.claim = self.record("The nightly backup restores cleanly onto a fresh disk.")
        self.proof = self.record("A restore drill on the spare server took 12 minutes and every table matched.")
        self.entry, _stamp = self.store.insert_journal(kind="checkpoint", text="Done: the restore drill.",
                                                       subject="chronicle", session=self.session, surface="code")

    def record(self, text, **fields):
        return record_id(ok(self.ctx, "memory_record", session=self.session, kind="fact", source="stated",
                            text=text, subject="chronicle", **fields))

    def link(self, **args):
        args.setdefault("session", self.session)
        return ok(self.ctx, "memory_link", **args)

    def refuse(self, **args):
        args.setdefault("session", self.session)
        return fail(self.ctx, "memory_link", **args)

    def rows(self) -> int:
        return self.store.stats()["counts"]["links"]


class LinkTests(LinkCase):
    def test_the_reply_says_what_a_challenge_does_to_search(self):
        # An update comes only from the rule; its reply is in test_linkrules.py.
        challenge = self.link(kind="challenges", **{"from": self.proof, "to": self.claim}, source="stated")
        self.assertIn(f"In search, {self.proof} and {self.claim} now sit together.", challenge)

    def test_the_tool_says_what_a_challenge_and_a_support_do_to_search(self):
        description = {spec["name"]: spec["description"] for spec in TOOL_SPECS}["memory_link"]
        self.assertIn("Search shows links under each hit. A live challenge also sets where the two sit in search; a "
                      "support changes nothing about how search ranks.", description)

    def test_a_session_says_one_entry_supports_another(self):
        reply = self.link(kind="supports", **{"from": self.proof, "to": self.claim}, source="verified",
                          basis="the drill restored every table")
        made = link_id(reply)
        self.assertTrue(reply.startswith(f"linked {made}: {self.proof} supports {self.claim} · verified\n"), reply)
        self.assertIn("A link of this kind changes nothing about how search ranks.", reply)
        [link] = self.store.links_for(self.claim)
        self.assertEqual((link["id"], link["kind"], link["from_id"], link["to_id"], link["proposed_by"],
                          link["source"], link["basis"], link["session"], link["surface"]),
                         (made, "supports", self.proof, self.claim, "writer", "verified",
                          "the drill restored every table", self.session, "code"))

    def test_records_and_journal_entries_can_be_linked_and_a_challenge_too(self):
        reply = self.link(kind="challenges", **{"from": self.entry, "to": self.claim}, source="inferred")
        [link] = self.store.links_for(self.entry)
        self.assertEqual((link["id"], link["kind"], link["direction"]), (link_id(reply), "challenges", "from"))

    def test_the_same_link_twice_is_kept_once(self):
        first = link_id(self.link(kind="supports", **{"from": self.proof, "to": self.claim}, source="stated"))
        again = self.link(kind="supports", **{"from": self.proof, "to": self.claim}, source="verified")
        self.assertTrue(again.startswith(f"already linked as {first}: {self.proof} supports {self.claim}, proposed "
                                         "by writer. Nothing new was written."), again)
        self.assertEqual(self.rows(), 1)

    def test_what_a_link_cannot_be_is_refused_and_nothing_is_written(self):
        page = self.store.insert_record(kind="reference", text="A page snapshot.", text_norm="a page snapshot",
                                        source="stated", system="page")
        ends = {"from": self.proof, "to": self.claim}
        for args, said in (
            (dict(kind="updates", **ends, source="stated"), "kind must be supports or challenges"),
            (dict(kind="related", **ends, source="stated"), "kind must be supports or challenges"),
            (dict(kind="supports", **ends), "source is required"),
            (dict(kind="supports", **ends, source="guessed"), "source must be stated, verified or inferred"),
            (dict(kind="supports", to=self.claim, source="stated"), "from is required"),
            (dict(kind="supports", **{"from": self.proof}, source="stated"), "to is required"),
            (dict(kind="supports", **{"from": self.proof, "to": "r_0000000000"}, source="stated"),
             "r_0000000000 is not in the store"),
            (dict(kind="supports", **{"from": self.proof, "to": self.proof}, source="stated"),
             "cannot be linked to itself"),
            (dict(kind="supports", **{"from": page, "to": self.claim}, source="stated"), "is a page snapshot"),
            (dict(kind="supports", **ends, source="stated", basis=f"the key is {FAKE_KEY}"),
             "refused: the basis field contains what looks like"),
            (dict(kind="supports", **ends, source="stated", basis="x" * (LINK_BASIS_MAX + 1)),
             f"the limit is {LINK_BASIS_MAX}"),
        ):
            with self.subTest(said=said):
                self.assertIn(said, self.refuse(**args))
        self.assertEqual(self.rows(), 0)


class UndoTests(LinkCase):
    def test_a_session_undoes_the_rules_link_and_the_rule_never_proposes_it_again(self):
        old = self.record("The retry cap is 10.")
        new = self.record("The retry cap is 20.")
        [rule_link] = self.store.links_for(old)
        reply = self.link(undo=rule_link["id"], basis="two different caps")
        self.assertTrue(reply.startswith(f"undone {rule_link['id']}: {new} updates {old}, proposed by rule. It stays "
                                         "on record, and the rule never proposes it again."), reply)
        undone = self.store.get_link(rule_link["id"])
        self.assertEqual((undone["reversed_by"], undone["reversed_session"], undone["reversed_basis"]),
                         ("writer", self.session, "two different caps"))
        self.assertEqual(linkrules.backfill(self.store)["updates"], 0)
        self.assertEqual(self.rows(), 1)

    def test_an_undo_it_cannot_do_is_refused(self):
        made = link_id(self.link(kind="supports", **{"from": self.proof, "to": self.claim}, source="stated"))
        self.assertIn("undo takes a link's id alone", self.refuse(undo=made, kind="supports"))
        self.assertIn("l_0000000000, which is not a link in the store", self.refuse(undo="l_0000000000"))
        self.link(undo=made)
        self.assertIn(f"{made} was undone already", self.refuse(undo=made))


class SearchTests(LinkCase):
    def search(self, query):
        return ok(self.ctx, "memory_search", session=self.session, query=query)

    def block(self, page, entry_id):
        """The lines of one hit's block in a search reply."""
        start = page.index(entry_id + "  ")
        rest = page[start:]
        return rest.split("\n\n")[0]

    def test_a_hit_lists_its_live_links_from_its_own_side_and_never_an_undone_one(self):
        made = link_id(self.link(kind="supports", **{"from": self.proof, "to": self.claim}, source="verified"))
        page = self.search("restore drill fresh disk tables")
        self.assertIn(f"links: supports {self.claim} (writer, verified)", self.block(page, self.proof))
        self.assertIn(f"links: supported by {self.proof} (writer, verified)", self.block(page, self.claim))
        self.link(undo=made)
        self.assertNotIn("links:", self.search("restore drill fresh disk tables"))

    def test_a_hit_with_many_links_lists_the_newest_three(self):
        others = [self.record(f"Restore drill number {n} on the spare server matched every table.") for n in range(4)]
        for other in others:
            self.link(kind="supports", **{"from": other, "to": self.claim}, source="stated")
        block = self.block(self.search("nightly backup restores cleanly fresh disk"), self.claim)
        line = [part for part in block.splitlines() if "links:" in part][0]
        self.assertEqual(line.count("supported by"), 3)
        self.assertTrue(line.endswith("; 1 more on its page"), line)
        self.assertIn(f"supported by {others[-1]}", line)               # the newest first

    def test_a_support_changes_nothing_about_the_order_of_the_hits(self):
        # A live challenge sets where the two sit (test_link_order.py), and so does an update, which only the rule
        # proposes; no other kind moves a hit (test_link_order.py's OtherKindTests).
        def order(page):
            return re.findall(r"^([rj]_[0-9a-f]{10})  ", page, flags=re.M)

        before = order(self.search("restore drill backup"))
        self.link(kind="supports", **{"from": self.proof, "to": self.claim}, source="stated")
        self.assertEqual(order(self.search("restore drill backup")), before)
        self.assertTrue(before)


if __name__ == "__main__":
    unittest.main()
