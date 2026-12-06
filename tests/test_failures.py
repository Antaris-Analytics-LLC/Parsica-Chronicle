"""Failures you cannot miss: the line every opening starts with while any job has failed and is not cleared, the two
ways a failure is cleared, the jobs command, /health and stats, store layout 15. A temporary store, a fake transport,
no network."""

import io
import logging
import unittest
from contextlib import redirect_stderr, redirect_stdout

from starlette.testclient import TestClient

from parsica_chronicle.__main__ import main
from parsica_chronicle.app import create_app
from parsica_chronicle.hooks import START_BUDGET, hook_start
from parsica_chronicle.render import failure_line, short_reason
from parsica_chronicle.store import SCHEMA_VERSION, Store, utcnow
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, by_job, refusal
from helpers import BACKGROUND, TOKEN, make_ctx, ok, open_session, record_id, temp_store_path, rewind

UUID = "3c2b1a09-8f7e-4d6c-9b5a-4f3e2d1c0b9a"

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())   # the failures below are on purpose
logging.getLogger("parsica_chronicle.worker").propagate = False


def start_payload():
    return {"session_id": UUID, "cwd": "/home/user/storefront", "hook_event_name": "SessionStart"}


class FailureCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        self.transport = FakeTransport(default=by_job())
        self.worker = Worker(self.store, self.ctx.config, self.transport, poll_seconds=0.05)

    def tearDown(self):
        self.worker.stop(timeout=2)

    def drain(self):
        while self.worker.run_once():
            pass

    def fail_enrich(self, text):
        """A record whose enrichment every model refuses: one failed job, open."""
        sid = open_session(self.ctx)
        for model in self.ctx.config.models:
            self.transport.script[model] = [refusal(model, "cyber")]
        rid = record_id(ok(self.ctx, "memory_record", session=sid, kind="fact", text=text, source="stated"))
        self.drain()
        job = self.store.latest_job("enrich", f"record:{rid}")
        self.assertEqual(job["state"], "failed")
        return rid, job

    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([*argv, "--store", str(self.ctx.config.store_path)])
        return code, out.getvalue(), err.getvalue()


class LineTests(FailureCase):
    def test_no_failure_no_line(self):
        self.assertIsNone(failure_line(self.store))
        self.assertTrue(ok(self.ctx, "memory_open").startswith("Session s_"))
        out = hook_start(self.store, start_payload())
        self.assertTrue(out["hookSpecificOutput"]["additionalContext"].startswith("Chronicle session for this"))

    def test_the_line_opens_memory_open_and_the_code_opening(self):
        self.fail_enrich("A note about exploit mitigations")
        today = utcnow()
        line = failure_line(self.store)
        self.assertEqual(line, f"Chronicle: 1 job failed and not cleared (1 enrich), newest {today.day} {today:%b}: "
                               "enrich refused; details on /health.")
        self.assertTrue(ok(self.ctx, "memory_open").startswith(line + "\n\nSession s_"))
        out = hook_start(self.store, start_payload())
        context = out["hookSpecificOutput"]["additionalContext"]
        self.assertTrue(context.startswith(f"{line}\n\nChronicle session for this Claude Code session: {UUID}"))
        self.assertLessEqual(len(context), START_BUDGET)
        self.assertNotIn("Chronicle:", ok(self.ctx, "journal_read"))     # the line is the opening's, not every reply's

    def test_counts_by_kind_and_names_the_newest(self):
        self.store.queue_job("checkpoint", f"{UUID}:1-10")      # fails: the session is not in the store
        self.store.queue_job("checkpoint", f"{UUID}:11-20")
        self.store.queue_job("ingest", f"{UUID}:1-10")
        self.drain()
        line = failure_line(self.store)
        self.assertIn("Chronicle: 3 jobs failed and not cleared (2 checkpoint, 1 ingest), newest ", line)
        # A session's jobs run in the order of their turns: turns 1 to 10 (the checkpoint, then the ingest), then
        # the checkpoint of turns 11 to 20, whichever was queued first. So that one failed last.
        self.assertIn(": checkpoint: the session 3c2b1a09", line)
        self.assertTrue(line.endswith("; details on /health."))
        self.assertEqual(self.store.failed_open()["by_kind"], {"checkpoint": 2, "ingest": 1})


class ClearTests(FailureCase):
    def test_a_later_done_job_of_the_same_target_clears_the_failure(self):
        rid, failed = self.fail_enrich("A note about exploit mitigations")
        _other_rid, other = self.fail_enrich("Another note about exploit payloads")
        # The models answer again: a redo of the first target succeeds and clears its failure, and no other.
        self.transport.script = {}
        self.store.queue_job("enrich", f"record:{rid}")
        self.drain()
        redo = self.store.latest_job("enrich", f"record:{rid}")
        row = self.store.get_job(failed["id"])
        self.assertEqual(redo["state"], "done")
        self.assertEqual((row["state"], row["cleared_by"]), ("failed", f"job {redo['id']}"))   # the row stays, marked
        self.assertTrue(row["cleared_at"])
        self.assertIsNone(self.store.get_job(other["id"])["cleared_at"])
        self.assertIn("1 job failed and not cleared (1 enrich)", failure_line(self.store))
        self.assertTrue(self.store.get_record(rid)["enriched_at"])

    def test_a_done_job_of_another_kind_leaves_the_failure_open(self):
        """A checkpoint that lands says nothing of the same stretch's failed ingest: each kind clears its own."""
        target = f"{UUID}:1-10"
        ingest = self.store.queue_job("ingest", target)
        self.store.fail_job(ingest, "refused: a record contains what looks like a GitHub token")
        checkpoint = self.store.queue_job("checkpoint", target)
        self.assertEqual(self.store.finish_job(checkpoint), 0)
        self.assertIsNone(self.store.get_job(ingest)["cleared_at"])
        self.assertEqual(self.store.failed_open()["by_kind"], {"ingest": 1})
        again = self.store.queue_job("ingest", target)
        self.assertEqual(self.store.finish_job(again), 1)
        self.assertEqual(self.store.get_job(ingest)["cleared_by"], f"job {again}")

    def test_the_explicit_clear_marks_the_rows_and_keeps_them(self):
        _rid, failed = self.fail_enrich("A note about exploit mitigations")
        _rid2, failed2 = self.fail_enrich("Another note about exploit payloads")
        self.assertEqual(self.store.clear_failed([failed["id"]], reason="not worth a redo"), [failed["id"]])
        row = self.store.get_job(failed["id"])
        self.assertEqual((row["state"], row["cleared_by"]), ("failed", "by hand: not worth a redo"))
        self.assertTrue(row["cleared_at"])
        self.assertEqual(self.store.clear_failed([failed["id"]], reason="again"), [])         # cleared once, kept
        self.assertEqual(self.store.get_job(failed["id"])["cleared_by"], "by hand: not worth a redo")
        self.assertEqual(self.store.clear_failed([]), [])
        self.assertEqual(self.store.clear_failed(None), [failed2["id"]])                       # every open one
        self.assertEqual(self.store.get_job(failed2["id"])["cleared_by"], "by hand")
        self.assertIsNone(failure_line(self.store))
        self.assertEqual(self.store.failed_open(), {"count": 0, "by_kind": {}, "newest": None})
        self.assertEqual(len(self.store.failed_jobs()), 2)                                     # listed for good


class CommandTests(FailureCase):
    def test_jobs_failed_lists_and_jobs_clear_marks(self):
        _rid, failed = self.fail_enrich("A note about exploit mitigations")
        code, out, _err = self.run_main("jobs", "failed")
        self.assertEqual(code, 0)
        self.assertIn("1 failed job(s) not cleared (1 enrich); showing the newest 1", out)
        self.assertIn(f"job {failed['id']}  enrich record:", out)
        self.assertIn("  open\n", out)
        self.assertIn("refused (cyber)", out)
        code, out, _err = self.run_main("jobs", "clear", str(failed["id"]), "--reason", "a refusal we accept")
        self.assertEqual(code, 0)
        self.assertIn(f"cleared 1 failed job(s): {failed['id']}", out)
        self.assertEqual(self.store.get_job(failed["id"])["cleared_by"], "by hand: a refusal we accept")
        code, out, _err = self.run_main("jobs", "clear", str(failed["id"]))
        self.assertEqual(code, 0)
        self.assertIn("nothing to clear", out)
        code, out, _err = self.run_main("jobs", "failed")
        self.assertIn("0 failed job(s) not cleared; showing the newest 1", out)
        self.assertIn(" by hand: a refusal we accept\n", out)

    def test_jobs_clear_needs_ids_or_all_and_refuses_a_credential_in_the_reason(self):
        _rid, failed = self.fail_enrich("A note about exploit mitigations")
        code, _out, err = self.run_main("jobs", "clear")
        self.assertEqual(code, 2)
        self.assertIn("needs job ids or --all", err)
        code, _out, err = self.run_main("jobs", "clear", "--all", "--reason", "token=" + "x" * 40)
        self.assertEqual(code, 2)
        self.assertIn("looks like a token assignment", err)
        self.assertIsNone(self.store.get_job(failed["id"])["cleared_at"])
        code, _out, _err = self.run_main("jobs", "clear", "--all", "--reason", "the service was down")
        self.assertEqual(code, 0)
        self.assertEqual(self.store.get_job(failed["id"])["cleared_by"], "by hand: the service was down")


class HealthTests(FailureCase):
    def test_health_and_stats_count_the_open_failures(self):
        _rid, failed = self.fail_enrich("A note about exploit mitigations")
        client = TestClient(create_app(self.ctx.config, self.store, self.transport))
        health = client.get("/health", headers={"Authorization": f"Bearer {TOKEN}"}).json()
        self.assertEqual(health["failed_open"]["count"], 1)
        self.assertEqual(health["failed_open"]["by_kind"], {"enrich": 1})
        self.assertEqual(health["failed_open"]["newest"]["id"], failed["id"])
        [row] = health["failed_jobs"]
        self.assertEqual((row["id"], row["cleared_at"], row["cleared_by"]), (failed["id"], None, None))
        self.store.clear_failed([failed["id"]], reason="seen")
        health = client.get("/health", headers={"Authorization": f"Bearer {TOKEN}"}).json()
        self.assertEqual(health["failed_open"], {"count": 0, "by_kind": {}, "newest": None})
        self.assertEqual(health["failed_jobs"][0]["cleared_by"], "by hand: seen")
        code, out, _err = self.run_main("stats")
        self.assertEqual(code, 0)
        self.assertIn('"failed_open"', out)
        self.assertIn('"cleared_by": "by hand: seen"', out)


class MigrationTests(unittest.TestCase):
    def test_a_layout_14_store_gains_the_clear_marks(self):
        path = temp_store_path() + "/chronicle.db"
        store = Store(path)
        job_id = store.queue_job("enrich", "record:r_0123456789")
        store.fail_job(job_id, "on purpose")
        rewind(path, 14)
        store = Store(path)
        self.assertEqual((store.stats()["schema_version"], SCHEMA_VERSION), (26, 26))
        row = store.get_job(job_id)
        self.assertEqual((row["state"], row["cleared_at"], row["cleared_by"]), ("failed", None, None))
        self.assertEqual(store.failed_open()["count"], 1)             # still open after the move
        with store.connect() as conn:                                  # the pages table stays, as history
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0], 0)


class ReasonTests(unittest.TestCase):
    def test_short_reasons(self):
        over = ("gave up after 4 attempts: every model failed: claude-sonnet-5 error (unusable output: the checkpoint "
                "is 2,345 characters; the cap is 2,000); claude-haiku-5-5 error (unusable output: the checkpoint is "
                "2,100 characters; the cap is 2,000)")
        for kind, error, expected in (
            ("checkpoint", over, "checkpoint over the cap"),
            ("checkpoint", "every model failed: claude-sonnet-5 error (over the limits: Done has 6 lines; the limit "
                           "is 5)", "checkpoint over the cap"),
            ("enrich", "every model failed: claude-sonnet-5 refused (cyber); claude-haiku-5-5 refused (cyber)",
             "enrich refused"),
            ("ingest", "refused: a record from claude-sonnet-5 contains what looks like a GitHub token; nothing from"
                       " turns 1 to 10 was written", "ingest refused by the credential gate"),
            ("enrich", "gave up after 4 attempts: every model failed: claude-sonnet-5 error (529 overloaded)",
             "enrich gave up after 4 attempts"),
            ("checkpoint", "the target 'x' is not <session>:<from>-<to>",
             "checkpoint: the target 'x' is not <session>:<from>-<to>"),
            ("ingest", "the session 3c2b1a09-8f7e-4d6c-9b5a-4f3e2d1c0b9a is not in the store, and more words after",
             "ingest: the session 3c2b1a09-8f7e-4d6c-9b5a-4f3e2d1c0b9a is not in"),
            ("enrich", "", "enrich failed"),
            ("enrich", None, "enrich failed"),
        ):
            with self.subTest(kind=kind, error=error):
                self.assertEqual(short_reason(kind, error), expected)


if __name__ == "__main__":
    unittest.main()
