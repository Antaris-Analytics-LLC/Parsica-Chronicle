"""The ingest writer and the duplicate check, held to what a person expects of a memory: who did what to whom is
part of a fact, the judge compares a record only with records of its own project, nothing a crash interrupts is
lost, each text is a record once in each project, and no record the model returns is dropped. A stretch is read
once: its receipt goes in with it, and nothing else says it was read. Through the normal tools and the worker, on a
temporary store and a fake model; no network."""

import functools
import logging
import re
import sqlite3
import threading
import unittest
from datetime import timedelta
from unittest import mock

from parsica_chronicle import enrich, hooks, importer, linkcheck, linkrules, mirror, tools
from parsica_chronicle.gates import JACCARD_THRESHOLD, alike, same_order
from parsica_chronicle.hooks import hook_start
from parsica_chronicle.llm import Reply, Result
from parsica_chronicle.store import SCHEMA_VERSION, IngestDone, Store, StoreError, iso, normalize, utcnow
from parsica_chronicle.worker import THINKING_CUTS, Worker

from fakes import KEY_A, FakeTransport, by_job, good_output, ingest_output, ok_reply, refusal
from helpers import BACKGROUND, fail, make_ctx, ok, open_session, record_id, rewind

hook_turn = functools.partial(hooks.hook_turn, background=True)

UUID = "5a4b3c2d-1e0f-4a9b-8c7d-6e5f4a3b2c1d"
FORWARD = "Cedar sends encrypted nightly billing backups to Juniper."
REVERSED = "Juniper sends encrypted nightly billing backups to Cedar."
# Seven terms, and the two that change places stand two apart: where a share of the pairs first let a reversal through.
NEAR = "Cedar pays Juniper for encrypted nightly billing backups."
NEAR_REVERSED = "Juniper pays Cedar for encrypted nightly billing backups."
# A record of ordinary length: the reversal is one pair among many.
LONG = ("The storefront billing policy for enterprise accounts under the annual contract requires Juniper to pay "
        "Cedar before reconciliation.")
LONG_REVERSED = LONG.replace("Juniper to pay Cedar", "Cedar to pay Juniper")
# Three payers. The second and the third read 88% alike; the first shares too little with either to be a repeat.
PORTAGE = "Portage pays the enterprise hosting invoice."
JUNIPER = ("Juniper pays the enterprise hosting invoice for the storefront annual contract before reconciliation, "
           "through the regional billing office, every quarter in arrears.")
CYPRESS = JUNIPER.replace("Juniper", "Cypress")
SHARED = "Invoices are numbered by year, then by a four digit counter."
RETRIES = "The worker retries a failed job four times before giving up on it."
RETRIES_AGAIN = "The worker retries a failed job four times before it gives up."
TEN = "The ingest cap is 10 records."
TWENTY = "The ingest cap is 20 records."
LOST = "the power went out"

for name in ("parsica_chronicle.worker", "parsica_chronicle.tools"):     # the crashes below are on purpose
    logging.getLogger(name).addHandler(logging.NullHandler())
    logging.getLogger(name).propagate = False


def hook(event, **fields):
    return {"session_id": UUID, "cwd": "/home/user/storefront", "hook_event_name": event, **fields}


class OrderTests(unittest.TestCase):
    """The fuzzy duplicate check asks for the shared terms in the same order."""

    def setUp(self):
        self.ctx = make_ctx()
        self.sid = open_session(self.ctx)

    def record(self, text, **args):
        return ok(self.ctx, "memory_record", session=self.sid, kind="fact", source="stated", text=text, **args)

    def test_reversed_actors_are_two_facts_through_memory_record(self):
        first = record_id(self.record(FORWARD))
        reply = self.record(REVERSED)
        self.assertNotIn("already in the store", reply)
        second = record_id(reply)
        self.assertNotEqual(first, second)
        self.assertEqual(self.ctx.store.stats()["counts"]["records"], 2)
        found = ok(self.ctx, "memory_search", session=self.sid, query="who sends billing backups to Cedar")
        self.assertIn(second, found)

    def test_the_measure(self):
        self.assertFalse(same_order(FORWARD, REVERSED))
        self.assertEqual(alike(FORWARD, REVERSED), 0.0)
        self.assertTrue(same_order(FORWARD, FORWARD.rstrip(".")))
        self.assertEqual(alike("Alice pays Bob for the hosting.", "Bob pays Alice for the hosting."), 0.0)
        self.assertTrue(same_order("one", "two"))                               # nothing shared: nothing out of order
        # A clause moved is another order too: the second is kept, and the judge can call it a repeat.
        self.assertEqual(alike("Deploys run from the build box every night.",
                               "Every night, deploys run from the build box."), 0.0)

    def test_a_reversal_is_two_facts_at_any_length(self):
        """The order is a yes or a no. A share of the pairs that kept their order let a reversal through from seven
        terms up, and any two terms changing places in a text of ordinary length."""
        for forward, reversed_ in ((NEAR, NEAR_REVERSED), (LONG, LONG_REVERSED)):
            with self.subTest(forward=forward):
                self.assertFalse(same_order(forward, reversed_))
                self.assertEqual(alike(forward, reversed_), 0.0)
        names = [f"service{n:02d}" for n in range(1, 31)]               # thirty terms, the first and the last swapped
        swapped = [names[-1]] + names[1:-1] + [names[0]]
        self.assertEqual(alike(" calls ".join(names), " calls ".join(swapped)), 0.0)
        first = record_id(self.record(LONG))
        reply = self.record(LONG_REVERSED)
        self.assertNotIn("already in the store", reply)
        self.assertNotEqual(record_id(reply), first)
        self.assertEqual(self.ctx.store.get_record(first)["sighting_count"], 1)

    def test_a_term_said_more_often_is_another_order(self):
        once = "Cedar pays Juniper for the hosting."
        twice = "Cedar pays Juniper for the hosting, and Juniper pays Cedar."
        self.assertFalse(same_order(once, twice))
        self.assertEqual(alike(once, twice), 0.0)
        self.assertGreaterEqual(alike(once, "Cedar pays Juniper for hosting"), JACCARD_THRESHOLD)   # said as often

    def correct(self, original, correction):
        """Write *original*, then *correction* naming it in supersedes: the correction is its own record, with the
        link, and the original counts no sighting."""
        store = self.ctx.store
        first = record_id(self.record(original))
        reply = self.record(correction, supersedes=first)
        self.assertNotIn("already in the store", reply)
        second = record_id(reply)
        self.assertNotEqual(second, first)
        self.assertIn(f"{first} is now superseded by {second}", reply)
        self.assertEqual(store.get_record(second)["supersedes"], first)
        self.assertEqual(store.get_record(first)["sighting_count"], 1)
        self.assertEqual(store.sightings(first), [])
        self.assertIn(second, ok(self.ctx, "memory_search", session=self.sid, query=correction))

    def test_a_correction_the_other_way_round_is_written_never_counted(self):
        self.correct(LONG, LONG_REVERSED)

    def test_a_correction_one_small_word_apart_is_written_never_counted(self):
        """A write that names the record it supersedes is a correction of it, however alike the two read: here
        every term is shared, in the same order."""
        self.correct(LONG, LONG.replace("before reconciliation", "after reconciliation"))

    def test_a_correction_is_never_a_sighting_of_a_third_record(self):
        """A write that names the record it supersedes says something else than every record that only reads like
        it. Here a third record reads 88% like the correction and differs in the one word that matters: the
        correction is written with its link, and the third record is left exactly as it was."""
        store = self.ctx.store
        portage = record_id(self.record(PORTAGE))
        juniper = record_id(self.record(JUNIPER))
        self.assertNotEqual(juniper, portage)
        self.assertGreaterEqual(alike(CYPRESS, JUNIPER), JACCARD_THRESHOLD)      # with no record named, a sighting
        reply = self.record(CYPRESS, supersedes=portage)
        self.assertNotIn("already in the store", reply)
        cypress = record_id(reply)
        self.assertNotIn(cypress, (portage, juniper))
        self.assertIn(f"{portage} is now superseded by {cypress}", reply)
        self.assertEqual(store.get_record(cypress)["supersedes"], portage)
        third = store.get_record(juniper)
        self.assertEqual((third["sighting_count"], third["supersedes"]), (1, None))
        self.assertEqual(store.sightings(juniper), [])
        self.assertIn(cypress, ok(self.ctx, "memory_search", session=self.sid, query="Cypress pays the invoice"))
        self.assertEqual(store.stats()["counts"]["records"], 3)

    def test_the_same_text_again_naming_a_record_still_sets_the_link(self):
        """What stays: the very same text written again with supersedes is the repeat it always was, counted on
        the session's own earlier record, which takes the link."""
        store = self.ctx.store
        portage = record_id(self.record(PORTAGE))
        juniper = record_id(self.record(JUNIPER))
        reply = self.record(JUNIPER, supersedes=portage)
        self.assertIn(f"already in the store as {juniper} (the same text)", reply)
        self.assertIn(f"{juniper} now supersedes {portage}", reply)
        self.assertEqual(store.get_record(juniper)["supersedes"], portage)
        self.assertEqual(store.stats()["counts"]["records"], 2)

    def test_the_same_text_naming_itself_counts_nothing(self):
        first = record_id(self.record(LONG))
        reply = self.record(LONG, supersedes=first)
        self.assertIn("Nothing was written and nothing was counted", reply)
        self.assertIn("a record cannot supersede itself", reply)
        record = self.ctx.store.get_record(first)
        self.assertEqual((record["sighting_count"], record["supersedes"]), (1, None))
        self.assertEqual(self.ctx.store.stats()["counts"]["records"], 1)

    def test_only_a_small_word_apart_and_no_record_named_is_still_a_sighting(self):
        """The limit docs/features.md states: the check sets the most common small words aside."""
        first = record_id(self.record(LONG))
        again = self.record(LONG.replace("before reconciliation", "after reconciliation"))
        self.assertIn(f"already in the store as {first} (nearly the same text", again)

    def test_a_short_text_a_small_word_apart_is_still_a_sighting(self):
        """The limit docs/features.md states, on a text short enough that it holds the limit itself: the long text above
        is one sighting even with before and after counted as words, since one word apart among many stays over the bar.
        Here the four words left are the whole text."""
        first = record_id(self.record("The deploy runs before the nightly backup."))
        again = self.record("The deploy runs after the nightly backup.")
        self.assertIn(f"already in the store as {first} (nearly the same text", again)

    def test_an_inflected_reversal_is_two_facts(self):
        """The order check reads the terms as the duplicate check stems them. Read as written, "backups" and "backup"
        are two words, so the pair that changed places is shared by neither text, and a reversal said in other forms of
        its words passed as one fact."""
        first = record_id(self.record("The deploy job copies the backups into the archives."))
        reply = self.record("The deploy job copied the archive into the backup.")
        self.assertNotIn("already in the store", reply)
        self.assertNotEqual(record_id(reply), first)

    def test_a_contracted_not_is_not_and_a_long_text_written_both_ways_is_one_record(self):
        """A contracted not ("isn't") counts as not. Counted apart, "is not" and "isn't" are a negating word apart, and
        a long text written once each way was two records, which the bar alone would have kept as one."""
        text = ("The storefront billing export {} part of the nightly backup set for enterprise accounts under the "
                "annual contract, so restores of the export run by hand from the regional vault.")
        first = record_id(self.record(text.format("is not")))
        again = self.record(text.format("isn't"))
        self.assertIn(f"already in the store as {first} (nearly the same text", again)
        self.assertEqual(self.ctx.store.stats()["counts"]["records"], 1)

    def test_what_the_check_still_catches(self):
        first = record_id(self.record("The worker retries a failed job four times before giving up on it."))
        again = self.record("The worker retries a failed job four times before it gives up.")
        self.assertIn(f"already in the store as {first} (nearly the same text", again)
        self.assertIn(f"already in the store as {first} (the same text)",
                      self.record("The worker retries a failed job four times before giving up on it"))

    def test_negation_and_a_changed_number_stay_two_facts(self):
        passed = record_id(self.record("The restore test passed on staging."))
        failed = self.record("The restore test did not pass on staging.")
        self.assertIn(f"challenges {passed}", failed)
        ten = record_id(self.record("The ingest cap is 10 records."))
        twenty = self.record("The ingest cap is 20 records.")
        self.assertIn(f"updates {ten}", twenty)


class IngestOrderTests(unittest.TestCase):
    """The order check in the background work too, and the judge stays in the session's project."""

    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        hook_start(self.store, hook("SessionStart"))
        for i in range(1, 11):
            hook_turn(self.store, hook("UserPromptSubmit", prompt=f"step {i}"))
            hook_turn(self.store, hook("Stop", last_assistant_message=f"Step {i} is in."))

    def run_with(self, transport):
        worker = Worker(self.store, self.ctx.config, transport, poll_seconds=0.05)
        while worker.run_once():
            pass
        worker.stop(timeout=1)
        return transport

    def auto_texts(self):
        return sorted(r["text"] for r in self.store.records_recent(limit=50) if "auto" in r["tags"])

    def test_both_directions_in_one_reply_are_both_written(self):
        self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", FORWARD), ("fact", REVERSED)))))
        self.assertEqual(self.auto_texts(), sorted([FORWARD, REVERSED]))

    def test_a_long_reversal_in_one_reply_keeps_both(self):
        self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", LONG), ("fact", LONG_REVERSED),
                                                                         ("fact", NEAR), ("fact", NEAR_REVERSED)))))
        self.assertEqual(self.auto_texts(), sorted([LONG, LONG_REVERSED, NEAR, NEAR_REVERSED]))

    def test_a_long_reversal_of_a_stored_record_is_written_and_judged(self):
        stored = self.store.insert_record(kind="fact", text=LONG, text_norm=normalize(LONG), source="stated",
                                          subject="storefront")
        transport = self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", LONG_REVERSED)))))
        self.assertEqual(self.auto_texts(), [LONG_REVERSED])
        self.assertEqual(self.store.get_record(stored)["sighting_count"], 1)
        [call] = [c for c in transport.calls if mirror.JUDGE_MARK in c["user"]]
        self.assertIn(", project storefront, written on purpose): " + LONG, call["user"])

    def test_a_reversal_of_a_stored_record_is_written_and_judged(self):
        self.store.insert_record(kind="fact", text=FORWARD, text_norm=normalize(FORWARD), source="stated",
                                 subject="storefront")
        transport = self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", REVERSED)))))
        self.assertEqual(self.auto_texts(), [REVERSED])
        [call] = [c for c in transport.calls if mirror.JUDGE_MARK in c["user"]]
        self.assertIn(", project storefront, written on purpose): " + FORWARD, call["user"])

    def test_a_stretch_writes_its_projects_own_record_beside_another_projects(self):
        """Each text once per project, in the background work: the same words, a record of another project, are written
        again here."""
        other = put(self.store, FORWARD, "billing")
        self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", FORWARD)))))
        [mine] = [r for r in self.store.records_recent(limit=50) if "auto" in r["tags"]]
        self.assertEqual((mine["text"], mine["subject"]), (FORWARD, "storefront"))
        self.assertEqual(related(self.store, mine["id"]),
                         [(other, "rule", f"the same text as {other}, a record of project billing")])
        self.assertEqual(self.store.sightings(other), [])

    def stale_look(self):
        """The look the writer takes before its transaction sees nothing another write has just stored; the look
        inside the transaction sees the store as it is."""
        look = mirror.find_repeat

        def find(store, text, subject, **more):
            return look(store, text, subject, **more) if not isinstance(store, Store) else (None, None)
        return mock.patch.object(mirror, "find_repeat", find)

    def test_words_another_project_stored_in_the_meantime_get_their_link_inside_the_stretchs_write(self):
        """In the background work, the stretch looks again inside its own transaction."""
        other = self.store.insert_record(kind="fact", text=FORWARD, text_norm=normalize(FORWARD), source="stated",
                                         subject="billing")
        with self.stale_look():
            self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", FORWARD)))))
        [mine] = [r for r in self.store.records_recent(limit=50) if "auto" in r["tags"]]
        self.assertEqual((mine["text"], mine["subject"]), (FORWARD, "storefront"))
        self.assertEqual([link["other"] for link in self.store.links_for(mine["id"]) if link["kind"] == "related"],
                         [other])

    def test_words_this_project_stored_in_the_meantime_take_a_sighting_inside_the_stretchs_write(self):
        near = "The worker retries a failed job four times before giving up on it."
        stored = self.store.insert_record(kind="fact", text=near, text_norm=normalize(near), source="stated",
                                          subject="storefront")
        with self.stale_look():
            self.run_with(FakeTransport(default=by_job(ingest=ingest_output(
                ("fact", "The worker retries a failed job four times before it gives up.")))))
        self.assertEqual(self.auto_texts(), [])                         # nearly the same text: not a second record
        [sighting] = self.store.sightings(stored)
        self.assertEqual((sighting["how"], self.store.get_record(stored)["sighting_count"]), ("fuzzy", 2))

    def test_the_judge_is_never_shown_another_projects_record(self):
        other = self.store.insert_record(kind="fact", text=FORWARD, text_norm=normalize(FORWARD),
                                         source="stated", subject="billing")
        transport = self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", REVERSED)))))
        calls = [c for c in transport.calls if mirror.JUDGE_MARK in c["user"]]
        self.assertFalse(any(other in c["user"] for c in calls))
        self.assertEqual(self.auto_texts(), [REVERSED])


def put(store, text, subject, **fields):
    return store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="stated", subject=subject,
                               **fields)


def related(store, record_id):
    """A record's related links, as (the other record, who proposed it, why)."""
    return [(link["other"], link["proposed_by"], link["basis"]) for link in store.links_for(record_id)
            if link["kind"] == "related"]


class ProjectTests(unittest.TestCase):
    """Each text once per project. The same words in a second project are that project's own record, linked to the
    first, so a search there finds them; within a project they are one record, as before."""

    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        self.sid = open_session(self.ctx)

    def record(self, text, subject=None):
        args = {"subject": subject} if subject else {}
        return ok(self.ctx, "memory_record", session=self.sid, kind="fact", source="stated", text=text, **args)

    def search(self, query, subject):
        return ok(self.ctx, "memory_search", session=self.sid, query=query, subject=subject)

    def test_the_same_text_in_a_second_project_is_its_own_record_linked_to_the_first(self):
        first = record_id(self.record(SHARED, "billing"))
        reply = self.record(SHARED, "storefront")
        self.assertNotIn("already in the store", reply)
        second = record_id(reply)
        self.assertNotEqual(first, second)
        basis = f"the same text as {first}, a record of project billing"
        self.assertIn(f"linked as related, for browsing: {basis}. This record is project storefront's own", reply)
        self.assertEqual(related(self.store, second), [(first, "rule", basis)])
        self.assertIn(second, self.search("invoices numbered by year", "storefront"))
        self.assertIn(first, self.search("invoices numbered by year", "billing"))
        counts = (self.store.get_record(first)["sighting_count"], self.store.get_record(second)["sighting_count"])
        self.assertIn(f"already in the store as {second} (the same text)", self.record(SHARED, "storefront"))
        self.assertEqual((self.store.get_record(first)["sighting_count"],
                          self.store.get_record(second)["sighting_count"]), (counts[0], counts[1] + 1))
        third = record_id(self.record(SHARED, "ops"))
        self.assertEqual([other for other, _hand, _why in related(self.store, third)], [first])   # the first of all

    def test_nearly_the_same_text_in_another_project_is_linked_with_its_share(self):
        first = record_id(self.record(RETRIES, "billing"))
        second = record_id(self.record(RETRIES_AGAIN, "storefront"))
        self.assertNotEqual(first, second)
        [(other, hand, why)] = related(self.store, second)
        self.assertEqual((other, hand), (first, "rule"))
        self.assertRegex(why, rf"^nearly the same text \(\d+% of the words\) as {first}, a record of project billing$")

    def test_a_write_with_no_project_counts_every_project_as_before(self):
        first = record_id(self.record(SHARED, "billing"))
        self.assertIn(f"already in the store as {first} (the same text)", self.record(SHARED))

    def test_a_record_with_no_project_and_a_projects_record_are_two(self):
        loose = record_id(self.record(SHARED))
        kept = record_id(self.record(SHARED, "billing"))
        self.assertNotEqual(loose, kept)
        self.assertEqual(related(self.store, kept),
                         [(loose, "rule", f"the same text as {loose}, a record with no project")])

    def test_the_store_keeps_a_text_once_in_each_project(self):
        for subject in ("billing", "storefront", None):
            put(self.store, SHARED, subject)
        for subject in ("billing", None):                       # the records with no project count as one project
            with self.assertRaises(sqlite3.IntegrityError):
                put(self.store, SHARED, subject)

    def test_a_stretch_whose_text_its_project_stored_meanwhile_is_sighted_in_that_project(self):
        billing = put(self.store, SHARED, "billing")
        mine = put(self.store, SHARED, "storefront")             # another write stored it while the stretch was read
        ref = f"turns:{UUID}#1-10"
        fields = {"kind": "fact", "text": SHARED, "text_norm": normalize(SHARED), "source": "inferred",
                  "subject": "storefront", "tags": ["auto"], "session": UUID, "surface": "code", "refs": [ref]}
        written, sighted, _linked = self.store.write_ingest([fields], [])
        self.assertEqual((written, sighted), ([], 1))
        self.assertEqual([s["refs"] for s in self.store.sightings(mine)], [[ref]])
        self.assertEqual(self.store.sightings(billing), [])

    def test_a_layout_16_store_takes_the_project_rule_and_keeps_every_record(self):
        for text, subject in ((SHARED, "billing"), (FORWARD, None), (REVERSED, "storefront")):
            put(self.store, text, subject)
        path = self.ctx.config.db_path
        rewind(path, 16)                         # layout 16: each text once in the whole store (records_text_norm)
        conn = sqlite3.connect(path)
        before = conn.execute("SELECT * FROM records ORDER BY rid").fetchall()
        conn.close()
        moved = Store(path)
        conn = sqlite3.connect(path)
        try:
            self.assertEqual(conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0], "26")
            names = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'records'")}
            self.assertIn("records_text_project", names)
            self.assertNotIn("records_text_norm", names)
            self.assertEqual(conn.execute("SELECT * FROM records ORDER BY rid").fetchall(), before)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            conn.close()
        put(moved, SHARED, "storefront")                          # a second project's record of the same text

    def test_a_newer_store_is_refused_before_anything_is_written_in_it(self):
        """The version is read first. A store from a newer build is left exactly as it was found."""
        path = self.ctx.config.db_path
        conn = sqlite3.connect(path)
        conn.execute("DROP INDEX records_created")            # a newer layout without two things this build makes
        conn.execute("DROP TABLE ingest_receipts")
        conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION + 1),))
        conn.commit()
        before = conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        conn.close()
        with self.assertRaises(StoreError) as refused:
            Store(path)
        self.assertIn("refusing to open it", str(refused.exception))
        conn = sqlite3.connect(path)
        try:
            self.assertEqual(conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall(), before)
        finally:
            conn.close()

    def test_the_old_index_an_older_build_put_back_is_taken_out_at_every_start(self):
        """The other way round: a build from before this layout runs its own SCHEMA before it refuses a moved store, and
        so puts back the index of the old rule. No move runs again at this layout, so it goes at every start."""
        put(self.store, SHARED, "billing")
        path = self.ctx.config.db_path
        conn = sqlite3.connect(path)
        conn.execute("CREATE UNIQUE INDEX records_text_norm ON records(text_norm)")     # as that build leaves it
        conn.commit()
        conn.close()
        with self.assertRaises(sqlite3.IntegrityError):         # what the index does while it is there
            put(self.store, SHARED, "storefront")
        reopened = Store(path)
        conn = sqlite3.connect(path)
        try:
            names = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'records'")}
        finally:
            conn.close()
        self.assertNotIn("records_text_norm", names)
        self.assertIn("records_text_project", names)
        self.assertEqual(reopened.stats()["schema_version"], SCHEMA_VERSION)
        put(reopened, SHARED, "storefront")                      # a second project's record of the same text
        self.assertEqual(reopened.stats()["counts"]["records"], 2)

    def test_a_project_filled_in_at_opening_never_puts_a_text_twice_in_it(self):
        self.store.register_session("s-late", "code")
        kept = put(self.store, SHARED, "storefront")
        loose = put(self.store, SHARED, None, session="s-late")
        other = put(self.store, FORWARD, None, session="s-late")
        self.store.set_session_subject("s-late", "storefront")
        reopened = Store(self.ctx.config.db_path)                 # the projects are filled in as the store opens
        self.assertIsNone(reopened.get_record(loose)["subject"])  # its words are storefront's record already
        self.assertEqual((reopened.get_record(other)["subject"], reopened.get_record(kept)["subject"]),
                         ("storefront", "storefront"))

    def test_a_project_filled_in_at_opening_knows_its_text_in_other_case_spacing_or_with_a_final_period(self):
        """The test above writes one text twice, so it passes whether the fill looks a text up by its words as written
        or by their normal form. Here the project's record and the one with no project differ in case, in spacing, in a
        final period, and in all three. Each pair is one text to the store (one text_norm), so each record with no
        project keeps none. A fill that looked by the words as written would give each the project, which the rule of
        one text in a project once refuses, and the store would not open at all."""
        self.store.register_session("s-late", "code")
        pairs = []
        for kept_text, loose_text in (
                ("Invoices are numbered by year.", "INVOICES ARE NUMBERED BY YEAR."),                    # case
                ("Refunds post each night at two.", "Refunds  post\teach night\n at two. "),             # spacing
                ("The ledger closes on the last Friday", "The ledger closes on the last Friday."),       # a period
                ("Cedar keeps the spare keys.", "  cedar KEEPS\nthe   spare keys")):                     # all three
            with self.subTest(loose=loose_text):
                self.assertNotEqual(kept_text, loose_text)
                self.assertEqual(normalize(kept_text), normalize(loose_text))
            pairs.append((put(self.store, kept_text, "storefront"),
                          put(self.store, loose_text, None, session="s-late"), loose_text))
        other = put(self.store, FORWARD, None, session="s-late")
        self.store.set_session_subject("s-late", "storefront")
        reopened = Store(self.ctx.config.db_path)                 # it opens: no text is put in the project twice
        for kept, loose, loose_text in pairs:
            with self.subTest(loose=loose_text):
                self.assertEqual(reopened.get_record(kept)["subject"], "storefront")
                self.assertIsNone(reopened.get_record(loose)["subject"])
                self.assertEqual(reopened.get_record(loose)["text"], loose_text)      # and its words are as written
        self.assertEqual(reopened.get_record(other)["subject"], "storefront")         # the free one is filled
        with reopened.connect() as conn:
            self.assertEqual(reopened._fill_projects(conn), 0)                        # and a later start fills nothing

    def test_enrichment_never_moves_a_record_into_a_project_that_has_its_words(self):
        ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        store = ctx.store
        put(store, SHARED, "storefront")
        loose, free = put(store, SHARED, None), put(store, FORWARD, None)
        for target in (loose, free):
            store.queue_job("enrich", f"record:{target}")
        worker = Worker(store, ctx.config, FakeTransport(
            default=lambda model, user: ok_reply(model, good_output(subject="storefront"))), poll_seconds=0.05)
        while worker.run_once():
            pass
        worker.stop(timeout=1)
        self.assertEqual([job["state"] for job in store.jobs(kind="enrich")], ["done", "done"])
        self.assertIsNone(store.get_record(loose)["subject"])
        self.assertIsNone(store.entry_for_enrich("record", loose)["enrichment"].get("filled_subject"))
        self.assertEqual(store.get_record(free)["subject"], "storefront")


    def described(self, record_id, **reply):
        """Apply an enrichment to a record as the worker does, from the fake model's reply."""
        store = self.store
        entry = store.entry_for_enrich("record", record_id)
        known = store.known_subjects()
        data = enrich.validator(known, entry["text"])(good_output(**reply))
        return enrich.apply(store, entry, Result(model="claude-haiku-5-5", requested_model="claude-haiku-5-5",
                                                 data=data), effort="low")

    def test_an_enrichment_done_again_keeps_its_other_fields_when_the_record_cannot_lose_its_project(self):
        """With one writer: an enrichment gave the record a project. The same words were then written with no project.
        The enrichment done again names no project, so the record would go back to none, where its words are a record
        already: it stays, and the rest of the enrichment is written."""
        put(self.store, FORWARD, "storefront")                           # so the project is one in use
        loose = put(self.store, SHARED, None)
        self.assertEqual(self.described(loose, subject="storefront")["filled_subject"], "storefront")
        self.assertEqual(self.store.get_record(loose)["subject"], "storefront")
        put(self.store, SHARED, None)                                    # the same words, with no project
        stored = self.described(loose, subject="", gist="Invoice numbers run by year and a counter.")
        record = self.store.get_record(loose)
        self.assertEqual((record["subject"], record["gist"]),
                         ("storefront", "Invoice numbers run by year and a counter."))
        self.assertEqual(stored["filled_subject"], "storefront")         # still one an enrichment may fill again
        self.assertEqual(self.store.entry_for_enrich("record", loose)["enrichment"]["filled_subject"], "storefront")

    def test_an_enrichment_keeps_its_other_fields_when_its_project_was_taken_in_the_meantime(self):
        """With two writers: the look before the write saw the project free, and another write put the same words there
        before the enrichment landed. The check that counts is the one inside the write."""
        loose = put(self.store, SHARED, None)
        put(self.store, SHARED, "storefront")
        with mock.patch.object(Store, "text_taken", lambda self, record_id, subject: False):    # the stale look
            stored = self.described(loose, subject="storefront", gist="Invoice numbers run by year and a counter.")
        record = self.store.get_record(loose)
        self.assertEqual((record["subject"], record["gist"]), (None, "Invoice numbers run by year and a counter."))
        self.assertIsNone(stored["filled_subject"])
        self.assertTrue(record["enriched_at"])


class TogetherTests(unittest.TestCase):
    """What the store holds is looked at, and the record or the sighting written, in one transaction. Two seats writing
    one text at the same moment come one before the other, never between a look and its write: neither write fails, and
    neither misses the sighting or the link the other calls for."""

    def setUp(self):
        self.ctx = make_ctx()
        self.store = self.ctx.store
        self.sid = open_session(self.ctx)

    def record(self, text, subject):
        return ok(self.ctx, "memory_record", session=self.sid, kind="fact", source="stated", text=text,
                  subject=subject)

    def together(self, first, second):
        """Run *first*, and *second* in the moment right after the first one has looked at the store and before its
        write has landed: two seats at the same moment. The first waits there until the second has looked too, or
        for a while when the second cannot look (it is kept out until the first one's write is in). Returns what
        each gave back, an error among them if one was raised."""
        look_tool, look_import = tools.find_repeat, importer.find_repeat
        first_looked, second_looked = threading.Event(), threading.Event()
        out = {}

        def noting(look):
            def find(store, text, subject, **more):
                found = look(store, text, subject, **more)
                if threading.current_thread().name == "second":
                    second_looked.set()
                elif not first_looked.is_set():
                    first_looked.set()
                    second_looked.wait(timeout=0.6)
                return found
            return find

        def run(name, call, wait=None):
            if wait is not None:
                wait.wait(timeout=5)
            try:
                out[name] = call()
            except BaseException as exc:                # an assertion in a helper is an error to report, not to lose
                out[name] = exc

        with mock.patch.object(tools, "find_repeat", noting(look_tool)), \
                mock.patch.object(importer, "find_repeat", noting(look_import)):
            threads = [threading.Thread(target=run, args=("first", first), name="first"),
                       threading.Thread(target=run, args=("second", second, first_looked), name="second")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)
        return out["first"], out["second"]

    def test_the_same_text_in_one_project_at_the_same_moment_is_a_record_and_a_sighting(self):
        first, second = self.together(lambda: self.record(SHARED, "storefront"),
                                      lambda: self.record(SHARED, "storefront"))
        self.assertIsInstance(first, str, first)
        self.assertIsInstance(second, str, second)                      # no error for the seat that came second
        written = record_id(first)
        self.assertIn(f"already in the store as {written} (the same text); its sighting count is now 2", second)
        self.assertEqual(self.store.stats()["counts"]["records"], 1)
        self.assertEqual(len(self.store.sightings(written)), 1)

    def test_the_same_text_in_two_projects_at_the_same_moment_is_two_records_with_their_link(self):
        first, second = self.together(lambda: self.record(SHARED, "storefront"),
                                      lambda: self.record(SHARED, "billing"))
        self.assertIsInstance(first, str, first)
        self.assertIsInstance(second, str, second)
        one, two = record_id(first), record_id(second)
        self.assertEqual({self.store.get_record(one)["subject"], self.store.get_record(two)["subject"]},
                         {"storefront", "billing"})
        self.assertIn("linked as related, for browsing", second)
        self.assertEqual([other for other, _by, _why in related(self.store, two)], [one])

    def test_an_import_goes_on_when_a_seat_writes_one_of_its_lines_at_the_same_moment(self):
        line = "the dev site runs on AWS under dev.storefront.example"
        export = {"account_uuid": "acct-1", "memory_files": [{
            "path": "/areas/storefront.md", "updated_at": "2026-10-17T20:07:30.506679+00:00",
            "content": f"---\nname: storefront\ndescription: the inventory product\n---\n- [stated] {line}\n"
                       "- [stated] prototype repo lives at /home/sam/storefront/prototype\n"}]}
        first, report = self.together(lambda: self.record(line, "storefront"),
                                      lambda: importer.import_export(self.store, export))
        self.assertIsInstance(first, str, first)
        self.assertNotIsInstance(report, BaseException, report)         # the import was not stopped
        self.assertEqual((report.written, report.exact_duplicates), (1, 1))
        self.assertEqual(self.store.stats()["counts"]["records"], 2)
        self.assertEqual(len(self.store.sightings(record_id(first))), 1)


def confirm_checks(model, user):
    """The fake model's reply to anything but a checkpoint, an ingest or the judge: a link's check is confirmed,
    and an entry is described."""
    if user.startswith("Proposed link:"):
        return ok_reply(model, {"verdict": "confirm", "why": "the same cap, raised from 10 to 20"})
    return ok_reply(model)


def crash_once(when):
    """Store._queue_job that raises the first time *when* holds for its kind and target: the process dying in the
    middle of a write."""
    original, crashed = Store._queue_job, []

    def queue(conn, kind, target, priority=0):
        if not crashed and when(kind, target):
            crashed.append(target)
            raise RuntimeError(LOST)
        return original(conn, kind, target, priority)
    return mock.patch.object(Store, "_queue_job", staticmethod(queue)), crashed


class RecoveryTests(unittest.TestCase):
    """Nothing a crash interrupts is lost. Each write goes in with its enrichment job, whole or not at all, and a job
    run again (a restart, a retry, a redo) does only what the run before it left undone, with no second model call."""

    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        self.older = self.store.insert_record(kind="fact", text=TEN, text_norm=normalize(TEN), source="stated",
                                              subject="storefront", created_at=iso(utcnow() - timedelta(hours=1)))
        hook_start(self.store, hook("SessionStart"))
        for i in range(1, 11):
            hook_turn(self.store, hook("UserPromptSubmit", prompt=f"step {i}"))
            hook_turn(self.store, hook("Stop", last_assistant_message=f"Step {i} is in."))
        [job] = self.store.jobs(kind="ingest")
        self.target = job["target"]
        self.sid, self.start, self.end = mirror.parse_target(self.target)
        self.ref = mirror.stretch_ref(self.sid, self.start, self.end)
        self.transport = FakeTransport(default=by_job(ingest=ingest_output(("fact", TWENTY)), enrich=confirm_checks))

    def run_worker(self):
        worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05)
        while worker.run_once():
            pass
        worker.stop(timeout=1)

    def receipt(self):
        return self.store.ingest_receipt(self.sid, self.start, self.end)

    def moved_from_16(self):
        """The store as its move from layout 16 leaves it: that layout kept no receipts, so the table is the
        move's own work."""
        rewind(self.ctx.config.db_path, 16)
        self.store = Store(self.ctx.config.db_path)
        self.store.use_secrets(self.ctx.config.tokens)
        self.assertEqual((self.store.stats()["schema_version"], SCHEMA_VERSION), (26, 26))

    def written_by_the_old_writer(self, **more):
        """A record as the background work wrote it for this stretch before receipts were kept: tagged auto, and
        with what the store keeps of its writer, the model that answered and the prompt's version."""
        fields = {"model": "claude-haiku-4-5", "model_from": "background",
                  "prompt_version": mirror.INGEST_PROMPT_VERSION, **more}
        return self.store.insert_record(kind="fact", text=TWENTY, text_norm=normalize(TWENTY), source="inferred",
                                        subject="storefront", tags=["auto"], session=self.sid, refs=[self.ref],
                                        **fields)

    def due_now(self):
        """A job sent back to wait after an error is due at once (the real wait is a minute or more)."""
        with self.store.connect() as conn:
            conn.execute("UPDATE jobs SET run_after = NULL WHERE state = 'queued'")

    def calls(self, system):
        return [c for c in self.transport.calls if c["system"] == system]

    def states(self, kind, target):
        return [job["state"] for job in self.store.jobs(kind=kind) if job["target"] == target]

    def stretches_counted(self):
        """The stretches ingested, as /health counts them."""
        return mirror.ingest_stats(self.store)["stretches"]

    def rule_link(self, record_id):
        """The update the link rule proposed from *record_id*, and its check's states."""
        [link] = [link for link in self.store.links_for(record_id)
                  if link["from_id"] == record_id and link["proposed_by"] == "rule" and link["kind"] == "updates"]
        return link, self.states("link_check", f"link:{link['id']}")

    def assert_finished(self, record_id):
        """The record's follow-up work is all there, each piece once: its enrichment, the rule's update to the
        older record, and that link's check, confirmed."""
        self.assertEqual(self.states("enrich", f"record:{record_id}"), ["done"])
        self.assertTrue(self.store.get_record(record_id)["enriched_at"])
        link, checks = self.rule_link(record_id)
        self.assertEqual((link["to_id"], checks), (self.older, ["done"]))
        self.assertTrue(self.store.get_link(link["id"])["confirmed_at"])

    def test_a_crash_inside_the_stretchs_write_leaves_nothing_and_the_retry_writes_it_all(self):
        patch, crashed = crash_once(lambda kind, target: kind == "enrich" and target.startswith("record:"))
        with patch:
            self.run_worker()
        self.assertEqual(len(crashed), 1)
        self.assertEqual(self.store.stretch_records(self.sid, self.ref), [])     # rolled back whole
        self.assertIsNone(self.receipt())                                      # the receipt with it
        self.assertEqual(self.stretches_counted(), 0)
        [job] = self.store.jobs(kind="ingest")
        self.assertEqual((job["state"], job["attempts"]), ("queued", 1))
        self.assertIn(LOST, job["last_error"])
        self.due_now()
        self.run_worker()
        [new] = self.store.stretch_records(self.sid, self.ref)
        self.assertEqual(self.store.get_record(new)["text"], TWENTY)
        self.assert_finished(new)
        self.assertEqual(len(self.calls(mirror.INGEST_SYSTEM)), 2)       # nothing was kept, so it is read again
        self.assertEqual(self.states("ingest", self.target), ["done"])
        self.assertEqual(self.stretches_counted(), 1)

    def test_an_error_after_the_write_is_finished_by_the_retry_with_no_second_call(self):
        original, failed = linkrules.propose, []

        def locked_once(store, record_id):
            if not failed:
                failed.append(record_id)
                raise sqlite3.OperationalError("database is locked")
            return original(store, record_id)

        with mock.patch.object(linkrules, "propose", locked_once):
            self.run_worker()
            [new] = self.store.stretch_records(self.sid, self.ref)        # the stretch is in the store
            self.assertEqual(failed, [new])
            self.assertEqual(self.states("enrich", f"record:{new}"), ["done"])    # queued with the stretch
            with self.assertRaises(ValueError):
                self.rule_link(new)                                     # no link yet
            self.assertEqual(self.states("ingest", self.target), ["queued"])
            self.assertEqual(self.stretches_counted(), 1)               # counted with the stretch
            self.due_now()
            self.run_worker()
        self.assertEqual(self.store.stretch_records(self.sid, self.ref), [new])     # written once
        self.assert_finished(new)
        self.assertEqual(len(self.calls(mirror.INGEST_SYSTEM)), 1)       # read once
        self.assertEqual(len(self.calls(mirror.JUDGE_SYSTEM)), 1)
        self.assertEqual(len(self.calls(linkcheck.SYSTEM_PROMPT)), 1)
        self.assertEqual(self.states("ingest", self.target), ["done"])
        self.assertEqual(self.stretches_counted(), 1)

    def test_a_stretch_run_again_does_nothing_twice(self):
        self.run_worker()
        [new] = self.store.stretch_records(self.sid, self.ref)
        self.assert_finished(new)

        def measure():
            counts = self.store.stats()["counts"]
            return (len(self.transport.calls), counts["records"], counts["sightings"], len(self.store.links_for(new)),
                    len(self.store.jobs(kind="enrich")), len(self.store.jobs(kind="link_check")))

        before = measure()
        self.store.queue_job("ingest", self.target)                     # as a restart or chronicle redo would
        self.run_worker()
        self.assertEqual(measure(), before)
        self.assertEqual(self.states("ingest", self.target), ["done", "done"])
        self.assertEqual(self.stretches_counted(), 1)
        self.assertEqual(mirror.finish_ingest(self.store, self.store.get_session(self.sid), self.start, self.end),
                         {"enrich_queued": 0, "rule_links": 0, "checks_queued": 0})

    def test_a_stretch_cut_short_before_receipts_is_finished_after_the_move_with_no_second_reading(self):
        # As the writer used to leave a stretch when the service stopped right after its transaction: the record
        # in the store, and no enrichment job, no link and no check. The move from layout 16 gives it its receipt.
        new = self.written_by_the_old_writer()
        self.assertEqual(self.store.jobs(kind="enrich"), [])
        self.moved_from_16()
        self.assertEqual((self.receipt()["outcome"], self.receipt()["records"]), ("earlier", [new]))
        self.run_worker()
        self.assertEqual(self.calls(mirror.INGEST_SYSTEM), [])            # no second reading of the stretch
        self.assert_finished(new)

    def test_a_link_the_rule_made_before_a_crash_gets_its_check_once(self):
        # The run before stopped after the rule made the link and before the link's check was queued.
        fields = {"kind": "fact", "text": TWENTY, "text_norm": normalize(TWENTY), "source": "inferred",
                  "subject": "storefront", "tags": ["auto"], "session": self.sid, "refs": [self.ref]}
        [new], _, _ = self.store.write_ingest([fields], [], [], enrich=True, counts={"ingest_stretches": 1},
                                              receipt={"session": self.sid, "turns_from": self.start,
                                                       "turns_to": self.end})
        [made] = linkrules.propose(self.store, new)
        self.assertEqual(self.store.jobs(kind="link_check"), [])
        self.run_worker()
        link, checks = self.rule_link(new)
        self.assertEqual((link["id"], checks), (made["id"], ["done"]))
        self.assert_finished(new)
        self.assertEqual(self.calls(mirror.INGEST_SYSTEM), [])

    def test_an_enrichment_that_failed_is_not_queued_again(self):
        def refuse_descriptions(model, user):
            return confirm_checks(model, user) if user.startswith("Proposed link:") else refusal(model)

        self.transport = FakeTransport(default=by_job(ingest=ingest_output(("fact", TWENTY)),
                                                      enrich=refuse_descriptions))
        self.run_worker()
        [new] = self.store.stretch_records(self.sid, self.ref)
        self.assertEqual(self.states("enrich", f"record:{new}"), ["failed"])
        self.store.queue_job("ingest", self.target)
        self.run_worker()
        self.assertEqual(self.states("enrich", f"record:{new}"), ["failed"])    # left for a person to see and clear

    def test_the_receipt_goes_in_with_the_stretch(self):
        self.run_worker()
        [job] = self.store.jobs(kind="ingest")
        receipt = self.receipt()
        self.assertEqual((receipt["outcome"], receipt["records"], receipt["sightings"], receipt["job"]),
                         ("written", self.store.stretch_records(self.sid, self.ref), 0, job["id"]))
        self.assertEqual((receipt["model"], receipt["prompt_version"]),
                         (self.transport.calls[0]["model"], mirror.INGEST_PROMPT_VERSION))
        self.assertIsNone(self.store.ingest_receipt(self.sid, self.start, self.end - 1))    # these turns, no others

    def test_a_record_written_by_hand_that_names_the_turns_does_not_stop_the_stretch(self):
        """A record or a sighting that cites the stretch's turns says nothing about its ingest."""
        by_hand = "The rollout notes for the storefront are kept in docs/rollout.md."
        self.assertIn("stored", ok(self.ctx, "memory_record", session=self.sid, kind="reference", source="verified",
                                   text=by_hand, refs=[self.ref]))
        self.assertIn("already in the store", ok(self.ctx, "memory_record", session=self.sid, kind="reference",
                                                 source="verified", text=by_hand, refs=[self.ref]))    # a sighting
        self.assertIsNone(self.receipt())
        self.run_worker()
        self.assertEqual(len(self.calls(mirror.INGEST_SYSTEM)), 1)       # the stretch was read
        self.assertIn(TWENTY, [self.store.get_record(i)["text"] for i in self.store.stretch_records(self.sid, self.ref)])
        self.assertEqual((self.receipt()["outcome"], len(self.receipt()["records"])), ("written", 1))
        self.assertEqual(self.states("ingest", self.target), ["done"])
        self.assertEqual(self.stretches_counted(), 1)

    def test_a_stretch_with_nothing_to_keep_is_read_once(self):
        """An empty reply leaves a receipt too, so the job run again makes no second call."""
        self.transport = FakeTransport(default=by_job(ingest={"records": []}, enrich=confirm_checks))
        self.run_worker()
        self.assertEqual((self.receipt()["outcome"], self.receipt()["records"]), ("empty", []))
        self.assertEqual(self.stretches_counted(), 1)
        self.store.queue_job("ingest", self.target)                     # the service stopped before the job's end
        self.run_worker()
        self.assertEqual(len(self.calls(mirror.INGEST_SYSTEM)), 1)
        self.assertEqual(self.stretches_counted(), 1)
        self.assertEqual(self.states("ingest", self.target), ["done", "done"])
        self.assertEqual(self.store.stats()["counts"]["records"], 1)     # the older record alone

    def test_turns_that_hold_a_receipt_are_not_written_a_second_time(self):
        """Two runs of the same turns, the second one reading while the first wrote: the first one's receipt stands
        and the second writes nothing, counts nothing and ends its job."""
        self.run_worker()
        [new] = self.store.stretch_records(self.sid, self.ref)
        counts = self.store.stats()["counts"]
        self.store.queue_job("ingest", self.target)
        seen = []

        def not_yet(store, session_id, start, end):         # the second run looked before the first one's write
            seen.append((session_id, start, end))
            return None if len(seen) == 1 else original(store, session_id, start, end)

        original = Store.ingest_receipt
        with mock.patch.object(Store, "ingest_receipt", not_yet):
            self.run_worker()
        self.assertEqual(len(self.calls(mirror.INGEST_SYSTEM)), 2)       # it read the turns, and then
        after = self.store.stats()["counts"]
        self.assertEqual((after["records"], after["sightings"]), (counts["records"], counts["sightings"]))
        self.assertEqual(self.store.get_record(new)["sighting_count"], 1)
        self.assertEqual(self.stretches_counted(), 1)
        self.assertEqual(self.states("ingest", self.target), ["done", "done"])
        with self.assertRaises(IngestDone):
            self.store.write_ingest([], [], [], counts={"ingest_stretches": 1},
                                    receipt={"session": self.sid, "turns_from": self.start, "turns_to": self.end})
        self.assertEqual(self.stretches_counted(), 1)

    def test_the_move_from_layout_16_gives_a_receipt_only_where_the_stretch_was_read(self):
        other = "5a4b3c2d-1e0f-4a9b-8c7d-6e5f4a3b2c1e"
        hook_start(self.store, hook("SessionStart", session_id=other))
        for i in range(1, 11):
            hook_turn(self.store, hook("UserPromptSubmit", session_id=other, prompt=f"step {i}"))
            hook_turn(self.store, hook("Stop", session_id=other, last_assistant_message=f"Step {i} is in."))
        # This session's job is not finished, and only a record written by hand names its turns: no receipt.
        ok(self.ctx, "memory_record", session=self.sid, kind="reference", source="verified",
           text="The rollout notes for the storefront are kept in docs/rollout.md.", refs=[self.ref])
        # The other session's job finished before receipts were kept: a receipt, outcome earlier.
        [done] = [job for job in self.store.jobs(kind="ingest") if job["target"].startswith(other)]
        with self.store.connect() as conn:
            conn.execute("UPDATE jobs SET state = 'done', done_at = ? WHERE id = ?", (iso(), done["id"]))
        self.moved_from_16()
        self.assertIsNone(self.receipt())
        earlier = self.store.ingest_receipt(*mirror.parse_target(done["target"]))
        self.assertEqual((earlier["outcome"], earlier["records"], earlier["job"]), ("earlier", [], done["id"]))
        self.run_worker()
        self.assertEqual(len(self.calls(mirror.INGEST_SYSTEM)), 1)       # this session's stretch alone was read
        self.assertEqual(self.receipt()["outcome"], "written")

    def test_the_move_from_layout_16_takes_no_record_written_by_hand_for_the_writers_own(self):
        """The tag auto is one any session can put on a record, so it is no sign that a stretch was read. Only what
        the store itself kept about who wrote a record is: the background work. A record written by hand, tagged
        auto and naming the turns of a stretch no one has read, gives no receipt, and the stretch is read."""
        by_hand = record_id(ok(self.ctx, "memory_record", session=self.sid, kind="reference", source="verified",
                               text="The rollout notes for the storefront are kept in docs/rollout.md.",
                               refs=[self.ref], tags=["auto"], model="claude-opus-5-5"))
        record = self.store.get_record(by_hand)
        self.assertEqual((record["tags"], record["model_from"], record["prompt_version"]), (["auto"], "write", None))
        self.moved_from_16()
        self.assertIsNone(self.receipt())                                 # no receipt for a stretch never read
        self.run_worker()
        self.assertEqual(len(self.calls(mirror.INGEST_SYSTEM)), 1)       # so its turns reach the model, once
        self.assertEqual((self.receipt()["outcome"], len(self.receipt()["records"])), ("written", 1))
        self.assertIsNotNone(self.store.find_record_by_norm(normalize(TWENTY)))

    def test_a_crash_inside_the_checkpoints_write_leaves_no_entry_and_the_retry_writes_it(self):
        patch, crashed = crash_once(lambda kind, target: kind == "enrich" and target.startswith("journal:"))
        with patch:
            self.run_worker()
        self.assertEqual(len(crashed), 1)
        self.assertIsNone(self.store.checkpoint_entry(self.sid, self.start, self.end))
        self.assertEqual(self.states("checkpoint", self.target), ["queued"])
        self.due_now()
        self.run_worker()
        entry = self.store.checkpoint_entry(self.sid, self.start, self.end)
        self.assertEqual(self.states("enrich", f"journal:{entry['id']}"), ["done"])
        self.assertEqual(len(self.calls(mirror.CHECKPOINT_SYSTEM)), 2)

    def test_a_checkpoint_written_before_this_fix_gets_its_enrichment_with_no_second_call(self):
        entry_id, _stamp = self.store.insert_journal(
            kind="checkpoint", text="Done: the sightings table.", tags=["auto"], session=self.sid, surface="code",
            turns_from=self.start, turns_to=self.end, infer_subject=False)
        self.assertEqual(self.store.jobs(kind="enrich"), [])
        self.run_worker()
        self.assertEqual(self.calls(mirror.CHECKPOINT_SYSTEM), [])
        self.assertEqual(self.states("enrich", f"journal:{entry_id}"), ["done"])
        self.assertEqual(self.states("checkpoint", self.target), ["done"])


class ToolWriteTests(unittest.TestCase):
    """Nothing lost to a crash, for the tools: memory_record and journal_write put an entry in with its enrichment job,
    or neither."""

    def test_a_crash_while_queuing_the_enrichment_writes_nothing(self):
        ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        sid = open_session(ctx)
        record = {"session": sid, "kind": "fact", "source": "stated", "text": TEN}
        note = {"session": sid, "kind": "note", "text": "The ingest cap moves to 20 next week."}
        before = ctx.store.stats()["counts"]
        for tool, args in (("memory_record", record), ("journal_write", note)):
            patch, crashed = crash_once(lambda kind, target: kind == "enrich")
            with patch:
                self.assertIn(LOST, fail(ctx, tool, **args))
            self.assertEqual(len(crashed), 1)
        after = ctx.store.stats()["counts"]
        self.assertEqual((after["records"], after["journal"]), (before["records"], before["journal"]))
        new = record_id(ok(ctx, "memory_record", **record))
        self.assertEqual([j["state"] for j in ctx.store.jobs(kind="enrich") if j["target"] == f"record:{new}"],
                         ["queued"])
        ok(ctx, "journal_write", **note)
        self.assertEqual(ctx.store.stats()["counts"]["journal"], before["journal"] + 1)


STRETCH_LINE = re.compile(r"Stretch: turns (\d+) to (\d+)")
QUIET = {"turns_in_parts": 0, "turns_clipped": 0, "middles_read": 0, "late_read": 0}   # what /health counts no turn for
TREES = ("", "alder", "birch", "cedar", "dogwood", "elm", "fir", "ginkgo", "hazel", "ironwood", "juniper")


def by_size(most):
    """The fake model's ingest: a reply cut at its max_tokens for a prompt of more than *most* turns, as a reply
    that runs out of room is; otherwise one record naming the turns it read."""
    def reply(model, user):
        if user.count("--- Turn ") > most:
            return Reply(model=model, text='{"records": [{"kind": "fact", "text": "The', stop_reason="max_tokens",
                         input_tokens=900, output_tokens=mirror.INGEST_MAX_TOKENS)
        start, end = STRETCH_LINE.search(user).groups()
        return ok_reply(model, ingest_output(
            ("fact", f"The {TREES[int(start) % len(TREES)]} work runs from turn {start} through turn {end}.")))
    return reply


class SplitTests(unittest.TestCase):
    """No cap. Every record the model returns is written, and a reply that runs out of room splits its stretch in two by
    its turns, each half read on its own, until every turn is covered."""

    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        hook_start(self.store, hook("SessionStart"))

    def turns(self, n):
        for i in range(1, n + 1):
            hook_turn(self.store, hook("UserPromptSubmit", prompt=f"step {i}"))
            hook_turn(self.store, hook("Stop", last_assistant_message=f"Step {i} is in."))

    def run_worker(self, ingest):
        self.transport = FakeTransport(default=by_job(ingest=ingest))
        worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05)
        while worker.run_once():
            pass
        worker.stop(timeout=1)

    def spans(self):
        """The stretches the automatic records came from, as (first turn, last turn), in order."""
        return sorted(tuple(int(n) for n in ref.rsplit("#", 1)[1].split("-"))
                      for record in self.store.records_recent(limit=100) if "auto" in record["tags"]
                      for ref in record["refs"] if ref.startswith("turns:"))

    def ingest_jobs(self):
        return sorted((job["target"].rsplit(":", 1)[1], job["state"]) for job in self.store.jobs(kind="ingest"))

    def test_a_reply_that_runs_out_of_room_splits_the_stretch_in_two_and_covers_it(self):
        self.turns(10)
        self.run_worker(by_size(5))
        self.assertEqual(self.spans(), [(1, 5), (6, 10)])
        calls = [c for c in self.transport.calls if c["system"] == mirror.INGEST_SYSTEM]
        self.assertEqual(len(calls), 3)                                   # the whole stretch once, then each half
        self.assertEqual({c["model"] for c in calls}, {self.ctx.config.model})   # never handed to the next model
        self.assertEqual(self.ingest_jobs(), [("1-10", "done"), ("1-5", "done"), ("6-10", "done")])
        self.assertEqual(mirror.ingest_stats(self.store), {"stretches": 2, "split": 1, **QUIET})

    def thinking_cut(self, model):
        """A reply that stopped at its limit with no answer: the model's thinking used the whole room."""
        return Reply(model=model, text="", stop_reason="max_tokens", input_tokens=900,
                     output_tokens=mirror.INGEST_MAX_TOKENS, thinking_tokens=mirror.INGEST_MAX_TOKENS)

    def test_a_reply_cut_by_thinking_is_asked_again_with_more_room_and_nothing_is_split(self):
        self.turns(10)
        asked = []

        def ingest(model, user):
            asked.append(model)
            if len(asked) == 1:
                return self.thinking_cut(model)
            return ok_reply(model, ingest_output(("fact", "The alder work runs from turn 1 through turn 10.")))

        self.run_worker(ingest)
        self.assertEqual(self.spans(), [(1, 10)])                         # the whole stretch, read as one
        calls = [c for c in self.transport.calls if c["system"] == mirror.INGEST_SYSTEM]
        self.assertEqual([(c["model"], c["max_tokens"]) for c in calls],
                         [(self.ctx.config.model, mirror.INGEST_MAX_TOKENS),
                          (self.ctx.config.model, 2 * mirror.INGEST_MAX_TOKENS)])
        self.assertEqual(self.ingest_jobs(), [("1-10", "done")])
        self.assertEqual(mirror.ingest_stats(self.store), {"stretches": 1, "split": 0, **QUIET})
        self.assertEqual(self.store.meta_get(THINKING_CUTS), "1")         # counted for /health

    def test_a_reply_that_stays_cut_by_thinking_is_tried_again_later_and_never_split(self):
        self.turns(10)
        self.run_worker(lambda model, user: self.thinking_cut(model))
        self.assertEqual(self.spans(), [])
        self.assertEqual(self.ingest_jobs(), [("1-10", "queued")])        # not done, not failed, and no halves
        job = self.store.latest_job("ingest", f"{UUID}:1-10")
        self.assertEqual(job["attempts"], 1)
        self.assertIn("by thinking", job["last_error"])
        self.assertNotIn("ran out of room", job["last_error"])
        self.assertEqual(mirror.ingest_stats(self.store), {"stretches": 0, "split": 0, **QUIET})
        calls = [c for c in self.transport.calls if c["system"] == mirror.INGEST_SYSTEM]
        self.assertEqual(len(calls), 2 * len(self.ctx.config.models))     # each model: once, then with more room
        self.assertEqual(int(self.store.meta_get(THINKING_CUTS)), len(calls))   # every one of them is counted

    def test_a_half_that_runs_out_of_room_again_is_split_again_until_every_turn_is_covered(self):
        self.turns(10)
        self.run_worker(by_size(2))
        spans = self.spans()
        self.assertEqual([n for a, b in spans for n in range(a, b + 1)], list(range(1, 11)))   # each turn once
        self.assertTrue(all(b - a < 2 for a, b in spans))
        self.assertEqual({state for _target, state in self.ingest_jobs()}, {"done"})
        self.assertEqual(mirror.ingest_stats(self.store),
                         {"stretches": len(spans), "split": len(spans) - 1, **QUIET})

    def test_one_turn_that_runs_out_of_room_fails_where_every_session_sees_it(self):
        self.turns(1)
        self.store.queue_job("ingest", f"{UUID}:1-1")
        self.run_worker(by_size(0))
        [job] = self.store.jobs(kind="ingest")
        self.assertEqual(job["state"], "failed")
        self.assertIn(f"the records of turn 1 ran out of room at {mirror.INGEST_MAX_TOKENS} tokens, and one turn "
                      "cannot be split; nothing was written", job["last_error"])
        self.assertEqual(self.spans(), [])
        self.assertEqual(self.store.failed_open()["count"], 1)

    def test_a_split_queues_both_halves_or_neither(self):
        self.turns(10)
        patch, crashed = crash_once(lambda kind, target: kind == "ingest" and target.endswith(":6-10"))
        with patch:
            self.run_worker(by_size(5))
        self.assertEqual(len(crashed), 1)
        self.assertEqual(self.ingest_jobs(), [("1-10", "queued")])        # no half, and tried again after a wait
        self.assertEqual(mirror.ingest_stats(self.store)["split"], 0)
        self.assertIsNone(self.store.ingest_receipt(UUID, 1, 10))         # and no receipt for the stretch
        with self.store.connect() as conn:
            conn.execute("UPDATE jobs SET run_after = NULL WHERE state = 'queued'")
        self.run_worker(by_size(5))
        self.assertEqual(self.spans(), [(1, 5), (6, 10)])
        self.assertEqual(mirror.ingest_stats(self.store)["split"], 1)


    def reads(self):
        """The stretches the model was asked to read, as (first turn, last turn), in the order it was asked."""
        return [tuple(int(n) for n in STRETCH_LINE.search(c["user"]).groups())
                for c in self.transport.calls if c["system"] == mirror.INGEST_SYSTEM]

    def test_a_split_stretch_is_not_read_again_when_its_job_runs_a_second_time(self):
        """The stretch's own receipt, outcome split, goes in with its halves."""
        self.turns(10)
        self.run_worker(by_size(5))
        receipt = self.store.ingest_receipt(UUID, 1, 10)
        [parent] = [job for job in self.store.jobs(kind="ingest") if job["target"].endswith(":1-10")]
        self.assertEqual((receipt["outcome"], receipt["records"], receipt["job"]), ("split", [], parent["id"]))
        before = (mirror.ingest_stats(self.store), self.store.stats()["counts"]["records"],
                  self.store.stats()["counts"]["sightings"])
        self.store.queue_job("ingest", f"{UUID}:1-10")      # the service stopped before the stretch's job was ended
        self.run_worker(by_size(50))                        # and this time the whole reply would fit
        self.assertEqual(self.reads(), [])                  # it is not read: its halves were
        self.assertEqual((mirror.ingest_stats(self.store), self.store.stats()["counts"]["records"],
                          self.store.stats()["counts"]["sightings"]), before)
        self.assertEqual(self.spans(), [(1, 5), (6, 10)])
        self.assertEqual({state for _target, state in self.ingest_jobs()}, {"done"})

    def test_the_halves_of_a_split_stretch_are_read_before_the_stretch_after_them(self):
        """A session's stretches are read in the order of their turns, whenever each was queued."""
        self.turns(20)                                       # two stretches, both queued before anything is read
        self.run_worker(by_size(5))
        self.assertEqual(self.reads(), [(1, 10), (1, 5), (6, 10), (11, 20), (11, 15), (16, 20)])
        self.assertEqual(self.spans(), [(1, 5), (6, 10), (11, 15), (16, 20)])

    def read(self, start, end, text, **more):
        """One stretch's ingest applied, with the model's reply given: what the worker does after its calls."""
        session = self.store.get_session(UUID)
        turns = mirror.usable(self.store.turns_between(UUID, start, end))
        reply = {"records": [{"kind": "fact", "text": text}]}
        result = Result(model="claude-haiku-5-5", requested_model="claude-haiku-5-5",
                        data={"raw": reply, "records": reply["records"]})
        outcome = mirror.apply_ingest(self.store, session, start, end, turns, result, **more)
        [written] = self.store.ingest_receipt(UUID, start, end)["records"]
        return written, outcome

    def test_older_turns_read_later_never_supersede_a_newer_record(self):
        """The same order at the supersession itself: the judge calls the candidate an update of a record that comes
        from later turns. The update runs from that record to this one, and nothing is superseded."""
        self.turns(20)
        with self.store.connect() as conn:                   # the first stretch is two hours older than the second
            conn.execute("UPDATE turns SET created_at = ? WHERE session = ? AND n <= 10",
                         (iso(utcnow() - timedelta(hours=2)), UUID))
        newer, _ = self.read(11, 20, "The build box is in Lisbon.")
        older, outcome = self.read(1, 10, "The build box is in Porto.", judgments={1: ("updates", newer)})
        self.assertEqual((outcome["updates"], outcome["updates_from_newer"], outcome["superseded"]), (1, 1, 0))
        self.assertIsNone(self.store.get_record(older)["supersedes"])
        self.assertIsNone(self.store.get_record(newer)["superseded_by"])         # the newer state is still current
        [link] = [link for link in self.store.links_for(older) if link["kind"] == "updates"]
        full = self.store.get_link(link["id"])
        self.assertEqual((full["from_id"], full["to_id"], full["basis"], full["proposed_by"]),
                         (newer, older, mirror.JUDGE_BASIS_LATE, "model"))

    def test_newer_turns_still_supersede_this_sessions_older_automatic_record(self):
        self.turns(20)
        with self.store.connect() as conn:
            conn.execute("UPDATE turns SET created_at = ? WHERE session = ? AND n <= 10",
                         (iso(utcnow() - timedelta(hours=2)), UUID))
        older, _ = self.read(1, 10, "The build box is in Porto.")
        newer, outcome = self.read(11, 20, "The build box is in Lisbon.", judgments={1: ("updates", older)})
        self.assertEqual((outcome["updates_from_newer"], outcome["superseded"]), (0, 1))
        self.assertEqual(self.store.get_record(newer)["supersedes"], older)

    def test_a_long_turn_is_read_whole_by_the_records_job_and_clipped_only_for_the_checkpoint(self):
        """The records job is given every turn whole. The checkpoint is still given a long prompt or reply with its
        middle cut out. Nothing adds to the count of turns read clipped any more."""
        self.turns(8)
        hook_turn(self.store, hook("UserPromptSubmit", prompt="step 9"))
        hook_turn(self.store, hook("Stop", last_assistant_message="A long report. " + "word " * 700
                                   + "The cedar gate opens at nine. " + "word " * 700 + "The end."))
        hook_turn(self.store, hook("UserPromptSubmit", prompt="step 10"))
        hook_turn(self.store, hook("Stop", last_assistant_message="Step 10 is in."))
        target = [job["target"] for job in self.store.jobs(kind="ingest")][0]
        _sid, start, end = mirror.parse_target(target)
        self.assertEqual(mirror.clipped_turns(mirror.usable(self.store.turns_between(UUID, start, end))), 1)
        self.run_worker(by_size(50))
        [call] = [c for c in self.transport.calls if c["system"] == mirror.INGEST_SYSTEM]
        self.assertIn("The cedar gate opens at nine.", call["user"])            # the middle of the long reply
        self.assertNotIn("characters cut from the middle", call["user"])
        [checkpoint] = [c for c in self.transport.calls if c["system"] == mirror.CHECKPOINT_SYSTEM]
        self.assertIn("characters cut from the middle", checkpoint["user"])
        self.assertNotIn("The cedar gate opens at nine.", checkpoint["user"])
        self.assertEqual(mirror.ingest_stats(self.store), {"stretches": 1, "split": 0, **QUIET})
        self.assertEqual(self.store.ingest_receipt(UUID, start, end)["prompt_version"], "ingest-5")

if __name__ == "__main__":
    unittest.main()
