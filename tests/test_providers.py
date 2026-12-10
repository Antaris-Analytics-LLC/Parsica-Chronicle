"""The providers beyond the first two: the list itself, what each needs from the settings, the chat completions
call that reaches most of them, and a chain of models that crosses from one provider to another.

Nothing here reaches a network. The chat completions tests drive OpenAI's real SDK against an HTTP client that
answers from the test (test_transports.Wire), and are skipped where that SDK is not installed.
"""

import io
import json
import logging
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock

from parsica_chronicle import enrich, providers
from parsica_chronicle.__main__ import main
from parsica_chronicle.config import NO_KEY, PROVIDERS, ApiKey, ConfigError, Target
from parsica_chronicle.llm import (CallError, ChainFailed, ChatTransport, KeyRing, Link, ModelChain, NoKeys,
                                   OpenAITransport, transport_for)
from parsica_chronicle.worker import Worker

from fakes import KEY_A, KEY_B, FakeTransport, good_output, key_error, ok_reply, refusal
from helpers import make_config, make_ctx, ok, open_session, record_id
from test_transports import HAVE_OPENAI, MODEL, Wire, call, http_library, openai_error

ADDRESS = "https://models.example.test/v1"
CUSTOM = {"CHRONICLE_PROVIDER": "custom", "CHRONICLE_MODEL": MODEL, "CHRONICLE_BASE_URL": ADDRESS}
ANTHROPIC = {"CHRONICLE_PROVIDER": "anthropic", "ANTHROPIC_API_KEY": KEY_A}
MIXED = {**ANTHROPIC, "CHRONICLE_MODEL": "claude-haiku-5-5", "OPENAI_API_KEY": KEY_B,
         "CHRONICLE_FALLBACK_MODELS": "claude-sonnet-5, openai=Some-Model"}

logging.getLogger("parsica_chronicle.worker").addHandler(logging.NullHandler())
logging.getLogger("parsica_chronicle.worker").propagate = False


def chat_body(*, text=None, refusal=None, finish="stop", usage=(700, 90)):
    """A chat completions answer as a server returns it."""
    return {
        "id": "chatcmpl_1", "object": "chat.completion", "created": 1700000000, "model": MODEL + "-served",
        "choices": [{"index": 0, "finish_reason": finish, "logprobs": None,
                     "message": {"role": "assistant", "content": text, "refusal": refusal}}],
        "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": sum(usage)},
    }


class ListTests(unittest.TestCase):
    def test_every_provider_says_how_it_is_reached(self):
        self.assertEqual(PROVIDERS, ("none",) + providers.NAMES)
        self.assertEqual(providers.NAMES, ("anthropic", "openai", "azure", "bedrock", "bedrock-mantle", "google",
                                           "openrouter", "groq", "ollama", "custom"))
        for name, spec in providers.PROVIDERS.items():
            with self.subTest(provider=name):
                self.assertEqual(spec.name, name)
                self.assertIn(spec.wire, ("anthropic", "bedrock", "mantle", "responses", "chat"))
                if spec.wire in ("bedrock", "mantle"):
                    self.assertEqual(spec.key_var, "AWS_BEARER_TOKEN_BEDROCK")     # AWS's own name for the key
                else:
                    self.assertRegex(spec.key_var, r"^[A-Z][A-Z0-9_]*_API_KEY$")
                self.assertEqual(spec.base_url_var, f"CHRONICLE_{name.upper().replace('-', '_')}_BASE_URL")
                self.assertRegex(spec.base_url_var, r"^[A-Z][A-Z0-9_]*$")           # a name a shell can set
                self.assertFalse(spec.base_url and spec.base_url_required)       # one or the other, never both
                self.assertIn(spec.effort, spec.efforts + (providers.LEFT_TO_MODEL,))
                if spec.base_url and name != "ollama":
                    self.assertTrue(spec.base_url.startswith("https://"), spec.base_url)

    def test_only_anthropic_and_openai_have_default_models(self):
        with_default = [name for name, spec in providers.PROVIDERS.items() if spec.model]
        self.assertEqual(with_default, ["anthropic", "openai"])
        for name in providers.NAMES:
            if name in with_default:
                continue
            extra = {"CHRONICLE_BASE_URL": ADDRESS} if providers.PROVIDERS[name].base_url_required else {}
            with self.subTest(provider=name), self.assertRaises(ConfigError) as caught:
                make_config(CHRONICLE_PROVIDER=name, **extra)
            self.assertIn("CHRONICLE_MODEL is not set", str(caught.exception))


class SettingsTests(unittest.TestCase):
    def test_a_listed_provider_brings_its_own_address_and_key(self):
        config = make_config(CHRONICLE_PROVIDER="google", CHRONICLE_MODEL="some-model", GEMINI_API_KEY=KEY_A,
                             OPENAI_API_KEY=KEY_B)
        [endpoint] = config.endpoints
        self.assertEqual((endpoint.provider, endpoint.wire, endpoint.key_var), ("google", "chat", "GEMINI_API_KEY"))
        self.assertEqual(endpoint.base_url, "https://generativelanguage.googleapis.com/v1beta/openai/")
        self.assertEqual([(key.label, key.value) for key in endpoint.keys], [("default", KEY_A)])
        self.assertEqual((config.effort, endpoint.effort), ("default", "default"))     # none sent unless it is set
        self.assertEqual(config.api_keys, endpoint.keys)
        for name, address in (("openrouter", "https://openrouter.ai/api/v1"),
                              ("groq", "https://api.groq.com/openai/v1")):
            config = make_config(CHRONICLE_PROVIDER=name, CHRONICLE_MODEL="some-model")
            self.assertEqual((config.endpoints[0].wire, config.endpoints[0].base_url), ("chat", address))
            self.assertEqual(config.api_keys, ())                           # it needs a key and has none

    def test_azure_needs_its_resources_address_and_takes_it_bare(self):
        azure = {"CHRONICLE_PROVIDER": "azure", "CHRONICLE_MODEL": "my-deployment"}
        with self.assertRaises(ConfigError) as caught:
            make_config(**azure)
        self.assertIn("CHRONICLE_AZURE_BASE_URL or CHRONICLE_BASE_URL is not set", str(caught.exception))
        full = "https://my-resource.openai.azure.com/openai/v1/"
        for given in ("https://my-resource.openai.azure.com", "https://my-resource.openai.azure.com/", full):
            endpoint = make_config(**azure, CHRONICLE_AZURE_BASE_URL=given).endpoints[0]
            self.assertEqual((endpoint.wire, endpoint.base_url, endpoint.key_var),
                             ("responses", full, "AZURE_OPENAI_API_KEY"), given)
        self.assertIsInstance(transport_for(endpoint), OpenAITransport)
        self.assertEqual(transport_for(endpoint).base_url, full)

    def test_a_custom_server_needs_an_address_and_no_key(self):
        with self.assertRaises(ConfigError) as caught:
            make_config(CHRONICLE_PROVIDER="custom", CHRONICLE_MODEL=MODEL)
        self.assertIn("CHRONICLE_CUSTOM_BASE_URL or CHRONICLE_BASE_URL is not set", str(caught.exception))
        endpoint = make_config(**CUSTOM).endpoints[0]
        self.assertEqual((endpoint.wire, endpoint.base_url), ("chat", ADDRESS))
        self.assertEqual([(key.label, key.value) for key in endpoint.keys], [("none", NO_KEY)])
        keyed = make_config(**CUSTOM, CHRONICLE_API_KEY=KEY_A).endpoints[0]
        self.assertEqual([(key.label, key.value) for key in keyed.keys], [("default", KEY_A)])
        transport = transport_for(endpoint)
        self.assertIsInstance(transport, ChatTransport)
        self.assertEqual(transport.base_url, ADDRESS)

    def test_ollama_is_this_machine_unless_told_otherwise(self):
        ollama = {"CHRONICLE_PROVIDER": "ollama", "CHRONICLE_MODEL": "small-model:8b"}
        endpoint = make_config(**ollama).endpoints[0]
        self.assertEqual((endpoint.base_url, [key.label for key in endpoint.keys]),
                         ("http://localhost:11434/v1/", ["none"]))
        elsewhere = "http://192.168.1.20:11434/v1/"
        self.assertEqual(make_config(**ollama, CHRONICLE_BASE_URL=elsewhere).endpoints[0].base_url, elsewhere)
        both = make_config(**ollama, CHRONICLE_BASE_URL=elsewhere, CHRONICLE_OLLAMA_BASE_URL="http://nas:11434/v1")
        self.assertEqual(both.endpoints[0].base_url, "http://nas:11434/v1")      # its own setting comes first

    def test_an_address_is_https_unless_it_stays_local(self):
        for local in ("http://localhost:1234/v1", "http://127.0.0.1:8080/v1", "http://[::1]:8080/v1",
                      "http://10.0.0.7/v1", "http://172.16.4.4:9000", "http://models:8000/v1",
                      "http://box.local:8000/v1", "http://gpu.lan/v1", "https://api.example.test/v1"):
            self.assertEqual(make_config(**{**CUSTOM, "CHRONICLE_BASE_URL": local}).endpoints[0].base_url, local)
        refused = {
            "http://api.example.test/v1": "must start with https",
            "http://8.8.8.8/v1": "must start with https",
            "http://localhost.example.test/v1": "must start with https",
            "https://user:secret@api.example.test/v1": "plain address",
            "https://api.example.test/v1?key=secret": "plain address",
            "https://api.example.test/v1#top": "plain address",
            "ftp://user:secret@api.example.test/v1": "must be an address such as",
            "api.example.test/v1?key=secret": "must be an address such as",
            "https://": "must be an address such as",
            "https://api.example.test:port/v1": "must be an address such as",
        }
        for address, why in refused.items():
            with self.subTest(address=address), self.assertRaises(ConfigError) as caught:
                make_config(**{**CUSTOM, "CHRONICLE_BASE_URL": address})
            self.assertIn("CHRONICLE_BASE_URL", str(caught.exception))
            self.assertIn(why, str(caught.exception))
            self.assertNotIn("secret", str(caught.exception))               # the address is never shown back
            self.assertNotIn("example.test", str(caught.exception))

    def test_a_models_name_may_start_with_a_tilde(self):
        config = make_config(CHRONICLE_PROVIDER="openrouter", CHRONICLE_MODEL="~some-org/some-model-latest")
        self.assertEqual(config.model, "~some-org/some-model-latest")
        with self.assertRaises(ConfigError):
            make_config(CHRONICLE_PROVIDER="openrouter", CHRONICLE_MODEL="some=model")


class MixedChainSettingsTests(unittest.TestCase):
    def test_a_fallback_names_its_provider_and_brings_that_providers_keys(self):
        config = make_config(**{**MIXED, "GROQ_API_KEY": "unused-" + "g" * 12,
                                "CHRONICLE_FALLBACK_MODELS": "claude-sonnet-5, openai=Some-Model ollama=small:8b"})
        self.assertEqual(config.fallback_models, ("claude-sonnet-5", "openai=Some-Model", "ollama=small:8b"))
        self.assertEqual(config.models, ("claude-haiku-5-5", "claude-sonnet-5", "openai=Some-Model", "ollama=small:8b"))
        self.assertEqual(config.chain, (Target("anthropic", "claude-haiku-5-5"), Target("anthropic", "claude-sonnet-5"),
                                        Target("openai", "Some-Model"), Target("ollama", "small:8b")))
        self.assertEqual([config.label(target) for target in config.chain], list(config.models))
        self.assertEqual([endpoint.provider for endpoint in config.endpoints], ["anthropic", "openai", "ollama"])
        labels = {endpoint.provider: [key.label for key in endpoint.keys] for endpoint in config.endpoints}
        self.assertEqual(labels, {"anthropic": ["default"], "openai": ["openai/default"], "ollama": ["ollama/none"]})
        self.assertEqual(config.api_keys, config.endpoints[0].keys)
        self.assertIsNone(config.endpoint("groq"))                          # not in the chain: its key is not read
        self.assertNotIn("unused-", repr(config))

    def test_bad_fallbacks_are_refused_by_name(self):
        for value, why in (("mystery=some-model", "'mystery' is not a provider"),
                           ("openai=bad$name", "not a model's name"),
                           ("openai=", "not a model's name"),
                           ("azure=my-deployment", "CHRONICLE_AZURE_BASE_URL is not set")):
            with self.subTest(value=value), self.assertRaises(ConfigError) as caught:
                make_config(**{**MIXED, "CHRONICLE_FALLBACK_MODELS": value})
            self.assertIn(why, str(caught.exception))
        self.assertNotIn("or CHRONICLE_BASE_URL", str(caught.exception))    # the shorthand is the main provider's

    def test_the_same_model_twice_is_walked_once(self):
        config = make_config(**{**MIXED, "CHRONICLE_FALLBACK_MODELS":
                                "claude-haiku-5-5, openai=Some-Model, anthropic=claude-haiku-5-5, openai=Some-Model"})
        self.assertEqual(config.models, ("claude-haiku-5-5", "openai=Some-Model"))

    def test_effort_goes_to_each_provider_that_takes_it(self):
        chain = {"CHRONICLE_PROVIDER": "google", "CHRONICLE_MODEL": "some-model",
                 "CHRONICLE_FALLBACK_MODELS": "anthropic=claude-haiku-5-5, openai=Some-Model"}

        def efforts(**extra):
            return {endpoint.provider: endpoint.effort for endpoint in make_config(**chain, **extra).endpoints}

        self.assertEqual(efforts(), {"google": "default", "anthropic": "low", "openai": "low"})   # each its own
        self.assertEqual(efforts(CHRONICLE_EFFORT="high"), {"google": "high", "anthropic": "high", "openai": "high"})
        self.assertEqual(efforts(CHRONICLE_EFFORT="minimal"),
                         {"google": "minimal", "anthropic": "low", "openai": "minimal"})      # anthropic has no minimal
        self.assertEqual(efforts(CHRONICLE_EFFORT="default"),
                         {"google": "default", "anthropic": "default", "openai": "default"})

    def test_without_background_work_nothing_is_reached(self):
        config = make_config(**{key: value for key, value in MIXED.items() if key != "CHRONICLE_PROVIDER"})
        self.assertEqual((config.provider, config.endpoints, config.api_keys), ("none", (), ()))
        self.assertEqual(config.models, ("claude-haiku-5-5", "claude-sonnet-5", "openai=Some-Model"))   # only shown


@unittest.skipUnless(HAVE_OPENAI, "the openai package is not installed")
class ChatWireTests(unittest.TestCase):
    def transport(self, *answers):
        import openai

        self.wire = Wire(openai, answers)
        return ChatTransport(base_url=ADDRESS, max_retries=0, client_options=self.wire.options)

    def test_the_request_asks_for_the_schema_at_the_providers_address(self):
        reply = call(self.transport((200, chat_body(text=json.dumps(good_output())))), effort=None)
        [request] = self.wire.requests
        self.assertEqual(request["url"], ADDRESS + "/chat/completions")
        self.assertEqual(request["body"], {
            "model": MODEL,
            "messages": [{"role": "system", "content": "The system text"},
                         {"role": "user", "content": "The user text"}],
            "max_tokens": 4096,
            "response_format": {"type": "json_schema", "json_schema": {
                "name": "reply", "strict": True, "schema": enrich.SCHEMA}},
        })
        self.assertEqual(request["headers"]["authorization"], "Bearer " + KEY_A)
        self.assertEqual((reply.model, reply.stop_reason, reply.input_tokens, reply.output_tokens),
                         (MODEL + "-served", "end_turn", 700, 90))
        self.assertEqual(json.loads(reply.text), good_output())

    def test_effort_is_sent_only_when_there_is_one(self):
        call(self.transport((200, chat_body(text="{}"))), effort="default")
        self.assertNotIn("reasoning_effort", self.wire.requests[0]["body"])
        call(self.transport((200, chat_body(text="{}"))), effort="minimal")
        self.assertEqual(self.wire.requests[0]["body"]["reasoning_effort"], "minimal")

    def test_a_server_that_rejects_the_schema_is_asked_the_plainer_way_and_remembered(self):
        fenced = "```json\n" + json.dumps(good_output()) + "\n```"
        transport = self.transport((400, openai_error("unsupported", "response_format is not supported")),
                                   (200, chat_body(text=fenced)), (200, chat_body(text="{}")))
        reply = call(transport)
        first, second = self.wire.requests
        self.assertEqual(first["body"]["response_format"]["type"], "json_schema")
        self.assertEqual(second["body"]["response_format"], {"type": "json_object"})
        system = second["body"]["messages"][0]["content"]
        self.assertTrue(system.startswith("The system text\n\nAnswer with one JSON object and nothing else"))
        self.assertIn(json.dumps(enrich.SCHEMA), system)                    # the schema rides in the text instead
        self.assertEqual(json.loads(reply.text), good_output())             # and the fence came off
        call(transport)
        self.assertEqual(len(self.wire.requests), 3)                        # no second try at the schema
        self.assertEqual(self.wire.requests[2]["body"]["response_format"], {"type": "json_object"})

    def test_a_server_that_takes_no_format_at_all_still_answers(self):
        rejected = (400, openai_error("unsupported", "unknown field response_format"))
        transport = self.transport(rejected, (422, openai_error("unsupported")), (200, chat_body(text='{"a": 1}')))
        reply = call(transport)
        self.assertEqual([request["body"].get("response_format", {}).get("type") for request in self.wire.requests],
                         ["json_schema", "json_object", None])
        self.assertEqual(reply.text, '{"a": 1}')

    def test_a_request_rejected_every_way_fails_and_nothing_is_remembered(self):
        rejected = (400, openai_error("model_not_found", "no such model"))
        transport = self.transport(rejected, rejected, rejected, (200, chat_body(text="{}")))
        with self.assertRaises(CallError) as caught:
            call(transport)
        self.assertEqual((caught.exception.kind, caught.exception.status), ("model", 400))
        self.assertEqual(len(self.wire.requests), 3)
        call(transport)
        self.assertEqual(self.wire.requests[3]["body"]["response_format"]["type"], "json_schema")

    def test_once_a_format_worked_a_later_rejection_is_an_error(self):
        transport = self.transport((200, chat_body(text="{}")), (400, openai_error("context_length", "too long")))
        call(transport)
        with self.assertRaises(CallError) as caught:
            call(transport)
        self.assertEqual(caught.exception.status, 400)
        self.assertEqual(len(self.wire.requests), 2)

    def test_refusals_cut_answers_and_errors_read_as_the_chain_expects(self):
        self.assertEqual(call(self.transport((200, chat_body(refusal="No.")))).stop_reason, "refusal")
        held = call(self.transport((200, chat_body(finish="content_filter"))))
        self.assertEqual((held.stop_reason, held.refusal_category), ("refusal", "content_filter"))
        cut = call(self.transport((200, chat_body(text='{"gist": "', finish="length"))))
        self.assertEqual((cut.stop_reason, cut.text), ("max_tokens", '{"gist": "'))
        policy = call(self.transport((400, openai_error("content_policy_violation"))))
        self.assertEqual((policy.stop_reason, policy.refusal_category), ("refusal", "content_policy_violation"))
        for status, kind in ((401, "key"), (403, "key"), (429, "transient"), (503, "transient"), (404, "model")):
            with self.subTest(status=status), self.assertRaises(CallError) as caught:
                call(self.transport((status, openai_error("error", "Bad header gh" + "p_" + "F" * 36))))
            self.assertEqual((caught.exception.kind, caught.exception.status), (kind, status))
            self.assertNotIn("ghp_", str(caught.exception))
        import openai

        with self.assertRaises(CallError) as caught:
            call(self.transport(http_library(openai).ConnectError("connection refused")))
        self.assertEqual(caught.exception.kind, "transient")
        with self.assertRaises(CallError) as caught:
            call(self.transport((200, {**chat_body(text="{}"), "choices": []})))
        self.assertEqual(caught.exception.kind, "model")

    def test_a_server_with_no_key_is_sent_the_stand_in(self):
        endpoint = make_config(**CUSTOM).endpoints[0]
        transport = self.transport((200, chat_body(text="{}")))
        call(transport, key=endpoint.keys[0].value)
        self.assertEqual(self.wire.requests[0]["headers"]["authorization"], "Bearer " + NO_KEY)


class Chain:
    """A chain over two providers, each with its own fake transport and its own keys."""

    def __init__(self, main_keys=(ApiKey("default", KEY_A),), other_keys=(ApiKey("openai/default", KEY_B),),
                 main=None, other=None):
        self.main, self.other = FakeTransport(main), FakeTransport(other)
        self.rings = KeyRing(main_keys), KeyRing(other_keys)
        self.attempts = []
        self.chain = ModelChain(on_attempt=self.attempts.append, links=(
            Link("model-a", "model-a", self.main, self.rings[0], "low"),
            Link("openai=Model-B", "Model-B", self.other, self.rings[1], "minimal"),
        ))

    def run(self):
        return self.chain.run(system="s", user="u", schema={"type": "object"}, max_tokens=100, validate=lambda d: d)


class CrossProviderChainTests(unittest.TestCase):
    def test_a_refusal_on_one_provider_moves_to_the_next_providers_model(self):
        made = Chain(main={"model-a": [refusal("model-a", "cyber")]})
        result = made.run()
        self.assertEqual((result.model, result.requested_model), ("openai=Model-B", "model-a"))
        self.assertEqual([(a.model, a.outcome, a.key_label) for a in made.attempts],
                         [("model-a", "refused", "default"), ("openai=Model-B", "ok", "openai/default")])
        [sent] = made.other.calls
        self.assertEqual((sent["model"], sent["api_key"], sent["effort"]), ("Model-B", KEY_B, "minimal"))
        self.assertEqual(made.main.calls[0]["effort"], "low")

    def test_the_name_another_provider_gives_keeps_that_provider_in_front(self):
        made = Chain(main={"model-a": [refusal("model-a", "cyber")]},
                     other={"Model-B": [ok_reply("Model-B-2026-08-01", {"a": 1})]})
        result = made.run()
        self.assertEqual((result.model, result.answered), ("openai=Model-B", "openai=Model-B-2026-08-01"))

    def test_a_provider_with_no_key_is_passed_over(self):
        made = Chain(main_keys=())
        self.assertEqual(made.run().model, "openai=Model-B")
        self.assertEqual((made.main.calls, len(made.attempts)), ([], 1))    # no call, and no row for the gap

    def test_a_rejected_key_disables_that_provider_only(self):
        made = Chain(main={"model-a": [key_error(401)]})
        self.assertEqual(made.run().model, "openai=Model-B")
        self.assertEqual((made.rings[0].enabled, made.rings[1].enabled), (0, 1))
        self.assertEqual([(a.model, a.outcome) for a in made.attempts], [("model-a", "error"), ("openai=Model-B", "ok")])

    def test_the_chain_is_out_of_keys_only_when_every_provider_is(self):
        with self.assertRaises(NoKeys) as caught:
            Chain(main_keys=(), other_keys=()).run()
        self.assertIn("no API key is configured", str(caught.exception))
        made = Chain(main={"model-a": [key_error(401)]}, other={"Model-B": [key_error(403)]})
        with self.assertRaises(NoKeys) as caught:
            made.run()
        self.assertIn("every API key is disabled", str(caught.exception))
        failing = Chain(main_keys=(), other={"Model-B": [refusal("Model-B")]})
        with self.assertRaises(ChainFailed) as caught:                      # a key is left, so this is no stop
            failing.run()
        self.assertEqual(str(caught.exception), "every model failed: openai=Model-B refused (cyber)")


class WorkerAcrossProvidersTests(unittest.TestCase):
    def setUp(self):
        self.ctx = make_ctx(**{**MIXED, "CHRONICLE_FALLBACK_MODELS": "openai=Some-Model"})
        self.store = self.ctx.store
        self.store.use_secrets(self.ctx.config.tokens)
        self.sid = open_session(self.ctx)
        self.anthropic = FakeTransport({"claude-haiku-5-5": [refusal("claude-haiku-5-5", "cyber")]})
        self.openai = FakeTransport(default=ok_reply("Some-Model", good_output()))
        self.worker = Worker(self.store, self.ctx.config, poll_seconds=0.05,
                             transports={"anthropic": self.anthropic, "openai": self.openai})
        self.addCleanup(self.worker.stop, 2)

    def test_an_entry_the_main_provider_refuses_is_enriched_by_the_fallbacks(self):
        rid = record_id(ok(self.ctx, "memory_record", session=self.sid, kind="fact", source="stated",
                           text="The worker writes gist and keywords for each memory"))
        self.assertTrue(self.worker.run_once())
        self.assertEqual(self.store.latest_job("enrich", f"record:{rid}")["state"], "done")
        meta = self.store.entry_for_enrich("record", rid)["enrichment"]
        self.assertEqual((meta["model"], meta["requested_model"], meta["effort"]),
                         ("openai=Some-Model", "claude-haiku-5-5", "low"))
        with self.store.connect() as conn:
            rows = [tuple(row) for row in conn.execute(
                "SELECT model, key_label, effort, outcome FROM calls ORDER BY id")]
        self.assertEqual(rows, [("claude-haiku-5-5", "default", "low", "refused"),
                                ("openai=Some-Model", "openai/default", "low", "ok")])
        self.assertEqual(self.openai.calls[0]["api_key"], KEY_B)
        self.assertEqual(self.anthropic.calls[0]["api_key"], KEY_A)

    def test_health_names_each_providers_keys_and_the_chain(self):
        status = self.worker.status()
        self.assertEqual(status["models"], ["claude-haiku-5-5", "openai=Some-Model"])
        self.assertEqual(status["keys"], [{"label": "default", "state": "ok"},
                                          {"label": "openai/default", "state": "ok"}])
        self.assertNotIn(KEY_B, json.dumps(status))

    def test_it_starts_on_the_fallbacks_key_alone_and_stays_off_with_none(self):
        only_fallback = make_config(**{key: value for key, value in MIXED.items() if key != "ANTHROPIC_API_KEY"})
        worker = Worker(self.store, only_fallback, FakeTransport(), poll_seconds=0.05)
        self.addCleanup(worker.stop, 2)
        worker.start()
        self.assertEqual(worker.status()["state"], "on")
        neither = make_config(CHRONICLE_PROVIDER="anthropic", CHRONICLE_FALLBACK_MODELS="openai=Some-Model")
        idle = Worker(self.store, neither, FakeTransport(), poll_seconds=0.05)
        idle.start()
        self.assertEqual(idle.status()["state"], "off")
        self.assertIn("no API key is configured (ANTHROPIC_API_KEY, OPENAI_API_KEY)", idle.status()["reason"])

    def check(self, *words, **env):
        """chronicle enrich --check, with a stand-in for each provider's transport: its exit code, the lines it
        printed, what went to the error stream, and the models each provider was asked for."""
        sent = {}

        def fake_transport(endpoint):
            sent[endpoint.provider] = FakeTransport()
            return sent[endpoint.provider]

        env = {"CHRONICLE_STORE_PATH": str(self.ctx.config.store_path), **MIXED,
               "CHRONICLE_FALLBACK_MODELS": "openai=Some-Model, groq=other-model", **env}
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as err, \
                mock.patch("parsica_chronicle.llm.transport_for", fake_transport), \
                mock.patch("parsica_chronicle.llm.sdk_missing", return_value=None):
            code = main(["enrich", "--check", *words])
        self.sent = sent
        asked = {name: [c["model"] for c in t.calls] for name, t in sent.items()}
        return code, out.getvalue().strip().split("\n") if out.getvalue() else [], err.getvalue(), asked

    def test_the_check_asks_the_main_model_alone_and_names_the_fallbacks_it_did_not_ask(self):
        """Every model asked is a paid call, and a fallback costs more for each one. So the check asks the main
        model, and its last line names the fallbacks it left alone and how to ask them."""
        code, lines, err, asked = self.check()
        self.assertEqual((code, err), (0, ""))                              # the groq fallback with no key was not asked
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[0].startswith("claude-haiku-5-5: ok"), lines)
        self.assertEqual(lines[1], "Only the main model was asked. The fallbacks were not: openai=Some-Model, "
                                   "groq=other-model. To ask every one, each a paid call: chronicle enrich --check "
                                   "--fallbacks")
        self.assertEqual(asked, {"anthropic": ["claude-haiku-5-5"]})

    def test_the_last_line_counts_one_fallback_as_one_and_says_nothing_with_none(self):
        _code, lines, _err, asked = self.check(CHRONICLE_FALLBACK_MODELS="claude-sonnet-5-5")
        self.assertEqual(lines[-1], "Only the main model was asked. The fallback was not: claude-sonnet-5-5. To ask "
                                    "every one, each a paid call: chronicle enrich --check --fallbacks")
        self.assertEqual(asked, {"anthropic": ["claude-haiku-5-5"]})
        code, lines, _err, asked = self.check(CHRONICLE_FALLBACK_MODELS="none")
        self.assertEqual((code, len(lines)), (0, 1), lines)
        self.assertTrue(lines[0].startswith("claude-haiku-5-5: ok"), lines)

    def test_on_the_defaults_the_three_fallbacks_are_not_paid_for(self):
        env = {"CHRONICLE_STORE_PATH": str(self.ctx.config.store_path), "CHRONICLE_PROVIDER": "anthropic",
               "ANTHROPIC_API_KEY": KEY_A}
        transport = FakeTransport()
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(io.StringIO()) as out, \
                mock.patch("parsica_chronicle.llm.transport_for", return_value=transport), \
                mock.patch("parsica_chronicle.llm.sdk_missing", return_value=None):
            self.assertEqual(main(["enrich", "--check"]), 0)
        anthropic = providers.PROVIDERS["anthropic"]
        self.assertEqual(len(anthropic.fallback_models), 3)
        self.assertEqual([call["model"] for call in transport.calls], [anthropic.model])
        self.assertIn("The fallbacks were not: " + ", ".join(anthropic.fallback_models) + ".",
                      out.getvalue())

    def test_with_fallbacks_the_check_asks_every_model_through_its_own_provider(self):
        code, lines, _err, asked = self.check("--fallbacks")
        self.assertEqual(code, 1)                                           # one model could not be asked
        self.assertEqual(len(lines), 3, lines)                              # and no line about fallbacks left alone
        self.assertTrue(lines[0].startswith("claude-haiku-5-5: ok"), lines)
        self.assertTrue(lines[1].startswith("openai=Some-Model: ok"), lines)
        self.assertTrue(lines[2].startswith("groq=other-model: error (no API key is configured (GROQ_API_KEY))"), lines)
        self.assertEqual(asked, {"anthropic": ["claude-haiku-5-5"], "openai": ["Some-Model"]})
        self.assertEqual(self.sent["openai"].calls[0]["api_key"], KEY_B)

    def test_models_named_are_the_ones_asked_and_nothing_is_said_of_fallbacks(self):
        code, lines, _err, asked = self.check("--models", "claude-one, claude-two")
        self.assertEqual((code, len(lines)), (0, 2), lines)
        self.assertEqual(asked, {"anthropic": ["claude-one", "claude-two"]})

    def test_fallbacks_goes_with_the_check_alone_and_not_with_models_named(self):
        code, lines, err, asked = self.check("--fallbacks", "--models", "claude-one")
        self.assertEqual((code, lines, asked), (2, [], {}))
        self.assertEqual(err, "chronicle: give --models or --fallbacks, not both: --models names the models the check "
                              "asks, and --fallbacks has it ask the chain that is set\n")
        env = {"CHRONICLE_STORE_PATH": str(self.ctx.config.store_path), **MIXED}
        for mode in ("--compare", "--backfill"):
            with self.subTest(mode=mode), mock.patch.dict(os.environ, env, clear=True), \
                    redirect_stdout(io.StringIO()) as out, mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(main(["enrich", mode, "--fallbacks"]), 2)
                self.assertEqual(out.getvalue(), "")
                self.assertEqual(err.getvalue(), "chronicle: --fallbacks goes with --check: it has the check ask "
                                                 "every fallback too\n")
            self.assertEqual(self.store.jobs(kind="enrich"), [])            # nothing was queued

if __name__ == "__main__":
    unittest.main()
