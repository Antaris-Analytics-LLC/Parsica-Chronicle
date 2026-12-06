"""The judge: each ingest candidate shown the nearest records already stored and labeled new, stored or updates.
Stored keeps the candidate as its own record with repeats:<id> in its refs and makes a sighting how judged on the
earlier record, once a stretch. Updates writes an updates link to the earlier record, proposed by the model, in the
stretch's transaction, and supersedes the earlier record too when it is automatic and from the same session. A
temporary store, a fake transport, no network."""

import functools
import logging
import unittest
from datetime import timedelta

from parsica_chronicle import hooks, mirror
from parsica_chronicle.engine.ranker import is_dormant
from parsica_chronicle.hooks import hook_start
from parsica_chronicle.llm import Reply
from parsica_chronicle.store import IngestDone, PinWords, iso, normalize, utcnow
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, by_job, ingest_output, judge_output, refusal
from helpers import BACKGROUND, make_config, make_ctx, ok, open_session, record_id

hook_turn = functools.partial(hooks.hook_turn, background=True)

UUID = "7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d"
OTHER = "99999999-8888-4777-8666-555555555555"
HOST_OLD = "The journal hostname is journal.example.com, chosen on October 18 because example.com stays the website."
HOST_NEW = ("The server hostname is journal.example.com; it was picked on October 18 since the apex stays the brand "
            "site.")
HOST_AGAIN = ("Sessions reach the journal at journal.example.com, a name chosen on October 18 so the bare domain keeps "
              "the website.")
CAP_OLD = "The ingest cap is a setting, CHRONICLE_INGEST_CAP, with 10 records per stretch by default."
CAP_NEW = "The ingest cap setting CHRONICLE_INGEST_CAP now allows 20 records per stretch by default after the change."
FIRST_MODEL = "claude-sonnet-5"          # the chain's first model (helpers.BACKGROUND), which the fake answers as

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())   # the failures below are on purpose
logging.getLogger("parsica_chronicle.worker").propagate = False


def hook(event, **fields):
    return {"session_id": UUID, "cwd": "/home/user/storefront", "hook_event_name": event, **fields}


class JudgeCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        hook_start(self.store, hook("SessionStart"))

    def turns(self, count=10):
        for i in range(1, count + 1):
            hook_turn(self.store, hook("UserPromptSubmit", prompt=f"step {i}"))
            hook_turn(self.store, hook("Stop", last_assistant_message=f"Step {i} is in."))

    def run_with(self, transport):
        worker = Worker(self.store, self.ctx.config, transport, poll_seconds=0.05)
        while worker.run_once():
            pass
        worker.stop(timeout=1)
        return transport

    def judge_calls(self, transport):
        return [c for c in transport.calls if mirror.JUDGE_MARK in c["user"]]

    def auto_records(self):
        return [r for r in self.store.records_recent(limit=50) if "auto" in r["tags"]]

    def deliberate(self, text, **args):
        chat = open_session(self.ctx)
        return record_id(ok(self.ctx, "memory_record", session=chat, kind="fact", source="stated", text=text, **args))

    def automatic(self, text, session):
        return self.store.insert_record(kind="fact", text=text, text_norm=normalize(text), source="inferred",
                                        subject="storefront", tags=["auto"], session=session, surface="code",
                                        refs=[f"turns:{session}#1-1"])

    def updates_links(self, record):
        return [(link["kind"], link["to_id"], link["proposed_by"], link["source"], link["model"], link["model_from"],
                 link["basis"]) for link in self.store.links_for(record)
                if link["from_id"] == record and link["kind"] == "updates" and not link.get("reversed_at")]

    def ref(self):
        return f"turns:{UUID}#1-10"


class JudgeTests(JudgeCase):
    def test_a_candidate_judged_stored_is_kept_as_its_own_record_and_the_earlier_one_is_seen_again(self):
        old = self.deliberate(HOST_OLD, subject="storefront")
        self.turns()
        transport = self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", HOST_NEW)),
                                                                judge=judge_output((1, "stored", old)))))
        [kept] = self.auto_records()                                        # the repeat is kept, not folded away
        self.assertEqual((kept["text"], kept["refs"], kept["source"], kept["supersedes"]),
                         (HOST_NEW, [self.ref(), f"repeats:{old}"], "inferred", None))
        self.assertEqual((kept["session"], kept["subject"]), (UUID, "storefront"))
        self.assertIsNone(self.store.get_record(old)["superseded_by"])      # the earlier record stands as it was
        [sighting] = self.store.sightings(old)
        self.assertEqual((sighting["how"], sighting["similarity"], sighting["session"], sighting["refs"], sighting["text"]),
                         ("judged", None, UUID, [self.ref()], HOST_NEW))
        self.assertEqual(self.store.get_record(old)["sighting_count"], 2)
        self.assertEqual(self.updates_links(kept["id"]), [])                # a repeat is no update
        [call] = self.judge_calls(transport)
        self.assertEqual(call["system"], mirror.JUDGE_SYSTEM)
        self.assertIn(f"1. [fact] {HOST_NEW}", call["user"])
        self.assertIn(f"   near {old} (fact, ", call["user"])
        self.assertIn(", written on purpose): " + HOST_OLD, call["user"])
        self.assertEqual(self.store.latest_job("ingest", f"{UUID}:1-10")["state"], "done")

    def test_two_repeats_of_one_record_in_a_stretch_are_both_kept_and_it_is_seen_once(self):
        old = self.deliberate(HOST_OLD, subject="storefront")
        self.turns()
        self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", HOST_NEW), ("fact", HOST_AGAIN)),
                                                   judge=judge_output((1, "stored", old), (2, "stored", old)))))
        kept = {r["text"]: r["refs"] for r in self.auto_records()}
        self.assertEqual(kept, {HOST_NEW: [self.ref(), f"repeats:{old}"], HOST_AGAIN: [self.ref(), f"repeats:{old}"]})
        self.assertEqual(len(self.store.sightings(old)), 1)
        self.assertEqual(self.store.get_record(old)["sighting_count"], 2)

    def test_an_update_of_an_automatic_record_of_the_same_session_is_linked_and_supersedes_it(self):
        old = self.automatic(CAP_OLD, UUID)
        self.turns()
        transport = self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", CAP_NEW)),
                                                                judge=judge_output((1, "updates", old)))))
        [new] = [r for r in self.auto_records() if r["id"] != old]
        self.assertEqual((new["text"], new["supersedes"], new["refs"]), (CAP_NEW, old, [self.ref()]))
        self.assertEqual(self.store.get_record(old)["superseded_by"], new["id"])
        self.assertNotIn(old, [r["id"] for r in self.store.records_recent(limit=50)])
        self.assertEqual(self.updates_links(new["id"]),
                         [("updates", old, "model", "inferred", FIRST_MODEL, "background", mirror.JUDGE_BASIS)])
        self.assertIn(", automatic, this session): " + CAP_OLD, self.judge_calls(transport)[0]["user"])
        self.assertEqual(self.store.jobs(kind="link_check"), [])            # the model proposed it: nothing to check

    def test_an_update_of_a_record_written_on_purpose_is_linked_and_supersedes_nothing(self):
        old = self.deliberate(CAP_OLD, subject="storefront")
        self.turns()
        self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", CAP_NEW)),
                                                   judge=judge_output((1, "updates", old)))))
        [new] = self.auto_records()
        self.assertEqual((new["text"], new["supersedes"], new["refs"]), (CAP_NEW, None, [self.ref()]))
        self.assertIsNone(self.store.get_record(old)["superseded_by"])
        self.assertEqual(self.updates_links(new["id"]),
                         [("updates", old, "model", "inferred", FIRST_MODEL, "background", mirror.JUDGE_BASIS)])

    def test_an_update_of_a_pinned_automatic_record_is_linked_and_supersedes_nothing(self):
        old = self.automatic(CAP_OLD, UUID)                 # automatic and this session's, so it would be replaced
        self.store.pin(old, pinned=True, project=None, words=PinWords(quote="pin it"), fields={"session": UUID})
        self.turns()
        self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", CAP_NEW)),
                                                   judge=judge_output((1, "updates", old)))))
        [new] = [r for r in self.auto_records() if r["id"] != old]
        self.assertEqual((new["text"], new["supersedes"]), (CAP_NEW, None))
        kept = self.store.get_record(old)                   # a pinned record is replaced only on the user's words
        self.assertEqual((kept["pinned"], kept["superseded_by"]), (1, None))
        self.assertIn(old, [r["id"] for r in self.store.pinned_records()])
        self.assertEqual([link[:3] for link in self.updates_links(new["id"])], [("updates", old, "model")])

    def test_an_update_of_another_sessions_automatic_record_is_linked_and_supersedes_nothing(self):
        old = self.automatic(CAP_OLD, OTHER)
        self.turns()
        self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", CAP_NEW)),
                                                   judge=judge_output((1, "updates", old)))))
        [new] = [r for r in self.auto_records() if r["id"] != old]
        self.assertEqual((new["supersedes"], new["refs"]), (None, [self.ref()]))
        self.assertEqual([link[:3] for link in self.updates_links(new["id"])], [("updates", old, "model")])

    def test_a_superseded_record_is_never_shown_to_the_judge(self):
        old = self.deliberate(HOST_OLD, subject="storefront")
        newer = self.deliberate(HOST_AGAIN, subject="storefront", supersedes=old)
        self.assertEqual(self.store.get_record(old)["superseded_by"], newer)
        self.turns()
        transport = self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", HOST_NEW)))))
        [call] = self.judge_calls(transport)
        self.assertIn(f"   near {newer} (fact, ", call["user"])
        self.assertNotIn(f"near {old} ", call["user"])

    def test_a_dormant_record_is_still_shown_to_the_judge(self):
        """An automatic record of another session, idle for 120 days, is dormant (its strength is 0.4 halved four
        times): search leaves it out, but a repeat of it is still a repeat."""
        old = self.store.insert_record(kind="fact", text=HOST_OLD, text_norm=normalize(HOST_OLD), source="inferred",
                                       subject="storefront", tags=["auto"], session=OTHER, surface="code",
                                       created_at=iso(utcnow() - timedelta(days=120)))
        self.assertTrue(is_dormant("record", self.store.get_record(old), utcnow()))
        self.turns()
        transport = self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", HOST_NEW)),
                                                                judge=judge_output((1, "stored", old)))))
        [call] = self.judge_calls(transport)
        self.assertIn(f"   near {old} (fact, ", call["user"])
        self.assertIn(", automatic, another session): " + HOST_OLD, call["user"])
        [kept] = [r for r in self.auto_records() if r["text"] == HOST_NEW]
        self.assertEqual(kept["refs"], [self.ref(), f"repeats:{old}"])

    def test_no_neighbors_means_no_judge_call(self):
        self.turns()
        transport = self.run_with(FakeTransport(default=by_job()))
        self.assertEqual(self.judge_calls(transport), [])
        self.assertEqual(len(self.auto_records()), 2)

    def test_an_id_not_shown_or_a_candidate_skipped_counts_as_new(self):
        old = self.deliberate(HOST_OLD, subject="storefront")
        self.turns()
        self.run_with(FakeTransport(default=by_job(ingest=ingest_output(("fact", HOST_NEW), ("fact", CAP_NEW)),
                                                   judge=judge_output((1, "stored", "r_0000000000")))))
        self.assertEqual(sorted(r["text"] for r in self.auto_records()), sorted([CAP_NEW, HOST_NEW]))
        self.assertEqual(self.store.sightings(old), [])
        self.assertTrue(all(r["refs"] == [self.ref()] for r in self.auto_records()))

    def test_a_judge_every_model_refuses_keeps_the_texts_and_leaves_the_comparisons_owed(self):
        """The records are written, each as new, and the job does not end as done."""
        self.deliberate(HOST_OLD, subject="storefront")
        self.turns()

        def reply(model, user):
            if mirror.JUDGE_MARK in user:
                return refusal(model, "cyber")
            return by_job(ingest=ingest_output(("fact", HOST_NEW)))(model, user)

        self.run_with(FakeTransport(default=reply))
        self.assertEqual([r["text"] for r in self.auto_records()], [HOST_NEW])
        job = self.store.latest_job("ingest", f"{UUID}:1-10")
        self.assertEqual(job["state"], "failed")                         # every model refused: no try can help
        self.assertIn("the 1 record(s) of turns 1 to 10 are written, each as new; the judge's comparisons of them "
                      "are still owed", job["last_error"])
        self.assertEqual(self.store.ingest_receipt(UUID, 1, 10)["outcome"], "open")
        self.assertEqual(self.store.failed_open()["count"], 1)           # on the line every session sees

    def test_a_record_that_turns_out_stored_already_carries_no_link(self):
        """A candidate judged an update whose text another write stored in the meantime becomes a sighting, and its
        link is left out with it: the stretch's links come only from the records it wrote."""
        old = self.automatic(CAP_OLD, UUID)
        ref = self.ref()
        fields = {"kind": "fact", "text": CAP_NEW, "text_norm": normalize(CAP_NEW), "source": "inferred",
                  "tags": ["auto"], "session": UUID, "surface": "code", "refs": [ref], "record_id": "r_0a1b2c3d4e"}
        self.store.insert_record(kind="fact", text=CAP_NEW, text_norm=normalize(CAP_NEW), source="stated")
        link = {"kind": "updates", "from_id": "r_0a1b2c3d4e", "to_id": old, "proposed_by": "model",
                "source": "inferred", "basis": mirror.JUDGE_BASIS}
        written, sighted, linked = self.store.write_ingest([fields], [], [link])
        self.assertEqual((written, sighted, linked), ([], 1, 0))
        self.assertEqual(self.store.links_for(old), [])


class ValidatorTests(unittest.TestCase):
    def test_judgments_are_kept_by_number_and_checked_against_the_neighbors(self):
        validate = mirror.judge_validator(2, [[{"id": "r_0123456789"}], []])
        out = validate({"judgments": [{"n": 1, "label": "Updates", "id": "r_0123456789"},
                                      {"n": 2, "label": "stored", "id": "r_0123456789"},
                                      {"n": 3, "label": "new", "id": ""}, {"n": "x", "label": "new", "id": ""}]})
        self.assertEqual(out["judgments"], {1: ("updates", "r_0123456789"), 2: ("new", "")})
        with self.assertRaises(mirror.InvalidOutput):
            validate({"nope": []})

    def test_the_prompt_and_its_version(self):
        self.assertEqual(mirror.JUDGE_PROMPT_VERSION, "judge-2")
        self.assertIn("When unsure, say new.", mirror.JUDGE_SYSTEM)
        self.assertNotIn(chr(0x2014), mirror.JUDGE_SYSTEM)
        self.assertEqual(mirror.JUDGE_SCHEMA["properties"]["judgments"]["items"]["required"], ["n", "label", "id"])


def cut(model):
    """The judge's reply as one that ran out of room."""
    return Reply(model=model, text='{"judgments": [{"n": 1, "label": "sto', stop_reason="max_tokens",
                 input_tokens=900, output_tokens=mirror.JUDGE_MAX_TOKENS)


class OwedTests(JudgeCase):
    """When the judge's reply runs out of room, or every model fails it, the stretch's texts are kept and its
    comparisons stay open and are tried again. The job is not done until they are settled."""

    def setUp(self):
        super().setUp()
        self.host = self.deliberate(HOST_OLD, subject="storefront")      # written on purpose: never superseded
        self.cap = self.automatic(CAP_OLD, UUID)                          # automatic, this session's: replaced
        with self.store.connect() as conn:                                # and older than the turns
            conn.execute("UPDATE records SET created_at = ? WHERE id = ?", (iso(utcnow() - timedelta(hours=3)),
                                                                             self.cap))
        self.turns()
        self.target = f"{UUID}:1-10"

    def ingest(self):
        return ingest_output(("fact", HOST_NEW), ("fact", CAP_NEW))

    def answer(self, user):
        """The judge's true answer for whichever candidates it was shown, by their place in the prompt."""
        shown = [line.split("] ", 1)[1] for line in user.split(mirror.JUDGE_MARK, 1)[1].splitlines()
                 if line[:1].isdigit()]
        verdicts = {HOST_NEW: ("stored", self.host), CAP_NEW: ("updates", self.cap)}
        return judge_output(*[(n, *verdicts[text]) for n, text in enumerate(shown, 1) if text in verdicts])

    def due_now(self):
        with self.store.connect() as conn:
            conn.execute("UPDATE jobs SET run_after = NULL WHERE state = 'queued'")

    def by_text(self):
        return {r["text"]: r for r in self.auto_records() if r["id"] != self.cap}

    def assert_settled(self):
        records = self.by_text()
        self.assertEqual(records[HOST_NEW]["refs"], [self.ref(), f"repeats:{self.host}"])
        [sighting] = self.store.sightings(self.host)
        self.assertEqual((sighting["how"], sighting["refs"]), ("judged", [self.ref()]))
        self.assertEqual(records[CAP_NEW]["supersedes"], self.cap)
        [link] = [link for link in self.store.links_for(records[CAP_NEW]["id"]) if link["kind"] == "updates"]
        self.assertEqual((link["other"], link["proposed_by"]), (self.cap, "model"))
        self.assertEqual(self.store.ingest_receipt(UUID, 1, 10)["outcome"], "written")
        self.assertEqual(self.store.latest_job("ingest", self.target)["state"], "done")

    def test_the_judge_of_owed_comparisons_is_never_shown_another_projects_record(self):
        """The judge asked again for a stretch's owed comparisons searches the session's project, as the first one does.
        No test held it on this path before this one: a record of another project, the same words as one the judge is
        shown, is never shown to it."""
        elsewhere = self.deliberate(HOST_OLD, subject="billing")
        self.assertNotEqual(elsewhere, self.host)

        def first_cut(model, user):
            return cut(model) if mirror.JUDGE_MARK in user else by_job(ingest=self.ingest())(model, user)

        self.run_with(FakeTransport(default=first_cut))
        self.assertEqual(self.store.ingest_receipt(UUID, 1, 10)["outcome"], "open")     # the comparisons are owed
        self.due_now()
        second = self.run_with(FakeTransport(default=lambda model, user: by_job(
            ingest=self.ingest(), judge=self.answer(user) if mirror.JUDGE_MARK in user else None)(model, user)))
        [asked] = self.judge_calls(second)
        self.assertIn(self.host, asked["user"])
        self.assertNotIn(elsewhere, asked["user"])
        self.assert_settled()

    def test_a_reply_that_runs_out_of_room_is_asked_again_for_each_half(self):
        def reply(model, user):
            if mirror.JUDGE_MARK in user:
                both = HOST_NEW in user and CAP_NEW in user
                return cut(model) if both else by_job(judge=self.answer(user))(model, user)
            return by_job(ingest=self.ingest())(model, user)

        transport = self.run_with(FakeTransport(default=reply))
        self.assertEqual(len(self.judge_calls(transport)), 3)            # both, cut; then each half
        self.assertEqual({c["model"] for c in self.judge_calls(transport)}, {FIRST_MODEL})
        self.assert_settled()

    def test_a_judge_reply_cut_by_thinking_is_asked_again_whole_with_more_room(self):
        seen = []

        def reply(model, user):
            if mirror.JUDGE_MARK not in user:
                return by_job(ingest=self.ingest())(model, user)
            seen.append(user)
            if len(seen) == 1:                                          # no answer at all: thinking used the room
                return Reply(model=model, text="", stop_reason="max_tokens", input_tokens=900,
                             output_tokens=mirror.JUDGE_MAX_TOKENS)
            return by_job(judge=self.answer(user))(model, user)

        transport = self.run_with(FakeTransport(default=reply))
        calls = self.judge_calls(transport)
        self.assertEqual([c["max_tokens"] for c in calls], [mirror.JUDGE_MAX_TOKENS, 2 * mirror.JUDGE_MAX_TOKENS])
        self.assertEqual(calls[0]["user"], calls[1]["user"])             # the same candidates, not half of them
        self.assert_settled()

    def test_a_judge_that_stays_cut_keeps_the_texts_and_the_job_is_not_done(self):
        def always_cut(model, user):
            return cut(model) if mirror.JUDGE_MARK in user else by_job(ingest=self.ingest())(model, user)

        first = self.run_with(FakeTransport(default=always_cut))
        records = self.by_text()
        self.assertEqual(sorted(records), sorted([HOST_NEW, CAP_NEW]))   # the texts are kept
        self.assertTrue(all(r["refs"] == [self.ref()] and not r["supersedes"] for r in records.values()))
        self.assertEqual(self.store.sightings(self.host), [])
        receipt = self.store.ingest_receipt(UUID, 1, 10)
        self.assertEqual((receipt["outcome"], sorted(receipt["records"])),
                         ("open", sorted(r["id"] for r in records.values())))
        job = self.store.latest_job("ingest", self.target)
        self.assertEqual((job["state"], job["attempts"]), ("queued", 1))  # not done: tried again after a wait
        self.assertIn("the judge's comparisons of them are still owed: the judge's reply ran out of room at "
                      f"{mirror.JUDGE_MAX_TOKENS} tokens for one record", job["last_error"])
        self.assertEqual(len([c for c in first.calls if c["system"] == mirror.INGEST_SYSTEM]), 1)

        self.due_now()                                                   # the next try: the judge answers now
        second = self.run_with(FakeTransport(default=lambda model, user: by_job(
            ingest=self.ingest(), judge=self.answer(user) if mirror.JUDGE_MARK in user else None)(model, user)))
        self.assertEqual([c for c in second.calls if c["system"] == mirror.INGEST_SYSTEM], [])   # no second reading
        [asked] = self.judge_calls(second)
        self.assertNotIn(records[CAP_NEW]["id"], asked["user"].split(HOST_NEW, 1)[1].split(CAP_NEW, 1)[0])
        self.assertEqual(sorted(r["text"] for r in self.by_text().values()), sorted([HOST_NEW, CAP_NEW]))
        self.assert_settled()

    def test_what_the_judge_says_later_never_replaces_a_record_pinned_since(self):
        def always_cut(model, user):
            return cut(model) if mirror.JUDGE_MARK in user else by_job(ingest=self.ingest())(model, user)

        self.run_with(FakeTransport(default=always_cut))
        new = self.by_text()[CAP_NEW]["id"]
        self.store.pin(self.cap, pinned=True, project=None, words=PinWords(quote="pin it"), fields={"session": UUID})
        # The store holds the line itself, whatever the judge's caller looked at before the pin was made.
        _sighted, _linked, replaced = self.store.settle_ingest(UUID, 1, 10, supersedes={new: self.cap})
        self.assertEqual(replaced, 0)
        self.assertIsNone(self.store.get_record(new)["supersedes"])
        kept = self.store.get_record(self.cap)
        self.assertEqual((kept["pinned"], kept["superseded_by"]), (1, None))

    def test_what_the_judge_says_later_is_applied_once(self):
        def always_cut(model, user):
            return cut(model) if mirror.JUDGE_MARK in user else by_job(ingest=self.ingest())(model, user)

        self.run_with(FakeTransport(default=always_cut))
        session = self.store.get_session(UUID)
        records = [self.store.get_record(i) for i in self.store.ingest_receipt(UUID, 1, 10)["records"]]
        judgments = {n: (("stored", self.host) if r["text"] == HOST_NEW else ("updates", self.cap))
                     for n, r in enumerate(records, 1)}
        mirror.settle_ingest(self.store, session, 1, 10, records, judgments, None)
        with self.assertRaises(IngestDone):
            mirror.settle_ingest(self.store, session, 1, 10, records, judgments, None)
        self.assertEqual(len(self.store.sightings(self.host)), 1)
        self.assertEqual(self.store.get_record(self.host)["sighting_count"], 2)

    def said_twice(self, judge_cut):
        """A model for a stretch that says a stored record again twice: once in the very same words, once in other
        words. The judge's reply is cut, or it answers."""
        def reply(model, user):
            if mirror.JUDGE_MARK in user and judge_cut:
                return cut(model)
            return by_job(ingest=ingest_output(("fact", HOST_OLD), ("fact", HOST_NEW)),
                          judge=self.answer(user) if mirror.JUDGE_MARK in user else None)(model, user)
        return FakeTransport(default=reply)

    def assert_counted_once(self):
        [kept] = [r for r in self.auto_records() if r["text"] == HOST_NEW]
        self.assertEqual(kept["refs"], [self.ref(), f"repeats:{self.host}"])              # the repeat is named
        self.assertEqual([s["how"] for s in self.store.sightings(self.host)], ["exact"])   # and counted once
        self.assertEqual(self.store.get_record(self.host)["sighting_count"], 2)
        receipt = self.store.ingest_receipt(UUID, 1, 10)
        self.assertEqual((receipt["outcome"], receipt["sightings"]), ("written", 1))

    def test_a_record_said_twice_in_a_stretch_is_one_sighting_when_the_judge_answers_at_once(self):
        self.run_with(self.said_twice(judge_cut=False))
        self.assert_counted_once()

    def test_a_record_said_twice_in_a_stretch_is_one_sighting_when_the_judge_answers_later(self):
        """The stretch's first write counted the record for the very same words. The judge's answer, arriving later,
        names the same record for the other wording. That is still one sighting for the stretch: the settlement counts
        each record once for a stretch across both writes."""
        self.run_with(self.said_twice(judge_cut=True))
        receipt = self.store.ingest_receipt(UUID, 1, 10)
        self.assertEqual((receipt["outcome"], receipt["sightings"]), ("open", 1))
        self.assertEqual(self.store.get_record(self.host)["sighting_count"], 2)           # the same words: counted
        self.due_now()
        self.run_with(self.said_twice(judge_cut=False))                                   # and now the judge answers
        self.assert_counted_once()

    def run_on(self, transport, config):
        worker = Worker(self.store, config, transport, poll_seconds=0.05)
        while worker.run_once():
            pass
        worker.stop(timeout=1)

    def said_by_hand_first(self, source="stated", **more):
        """The session itself says the stored record again with memory_record before the stretch is read, citing the
        stretch's own turns: a sighting of its own, not the background work's."""
        ok(self.ctx, "memory_record", session=UUID, kind="fact", source=source, text=HOST_OLD,
           subject="storefront", refs=[self.ref()], **more)
        [own] = self.store.sightings(self.host)
        self.assertEqual((own["session"], own["refs"], own["source"]), (UUID, [self.ref()], source))
        return own

    def answers(self):
        return FakeTransport(default=lambda model, user: by_job(
            ingest=self.ingest(), judge=self.answer(user) if mirror.JUDGE_MARK in user else None)(model, user))

    def judged_later(self):
        def always_cut(model, user):
            return cut(model) if mirror.JUDGE_MARK in user else by_job(ingest=self.ingest())(model, user)

        self.run_with(FakeTransport(default=always_cut))
        receipt = self.store.ingest_receipt(UUID, 1, 10)
        self.assertEqual((receipt["outcome"], receipt["sightings"]), ("open", 0))
        self.due_now()
        self.run_with(self.answers())

    def assert_the_judge_counted_once(self):
        """The judge's sighting is the stretch's own, counted once beside the session's: the receipt counts it."""
        self.assertEqual([s["how"] for s in self.store.sightings(self.host)], ["exact", "judged"])
        self.assertEqual(self.store.get_record(self.host)["sighting_count"], 3)
        receipt = self.store.ingest_receipt(UUID, 1, 10)
        self.assertEqual((receipt["outcome"], receipt["sightings"]), ("written", 1))

    def test_a_sighting_by_hand_citing_the_stretch_leaves_the_judges_own_when_it_answers_at_once(self):
        self.said_by_hand_first()
        self.run_with(self.answers())
        self.assert_the_judge_counted_once()

    def test_a_sighting_by_hand_citing_the_stretch_leaves_the_judges_own_when_it_answers_later(self):
        """The once-a-stretch check looked at every sighting of the session that cites the stretch, so one the session
        made by hand stopped the judge's, and the receipt counted none. It looks only at the background work's own
        sightings of the stretch now."""
        own = self.said_by_hand_first()
        self.assertEqual((own["model"], own["model_from"]), (None, None))       # a session whose model is unknown
        self.judged_later()
        self.assert_the_judge_counted_once()

    def test_an_inferred_sighting_by_hand_from_a_named_model_leaves_the_judges_own_when_it_answers_later(self):
        own = self.said_by_hand_first(source="inferred", model="claude-opus-5-5")
        self.assertEqual((own["model"], own["model_from"]), ("claude-opus-5-5", "write"))
        self.judged_later()
        self.assert_the_judge_counted_once()

    def test_the_stretchs_own_sightings_count_once_when_its_models_name_cannot_be_kept(self):
        """The background work's own sightings carry no model when the name it answers by is one the store cannot
        keep (here a "latest" alias that starts with a tilde). They are still the stretch's own: a record said again
        in the very same words and in other words counts once, the judge answering later."""
        config = make_config(str(self.ctx.config.store_path), ANTHROPIC_API_KEY=KEY_A,
                             **{**BACKGROUND, "CHRONICLE_MODEL": "~claude-sonnet-5"})
        self.run_on(self.said_twice(judge_cut=True), config)
        [first] = self.store.sightings(self.host)
        self.assertEqual((first["how"], first["source"], first["model"], first["model_from"]),
                         ("exact", "inferred", None, None))
        self.due_now()
        self.run_on(self.said_twice(judge_cut=False), config)
        self.assert_counted_once()

    def test_a_sighting_the_judge_adds_later_is_on_the_receipt(self):
        def always_cut(model, user):
            return cut(model) if mirror.JUDGE_MARK in user else by_job(ingest=self.ingest())(model, user)

        self.run_with(FakeTransport(default=always_cut))
        self.assertEqual(self.store.ingest_receipt(UUID, 1, 10)["sightings"], 0)
        self.due_now()
        self.run_with(FakeTransport(default=lambda model, user: by_job(
            ingest=self.ingest(), judge=self.answer(user) if mirror.JUDGE_MARK in user else None)(model, user)))
        self.assert_settled()
        self.assertEqual(self.store.ingest_receipt(UUID, 1, 10)["sightings"], 1)

    def test_redo_takes_a_stretch_whose_comparisons_are_owed(self):
        from parsica_chronicle import redo

        def always_cut(model, user):
            return cut(model) if mirror.JUDGE_MARK in user else by_job(ingest=self.ingest())(model, user)

        for _ in range(4):                                               # until the job gives up
            self.run_with(FakeTransport(default=always_cut))
            self.due_now()
        job = self.store.latest_job("ingest", self.target)
        self.assertEqual(job["state"], "failed")
        [item] = [i for i in redo.failed_stretches(self.store) if i["kind"] == "ingest"]
        self.assertFalse(item["done"])                                   # to redo: the judge is still owed


if __name__ == "__main__":
    unittest.main()
