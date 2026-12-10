"""The two transports on the wire: what each SDK is asked to send, and how its answer becomes a Reply.

The SDKs are real and the network is not. Each transport's client is given an HTTP client that answers from
the test, so the request checked here is the one the SDK would send, and the answer is parsed by the SDK's
own types. The OpenAI tests are skipped where that SDK is not installed; it comes with the "openai" extra and
with the "test" extra.
"""

import importlib
import importlib.util
import io
import json
import logging
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from parsica_chronicle import enrich, extras, mirror
from parsica_chronicle.__main__ import main
from parsica_chronicle.config import ApiKey, ConfigError
from parsica_chronicle.llm import (AnthropicTransport, CallError, KeyRing, ModelChain, OpenAITransport,
                                   cut_by_thinking, sdk_missing,
                                   transport_for)
from parsica_chronicle.worker import Worker

from fakes import KEY_A, KEY_B, good_output
from helpers import BACKGROUND, make_config, make_ctx, ok, open_session, record_id

HAVE_OPENAI = importlib.util.find_spec("openai") is not None
MODEL = "test-model-1"                              # no real model: nothing here reaches an API
# OpenAI with a made-up model and no fallbacks named here, so a test of the transport does not change when OpenAI's
# default fallbacks do.
OPENAI = {"CHRONICLE_PROVIDER": "openai", "CHRONICLE_MODEL": MODEL, "CHRONICLE_FALLBACK_MODELS": "none"}
OPENAI_KEY = {"OPENAI_API_KEY": KEY_A}

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())
logging.getLogger("parsica_chronicle.worker").propagate = False


def http_library(sdk):
    """The HTTP library an SDK is built on, found from its own client class."""
    for cls in sdk.DefaultHttpxClient.__mro__:
        root = cls.__module__.split(".")[0]
        if root in ("httpx", "httpx2"):
            return importlib.import_module(root)
    raise AssertionError("the SDK's HTTP library was not found")


class Wire:
    """An HTTP client for an SDK that answers from a list: each item a (status, body) pair or an exception to
    raise. Every request the SDK sends is kept, with its headers."""

    def __init__(self, sdk, answers):
        self.http = http_library(sdk)
        self.answers = list(answers)
        self.requests = []
        self.client = sdk.DefaultHttpxClient(transport=self.http.MockTransport(self._answer))

    def _answer(self, request):
        self.requests.append({"url": str(request.url), "path": request.url.path, "headers": dict(request.headers),
                              "body": json.loads(request.content)})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return self.http.Response(status, json=body)

    @property
    def options(self):
        return {"http_client": self.client}


def openai_body(*, text=None, refusal=None, status="completed", incomplete=None, error=None, usage=(812, 143)):
    """A Responses API answer as the API returns it: a reasoning item, then the message when there is one."""
    content = []
    if text is not None:
        content.append({"type": "output_text", "text": text, "annotations": []})
    if refusal is not None:
        content.append({"type": "refusal", "refusal": refusal})
    output = [{"type": "reasoning", "id": "rs_1", "summary": []}]
    if content:
        output.append({"type": "message", "id": "msg_1", "role": "assistant", "status": "completed", "content": content})
    return {
        "id": "resp_1", "object": "response", "created_at": 1700000000, "model": MODEL + "-dated", "status": status,
        "incomplete_details": {"reason": incomplete} if incomplete else None, "error": error, "output": output,
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "usage": {"input_tokens": usage[0], "output_tokens": usage[1], "total_tokens": sum(usage),
                  "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 64}},
    }


def openai_error(code, message="The request was not accepted.", kind="invalid_request_error"):
    return {"error": {"message": message, "type": kind, "param": None, "code": code}}


def anthropic_body(*, text="{}", stop_reason="end_turn", category=None, usage=(800, 400), thinking=None):
    body = {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-5-5", "stop_sequence": None,
        "content": [{"type": "text", "text": text}] if text is not None else [], "stop_reason": stop_reason,
        "usage": {"input_tokens": usage[0], "output_tokens": usage[1]},
    }
    if thinking is not None:
        body["usage"]["output_tokens_details"] = {"thinking_tokens": thinking}
    if category:
        body["stop_details"] = {"type": "refusal", "category": category, "explanation": "declined"}
    return body


def call(transport, *, model=MODEL, effort="low", key=KEY_A):
    return transport.create(api_key=key, model=model, effort=effort, max_tokens=4096, system="The system text",
                            user="The user text", schema=enrich.SCHEMA)


def strict(schema):
    """Whether a JSON schema meets the strict rules both APIs' structured output needs: every object closed, and
    every property required."""
    if schema.get("type") == "object":
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is not False or sorted(schema.get("required", [])) != sorted(properties):
            return False
        return all(strict(sub) for sub in properties.values())
    if schema.get("type") == "array":
        return strict(schema.get("items", {}))
    return True


class SettingsTests(unittest.TestCase):
    def test_each_api_reads_its_own_keys_and_no_others(self):
        both = {"OPENAI_API_KEY": KEY_A, "OPENAI_API_KEY_BATCH": KEY_B, "ANTHROPIC_API_KEY": KEY_B}
        config = make_config(**OPENAI, **both)
        self.assertEqual([(key.label, key.value) for key in config.api_keys], [("default", KEY_A), ("batch", KEY_B)])
        config = make_config(**BACKGROUND, **both)
        self.assertEqual([(key.label, key.value) for key in config.api_keys], [("default", KEY_B)])
        self.assertEqual(make_config(**both).api_keys, ())
        self.assertNotIn(KEY_A, repr(make_config(**OPENAI, **both)))

    def test_openai_has_default_models_and_a_named_one_is_kept_as_given(self):
        self.assertEqual(make_config(CHRONICLE_PROVIDER="openai").models, ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.1-sol"))
        self.assertEqual(make_config(CHRONICLE_PROVIDER="openai", CHRONICLE_MODEL=MODEL).models,
                         (MODEL, "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.1-sol"))       # the default fallbacks after it
        config = make_config(**OPENAI)
        self.assertEqual((config.model, config.fallback_models, config.models), (MODEL, (), (MODEL,)))
        tuned = "ft:Some-Model.2:my-org::AbC123"
        config = make_config(CHRONICLE_PROVIDER="openai", CHRONICLE_MODEL=f" {tuned} ",
                             CHRONICLE_FALLBACK_MODELS=f"{MODEL}, Other-Model")
        self.assertEqual((config.model, config.fallback_models), (tuned, (MODEL, "Other-Model")))

    def test_a_model_id_is_taken_as_typed_on_every_api_and_checked_only_for_safety(self):
        for provider in ("openai", "anthropic"):
            for typed in ("o3", "small-model.1:8b", "some-org/Some-Model-7B", "team@v2+fast", "x"):
                self.assertEqual(make_config(CHRONICLE_PROVIDER=provider, CHRONICLE_MODEL=typed).model, typed)
            for typed in ("not a model", "two\nlines", '"quoted"', "-leading-dash", "m" * 201, "semi;colon"):
                with self.subTest(provider=provider, typed=typed[:20]), self.assertRaises(ConfigError) as caught:
                    make_config(CHRONICLE_PROVIDER=provider, CHRONICLE_MODEL=typed)
                self.assertIn("CHRONICLE_MODEL", str(caught.exception))

    def test_anthropic_has_default_models_and_they_can_be_switched_off(self):
        anthropic = {"CHRONICLE_PROVIDER": "anthropic"}
        self.assertEqual(make_config(**anthropic, CHRONICLE_MODEL=" claude-sonnet-5-5 ").model, "claude-sonnet-5-5")
        config = make_config(**anthropic)
        self.assertEqual(config.models, ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6"))
        self.assertEqual(make_config(**anthropic, CHRONICLE_FALLBACK_MODELS="none").models, ("claude-haiku-5-5",))

    def test_effort_values_are_each_apis_own(self):
        for value in ("none", "minimal", "low", "xhigh", "max", "default"):
            self.assertEqual(make_config(**OPENAI, CHRONICLE_EFFORT=value).effort, value)
        for value in ("low", "max", "default"):
            self.assertEqual(make_config(**BACKGROUND, CHRONICLE_EFFORT=value).effort, value)
        for extra in (BACKGROUND, {}):
            for value in ("none", "minimal"):
                with self.subTest(extra=extra, value=value), self.assertRaises(ConfigError) as caught:
                    make_config(**extra, CHRONICLE_EFFORT=value)
                self.assertIn("CHRONICLE_EFFORT must be one of low, medium, high, xhigh, max, default",
                              str(caught.exception))

    def test_the_transport_follows_the_setting(self):
        self.assertIsInstance(transport_for(make_config(**OPENAI).endpoints[0]), OpenAITransport)
        self.assertIsInstance(transport_for(make_config(**BACKGROUND).endpoints[0]), AnthropicTransport)
        self.assertEqual(make_config().endpoints, ())                    # no background work, no provider reached
        self.assertIsNone(sdk_missing("none"))
        self.assertIsNone(sdk_missing("anthropic"))
        with mock.patch("importlib.util.find_spec", return_value=None):
            self.assertEqual(sdk_missing("openai"), extras.not_installed("openai"))
            self.assertIn("the openai package is not installed (it comes with Chronicle's openai extra",
                          sdk_missing("openai"))


class WorkerStartTests(unittest.TestCase):
    def worker(self, **extra):
        ctx = make_ctx(**OPENAI, **extra)
        worker = Worker(ctx.store, ctx.config, poll_seconds=0.05)
        self.addCleanup(worker.stop, 2)
        return ctx, worker

    def test_without_a_key_it_names_the_right_variable(self):
        _ctx, worker = self.worker()
        worker.start()
        status = worker.status()
        self.assertEqual((status["state"], status["provider"], status["models"]), ("off", "openai", [MODEL]))
        self.assertIn("no API key is configured (OPENAI_API_KEY)", status["reason"])

    def test_without_the_sdk_it_stays_off_and_says_what_to_install(self):
        ctx, worker = self.worker(**OPENAI_KEY)
        sid = open_session(ctx)
        ok(ctx, "memory_record", session=sid, kind="fact", text="Waiting for the package", source="stated")
        with mock.patch("parsica_chronicle.worker.sdk_missing", return_value="the openai package is not installed"):
            worker.start()
        status = worker.status()
        self.assertEqual(status["state"], "off")
        self.assertIn("the openai package is not installed; jobs keep queuing", status["reason"])
        self.assertEqual([job["state"] for job in ctx.store.jobs(kind="enrich")], ["queued"])

    def test_the_enrich_command_says_the_same(self):
        ctx = make_ctx()
        env = {"CHRONICLE_STORE_PATH": str(ctx.config.store_path), **OPENAI}

        def run(extra, missing=None):
            with mock.patch.dict(os.environ, {**env, **extra}, clear=True), redirect_stdout(io.StringIO()), \
                    mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                    mock.patch("parsica_chronicle.llm.sdk_missing", return_value=missing):
                return main(["enrich", "--check"]), err.getvalue()

        self.assertEqual(run({}), (2, "chronicle: no API key is configured (OPENAI_API_KEY)\n"))
        self.assertEqual(run(OPENAI_KEY, missing="the openai package is not installed"),
                         (2, "chronicle: the openai package is not installed\n"))


class SchemaTests(unittest.TestCase):
    def test_every_schema_the_worker_sends_is_strict(self):
        for name, schema in (("enrich", enrich.SCHEMA), ("checkpoint", mirror.CHECKPOINT_SCHEMA),
                             ("ingest", mirror.INGEST_SCHEMA)):
            self.assertTrue(strict(schema), name)
        self.assertFalse(strict({"type": "object", "properties": {"a": {"type": "string"}}, "required": []}))


@unittest.skipUnless(HAVE_OPENAI, "the openai package is not installed")
class OpenAIWireTests(unittest.TestCase):
    def transport(self, *answers):
        import openai

        self.wire = Wire(openai, answers)
        return OpenAITransport(max_retries=0, client_options=self.wire.options)

    def test_the_request_asks_for_strict_json_and_for_nothing_to_be_kept(self):
        reply = call(self.transport((200, openai_body(text=json.dumps(good_output())))))
        [request] = self.wire.requests
        self.assertTrue(request["path"].endswith("/responses"), request["path"])
        self.assertEqual(request["body"], {
            "model": MODEL,
            "instructions": "The system text",
            "input": "The user text",
            "max_output_tokens": 4096,
            "store": False,
            "text": {"format": {"type": "json_schema", "name": "reply", "schema": enrich.SCHEMA, "strict": True}},
            "reasoning": {"effort": "low"},
        })
        self.assertEqual(request["headers"]["authorization"], "Bearer " + KEY_A)
        self.assertNotIn(KEY_A, json.dumps(request["body"]))
        self.assertEqual((reply.model, reply.stop_reason, reply.input_tokens, reply.output_tokens),
                         (MODEL + "-dated", "end_turn", 812, 143))
        self.assertEqual(json.loads(reply.text), good_output())

    def test_effort_left_to_the_model_sends_none(self):
        call(self.transport((200, openai_body(text="{}"))), effort="default")
        self.assertNotIn("reasoning", self.wire.requests[0]["body"])
        call(self.transport((200, openai_body(text="{}"))), effort="none")
        self.assertEqual(self.wire.requests[0]["body"]["reasoning"], {"effort": "none"})

    def test_one_client_for_each_key(self):
        transport = self.transport((200, openai_body(text="{}")), (200, openai_body(text="{}")),
                                   (200, openai_body(text="{}")))
        for key in (KEY_A, KEY_B, KEY_A):
            call(transport, key=key)
        self.assertEqual([r["headers"]["authorization"] for r in self.wire.requests],
                         ["Bearer " + KEY_A, "Bearer " + KEY_B, "Bearer " + KEY_A])
        self.assertEqual(len(transport._clients), 2)

    def test_a_refusal_in_the_answer_is_a_refusal(self):
        reply = call(self.transport((200, openai_body(refusal="I can't help with that."))))
        self.assertEqual((reply.stop_reason, reply.refusal_category, reply.text, reply.output_tokens),
                         ("refusal", None, "", 143))

    def test_an_answer_held_by_the_content_filter_is_a_refusal(self):
        reply = call(self.transport((200, openai_body(status="incomplete", incomplete="content_filter"))))
        self.assertEqual((reply.stop_reason, reply.refusal_category), ("refusal", "content_filter"))

    def test_an_answer_cut_at_the_cap_is_max_tokens(self):
        reply = call(self.transport((200, openai_body(text='{"gist": "', status="incomplete",
                                                      incomplete="max_output_tokens"))))
        self.assertEqual((reply.stop_reason, reply.text), ("max_tokens", '{"gist": "'))
        self.assertEqual(reply.thinking_tokens, 64)         # what the answer's usage says went to reasoning
        self.assertFalse(cut_by_thinking(reply))            # 64 of 143: the answer took more

    def test_an_answer_cut_before_any_text_was_cut_by_thinking(self):
        reply = call(self.transport((200, openai_body(status="incomplete", incomplete="max_output_tokens"))))
        self.assertEqual((reply.stop_reason, reply.text, reply.thinking_tokens), ("max_tokens", "", 64))
        self.assertTrue(cut_by_thinking(reply))

    def test_a_request_refused_under_a_policy_is_a_refusal_not_an_error(self):
        for code in ("invalid_prompt", "bio_policy"):
            reply = call(self.transport((400, openai_error(code))))
            self.assertEqual((reply.stop_reason, reply.refusal_category, reply.input_tokens),
                             ("refusal", code, 0), code)
        failed = openai_body(status="failed", error={"code": "bio_policy", "message": "declined"})
        reply = call(self.transport((200, failed)))
        self.assertEqual((reply.stop_reason, reply.refusal_category), ("refusal", "bio_policy"))

    def test_http_errors_are_sorted_as_the_chain_expects(self):
        for status, code, kind in ((401, "invalid_api_key", "key"), (403, "forbidden", "key"),
                                   (429, "rate_limit_exceeded", "transient"), (500, "server_error", "transient"),
                                   (404, "model_not_found", "model"), (400, "unsupported_parameter", "model")):
            with self.subTest(status=status), self.assertRaises(CallError) as caught:
                call(self.transport((status, openai_error(code, "Bad header gh" + "p_" + "F" * 36))))
            self.assertEqual((caught.exception.kind, caught.exception.status), (kind, status))
            self.assertTrue(str(caught.exception).startswith(str(status)))
            self.assertNotIn("ghp_", str(caught.exception))                 # masked like any stored error
            self.assertNotIn(KEY_A, str(caught.exception))

    def test_a_dropped_connection_and_an_unfinished_answer_are_transient(self):
        import openai

        dropped = http_library(openai).ConnectError("connection refused")
        with self.assertRaises(CallError) as caught:
            call(self.transport(dropped))
        self.assertEqual(caught.exception.kind, "transient")
        for status, kind in (("in_progress", "transient"), ("queued", "transient")):
            with self.assertRaises(CallError) as caught:
                call(self.transport((200, openai_body(status=status))))
            self.assertEqual(caught.exception.kind, kind)
        failed = openai_body(status="failed", error={"code": "server_error", "message": "try again"})
        with self.assertRaises(CallError) as caught:
            call(self.transport((200, failed)))
        self.assertEqual((caught.exception.kind, str(caught.exception)), ("transient", "server_error: try again"))
        with self.assertRaises(CallError) as caught:
            call(self.transport((200, openai_body(status="incomplete", incomplete="max_messages"))))
        self.assertEqual(caught.exception.kind, "model")

    def test_the_chain_reads_it_like_any_other_reply(self):
        attempts = []
        refused, answered = openai_body(refusal="No."), openai_body(text=json.dumps(good_output()))
        transport = self.transport((200, refused), (200, answered))
        chain = ModelChain(transport, KeyRing((ApiKey("default", KEY_A),)), (MODEL, "test-model-2"), "low",
                           on_attempt=attempts.append)
        result = chain.run(system=enrich.SYSTEM_PROMPT, user="Entry:\nA note", schema=enrich.SCHEMA,
                           max_tokens=enrich.MAX_TOKENS, validate=enrich.validator([], "A note"))
        self.assertEqual((result.model, result.requested_model), ("test-model-2", MODEL))
        self.assertEqual([(a.model, a.outcome, a.detail, a.cost_usd) for a in attempts],
                         [(MODEL, "refused", "no category", None), ("test-model-2", "ok", None, None)])
        self.assertEqual([r["body"]["model"] for r in self.wire.requests], [MODEL, "test-model-2"])

    def test_the_worker_enriches_through_it_and_counts_tokens_without_a_price(self):
        ctx = make_ctx(**OPENAI, **OPENAI_KEY)
        ctx.store.use_secrets(ctx.config.tokens)
        sid = open_session(ctx)
        rid = record_id(ok(ctx, "memory_record", session=sid, kind="fact", source="stated",
                           text="The worker writes gist and keywords for each memory"))
        worker = Worker(ctx.store, ctx.config,
                        self.transport((200, openai_body(text=json.dumps(good_output())))), poll_seconds=0.05)
        self.addCleanup(worker.stop, 2)
        self.assertTrue(worker.run_once())
        rec = ctx.store.get_record(rid)
        self.assertTrue(rec["gist"].startswith("The server fills search metadata"))
        meta = ctx.store.entry_for_enrich("record", rid)["enrichment"]
        # What wrote it is named as the provider named it in its reply, here the wire's dated name; the model
        # asked for and the usage row keep the settings' name.
        self.assertEqual((meta["model"], meta["requested_model"], meta["effort"]),
                         (MODEL + "-dated", MODEL, "low"))
        [usage] = ctx.store.usage_by_day(1)
        self.assertEqual((usage["model"], usage["calls"], usage["input_tokens"], usage["output_tokens"],
                          usage["calls_without_price"]), (MODEL, 1, 812, 143, 1))
        self.assertIn("Entry:\nThe worker writes gist", self.wire.requests[0]["body"]["input"])


class AnthropicWireTests(unittest.TestCase):
    def transport(self, *answers):
        import anthropic

        self.wire = Wire(anthropic, answers)
        return AnthropicTransport(max_retries=0, client_options=self.wire.options)

    def test_the_request_asks_for_json_against_the_schema(self):
        reply = call(self.transport((200, anthropic_body(text=json.dumps(good_output())))), model="claude-haiku-5-5")
        [request] = self.wire.requests
        self.assertTrue(request["path"].endswith("/v1/messages"), request["path"])
        self.assertEqual(request["body"], {
            "model": "claude-haiku-5-5",
            "max_tokens": 4096,
            "system": "The system text",
            "messages": [{"role": "user", "content": "The user text"}],
            "output_config": {"format": {"type": "json_schema", "schema": enrich.SCHEMA}, "effort": "low"},
        })
        self.assertEqual(request["headers"]["x-api-key"], KEY_A)
        self.assertEqual((reply.model, reply.stop_reason, reply.input_tokens, reply.output_tokens),
                         ("claude-haiku-5-5", "end_turn", 800, 400))
        self.assertEqual(json.loads(reply.text), good_output())

    def test_effort_is_left_out_when_it_is_left_to_the_model_or_the_model_takes_none(self):
        call(self.transport((200, anthropic_body())), model="claude-haiku-5-5", effort="default")
        self.assertNotIn("effort", self.wire.requests[0]["body"]["output_config"])
        call(self.transport((200, anthropic_body())), model="claude-haiku-4-5", effort="low")
        self.assertNotIn("effort", self.wire.requests[0]["body"]["output_config"])

    def test_the_reply_carries_the_thinking_tokens_when_the_api_reports_them(self):
        plain = call(self.transport((200, anthropic_body())), model="claude-haiku-5-5")
        self.assertIsNone(plain.thinking_tokens)            # an answer with no breakdown: not known
        cut = call(self.transport((200, anthropic_body(text=None, stop_reason="max_tokens", usage=(800, 4096),
                                                       thinking=4096))), model="claude-haiku-5-5")
        self.assertEqual((cut.stop_reason, cut.text, cut.output_tokens, cut.thinking_tokens),
                         ("max_tokens", "", 4096, 4096))
        self.assertTrue(cut_by_thinking(cut))

    def test_a_refusal_carries_its_category(self):
        reply = call(self.transport((200, anthropic_body(text=None, stop_reason="refusal", category="cyber"))),
                     model="claude-haiku-5-5")
        self.assertEqual((reply.stop_reason, reply.refusal_category), ("refusal", "cyber"))

    def test_http_errors_are_sorted_as_the_chain_expects(self):
        error = {"type": "error", "error": {"type": "api_error", "message": "not accepted"}}
        for status, kind in ((401, "key"), (429, "transient"), (529, "transient"), (404, "model")):
            with self.subTest(status=status), self.assertRaises(CallError) as caught:
                call(self.transport((status, error)), model="claude-haiku-5-5")
            self.assertEqual((caught.exception.kind, caught.exception.status), (kind, status))


if __name__ == "__main__":
    unittest.main()
