"""The redo: failed checkpoint and ingest jobs listed with their stretches, queued again under their own targets,
worked in the process for a copy where no service runs or left to the service's worker, each entry dated at its
stretch's last turn, the failed job cleared by the one that lands, and nothing twice. A temporary store, a fake
transport, no network."""

import io
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from unittest import mock

from parsica_chronicle import redo
from parsica_chronicle.__main__ import main
from parsica_chronicle.store import iso, utcnow
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, by_job, checkpoint_output, key_error
from helpers import BACKGROUND, make_ctx, temp_store_path

OLD = "11111111-2222-4333-8444-555555555555"
OVER = ("gave up after 4 attempts: every model failed: claude-sonnet-5 error (unusable output: the checkpoint is "
        "2,345 characters; the cap is 2,000); claude-haiku-5-5 error (unusable output: the checkpoint is 6,254 "
        "characters; the cap is 2,000); claude-sonnet-4-6 error (unusable output: the checkpoint is 2,002 "
        "characters; the cap is 2,000)")


class RedoCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        self.store.register_session(OLD, "code", subject="storefront")
        self.stamp = utcnow() - timedelta(days=20)
        for n in range(1, 4):
            self.store.insert_turn(OLD, n, f"old prompt {n}", f"old reply {n} " + "w" * 100,
                                   created_at=iso(self.stamp + timedelta(minutes=n)))
        with self.store.connect() as conn:
            conn.execute("UPDATE sessions SET turn_count = 3 WHERE id = ?", (OLD,))
        self.store.archive_turns(days=14)                       # the turns have moved to the archive
        self.failed = self.store.queue_job("checkpoint", f"{OLD}:1-3")
        self.store.fail_job(self.failed, OVER)

    def run_main(self, *argv, background=True):
        """The command reads its settings from the environment, as on a server: the background work's are set here,
        or taken away."""
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, BACKGROUND if background else {}):
            if not background:
                os.environ.pop("CHRONICLE_PROVIDER", None)
            with redirect_stdout(out), redirect_stderr(err):
                code = main(["redo", *argv, "--store", str(self.ctx.config.store_path)])
        return code, out.getvalue(), err.getvalue()


class DryRunTests(RedoCase):
    def test_the_dry_run_lists_each_stretch_with_its_size_and_queues_nothing(self):
        bad = self.store.queue_job("checkpoint", "not-a-stretch")
        self.store.fail_job(bad, "the target 'not-a-stretch' is not <session>:<from>-<to>")
        covered = self.store.queue_job("ingest", f"{OLD}:1-3")
        self.store.fail_job(covered, "refused: a record contains what looks like a GitHub token")
        fields = {"kind": "fact", "text": "already ingested", "text_norm": "already ingested", "source": "inferred",
                  "session": OLD, "refs": [f"turns:{OLD}#1-3"], "tags": ["auto"]}
        self.store.insert_record(kind="reference", text="a note written by hand", text_norm="a note written by hand",
                                 source="verified", session=OLD, refs=[f"turns:{OLD}#1-3"])
        code, out, _err = self.run_main("--dry-run")
        self.assertIn(f"job {covered}  ingest {OLD}:1-3  failed ", out)
        self.assertNotIn("already in the store, nothing to redo", out)          # no receipt: it was never read,
                                                                                # whatever names its turns
        self.store.write_ingest([fields], [], [], receipt={"session": OLD, "turns_from": 1, "turns_to": 3})
        code, out, _err = self.run_main("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("3 failed job(s) open: 2 checkpoint, 1 ingest", out)
        self.assertIn(f"job {self.failed}  checkpoint {OLD}:1-3  failed ", out)
        self.assertIn("3 turns (archived), 372 characters of input, the models wrote 2,345, 6,254, 2,002 characters"
                      "  to redo", out)
        self.assertIn(f"job {bad}  checkpoint not-a-stretch  failed ", out)
        self.assertIn("cannot be redone: the target 'not-a-stretch' is not <session>:<from>-<to>", out)
        self.assertIn(f"job {covered}  ingest {OLD}:1-3  failed ", out)
        self.assertIn("already in the store, nothing to redo", out)
        states = [j["state"] for j in self.store.jobs() if j["kind"] != "archive"]      # the archive job aside
        self.assertEqual(states, ["failed", "failed", "failed"])                        # nothing queued

    def test_a_stretch_the_store_already_holds_is_listed_and_not_queued(self):
        """Its checkpoint is in the store while its failed job is still open (a copy restored from before the job was
        marked, say): the redo says so, and queues nothing for it."""
        self.store.insert_journal(kind="checkpoint", text="Done: the old stretch.", tags=["auto"], session=OLD,
                                  surface="code", turns_from=1, turns_to=3, subject="storefront", infer_subject=False)
        items = redo.failed_stretches(self.store)
        self.assertEqual([(i["kind"], i["done"]) for i in items], [("checkpoint", True)])
        self.assertIn(f"job {self.failed}  checkpoint {OLD}:1-3  failed ", redo.report(items)[1])
        self.assertTrue(redo.report(items)[1].endswith("already in the store, nothing to redo"))
        self.assertEqual(redo.queue(self.store, items), [])
        self.assertEqual([j["state"] for j in self.store.jobs(kind="checkpoint")], ["failed"])
        self.assertEqual(self.store.jobs(kind="ingest"), [])

    def test_no_store_no_redo(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["redo", "--store", temp_store_path()])
        self.assertEqual(code, 2)
        self.assertIn("no store at", err.getvalue())


class RunTests(RedoCase):
    def test_run_redoes_the_stretch_dated_at_its_last_turn_and_clears_the_failure(self):
        items = redo.failed_stretches(self.store)
        self.assertEqual([(i["kind"], i["start"], i["end"], i["done"], i["archived"], i["turns"]) for i in items],
                         [("checkpoint", 1, 3, False, 3, 3)])
        targets = redo.queue(self.store, items)
        self.assertEqual(targets, [f"{OLD}:1-3"])
        self.assertEqual([j["kind"] for j in self.store.jobs(state="queued")], ["checkpoint", "ingest"])
        outcome = redo.run(self.store, self.ctx.config, FakeTransport(default=by_job()), sleep=lambda s: None, waits=3)
        self.assertEqual((outcome["left"], outcome["ran"]), (0, 5))          # the two, and three enrich jobs
        [entry] = self.store.journal_entries(kinds=["checkpoint"], session=OLD, limit=5)
        self.assertEqual((entry["turns_from"], entry["turns_to"], entry["subject"]), (1, 3, "storefront"))
        self.assertEqual(entry["created_at"], iso(self.stamp + timedelta(minutes=3)))     # dated at its last turn
        self.assertTrue(self.store.get_journal(entry["id"])["enriched_at"])                # enriched in the process too
        auto = [r for r in self.store.records_recent(limit=20) if "auto" in r["tags"]]
        self.assertEqual(len(auto), 2)
        old = self.store.get_job(self.failed)
        redone = self.store.latest_job("checkpoint", f"{OLD}:1-3")
        self.assertEqual((old["state"], old["cleared_by"]), ("failed", f"job {redone['id']}"))
        [landed] = redo.landed(self.store, targets)
        self.assertEqual((landed["entry"]["id"], landed["records"], landed["state"]), (entry["id"], 2, "done"))
        self.assertEqual(redo.failed_stretches(self.store), [])                            # twice: nothing left
        self.assertEqual(redo.report([]), ["nothing to redo: no failed checkpoint or ingest job is open"])
        self.assertIsNone(self.store.failed_open()["newest"])

    def test_without_run_the_jobs_wait_for_the_service_worker(self):
        code, out, _err = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn(f"queued 1 stretch(es) again: {OLD}:1-3", out)
        self.assertIn("The service's worker takes them", out)
        self.assertEqual([j["state"] for j in self.store.jobs(kind="checkpoint")], ["failed", "queued"])
        self.assertEqual([j["state"] for j in self.store.jobs(kind="ingest")], ["queued"])
        code, out, _err = self.run_main()                                   # again: the stretch is already waiting
        self.assertEqual(code, 0)
        self.assertIn("queued 0 stretch(es) again: none; each was already waiting", out)
        worker = Worker(self.store, self.ctx.config, FakeTransport(default=by_job()), poll_seconds=0.05)
        while worker.run_once():
            pass
        self.assertTrue(self.store.get_job(self.failed)["cleared_at"])
        self.assertIsNone(self.store.failed_open()["newest"])
        code, out, _err = self.run_main()
        self.assertIn("nothing to redo", out)

    def test_with_the_background_work_off_the_redo_says_so(self):
        code, out, _err = self.run_main(background=False)
        self.assertEqual(code, 0)
        self.assertIn(f"queued 1 stretch(es) again: {OLD}:1-3", out)
        self.assertIn("The background work is off (CHRONICLE_PROVIDER is not set), so nothing runs them until it is on",
                      out)
        code, _out, err = self.run_main("--run", background=False)          # nothing to run them with: refused
        self.assertEqual(code, 2)
        self.assertIn("--run needs the background work on", err)

    def test_run_without_the_background_work_queues_nothing(self):
        code, _out, err = self.run_main("--run", background=False)
        self.assertEqual(code, 2)
        self.assertIn("nothing was queued", err)
        self.assertEqual([j["state"] for j in self.store.jobs(kind="checkpoint")], ["failed"])
        self.assertEqual(self.store.jobs(kind="ingest"), [])

    def test_a_stretch_that_fails_again_is_reported_not_forced(self):
        too_long = checkpoint_output(done=["x" * 2100])
        transport = FakeTransport(default=by_job(checkpoint=too_long))        # every model, every time, over the cap
        targets = redo.queue(self.store, redo.failed_stretches(self.store))
        outcome = redo.run(self.store, self.ctx.config, transport, sleep=lambda s: None, waits=2)
        self.assertEqual(outcome["left"], 2)                                  # the checkpoint waits for its retry
        [landed] = redo.landed(self.store, targets)
        self.assertEqual((landed["entry"], landed["state"]), (None, "queued"))
        self.assertIn("over the limits", landed["error"])
        self.assertIsNone(self.store.get_job(self.failed)["cleared_at"])      # still open: nothing landed

    def test_a_key_the_api_rejects_stops_the_run_and_its_jobs_wait(self):
        # The API rejects the one key, so no key is left and the worker stops. The run stops with it, and the job it
        # held waits in the queue, instead of being taken again and again with no key to call with.
        transport = FakeTransport(default=key_error(401))
        redo.queue(self.store, redo.failed_stretches(self.store))
        real, claims = self.store.claim_job, []

        def claim(*args, **kwargs):
            claims.append(1)
            if len(claims) > 20:
                raise AssertionError("the run kept taking jobs after the worker stopped")
            return real(*args, **kwargs)

        with mock.patch.object(self.store, "claim_job", side_effect=claim):
            outcome = redo.run(self.store, self.ctx.config, transport, sleep=lambda s: None, waits=2)
        self.assertEqual(outcome["worker"]["state"], "stopped")
        self.assertIn("every API key is disabled", outcome["worker"]["reason"])
        self.assertEqual((outcome["ran"], outcome["left"], len(claims)), (1, 2, 1))
        self.assertEqual(len(transport.calls), 1)                          # one call; none once the key was set aside


if __name__ == "__main__":
    unittest.main()
