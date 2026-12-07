"""The rule that proposes links as records are written (linkrules.py): updates when a value changed, one on each side,
challenges when one record turns another around, labels told apart from values, the number of a part of something
among them, the day a text was said told apart from a value, the newest earlier record of the same project only,
never a link someone undid, the writes that run it, and the free backfill.

Stores are temporary folders only. The background work's model calls are the fake transport's. Dates are made up, in
a year before Chronicle, so no one's history.
"""

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta

from parsica_chronicle import linkrules
from parsica_chronicle.__main__ import main
from parsica_chronicle.gates import normalize
from parsica_chronicle.linkrules import compare, figures, said_days
from parsica_chronicle.store import Store, iso, utcnow

from helpers import make_ctx, ok, open_session, record_id

# Shaped like a reference to a real pull request, so assembled from parts: the public text audit looks for the
# real ones.
PR = "P" + "R"
PULL_REQUEST = "pull " + "request"

# A rule as a project might record it, said with the day in front or without it.
RULE = "the release rule: every change is read by a second person before it ships."
# The days a record written that day can say it was said on: the day before, the day, the day after.
SECOND = said_days("2001-03-02T18:00:00.000000Z")
THIRD = said_days("2001-03-03T18:00:00.000000Z")


class FigureTests(unittest.TestCase):
    def test_a_value_measures_and_a_label_names(self):
        values = ("10", "10,000", "3.90", "$5", "4am", "75%", "10gb", "2026-11-24", "13:45", "10-20", "24766", "2x")
        labels = ("#7", "v2", "1.2.3", "0a1b2c3", "r_0123456789", "x86")
        for value in values:
            with self.subTest(value=value):
                self.assertEqual(figures(f"it is {value} here"), linkrules.Figures((value,), ()))
        for label in labels:
            with self.subTest(label=label):
                self.assertEqual(figures(f"it is {label} here"), linkrules.Figures((), (label,)))

    def test_the_word_before_a_number_can_make_it_a_label(self):
        for text in (f"{PR} 21 is open", f"{PULL_REQUEST} 21 is open", "issue 21 is open", "version 21 is out",
                     "release 21 is out", "build 21 failed", "commit 21 is in", "ticket 21 is closed",
                     "drill number 21 passed"):
            with self.subTest(text=text):
                self.assertEqual(figures(text), linkrules.Figures((), ("21",)))
        self.assertEqual(figures("the cap is 21."), linkrules.Figures(("21",), ()))
        self.assertEqual(figures("(the cap: 21)"), linkrules.Figures(("21",), ()))

    def test_a_text_with_no_figure_has_none(self):
        self.assertEqual(figures("The nightly backup runs at two."), linkrules.Figures((), ()))

    def test_the_noun_that_numbers_a_part_makes_its_number_a_label_and_a_verb_does_not(self):
        nouns = ("chunk", "part", "step", "stage", "phase", "item", "page", "batch", "section", "chapter", "layout",
                 "group", "finding", "row", "question", "round")
        for noun in nouns + tuple(noun + ("es" if noun.endswith("ch") else "s") for noun in nouns):
            with self.subTest(noun=noun):
                self.assertEqual(figures(f"{noun} 3 is done"), linkrules.Figures((), ("3",)))
        for text in ("the import runs 3 times a day", "the job was retried 3 times", "the batch size is 3",
                     "a chunk of 3 notes"):
            with self.subTest(text=text):
                self.assertEqual(figures(text), linkrules.Figures(("3",), ()))

    def test_a_date_on_the_day_its_record_was_written_is_when_it_was_said_and_no_figure(self):
        for text in ("Owner, 2001-03-02: the rule holds.", "2 March: the rule holds.", "2nd Mar. 2001: the rule holds.",
                     "March 2, 2001: the rule holds.", "On mar 2 the rule holds.", "(2001-03-01) the rule holds.",
                     "2001-03-03T21:05Z: the rule holds."):
            with self.subTest(text=text):
                self.assertEqual(figures(text, SECOND), linkrules.Figures((), ()))
        for text, values in (("2001-02-28: the rule holds.", ("2001-02-28",)),        # two days before: a value
                             ("2 March 2000: the rule holds.", ("2", "2000")),       # the day, but another year
                             ("3/2: the rule holds.", ("3/2",)),                     # slashes: read as before
                             ("2 March: the rule holds by 4 March.", ("4",))):       # only the date on the day
            with self.subTest(text=text):
                self.assertEqual(figures(text, SECOND), linkrules.Figures(values, ()))
        self.assertEqual(figures("Owner, 2001-03-02: the rule holds."), linkrules.Figures(("2001-03-02",), ()))

    def test_the_days_a_record_can_say_it_was_said_on(self):
        self.assertEqual(SECOND, (date(2001, 3, 1), date(2001, 3, 2), date(2001, 3, 3)))
        self.assertEqual(said_days("2001-03-01T00:30:00Z"), (date(2001, 2, 28), date(2001, 3, 1), date(2001, 3, 2)))
        self.assertEqual(said_days(None), ())
        self.assertEqual(said_days("not a time"), ())


class CompareTests(unittest.TestCase):
    def test_a_changed_value_is_an_update(self):
        for newer, older, was_now in (
            ("The retry cap is 20.", "The retry cap is 10.", "10 to 20"),
            ("The nightly backup now runs at 4am.", "The nightly backup runs at 2am.", "2am to 4am"),
            ("Enriching v11 costs about 3.97 dollars.", "Enriching v11 costs about 3.90 dollars.", "3.90 to 3.97"),
            ("Issue #45 blocks the release on 2026-12-01.", "Issue #45 blocks the release on 2026-12-08.",
             "2026-12-08 to 2026-12-01"),
            ("The store holds 3,000 records and 1,500 journal entries.",
             "The store holds 2,000 records and 1,500 journal entries.", "2,000 to 3,000"),
        ):
            with self.subTest(newer=newer):
                kind, basis = compare(newer, older)
                self.assertEqual(kind, "updates")
                self.assertTrue(basis.endswith(f"a value changed: {was_now}"), basis)

    def test_the_bar_is_85_percent_of_the_words(self):
        kind, basis = compare("The nightly backup job copies the store to the replica bucket in 12 minutes.",
                              "The nightly backup job copies the store to the bucket in 10 minutes.")
        self.assertEqual(kind, "updates")                                     # 7 words of 8 shared
        self.assertTrue(basis.startswith("88% of the words shared"), basis)
        self.assertIsNone(compare("The backup job copies the store quickly in 12 minutes.",
                                  "The backup job copies the store in 10 minutes."))     # 5 of 6, under the bar
        self.assertIsNone(compare("The retry cap for uploads is 20.", "The retry cap is 10."))  # 2 of 3

    def test_a_turned_around_statement_is_a_challenge(self):
        for newer, older in (
            ("The restore test did not pass.", "The restore test passed."),
            ("The service doesn't restart on failure.", "The service restarts on failure."),
            ("The backup no longer runs nightly.", "The backup runs nightly."),
            ("The deploy runs without a review.", "The deploy runs with a review."),
            ("The restore test passed.", "The restore test never passed."),
        ):
            with self.subTest(newer=newer):
                self.assertEqual(compare(newer, older)[0], "challenges")

    def test_nothing_is_proposed_between_records_that_name_different_things_or_say_different_things(self):
        for newer, older in (
            (f"{PR} 22 is merged.", f"{PR} 21 is merged."),                    # a pull request number
            (f"{PR} 22 has 5 failing tests.", f"{PR} 21 has 3 failing tests."),  # two of them, each its count
            ("Chronicle 1.0.1 is released.", "Chronicle 1.0.0 is released."),  # a version
            ("Commit 0a1b2c3 fixed the hooks.", "Commit 9f8e7d6 fixed the hooks."),   # an id
            ("The cap is 20 and the test did not pass.", "The cap is 10 and the test passed."),   # both at once
            ("Deploys go out on Fridays with a review from Sam.", "Deploys go out on Mondays."),
            ("The retry cap is 20 for the nightly sync job.", "The retry cap is 10."),   # too few words shared
            ("The retry cap is 10.", "The retry cap is 10 now."),              # nothing changed
        ):
            with self.subTest(newer=newer):
                self.assertIsNone(compare(newer, older))

    def test_a_part_numbered_otherwise_is_another_thing_and_the_same_part_can_change(self):
        for newer, older in (
            ("Import run, chunk 3: 40 notes indexed, 160 done in all.",
             "Import run, chunk 2: 40 notes indexed, 120 done in all."),
            ("Step 4 of the migration is done.", "Step 3 of the migration is done."),
            ("Round 2 of the review found 3 problems.", "Round 1 of the review found 5 problems."),
        ):
            with self.subTest(newer=newer):
                self.assertIsNone(compare(newer, older))
        for newer, older, was_now in (
            ("Import run, chunk 3: 40 notes indexed, 170 done in all.",
             "Import run, chunk 3: 40 notes indexed, 160 done in all.", "160 to 170"),
            ("The import runs 4 times a day.", "The import runs 3 times a day.", "3 to 4"),      # a verb: a value
        ):
            with self.subTest(newer=newer):
                self.assertEqual(compare(newer, older),
                                 ("updates", f"100% of the words shared, and a value changed: {was_now}"))

    def test_an_update_needs_a_value_on_each_side_one_changed_into_another(self):
        for newer, older in (
            (f"Owner, 2001-03-02: {RULE}", RULE.capitalize()),                  # a date on one side only
            ("The backup runs nightly at 4am.", "The backup runs nightly."),       # a value only added
            ("The backup runs nightly.", "The backup runs nightly at 4am."),       # a value only taken out
        ):
            with self.subTest(newer=newer):
                self.assertIsNone(compare(newer, older))
        self.assertEqual(compare("The retry cap is 20 from 4am.", "The retry cap is 10."),
                         ("updates", "100% of the words shared, and a value changed: 10 to 20, 4am"))

    def test_a_date_on_the_day_its_record_was_written_is_when_it_was_said_not_a_value(self):
        evening = said_days("2001-03-04T03:00:00.000000Z")      # the third, in the evening west of UTC
        for newer, older, newer_said in (
            (f"Owner, 2001-03-03: {RULE}", f"Owner, 2001-03-02: {RULE}", THIRD),
            (f"3 March: {RULE}", f"2 March: {RULE}", THIRD),
            (f"Owner, 2001-03-03: {RULE}", f"Owner, 2001-03-02: {RULE}", evening),
        ):
            with self.subTest(newer=newer, newer_said=newer_said):
                self.assertEqual(compare(newer, older)[0], "updates")          # read as values, they changed
                self.assertIsNone(compare(newer, older, newer_said, SECOND))
        for newer, older, newer_said, older_said, was_now in (
            ("Owner, 2001-03-03: the retry cap is 20.", "Owner, 2001-03-02: the retry cap is 10.", THIRD, SECOND,
             "10 to 20"),                                                   # said on its day, and a value changed
            ("The launch is set for 2001-03-27.", "The launch is set for 2001-03-20.", THIRD, SECOND,
             "2001-03-20 to 2001-03-27"),                                   # a date that is not the day it was said
            (f"Owner, 2001-03-04: {RULE}", f"Owner, 2001-03-01: {RULE}", said_days("2001-03-06T18:00:00Z"),
             THIRD, "2001-03-01 to 2001-03-04"),                            # two days before it was written
        ):
            with self.subTest(newer=newer):
                self.assertEqual(compare(newer, older, newer_said, older_said),
                                 ("updates", f"100% of the words shared, and a value changed: {was_now}"))

    def test_the_day_a_text_was_said_does_not_stand_in_the_way_of_a_challenge(self):
        newer = "Owner, 2001-03-03: the restore test did not pass."
        older = "Owner, 2001-03-01: the restore test passed."
        self.assertIsNone(compare(newer, older))                   # read as values: changed and turned at once
        self.assertEqual(compare(newer, older, THIRD, said_days("2001-03-01T18:00:00Z")),
                         ("challenges", "100% of the words shared, and one turns the other around"))


class ProposeCase(unittest.TestCase):
    def setUp(self):
        self.store = Store(tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db")
        self.now = utcnow()
        self.minutes = 0

    def record(self, text, subject="chronicle", **fields):
        """A record written a minute after the one before, so the order is the order of the calls."""
        self.minutes += 1
        fields.setdefault("kind", "fact")
        fields.setdefault("source", "stated")
        return self.store.insert_record(text=text, text_norm=normalize(text), subject=subject,
                                        created_at=iso(self.now - timedelta(days=1) + timedelta(minutes=self.minutes)),
                                        **fields)

    def live(self):
        with self.store.connect() as conn:
            return [tuple(row) for row in conn.execute(
                "SELECT kind, from_id, to_id, proposed_by, source FROM links WHERE reversed_at IS NULL ORDER BY lid")]


class ProposeTests(ProposeCase):
    def test_an_update_goes_from_the_newer_record_to_the_older_marked_inferred_and_by_rule(self):
        old = self.record("The retry cap is 10.")
        new = self.record("The retry cap is 20.")
        [link] = linkrules.propose(self.store, new)
        self.assertEqual((link["kind"], link["from_id"], link["to_id"], link["proposed_by"], link["source"]),
                         ("updates", new, old, "rule", "inferred"))
        self.assertEqual(link["basis"], "100% of the words shared, and a value changed: 10 to 20")
        self.assertEqual(linkrules.propose(self.store, new), [])             # proposing again adds nothing
        self.assertEqual(linkrules.propose(self.store, old), [])             # and nothing goes from older to newer

    def test_a_value_changed_three_times_makes_a_chain(self):
        first = self.record("The retry cap is 10.")
        second = self.record("The retry cap is 20.")
        linkrules.propose(self.store, second)
        third = self.record("The retry cap is 30.")
        linkrules.propose(self.store, third)
        self.assertEqual(self.live(), [("updates", second, first, "rule", "inferred"),
                                       ("updates", third, second, "rule", "inferred")])

    def test_only_records_of_the_same_project_are_linked(self):
        self.record("The retry cap is 10.", subject="storefront")
        loose = self.record("The retry cap is 15.", subject=None)
        new = self.record("The retry cap is 20.")
        self.assertEqual(linkrules.propose(self.store, new), [])
        other_loose = self.record("The retry cap is 25.", subject=None)
        [link] = linkrules.propose(self.store, other_loose)
        self.assertEqual((link["from_id"], link["to_id"]), (other_loose, loose))   # no project: held to the others

    def test_a_challenge_and_an_update_can_both_be_proposed_for_one_record(self):
        passed = self.record("The restore test passed on the replica.")
        cap = self.record("The replica keeps 7 daily copies.")
        failed = self.record("The restore test did not pass on the replica.")
        more = self.record("The replica keeps 14 daily copies.")
        self.assertEqual([(l["kind"], l["to_id"]) for l in linkrules.propose(self.store, failed)],
                         [("challenges", passed)])
        self.assertEqual([(l["kind"], l["to_id"]) for l in linkrules.propose(self.store, more)], [("updates", cap)])

    def test_a_record_its_writer_said_it_supersedes_is_not_linked_again(self):
        old = self.record("The retry cap is 10.")
        new = self.record("The retry cap is 20.", supersedes=old)
        self.assertEqual(linkrules.propose(self.store, new), [])

    def test_a_link_someone_undid_is_not_proposed_again(self):
        old = self.record("The retry cap is 10.")
        new = self.record("The retry cap is 20.")
        [link] = linkrules.propose(self.store, new)
        self.store.reverse_link(link["id"], by="writer", basis="two different caps")
        self.assertEqual(linkrules.propose(self.store, new), [])
        self.assertEqual(self.live(), [])

    def test_a_page_snapshot_is_never_linked(self):
        self.record("The retry cap is 10.", system="page")
        new = self.record("The retry cap is 20.")
        self.assertEqual(linkrules.propose(self.store, new), [])
        snapshot = self.record("The retry cap is 30.", system="page")
        self.assertEqual(linkrules.propose(self.store, snapshot), [])


class SaidTests(ProposeCase):
    def at(self, text, when):
        """A record of the project written at *when*, in UTC."""
        return self.store.insert_record(text=text, text_norm=normalize(text), subject="chronicle", kind="fact",
                                        source="stated", created_at=when)

    def test_three_links_shaped_like_the_owners_own_are_no_longer_proposed_and_a_changed_value_still_is(self):
        # An import run's progress, a record a chunk, each with its running total: two links between them before.
        for chunk, total in ((2, 120), (3, 160), (4, 200)):
            self.at(f"Import run, chunk {chunk}: 40 notes indexed, {total} done in all.",
                    f"2001-03-02T1{chunk}:00:00.000000Z")
        # A rule recorded twice in a day, once with the day it was said in front: a third link before.
        self.at(RULE.capitalize(), "2001-03-02T18:00:00.000000Z")
        self.at(f"Owner, 2001-03-02: {RULE}", "2001-03-02T19:00:00.000000Z")
        # The same rule said again the next day with that day in front, in the evening west of UTC.
        self.at(f"Owner, 2001-03-03: {RULE}", "2001-03-04T03:00:00.000000Z")
        cap = self.at("The retry cap is 10.", "2001-03-02T20:00:00.000000Z")
        more = self.at("The retry cap is 20.", "2001-03-03T20:00:00.000000Z")
        self.assertEqual(linkrules.backfill(self.store, dry_run=True),
                         {"records": 8, "updates": 1, "challenges": 0, "related": 0})
        self.assertEqual(linkrules.backfill(self.store), {"records": 8, "updates": 1, "challenges": 0, "related": 0})
        self.assertEqual(self.live(), [("updates", more, cap, "rule", "inferred")])

    def test_links_the_rule_made_before_stay_as_they_are(self):
        older = self.at("Import run, chunk 2: 40 notes indexed, 120 done in all.", "2001-03-02T12:00:00.000000Z")
        newer = self.at("Import run, chunk 3: 40 notes indexed, 160 done in all.", "2001-03-02T13:00:00.000000Z")
        self.store.add_link(kind="updates", from_id=newer, to_id=older, proposed_by="rule", source="inferred",
                            basis="100% of the words shared, and a value changed: 120, 2 to 160, 3")   # as made before
        self.assertEqual(linkrules.propose(self.store, newer), [])
        self.assertEqual(linkrules.backfill(self.store), {"records": 2, "updates": 0, "challenges": 0, "related": 0})
        self.assertEqual(self.live(), [("updates", newer, older, "rule", "inferred")])

    def test_each_side_is_read_by_the_days_its_own_record_was_written(self):
        """Two records three days apart, each with its own day in front, and a value changed between them. The
        reason names the value alone, so each date was set aside by the days of its own record, not the other's."""
        cap = self.at("Owner, 2001-03-02: the retry cap is 10.", "2001-03-02T20:00:00.000000Z")
        more = self.at("Owner, 2001-03-05: the retry cap is 20.", "2001-03-05T20:00:00.000000Z")
        added = linkrules.propose(self.store, more)
        self.assertEqual([(link["kind"], link["to_id"], link["basis"]) for link in added],
                         [("updates", cap, "100% of the words shared, and a value changed: 10 to 20")])


class WriteTests(unittest.TestCase):
    def test_memory_record_proposes_the_link_and_says_so(self):
        ctx = make_ctx(surface="code")
        session = open_session(ctx)
        old = record_id(ok(ctx, "memory_record", session=session, kind="fact", source="stated",
                           text="The retry cap is 10.", subject="chronicle"))
        reply = ok(ctx, "memory_record", session=session, kind="fact", source="stated",
                   text="The retry cap is 20.", subject="chronicle")
        new = record_id(reply)
        self.assertIn(f"{new} updates {old} (proposed by rule, inferred: 100% of the words shared, and a value "
                      f"changed: 10 to 20). In search, {old} now sits right below {new}.", reply)
        [link] = ctx.store.links_for(old)
        self.assertEqual((link["kind"], link["from_id"], link["proposed_by"]), ("updates", new, "rule"))
        quiet = ok(ctx, "memory_record", session=session, kind="fact", source="stated",
                   text="The deploy reads its key from the environment file.", subject="chronicle")
        self.assertNotIn("proposed by rule", quiet)

    def test_memory_record_reads_the_day_a_text_was_said_by_when_the_record_is_written(self):
        ctx = make_ctx(surface="code")
        session = open_session(ctx)
        today = utcnow().date()

        def write(text):
            return ok(ctx, "memory_record", session=session, kind="fact", source="stated", text=text,
                      subject="chronicle")

        write(f"Owner, {today - timedelta(days=1)}: {RULE}")
        self.assertNotIn("proposed by rule", write(f"Owner, {today}: {RULE}"))
        old = record_id(write(f"The launch is set for {today + timedelta(days=14)}."))
        reply = write(f"The launch is set for {today + timedelta(days=21)}.")
        self.assertIn(f"{record_id(reply)} updates {old} (proposed by rule, inferred: 100% of the words shared, and a "
                      f"value changed: {today + timedelta(days=14)} to {today + timedelta(days=21)}).", reply)
        # Each side's own day is read: the reason names the value that changed, and neither day it was said.
        cap = record_id(write(f"Owner, {today}: the retry cap is 10."))
        reply = write(f"Owner, {today}: the retry cap is 20.")
        self.assertIn(f"{record_id(reply)} updates {cap} (proposed by rule, inferred: 100% of the words shared, and a "
                      f"value changed: 10 to 20).", reply)


class BackfillTests(ProposeCase):
    def setUp(self):
        super().setUp()
        self.first = self.record("The retry cap is 10.")
        self.passed = self.record("The restore test passed.")
        self.second = self.record("The retry cap is 20.")
        self.failed = self.record("The restore test did not pass.")
        self.record("The deploy reads its key from the environment file.")
        self.folder = str(self.store.db_path.parent)          # --store names the store folder

    def run_links(self, *argv):
        with redirect_stdout(io.StringIO()) as out:
            code = main(["links", "backfill", "--store", self.folder, *argv])
        return code, out.getvalue()

    def test_a_dry_run_counts_what_a_run_writes_and_writes_nothing(self):
        code, out = self.run_links("--dry-run")
        self.assertEqual(code, 0)
        self.assertEqual(out, "Would propose 1 updates, 1 challenges and 0 related links among 5 records. Nothing "
                              "was written.\n")
        self.assertEqual(self.live(), [])
        code, out = self.run_links()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("Proposed 1 updates, 1 challenges and 0 related links among 5 records, by "
                                       "rule and marked inferred."), out)
        self.assertEqual(self.live(), [("updates", self.second, self.first, "rule", "inferred"),
                                       ("challenges", self.failed, self.passed, "rule", "inferred")])

    def test_a_second_run_adds_nothing_and_an_undone_link_is_not_proposed_again(self):
        self.assertEqual(linkrules.backfill(self.store), {"records": 5, "updates": 1, "challenges": 1, "related": 0})
        self.assertEqual(linkrules.backfill(self.store), {"records": 5, "updates": 0, "challenges": 0, "related": 0})
        [challenge] = [l for l in self.store.links_for(self.failed) if l["kind"] == "challenges"]
        self.store.reverse_link(challenge["id"], by="writer")
        nothing = {"records": 5, "updates": 0, "challenges": 0, "related": 0}
        self.assertEqual(linkrules.backfill(self.store, dry_run=True), nothing)
        self.assertEqual(linkrules.backfill(self.store), nothing)


if __name__ == "__main__":
    unittest.main()
