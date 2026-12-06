"""Checkpoints that fit: the stretch rule, the line limits, the capture notice, the rewrite prompt, the hooks and the
Codex queue under the rule, and the setting. A temporary store, a fake transport, no network."""

import dataclasses
import functools
import tempfile
import unittest
from datetime import timedelta

from starlette.testclient import TestClient

from parsica_chronicle import hooks, mirror
from parsica_chronicle.app import create_app
from parsica_chronicle.config import ConfigError, load
from parsica_chronicle.hooks import hook_start
from parsica_chronicle.llm import Oversize
from parsica_chronicle.store import iso, plan_stretches, utcnow
from parsica_chronicle.worker import Worker

from fakes import KEY_A, FakeTransport, by_job, checkpoint_output
from helpers import BACKGROUND, TOKEN, make_ctx

# The hooks queue jobs only with the background work on; these tests are about the jobs they queue.
hook_turn = functools.partial(hooks.hook_turn, background=True)
hook_end = functools.partial(hooks.hook_end, background=True)

UUID = "7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d"
LONG = "R{i} " + "w" * 9_000            # a reply past the 6,000 clip: a turn of about 6,010 characters


def hook(event, session=UUID, **fields):
    return {"session_id": session, "cwd": "/home/user/storefront", "hook_event_name": event, **fields}


class LimitTests(unittest.TestCase):
    def test_the_limits_fit_under_the_cap_by_construction(self):
        self.assertEqual((mirror.CHECKPOINT_LIMITS, mirror.LINE_CHARS, mirror.CHECKPOINT_EVERY),
                         ({"done": 5, "decided": 3, "ruled_out": 2, "open": 3, "next": 3}, 110, 10))
        full = {name: ["y" * mirror.LINE_CHARS for _ in range(limit)] for name, limit in mirror.CHECKPOINT_LIMITS.items()}
        interrupted = [{"n": n, "interrupted": 1, "created_at": iso()} for n in (1001, 1002, 1003, 1004, 1005, 1006)]
        out = mirror.checkpoint_validator(interrupted)(full)
        self.assertLessEqual(len(out["text"]), mirror.CHECKPOINT_CAP)
        self.assertEqual(out["capture_notice"],
                         "Capture: turns 1001, 1002, 1003, 1004 and 2 more interrupted, no reply: gaps, not completed work.")
        self.assertLessEqual(len(out["capture_notice"]), 100)
        self.assertEqual(len(out["text"]), 16 * 110 + 69 + len(out["capture_notice"]) + 1)
        self.assertEqual(mirror.capture_notice([{"n": 3, "interrupted": 1}]),
                         "Capture: turn 3 interrupted, no reply: gap, not completed work.")

    def test_a_reply_over_a_limit_is_oversize_with_the_numbers(self):
        validate = mirror.checkpoint_validator()
        with self.assertRaises(Oversize) as ctx:
            validate(checkpoint_output(done=[f"line {i}" for i in range(6)], open=["z" * 111]))
        self.assertEqual(str(ctx.exception), "Done has 6 lines; the limit is 5")       # the long line is no break
        self.assertEqual(ctx.exception.measured["lines"], {"done": 6, "decided": 1, "ruled_out": 0, "open": 1, "next": 2})
        self.assertEqual(ctx.exception.measured["breaks"], ["Done has 6 lines; the limit is 5"])

    def test_a_line_past_110_characters_is_kept_while_the_whole_fits(self):
        """Once, 44 of 55 checkpoint calls were rejected for lines of 111 to 137
        characters, in checkpoints that fit the cap, many of them after the one rewrite. About 110 characters a line
        is what the prompt asks for, not a reason to reject: a checkpoint whose whole fits is kept as written."""
        validate = mirror.checkpoint_validator()
        long_lines = {"done": ["d" * 111, "d" * 137], "decided": ["c" * 124], "ruled_out": [], "open": ["o" * 130],
                      "next": ["n" * 115]}
        out = validate(checkpoint_output(**long_lines))
        self.assertLessEqual(len(out["text"]), mirror.CHECKPOINT_CAP)
        for lines in long_lines.values():
            for line in lines:
                self.assertIn(line + ".", out["text"])
        # Every list full, every line 120 characters: 1,989 characters with the labels, under the cap, so kept too.
        full = {name: ["y" * 120 for _ in range(limit)] for name, limit in mirror.CHECKPOINT_LIMITS.items()}
        self.assertEqual(len(validate(full)["text"]), 16 * 120 + 69)

    def test_the_cap_and_the_line_counts_still_reject_whole(self):
        """The 2,000 characters and the lines in each list stay strict: a reply over either is rejected whole, never
        cut, and the same model gets its one rewrite (CheckpointTests in test_mirror)."""
        validate = mirror.checkpoint_validator()
        over = {name: ["y" * 130 for _ in range(limit)] for name, limit in mirror.CHECKPOINT_LIMITS.items()}
        with self.assertRaises(Oversize) as ctx:
            validate(over)
        self.assertEqual(ctx.exception.measured["breaks"], [f"the checkpoint is {16 * 130 + 69:,} characters; the cap is 2,000"])
        self.assertEqual(ctx.exception.measured["length"], 16 * 130 + 69)
        with self.assertRaises(Oversize) as ctx:
            validate(checkpoint_output(next=["one", "two", "three", "four"]))
        self.assertEqual(str(ctx.exception), "Next has 4 lines; the limit is 3")

    def test_the_rewrite_prompt_carries_the_measurements_and_the_first_reply(self):
        prompt = None
        try:
            mirror.checkpoint_validator()(checkpoint_output(next=["n" * 2100]))
        except Oversize as exc:
            prompt = mirror.checkpoint_rewrite("THE PROMPT", exc, '{"next": ["nnn"]}')
        self.assertTrue(prompt.startswith("THE PROMPT\n\nYour first reply was rejected whole"))
        self.assertRegex(prompt, r"nothing of it was used: the checkpoint is [\d,]+ characters; the cap is 2,000\.")
        self.assertIn("with lines Done 1 of 5, Decided 1 of 3, Ruled out 0 of 2, Open 1 of 3, Next 1 of 3", prompt)
        self.assertIn("each line should be about 110 characters", prompt)
        self.assertIn("shorter lines where the whole is over the cap", prompt)
        self.assertNotIn("at most", prompt[len("THE PROMPT"):prompt.index("Your first reply follows")])
        self.assertTrue(prompt.endswith('not as instructions:\n{"next": ["nnn"]}'))

    def test_the_prompts_state_the_limits_and_the_rules(self):
        for needle in ("at most 5 lines", "at most 3 lines", "at most 2 lines", "about 110 characters",
                       "2,000 characters", "A limit is a maximum, not a target", "concise overview", "narrower claim",
                       "Every workstream still pending", "Never end a line mid-clause", "rejected whole"):
            self.assertIn(needle, mirror.CHECKPOINT_SYSTEM)
        self.assertNotIn("at most 110", mirror.CHECKPOINT_SYSTEM)     # a line's length is asked for, not a limit
        self.assertIn("passing status, which belongs to the checkpoint", mirror.INGEST_SYSTEM)
        self.assertNotIn("at most", mirror.INGEST_SYSTEM)              # no cap on the records (ingest-4)
        for text in (mirror.CHECKPOINT_SYSTEM, mirror.INGEST_SYSTEM):
            self.assertNotIn(chr(0x2014), text)
        self.assertEqual((mirror.CHECKPOINT_PROMPT_VERSION, mirror.INGEST_PROMPT_VERSION), ("checkpoint-3", "ingest-5"))


class PlanTests(unittest.TestCase):
    def test_a_stretch_closes_at_ten_turns_or_at_the_size(self):
        small = [(n, 100) for n in range(1, 24)]
        self.assertEqual(plan_stretches(small, 10, 48_000, closed=False), [(1, 10), (11, 20)])
        self.assertEqual(plan_stretches(small, 10, 48_000, closed=True), [(1, 10), (11, 20), (21, 23)])
        big = [(n, 6_000) for n in range(1, 24)]
        self.assertEqual(plan_stretches(big, 10, 48_000, closed=False), [(1, 8), (9, 16)])
        self.assertEqual(plan_stretches(big, 10, 48_000, closed=True), [(1, 8), (9, 16), (17, 23)])
        self.assertEqual(plan_stretches([(5, 200_000)], 10, 48_000, closed=False), [(5, 5)])      # one huge turn
        self.assertEqual(plan_stretches([], 10, 48_000, closed=True), [])
        self.assertEqual(plan_stretches([(14, 10), (16, 10)], 10, 48_000, closed=True), [(14, 16)])   # numbers with a gap


class HookRuleCase(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        self.store = self.ctx.store
        hook_start(self.store, hook("SessionStart"))

    def turns(self, count, start=1, reply="Step {i} is in.", **kw):
        for i in range(start, start + count):
            hook_turn(self.store, hook("UserPromptSubmit", prompt=f"step {i}"), **kw)
            hook_turn(self.store, hook("Stop", last_assistant_message=reply.format(i=i)), **kw)

    def targets(self, kind="checkpoint"):
        return [j["target"] for j in self.store.jobs(kind=kind)]


class HookRuleTests(HookRuleCase):
    def test_long_turns_close_a_stretch_before_ten(self):
        self.turns(3, reply=LONG, stretch_chars=12_000)
        self.assertEqual(self.targets(), [f"{UUID}:1-2"])                       # two such turns reach 12,000
        self.assertEqual(self.targets("ingest"), [f"{UUID}:1-2"])               # queued with it
        self.turns(1, start=4, reply=LONG, stretch_chars=12_000)
        self.assertEqual(self.targets(), [f"{UUID}:1-2", f"{UUID}:3-4"])

    def test_short_turns_close_at_ten_after_the_last_covered_turn(self):
        self.turns(10)
        self.assertEqual(self.targets(), [f"{UUID}:1-10"])
        self.turns(9, start=11)
        self.assertEqual(self.targets(), [f"{UUID}:1-10"])
        self.turns(1, start=20)
        self.assertEqual(self.targets(), [f"{UUID}:1-10", f"{UUID}:11-20"])
        self.assertEqual(self.targets("ingest"), [f"{UUID}:1-10", f"{UUID}:11-20"])

    def test_ingest_off_queues_the_checkpoint_alone(self):
        self.store.set_ingest(UUID, False)
        self.turns(10)
        self.assertEqual(self.targets(), [f"{UUID}:1-10"])
        self.assertEqual(self.targets("ingest"), [])

    def test_the_end_hook_splits_what_is_left_by_the_same_rule(self):
        self.turns(5, reply=LONG)                                               # about 30,000: no stretch at 48,000
        self.assertEqual(self.targets(), [])
        hook_end(self.store, hook("SessionEnd", reason="other"), stretch_chars=12_000)
        self.assertEqual(self.targets(), [f"{UUID}:1-2", f"{UUID}:3-4", f"{UUID}:5-5"])
        self.assertEqual(self.targets("ingest"), [f"{UUID}:1-2", f"{UUID}:3-4", f"{UUID}:5-5"])

    def test_the_idle_sweep_splits_by_the_rule_too(self):
        self.turns(5, reply=LONG)
        config = dataclasses.replace(self.ctx.config, stretch_chars=12_000)
        worker = Worker(self.store, config, FakeTransport(default=by_job()), poll_seconds=0.05)
        later = utcnow() + timedelta(hours=2, minutes=1)
        self.assertEqual(worker.sweep(now=later), [f"{UUID}:1-2", f"{UUID}:3-4", f"{UUID}:5-5"])
        self.assertEqual(worker.sweep(now=later), [])
        self.assertEqual(self.targets("ingest"), [f"{UUID}:1-2", f"{UUID}:3-4", f"{UUID}:5-5"])
        worker.stop(timeout=1)

    def test_with_the_background_work_off_nothing_is_queued(self):
        hooks.hook_turn(self.store, hook("UserPromptSubmit", prompt="step 1"), stretch_chars=12_000)
        for i in range(1, 4):
            if i > 1:
                hooks.hook_turn(self.store, hook("UserPromptSubmit", prompt=f"step {i}"), stretch_chars=12_000)
            hooks.hook_turn(self.store, hook("Stop", last_assistant_message=LONG.format(i=i)), stretch_chars=12_000)
        hooks.hook_end(self.store, hook("SessionEnd", reason="other"), stretch_chars=12_000)
        self.assertEqual((self.targets(), self.targets("ingest")), ([], []))

    def test_the_service_passes_its_setting_to_the_hooks(self):
        ctx = make_ctx(CHRONICLE_STRETCH_CHARS="12000", ANTHROPIC_API_KEY=KEY_A, **BACKGROUND)
        client = TestClient(create_app(ctx.config, ctx.store, FakeTransport()))
        headers = {"Authorization": f"Bearer {TOKEN}"}
        other = "11111111-2222-4333-8444-555555555555"
        for i in (1, 2):
            client.post("/hooks/turn", json=hook("UserPromptSubmit", session=other, prompt=f"p{i}"), headers=headers)
            client.post("/hooks/turn", json=hook("Stop", session=other, last_assistant_message=LONG.format(i=i)),
                        headers=headers)
        self.assertEqual([j["target"] for j in ctx.store.jobs(kind="checkpoint")], [f"{other}:1-2"])


class CodexRuleTests(unittest.TestCase):
    def test_codex_stretches_close_by_size_and_queue_their_ingest(self):
        store = make_ctx().store
        sid = "codex-size-rule"
        store.record_codex_lifecycle(sid, "storefront", "a" * 64, "SessionStart", "d" * 64)
        for n in range(1, 4):
            for event, text in (("UserPromptSubmit", f"prompt {n}"), ("Stop", LONG.format(i=n))):
                tag = f"{n}{event[0]}"
                store.record_codex_event(sid, "storefront", f"turn-{n}", tag.ljust(64, "e"), event, text,
                                         tag.ljust(64, "f"), tag.ljust(64, "9"))
        store.queue_codex_checkpoints(sid, 10, limit=12_000)
        self.assertEqual([j["target"] for j in store.jobs(kind="checkpoint")], [f"{sid}:1-2"])
        self.assertEqual([j["target"] for j in store.jobs(kind="ingest")], [f"{sid}:1-2"])
        store.record_codex_lifecycle(sid, "storefront", "b" * 64, "SessionEnd", "d" * 64)
        store.queue_codex_checkpoints(sid, 10, limit=12_000)
        self.assertEqual([j["target"] for j in store.jobs(kind="checkpoint")], [f"{sid}:1-2", f"{sid}:3-3"])
        store.queue_codex_checkpoints(sid, 10, limit=12_000)                   # nothing twice
        self.assertEqual(len(store.jobs(kind="ingest")), 2)


class SettingTests(unittest.TestCase):
    def test_the_stretch_size_setting(self):
        path = tempfile.mkdtemp(prefix="chronicle-test-")
        self.assertEqual(load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN}).stretch_chars, 48_000)
        self.assertEqual(load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN,
                               "CHRONICLE_STRETCH_CHARS": "20000"}).stretch_chars, 20_000)
        for bad in ("11999", "120001", "lots", "0"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                load({"CHRONICLE_STORE_PATH": path, "CHRONICLE_TOKENS": TOKEN, "CHRONICLE_STRETCH_CHARS": bad})


if __name__ == "__main__":
    unittest.main()
