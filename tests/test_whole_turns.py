"""Whole turns (ingest-5, store layout 21). The records job is given every turn whole, a Codex turn exactly as a
Claude Code turn. A stretch with more text than one call is given is split by its turns before any call; one turn
that long, or one whose records run out of room, is read in parts and written as one. chronicle reread reads the
middles that readings before ingest-5 left out, once, with a dry run first. A Codex message that arrives after its
turn was read queues a reading of that turn. Those two, the re-read and the late reading, are built and not
switched on (store.READINGS_ON): the tests of them switch them on for their own run, which is the only way either
is ever on. Temporary stores, a fake transport, no network."""

import functools
import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import hooks, mirror, reread
from parsica_chronicle import store as store_module
from parsica_chronicle.__main__ import main
from parsica_chronicle.app import create_app
from parsica_chronicle.hooks import hook_start
from parsica_chronicle.llm import Reply
from parsica_chronicle.store import SCHEMA_VERSION, IngestDone, Store, normalize
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, by_job, ok_reply, transient
from helpers import BACKGROUND, TOKEN, db_path_of, make_config, make_ctx, rewind

hook_turn = functools.partial(hooks.hook_turn, background=True)

UUID = "5a4b3c2d-1e0f-4a9b-8c7d-6e5f4a3b2c1d"
GATE = re.compile(r"The (\w+) gate opens at (\w+)\.")
FILL = "The crew logged another ordinary hour on the line. "            # 51 characters that say nothing to keep

for name in ("parsica_chronicle.worker",):                               # the failures below are on purpose
    logging.getLogger(name).addHandler(logging.NullHandler())
    logging.getLogger(name).propagate = False


def hook(event, **fields):
    return {"session_id": UUID, "cwd": "/home/user/storefront", "hook_event_name": event, **fields}


def switched_on(test, *readings):
    """Switch further readings on for one test, and off again when it ends. Nothing but a test does this."""
    patch = mock.patch.dict(store_module.READINGS_ON, {reading: True for reading in readings})
    patch.start()
    test.addCleanup(patch.stop)


def gate(tree, hour="nine"):
    return f"The {tree} gate opens at {hour}."


def long_text(*trees, fill=60):
    """A long text: *fill* lines of nothing, then each tree's gate with as many lines after it."""
    return (FILL * fill) + "".join(gate(tree) + " " + FILL * fill for tree in trees)


def gates_read(model, user):
    """The fake model's ingest: one record for each gate the prompt shows, so a test sees what a call was given."""
    return ok_reply(model, {"records": [{"kind": "fact", "text": f"Gate {tree} opens at {hour}, by the yard's own "
                                                                "schedule."} for tree, hour in GATE.findall(user)]})


def cut(model):
    return Reply(model=model, text='{"records": [{"kind": "fact", "text": "The', stop_reason="max_tokens",
                 input_tokens=900, output_tokens=mirror.INGEST_MAX_TOKENS)


PIECE_HEAD = re.compile(r"^\w+, piece \d+ of \d+ \(characters ([\d,]+) to ([\d,]+) of [\d,]+\):\n", re.M)


def with_code(paragraphs=8, lines=40):
    """A reply in paragraphs, each with a block of indented code after it, so a long one is cut at a paragraph break
    or at a line break with four indenting spaces after it."""
    return "".join(f"Paragraph {i}: " + FILL * 3 + "\n\n" + "".join(f"    step_{k} = {k}\n" for k in range(lines)) + "\n"
                   for i in range(paragraphs)).strip()


def shown_pieces(text):
    """Each piece of a long text that *text* shows under its head: the first and the last character its head names,
    and as many characters as that from under the head."""
    out = []
    for head in PIECE_HEAD.finditer(text):
        start, end = (int(number.replace(",", "")) for number in head.groups())
        out.append((start, end, text[head.end():head.end() + end - start + 1]))
    return out


class TextTests(unittest.TestCase):
    def test_a_long_text_is_cut_into_pieces_that_hold_all_of_it(self):
        text = "First paragraph. " * 20 + "\n\n" + "Second one runs on. " * 30 + "\n" + "x" * 700
        for limit in (120, 300, 1000):
            pieces = mirror.cut_text(text, limit)
            self.assertEqual("".join(pieces), text)
            self.assertTrue(all(0 < len(piece) <= limit for piece in pieces))
        self.assertEqual(mirror.cut_text("short", 100), ["short"])
        self.assertTrue(mirror.cut_text("One. Two. Three. Four. Five. Six.", 20)[0].endswith(". "))    # at a sentence

    def test_the_middle_is_what_the_cut_reading_left_out_with_a_margin(self):
        reply = "H" * 2990 + " head ends. " + "M" * 4000 + " tail starts. " + "T" * 2990
        turn = {"n": 4, "prompt": "short", "reply": reply}
        [(label, middle)] = mirror.middle_segments(turn)
        head = mirror.TURN_CHARS // 2
        self.assertEqual(middle, reply[head - mirror.MIDDLE_MARGIN:len(reply) - head + mirror.MIDDLE_MARGIN])
        self.assertIn("head ends.", middle)                  # the sentence the cut ran through is whole
        self.assertIn("tail starts.", middle)
        self.assertIn(f"Reply, characters {head - mirror.MIDDLE_MARGIN + 1:,} to", label)
        self.assertIn("its start and its end were read before; this middle was not", label)
        self.assertEqual(mirror.unread_chars(turn), len(reply) - mirror.TURN_CHARS)
        self.assertEqual(mirror.middle_segments({"n": 1, "prompt": "p" * 6000, "reply": "r"}), [])    # nothing cut

    def test_parts_hold_every_piece_under_its_label(self):
        turn = {"n": 2, "prompt": "Short ask.", "reply": long_text("alder", "birch", "cedar", fill=30)}
        parts = mirror.pack_parts(mirror.turn_segments(turn), 2000)
        self.assertGreater(len(parts), 2)
        self.assertTrue(parts[0].startswith("Prompt:\nShort ask.\nReply, piece 1 of "))
        self.assertEqual(sorted(tree for part in parts for tree, _hour in GATE.findall(part)),
                         ["alder", "birch", "cedar"])
        whole = mirror.pack_parts(mirror.turn_segments(turn), 100_000)
        self.assertEqual(whole, ["Prompt:\nShort ask.\nReply:\n" + turn["reply"].strip()])

    def test_each_piece_is_given_exactly_as_the_text_holds_it(self):
        """Each piece once went into its part stripped, so the line breaks and the indenting spaces at every cut never
        reached the model, while its head named the whole range. Under each head is now exactly the text its range
        names, and the pieces together are the text."""
        text = with_code()
        for limit in (300, 700, 1500):
            with self.subTest(limit=limit):
                pieces = mirror.cut_text(text, limit)
                self.assertTrue(any(piece.endswith("\n") for piece in pieces[:-1]))       # a cut after a line break
                self.assertTrue(any(piece.startswith("    ") for piece in pieces[1:]))    # and one before an indent
                shown = [piece for part in mirror.pack_parts([("Reply", text)], limit) for piece in shown_pieces(part)]
                self.assertEqual([text[start - 1:end] for start, end, _body in shown], pieces)   # the heads name them
                self.assertEqual([body for _start, _end, body in shown], pieces)                 # and each is all there

    def test_which_receipts_say_the_turns_were_read_whole(self):
        self.assertEqual([mirror.read_whole(v) for v in ("ingest-4", "ingest-5", "ingest-12", None, "", "judge-9")],
                         [False, True, True, False, False, False])
        self.assertTrue(mirror.read_whole(mirror.INGEST_PROMPT_VERSION))


class WholeCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        hook_start(self.store, hook("SessionStart"))

    def turn(self, reply, prompt=None):
        n = int(self.store.get_session(UUID)["turn_count"]) + 1
        hook_turn(self.store, hook("UserPromptSubmit", prompt=prompt or f"step {n}"))
        hook_turn(self.store, hook("Stop", last_assistant_message=reply))
        return n

    def end(self):
        hooks.hook_end(self.store, hook("SessionEnd"), background=True)

    def work(self, ingest=gates_read):
        self.transport = FakeTransport(default=by_job(ingest=ingest))
        worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05)
        while worker.run_once():
            pass
        worker.stop(timeout=1)

    def calls(self):
        return [c for c in self.transport.calls if c["system"] == mirror.INGEST_SYSTEM]

    def gates(self):
        """The gates the automatic records name, with each record's refs."""
        return {GATE_OF.search(r["text"]).group(1): r for r in self.store.records_recent(limit=100)
                if "auto" in r["tags"]}

    def jobs(self):
        return sorted((job["target"].rsplit(":", 1)[1], job["state"]) for job in self.store.jobs(kind="ingest"))


GATE_OF = re.compile(r"Gate (\w+) opens")


class WholeTests(WholeCase):
    def test_a_stretch_with_more_text_than_one_call_is_split_by_its_turns_before_any_call(self):
        for tree in ("alder", "birch", "cedar", "dogwood"):
            self.turn(long_text(tree, fill=20))               # about 2,000 characters a turn
        self.end()
        with mock.patch.object(mirror, "INGEST_READ_CHARS", 5000):
            self.work()
        self.assertEqual(self.jobs(), [("1-2", "done"), ("1-4", "done"), ("3-4", "done")])
        self.assertEqual(len(self.calls()), 2)                # never the four turns in one call
        self.assertTrue(all(len(c["user"]) < 6000 for c in self.calls()))
        self.assertEqual(sorted(self.gates()), ["alder", "birch", "cedar", "dogwood"])
        self.assertEqual(self.store.ingest_receipt(UUID, 1, 4)["outcome"], "split")
        stats = mirror.ingest_stats(self.store)
        self.assertEqual((stats["stretches"], stats["split"], stats["turns_in_parts"]), (2, 1, 0))

    def test_one_turn_longer_than_one_call_is_read_in_parts_and_written_as_one(self):
        n = self.turn(long_text("alder", "birch", "cedar", "dogwood", fill=40))      # about 10,000 characters
        self.end()
        with mock.patch.object(mirror, "INGEST_READ_CHARS", 3000):
            self.work()
        calls = self.calls()
        self.assertGreater(len(calls), 3)
        self.assertTrue(all(mirror.PART_NOTE in c["user"] and f"--- Turn {n} (" in c["user"] for c in calls))
        self.assertTrue(all(len(c["user"]) < 4000 for c in calls))
        self.assertEqual(sorted(self.gates()), ["alder", "birch", "cedar", "dogwood"])       # nothing left out
        receipt = self.store.ingest_receipt(UUID, n, n)
        self.assertEqual((receipt["outcome"], receipt["prompt_version"], len(receipt["records"])),
                         ("written", "ingest-5", 4))                                         # one write, one receipt
        self.assertEqual(self.jobs(), [(f"{n}-{n}", "done")])
        self.assertEqual(mirror.ingest_stats(self.store)["turns_in_parts"], 1)

    def test_a_turn_read_in_parts_reaches_the_model_with_every_line_break_and_space(self):
        """A stored reply of 200,046 characters once reached the model without two line breaks and four indenting
        spaces, lost at the cuts between its parts; the stored text was exact. Every character of the turn now reaches a
        model: the pieces the calls were given, in order, are the reply as it is stored."""
        reply = with_code()
        n = self.turn(reply)
        self.end()
        with mock.patch.object(mirror, "INGEST_READ_CHARS", 1500):
            self.work()
        calls = self.calls()
        self.assertGreater(len(calls), 3)
        self.assertTrue(all(mirror.PART_NOTE in c["user"] for c in calls))
        shown = [piece for call in calls for piece in shown_pieces(call["user"])]
        self.assertEqual([start for start, _end, _body in shown], [1] + [end + 1 for _start, end, _body in shown[:-1]])
        self.assertEqual(shown[-1][1], len(reply))
        self.assertEqual(self.store.turns_for(UUID, n, n)[0]["reply"], reply)
        self.assertEqual("".join(body for _start, _end, body in shown), reply)

    def test_each_record_of_a_turn_read_in_parts_names_the_model_that_answered_its_part(self):
        """A turn is read in parts, the first model fails on some of them, and the fallback answers those. Each record,
        and each sighting, names the model that answered the part it came from, where every one of them used to name the
        model that answered the last part."""
        first, second = "claude-sonnet-5", "claude-haiku-5-5"            # the chain's first model and its fallback
        answered = {}

        def two_models(model, user):
            trees = [tree for tree, _hour in GATE.findall(user)]
            if model == first and set(trees) & {"cedar", "dogwood"}:
                return transient()                                       # the first model fails on the later parts
            answered.update({tree: model for tree in trees})
            return gates_read(model, user)

        seen = "Gate dogwood opens at nine, by the yard's own schedule."  # in the store already: a sighting
        earlier = self.store.insert_record(kind="fact", text=seen, text_norm=normalize(seen), source="stated",
                                           subject="storefront")
        n = self.turn(long_text("alder", "birch", "cedar", "dogwood", fill=40))
        self.end()
        with mock.patch.object(mirror, "INGEST_READ_CHARS", 3000):
            self.work(two_models)
        self.assertEqual(sorted(answered), ["alder", "birch", "cedar", "dogwood"])
        self.assertEqual(sorted(set(answered.values())), sorted([first, second]))     # both models answered parts
        found = self.gates()
        self.assertEqual(sorted(found), ["alder", "birch", "cedar"])
        self.assertEqual({tree: (r["model"], r["model_from"]) for tree, r in found.items()},
                         {tree: (answered[tree], "background") for tree in found})
        [sighting] = self.store.sightings(earlier)
        self.assertEqual((sighting["model"], sighting["model_from"]), (answered["dogwood"], "background"))
        self.assertEqual(self.store.ingest_receipt(UUID, n, n)["outcome"], "written")

    def test_each_record_of_a_turn_read_in_parts_names_the_name_its_provider_gave(self):
        """With providers that name a snapshot, each record of a turn read in parts, and
        the turn's receipt, names the one that answered."""
        first, second = "claude-sonnet-5", "claude-haiku-5-5"
        answered, last = {}, []

        def two_models(model, user):
            trees = [tree for tree, _hour in GATE.findall(user)]
            if model == first and set(trees) & {"cedar", "dogwood"}:
                return transient()
            answered.update({tree: model + "-20261001" for tree in trees})
            last.append(model + "-20261001")
            reply = gates_read(model, user)
            return Reply(model=model + "-20261001", text=reply.text, stop_reason=reply.stop_reason,
                         input_tokens=reply.input_tokens, output_tokens=reply.output_tokens)

        n = self.turn(long_text("alder", "birch", "cedar", "dogwood", fill=40))
        self.end()
        with mock.patch.object(mirror, "INGEST_READ_CHARS", 3000):
            self.work(two_models)
        found = self.gates()
        self.assertEqual({tree: r["model"] for tree, r in found.items()}, {tree: answered[tree] for tree in found})
        self.assertEqual(sorted(set(answered.values())), sorted([first + "-20261001", second + "-20261001"]))
        self.assertEqual(self.store.ingest_receipt(UUID, n, n)["model"], last[-1])      # the last part's

    def test_one_turn_whose_records_run_out_of_room_is_read_in_parts_and_does_not_fail(self):
        n = self.turn(long_text("alder", "birch", "cedar", fill=40))             # about 8,000 characters
        self.end()

        def room_for_little(model, user):                    # a reply runs out of room for any long prompt
            return cut(model) if len(user) > 3000 else gates_read(model, user)

        self.work(room_for_little)
        calls = self.calls()
        self.assertNotIn(mirror.PART_NOTE, calls[0]["user"])                     # the turn whole, first
        self.assertTrue(all(mirror.PART_NOTE in c["user"] for c in calls[1:]))   # then in parts
        self.assertTrue(any(mirror.CARRIED_ON in c["user"] for c in calls))      # a part cut in two again
        self.assertEqual(sorted(self.gates()), ["alder", "birch", "cedar"])      # every part of it was read
        self.assertEqual(self.jobs(), [(f"{n}-{n}", "done")])                    # one job, not failed, no halves
        self.assertEqual(len(self.store.ingest_receipt(UUID, n, n)["records"]), 3)
        self.assertEqual(mirror.ingest_stats(self.store)["split"], 0)

    def test_a_part_that_cannot_be_cut_smaller_fails_the_job_and_nothing_is_written(self):
        n = self.turn(long_text("alder", "birch", fill=40))
        self.end()
        self.work(lambda model, user: cut(model))
        self.assertEqual(self.gates(), {})
        self.assertIsNone(self.store.ingest_receipt(UUID, n, n))
        [job] = self.store.jobs(kind="ingest")
        self.assertEqual(job["state"], "failed")
        self.assertIn(f"the records of a part of turn {n} ran out of room", job["last_error"])
        self.assertIn("is not cut again; nothing was written", job["last_error"])
        size = int(re.search(r"a part of ([\d,]+) characters", job["last_error"]).group(1).replace(",", ""))
        self.assertLessEqual(size, mirror.PART_MIN_CHARS)                        # cut down to the smallest part,
        self.assertGreater(size, mirror.PART_MIN_CHARS // 2)                     # and no further
        self.assertLessEqual(len(self.calls()), 4)


class OldReading(WholeCase):
    """A stretch read the old way: the records job saw each long prompt and reply with its middle cut out."""

    REPLY = (gate("alder") + " " + FILL * 70 + gate("birch") + " " + FILL * 30 + gate("cedar") + " " + FILL * 70
             + gate("dogwood"))                               # alder in the head, dogwood in the tail, two between

    def setUp(self):
        super().setUp()
        self.turn("Step 1 is in.")
        self.long = self.turn(self.REPLY)
        self.last = self.turn("Step 3 is in.")
        self.end()

        def clipped(model, user):                             # what ingest-4 was given: the clipped stretch
            turns = mirror.usable(self.store.turns_between(UUID, 1, self.last))
            return gates_read(model, mirror.render_turns(turns))

        self.work(clipped)
        with self.store.connect() as conn:                    # as the move to layout 17 left a stretch read before it
            conn.execute("UPDATE ingest_receipts SET outcome = 'earlier', prompt_version = NULL")
        self.assertEqual(sorted(self.gates()), ["alder", "dogwood"])       # the middle never reached a model

    def reread_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, BACKGROUND), redirect_stdout(out), redirect_stderr(err):
            code = main(["reread", *argv, "--store", str(self.ctx.config.store_path)])
        return code, out.getvalue(), err.getvalue()


class RereadTests(OldReading):
    """The re-read as it is built, switched on for these tests alone."""

    def setUp(self):
        super().setUp()
        switched_on(self, "middle", "late")

    def test_the_dry_run_lists_the_turns_and_queues_nothing(self):
        before = len(self.store.jobs(kind="ingest"))
        code, out, _err = self.reread_cli("--dry-run")
        unread = len(self.REPLY) - mirror.TURN_CHARS
        self.assertEqual(code, 0)
        self.assertIn("1 turn(s) have a prompt or a reply over 6,000 characters, in 1 session(s)", out)
        self.assertIn(f"1 to read: read before with the middle left out: {unread:,} characters", out)
        self.assertIn(f"turn {self.long}  ", out)
        self.assertIn(f"{unread:,} characters never read", out)
        self.assertIn("dry run: nothing was queued", out)
        self.assertNotIn("gate opens", out)                   # counts only: no text of a turn is printed
        self.assertEqual(len(self.store.jobs(kind="ingest")), before)
        self.assertEqual(self.store.readings(UUID, self.long), [])
        self.assertEqual(self.store.readings_due(), 0)

    def test_the_reread_sends_only_the_middle_and_writes_its_records_once(self):
        code, out, _err = self.reread_cli()
        self.assertEqual(code, 0)
        self.assertIn("queued the middle of 1 turn(s) to be read", out)
        self.assertEqual(self.store.readings_due(), 1)
        self.work()
        [call] = self.calls()
        self.assertIn(mirror.READING_NOTES["middle"], call["user"])
        self.assertIn("its start and its end were read before; this middle was not", call["user"])
        self.assertEqual(sorted(tree for tree, _hour in GATE.findall(call["user"])), ["birch", "cedar"])
        self.assertLess(len(call["user"]), len(self.REPLY))   # the head and the tail are not sent again
        found = self.gates()
        self.assertEqual(sorted(found), ["alder", "birch", "cedar", "dogwood"])
        ref = mirror.stretch_ref(UUID, self.long, self.long)
        last = self.store.turns_between(UUID, self.last, self.last)[0]["created_at"]
        for tree in ("birch", "cedar"):
            self.assertEqual((found[tree]["refs"], found[tree]["created_at"], found[tree]["prompt_version"]),
                             ([ref, "reading:middle"], last, "ingest-5"))
        [row] = self.store.readings(UUID, self.long)
        self.assertEqual((row["reading"], row["state"], sorted(row["records"])),
                         ("middle", "written", sorted(found[tree]["id"] for tree in ("birch", "cedar"))))
        stats = mirror.ingest_stats(self.store)
        self.assertEqual((stats["middles_read"], stats["stretches"]), (1, 1))            # no new stretch counted
        self.assertEqual(self.store.readings_due(), 0)
        self.assertIsNone(self.store.ingest_receipt(UUID, self.long, self.long))         # no receipt of its own

        self.assertEqual([item["state"] for item in reread.plan(self.store)], ["read"])  # a second run: nothing
        self.assertEqual(reread.queue(self.store, reread.plan(self.store)), [])
        self.assertIn("1 read: the middle was read by an earlier run", self.reread_cli()[1])
        self.store.queue_job("ingest", f"{UUID}:{self.long}-{self.long}")                # its job, run again
        self.work()
        self.assertEqual(self.calls(), [])                    # never read as a new stretch, and never read twice
        self.assertIsNone(self.store.ingest_receipt(UUID, self.long, self.long))
        self.assertEqual(len(self.gates()), 4)

    def test_what_needs_no_reread(self):
        with self.store.connect() as conn:
            conn.execute("UPDATE ingest_receipts SET outcome = 'written', prompt_version = 'ingest-5'")
        self.assertEqual([item["state"] for item in reread.plan(self.store)], ["whole"])
        with self.store.connect() as conn:
            conn.execute("UPDATE ingest_receipts SET prompt_version = 'ingest-4'")
        self.assertEqual([item["state"] for item in reread.plan(self.store)], ["to read"])    # read by ingest-4
        with self.store.connect() as conn:                    # a stretch that was split was read as its halves
            conn.execute("UPDATE ingest_receipts SET outcome = 'split'")
        self.assertEqual([item["state"] for item in reread.plan(self.store)], ["never read"])
        with self.store.connect() as conn:
            conn.execute("UPDATE ingest_receipts SET outcome = 'written'")
        self.store.set_ingest(UUID, False)
        self.assertEqual([item["state"] for item in reread.plan(self.store)], ["ingest off"])
        self.store.set_ingest(UUID, True)
        with self.store.connect() as conn:                    # never read at all: whose is it?
            conn.execute("DELETE FROM ingest_receipts")
            conn.execute("UPDATE jobs SET state = 'failed' WHERE kind = 'ingest'")
        [item] = reread.plan(self.store)
        self.assertEqual(item["state"], "for redo")           # a failed job covers it: redo's, read whole then
        self.assertEqual(reread.queue(self.store, [item]), [])
        out = self.reread_cli()[1]
        self.assertIn("1 never read, a failed job covers it: chronicle redo queues its stretch again", out)
        self.assertEqual(out.count("queued the middle"), 0)
        with self.store.connect() as conn:
            conn.execute("UPDATE jobs SET state = 'queued' WHERE kind = 'ingest'")
        self.assertEqual([item["state"] for item in reread.plan(self.store)], ["waiting"])   # its job still waits
        with self.store.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE kind IN ('checkpoint', 'ingest')")
        self.assertEqual([item["state"] for item in reread.plan(self.store)], ["waiting"])   # no stretch yet
        self.store.queue_job("checkpoint", f"{UUID}:1-{self.last}")
        with self.store.connect() as conn:
            conn.execute("UPDATE jobs SET state = 'failed', cleared_at = '2026-11-01T00:00:00.000000Z'"
                         " WHERE kind = 'checkpoint'")
        self.assertEqual([item["state"] for item in reread.plan(self.store)], ["never read"])    # cleared by hand

    def test_a_reading_is_written_once_whoever_runs_it(self):
        reread.queue(self.store, reread.plan(self.store))
        named = {"session": UUID, "n": self.long, "reading": "middle"}
        self.assertEqual(self.store.write_ingest([], [], reading=named), ([], 0, 0))     # read: nothing to keep
        self.assertEqual(self.store.readings(UUID, self.long)[0]["state"], "empty")
        with self.assertRaises(IngestDone) as done:
            self.store.write_ingest([], [], reading=named)
        self.assertIn(f"the middle reading of turn {self.long} of {UUID} is not due", str(done.exception))
        self.assertFalse(self.store.queue_reading(UUID, self.long, "middle", 10))        # a middle is read once
        self.assertTrue(self.store.queue_reading(UUID, self.long, "late", 10))
        self.store.write_ingest([], [], reading={**named, "reading": "late"})
        self.assertTrue(self.store.queue_reading(UUID, self.long, "late", 10))           # more text came: due again

    def test_no_store_no_reread(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            # A store folder with no store in it, inside the test's own folder, so it goes when the test ends.
            code = main(["reread", "--store", (make_config().store_path / "none").as_posix()])
        self.assertEqual(code, 2)
        self.assertIn("no store at", err.getvalue())


SESSION, SUBJECT = "codex-whole-session", "codex-whole"


def codex(event, **fields):
    body = {"session_id": SESSION, "subject": SUBJECT, "cwd": "/workspace/whole", "hook_event_name": event, **fields}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    body["event_id"] = hashlib.sha256(encoded).hexdigest()
    return body


class NotSwitchedOnTests(OldReading):
    """The re-read and the late reading are built and not switched on: known problems stand against them. Nothing queues
    a further reading, so the code that reads one cannot run, and nothing in the configuration, the environment or the
    command line turns either on."""

    def test_both_are_off(self):
        self.assertEqual(store_module.READINGS_ON, {"middle": False, "late": False})

    def test_no_setting_and_no_option_names_them(self):
        import pathlib

        import parsica_chronicle
        from parsica_chronicle import __main__ as cli

        source = "".join(path.read_text(encoding="utf-8")
                         for path in pathlib.Path(parsica_chronicle.__file__).parent.rglob("*.py"))
        settings = set(re.findall(r"\b(?:CHRONICLE|PARSICA)_[A-Z0-9_]+", source))
        self.assertTrue(settings)
        self.assertEqual(sorted(name for name in settings if re.search(r"READ|LATE|MIDDLE", name)), [])
        self.assertEqual(source.count("READINGS_ON["), 0)       # no code sets a switch: the mapping is only read
        with mock.patch.object(cli, "cmd_reread", lambda args: sorted(vars(args))):
            self.assertEqual(cli.main(["reread", "--store", str(self.ctx.config.store_path)]),
                             ["command", "dry_run", "func", "run", "store"])    # every option the command takes

    def test_the_environment_does_not_switch_them_on(self):
        loud = {name: "1" for name in ("CHRONICLE_REREAD", "CHRONICLE_READINGS", "CHRONICLE_LATE_READINGS",
                                       "CHRONICLE_READINGS_ON", "CHRONICLE_REREAD_ON")}
        with mock.patch.dict(os.environ, loud):
            code, out, _err = self.reread_cli()
            self.assertFalse(self.store.queue_reading(UUID, self.long, "middle", 10))
        self.assertEqual(code, 0)
        self.assertIn("nothing was queued", out)
        self.assertEqual(self.store.readings_due(), 0)

    def test_chronicle_reread_lists_the_turns_and_queues_nothing(self):
        before = self.store.jobs(kind="ingest")
        unread = len(self.REPLY) - mirror.TURN_CHARS
        for argv in ((), ("--run",)):
            with self.subTest(argv=argv):
                code, out, _err = self.reread_cli(*argv)
                self.assertEqual(code, 0)
                self.assertIn(f"1 to read: read before with the middle left out: {unread:,} characters", out)
                self.assertIn("The re-read is not switched on in this version: nothing was queued", out)
                self.assertNotIn("queued the middle", out)
        self.assertEqual(self.store.jobs(kind="ingest"), before)
        self.assertEqual(self.store.readings(UUID, self.long), [])
        self.assertEqual(self.store.readings_due(), 0)
        self.assertEqual(reread.queue(self.store, reread.plan(self.store)), [])      # nor by the function itself

    def test_the_store_queues_no_reading_of_either_kind(self):
        before = self.store.jobs(kind="ingest")
        for reading in ("middle", "late"):
            self.assertFalse(self.store.queue_reading(UUID, self.long, reading, 100))
        self.assertEqual(self.store.readings(UUID, self.long), [])
        self.assertEqual(self.store.jobs(kind="ingest"), before)

    def test_a_reading_left_in_the_table_is_not_read(self):
        """Were a row to say a reading is due, with its job: the worker reads nothing while the switch is off, and
        does not take the turn for a new stretch either."""
        for reading in ("middle", "late"):
            with self.store.connect() as conn:
                conn.execute("INSERT INTO turn_readings (session, n, reading, state, chars, queued_at)"
                             " VALUES (?, ?, ?, 'due', 10, '2026-01-01T00:00:00Z')", (UUID, self.long, reading))
        self.store.queue_job("ingest", f"{UUID}:{self.long}-{self.long}")
        records = self.store.stats()["counts"]["records"]
        self.work()
        self.assertEqual(self.calls(), [])                                          # no call to the model
        self.assertEqual(self.store.stats()["counts"]["records"], records)
        self.assertEqual(sorted(self.gates()), ["alder", "dogwood"])
        self.assertIsNone(self.store.ingest_receipt(UUID, self.long, self.long))
        self.assertEqual([row["state"] for row in self.store.readings(UUID, self.long)], ["due", "due"])


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = Store(self.config.db_path)
        self.transport = FakeTransport(default=by_job(ingest=gates_read))
        self.client = TestClient(create_app(self.config, self.store, self.transport))
        self.auth = {"Authorization": "Bearer " + TOKEN}
        self.post("start", codex("SessionStart", source="startup"))

    def post(self, route, body):
        response = self.client.post("/hooks/" + route + "?surface=codex", json=body, headers=self.auth)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def say(self, n, prompt):
        return self.post("turn", codex("UserPromptSubmit", turn_id=f"turn-{n}", prompt=prompt))

    def answer(self, n, reply):
        return self.post("turn", codex("Stop", turn_id=f"turn-{n}", last_assistant_message=reply))

    def work(self):
        self.transport.calls.clear()
        worker = Worker(self.store, self.config, self.transport, poll_seconds=0.05)
        while worker.run_once():
            pass
        worker.stop(timeout=1)
        return [c for c in self.transport.calls if c["system"] == mirror.INGEST_SYSTEM]

    def gates(self):
        return {GATE_OF.search(r["text"]).group(1): r for r in self.store.records_recent(limit=100)
                if "auto" in r["tags"]}

    def test_a_codex_turn_is_read_whole_exactly_as_a_claude_code_turn_is(self):
        self.say(1, "Tell me about the gates.")
        self.answer(1, OldReading.REPLY)
        self.post("end", codex("SessionEnd"))
        [call] = self.work()
        self.assertIn("(Codex)", call["user"])
        self.assertIn("Reply:\n" + OldReading.REPLY, call["user"])                  # every character of it
        self.assertNotIn("characters cut from the middle", call["user"])
        self.assertEqual(sorted(self.gates()), ["alder", "birch", "cedar", "dogwood"])
        self.assertEqual(self.store.ingest_receipt(SESSION, 1, 1)["prompt_version"], "ingest-5")

    def test_a_late_codex_message_is_stored_and_queues_no_reading(self):
        """As the service runs: the late reading is not switched on. The message is kept on its turn, as before
        whole turns, and nothing is queued, so nothing reads the turn a second time."""
        self.say(1, "When does the alder gate open?")
        self.post("turn", codex("Interrupt", turn_id="turn-1"))                    # no reply came
        self.say(2, "And the others?")
        self.answer(2, gate("birch"))
        self.post("end", codex("SessionEnd"))
        self.work()
        jobs = self.store.jobs(kind="ingest")
        late = self.answer(1, gate("alder", "seven"))                               # the reply, days later
        self.assertEqual((late["stored"], late["turn"]), ("reply", 1))
        self.assertNotIn("read_again", late)
        self.assertEqual(self.store.turns_between(SESSION, 1, 1)[0]["reply"], gate("alder", "seven"))
        self.assertEqual(self.store.readings(SESSION, 1), [])
        self.assertEqual(self.store.jobs(kind="ingest"), jobs)
        self.assertEqual(self.work(), [])                                           # no call to the model
        self.assertEqual(sorted(self.gates()), ["birch"])
        health = self.client.get("/health", headers=self.auth).json()
        self.assertEqual((health["readings_due"], health["ingest"]["late_read"]), (0, 0))

    def test_a_codex_message_that_arrives_after_its_turn_was_read_queues_a_reading_of_that_turn(self):
        switched_on(self, "late")                                                   # built, and on for this test alone
        self.say(1, "When does the alder gate open?")
        self.post("turn", codex("Interrupt", turn_id="turn-1"))                    # no reply came
        self.say(2, "And the others?")
        self.answer(2, gate("birch"))
        self.post("end", codex("SessionEnd"))
        self.work()
        self.assertEqual(sorted(self.gates()), ["birch"])                           # turn 1 was read with its gap
        covered = self.store.covering_receipt(SESSION, 1)
        self.assertEqual((covered["turns_from"], covered["turns_to"]), (1, 2))

        late = self.answer(1, gate("alder", "seven"))                               # the reply, days later
        self.assertTrue(late["read_again"])
        self.assertEqual([(r["reading"], r["state"]) for r in self.store.readings(SESSION, 1)], [("late", "due")])
        self.assertEqual([j["target"] for j in self.store.jobs(kind="ingest", state="queued")], [f"{SESSION}:1-1"])
        self.assertNotIn("read_again", self.answer(1, gate("alder", "seven")))      # the same message again: nothing

        [call] = self.work()
        self.assertIn(mirror.READING_NOTES["late"], call["user"])
        self.assertIn("Prompt:\nWhen does the alder gate open?\nReply:\n" + gate("alder", "seven"), call["user"])
        found = self.gates()
        self.assertEqual(sorted(found), ["alder", "birch"])
        self.assertEqual(found["alder"]["refs"], [mirror.stretch_ref(SESSION, 1, 1), "reading:late"])
        self.assertEqual(found["alder"]["created_at"], self.store.turns_between(SESSION, 2, 2)[0]["created_at"])
        self.assertEqual(self.store.readings(SESSION, 1)[0]["state"], "written")
        self.assertEqual(mirror.ingest_stats(self.store)["late_read"], 1)
        health = self.client.get("/health", headers=self.auth).json()
        self.assertEqual((health["readings_due"], health["ingest"]["late_read"]), (0, 1))

    def test_a_message_that_arrives_before_its_turn_is_read_queues_nothing(self):
        self.say(1, "When does the alder gate open?")
        self.post("turn", codex("Interrupt", turn_id="turn-1"))
        late = self.answer(1, gate("alder", "seven"))                               # late, but nothing read it yet
        self.assertNotIn("read_again", late)
        self.assertEqual(self.store.readings(SESSION, 1), [])
        self.post("end", codex("SessionEnd"))
        self.work()
        self.assertEqual(sorted(self.gates()), ["alder"])                           # its stretch reads it whole


class LayoutTests(unittest.TestCase):
    def test_a_layout_20_store_gains_the_readings_table_and_keeps_everything_else(self):
        ctx = make_ctx()
        ctx.store.insert_record(kind="fact", text="Kept as it is.", text_norm="kept as it is.", source="stated")
        rewind(db_path_of(ctx), 20)
        conn = sqlite3.connect(db_path_of(ctx))
        records = conn.execute("SELECT * FROM records ORDER BY rid").fetchall()
        conn.close()
        moved = Store(db_path_of(ctx))
        self.assertEqual((moved.meta_get("schema_version"), SCHEMA_VERSION), ("26", 26))
        conn = sqlite3.connect(db_path_of(ctx))
        self.assertEqual(conn.execute("SELECT * FROM records ORDER BY rid").fetchall(), records)
        self.assertEqual(conn.execute("SELECT count(*) FROM turn_readings").fetchone()[0], 0)
        conn.close()
        self.assertEqual(moved.readings_due(), 0)


if __name__ == "__main__":
    unittest.main()
