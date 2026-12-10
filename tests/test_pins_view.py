"""Pins and tags in view (store layout 23). Everything a seat does with a pin can be seen and filtered: every pin,
unpin and moved pin, and every try the server refused, each with its words, session, surface, model and time; what
is pinned now, records and journal entries, through memory_recent and memory_search and on a page; and every tag in
use, each opening the entries that carry it. Temporary stores only; no network. Every token is assembled from
parts; none is real."""

import base64
import html
import re
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from starlette.testclient import TestClient

from parsica_chronicle import hooks, render, viewer
from parsica_chronicle.app import create_app
from parsica_chronicle.store import SCHEMA_VERSION, PinWords, Store

from helpers import TOKEN, as_surface, db_path_of, fail, make_ctx, ok, open_session, record_id, rewind

DOCS = Path(__file__).resolve().parent.parent / "docs"
HOSTILE = '"><script>alert(1)</script>'
NOWHERE = "r_0000000000"                  # a made-up id of the tree check's list: it names nothing here


def basic(name: str, password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{name}:{password}".encode()).decode()}


class ViewCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(surface="code")
        self.store = self.ctx.store
        self.code = open_session(self.ctx)
        ok(self.ctx, "memory_open", session=self.code, model="claude-opus-5-5")
        self.chat_ctx = as_surface(self.ctx, "chat")
        self.deploy = self.write("Website deploys run at 03:00 UTC.", kind="decision", tags=["deploy", "c++"])
        self.docs = self.write("Docs are plain and direct.", kind="preference", tags=["style"])
        self.box = self.write("The website builds on the build box.", tags=["deploy"])

    def say(self, prompt):
        if self.store.newest_prompt(self.code) is not None:
            self.store.close_turn(self.code, "Done.")
        return self.store.record_prompt(self.code, prompt)

    def write(self, text, kind="fact", **args):
        return record_id(ok(self.ctx, "memory_record", session=self.code, kind=kind, source="stated", text=text,
                            subject="website", **args))

    def pin(self, entry_id, quote, **args):
        return ok(self.ctx, "memory_pin", session=self.code, id=entry_id, quote=quote, **args)

    def note(self, text, **args):
        reply = ok(self.ctx, "journal_write", session=self.code, kind="note", text=text, **{"for": "all"}, **args)
        return re.search(r"note (j_[0-9a-f]{10}) written", reply).group(1)

    def log(self, **filters):
        rows, total = self.store.pin_log(**filters)
        return [(row["kind"], row.get("entry")) for row in rows], total


class RefusalAuditTests(ViewCase):
    """A refused try is kept, and nothing a seat put where the id goes is kept with it. The id is held to its shape
    before anything is written, and every field the refusal keeps passes the credential gate. The secret-shaped text
    below is made up and assembled from parts."""

    SECRET = "pass" + "word=" + "Tr0ub4dor9x"            # 20 characters: it fits where an id goes

    def kept(self):
        """Everything the store holds about refused tries, as text. The connection is closed when read: a sqlite3
        connection used as a with-block only commits, and the four tests that call this left four open, which the
        end of a suite run reported as unclosed (ResourceWarning)."""
        with closing(sqlite3.connect(db_path_of(self.ctx))) as conn:
            rows = conn.execute("SELECT * FROM pin_refusals").fetchall()
        return rows, repr(rows)

    def test_text_that_is_not_an_id_is_refused_and_never_kept(self):
        self.say("Pin it.")
        before, _text = self.kept()
        for unpin in (False, True):
            reply = fail(self.ctx, "memory_pin", session=self.code, id=self.SECRET, quote="Pin it", unpin=unpin)
            self.assertIn("refused: the id field contains what looks like a password assignment; nothing was "
                          "written", reply)
        reply = fail(self.ctx, "memory_pin", session=self.code, id="the deploy record", quote="Pin it")
        self.assertIn("id must be a record id or a journal entry id, r_ or j_ and ten characters, such as "
                      "r_0123456789; nothing was pinned", reply)
        rows, text = self.kept()
        self.assertEqual(len(rows), len(before) + 1)           # the try with a wrong id is on record, without it
        self.assertNotIn(self.SECRET, text)
        self.assertNotIn("Tr0ub4dor9x", text)
        self.assertNotIn("the deploy record", text)
        [refusal] = [row for row in self.store.pin_log(kind="refused")[0]][:1]
        self.assertEqual((refusal["entry"], refusal["tool"], refusal["quote"]), (None, "memory_pin", "Pin it"))
        self.assertIn("the id given is not a record or journal entry id", refusal["reason"])
        history = ok(self.ctx, "memory_pin", session=self.code, history=True)
        self.assertNotIn("Tr0ub4dor9x", history)
        self.assertIn(f"REFUSED pin of {render.WRONG_ID} by memory_pin · session {self.code} (code)", history)
        self.assertNotIn("a new record", history)              # memory_pin never pins one

    def test_a_try_whose_id_was_not_one_says_so_where_the_id_would_be(self):
        """It read "REFUSED pin of a new record by memory_pin", and memory_pin pins no new record. The same words
        to a session and on the Pins page, for a pin and for an unpin; what was given is in neither."""
        self.assertEqual(render.WRONG_ID, "an id of the wrong shape (not kept)")
        self.say("Unpin it.")
        fail(self.ctx, "memory_pin", session=self.code, id="the deploy record", quote="Unpin it", unpin=True)
        self.say("Pin it.")
        fail(self.ctx, "memory_pin", session=self.code, id="the deploy record", quote="Pin it")
        history = ok(self.ctx, "memory_pin", session=self.code, history=True, kind="refused")
        self.assertIn("2 in all", history)
        self.assertIn("REFUSED pin of an id of the wrong shape (not kept) by memory_pin · session", history)
        self.assertIn("REFUSED unpin of an id of the wrong shape (not kept) by memory_pin · session", history)
        self.assertEqual(history.count("why: the id given is not a record or journal entry id"), 2)
        client = TestClient(create_app(self.ctx.config, self.store))
        log = client.get("/store/pins?what=refused", headers=basic("me", TOKEN)).text.split('<h2 id="log">')[1]
        self.assertEqual(log.count('<span class="dim">an id of the wrong shape (not kept)</span>'), 2)
        for text in (history, log):
            self.assertNotIn("a new record", text)
            self.assertNotIn("the deploy record", text)
        with open(DOCS / "pins-details.md", encoding="utf-8") as doc:      # and the document says the same words
            self.assertIn(f'"{render.WRONG_ID}"', " ".join(doc.read().split()))

    def test_a_try_by_another_tool_with_no_entry_kept_reads_as_before(self):
        """memory_record's refused pin is of the record it was writing, and every one it keeps today names that
        record. One kept with none still reads as a new record, to a session and on the page."""
        self.store.log_pin_refusal(action="pin", tool="memory_record", quote="Pin this", reason="refused", fields={})
        history = ok(self.ctx, "memory_pin", session=self.code, history=True)
        self.assertIn("REFUSED pin of a new record by memory_record · no session", history)
        client = TestClient(create_app(self.ctx.config, self.store))
        log = client.get("/store/pins", headers=basic("me", TOKEN)).text.split('<h2 id="log">')[1]
        self.assertIn('<span class="dim">a new record</span>', log)
        self.assertNotIn("wrong shape", history + log)

    def test_a_real_id_is_still_kept_with_its_refusal(self):
        self.say("Sure.")
        fail(self.ctx, "memory_pin", session=self.code, id=self.deploy.upper(), quote="sure")
        [refusal] = self.store.pin_log(kind="refused")[0]
        self.assertEqual(refusal["entry"], self.deploy)        # an id, in the store's own spelling

    def test_the_store_keeps_no_entry_that_is_not_an_id(self):
        self.store.log_pin_refusal(action="pin", tool="memory_pin", quote="Pin it", reason="refused", fields={},
                                   entry=self.SECRET)
        rows, text = self.kept()
        self.assertEqual(len(rows), 1)
        self.assertNotIn("Tr0ub4dor9x", text)
        with self.assertRaises(Exception) as refused:          # and no credential in the words or the reason
            self.store.log_pin_refusal(action="pin", tool="memory_pin", quote=self.SECRET, reason="refused", fields={})
        self.assertIn("credential", str(refused.exception))
        self.assertEqual(len(self.kept()[0]), 1)


class RefusedTests(ViewCase):
    def test_every_refused_try_is_kept_with_who_asked_and_why(self):
        self.say("Yes, go on.")
        fail(self.ctx, "memory_pin", session=self.code, id=self.deploy, quote="yes")
        fail(self.chat_ctx, "memory_pin", session=self.code, id=self.docs, quote="pin it", unpin=True)
        written = ok(self.ctx, "memory_record", session=self.code, kind="fact", source="stated", pinned=True,
                     quote="go on", text="The CDN is purged by hand.")
        rows, total = self.store.pin_log(kind="refused")
        self.assertEqual(total, 3)
        newest, by_chat, first = rows
        self.assertEqual((first["entry"], first["action"], first["tool"], first["quote"], first["session"],
                          first["surface"], first["caller"], first["model"]),
                         (self.deploy, "pin", "memory_pin", "yes", self.code, "code", "code", "claude-opus-5-5"))
        self.assertIn("do not hold the word pin", first["reason"])
        self.assertEqual((by_chat["action"], by_chat["surface"], by_chat["caller"]), ("unpin", "code", "chat"))
        self.assertIn("this call comes from Claude Chat", by_chat["reason"])
        self.assertEqual((newest["entry"], newest["tool"], newest["quote"]),            # the record it wrote unpinned
                         (record_id(written), "memory_record", "go on"))
        self.assertEqual(self.store.pin_events(self.deploy), [])                         # and nothing was pinned

    def test_a_second_entry_on_one_instruction_is_a_refused_try_too(self):
        self.say("Pin it.")
        self.pin(self.deploy, "pin it")
        fail(self.ctx, "memory_pin", session=self.code, id=self.docs, quote="pin it")
        [row], _total = self.store.pin_log(kind="refused")
        self.assertEqual((row["entry"], row["reason"]),
                         (self.docs, f"the user's words already pinned {self.deploy}, and one instruction covers "
                                     "one entry"))

    def refused_since(self, before):
        """The refused tries kept since *before* of them were, oldest first."""
        rows, total = self.store.pin_log(kind="refused", limit=100)
        return list(reversed(rows))[before:], total

    def test_a_refused_move_on_the_link_set_after_the_fact_is_kept(self):
        """docs/pins-details.md: the pin log holds every try the server refused. A session that writes its own
        earlier text again with supersedes sets the link after the fact, and a pinned record's pin moves with it. A
        move made was kept; a move refused was kept nowhere, though the reply said why. Each is kept now, under the
        record the pin would have moved to, with the words and why."""
        self.say("Pin it.")
        self.pin(self.deploy, "Pin it")
        new = "Website deploys run at 05:00 UTC since the move to the new host."

        def again(quote):
            return ok(self.ctx, "memory_record", session=self.code, kind="decision", source="stated", text=new,
                      subject="website", supersedes=self.deploy, pinned=True, quote=quote)

        first = self.write(new, kind="decision", supersedes=self.deploy)    # with no words: ordinary, with no link
        before = self.store.pin_log(kind="refused")[1]
        self.say("Pin it.")                                              # words that pin, and do not say replace
        self.assertIn("The link was not set", again("Pin it"))
        self.say("Replace it and pin it.")
        self.say("Thanks.")                                              # the words are in an older prompt now
        self.assertIn("The link was not set", again("Replace it and pin it"))
        kept, total = self.refused_since(before)
        self.assertEqual(total, before + 2)
        self.assertEqual([(row["entry"], row["action"], row["tool"], row["quote"], row["session"]) for row in kept],
                         [(first, "pin", "memory_record", "Pin it", self.code),
                          (first, "pin", "memory_record", "Replace it and pin it", self.code)])
        self.assertIn("does not say to replace it", kept[0]["reason"])
        self.assertIn("an older prompt of this session", kept[1]["reason"])
        self.assertTrue(self.store.is_pinned(self.deploy))              # and the pin stayed where it was
        self.assertIsNone(self.store.get_record(first)["supersedes"])

    CDN_BEFORE = "The CDN is purged by hand every Friday."
    CDN_AFTER = "The CDN purges itself every hour now."

    def relink(self, text, supersedes, quote):
        """This session's own earlier text again, with supersedes, pinned true and the user's words in quote."""
        return ok(self.ctx, "memory_record", session=self.code, kind="fact", source="stated", text=text,
                  subject="website", supersedes=supersedes, pinned=True, quote=quote)

    def test_a_loop_onto_a_pinned_record_is_told_as_a_loop_in_the_reply_and_the_log(self):
        """A record written again with supersedes naming a pinned record that already supersedes it is a loop, and no
        words make a loop a link. The reply said the user's words were missing though they were there, and the log kept
        "the link was not set" with no reason. The loop is told first now, in both."""
        before_text = self.write(self.CDN_BEFORE)
        after = self.write(self.CDN_AFTER, supersedes=before_text)          # not pinned: the link is set at once
        self.say("Pin it.")
        self.pin(after, "Pin it")
        logged = self.store.pin_log(kind="refused")[1]
        self.say("Replace it and pin it.")
        reply = self.relink(self.CDN_BEFORE, after, "Replace it and pin it")
        self.assertIn(f"The link was not set: {after} already supersedes {before_text}, a loop.", reply)
        self.assertNotIn("replaced only on the user's own words", reply)
        kept, total = self.refused_since(logged)
        self.assertEqual(total, logged + 1)
        self.assertEqual((kept[0]["entry"], kept[0]["quote"], kept[0]["reason"]),
                         (before_text, "Replace it and pin it",
                          f"the link was not set: {after} already supersedes {before_text}, a loop"))
        self.assertTrue(self.store.is_pinned(after))
        self.assertIsNone(self.store.get_record(before_text)["supersedes"])

    def test_a_record_that_already_supersedes_one_moves_no_pin_and_the_log_says_why(self):
        """The record already supersedes another, so the link is not set and the pin does not move, whatever the words.
        No test held this reason in the log."""
        before_text = self.write(self.CDN_BEFORE)
        after = self.write(self.CDN_AFTER, supersedes=before_text)
        self.say("Pin it.")
        self.pin(self.deploy, "Pin it")
        logged = self.store.pin_log(kind="refused")[1]
        self.say("Replace it and pin it.")
        reply = self.relink(self.CDN_AFTER, self.deploy, "Replace it and pin it")
        self.assertIn(f"It already supersedes {before_text}; the link is set once and stays.", reply)
        kept, total = self.refused_since(logged)
        self.assertEqual(total, logged + 1)
        self.assertEqual((kept[0]["entry"], kept[0]["reason"]),
                         (after, f"the link was not set: {after} already supersedes {before_text}, and the link is "
                                 "set once"))
        self.assertTrue(self.store.is_pinned(self.deploy))
        self.assertEqual(self.store.get_record(after)["supersedes"], before_text)

    def test_another_sessions_record_moves_no_pin_and_the_log_says_why(self):
        """Another session wrote the record, so it is left as it is and the pin does not move, whatever the words. No
        test held this reason in the log."""
        other = open_session(self.ctx)
        theirs = record_id(ok(self.ctx, "memory_record", session=other, kind="fact", source="stated",
                              subject="website", text=self.CDN_AFTER))
        self.say("Pin it.")
        self.pin(self.deploy, "Pin it")
        logged = self.store.pin_log(kind="refused")[1]
        self.say("Replace it and pin it.")
        reply = self.relink(self.CDN_AFTER, self.deploy, "Replace it and pin it")
        self.assertIn(f"The link was not set: {theirs} was written by session {other}, not this one, and another "
                      "session's record is left as it is.", reply)
        kept, total = self.refused_since(logged)
        self.assertEqual(total, logged + 1)
        self.assertEqual((kept[0]["entry"], kept[0]["session"], kept[0]["reason"]),
                         (theirs, self.code, f"the link was not set: {theirs} was written by another session, and "
                                             "another session's record is left as it is"))
        self.assertTrue(self.store.is_pinned(self.deploy))
        self.assertIsNone(self.store.get_record(theirs)["supersedes"])

    def test_when_the_link_cannot_be_set_the_log_gives_that_reason_as_the_reply_does(self):
        """When the link cannot be set at all, that is why the pin did not move, even if the words said only to pin: the
        reply gives that reason alone, and the log gave the words'. The log gives the reply's now."""
        before_text = self.write(self.CDN_BEFORE)
        after = self.write(self.CDN_AFTER, supersedes=before_text)
        self.say("Pin it.")
        self.pin(self.deploy, "Pin it")
        logged = self.store.pin_log(kind="refused")[1]
        self.say("Pin it.")                                              # words that pin, and do not say replace
        reply = self.relink(self.CDN_AFTER, self.deploy, "Pin it")
        self.assertIn(f"It already supersedes {before_text}; the link is set once and stays.", reply)
        self.assertNotIn("say to pin, not to replace", reply)
        kept, _total = self.refused_since(logged)
        self.assertEqual([row["reason"] for row in kept],
                         [f"the link was not set: {after} already supersedes {before_text}, and the link is set once"])

    def test_a_repeat_that_pins_nothing_keeps_the_refused_try(self):
        """A repeat pins nothing: memory_pin pins a record. A repeat written with pinned true said so when it named
        no record to supersede, and said nothing when it set a link on a record that is not pinned; neither was
        kept. Both are refused tries, kept, and both replies say why."""
        text = "Website deploys run at 05:00 UTC since the move to the new host."
        first = self.write(text, kind="decision")
        before = self.store.pin_log(kind="refused")[1]
        self.say("Pin it.")
        plain = ok(self.ctx, "memory_record", session=self.code, kind="decision", source="stated", text=text,
                   subject="website", pinned=True, quote="Pin it")
        linked = ok(self.ctx, "memory_record", session=self.code, kind="decision", source="stated", text=text,
                    subject="website", supersedes=self.docs, pinned=True, quote="Pin it")
        self.assertIn("A repeat pins nothing: memory_pin pins the record, on the user's own words.", plain)
        self.assertIn(f"{first} now supersedes {self.docs}", linked)                  # the link is set as before
        self.assertIn("A repeat pins nothing: memory_pin pins the record, on the user's own words.", linked)
        kept, total = self.refused_since(before)
        self.assertEqual(total, before + 2)
        for row in kept:
            self.assertEqual((row["entry"], row["tool"], row["quote"]), (first, "memory_record", "Pin it"))
            self.assertEqual(row["reason"], "a repeat pins nothing: memory_pin pins the record, on the user's own "
                                            "words")
        self.assertFalse(self.store.is_pinned(first))

    def test_memory_pin_keeps_a_try_refused_for_newer_words_or_an_id_not_in_the_store(self):
        """memory_pin kept every refused try but two: words the user had written past by the time the pin was
        written, and an id with the shape of one that names nothing in the store. Both are kept now."""
        before = self.store.pin_log(kind="refused")[1]
        self.say("Pin it.")
        real = Store.pin

        def after_the_user_spoke_again(store, *args, **kwargs):
            self.say("Wait, leave it as it is.")
            return real(store, *args, **kwargs)

        with mock.patch.object(Store, "pin", after_the_user_spoke_again):
            self.assertIn("the user has written since these words were read",
                          fail(self.ctx, "memory_pin", session=self.code, id=self.deploy, quote="Pin it"))
        self.say(f"Pin {NOWHERE}.")
        self.assertIn(f"no record or journal entry has the id {NOWHERE}",
                      fail(self.ctx, "memory_pin", session=self.code, id=NOWHERE, quote=f"Pin {NOWHERE}"))
        kept, total = self.refused_since(before)
        self.assertEqual(total, before + 2)
        self.assertEqual([(row["entry"], row["tool"], row["quote"]) for row in kept],
                         [(self.deploy, "memory_pin", "Pin it"), (NOWHERE, "memory_pin", f"Pin {NOWHERE}")])
        self.assertIn("the user has written since these words were read", kept[0]["reason"])
        self.assertEqual(kept[1]["reason"], f"no record or journal entry has the id {NOWHERE}")
        self.assertFalse(self.store.is_pinned(self.deploy))

    def test_a_pin_made_or_a_call_refused_whole_keeps_no_refused_try(self):
        """What the log keeps as refused is a try the server read and turned down. A pin that moves with the link
        set after the fact is a move, not a refusal; a write refused whole, before the user's words are read, keeps
        nothing, as before."""
        self.say("Pin it.")
        self.pin(self.deploy, "Pin it")
        new = "Website deploys run at 05:00 UTC since the move to the new host."
        first = self.write(new, kind="decision", supersedes=self.deploy)
        before = self.store.pin_log(kind="refused")[1]
        self.say("Replace it and pin it.")
        moved = ok(self.ctx, "memory_record", session=self.code, kind="decision", source="stated", text=new,
                   subject="website", supersedes=self.deploy, pinned=True, quote="Replace it and pin it")
        self.assertIn(f"the pin moved to {first}", moved)
        fail(self.ctx, "memory_record", session=self.code, kind="fact", source="stated", text="The CDN is purged.",
             supersedes=NOWHERE, pinned=True, quote="Replace it and pin it")
        self.assertEqual(self.store.pin_log(kind="refused")[1], before)


class LogCase(ViewCase):
    """A little history: a pin, an unpin, a pin moved with a correction, a pinned note, and a refused try."""

    def setUp(self):
        super().setUp()
        self.say(f"Pin {self.deploy} and {self.docs}.")
        self.pin(self.deploy, "Pin", project="website")
        self.pin(self.docs, "Pin")
        self.say("Unpin it.")
        self.pin(self.docs, "Unpin it", unpin=True)
        self.say("Replace it and pin it.")
        self.moved = record_id(ok(self.ctx, "memory_record", session=self.code, kind="decision", source="stated",
                                  text="Website deploys run at 05:00 UTC since the new host.", subject="website",
                                  supersedes=self.deploy, pinned=True, quote="Replace it and pin it"))
        self.entry = self.note("The deploy window is 05:00 UTC.", tags=["deploy"])
        self.say(f"Pin {self.entry}.")
        self.pin(self.entry, "Pin")
        self.say("Sure.")
        fail(self.ctx, "memory_pin", session=self.code, id=self.box, quote="sure")


class LogTests(LogCase):
    def test_the_log_holds_everything_newest_first_and_every_filter_narrows_it(self):
        everything, total = self.log()
        self.assertEqual(total, 7)
        self.assertEqual(everything, [("refused", self.box), ("pin", self.entry), ("moved", self.moved),
                                      ("moved", self.deploy), ("unpin", self.docs), ("pin", self.docs),
                                      ("pin", self.deploy)])
        self.assertEqual(self.log(kind="pin")[1], 3)                     # a moved pin is not counted as a plain one
        self.assertEqual(self.log(kind="unpin")[0], [("unpin", self.docs)])
        self.assertEqual(self.log(kind="moved")[0], [("moved", self.moved), ("moved", self.deploy)])
        self.assertEqual(self.log(kind="refused")[0], [("refused", self.box)])
        self.assertEqual(self.log(entry=self.docs)[0], [("unpin", self.docs), ("pin", self.docs)])
        self.assertEqual(self.log(session=self.code)[1], 7)
        self.assertEqual(self.log(session="s_none")[1], 0)
        self.assertEqual((self.log(surface="code")[1], self.log(surface="chat")[1]), (7, 0))
        self.assertEqual((self.log(model="claude-opus-5-5")[1], self.log(model="claude-haiku-5-5")[1]), (7, 0))
        self.assertEqual((self.log(since="2999-01-01")[1], self.log(since="2000-01-01")[1]), (0, 7))
        self.assertEqual(self.log(limit=2, offset=1)[0], [("pin", self.entry), ("moved", self.moved)])

    def test_memory_pin_reads_the_log_with_no_quote_and_changes_nothing(self):
        before = self.log()
        text = ok(self.chat_ctx, "memory_pin", history=True)             # any seat may read it
        self.assertIn("Pin log, newest first: 7 in all, 1 to 7 here. Every pin, unpin, moved pin and refused try.",
                      text)
        self.assertIn(f"REFUSED pin of {self.box} by memory_pin · session {self.code} (code)", text)
        self.assertIn('words: "sure"\n  why: the quoted words do not hold the word pin', text)
        self.assertIn(f"PIN MOVED to {self.moved} (the pin came from {self.deploy}) · for project website", text)
        self.assertIn(f"PIN MOVED from {self.deploy} (the pin went to {self.moved})", text)
        self.assertIn('words: "Replace it and pin it", turn 3', text)
        self.assertIn(f"UNPIN {self.docs} · session {self.code} (code), model claude-opus-5-5", text)
        self.assertIn(f"PIN {self.deploy} · for project website", text)
        one = ok(self.ctx, "memory_pin", history=True, id=self.docs)
        self.assertIn("2 in all", one)
        self.assertNotIn(f"PIN {self.deploy}", one)                      # only that entry's own pins
        self.assertIn("1 in all", ok(self.ctx, "memory_pin", history=True, kind="refused"))
        self.assertIn("0 in all", ok(self.ctx, "memory_pin", history=True, surface="chat"))
        paged = ok(self.ctx, "memory_pin", history=True, limit=2)
        self.assertIn("7 in all, 1 to 2 here", paged)
        self.assertIn("(5 more: history with offset 2)", paged)
        self.assertIn("kind must be one of pin, unpin, moved, refused", fail(self.ctx, "memory_pin", history=True,
                                                                             kind="deleted"))
        self.assertEqual(self.log(), before)

    def test_memory_pin_narrows_the_log_by_session_model_and_time(self):
        """The three filters the tool passes on under other names: session_filter, model_filter and since. A second
        session, on another model, has one refused try; the oldest pin is set back a year."""
        other = open_session(self.ctx)
        ok(self.ctx, "memory_open", session=other, model="claude-sonnet-5-5")
        self.store.record_prompt(other, "Sure.")
        fail(self.ctx, "memory_pin", session=other, id=self.docs, quote="sure")
        with self.store.connect() as conn:
            conn.execute("UPDATE pin_events SET at = '2025-12-01T09:00:00.000000Z' WHERE pid = "
                         "(SELECT min(pid) FROM pin_events)")

        def history(**narrowed):
            return ok(self.chat_ctx, "memory_pin", history=True, **narrowed)
        self.assertIn("8 in all", history())
        mine, theirs = history(session_filter=self.code), history(session_filter=other)
        self.assertIn("7 in all, 1 to 7 here", mine)
        self.assertNotIn(f"session {other}", mine)
        self.assertIn("1 in all, 1 to 1 here", theirs)
        self.assertIn(f"REFUSED pin of {self.docs} by memory_pin · session {other} (code), model claude-sonnet-5-5",
                      theirs)
        self.assertNotIn(f"session {self.code}", theirs)
        self.assertIn("0 in all", history(session_filter="s_none"))
        self.assertIn("7 in all", history(model_filter="claude-opus-5-5"))
        sonnet = history(model_filter="claude-sonnet-5-5")
        self.assertIn("1 in all", sonnet)
        self.assertIn(f"session {other} (code), model claude-sonnet-5-5", sonnet)
        self.assertIn("0 in all", history(model_filter="claude-haiku-5-5"))
        self.assertIn("8 in all", history(since="2025-01-01"))
        recent = history(since="2026-01-01")
        self.assertIn("7 in all", recent)                                # all but the pin set back a year
        self.assertNotIn(f"\n\n2025-12-01 09:00Z  PIN {self.deploy}", recent)
        self.assertIn(f"2025-12-01 09:00Z  PIN {self.deploy}", history(since="2025-01-01"))
        self.assertIn("7 in all", history(since="7d"))                   # a span, counted back from now
        self.assertIn("0 in all", history(since="2999-01-01"))
        both = history(session_filter=self.code, model_filter="claude-opus-5-5", since="2026-01-01")
        self.assertIn("6 in all", both)                                  # the three narrow together
        self.assertIn("since must be an ISO time", fail(self.ctx, "memory_pin", history=True, since="yesterday"))


class PinnedReadTests(LogCase):
    def test_a_journal_entry_that_was_unpinned_leaves_the_pinned_list_and_the_pinned_search(self):
        """A journal entry has no pinned flag: it is pinned while the latest event on its record is a pin. Unpinned,
        it leaves both reads and stays in the store; pinned again, it is back in both."""
        query = "deploy window website"
        self.say("Unpin it.")
        self.assertIn(f"{self.entry} is unpinned", self.pin(self.entry, "Unpin it", unpin=True))
        listed = ok(self.ctx, "memory_recent", session=self.code, pinned=True)
        self.assertIn("Pinned now: 1 in all, 1 to 1 here", listed)
        self.assertNotIn(self.entry, listed)
        self.assertNotIn("The deploy window is 05:00 UTC.", listed)
        found = ok(self.ctx, "memory_search", session=self.code, query=query, pinned=True)
        self.assertIn(self.moved, found)                                 # the pinned record is found as before
        self.assertNotIn(self.entry, found)
        self.assertIn(self.entry, ok(self.ctx, "memory_search", session=self.code, query=query))    # still stored
        self.say(f"Pin {self.entry}.")
        self.pin(self.entry, "Pin")
        self.assertIn("Pinned now: 2 in all", ok(self.ctx, "memory_recent", session=self.code, pinned=True))
        self.assertIn(self.entry, ok(self.ctx, "memory_recent", session=self.code, pinned=True))
        self.assertIn(self.entry, ok(self.ctx, "memory_search", session=self.code, query=query, pinned=True))

    def test_each_page_of_the_pinned_list_says_where_it_is_and_what_is_left(self):
        """A page in the middle too: the first of three, the second and the third, and one past the end."""
        self.say(f"Pin {self.box}.")
        self.pin(self.box, "Pin")                                        # three pinned now, this one the latest

        def page(offset):
            return ok(self.ctx, "memory_recent", session=self.code, pinned=True, limit=1, offset=offset)
        first, middle, last, past = page(0), page(1), page(2), page(3)
        self.assertIn("Pinned now: 3 in all, 1 to 1 here", first)
        self.assertIn("(2 more: memory_recent with pinned and offset 1)", first)
        self.assertIn("Pinned now: 3 in all, 2 to 2 here", middle)
        self.assertIn("(1 more: memory_recent with pinned and offset 2)", middle)
        self.assertIn("Pinned now: 3 in all, 3 to 3 here", last)
        self.assertNotIn("more: memory_recent", last)
        self.assertIn("Pinned now: 3 in all", past)
        self.assertNotIn(" here", past.split("\n")[0])
        self.assertNotIn("more: memory_recent", past)
        for text, shown in ((first, "The website builds on the build box."),
                            (middle, "The deploy window is 05:00 UTC."),
                            (last, "Website deploys run at 05:00 UTC since the new host.")):
            for line in ("The website builds on the build box.", "The deploy window is 05:00 UTC.",
                         "Website deploys run at 05:00 UTC since the new host."):
                self.assertEqual(line in text, line == shown, (shown, line))        # each page its own entry alone

    def test_memory_recent_with_pinned_lists_every_pin_whole_with_its_words(self):
        text = ok(self.ctx, "memory_recent", session=self.code, pinned=True)
        self.assertIn("Pinned now: 2 in all, 1 to 2 here", text)
        self.assertIn("Website deploys run at 05:00 UTC since the new host.", text)
        self.assertIn("The deploy window is 05:00 UTC.", text)                       # the journal entry too
        self.assertIn('on "Replace it and pin it", turn 3 · session', text)
        self.assertIn("pinned for project website", text)                            # the moved pin kept its project
        self.assertNotIn("Docs are plain and direct.", text)                         # unpinned
        self.assertNotIn("03:00 UTC", text)                                          # the pin moved off it
        self.assertLess(text.index(self.entry), text.index(self.moved))              # the latest pin first
        paged = ok(self.ctx, "memory_recent", session=self.code, pinned=True, limit=1)
        self.assertIn("Pinned now: 2 in all, 1 to 1 here", paged)
        self.assertIn("(1 more: memory_recent with pinned and offset 1)", paged)
        self.assertIn(self.moved, ok(self.ctx, "memory_recent", session=self.code, pinned=True, limit=1, offset=1))
        only = ok(self.ctx, "memory_recent", session=self.code, pinned=True, kinds=["decision"])
        self.assertIn("Pinned now: 1 in all", only)
        self.assertIn("Nothing is pinned that matches.",
                      ok(self.ctx, "memory_recent", session=self.code, pinned=True, subject="billing"))

    def test_memory_recent_with_pinned_narrows_by_since(self):
        """The pinned list's since had no test before this one. It narrows by when the entry was written, as the list
        without pinned does, not by when it was pinned; and it says so when nothing is left."""
        with self.store.connect() as conn:               # the record was written long before it was pinned
            conn.execute("UPDATE records SET created_at = ? WHERE id = ?", ("2025-12-01T09:00:00.000000Z", self.moved))

        def pinned(**narrow):
            return ok(self.ctx, "memory_recent", session=self.code, pinned=True, **narrow)
        for since in ("2025-12-02", "2025-12-01T09:00:00.000001Z", "7d", "12h", "30m"):
            with self.subTest(since=since):
                text = pinned(since=since)
                self.assertIn("Pinned now: 1 in all, 1 to 1 here", text)
                self.assertIn(self.entry, text)                        # the journal entry, written just now
                self.assertNotIn(self.moved, text)
        for since in ("2025-12-01", "2025-12-01T09:00:00Z", "2025-01-01"):      # at its own time, it is in
            with self.subTest(since=since):
                text = pinned(since=since)
                self.assertIn("Pinned now: 2 in all, 1 to 2 here", text)
                self.assertIn(self.moved, text)
        nothing = pinned(since="2999-01-01")
        self.assertIn("Pinned now: 0 in all. Nothing is pinned that matches.", nothing)
        self.assertNotIn(self.entry, nothing)
        self.assertIn("Pinned now: 1 in all", pinned(since="2025-01-01", kinds=["decision"], subject="website"))
        self.assertIn("Pinned now: 0 in all. Nothing is pinned that matches.",       # with the others, all must hold
                      pinned(since="7d", kinds=["decision"], subject="website"))
        self.assertIn("since must be an ISO time (2026-01-15 or 2026-01-15T12:00:00Z) or a span like 7d, 12h, 30m",
                      fail(self.ctx, "memory_recent", session=self.code, pinned=True, since="yesterday"))

    def test_a_pin_from_before_and_a_replaced_pinned_record_say_so(self):
        old = self.store.insert_record(kind="fact", text="Kept from before.", text_norm="kept from before.",
                                       source="stated", pinned=True, session=self.code, surface="code")
        with self.store.connect() as conn:                    # replaced before pins moved with a correction
            conn.execute("UPDATE records SET supersedes = ? WHERE id = ?", (old, self.box))
        text = ok(self.ctx, "memory_recent", session=self.code, pinned=True)
        self.assertIn("Pinned now: 3 in all", text)
        block = text.split("Kept from before.", 1)[1]
        self.assertIn("no words on record", block)
        self.assertIn(f"replaced by {self.box}: no opening shows it, and it stays pinned until it is unpinned", block)

    def test_memory_search_with_pinned_finds_only_what_is_pinned_now(self):
        loose = self.note("The website deploy window was talked over, and nothing was pinned.")
        everything = ok(self.ctx, "memory_search", session=self.code, query="deploy window website")
        self.assertIn(self.box, everything)
        self.assertIn(loose, everything)
        pinned = ok(self.ctx, "memory_search", session=self.code, query="deploy window website", pinned=True)
        self.assertIn(self.moved, pinned)
        self.assertIn(self.entry, pinned)                                            # a pinned journal entry
        self.assertNotIn(loose, pinned)                                              # and not one that is not
        self.assertNotIn(self.box, pinned)
        self.assertNotIn(f"{self.deploy}  decision", pinned)                         # its pin moved away
        self.assertNotIn(self.docs, ok(self.ctx, "memory_search", session=self.code, query="docs plain direct",
                                       pinned=True))


class PageTests(LogCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(create_app(self.ctx.config, self.store))

    def get(self, path):
        return self.client.get(path, headers=basic("me", TOKEN))

    def test_the_pins_page_shows_what_is_pinned_with_the_users_words_and_the_whole_log(self):
        page = self.get("/store/pins")
        self.assertEqual(page.status_code, 200)
        text = page.text
        self.assertIn("<h2>Pinned now</h2>", text)
        self.assertIn("<p>2 pinned. Every opening carries the pinned ones.</p>", text)
        now, log = text.split('<h2 id="log">The pin log</h2>')
        self.assertIn(f"/store/entry/{self.moved}", now)
        self.assertIn(f"/store/entry/{self.entry}", now)
        self.assertIn("“Replace it and pin it”", now)
        self.assertNotIn(f"/store/entry/{self.docs}", now)
        self.assertIn("7 in all: every pin, unpin, moved pin and refused try, newest first.", log)
        self.assertIn("refused pin, by memory_pin", log)
        self.assertIn("the quoted words do not hold the word pin", log)
        self.assertIn("pin moved here from", log)
        self.assertIn("pin moved to", log)
        self.assertIn("claude-opus-5-5", log)
        self.assertIn(f">{self.code[:8] if len(self.code) > 12 else self.code} (code)<", log)
        self.assertNotIn("<script", text)

    def test_the_page_filters_what_is_pinned_and_the_log(self):
        self.assertIn("<p>1 pinned.", self.get("/store/pins?kind=note").text)
        self.assertIn("<p>1 pinned.", self.get("/store/pins?project=website&kind=decision").text)
        self.assertIn("<p>0 pinned.", self.get("/store/pins?project=billing").text)
        refused = self.get("/store/pins?what=refused").text.split('<h2 id="log">')[1]
        self.assertIn("1 in all", refused)
        self.assertNotIn("pin moved", refused)
        self.assertIn("2 in all", self.get("/store/pins?what=moved").text)
        self.assertIn("0 in all", self.get("/store/pins?surface=chat").text)
        self.assertIn("7 in all", self.get(f"/store/pins?session={self.code}&model=claude-opus-5-5").text)
        self.assertIn("0 in all", self.get("/store/pins?since=2999-01-01").text)
        for bad in ("what=deleted", "kind=secret", "since=yesterday", "project=A%20B", "page=0"):
            with self.subTest(bad=bad):
                self.assertEqual(self.get(f"/store/pins?{bad}").status_code, 400)

    def test_pins_with_no_words_and_replaced_pinned_records_are_set_apart(self):
        old = self.store.insert_record(kind="fact", text="Kept from before.", text_norm="kept from before.",
                                       source="stated", pinned=True, session=self.code, surface="code")
        gone = self.store.insert_record(kind="fact", text="An older pinned line.", text_norm="an older pinned line.",
                                        source="stated", pinned=True, session=self.code, surface="code")
        with self.store.connect() as conn:
            conn.execute("UPDATE records SET supersedes = ? WHERE id = ?", (gone, self.box))
        text = self.get("/store/pins").text
        self.assertIn("<p>3 pinned, and 1 more that was replaced.", text)
        self.assertIn("1 of them has no words on record: it was pinned before", text)
        current, replaced = text.split("<h2>Pinned, and replaced since</h2>")
        self.assertIn(f"/store/entry/{old}", current)
        self.assertIn(f"/store/entry/{gone}", replaced.split('<h2 id="log">')[0])
        self.assertIn("none on record", current)

    def test_every_tag_in_use_is_listed_and_opens_what_carries_it(self):
        self.write("A hostile tag is only text.", tags=["café", HOSTILE])
        teaser = self.get("/store/pins").text.split('<h2 id="tags">Tags</h2>')[1]
        self.assertIn("tags are in use. The", teaser)
        self.assertIn("/store/tags\">every tag</a>", teaser)
        self.assertIn(">deploy</a>", teaser)                               # the most used are on the page itself
        text = self.get("/store/tags").text
        tags = text
        self.assertIn("tags are in use, the most used first", tags)
        self.assertLess(tags.index(">deploy</a>"), tags.index(">style</a>"))    # three entries before one
        only = self.get("/store/tags?q=dep").text
        self.assertIn("1 tag holds “dep”. It opens every record", html.unescape(only))
        self.assertNotIn(">style</a>", only)
        self.assertIn("No tag matches.", self.get("/store/tags?q=zzz").text)
        with mock.patch.object(viewer, "TAGS_PAGE_LIMIT", 2):
            first = self.get("/store/tags").text
            self.assertIn("/store/tags?page=2\">More</a>", first)
            self.assertNotIn(">deploy</a>", self.get("/store/tags?page=2").text)
        self.assertEqual(self.get("/store/tags?q=" + "x" * 81).status_code, 400)
        for tag, records, journal in (("deploy", 2, 1), ("c++", 1, 0), ("style", 1, 0), ("café", 1, 0)):
            with self.subTest(tag=tag):
                row = re.search(r">" + re.escape(tag) + r"</a></td><td class=\"n\">(\d+)</td><td class=\"n\">(\d+)</td>", tags)
                self.assertIsNotNone(row, tag)
                self.assertEqual((int(row.group(1)), int(row.group(2))), (records, journal))
        self.assertNotIn("<script>alert(1)</script>", text)                 # a tag is text, never markup
        page = self.get("/store/tag?name=deploy").text
        self.assertIn("3 entries carry the tag", page)
        for entry in (self.deploy, self.box, self.entry):
            self.assertIn(f"/store/entry/{entry}", page)
        self.assertNotIn(f"/store/entry/{self.docs}", page)
        plus = self.get("/store/tag?name=c%2B%2B").text                     # every tag a seat can write
        self.assertIn("1 entry carries the tag", plus)
        self.assertIn(f"/store/entry/{self.deploy}", plus)
        self.assertIn("1 entry carries the tag", self.get("/store/tag?name=caf%C3%A9").text)
        self.assertIn("No entry carries it.", self.get("/store/tag?name=nothing-here").text)
        self.assertEqual(self.get("/store/tag").status_code, 400)
        self.assertEqual(self.get("/store/tag?name=" + "x" * 81).status_code, 400)

    def test_an_entrys_page_shows_its_pins_and_the_search_takes_pinned_only(self):
        entry = self.get(f"/store/entry/{self.deploy}").text
        self.assertIn("<h2>Pins</h2>", entry)
        self.assertIn("pin moved to", entry)
        plain = self.write("Never pinned, never tried.")
        self.assertNotIn("<h2>Pins</h2>", self.get(f"/store/entry/{plain}").text)
        found = self.get("/store/search?q=deploy+window+website&form=1&journal=1&pinned=1").text
        self.assertIn(f"/store/entry/{self.moved}", found)
        self.assertNotIn(f"/store/entry/{self.box}", found)
        self.assertIn('name="pinned" value="1" checked', found)
        self.assertIn('href="https://', self.get("/store").text)
        self.assertIn("/store/pins\">Pins and tags</a>", self.get("/store").text)

    def test_the_pages_need_the_login(self):
        for path in ("/store/pins", "/store/tags", "/store/tag?name=deploy"):
            self.assertEqual(self.client.get(path).status_code, 401)


class OpeningTests(unittest.TestCase):
    """Every opening carries every pin, one line each: memory_open and the opening a session reads at its start, in
    Claude Code and in Codex, whatever the session's project. The lines are shortened evenly before any pin is
    left out."""

    def setUp(self):
        self.ctx = make_ctx(surface="code")
        self.store = self.ctx.store

    def pins(self, count, words=30, subject="website"):
        made = []
        for i in range(count):
            text = f"Pinned fact {i}: " + "pinned words " * words
            made.append(self.store.insert_record(kind="preference", text=text, text_norm=text.lower(),
                                                 source="stated", pinned=True, subject=subject))
        return made

    def lines(self, text):
        section = re.split(r"Pinned: \d+, every one of them, one line each[^\n]*\n", text, maxsplit=1)[1]
        section = section.split("\n\n", 1)[0]
        return [line.strip() for line in section.split("\n")]

    def opening(self, session_id="5e4d3c2b-1a09-4f8e-8d7c-6b5a4f3e2d1c", cwd="/workspace/website"):
        out = hooks.hook_start(self.store, {"session_id": session_id, "cwd": cwd, "hook_event_name": "SessionStart"})
        return out["hookSpecificOutput"]["additionalContext"]

    def test_the_pin_line_and_how_the_lines_shorten(self):
        pin = {"id": "r_0123456789", "kind": "preference", "subject": "website", "created_at": "2026-10-12T08:00:00Z",
               "text": "Plain and direct docs,   no em dashes anywhere in them, ever, for any reader at all, and "
                       "that holds for every page.", "pin": {"project": "docs"}}
        line = render.pin_line(pin, 80)
        self.assertTrue(line.startswith("r_0123456789  preference · docs · 2026-10-12: Plain and direct docs, no em"))
        self.assertEqual(len(line.split(": ", 1)[1]), 80)                       # its first 80 characters
        self.assertEqual(render.pin_line(pin, 0), "r_0123456789  preference · docs · 2026-10-12")
        self.assertEqual(render.pin_line({**pin, "pin": None, "text": "Short."}, 80),
                         "r_0123456789  preference · website · 2026-10-12: Short.")
        many = [{**pin, "id": f"r_{i:010x}"} for i in range(30)]
        whole = render.pins_section(many, 100_000)
        self.assertEqual(whole.count("\n"), 30)
        self.assertIn("Pinned: 30, every one of them, one line each (each whole: memory_recent with pinned", whole)
        tight = render.pins_section(many, 2600)                                 # not room for 80 characters each
        lengths = {len(line.split(": ", 1)[1]) for line in tight.split("\n")[1:]}
        self.assertLessEqual(len(tight), 2600)
        self.assertEqual(len(lengths), 1)                                       # every line shortened the same
        shortened = lengths.pop()
        self.assertTrue(render.PIN_TEXT_LEAST <= shortened < 80)
        self.assertEqual(tight.count("r_00000000"), 30)                         # and no pin left out
        labels = render.pins_section(many, 1700)                                # no room for any text: labels alone
        self.assertEqual([line.strip() for line in labels.split("\n")[1:]][0], "r_0000000000  preference · docs · 2026-10-12")
        ids = render.pins_section(many, 700)                                    # then the ids alone
        self.assertEqual([line.strip() for line in ids.split("\n")[1:]][:2], [many[0]["id"], many[1]["id"]])
        self.assertEqual(ids.count("r_00000000"), 30)
        few = render.pins_section(many, 330)                                    # and only then is one left out
        self.assertLessEqual(len(few), 330)
        self.assertRegex(few, r"\(\+\d+ more pinned: memory_recent with pinned\)$")
        self.assertEqual(render.pins_section([], 100), "Pinned\n  none yet.")

    def test_memory_open_carries_every_pin_and_they_take_no_room_from_the_rest(self):
        made = self.pins(34)
        sid = open_session(self.ctx)
        note = re.search(r"note (j_[0-9a-f]{10}) written", ok(
            self.ctx, "journal_write", session=sid, kind="note", text="A pinned note.", **{"for": "all"})).group(1)
        self.store.pin(note, pinned=True, project=None, words=PinWords(quote="pin it"), fields={"session": sid})
        for i in range(12):
            ok(self.ctx, "memory_record", session=sid, kind="fact", source="stated",
               text=f"Recent fact {i}: " + "recent words " * 30)
        text = ok(self.ctx, "memory_open", session=sid)
        lines = self.lines(text)
        self.assertEqual(len(lines), 35)                                        # 34 records and the journal entry
        self.assertTrue(all(entry in text for entry in made + [note]))
        self.assertTrue(all(len(line.split(": ", 1)[1]) <= 80 for line in lines))
        self.assertTrue(lines[0].startswith(note + "  note"))                   # the latest pin first
        self.assertEqual(len(re.findall(r"Recent fact \d+:", text)), 10)        # all ten recent records still fit
        unpinned = ok(as_surface(self.ctx, "chat"), "memory_open")
        self.assertEqual(len(self.lines(unpinned)), 35)                         # in every session's opening

    def test_the_session_opening_carries_every_pin_under_its_ceiling(self):
        made = self.pins(34)
        context = self.opening()
        self.assertLessEqual(len(context), hooks.START_BUDGET)
        self.assertEqual(hooks.START_BUDGET, 9500)
        lines = self.lines(context)
        self.assertEqual(len(lines), 34)
        self.assertTrue(all(entry in context for entry in made))
        self.assertEqual({len(line.split(": ", 1)[1]) for line in lines}, {80})  # 34 pins fit at 80 characters
        more = self.pins(26, subject="billing")                                 # 60 pins: shortened, none left out
        context = self.opening("6f5e4d3c-2b1a-4098-8f7e-6d5c4b3a2f1e")
        self.assertLessEqual(len(context), hooks.START_BUDGET)
        lines = self.lines(context)
        self.assertEqual(len(lines), 60)
        self.assertTrue(all(entry in context for entry in made + more))
        lengths = {len(line.split(": ", 1)[1]) for line in lines}                # every line by the same amount
        self.assertLessEqual(max(lengths) - min(lengths), 1)                    # (one less where a cut met a space)
        self.assertTrue(render.PIN_TEXT_LEAST <= max(lengths) < 80)
        self.assertNotIn("more pinned", context)
        self.assertIn("Latest handoff", context + ok(self.ctx, "memory_open"))   # and the rest still has room
        still_more = self.pins(60, subject="storefront")                        # 120 pins: no text, none left out
        context = self.opening("7a6f5e4d-3c2b-4a19-9f8e-7d6c5b4a3f2e")
        self.assertLessEqual(len(context), hooks.START_BUDGET)
        self.assertTrue(all(entry in context for entry in made + more + still_more))
        self.assertNotIn("more pinned", context)
        self.assertNotIn("Pinned fact", context)                                # the lines carry no text now

    def test_a_replaced_pinned_record_is_in_no_opening(self):
        [old] = self.pins(1)
        new = self.store.insert_record(kind="fact", text="Its replacement.", text_norm="its replacement.",
                                       source="stated")
        with self.store.connect() as conn:                    # replaced before pins moved with a correction
            conn.execute("UPDATE records SET supersedes = ? WHERE id = ?", (old, new))
        self.assertIn("Pinned\n  none yet.", ok(self.ctx, "memory_open"))
        self.assertNotIn(old, self.opening())


class StoreTests(unittest.TestCase):
    def test_a_layout_22_store_gains_the_refusals_table_and_keeps_everything_else(self):
        ctx = make_ctx()
        kept = ctx.store.insert_record(kind="fact", text="Kept as it is.", text_norm="kept as it is.", source="stated",
                                       pinned=True)
        rewind(db_path_of(ctx), 22)                         # main's layout 22, exactly (helpers.rewind)
        conn = sqlite3.connect(db_path_of(ctx))
        before = (conn.execute("SELECT * FROM records ORDER BY rid").fetchall(),
                  conn.execute("SELECT * FROM pin_events ORDER BY pid").fetchall())
        conn.close()
        moved = Store(db_path_of(ctx))
        self.assertEqual((moved.meta_get("schema_version"), SCHEMA_VERSION), ("26", 26))
        conn = sqlite3.connect(db_path_of(ctx))
        self.assertEqual((conn.execute("SELECT * FROM records ORDER BY rid").fetchall(),
                          conn.execute("SELECT * FROM pin_events ORDER BY pid").fetchall()), before)
        self.assertEqual(conn.execute("SELECT count(*) FROM pin_refusals").fetchone()[0], 0)
        conn.close()
        self.assertEqual(moved.pin_log(kind="refused"), ([], 0))
        self.assertEqual([pin["id"] for pin in moved.pins_now()], [kept])

    def test_the_pins_of_now_carry_the_latest_pin_and_tags_are_counted_once_each(self):
        ctx = make_ctx(surface="code")
        store = ctx.store
        sid = open_session(ctx)
        first = store.insert_record(kind="fact", text="One.", text_norm="one.", source="stated", tags=["a", "b"])
        store.insert_record(kind="fact", text="Two.", text_norm="two.", source="stated", tags=["a"])
        who = {"session": sid, "surface": "code"}
        store.pin(first, pinned=True, project="alpha", words=PinWords(quote="pin it", turn=1, sentence="Pin it."),
                  fields=who)
        store.pin(first, pinned=True, project="beta", words=PinWords(quote="pin it under beta", turn=2,
                                                                     sentence="Pin it under beta."), fields=who)
        [pin] = store.pins_now()
        self.assertEqual((pin["id"], pin["table"], pin["pin"]["project"], pin["pin"]["quote"], pin["pin"]["turn"]),
                         (first, "record", "beta", "pin it under beta", 2))
        self.assertEqual(store.tags_in_use(), [{"tag": "a", "records": 2, "journal": 0},
                                               {"tag": "b", "records": 1, "journal": 0}])
        rows, total = store.tagged("a", limit=1)
        self.assertEqual((len(rows), total, rows[0]["table"]), (1, 2, "record"))


if __name__ == "__main__":
    unittest.main()
