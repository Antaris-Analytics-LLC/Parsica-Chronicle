"""The model's check of a link the rule proposed (store layout 11). With the background work on, each update and
challenge the rule proposes goes to the model once, with both entries; confirm marks it confirmed by the model, reject
undoes it, and either way the link keeps the model, the prompt's version and why. Related links and the links a session
made are not checked. "chronicle links check" gives the count and the cost first, then queues the links already in a
store. Every prompt the background work sends is in docs/background-prompts.md, word for word.

Stores are temporary folders only, and no model is called: the transport is a fake.
"""

import dataclasses
import io
import logging
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from parsica_chronicle import dedup, enrich, linkcheck, linkrules, mirror
from parsica_chronicle.__main__ import main
from parsica_chronicle.llm import Result
from parsica_chronicle.store import SCHEMA_VERSION, Store, iso
from parsica_chronicle.viewer import entry_page
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, ok_reply
from helpers import BACKGROUND, TOKEN, make_ctx, ok, open_session, record_id, rewind

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())   # the failures below are on purpose
logging.getLogger("parsica_chronicle.worker").propagate = False

# The page on what the background work sends, every prompt among it.
BACKGROUND_DOC = (Path(__file__).resolve().parent.parent / "docs" / "background-prompts.md").read_text(encoding="utf-8")
WHY = "the same retry cap, raised from 10 to 20"


def answer(verdict, why=WHY):
    """The fake model: a verdict for a link check, a good description for anything else."""
    def reply(model, user):
        if user.startswith("Proposed link:"):
            return ok_reply(model, {"verdict": verdict, "why": why}, tokens=(300, 60))
        return ok_reply(model)
    return reply


class CheckCase(unittest.TestCase):
    env = {"ANTHROPIC_API_KEY": KEY_A, **BACKGROUND}

    def setUp(self):
        self.ctx = make_ctx(surface="chat", **self.env)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        self.transport = FakeTransport(default=answer("confirm"))
        self.worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05)
        self.session = open_session(self.ctx)

    def record(self, text, **fields):
        return ok(self.ctx, "memory_record", session=self.session, kind="fact", source="stated", text=text,
                  subject="chronicle", **fields)

    def update(self):
        """Two records the rule links: the newer updates the older. Returns (reply, link)."""
        record_id(self.record("The retry cap is 10."))
        reply = self.record("The retry cap is 20.")
        [link] = [l for l in self.store.links_for(record_id(reply)) if l["kind"] == "updates"]
        return reply, link

    def drain(self):
        while self.worker.run_once():
            pass

    def checks(self):
        return [call for call in self.transport.calls if call["user"].startswith("Proposed link:")]


class CheckTests(CheckCase):
    def test_with_the_background_work_on_a_rule_link_is_checked_and_confirmed(self):
        reply, link = self.update()
        self.assertIn("The background work's model will check it.", reply)
        self.assertEqual([j["target"] for j in self.store.jobs(kind="link_check")], [f"link:{link['id']}"])
        self.drain()
        checked = self.store.get_link(link["id"])
        self.assertEqual((checked["confirmed_by"], checked["confirmed_model"], checked["confirmed_basis"],
                          checked["checked_prompt"]), ("model", "claude-sonnet-5", WHY, "link-check-1"))
        self.assertIsNone(checked["reversed_at"])
        with self.store.connect() as conn:
            purposes = [row["purpose"] for row in conn.execute("SELECT purpose FROM calls ORDER BY id").fetchall()]
        self.assertIn("link_check", purposes)
        self.assertEqual(len(self.checks()), 1)

    def test_the_check_names_the_model_its_provider_said_answered(self):
        confirm = answer("confirm")
        self.transport.default = lambda model, user: dataclasses.replace(confirm(model, user),
                                                                         model=model + "-20261001")
        _reply, link = self.update()
        self.drain()
        self.assertEqual(self.store.get_link(link["id"])["confirmed_model"], "claude-sonnet-5-20261001")

    def test_a_rejected_link_is_undone_by_the_model_and_never_proposed_again(self):
        self.transport.default = answer("reject", "different caps: one for uploads, one for retries")
        _reply, link = self.update()
        self.drain()
        undone = self.store.get_link(link["id"])
        self.assertEqual((undone["reversed_by"], undone["reversed_model"], undone["reversed_basis"],
                          undone["checked_prompt"]),
                         ("model", "claude-sonnet-5", "different caps: one for uploads, one for retries",
                          "link-check-1"))
        self.assertEqual(linkrules.propose(self.store, link["from_id"]), [])

    def test_the_message_holds_the_kind_the_rules_reason_and_both_entries_newer_first(self):
        _reply, link = self.update()
        self.drain()
        [call] = self.checks()
        self.assertEqual(call["system"], linkcheck.SYSTEM_PROMPT)
        lines = call["user"].split("\n")
        self.assertEqual(lines[0], "Proposed link: the newer entry updates the older entry.")
        self.assertEqual(lines[1], f"Why the rule proposed it: {link['basis']}")
        self.assertRegex(lines[2], r"^Newer entry, written \d{4}-\d\d-\d\d, project chronicle: The retry cap is 20\.$")
        self.assertRegex(lines[3], r"^Older entry, written \d{4}-\d\d-\d\d, project chronicle: The retry cap is 10\.$")

    def test_a_long_entry_is_shown_by_its_head_and_tail(self):
        link = {"kind": "updates", "basis": "a value changed"}
        long_text = "start " + "word " * 1000 + "end"
        prompt = linkcheck.user_prompt(link, {"text": long_text, "created_at": "2026-02-02T00:00:00Z"},
                                       {"text": "short", "created_at": "2026-02-01T00:00:00Z"})
        newer = prompt.split("\n")[2]
        self.assertIn("characters cut ...]", newer)
        self.assertTrue(newer.endswith("word end"))
        self.assertLess(len(newer), linkcheck.TEXT_CHARS + 120)

    def test_related_links_and_a_sessions_own_links_are_not_checked(self):
        record_id(self.record("The nightly backup job copies the store to the bucket."))
        record_id(self.record("The nightly backup job copies the journal to the bucket."))      # related, 71%
        claim = record_id(self.record("The restore drill passed on a fresh disk."))
        proof = record_id(self.record("Restore drill log for the fresh disk, all tables present."))
        ok(self.ctx, "memory_link", session=self.session, kind="supports", source="verified",
           **{"from": proof, "to": claim})
        self.assertEqual(self.store.jobs(kind="link_check"), [])

    def test_with_the_background_work_off_nothing_is_queued_and_the_reply_says_nothing_of_a_check(self):
        ctx = make_ctx(surface="chat")
        session = open_session(ctx)
        ok(ctx, "memory_record", session=session, kind="fact", source="stated", text="The retry cap is 10.")
        reply = ok(ctx, "memory_record", session=session, kind="fact", source="stated", text="The retry cap is 20.")
        self.assertIn(" updates ", reply)
        self.assertNotIn("will check it", reply)
        self.assertEqual(ctx.store.jobs(kind="link_check"), [])

    def test_an_answer_that_is_no_verdict_changes_nothing(self):
        self.transport.default = answer("maybe")
        _reply, link = self.update()
        self.drain()
        unchanged = self.store.get_link(link["id"])
        self.assertEqual((unchanged["confirmed_at"], unchanged["reversed_at"]), (None, None))
        self.assertTrue(self.checks())

    def test_a_why_that_holds_a_credential_is_refused_and_changes_nothing(self):
        self.transport.default = answer("confirm", f"the cap moved, see {TOKEN}")
        _reply, link = self.update()
        self.drain()
        unchanged = self.store.get_link(link["id"])
        self.assertEqual((unchanged["confirmed_at"], unchanged["reversed_at"]), (None, None))
        [job] = self.store.jobs(kind="link_check")
        self.assertEqual(job["state"], "failed")
        self.assertIn("looks like", job["last_error"])
        self.assertNotIn(TOKEN, job["last_error"])

    def test_a_confirmed_link_and_a_sessions_own_link_are_never_checked_even_when_a_check_is_queued(self):
        _reply, link = self.update()
        self.drain()
        claim = record_id(self.record("The restore drill passed on a fresh disk."))
        doubt = record_id(self.record("The restore drill log shows two tables missing."))
        made = ok(self.ctx, "memory_link", session=self.session, kind="challenges", source="inferred",
                  **{"from": doubt, "to": claim})
        writers = made.split()[1].rstrip(":")
        for target in (link["id"], writers):
            self.assertIsNotNone(self.store.queue_job("link_check", f"link:{target}"))
        self.drain()
        self.assertEqual(len(self.checks()), 1)                     # the first check, and no other
        self.assertIsNone(self.store.get_link(writers)["confirmed_at"])

    def test_a_why_over_the_cap_changes_nothing(self):
        self.transport.default = answer("confirm", "x" * (linkcheck.WHY_CHARS + 1))
        _reply, link = self.update()
        self.drain()
        self.assertIsNone(self.store.get_link(link["id"])["confirmed_at"])

    def test_records_the_background_work_writes_get_their_links_checked_too(self):
        session = self.store.register_session("bg-session", "code", subject="chronicle")
        record_id(self.record("The retry cap is 10."))
        records = [{"kind": "fact", "text": "The retry cap is 20."}]
        result = Result(model="claude-sonnet-5", requested_model="claude-sonnet-5",
                        data={"raw": {"records": records}, "records": records})
        mirror.apply_ingest(self.store, session, 1, 1, [{"n": 1, "created_at": iso()}], result)
        self.assertEqual(len(self.store.jobs(kind="link_check")), 1)

    def test_a_link_undone_before_its_check_is_left_alone(self):
        _reply, link = self.update()
        ok(self.ctx, "memory_link", session=self.session, undo=link["id"], basis="not the same cap")
        self.drain()
        self.assertEqual(self.checks(), [])
        self.assertEqual(self.store.get_link(link["id"])["reversed_by"], "writer")

    def test_the_viewer_shows_who_confirmed_with_which_model_and_prompt(self):
        _reply, link = self.update()
        self.drain()
        page = entry_page(self.store, link["from_id"], base="")
        self.assertIn(f"live, confirmed by the model, ", page)
        self.assertIn(f"(claude-sonnet-5, prompt link-check-1): {WHY}", page)


class CommandTests(CheckCase):
    def run_check(self, *argv, env=None):
        folder = str(self.store.db_path.parent)
        with mock.patch.dict(os.environ, env or {}, clear=False), redirect_stdout(io.StringIO()) as out:
            code = main(["links", "check", "--store", folder, *argv])
        return code, out.getvalue()

    def background(self):
        return {**self.env, "CHRONICLE_PRICE_IN": "1.00", "CHRONICLE_PRICE_OUT": "5.00"}

    def test_a_dry_run_gives_the_count_and_the_estimate_and_queues_nothing(self):
        _reply, link = self.update()
        with self.store.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE kind = 'link_check'")    # as on a store written before the check
        code, out = self.run_check("--dry-run", env=self.background())
        self.assertEqual(code, 0)
        self.assertIn("1 links the rule proposed await the model's check (1 updates, 0 challenges).", out)
        self.assertIn("Estimate: about $0.0006 with claude-sonnet-5 and prompt link-check-1", out)
        self.assertIn("Nothing was queued.", out)
        self.assertEqual(self.store.jobs(kind="link_check"), [])
        code, out = self.run_check(env=self.background())
        self.assertEqual(code, 0)
        self.assertIn("Queued 1; 0 were already queued.", out)
        self.assertEqual([j["target"] for j in self.store.jobs(kind="link_check")], [f"link:{link['id']}"])

    def test_with_the_background_work_off_it_counts_and_queues_nothing(self):
        self.update()
        with self.store.connect() as conn:
            conn.execute("DELETE FROM jobs WHERE kind = 'link_check'")
        off = {"CHRONICLE_PROVIDER": ""}
        code, out = self.run_check(env=off)
        self.assertEqual(code, 2)
        self.assertIn("The background work is off (CHRONICLE_PROVIDER is not set), so no model checks them.", out)
        self.assertEqual(self.store.jobs(kind="link_check"), [])


class UpgradeTests(unittest.TestCase):
    def test_a_layout_10_store_takes_link_check_jobs_and_keeps_its_jobs(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-") + "/chronicle.db"
        store = Store(path)
        kept = store.queue_job("enrich", "record:r_0123456789")
        rewind(path, 10)
        conn = sqlite3.connect(path)
        with self.assertRaises(Exception):
            conn.execute("INSERT INTO jobs (kind, target, created_at) VALUES ('link_check', 'link:x', 'now')")
        conn.close()
        upgraded = Store(path)
        self.assertEqual(upgraded.meta_get("schema_version"), str(SCHEMA_VERSION))
        self.assertEqual(SCHEMA_VERSION, 26)
        self.assertEqual([(j["id"], j["kind"], j["target"]) for j in upgraded.jobs()],
                         [(kept, "enrich", "record:r_0123456789")])
        self.assertIsNotNone(upgraded.queue_job("link_check", "link:l_0123456789"))
        with upgraded.connect() as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(links)").fetchall()}
            indexes = {row["name"] for row in conn.execute("PRAGMA index_list(jobs)").fetchall()}
        self.assertTrue({"confirmed_model", "confirmed_basis", "checked_prompt"} <= columns)
        self.assertTrue({"jobs_state", "jobs_claim"} <= indexes)
        Store(path)                                                       # opening again changes nothing


class DocumentTests(unittest.TestCase):
    def test_every_prompt_the_background_work_sends_is_in_its_document_word_for_word(self):
        for name, prompt in (("enrich", enrich.SYSTEM_PROMPT), ("checkpoint", mirror.CHECKPOINT_SYSTEM),
                             ("ingest", mirror.INGEST_SYSTEM), ("judge", mirror.JUDGE_SYSTEM),
                             ("judge's mark", mirror.JUDGE_MARK), ("link check", linkcheck.SYSTEM_PROMPT),
                             ("link check message", linkcheck.USER_TEMPLATE), ("duplicates label", dedup.LABEL_SYSTEM)):
            with self.subTest(prompt=name):
                self.assertIn(prompt, BACKGROUND_DOC)
        for version in (enrich.PROMPT_VERSION, mirror.CHECKPOINT_PROMPT_VERSION, mirror.INGEST_PROMPT_VERSION,
                        mirror.JUDGE_PROMPT_VERSION, linkcheck.PROMPT_VERSION, dedup.PROMPT_VERSION):
            with self.subTest(version=version):
                self.assertIn(f"`{version}`", BACKGROUND_DOC)


if __name__ == "__main__":
    unittest.main()
