"""The model chain: refusals move to the next model, key errors to the next key, transient errors up to the worker."""

import json
import unittest

from parsica_chronicle.config import ApiKey
from parsica_chronicle.llm import (ChainFailed, InvalidOutput, KeyRing, ModelChain, NoKeys, OutOfRoom, Reply,
                             classify_status, clean_error, cost_usd, cut_by_thinking, price)

from fakes import KEY_A, KEY_B, FakeTransport, key_error, model_error, ok_reply, refusal, transient

MODELS = ("claude-sonnet-5", "claude-haiku-5-5", "claude-sonnet-4-6")


def chain(transport, keys=(ApiKey("default", KEY_A),), models=MODELS, attempts=None):
    return ModelChain(transport, KeyRing(keys), models, "low",
                      on_attempt=(attempts.append if attempts is not None else None))


def run(c, validate=lambda data: data):
    return c.run(system="s", user="u", schema={"type": "object"}, max_tokens=100, validate=validate)


class PriceTests(unittest.TestCase):
    def test_prices(self):
        self.assertEqual(price("claude-haiku-5-5"), (0.10, 0.50))
        self.assertEqual(price("claude-sonnet-4-6-20260101"), (3.00, 15.00))
        self.assertIsNone(price("claude-unknown-9"))
        self.assertEqual(cost_usd("claude-sonnet-5", 1_000_000, 100_000), 3.0)
        self.assertEqual(cost_usd("claude-haiku-5-5", 800, 400), 0.00028)
        self.assertIsNone(cost_usd("claude-unknown-9", 10, 10))

    def test_status_classes(self):
        self.assertEqual([classify_status(s) for s in (401, 402, 403)], ["key"] * 3)
        self.assertEqual([classify_status(s) for s in (408, 409, 429, 500, 529)], ["transient"] * 5)
        self.assertEqual([classify_status(s) for s in (400, 404, 413, 422)], ["model"] * 4)

    def test_error_text_is_masked(self):
        self.assertNotIn("ghp_", clean_error("bad header gh" + "p_" + "F" * 36))


class ChainTests(unittest.TestCase):
    def test_the_primary_answers(self):
        attempts = []
        transport = FakeTransport()
        result = run(chain(transport, attempts=attempts))
        self.assertEqual((result.model, result.requested_model), ("claude-sonnet-5", "claude-sonnet-5"))
        self.assertEqual([c["model"] for c in transport.calls], ["claude-sonnet-5"])
        self.assertEqual(transport.calls[0]["effort"], "low")
        self.assertEqual([(a.model, a.outcome, a.key_label) for a in attempts], [("claude-sonnet-5", "ok", "default")])
        self.assertEqual(attempts[0].cost_usd, cost_usd("claude-sonnet-5", 800, 400))

    def test_the_result_names_the_model_the_provider_said_answered(self):
        """The provider's own name for the model that answered (a snapshot id, say)
        rides the result beside the name the settings gave; none when the provider named none, or named what is
        not a model's name."""
        for said, answered in (("claude-sonnet-5-20261001", "claude-sonnet-5-20261001"),
                               ("claude-sonnet-5", "claude-sonnet-5"), ("", None), ("not a model's name", None)):
            with self.subTest(said=said):
                transport = FakeTransport({"claude-sonnet-5": [ok_reply(said)]})
                result = run(chain(transport))
                self.assertEqual((result.model, result.requested_model, result.answered),
                                 ("claude-sonnet-5", "claude-sonnet-5", answered))

    def test_a_refusal_moves_to_the_next_model(self):
        attempts = []
        transport = FakeTransport({"claude-sonnet-5": [refusal("claude-sonnet-5", "cyber")]})
        result = run(chain(transport, attempts=attempts))
        self.assertEqual((result.model, result.requested_model), ("claude-haiku-5-5", "claude-sonnet-5"))
        self.assertEqual([(a.model, a.outcome, a.detail) for a in attempts],
                         [("claude-sonnet-5", "refused", "cyber"), ("claude-haiku-5-5", "ok", None)])

    def test_every_model_refusing_fails_with_each_category(self):
        transport = FakeTransport({m: [refusal(m, c)] for m, c in zip(MODELS, ("cyber", "bio", "frontier_llm"))})
        with self.assertRaises(ChainFailed) as ctx:
            run(chain(transport))
        message = str(ctx.exception)
        for part in ("claude-sonnet-5 refused (cyber)", "claude-haiku-5-5 refused (bio)",
                     "claude-sonnet-4-6 refused (frontier_llm)"):
            self.assertIn(part, message)
        self.assertEqual(len(ctx.exception.attempts), 3)
        self.assertFalse(ctx.exception.retryable)                     # the same refusals would come back

    def test_model_errors_cut_output_and_bad_json_move_on(self):
        cut = Reply(model="claude-haiku-5-5", text='{"gist": "', stop_reason="max_tokens", input_tokens=5, output_tokens=100)
        transport = FakeTransport({"claude-sonnet-5": [model_error(404)], "claude-haiku-5-5": [cut],
                                   "claude-sonnet-4-6": [Reply(model="claude-sonnet-4-6", text="not json", stop_reason="end_turn")]})
        with self.assertRaises(ChainFailed) as ctx:
            run(chain(transport))
        details = [a.detail for a in ctx.exception.attempts]
        self.assertIn("404 model not found", details[0])
        self.assertEqual(details[1], "output cut at 100 tokens")
        self.assertTrue(details[2].startswith("unusable output"))

    def test_output_that_fails_validation_moves_on(self):
        def validate(data):
            if data.get("gist") == "bad":
                raise InvalidOutput("empty gist")
            return data
        transport = FakeTransport({"claude-sonnet-5": [ok_reply("claude-sonnet-5", {"gist": "bad"})]})
        result = run(chain(transport), validate=validate)
        self.assertEqual(result.model, "claude-haiku-5-5")

    def test_a_transient_error_moves_to_the_next_model(self):
        attempts = []
        transport = FakeTransport({"claude-sonnet-5": [transient(529)]})
        result = run(chain(transport, attempts=attempts))
        self.assertEqual(result.model, "claude-haiku-5-5")
        self.assertEqual([(a.model, a.outcome) for a in attempts], [("claude-sonnet-5", "error"), ("claude-haiku-5-5", "ok")])

    def test_a_chain_spent_on_anything_but_refusals_can_be_retried(self):
        transport = FakeTransport({"claude-sonnet-5": [refusal("claude-sonnet-5")], "claude-haiku-5-5": [transient(429)],
                                   "claude-sonnet-4-6": [transient(500)]})
        with self.assertRaises(ChainFailed) as ctx:
            run(chain(transport))
        self.assertTrue(ctx.exception.retryable)
        self.assertIn("claude-haiku-5-5 error (429 overloaded)", str(ctx.exception))

    def test_a_rejected_key_is_disabled_and_the_next_key_used(self):
        keys = (ApiKey("default", KEY_A), ApiKey("backfill", KEY_B))
        ring = KeyRing(keys)
        transport = FakeTransport({"claude-sonnet-5": [key_error(401)]})
        result = ModelChain(transport, ring, MODELS, "low").run(system="s", user="u", schema={}, max_tokens=10,
                                                                validate=lambda d: d)
        self.assertEqual(result.model, "claude-sonnet-5")
        self.assertEqual([c["api_key"] for c in transport.calls], [KEY_A, KEY_B])
        self.assertEqual(ring.status(), [{"label": "default", "state": "disabled", "reason": "401 invalid x-api-key"},
                                         {"label": "backfill", "state": "ok"}])
        self.assertNotIn(KEY_A, json.dumps(ring.status()))

    def test_no_key_left(self):
        transport = FakeTransport({"claude-sonnet-5": [key_error(403)]})
        with self.assertRaises(NoKeys):
            run(chain(transport))
        with self.assertRaises(NoKeys) as ctx:
            run(chain(FakeTransport(), keys=()))
        self.assertIn("no API key is configured", str(ctx.exception))

    def test_keys_take_turns(self):
        ring = KeyRing((ApiKey("a", KEY_A), ApiKey("b", KEY_B)))
        self.assertEqual([ring.take().label for _ in range(4)], ["a", "b", "a", "b"])
        ring.disable("a", "401")
        self.assertEqual([ring.take().label for _ in range(2)], ["b", "b"])
        self.assertEqual((ring.configured, ring.enabled), (2, 1))



def thought(model, *, text="", thinking=None, output=100):
    """A reply that stopped at its limit: with no answer, or with *thinking* of its *output* tokens spent thinking."""
    return Reply(model=model, text=text, stop_reason="max_tokens", input_tokens=5, output_tokens=output,
                 thinking_tokens=thinking)


class ThinkingCutTests(unittest.TestCase):
    """A reply cut at its limit by the model's thinking is asked again with more room, and is never taken as an
    input that holds too much: nothing is split on it."""

    FIRST, SECOND = MODELS[0], MODELS[1]

    def run_cut(self, script, **options):
        self.transport, self.attempts = FakeTransport(script), []
        return chain(self.transport, attempts=self.attempts).run(
            system="s", user="u", schema={"type": "object"}, max_tokens=100, validate=lambda data: data, **options)

    def rooms(self):
        return [(c["model"], c["max_tokens"]) for c in self.transport.calls]

    def test_what_counts_as_cut_by_thinking(self):
        self.assertTrue(cut_by_thinking(thought("m")))                               # no answer at all
        self.assertTrue(cut_by_thinking(thought("m", text="  \n")))
        self.assertTrue(cut_by_thinking(thought("m", text='{"records": [', thinking=50)))    # half of what it wrote
        self.assertFalse(cut_by_thinking(thought("m", text='{"records": [', thinking=49)))   # the answer took more
        self.assertFalse(cut_by_thinking(thought("m", text='{"records": [')))        # an answer, and no count given
        self.assertFalse(cut_by_thinking(Reply(model="m", text="", stop_reason="end_turn", thinking_tokens=90,
                                               output_tokens=100)))                  # it was not cut

    def test_a_reply_cut_by_thinking_is_asked_again_on_the_same_model_with_twice_the_room(self):
        result = self.run_cut({self.FIRST: [thought(self.FIRST, thinking=100), ok_reply(self.FIRST, {"a": 1})]},
                              stop_when_cut=True)
        self.assertEqual((result.model, result.data), (self.FIRST, {"a": 1}))
        self.assertEqual(self.rooms(), [(self.FIRST, 100), (self.FIRST, 200)])
        first, second = self.attempts
        self.assertEqual((first.outcome, first.thinking_cut, first.detail),
                         ("error", True, "output cut at 100 tokens by thinking (100 of its 100 tokens were "
                                         "thinking); one more try with room for 200"))
        self.assertEqual((second.outcome, second.thinking_cut), ("ok", False))

    def test_a_reply_with_no_answer_and_no_count_is_asked_again_too(self):
        self.run_cut({self.FIRST: [thought(self.FIRST), ok_reply(self.FIRST, {"a": 1})]})
        self.assertEqual(self.rooms(), [(self.FIRST, 100), (self.FIRST, 200)])
        self.assertIn("by thinking (no answer came)", self.attempts[0].detail)

    def test_cut_by_thinking_twice_moves_to_the_next_model_and_never_splits(self):
        result = self.run_cut({self.FIRST: [thought(self.FIRST, thinking=100), thought(self.FIRST, thinking=200,
                                                                                         output=200)]},
                              stop_when_cut=True)                    # a job that splits when it hears OutOfRoom
        self.assertEqual(result.model, self.SECOND)
        self.assertEqual(self.rooms(), [(self.FIRST, 100), (self.FIRST, 200), (self.SECOND, 100)])
        self.assertEqual([a.thinking_cut for a in self.attempts], [True, True, False])
        self.assertIn("output cut at 200 tokens by thinking (200 of its 200 tokens were thinking), the second time",
                      self.attempts[1].detail)

    def test_every_model_cut_by_thinking_fails_the_chain_and_can_be_tried_again(self):
        script = {m: [thought(m, thinking=100), thought(m, thinking=200, output=200)] for m in MODELS}
        with self.assertRaises(ChainFailed) as failed:
            self.run_cut(script, stop_when_cut=True)
        self.assertTrue(failed.exception.retryable)
        self.assertEqual(len(self.transport.calls), 6)

    def test_an_answer_that_is_too_long_still_runs_out_of_room(self):
        with self.assertRaises(OutOfRoom) as out:                    # thinking took little: the answer is too long
            self.run_cut({self.FIRST: [thought(self.FIRST, text='{"records": [', thinking=10)]}, stop_when_cut=True)
        self.assertEqual((out.exception.max_tokens, self.rooms()), (100, [(self.FIRST, 100)]))
        self.assertFalse(self.attempts[0].thinking_cut)
        with self.assertRaises(OutOfRoom) as out:                    # and after more room, when the answer fills it
            self.run_cut({self.FIRST: [thought(self.FIRST, thinking=100),
                                       thought(self.FIRST, text='{"records": [', thinking=20, output=200)]},
                         stop_when_cut=True)
        self.assertEqual((out.exception.max_tokens, self.rooms()), (200, [(self.FIRST, 100), (self.FIRST, 200)]))


if __name__ == "__main__":
    unittest.main()
